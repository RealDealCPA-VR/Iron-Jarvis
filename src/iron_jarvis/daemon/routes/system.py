"""System routes: health, updates, usage, blackboard, events WS (plus schedule delegation).

Activity snapshot helpers live in :mod:`.system_activity` and schedule routes in
:mod:`.system_schedules`; all public and test-imported helpers stay re-exported here
and routes register in the exact original Starlette order.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import event as _sa_event
from sqlalchemy.orm import Session as _SASession, object_session as _sa_object_session

from ... import __version__
from ...core.db import session_scope
from ...core.models import Project as _ProjectModel
from .. import app as _app
from ..app import _ws_token_ok
from ..schemas import DesktopIncidentBody, SystemIdleBody, UpdateBody
from . import system_schedules as _system_schedules

#: DC-P1-3: bump on any ORM mutation (at flush AND commit so concurrent readers
#: between flush and commit never pin a pre-commit value) of ``Project`` so
#: ``/health``'s cached ``active_project`` stays accurate without querying
#: SQLite every 5 s.
_PROJECT_GEN_LOCK = threading.Lock()
_PROJECT_GEN = 0
_PROJECT_DIRTY_KEY = "ij_project_gen_dirty"
#: Safety TTL so raw SQL / out-of-band updates never pin stale project metadata.
_HEALTH_PROJECT_CACHE_MAX_AGE_S = 15.0
#: P0-10: lightweight server keepalive ping interval on ``/events`` WebSocket
#: so proxies, OS sleep/wake, and half-open sockets are detected promptly.
_EVENTS_KEEPALIVE_S = 25.0
#: C7-C11: bound every ``/events`` WebSocket send so a half-open / stalled
#: client cannot hang the handler and pin an EventBus subscriber indefinitely.
_EVENTS_SEND_TIMEOUT_S = 10.0


def _bump_project_gen(*_args: Any, **_kwargs: Any) -> None:
    global _PROJECT_GEN
    with _PROJECT_GEN_LOCK:
        _PROJECT_GEN += 1


def _on_project_write(_mapper: Any, _conn: Any, target: Any) -> None:
    _bump_project_gen()
    try:
        sess = _sa_object_session(target)
        if sess is not None:
            sess.info[_PROJECT_DIRTY_KEY] = True
    except Exception:  # noqa: BLE001
        pass


def _on_project_commit(session: Any) -> None:
    if session.info.pop(_PROJECT_DIRTY_KEY, False):
        _bump_project_gen()


for _ev_name in ("after_insert", "after_update", "after_delete"):
    _sa_event.listen(_ProjectModel, _ev_name, _on_project_write)
_sa_event.listen(_SASession, "after_commit", _on_project_commit)
from .system_activity import (  # noqa: F401 - re-exported for callers & tests
    _background_running,
    _browser_health,
    _code_counts,
    _code_serving,
    _night_shift_awake,
    _paired_flag,
    _replies_running,
    _replies_waiting,
    _with_grok_sign_in,
    _working,
    activity_snapshot,
)
from .system_schedules import _KEEP_UNDERSTOOD  # noqa: F401


def register(app: FastAPI, d) -> None:
    """Attach these routes to *app*; ``d`` is the create_app deps object."""
    try:
        from ..durable_turns import bind_event_bus

        bind_event_bus(d.platform.engine, d.platform.event_bus)
    except Exception:  # noqa: BLE001 — a missing notice never stops the app
        pass

    def _excel_open() -> bool:
        try:
            from ...documents.excel_live import excel_seen

            return bool(excel_seen())
        except Exception:  # noqa: BLE001 - a status read never fails on this
            return False

    def _word_open() -> bool:
        try:
            from ...documents.office_live import word_seen

            return bool(word_seen())
        except Exception:  # noqa: BLE001 - a status read never fails on this
            return False

    def _powerpoint_open() -> bool:
        try:
            from ...documents.office_live import slides_seen

            return bool(slides_seen())
        except Exception:  # noqa: BLE001 - a status read never fails on this
            return False

    @app.get("/health")
    def health() -> dict[str, Any]:
        active_project = None
        pid = getattr(d.platform.config, "active_project_id", None)
        if pid:
            now = time.monotonic()
            gen = _PROJECT_GEN
            cached = getattr(d, "_health_project_cache", None)
            if (
                isinstance(cached, tuple)
                and len(cached) == 4
                and cached[0] == gen
                and cached[1] == pid
                and now - cached[2] < _HEALTH_PROJECT_CACHE_MAX_AGE_S
            ):
                active_project = cached[3]
            else:
                try:
                    with session_scope(d.platform.engine) as db:
                        p = db.get(_ProjectModel, pid)
                    if p is not None:
                        active_project = {"id": p.id, "name": p.name, "root": p.root}
                    setattr(d, "_health_project_cache", (gen, pid, time.monotonic(), active_project))
                except Exception:  # noqa: BLE001 — health must never fail
                    pass
        return {
            "status": "ok",
            "version": __version__,
            "instance": d.instance,
            "default_provider": d.platform.config.default_provider,
            "default_model": d.platform.config.default_model,
            "active_project": active_project,
            "providers": _with_grok_sign_in(d._visible_providers()),
            "browser": _browser_health(d),
            "replies": _replies_running(d),
            "background": _background_running(d),
            "excel_open": _excel_open(),
            "word_open": _word_open(),
            "powerpoint_open": _powerpoint_open(),
        }

    @app.get("/system/activity")
    def system_activity() -> dict[str, Any]:
        out = activity_snapshot(d)
        try:
            from ...improve.night_review import catch_up_wanted

            out["idle_wanted"] = catch_up_wanted(d.platform)
        except Exception:  # noqa: BLE001 — the update warning reads this route
            out["idle_wanted"] = False
        return out

    @app.post("/system/idle")
    def system_idle(body: SystemIdleBody) -> dict[str, Any]:
        from ...improve.night_review import catch_up_wanted, note_pc_idle

        seconds = note_pc_idle(d.platform, body.seconds)
        return {"ok": True, "seconds": seconds, "idle_wanted": catch_up_wanted(d.platform)}

    @app.get("/diagnostics/reliability")
    def diagnostics_reliability() -> dict[str, Any]:
        import shutil
        from datetime import timedelta

        from sqlalchemy import func, select

        from ...core.ids import utcnow
        from ...core.models import EventRecord

        out: dict[str, Any] = {}
        try:
            usage = shutil.disk_usage(str(d.platform.config.home))
            out["disk"] = {"free": usage.free, "total": usage.total}
        except Exception:  # noqa: BLE001 — diagnostics must never raise
            out["disk"] = {"free": 0, "total": 0}
        try:
            cutoff = utcnow() - timedelta(hours=24)
            with session_scope(d.platform.engine) as db:
                count = (
                    db.scalar(
                        select(func.count())
                        .select_from(EventRecord)
                        .where(EventRecord.type.in_(("provider.failed", "provider.failover")))
                        .where(EventRecord.created_at >= cutoff)
                    )
                    or 0
                )
            out["recent_provider_failures"] = int(count)
        except Exception:  # noqa: BLE001
            out["recent_provider_failures"] = 0
        return out

    @app.post("/system/incident")
    async def system_incident(body: DesktopIncidentBody) -> dict[str, Any]:
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="That door is for this PC's own app, not for your phone.",
            )
        kind = (
            "".join(
                c for c in (body.kind or "").strip().lower() if c.isalnum() or c in "-_"
            )[:40]
            or "unknown"
        )
        detail = " ".join((body.detail or "").split())[:500]
        await d.platform.event_bus.publish(
            "desktop.incident", {"kind": kind, "detail": detail}
        )
        return {"ok": True, "kind": kind}

    @app.get("/blackboard/{board_id}")
    def blackboard(board_id: str) -> dict[str, Any]:
        from sqlmodel import select as _select

        from ...blackboard.tools import _to_view
        from ...core.db import session_scope as _scope
        from ...core.models import AgentRun as _Run

        store = d.platform.blackboard
        if store is None:
            return {"board_id": board_id, "records": []}
        records = store.list(board_id)
        resolved = board_id
        if not records:
            with _scope(d.platform.engine) as db:
                current = board_id
                for _hop in range(4):
                    runs = list(
                        db.exec(_select(_Run).where(_Run.session_id == current))
                    )
                    parent_run_id = next(
                        (r.parent_id for r in runs if r.parent_id), None
                    )
                    if not parent_run_id:
                        break
                    parent_run = db.get(_Run, parent_run_id)
                    if parent_run is None or not parent_run.session_id:
                        break
                    if parent_run.session_id == current:
                        break
                    current = parent_run.session_id
                if current != board_id:
                    up = store.list(current)
                    if up:
                        records, resolved = up, current
        return {"board_id": resolved, "records": _to_view(records)}

    @app.get("/self-dev")
    def self_dev_status() -> dict[str, Any]:
        from ...core.self_dev import self_dev_status as _status

        return _status(d.platform.config)

    @app.get("/update/check")
    def update_check() -> dict[str, Any]:
        from ...core.self_dev import iron_jarvis_repo_root
        from ...core.updates import update_status

        repo = iron_jarvis_repo_root(d.platform.config)
        if repo is None:
            return {
                "available": False,
                "reason": "not a source checkout (running from an installed package)",
            }
        return update_status(repo)

    @app.get("/update/stable-hold")
    def update_stable_hold_view(version: str = "") -> dict[str, Any]:
        from ...core import update_channel as U

        try:
            return U.hold_view(version)
        except U.HoldRefused as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message)

    @app.post("/update/stable-hold")
    def update_stable_hold(body: dict[str, Any]) -> Any:
        from fastapi.responses import JSONResponse

        from ...core import update_channel as U
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Updates and quitting are done on your PC. Open this on your PC: Updates.",
            )

        try:
            return U.request_hold(
                str((body or {}).get("version") or ""), confirm=(body or {}).get("confirm") is True,
            )
        except U.HoldRefused as exc:
            return JSONResponse(
                status_code=exc.status,
                content={"detail": exc.message, **({"details": exc.details} if exc.details else {})},
            )

    @app.post("/update/apply")
    def update_apply(body: UpdateBody) -> dict[str, Any]:
        from ...core.self_dev import iron_jarvis_repo_root
        from ...core.updates import apply_update
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Updates and quitting are done on your PC. Open this on your PC: Updates.",
            )

        repo = iron_jarvis_repo_root(d.platform.config)
        if repo is None:
            return {
                "ok": False,
                "log": [],
                "restart_required": False,
                "reason": "not a source checkout",
            }
        return apply_update(repo, build_dashboard=body.build_dashboard)

    @app.post("/worktrees/prune")
    def prune_worktrees(all: bool = False) -> dict[str, Any]:
        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Local git worktrees are cleaned up on your PC only. Open this on your PC: Build.",
            )
        return {"pruned": d.orchestrator.prune_orphan_worktrees(include_completed=all)}

    @app.get("/metrics")
    def metrics() -> dict[str, Any]:
        return d.platform.observability.metrics()

    @app.get("/usage")
    def usage(days: int = 30) -> dict[str, Any]:
        from ...eval.usage_view import merged_usage

        return merged_usage(d.platform, days)

    @app.get("/usage/by")
    def usage_by(group: str = "folder", days: int = 30) -> dict[str, Any]:
        from fastapi.responses import JSONResponse

        from ...eval import usage_by as UB

        g = UB.clean_group(group)
        if not g:
            return JSONResponse(
                status_code=400,
                content={"detail": "Pick folder, client, automation or agent."},
            )
        return UB.usage_by(d.platform, g, UB.clamp_days(days))

    @app.post("/shutdown")
    def shutdown_daemon(body: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        import threading as _threading

        from ...phone.context import from_phone

        if from_phone():
            raise HTTPException(
                status_code=403,
                detail="Updates and quitting are done on your PC. Open this on your PC: Updates.",
            )

        if isinstance(body, dict) and body.get("restart") is True:
            d.platform.code_host_keep = True
        _threading.Timer(0.2, _app._graceful_stop).start()
        return {
            "ok": True,
            "detail": (
                "Iron Jarvis is restarting"
                if getattr(d.platform, "code_host_keep", False)
                else "Iron Jarvis is shutting down"
            ),
        }

    _system_schedules.register(app, d)

    @app.websocket("/events")
    async def events(ws: WebSocket) -> None:
        if not _ws_token_ok(ws):
            await ws.close(code=1008)
            return
        await ws.accept()
        it = d.platform.event_bus.subscribe()
        recv_task = asyncio.ensure_future(ws.receive())
        next_task = asyncio.ensure_future(it.__anext__())
        since = (ws.query_params.get("since") or "").strip()
        replay: list = []
        if since:
            hist = list(d.platform.event_bus.history)
            for i, ev in enumerate(hist):
                if ev.id == since:
                    replay = hist[i + 1 :]
                    break
        replayed_ids = {ev.id for ev in replay}

        async def _send_bounded(text: str) -> None:
            await asyncio.wait_for(ws.send_text(text), timeout=_EVENTS_SEND_TIMEOUT_S)

        try:
            for ev in replay:
                await _send_bounded(
                    ev.to_json() if hasattr(ev, "to_json") else json.dumps(ev.to_dict(), default=str)
                )
            while True:
                done, _ = await asyncio.wait(
                    {recv_task, next_task},
                    timeout=_EVENTS_KEEPALIVE_S,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    # P0-10: idle keepalive ping (no ``id`` so replay cursors
                    # stay intact and existing subscribers ignore ``ping``).
                    await _send_bounded(json.dumps({"type": "ping", "ts": round(time.time(), 3)}))
                    continue
                if recv_task in done:
                    try:
                        msg = recv_task.result()
                    except WebSocketDisconnect:
                        break
                    if isinstance(msg, dict) and msg.get("type") == "websocket.disconnect":
                        break
                    raw_text = msg.get("text") if isinstance(msg, dict) else None
                    if isinstance(raw_text, str) and raw_text.strip():
                        try:
                            parsed = json.loads(raw_text)
                        except (TypeError, ValueError):
                            parsed = None
                        if isinstance(parsed, dict) and parsed.get("type") == "ping":
                            await _send_bounded(json.dumps({"type": "pong", "ts": round(time.time(), 3)}))
                    recv_task = asyncio.ensure_future(ws.receive())
                    continue
                if next_task in done:
                    event = next_task.result()
                    if event.id in replayed_ids:
                        replayed_ids.discard(event.id)
                    else:
                        await _send_bounded(
                            event.to_json()
                            if hasattr(event, "to_json")
                            else json.dumps(event.to_dict(), default=str)
                        )
                    next_task = asyncio.ensure_future(it.__anext__())
        except (WebSocketDisconnect, StopAsyncIteration, RuntimeError, TimeoutError, asyncio.TimeoutError):
            pass
        finally:
            for task in (next_task, recv_task):
                if not task.done():
                    task.cancel()
            for task in (next_task, recv_task):
                try:
                    await task
                except BaseException:
                    pass
            try:
                await it.aclose()
            except BaseException:
                pass
            try:
                await asyncio.wait_for(ws.close(), timeout=min(2.0, _EVENTS_SEND_TIMEOUT_S))
            except BaseException:
                pass
