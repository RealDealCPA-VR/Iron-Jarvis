"""Workflow + template routes.

Moved verbatim from daemon/app.py's create_app; closure-local state is
reached through ``d`` (see the deps object built in create_app).
"""

from __future__ import annotations

import asyncio
import json
import logging
import weakref

from fastapi import FastAPI, HTTPException
from sqlmodel import select
from typing import Any

from ...core.failures import plain_failure
from ..schemas import (
    TemplateCreateBody,
    TemplateUpdateBody,
    WorkflowGenerateBody,
    WorkflowAnswerBody,
    WorkflowPatchBody,
    WorkflowRunBody,
    WorkflowSaveBody,
)
from ...core.db import session_scope

log = logging.getLogger("iron_jarvis.workflows")

#: The way out a "no tool named X" refusal names (v1.449.0, Wave D item 42):
#: it lives with the check that says it (``workflows/checks``), kept under
#: this name for the callers that import it from here.
from ...workflows.checks import NO_TOOL_FIX  # noqa: E402,F401


def _workflow_references(d, name: str) -> list[dict[str, Any]]:
    """Every automation that will FIRE the saved workflow ``name`` by name —
    and so fails with "no saved workflow" the moment it is deleted.

    Two stores resolve a workflow by name at fire time: a ``kind="workflow"``
    schedule whose payload names it (``workflow``/``name``) without carrying
    inline ``steps`` (platform ``_run_scheduled_workflow``), and a reflex rule
    with ``action="workflow"`` (``reflex/router.py``). Goals and sessions
    never do. Best-effort per store: a store that cannot answer is logged and
    skipped, and the UI says the check failed rather than "nothing uses it".
    """
    refs: list[dict[str, Any]] = []
    try:
        for row in d.platform.scheduler.list():
            if row.kind != "workflow":
                continue
            payload = row.decoded_payload()
            if payload.get("steps"):
                continue  # inline steps run as given; the name is a label
            if (payload.get("workflow") or payload.get("name")) == name:
                refs.append(
                    {"kind": "schedule", "name": row.name, "enabled": bool(row.enabled)}
                )
    except Exception:  # noqa: BLE001 — a references check must never 500 a delete
        log.exception("workflow references: schedules could not be read")
    try:
        for rule in d.platform.reflex.list():
            if rule.action == "workflow" and rule.target == name:
                refs.append(
                    {
                        "kind": "reflex",
                        "id": rule.id,
                        "name": rule.name,
                        "enabled": bool(rule.enabled),
                    }
                )
    except Exception:  # noqa: BLE001
        log.exception("workflow references: reflex rules could not be read")
    return refs


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    # C16-A13 (P1): Keep platform.grants live cache in sync whenever a workflow
    # is renamed via WorkflowStore.patch (HTTP route, chat tool, or internal).
    _eng = getattr(getattr(d, "platform", None), "engine", None)
    _grants = getattr(getattr(d, "platform", None), "grants", None)
    if _eng is not None and _grants is not None and hasattr(_grants, "refresh"):
        from ...workflows.store import on_renamed as _wf_on_renamed

        _grants_ref = weakref.ref(_grants)

        def _refresh_grants(_old: str, _new: str) -> None:
            g = _grants_ref()
            if g is not None:
                g.refresh()

        try:
            _wf_on_renamed(_eng, _refresh_grants)
        except TypeError:
            pass

    async def _spawn_run_or_interrupt(rec_id: str, coro) -> None:
        """Spawn a workflow-run coroutine, honestly. During daemon drain the
        governor refuses new background work and returns None (closing the
        coroutine) — the record would then sit 'running'/'resuming' as a
        zombie until the next boot's reconcile. Mark it 'interrupted' NOW so
        every surface tells the truth immediately (v1.170.0 coordinator).

        C7-B10: offload the fallback SQLite update onto a worker thread so an
        ``async def`` route never blocks the event loop under DB contention.
        """
        if d._spawn_bg(rec_id, coro) is not None:
            return
        from ...core.ids import utcnow
        from ...workflows.models import WorkflowRunRecord

        def _mark_interrupted() -> None:
            with session_scope(d.platform.engine) as db:
                rec = db.get(WorkflowRunRecord, rec_id)
                if rec is not None and rec.status in ("running", "resuming"):
                    rec.status = "interrupted"
                    rec.finished_at = rec.finished_at or utcnow()
                    db.add(rec)
                    db.commit()

        await asyncio.to_thread(_mark_interrupted)

    @app.post("/workflows/run")
    async def workflow_run(body: WorkflowRunBody) -> dict[str, Any]:
        """A PERSON pressed Run (the canvas, the chat's draft card, the
        workflows page, a curl): the record is marked person-started
        (v1.352.0), so Emergency stop admits its agent steps — "work you
        start keeps going". A schedule, a rule, a goal and the chat tool
        start runs through the engine directly and stay refused."""
        from ...workflows.engine import (
            STARTED_BY_PERSON,
            WorkflowEngine,
            load_workflow,
            load_workflow_toml,
        )

        from ...workflows.engine import UnknownStepKind

        def _refused(exc: ValueError) -> HTTPException:
            # Idea 09: a step of a kind this version does not know is refused
            # by name when the workflow is loaded (never run as an agent step).
            return HTTPException(status_code=400, detail=str(exc))

        if body.toml:
            # C12-A6 (P0): Parse body.toml strictly as inline TOML off the event
            # loop — never interpret an HTTP JSON string as a local/UNC file path.
            try:
                wf = await asyncio.to_thread(
                    load_workflow_toml, body.toml, allow_path=False
                )
            except ValueError as exc:
                raise _refused(exc)
        elif body.name and body.steps is not None:
            # Project pin + C7-B2 saved Local-only/folder inheritance: an
            # explicit body.project_id wins ("" = force unpinned); otherwise a
            # run of a SAVED def inherits its pin, folder, and local_only flag.
            # C7-B10: offload SQLite reads off the asyncio event loop.
            from ...workflows.store import WorkflowStore

            def _saved_run_meta() -> tuple[str | None, str, bool]:
                store = WorkflowStore(d.platform.engine)
                saved_pid = (
                    store.get_project_id(body.name)
                    if body.project_id is None
                    else body.project_id
                )
                saved_rec = store.get(body.name)
                saved_folder = (
                    str(getattr(saved_rec, "folder", "") or "")
                    if saved_rec is not None
                    else ""
                )
                saved_local_only = (
                    getattr(saved_rec, "local_only", False) is True
                    if saved_rec is not None
                    else False
                )
                return saved_pid, saved_folder, saved_local_only

            pid, saved_folder, saved_local_only = await asyncio.to_thread(
                _saved_run_meta
            )
            try:
                wf = load_workflow(
                    {
                        "name": body.name,
                        "steps": body.steps,
                        "project_id": pid,
                        "folder": saved_folder,
                        "local_only": saved_local_only,
                    }
                )
            except ValueError as exc:
                raise _refused(exc)
        elif body.name:
            # v1.170.0 — ``name`` ALONE runs the SAVED def: stored steps + the
            # project pin resolve server-side via load_def (the ONE composition
            # point), so every caller — chat's workflow_run tool, the "+" menu,
            # a curl — picks the pin up for free instead of re-posting steps.
            # C7-B10: offload SQLite read off the asyncio event loop.
            from ...workflows.store import WorkflowStore

            try:
                wf = await asyncio.to_thread(
                    lambda: WorkflowStore(d.platform.engine).load_def(body.name)
                )
            except UnknownStepKind as exc:
                raise _refused(exc)
            if wf is None:
                raise HTTPException(
                    status_code=404, detail=f"no saved workflow named '{body.name}'"
                )
            if body.project_id is not None:
                # Same override rule as the name+steps branch: explicit wins,
                # "" forces an unpinned run.
                wf.project_id = body.project_id.strip() or None
        else:
            raise HTTPException(
                status_code=400,
                detail="provide `toml`, `name`+`steps`, or the `name` of a saved workflow",
            )
        # Create the record synchronously (validating steps), then run it in the
        # BACKGROUND: the HTTP request no longer blocks for the multi-minute run
        # (which was aborting clients into a false "couldn't reach the daemon").
        # The intelligence plan, release 11: a workflow saved from fixed steps
        # reads plain text only; a Run with an input of another kind is
        # refused in the schedule door's own sentence (off the loop: a read).
        if body.inputs:
            from ...scheduling.fixed_steps import run_problem

            problem = await asyncio.to_thread(run_problem, d.platform, wf, dict(body.inputs))
            if problem:
                raise HTTPException(status_code=422, detail=problem)
        engine = WorkflowEngine(d.platform, d.orchestrator)
        # v1.170.0 inputs (contract 5): forwarded ONLY when the caller sent
        # them, so the legacy call stays byte-identical to the engine.
        run_kwargs: dict[str, Any] = {}
        if body.inputs is not None:
            run_kwargs["inputs"] = dict(body.inputs)
        try:
            # v1.226.0: the INSERT waits behind any long writer (VACUUM) for
            # up to busy_timeout — on a worker thread, never on the loop.
            rec = await asyncio.to_thread(
                engine.create_record, wf, started_by=STARTED_BY_PERSON, **run_kwargs
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That workflow could not start.", exc))
        await _spawn_run_or_interrupt(rec.id, engine.run_record(rec, wf, **run_kwargs))
        return rec.model_dump()

    @app.get("/workflows/runs")
    def workflow_runs(
        limit: int = 50, status: str | None = None, slim: bool = False, offset: int = 0
    ) -> dict[str, Any]:
        """List runs, newest first.

        v1.168.0 ADDITIVE: ``status`` filters server-side — the notification
        bell polls for parked (``waiting``) runs, and a client-side filter over
        a newest-first page is chunk-blind (a parked run older than the page
        silently vanishes from the count). ``slim`` drops the heavy blobs
        (``steps_json``/``outputs_json`` — every step's outputs) so global
        chrome can poll cheaply; ``waiting_json`` survives slim mode because it
        carries the question the bell renders. Defaults unchanged.

        v1.170.0 ADDITIVE: ``offset`` pages past the newest rows (applied after
        the same ordering + ``status`` filter). Default 0 = exactly the old
        response.
        """
        from ...workflows.models import WorkflowRunRecord, real_runs

        limit = max(1, min(200, limit))  # clamp: newest-first, bounded
        offset = max(0, offset)
        # DC-P0-3: when slim=True, exclude heavy steps_json/outputs_json blobs
        # in the SQL SELECT itself rather than loading them only to pop() them.
        _SLIM_OMIT = frozenset({"steps_json", "outputs_json"})
        if slim:
            cols = [
                col
                for col in WorkflowRunRecord.__table__.columns  # type: ignore[attr-defined]
                if col.name not in _SLIM_OMIT
            ]
            col_names = [c.name for c in cols]
            with session_scope(d.platform.engine) as db:
                stmt = (
                    select(*cols)  # type: ignore[call-overload]
                    .where(real_runs())
                    .order_by(WorkflowRunRecord.started_at.desc())  # type: ignore[attr-defined]
                    .limit(limit)
                )
                if status:
                    stmt = stmt.where(WorkflowRunRecord.status == status)
                if offset:
                    stmt = stmt.offset(offset)
                raw_rows = list(db.exec(stmt))
            dumped = [dict(zip(col_names, r)) for r in raw_rows]
            from ...agents import chat_delivery as _cd

            titles = _cd.chat_titles(
                d.platform.engine, [str(r.get("chat_thread_id") or "") for r in dumped]
            )
            for out in dumped:
                to = _cd.reports_to_view(str(out.get("chat_thread_id") or ""), titles)
                if to is not None:
                    out["reports_to"] = to
            return {"runs": dumped}

        with session_scope(d.platform.engine) as db:
            stmt = (
                select(WorkflowRunRecord)
                .order_by(WorkflowRunRecord.started_at.desc())  # type: ignore[attr-defined]
                .limit(limit)
            )
            if status:
                stmt = stmt.where(WorkflowRunRecord.status == status)
            # Leap 06-b: a rehearsal's run is not a run of the workflow; its
            # report is the rehearsal's card (GET /rehearsals/{id}).
            stmt = stmt.where(real_runs())
            if offset:
                stmt = stmt.offset(offset)
            rows = list(db.exec(stmt))

        # Idea 39 (39-a): a run from a chat says where its end is reported
        # ("Reports to <chat>" with Stop reporting while it runs). One read
        # of the titles; the key rides only on such a run.
        from ...agents import chat_delivery as _cd

        titles = _cd.chat_titles(d.platform.engine, [getattr(r, "chat_thread_id", "") for r in rows])

        def _dump(r) -> dict[str, Any]:
            out = r.model_dump()
            to = _cd.reports_to_view(getattr(r, "chat_thread_id", ""), titles)
            if to is not None:
                out["reports_to"] = to
            return out

        return {"runs": [_dump(r) for r in rows]}

    @app.post("/workflows/runs/prune")
    def workflow_runs_prune(keep: int = 500) -> dict[str, Any]:
        """Trim run HISTORY (v1.170.0): delete the oldest FINISHED runs beyond
        the newest ``keep``. Live state is untouchable — running, parked
        (waiting), cancelling, and resuming rows survive regardless of age —
        and ``interrupted`` (RESUMABLE, contract 4) rows survive the keep
        window too, pruned only past an age threshold so a rendered Resume
        button never 404s (see :func:`workflows.store.prune_runs`)."""
        from ...workflows.store import prune_runs

        keep = max(0, min(100_000, keep))
        deleted = prune_runs(d.platform.engine, keep=keep)
        return {"deleted": deleted, "keep": keep}

    @app.get("/workflows/runs/{run_id}")
    def workflow_run_detail(run_id: str) -> dict[str, Any]:
        from ...workflows.models import WorkflowRunRecord

        with session_scope(d.platform.engine) as db:
            rec = db.get(WorkflowRunRecord, run_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such run")
        return rec.model_dump()

    @app.post("/workflows/runs/{run_id}/cancel")
    def workflow_run_cancel(run_id: str) -> dict[str, Any]:
        """Ask a live run to stop. Flips status to 'cancelling' (the engine
        checks it before each step) AND best-effort cancels the in-flight step
        session. A PARKED run (on a question, or 09-c's "Wait until") has no
        engine loop to notice the flag, so it cancels directly. Cancelling a
        finished run → 409.

        Idea 09 (09-c): both changes are ONE compare-and-set
        (``UPDATE … WHERE status IN …``): a wait's keeper carries a run on by
        claiming it the same way, so a Stop and a wait that ends together
        leave exactly one of them, never a stopped run that carries on or a
        carried-on run read back as stopping."""
        from sqlalchemy import update as _sql_update

        from ...core.ids import utcnow
        from ...workflows.models import PARKED_RUN_STATUSES, WorkflowRunRecord

        with session_scope(d.platform.engine) as db:
            rec = db.get(WorkflowRunRecord, run_id)
            if rec is None:
                raise HTTPException(status_code=404, detail="no such run")
            status = ""
            for _attempt in range(3):
                if rec.status in ("completed", "completed_with_failures", "failed", "cancelled", "interrupted"):
                    raise HTTPException(status_code=409, detail=f"run already {rec.status}")
                parked = db.exec(
                    _sql_update(WorkflowRunRecord)
                    .where(
                        WorkflowRunRecord.id == run_id,
                        WorkflowRunRecord.status.in_(PARKED_RUN_STATUSES),  # type: ignore[attr-defined]
                    )
                    .values(status="cancelled", waiting_json="", finished_at=utcnow())
                )
                if getattr(parked, "rowcount", 0) == 1:
                    db.commit()
                    db.refresh(rec)
                    # Idea 09: a run parked INSIDE a block has that block open,
                    # and a waiting step reads "waiting"; a stopped run says
                    # neither. (A parked run has no engine writing its record.)
                    from ...workflows.engine import settle_open_blocks

                    try:
                        outs = json.loads(rec.outputs_json or "{}")
                    except (TypeError, ValueError):
                        outs = {}
                    if isinstance(outs, dict):
                        changed = settle_open_blocks(outs, "cancelled")
                        for out in outs.values():
                            if isinstance(out, dict) and out.get("status") == "waiting":
                                out["status"] = "cancelled"
                                changed = True
                        if changed:
                            rec.outputs_json = json.dumps(outs, ensure_ascii=False, default=str)
                            db.add(rec)
                            db.commit()
                            db.refresh(rec)
                    status = "cancelled"
                    break
                live = db.exec(
                    _sql_update(WorkflowRunRecord)
                    .where(
                        WorkflowRunRecord.id == run_id,
                        WorkflowRunRecord.status.in_(("running", "resuming", "cancelling")),  # type: ignore[attr-defined]
                    )
                    .values(status="cancelling")
                )
                db.commit()
                if getattr(live, "rowcount", 0) == 1:
                    db.refresh(rec)
                    status = "cancelling"
                    break
                db.refresh(rec)  # it moved between the two: read it again
            if not status:
                raise HTTPException(status_code=409, detail=f"run is {rec.status}")
            current = rec.current_session_id
        if status == "cancelled":
            # v1.358.0 re-review: a WAITING run ends here, with no engine loop
            # to publish ``workflow.completed`` — so a schedule that parked it
            # is told directly, or its row keeps "Needs you" over a run its own
            # page calls Stopped. Best effort; never fails the cancel.
            settle = getattr(d.platform, "settle_stopped_waiting", None)
            if callable(settle):
                try:
                    settle(run_id)
                except Exception:  # noqa: BLE001 — the cancel already landed
                    pass
        if current:
            try:
                d.orchestrator.cancel_session(current)
            except Exception:  # noqa: BLE001 — best-effort; the pre-step check still stops it
                pass
        if status == "cancelling":
            # v1.505.0 (north-star 5.1): a TOOL step has no session to cancel;
            # its call in flight is stopped on its own loop, and the run ends
            # Stopped instead of waiting for the call to answer.
            from ...workflows.engine import cancel_tool_steps

            cancel_tool_steps(run_id)
        return {"id": run_id, "status": status}

    @app.post("/workflows/runs/{run_id}/answer")
    async def workflow_run_answer(run_id: str, body: WorkflowAnswerBody) -> dict[str, Any]:
        """Answer a parked run's question (v1.121.0): the human gate opens and
        the remaining steps run in the background. Returns the resumed record
        immediately (run polling / step events carry the rest, exactly like
        POST /workflows/run)."""
        from ...workflows.engine import WorkflowEngine
        from ...workflows.models import WorkflowRunRecord

        answer = (body.answer or "").strip()
        if not answer:
            raise HTTPException(status_code=400, detail="an answer is required")
        # ATOMIC claim (waiting -> resuming): the gate is answerable from two
        # surfaces at once (the chat card and this page), and a double-submit
        # without a compare-and-set would resume the tail TWICE — duplicate
        # sessions, duplicate notify sends, interleaved record writes.
        from sqlalchemy import update as _sql_update

        def _claim() -> WorkflowRunRecord:  # v1.226.0: the write runs off the loop
            with session_scope(d.platform.engine) as db:
                rec = db.get(WorkflowRunRecord, run_id)
                if rec is None:
                    raise HTTPException(status_code=404, detail="no such run")
                claimed = db.exec(
                    _sql_update(WorkflowRunRecord)
                    .where(
                        WorkflowRunRecord.id == run_id,
                        WorkflowRunRecord.status == "waiting",
                    )
                    .values(status="resuming")
                )
                db.commit()
                if getattr(claimed, "rowcount", 0) != 1:
                    from ...workflows.models import WAITING_UNTIL

                    if rec.status == WAITING_UNTIL:
                        # 09-c: a run waiting UNTIL something asks nothing.
                        raise HTTPException(
                            status_code=409,
                            detail="This run is waiting until something happens and has no question to answer.",
                        )
                    raise HTTPException(
                        status_code=409,
                        detail=f"run is {rec.status}, not waiting — it may already be answered",
                    )
                db.refresh(rec)
                return rec

        rec = await asyncio.to_thread(_claim)
        engine = WorkflowEngine(d.platform, d.orchestrator)
        await _spawn_run_or_interrupt(rec.id, engine.resume_after_answer(rec, answer))
        return {"id": run_id, "status": "running", "answered": True}

    @app.post("/workflows/runs/{run_id}/resume")
    async def workflow_run_resume(run_id: str) -> dict[str, Any]:
        """Resume an ``interrupted`` run (v1.170.0) from its first
        non-completed step — a daemon restart mid-run no longer means starting
        the whole workflow (and re-doing its side effects) from scratch.

        ATOMIC claim (interrupted -> resuming), the exact compare-and-set
        /answer uses: Resume buttons render on two surfaces at once, and a
        double-submit without it would drive the tail TWICE. Any other status
        is an honest 409. ``finished_at`` is cleared (the reconciler stamped
        it; a resuming run is not finished) and the engine's resume helper
        rebuilds the def + remaining work from the record alone.
        """
        from ...workflows.engine import WorkflowEngine
        from ...workflows.models import WorkflowRunRecord
        from sqlalchemy import update as _sql_update

        engine = WorkflowEngine(d.platform, d.orchestrator)

        def _claim() -> tuple[WorkflowRunRecord, dict[str, Any]]:
            # v1.226.0: validate + claim on a worker thread (the write may wait
            # behind a long writer for up to busy_timeout).
            with session_scope(d.platform.engine) as db:
                rec = db.get(WorkflowRunRecord, run_id)
                if rec is None:
                    raise HTTPException(status_code=404, detail="no such run")
                if getattr(rec, "rehearsal_id", ""):
                    # Leap 06-b: a rehearsal is never picked up again (its
                    # report said it stopped); rehearse the workflow again.
                    raise HTTPException(
                        status_code=409,
                        detail="This run was a rehearsal, so it is not picked up again. Rehearse the workflow again.",
                    )
                # Pre-validate BEFORE claiming (coordinator, v1.170.0): an
                # unreconstructable record (corrupt steps_json) that we claimed
                # first would sit in 'resuming' until the next boot's reconcile.
                # Validate sync, refuse honest, claim only what can actually run.
                if rec.status == "interrupted":
                    try:
                        engine.rebuild_run(rec)
                    except ValueError as exc:
                        raise HTTPException(
                            status_code=422,
                            detail=plain_failure("This run cannot be picked up again.", exc),
                        )
                claimed = db.exec(
                    _sql_update(WorkflowRunRecord)
                    .where(
                        WorkflowRunRecord.id == run_id,
                        WorkflowRunRecord.status == "interrupted",
                    )
                    .values(status="resuming", finished_at=None, current_session_id=None)
                )
                db.commit()
                if getattr(claimed, "rowcount", 0) != 1:
                    raise HTTPException(
                        status_code=409,
                        detail=f"run is {rec.status}, not interrupted — only "
                        f"interrupted runs can be resumed",
                    )
                db.refresh(rec)
                return rec, rec.model_dump()

        rec, out = await asyncio.to_thread(_claim)
        await _spawn_run_or_interrupt(rec.id, engine.resume_interrupted(rec))
        return out

    # Saved workflow definitions (agents author these; the editor loads/saves them).
    @app.get("/workflows")
    def list_workflows() -> dict[str, Any]:
        from ...workflows.engine import workflow_grant_scope_id
        from ...workflows.store import WorkflowStore

        # v1.505.0 (north-star 5.2, D10): each saved workflow's LIVE standing
        # grants ("Always for this workflow"), keyed the way its step runs'
        # origin stamp carries the name, so its row shows them with a Remove
        # press. One read; a store fault lists none.
        held: dict[str, list[dict[str, Any]]] = {}
        store = getattr(d.platform, "grants", None)
        if store is not None:
            try:
                for g in store.list("workflow"):
                    held.setdefault(g.scope_id, []).append(store.as_dict(g))
            except Exception:  # noqa: BLE001
                held = {}
        # Release 11 re-check: "uses no model" reads the inputs rules of the
        # schedules that run each workflow (one read of the schedules).
        fills: dict[str, list[Any]] = {}
        sched = getattr(d.platform, "scheduler", None)
        try:
            for task in (sched.list() if sched is not None else []):
                if str(getattr(task, "kind", "") or "") != "workflow":
                    continue
                payload = json.loads(task.payload_json or "{}")
                ref = payload.get("workflow") or payload.get("name") if isinstance(payload, dict) else None
                if isinstance(ref, str) and isinstance(payload.get("inputs"), dict):
                    fills.setdefault(ref, []).append(payload["inputs"])
        except Exception:  # noqa: BLE001 - unreadable: nothing fills it, so it is not said
            fills = {}
        out = []
        wf_store = WorkflowStore(d.platform.engine)
        try:
            # Release 11: "Earlier versions" shows where there are some.
            counts = wf_store.version_counts()
        except Exception:  # noqa: BLE001 - unreadable: none shown
            counts = {}
        # Leap 06-c: "Changed since rehearsal" (steps edited after a kept
        # rehearsal). One read of the kept rehearsals.
        from ...tools import rehearse_first as _rf

        kept = _rf.kept_ids(d.platform.engine, "workflow")
        for w in wf_store.list():
            row = w.model_dump()
            row["rehearse"] = _rf.row_view("workflow", w, kept)
            row["standing_grants"] = held.get(workflow_grant_scope_id(w.name), [])
            row["versions"] = int(counts.get(w.id, 0))
            # Release 11 review: "uses no model" is worked out from the
            # steps as they are NOW, never stored with the workflow.
            try:
                from ...scheduling.fixed_steps import SAME_WAY_WORDS, uses_no_model

                row["same_way"] = SAME_WAY_WORDS if uses_no_model(
                    json.loads(w.steps_json or "[]"), fills.get(w.name, [])) else ""
            except (TypeError, ValueError):
                row["same_way"] = ""
            out.append(row)
        return {"workflows": out}

    def _validate_step_shapes(steps: list[dict]) -> None:
        """SAVE-time strictness (v1.170.0), as a 422 naming the step. The
        check itself is ``workflows/checks.step_problem``: the chat tool that
        saves a workflow asks the same one and refuses in the same words
        (the intelligence plan, release 3)."""
        from ...workflows.checks import step_problem

        problem = step_problem(steps, d.platform)
        if problem:
            raise HTTPException(status_code=422, detail=problem)

    @app.post("/workflows")
    def save_workflow(body: WorkflowSaveBody) -> dict[str, Any]:
        from ...workflows.store import WorkflowStore

        _validate_step_shapes(body.steps)
        store = WorkflowStore(d.platform.engine)
        # None PRESERVES an existing pin (dashboards that don't know about
        # pins re-save the whole def); "" explicitly unpins.
        pid = body.project_id if body.project_id is not None else store.get_project_id(body.name)
        rec = store.save(
            body.name, body.steps, description=body.description, project_id=pid
        )
        out = rec.model_dump()
        out["project_id"] = store.get_project_id(body.name)
        return out

    @app.get("/workflows/{name}")
    def get_workflow(name: str) -> dict[str, Any]:
        from ...workflows.store import WorkflowStore

        store = WorkflowStore(d.platform.engine)
        rec = store.get(name)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such workflow")
        if rec.name != name:
            grants = getattr(d.platform, "grants", None)
            if grants is not None and hasattr(grants, "refresh"):
                grants.refresh()
        out = rec.model_dump()
        out["project_id"] = store.get_project_id(name)
        return out

    @app.patch("/workflows/{name}")
    def patch_workflow(name: str, body: WorkflowPatchBody) -> dict[str, Any]:
        """Rename / re-describe a saved workflow IN PLACE (v1.170.0) — steps
        untouched, project pin MOVED with the name (contract 3). ``None``
        leaves a field alone; 404 unknown; 409 when ``new_name`` is taken.
        Response = the same shape GET /workflows/{name} returns, under the
        NEW name."""
        from ...workflows.store import WorkflowStore

        new_name = body.new_name
        if new_name is not None:
            new_name = new_name.strip()
            if not new_name:
                raise HTTPException(
                    status_code=422, detail="new_name must be non-empty"
                )
        store = WorkflowStore(d.platform.engine)
        try:
            rec = store.patch(name, new_name=new_name, description=body.description)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=plain_failure("That workflow could not be changed.", exc))
        if rec is None:
            raise HTTPException(status_code=404, detail="no such workflow")
        if rec.name != name:
            grants = getattr(d.platform, "grants", None)
            if grants is not None and hasattr(grants, "refresh"):
                grants.refresh()
        out = rec.model_dump()
        out["project_id"] = store.get_project_id(rec.name)
        return out

    @app.get("/workflows/{name}/references")
    def workflow_references(name: str) -> dict[str, Any]:
        """What still fires this saved workflow by name (schedules, reflex
        rules) — the preflight the delete confirm shows, so the user learns
        BEFORE deleting that a nightly schedule is about to start failing.
        404 when the workflow itself does not exist."""
        from ...workflows.store import WorkflowStore

        if WorkflowStore(d.platform.engine).get(name) is None:
            raise HTTPException(status_code=404, detail="no such workflow")
        return {"name": name, "references": _workflow_references(d, name)}

    #: Release 11 (final check): a version the same as the workflow now.
    SAME_AS_NOW = "That version is the same as the workflow now, so nothing changed."

    @app.get("/workflows/{name}/versions")
    def workflow_versions(name: str) -> dict[str, Any]:
        """The intelligence plan, release 11: the earlier versions of a saved
        workflow, newest first (each kept when a save changed it). 404 when
        the workflow does not exist."""
        from ...workflows.store import WorkflowStore

        got = WorkflowStore(d.platform.engine).versions(name)
        if got is None:
            raise HTTPException(status_code=404, detail="no such workflow")
        from ...workflows.store import step_names, version_words
        from ...workflows.validate import count_steps

        out = []
        for v in got:
            try:
                steps = json.loads(v.steps_json or "[]")
            except (TypeError, ValueError):
                steps = []
            out.append({
                "id": v.id, "replaced_at": v.replaced_at, "description": v.description,
                "folder": v.folder, "steps": count_steps(steps),
                # Release 11: what it held, in plain words, for the page.
                "names": step_names(v.steps_json), "words": version_words(v.steps_json),
            })
        return {"name": name, "versions": out}

    @app.post("/workflows/{name}/versions/{version_id}/restore")
    def restore_workflow_version(name: str, version_id: str) -> dict[str, Any]:
        """Release 11: put an earlier version back. Its steps pass the ONE
        save check every door applies (``workflows/checks.step_problem``,
        422 in its words); what it replaces is kept as a version in turn.
        404 for a workflow or a version that is not there."""
        from ...workflows.store import WorkflowStore

        store = WorkflowStore(d.platform.engine)
        v = store.version(name, version_id)
        if v is None:
            raise HTTPException(status_code=404, detail="no such version of that workflow")
        try:
            steps = json.loads(v.steps_json or "[]")
        except (TypeError, ValueError):
            steps = None
        if not isinstance(steps, list):
            raise HTTPException(status_code=422, detail="That version's steps could not be read.")
        _validate_step_shapes(steps)
        if store.is_current(name, version_id):
            # Final check: nothing would change and no version would be kept,
            # so it is said instead of "kept as an earlier version".
            cur = store.get(name)
            out = cur.model_dump() if cur is not None else {"name": name}
            out.update(unchanged=True, note=SAME_AS_NOW)
            return out
        rec = store.restore(name, version_id)
        if rec is None:
            raise HTTPException(status_code=404, detail="no such version of that workflow")
        out = rec.model_dump()
        out["project_id"] = store.get_project_id(rec.name)
        return out

    @app.delete("/workflows/{name}")
    def delete_workflow(name: str) -> dict[str, Any]:
        """Delete a saved workflow definition by name (404 when absent). The
        schedules / reflex rules that still name it are NOT touched — they are
        the user's automations and re-pointing them is their call — but they
        are reported as ``referenced_by`` so an API caller learns what just
        started failing (the dashboard asks the same question up front)."""
        from ...settings import page_records as _pr
        from ...workflows.store import WorkflowStore

        referenced_by = _workflow_references(d, name)
        # v1.504.0 (north-star plan 4.8): recorded with its Undo (steps and
        # all), the way chat's workflow_delete is.
        prior = _pr.snapshot(d.platform, "workflow", name)
        if not WorkflowStore(d.platform.engine).remove(name):
            raise HTTPException(status_code=404, detail="no such workflow")
        action_id = ""
        if prior is not None:
            action_id = _pr.journal_removal(
                d.platform, tool="workflow_delete", record="workflow", name=name, prior=prior,
                summary=f"Removed the workflow '{name}'.",
            )
        return {"deleted": name, "referenced_by": referenced_by, "action_id": action_id}

    @app.post("/workflows/generate")
    async def generate_workflow(body: WorkflowGenerateBody) -> dict[str, Any]:
        """Build (or refine) a workflow from a natural-language description.

        An agent turns the request into a ``{name, description, steps}`` workflow
        (steps = ``{name, agent, task, tool?}``), saves it, and returns it so the
        editor can load it. Refinement: pass ``current`` (the steps in the
        editor) and the new instruction.
        """
        return await d._build_workflow(
            body.description, body.provider, body.model, body.name, body.current
        )

    @app.get("/templates/suggestions")
    def template_suggestions() -> dict[str, Any]:
        """Watch-me-work: task patterns repeated ≥3× in session history that
        aren't templates yet — suggest-only; the user clicks save."""
        from ...templates import TemplateStore

        return {"suggestions": TemplateStore(d.platform.engine).suggest_from_history()}

    # Requirement annotation (v1.128.0): every template says what it needs to
    # actually run (pinned model connected? Pixio key present? email plug-in
    # live?) and WHERE to set it up — before the run fails, not after.
    def _requirement_context() -> dict:
        from ...agents.types import _DEFINITIONS
        from .connections import selectable_models

        try:
            models = selectable_models(d)
        except Exception:  # noqa: BLE001 — annotation must never break listing
            models = []
        try:
            dynamic = [r.name for r in d.platform.agents_registry.list()]
        except Exception:  # noqa: BLE001
            dynamic = []
        return {
            "selectable_models": models,
            "live_tools": list(d.platform.registry.names()),
            "has_secret": d.platform.secrets.get,
            "comm_config": dict(getattr(d.platform.config, "comm", None) or {}),
            "agent_names": [t.value for t in _DEFINITIONS] + dynamic,
        }

    def _annotate(row: dict, ctx: dict) -> dict:
        from ...templates import analyze_requirements

        try:
            reqs = analyze_requirements(
                row.get("task") or "",
                row.get("provider"),
                row.get("model"),
                row.get("agent_type"),
                **ctx,
            )
        except Exception:  # noqa: BLE001 — a checker bug must never hide templates
            reqs = []
        row["requirements"] = reqs
        row["ready"] = all(r["ok"] for r in reqs)
        return row

    # Saved prompts / task templates (one-click re-run of a frequent task).
    @app.get("/templates")
    def list_templates() -> dict[str, Any]:
        from ...templates import TemplateStore

        ctx = _requirement_context()
        return {
            "templates": [
                _annotate(t.model_dump(), ctx)
                for t in TemplateStore(d.platform.engine).list()
            ]
        }

    @app.get("/templates/starters")
    def template_starters() -> dict[str, Any]:
        """The browsable starter library (v1.128.0) — curated templates the
        user can add ANY time, each annotated with what it needs and where to
        set that up. ``already_added`` = a saved template with the same name
        exists (case-insensitive), so the page can offer Add once."""
        from ...templates import STARTER_CATALOG, TemplateStore

        ctx = _requirement_context()
        existing = {
            (t.name or "").strip().lower()
            for t in TemplateStore(d.platform.engine).list()
        }
        starters = []
        for entry in STARTER_CATALOG:
            row = {k: v for k, v in entry.items() if k != "seed"}
            row = _annotate(row, ctx)
            row["already_added"] = entry["name"].strip().lower() in existing
            starters.append(row)
        return {"starters": starters}

    @app.post("/templates")
    def create_template(body: TemplateCreateBody) -> dict[str, Any]:
        from ...templates import TemplateStore

        if not (body.task or "").strip():
            raise HTTPException(status_code=400, detail="task is required")
        rec = TemplateStore(d.platform.engine).create(
            body.name,
            body.task,
            body.agent_type,
            body.provider,
            body.model,
            description=body.description,
        )
        return rec.model_dump()

    @app.patch("/templates/{prompt_id}")
    def update_template(prompt_id: str, body: TemplateUpdateBody) -> dict[str, Any]:
        """Edit a template in place (v1.128.0) — fixing a typo or repointing
        the model used to mean delete + retype everything."""
        from ...templates import TemplateStore

        rec = TemplateStore(d.platform.engine).update(
            prompt_id,
            name=body.name,
            task=body.task,
            agent_type=body.agent_type,
            provider=body.provider,
            model=body.model,
            description=body.description,
            clear_model=body.clear_model,
        )
        if rec is None:
            raise HTTPException(status_code=404, detail="no such template")
        return _annotate(rec.model_dump(), _requirement_context())

    @app.delete("/templates/{prompt_id}")
    def delete_template(prompt_id: str) -> dict[str, Any]:
        from ...templates import TemplateStore

        return {"removed": TemplateStore(d.platform.engine).remove(prompt_id)}
