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
SAVE_NODES = [
    {"depth": 0, "role": "window", "name": "Export report", "enabled": True, "id": "7.1"},
    {"depth": 1, "role": "edit", "name": "File name:", "enabled": True, "id": "7.1.1", "aid": "1001",
     "value": "report.pdf"},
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
           nodes: Any = None, act: Any = None, config: Any = None) -> tuple[Any, Any, dict[str, Any]]:
    monkeypatch.setattr(desktop_client, "ask", H.FakeChild(windows or [H.NOTES], nodes or RISKY))
    act = act if act is not None else H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    if access == "act":
        store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    return act, look, {t.name: t for t in acting.acting_tools(store, H.Bus(), config=config)}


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
    act, look, tools = _light(tmp_path, monkeypatch, access=access)
    answers = _During(lambda ctx: acting.stop(ctx.turn_id), "allow")
    res = await _go(tmp_path, look, tools["desktop_press"], answers, {"program": "Notes", "control": control})
    assert len(answers.asked) == 1
    _stopped_before_it_began(res)
    assert act.requests == []


async def test_emergency_stop_switched_on_while_the_risk_card_is_open_sends_nothing(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(autonomy_kill_switch=False)
    act, look, tools = _light(tmp_path, monkeypatch, config=config)
    answers = _During(lambda ctx: setattr(config, "autonomy_kill_switch", True), "allow")
    res = await _go(tmp_path, look, tools["desktop_press"], answers, {"program": "Notes", "control": "Delete invoice"})
    assert len(answers.asked) == 1
    assert res.ok is False and "Emergency stop is on" in res.error and act.requests == []


async def test_a_stop_while_the_child_answers_about_the_save_box_sends_nothing_more(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = "turn-35b-stop-check-path"
    inside = str(tmp_path / "report.pdf")
    act = _Hooked(lambda: acting.stop(turn), {"ok": False, "code": "check_path", "path": inside})
    _act, look, tools = _light(tmp_path, monkeypatch, windows=[SAVE_DIALOG], nodes=SAVE_NODES, act=act)
    open_chat_turn(H.Answers(), turn)
    try:
        ctx = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, ctx)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "7.1.2"}, ctx)
    finally:
        close_chat_turn(turn)
    _stopped_before_it_began(res)
    assert len(act.requests) == 1  # the first ask only: the box was never pressed


async def test_emergency_stop_while_the_child_answers_about_the_save_box_sends_nothing_more(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SimpleNamespace(autonomy_kill_switch=False)
    inside = str(tmp_path / "report.pdf")
    act = _Hooked(lambda: setattr(config, "autonomy_kill_switch", True),
                  {"ok": False, "code": "check_path", "path": inside})
    _act, look, tools = _light(tmp_path, monkeypatch, windows=[SAVE_DIALOG], nodes=SAVE_NODES, act=act,
                               config=config)
    res = await _go(tmp_path, look, tools["desktop_press"], H.Answers(), {"program": "Notes", "control": "7.1.2"})
    assert res.ok is False and "Emergency stop is on" in res.error, res.error
    assert len(act.requests) == 1
