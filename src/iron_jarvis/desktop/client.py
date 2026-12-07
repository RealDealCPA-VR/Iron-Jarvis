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
import json
import os
import sys
from typing import Any

WORKER_SUBCOMMAND = "desktop-worker"
#: 35-b: the acting child's hidden command in the packaged app.
ACT_SUBCOMMAND = "desktop-act-worker"
OFF_ENV = "IRONJARVIS_DESKTOP_READ"
#: Bounds on one question (seconds), on top of the child's own start.
WORKER_START_S = 15.0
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


def ask_blocking(request: dict[str, Any], timeout: float) -> dict[str, Any]:
    """One request to a fresh child. BLOCKING; never raises: a child that
    does not answer is an ordinary refusal, in words."""
    if sys.platform != "win32":
        return {"ok": False, "code": "not_windows", "error": NOT_WINDOWS}
    if os.environ.get(OFF_ENV) == "off":
        return {"ok": False, "code": "off", "error": OFF_WORDS}
    from ..core import procs  # noqa: PLC0415

    try:
        result = procs.run(
            _worker_argv(), timeout=timeout + WORKER_START_S, input=json.dumps(request).encode("utf-8")
        )
    except Exception as exc:  # noqa: BLE001 — a refused spawn
        return {"ok": False, "code": "no_child", "error": NO_CHILD.format(kind=type(exc).__name__)}
    if result.timed_out:
        return {"ok": False, "code": "no_answer", "error": NO_ANSWER, "timed_out": True}
    try:
        out = json.loads((result.stdout or b"").decode("utf-8", errors="replace") or "null")
    except Exception:  # noqa: BLE001
        out = None
    if not isinstance(out, dict):
        return {"ok": False, "code": "no_answer", "error": "Iron Jarvis's helper for reading windows stopped without an answer."}
    return out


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
    "act", "ask", "ask_blocking", "available",
]
