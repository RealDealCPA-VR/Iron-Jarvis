"""Your phone (next leaps 11-a): the paired phones from chat.

``phone_status`` answers "is my phone connected?"; ``phone_switch_off``
switches a phone off ("switch my phone off"). Adding a phone is the owner's
press on the card (the ``pair_phone`` page door), and letting a switched-off
phone in again is the owner's Undo press on the PC, never the model's and
never a phone's.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing

import httpx
import pytest

from iron_jarvis.core.trust import LOW_TRUST_DENY, REMOTE_RUN_DENY
from iron_jarvis.daemon import doors, page_doors
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import devices as D
from iron_jarvis.phone.context import FROM_PHONE
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.settings import records as R
from iron_jarvis.settings import records_phone as RP
from iron_jarvis.tools.base import ToolContext

INSTALL = "install-word-for-the-phone-tests"
PC = "100.100.1.1"
ORIGIN = f"http://{PC}:8789"


@pytest.fixture
def scene(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    platform.phone_door = door
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="", config=platform.config,
                      event_bus=platform.event_bus, engine=platform.engine)
    return app, platform, door, ctx


async def _pair(door: PhoneDoor, name: str) -> tuple[httpx.AsyncClient, str]:
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=door, client=("100.64.0.5", 51000)),
                          base_url=f"http://{PC}:8789", follow_redirects=False)
    code, _ = door.codes.make()
    r = await c.post("/pair", data={"code": code, "name": name}, headers={"Origin": ORIGIN})
    assert r.status_code == 303
    return c, r.cookies.get(D.COOKIE).split(".", 1)[0]


async def test_the_reader_lists_the_phones_and_says_adding_is_a_press(scene):
    _app, platform, door, ctx = scene
    tool = platform.registry.get(RP.READER)
    empty = await tool.execute({}, ctx)
    assert empty.ok and RP.NO_PHONES in empty.output and "is off" in empty.output
    c, _pid = await _pair(door, "Pocket")
    await c.aclose()
    got = await tool.execute({}, ctx)
    assert got.ok and "Pocket: may open Iron Jarvis" in got.output
    assert RP.ADD_IS_A_PRESS in got.output
    assert "key" not in json.dumps(got.data["phones"]).lower()
    assert doors.door_for(RP.READER, got)["href"] == "/settings?section=connections-phone"


async def test_chat_switches_a_phone_off_and_only_a_pressed_undo_lets_it_in(scene):
    _app, platform, door, ctx = scene
    c, pid = await _pair(door, "Pocket")
    async with aclosing(c):
        assert (await c.get("/api/health")).status_code == 200
        tool = platform.registry.get(RP.WRITER)
        undo = await tool.capture_undo({"phone": "pocket"}, ctx)
        got = await tool.execute({"phone": "pocket"}, ctx)
        assert got.ok, got.error
        assert "Pocket is switched off" in got.output
        assert got.data["record_change"]["new"] == "off"
        assert (await c.get("/api/health")).status_code == 401
        desc = json.loads(undo["pre_inline"])
        assert desc["record"] == RP.KIND and desc["prior"] == {"on": [pid]}
        assert "pressed" not in desc
        # the model's Undo is refused; a phone's pressed Undo is refused
        with pytest.raises(R.RecordError) as model_undo:
            await asyncio.to_thread(R.restore, platform, desc)
        assert str(model_undo.value) == RP.PRESS_TO_UNDO
        token = FROM_PHONE.set(pid)
        try:
            with pytest.raises(R.RecordError) as phone_undo:
                R.restore(platform, {**desc, "pressed": True})
        finally:
            FROM_PHONE.reset(token)
        assert str(phone_undo.value) == RP.FROM_PHONE_UNDO
        assert (await c.get("/api/health")).status_code == 401
        # the owner's press on the PC lets it in again
        said = await asyncio.to_thread(R.restore, platform, {**desc, "pressed": True})
        assert said.startswith("undo:") and "Pocket" in said
        assert (await c.get("/api/health")).status_code == 200


async def test_switching_off_all_and_naming_none(scene):
    _app, platform, door, ctx = scene
    tool = platform.registry.get(RP.WRITER)
    none = await tool.execute({"phone": "all"}, ctx)
    assert not none.ok and none.error == RP.NO_PHONES
    a, _ = await _pair(door, "Pocket")
    b, _ = await _pair(door, "Tablet")
    await a.aclose()
    await b.aclose()
    which = await tool.execute({"phone": "the blue one"}, ctx)
    assert not which.ok and "Say which phone" in which.error
    every = await tool.execute({"phone": "all"}, ctx)
    assert every.ok and "are switched off" in every.output
    assert all(p["switched_off_at"] for p in D.store_for(platform).list())
    again = await tool.execute({"phone": "all"}, ctx)
    assert not again.ok and "already switched off" in again.error


def test_chat_words_bring_the_reader_and_the_switch_and_adding_is_a_press():
    assert RP.tools_for("switch my phone off") == [RP.READER, RP.WRITER]
    assert RP.tools_for("I lost my phone, block it") == [RP.READER, RP.WRITER]
    assert RP.tools_for("is my phone connected?") == [RP.READER]
    assert RP.tools_for("is my phone switched off?") == [RP.READER]
    assert RP.tools_for("call me on my phone later") == []
    assert RP.add_asked("pair my phone with Iron Jarvis")
    assert RP.add_asked("I want to use Jarvis from my phone")
    assert not RP.add_asked("switch my phone off")
    [door] = page_doors.with_page_door([], "pair my phone with Iron Jarvis")
    assert door["href"] == "/settings?section=connections-phone"


def test_an_agent_run_and_flagged_content_get_no_phone_switch():
    assert RP.WRITER in LOW_TRUST_DENY
    assert RP.READER in REMOTE_RUN_DENY and RP.READER not in LOW_TRUST_DENY
