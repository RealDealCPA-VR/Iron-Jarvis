"""Leap 06-c: rehearse first by default, and rehearse on the next real one.

A rule, a schedule or a goal Jarvis makes (in chat, or from any of its runs)
does not act for real until the user has seen what it would do. Its MODE says
how it waits (``ReflexRule.mode``, ``GoalContractRecord.mode``, a schedule's
``payload["mode"]``; NULL or "" on an older row reads ``live``):

* ``live`` -- it runs for real (every record a page makes, and every older one);
* ``rehearse_next`` -- its NEXT REAL signal (a rule) or time (a schedule) runs
  as a rehearsal instead (:func:`claim`): nothing is changed, the report goes
  to the chat that made it and to the bell (:func:`after_run`), and it stays
  this way until it is kept;
* ``rehearse_first`` -- it waits for the user: a real signal, time or try
  starts nothing, and its row says so (a goal: its first try waits too).

Keep it on any rehearsal of it, or "Keep it without rehearsing"
(:func:`go_live`), makes it ``live``. Only those two doors do: the mode is
read and written under ONE lock (:data:`_LOCK`), and the check that lets a
real signal start a rehearsal writes that rehearsal's row inside the same
lock, so two signals at once never start two.

The gates sit in the layer that would have acted: ``ReflexRouter.execute``
(every real signal of a rule), ``Scheduler._fire`` (every timed fire and the
start-up catch-up of a schedule), ``GoalEngine.run_iteration`` (every try a
person did not ask for) and ``ReflexRouter._schedule_once_more`` (a rule that
runs a schedule once more). A person's own press (Test, Run now) acts as
before: pages offer Rehearse and do not force it (D-06.1).

Every function here is BLOCKING unless it is ``async``.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from ..core.logging import get_logger

log = get_logger(__name__)

LIVE = "live"
FIRST = "rehearse_first"
NEXT = "rehearse_next"
MODES = (LIVE, FIRST, NEXT)

#: The kinds that have a mode.
KINDS = ("rule", "schedule", "goal")

#: How many times a day one rule or schedule is rehearsed on a real one
#: while it waits to be kept (counted from the rehearsal rows); the signals
#: after that start nothing that day. It bounds the usage and the notices.
NEXT_MAX_PER_DAY = 3
#: The window the count above is read over.
DAY = timedelta(hours=24)

# --- the words (VOCABULARY.md: "Ready to rehearse", "Keep it without
# rehearsing", "Changed since rehearsal") -----------------------------------

READY_WORDS = "Ready to rehearse"
KEEP_WITHOUT_WORDS = "Keep it without rehearsing"
CHANGED_WORDS = "Changed since rehearsal"
#: What a rule or schedule that waits for its next real one says.
NEXT_WORDS = "I will rehearse on the next real one and show you before it goes live."
#: What one that waits for the user says.
FIRST_WORDS = "It waits for you: rehearse it, or keep it without rehearsing."
#: A goal's own line (its first try waits).
GOAL_FIRST_WORDS = "Its first try waits for you: rehearse it, or keep it without rehearsing."
#: A real signal or time that started nothing, on the row.
HELD_FIRST_WORDS = "Not run: it waits for you to rehearse it, or to keep it without rehearsing."
HELD_RUNNING_WORDS = "Not run: its rehearsal on a real one is still running. Nothing was changed."
HELD_WAITING_WORDS = "Not run: its rehearsal on a real one waits for you. Keep it to let it run for real."
HELD_CAP_WORDS = (
    "Not run: it was rehearsed on a real one {n} times today, the most in a day. "
    "Keep it to let it run for real."
)
#: A real one that was rehearsed instead, on the row.
REHEARSED_WORDS = "Rehearsed on a real one instead of running: nothing was changed. Keep it to let it run."
#: A real one whose rehearsal could not start, on the row (never
#: :data:`REHEARSED_WORDS`: nothing was rehearsed).
NOT_READY_WORDS = "it could not get ready."
START_FAILED_WORDS = "Not run: its rehearsal on a real one could not start: {why}"


def start_failed_words(why: Any) -> str:
    """The row's words for a rehearsal on a real one that could not start,
    in its own words (one sentence for every door: the router, the
    scheduler's fire gate)."""
    text = " ".join(str(why or "").split()) or "it failed"
    if text[-1] not in ".!?":
        text += "."
    return START_FAILED_WORDS.format(why=text)


#: A real one whose rehearsal's run started but ended without finishing.
FINISH_FAILED_WORDS = "Not run: its rehearsal on a real one could not finish: {why}"


def finish_failed_words(why: Any) -> str:
    """The row's words for a rehearsal on a real one whose run started and
    then failed (the chat report's own "could not finish")."""
    text = " ".join(str(why or "").split()) or "it failed"
    if text[-1] not in ".!?":
        text += "."
    return FINISH_FAILED_WORDS.format(why=text)


#: A goal's try nobody asked for, while it waits.
GOAL_HELD_WORDS = "it waits for you to rehearse it, or to keep it without rehearsing"
#: A rule that would run a schedule once more, while that schedule waits.
ONCE_MORE_HELD_WORDS = "The schedule “{name}” waits to be kept, so it was not run again."
#: What a kept one does, on a chat card.
RUNS_FOR_REAL_WORDS = "Runs for real"
#: Keep it without rehearsing on something already live.
ALREADY_LIVE_WORDS = "It already runs for real."
#: A one-time schedule whose time went by while it waited.
RUNS_NOW_WORDS = "Its time went by while it waited, so it runs now."
#: The chat report's lead (the body after "From your rule “X”.").
REPORT_LEAD = "Rehearsed on a real one."
REPORT_TAIL = "Nothing was changed. It does not run for real until you keep it."
REPORT_FAILED = "The rehearsal on a real one could not finish: {why}. Nothing was changed."
#: A Local only subject's report in a chat that is not Local only.
REPORT_HOME = "What it would do stays on this PC: open its report."
#: How many items the chat report lists (its card lists them all).
REPORT_ITEMS = 5

#: The snapshot mark of a Keep it without rehearsing change, so ONLY its
#: Undo puts back how the record waited (``settings/records``).
MODE_CHANGE_MARK = "_mode_change"

#: The one lock every mode read-and-write and every "start a rehearsal on a
#: real one" check-and-write of this module is under. A schedule's mode lives
#: in its ``payload_json``, so every other read-modify-write of that payload
#: (``Scheduler.update_task``, a project's delete untagging it) takes it too
#: (:data:`MODE_LOCK`), or it could write back a mode it read before a Keep.
_LOCK = threading.Lock()
MODE_LOCK = _LOCK


def norm(value: Any) -> str:
    """A stored mode, read safely: NULL, "" and ``live`` are LIVE (every row
    older than 06-c); ``rehearse_next`` is NEXT; anything else (a hand edit,
    junk) WAITS (FIRST): the safe direction."""
    text = str(value or "").strip().lower()
    if text in ("", LIVE):
        return LIVE
    if text == NEXT:
        return NEXT
    return FIRST


def _payload(raw: Any) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}") if isinstance(raw, str) else (raw or {})
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def mode_of(kind: str, row: Any) -> str:
    """The mode of a rule, schedule or goal row (or a snapshot dict). Pure."""
    if row is None:
        return LIVE
    if kind == "schedule":
        # Only a TASK schedule has a mode: a workflow's or an event's payload
        # is its own (a key named "mode" there is not ours).
        task_kind = row.get("kind") if isinstance(row, dict) else getattr(row, "kind", None)
        if task_kind not in (None, "", "task"):
            return LIVE
        raw = row.get("payload_json") if isinstance(row, dict) else getattr(row, "payload_json", "")
        if isinstance(row, dict) and isinstance(row.get("payload"), dict):
            return norm(row["payload"].get("mode"))
        return norm(_payload(raw).get("mode"))
    value = row.get("mode") if isinstance(row, dict) else getattr(row, "mode", None)
    return norm(value)


def rehearsable(kind: str, row: Any) -> bool:
    """Can this subject be rehearsed at all? A rule that starts a workflow
    and a schedule of a workflow, an event or a recorded browser task
    cannot (their rehearsal is refused in words, 06-a/07-b), so they are
    never made to wait for one. Pure."""
    if kind == "rule":
        return str(getattr(row, "action", "") or "") in ("session", "remote_agent")
    if kind == "schedule":
        if str(getattr(row, "kind", "") or "") != "task":
            return False
        payload = _payload(getattr(row, "payload_json", ""))
        return "browser" not in payload and "replay" not in payload
    return kind == "goal"


def create_mode(kind: str, row: Any, rehearse_first: Any) -> str:
    """The mode a record Jarvis makes starts in (D-06.1: rehearse first
    unless the user said not to). A rule or a schedule waits for its NEXT
    real one (it waits on something that has not happened yet); a goal waits
    for the user (its first try would start at once). Pure."""
    if rehearse_first is False or not rehearsable(kind, row):
        return LIVE
    return NEXT if kind in ("rule", "schedule") else FIRST


# --- skipping the rehearsal is the PERSON's yes, on a card ------------------

#: The approval card's line when a create tool is asked to make something
#: run for real at once (``rehearse_first: false``).
KEEP_LIVE_NEW_WORDS = "Keep it without rehearsing: it runs for real from the start, with no rehearsal first"
#: ... and when an update tool is asked to keep one that waits
#: (``keep_without_rehearsing: true``).
KEEP_LIVE_NOW_WORDS = "Keep it without rehearsing: it runs for real from now on, with no rehearsal first"
#: The short form the ledger row and the bell carry.
KEEP_LIVE_NOTE = "kept without rehearsing"


def asks_to_skip(kind: str, row: Any, args: Any) -> bool:
    """Does this CREATE call ask for a record that would be rehearsed first
    to run for real at once (``rehearse_first: false``)? A subject that
    cannot be rehearsed is live anyway, so its flag asks for nothing. Pure."""
    return isinstance(args, dict) and args.get("rehearse_first") is False and rehearsable(kind, row)


def keep_live_check(words: str = KEEP_LIVE_NEW_WORDS, *, note: str = KEEP_LIVE_NOTE) -> Any:
    """The tool's OWN check (``Tool.spend_check``) for a call that skips the
    rehearsal: the model's argument alone never does it. Every lane reads it
    (``tools/base.spend_checks_for``): the chat page shows the card with
    ``words`` in every level but "Don't ask" (the person's own standing
    choice, as for every card), Auto's judge never answers it, and a run
    nobody is watching, the POST lane, a workflow step and a script refuse
    the call in words (nothing is made live). Pure."""
    from .base import SpendCheck

    return SpendCheck(ask=True, words=words, cost_note=note, dont_ask_skips=True, attended_only=True)


def waiting_words(kind: str, mode: str) -> str:
    """The row's line for a subject that waits ("" for a live one). Pure."""
    if mode == LIVE:
        return ""
    if mode == NEXT:
        return NEXT_WORDS
    return GOAL_FIRST_WORDS if kind == "goal" else FIRST_WORDS


def _model(kind: str) -> Any:
    if kind == "rule":
        from ..reflex.models import ReflexRule

        return ReflexRule
    if kind == "schedule":
        from ..scheduling.models import ScheduledTaskRecord

        return ScheduledTaskRecord
    if kind == "goal":
        from ..goals.models import GoalContractRecord

        return GoalContractRecord
    if kind == "workflow":
        # No mode (a workflow runs when it is started); only its shape and
        # ``rehearsed_at`` are read here (:func:`keep_subject`).
        from ..workflows.models import WorkflowRecord

        return WorkflowRecord
    raise ValueError(f"no mode on {kind!r}")


def _write_mode(row: Any, kind: str, mode: str) -> None:
    if kind == "schedule":
        payload = _payload(row.payload_json)
        payload["mode"] = mode
        row.payload_json = json.dumps(payload, default=str)
    else:
        row.mode = mode


def stored_mode(engine: Any, kind: str, subject_id: str) -> "str | None":
    """The mode in the database now (None when the subject is gone)."""
    with session_scope(engine) as db:
        row = db.get(_model(kind), str(subject_id or ""))
        return None if row is None else mode_of(kind, row)


def set_mode(engine: Any, kind: str, subject_id: str, mode: str) -> "str | None":
    """Write ``mode`` (compare under the lock): returns the mode it had, or
    None when the subject is gone. Writes the mode after a record is made
    for Keep it without rehearsing and an Undo of that; Keep it on a
    rehearsal's report writes it through ``keep_subject`` instead."""
    mode = norm(mode)
    with _LOCK, session_scope(engine) as db:
        row = db.get(_model(kind), str(subject_id or ""))
        if row is None:
            return None
        before = mode_of(kind, row)
        if before != mode:
            _write_mode(row, kind, mode)
            db.add(row)
            db.commit()
    if kind == "goal" and before != mode:
        _goal_changed(engine, subject_id)
    return before


def _goal_changed(engine: Any, goal_id: Any) -> None:
    """Leap 08-c: a goal that goes live (or back to waiting) is told to the
    goal waker, so what wakes it is heard from now on. Never raises."""
    try:
        from ..goals.store import notify_changed

        notify_changed(engine, str(goal_id or ""))
    except Exception:  # noqa: BLE001 — the mode stands
        log.warning("goal %s: its mode change was not told", goal_id, exc_info=True)


# --------------------------------------------------------------------------- #
# A real one, while it waits
# --------------------------------------------------------------------------- #


@dataclass
class Claim:
    """What a real signal or time may do: ``mode`` read under the lock;
    ``rehearsal`` the rehearsal row this one starts (NEXT, allowed), else
    ``words``: why it starts nothing (said on the row). LIVE: go on, for
    real."""

    mode: str
    rehearsal: Any = None
    words: str = ""


def _aware(dt: Any) -> "datetime | None":
    if not isinstance(dt, datetime):
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _next_rows(db: Any, kind: str, subject_id: str) -> list[Any]:
    from .rehearsal_store import RehearsalRecord

    return list(db.exec(
        select(RehearsalRecord)
        .where(RehearsalRecord.subject_kind == kind)
        .where(RehearsalRecord.subject_id == subject_id)
        .where(RehearsalRecord.origin == "next")
    ).all())


def _settle_running(platform: Any, kind: str, subject_id: str) -> None:
    """A rehearsal on a real one whose run already ended settles now, so a
    run a restart cut off never holds the next real one. Never raises."""
    try:
        from . import rehearsal_runs as RR

        with session_scope(platform.engine) as db:
            ids = [r.id for r in _next_rows(db, kind, subject_id) if r.status == "running"]
        for rid in ids:
            RR.report(platform, rid)
    except Exception:  # noqa: BLE001 — unsure: the row stays running and holds
        log.warning("could not settle the rehearsals of %s %s", kind, subject_id, exc_info=True)


def claim(platform: Any, kind: str, subject_id: str, *, name: str, sample: Any = None,
          now: "datetime | None" = None, shape: "str | None" = None) -> Claim:
    """A real signal (a rule) or time (a schedule) of ``subject_id``: may it
    act? Read and written under :data:`_LOCK` in one transaction: the mode,
    then (NEXT) whether a rehearsal on a real one is still running, a report
    OF WHAT IT DOES NOW waits to be kept, or the day's
    :data:`NEXT_MAX_PER_DAY` are used, then the new rehearsal's row.
    ``shape``: :func:`subject_shape` of the object the caller will rehearse
    (the stored subject's when not given), written on that row."""
    _settle_running(platform, kind, subject_id)
    from .rehearsal_store import RehearsalRecord, sample_record

    when = _aware(now) or utcnow()
    with _LOCK, session_scope(platform.engine) as db:
        row = db.get(_model(kind), str(subject_id or ""))
        mode = mode_of(kind, row)
        if mode == LIVE:
            return Claim(LIVE)
        if mode == FIRST:
            return Claim(FIRST, words=HELD_FIRST_WORDS)
        rows = _next_rows(db, kind, subject_id)
        if any(r.status == "running" for r in rows):
            return Claim(NEXT, words=HELD_RUNNING_WORDS)
        today = [r for r in rows if (_aware(r.created_at) or when) > when - DAY]
        now_shape = subject_shape(kind, row)
        if any(r.status == "ready" and r.kept_at is None and shows_now(r, now_shape) for r in today):
            # Its report waits for the user: one rehearsal on a real one a
            # day is enough to read (a failed one is tried again). A report
            # of what it did BEFORE an edit does not hold: Keep it on it is
            # refused (:func:`keep_subject`), so the new task is rehearsed.
            return Claim(NEXT, words=HELD_WAITING_WORDS)
        if len(today) >= NEXT_MAX_PER_DAY:
            return Claim(NEXT, words=HELD_CAP_WORDS.format(n=len(today)))
        rec = RehearsalRecord(
            subject_kind=kind,
            subject_id=str(subject_id),
            subject_name=" ".join(str(name or "").split())[:200],
            sample_json=json.dumps(sample_record(sample) if sample else {}),
            origin="next",
            created_at=when,
            subject_shape=now_shape if shape is None else str(shape or ""),
        )
        db.add(rec)
        db.commit()
        db.refresh(rec)
        db.expunge(rec)
        return Claim(NEXT, rehearsal=rec)


# --------------------------------------------------------------------------- #
# Keep it, and Keep it without rehearsing
# --------------------------------------------------------------------------- #


async def go_live(platform: Any, kind: str, subject_id: str) -> dict[str, Any]:
    """Make ``subject_id`` run for real from now on (Keep it on any of its
    rehearsals, Keep it without rehearsing, or the chat's
    ``keep_without_rehearsing``). ``{"ok", "previous", "words"}``; a goal
    that waited gets its first try now (its approval was the yes), and a
    one-time schedule whose time went by while it waited runs now."""
    import asyncio

    previous = await asyncio.to_thread(set_mode, platform.engine, kind, subject_id, LIVE)
    if previous is None:
        return {"ok": False, "previous": None, "words": f"The {kind} is no longer there."}
    return await went_live(platform, kind, subject_id, previous)


async def went_live(platform: Any, kind: str, subject_id: str, previous: "str | None") -> dict[str, Any]:
    """What follows a subject that waited going live (``previous`` is the
    mode it had): a goal's first try starts, a one-time schedule whose time
    went by runs now. ``{"ok", "previous", "words"}``."""
    import asyncio

    words = ""
    if previous not in (None, LIVE):
        if kind == "goal":
            words = await _first_try(platform, subject_id)
        elif kind == "schedule":
            words = await asyncio.to_thread(_rearm_one_time, platform, subject_id)
    return {"ok": True, "previous": previous, "words": words}


# --- what a subject does: the shape a rehearsal showed ----------------------

#: Keep it's answer when a schedule, workflow or goal changed after the
#: rehearsal (a rule's is ``reflex/limits.STALE_WORDS``).
STALE_WORDS = {
    "schedule": "The schedule changed after this rehearsal (what it does). Rehearse it again, then keep it.",
    "workflow": "The workflow changed after this rehearsal (its steps or where it works). "
                "Rehearse it again, then keep it.",
    "goal": "The goal changed after this rehearsal. Rehearse it again, then keep it.",
}


def stale_words(kind: str) -> str:
    """Keep it's refusal for a subject that changed after its rehearsal. Pure."""
    if kind == "rule":
        from ..reflex.limits import STALE_WORDS as RULE_STALE

        return RULE_STALE
    return STALE_WORDS.get(kind, "It changed after this rehearsal. Rehearse it again, then keep it.")


def _schedule_task(raw: Any) -> dict[str, Any]:
    data = _payload(raw) if not isinstance(raw, dict) else raw
    return {k: v for k, v in data.items() if k not in SCHEDULE_NOT_TASK}


def subject_shape(kind: str, row: Any) -> str:
    """A fingerprint of what ``row`` DOES, compared the way an edit compares
    it when it clears ``rehearsed_at``: a rule's what-it-does, what starts
    it and where it works (``reflex/limits.shape``, every action); a
    schedule's kind and task (every payload key but
    :data:`SCHEDULE_NOT_TASK`); a workflow's steps and folder; a goal's
    contract, agent and project. "" for no row. Pure."""
    import hashlib

    if row is None:
        return ""
    if kind == "rule":
        from ..reflex.limits import shape

        return shape(row)
    if kind == "schedule":
        data: Any = {"kind": getattr(row, "kind", ""), "task": _schedule_task(getattr(row, "payload_json", ""))}
    elif kind == "workflow":
        data = {"steps": getattr(row, "steps_json", ""), "folder": getattr(row, "folder", "") or ""}
    elif kind == "goal":
        data = {k: getattr(row, k, None) for k in ("contract_text", "agent_type", "project_id")}
    else:
        return ""
    raw = json.dumps(data, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def current_shape(engine: Any, kind: str, subject_id: str) -> "str | None":
    """:func:`subject_shape` of the stored subject (None when it is gone or
    has no shape). Never raises."""
    try:
        with session_scope(engine) as db:
            row = db.get(_model(kind), str(subject_id or ""))
            return None if row is None else subject_shape(kind, row)
    except Exception:  # noqa: BLE001 — an offer, or a table not there
        return None


def shows_now(rec: Any, now_shape: str) -> bool:
    """Does the rehearsal ``rec`` show what its subject does NOW? A row
    older than the shape (none written) is taken to: only a subject that
    already runs for real can be kept on one (:func:`keep_subject`). Pure."""
    said = str(getattr(rec, "subject_shape", "") or "")
    return not said or said == now_shape


def _hold_writes(db: Any, model: Any, subject_id: str) -> None:
    """Take SQLite's write lock for this transaction BEFORE the subject is
    read (a no-op UPDATE of its row), so no edit from any door (the rule
    page, chat, the scheduler's thread) can land between the check of what
    it does and the write that keeps it."""
    from sqlalchemy import update

    db.execute(update(model).where(model.id == str(subject_id or "")).values(id=model.id))


def keep_subject(engine: Any, rec: Any, when: datetime, *, also: str = "") -> dict[str, Any]:
    """Keep it on the rehearsal ``rec``, in ONE transaction under
    :data:`_LOCK` that holds SQLite's write lock from before the read: the
    subject must still do what the rehearsal showed (:func:`subject_shape`
    against ``rec.subject_shape``; a row with no shape keeps only a subject
    that already runs for real), then ``rehearsed_at`` is stamped and (a
    rule, schedule or goal) it goes LIVE. ``{"status": "ok" | "stale" |
    "gone", "previous": the mode it had}``. Nothing is written unless ok.
    ``also``: the one other shape that is still what it showed (a rule
    whose folder Keep it itself just pinned, ``reflex/limits.keep``)."""
    kind = str(getattr(rec, "subject_kind", "") or "")
    if kind not in KINDS and kind != "workflow":
        return {"status": "gone", "previous": None}
    model = _model(kind)
    with _LOCK, session_scope(engine) as db:
        _hold_writes(db, model, rec.subject_id)
        row = db.get(model, str(rec.subject_id or ""))
        if row is None:
            return {"status": "gone", "previous": None}
        previous = mode_of(kind, row) if kind in KINDS else LIVE
        said = str(getattr(rec, "subject_shape", "") or "")
        now_shape = subject_shape(kind, row)
        if (said and now_shape not in (said, also)) or (not said and previous != LIVE):
            return {"status": "stale", "previous": previous}
        row.rehearsed_at = when
        if previous != LIVE:
            _write_mode(row, kind, LIVE)
        db.add(row)
        db.commit()
    if kind == "goal" and previous != LIVE:
        _goal_changed(engine, rec.subject_id)
    return {"status": "ok", "previous": previous}


async def _first_try(platform: Any, goal_id: str) -> str:
    """A goal that waited: its first try starts now (``goals/tools``'s own
    launcher, with every gate of a try inside). Never raises."""
    try:
        from ..goals.tools import start_first_try

        engine = getattr(platform, "goal_engine", None)
        if engine is None:
            return ""
        return await start_first_try(platform, engine, goal_id)
    except Exception:  # noqa: BLE001 — the goal is live; Run now still works
        log.warning("goal %s: its first try did not start", goal_id, exc_info=True)
        return ""


def _rearm_one_time(platform: Any, schedule_id: str) -> str:
    """A ONE-TIME schedule that never ran for real (``last_run`` unset)
    whose time went by while it waited runs now: re-armed a few seconds out
    (``Scheduler.update_task``, the one door that re-arms). "" otherwise."""
    sched = getattr(platform, "scheduler", None)
    if sched is None:
        return ""
    from ..scheduling.models import ScheduledTaskRecord

    with session_scope(platform.engine) as db:
        row = db.get(ScheduledTaskRecord, str(schedule_id or ""))
        if row is None or row.trigger_type != "date" or row.last_run is not None or row.run_at is None:
            return ""
        name = row.name
    try:
        from ..scheduling.service import _aware as _sched_aware

        if _sched_aware(row.run_at, sched.scheduler.timezone) > utcnow():
            return ""
        sched.update_task(name, run_at=utcnow() + timedelta(seconds=5), enabled=True)
    except Exception:  # noqa: BLE001 — it is live; Run now still works
        log.warning("schedule %s: could not be re-armed", name, exc_info=True)
        return ""
    return RUNS_NOW_WORDS


# --------------------------------------------------------------------------- #
# The report of a rehearsal on a real one: in its chat and on the bell
# --------------------------------------------------------------------------- #


def _subject_local_only(platform: Any, kind: str, subject_id: str) -> bool:
    try:
        with session_scope(platform.engine) as db:
            row = db.get(_model(kind), str(subject_id or ""))
            if row is None:
                return False
            if kind == "schedule":
                return _payload(row.payload_json).get("local_only") is True
            return getattr(row, "local_only", False) is True
    except Exception:  # noqa: BLE001 — unsure: keep the words home
        return True


def _report_body(view: dict[str, Any]) -> str:
    if view.get("status") == "failed":
        why = str(view.get("error") or "it could not run").rstrip(".")
        return REPORT_FAILED.format(why=why[:1].lower() + why[1:])
    lines = [f"{REPORT_LEAD} {view.get('sentence') or ''}".strip()]
    items = list(view.get("would") or [])
    for item in items[:REPORT_ITEMS]:
        asks = " (it would ask you first)" if item.get("would") == "ask" else ""
        lines.append(f"- Would {item.get('words')}{asks}")
    more = int(view.get("would_total") or len(items)) - min(len(items), REPORT_ITEMS)
    if more > 0:
        lines.append(f"- and {more} more")
    if view.get("guessed_words"):
        lines.append(str(view["guessed_words"]))
    lines.append(REPORT_TAIL)
    return "\n".join(lines)


def after_run(platform: Any, rehearsal_id: str) -> "dict[str, Any] | None":
    """A rehearsal's run ended (or a rehearsal on a real one settled with no
    run): when it is a rehearsal ON A REAL ONE that is now ready or failed
    and not told yet, mark it told (compare-and-set under the lock: it is
    told ONCE however many ends report it), write its report into the chat
    its subject reports to (``chat_delivery.report_to_chat``, the one
    writer, with its report card), and return the bell's payload: only for
    the FIRST told today for that subject (at most one notice a day each),
    else None. Never raises."""
    try:
        return _after_run(platform, rehearsal_id)
    except Exception:  # noqa: BLE001 — a report never breaks a run's end
        log.warning("rehearsal %s: its report could not be told", rehearsal_id, exc_info=True)
        return None


def _after_run(platform: Any, rehearsal_id: str) -> "dict[str, Any] | None":
    from . import rehearsal_runs as RR
    from .rehearsal_store import RehearsalRecord

    with session_scope(platform.engine) as db:
        rec = db.get(RehearsalRecord, str(rehearsal_id or ""))
        if rec is None or rec.origin != "next" or rec.told_at is not None:
            return None
    view = RR.report(platform, rehearsal_id)
    if view["status"] not in ("ready", "failed"):
        return None
    now = utcnow()
    with _LOCK, session_scope(platform.engine) as db:
        rec = db.get(RehearsalRecord, str(rehearsal_id))
        if rec is None or rec.told_at is not None:
            return None
        told_today = [
            r for r in _next_rows(db, rec.subject_kind, rec.subject_id)
            if r.told_at is not None and (_aware(r.told_at) or now) > now - DAY
        ]
        rec.told_at = now
        db.add(rec)
        db.commit()
        kind, sid, name = rec.subject_kind, rec.subject_id, rec.subject_name
    from ..agents import chat_delivery as cd
    from ..providers.egress import thread_local_only

    home = _subject_local_only(platform, kind, sid)
    thread = cd.report_target_of(platform.engine, kind, sid)
    if thread:
        words_home = home and not thread_local_only(platform.engine, thread)
        cd.report_to_chat(platform, thread, {
            "kind": kind,
            "name": "" if words_home else name,
            "id": sid,
            "outcome": "Rehearsed" if view["status"] == "ready" else "Could not rehearse",
            "words": REPORT_HOME if words_home else _report_body(view),
            "key": f"rehearsal:{rehearsal_id}",
            "rehearsal": {"id": rehearsal_id, "kind": kind, "name": "" if words_home else name},
        })
    if told_today:
        return None
    return {
        "rehearsal_id": rehearsal_id,
        "kind": kind,
        "subject_id": sid,
        # H-1: a Local only subject is never named where the phone may read.
        "name": None if home else name,
        "status": view["status"],
        "thread_id": thread or None,
    }


async def after_run_async(platform: Any, rehearsal_id: str) -> None:
    """:func:`after_run` off the loop, then the bell's ONE quiet row
    (``rehearsal.ready``) when it says so. Never raises."""
    import asyncio

    bell = await asyncio.to_thread(after_run, platform, rehearsal_id)
    if not bell:
        return
    bus = getattr(platform, "event_bus", None)
    if bus is None:
        return
    try:
        from ..core.events import EventType

        await bus.publish(EventType.REHEARSAL_READY, bell)
    except Exception:  # noqa: BLE001 — the chat report already landed
        log.warning("rehearsal %s: the bell could not be told", rehearsal_id, exc_info=True)


# --------------------------------------------------------------------------- #
# The rows: what a page and chat say about a subject
# --------------------------------------------------------------------------- #


def kept_ids(engine: Any, kind: str) -> set[str]:
    """The subjects of ``kind`` that had a rehearsal KEPT (any time). With
    ``rehearsed_at`` cleared by an edit, a subject in this set reads
    :data:`CHANGED_WORDS`. Never raises."""
    from .rehearsal_store import RehearsalRecord

    try:
        with session_scope(engine) as db:
            rows = db.exec(
                select(RehearsalRecord.subject_id)
                .where(RehearsalRecord.subject_kind == kind)
                .where(RehearsalRecord.kept_at.is_not(None))  # type: ignore[union-attr]
            ).all()
        return {r if isinstance(r, str) else r[0] for r in rows}
    except Exception:  # noqa: BLE001
        return set()


def row_view(kind: str, row: Any, kept: "set[str] | None" = None) -> dict[str, Any]:
    """``{"mode", "words", "changed"}`` for a list row (Rules, Schedules,
    Autonomy, and the chat lists): what it waits for, and whether it was
    changed after a kept rehearsal. Pure."""
    mode = mode_of(kind, row)
    rid = str(getattr(row, "id", "") or "")
    changed = bool(kept) and rid in (kept or set()) and getattr(row, "rehearsed_at", None) is None
    return {"mode": mode, "words": waiting_words(kind, mode), "changed": changed}


def card_view(kind: str, subject_id: str, name: str, mode: str) -> dict[str, Any]:
    """The chat card's Ready-to-rehearse section for a record Jarvis just
    made that waits (``{"kind", "id", "name", "mode", "title", "words"}``):
    Rehearse is its main button, Keep it without rehearsing and Undo are
    text buttons (``ConfigCards.tsx``). Pure."""
    return {
        "kind": kind,
        "id": str(subject_id),
        "name": str(name or "")[:120],
        "mode": mode,
        "title": READY_WORDS,
        "words": waiting_words(kind, mode),
    }


#: A schedule's payload keys that are NOT what it does: where its result
#: goes, how it waits, and Local only. A change of any other key (or of its
#: kind) is a change of its task, and clears ``rehearsed_at``.
SCHEDULE_NOT_TASK = frozenset({"mode", "notify", "notify_channels", "local_only"})


def schedule_task_changed(kind_before: str, before: Any, kind_after: str, after: Any) -> bool:
    """Did a schedule's TASK change (its kind, or any payload key but
    :data:`SCHEDULE_NOT_TASK`)? Pure."""
    if kind_before != kind_after:
        return True

    def shape(raw: Any) -> str:
        return json.dumps(_schedule_task(raw), sort_keys=True, default=str)

    return shape(before) != shape(after)
