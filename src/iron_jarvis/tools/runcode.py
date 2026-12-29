"""Disposable code execution (v1.90.0) — the agent's escape hatch.

When no tool reliably handles a task, the agent writes a small script, runs
it, and reads the output. The script is DISPOSABLE by default: it executes
from a scratch folder inside the workspace and is deleted after the run.
``keep=true`` retains it under ``<workspace>/scripts/`` for ongoing use, and
the tool's description steers the agent to record a PROVEN solution with
``skill_create`` so future sessions reference how the problem was solved.

Honesty on a frozen install: the packaged daemon carries no Python
interpreter. ``python`` runs when a real interpreter exists (the dev venv, or
one on PATH); otherwise the tool says so and suggests PowerShell — which is
always present on Windows. Execution is workspace-cwd'd, time-boxed, and
output-capped; the permission tier matches ``shell`` ("ask" — arming it in
chat is the explicit consent).
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import json
import logging
import shlex
import subprocess
import sys
import threading
import time
from dataclasses import replace as _dc_replace
from pathlib import Path
from typing import Any, Callable

from ..core import procs
from ..sandbox.native import _as_text, child_env
from .base import Reversibility, Tool, ToolContext, ToolResult

logger = logging.getLogger(__name__)

#: ``(name, language, code, session_id, exit_code, output, purpose) -> None``
#: — the durable sink for executed scripts (wired to the Code Lab store in
#: platform). ``purpose`` is the one-line use case shown on the gallery tile.
CodeArtifactSink = Callable[[str, str, str, "str | None", int, str, str], None]

_MAX_OUTPUT = 12_000
_MAX_TIMEOUT = 300
_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300

#: Carries ``(local_only, origin_folder)`` from ``RunCodeTool._record`` through
#: ``platform.py``'s sink into ``CodeArtifactStore.save`` without changing the
#: sink signature (C8-A2).
_RUNCODE_SAVE_CTX: ContextVar[tuple[bool, str] | None] = ContextVar(
    "iron_jarvis_runcode_save_ctx", default=None
)


def mask_code_text(text: str) -> str:
    """C8-A2 (P0): Mask secret-shaped values before persisting code/output."""
    if not text:
        return text
    from ..detections.redact import mask as _redact_mask

    return str(_redact_mask(text))


def _session_row_local_only(engine: Any, session_id: str) -> tuple[bool, str]:
    """Return ``(is_local_only, workspace_path)`` for a saved Session or chat
    thread id. Fails closed on unreadable DB / corrupt JSON. BLOCKING."""
    sid = str(session_id or "").strip()
    if not sid or sid == "chat" or engine is None:
        return False, ""
    if sid.startswith("chat:"):
        tid = sid[len("chat:") :].strip()
        if not tid:
            return False, ""
        try:
            from ..core.db import session_scope
            from ..core.models import ChatThreadRecord
            from ..providers import egress as _egress

            lo = bool(_egress.thread_local_only_or_unread(engine, tid))
            folder = ""
            with session_scope(engine) as db:
                row = db.get(ChatThreadRecord, tid)
                if row is not None and (row.setup_json or "").strip():
                    try:
                        setup = json.loads(row.setup_json)
                        if isinstance(setup, dict):
                            folder = str(setup.get("workspace_dir") or "").strip()
                    except ValueError:
                        lo = True
            return lo, folder
        except Exception:  # noqa: BLE001 — fail closed
            return True, ""
    try:
        from ..core.db import session_scope
        from ..core.models import Session

        with session_scope(engine) as db:
            sess = db.get(Session, sid)
        if sess is None:
            return False, ""
        folder = str(getattr(sess, "workspace_path", "") or "").strip()
        raw_opts = getattr(sess, "options_json", None)
        if not raw_opts:
            return False, folder
        try:
            parsed = json.loads(raw_opts) if isinstance(raw_opts, str) else raw_opts
        except (TypeError, ValueError):
            return True, folder
        if not isinstance(parsed, dict) or parsed.get("local_only") is True:
            return True, folder
        return False, folder
    except Exception:  # noqa: BLE001 — fail closed
        return True, ""


def current_code_provenance(
    engine: Any = None, session_id: "str | None" = None
) -> tuple[bool, str]:
    """C8-A2 (P0): Resolve ``(local_only, origin_folder)`` for a code artifact
    being saved from the active egress scope, RunCodeTool context, and session
    row. Fails closed to ``local_only=True`` if egress scope cannot be read.
    BLOCKING."""
    saved_ctx = _RUNCODE_SAVE_CTX.get()
    lo = False
    folder = ""
    if saved_ctx is not None:
        lo = bool(saved_ctx[0])
        folder = str(saved_ctx[1] or "").strip()
    if not lo:
        try:
            from ..providers import egress as _egress

            sc = _egress.current_scope()
            lo = bool(sc.on or sc.unread)
        except Exception:  # noqa: BLE001 — fail closed
            lo = True
    if session_id and engine is not None:
        s_lo, s_folder = _session_row_local_only(engine, str(session_id))
        if s_lo:
            lo = True
        if not folder and s_folder:
            folder = s_folder
    return lo, folder


def code_artifact_allowed(
    engine: Any,
    rec: Any,
    *,
    local_only: bool = False,
    origin_folder: str = "",
) -> bool:
    """C8-A2 (P0): True iff *rec* may be returned/run under the active
    Local-only scope and Client Wall. Fails closed on unreadable wall/egress.
    BLOCKING."""
    try:
        from ..providers import egress as _egress
        from ..workmap.clients import store as client_store
        from ..workmap.clients import wall

        if wall.on_owner_screen():
            return True
        turn = wall.current()
        is_outside = bool(getattr(turn, "outside", False))
        try:
            enforce_lo = is_outside or (not bool(_egress.may_recall_local_only_chats()))
        except Exception:  # noqa: BLE001 — fail closed
            enforce_lo = True

        if enforce_lo:
            if local_only:
                return False
            sid = str(getattr(rec, "session_id", "") or "").strip()
            if sid and sid != "chat" and engine is not None:
                s_lo, _ = _session_row_local_only(engine, sid)
                if s_lo:
                    return False

        if not getattr(turn, "ok", False):
            return False
        strict = bool(
            is_outside
            or getattr(turn, "owner", None) is not None
            or getattr(turn, "spans", False)
        )
        cmap: Any = None
        try:
            loaded = client_store.load_wall_map(engine)
            if isinstance(loaded, client_store.ClientMap):
                cmap = loaded
            elif engine is not None or strict:
                return False
        except Exception:  # noqa: BLE001 — fail closed
            if engine is not None or strict:
                return False

        has_clients = bool(
            cmap is not None
            and (cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names)
        )
        if not (strict or has_clients or bool(getattr(turn, "folder_key", ""))):
            return True
        if cmap is None:
            return False

        folder = str(origin_folder or "").strip()
        if not folder and getattr(rec, "session_id", None) and engine is not None:
            _, folder = _session_row_local_only(engine, str(rec.session_id))
        name = str(getattr(rec, "name", "") or "")
        if folder and not wall.may_tell(turn, cmap, folder=folder, title=name):
            return False

        pid = str(getattr(rec, "project_id", "") or "").strip()
        if pid and engine is not None:
            from ..core.db import session_scope
            from ..core.models import Project

            with session_scope(engine) as db:
                proj = db.get(Project, pid)
            if proj is not None:
                p_root = str(getattr(proj, "root", "") or "").strip()
                p_name = str(getattr(proj, "name", "") or "").strip()
                if (p_root or p_name) and not wall.may_tell(
                    turn, cmap, folder=p_root, title=p_name
                ):
                    return False

        parts = [
            name,
            str(getattr(rec, "description", "") or ""),
            str(getattr(rec, "source", "") or ""),
            str(getattr(rec, "last_output", "") or ""),
        ]
        full = "\n".join(p for p in parts if p)
        if not wall.may_tell(turn, cmap, folder="", title=name, snippet=full[:_WALL_CHUNK_CHARS]):
            return False
        if len(full) > _WALL_CHUNK_CHARS:
            pos = _WALL_CHUNK_STEP
            while pos < len(full):
                if not wall.may_tell(
                    turn, cmap, folder="", title="", snippet=full[pos : pos + _WALL_CHUNK_CHARS]
                ):
                    return False
                pos += _WALL_CHUNK_STEP
        return True
    except Exception:  # noqa: BLE001 — fail closed
        return False


async def check_host_tool_confinement(
    tool_name: str,
    ctx: ToolContext,
    *,
    isolate: bool = False,
) -> "ToolResult | None":
    """C8-A10 (P1): Refuse unconfined host execution for custom command / kit
    script tools inside ``tryout-*``, build sealed rooms, Windows fences,
    Docker runtime (``sandbox_runtime == 'docker'``), or low-trust ``_isolate``."""
    rid = str(getattr(ctx, "rehearsal_id", "") or "")
    sid = str(getattr(ctx, "session_id", "") or "")
    if rid.startswith("tryout-") or sid.startswith("tryout-"):
        from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

        return ToolResult(
            ok=False,
            output="",
            data={"confinement": CONFINEMENT_ROOM_REFUSED},
            error=(
                f"Nothing was run: `{tool_name}` runs on this PC directly and "
                "cannot run inside a skill tryout sealed room."
            ),
        )

    from ..harness.command_env import is_build_call

    if is_build_call(sid):
        from ..sandbox import fence as _fence
        from ..sandbox import room as R
        from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

        try:
            spec = await asyncio.to_thread(
                R.sealed_spec_or_refuse, sid, getattr(ctx, "engine", None)
            )
        except R.RoomRefused as exc:
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": CONFINEMENT_ROOM_REFUSED},
                error=f"Nothing was run: {exc}.",
            )
        if spec is not None:
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": CONFINEMENT_ROOM_REFUSED},
                error=(
                    f"Nothing was run: this session runs in a sealed room, so "
                    f"`{tool_name}` cannot run on this PC."
                ),
            )
        try:
            fence = await asyncio.to_thread(_fence.fenced_spec, sid, getattr(ctx, "engine", None))
        except _fence.FenceRefused as exc:
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": _fence.CONFINEMENT_REFUSED},
                error=_fence.REFUSED.format(why=str(exc).strip().rstrip(".")),
            )
        if fence is not None:
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": _fence.CONFINEMENT_REFUSED},
                error=(
                    f"Nothing was run: this session runs behind a Windows fence, so "
                    f"`{tool_name}` cannot run directly on this PC."
                ),
            )

    config = getattr(ctx, "config", None)
    prefer = getattr(config, "sandbox_runtime", "native") or "native"
    if prefer == "docker" or isolate:
        data: dict[str, Any] = {"confinement": "refused"}
        if isolate:
            data["low_trust"] = True
        return ToolResult(
            ok=False,
            output="",
            data=data,
            error=(
                f"Nothing was run: this session requires isolated sandbox execution, "
                f"so `{tool_name}` cannot run directly on this PC."
            ),
        )
    return None


async def execute_confined_script(
    language: str,
    code: str,
    cwd: "Path",
    timeout_s: int,
    ctx: ToolContext,
    *,
    isolate: bool = False,
) -> ToolResult:
    """C8-A2 (P0): Run a saved Code Lab script through ``RunCodeTool``'s full
    confinement ladder (tryout sealed room, build sealed room, Windows fence,
    Docker runtime, and low-trust ``_isolate``) inside ``cwd`` without saving a
    duplicate artifact."""
    cwd_path = Path(cwd)
    await asyncio.to_thread(cwd_path.mkdir, parents=True, exist_ok=True)
    run_ctx = _dc_replace(ctx, workspace=cwd_path)
    runner = RunCodeTool(sink=None)
    run_args: dict[str, Any] = {
        "language": language,
        "code": code,
        "keep": False,
        "timeout_s": timeout_s,
        "filename": f"rerun_{int(time.time() * 1000)}",
    }
    if isolate:
        run_args["_isolate"] = True
    return await runner.execute(run_args, run_ctx)


def _python_interpreter() -> "str | None":
    """A REAL python interpreter: the running one when not frozen, else the
    first on PATH. None = honestly unavailable (frozen install, no python)."""
    if not getattr(sys, "frozen", False):
        return sys.executable
    import shutil

    return shutil.which("python") or shutil.which("python3")


_LANGS = {
    "python": {"suffix": ".py"},
    "powershell": {"suffix": ".ps1"},
    "bash": {"suffix": ".sh"},
}


class ScriptRunFailed(Exception):
    """Execution could not be attempted (no interpreter, timeout, missing exe).

    Carries a human-readable reason; the caller decides whether that is a tool
    error or an HTTP 400/503.
    """


def script_argv(language: str, script: "Path") -> list[str]:
    """The argv that runs ``script``. Raises :class:`ScriptRunFailed` when the
    interpreter honestly isn't on this machine (frozen install with no Python)."""
    if language == "python":
        interp = _python_interpreter()
        if not interp:
            raise ScriptRunFailed(
                "no Python interpreter on this machine (packaged install) — use "
                "language 'powershell' instead, or install Python and retry"
            )
        return [interp, str(script)]
    if language == "powershell":
        exe = "powershell" if sys.platform == "win32" else "pwsh"
        return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                "Bypass", "-File", str(script)]
    return ["bash", str(script)]


def _linux_script_command(language: str, rel_posix: str) -> str:
    """Command string to execute ``rel_posix`` inside a Linux sealed room or
    Docker container mounted at the workspace."""
    quoted = shlex.quote(rel_posix)
    if language == "python":
        return f"if command -v python3 >/dev/null 2>&1; then python3 {quoted}; else python {quoted}; fi"
    return f"bash {quoted}"


async def _run_captured(
    argv: list[str],
    cwd: "Path",
    timeout: int,
    *,
    fence: "dict[str, Any] | None" = None,
) -> "tuple[int, str, str]":
    """Run ``argv`` and return ``(returncode, stdout, stderr)`` as text -- the
    ONE capture both script paths share (v1.288.0, agents-01/-09). Raises
    ``subprocess.TimeoutExpired`` on a timeout, as it always has.

    Same capture as ``NativeSandbox.run``: BYTES decoded by the sandbox's one
    decode (``text=True`` let a single byte the locale codec could not map --
    PowerShell's OEM 0x90 for "É" -- kill ``communicate()``'s reader thread
    and return ``""`` with exit 0), ``stdin=DEVNULL`` (a ``Read-Host`` or
    ``input()`` reads EOF at once instead of parking on the daemon's
    never-written stdin for the whole timeout), and ``child_env`` (Python
    children print UTF-8; no secret of the daemon's, its install token
    among them, reaches model-written code). v1.333.0: through ``procs.run_async`` -- a timeout
    kills the script's whole tree, and so does a cancelled await (Stop, a
    tool deadline) instead of leaving it running to its own timeout. A
    script can open a window (tkinter, ``webbrowser.open``), so it gets the
    shell's ``keep_windows`` rule: what shows the user a window survives,
    and what a FINISHED script left running hidden lives until the owning
    session's run ends (``procs.owned_by`` / ``procs.end_session``)."""
    # Worked out in a worker thread (a regex per variable is not work for the
    # event loop); ``child_env`` drops the daemon's install token and every
    # other secret, so model-written code never sees them.
    env = await asyncio.to_thread(child_env, None)
    extra: dict[str, Any] = {}
    if fence is not None:
        from ..sandbox import fence as _fence

        fenced = await asyncio.to_thread(_fence.run_args, fence, env)
        env = fenced["env"]
        extra["low_integrity"] = True
    res = await procs.run_async(
        argv, cwd=cwd, env=env, timeout=timeout,
        no_window=False, keep_windows=True, **extra,
    )
    res.check_timeout()
    # Decoded in a worker thread: scoring a large non-UTF-8 output is not
    # work for the event loop.
    return await asyncio.to_thread(
        lambda: (res.returncode, _as_text(res.stdout), _as_text(res.stderr))
    )


async def execute_script(
    language: str, code: str, cwd: "Path", timeout_s: int = 60
) -> "tuple[int, str]":
    """Write ``code`` to a temp script under ``cwd`` and run it; return
    ``(exit_code, combined_output)``.

    The RE-RUN path (Code Lab). It differs from :class:`RunCodeTool` only in
    file handling — the tool honors ``keep`` and names the script, while a
    re-run always writes a throwaway file because the source of truth is the
    stored record. Everything that MUST agree between them is shared code:
    :func:`script_argv` for interpreter detection, ``_MAX_TIMEOUT`` for the
    ceiling, ``_MAX_OUTPUT`` for the cap.
    """
    if language not in _LANGS:
        raise ScriptRunFailed(f"language must be one of {', '.join(_LANGS)}")
    if not (code or "").strip():
        raise ScriptRunFailed("code is required")
    timeout = min(max(int(timeout_s or 60), 1), _MAX_TIMEOUT)
    cwd = Path(cwd)
    import uuid as _uuid

    from .base import _is_link_or_junction, safe_path

    def _prepare_rerun_script() -> tuple[Path, Path]:
        ws_root = safe_path(cwd, ".")
        ws_root.mkdir(parents=True, exist_ok=True)
        fname = f".rerun_{int(time.time() * 1000)}_{_uuid.uuid4().hex[:8]}{_LANGS[language]['suffix']}"
        cand = ws_root / fname
        if _is_link_or_junction(cand):
            raise ScriptRunFailed("script target cannot be a symbolic link or junction")
        checked = safe_path(ws_root, fname)
        checked.write_text(code, encoding="utf-8")
        return ws_root, checked

    try:
        ws_root, script = await asyncio.to_thread(_prepare_rerun_script)
    except PermissionError as exc:
        raise ScriptRunFailed(str(exc)) from exc
    try:
        argv = script_argv(language, script)

        try:
            rc, out, err = await _run_captured(argv, ws_root, timeout)
        except subprocess.TimeoutExpired:
            raise ScriptRunFailed(f"script timed out after {timeout}s")
        except FileNotFoundError:
            raise ScriptRunFailed(f"{argv[0]} is not available on this machine")
    finally:
        await asyncio.to_thread(script.unlink, missing_ok=True)  # the SOURCE lives in the store, not on disk
    combined = out + (("\n[stderr]\n" + err) if err.strip() else "")
    if len(combined) > _MAX_OUTPUT:
        combined = combined[:_MAX_OUTPUT] + f"\n[output clipped at {_MAX_OUTPUT} chars]"
    return rc, combined


class RunCodeTool(Tool):
    name = "run_code"
    reversibility = Reversibility.IRREVERSIBLE  # a script can do anything
    returns_untrusted_content = True  # its output may echo untrusted file text
    preflight_state_tests = ()

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b + C15-A7: check where ``run_code`` would write its script
        (workspace policy, top-down link/junction escape, and Client Wall)
        without creating folders or writing files on disk."""
        from ..core import fs_policy
        from .base import _is_link_or_junction, safe_path

        if ctx.workspace is None:
            return "no workspace folder is set for running scripts"
        try:
            ws_root = safe_path(Path(ctx.workspace), ".")
            if fs_policy.is_protected_path(str(ws_root)):
                return "That folder holds protected files and cannot be used to run scripts."
            allowed, reason = fs_policy.fs_read_ok(str(ws_root))
            if not allowed:
                return reason or "That folder isn't one Jarvis may read."

            from .builtins import _builtins_wall_context, _builtins_wall_path_ok

            wall_active, wall_turn, wall_cmap, wall_err, _check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    return wall_err
                if not _builtins_wall_path_ok(ws_root, wall_turn, wall_cmap, is_dir=True):
                    return "That folder belongs to a client and cannot be accessed here."

            keep = bool(args.get("keep", False)) if isinstance(args, dict) else False
            folder_name = "scripts" if keep else ".scratch"
            if _is_link_or_junction(ws_root / folder_name):
                return f"path '{folder_name}' cannot be a symbolic link or junction"
            folder = safe_path(ws_root, folder_name)

            lang = str(args.get("language", "python") if isinstance(args, dict) else "python").strip().lower()
            suffix = _LANGS.get(lang, _LANGS["python"])["suffix"]
            raw_name = str(args.get("filename", "") if isinstance(args, dict) else "")
            stem = "".join(ch for ch in raw_name if ch.isalnum() or ch in "._-").strip("._") or "run_preflight"
            base_first = stem.split(".", 1)[0].strip().lower()
            if base_first in (
                "con", "prn", "aux", "nul",
                *(f"com{n}" for n in range(1, 10)),
                *(f"lpt{n}" for n in range(1, 10)),
            ):
                stem = f"s_{stem}"
            fname = stem if stem.endswith(suffix) else stem + suffix
            if _is_link_or_junction(folder / fname):
                return f"path '{folder_name}/{fname}' cannot be a symbolic link or junction"
            script = safe_path(ws_root, f"{folder_name}/{fname}")
            if wall_active and not _builtins_wall_path_ok(script, wall_turn, wall_cmap, is_dir=False):
                return "That script path belongs to a client and cannot be written here."
        except (PermissionError, ValueError, OSError) as exc:
            return str(exc) or "the script path cannot be written there"
        return ""
    description = (
        "Write and execute a small DISPOSABLE script when no other tool can "
        "reliably do the job (odd file formats, bulk transforms, gnarly "
        "parsing). CHECK code_search FIRST — you or another agent may have "
        "already written and proven a script for this; reusing it beats "
        "re-deriving it. Languages: python (needs an interpreter on the machine), "
        "powershell (always available on Windows), bash. Runs inside the "
        "workspace with a timeout; the script is deleted after the run unless "
        "keep=true (then it stays under scripts/ for ongoing use). It runs "
        "without this app's keys and sign-ins in its environment. Every run is "
        "SAVED so the user can find and re-run it later — always pass 'purpose' "
        "(one plain sentence about what this script is for) and a readable "
        "'filename', because they become the script's card in the user's "
        "'What agents made' page. If the script SOLVED a hard problem, save the "
        "approach + code as a skill with skill_create too."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "language": {"type": "string", "enum": list(_LANGS)},
            "code": {"type": "string"},
            "purpose": {
                "type": "string",
                "description": (
                    "One plain sentence: what this script is for and why you ran "
                    "it (e.g. 'Rename the 400 scanned invoices to INV-<date>.pdf'). "
                    "Shown to the user as this script's use case."
                ),
            },
            "keep": {
                "type": "boolean",
                "description": "Keep the script under scripts/ (default: delete after run)",
            },
            "filename": {"type": "string", "description": "Script name when kept"},
            "timeout_s": {"type": "integer", "description": "Seconds (default 60, max 300)"},
        },
        "required": ["language", "code"],
    }

    def __init__(self, sink: "CodeArtifactSink | None" = None) -> None:
        #: Called after every COMPLETED run — see :data:`CodeArtifactSink` for
        #: the signature. The platform wires this to the Code Lab store so the
        #: script outlives the session workspace it ran in. A failing sink never
        #: breaks a run: the agent's task matters more than the bookkeeping.
        self._sink = sink

    def _record(
        self,
        name: str,
        lang: str,
        code: str,
        ctx: ToolContext,
        rc: int,
        output: str,
        purpose: str = "",
    ) -> None:
        if self._sink is None:
            return
        # C8-A2 (P0): Mask secrets before handing code/purpose/output to the
        # durable Code Lab sink, and carry Local-only + workspace provenance
        # via ContextVar so platform.py's sink stamps the row cleanly.
        safe_code = mask_code_text(code)
        safe_output = mask_code_text(output)
        safe_purpose = mask_code_text(purpose)
        lo_flag = bool(getattr(ctx, "local_only", False))
        if not lo_flag:
            try:
                from ..providers import egress as _egress

                sc = _egress.current_scope()
                lo_flag = bool(sc.on or sc.unread)
            except Exception:  # noqa: BLE001 — fail closed
                lo_flag = True
        ws_raw = getattr(ctx, "workspace", None)
        origin_folder = str(ws_raw) if ws_raw else ""
        tok = _RUNCODE_SAVE_CTX.set((lo_flag, origin_folder))
        try:
            # v1.200.0: chat runs as session_id="chat" (not a Session row), so
            # the sink's inheritance can't scope chat-made scripts — the ctx
            # carries the resolved project instead. The kwarg is passed ONLY
            # when a project is actually set: this except-block SWALLOWS sink
            # errors, so an unconditional kwarg against an older 7-arg sink
            # double would TypeError silently and kill persistence (the pixio
            # sink learned the same lesson in this wave).
            pid = getattr(ctx, "project_id", None)
            extra = {"project_id": pid} if pid else {}
            self._sink(
                name, lang, safe_code, getattr(ctx, "session_id", None), rc, safe_output, safe_purpose,
                **extra,
            )
        except Exception:  # noqa: BLE001 — bookkeeping never breaks the task
            pass
        finally:
            _RUNCODE_SAVE_CTX.reset(tok)

    @staticmethod
    def _write_script(
        ws: Path,
        lang: str,
        code: str,
        keep: bool,
        raw_name: str,
        ctx: "ToolContext | None" = None,
    ) -> Path:
        """C15-A7 (P1): Validate workspace + scripts/.scratch folder and target
        script via ``safe_path``, top-down symlink/junction checks,
        ``fs_policy.fs_read_ok``, and Client Wall before writing. Appends a
        unique nonce for ``keep=False`` so concurrent calls cannot clobber or
        unlink each other's script. BLOCKING: call via ``asyncio.to_thread``."""
        import uuid as _uuid

        from ..core import fs_policy
        from .base import _is_link_or_junction, safe_path

        ws_root = safe_path(ws, ".")
        if fs_policy.is_protected_path(str(ws_root)):
            raise PermissionError("That folder holds protected files and cannot be used to run scripts.")
        allowed, reason = fs_policy.fs_read_ok(str(ws_root))
        if not allowed:
            raise PermissionError(reason or "That folder isn't one Jarvis may read.")

        wall_active = False
        wall_turn: Any = None
        wall_cmap: Any = None
        if ctx is not None:
            from .builtins import _builtins_wall_context, _builtins_wall_path_ok

            wall_active, wall_turn, wall_cmap, wall_err, _check_text = _builtins_wall_context(ctx)
            if wall_active:
                if wall_err:
                    raise PermissionError(wall_err)
                if not _builtins_wall_path_ok(ws_root, wall_turn, wall_cmap, is_dir=True):
                    raise PermissionError("That folder belongs to a client and cannot be accessed here.")

        folder_name = "scripts" if keep else ".scratch"
        folder_raw = ws_root / folder_name
        if _is_link_or_junction(folder_raw):
            raise PermissionError(
                f"path '{folder_name}' cannot be a symbolic link or junction"
            )
        folder = safe_path(ws_root, folder_name)
        folder.mkdir(parents=True, exist_ok=True)
        if _is_link_or_junction(folder):
            raise PermissionError(
                f"path '{folder_name}' cannot be a symbolic link or junction"
            )

        stem = "".join(ch for ch in raw_name if ch.isalnum() or ch in "._-").strip(
            "._"
        ) or f"run_{int(time.time())}"
        base_first = stem.split(".", 1)[0].strip().lower()
        if base_first in (
            "con", "prn", "aux", "nul",
            *(f"com{n}" for n in range(1, 10)),
            *(f"lpt{n}" for n in range(1, 10)),
        ):
            stem = f"s_{stem}"
        suffix = _LANGS[lang]["suffix"]
        if not keep:
            stem_no_suf = stem[: -len(suffix)] if stem.endswith(suffix) else stem
            fname = f"{stem_no_suf or 'run'}_{_uuid.uuid4().hex[:8]}{suffix}"
        else:
            fname = stem if stem.endswith(suffix) else stem + suffix

        script_raw = folder / fname
        if _is_link_or_junction(script_raw):
            raise PermissionError(
                f"path '{folder_name}/{fname}' cannot be a symbolic link or junction"
            )
        script = safe_path(ws_root, f"{folder_name}/{fname}")
        if ctx is not None and wall_active:
            from .builtins import _builtins_wall_path_ok

            if not _builtins_wall_path_ok(script, wall_turn, wall_cmap, is_dir=False):
                raise PermissionError("That script path belongs to a client and cannot be written here.")
        script.write_text(code, encoding="utf-8")
        return script

    async def _finish(
        self,
        rc: int,
        out: str,
        err: str,
        *,
        lang: str,
        code: str,
        script: Path,
        keep: bool,
        ctx: ToolContext,
        purpose: str,
        confinement: "str | None" = None,
    ) -> ToolResult:
        combined = out + (("\n[stderr]\n" + err) if err.strip() else "")
        if len(combined) > _MAX_OUTPUT:
            combined = combined[:_MAX_OUTPUT] + f"\n[output clipped at {_MAX_OUTPUT} chars]"
        kept_rel = f"scripts/{script.name}" if keep else None
        # The script file is gone (or dies with the workspace) — persist the
        # SOURCE so it stays browsable + re-runnable from the Artifacts page.
        await asyncio.to_thread(  # v1.226.0: SQLite write off the loop
            self._record,
            script.stem, lang, code, ctx, rc, combined,
            purpose=purpose,
        )
        header = f"exit {rc}" + (f" · kept {kept_rel}" if kept_rel else " · script discarded")
        data: dict[str, Any] = {"exit_code": rc, "kept": kept_rel, "language": lang}
        if confinement is not None:
            data["confinement"] = confinement
        return ToolResult(
            ok=rc == 0,
            output=f"{header}\n{combined}".strip(),
            error=None if rc == 0 else f"script exited {rc}: {err.strip()[:400] or out.strip()[:400]}",
            data=data,
        )

    async def _run_in_sealed_room(
        self,
        lang: str,
        code: str,
        ws: Path,
        keep: bool,
        raw_name: str,
        timeout: int,
        purpose: str,
        ctx: ToolContext,
        spec: dict[str, Any],
    ) -> ToolResult:
        """Run ``run_code`` inside the session's sealed room (``sandbox/room``).
        Never falls back to host execution; PowerShell is refused cleanly since
        the sealed room is Linux."""
        from ..sandbox import room as R
        from ..sandbox.shell_tool import CONFINEMENT_ROOM, CONFINEMENT_ROOM_REFUSED

        def _refusal(words: str) -> ToolResult:
            return ToolResult(
                ok=False, output="", data={"confinement": CONFINEMENT_ROOM_REFUSED}, error=words
            )

        if lang == "powershell":
            return _refusal(
                "Nothing was run: this session runs in a sealed Linux room, so "
                "PowerShell scripts cannot run here — use language 'python' or 'bash' instead."
            )

        try:
            script = await asyncio.to_thread(self._write_script, ws, lang, code, keep, raw_name, ctx)
        except PermissionError as exc:
            return ToolResult(ok=False, error=str(exc))
        rel = script.relative_to(ws.resolve()).as_posix()
        command = _linux_script_command(lang, rel)
        _lock = threading.Lock()
        _box: dict[str, Any] = {"proc": None, "cancelled": False}

        def _published(proc: Any) -> bool:
            with _lock:
                _box["proc"] = proc
                return bool(_box["cancelled"])

        def _was_cancelled() -> bool:
            with _lock:
                return bool(_box["cancelled"])

        home = getattr(getattr(ctx, "config", None), "home", None)

        def _go() -> Any:
            try:
                return R.run_sealed(
                    ctx.session_id, spec, command, cwd=ws, timeout=timeout, home=home,
                    engine=getattr(ctx, "engine", None), on_spawn=_published, cancelled=_was_cancelled,
                )
            except R.RoomRefused as exc:
                return str(exc)

        try:
            with procs.owned_by(ctx.session_id):
                got = await asyncio.to_thread(_go)
        except asyncio.CancelledError:
            with _lock:
                _box["cancelled"] = True
                proc = _box["proc"]
            if proc is not None:
                try:
                    await asyncio.shield(asyncio.to_thread(procs.kill_tree, proc))
                except asyncio.CancelledError:
                    pass
            raise
        finally:
            if not keep:
                script.unlink(missing_ok=True)

        if isinstance(got, str):
            logger.warning("a sealed session's run_code was refused: its room could not start")
            return _refusal(R.REFUSED.format(why=got.rstrip(".")))
        if got.timed_out:
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": CONFINEMENT_ROOM},
                error=f"script timed out after {timeout}s",
            )
        return await self._finish(
            got.returncode, got.stdout, got.stderr,
            lang=lang, code=code, script=script, keep=keep, ctx=ctx, purpose=purpose,
            confinement=CONFINEMENT_ROOM,
        )

    async def _run_in_docker(
        self,
        lang: str,
        code: str,
        ws: Path,
        keep: bool,
        raw_name: str,
        timeout: int,
        purpose: str,
        ctx: ToolContext,
        *,
        sandbox: Any = None,
        image: "str | None" = None,
        confinement: str = "sandbox",
        tryout_rid: str = "",
    ) -> ToolResult:
        """Run ``run_code`` inside a Docker container (either configured
        ``sandbox_runtime="docker"`` / low-trust isolation, or a skill tryout
        room)."""
        from ..sandbox.docker_runtime import DockerSandbox
        from ..sandbox.policy import SandboxPolicy

        if sandbox is None:
            policy = SandboxPolicy.from_config(getattr(getattr(ctx, "config", None), "sandbox", {}))
            if tryout_rid:
                policy = SandboxPolicy(
                    internet="deny", memory_mb=policy.memory_mb,
                    cpu_seconds=policy.cpu_seconds, timeout_s=policy.timeout_s,
                )
            sandbox = DockerSandbox(policy, image=image) if image else DockerSandbox(policy)

        try:
            script = await asyncio.to_thread(self._write_script, ws, lang, code, keep, raw_name, ctx)
        except PermissionError as exc:
            return ToolResult(ok=False, error=str(exc))
        rel = script.relative_to(ws.resolve()).as_posix()
        command = _linux_script_command(lang, rel)
        _lock = threading.Lock()
        _box: dict[str, Any] = {"proc": None, "cancelled": False}

        def _published(proc: Any) -> bool:
            with _lock:
                _box["proc"] = proc
                return bool(_box["cancelled"])

        def _was_cancelled() -> bool:
            with _lock:
                return bool(_box["cancelled"])

        seams: dict[str, Any] = (
            {"on_spawn": _published, "cancelled": _was_cancelled}
            if type(sandbox).run is DockerSandbox.run else {}
        )
        try:
            with procs.owned_by(ctx.session_id):
                got = await asyncio.to_thread(
                    sandbox.run, command, cwd=ws, timeout=timeout, **seams
                )
        except asyncio.CancelledError:
            with _lock:
                _box["cancelled"] = True
                proc = _box["proc"]
            if proc is not None:
                try:
                    await asyncio.shield(asyncio.to_thread(procs.kill_tree, proc))
                except asyncio.CancelledError:
                    pass
            raise
        finally:
            if not keep:
                script.unlink(missing_ok=True)

        if tryout_rid:
            from ..skills import tryout as _tryout

            if _tryout.is_room_failure(got):
                _tryout.note_room_failure(tryout_rid)
        if got.timed_out:
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": confinement},
                error=f"script timed out after {timeout}s",
            )
        return await self._finish(
            got.returncode, got.stdout, got.stderr,
            lang=lang, code=code, script=script, keep=keep, ctx=ctx, purpose=purpose,
            confinement=confinement,
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        lang = str(args.get("language", "")).strip().lower()
        code = str(args.get("code") or "")
        if lang not in _LANGS:
            return ToolResult(
                ok=False, error=f"language must be one of {', '.join(_LANGS)}"
            )
        if not code.strip():
            return ToolResult(ok=False, error="code is required")
        keep = bool(args.get("keep"))
        timeout = min(max(int(args.get("timeout_s") or 60), 1), _MAX_TIMEOUT)
        raw_name = str(args.get("filename") or "").strip()
        purpose = str(args.get("purpose") or "").strip()
        ws = Path(ctx.workspace)

        # 1. Skill tryouts run only inside the tryout's sealed room.
        rid = str(getattr(ctx, "rehearsal_id", "") or "")
        sid = str(getattr(ctx, "session_id", "") or "")
        tryout_id = rid if rid.startswith("tryout-") else (sid if sid.startswith("tryout-") else "")
        if tryout_id:
            from ..sandbox.shell_tool import CONFINEMENT_ROOM, CONFINEMENT_ROOM_REFUSED
            from ..skills import tryout as _tryout

            image = _tryout.room_image(tryout_id)
            if not image:
                return ToolResult(
                    ok=False, output="",
                    data={"confinement": CONFINEMENT_ROOM_REFUSED},
                    error="Nothing was run: a skill's try runs commands only in the sealed room.",
                )
            if lang == "powershell":
                return ToolResult(
                    ok=False, output="",
                    data={"confinement": CONFINEMENT_ROOM_REFUSED},
                    error=(
                        "Nothing was run: a skill's try runs only in the Linux sealed room, "
                        "so PowerShell scripts cannot run here — use language 'python' or 'bash' instead."
                    ),
                )
            return await self._run_in_docker(
                lang, code, ws, keep, raw_name, timeout, purpose, ctx,
                image=image, confinement=CONFINEMENT_ROOM, tryout_rid=tryout_id,
            )

        # 2. Sealed room / Windows fence (same checks as SandboxedShellTool).
        from ..harness.command_env import is_build_call

        build_now = is_build_call(ctx.session_id)
        fence: "dict[str, Any] | None" = None
        if build_now:
            from ..sandbox import fence as _fence
            from ..sandbox import room as R
            from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

            try:
                spec = await asyncio.to_thread(
                    R.sealed_spec_or_refuse, ctx.session_id, getattr(ctx, "engine", None)
                )
            except R.RoomRefused as exc:
                return ToolResult(
                    ok=False,
                    output="",
                    data={"confinement": CONFINEMENT_ROOM_REFUSED},
                    error=f"Nothing was run: {exc}.",
                )
            if spec is not None:
                return await self._run_in_sealed_room(
                    lang, code, ws, keep, raw_name, timeout, purpose, ctx, spec
                )
            try:
                fence = await asyncio.to_thread(_fence.fenced_spec, ctx.session_id, getattr(ctx, "engine", None))
            except _fence.FenceRefused as exc:
                return ToolResult(
                    ok=False, output="",
                    data={"confinement": _fence.CONFINEMENT_REFUSED},
                    error=_fence.REFUSED.format(why=str(exc).strip().rstrip(".")),
                )

        # 3. Docker confinement when configured (`sandbox_runtime == "docker"`)
        #    or mandatory isolation (`_isolate`).
        config = getattr(ctx, "config", None)
        prefer = getattr(config, "sandbox_runtime", "native") or "native"
        must_isolate = bool(args.get("_isolate")) if isinstance(args, dict) else False
        if must_isolate and prefer != "docker":
            prefer = "docker"
        if prefer == "docker" and (fence is None or must_isolate):
            from ..core.trust import LOW_TRUST_SHELL_REFUSAL
            from ..sandbox.manager import SandboxManager
            from ..sandbox.native import NativeSandbox
            from ..sandbox.policy import SandboxPolicy
            from ..sandbox.shell_tool import CONFINEMENT_SANDBOX

            policy = SandboxPolicy.from_config(getattr(config, "sandbox", {}))
            sandbox = await asyncio.to_thread(SandboxManager(policy, prefer="docker").get)
            if isinstance(sandbox, NativeSandbox):
                if must_isolate:
                    return ToolResult(
                        ok=False, output="",
                        data={"confinement": "refused", "low_trust": True},
                        error=LOW_TRUST_SHELL_REFUSAL,
                    )
                return ToolResult(
                    ok=False, output="",
                    data={"confinement": "refused"},
                    error=(
                        "Nothing was run: sandbox runtime is set to Docker, "
                        "but Docker/Podman is not reachable on this machine."
                    ),
                )
            if lang == "powershell":
                return ToolResult(
                    ok=False, output="",
                    data={"confinement": "refused"},
                    error=(
                        "Nothing was run: PowerShell scripts cannot run in the Docker Linux "
                        "sandbox — use language 'python' or 'bash' instead."
                    ),
                )
            return await self._run_in_docker(
                lang, code, ws, keep, raw_name, timeout, purpose, ctx,
                sandbox=sandbox, confinement=CONFINEMENT_SANDBOX,
            )

        # 4. Native (or Windows-fenced) host execution.
        # Guard against a sealed room turning on concurrently for a build session.
        pc_token: "int | None" = 0
        _room_lock = threading.Lock()
        _room_box: dict[str, Any] = {"proc": None, "cancelled": False, "room_on": False}
        if build_now:
            from ..sandbox import room as _room
            from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED, ROOM_TURNED_ON

            def _stop_for_room() -> None:
                with _room_lock:
                    _room_box["cancelled"] = True
                    _room_box["room_on"] = True
                    proc_now = _room_box["proc"]
                if proc_now is not None:
                    procs.kill_tree(proc_now)

            pc_token = _room.pc_command_begin(ctx.session_id, _stop_for_room)
            if pc_token is None:
                try:
                    spec_late = await asyncio.to_thread(
                        _room.sealed_spec_or_refuse, ctx.session_id, getattr(ctx, "engine", None)
                    )
                except _room.RoomRefused as exc:
                    return ToolResult(
                        ok=False,
                        output="",
                        data={"confinement": CONFINEMENT_ROOM_REFUSED},
                        error=f"Nothing was run: {exc}.",
                    )
                if spec_late is not None:
                    return await self._run_in_sealed_room(
                        lang, code, ws, keep, raw_name, timeout, purpose, ctx, spec_late
                    )
                pc_token = _room.pc_command_begin(ctx.session_id, _stop_for_room)
                if pc_token is None:
                    return ToolResult(
                        ok=False, output="",
                        data={"confinement": CONFINEMENT_ROOM_REFUSED},
                        error=ROOM_TURNED_ON,
                    )

        def _sweep_after() -> None:
            from ..harness.command_env import build_session_of
            from ..harness.sealed_session import end_pc_work
            from ..sandbox import room as _room

            _room.pc_command_end(ctx.session_id, pc_token)
            try:
                if _room.sealed_spec(ctx.session_id, getattr(ctx, "engine", None)) is not None:
                    end_pc_work(build_session_of(ctx.session_id))
            except Exception:  # noqa: BLE001 — never hides the script's own result
                logger.warning("what a script left on the PC could not be checked", exc_info=True)

        try:
            script = await asyncio.to_thread(self._write_script, ws, lang, code, keep, raw_name, ctx)
        except PermissionError as exc:
            if build_now:
                await asyncio.shield(asyncio.to_thread(_sweep_after))
            return ToolResult(ok=False, error=str(exc))

        # Shared with the Code Lab re-run endpoint, so interpreter detection
        # (and the honest "no Python on a frozen install" message) can never
        # drift between the two paths.
        try:
            argv = script_argv(lang, script)
        except ScriptRunFailed as exc:
            script.unlink(missing_ok=True)
            if build_now:
                await asyncio.shield(asyncio.to_thread(_sweep_after))
            return ToolResult(ok=False, error=str(exc))

        from ..sandbox import fence as _fence

        try:
            # What a finished script leaves running (a server it started on
            # purpose) belongs to this session until its run ends.
            with procs.owned_by(ctx.session_id):
                if build_now:
                    env = await asyncio.to_thread(child_env, None)
                    extra: dict[str, Any] = {}
                    if fence is not None:
                        fenced = await asyncio.to_thread(_fence.run_args, fence, env)
                        env = fenced["env"]
                        extra["low_integrity"] = True

                    def _published(proc: Any) -> bool:
                        with _room_lock:
                            _room_box["proc"] = proc
                            return bool(_room_box["cancelled"])

                    def _was_cancelled() -> bool:
                        with _room_lock:
                            return bool(_room_box["cancelled"])

                    try:
                        res = await asyncio.to_thread(
                            procs.run,
                            argv,
                            cwd=ws,
                            env=env,
                            timeout=timeout,
                            no_window=False,
                            keep_windows=True,
                            on_spawn=_published,
                            cancelled=_was_cancelled,
                            **extra,
                        )
                    except asyncio.CancelledError:
                        with _room_lock:
                            _room_box["cancelled"] = True
                            proc = _room_box["proc"]
                        if proc is not None:
                            try:
                                await asyncio.shield(asyncio.to_thread(procs.kill_tree, proc))
                            except asyncio.CancelledError:
                                pass
                        raise
                    res.check_timeout()
                    rc, out, err = await asyncio.to_thread(
                        lambda: (res.returncode, _as_text(res.stdout), _as_text(res.stderr))
                    )
                else:
                    rc, out, err = await _run_captured(argv, ws, timeout, fence=fence)
        except (procs.FenceRefused, _fence.FenceRefused) as exc:
            if not keep:
                script.unlink(missing_ok=True)
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": _fence.CONFINEMENT_REFUSED},
                error=_fence.REFUSED.format(why=str(exc).strip().rstrip(".")),
            )
        except subprocess.TimeoutExpired:
            if not keep:
                script.unlink(missing_ok=True)
            return ToolResult(ok=False, error=f"script timed out after {timeout}s")
        except FileNotFoundError:
            script.unlink(missing_ok=True)
            return ToolResult(
                ok=False, error=f"{argv[0]} is not available on this machine"
            )
        except Exception as exc:  # noqa: BLE001 — report, never crash the loop
            if not keep:
                script.unlink(missing_ok=True)
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        finally:
            if not keep:
                script.unlink(missing_ok=True)
            if build_now:
                await asyncio.shield(asyncio.to_thread(_sweep_after))

        if _room_box.get("room_on"):
            from ..sandbox.shell_tool import ROOM_TURNED_ON

            return ToolResult(
                ok=False,
                output=out or "",
                data={"confinement": "native", "stopped_by_room": True},
                error=ROOM_TURNED_ON,
            )

        confinement = _fence.CONFINEMENT if fence is not None else None
        return await self._finish(
            rc, out, err,
            lang=lang, code=code, script=script, keep=keep, ctx=ctx, purpose=purpose,
            confinement=confinement,
        )
