"""Regression tests for Phase 2 S4 optimizations:

1. SQLite PRAGMAs (`cache_size=-8000` per-connection RAM cap, `temp_store=MEMORY`), pool sizing
   (`pool_size=12, max_overflow=16`), `ix_agentrun_provider` index,
   schema-stamp DDL fast-path on second `init_db` (plus self-heal when DDL
   mutates the schema), and chunked `.in_()` queries (>1000 IDs) in
   `daemon/routes/routing.py`.
2. Offloaded boot maintenance sweep (`daemon/app._boot_maintenance_sweep`).
3. `MemoryFabric` single query embedding pre-computation (not 3–4x cold races)
   and `sources` / `_gather` deduplication.
4. Chat turns load `_load_project` at most once per turn (not 4x), offload
   `_resolve_persona` / `_profile_section` off the event loop, and keep both
   chat lanes (`POST /chat` and `POST /chat/stream`) in lock-step.
5. Agent runtime grounding runs independent hops concurrently off the event
   loop and deduplicates `ProjectKnowledge` / `LessonRecord` scans.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text

import iron_jarvis.core.db as dbmod
import iron_jarvis.daemon.chat_turn as chat_turn
import iron_jarvis.daemon.routes.chat as chat_routes
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import (
    AgentRun,
    AgentState,
    AgentType,
    Project,
    Session,
)
from iron_jarvis.daemon.app import _boot_maintenance_sweep, create_app
from iron_jarvis.eval.models import Evaluation
from iron_jarvis.filesearch.service import FileSearchService
from iron_jarvis.memory.embeddings import CachingEmbedder, MockEmbedder
from iron_jarvis.memory.fabric import FabricHit, MemoryFabric
from iron_jarvis.projects.knowledge import add_knowledge
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult


# --------------------------------------------------------------------------- #
# 1. SQLite tuning, ix_agentrun_provider, schema-stamp fast-path, chunked IN
# --------------------------------------------------------------------------- #
def test_sqlite_pragmas_pool_sizing_and_agentrun_provider_index(tmp_path):
    db_path = tmp_path / "tuned.db"
    eng = make_engine(db_path)
    try:
        init_db(eng)
        # File-backed pool sizing right-sizes warm idle connections while keeping
        # 28 total max concurrency (4 warm + 24 overflow).
        assert eng.pool.size() == 4
        assert eng.pool._max_overflow == 24

        with eng.connect() as conn:
            cache_size = conn.exec_driver_sql("PRAGMA cache_size").scalar()
            temp_store = conn.exec_driver_sql("PRAGMA temp_store").scalar()
            journal_mode = str(conn.exec_driver_sql("PRAGMA journal_mode").scalar() or "").lower()
            indexes = {
                str(r[0])
                for r in conn.execute(
                    text("SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='agentrun'")
                )
            }
        # v1.837.0 RAM guardrail: cache_size is per connection, capped at -4000 (4 MB).
        assert cache_size == -4000
        assert temp_store == 2  # MEMORY
        assert journal_mode == "wal"
        assert "ix_agentrun_provider" in indexes
    finally:
        eng.dispose()

    # In-memory engine remains completely safe.
    mem = make_engine(":memory:")
    try:
        init_db(mem)
    finally:
        mem.dispose()


def test_schema_stamp_fast_path_skips_ddl_and_heals_on_change(tmp_path, monkeypatch):
    db_path = tmp_path / "stamp.db"
    eng1 = make_engine(db_path)
    init_db(eng1)
    eng1.dispose()

    # Second cold init on unchanged DB must skip _reconcile_additive_columns
    # and issue zero PRAGMA table_info scans.
    eng2 = make_engine(db_path)
    table_info_calls: list[str] = []
    reconcile_calls = {"n": 0}

    @event.listens_for(eng2, "before_cursor_execute")
    def _spy_sql(_conn, _cursor, statement, _params, _context, _execmany):
        if "table_info" in statement.lower():
            table_info_calls.append(statement)

    orig_reconcile = dbmod._reconcile_additive_columns

    def _spy_reconcile(engine):
        reconcile_calls["n"] += 1
        return orig_reconcile(engine)

    monkeypatch.setattr(dbmod, "_reconcile_additive_columns", _spy_reconcile)
    init_db(eng2)
    eng2.dispose()

    assert reconcile_calls["n"] == 0
    assert table_info_calls == []

    # Out-of-band DDL mutation (dropped column) bumps PRAGMA schema_version,
    # invalidates the stamp, and triggers full self-heal on next init_db.
    con = sqlite3.connect(str(db_path))
    con.execute("ALTER TABLE searchdocrecord DROP COLUMN title")
    con.commit()
    assert "title" not in {r[1] for r in con.execute('PRAGMA table_info("searchdocrecord")')}
    con.close()

    eng3 = make_engine(db_path)
    init_db(eng3)
    with eng3.connect() as conn:
        cols = {r[1] for r in conn.execute(text('PRAGMA table_info("searchdocrecord")'))}
    eng3.dispose()

    assert reconcile_calls["n"] == 1
    assert "title" in cols


def test_routing_quality_chunks_in_query_above_sqlite_999_limit(tmp_path):
    with TestClient(create_app(str(tmp_path))) as client:
        p = client.app.state.platform
        total = 1105  # > SQLite's 999 bound parameter limit
        with session_scope(p.engine) as db:
            runs = []
            evals = []
            for i in range(total):
                sid = f"sess_s4_{i:04d}"
                run = AgentRun(
                    session_id=sid,
                    agent_type=AgentType.BUILDER,
                    provider="ollama",
                    model="qwen2.5:14b",
                    state=AgentState.COMPLETED,
                )
                runs.append(run)
                evals.append(
                    Evaluation(
                        session_id=sid,
                        agent_run_id=run.id,
                        completion=0.9,
                        tool_success_rate=1.0,
                    )
                )
            db.add_all(runs)
            db.add_all(evals)
            db.commit()

        r = client.get("/routing/quality")
        assert r.status_code == 200, r.text
        rows = r.json()["rows"]
        match = [
            row
            for row in rows
            if row["provider"] == "ollama"
            and row["model"] == "qwen2.5:14b"
            and row["task_class"] is None
        ]
        assert match, rows
        assert match[0]["samples"] == total


# --------------------------------------------------------------------------- #
# 2. Boot maintenance offload (daemon/app.py)
# --------------------------------------------------------------------------- #
def test_boot_maintenance_sweep_runs_off_event_loop(tmp_path, monkeypatch):
    from iron_jarvis import maintenance as maint

    app = create_app(str(tmp_path))
    p = app.state.platform
    p.config.event_retention_days = 30
    calls: list[tuple[str, bool]] = []

    def _on_loop() -> bool:
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    class _FakeOrch:
        def prune_orphan_worktrees(self):
            calls.append(("worktrees", _on_loop()))
            return 0

    monkeypatch.setattr(
        dbmod, "prune_events", lambda engine, days: calls.append(("events", _on_loop())) or 0
    )
    monkeypatch.setattr(
        maint, "sweep_cleared_records", lambda home: calls.append(("cleared", _on_loop())) or 0
    )

    asyncio.run(_boot_maintenance_sweep(p, _FakeOrch(), delay_s=0.0))
    assert [name for name, _ in calls] == ["worktrees", "events", "cleared"]
    assert all(not on_loop for _, on_loop in calls), calls


# --------------------------------------------------------------------------- #
# 3. MemoryFabric single query embedding + sources deduplication
# --------------------------------------------------------------------------- #
class _CountingEmbedder:
    model = "counting-mock"

    def __init__(self) -> None:
        self._inner = MockEmbedder()
        self.lock = threading.Lock()
        self.calls: list[str] = []

    def embed(self, text: str) -> list[float]:
        # Brief pause so concurrent uncached workers would race if not pre-warmed.
        time.sleep(0.02)
        with self.lock:
            self.calls.append(text)
        return self._inner.embed(text)


def test_memory_fabric_embeds_query_once_and_dedupes_sources(tmp_path):
    with TestClient(create_app(str(tmp_path))) as client:
        p = client.app.state.platform
        counter = _CountingEmbedder()
        cached = CachingEmbedder(counter, p.engine)

        # Wire the shared CachingEmbedder into every vector store on the fabric.
        p.embedder = cached
        p.memory.retriever.embedder = cached
        p.filesearch.embedder = cached
        p.fabric.embedder = cached

        # Seed a project + knowledge, a memory entry, and a searchable file.
        with session_scope(p.engine) as db:
            proj = Project(name="S4 Perf")
            db.add(proj)
            db.commit()
            db.refresh(proj)
            pid = proj.id
        add_knowledge(p, pid, "Perf note", "SQLite WAL and cache_size speed up reads", kind="note")
        p.memory.write(
            layer="user",
            key="sqlite-note",
            text="Use WAL mode and 32MB cache_size for fast SQLite reads",
            scope_id=None,
        )
        sample_dir = tmp_path / "docs"
        sample_dir.mkdir()
        (sample_dir / "db.md").write_text(
            "SQLite WAL tuning and mmap_size improve query speed\n", encoding="utf-8"
        )
        fs = FileSearchService([sample_dir], embedder=cached, meaning_roots=[sample_dir])
        p.filesearch = fs
        p.fabric.filesearch = fs
        # Build the file index first, then reset query counter for the recall call.
        p.filesearch.search("warmup", mode="semantic", limit=2)
        counter.calls.clear()

        query = "unique s4 cold query about sqlite cache_size tuning"
        hits = p.fabric.recall(
            query,
            k=8,
            project_id=pid,
            sources=["files", "memory", "knowledge", "files", "memory"],
            meaning=False,
        )
        assert hits
        assert counter.calls.count(query) == 1, (
            f"expected 1 cold query embedding across files+memory+knowledge, got {counter.calls}"
        )

    # _gather also deduplicates duplicate job names cleanly in submission order.
    ran: list[str] = []
    out = MemoryFabric._gather([
        ("a", lambda: ran.append("a") or [FabricHit("a", "1", "hi", 0.9)]),
        ("b", lambda: ran.append("b") or [FabricHit("b", "2", "yo", 0.8)]),
        ("a", lambda: ran.append("a_dup") or [FabricHit("a", "3", "dup", 0.7)]),
    ])
    assert len(out) == 2
    assert set(ran) == {"a", "b"}
    assert [part[0].source for part in out] == ["a", "b"]


# --------------------------------------------------------------------------- #
# 4. Chat turns: 1x _load_project, offloaded sync reads, lane lock-step
# --------------------------------------------------------------------------- #
def _parse_sse(raw: str) -> list[tuple[str, dict]]:
    out: list[tuple[str, dict]] = []
    for block in raw.split("\n\n"):
        block = block.strip()
        if not block or block.startswith(":"):
            continue
        event_name, data = None, None
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:"):].strip()
            elif line.startswith("data:"):
                data = json.loads(line[len("data:"):].strip())
        if event_name is not None:
            out.append((event_name, data if isinstance(data, dict) else {}))
    return out


@pytest.mark.parametrize("lane", ("post", "stream"))
def test_chat_turn_loads_project_once_and_offloads_persona_profile(tmp_path, monkeypatch, lane):
    with TestClient(create_app(str(tmp_path))) as client:
        p = client.app.state.platform
        with session_scope(p.engine) as db:
            proj = Project(name="S4 Chat Proj", root=str(tmp_path))
            db.add(proj)
            db.commit()
            db.refresh(proj)
            pid = proj.id

        load_calls: list[str] = []
        orig_load = chat_turn._load_project

        def _spy_load(platform, project_id):
            load_calls.append(str(project_id))
            return orig_load(platform, project_id)

        monkeypatch.setattr(chat_turn, "_load_project", _spy_load)
        monkeypatch.setattr(chat_routes, "_load_project", _spy_load)

        on_loop_flags: dict[str, bool] = {}

        def _is_on_loop() -> bool:
            try:
                asyncio.get_running_loop()
                return True
            except RuntimeError:
                return False

        orig_persona = chat_turn._resolve_persona
        orig_profile = chat_turn._profile_section

        def _spy_persona(*a, **kw):
            on_loop_flags["persona"] = _is_on_loop()
            return orig_persona(*a, **kw)

        def _spy_profile(*a, **kw):
            on_loop_flags["profile"] = _is_on_loop()
            return orig_profile(*a, **kw)

        monkeypatch.setattr(chat_turn, "_resolve_persona", _spy_persona)
        monkeypatch.setattr(chat_routes, "_resolve_persona", _spy_persona)
        monkeypatch.setattr(chat_turn, "_profile_section", _spy_profile)
        monkeypatch.setattr(chat_routes, "_profile_section", _spy_profile)

        async def _fake_complete(*, system, messages, tools, **kw):
            return RouteResult(
                LLMResponse(text="s4 reply", usage={"input_tokens": 5, "output_tokens": 3}),
                "mock",
                "mock",
            )

        async def _fake_stream(*, system, messages, tools, **kw):
            resp = LLMResponse(text="s4 reply", usage={"input_tokens": 5, "output_tokens": 3})
            yield {"type": "text", "text": resp.text}
            yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

        monkeypatch.setattr(p.router, "complete", _fake_complete)
        monkeypatch.setattr(p.router, "stream", _fake_stream)

        payload = {
            "messages": [{"role": "user", "content": "hello project"}],
            "project_id": pid,
        }
        if lane == "post":
            r = client.post("/chat", json=payload)
            assert r.status_code == 200, r.text
            body = r.json()
        else:
            r = client.post("/chat/stream", json=payload)
            assert r.status_code == 200, r.text
            frames = _parse_sse(r.text)
            done = [d for e, d in frames if e == "done"]
            assert done, frames
            body = done[-1]

        assert body["reply"] == "s4 reply"
        assert len(load_calls) == 1, f"{lane}: _load_project called {len(load_calls)} times ({load_calls})"
        assert on_loop_flags.get("persona") is False, f"{lane}: _resolve_persona ran on event loop"
        assert on_loop_flags.get("profile") is False, f"{lane}: _profile_section ran on event loop"


# --------------------------------------------------------------------------- #
# 5. Agent runtime parallel grounding + deduplicated fabric sources
# --------------------------------------------------------------------------- #
def test_agent_runtime_dedupes_fabric_sources_and_parallelizes_grounding(tmp_path, monkeypatch):
    with TestClient(create_app(str(tmp_path))) as client:
        p = client.app.state.platform
        with session_scope(p.engine) as db:
            proj = Project(name="S4 Agent Proj", root=str(tmp_path))
            db.add(proj)
            db.commit()
            db.refresh(proj)
            pid = proj.id

        seen_sources: list[object] = []
        barrier = threading.Barrier(2, timeout=3.0)
        overlapped = {"ok": False}

        orig_ground = p.fabric.ground

        def _spy_ground(query, *a, **kw):
            seen_sources.append(kw.get("sources"))
            try:
                barrier.wait()
                overlapped["ok"] = True
            except threading.BrokenBarrierError:
                pass
            return orig_ground(query, *a, **kw)

        orig_apply = p.learning.apply_to_prompt

        def _spy_apply(prompt, *a, **kw):
            try:
                barrier.wait()
                overlapped["ok"] = True
            except threading.BrokenBarrierError:
                pass
            return orig_apply(prompt, *a, **kw)

        monkeypatch.setattr(p.fabric, "ground", _spy_ground)
        monkeypatch.setattr(p.learning, "apply_to_prompt", _spy_apply)

        async def _fake_complete(*, system, messages, tools, **kw):
            return RouteResult(
                LLMResponse(text="done", usage={"input_tokens": 5, "output_tokens": 3}),
                "mock",
                "mock",
            )

        monkeypatch.setattr(p.router, "complete", _fake_complete)

        async def _go():
            created = await p.orchestrator.create_session(
                "check project notes",
                AgentType.BUILDER,
                project_id=pid,
            )
            return await p.orchestrator.run_session(created.id)

        sess = asyncio.run(_go())
        assert sess.id
        assert overlapped["ok"] is True, "agent grounding hops did not run concurrently"
        assert seen_sources, "fabric.ground was not called"
        sources = seen_sources[0]
        assert isinstance(sources, list)
        assert "knowledge" not in sources, "ProjectKnowledge must not be double-scanned"
        assert "lessons" not in sources, "LessonRecord must not be double-scanned"
