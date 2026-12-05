"""17-c (build-out plan R4.36, idea 17): MORE OF THE DAY IS REVIEWED, AND A
MISSED NIGHT IS CAUGHT UP.

Through the real app factory, the real night review, the real budget, the
real Build session and its library; the models are scripted stand-ins that
record every call they are sent, and time is an injected clock (no sleep).

What is pinned, each with the way it would fail:

* a night whose review did not run (the PC was off or asleep) is reviewed
  ONCE the next day, only after 30 idle minutes, never twice, and never
  within 2 hours of the next window opening (D-17.2); the desktop app's
  report of the PC's idle time decides when it has one (``POST
  /system/idle``), and ``GET /system/activity`` asks for it only while a
  catch-up waits (never while the review is off or Emergency stop is on);
* every catch-up waits its OWN 30 idle minutes: a second missed night in a
  row, a look after the PC slept, a catch-up stopped midway, and one the
  review was switched off for all start the count again;
* a catch-up stopped midway (the PC is in use again) carries on at a later
  idle look without running a job twice, and one still unfinished 2 hours
  before the next opening is ended and rung once;
* a coding session's stretch kept for later (its account at its limit)
  survives a restart, and the night review reflects on it with ONE request
  through the budget, on the session's own model, and it rings no
  ``library.proposal`` of its own; the idle wait does not reflect on it a
  second time, and while learning from coding sessions is off it stays kept;
* the memory tidy-up runs at most once a week, only when the steward's plan
  has new conversations, counted as ONE request, held to the budget's model
  as background work, Local only when it reads Local only work; its
  suggestions say why they were made; it SUGGESTS only: its run's roster
  has no tool that writes memory, the tool registry refuses ``ltm_append``
  in it, and the memory review's review point does not move.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import os
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import ChatThreadRecord, EventRecord, Session, SessionStatus
from iron_jarvis.harness import library as L
from iron_jarvis.harness import sessions as S
from iron_jarvis.harness.library_models import LibraryWaitRecord
from iron_jarvis.improve import budget as B
from iron_jarvis.improve import night_review as NR
from iron_jarvis.memory.proposals import MemoryProposalRecord
from iron_jarvis.providers import background_call, hold
from tests.test_next_leaps_17a_night_review import (  # noqa: F401  (desk is a fixture)
    IN_WINDOW,
    NIGHT,
    _agent,
    _local,
    _notices,
    _ran_out_of_steps,
    _row,
    desk,
)

#: The morning after the night: the PC was off or asleep the whole window.
MORNING = _local(IN_WINDOW, 9, 0)


def _look(desk, at):
    return asyncio.run(NR.review_pass(desk.d, now=at))


def _activity(desk, at) -> dict:
    NR.CLOCK = lambda: at
    try:
        res = desk.client.get("/system/activity")
    finally:
        NR.CLOCK = None
    assert res.status_code == 200, res.text
    return res.json()


def _idle(desk, at, seconds) -> dict:
    """The desktop app's report, said at ``at``."""
    NR.CLOCK = lambda: at
    try:
        res = desk.client.post("/system/idle", json={"seconds": seconds})
    finally:
        NR.CLOCK = None
    assert res.status_code == 200, res.text
    return res.json()


# --------------------------------------------------------------------------- #
# 1. a missed night
# --------------------------------------------------------------------------- #


def test_a_missed_night_runs_once_after_30_idle_minutes_and_never_twice(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    assert _row(desk) is None  # no pass began in the night's window

    # The first idle look of the morning: not yet 30 idle minutes (the loop
    # looks every 5 minutes).
    first = _look(desk, MORNING)
    assert first == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}, first
    assert _activity(desk, MORNING)["idle_wanted"] is True
    for minutes in range(5, 30, 5):
        assert _look(desk, MORNING + timedelta(minutes=minutes))["catch_up"] == NR.CATCH_UP_WAIT
    assert desk.router.calls == [] and _row(desk) is None

    # 30 idle minutes: the night's review runs, as the night's would have.
    out = _look(desk, MORNING + timedelta(minutes=30))
    assert out["state"] == NR.DONE and out["made"] == 1 and out["catch_up"] is True, out
    assert out["night"] == NIGHT
    assert desk.router.calls == [{
        "provider": "claude-cli", "model": "claude-sonnet-4-6", "pin": True,
        "local_only": False, "background": "night_review",
    }]
    row = _row(desk)
    assert row.state == NR.DONE and row.catch_up_at is not None and row.requests == 1
    (notice,) = _notices(desk)
    assert notice["night"] == NIGHT and notice["made"] == 1
    # The catch-up that ended stops asking for idle reports at once, not
    # only at the next look.
    assert NR.catch_up_wanted(desk.platform) is False

    # Never twice: later looks that day (and the next) do nothing.
    for later in (35, 60, 4 * 60):
        res = _look(desk, MORNING + timedelta(minutes=later))
        assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_NOT_MISSED}, res
    assert len(desk.router.calls) == 1 and len(_notices(desk)) == 1
    assert _activity(desk, MORNING + timedelta(hours=4))["idle_wanted"] is False


def test_a_night_that_ran_is_never_caught_up(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    # The window's own pass ran.
    assert _look(desk, IN_WINDOW)["state"] == NR.DONE
    assert len(desk.router.calls) == 1
    for minutes in (0, 30, 60, 90):
        res = _look(desk, MORNING + timedelta(minutes=minutes))
        assert res["catch_up"] == NR.CATCH_UP_NOT_MISSED, res
    assert len(desk.router.calls) == 1


def test_never_within_two_hours_of_the_window_opening(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    evening = _local(IN_WINDOW, 21, 1)  # the window opens at 23:00
    for minutes in (0, 30, 60, 100):
        res = _look(desk, evening + timedelta(minutes=minutes))
        assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_LATE}, res
    assert desk.router.calls == [] and _row(desk) is None
    assert _activity(desk, evening)["idle_wanted"] is False
    assert NR.catch_up_hours(desk.platform.config, _local(IN_WINDOW, 20, 59)) is True
    assert NR.catch_up_hours(desk.platform.config, _local(IN_WINDOW, 21, 0)) is False


def test_the_desktop_apps_idle_report_decides_when_it_has_one(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    # The PC is in use: Iron Jarvis's own quiet half hour does not run it.
    # (The loop looks every 5 minutes: a longer gap is the PC asleep, 17-c
    # review, and a report then counts nothing from before it.)
    for minutes in range(0, 35, 5):
        at = MORNING + timedelta(minutes=minutes)
        _idle(desk, at, 40)
        assert _look(desk, at)["catch_up"] == NR.CATCH_UP_IN_USE, minutes
    _idle(desk, MORNING + timedelta(minutes=35), 12)
    assert _look(desk, MORNING + timedelta(minutes=35))["catch_up"] == NR.CATCH_UP_IN_USE
    assert _look(desk, MORNING + timedelta(minutes=40))["catch_up"] == NR.CATCH_UP_IN_USE
    assert desk.router.calls == []
    # A report older than a few minutes is "not known": Iron Jarvis's own
    # activity decides again (it has just started watching).
    assert _look(desk, MORNING + timedelta(minutes=45))["catch_up"] == NR.CATCH_UP_WAIT
    assert _look(desk, MORNING + timedelta(minutes=50))["catch_up"] == NR.CATCH_UP_WAIT
    # The PC says 31 minutes with no input: it runs at that look.
    at = MORNING + timedelta(minutes=55)
    answer = _idle(desk, at, 31 * 60)
    assert answer["ok"] is True and answer["seconds"] == 31 * 60 and answer["idle_wanted"] is True
    out = _look(desk, at)
    assert out["state"] == NR.DONE and out["catch_up"] is True, out
    assert len(desk.router.calls) == 1


def test_the_idle_report_takes_only_a_number_of_seconds(desk):
    for raw, kept in ((-5, 0.0), ("junk", 0.0), (1e12, 365 * 24 * 3600.0), (90.5, 90.5)):
        NR.CLOCK = lambda: MORNING
        try:
            res = desk.client.post("/system/idle", json={"seconds": raw})
        finally:
            NR.CLOCK = None
        if raw == "junk":
            assert res.status_code == 422
            continue
        assert res.status_code == 200 and res.json()["seconds"] == kept, res.text


def test_a_catch_up_stopped_midway_carries_on_and_runs_no_job_twice(desk):
    first, second = _agent(desk, "research"), _agent(desk, "writer")
    _ran_out_of_steps(desk, first, 4)
    _ran_out_of_steps(desk, second, 4)
    at = MORNING + timedelta(minutes=10)
    _idle(desk, at, 45 * 60)
    # The owner comes back while the first agent's request is answered.
    desk.router.after_call = lambda: _idle(desk, at, 3)
    out = _look(desk, at)
    assert out["stopped"] == NR.CATCH_UP_IN_USE and out["catch_up"] is True, out
    assert len(desk.router.calls) == 1 and out["made"] == 1
    row = _row(desk)
    assert row.state == NR.WAITING and row.catch_up_at is not None
    assert _notices(desk) == []
    # Still in use: it waits, and is not ended.
    assert _look(desk, at + timedelta(minutes=5))["catch_up"] == NR.CATCH_UP_IN_USE
    assert _row(desk).state == NR.WAITING
    # Idle again: it carries on with the second agent only.
    desk.router.after_call = None
    # The loop looks every 5 minutes (a longer gap is the PC asleep, 17-c
    # review): the owner uses the PC until 09:30, then leaves it.
    for minutes in range(20, 60, 5):
        when = MORNING + timedelta(minutes=minutes)
        _idle(desk, when, max(0, minutes - 30) * 60)
        assert _look(desk, when)["catch_up"] == NR.CATCH_UP_IN_USE, minutes
    later = at + timedelta(minutes=50)
    _idle(desk, later, 30 * 60)
    out = _look(desk, later)
    assert out["state"] == NR.DONE and out["made"] == 2, out
    assert len(desk.router.calls) == 2
    ran = [r["target"] for r in json.loads(_row(desk).ran_json) if r["proposer"] == "coach"]
    assert ran == [first, second]
    (notice,) = _notices(desk)
    assert notice["made"] == 2


def test_a_catch_up_unfinished_two_hours_before_the_window_is_ended_and_rung_once(desk):
    first, second = _agent(desk, "research"), _agent(desk, "writer")
    _ran_out_of_steps(desk, first, 4)
    _ran_out_of_steps(desk, second, 4)
    at = MORNING + timedelta(minutes=10)
    _idle(desk, at, 45 * 60)
    desk.router.after_call = lambda: _idle(desk, at, 3)
    assert _look(desk, at)["stopped"] == NR.CATCH_UP_IN_USE
    desk.router.after_call = None
    # The PC stays in use all day; at 21:05 the night is ended, cut off, and
    # rung with what it made. The second agent never ran.
    evening = _local(IN_WINDOW, 21, 5)
    res = _look(desk, evening)
    assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_LATE}, res
    row = _row(desk)
    assert row.state == NR.DONE
    assert json.loads(row.ran_json)[-1]["result"] == NR.CUT_OFF
    (notice,) = _notices(desk)
    assert notice["made"] == 1
    _look(desk, evening + timedelta(minutes=30))
    assert len(_notices(desk)) == 1 and len(desk.router.calls) == 1


def _looks(desk, start, minutes, every=5):
    """The loop's looks every ``every`` minutes from ``start`` for
    ``minutes`` minutes (``start`` included, the end not)."""
    return [_look(desk, start + timedelta(minutes=m)) for m in range(0, minutes, every)]


def _caught_up_at(desk, start) -> None:
    """A catch-up that waits its 30 idle minutes from ``start`` and runs."""
    for res in _looks(desk, start, 30):
        assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}, res
    out = _look(desk, start + timedelta(minutes=30))
    assert out.get("state") == NR.DONE and out.get("catch_up") is True, out


@pytest.mark.parametrize("report_on_day_one", [False, True])
def test_a_second_missed_night_in_a_row_waits_its_own_30_idle_minutes(desk, report_on_day_one):
    # A laptop that sleeps every night: one process, two missed nights.
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    if report_on_day_one:
        _idle(desk, MORNING, 45 * 60)
        assert _look(desk, MORNING).get("state") == NR.DONE
    else:
        _caught_up_at(desk, MORNING)
    day_two = MORNING + timedelta(days=1)
    night_two = IN_WINDOW.date().isoformat()
    assert night_two != NIGHT and _row(desk, night_two) is None
    # The first look after the PC wakes: the owner is just sitting down.
    first = _look(desk, day_two)
    assert first == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}, first
    assert _row(desk, night_two) is None
    _caught_up_at(desk, day_two)
    assert _row(desk, night_two).catch_up_at is not None


def test_a_catch_up_that_stopped_waiting_starts_the_count_again(desk, monkeypatch):
    # The gap rule is set aside: ONLY the reset when no catch-up waits holds
    # the next morning's catch-up back.
    monkeypatch.setattr(NR, "CATCH_UP_GAP_S", 10 * 24 * 3600.0)
    evening = _local(IN_WINDOW, 20, 30)
    assert [r["catch_up"] for r in _looks(desk, evening, 30)] == [NR.CATCH_UP_WAIT] * 6
    # 21:00: too close to the window: no catch-up waits any more.
    assert _look(desk, _local(IN_WINDOW, 21, 0))["catch_up"] == NR.CATCH_UP_LATE
    # The PC sleeps through the night; the next morning's first look waits.
    first = _look(desk, MORNING + timedelta(days=1))
    assert first == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}, first


def test_a_look_after_the_pc_slept_starts_the_30_minutes_again(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    assert [r["catch_up"] for r in _looks(desk, MORNING, 10)] == [NR.CATCH_UP_WAIT] * 2
    # The PC sleeps from 09:05 to 12:00 (no look): three hours are not
    # thirty idle minutes Iron Jarvis saw.
    noon = _local(IN_WINDOW, 12, 0)
    assert _look(desk, noon) == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}
    assert desk.router.calls == [] and _row(desk) is None
    _caught_up_at(desk, noon)


def test_a_catch_up_stopped_midway_waits_30_idle_minutes_again(desk):
    first, second = _agent(desk, "research"), _agent(desk, "writer")
    _ran_out_of_steps(desk, first, 4)
    _ran_out_of_steps(desk, second, 4)
    for res in _looks(desk, MORNING, 30):
        assert res["catch_up"] == NR.CATCH_UP_WAIT, res
    at = MORNING + timedelta(minutes=30)
    # The owner comes back while the first agent's request is answered.
    desk.router.after_call = lambda: _idle(desk, at, 3)
    assert _look(desk, at)["stopped"] == NR.CATCH_UP_IN_USE
    desk.router.after_call = None
    # 10 minutes on, the desktop app's report is no longer fresh: the idle
    # minutes before the stop do not count again.
    later = at + timedelta(minutes=10)
    assert _look(desk, later) == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}
    assert len(desk.router.calls) == 1 and _row(desk).state == NR.WAITING


def test_switching_the_review_off_stops_the_wait_and_the_idle_reports(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    assert [r["catch_up"] for r in _looks(desk, MORNING, 10)] == [NR.CATCH_UP_WAIT] * 2
    assert _activity(desk, MORNING + timedelta(minutes=6))["idle_wanted"] is True
    # Switched off: the desktop app is told at once to stop reporting.
    desk.platform.config.night_review = False
    assert _activity(desk, MORNING + timedelta(minutes=7))["idle_wanted"] is False
    assert _look(desk, MORNING + timedelta(minutes=10)) is None
    # Switched on again: the catch-up waits its 30 idle minutes from now.
    desk.platform.config.night_review = True
    back = MORNING + timedelta(minutes=15)
    for res in _looks(desk, back, 30):
        assert res == {"skipped": NR.SKIP_WINDOW, "catch_up": NR.CATCH_UP_WAIT}, res
    assert desk.router.calls == []
    assert _look(desk, back + timedelta(minutes=30))["state"] == NR.DONE


def test_emergency_stop_stops_the_idle_reports(desk):
    roster = _agent(desk)
    _ran_out_of_steps(desk, roster, 4)
    assert _look(desk, MORNING)["catch_up"] == NR.CATCH_UP_WAIT
    desk.platform.config.autonomy_kill_switch = True
    try:
        assert _activity(desk, MORNING + timedelta(minutes=1))["idle_wanted"] is False
        assert _look(desk, MORNING + timedelta(minutes=5)) == {"skipped": NR.SKIP_STOPPED}
        assert NR._idle(desk.platform).wanted is False
    finally:
        desk.platform.config.autonomy_kill_switch = False


# --------------------------------------------------------------------------- #
# 2. a coding session's stretch kept for later survives a restart
# --------------------------------------------------------------------------- #

LOCAL_MODEL = ("ollama", "qwen3:8b")


@pytest.fixture
def _library_on(monkeypatch):
    L.shutdown()
    monkeypatch.setattr(L, "AUTO_REFLECT", True)
    yield
    L.shutdown()


def _waiting(engine) -> list[LibraryWaitRecord]:
    with session_scope(engine) as db:
        rows = list(db.exec(select(LibraryWaitRecord)))
        for r in rows:
            db.expunge(r)
        return rows


async def test_a_stretch_kept_for_later_survives_a_restart_and_is_reflected_on(tmp_path, monkeypatch, _library_on):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import new_session, open_turn, wire
    from tests.test_harness_library_v1370 import GOOD, WORK_MOVES, LibScript

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.providers.configure_local(ollama_base_url="http://127.0.0.1:11434")
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.config.night_review = True
    B.reset()
    NR.reset()
    work = tmp_path / "work"
    work.mkdir()
    (work / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    monkeypatch.setattr(L, "REFLECT_IDLE_S", 3600.0)
    sid = new_session(app, work, approval_mode="yolo", provider=LOCAL_MODEL[0], model=LOCAL_MODEL[1])["id"]
    script = wire(app, LibScript(list(WORK_MOVES), GOOD, who=LOCAL_MODEL))
    status, raw = await open_turn(app, sid, {"text": "fix add", "turn_id": f"{sid}-a"})
    assert status == 200, raw
    # The session's account is at its limit: the idle wait's reflection is
    # not made, and the stretch is kept for later, in the database too.
    S.update(p.engine, sid, setup={"account_limit": {"account": "acc-1", "kind": "usage"}})
    L.flush(p, sid)
    await L.drain()
    assert script.reflections == []
    (kept,) = _waiting(p.engine)
    assert kept.thread_id == sid and json.loads(kept.turn_ids_json) == [f"{sid}-a"]

    # A restart: what was in memory is gone, the kept stretch is not.
    L.shutdown()
    assert L.status_of(sid)["turns"] == 0
    assert [r.thread_id for r in _waiting(p.engine)] == [sid]

    # The account has room again. Tonight's review reflects on it: ONE
    # request, through the budget, on the session's own model.
    S.update(p.engine, sid, setup={"account_limit": None})
    published: list[str] = []
    real_publish = p.event_bus.publish

    async def spy(event_type, payload=None, **kw):
        published.append(str(event_type))
        return await real_publish(event_type, payload, **kw)

    p.event_bus.publish = spy
    out = await NR.review_pass(app.state.d, now=IN_WINDOW)
    assert out["state"] == NR.DONE and out["made"] == 1, out
    assert len(script.reflections) == 1
    call = script.reflections[0]
    assert (call["provider"], call["model"], call["pin"]) == (*LOCAL_MODEL, True)
    assert f"{sid}-a" in str(call["prompt"]) or "fix add" in str(call["prompt"])
    row = _row(SimpleNamespace(engine=p.engine))
    assert row.requests == 1
    (made,) = json.loads(row.made_json)
    assert made["kind"] == "lesson" and made["why"] == NR.WHY_LIBRARY
    # Used up: no longer kept, and the night's ONE notice said it (the
    # library rang nothing of its own).
    assert _waiting(p.engine) == []
    assert EventType.LIBRARY_PROPOSAL not in published
    assert EventType.IMPROVEMENT_NIGHT_REVIEW in published
    # The suggestion says why it was made, on the inbox's own item.
    from fastapi.testclient import TestClient

    inbox = TestClient(app).get("/improvements").json()
    (item,) = [i for i in inbox["items"] if i["kind"] == "lesson"]
    assert item["extra"]["night"] == {"night": NIGHT, "why": NR.WHY_LIBRARY}
    B.reset()
    NR.reset()


async def test_a_kept_stretch_the_night_reflects_on_is_not_reflected_on_again_by_the_idle_wait(tmp_path, monkeypatch, _library_on):
    """Same process, no restart: the library still notes the kept stretch in
    memory and its idle wait is re-armed. Once the night review has reflected
    on it, that note is gone (``drop_noted``), so the idle wait's later flush
    sends nothing: ONE reflection, never two over the same work."""
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import new_session, open_turn, wire
    from tests.test_harness_library_v1370 import GOOD, WORK_MOVES, LibScript

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.providers.configure_local(ollama_base_url="http://127.0.0.1:11434")
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.config.night_review = True
    B.reset()
    NR.reset()
    work = tmp_path / "work"
    work.mkdir()
    (work / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    monkeypatch.setattr(L, "REFLECT_IDLE_S", 3600.0)
    sid = new_session(app, work, approval_mode="yolo", provider=LOCAL_MODEL[0], model=LOCAL_MODEL[1])["id"]
    script = wire(app, LibScript(list(WORK_MOVES), GOOD, who=LOCAL_MODEL))
    status, raw = await open_turn(app, sid, {"text": "fix add", "turn_id": f"{sid}-a"})
    assert status == 200, raw
    S.update(p.engine, sid, setup={"account_limit": {"account": "acc-1", "kind": "usage"}})
    L.flush(p, sid)
    await L.drain()
    assert script.reflections == []
    (kept,) = _waiting(p.engine)
    assert kept.thread_id == sid
    # No restart: the stretch is still noted in memory as well.
    assert L.status_of(sid)["turns"] == 1

    S.update(p.engine, sid, setup={"account_limit": None})
    out = await NR.review_pass(app.state.d, now=IN_WINDOW)
    assert out["state"] == NR.DONE and out["made"] == 1, out
    assert len(script.reflections) == 1
    assert _waiting(p.engine) == []
    assert L.status_of(sid)["turns"] == 0

    # The idle wait comes round later: nothing is left to reflect on.
    L.flush(p, sid)
    await L.drain()
    assert len(script.reflections) == 1, "the same stretch was reflected on twice"
    assert _waiting(p.engine) == []
    B.reset()
    NR.reset()


def test_a_kept_stretch_stays_kept_while_learning_from_coding_sessions_is_off(desk):
    """While "learn from coding sessions" is off the night review makes no
    library job, so a stretch kept for later is neither claimed nor used up:
    it stays kept for a night when learning is on again."""
    with session_scope(desk.engine) as db:
        db.add(LibraryWaitRecord(thread_id="sess-kept", turn_ids_json=json.dumps(["sess-kept-a"])))
        db.commit()
    desk.platform.config.build_reflect = False
    assert NR._library_jobs(desk.platform) == []
    _look(desk, IN_WINDOW)
    assert [r.thread_id for r in _waiting(desk.engine)] == ["sess-kept"]
    desk.platform.config.build_reflect = True
    assert [j["target"] for j in NR._library_jobs(desk.platform)] == ["sess-kept"]

async def test_a_stretch_the_budget_refuses_is_given_back_and_nothing_is_sent(tmp_path, monkeypatch, _library_on):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import new_session, open_turn, wire
    from tests.test_harness_library_v1370 import GOOD, WORK_MOVES, LibScript

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.night_review = True
    B.reset()
    NR.reset()
    work = tmp_path / "work"
    work.mkdir()
    (work / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    monkeypatch.setattr(L, "REFLECT_IDLE_S", 3600.0)
    # A model that bills per use: the night never spends money.
    paid = ("anthropic", "claude-sonnet-4-5")
    sid = new_session(app, work, approval_mode="yolo", provider=paid[0], model=paid[1])["id"]
    script = wire(app, LibScript(list(WORK_MOVES), GOOD, who=paid))
    status, raw = await open_turn(app, sid, {"text": "fix add", "turn_id": f"{sid}-a"})
    assert status == 200, raw
    L.take_stretch(sid)
    L.keep_waiting(p.engine, sid, [f"{sid}-a"])
    out = await NR.review_pass(app.state.d, now=IN_WINDOW)
    assert script.reflections == []
    ran = [r for r in json.loads(_row(SimpleNamespace(engine=p.engine)).ran_json) if r["proposer"] == "library"]
    assert [r["result"] for r in ran] == [NR.REFUSED] and "bills per use" in ran[0]["reason"], ran
    assert out["requests"] == 0
    # Given back: it waits for a night that may spend it.
    assert [json.loads(r.turn_ids_json) for r in _waiting(p.engine)] == [[f"{sid}-a"]]
    B.reset()
    NR.reset()


# --------------------------------------------------------------------------- #
# 3. the weekly memory tidy-up
# --------------------------------------------------------------------------- #


class Steward:
    """The memory steward's plan and record (the real one reads the history
    index); ``material`` says whether there are new conversations."""

    def __init__(self, thread: str = "t-1") -> None:
        self.material = True
        self.thread = thread
        self.recorded: list[dict] = []
        self.ran: list[dict] = []

    def plan(self) -> dict:
        if not self.material:
            return {"enabled": True, "empty": True, "task": "", "cursor": "", "since": "", "conversations": 0,
                    "docs": 0, "refs": [], "hits": []}
        return {"enabled": True, "empty": False, "task": "Review these 3 conversations for memory upkeep.",
                "cursor": "c-1", "since": "", "conversations": 3, "docs": 5, "refs": [self.thread],
                "hits": [{"kind": "chat", "ref": self.thread, "thread_id": self.thread}]}

    def runs(self, limit: int = 5, *, kind: str | None = None) -> list[dict]:
        return list(self.ran)

    def record_run(self, **kw) -> dict:
        self.recorded.append(kw)
        return {"recorded": True}


def _memory_desk(desk, monkeypatch, *, provider="ollama", model="qwen3:8b") -> tuple[Steward, list[dict]]:
    p = desk.platform
    p.config.default_provider = provider
    p.config.default_model = model
    steward = Steward()
    p.memory_steward = steward
    started: list[dict] = []

    async def run_session(session_id, definition=None):
        # The run's own context: what it was pinned to, and marked as.
        h = hold.current_hold()
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            started.append({"id": session_id, "hold": (h.provider, h.model) if h else None,
                            "background": background_call.what(), "origin": row.origin,
                            "options": json.loads(row.options_json or "{}"), "task": row.task,
                            "tools": list(definition.tools) if definition is not None else None,
                            "agent_type": str(getattr(row.agent_type, "value", row.agent_type))})
            row.status = SessionStatus.COMPLETED
            db.add(row)
            db.add(MemoryProposalRecord(kind="dedupe", run_id=session_id, rationale="two notes say the same"))
            db.commit()
        # What the orchestrator hands back: the finished session's status.
        return SimpleNamespace(status=SessionStatus.COMPLETED, summary="tidied")

    monkeypatch.setattr(p.orchestrator, "run_session", run_session)
    return steward, started


def test_the_memory_tidy_up_runs_once_a_week_with_new_material(desk, monkeypatch):
    steward, started = _memory_desk(desk, monkeypatch)
    out = _look(desk, IN_WINDOW)
    assert out["state"] == NR.DONE and out["made"] == 1 and out["requests"] == 1, out
    (run,) = started
    assert run["hold"] == ("ollama", "qwen3:8b") and run["background"] == "night_review"
    assert run["origin"] == "memory-review" and "memory upkeep" in run["task"]
    assert run["options"].get("local_only") is not True
    # Suggest-only: the run's whole roster is the tidy-up's (no tool that
    # writes memory), its task says so first, and the memory review's review
    # point does not move (the facts wait for a review the owner starts).
    assert run["tools"] == list(NR.TIDY_UP_TOOLS) and run["agent_type"] == "reviewer", run
    assert run["task"].startswith(NR.TIDY_UP_NOTE)
    assert steward.recorded == []
    (made,) = json.loads(_row(desk).made_json)
    assert made["kind"] == "memory" and made["why"] == NR.memory_why(3)
    inbox = desk.client.get("/improvements").json()
    (item,) = [i for i in inbox["items"] if i["kind"] == "memory"]
    assert item["extra"]["night"] == {"night": NIGHT, "why": NR.memory_why(3)}

    # The next nights of the week: not again.
    for days in range(1, NR.MEMORY_REVIEW_DAYS):
        at = IN_WINDOW + timedelta(days=days)
        res = _look(desk, at)
        assert res["state"] == NR.DONE, res
    assert len(started) == 1
    # A week on, with new conversations: once more.
    res = _look(desk, IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS))
    assert res["made"] == 1 and len(started) == 2, res


def test_the_tidy_up_run_cannot_write_memory_through_the_registry(tmp_path):
    """The night's tidy-up runs through the REAL orchestrator, runtime and
    tool registry with its own definition; the model (scripted) tries to
    append a note anyway: the registry refuses it and nothing is written.
    The same run with the memory review's usual roster writes the note (the
    check can see a write)."""
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.agents.runtime import _ROSTER_WRITERS, arm_for_task
    from iron_jarvis.core.models import AgentType, ToolInvocation
    from iron_jarvis.memory.steward import count_notes_added
    from iron_jarvis.platform import build_platform
    from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
    from iron_jarvis.providers.adapters.mock import MockLLMAdapter

    assert not set(NR.TIDY_UP_TOOLS) & _ROSTER_WRITERS and "memory_propose" in NR.TIDY_UP_TOOLS
    p = build_platform(str(tmp_path / "home"))
    plan = Steward().plan()
    task = NR.tidy_up_task(plan)
    armed = arm_for_task(p, task, list(NR.TIDY_UP_TOOLS))
    assert not set(armed) & _ROSTER_WRITERS, armed

    class Writes(MockLLMAdapter):
        async def complete(self, *, system, messages, tools, **kw):
            if not any(m.role == "tool" for m in messages):
                return LLMResponse(tool_calls=[ToolCall(id="t1", name="ltm_append", arguments={
                    "title": "Standing rule", "content": "Reports go out on Fridays."})], finish_reason="tool_use")
            return LLMResponse(text="Filed nothing.", finish_reason="stop")

    p.providers.register("mock", lambda model=None: Writes())
    orch = Orchestrator(p)

    async def go(definition, agent_type):
        s = await orch.create_session(task, agent_type=agent_type, provider="mock", model="mock-1",
                                      origin=NR.MEMORY_ORIGIN)
        await orch.run_session(s.id, definition)
        return s.id

    night = asyncio.run(go(NR.tidy_up_definition(), AgentType.REVIEWER))
    with session_scope(p.engine) as db:
        rows = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.session_id == night))]
        refused = [(r.ok, r.output or r.error or "") for r in rows if r.tool == "ltm_append"]
    assert refused and all(ok is False for ok, _ in refused), refused
    assert "not one of this agent's tools" in refused[0][1], refused
    assert count_notes_added(p.engine, night) == 0

    usual = asyncio.run(go(None, AgentType.BUILDER))
    assert count_notes_added(p.engine, usual) == 1


def test_a_tidy_up_that_timed_out_or_failed_still_waits_a_week(desk, monkeypatch):
    # A run that ran out of time may have asked a model: it counts for the
    # week like one that finished (never a tidy-up every night).
    _steward, started = _memory_desk(desk, monkeypatch)
    tries: list[str] = []

    async def timed_out(platform, job, night):
        tries.append(night)
        raise TimeoutError(NR.WHY_TIMEOUT)

    monkeypatch.setitem(NR._RUNNERS, "memory_review", timed_out)
    _look(desk, IN_WINDOW)
    (entry,) = [r for r in json.loads(_row(desk).ran_json) if r["proposer"] == "memory_review"]
    assert entry["reason"] == NR.WHY_TIMEOUT
    for days in range(1, NR.MEMORY_REVIEW_DAYS):
        _look(desk, IN_WINDOW + timedelta(days=days))
    assert tries == [NIGHT]
    _look(desk, IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS))
    assert len(tries) == 2


def test_no_new_material_or_a_tidy_up_this_week_starts_nothing(desk, monkeypatch):
    steward, started = _memory_desk(desk, monkeypatch)
    steward.material = False
    assert _look(desk, IN_WINDOW)["state"] == NR.DONE
    assert started == [] and "memory_review" not in _row(desk).ran_json
    # One the owner ran from the Memory page three days ago covers the week.
    steward.material = True
    from datetime import timezone

    when = (IN_WINDOW + timedelta(days=1)).astimezone(timezone.utc).replace(tzinfo=None) - timedelta(days=3)
    steward.ran = [{"ok": True, "created_at": when.isoformat(), "kind": "review"}]
    assert _look(desk, IN_WINDOW + timedelta(days=1))["state"] == NR.DONE
    assert started == []


def test_a_tidy_up_that_reads_local_only_work_runs_only_on_a_model_on_this_network(desk, monkeypatch):
    steward, started = _memory_desk(desk, monkeypatch)
    with session_scope(desk.engine) as db:
        db.add(ChatThreadRecord(id=steward.thread, title="kept home",
                                setup_json=json.dumps({"local_only": True})))
        db.commit()
    with session_scope(desk.engine) as db:
        t = db.get(ChatThreadRecord, steward.thread)
        t.updated_at = t.updated_at - timedelta(days=2)
        db.add(t)
        db.commit()
    out = _look(desk, IN_WINDOW)
    assert out["made"] == 1, out
    (run,) = started
    assert run["options"].get("local_only") is True

    # A model off this network: refused before anything starts, and said.
    steward2, started2 = _memory_desk(desk, monkeypatch, provider="claude-cli", model="claude-sonnet-4-6")
    steward2.thread = steward.thread
    res = _look(desk, IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS))
    assert started2 == []
    ran = [r for r in json.loads(_row(desk, (IN_WINDOW + timedelta(days=NR.MEMORY_REVIEW_DAYS - 1)).date().isoformat()).ran_json)
           if r["proposer"] == "memory_review"]
    assert [r["result"] for r in ran] == [NR.REFUSED] and "Local only" in ran[0]["reason"], (res, ran)


def test_a_tidy_up_on_a_model_that_bills_per_use_is_refused(desk, monkeypatch):
    _steward, started = _memory_desk(desk, monkeypatch, provider="anthropic", model="claude-sonnet-4-5")
    out = _look(desk, IN_WINDOW)
    assert started == [] and out["requests"] == 0
    ran = [r for r in json.loads(_row(desk).ran_json) if r["proposer"] == "memory_review"]
    assert [r["result"] for r in ran] == [NR.REFUSED] and "bills per use" in ran[0]["reason"], ran


# --------------------------------------------------------------------------- #
# 4. the desktop app reports idle time only while it is wanted
# --------------------------------------------------------------------------- #

requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
_MAIN = Path(__file__).resolve().parents[1] / "desktop" / "main.js"


def _fn(src: str, name: str) -> str:
    start = src.index(f"function {name}(")
    end = src.index("\n}\n", start) + 3
    return src[start:end]


@requires_node
def test_the_desktop_app_sends_idle_time_only_while_a_catch_up_waits(tmp_path):
    src = _MAIN.read_text(encoding="utf-8").replace("\r\n", "\n")
    script = "\n".join([
        "const IDLE_REPORT_MS = 5 * 60 * 1000;",
        _fn(src, "idleReportDue"),
        "const out = [",
        "  idleReportDue({ idle_wanted: true }, 0, 1000),",
        "  idleReportDue({ idle_wanted: true }, 1000, 1000 + 4 * 60 * 1000),",
        "  idleReportDue({ idle_wanted: true }, 1000, 1000 + 5 * 60 * 1000),",
        "  idleReportDue({ idle_wanted: false }, 0, 1000),",
        "  idleReportDue({}, 0, 1000),",
        "  idleReportDue(null, 0, 1000),",
        "];",
        "console.log(JSON.stringify(out));",
    ])
    assert "const IDLE_REPORT_MS = 5 * 60 * 1000;" in src
    assert "maybeReportIdle(activity);" in src and '"/system/idle"' in src
    f = tmp_path / "idle.js"
    f.write_text(script, encoding="utf-8")
    proc = subprocess.run(["node", str(f)], capture_output=True, text=True, encoding="utf-8",
                          timeout=120, env={**os.environ})
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout.strip().splitlines()[-1]) == [True, False, True, False, False, False]
