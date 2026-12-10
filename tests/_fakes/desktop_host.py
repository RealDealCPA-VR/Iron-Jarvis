"""A pretend desktop child for the 35-a tests (next leaps 35-a).

:class:`FakeChild` stands in for ``desktop/client.ask``: it answers
``windows`` from the windows it was given and ``look`` with the controls it
was given, and records every request, so a test can say "the child was never
asked to read". It reads nothing on the PC it runs on.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlmodel import create_engine

CHAT_TURN = "turn-leap35a"


def window(
    hwnd: int,
    path: str,
    *,
    title: str = "A window",
    product: str = "",
    publisher: str = "",
    cls: str = "AppWindowClass",
    pid: int = 4242,
    unresolved: bool = False,
) -> dict[str, Any]:
    return {
        "id": f"w{hwnd}", "hwnd": hwnd, "pid": pid, "path": path, "title": title, "cls": cls,
        "product": product, "publisher": publisher, "unresolved": unresolved,
        "rect": [10, 20, 810, 620], "minimized": False,
    }


NOTES = window(101, r"C:\Programs\Notes\notes.exe", title="Shopping list - Notes", product="Notes",
               publisher="Example Software")


class FakeChild:
    """``desktop/client.ask`` for a test: answers from what it was given."""

    def __init__(self, windows: list[dict[str, Any]], nodes: "list[dict[str, Any]] | None" = None) -> None:
        self.windows = windows
        self.nodes = nodes if nodes is not None else [
            {"depth": 0, "role": "window", "name": "Shopping list - Notes", "enabled": True, "id": "42.1"},
            {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"},
            {"depth": 1, "role": "edit", "name": "Note", "enabled": True, "id": "42.1.3", "value": "milk, eggs"},
        ]
        self.requests: list[dict[str, Any]] = []
        self.fail_look: "dict[str, Any] | None" = None
        #: Raised by ``look`` (a turn stopped while the child reads).
        self.raise_look: "BaseException | None" = None

    def ops(self) -> list[str]:
        return [str(r.get("op")) for r in self.requests]

    async def __call__(self, request: dict[str, Any], timeout: float) -> dict[str, Any]:
        self.requests.append(dict(request))
        op = request.get("op")
        if op == "windows":
            return {"ok": True, "windows": [dict(w) for w in self.windows]}
        if op == "look":
            if self.raise_look is not None:
                raise self.raise_look
            if self.fail_look is not None:
                return dict(self.fail_look)
            target = next((w for w in self.windows if w["id"] == request.get("window")), None)
            return {"ok": True, "window": {k: target[k] for k in ("id", "title", "product", "rect")} if target else {},
                    "nodes": [dict(n) for n in self.nodes], "truncated": False, "hidden_values": 0}
        return {"ok": False, "code": "bad_request", "error": "not understood"}


class FakeAct:
    """``desktop/client.act`` for a test (next leaps 35-b): records every
    request (a JSON copy) and answers from ``answers`` in turn (default
    ``{"ok": True}``). ``hold``: an event the call waits on (a program that
    is slow to answer); ``started`` is set when a call arrives;
    ``cancelled`` says Stop reached the waiting call. Acts on nothing."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        import asyncio

        self.answers = list(answers)
        self.requests: list[dict[str, Any]] = []
        self.hold: "asyncio.Event | None" = None
        self.started = asyncio.Event()
        self.cancelled = False

    async def __call__(self, request: dict[str, Any], timeout: float = 0.0) -> dict[str, Any]:
        import asyncio
        import json

        self.requests.append(json.loads(json.dumps(request)))
        self.started.set()
        if self.hold is not None:
            try:
                await self.hold.wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return dict(self.answers.pop(0)) if self.answers else {"ok": True}


def store(tmp: Path) -> Any:
    from iron_jarvis.desktop.programs import DesktopPrograms

    engine = create_engine(f"sqlite:///{(Path(tmp) / 'desk.db').as_posix()}")
    return DesktopPrograms(engine)


class Bus:
    """An event bus that records what was published. H-15: like the desktop
    app, it says the Stop button and key are up for each action's start
    frame (``acting.stop_shown``); ``stop_control=False`` is a chat with no
    desktop app (a plain browser tab), which never says it."""

    def __init__(self, *, stop_control: bool = True) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self.stop_control = stop_control

    async def publish(self, type: str, payload: "dict[str, Any] | None" = None, session_id: Any = None) -> None:
        self.events.append((type, dict(payload or {})))
        if self.stop_control:
            _say_stop_is_up(type, payload or {})


def _say_stop_is_up(type: str, payload: dict[str, Any]) -> None:
    from iron_jarvis.desktop import acting

    if type == acting.EVENT_ACTING and payload.get("state") == "start":
        acting.stop_shown(str(payload.get("id") or ""))


def stop_control(event_bus: Any) -> None:
    """The desktop app's Stop control on a REAL event bus (H-15): each
    action's start frame is answered as ``desktop/main.js`` answers it once
    the Stop button and key are up."""
    event_bus.add_handler(lambda ev: _say_stop_is_up(ev.type, dict(ev.payload or {})))


class Answers:
    """A risk-door resolver that answers each question in turn and records
    what it was asked (``req.reason``, ``req.once_reason``)."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: list[dict[str, Any]] = []

    async def __call__(self, req: Any, ctx: Any, *, name: str, args: dict) -> Any:
        from iron_jarvis.core import risk_door

        self.asked.append({"reason": getattr(req, "reason", ""), "once_reason": getattr(req, "once_reason", ""),
                           "name": name, "args": dict(args)})
        answer = self.answers.pop(0) if self.answers else "deny"
        if answer == "allow":
            return risk_door.Verdict(True)
        if answer == "deny":
            return risk_door.Verdict(False, risk_door.DECLINED_TAIL)
        return risk_door.Verdict(False, risk_door.STOPPED_TAIL)


def ctx(tmp: Path, turn_id: str = CHAT_TURN, **extra: Any) -> Any:
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(
        workspace=Path(tmp), session_id=extra.pop("session_id", "chat"), agent_run_id="", config=None,
        event_bus=None, engine=None, turn_id=turn_id, **extra,
    )
