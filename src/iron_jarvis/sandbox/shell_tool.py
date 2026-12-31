"""Sandboxed ``shell`` tool (§16/§17).

Replaces the Phase 0–3 placeholder ShellTool: runs commands through the
Sandbox Manager (native by default) under the session's sandbox policy. Keeps
``permission_key='shell'`` so it stays gated at ``ask`` (§17).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import threading
from collections import OrderedDict
from typing import Any

from ..core import procs
from ..core.trust import LOW_TRUST_SHELL_REFUSAL
from ..tools.base import Tool, ToolContext, ToolResult
from .base import Sandbox, SandboxResult
from .cmd_guard import semicolon_refusal
from .fence import FenceRefused as _FenceRefused
from .manager import SandboxManager
from .native import (
    NativeSandbox,
    bash_env_description,
    build_env_description,
    scrubbed_env_description,
)
from .policy import SandboxPolicy

logger = logging.getLogger(__name__)

_NO_CONFINEMENT_WARNING = (
    "sandbox: filesystem/host/network policy NOT enforced — "
    "ran on the native runtime (Docker unavailable); "
    "workspace_only/host_access/internet limits are advisory only for this run"
)

#: Compact per-result marker for repeat native-fallback results (v1.205.0).
#: The full paragraph above rode EVERY shell result in a live session — honest
#: once, transcript-burning noise on the other 24. The paragraph renders on
#: the FIRST native-runtime result per session; every later result in that
#: session still carries THIS marker, so per-result truth is preserved while
#: the paragraph appears once.
_COMPACT_ADVISORY = "[native runtime — limits advisory, see first shell result]"

#: ``data["confinement"]`` vocabulary (v1.232.0, audit T5) — ONE word that
#: says how confined the run was, carried by the registry onto the ledger row
#: and the ``tool.executed`` event so a surface can show it without parsing
#: the advisory prose. ``native-unconfined`` is the case the user must see: the
#: policy asked for isolation and the native runtime could not give it.
CONFINEMENT_SANDBOX = "sandbox"
CONFINEMENT_NATIVE_UNCONFINED = "native-unconfined"
CONFINEMENT_NATIVE = "native"
#: 29-a: the command ran in the session's SEALED ROOM (``sandbox/room``) — the
#: only word a night task's record turns into "sealed" from; and the room's
#: own refusal (nothing ran anywhere: the room could not start, or a sealed
#: session's call was refused before it ran).
CONFINEMENT_ROOM = "room"
CONFINEMENT_ROOM_REFUSED = "room-refused"

#: Cap on the per-session advisory memory — same LRU idiom as
#: ``agents/consult_tool._MAX_TRACKED_RUNS`` (move_to_end on touch,
#: ``popitem(last=False)`` to evict). An evicted session honestly sees the
#: full paragraph again rather than leaking memory forever.
_MAX_ADVISED_SESSIONS = 512

#: POSIX commands a model guesses at on Windows when nobody described the
#: environment (the live task tried mv/ls/python/powershell 14 times). All of
#: these are absent from cmd.exe AND from the scrubbed System32 PATH.
_POSIX_ONLY_ON_WINDOWS = frozenset(
    {"mv", "cp", "ls", "rm", "cat", "grep", "chmod", "touch", "which"}
)


#: 29-f: the fence's ledger words (``sandbox/fence``): a command that ran
#: fenced, and one refused before it ran (nothing ran anywhere).
_CONFINEMENT_FENCED = "fenced"
_CONFINEMENT_FENCED_REFUSED = "fenced-refused"


def _fence_refusal(why: str) -> str:
    from .fence import REFUSED

    return REFUSED.format(why=str(why or "").strip().rstrip("."))


#: 29-b (review 2): a command of a coding session was running on the PC when
#: the session's sealed room was turned on: it was stopped.
ROOM_TURNED_ON = (
    "Stopped: the sealed room was turned on for this session while this command ran on your PC. "
    "Run it again to run it in the room."
)


#: C14-C14: bounded retention defaults for distilled raw shell logs under
#: ``<home>/shell-logs/<owner_hash>/``.
_SHELL_LOG_MAX_AGE_S = 7 * 86_400
_SHELL_LOG_MAX_FILES = 50
_SHELL_LOG_MAX_BYTES = 20 * 1024 * 1024


def _prune_shell_logs(
    log_dir: Any,
    *,
    now: float | None = None,
    max_age_s: float = _SHELL_LOG_MAX_AGE_S,
    max_files: int = _SHELL_LOG_MAX_FILES,
    max_bytes: int = _SHELL_LOG_MAX_BYTES,
    keep_name: str = "",
) -> int:
    """Enforce age, file-count, and total-byte caps on a shell-logs owner dir
    (C14-C14). Never follows symlinks; returns count of deleted log files."""
    import time as _time
    from pathlib import Path as _Path

    directory = _Path(log_dir)
    if not directory.is_dir():
        return 0
    now_ts = _time.time() if now is None else float(now)
    entries: list[tuple[float, int, _Path]] = []
    removed = 0
    try:
        with os.scandir(directory) as it:
            for entry in it:
                if not entry.name.endswith(".log") or entry.is_symlink():
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                p = _Path(entry.path)
                if entry.name != keep_name and (now_ts - st.st_mtime) > max_age_s:
                    try:
                        p.unlink()
                        removed += 1
                    except OSError:
                        pass
                    continue
                entries.append((st.st_mtime, st.st_size, p))
    except OSError:
        return removed

    # Keep newest logs first within count and byte caps (always keeping `keep_name`).
    entries.sort(key=lambda row: (row[2].name == keep_name, row[0], row[2].name), reverse=True)
    kept_files = 0
    kept_bytes = 0
    for _mtime, size, p in entries:
        is_keep = p.name == keep_name
        over_count = kept_files >= max_files
        over_bytes = (kept_bytes + size) > max_bytes
        if not is_keep and (over_count or over_bytes):
            try:
                p.unlink()
                removed += 1
            except OSError:
                pass
        else:
            kept_files += 1
            kept_bytes += size
    return removed


def _write_redacted_shell_log(
    home: Any,
    session_id: str,
    raw_text: str,
    *,
    now: float | None = None,
    max_age_s: float = _SHELL_LOG_MAX_AGE_S,
    max_files: int = _SHELL_LOG_MAX_FILES,
    max_bytes: int = _SHELL_LOG_MAX_BYTES,
) -> "str | None":
    """Redact, persist owner-only (0o600 on POSIX), and prune raw distilled
    shell output under ``<home>/shell-logs/<owner_hash>/`` (C14-C14)."""
    import hashlib
    import secrets
    import time as _time
    from pathlib import Path as _Path

    from ..detections.redact import mask as _redact_mask
    from ..tools.base import atomic_write_bytes

    if not home:
        return None
    owner = str(session_id or "local")
    owner_hash = hashlib.sha256(owner.encode("utf-8", "replace")).hexdigest()[:16]
    logs_root = _Path(home) / "shell-logs"
    log_dir = logs_root / owner_hash
    log_dir.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        for d in (logs_root, log_dir):
            try:
                os.chmod(d, 0o700)
            except OSError:
                pass
    now_ts = _time.time() if now is None else float(now)
    fname = f"{int(now_ts)}-{secrets.token_hex(4)}.log"
    target = log_dir / fname
    safe_text = str(_redact_mask(raw_text))
    atomic_write_bytes(target, safe_text.encode("utf-8", "replace"))
    if os.name != "nt":
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    _prune_shell_logs(
        log_dir,
        now=now_ts,
        max_age_s=max_age_s,
        max_files=max_files,
        max_bytes=max_bytes,
        keep_name=fname,
    )
    return str(target)


def runtime_description(os_name: str | None = None, *, build_tools: "tuple[str, ...] | None" = None) -> str:
    """The model-facing ``shell`` description, computed per-OS at registration
    (v1.205.0).

    The runtime is decided PER CALL — ``execute`` builds a ``SandboxManager``
    and ``manager.get()`` probes Docker on every invocation — so the
    description cannot promise one runtime. It keeps today's wording for the
    Docker case and is honest about what the native fallback actually is.

    ``build_tools`` (v1.377.0): a BUILD SESSION's commands run with the
    user's own PATH (``native.build_env``); the native part then names the
    tools really found on it (``native.build_env_tools``). Omitted: the
    scrubbed words, exactly as before.
    """
    native = (
        scrubbed_env_description(os_name) if build_tools is None
        else build_env_description(build_tools, os_name)
    )
    return (
        "Run a shell command inside the sandboxed session workspace "
        "(§16/§17). The runtime is decided per call: when Docker is "
        "available the command runs in an isolated Linux container; "
        "otherwise it runs on the native runtime — "
        + native
    )


#: v1.386.0: what a BASH-WRITTEN command tool (the IJ harness's Claude
#: dialect, ``Bash``) adds when no Git for Windows bash was found and cmd.exe
#: runs its commands: the model was trained on bash, so the differences that
#: break (or, with ``;``, destroy) are named.
NOT_BASH_NOTE = (
    "This is Windows cmd.exe, not bash (no Git for Windows bash was found on this PC): ';' does "
    "not separate commands (use '&&'), there are no heredocs ('<<'), '/dev/null' is 'nul', $VAR "
    "and $(...) are not expanded (%VAR% is), single quotes do not quote, and a trailing '&' does "
    "not start a program in the background (use run_in_background)."
)


def bash_runtime_description(
    found: Any, *, build_tools: "tuple[str, ...] | None" = None, background: str = "",
) -> str:
    """The ``shell`` words for a command written in BASH (v1.386.0) on
    Windows — what really runs it: Git for Windows' bash when ``found`` (a
    ``sandbox/git_bash.GitBash``), else cmd.exe with :data:`NOT_BASH_NOTE`.
    ``build_tools``: a Build session's tools found on the PATH that shell
    sees (``native.build_env_tools``); None = a run with the scrubbed
    environment. Never claims bash when cmd runs, nor cmd when bash runs.
    ``background`` (v1.421.0): how the tool keeps a program running
    (``native.HELPER_BACKGROUND_WORDS`` for a coding session's helper); ""
    keeps the words byte for byte. Only a FOUND bash takes it — a helper's
    words never come through the not-found branch (it then runs cmd and is
    shown the ordinary cmd words)."""
    if found is None:
        return runtime_description("nt", build_tools=build_tools) + " " + NOT_BASH_NOTE
    native = bash_env_description(
        getattr(found, "version", ""), build_tools or (), build=build_tools is not None,
        **({"background": background} if background else {}),
    )
    return (
        "Run a shell command inside the sandboxed session workspace "
        "(§16/§17). The runtime is decided per call: when Docker is "
        "available the command runs in an isolated Linux container; "
        "otherwise it runs on the native runtime — "
        + native
    )


#: The banner an interactive cmd.exe prints (``cmd /c`` in bash, where MSYS
#: turned ``/c`` into ``C:/`` — the line ran nothing).
_CMD_BANNER = "Microsoft Windows [Version"

#: v1.386.0 review: what cmd.exe does with ';' — said when a FAILED cmd line
#: held one (`sleep 2; cat x` -> "invalid time interval '2;'").
SEMICOLON_HINT = (
    "(This shell is Windows cmd.exe: ';' does not separate commands here, so the words after it "
    "went to the command before it. Use '&&' between commands.)"
)


def _posix_guess_hint(command: str, os_name: str | None = None, path: str | None = None) -> str | None:
    """One deterministic line when a FAILED native command starts with a POSIX
    tool that does not exist on this platform (v1.205.0). No model calls; never
    fires on success or on non-POSIX failures; never rewrites the real output.

    v1.386.0 review: only what is TRUE. ``path`` is the PATH the line ran
    with: a tool found on it (Git's ``cp`` on a Build session's PATH) is not
    called missing — the old line told a model whose ``cp`` had RUN that it
    did not exist, and it copied the files a second time. A failed line that
    held an unquoted ';' is told what cmd.exe does with it instead. BLOCKING
    (a PATH lookup)."""
    if (os_name or os.name) != "nt":
        return None
    stripped = command.strip()
    if not stripped:
        return None
    from .cmd_guard import has_unquoted_semicolon

    if has_unquoted_semicolon(stripped):
        return SEMICOLON_HINT
    token = stripped.split(None, 1)[0].strip("\"'").lower()
    if token not in _POSIX_ONLY_ON_WINDOWS:
        return None
    if path is not None:
        import shutil

        try:
            if shutil.which(token, path=path):
                return None
        except Exception:  # noqa: BLE001 — unknown is "found nothing", never a claim
            pass
    return (
        f"('{token}' is a POSIX command; this shell is Windows cmd — the "
        "built-in rename_file/list_files tools cover most file work)"
    )


def _is_isolating(policy: SandboxPolicy) -> bool:
    """True when the policy asks for confinement the native runtime can't give.

    Any of an isolating filesystem, denied host access, or non-``allow``
    network egress means the run *should* go to a real isolating runtime
    (Docker) rather than the best-effort native subprocess (§16/§17).
    """
    return (
        policy.host_access == "deny"
        or policy.internet in {"deny", "ask"}
        or policy.filesystem == "workspace_only"
    )


#: The longest a single ``shell`` call may ask for (v1.364.0): Claude Code's
#: Bash maximum. The registry's own per-call deadline still applies on top.
MAX_TIMEOUT_S = 600.0


def _call_limits(args: dict[str, Any], ctx: ToolContext, policy: SandboxPolicy):
    """``(timeout, working folder, folder relative to the workspace)`` for one
    call, or ``ValueError`` in words (v1.364.0, IJ harness Phase 1).

    ``timeout_s`` absent = the policy's timeout, exactly as before; given, it
    is clamped to 1..600 s. ``cwd`` absent = the workspace; given, it must be
    a folder INSIDE the workspace (the same ``safe_path`` rule every file
    tool obeys) — a ``cwd`` is never a way out of the session's folder."""
    from ..tools.base import safe_path

    timeout = policy.timeout_s
    raw_t = args.get("timeout_s")
    if raw_t is not None:
        if isinstance(raw_t, bool):
            raise ValueError("`timeout_s` must be a number of seconds")
        try:
            timeout = float(raw_t)
        except (TypeError, ValueError):
            raise ValueError(f"`timeout_s` must be a number of seconds, got {raw_t!r}") from None
        if timeout != timeout or timeout <= 0:  # NaN or not positive
            raise ValueError("`timeout_s` must be more than 0 seconds")
        timeout = min(max(timeout, 1.0), MAX_TIMEOUT_S)
    cwd = ctx.workspace
    rel = ""
    raw_cwd = args.get("cwd")
    if raw_cwd is not None and str(raw_cwd).strip() not in ("", "."):
        try:
            cwd = safe_path(ctx.workspace, str(raw_cwd))
        except PermissionError:
            raise ValueError(
                f"`cwd` '{raw_cwd}' is outside the session's folder — commands run "
                "inside it only"
            ) from None
        if not cwd.is_dir():
            raise ValueError(f"`cwd` '{raw_cwd}' is not a folder in the session's workspace")
        try:
            rel = str(cwd.relative_to(ctx.workspace.resolve())).replace("\\", "/")
        except ValueError:
            rel = ""
    return timeout, cwd, rel


class SandboxedShellTool(Tool):
    """Run a shell command inside the sandboxed session workspace (§16)."""

    name = "shell"
    description = "Run a shell command inside the sandboxed session workspace (§16/§17)."
    permission_key = "shell"  # defaults to 'ask' — fail-closed in headless mode
    #: v1.502.0 (north-star D5): what a command prints is OUTSIDE TEXT — it can
    #: `type` any file, print a fetched page or a message — so it is fenced and
    #: scanned, and a flagged print taints the run, as ``read_document`` and
    #: ``run_code`` already are. (A coding session's own files read through
    #: ``read_file``/``grep`` are excepted per result; a command never is.)
    returns_untrusted_content = True
    #: H-31 (review 10): it says when its output is a coding session's own
    #: build and test text (``OWN_SOURCE_KEY``, v1.502.0 D5); declared here,
    #: in code, so the registry keeps it.
    marks_own_source = True
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout_s": {
                "type": "number",
                "description": "Stop the command after this many seconds (default: the sandbox setting, at most 600).",
            },
            "cwd": {
                "type": "string",
                "description": "Folder to run in, relative to the workspace (default: the workspace).",
            },
        },
        "required": ["command"],
    }

    def __init__(self) -> None:
        # OS-honest description, computed once at registration (v1.205.0) —
        # ``spec()`` reads the instance attribute, so the registered tool
        # advertises the real environment instead of the generic class default.
        self.description = runtime_description()
        #: Sessions that have already seen the full native-runtime advisory.
        #: INSTANCE-scoped (platform.py registers exactly one instance), LRU
        #: with the consult_tool idiom so it stays bounded.
        self._advised_sessions: "OrderedDict[str, None]" = OrderedDict()

    def _advisory_line(self, session_id: str) -> str:
        """Full paragraph on a session's FIRST native-fallback result, the
        compact marker on every later one (v1.205.0). Touch-and-evict keeps
        the memory bounded; an evicted session sees the paragraph again."""
        key = str(session_id or "")
        first = key not in self._advised_sessions
        self._advised_sessions[key] = None
        self._advised_sessions.move_to_end(key)
        while len(self._advised_sessions) > _MAX_ADVISED_SESSIONS:
            self._advised_sessions.popitem(last=False)
        return f"[warning] {_NO_CONFINEMENT_WARNING}" if first else _COMPACT_ADVISORY

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        """v1.375.0: while a Build turn works on its own branch, a ``git
        commit`` / ``git push`` / ``gh pr create`` (and the rest of
        ``harness/git_guard``'s list) asks first in every posture, once per
        call, and a command the tool refuses shows no card; None otherwise —
        the ordinary permission verdict decides, exactly as before.
        v1.381.0: and in a turn a PROJECT's or a PLUGIN's Claude Code command
        started with shell lines (or a later turn running one of its lines),
        the command asks first the same way (``harness/command_shell``)."""
        from ..harness.command_shell import tool_check
        from ..harness.git_guard import spend_check_off_loop

        # v1.516.0: the git guard's file checks run off the event loop.
        return await spend_check_off_loop(tool_check, args.get("command") if isinstance(args, dict) else "")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Run the command (:meth:`_run`), then say whose words the output is.

        v1.502.0 (north-star D5, lead review): a command's output is outside
        text, EXCEPT in a session working in its own Git repository. There the
        output is the session's own build, test and git text (the same
        exception ``read_file`` and ``grep`` make, ``tools/builtins.
        own_source_path``): fencing it would let a project's own test output
        (a failing test that prints an injection sample) taint the run, and a
        tainted run loses this very tool. A folder that is not a repository
        (a client's documents) gets no exception: what `type` or `curl`
        prints there is fenced and scanned. A refusal or failure carries Iron
        Jarvis's own words, never a file's."""
        result = await self._run(args, ctx)
        from ..tools.builtins import _as_own_source, is_own_source, own_source_path

        if is_own_source(result):
            return result
        if not result.ok and not (result.output or "").strip():
            return _as_own_source(result)  # our own refusal words only
        if bool(args.get("_isolate")):
            return result
        from ..harness.command_env import is_build_call

        coding_ws = is_build_call(getattr(ctx, "session_id", ""))
        _own_args = (ctx.workspace, ctx.workspace, True) if coding_ws else (ctx.workspace, ctx.workspace)
        if await asyncio.to_thread(own_source_path, *_own_args):
            return _as_own_source(result)
        return result

    async def _run(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # 29-a (R3.9): a SEALED session's commands run in its sealed room and
        # nowhere else — decided here, keyed on the session (never on a model
        # argument), before anything else runs. Every result of a sealed
        # session says so on its ledger row (``confinement`` "room", or
        # "room-refused" when nothing ran).
        # The skill tryouts plan, release D2: a skill's TRY runs its commands
        # in a sealed room of its own (``skills/tryout.room_image``) and
        # nowhere else: never on the PC.
        rid = str(getattr(ctx, "rehearsal_id", "") or "")
        if rid.startswith("tryout-"):
            from ..skills import tryout as _tryout

            image = _tryout.room_image(rid)
            if not image:
                return ToolResult(ok=False, output="", data={"confinement": CONFINEMENT_ROOM_REFUSED},
                                  error="Nothing was run: a skill's try runs commands only in the sealed room.")
            return await self._run_try_room(args, ctx, image)
        from ..harness.command_env import is_build_call

        fence: "dict[str, Any] | None" = None
        if is_build_call(ctx.session_id):
            from . import room as R

            try:
                spec = await asyncio.to_thread(
                    R.sealed_spec_or_refuse, ctx.session_id, getattr(ctx, "engine", None)
                )
            except R.RoomRefused as exc:
                return ToolResult(
                    ok=False, output="", data={"confinement": CONFINEMENT_ROOM_REFUSED},
                    error=f"Nothing was run: {exc}.",
                )
            if spec is not None:
                return await self._run_sealed(args, ctx, spec)
            # 29-f (R5.23): a FENCED session's commands run only fenced (Low
            # integrity, a Job no member leaves) — keyed on the session, never
            # on a model argument; one that cannot start fenced is refused in
            # words and never runs plainly.
            from . import fence as _fence

            try:
                fence = await asyncio.to_thread(_fence.fenced_spec, ctx.session_id, getattr(ctx, "engine", None))
            except _FenceRefused as exc:
                # Review 2: unknown is refused, never run plainly.
                return ToolResult(ok=False, output="", data={"confinement": _CONFINEMENT_FENCED_REFUSED},
                                  error=_fence_refusal(str(exc)))
        # v1.375.0: git the plan rules out on a session's branch (a force
        # push, deleting a branch, a history rewrite — harness/git_guard) is
        # refused before anything runs, whatever the posture.
        from ..harness.git_guard import refusal_off_loop

        refused = await refusal_off_loop(args.get("command") if isinstance(args, dict) else "")
        if refused:
            return ToolResult(ok=False, output="", error=refused)
        policy = SandboxPolicy.from_config(getattr(ctx.config, "sandbox", {}))
        # Honor an optional runtime hint on config without depending on it.
        prefer = getattr(ctx.config, "sandbox_runtime", "native") or "native"
        # A policy that asks for confinement the native runtime can't give is
        # said on the result (F11: "native-unconfined" and the warning below).
        # 29-a (R3.9): it no longer moves commands into Docker by itself. The
        # Docker runtime works in the packaged app now (the engine's own
        # program, ``docker_runtime``), and the DEFAULT policy is isolating,
        # so "prefer Docker when isolating" would have sent every shell
        # command of everyone with Docker Desktop running into a Linux box
        # (a Windows command, an image never downloaded) — a change for
        # someone who did nothing. Only the user's own choice ("Sandbox
        # runtime: Docker") or low trust (below) picks Docker.
        isolating = _is_isolating(policy)
        # LOW TRUST (v1.298.0): the caller — the agent runtime, for a run
        # whose effective trust is low — sets ``args["_isolate"] = True``
        # after the model's own arguments (the model cannot unset it). It
        # makes isolation MANDATORY: Docker is preferred, and a native
        # fallback is REFUSED below instead of advised about. The key is
        # ledgered with the call like any argument.
        must_isolate = bool(args.get("_isolate")) if isinstance(args, dict) else False
        if must_isolate and prefer != "docker":
            prefer = "docker"
        manager = SandboxManager(policy, prefer=prefer)
        # v1.364.0: a per-call timeout and working folder. Checked (and the
        # folder resolved) off the loop, before anything runs.
        try:
            timeout, run_cwd, rel_cwd = await asyncio.to_thread(_call_limits, args, ctx, policy)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))

        # BOTH steps below block, and this coroutine runs on the daemon's single
        # event loop, so they are offloaded together in ONE thread hop (v1.175.0):
        #   * manager.get() probes Docker (ping + info = a socket round-trip to
        #     the Docker daemon, which hangs for seconds when Docker Desktop is
        #     starting or wedged), and
        #   * sandbox.run() is subprocess.run(shell=True) for up to policy
        #     .timeout_s — an ARBITRARY user/model command.
        # Inline, either one freezes every request, WS event delivery, and every
        # other session (the v1.153.1 rule; the four-hour "Daemon offline"
        # outage was `pathlib.is_file`, far cheaper than this). The protected
        # copy of this logic lived in the SHADOWED tools/builtins.ShellTool —
        # platform.py registers THIS class under the same name, so the offload
        # has to be here.
        # A STOP REACHES THE COMMAND (v1.372.0). A cancelled await does not
        # cancel the worker thread (the v1.228.0 trap): Stop on a chat turn, on
        # an agent run or on a Build session's helper used to leave the
        # command running until its own timeout. The native runtime publishes
        # the child's handle here (``procs.run``'s ``on_spawn`` / ``cancelled``
        # seams — ``procs.run_async``'s own mechanism), and a cancel kills its
        # tree below. Only the REAL native ``run`` takes the seams: a test
        # double that overrides it keeps its own signature.
        _lock = threading.Lock()
        _box: dict[str, Any] = {"proc": None, "cancelled": False}

        def _published(proc: Any) -> bool:
            with _lock:
                _box["proc"] = proc
                return bool(_box["cancelled"])

        def _was_cancelled() -> bool:
            with _lock:
                return bool(_box["cancelled"])

        # v1.377.0 (the user's decision): a BUILD SESSION's command — its own
        # turn or one of its helpers, keyed on the session — runs with the
        # user's PATH and home folder, secrets removed (``native.build_env``);
        # every other run keeps the scrubbed environment. Decided here, before
        # the worker thread (an in-memory read).
        from ..harness.command_env import is_build_call

        build = is_build_call(ctx.session_id)
        # v1.386.0: a command the MODEL WROTE IN BASH — the IJ harness's
        # Claude dialect (`Bash`; `HarnessTurn.ctx_for` sets it on the call's
        # context, never a model argument) — runs in Git for Windows' bash on
        # Windows when one is found (`sandbox/git_bash`). Everything else, and
        # every other OS, keeps the platform's own shell exactly as before.
        bash_written = getattr(ctx, "shell_syntax", "") == "bash" and os.name == "nt"
        #: What ran it, for the result (and the POSIX-guess hint below).
        ran: dict[str, Any] = {"bash": None, "refused": "", "shell": "cmd", "path": None, "native_real": False}

        def _native_run(sandbox: Sandbox) -> SandboxResult | None:
            bash = None
            if bash_written:
                from .git_bash import bash_refusal, find

                # 29-f: Git's bash cannot run fenced (``command_env.
                # fenced_session``): a fenced session's command runs in cmd.
                bash = None if fence is not None else find()
                # v1.386.0 review: `start /b x` in bash hands `start` the path
                # B:/ and Windows opens an error window that stays on the
                # user's screen — refused before anything runs. v1.508.0:
                # so are `rmdir /s /q` and PowerShell's `$_` inside a
                # double-quoted -Command (`git_bash.bash_refusal`).
                refused = bash_refusal(args["command"]) if bash is not None else ""
                if refused:
                    ran["refused"], ran["shell"] = refused, "bash"
                    return None
            if bash is None and os.name == "nt":
                # cmd.exe runs it: a POSIX file command (or an installer)
                # before an unquoted ';' would get the rest of the line as its
                # arguments (`rm -f a; python b` deletes b) — refused before
                # anything runs (`cmd_guard`).
                refused = semicolon_refusal(args["command"])
                if refused:
                    ran["refused"] = refused
                    return None
            if fence is not None and type(sandbox).run is not NativeSandbox.run:
                # 29-f: only the real native run can start a command fenced.
                ran["refused"], ran["fence_refused"] = _fence_refusal("its runner cannot fence it"), True
                return None
            if type(sandbox).run is NativeSandbox.run:
                ran["bash"] = bash
                ran["native_real"] = True
                try:
                    return sandbox.run(  # type: ignore[call-arg]
                        args["command"], cwd=run_cwd, timeout=timeout,
                        on_spawn=_published, cancelled=_was_cancelled,
                        **({"build": True} if build else {}),
                        **({"bash": bash} if bash is not None else {}),
                        **({"fence": fence} if fence is not None else {}),
                    )
                except (procs.FenceRefused, _FenceRefused) as exc:
                    # 29-f: nothing ran (the child was killed suspended).
                    ran["refused"], ran["fence_refused"] = _fence_refusal(str(exc)), True
                    return None
                except ValueError as exc:
                    if bash is None:
                        raise
                    # A command bash cannot be handed (a NUL character, a
                    # runaway size): a failed result in words, nothing run.
                    ran["refused"], ran["shell"] = f"Nothing was run: {exc}", "bash"
                    return None
            return sandbox.run(args["command"], cwd=run_cwd, timeout=timeout)

        def _select_and_run() -> tuple[Sandbox, SandboxResult | None]:
            # Resolve the concrete runtime once so we can tell whether
            # confinement actually held (and warn the operator when it didn't).
            # 29-f: a fenced session's command runs natively, fenced (low
            # trust keeps its own rule below: Docker, or nothing).
            sandbox = NativeSandbox(policy) if (fence is not None and not must_isolate) else manager.get()
            # Low trust + no Docker: NOTHING runs. The refusal is decided in
            # the same hop, before any process exists (v1.298.0).
            if must_isolate and isinstance(sandbox, NativeSandbox):
                return sandbox, None
            if isinstance(sandbox, NativeSandbox):
                return sandbox, _native_run(sandbox)
            # 29-a: the Docker runtime is the engine's own program through
            # ``core/procs`` now, so a Stop reaches it too (the same seams as
            # the native run). A test double keeps its own signature.
            from .docker_runtime import DockerSandbox, UNAVAILABLE as _DOCKER_UNAVAILABLE

            seams: dict[str, Any] = (
                {"on_spawn": _published, "cancelled": _was_cancelled}
                if type(sandbox).run is DockerSandbox.run else {}
            )
            if not rel_cwd:
                res = sandbox.run(args["command"], cwd=run_cwd, timeout=timeout, **seams)
            else:
                # An isolating runtime mounts the WORKSPACE (so ".." still reaches
                # the session's other files) and changes into the subfolder first.
                res = sandbox.run(
                    f"cd {shlex.quote(rel_cwd)} && {args['command']}",
                    cwd=ctx.workspace,
                    timeout=timeout,
                    **seams,
                )
            # Mid-TTL engine unavailability: DockerSandbox.run already dropped
            # the stale cache. Fall back to native ONLY when isolation is not
            # mandatory (`must_isolate=False`); low-trust stays fail-closed.
            if (
                not must_isolate
                and res is not None
                and res.returncode != 0
                and (res.stderr or "").startswith(_DOCKER_UNAVAILABLE)
            ):
                native = NativeSandbox(policy)
                return native, _native_run(native)
            return sandbox, res

        # 29-b (review 2): a coding session's command that runs on the PC is
        # noted, with the call that stops it, under the lock the sealed
        # room's switch writes its memory under (``room.pc_command_begin``):
        # the switch going ON kills it (``sealed_session.end_pc_work``), and
        # a command that comes after the switch runs in the room instead.
        build_now = is_build_call(ctx.session_id)
        pc_token: "int | None" = 0
        if build_now:
            from . import room as _room

            def _stop_for_room() -> None:
                with _lock:
                    _box["cancelled"] = True
                    _box["room_on"] = True
                    proc_now = _box["proc"]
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
                        ok=False, output="", data={"confinement": CONFINEMENT_ROOM_REFUSED},
                        error=f"Nothing was run: {exc}.",
                    )
                if spec_late is not None:
                    return await self._run_sealed(args, ctx, spec_late)
                pc_token = _room.pc_command_begin(ctx.session_id, _stop_for_room)
                if pc_token is None:
                    return ToolResult(ok=False, output="", data={"confinement": CONFINEMENT_ROOM_REFUSED},
                                      error=ROOM_TURNED_ON)

        def _sweep_after() -> None:
            # 29-b (review 1): the session's sealed room was turned on while
            # this command ran on the PC: what it left running here (a dev
            # server started with `&`) ends now, as the switch's own sweep
            # ended the rest (``sealed_session.end_pc_work``). Run however the
            # command ended (review 2): a raise or a Stop never skips it.
            from . import room as _room
            from ..harness.command_env import build_session_of
            from ..harness.sealed_session import end_pc_work

            _room.pc_command_end(ctx.session_id, pc_token)
            try:
                if _room.sealed_spec(ctx.session_id, getattr(ctx, "engine", None)) is not None:
                    end_pc_work(build_session_of(ctx.session_id))
            except Exception:  # noqa: BLE001 — never hides the command's own result
                logger.warning("what a command left on the PC could not be checked", exc_info=True)

        # v1.333.0: what a FINISHED command left running hidden (a dev server
        # the agent started on purpose) belongs to this session until its run
        # ends (`procs.end_session`); the context reaches the worker thread.
        try:
            with procs.owned_by(ctx.session_id):
                sandbox, result = await asyncio.to_thread(_select_and_run)
        except asyncio.CancelledError:
            # The call was stopped: the command's tree is killed now (shielded,
            # so a second cancel cannot abandon it half-way); a cancel before
            # the spawn finished is honoured by the worker itself (``on_spawn``
            # answers True). Always re-raised.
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
            if build_now:
                await asyncio.shield(asyncio.to_thread(_sweep_after))
        if _box.get("room_on"):
            # The switch went on while it ran: its tree was killed above.
            return ToolResult(
                ok=False,
                output=(result.stdout if result is not None else "") or "",
                data={"confinement": "native", "stopped_by_room": True},
                error=ROOM_TURNED_ON,
            )
        if result is None and ran.get("fence_refused"):
            # 29-f: a fenced session's command that could not start fenced.
            logger.warning("a fenced session's command was refused: %s", ran["refused"])
            return ToolResult(ok=False, output="", data={"confinement": _CONFINEMENT_FENCED_REFUSED},
                              error=ran["refused"])
        if result is None and ran["refused"]:
            # The `;` guard (v1.386.0) — or, in bash, a `start /switch` or a
            # command bash cannot be handed (review): an ordinary failed
            # result, ledgered like any other; nothing was started.
            return ToolResult(
                ok=False,
                output="",
                data={"shell": ran["shell"],
                      "refused": "semicolon" if ran["shell"] == "cmd" else "bash"},
                error=ran["refused"],
            )
        if result is None:
            logger.warning("shell refused under low trust: %s", LOW_TRUST_SHELL_REFUSAL)
            return ToolResult(
                ok=False,
                output="",
                data={"confinement": "refused", "low_trust": True},
                error=LOW_TRUST_SHELL_REFUSAL,
            )
        native_fallback = isinstance(sandbox, NativeSandbox)
        was_terminated = bool(getattr(result, "terminated", False))
        was_cancelled = bool(getattr(result, "cancelled", False))
        surviving = tuple(getattr(result, "surviving_pids", ()) or ())
        ok = (
            result.returncode == 0
            and not result.timed_out
            and not was_terminated
            and not was_cancelled
        )
        if result.timed_out:
            error: str | None = "command timed out"
        elif was_cancelled:
            error = "command cancelled"
        elif was_terminated:
            error = (
                "headless browser did not finish and was forcibly terminated "
                "(incomplete execution)"
            )
        elif not ok:
            error = f"exit {result.returncode}"
        else:
            error = None

        data: dict[str, Any] = {
            "returncode": result.returncode,
            "timed_out": result.timed_out,
            "duration_s": result.duration_s,
            "confinement": (
                _CONFINEMENT_FENCED
                if native_fallback and fence is not None
                else CONFINEMENT_SANDBOX
                if not native_fallback
                else CONFINEMENT_NATIVE_UNCONFINED
                if isolating
                else CONFINEMENT_NATIVE
            ),
        }
        if was_terminated:
            data["terminated"] = True
        if was_cancelled:
            data["cancelled"] = True
        if surviving:
            data["surviving_pids"] = list(surviving)
        if native_fallback and ran["bash"] is not None:
            # v1.386.0 (additive, only when bash ran): which shell ran it.
            data["shell"] = "bash"
        output = result.combined.strip()
        # v1.804.0: structured command-output distillation for verbose shell
        # runs during local coding harness turns (`ctx.local_coding=True`).
        # ALWAYS persist the full raw stdout/stderr to a durable scratch log
        # under `<home>/shell-logs/` BEFORE returning the distilled summary +
        # honest `raw_path` pointer. Never hides errors or non-zero exit codes,
        # never disturbs small outputs, cloud turns, or plain shell tests.
        if bool(getattr(ctx, "local_coding", False)) and output:
            from ..harness.distill import (
                DISTILL_MIN_LINES,
                _detect_kind,
                _strip_ansi,
                distill_command_output,
            )

            _cmd_str = str(args.get("command") or "")
            _verbose = len(output) > 4_000 or (output.count("\n") + 1) > DISTILL_MIN_LINES
            if _verbose and _detect_kind(_cmd_str, _strip_ansi(output)) is not None:
                def _persist_raw_shell_log(raw_text: str) -> "str | None":
                    return _write_redacted_shell_log(
                        getattr(getattr(ctx, "config", None), "home", None),
                        str(getattr(ctx, "session_id", "") or "local"),
                        raw_text,
                    )

                raw_log_path: "str | None" = None
                try:
                    raw_log_path = await asyncio.to_thread(_persist_raw_shell_log, result.combined)
                except Exception:  # noqa: BLE001 — never hide output if persistence fails
                    raw_log_path = None
                if raw_log_path:
                    distilled, was_distilled = distill_command_output(
                        _cmd_str,
                        output,
                        exit_code=result.returncode,
                        max_chars=4_000,
                        raw_path=raw_log_path,
                    )
                    if was_distilled:
                        output = distilled
                        data["distilled"] = True
                        data["raw_path"] = raw_log_path
        # POSIX-guess hint (v1.205.0): a failed native command whose first
        # token is a POSIX tool absent on this platform gets ONE appended line
        # pointing at the built-in tools. Deterministic, failure-only, and the
        # real output is never rewritten. Never after bash ran it (v1.386.0):
        # "this shell is Windows cmd" would be a lie there.
        if native_fallback and not ok and ran["bash"] is None:
            def _hint_with_path() -> str:
                # Compute command_path lazily on failure only so every
                # successful Windows native cmd avoids a duplicate
                # build_turn_env()/scrubbed_env() build.
                path = ran["path"]
                if path is None and os.name == "nt" and ran.get("native_real"):
                    path = sandbox.command_path(build=build)
                return _posix_guess_hint(args["command"], None, path)

            hint = await asyncio.to_thread(_hint_with_path)
            if hint:
                output = f"{output}\n{hint}" if output else hint
        if native_fallback and ran["bash"] is not None:
            # v1.386.0 review: cmd.exe's habits in bash fail in ways that
            # mislead (`type f.txt`: "not found"; `findstr /i`: "Cannot open";
            # `cmd /c dir` starts an interactive cmd that runs NOTHING and exits
            # 0) — one plain line after a failure, or after that cmd.
            from .git_bash import windows_command_hint

            hint = ""
            if not ok or _CMD_BANNER in output:
                hint = windows_command_hint(args["command"], output)
            if hint:
                output = f"{output}\n{hint}" if output else hint
        # Operator-visible warning whenever isolation was requested but the run
        # landed on the unconfined native runtime (F11). Rendered in full on
        # the session's first such result, as a compact marker after (v1.205.0)
        # — every result still carries a marker, the paragraph appears once.
        if native_fallback and isolating:
            logger.warning(_NO_CONFINEMENT_WARNING)
            advisory = self._advisory_line(ctx.session_id)
            data["confinement_warning"] = advisory
            output = f"{advisory}\n{output}" if output else advisory

        return ToolResult(
            ok=ok,
            output=output,
            data=data,
            error=error,
        )

    async def _run_try_room(self, args: dict[str, Any], ctx: ToolContext, image: str) -> ToolResult:
        """Release D2: one command of a skill's try, in a one-shot sealed room
        holding only the try's copy (``DockerSandbox``: no network, every
        capability dropped, the image never downloaded here). Never the PC."""
        from pathlib import Path

        from .docker_runtime import DockerSandbox

        command = args.get("command") if isinstance(args, dict) else ""
        if not isinstance(command, str) or not command.strip():
            return ToolResult(ok=False, output="", error="Say the command to run.")
        policy = SandboxPolicy.from_config(getattr(ctx.config, "sandbox", {}))
        policy = SandboxPolicy(internet="deny", memory_mb=policy.memory_mb, cpu_seconds=policy.cpu_seconds,
                               timeout_s=policy.timeout_s)
        try:
            timeout, _run_cwd, rel = await asyncio.to_thread(_call_limits, args, ctx, policy)
        except ValueError as exc:
            return ToolResult(ok=False, output="", data={"confinement": CONFINEMENT_ROOM_REFUSED}, error=str(exc))
        rel_s = str(rel or "").replace("\\", "/").strip("/")
        line = f"cd {shlex.quote(rel_s)} && {command}" if rel_s and rel_s != "." else command
        _lock = threading.Lock()
        _box: dict[str, Any] = {"proc": None, "cancelled": False}

        def _published(proc: Any) -> bool:
            with _lock:
                _box["proc"] = proc
                return bool(_box["cancelled"])

        def _was_cancelled() -> bool:
            with _lock:
                return bool(_box["cancelled"])

        box = DockerSandbox(policy, image=image)
        try:
            with procs.owned_by(ctx.session_id):
                got = await asyncio.to_thread(box.run, line, cwd=Path(ctx.workspace), timeout=timeout,
                                              on_spawn=_published, cancelled=_was_cancelled)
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
        from ..skills import tryout as _tryout

        if _tryout.is_room_failure(got):
            _tryout.note_room_failure(str(getattr(ctx, "rehearsal_id", "") or ""))
        ok = got.returncode == 0 and not got.timed_out
        error = "command timed out" if got.timed_out else (None if ok else f"exit {got.returncode}")
        return ToolResult(
            ok=ok, output=got.combined.strip(),
            data={"returncode": got.returncode, "timed_out": got.timed_out, "duration_s": got.duration_s,
                  "confinement": CONFINEMENT_ROOM},
            error=error,
        )

    async def _run_sealed(self, args: dict[str, Any], ctx: ToolContext, spec: dict[str, Any]) -> ToolResult:
        """29-a: run the command in the session's SEALED ROOM (``sandbox/
        room``). A room that cannot start REFUSES in words — the command is
        never run on the PC instead. The room is Linux's ``sh`` whatever the
        PC is, so neither cmd.exe's ``;`` guard nor Git for Windows' bash
        applies; the git guard does. Stop reaches the command inside the room
        (``Room.run`` kills its tree there, then the client)."""
        from . import room as R
        from ..harness.git_guard import refusal_off_loop

        def _refusal(words: str) -> ToolResult:
            return ToolResult(ok=False, output="", data={"confinement": CONFINEMENT_ROOM_REFUSED}, error=words)

        command = args.get("command") if isinstance(args, dict) else ""
        refused = await refusal_off_loop(command)
        if refused:
            return _refusal(refused)
        if not isinstance(command, str) or not command.strip():
            return _refusal("Say the command to run.")
        policy = SandboxPolicy.from_config(getattr(ctx.config, "sandbox", {}))
        try:
            timeout, run_cwd, _rel = await asyncio.to_thread(_call_limits, args, ctx, policy)
        except ValueError as exc:
            return _refusal(str(exc))
        _lock = threading.Lock()
        _box: dict[str, Any] = {"proc": None, "cancelled": False}

        def _published(proc: Any) -> bool:
            with _lock:
                _box["proc"] = proc
                return bool(_box["cancelled"])

        def _was_cancelled() -> bool:
            with _lock:
                return bool(_box["cancelled"])

        home = getattr(ctx.config, "home", None)

        def _go() -> "SandboxResult | str":
            try:
                return R.run_sealed(
                    ctx.session_id, spec, command, cwd=run_cwd, timeout=timeout, home=home,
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
        if isinstance(got, str):
            logger.warning("a sealed session's command was refused: its room could not start")
            return _refusal(R.REFUSED.format(why=got.rstrip(".")))
        ok = got.returncode == 0 and not got.timed_out
        error = "command timed out" if got.timed_out else (None if ok else f"exit {got.returncode}")
        return ToolResult(
            ok=ok,
            output=got.combined.strip(),
            data={"returncode": got.returncode, "timed_out": got.timed_out, "duration_s": got.duration_s,
                  "confinement": CONFINEMENT_ROOM},
            error=error,
        )
