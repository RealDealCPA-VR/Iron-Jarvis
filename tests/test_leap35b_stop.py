"""Next leaps 35-b: you can stop Jarvis acting in a window at any time.

Through the real app (``create_app``: the registered ``desktop_look`` and
``desktop_press``, the real routes) with a pretend reading child and a
pretend acting child that keeps the action waiting (a program slow to
answer; nothing on this PC is touched):

* ``POST /desktop/stop`` cancels the waiting call AT ONCE: the child's await
  is cancelled (``client.act`` kills its process tree), the answer says it
  may already have happened (an unknown outcome, never retried), and every
  later action in that reply is refused without the child being asked;
* a Stop that names no turn (the desktop app's Stop button and hotkey) also
  stops a reply that acted a moment ago, between two steps;
* a chat's own Stop (``POST /chat/turns/{id}/stop``) stops its desktop
  actions the same way;
* the overlay's events carry the turn, the words and the end.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import client as desktop_client
from iron_jarvis.desktop import never as desktop_never
from iron_jarvis.desktop import tools as desktop_tools

from ._fakes import desktop_host as H
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    desktop_tools._LOCKS.clear()
    acting._reset_for_tests()
    monkeypatch.setattr(desktop_tools, "own_pids", lambda: {1})
    monkeypatch.setattr(desktop_never, "own_pids", lambda: {1})


@pytest.fixture()
def app(tmp_path: Any) -> Any:
    return create_app(str(tmp_path / "home"))


def _wire(app: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    platform = app.state.platform
    H.stop_control(platform.event_bus)  # the desktop app shows the Stop control (H-15)
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES]))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = platform.desktop_programs
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    return act, platform.registry.get("desktop_look"), platform.registry.get("desktop_press")


async def _post(app: Any, path: str, body: "dict[str, Any] | None" = None) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787") as c:
        return await c.post(path, json=body or {})


async def _press(look: Any, press: Any, tmp_path: Any, turn: str) -> Any:
    ctx = H.ctx(tmp_path, turn)
    seen = await look.execute({"program": "Notes"}, ctx)
    assert seen.ok is True, seen.error
    return await press.execute({"program": "Notes", "control": "Export"}, ctx)


async def test_the_stop_route_cancels_a_waiting_call(app: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    act, look, press = _wire(app, monkeypatch)
    assert look is not None and press is not None
    act.hold = asyncio.Event()  # the program never answers by itself
    turn = open_chat_turn(H.Answers(), "turn-35b-stop")
    try:
        task = asyncio.ensure_future(_press(look, press, tmp_path, turn))
        await asyncio.wait_for(act.started.wait(), 10)
        assert acting.running() == [turn]
        r = await _post(app, "/desktop/stop", {"turn": turn})
        assert r.status_code == 200, r.text
        assert r.json() == {"ok": True, "stopped": 1}
        res = await asyncio.wait_for(task, 10)
        assert act.cancelled is True  # the child's await was cancelled at once
        assert res.ok is False and res.data["outcome"] == "unknown"
        assert "You stopped it while Jarvis was pressing Export in Notes" in res.error
        assert "It may already have happened" in res.error
        assert acting.running() == []
        # Every later action in that reply is refused; the child is not asked.
        act.hold = None
        again = await _press(look, press, tmp_path, turn)
        assert again.ok is False and "You stopped Jarvis acting" in again.error
        assert len(act.requests) == 1
    finally:
        close_chat_turn(turn)


async def test_a_stop_naming_no_turn_stops_a_reply_between_two_steps(
    app: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, look, press = _wire(app, monkeypatch)
    turn = open_chat_turn(H.Answers(), "turn-35b-between")
    try:
        first = await _press(look, press, tmp_path, turn)
        assert first.ok is True, first.error
        r = await _post(app, "/desktop/stop")
        assert r.status_code == 200 and r.json()["stopped"] == 1
        second = await _press(look, press, tmp_path, turn)
        assert second.ok is False and "You stopped Jarvis acting" in second.error
        assert len(act.requests) == 1
    finally:
        close_chat_turn(turn)
    # A reply that never acted is not stopped by it.
    other = open_chat_turn(H.Answers(), "turn-35b-later")
    try:
        assert (await _press(look, press, tmp_path, other)).ok is True
    finally:
        close_chat_turn(other)


async def test_a_chats_own_stop_stops_its_desktop_actions(
    app: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    act, look, press = _wire(app, monkeypatch)
    act.hold = asyncio.Event()
    bus_events: list[tuple[str, dict[str, Any]]] = []
    real_publish = app.state.platform.event_bus.publish

    async def spy(type: str, payload: Any = None, **kw: Any) -> Any:
        if type == acting.EVENT_ACTING:
            bus_events.append((type, dict(payload or {})))
        return await real_publish(type, payload, **kw)

    monkeypatch.setattr(app.state.platform.event_bus, "publish", spy)
    turn = open_chat_turn(H.Answers(), "turn-35b-chat-stop")
    try:
        task = asyncio.ensure_future(_press(look, press, tmp_path, turn))
        await asyncio.wait_for(act.started.wait(), 10)
        await _post(app, f"/chat/turns/{turn}/stop")
        res = await asyncio.wait_for(task, 10)
        assert act.cancelled is True and res.ok is False and res.data["outcome"] == "unknown"
    finally:
        close_chat_turn(turn)
    states = [p["state"] for _t, p in bus_events]
    assert states == ["start", "end"]
    assert bus_events[0][1]["turn"] == turn and bus_events[0][1]["words"] == "Pressing Export"
    assert bus_events[1][1]["outcome"] == "stopped"


def test_the_stopped_turns_are_bounded() -> None:
    # A long day of Stops never grows the list without bound.
    for i in range(acting.STOPPED_MAX + 50):
        acting.stop(f"turn-{i}")
    assert acting.stopped(f"turn-{acting.STOPPED_MAX + 49}")
    assert not acting.stopped("turn-0")  # the oldest fell off; the bound holds
    assert len(acting._STOPPED) == acting.STOPPED_MAX


# ------------------------------------------- Stop or Emergency stop meanwhile --
# 35-b review: a Stop (or Emergency stop) that lands while a card is open, or
# while the child answers about a Save dialog's box, stops the action before
# it begins: nothing is sent, and the answer says so (never "it may already
# have happened", which would claim an uncertainty the record does not have).

RISKY = [
    {"depth": 0, "role": "window", "name": "Invoices - Notes", "enabled": True, "id": "42.1"},
    {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"},
    {"depth": 1, "role": "button", "name": "Delete invoice", "enabled": True, "id": "42.1.3"},
]
SAVE_DIALOG = H.window(202, H.NOTES["path"], title="Export report", product="Notes",
                       publisher="Example Software", cls="#32770")
def _save_nodes(held: str) -> list[dict[str, Any]]:
    """A Save dialog whose name box, as read, holds ``held`` (a path inside
    the chat's folder, so a Save goes on to the child)."""
    return [
        {"depth": 0, "role": "window", "name": "Export report", "enabled": True, "id": "7.1"},
        {"depth": 1, "role": "edit", "name": "File name:", "enabled": True, "id": "7.1.1", "aid": "1001",
         "value": held},
        {"depth": 1, "role": "button", "name": "Save", "enabled": True, "id": "7.1.2", "aid": "1"},
    ]


class _Hooked(H.FakeAct):
    """The acting child; ``hook`` runs as its answer comes back."""

    def __init__(self, hook: Any, *answers: dict[str, Any]) -> None:
        super().__init__(*answers)
        self.hook = hook

    async def __call__(self, request: dict[str, Any], timeout: float = 0.0) -> dict[str, Any]:
        out = await super().__call__(request, timeout)
        self.hook()
        return out


class _During(H.Answers):
    """Answers each card after running ``hook`` (Stop pressed while it is open)."""

    def __init__(self, hook: Any, *answers: Any) -> None:
        super().__init__(*answers)
        self.hook = hook

    async def __call__(self, req: Any, ctx: Any, *, name: str, args: dict) -> Any:
        self.hook(ctx)
        return await super().__call__(req, ctx, name=name, args=args)


def _light(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, *, access: str = "act", windows: Any = None,
           nodes: Any = None, act: Any = None, config: Any = None,
           bus: Any = None) -> tuple[Any, Any, dict[str, Any]]:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild(windows or [H.NOTES], nodes or RISKY))
    act = act if act is not None else H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    if access == "act":
        store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    return act, look, {t.name: t for t in acting.acting_tools(store, bus or H.Bus(), config=config)}


def _frames(bus: Any) -> list[dict[str, Any]]:
    """The ``desktop.acting`` frames published (the border, the pointer and
    the Stop button: start; their end)."""
    return [p for t, p in bus.events if t == acting.EVENT_ACTING]


async def _go(tmp_path: Any, look: Any, tool: Any, answers: Any, args: dict[str, Any]) -> Any:
    turn = open_chat_turn(answers)
    try:
        ctx = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, ctx)).ok is True
        return await tool.execute(args, ctx)
    finally:
        close_chat_turn(turn)


def _stopped_before_it_began(res: Any) -> None:
    assert res.ok is False and "You stopped Jarvis acting" in res.error, res.error
    assert res.data["outcome"] == "stopped"
    assert "may already have happened" not in res.error


@pytest.mark.parametrize(("access", "control"), [("read", "Export"), ("act", "Delete invoice")])
async def test_a_stop_while_a_card_is_open_sends_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, access: str, control: str
) -> None:
    # "read": the card asking about acting in Notes; "act": the risk card.
    bus = H.Bus()
    act, look, tools = _light(tmp_path, monkeypatch, access=access, bus=bus)
    answers = _During(lambda ctx: acting.stop(ctx.turn_id), "allow")
    res = await _go(tmp_path, look, tools["desktop_press"], answers, {"program": "Notes", "control": control})
    assert len(answers.asked) == 1
    _stopped_before_it_began(res)
    assert act.requests == []
    # 35-b review round 3: the user already stopped, so no border, pointer or
    # Stop button shows for a step that will not run (``acting._begin`` reads
    # the Stop and registers the action under one lock, before any frame).
    assert _frames(bus) == []
    assert acting.running() == []


async def test_emergency_stop_switched_on_while_the_risk_card_is_open_sends_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(autonomy_kill_switch=False)
    bus = H.Bus()
    act, look, tools = _light(tmp_path, monkeypatch, config=config, bus=bus)
    answers = _During(lambda ctx: setattr(config, "autonomy_kill_switch", True), "allow")
    res = await _go(tmp_path, look, tools["desktop_press"], answers, {"program": "Notes", "control": "Delete invoice"})
    assert len(answers.asked) == 1
    assert res.ok is False and "Emergency stop is on" in res.error and act.requests == []
    assert _frames(bus) == []


async def test_a_stop_while_the_child_answers_about_the_save_box_sends_nothing_more(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = "turn-35b-stop-check-path"
    inside = str(tmp_path / "report.pdf")
    act = _Hooked(lambda: acting.stop(turn), {"ok": False, "code": "check_path", "path": inside})
    bus = H.Bus()
    _act, look, tools = _light(tmp_path, monkeypatch, windows=[SAVE_DIALOG], nodes=_save_nodes(inside), act=act,
                               bus=bus)
    open_chat_turn(H.Answers(), turn)
    try:
        ctx = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, ctx)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "7.1.2"}, ctx)
    finally:
        close_chat_turn(turn)
    _stopped_before_it_began(res)
    assert len(act.requests) == 1  # the first ask only: the box was never pressed
    # 35-b review round 3: the frames of the first ask only (its start and its
    # end); the second ask, after the Stop, shows nothing.
    frames = _frames(bus)
    assert [p["state"] for p in frames] == ["start", "end"], frames
    assert frames[0]["id"] == frames[1]["id"]
    assert acting.running() == []


async def test_emergency_stop_while_the_child_answers_about_the_save_box_sends_nothing_more(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(autonomy_kill_switch=False)
    inside = str(tmp_path / "report.pdf")
    act = _Hooked(lambda: setattr(config, "autonomy_kill_switch", True),
                  {"ok": False, "code": "check_path", "path": inside})
    bus = H.Bus()
    _act, look, tools = _light(tmp_path, monkeypatch, windows=[SAVE_DIALOG], nodes=_save_nodes(inside), act=act,
                               config=config, bus=bus)
    res = await _go(tmp_path, look, tools["desktop_press"], H.Answers(), {"program": "Notes", "control": "7.1.2"})
    assert res.ok is False and "Emergency stop is on" in res.error, res.error
    assert len(act.requests) == 1
    assert [p["state"] for p in _frames(bus)] == ["start", "end"]  # the first ask's only


# ------------------------------------------------ a reply stopped beforehand --
# 35-b review round 2: a call in a reply that was ALREADY stopped is refused
# before anything: no never-list read, no card about acting, no risk card.


async def _press_in_a_stopped_reply(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, access: str, control: str, stop: Any
) -> None:
    # "read": a program not yet asked about acting (the card would ask);
    # "act": a press that reads as deleting (the risk card would ask).
    act, look, tools = _light(tmp_path, monkeypatch, access=access)
    answers = H.Answers("allow", "allow")
    turn = open_chat_turn(answers)
    try:
        ctx = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, ctx)).ok is True
        await stop(turn)
        res = await tools["desktop_press"].execute({"program": "Notes", "control": control}, ctx)
    finally:
        close_chat_turn(turn)
    _stopped_before_it_began(res)
    assert answers.asked == [] and act.requests == []


@pytest.mark.parametrize(("access", "control"), [("read", "Export"), ("act", "Delete invoice")])
async def test_a_call_in_a_reply_already_stopped_asks_nothing_and_sends_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, access: str, control: str
) -> None:
    async def stop(turn: str) -> None:
        acting.stop(turn)

    await _press_in_a_stopped_reply(tmp_path, monkeypatch, access, control, stop)


@pytest.mark.parametrize(("access", "control"), [("read", "Export"), ("act", "Delete invoice")])
async def test_a_call_in_a_reply_stopped_by_the_route_asks_nothing_and_sends_nothing(
    app: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch, access: str, control: str
) -> None:
    async def stop(turn: str) -> None:
        r = await _post(app, "/desktop/stop", {"turn": turn})
        assert r.status_code == 200 and r.json() == {"ok": True, "stopped": 1}, r.text

    await _press_in_a_stopped_reply(tmp_path, monkeypatch, access, control, stop)


# ------------------------------------------- Stop while the border is shown --
# 35-b review round 2: the start frame is published (the border and the Stop
# button appear) BEFORE the child starts. A Stop pressed in that moment sends
# nothing and says so; a reply cancelled then leaves nothing running.


class _StopBus(H.Bus):
    """An event bus whose start frame runs ``hook`` while it is published
    (the Stop button pressed as the border appears)."""

    def __init__(self, hook: Any) -> None:
        super().__init__()
        self.hook = hook

    async def publish(self, type: str, payload: "dict[str, Any] | None" = None, session_id: Any = None) -> None:
        await super().publish(type, payload, session_id)
        if (payload or {}).get("state") == "start":
            await asyncio.sleep(0)  # the frame goes out (the real bus then writes it down)
            self.hook(payload)


def _tools_on(tmp_path: Any, monkeypatch: pytest.MonkeyPatch, bus: Any) -> tuple[Any, Any, dict[str, Any]]:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], RISKY))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    return act, look, {t.name: t for t in acting.acting_tools(store, bus)}


@pytest.mark.parametrize("when", ["as_it_shows", "just_after"])
async def test_a_stop_while_the_border_is_shown_sends_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    turn = "turn-35b-stop-border"
    if when == "as_it_shows":
        hook = lambda _p: acting.stop(turn)  # noqa: E731 — pressed while the frame is published
    else:
        hook = lambda _p: asyncio.get_running_loop().call_soon(acting.stop, turn)  # noqa: E731 — the next moment
    bus = _StopBus(hook)
    act, look, tools = _tools_on(tmp_path, monkeypatch, bus)
    open_chat_turn(H.Answers(), turn)
    try:
        ctx = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, ctx)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, ctx)
    finally:
        close_chat_turn(turn)
    _stopped_before_it_began(res)
    assert act.requests == []  # the child was never started
    frames = [p for t, p in bus.events if t == acting.EVENT_ACTING]
    assert [p["state"] for p in frames] == ["start", "end"]  # the border still closes
    assert frames[1]["outcome"] == "stopped"
    assert acting.running() == []


async def test_a_reply_cancelled_while_the_border_is_shown_leaves_nothing_running(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = asyncio.Event()
    shown = asyncio.Event()

    class _Hold(H.Bus):
        async def publish(self, type: str, payload: "dict[str, Any] | None" = None, session_id: Any = None) -> None:
            await super().publish(type, payload, session_id)
            if (payload or {}).get("state") == "start":
                shown.set()
                await held.wait()  # the frame is slow to go out

    bus = _Hold()
    act, look, tools = _tools_on(tmp_path, monkeypatch, bus)
    turn = open_chat_turn(H.Answers(), "turn-35b-cancel-border")
    try:
        ctx = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, ctx)).ok is True
        task = asyncio.ensure_future(tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, ctx))
        await asyncio.wait_for(shown.wait(), 10)
        assert acting.running() == [turn]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 10)
    finally:
        close_chat_turn(turn)
    assert acting.running() == []  # nothing left registered as acting
    assert act.requests == []
    frames = [p for t, p in bus.events if t == acting.EVENT_ACTING]
    assert [p["state"] for p in frames] == ["start", "end"] and frames[1]["outcome"] == "stopped"
