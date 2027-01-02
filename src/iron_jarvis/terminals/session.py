"""A single live terminal session — an id'd wrapper around a :class:`PtyBackend`."""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections import deque
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable

    from .agent_state import PaneActivity

from ..core.ids import new_id, utcnow
from .backend import PtyBackend, clamp_terminal_size, default_backend
from .modes import (
    MODE_RESET,
    ModeTracker,
    has_mouse_report,
    is_native_shell,
    strip_mouse_reports,
)
from .shells import resolve_shell

log = logging.getLogger("iron_jarvis.terminals.session")

#: Third plan TM2: the longest a reopened terminal's SECOND start (at the
#: page's size, :meth:`TerminalSession.restart_at_size`) waits for Windows —
#: the bound a first start has for a Store shell (``PACKAGED_SPAWN_WAIT_S``).
#: Windows has left such a start hanging for hours.
from .backend import PACKAGED_SPAWN_WAIT_S as RESTART_START_WAIT_S  # noqa: E402

#: Third plan TM2: said on the pane's screen when that second start failed.
RESTART_FAILED_NOTE = (
    "This terminal could not be started again at the window's size, so it keeps "
    "the shell and size it had. Resize the window to try again, or just type: it "
    "works as it is."
)


class _DormantBackend:
    """Zero-process stand-in backend for a lazily rehydrated terminal pane
    (v1.837.0). Holds no OS process or ConPTY until the first attach, write,
    or resize triggers :meth:`TerminalSession.ensure_started`."""

    pushes_output = False
    pid: int | None = None

    def __init__(self) -> None:
        self._killed = False
        self.exit_code: int | None = None

    def start(self, argv: list[str], cwd: str, env: dict | None, cols: int, rows: int) -> None:
        return None

    def is_alive(self) -> bool:
        return not self._killed

    def read(self, max_bytes: int = 65536) -> bytes:
        return b""

    def write(self, data: str | bytes) -> None:
        return None

    def resize(self, cols: int, rows: int) -> None:
        return None

    def kill(self) -> None:
        self._killed = True


class _HeldOutput:
    """A new shell's first output, held until the session takes it over (third
    plan TM2): a pushing backend needs its handler BEFORE it starts, and the
    session must not show a byte of it until the old shell is detached."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: list[bytes] = []
        self._ended = False
        self._to = None
        self._on_eof = None

    def chunk(self, data: bytes) -> None:
        with self._lock:
            to = self._to
            if to is None:
                self._held.append(bytes(data))
                return
        to(data)

    def eof(self) -> None:
        with self._lock:
            on_eof = self._on_eof
            if self._to is None:
                self._ended = True
                return
        if on_eof is not None:
            on_eof()

    def forward_to(self, on_output, on_eof) -> None:
        """Deliver what was held, in order, then pass everything straight on.
        The one reader thread delivers chunks in order, and it waits on the
        lock while the held ones are handed over."""
        with self._lock:
            for data in self._held:
                on_output(data)
            self._held.clear()
            self._to, self._on_eof = on_output, on_eof
            ended = self._ended
        if ended and on_eof is not None:
            on_eof()


def _start_within(backend, argv, cwd, env, cols, rows, wait_s: float) -> bool:
    """``backend.start(...)`` on its own daemon thread, waited for at most
    ``wait_s`` (third plan TM2). True when it started. False when it raised
    (logged) or did not answer in time: a start that answers LATER is closed
    at once, so no shell is left running with no pane. BLOCKING for at most
    the bound."""
    gate = threading.Lock()
    state = {"done": False, "abandoned": False, "ok": False}
    done = threading.Event()

    def _run() -> None:
        ok = False
        try:
            backend.start(argv, cwd, env, cols, rows)
            ok = True
        except Exception:  # noqa: BLE001 — the old shell is still there
            log.warning("could not start a reopened terminal again at its size", exc_info=True)
        with gate:
            state["done"], state["ok"] = True, ok
            late = state["abandoned"]
        done.set()
        if late and ok:
            try:
                backend.kill()
            except Exception:  # noqa: BLE001
                pass

    threading.Thread(target=_run, name="terminal-restart", daemon=True).start()
    done.wait(wait_s)
    with gate:
        if not state["done"]:
            state["abandoned"] = True
            log.warning(
                "a reopened terminal's second start did not answer within %g s; "
                "it keeps the shell it had",
                wait_s,
            )
            return False
        return bool(state["ok"])

#: How long "does the shell have a program running in it?" is trusted before
#: the process table is read again (v1.333.0). Only a mouse report asks.
CHILD_CHECK_TTL_S = 1.0

#: After a dropped mouse report pushes MODE_RESET, reports already in flight
#: from the pane do not push it again for this long.
MOUSE_RESET_GAP_S = 2.0

#: The mouse watcher's grace after the program that turned mouse tracking on
#: exits: its own last output (a clean exit turns the modes off) arrives
#: through ConPTY a moment after the process is gone.
MOUSE_WATCH_GRACE_S = 0.5

#: How long the mouse watcher blocks on one child before it checks whether
#: the pane was closed under it. A wait, not a poll: no CPU while it blocks.
MOUSE_WATCH_WAIT_S = 30.0

#: How much recent output a session retains — doubles as the scrollback replayed
#: to a RE-ATTACHING pane (tab switch / navigation) so it shows its history
#: instead of a blank screen, and as the context for the per-terminal AI assist.
TAIL_MAX_BYTES = 256 * 1024
#: How much of the newest output :meth:`TerminalSession.output_tail` decodes.
OUTPUT_TAIL_BYTES = 32 * 1024

#: ANSI escape sequences (CSI + OSC) — stripped from the AI-facing tail so the
#: model reads clean text instead of color/cursor noise.
_ANSI_RE = re.compile(
    # CSI ... final byte. The PRIVATE parameter bytes < = > are CSI too
    # (v1.303.2, measured live): Claude Code leaves the kitty keyboard modes
    # with ESC[>4m / ESC[<u on exit, and a CSI rule without them stripped only
    # "ESC[" and glued ">4m<u" in front of the shell prompt that followed.
    r"\x1b\[[0-9;?<=>!]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)"  # OSC ... BEL / ST
    r"|\x1b[()#%*+][0-9A-Za-z]"  # charset designation (ESC ( B …) — ConPTY
    # interleaves these MID-STRING, which used to split mode banners like
    # "auto-accept edits on" so detection missed them (live-hit 2026-07-07)
    r"|\x1b[@-_]"  # lone two-byte escapes
    r"|\x1b[78=>]"  # save/restore cursor, keypad modes (ESC 7 / ESC 8 on exit)
)


def _utf8_window(buf: bytes) -> str:
    """Decode a window of raw terminal output that was cut at BYTE offsets
    (v1.248.0) without inventing a U+FFFD at either edge.

    Leading UTF-8 continuation bytes — the end of a character that began
    before the window — are skipped, and an incomplete sequence at the very
    end — a character whose last bytes have not been read yet, which the raw
    ConPTY backend records the moment they arrive — is held back. Invalid
    bytes INSIDE the window still decode to U+FFFD: only the edges, which are
    artefacts of where the window was cut, are trimmed."""
    start = 0
    while start < len(buf) and start < 3 and 0x80 <= buf[start] <= 0xBF:
        start += 1
    end = len(buf)
    i, k = end - 1, 0
    while i >= start and k < 3 and 0x80 <= buf[i] <= 0xBF:
        i -= 1
        k += 1
    if i >= start:
        lead = buf[i]
        need = (
            2 if 0xC0 <= lead <= 0xDF
            else 3 if 0xE0 <= lead <= 0xEF
            else 4 if 0xF0 <= lead <= 0xF7
            else 1
        )
        if end - i < need:
            end = i
    return buf[start:end].decode("utf-8", "replace")


#: The five capabilities a Build pane can be granted (plan §4.2, decision D20).
#: A FIXED set: a key outside it is dropped rather than stored, so a caller
#: cannot invent a capability name and have it round-trip through
#: ``terminals.json`` looking official.
PANE_CAPABILITY_KEYS: tuple[str, ...] = (
    "files",
    "shell",
    "browser",
    "extensions",
    "memory",
)

#: Of those five, the ones a gate reads for the WHOLE pane (its chat and what it
#: launches). Only ``browser``. ``memory`` is enforced on ONE door only since
#: v1.290.0 — the Build-pane MCP link (``mcpserver.server.CAPABILITY_TOOLS``:
#: read-only memory_search/memory_read/ltm_search for a launched harness); the
#: pane's chat is not gated by it, so it is deliberately NOT listed here.
#: ``files``/``shell``/``extensions`` are recorded and displayed; their seams are
#: Phase 2. This constant exists so no reader has to infer that from prose, and
#: so any surface claiming enforcement can be checked against it.
ENFORCED_PANE_CAPABILITIES: tuple[str, ...] = ("browser",)


def normalise_pane_capabilities(raw: Any) -> dict[str, bool]:
    """Any stored/posted capabilities value reduced to the five canonical keys.

    Always returns all five, always real ``bool``s, and never raises: a pane with
    no capabilities and a pane whose snapshot predates the field must read the
    same — everything ``False`` — so an existing pane can never gain a capability
    by upgrade.

    Truthiness is delegated to :func:`iron_jarvis.browser.panetokens.capability_enabled`
    rather than re-decided here, because the subtle case belongs to one owner:
    these values round-trip through JSON, and ``bool("false")`` is ``True``, which
    would turn every disabled capability back on across a single restart. The
    import is deferred to call time so importing ``terminals`` does not drag in
    the whole browser package.
    """
    from ..browser.panetokens import capability_enabled

    values = raw if isinstance(raw, Mapping) else {}
    return {key: capability_enabled(values.get(key)) for key in PANE_CAPABILITY_KEYS}


def _safe_replay_start(buf: bytes | bytearray, scan: int = 4096) -> int:
    """Byte offset where a TRUNCATED output stream can safely re-enter a
    terminal renderer.

    A rolling byte cap slices arbitrarily — mid UTF-8 code point, mid escape
    sequence — and replaying from the raw cut renders mojibake / a garbage
    head line (live-hit 2026-07-16: a re-attached Grok TUI pane came back
    "blocky"). Skip any leading UTF-8 continuation bytes, then re-enter at
    the earlier of the next ESC (a sequence starts there) or just past the
    next newline, looking at most ``scan`` bytes ahead."""
    i = 0
    while i < len(buf) and 0x80 <= buf[i] <= 0xBF:
        i += 1
    window = bytes(buf[i : i + scan])
    esc = window.find(b"\x1b")
    nl = window.find(b"\n")
    anchors = [a for a in (esc, nl + 1 if nl >= 0 else -1) if a >= 0]
    return i + min(anchors) if anchors else i


#: A terminal's answer to "what are you?" (Primary Device Attributes, DA1):
#: "a VT100 with advanced video" — the same bytes xterm.js sends.
_DA1_REPLY = "\x1b[?1;2c"

#: A DA1 query: CSI c or CSI 0 c.
_DA1_QUERY_RX = re.compile(rb"\x1b\[0?c")


def _asks_device_attributes(data: bytes) -> bool:
    """Does this output ask the terminal for its device attributes? (v1.245.0)

    Measured: Windows ConPTY sends a DA1 query as a shell starts and holds ALL
    of the child's output until something answers — first byte at 3.05 s
    unanswered, 0.06 s answered. An attached pane's xterm answers it; nothing
    else did, so a shell with no pane attached (every pane the daemon restores
    at boot, a Creative Studio session) stalled three seconds before its first
    byte. ``TerminalSession.read`` answers when no pane is attached to.
    """
    return bool(_DA1_QUERY_RX.search(data))


#: How far one attached pane may fall behind the live stream before it is cut
#: loose (v1.243.0). Generous — a TUI repainting a big screen is a few hundred
#: KB — so only a genuinely stalled reader (a phone on a dead link) ever hits it.
ATTACH_BACKLOG_MAX_BYTES = 8 * 1024 * 1024

#: Maximum payload packed into a single WebSocket binary output frame. Keeps
#: xterm responsive and lets FLOW_HIGH (512 KiB) engage promptly instead of
#: stalling the renderer on an 8 MB burst after unpause.
OUTPUT_FRAME_MAX_BYTES = 128 * 1024


class _TailRing:
    """O(1) amortized bounded byte ring buffer backed by ``deque[bytes]``.

    Replaces contiguous 256 KB ``bytearray`` head-shifts on every PTY read
    while exposing the small sequence/bytes interface existing callers and
    tests use on ``session._tail`` (``len``, ``bytes``, ``+=``, ``[:0] =``,
    ``clear``, slicing).
    """

    __slots__ = ("_chunks", "_size", "_limit")

    def __init__(self, limit: int = TAIL_MAX_BYTES) -> None:
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self._limit = limit

    def append(self, data: bytes) -> bool:
        """Append ``data`` and head-trim to ``_limit``. Returns True if trimmed."""
        if not data:
            return False
        chunk = bytes(data)
        self._chunks.append(chunk)
        self._size += len(chunk)
        return self._trim()

    def _trim(self) -> bool:
        if self._size <= self._limit:
            return False
        excess = self._size - self._limit
        while excess > 0 and self._chunks:
            head = self._chunks[0]
            if len(head) <= excess:
                self._chunks.popleft()
                self._size -= len(head)
                excess -= len(head)
            else:
                self._chunks[0] = head[excess:]
                self._size -= excess
                excess = 0
        return True

    def prepend(self, data: bytes) -> None:
        if not data:
            return
        chunk = bytes(data)
        self._chunks.appendleft(chunk)
        self._size += len(chunk)

    def clear(self) -> None:
        self._chunks.clear()
        self._size = 0

    def tail_bytes(self, n: int) -> bytes:
        """Return at most the newest ``n`` bytes without joining older chunks."""
        if n <= 0 or not self._chunks:
            return b""
        if n >= self._size:
            return bytes(self)
        need = n
        parts: list[bytes] = []
        for chunk in reversed(self._chunks):
            if len(chunk) >= need:
                parts.append(chunk[-need:])
                break
            parts.append(chunk)
            need -= len(chunk)
        parts.reverse()
        return b"".join(parts)

    def __len__(self) -> int:
        return self._size

    def __bool__(self) -> bool:
        return self._size > 0

    def __bytes__(self) -> bytes:
        if not self._chunks:
            return b""
        if len(self._chunks) == 1:
            return self._chunks[0]
        return b"".join(self._chunks)

    def __iadd__(self, data: bytes | bytearray | memoryview) -> "_TailRing":
        if data:
            chunk = bytes(data)
            self._chunks.append(chunk)
            self._size += len(chunk)
        return self

    def __getitem__(self, key):
        if isinstance(key, slice):
            start, stop, step = key.indices(self._size)
            if step == 1 and stop == self._size:
                return self.tail_bytes(self._size - start)
            return bytes(self)[key]
        return bytes(self)[key]

    def __setitem__(self, key, value) -> None:
        if isinstance(key, slice) and key.start is None and key.stop == 0 and key.step is None:
            self.prepend(bytes(value))
            return
        raw = bytearray(bytes(self))
        raw[key] = value
        self._chunks.clear()
        if raw:
            self._chunks.append(bytes(raw))
        self._size = len(raw)


class OutputSubscription:
    """One attached pane's share of a session's live output (v1.243.0).

    Every chunk :meth:`TerminalSession.read` takes off the PTY is appended to
    EVERY subscription, whichever caller did the reading. Before this, a read
    handed each chunk to exactly one caller: a second attach (a phone, a second
    window, a reload racing its own close) split the stream with the first, and
    the background drain could take the chunk in flight at the instant a pane
    attached. Either way a pane lost bytes out of the middle of an escape
    sequence and rendered the rest of it as text.

    Bounded: a reader ``limit`` bytes behind is marked :attr:`overflowed` and
    its backlog dropped. The route then closes that socket and the pane
    reconnects to a fresh replay — the daemon never buffers a dead link's
    gigabytes, and a pane never renders a stream with a hole in it.
    """

    def __init__(self, lock: threading.Lock, limit: int) -> None:
        # The SESSION's read lock: pushes happen under it (inside read()), and
        # take() holds it too, so a chunk is never half-delivered.
        self._lock = lock
        self._limit = limit
        self._chunks: deque[bytes] = deque()
        self._size = 0
        self.overflowed = False
        self._paused = False
        # v1.248.0: called — from whichever thread pushed — after every push,
        # on overflow, and when the session's output ends. The route's pump
        # sleeps until it fires instead of polling every 10 ms. Must be cheap
        # and thread-safe (the route passes a `call_soon_threadsafe`).
        self._waker: "Callable[[], None] | None" = None

    def set_waker(self, waker: "Callable[[], None] | None") -> None:
        """Install the callback that wakes this attach's sender (v1.248.0)."""
        self._waker = waker

    def set_paused(self, paused: bool) -> None:
        """Pause/resume wake notifications for this attach. While paused,
        incoming chunks queue silently (zero event-loop busy-spin) and only an
        overflow or a subsequent unpause wakes the pump."""
        wake_now = False
        with self._lock:
            was = self._paused
            self._paused = bool(paused)
            if was and not self._paused and (self._chunks or self.overflowed):
                wake_now = True
        if wake_now:
            self._wake()

    @property
    def paused(self) -> bool:
        return self._paused

    @property
    def has_pending(self) -> bool:
        with self._lock:
            return bool(self._chunks)

    def _wake(self) -> None:
        waker = self._waker
        if waker is not None:
            try:
                waker()
            except Exception:  # noqa: BLE001 — a closing loop must not break a reader
                pass

    def _push(self, data: bytes) -> None:
        """Called by :meth:`TerminalSession._record_locked` with the read lock held."""
        if self.overflowed:
            return
        self._chunks.append(data)
        self._size += len(data)
        if self._size > self._limit:
            self.overflowed = True
            self._chunks.clear()
            self._size = 0
            self._wake()
            return
        if not self._paused:
            self._wake()

    def take(self, max_bytes: int | None = OUTPUT_FRAME_MAX_BYTES) -> bytes:
        """Take queued output (``b""`` if none), bounded by default to
        :data:`OUTPUT_FRAME_MAX_BYTES` (128 KiB) so a multi-MB backlog drains
        in smooth slices instead of one giant WebSocket frame."""
        with self._lock:
            if not self._chunks:
                return b""
            if max_bytes is None or max_bytes <= 0 or self._size <= max_bytes:
                if len(self._chunks) == 1:
                    data = self._chunks.popleft()
                else:
                    data = b"".join(self._chunks)
                    self._chunks.clear()
                self._size = 0
                return data
            parts: list[bytes] = []
            taken = 0
            while self._chunks and taken < max_bytes:
                head = self._chunks[0]
                room = max_bytes - taken
                if len(head) <= room:
                    parts.append(self._chunks.popleft())
                    taken += len(head)
                else:
                    if not parts:
                        # A single chunk larger than max_bytes: slice its head.
                        parts.append(head[:room])
                        self._chunks[0] = head[room:]
                        taken += room
                    break
            self._size -= taken
        return parts[0] if len(parts) == 1 else b"".join(parts)


class TerminalSession:
    """One real shell the user can type into, streamed over a WebSocket.

    The backend is injectable (tests pass a :class:`FakeBackend`); when omitted
    the best backend for the current OS is built via :func:`default_backend`.
    """

    def __init__(
        self,
        cwd: str | None = None,
        shell: str | None = None,
        *,
        argv: list[str] | None = None,
        cols: int = 80,
        rows: int = 24,
        backend: PtyBackend | None = None,
        below_normal: bool = False,
    ) -> None:
        if argv is None:
            shell, argv = resolve_shell(shell)
        self.id = new_id("term")
        self.cwd = cwd or str(Path.home())
        self.shell = shell or "shell"
        self.argv = list(argv)
        self.cols = cols
        self.rows = rows
        self.created_at = utcnow()
        self.backend: PtyBackend = backend if backend is not None else default_backend()
        self._started = False
        # Serializes write(): the WS handler, the studio /say endpoint, and the
        # studio automode background thread all type into the same PTY — without
        # a lock a Shift+Tab keystroke can land in the middle of a typed brief.
        self._write_lock = threading.Lock()
        # Serializes read() (v1.243.0). A Build pane's pump on the event loop
        # and the background drain thread can both read, and each chunk must
        # land in the tail and in every attached pane's subscription exactly
        # once, in order. subscribe() takes the same lock, so a pane's replay
        # snapshot and its live share can never overlap or leave a gap.
        self._read_lock = threading.Lock()
        self._subscribers: list[OutputSubscription] = []
        # How many live WebSocket attaches this session has seen (1 = initial
        # attach of a fresh shell; >1 = reconnect).
        self._attach_count = 0
        # Bounded O(1) deque ring buffer of recent output — context for the
        # per-terminal AI assist and scrollback replay on re-attach.
        self._tail_buf: Any = _TailRing(TAIL_MAX_BYTES)
        # True once the tail has been head-trimmed (or restored from a sliced
        # snapshot): its first bytes may sit mid-sequence, so replay serves
        # from a safe boundary instead (see _safe_replay_start).
        self._tail_truncated = False
        # True when we fell back to a pipe-based shell (no real TTY) because the
        # PTY backend spawned a shell that died immediately (e.g. a frozen build
        # missing the ConPTY host exe). Commands still run; fancy TTY apps don't.
        self.degraded = False
        # --- Background auto-drain (for the Creative Studio) ------------------
        # A Build-page pane drains the PTY through its WebSocket; the Studio,
        # by contrast, drives the CLI purely over HTTP with NO socket attached.
        # Without a reader the output is never consumed: the tail stays blank,
        # auto-mode detection is blind, and a chatty full-screen TUI (Claude
        # Code) STALLS the moment the OS output buffer fills. start_autodrain()
        # spawns a reader that keeps the PTY flowing regardless. It steps aside
        # whenever a live pane is attached (see add_consumer) so the two never
        # race for the same bytes.
        self._consumers = 0
        self._consumer_lock = threading.Lock()
        self._drain_thread: threading.Thread | None = None
        self._drain_stop = threading.Event()
        # Third plan TM9: ONE reader per session, whoever asks for it (the
        # agent's pane_spawn, the last page to detach, the boot restore).
        self._drain_lock = threading.Lock()
        # monotonic timestamp of the last NON-EMPTY read — "is the CLI actively
        # printing?" signal for the studio's phase detection (a running TUI
        # repaints its status bar about once a second).
        self.last_output_at: float = 0.0
        # Set the instant kill() runs. Real backends terminate the child
        # FIRE-AND-FORGET, and Windows can keep reporting the process alive
        # for a beat after terminate() returns (slow ConPTY teardown on
        # Server 2025 turned this into a CI-visible race: a say/write in
        # that window still saw alive=True). A session we killed is dead to
        # every caller the moment we killed it.
        self._killed = False
        #: v1.333.0: the pane was opened by an AGENT (``pane_spawn``), so its
        #: shell — and everything the shell starts, which inherits it — runs
        #: below normal priority. Panes the user opens stay Normal.
        self.below_normal = below_normal
        # --- modes a dead program can leave on (v1.333.0, terminals/modes) ---
        self._modes = ModeTracker()
        self._mouse_watch_due = False
        self._mouse_watch: threading.Thread | None = None
        self._watch_lock = threading.Lock()
        self._last_mouse_reset = 0.0
        self._child_check: tuple[float, bool] | None = None
        self._own_console = 0
        # --- a restored shell started at the wrong size (v1.338.0) ----------
        # Set by ``TerminalManager.restore`` (with the env it spawned the
        # shell with); cleared by the first input. See `restart_at_size`.
        self._respawn_env: dict | None = None
        self._untouched = False
        # Third plan TM2: a second start is under way / the last one failed
        # (the next resize may try again while nothing has been typed).
        self._restarting = False
        self._restart_failed = False
        #: Fourth plan TM3: the note under a terminal opened "with Iron
        #: Jarvis's tools" (``{note, leftovers, limitations}``), set by the
        #: launch route and shown on the row as ``tools``. Not saved: a
        #: reopened terminal is not given the tools again (D19).
        self.tools_note: dict[str, Any] | None = None
        # v1.837.0: lazy ConPTY rehydration — set when a restored pane starts
        # dormant with its saved scrollback and wakes its real shell on first
        # attach, write, or resize.
        self._dormant_wake: Callable[["TerminalSession"], None] | None = None
        self._wake_lock = threading.Lock()

    @property
    def dormant(self) -> bool:
        """True while this restored pane holds its saved scrollback without
        having spawned an OS shell process yet (v1.837.0)."""
        return self._dormant_wake is not None and not self._killed

    def ensure_started(self) -> bool:
        """Wake a dormant restored pane into a real shell (single-flight).

        No-op for already-running or killed panes. BLOCKING when waking;
        async callers should offload via ``asyncio.to_thread`` when
        :attr:`dormant` is True."""
        if self._dormant_wake is None or self._killed:
            return not self._killed
        with self._wake_lock:
            wake = self._dormant_wake
            if wake is None or self._killed:
                return not self._killed
            wake(self)
            self._dormant_wake = None
            return not self._killed

    def start(self, env: dict | None = None) -> "TerminalSession":
        """Spawn the shell (idempotent).

        A PUSHING backend (v1.248.0: the raw ConPTY) is handed :meth:`_ingest`
        BEFORE it spawns — its reader thread starts with the child, and a
        handler installed afterwards would miss the shell's first bytes."""
        if not self._started:
            if self.pushes_output:
                self.backend.set_output_handler(self._ingest, self._on_output_eof)
            if self.below_normal:
                # Read by the backends that can start a process below normal
                # (ConPTY, the pipe shell); the others ignore it.
                try:
                    self.backend.below_normal = True
                except Exception:  # noqa: BLE001 — a backend without the slot
                    pass
            self.backend.start(self.argv, self.cwd, env, self.cols, self.rows)
            self._started = True
        return self

    def write(self, data: str | bytes) -> None:
        if self._dormant_wake is not None:
            self.ensure_started()
        with self._write_lock:  # one writer at a time — keystrokes never interleave
            self._untouched = False  # someone typed: never restart this shell
            self.backend.write(data)

    def restart_at_size(self, cols: int, rows: int) -> bool:
        """Start a RESTORED pane's fresh shell again at the size the first
        pane to attach really has (v1.338.0). True when it did.

        A restored shell is spawned at the SAVED size, and that can be stale:
        the size is snapshotted every 30 s, so a crash right after a resize
        brings the pane back at the old one, and a window resized while the
        app was closed attaches at another. The new pseudoconsole has already
        drawn its prompt at the old width — wrapped where the pane's terminal
        does not wrap it — and after the attach's resize the two disagree
        about where the cursor is: every key landed over the prompt (found
        by the update rehearsal, ``tests/test_update_rehearsal_v1338.py``).

        Only while nothing has been typed into it since the restore — the
        shell has printed its prompt and nothing else, so starting it again
        loses nothing — and once per pane. The old shell's output is detached
        first, a fresh page is drawn, and only then does the new shell start,
        so the pane sees: old screen, fresh page, the new prompt. BLOCKING (a
        process spawn): call it off the event loop.

        Third plan TM2: the new shell is started FIRST, on its own thread, and
        waited for at most :data:`RESTART_START_WAIT_S` (a first start's bound
        for a Store shell). Until it has started nothing changes: the old shell
        stays attached, keeps its output and takes keys (no lock is held while
        Windows is asked). A start that fails or does not answer in time keeps
        the old shell, says so in one line on screen, and leaves the pane
        untouched so the next resize may try again (:meth:`restart_wanted`); a
        start that answers late is closed again. A key typed while the start
        waits keeps the old shell too."""
        from .modes import fresh_page

        if (cols, rows) == (self.cols, self.rows) or cols < 2 or rows < 2:
            return False
        if not self._untouched or self._killed or self._respawn_env is None:
            return False
        with self._write_lock:
            if not self._untouched or self._restarting:
                return False
            self._restarting = True
        try:
            try:
                new = type(self.backend)()
            except Exception:  # noqa: BLE001 — keep the shell we have
                return False
            old = self.backend
            pushing = self.pushes_output
            held = _HeldOutput()
            if pushing:
                new.set_output_handler(held.chunk, held.eof)
            if self.below_normal:
                try:
                    new.below_normal = True
                except Exception:  # noqa: BLE001
                    pass
            if not _start_within(
                new, self.argv, self.cwd, self._respawn_env, cols, rows, RESTART_START_WAIT_S
            ):
                # Fourth plan TM4: said once per failure streak, not again at
                # every resize that tries once more.
                if not self._restart_failed:
                    self.note_on_screen(RESTART_FAILED_NOTE)
                self._restart_failed = True
                return False
            with self._write_lock:
                if not self._untouched or self._killed:
                    # Typed into (or closed) while the new shell started: the
                    # old one is the pane's. The new one is closed below.
                    swapped = False
                else:
                    swapped = True
                    self._untouched = False  # once per pane, from here on
                    self._restart_failed = False
                    if pushing:
                        old.set_output_handler(None, None)  # its last bytes go nowhere
                    with self._read_lock:
                        self._record_locked(fresh_page(rows))
                        self._modes = ModeTracker()
                    self.backend = new
                    self.cols, self.rows = cols, rows
                    self._child_check = None
                    self._own_console = 0
            if not swapped:
                try:
                    new.kill()
                except Exception:  # noqa: BLE001
                    pass
                return False
            if pushing:
                held.forward_to(self._ingest, self._on_output_eof)
            try:
                old.kill()
            except Exception:  # noqa: BLE001 — it is detached either way
                pass
            return True
        finally:
            self._restarting = False

    def restart_possible(self, cols: int, rows: int) -> bool:
        """Fourth plan TM4: would :meth:`restart_at_size` try a second start
        at this size? The same checks it makes before it starts anything (no
        lock, no process): the socket runs only such a resize in the
        background, and every other resize exactly as before."""
        if (cols, rows) == (self.cols, self.rows) or cols < 2 or rows < 2:
            return False
        return bool(
            self._untouched and not self._killed and self._respawn_env is not None
            and not self._restarting
        )

    def restart_wanted(self) -> bool:
        """Third plan TM2: the last :meth:`restart_at_size` could not start the
        shell again and nothing has been typed since — the next resize may try
        again."""
        return bool(
            self._restart_failed and self._untouched and not self._restarting and not self._killed
        )

    def note_on_screen(self, text: str) -> None:
        """One line of Iron Jarvis's own on the pane's screen (and in its
        tail), never typed into the shell."""
        data = f"\r\n\x1b[33m[{text}]\x1b[0m\r\n".encode("utf-8")
        with self._read_lock:
            self._record_locked(data)

    def write_input(self, data: str | bytes) -> None:
        """What a PANE types (the WebSocket input path), v1.333.0.

        Exactly :meth:`write`, except that a mouse report sent to a Windows
        shell with NO program running in it is dropped: no shell reads mouse
        reports, so one arriving there means a program turned mouse tracking
        on and died without turning it off — the pane's xterm kept reporting
        every cell the pointer crossed and PowerShell printed them as text
        (the user's overnight bug). The first dropped report also tells the
        pane to stop (:data:`MODE_RESET`). BLOCKING (a process-table read, at
        most once a second, and only when a mouse report arrives): the route
        calls it off the event loop."""
        if has_mouse_report(data) and self._shell_is_idle():
            data = strip_mouse_reports(data)
            self._reset_mouse_modes(min_gap=MOUSE_RESET_GAP_S)
            if not data:
                return
        self.write(data)

    @property
    def shell_pid(self) -> int | None:
        """The shell's process id, when the backend knows it."""
        pid = getattr(self.backend, "pid", None)
        return pid if isinstance(pid, int) and pid > 0 else None

    #: Third plan TM12: console hosts are not programs a person ran.
    _NOT_PROGRAMS = frozenset({"conhost", "openconsole"})

    def running_program(self) -> str | None:
        """Third plan TM12: the name of the program running in this shell now
        (its first child on the pane's console, ``.exe`` dropped), or None —
        nothing running, the shell is not known, or the process table cannot
        be read. BLOCKING (a process-table read): the shutdown snapshot asks
        it, off the event loop. Never raises."""
        if not self.alive:
            return None
        pid = self.shell_pid
        if pid is None:
            return None
        try:
            import psutil

            for kid in self._console_children(psutil.Process(pid)):
                name = os.path.basename(str(kid.name() or "")).strip()
                if name.lower().endswith(".exe"):
                    name = name[:-4]
                if name and name.lower() not in self._NOT_PROGRAMS:
                    return name[:60]
        except Exception:  # noqa: BLE001 — unknown is said as nothing
            return None
        return None

    def _shell_is_idle(self) -> bool:
        """True when this pane runs a Windows shell (:data:`modes.NATIVE_SHELLS`)
        with no child process — nothing in it could have asked for mouse
        reports. Anything unknown answers False (never drop input on a guess).
        Cached for :data:`CHILD_CHECK_TTL_S`."""
        if not is_native_shell(self.argv) or not self.alive:
            return False
        pid = self.shell_pid
        if pid is None:
            return False
        now = time.monotonic()
        cached = self._child_check
        if cached is not None and now - cached[0] < CHILD_CHECK_TTL_S:
            return cached[1]
        try:
            import psutil

            idle = not self._console_children(psutil.Process(pid))
        except Exception:  # noqa: BLE001 — no psutil, a vanished shell: unknown
            idle = False
        self._child_check = (now, idle)
        return idle

    def _console_children(self, shell) -> list:
        """The shell's child processes that share the PANE'S console — the
        only ones that can read what the pane types (review, v1.333.0). A
        child that LEFT the console (``Start-Process``, a hidden dev server)
        is still the shell's child for hours; counting it switched the input
        filter off and kept the watcher waiting, so a dead program's mouse
        reports reached the shell again. Every child when the console cannot
        be read (not Windows, or the query failed): never drop on a guess."""
        kids = shell.children()
        if not kids:
            return kids
        from .pane_jobs import console_host_pid

        own = self._own_console or console_host_pid(shell.pid)
        if not own:
            return kids
        self._own_console = own
        return [k for k in kids if console_host_pid(k.pid) == own]

    def _reset_mouse_modes(self, *, min_gap: float = 0.0) -> None:
        """Push :data:`MODE_RESET` through the one output path: into the
        scrollback (a later replay ends with mouse tracking OFF) and to every
        attached pane, whose xterm then stops reporting."""
        now = time.monotonic()
        with self._read_lock:
            if min_gap and now - self._last_mouse_reset < min_gap:
                return
            self._last_mouse_reset = now
            self._record_locked(MODE_RESET)

    def _start_mouse_watch(self) -> None:
        """Mouse tracking just went ON. When the program that asked for it is
        a child of a Windows shell, wait (blocking on the processes, no poll)
        for every child to exit; if tracking is still on then, the program
        died without turning it off, and the pane is told to stop."""
        self._mouse_watch_due = False
        if self._killed:
            return
        if not is_native_shell(self.argv) or self.shell_pid is None:
            return
        # At most ONE watcher per pane, however often a program toggles the
        # mode: a running watcher already covers every later switch.
        with self._watch_lock:
            if self._mouse_watch is not None:
                return
            thread = threading.Thread(
                target=self._mouse_watch_loop, name=f"mouse-watch-{self.id}", daemon=True
            )
            self._mouse_watch = thread
        thread.start()

    def _mouse_watch_loop(self) -> None:
        finished = False
        try:
            import psutil

            shell = psutil.Process(self.shell_pid)
            while not self._killed:
                kids = self._console_children(shell)
                if kids:
                    for kid in kids:
                        while not self._killed:
                            try:
                                kid.wait(timeout=MOUSE_WATCH_WAIT_S)
                                break
                            except psutil.TimeoutExpired:
                                continue
                            except psutil.Error:
                                break
                    continue
                if self._drain_stop.wait(MOUSE_WATCH_GRACE_S):
                    return  # the pane was closed
                # A program started during the grace (a relaunch) is the one
                # that owns the mode now: watch IT, never reset it (review).
                if self._console_children(shell):
                    continue
                if not self._killed and self._modes.mouse_on:
                    self._reset_mouse_modes()
                break
            finished = True
        except Exception:  # noqa: BLE001 — no psutil, the shell is gone: nothing to do
            return
        finally:
            with self._watch_lock:
                self._mouse_watch = None
            # A switch ON printed while this watcher was finishing found it
            # still registered and started none: start one for it now. Only
            # after a normal finish — a failing watcher must not respawn.
            if finished and not self._killed and self._modes.mouse_on:
                self._start_mouse_watch()

    @property
    def pushes_output(self) -> bool:
        """True when the backend delivers output from its own reader thread
        (v1.248.0) — nothing needs to poll :meth:`read`, and no drain runs."""
        return bool(getattr(self.backend, "pushes_output", False))

    @property
    def output_finished(self) -> bool:
        """Has every byte this PTY will produce been recorded (v1.248.0)?

        A pushing backend's reader can still be delivering the last output
        for a moment after the shell has exited, so a pump that closed on
        "not alive" alone would cut the final lines off. A polling backend is
        finished whenever a read comes back empty, which its caller checks for
        itself; and a session WE killed is finished — nobody waits on the tail
        of a pane the user closed."""
        if not self.pushes_output or self._killed:
            return True
        return bool(getattr(self.backend, "output_finished", True))

    def read(self, max_bytes: int = 65536) -> bytes:
        """Non-blocking read of pending output (``b""`` if nothing ready).

        Every chunk is also delivered to each attached pane's
        :class:`OutputSubscription` (v1.243.0), so it no longer matters WHO
        reads — the pane's own pump, a second pane's, or the background drain
        thread. Serialized, so the tail and every subscription see each chunk
        once, in order. On a PUSHING backend there is nothing to poll: this
        returns ``b""`` and the backend's reader thread records output through
        :meth:`_ingest` instead."""
        answer_da1 = False
        with self._read_lock:
            data = self.backend.read_nonblocking(max_bytes)
            if data:
                answer_da1 = self._record_locked(data)
        if answer_da1:
            self._answer_da1()
        if self._mouse_watch_due:
            self._start_mouse_watch()
        return data

    def _ingest(self, data: bytes) -> None:
        """A pushing backend's reader thread hands each chunk HERE (v1.248.0),
        the moment it exists — through the same :meth:`_record_locked` that
        :meth:`read` uses, so the tail, ``output_seq``, the attached panes and
        the DA1 answer cannot drift between a polled and a pushed backend."""
        if not data:
            return
        with self._read_lock:
            answer_da1 = self._record_locked(data)
        if answer_da1:
            self._answer_da1()
        if self._mouse_watch_due:
            self._start_mouse_watch()

    @property
    def _tail(self) -> Any:
        return self._tail_buf

    @_tail.setter
    def _tail(self, value: Any) -> None:
        if isinstance(value, _TailRing):
            self._tail_buf = value
            return
        if isinstance(value, (bytes, bytearray, memoryview)):
            ring = _TailRing(TAIL_MAX_BYTES)
            if value:
                ring._chunks.append(bytes(value))
                ring._size = len(value)
            self._tail_buf = ring
            return
        self._tail_buf = value

    def _record_locked(self, data: bytes) -> bool:
        """THE one place terminal output is processed. The caller holds
        ``_read_lock``. Returns whether the terminal's DA1 question needs the
        SESSION's answer (see :func:`_asks_device_attributes`)."""
        if isinstance(self._tail_buf, _TailRing):
            if self._tail_buf.append(data):
                self._tail_truncated = True
        else:
            self._tail_buf += data
            if len(self._tail_buf) > TAIL_MAX_BYTES:
                del self._tail_buf[: len(self._tail_buf) - TAIL_MAX_BYTES]
                self._tail_truncated = True
        self.last_output_at = time.monotonic()
        self.output_seq += 1
        # v1.333.0: follow the mouse/paste switches as they are printed; the
        # moment tracking goes ON, the caller starts the watcher that turns it
        # off again if the program dies without doing so (outside this lock).
        was_on = self._modes.mouse_on
        self._modes.feed(data)
        if self._modes.mouse_on and not was_on:
            self._mouse_watch_due = True
        for sub in self._subscribers:
            sub._push(data)
        # Nobody attached means nobody to answer the terminal's questions —
        # see _asks_device_attributes (v1.245.0).
        return not self._subscribers and _asks_device_attributes(data)

    def _answer_da1(self) -> None:
        # Straight to the backend: the SESSION answering its own console is
        # not input, so it must not count as typing (`_untouched`).
        try:
            with self._write_lock:
                self.backend.write(_DA1_REPLY)
        except Exception:  # noqa: BLE001 — a dying PTY needs no answer
            pass

    def _on_output_eof(self) -> None:
        """A pushing backend's output has ENDED (v1.248.0): wake every attached
        pane, so its pump sees the exit now instead of at its next timeout."""
        with self._read_lock:
            subs = list(self._subscribers)
        for sub in subs:
            sub._wake()

    # --- Live attaches (v1.243.0) -------------------------------------------

    def subscribe(
        self, limit: int = ATTACH_BACKLOG_MAX_BYTES
    ) -> tuple[bytes, OutputSubscription]:
        """Attach a live pane: its replay AND its share of everything after.

        The scrollback snapshot and the registration happen under ONE hold of
        the read lock, so no chunk can land between them — every byte is in
        the replay or in the subscription, never both and never neither."""
        if self._dormant_wake is not None:
            self.ensure_started()
        with self._read_lock:
            history = self._scrollback_bytes_locked()
            sub = OutputSubscription(self._read_lock, limit)
            self._subscribers.append(sub)
            self._attach_count += 1
        self.add_consumer()
        return history, sub

    def unsubscribe(self, sub: OutputSubscription) -> None:
        """Detach a pane (idempotent). The last one out hands the PTY to the
        background drain — see :meth:`remove_consumer`."""
        with self._read_lock:
            try:
                self._subscribers.remove(sub)
            except ValueError:
                return  # already detached — keep the consumer count balanced
        self.remove_consumer()

    # --- Live consumers + background auto-drain --------------------------

    def add_consumer(self) -> None:
        """Register a live output consumer (a Build-page WebSocket pane). While
        any consumer is attached it does the reading, so the background
        auto-drain steps aside rather than run a second reader."""
        with self._consumer_lock:
            self._consumers += 1

    def remove_consumer(self) -> None:
        """Drop a previously-registered live consumer.

        THE LAST ONE OUT STARTS THE DRAIN (v1.243.0). A PTY nobody reads fills
        its output pipe, and the program in it BLOCKS on its next write — so a
        Claude left working in a Build pane simply stopped when the user
        switched to another page, and resumed only when they came back (the
        Studio hit this first; see start_autodrain). The drain keeps output
        flowing into the tail and steps aside again when a pane re-attaches."""
        with self._consumer_lock:
            if self._consumers > 0:
                self._consumers -= 1
            nobody = self._consumers == 0
        if nobody and self.alive:
            self.start_autodrain()

    @property
    def has_consumer(self) -> bool:
        with self._consumer_lock:
            return self._consumers > 0

    def start_autodrain(self) -> None:
        """Begin draining output in the background so it's captured even when no
        WebSocket is attached (the Creative Studio case). Idempotent — safe to
        call more than once on the same session.

        A PUSHING backend needs none (v1.248.0): its own reader thread never
        stops reading, so a PTY nobody watches cannot fill up and the tail is
        always current — a drain here would only poll an empty queue.

        Third plan TM9: a terminal an AGENT opens (``pane_spawn``) calls this
        too — on a polled backend (Linux, Mac, the Windows fallbacks) nothing
        else read it, and ``pane_read`` said it printed nothing. Started under
        a lock, so two callers at once still make ONE reader."""
        if self.pushes_output:
            return
        with self._drain_lock:
            if self._drain_thread is not None:
                return
            self._drain_stop.clear()
            thread = threading.Thread(
                target=self._drain_loop, name=f"drain-{self.id}", daemon=True
            )
            self._drain_thread = thread
        thread.start()

    #: Third plan TM9: at most this many reads take what a shell that has just
    #: ended left unread (each up to 64 KB), so the reader always stops.
    _LAST_READS = 64

    def _drain_loop(self) -> None:
        """Keep the PTY flowing into the tail. Yields to a live pane (which
        reads and fills the tail itself); when alone, reads and discards the
        live bytes — the scrollback captured in the tail is what the Studio
        tail endpoint serves and what auto-mode detection reads."""
        while not self._drain_stop.is_set():
            if not self.alive:
                # Third plan TM9: the shell ENDED (nobody closed it): what it
                # printed last is still waiting — a command's final lines, an
                # error before the exit. Record it before stopping.
                if not self._killed:
                    for _ in range(self._LAST_READS):
                        try:
                            if not self.read():
                                break
                        except Exception:  # noqa: BLE001 - a dying backend
                            break
                break
            if self.has_consumer:  # a WS pane is reading — one reader is enough
                # (a read here would no longer steal from it — read() delivers
                # to every attached pane — but two pollers is wasted work)
                time.sleep(0.05)
                continue
            try:
                data = self.read()  # into _tail; live bytes discarded (nobody watching)
            except Exception:  # pragma: no cover - a dying backend just ends the loop
                break
            if not data:
                time.sleep(0.03)

    def output_tail(self) -> str:
        """Recent output as CLEAN text (ANSI stripped) for the AI assist.

        Only the last ~32KB is decoded — the AI needs a short window, and the
        full scrollback can be up to :data:`TAIL_MAX_BYTES`. The window is cut
        at a byte offset, so it is decoded by :func:`_utf8_window` (v1.248.0)."""
        with self._read_lock:
            raw = (
                self._tail_buf.tail_bytes(OUTPUT_TAIL_BYTES)
                if isinstance(self._tail_buf, _TailRing)
                else bytes(self._tail_buf[-OUTPUT_TAIL_BYTES:])
            )
        text = _utf8_window(raw)
        return _ANSI_RE.sub("", text)

    def output_tail_is_whole(self) -> bool:
        """True when :meth:`output_tail` holds EVERYTHING this pane printed
        since it started: nothing scrolled out of it (v1.499.1, terminal help's
        client folder: a ``cd`` that scrolled out cannot be seen)."""
        with self._read_lock:
            return not self._tail_truncated and len(self._tail_buf) <= OUTPUT_TAIL_BYTES

    def _scrollback_bytes_locked(self) -> bytes:
        """Caller holds ``_read_lock``."""
        raw = bytes(self._tail_buf)
        if self._tail_truncated:
            return raw[_safe_replay_start(raw):]
        return raw

    def scrollback_bytes(self) -> bytes:
        """The raw recent output (with ANSI intact) to REPLAY into a re-attaching
        pane so it renders its history instead of a blank screen. A truncated
        tail is served from a safe boundary — its raw head can sit mid escape
        sequence / mid code point and would render as garbage."""
        with self._read_lock:
            return self._scrollback_bytes_locked()

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = clamp_terminal_size(cols, rows)
        if self._dormant_wake is not None:
            self.cols = cols
            self.rows = rows
            self.ensure_started()
            return
        self.backend.resize(cols, rows)
        self.cols = cols
        self.rows = rows

    def kill(self) -> None:
        self._dormant_wake = None
        self._drain_stop.set()  # stop the background reader before the PTY dies
        self._killed = True  # alive flips NOW — backend termination may lag
        self.backend.kill()

    @property
    def alive(self) -> bool:
        return self._started and not self._killed and self.backend.is_alive()

    @property
    def exit_code(self) -> int | None:
        return self.backend.exit_code

    def ended_by_itself(self) -> bool:
        """Third plan TM11: did this shell END ON ITS OWN in a terminal that
        worked — as opposed to a terminal that never worked (the v1.190.0
        build with no console host: its shell died silently)?

        True only when it was started, nobody closed it, it is no longer
        running, and the terminal is shown to have worked: it printed
        something (a polled backend's leftover output is read and recorded
        first, so it is also kept for the user), or it returned an ordinary
        exit code (0 from a profile that exits, 1, 127 for a wrong shell
        path — see :func:`~.backend.exit_says_pty_failed`). No output and no
        exit code, or a Windows start failure code, answers False: that is
        the one case the pipe-shell fallback exists for. BLOCKING (a few
        non-blocking reads at most)."""
        if not self._started or self._killed:
            return False
        try:
            if self.backend.is_alive():
                return False
        except Exception:  # noqa: BLE001 — a backend that cannot say
            return False
        if not self.pushes_output:
            for _ in range(self._LAST_READS):
                try:
                    if not self.read():
                        break
                except Exception:  # noqa: BLE001
                    break
        if self.output_seq > 0:
            return True
        from .backend import exit_says_pty_failed

        code = self.exit_code
        try:
            killed = code is not None and int(code) < 0
        except (TypeError, ValueError):
            killed = False
        if killed:
            # Group 22 (TM11 applied): a shell KILLED (a signal) before it
            # printed a byte has not shown the terminal working — it did not
            # end by itself. The pipe-shell fallback stays its safe answer.
            return False
        return not exit_says_pty_failed(code)

    # ---- what the agent in this pane is doing (v1.217.0) ------------------
    #: What the Launch catalog started here, when it knows ("claude" /
    #: "codex" / "pi"). Set by the caller; beats sniffing the scrollback.
    #: None for an ordinary shell.
    agent_cli: str | None = None
    #: v1.245.0: the CLI that was running here when the daemon last stopped.
    #: Set on RESTORE — the shell comes back fresh, the CLI died with the old
    #: daemon — so the pane can offer a one-click Resume instead of a chip
    #: claiming a CLI that is not running. Cleared on Resume or Dismiss.
    resume_cli: str | None = None
    #: 24-c: True for a pane RESTORE reopened after a restart. Its scrollback
    #: is the dead program's last screen, which can still read as a question
    #: or as work; the board (``harness/board``) shows no card for it until
    #: a tool is named again (``agent_cli``: Resume or Launch).
    restored: bool = False
    #: 24-c: the Launch-catalog id of the SET-UP press that opened this pane
    #: (``routes/terminals.set_up_press``: a set-up job such as
    #: "ollama-starter" or "claude-code-install", or a coding tool's own Sign
    #: in), set by ``TerminalManager.create`` before the pane is registered.
    #: Set-up is not coding work, so the board shows no card for it; cleared
    #: when Resume or the Launch menu names a tool here (``PATCH
    #: /terminals/{id}`` with ``agent_cli``).
    setup_job: str | None = None
    #: v1.245.0: bumped on every non-empty read — how the periodic snapshot
    #: knows a pane printed since the last write.
    output_seq: int = 0
    #: A human handle for this pane, unique among live panes. Agents address
    #: panes by name; the id stays the stable machine handle.
    pane_name: str | None = None
    #: What this pane is ALLOWED to do (v1.238.0, plan §4.2 / D20) — the
    #: server-side half of the Capabilities checklist. ``None`` means "no
    #: capabilities": an upgraded install, a restored snapshot written before
    #: the field existed, and a hand-made session all read that way, and every
    #: gate treats it as all-``False``. Never read this dict directly — a raw
    #: value can be a JSON string — read :meth:`capability` or
    #: :meth:`effective_capabilities`.
    capabilities: dict[str, bool] | None = None
    #: Identity this pane exports to anything it runs (v1.217.0) — see
    #: `TerminalManager.create`. A plain dict, not the process environment:
    #: the shell is already spawned by the time we know the pane's id.
    pane_env_extra: dict[str, str] | None = None
    #: v1.302.0: which subscription account each vendor CLI in this pane runs
    #: as — Iron-Proxy provider -> ``{"id", "title", "source"[, "note"]}``
    #: (``id`` None = this PC's own login). Fixed for the pane's life: its
    #: shell was STARTED with that account's home variable, and a running CLI
    #: cannot change account. ``None`` for a pane that has none.
    accounts: dict[str, dict[str, Any]] | None = None
    #: v1.303.0: the Claude Code conversation id THIS app started here
    #: (`claude --session-id <uuid>` / `claude --resume <id>`), so "continue on
    #: the next account" carries THAT conversation and Resume reopens it. None
    #: when the user typed `claude` themselves.
    claude_session_id: str | None = None
    #: v1.303.2: set on the pane "continue on the next account" opened —
    #: ``{from_id, from_title, session_id, carried_path, at}`` (``carried_path``
    #: = the COPY in this pane's account home, None when nothing was carried;
    #: ``at`` = when the pane was opened, ISO UTC). Watched for a resume that
    #: the account refused while the pane still runs THAT conversation.
    continued_from: dict[str, Any] | None = None
    #: v1.303.3: a "Sign in: <account>" pane — the Iron-Proxy profile id it
    #: signs in and that account's provider (``terminals.signin_watch``), and
    #: whether Iron-Proxy has since confirmed the login (``signed_in``).
    signin_for: str | None = None
    signin_provider: str = ""
    signed_in: bool = False
    _signin_future: Any = None
    _signin_checks: int = 0

    def pane_env(self) -> dict[str, str]:
        """The `IRONJARVIS_*` identity for this pane, or `{}` for a pane that
        predates it (a restored snapshot, a hand-made session)."""
        return dict(self.pane_env_extra or {})

    # ---- capabilities (v1.238.0) -----------------------------------------

    def effective_capabilities(self) -> dict[str, bool]:
        """The five capabilities as real booleans — what every surface shows."""
        return normalise_pane_capabilities(self.capabilities)

    def capability(self, name: str) -> bool:
        """Whether this pane has ``name`` enabled RIGHT NOW. Fail-closed.

        The one question a gate asks. A pane with no ``capabilities``, a pane
        whose snapshot predates the field, a name outside the canonical five,
        and a value that merely looks affirmative all answer ``False``.
        """
        return self.effective_capabilities().get(name, False)

    def update_capabilities(self, patch: Any) -> dict[str, bool]:
        """PARTIAL update: a key the caller did not send keeps its value.

        The Capabilities popover toggles ONE box and PATCHes, so a merge that
        replaced the whole mapping would silently clear the other four — the
        same shape of bug the remote-agent registry paid for when a re-POST
        destroyed the credential it did not carry. Sending ``{"files": false}``
        is how a capability is turned off; omitting it is how it is kept.
        """
        merged = self.effective_capabilities()
        if isinstance(patch, Mapping):
            supplied = {k: v for k, v in patch.items() if k in PANE_CAPABILITY_KEYS}
            merged = normalise_pane_capabilities({**merged, **supplied})
        self.capabilities = merged
        return dict(merged)

    def activity(self, *, seen: bool = True) -> "PaneActivity":
        """Classify what is happening in this pane, from its own output tail.

        `seen` is a fact about the UI (has the user looked since the last
        output?), so the caller supplies it — it is the only thing separating
        `done` from `idle`. See `terminals/agent_state.py` for why an
        unrecognised pane reports `unknown` rather than `idle`.
        """
        from . import agent_state

        # ONE classification per output change (v1.245.0). The Build page
        # polls every 2.5 s and each poll decoded a 32 KB tail and ran the
        # classifier's regexes over it for every pane — 93% of the daemon's
        # traffic, all of it on the one event loop. Nothing it reads changes
        # unless the pane printed, its CLI changed, or it died.
        alive = self.alive
        key = (self.output_seq, len(self._tail), self.agent_cli, seen, alive)
        cached = getattr(self, "_activity_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        tail = self.output_tail()
        result = agent_state.classify(
            tail,
            cli=self.agent_cli,
            seen=seen,
            alive=alive,
        )
        self._activity_cache = (key, result)
        self._note_limit(tail if alive and result.cli == "claude" else "")
        return result

    # ---- a carried conversation the account refused (v1.303.2) -----------
    #: What the carried FILE records (``refresh_resume_check``, blocking,
    #: threadpool only): ``(Failure, since)`` or None. Only the file RAISES a
    #: resume failure — tool output on screen can read like Claude's own
    #: error (review) — and the screen only CLEARS it (``_resume_problem``).
    _resume_file: Any = None
    _resume_file_key: Any = None
    _resume_watch: Any = None

    def watching_resume(self) -> bool:
        """True while this pane runs the conversation it was handed: opened by
        "continue on the next account", carried, and not since started fresh."""
        cf = self.continued_from or {}
        return bool(
            cf.get("carried_path")
            and cf.get("session_id")
            and cf.get("session_id") == self.claude_session_id
        )

    def refresh_resume_check(self) -> None:
        """Read the carried conversation's newest records (a bounded tail)
        when the file changed since the last read. BLOCKING: the sync
        activity route calls it on the threadpool; ``info()`` never does."""
        from .resume_failed import FileWatch

        if not self.watching_resume():
            self._resume_file, self._resume_file_key = None, None
            self._resume_watch = None
            return
        cf = self.continued_from or {}
        path = str(cf.get("carried_path"))
        try:
            st = os.stat(path)
            key = (path, st.st_size, st.st_mtime_ns, cf.get("at"))
        except OSError:
            self._resume_file, self._resume_file_key = None, None
            return
        if key == self._resume_file_key:
            return
        # v1.333.0: only what was APPENDED since the last read is read and
        # parsed (resume_failed.FileWatch) — the file grows on nearly every
        # 2.5 s poll while Claude answers, and each poll re-read 256 KB.
        after = str(cf.get("at") or "")
        watch = self._resume_watch
        if watch is None or watch.path != path or watch.after != after:
            watch = self._resume_watch = FileWatch(path, after)
        found = watch.check()
        self._resume_file = (found, found.when) if found is not None else None
        self._resume_file_key = key

    def _resume_problem(self) -> Any:
        """The carried file's ``(Failure, since)``, or None — also None while
        the pane shows Claude WORKING again (the screen only clears). Reads
        the caches only."""
        act = self.activity()
        if not self.watching_resume() or act.state.value == "working":
            return None
        return self._resume_file

    def resume_failed_info(self) -> dict[str, Any] | None:
        """``{line, since}`` while the account refused the carried
        conversation, else None."""
        got = self._resume_problem()
        if not got or got[0].kind != "failed":
            return None
        return {"line": got[0].line, "since": got[1]}

    def sign_in_info(self) -> dict[str, Any] | None:
        """``{line, since, account: {id, title}}`` while the account this pane
        runs on is signed out (a resume cannot be judged until it signs in)."""
        got = self._resume_problem()
        if not got or got[0].kind != "sign_in":
            return None
        rec = (self.accounts or {}).get("anthropic") or {}
        return {
            "line": got[0].line,
            "since": got[1],
            "account": {"id": rec.get("id"), "title": rec.get("title")},
        }

    def clear_resume_problem(self) -> None:
        self._resume_file = self._resume_file_key = None

    # ---- the account limit (v1.303.0) ------------------------------------
    #: The live limit line (``limit_state.PaneLimit``) and when it was first
    #: seen; recomputed in the SAME cached step as :meth:`activity`.
    _limit: Any = None
    _limit_since: str | None = None

    def _note_limit(self, tail: str) -> None:
        from datetime import datetime, timezone

        from .limit_state import detect_limit

        found = detect_limit(tail) if tail else None
        if found is None:
            self._limit, self._limit_since = None, None
            return
        if self._limit is None:
            # `since` holds while the limit stays on screen (a countdown
            # repaints the line); a cleared limit starts a new one.
            self._limit_since = datetime.now(timezone.utc).isoformat()
        self._limit = found

    _resume_command_cache: str | None = None

    def decide_claude_resume(self) -> None:
        """v1.303.0: reopen the conversation this app started BY ID — but only
        while that id is still the NEWEST conversation in its folder of the
        pane's Claude home (the user may have /clear-ed into a new id before
        the restart); otherwise `claude --continue`. BLOCKING (a glob + one
        folder's stats): the manager calls it from ``restore`` — never from
        ``info()``, which async callers (pane tools) run on the event loop."""
        from .ai_clis import RESUME_COMMANDS
        from .continue_on import claude_home, newest_recorded

        try:
            by_id = newest_recorded(claude_home(self), self.claude_session_id) is not None
        except Exception:  # noqa: BLE001 — a restore never fails on this
            by_id = False
        self._resume_command_cache = (
            f"claude --resume {self.claude_session_id}" if by_id else RESUME_COMMANDS["claude"]
        )

    def _claude_resume_command(self) -> str:
        """The decision ``restore`` made, read only — no filesystem here."""
        from .ai_clis import RESUME_COMMANDS

        return self._resume_command_cache or RESUME_COMMANDS["claude"]

    def limit_info(self) -> dict[str, Any] | None:
        """``{line, kind, since, reset_words?, reset_at?}`` while a Claude Code
        in this pane shows its account's limit, else None. Reads the cached
        classification (refreshes it when the pane printed since)."""
        self.activity()
        found = self._limit
        if found is None:
            return None
        out: dict[str, Any] = {"line": found.line, "kind": found.kind, "since": self._limit_since}
        if found.reset_words:
            out["reset_words"] = found.reset_words
        if found.reset_at is not None:
            out["reset_at"] = found.reset_at.isoformat()
        return out

    def info(self) -> dict[str, Any]:
        from .ai_clis import RESUME_COMMANDS

        act = self.activity()
        row = {
            "id": self.id,
            "cwd": self.cwd,
            "shell": self.shell,
            "argv": list(self.argv),
            "cols": self.cols,
            "rows": self.rows,
            "alive": self.alive,
            "exit_code": self.exit_code,
            "degraded": self.degraded,
            "created_at": self.created_at.isoformat(),
            # v1.217.0 additive. `state` is never absent and never guesses:
            # "unknown" is a real answer meaning "we cannot tell", NOT a
            # missing field and NOT completion.
            "name": self.pane_name,
            "agent_cli": act.cli,
            "state": act.state.value,
            "state_line": act.line,
            # v1.245.0 additive: the CLI a restart ended, and the command that
            # resumes its last conversation ("" = no known way, so no button).
            "resume_cli": self.resume_cli,
            "resume_command": (
                self._claude_resume_command()
                if self.resume_cli == "claude" and self.claude_session_id
                else RESUME_COMMANDS.get(self.resume_cli or "", "")
            ),
            # v1.238.0 additive, and ALWAYS all five keys: a surface that has to
            # ask whether the field is present would render a pane's
            # capabilities differently depending on when the pane was made.
            "capabilities": self.effective_capabilities(),
        }
        # v1.302.0 additive, ONLY for a pane that has accounts (every other row
        # is byte-identical to v1.301.0). The live per-account `state` is added
        # by the routes from Iron-Proxy's CACHED snapshot, never here.
        if self.claude_session_id:  # v1.303.0 additive
            row["claude_session_id"] = self.claude_session_id
        if self.signin_for:  # v1.303.3 additive: a sign-in pane
            row["signin_for"] = self.signin_for
            if self.signed_in:
                row["signed_in"] = True
        if self.continued_from:  # v1.303.2 additive
            row["continued_from"] = dict(self.continued_from)
            failed = self.resume_failed_info()
            if failed:
                row["resume_failed"] = failed
            signed_out = self.sign_in_info()
            if signed_out:
                row["sign_in_needed"] = signed_out
        # v1.303.0 additive, ONLY while a limit is on screen.
        limit = self.limit_info()
        if limit:
            row["limit"] = limit
        if self.accounts:
            # Only the row keys: the recorded home/unset stay in the daemon.
            row["accounts"] = {
                p: {k: a[k] for k in ("id", "title", "source", "note") if k in a}
                for p, a in self.accounts.items()
            }
        if self.tools_note:  # fourth plan TM3 additive: a "with tools" terminal
            row["tools"] = {
                "note": str(self.tools_note.get("note") or ""),
                "leftovers": list(self.tools_note.get("leftovers") or []),
                "limitations": list(self.tools_note.get("limitations") or []),
            }
        return row
