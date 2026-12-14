"""H-33 part A (the fix release from the validators' reports on v1.738.1):
Emergency stop turned on HERE reaches coding work this computer already sent
to another of your computers.

Before, the work the desk had already taken kept its place there: the
validator's proof was `/code shop on desk`, Start, Emergency stop on at the
laptop, the desk's night pass, and the desk's task was running. Now turning
Emergency stop on sends each paired computer that holds such work the SAME
stop the phone's ``stop N`` sends (``harness/peer_code._stop_answer``), and
the Autonomy page, the app-wide strip and the setting say, per computer,
what its answer was: stopped, did not answer, or could not be reached (then
that the work may still be running there, and how to stop it there).

Also here (A2, A3): the desk's refusals reach the phone masked (the card,
Start and stop), and the card's own sentences are cut with their white
space folded, as every other line from that computer.

Two Iron Jarvis daemons in one process (the laptop and the desk, each its
own home, joined by a stand-in network on made-up addresses, never a real
port), as ``tests/test_leap12c_peer_code.py``.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.agents import task_door as td
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import peer_code as PCD
from iron_jarvis.peers import link as L
from tests.test_leap12c_peer_code import (  # noqa: F401 — ``lan`` is a fixture
    _desk_tasks,
    _rig,
    _rows,
    _say,
    _started,
    lan,
)
from tests.test_next_leaps_41a_peer_switches import A_HOST, _client

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(600)]

DESK = "10.0.0.2:8787"


@pytest.fixture(autouse=True)
def _fresh_lists(monkeypatch):
    """Each test starts with no list kept for any sender (12-b's numbers)."""
    from iron_jarvis.harness import phone_code as PC

    monkeypatch.setattr(PC, "_LISTS", {})


async def _press_emergency_stop() -> dict:
    """The Autonomy page's press, on the laptop; its stops are waited for."""
    async with _client(A_HOST) as ca:
        r = await ca.post("/autonomy/kill", json={"enabled": True})
    assert r.status_code == 200, r.text
    await td.drain_replies()
    return r.json()


async def _lines() -> list[dict]:
    async with _client(A_HOST) as ca:
        r = await ca.get("/autonomy")
    assert r.status_code == 200, r.text
    return r.json()["other_computers"]


def _stops_sent(net) -> list[dict]:
    return [c for c in net.calls if c["method"] == "POST" and c["url"].endswith("/peer/v1/code")
            and b'"stop"' in c["body"]]


def _state(b, task_id: str) -> str:
    return N.get_task(b.state.platform.engine, task_id)["state"]


# --------------------------------------------------------------------------- #
# A1: the stop reaches the desk, and every surface says what it answered
# --------------------------------------------------------------------------- #


async def test_emergency_stop_here_stops_the_work_the_desk_took_and_its_night_pass_starts_nothing(
        tmp_path, monkeypatch, lan):
    """The validator's proof, turned round: the desk's night pass after
    Emergency stop on at the laptop leaves the task stopped, never running."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    assert _state(b, task["id"]) == N.QUEUED
    out = await _press_emergency_stop()
    # The press's own answer: the desk is being asked.
    assert out["other_computers"] == [
        {"computer": "desk", "state": "asking", "words": PCD.ESTOP_ASKING.format(computer="desk")}]
    assert len(_stops_sent(net)) == 1, net.calls
    assert _state(b, task["id"]) == N.STOPPED
    await night_routes.night_pass(b.state.d)
    assert _state(b, task["id"]) == N.STOPPED, "the desk's night pass started work after Emergency stop here"
    assert await _lines() == [{
        "computer": "desk", "state": "stopped",
        "words": "desk stopped the coding work this computer sent it, so it will not start there.",
    }]


async def test_running_work_on_the_desk_is_told_to_stop_and_the_line_says_it_is_stopping(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    N.mark_running(b.state.platform.engine, task["id"])
    await _press_emergency_stop()
    notes = N.get_task(b.state.platform.engine, task["id"])["notes"]
    assert any(n["text"] == N.CANCELLED_RUNNING for n in notes), notes
    assert await _lines() == [{
        "computer": "desk", "state": "stopped",
        "words": ("desk is stopping the coding work this computer sent it; what already ran keeps its own branch "
                  "there, and nothing is merged."),
    }]


async def test_a_desk_that_cannot_be_reached_is_never_said_stopped(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    net.down.add(DESK)
    await _press_emergency_stop()
    assert _state(b, task["id"]) == N.QUEUED  # truly not stopped
    [line] = await _lines()
    assert line["state"] == "unreached", line
    assert line["words"] == PCD.ESTOP_UNREACHED.format(computer="desk",
                                                      what="the coding work this computer sent it"), line
    assert "may still be running there" in line["words"] and "open Iron Jarvis on desk" in line["words"]
    assert "stopped," not in line["words"] and "stopping" not in line["words"]


async def test_a_desk_that_does_not_answer_in_time_says_it_may_still_be_running_and_how_to_stop_it(
        tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    real = L.code

    async def code(address, token, body):
        if "stop" in body:
            raise L.LinkFailed("The computer did not answer in time.", timed_out=True)
        return await real(address, token, body)

    monkeypatch.setattr(L, "code", code)
    await _press_emergency_stop()
    [line] = await _lines()
    assert line == {"computer": "desk", "state": "no_answer", "words": (
        "desk did not answer, so Iron Jarvis cannot tell whether the coding work this computer sent it stopped. "
        "It may still be running there. To stop it, open Iron Jarvis on desk: Coding sessions › Tonight, or turn "
        "on Emergency stop there.")}, line


async def test_a_refusal_there_is_said_in_its_words_and_never_as_stopped(tmp_path, monkeypatch, lan):
    """The desk turned "Start coding work here" off for the laptop after it
    took the work: its 403 is that computer's own words."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    real = L.code

    async def code(address, token, body):
        if "stop" in body:
            return 403, {"detail": "Coding work from laptop is switched off here."}
        return await real(address, token, body)

    monkeypatch.setattr(L, "code", code)
    await _press_emergency_stop()
    [line] = await _lines()
    assert line["state"] == "refused", line
    assert line["words"].startswith("desk did not stop the coding work this computer sent it: desk said: Coding "
                                    "work from laptop is switched off here."), line
    assert "may still be running there" in line["words"], line


async def test_with_no_work_sent_nothing_is_asked_and_nothing_is_said(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    out = await _press_emergency_stop()
    assert "other_computers" not in out and await _lines() == []
    assert _stops_sent(net) == []


async def test_work_that_ended_before_is_not_asked_about(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    from sqlalchemy import update

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.peers.models import PeerCodeRecord

    with session_scope(a.state.platform.engine) as db:
        db.exec(update(PeerCodeRecord).values(state=PCD.ENDED, outcome="done"))
        db.commit()
    await _press_emergency_stop()
    assert _stops_sent(net) == [] and await _lines() == []


async def test_the_settings_row_turning_it_on_sends_the_same_stop(tmp_path, monkeypatch, lan):
    """Every door that flips the switch writes through the ConfigWriter,
    whose ``config.changed`` reaches the daemon's handler: the Settings row
    here (Ctrl K and chat write the same way)."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    [task] = _desk_tasks(b)
    a.state.d._live_rearm["loop"] = asyncio.get_running_loop()
    async with _client(A_HOST) as ca:
        r = await ca.put("/settings/values", json={"values": {"autonomy_kill_switch": True}})
    assert r.status_code == 200, r.text
    for _ in range(400):  # the published change, then the stop it sends: a condition, bounded
        lines = PCD.stop_answers(a.state.platform.engine)
        if lines and lines[0]["state"] != "asking":
            break
        await td.drain_replies()
        await asyncio.sleep(0.02)
    assert _state(b, task["id"]) == N.STOPPED
    assert [line["state"] for line in await _lines()] == ["stopped"]


async def test_turned_off_the_lines_are_gone(tmp_path, monkeypatch, lan):
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    await _press_emergency_stop()
    assert await _lines()
    async with _client(A_HOST) as ca:
        r = await ca.post("/autonomy/kill", json={"enabled": False})
    assert r.status_code == 200 and "other_computers" not in r.json()
    assert await _lines() == []


# --------------------------------------------------------------------------- #
# The lines are this turn-on's own: never an earlier turn-on's answers
# --------------------------------------------------------------------------- #


async def _press(enabled: bool, *, drain: bool = True) -> dict:
    async with _client(A_HOST) as ca:
        r = await ca.post("/autonomy/kill", json={"enabled": enabled})
    assert r.status_code == 200, r.text
    if drain:
        await td.drain_replies()
    return r.json()


async def _settings_row(on: bool) -> None:
    """The Settings row (any door other than the Autonomy page's press)."""
    async with _client(A_HOST) as ca:
        r = await ca.put("/settings/values", json={"values": {"autonomy_kill_switch": on}})
    assert r.status_code == 200, r.text


def _end_every_row(a) -> None:
    """The desk's ending came home for every row this computer sent."""
    from sqlalchemy import update

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.peers.models import PeerCodeRecord

    with session_scope(a.state.platform.engine) as db:
        db.exec(update(PeerCodeRecord).values(state=PCD.ENDED, outcome="done"))
        db.commit()


def _marked(a) -> int:
    """How many rows still carry an Emergency stop mark (read straight from
    the rows: ``GET /autonomy`` says nothing while the switch is off)."""
    return sum(1 for r in _rows(a) if "estop" in PCD._report(r))


async def test_a_second_turn_on_with_no_work_out_says_nothing_of_the_first(tmp_path, monkeypatch, lan):
    """The reviewer's scenario: on (the desk asked), off, the desk's ending
    comes home, on again days later with no work out anywhere. Nothing is
    asked, the press says no computer, and the page and strip say nothing
    (before: the first turn-on's line came back, and the flash said one
    computer was asked)."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    first = await _press_emergency_stop()
    assert first["other_computers"]
    await _press(False)
    _end_every_row(a)
    second = await _press_emergency_stop()
    assert "other_computers" not in second, second
    assert await _lines() == []
    assert len(_stops_sent(net)) == 1, "the second turn-on asked again with no work out"


async def test_a_turn_on_with_nothing_out_forgets_a_turn_off_this_computer_did_not_see(tmp_path, monkeypatch, lan):
    """The switch went off by a write whose change this daemon never heard
    (no running loop: as when it was changed while Iron Jarvis was not
    running), so no turn-off forgot the marks. The next turn-on, with no
    work out, forgets them itself."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    await _press_emergency_stop()
    a.state.d._live_rearm.pop("loop", None)
    await _settings_row(False)
    assert _marked(a) == 1  # nothing heard the turn-off
    _end_every_row(a)
    out = await _press_emergency_stop()
    assert "other_computers" not in out, out
    assert await _lines() == [] and _marked(a) == 0


async def test_turning_it_off_with_the_press_forgets_what_the_stops_came_to(tmp_path, monkeypatch, lan):
    """Off by the Autonomy page's press, then on by a door whose change this
    daemon does not hear (so nothing is asked): nothing of the first turn-on
    is said."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    await _press_emergency_stop()
    await _press(False)
    assert _marked(a) == 0
    a.state.d._live_rearm.pop("loop", None)
    await _settings_row(True)
    assert await _lines() == []


async def test_turning_it_off_by_any_other_door_forgets_them_too(tmp_path, monkeypatch, lan):
    """Off by the Settings row (its ``config.changed`` reaches the daemon's
    handler, as Ctrl K's and chat's do)."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    await _press_emergency_stop()
    assert _marked(a) == 1
    a.state.d._live_rearm["loop"] = asyncio.get_running_loop()
    await _settings_row(False)
    for _ in range(400):  # the published change reaches the handler: a condition, bounded
        if _marked(a) == 0:
            break
        await td.drain_replies()
        await asyncio.sleep(0.02)
    assert _marked(a) == 0
    a.state.d._live_rearm.pop("loop", None)
    await _settings_row(True)
    assert await _lines() == []


async def test_an_answer_that_lands_after_the_switch_went_off_is_not_kept(tmp_path, monkeypatch, lan):
    """The desk's answer to the first turn-on arrives after the switch went
    off: it is not written back, so a later turn-on never shows it."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    real = L.code
    held = asyncio.Event()

    async def code(address, token, body):
        if "stop" in body:
            await held.wait()
        return await real(address, token, body)

    monkeypatch.setattr(L, "code", code)
    out = await _press(True, drain=False)
    assert [line["state"] for line in out["other_computers"]] == ["asking"]
    await _press(False, drain=False)
    held.set()
    await td.drain_replies()
    assert _marked(a) == 0, "the answer was written back after the switch went off"
    a.state.d._live_rearm.pop("loop", None)
    await _settings_row(True)
    assert await _lines() == []


def _held_stops(monkeypatch) -> asyncio.Event:
    """The desk's answer to every stop waits until the event is set."""
    real = L.code
    held = asyncio.Event()

    async def code(address, token, body):
        if "stop" in body:
            await held.wait()
        return await real(address, token, body)

    monkeypatch.setattr(L, "code", code)
    return held


async def test_a_stop_still_asking_two_minutes_after_the_turn_on_reads_as_no_answer(tmp_path, monkeypatch, lan):
    """Review 1 of H-33: the clock read in ``stop_answers`` (PCD.CLOCK, the
    injected clock). This computer restarted while it asked, so the row's
    mark still says "asking": a second before ``STOP_ASKING_S`` after the
    turn-on the line still says it is asking; a second after, it says the
    desk did not answer and the work may still be running there (never
    "Asking…" for as long as Emergency stop stays on)."""
    from datetime import datetime, timedelta

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    await _started(poll, fake)
    held = _held_stops(monkeypatch)
    out = await _press(True, drain=False)
    assert [line["state"] for line in out["other_computers"]] == ["asking"]
    [row] = _rows(a)
    sweep = datetime.fromisoformat(PCD._report(row)["estop"]["sweep"])
    try:
        monkeypatch.setattr(PCD, "CLOCK", lambda: sweep + timedelta(seconds=PCD.STOP_ASKING_S - 1))
        assert await _lines() == [{"computer": "desk", "state": "asking",
                                   "words": PCD.ESTOP_ASKING.format(computer="desk")}]
        monkeypatch.setattr(PCD, "CLOCK", lambda: sweep + timedelta(seconds=PCD.STOP_ASKING_S + 1))
        [line] = await _lines()
        assert line == {"computer": "desk", "state": "no_answer", "words": PCD.ESTOP_NO_ANSWER.format(
            computer="desk", what="the coding work this computer sent it")}, line
        assert "may still be running there" in line["words"], line
    finally:
        held.set()
        await td.drain_replies()


async def test_the_lines_are_read_however_many_older_rows_this_computer_keeps(tmp_path, monkeypatch, lan):
    """Review 1 of H-33: the marks are found among every row, not among the
    oldest 2,000 (the newest open rows are the ones just marked)."""
    from datetime import timedelta

    from sqlalchemy import insert

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.peers.models import PeerCodeRecord

    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    long_ago = utcnow() - timedelta(days=1)
    with session_scope(a.state.platform.engine) as db:
        db.connection().execute(insert(PeerCodeRecord.__table__), [{  # type: ignore[attr-defined]
            "id": f"pc-old-{i}", "peer_name": "desk", "state": PCD.ENDED, "outcome": "done", "report_json": "{}",
            "created_at": long_ago, "updated_at": long_ago,
        } for i in range(2000)])
        db.commit()
    await _started(poll, fake)
    await _press_emergency_stop()
    assert len(_stops_sent(net)) == 1, net.calls
    assert [line["state"] for line in await _lines()] == ["stopped"]


async def test_work_still_on_its_way_when_asked_is_never_said_not_going_on(tmp_path, monkeypatch, lan):
    """Review 1 of H-33's note: Emergency stop turned on while the Start is
    still on its way to the desk. The desk does not have it yet and answers
    so; the line says that, that it may still start there and how to stop it
    there, never "stopped". And it does start there: the words were true."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    res = await _say(poll, fake, 1, "/code shop on desk: PEER-TASK add hello.py")
    assert res["status"] == "code_card", (res, fake.texts)
    real = L.code
    on_its_way, go = asyncio.Event(), asyncio.Event()

    async def code(address, token, body):
        if "folder" in body and not body.get("check") and "stop" not in body:
            on_its_way.set()
            await go.wait()
        return await real(address, token, body)

    monkeypatch.setattr(L, "code", code)
    start = asyncio.create_task(_say(poll, fake, 2, "1"))
    try:
        await asyncio.wait_for(on_its_way.wait(), 60)
        assert [r.state for r in _rows(a)] == [PCD.SENDING]
        await _press(True, drain=False)
        # Only the stop's own task is waited for: the Start is still held.
        await asyncio.gather(*[t for t in list(td._PENDING_TASKS)
                               if getattr(t.get_coro(), "__name__", "") == "ask_to_stop"])
        assert len(_stops_sent(net)) == 1, net.calls
        [line] = await _lines()
        assert line["state"] != "stopped", line
        assert line["words"] == (
            "desk answered that it does not have the coding work this computer sent it yet. If it was still on "
            "its way, it may start there. To stop it, open Iron Jarvis on desk: Coding sessions › Tonight, or "
            "turn on Emergency stop there."), line
    finally:
        go.set()
        res = await asyncio.wait_for(start, 60)
    assert res["status"] == "code_started", (res, fake.texts)
    [task] = _desk_tasks(b)
    assert _state(b, task["id"]) == N.QUEUED  # it did start there, as the line said it may


def test_a_computer_that_has_no_such_work_is_said_so_never_that_it_ended():
    """"none" is that computer's answer that it has no such coding work from
    this computer; never worded as work that ended there."""
    none = PCD._stop_line("desk", [{"kind": "none"}], stale=False)
    assert none == {"computer": "desk", "state": "stopped", "words": PCD.ESTOP_NOT_THERE.format(
        computer="desk", what="the coding work this computer sent it")}, none
    assert "ended" not in none["words"] and "does not have" in none["words"], none
    ended = PCD._stop_line("desk", [{"kind": "ended"}], stale=False)
    assert ended["words"] == "desk answered that the coding work this computer sent it had already ended there."
    both = PCD._stop_line("desk", [{"kind": "ended"}, {"kind": "none"}], stale=False)
    assert both["words"] == (
        "desk answered that 1 of the 2 coding tasks this computer sent it had already ended there. "
        "desk answered that it does not have 1 of the 2 coding tasks this computer sent it."), both
    mixed = PCD._stop_line("desk", [{"kind": "stopped"}, {"kind": "none"}], stale=False)
    assert mixed["words"] == (
        "desk stopped 1 of the 2 coding tasks this computer sent it, so it will not start there. "
        "desk answered that it does not have 1 of the 2 coding tasks this computer sent it."), mixed


def test_a_line_never_says_stopped_for_a_row_no_answer_confirmed():
    """Pure: the summary of one computer's rows. A mix says how many stopped
    and what the rest came to; a stop still asking after this computer
    restarted reads as no answer."""
    marks = [{"kind": "stopped"}, {"kind": "unreached"}]
    line = PCD._stop_line("desk", marks, stale=False)
    assert line["state"] == "unreached", line
    assert line["words"].startswith("desk stopped 1 of the 2 coding tasks this computer sent it, so it will not "
                                    "start there. desk could not be reached, so 1 of the 2 coding tasks this "
                                    "computer sent it was not stopped."), line
    ended = PCD._stop_line("desk", [{"kind": "ended"}, {"kind": "no_answer"}], stale=False)
    assert ended["words"].startswith("desk answered that 1 of the 2 coding tasks this computer sent it had already "
                                     "ended there. desk did not answer"), ended
    asking = PCD._stop_line("desk", [{"kind": "asking"}], stale=False)
    assert asking["state"] == "asking"
    stale = PCD._stop_line("desk", [{"kind": "asking"}], stale=True)
    assert stale["state"] == "no_answer", stale
    for kind in ("no_answer", "unreached", "refused", "older", "unpaired", "no_token", "error", "ended_here"):
        got = PCD._stop_line("desk", [{"kind": kind, "why": "it said no"}], stale=False)
        assert got["state"] != "stopped" and "may still be running" in got["words"], (kind, got)
    # "none" for a Start still on its way: never counted as not going on,
    # and its own sentence beside the rest's (review 1 of H-33).
    later = PCD._stop_line("desk", [{"kind": PCD.NOT_YET}], stale=False)
    assert later["state"] == PCD.NOT_YET and "it may start there" in later["words"], later
    assert "Coding sessions › Tonight" in later["words"], later
    mix = PCD._stop_line("desk", [{"kind": "stopped"}, {"kind": PCD.NOT_YET}, {"kind": "no_answer"}], stale=False)
    assert mix["state"] == "no_answer", mix
    assert mix["words"] == (
        "desk stopped 1 of the 3 coding tasks this computer sent it, so it will not start there. "
        "desk answered that it does not have 1 of the 3 coding tasks this computer sent it yet. If it was still on "
        "its way, it may start there. desk did not answer, so Iron Jarvis cannot tell whether 1 of the 3 coding "
        "tasks this computer sent it stopped. It may still be running there. To stop it, open Iron Jarvis on desk: "
        "Coding sessions › Tonight, or turn on Emergency stop there."), mix


# --------------------------------------------------------------------------- #
# A2: the desk's refusals reach the phone masked; A3: the card's sentences
# are cut with their white space folded
# --------------------------------------------------------------------------- #

#: A masked value (``detections.redact.mask`` hides what follows it).
_HIDDEN = "PROBE-H33-VALUE"


def _refusing(monkeypatch, where: str, detail) -> None:
    real = L.code

    async def code(address, token, body):
        kind = "stop" if "stop" in body else ("card" if body.get("check") else "start")
        if kind == where:
            return 409, {"detail": detail}
        return await real(address, token, body)

    monkeypatch.setattr(L, "code", code)


@pytest.mark.parametrize("shape", ["words", "not_words"])
@pytest.mark.parametrize("where", ["card", "start", "stop"])
async def test_the_desks_refusals_reach_the_phone_masked(tmp_path, monkeypatch, lan, where, shape):
    """An older or another build may send a refusal that is not a string,
    which the link layer leaves as it is: masked here, whatever its shape."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    secret = f"{'pass' + 'word'}={_HIDDEN}"
    words = f"It cannot take that now ({secret})."
    detail = words if shape == "words" else {"why": words}
    if where == "stop":
        await _started(poll, fake)
        assert (await _say(poll, fake, 3, "/code"))["status"] == "code_list"
        _refusing(monkeypatch, where, detail)
        res = await _say(poll, fake, 4, "stop 1")
        assert res["status"] == "code_stop_refused", (res, fake.texts)
    else:
        _refusing(monkeypatch, where, detail)
        res = await _say(poll, fake, 1, "/code shop on desk: PEER-TASK add hello.py")
        if where == "start":
            assert res["status"] == "code_card", (res, fake.texts)
            res = await _say(poll, fake, 2, "1")
        assert res["status"] == "code_refused", (res, fake.texts)
    said = fake.texts[-1]
    assert "desk said:" in said, said
    assert _HIDDEN not in said and "***" in said, said


async def test_the_desks_card_sentences_are_cut_with_their_white_space_folded(tmp_path, monkeypatch, lan):
    """A path whose folder name the desk wrote with two spaces, a tab or a
    line break inside it is cut whole, like every other line from it."""
    a, b, net, repo, fake, poll = await _rig(tmp_path, monkeypatch, lan)
    real = L.code

    async def code(address, token, body):
        status, answer = await real(address, token, body)
        if body.get("check") and status == 200:
            head, sep, quoted = str(answer["card"]).rpartition(PCD.CARD_WORDS_LEAD)
            answer = {**answer, "card": (f"{head} It last ran in C:\\Users\\Some  One\\Private\tStuff\\shop "
                                         f"and\nD:\\Work\\Big\n Client\\site\\src.{sep}{quoted}")}
        return status, answer

    monkeypatch.setattr(L, "code", code)
    res = await _say(poll, fake, 1, "/code shop on desk: PEER-TASK add hello.py")
    assert res["status"] == "code_card", (res, fake.texts)
    card = next(t for t in fake.texts if "It last ran in" in t)
    for leak in ("Users", "Some", "One", "Work", "Big", "Client"):
        assert leak not in card.split("What it will do:")[0], (leak, card)
    assert "Private Stuff/shop and site/src." in card, card
    assert "What it will do: PEER-TASK add hello.py" in card, card


def test_the_settings_description_promises_no_stop_it_did_not_see():
    """The setting's description says what stops on THIS computer, and that
    work sent to another computer is asked to stop there, never that it was
    stopped (the line for each computer says what it answered)."""
    from iron_jarvis.settings import schema

    words = schema.get("autonomy_kill_switch").help
    assert "on this computer" in words and "running here is stopped" in words, words
    assert "Coding work this computer sent to your other computers is asked to stop there" in words, words
    assert "may still be running there" in words, words
