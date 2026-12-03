"""Next leaps 40-b review 5: a record's Undo never reads the APP'S OWN step as
a change made since, and never says a thing went back when nothing was
written.

Round 4 found Send test read as a change made since; round 5 found the
scheduler's own resume. So every place the app itself writes a field the
Undo compares (``settings/records._LEFT_FIELDS`` / ``_LEFT_WHOLE``), with no
person acting, is told apart here, through the real daemon (``create_app``),
the real stream lane with a scripted model (never the demo), the pages' own
routes and the one Undo (``perform_undo`` / ``POST /changes/undo``):

* a reply's pause "until" a day that ended by itself (``scheduler._resume``):
  Undo all AND the single Undo say it was already as it was before, write
  nothing, and never say "changed again since"; the row reads undone;
* a field set back by hand to what it was before is no change the Undo would
  lose: a record that holds it all is "already as it was before", and one
  whose other field is still as the reply left it goes back;
* a schedule that was OFF and a reply turned on from a day: once that day
  came the scheduler's own turn-on is the change's own doing (the Undo turns
  it off again), while the person's Resume before that day is still named;
* a one-time schedule a reply made, turned off by the start-up catch-up once
  its time passed, still goes; turned off by the person before its time it
  is named;
* a goal from chat that paused itself at the budget a reply gave it: the
  Undo puts the budget back; one that finished by its own check since is
  named in true words ("moved on by itself"), never "changed again since";
* a workflow renamed on its page is "no longer there by that name (renamed
  or removed since)", never "removed since" (note 2);
* a change whose Undo is refused for good (what it made was removed since)
  reads as can't be undone from then on, with why, and Undo all no longer
  lists it as going back (note 3).

The person's own edit on the Schedules page is still refused by name:
``tests/test_leap40b_record_changed_since.py`` keeps that pin.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

from iron_jarvis.settings import records as R
from iron_jarvis.workflows.store import WorkflowStore
from tests.test_leap40b_turn_changes import THREAD, _app, _changes, _rows, _Scripted, _stream_done

SCHEDULE = "Monday report"
OTHER = "Friday digest"
CHANGED_AGAIN = "changed again since"


def _reply(app, turn: str, calls: list[tuple[str, dict]], tools: list[str], words: str = "do it") -> dict:
    """One chat reply through the REAL stream lane, with its own turn."""
    model = _Scripted(calls)
    app.state.platform.providers.get = lambda prov, m=None, _m=model: _m
    body = {
        "messages": [{"role": "user", "content": words}],
        "auto_tools": True,
        "approval_mode": "approve_for_me",
        "tools": tools,
        "turn_id": turn,
        "thread_id": THREAD,
    }
    out = _stream_done(TestClient(app), body)
    assert out["tools_used"] == [c[0] for c in calls], out["tools_used"]
    return out


def _record_rows(client: TestClient, turn: str) -> list[dict]:
    return [r for r in _rows(_changes(client, turn)) if r["kind"] == "record"]


def _undo_all(client: TestClient, ids: list[str]) -> dict:
    r = client.post("/changes/undo", json={"action_ids": ids})
    assert r.status_code == 200, r.text
    return r.json()


def _ahead(days: int = 10) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _clock_at(monkeypatch, when: datetime) -> None:
    """The clock the Undo reads a schedule's day and time by (injected)."""
    monkeypatch.setattr(R, "_wall_now", lambda platform: when)


def _sched(p, name: str = SCHEDULE):
    return p.scheduler.get(name)


# --------------------------------------------------------------------------- #
# The finding: a pause that ended by itself.
# --------------------------------------------------------------------------- #


def test_a_pause_that_ended_by_itself_is_already_as_before_in_undo_all_and_the_single_undo(tmp_path):
    app, p, _ws = _app(tmp_path)
    for name in (SCHEDULE, OTHER):
        p.scheduler.add_task(name, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    until = _ahead()
    _reply(app, "turn-until", [("schedule_update", {"name": SCHEDULE, "resume_at": until}),
                               ("schedule_update", {"name": OTHER, "resume_at": until})],
           ["schedule_update"], words="pause both until the 10th")
    for name in (SCHEDULE, OTHER):
        assert _sched(p, name).enabled is False and _sched(p, name).resume_at is not None
    client = TestClient(app)
    rows = {r["target"]: r for r in _record_rows(client, "turn-until")}
    assert len(rows) == 2 and all(r["state"] == "can" for r in rows.values()), rows

    # The day comes: the scheduler's own step turns both back on.
    for name in (SCHEDULE, OTHER):
        assert p.scheduler._resume(name) is True
        assert _sched(p, name).enabled is True and _sched(p, name).resume_at is None

    (one,) = [r for t, r in rows.items() if SCHEDULE in t]
    (two,) = [r for t, r in rows.items() if OTHER in t]
    # Undo all: nothing written, said in true words, never "changed again since".
    body = _undo_all(client, [one["id"]])
    assert body["skipped"] == [] and [x["id"] for x in body["reverted"]] == [one["id"]], body
    assert body["reverted"][0].get("already") is True, body
    assert "Already as it was before, so nothing needed writing:" in body["words"], body["words"]
    assert SCHEDULE in body["words"] and "put back" not in body["words"], body["words"]
    assert CHANGED_AGAIN not in json.dumps(body), body
    # The single Undo: 200, the same truth, never a 409.
    r = client.post(f"/undo/{two['id']}")
    assert r.status_code == 200, r.text
    assert R.ALREADY_WORDS in r.json()["output"] and r.json()["already"] is True, r.json()
    for name in (SCHEDULE, OTHER):
        rec = _sched(p, name)
        assert rec.enabled is True and rec.resume_at is None, "left exactly as it was"
    # The line under the reply no longer offers them.
    states = {r["id"]: r["state"] for r in _record_rows(client, "turn-until")}
    assert states == {one["id"]: "undone", two["id"]: "undone"}, states


def test_a_schedule_set_back_by_hand_is_already_as_before_never_changed_since(tmp_path):
    """The same truth written the other everyday way: the person set the
    reply's change back by hand on the Schedules page."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-back", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], ["schedule_update"])
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-back")
    assert client.patch(f"/schedules/{SCHEDULE}", json={"cron": "0 9 * * 1"}).status_code == 200
    body = _undo_all(client, [row["id"]])
    assert body["skipped"] == [] and body["reverted"][0].get("already") is True, body
    assert CHANGED_AGAIN not in body["words"] and "Already as it was before" in body["words"], body["words"]
    assert _sched(p).cron == "0 9 * * 1"


def test_one_field_set_back_by_hand_still_lets_the_other_go_back(tmp_path):
    """A field set back to what it was before is no change the Undo would
    lose (writing it back changes nothing); the reply's other change still
    goes back."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-two-fields", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1", "enabled": False})],
           ["schedule_update"], words="move it and pause it")
    assert _sched(p).cron == "0 10 * * 1" and _sched(p).enabled is False
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-two-fields")
    # The person turns it back on by hand: that field is now as it was before.
    assert client.patch(f"/schedules/{SCHEDULE}", json={"enabled": True}).status_code == 200
    body = _undo_all(client, [row["id"]])
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    assert not body["reverted"][0].get("already"), body
    assert body["words"] == "1 record put back.", body["words"]
    rec = _sched(p)
    assert rec.cron == "0 9 * * 1" and rec.enabled is True, "the reply's move went back; nothing was lost"


def test_a_pause_with_another_edit_still_goes_back_after_it_ended_by_itself(tmp_path):
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-both", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1", "resume_at": _ahead()})],
           ["schedule_update"], words="move it to ten and pause it until the 10th")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-both")
    assert p.scheduler._resume(SCHEDULE) is True
    body = _undo_all(client, [row["id"]])
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    assert CHANGED_AGAIN not in json.dumps(body), body
    rec = _sched(p)
    assert rec.cron == "0 9 * * 1" and rec.enabled is True and rec.resume_at is None


# --------------------------------------------------------------------------- #
# A schedule that was off, turned on from a day.
# --------------------------------------------------------------------------- #


def _off_then_on_from_a_day(app, p, turn: str) -> tuple[TestClient, dict, str]:
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"}, enabled=False)
    until = _ahead()
    _reply(app, turn, [("schedule_update", {"name": SCHEDULE, "resume_at": until})], ["schedule_update"],
           words="turn the Monday report back on from the 10th")
    rec = _sched(p)
    assert rec.enabled is False and rec.resume_at is not None
    client = TestClient(app)
    (row,) = _record_rows(client, turn)
    return client, row, until


def test_once_its_day_came_the_schedules_own_turn_on_is_the_changes_doing(tmp_path, monkeypatch):
    app, p, _ws = _app(tmp_path)
    client, row, until = _off_then_on_from_a_day(app, p, "turn-on-day")
    _clock_at(monkeypatch, datetime.fromisoformat(until) + timedelta(hours=1))
    assert p.scheduler._resume(SCHEDULE) is True  # the scheduler's own step, at that day
    body = _undo_all(client, [row["id"]])
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    rec = _sched(p)
    assert rec.enabled is False and rec.resume_at is None, "off again, as it was before the reply"


def test_the_persons_resume_before_that_day_is_still_named(tmp_path):
    app, p, _ws = _app(tmp_path)
    client, row, _until = _off_then_on_from_a_day(app, p, "turn-early")
    # Before the day: the person turns it on by hand (the real clock).
    assert client.patch(f"/schedules/{SCHEDULE}", json={"enabled": True}).status_code == 200
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and CHANGED_AGAIN in body["skipped"][0]["reason"], body
    assert _sched(p).enabled is True, "left as the person set it"


# --------------------------------------------------------------------------- #
# A one-time schedule the start-up catch-up turned off.
# --------------------------------------------------------------------------- #


def _one_time(app, p, turn: str) -> tuple[TestClient, dict, str]:
    run_at = f"{_ahead(1)}T09:00:00"
    _reply(app, turn, [("schedule_create", {"name": "Launch note", "run_at": run_at, "task": "write the launch note"})],
           ["schedule_create"], words="remind me tomorrow at nine")
    assert _sched(p, "Launch note").enabled is True
    client = TestClient(app)
    (row,) = _record_rows(client, turn)
    return client, row, run_at


def test_a_one_time_schedule_the_start_up_turned_off_after_its_time_still_goes(tmp_path, monkeypatch):
    app, p, _ws = _app(tmp_path)
    client, row, run_at = _one_time(app, p, "turn-once")
    _clock_at(monkeypatch, datetime.fromisoformat(run_at) + timedelta(hours=2))
    p.scheduler._finish_catch_up("Launch note")  # what a start-up after its time does
    assert _sched(p, "Launch note").enabled is False
    body = _undo_all(client, [row["id"]])
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    assert _sched(p, "Launch note") is None, "the schedule the reply made is removed"


def test_a_one_time_schedule_the_person_turned_off_before_its_time_is_named(tmp_path):
    app, p, _ws = _app(tmp_path)
    client, row, _run_at = _one_time(app, p, "turn-once-off")
    assert client.patch("/schedules/Launch note", json={"enabled": False}).status_code == 200
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and CHANGED_AGAIN in body["skipped"][0]["reason"], body
    assert _sched(p, "Launch note") is not None, "the person's schedule is never removed"


# --------------------------------------------------------------------------- #
# A goal from chat the goal engine moved on.
# --------------------------------------------------------------------------- #


def _goal(p, **kw):
    return asyncio.run(p.goal_engine.create_goal(
        name="quotes", contract_text="Get every supplier quote in.", schedule="0 9 * * *",
        origin="chat", **{"budget": {"max_dollars": 5}, **kw},
    ))


def test_a_goal_that_paused_itself_at_the_budget_a_reply_gave_it_still_goes_back(tmp_path):
    app, p, _ws = _app(tmp_path)
    goal = _goal(p)
    store = p.goal_engine.store
    store.add_spend(goal.id, dollars=5.0, iterations=1, session_id="s0")
    assert store.pause_for_budget(goal.id)[1] is True
    _reply(app, "turn-budget", [("goal_update", {"goal": goal.id, "budget": 12})], ["goal_update"],
           words="give my quotes goal more budget")
    after = store.get(goal.id)
    assert after.state == "active" and after.decoded_budget() == {"max_dollars": 12.0}
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-budget")
    store.add_spend(goal.id, dollars=7.0, iterations=1, session_id="s1")
    assert store.pause_for_budget(goal.id)[1] is True  # the goal engine's own step
    body = _undo_all(client, [row["id"]])
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    back = store.get(goal.id)
    assert back.decoded_budget() == {"max_dollars": 5} and back.paused_for_budget(), "the budget went back"


def test_a_goal_that_finished_by_its_own_check_since_is_named_in_true_words(tmp_path):
    app, p, _ws = _app(tmp_path)
    goal = _goal(p, verifier={"kind": "checks", "checks": [{"files": ["quotes.txt"]}]})
    store = p.goal_engine.store
    _reply(app, "turn-more", [("goal_update", {"goal": goal.id, "budget": 12})], ["goal_update"],
           words="give my quotes goal more budget")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-more")
    store.transition(goal.id, "satisfied")  # what its own check does when it passes
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [], body
    (skip,) = body["skipped"]
    assert skip["reason"] == (
        "it moved on by itself since (it finished: its own check found it done), and putting it back would undo that"
    ), skip
    assert CHANGED_AGAIN not in json.dumps(body), body
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409 and "moved on by itself since" in r.json()["detail"], r.text
    assert "changed since" not in r.json()["detail"], r.text
    assert store.get(goal.id).state == "satisfied", "a finished goal is never brought back to work"


# --------------------------------------------------------------------------- #
# Note 2: a workflow renamed on its page.
# --------------------------------------------------------------------------- #


def test_a_workflow_renamed_on_its_page_is_never_said_to_be_removed(tmp_path):
    app, p, _ws = _app(tmp_path)
    store = WorkflowStore(p.engine)
    store.save("Weekly tidy", [{"type": "noop"}], "first words")
    _reply(app, "turn-wf-name", [("workflow_update", {"name": "Weekly tidy", "description": "second words"})],
           ["workflow_update"], words="re-describe my workflow")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-wf-name")
    r = client.patch("/workflows/Weekly tidy", json={"new_name": "Weekly tidy two"})
    assert r.status_code == 200, r.text
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [], body
    (skip,) = body["skipped"]
    assert skip["reason"] == (
        "it is no longer there by that name (renamed or removed since), and this Undo would make it again"
    ), skip
    assert "removed since, and this Undo would bring it back" not in body["words"], body["words"]
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409, r.text
    assert "no longer there by that name (renamed or removed since)" in r.json()["detail"], r.text
    assert [w.name for w in store.list()] == ["Weekly tidy two"], "never a second copy"


# --------------------------------------------------------------------------- #
# Note 3: refused for good reads as can't be undone.
# --------------------------------------------------------------------------- #


def test_a_change_refused_for_good_reads_as_cant_be_undone_and_is_not_offered_again(tmp_path):
    app, p, _ws = _app(tmp_path)
    made = "Friday digest"
    _reply(app, "turn-for-good", [("schedule_create", {"name": made, "cron": "0 8 * * 5", "task": "write it"})],
           ["schedule_create"], words="make me a Friday digest")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-for-good")
    assert row["state"] == "can"
    assert client.delete(f"/schedules/{made}").status_code == 200
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and "nothing to take away" in body["skipped"][0]["reason"], body
    # From now on: can't be undone, with why, and never in an Undo all again.
    listed = _changes(client, "turn-for-good")
    (again,) = [r for r in _rows(listed) if r["kind"] == "record"]
    assert again["state"] == "cannot", again
    assert again["why"] == "it was removed since, so there is nothing to take away", again
    assert listed["can"] == 0, listed
    # The refusal still stands if asked by id: nothing comes back.
    assert client.post(f"/undo/{row['id']}").status_code == 409
    assert p.scheduler.get(made) is None
