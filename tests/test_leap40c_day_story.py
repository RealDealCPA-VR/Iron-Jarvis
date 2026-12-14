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

import ast
import asyncio
import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, ChatThreadRecord, EventRecord, Session, SessionStatus, ToolInvocation
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon import doors
from iron_jarvis.daemon import mcp_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers import egress
from iron_jarvis.settings import records_day as RD
from iron_jarvis.settings import records_history as H
from iron_jarvis.settings import records_story as RS
from iron_jarvis.workflows.engine import PART_FAILED_STATUS
from iron_jarvis.workflows.models import WorkflowRunRecord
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
    # 40-c review: each change names its place for the page: the reply's own
    # chat by its title, else the run (a schedule's run by its schedule)
    assert by[s.ids["w4"]]["place"] == "Supplier prices"
    assert by[s.ids["w1"]]["place"] == "Tidy the quarterly reports"
    assert by[s.ids["w3"]]["place"] == "Nightly backup" and by[s.ids["w3"]]["href"] == f"/sessions/{s.nightly}"
    assert by[s.ids["sent"]]["why"] == RD.SENT_WHY
    # nobody's name is the helper's, nor yesterday's run
    text = json.dumps(story)
    assert s.helper not in text and "check the totals" not in text and "Yesterday" not in text
    assert "Midnight sort" not in text
    assert body["story_more"] is False
    assert body["story_unread"] is False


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
    # 40-c review: a report and a workflow (with its own record, not Local only)
    _event(p, "chat.thread_updated", _local_utc(day, 10, 30), thread_id="chat_sp", who="report", entries=1)
    _workflow_run(p, "wfr_plain", "Weekly tidy")
    _event(p, "workflow.completed", _local_utc(day, 10, 40), workflow="Weekly tidy", status="completed",
           run_id="wfr_plain")
    monkeypatch.setattr(egress, "local_only_thread_ids", lambda engine: None)
    res = await p.registry.get("changes_list").execute({"story": True}, _ctx(p, tmp_path))
    assert res.ok, res.error
    told = res.output + json.dumps(res.data)
    for name in ("Supplier prices", "Sort the inbox", "Weekly tidy"):
        assert name not in told, (name, res.output)
    for words in (RS.LOCAL_CHAT_ASKED, RS.LOCAL_RUN_STARTED, RS.LOCAL_REPORT, RS.WORKFLOW_UNNAMED):
        assert words in res.output, (words, res.output)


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


def _thread(p, ids: list[str], tid: str) -> None:
    """40-b stamps the reply's chat on each call it made."""
    with session_scope(p.engine) as db:
        for aid in ids:
            inv = db.get(ToolInvocation, aid)
            inv.thread_id = tid
            db.add(inv)
        db.commit()


@pytest.mark.asyncio
async def test_each_call_that_cannot_be_undone_sits_at_its_own_time_and_links_its_own_chat(tmp_path):
    """40-c review: 40-a folds a source's calls of one tool and reason across
    the WHOLE day into one row stamped with its newest call, and every chat's
    calls under one source ("chat"). As it happened, each call sits at its own
    time, linked to its own reply's chat (40-b's stamp) or its run, with its
    own Local only test; calls with nothing else between them, of one place,
    tool and reason, are one entry from the first's time to the last's."""
    app, p = _app(tmp_path)
    day = RD.today_local()
    at = lambda h, m=0, s=0: _local_utc(day, h, m, s)  # noqa: E731
    ws = tmp_path / "ws"
    _chat(p, "chat_a", "Supplier prices")
    _chat(p, "chat_c", "Weekend plans")
    _chat(p, "chat_b", "Shop list")
    _chat(p, "chat_lo", "Hartley garden", local_only=True)
    _chat(p, "chat_y", "Late notes")
    # 12:05 am a reply asked before midnight (yesterday) sent a message
    _asked(p, "chat_y", at(0, 0) - timedelta(minutes=1))
    y = _sent(p, "chat", "notify", at(0, 5))
    _thread(p, [y], "chat_y")
    # 9:00 two chats asked at once; each reply sent a message (nothing between the sends)
    _asked(p, "chat_a", at(9, 0))
    _asked(p, "chat_c", at(9, 0, 30))
    a = _sent(p, "chat", "notify", at(9, 1))
    c = _sent(p, "chat", "notify", at(9, 1, 30))
    _thread(p, [a], "chat_a")
    _thread(p, [c], "chat_c")
    # 10:00 a run sends early; at noon it types three times in a row, then
    # changes a file, then types again; at 3 pm it sends again
    run = _started(p, "Tidy the reports", at(10, 0), ws=ws)
    early = _sent(p, run, "notify", at(10, 6))
    typed = [_sent(p, run, "pane_send", at(12, 0)), _sent(p, run, "pane_send", at(12, 1)),
             _sent(p, run, "pane_send", at(12, 2))]
    w = await _write(p, ws, run, "notes.txt", "x\n")
    _stamp(p, [w], at(12, 3))
    again = _sent(p, run, "pane_send", at(12, 4))
    late = _sent(p, run, "notify", at(15, 0))
    _ended(p, run, at(15, 5))
    # 1 pm a Local only chat's reply sends; 5 pm another chat's reply sends
    _asked(p, "chat_lo", at(13, 0))
    lo = _sent(p, "chat", "notify", at(13, 0, 20))
    _thread(p, [lo], "chat_lo")
    _asked(p, "chat_b", at(17, 0))
    b = _sent(p, "chat", "notify", at(17, 1))
    # 7:30 pm the same reply's chat sends again, nothing between: a fold
    # never leaves its hour, so it is an entry of its own at its own time
    b2 = _sent(p, "chat", "notify", at(19, 30))
    _thread(p, [b, b2], "chat_b")
    # 8:00 pm and 9:30 pm two replies in one chat, nothing between: two entries
    _asked(p, "chat_c", at(20, 0))
    _asked(p, "chat_c", at(21, 30))

    body = _story(TestClient(app))
    story = body["story"]
    got = [(e["kind"], e["ref"], e["clock"]) for e in story]
    assert got == [
        ("cannot", y, RD.clock(at(0, 5))),
        ("asked", "chat_a", RD.clock(at(9, 0))),
        ("asked", "chat_c", RD.clock(at(9, 0, 30))),
        ("cannot", a, RD.clock(at(9, 1))),
        ("cannot", c, RD.clock(at(9, 1, 30))),
        ("run", run, RD.clock(at(10, 0))),
        ("cannot", early, RD.clock(at(10, 6))),
        ("cannot", typed[0], RD.clock(at(12, 0))),
        ("change", w, RD.clock(at(12, 3))),
        ("cannot", again, RD.clock(at(12, 4))),
        ("asked", "chat_lo", RD.clock(at(13, 0))),
        ("cannot", lo, RD.clock(at(13, 0, 20))),
        ("cannot", late, RD.clock(at(15, 0))),
        ("asked", "chat_b", RD.clock(at(17, 0))),
        ("cannot", b, RD.clock(at(17, 1))),
        ("cannot", b2, RD.clock(at(19, 30))),
        ("asked", "chat_c", RD.clock(at(20, 0))),
        ("asked", "chat_c", RD.clock(at(21, 30))),
    ], got
    ats = [e["at"] for e in story]
    assert ats == sorted(ats), ats
    by = {e["ref"]: e for e in story if e["kind"] == "cannot"}
    # each linked to its own reply's chat, or its run, and named
    assert [(by[x]["href"], by[x]["place"]) for x in (y, a, c, lo, b)] == [
        ("/chat?thread=chat_y", "Late notes"),  # its chat asked nothing today: named all the same
        ("/chat?thread=chat_a", "Supplier prices"), ("/chat?thread=chat_c", "Weekend plans"),
        ("/chat?thread=chat_lo", "Hartley garden"), ("/chat?thread=chat_b", "Shop list"),
    ]
    for x in (early, typed[0], again, late):
        assert by[x]["href"] == f"/sessions/{run}" and by[x]["place"] == "Tidy the reports", by[x]
    # one send each, at its own time; the three typed in a row are one entry
    assert [by[x]["count"] for x in (y, a, c, early, again, late, lo, b, b2)] == [1] * 9
    assert by[b2]["href"] == "/chat?thread=chat_b"
    assert [e["count"] for e in story if e["kind"] == "asked" and e["ref"] == "chat_c"] == [1, 1, 1]
    assert by[typed[0]]["count"] == 3 and by[typed[0]]["last_clock"] == RD.clock(at(12, 2))
    assert by[typed[0]]["words"] == RD._times(by[again]["words"], 3)
    assert by[early]["why"] == RD.SENT_WHY and by[typed[0]]["why"] == RD.cannot_why("pane_send")
    # the Local only test is each call's own: only the Local only chat's send is withheld
    assert [by[x]["local_work"] for x in (a, c, early, lo, b)] == [False, False, False, True, False]
    assert H.LOCAL_WORK_WORDS in by[lo]["words_safe"] and by[b]["words_safe"] == by[b]["words"]
    assert all("_fold" not in e and "_did" not in e for e in story), story
    # By place is 40-a's as before: one folded row per source, tool and reason
    assert {c_["count"] for c_ in body["cannot"]} >= {2, 4}, body["cannot"]

    # A turn is told each at its own time, the run of three as a span, the
    # Local only chat's call withheld.
    told, _entries = RS.told_story(body, day, recall_local=False)
    lines = [line for line in told.splitlines() if "can't be undone" in line]
    assert [line.split(" — ", 1)[0] for line in lines] == [
        f"- {RD.clock(at(0, 5))}",
        f"- {RD.clock(at(9, 1))}", f"- {RD.clock(at(9, 1, 30))}", f"- {RD.clock(at(10, 6))}",
        f"- {RD.clock(at(12, 0))} to {RD.clock(at(12, 2))}", f"- {RD.clock(at(12, 4))}",
        f"- {RD.clock(at(13, 0, 20))}", f"- {RD.clock(at(15, 0))}", f"- {RD.clock(at(17, 1))}",
        f"- {RD.clock(at(19, 30))}",
    ], told
    assert H.LOCAL_WORK_WORDS in lines[6] and all(H.LOCAL_WORK_WORDS not in line for line in lines[:6] + lines[7:])
    assert "Hartley" not in told, told


@pytest.mark.asyncio
async def test_a_report_into_a_phone_conversation_is_said_as_a_report_and_listed(tmp_path):
    """40-c review: a phone conversation's report (39-c) is written by the
    comm store's ``append_report``, not ``chat_append``; its event now names
    the writer as a report too, so the day lists it like any chat's. An
    ordinary message into that conversation names none, as before."""
    from iron_jarvis.agents import chat_delivery as cd
    from iron_jarvis.comm.threads import CommThreadStore

    app, p = _app(tmp_path)
    said: list[tuple[str, dict]] = []

    class Bus:
        async def publish(self, type, payload=None, session_id=None):
            said.append((str(type), dict(payload or {})))

    store = CommThreadStore(p.engine, event_bus=Bus())
    thread = store.resolve("telegram", "1", "Val")
    store.append(thread.id, "user", "hello")
    line = cd.report_line({"kind": "schedule", "name": "Friday prices", "id": "sched_1", "words": "kept words",
                           "outcome": "Done", "key": "schedule:test:1"})
    assert line is not None
    assert store.append_report(thread.id, line)["appended"] == 1
    for _ in range(20):  # the store schedules each publish on the running loop
        if len(said) == 2:
            break
        await asyncio.sleep(0)
    assert [(t, pl.get("who")) for t, pl in said] == [
        ("chat.thread_updated", None), ("chat.thread_updated", RS.REPORT_WHO),
    ], said
    # The events as the log keeps them read back as ONE report into that chat.
    with session_scope(p.engine) as db:
        title = RS._named(db.get(ChatThreadRecord, thread.id).title)
    assert title, "a phone conversation has a title"
    _event(p, "chat.thread_updated", _local_utc(RD.today_local(), 9, 0), **said[0][1])  # a message: no entry
    _event(p, "chat.thread_updated", _local_utc(RD.today_local(), 9, 1), **said[1][1])
    story = _story(TestClient(app))["story"]
    assert [(e["kind"], e["ref"], e["words"], e["href"]) for e in story] == [
        ("report", thread.id, RS.REPORT.format(name=title), f"/chat?thread={quote(thread.id, safe='')}"),
    ], story


def _workflow_run(p, rid: str, name: str, *, status: str = "completed", local_only: bool = False,
                  chat: str = "") -> None:
    """A workflow run's own record (what ``WorkflowEngine.create_record`` writes)."""
    with session_scope(p.engine) as db:
        db.add(WorkflowRunRecord(id=rid, workflow_name=name, status=status, local_only=local_only,
                                 chat_thread_id=chat))
        db.commit()


def _told(p, tmp_path) -> str:
    async def go():
        res = await p.registry.get("changes_list").execute({"story": True}, _ctx(p, tmp_path))
        assert res.ok, res.error
        return res.output + json.dumps(res.data)

    return asyncio.run(go())


def test_a_local_only_workflow_is_never_named_to_a_turn_that_may_not_recall_it(tmp_path, monkeypatch):
    """40-c review: a workflow's run that is Local only by its OWN record (H-1:
    a Local only workflow, or one started inside Local only work) is withheld
    like a Local only chat's or run's, with or without a chat; a workflow whose
    record or the Local only list cannot be read is withheld too, and then
    nothing is claimed about it."""
    app, p = _app(tmp_path)
    day = RD.today_local()
    at = lambda h, m=0: _local_utc(day, h, m)  # noqa: E731
    _chat(p, "chat_lo", "Garden", local_only=True)
    _workflow_run(p, "wfr_lo", "Hartley pond tidy", local_only=True)              # no chat
    _event(p, "workflow.completed", at(11, 10), workflow="Hartley pond tidy", status="completed", run_id="wfr_lo")
    _workflow_run(p, "wfr_lochat", "Hartley beds", chat="chat_lo")              # its chat is
    _event(p, "workflow.completed", at(11, 20), workflow="Hartley beds", status="completed", run_id="wfr_lochat",
           chat_thread_id="chat_lo")
    _event(p, "workflow.completed", at(11, 30), workflow="Hartley gone", status="completed", run_id="wfr_pruned")
    _workflow_run(p, "wfr_plain", "Weekly tidy")
    _event(p, "workflow.completed", at(11, 40), workflow="Weekly tidy", status="completed", run_id="wfr_plain")
    out = _told(p, tmp_path)
    assert "Hartley" not in out, out
    lines = [line for line in out.splitlines() if line.startswith("- ")]
    assert [line.split(" — ", 1)[1] for line in lines] == [
        f"{RS.LOCAL_WORKFLOW} — Done",            # its own record says Local only
        f"{RS.LOCAL_WORKFLOW} — Done",            # its chat is Local only
        f"{RS.WORKFLOW_UNNAMED} — Done",          # no record to tell by: left out, nothing claimed
        "The workflow “Weekly tidy” ran — Done",
    ], out
    # A turn that may recall Local only work, and the person's own page, name them.
    with egress.local_only_scope(True):
        mine = _told(p, tmp_path)
    assert "“Hartley pond tidy”" in mine and "“Hartley beds”" in mine, mine
    page = TestClient(app).get("/changes/day", params={"date": "today", "story": "1"}).json()
    assert "Hartley pond tidy" in json.dumps(page["story"])
    # The Local only list cannot be read: every workflow's name is left out.
    monkeypatch.setattr(egress, "local_only_thread_ids", lambda engine: None)
    closed = _told(p, tmp_path)
    assert "Weekly tidy" not in closed and "Hartley" not in closed, closed
    monkeypatch.undo()
    # The run records cannot be read: the same.
    monkeypatch.setattr(RS, "_workflow_runs", lambda db, ids: None)
    unread = _told(p, tmp_path)
    assert "Weekly tidy" not in unread and "Hartley" not in unread, unread


def test_a_workflow_s_ending_is_in_the_vocabulary_s_words_from_its_own_record(tmp_path):
    """40-c review: a skipped failure ends a workflow run as the engine's
    ``completed_with_failures``; the day says **Part failed**, never the
    engine's words, and the run's own record wins over the event's word."""
    app, p = _app(tmp_path)
    day = RD.today_local()
    at = lambda h, m=0: _local_utc(day, h, m)  # noqa: E731
    for i, (status, said) in enumerate([("completed", "completed"), (PART_FAILED_STATUS, PART_FAILED_STATUS),
                                         ("failed", "failed"), ("cancelled", "cancelled"),
                                         (PART_FAILED_STATUS, "completed")]):
        _workflow_run(p, f"wfr_{i}", f"Tidy {i}", status=status)
        _event(p, "workflow.completed", at(9, i), workflow=f"Tidy {i}", status=said, run_id=f"wfr_{i}")
    _event(p, "workflow.completed", at(9, 9), workflow="Tidy gone", status=PART_FAILED_STATUS, run_id="wfr_gone")
    story = _story(TestClient(app))["story"]
    assert [e["ending"] for e in story if e["kind"] == "workflow"] == [
        "Done", "Part failed", "Failed", "Stopped", "Part failed", "Part failed",
    ], story
    assert "Completed with failures" not in json.dumps(story)
    assert RS._workflow_ending("running") == ""


def test_an_app_s_own_question_to_the_model_is_no_entry_of_what_you_asked(tmp_path):
    """40-c review: an extension's sampling call writes a chat usage row
    (``mcp_turn._bill``); it is labelled, so "What you asked" never lists it."""
    app, p = _app(tmp_path)
    route = SimpleNamespace(provider="mock", model="m",
                            response=SimpleNamespace(usage={"input_tokens": 5, "output_tokens": 2}))
    mcp_turn._bill(SimpleNamespace(platform=p), route)
    with session_scope(p.engine) as db:
        rows = [r for r in db.exec(select(AgentRun)) if r.session_id == "chat"]
    assert [r.result for r in rows] == [mcp_turn.SAMPLING_USAGE_LABEL], rows
    story = _story(TestClient(app))["story"]
    assert [e for e in story if e["kind"] == "asked"] == [], story


def test_every_chat_usage_row_says_whether_it_is_a_reply():
    """40-c review: "What you asked" (and the fix request's reply rows) read
    a chat usage row with no ``result`` as a person's reply. So EVERY writer
    of one passes ``reply_trust`` (the two reply lanes) or ``label`` (what the
    row was for). Every reference to ``_persist_chat_usage`` in the source is
    a call, or an argument of one, that is checked here."""
    root = Path(RS.__file__).resolve().parents[1]
    calls: list[tuple[str, int, set]] = []
    refs = covered = 0
    for path in sorted(root.rglob("*.py")):
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if "_persist_chat_usage" not in text:
            continue
        tree = ast.parse(text)
        named = lambda n: (isinstance(n, ast.Name) and n.id == "_persist_chat_usage") or (  # noqa: E731
            isinstance(n, ast.Attribute) and n.attr == "_persist_chat_usage")
        for node in ast.walk(tree):
            if named(node) and isinstance(getattr(node, "ctx", None), ast.Load):
                refs += 1
            if isinstance(node, ast.Call):
                hits = [n for n in [node.func, *node.args] if named(n)]
                if hits:
                    covered += len(hits)
                    calls.append((path.name, node.lineno, {k.arg for k in node.keywords}))
    assert refs == covered, (refs, covered, calls)
    assert len(calls) >= 8, calls
    bad = [(name, line) for name, line, kws in calls if not ({"label", "reply_trust"} & kws)]
    assert bad == [], bad


@pytest.mark.asyncio
async def test_an_unreadable_event_log_is_said_as_such_and_a_capped_day_never_sends_a_turn_to_the_page(
    tmp_path, monkeypatch,
):
    """40-c review: when the event log cannot be read, the day says its runs
    and reports could not be read (never "nothing", never "more"); when the
    day is over the caps the page has too, a turn is not told "the rest" is
    on Activity."""
    app, p = _app(tmp_path)
    day = RD.today_local()
    _chat(p, "chat_sp", "Supplier prices")
    _asked(p, "chat_sp", _local_utc(day, 9, 0))
    listing = p.registry.get("changes_list")

    def boom(*a, **k):
        raise RuntimeError("the event log is busy")

    monkeypatch.setattr(RS, "_timeline", boom)
    body = _story(TestClient(app))
    assert body["story_unread"] is True and body["story_more"] is False, body
    res = await listing.execute({"story": True}, _ctx(p, tmp_path))
    assert RS.UNREAD in res.output and "holds more" not in res.output, res.output
    assert res.data["unread"] is True
    # nothing else on the day: still never "Nothing is recorded"
    empty = await listing.execute({"story": True, "date": "yesterday"}, _ctx(p, tmp_path))
    assert empty.output.startswith(RS.UNREAD) and "Nothing is recorded" not in empty.output, empty.output
    monkeypatch.undo()
    _chat(p, "chat_b", "Shop list")
    _asked(p, "chat_b", _local_utc(day, 10, 0))
    _asked(p, "chat_sp", _local_utc(day, 11, 0))
    monkeypatch.setattr(RS, "STORY_MAX", 2)
    capped = await listing.execute({"story": True}, _ctx(p, tmp_path))
    assert RS.MORE_TOLD in capped.output and "Activity" not in capped.output, capped.output
    assert RS.UNREAD not in capped.output
