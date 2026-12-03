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

* a reply's schedule the person changed since on the Schedules page is
  named in the one sentence of RULE 2 ("… is no longer as this change left
  it, so it is left as it is", ``records.MOVED_WORDS``) and left as the
  person set it, while the reply's file still goes back; the single Undo
  says the same, by name;
* a reply's two changes to one schedule go back newest first, to how it was
  before the reply, when nothing changed since;
* a schedule a reply made and the person changed since is kept, and named;
* a workflow re-described and a watcher paused, then changed on their pages,
  are kept and named;
* the Undo of a pause still goes back when only where it reports changed
  since (idea 39's rule: that Undo never writes the reports back);
* a row written before ``left`` existed is put back as before.

Review 4:

* a destination a reply added still goes after one press of Send test (the
  test's result on the row is bookkeeping, never the person's change);
* a schedule a reply made and then removed with no recorded removal is
  never said to come back: there is nothing to take away, in true words,
  refused at the press and still offered (never marked for good);
* a rule (keyed by its id) a change made and the person removed since is
  named by its name, never its id;
* a new chat's first reply's schedule still goes when the page's link lands
  after the call (the app's own step points it at the chat), while a person
  who pointed it at another chat since is still named.
"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import UndoJournal
from iron_jarvis.settings import records as R
from iron_jarvis.workflows.store import WorkflowStore
from tests.test_leap40b_turn_changes import THREAD, _app, _changes, _edit, _rows, _Scripted, _stream_done

SCHEDULE = "Monday report"


def _reply(app, turn: str, calls: list[tuple[str, dict]], words: str = "change my schedule and fix the note",
           *, thread: str = THREAD) -> dict:
    """One chat reply through the REAL stream lane, with its own turn."""
    model = _Scripted(calls)
    app.state.platform.providers.get = lambda prov, m=None, _m=model: _m
    body = {
        "messages": [{"role": "user", "content": words}],
        "auto_tools": True,
        "approval_mode": "approve_for_me",
        "tools": ["edit_file", "schedule_update", "schedule_create", "workflow_update", "sentinel_update",
                  "channel_connect"],
        "turn_id": turn,
        "thread_id": thread,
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
    assert skip["id"] == sched["id"] and skip["reason"] == R.MOVED_REASON, skip
    assert "Not put back:" in body["words"], body["words"]
    assert _cron(p) == "0 17 * * 5", "the person's later edit stands"
    assert (ws / "note.txt").read_text(encoding="utf-8") == "n0\n"
    # The single Undo refuses too, naming the schedule.
    r = client.post(f"/undo/{sched['id']}")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == f"The schedule “{SCHEDULE}” {R.MOVED_WORDS}.", r.text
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
    assert all(s["reason"] == R.MOVED_REASON for s in body["skipped"]), body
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


# --------------------------------------------------------------------------- #
# Review 4.
# --------------------------------------------------------------------------- #


def test_a_destination_a_reply_added_still_goes_after_a_send_test(tmp_path, monkeypatch):
    """Send test writes its result on the destination's row: the app's own
    bookkeeping, so the reply's Undo still removes the destination."""
    app, p, _ws = _app(tmp_path)
    out = _reply(app, "turn-dest", [("channel_connect", {"name": "Phone", "type": "telegram",
                                                         "chat_id": "100200300"})],
                 words="send my alerts to my phone")
    assert out["tools_used"] == ["channel_connect"], out
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-dest")
    assert "Phone" in (p.config.comm.get("channels") or {})
    # The person presses Send test on Settings > Notifications (no network).
    monkeypatch.setattr(p.notifier, "notify", lambda message, names=None: {n: {"ok": True} for n in names or []})
    r = client.post("/comm/channels/Phone/test")
    assert r.status_code == 200, r.text
    tested = (p.config.comm.get("channels") or {})["Phone"]
    assert tested.get("last_test_ok") is True and tested.get("last_test_at"), tested

    body = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    assert "Phone" not in (p.config.comm.get("channels") or {}), "the destination the reply added is removed"


def test_a_schedule_a_reply_made_and_removed_since_is_never_said_to_come_back(tmp_path):
    """The Undo of a create only removes: it can never bring the record back,
    so a record removed since with no recorded removal (a removal the
    journal keeps is RULE 1's newer change: ``test_leap40b_undo_rules.py``)
    is said to be gone, in true words, at the press, and stays offered."""
    app, p, _ws = _app(tmp_path)
    made = "Friday digest"
    out = _reply(app, "turn-gone", [("schedule_create", {"name": made, "cron": "0 8 * * 5",
                                                          "task": "write the digest"})])
    assert out["tools_used"] == ["schedule_create"], out
    client = TestClient(app)
    (row,) = _record_rows(client, "turn-gone")
    assert p.scheduler.remove(made), "removed with no recorded removal"
    assert p.scheduler.get(made) is None

    body = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert body["reverted"] == [] and [s["id"] for s in body["skipped"]] == [row["id"]], body
    (skip,) = body["skipped"]
    assert skip["reason"] == "it was removed since, so there was nothing to take away", skip
    assert "bring it back" not in body["words"], body["words"]
    assert "Not put back:" in body["words"], body["words"]
    r = client.post(f"/undo/{row['id']}")
    assert r.status_code == 409, r.text
    detail = r.json()["detail"]
    assert made in detail and "nothing to take away" in detail and "bring it back" not in detail, detail
    assert p.scheduler.get(made) is None, "nothing came back"
    # Never marked can't-be-undone for good: refused at each press, still offered.
    assert [x["state"] for x in _record_rows(client, "turn-gone")] == ["can"]


def test_a_rule_a_reply_made_and_the_person_removed_since_is_named_by_its_name(tmp_path):
    """A rule is keyed by its id: the refusal names it by the name it had
    when the change made it, never by that id. Through the registry's own
    fill (``settle_left``) and the Undo's restore, on the real rule store
    (a rule from chat waits on its own switch, so no reply makes one here)."""
    import pytest

    from iron_jarvis.settings import records as R

    _app_, p, _ws = _app(tmp_path)
    rule = p.reflex.add(name="Sort new notes", source="webhook", match="notes-in", action="session",
                        task_template="sort the note")
    row = {"kind": R.RECORD_RESTORE, "pre_inline": json.dumps(
        {"record": "reflex", "name": rule.id, "prior": None, "change_id": "rec-40b-rule"})}
    R.settle_left(p, row)
    meta = json.loads(row["pre_inline"])
    assert isinstance(meta.get("left"), str) and meta.get("left_name") == "Sort new notes", meta
    assert p.reflex.remove(rule.id)
    with pytest.raises(R.RecordError) as err:
        R.restore(p, meta)
    words = str(err.value)
    assert "“Sort new notes”" in words and "nothing to take away" in words, words
    assert rule.id not in words and "bring it back" not in words, words


def _saved_chat(p, title: str = "Weekly plans") -> str:
    from iron_jarvis.core.models import ChatThreadRecord

    rec = ChatThreadRecord(title=title, messages_json=json.dumps([{"role": "user", "content": "plan my week"}]))
    with session_scope(p.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def _first_reply_then_late_link(app, p, made: str) -> tuple[TestClient, str, dict]:
    """A NEW chat's first reply (no chat id yet) makes a schedule; the
    page's link lands after the call and points it at the chat. The turn's
    id is new each time: the links a turn waits on live in the process
    (``chat_delivery._LINKED_TURNS``), shared by every test in a worker."""
    import uuid

    turn = f"turn-late-{uuid.uuid4().hex[:12]}"
    out = _reply(app, turn, [("schedule_create", {"name": made, "cron": "0 8 * * 1",
                                                   "task": "plan the week"})],
                 words="plan my week every Monday", thread="")
    assert out["tools_used"] == ["schedule_create"], out
    assert p.scheduler.get(made).chat_thread_id == "", "no chat named yet"
    chat = _saved_chat(p)
    client = TestClient(app)
    r = client.post(f"/chat/turns/{turn}/thread", json={"thread_id": chat})
    assert r.status_code == 200, r.text
    assert r.json()["reports_linked"] == 1, r.json()
    assert p.scheduler.get(made).chat_thread_id == chat
    (row,) = [x for x in _rows(_changes(client, turn, thread=chat)) if x["kind"] == "record"]
    return client, chat, row


def test_a_new_chats_first_replys_schedule_still_goes_after_a_late_link(tmp_path):
    app, p, _ws = _app(tmp_path)
    made = "Monday plan"
    client, _chat, row = _first_reply_then_late_link(app, p, made)
    body = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert [x["id"] for x in body["reverted"]] == [row["id"]] and body["skipped"] == [], body
    assert p.scheduler.get(made) is None, "the schedule the reply made is removed"


def test_a_new_chats_first_replys_schedule_pointed_elsewhere_since_is_still_named(tmp_path):
    """Only the link's own chat is the app's step: a person who pointed the
    schedule's reports at another chat since changed it, and it is kept."""
    from iron_jarvis.agents.chat_delivery import set_report_target

    app, p, _ws = _app(tmp_path)
    made = "Monday plan"
    client, _chat, row = _first_reply_then_late_link(app, p, made)
    other = _saved_chat(p, title="Other plans")
    assert set_report_target(p.engine, "schedule", p.scheduler.get(made).id, other).get("ok")
    body = client.post("/changes/undo", json={"action_ids": [row["id"]]}).json()
    assert body["reverted"] == [] and [s["id"] for s in body["skipped"]] == [row["id"]], body
    assert body["skipped"][0]["reason"] == R.MOVED_REASON, body
    assert p.scheduler.get(made).chat_thread_id == other, "left as the person set it"
