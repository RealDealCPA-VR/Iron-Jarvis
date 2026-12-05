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


def _seed_extension(engine, first_use: datetime) -> str:
    group = MissGroup(title="send a fax", key="fax send", count=5, first_at=ACCEPTED_AT - timedelta(days=13),
                      last_at=ACCEPTED_AT - timedelta(days=1),
                      extensions_json=json.dumps([{"id": "faxer", "name": "Faxer"}]))
    _add(engine, group)
    _add(engine, *[CapabilityMiss(words="send this as a fax", query="send fax", group_id=group.id,
                                  created_at=ACCEPTED_AT - timedelta(days=1 + 2 * i)) for i in range(5)])
    _add(engine, ToolInvocation(session_id="s1", agent_run_id="r1", tool="mcp__faxer__send_fax", ok=True,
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


def test_an_extension_in_use_before_the_asks_began_is_not_a_change(engine):
    gid = _seed_extension(engine, ACCEPTED_AT - timedelta(days=30))
    R.refresh(engine, now=SOON)
    assert not [r for r in R.page(engine, now=SOON) if r["id"] == f"extension:{gid}"]


# --------------------------------------------------------------------------- #
# not measured: never a number
# --------------------------------------------------------------------------- #
def test_a_memory_tidy_up_and_a_fix_are_not_measured_and_show_no_number(engine):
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
    assert f["words"] == M.NOT_MEASURED_WHY[M.KIND_SELF_FIX]
    for v in (t, f):
        assert v["state"] == M.NOT_MEASURED and v["before"] is None and v["after"] is None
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
                  "did the extension help"):
        assert IT.RESULTS in record_tools_for(words), words
    tool = desk.platform.registry.get(IT.RESULTS)
    out = asyncio.run(tool.execute({}, SimpleNamespace()))
    assert out.ok, out.error
    assert ("Preference: Answer without bullet points.: You corrected this 6 times in the two weeks before. "
            "Since: 0.") in out.output
    assert "Memory tidy-up: Merge the two notes: Not measured: a tidy-up changes notes, not how work goes." in out.output
    tidy_row = next(r for r in out.data["results"] if r["id"] == f"tidy_up:{tidy.id}")
    assert tidy_row["before"] is None and tidy_row["after"] is None and tidy_row["state"] == M.NOT_MEASURED
