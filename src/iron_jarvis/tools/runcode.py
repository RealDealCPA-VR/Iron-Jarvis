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
import logging
import shlex
import subprocess
import sys
import threading
import time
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
    cwd.mkdir(parents=True, exist_ok=True)
    script = cwd / f".rerun_{int(time.time() * 1000)}{_LANGS[language]['suffix']}"
    script.write_text(code, encoding="utf-8")
    try:
        argv = script_argv(language, script)

        try:
            rc, out, err = await _run_captured(argv, cwd, timeout)
        except subprocess.TimeoutExpired:
            raise ScriptRunFailed(f"script timed out after {timeout}s")
        except FileNotFoundError:
            raise ScriptRunFailed(f"{argv[0]} is not available on this machine")
    finally:
        script.unlink(missing_ok=True)  # the SOURCE lives in the store, not on disk
    combined = out + (("\n[stderr]\n" + err) if err.strip() else "")
    if len(combined) > _MAX_OUTPUT:
        combined = combined[:_MAX_OUTPUT] + f"\n[output clipped at {_MAX_OUTPUT} chars]"
    return rc, combined


class RunCodeTool(Tool):
    name = "run_code"
    reversibility = Reversibility.IRREVERSIBLE  # a script can do anything
    returns_untrusted_content = True  # its output may echo untrusted file text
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
                name, lang, code, getattr(ctx, "session_id", None), rc, output, purpose,
                **extra,
            )
        except Exception:  # noqa: BLE001 — bookkeeping never breaks the task
            pass

    @staticmethod
    def _write_script(ws: Path, lang: str, code: str, keep: bool, raw_name: str) -> Path:
        folder = ws / ("scripts" if keep else ".scratch")
        folder.mkdir(parents=True, exist_ok=True)
        stem = "".join(ch for ch in raw_name if ch.isalnum() or ch in "._-").strip(
            "._"
        ) or f"run_{int(time.time())}"
        suffix = _LANGS[lang]["suffix"]
        script = folder / (stem if stem.endswith(suffix) else stem + suffix)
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

        script = self._write_script(ws, lang, code, keep, raw_name)
        rel = script.relative_to(ws).as_posix()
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

        script = self._write_script(ws, lang, code, keep, raw_name)
        rel = script.relative_to(ws).as_posix()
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
        if rid.startswith("tryout-"):
            from ..sandbox.shell_tool import CONFINEMENT_ROOM, CONFINEMENT_ROOM_REFUSED
            from ..skills import tryout as _tryout

            image = _tryout.room_image(rid)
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
                image=image, confinement=CONFINEMENT_ROOM, tryout_rid=rid,
            )

        # 2. Sealed room / Windows fence (same checks as SandboxedShellTool).
        from ..harness.command_env import is_build_call

        build_now = is_build_call(ctx.session_id)
        fence: "dict[str, Any] | None" = None
        if build_now:
            from ..sandbox import fence as _fence
            from ..sandbox import room as R

            spec = await asyncio.to_thread(R.sealed_spec, ctx.session_id, getattr(ctx, "engine", None))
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
                spec_late = await asyncio.to_thread(
                    _room.sealed_spec, ctx.session_id, getattr(ctx, "engine", None)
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

        script = self._write_script(ws, lang, code, keep, raw_name)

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
