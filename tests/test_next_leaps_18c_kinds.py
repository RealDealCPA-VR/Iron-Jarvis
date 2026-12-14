"""18-c (build-out plan R4.39, idea 18 "Proof that a change helped"): EVERY
OTHER KIND GETS A BEFORE AND AFTER.

18-a measured agent instructions, skills and working habits. 18-c adds a
result for every other kind of change the owner accepts, counted from the
records (``improve/results`` reads the stores, ``improve/metrics`` counts by
rules fixed in code), and an honest "Not measured" for a kind with nothing to
count. Time is passed in (``now=``), never a sleep.

One case per kind, each with the break that turns it red:

* PREFERENCE (the phase's "done"): a kept preference whose correction
  stopped reads exactly "You corrected this 4 times in the two weeks before.
  Since: 0." from a seeded record; under 5 chat tasks since, "Not enough work
  yet" and no count; a correction the preference noticer would not count
  (another signature) is not counted;
* LESSON: a lesson for coding sessions compares the coding tasks in ITS
  folder only ("coding tasks in site finished 9 of 10 without help. Before,
  it was 6 of 10."); a session in another folder is never counted;
* TOOL: a tool that was made reads its calls that worked over all calls; a
  call before it was made is not counted;
* EXTENSION: an extension added for an ask with no way to do it reads that
  group's asks before and since it was first used; one already in use before
  the asks began makes no result;
* MEMORY TIDY-UP and FIX TO IRON JARVIS: "Not measured" with one sentence
  why, and never a number, even from a row that holds numbers;
* the undo table grows: a worse lesson is forgotten through the route (two
  presses), a worse preference is forgotten with its Undo in Activity; a
  lesson or preference already forgotten never warns;
* a store that cannot be read is named by its kind;
* ``results.py``/``metrics.py`` still never change anything.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.capability_search.miss_models import CapabilityMiss, MissGroup
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import ChatThreadRecord, DynamicToolRecord, ToolInvocation, UndoJournal
from iron_jarvis.harness.library_models import ACCEPTED as LIB_ACCEPTED
from iron_jarvis.harness.library_models import HarnessLibraryRecord
from iron_jarvis.harness.sessions import folder_key
from iron_jarvis.improve import metrics as M
from iron_jarvis.improve import results as R
from iron_jarvis.improve import undo_change as UC
from iron_jarvis.improve.models import ChangeResultRecord, SelfFixRecord
from iron_jarvis.learning.corrections import signature
from iron_jarvis.learning.models import LessonRecord
from iron_jarvis.memory.proposals import MemoryProposalRecord

YEAR = datetime.now(timezone.utc).year
ACCEPTED_AT = datetime(YEAR, 3, 12, 12, 0)
#: Five days after the accept: the after side's two weeks are still running.
SOON = ACCEPTED_AT + timedelta(days=5)
#: Eighteen days after: its two weeks are over and settled.
LATER = ACCEPTED_AT + timedelta(days=18)
CORRECTION = "Please stop using bullet points."
DONE_SENTENCE = "You corrected this 4 times in the two weeks before. Since: 0."
FOLDER = "C:/work/site"


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(tmp_path / "ij.db")
    init_db(eng)
    return eng


@pytest.fixture
def desk(tmp_path):
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    return SimpleNamespace(app=app, platform=p, engine=p.engine, client=TestClient(app))


def _iso(at: datetime) -> str:
    return at.replace(tzinfo=timezone.utc).isoformat()


def _add(engine, *rows) -> None:
    with session_scope(engine) as db:
        for row in rows:
            db.add(row)
        db.commit()
        for row in rows:
            db.refresh(row)
            db.expunge(row)


_N = [0]


def _chat(engine, at: datetime, *, corrected: bool = False, surface: "str | None" = None,
          folder: str = "", ok: bool = True, sig_words: str = CORRECTION) -> str:
    """One conversation with ONE task at ``at`` (a request and its reply),
    and, when ``corrected``, a second task a minute later: the correction."""
    _N[0] += 1
    msgs = [{"role": "user", "content": f"write the summary of report {_N[0]}", "at": _iso(at)},
            {"role": "assistant", "content": "Here it is.", "at": _iso(at + timedelta(seconds=20))}]
    if not ok:
        msgs[-1]["error"] = "it stopped"
    if corrected:
        msgs += [{"role": "user", "content": sig_words, "at": _iso(at + timedelta(minutes=1))},
                 {"role": "assistant", "content": "Understood.", "at": _iso(at + timedelta(minutes=2))}]
    row = ChatThreadRecord(title="t", messages_json=json.dumps(msgs), created_at=at,
                           updated_at=at + timedelta(minutes=3))
    if surface:
        row.surface = surface
        row.setup_json = json.dumps({"workspace_dir": folder})
    _add(engine, row)
    return row.id


def _work(engine, start: datetime, n: int, *, step_h: float = 6, **kw) -> None:
    for i in range(n):
        _chat(engine, start + timedelta(hours=step_h * i), **kw)


def _keep_preference(engine, at: datetime = ACCEPTED_AT) -> str:
    row = LessonRecord(text="Answer without bullet points.", source="preference", status="confirmed",
                       origin="noticed", signature=signature(CORRECTION), decided_at=at)
    _add(engine, row)
    return row.id


def _view(engine, rid: str, now: datetime) -> dict:
    return next(r for r in R.page(engine, now=now) if r["id"] == rid)


# --------------------------------------------------------------------------- #
# preference: the phase's "done"
# --------------------------------------------------------------------------- #
def _seed_preference(engine, *, after_tasks: int = 6, after_corrections: int = 0) -> str:
    pid = _keep_preference(engine)
    before = ACCEPTED_AT - timedelta(days=12)
    _work(engine, before, 4, corrected=True)
    _work(engine, before + timedelta(days=2), 6)
    _work(engine, ACCEPTED_AT + timedelta(hours=1), after_corrections, corrected=True)
    _work(engine, ACCEPTED_AT + timedelta(hours=2), after_tasks - after_corrections)
    # Old work, more than two weeks before the accept: never counted.
    _work(engine, ACCEPTED_AT - timedelta(days=20), 3, corrected=True)
    return pid


def test_a_kept_preference_whose_correction_stopped_shows_since_zero(engine):
    pid = _seed_preference(engine)
    out = R.refresh(engine, now=SOON)
    assert out["unreadable"] == [] and out["not_read"] == []
    view = _view(engine, f"preference:{pid}", SOON)
    assert view["words"] == DONE_SENTENCE
    assert view["state"] == M.READY and view["title"] == "Preference: Answer without bullet points."
    assert view["before"]["detail"] == {"times": 4} and view["after"]["detail"] == {"times": 0}
    # 14 tasks before (each correction is a task of its own, 4 of them), 6 since.
    assert (view["before"]["n"], view["before"]["good"]) == (14, 10)
    assert (view["after"]["n"], view["after"]["good"]) == (6, 6)
    assert view["verdict"] == M.BETTER and view["warning"] is False
    assert view["home"]["href"] == "/memory#prefs-kept"


def test_after_its_two_weeks_a_preference_says_so(engine):
    pid = _seed_preference(engine)
    R.refresh(engine, now=LATER)
    assert _view(engine, f"preference:{pid}", LATER)["words"] == (
        "You corrected this 4 times in the two weeks before. In the two weeks after: 0.")


def test_a_preference_with_too_little_work_since_has_no_count(engine):
    pid = _seed_preference(engine, after_tasks=2)
    R.refresh(engine, now=SOON)
    view = _view(engine, f"preference:{pid}", SOON)
    assert view["state"] == M.NOT_ENOUGH and view["verdict"] == ""
    assert view["words"] == "Not enough work yet: 2 of 5 tasks since you accepted this on 12 March."
    assert "corrected" not in view["words"]


def test_only_the_same_correction_is_counted(engine):
    pid = _keep_preference(engine)
    _work(engine, ACCEPTED_AT - timedelta(days=10), 6, corrected=True, sig_words="Stop adding emoji to replies.")
    _work(engine, ACCEPTED_AT + timedelta(hours=1), 5, corrected=True, sig_words="Please stop using bullet points.")
    R.refresh(engine, now=SOON)
    view = _view(engine, f"preference:{pid}", SOON)
    assert view["before"]["detail"] == {"times": 0} and view["after"]["detail"] == {"times": 5}
    # 12 tasks before, all without THIS correction; 5 of 10 since had it.
    assert view["words"] == ("This change may be making things worse: you corrected this 5 times since, 0 times "
                             "in the two weeks before.")


def test_the_same_correction_again_since_is_worse_and_offers_undo(engine):
    pid = _keep_preference(engine)
    _work(engine, ACCEPTED_AT - timedelta(days=10), 10)
    _work(engine, ACCEPTED_AT + timedelta(hours=1), 3, corrected=True)
    _work(engine, ACCEPTED_AT + timedelta(days=1), 2)
    R.refresh(engine, now=SOON)
    view = _view(engine, f"preference:{pid}", SOON)
    assert view["verdict"] == M.WORSE and view["warning"] is True
    assert view["words"] == ("This change may be making things worse: you corrected this 3 times since, 0 times "
                             "in the two weeks before.")
    assert view["undo"]["path"] == f"/changes/results/preference:{pid}/undo"
    assert view["undo"]["confirm"] is False


# --------------------------------------------------------------------------- #
# lesson for coding sessions
# --------------------------------------------------------------------------- #
def _accept_lesson(engine, folder: str = FOLDER, at: datetime = ACCEPTED_AT) -> str:
    row = HarnessLibraryRecord(folder_key=folder_key(folder), folder=folder, kind="lesson", status=LIB_ACCEPTED,
                               text="Run the page tests before saying done.", decided_at=at)
    _add(engine, row)
    return row.id


def _coding(engine, start: datetime, good: int, n: int, folder: str = FOLDER) -> None:
    for i in range(n):
        _chat(engine, start + timedelta(hours=6 * i), surface="build", folder=folder, ok=i < good)


def test_a_lesson_compares_the_coding_tasks_in_its_own_folder(engine):
    lid = _accept_lesson(engine)
    _coding(engine, ACCEPTED_AT - timedelta(days=5), 6, 10)
    _coding(engine, ACCEPTED_AT + timedelta(hours=1), 9, 10)
    # Another folder's sessions, all failing: never counted.
    _coding(engine, ACCEPTED_AT - timedelta(days=5), 0, 10, folder="C:/work/other")
    _coding(engine, ACCEPTED_AT + timedelta(hours=1), 0, 10, folder="C:/work/other")
    R.refresh(engine, now=LATER)
    view = _view(engine, f"lesson:{lid}", LATER)
    assert view["words"] == ("Since you accepted this on 12 March, coding tasks in site finished 9 of 10 without "
                             "help. Before, it was 6 of 10.")
    assert view["title"] == "Lesson for coding in site: Run the page tests before saying done."
    assert view["verdict"] == M.BETTER


def test_a_coding_task_the_person_helped_along_is_not_without_help(engine):
    from iron_jarvis.core.models import EventRecord

    lid = _accept_lesson(engine)
    _coding(engine, ACCEPTED_AT - timedelta(days=5), 10, 10)
    start = ACCEPTED_AT + timedelta(hours=1)
    threads = [_chat(engine, start + timedelta(hours=6 * i), surface="build", folder=FOLDER) for i in range(10)]
    events = []
    for i, tid in enumerate(threads[:4]):
        # Three cards the person answered (one by its bare id), and one that
        # Auto let through: no help.
        actor = "auto" if i == 3 else "app"
        th = tid if i == 2 else f"build:{tid}"
        at = start + timedelta(hours=6 * i, seconds=10)
        events.append(EventRecord(id=f"ev18c-{i}", type="interrupt.answered", created_at=at, payload_json=json.dumps(
            {"thread_id": th, "actor": actor, "decision": "once", "ask_id": f"ask18c-{i}", "at": _iso(at)})))
    _add(engine, *events)
    R.refresh(engine, now=LATER)
    view = _view(engine, f"lesson:{lid}", LATER)
    assert (view["after"]["n"], view["after"]["good"]) == (10, 7), view["after"]
    assert (view["before"]["n"], view["before"]["good"]) == (10, 10)


def test_an_ask_in_an_attempt_or_a_helper_run_is_the_coding_session_s_help(engine):
    """Every place ``eval.autonomy`` puts a coding session's ask: an
    attempt's (``build:<id>~try<n>``), a tool session's with no thread
    (``build:<id>``), and a HELPER run's (``options.build_session``, both
    spellings). Each one costs its task its "without help"."""
    from iron_jarvis.core.models import EventRecord, Session
    from iron_jarvis.harness.helpers import BUILD_SESSION_OPTION, HELPER_ORIGIN

    lid = _accept_lesson(engine)
    _coding(engine, ACCEPTED_AT - timedelta(days=5), 10, 10)
    start = ACCEPTED_AT + timedelta(hours=1)
    threads = [_chat(engine, start + timedelta(hours=6 * i), surface="build", folder=FOLDER) for i in range(10)]
    _add(engine,
         Session(id="sess18c-help1", origin=HELPER_ORIGIN, options_json=json.dumps({BUILD_SESSION_OPTION: threads[2]})),
         Session(id="sess18c-help2", origin=HELPER_ORIGIN,
                 options_json=json.dumps({BUILD_SESSION_OPTION: f"build:{threads[3]}"})))
    places = [
        {"thread_id": f"build:{threads[0]}~try1"},
        {"session_id": f"build:{threads[1]}~try2"},
        {"session_id": "sess18c-help1"},
        {"session_id": "sess18c-help2"},
    ]
    events = []
    for i, where in enumerate(places):
        at = start + timedelta(hours=6 * i, seconds=10)
        events.append(EventRecord(id=f"ev18c-try-{i}", type="interrupt.answered", created_at=at, payload_json=json.dumps(
            {**where, "actor": "app", "decision": "once", "ask_id": f"ask18c-try-{i}", "at": _iso(at)})))
    _add(engine, *events)
    R.refresh(engine, now=LATER)
    view = _view(engine, f"lesson:{lid}", LATER)
    assert (view["after"]["n"], view["after"]["good"]) == (10, 6), view["after"]


def test_a_worse_lesson_warns_and_its_undo_asks_twice(engine):
    lid = _accept_lesson(engine)
    _coding(engine, ACCEPTED_AT - timedelta(days=5), 8, 10)
    _coding(engine, ACCEPTED_AT + timedelta(hours=1), 4, 10)
    R.refresh(engine, now=LATER)
    view = _view(engine, f"lesson:{lid}", LATER)
    assert view["warning"] is True
    assert view["words"] == ("This change may be making things worse: 4 of 10 coding tasks without help since, "
                             "8 of 10 before.")
    assert view["undo"]["confirm"] is True and "can't be put back" in view["undo"]["note"]


# --------------------------------------------------------------------------- #
# tool, extension
# --------------------------------------------------------------------------- #
def test_a_tool_that_was_made_reads_its_calls_that_worked(engine):
    tool = DynamicToolRecord(name="count_words", description="Count the words in a file.", created_at=ACCEPTED_AT)
    _add(engine, tool)
    calls = [ToolInvocation(session_id="s1", agent_run_id="r1", tool="count_words", ok=i != 3,
                            created_at=ACCEPTED_AT + timedelta(hours=i + 1)) for i in range(12)]
    # A call of an older tool of the same name, before this one was made.
    calls.append(ToolInvocation(session_id="s1", agent_run_id="r1", tool="count_words", ok=False,
                                created_at=ACCEPTED_AT - timedelta(days=2)))
    _add(engine, *calls)
    R.refresh(engine, now=SOON)
    view = _view(engine, f"tool:{tool.id}", SOON)
    assert view["words"] == "Used 12 times since it was made on 12 March; 11 worked."
    assert view["before"] is None and view["verdict"] == "" and view["title"] == "New tool: count_words"
    R.refresh(engine, now=LATER)
    assert _view(engine, f"tool:{tool.id}", LATER)["words"] == (
        "Used 12 times in the two weeks after it was made on 12 March; 11 worked.")


def _seed_extension(engine, first_use: datetime, *, ext: str = "faxer", name: str = "Faxer",
                    tool: str = "mcp__faxer__send_fax") -> str:
    group = MissGroup(title="send a fax", key="fax send", count=5, first_at=ACCEPTED_AT - timedelta(days=13),
                      last_at=ACCEPTED_AT - timedelta(days=1),
                      extensions_json=json.dumps([{"id": ext, "name": name}]))
    _add(engine, group)
    _add(engine, *[CapabilityMiss(words="send this as a fax", query="send fax", group_id=group.id,
                                  created_at=ACCEPTED_AT - timedelta(days=1 + 2 * i)) for i in range(5)])
    _add(engine, ToolInvocation(session_id="s1", agent_run_id="r1", tool=tool, ok=True,
                                created_at=first_use))
    _work(engine, ACCEPTED_AT - timedelta(days=10), 6)
    _work(engine, ACCEPTED_AT + timedelta(hours=1), 6)
    return group.id


def test_an_added_extension_counts_its_asks_before_and_since(engine):
    gid = _seed_extension(engine, ACCEPTED_AT)
    R.refresh(engine, now=SOON)
    view = _view(engine, f"extension:{gid}", SOON)
    assert view["words"] == ("You asked for this 5 times in the two weeks before Iron Jarvis first used Faxer on 12 "
                             "March, with no way to do it. Since: 0.")
    assert view["verdict"] == "" and view["warning"] is False
    assert view["title"] == "Extension Faxer, for “send a fax”"
    assert "faxer" in view["home"]["href"]


def test_an_extension_that_runs_under_its_pack_s_name_is_dated_by_it(engine):
    """The Directory's ``sequential_thinking`` runs as ``sequentialthinking``
    (its ``tools_id``): its first use under that name dates the change."""
    gid = _seed_extension(engine, ACCEPTED_AT, ext="sequential_thinking", name="Step-by-step reasoning",
                          tool="mcp__sequentialthinking__sequentialthinking")
    R.refresh(engine, now=SOON)
    view = _view(engine, f"extension:{gid}", SOON)
    assert view["words"].startswith("You asked for this 5 times in the two weeks before Iron Jarvis first used "
                                    "Step-by-step reasoning on 12 March"), view["words"]


def test_a_sign_in_service_is_never_dated_by_a_tool_name(engine):
    """A Directory row that is signed in to (``connect_via`` oauth) runs no
    extension tools: a ledger name that happens to spell its id never dates
    it."""
    gid = _seed_extension(engine, ACCEPTED_AT, ext="google_drive", name="Google Drive",
                          tool="mcp__google_drive__list")
    R.refresh(engine, now=SOON)
    assert not [r for r in R.page(engine, now=SOON) if r["id"] == f"extension:{gid}"]


def test_an_extension_in_use_before_the_asks_began_is_not_a_change(engine):
    gid = _seed_extension(engine, ACCEPTED_AT - timedelta(days=30))
    R.refresh(engine, now=SOON)
    assert not [r for r in R.page(engine, now=SOON) if r["id"] == f"extension:{gid}"]


# --------------------------------------------------------------------------- #
# not measured: never a number
# --------------------------------------------------------------------------- #
def test_a_memory_tidy_up_is_not_measured_and_a_kept_fix_waits_with_no_number(engine):
    """21-c moved the kept fix ON PURPOSE: it is no longer "not measured" but
    WAITS for a version that holds it (``metrics.WAITS_FOR``; its count is
    pinned in ``test_next_leaps_21c_proof``). This one has no source folder
    to read, so it waits, with no number."""
    tidy = MemoryProposalRecord(kind="duplicate", rationale="Two notes say the same thing.",
                                suggested_action="Merge the two notes", status="approved", decided_at=ACCEPTED_AT)
    fix = SelfFixRecord(id="selffix_1", title="The page reader keeps failing", status="kept", commit_sha="abc123",
                        decided_at=ACCEPTED_AT)
    _add(engine, tidy, fix)
    # Work all around them: none of it is ever counted for these kinds.
    _work(engine, ACCEPTED_AT - timedelta(days=5), 8)
    _work(engine, ACCEPTED_AT + timedelta(hours=1), 8)
    R.refresh(engine, now=SOON)
    views = {r["id"]: r for r in R.page(engine, now=SOON)}
    t, f = views[f"tidy_up:{tidy.id}"], views["self_fix:selffix_1"]
    assert t["words"] == "Not measured: a tidy-up changes notes, not how work goes."
    assert f["words"] == M.WAITS_FOR[M.KIND_SELF_FIX]
    assert (t["state"], f["state"]) == (M.NOT_MEASURED, M.WAITING)
    for v in (t, f):
        assert v["before"] is None and v["after"] is None
        assert v["verdict"] == "" and v["warning"] is False and v["undo"] is None
        assert not re.search(r"\d", v["words"])
    assert t["title"] == "Memory tidy-up: Merge the two notes"
    # Even a row that holds numbers (written by mistake or by hand) never
    # shows one for an unmeasured kind.
    with session_scope(engine) as db:
        row = db.get(ChangeResultRecord, f"tidy_up:{tidy.id}")
        row.before_json = json.dumps({"n": 7, "good": 3, "words": "3 of 7"})
        row.after_json = json.dumps({"n": 9, "good": 9, "words": "9 of 9"})
        row.state, row.verdict = M.READY, M.WORSE
        db.add(row)
        db.commit()
    again = _view(engine, f"tidy_up:{tidy.id}", SOON)
    assert again["before"] is None and again["after"] is None and not re.search(r"\d", again["words"])
    assert again["warning"] is False and again["undo"] is None and again["keep"] is None


# --------------------------------------------------------------------------- #
# the undo table grows: lesson and preference, through the route
# --------------------------------------------------------------------------- #
def test_undo_forgets_a_worse_lesson_through_the_route(desk):
    e = desk.engine
    lid = _accept_lesson(e)
    _coding(e, ACCEPTED_AT - timedelta(days=5), 8, 10)
    _coding(e, ACCEPTED_AT + timedelta(hours=1), 4, 10)
    R.refresh(e, now=LATER)
    rid = f"lesson:{lid}"
    r = desk.client.post(f"/changes/results/{rid}/undo")
    assert r.status_code == 200, r.text
    assert r.json()["words"].startswith("Forgot the lesson: it no longer rides coding sessions in site.")
    with session_scope(e) as db:
        assert db.get(HarnessLibraryRecord, lid) is None
        assert db.get(ChangeResultRecord, rid).undone_at is not None


def test_undo_forgets_a_worse_preference_with_its_undo_in_activity(desk):
    e = desk.engine
    pid = _keep_preference(e)
    _work(e, ACCEPTED_AT - timedelta(days=10), 10)
    _work(e, ACCEPTED_AT + timedelta(hours=1), 3, corrected=True)
    _work(e, ACCEPTED_AT + timedelta(days=1), 2)
    R.refresh(e, now=SOON)
    rid = f"preference:{pid}"
    r = desk.client.post(f"/changes/results/{rid}/undo")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["words"] == ("Forgot the preference “Answer without bullet points.”. Activity › Your day lists it, "
                             "with Undo.")
    with session_scope(e) as db:
        assert db.get(LessonRecord, pid) is None
        inv = db.get(ToolInvocation, body["journal"])
        assert inv is not None and inv.tool == "preference_forget"
        assert db.exec(select(UndoJournal).where(UndoJournal.action_id == body["journal"])).first() is not None
    # The one Undo puts the preference back.
    back = desk.client.post(f"/undo/{body['journal']}")
    assert back.status_code == 200, back.text
    with session_scope(e) as db:
        assert db.get(LessonRecord, pid) is not None


def _worse_preference(e) -> str:
    pid = _keep_preference(e)
    _work(e, ACCEPTED_AT - timedelta(days=10), 10)
    _work(e, ACCEPTED_AT + timedelta(hours=1), 3, corrected=True)
    _work(e, ACCEPTED_AT + timedelta(days=1), 2)
    R.refresh(e, now=SOON)
    return pid


def test_a_preference_put_back_from_activity_is_counted_again(desk):
    """Undo this change, then Activity's Undo of it: the preference is in
    force again, so its result no longer says "Undone" (on the page at once,
    and in its row at the next count), its warning is gone as Keep it does,
    and it is counted again."""
    e = desk.engine
    pid = _worse_preference(e)
    rid = f"preference:{pid}"
    body = desk.client.post(f"/changes/results/{rid}/undo").json()
    assert _view(e, rid, SOON)["words"].startswith("Undone on ")
    assert desk.client.post(f"/undo/{body['journal']}").status_code == 200
    view = _view(e, rid, SOON)
    assert view["undone"] is False and not view["words"].startswith("Undone"), view["words"]
    assert view["warning"] is False and view["undo"] is None
    R.refresh(e, now=SOON + timedelta(days=1))
    with session_scope(e) as db:
        row = db.get(ChangeResultRecord, rid)
        assert row.undone_at is None and row.undone_words is None and row.kept_at is not None
        assert UC.loads(row.undo_json).get("put_back_at")
        assert row.checked_at == SOON + timedelta(days=1)  # counted again
    view = _view(e, rid, SOON + timedelta(days=1))
    assert view["kept"] is True and view["undone"] is False and view["warning"] is False
    assert "corrected this 3 times" in view["words"] or "Since: 3" in view["words"], view["words"]


def test_every_change_put_back_after_undo_is_counted_again_and_only_then(desk):
    """The same for every kind whose Undo here can itself be taken back: an
    agent's instructions (Activity's Undo of the undo) and a new skill
    (Restore on the Skills page). An agent's instructions edited by hand
    after the undo are NOT the change back in force: it stays undone."""
    import os

    from tests.test_next_leaps_18b_undo import (
        AFTER_TEXT,
        _approve,
        _instructions,
        _proposal,
        _skill_file,
        _worse_coach,
    )
    from tests.test_next_leaps_18a_results import ACCEPTED_AT as ACCEPTED_18A
    from tests.test_next_leaps_18a_results import LATER as LATER_18A

    e = desk.engine
    rid = _worse_coach(desk)
    out = desk.client.post(f"/changes/results/{rid}/undo").json()
    # A hand edit after the undo: not the accepted text, not Activity's Undo.
    assert desk.client.put("/agents/Research/files/instructions", json={"text": "My own words now."}).status_code == 200
    R.refresh(e, now=LATER_18A + timedelta(days=1))
    with session_scope(e) as db:
        assert db.get(ChangeResultRecord, rid).undone_at is not None
    # Put back exactly, from Activity: counted again.
    desk.client.put("/agents/Research/files/instructions", json={"text": "Sort the reports by client.\nAsk before "
                                                                           "deleting anything."})
    back = desk.client.post(f"/undo/{out['journal']}")
    assert back.status_code == 200, back.text
    assert _instructions(desk) == AFTER_TEXT
    R.refresh(e, now=LATER_18A + timedelta(days=2))
    with session_scope(e) as db:
        row = db.get(ChangeResultRecord, rid)
        assert row.undone_at is None and row.kept_at is not None

    pid = _proposal(desk, kind="create", name="weekly-report", body="Write the weekly report.")
    _approve(desk, pid)
    path = _skill_file(desk, "weekly-report")
    os.utime(path, (path.stat().st_atime, (ACCEPTED_18A - timedelta(minutes=1)).replace(
        tzinfo=timezone.utc).timestamp()))
    R.refresh(e, now=LATER_18A + timedelta(days=3))
    sid = f"skill:{pid}"
    r = desk.client.post(f"/changes/results/{sid}/undo")
    assert r.status_code == 200, r.text
    R.refresh(e, now=LATER_18A + timedelta(days=4))
    with session_scope(e) as db:
        assert db.get(ChangeResultRecord, sid).undone_at is not None
    assert desk.client.post("/skills/curator/weekly-report/restore").status_code == 200
    R.refresh(e, now=LATER_18A + timedelta(days=5))
    with session_scope(e) as db:
        row = db.get(ChangeResultRecord, sid)
        assert row.undone_at is None and row.kept_at is not None


def test_an_undo_still_running_is_never_taken_for_a_put_back(desk):
    """A count that runs between Undo's claim and its move (the skill is
    still in the folder, the outcome not written yet) leaves it undone."""
    import os

    from tests.test_next_leaps_18a_results import ACCEPTED_AT as ACCEPTED_18A
    from tests.test_next_leaps_18a_results import LATER as LATER_18A
    from tests.test_next_leaps_18b_undo import _approve, _proposal, _skill_file

    e = desk.engine
    pid = _proposal(desk, kind="create", name="weekly-report", body="Write the weekly report.")
    _approve(desk, pid)
    path = _skill_file(desk, "weekly-report")
    os.utime(path, (path.stat().st_atime, (ACCEPTED_18A - timedelta(minutes=1)).replace(
        tzinfo=timezone.utc).timestamp()))
    R.refresh(e, now=LATER_18A + timedelta(days=3))
    sid = f"skill:{pid}"
    assert UC._claim(e, sid, LATER_18A + timedelta(days=3, hours=1))  # noqa: SLF001
    R.refresh(e, now=LATER_18A + timedelta(days=4))
    with session_scope(e) as db:
        assert db.get(ChangeResultRecord, sid).undone_at is not None
    assert path.exists()


def test_an_undone_preference_still_forgotten_stays_undone(desk):
    """Only the put-back reopens it: a count after Undo this change, with
    the preference still forgotten, keeps "Undone"."""
    e = desk.engine
    pid = _worse_preference(e)
    rid = f"preference:{pid}"
    assert desk.client.post(f"/changes/results/{rid}/undo").status_code == 200
    R.refresh(e, now=SOON + timedelta(days=1))
    with session_scope(e) as db:
        assert db.get(ChangeResultRecord, rid).undone_at is not None
    assert _view(e, rid, SOON + timedelta(days=1))["words"].startswith("Undone on ")


def test_a_preference_changed_since_the_accept_is_not_forgotten_by_undo(desk):
    """Its sentence was edited after its result was made: Undo refuses in
    words, and the preference stays."""
    from iron_jarvis.learning import preferences as prefs

    e = desk.engine
    pid = _worse_preference(e)
    rid = f"preference:{pid}"
    prefs.edit(e, pid, "Use numbered lists instead of bullet points.")
    r = desk.client.post(f"/changes/results/{rid}/undo")
    assert r.status_code == 409 and r.json()["detail"] == UC.PREFERENCE_CHANGED, r.text
    with session_scope(e) as db:
        assert db.get(LessonRecord, pid) is not None
        assert db.get(ChangeResultRecord, rid).undone_at is None
    # The forget's own transaction refuses too (the edit lands between the
    # route's read and the forget).
    with pytest.raises(prefs.PreferenceChanged):
        prefs.forget(e, pid, expect_text="Answer without bullet points.")


def test_a_lesson_or_preference_forgotten_on_its_own_page_never_warns(engine):
    lid = _accept_lesson(engine)
    _coding(engine, ACCEPTED_AT - timedelta(days=5), 8, 10)
    _coding(engine, ACCEPTED_AT + timedelta(hours=1), 4, 10)
    pid = _keep_preference(engine)
    _work(engine, ACCEPTED_AT - timedelta(days=10), 10)
    _work(engine, ACCEPTED_AT + timedelta(hours=1), 3, corrected=True)
    _work(engine, ACCEPTED_AT + timedelta(days=1), 2)
    R.refresh(engine, now=SOON)
    assert _view(engine, f"preference:{pid}", SOON)["warning"] is True
    with session_scope(engine) as db:
        db.delete(db.get(HarnessLibraryRecord, lid))
        db.delete(db.get(LessonRecord, pid))
        db.commit()
    for rid in (f"lesson:{lid}", f"preference:{pid}"):
        view = _view(engine, rid, LATER)
        assert view["warning"] is False and view["undo"] is None, rid
    with session_scope(engine) as db:
        assert UC.taken_back(db, db.get(ChangeResultRecord, f"lesson:{lid}")) == UC.LESSON_GONE
        assert UC.taken_back(db, db.get(ChangeResultRecord, f"preference:{pid}")) == UC.PREFERENCE_GONE


# --------------------------------------------------------------------------- #
# a store that cannot be read; nothing here changes anything
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind,reader,label", [
    ("lesson", "_lesson_changes", "lessons for coding sessions"),
    ("preference", "_preference_changes", "preferences"),
    ("tool", "_tool_changes", "tools"),
    ("extension", "_extension_changes", "extensions"),
    ("tidy_up", "_tidy_up_changes", "memory tidy-ups"),
    ("self_fix", "_self_fix_changes", "fixes to Iron Jarvis"),
])
def test_a_store_that_cannot_be_read_is_named_by_its_kind(engine, monkeypatch, kind, reader, label):
    def boom(_engine, _since):
        raise RuntimeError("the table is locked")

    stores = tuple((kinds, boom if fn.__name__ == reader else fn) for kinds, fn in R.STORES)
    monkeypatch.setattr(R, "STORES", stores)
    out = R.refresh(engine, now=SOON)
    assert out["unreadable"] == [kind]
    assert R.unreadable_labels(R.last_check(engine)) == [f"{R.LABEL} ({label})"]


def test_a_read_past_its_bound_is_named_never_a_part_count(engine, monkeypatch):
    """More chats or coding sessions in a change's days than one read takes:
    the result is named as not read (its kind in ``unreadable``), never a
    count of part of them. Each bound is reached by its own kind."""
    pid = _seed_preference(engine)
    lid = _accept_lesson(engine)
    _coding(engine, ACCEPTED_AT - timedelta(days=5), 6, 6)
    _coding(engine, ACCEPTED_AT + timedelta(hours=1), 6, 6)
    gid = _seed_extension(engine, ACCEPTED_AT)
    monkeypatch.setattr(R, "THREADS_MAX", 5)
    out = R.refresh(engine, now=SOON)
    assert set(out["unreadable"]) == {"preference", "lesson", "extension"}, out
    assert set(out["not_read"]) == {f"preference:{pid}", f"lesson:{lid}", f"extension:{gid}"}
    for rid in out["not_read"]:
        assert _view(engine, rid, SOON)["before"] is None, rid


def test_conversations_read_a_page_at_a_time_count_the_same(engine, monkeypatch):
    """Paging the conversations (``CHAT_PAGE``) changes no number."""
    pid = _seed_preference(engine)
    monkeypatch.setattr(R, "CHAT_PAGE", 2)
    R.refresh(engine, now=SOON)
    assert _view(engine, f"preference:{pid}", SOON)["words"] == DONE_SENTENCE


def test_every_kind_has_a_store_and_a_measure_or_a_reason():
    stored = {k for kinds, _ in R.STORES for k in kinds}
    measured = {k for kinds, _ in R.MEASURERS for k in kinds}
    assert stored == set(R.KINDS)
    assert measured | set(M.NOT_MEASURED_WHY) == set(R.KINDS)
    assert not measured & set(M.NOT_MEASURED_WHY)


def test_results_still_change_nothing():
    root = Path(R.__file__).parent
    for name in ("results.py", "metrics.py"):
        src = (root / name).read_text(encoding="utf-8").replace("\r\n", "\n")
        for forbidden in ("forget(", "journal_removal", "remove_pack", ".delete(", "/undo", "archive"):
            assert forbidden not in src, (name, forbidden)


# --------------------------------------------------------------------------- #
# where it reaches the owner: the page and chat
# --------------------------------------------------------------------------- #
def test_the_page_and_chat_carry_every_kind(desk):
    import asyncio

    from iron_jarvis.inbox import tools as IT
    from iron_jarvis.settings.records import record_tools_for

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    at = now - timedelta(days=3)
    e = desk.engine
    pid = _keep_preference(e, at=at)
    _work(e, at - timedelta(days=10), 6, corrected=True)
    _work(e, at + timedelta(hours=1), 6)
    tidy = MemoryProposalRecord(kind="duplicate", rationale="Two notes say the same thing.",
                                suggested_action="Merge the two notes", status="approved", decided_at=at)
    _add(e, tidy)
    R.refresh(e)
    body = desk.client.get("/improvements").json()
    got = {r["id"]: r for r in body["results"]}
    assert got[f"preference:{pid}"]["words"] == "You corrected this 6 times in the two weeks before. Since: 0."
    assert got[f"tidy_up:{tidy.id}"]["words"] == "Not measured: a tidy-up changes notes, not how work goes."
    assert body["total"] == 0  # a result is not a suggestion

    for words in ("did that preference help?", "has the lesson made a difference?",
                  "did the extension help", "did the tool you made help?", "has the memory tidy-up helped?",
                  "did that fix help?"):
        assert IT.RESULTS in record_tools_for(words), words
    # The answer to a worse result, for the kinds with an Undo here.
    for words in ("undo the preference I kept", "undo the lesson, it's making things worse",
                  "take back that preference you suggested, it made things worse"):
        assert {IT.RESULTS, IT.ANSWER} <= set(record_tools_for(words)), words
    # The model is told every kind is in scope.
    for kind_words in ("lesson for coding sessions", "kept preference", "tool Iron Jarvis made", "extension",
                       "memory tidy-up", "fix to Iron Jarvis"):
        assert kind_words in IT.ChangeResultsTool.description, kind_words
    tool = desk.platform.registry.get(IT.RESULTS)
    out = asyncio.run(tool.execute({}, SimpleNamespace()))
    assert out.ok, out.error
    assert ("Preference: Answer without bullet points.: You corrected this 6 times in the two weeks before. "
            "Since: 0.") in out.output
    assert "Memory tidy-up: Merge the two notes: Not measured: a tidy-up changes notes, not how work goes." in out.output
    tidy_row = next(r for r in out.data["results"] if r["id"] == f"tidy_up:{tidy.id}")
    assert tidy_row["before"] is None and tidy_row["after"] is None and tidy_row["state"] == M.NOT_MEASURED


# --------------------------------------------------------------------------- #
# review: an undone change stays undone until it is really put back
# --------------------------------------------------------------------------- #
def test_an_improved_skills_undo_still_reads_undone_on_the_page_and_after_the_next_count(desk):
    """The improvement's own ledger row is what its Undo undoes, so that
    row's ``undone_at`` is set by the Undo itself: only ``taken_back``
    (already undone) keeps the result from reading as put back."""
    from tests.test_next_leaps_18a_results import LATER as LATER_18A
    from tests.test_next_leaps_18b_undo import _worse_refine

    e = desk.engine
    rid, _original = _worse_refine(desk)
    r = desk.client.post(f"/changes/results/{rid}/undo")
    assert r.status_code == 200, r.text
    day = LATER_18A + timedelta(days=1)
    view = _view(e, rid, day)
    assert view["undone"] is True and view["words"].startswith("Undone on "), view["words"]
    R.refresh(e, now=day)
    with session_scope(e) as db:
        assert db.get(ChangeResultRecord, rid).undone_at is not None
    view = _view(e, rid, day)
    assert view["undone"] is True and view["words"].startswith("Undone on "), view["words"]


def test_a_preference_put_back_then_forgotten_on_the_memory_page_stays_undone(desk):
    """Undo this change, Activity's Undo of it, then Forget on the Memory
    page before any count: the forget's ledger row is undone, but the
    preference is gone again, so the result stays "Undone"."""
    e = desk.engine
    pid = _worse_preference(e)
    rid = f"preference:{pid}"
    body = desk.client.post(f"/changes/results/{rid}/undo").json()
    assert desk.client.post(f"/undo/{body['journal']}").status_code == 200
    assert desk.client.delete(f"/memory/preferences/{pid}").status_code == 200
    with session_scope(e) as db:
        assert db.get(ToolInvocation, body["journal"]).undone_at is not None
    assert _view(e, rid, SOON)["words"].startswith("Undone on ")
    R.refresh(e, now=SOON + timedelta(days=1))
    with session_scope(e) as db:
        assert db.get(ChangeResultRecord, rid).undone_at is not None
    assert _view(e, rid, SOON + timedelta(days=1))["words"].startswith("Undone on ")


# --------------------------------------------------------------------------- #
# review: chat tells a result's words only to a turn that may be told them
# --------------------------------------------------------------------------- #
def _chat_ctx(desk):
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(workspace=Path(desk.platform.config.home), session_id="chat", agent_run_id="",
                       config=desk.platform.config, event_bus=desk.platform.event_bus, engine=desk.engine)


def _told(desk, tool: str, args: "dict | None" = None):
    import asyncio

    out = asyncio.run(desk.platform.registry.get(tool).execute(args or {}, _chat_ctx(desk)))
    assert out.ok, out.error
    return out


def test_an_ask_said_only_in_local_only_chats_is_named_only_to_a_turn_that_stays_home(desk, monkeypatch):
    """20-a's rule for the same words (``MissGroup.title_local_only``): an
    extension result's title carries the ask; chat names it only to a turn
    that itself stays on this network, in change_results, its data rows,
    its ``about`` filter and suggestion_list's results. A group whose title
    changed since the count is unsure: neutral too."""
    from iron_jarvis.inbox import tools as IT
    from iron_jarvis.providers import egress

    e = desk.engine
    gid = _seed_extension(e, ACCEPTED_AT)
    with session_scope(e) as db:
        g = db.get(MissGroup, gid)
        g.title_local_only = True
        db.add(g)
        db.commit()
    R.refresh(e, now=SOON)
    monkeypatch.setattr(R, "utcnow", lambda: SOON)
    rid = f"extension:{gid}"
    # The page is the owner's own: the ask as it was asked.
    page = {r["id"]: r for r in desk.client.get("/improvements").json()["results"]}
    assert page[rid]["title"] == "Extension Faxer, for “send a fax”"

    def said(withheld: bool) -> None:
        out = _told(desk, IT.RESULTS)
        assert ("send a fax" in out.output) is not withheld, out.output
        titles = [str(r["title"]) for r in out.data["results"]]
        assert any("send a fax" in t for t in titles) is not withheld, titles
        if withheld:
            assert "Extension Faxer, for " + R.LOCAL_ONLY_ASK in out.output, out.output
            # Its words never match a filter (a match would say they are there).
            assert _told(desk, IT.RESULTS, {"about": "send a fax"}).data["results"] == []
        listed = _told(desk, IT.LIST).output
        assert ("send a fax" in listed) is not withheld, listed

    said(withheld=True)
    with egress.local_only_scope(True):
        said(withheld=False)
    with egress.local_only_scope(True, "anthropic"):
        said(withheld=True)
    # Said outside Local only too: told to any turn.
    with session_scope(e) as db:
        g = db.get(MissGroup, gid)
        g.title_local_only = False
        db.add(g)
        db.commit()
    said(withheld=False)
    # Its title changed after the count: whether the old words were Local
    # only is not known, so they stay home.
    with session_scope(e) as db:
        g = db.get(MissGroup, gid)
        g.title = "fax the form"
        db.add(g)
        db.commit()
    said(withheld=True)


CLIENT = "D:/Clients/Hartleys"
OTHER_CLIENT = "D:/Clients/Smith"


def test_a_lesson_in_a_clients_folder_is_told_only_where_the_client_wall_lets_it(desk, monkeypatch):
    """03-a's rule (``wall.may_tell``): a lesson's result names its folder and
    the lesson's words. Asked from another client's chat, change_results,
    its ``about`` filter, suggestion_list and suggestion_answer's undo name
    it neutrally (the Undo still works, by its id); asked in its own folder,
    it is told whole."""
    from iron_jarvis.inbox import tools as IT
    from iron_jarvis.workmap.clients import wall

    e = desk.engine
    lid = _accept_lesson(e, folder=CLIENT)
    _coding(e, ACCEPTED_AT - timedelta(days=5), 8, 10, folder=CLIENT)
    _coding(e, ACCEPTED_AT + timedelta(hours=1), 4, 10, folder=CLIENT)
    R.refresh(e, now=LATER)
    monkeypatch.setattr(R, "utcnow", lambda: LATER)
    rid = f"lesson:{lid}"

    def leaks(text: str) -> bool:
        return "Hartleys" in text or "Run the page tests" in text

    with wall.turn_scope(wall.turn_wall(e, CLIENT, "did the lesson help?")):
        own = _told(desk, IT.RESULTS).output
    assert "Lesson for coding in Hartleys: Run the page tests" in own, own
    assert "4 of 10 coding tasks without help since, 8 of 10 before" in own

    with wall.turn_scope(wall.turn_wall(e, OTHER_CLIENT, "did the lesson help?")):
        out = _told(desk, IT.RESULTS)
        assert not leaks(out.output), out.output
        assert not any(leaks(str(r["title"])) for r in out.data["results"]), out.data
        assert f"{IT.RESULT_WALLED_TITLE}: {IT.RESULT_WALLED_WORSE}" in out.output, out.output
        assert f"[{rid}]" in out.output and "undo = Undo this change" in out.output
        assert _told(desk, IT.RESULTS, {"about": "Hartleys"}).data["results"] == []
        listed = _told(desk, IT.LIST).output
        assert not leaks(listed) and IT.RESULT_WALLED_TITLE in listed, listed
        done = _told(desk, IT.ANSWER, {"id": rid, "answer": "undo"})
        assert not leaks(done.output) and not leaks(str(done.data)), done.output
    with session_scope(e) as db:
        assert db.get(HarnessLibraryRecord, lid) is None


PREF_WORDS = "Hartleys reports use the long date format."


def _client_chat(e, folder: str) -> str:
    row = ChatThreadRecord(title="t", messages_json="[]", created_at=ACCEPTED_AT - timedelta(days=3),
                           updated_at=ACCEPTED_AT - timedelta(days=3))
    row.setup_json = json.dumps({"workspace_dir": folder})
    _add(e, row)
    return row.id


@pytest.mark.parametrize("source", ["went_wrong", "reflected"])
def test_a_preference_from_a_clients_chat_is_told_only_where_told_lessons_lets_it(desk, monkeypatch, source):
    """Review 3 (v1.507.0's rule): a kept preference whose source is walled
    (``preferences.WALLED_SOURCES``) is the owner's correction in a client's
    chat. Asked from another client's chat, change_results, its data rows,
    its ``about`` filter, suggestion_list and suggestion_answer's undo name
    it neutrally, before the undo and after it (forgotten: judged by the
    source and links its way back kept); in its own folder it is told whole,
    the undo's words too. A preference of any other source is told as it
    is."""
    from iron_jarvis.inbox import tools as IT
    from iron_jarvis.learning.preferences import chat_evidence
    from iron_jarvis.workmap.clients import wall

    e = desk.engine
    tid = _client_chat(e, CLIENT)
    walled = LessonRecord(text=PREF_WORDS, source=source, status="confirmed", origin="noticed",
                          signature=signature(CORRECTION), decided_at=ACCEPTED_AT,
                          evidence_json=json.dumps([chat_evidence("no, the long date format", tid)]))
    plain = LessonRecord(text="Answer in short paragraphs.", source="preference", status="confirmed",
                         origin="noticed", signature=signature("Shorter paragraphs please."),
                         decided_at=ACCEPTED_AT - timedelta(hours=1))
    _add(e, walled, plain)
    _work(e, ACCEPTED_AT - timedelta(days=10), 10)
    _work(e, ACCEPTED_AT + timedelta(hours=1), 3, corrected=True)
    _work(e, ACCEPTED_AT + timedelta(days=1), 2)
    R.refresh(e, now=SOON)
    monkeypatch.setattr(R, "utcnow", lambda: SOON)
    rid = f"preference:{walled.id}"

    def leaks(text: str) -> bool:
        return "Hartleys" in text or "long date" in text

    # The page is the owner's own: told whole.
    page = {r["id"]: r for r in desk.client.get("/improvements").json()["results"]}
    assert page[rid]["title"] == f"Preference: {PREF_WORDS}"
    with wall.turn_scope(wall.turn_wall(e, CLIENT, "did the preference help?")):
        own = _told(desk, IT.RESULTS).output
    assert f"Preference: {PREF_WORDS}: This change may be making things worse" in own, own

    def walled_from_other_client(*, warning: bool) -> None:
        out = _told(desk, IT.RESULTS)
        assert not leaks(out.output), out.output
        assert not any(leaks(str(r["title"])) for r in out.data["results"]), out.data
        words = IT.RESULT_WALLED_WORSE if warning else IT.RESULT_WALLED_WORDS
        assert f"{IT.RESULT_WALLED_PREFERENCE}: {words}" in out.output, out.output
        # Another source is told as it is.
        assert "Preference: Answer in short paragraphs." in out.output, out.output
        assert _told(desk, IT.RESULTS, {"about": "Hartleys"}).data["results"] == []
        assert _told(desk, IT.RESULTS, {"about": "long date"}).data["results"] == []
        listed = _told(desk, IT.LIST).output
        assert not leaks(listed) and IT.RESULT_WALLED_PREFERENCE in listed, listed

    with wall.turn_scope(wall.turn_wall(e, OTHER_CLIENT, "did the preference help?")):
        walled_from_other_client(warning=True)
        out = _told(desk, IT.RESULTS).output
        assert f"[{rid}]" in out and "undo = Undo this change" in out, out
        done = _told(desk, IT.ANSWER, {"id": rid, "answer": "undo"})
        assert not leaks(done.output) and not leaks(str(done.data)), done.output
        assert done.output.startswith(f"Undo this change: {IT.RESULT_WALLED_PREFERENCE}."), done.output
    with session_scope(e) as db:
        assert db.get(LessonRecord, walled.id) is None
    # Forgotten: judged by the source and links its way back kept.
    with wall.turn_scope(wall.turn_wall(e, OTHER_CLIENT, "did the preference help?")):
        walled_from_other_client(warning=False)
    with wall.turn_scope(wall.turn_wall(e, CLIENT, "did the preference help?")):
        own = _told(desk, IT.RESULTS).output
    assert f"Preference: {PREF_WORDS}: Undone on " in own and f"Forgot the preference “{PREF_WORDS}”" in own, own


def test_a_forgotten_preference_whose_source_was_never_kept_is_not_told(desk, monkeypatch):
    """Fail closed: a preference result whose record is gone and whose way
    back holds no source (read before it was kept) is named neutrally."""
    from iron_jarvis.inbox import tools as IT
    from iron_jarvis.workmap.clients import wall

    e = desk.engine
    pid = _worse_preference(e)
    rid = f"preference:{pid}"
    with session_scope(e) as db:
        row = db.get(ChangeResultRecord, rid)
        assert UC.loads(row.undo_json).get("source") == "preference"
        row.undo_json = json.dumps({"way": UC.WAY_PREFERENCE, "text": "Answer without bullet points."})
        db.add(row)
        db.delete(db.get(LessonRecord, pid))
        db.commit()
    monkeypatch.setattr(R, "utcnow", lambda: SOON)
    with wall.turn_scope(wall.turn_wall(e, OTHER_CLIENT, "did the preference help?")):
        out = _told(desk, IT.RESULTS).output
    assert "bullet points" not in out and IT.RESULT_WALLED_PREFERENCE in out, out


def _wall_raises(_platform, _rows):
    raise RuntimeError("unreadable")


def _wall_answers_too_few(_platform, rows):
    return [True] * (len(rows) - 1)


def _wall_answers_too_many(_platform, rows):
    return [True] * (len(rows) + 1)


@pytest.mark.parametrize("bad_wall", [_wall_raises, _wall_answers_too_few, _wall_answers_too_many],
                         ids=["raises", "too_few", "too_many"])
def test_a_wall_that_cannot_be_read_tells_its_kind_neutrally(desk, monkeypatch, bad_wall):
    """Every kind in ``RESULT_WALLS`` fails closed when its wall raises or
    answers out of step (fewer or more verdicts than rows): ``zip`` would
    stop early or pair a stray verdict, so the guard walls the whole kind."""
    from iron_jarvis.inbox import tools as IT

    e = desk.engine
    pid = _worse_preference(e)
    lid = _accept_lesson(e)
    R.refresh(e, now=SOON)
    monkeypatch.setattr(R, "utcnow", lambda: SOON)

    monkeypatch.setattr(IT, "RESULT_WALLS", tuple((k, bad_wall) for k, _w in IT.RESULT_WALLS))
    assert {k for k, _w in IT.RESULT_WALLS} == {"lesson", "preference"}
    out = _told(desk, IT.RESULTS)
    titles = {r["id"]: r["title"] for r in out.data["results"]}
    assert titles[f"preference:{pid}"] == IT.RESULT_WALLED_PREFERENCE, titles
    assert titles[f"lesson:{lid}"] == IT.RESULT_WALLED_TITLE, titles
    assert "bullet points" not in out.output, out.output
    assert "Run the page tests" not in out.output, out.output
