"""H-30 (the fix release for 12-c's validator): coding work sent to another
of your computers from the phone.

* Emergency stop on THIS computer holds it back: read right before the card
  and again right before Start is sent, refused in 12-a's words, and an
  Emergency stop that cannot be read refuses too (it never reads as off).
  Emergency stop on the OTHER computer refuses there, by that computer's
  name, at the card, at Start, and when the night shift would start it.

Two Iron Jarvis daemons in one process (the laptop and the desk, each its
own home, joined by a stand-in network on made-up addresses, never a real
port), as ``tests/test_leap12c_peer_code.py``.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import peer_code as PCD
from iron_jarvis.peers import link as L
from iron_jarvis.peers.code_door import not_listed_words  # noqa: F401 — the door is installed
from tests._fakes.phone_files import ME
from tests.test_leap12c_peer_code import (  # noqa: F401 — ``lan`` is a fixture
    _desk_tasks,
    _rig,
    _rows,
    _say,
    _started,
    lan,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(600)]


@pytest.fixture(autouse=True)
def _fresh_lists(monkeypatch):
    """Each test starts with no list kept for any sender (12-b's numbers)."""
    from iron_jarvis.harness import phone_code as PC

    monkeypatch.setattr(PC, "_LISTS", {})


def _asked_desk(net, *, check: "bool | None" = None) -> list:
    """The requests the laptop sent the desk's code door (``check``: only
    the card's check, only the Start, or both)."""
    out = []
    for c in net.calls:
        if "/peer/v1/code" not in c["url"]:
            continue
        if check is None:
            out.append(c)
            continue
        if c["method"] != "POST" or not c["url"].endswith("/peer/v1/code"):
            continue
        is_check = b'"check": true' in c["body"] or b'"check":true' in c["body"]
        if is_check is check:
            out.append(c)
    return out


def _open_cards(a) -> list:
    from sqlmodel import select

    from iron_jarvis.comm.models import PendingPromptRecord
    from iron_jarvis.core.db import session_scope

    with session_scope(a.state.platform.engine) as db:
        return [r.id for r in db.exec(select(PendingPromptRecord)).all()
                if r.kind == "code_start" and r.status == "open"]


# --------------------------------------------------------------------------- #
# Emergency stop on THIS computer (the laptop the phone talks to)
# --------------------------------------------------------------------------- #


async def test_emergency_stop_here_refuses_the_card_and_asks_the_other_computer_nothing(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    a.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _asked_desk(net) == [], "the desk was asked while Emergency stop was on here"
    assert _open_cards(a) == [] and _desk_tasks(b) == [] and _rows(a) == []


async def test_emergency_stop_turned_on_here_after_the_card_refuses_start_and_sends_nothing(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    a.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _asked_desk(net, check=False) == [], "Start was sent while Emergency stop was on here"
    assert _desk_tasks(b) == [] and _rows(a) == [], "something was kept"


async def test_emergency_stop_turned_on_while_the_desk_answers_the_card_shows_no_card(
        tmp_path, monkeypatch, lan):
    """Read again RIGHT BEFORE the card: the desk's answer takes time, and
    the switch turned on meanwhile keeps the card from being shown."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    real_code = L.code

    async def code_then_stop(address, token, body):
        out = await real_code(address, token, body)
        a.state.platform.config.autonomy_kill_switch = True
        return out

    monkeypatch.setattr(L, "code", code_then_stop)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _open_cards(a) == [], "a card was kept while Emergency stop was on"


async def test_emergency_stop_turned_on_while_start_gets_ready_sends_nothing(tmp_path, monkeypatch, lan):
    """Read again RIGHT BEFORE Start is sent: the room the ending comes home
    through is opened first, and the switch turned on meanwhile holds it."""
    from iron_jarvis.agents import remote as RA

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    real_open = RA.open_handoff_room

    async def open_then_stop(*args, **kwargs):
        out = await real_open(*args, **kwargs)
        a.state.platform.config.autonomy_kill_switch = True
        return out

    monkeypatch.setattr(RA, "open_handoff_room", open_then_stop)
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _asked_desk(net, check=False) == [] and _desk_tasks(b) == []


class _Unreadable:
    """A configuration whose Emergency stop cannot be read."""

    def __init__(self, real) -> None:
        self._real = real

    @property
    def autonomy_kill_switch(self):
        raise OSError("the settings file could not be read")

    def __getattr__(self, name):
        return getattr(self._real, name)


@pytest.mark.parametrize("unreadable", ["raises", "no_config"])
async def test_an_emergency_stop_that_cannot_be_read_refuses_and_never_reads_as_off(
        tmp_path, monkeypatch, lan, unreadable):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.harness import phone_code as PC

    platform = a.state.platform
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(platform.engine))
    if unreadable == "raises":
        monkeypatch.setattr(platform, "config", _Unreadable(platform.config))
    else:
        monkeypatch.setattr(platform, "config", None)
    card = await PCD.propose(platform, who, "desk", "shop", "fix it")
    assert card.ok is False and card.words == PCD.EMERGENCY_UNREADABLE, card
    assert _asked_desk(net) == []


async def test_an_emergency_stop_that_cannot_be_read_at_start_sends_nothing(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    monkeypatch.setattr(a.state.platform, "config", _Unreadable(a.state.platform.config))
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {PCD.EMERGENCY_UNREADABLE}", fake.texts[-1]
    assert _asked_desk(net, check=False) == [] and _desk_tasks(b) == []


async def test_emergency_stop_turned_on_before_a_folder_is_picked_asks_the_other_computer_nothing(
        tmp_path, monkeypatch, lan):
    """Review 1 of H-30: a folder picked from "which folder?" while
    Emergency stop is on here is refused before the desk is asked anything
    (its folders, its card's check)."""
    from tests.test_build_git_v1375 import make_repo

    old = make_repo(tmp_path / "old" / "shop")
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan,
                                             folders=[str(tmp_path / "shop"), str(old)])
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert "More than one folder on desk is called shop. Which one?" in fake.texts[-1], fake.texts[-1]
    # Review 2 of H-30: only the code door's requests are counted (its
    # folders, the card's check, Start): the laptop's own background sync
    # (the desk's hardware, asked again when its switches change) may land
    # in this window on a loaded machine and is not this door's.
    asked = len(_asked_desk(net))
    a.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 2, "2")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: {EMERGENCY_STOP_REFUSAL}", fake.texts[-1]
    assert _asked_desk(net)[asked:] == [], "the desk was asked while Emergency stop was on here"
    assert _open_cards(a) == [] and _desk_tasks(b) == []


# --------------------------------------------------------------------------- #
# Emergency stop on the OTHER computer (the desk): refused there, by its name
# --------------------------------------------------------------------------- #


async def test_emergency_stop_on_the_desk_refuses_start_there_by_its_name(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: fix it")
    assert res["status"] == "code_card", fake.texts
    b.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: desk said: {EMERGENCY_STOP_REFUSAL}", \
        fake.texts[-1]
    assert _desk_tasks(b) == [], "the desk kept a task while its Emergency stop was on"
    [row] = _rows(a)
    assert row.state == PCD.REFUSED


async def test_emergency_stop_on_the_desk_after_start_keeps_its_night_shift_from_starting_it(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    b.state.platform.config.autonomy_kill_switch = True
    await night_routes.night_pass(b.state.d)
    assert N.get_task(b.state.platform.engine, task["id"])["state"] == N.QUEUED, "it started under Emergency stop"


# --------------------------------------------------------------------------- #
# A2: the phone lists the work it sent to another computer, and stops it
# --------------------------------------------------------------------------- #


def _later(monkeypatch, minutes: int) -> None:
    """The clock the list reads a row's age by, ``minutes`` after now."""
    from datetime import timedelta

    from iron_jarvis.core.ids import utcnow

    then = utcnow() + timedelta(minutes=minutes, seconds=5)
    monkeypatch.setattr(PCD, "CLOCK", lambda: then)


def _phone_list(fake) -> str:
    return fake.texts[-1]


async def test_code_lists_the_work_sent_to_the_desk_by_its_name_folder_state_and_age(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    _later(monkeypatch, 12)
    res = await _say(poll, fake, 3, "/code")
    assert res["status"] == "code_list", (res, fake.texts)
    assert _phone_list(fake).splitlines()[:2] == [
        "Iron Jarvis: Coding work you started from your phone today:",
        "1. Started on desk, in shop: PEER-TASK add hello.py. Last heard from desk 12 minutes ago, "
        "when it started it.",
    ], _phone_list(fake)
    assert PCD.REMOTE_HOW in _phone_list(fake)


async def test_the_phone_chats_code_list_says_the_work_on_the_desk_never_that_none_was_started(
        tmp_path, monkeypatch, lan):
    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.harness import phone_code as PC
    from iron_jarvis.providers.failure_words import phone_surface
    from iron_jarvis.settings import records_build as RB
    from iron_jarvis.tools.base import ToolContext

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    platform = a.state.platform
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(platform.engine))
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="chat", config=platform.config,
                      event_bus=platform.event_bus, engine=platform.engine)
    token = PC.set_asking(who)
    try:
        with phone_surface():
            res = await RB.CodeListTool(platform).execute({}, ctx)
    finally:
        PC.reset_asking(token)
    assert res.ok, res.error
    assert "has not started" not in res.output, res.output
    assert "1. Started on desk, in shop: PEER-TASK add hello.py." in res.output, res.output
    # Its numbers are kept: the user's own "stop 1" means that row.
    r = await _say(poll, fake, 3, "stop 1")
    assert r["status"] == "code_stopped", (r, fake.texts)


async def test_stop_1_stops_the_waiting_work_on_the_desk_through_its_own_door(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    assert (await _say(poll, fake, 3, "/code"))["status"] == "code_list"
    res = await _say(poll, fake, 4, "stop 1")
    assert res["status"] == "code_stopped", (res, fake.texts)
    assert fake.texts[-1] == "Iron Jarvis: → Stopped: desk says the coding work in shop will not start.", \
        fake.texts[-1]
    assert N.get_task(b.state.platform.engine, task["id"])["state"] == N.STOPPED
    # The same through /code stop 1: it has ended now, and the words say so.
    assert (await _say(poll, fake, 5, "/code"))["status"] == "code_list"
    res = await _say(poll, fake, 6, "/code stop 1")
    assert res["status"] == "code_stop_refused", (res, fake.texts)
    assert fake.texts[-1] == ("Iron Jarvis: The coding work in shop on desk had already ended there (stopped), "
                              "so nothing was stopped."), fake.texts[-1]


async def test_stop_1_is_never_held_by_emergency_stop_here(tmp_path, monkeypatch, lan):
    """Review 1 of H-30, as H-33 left it: `stop 1` from the phone is never
    held by Emergency stop here. Since H-33 turning Emergency stop on here
    asks the desk to stop the work it took (``tests/test_h33_emergency_stop_reaches.py``);
    here the desk cannot be reached when it is turned on (the Autonomy
    page's press), so the work still waits there, as the line says. Once
    the desk is back, the phone still lists the work and `stop 1` stops it."""
    from iron_jarvis.agents import task_door as td
    from tests.test_next_leaps_41a_peer_switches import A_HOST, B_HOST, _client

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    net.down.add(B_HOST)
    async with _client(A_HOST) as ca:
        r = await ca.post("/autonomy/kill", json={"enabled": True})
    assert r.status_code == 200, r.text
    await td.drain_replies()
    assert a.state.platform.config.autonomy_kill_switch is True
    assert [line["state"] for line in PCD.stop_answers(a.state.platform.engine)] == ["unreached"]
    assert N.get_task(b.state.platform.engine, task["id"])["state"] == N.QUEUED
    net.down.discard(B_HOST)
    res = await _say(poll, fake, 3, "/code")
    assert res["status"] == "code_list", (res, fake.texts)
    assert "1. Started on desk, in shop: PEER-TASK add hello.py." in fake.texts[-1], fake.texts[-1]
    res = await _say(poll, fake, 4, "stop 1")
    assert res["status"] == "code_stopped", (res, fake.texts)
    assert N.get_task(b.state.platform.engine, task["id"])["state"] == N.STOPPED


async def test_stop_1_stops_the_running_work_on_the_desk_and_says_it_is_stopping(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    N.mark_running(b.state.platform.engine, task["id"])
    assert (await _say(poll, fake, 3, "/code"))["status"] == "code_list"
    res = await _say(poll, fake, 4, "stop 1")
    assert res["status"] == "code_stopped", (res, fake.texts)
    assert fake.texts[-1] == ("Iron Jarvis: → desk is stopping the coding work in shop. Its branch there keeps "
                              "what it did so far; nothing is merged."), fake.texts[-1]
    notes = N.get_task(b.state.platform.engine, task["id"])["notes"]
    assert any(n["text"] == N.CANCELLED_RUNNING for n in notes), notes


async def test_stop_1_says_truly_when_the_desk_cannot_be_reached_or_does_not_answer(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    assert (await _say(poll, fake, 3, "/code"))["status"] == "code_list"
    net.down.add("10.0.0.2:8787")
    res = await _say(poll, fake, 4, "stop 1")
    assert res["status"] == "code_stop_refused", (res, fake.texts)
    assert fake.texts[-1].startswith("Iron Jarvis: desk could not be reached, so nothing was stopped: "), \
        fake.texts[-1]
    assert N.get_task(b.state.platform.engine, task["id"])["state"] == N.QUEUED
    net.down.clear()

    async def no_answer(address, token, body):
        raise L.LinkFailed("The computer did not answer in time.", timed_out=True)

    monkeypatch.setattr(L, "code", no_answer)
    assert (await _say(poll, fake, 5, "/code"))["status"] == "code_list"
    res = await _say(poll, fake, 6, "stop 1")
    assert res["status"] == "code_stop_refused", (res, fake.texts)
    assert fake.texts[-1] == ("Iron Jarvis: desk did not answer, so I cannot tell whether it stopped: "
                              "The computer did not answer in time."), fake.texts[-1]


async def test_stop_of_work_that_ended_asks_nobody_and_says_so(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [row] = _rows(a)
    assert await PCD.ending_came_home(a.state.d, row.room_id, "desk", "Done in shop.", {"outcome": "done"})
    _later(monkeypatch, 3)
    # Ended work is listed when it was sent today, by the night shift's clock.
    from datetime import datetime

    monkeypatch.setattr(N, "CLOCK", lambda: datetime.now().astimezone())
    assert (await _say(poll, fake, 3, "/code"))["status"] == "code_list"
    assert "1. Done on desk, in shop: PEER-TASK add hello.py. Last heard from desk 3 minutes ago, when it ended." \
        in fake.texts[-1], fake.texts[-1]
    before = len(_asked_desk(net))  # the code door's requests only (review 2 of H-30)
    res = await _say(poll, fake, 4, "stop 1")
    assert res["status"] == "code_stop_refused", (res, fake.texts)
    assert fake.texts[-1] == ("Iron Jarvis: The coding work in shop on desk has already ended (done), so there "
                              "is nothing to stop."), fake.texts[-1]
    assert _asked_desk(net)[before:] == [], "the desk was asked about work that had ended"
    # The next day it is no longer listed.
    from datetime import timedelta

    monkeypatch.setattr(N, "CLOCK", lambda: datetime.now().astimezone() + timedelta(days=1))
    res = await _say(poll, fake, 5, "/code")
    assert res["status"] == "code_usage", (res, fake.texts)


async def test_a_start_the_desk_did_not_confirm_is_listed_so_and_stop_finds_it_by_its_room(
        tmp_path, monkeypatch, lan):
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.peers.models import PeerCodeRecord

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    [row] = _rows(a)
    with session_scope(a.state.platform.engine) as db:  # the desk's answer to Start was lost
        rec = db.get(PeerCodeRecord, row.id)
        rec.state, rec.their_id = PCD.SENDING, ""
        db.add(rec)
        db.commit()
    assert (await _say(poll, fake, 3, "/code"))["status"] == "code_list"
    assert "1. Not confirmed on desk, in shop: PEER-TASK add hello.py. Sent just now; desk did not answer, so " \
           "whether it started is not known." in fake.texts[-1], fake.texts[-1]
    res = await _say(poll, fake, 4, "stop 1")
    assert res["status"] == "code_stopped", (res, fake.texts)
    assert N.get_task(b.state.platform.engine, task["id"])["state"] == N.STOPPED


async def test_carrying_on_work_on_the_desk_from_the_phone_says_it_is_not_built_and_never_loops(
        tmp_path, monkeypatch, lan):
    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.harness import phone_code as PC

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    want = PCD.carry_words("desk", "shop")
    # Without a list first, /code 1: … says to send /code; /code then lists it.
    res = await _say(poll, fake, 3, "/code 1: add a test for it")
    assert fake.texts[-1] == f"Iron Jarvis: {PC.LIST_FIRST}", fake.texts[-1]
    assert (await _say(poll, fake, 4, "/code"))["status"] == "code_list"
    res = await _say(poll, fake, 5, "/code 1: add a test for it")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert fake.texts[-1] == f"Iron Jarvis: {want}", fake.texts[-1]
    assert "/code shop on desk: " in want and "not built" in want
    # The phone chat's carry-on, by number and with none, says the same.
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(a.state.platform.engine))
    for number in (1, None):
        card = await PC.carry_on(a.state.platform, who, "add a test for it", number)
        assert card.ok is False and card.words == want, (number, card)
    assert len(_desk_tasks(b)) == 1, "something more was started on the desk"


async def test_the_phone_turn_arms_code_list_for_work_on_the_desk_in_both_chat_lanes(tmp_path, monkeypatch, lan):
    from types import SimpleNamespace

    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.daemon import chat_turn as CT
    from iron_jarvis.harness import phone_code as PC
    from iron_jarvis.providers.failure_words import phone_surface

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    d = SimpleNamespace(platform=a.state.platform)
    ask = "how is my coding work going?"
    token = PC.set_asking(PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(a.state.platform.engine)))
    try:
        with phone_surface():
            post = await asyncio.to_thread(CT.post_record_tools, d, ask, [])
            stream = await asyncio.to_thread(CT.settings_ask_tools, d, ask, [], [])
    finally:
        PC.reset_asking(token)
    assert "code_list" in post, post
    assert "code_list" in stream, stream


async def test_the_desks_door_stops_only_work_that_computer_started_there(tmp_path, monkeypatch, lan):
    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.harness import phone_code as PC

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [row] = _rows(a)
    # The desk's own work in the same folder, queued by the desk's user.
    own = N.add_task(b.state.platform.engine, folder=str(repo), words="the desk's own work")
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(a.state.platform.engine))
    mine = PCD.row_of(a.state.platform.engine, who, row.id)
    for their, room in ((own["id"], ""), (own["id"], "no-such-room")):
        words, how = await PCD.stop_row(a.state.platform, who, {**mine, "their_id": their, "room_id": room})
        assert how == "refused" and words == ("desk has no such coding work from this computer, so nothing was "
                                              "stopped there."), words
    assert N.get_task(b.state.platform.engine, own["id"])["state"] == N.QUEUED
    # Another sender on the same phone channel neither sees nor stops it.
    other = PC.Asking(channel="tg", sender_id="999", store=PendingPromptStore(a.state.platform.engine))
    assert PCD.rows_of(a.state.platform.engine, other) == []
    assert PCD.row_of(a.state.platform.engine, other, row.id) is None


# --------------------------------------------------------------------------- #
# A3: the desk's words reach the phone masked, cut whole, and as the desk's
# --------------------------------------------------------------------------- #

#: A masked value (``detections.redact.mask`` hides what follows it).
_HIDDEN = "PROBE-H30-VALUE"
_SPACED = "C:\\Users\\Some One\\Private Stuff\\shop"


def _desk_answers_start(monkeypatch, answer: dict) -> None:
    """The desk answers Start with ``answer`` (its card is its own)."""
    real = L.code

    async def code(address, token, body):
        if body.get("check") or "stop" in body:
            return await real(address, token, body)
        return 202, answer

    monkeypatch.setattr(L, "code", code)


def _chat(poll) -> list[dict]:
    from iron_jarvis.comm.threads import agent_line_label  # noqa: F401 — the label the lines carry

    tid = poll.thread_store.resolve("tg", str(ME), "Val").id
    return poll.thread_store.history_body(tid)


def _theirs(line: str) -> str:
    from iron_jarvis.comm.threads import agent_line_label

    return f"{agent_line_label('desk')}\n{line}"


async def test_the_desks_wait_words_reach_the_phone_masked_and_their_paths_cut_whole(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    secret = f"{'pass' + 'word'}={_HIDDEN}"
    _desk_answers_start(monkeypatch, {"ok": True, "id": "t1", "started": "queued",
                                      "wait": f"It waits behind other work in {_SPACED} now ({secret})."})
    assert (await _say(poll, fake, 1, "/code shop on desk: PEER-TASK add hello.py"))["status"] == "code_card"
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_queued", (res, fake.texts)
    said = fake.texts[-1]
    assert _HIDDEN not in said and "***" in said, said
    assert "Users" not in said and "Some One" not in said and "Some" not in said, said
    assert "Private Stuff/shop now" in said, said
    # Kept in the phone chat as the desk's words, not Iron Jarvis's own.
    assert _chat(poll)[-1]["content"] == _theirs(said[len("Iron Jarvis: "):]), _chat(poll)[-1]


async def test_the_desks_wait_words_cut_a_folder_name_with_a_comma_or_an_apostrophe_whole(tmp_path, monkeypatch, lan):
    """Review 2 of H-30: through Start, the desk's wait words naming
    "Smith, John" and "Bob's Files" reach the phone as the last two parts;
    review 3: "Jones' Files" too (an apostrophe ending a word); review 4:
    "Class of '98" and "Rock `n` Roll" (a quote mark opening a word, a
    backtick)."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    wait = ("It waits behind C:\\Users\\VR\\Clients\\Smith, John\\2026\\summary.pdf and "
            "C:\\Users\\VR\\Bob's Files\\2026\\notes.txt and "
            "C:\\Users\\VR\\Clients\\Jones' Files\\Ann Jones\\2026\\plan.txt and "
            "C:\\Users\\VR\\Clients\\Class of '98\\Reunion\\2026\\list.txt and "
            "C:\\Users\\VR\\Clients\\Rock `n` Roll\\2026\\set.txt first.")
    _desk_answers_start(monkeypatch, {"ok": True, "id": "t1", "started": "queued", "wait": wait})
    assert (await _say(poll, fake, 1, "/code shop on desk: PEER-TASK add hello.py"))["status"] == "code_card"
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_queued", (res, fake.texts)
    said = fake.texts[-1]
    for leak in ("Smith", "John", "Bob", "Jones", "Ann", "Clients", "Users", "VR", "Class", "Reunion", "Rock",
                 "Roll"):
        assert leak not in said, (leak, said)
    assert ("behind 2026/summary.pdf and 2026/notes.txt and 2026/plan.txt and 2026/list.txt and 2026/set.txt "
            "first.") in said, said


async def test_the_desks_window_words_reach_the_phone_masked_and_their_paths_cut_whole(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    secret = f"{'pass' + 'word'}={_HIDDEN}"
    _desk_answers_start(monkeypatch, {"ok": True, "id": "t1", "started": "queued",
                                      "window": f"at 11:00 PM, after {_SPACED} is free {secret}"})
    res = await _say(poll, fake, 1, "/code shop on desk tonight: PEER-TASK add hello.py")
    assert res["status"] == "code_card", (res, fake.texts)
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_queued", (res, fake.texts)
    said = fake.texts[-1]
    assert _HIDDEN not in said and "***" in said, said
    assert "Users" not in said and "Some One" not in said, said
    assert "Private Stuff/shop is free" in said, said
    assert _chat(poll)[-1]["content"] == _theirs(said[len("Iron Jarvis: "):]), _chat(poll)[-1]


async def test_the_desks_card_and_refusal_are_kept_as_the_desks_lines(tmp_path, monkeypatch, lan):
    from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    assert (await _say(poll, fake, 1, "/code shop on desk: PEER-TASK add hello.py"))["status"] == "code_card"
    card = _chat(poll)[-1]["content"]
    assert card.startswith(_theirs("On desk: Start coding work in shop")), card
    b.state.platform.config.autonomy_kill_switch = True
    res = await _say(poll, fake, 2, "1")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert _chat(poll)[-1]["content"] == _theirs(f"Nothing was started: desk said: {EMERGENCY_STOP_REFUSAL}")
    # A refusal at the card too ("desk said: …"), and this computer's own
    # words stay its own.
    res = await _say(poll, fake, 3, "/code shop on desk: PEER-TASK again")
    assert res["status"] == "code_refused", (res, fake.texts)
    assert _chat(poll)[-1]["content"] == _theirs(f"desk said: {EMERGENCY_STOP_REFUSAL}"), _chat(poll)[-1]
    res = await _say(poll, fake, 4, "/code shop on nowhere: PEER-TASK again")
    assert not _chat(poll)[-1]["content"].startswith("[Reply from"), _chat(poll)[-1]


async def test_the_desks_card_from_the_chat_is_kept_as_the_desks_line(tmp_path, monkeypatch, lan):
    """The phone chat's model asked for the card (``code_start``): the card
    the door sends after the reply is kept as the desk's line too."""
    from iron_jarvis.harness import phone_code as PC
    from tests._fakes.phone_back import telegram_back
    from tests._fakes.phone_files import poller

    a, b, net, repo, fake, _poll = await _rig(tmp_path, monkeypatch, lan)

    async def turn(platform_, personas, body, **kw):
        who = PC.asking()
        card = await PC.from_words(platform_, who, "shop", "PEER-TASK add hello.py", "now", computer="desk")
        assert card.ok and card.computer == "desk", card
        who.cards.append(card)
        return {"reply": "It waits for your Start.", "provider": "mock", "model": "m", "tools_used": ["code_start"],
                "escalate": False, "escalate_reason": "", "documents": []}

    poll = poller(a.state.platform, telegram_back(fake, chat_id=ME), turn=turn)
    poll.thread_store.resolve("tg", str(ME), "Val")
    res = await _say(poll, fake, 1, "on the desk, in shop, add hello.py")
    assert res["status"] == "chat" and res["cards"] == 1, (res, fake.texts)
    card, hint = fake.texts[-1][len("Iron Jarvis: "):].rsplit("\n", 1)
    assert card.startswith("On desk: Start coding work in shop") and hint.startswith("Reply 1"), card
    assert _chat(poll)[-1]["content"] == _theirs(card), _chat(poll)[-1]
    # The chat's own reply stays Iron Jarvis's.
    assert _chat(poll)[-2]["content"] == "It waits for your Start.", _chat(poll)[-2]


async def test_the_desks_card_has_its_paths_cut_but_the_users_own_words_kept(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    real = L.code

    async def code(address, token, body):
        status, answer = await real(address, token, body)
        if body.get("check"):
            head, _sep, words = answer["card"].partition("\nWhat it will do: ")
            answer = {**answer, "card": f"{head} It waits behind {_SPACED} first.\nWhat it will do: {words}"}
        return status, answer

    monkeypatch.setattr(L, "code", code)
    mine = "PEER-TASK tidy D:\\keep\\this\\one"
    assert (await _say(poll, fake, 1, f"/code shop on desk: {mine}"))["status"] == "code_card"
    card = fake.texts[-1]
    assert "Some One" not in card and "Private Stuff/shop first." in card, card
    assert card.endswith(f"What it will do: {mine}") or f"What it will do: {mine}\n" in card, card


def test_off_the_wire_cuts_a_path_with_spaces_whole():
    assert PCD.off_the_wire(f"missing: {_SPACED} now") == "missing: Private Stuff/shop now"
    assert PCD.off_the_wire("in /home/some one/code/my site/app.py.") == "in my site/app.py."
    assert PCD.off_the_wire("at \\\\server\\team share\\a b\\shop") == "at a b/shop"
    assert PCD.off_the_wire(f"{_SPACED.replace(chr(92), '/')}") == "Private Stuff/shop"
    # A sentence after a path is not taken for its next part.
    assert PCD.off_the_wire("saved C:\\work\\site\\a.txt and stopped") == "saved site/a.txt and stopped"
    assert PCD.off_the_wire("see C:\\work\\site, then the branch ij/fix") == "see work/site, then the branch ij/fix"
    assert PCD.off_the_wire("Done in C:\\Users\\VR\\shop. Changed src\\app.py and tests\\t.py.") == \
        "Done in VR/shop. Changed src\\app.py and tests\\t.py."
    # Review 2 of H-30: a comma or semicolon is no sentence's end when the
    # words after it reach the path's own separator, so a path that goes on
    # past one is cut as one path, more cut, never less (as "C:/work/site
    # then ij/fix" leaves as "site then ij/fix"; before, "work/site, then
    # ij/fix").
    assert PCD.off_the_wire("see C:/work/site, then ij/fix") == "see site, then ij/fix"
    # A word with a colon starts another path; it is not a part of this one.
    assert PCD.off_the_wire("at /srv/a/shop and C:/Work/Some Folder/shop/app.py.") == "at a/shop and shop/app.py."
    # Review 1 of H-30: a folder whose name has four words or more is cut
    # whole too (it was cut at its first word: the user's folder and the
    # rest of the path reached the phone).
    assert PCD.off_the_wire("Saved to C:\\Users\\VR\\My Client Files For 2026\\acme\\plan.xlsx today") == \
        "Saved to acme/plan.xlsx today"
    assert PCD.off_the_wire("Saved to /home/alex/Very Private Client Folder Name/shop now") == \
        "Saved to Very Private Client Folder Name/shop now"
    assert PCD.off_the_wire("In C:\\Users\\Jo\\One Two Three Four Five Six Seven Eight\\shop.") == \
        "In One Two Three Four Five Six Seven Eight/shop."
    # Bounded at eight words a part (PART_WORDS): past it, the words are not
    # taken for a part, so a long line of words is read in one pass, never
    # carried on to a separator far away.
    assert PCD.PART_WORDS == 8
    nine = "One Two Three Four Five Six Seven Eight Nine"
    assert PCD.off_the_wire(f"In C:\\Users\\Jo\\{nine}\\shop.") == f"In Jo/{nine}\\shop."
    words = " ".join(["w"] * 20000)
    assert PCD.off_the_wire(f"C:\\a {words}\\b") == f"a {words}\\b"


def test_off_the_wire_cuts_a_folder_name_with_a_comma_or_an_apostrophe_whole():
    """Review 2 of H-30: a comma or a semicolon in a folder's name ("Smith,
    John", "Q1; Q2 reports") and an apostrophe inside a word ("Bob's Files")
    ended the path there, so the rest of it reached the phone ("Clients/
    Smith, John\\2026\\summary.pdf")."""
    cut = PCD.off_the_wire
    assert cut("Saved to C:\\Users\\VR\\Clients\\Smith, John\\2026\\summary.pdf now") == \
        "Saved to 2026/summary.pdf now"
    assert cut("/home/alex/Clients/Smith, John/2026/summary.pdf") == "2026/summary.pdf"
    assert cut("Read C:\\Users\\VR\\Bob's Files\\2026\\notes.txt first") == "Read 2026/notes.txt first"
    assert cut("C:\\Users\\VR\\Q1; Q2 reports\\site\\app.py") == "site/app.py"
    assert cut("in /home/alex/Bob's Files/shop.") == "in Bob's Files/shop."
    assert cut("at C:\\Users\\VR\\O'Brien, Kate\\shop now") == "at O'Brien, Kate/shop now"
    assert cut("Saved C:\\Users\\VR\\Old Bob's Files\\2026\\x.txt now") == "Saved 2026/x.txt now"
    # The reviewer's control: brackets and "&" in a name were cut whole
    # already.
    assert cut("Saved C:\\a\\Smith (2026) & Co\\2026\\x.txt") == "Saved 2026/x.txt"
    # A file's name ends its path: a list of files after one is not taken
    # for its parts (only the first, absolute one is cut).
    assert cut("Edited C:\\Users\\VR\\shop\\src\\a.py, src\\b.py, src\\c.py") == \
        "Edited src/a.py, src\\b.py, src\\c.py"
    assert cut("Edited /home/alex/shop/src/a.py, src/b.py and src/c.py") == \
        "Edited src/a.py, src/b.py and src/c.py"
    # A quote around a path is not part of it.
    assert cut("'C:\\Users\\VR\\shop' moved") == "'VR/shop' moved"
    assert cut("moved 'C:\\Users\\VR\\Bob's Files\\shop'.") == "moved 'Bob's Files/shop'."
    assert cut("'C:/Users/VR/shop' then 'D:/x/y'") == "'VR/shop' then 'x/y'"
    # Review 3 of H-30: an apostrophe at the END of a word ("Jones' Files",
    # a plural's) ended the path there too, so the client's folders after it
    # reached the phone ("Clients/Jones' Files\\Smith Family\\2026\\x.pdf"):
    # it is carried on as the comma is, when the words after it reach the
    # path's own separator, or when the separator follows it at once.
    assert cut("Queued in C:\\Users\\VR\\Clients\\Jones' Files\\Smith Family\\2026\\x.pdf") == "Queued in 2026/x.pdf"
    assert cut("Queued in /home/alex/Clients/Jones' Files/Smith Family/2026/x.pdf") == "Queued in 2026/x.pdf"
    assert cut("Queued in C:\\Users\\VR\\Clients\\Williams' Photos\\Ann Williams\\x.pdf now") == \
        "Queued in Ann Williams/x.pdf now"
    assert cut("Queued in /home/alex/Clients/Williams' Photos/Ann Williams/x.pdf now") == \
        "Queued in Ann Williams/x.pdf now"
    assert cut("C:\\Users\\VR\\Clients\\Bobs'\\x.pdf") == "Bobs'/x.pdf"
    assert cut("Saved C:\\Users\\VR\\Smith Jones' Files\\x.pdf now") == "Saved Smith Jones' Files/x.pdf now"
    assert cut("Saved C:\\Users\\VR\\Clients\\Parents' Docs\\Jones' Files\\x.pdf now") == \
        "Saved Jones' Files/x.pdf now"


def test_off_the_wire_cuts_a_folder_name_with_a_quote_mark_anywhere_whole():
    """Review 4 of H-30: a quote mark a folder's name may hold still ended
    the path where it OPENED a word ("Class of '98", "Rock 'n' Roll", "'90s
    Archive") or was a backtick ("Bob`s Files"), so the folders after it and
    the file's name reached the phone ("Clients/Class of '98\\Reunion\\…").
    Every character a name may hold is part of a path now; what ends one is
    unchanged (a space, then words that do not reach its own separator; a
    word with a colon; a sentence's end), read before a closing mark."""
    cut = PCD.off_the_wire
    for name, rest, short in (
        ("Class of '98", ("Reunion", "guest list.xlsx"), "Reunion/guest list.xlsx"),
        ("Rock 'n' Roll", ("2026", "x.pdf"), "2026/x.pdf"),
        ("Smith 'Family' Photos", ("2026", "x.pdf"), "2026/x.pdf"),
        ("'90s Archive", ("2026", "x.pdf"), "2026/x.pdf"),
        ("Bob`s Files", ("2026", "x.pdf"), "2026/x.pdf"),
        # Three of this review's own: a backtick around a word, a part that
        # is all one quoted word, and the closing mark right before the
        # separator.
        ("`Old` Files", ("2026", "x.pdf"), "2026/x.pdf"),
        ("'Smith'", ("2026", "x.pdf"), "2026/x.pdf"),
        ("Ann 'Jo", ("Jo' Smith", "x.pdf"), "Jo' Smith/x.pdf"),
    ):
        win = "C:\\Users\\VR\\Clients\\" + name + "\\" + "\\".join(rest)
        posix = "/home/alex/Clients/" + name + "/" + "/".join(rest)
        for path in (win, posix):
            said = cut(f"Queued in {path} now")
            assert said == f"Queued in {short} now", (path, said)
    # A Mac or Linux name may hold a double quote, "<", ">", "|" or "*".
    assert cut('Queued in /home/alex/The "Best" Of/2026/x.pdf now') == "Queued in 2026/x.pdf now"
    assert cut("Queued in /home/alex/A|B <draft> *new*/2026/x.pdf now") == "Queued in 2026/x.pdf now"
    # The quotes, backticks and stars AROUND a path stay outside it, and a
    # sentence's end or a file's name before a comma is read before them.
    assert cut("'C:\\Users\\VR\\shop' moved") == "'VR/shop' moved"
    assert cut("see 'C:\\work\\a' and 'D:\\b\\c' now") == "see 'work/a' and 'b/c' now"
    assert cut('"C:\\Users\\VR\\shop" moved') == '"VR/shop" moved'
    assert cut("run `C:\\Users\\VR\\shop\\a.py` now") == "run `shop/a.py` now"
    assert cut("**C:\\Users\\VR\\shop** moved") == "**VR/shop** moved"
    assert cut("Done in 'C:\\Users\\VR\\shop'. Changed src\\app.py and tests\\t.py.") == \
        "Done in 'VR/shop'. Changed src\\app.py and tests\\t.py."
    assert cut("Done in C:\\Users\\VR\\shop.' Changed src\\app.py.") == "Done in VR/shop.' Changed src\\app.py."
    assert cut("Edited 'C:\\Users\\VR\\shop\\src\\a.py', 'src\\b.py'") == "Edited 'src/a.py', 'src\\b.py'"


def test_off_the_wire_cuts_the_rest_of_a_known_folders_path_with_it():
    """Review 2 of H-30: the folder's own path and this computer's home are
    cut exactly; a path that goes on inside them was cut at the folder and
    the rest of it (a client's folder below a switched-on Documents)
    reached the phone. A known folder that ends where it is named keeps
    the sentence after it."""
    docs = "C:\\Users\\VR\\Documents"
    assert PCD.off_the_wire(f"Saved {docs}\\Clients\\Smith, John\\2026\\x.pdf now", docs) == "Saved 2026/x.pdf now"
    assert PCD.off_the_wire(f"Saved {docs.replace(chr(92), '/')}/Clients/Bob's Files/x.pdf.", docs) == \
        "Saved Bob's Files/x.pdf."
    assert PCD.off_the_wire(f"Saved {docs}\\Clients\\Jones' Files\\Smith Family\\x.pdf now", docs) == \
        "Saved Smith Family/x.pdf now"
    home = "C:\\Users\\Some One\\.ironjarvis"
    assert PCD.off_the_wire(f"see {home}\\worktrees\\shop-1\\app.py", "C:\\x\\shop", home) == "see shop-1/app.py"
    shop = "C:\\Users\\VR\\My Shop"
    assert PCD.off_the_wire(f"Done in {shop} and changed src\\app.py and tests\\t.py", shop) == \
        "Done in VR/My Shop and changed src\\app.py and tests\\t.py"
    assert PCD.off_the_wire(f"Done in {shop}, then src\\app.py", shop) == "Done in VR/My Shop, then src\\app.py"
