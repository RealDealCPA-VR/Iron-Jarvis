"""A pretend program for the 35-c tests (next leaps 35-c): a saved desktop
task, run from its schedule with nobody there.

:class:`FakeDesk` stands in for BOTH children (``desktop/client.ask`` and
``desktop/client.act``): one note-taking program's window whose controls
change as they are acted on (typing puts the text in the box and marks the
window's title "*", as Notepad does; the Word wrap item ticks), a picture of
it, and every request recorded, so a test can say "nothing was pressed". It
reads and touches nothing on the PC it runs on.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from . import desktop_host as H

# The smallest real PNG (1 x 1), made here.
PNG = base64.b64encode(
    bytes.fromhex(
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
    )
).decode()

NOTEPAD = H.window(
    201, r"C:\Programs\Notepad\notepad.exe", title="Untitled - Notepad", product="Notepad",
    publisher="Example Software", cls="Notepad", pid=5151,
)
TASK = "Weekly note"
SCHEDULE = "weekly-note"
#: The text the saved task types every time (the person's, for the task).
ALWAYS = "Weekly note for the team"
#: What the person had Jarvis type in the chat itself: never kept.
TYPED_IN_CHAT = "draft words 35c"
#: H-33 (35-c's validator): checks only the task's result can pass. A check
#: on the words it types, or on the title the window has before it starts
#: ("Notepad"), passes whatever the task did, and is refused at the save.
#: The run's typing marks the title "*" (changes not saved), as Notepad does.
CHECKS = [
    {"kind": "title_contains", "value": "*"},
    {"kind": "element_present", "value": "Word wrap", "role": "menu item"},
]


def nodes() -> list[dict[str, Any]]:
    return [
        {"depth": 0, "role": "window", "name": "Untitled - Notepad", "enabled": True, "id": "7.1", "cls": "Notepad"},
        {"depth": 1, "role": "menu item", "name": "Word wrap", "enabled": True, "id": "7.1.5", "aid": "wrap"},
        {"depth": 1, "role": "document", "name": "Text editor", "enabled": True, "id": "7.1.9", "aid": "15",
         "value": ""},
        {"depth": 1, "role": "button", "name": "Delete", "enabled": True, "id": "7.1.11", "aid": "del"},
    ]


class FakeDesk:
    """Both children for a test, over one window's state."""

    def __init__(self, windows: "list[dict[str, Any]] | None" = None) -> None:
        self.windows = [dict(w) for w in (windows if windows is not None else [NOTEPAD])]
        self.nodes = nodes()
        #: A window's own controls, by its id (35-c review 6: two windows of
        #: one program, each with its own document); any other window shows
        #: :attr:`nodes`.
        self.by_window: dict[str, list[dict[str, Any]]] = {}
        self.asks: list[dict[str, Any]] = []
        self.acts: list[dict[str, Any]] = []
        #: Called with each act request before it is answered.
        self.on_act: Any = None
        #: Called with each look request (and how many looks so far) first.
        self.on_look: Any = None
        #: Called with each windows request (and how many so far) first.
        self.on_windows: Any = None

    def ops(self) -> list[str]:
        return [str(r.get("op")) for r in self.asks]

    def nodes_of(self, window: Any) -> list[dict[str, Any]]:
        return self.by_window.get(str(window or ""), self.nodes)

    async def ask(self, request: dict[str, Any], timeout: float = 0.0) -> dict[str, Any]:
        self.asks.append(json.loads(json.dumps(request)))
        op = request.get("op")
        if op == "windows":
            if self.on_windows is not None:
                self.on_windows(request, self.ops().count("windows"))
            return {"ok": True, "windows": [dict(w) for w in self.windows]}
        if op == "look":
            if self.on_look is not None:
                self.on_look(request, self.ops().count("look"))
            target = next((w for w in self.windows if w["id"] == request.get("window")), None)
            if target is None:
                return {"ok": False, "code": "gone", "error": "That window is not open any more."}
            # As deep as asked, as the reading child reads (its default 12).
            limit = int(request.get("depth") or 12)
            return {"ok": True, "window": {k: target[k] for k in ("id", "title", "product", "rect")},
                    "nodes": [dict(n) for n in self.nodes_of(target["id"]) if int(n.get("depth") or 0) <= limit],
                    "truncated": False, "hidden_values": 0}
        if op == "picture":
            return {"ok": True, "png": PNG}
        return {"ok": False, "code": "bad_request", "error": "not understood"}

    async def act(self, request: dict[str, Any], timeout: float = 0.0) -> dict[str, Any]:
        self.acts.append(json.loads(json.dumps(request)))
        if self.on_act is not None:
            maybe = self.on_act(request)
            if asyncio.iscoroutine(maybe):
                await maybe
        el = request.get("element") or {}
        for n in self.nodes_of(request.get("window")):
            if n["id"] == el.get("id"):
                if request.get("action") == "set_value":
                    n["value"] = str(request.get("value") or "")
                    if n["role"] == "document":
                        # As Notepad does: typing in the document marks the
                        # window's title "*" until it is saved.
                        for w in self.windows:
                            if w["id"] == request.get("window") and not str(w.get("title") or "").startswith("*"):
                                w["title"] = "*" + str(w.get("title") or "")
                elif request.get("action") == "press" and n["role"] == "menu item":
                    n["name"] = n["name"]  # ticked; its name stays
        return {"ok": True}

    def acted(self, action: str) -> list[dict[str, Any]]:
        return [r for r in self.acts if r.get("action") == action]


def install(monkeypatch: Any, desk: FakeDesk) -> FakeDesk:
    """Point both children, the Windows check and Iron Jarvis's own windows
    at the fake."""
    from iron_jarvis.desktop import acting
    from iron_jarvis.desktop import client as desktop_client
    from iron_jarvis.desktop import never as desktop_never
    from iron_jarvis.desktop import recording
    from iron_jarvis.desktop import replay
    from iron_jarvis.desktop import tools as desktop_tools

    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    recording._reset_for_tests()
    with replay._LIVE_LOCK:
        replay._LIVE.clear()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_client, "available", lambda: True)
    monkeypatch.setattr(desktop_client, "ask", desk.ask)
    monkeypatch.setattr(desktop_client, "act", desk.act)
    return desk


def allow_acting(platform: Any, window: "dict[str, Any] | None" = None) -> None:
    """The person's own answers in a chat: Jarvis may read and act in it."""
    w = window or NOTEPAD
    platform.desktop_programs.answer(w["path"], name=w["product"], publisher=w["publisher"], access="read",
                                     expect=None)
    platform.desktop_programs.switch(w["path"], "act", answers_act=True)


def chat_ctx(platform: Any, folder: Any, turn: str, thread: str = "thread-35c") -> Any:
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(
        workspace=folder, session_id="chat", agent_run_id="", config=platform.config,
        event_bus=platform.event_bus, engine=platform.engine, turn_id=turn, thread_id=thread,
    )


def note_steps(ctx: Any, *steps: tuple[str, str, dict[str, Any]], window: "dict[str, Any] | None" = None) -> None:
    """Note done actions straight into the recorder, as ``acting`` does after
    each one: ``(action, control name, extra)``, in ``window`` (Notepad's
    "Untitled" window unless named)."""
    from iron_jarvis.desktop import recording

    by_name = {n["name"]: n for n in nodes()}
    for action, name, extra in steps:
        recording.note(ctx, window or NOTEPAD, by_name[name], action, **extra)


def save_default(platform: Any, folder: Any, *, name: str = TASK, checks: Any = None,
                 extra_steps: tuple = (), window: "dict[str, Any] | None" = None) -> Any:
    """A saved task (type the note, tick Word wrap), straight through the
    recorder and ``save_task``, as the chat tool saves it; done in ``window``
    (Notepad's "Untitled" window unless named)."""
    from iron_jarvis.desktop import recording

    ctx = chat_ctx(platform, folder, "turn-35c-save")
    note_steps(ctx, ("set_value", "Text editor", {}), ("press", "Word wrap", {}), *extra_steps, window=window)
    return recording.save_task(
        platform.config.home, recording.chat_key(ctx), ctx, name=name,
        checks=CHECKS if checks is None else checks, always_type={"1": ALWAYS},
    )


def add_schedule(platform: Any, *, schedule: str = SCHEDULE, task: str = TASK) -> Any:
    return platform.scheduler.add_task(
        schedule, "0 7 * * 1", kind="task", payload={"task": f"Run “{task}”", "desktop": task},
    )


def allow(platform: Any, schedule: str = SCHEDULE) -> dict[str, Any]:
    """The row's Allow, as the row presses it: for the version of the task
    its state showed (``consent_state``'s ``steps_hash``)."""
    from iron_jarvis.desktop import replay

    shown = replay.consent_state(platform, schedule)["steps_hash"]
    return replay.allow_schedule(platform, schedule, [NOTEPAD["path"]], shown)


def fire(platform: Any, schedule: str = SCHEDULE) -> tuple[str, str, dict[str, Any]]:
    from iron_jarvis.desktop import replay

    task = platform.scheduler.get(schedule)
    return asyncio.run(replay.fire(platform, schedule, task.decoded_payload()))


def fire_schedule(platform: Any, schedule: str = SCHEDULE) -> Any:
    """One fire through the platform's schedule door, as a scheduled time
    would: the row, the notice and the bell."""
    task = platform.scheduler.get(schedule)
    asyncio.run(platform.scheduler.run_callback(task))
    return platform.scheduler.get(schedule)
