"""The Improvements inbox (v1.495.0, vision plan leap 5, Phase 1).

ONE read over every suggestion that waits for the user's answer. Every test
here seeds the REAL stores of a scratch install and reads ``GET
/improvements``; decisions are pressed through the address the inbox itself
handed out, against the real routes.
"""

from __future__ import annotations

import importlib
import inspect
import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.capability.models import CapabilityProposalRecord
from iron_jarvis.capability.store import CapabilityProposalStore
from iron_jarvis.capability_search.miss_models import CapabilityMiss, MissGroup
from iron_jarvis.capability_search.learned_models import AskedExample, WentWrong, WentWrongGroup
from iron_jarvis.improve.models import SelfFixRecord
from iron_jarvis.improve.report_models import ProblemReportRecord
from iron_jarvis.scheduling.offers import ScheduleOfferRecord
from iron_jarvis.coach.models import CoachProposalRecord
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.ids import new_id
from iron_jarvis.core.models import EventRecord
from iron_jarvis.core.models import Session as RunRow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.engine import _goal_origin
from iron_jarvis.goals.models import GoalContractRecord
from iron_jarvis.harness.library_models import HarnessLibraryRecord
from iron_jarvis.learning import preferences as prefs
from iron_jarvis.learning.models import LessonRecord
from iron_jarvis.memory.proposals import MemoryProposalRecord, MemoryProposalStore
from iron_jarvis.motivation.models import ProposalRecord
from iron_jarvis.skills.learning_models import SkillProposalRecord
from iron_jarvis.workmap.models import WorkClient, WorkClientFolder

# The package re-exports the function ``collect``, which shadows the module.
C = importlib.import_module("iron_jarvis.inbox.collect")
G = importlib.import_module("iron_jarvis.daemon.routes.goals")

#: 18-a: the answer also carries the results of accepted changes (they wait
#: for nothing, so they are in no count; rows are made by a refresh only).
NOTHING = {"items": [], "groups": [], "total": 0, "unreadable": [], "hidden": [], "fixed": [], "results": [],
           "stopped_kinds": []}


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    s = SimpleNamespace(app=app, client=TestClient(app), platform=app.state.platform, tmp=tmp_path)
    s.engine = s.platform.engine
    # The two stores that make their own table on first use.
    MemoryProposalStore(s.engine, ltm=getattr(s.platform, "ltm", None), home=s.platform.config.home)
    CapabilityProposalStore(s.engine, platform=s.platform)

    def failing(**kw):
        raise AssertionError("the inbox called a model")

    s.platform.router.complete = failing
    return s


def _add(desk, row):
    with session_scope(desk.engine) as db:
        db.add(row)
        db.commit()
        return row.id


def _inbox(desk) -> dict:
    res = desk.client.get("/improvements")
    assert res.status_code == 200, res.text
    return res.json()


def _only(desk, kind: str) -> dict:
    got = [i for i in _inbox(desk)["items"] if i["kind"] == kind]
    assert len(got) == 1, [i["id"] for i in _inbox(desk)["items"]]
    return got[0]


def _status(desk, model, rid):
    with session_scope(desk.engine) as db:
        return db.get(model, rid).status


# ---- seeds ------------------------------------------------------------------
def seed_preference(desk, text="Keep answers short", status="proposed", **more):
    return _add(desk, LessonRecord(
        text=text, source="preference", origin="noticed", status=status, weight=5, scope="user",
        evidence_json=json.dumps([{"quote": "shorter please", "at": "", "where": "chat"},
                                  {"quote": "too long again", "at": "", "where": "phone"}]),
        signature=f"sig-{text}", **more,
    ))


def seed_skill(desk, name="month-end-close", kind="create", status="pending", body="# Month end\n\nSteps.", **more):
    more.setdefault("source_session_ids", json.dumps(["session_a", "session_b"]))
    return _add(desk, SkillProposalRecord(
        kind=kind, skill_name=name, description="Close the books at month end", body_md=body,
        prev_body_md="# Month end\n\nOld." if kind == "refine" else "",
        signature=f"sig-{name}", status=status, **more,
    ))


def seed_own_model(desk, name="weekly-summary"):
    """The skill tryouts plan, release C: an ADDED skill whose tries on the
    owner's own model went 3 of 3, the offer not answered."""
    tried = [{"judged": True, "matched": True}] * 3
    return seed_skill(desk, name=name, status="approved", tryout_json=json.dumps({
        "state": "tried", "attempts": tried,
        "own": {"provider": "ollama", "model": "qwen3:8b", "place": "on this PC", "state": "tried",
                "attempts": tried}}))


def seed_coach(desk, status="pending", agent="tax-reader", before="Read the return."):
    return _add(desk, CoachProposalRecord(
        agent=f"custom:{agent}", kind="instructions", target=agent,
        before=before, after=f"{before} Always name the form.",
        rationale="It skipped the form name in 3 runs.",
        evidence_json=json.dumps([{"category": "human-correction", "count": 3, "evidence": [], "weight": 3}]),
        signature=f"sig-coach-{agent}-{status}", status=status,
    ))


def seed_habit(desk, agent="glm-worker"):
    return _add(desk, CoachProposalRecord(
        agent=f"custom:{agent}", kind="team_note", target=agent, before="",
        after="Run the tests before saying a change is done.",
        rationale="From 4 confirmed findings across 2 sessions",
        evidence_json=json.dumps([{"id": "f1", "path": "cart.py", "line": 12, "what": "untested change"}]),
        signature="sig-habit", status="pending",
    ))


def seed_lesson(desk, folder="C:/work/books", status="proposed", text="Use the ledger helper, not raw SQL."):
    return _add(desk, HarnessLibraryRecord(
        folder_key=folder.lower(), folder=folder, kind="lesson", text=text, status=status,
        evidence_json=json.dumps({"paths": ["ledger.py"], "quotes": ["use the helper"], "stripped": 0, "turns": 1}),
        signature=f"sig-{text}", thread_id="chat_abc", turn_id="t1",
    ))


def seed_session_edit(desk, folder="C:/work/books"):
    return _add(desk, HarnessLibraryRecord(
        folder_key=folder.lower(), folder=folder, kind="layer_edit", text="Say how to run the tests.",
        file="memory.md", before="Old notes.\n", after="Old notes.\nRun pytest -q.\n", status="proposed",
        evidence_json=json.dumps({"paths": [], "quotes": [], "stripped": 0, "turns": 1}),
        signature="sig-edit", thread_id="chat_abc", turn_id="t2",
    ))


def seed_memory(desk, status="pending", base="notes", survivor="clients/hartleys.md",
                remove=("clients/hartleys-2.md",), says="Keep the first note and remove the second.",
                text="Hartleys, 1 High St."):
    return _add(desk, MemoryProposalRecord(
        kind="duplicate", base=base, refs=json.dumps([survivor, *remove]),
        rationale="Both notes hold the same address.", suggested_action=says,
        payload_json=json.dumps({"survivor_ref": survivor, "text": text, "remove_refs": list(remove)}),
        signature=f"sig-mem-{survivor}-{status}", status=status,
    ))


def seed_tool(desk, kind="tool", name="count-lines", status="pending"):
    return _add(desk, CapabilityProposalRecord(
        kind=kind, name=name, name_norm=name, rationale="Counting lines by hand is slow.",
        scope="Read files in the working folder.", task="tidy the books",
        spec_json=json.dumps({"command": ["wc", "-l", "{path}"],
                              "parameters": [{"name": "path", "type": "string", "required": True}],
                              "timeout_seconds": 10}),
        signature=f"{kind}::{name}", status=status,
    ))


def seed_wants(desk, status="pending", agent_type="builder", title="Tidy the downloads folder"):
    return _add(desk, ProposalRecord(
        title=title, rationale="A watcher saw 40 new files.",
        action_json=json.dumps({"agent_type": agent_type, "task": "Sort the new files in Downloads by client."}),
        risk="low", source="sentinel", status=status,
    ))


def seed_noticed(desk, status="pending", how="chat", kind="open_item", local_only=False,
                 folder=r"C:\Users\Pat\Clients\Hartleys"):
    """03-a: a suggestion Iron Jarvis made from its own record of the work."""
    return _add(desk, ProposalRecord(
        title="“Check the duplicate invoice” has been open for 9 days in Hartleys. Pick it up?",
        rationale="An open item in Hartleys has waited 9 days.",
        action_json=json.dumps({"agent_type": "builder", "task": "", "how": how}),
        risk="low", source="notice", status=status, kind=kind, subject_key="open:open_000000000001",
        folder=folder, local_only=local_only,
        evidence_json=json.dumps([
            {"text": "From: Bank reconciliation (chat, Nov 18, 2026)", "link": "/chat?thread=t1", "at": ""},
            {"text": "Open since Nov 18, 2026", "link": "", "at": ""},
            {"text": "No work in Hartleys since Nov 18, 2026", "link": "", "at": ""},
        ]),
    ))


def seed_goal(desk, name="Watch the tax rates", **more):
    return _add(desk, GoalContractRecord(name=name, contract_text="Report any change in the rate table.", **more))


def seed_asks(desk, gid, tool="web_fetch", n=3, decision="once", args_hash=""):
    """``n`` approval asks by one run of that goal, each answered ``decision``."""
    sid = _add(desk, RunRow(task="one iteration", origin=_goal_origin(gid)))
    with session_scope(desk.engine) as db:
        for _ in range(n):
            aid = new_id("apr")
            asked = {"tool": tool, "approval_id": aid}
            if args_hash:
                asked.update(args_hash=args_hash, args={"url": "https://example.com/rates"})
            db.add(EventRecord(id=new_id("evt"), type=EventType.APPROVAL_REQUESTED, session_id=sid,
                               payload_json=json.dumps(asked)))
            db.add(EventRecord(id=new_id("evt"), type=EventType.APPROVAL_RESOLVED, session_id=sid,
                               payload_json=json.dumps({"tool": tool, "decision": decision, "approval_id": aid})))
        db.commit()
    return sid


def seed_goal_with_approved_asks(desk, tool="web_fetch", n=3):
    gid = seed_goal(desk)
    seed_asks(desk, gid, tool=tool, n=n)
    return gid


def seed_client(desk, name="Hartleys", status="proposed", **more):
    """v1.499.0: a name noticed in the owner's folder names (made-up folders)."""
    three_days = (datetime.utcnow() - timedelta(days=3)).isoformat()
    homes = [
        {"folder": f"C:\\Clients\\{name}", "key": f"c:/clients/{name.lower()}", "work": 6, "last_at": three_days,
         "local": False},
        {"folder": f"D:/Scans/Clients/{name} 2024", "key": f"d:/scans/clients/{name.lower()} 2024", "work": 3,
         "last_at": "", "local": False},
    ]
    more.setdefault("evidence_json", json.dumps({"rule": "under_clients", "homes": homes, "work": 9, "folders": 2}))
    cid = _add(desk, WorkClient(id=new_id("client"), name=name, name_key=name.lower(), signature=f"sig-{name}",
                                status=status, **more))
    # Written outside the record's own functions: move its write version so
    # a cached client map is read again (``store.load_map``).
    from iron_jarvis.workmap.clients import store as client_store

    client_store.bump_version()
    return cid


def _clients_routes(desk) -> bool:
    """Builder A's ``daemon/routes/clients.py`` (the client's own answer
    routes) is registered in this build."""
    return any(str(getattr(r, "path", "")).startswith("/clients/") for r in desk.app.routes)


def seed_meaning(desk) -> str:
    """16-a: a search model the meaning loop already found and measured on
    this PC (its own state file, as ``memory/meaning.look`` writes it)."""
    from iron_jarvis.memory import meaning

    where = "http://127.0.0.1:11434"
    choice = meaning.choice_id(meaning.KIND_OLLAMA, "nomic-embed-text", where)
    meaning.update(desk.platform.config.home, found=[{
        "choice": choice, "kind": meaning.KIND_OLLAMA, "model": "nomic-embed-text", "where": where,
        "server": "Ollama on this PC", "this_pc": True, "size_bytes": 274_000_000,
    }], costs={choice: {"works": True, "memory_bytes": 300 * 1024 * 1024, "memory_measured": True,
                        "disk_added_bytes": 0, "unloads": True}}, found_at="2026-11-26T10:00:00+00:00")
    return choice


def seed_run_recaps(desk) -> str:
    """Next leaps 14-b: one agent run on record, and recaps for runs never
    answered (the one offer)."""
    from iron_jarvis.workmap.models import WorkEntry

    with session_scope(desk.engine) as db:
        db.add(WorkEntry(id="run:session_14b", kind="run", ref="session_14b", title="Update the price list",
                         folder=str(desk.tmp / "Baker"), folder_key="baker"))
        db.commit()
    return "offer"


def seed_notice_offer(desk) -> str:
    """Next leaps 03-c: a calendar link in the vault and its switch never
    answered (the one offer; no mailbox, so only the calendar's)."""
    desk.platform.secrets.set("calendar_ics_url", "https://calendar.example.test/feed.ics")
    return "calendar"


def seed_missing(desk) -> str:
    """Next leaps 20-a: two asks for one thing Iron Jarvis has no feature for
    (the kind is listed from two asks in 30 days)."""
    from iron_jarvis.capability_search import misses

    gid = ""
    for words in ("fax this to my accountant", "send the form by fax"):
        gid = misses.keep(desk.engine, words=words, query="send a fax / fax a document / fax machine",
                          kind="unknown", unknown=["fax"], surface="chat")
    return gid


def seed_missing_note(desk) -> str:
    """Next leaps 20-c: a thing asked for twice, kept as a note for the next
    version (another request than :func:`seed_missing`'s)."""
    from iron_jarvis.capability_search import misses

    gid = ""
    for words in ("book me a flight to Rome", "book a flight for Tuesday"):
        gid = misses.keep(desk.engine, words=words, query="book a flight / airline tickets / flight reservation",
                          kind="unknown", unknown=["flight"], surface="chat", seen=())
    misses.answer(desk.engine, gid, misses.NOTED)
    return gid


def seed_went_wrong(desk) -> str:
    """Intent-first release 6: two requests of one kind that went wrong (the
    kind is listed from two in 30 days)."""
    from iron_jarvis.capability_search import learned as L

    gid = ""
    for n, words in enumerate(("turn these notes into a chart", "make a chart from my notes")):
        gid = L.keep_went_wrong(desk.engine, source=L.SOURCE_NO_PLACE, feature="make_chart", why="places",
                                title="Make a chart", words=words, reply_key=f"t1:r{n}")
    return gid


def seed_asked(desk) -> str:
    """Intent-first release 6: one way of asking that did the job."""
    from iron_jarvis.capability_search import learned as L

    return L.keep_example(desk.engine, words="tidy the notes folder", tools=["list_files"], provider="ollama")


def seed_report(desk) -> str:
    """Problem reports 2c: one problem Iron Jarvis could send to its team
    (written as the daily count writes it)."""
    from iron_jarvis.improve import problem_report as PR
    from iron_jarvis.improve.report_models import ProblemReportRecord

    fp = PR.fingerprint("read_document", "harness", "harness.ValueError@documents.readers")
    with session_scope(desk.engine) as db:
        db.add(ProblemReportRecord(id=fp, tool="read_document", kind="harness",
                                   problem="harness.ValueError@documents.readers", count=3, days=7))
        db.commit()
    return fp


def seed_self_fix(desk) -> str:
    """Next leaps 21-a: one fix to Iron Jarvis itself, as the scan writes it
    (its report is masked when it is made)."""
    fid = new_id("fix")
    with session_scope(desk.engine) as db:
        db.add(SelfFixRecord(id=fid, title="“extract pdf” failed 5 times this week", source="tool_failures",
                             key="tool:extract_pdf", tool="extract_pdf", count=5,
                             evidence_json=json.dumps(["5 times in chats, most recently on 2 Dec."]),
                             report_md="A problem report from Iron Jarvis."))
        db.commit()
    return fid


def seed_schedule_offer(desk) -> str:
    """Next leaps 19-b: an offer to run a repeated task by itself."""
    from iron_jarvis.scheduling.offers import ScheduleOfferRecord

    row = ScheduleOfferRecord(
        title="month-end-close", words="close the month for the books", cadence="0 9 * * mon",
        rhythm_json=json.dumps({"kind": "weekly", "hour": 9, "weekday": 0, "day": 0}),
        skill_name="month-end-close", provider="ollama", model="qwen3:8b",
        evidence_json=json.dumps({"units": [{"start": 1.0}] * 3, "days": [], "tools": []}),
    )
    with session_scope(desk.engine) as db:
        db.add(row)
        db.commit()
        return row.id


def seed_everything(desk):
    return {
        "preference": seed_preference(desk), "client": seed_client(desk), "meaning_search": seed_meaning(desk),
        "run_recaps": seed_run_recaps(desk),
        "skill": seed_skill(desk),
        "schedule_offer": seed_schedule_offer(desk),
        "own_model": seed_own_model(desk),
        "coach": seed_coach(desk),
        "habit": seed_habit(desk), "lesson": seed_lesson(desk), "session_edit": seed_session_edit(desk),
        "memory": seed_memory(desk), "tool": seed_tool(desk), "missing": seed_missing(desk),
        "went_wrong": seed_went_wrong(desk),
        "report": seed_report(desk),
        "self_fix": seed_self_fix(desk),
        "notice_offer": seed_notice_offer(desk),
        "noticed": seed_noticed(desk),
        "wants": seed_wants(desk),
        "unasked": seed_goal_with_approved_asks(desk),
        "asked": seed_asked(desk),
        "missing_note": seed_missing_note(desk),
    }


def brain_notes(desk) -> tuple[str, str]:
    """Two real notes in the install's own notes folder (a base that can be
    rewritten here)."""
    conn = desk.platform.ltm.get("brain")
    one, two = Path(conn.dir) / "hartleys.md", Path(conn.dir) / "hartleys-copy.md"
    one.write_text("Hartleys, 1 High St.\n", encoding="utf-8")
    two.write_text("Hartleys, 1 High Street\n", encoding="utf-8")
    return str(one), str(two)


# ---- the read ---------------------------------------------------------------
def test_nothing_waiting_is_an_empty_inbox(desk):
    assert _inbox(desk) == NOTHING


def test_every_kind_is_listed_once_in_the_pages_order(desk):
    seed_everything(desk)
    got = _inbox(desk)
    kinds = [g["kind"] for g in got["groups"]]
    assert kinds == [k for k, _label in C.KINDS]
    assert [g["label"] for g in got["groups"]] == [label for _k, label in C.KINDS]
    # Moved on purpose (intent-first release 6): "How you ask for things" is
    # listed but waits for nothing (C.QUIET_KINDS): it is not in the total,
    # and its one way of asking comes with one Forget all line. 20-c: so is
    # "Asked for, not in Iron Jarvis yet" (one kept note, one line), last.
    waiting = [g for g in got["groups"] if g["kind"] not in C.QUIET_KINDS]
    assert all(g["count"] == 1 and g["shown"] == 1 for g in waiting)
    assert [g.get("quiet") for g in got["groups"] if g["kind"] in C.QUIET_KINDS] == [True, True]
    assert [(g["kind"], g["count"], g["shown"]) for g in got["groups"] if g["kind"] in C.QUIET_KINDS] == [
        ("asked", 1, 2), ("missing_note", 1, 1)]
    assert got["groups"][-1]["kind"] == "missing_note"
    assert got["total"] == len(waiting) == len(C.KINDS) - len(C.QUIET_KINDS) and got["unreadable"] == []
    ids = [i["id"] for i in got["items"]]
    # One item per kind, plus the asked group's Forget all line.
    assert len(ids) == len(set(ids)) == len(C.KINDS) + 1
    # Items come grouped in the same order as the groups (the quiet group's
    # two lines sit together).
    assert list(dict.fromkeys(i["kind"] for i in got["items"])) == kinds


def test_each_item_says_what_it_is_in_plain_words(desk):
    seed_everything(desk)
    by = {i["kind"]: i for i in _inbox(desk)["items"]}
    assert by["preference"]["title"] == "Keep answers short"
    assert by["preference"]["evidence"] == [
        "You said, in a chat: “shorter please”", "You said, on your phone: “too long again”"]
    assert by["client"]["title"] == "Is Hartleys a client?"
    assert by["client"]["about"] == "2 folders, 9 pieces of work"
    assert by["client"]["evidence"] == ["Clients › Hartleys: 6 pieces of work, last 3 days ago",
                                        "Clients › Hartleys 2024: 3 pieces of work"]
    assert by["client"]["why"].startswith("Iron Jarvis saw this name in your folder names.")
    assert "Nothing was sent anywhere" in by["client"]["why"]
    assert by["skill"]["title"] == "New skill: month-end-close"
    assert by["skill"]["evidence"] == ["Written from 2 earlier runs"]
    assert by["skill"]["detail"]["mode"] == "text" and "Month end" in by["skill"]["detail"]["after"]
    assert by["coach"]["title"] == "Change the instructions of tax-reader"
    assert by["coach"]["detail"] == {
        "mode": "diff", "before": "Read the return.", "after": "Read the return. Always name the form.",
        "label": "The agent's instructions", "cut": False}
    # The coach's finding in words, never its category id.
    assert by["coach"]["evidence"] == ["What the coach saw: the user had to /continue the run afterwards"]
    assert by["habit"]["title"] == "Run the tests before saying a change is done."
    assert by["habit"]["about"] == "glm-worker" and by["habit"]["evidence"] == ["cart.py:12: untested change"]
    assert by["lesson"]["title"] == "Use the ledger helper, not raw SQL." and by["lesson"]["about"] == "books"
    assert by["lesson"]["detail"] is None  # a short lesson is its own title
    assert by["session_edit"]["title"] == "Change memory.md for coding sessions in books"
    assert by["session_edit"]["detail"]["mode"] == "diff" and by["session_edit"]["detail"]["label"] == "memory.md"
    assert by["memory"]["title"] == "Two notes say the same thing in notes"
    assert by["tool"]["title"] == "A tool: count-lines"
    assert by["tool"]["detail"]["after"] == "wc -l {path}"
    assert by["wants"]["title"] == "Tidy the downloads folder"
    assert by["wants"]["evidence"] == ["Low risk", "A watcher noticed a change"]
    assert by["wants"]["detail"]["after"] == "Sort the new files in Downloads by client."
    assert by["unasked"]["title"] == "Let the goal “Watch the tax rates” use web_fetch without asking"
    assert by["unasked"]["evidence"] == ["It asked 3 times and you approved every time."]


def test_a_tool_request_names_its_kind_in_the_apps_words(desk):
    seed_tool(desk, kind="mcp", name="postgres-server")
    assert _only(desk, "tool")["title"] == "An extension: postgres-server"


def test_each_kind_points_at_its_own_routes(desk):
    ids = seed_everything(desk)
    by = {i["kind"]: i for i in _inbox(desk)["items"]}
    want = {
        "preference": ("Keep", "Not this", f"/memory/preferences/{ids['preference']}/keep",
                       f"/memory/preferences/{ids['preference']}/decline"),
        "client": ("Yes, a client", "Not a client", f"/clients/{ids['client']}/confirm",
                   f"/clients/{ids['client']}/decline"),
        "skill": ("Approve", "Reject", f"/skills/proposals/{ids['skill']}/approve",
                  f"/skills/proposals/{ids['skill']}/reject"),
        "coach": ("Accept", "Decline", f"/coach/proposals/{ids['coach']}/accept",
                  f"/coach/proposals/{ids['coach']}/decline"),
        "habit": ("Accept", "Decline", f"/coach/proposals/{ids['habit']}/accept",
                  f"/coach/proposals/{ids['habit']}/decline"),
        "lesson": ("Accept", "Decline", f"/build/library/{ids['lesson']}/accept",
                   f"/build/library/{ids['lesson']}/decline"),
        "session_edit": ("Accept", "Decline", f"/build/library/{ids['session_edit']}/accept",
                         f"/build/library/{ids['session_edit']}/decline"),
        "memory": ("Approve", "Dismiss", f"/memory/review/{ids['memory']}/approve",
                   f"/memory/review/{ids['memory']}/dismiss"),
        "tool": ("Approve & create", "Reject", f"/capability/proposals/{ids['tool']}/approve",
                 f"/capability/proposals/{ids['tool']}/reject"),
        "wants": ("Approve and run", "Reject", f"/proposals/{ids['wants']}/approve",
                  f"/proposals/{ids['wants']}/reject"),
    }
    for kind, (yes, no, yes_path, no_path) in want.items():
        it = by[kind]
        assert (it["accept"]["label"], it["decline"]["label"]) == (yes, no), kind
        assert (it["accept"]["path"], it["decline"]["path"]) == (yes_path, no_path), kind
        assert it["accept"]["method"] == it["decline"]["method"] == "POST"
        assert it["accept"]["body"] == {} and it["decline"]["body"] == {}
        assert it["accept"]["note"], kind  # what accepting does is always said


def test_two_presses_only_where_an_answer_acts_at_once_or_is_final(desk):
    seed_everything(desk)
    by = {i["kind"]: i for i in _inbox(desk)["items"]}
    assert {k for k, i in by.items() if i["accept"] and i["accept"]["confirm"]} == {"memory", "tool", "wants",
                                                                                     # 19-b: a schedule that starts work by itself
                                                                                     "schedule_offer",
                                                                                     # 21-b: Fix it tonight queues a night task
                                                                                     "self_fix"}
    # Rejecting something it wants to do is final, and two presses on its own screen.
    assert {k for k, i in by.items() if i["decline"] and i["decline"]["confirm"]} == {"wants"}


def test_an_offer_to_stop_asking_is_listed_but_never_decided_here(desk):
    gid = seed_goal_with_approved_asks(desk)
    it = _only(desk, "unasked")
    assert it["accept"] is None and it["decline"] is None
    assert it["home"] == {"href": "/autonomy", "label": C.OPEN_LABEL}
    assert it["extra"] == {"goal_id": gid, "tool": "web_fetch", "args_hash": ""}


def test_the_same_call_approved_every_time_is_offered_as_exactly_that(desk):
    gid = seed_goal(desk)
    seed_asks(desk, gid, tool="web_fetch", n=3, args_hash="h" * 16)
    it = _only(desk, "unasked")
    assert it["title"].startswith("Let the goal “Watch the tax rates” run exactly this without asking: ")
    assert it["extra"] == {"goal_id": gid, "tool": "web_fetch", "args_hash": "h" * 16}
    assert it["id"] == f"unasked:{gid}:web_fetch:{'h' * 16}"
    assert it["evidence"] == ["It asked 3 times and you approved every time."]
    # The same offers its own screen makes.
    with session_scope(desk.engine) as db:
        goal = db.get(GoalContractRecord, gid)
    rows = G.ask_rows_strict(desk.engine, gid)
    assert [o["args_hash"] for o in G.exact_offers(goal, G._hash_stats_from_rows(rows), desk.platform.grants)] == ["h" * 16]


def test_a_goal_whose_asks_were_not_all_approved_offers_nothing(desk):
    gid = seed_goal_with_approved_asks(desk, n=3)
    seed_asks(desk, gid, n=1, decision="deny")
    assert _inbox(desk) == NOTHING


def test_an_old_goal_is_still_looked_at(desk, monkeypatch):
    """Offers are looked for on the goals that have asks, however old: three
    newer goals with no asks must not push the one with an offer out."""
    monkeypatch.setattr(C, "GOALS_MAX", 2)
    old = seed_goal(desk, name="The old one", created_at=datetime.utcnow() - timedelta(days=400))
    seed_asks(desk, old)
    for i in range(3):
        seed_goal(desk, name=f"newer {i}")
    got = _inbox(desk)
    assert [i["extra"]["goal_id"] for i in got["items"]] == [old] and got["unreadable"] == []


def test_more_goals_with_asks_than_are_looked_at_is_said(desk, monkeypatch):
    monkeypatch.setattr(C, "GOALS_MAX", 2)
    for i in range(3):
        seed_asks(desk, seed_goal(desk, name=f"goal {i}"))
    got = _inbox(desk)
    assert got["unreadable"] == [{"kind": "unasked", "label": "Offers to stop asking"}]
    assert len(got["items"]) == 2  # what was looked at is still listed


def test_a_goals_grants_are_read_once(desk, monkeypatch):
    seed_goal_with_approved_asks(desk)
    calls = []
    real = desk.platform.grants.list
    monkeypatch.setattr(desk.platform.grants, "list", lambda *a, **k: calls.append(a) or real(*a, **k))
    assert _inbox(desk)["total"] == 1
    assert len(calls) == 1, calls


def test_every_home_link_is_the_screen_the_suggestion_lives_on(desk):
    seed_everything(desk)
    by = {i["kind"]: i for i in _inbox(desk)["items"]}
    assert {k: (i["home"] or {}).get("href") for k, i in by.items()} == {
        "preference": "/memory#prefs-suggested",
        "client": "/clients#waiting",
        "meaning_search": "/settings?focus=meaning_search",
        # 14-b: the setting the offer answers.
        "run_recaps": "/settings?focus=work_recaps_runs",
        "skill": "/skills",
        # 19-b: the schedule does not exist until Accept.
        "schedule_offer": None,
        # Release C: the skill the offer is about.
        "own_model": "/skills",
        "coach": "/agents?view=team&agent=custom%3Atax-reader",
        "habit": "/agents?view=team&agent=custom%3Aglm-worker",
        "lesson": "/chat?view=code&session=chat_abc",
        "session_edit": "/chat?view=code&session=chat_abc",
        "memory": "/memory",
        "tool": "/tools",
        # 20-a: a thing you asked for lives on Improvements itself.
        "missing": None,
        # Intent-first release 6: both live on Improvements itself.
        "went_wrong": None,
        "asked": None,
        # 20-c: a kept note lives on Improvements itself.
        "missing_note": None,
        # Problem reports 2c: a problem to send lives on Improvements itself.
        "report": None,
        # 21-a: the page that changes why Fix it tonight waits (Self-development
        # is off in a fresh install).
        "self_fix": "/settings?focus=self_dev_enabled",
        # 03-c: the setting the offer answers.
        "notice_offer": "/settings?focus=notice_calendar",
        # 03-a: the piece of work the suggestion is about.
        "noticed": "/chat?thread=t1",
        "wants": "/autonomy",
        "unasked": "/autonomy",
    }


def test_an_update_to_a_skill_is_shown_as_a_change(desk):
    seed_skill(desk, kind="refine")
    it = _only(desk, "skill")
    assert it["title"] == "Update the skill: month-end-close"
    assert it["detail"]["mode"] == "diff" and it["detail"]["before"].endswith("Old.")
    assert it["accept"]["note"] == (
        "Approving updates that skill with this version. The version before is kept: "
        "Activity › Your day can put it back."
    )


def test_the_newest_comes_first(desk):
    old = datetime.utcnow() - timedelta(days=3)
    seed_skill(desk, name="older", created_at=old)
    seed_skill(desk, name="newest")
    seed_skill(desk, name="oldest", created_at=old - timedelta(days=3))
    seed_preference(desk, text="An older one", created_at=old)
    seed_preference(desk, text="The newest one")
    got = _inbox(desk)["items"]
    assert [i["about"] for i in got if i["kind"] == "skill"] == ["newest", "older", "oldest"]
    assert [i["title"] for i in got if i["kind"] == "preference"] == ["The newest one", "An older one"]


# ---- what an accept will really do -------------------------------------------
def test_a_memory_tidy_up_says_what_will_really_happen_not_what_the_model_said(desk):
    one, two = brain_notes(desk)
    seed_memory(desk, base="brain", survivor=one, remove=(one, two), says="Keep alpha and tidy the copy.")
    it = _only(desk, "memory")
    assert it["accept"]["note"] == (
        "Approving replaces everything in “hartleys”, and deletes 2 notes: “hartleys”, “hartleys-copy”. "
        "It can be undone from the Activity page.")
    assert it["accept"]["blocked"] == ""
    # The model's sentence is shown as what it SAID, and notes by name, not by path.
    assert it["evidence"] == ["Notes: hartleys, hartleys, hartleys-copy",
                              "The suggestion says: Keep alpha and tidy the copy."]
    assert desk.tmp.name not in json.dumps(it["evidence"])


def test_a_memory_tidy_up_for_a_base_that_is_not_connected_cannot_be_approved_here(desk):
    seed_memory(desk, base="notes")
    it = _only(desk, "memory")
    assert "connected right now" in it["accept"]["blocked"]
    # The same refusal the route gives.
    res = desk.client.post(it["accept"]["path"], json={})
    assert res.status_code == 409 and "connected" in res.json()["detail"]


def test_a_tidy_up_that_got_part_way_says_so(desk):
    rid = seed_memory(desk)
    with session_scope(desk.engine) as db:
        row = db.get(MemoryProposalRecord, rid)
        row.applied_json = json.dumps({"partial": True, "changed": ["a.md"]})
        db.add(row)
        db.commit()
    assert _only(desk, "memory")["evidence"][0] == C.MEMORY_PARTIAL


def test_approving_a_memory_tidy_up_through_the_inbox_changes_the_notes(desk):
    one, two = brain_notes(desk)
    seed_memory(desk, base="brain", survivor=one, remove=(two,), text="Hartleys, 1 High Street.")
    it = _only(desk, "memory")
    res = desk.client.post(it["accept"]["path"], json=it["accept"]["body"])
    assert res.status_code == 200, res.text
    assert Path(one).read_text(encoding="utf-8").strip() == "Hartleys, 1 High Street."
    assert not Path(two).exists()
    assert _inbox(desk) == NOTHING


def test_a_habit_says_so_when_team_notes_are_off(desk):
    seed_habit(desk)
    assert "is given with each piece of team work" in _only(desk, "habit")["accept"]["note"]
    desk.platform.config.team_notes = False
    assert _only(desk, "habit")["accept"]["note"] == C.HABIT_OFF_NOTE


def test_something_it_wants_to_do_cannot_be_started_under_emergency_stop(desk):
    seed_wants(desk)
    assert _only(desk, "wants")["accept"]["blocked"] == ""
    desk.platform.config.autonomy_kill_switch = True
    it = _only(desk, "wants")
    assert it["accept"]["blocked"] == C.STOPPED_BLOCK
    # It is blocked because the route itself refuses right now.
    assert desk.client.post(it["accept"]["path"], json={}).status_code == 403
    assert _status(desk, ProposalRecord, it["ref"]) == "pending"


def test_a_change_to_iron_jarvis_itself_needs_self_development_on(desk):
    seed_wants(desk, agent_type="maintainer", title="Fix a bug in Iron Jarvis")
    desk.platform.config.self_dev_enabled = False
    # Problem reports, Phase 1: it cannot run here, so it is left out of the
    # list behind one line (not declined), instead of shown as blocked.
    got = _inbox(desk)
    assert [i for i in got["items"] if i["kind"] == "wants"] == []
    assert got["hidden"] == [{"kind": "wants", "count": 1, "words": C.self_dev_hidden_words(1)}]
    # The builder still words a blocked accept, for a caller that lists it.
    assert C.SELF_DEV_BLOCK
    desk.platform.config.self_dev_enabled = True  # running from source: a checkout is found
    assert _only(desk, "wants")["accept"]["blocked"] == ""


def test_a_tool_request_iron_jarvis_cannot_add_says_so_before_the_press(desk):
    seed_tool(desk, kind="mcp", name="postgres-server")
    it = _only(desk, "tool")
    assert it["accept"]["blocked"], it["accept"]
    seed_tool(desk, kind="tool", name="count-lines")
    ok = [i for i in _inbox(desk)["items"] if i["title"].endswith("count-lines")][0]
    assert ok["accept"]["blocked"] == ""


# ---- what is NOT listed -----------------------------------------------------
def test_an_answered_suggestion_is_not_listed(desk):
    seed_preference(desk, "Already kept", status="confirmed")
    seed_preference(desk, "Already declined", status="declined")
    seed_client(desk, "Hartleys", status="confirmed")
    seed_client(desk, "Smith", status="declined")
    seed_skill(desk, name="approved-one", status="approved")
    seed_skill(desk, name="rejected-one", status="rejected")
    for status in ("accepted", "declined", "stale"):
        seed_coach(desk, status=status)
        seed_lesson(desk, status=status, text=f"a {status} lesson")
    seed_memory(desk, status="dismissed")
    seed_tool(desk, name="old-tool", status="rejected")
    for status in ("approved", "rejected", "executed"):
        seed_wants(desk, status=status)
    assert _inbox(desk) == NOTHING


# ---- bounds -----------------------------------------------------------------
def test_a_long_list_is_cut_and_the_count_stays_true(desk, monkeypatch):
    monkeypatch.setattr(C, "PER_KIND", 3)
    for i in range(5):
        seed_skill(desk, name=f"skill-{i}")
        seed_lesson(desk, text=f"lesson {i}")
    got = _inbox(desk)
    assert got["groups"] == [{"kind": "skill", "label": "Skill drafts", "count": 5, "shown": 3},
                             {"kind": "lesson", "label": "Lessons from coding sessions", "count": 5, "shown": 3}]
    assert got["total"] == 10 and len(got["items"]) == 6


def test_no_more_rows_are_read_than_are_shown(desk, monkeypatch):
    """The read is bounded in the query itself, not after loading everything."""
    monkeypatch.setattr(C, "PER_KIND", 2)
    for i in range(6):
        seed_skill(desk, name=f"skill-{i}")
    built = []
    real = C.skill_item
    monkeypatch.setattr(C, "skill_item", lambda v: built.append(1) or real(v))
    assert _inbox(desk)["groups"][0] == {"kind": "skill", "label": "Skill drafts", "count": 6, "shown": 2}
    assert len(built) == 2


def test_a_long_text_is_cut_and_says_so(desk):
    seed_skill(desk, body="x" * (C.DETAIL_CHARS + 500))
    detail = _only(desk, "skill")["detail"]
    assert len(detail["after"]) == C.DETAIL_CHARS and detail["cut"] is True


def test_titles_and_reasons_are_one_bounded_line(desk):
    seed_preference(desk, text="line one\nline two " + "word " * 100)
    it = _only(desk, "preference")
    assert "\n" not in it["title"] and len(it["title"]) <= C.TITLE_CHARS and it["title"].endswith("…")


def test_a_long_lesson_keeps_its_whole_text_under_the_title(desk):
    long = "Always check the ledger first. " * 12
    seed_lesson(desk, text=long)
    it = _only(desk, "lesson")
    assert it["title"].endswith("…") and it["detail"]["mode"] == "text"
    assert it["detail"]["after"] == long


def test_only_a_few_lines_of_evidence_are_listed(desk):
    rid = seed_preference(desk)
    with session_scope(desk.engine) as db:
        row = db.get(LessonRecord, rid)
        row.evidence_json = json.dumps([{"quote": f"said {i}", "at": "", "where": "chat"} for i in range(9)])
        db.add(row)
        db.commit()
    assert len(_only(desk, "preference")["evidence"]) == C.EVIDENCE_LINES


# ---- a store that cannot be read --------------------------------------------
TABLES = [
    (LessonRecord, ["preference"]),
    (WorkClient, ["client"]),
    (SkillProposalRecord, ["skill", "own_model"]),
    (ScheduleOfferRecord, ["schedule_offer"]),
    (CoachProposalRecord, ["coach", "habit"]),
    (HarnessLibraryRecord, ["lesson", "session_edit"]),
    (MemoryProposalRecord, ["memory"]),
    (CapabilityProposalRecord, ["tool"]),
    (CapabilityMiss, ["missing"]),
    (MissGroup, ["missing", "missing_note"]),
    (WentWrong, ["went_wrong"]),
    (WentWrongGroup, ["went_wrong"]),
    (AskedExample, ["asked"]),
    (ProblemReportRecord, ["report"]),
    # 20-c: a note's build is read from the fixes too (never offered unread).
    (SelfFixRecord, ["self_fix", "missing_note"]),
    (ProposalRecord, ["noticed", "wants"]),
    (GoalContractRecord, ["unasked"]),
    (EventRecord, ["unasked"]),
]


@pytest.mark.parametrize("model,kinds", TABLES, ids=[m.__name__ for m, _k in TABLES])
def test_a_store_that_cannot_be_read_is_named_and_hides_nothing_else(desk, model, kinds):
    """Each kind's own table is taken away: that kind is NAMED as unread (it is
    never "nothing waiting"), and every other kind is still listed."""
    seed_everything(desk)
    table = model.__tablename__
    with desk.engine.begin() as conn:
        conn.exec_driver_sql(f"ALTER TABLE {table} RENAME TO {table}_away")
    got = C.collect(desk.app.state.d)
    assert [u["kind"] for u in got["unreadable"]] == kinds
    assert [u["label"] for u in got["unreadable"]] == [C.LABELS[k] for k in kinds]
    assert [g["kind"] for g in got["groups"]] == [k for k, _l in C.KINDS if k not in kinds]


def test_one_odd_row_never_hides_its_kind(desk):
    seed_skill(desk, name="fine")
    seed_skill(desk, name="odd", source_session_ids="7")  # not a list of runs
    got = _inbox(desk)
    assert got["unreadable"] == []
    assert sorted(i["about"] for i in got["items"]) == ["fine", "odd"]
    odd = [i for i in got["items"] if i["about"] == "odd"][0]
    assert odd["evidence"] == []


def test_a_row_that_cannot_be_shown_is_skipped_and_the_count_says_one_more(desk, monkeypatch):
    seed_skill(desk, name="fine")
    seed_skill(desk, name="broken")
    real = C.skill_item

    def build(view):
        if view.get("skill_name") == "broken":
            raise ValueError("cannot show this one")
        return real(view)

    monkeypatch.setattr(C, "skill_item", build)
    got = _inbox(desk)
    assert got["groups"] == [{"kind": "skill", "label": "Skill drafts", "count": 2, "shown": 1}]
    assert [i["about"] for i in got["items"]] == ["fine"] and got["unreadable"] == []


def test_a_build_without_a_service_lists_nothing_for_it(desk, monkeypatch):
    seed_everything(desk)
    monkeypatch.setattr(desk.platform, "coach", None, raising=False)
    monkeypatch.setattr(desk.platform, "intent", None, raising=False)
    got = _inbox(desk)
    assert got["unreadable"] == []
    assert {g["kind"] for g in got["groups"]} == {k for k, _l in C.KINDS} - {"coach", "habit", "noticed", "wants"}


# ---- it only reads ----------------------------------------------------------
def test_reading_the_inbox_changes_nothing(desk):
    seed_everything(desk)
    tables = (LessonRecord, SkillProposalRecord, CoachProposalRecord, HarnessLibraryRecord,
              MemoryProposalRecord, CapabilityProposalRecord, ProposalRecord, EventRecord, GoalContractRecord,
              WorkClient, WorkClientFolder, CapabilityMiss, MissGroup, ScheduleOfferRecord, ProblemReportRecord,
              SelfFixRecord, WentWrong, WentWrongGroup, AskedExample)

    def snapshot():
        with session_scope(desk.engine) as db:
            return [sorted(json.dumps(r.model_dump(), default=str, sort_keys=True) for r in db.exec(select(t)))
                    for t in tables]

    before = snapshot()
    for _ in range(3):
        _inbox(desk)
    assert snapshot() == before


# ---- a decision is the suggestion's own route --------------------------------
def _press(desk, act):
    return desk.client.request(act["method"], act["path"], json=act["body"])


DECLINED = {
    "preference": (LessonRecord, "declined"), "client": (WorkClient, "declined"),
    "skill": (SkillProposalRecord, "rejected"),
    "coach": (CoachProposalRecord, "declined"), "habit": (CoachProposalRecord, "declined"),
    "lesson": (HarnessLibraryRecord, "declined"), "session_edit": (HarnessLibraryRecord, "declined"),
    "memory": (MemoryProposalRecord, "dismissed"), "tool": (CapabilityProposalRecord, "rejected"),
    "wants": (ProposalRecord, "rejected"),
    # 21-a: Not now on a fix to Iron Jarvis itself.
    "self_fix": (SelfFixRecord, "declined"),
}


@pytest.mark.parametrize("kind,seed", [
    ("preference", seed_preference), ("client", seed_client), ("skill", seed_skill), ("coach", seed_coach),
    ("habit", seed_habit), ("lesson", seed_lesson), ("session_edit", seed_session_edit), ("memory", seed_memory),
    ("tool", seed_tool), ("wants", seed_wants), ("self_fix", seed_self_fix),
])
def test_saying_no_through_the_inbox_is_that_kinds_own_no(desk, kind, seed):
    if kind == "client" and not _clients_routes(desk):
        pytest.skip("the client's own routes (builder A, daemon/routes/clients.py) are not in this build yet")
    rid = seed(desk)
    it = _only(desk, kind)
    res = _press(desk, it["decline"])
    assert res.status_code == 200, (kind, res.status_code, res.text)
    model, status = DECLINED[kind]
    assert _status(desk, model, rid) == status
    assert _inbox(desk) == NOTHING


def test_keeping_a_preference_through_the_inbox_keeps_it(desk):
    pid = seed_preference(desk)
    res = _press(desk, _only(desk, "preference")["accept"])
    assert res.status_code == 200, res.text
    assert _inbox(desk) == NOTHING
    kept = [p["id"] for p in prefs.list_preferences(desk.engine)["kept"]]
    assert pid in kept


def test_approving_a_skill_through_the_inbox_saves_the_skill(desk):
    seed_skill(desk)
    res = _press(desk, _only(desk, "skill")["accept"])
    assert res.status_code == 200, res.text
    assert _inbox(desk) == NOTHING
    assert (desk.platform.config.home / "skills" / "month-end-close" / "SKILL.md").exists()


def test_accepting_a_lesson_through_the_inbox_keeps_the_lesson(desk):
    rid = seed_lesson(desk, folder=str(desk.tmp / "books"))
    (desk.tmp / "books").mkdir()
    res = _press(desk, _only(desk, "lesson")["accept"])
    assert res.status_code == 200, res.text
    assert _status(desk, HarnessLibraryRecord, rid) == "accepted"


def test_accepting_a_coach_change_through_the_inbox_changes_the_instructions(desk):
    made = desk.client.post("/agents", json={"name": "tax-reader", "system_prompt": "Read the return.",
                                             "description": "reads returns"})
    assert made.status_code == 200, made.text
    rid = seed_coach(desk)
    res = _press(desk, _only(desk, "coach")["accept"])
    assert res.status_code == 200, res.text
    assert _status(desk, CoachProposalRecord, rid) == "accepted"
    assert desk.platform.agents_registry.get("tax-reader").system_prompt == "Read the return. Always name the form."


def test_a_coach_change_gone_stale_is_refused_in_the_routes_words(desk):
    desk.client.post("/agents", json={"name": "tax-reader", "system_prompt": "Something else now.",
                                      "description": "reads returns"})
    rid = seed_coach(desk)
    res = _press(desk, _only(desk, "coach")["accept"])
    assert res.status_code == 409 and res.json()["detail"]
    assert _status(desk, CoachProposalRecord, rid) == "stale"
    assert _inbox(desk) == NOTHING  # it is no longer waiting


def test_approving_a_tool_request_through_the_inbox_creates_the_tool(desk):
    rid = seed_tool(desk, name="count_lines")
    res = _press(desk, _only(desk, "tool")["accept"])
    assert res.status_code == 200, res.text
    assert _status(desk, CapabilityProposalRecord, rid) == "approved"
    assert "count_lines" in desk.platform.registry.names()
    assert _inbox(desk) == NOTHING


def test_the_inbox_has_no_decision_code_of_its_own():
    src = inspect.getsource(C)
    assert "def collect(" in src and len(src) > 5000  # the real module, not an empty one
    for word in (".accept(", ".decline(", ".approve(", ".reject(", ".dismiss(", ".keep(", "db.add(", "db.delete(",
                 "db.commit(", "db.merge(", ".apply("):
        assert word not in src, word
    # Every decision it hands out goes to one of the eight suggestion routes.
    assert set(re.findall(r'f"(/[a-z/]+/)\{_seg\((?:pid|rid)\)\}/', src)) == {
        "/build/library/", "/capability/proposals/", "/clients/", "/coach/proposals/", "/memory/preferences/",
        "/memory/review/", "/proposals/", "/skills/proposals/"}


# ---- things Iron Jarvis noticed in your work (next leaps 03-a) -----------------
def test_a_suggestion_from_the_record_has_its_facts_and_three_answers(desk):
    seed_noticed(desk)
    it = _only(desk, "noticed")
    assert C.LABELS["noticed"] == "Things Iron Jarvis noticed in your work"
    assert it["title"].endswith("has been open for 9 days in Hartleys. Pick it up?")
    assert it["about"] == "An open item that has waited"
    assert it["evidence"][0] == "From: Bank reconciliation (chat, Nov 18, 2026)"
    assert len(it["evidence"]) == 3
    assert it["home"] == {"href": "/chat?thread=t1", "label": C.OPEN_LABEL}
    pid = it["ref"]
    assert it["accept"]["label"] == "Yes" and it["accept"]["path"] == f"/proposals/{pid}/approve"
    assert it["accept"]["confirm"] is False  # it opens a chat; nothing starts
    assert it["accept"]["note"] == "Opens a new chat in Clients › Hartleys. Nothing starts until you send."
    assert it["decline"]["label"] == "No" and it["decline"]["path"] == f"/proposals/{pid}/reject"
    assert it["decline"]["body"] == {}
    assert it["stop"] == {
        "label": "Stop suggesting this kind", "method": "POST", "path": f"/proposals/{pid}/reject",
        "body": {"stop_kind": True}, "confirm": False, "blocked": "",
        "note": "Iron Jarvis stops suggesting open items that have waited a while. You can turn them back on "
                "in Settings › Automation.",
    }
    assert it["extra"]["door"].startswith("/chat?new=1&folder=")
    # The words on the page name the folder, never the whole path.
    shown = json.dumps([it["title"], it["about"], it["why"], it["evidence"], it["accept"]["note"]])
    for part in ("C:", "Users", "Pat"):
        assert part not in shown, part
    # Things it wants to do on its own no longer list it.
    assert [i["kind"] for i in _inbox(desk)["items"]] == ["noticed"]


def test_a_noticed_run_is_blocked_under_emergency_stop_and_a_chat_is_not(desk):
    seed_noticed(desk)
    seed_noticed(desk, how="run", kind="new_files")
    desk.platform.config.autonomy_kill_switch = True
    items = [i for i in _inbox(desk)["items"] if i["kind"] == "noticed"]
    by_how = {i["extra"]["how"]: i for i in items}
    assert by_how["run"]["accept"]["blocked"] == C.STOPPED_BLOCK and by_how["run"]["accept"]["confirm"] is True
    assert by_how["chat"]["accept"]["blocked"] == ""


def test_stop_through_the_inbox_turns_the_kind_off(desk):
    seed_noticed(desk)
    it = _only(desk, "noticed")
    res = desk.client.post(it["stop"]["path"], json=it["stop"]["body"])
    assert res.status_code == 200, res.text
    assert desk.platform.config.notice_open_items is False
    assert _inbox(desk)["groups"] == []


# ---- clients (v1.499.0, vision plan leap 3 Phase 3) ---------------------------
def test_client_evidence_names_folders_not_paths(desk):
    seed_client(desk, evidence_json=json.dumps({"rule": "under_clients", "work": 4, "folders": 2, "homes": [
        {"folder": "C:\\Users\\Pat\\Documents\\Clients\\Hartleys", "work": 2, "last_at": "", "local": True},
        {"folder": "\\\\fileserver\\share\\Clients\\Hartleys 2025", "work": 2, "last_at": "", "local": False},
    ]}))
    it = _only(desk, "client")
    assert it["evidence"] == ["Clients › Hartleys: 2 pieces of work", "Clients › Hartleys 2025: 2 pieces of work"]
    said = json.dumps(it, ensure_ascii=False)
    for part in ("C:", "Users", "Pat", "Documents", "fileserver", "share", "\\\\"):
        assert part not in said, part
    # One press each, both to the client's own routes; its home is the review.
    assert it["accept"]["confirm"] is False and it["decline"]["confirm"] is False
    assert it["accept"]["note"] == ("Gives Hartleys a page and keeps its folders, work and preferences together. "
                                    "Chats are told about Hartleys only in Hartleys' folders.")
    assert it["decline"]["note"] == "Iron Jarvis won't ask about Hartleys again."
    assert it["home"] == {"href": "/clients#waiting", "label": C.OPEN_LABEL}
    assert C.folder_label("C:\\Clients\\Hartleys\\2025") == "Hartleys › 2025"
    assert C.folder_label("/home/pat/Clients/Smith") == "Clients › Smith"
    # A folder right under the user's own folder never shows the user's name.
    assert C.folder_label("C:\\Users\\Pat\\Hartleys") == "Hartleys"
    assert C.folder_label("/home/pat/Smith") == "Smith"
    assert C.folder_label("\\\\fileserver\\share\\Hartleys") == "Hartleys"


def test_yes_through_the_inbox_confirms_the_client_and_links_its_folders(desk):
    if not _clients_routes(desk):
        pytest.skip("the client's own routes (builder A, daemon/routes/clients.py) are not in this build yet")
    cid = seed_client(desk)
    res = _press(desk, _only(desk, "client")["accept"])
    assert res.status_code == 200, res.text
    assert _status(desk, WorkClient, cid) == "confirmed"
    with session_scope(desk.engine) as db:
        linked = [r.folder for r in db.exec(select(WorkClientFolder).where(WorkClientFolder.client_id == cid))]
    assert linked, "confirming links the folders the name was seen in"
    assert [i for i in _inbox(desk)["items"] if i["kind"] == "client"] == []
