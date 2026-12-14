"""Next leaps 40-c (master plan R5.33, idea 40 "Rewind the day"): the day as
it happened.

``GET /changes/day?date=&story=1`` reads the day's ``eventrecord`` rows
(run starts and ends, a schedule's fires, a workflow's end, the reports of
idea 39) through the one audit timeline (``eval.observability.AuditTimeline``,
what ``GET /audit`` reads), the chat replies (their usage rows), and 40-a's
changes and what cannot be undone, as ONE list in time order (``story``,
oldest first), each entry linked to its chat or run, the changes in place by
their ids. Chat's ``changes_list`` with ``story: true`` tells the model the
same list, names only, a Local only chat's or run's name withheld from a turn
that may not recall it. "What did you do today?" arms it.

Through the real daemon (``create_app``), the real write tool and the real
registry; the day is pinned by stamping the rows' times (an injected clock,
never a sleep).
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, ChatThreadRecord, EventRecord, Session, SessionStatus, ToolInvocation
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon import doors
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers import egress
from iron_jarvis.settings import records_day as RD
from iron_jarvis.settings import records_history as H
from iron_jarvis.settings import records_story as RS
from tests.test_chat_history_tools_v14350 import _ctx
from tests.test_leap40a_day_changes import _app, _local_utc, _run, _sent, _stamp, _write

_N = {"n": 0}


def _event(p, etype: str, at, *, session_id: str | None = None, **payload) -> str:
    """One persisted event at *at* (the event log's own row)."""
    _N["n"] += 1
    eid = f"evt_story_{_N['n']}"
    with session_scope(p.engine) as db:
        db.add(EventRecord(id=eid, type=etype, session_id=session_id,
                           payload_json=json.dumps(payload), created_at=at))
        db.commit()
    return eid


def _ended(p, sid: str, at, status=SessionStatus.COMPLETED, outcome: str | None = "completed") -> None:
    """The run *sid* ended at *at*: its row, and the event the orchestrator
    publishes then."""
    with session_scope(p.engine) as db:
        s = db.get(Session, sid)
        s.status = status
        s.outcome = outcome
        s.finished_at = at
        db.add(s)
        db.commit()
    _event(p, "session.completed", at, session_id=sid, status=status.value, summary="", origin=None,
           project_id=None, outcome=outcome, chat_thread_id=None)


def _started(p, task: str, at, **kw) -> str:
    sid = _run(p, task, at=at, **kw)
    _event(p, "session.created", at, session_id=sid, task=task, agent="builder", workspace="")
    return sid


def _chat(p, tid: str, title: str, *, local_only: bool = False, surface: str = "chat") -> None:
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id=tid, title=title, surface=surface,
                                setup_json=json.dumps({"local_only": True}) if local_only else ""))
        db.commit()


def _asked(p, tid: str, at, *, label: str = "") -> None:
    """One chat reply's usage row (both lanes write one per reply)."""
    with session_scope(p.engine) as db:
        db.add(AgentRun(session_id="chat", thread_id=tid, result=label, created_at=at,
                        finished_at=at + timedelta(seconds=40)))
        db.commit()


async def _seed(tmp_path):
    app, p = _app(tmp_path)
    day = RD.today_local()
    at = lambda h, m=0, s=0: _local_utc(day, h, m, s)  # noqa: E731
    ws = tmp_path / "reports"
    ws.mkdir()
    # 2:00 am: the schedule "Nightly backup" fired a run (its origin names it).
    nightly = _started(p, "back up the books", at(2, 0), origin="schedule:Nightly backup", ws=tmp_path / "backups")
    w3 = await _write(p, tmp_path / "backups", nightly, "backup.log", "ok\n")
    _stamp(p, [w3], at(2, 1))
    _ended(p, nightly, at(2, 3))
    # 2:04 am: a report came into the chat "Supplier prices" (idea 39).
    _chat(p, "chat_sp", "Supplier prices")
    _event(p, "chat.thread_updated", at(2, 4), thread_id="chat_sp", who="report", entries=1)
    # an ordinary reply's write-home is not a report
    _event(p, "chat.thread_updated", at(2, 6), thread_id="chat_sp", who="daemon", entries=1)
    # 9:00 and 9:02: two replies in that chat, then the change one made.
    _asked(p, "chat_sp", at(9, 0))
    _asked(p, "chat_sp", at(9, 2))
    _asked(p, "chat_sp", at(9, 3), label="summary")  # a summary's row is no reply
    up = tmp_path / "uploads"
    w4 = await _write(p, up, "chat", "notes.txt", "a note\n")
    _stamp(p, [w4], at(9, 5))
    with session_scope(p.engine) as db:  # 40-b stamps the reply's chat on its call
        inv = db.get(ToolInvocation, w4)
        inv.thread_id = "chat_sp"
        db.add(inv)
        db.commit()
    # 10:00 the run "Tidy the quarterly reports": a change, a message sent.
    run = _started(p, "Tidy the quarterly reports", at(10, 0), ws=ws)
    w1 = await _write(p, ws, run, "report.txt", "second draft\n")
    _stamp(p, [w1], at(10, 5))
    sent = _sent(p, run, "notify", at(10, 6))
    _ended(p, run, at(10, 20), outcome="needs_you")
    # a helper's run is part of its lead's, never an entry of its own
    helper = _started(p, "check the totals", at(10, 1), ws=ws)
    with session_scope(p.engine) as db:
        db.add(AgentRun(session_id=helper, parent_id="run_lead"))
        db.commit()
    # 11:00 a workflow's step runs, and the workflow ends at 11:10.
    _started(p, "step one", at(11, 0), origin="workflow:Weekly tidy", ws=ws)
    _event(p, "workflow.completed", at(11, 10), workflow="Weekly tidy", status="completed", run_id="wfr_1")
    # a run that began yesterday and ended today, and one still going.
    overnight = _started(p, "Overnight import", at(0, 0) - timedelta(hours=1), ws=ws)
    _ended(p, overnight, at(0, 30), status=SessionStatus.FAILED, outcome=None)
    going = _started(p, "Long tidy", at(16, 0), ws=ws)
    # yesterday's run is not today's, nor one that starts at the stroke of
    # midnight tonight (the timeline's own "until" holds that second)
    _started(p, "Yesterday's sort", at(12, 0) - timedelta(days=1), ws=ws)
    _started(p, "Midnight sort", RD.day_bounds(day)[1], ws=ws)
    return SimpleNamespace(app=app, p=p, day=day, run=run, nightly=nightly, helper=helper, going=going,
                           overnight=overnight, ids=dict(w1=w1, w3=w3, w4=w4, sent=sent))


def _story(client, **q):
    r = client.get("/changes/day", params={"date": "today", "story": "1", **q})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.asyncio
async def test_a_seeded_day_reads_back_as_one_ordered_list_with_its_changes_in_place(tmp_path):
    s = await _seed(tmp_path)
    body = _story(TestClient(s.app))
    story = body["story"]
    kinds = [(e["kind"], e["ref"]) for e in story]
    assert kinds == [
        ("run", s.overnight),        # 12:30 am: ended today (began yesterday)
        ("run", s.nightly),          # 2:00 am: the schedule's run
        ("change", s.ids["w3"]),     # 2:01 am: its change, in place
        ("report", "chat_sp"),       # 2:04 am: the report
        ("asked", "chat_sp"),        # 9:00 to 9:02 am: two replies, one entry
        ("change", s.ids["w4"]),     # 9:05 am: the change a reply made
        ("run", s.run),              # 10:00 am
        ("change", s.ids["w1"]),     # 10:05 am
        ("cannot", s.ids["sent"]),   # 10:06 am: a message sent
        ("workflow", "wfr_1"),       # 11:10 am: the workflow, not its step
        ("run", s.going),            # 4:00 pm: still going
    ], kinds
    ats = [e["at"] for e in story]
    assert ats == sorted(ats), ats
    by = {e["ref"]: e for e in story if e["kind"] not in ("asked", "report")}
    asked = [e for e in story if e["kind"] == "asked"][0]
    report = [e for e in story if e["kind"] == "report"][0]
    # each linked to its chat or run
    assert by[s.run]["href"] == f"/sessions/{s.run}"
    assert by[s.nightly]["href"] == f"/sessions/{s.nightly}"
    assert asked["href"] == "/chat?thread=chat_sp" and report["href"] == "/chat?thread=chat_sp"
    assert by["wfr_1"]["href"] == "/workflows"
    # the words, and the ledger's verdict on each run
    assert by[s.nightly]["words"] == "The schedule “Nightly backup” ran" and by[s.nightly]["ending"] == "Done"
    assert by[s.run]["words"] == "The run “Tidy the quarterly reports” started"
    assert by[s.run]["ending"] == "Needs you"
    assert by[s.overnight]["words"] == "The run “Overnight import” finished" and by[s.overnight]["ending"] == "Failed"
    assert by[s.going]["ending"] == "Still going"
    assert asked["words"] == "You asked in “Supplier prices”"
    assert asked["count"] == 2 and asked["clock"] != asked["last_clock"]
    assert report["words"] == "A report came into “Supplier prices”"
    assert by["wfr_1"]["words"] == "The workflow “Weekly tidy” ran" and by["wfr_1"]["ending"] == "Done"
    # the changes in place are 40-a's own rows (Undo, Before and after)
    in_groups = {r["id"] for g in body["groups"] for r in g["rows"]}
    assert {s.ids["w1"], s.ids["w3"], s.ids["w4"]} <= in_groups
    assert by[s.ids["w1"]]["state"] == "can" and by[s.ids["w1"]]["href"] == f"/sessions/{s.run}"
    assert by[s.ids["w4"]]["href"] == "/chat?thread=chat_sp"  # the reply's own chat
    assert by[s.ids["sent"]]["why"] == RD.SENT_WHY
    # nobody's name is the helper's, nor yesterday's run
    text = json.dumps(story)
    assert s.helper not in text and "check the totals" not in text and "Yesterday" not in text
    assert "Midnight sort" not in text
    assert body["story_more"] is False


@pytest.mark.asyncio
async def test_without_story_the_day_is_40a_s_as_before(tmp_path):
    s = await _seed(tmp_path)
    r = TestClient(s.app).get("/changes/day", params={"date": "today"})
    assert r.status_code == 200, r.text
    assert "story" not in r.json()
    assert {"groups", "cannot", "count", "more", "cleared"} <= set(r.json())


@pytest.mark.asyncio
async def test_a_day_over_the_cap_keeps_the_newest_and_says_so(tmp_path, monkeypatch):
    s = await _seed(tmp_path)
    monkeypatch.setattr(RS, "STORY_MAX", 3)
    body = _story(TestClient(s.app))
    assert [e["kind"] for e in body["story"]] == ["cannot", "workflow", "run"]
    assert body["story_more"] is True


def test_a_schedule_run_is_named_by_its_schedule_from_its_origin(tmp_path):
    """The run a schedule fires carries ``origin = "schedule:<name>"``; before
    40-c its changes read under the run's task, never the schedule's name."""
    app, p = _app(tmp_path)
    sid = _run(p, "back up the books", at=_local_utc(RD.today_local(), 2, 0), origin="schedule:Nightly backup",
               ws=tmp_path)
    with session_scope(p.engine) as db:
        src = RD.sources_for(db, [sid], engine=p.engine)[sid]
    assert src["kind"] == "schedule" and src["name"] == "Nightly backup", src


@pytest.mark.asyncio
async def test_changes_list_story_tells_the_same_list_names_only_local_only_withheld(tmp_path):
    app, p = _app(tmp_path)
    day = RD.today_local()
    at = lambda h, m=0: _local_utc(day, h, m)  # noqa: E731
    ws = tmp_path / "ws"
    _chat(p, "chat_sp", "Supplier prices")
    _asked(p, "chat_sp", at(9, 0))
    sort = _started(p, "Sort the inbox", at(10, 0), ws=ws)
    w_sort = await _write(p, ws, sort, "inbox.txt", "sorted\n")
    _stamp(p, [w_sort], at(10, 2))
    _ended(p, sort, at(10, 9))
    _chat(p, "chat_lo", "Hartley garden", local_only=True)
    _asked(p, "chat_lo", at(11, 0))
    secret = _started(p, "Hartley pond survey", at(12, 0), ws=ws, options={"local_only": True})
    w_secret = await _write(p, ws, secret, "hartley-plans.txt", "x\n")
    _stamp(p, [w_secret], at(12, 5))
    _ended(p, secret, at(12, 10))
    _event(p, "chat.thread_updated", at(13, 0), thread_id="chat_lo", who="report", entries=1)
    listing = p.registry.get("changes_list")
    res = await listing.execute({"story": True}, _ctx(p, tmp_path))
    assert res.ok, res.error
    out = res.output
    told = out + json.dumps(res.data)
    assert "Hartley" not in told and "hartley" not in told, out
    lines = out.splitlines()
    first = next(i for i, line in enumerate(lines) if "You asked in “Supplier prices”" in line)
    ran = next(i for i, line in enumerate(lines) if "The run “Sort the inbox” started" in line)
    change = next(i for i, line in enumerate(lines) if w_sort in line)
    lo_chat = next(i for i, line in enumerate(lines) if RS.LOCAL_CHAT_ASKED in line)
    lo_run = next(i for i, line in enumerate(lines) if RS.LOCAL_RUN_STARTED in line)
    lo_change = next(i for i, line in enumerate(lines) if w_secret in line)
    lo_report = next(i for i, line in enumerate(lines) if RS.LOCAL_REPORT in line)
    assert first < ran < change < lo_chat < lo_run < lo_change < lo_report, out
    assert H.LOCAL_WORK_WORDS in lines[lo_change] or "Local only" in lines[lo_change], out
    assert res.data["story"] and all("href" not in e for e in res.data["story"]), res.data
    # A turn that may recall Local only work (a Local only chat's own) is told the names.
    with egress.local_only_scope(True):
        mine = await listing.execute({"story": True}, _ctx(p, tmp_path))
    assert mine.ok, mine.error
    assert "“Hartley garden”" in mine.output and "“Hartley pond survey”" in mine.output, mine.output
    # The person's own page names them.
    page = TestClient(app).get("/changes/day", params={"date": "today", "story": "1"}).json()
    assert "Hartley garden" in json.dumps(page["story"]) and "Hartley pond survey" in json.dumps(page["story"])


@pytest.mark.asyncio
async def test_an_unreadable_local_only_list_withholds_every_chats_name(tmp_path, monkeypatch):
    """Fail closed: when the Local only chats cannot be read, no chat's or
    run's name reaches a turn that may not recall Local only work."""
    app, p = _app(tmp_path)
    day = RD.today_local()
    _chat(p, "chat_sp", "Supplier prices")
    _asked(p, "chat_sp", _local_utc(day, 9, 0))
    sid = _started(p, "Sort the inbox", _local_utc(day, 10, 0), ws=tmp_path / "ws")
    _ended(p, sid, _local_utc(day, 10, 5))
    monkeypatch.setattr(egress, "local_only_thread_ids", lambda engine: None)
    res = await p.registry.get("changes_list").execute({"story": True}, _ctx(p, tmp_path))
    assert res.ok, res.error
    assert "Supplier prices" not in res.output and "Sort the inbox" not in res.output, res.output
    assert RS.LOCAL_CHAT_ASKED in res.output and RS.LOCAL_RUN_STARTED in res.output, res.output


@pytest.mark.asyncio
async def test_story_reads_a_whole_day_never_one_run_or_one_kind(tmp_path):
    app, p = _app(tmp_path)
    listing = p.registry.get("changes_list")
    for args in ({"story": True, "run": "the 3 pm run"}, {"story": True, "kind": "file"}):
        res = await listing.execute(args, _ctx(p, tmp_path))
        assert res.ok is False and "whole day" in (res.error or ""), (args, res.error)
    empty = await listing.execute({"story": True, "date": "yesterday"}, _ctx(p, tmp_path))
    assert empty.ok and "Nothing is recorded" in empty.output, empty.output


def test_the_chat_door_opens_the_day_in_order(tmp_path):
    today = RD.today_local()
    story = doors.door_for("changes_list", SimpleNamespace(data={"story": True, "date": today.isoformat()}))
    assert story == {"href": "/activity?view=day&order=time", "label": "See your day on Activity"}
    older = (today - timedelta(days=1)).isoformat()
    door = doors.door_for("changes_list", SimpleNamespace(data={"story": True, "date": older}))
    assert door["href"] == f"/activity?view=day&order=time&date={older}"
    # never a tool's text as an address
    bad = doors.door_for("changes_list", SimpleNamespace(data={"story": True, "date": "2026-1-1&x=/evil"}))
    assert bad["href"] == "/activity?view=day&order=time"
    plain = doors.door_for("changes_list", SimpleNamespace(data={"date": today.isoformat()}))
    assert plain == {"href": "/activity?view=day", "label": "See your day on Activity"}


@pytest.fixture(scope="module")
def lane(tmp_path_factory):
    home = tmp_path_factory.mktemp("story-arming") / "home"
    return SimpleNamespace(platform=create_app(str(home)).state.platform)


@pytest.mark.parametrize("text", [
    "What did you do today?",
    "what have you done today",
    "what did jarvis get done this morning?",
    "walk me through my day",
    "show me my day as it happened",
    "what did you do yesterday?",
    "what have you been up to today?",
])
def test_what_did_you_do_today_arms_the_day_list(lane, text):
    assert "changes_list" in set(CT.settings_ask_tools(lane, text, [], [])), text


@pytest.mark.parametrize("text", [
    "what should I do today?",
    "what did my team do today?",
    "what did the client do yesterday?",
    "how was your day?",
])
def test_an_everyday_question_about_a_day_arms_no_list(lane, text):
    assert "changes_list" not in set(CT.settings_ask_tools(lane, text, [], [])), text
