"""Workflow persistence model (SPEC §24).

``WorkflowRunRecord`` records one execution of a named workflow: which sessions
it spawned and what each produced. ``WorkflowRecord`` is the durable *definition*
of a saved workflow (its ordered steps) so an agent can author a workflow that
persists and the user sees it in the dashboard. Both are plain SQLModel tables;
they auto-create via ``init_db`` when this module is imported before ``init_db``
runs.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Engine
from sqlmodel import Field, SQLModel, select

from ..core.db import session_scope
from ..core.ids import new_id, utcnow


class WorkflowRunRecord(SQLModel, table=True):
    """One execution of a workflow (SPEC §24).

    Runs are ASYNC: the record is created ``running`` up front, updated in place
    as each step lands, then finalized. ``status`` is a plain string spanning
    running/completed/failed/cancelled/cancelling/interrupted (no enum migration).
    """

    id: str = Field(default_factory=lambda: new_id("wfrun"), primary_key=True)
    workflow_name: str = Field(default="", index=True)
    #: v1.170.0: default was "active" — a value nothing ever read or wrote
    #: (every construction site passes status explicitly, and no reader
    #: matches "active"); "running" is the true birth state of a run.
    status: str = "running"
    #: Context spine: the project this run happened in (the active project at
    #: run time). Nullable; old DBs gain the column via _reconcile_additive_columns.
    project_id: str | None = Field(default=None, index=True)
    #: The ordered step plan captured at create time: [{name, agent}]. Lets the
    #: dashboard render the run's shape while it's still executing. Additive
    #: column; old DBs self-heal it as nullable.
    steps_json: str = "[]"
    session_ids_json: str = "[]"
    outputs_json: str = "{}"
    #: v1.225.0 — run-level HONESTY NOTES, a JSON list of sentences: things
    #: the engine decided silently before this column existed, chiefly "the
    #: pinned project's folder is missing, steps ran in a scratch workspace".
    #: Additive column (older DBs self-heal); "[]" = nothing to say.
    notes_json: str = "[]"
    #: The step session currently executing, so the cancel route can stop it
    #: mid-run. Nullable; cleared once the run settles.
    current_session_id: str | None = None
    #: v1.121.0 — the human gate: when status is ``waiting``, this holds
    #: {index, step, question} for the parked ``ask`` step. Additive column;
    #: old DBs self-heal it via the diff-migration.
    waiting_json: str = ""
    #: v1.352.0 — WHO started the run: ``"person"`` when a person pressed Run
    #: (``POST /workflows/run``, ``ironjarvis workflow run``), ``""`` for every
    #: door that starts one on its own (a schedule, a rule, a goal, the chat
    #: tool). Emergency stop admits a person's run (its agent steps carry the
    #: same ``workflow:<name>`` origin a trigger stamps, so the origin alone
    #: cannot tell them apart). Additive column; old rows read ``""``.
    started_by: str = ""
    #: Idea 39 (39-a): the saved chat this was set up from; each result is
    #: written there as a REPORT (``agents/chat_delivery.report_to_chat``).
    #: "" = it reports nowhere (made on a page, or Stop reporting).
    #: Additive; NULL on an older table reads as "". Indexed (the plan;
    #: ``core.db._HOT_INDEXES`` gives an older table the same index).
    chat_thread_id: str = Field(default="", index=True)
    #: Leap 06-b: the REHEARSAL this run is (``tools/rehearsal``), "" for a
    #: real run. Set only by ``WorkflowEngine.create_record``'s caller (the
    #: rehearsal's own door), never from a step or a model. A rehearsal's run
    #: holds every step that would change something, publishes no workflow
    #: event, and is left out of the Workflows page's run history. Additive;
    #: NULL on an older table reads as "".
    rehearsal_id: str = ""
    #: H-1: this run is Local only (its saved workflow is, or it was started
    #: inside Local only work), so ``WorkflowEngine.run_record`` drives it,
    #: and a resume after its question, inside a Local only scope. Set only by
    #: ``create_record``. Additive; NULL on an older table reads as off.
    local_only: bool | None = Field(default=False)
    #: Review fix (release 11's folder): the folder of its own the run was
    #: STARTED with (``WorkflowRecord.folder`` at that moment; "" = none), so
    #: a resume after an answer, a wait or a restart works in the same folder
    #: even if the saved workflow was changed meanwhile. Set only by
    #: ``WorkflowEngine.create_record``. Additive: NULL on an older table =
    #: a run made before the run kept it (a resume reads the saved workflow's).
    folder: str | None = Field(default="")
    started_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None


#: Idea 09 (09-c): a run parked on a "Wait until" step. Deliberately NOT
#: ``waiting`` (which every door that answers a question reads: the answer
#: route, the bell, the phone, chat, a schedule's "Needs you"): nothing is
#: asked of the person, and no answer may end the wait. Like ``waiting`` it
#: survives a restart (:func:`reconcile_interrupted_runs` leaves it), and
#: ``workflows/waits.WaitKeeper`` carries it on by itself.
WAITING_UNTIL = "waiting_until"
#: Every status of a run that has not ended (the ONE list: the home counts,
#: the Status map, the phone's status line, a rehearsal's "already running").
LIVE_RUN_STATUSES: tuple[str, ...] = ("running", "waiting", WAITING_UNTIL, "cancelling", "resuming")
#: A run no engine is driving right now: parked on a question or a wait.
PARKED_RUN_STATUSES: tuple[str, ...] = ("waiting", WAITING_UNTIL)


def real_runs():
    """Leap 06-b: the SQL condition for a run that is NOT a rehearsal (its
    ``rehearsal_id`` is "" or NULL on an older row). Every count, list and
    retention window of workflow runs uses it: a rehearsal is no run of the
    workflow."""
    return (WorkflowRunRecord.rehearsal_id == "") | (WorkflowRunRecord.rehearsal_id.is_(None))  # type: ignore[union-attr]


def reconcile_interrupted_runs(engine: Engine) -> int:
    """On boot, mark runs left ``running``/``cancelling`` by a crash/restart as
    ``interrupted`` (none are actually executing on a fresh process) so they
    don't linger as forever-spinning rows. Returns how many were flipped."""
    marked = 0
    with session_scope(engine) as db:
        rows = list(
            db.exec(
                select(WorkflowRunRecord).where(
                    # "waiting" is deliberately ABSENT: parked runs are not
                    # executing — they survive restarts by design (v1.121.0).
                    # "resuming" is a claimed-but-not-yet-running answer; a
                    # crash there leaves nothing executing either, so it
                    # reconciles like running.
                    WorkflowRunRecord.status.in_(("running", "cancelling", "resuming"))
                )
            )
        )
        for r in rows:
            r.status = "interrupted"
            r.current_session_id = None
            if r.finished_at is None:
                r.finished_at = utcnow()
            db.add(r)
            marked += 1
        if marked:
            db.commit()
    return marked


class WorkflowRecord(SQLModel, table=True):
    """A saved workflow *definition* — an agent-authored, persisted process.

    Stores the ordered steps as JSON so the engine can re-load and run it, and
    so the dashboard can list every workflow the user (or an agent) created.
    Upserted by ``name`` via :class:`~iron_jarvis.workflows.store.WorkflowStore`.
    """

    id: str = Field(default_factory=lambda: new_id("wf"), primary_key=True)
    name: str = Field(index=True, unique=True)
    description: str = ""
    steps_json: str = "[]"
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    #: Leap 06-b: when the user pressed Keep it on a rehearsal of this
    #: workflow (None = never). Additive column (auto-reconciled).
    rehearsed_at: datetime | None = None
    #: The intelligence plan, release 11: the FOLDER its tool steps work in
    #: (a job saved from the steps you did by hand in one folder). "" = none:
    #: the project pin's folder, else a scratch folder, as before. A project
    #: pin with a folder wins. Additive column (auto-reconciled).
    folder: str = ""
    #: H-1: saved (or its steps changed) INSIDE Local only work, so every run
    #: of it is Local only, whoever starts it (``WorkflowEngine.create_record``
    #: keeps it on the run). Only ever turned on (``WorkflowStore.save``).
    #: Additive; NULL on an older table reads as off.
    local_only: bool | None = Field(default=False)


#: Release 11: the earlier versions one workflow keeps, at most.
VERSIONS_MAX = 20


class WorkflowVersionRecord(SQLModel, table=True):
    """An EARLIER version of a saved workflow (the intelligence plan, release
    11): written by :meth:`~iron_jarvis.workflows.store.WorkflowStore.save`
    just before a save changes the steps, the description or the folder, so
    the saved steps can be put back. Keyed by the workflow's id (a rename
    keeps them); removed with the workflow. At most :data:`VERSIONS_MAX` per
    workflow, the oldest dropped first."""

    __tablename__ = "workflowversion"

    id: str = Field(default_factory=lambda: new_id("wfver"), primary_key=True)
    workflow_id: str = Field(default="", index=True)
    steps_json: str = "[]"
    description: str = ""
    folder: str = ""
    #: When the version it holds was replaced.
    replaced_at: datetime = Field(default_factory=utcnow)
