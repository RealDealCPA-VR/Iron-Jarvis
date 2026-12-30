"""Long-running programs a session starts and talks to (v1.364.0, IJ harness).

Claude Code runs ``Bash`` in the background and reads the output back; Codex's
``exec_command`` returns a session id that ``write_stdin`` polls or types
into. Jarvis had neither: ``shell`` waits for its command to END (a dev
server never does), and the ``pane_*`` tools drive the user's own Build
terminals. These four tools are the missing piece:

* ``process_start`` — start a command in the workspace (or a folder inside
  it) and return what it printed in its first moments;
* ``process_read`` — what it printed since the last read (optionally waiting
  a little for more), and whether it is still running;
* ``process_write`` — type into its input;
* ``process_stop`` — stop it and everything it started.

THE RULES, each from an earlier lesson:

* Every child goes through ``core.procs.spawn`` (its own kill-on-close Job:
  a daemon that dies, for any reason, takes these programs with it), in the
  background lane when the run is unattended.
* Each program belongs to the SESSION that started it: another session can
  neither read nor stop it, and the run's end stops it
  (``procs.end_session`` → :func:`end_session`, registered with
  ``procs.add_end_hook``); daemon shutdown stops them all (``procs.end_all``).
* At most :data:`MAX_RUNNING_PER_SESSION` run at once per session.
* Output is BOUNDED: a reader thread keeps the newest :data:`RING_BYTES`
  bytes, a read returns at most :data:`MAX_READ_CHARS` characters, and a
  read that skipped dropped output says how much.
* Nothing blocks the event loop: the spawn, the stop and a write run in
  worker threads, a wait polls with ``asyncio.sleep``.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core import procs
from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult, safe_path

#: Programs one session may have RUNNING at once.
MAX_RUNNING_PER_SESSION = 4
#: Finished programs kept (readable) per session; the oldest go first.
MAX_KEPT_PER_SESSION = 8
#: Output kept per program (the newest bytes).
RING_BYTES = 1_000_000
#: A read returns at most this many characters (the rest stays unread).
MAX_READ_CHARS = 30_000
#: The longest a call may wait for output.
MAX_WAIT_MS = 30_000
#: ``process_start`` waits this long by default for the first output.
DEFAULT_START_WAIT_MS = 1_000
#: Output that has been quiet this long ends a wait early.
QUIET_S = 0.25
#: How often a wait looks again.
POLL_S = 0.05
#: Input written in one call, at most.
MAX_INPUT_CHARS = 64_000
#: How long a write may take before the call returns (the program may not be
#: reading its input yet; the write finishes in the background).
WRITE_WAIT_S = 5.0
#: How long a stop waits for the reader thread to drain.
STOP_DRAIN_S = 2.0
#: v1.516.0 (second review T9): how long working out a program's environment
#: may take (stats of the main folder's .venv / node_modules) before nothing
#: is started.
ENV_TIMEOUT_S = 10.0


@dataclass
class ManagedProcess:
    """One program a session started."""

    handle: str
    session_id: str
    command: str
    cwd: str
    proc: Any
    started_at: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)
    buf: bytearray = field(default_factory=bytearray)
    #: Absolute offset of ``buf[0]`` in everything the program printed.
    base: int = 0
    #: Absolute offset the session has read up to.
    cursor: int = 0
    #: When the newest byte arrived (for the quiet-ends-a-wait rule).
    last_output_at: float = 0.0
    eof: bool = False
    stopped: bool = False
    reader: threading.Thread | None = None
    #: When the program was first SEEN ended (exited or stopped), so "after
    #: N s" is how long it ran, not how long ago it started.
    ended_at: float | None = None
    #: The shell that started it (v1.386.0): "bash" (Git for Windows' bash,
    #: a bash-written command) or "" (the platform's own: cmd.exe / sh).
    shell: str = ""
    #: The command as the Session tab shows it (v1.404.0), masked once.
    shown: str = ""
    #: 29-b: the sealed room it runs in (``sandbox/room.Room``), or None for
    #: a program on this PC; ``token`` finds its tree inside the room.
    room: Any = None
    token: str = ""
    #: 29-f: where it runs when that is not this PC as you ("fenced", or the
    #: sealed room's word), said on EVERY row about it (``process_read``,
    #: ``process_write``, ``process_stop``), so a night task's record reads a
    #: write into a fenced program as fenced; "" for a program on this PC.
    confinement: str = ""

    @property
    def total(self) -> int:
        return self.base + len(self.buf)

    def append(self, chunk: bytes) -> None:
        with self.lock:
            self.buf += chunk
            over = len(self.buf) - RING_BYTES
            if over > 0:
                del self.buf[:over]
                self.base += over
            self.last_output_at = time.monotonic()

    def returncode(self) -> int | None:
        try:
            code = self.proc.poll()
        except Exception:  # noqa: BLE001
            return None
        if code is not None and self.ended_at is None:
            self.ended_at = time.monotonic()
        return code

    def running(self) -> bool:
        return not self.stopped and self.returncode() is None

    def take(self, limit_chars: int = MAX_READ_CHARS) -> tuple[str, int, bool]:
        """``(text, bytes dropped before it, more waiting)`` — the unread
        output, decoded, advancing the cursor. An incomplete UTF-8 character
        at the end waits for its last bytes unless the program has ended."""
        from ..sandbox.native import _as_text

        with self.lock:
            dropped = 0
            if self.cursor < self.base:
                dropped = self.base - self.cursor
                self.cursor = self.base
            start = self.cursor - self.base
            # Bytes are a generous stand-in for characters here; the decode
            # below never returns more characters than bytes.
            chunk = bytes(self.buf[start : start + limit_chars])
            finished = self.eof and not self.running()
            if not finished:
                chunk = chunk[: len(chunk) - _incomplete_tail(chunk)]
            self.cursor += len(chunk)
            more = self.cursor < self.total
        text = _as_text(chunk).replace("\r\n", "\n")
        return text, dropped, more


def _incomplete_tail(data: bytes) -> int:
    """How many bytes at the end of ``data`` start a UTF-8 character whose
    remaining bytes have not arrived (0-3)."""
    for back in range(1, min(4, len(data)) + 1):
        b = data[-back]
        if b & 0b1100_0000 == 0b1000_0000:
            continue  # a continuation byte: look further back
        if b & 0b1000_0000 == 0:
            return 0  # ASCII: complete
        need = 2 if b & 0b1110_0000 == 0b1100_0000 else 3 if b & 0b1111_0000 == 0b1110_0000 else 4
        return back if back < need else 0
    return 0


class ProcessTable:
    """Every managed program, by session. Thread-safe."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_session: dict[str, dict[str, ManagedProcess]] = {}
        self._ids = itertools.count(1)
        #: Starts in flight per session (a slot taken, the program not yet
        #: in the table) — see :meth:`reserve`.
        self._starting: dict[str, int] = {}

    def running(self, session_id: str) -> list[ManagedProcess]:
        with self._lock:
            rows = list(self._by_session.get(session_id, {}).values())
        return [r for r in rows if r.running()]

    def reserve(self, session_id: str) -> "tuple[list[ManagedProcess], int] | None":
        """Take one of the session's :data:`MAX_RUNNING_PER_SESSION` slots
        ATOMICALLY, or return ``(running, starting)`` when they are all taken
        (v1.364.0 review). An agent step runs its tool calls together
        (``asyncio.gather``), and a check-then-spawn let five starts in one
        step all see an empty table and all run; the slot is now taken under
        the table's lock before anything is spawned, and handed back with
        :meth:`release_slot` once the program is in the table (or the start
        failed)."""
        with self._lock:
            rows = list(self._by_session.get(session_id, {}).values())
            running = [r for r in rows if r.running()]
            starting = self._starting.get(session_id, 0)
            if len(running) + starting >= MAX_RUNNING_PER_SESSION:
                return running, starting
            self._starting[session_id] = starting + 1
        return None

    def release_slot(self, session_id: str) -> None:
        with self._lock:
            left = self._starting.get(session_id, 0) - 1
            if left > 0:
                self._starting[session_id] = left
            else:
                self._starting.pop(session_id, None)

    def get(self, session_id: str, handle: str) -> ManagedProcess | None:
        with self._lock:
            return self._by_session.get(session_id, {}).get(handle)

    def add(self, mp: ManagedProcess) -> None:
        with self._lock:
            rows = self._by_session.setdefault(mp.session_id, {})
            rows[mp.handle] = mp
            finished = [r for r in rows.values() if not r.running()]
            pruned: list[ManagedProcess] = []
            while len(rows) > MAX_RUNNING_PER_SESSION + MAX_KEPT_PER_SESSION and finished:
                oldest = min(finished, key=lambda r: r.started_at)
                finished.remove(oldest)
                rows.pop(oldest.handle, None)
                pruned.append(oldest)
        for old in pruned:
            # A finished program's job is released when it is forgotten.
            try:
                procs.release(old.proc)
            except Exception:  # noqa: BLE001
                pass

    def remove(self, mp: ManagedProcess) -> None:
        with self._lock:
            rows = self._by_session.get(mp.session_id, {})
            rows.pop(mp.handle, None)
            if not rows:
                self._by_session.pop(mp.session_id, None)

    def new_handle(self) -> str:
        return f"p{next(self._ids)}"

    def sessions(self, session_id: str | None) -> list[ManagedProcess]:
        with self._lock:
            if session_id is None:
                return [mp for rows in self._by_session.values() for mp in rows.values()]
            return list(self._by_session.get(session_id, {}).values())


#: The one table (a module-level singleton, like ``procs``' keeper: the
#: run's end and daemon shutdown reach it through ``procs``' end hooks).
TABLE = ProcessTable()


def _stop(mp: ManagedProcess) -> list[int]:
    """Stop ``mp`` and its whole tree; release its job. BLOCKING; never
    raises. Returns the pid it stopped (empty when already gone)."""
    pid = getattr(mp.proc, "pid", None)
    was_running = mp.returncode() is None
    if was_running:
        mp.stopped = True
        mp.ended_at = time.monotonic()
    if mp.room is not None and mp.token:
        # 29-b: a program in a sealed room is stopped INSIDE the room first
        # (its whole tree, by its token); killing the engine's client alone
        # leaves it running there.
        try:
            mp.room.kill_command(mp.token)
        except Exception:  # noqa: BLE001 — the room's removal still ends it
            pass
    try:
        procs.kill_tree(mp.proc)
    except Exception:  # noqa: BLE001
        pass
    try:
        mp.proc.wait(timeout=STOP_DRAIN_S)
    except Exception:  # noqa: BLE001
        pass
    for pipe in (getattr(mp.proc, "stdin", None),):
        try:
            if pipe is not None:
                pipe.close()
        except Exception:  # noqa: BLE001
            pass
    if mp.reader is not None:
        mp.reader.join(timeout=STOP_DRAIN_S)
    try:
        procs.release(mp.proc)
    except Exception:  # noqa: BLE001
        pass
    return [int(pid)] if (was_running and pid) else []


def end_session(session_id: str | None) -> list[int]:
    """``procs`` end hook: stop every program of ``session_id`` (``None`` =
    every session, at daemon shutdown) and forget them."""
    stopped: list[int] = []
    for mp in TABLE.sessions(session_id):
        stopped += _stop(mp)
        TABLE.remove(mp)
    return stopped


procs.add_end_hook(end_session)


def end_room_programs(room_name: str) -> list[int]:
    """29-b: stop every program running in the sealed room ``room_name`` and
    forget them (its session turned the room off). BLOCKING; never raises."""
    stopped: list[int] = []
    for mp in TABLE.sessions(None):
        if mp.room is not None and getattr(mp.room, "name", "") == room_name:
            stopped += _stop(mp)
            TABLE.remove(mp)
    return stopped


#: The Session tab shows a command at most this long (one line).
SHOWN_COMMAND_CHARS = 200
#: How long after its command ended a Job member still counts as "left
#: running" (review: Windows' console host, conhost.exe, stays a member for
#: some 10-40 ms after every command, and read as a program left behind).
LEFT_GRACE_S = 1.0


def _shown_command(command: str) -> str:
    """One line, masked BEFORE the cut (a command line can carry a key — the
    v1.349.0 rule: a cut must never leave half a secret readable): a key in a
    known shape, and the word after a secret-named flag (``--api-key VALUE``,
    ``--token VALUE`` — the MCP pack rule, ``mcp/secrets.split_args``). A
    secret in no known shape (``-pS3cret``) is NOT caught."""
    import shlex

    from ..mcp.secrets import split_args
    from ..providers.failure_words import mask_failure_text

    text = str(command or "")
    try:
        # Quotes kept together (posix=False keeps them in the word), so
        # `--token "abc def"` hides the whole value, not "abc".
        raw = shlex.split(text, posix=False)
    except ValueError:
        raw = text.split()
    words, _ = split_args([" ".join(w.split()) for w in raw])
    line = mask_failure_text(" ".join(words))
    return line if len(line) <= SHOWN_COMMAND_CHARS else line[: SHOWN_COMMAND_CHARS - 1].rstrip() + "…"


def _left_running(mp: ManagedProcess) -> bool:
    """The command itself has ended but something it STARTED still runs
    (``start /b node server.js``, ``npm run dev &``): a live member of its
    Job, else (no Job: not Windows, or none could be made) its output pipe
    still held open by a child."""
    if mp.stopped:
        return False
    if mp.ended_at is not None and time.monotonic() - mp.ended_at < LEFT_GRACE_S:
        return False
    job = procs._job_of(mp.proc)
    if job is not None and not job.closed:
        return bool(job.member_pids())
    return not mp.eof


def program_row(mp: ManagedProcess, now: float | None = None) -> dict[str, Any]:
    """What the Session tab shows of one program (v1.404.0) — never its
    output and never a pid. ``running``: the command or anything it started
    still runs; ``left_running``: only what it started does (its own
    ``exit_code`` is then known). ``ran_s``: how long it ran (to now while
    anything of it runs); ``started_s``: how long ago it started."""
    t = time.monotonic() if now is None else now
    code = mp.returncode()
    own = not mp.stopped and code is None
    left = not own and _left_running(mp)
    running = own or left
    end = t if running else (mp.ended_at or t)
    if not mp.shown:
        mp.shown = _shown_command(mp.command)
    return {
        "id": mp.handle,
        "command": mp.shown,
        "running": running,
        "left_running": left,
        "stopped": bool(mp.stopped),
        "exit_code": None if (own or mp.stopped) else code,
        "ran_s": max(0, int(end - mp.started_at)),
        "started_s": max(0, int(t - mp.started_at)),
        # 29-b: it runs in the session's sealed room.
        "room": mp.room is not None,
    }


def program_rows(session_id: str) -> list[dict[str, Any]]:
    """The programs ``session_id`` started with ``process_start`` (Claude
    Code's ``Bash`` with ``run_in_background``, Codex's ``exec_command``),
    newest first: the running ones and the finished ones the table still
    keeps. In memory; never raises."""
    try:
        rows = sorted(TABLE.sessions(session_id), key=lambda mp: mp.started_at, reverse=True)
        now = time.monotonic()
        return [program_row(mp, now) for mp in rows]
    except Exception:  # noqa: BLE001 — a status read never fails the screen
        return []


# --------------------------------------------------------------------------- #
# the pages a session's own programs serve
# --------------------------------------------------------------------------- #

#: The names an address uses for this PC itself.
THIS_PC_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _program_pids(mp: ManagedProcess) -> set[int]:
    """Every live process of one program: its Job's members (Windows: also
    what it started and left running), the command itself and its tree."""
    pids: set[int] = set()
    if mp.stopped:
        return pids
    job = procs._job_of(mp.proc)
    if job is not None and not job.closed:
        with contextlib.suppress(Exception):
            pids.update(int(p) for p in job.member_pids())
    pid = getattr(mp.proc, "pid", None)
    if pid and mp.returncode() is None:
        pids.add(int(pid))
        with contextlib.suppress(Exception):
            import psutil

            pids.update(int(c.pid) for c in psutil.Process(int(pid)).children(recursive=True))
    return pids


def listening_ports(session_ids: Any) -> set[int]:
    """The TCP ports the programs these sessions started are LISTENING on
    right now, read from the operating system (never from what a program
    printed: output is the program's own words). BLOCKING: call off the event
    loop. Never raises; a port that cannot be read is not in the answer."""
    try:
        pids: set[int] = set()
        ports: set[int] = set()
        for sid in session_ids:
            for mp in TABLE.sessions(str(sid or "")):
                pids |= _program_pids(mp)
            # 29-b: the page door of the session's sealed room — a port on
            # this PC that leads into the room, where a program the session
            # started listens (read from the room, never from its output).
            if any(mp.room is not None for mp in TABLE.sessions(str(sid or ""))):
                from .command_env import build_session_of
                from .sealed_session import door_ports

                thread = build_session_of(str(sid or ""))
                if thread:
                    ports |= door_ports(thread)
        if not pids:
            return ports
        import psutil

        for conn in psutil.net_connections(kind="tcp"):
            if conn.status == psutil.CONN_LISTEN and conn.pid in pids and conn.laddr:
                ports.add(int(conn.laddr.port))
        return ports
    except Exception:  # noqa: BLE001 — cannot tell reads as "not this session's"
        return set()


def serves_address(session_ids: Any, url: str) -> bool:
    """True when ``url`` names THIS PC (localhost / 127.0.0.1 / ::1) and the
    port it names is one a program these sessions started is listening on:
    the page is the session's own work, served by a program it started
    itself. BLOCKING (see :func:`listening_ports`). Never raises."""
    try:
        from urllib.parse import urlsplit

        parts = urlsplit(str(url or ""))
        if parts.scheme not in ("http", "https"):
            return False
        if (parts.hostname or "").lower() not in THIS_PC_HOSTS:
            return False
        port = parts.port or (443 if parts.scheme == "https" else 80)
        return int(port) in listening_ports(session_ids)
    except Exception:  # noqa: BLE001
        return False


class CouldNotStop(Exception):
    """The Stop could not reach what the program started (v1.404.0 review):
    no Job holds it and its command had already ended, so the tree kill had
    nothing to walk from. It is NOT marked stopped."""


#: What the user is told when :class:`CouldNotStop`.
COULD_NOT_STOP = (
    "Iron Jarvis could not reach what this command started, so it may still be running. "
    "Close it in the program itself, or end it in Task Manager."
)


def stop_program(session_id: str, handle: str) -> dict[str, Any] | None:
    """The USER's Stop on the Session tab (v1.404.0): stop one program of
    ``session_id`` and everything it started (the tool's own ``_stop``).
    Unlike ``process_stop`` the program stays LISTED, as stopped, so the
    session's next ``process_read`` says it was stopped instead of "no such
    program". BLOCKING (a tree kill): call it off the event loop. ``None``
    when the session has no program by that id."""
    mp = TABLE.get(session_id, str(handle or "").strip())
    if mp is None:
        return None
    if mp.running() or _left_running(mp):
        job = procs._job_of(mp.proc)
        held = job is not None and not job.closed
        _stop(mp)
        if not mp.stopped and not held and not mp.eof:
            # No Job, the command already gone: nothing reached the child,
            # which still holds the output open. Say so; claim no stop.
            raise CouldNotStop(COULD_NOT_STOP)
        if not mp.stopped:
            # Its command had ended and what it started ran on: that is ended
            # now (the Job's terminate reaches every member), and the stop is
            # the user's.
            mp.stopped = True
            mp.ended_at = time.monotonic()
    return program_row(mp)


def _reader(mp: ManagedProcess) -> None:
    stream = getattr(mp.proc, "stdout", None)
    try:
        while stream is not None:
            read1 = getattr(stream, "read1", None)
            chunk = read1(65536) if read1 is not None else stream.read(4096)
            if not chunk:
                break
            mp.append(chunk)
    except Exception:  # noqa: BLE001 — a closed pipe ends the reader
        pass
    finally:
        mp.eof = True
        # v1.404.0: stamp when it ended NOW, not when someone next looks —
        # an unread 10-second run read "ended after 30 min" on the Session
        # tab. Bounded: a program that closed its output and lives on is
        # left to the next look.
        try:
            mp.proc.wait(timeout=STOP_DRAIN_S)
        except Exception:  # noqa: BLE001
            pass
        mp.returncode()


def _status_line(mp: ManagedProcess) -> str:
    code = mp.returncode()
    elapsed = (mp.ended_at or time.monotonic()) - mp.started_at
    if mp.stopped:
        return f"Stopped after {elapsed:.1f} s."
    if code is None:
        return f"Still running after {elapsed:.1f} s."
    return f"Exited with code {code} after {elapsed:.1f} s."


def _wait_ms(args: dict[str, Any], default: int) -> int:
    from ..tools.builtins import _int_arg

    raw = args.get("wait_ms")
    if raw is None:
        return default
    return min(_int_arg(raw, "wait_ms", minimum=0), MAX_WAIT_MS)


async def _wait_for_output(
    mp: ManagedProcess, wait_ms: int, since: int, *, until_exit: bool = False
) -> None:
    """Wait up to ``wait_ms`` for new output past ``since``: return early
    when the program ends, or once output has arrived and gone quiet for
    :data:`QUIET_S`. ``until_exit`` (v1.366.0) drops the quiet rule: the wait
    ends only when the program ends or the time is up — Codex's
    ``exec_command`` semantics, which the IJ harness's gpt dialect maps here
    (a test run that pauses between lines is not "still running" yet). Polls
    with ``asyncio.sleep`` (never blocks the loop)."""
    from ..core.progress import touch

    deadline = time.monotonic() + wait_ms / 1000.0
    seen = mp.total
    while time.monotonic() < deadline:
        if mp.total != seen:
            # v1.392.0: output arriving while the call waits is progress (a
            # coding session's stall watch hears it; a no-op elsewhere).
            seen = mp.total
            touch()
        if not mp.running() and mp.eof:
            return
        if (
            not until_exit
            and mp.total > since
            and time.monotonic() - mp.last_output_at >= QUIET_S
        ):
            return
        await asyncio.sleep(POLL_S)


def _render(mp: ManagedProcess, text: str, dropped: int, more: bool, lead: str = "") -> str:
    parts = [lead] if lead else []
    parts.append(_status_line(mp))
    if dropped:
        parts.append(f"[{dropped:,} bytes of earlier output were dropped (only the newest {RING_BYTES:,} are kept)]")
    parts.append("Output:" if text else "No new output.")
    if text:
        parts.append(text.rstrip("\n"))
    if more:
        parts.append(f"[more output is waiting — call process_read on {mp.handle} again]")
    return "\n".join(parts)


def _data(mp: ManagedProcess, text: str, dropped: int, more: bool) -> dict[str, Any]:
    out = {
        "id": mp.handle,
        "pid": getattr(mp.proc, "pid", None),
        "running": mp.running(),
        "exit_code": None if mp.stopped else mp.returncode(),
        "stopped": mp.stopped,
        "chars": len(text),
        "dropped_bytes": dropped,
        "more": more,
    }
    if mp.confinement:
        # 29-f: a fenced or sealed program's every row says where it runs.
        out["confinement"] = mp.confinement
    return out


def _fence_word() -> str:
    from ..sandbox.fence import CONFINEMENT

    return CONFINEMENT


def _session_of(ctx: ToolContext) -> str:
    return str(ctx.session_id or "")



def _resolve_cwd(ctx: Any, raw_cwd: Any, *, exists: bool = True) -> Path:
    """The folder a program starts in: the work folder, or ``cwd`` inside
    it. Enforces ``safe_path``, ``fs_policy`` (protected paths & allowlist),
    and Client Wall (C15-A8). Raises ``ValueError`` in words. BLOCKING."""
    from ..core import fs_policy
    from ..tools.builtins import _builtins_wall_context, _builtins_wall_path_ok

    if raw_cwd is None or str(raw_cwd).strip() in ("", "."):
        try:
            folder = safe_path(ctx.workspace, ".")
        except PermissionError as exc:
            raise ValueError(str(exc)) from None
    else:
        try:
            folder = safe_path(ctx.workspace, str(raw_cwd))
        except PermissionError:
            raise ValueError(f"`cwd` '{raw_cwd}' is outside the session's folder") from None
    if fs_policy.is_protected_path(str(folder)):
        raise ValueError("That folder holds protected files and cannot be used as a working directory.")
    allowed, reason = fs_policy.fs_read_ok(str(folder))
    if not allowed:
        raise ValueError(reason or "That folder isn't one Jarvis may read.")
    wall_active, turn, cmap, wall_err, _check_text = _builtins_wall_context(ctx)
    if wall_active:
        if wall_err:
            raise ValueError(wall_err)
        if not _builtins_wall_path_ok(folder, turn, cmap, is_dir=True):
            raise ValueError("That folder belongs to a client and cannot be accessed here.")
    if exists and not folder.is_dir():
        raise ValueError(f"`cwd` '{raw_cwd}' is not a folder in the workspace")
    return folder


#: 29-b: said under a program started in a room with a page door.
DOOR_WORDS = (
    "Its page: port {port} in the sealed room is {address} on this PC (open it in the Browser pane)."
)


def _sealed_timeout(args: dict[str, Any]) -> float:
    """How long a waited-on command may run in the sealed room (review): it
    cannot be left running and read later there, so it gets the whole time
    the caller gives (``timeout_s``: the finish check passes its budget),
    else the finish check's own budget — never the shell's one-minute
    default — capped at the shell tool's ten minutes."""
    from ..sandbox.shell_tool import MAX_TIMEOUT_S
    from .finish import PROCESS_BUDGET_S

    raw = args.get("timeout_s")
    try:
        value = float(raw) if raw is not None and not isinstance(raw, bool) else float(PROCESS_BUDGET_S)
    except (TypeError, ValueError):
        value = float(PROCESS_BUDGET_S)
    if value != value or value <= 0:  # NaN or nothing
        value = float(PROCESS_BUDGET_S)
    return min(max(value, 1.0), MAX_TIMEOUT_S)


async def _sealed_start(args: dict[str, Any], ctx: ToolContext, spec: dict[str, Any]) -> ToolResult:
    """29-a: ``process_start`` in a SEALED session. A command the caller
    WAITS ON (``until_exit``: Codex's ``exec_command``, the generic set's
    command) runs in the session's sealed room until it ends — through the
    shell tool's own sealed path (the room, its refusal in words, its Stop) —
    and answers like a program that ended. 29-b: a program meant to keep
    running in the background runs in the room too (:func:`_sealed_program`).
    Nothing runs on the PC."""
    from ..sandbox.shell_tool import CONFINEMENT_ROOM, SandboxedShellTool
    from ..tools.builtins import _bool_arg

    try:
        until_exit = _bool_arg(args.get("until_exit"), "until_exit")
    except ValueError:
        until_exit = False
    if not until_exit:
        return await _sealed_program(args, ctx, spec)
    shell_args: dict[str, Any] = {"command": str(args.get("command") or ""), "timeout_s": _sealed_timeout(args)}
    if args.get("cwd") is not None:
        shell_args["cwd"] = args.get("cwd")
    res = await SandboxedShellTool()._run_sealed(shell_args, ctx, spec)
    data = dict(res.data or {})
    if data.get("confinement") != CONFINEMENT_ROOM:
        return res  # refused: nothing ran (its words say why)
    output = str(res.output or "")
    code = data.get("returncode")
    lead = f"Ran in the sealed room until it ended (exit code {code}): {shell_args['command']}"
    return ToolResult(ok=True, output=f"{lead}\n{output}".strip(), data={
        "id": "", "pid": None, "running": False, "exit_code": None if data.get("timed_out") else code,
        "stopped": bool(data.get("timed_out")), "chars": len(output), "dropped_bytes": 0, "more": False,
        "confinement": CONFINEMENT_ROOM,
    })


async def _sealed_program(args: dict[str, Any], ctx: ToolContext, spec: dict[str, Any]) -> ToolResult:
    """29-b: a BACKGROUND program of a sealed session, started IN ITS ROOM:
    the engine's ``exec`` kept open (``sandbox/room.Room.program_argv``)
    through ``procs.spawn``, in the same table, slots, reads, writes and
    Stop as a program on this PC — a Stop kills its tree inside the room
    first, and the room's removal at the session's end ends it. A room that
    cannot start REFUSES in words; nothing is started on the PC."""
    import secrets

    from ..sandbox import room as R
    from ..sandbox.shell_tool import CONFINEMENT_ROOM, CONFINEMENT_ROOM_REFUSED
    from .git_guard import refusal_off_loop

    def _refusal(words: str) -> ToolResult:
        return ToolResult(ok=False, error=words, data={"confinement": CONFINEMENT_ROOM_REFUSED})

    command = str(args.get("command") or "").strip()
    if not command:
        return _refusal("`command` is empty")
    refused = await refusal_off_loop(command)
    if refused:
        return _refusal(refused)
    try:
        wait_ms = _wait_ms(args, DEFAULT_START_WAIT_MS)
    except ValueError as exc:
        return _refusal(str(exc))
    try:
        cwd = await asyncio.to_thread(_resolve_cwd, ctx, args.get("cwd"))
    except ValueError as exc:
        return _refusal(str(exc))
    session = _session_of(ctx)
    taken = TABLE.reserve(session)
    if taken is not None:
        running, starting = taken
        ids = ", ".join(mp.handle for mp in running)
        more = f", {starting} more starting" if starting else ""
        return _refusal(
            f"this session already has {len(running)} programs running ({ids}{more}) — "
            "stop one with process_stop first"
        )
    home = getattr(getattr(ctx, "config", None), "home", None)
    engine = getattr(ctx, "engine", None)
    try:
        def _spawn() -> "tuple[Any, Any, str]":
            thread = R._thread_of(ctx.session_id)  # noqa: SLF001
            if not thread:
                raise R.RoomRefused("the session it belongs to could not be found")
            ready = spec
            if ready.get(R.PENDING):
                # Its room is being set up now: wait for it (bounded), as a
                # command does (``room.run_sealed``).
                ready = R._ready_after_wait(thread)  # noqa: SLF001
                if ready is None:
                    raise R.RoomRefused("the sealed room was turned off while this program waited for it")
                if ready.get(R.PENDING):
                    raise R.RoomRefused(str(ready[R.PENDING]))
            room = R.room_for(thread, ready, home=home, engine=engine)
            room.start()
            if not room._alive():  # noqa: SLF001 — gone since: started again once
                room.started = False
                room.start()
            token = secrets.token_hex(8)
            proc = procs.spawn(
                # 29-c: the room's own start (a room bubblewrap makes gets
                # none of the app's environment).
                room.program_argv(command, cwd=cwd, token=token), shell=False, env=room.program_env(),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )
            return proc, room, token

        try:
            proc, room, token = await asyncio.to_thread(_spawn)
        except R.RoomRefused as exc:
            return _refusal(R.REFUSED.format(why=str(exc).rstrip(".")))
        except OSError as exc:
            return _refusal(R.REFUSED.format(why=f"its engine could not be started ({type(exc).__name__})"))
        mp = ManagedProcess(
            handle=TABLE.new_handle(), session_id=session, command=command, cwd=str(cwd), proc=proc,
            room=room, token=token, confinement=CONFINEMENT_ROOM,
        )
        mp.reader = threading.Thread(target=_reader, args=(mp,), name=f"ij-proc-{mp.handle}", daemon=True)
        mp.reader.start()
        TABLE.add(mp)
    finally:
        TABLE.release_slot(session)
    await _wait_for_output(mp, wait_ms, 0)
    text, dropped, more = mp.take()
    lead = f"Started {mp.handle} in the sealed room: {command}"
    if room.ports:
        door = await asyncio.to_thread(room.door)
        for port in room.ports:
            if port in door:
                lead += "\n" + DOOR_WORDS.format(port=port, address=f"http://{R.DOOR_HOST}:{door[port]}")
    data = _data(mp, text, dropped, more)
    data["pid"] = None  # the engine's client, not the program: never shown as its pid
    data["confinement"] = CONFINEMENT_ROOM
    return ToolResult(ok=True, output=_render(mp, text, dropped, more, lead), data=data)


class ProcessStartTool(Tool):
    name = "process_start"
    returns_untrusted_content = True  # C8-A8: stdout/stderr from arbitrary programs is untrusted data
    description = (
        "Start a long-running program (a dev server, a watcher, a REPL) in the "
        "workspace, or in `cwd` inside it, and keep it running. Returns an id "
        "(p1, p2, …) and what it printed in its first `wait_ms` (default 1000, "
        "at most 30000). Then process_read reads new output, process_write "
        "types into it, process_stop stops it. It keeps running until "
        "process_stop, until the session or agent run that started it ends "
        "(a coding session ends when it is archived or deleted), or until "
        "Iron Jarvis shuts down. Use shell instead for a command that "
        "finishes on its own."
    )
    # v1.425.0 (Wave 5, C5): "the end of the agent run that started it" was
    # untrue for a coding session's own turn — its programs belong to the
    # SESSION (``build:<id>``) and end when it is archived or deleted
    # (``harness/sessions.end_session_programs``), never with the reply.
    permission_key = "process_start"
    risk_class = RiskClass.EXTERNAL_COMMIT
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "cwd": {"type": "string", "description": "Folder inside the workspace (default: the workspace)."},
            "wait_ms": {"type": "integer", "description": "How long to wait for its first output (default 1000, max 30000)."},
            "until_exit": {
                "type": "boolean",
                "description": (
                    "Wait the whole wait_ms for the program to END (returning at once when it "
                    "does) instead of returning when its output pauses."
                ),
            },
        },
        "required": ["command"],
    }
    #: 29-a review: ``harness/finish.py`` passes ``timeout_s`` for sealed-room budgets.
    arg_aliases = ("timeout_s",)

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        """v1.375.0 (``harness/git_guard``): a commit / push / pull request
        started this way asks first, every time, on a session's branch.
        v1.381.0: and any program a project's or a plugin's command turn
        starts (``harness/command_shell``)."""
        from .command_shell import tool_check
        from .git_guard import spend_check_off_loop

        # v1.516.0: the git guard's file checks run off the event loop.
        return await spend_check_off_loop(tool_check, args.get("command") if isinstance(args, dict) else "")

    preflight_state_tests = ("the folder `cwd` names exists",)

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: ``_start``'s own folder check (``cwd``): inside
        the folder always; that it exists only before a held change."""
        try:
            _resolve_cwd(ctx, args.get("cwd") if isinstance(args, dict) else None, exists=not after_held)
        except ValueError as exc:
            return str(exc)
        return ""

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # C17-A2: Skill tryout rooms run commands strictly inside the tryout
        # sealed room; never spawn directly on the host PC.
        rid = str(getattr(ctx, "rehearsal_id", "") or "")
        sid = str(getattr(ctx, "session_id", "") or "")
        if rid.startswith("tryout-") or sid.startswith("tryout-"):
            from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

            return ToolResult(
                ok=False,
                output="",
                data={"confinement": CONFINEMENT_ROOM_REFUSED},
                error=(
                    "Nothing was run: a skill's try runs commands only in the sealed room, "
                    "so process_start cannot run directly on this PC. Use shell or run_code instead."
                ),
            )
        # 29-a (R3.9): a SEALED session's commands run only in its sealed
        # room, and a background program cannot be started there yet (29-b):
        # refused in words before anything else, keyed on the session.
        from .command_env import is_build_call

        if is_build_call(ctx.session_id):
            from ..sandbox import room as R

            try:
                spec = await asyncio.to_thread(
                    R.sealed_spec_or_refuse, ctx.session_id, getattr(ctx, "engine", None)
                )
            except R.RoomRefused as exc:
                from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

                return ToolResult(
                    ok=False,
                    output="",
                    data={"confinement": CONFINEMENT_ROOM_REFUSED},
                    error=f"Nothing was run: {exc}.",
                )
            if spec is not None:
                return await _sealed_start(args, ctx, spec)
        # 29-f (R5.23): a FENCED session's program starts only fenced (Low
        # integrity, a Job no member leaves), keyed on the session.
        fence = None
        if is_build_call(ctx.session_id):
            from ..sandbox import fence as _fence

            try:
                fence = await asyncio.to_thread(_fence.fenced_spec, ctx.session_id, getattr(ctx, "engine", None))
            except _fence.FenceRefused as exc:
                # Review 2: unknown is refused, never run plainly.
                return ToolResult(ok=False, error=_fence.REFUSED.format(why=str(exc).strip().rstrip(".")),
                                  data={"confinement": _fence.CONFINEMENT_REFUSED})
        # C17-A2: Refuse unconfined host spawning when Docker runtime or
        # mandatory low-trust isolation (`_isolate`) is requested.
        must_isolate = bool(args.get("_isolate")) if isinstance(args, dict) else False
        prefer = str(getattr(getattr(ctx, "config", None), "sandbox_runtime", "native") or "native").strip().lower()
        if must_isolate:
            from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

            return ToolResult(
                ok=False,
                output="",
                data={"confinement": CONFINEMENT_ROOM_REFUSED, "low_trust": True},
                error=(
                    "Nothing was run: process_start runs directly on this PC and cannot "
                    "satisfy low-trust isolation. Use shell or run_code instead."
                ),
            )
        if prefer == "docker" and fence is None:
            from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

            return ToolResult(
                ok=False,
                output="",
                data={"confinement": CONFINEMENT_ROOM_REFUSED},
                error=(
                    "Nothing was run: sandbox runtime is set to Docker, and process_start "
                    "runs directly on this PC. Use shell or run_code instead."
                ),
            )
        command = str(args.get("command") or "").strip()
        if not command:
            return ToolResult(ok=False, error="`command` is empty")
        from .git_guard import refusal_off_loop

        refused = await refusal_off_loop(command)
        if refused:
            return ToolResult(ok=False, error=refused)
        try:
            wait_ms = _wait_ms(args, DEFAULT_START_WAIT_MS)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        # v1.386.0: a command the model WROTE IN BASH (the IJ harness's
        # Claude dialect, `Bash` run_in_background — set on the context by
        # `HarnessTurn.ctx_for`) starts in Git for Windows' bash on Windows
        # when one is found; anything cmd.exe starts first meets the `;`
        # guard (`sandbox/cmd_guard`).
        bash = None
        # 29-f: Git's bash cannot run fenced (``command_env.fenced_session``).
        if getattr(ctx, "shell_syntax", "") == "bash" and os.name == "nt" and fence is None:
            from ..sandbox.git_bash import find

            bash = await asyncio.to_thread(find)
            if bash is not None:
                # v1.386.0 review: `start /b x` in bash opens an error window
                # on the user's screen (`git_bash.switch_refusal`).
                from ..sandbox.git_bash import bash_refusal

                refused = bash_refusal(command)
                if refused:
                    return ToolResult(ok=False, error=refused, data={"shell": "bash", "refused": "bash"})
        if bash is None and os.name == "nt":
            from ..sandbox.cmd_guard import semicolon_refusal

            refused = semicolon_refusal(command)
            if refused:
                return ToolResult(ok=False, error=refused, data={"shell": "cmd", "refused": "semicolon"})
        session = _session_of(ctx)
        taken = TABLE.reserve(session)
        if taken is not None:
            running, starting = taken
            ids = ", ".join(mp.handle for mp in running)
            more = f", {starting} more starting" if starting else ""
            return ToolResult(
                ok=False,
                error=(
                    f"this session already has {len(running)} programs running ({ids}{more}) — "
                    "stop one with process_stop first"
                ),
            )
        released = False

        def _release() -> None:
            nonlocal released
            if not released:
                released = True
                TABLE.release_slot(session)

        try:
            return await self._start(command, wait_ms, session, args, ctx, _release, bash=bash, fence=fence)
        finally:
            _release()  # a start that failed (or was cancelled) hands its slot back

    async def _start(
        self,
        command: str,
        wait_ms: int,
        session: str,
        args: dict[str, Any],
        ctx: ToolContext,
        release: Any,
        *,
        bash: Any = None,
        fence: "dict[str, Any] | None" = None,
    ) -> ToolResult:
        """The start itself, run while :meth:`ProcessTable.reserve` holds a
        slot; ``release`` hands it back the moment the program is in the
        table (it is counted as running from then on). ``bash`` (v1.386.0): a
        verified ``sandbox/git_bash.GitBash`` — the command starts in it
        instead of cmd.exe, with the same environment, folder, Job and
        table."""
        from ..sandbox.policy import SandboxPolicy
        from .command_env import command_env

        raw_cwd = args.get("cwd")

        def _resolve() -> Path:
            return _resolve_cwd(ctx, raw_cwd)

        try:
            cwd = await asyncio.to_thread(_resolve)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        policy = SandboxPolicy.from_config(getattr(ctx.config, "sandbox", {}))
        # v1.377.0 (the user's decision): a Build session's program — its own
        # turn's or a helper's, keyed on the session — gets the user's PATH
        # and home folder, secrets removed; every other run the scrubbed
        # environment, exactly as before (``harness/command_env``).
        # v1.516.0 (second review T9): working it out stats the main folder's
        # .venv / node_modules (``harness/main_env``) — off the event loop,
        # bounded: a folder that stops answering starts nothing.
        try:
            env = await asyncio.wait_for(
                asyncio.to_thread(command_env, policy.modify_env, ctx.session_id), timeout=ENV_TIMEOUT_S
            )
        except asyncio.TimeoutError:
            return ToolResult(
                ok=False,
                error=(
                    f"could not start the program: getting its settings ready took longer than "
                    f"{ENV_TIMEOUT_S:.0f} seconds (a folder did not answer), so nothing was started. "
                    "Try again."
                ),
            )

        # 29-f: a fenced session's program: Low integrity, the fence's Job and
        # its own temporary folder (``sandbox/fence.run_args``).
        fenced: dict[str, Any] = {}

        def _spawn() -> Any:
            nonlocal env
            if fence is not None:
                from ..sandbox.fence import run_args

                got = run_args(fence, env)
                env = got["env"]
                fenced["low_integrity"] = True
            if bash is not None:
                from ..sandbox.git_bash import hidden_console, invocation

                argv, bash_env = invocation(bash, command, env)
                info = hidden_console()
                return procs.spawn(
                    argv,
                    shell=False,
                    cwd=str(cwd),
                    env=bash_env,
                    **fenced,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    # MSYS2 lets a Windows program leave a Job that allows it
                    # (the stop would miss it): this Job lets nothing leave.
                    breakaway_ok=False,
                    **({"startupinfo": info} if info is not None else {}),
                )
            return procs.spawn(
                command,
                shell=True,
                cwd=str(cwd),
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **fenced,
            )

        from ..sandbox.fence import CONFINEMENT_REFUSED as _FENCE_REFUSED
        from ..sandbox.fence import REFUSED as _FENCE_WORDS
        from ..sandbox.fence import FenceRefused as _FenceRefused

        try:
            proc = await asyncio.to_thread(_spawn)
        except (procs.FenceRefused, _FenceRefused) as exc:
            # 29-f: nothing started (the child was killed suspended).
            return ToolResult(ok=False, error=_FENCE_WORDS.format(why=str(exc).strip().rstrip(".")),
                              data={"confinement": _FENCE_REFUSED})
        except OSError as exc:
            return ToolResult(ok=False, error=f"could not start the program: {exc}")
        except ValueError as exc:
            if bash is None:
                raise
            return ToolResult(ok=False, error=f"could not start the program: {exc}")
        mp = ManagedProcess(
            handle=TABLE.new_handle(), session_id=session, command=command, cwd=str(cwd), proc=proc,
            shell="bash" if bash is not None else "",
            confinement=_fence_word() if fenced else "",
        )
        mp.reader = threading.Thread(target=_reader, args=(mp,), name=f"ij-proc-{mp.handle}", daemon=True)
        mp.reader.start()
        TABLE.add(mp)
        release()
        if await _sealed_now(ctx):
            # 29-b (review 1): the session's sealed room was turned on while
            # this program started on the PC (the switch's own sweep,
            # ``sealed_session.end_pc_work``, ran before it was in the
            # table): it is stopped now, never left running as the user.
            await asyncio.to_thread(_stop, mp)
            TABLE.remove(mp)
            from ..sandbox.shell_tool import CONFINEMENT_ROOM_REFUSED

            return ToolResult(ok=False, error=SEALED_MEANWHILE.format(handle=mp.handle),
                              data={"confinement": CONFINEMENT_ROOM_REFUSED})
        from ..tools.builtins import _bool_arg

        try:
            until_exit = _bool_arg(args.get("until_exit"), "until_exit")
        except ValueError:
            until_exit = False
        try:
            await _wait_for_output(mp, wait_ms, 0, until_exit=until_exit)
        except asyncio.CancelledError:
            # v1.422.0 (Wave 2 "Never lose work", B2): a command this call WAITS
            # ON (``until_exit``: Codex's exec_command, the gpt dialect's
            # command) dies with its call — the user's Stop (the reply's, or
            # Stop the step) kills its whole tree, as the shell tool's own
            # cancel does; it is never left running behind a stopped reply. A
            # program started to run in the BACKGROUND (no ``until_exit``)
            # keeps running: the session started it on purpose. The tree kill
            # blocks, so off the loop; shielded so a second cancel cannot
            # leave it half done.
            if until_exit:
                with contextlib.suppress(BaseException):
                    await asyncio.shield(asyncio.to_thread(_stop, mp))
            raise
        text, dropped, more = mp.take()
        lead = f"Started {mp.handle} (pid {getattr(proc, 'pid', '?')}): {command}"
        data = _data(mp, text, dropped, more)
        # Like the shell tool's native fallback (v1.232.0 T5): a program
        # started here runs on this PC directly, so an isolating sandbox
        # policy is advisory for it - said on the row and in the output.
        from ..sandbox.shell_tool import (
            CONFINEMENT_NATIVE,
            CONFINEMENT_NATIVE_UNCONFINED,
            _is_isolating,
        )

        isolating = _is_isolating(policy)
        data["confinement"] = CONFINEMENT_NATIVE_UNCONFINED if isolating else CONFINEMENT_NATIVE
        if fenced:
            from ..sandbox.fence import CONFINEMENT as _FENCED

            data["confinement"] = _FENCED  # 29-f: it runs fenced
        elif isolating:
            lead += "\n[runs on this PC directly - the sandbox's limits are advisory for it]"
        return ToolResult(ok=True, output=_render(mp, text, dropped, more, lead), data=data)


#: 29-b (review 1): a program that started on the PC as its session's
#: sealed room was turned on.
SEALED_MEANWHILE = (
    "{handle} was stopped: this session's sealed room was turned on while it started, and its programs "
    "run only in the room now. Start it again to run it there."
)
#: 29-b (review 1): a sealed session's program that runs on the PC.
OUTSIDE_ROOM = (
    "{handle} runs on your PC, outside this session's sealed room, so it cannot be read or typed into "
    "now. Stop it with process_stop."
)


async def _sealed_now(ctx: Any) -> bool:
    """The call's session is sealed now (its switch on, ready or not).
    Fails closed (returns True) if the session's sealed status cannot be read (C17-A1)."""
    from .command_env import is_build_call

    if not is_build_call(getattr(ctx, "session_id", "")):
        return False
    from ..sandbox import room as R

    try:
        spec = await asyncio.to_thread(
            R.sealed_spec_or_refuse, ctx.session_id, getattr(ctx, "engine", None)
        )
    except R.RoomRefused:
        return True
    return spec is not None


async def _outside_room(mp: ManagedProcess, ctx: Any) -> str:
    """29-b: the refusal for reading or typing into a program of a SEALED
    session that runs on the PC (one started before the switch went on that
    its sweep has not ended yet); "" otherwise. Stopping it is never
    refused."""
    if mp.room is not None or not await _sealed_now(ctx):
        return ""
    return OUTSIDE_ROOM.format(handle=mp.handle)


def _lookup(args: dict[str, Any], ctx: ToolContext) -> tuple[ManagedProcess | None, str]:
    handle = str(args.get("id") or "").strip()
    if not handle:
        return None, "`id` is required (the id process_start returned, like p1)"
    mp = TABLE.get(_session_of(ctx), handle)
    if mp is None:
        mine = ", ".join(r.handle for r in TABLE.sessions(_session_of(ctx))) or "none"
        return None, f"no program {handle!r} in this session (this session's programs: {mine})"
    return mp, ""


class ProcessReadTool(Tool):
    name = "process_read"
    returns_untrusted_content = True  # C8-A8: stdout/stderr from arbitrary programs is untrusted data
    description = (
        "Read what a program started with process_start printed since the last "
        "read, and whether it is still running. `wait_ms` (default 0, max "
        "30000) waits for new output first."
    )
    permission_key = "process_read"
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    input_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "wait_ms": {"type": "integer"},
        },
        "required": ["id"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        mp, err = _lookup(args, ctx)
        if mp is None:
            return ToolResult(ok=False, error=err)
        outside = await _outside_room(mp, ctx)
        if outside:
            return ToolResult(ok=False, error=outside)
        try:
            wait_ms = _wait_ms(args, 0)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        if wait_ms:
            await _wait_for_output(mp, wait_ms, mp.cursor)
        text, dropped, more = mp.take()
        return ToolResult(ok=True, output=_render(mp, text, dropped, more), data=_data(mp, text, dropped, more))


class ProcessWriteTool(Tool):
    name = "process_write"
    returns_untrusted_content = True  # C8-A8: stdout/stderr from arbitrary programs is untrusted data
    description = (
        "Type `input` into a program started with process_start (include \\n "
        "to press Enter); `close_stdin: true` ends its input afterwards. "
        "Returns the output that followed within `wait_ms` (default 500)."
    )
    permission_key = "process_write"
    risk_class = RiskClass.EXTERNAL_COMMIT
    input_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "input": {"type": "string"},
            "close_stdin": {"type": "boolean"},
            "wait_ms": {"type": "integer"},
        },
        "required": ["id"],
    }

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> Any:
        """v1.375.0 (``harness/git_guard``): a commit / push / pull request
        TYPED into a running shell asks first, every time, on a session's
        branch. v1.381.0: and anything typed into a program during a
        project's or a plugin's command turn (``harness/command_shell``)."""
        from .command_shell import tool_check
        from .git_guard import spend_check_off_loop

        return await spend_check_off_loop(tool_check, args.get("input") if isinstance(args, dict) else "")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..tools.builtins import _bool_arg

        from .git_guard import refusal_off_loop

        refused = await refusal_off_loop(args.get("input") if isinstance(args, dict) else "")
        if refused:
            return ToolResult(ok=False, error=refused)
        mp, err = _lookup(args, ctx)
        if mp is None:
            return ToolResult(ok=False, error=err)
        outside = await _outside_room(mp, ctx)
        if outside:
            return ToolResult(ok=False, error=outside)
        text_in = args.get("input")
        text_in = "" if text_in is None else str(text_in)
        if len(text_in) > MAX_INPUT_CHARS:
            return ToolResult(ok=False, error=f"`input` is {len(text_in):,} characters — at most {MAX_INPUT_CHARS:,} per call")
        try:
            close = False if args.get("close_stdin") is None else _bool_arg(args["close_stdin"], "close_stdin")
            wait_ms = _wait_ms(args, 500)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        if not text_in and not close:
            return ToolResult(ok=False, error="give `input` to type, or close_stdin: true")
        if os.name == "nt" and mp.shell != "bash" and text_in:
            # v1.386.0: typed into an interactive cmd.exe, each line IS a cmd
            # line — the same `;` guard as a command cmd starts.
            from ..sandbox.cmd_guard import is_interactive_cmd, semicolon_refusal, typed_lines

            if is_interactive_cmd(mp.command):
                for line in typed_lines(text_in):
                    refused = semicolon_refusal(line)
                    if refused:
                        return ToolResult(ok=False, error=refused, data={"shell": "cmd", "refused": "semicolon"})
        if not mp.running():
            return ToolResult(ok=False, error=f"{mp.handle} is not running ({_status_line(mp)})")
        stdin = getattr(mp.proc, "stdin", None)
        if stdin is None or stdin.closed:
            return ToolResult(ok=False, error=f"{mp.handle}'s input is already closed")
        payload = text_in.encode("utf-8")
        outcome: dict[str, Any] = {}

        def _write() -> None:
            try:
                if payload:
                    stdin.write(payload)
                    stdin.flush()
                if close:
                    stdin.close()
                outcome["ok"] = True
            except Exception as exc:  # noqa: BLE001 — a closed pipe is reported
                outcome["error"] = str(exc) or type(exc).__name__

        writer = threading.Thread(target=_write, name=f"ij-proc-write-{mp.handle}", daemon=True)
        since = mp.total
        writer.start()
        await asyncio.to_thread(writer.join, WRITE_WAIT_S)
        if "error" in outcome:
            return ToolResult(ok=False, error=f"could not write to {mp.handle}: {outcome['error']}")
        lead = f"Wrote {len(payload):,} bytes to {mp.handle}" + (" and closed its input" if close else "")
        if writer.is_alive():
            lead += " (the program has not read all of it yet; the rest is still being written)"
        if wait_ms:
            await _wait_for_output(mp, wait_ms, since)
        text, dropped, more = mp.take()
        return ToolResult(ok=True, output=_render(mp, text, dropped, more, lead), data=_data(mp, text, dropped, more))


class ProcessStopTool(Tool):
    name = "process_stop"
    description = (
        "Stop a program started with process_start, and everything it started. "
        "Returns its last unread output."
    )
    permission_key = "process_stop"
    risk_class = RiskClass.LOCAL_UI
    #: C15-A8 (P1): Trailing stdout/stderr returned on stop comes from the child
    #: process and must be fenced/scanned like ProcessStart/Read/Write.
    returns_untrusted_content = True
    input_schema = {
        "type": "object",
        "properties": {"id": {"type": "string"}},
        "required": ["id"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        mp, err = _lookup(args, ctx)
        if mp is None:
            return ToolResult(ok=False, error=err)
        was_running = mp.running()
        await asyncio.to_thread(_stop, mp)
        text, dropped, more = mp.take()
        TABLE.remove(mp)
        lead = f"Stopped {mp.handle}: {mp.command}" if was_running else f"{mp.handle} had already ended: {mp.command}"
        data = _data(mp, text, dropped, more)
        data["was_running"] = was_running
        return ToolResult(ok=True, output=_render(mp, text, dropped, False, lead), data=data)


def process_tools() -> list[Tool]:
    return [ProcessStartTool(), ProcessReadTool(), ProcessWriteTool(), ProcessStopTool()]
