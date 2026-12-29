"""Schedule CRUD and manual-fire routes (split flat from :mod:`daemon.routes.system`)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException

from ...core.failures import plain_failure
from ...scheduling import knobs as _knobs
from ..schemas import ScheduleAdd, SchedulePatch

#: Intent-first release 5: "leave the schedule's kept list as it is".
_KEEP_UNDERSTOOD: Any = object()


def register(app: FastAPI, d) -> None:
    """Attach schedule routes to *app* in original :mod:`daemon.routes.system` order."""

    @app.get("/schedules")
    def list_schedules() -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        held: dict[str, list[dict[str, Any]]] = {}
        store = getattr(d.platform, "grants", None)
        if store is not None:
            try:
                for g in store.list("schedule"):
                    held.setdefault(g.scope_id, []).append(store.as_dict(g))
            except Exception:  # noqa: BLE001 — a store fault lists none, never breaks the page
                held = {}
        tasks = d.platform.scheduler.list()
        from ...agents import chat_delivery as _cd

        titles = _cd.chat_titles(d.platform.engine, [getattr(t, "chat_thread_id", "") for t in tasks])
        from ...tools import rehearse_first as _rf

        kept = _rf.kept_ids(d.platform.engine, "schedule")
        for t in tasks:
            row = t.model_dump()
            row["rehearse"] = _rf.row_view("schedule", t, kept)
            row["chat_thread_id"] = str(getattr(t, "chat_thread_id", "") or "")
            row["reports_to"] = _cd.reports_to_view(row["chat_thread_id"], titles)
            payload = t.decoded_payload()
            pid = payload.get("project_id") if isinstance(payload, dict) else None
            row["project_id"] = pid if isinstance(pid, str) else ""
            agent = payload.get("agent_type") if isinstance(payload, dict) else None
            row["agent_type"] = agent if isinstance(agent, str) else ""
            row.update(_knobs.decode_knobs(payload))
            row["standing_grants"] = held.get(t.name, [])
            rows.append(row)
        replayed = [r["name"] for r in rows if r.get("browser") == "jarvis"]
        if replayed:
            from ...browser.replay import last_runs

            proofs = last_runs(d.platform.engine, replayed)
            for r in rows:
                if r.get("browser") == "jarvis":
                    r["proof"] = proofs.get(r["name"])
        on_desktop = [r["name"] for r in rows if r.get("desktop")]
        if on_desktop:
            from ...desktop.replay import last_runs as desktop_runs

            proofs = desktop_runs(d.platform.engine, on_desktop)
            for r in rows:
                if r.get("desktop"):
                    r["proof"] = proofs.get(r["name"])
        return {"schedules": rows}

    def _check_schedule_payload(name: str, kind: str, payload: dict) -> None:
        from ...scheduling.checks import ScheduleRefused, check_payload

        try:
            check_payload(d.platform, name, kind, payload)
        except ScheduleRefused as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from None

    async def _understood_for(kind: str, payload: dict) -> dict[str, Any] | None:
        from ...capability_search import task_step as _ts

        if kind != "task" or not isinstance(payload, dict):
            return None
        provider, model = await asyncio.to_thread(
            _ts.unattended_pair,
            d.platform,
            payload.get("agent_type"),
            payload.get("provider"),
            payload.get("model"),
            "schedule",
        )
        routed, record = await _ts.understand(
            d.platform,
            payload.get("task"),
            provider,
            model,
            local_only=_knobs.row_is_local_only(payload),
        )
        return _ts.kept_list(_ts.tools_of(routed), record)

    @app.post("/schedules")
    async def add_schedule(body: ScheduleAdd) -> dict[str, Any]:
        from ...capability_search import task_step as _ts

        payload = _ts.scrub(dict(body.payload or {}))
        await asyncio.to_thread(_check_schedule_payload, body.name, body.kind, payload)
        kept = await _understood_for(body.kind, payload)
        if kept is not None:
            payload[_ts.PAYLOAD_KEY] = kept
        try:
            rec = await asyncio.to_thread(
                d.platform.scheduler.add_task,
                body.name,
                body.cron,
                run_at=body.run_at,
                interval_seconds=body.interval_seconds,
                kind=body.kind,
                payload=payload,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That schedule could not be saved.", exc))
        return rec.model_dump()

    @app.patch("/schedules/{name}")
    async def patch_schedule(name: str, body: SchedulePatch) -> dict[str, Any]:
        rec = await asyncio.to_thread(d.platform.scheduler.get, name)
        if rec is None:
            raise HTTPException(status_code=404, detail=f"no scheduled task named {name!r}")
        triggers = [
            body.cron is not None,
            body.run_at is not None,
            body.interval_seconds is not None,
        ]
        if sum(triggers) > 1:
            raise HTTPException(
                status_code=400, detail="set only one of cron, run_at, interval_seconds"
            )
        kind = body.kind if body.kind is not None else rec.kind
        before_local = _knobs.record_payload_is_local_only(rec)
        before = rec.decoded_payload()
        merged = _knobs.merge_payload(before, body.payload_set, body.payload_unset)
        # C12-B6 / C13-B7: preserve the monotonic Local-only latch (failing
        # closed on corrupt/non-dict payload_json) BEFORE pre-update checks
        # and _understood_for() so unsetting/falsing local_only in PATCH
        # cannot send the edited task prompt to a cloud model.
        if (before_local or _knobs.row_is_local_only(merged)) and isinstance(merged, dict):
            merged["local_only"] = True
        await asyncio.to_thread(_check_schedule_payload, name, kind, merged)
        understood: Any = _KEEP_UNDERSTOOD
        old_task = before.get("task") if isinstance(before, dict) else None
        if kind == "task" and isinstance(merged, dict) and merged.get("task") != old_task:
            understood = await _understood_for(kind, merged)
        try:
            rec = await asyncio.to_thread(
                lambda: d.platform.scheduler.update_task(
                    name,
                    cron=body.cron,
                    run_at=body.run_at,
                    interval_seconds=body.interval_seconds,
                    kind=body.kind,
                    payload=merged,
                    enabled=body.enabled,
                    **({} if understood is _KEEP_UNDERSTOOD else {"understood": understood}),
                )
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That schedule could not be changed.", exc))
        row = rec.model_dump()
        row.update(_knobs.decode_knobs(rec.decoded_payload()))
        return row

    @app.delete("/schedules/{name}")
    def remove_schedule(name: str) -> dict[str, Any]:
        from ...settings import page_records as _pr

        prior = _pr.snapshot(d.platform, "schedule", name)
        removed = d.platform.scheduler.remove(name)
        out: dict[str, Any] = {"removed": removed}
        if removed and prior is not None:
            out["action_id"] = _pr.journal_removal(
                d.platform,
                tool="schedule_delete",
                record="schedule",
                name=name,
                prior=prior,
                summary=f"Removed the schedule '{name}'.",
            )
        return out

    @app.post("/schedules/{name}/run")
    async def run_schedule(name: str) -> dict[str, Any]:
        try:
            await d.platform.scheduler.run_now(name)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=plain_failure("That schedule was not found.", exc),
            )
        rec = await asyncio.to_thread(d.platform.scheduler.get, name)
        return {
            "ran": name,
            "last_status": getattr(rec, "last_status", ""),
            "last_detail": getattr(rec, "last_detail", ""),
            "last_session_id": getattr(rec, "last_session_id", ""),
        }
