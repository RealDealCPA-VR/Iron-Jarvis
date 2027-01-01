"""18-b (build-out plan R3.24, idea 18 "Proof that a change helped"): WORSE
SAYS SO, AND OFFERS TO UNDO.

A result of a change the owner accepted whose verdict is worse reads "This
change may be making things worse: 4 of 10 without help since, 7 of 10
before." with **Undo this change** and **Keep it**. Undo puts back what was
there and says exactly what it did; nothing undoes itself. Through the real
app factory, the real stores, the real agents registry, skill approval and
undo journal; time is passed in, never a sleep.

What is pinned, each with the way it would fail:

* the plan's own sentence and the two answers on ``GET /improvements``; a
  result that is not worse has neither;
* each kind's undo puts the earlier text back EXACTLY and is in the undo
  journal where one exists: an agent's instructions (through the registry,
  recorded as an agent change Activity can undo again), an improved skill
  (its own change record, through THE one Undo); a new skill is MOVED into
  the archive (Restore brings it back); a working habit is removed as its own
  screen does, and asks twice;
* an undo after the target changed since is refused, changes nothing and can
  be pressed again later; a second undo is refused;
* a kind with no way back says "This one can't be undone here" and links its
  own page, and its route refuses;
* Keep hides the warning and the counting goes on;
* the night review's notice and the phone (only once turned on) carry "1
  change you accepted may be making things worse", once; a night with only
  that rings with it as its title;
* chat answers through the result's own route, on a card;
* NO CODE PATH CALLS AN UNDO WITHOUT THE ROUTE (a source scan; a mutation
  that calls it from the night review's pass turns it red);
* the review: a way back not read yet (a row 18-a made before 18-b) is read
  on the spot and never "can't be undone"; one that could not be read offers
  Keep it only; an unexpected failure is said in plain words; an undo whose
  outcome was never written never reads "Undone"; the route undoes only a
  result that warns.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.coach.models import PENDING, CoachProposalRecord
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from iron_jarvis.daemon.app import create_app
from iron_jarvis.improve import metrics as M
from iron_jarvis.improve import morning_line as ML
from iron_jarvis.improve import night_review as NR
from iron_jarvis.improve import results as R
from iron_jarvis.improve import undo_change as UC
from iron_jarvis.improve.models import ChangeResultRecord, NightReviewRecord
from iron_jarvis.skills.learning_models import SkillProposalRecord
from iron_jarvis.tools.base import ToolContext
from tests.test_next_leaps_17b_morning_line import MORNING, _bell_rows, _scene
from tests.test_next_leaps_17a_night_review import IN_WINDOW, NIGHT
from tests.test_next_leaps_18a_results import (
    ACCEPTED_AT,
    LATER,
    ROSTER,
    _approve_skill,
    _result,
    _run,
    _ten,
    _use,
)

AGENT = "Research"
BEFORE_TEXT = "Sort the reports by client.\nAsk before deleting anything."
AFTER_TEXT = "Sort the reports by client and by month.\nAsk before deleting anything."
WARNING = "This change may be making things worse: 4 of 10 without help since, 7 of 10 before."
SRC = Path(UC.__file__).resolve().parents[1]


# --------------------------------------------------------------------------- #
# the scenes
# --------------------------------------------------------------------------- #
@pytest.fixture
def desk(tmp_path):
    """The real app factory on its own home (18-a's scene)."""
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    yield SimpleNamespace(app=app, d=app.state.d, platform=p, engine=p.engine, client=TestClient(app))


def _accept_through_the_coach(desk, *, before: str = BEFORE_TEXT, after: str = AFTER_TEXT) -> str:
    """An agent of the owner's own whose instructions the coach changed, by
    the REAL accept (the registry writes the row, AGENTS.md and a revision),
    then dated 12 March."""
    reg = desk.platform.agents_registry
    reg.register(AGENT, before, ["read_file", "write_file"], description="sorts reports")
    with session_scope(desk.engine) as db:
        row = CoachProposalRecord(agent=ROSTER, target=AGENT, kind="instructions", before=before, after=after,
                                  status=PENDING)
        db.add(row)
        db.commit()
        pid = row.id
    r = desk.client.post(f"/coach/proposals/{pid}/accept")
    assert r.status_code == 200, r.text
    assert reg.get(AGENT).system_prompt == after
    with session_scope(desk.engine) as db:
        row = db.get(CoachProposalRecord, pid)
        row.decided_at = ACCEPTED_AT
        db.add(row)
        db.commit()
    return pid


def _worse_coach(desk) -> str:
    """7 of 10 without help before the accept, 4 of 10 since: worse."""
    pid = _accept_through_the_coach(desk)
    _ten(desk, ACCEPTED_AT - timedelta(days=6), good=7)
    _ten(desk, ACCEPTED_AT + timedelta(hours=1), good=4)
    R.refresh(desk.engine, now=LATER)
    return f"coach:{pid}"


def _instructions(desk) -> str:
    return desk.platform.agents_registry.get(AGENT).system_prompt


def _row_of(desk, rid: str) -> ChangeResultRecord:
    with session_scope(desk.engine) as db:
        row = db.get(ChangeResultRecord, rid)
        db.expunge(row)
        return row


def _skill_file(desk, name: str) -> Path:
    from iron_jarvis.skills.loader import SKILL_FILE, slugify

    return Path(desk.platform.config.home) / "skills" / slugify(name) / SKILL_FILE


def _own_skill(desk, name: str, body: str) -> None:
    from iron_jarvis.skills.loader import save_skill

    save_skill(Path(desk.platform.config.home) / "skills", name, "Sort the reports", body)
    desk.platform.skills.repopulate(desk.platform.config.home, None)


def _proposal(desk, *, kind: str, name: str, body: str) -> str:
    with session_scope(desk.engine) as db:
        row = SkillProposalRecord(kind=kind, skill_name=name, description="Sort the reports",
                                  body_md=f"---\nname: {name}\ndescription: Sort the reports\n---\n\n{body}\n",
                                  status="pending")
        db.add(row)
        db.commit()
        return row.id


def _approve(desk, pid: str, at: datetime = ACCEPTED_AT) -> None:
    r = desk.client.post(f"/skills/proposals/{pid}/approve", json={})
    assert r.status_code == 200, r.text
    with session_scope(desk.engine) as db:
        row = db.get(SkillProposalRecord, pid)
        row.decided_at = at
        db.add(row)
        db.commit()


def _worse_refine(desk, name: str = "sort-reports") -> tuple[str, bytes]:
    """An improved skill approved through the REAL approval (which keeps the
    version before in its own change record), worse since: 7 of 10 tasks
    ended well before, 4 of 10 after."""
    _own_skill(desk, name, "Old steps: one by one.")
    original = _skill_file(desk, name).read_bytes()
    pid = _proposal(desk, kind="refine", name=name, body="New steps: all at once.")
    _approve(desk, pid)
    assert b"all at once" in _skill_file(desk, name).read_bytes()
    for i in range(10):
        _use(desk, name, ACCEPTED_AT - timedelta(days=5) + timedelta(hours=5 * i), ok=i < 7)
    for i in range(10):
        _use(desk, name, ACCEPTED_AT + timedelta(hours=4 * (i + 1)), ok=i < 4)
    R.refresh(desk.engine, now=LATER)
    return f"skill_refine:{pid}", original


def _undo(desk, rid: str):
    return desk.client.post(f"/changes/results/{rid}/undo")


def _keep(desk, rid: str):
    return desk.client.post(f"/changes/results/{rid}/keep")


def _on_the_page(desk, rid: str, monkeypatch) -> dict:
    """The result as ``GET /improvements`` carries it, read on the day the
    seeded changes are counted (the page shows the last 60 days)."""
    monkeypatch.setattr(R, "utcnow", lambda: LATER)
    body = desk.client.get("/improvements").json()
    return next(r for r in body["results"] if r["id"] == rid)


# --------------------------------------------------------------------------- #
# 1. worse says so, with its two answers
# --------------------------------------------------------------------------- #
def test_a_worse_change_reads_the_plans_sentence_with_undo_and_keep(desk, monkeypatch):
    rid = _worse_coach(desk)
    got = _result(desk, rid)
    assert got["verdict"] == M.WORSE and got["warning"] is True
    assert got["words"] == WARNING
    assert got["undo"] == {"label": "Undo this change", "method": "POST", "path": f"/changes/results/{rid}/undo",
                           "body": {}, "note": UC.UNDO_NOTES[UC.WAY_COACH], "confirm": False, "blocked": ""}
    assert got["keep"]["label"] == "Keep it" and got["keep"]["path"] == f"/changes/results/{rid}/keep"
    assert got["cannot"] is None
    # The page carries the same (one read for the Improvements page).
    assert _on_the_page(desk, rid, monkeypatch)["words"] == WARNING
    # The way back was read from the record when the row was made.
    assert UC.loads(_row_of(desk, rid).undo_json) == {"way": UC.WAY_COACH}


def test_a_result_that_is_not_worse_offers_nothing(desk):
    pid = _accept_through_the_coach(desk)
    _ten(desk, ACCEPTED_AT - timedelta(days=6), good=6)
    _ten(desk, ACCEPTED_AT + timedelta(hours=1), good=9)
    R.refresh(desk.engine, now=LATER)
    got = _result(desk, f"coach:{pid}")
    assert got["verdict"] == M.BETTER and got["warning"] is False
    assert got["undo"] is None and got["keep"] is None and got["cannot"] is None
    assert not got["words"].startswith(M.WORSE_HEAD)


def test_the_warning_words_are_built_from_the_numbers():
    b, a = M.Side(n=10, good=7), M.Side(n=10, good=4)
    assert M.warning_words(M.KIND_COACH, b, a) == WARNING
    assert M.warning_words(M.KIND_REFINE, b, a) == (
        "This change may be making things worse: 4 of 10 tasks ended well since, 7 of 10 before.")
    hb = M.Side(n=6, good=None, detail={"first_pass": {"approved": 5, "of": 6}})
    ha = M.Side(n=7, good=None, detail={"first_pass": {"approved": 2, "of": 7}})
    assert M.warning_words(M.KIND_HABIT, hb, ha) == (
        "This change may be making things worse. Before and since: first-pass approval 5 of 6 → 2 of 7.")
    assert "because" not in M.warning_words(M.KIND_COACH, b, a)


# --------------------------------------------------------------------------- #
# 2. each kind's undo puts back what was there, and is journalled
# --------------------------------------------------------------------------- #
def test_undo_puts_the_agents_instructions_back_exactly_and_records_it(desk, monkeypatch):
    rid = _worse_coach(desk)
    r = _undo(desk, rid)
    assert r.status_code == 200, r.text
    out = r.json()
    assert _instructions(desk) == BEFORE_TEXT
    files = desk.platform.agents_registry.files
    assert files.read_instructions(AGENT) == BEFORE_TEXT  # AGENTS.md agrees with the row
    # The text it replaced is kept as a revision on the agent's page.
    revs = files.list_revisions(AGENT)
    assert any(files.read_revision(AGENT, v["id"])["text"] == AFTER_TEXT for v in revs)
    # Says exactly what it did.
    assert out["words"].startswith(f"Put back the instructions {AGENT} had before you accepted this on 12 March.")
    # In the undo journal: one agent change, "In Improvements", with its Undo.
    with session_scope(desk.engine) as db:
        inv = db.get(ToolInvocation, out["journal"])
        journal = db.get(UndoJournal, out["journal"])
    assert inv is not None and inv.session_id == "improvements" and inv.tool == "agent_update"
    assert journal is not None and journal.kind == "record_restore" and journal.reversible
    # The result says it was undone, and offers nothing more.
    got = _on_the_page(desk, rid, monkeypatch)
    assert got["undone"] is True and got["warning"] is False and got["undo"] is None and got["keep"] is None
    assert got["words"].startswith("Undone on ") and "Put back the instructions" in got["words"]
    # Undo the undo from Activity: the accepted text is back.
    again = desk.client.post(f"/undo/{out['journal']}")
    assert again.status_code == 200, again.text
    assert _instructions(desk) == AFTER_TEXT


def test_an_undo_after_the_instructions_were_edited_by_hand_is_refused(desk):
    rid = _worse_coach(desk)
    edited = "My own words now."
    r = desk.client.put(f"/agents/{AGENT}/files/instructions", json={"text": edited})
    assert r.status_code == 200, r.text
    got = _undo(desk, rid)
    assert got.status_code == 409, got.text
    assert "were changed after you accepted this" in got.json()["detail"]
    assert _instructions(desk) == edited
    # Nothing was claimed: the result still warns and can be pressed later.
    row = _row_of(desk, rid)
    assert row.undone_at is None and UC.warns(row)
    with session_scope(desk.engine) as db:
        assert not list(db.exec(select(ToolInvocation).where(ToolInvocation.session_id == "improvements")))


def test_a_second_undo_is_refused(desk):
    rid = _worse_coach(desk)
    assert _undo(desk, rid).status_code == 200
    again = _undo(desk, rid)
    assert again.status_code == 409 and again.json()["detail"] == "This change was already undone."
    assert _instructions(desk) == BEFORE_TEXT


def test_two_presses_at_once_undo_once(desk, monkeypatch):
    """The undo is CLAIMED first: a press that read the row before the other
    press finished (a second window, chat and the page) is refused, and the
    instructions are put back once."""
    rid = _worse_coach(desk)
    stale = _row_of(desk, rid)  # read before the first press lands
    assert _undo(desk, rid).status_code == 200
    monkeypatch.setattr(UC, "_get", lambda engine, result_id: stale)
    # …and read the instructions before the first press put them back (the
    # live "already put back" read sees them as the accept left them).
    monkeypatch.setattr(UC, "taken_back", lambda db, row, way=None: "")
    again = _undo(desk, rid)
    assert again.status_code == 409 and again.json()["detail"] == "This change was already undone.", again.text
    assert _instructions(desk) == BEFORE_TEXT
    with session_scope(desk.engine) as db:
        rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.session_id == "improvements")))
    assert len(rows) == 1


def test_an_undone_change_is_not_counted_again(desk):
    pid = _accept_through_the_coach(desk)
    _ten(desk, ACCEPTED_AT - timedelta(days=6), good=7)
    for i in range(6):
        _run(desk, ACCEPTED_AT + timedelta(hours=2 * (i + 1)), ok=i < 1)
    soon = ACCEPTED_AT + timedelta(days=3)
    R.refresh(desk.engine, now=soon)
    rid = f"coach:{pid}"
    assert _undo(desk, rid).status_code == 200
    checked = _row_of(desk, rid).checked_at
    for i in range(4):  # work after the undo ran under the old instructions
        _run(desk, ACCEPTED_AT + timedelta(days=4, hours=i), ok=True)
    R.refresh(desk.engine, now=ACCEPTED_AT + timedelta(days=5))
    row = _row_of(desk, rid)
    assert row.checked_at == checked and json.loads(row.after_json)["n"] == 6


def test_undo_puts_an_improved_skills_version_before_back_through_its_own_change_record(desk):
    rid, original = _worse_refine(desk)
    assert _result(desk, rid)["words"] == (
        "This change may be making things worse: 4 of 10 tasks ended well since, 7 of 10 before.")
    way = UC.loads(_row_of(desk, rid).undo_json)
    assert way["way"] == UC.WAY_JOURNAL and way["action_id"]
    r = _undo(desk, rid)
    assert r.status_code == 200, r.text
    assert _skill_file(desk, "sort-reports").read_bytes() == original
    assert r.json()["journal"] == way["action_id"]
    assert r.json()["words"].startswith("Put back the earlier version of the skill sort-reports.")
    with session_scope(desk.engine) as db:
        assert db.get(ToolInvocation, way["action_id"]).undone_at is not None  # the journal's own row
        assert db.get(UndoJournal, way["action_id"]).applied_at is not None
        undo_row = db.exec(select(ToolInvocation).where(ToolInvocation.undo_of == way["action_id"])).first()
        assert undo_row is not None  # the undo is in the ledger
        assert db.get(SkillProposalRecord, rid.split(":", 1)[1]).status == "undone"


def test_an_improved_skill_changed_again_since_is_refused(desk):
    rid, _original = _worse_refine(desk)
    path = _skill_file(desk, "sort-reports")
    path.write_text(path.read_text(encoding="utf-8") + "\nMy own extra step.\n", encoding="utf-8")
    edited = path.read_bytes()
    r = _undo(desk, rid)
    assert r.status_code == 409 and "changed again since" in r.json()["detail"], r.text
    assert path.read_bytes() == edited
    assert _row_of(desk, rid).undone_at is None


def test_a_new_skill_is_moved_into_the_archive_not_deleted(desk):
    pid = _proposal(desk, kind="create", name="weekly-report", body="Write the weekly report.")
    _approve(desk, pid)
    path = _skill_file(desk, "weekly-report")
    os.utime(path, (path.stat().st_atime, (ACCEPTED_AT - timedelta(minutes=1)).replace(
        tzinfo=timezone.utc).timestamp()))
    R.refresh(desk.engine, now=LATER)
    rid = f"skill:{pid}"
    assert UC.loads(_row_of(desk, rid).undo_json) == {"way": UC.WAY_ARCHIVE}
    r = _undo(desk, rid)
    assert r.status_code == 200, r.text
    assert not path.exists()
    archived = desk.client.get("/skills/curator").json()["archived"]
    assert [a["name"] for a in archived] == ["weekly-report"]
    assert "Restore it on the Skills page" in r.json()["words"] and r.json()["journal"] == ""
    # Restore brings it back (the archive is its way back).
    back = desk.client.post("/skills/curator/weekly-report/restore")
    assert back.status_code == 200, back.text
    assert path.exists()


def test_a_new_skill_edited_after_the_accept_is_not_moved(desk):
    pid = _proposal(desk, kind="create", name="weekly-plan", body="Plan the week.")
    _approve(desk, pid)
    path = _skill_file(desk, "weekly-plan")
    os.utime(path, (path.stat().st_atime, (ACCEPTED_AT + timedelta(hours=1)).replace(
        tzinfo=timezone.utc).timestamp()))
    R.refresh(desk.engine, now=LATER)
    r = _undo(desk, f"skill:{pid}")
    assert r.status_code == 409 and "was changed after you accepted it" in r.json()["detail"], r.text
    assert path.exists()


def _habit(desk, *, worse: bool = True) -> str:
    from iron_jarvis.agents.team_notes import TeamNote

    accepted = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=10)
    with session_scope(desk.engine) as db:
        note = TeamNote(member="builder-one", text="Run the tests before saying a piece is done",
                        proposal_id="coach_habit9", accepted_at=accepted)
        db.add(note)
        db.commit()
        note_id = note.id
    R.refresh(desk.engine)
    rid = "habit:coach_habit9"
    assert UC.loads(_row_of(desk, rid).undo_json) == {"way": UC.WAY_HABIT, "note": note_id}
    if worse:
        # The Model team's own record said worse (team_measure's flag).
        side = {"n": 6, "good": None, "words": "6 pieces of work", "detail": {"pieces": 6}}
        with session_scope(desk.engine) as db:
            row = db.get(ChangeResultRecord, rid)
            row.state, row.verdict = M.READY, M.WORSE
            row.before_json, row.after_json = json.dumps(side), json.dumps({**side, "final": False})
            db.add(row)
            db.commit()
    return rid


def test_a_working_habit_asks_twice_and_is_removed_as_its_own_screen_does(desk):
    from iron_jarvis.agents.team_notes import TeamNote

    rid = _habit(desk)
    got = _result(desk, rid, datetime.now(timezone.utc).replace(tzinfo=None))
    assert got["warning"] is True and got["undo"]["confirm"] is True  # two presses
    assert got["keep"]["confirm"] is False
    r = _undo(desk, rid)
    assert r.status_code == 200, r.text
    assert r.json()["words"].startswith("Removed the working habit: it is no longer given to builder-one.")
    with session_scope(desk.engine) as db:
        note = db.exec(select(TeamNote).where(TeamNote.proposal_id == "coach_habit9")).first()
        assert note.removed_at is not None


def test_a_habit_removed_since_is_refused(desk):
    rid = _habit(desk)
    way = UC.loads(_row_of(desk, rid).undo_json)
    assert desk.client.post(f"/team/notes/{way['note']}/remove").status_code == 200
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == "This working habit was already removed."
    assert _row_of(desk, rid).undone_at is None


# --------------------------------------------------------------------------- #
# 3. no safe way back: said, with its own page
# --------------------------------------------------------------------------- #
def test_a_kind_with_no_way_back_says_so_and_links_its_own_page(desk):
    # An improvement approved before its version before was kept: no record
    # (its file is in the skills folder, as every approval writes one).
    _own_skill(desk, "old-tidy", "Tidy the folder.")
    pid = _approve_skill(desk, "old-tidy", kind="refine")
    for i in range(10):
        _use(desk, "old-tidy", ACCEPTED_AT - timedelta(days=5) + timedelta(hours=5 * i), ok=i < 8)
    for i in range(10):
        _use(desk, "old-tidy", ACCEPTED_AT + timedelta(hours=4 * (i + 1)), ok=i < 3)
    R.refresh(desk.engine, now=LATER)
    rid = f"skill_refine:{pid}"
    assert UC.loads(_row_of(desk, rid).undo_json) == {"way": UC.WAY_NONE, "why": UC.NO_COPY_KEPT}
    got = _result(desk, rid)
    assert got["warning"] is True and got["undo"] is None
    assert got["cannot"] == {"words": "This one can't be undone here.", "home": got["home"]}
    assert got["home"]["href"] == "/skills"
    assert got["keep"] is not None  # the warning can still be kept
    r = _undo(desk, rid)
    assert r.status_code == 422 and r.json()["detail"] == "This one can't be undone here."
    assert _row_of(desk, rid).undone_at is None


# --------------------------------------------------------------------------- #
# 4. Keep it
# --------------------------------------------------------------------------- #
def test_keep_hides_the_warning_and_the_counting_goes_on(desk):
    pid = _accept_through_the_coach(desk)
    _ten(desk, ACCEPTED_AT - timedelta(days=6), good=7)
    # Six tasks after the accept, one of them without help: worse already
    # (the six just before: 3 of 6).
    for i in range(6):
        _run(desk, ACCEPTED_AT + timedelta(hours=2 * (i + 1)), ok=i < 1)
    soon = ACCEPTED_AT + timedelta(days=3)
    R.refresh(desk.engine, now=soon)
    rid = f"coach:{pid}"
    assert _result(desk, rid, soon)["warning"] is True
    r = _keep(desk, rid)
    assert r.status_code == 200 and r.json()["words"] == UC.KEPT_WORDS, r.text
    got = _result(desk, rid, soon)
    assert got["warning"] is False and got["kept"] is True and got["undo"] is None and got["keep"] is None
    assert got["words"] == ("Since you accepted this on 12 March, Research finished 1 of 6 tasks without help. "
                            "Before, it was 3 of 6.")
    assert _instructions(desk) == AFTER_TEXT  # Keep changes nothing
    # It keeps measuring: four more tasks are counted at the next count.
    for i in range(4):
        _run(desk, ACCEPTED_AT + timedelta(days=2, hours=i), ok=True)
    R.refresh(desk.engine, now=LATER)
    got = _result(desk, rid)
    assert got["after"]["n"] == 10 and got["after"]["good"] == 5
    assert got["verdict"] == M.WORSE and got["warning"] is False  # kept: no warning again
    # A result with no warning has nothing to keep.
    other = _accept_through_the_coach_other(desk)
    assert _keep(desk, other).status_code == 409


def _accept_through_the_coach_other(desk) -> str:
    with session_scope(desk.engine) as db:
        row = CoachProposalRecord(agent="custom:Other", target="Other", kind="instructions", before="a", after="b",
                                  status="accepted", decided_at=LATER - timedelta(days=1))
        db.add(row)
        db.commit()
        pid = row.id
    R.refresh(desk.engine, now=LATER)
    return f"coach:{pid}"


# --------------------------------------------------------------------------- #
# 5. nothing undoes itself
# --------------------------------------------------------------------------- #
#: The undo's entry and each kind's own undoer.
_ENTRY = "undo_accepted_change"
_KINDS = ("_undo_coach", "_undo_new_skill", "_undo_refine", "_undo_habit")


def _mentions(name: str) -> set[str]:
    out = set()
    for p in SRC.rglob("*.py"):
        if name in p.read_text(encoding="utf-8", errors="replace"):
            out.add(p.relative_to(SRC).as_posix())
    return out


def _callers_in(path: Path, names: tuple[str, ...]) -> dict[str, set[str]]:
    """``{name: {the function each use sits in}}`` in one file: every use of
    the name (a call, or handed to ``asyncio.to_thread``, a dict or a
    variable), never its own definition."""
    tree = ast.parse(path.read_text(encoding="utf-8").replace("\r\n", "\n"))
    out: dict[str, set[str]] = {}

    def walk(node: ast.AST, fn: str) -> None:
        for child in ast.iter_child_nodes(node):
            here = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else fn
            used = ""
            if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Load):
                used = child.id
            elif isinstance(child, ast.Attribute) and isinstance(child.ctx, ast.Load):
                used = child.attr
            if used in names:
                out.setdefault(used, set()).add(fn)
            walk(child, here)

    walk(tree, "<module>")
    return out


def test_no_code_path_calls_an_undo_without_the_route():
    """The ONE caller of the undo is the route; each kind's undoer is called
    only by the undo's own entry. A mutation that calls the undo from the
    night review's pass (or the results' count) turns this red."""
    assert _mentions(_ENTRY) == {"improve/undo_change.py", "daemon/routes/change_results.py"}, _mentions(_ENTRY)
    for name in _KINDS:
        assert _mentions(name) == {"improve/undo_change.py"}, (name, _mentions(name))
    calls = _callers_in(SRC / "improve" / "undo_change.py", _KINDS + (_ENTRY,))
    assert set(calls) == set(_KINDS), calls
    for name in _KINDS:
        assert calls[name] == {_ENTRY}, (name, calls[name])
    route = _callers_in(SRC / "daemon" / "routes" / "change_results.py", (_ENTRY,))
    assert route == {_ENTRY: {"undo_change_result"}}, route
    # The handler is the route's own (POST .../undo).
    text = (SRC / "daemon" / "routes" / "change_results.py").read_text(encoding="utf-8").replace("\r\n", "\n")
    assert '@app.post("/changes/results/{result_id}/undo")\n    async def undo_change_result' in text
    # The pass, the count and the notice never even import the undo.
    for name in ("improve/night_review.py", "improve/results.py", "improve/metrics.py", "inbox/collect.py"):
        src = (SRC / name).read_text(encoding="utf-8")
        assert "undo_accepted_change" not in src and "keep_accepted_change" not in src, name


def test_a_worse_result_through_the_night_and_the_daily_count_changes_nothing(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    _seed_worse(s)
    asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    R.refresh(s.engine)
    row = _row_of(s, "coach:coach_worse1")
    assert row.undone_at is None and row.kept_at is None and UC.warns(row)
    NR.reset()


# --------------------------------------------------------------------------- #
# 6. the night review's notice and the phone (D-18.2)
# --------------------------------------------------------------------------- #
def _seed_worse(s, rid: str = "coach:coach_worse1", *, days: float = 10) -> None:
    accepted = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)
    with session_scope(s.engine) as db:
        db.add(ChangeResultRecord(
            id=rid, kind=M.KIND_COACH, ref=rid.split(":", 1)[1], target="custom:sorter", accepted_at=accepted,
            metric=M.HANDS_OFF, state=M.READY, verdict=M.WORSE,
            before_json=json.dumps({"n": 10, "good": 7, "words": ""}),
            after_json=json.dumps({"n": 10, "good": 4, "words": "", "final": True}),
            undo_json=json.dumps({"way": UC.WAY_COACH}),
        ))
        db.commit()


def test_the_night_reviews_notice_adds_the_worse_line_once(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    _seed_worse(s)
    out = asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
    assert out["made"] == 3, out
    rows = _bell_rows(s)
    assert len(rows) == 1
    assert rows[0]["worse"] == 1 and rows[0]["made"] == 3
    assert rows[0]["title"] == "3 suggestions from yesterday's review"
    assert rows[0]["body"] == ("1 change you accepted may be making things worse. "
                               "Accept or decline each one on Improvements.")
    # Never which change: no agent's name in the notice.
    assert "sorter" not in json.dumps(rows[0])
    row = _row_of(s, "coach:coach_worse1")
    assert row.told_night == NIGHT and row.seen_at is not None
    NR.reset()


def test_a_night_with_only_a_worse_result_rings_with_that_line(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False, phone=True)
    _seed_worse(s)
    with session_scope(s.engine) as db:
        db.add(NightReviewRecord(night=NIGHT, state=NR.DONE, made_json="[]"))
        db.commit()
    assert R.assign_worse(s.engine, NIGHT) == 1
    assert R.assign_worse(s.engine, NIGHT) == 0  # one night tells it
    assert asyncio.run(NR.announce_once(s.platform, NIGHT)) is True
    rows = _bell_rows(s)
    assert len(rows) == 1 and rows[0]["made"] == 0 and rows[0]["worse"] == 1
    assert rows[0]["title"] == "1 change you accepted may be making things worse"
    assert rows[0]["body"] == "Undo it or keep it on Improvements."
    # The phone, the morning after, says the same line alone.
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert s.phone.sent == ["Iron Jarvis: 1 change you accepted may be making things worse."], s.phone.sent
    assert s.pc.sent == []
    # A night with nothing to tell rings nothing.
    with session_scope(s.engine) as db:
        db.add(NightReviewRecord(night="2001-01-01", state=NR.DONE, made_json="[]"))
        db.commit()
    assert asyncio.run(NR.announce_once(s.platform, "2001-01-01")) is False
    NR.reset()


def test_the_phone_gets_the_worse_line_only_once_it_is_turned_on(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False, phone=False)
    _seed_worse(s)
    asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert s.phone.sent == [] and s.pc.sent == []
    NR.reset()

    s2 = _scene(tmp_path / "on", monkeypatch, run_pass=False, phone=True)
    _seed_worse(s2)
    asyncio.run(NR.review_pass(s2.d, now=IN_WINDOW))
    assert s2.phone.sent == []  # never during the night
    asyncio.run(NR.review_pass(s2.d, now=MORNING))
    assert s2.phone.sent == [
        "Iron Jarvis has 3 suggestions from last night. 1 change you accepted may be making things worse."
    ], s2.phone.sent
    asyncio.run(NR.review_pass(s2.d, now=MORNING + timedelta(minutes=5)))
    assert len(s2.phone.sent) == 1  # once
    NR.reset()


def test_a_worse_result_kept_before_the_morning_is_not_on_the_phone(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False, phone=True)
    _seed_worse(s)
    asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
    assert _keep(s, "coach:coach_worse1").status_code == 200
    asyncio.run(NR.review_pass(s.d, now=MORNING))
    assert s.phone.sent == ["Iron Jarvis has 3 suggestions from last night."], s.phone.sent
    NR.reset()


def test_the_next_night_does_not_tell_it_again(tmp_path, monkeypatch):
    s = _scene(tmp_path, monkeypatch, run_pass=False)
    _seed_worse(s)
    asyncio.run(NR.review_pass(s.d, now=IN_WINDOW))
    assert _row_of(s, "coach:coach_worse1").told_night == NIGHT
    assert R.assign_worse(s.engine, "2099-01-01") == 0
    assert R.worse_of_night(s.engine, "2099-01-01") == 0
    NR.reset()


def test_the_bell_rule_and_the_phone_line_read_the_worse_count():
    from iron_jarvis.comm.notifier import bell_pings, night_review_line

    ev = {"type": EventType.IMPROVEMENT_NIGHT_REVIEW, "session_id": None,
          "payload": {"night": NIGHT, "made": 0, "worse": 1}}
    assert bell_pings(ev) is True
    assert bell_pings({**ev, "payload": {"night": NIGHT, "made": 0, "worse": 0}}) is False
    assert night_review_line({"made": 2, "worse": 3}) == (
        "Iron Jarvis has 2 suggestions from last night. 3 changes you accepted may be making things worse.")
    assert ML.phone_words(3) == "Iron Jarvis has 3 suggestions from last night."


# --------------------------------------------------------------------------- #
# 7. chat answers through the result's own route, on a card
# --------------------------------------------------------------------------- #
def _ctx(desk) -> ToolContext:
    return ToolContext(workspace=Path(desk.platform.config.home), session_id="chat", agent_run_id="",
                       config=desk.platform.config, event_bus=desk.platform.event_bus, engine=desk.engine)


def test_chat_undoes_through_the_results_own_route(desk, monkeypatch):
    rid = _worse_coach(desk)
    monkeypatch.setattr(R, "utcnow", lambda: LATER)
    tool = desk.platform.registry.get("suggestion_answer")
    assert desk.platform.permissions.mode_for("suggestion_answer").value == "ask"  # a card every time
    seen: list[str] = []
    from iron_jarvis.daemon.routes import improvements as IR

    real = IR.answer_through_route

    async def spy(d, method, path, body):
        seen.append(f"{method} {path}")
        return await real(d, method, path, body)

    monkeypatch.setattr(IR, "answer_through_route", spy)
    listed = asyncio.run(desk.platform.registry.get("change_results").execute({}, _ctx(desk)))
    assert WARNING in listed.output and f"[{rid}]" in listed.output and "undo = Undo this change" in listed.output
    out = asyncio.run(tool.execute({"id": rid, "answer": "undo"}, _ctx(desk)))
    assert out.ok, out.error
    assert seen == [f"POST /changes/results/{rid}/undo"]
    assert _instructions(desk) == BEFORE_TEXT
    assert "Put back the instructions Research had" in out.output
    # A result with no warning cannot be answered from chat.
    again = asyncio.run(tool.execute({"id": rid, "answer": "keep"}, _ctx(desk)))
    assert not again.ok and "Call change_results" in again.error


# --------------------------------------------------------------------------- #
# 8. the review: a way back not read yet, plain words, an unconfirmed undo,
#    and the route undoes only what the page offers
# --------------------------------------------------------------------------- #
def _forget_the_way(desk, rid: str) -> None:
    """As every row 18-a made before 18-b: no way back yet (``{}``)."""
    with session_scope(desk.engine) as db:
        row = db.get(ChangeResultRecord, rid)
        row.undo_json = "{}"
        db.add(row)
        db.commit()


def test_a_way_back_not_read_yet_is_read_on_the_spot_never_cant_be_undone(desk, monkeypatch):
    """A worse result whose row has no way back yet (made by 18-a before this
    release; filled only at the next count) offers its Undo, never "This one
    can't be undone here."; the page writes nothing; the undo works."""
    rid = _worse_coach(desk)
    _forget_the_way(desk, rid)
    got = _result(desk, rid)
    assert got["warning"] is True and got["cannot"] is None, got
    assert got["undo"] is not None and got["undo"]["note"] == UC.UNDO_NOTES[UC.WAY_COACH]
    assert _on_the_page(desk, rid, monkeypatch)["cannot"] is None
    assert UC.loads(_row_of(desk, rid).undo_json) == {}  # a read writes nothing
    r = _undo(desk, rid)
    assert r.status_code == 200, r.text
    assert _instructions(desk) == BEFORE_TEXT


def test_an_improved_skill_whose_way_back_is_not_read_yet_is_offered_its_undo(desk):
    rid, original = _worse_refine(desk)
    action = UC.loads(_row_of(desk, rid).undo_json)["action_id"]
    _forget_the_way(desk, rid)
    got = _result(desk, rid)
    assert got["cannot"] is None and got["undo"]["note"] == UC.UNDO_NOTES[UC.WAY_JOURNAL], got
    r = _undo(desk, rid)
    assert r.status_code == 200, r.text
    assert r.json()["journal"] == action
    assert _skill_file(desk, "sort-reports").read_bytes() == original


def test_a_habit_whose_way_back_is_not_read_yet_is_offered_and_removed(desk):
    """A habit's note is found by its result's own ref (the coach proposal),
    on the page and by the undo itself."""
    from iron_jarvis.agents.team_notes import TeamNote

    rid = _habit(desk)
    _forget_the_way(desk, rid)
    got = _result(desk, rid, datetime.now(timezone.utc).replace(tzinfo=None))
    assert got["cannot"] is None and got["undo"] is not None and got["undo"]["confirm"] is True, got
    r = _undo(desk, rid)
    assert r.status_code == 200, r.text
    with session_scope(desk.engine) as db:
        note = db.exec(select(TeamNote).where(TeamNote.proposal_id == "coach_habit9")).first()
        assert note.removed_at is not None


def test_a_way_back_that_could_not_be_read_offers_keep_only_and_says_why(desk, monkeypatch):
    """The read itself fails: Keep it only on the page (never "can't be
    undone"), chat says it could not be read, the route refuses with the
    same words, and nothing changed."""
    rid = _worse_coach(desk)
    _forget_the_way(desk, rid)

    def unreadable(*_a, **_k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(UC, "way_of", unreadable)
    got = _result(desk, rid)
    assert got["warning"] is True and got["undo"] is None and got["cannot"] is None, got
    assert got["keep"] is not None
    assert UC.answers(rid, {}, True, got["home"]) == {"undo": None, "keep": got["keep"], "cannot": None}
    r = _undo(desk, rid)
    assert r.status_code == 503 and r.json()["detail"] == UC.WAY_NOT_READ, r.text
    monkeypatch.setattr(R, "utcnow", lambda: LATER)
    out = asyncio.run(desk.platform.registry.get("suggestion_answer").execute({"id": rid, "answer": "undo"},
                                                                               _ctx(desk)))
    assert not out.ok and out.error == UC.WAY_NOT_READ, out.error
    assert _instructions(desk) == AFTER_TEXT
    assert _row_of(desk, rid).undone_at is None


def test_an_unexpected_failure_is_said_in_plain_words(desk, monkeypatch):
    """Never an exception's name on screen ("…(OperationalError)")."""
    from sqlalchemy.exc import OperationalError

    rid = _worse_coach(desk)

    def boom(platform, row):
        raise OperationalError("UPDATE agent", {}, Exception("database is locked"))

    monkeypatch.setattr(UC, "_undo_coach", boom)
    r = _undo(desk, rid)
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "That change could not be undone."
    assert "Error" not in r.text and "database" not in r.text
    row = _row_of(desk, rid)
    assert row.undone_at is None and UC.warns(row)  # the claim was given back
    assert _instructions(desk) == AFTER_TEXT


def test_an_undo_whose_outcome_was_never_written_never_reads_undone(desk):
    """Claimed, but the app stopped before the kind finished (or its words
    could not be kept): it says so, never "Undone on …"."""
    rid = _worse_coach(desk)
    with session_scope(desk.engine) as db:
        row = db.get(ChangeResultRecord, rid)
        row.undone_at, row.undone_words = LATER - timedelta(days=1), None
        db.add(row)
        db.commit()
    got = _result(desk, rid)
    assert got["words"] == ("Undo was pressed on 29 March, but what it did was not recorded. Open its page to "
                            "check."), got["words"]
    assert got["undo"] is None and got["keep"] is None and got["home"]["href"].startswith("/agents")
    # Written: it reads "Undone on …" with what it did.
    with session_scope(desk.engine) as db:
        row = db.get(ChangeResultRecord, rid)
        row.undone_words = "Put back the instructions Research had before you accepted this on 12 March."
        db.add(row)
        db.commit()
    assert _result(desk, rid)["words"].startswith("Undone on 29 March. Put back the instructions Research had")


def test_the_route_undoes_only_a_result_that_warns(desk):
    """The page and chat offer Undo only while the warning shows; the route
    agrees (a new skill's archive aside: it never has a verdict)."""
    pid = _accept_through_the_coach(desk)
    _ten(desk, ACCEPTED_AT - timedelta(days=6), good=6)
    _ten(desk, ACCEPTED_AT + timedelta(hours=1), good=9)
    R.refresh(desk.engine, now=LATER)
    rid = f"coach:{pid}"
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == UC.NOT_WARNING, r.text
    assert _instructions(desk) == AFTER_TEXT and _row_of(desk, rid).undone_at is None


def test_a_kept_result_is_not_undone_by_the_route(desk):
    rid = _worse_coach(desk)
    assert _keep(desk, rid).status_code == 200
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == UC.NOT_WARNING, r.text
    assert _instructions(desk) == AFTER_TEXT and _row_of(desk, rid).undone_at is None


# --------------------------------------------------------------------------- #
# 9. review round 2: a change no longer in force (taken back on its own
#    screen or from Activity, or replaced by a later change you accepted)
#    no longer warns, offers nothing and is never told at night
# --------------------------------------------------------------------------- #
def _offers_nothing(got: dict) -> None:
    assert got["warning"] is False, got
    assert got["undo"] is None and got["keep"] is None and got["cannot"] is None, got
    assert not got["words"].startswith(M.WORSE_HEAD), got["words"]


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def test_a_worse_habit_removed_on_its_own_screen_no_longer_warns(desk, monkeypatch):
    """The Model team page flags a worse habit and its Remove takes it back:
    the result stops warning at once (read from the habit's own record, not
    only at the next count), Undo and Keep are refused in plain words, and
    no night tells it."""
    rid = _habit(desk)
    assert _result(desk, rid, _now())["warning"] is True
    way = UC.loads(_row_of(desk, rid).undo_json)
    assert desk.client.post(f"/team/notes/{way['note']}/remove").status_code == 200
    _offers_nothing(_result(desk, rid, _now()))
    assert R.assign_worse(desk.engine, NIGHT) == 0
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == UC.ALREADY_REMOVED, r.text
    k = _keep(desk, rid)
    assert k.status_code == 409 and k.json()["detail"] == UC.ALREADY_REMOVED, k.text
    assert _row_of(desk, rid).undone_at is None and _row_of(desk, rid).kept_at is None
    # Chat finds nothing to answer.
    monkeypatch.setattr(R, "utcnow", _now)
    out = asyncio.run(desk.platform.registry.get("suggestion_answer").execute({"id": rid, "answer": "undo"},
                                                                               _ctx(desk)))
    assert not out.ok and "Call change_results" in out.error, out.error


def test_a_habit_removed_after_the_night_took_it_on_is_not_told(desk):
    rid = _habit(desk)
    assert R.assign_worse(desk.engine, NIGHT) == 1
    assert R.worse_of_night(desk.engine, NIGHT) == 1
    way = UC.loads(_row_of(desk, rid).undo_json)
    assert desk.client.post(f"/team/notes/{way['note']}/remove").status_code == 200
    assert R.worse_of_night(desk.engine, NIGHT) == 0  # the bell and the phone say nothing of it


def test_an_improved_skill_undone_from_activity_no_longer_warns(desk):
    """Its approval undone with Activity's own Undo: the next count drops it
    (its draft reads ``undone``), and its result must not go on warning with
    an Undo that would be refused."""
    rid, original = _worse_refine(desk)
    action = UC.loads(_row_of(desk, rid).undo_json)["action_id"]
    assert _result(desk, rid)["warning"] is True
    back = desk.client.post(f"/undo/{action}")
    assert back.status_code == 200, back.text
    assert _skill_file(desk, "sort-reports").read_bytes() == original
    R.refresh(desk.engine, now=LATER)
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == UC.ALREADY_UNDONE, r.text
    assert "action already undone" not in r.text
    assert _row_of(desk, rid).undone_at is None


def test_an_improvement_undone_from_activity_is_read_from_either_record(desk):
    """Either record is enough: its draft reads ``undone`` (read even with no
    way back read yet, as a night reads a row 18-a made), or only its change
    record is undone (the draft could not be marked: ``put_back`` logs it)."""
    rid, _original = _worse_refine(desk)
    way = UC.loads(_row_of(desk, rid).undo_json)
    assert desk.client.post(f"/undo/{way['action_id']}").status_code == 200
    # (a) the draft says undone; the row has no way back yet.
    _forget_the_way(desk, rid)
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    # (b) the draft still says approved; its change record says undone.
    with session_scope(desk.engine) as db:
        prop = db.get(SkillProposalRecord, rid.split(":", 1)[1])
        prop.status = "approved"
        db.add(prop)
        row = db.get(ChangeResultRecord, rid)
        row.undo_json = json.dumps(way)
        db.add(row)
        db.commit()
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0


def test_the_one_undos_own_refusal_is_said_in_plain_words(desk, monkeypatch):
    """Should the live read miss it (two presses at once), THE one Undo's own
    "action already undone" never reaches the card or chat as it is."""
    rid, _original = _worse_refine(desk)
    action = UC.loads(_row_of(desk, rid).undo_json)["action_id"]
    assert desk.client.post(f"/undo/{action}").status_code == 200
    monkeypatch.setattr(UC, "taken_back", lambda db, row, way=None: "")
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == UC.ALREADY_UNDONE, r.text
    assert _row_of(desk, rid).undone_at is None  # the claim was given back


def test_an_improved_skill_taken_out_of_use_no_longer_warns(desk):
    """Review round 3: an improved skill archived on the Skills page (the
    skills' tidy-up moves it the same way) is no longer in the owner's skills
    folder. Its result stops warning and offers neither answer, no night
    tells it, and a press is refused with that plain sentence (never
    put_back's "changed again since"). Restore brings it, and the warning,
    back."""
    rid, _original = _worse_refine(desk)
    assert _result(desk, rid)["warning"] is True
    r = desk.client.post("/skills/curator/sort-reports/archive")
    assert r.status_code == 200, r.text
    assert not _skill_file(desk, "sort-reports").exists()
    gone = UC.SKILL_GONE.format(name="sort-reports")
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    for press in (_undo, _keep):
        got = press(desk, rid)
        assert got.status_code == 409 and got.json()["detail"] == gone, got.text
    assert _row_of(desk, rid).undone_at is None and _row_of(desk, rid).kept_at is None
    # The next count changes nothing; nor does a row with no way back read yet.
    R.refresh(desk.engine, now=LATER)
    _offers_nothing(_result(desk, rid))
    _forget_the_way(desk, rid)
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    # Restore on the Skills page: in use again, and so is the warning.
    assert desk.client.post("/skills/curator/sort-reports/restore").status_code == 200
    assert _skill_file(desk, "sort-reports").is_file()
    assert _result(desk, rid)["warning"] is True
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 1


def test_an_improved_skill_archived_as_undo_is_pressed_is_said_so(desk, monkeypatch):
    """Should the live read miss it (archived as Undo is pressed), the one
    Undo's own refusal for a missing file is said as that same sentence."""
    rid, _original = _worse_refine(desk)
    assert desk.client.post("/skills/curator/sort-reports/archive").status_code == 200
    monkeypatch.setattr(UC, "taken_back", lambda db, row, way=None: "")
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == UC.SKILL_GONE.format(name="sort-reports"), r.text
    assert "changed again since" not in r.text
    assert _row_of(desk, rid).undone_at is None  # the claim was given back


def test_an_old_improvement_taken_out_of_use_no_longer_warns(desk):
    """One approved before its version before was kept (no change record):
    its file is found in the owner's skills folder, by its name."""
    _own_skill(desk, "old-tidy", "Tidy the folder.")
    pid = _approve_skill(desk, "old-tidy", kind="refine")
    for i in range(10):
        _use(desk, "old-tidy", ACCEPTED_AT - timedelta(days=5) + timedelta(hours=5 * i), ok=i < 8)
    for i in range(10):
        _use(desk, "old-tidy", ACCEPTED_AT + timedelta(hours=4 * (i + 1)), ok=i < 3)
    R.refresh(desk.engine, now=LATER)
    rid = f"skill_refine:{pid}"
    assert _result(desk, rid)["warning"] is True
    assert desk.client.post("/skills/curator/old-tidy/archive").status_code == 200
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    r = _undo(desk, rid)
    assert r.status_code == 409 and r.json()["detail"] == UC.SKILL_GONE.format(name="old-tidy"), r.text


def test_instructions_put_back_by_hand_no_longer_warn(desk):
    rid = _worse_coach(desk)
    r = desk.client.put(f"/agents/{AGENT}/files/instructions", json={"text": BEFORE_TEXT})
    assert r.status_code == 200, r.text
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    got = _undo(desk, rid)
    assert got.status_code == 409 and got.json()["detail"] == UC.ALREADY_PUT_BACK.format(name=AGENT), got.text
    assert _instructions(desk) == BEFORE_TEXT


def test_a_change_whose_agent_was_removed_no_longer_warns(desk):
    rid = _worse_coach(desk)
    r = desk.client.delete(f"/agents/{AGENT}")
    assert r.status_code == 200, r.text
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    got = _undo(desk, rid)
    assert got.status_code == 409 and got.json()["detail"] == UC.AGENT_GONE.format(name=AGENT), got.text
    # Its own removal undone from Activity: the agent is back with the
    # accepted instructions, and the warning with it.
    assert desk.client.post(f"/undo/{r.json()['action_id']}").status_code == 200
    assert _result(desk, rid)["warning"] is True


def test_a_coach_change_replaced_by_a_later_one_no_longer_warns(desk):
    """A later change you accepted for the same agent replaced it: no
    warning, no Undo (it would be refused as changed since)."""
    rid = _worse_coach(desk)
    assert _result(desk, rid)["warning"] is True
    with session_scope(desk.engine) as db:
        db.add(CoachProposalRecord(agent=ROSTER, target=AGENT, kind="instructions", before=AFTER_TEXT,
                                   after="Newer words.", status="accepted",
                                   decided_at=ACCEPTED_AT + timedelta(days=16)))
        db.commit()
    R.refresh(desk.engine, now=LATER)
    _offers_nothing(_result(desk, rid))
    assert R.assign_worse(desk.engine, NIGHT, now=LATER) == 0
    got = _undo(desk, rid)
    assert got.status_code == 409 and got.json()["detail"] == UC.REPLACED, got.text


def test_an_after_side_that_ended_by_removal_or_the_next_change_never_warns(desk):
    """The stored half of the rule (``warns`` and its SQL twin agree): a
    result whose after side ended "removed" or "next" is not in force."""
    for ended in (M.ENDED_REMOVED, M.ENDED_NEXT):
        rid = f"coach:ended_{ended}"
        with session_scope(desk.engine) as db:
            db.add(ChangeResultRecord(
                id=rid, kind=M.KIND_COACH, ref=rid.split(":", 1)[1], target="custom:sorter",
                accepted_at=_now() - timedelta(days=10), metric=M.HANDS_OFF, state=M.READY, verdict=M.WORSE,
                before_json=json.dumps({"n": 10, "good": 7, "words": ""}),
                after_json=json.dumps({"n": 10, "good": 4, "words": "", "ended": ended, "final": True}),
                undo_json=json.dumps({"way": UC.WAY_COACH}),
            ))
            db.commit()
        assert not UC.warns(_row_of(desk, rid)), ended
        _offers_nothing(_result(desk, rid, _now()))
    assert R.assign_worse(desk.engine, NIGHT) == 0


def test_the_switches_say_the_worse_line_too():
    """D-18.2 puts the worse line on the phone only under the switch the
    owner turned on: its words (and the bell's) say so (G10)."""
    from iron_jarvis.settings.schema import SETTINGS

    hints = {s.key: s.help for s in SETTINGS if s.key in ("night_review_notice", "night_review_phone")}
    assert len(hints) == 2
    for key, hint in hints.items():
        assert "a change you accepted that may be making things worse" in hint, (key, hint)
    assert "never what they say or which change" in hints["night_review_phone"]


def test_the_words_that_arm_the_answer():
    from iron_jarvis.inbox.tools import suggestion_tools_for
    from iron_jarvis.settings.records import record_tools_for

    for text in ("undo the change I accepted, it's making things worse",
                 "the instructions change you suggested is making things worse, take it back",
                 "keep that change anyway"):
        got = suggestion_tools_for(text)
        assert "change_results" in got and "suggestion_answer" in got, (text, got)
    # A question only reads; a bare "undo that" is Activity's own Undo.
    asked = record_tools_for("should I undo the change I accepted, is it making things worse?")
    assert "suggestion_answer" not in asked and "change_results" in asked, asked
    assert "suggestion_answer" not in suggestion_tools_for("undo that")
