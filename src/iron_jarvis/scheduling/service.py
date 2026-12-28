"""Scheduler service (SPEC §25 cron — made durable).

The Trigger System (``workflows/triggers.py``) can schedule a callback on a
crontab, but it had no *persistent registry*: nothing survived a daemon restart
and nothing recorded when a task last ran or runs next. :class:`Scheduler` is
that registry. It wraps APScheduler's ``BackgroundScheduler`` and persists every
task as a :class:`ScheduledTaskRecord`, so the daemon can re-register all enabled
tasks on startup and fire each one's ``run_callback``.

The cron-validation approach mirrors ``workflows.triggers``: a crontab string is
parsed with ``CronTrigger.from_crontab`` (a bad expression raises ``ValueError``).
Nothing here ever sleeps waiting for a real fire — APScheduler owns the clock.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from sqlalchemy import Engine
from sqlalchemy import update as sql_update
from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from .models import KINDS, ScheduledTaskRecord

# A run_callback may be sync (returns None) or async (returns an awaitable).
RunCallback = Callable[[ScheduledTaskRecord], Awaitable[Any] | None]

log = logging.getLogger(__name__)


def _safe_local_tz() -> tuple[Any, str]:
    """The scheduler's zone: the local one when tzlocal can name it, else UTC.

    APScheduler resolves the local zone at construction (``get_localzone``),
    and EVERY trigger resolves it again unless handed one — on a Windows box
    whose zone tzlocal cannot map to an IANA key that is a
    ``ZoneInfoNotFoundError`` out of ``build_platform``: no daemon at all over
    a clock label (v1.231.0, audit AE12). Returns ``(tzinfo, note)``; ``note``
    is empty when the local zone resolved and names the failure otherwise —
    the doctor's ``scheduler_timezone`` check reads it off the scheduler.
    Resolved through APScheduler's OWN binding of ``get_localzone`` so the
    answer is exactly the one it would have used.
    """
    from apscheduler.schedulers import base as _base

    try:
        tz = _base.get_localzone()
        datetime.now(tz)  # a zone that resolves but cannot compute is no zone
        return tz, ""
    except Exception as exc:  # noqa: BLE001 — a clock label must not abort boot
        return timezone.utc, f"{type(exc).__name__}: {exc}"


def _aware(dt: datetime, tz) -> datetime:
    """Give a naive datetime (SQLite round-trips them naive) its zone back."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=tz)


_DAY_NAMES = ("sun", "mon", "tue", "wed", "thu", "fri", "sat")


def _crontab_days(field: str) -> list[int] | None:
    """The crontab weekdays a day-of-week field names (Sunday = 0 or 7), or
    None when the field holds no number (``*``, names): left as written."""
    if not any(ch.isdigit() for ch in field):
        return None
    days: set[int] = set()
    for part in field.split(","):
        base, _, step_s = part.partition("/")
        step = int(step_s) if step_s else 1
        if step < 1:
            raise ValueError(f"bad step in {field!r}")
        if base == "*":
            lo, hi = 0, 6
        elif "-" in base:
            a, b = base.split("-", 1)
            lo, hi = int(a), int(b)
        else:
            lo = hi = int(base)
            if step_s:
                hi = 7
        if not (0 <= lo <= 7 and 0 <= hi <= 7) or lo > hi:
            raise ValueError(f"bad day of week in {field!r}")
        days.update(d % 7 for d in range(lo, hi + 1, step))
    return sorted(days)


def crontab_days_named(cron: str) -> str:
    """A 5-field crontab with its day-of-week NUMBERS written as names.

    APScheduler 3 counts weekdays from Monday = 0, while a crontab counts
    from Sunday = 0 (or 7): read as numbers, "0 9 * * 1" (Monday 9am) ran
    on Tuesday. Names mean the same day to both. Anything else is left as
    written (a field with names or ``*`` is unchanged)."""
    fields = (cron or "").split()
    if len(fields) != 5:
        return cron
    days = _crontab_days(fields[4])
    if days is None:
        return cron
    fields[4] = ",".join(_DAY_NAMES[d] for d in days)
    return " ".join(fields)


def _cron_trigger(cron: str, timezone=None):
    """Parse a crontab string into a ``CronTrigger`` (raises ``ValueError``).

    Reuses the ``workflows.triggers`` validation approach
    (``CronTrigger.from_crontab``); a malformed expression becomes a clean
    ``ValueError`` instead of APScheduler's lower-level exception. ``timezone``
    is the scheduler's (see :func:`_safe_local_tz`); ``None`` lets APScheduler
    resolve the local zone itself.
    """
    from apscheduler.triggers.cron import CronTrigger

    try:
        return CronTrigger.from_crontab(crontab_days_named(cron), timezone=timezone)
    except Exception as exc:  # noqa: BLE001 — normalise to ValueError
        raise ValueError(f"invalid cron expression {cron!r}: {exc}") from exc


def _date_trigger(run_at: datetime, timezone=None):
    """Build a one-time ``DateTrigger`` for ``run_at``."""
    from apscheduler.triggers.date import DateTrigger

    return DateTrigger(run_date=run_at, timezone=timezone)


def _interval_trigger(seconds: int, timezone=None, start_date: datetime | None = None):
    """Build a recurring ``IntervalTrigger`` firing every ``seconds`` seconds.

    ``start_date`` ANCHORS the repeat (v1.499.3): with none, APScheduler counts
    from the moment the trigger is built, so every restart moved the next fire
    to boot + interval and a daily task on a PC restarted more often than daily
    never fired at all. Anchored on the last run (or the creation time), a
    restart keeps the same next fire.
    """
    from apscheduler.triggers.interval import IntervalTrigger

    return IntervalTrigger(seconds=seconds, start_date=start_date, timezone=timezone)


def _naive_in_zone(dt: datetime | None, tz) -> datetime | None:
    """A one-time ``run_at`` as it is STORED: the scheduler zone's wall clock.

    SQLite drops the zone, and the trigger reads a stored naive ``run_at`` in
    the scheduler's zone, so an aware input is converted to that zone first
    (``...Z`` from the page is 17:00 UTC = 12:00 in New York, stored 12:00).
    A naive input already is that zone's wall clock and is kept as given.
    """
    if dt is None or dt.tzinfo is None:
        return dt
    return dt.astimezone(tz).replace(tzinfo=None)


def _parse_datetime(value: datetime | str) -> datetime:
    """Coerce ``value`` (a datetime or ISO-8601 string) to a datetime.

    Accepts a trailing ``Z`` (UTC). Raises ``ValueError`` on anything else.
    """
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        s = value.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(s)
        except ValueError as exc:
            raise ValueError(f"invalid run_at datetime {value!r}: {exc}") from exc
    raise ValueError(f"run_at must be a datetime or ISO string, got {type(value).__name__}")


#: Next leaps 38-a: the id of the one-time job that turns a schedule paused
#: "until" a date back on. A schedule's own job is named by the schedule; this
#: one carries a prefix no schedule name starts with (``records._NAME`` and
#: the page start a name with a letter and allow no colon).
RESUME_JOB_PREFIX = "ij-resume::"

#: ``update_task``'s "leave the until alone" (None means "clear it").
_KEEP: Any = object()


def resume_job_id(name: str) -> str:
    """The job id that turns schedule ``name`` back on at its ``resume_at``."""
    return RESUME_JOB_PREFIX + name


def _next_fire(trigger) -> datetime | None:
    """Compute the next fire time for any APScheduler trigger (tz-aware), or None."""
    tz = getattr(trigger, "timezone", None)
    now = datetime.now(tz) if tz is not None else datetime.now(timezone.utc)
    try:
        return trigger.get_next_fire_time(None, now)
    except Exception:  # noqa: BLE001 — never let scheduling math break a call
        return None


class Scheduler:
    """Persistent registry of cron-scheduled tasks over APScheduler (SPEC §25).

    Construct with the shared ``engine`` and a ``run_callback`` invoked (with the
    task record) whenever a task fires — on a real cron tick *or* via
    :meth:`run_now`. The callback may be sync or async.
    """

    # Fire a one-time "date" task at most this many seconds late after the
    # daemon was down; anything more overdue is recorded *missed* (never fired).
    CATCHUP_WINDOW_SECONDS: int = 24 * 60 * 60
    # A recurring fire may run this many seconds late (v1.231.0, audit AE9/N1).
    # APScheduler's default grace is ONE second: a PC that slept through 03:00
    # woke to a "misfire" logged in APScheduler's own logger and nothing else.
    # Five minutes covers wake-from-sleep and a busy worker; anything later is
    # recorded *missed* on the row (never fired late, never fired twice).
    MISFIRE_GRACE_SECONDS: int = 300

    def __init__(self, engine: Engine, run_callback: RunCallback) -> None:
        from apscheduler.events import EVENT_JOB_MAX_INSTANCES, EVENT_JOB_MISSED
        from apscheduler.schedulers.background import BackgroundScheduler

        self.engine = engine
        self.run_callback = run_callback
        tz, note = _safe_local_tz()
        # Empty when the local zone resolved; the doctor reads it (AE12).
        self.timezone_note = note
        if note:
            log.warning(
                "local time zone unavailable (%s) — schedules run on UTC", note
            )
        self.scheduler = BackgroundScheduler(timezone=tz)
        # Names with a fire in flight, across BOTH doors (an APScheduler tick
        # and Run-now), so neither starts a second copy of a task that is still
        # running (AE11). APScheduler's max_instances only counts its own.
        self._inflight: set[str] = set()
        self._inflight_lock = threading.Lock()
        # Leap 05-b (review): told when a fire lets go of its name, so a
        # rule's "try once more" waits for the fire that ended (no polling).
        self._inflight_freed = threading.Condition(self._inflight_lock)
        #: Leap 06-c: asked before every TIMED fire (and the start-up catch-up)
        #: of a schedule, never before Run now (a person's press): None = run
        #: it for real; words = it did not run (it was rehearsed instead, or
        #: it waits to be kept), written on the row. Set by the platform
        #: (``rehearse_first``); unset = every fire runs, as before.
        self.fire_gate: Callable[[ScheduledTaskRecord], "str | None"] | None = None
        # APScheduler's two silent outcomes — an overlap skipped and a fire
        # missed past its grace — used to be a WARNING in its own logger; the
        # listener writes them on the row the user reads.
        self.scheduler.add_listener(
            self._on_job_event, EVENT_JOB_MAX_INSTANCES | EVENT_JOB_MISSED
        )

    # --- validation -------------------------------------------------------

    #: C14-B10 (P1): Maximum allowed interval_seconds (10 years) to prevent
    #: datetime OverflowError from bricking Scheduler.start().
    MAX_INTERVAL_SECONDS = 10 * 365 * 86400

    @classmethod
    def _validate_interval_seconds(cls, value: Any) -> int:
        if isinstance(value, bool):
            raise ValueError(
                f"interval_seconds must be an integer between 1 and {cls.MAX_INTERVAL_SECONDS}"
            )
        try:
            interval = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(
                f"interval_seconds must be an integer between 1 and {cls.MAX_INTERVAL_SECONDS}"
            ) from exc
        if interval <= 0 or interval > cls.MAX_INTERVAL_SECONDS:
            raise ValueError(
                f"interval_seconds must be between 1 and {cls.MAX_INTERVAL_SECONDS}"
            )
        return interval

    @staticmethod
    def validate_cron(expr: str) -> bool:
        """Return True iff ``expr`` is a valid 5-field crontab expression."""
        try:
            # Syntax does not depend on the zone, and the local zone may be
            # unresolvable (AE12) — validate against UTC, never the local zone.
            _cron_trigger(expr, timezone.utc)
            return True
        except ValueError:
            return False

    # --- persistence helpers ---------------------------------------------

    def _fetch(self, db, name: str) -> ScheduledTaskRecord | None:
        return db.exec(
            select(ScheduledTaskRecord).where(ScheduledTaskRecord.name == name)
        ).first()

    def get(self, name: str) -> ScheduledTaskRecord | None:
        """Return the persisted task named ``name`` (or None)."""
        with session_scope(self.engine) as db:
            return self._fetch(db, name)

    def list(self) -> list[ScheduledTaskRecord]:
        """Return all persisted scheduled tasks, oldest first."""
        with session_scope(self.engine) as db:
            return list(
                db.exec(
                    select(ScheduledTaskRecord).order_by(ScheduledTaskRecord.created_at)
                )
            )

    # --- trigger helpers --------------------------------------------------

    def _trigger_for_record(self, rec: ScheduledTaskRecord):
        """Build the APScheduler trigger matching ``rec.trigger_type``.

        Every trigger is handed the scheduler's zone: left to itself each one
        re-resolves the local zone, and the UTC fallback would stop at the
        scheduler while the first cron task aborted ``start()`` (AE12).
        """
        tz = self.scheduler.timezone
        if rec.trigger_type == "date":
            return _date_trigger(rec.run_at, tz)
        if rec.trigger_type == "interval":
            # last_run / created_at are UTC (SQLite drops the zone).
            # The FIRST fire is one interval after the anchor (as APScheduler's
            # own default is one interval after "now"): a start_date equal to
            # "now" would make the trigger due at once.
            interval = self._validate_interval_seconds(rec.interval_seconds)
            anchor = rec.last_run or rec.created_at
            first = None
            if anchor is not None:
                try:
                    first = _aware(anchor, timezone.utc) + timedelta(seconds=interval)
                except OverflowError as exc:
                    raise ValueError(
                        f"interval_seconds {interval} overflows calendar range"
                    ) from exc
            return _interval_trigger(interval, tz, first)
        return _cron_trigger(rec.cron, tz)

    def _next_run_for_record(self, rec: ScheduledTaskRecord) -> datetime | None:
        """Compute the next fire time for ``rec`` from its trigger, or None."""
        try:
            return _next_fire(self._trigger_for_record(rec))
        except Exception:  # noqa: BLE001 — bad/expired trigger -> no next run
            return None

    # --- mutation ---------------------------------------------------------

    def add_task(
        self,
        name: str,
        cron: str | None = None,
        *,
        run_at: datetime | str | None = None,
        interval_seconds: int | None = None,
        kind: str = "workflow",
        payload: dict | None = None,
        enabled: bool = True,
        chat_thread_id: str = "",
    ) -> ScheduledTaskRecord:
        """Persist a new scheduled task and compute its first ``next_run``.

        ``chat_thread_id`` (idea 39, 39-a): the saved chat it was set up from,
        where each fire's result is reported; "" for a page-made schedule.

        Exactly one of ``cron`` (recurring crontab), ``run_at`` (one-time date),
        or ``interval_seconds`` (fixed repeat) must be supplied. Raises
        ``ValueError`` on a bad trigger, an unknown ``kind``, a duplicate
        ``name``, or the wrong number of triggers.
        """
        if kind not in KINDS:
            raise ValueError(f"unknown task kind {kind!r}; expected one of {KINDS}")

        provided = [cron is not None, run_at is not None, interval_seconds is not None]
        if sum(provided) != 1:
            raise ValueError(
                "exactly one of cron, run_at, interval_seconds must be set"
            )
        if self.get(name) is not None:
            raise ValueError(f"scheduled task {name!r} already exists")

        trigger_type = "cron"
        run_at_dt: datetime | None = None
        interval: int | None = None
        if cron is not None:
            _cron_trigger(cron, self.scheduler.timezone)  # validate — raises ValueError on a bad expression
            trigger_type = "cron"
        elif run_at is not None:
            run_at_dt = _naive_in_zone(_parse_datetime(run_at), self.scheduler.timezone)
            trigger_type = "date"
        else:
            interval = self._validate_interval_seconds(interval_seconds)
            trigger_type = "interval"

        record = ScheduledTaskRecord(
            name=name,
            cron=cron or "",
            trigger_type=trigger_type,
            run_at=run_at_dt,
            interval_seconds=interval,
            kind=kind,
            payload_json=json.dumps(payload or {}, default=str),
            enabled=enabled,
            chat_thread_id=str(chat_thread_id or "").strip(),
        )
        record.next_run = self._next_run_for_record(record) if enabled else None
        with session_scope(self.engine) as db:
            db.add(record)
            db.commit()
            db.refresh(record)

        # If the scheduler is already live, register the job immediately.
        if enabled and self.scheduler.running:
            self._schedule_job(record)
        return record

    def update_task(
        self,
        name: str,
        *,
        cron: str | None = None,
        run_at: datetime | str | None = None,
        interval_seconds: int | None = None,
        kind: str | None = None,
        payload: dict | None = None,
        enabled: bool | None = None,
        resume_at: datetime | str | None = _KEEP,
        understood: Any = _KEEP,
    ) -> ScheduledTaskRecord:
        """PARTIAL update of a persisted task (v1.299.0, ``PATCH /schedules``).

        ``resume_at`` (next leaps 38-a): the date a PAUSED task turns back on
        by itself (an ISO date or datetime, read as the scheduler zone's wall
        clock like ``run_at``). Given, it pauses the task (``enabled`` left
        out means paused; ``enabled=True`` beside it is refused) and arms ONE
        one-time job (:func:`resume_job_id`); ``None`` clears it. Left out,
        the date is kept, except that ``enabled`` given by itself (a Pause or
        Resume press, a chat's "turn it on") ends it: the user decided by
        hand. A date already past is stored as given; the job (or the next
        :meth:`start`) then turns the task on at once.

        ``None`` leaves a field alone. A trigger field that IS given replaces
        the trigger: exactly one of ``cron`` / ``run_at`` / ``interval_seconds``
        may be set, validated exactly as :meth:`add_task` validates it, and the
        row's other trigger fields are cleared. ``payload`` REPLACES the stored
        payload (the route merges before calling). The live job is RE-ARMED
        when the scheduler is running — ``_schedule_job`` registers with
        ``replace_existing=True``, so the old trigger never fires again — or
        unscheduled when the row ends up disabled; ``next_run`` is recomputed
        either way. Raises ``ValueError`` when the task is absent or a value is
        bad, and writes NOTHING in that case.
        """
        provided = [cron is not None, run_at is not None, interval_seconds is not None]
        if sum(provided) > 1:
            raise ValueError("set only one of cron, run_at, interval_seconds")
        if kind is not None and kind not in KINDS:
            raise ValueError(f"unknown task kind {kind!r}; expected one of {KINDS}")
        # Validate the new trigger BEFORE touching the row.
        new_trigger: tuple[str, str, datetime | None, int | None] | None = None
        if cron is not None:
            _cron_trigger(cron, self.scheduler.timezone)
            new_trigger = ("cron", cron, None, None)
        elif run_at is not None:
            new_trigger = (
                "date",
                "",
                _naive_in_zone(_parse_datetime(run_at), self.scheduler.timezone),
                None,
            )
        elif interval_seconds is not None:
            interval = self._validate_interval_seconds(interval_seconds)
            new_trigger = ("interval", "", None, interval)
        # The "until" (38-a), validated BEFORE touching the row too.
        until: Any = _KEEP
        if resume_at is _KEEP:
            if enabled is not None:
                until = None  # a pause or resume by hand ends the "until"
        elif resume_at is None:
            until = None
        else:
            if enabled is True:
                raise ValueError("a schedule turned back on cannot also wait for a date")
            try:
                until = _naive_in_zone(_parse_datetime(resume_at), self.scheduler.timezone)
            except ValueError as exc:
                raise ValueError(f"invalid resume_at {resume_at!r}: {exc}") from exc
            enabled = False

        # Leap 06-c (review): a schedule's mode lives in its payload, and an
        # edit's read-modify-write of the payload keeps the stored mode, so
        # it runs under the mode lock (``rehearse_first.MODE_LOCK``), or a
        # Keep (or its Undo) between this read and this write is lost.
        from ..tools.rehearse_first import MODE_LOCK

        guard = MODE_LOCK if payload is not None else contextlib.nullcontext()
        with guard, session_scope(self.engine) as db:
            rec = self._fetch(db, name)
            if rec is None:
                raise ValueError(f"no scheduled task named {name!r}")
            if new_trigger is not None:
                rec.trigger_type, rec.cron, rec.run_at, rec.interval_seconds = new_trigger
                # A re-armed one-time task may fire again: the claim reads
                # ``last_run IS NULL`` (``_claim_once``), so a date task that
                # already fired would otherwise never fire at its new time.
                if rec.trigger_type == "date":
                    rec.last_run = None
            kind_before = rec.kind
            if kind is not None and kind != rec.kind and payload is None:
                rec.rehearsed_at = None  # Leap 06-c: another kind of work
            if kind is not None:
                rec.kind = kind
            if payload is not None:
                payload = dict(payload)
                raw_payload = rec.payload_json
                if raw_payload is None or (isinstance(raw_payload, str) and not raw_payload.strip()):
                    was: dict[str, Any] = {}
                else:
                    try:
                        parsed_was = json.loads(raw_payload)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(
                            f"scheduled task {name!r} has corrupt payload_json; refusing to overwrite"
                        ) from exc
                    if not isinstance(parsed_was, dict):
                        raise ValueError(
                            f"scheduled task {name!r} has non-object payload_json; refusing to overwrite"
                        )
                    was = parsed_was
                if isinstance(was, dict) and was.get("local_only") is True:
                    # Next leaps 19-b: Local only is only ever turned ON. Every
                    # edit lands here (PATCH, chat's schedule_update, an
                    # Undo), so none can send a Local only schedule's runs
                    # off this network; remove the schedule to drop it.
                    payload["local_only"] = True
                # Leap 06-c: how it waits to be kept is never an edit's: the
                # stored mode is kept whatever the new payload says (PATCH,
                # chat's schedule_update, an Undo), so no edit makes a
                # schedule that waits run for real. Only
                # ``rehearse_first.set_mode`` writes it after the schedule
                # is made (Keep it, Keep it without rehearsing, their Undo).
                payload.pop("mode", None)
                if isinstance(was, dict) and "mode" in was:
                    payload["mode"] = was["mode"]
                # Intent-first release 5: what the understanding step kept
                # when the user described it is never an edit's either (a
                # model's payload cannot write or drop it): kept as stored
                # unless the caller passes ``understood`` (the page, after
                # the step read the user's new words; None clears it).
                from ..capability_search.task_step import PAYLOAD_KEY as _UNDERSTOOD

                payload.pop(_UNDERSTOOD, None)
                if understood is not _KEEP:
                    if isinstance(understood, dict):
                        payload[_UNDERSTOOD] = understood
                elif isinstance(was, dict) and isinstance(was.get(_UNDERSTOOD), dict):
                    payload[_UNDERSTOOD] = was[_UNDERSTOOD]
                from ..tools.rehearse_first import schedule_task_changed

                if schedule_task_changed(kind_before, was, rec.kind, payload):
                    # Leap 06-c: what it does changed, so the rehearsal it
                    # was kept on no longer shows it ("Changed since
                    # rehearsal" on its row).
                    rec.rehearsed_at = None
                rec.payload_json = json.dumps(payload, default=str)
            if enabled is not None:
                rec.enabled = bool(enabled)
            if until is not _KEEP:
                rec.resume_at = until
            if rec.enabled:
                rec.resume_at = None
            rec.next_run = self._next_run_for_record(rec) if rec.enabled else None
            db.add(rec)
            db.commit()
            db.refresh(rec)

        if self.scheduler.running:
            if rec.enabled:
                self._schedule_job(rec)  # replace_existing=True — the re-arm
            else:
                self._unschedule_job(name)
        self._arm_resume(rec)
        return rec

    def remove(self, name: str) -> bool:
        """Delete a task (and unschedule its live job). Returns False if absent."""
        with session_scope(self.engine) as db:
            rec = self._fetch(db, name)
            if rec is None:
                return False
            db.delete(rec)
            db.commit()
        self._unschedule_job(name)
        self._unschedule_job(resume_job_id(name))
        # v1.505.0 (north-star 5.2): what must go WITH a removed schedule
        # (the platform sets this to revoke its standing OKs). Best-effort:
        # the removal stands.
        hook = getattr(self, "on_removed", None)
        if hook is not None:
            try:
                hook(name)
            except Exception:  # noqa: BLE001
                log.warning("scheduler: the removal hook failed for %r", name, exc_info=True)
        return True

    def enable(self, name: str, enabled: bool) -> ScheduledTaskRecord | None:
        """Toggle a task's ``enabled`` flag (and its live job). None if absent.
        Either way by hand ends a pause's "until" (38-a)."""
        with session_scope(self.engine) as db:
            rec = self._fetch(db, name)
            if rec is None:
                return None
            rec.enabled = enabled
            rec.resume_at = None
            rec.next_run = self._next_run_for_record(rec) if enabled else None
            db.add(rec)
            db.commit()
            db.refresh(rec)

        if self.scheduler.running:
            if enabled:
                self._schedule_job(rec)
            else:
                self._unschedule_job(name)
        self._unschedule_job(resume_job_id(name))
        return rec

    # --- "paused until" (next leaps 38-a) ----------------------------------

    def _arm_resume(self, rec: ScheduledTaskRecord) -> None:
        """Arm (or drop) the one-time job that turns ``rec`` back on at its
        ``resume_at``. Unlimited misfire grace: a PC asleep at that moment
        turns it on when it wakes (a missed "turn back on" would leave the
        schedule off for good). Only while the scheduler runs; :meth:`start`
        arms the rest. Never raises."""
        job_id = resume_job_id(rec.name)
        try:
            if rec.enabled or rec.resume_at is None:
                self._unschedule_job(job_id)
                return
            if not self.scheduler.running:
                return
            self.scheduler.add_job(
                self._resume,
                trigger=_date_trigger(rec.resume_at, self.scheduler.timezone),
                args=[rec.name],
                id=job_id,
                name=job_id,
                replace_existing=True,
                misfire_grace_time=None,
                coalesce=True,
            )
        except Exception:  # noqa: BLE001 — start() and resume_due() still read the row
            log.warning("scheduler: could not arm the turn-on for %r", rec.name, exc_info=True)

    def _resume(self, name: str) -> bool:
        """Turn a schedule paused "until" back on and clear the date (the job
        at its time, or :meth:`resume_due`). Does nothing to a schedule that
        is on, gone, or paused with no date. True when it turned one on.
        Runs on APScheduler's thread; never raises."""
        try:
            with session_scope(self.engine) as db:
                rec = self._fetch(db, name)
                if rec is None or rec.enabled or rec.resume_at is None:
                    return False
                rec.enabled = True
                rec.resume_at = None
                rec.next_run = self._next_run_for_record(rec)
                db.add(rec)
                db.commit()
                db.refresh(rec)
            if self.scheduler.running:
                self._schedule_job(rec)
            self._unschedule_job(resume_job_id(name))
            log.info("scheduler: %r is on again (its pause ended)", name)
            return True
        except Exception:  # noqa: BLE001
            log.exception("scheduler: could not turn %r back on", name)
            return False

    def resume_due(self, now: datetime | None = None) -> list[str]:
        """Turn on every schedule whose "paused until" date is at or before
        ``now`` (the scheduler zone's wall clock; an aware value is converted;
        default: the clock now). :meth:`start` calls it, so a date that went
        by while the app was closed is honoured at once. Returns the names
        turned on. Never raises."""
        tz = self.scheduler.timezone
        if now is None:
            now = datetime.now(tz)
        wall = _naive_in_zone(now, tz)
        out: list[str] = []
        try:
            due = [
                t.name
                for t in self.list()
                if not t.enabled and t.resume_at is not None and t.resume_at <= wall
            ]
        except Exception:  # noqa: BLE001
            log.exception("scheduler: could not read the paused schedules")
            return out
        for name in due:
            if self._resume(name):
                out.append(name)
        return out

    # --- lifecycle --------------------------------------------------------

    def _schedule_job(self, task: ScheduledTaskRecord) -> None:
        extra: dict[str, Any] = {}
        if task.trigger_type != "date":
            # Recurring fires get the wake-from-sleep grace (AE9/N1); a date
            # task keeps APScheduler's default because _catch_up owns its
            # "came due while down" story (and ``None`` there would mean an
            # UNLIMITED grace, the opposite of the default).
            extra["misfire_grace_time"] = self.MISFIRE_GRACE_SECONDS
        self.scheduler.add_job(
            self._fire,
            trigger=self._trigger_for_record(task),
            args=[task.name],
            id=task.name,
            name=task.name,
            replace_existing=True,
            **extra,
        )

    def _unschedule_job(self, name: str) -> None:
        try:
            self.scheduler.remove_job(name)
        except Exception:  # noqa: BLE001 — job may not exist / scheduler stopped
            pass

    def start(self) -> None:
        """Register every enabled persisted task and start the scheduler.

        Idempotent: safe to call when already running and with zero tasks.

        Also reconciles one-time ``date`` tasks that came due while the daemon
        was down (see :meth:`_catch_up`). APScheduler drops a past-due
        ``DateTrigger`` on (re-)registration (misfire), so without this a
        one-time task whose ``run_at`` elapsed during downtime would silently
        never fire. The catch-up runs on its own daemon thread so a slow
        callback never blocks daemon startup.

        Recurring ``cron``/``interval`` rows are reconciled FIRST (v1.231.0,
        audit AE9): a fire the app was closed for is never fired late and never
        fired twice — but the row used to keep a ``next_run`` in the past and
        an ``ok`` from the fire before, so a missed nightly was invisible.
        See :meth:`_reconcile_recurring`.
        """
        # 38-a: a "paused until" date that went by while the app was closed
        # turns its schedule on first, so the loop below registers it.
        self.resume_due()
        self._reconcile_recurring()
        for task in self.list():
            if task.enabled:
                try:
                    self._schedule_job(task)
                except (ValueError, OverflowError, OSError):
                    log.warning(
                        "scheduler: skipping task %r with invalid or out-of-range trigger",
                        task.name,
                        exc_info=True,
                    )
        if not self.scheduler.running:
            self.scheduler.start()
        # …and one still ahead is armed again (a job does not outlive a run).
        for task in self.list():
            if not task.enabled and task.resume_at is not None:
                self._arm_resume(task)
        threading.Thread(
            target=self._catch_up, name="sched-catchup", daemon=True
        ).start()

    def _catch_up(self) -> None:
        """Fire (or mark missed) one-time date tasks that came due while down.

        For each enabled, not-yet-run ``trigger_type == "date"`` task whose
        ``run_at`` is already in the past: fire it once immediately when it is
        only modestly late (within :data:`CATCHUP_WINDOW_SECONDS`), otherwise
        record it *missed* (clear ``next_run`` and disable it) without firing.
        Either way the task is disabled afterwards so a subsequent restart never
        double-fires it. Recurring ``cron``/``interval`` tasks are left untouched
        — APScheduler reschedules those normally. Never raises (a single bad task
        must not abort the sweep or crash startup).
        """
        now = utcnow()
        for task in self.list():
            if (
                not task.enabled
                or task.trigger_type != "date"
                or task.run_at is None
                or task.last_run is not None  # already fired — never double-fire
            ):
                continue
            # A stored naive run_at is the scheduler zone's wall clock — the
            # SAME reading the DateTrigger makes (v1.499.3). Read as UTC here,
            # a restart on a UTC-5 PC fired a task 2 h in the future at once
            # and then disabled it.
            run_at = _aware(task.run_at, self.scheduler.timezone)
            if run_at >= now:
                continue  # still in the future — APScheduler owns this one
            late = (now - run_at).total_seconds()
            try:
                if late <= self.CATCHUP_WINDOW_SECONDS:
                    # C8-B11: only disable the one-time task if _fire() actually
                    # claimed/ran it (last_run stamped); fire_gate-held un-kept
                    # tasks stay enabled so "Keep it" can run them later.
                    try:
                        self._fire(task.name)  # reuse the normal fire + last_run path
                    finally:
                        after = self.get(task.name)
                        if after is not None and after.last_run is not None:
                            self._finish_catch_up(task.name)
                else:
                    # C8-B11: stamp "missed" before disabling >24h overdue tasks,
                    # matching _reconcile_recurring() and this method's docstring.
                    self._stamp(
                        task.name,
                        "missed",
                        f"the app was not running at {run_at:%Y-%m-%d %H:%M}",
                    )
                    self._finish_catch_up(task.name)
            except Exception:  # noqa: BLE001 — keep reconciling the rest
                continue

    def _reconcile_recurring(self) -> None:
        """Stamp *missed* on every recurring row whose stored fire went by
        while the app was not running, and recompute ``next_run`` for all of
        them — WITHOUT firing anything (a nightly that ran at 03:00 must not
        run again at 09:00 because the app was reopened).

        A fire was missed when the stored ``next_run`` is in the past and the
        row's ``last_run`` is older than it (the row never recorded that fire).
        ``next_run`` for cron/interval rows is the trigger's wall-clock time in
        the scheduler's zone (SQLite drops the zone); ``last_run`` is UTC —
        each is read on its own clock. Never raises: a bad row must not stop
        the scheduler from starting.
        """
        now = utcnow()
        tz = self.scheduler.timezone
        try:
            with session_scope(self.engine) as db:
                for rec in db.exec(select(ScheduledTaskRecord)):
                    if not rec.enabled or rec.trigger_type not in ("cron", "interval"):
                        continue
                    if rec.next_run is not None:
                        due = _aware(rec.next_run, tz)
                        last = (
                            _aware(rec.last_run, timezone.utc)
                            if rec.last_run is not None
                            else None
                        )
                        if due < now and (last is None or last < due):
                            rec.last_status = "missed"
                            rec.last_detail = (
                                f"the app was not running at {due:%Y-%m-%d %H:%M}"
                            )
                    rec.next_run = self._next_run_for_record(rec)
                    db.add(rec)
                db.commit()
        except Exception:  # noqa: BLE001 — start() must still register the jobs
            log.exception("could not reconcile recurring schedules")

    def _finish_catch_up(self, name: str) -> None:
        """Disable a reconciled date task and clear its next_run (no more fires)."""
        with session_scope(self.engine) as db:
            rec = self._fetch(db, name)
            if rec is None:
                return
            rec.enabled = False
            rec.next_run = None
            db.add(rec)
            db.commit()
        self._unschedule_job(name)

    def shutdown(self, wait: bool = False) -> None:
        """Stop the scheduler if it is running (never raises when stopped)."""
        if self.scheduler.running:
            self.scheduler.shutdown(wait=wait)

    # --- firing -----------------------------------------------------------

    def _stamp(
        self, name: str, status: str, detail: str, *, recompute_next: bool = False
    ) -> ScheduledTaskRecord | None:
        """Write a non-fire outcome (``missed`` / ``skipped``) on the row.

        ``recompute_next`` refreshes ``next_run`` too: after a skip or a
        misfire APScheduler has moved on to the next tick and the row would
        otherwise keep showing the one that never happened. Never raises —
        this runs on APScheduler's own thread inside its event dispatch.
        """
        try:
            with session_scope(self.engine) as db:
                rec = self._fetch(db, name)
                if rec is None:
                    return None
                rec.last_status = status
                rec.last_detail = detail[:300]
                if recompute_next and rec.enabled and rec.trigger_type != "date":
                    rec.next_run = self._next_run_for_record(rec)
                db.add(rec)
                db.commit()
                db.refresh(rec)
                return rec
        except Exception:  # noqa: BLE001
            log.exception("could not record %s on schedule %r", status, name)
            return None

    def _on_job_event(self, event) -> None:
        """APScheduler listener (AE9/AE11): the overlap it skipped and the fire
        it missed past the grace, written where the user reads them."""
        from apscheduler.events import EVENT_JOB_MAX_INSTANCES, EVENT_JOB_MISSED

        when = getattr(event, "scheduled_run_time", None)
        at = f" at {when:%Y-%m-%d %H:%M}" if isinstance(when, datetime) else ""
        if event.code == EVENT_JOB_MAX_INSTANCES:
            self._stamp(
                event.job_id,
                "skipped",
                "still running from the previous fire",
                recompute_next=True,
            )
        elif event.code == EVENT_JOB_MISSED:
            self._stamp(
                event.job_id,
                "missed",
                f"the app was asleep or busy{at}",
                recompute_next=True,
            )

    def _claim_inflight(self, name: str) -> bool:
        with self._inflight_lock:
            if name in self._inflight:
                return False
            self._inflight.add(name)
            return True

    def _release_inflight(self, name: str) -> None:
        with self._inflight_lock:
            self._inflight.discard(name)
            self._inflight_freed.notify_all()

    def wait_until_idle(self, name: str, timeout: float) -> bool:
        """Block until no fire of ``name`` is in flight, at most ``timeout``
        seconds (leap 05-b: a rule's "try once more" starts after the fire
        that ended has finished its delivery). True when it is free.
        BLOCKING: callers on an event loop hop off it."""
        import time as _time

        deadline = _time.monotonic() + max(0.0, float(timeout or 0))
        with self._inflight_freed:
            while name in self._inflight:
                left = deadline - _time.monotonic()
                if left <= 0:
                    return False
                self._inflight_freed.wait(left)
            return True

    def _mark_ran(self, name: str) -> ScheduledTaskRecord | None:
        """Record that ``name`` just ran: stamp last_run + recompute next_run."""
        with session_scope(self.engine) as db:
            rec = self._fetch(db, name)
            if rec is None:
                return None
            rec.last_run = utcnow()
            if not rec.enabled or rec.trigger_type == "date":
                # A one-time date task does not fire again once it has run.
                rec.next_run = None
            else:
                rec.next_run = self._next_run_for_record(rec)
            db.add(rec)
            db.commit()
            db.refresh(rec)
            return rec

    def _claim_once(self, name: str) -> bool:
        """Atomically claim a one-time ``date`` task so exactly one runner fires
        it. A task due within APScheduler's misfire grace at boot can be raced by
        the catch-up thread AND the APScheduler worker; a conditional UPDATE
        (``WHERE last_run IS NULL``) is the only race-safe claim in SQLite (a
        read-then-write across two transactions is not). Returns True if THIS
        caller won the claim (last_run is now stamped)."""
        with session_scope(self.engine) as db:
            result = db.execute(
                sql_update(ScheduledTaskRecord)
                .where(
                    ScheduledTaskRecord.name == name,
                    ScheduledTaskRecord.last_run.is_(None),
                    ScheduledTaskRecord.enabled.is_(True),
                )
                .values(last_run=utcnow(), next_run=None)
            )
            db.commit()
        return (result.rowcount or 0) == 1

    def _fire(self, name: str) -> None:
        """APScheduler job entrypoint (runs in the BackgroundScheduler thread)."""
        task = self.get(name)
        if task is None or not task.enabled:
            return
        if not self._claim_inflight(name):
            # A Run-now (or a fire APScheduler could not see) is still going.
            self._stamp(
                name, "skipped", "still running from the previous fire", recompute_next=True
            )
            return
        try:
            gate = self.fire_gate
            if gate is not None:
                # Leap 06-c: a schedule Jarvis made does not run for real
                # until it is kept (BEFORE a one-time task's claim, so it
                # stays unrun: Keep it runs it then).
                try:
                    held = gate(task)
                except Exception:  # noqa: BLE001 — unsure: the safe direction
                    log.warning("schedule %r: whether it is kept could not be read", name, exc_info=True)
                    held = "Not run: whether it is kept could not be read."
                if held:
                    self._stamp(name, "skipped", held, recompute_next=True)
                    return
            if task.trigger_type == "date":
                # Claim atomically first so the catch-up + APScheduler paths
                # can't both fire the same one-time task.
                if not self._claim_once(name):
                    return
                result = self.run_callback(task)
                if inspect.isawaitable(result):
                    asyncio.run(result)
                return  # last_run / next_run already stamped by the claim
            result = self.run_callback(task)
            if inspect.isawaitable(result):
                # No event loop runs in the scheduler's worker thread, so drive
                # the coroutine to completion here.
                asyncio.run(result)
            self._mark_ran(name)
        finally:
            self._release_inflight(name)

    async def run_now(self, name: str) -> ScheduledTaskRecord:
        """Invoke ``run_callback`` for ``name`` immediately and stamp last_run.

        Awaits the callback if it is async. Raises ``ValueError`` if no such
        task. A task whose previous fire (scheduled or Run-now) is still in
        flight is NOT started a second time (v1.231.0, audit AE11): the row
        comes back stamped ``skipped`` / ``already running`` — two copies of
        the same job in the same project folder is the alternative.
        """
        # DC-P0-6: keep SQLite reads/writes off the asyncio event loop.
        task = await asyncio.to_thread(self.get, name)
        if task is None:
            raise ValueError(f"no scheduled task named {name!r}")
        if not self._claim_inflight(name):
            return (await asyncio.to_thread(self._stamp, name, "skipped", "already running")) or task
        try:
            result = self.run_callback(task)
            if inspect.isawaitable(result):
                await result
        finally:
            self._release_inflight(name)
        return (await asyncio.to_thread(self._mark_ran, name)) or task
