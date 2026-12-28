"""Falsifiable proof tests for Daemon Core optimizations (DC-P0-1..6, DC-P1-1..5, DC-P2-1..3).

Every test here is designed to fail if its corresponding optimization is reverted
or regressed, while preserving all zero-UI-change and contract invariants.
"""

from __future__ import annotations

import asyncio
import enum
import gc
import json
import os
import sqlite3
import sys
import tarfile
import threading
import time
import weakref
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlmodel import SQLModel, select
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from iron_jarvis.comm import base as comm_base
from iron_jarvis.comm.inbound import InboundPoller
from iron_jarvis.comm.notifier import Notifier, schedule_fire
from iron_jarvis.core import db as db_mod
from iron_jarvis.core.events import Event, EventBus, EventType
from iron_jarvis.core.models import LiveDocRecord, Project
from iron_jarvis.daemon import app as app_mod
from iron_jarvis.daemon import auth as auth_mod
from iron_jarvis.daemon.durable_turns import TurnLog
from iron_jarvis.daemon.routes import sessions as sessions_routes
from iron_jarvis.daemon.routes import system as system_routes
from iron_jarvis.daemon.routes import system_activity
from iron_jarvis.fleet import probes as fleet_probes
from iron_jarvis.history import index as history_index
from iron_jarvis.maintenance import create_backup
from iron_jarvis.peers.store import PeerStore
from iron_jarvis.platform import build_platform
from iron_jarvis.reflex.commands import CommandInterpreter
from iron_jarvis.reflex.router import ReflexRouter
from iron_jarvis.scheduling.service import Scheduler
from iron_jarvis.secrets.manager import SecretsManager
from iron_jarvis.sentinels.service import SentinelService
from iron_jarvis.sentinels.watcher import default_scanner, validate_watch_spec
from iron_jarvis.triggers.calendar import (
    ICS_SECRET_KEY,
    CalendarPoller,
    _calendar_http_client,
    _close_calendar_http_client,
)
from iron_jarvis.webhooks.outbound import OutboundWebhooks
from iron_jarvis.workflows.engine import Step, WorkflowDef, WorkflowEngine
from iron_jarvis.workflows.models import WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore
from iron_jarvis.workflows.tools import WorkflowCreateTool, WorkflowListTool


# --------------------------------------------------------------------------- #
# DC-P0-1: Pre-enqueue ContextVar/suppression + pooled HTTP + shutdown drain
# --------------------------------------------------------------------------- #


def test_dc_p0_1_notifier_evaluates_schedule_fire_and_turn_looked_at_before_enqueue(tmp_path, monkeypatch):
    eng = db_mod.make_engine(tmp_path / "n.db")
    db_mod.init_db(eng)
    try:
        notifier = Notifier()
        notifier.engine = eng
        submitted: list[Any] = []
        notifier._channels["desktop"] = SimpleNamespace(name="desktop", send=lambda m, **kw: {"ok": True})
        monkeypatch.setattr(notifier._worker, "submit", lambda fn: submitted.append(fn) or True)

        ev = Event(
            type=EventType.WORKFLOW_COMPLETED,
            payload={"workflow": "daily", "status": "completed", "run_id": "r1"},
        )
        # Inside schedule_fire(), enqueue_event MUST suppress synchronously before submit().
        with schedule_fire("daily"):
            assert notifier.enqueue_event(ev) is False
        assert submitted == []

        # Outside schedule_fire(), it enqueues normally.
        assert notifier.enqueue_event(ev) is True
        assert len(submitted) == 1

        # PROVIDER_FAILED with active looked-at turn MUST suppress before submit().
        import iron_jarvis.comm.notifier as notif_mod

        monkeypatch.setattr(notif_mod, "_turn_being_looked_at", lambda payload: True)
        pf = Event(
            type=EventType.PROVIDER_FAILED,
            payload={"turn_id": "t-1", "provider": "openai", "error": "boom"},
        )
        assert notifier.enqueue_event(pf) is False
        assert len(submitted) == 1
    finally:
        eng.dispose()


def test_dc_p0_1_outbound_webhooks_evaluates_rehearsal_and_local_only_before_enqueue(tmp_path, monkeypatch):
    eng = db_mod.make_engine(tmp_path / "wh.db")
    db_mod.init_db(eng)
    try:
        wh = OutboundWebhooks(eng, lambda url, payload, headers: {"status_code": 200}, allow_internal=True)
        wh.register("hook1", "http://127.0.0.1:9999/hook", [EventType.SESSION_COMPLETED])
        submitted: list[Any] = []
        monkeypatch.setattr(wh._worker, "submit", lambda fn: submitted.append(fn) or True)

        local_ev = Event(
            type=EventType.SESSION_COMPLETED,
            payload={"local_only": True, "session_id": "s1"},
        )
        assert wh.enqueue_event(local_ev) is False
        assert submitted == []

        normal_ev = Event(
            type=EventType.SESSION_COMPLETED,
            payload={"session_id": "s2"},
        )
        assert wh.enqueue_event(normal_ev) is True
        assert len(submitted) == 1
    finally:
        wh.close()
        eng.dispose()


def test_dc_p0_1_pooled_http_clients_reused_and_platform_webhook_client_closed(tmp_path):
    try:
        c1 = comm_base._comm_http_client()
        c2 = comm_base._comm_http_client()
        assert c1 is c2 and not c1.is_closed

        p1 = fleet_probes._probe_http_client()
        p2 = fleet_probes._probe_http_client()
        assert p1 is p2 and not p1.is_closed

        k1 = _calendar_http_client()
        k2 = _calendar_http_client()
        assert k1 is k2 and not k1.is_closed
    finally:
        comm_base._close_comm_http_client()
        fleet_probes._close_probe_http_client()
        _close_calendar_http_client()

    platform = build_platform(str(tmp_path / "home"))
    try:
        # Lazy creation: no eager httpx.Client allocated at boot when no webhook fires.
        assert platform.outbound_webhooks._owned_http is None
        owned = platform.outbound_webhooks._ensure_http()
        assert owned is not None and not owned.is_closed
        assert platform.outbound_webhooks._ensure_http() is owned
        assert platform.outbound_webhooks._owned_http is owned
        platform.outbound_webhooks.close()
        assert owned.is_closed
        assert platform.outbound_webhooks._owned_http is None
    finally:
        platform.event_bus.close(1.0)
        platform.engine.dispose()


def test_dc_p0_1_lifespan_shutdown_drains_event_bus_before_checkpoint(tmp_path, monkeypatch):
    order: list[str] = []
    app = app_mod.create_app(str(tmp_path / "home"))
    platform = app.state.platform
    real_bus_close = platform.event_bus.close
    real_opt = app_mod._optimize_sqlite
    real_ckpt = app_mod._checkpoint_wal

    def _spy_bus_close(timeout: float = 5.0):
        order.append("event_bus.close")
        return real_bus_close(timeout)

    def _spy_opt(engine):
        order.append("optimize")
        return real_opt(engine)

    def _spy_ckpt(engine):
        order.append("checkpoint")
        return real_ckpt(engine)

    monkeypatch.setattr(platform.event_bus, "close", _spy_bus_close)
    monkeypatch.setattr(app_mod, "_optimize_sqlite", _spy_opt)
    monkeypatch.setattr(app_mod, "_checkpoint_wal", _spy_ckpt)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert order == ["event_bus.close", "optimize", "checkpoint"]


# --------------------------------------------------------------------------- #
# DC-P0-2: Pure ASGI TokenAuthMiddleware & ErrorEnvelopeMiddleware
# --------------------------------------------------------------------------- #


def test_dc_p0_2_pure_asgi_middlewares_and_non_http_passthrough(monkeypatch):
    assert not issubclass(auth_mod.TokenAuthMiddleware, BaseHTTPMiddleware)
    assert not issubclass(auth_mod.ErrorEnvelopeMiddleware, BaseHTTPMiddleware)

    seen_scopes: list[str] = []

    async def inner(scope, receive, send):
        seen_scopes.append(scope["type"])

    monkeypatch.setenv("IRONJARVIS_TOKEN", "tok-local-1")
    wrapped = auth_mod.TokenAuthMiddleware(auth_mod.ErrorEnvelopeMiddleware(inner))

    async def _run():
        for kind in ("websocket", "lifespan"):
            await wrapped({"type": kind, "path": "/events"}, None, None)

    asyncio.run(_run())
    assert seen_scopes == ["websocket", "lifespan"]


@pytest.mark.asyncio
async def test_dc_p0_2_error_envelope_does_not_double_start_mid_stream():
    sent: list[dict[str, Any]] = []

    async def streaming_boom(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"part1", "more_body": True})
        raise RuntimeError("mid-stream failure")

    mw = auth_mod.ErrorEnvelopeMiddleware(streaming_boom)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/stream",
        "headers": [],
        "query_string": b"",
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    with pytest.raises(RuntimeError, match="mid-stream failure"):
        await mw(scope, receive, send)

    starts = [m for m in sent if m.get("type") == "http.response.start"]
    assert len(starts) == 1, f"expected single http.response.start, got {starts}"


@pytest.mark.asyncio
async def test_dc_p0_2_token_auth_dispatch_shim_and_backgrounds_import_guard(monkeypatch):
    # /health exempt check must not import daemon.routes.backgrounds
    monkeypatch.delitem(sys.modules, "iron_jarvis.daemon.routes.backgrounds", raising=False)
    assert auth_mod._is_exempt("/health") is True
    assert "iron_jarvis.daemon.routes.backgrounds" not in sys.modules

    app = FastAPI()

    @app.get("/ping")
    async def ping():
        return {"ok": True}

    monkeypatch.setenv("IRONJARVIS_TOKEN", "local-test-pass")
    mw = auth_mod.TokenAuthMiddleware(app)
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/ping",
        "headers": [],
        "query_string": b"",
    }

    async def _call_next(_req):
        from starlette.responses import JSONResponse

        return JSONResponse({"ok": True})

    denied = await mw.dispatch(Request(scope), _call_next)
    assert denied.status_code == 401

    ok_scope = {**scope, "headers": [(b"authorization", b"Bearer local-test-pass")]}
    allowed = await mw.dispatch(Request(ok_scope), _call_next)
    assert allowed.status_code == 200


# --------------------------------------------------------------------------- #
# DC-P0-3: Workflow runs slim SQL projection, new indexes, daily turn pruning
# --------------------------------------------------------------------------- #


def test_dc_p0_3_workflow_runs_slim_omits_json_blobs_in_sql(tmp_path):
    app = app_mod.create_app(str(tmp_path / "home"))
    engine = app.state.platform.engine
    with db_mod.session_scope(engine) as db:
        db.add(
            WorkflowRunRecord(
                id="run_slim_1",
                workflow_name="daily-brief",
                status="completed",
                steps_json=json.dumps([{"name": "s1", "kind": "tool", "tool": "x"}]),
                outputs_json=json.dumps({"s1": {"status": "completed", "summary": "x" * 2048}}),
                session_ids_json=json.dumps(["sess_1"]),
            )
        )
        db.commit()

    sqls: list[str] = []

    def _capture(_conn, _cur, stmt, _params, _ctx, _many):
        if "workflowrunrecord" in stmt.lower():
            sqls.append(stmt.lower())

    sa_event.listen(engine, "before_cursor_execute", _capture)
    try:
        with TestClient(app) as client:
            sqls.clear()
            r_slim = client.get("/workflows/runs?slim=true")
            assert r_slim.status_code == 200
            slim_sqls = list(sqls)
            slim_items = r_slim.json().get("runs", r_slim.json()) if isinstance(r_slim.json(), dict) else r_slim.json()
            slim_row = next(x for x in slim_items if x["id"] == "run_slim_1")

            r_full = client.get("/workflows/runs")
            assert r_full.status_code == 200
            full_items = r_full.json().get("runs", r_full.json()) if isinstance(r_full.json(), dict) else r_full.json()
            full_row = next(x for x in full_items if x["id"] == "run_slim_1")
    finally:
        sa_event.remove(engine, "before_cursor_execute", _capture)

    route_slim_sqls = [s for s in slim_sqls if "order by workflowrunrecord.started_at" in s]
    assert route_slim_sqls, f"expected route SELECT against workflowrunrecord, saw: {slim_sqls}"
    assert not any("steps_json" in s or "outputs_json" in s for s in route_slim_sqls), route_slim_sqls
    assert "steps_json" not in slim_row and "outputs_json" not in slim_row
    assert "steps_json" in full_row and "outputs_json" in full_row
    for k, v in slim_row.items():
        assert full_row[k] == v, f"mismatch on key {k}: {v!r} vs {full_row[k]!r}"


def test_dc_p0_3_hot_and_partial_indexes_exist_and_keep_interrupted_plan(tmp_path):
    eng = db_mod.make_engine(tmp_path / "idx.db")
    db_mod.init_db(eng)
    try:
        with eng.connect() as conn:
            idx_names = {
                row[0]
                for row in conn.exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type='index'"
                ).fetchall()
            }
            expected = {
                "ix_workflowrunrecord_status_started",
                "ix_chatturnrecord_status_updated",
                "ix_toolinvocation_tool_created",
                "ix_session_project_created",
                "ix_session_origin_created",
                "ix_agentrun_parent_id_not_null",
                "ix_session_live_status",
            }
            assert expected.issubset(idx_names), expected - idx_names

            # Ensure ix_session_live_status does NOT hijack FAILED interrupted query!
            plan_failed = " ".join(
                str(r)
                for r in conn.exec_driver_sql(
                    "EXPLAIN QUERY PLAN SELECT * FROM session "
                    "WHERE status = 'FAILED' AND interrupted_at IS NOT NULL "
                    "ORDER BY interrupted_at DESC"
                ).fetchall()
            )
            assert "ix_session_interrupted_at" in plan_failed, plan_failed

            plan_parent = " ".join(
                str(r)
                for r in conn.exec_driver_sql(
                    "EXPLAIN QUERY PLAN SELECT * FROM agentrun "
                    "WHERE parent_id = 'parent_1' ORDER BY created_at"
                ).fetchall()
            )
            assert "ix_agentrun_parent_id_not_null" in plan_parent, plan_parent
    finally:
        eng.dispose()


@pytest.mark.asyncio
async def test_dc_p0_3_event_prune_loop_drops_old_chat_turn_records(tmp_path, monkeypatch):
    eng = db_mod.make_engine(tmp_path / "prune.db")
    db_mod.init_db(eng)
    calls: list[int] = []

    import iron_jarvis.daemon.durable_turns as dt_mod

    def _spy_drop(engine):
        calls.append(threading.get_ident())
        return 0

    monkeypatch.setattr(dt_mod, "drop_old_records", _spy_drop)
    monkeypatch.setattr(db_mod, "prune_events", lambda engine, days: 0)
    platform = SimpleNamespace(
        engine=eng,
        config=SimpleNamespace(event_retention_days=0, home=tmp_path),
    )
    loop_tid = threading.get_ident()
    task = asyncio.create_task(app_mod._event_prune_loop(platform, interval_s=0))
    try:
        deadline = time.monotonic() + 5.0
        while not calls and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        eng.dispose()

    assert calls, "_event_prune_loop did not call drop_old_records"
    assert loop_tid not in calls, "drop_old_records ran on the event loop thread!"


# --------------------------------------------------------------------------- #
# DC-P0-4: PRAGMA order, cache_size=-8000, :memory: skip, win32 mmap off, optimize
# --------------------------------------------------------------------------- #


def test_dc_p0_4_sqlite_pragmas_order_cache_size_memory_and_lock_resilience(tmp_path):
    db_path = tmp_path / "pragmas.db"
    eng = db_mod.make_engine(db_path)
    try:
        with eng.connect() as conn:
            cache_size = conn.exec_driver_sql("PRAGMA cache_size").scalar()
            busy_timeout = conn.exec_driver_sql("PRAGMA busy_timeout").scalar()
            temp_store = conn.exec_driver_sql("PRAGMA temp_store").scalar()
            mmap_size = conn.exec_driver_sql("PRAGMA mmap_size").scalar()
            journal_mode = conn.exec_driver_sql("PRAGMA journal_mode").scalar()
            assert cache_size == -8000
            assert busy_timeout == 30000
            assert temp_store == 2  # MEMORY
            assert str(journal_mode).lower() == "wal"
            if sys.platform == "win32":
                assert mmap_size == 0

        # Source ordering proof: busy_timeout MUST execute before journal_mode=WAL.
        src = Path(db_mod.__file__).read_text(encoding="utf-8").replace("\r\n", "\n")
        fn = src[src.index("def _set_sqlite_pragmas"):src.index("return engine", src.index("def _set_sqlite_pragmas"))]
        assert fn.index('cur.execute(f"PRAGMA busy_timeout=') < fn.index('cur.execute("PRAGMA journal_mode=WAL")')
        assert 'sys.platform != "win32"' in fn

        # Real lock resilience: on a fresh DELETE-mode (not yet WAL) DB, hold
        # an exclusive write lock briefly on another thread while a brand-new
        # engine connects and switches to WAL. If PRAGMA journal_mode=WAL ran
        # before PRAGMA busy_timeout, connect() would fail immediately with
        # OperationalError: database is locked; with busy_timeout first, it
        # waits for the commit and reads the newly committed row (val == 1).
        fresh_db = tmp_path / "lock_resilience.db"
        lock_acquired = threading.Event()
        release_gate = threading.Event()

        def _hold_and_release():
            conn_b = sqlite3.connect(str(fresh_db), isolation_level=None)
            try:
                conn_b.execute("CREATE TABLE t_lock (x INT)")
                conn_b.execute("BEGIN EXCLUSIVE")
                conn_b.execute("INSERT INTO t_lock VALUES (1)")
                lock_acquired.set()
                release_gate.wait(timeout=0.05)
                conn_b.execute("COMMIT")
            finally:
                conn_b.close()

        t = threading.Thread(target=_hold_and_release)
        t.start()
        assert lock_acquired.wait(timeout=5.0)
        eng2 = db_mod.make_engine(fresh_db)
        try:
            with eng2.connect() as conn2:
                val = conn2.exec_driver_sql("SELECT COUNT(*) FROM t_lock").scalar()
                assert val == 1
        finally:
            t.join(timeout=5.0)
            eng2.dispose()
    finally:
        eng.dispose()

    # In-memory DB skips WAL and cache_size=-8000 override.
    mem = db_mod.make_engine(":memory:")
    try:
        with mem.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA cache_size").scalar() != -8000
            assert str(conn.exec_driver_sql("PRAGMA journal_mode").scalar()).lower() == "memory"
    finally:
        mem.dispose()


def test_dc_p0_4_optimize_sqlite_runs_pragma_and_skips_memory():
    seen: list[str] = []

    class _Conn:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def exec_driver_sql(self, sql, *args, **kw):
            seen.append(sql)

    class _Engine:
        url = SimpleNamespace(database="opt.db")

        def connect(self, *a, **kw):
            return _Conn()

    app_mod._optimize_sqlite(_Engine())
    assert seen == ["PRAGMA busy_timeout=1000", "PRAGMA optimize"]

    seen.clear()
    mem_eng = SimpleNamespace(url=SimpleNamespace(database=":memory:"))
    app_mod._optimize_sqlite(mem_eng)
    assert seen == []


# --------------------------------------------------------------------------- #
# DC-P0-5: Pruned os.walk backup + NTFS junction / symlink safety
# --------------------------------------------------------------------------- #


def test_dc_p0_5_create_backup_prunes_excluded_trees_and_junctions(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "ironjarvis.db").write_bytes(b"sqlite-data")
    (home / "terminals.json").write_text(
        json.dumps([{"id": "t1", "title": "sh", "scrollback_b64": "c2VjcmV0"}]),
        encoding="utf-8",
    )

    # Heavy excluded trees that MUST be pruned without descending.
    for rel in (
        "mcp-packages/node_modules/heavy/index.js",
        "artifacts/vid/big.mp4",
        "workspaces/code-index/deep/chunk.bin",
        "workspaces/session_abc/.git/objects/ab/1234",
        "workspaces/session_abc/keep.txt",
        "junction_dir/secret.txt",
    ):
        p = home / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")

    import iron_jarvis.maintenance as maint_mod

    real_is_lj = maint_mod._is_link_or_junction
    monkeypatch.setattr(
        maint_mod,
        "_is_link_or_junction",
        lambda path: Path(path).name == "junction_dir" or real_is_lj(path),
    )

    visited_dirs: list[str] = []
    real_walk = os.walk

    def _spy_walk(top, *args, **kwargs):
        for dirpath, dirnames, filenames in real_walk(top, *args, **kwargs):
            visited_dirs.append(Path(dirpath).as_posix())
            yield dirpath, dirnames, filenames

    monkeypatch.setattr(os, "walk", _spy_walk)

    # Also verify a symlink inside workspaces/session_abc pointing into an
    # excluded directory (artifacts/vid/big.mp4) is skipped by create_backup.
    escape_link = home / "workspaces" / "session_abc" / "escape_to_artifact.bin"
    real_is_symlink = Path.is_symlink
    real_resolve = Path.resolve
    escape_link.write_text("placeholder", encoding="utf-8")
    monkeypatch.setattr(
        Path,
        "is_symlink",
        lambda self: self.name == "escape_to_artifact.bin" or real_is_symlink(self),
    )
    monkeypatch.setattr(
        Path,
        "resolve",
        lambda self, strict=False: (
            real_resolve(home / "artifacts" / "vid" / "big.mp4", strict=False)
            if self.name == "escape_to_artifact.bin"
            else real_resolve(self, strict=strict)
        ),
    )

    out_arc = home / "self_backup.tar.gz"
    written_path, count = create_backup(home, out_arc)
    assert written_path == out_arc and out_arc.is_file() and count >= 3

    # Must NEVER have descended into excluded trees or junction_dir!
    assert not any("node_modules" in d for d in visited_dirs), visited_dirs
    assert not any("/artifacts" in d for d in visited_dirs), visited_dirs
    assert not any("code-index" in d for d in visited_dirs), visited_dirs
    assert not any("/.git" in d for d in visited_dirs), visited_dirs
    assert not any("junction_dir" in d for d in visited_dirs), visited_dirs

    with tarfile.open(out_arc, "r:gz") as tf:
        names = {n.replace("\\", "/") for n in tf.getnames()}
    assert "home/ironjarvis.db" in names
    assert "home/workspaces/session_abc/keep.txt" in names
    assert "home/terminals.json" in names
    assert "home/self_backup.tar.gz" not in names
    assert "home/workspaces/session_abc/escape_to_artifact.bin" not in names
    assert not any("junction_dir" in n or ".git" in n or "node_modules" in n for n in names)


# --------------------------------------------------------------------------- #
# DC-P0-6: Event-loop offload proofs + AT-MOST-ONCE inbound contract
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dc_p0_6_inbound_poller_offloads_db_and_preserves_at_most_once(tmp_path, monkeypatch):
    eng = db_mod.make_engine(tmp_path / "inb.db")
    db_mod.init_db(eng)
    try:
        loop_tid = threading.get_ident()
        tids: list[tuple[str, int]] = []
        order: list[str] = []

        msg = comm_base.InboundMessage(
            sender_id="u1",
            text="hello",
            update_id=42,
            reply_to="u1",
        )

        class _Chan:
            name = "telegram"
            supports_inbound = True
            config = {"inbound_enabled": True, "allowed_senders": ["u1"]}

            def inbound_enabled(self):
                return True

            def has_credentials(self):
                return True

            def is_authorized(self, sender_id):
                return sender_id == "u1"

            def poll(self, offset=0, timeout=0):
                return ([msg], 42) if offset == 0 else ([], offset)

        notifier = Notifier()
        notifier._channels["telegram"] = _Chan()

        poller = InboundPoller(notifier, SimpleNamespace(), eng)

        async def _handle(name, chan, m):
            order.append("handle")
            return {"channel": name, "status": "ok"}

        monkeypatch.setattr(poller, "_handle", _handle)
        real_set = poller._set_offset
        real_clear = poller._clear_inflight

        def _spy_set(name, offset, inflight=None):
            tids.append(("set_offset", threading.get_ident()))
            order.append("set_offset")
            return real_set(name, offset, inflight=inflight)

        def _spy_clear(name):
            tids.append(("clear_inflight", threading.get_ident()))
            order.append("clear_inflight")
            return real_clear(name)

        monkeypatch.setattr(poller, "_set_offset", _spy_set)
        monkeypatch.setattr(poller, "_clear_inflight", _spy_clear)

        results = await poller.poll_once()
        assert len(results) == 1 and results[0]["status"] == "ok"
        assert order == ["set_offset", "handle", "clear_inflight"]
        assert all(tid != loop_tid for _, tid in tids), tids

        # AT-MOST-ONCE cancellation contract: CancelledError during _handle MUST
        # NOT call _clear_inflight (leaving inflight marker intact on disk).
        order.clear()
        msg2 = comm_base.InboundMessage(
            sender_id="u1",
            text="hello2",
            update_id=43,
            reply_to="u1",
        )

        class _Chan2(_Chan):
            def poll(self, offset=0, timeout=0):
                return ([msg2], 43)

        notifier._channels["telegram"] = _Chan2()

        async def _cancel_handle(name, chan, m):
            order.append("handle_cancel")
            raise asyncio.CancelledError

        monkeypatch.setattr(poller, "_handle", _cancel_handle)
        with pytest.raises(asyncio.CancelledError):
            await poller.poll_once()
        assert order == ["set_offset", "handle_cancel"]
    finally:
        eng.dispose()


@pytest.mark.asyncio
async def test_dc_p0_6_scheduler_reflex_commands_workflow_tools_and_livedoc_offload(tmp_path, monkeypatch):
    eng = db_mod.make_engine(tmp_path / "offload.db")
    db_mod.init_db(eng)
    loop_tid = threading.get_ident()
    try:
        # 1) Scheduler.run_now offloads get()
        sched = Scheduler(eng, run_callback=lambda task: None)
        get_tids: list[int] = []
        real_get = sched.get

        def _spy_sched_get(name):
            get_tids.append(threading.get_ident())
            return real_get(name)

        monkeypatch.setattr(sched, "get", _spy_sched_get)
        with pytest.raises(ValueError, match="missing"):
            await sched.run_now("missing")
        assert get_tids and loop_tid not in get_tids

        # 2) CommandInterpreter._cmd_status runs SQL aggregate off-loop (no full WorkflowRunRecord hydration)
        with db_mod.session_scope(eng) as db:
            db.add(WorkflowRunRecord(id="w1", workflow_name="wf", status="running"))
            db.add(WorkflowRunRecord(id="w2", workflow_name="wf", status="completed"))
            db.commit()

        sqls: list[str] = []

        def _cap(_conn, _cur, stmt, _p, _c, _m):
            if "workflowrunrecord" in stmt.lower():
                sqls.append(stmt.lower())

        sa_event.listen(eng, "before_cursor_execute", _cap)
        try:
            orch_stub = SimpleNamespace(list_sessions=lambda limit=50: [])
            router = ReflexRouter(SimpleNamespace(engine=eng), orch_stub)
            platform_stub = SimpleNamespace(
                engine=eng,
                orchestrator=orch_stub,
                scheduler=SimpleNamespace(list=lambda: []),
                notifier=SimpleNamespace(channels=lambda: []),
                config=SimpleNamespace(
                    default_provider="mock",
                    default_model="mock",
                    active_project_id=None,
                ),
            )
            cmd = CommandInterpreter(platform_stub, orch_stub, router)
            reply = await cmd.interpret("/status")
            assert reply is not None and "1 live, 2 total" in reply
            assert sqls and all("count(" in s for s in sqls), sqls
            assert not any("outputs_json" in s or "steps_json" in s for s in sqls), sqls
        finally:
            sa_event.remove(eng, "before_cursor_execute", _cap)

        # 3) ReflexRouter.on_webhook offloads rule lookup
        rule_tids: list[int] = []
        real_match_wh = router.store.matching_webhook

        def _spy_match_wh(slug):
            rule_tids.append(threading.get_ident())
            return real_match_wh(slug)

        monkeypatch.setattr(router.store, "matching_webhook", _spy_match_wh)
        await router.on_webhook("slug-none", {})
        assert rule_tids and loop_tid not in rule_tids

        # 4) WorkflowListTool & WorkflowCreateTool run store calls off-loop
        from iron_jarvis.tools.base import ToolContext

        ctx = ToolContext(
            session_id="sess_tool",
            agent_run_id="run_tool",
            workspace=tmp_path,
            config=platform_stub.config,
            event_bus=EventBus(),
            engine=eng,
        )
        tool_tids: list[int] = []
        real_list = WorkflowStore.list

        def _spy_wf_list(self):
            tool_tids.append(threading.get_ident())
            return real_list(self)

        monkeypatch.setattr(WorkflowStore, "list", _spy_wf_list)
        wlist = WorkflowListTool(SimpleNamespace(engine=eng))
        res = await wlist.execute({}, ctx)
        assert res.ok
        assert tool_tids and loop_tid not in tool_tids

        save_tids: list[int] = []
        real_save = WorkflowStore.save

        def _spy_wf_save(self, *args, **kwargs):
            save_tids.append(threading.get_ident())
            return real_save(self, *args, **kwargs)

        monkeypatch.setattr(WorkflowStore, "save", _spy_wf_save)
        wcreate = WorkflowCreateTool(SimpleNamespace(engine=eng))
        res_c = await wcreate.execute(
            {
                "name": "offload-test-wf",
                "steps": [{"name": "step1", "kind": "notify", "message": "hi"}],
            },
            ctx,
        )
        assert res_c.ok
        assert save_tids and loop_tid not in save_tids
    finally:
        eng.dispose()


def test_dc_p0_6_run_schedule_route_uses_scheduler_get_not_list(tmp_path, monkeypatch):
    app = app_mod.create_app(str(tmp_path / "home"))
    platform = app.state.platform
    get_calls: list[str] = []
    list_calls: list[bool] = []
    real_get = platform.scheduler.get
    real_list = platform.scheduler.list

    def _spy_get(name):
        get_calls.append(name)
        return real_get(name)

    def _spy_list():
        list_calls.append(True)
        return real_list()

    monkeypatch.setattr(platform.scheduler, "get", _spy_get)
    monkeypatch.setattr(platform.scheduler, "list", _spy_list)
    with TestClient(app) as client:
        platform.scheduler.add_task(
            "ping_sched",
            interval_seconds=3600,
            kind="event",
            payload={"event_type": "custom.ping", "payload": {}},
        )
        list_calls.clear()
        get_calls.clear()
        r = client.post("/schedules/ping_sched/run")
        assert r.status_code == 200
    assert get_calls and all(name == "ping_sched" for name in get_calls)
    assert list_calls == []


# --------------------------------------------------------------------------- #
# DC-P1-1: Calendar conditional GET (ETag / 304) + honest sanitized failure
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dc_p1_1_calendar_etag_304_still_fires_and_checked_poll_sanitizes_secret(tmp_path, monkeypatch):
    import httpx
    import iron_jarvis.triggers.calendar as cal_mod

    eng = db_mod.make_engine(tmp_path / "cal.db")
    db_mod.init_db(eng)
    try:
        base_now = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
        now_box = [base_now]

        # Event starts at 10:30 UTC (outside 15-min lead at 10:00, inside lead at 10:20!)
        ics_body = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:mtg-304-test\r\n"
            "SUMMARY:Design Sync\r\n"
            "DTSTART:20260501T103000Z\r\n"
            "DTEND:20260501T110000Z\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        # Mixed-case host + explicit :443 port (httpx normalizes URLs, so naive
        # exact-string replace would leak the secret path verbatim).
        secret_url = "https://Calendar.Example.Test:443/private-cal-feed-opaque-99/basic.ics"
        fetch_calls: list[dict[str, Any]] = []
        fired: list[tuple[str, dict[str, Any]]] = []
        loop_tid = threading.get_ident()
        fetch_tids: list[int] = []
        fail_mode = [False]
        empty_200_mode = [False]

        def _handler(request: httpx.Request) -> httpx.Response:
            fetch_tids.append(threading.get_ident())
            inm = request.headers.get("if-none-match", "")
            fetch_calls.append({"url": str(request.url), "etag": inm})
            if fail_mode[0]:
                raise httpx.ConnectError(f"GET {request.url} failed with 503")
            if empty_200_mode[0]:
                return httpx.Response(200, content=b"", headers={"ETag": '"etag-empty"'})
            if inm == '"etag-v1"':
                return httpx.Response(304, headers={"ETag": '"etag-v1"'})
            return httpx.Response(
                200,
                content=ics_body.encode("utf-8"),
                headers={
                    "ETag": '"etag-v1"',
                    "Last-Modified": "Fri, 01 May 2026 09:55:00 GMT",
                },
            )

        mock_client = httpx.Client(transport=httpx.MockTransport(_handler))
        monkeypatch.setattr(cal_mod, "_calendar_http_client", lambda: mock_client)
        import socket

        real_gai = socket.getaddrinfo
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda host, port, *a, **kw: (
                [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]
                if str(host).lower() == "calendar.example.test"
                else real_gai(host, port, *a, **kw)
            ),
        )

        async def _on_calendar(*, title="", start="", description=""):
            fired.append(("calendar", {"title": title, "start": start, "description": description}))
            return [{"ok": True}]

        platform_cal = SimpleNamespace(
            config=SimpleNamespace(calendar_trigger_enabled=True, calendar_lead_minutes=15),
            secrets=SimpleNamespace(get=lambda k: secret_url if k == ICS_SECRET_KEY else None),
        )
        reflex_cal = SimpleNamespace(on_calendar=_on_calendar)
        poller = CalendarPoller(
            platform_cal,
            reflex_cal,
            eng,
            clock=lambda: now_box[0],
        )

        try:
            # Pass 1 (10:00): downloads + parses + caches events, nothing due yet.
            res1 = await poller._poll_once_checked()
            assert res1 == []
            assert len(fetch_calls) == 1 and fetch_calls[0]["etag"] == ""
            assert loop_tid not in fetch_tids

            # Pass 2 (10:20): sends If-None-Match -> receives 304 -> reuses cached
            # parsed events -> FIRES the 10:30 meeting!
            now_box[0] = base_now + timedelta(minutes=20)
            res2 = await poller._poll_once_checked()
            assert len(res2) == 1
            assert fetch_calls[1]["etag"] == '"etag-v1"'
            assert len(fired) == 1 and fired[0][1]["title"] == "Design Sync"

            # Empty 200 OK MUST overwrite cached events (never leave stale cache).
            empty_200_mode[0] = True
            assert await poller._poll_once_checked() == []
            assert poller._cached_events == []
            assert poller._etag == '"etag-empty"'
            empty_200_mode[0] = False

            # Checked poll raises sanitized RuntimeError (NEVER leaks normalized
            # host or secret path even with mixed-case + :443), while poll_once()
            # remains never-raising.
            fail_mode[0] = True
            with pytest.raises(RuntimeError) as excinfo:
                await poller._poll_once_checked()
            err_msg = str(excinfo.value)
            assert "private-cal-feed-opaque-99" not in err_msg, err_msg
            assert "calendar.example.test" not in err_msg.lower(), err_msg
            assert await poller.poll_once() == []

            # Enabled injected http_get returning 0 due events MUST still run _prune().
            prune_calls = [0]
            injected = CalendarPoller(
                platform_cal,
                reflex_cal,
                eng,
                http_get=lambda _u: "",
                clock=lambda: now_box[0],
            )
            monkeypatch.setattr(injected, "_prune", lambda: prune_calls.__setitem__(0, prune_calls[0] + 1))
            assert await injected._poll_once_checked() == []
            assert prune_calls[0] == 1

            # Verify _calendar_loop in daemon/app.py wires _poll_once_checked.
            app_src = Path(app_mod.__file__).read_text(encoding="utf-8").replace("\r\n", "\n")
            assert "_poll_once_checked" in app_src
        finally:
            mock_client.close()
    finally:
        eng.dispose()


# --------------------------------------------------------------------------- #
# DC-P1-2: history/index.py scoped eviction & O(1) find_session
# --------------------------------------------------------------------------- #


def test_dc_p1_2_history_scoped_eviction_and_fast_find_session(tmp_path, monkeypatch):
    claude_dir = tmp_path / "claude"
    codex_dir = tmp_path / "codex"
    claude_dir.mkdir()
    codex_dir.mkdir()

    # Create 4 claude transcripts and 1 codex transcript with distinct mtimes
    claude_files = []
    for i in range(4):
        p = claude_dir / f"sid_c_{i}.jsonl"
        p.write_text(json.dumps({"role": "user", "content": f"hello {i}"}) + "\n", encoding="utf-8")
        os.utime(p, (1_700_000_000 + i * 10, 1_700_000_000 + i * 10))
        claude_files.append(p)
    codex_file = codex_dir / "sid_x_0.jsonl"
    codex_file.write_text(json.dumps({"role": "user", "content": "codex hi"}) + "\n", encoding="utf-8")

    summarize_calls: list[str] = []

    class _FakeHarness:
        def __init__(self, name, files):
            self.HARNESS = name
            self._files = files

        def discover(self):
            return list(self._files)

        def id_from_path(self, path: Path) -> str:
            return path.stem

    def _fake_summarize(harness, path):
        summarize_calls.append(Path(path).name)
        return {
            "id": Path(path).stem,
            "harness": harness,
            "file": str(path),
            "started": "2026-05-01T00:00:00Z",
            "ended": "2026-05-01T00:00:00Z",
            "title": Path(path).stem,
            "cwd": str(tmp_path),
            "messages": 1,
            "size": Path(path).stat().st_size,
        }

    def _clear_history_caches():
        with history_index._cache_lock:
            history_index._cache.clear()
            history_index._count_cache.clear()
            history_index._path_harness.clear()
            history_index._id_paths.clear()
        history_index._listing.clear()

    _clear_history_caches()
    monkeypatch.setattr(
        history_index,
        "HARNESSES",
        {
            "claude-code": _FakeHarness("claude-code", claude_files),
            "codex": _FakeHarness("codex", [codex_file]),
        },
    )
    monkeypatch.setattr(history_index, "summarize", _fake_summarize)

    # Prime cache with both harnesses.
    all_sessions = history_index.list_sessions(limit=50)
    assert len(all_sessions) == 5
    # Register codex path in _cache/_path_harness to verify scoped eviction ignores it.
    with history_index._cache_lock:
        history_index._cache[str(codex_file)] = (("k",), {"id": "sid_x_0"})
        history_index._path_harness[str(codex_file)] = "codex"

    # Scoped eviction: listing ONLY "claude-code" must NOT stat/evict "codex"!
    codex_stat_hits: list[str] = []
    real_exists = os.path.exists

    def _spy_exists(path):
        if "sid_x_0" in str(path):
            codex_stat_hits.append(str(path))
        return real_exists(path)

    monkeypatch.setattr(os.path, "exists", _spy_exists)
    history_index.list_sessions(harness="claude-code", limit=2)
    assert codex_stat_hits == [], f"eviction touched unrelated codex cache: {codex_stat_hits}"

    # Fast find_session: even after cache cleared + tight limit=1 scan,
    # find_session('claude-code', 'sid_c_0') only summarizes sid_c_0 (NOT all 4 files!).
    _clear_history_caches()
    summarize_calls.clear()
    history_index.list_sessions(harness="claude-code", limit=1)
    summarize_calls.clear()
    found = history_index.find_session("claude-code", "sid_c_0")
    assert found is not None and found["id"] == "sid_c_0"
    assert summarize_calls == ["sid_c_0.jsonl"], summarize_calls

    # Path-traversal session_id must be rejected safely.
    assert history_index.find_session("claude-code", "../codex/sid_x_0") is None


# --------------------------------------------------------------------------- #
# DC-P1-3: Fast _etagged_json, /sessions/teams ETag, /health cache, system_map
# --------------------------------------------------------------------------- #


def test_dc_p1_3_etagged_json_fidelity_and_teams_etag_and_health_cache_and_system_map(tmp_path, monkeypatch):
    class _Mode(enum.Enum):
        FAST = "fast"

    sample = {
        "dt": datetime(2026, 5, 1, 12, 30, 0, tzinfo=timezone.utc),
        "d": date(2026, 5, 1),
        "mode": _Mode.FAST,
        "path": Path("/tmp/demo"),
        "nested": [{"n": 1, "ok": True}],
    }
    expected_bytes = json.dumps(
        jsonable_encoder(sample), ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf-8")

    # Ensure _etagged_json matches jsonable_encoder byte-for-byte without calling it.
    monkeypatch.setattr(
        sessions_routes,
        "jsonable_encoder",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("jsonable_encoder should not be called")),
    )
    req = Request({"type": "http", "method": "GET", "path": "/x", "headers": [], "query_string": b""})
    resp = sessions_routes._etagged_json(sample, req)
    assert resp.status_code == 200
    assert resp.body == expected_bytes
    assert resp.headers["etag"].startswith('W/"')

    req_304 = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/x",
            "headers": [(b"if-none-match", resp.headers["etag"].encode("ascii"))],
            "query_string": b"",
        }
    )
    resp_304 = sessions_routes._etagged_json(sample, req_304)
    assert resp_304.status_code == 304

    # Live app checks: /sessions/teams ETag, /health query caching + invalidation, /system/map query count
    app = app_mod.create_app(str(tmp_path / "home"))
    engine = app.state.platform.engine
    sqls: list[str] = []

    def _cap(_conn, _cur, stmt, _p, _c, _m):
        sqls.append(stmt.lower())

    with TestClient(app) as client:
        # 1) /sessions/teams returns weak ETag & honors If-None-Match -> 304
        r_teams = client.get("/sessions/teams")
        assert r_teams.status_code == 200
        etag = r_teams.headers.get("etag", "")
        assert etag.startswith('W/"')
        r_teams_304 = client.get("/sessions/teams", headers={"If-None-Match": etag})
        assert r_teams_304.status_code == 304

        # 2) /health caches active_project + browser.paired() across polls and invalidates on ORM change
        with db_mod.session_scope(engine) as db:
            db.add(Project(id="proj_h1", name="Alpha", root=str(tmp_path)))
            db.commit()
        app.state.platform.config.active_project_id = "proj_h1"

        sa_event.listen(engine, "before_cursor_execute", _cap)
        try:
            r1 = client.get("/health")
            assert r1.status_code == 200
            assert r1.json()["active_project"]["name"] == "Alpha"

            sqls.clear()
            r2 = client.get("/health")
            assert r2.status_code == 200
            assert r2.json()["active_project"]["name"] == "Alpha"
            assert not any("from project" in s for s in sqls), sqls
            assert not any("from browserpairing" in s for s in sqls), sqls

            # Mutating the Project row via ORM invalidates the cache immediately!
            with db_mod.session_scope(engine) as db:
                row = db.get(Project, "proj_h1")
                row.name = "Beta"
                db.add(row)
                db.commit()
            r3 = client.get("/health")
            assert r3.status_code == 200
            assert r3.json()["active_project"]["name"] == "Beta"

            # Real HTTP PATCH (rename), archive (status="archived"), re-activate,
            # and DELETE /projects/{id} all invalidate /health active_project!
            rp_rename = client.patch("/projects/proj_h1", json={"name": "Gamma"})
            assert rp_rename.status_code == 200
            assert client.get("/health").json()["active_project"]["name"] == "Gamma"

            rp_arch = client.patch("/projects/proj_h1", json={"status": "archived"})
            assert rp_arch.status_code == 200
            assert client.get("/health").json()["active_project"] is None

            assert client.patch("/projects/proj_h1", json={"status": "active"}).status_code == 200
            assert client.post("/projects/proj_h1/activate").status_code == 200
            assert client.get("/health").json()["active_project"]["name"] == "Gamma"

            assert client.delete("/projects/proj_h1").status_code == 200
            assert client.get("/health").json()["active_project"] is None

            # PairingStore pre-query generation snapshot: if _PAIRING_GEN bumps
            # DURING store.paired(), the stale False result MUST NOT be stored
            # under the new generation (next reader must refresh to True).
            class PairingStore:
                def __init__(self):
                    self.calls = 0

                def paired(self):
                    self.calls += 1
                    if self.calls == 1:
                        system_activity._bump_pairing_gen()
                        return False
                    return True

            fake_store = PairingStore()
            rt = SimpleNamespace(pairing=fake_store)
            assert system_activity._paired_flag(rt, lambda _r, _f: False) is False
            assert system_activity._paired_flag(rt, lambda _r, _f: False) is True
            assert fake_store.calls == 2

            # 3) /ui/system-map batches its 6 core aggregate tables down to 1-2 queries each
            #    (down from ~33+ separate COUNT/SUM scans across these 6 tables)
            sqls.clear()
            rm = client.get("/ui/system-map")
            assert rm.status_code == 200
            body = rm.json()
            assert "areas" in body and "status" in body
            core_tables = (
                "from session",
                "from eventrecord",
                "from proposalrecord",
                "from artifactrecord",
                "from agentrun",
                "from toolinvocation",
            )
            per_table = {t: sum(1 for s in sqls if t in s) for t in core_tables}
            assert per_table["from proposalrecord"] <= 1, per_table
            assert per_table["from artifactrecord"] <= 1, per_table
            assert per_table["from agentrun"] <= 1, per_table
            assert per_table["from toolinvocation"] <= 1, per_table
            assert per_table["from session"] <= 2, per_table
            assert per_table["from eventrecord"] <= 2, per_table
            assert sum(per_table.values()) <= 8, per_table
        finally:
            sa_event.remove(engine, "before_cursor_execute", _cap)


# --------------------------------------------------------------------------- #
# DC-P1-4: SecretsManager Fernet/key_valid cache + Windows 15.6ms retry
# --------------------------------------------------------------------------- #


def test_dc_p1_4_secrets_fernet_cache_and_invalidtoken_retry(tmp_path, monkeypatch):
    eng = db_mod.make_engine(tmp_path / "sec.db")
    db_mod.init_db(eng)
    try:
        sm = SecretsManager(tmp_path / "vault", eng)
        sm.set("demo_key", "hello-vault")
        assert sm.get("demo_key") == "hello-vault"

        # Count disk reads of .secrets.key across repeated gets & key_valid()
        key_path = sm.root / ".secrets.key"
        reads = [0]
        real_read_bytes = Path.read_bytes

        def _spy_read_bytes(self):
            if self == key_path:
                reads[0] += 1
            return real_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", _spy_read_bytes)

        for _ in range(10):
            assert sm.get("demo_key") == "hello-vault"
            assert sm.key_valid() is True
        assert reads[0] == 0, f"expected 0 extra disk reads from warm cache, saw {reads[0]}"

        # Deleting .secrets.key immediately flips key_valid() to False!
        saved_key = real_read_bytes(key_path)
        key_path.unlink()
        assert sm.key_valid() is False
        key_path.write_bytes(saved_key)
        assert sm.key_valid() is True

        # Simulate Windows 15.6 ms clock tick: replace key file in-place with a
        # new Fernet key AND restore identical mtime_ns/size so stat signature
        # appears unchanged — _decrypt() MUST retry once from disk!
        from cryptography.fernet import Fernet

        new_key = Fernet.generate_key()
        token_under_new = Fernet(new_key).encrypt(b"rotated-value").decode("ascii")
        st_before = key_path.stat()
        key_path.write_bytes(new_key)
        os.utime(key_path, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))

        # Stale cache still holds old Fernet, yet _decrypt retries once and succeeds!
        assert sm._decrypt(token_under_new) == "rotated-value"
    finally:
        eng.dispose()


# --------------------------------------------------------------------------- #
# DC-P1-5: Parallel lifespan shutdown preserving strict ordering invariants
# --------------------------------------------------------------------------- #


def test_dc_p1_5_lifespan_shutdown_runs_teardowns_concurrently_with_strict_order(tmp_path, monkeypatch):
    app = app_mod.create_app(str(tmp_path / "home"))
    platform = app.state.platform
    events_order: list[str] = []

    # Barrier proof: terminals.kill_all (thread) and repl.dispose_all (async)
    # MUST overlap during shutdown (if run serially, the first would stall).
    kill_started = threading.Event()
    dispose_started = threading.Event()
    overlapped = [False]

    real_snapshot = platform.terminals.snapshot
    real_kill_all = platform.terminals.kill_all

    def _spy_snapshot():
        events_order.append("terminals.snapshot")
        return real_snapshot()

    def _spy_kill_all():
        events_order.append("terminals.kill_all")
        kill_started.set()
        if dispose_started.wait(timeout=1.0):
            overlapped[0] = True
        return real_kill_all()

    real_dispose_all = platform.repl.dispose_all

    async def _spy_dispose_all():
        events_order.append("repl.dispose_all")
        dispose_started.set()
        await asyncio.to_thread(kill_started.wait, 1.0)
        return await real_dispose_all()

    monkeypatch.setattr(platform.terminals, "snapshot", _spy_snapshot)
    monkeypatch.setattr(platform.terminals, "kill_all", _spy_kill_all)
    monkeypatch.setattr(platform.repl, "dispose_all", _spy_dispose_all)

    with TestClient(app) as client:
        assert client.get("/health").status_code == 200

    assert overlapped[0] is True, "post-turn teardowns did not run concurrently!"
    assert events_order.index("terminals.snapshot") < events_order.index("terminals.kill_all")

    # Source check: all 5 pre-turn tasks popped before _turn_logs.shutdown()
    src = Path(app_mod.__file__).read_text(encoding="utf-8").replace("\r\n", "\n")
    cut_idx = src.index("_turn_logs.shutdown()")
    for name in ("build_resume", "ci_watch", "night_shift", "build_app_carry", "build_accounts"):
        assert src.index(f'bg_tasks.pop("{name}", None)') < cut_idx


# --------------------------------------------------------------------------- #
# DC-P2-1: Sentinels DB-closed-before-scan, skip unchanged write, O(1) config, pruned **
# --------------------------------------------------------------------------- #


def test_dc_p2_1_sentinels_unchanged_skip_o1_config_and_pruned_glob(tmp_path, monkeypatch):
    eng = db_mod.make_engine(tmp_path / "sent.db")
    db_mod.init_db(eng)
    try:
        watch_dir = tmp_path / "inbox"
        watch_dir.mkdir()
        (watch_dir / "note.txt").write_text("hi", encoding="utf-8")
        (watch_dir / "sub").mkdir()
        (watch_dir / "sub" / "b.py").write_text("x=1", encoding="utf-8")
        (watch_dir / "sub" / "nested" / "deep").mkdir(parents=True)
        (watch_dir / "sub" / "nested" / "deep" / "a.py").write_text("x=2", encoding="utf-8")
        # Heavy ignored dirs under watch_dir
        (watch_dir / ".git" / "objects").mkdir(parents=True)
        (watch_dir / ".git" / "objects" / "a").write_text("x", encoding="utf-8")
        (watch_dir / "node_modules" / "pkg").mkdir(parents=True)
        (watch_dir / "node_modules" / "pkg" / "index.js").write_text("x", encoding="utf-8")

        # 1) default_scanner prunes .git and node_modules in BOTH forms:
        #    (a) path + pattern="**/*", and (b) path=f"{watch_dir}/**/*" (pattern=None).
        visited: list[str] = []
        real_walk = os.walk

        def _spy_walk(top, *a, **kw):
            for dp, dn, fn in real_walk(top, *a, **kw):
                visited.append(Path(dp).as_posix())
                yield dp, dn, fn

        monkeypatch.setattr(os, "walk", _spy_walk)
        for scan_path, scan_pat in (
            (str(watch_dir), "**/*"),
            (f"{watch_dir}/**/*", None),
        ):
            visited.clear()
            snap = default_scanner(scan_path, scan_pat)
            assert visited, f"expected _walk_pruned_glob to call os.walk for {(scan_path, scan_pat)}"
            assert any(k.endswith("note.txt") for k in snap)
            assert not any(".git" in d or "node_modules" in d for d in visited), visited
            assert not any(".git" in k or "node_modules" in k for k in snap), snap
        monkeypatch.setattr(os, "walk", real_walk)

        # Path.glob segment parity: "**/sub/*.py" must match sub/b.py ONLY
        # (never cross '/' into sub/nested/deep/a.py!).
        expected_sub_py = {str(p) for p in watch_dir.glob("**/sub/*.py") if p.is_file()}
        actual_sub_py = set(default_scanner(str(watch_dir), "**/sub/*.py").keys())
        assert actual_sub_py == expected_sub_py
        assert any(k.endswith("b.py") for k in actual_sub_py)
        assert not any(k.endswith("a.py") for k in actual_sub_py)

        # 2) validate_watch_spec is pure O(1): never calls os.scandir on subdirs
        #    even when pattern matches 0 files!
        scandir_calls: list[str] = []
        real_scandir = os.scandir

        def _spy_scandir(p="."):
            scandir_calls.append(str(p))
            return real_scandir(p)

        monkeypatch.setattr(os, "scandir", _spy_scandir)
        assert validate_watch_spec(str(watch_dir), "**/*.nevermatches") is None
        assert validate_watch_spec(f"{watch_dir}/**/*.nevermatches") is None
        assert scandir_calls == [], f"validate_watch_spec scanned filesystem: {scandir_calls}"
        monkeypatch.setattr(os, "scandir", real_scandir)

        # _check_config uses O(1) validate_watch_spec without calling default_scanner
        svc = SentinelService(eng)
        scanner_called = [False]
        monkeypatch.setattr(
            "iron_jarvis.sentinels.service.default_scanner",
            lambda _spec: scanner_called.__setitem__(0, True) or {},
        )
        # Re-bind svc.scanner to the same module default_scanner object to test O(1) path
        import iron_jarvis.sentinels.service as sent_svc_mod

        svc.scanner = sent_svc_mod.default_scanner
        svc.add(
            name="watch_inbox",
            path=str(watch_dir),
            glob="*.txt",
            task="process {{path}}",
            agent_type="researcher",
        )
        assert scanner_called[0] is False

        # 3) check() closes DB before scan and skips UPDATE when snapshot unchanged
        svc.scanner = default_scanner
        # Pass 1: baseline
        assert svc.check("watch_inbox") == []

        updates: list[str] = []

        def _cap(_conn, _cur, stmt, _p, _c, _m):
            low = stmt.lower()
            if "update sentinelrecord" in low and "last_state_json" in low:
                updates.append(low)

        sa_event.listen(eng, "before_cursor_execute", _cap)
        try:
            # Pass 2: unchanged -> MUST NOT rewrite last_state_json!
            assert svc.check("watch_inbox") == []
            assert updates == [], f"unexpected unchanged last_state_json rewrite: {updates}"
        finally:
            sa_event.remove(eng, "before_cursor_execute", _cap)
    finally:
        eng.dispose()


# --------------------------------------------------------------------------- #
# DC-P2-2: One-time DDL in WorkflowStore & PeerStore via WeakSet (GC-safe)
# --------------------------------------------------------------------------- #


def test_dc_p2_2_workflow_and_peer_store_ddl_once_per_engine_and_gc_safe(tmp_path):
    eng = db_mod.make_engine(tmp_path / "ddl.db")
    db_mod.init_db(eng)
    eng_ref = weakref.ref(eng)

    # First instantiation runs table create check once; subsequent ones run 0 DDL/PRAGMA table_info.
    secrets_stub = SimpleNamespace(get=lambda k: None, set=lambda k, v: None, delete=lambda k: None)
    WorkflowStore(eng)
    PeerStore(eng, secrets_stub, tmp_path / "home")

    ddl_sqls: list[str] = []

    def _cap(_conn, _cur, stmt, _p, _c, _m):
        low = stmt.lower()
        if "pragma main.table_info" in low or "create table" in low or "sqlite_master" in low:
            ddl_sqls.append(low)

    sa_event.listen(eng, "before_cursor_execute", _cap)
    try:
        for _ in range(5):
            WorkflowStore(eng)
            PeerStore(eng, secrets_stub, tmp_path / "home")
    finally:
        sa_event.remove(eng, "before_cursor_execute", _cap)

    assert ddl_sqls == [], f"repeated store init ran redundant DDL checks: {ddl_sqls}"

    # WeakSet must NOT pin the Engine against garbage collection!
    eng.dispose()
    del eng
    gc.collect()
    assert eng_ref() is None


# --------------------------------------------------------------------------- #
# DC-P2-3: Singleton workflow _persist dedup, Event.to_json cache, lazy TurnLog, asyncio.timeout
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dc_p2_3_singleton_step_persists_once_and_event_to_json_and_turnlog_lazy(tmp_path, monkeypatch):
    # 1) Event.to_json() caches JSON string across broadcasts
    ev = Event(type=EventType.SESSION_CREATED, payload={"a": 1, "b": "two"}, session_id="s1")
    j1 = ev.to_json()
    j2 = ev.to_json()
    assert j1 is j2
    assert j1 == json.dumps(ev.to_dict(), default=str)

    # 2) TurnLog.add() skips tagged() formatting when no with_ids=True follower exists
    import iron_jarvis.daemon.durable_turns as dt_mod

    tagged_calls = [0]
    real_tagged = dt_mod.tagged

    def _spy_tagged(*args, **kwargs):
        tagged_calls[0] += 1
        return real_tagged(*args, **kwargs)

    monkeypatch.setattr(dt_mod, "tagged", _spy_tagged)
    log = TurnLog("turn_1", "thread_1")
    gen_plain = log.follow(with_ids=False)
    # Prime the generator so it registers its follower queue
    t_plain = asyncio.create_task(anext(gen_plain))
    await asyncio.sleep(0)
    log.add("data: hello\n\n")
    assert tagged_calls[0] == 0
    assert (await t_plain) == "data: hello\n\n"

    gen_tagged = log.follow(with_ids=True)
    # Drain the 1 buffered frame ("hello") so the generator registers its live
    # with_ids=True follower queue and awaits new frames.
    buffered = await anext(gen_tagged)
    assert "data: hello" in buffered
    tagged_calls[0] = 0
    t_tagged = asyncio.create_task(anext(gen_tagged))
    await asyncio.sleep(0)
    log.add("data: world\n\n")
    assert tagged_calls[0] == 1
    first_tagged = await t_tagged
    assert "id: " in first_tagged
    await gen_plain.aclose()
    await gen_tagged.aclose()

    # 3) sessions.py stream route uses asyncio.timeout instead of wait_for(q.get())
    sess_src = Path(sessions_routes.__file__).read_text(encoding="utf-8").replace("\r\n", "\n")
    assert "asyncio.timeout(15)" in sess_src
    assert "wait_for(q.get()" not in sess_src

    # 4) Sequential workflow calls _persist once per singleton step (not twice!)
    platform = build_platform(str(tmp_path / "wf_home"))
    try:
        wf = WorkflowDef(
            name="seq-two",
            steps=[
                Step(name="s1", kind="notify", message="one"),
                Step(name="s2", kind="notify", message="two"),
            ],
        )
        engine = WorkflowEngine(platform)
        persist_calls: list[dict[str, Any]] = []
        real_persist = engine._persist

        async def _spy_persist(run_id, **fields):
            persist_calls.append(dict(fields))
            return await real_persist(run_id, **fields)

        monkeypatch.setattr(engine, "_persist", _spy_persist)
        rec = await engine.run(wf)
        assert rec.status == "completed"
        # Before DC-P2-3: 1 notes + 2 steps * 2 persists (step + batch) + 1 final = 6 persists (4 step/batch output writes).
        # After DC-P2-3: 1 notes + 2 steps * 1 persist (with current_session_id=None) + 1 final = 4 persists (2 step output writes)!
        step_output_persists = [
            c for c in persist_calls if "outputs" in c and "status" not in c
        ]
        assert len(step_output_persists) == 2, (
            f"expected 2 step-level _persist calls (1 per singleton step), got {len(step_output_persists)}: {persist_calls}"
        )
        assert all(c.get("current_session_id") is None for c in step_output_persists)
    finally:
        platform.event_bus.close(1.0)
        platform.engine.dispose()


# =============================================================================
# Cross-domain startup hooks (MD-P0-8 FTS5 migration + MD-P1-5 OCR cache seed)
# =============================================================================


def test_startup_hook_init_db_migrates_legacy_fts5_and_keeps_probe_readonly(tmp_path):
    """init_db -> _ensure_fts creates 2-column (text, title) FTS5 on fresh DBs
    and atomically migrates legacy 1-column (text) DBs at startup while keeping
    SearchIndex._probe() strictly read-only (DECISION 4)."""
    from sqlalchemy import text
    from iron_jarvis.core.db import SCHEMA_STAMP_KEY, init_db, make_engine, session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.search.index import SearchIndex

    # 1) Fresh DB gets (text, title) directly from init_db without calling ensure_schema().
    eng = make_engine(tmp_path / "fts_startup.db")
    try:
        init_db(eng)
        with eng.connect() as conn:
            cols = [r[1] for r in conn.exec_driver_sql("PRAGMA table_info(searchdoc_fts)").fetchall()]
        assert cols == ["text", "title"]

        # 2) Simulate an existing pre-v1.803 install with 1-column searchdoc_fts(text)
        #    and an outdated schema stamp.
        idx = SearchIndex(eng)
        msgs = [{"role": "user", "content": f"milestone update {i}"} for i in range(4)]
        assert idx.sync_thread("t_mercury", "chat", "Mercury Tax Strategy", "", msgs) == 4

        with eng.begin() as conn:
            conn.exec_driver_sql("DROP TABLE searchdoc_fts")
            conn.exec_driver_sql(
                "CREATE VIRTUAL TABLE searchdoc_fts USING fts5(text, tokenize='porter unicode61')"
            )
            conn.execute(
                text(
                    "INSERT INTO searchdoc_fts(rowid, text) "
                    "SELECT n, text FROM searchdocrecord ORDER BY n"
                )
            )
            conn.execute(
                text("DELETE FROM _ironjarvis_meta WHERE key = :k"),
                {"k": SCHEMA_STAMP_KEY},
            )

        with eng.connect() as conn:
            legacy_cols = [
                r[1] for r in conn.exec_driver_sql("PRAGMA table_info(searchdoc_fts)").fetchall()
            ]
        assert legacy_cols == ["text"]

        # Next boot: init_db migrates searchdoc_fts -> (text, title) automatically.
        init_db(eng)
        with eng.connect() as conn:
            migrated_cols = [
                r[1] for r in conn.exec_driver_sql("PRAGMA table_info(searchdoc_fts)").fetchall()
            ]
        assert migrated_cols == ["text", "title"]

        # DECISION 4: fresh SearchIndex._probe() stays strictly read-only while
        # another writer holds SQLite's write lock.
        fresh = SearchIndex(eng)
        with session_scope(eng) as holder:
            holder.add(ChatThreadRecord(title="active writer"))
            holder.flush()
            assert fresh.available() is True
            holder.rollback()

        title_hits = fresh.search("Mercury", limit=10)
        assert len(title_hits) == 1
        assert title_hits[0].ref == "t_mercury" and title_hits[0].seq == 0
        body_hits = fresh.search("milestone", limit=10)
        assert len(body_hits) == 4
    finally:
        eng.dispose()


def test_startup_hook_daemon_boot_seeds_ocr_cache_root_off_loop(tmp_path, monkeypatch):
    """Daemon lifespan wires documents.ocr.seed_cache_root(config.home) off the
    event loop: empty homes stay unregistered, while homes with persisted
    <home>/ocr/*.json immediately serve lookup_cached_text() after reboot."""
    from iron_jarvis.documents import ocr as _ocr

    # Disable unrelated background pollers during this focused boot test.
    for env_key in (
        "IRONJARVIS_INBOUND",
        "IRONJARVIS_SLACK_SOCKET",
        "IRONJARVIS_SENTINELS",
        "IRONJARVIS_CALENDAR",
    ):
        monkeypatch.setenv(env_key, "off")

    real_boot_seed = app_mod._ocr_cache_boot_seed
    real_seed = _ocr.seed_cache_root

    def _run_boot_and_capture(root: Path, home: Path) -> tuple[bool, int | None, int | None]:
        done = threading.Event()
        seen: dict[str, Any] = {"result": False, "loop_tid": None, "worker_tid": None}

        async def _spy_boot_seed(platform):
            seen["loop_tid"] = threading.get_ident()
            return await real_boot_seed(platform)

        def _spy_seed(h):
            seen["worker_tid"] = threading.get_ident()
            res = real_seed(h)
            seen["result"] = res
            done.set()
            return res

        monkeypatch.setenv("IRONJARVIS_HOME", str(home))
        monkeypatch.setattr(app_mod, "_ocr_cache_boot_seed", _spy_boot_seed)
        monkeypatch.setattr(_ocr, "seed_cache_root", _spy_seed)
        app = app_mod.create_app(str(root))
        platform = app.state.platform
        try:
            with TestClient(app) as client:
                assert client.get("/health").status_code == 200
                assert done.wait(timeout=5.0), "ocr_cache_seed boot task did not execute"
        finally:
            platform.event_bus.close(1.0)
            platform.engine.dispose()
        return bool(seen["result"]), seen["worker_tid"], seen["loop_tid"]

    saved_roots = list(_ocr.cache_roots())
    try:
        # 1) Home with no cached *.json: off-loop hook runs and leaves _CACHE_ROOTS empty.
        _ocr._CACHE_ROOTS.clear()
        empty_root = tmp_path / "empty_ocr_root"
        empty_home = tmp_path / "empty_ocr_home"
        seeded_empty, worker_tid, loop_tid = _run_boot_and_capture(empty_root, empty_home)
        assert seeded_empty is False
        assert worker_tid is not None and loop_tid is not None and worker_tid != loop_tid
        assert _ocr.cache_roots() == []

        # 2) Home with a persisted OCR transcript: reboot registers <home>/ocr
        #    and lookup_cached_text() resolves it without a fresh ocr_document() call.
        pop_root = tmp_path / "pop_ocr_root"
        pop_home = tmp_path / "pop_ocr_home"
        scan_file = tmp_path / "scanned_k1.png"
        scan_file.write_bytes(b"\x89PNG\r\n\x1a\nfake-scan-bytes-for-reboot-test")
        digest = _ocr.file_digest(scan_file)
        _ocr.store_cached(
            pop_home,
            digest,
            max_pages=10,
            text="Schedule K-1 Box 1 Ordinary Business Income 42000",
            note=f"1 page ({_ocr.OCR_MARK})",
        )
        # Simulate daemon restart by clearing in-process cache roots.
        _ocr._CACHE_ROOTS.clear()
        assert _ocr.lookup_cached_text(scan_file) is None

        seeded_pop, worker_tid2, loop_tid2 = _run_boot_and_capture(pop_root, pop_home)
        assert seeded_pop is True
        assert worker_tid2 is not None and loop_tid2 is not None and worker_tid2 != loop_tid2
        assert any(
            r.resolve() == _ocr.cache_dir(pop_home).resolve()
            for r in _ocr.cache_roots()
        )

        cached = _ocr.lookup_cached_text(scan_file)
        assert cached is not None
        assert "Ordinary Business Income 42000" in cached[0]
    finally:
        with _ocr._CACHE_LOCK:
            _ocr._CACHE_ROOTS[:] = saved_roots
