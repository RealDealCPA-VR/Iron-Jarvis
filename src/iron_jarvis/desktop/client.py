"""One question to the desktop child (next leaps 35-a).

Every question is ONE short-lived child (``iron_jarvis.desktop_worker``,
``ironjarvis.exe desktop-worker`` in the packaged app) started through
``core/procs`` and killed at its deadline: Windows UI Automation is COM, and a
call into another program's window can wait inside Windows (the v1.410.2
rule). The daemon never imports ``comtypes``.

:data:`OFF_ENV` = ``off`` never starts the child (the test suite: a test must
never look into the developer's own windows; the real-window test takes it
away for the Notepad it starts itself).

Next leaps 35-b: ACTING is another child, ``iron_jarvis.desktop_act_worker``
(``ironjarvis.exe desktop-act-worker``), so the reading child stays one that
can only read (``tests/test_leap35a_worker_pin.py``). :func:`act` runs it
through ``procs.run_async``: the child dies with the await, so Stop
(``POST /desktop/stop``) ends it at once, process tree and all. Its answer
lost (a deadline, a Stop after it began) is an UNKNOWN outcome, never a
retry (``desktop/acting.py``).
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import queue
import sys
import threading
import time
from typing import Any

WORKER_SUBCOMMAND = "desktop-worker"
#: 35-b: the acting child's hidden command in the packaged app.
ACT_SUBCOMMAND = "desktop-act-worker"
OFF_ENV = "IRONJARVIS_DESKTOP_READ"
#: Bounds on one question (seconds), on top of the child's own start.
WORKER_START_S = 15.0
#: Bound on reaping a killed warm worker child.
REAP_S = 2.0
#: Standard pipe / devnull sentinel values passed to ``core/procs.spawn``.
_PIPE = -1
_DEVNULL = -3
WINDOWS_S, LOOK_S, PICTURE_S, READY_S = 15.0, 30.0, 20.0, 20.0
#: 35-b: one action, its keys' wait for the user's own input to pause
#: (``desktop_act_worker.IDLE_WAIT_S``) and the picture after it.
ACT_S = 45.0
NOT_WINDOWS = "Reading other programs' windows needs Windows."
OFF_WORDS = "Reading other programs' windows is turned off here."
NO_ANSWER = (
    "The program did not answer in time, so its window was not read. If it is busy or shows a "
    "message box, wait for it or close the box, then ask again."
)
NO_CHILD = "Iron Jarvis could not start its helper for reading windows ({kind})."


def available() -> bool:
    """Whether this PC can read other programs' windows at all (Windows).
    The chat lanes arm the desktop tools only where it is true."""
    return sys.platform == "win32"


def _worker_argv() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, WORKER_SUBCOMMAND]
    return [sys.executable, "-m", "iron_jarvis.desktop_worker"]


def _act_argv() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, ACT_SUBCOMMAND]
    return [sys.executable, "-m", "iron_jarvis.desktop_act_worker"]


class _WorkerChild:
    def __init__(self, proc: Any, argv: list[str], on_eof: Any = None) -> None:
        self.proc = proc
        self.argv = argv
        self.lines: "queue.Queue[bytes | None]" = queue.Queue()
        self.fresh = True
        self._on_eof = on_eof
        threading.Thread(target=self._read, name="desktop-worker-out", daemon=True).start()

    def _read(self) -> None:
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                self.lines.put(raw)
        except Exception:  # noqa: BLE001 — closed pipe ends reader
            pass
        finally:
            self.lines.put(None)
            try:
                self.proc.wait(timeout=REAP_S)
            except Exception:  # noqa: BLE001
                pass
            if self._on_eof is not None:
                try:
                    self._on_eof(self)
                except Exception:  # noqa: BLE001
                    pass

    def alive(self) -> bool:
        try:
            return self.proc.poll() is None
        except Exception:  # noqa: BLE001
            return False


class _WorkerPool:
    """Lazy warm persistent desktop reading worker (mirrors ``voice_speak.SpeakService``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._child: "_WorkerChild | None" = None
        self._shutdown_registered = False
        self.started = 0

    def _end(self, child: "_WorkerChild | None") -> list[int]:
        if child is None:
            return []
        from ..core import procs  # noqa: PLC0415

        pid = getattr(child.proc, "pid", None)
        try:
            if sys.platform == "win32" or child.alive():
                procs.kill_tree(child.proc)
            try:
                child.proc.wait(timeout=REAP_S)
            except Exception:  # noqa: BLE001
                pass
        finally:
            try:
                procs.release(child.proc)
            except Exception:  # noqa: BLE001
                pass
            for pipe in (getattr(child.proc, "stdin", None), getattr(child.proc, "stdout", None)):
                try:
                    if pipe is not None:
                        pipe.close()
                except Exception:  # noqa: BLE001
                    pass
        return [int(pid)] if pid else []

    def _reap_if_current(self, child: _WorkerChild) -> None:
        with self._lock:
            if self._child is child:
                self._child = None
                self._end(child)

    def _on_end_all(self, session_id: "str | None") -> list[int]:
        return self.close() if session_id is None else []

    def _spawn(self, cmd: list[str]) -> _WorkerChild:
        from ..core import procs  # noqa: PLC0415

        if not self._shutdown_registered:
            self._shutdown_registered = True
            atexit.register(self.close)
            procs.add_end_hook(self._on_end_all)
        proc = procs.spawn(cmd, stdin=_PIPE, stdout=_PIPE, stderr=_DEVNULL)
        self.started += 1
        return _WorkerChild(proc, cmd, on_eof=self._reap_if_current)

    def _read_answer(self, child: _WorkerChild, budget: float) -> dict[str, Any]:
        end = time.monotonic() + budget
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError
            try:
                raw = child.lines.get(timeout=min(left, 0.25))
            except queue.Empty:
                continue
            if raw is None:
                raise EOFError
            try:
                out = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if isinstance(out, dict):
                return out

    def ask(self, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        cmd = list(_worker_argv())
        with self._lock:
            for attempt in (1, 2):
                child = self._child
                if child is not None and (not child.alive() or child.argv != cmd):
                    self._end(child)
                    child = self._child = None
                if child is None:
                    try:
                        child = self._child = self._spawn(cmd)
                    except Exception as exc:  # noqa: BLE001 — a refused spawn
                        return {"ok": False, "code": "no_child", "error": NO_CHILD.format(kind=type(exc).__name__)}
                was_fresh = child.fresh
                budget = float(timeout) + (WORKER_START_S if was_fresh else 0.0)
                try:
                    child.proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
                    child.proc.stdin.flush()
                    out = self._read_answer(child, budget)
                except TimeoutError:
                    self._end(child)
                    self._child = None
                    return {"ok": False, "code": "no_answer", "error": NO_ANSWER, "timed_out": True}
                except (EOFError, OSError, ValueError):
                    self._end(child)
                    self._child = None
                    if attempt == 1 and not was_fresh:
                        continue  # warm worker exited on idle or crashed: retry once
                    return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's helper for reading windows stopped without an answer."}
                child.fresh = False
                return out
        return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's helper for reading windows stopped without an answer."}

    def running(self) -> bool:
        child = self._child
        return child is not None and child.alive()

    def close(self) -> list[int]:
        with self._lock:
            child = self._child
            self._child = None
            return self._end(child)


_POOL = _WorkerPool()


def close_worker() -> list[int]:
    """Stop the warm desktop reading helper child if running."""
    return _POOL.close()


def ask_blocking(request: dict[str, Any], timeout: float) -> dict[str, Any]:
    """One request to the warm reading child (spawned lazily, auto-exits when
    idle). BLOCKING; never raises: a child that does not answer is an ordinary
    refusal, in words."""
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": NOT_WINDOWS}
    if os.environ.get(OFF_ENV) == "off":
        return {"ok": False, "code": "off", "error": OFF_WORDS}
    return _POOL.ask(request, timeout)


async def ask(request: dict[str, Any], timeout: float) -> dict[str, Any]:
    """:func:`ask_blocking` off the event loop."""
    return await asyncio.to_thread(ask_blocking, request, timeout)


async def act(request: dict[str, Any], timeout: float = ACT_S) -> dict[str, Any]:
    """One request to a fresh ACTING child (35-b), cancellable: a cancelled
    await kills the child's process tree (``procs.run_async``) and the
    CancelledError is re-raised for the caller to word. Never raises
    otherwise: a child that does not answer is ``{"ok": False, "code":
    "no_answer", "lost": True}``, an answer that never came."""
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": NOT_WINDOWS}
    if os.environ.get(OFF_ENV) == "off":
        return {"ok": False, "code": "off", "error": OFF_WORDS}
    from ..core import procs  # noqa: PLC0415

    try:
        result = await procs.run_async(
            _act_argv(), timeout=timeout + WORKER_START_S, input=json.dumps(request).encode("utf-8")
        )
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — a refused spawn: nothing was started
        return {"ok": False, "code": "no_child", "error": NO_CHILD.format(kind=type(exc).__name__)}
    if result.timed_out:
        return {"ok": False, "code": "no_answer", "lost": True}
    try:
        out = json.loads((result.stdout or b"").decode("utf-8", errors="replace") or "null")
    except Exception:  # noqa: BLE001
        out = None
    if not isinstance(out, dict):
        return {"ok": False, "code": "no_answer", "lost": True}
    return out


__all__ = [
    "ACT_S", "ACT_SUBCOMMAND", "LOOK_S", "NO_ANSWER", "OFF_ENV", "OFF_WORDS", "PICTURE_S", "READY_S", "WINDOWS_S", "WORKER_SUBCOMMAND",
    "act", "ask", "ask_blocking", "available", "close_worker",
]
