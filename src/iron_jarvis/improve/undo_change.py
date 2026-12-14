"""WORSE SAYS SO, AND OFFERS TO UNDO (18-b, build-out plan R3.24, idea 18
"Proof that a change helped"; ``docs/next-leaps/05-it-improves-itself.md``).

A result of a change the owner accepted (``improve/results``) whose verdict
is worse reads "This change may be making things worse: 4 of 10 without help
since, 7 of 10 before." with two answers: **Undo this change** and **Keep
it**. This module is the ONLY place a change the owner accepted is undone,
and it is reached ONLY through the route ``POST /changes/results/{id}/undo``
(``daemon/routes/change_results``): a chat answer presses that same route
in-process (``inbox/tools.SuggestionAnswerTool`` through
``routes/improvements.answer_through_route``). NOTHING UNDOES ITSELF: a
verdict only changes words and buttons; no pass, loop or notice calls
:func:`undo_accepted_change` (pinned by a source scan in
``tests/test_next_leaps_18b_undo.py``).

THE WAY BACK (``ChangeResultRecord.undo_json``, :func:`way_of`, written when
the result's row is made, read from the record):

* ``coach`` (an agent's instructions): the coach's own ``before`` text (the
  instructions the change was written against, which the coach's own stale
  check proved were in force when it was accepted) is written back THROUGH
  THE AGENTS REGISTRY, so the row and AGENTS.md agree and the text being
  replaced is kept as a revision on the agent's page. Refused when the
  instructions are not exactly what the accept wrote (changed by hand, or by
  a later change): the coach's stale check, the other way round. The undo is
  recorded in the undo journal as an agent change (``record_restore``, the
  chat's own agent snapshot), so Activity › Your day lists it with Undo.
* ``archive`` (a new skill): the skill curator's archive, a MOVE into
  ``skills/.archive`` (never a delete); Restore on the Skills page brings it
  back. Refused when the skill is gone from the owner's skills folder or its
  file was changed after the accept.
* ``journal`` (an improved skill): the approval's own ``skill_restore``
  change record (the version before, kept when it was approved), undone
  through THE one Undo (``routes/undo.perform_undo``, a person's press), so
  the undo is in the journal and Activity › Your day; it refuses when the
  skill was changed again since.
* ``habit`` (a working habit): ``agents/team_notes.remove``, exactly what
  its own screen's two-press Remove does (the page asks twice here too).
* ``lesson`` (18-c, a lesson for coding sessions): the library's own Forget
  (``harness/library.forget``); the library keeps no copy, so its note says
  it can't be put back and it asks twice (:data:`CONFIRM_WAYS`).
* ``preference`` (18-c, a kept preference): forgotten exactly as ``DELETE
  /memory/preferences/{id}`` does (its snapshot, the forget, one ledger row
  with its Undo: ``settings/page_records``), so Activity › Your day lists
  it and its Undo puts it back. Its way keeps its sentence, its ``source``
  and its evidence ``links``: chat walls a forgotten one by them
  (``inbox/tools.wall_results``).
* ``none``: no safe way back here (an improvement approved before its
  version before was kept). It says :data:`CANNOT` and links its own page;
  it never offers an Undo that cannot be performed.
* ``{}`` (not read yet: a row 18-a made before this release, until the next
  count): ``results.page`` reads it on the spot, and the undo does too. A
  way whose read FAILED is never :data:`CANNOT`: Keep it only, until it is
  read (chat says :data:`WAY_NOT_READ`).

The route undoes only what the page offers: a result that warns
(:data:`NOT_WARNING`), except a new skill's archive (a new skill never has
a verdict). An unexpected failure is said in plain words
(``core/failures.plain_failure``), never an exception's name.

NO LONGER IN FORCE (review round 2): a change the owner already took back
somewhere else (a habit removed on the Model team page, an improvement
undone from Activity, an agent's instructions put back to what they were,
the agent gone, an improved skill no longer in the skills folder: archived
on the Skills page or by the skills' tidy-up, review round 3) or that a
later change they accepted replaced never warns:
:func:`warns` asks the stored half (:func:`ended_words`: the after side
ended "removed" or "next"), and everyone who shows or tells a warning asks
the live half (:func:`taken_back`, read from the change's own record): the
page (``results.page``), the night's notice and phone line
(``results.assign_worse`` / ``worse_of_night``) and both routes. Such a
result keeps 18-a's own words and offers neither answer; a press is
refused with one of its sentences (:data:`ALREADY_REMOVED`, …).

KEEP IT (:func:`keep_accepted_change`) hides the warning and the counting
goes on: the result reads its numbers again, with no buttons.

Every blocking read and write here runs off the event loop
(``asyncio.to_thread``); :func:`way_of` and :func:`answers` are BLOCKING /
pure helpers ``improve/results`` calls.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import new_id, utcnow
from . import metrics as M
from .models import ChangeResultRecord

log = logging.getLogger(__name__)

#: The two answers a worse result offers, and what each does.
UNDO_LABEL = "Undo this change"
KEEP_LABEL = "Keep it"
KEEP_NOTE = "The warning goes; Iron Jarvis goes on counting the work before and after."
#: A kind with no safe way back here (never an Undo that cannot be done).
CANNOT = "This one can't be undone here."
#: Its way back could not be read just now (never "can't be undone").
WAY_NOT_READ = ("Iron Jarvis could not read how to undo this change just now, so nothing was changed. Try again "
                "later, or open its page.")
#: Any other failure while undoing (the raw text goes to the log only).
UNDO_FAILED = "That change could not be undone."
#: The route undoes only what the page offers: a result that warns.
NOT_WARNING = ("This result does not say the change may be making things worse, so Undo is not offered for it. "
               "Its own page has its history.")
#: An undo that was pressed but whose outcome was never written (the app
#: stopped in the middle, or its words could not be kept): never "Undone".
UNDO_UNCONFIRMED = "Undo was pressed on {day}, but what it did was not recorded. Open its page to check."
#: What Keep it says once pressed.
KEPT_WORDS = "Kept. The warning is gone, and Iron Jarvis goes on counting."
#: A change NO LONGER IN FORCE (:func:`taken_back`, :func:`ended_words`):
#: its result keeps 18-a's own words, offers neither answer and is never
#: told at night; a press is refused with one of these.
ALREADY_REMOVED = "This working habit was already removed."
ALREADY_UNDONE = "This improvement was already undone, so there is nothing to put back."
ALREADY_PUT_BACK = "{name}'s instructions are already what they were before you accepted this."
AGENT_GONE = "The agent {name} no longer exists, so there is nothing to put back."
SKILL_GONE = "The skill {name} is no longer in your skills folder, so there is nothing to put back."
REPLACED = ("A later change you accepted replaced this one, so there is nothing to undo here. Its own page has "
            "its history.")

WAY_COACH, WAY_ARCHIVE, WAY_JOURNAL, WAY_HABIT, WAY_NONE = "coach", "archive", "journal", "habit", "none"
#: 18-c: a lesson for coding sessions is forgotten (the library's own
#: Forget); a kept preference is forgotten as the Memory page forgets one.
WAY_LESSON, WAY_PREFERENCE = "lesson", "preference"
#: The ways an Undo can be performed by (``none`` cannot).
WAYS = (WAY_COACH, WAY_ARCHIVE, WAY_JOURNAL, WAY_HABIT, WAY_LESSON, WAY_PREFERENCE)
#: What pressing Undo does, by way (the button's own sentence).
UNDO_NOTES = {
    WAY_COACH: "Puts back the instructions it had before you accepted this.",
    WAY_ARCHIVE: "Moves the skill to the archive, where Restore on the Skills page brings it back.",
    WAY_JOURNAL: "Puts back the version of the skill from before this improvement.",
    WAY_HABIT: "Removes the habit, as Remove does on the Model team page. It asks twice.",
    WAY_LESSON: ("Forgets the lesson, as Forget does for that folder's lessons. A forgotten lesson can't be put "
                 "back, so it asks twice."),
    WAY_PREFERENCE: "Forgets the preference, as Forget does on the Memory page. Activity › Your day lists it, with Undo.",
}
#: 18-c: the ways whose Undo asks twice (what it does cannot be put back,
#: or its own page asks twice).
CONFIRM_WAYS = (WAY_HABIT, WAY_LESSON)
#: 18-c: a lesson or preference already forgotten (no longer in force).
LESSON_GONE = "This lesson was already forgotten."
PREFERENCE_GONE = "This preference was already forgotten."
#: 18-c: a kept preference whose sentence was changed after the accept.
PREFERENCE_CHANGED = ("The preference was changed after you accepted it, so Undo would take those changes with it. "
                      "Forget it on the Memory page if you still want it gone.")
#: Why an improved skill has no way back here.
NO_COPY_KEPT = "the version before this improvement was not kept"
#: Where the undo of an agent's instructions is recorded (Activity names it
#: "In Improvements", as the improved skill's own change records).
SOURCE = "improvements"
#: The ledger name of that record: the chat's own agent change, so Activity
#: words it as one and its Undo puts the agent back (``records.restore``).
AGENT_TOOL = "agent_update"
#: The registry's reason on the revision that keeps the replaced text.
PROMPT_REASON = "undo: a change you accepted"
#: An id this module builds a route for: ``<kind>:<ref>``, plain characters
#: only (every id ``improve/results`` makes), so a press is one of the
#: page's known addresses.
_ID = re.compile(r"[a-z_]{1,20}:[A-Za-z0-9_-]{1,120}")
#: A skill file written up to this long after the accept's own stamp still
#: counts as the accept's (the file is written just before it is stamped).
_WRITE_SLACK = timedelta(seconds=2)


class Refused(Exception):
    """A plain sentence the route answers with ``status``; ``home`` links the
    thing's own page when it cannot be undone here."""

    def __init__(self, words: str, status: int = 409, home: "dict[str, str] | None" = None) -> None:
        super().__init__(words)
        self.words = words
        self.status = status
        self.home = home


# --------------------------------------------------------------------------- #
# the way back, read from the record (BLOCKING; improve/results calls it)
# --------------------------------------------------------------------------- #
def _journal_of(db: Any, proposal_id: str) -> str:
    """The improved skill's own change record (``skill_restore``, written by
    ``SkillLearningEngine._keep_before`` when it was approved), or ""."""
    from sqlalchemy import case, func

    from ..core.models import UndoJournal as J
    from ..skills.learning import SKILL_RESTORE

    valid = func.json_valid(J.pre_inline) == 1
    proposal = case((valid, func.json_extract(J.pre_inline, "$.proposal")), else_=None)
    found = db.exec(
        select(J.action_id).where(J.kind == SKILL_RESTORE).where(proposal == str(proposal_id))
        .order_by(J.created_at.desc()).limit(1)  # type: ignore[attr-defined]
    ).first()
    return str(found or "")


def _note_of(db: Any, ref: str) -> str:
    """A working habit's own ``TeamNote`` id, from its result's ``ref`` (the
    coach proposal it was accepted from, or the note's own id when it has
    none: ``results._habit_changes``), or ""."""
    from sqlalchemy import or_

    from ..agents.team_notes import TeamNote as T

    if not ref:
        return ""
    found = db.exec(
        select(T.id).where(or_(T.proposal_id == str(ref), T.id == str(ref)))
        .order_by(T.accepted_at.desc()).limit(1)  # type: ignore[attr-defined]
    ).first()
    return str(found or "")


def way_of(db: Any, kind: str, ref: str, key: str = "") -> dict[str, Any]:
    """The way back for one accepted change (``undo_json``), read from the
    record in ``db``. A working habit's note is ``key`` when the count knows
    it, else read by ``ref`` (a row 18-a made before 18-b has no way yet,
    and the page and the undo read it on the spot). BLOCKING; RAISES when
    the record cannot be read (the caller keeps ``{}`` and reads it again
    next time)."""
    if kind == M.KIND_COACH:
        return {"way": WAY_COACH}
    if kind == M.KIND_SKILL:
        return {"way": WAY_ARCHIVE}
    if kind == M.KIND_REFINE:
        action = _journal_of(db, ref)
        return {"way": WAY_JOURNAL, "action_id": action} if action else {"way": WAY_NONE, "why": NO_COPY_KEPT}
    if kind == M.KIND_HABIT:
        note = str(key or "") or _note_of(db, ref)
        return {"way": WAY_HABIT, "note": note} if note else {"way": WAY_NONE, "why": ""}
    if kind == M.KIND_LESSON:
        return {"way": WAY_LESSON}
    if kind == M.KIND_PREFERENCE:
        # Its sentence as it read when its way back was first read (the
        # count after the accept): its Undo refuses once it was changed
        # since. (A lesson has no edit: the library only accepts or forgets.)
        from ..learning.models import LessonRecord

        pref = db.get(LessonRecord, str(ref or ""))
        if pref is None:
            return {"way": WAY_PREFERENCE}
        # 18-c review 3: its source and the chats and runs its evidence
        # links, so chat can still pass it through the client wall
        # (``preferences.told_lessons``) once it is forgotten
        # (``inbox/tools.wall_results``).
        return {"way": WAY_PREFERENCE, "text": _sentence(pref.text), "source": str(pref.source or ""),
                "links": evidence_links(pref.evidence_json)}
    if kind == M.KIND_EXTENSION and key:
        # 18-c: no way back here (an extension is removed on its own page);
        # its id is kept so the result links to it.
        return {"way": WAY_NONE, "why": "", "extension": str(key)}
    if kind == M.KIND_SELF_FIX:
        # 21-c review: no way back here (a fix is taken out in the source
        # folder); its coding session is kept so the result links THERE,
        # never to Improvements, the page it is already on.
        from .models import SelfFixRecord

        fix = db.get(SelfFixRecord, str(ref or ""))
        thread = str(getattr(fix, "thread_id", "") or "") if fix is not None else ""
        return {"way": WAY_NONE, "why": "", "thread": thread} if thread else {"way": WAY_NONE, "why": ""}
    return {"way": WAY_NONE, "why": ""}


#: At most this many evidence links are kept in a preference's way back.
LINKS_MAX = 40


def evidence_links(raw: Any) -> list[str]:
    """The links a lesson's ``evidence_json`` names (a chat, a run), in
    order, at most :data:`LINKS_MAX`. Unreadable evidence names none (its
    wall then tells nothing: ``preferences.told_lessons``). Never raises."""
    try:
        data = json.loads(raw or "[]")
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for item in data if isinstance(data, list) else []:
        link = str(item.get("link") or "") if isinstance(item, dict) else ""
        if link and link not in out:
            out.append(link)
        if len(out) >= LINKS_MAX:
            break
    return out


def _sentence(text: Any) -> str:
    return " ".join(str(text or "").split())


def loads(text: Any) -> dict[str, Any]:
    try:
        got = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


#: Why an after side ended that means the change is no longer in force:
#: the habit was removed, or the next accepted change of the same thing
#: replaced it (``metrics.Counted.ended``, kept in ``after_json``).
ENDS_OUT_OF_FORCE = (M.ENDED_REMOVED, M.ENDED_NEXT)


def ended_words(row: Any) -> str:
    """The STORED half of "no longer in force": the after side ended
    "removed" (:data:`ALREADY_REMOVED`) or "next" (:data:`REPLACED`), as the
    last count wrote it; "" otherwise. PURE."""
    ended = str(loads(getattr(row, "after_json", None)).get("ended") or "")
    if ended == M.ENDED_REMOVED:
        return ALREADY_REMOVED
    if ended == M.ENDED_NEXT:
        return REPLACED
    return ""


def warns(row: Any) -> bool:
    """The result says "This change may be making things worse": a worse
    verdict on a counted result the owner neither kept nor undid, whose
    change was still in force when it was last counted (:func:`ended_words`).
    Whoever shows or tells a warning also asks :func:`taken_back` (the live
    half: taken back since, on its own screen or from Activity)."""
    return (str(getattr(row, "verdict", "") or "") == M.WORSE and str(getattr(row, "state", "") or "") == M.READY
            and getattr(row, "kept_at", None) is None and getattr(row, "undone_at", None) is None
            and not ended_words(row))


def _later_accepted(db: Any, row: Any) -> bool:
    """A later change of the same thing was accepted after this one (any
    time, not only inside its after side): this one was replaced."""
    accepted = M.naive(getattr(row, "accepted_at", None))
    if accepted is None:
        return False
    if row.kind == M.KIND_COACH:
        from ..coach.models import ACCEPTED, KIND_TEAM_NOTE, CoachProposalRecord as C

        found = db.exec(
            select(C.id).where(C.agent == str(row.target or ""), C.status == ACCEPTED, C.kind != KIND_TEAM_NOTE)
            .where(C.id != str(row.ref or "")).where(C.decided_at > accepted).limit(1)  # type: ignore[operator]
        ).first()
        return found is not None
    from ..skills.learning_models import SkillProposalRecord as P

    found = db.exec(
        select(P.id).where(P.skill_name == str(row.target or ""), P.status == "approved")
        .where(P.id != str(row.ref or "")).where(P.decided_at > accepted).limit(1)  # type: ignore[operator]
    ).first()
    return found is not None


def _skill_file(db: Any, row: Any, way: dict[str, Any]) -> "Path | None":
    """The SKILL.md an improved skill's approval wrote: the path its own
    change record keeps (``skill_restore``: the file ``put_back`` reads),
    else ``<home>/skills/<name>/SKILL.md`` for one approved before its
    version before was kept (the home is the database's folder, as
    ``core/db`` finds the undo store). None when it cannot be told (then it
    is taken as in force). BLOCKING."""
    from ..core.models import UndoJournal
    from ..skills.loader import SKILL_FILE, slugify

    action = str(way.get("action_id") or "")
    journal = db.get(UndoJournal, action) if action else None
    if journal is not None:
        raw = str(loads(journal.pre_inline).get("path") or "")
        if raw and Path(raw).is_absolute():
            return Path(raw)
    name = str(getattr(row, "target", "") or "")
    database = str(getattr(db.get_bind().url, "database", "") or "")
    if not name or not database or database == ":memory:":
        return None
    root = Path(database).parent / "skills"
    return root / slugify(name) / SKILL_FILE if root.is_dir() else None


def skill_gone(db: Any, row: Any, way: dict[str, Any]) -> str:
    """:data:`SKILL_GONE` when an improved skill is no longer in the owner's
    skills folder (archived on the Skills page or by the skills' tidy-up,
    or removed): it is out of use, and its version before has nothing to be
    put back over. "" otherwise. BLOCKING."""
    path = _skill_file(db, row, way)
    if path is None or path.is_file():
        return ""
    return SKILL_GONE.format(name=_name(str(getattr(row, "target", "") or "")))


def taken_back(db: Any, row: Any, way: "dict[str, Any] | None" = None) -> str:
    """The LIVE half of "no longer in force", read from the change's own
    record in ``db``: the sentence a press is refused with, or "" while the
    change is in force. A working habit removed on its own screen
    (:data:`ALREADY_REMOVED`); an improved skill whose approval was undone
    from Activity (:data:`ALREADY_UNDONE`) or that is no longer in the
    skills folder (:data:`SKILL_GONE`: archived, by hand or by the tidy-up;
    Restore brings it and its warning back); an agent whose instructions are
    back to what they were before (:data:`ALREADY_PUT_BACK`) or that is gone
    (:data:`AGENT_GONE`); a change replaced by a later one you accepted
    (:data:`REPLACED`). A hand edit on top of the change is NOT this: the
    change is still partly in force, and its Undo is refused as changed
    since, in words. BLOCKING; RAISES when the record cannot be read."""
    kind = str(getattr(row, "kind", "") or "")
    ref = str(getattr(row, "ref", "") or "")
    way = way or {}
    if kind == M.KIND_LESSON:
        from ..harness.library_models import ACCEPTED as LIB_ACCEPTED
        from ..harness.library_models import HarnessLibraryRecord

        lesson = db.get(HarnessLibraryRecord, ref)
        return LESSON_GONE if lesson is None or str(lesson.status or "") != LIB_ACCEPTED else ""
    if kind == M.KIND_PREFERENCE:
        from ..learning.models import STATUS_CONFIRMED, LessonRecord, lesson_status

        pref = db.get(LessonRecord, ref)
        return PREFERENCE_GONE if pref is None or lesson_status(pref) != STATUS_CONFIRMED else ""
    if kind == M.KIND_HABIT:
        from ..agents.team_notes import TeamNote

        note_id = str(way.get("note") or "") or _note_of(db, ref)
        note = db.get(TeamNote, note_id) if note_id else None
        return ALREADY_REMOVED if note is not None and note.removed_at is not None else ""
    if kind == M.KIND_REFINE:
        from ..core.models import ToolInvocation
        from ..skills.learning_models import SkillProposalRecord

        prop = db.get(SkillProposalRecord, ref)
        if prop is not None and str(prop.status or "") != "approved":
            return ALREADY_UNDONE
        action = str(way.get("action_id") or "")
        inv = db.get(ToolInvocation, action) if action else None
        if inv is not None and inv.undone_at is not None:
            return ALREADY_UNDONE
        gone = skill_gone(db, row, way)
        if gone:
            return gone
        return REPLACED if _later_accepted(db, row) else ""
    if kind == M.KIND_COACH:
        from ..agents.dynamic_models import DynamicAgentRecord as A
        from ..coach.models import CoachProposalRecord

        prop = db.get(CoachProposalRecord, ref)
        if prop is None:
            return ""  # no record: its Undo says it can't be undone here
        name = _name(str(getattr(row, "target", "") or prop.target))
        now = db.exec(select(A.system_prompt).where(A.name == str(prop.target or ""))).first()
        if now is None:
            return AGENT_GONE.format(name=name)
        if _later_accepted(db, row):
            return REPLACED
        before, after = str(prop.before or ""), str(prop.after or "")
        if before != after and str(now or "") == before:
            return ALREADY_PUT_BACK.format(name=name)
    return ""


def _press(result_id: str, verb: str, label: str, note: str, *, confirm: bool = False) -> dict[str, Any]:
    return {"label": label, "method": "POST", "path": f"/changes/results/{result_id}/{verb}", "body": {},
            "note": note, "confirm": confirm, "blocked": ""}


def answers(result_id: str, way: dict[str, Any], warning: bool, home: "dict[str, str] | None") -> dict[str, Any]:
    """A result's answers on ``GET /improvements``: ``{undo, keep, cannot}``.
    Only while its warning shows: Undo when its way back can be performed
    (a working habit's asks twice, as on its own screen), Keep it always,
    and for a kind with no way back here :data:`CANNOT` with its own page
    instead of an Undo. A way NOT READ YET (``{}``: the page's own read of
    it failed) is never "can't be undone": Keep it only, until it is read.
    PURE."""
    none: dict[str, Any] = {"undo": None, "keep": None, "cannot": None}
    if not warning or not _ID.fullmatch(str(result_id or "")):
        return none
    keep = _press(result_id, "keep", KEEP_LABEL, KEEP_NOTE)
    w = str(way.get("way") or "")
    if w in WAYS:
        undo = _press(result_id, "undo", UNDO_LABEL, UNDO_NOTES[w], confirm=w in CONFIRM_WAYS)
        return {"undo": undo, "keep": keep, "cannot": None}
    if not w:
        return {"undo": None, "keep": keep, "cannot": None}
    return {"undo": None, "keep": keep, "cannot": {"words": CANNOT, "home": home}}


# --------------------------------------------------------------------------- #
# the row (BLOCKING)
# --------------------------------------------------------------------------- #
def _get(engine: Any, result_id: str) -> ChangeResultRecord:
    with session_scope(engine) as db:
        row = db.get(ChangeResultRecord, str(result_id or ""))
        if row is None:
            raise Refused("There is no such result of a change you accepted.", 404)
        db.expunge(row)
        return row


def _claim(engine: Any, result_id: str, at: datetime) -> bool:
    """Claim the undo FIRST (a compare-and-set on ``undone_at``): two presses
    never undo twice."""
    from sqlalchemy import update

    with session_scope(engine) as db:
        res = db.exec(
            update(ChangeResultRecord)  # type: ignore[call-overload]
            .where(ChangeResultRecord.id == result_id, ChangeResultRecord.undone_at.is_(None))  # type: ignore[union-attr]
            .values(undone_at=at)
        )
        db.commit()
        return bool(getattr(res, "rowcount", 0))


def _give_back(engine: Any, result_id: str) -> None:
    from sqlalchemy import update

    try:
        with session_scope(engine) as db:
            db.exec(
                update(ChangeResultRecord)  # type: ignore[call-overload]
                .where(ChangeResultRecord.id == result_id).values(undone_at=None, undone_words=None)
            )
            db.commit()
    except Exception:  # noqa: BLE001 — logged; the change itself was not undone
        log.warning("change results: the undo claim of %s could not be given back", result_id, exc_info=True)


def _done(engine: Any, result_id: str, words: str, journal: str = "",
          way: "dict[str, Any] | None" = None) -> None:
    """What the undo did, kept on the result; 18-c: with the ledger row of
    the undo (``undone_by`` in its way back), so :func:`put_back` can tell
    when Activity's Undo of it brought the change back."""
    with session_scope(engine) as db:
        row = db.get(ChangeResultRecord, result_id)
        if row is not None:
            row.undone_words = words[:600]
            if journal:
                row.undo_json = json.dumps({**(loads(row.undo_json) or dict(way or {})), "undone_by": str(journal)})
            db.add(row)
            db.commit()


def _way(engine: Any, row: ChangeResultRecord) -> dict[str, Any]:
    """The row's way back; read now when the count has not written it yet
    (``{}``). A habit's note is its ``TeamNote`` id, which only the count
    knows: until then it has none here."""
    way = loads(row.undo_json)
    if way:
        return way
    with session_scope(engine) as db:
        return way_of(db, row.kind, row.ref)


def put_back(db: Any, row: Any) -> bool:
    """18-c: a change Undo this change took back that is IN FORCE AGAIN,
    read from its own record in ``db``: the undo's ledger row
    (``undone_by``, a preference's forget or an agent's instructions put
    back) was itself undone from Activity › Your day and the change reads as
    in force (:func:`taken_back` says nothing); or a new skill Undo moved to
    the archive is back in the skills folder (Restore on the Skills page).
    False while the undo's own outcome is not written yet (it is still
    running), and for a kind with no way back to it (a lesson, a habit, an
    improved skill's version before). BLOCKING; RAISES when the record
    cannot be read."""
    if getattr(row, "undone_at", None) is None or not str(getattr(row, "undone_words", "") or "").strip():
        return False
    way = loads(getattr(row, "undo_json", None))
    by = str(way.get("undone_by") or "")
    if by:
        from ..core.models import ToolInvocation

        inv = db.get(ToolInvocation, by)
        return inv is not None and inv.undone_at is not None and not taken_back(db, row, way)
    if str(way.get("way") or "") == WAY_ARCHIVE:
        path = _skill_file(db, row, way)
        return path is not None and path.is_file()
    return False


def reopen_put_back(engine: Any, ids: list[str], now: Any) -> list[str]:
    """18-c: each result among ``ids`` whose change is back in force
    (:func:`put_back`) is no longer undone: counted again, its warning gone
    as Keep it does (``kept_at``), ``put_back_at`` kept in its way back.
    Checked and written in ONE session, each row by a compare-and-set on its
    ``undone_at`` (an undo pressed meanwhile is never reopened). Returns the
    ids reopened. BLOCKING; RAISES when the results cannot be read."""
    from sqlalchemy import update

    at = M.naive(now) or utcnow()
    out: list[str] = []
    with session_scope(engine) as db:
        for rid in ids:
            row = db.get(ChangeResultRecord, str(rid))
            if row is None or not put_back(db, row):
                continue
            way = loads(row.undo_json)
            way.pop("undone_by", None)
            way["put_back_at"] = at.isoformat()
            res = db.exec(
                update(ChangeResultRecord)  # type: ignore[call-overload]
                .where(ChangeResultRecord.id == row.id, ChangeResultRecord.undone_at == row.undone_at)
                .values(undone_at=None, undone_words=None, kept_at=at, undo_json=json.dumps(way))
            )
            if getattr(res, "rowcount", 0):
                out.append(row.id)
        db.commit()
    return out


def _taken_back_now(engine: Any, row: ChangeResultRecord, way: dict[str, Any]) -> str:
    """:func:`taken_back` on its own session; "" when the record cannot be
    read (logged: each kind's own check still refuses a change that is gone
    or changed since). BLOCKING; never raises."""
    try:
        with session_scope(engine) as db:
            return taken_back(db, row, way)
    except Exception:  # noqa: BLE001
        log.warning("change results: whether %s is still in force could not be read", row.id, exc_info=True)
        return ""


def _skill_gone_now(engine: Any, row: ChangeResultRecord, way: dict[str, Any]) -> str:
    """:func:`skill_gone` on its own session; "" when it cannot be read
    (logged: the one Undo's own words are said instead). BLOCKING; never
    raises."""
    try:
        with session_scope(engine) as db:
            return skill_gone(db, row, way)
    except Exception:  # noqa: BLE001
        log.warning("change results: whether the skill of %s is still in use could not be read", row.id,
                    exc_info=True)
        return ""


def _home(row: ChangeResultRecord) -> "dict[str, str] | None":
    try:
        from .results import result_home

        return result_home(row)
    except Exception:  # noqa: BLE001 — a link is decoration
        return None


def _name(target: str) -> str:
    return target.split(":", 1)[1] if ":" in target else target


# --------------------------------------------------------------------------- #
# the kinds (each BLOCKING, each refuses in words)
# --------------------------------------------------------------------------- #
def _journal_agent(platform: Any, name: str, prior: Any, after: Any, summary: str) -> str:
    """Record the undo of an agent's instructions as ONE agent change in the
    ledger and the undo journal (``record_restore``, the chat's own agent
    snapshot), so Activity › Your day lists it and its Undo puts the
    instructions back (``settings/records.restore``). The ledger id, or ""
    when it could not be written (the words say so)."""
    from ..core.models import PermissionMode, ToolInvocation, UndoJournal
    from ..settings.records import RECORD_RESTORE
    from ..tools.base import Reversibility

    inv_id = new_id("tool")
    desc = {"record": "agent", "name": name, "prior": prior, "after": after, "change_id": new_id("rec")}
    try:
        with session_scope(platform.engine) as db:
            db.add(ToolInvocation(
                id=inv_id, session_id=SOURCE, agent_run_id="", tool=AGENT_TOOL,
                args_json=json.dumps({"agent": name, "actor": SOURCE}), verdict=PermissionMode.ALLOW, ok=True,
                output=summary[:4000], reversibility=Reversibility.REVERSIBLE.value,
            ))
            db.add(UndoJournal(
                action_id=inv_id, session_id=SOURCE, agent_run_id="", tool=AGENT_TOOL, kind=RECORD_RESTORE,
                reversible=True, pre_inline=json.dumps(desc, default=str),
            ))
            db.commit()
    except Exception:  # noqa: BLE001 — the instructions are back; the words say it was not recorded
        log.warning("change results: the undo of %s's instructions could not be recorded", name, exc_info=True)
        return ""
    return inv_id


def _undo_coach(platform: Any, row: ChangeResultRecord) -> tuple[str, str]:
    """Put back the instructions the agent had before the accept, through the
    agents registry. ``(words, ledger id)``."""
    from ..coach.models import CoachProposalRecord
    from ..settings.records_projects import snap_agent

    home = _home(row)
    with session_scope(platform.engine) as db:
        prop = db.get(CoachProposalRecord, row.ref)
        if prop is not None:
            db.expunge(prop)
    if prop is None:
        raise Refused(CANNOT, 422, home)
    registry = platform.agents_registry
    rec = registry.get(prop.target)
    name = _name(str(row.target or prop.target))
    if rec is None:
        raise Refused(f"The agent {name} no longer exists, so there is nothing to put back.", 409, home)
    if str(rec.system_prompt or "") != str(prop.after or ""):
        raise Refused(
            f"{name}'s instructions were changed after you accepted this, so Undo would take those changes with "
            "them. Its earlier instructions are kept on its page.", 409, home)
    try:
        prior = snap_agent(platform, rec.name)
    except Exception:  # noqa: BLE001 — no snapshot: nothing could be recorded, so nothing is changed
        log.warning("change results: %s could not be read before its undo", name, exc_info=True)
        raise Refused(f"{name} could not be read just now, so nothing was changed.", 503, home) from None
    try:
        tools = json.loads(rec.tools_json or "[]")
    except (TypeError, ValueError):
        tools = []
    registry.register(rec.name, str(prop.before or ""), list(tools) if isinstance(tools, list) else [],
                      base_type=rec.base_type, description=rec.description, provider=rec.provider,
                      model=rec.model, prompt_reason=PROMPT_REASON)
    day = M.day_words(row.accepted_at)
    words = f"Put back the instructions {name} had before you accepted this on {day}."
    try:
        after = snap_agent(platform, rec.name)
    except Exception:  # noqa: BLE001
        after = None
    inv = _journal_agent(platform, rec.name, prior, after, words) if after is not None else ""
    words += (" Activity › Your day lists it, with Undo." if inv else
              " It could not be recorded in Activity › Your day; the instructions it had since are kept on "
              "its page.")
    return words, inv


def _undo_new_skill(platform: Any, row: ChangeResultRecord) -> tuple[str, str]:
    """Move a new skill into the curator's archive (a move; Restore on the
    Skills page brings it back). ``(words, "")``: the archive is its way
    back, and it has no change record of its own."""
    from ..skills.loader import SKILL_FILE, slugify

    home = _home(row)
    cur = getattr(platform, "skill_curator", None)
    if cur is None:
        raise Refused("The skills' tidy-up is not available right now, so nothing was changed.", 503, home)
    name = str(row.target or "")
    folder = Path(cur.skills_root) / slugify(name)
    live = cur._find_live(name)  # noqa: SLF001 — the curator's own lookup, so the check and the move agree
    if live is None or Path(live.dir).resolve() != folder.resolve():
        raise Refused(f"The skill {name} is no longer in your skills folder as it was approved, so there is "
                      "nothing to move.", 409, home)
    accepted = M.naive(row.accepted_at)
    try:
        written = datetime.fromtimestamp((folder / SKILL_FILE).stat().st_mtime, tz=timezone.utc).replace(tzinfo=None)
    except OSError:
        written = None
    if written is None or accepted is None or written > accepted + _WRITE_SLACK:
        raise Refused(f"The skill {name} was changed after you accepted it, so Undo would take those changes "
                      "with it. Archive it on the Skills page if you still want it out of use.", 409, home)
    moved = cur.archive(name)
    if moved is None:
        raise Refused(f"The skill {name} is no longer in your skills folder, so there is nothing to move.", 409,
                      home)
    return (f"Moved the skill {name} to the archive, out of use. Restore it on the Skills page to bring it "
            "back."), ""


def _undo_habit(platform: Any, row: ChangeResultRecord, way: dict[str, Any]) -> tuple[str, str]:
    """Take a working habit back, as its own screen's Remove does."""
    from ..agents import team_notes as TN

    home = _home(row)
    note = str(way.get("note") or "")
    if not note:
        raise Refused(CANNOT, 422, home)
    try:
        got = TN.remove(platform, note)
    except TN.NoteRefused as refused:
        raise Refused(str(refused), int(getattr(refused, "status", 409) or 409), home) from None
    member = str(row.target or "")
    words = f"Removed the working habit: it is no longer given to {member}."
    extra = str((got or {}).get("message") or "").strip()
    return (f"{words} {extra}" if extra else words), ""


def _undo_lesson(platform: Any, row: ChangeResultRecord) -> tuple[str, str]:
    """18-c: forget a lesson for coding sessions, through the library's own
    Forget (``harness/library.forget``, what ``DELETE /build/library/{id}``
    does). ``(words, "")``: the library keeps no copy, and the words say
    so."""
    from ..harness import library as L

    home = _home(row)
    try:
        L.forget(platform.engine, str(row.ref or ""))
    except L.LibraryRefused as refused:
        words = LESSON_GONE if int(getattr(refused, "status", 409) or 409) == 404 else str(refused)
        raise Refused(words, int(getattr(refused, "status", 409) or 409), home) from None
    folder = str(row.target or "").replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or "that folder"
    return (f"Forgot the lesson: it no longer rides coding sessions in {folder}. A forgotten lesson can't be put "
            "back."), ""


def _undo_preference(platform: Any, row: ChangeResultRecord, way: "dict[str, Any] | None" = None) -> tuple[str, str]:
    """18-c: forget a kept preference exactly as ``DELETE
    /memory/preferences/{id}`` does: its snapshot first, the forget, then
    ONE ledger row with its Undo (``settings/page_records``), so Activity ›
    Your day lists it and its Undo puts the preference back. Refused
    (:data:`PREFERENCE_CHANGED`) when its sentence is no longer the one its
    way back kept (``way["text"]``): checked in the forget's own
    transaction (``preferences.forget(expect_text=)``)."""
    from ..learning import preferences as prefs
    from ..settings import page_records as PR

    home = _home(row)
    pid = str(row.ref or "")
    kept = (way or {}).get("text")
    expect = _sentence(kept) if isinstance(kept, str) and kept.strip() else None
    try:
        prior = PR.snapshot(platform, "preference", pid)
    except Exception:  # noqa: BLE001 — no snapshot: nothing could be recorded, so nothing is changed
        log.warning("change results: the preference %s could not be read before its undo", pid, exc_info=True)
        raise Refused("The preference could not be read just now, so nothing was changed.", 503, home) from None
    if prior is None:
        raise Refused(PREFERENCE_GONE, 409, home)
    try:
        prefs.forget(platform.engine, pid, expect_text=expect)
    except prefs.PreferenceChanged:
        raise Refused(PREFERENCE_CHANGED, 409, home) from None
    except KeyError:
        raise Refused(PREFERENCE_GONE, 409, home) from None
    except prefs.PreferenceConflict:
        raise Refused(PREFERENCE_GONE, 409, home) from None
    said = " ".join(str((prior or {}).get("text") or "").split())[:200]
    inv = PR.journal_removal(platform, tool="preference_forget", record="preference", name=pid, prior=prior,
                             summary=f"Forgot the preference “{said}”.", extra={"after": None})
    words = f"Forgot the preference “{said}”."
    words += (" Activity › Your day lists it, with Undo." if inv else
              " It could not be recorded in Activity › Your day, so it can't be put back from there.")
    return words, inv


#: ``routes/undo.perform_undo``'s short refusals, in plain words.
_ONE_UNDO_WORDS = {"action already undone": ALREADY_UNDONE, "unknown action": CANNOT}


async def _undo_refine(d: Any, row: ChangeResultRecord, way: dict[str, Any]) -> tuple[str, str]:
    """Put back an improved skill's version before, through THE one Undo
    (its own change record; a person pressed it)."""
    from fastapi import HTTPException

    from ..daemon.routes.undo import perform_undo

    home = _home(row)
    action = str(way.get("action_id") or "")
    if not action:
        raise Refused(CANNOT, 422, home)
    try:
        out = await perform_undo(d, action, pressed=True)
    except HTTPException as exc:
        status = int(exc.status_code or 409)
        raw = " ".join(str(exc.detail or "").split())
        # THE one Undo's own short refusals are said in plain words here
        # (never "Not done: action already undone" on the card or in chat);
        # its sentences (put_back's "changed again since") are kept as said,
        # except for a skill no longer in the skills folder (archived as Undo
        # was pressed): put_back says "changed again since" of a missing
        # file too, and it was not changed.
        gone = await asyncio.to_thread(_skill_gone_now, d.platform.engine, row, way)
        words = gone or _ONE_UNDO_WORDS.get(raw.lower()) or (CANNOT if status == 422 else raw or UNDO_FAILED)
        raise Refused(words, status, home) from None
    said = " ".join(str(out.get("output") or "").split())
    words = (said[:1].upper() + said[1:] + ".") if said else f"Put back the earlier version of the skill {row.target}."
    return f"{words} Activity › Your day lists it.", action


# --------------------------------------------------------------------------- #
# the two answers (the route's bodies)
# --------------------------------------------------------------------------- #
async def undo_accepted_change(d: Any, result_id: str) -> dict[str, Any]:
    """``POST /changes/results/{id}/undo``: undo ONE change the owner
    accepted, by its result's way back. Claimed first (two presses never
    undo twice), given back when the kind refuses. Raises :class:`Refused`
    (the route's status and sentence). Called ONLY by the route."""
    platform = d.platform
    engine = platform.engine
    rid = str(result_id or "")
    row = await asyncio.to_thread(_get, engine, rid)
    if row.undone_at is not None:
        raise Refused("This change was already undone.", 409)
    try:
        way = await asyncio.to_thread(_way, engine, row)
    except Exception:  # noqa: BLE001 — said, never "can't be undone"
        log.warning("change results: the way back of %s could not be read", rid, exc_info=True)
        raise Refused(WAY_NOT_READ, 503, _home(row)) from None
    w = str(way.get("way") or "")
    # No longer in force (taken back elsewhere, or replaced): said, never an
    # Undo that would be refused as it goes.
    gone = ended_words(row) or await asyncio.to_thread(_taken_back_now, engine, row, way)
    if gone:
        raise Refused(gone, 409, _home(row))
    if not warns(row) and w != WAY_ARCHIVE:
        # Only what the page and chat offer: a result that warns. (A new
        # skill never has a verdict; its archive is served as it is.)
        raise Refused(NOT_WARNING, 409, _home(row))
    if w not in WAYS:
        raise Refused(CANNOT, 422, _home(row))
    if not await asyncio.to_thread(_claim, engine, rid, utcnow()):
        raise Refused("This change was already undone.", 409)
    try:
        if w == WAY_JOURNAL:
            words, journal = await _undo_refine(d, row, way)
        elif w == WAY_COACH:
            words, journal = await asyncio.to_thread(_undo_coach, platform, row)
        elif w == WAY_ARCHIVE:
            words, journal = await asyncio.to_thread(_undo_new_skill, platform, row)
        elif w == WAY_LESSON:
            words, journal = await asyncio.to_thread(_undo_lesson, platform, row)
        elif w == WAY_PREFERENCE:
            words, journal = await asyncio.to_thread(_undo_preference, platform, row, way)
        else:
            words, journal = await asyncio.to_thread(_undo_habit, platform, row, way)
    except Refused:
        await asyncio.to_thread(_give_back, engine, rid)
        raise
    except Exception as exc:  # noqa: BLE001 — said in plain words, never a 500 with a trace
        await asyncio.to_thread(_give_back, engine, rid)
        log.warning("change results: %s could not be undone", rid, exc_info=True)
        from ..core.failures import plain_failure

        raise Refused(plain_failure(UNDO_FAILED, exc), 409, _home(row)) from None
    try:
        await asyncio.to_thread(_done, engine, rid, words, journal, way)
    except Exception:  # noqa: BLE001 — undone; only its words on the result are lost
        log.warning("change results: what the undo of %s did could not be kept", rid, exc_info=True)
    return {"ok": True, "id": rid, "words": words, "journal": journal}


def keep_accepted_change(engine: Any, result_id: str, *, now: Any = None) -> dict[str, Any]:
    """``POST /changes/results/{id}/keep``: hide the warning; the counting
    goes on. Only while the warning shows. BLOCKING; raises :class:`Refused`."""
    from sqlalchemy import update

    rid = str(result_id or "")
    row = _get(engine, rid)
    if row.undone_at is not None:
        raise Refused("This change was undone, so there is nothing to keep.", 409)
    if row.kept_at is not None:
        return {"ok": True, "id": rid, "words": KEPT_WORDS}
    gone = ended_words(row) or _taken_back_now(engine, row, loads(row.undo_json))
    if gone:
        raise Refused(gone, 409, _home(row))
    if not warns(row):
        raise Refused("This result does not say the change may be making things worse, so there is nothing to "
                      "keep it from.", 409)
    at = M.naive(now) or utcnow()
    with session_scope(engine) as db:
        db.exec(
            update(ChangeResultRecord)  # type: ignore[call-overload]
            .where(ChangeResultRecord.id == rid, ChangeResultRecord.kept_at.is_(None))  # type: ignore[union-attr]
            .values(kept_at=at)
        )
        db.commit()
    return {"ok": True, "id": rid, "words": KEPT_WORDS}


__all__ = [
    "AGENT_GONE", "ALREADY_PUT_BACK", "CONFIRM_WAYS", "LESSON_GONE", "PREFERENCE_CHANGED", "PREFERENCE_GONE",
    "WAY_LESSON", "put_back", "reopen_put_back",
    "WAY_PREFERENCE", "ALREADY_REMOVED", "ALREADY_UNDONE", "CANNOT", "ENDS_OUT_OF_FORCE",
    "KEEP_LABEL", "KEEP_NOTE", "KEPT_WORDS", "NOT_WARNING", "NO_COPY_KEPT", "REPLACED", "Refused", "SKILL_GONE",
    "UNDO_FAILED", "UNDO_LABEL", "UNDO_NOTES", "UNDO_UNCONFIRMED", "WAYS", "WAY_ARCHIVE", "WAY_COACH", "WAY_HABIT",
    "WAY_JOURNAL", "WAY_NONE", "WAY_NOT_READ", "answers", "ended_words", "keep_accepted_change", "loads",
    "skill_gone", "taken_back", "undo_accepted_change", "warns", "way_of",
]
