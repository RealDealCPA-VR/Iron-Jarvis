"""THE RESULT OF A CHANGE YOU ACCEPTED (18-a, build-out plan R2.8, idea 18
"Proof that a change helped"; ``docs/next-leaps/05-it-improves-itself.md``).

Every change the owner accepts from Improvements gets a before and an after.
About a week later its result shows in plain numbers, under the waiting
suggestions ("Results of changes you accepted"): "Since you accepted this on
12 March, research finished 9 of 10 tasks without help. Before, it was 6 of
10." Until there is enough work on both sides it says "Not enough work yet:
3 of 5 tasks since you accepted this on 12 March."

THE KINDS (18-a): ``coach`` (an agent's instructions, accepted from the
coach), ``skill`` (a new skill, approved from its draft), ``skill_refine``
(an improved skill), ``habit`` (a working habit for a team member). 18-c
(``tests/test_next_leaps_18c_kinds.py``): ``lesson`` (a lesson for coding
sessions, its folder's coding tasks), ``preference`` (a kept preference,
the same correction again), ``tool`` (a tool that was made, its calls that
worked), ``extension`` (an extension added for an ask with no way to do it,
dated by its first use: the group's asks before and since), and the kinds
with nothing honest to count, ``tidy_up`` and ``self_fix`` (``not_measured``,
one sentence, never a number). A new kind adds a row to :data:`STORES` and
one to :data:`MEASURERS` or to ``metrics.NOT_MEASURED_WHY``.

THE RULES, each pinned in ``tests/test_next_leaps_18a_results.py``:

* ROWS ARE MADE BY READING THE STORES, never by a hook in each accept
  route: :func:`accepted_since` reads the accepted coach rows (their
  ``decided_at``), the approved skill drafts and the accepted working habits,
  ONE query per store that RAISES (the inbox's ``_pending`` rule). A store
  that cannot be read is NAMED (``unreadable``) and makes no row and touches
  none: never a result of zeros.
* WHEN: :func:`refresh` runs at the end of each night review pass
  (``improve/night_review``) and once a day in the daemon's daily tidy loop
  (``daemon/app._change_results_pass``) unless a count that READ EVERY
  RECORD ran in the last 24 hours (:func:`refreshed_within`). No model,
  nothing sent anywhere; bounded (:data:`MEASURED_MAX` changes, and per
  change :data:`RUNS_MAX` runs, :data:`EVENTS_MAX` answers,
  :data:`USES_MAX` skill uses: each change is read over its OWN days, so
  one busy agent's change never fills another's read).
* THE NUMBERS come from the records only (``improve/metrics``: the split,
  the counts, the fixed thresholds and the words). A change whose record
  cannot be read keeps what it had; a new one is ``waiting`` with no
  numbers. A result that settled (a day after its after side's last day) is
  not measured again.
* A RECORD THAT COULD NOT BE READ IS NAMED, after the count that met it:
  every count writes :class:`ChangeResultCheck` (:func:`last_check`), so
  ``GET /improvements`` names the kind (:func:`unreadable_labels`), a
  result waiting on it says so (:data:`NOT_READ_YET`, never "counts the
  work once a day" as if nothing were wrong), one with older numbers says
  when they were counted, and the daily pass counts again and reports it on
  its health row.
* SHOWN, NEVER ACTED ON. Nothing here undoes, removes or changes anything;
  a worse verdict changes nothing but its row (18-b offers the undo, and
  only the owner's press does it).
* 18-b: a row's way back (``undo_json``) is read from the record when the
  row is made (``undo_change.way_of``), a WORSE result reads
  "This change may be making things worse: …" with its two answers
  (``undo_change.answers``: Undo this change and Keep it, or "This one
  can't be undone here" and its own page), a kept one reads its numbers
  again and goes on being counted, an undone one says what the undo did and
  is not counted again. The night review's notice and phone line tell a
  worse result once (:func:`assign_worse`, :func:`worse_of_night`,
  :func:`mark_seen`). The undo itself is ``undo_change``'s, reached only
  through its route. A change no longer in force (taken back on its own
  screen or from Activity, or replaced by a later change you accepted:
  ``undo_change.ended_words`` stored, ``undo_change.taken_back`` live, read
  by :func:`page` and both night reads) never warns and is never told.
* :func:`page` is ``GET /improvements``'s ``results``: at most
  :data:`SHOWN`, newest first, of the changes accepted in the last
  :data:`LOOK_DAYS` days, each with its words built by code from the
  numbers.

Every function here is BLOCKING (SQLite): callers hop off the loop.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator
from urllib.parse import quote

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from . import metrics as M
from . import undo_change as UC
from .models import ChangeResultCheck, ChangeResultRecord

log = logging.getLogger(__name__)

#: The part of Improvements, and its name wherever it cannot be read.
LABEL = "Results of changes you accepted"
OPEN_LABEL = "Open where it lives"
#: A change accepted this many days ago or less gets a row, and is shown.
LOOK_DAYS = 60
#: Changes measured in one refresh at most (the newest).
MEASURED_MAX = 60
#: Results shown at most.
SHOWN = 30
#: One read of agent runs, and of their answered questions, at most: past
#: that the read says nothing rather than a part of the truth.
RUNS_MAX = 5000
EVENTS_MAX = 50_000
USES_MAX = 20_000
#: Ids in one ``IN (...)``.
ID_CHUNK = 500
TITLE_CHARS = 200

KIND_COACH, KIND_SKILL, KIND_REFINE, KIND_HABIT = M.KIND_COACH, M.KIND_SKILL, M.KIND_REFINE, M.KIND_HABIT
# 18-c: every other kind.
KIND_LESSON, KIND_PREFERENCE, KIND_TOOL = M.KIND_LESSON, M.KIND_PREFERENCE, M.KIND_TOOL
KIND_EXTENSION, KIND_SELF_FIX, KIND_TIDY_UP = M.KIND_EXTENSION, M.KIND_SELF_FIX, M.KIND_TIDY_UP
KINDS = (KIND_COACH, KIND_SKILL, KIND_REFINE, KIND_HABIT, KIND_LESSON, KIND_PREFERENCE, KIND_TOOL, KIND_EXTENSION,
         KIND_SELF_FIX, KIND_TIDY_UP)
#: What each kind counts ("" for a kind with nothing honest to count).
METRIC = {KIND_COACH: M.HANDS_OFF, KIND_SKILL: M.ENDED_WELL, KIND_REFINE: M.ENDED_WELL, KIND_HABIT: M.TEAM_RECORD,
          KIND_LESSON: M.HANDS_OFF, KIND_PREFERENCE: M.CORRECTIONS, KIND_TOOL: M.CALLS_WORKED,
          KIND_EXTENSION: M.MISSES, KIND_SELF_FIX: "", KIND_TIDY_UP: ""}
#: 18-c: one read of coding sessions or chats, of a tool's calls, at most
#: (past that the read says nothing rather than a part of the truth), and
#: the groups of misses with an extension read for one count. The chats and
#: coding sessions are listed by id (and set-up) first; their conversations
#: are read :data:`CHAT_PAGE` at a time and only what is counted is kept.
THREADS_MAX = 5000
CHAT_PAGE = 100
CALLS_MAX = 20_000
GROUPS_MAX = 500


class Truncated(RuntimeError):
    """A read hit its bound: the numbers would be a part of the truth."""


@dataclass(frozen=True)
class Change:
    """One change the owner accepted. ``ref``: the suggestion's own id;
    ``key``: the store's own row (a habit's ``TeamNote`` id); ``target``: the
    roster name, the skill's name, the member's name; ``until``: when the
    next accepted change of the same thing landed; ``removed_at``: a habit
    taken back."""

    kind: str
    ref: str
    target: str
    accepted_at: datetime
    about: str = ""
    key: str = ""
    until: "datetime | None" = None
    removed_at: "datetime | None" = None

    @property
    def id(self) -> str:
        return f"{self.kind}:{self.ref}"


class Accepted(list):
    """The changes found, newest first; ``unreadable`` names the kinds whose
    store could not be read (no change of theirs is in the list)."""

    unreadable: tuple[str, ...] = ()


# --------------------------------------------------------------------------- #
# the stores (each ONE query that RAISES)
# --------------------------------------------------------------------------- #
def _coach_changes(engine: Any, since: datetime) -> list[Change]:
    from ..coach.models import ACCEPTED, KIND_TEAM_NOTE, CoachProposalRecord as R

    with session_scope(engine) as db:
        rows = db.exec(
            select(R.id, R.agent, R.decided_at)
            .where(R.status == ACCEPTED, R.kind != KIND_TEAM_NOTE)
            .where(R.decided_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for rid, agent, decided in rows:
        at = M.naive(decided)
        if at is not None and agent:
            out.append(Change(KIND_COACH, str(rid), str(agent), at))
    return out


def _skill_changes(engine: Any, since: datetime) -> list[Change]:
    from ..skills.learning_models import SkillProposalRecord as P

    with session_scope(engine) as db:
        rows = db.exec(
            select(P.id, P.kind, P.skill_name, P.decided_at)
            .where(P.status == "approved")
            .where(P.decided_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for pid, kind, name, decided in rows:
        at = M.naive(decided)
        if at is not None and name:
            out.append(Change(KIND_REFINE if str(kind) == "refine" else KIND_SKILL, str(pid), str(name), at))
    return out


def _habit_changes(engine: Any, since: datetime) -> list[Change]:
    from ..agents.team_notes import TeamNote as T

    with session_scope(engine) as db:
        rows = db.exec(
            select(T.id, T.member, T.text, T.proposal_id, T.accepted_at, T.removed_at)
            .where(T.accepted_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for nid, member, text, proposal, accepted, removed in rows:
        at = M.naive(accepted)
        if at is not None and member:
            out.append(Change(KIND_HABIT, str(proposal or nid), str(member), at, about=" ".join(str(text or "").split()),
                              key=str(nid), removed_at=M.naive(removed)))
    return out


def _lesson_changes(engine: Any, since: datetime) -> list[Change]:
    """18-c: a lesson for coding sessions the owner accepted (the
    experience library's ``lesson`` rows, ``decided_at``); ``target`` its
    folder, ``key`` the folder's key (``harness.sessions.folder_key``)."""
    from ..harness.library_models import ACCEPTED as LIB_ACCEPTED
    from ..harness.library_models import KIND_LESSON as LIB_LESSON
    from ..harness.library_models import HarnessLibraryRecord as H

    with session_scope(engine) as db:
        rows = db.exec(
            select(H.id, H.folder, H.folder_key, H.text, H.decided_at)
            .where(H.kind == LIB_LESSON, H.status == LIB_ACCEPTED)
            .where(H.decided_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for lid, folder, key, text, decided in rows:
        at = M.naive(decided)
        if at is not None and key:
            out.append(Change(KIND_LESSON, str(lid), str(folder or key), at, about=" ".join(str(text or "").split()),
                              key=str(key)))
    return out


def _preference_changes(engine: Any, since: datetime) -> list[Change]:
    """18-c: a preference the owner KEPT from a suggestion (``origin``
    noticed: a correction said again, ``decided_at``); ``key`` its
    signature, the one the preference noticer matches a correction by."""
    from ..learning.models import STATUS_CONFIRMED
    from ..learning.models import LessonRecord as L

    with session_scope(engine) as db:
        rows = db.exec(
            select(L.id, L.text, L.signature, L.decided_at)
            .where(L.status == STATUS_CONFIRMED, L.origin == "noticed")
            .where(L.decided_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for pid, text, sig, decided in rows:
        at = M.naive(decided)
        words = " ".join(str(text or "").split())
        if at is not None and sig and words:
            out.append(Change(KIND_PREFERENCE, str(pid), words, at, about=words, key=str(sig)))
    return out


def _tool_changes(engine: Any, since: datetime) -> list[Change]:
    """18-c: a tool that was made (``DynamicToolRecord``, its
    ``created_at``); ``target`` its name, the name its calls are kept by."""
    from ..core.models import DynamicToolRecord as D

    with session_scope(engine) as db:
        rows = db.exec(
            select(D.id, D.name, D.description, D.created_at).where(D.created_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for tid, name, about, created in rows:
        at = M.naive(created)
        if at is not None and name:
            out.append(Change(KIND_TOOL, str(tid), str(name), at, about=" ".join(str(about or "").split())))
    return out


#: An extension's tools are kept in the ledger as ``mcp__<its name>__<tool>``
#: (``mcp/tools.MCPRemoteTool``); a Directory extension runs under its id or
#: under the name of the pack it comes in (its ``tools_id``).
_EXT_PREFIX = "mcp__"


def _extension_names() -> dict[str, tuple[str, ...]]:
    """``{Directory id: the server names its tools are kept under}``: its id
    and its ``tools_id`` (``connectors/service.PACK_ALIASES``), as
    ``capability_search.extensions.connected_apps`` reads a connected one.
    Only an extension that runs its own tools (``connect_via`` mcp): a
    sign-in or key service has no such tools, so it is never dated here (the
    Handbook says it is not counted)."""
    from ..capability_search.extensions import directory_rows

    out: dict[str, tuple[str, ...]] = {}
    for row in directory_rows():
        if getattr(row, "connect_via", "") != "mcp":
            out[row.id] = ()
            continue
        alias = str(getattr(row, "tools_id", "") or "")
        out[row.id] = (row.id, alias) if alias and alias != row.id else (row.id,)
    return out


def _extension_changes(engine: Any, since: datetime) -> list[Change]:
    """18-c: an extension added for something the owner asked for and Iron
    Jarvis had no way to do (20-b: a group of misses names the Directory
    extensions that can do it, ``MissGroup.extensions_json``). No record
    keeps when an extension was ADDED, so the change is dated by the first
    time Iron Jarvis USED one of its tools (the ledger), only when that came
    after the group's first miss: an extension in use before the asks began
    was not added for them. ``ref`` the group, ``target`` the extension's
    name, ``key`` its id. Two reads: the groups, then each extension's first
    call."""
    from sqlalchemy import func

    from ..capability_search.misses import _read_extensions
    from ..capability_search.miss_models import MissGroup as G
    from ..core.models import ToolInvocation as T

    with session_scope(engine) as db:
        groups = db.exec(
            select(G.id, G.title, G.extensions_json, G.first_at)
            .where(G.extensions_json != "[]")
            .order_by(G.last_at.desc()).limit(GROUPS_MAX)  # type: ignore[attr-defined]
        ).all()
        if not groups:
            return []
        firsts = db.exec(
            select(T.tool, func.min(T.created_at))
            .where(T.tool.like(_EXT_PREFIX.replace("_", "\\_") + "%", escape="\\"))  # type: ignore[attr-defined]
            .where(T.undo_of.is_(None))  # type: ignore[union-attr]
            .group_by(T.tool)
        ).all()
    first_of: dict[str, datetime] = {}
    for tool, at in firsts:
        when = M.naive(at)
        parts = str(tool or "").split("__")
        if when is None or len(parts) < 3 or not parts[1]:
            continue
        if parts[1] not in first_of or when < first_of[parts[1]]:
            first_of[parts[1]] = when
    names = _extension_names()
    out = []
    for gid, title, raw, began in groups:
        start = M.naive(began)
        best: "tuple[datetime, dict[str, str]] | None" = None
        for ext in _read_extensions(raw):
            # Its id, or the name its pack runs under (``tools_id``,
            # ``connectors/service.PACK_ALIASES``): the first use of either.
            seen = [first_of[n] for n in names.get(ext["id"], (ext["id"],)) if n in first_of]
            used = min(seen) if seen else None
            if used is None or start is None or used < start or used < since:
                continue
            if best is None or used < best[0]:
                best = (used, ext)
        if best is not None:
            out.append(Change(KIND_EXTENSION, str(gid), best[1]["name"], best[0],
                              about=" ".join(str(title or "").split()), key=best[1]["id"]))
    return out


def _tidy_up_changes(engine: Any, since: datetime) -> list[Change]:
    """18-c: a memory tidy-up the owner approved (``MemoryProposalRecord``).
    Not measured: it changes notes, not how work goes."""
    from ..memory.proposals import MemoryProposalRecord as P

    with session_scope(engine) as db:
        rows = db.exec(
            select(P.id, P.rationale, P.suggested_action, P.decided_at)
            .where(P.status == "approved")
            .where(P.decided_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for pid, why, action, decided in rows:
        at = M.naive(decided)
        if at is not None:
            about = " ".join(str(action or why or "").split())
            out.append(Change(KIND_TIDY_UP, str(pid), "memory", at, about=about))
    return out


#: 21-b: a fix to Iron Jarvis the owner kept, with its commit.
SELF_FIX_KEPT = "kept"


def _self_fix_changes(engine: Any, since: datetime) -> list[Change]:
    """18-c: a fix to Iron Jarvis itself the owner kept (``selffix`` rows
    with a commit, 21-b). 21-c counts it once a version that contains it has
    started here (:func:`_measure_self_fixes`)."""
    from .models import SelfFixRecord as F

    with session_scope(engine) as db:
        rows = db.exec(
            select(F.id, F.title, F.decided_at)
            .where(F.status == SELF_FIX_KEPT, F.commit_sha != "")
            .where(F.decided_at >= since)  # type: ignore[operator]
        ).all()
    out = []
    for fid, title, decided in rows:
        at = M.naive(decided)
        if at is not None:
            words = " ".join(str(title or "").split())
            out.append(Change(KIND_SELF_FIX, str(fid), words or "Iron Jarvis", at, about=words))
    return out


#: ``(the kinds a store answers for, its reader)``.
STORES: tuple[tuple[tuple[str, ...], Callable[[Any, datetime], list[Change]]], ...] = (
    ((KIND_COACH,), _coach_changes),
    ((KIND_SKILL, KIND_REFINE), _skill_changes),
    ((KIND_HABIT,), _habit_changes),
    ((KIND_LESSON,), _lesson_changes),
    ((KIND_PREFERENCE,), _preference_changes),
    ((KIND_TOOL,), _tool_changes),
    ((KIND_EXTENSION,), _extension_changes),
    ((KIND_TIDY_UP,), _tidy_up_changes),
    ((KIND_SELF_FIX,), _self_fix_changes),
)

#: The kinds whose NEXT accepted change ends the after side of the one
#: before it (the same agent's instructions, the same skill).
_SAME_THING = {KIND_COACH: "coach", KIND_SKILL: "skill", KIND_REFINE: "skill"}


def _with_next(changes: list[Change]) -> list[Change]:
    """Each change with ``until``: the next accepted change of the same thing
    (a later coach change for the same agent, a later refine of the same
    skill)."""
    by_thing: dict[tuple[str, str], list[Change]] = {}
    for c in changes:
        family = _SAME_THING.get(c.kind)
        if family:
            by_thing.setdefault((family, c.target), []).append(c)
    nxt: dict[str, datetime] = {}
    for group in by_thing.values():
        group.sort(key=lambda c: c.accepted_at)
        for earlier, later in zip(group, group[1:]):
            nxt[earlier.id] = later.accepted_at
    return [
        Change(c.kind, c.ref, c.target, c.accepted_at, c.about, c.key, nxt.get(c.id), c.removed_at)
        for c in changes
    ]


def accepted_since(engine: Any, since: Any) -> Accepted:
    """Every change accepted at or after ``since``, newest first. A store
    that cannot be read is named in ``unreadable`` and adds nothing.
    BLOCKING; never raises."""
    floor = M.naive(since) or datetime(1970, 1, 1)
    found: list[Change] = []
    unreadable: list[str] = []
    for kinds, reader in STORES:
        try:
            found += reader(engine, floor)
        except Exception:  # noqa: BLE001 — one store never hides the others
            log.warning("change results: %s could not be read", "/".join(kinds), exc_info=True)
            unreadable += list(kinds)
    got = Accepted(sorted(_with_next(found), key=lambda c: (c.accepted_at, c.id), reverse=True))
    got.unreadable = tuple(unreadable)
    return got


# --------------------------------------------------------------------------- #
# the tasks on both sides (each measurer RAISES on a failed or cut-off read)
# --------------------------------------------------------------------------- #
def _chunks(ids: list[str]) -> list[list[str]]:
    return [ids[i:i + ID_CHUNK] for i in range(0, len(ids), ID_CHUNK)]


def _window(changes: list[Change]) -> tuple[datetime, datetime]:
    lo = min(c.accepted_at for c in changes) - timedelta(days=M.BEFORE_DAYS)
    hi = max(M.after_end(c.accepted_at, c.until)[0] for c in changes)
    return lo, hi


def _answered(db: Any, ids: list[str], since: datetime) -> dict[str, list[dict[str, Any]]]:
    """``{session id: [answered ask payloads]}``: the cards and questions the
    PERSON answered during those runs (``interrupt.answered`` with the app or
    the phone as its actor, ``eval.autonomy.PERSON_ACTORS``: the only answers
    ``autonomy.helped`` counts), by the run's own id in the payload. A call
    Auto or a grant let through is never read, so a run on Auto with many
    calls cannot fill the bound with answers that are no help."""
    from sqlalchemy import case, func

    from ..core.models import EventRecord as E
    from ..eval.autonomy import PERSON_ACTORS

    valid = func.json_valid(E.payload_json) == 1
    sid = case((valid, func.json_extract(E.payload_json, "$.session_id")), else_=None)
    actor = case((valid, func.json_extract(E.payload_json, "$.actor")), else_=None)
    out: dict[str, list[dict[str, Any]]] = {}
    seen = 0
    for chunk in _chunks(ids):
        rows = db.exec(
            select(E.payload_json)
            .where(E.type == "interrupt.answered")
            .where(E.created_at >= since)  # type: ignore[operator]
            .where(sid.in_(chunk))
            .where(actor.in_(PERSON_ACTORS))
            .limit(EVENTS_MAX + 1)
        ).all()
        seen += len(rows)
        if seen > EVENTS_MAX:
            raise Truncated("too many answered questions to read")
        for raw in rows:
            try:
                p = json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(p, dict) and p.get("session_id"):
                if str(p.get("surface") or "") == "bench" or str(p.get("actor") or "") == "bench":
                    continue
                out.setdefault(str(p["session_id"]), []).append(p)
    return out


def coach_outcomes(engine: Any, targets: list[str], since: datetime, until: datetime) -> dict[str, list[M.Outcome]]:
    """``{roster name: [Outcome]}``: each FINISHED run of those agents that
    started in ``[since, until)``, as ``eval.autonomy`` counts an agent run
    (``agent_tasks(every_run=True)``: a Continue follow-up is a nudge on the
    run it continues), good = ended well with no help (``autonomy.helped``).
    RAISES on a failed read, and when a read hit its bound."""
    from ..core.models import Session, SessionStatus
    from ..eval import autonomy as A

    with session_scope(engine) as db:
        rows = db.exec(
            select(Session.id, Session.agent_name, Session.origin, Session.task, Session.outcome,
                   Session.created_at, Session.options_json)
            .where(Session.agent_name.in_(targets))  # type: ignore[attr-defined]
            .where(Session.created_at >= since, Session.created_at < until)  # type: ignore[operator]
            .where(Session.status.notin_([SessionStatus.ACTIVE, SessionStatus.QUEUED]))  # type: ignore[attr-defined]
            .order_by(Session.created_at)  # type: ignore[arg-type]
            .limit(RUNS_MAX + 1)
        ).all()
        if len(rows) > RUNS_MAX:
            raise Truncated("too many agent runs to read")
        answered = _answered(db, [str(r[0]) for r in rows], since)
    by_agent: dict[str, list[dict[str, Any]]] = {}
    started: dict[str, "datetime | None"] = {}
    for sid, agent, origin, task, outcome, created, options in rows:
        by_agent.setdefault(str(agent), []).append({
            "id": str(sid), "origin": origin, "task": task, "outcome": outcome, "created_at": created,
            "options_json": options,
        })
        started[str(sid)] = M.naive(created)
    out: dict[str, list[M.Outcome]] = {}
    for agent, runs in by_agent.items():
        tasks, by_session = A.agent_tasks(runs, every_run=True)
        for sid, asks in answered.items():
            task = by_session.get(sid)
            if task is not None:
                task.answered.extend(asks)
        # A task starts when its FIRST run did (``Task.key`` is that run's
        # id): the stored time itself, never a float's round trip.
        out[agent] = [
            M.Outcome(start, bool(t.success) and not A.helped(t))
            for t in tasks
            if (start := started.get(t.key)) is not None
        ]
    return out


def skill_outcomes(engine: Any, names: list[str], since: datetime, until: datetime) -> dict[str, list[M.Outcome]]:
    """``{skill name: [Outcome]}``: each task that loaded the skill
    (``SkillUseRecord``) and started in ``[since, until)`` (the run's own
    start; the use's record when the run is gone), good = it ended well by
    the skill learner's own record (``OutcomeRecord.success``, else the
    run's status: ``SkillLearningEngine._session_outcome``). RAISES on a
    failed read, and when a read hit its bound."""
    from sqlalchemy import func

    from ..core.models import Session, SessionStatus
    from ..improvement.models import OutcomeRecord as O
    from ..skills.learning_models import SkillUseRecord as U

    began = func.coalesce(Session.created_at, U.created_at)
    with session_scope(engine) as db:
        uses = db.exec(
            select(U.skill_name, U.session_id, began, Session.status)
            .select_from(U)
            .outerjoin(Session, Session.id == U.session_id)
            .where(U.skill_name.in_(names))  # type: ignore[attr-defined]
            .where(began >= since, began < until)
            .limit(USES_MAX + 1)
        ).all()
        if len(uses) > USES_MAX:
            raise Truncated("too many skill uses to read")
        ok: dict[str, bool] = {}
        for chunk in _chunks(sorted({str(u[1]) for u in uses})):
            for sid, success in db.exec(
                select(O.session_id, O.success).where(O.session_id.in_(chunk))  # type: ignore[attr-defined]
                .order_by(O.created_at)  # type: ignore[arg-type]
            ).all():
                ok.setdefault(str(sid), bool(success))
    out: dict[str, list[M.Outcome]] = {}
    for name, sid, at, status in uses:
        start = M.naive(at)
        if start is None:
            continue
        done = getattr(status, "value", status)
        good = ok[str(sid)] if str(sid) in ok else str(done or "") == SessionStatus.COMPLETED.value
        out.setdefault(str(name), []).append(M.Outcome(start, good))
    return out


def _each(changes: list[Change], read: Callable[[Change], M.Counted], what: str) -> dict[str, M.Counted]:
    """``{change id: Counted}``, each change read over its OWN days (30
    before its accept to the end of its after side): one agent scheduled
    every few minutes, or two changes weeks apart, never make one read too
    big for every change at once. A change whose read fails or hits its
    bound is left out (``refresh`` names it), and the others are still
    counted."""
    out: dict[str, M.Counted] = {}
    failed = 0
    for c in changes:
        try:
            out[c.id] = read(c)
        except Exception:  # noqa: BLE001 — one change never hides the others; no zeros
            failed += 1
            log.warning("change results: the record of %s could not be read", what,
                        exc_info=failed == 1)
    return out


def _measure_coach(engine: Any, changes: list[Change], now: datetime) -> dict[str, M.Counted]:
    def read(c: Change) -> M.Counted:
        lo, hi = _window([c])
        tasks = coach_outcomes(engine, [c.target], lo, hi)
        return M.count_coach(tasks.get(c.target, []), c.accepted_at, until=c.until)

    return _each(changes, read, "an agent's work")


def _measure_skills(engine: Any, changes: list[Change], now: datetime) -> dict[str, M.Counted]:
    count = {KIND_SKILL: M.count_skill, KIND_REFINE: M.count_refine}

    def read(c: Change) -> M.Counted:
        lo, hi = _window([c])
        tasks = skill_outcomes(engine, [c.target], lo, hi)
        return count[c.kind](tasks.get(c.target, []), c.accepted_at, until=c.until)

    return _each(changes, read, "a skill's uses")


class _Note:
    """What ``team_measure.measures_for`` reads of a ``TeamNote``."""

    def __init__(self, c: Change) -> None:
        self.id, self.member, self.text = c.key, c.target, c.about
        self.accepted_at, self.removed_at = c.accepted_at, c.removed_at


def _measure_habits(engine: Any, changes: list[Change], now: datetime) -> dict[str, M.Counted]:
    """A habit whose measure cannot be read is left out (no numbers):
    ``team_measure`` answers nothing for it rather than zeros."""
    from ..agents import team_measure

    got = team_measure.measures_for(engine, [_Note(c) for c in changes], now=now)
    out: dict[str, M.Counted] = {}
    for c in changes:
        m = got.get(c.key)
        if m is not None:
            out[c.id] = M.habit_sides(m.view(), c.accepted_at, removed_at=c.removed_at, now=now)
    return out


# --------------------------------------------------------------------------- #
# 18-c: coding lessons, kept preferences, made tools, added extensions
# --------------------------------------------------------------------------- #
def _when(start: Any) -> "datetime | None":
    """A task's start (``eval.autonomy`` epoch seconds) as a naive UTC
    stamp; None when it is not known."""
    if not isinstance(start, (int, float)) or isinstance(start, bool) or not 0 < start < 1e11:
        return None
    return datetime.fromtimestamp(float(start), tz=timezone.utc).replace(tzinfo=None)


class _Setup:
    """What ``harness.sessions.checkout_of`` reads of a coding session."""

    def __init__(self, setup_json: Any) -> None:
        self.setup_json = setup_json


def _bare_sql(col: Any) -> Any:
    """``eval.autonomy._bare_thread`` in SQL: no ``build:`` prefix, no
    attempt's ``~try<n>`` (``harness/attempts.attempt_sid``). The result is
    checked again in Python by ``_bare_thread`` itself."""
    from sqlalchemy import case, func

    t1 = case((func.substr(col, 1, 6) == "build:", func.substr(col, 7)), else_=col)
    cut = func.instr(t1, "~try")
    return case((cut > 0, func.substr(t1, 1, cut - 1)), else_=t1)


def _helpers_of(db: Any, ids: list[str]) -> dict[str, str]:
    """``{helper run's session id: its coding session}``: the runs a coding
    session started as helpers (origin ``harness/helpers.HELPER_ORIGIN``,
    ``options.build_session`` naming the session, either spelling), whose
    asks ``eval.autonomy`` counts as that session's. RAISES when the read hit
    its bound."""
    from sqlalchemy import case, func

    from ..core.models import Session as S
    from ..eval.autonomy import _bare_thread
    from ..harness.helpers import BUILD_SESSION_OPTION, HELPER_ORIGIN

    valid = func.json_valid(S.options_json) == 1
    build = _bare_sql(case((valid, func.json_extract(S.options_json, f"$.{BUILD_SESSION_OPTION}")), else_=None))
    wanted = set(ids)
    out: dict[str, str] = {}
    for chunk in _chunks(ids):
        rows = db.exec(
            select(S.id, S.options_json).where(S.origin == HELPER_ORIGIN).where(build.in_(chunk))
            .limit(EVENTS_MAX + 1)
        ).all()
        if len(out) + len(rows) > EVENTS_MAX:
            raise Truncated("too many helper runs to read")
        for sid, raw in rows:
            bare = _bare_thread(_loads(raw).get(BUILD_SESSION_OPTION))
            if bare in wanted:
                out[str(sid)] = bare
    return out


def _answered_in_threads(db: Any, ids: list[str], since: datetime) -> dict[str, list[dict[str, Any]]]:
    """``{coding session id: [answered ask payloads]}``: the cards and
    questions the PERSON answered in those coding sessions
    (``interrupt.answered``, an actor in ``eval.autonomy.PERSON_ACTORS``),
    placed where ``eval.autonomy`` places an ask (its WHERE AN ASK BELONGS
    rule): its ``thread_id`` read bare (``<id>``, ``build:<id>``, an
    attempt's ``build:<id>~try<n>``); with no thread, its tool session read
    the same way, else the coding session of the HELPER run that asked
    (``options.build_session``). RAISES when a read hit its bound."""
    from sqlalchemy import case, func, or_

    from ..core.models import EventRecord as E
    from ..eval.autonomy import PERSON_ACTORS, _bare_thread

    valid = func.json_valid(E.payload_json) == 1
    thread = case((valid, func.json_extract(E.payload_json, "$.thread_id")), else_=None)
    sid = case((valid, func.json_extract(E.payload_json, "$.session_id")), else_=None)
    actor = case((valid, func.json_extract(E.payload_json, "$.actor")), else_=None)
    wanted = set(ids)
    helpers = _helpers_of(db, ids)
    out: dict[str, list[dict[str, Any]]] = {}
    taken: set[str] = set()
    seen = 0
    # The sessions' own asks (any spelling), then their helpers' asks.
    reads = [(_bare_sql(thread).in_(c), _bare_sql(sid).in_(c)) for c in _chunks(ids)]
    reads += [(sid.in_(c),) for c in _chunks(sorted(helpers))]
    for where in reads:
        rows = db.exec(
            select(E.id, E.payload_json, E.created_at)
            .where(E.type == "interrupt.answered")
            .where(E.created_at >= since)  # type: ignore[operator]
            .where(or_(*where))
            .where(actor.in_(PERSON_ACTORS))
            .limit(EVENTS_MAX + 1)
        ).all()
        seen += len(rows)
        if seen > EVENTS_MAX:
            raise Truncated("too many answered questions to read")
        for eid, raw, created in rows:
            if str(eid) in taken:
                continue
            try:
                p = json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            if not isinstance(p, dict):
                continue
            th = _bare_thread(p.get("thread_id"))
            if not th:
                own = _bare_thread(p.get("session_id"))
                th = own if own in wanted else helpers.get(str(p.get("session_id") or ""), "")
            if th in wanted:
                taken.add(str(eid))
                out.setdefault(th, []).append({**p, "_created": created})
    return out


def lesson_outcomes(engine: Any, key: str, since: datetime, until: datetime) -> list[M.Outcome]:
    """18-c: the coding tasks of the coding sessions in the folder ``key``
    (``harness.sessions.folder_key`` of the folder the session belongs to,
    ``checkout_of``), as ``eval.autonomy`` splits a coding session into
    tasks (surface ``build``), good = it ended well (``reply_succeeded``)
    and the person did not have to help (``autonomy.helped``: no nudge, no
    retry, no Continue press, no note typed while it worked, no card or
    question they answered). RAISES on a failed read, and when a read hit
    its bound."""
    from ..core.models import ChatThreadRecord as T
    from ..eval import autonomy as A
    from ..harness.sessions import BUILD_SURFACE, checkout_of, folder_key

    with session_scope(engine) as db:
        heads = db.exec(
            select(T.id, T.setup_json)
            .where(T.surface == BUILD_SURFACE)
            .where(T.updated_at >= since, T.created_at < until)  # type: ignore[operator]
            .limit(THREADS_MAX + 1)
        ).all()
        if len(heads) > THREADS_MAX:
            raise Truncated("too many coding sessions to read")
        ids = [str(tid) for tid, setup in heads if folder_key(checkout_of(_Setup(setup))) == key]
        answered = _answered_in_threads(db, ids, since) if ids else {}
    out: list[M.Outcome] = []
    for tid, msgs, created in _conversations(engine, ids):
        tasks = A.split_conversation(msgs, surface="build", key=str(tid), fallback_at=A._epoch(created))  # noqa: SLF001
        for p in answered.get(str(tid), []):
            at = A._epoch(p.get("at")) or A._epoch(p.get("_created"))  # noqa: SLF001
            task = A._task_at(tasks, at) if at is not None else None  # noqa: SLF001
            if task is not None:
                task.answered.append(p)
        for t in tasks:
            when = _when(t.start)
            if when is not None and t.whole:
                out.append(M.Outcome(when, bool(t.success) and not A.helped(t)))
    return out


def _conversations(engine: Any, ids: list[str]) -> Iterator[tuple[str, list[Any], Any]]:
    """``(id, messages, created_at)`` of those chats, :data:`CHAT_PAGE` at a
    time (one page of conversations in memory at once). A conversation that
    cannot be read as a list is skipped. RAISES on a failed read."""
    from ..core.models import ChatThreadRecord as T

    for i in range(0, len(ids), CHAT_PAGE):
        with session_scope(engine) as db:
            rows = db.exec(
                select(T.id, T.messages_json, T.created_at)
                .where(T.id.in_(ids[i:i + CHAT_PAGE]))  # type: ignore[attr-defined]
            ).all()
        for tid, blob, created in rows:
            try:
                msgs = json.loads(blob or "[]")
            except (TypeError, ValueError):
                continue
            if isinstance(msgs, list):
                yield str(tid), msgs, created


def chat_work(engine: Any, since: datetime, until: datetime) -> list[tuple[list[Any], list[tuple[str, Any]]]]:
    """18-c: the owner's chats (chat and phone, never a coding session:
    ``chat_surface_only``) touched in ``[since, until)``: per chat, its
    tasks as ``eval.autonomy`` splits them, and its OWN typed lines
    ``(words, when)`` (``when`` None when the line has no time). RAISES on a
    failed read, and when the read hit its bound."""
    from ..core.models import ChatThreadRecord as T
    from ..core.models import chat_surface_only
    from ..eval import autonomy as A

    with session_scope(engine) as db:
        ids = db.exec(
            select(T.id)
            .where(chat_surface_only(T.surface))
            .where(T.updated_at >= since, T.created_at < until)  # type: ignore[operator]
            .limit(THREADS_MAX + 1)
        ).all()
    if len(ids) > THREADS_MAX:
        raise Truncated("too many chats to read")
    out: list[tuple[list[Any], list[tuple[str, Any]]]] = []
    for tid, msgs, created in _conversations(engine, [str(i) for i in ids]):
        tasks = A.split_conversation(msgs, surface="chat", key=str(tid), fallback_at=A._epoch(created))  # noqa: SLF001
        said = [(" ".join(str(m.get("content") or "").split()), M.naive(m.get("at")))
                for m in msgs if isinstance(m, dict) and m.get("role") == "user" and not m.get("steer")]
        out.append((tasks, said))
    return out


def _task_outcomes(tasks: list[Any], hits: list[datetime]) -> list[M.Outcome]:
    """Each task with a start, good = none of ``hits`` fell inside it."""
    stamps = [h.replace(tzinfo=timezone.utc).timestamp() for h in hits]
    out: list[M.Outcome] = []
    for t in tasks:
        when = _when(t.start)
        if when is not None and t.whole:
            out.append(M.Outcome(when, not any(t.start <= h < t.end for h in stamps)))
    return out


def preference_outcomes(engine: Any, sig: str, since: datetime,
                        until: datetime) -> tuple[list[M.Outcome], list[datetime]]:
    """18-c: ``(tasks, corrections)``: the owner's chat tasks in ``[since,
    until)`` (good = the same correction was not made in it) and when the
    SAME correction was made again: a line of theirs the preference noticer
    itself would count (``learning.preferences._matches``: a correction, by
    its evidence signature). RAISES on a failed read."""
    from ..learning.preferences import _matches

    tasks: list[M.Outcome] = []
    hits: list[datetime] = []
    for conv_tasks, said in chat_work(engine, since, until):
        mine = [at for words, at in said if at is not None and _matches(words, sig)]
        hits += mine
        tasks += _task_outcomes(conv_tasks, mine)
    return tasks, hits


def extension_outcomes(engine: Any, group_id: str, since: datetime,
                       until: datetime) -> tuple[list[M.Outcome], list[datetime]]:
    """18-c: ``(tasks, misses)``: the owner's chat tasks in ``[since,
    until)`` (the work) and when the group's own misses were kept (an ask
    for that thing with no way to do it, ``CapabilityMiss``). RAISES on a
    failed read, and when a read hit its bound."""
    from ..capability_search.miss_models import CapabilityMiss as X

    tasks: list[M.Outcome] = []
    for conv_tasks, _said in chat_work(engine, since, until):
        tasks += _task_outcomes(conv_tasks, [])
    with session_scope(engine) as db:
        rows = db.exec(
            select(X.created_at).where(X.group_id == str(group_id))
            .where(X.created_at >= since, X.created_at < until)  # type: ignore[operator]
            .limit(USES_MAX + 1)
        ).all()
    if len(rows) > USES_MAX:
        raise Truncated("too many misses to read")
    return tasks, [at for at in (M.naive(r) for r in rows) if at is not None]


def tool_outcomes(engine: Any, name: str, since: datetime, until: datetime) -> list[M.Outcome]:
    """18-c: each call of the tool ``name`` in ``[since, until)`` (the
    ledger, an undo never counted), good = it worked (``ok``). RAISES on a
    failed read, and when the read hit its bound."""
    from ..core.models import ToolInvocation as T

    with session_scope(engine) as db:
        rows = db.exec(
            select(T.created_at, T.ok).where(T.tool == str(name))
            .where(T.created_at >= since, T.created_at < until)  # type: ignore[operator]
            .where(T.undo_of.is_(None))  # type: ignore[union-attr]
            .limit(CALLS_MAX + 1)
        ).all()
    if len(rows) > CALLS_MAX:
        raise Truncated("too many calls to read")
    return [M.Outcome(at, bool(ok)) for at, ok in ((M.naive(a), o) for a, o in rows) if at is not None]


def _count_window(c: Change) -> tuple[datetime, datetime]:
    """The two equal stretches of days a count kind reads."""
    return c.accepted_at - timedelta(days=M.AFTER_DAYS), M.after_end(c.accepted_at, c.until)[0]


def _measure_lessons(engine: Any, changes: list[Change], now: datetime) -> dict[str, M.Counted]:
    def read(c: Change) -> M.Counted:
        lo, hi = _window([c])
        return M.count_lesson(lesson_outcomes(engine, c.key, lo, hi), c.accepted_at, until=c.until)

    return _each(changes, read, "coding sessions")


def _measure_preferences(engine: Any, changes: list[Change], now: datetime) -> dict[str, M.Counted]:
    def read(c: Change) -> M.Counted:
        tasks, hits = preference_outcomes(engine, c.key, *_count_window(c))
        return M.count_times(tasks, hits, c.accepted_at, until=c.until)

    return _each(changes, read, "chats")


def _measure_extensions(engine: Any, changes: list[Change], now: datetime) -> dict[str, M.Counted]:
    def read(c: Change) -> M.Counted:
        tasks, misses = extension_outcomes(engine, c.ref, *_count_window(c))
        return M.count_times(tasks, misses, c.accepted_at, until=c.until, graded=False)

    return _each(changes, read, "asks with no way to do them")


def _measure_tools(engine: Any, changes: list[Change], now: datetime) -> dict[str, M.Counted]:
    def read(c: Change) -> M.Counted:
        hi = M.after_end(c.accepted_at, c.until)[0]
        return M.count_tool(tool_outcomes(engine, c.target, c.accepted_at, hi), c.accepted_at, until=c.until)

    return _each(changes, read, "a tool's calls")


def self_fix_tool_counts(engine: Any, name: str, since: datetime, until: datetime) -> tuple[int, int]:
    """21-c: ``(uses, failures)`` of the tool ``name`` in ``[since, until)``
    (the ledger; an undo and a refused call never counted): a failure is a
    failed call whose error is Iron Jarvis's own (``harness/failure_kind``:
    its code, or an ability it lacks), the kind that made the fix. Local only
    and low-trust work is counted too: only the numbers are shown. Review 4:
    every call is read as ``(ok, verdict)`` only; a call's text (its
    arguments and output) is read only for the ones that failed. RAISES on
    a failed read, and when the read hit its bound."""
    from ..core.models import PermissionMode, ToolInvocation as T
    from ..harness import failure_kind as FK

    def refused(verdict: Any) -> bool:
        return verdict == PermissionMode.DENY or str(verdict) in ("deny", "PermissionMode.DENY")

    def calls(*columns: Any) -> Any:
        return (select(*columns).where(T.tool == str(name))
                .where(T.created_at >= since, T.created_at < until)  # type: ignore[operator]
                .where(T.undo_of.is_(None))  # type: ignore[union-attr]
                .limit(CALLS_MAX + 1))

    with session_scope(engine) as db:
        rows = db.exec(calls(T.ok, T.verdict)).all()
        if len(rows) > CALLS_MAX:
            raise Truncated("too many calls to read")
        failed = db.exec(calls(T.verdict, T.args_json, T.output).where(T.ok == False)).all()  # noqa: E712
    uses = sum(1 for _ok, verdict in rows if not refused(verdict))  # refused: never a use of the tool
    failures = sum(1 for verdict, args_json, output in failed
                   if not refused(verdict) and FK.classify(str(name), args_json, output) in (FK.HARNESS, FK.MISSING))
    return uses, failures


def _self_fix_counts(engine: Any, fix: Any, lo: datetime, hi: datetime, days: int) -> tuple[int, int]:
    """21-c: ``(work, times)`` of a kept fix's problem in ``[lo, hi)`` (``days``
    whole days), by where the fix came from: a tool that kept failing (its
    uses and failures), a problem coding sessions ran into (the coding
    sessions and how often it came up, ``agents/fix_request.gather``, the
    count that made it) or a build for a note (the chat tasks and the asks
    with no way to do them). RAISES when the record cannot be read."""
    from . import self_fix as SF

    source = str(fix.source or "")
    if source == SF.SOURCE_TOOL:
        return self_fix_tool_counts(engine, str(fix.tool or ""), lo, hi)
    if source == SF.SOURCE_MISSING:
        group = str(fix.key or "")[len(SF.KEY_MISSING):]
        tasks, misses = extension_outcomes(engine, group, lo, hi)
        return len(tasks), len(misses)
    from ..agents import fix_request as FR

    g = FR.gather(engine, days=max(1, days), now=hi.replace(tzinfo=timezone.utc))
    if g.unreadable:
        raise RuntimeError("the coding sessions could not be read")
    return int(g.sessions or 0), sum(int(p.count or 0) for p in g.problems if SF._problem_key(p) == fix.key)


def _measure_self_fixes(engine: Any, changes: list[Change], now: datetime) -> "dict[str, M.Counted | None]":
    """21-c: each kept fix from the first start of a version that holds it
    (``fix_proof.after_window``) — None (waiting, ``metrics.WAITS_FOR``)
    while none has started here; a version without it is never after, and
    one not known either way ends it ``metrics.ENDED_UNREAD`` (never
    final: read again at the next count)."""
    from . import fix_proof as FP
    from . import self_fix as SF
    from .models import SelfFixRecord

    def read(c: Change) -> "M.Counted | None":
        with session_scope(engine) as db:
            fix = db.get(SelfFixRecord, c.ref)
            if fix is None:
                raise LookupError("the fix is gone")
            db.expunge(fix)
        sha = str(fix.commit_sha or "")
        folder, _base = SF.where_of(engine, fix)
        win = FP.after_window(engine, folder, sha, made_at=fix.created_at) if sha and folder else None
        if win is None:
            return None
        days = max(0, win.days)
        span = timedelta(days=days)
        before = _self_fix_counts(engine, fix, win.start - span, win.start, days) if days else (0, 0)
        after = _self_fix_counts(engine, fix, win.start, win.start + span, days) if days else (0, 0)
        thing = f"“{SF._name(str(fix.tool or ''))}”" if fix.source == SF.SOURCE_TOOL else ""
        return M.self_fix_sides(before, after, source=str(fix.source or ""), thing=thing, version=win.version,
                                start=win.start, days=days, ended=win.ended, upto=win.upto)

    return _each(changes, read, "fixes to Iron Jarvis")  # type: ignore[arg-type]


#: ``(the kinds, the measurer)``: ``{change id: Counted}`` for the changes
#: of those kinds, RAISING when their record cannot be read. The kinds in
#: ``metrics.NOT_MEASURED_WHY`` have none: nothing honest to count. 21-c: a
#: fix's measurer answers None for one still waiting (``metrics.WAITS_FOR``).
MEASURERS: tuple[tuple[tuple[str, ...], Callable[[Any, list[Change], datetime], dict[str, M.Counted]]], ...] = (
    ((KIND_COACH,), _measure_coach),
    ((KIND_SKILL, KIND_REFINE), _measure_skills),
    ((KIND_HABIT,), _measure_habits),
    ((KIND_LESSON,), _measure_lessons),
    ((KIND_PREFERENCE,), _measure_preferences),
    ((KIND_TOOL,), _measure_tools),
    ((KIND_EXTENSION,), _measure_extensions),
    ((KIND_SELF_FIX,), _measure_self_fixes),
)


# --------------------------------------------------------------------------- #
# the rows
# --------------------------------------------------------------------------- #
def _loads(text: Any) -> dict[str, Any]:
    try:
        got = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _settled(row: "ChangeResultRecord | None") -> bool:
    """Its numbers stopped moving: not measured again."""
    return (row is not None and row.state in (M.READY, M.NOT_ENOUGH)
            and _loads(row.after_json).get("final") is True)


def _rows(engine: Any, ids: list[str]) -> dict[str, ChangeResultRecord]:
    out: dict[str, ChangeResultRecord] = {}
    with session_scope(engine) as db:
        for chunk in _chunks(ids):
            for row in db.exec(select(ChangeResultRecord).where(ChangeResultRecord.id.in_(chunk))):  # type: ignore[attr-defined]
                db.expunge(row)
                out[row.id] = row
    return out


def _name(c_kind: str, target: str) -> str:
    """The thing's own name: ``custom:research`` -> ``research``; a coding
    lesson's folder by its last part (``C:/work/site`` -> ``site``: never a
    whole path on screen)."""
    if c_kind == KIND_COACH and ":" in target:
        return target.split(":", 1)[1]
    if c_kind == KIND_LESSON:
        text = str(target or "").replace("\\", "/").rstrip("/")
        return text.rsplit("/", 1)[-1] or text
    return target


def _ways(engine: Any, changes: list[Change], existing: dict[str, ChangeResultRecord]) -> dict[str, dict[str, Any]]:
    """18-b: ``{change id: its way back}`` for each change whose row has none
    yet (``undo_change.way_of``, read from the record). A read that
    fails leaves that change out: its row keeps ``{}`` and it is read again
    at the next count. BLOCKING; never raises."""
    out: dict[str, dict[str, Any]] = {}
    todo = [c for c in changes if c.id not in existing or not UC.loads(existing[c.id].undo_json)]
    if not todo:
        return out
    try:
        with session_scope(engine) as db:
            for c in todo:
                try:
                    out[c.id] = UC.way_of(db, c.kind, c.ref, c.key)
                except Exception:  # noqa: BLE001 — read again next time
                    log.warning("change results: the way back of %s could not be read", c.id, exc_info=True)
                    db.rollback()
    except Exception:  # noqa: BLE001
        log.warning("change results: the ways back could not be read", exc_info=True)
    return out


def _undone(row: "ChangeResultRecord | None") -> bool:
    """18-b: the owner undid this change: its numbers are not counted again."""
    return row is not None and row.undone_at is not None


def _write(engine: Any, changes: list[Change], measured: dict[str, M.Counted], existing: dict[str, ChangeResultRecord],
           now: datetime, ways: "dict[str, dict[str, Any]] | None" = None) -> int:
    """Make a row for each change that has none, and put the numbers of each
    one measured on its row. A change that was not measured keeps its row
    as it was; a new one is ``waiting`` with no numbers. 18-b: a row with no
    way back yet gets the one ``ways`` read. Returns how many rows were
    made."""
    made = 0
    with session_scope(engine) as db:
        for c in changes:
            row = db.get(ChangeResultRecord, c.id)
            if row is None:
                row = ChangeResultRecord(id=c.id, kind=c.kind, ref=c.ref, target=c.target, about=c.about[:TITLE_CHARS],
                                         accepted_at=c.accepted_at, metric=METRIC.get(c.kind, ""), state=M.WAITING)
                made += 1
            if (ways or {}).get(c.id) and not UC.loads(row.undo_json):
                # 18-b: the way back, read from the record once.
                row.undo_json = json.dumps(ways[c.id])  # type: ignore[index]
                db.add(row)
            if c.kind in M.NOT_MEASURED_WHY:
                # 18-c: nothing honest to count: one sentence, never a number.
                row.state, row.verdict = M.NOT_MEASURED, ""
                row.about = c.about[:TITLE_CHARS]
                db.add(row)
                continue
            counted = measured.get(c.id)
            if counted is None and c.kind in M.WAITS_FOR and row.state == M.NOT_MEASURED:
                # 21-c: a fix an older version called "not measured" waits.
                row.state, row.verdict = M.WAITING, ""
                db.add(row)
            if counted is None and c.id in existing:
                continue  # not measured this time: it keeps what it had
            if counted is not None:
                judged = M.judge(c.kind, counted, accepted_at=c.accepted_at, now=now, name=_name(c.kind, c.target))
                row.before_json = json.dumps(counted.before.view())
                row.after_json = json.dumps({**counted.after.view(), "end": counted.end.isoformat(),
                                             "ended": counted.ended, "final": judged.final})
                row.state, row.verdict = judged.state, judged.verdict
                row.checked_at = now
                row.about = c.about[:TITLE_CHARS]
            db.add(row)
        db.commit()
    return made


def refresh(engine: Any, *, now: Any = None) -> dict[str, Any]:
    """Make and measure the results (the module docstring): ``{made,
    measured, unreadable: [kinds], not_read: [result ids]}``. ``unreadable``
    names every kind whose store or record could not be read (``results``
    when this table itself could not be); ``not_read`` the results whose
    record could not be read. The outcome is kept as the LAST count
    (:func:`last_check`). BLOCKING; never raises."""
    with _LOCK:  # the night pass and the daily pass never write the same row at once
        moment = M.naive(now) or M.naive(utcnow())
        assert moment is not None
        out = _refresh(engine, moment)
        try:
            _save_check(engine, moment, out)
        except Exception:  # noqa: BLE001 — named, never a count that looks clean
            log.warning("change results: the last count could not be saved", exc_info=True)
            out["unreadable"] = list(dict.fromkeys([*out["unreadable"], "results"]))
        out.pop("stores", None)
        return out


#: One refresh at a time in this process.
_LOCK = threading.Lock()


def _refresh(engine: Any, moment: datetime) -> dict[str, Any]:
    out: dict[str, Any] = {"made": 0, "measured": 0, "unreadable": [], "not_read": [], "stores": []}
    found = accepted_since(engine, moment - timedelta(days=LOOK_DAYS))
    unreadable: list[str] = list(found.unreadable)
    out["stores"] = list(found.unreadable)
    changes = list(found)[:MEASURED_MAX]
    try:
        existing = _rows(engine, [c.id for c in changes])
    except Exception:  # noqa: BLE001
        log.warning("change results: the results could not be read", exc_info=True)
        out["unreadable"] = unreadable + ["results"]
        return out
    undone = [rid for rid, row in existing.items() if _undone(row)]
    if undone:
        # 18-c: a change Undo took back that is in force again (Activity's
        # Undo of that undo, a skill restored) is counted again.
        try:
            if UC.reopen_put_back(engine, undone, moment):
                existing = _rows(engine, [c.id for c in changes])
        except Exception:  # noqa: BLE001 — it stays undone until the next count
            log.warning("change results: whether an undone change is back could not be read", exc_info=True)
    todo = [c for c in changes if not _settled(existing.get(c.id)) and not _undone(existing.get(c.id))]
    measured: dict[str, M.Counted] = {}
    not_read: list[str] = []
    for kinds, measurer in MEASURERS:
        mine = [c for c in todo if c.kind in kinds]
        if not mine:
            continue
        try:
            got = measurer(engine, mine, moment)
        except Exception:  # noqa: BLE001 — one kind never hides the others; no zeros
            log.warning("change results: the record of %s could not be read", "/".join(kinds), exc_info=True)
            got = {}
        measured.update(got)
        # A change whose record could not be read (a measurer that raised,
        # a read past its bound, a habit team_measure could not read) is
        # named: its kind, and the result itself.
        missing = [c for c in mine if c.id not in got]
        unreadable += [k for k in kinds if any(c.kind == k for c in missing)]
        not_read += [c.id for c in missing]
    out["not_read"] = not_read
    ways = _ways(engine, changes, existing)
    try:
        out["made"] = _write(engine, changes, measured, existing, moment, ways)
    except Exception:  # noqa: BLE001
        log.warning("change results: the results could not be saved", exc_info=True)
        out["unreadable"] = list(dict.fromkeys(unreadable + ["results"]))
        return out
    out["measured"] = sum(1 for v in measured.values() if v is not None)
    out["unreadable"] = list(dict.fromkeys(unreadable))
    if changes:
        log.info("change results: %d change(s), %d measured, %d new", len(changes), len(measured), out["made"])
    return out


#: The one row of :class:`ChangeResultCheck`.
CHECK_ID = "last"


def _save_check(engine: Any, moment: datetime, out: dict[str, Any]) -> None:
    outcome = {"unreadable": list(out.get("unreadable") or []), "not_read": list(out.get("not_read") or []),
               "stores": list(out.get("stores") or [])}
    with session_scope(engine) as db:
        old = db.get(ChangeResultCheck, CHECK_ID)
        row = old or ChangeResultCheck(id=CHECK_ID)
        # 21-a (D-21.1): the first count on this PC is kept. A row an older
        # version wrote has none: its last count is the earliest one known.
        if row.first_at is None:
            row.first_at = old.at if old is not None and old.at is not None else moment
        row.at = moment
        row.outcome_json = json.dumps(outcome)
        db.add(row)
        db.commit()


def _strs(raw: Any) -> list[str]:
    return [str(x) for x in raw if isinstance(x, str) and x] if isinstance(raw, list) else []


def last_check(engine: Any) -> "dict[str, Any] | None":
    """The LAST count: ``{at, unreadable: [kinds], not_read: [result ids],
    stores: [kinds]}``, or None before the first. BLOCKING; RAISES when it
    cannot be read (a caller names it, never "nothing went wrong")."""
    with session_scope(engine) as db:
        row = db.get(ChangeResultCheck, CHECK_ID)
        if row is None:
            return None
        got = _loads(row.outcome_json)
        return {"at": M.naive(row.at), "unreadable": _strs(got.get("unreadable")),
                "not_read": _strs(got.get("not_read")), "stores": _strs(got.get("stores"))}


def refreshed_within(engine: Any, *, hours: float = 24.0, now: Any = None) -> bool:
    """Did a count that READ EVERY RECORD run in the last ``hours``? (The
    daily pass leaves such a day alone; a count that could not read one
    does not cover the day, so the daily pass counts again and reports it.)
    BLOCKING; never raises (False when it cannot tell, so the daily pass
    runs)."""
    try:
        moment = M.naive(now) or M.naive(utcnow())
        assert moment is not None
        check = last_check(engine)
        if check is None or check["at"] is None or check["unreadable"]:
            return False
        return check["at"] >= moment - timedelta(hours=float(hours))
    except Exception:  # noqa: BLE001
        return False


#: What each kind is called where its record could not be read.
_KIND_WORDS = {KIND_COACH: "agent instructions", KIND_SKILL: "skills", KIND_REFINE: "skills",
               KIND_HABIT: "working habits", KIND_LESSON: "lessons for coding sessions",
               KIND_PREFERENCE: "preferences", KIND_TOOL: "tools", KIND_EXTENSION: "extensions",
               KIND_TIDY_UP: "memory tidy-ups", KIND_SELF_FIX: "fixes to Iron Jarvis"}


def unreadable_labels(check: "dict[str, Any] | None") -> list[str]:
    """The names, on Improvements and in chat, of what the last count could
    not read: "Results of changes you accepted (agent instructions)"; the
    part's own name when the results themselves could not be read."""
    if not check:
        return []
    out: list[str] = []
    for kind in check.get("unreadable") or []:
        words = _KIND_WORDS.get(kind)
        label = f"{LABEL} ({words})" if words else LABEL
        if label not in out:
            out.append(label)
    return out


# --------------------------------------------------------------------------- #
# what Improvements and chat show (BLOCKING reads)
# --------------------------------------------------------------------------- #
def _seg(value: Any) -> str:
    return quote(str(value or ""), safe="")


def _title(row: ChangeResultRecord) -> str:
    name = _name(row.kind, row.target)
    if row.kind == KIND_COACH:
        return f"New instructions for {name}"
    if row.kind == KIND_SKILL:
        return f"New skill: {name}"
    if row.kind == KIND_REFINE:
        return f"Updated skill: {name}"
    text = " ".join(str(row.about or "").split())
    text = text if len(text) <= TITLE_CHARS else text[: TITLE_CHARS - 1].rstrip() + "…"
    if row.kind == KIND_HABIT:
        return f"Working habit for {name}: {text}" if text else f"Working habit for {name}"
    if row.kind == KIND_LESSON:
        return f"Lesson for coding in {name}: {text}" if text else f"Lesson for coding in {name}"
    if row.kind == KIND_PREFERENCE:
        return f"Preference: {text or name}"
    if row.kind == KIND_TOOL:
        return f"New tool: {name}"
    if row.kind == KIND_EXTENSION:
        return f"Extension {name}, for “{text}”" if text else f"Extension {name}"
    if row.kind == KIND_TIDY_UP:
        return f"Memory tidy-up: {text}" if text else "Memory tidy-up"
    if row.kind == KIND_SELF_FIX:
        return f"Fix to Iron Jarvis: {text}" if text else "Fix to Iron Jarvis"
    return name


def _home(row: ChangeResultRecord, way: "dict[str, Any] | None" = None) -> dict[str, str]:
    if row.kind == KIND_SELF_FIX:
        # 21-c review: a kept fix lives in its coding session (its Changes),
        # never on Improvements, where kept fixes are not listed; a row with
        # no session kept (made before 21-c) opens Chat › Code.
        thread = str((UC.loads(row.undo_json) or dict(way or {})).get("thread") or "")
        href = f"/chat?view=code&session={_seg(thread)}" if thread else "/chat?view=code"
        return {"href": href, "label": OPEN_LABEL}
    if row.kind == KIND_COACH:
        return {"href": f"/agents?view=team&agent={_seg(row.target)}", "label": OPEN_LABEL}
    if row.kind == KIND_HABIT:
        return {"href": f"/agents?view=team&agent={_seg('custom:' + row.target)}", "label": OPEN_LABEL}
    if row.kind in _HOMES:
        return {"href": _HOMES[row.kind], "label": OPEN_LABEL}
    if row.kind == KIND_EXTENSION:
        from ..capability_search.extensions import connect_href

        return {"href": connect_href(_ext_id(row)), "label": OPEN_LABEL}
    return {"href": "/skills", "label": OPEN_LABEL}


#: 18-c: where each other kind lives (its own page).
_HOMES = {KIND_LESSON: "/chat?view=code", KIND_PREFERENCE: "/memory#prefs-kept", KIND_TOOL: "/tools",
          KIND_TIDY_UP: "/memory"}


def _ext_id(row: ChangeResultRecord) -> str:
    """An extension result's own id (kept in its way back), else its name."""
    got = str(UC.loads(row.undo_json).get("extension") or "")
    return got or str(row.target or "")


def result_home(row: ChangeResultRecord) -> dict[str, str]:
    """Where the changed thing lives (its own page): the link a result shows,
    and the one a change that can't be undone here opens (18-b)."""
    return _home(row)


#: 18-c: a result marked not measured whose kind names no reason.
NOT_MEASURED_ELSE = "Not measured: there is nothing here Iron Jarvis can count honestly."
#: What a result that was never measured says (no numbers, never zeros).
NOT_MEASURED_YET = "Not measured yet. Iron Jarvis counts the work before and after once a day."
#: …and one whose record the last count could not read (never the words
#: above, as if nothing were wrong).
NOT_READ_YET = ("Not measured yet: Iron Jarvis could not read the record of this work when it last counted, on "
                "{day}. It tries again once a day.")
#: Added to the words of a result whose older numbers the last count could
#: not bring up to date.
NOT_READ_SINCE = " (Counted on {day}; its record could not be read after that.)"


def _not_read(row: ChangeResultRecord, check: "dict[str, Any] | None") -> bool:
    """The last count could not read this result's record: its own read
    failed, or its kind's store could not be read (a settled result's
    numbers no longer move, so nothing is missing from it)."""
    if not check:
        return False
    if row.id in (check.get("not_read") or []):
        return True
    return row.kind in (check.get("stores") or []) and not _settled(row) and not _undone(row)


def result_view(row: ChangeResultRecord, now: Any = None, check: "dict[str, Any] | None" = None,
                way: "dict[str, Any] | None" = None, gone: bool = False) -> dict[str, Any]:
    """One result as ``GET /improvements`` carries it. Its words are built
    from its stored numbers (``metrics.judge``); a result never measured
    says so and has NO numbers. ``check`` (:func:`last_check`): a result
    whose record the last count could not read says so. ``way``: its way
    back read on the spot when the row has none yet (:func:`page`).
    ``gone``: its change is no longer in force (``undo_change.taken_back``,
    read by :func:`page`): no warning, no answers, 18-a's own words."""
    moment = M.naive(now) or M.naive(utcnow())
    before = M.Side.from_view(_loads(row.before_json))
    after_raw = _loads(row.after_json)
    after = M.Side.from_view(after_raw)
    unread = _not_read(row, check)
    home = _home(row, way)
    # 18-b: a worse result's warning and its answers; a kept or undone one
    # says so (the words below), with no answers; one whose change is no
    # longer in force (taken back elsewhere, or replaced) keeps 18-a's words.
    warning = UC.warns(row) and not gone and before is not None and after is not None
    base = {
        "id": row.id, "kind": row.kind, "ref": row.ref, "target": row.target, "title": _title(row),
        "accepted_at": row.accepted_at.isoformat() if row.accepted_at else "",
        "checked_at": row.checked_at.isoformat() if row.checked_at else "",
        "state": row.state, "verdict": row.verdict, "home": home,
        "warning": warning, "kept": row.kept_at is not None, "undone": row.undone_at is not None,
        **UC.answers(row.id, UC.loads(row.undo_json) or dict(way or {}), warning, home),
    }
    waits = row.kind in M.WAITS_FOR
    if not waits and (row.state == M.NOT_MEASURED or row.kind in M.NOT_MEASURED_WHY):
        # 18-c: nothing honest to count: one sentence why, never a number.
        return {**base, "state": M.NOT_MEASURED, "verdict": "", "warning": False, "before": None, "after": None,
                "undo": None, "keep": None, "cannot": None,
                "words": M.NOT_MEASURED_WHY.get(row.kind, NOT_MEASURED_ELSE)}
    if row.state in (M.WAITING, M.NOT_MEASURED) or before is None or after is None:
        # 21-c: a fix to Iron Jarvis waits for a version that holds it.
        words = (NOT_READ_YET.format(day=M.day_words((check or {}).get("at"), moment)) if unread
                 else M.WAITS_FOR.get(row.kind, NOT_MEASURED_YET))
        return {**base, "state": M.WAITING, "verdict": "", "before": None, "after": None,
                "words": _undone_words(row, moment) or words}
    end = M.naive(after_raw.get("end")) or M.after_end(M.naive(row.accepted_at) or moment)[0]
    counted = M.Counted(before, after, end, str(after_raw.get("ended") or ""), worse=row.verdict == M.WORSE)
    judged = M.judge(row.kind, counted, accepted_at=row.accepted_at, now=moment, name=_name(row.kind, row.target))
    words = M.warning_words(row.kind, before, after) if warning else judged.words
    if unread and row.checked_at is not None:
        words += NOT_READ_SINCE.format(day=M.day_words(row.checked_at, moment))
    two_sided = row.kind not in (KIND_SKILL, KIND_TOOL)
    return {
        **base,
        "before": before.view() if two_sided else None,
        "after": after.view(),
        "words": _undone_words(row, moment) or words,
    }


def _undone_words(row: ChangeResultRecord, moment: Any) -> str:
    """18-b: an undone change says when, and what the undo did ("Undone on
    3 April. Put back the instructions research had before …"); "" for any
    other. An undo that was pressed but whose outcome was never written
    (the app stopped in the middle, or its words could not be kept) never
    reads "Undone": it says so (``undo_change.UNDO_UNCONFIRMED``)."""
    if row.undone_at is None:
        return ""
    day = M.day_words(row.undone_at, moment)
    did = " ".join(str(row.undone_words or "").split())
    if not did:
        return UC.UNDO_UNCONFIRMED.format(day=day)
    return f"Undone on {day}. {did}"


def _put_back_now(db: Any, row: ChangeResultRecord) -> bool:
    """``undo_change.put_back`` for an undone row; False when it cannot be
    read (logged: it keeps its "Undone" words). BLOCKING; never raises."""
    if not _undone(row):
        return False
    try:
        return UC.put_back(db, row)
    except Exception:  # noqa: BLE001
        log.warning("change results: whether %s is back in force could not be read", row.id, exc_info=True)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return False


#: 18-c review: an extension result's title as a turn that may not be told
#: Local only words is told it (the ask's own words stay on the page).
LOCAL_ONLY_ASK = "a request made in a Local only chat (its words are on the Improvements page)"


def _local_only_asks(db: Any, rows: list[ChangeResultRecord]) -> set[str]:
    """18-c review: the ids of the extension results whose ask's words
    (``about``, the group's title when it was counted) may have been said
    only in Local only chats: the group says so now
    (``MissGroup.title_local_only``, 20-a), or it is gone, or its title is
    no longer the words the row holds (whether THOSE were Local only is not
    known). A read that fails marks them all (fail closed). BLOCKING; never
    raises."""
    ext = [r for r in rows if r.kind == KIND_EXTENSION]
    if not ext:
        return set()
    try:
        from ..capability_search.miss_models import MissGroup as G

        got = {
            str(gid): (str(title or ""), bool(local))
            for gid, title, local in db.exec(
                select(G.id, G.title, G.title_local_only)
                .where(G.id.in_([str(r.ref) for r in ext]))  # type: ignore[attr-defined]
            ).all()
        }
    except Exception:  # noqa: BLE001 — unsure: the words stay home
        log.warning("change results: whether an ask was said only in Local only chats could not be read",
                    exc_info=True)
        try:
            db.rollback()
        except Exception:  # noqa: BLE001
            pass
        return {r.id for r in ext}
    out: set[str] = set()
    for r in ext:
        title, local = got.get(str(r.ref), ("", True))
        if local or " ".join(title.split())[:TITLE_CHARS] != " ".join(str(r.about or "").split()):
            out.add(r.id)
    return out


def _missing_ways(db: Any, rows: list[ChangeResultRecord]) -> dict[str, dict[str, Any]]:
    """18-b: ``{result id: its way back}`` for each WARNING result whose row
    has none yet (``{}``: a row 18-a made before 18-b, until the next count
    writes it), read from the record on the spot (``undo_change.way_of``),
    so it is never "can't be undone" while its way back is merely unread.
    Nothing is written (the count writes it). A read that fails leaves it
    out: that result offers Keep it only. BLOCKING; never raises."""
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not UC.warns(row) or UC.loads(row.undo_json):
            continue
        try:
            out[row.id] = UC.way_of(db, row.kind, row.ref)
        except Exception:  # noqa: BLE001 — Keep it only, until it is read
            log.warning("change results: the way back of %s could not be read", row.id, exc_info=True)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
    return out


def _gone(db: Any, rows: list[ChangeResultRecord], ways: dict[str, dict[str, Any]], *,
          unread: "set[str] | None" = None) -> set[str]:
    """18-b review round 2: the ids of the WARNING rows whose change is no
    longer in force, read live from each change's own record
    (``undo_change.taken_back``: taken back on its own screen or from
    Activity, or replaced by a later change you accepted). A read that fails
    is logged and its id added to ``unread`` (the caller decides). BLOCKING;
    never raises."""
    out: set[str] = set()
    for row in rows:
        if not UC.warns(row):
            continue
        try:
            if UC.taken_back(db, row, UC.loads(row.undo_json) or ways.get(row.id) or {}):
                out.add(row.id)
        except Exception:  # noqa: BLE001
            log.warning("change results: whether %s is still in force could not be read", row.id, exc_info=True)
            if unread is not None:
                unread.add(row.id)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
    return out


# --------------------------------------------------------------------------- #
# 18-b: the night review tells a worse result once (BLOCKING)
# --------------------------------------------------------------------------- #
def _warning_now():  # noqa: ANN202 — a SQL condition
    """The SQL twin of ``undo_change.warns``: worse, counted, neither kept nor
    undone, and its after side did not end by removal or by the next change
    (``undo_change.ended_words``). The live half (``taken_back``) is asked of
    the rows it finds (:func:`_still_warning`)."""
    from sqlalchemy import and_, case, func, or_

    R = ChangeResultRecord
    ended = case((func.json_valid(R.after_json) == 1, func.json_extract(R.after_json, "$.ended")), else_=None)
    return and_(R.verdict == M.WORSE, R.state == M.READY, R.kept_at.is_(None),  # type: ignore[union-attr]
                R.undone_at.is_(None),  # type: ignore[union-attr]
                or_(ended.is_(None), ended.notin_(UC.ENDS_OUT_OF_FORCE)))


def _still_warning(db: Any, rows: list[ChangeResultRecord], *, unread_warns: bool) -> list[ChangeResultRecord]:
    """The rows whose change is still in force (:func:`_gone`). One whose
    record cannot be read is kept when ``unread_warns`` (it was found in
    force when its night took it on), else left out (the next night reads
    it again). BLOCKING; never raises."""
    unread: set[str] = set()
    gone = _gone(db, rows, {}, unread=unread)
    return [r for r in rows if r.id not in gone and (unread_warns or r.id not in unread)]


def assign_worse(engine: Any, night: str, *, now: Any = None) -> int:
    """At the end of night ``night``'s review pass: every worse result shown
    in the last :data:`LOOK_DAYS` days that no night told yet becomes that
    night's to tell (``told_night``, a compare-and-set: a result is told by
    ONE night only). How many. BLOCKING; raises when it cannot write (the
    caller says nothing and the next night tries)."""
    from sqlalchemy import update

    moment = M.naive(now) or M.naive(utcnow())
    assert moment is not None
    R = ChangeResultRecord
    with session_scope(engine) as db:
        found = list(db.exec(
            select(R).where(_warning_now())
            .where(R.told_night.is_(None))  # type: ignore[union-attr]
            .where(R.accepted_at >= moment - timedelta(days=LOOK_DAYS))  # type: ignore[operator]
        ))
        # Review round 2: a change no longer in force (taken back on its own
        # screen or from Activity, or replaced) is never told.
        ids = [r.id for r in _still_warning(db, found, unread_warns=False)]
        if not ids:
            return 0
        res = db.exec(
            update(R)  # type: ignore[call-overload]
            .where(R.id.in_(ids))  # type: ignore[attr-defined]
            .where(_warning_now())
            .where(R.told_night.is_(None))  # type: ignore[union-attr]
            .values(told_night=str(night))
        )
        db.commit()
        return int(getattr(res, "rowcount", 0) or 0)


def worse_of_night(engine: Any, night: str) -> int:
    """How many of the worse results night ``night`` tells still warn (one
    kept, undone, taken back elsewhere or replaced since is no longer told).
    BLOCKING; raises."""
    R = ChangeResultRecord
    with session_scope(engine) as db:
        rows = list(db.exec(select(R).where(R.told_night == str(night)).where(_warning_now())))
        return len(_still_warning(db, rows, unread_warns=True))


def mark_seen(engine: Any, night: str, *, at: Any = None) -> int:
    """Night ``night``'s notice was told (it rang, or was claimed with the
    bell switch off): its worse results were seen (``seen_at``). BLOCKING."""
    from sqlalchemy import update

    R = ChangeResultRecord
    with session_scope(engine) as db:
        res = db.exec(
            update(R)  # type: ignore[call-overload]
            .where(R.told_night == str(night)).where(R.seen_at.is_(None))  # type: ignore[union-attr]
            .values(seen_at=M.naive(at) or utcnow())
        )
        db.commit()
        return int(getattr(res, "rowcount", 0) or 0)


def page(engine: Any, *, now: Any = None) -> list[dict[str, Any]]:
    """``GET /improvements``'s ``results``: at most :data:`SHOWN`, newest
    first, of the changes accepted in the last :data:`LOOK_DAYS` days. A row
    that cannot be shown is left out (and logged); the table that cannot be
    read RAISES (the inbox names it, never "no results"). The last count
    whose record could not be read is NAMED by :func:`unreadable_labels`
    (the inbox's ``unreadable``) and in each result it held back."""
    moment = M.naive(now) or M.naive(utcnow())
    assert moment is not None
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(ChangeResultRecord)
            .where(ChangeResultRecord.accepted_at >= moment - timedelta(days=LOOK_DAYS))  # type: ignore[operator]
            .order_by(ChangeResultRecord.accepted_at.desc(), ChangeResultRecord.id)  # type: ignore[attr-defined]
            .limit(SHOWN)
        ))
        for row in rows:
            db.expunge(row)
        # 18-c: an undone change that is in force again (read live; the
        # next count writes it): shown as counted, kept, never "Undone".
        # The rows are detached: nothing here is written.
        for row in rows:
            if _put_back_now(db, row):
                row.undone_at, row.undone_words, row.kept_at = None, None, row.kept_at or moment
        ways = _missing_ways(db, rows)
        # Review round 2: no longer in force (read live): no warning. A read
        # that fails keeps the warning (its stored half says it warns); the
        # press reads it again.
        gone = _gone(db, rows, ways)
        # 18-c review: an ask's words said only in Local only chats are
        # named by chat only to a turn that stays home (``inbox/tools``).
        local_only = _local_only_asks(db, rows)
    try:
        check = last_check(engine)
    except Exception:  # noqa: BLE001 — the inbox names it (its own read of the check)
        log.warning("change results: the last count could not be read", exc_info=True)
        check = None
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            view = result_view(row, moment, check, ways.get(row.id), gone=row.id in gone)
            if row.id in local_only:
                view.update(local_only=True,
                            chat_title=f"Extension {_name(row.kind, row.target)}, for {LOCAL_ONLY_ASK}")
            out.append(view)
        except Exception:  # noqa: BLE001 — one odd row never hides the rest
            log.warning("change results: one result could not be shown", exc_info=True)
    return out


__all__ = [
    "Accepted", "CHECK_ID", "Change", "KINDS", "KIND_COACH", "KIND_HABIT", "KIND_REFINE", "KIND_SKILL", "LABEL",
    "LOOK_DAYS", "MEASURED_MAX", "MEASURERS", "NOT_MEASURED_YET", "NOT_READ_SINCE", "NOT_READ_YET", "SHOWN",
    "STORES", "Truncated", "accepted_since", "assign_worse", "coach_outcomes", "last_check", "mark_seen", "page",
    "refresh", "refreshed_within", "result_home", "result_view", "skill_outcomes", "unreadable_labels",
    "worse_of_night",
]
