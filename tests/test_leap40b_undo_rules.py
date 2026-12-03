"""Next leaps 40-b: a record's Undo keeps TWO rules, and never tells the app's
own steps apart from a person's.

RULE 1, NEWEST FIRST, BY THE JOURNAL. A change to a record is undone only
when no LATER recorded change to the same record still stands (one that
worked and is not itself undone), exactly as settings keep it. An older
change's Undo is refused by name while a newer one stands: "Undo the newer
change to the schedule … first" (``settings/records.refuse_newer``).

RULE 2, ONE TRUE SENTENCE. When no later recorded change stands but the record
is no longer as the change left it, whoever or whatever moved it, the Undo is
refused in ONE sentence that claims nothing Iron Jarvis cannot know:
"… is no longer as this change left it, so it is left as it is"
(``records.MOVED_WORDS``), in Undo all's "Not put back" line, the single
Undo's 409 and chat's Undo alike. Never "changed again since", never "would
lose that newer change", never "moved on by itself".

After RULE 1, a record's Undo has EXACTLY THREE outcomes and no fourth
(``records._refuse_changed_since``):

1. the record is exactly as this change left it (the late link of a new
   chat's first reply allowed): it is put back;
2. the record is exactly as it was before this change: nothing is written,
   and it says "Already as it was before" (never "Undone", never "put
   back"), in Undo all, the single Undo, chat's ``change_undo`` and
   ``config_undo``;
3. anything else: refused, nothing written, in the one sentence. There is
   no partial put-back: a record whose fields are partly as the change left
   them and partly as before is refused (a field can leave a value and come
   back to it, so the Undo cannot know it would lose nothing). A record no
   longer there by its name is refused in words that say so: an update's
   Undo would make it again, a create's Undo has nothing to take away.
   Refused at the press, never marked for good: once a removal is undone,
   the reply's Undo works again.

Through the real daemon (``create_app``), the real stream lane with a scripted
model (never the demo), the pages' own routes and the one Undo
(``perform_undo`` / ``POST /changes/undo``). The person's own edit on the
Schedules page and the late link of a new chat's first reply are pinned in
``tests/test_leap40b_record_changed_since.py``; a setting's newest-first
rule in ``tests/test_leap40b_setting_changed_since.py``.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta

from fastapi.testclient import TestClient

from iron_jarvis.settings import records as R
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workflows.store import WorkflowStore
from tests.test_leap40b_record_changed_since import _saved_chat
from tests.test_leap40b_turn_changes import THREAD, _app, _changes, _edit, _rows, _Scripted, _stream_done

SCHEDULE = "Monday report"
OTHER = "Friday digest"
#: Words a record's refusal never says (retired: they claimed a change, a
#: loss or a cause the Undo cannot know).
RETIRED = ("changed again since", "changed since", "would lose", "moved on by itself", "undo that too")
#: The one sentence of RULE 2, as the single Undo says it and as Undo all does.
MOVED = R.MOVED_WORDS
MOVED_REASON = "it is no longer as this change left it, so it is left as it is"


def _reply(app, turn: str, calls: list[tuple[str, dict]], tools: list[str], words: str = "do it",
           *, thread: str = THREAD) -> dict:
    """One chat reply through the REAL stream lane, with its own turn."""
    model = _Scripted(calls)
    app.state.platform.providers.get = lambda prov, m=None, _m=model: _m
    body = {
        "messages": [{"role": "user", "content": words}],
        "auto_tools": True,
        "approval_mode": "approve_for_me",
        "tools": tools,
        "turn_id": turn,
        "thread_id": thread,
    }
    out = _stream_done(TestClient(app), body)
    assert out["tools_used"] == [c[0] for c in calls], out["tools_used"]
    return out


def _record_rows(client: TestClient, turn: str, thread: str = THREAD) -> list[dict]:
    return [r for r in _rows(_changes(client, turn, thread=thread)) if r["kind"] == "record"]


def _undo_all(client: TestClient, ids: list[str]) -> dict:
    r = client.post("/changes/undo", json={"action_ids": ids})
    assert r.status_code == 200, r.text
    return r.json()


def _ahead(days: int = 10) -> str:
    return (date.today() + timedelta(days=days)).isoformat()


def _sched(p, name: str = SCHEDULE):
    return p.scheduler.get(name)


def _no_retired(text: str) -> None:
    low = text.lower()
    for phrase in RETIRED:
        assert phrase not in low, (phrase, text)


def _ctx(p, tmp_path) -> ToolContext:
    return ToolContext(
        workspace=tmp_path, session_id="chat", agent_run_id="chat",
        config=p.config, event_bus=p.event_bus, engine=p.engine,
    )


def _patch(app, name: str, body: dict) -> bool:
    """The person, on the Schedules page (no journal row of its own)."""
    return TestClient(app).patch(f"/schedules/{name}", json=body).status_code == 200


# --------------------------------------------------------------------------- #
# RULE 1: newest first, by the journal (review finding 2).
# --------------------------------------------------------------------------- #


def test_two_replies_to_one_schedule_go_back_newest_first_the_older_first_is_refused_by_name(tmp_path):
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-older", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], ["schedule_update"],
           words="move my Monday report to ten")
    _reply(app, "turn-newer", [("schedule_update", {"name": SCHEDULE, "cron": "0 9 * * 1"})], ["schedule_update"],
           words="move it back to nine")
    assert _sched(p).cron == "0 9 * * 1"
    client = TestClient(app)
    (older,) = _record_rows(client, "turn-older")
    (newer,) = _record_rows(client, "turn-newer")

    # The OLDER first: refused by name while the newer change stands. Never
    # "already as before" with nothing written (the record holds 9, which is
    # what the older Undo would write, yet the newer Undo would then put 10
    # back while both read undone).
    body = _undo_all(client, [older["id"]])
    assert body["reverted"] == [] and [s["id"] for s in body["skipped"]] == [older["id"]], body
    assert body["skipped"][0]["reason"] == R.NEWER_REASON, body
    assert "Already as it was before" not in body["words"] and "Not put back:" in body["words"], body["words"]
    r = client.post(f"/undo/{older['id']}")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == (
        f"Undo the newer change to the schedule “{SCHEDULE}” first: changes to one record go back newest first."
    ), r.text
    assert _sched(p).cron == "0 9 * * 1", "nothing was written"
    assert [x["state"] for x in _record_rows(client, "turn-older")] == ["can"]

    # The NEWER, then the older: the first value comes back and both read undone.
    body = _undo_all(client, [newer["id"]])
    assert [x["id"] for x in body["reverted"]] == [newer["id"]] and not body["reverted"][0].get("already"), body
    assert _sched(p).cron == "0 10 * * 1"
    body = _undo_all(client, [older["id"]])
    assert [x["id"] for x in body["reverted"]] == [older["id"]] and not body["reverted"][0].get("already"), body
    assert _sched(p).cron == "0 9 * * 1", "back to how it was before both replies"
    states = {x["id"]: x["state"] for x in _record_rows(client, "turn-older") + _record_rows(client, "turn-newer")}
    assert states == {older["id"]: "undone", newer["id"]: "undone"}, states


def test_both_replies_picked_in_one_press_go_back_newest_first(tmp_path):
    """Activity › Your day's "Undo these" with both picked, in any order: one
    press, newest first, so the older is no longer held back."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-a", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], ["schedule_update"])
    _reply(app, "turn-b", [("schedule_update", {"name": SCHEDULE, "cron": "0 9 * * 1"})], ["schedule_update"])
    client = TestClient(app)
    (a,) = _record_rows(client, "turn-a")
    (b,) = _record_rows(client, "turn-b")
    body = _undo_all(client, [a["id"], b["id"]])
    assert [x["id"] for x in body["reverted"]] == [b["id"], a["id"]] and body["skipped"] == [], body
    assert body["words"] == "2 records put back.", body["words"]
    assert _sched(p).cron == "0 9 * * 1"


def test_a_later_call_that_changed_nothing_never_holds_the_older_change_back(tmp_path):
    """RULE 1 counts a later change that changed something, as settings do
    ("was already on" is no change): a later call that set the same value
    again is no newer change standing, though it keeps a record row."""
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation, UndoJournal

    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-first", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], ["schedule_update"],
           words="move my Monday report to ten")
    _reply(app, "turn-same", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], ["schedule_update"],
           words="make sure it is at ten")
    with session_scope(p.engine) as db:  # the later call left a record row: the rule must read past it
        later = db.exec(
            select(ToolInvocation.ok).where(UndoJournal.action_id == ToolInvocation.id)
            .where(ToolInvocation.turn_id == "turn-same").where(UndoJournal.kind == R.RECORD_RESTORE)
        ).all()
    assert later == [True], later
    client = TestClient(app)
    (first,) = _record_rows(client, "turn-first")
    body = _undo_all(client, [first["id"]])
    assert [x["id"] for x in body["reverted"]] == [first["id"]] and body["skipped"] == [], body
    assert _sched(p).cron == "0 9 * * 1"


def test_a_reply_made_record_removed_on_its_page_comes_back_to_the_replys_undo_once_the_removal_is_undone(tmp_path):
    """Review finding 3: the removal has its own Undo, so the reply's Undo is
    never marked can't-be-undone for good. While the removal stands it is the
    newer recorded change (RULE 1); once it is undone the reply's Undo works."""
    app, p, _ws = _app(tmp_path)
    _reply(app, "turn-made", [("schedule_create", {"name": OTHER, "cron": "0 8 * * 5", "task": "write it"})],
           ["schedule_create"], words="make me a Friday digest")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-made")
    r = client.delete(f"/schedules/{OTHER}")
    assert r.status_code == 200 and r.json().get("action_id"), r.text
    removal = r.json()["action_id"]

    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and body["skipped"][0]["reason"] == R.NEWER_REASON, body
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409 and f"Undo the newer change to the schedule “{OTHER}” first" in r.json()["detail"], r.text
    listed = _changes(client, "turn-made")
    (again,) = [x for x in _rows(listed) if x["kind"] == "record"]
    assert again["state"] == "can" and listed["can"] == 1, "still offered: the journal can perform it"

    assert client.post(f"/undo/{removal}").status_code == 200
    assert _sched(p, OTHER) is not None, "the removal was undone"
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 200, r.text
    assert _sched(p, OTHER) is None, "the schedule the reply made is removed"
    assert [x["state"] for x in _record_rows(client, "turn-made")] == ["undone"]


# --------------------------------------------------------------------------- #
# Already as it was before (kept; finding 5: chat's two Undos pinned).
# --------------------------------------------------------------------------- #


def test_a_pause_that_ended_by_itself_is_already_as_before_in_undo_all_and_the_single_undo(tmp_path):
    app, p, _ws = _app(tmp_path)
    for name in (SCHEDULE, OTHER):
        p.scheduler.add_task(name, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    until = _ahead()
    _reply(app, "turn-until", [("schedule_update", {"name": SCHEDULE, "resume_at": until}),
                               ("schedule_update", {"name": OTHER, "resume_at": until})],
           ["schedule_update"], words="pause both until the 10th")
    client = TestClient(app)
    rows = {r["target"]: r for r in _record_rows(client, "turn-until")}
    assert len(rows) == 2 and all(r["state"] == "can" for r in rows.values()), rows
    for name in (SCHEDULE, OTHER):  # the day comes: the scheduler turns both back on
        assert p.scheduler._resume(name) is True

    (one,) = [r for t, r in rows.items() if SCHEDULE in t]
    (two,) = [r for t, r in rows.items() if OTHER in t]
    body = _undo_all(client, [one["id"]])
    assert body["skipped"] == [] and [x["id"] for x in body["reverted"]] == [one["id"]], body
    assert body["reverted"][0].get("already") is True, body
    assert body["words"].startswith("Already as it was before, so nothing needed writing:"), body["words"]
    assert SCHEDULE in body["words"] and "put back" not in body["words"], body["words"]
    _no_retired(json.dumps(body))
    r = client.post(f"/undo/{two['id']}")
    assert r.status_code == 200, r.text
    assert R.ALREADY_WORDS in r.json()["output"] and r.json()["already"] is True, r.json()
    for name in (SCHEDULE, OTHER):
        rec = _sched(p, name)
        assert rec.enabled is True and rec.resume_at is None, "left exactly as it was"
    states = {r["id"]: r["state"] for r in _record_rows(client, "turn-until")}
    assert states == {one["id"]: "undone", two["id"]: "undone"}, states


def test_chats_change_undo_and_config_undo_say_already_as_before_never_undone(tmp_path):
    """Review finding 5: chat's single Undo (``change_undo``) and ``config_undo``
    over a record nothing was written to say so; never "Undone: …"."""
    app, p, _ws = _app(tmp_path)
    for name in (SCHEDULE, OTHER):
        p.scheduler.add_task(name, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    until = _ahead()
    _reply(app, "turn-chat-undo", [("schedule_update", {"name": SCHEDULE, "resume_at": until}),
                                   ("schedule_update", {"name": OTHER, "resume_at": until})],
           ["schedule_update"], words="pause both until the 10th")
    rows = {r["target"]: r for r in _record_rows(TestClient(app), "turn-chat-undo")}
    (one,) = [r for t, r in rows.items() if SCHEDULE in t]
    (two,) = [r for t, r in rows.items() if OTHER in t]
    for name in (SCHEDULE, OTHER):
        assert p.scheduler._resume(name) is True

    ctx = _ctx(p, tmp_path)
    res = asyncio.run(p.registry.get("change_undo").execute({"action_id": one["id"]}, ctx))
    assert res.ok is True, res
    assert res.output.startswith("Already as it was before, so nothing needed writing:"), res.output
    assert "Undone:" not in res.output, res.output
    res = asyncio.run(p.registry.get("config_undo").execute({"action_id": two["id"]}, ctx))
    assert res.ok is True, res
    assert res.output.startswith("Already as it was before, so nothing needed writing:"), res.output
    assert "Undone:" not in res.output, res.output
    for name in (SCHEDULE, OTHER):
        rec = _sched(p, name)
        assert rec.enabled is True and rec.resume_at is None, "nothing was written"


def test_a_schedule_set_back_by_hand_is_already_as_before(tmp_path):
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-back", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], ["schedule_update"])
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-back")
    assert _patch(app, SCHEDULE, {"cron": "0 9 * * 1"})
    body = _undo_all(client, [row["id"]])
    assert body["skipped"] == [] and body["reverted"][0].get("already") is True, body
    assert "Already as it was before" in body["words"], body["words"]
    _no_retired(body["words"])
    assert _sched(p).cron == "0 9 * * 1"


def _refused_both_ways(app, row: dict, noun: str, name: str) -> None:
    """Outcome 3 through Undo all AND the single Undo: the one sentence, the
    409, nothing written, and the row still offered (never for good)."""
    client = TestClient(app)
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and [s["id"] for s in body["skipped"]] == [row["id"]], body
    assert body["skipped"][0]["reason"] == MOVED_REASON, body
    words = body["words"]
    assert words.endswith(f"({MOVED_REASON}).") and words.count("Not put back:") == 1, words
    assert "record put back" not in words and "Already as it was before" not in words, words
    _no_retired(json.dumps(body))
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409 and r.json()["detail"] == f"The {noun} “{name}” {MOVED}.", r.text


# --------------------------------------------------------------------------- #
# No partial put-back (review 6, finding 1): a record partly as the change
# left it and partly as before is outcome 3, refused, and nothing is written.
# --------------------------------------------------------------------------- #


def test_one_field_set_back_by_hand_and_the_other_left_as_the_reply_left_it_is_refused(tmp_path):
    """The person turns the schedule back on and leaves the reply's new time:
    partly as the reply left it, partly as before. Refused: nothing written."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-two-fields", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1", "enabled": False})],
           ["schedule_update"], words="move it and pause it")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-two-fields")
    assert _patch(app, SCHEDULE, {"enabled": True})
    _refused_both_ways(app, row, "schedule", SCHEDULE)
    rec = _sched(p)
    assert rec.cron == "0 10 * * 1" and rec.enabled is True, "left as it is"
    assert [x["state"] for x in _record_rows(client, "turn-two-fields")] == ["can"]


def test_a_pause_with_another_edit_that_ended_by_itself_is_refused(tmp_path):
    """The scheduler's own resume on the day ends the pause and leaves the
    reply's new time: partly as the reply left it. Refused: nothing written."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-both", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1", "resume_at": _ahead()})],
           ["schedule_update"], words="move it to ten and pause it until the 10th")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-both")
    assert p.scheduler._resume(SCHEDULE) is True
    _refused_both_ways(app, row, "schedule", SCHEDULE)
    rec = _sched(p)
    assert rec.cron == "0 10 * * 1" and rec.enabled is True and rec.resume_at is None, "left as it is"


def _goal(p, name: str = "quotes", **kw):
    return asyncio.run(p.goal_engine.create_goal(
        name=name, contract_text="Get every supplier quote in.", schedule="0 9 * * *",
        origin="chat", **{"budget": {"max_dollars": 5}, **kw},
    ))


def test_a_goal_that_paused_itself_at_the_budget_a_reply_gave_it_is_refused(tmp_path):
    """A goal (the goal-from-chat kind): the reply raised its budget and set
    it working; the goal engine paused it again at the new budget. Partly as
    the reply left it (the budget), partly as before (paused): refused."""
    app, p, _ws = _app(tmp_path)
    goal = _goal(p)
    store = p.goal_engine.store
    store.add_spend(goal.id, dollars=5.0, iterations=1, session_id="s0")
    assert store.pause_for_budget(goal.id)[1] is True
    _reply(app, "turn-budget", [("goal_update", {"goal": goal.id, "budget": 12})], ["goal_update"],
           words="give my quotes goal more budget")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-budget")
    assert not store.get(goal.id).paused_for_budget(), "the reply set it working again"
    store.add_spend(goal.id, dollars=7.0, iterations=1, session_id="s1")
    assert store.pause_for_budget(goal.id)[1] is True
    _refused_both_ways(app, row, "goal", "quotes")
    back = store.get(goal.id)
    assert back.decoded_budget() == {"max_dollars": 12} and back.paused_for_budget(), "left as it is"


def test_a_pause_until_a_day_that_ended_then_switched_off_on_its_page_stays_off(tmp_path):
    """Review 6's first probe: a reply pauses a schedule until a day; the day
    comes and it resumes by itself; the person then switches it OFF on the
    Schedules page (a PATCH, no journal row). Every field holds either the
    reply's value or the one before, yet the record is neither: Undo all and
    the single Undo are refused, and the schedule stays off."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    until = _ahead()
    _reply(app, "turn-until-off", [("schedule_update", {"name": SCHEDULE, "resume_at": until})],
           ["schedule_update"], words="pause it until the 10th")
    rec = _sched(p)
    assert rec.enabled is False and rec.resume_at is not None
    assert p.scheduler._resume(SCHEDULE) is True  # the day comes
    assert _sched(p).enabled is True and _sched(p).resume_at is None
    assert _patch(app, SCHEDULE, {"enabled": False})  # the person, on its page
    (row,) = _record_rows(TestClient(app), "turn-until-off")
    _refused_both_ways(app, row, "schedule", SCHEDULE)
    rec = _sched(p)
    assert rec.enabled is False and rec.resume_at is None, "the person's switch-off stands"


def test_a_schedule_the_person_turned_on_moved_and_turned_off_again_stays_off(tmp_path):
    """Review 6's second probe, the person alone: the reply sets a new time
    and switches the schedule off; the person turns it on, sets the old time
    back, then switches it off again. Refused both ways; it stays off."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-aba", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1", "enabled": False})],
           ["schedule_update"], words="move it to ten and switch it off")
    assert _patch(app, SCHEDULE, {"enabled": True})
    assert _patch(app, SCHEDULE, {"cron": "0 9 * * 1"})
    assert _patch(app, SCHEDULE, {"enabled": False})
    (row,) = _record_rows(TestClient(app), "turn-aba")
    _refused_both_ways(app, row, "schedule", SCHEDULE)
    rec = _sched(p)
    assert rec.cron == "0 9 * * 1" and rec.enabled is False, "left as the person set it"


def test_a_watcher_paused_and_switched_back_off_after_its_reports_stopped_stays_off(tmp_path):
    """The same for a watcher: a reply pauses it and has it report here; the
    person resumes it on the Watchers page, stops its reports, then pauses
    it again. Refused both ways; it stays paused."""
    app, p, ws = _app(tmp_path)
    chat = _saved_chat(p)
    p.sentinels.add("Inbox folder", path=str(ws), task="sort what lands")
    _reply(app, "turn-watch", [("sentinel_update", {"name": "Inbox folder", "enabled": False, "report_here": True})],
           ["sentinel_update"], words="pause my inbox watcher and report here", thread=chat)
    w = p.sentinels.get("Inbox folder")
    assert w.enabled is False and w.chat_thread_id == chat
    client = TestClient(app)
    assert client.patch("/sentinels/Inbox folder", json={"enabled": True}).status_code == 200
    r = client.post("/reports/target", json={"kind": "watcher", "id": w.id, "thread_id": ""})
    assert r.status_code == 200, r.text
    assert client.patch("/sentinels/Inbox folder", json={"enabled": False}).status_code == 200
    (row,) = _record_rows(client, "turn-watch", thread=chat)
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and body["skipped"][0]["reason"] == MOVED_REASON, body
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409 and r.json()["detail"] == f"The watcher “Inbox folder” {MOVED}.", r.text
    w = p.sentinels.get("Inbox folder")
    assert w.enabled is False and w.chat_thread_id == "", "left as the person set it"


def test_a_workflow_whose_words_were_set_back_on_its_page_keeps_the_replys_steps(tmp_path):
    """The same for a workflow: a reply re-describes it and replaces its
    steps; the person sets the old words back on the Workflows page. Partly
    as the reply left it: refused both ways, nothing written."""
    app, p, _ws = _app(tmp_path)
    store = WorkflowStore(p.engine)
    store.save("Weekly tidy", [{"kind": "notify", "message": "tidy the folder"}], "first words")
    new_steps = [{"kind": "notify", "message": "tidy and file the folder"}]
    _reply(app, "turn-wf-mix", [("workflow_update", {"name": "Weekly tidy", "description": "second words",
                                                     "steps": new_steps})],
           ["workflow_update"], words="re-describe my workflow and change its step")
    client = TestClient(app)
    assert client.patch("/workflows/Weekly tidy", json={"description": "first words"}).status_code == 200
    (row,) = _record_rows(client, "turn-wf-mix")
    _refused_both_ways(app, row, "workflow", "Weekly tidy")
    wf = store.get("Weekly tidy")
    assert wf.description == "first words" and "tidy and file" in wf.steps_json, "left as it is"


def test_a_schedule_changed_and_changed_back_exactly_as_the_reply_left_it_goes_back(tmp_path):
    """Outcome 1: the person moved it on its page, then set it back exactly
    as the reply left it. It is put back: every field the Undo writes holds
    the reply's own value, so it writes over nothing else (the person's own
    middle step was already undone by the person)."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-back-exact", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1", "enabled": False})],
           ["schedule_update"], words="move it to ten and switch it off")
    assert _patch(app, SCHEDULE, {"cron": "0 17 * * 5", "enabled": True})
    assert _patch(app, SCHEDULE, {"cron": "0 10 * * 1", "enabled": False})
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-back-exact")
    body = _undo_all(client, [row["id"]])
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    assert not body["reverted"][0].get("already") and body["words"] == "1 record put back.", body
    rec = _sched(p)
    assert rec.cron == "0 9 * * 1" and rec.enabled is True, "back to how it was before the reply"


def test_a_record_that_cannot_be_read_now_is_refused_and_nothing_is_written(tmp_path, monkeypatch):
    """No fourth outcome: when what the record holds now cannot be read, the
    Undo cannot tell outcome 1, so it is refused, in words that say so."""
    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-unread", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], ["schedule_update"],
           words="move it to ten")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-unread")

    def _broken(platform, name):
        raise RuntimeError("the store could not be read")

    monkeypatch.setitem(R._SNAP, "schedule", _broken)
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and body["skipped"][0]["reason"] == (
        "it could not be read now, so it is left as it is"
    ), body
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == f"The schedule “{SCHEDULE}” could not be read now, so it is left as it is.", r.text
    monkeypatch.undo()
    assert _sched(p).cron == "0 10 * * 1", "nothing was written"
    assert [x["state"] for x in _record_rows(client, "turn-unread")] == ["can"]


# --------------------------------------------------------------------------- #
# RULE 2: one true sentence, whoever or whatever moved the record.
# --------------------------------------------------------------------------- #


def test_a_schedule_turned_on_by_itself_and_one_turned_on_by_the_person_read_the_same_sentence(tmp_path):
    """A schedule a reply turned on "from" a day: the scheduler's own turn-on
    at that day and the person's own Resume before it leave the record in the
    same state, and the Undo says the same true sentence of both."""
    app, p, _ws = _app(tmp_path)
    for name in (SCHEDULE, OTHER):
        p.scheduler.add_task(name, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"}, enabled=False)
    until = _ahead()
    _reply(app, "turn-from", [("schedule_update", {"name": SCHEDULE, "resume_at": until}),
                              ("schedule_update", {"name": OTHER, "resume_at": until})],
           ["schedule_update"], words="turn both back on from the 10th")
    client = TestClient(app)
    rows = {r["target"]: r for r in _record_rows(client, "turn-from")}
    assert p.scheduler._resume(SCHEDULE) is True  # the scheduler's own step
    assert _patch(app, OTHER, {"enabled": True})  # the person's
    body = _undo_all(client, [r["id"] for r in rows.values()])
    assert body["reverted"] == [] and len(body["skipped"]) == 2, body
    assert [s["reason"] for s in body["skipped"]] == [MOVED_REASON, MOVED_REASON], body
    _no_retired(json.dumps(body))
    for name in (SCHEDULE, OTHER):
        (row,) = [r for t, r in rows.items() if name in t]
        r = client.post(f"/undo/{row['id']}")
        assert r.status_code == 409 and r.json()["detail"] == f"The schedule “{name}” {MOVED}.", r.text
        assert _sched(p, name).enabled is True, "left as it is"


def test_a_one_time_schedule_turned_off_after_its_time_or_by_the_person_reads_the_same_sentence(tmp_path):
    app, p, _ws = _app(tmp_path)
    run_at = f"{_ahead(1)}T09:00:00"
    _reply(app, "turn-once", [("schedule_create", {"name": "Launch note", "run_at": run_at, "task": "write it"}),
                              ("schedule_create", {"name": "Launch call", "run_at": run_at, "task": "call"})],
           ["schedule_create"], words="remind me tomorrow at nine, twice")
    client = TestClient(app)
    rows = _record_rows(client, "turn-once")
    assert len(rows) == 2, rows
    p.scheduler._finish_catch_up("Launch note")  # what a start-up after its time does
    assert _patch(app, "Launch call", {"enabled": False})
    body = _undo_all(client, [r["id"] for r in rows])
    assert body["reverted"] == [] and [s["reason"] for s in body["skipped"]] == [MOVED_REASON] * 2, body
    _no_retired(body["words"])
    assert _sched(p, "Launch note") is not None and _sched(p, "Launch call") is not None, "never removed"


def test_a_goal_that_finished_by_its_own_check_since_reads_the_sentence_and_its_brackets_stay_its_name(tmp_path):
    """Review finding 4: a name holding brackets is never read as a reason."""
    app, p, _ws = _app(tmp_path)
    name = "Supplier quotes (Q4)"
    goal = _goal(p, name, verifier={"kind": "checks", "checks": [{"files": ["quotes.txt"]}]})
    store = p.goal_engine.store
    _reply(app, "turn-more", [("goal_update", {"goal": goal.id, "budget": 12})], ["goal_update"],
           words="give my supplier quotes goal more budget")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-more")
    store.transition(goal.id, "satisfied")  # what its own check does when it passes
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [], body
    (skip,) = body["skipped"]
    assert skip["reason"] == MOVED_REASON, skip
    assert body["words"].endswith(f"({MOVED_REASON})."), body["words"]
    assert "(Q4)" not in skip["reason"], skip
    _no_retired(json.dumps(body))
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409 and r.json()["detail"] == f"The goal “{name}” {MOVED}.", r.text
    assert store.get(goal.id).state == "satisfied", "a finished goal is never brought back to work"


def test_a_record_whose_chat_was_deleted_and_reported_to_reads_the_sentence(tmp_path):
    """Review finding 1: a report that lands in a deleted chat clears the
    record's link (``chat_delivery._write_report``). The Undo says the one
    sentence, in Undo all, the single Undo and chat's Undo; the schedule stays."""
    from iron_jarvis.agents.chat_delivery import report_to_chat

    app, p, _ws = _app(tmp_path)
    chat = _saved_chat(p)
    _reply(app, "turn-in-chat", [("schedule_create", {"name": OTHER, "cron": "0 8 * * 5", "task": "write it"})],
           ["schedule_create"], words="make me a Friday digest here", thread=chat)
    rec = _sched(p, OTHER)
    assert rec.chat_thread_id == chat, "made in a saved chat: it reports there"
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-in-chat", thread=chat)
    assert client.delete(f"/chat/threads/{chat}").status_code == 200
    out = report_to_chat(p, chat, {"kind": "schedule", "name": OTHER, "id": rec.id, "words": "the digest",
                                   "key": "digest-1"})
    assert out.get("gone") is True and out.get("cleared") is True, out
    assert _sched(p, OTHER).chat_thread_id == ""

    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [] and body["skipped"][0]["reason"] == MOVED_REASON, body
    _no_retired(json.dumps(body))
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409 and r.json()["detail"] == f"The schedule “{OTHER}” {MOVED}.", r.text
    res = asyncio.run(p.registry.get("change_undo").execute({"action_id": row["id"]}, _ctx(p, tmp_path)))
    assert res.ok is False and MOVED in (res.error or ""), res
    _no_retired(res.error or "")
    assert _sched(p, OTHER) is not None, "the schedule stays"


# --------------------------------------------------------------------------- #
# A record no longer there by its name (kept: notes 2 and 6).
# --------------------------------------------------------------------------- #


def test_a_workflow_renamed_on_its_page_is_never_said_to_be_removed(tmp_path):
    app, p, _ws = _app(tmp_path)
    store = WorkflowStore(p.engine)
    store.save("Weekly tidy", [{"type": "noop"}], "first words")
    _reply(app, "turn-wf-name", [("workflow_update", {"name": "Weekly tidy", "description": "second words"})],
           ["workflow_update"], words="re-describe my workflow")
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-wf-name")
    assert client.patch("/workflows/Weekly tidy", json={"new_name": "Weekly tidy two"}).status_code == 200
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [], body
    (skip,) = body["skipped"]
    assert skip["reason"] == (
        "it is no longer there by that name (renamed or removed since), and this Undo would make it again"
    ), skip
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409, r.text
    assert "no longer there by that name (renamed or removed since)" in r.json()["detail"], r.text
    assert [w.name for w in store.list()] == ["Weekly tidy two"], "never a second copy"


def test_a_workflow_a_reply_made_and_renamed_on_its_page_has_nothing_to_take_away(tmp_path):
    """Note 6: the create's Undo only removes, so it is never said to make it
    again; and it stays offered (refused at the press, never for good)."""
    app, p, _ws = _app(tmp_path)
    _reply(app, "turn-wf-made", [("workflow_create", {"name": "Weekly tidy", "steps": [
        {"kind": "notify", "message": "tidy the shared folder"}]})], ["workflow_create"], words="make a weekly tidy")
    store = WorkflowStore(p.engine)
    assert store.get("Weekly tidy") is not None
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-wf-made")
    assert client.patch("/workflows/Weekly tidy", json={"new_name": "Weekly sweep"}).status_code == 200
    body = _undo_all(client, [row["id"]])
    assert body["reverted"] == [], body
    assert body["skipped"][0]["reason"] == (
        "it is no longer there by that name (renamed or removed since), so there was nothing to take away"
    ), body
    assert "make it again" not in body["words"], body["words"]
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409 and "nothing to take away under that name" in r.json()["detail"], r.text
    assert store.get("Weekly sweep") is not None, "the renamed workflow stays"
    assert [x["state"] for x in _record_rows(client, "turn-wf-made")] == ["can"]


# --------------------------------------------------------------------------- #
# Undo all with a mix: one press, newest first, every skip in true words.
# --------------------------------------------------------------------------- #


def test_undo_all_with_a_mix_goes_newest_first_and_says_each_in_its_own_true_words(tmp_path):
    app, p, ws = _app(tmp_path)
    (ws / "note.txt").write_text("n0\n", encoding="utf-8")
    for name in ("Moved", "Paused", "Later"):
        p.scheduler.add_task(name, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    _reply(app, "turn-mix", [
        _edit("note.txt", "n0", "n1"),
        ("schedule_update", {"name": "Moved", "cron": "0 10 * * 1"}),
        ("schedule_update", {"name": "Paused", "resume_at": _ahead()}),
        ("schedule_create", {"name": "Made", "cron": "0 8 * * 5", "task": "write it"}),
        ("schedule_update", {"name": "Later", "cron": "0 11 * * 1"}),
    ], ["edit_file", "schedule_update", "schedule_create"], words="do all five")
    _reply(app, "turn-after", [("schedule_update", {"name": "Later", "cron": "0 12 * * 1"})], ["schedule_update"],
           words="move Later again")
    assert _patch(app, "Moved", {"cron": "0 17 * * 5"})  # the person, on the Schedules page
    assert p.scheduler._resume("Paused") is True  # the scheduler's own step
    assert p.scheduler.remove("Made")  # gone with no recorded removal
    client = TestClient(app)
    listed = _changes(client, "turn-mix")
    rows = _rows(listed)
    assert len(rows) == 5 and listed["can"] == 5, listed

    def _id(word: str) -> str:
        (one,) = [r["id"] for r in rows if word in r["target"]]
        return one

    body = _undo_all(client, [r["id"] for r in rows])
    # Newest first: Later (a newer change stands), Made (nothing to take
    # away), Paused (already as before), Moved (the one sentence), note.txt.
    assert [s["id"] for s in body["skipped"]] == [_id("Later"), _id("Made"), _id("Moved")], body
    assert [x["id"] for x in body["reverted"]] == [_id("Paused"), _id("note.txt")], body
    assert [s["reason"] for s in body["skipped"]] == [
        R.NEWER_REASON, "it was removed since, so there was nothing to take away", MOVED_REASON,
    ], body
    words = body["words"]
    assert words.startswith("1 file put back. Already as it was before, so nothing needed writing:"), words
    assert words.count("Not put back:") == 3, words
    _no_retired(words)
    assert (ws / "note.txt").read_text(encoding="utf-8") == "n0\n"
    assert _sched(p, "Moved").cron == "0 17 * * 5" and _sched(p, "Later").cron == "0 12 * * 1"


def test_a_records_undo_has_exactly_three_outcomes_after_rule_one_all_in_one_press(tmp_path):
    """RULE 1 first, then EXACTLY three outcomes and no fourth, one record row
    of each in ONE Undo all press, newest first:

    * RULE 1: "Later", which a newer reply changed again: refused by name;
    * outcome 3: "Off", paused until a day, resumed by itself on the day,
      then switched off on its page: refused in the one sentence;
    * outcome 2: "Paused", paused until a day and resumed by itself: already
      as it was before, nothing written;
    * outcome 1: "Kept", exactly as the reply left it: put back.
    """
    app, p, _ws = _app(tmp_path)
    for name in ("Kept", "Paused", "Off", "Later"):
        p.scheduler.add_task(name, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"})
    until = _ahead()
    _reply(app, "turn-three", [
        ("schedule_update", {"name": "Kept", "cron": "0 10 * * 1"}),
        ("schedule_update", {"name": "Paused", "resume_at": until}),
        ("schedule_update", {"name": "Off", "resume_at": until}),
        ("schedule_update", {"name": "Later", "cron": "0 11 * * 1"}),
    ], ["schedule_update"], words="move Kept, pause two of them, move Later")
    _reply(app, "turn-three-after", [("schedule_update", {"name": "Later", "cron": "0 12 * * 1"})],
           ["schedule_update"], words="move Later again")
    for name in ("Paused", "Off"):
        assert p.scheduler._resume(name) is True  # the day comes
    assert _patch(app, "Off", {"enabled": False})  # the person, on its page
    client = TestClient(app)
    rows = _record_rows(client, "turn-three")
    assert len(rows) == 4, rows

    def _id(word: str) -> str:
        (one,) = [r["id"] for r in rows if word in r["target"]]
        return one

    body = _undo_all(client, [r["id"] for r in rows])
    assert [s["id"] for s in body["skipped"]] == [_id("Later"), _id("Off")], body
    assert [s["reason"] for s in body["skipped"]] == [R.NEWER_REASON, MOVED_REASON], body
    assert [x["id"] for x in body["reverted"]] == [_id("Paused"), _id("Kept")], body
    assert [bool(x.get("already")) for x in body["reverted"]] == [True, False], body
    words = body["words"]
    assert words.startswith("1 record put back. Already as it was before, so nothing needed writing:"), words
    assert words.count("Not put back:") == 2, words
    _no_retired(words)
    assert _sched(p, "Kept").cron == "0 9 * * 1", "outcome 1: put back"
    paused = _sched(p, "Paused")
    assert paused.enabled is True and paused.resume_at is None, "outcome 2: nothing written"
    off = _sched(p, "Off")
    assert off.enabled is False and off.resume_at is None, "outcome 3: the person's switch-off stands"
    assert _sched(p, "Later").cron == "0 12 * * 1", "RULE 1: the newer change stands"
    states = {r["id"]: r["state"] for r in _record_rows(client, "turn-three")}
    assert states == {_id("Kept"): "undone", _id("Paused"): "undone", _id("Off"): "can", _id("Later"): "can"}, states
