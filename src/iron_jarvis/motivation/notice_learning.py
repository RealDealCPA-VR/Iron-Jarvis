"""It learns which kinds you want (next leaps 03-d; build-out plan R5.2,
idea 03 "Jarvis notices things about your real work";
``docs/next-leaps/01-comes-to-you-and-scroll-back.md``, phase 03-d).

Everything here is COMPUTED FROM THE ROWS the suggestions already leave
(``ProposalRecord`` with ``source == "notice"``: ``kind``, ``status``,
``decided_at``). Nothing new is stored, no model is called, nothing is sent.

THE QUESTION (:func:`answer_no`, the ONE writer of a No to a suggestion from
the record; ``POST /proposals/{id}/reject`` calls it, and every other door
that says No presses that route: Improvements, the line under a chat reply,
chat's ``suggestion_answer``, the numbered answer on a two-way destination):
the No that makes :data:`ASK_AFTER` (3) No answers IN A ROW for one kind
carries "Stop suggesting this kind?" (:func:`ask_view`). In a row = the
answers to that kind on record, newest first (a Yes ends the run; a
suggestion Iron Jarvis withdrew is not an answer). Exactly once: only the
No that CHANGED the row (a second press of the same No, or a No on a row
that was already answered, changes nothing and asks nothing), and only the
third (the fourth, fifth... in the same run ask nothing). The write and the
count run under ONE lock (:data:`_ANSWER_LOCK`) in ONE transaction, so two
Nos pressed at once never both count themselves third; the write is ONE
conditional UPDATE (only a ``pending`` or ``withdrawn`` row), so a Yes
pressed at the same moment on another door, which does not take the lock,
is never written over. Never asked for a
Stop (that already stops the kind), nor for a kind that is off.

THE ORDER (:func:`rank`, :func:`by_rank`): kinds you say Yes to come first.
A kind's score is ``(yes + 1) / (yes + no + 2)`` over the answers of the
last :data:`LEARN_DAYS` days (a kind never answered scores 0.5). Used where
suggestions compete or are listed: the pass that makes new ones
(``notices.pass_once``, which the daily limit makes scarce), the line under a
chat reply (``notices.line_for_turn``) and the Improvements list
(``inbox/collect._noticed``, which chat's ``suggestion_list`` reads). A
stable sort: inside one kind the order is what it was.

KINDS YOU STOPPED (:func:`stopped_kinds`): each kind whose own switch is
off, while the master switch is on; a mail or calendar kind only when it
made a suggestion once (it was on, then stopped: a declined offer is never
re-offered here, G10). Improvements lists them with "Suggest again"
(``POST /notices/kinds/{kind}/on``, through the one settings writer, Undo).

THE COUNTS (:func:`metrics`): per kind, made, Yes, No, withdrawn, waiting
and the share of answers that were Yes, on ``GET /autonomy/metrics``.

Everything here is BLOCKING (SQLite) and runs off the event loop.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, TypeVar

from sqlalchemy import func, update
from sqlmodel import select

from ..core.db import session_scope
from .models import ProposalRecord
from . import notices as N

log = logging.getLogger(__name__)

#: The No that makes this many No answers in a row for one kind asks once.
ASK_AFTER = 3
#: The answers the order learns from: the last this many days.
LEARN_DAYS = 90
YES_STATUSES: tuple[str, ...] = ("approved", "executed", "executing")
NO_STATUS = "rejected"
#: A No lands on a suggestion that waits, or on one Iron Jarvis withdrew
#: (the owner still said No to that subject). Never over a Yes or a No.
TAKES_A_NO: tuple[str, ...] = ("pending", "withdrawn")

#: The words (VOCABULARY.md, idea 03, phase 03-d).
ASK_QUESTION = "Stop suggesting this kind?"
ASK_WHY = "That is your third No in a row to {words}."
ASK_STOP = "Stop suggesting this kind"
ASK_KEEP = "Keep suggesting"
STOPPED_HEAD = "Kinds you stopped"
SUGGEST_AGAIN = "Suggest again"
STOP_NOTE = ("Iron Jarvis won't suggest {words} again. "
             "Turn them back on in Settings › Automation.")
AGAIN_NOTE = "Iron Jarvis will suggest these again: {words}."
#: A No (or a Yes) pressed on a suggestion that was already answered, here or
#: on another door: the route's refusal, in plain words (never the row's
#: status; ``notice_phone.NOT_WAITING`` and the dashboard's
#: ``WORK_NOTICE_GONE`` say the same in their own sentence).
ALREADY_ANSWERED = "That suggestion was already answered, so nothing changed."
#: A suggestion that is no longer there (removed, or never was).
NOT_THERE = "That suggestion is no longer there, so nothing changed."
#: Suggest again while the master switch is off: said, never a silent no-op.
MASTER_OFF_NOTE = ("Suggestions about your work are off in Settings › Automation, so none come until "
                   "you turn them on.")
#: A mail or calendar kind says what turning it back on reads.
AGAIN_READS: dict[str, str] = {
    N.KIND_NO_REPLY: "It reads subjects and dates only, no message text.",
    N.KIND_COMING_UP: "It reads titles and dates only, no event text.",
}

#: One No at a time: its write and the count of the run it ends are read and
#: written together (a check made outside the lock its write is under could
#: let two Nos pressed at once both count themselves third).
_ANSWER_LOCK = threading.Lock()

T = TypeVar("T")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)


def _answered_at() -> Any:
    """When a row was answered: ``decided_at`` (an older row with none: when
    it was made)."""
    return func.coalesce(ProposalRecord.decided_at, ProposalRecord.created_at)


# --------------------------------------------------------------------------- #
# the No, and the question it may carry
# --------------------------------------------------------------------------- #
@dataclass
class NoAnswer:
    """What :func:`answer_no` did: the row's ``status`` now, its ``kind``,
    whether THIS call changed it, and ``ask``: the kind the question is
    about ("" = no question)."""

    status: str
    kind: str
    changed: bool
    ask: str = ""


def _ends_a_run_of(db: Any, kind: str, pid: str) -> int:
    """How many No answers in a row ``pid``'s No makes for ``kind``: 1 plus
    the No answers right before it, newest first (counted up to
    :data:`ASK_AFTER`; a Yes ends the run). Reads only."""
    before = list(db.exec(
        select(ProposalRecord.status)
        .where(ProposalRecord.source == N.SOURCE, ProposalRecord.kind == kind, ProposalRecord.id != pid)
        .where(ProposalRecord.status.in_((*YES_STATUSES, NO_STATUS)))  # type: ignore[attr-defined]
        .order_by(_answered_at().desc(), ProposalRecord.id.desc())  # type: ignore[attr-defined]
        .limit(ASK_AFTER)
    ))
    run = 1
    for status in before:
        if status != NO_STATUS:
            break
        run += 1
    return run


def answer_no(platform: Any, proposal_id: str, *, stop: bool = False,
              now: "datetime | None" = None) -> "NoAnswer | None":
    """THE No to a suggestion from the record (module docstring). None when
    ``proposal_id`` is gone or is not a suggestion from the record (the
    caller's own path answers it). The row turns ``rejected`` (with
    ``decided_at``) only from :data:`TAKES_A_NO`; anything else is left as
    it is (``changed`` False, no question). ``ask`` is the kind when this No
    is exactly the :data:`ASK_AFTER`-th in a row, not a Stop, and the kind
    is on. BLOCKING; RAISES when the row cannot be written."""
    when = _naive(now) or _now()
    with _ANSWER_LOCK, session_scope(platform.engine) as db:
        rec = db.get(ProposalRecord, str(proposal_id or ""))
        if rec is None or rec.source != N.SOURCE:
            return None
        kind = str(rec.kind or "")
        if rec.status not in TAKES_A_NO:
            return NoAnswer(status=str(rec.status), kind=kind, changed=False)
        # ONE conditional write (compare-and-set in SQL): a Yes pressed on
        # another door does not take this lock, so a Yes that lands between
        # the read above and this write leaves no row to change, and the No
        # is "already answered" instead of written over the Yes.
        wrote = db.execute(
            update(ProposalRecord)
            .where(ProposalRecord.id == rec.id)
            .where(ProposalRecord.status.in_(TAKES_A_NO))  # type: ignore[attr-defined]
            .values(status=NO_STATUS, decided_at=when)
            .execution_options(synchronize_session=False)
        )
        if not wrote.rowcount:
            db.rollback()
            db.refresh(rec)
            return NoAnswer(status=str(rec.status), kind=kind, changed=False)
        ask = ""
        if not stop and kind in N.SETTING_OF and N.kind_on(platform, kind) \
                and _ends_a_run_of(db, kind, rec.id) == ASK_AFTER:
            ask = kind
        db.commit()
        return NoAnswer(status=NO_STATUS, kind=kind, changed=True, ask=ask)


def ask_view(kind: str) -> dict[str, Any]:
    """The question a reject route's answer carries (``ask_stop``): its
    words and the ONE route its Stop presses. Keep suggesting presses
    nothing."""
    words = N.kind_words(kind)
    return {
        "kind": kind,
        "question": ASK_QUESTION,
        "why": ASK_WHY.format(words=words),
        "stop": {"label": ASK_STOP, "method": "POST", "path": f"/notices/kinds/{kind}/stop", "body": {},
                 "note": STOP_NOTE.format(words=words), "confirm": False, "blocked": ""},
        "keep": {"label": ASK_KEEP},
    }


def ask_words(kind: str) -> str:
    """The question in one line, for chat and a two-way destination."""
    return f"{ASK_WHY.format(words=N.kind_words(kind))} {ASK_QUESTION}"


# --------------------------------------------------------------------------- #
# the order: kinds you say Yes to come first
# --------------------------------------------------------------------------- #
def answers_by_kind(engine: Any, now: "datetime | None" = None,
                    days: int = LEARN_DAYS) -> dict[str, tuple[int, int]]:
    """``{kind: (yes, no)}`` over the answers of the last ``days`` days.
    BLOCKING; RAISES when the rows cannot be read."""
    since = (_naive(now) or _now()) - timedelta(days=days)
    out: dict[str, list[int]] = {}
    with session_scope(engine) as db:
        for kind, status, n in db.exec(
            select(ProposalRecord.kind, ProposalRecord.status, func.count())
            .where(ProposalRecord.source == N.SOURCE)
            .where(ProposalRecord.status.in_((*YES_STATUSES, NO_STATUS)))  # type: ignore[attr-defined]
            .where(_answered_at() >= since)
            .group_by(ProposalRecord.kind, ProposalRecord.status)
        ):
            got = out.setdefault(str(kind or ""), [0, 0])
            got[0 if status in YES_STATUSES else 1] += int(n or 0)
    return {k: (v[0], v[1]) for k, v in out.items()}


def score(yes: int, no: int) -> float:
    return (yes + 1) / (yes + no + 2)


def rank(engine: Any, now: "datetime | None" = None) -> dict[str, float]:
    """``{kind: score}`` (module docstring); a kind with no answers is not
    in it (it scores 0.5). Never raises: unreadable = no order learned."""
    try:
        return {k: score(y, n) for k, (y, n) in answers_by_kind(engine, now).items()}
    except Exception:  # noqa: BLE001 — the order is a nicety, never a lost list
        log.debug("work notices: the answers could not be read for the order", exc_info=True)
        return {}


def by_rank(items: Iterable[T], ranks: dict[str, float], kind_of: Callable[[T], Any]) -> list[T]:
    """``items`` with the kinds you say Yes to first; a STABLE sort, so
    inside one kind (and between kinds that score the same) the order is
    what it was."""
    return sorted(items, key=lambda it: -ranks.get(str(kind_of(it) or ""), 0.5))


# --------------------------------------------------------------------------- #
# kinds you stopped
# --------------------------------------------------------------------------- #
def _ever_made(engine: Any) -> set[str]:
    with session_scope(engine) as db:
        return {str(k) for k in db.exec(
            select(ProposalRecord.kind).where(ProposalRecord.source == N.SOURCE).distinct()
        ) if k}


def stopped_kinds(platform: Any) -> list[dict[str, Any]]:
    """Each kind whose OWN switch is off (``False``), in the order of
    ``notices.KINDS``, while the master switch is on: ``[{kind, words,
    setting, reads}]``. A mail or calendar kind only when it made a
    suggestion once (a declined offer is never re-offered here). BLOCKING;
    RAISES when the rows cannot be read."""
    if not N.master_on(platform):
        return []
    cfg = N._cfg(platform)
    off = [k for k in N.KINDS if getattr(cfg, N.SETTING_OF[k], None) is False]
    if not off:
        return []
    made = _ever_made(platform.engine) if any(k in N.OFF_UNTIL_ON for k in off) else set()
    return [
        {"kind": k, "words": N.kind_words(k), "setting": N.SETTING_OF[k], "reads": AGAIN_READS.get(k, "")}
        for k in off if k not in N.OFF_UNTIL_ON or k in made
    ]


# --------------------------------------------------------------------------- #
# the counts on GET /autonomy/metrics
# --------------------------------------------------------------------------- #
def metrics(platform: Any, days: int = 30, now: "datetime | None" = None) -> dict[str, Any]:
    """Per kind, the suggestions MADE in the last ``days`` days and what
    became of them: ``made``, ``yes``, ``no``, ``withdrawn``, ``waiting``,
    ``rate`` (the share of the answers that were Yes; None with no answer
    yet), ``on`` (its switches) and ``score`` (the order, :func:`rank`).
    BLOCKING; RAISES when the rows cannot be read."""
    when = _naive(now) or _now()
    since = when - timedelta(days=days)
    counts: dict[str, dict[str, int]] = {k: {} for k in N.KINDS}
    with session_scope(platform.engine) as db:
        for kind, status, n in db.exec(
            select(ProposalRecord.kind, ProposalRecord.status, func.count())
            .where(ProposalRecord.source == N.SOURCE)
            .where(ProposalRecord.created_at >= since)  # type: ignore[operator]
            .group_by(ProposalRecord.kind, ProposalRecord.status)
        ):
            if kind in counts:
                counts[kind][str(status)] = counts[kind].get(str(status), 0) + int(n or 0)
    ranks = {k: score(y, n) for k, (y, n) in answers_by_kind(platform.engine, when).items()}
    out = []
    for kind in N.KINDS:
        c = counts[kind]
        yes = sum(c.get(s, 0) for s in YES_STATUSES)
        no = c.get(NO_STATUS, 0)
        out.append({
            "kind": kind, "words": N.kind_words(kind), "made": sum(c.values()), "yes": yes, "no": no,
            "withdrawn": c.get("withdrawn", 0), "waiting": c.get("pending", 0),
            "rate": round(yes / (yes + no), 3) if yes + no else None,
            "on": N.kind_on(platform, kind), "score": round(ranks.get(kind, 0.5), 3),
        })
    return {"days": days, "ask_after": ASK_AFTER, "kinds": out}


__all__ = [
    "AGAIN_NOTE", "AGAIN_READS", "ALREADY_ANSWERED", "MASTER_OFF_NOTE", "NOT_THERE", "ASK_AFTER", "ASK_KEEP", "ASK_QUESTION", "ASK_STOP", "ASK_WHY", "LEARN_DAYS",
    "NO_STATUS", "NoAnswer", "STOPPED_HEAD", "STOP_NOTE", "SUGGEST_AGAIN", "TAKES_A_NO", "YES_STATUSES",
    "answer_no", "answers_by_kind", "ask_view", "ask_words", "by_rank", "metrics", "rank", "score",
    "stopped_kinds",
]
