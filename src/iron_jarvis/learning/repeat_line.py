"""NOTICED AT THE MOMENT (next leaps 19-c, build-out plan R5.10, idea 19, "I
noticed you do this every week").

Last night's review found the kinds of task the owner did ONE time short of
a repeat (``repeats.near_groups``: twice, on two different days, by the very
rule that makes a repeat). It keeps them here, one row per near repeat
(:class:`RepeatWatchRecord`, table ``repeatwatch``), written by
:func:`save_watch` from ``repeats.detect`` inside the night review.

When the owner then finishes the same kind of task in chat on ANOTHER day, the
reply carries ONE quiet line (``repeat_line`` ``{id, times}``, both chat
lanes, the key always present, null when there is nothing to say): "This is
the third time you've done this. I can draft a skill for this in tonight's
review." with two answers, "Not for this" and "Stop noticing repeats". It
says "I can", never "will be waiting": tonight's review drafts only within
its budget and its checks (the master plan's calm note).

The check (:func:`claim_for_turn`) is DETERMINISTIC (no model) and reads ONLY
last night's rows (``night_review.last_night``: never a row an older night
kept, never every chat again). The turn is made into a unit the way the night
reads a chat task (the owner's request words, the tools THIS reply ran from
its own stamped ledger rows, the kinds of files read and written, the turn's
client owner by ``wall.owners_of``) and matched against EVERY task of the
near repeat with ``repeats.matches``, exactly as tonight's grouping will
match them around this newest task. Then the row is CLAIMED by a
compare-and-set (``waiting`` -> ``shown``) under the lane's deadline: ONCE
per near repeat, ever (a group once shown is never kept again by a later
night, :func:`save_watch`).

The line shows only when all of these hold (each pinned in
``tests/test_next_leaps_19c_moment.py``): its stop answer
(``config.repeat_notice``) is not off; the night review is on (it is what
drafts); skill learning is on; Emergency stop is off; the reply ended well
and not in low trust; the request has enough words for the rule; the turn's
owner is known and is the near repeat's (one client's work never completes
another's); today is not one of its days; its oldest task is within the five
weeks (D-19.1).

"Not for this" (:func:`decline`) is final for that kind of task: the row is
``declined`` and its tasks' words join the words ``repeats.detect`` skips
like a rejected draft (``repeats._known``), and a candidate tonight's review
already made from the same tasks is dismissed, in ONE transaction. "Stop
noticing repeats" is the setting ``repeat_notice`` off through the one
settings writer (Undo); it stops the line, never the drafts (those are the
night review's and skill learning's own switches).

BLOCKING (SQLite): the lanes call :func:`claim_for_turn` off the loop.
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from sqlmodel import Field, SQLModel

from ..core.ids import new_id, utcnow

log = logging.getLogger(__name__)

WAITING, SHOWN, DECLINED = "waiting", "shown", "declined"
#: The rows one turn reads at most (one night keeps ``repeats.NEAR_MAX``).
ROWS_MAX = 60
#: The tool rows of one reply read at most.
TURN_ROWS_MAX = 400
#: A shown row is kept this long (it keeps the group from being kept again).
SHOWN_KEEP_DAYS = 60
#: A line's ``times`` read back with more is junk.
TIMES_MAX = 200
#: The words a row keeps per task, at most (masked).
WORDS_MAX = 2000
#: The line's id (``new_id("rpt")``).
ID_RE = re.compile(r"^rpt_[0-9a-f]{12}$")
#: The answers a saved line may carry.
STATES = frozenset({"no", "stop", "gone"})


class RepeatWatchRecord(SQLModel, table=True):
    """One kind of task done one time short of a repeat, as last night saw it."""

    __tablename__ = "repeatwatch"

    id: str = Field(default_factory=lambda: new_id("rpt"), primary_key=True)
    #: The night whose review kept it (``night_review.night_of``).
    night: str = Field(default="", index=True)
    #: Whose work: "" none, "client:<id>" one client (``repeats.Unit.owner``).
    owner: str = ""
    #: ``[{ref, start, words, tools, kinds_in, kinds_out}]`` newest first:
    #: each task as the night read it (the owner's words MASKED).
    units_json: str = "[]"
    #: The local days of its tasks, oldest first.
    days_json: str = "[]"
    #: The oldest task's start (epoch seconds).
    oldest: float = 0.0
    status: str = Field(default=WAITING, index=True)
    shown_at: datetime | None = None
    #: The chat the line rode in ("" none known).
    shown_in: str = ""
    answered_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)


# --------------------------------------------------------------------------- #
# the line's shape (pure)
# --------------------------------------------------------------------------- #
def line_of(row_id: str, times: int) -> dict[str, Any]:
    """The reply's ``repeat_line``."""
    return {"id": str(row_id), "times": int(times)}


def clean_line(raw: Any) -> "dict[str, Any] | None":
    """``raw`` as a ``repeat_line`` when it is exactly that shape (an id, a
    count of at least three, and once answered here its state), else None.
    Pure; never raises."""
    if not isinstance(raw, dict):
        return None
    rid, times = raw.get("id"), raw.get("times")
    if not isinstance(rid, str) or not ID_RE.fullmatch(rid):
        return None
    if isinstance(times, bool) or not isinstance(times, int):
        return None
    from .repeats import MIN_UNITS

    if not MIN_UNITS <= times <= TIMES_MAX:
        return None
    out = line_of(rid, times)
    state = raw.get("state")
    if isinstance(state, str) and state in STATES:
        out["state"] = state
    return out


# --------------------------------------------------------------------------- #
# the night keeps the near repeats (BLOCKING)
# --------------------------------------------------------------------------- #
def _unit_row(u: Any) -> dict[str, Any]:
    from .repeats import _masked

    return {
        "ref": str(u.ref), "start": float(u.start),
        "words": _masked(u.words)[:WORDS_MAX],
        "tools": list(u.tools), "kinds_in": sorted(u.kinds_in), "kinds_out": sorted(u.kinds_out),
    }


def units_of(row: Any) -> list[Any]:
    """A row's tasks as ``repeats.Unit`` (for the rule). Pure; [] when its
    JSON cannot be read."""
    from .repeats import CHAT, Unit

    try:
        raw = json.loads(getattr(row, "units_json", "") or "[]")
    except (TypeError, ValueError):
        return []
    out = []
    for u in raw if isinstance(raw, list) else []:
        if not isinstance(u, dict):
            continue
        try:
            out.append(Unit(
                source=CHAT, ref=str(u.get("ref") or ""), start=float(u.get("start") or 0.0),
                words=str(u.get("words") or ""), tools=tuple(str(t) for t in u.get("tools") or ()),
                kinds_in=frozenset(str(k) for k in u.get("kinds_in") or ()),
                kinds_out=frozenset(str(k) for k in u.get("kinds_out") or ()),
                owner=str(getattr(row, "owner", "") or ""),
            ))
        except (TypeError, ValueError):
            continue
    return out


def held_tasks(db: Any) -> set[tuple[str, float]]:
    """``(ref, start)`` of every task a SHOWN or DECLINED row holds: a group
    whose line was shown (or answered) is never kept again."""
    from sqlmodel import select

    out: set[tuple[str, float]] = set()
    for text in db.exec(select(RepeatWatchRecord.units_json).where(
        RepeatWatchRecord.status.in_([SHOWN, DECLINED])  # type: ignore[attr-defined]
    )):
        try:
            raw = json.loads(text or "[]")
        except (TypeError, ValueError):
            continue
        for u in raw if isinstance(raw, list) else []:
            if isinstance(u, dict):
                out.add((str(u.get("ref") or ""), float(u.get("start") or 0.0)))
    return out


def declined_words(engine: Any) -> list[str]:
    """The owner's (masked) words of every task a DECLINED row holds: "Not
    for this" is final for that kind of task (``repeats._known``). BLOCKING;
    RAISES."""
    from sqlmodel import select

    from ..core.db import session_scope

    out: list[str] = []
    with session_scope(engine) as db:
        for text in db.exec(select(RepeatWatchRecord.units_json).where(RepeatWatchRecord.status == DECLINED)):
            try:
                raw = json.loads(text or "[]")
            except (TypeError, ValueError):
                continue
            out += [str(u.get("words") or "") for u in (raw if isinstance(raw, list) else [])
                    if isinstance(u, dict) and u.get("words")]
    return out


def save_watch(engine: Any, night: str, near: Iterable[Any], *, now: "datetime | None" = None) -> int:
    """Last night's near repeats replace the ones kept before (ONE
    transaction): every WAITING row goes (only the newest night's are
    checked), a near repeat any of whose tasks a shown or declined row holds
    is not kept again, and shown rows older than :data:`SHOWN_KEEP_DAYS` go.
    How many were kept. BLOCKING; RAISES (the caller logs and carries on)."""
    from sqlmodel import delete

    from ..core.db import session_scope
    from .repeats import day_of

    key = str(night or "")
    if not key:
        return 0
    moment = now or datetime.now(timezone.utc)
    kept = 0
    with session_scope(engine) as db:
        db.exec(delete(RepeatWatchRecord).where(RepeatWatchRecord.status == WAITING))  # type: ignore[call-overload]
        old = (moment.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(days=SHOWN_KEEP_DAYS))
        db.exec(delete(RepeatWatchRecord).where(  # type: ignore[call-overload]
            RepeatWatchRecord.status == SHOWN, RepeatWatchRecord.created_at < old,
        ))
        held = held_tasks(db)
        for group in near:
            units = list(getattr(group, "units", None) or [])
            if not units or any((str(u.ref), float(u.start)) in held for u in units):
                continue
            db.add(RepeatWatchRecord(
                night=key, owner=str(units[0].owner or ""),
                units_json=json.dumps([_unit_row(u) for u in units]),
                days_json=json.dumps(sorted({day_of(u.start).isoformat() for u in units})),
                oldest=min(float(u.start) for u in units),
            ))
            kept += 1
        db.commit()
    return kept


# --------------------------------------------------------------------------- #
# the turn (BLOCKING)
# --------------------------------------------------------------------------- #
def gate_closed(platform: Any) -> str:
    """Why no line may show now ("" = it may): its stop answer, the night
    review, skill learning, Emergency stop. Never raises (a reading that
    fails is closed)."""
    try:
        config = getattr(platform, "config", None)
        if getattr(config, "repeat_notice", True) is False:
            return "off"
        if getattr(config, "night_review", None) is not True:
            return "night review off"
        learning = getattr(platform, "skill_learning", None)
        if learning is None or not learning._enabled():
            return "skill learning off"
        from ..agents.orchestrator import emergency_stop_on

        if emergency_stop_on(config):
            return "emergency stop"
        return ""
    except Exception:  # noqa: BLE001
        return "unreadable"


def _turn_rows(engine: Any, turn_id: str) -> list[Any]:
    """THIS reply's own tool rows (stamped with its turn, v1.664.0), oldest
    first. BLOCKING; RAISES."""
    from sqlalchemy import literal_column
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import ToolInvocation

    if not turn_id:
        return []
    with session_scope(engine) as db:
        rows = list(db.exec(
            select(ToolInvocation).where(ToolInvocation.turn_id == turn_id)
            .order_by(ToolInvocation.created_at.asc(), literal_column("toolinvocation.rowid").asc())
            .limit(TURN_ROWS_MAX)
        ))
        for r in rows:
            db.expunge(r)
    return [r for r in rows if not getattr(r, "rehearsed", False)]


def turn_unit(platform: Any, *, words: str, turn_id: str, thread_id: str, folder: str,
              attachments: Iterable[Any] = (), now: datetime) -> "Any | None":
    """This turn as a unit, the way the night reads a chat task, or None when
    its owner cannot be worked out. BLOCKING; RAISES when a table cannot be
    read (the caller shows nothing)."""
    from dataclasses import replace

    from ..workmap.clients import store as client_store
    from .repeats import CHAT, UNKNOWN_OWNER, Unit, _kind, _owner_key, _tools_of

    rows = _turn_rows(platform.engine, turn_id)
    tools, kinds_in, kinds_out, paths = _tools_of(rows)
    for name in attachments or ():
        kind = _kind(name)
        if kind:
            kinds_in.add(kind)
    unit = Unit(source=CHAT, ref=str(thread_id or ""), start=now.timestamp(), words=" ".join(str(words).split()),
                tools=tools, kinds_in=frozenset(kinds_in), kinds_out=frozenset(kinds_out))
    cmap = client_store.load_wall_map(platform.engine)  # RAISES: no line on a guess
    owner = _owner_key(cmap, folder, unit.words, paths)
    if owner == UNKNOWN_OWNER:
        return None
    return replace(unit, owner=owner)


def matches_row(unit: Any, row: Any, *, now: datetime) -> int:
    """How many times this kind of task will have been done once ``unit``
    counts (the row's tasks + 1), or 0 when ``unit`` does not complete it:
    another owner, a day it already has, past the five weeks, or not every
    task the same kind by ``repeats.matches``. Pure."""
    from .repeats import WINDOW_DAYS, day_of, matches

    if str(getattr(row, "owner", "") or "") != str(unit.owner or ""):
        return 0
    try:
        days = set(json.loads(getattr(row, "days_json", "") or "[]"))
    except (TypeError, ValueError):
        return 0
    if day_of(unit.start).isoformat() in days:
        return 0
    oldest = float(getattr(row, "oldest", 0.0) or 0.0)
    if not math.isfinite(oldest) or unit.start - oldest > WINDOW_DAYS * 86400:
        return 0
    units = units_of(row)
    if not units or not all(matches(unit, u) for u in units):
        return 0
    return len(units) + 1


def claim_for_turn(platform: Any, *, words: str, turn_id: str, thread_id: str, folder: str,
                   attachments: Iterable[Any] = (), low_trust: bool, ended_well: bool,
                   deadline: "float | None" = None, now: "datetime | None" = None,
                   ) -> "dict[str, Any] | None":
    """The reply's ``repeat_line`` (module docstring), claimed for this one
    reply, or None. Past ``deadline`` (``time.monotonic``) it claims nothing:
    the reply went out without it. BLOCKING; RAISES when a record cannot be
    read (the caller says nothing)."""
    from sqlalchemy import update
    from sqlmodel import select

    from ..core.db import session_scope
    from ..improve import night_review as NR
    from ..templates import MIN_TOKENS, task_tokens

    if gate_closed(platform) or low_trust or not ended_well:
        return None
    if len(task_tokens(words or "")) < MIN_TOKENS:
        return None
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    last = NR.last_night(platform.engine, platform.config, moment.astimezone())
    if last is None:
        return None
    with session_scope(platform.engine) as db:
        rows = list(db.exec(
            select(RepeatWatchRecord)
            .where(RepeatWatchRecord.night == last.night, RepeatWatchRecord.status == WAITING)
            .order_by(RepeatWatchRecord.created_at.asc()).limit(ROWS_MAX)  # type: ignore[attr-defined]
        ))
        for r in rows:
            db.expunge(r)
    if not rows:
        return None
    unit = turn_unit(platform, words=words, turn_id=turn_id, thread_id=thread_id, folder=folder,
                     attachments=attachments, now=moment)
    if unit is None:
        return None
    for row in rows:
        times = matches_row(unit, row, now=moment)
        if not times:
            continue
        if deadline is not None and time.monotonic() > deadline:
            return None
        with session_scope(platform.engine) as db:
            res = db.exec(
                update(RepeatWatchRecord)  # type: ignore[call-overload]
                .where(RepeatWatchRecord.id == row.id, RepeatWatchRecord.status == WAITING,
                       RepeatWatchRecord.night == last.night)
                .values(status=SHOWN, shown_at=utcnow(), shown_in=str(thread_id or "")[:80])
            )
            if deadline is not None and time.monotonic() > deadline:
                # The write waited (a lock) past the reply: the reply went out
                # without the line, so the line is not used up.
                db.rollback()
                return None
            db.commit()
            if not getattr(res, "rowcount", 0):
                continue  # another reply took it a moment ago
        return line_of(row.id, times)
    return None


# --------------------------------------------------------------------------- #
# the answers (BLOCKING)
# --------------------------------------------------------------------------- #
class RepeatRefused(Exception):
    def __init__(self, status: int, words: str) -> None:
        super().__init__(words)
        self.status = status
        self.words = words


NOT_FOR_THIS_NOTE = "OK. Iron Jarvis won't draft a skill for this."
#: The review of 19-c: "Not for this" given after tonight's review already
#: wrote the draft. The draft waiting in Improvements is taken out (rejected)
#: in the same write, and the note says so.
DRAFT_TAKEN_OUT_NOTE = "OK. The skill draft for this was taken out of Improvements, and Iron Jarvis won't draft another."
#: ... and after the owner already added that draft as a skill: nothing the
#: owner added is taken away by this press; the note says where it is.
SKILL_ADDED_NOTE = ("A skill for this was already added: {name}. Iron Jarvis won't draft another. "
                    "To remove it, open the Skills page.")
GONE_WORDS = "That was already answered, so nothing changed."
STOP_NOTE = ("Iron Jarvis won't point out repeats under replies any more. Turn it back on in Settings, "
             "under Night review.")


def decline(engine: Any, row_id: str) -> dict[str, Any]:
    """"Not for this": the row ``declined`` (a compare-and-set from waiting
    or shown) and, in the SAME transaction, every waiting or held candidate
    that holds one of its tasks dismissed, and every skill DRAFT still
    waiting in Improvements that holds one of them rejected (the review of
    19-c: the line stays answerable after tonight's review wrote the draft).
    The note says what really happened: nothing drafted yet
    (:data:`NOT_FOR_THIS_NOTE`), a draft taken out
    (:data:`DRAFT_TAKEN_OUT_NOTE`), or a skill the owner already added, left
    as it is (:data:`SKILL_ADDED_NOTE`). 404 for no such row, 409 for one
    already answered. BLOCKING."""
    from sqlalchemy import update
    from sqlmodel import select

    from ..core.db import session_scope
    from ..skills.learning_models import HELD, SkillCandidateRecord as C, SkillProposalRecord as P
    from .repeats import _ref_of, load_evidence

    rid = str(row_id or "")
    if not ID_RE.fullmatch(rid):
        raise RepeatRefused(404, "There is no such line.")
    with session_scope(engine) as db:
        row = db.get(RepeatWatchRecord, rid)
        if row is None:
            raise RepeatRefused(404, "There is no such line.")
        res = db.exec(
            update(RepeatWatchRecord)  # type: ignore[call-overload]
            .where(RepeatWatchRecord.id == rid,
                   RepeatWatchRecord.status.in_([WAITING, SHOWN]))  # type: ignore[attr-defined]
            .values(status=DECLINED, answered_at=utcnow())
        )
        if not getattr(res, "rowcount", 0):
            db.rollback()
            raise RepeatRefused(409, GONE_WORDS)
        mine = {(u.ref, u.start) for u in units_of(row)}
        dismissed = 0
        for cand in db.exec(select(C).where(
            C.status.in_(["pending", HELD]),  # type: ignore[attr-defined]
            C.evidence_json.is_not(None), C.evidence_json != "",  # type: ignore[union-attr]
        )):
            got = load_evidence(cand.evidence_json).get("units") or []
            if any(isinstance(u, dict) and (_ref_of(u), float(u.get("start") or 0.0)) in mine for u in got):
                cand.status = "dismissed"
                db.add(cand)
                dismissed += 1
        rejected = 0
        added: list[str] = []
        for prop in db.exec(select(P).where(
            P.kind == "create", P.status.in_(["pending", "approved"]),  # type: ignore[attr-defined]
            P.evidence_json.is_not(None), P.evidence_json != "",  # type: ignore[union-attr]
        )):
            got = load_evidence(prop.evidence_json).get("units") or []
            if not any(isinstance(u, dict) and (_ref_of(u), float(u.get("start") or 0.0)) in mine for u in got):
                continue
            if prop.status == "pending":
                prop.status = "rejected"
                prop.decided_at = utcnow()
                db.add(prop)
                rejected += 1
            else:
                added.append(str(prop.skill_name or ""))
        db.commit()
    if added:
        note = SKILL_ADDED_NOTE.format(name=added[0] or "a skill")
    elif rejected:
        note = DRAFT_TAKEN_OUT_NOTE
    else:
        note = NOT_FOR_THIS_NOTE
    return {"ok": True, "note": note, "dismissed": dismissed, "rejected": rejected}


__all__ = [
    "DECLINED", "DRAFT_TAKEN_OUT_NOTE", "ID_RE", "NOT_FOR_THIS_NOTE", "SKILL_ADDED_NOTE", "RepeatRefused", "RepeatWatchRecord", "SHOWN", "STOP_NOTE",
    "WAITING", "claim_for_turn", "clean_line", "decline", "declined_words", "gate_closed", "held_tasks",
    "line_of", "matches_row", "save_watch", "turn_unit", "units_of",
]
