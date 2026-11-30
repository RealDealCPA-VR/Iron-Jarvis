"""Next leaps 38-a: a schedule paused "until" a date turns back on by itself.

"Pause the Monday one until January" from the side chat on Schedules makes ONE
change card (``schedule_update`` with ``enabled: false`` and ``resume_at``).
Pinned here, on the real ``Scheduler`` and the real record tool:

* the scheduler stores the date and arms ONE one-time job for it; the job
  turns the schedule back on and clears the date;
* a start AFTER the date passed (the app was closed) turns it on at once; a
  start before it re-arms the job;
* turning it on or off by hand, or removing it, ends the "until";
* the card says "Paused until 1 January 2027", and its Undo restores BOTH
  fields (on again, no date, no job).

No sleeps: the clock is passed in (``resume_due(now=...)``) and the job's own
function is called, as APScheduler would at its time.
"""

from __future__ import annotations

import iron_jarvis.scheduling.models  # noqa: F401 — register the table

import asyncio
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.scheduling.service import Scheduler, resume_job_id
from iron_jarvis.settings import records as R
from iron_jarvis.tools.base import ToolContext

MONDAY = "0 9 * * 1"


def _sched(tmp_path) -> Scheduler:
    engine = make_engine(tmp_path / "sched.db")
    init_db(engine)
    return Scheduler(engine, lambda t: None)


def _next_year() -> int:
    return datetime.now().year + 1


@pytest.fixture
def sched(tmp_path):
    s = _sched(tmp_path)
    s.add_task("Monday backup", MONDAY, kind="event", payload={"type": "x"})
    s.add_task("Friday prices", "0 9 * * 5", kind="event", payload={"type": "y"})
    s.start()
    yield s
    s.shutdown()


def test_a_pause_until_a_date_stores_it_and_arms_one_job_that_turns_it_back_on(sched):
    when = f"{_next_year()}-01-01"
    rec = sched.update_task("Monday backup", enabled=False, resume_at=when)
    assert rec.enabled is False
    assert rec.resume_at == datetime(_next_year(), 1, 1)
    job = sched.scheduler.get_job(resume_job_id("Monday backup"))
    assert job is not None, "no job turns it back on"
    assert job.next_run_time.replace(tzinfo=None) == datetime(_next_year(), 1, 1)
    # The schedule's own job is gone while paused.
    assert sched.scheduler.get_job("Monday backup") is None
    # Its time comes: APScheduler calls the job's function.
    job.func(*job.args)
    back = sched.get("Monday backup")
    assert back.enabled is True and back.resume_at is None
    assert back.next_run is not None
    assert sched.scheduler.get_job("Monday backup") is not None, "it fires again"
    # The other schedule was never touched.
    assert sched.get("Friday prices").enabled is True


def test_a_pause_until_with_enabled_left_out_still_pauses(sched):
    rec = sched.update_task("Monday backup", resume_at=f"{_next_year()}-03-01")
    assert rec.enabled is False and rec.resume_at is not None


def test_resume_at_with_enabled_true_is_refused_and_changes_nothing(sched):
    with pytest.raises(ValueError):
        sched.update_task("Monday backup", enabled=True, resume_at=f"{_next_year()}-01-01")
    rec = sched.get("Monday backup")
    assert rec.enabled is True and rec.resume_at is None


def test_a_start_after_the_date_passed_turns_it_on_at_once(tmp_path):
    s = _sched(tmp_path)
    s.add_task("Monday backup", MONDAY, kind="event", payload={"type": "x"})
    s.update_task("Monday backup", enabled=False, resume_at=f"{_next_year()}-01-01")
    # The app was closed past the date: the next start reads the clock.
    later = datetime(_next_year(), 1, 2)
    assert s.resume_due(now=later) == ["Monday backup"]
    rec = s.get("Monday backup")
    assert rec.enabled is True and rec.resume_at is None


def test_a_start_before_the_date_keeps_it_paused_and_re_arms_the_job(tmp_path):
    s = _sched(tmp_path)
    s.add_task("Monday backup", MONDAY, kind="event", payload={"type": "x"})
    s.update_task("Monday backup", enabled=False, resume_at=f"{_next_year()}-01-01")
    assert s.scheduler.get_job(resume_job_id("Monday backup")) is None  # not running yet
    s.start()
    try:
        assert s.get("Monday backup").enabled is False
        assert s.scheduler.get_job(resume_job_id("Monday backup")) is not None
    finally:
        s.shutdown()


def test_start_itself_turns_on_a_schedule_whose_date_passed(tmp_path):
    s = _sched(tmp_path)
    s.add_task("Monday backup", MONDAY, kind="event", payload={"type": "x"})
    # A date already gone (written as an older app would have left it).
    s.update_task("Monday backup", enabled=False, resume_at="2000-01-01")
    s.start()
    try:
        rec = s.get("Monday backup")
        assert rec.enabled is True and rec.resume_at is None
        assert s.scheduler.get_job("Monday backup") is not None
        assert s.scheduler.get_job(resume_job_id("Monday backup")) is None
    finally:
        s.shutdown()


@pytest.mark.parametrize("how", ["resume", "pause", "remove"])
def test_a_change_by_hand_ends_the_until(sched, how):
    sched.update_task("Monday backup", enabled=False, resume_at=f"{_next_year()}-01-01")
    if how == "resume":
        sched.update_task("Monday backup", enabled=True)
    elif how == "pause":
        sched.enable("Monday backup", False)
    else:
        sched.remove("Monday backup")
    assert sched.scheduler.get_job(resume_job_id("Monday backup")) is None
    rec = sched.get("Monday backup")
    if rec is not None:
        assert rec.resume_at is None


def test_a_timing_change_keeps_the_until(sched):
    sched.update_task("Monday backup", enabled=False, resume_at=f"{_next_year()}-01-01")
    sched.update_task("Monday backup", cron="0 10 * * 1")
    rec = sched.get("Monday backup")
    assert rec.enabled is False and rec.resume_at == datetime(_next_year(), 1, 1)
    assert sched.scheduler.get_job(resume_job_id("Monday backup")) is not None


# --------------------------------------------------------------------------- #
# The record tool: the card's words and its Undo.
# --------------------------------------------------------------------------- #


def _ctx() -> ToolContext:
    return ToolContext(
        session_id="chat", agent_run_id="", workspace=".", config=None, event_bus=None, engine=None
    )


def test_the_card_says_paused_until_and_the_undo_restores_both_fields(sched):
    platform = SimpleNamespace(scheduler=sched)
    tool = R.ScheduleUpdateTool(platform)
    args = {"name": "Monday backup", "enabled": False, "resume_at": f"{_next_year()}-01-01"}
    undo = asyncio.run(tool.capture_undo(args, _ctx()))
    assert undo is not None
    res = asyncio.run(tool.execute(args, _ctx()))
    assert res.ok, res.error
    card = res.data["record_change"]
    assert card["title"] == f"Paused until 1 January {_next_year()}"
    assert f"paused until 1 January {_next_year()}" in card["new"]
    assert card["key"] == "schedule.Monday backup"
    rec = sched.get("Monday backup")
    assert rec.enabled is False and rec.resume_at is not None
    # Undo: the journal's snapshot, through the one restore door.
    desc = json.loads(undo["pre_inline"])
    assert desc["prior"]["resume_at"] is None and desc["prior"]["enabled"] is True
    R.restore(platform, desc)
    back = sched.get("Monday backup")
    assert back.enabled is True and back.resume_at is None
    assert sched.scheduler.get_job(resume_job_id("Monday backup")) is None


def test_undo_of_a_later_change_puts_the_until_back(sched):
    platform = SimpleNamespace(scheduler=sched)
    sched.update_task("Monday backup", enabled=False, resume_at=f"{_next_year()}-01-01")
    tool = R.ScheduleUpdateTool(platform)
    args = {"name": "Monday backup", "enabled": True}
    undo = asyncio.run(tool.capture_undo(args, _ctx()))
    assert asyncio.run(tool.execute(args, _ctx())).ok
    assert sched.get("Monday backup").resume_at is None
    R.restore(platform, json.loads(undo["pre_inline"]))
    rec = sched.get("Monday backup")
    assert rec.enabled is False and rec.resume_at == datetime(_next_year(), 1, 1)
    assert sched.scheduler.get_job(resume_job_id("Monday backup")) is not None


@pytest.mark.parametrize(
    "bad",
    ["2000-01-01", "next january", "", f"{datetime.now().year + 1}-13-01"],
)
def test_the_tool_refuses_a_date_that_passed_or_is_not_a_date(sched, bad):
    tool = R.ScheduleUpdateTool(SimpleNamespace(scheduler=sched))
    res = asyncio.run(tool.execute({"name": "Monday backup", "enabled": False, "resume_at": bad}, _ctx()))
    assert not res.ok
    rec = sched.get("Monday backup")
    assert rec.enabled is True and rec.resume_at is None, "a refused call changed the schedule"


def test_the_tool_refuses_resume_at_with_enabled_true(sched):
    tool = R.ScheduleUpdateTool(SimpleNamespace(scheduler=sched))
    res = asyncio.run(
        tool.execute({"name": "Monday backup", "enabled": True, "resume_at": f"{_next_year()}-01-01"}, _ctx())
    )
    assert not res.ok
    assert sched.get("Monday backup").resume_at is None


def test_the_schema_offers_resume_at():
    props = R.ScheduleUpdateTool.input_schema["properties"]
    assert props["resume_at"]["type"] == "string"
    assert "resume_at" in R.ScheduleUpdateTool.description


def test_a_card_for_a_date_without_a_time_reads_the_day():
    assert R.until_words(datetime(2027, 1, 1)) == "1 January 2027"
    assert R.until_words(datetime(2027, 3, 9, 8, 30)) == "9 March 2027"


def test_the_one_date_is_read_in_the_schedules_own_words(sched):
    sched.update_task("Monday backup", enabled=False, resume_at=f"{_next_year()}-01-01")
    snap = R.snap_schedule(SimpleNamespace(scheduler=sched), "Monday backup")
    assert R._describe_schedule(snap).endswith(f"(paused until 1 January {_next_year()})")
    plain = dict(snap, resume_at=None)
    assert R._describe_schedule(plain).endswith("(paused)")


def test_now_is_read_from_the_clock_passed_in(tmp_path):
    s = _sched(tmp_path)
    s.add_task("Monday backup", MONDAY, kind="event", payload={"type": "x"})
    s.update_task("Monday backup", enabled=False, resume_at=f"{_next_year()}-01-01")
    before = datetime(_next_year(), 1, 1) - timedelta(minutes=1)
    assert s.resume_due(now=before) == []
    assert s.get("Monday backup").enabled is False
