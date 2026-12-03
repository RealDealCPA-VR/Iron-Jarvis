"""Next leaps 40-b review 3: a record's Undo never writes over a change made
since — Undo all's "a change that was edited again since is left as it is,
and named" holds for a schedule, a workflow and a watcher as it does for a
file and a setting.

A ``record_restore`` row of the record kinds whose Undo writes the record
back (``settings/records._LEFT_FIELDS`` / ``_LEFT_WHOLE``) keeps ``left``: a
fingerprint of what the change LEFT, filled by the registry's own ledger job
once the call worked (``registry._record_fill``), never a value. The Undo
(``records.restore``) refuses by the record's name when the record holds
something else now (a page's edit writes no journal row of its own, so only
what the record holds can tell). Pinned through the real daemon
(``create_app``), the real chat lane with a scripted model (never the demo),
the pages' own routes and the one Undo:

* a reply's schedule changed again since on the Schedules page is named and
  left as the person set it, while the reply's file still goes back; the
  single Undo says so in words, by name;
* a reply's two changes to one schedule go back newest first, to how it was
  before the reply, when nothing changed since;
* a schedule a reply made and the person changed since is kept, and named;
* a workflow re-described and a watcher paused, then changed on their pages,
  are kept and named;
* the Undo of a pause still goes back when only where it reports changed
  since (idea 39's rule: that Undo never writes the reports back);
* a row written before ``left`` existed is put back as before.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import UndoJournal
from iron_jarvis.workflows.store import WorkflowStore
from tests.test_leap40b_turn_changes import THREAD, _app, _changes, _edit, _rows, _Scripted, _stream_done

SCHEDULE = "Monday report"


def _reply(app, turn: str, calls: list[tuple[str, dict]], words: str = "change my schedule and fix the note") -> dict:
    """One chat reply through the REAL stream lane, with its own turn."""
    model = _Scripted(calls)
    app.state.platform.providers.get = lambda prov, m=None, _m=model: _m
    body = {
        "messages": [{"role": "user", "content": words}],
        "auto_tools": True,
        "approval_mode": "approve_for_me",
        "tools": ["edit_file", "schedule_update", "schedule_create", "workflow_update", "sentinel_update"],
        "turn_id": turn,
        "thread_id": THREAD,
    }
    return _stream_done(TestClient(app), body)


def _schedule(p, cron: str = "0 9 * * 1") -> None:
    p.scheduler.add_task(SCHEDULE, cron, kind="workflow", payload={"workflow": "weekly"})


def _cron(p, name: str = SCHEDULE) -> str | None:
    rec = p.scheduler.get(name)
    return None if rec is None else rec.cron


def _envelope(p, action_id: str) -> dict:
    with session_scope(p.engine) as db:
        j = db.get(UndoJournal, action_id)
        assert j is not None and j.kind == "record_restore", j
        return json.loads(j.pre_inline)


def _record_rows(client: TestClient, turn: str) -> list[dict]:
    return [r for r in _rows(_changes(client, turn)) if r["kind"] == "record"]


def test_a_replys_schedule_changed_since_on_the_schedules_page_is_named_and_left_as_set(tmp_path):
    app, p, ws = _app(tmp_path)
    (ws / "note.txt").write_text("n0\n", encoding="utf-8")
    _schedule(p)
    out = _reply(app, "turn-sch", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"}),
                                   _edit("note.txt", "n0", "n1")])
    assert {"schedule_update", "edit_file"} <= set(out["tools_used"]), out["tools_used"]
    assert _cron(p) == "0 10 * * 1"
    client = TestClient(app)
    rows = _rows(_changes(client, "turn-sch"))
    (sched,) = [r for r in rows if r["kind"] == "record"]
    assert sched["state"] == "can", sched
    # The row keeps a fingerprint of what the change left, never its values.
    meta = _envelope(p, sched["id"])
    left = meta.get("left")
    assert isinstance(left, str) and len(left) == 64 and "0 10" not in json.dumps({"left": left}), meta

    # The person, on the Schedules page, after the reply (no journal row).
    r = client.patch(f"/schedules/{SCHEDULE}", json={"cron": "0 17 * * 5"})
    assert r.status_code == 200, r.text

    body = client.post("/changes/undo", json={"action_ids": [r["id"] for r in rows]}).json()
    assert [x["target"] for x in body["reverted"]] == ["note.txt"], body
    (skip,) = body["skipped"]
    assert skip["id"] == sched["id"] and "changed again since" in skip["reason"], skip
    assert "Not put back:" in body["words"], body["words"]
    assert _cron(p) == "0 17 * * 5", "the person's later edit stands"
    assert (ws / "note.txt").read_text(encoding="utf-8") == "n0\n"
    # The single Undo refuses too, naming the schedule.
    r = client.post(f"/undo/{sched['id']}")
    assert r.status_code == 409, r.text
    assert SCHEDULE in r.json()["detail"] and "changed since" in r.json()["detail"], r.text
    assert _cron(p) == "0 17 * * 5"


def test_a_replys_two_changes_to_one_schedule_go_back_newest_first(tmp_path):
    app, p, _ws = _app(tmp_path)
    _schedule(p)
    out = _reply(app, "turn-two", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"}),
                                   ("schedule_update", {"name": SCHEDULE, "enabled": False})])
    assert out["tools_used"] == ["schedule_update", "schedule_update"], out["tools_used"]
    assert _cron(p) == "0 10 * * 1" and p.scheduler.get(SCHEDULE).enabled is False
    client = TestClient(app)
    rows = _record_rows(client, "turn-two")
    assert len(rows) == 2, rows
    body = client.post("/changes/undo", json={"action_ids": [r["id"] for r in rows]}).json()
    assert len(body["reverted"]) == 2 and body["skipped"] == [], body
    rec = p.scheduler.get(SCHEDULE)
    assert rec.cron == "0 9 * * 1" and rec.enabled is True, "back to how it was before the reply"


def test_a_schedule_a_reply_made_and_the_person_changed_since_is_kept_and_named(tmp_path):
    app, p, _ws = _app(tmp_path)
    made = "Friday digest"
    out = _reply(app, "turn-make", [("schedule_create", {"name": made, "cron": "0 8 * * 5",
                                                          "task": "write the digest"})])
    assert out["tools_used"] == ["schedule_create"], out
    assert _cron(p, made) == "0 8 * * 5"
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-make")
    r = client.patch(f"/schedules/{made}", json={"cron": "0 18 * * 5"})
    assert r.status_code == 200, r.text
    body = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert body["reverted"] == [] and [s["id"] for s in body["skipped"]] == [row["id"]], body
    assert _cron(p, made) == "0 18 * * 5", "the schedule the person changed is never removed"


def test_a_workflow_and_a_watcher_changed_on_their_pages_are_kept_and_named(tmp_path):
    app, p, ws = _app(tmp_path)
    WorkflowStore(p.engine).save("Weekly tidy", [{"type": "noop"}], "first words")
    p.sentinels.add("Inbox folder", path=str(ws), task="sort what lands")
    out = _reply(app, "turn-wf", [("workflow_update", {"name": "Weekly tidy", "description": "second words"}),
                                  ("sentinel_update", {"name": "Inbox folder", "enabled": False})],
                 words="re-describe my workflow and pause the watcher")
    assert out["tools_used"] == ["workflow_update", "sentinel_update"], out
    client = TestClient(app)
    rows = _record_rows(client, "turn-wf")
    assert len(rows) == 2, rows
    r = client.patch("/workflows/Weekly tidy", json={"description": "third words"})
    assert r.status_code == 200, r.text
    r = client.patch("/sentinels/Inbox folder", json={"task": "sort and file what lands"})
    assert r.status_code == 200, r.text

    body = client.post("/changes/undo", json={"action_ids": [r["id"] for r in rows]}).json()
    assert body["reverted"] == [] and len(body["skipped"]) == 2, body
    assert all("changed again since" in s["reason"] for s in body["skipped"]), body
    assert WorkflowStore(p.engine).get("Weekly tidy").description == "third words"
    w = p.sentinels.get("Inbox folder")
    assert w.task == "sort and file what lands" and w.enabled is False, "left as the person set it"


def test_a_renamed_workflow_is_judged_by_its_new_name(tmp_path):
    app, p, _ws = _app(tmp_path)
    store = WorkflowStore(p.engine)
    store.save("Weekly tidy", [{"type": "noop"}], "first words")
    store.save("Daily tidy", [{"type": "noop"}], "day words")
    out = _reply(app, "turn-rn", [("workflow_update", {"name": "Weekly tidy", "new_name": "Weekly sweep"}),
                                  ("workflow_update", {"name": "Daily tidy", "new_name": "Daily sweep"})],
                 words="rename both")
    assert out["tools_used"] == ["workflow_update", "workflow_update"], out
    client = TestClient(app)
    rows = _record_rows(client, "turn-rn")
    assert len(rows) == 2, rows
    # The person re-describes one of them, under its new name.
    r = client.patch("/workflows/Weekly sweep", json={"description": "the person's words"})
    assert r.status_code == 200, r.text
    body = client.post("/changes/undo", json={"action_ids": [r["id"] for r in rows]}).json()
    assert len(body["reverted"]) == 1 and len(body["skipped"]) == 1, body
    assert "Weekly" in json.dumps(body["skipped"]), body
    assert store.get("Weekly sweep").description == "the person's words" and store.get("Weekly tidy") is None
    assert store.get("Daily tidy") is not None and store.get("Daily sweep") is None, "the other goes back"


def test_the_undo_of_a_pause_still_goes_back_when_only_its_reports_changed_since(tmp_path):
    """Idea 39's rule: the Undo of a pause never writes back where the
    schedule reports, so a change to that alone is no change it would undo."""
    from iron_jarvis.agents.chat_delivery import set_report_target

    app, p, _ws = _app(tmp_path)
    p.scheduler.add_task(SCHEDULE, "0 9 * * 1", kind="workflow", payload={"workflow": "weekly"},
                         chat_thread_id="chat-reports")
    out = _reply(app, "turn-pause", [("schedule_update", {"name": SCHEDULE, "enabled": False})], words="pause it")
    assert out["tools_used"] == ["schedule_update"], out
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-pause")
    rec = p.scheduler.get(SCHEDULE)
    assert rec.chat_thread_id == "chat-reports"
    set_report_target(p.engine, "schedule", rec.id, "")  # the person's Stop reporting, since
    assert p.scheduler.get(SCHEDULE).chat_thread_id == ""
    body = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert [x["id"] for x in body["reverted"]] == [row["id"]], body
    rec = p.scheduler.get(SCHEDULE)
    assert rec.enabled is True and rec.chat_thread_id == "", "back on; its reports stay stopped"


def test_a_row_from_before_is_put_back_as_before(tmp_path):
    app, p, _ws = _app(tmp_path)
    _schedule(p)
    out = _reply(app, "turn-old", [("schedule_update", {"name": SCHEDULE, "cron": "0 10 * * 1"})], words="move it")
    assert out["tools_used"] == ["schedule_update"], out
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-old")
    with session_scope(p.engine) as db:  # the row as a version before the review wrote it
        j = db.get(UndoJournal, row["id"])
        meta = json.loads(j.pre_inline)
        assert meta.pop("left", None) is not None, meta
        j.pre_inline = json.dumps(meta)
        db.add(j)
        db.commit()
    body = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert [x["id"] for x in body["reverted"]] == [row["id"]], body
    assert _cron(p) == "0 9 * * 1"
