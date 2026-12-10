"""Scheduled-task persistence model (SPEC §25 cron, made durable).

``ScheduledTaskRecord`` is the persistent registry the daemon's scheduler reads
on startup: each row is a named cron-fired task bound to an *action* (run a
workflow or emit an event). It is a plain SQLModel table;
importing this module before ``init_db`` registers the table on
``SQLModel.metadata`` so it auto-creates.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlmodel import Field, SQLModel

from ..core.ids import new_id, utcnow

# The action kinds a scheduled task may carry. ('callback' was removed: the run
# dispatcher only handles task/workflow/event, so it would have been a silent
# no-op.) "task" (v1.119.0) is the PRIMARY kind: a plain-English prompt that
# opens a real agent session on fire — the thing people actually mean when they
# say "every Friday, summarize my projects". workflow/event remain for
# pre-built graphs and API callers.
KINDS: tuple[str, ...] = ("task", "workflow", "event", "goal")  # goal: v1.208.0 contract iterations

# The trigger kinds a scheduled task may fire on.
TRIGGER_TYPES: tuple[str, ...] = ("cron", "date", "interval")


class ScheduledTaskRecord(SQLModel, table=True):
    """A persistent scheduled task (registry row for the Scheduler).

    A task fires on one of three triggers: a recurring ``cron`` expression, a
    one-time ``date`` (``run_at``), or a fixed ``interval`` (``interval_seconds``).
    ``trigger_type`` records which; the unused fields stay empty/None.
    """

    id: str = Field(default_factory=lambda: new_id("sched"), primary_key=True)
    name: str = Field(index=True, unique=True)
    cron: str = ""  # crontab expression (empty for date/interval triggers)
    trigger_type: str = "cron"  # cron | date | interval
    run_at: datetime | None = None  # one-time fire time (date trigger)
    interval_seconds: int | None = None  # repeat period (interval trigger)
    kind: str = "workflow"  # task | workflow | event
    payload_json: str = "{}"
    enabled: bool = True
    last_run: datetime | None = None
    next_run: datetime | None = None
    # v1.119.0 — the row tells the TRUTH, not just the time: how the last fire
    # went ("ok" | "error" | "" = never fired), a short human-readable detail,
    # and the session it spawned (task kind) so the UI links straight to the
    # actual work. Additive columns; open_db's diff-migration adds them.
    last_status: str = ""
    last_detail: str = ""
    last_session_id: str = ""
    #: Idea 39 (39-a): the saved chat this was set up from; each result is
    #: written there as a REPORT (``agents/chat_delivery.report_to_chat``).
    #: "" = it reports nowhere (made on a page, or Stop reporting).
    #: Additive; NULL on an older table reads as "". Indexed (the plan;
    #: ``core.db._HOT_INDEXES`` gives an older table the same index).
    chat_thread_id: str = Field(default="", index=True)
    #: Idea 39 (39-c): when its reports are written: "always" (every fire),
    #: "changed" (only when something changed since its last report) or
    #: "changed_brief" (one short line when nothing did); NULL on an older
    #: table reads "always" (``agents/report_shape.clean_report_when``).
    #: Written only by ``report_shape.set_report_when``. Additive column.
    report_when: str = "always"
    #: Idea 39 (39-c): the run whose words were last reported in full, the
    #: earlier result a ``changed`` fire compares with. Written only by
    #: ``report_shape.note_reported`` (compare-and-set). Additive column.
    report_last_run_id: str = ""
    #: Leap 06-a: when the user pressed Keep it on a rehearsal of this
    #: schedule (None = never). Additive column (auto-reconciled).
    rehearsed_at: datetime | None = None
    #: Next leaps 38-a: a paused schedule's "until" (None = paused until the
    #: user turns it on). The scheduler zone's wall clock, like ``run_at``;
    #: a one-time job turns the schedule back on then, and a start after it
    #: passed turns it on at once (``Scheduler.start``). Additive column
    #: (auto-reconciled).
    resume_at: datetime | None = None
    created_at: datetime = Field(default_factory=utcnow)

    def decoded_payload(self) -> dict:
        """Parse ``payload_json`` into a dict (action arguments).

        Guarded like its twin in memory/proposals.py (v1.169.0): valid JSON
        that is NOT an object ("[]", '"x"', "3") returns {} instead of leaking
        a non-dict to callers — one corrupted row used to 500 the whole
        GET /schedules list at the first ``.get()``."""
        try:
            out = json.loads(self.payload_json or "{}")
        except (TypeError, ValueError):
            return {}
        return out if isinstance(out, dict) else {}
