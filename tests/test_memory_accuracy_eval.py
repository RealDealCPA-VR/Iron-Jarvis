"""Falsifiable evals for H7 (FTS5 form codes & distant multi-term matches),
H8 (MockEmbedder recall precision, superseded-fact recency, and `[marked]`
dedupe), PERF-5 (deferred-`snippet()` CTE parity, `local_only_thread_ids`
cache/invalidation/fail-closed + recall dedupe + `Session` projection), and
memory PERF-7 (lazy `core._numpy` import).

Offline, deterministic, hermetic (tmp_path only, zero network/live services).
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event, text as sa_text

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session
from iron_jarvis.memory.embeddings import MockEmbedder
from iron_jarvis.memory.fabric import FabricHit, MemoryFabric
from iron_jarvis.memory.graph import _local_only_sets
from iron_jarvis.memory.layers import MemoryLayers
from iron_jarvis.memory.models import MemoryRecord
from iron_jarvis.providers import egress
from iron_jarvis.search.index import SearchIndex


# =============================================================================
# H7: FTS5 1-char form codes (K-1 / W-2 / S-Corp) & distant multi-term hits
# =============================================================================


def test_h7_fts5_form_codes_and_distant_multi_term_matches_hit_rank_1(tmp_path: Path):
    now = datetime.now(timezone.utc)
    eng = make_engine(tmp_path / "h7.db")
    init_db(eng)
    try:
        idx = SearchIndex(eng)
        assert idx.available() is True

        idx.sync_thread(
            "t_k1",
            "chat",
            "Sarah Schedule K-1",
            "",
            [
                {
                    "role": "user",
                    "content": "Sarah's Schedule K-1 is saved in Clients/Sarah/2025/K-1.pdf",
                    "at": (now - timedelta(days=2)).isoformat(),
                }
            ],
        )
        idx.sync_thread(
            "t_w2",
            "chat",
            "Marcus W-2",
            "",
            [
                {
                    "role": "user",
                    "content": "Marcus uploaded his 2025 W-2 wage statement yesterday",
                    "at": (now - timedelta(days=2)).isoformat(),
                }
            ],
        )
        idx.sync_thread(
            "t_scorp",
            "chat",
            "Entity election",
            "",
            [
                {
                    "role": "user",
                    "content": "We filed Form 2553 for the S-Corp election effective January 1",
                    "at": (now - timedelta(days=2)).isoformat(),
                }
            ],
        )
        # Acme and EIN separated by >60 tokens (> 20-token FTS5 snippet window)
        distant = (
            "Acme federal registration summary: "
            + ("reviewed quarterly corporate compliance notes and operating minutes " * 10)
            + "EIN 82-4193021 verified on IRS letter."
        )
        idx.sync_thread(
            "t_ein",
            "chat",
            "Registration notes",
            "",
            [{"role": "user", "content": distant, "at": (now - timedelta(days=2)).isoformat()}],
        )

        cases = [
            ("Where is the K-1?", "t_k1"),
            ("Show me Sarah's K-1", "t_k1"),
            ("Where is the W-2?", "t_w2"),
            ("Show me Marcus W-2", "t_w2"),
            ("What is Acme EIN?", "t_ein"),
            ("What did we file for the S-Corp?", "t_scorp"),
        ]
        for query, expected_ref in cases:
            hits = idx.search(query, kinds=["chat"])
            assert hits, f"ZERO hits for {query!r}"
            assert hits[0].ref == expected_ref, f"{query!r}: got {hits[0].ref}, want {expected_ref}"

        # Control: unrelated natural-language question still returns []
        assert idx.search("what is the zoning hearing outcome for maple street?", kinds=["chat"]) == []
    finally:
        eng.dispose()


# =============================================================================
# H8: MockEmbedder precision, superseded-fact recency, and `[marked]` dedupe
# =============================================================================


def test_h8_mock_embedder_7_query_precision_and_low_disjoint_noise(tmp_path: Path):
    eng = make_engine(tmp_path / "h8_prec.db")
    init_db(eng)
    try:
        emb = MockEmbedder()
        mem = MemoryLayers(eng, emb)
        mem.write("user", "acme_ein", "Acme Holdings LLC federal EIN is 82-4193021 (Delaware LLC).")
        mem.write("user", "sarah_k1", "Sarah K-1 partnership distribution form saved in Clients/Sarah/K-1.pdf")
        mem.write("user", "python_env", "Run pytest unit tests in this repo using uv run pytest -q -n 4")
        mem.write("user", "deadline_s", "S-Corp tax return Form 1120-S due March 15")
        mem.write("user", "editor_pref", "Owner prefers Zed editor with JetBrains Mono font")
        mem.write("user", "noise_1", "What is the status for this item in the weekly review meeting?")
        mem.write("user", "noise_2", "This is the template for what we send in the onboarding email.")
        mem.write("user", "noise_3", "What is the checklist for the monthly close in this firm?")

        benchmark = [
            ("What is the EIN for Acme Holdings?", "acme_ein"),
            ("How do we run pytest tests in this repo?", "python_env"),
            ("Where is Sarah K-1 saved?", "sarah_k1"),
            ("When is the S-Corp Form 1120-S due?", "deadline_s"),
            ("Which editor font does the owner prefer?", "editor_pref"),
            ("Acme Holdings federal EIN 82-4193021", "acme_ein"),
            ("uv run pytest -q -n 4", "python_env"),
        ]
        top1_hits = 0
        for query, expected_key in benchmark:
            rows = mem.search(query, k=3)
            assert rows, f"empty results for {query!r}"
            if rows[0][0].key == expected_key:
                top1_hits += 1
        assert top1_hits == len(benchmark), f"expected 7/7 Top-1, got {top1_hits}/{len(benchmark)}"

        # Disjoint fact must stay well below MemoryFabric.ground()'s 0.05 floor
        all_hits = mem.search("Acme Holdings federal EIN 82-4193021", k=10)
        py_score = next((score for rec, score in all_hits if rec.key == "python_env"), 0.0)
        assert py_score < 0.05, f"disjoint python_env noise score too high: {py_score}"
    finally:
        eng.dispose()


def test_h8_mock_embedder_v1830_to_v1831_upgrade_keeps_persisted_vectors_compatible(tmp_path: Path):
    """Persisted v1.830.0 64-dim unsigned mock vectors in both ProjectKnowledge
    and MemoryRecord MUST remain positively aligned and retrievable after
    upgrading to v1.831.0 MockEmbedder (regression guard for #1552 #3)."""
    import hashlib
    import math
    import re

    from iron_jarvis.core.models import Project, ProjectKnowledge
    from iron_jarvis.memory.retrieval import encode_embedding
    from iron_jarvis.projects.knowledge import ground as project_ground

    def _legacy_v1830_embed(text: str, dim: int = 64) -> list[float]:
        vec = [0.0] * dim
        for tok in re.findall(r"[a-z0-9]+", text.lower()):
            digest = hashlib.sha1(tok.encode("utf-8")).digest()
            vec[int.from_bytes(digest[:8], "big") % dim] += 1.0
        norm = math.sqrt(sum(v * v for v in vec))
        return [v / norm for v in vec] if norm > 0.0 else vec

    emb = MockEmbedder()
    sample = "All client invoices require partner approval before issuing net-30 terms."
    v_old = _legacy_v1830_embed(sample)
    v_new = emb.embed(sample)
    cos = sum(a * b for a, b in zip(v_old, v_new))
    assert cos > 0.70, f"v1.830 -> v1.831 cosine regressed: {cos:.4f}"

    eng = make_engine(tmp_path / "h8_upgrade.db")
    init_db(eng)
    try:
        with session_scope(eng) as db:
            proj = Project(name="Advisory")
            db.add(proj)
            db.commit()
            db.refresh(proj)
            pid = proj.id
            db.add(
                ProjectKnowledge(
                    project_id=pid,
                    name="invoice-policy",
                    text=sample,
                    size=len(sample),
                    kind="note",
                    embedding_json=json.dumps(v_old),
                )
            )
            for i in range(8):
                filler = f"Filler meeting agenda number {i} covering office parking and snack inventory."
                db.add(
                    ProjectKnowledge(
                        project_id=pid,
                        name=f"filler-{i}",
                        text=filler,
                        size=len(filler),
                        kind="note",
                        embedding_json=json.dumps(_legacy_v1830_embed(filler)),
                    )
                )
            db.commit()

        plat = SimpleNamespace(engine=eng, embedder=emb)
        # Tight char_budget forces cosine-ranked selection (small bases inject all)
        block = project_ground(
            plat, pid, "invoice partner approval net-30", char_budget=260
        )
        assert "invoice-policy" in block, f"legacy ProjectKnowledge missed after upgrade: {block!r}"

        # Also verify legacy tagged v1.830.0 MemoryRecord rows stay retrievable
        mem = MemoryLayers(eng, emb)
        with session_scope(eng) as db:
            db.add(
                MemoryRecord(
                    layer="user",
                    key="legacy_ein",
                    text="Acme Holdings LLC federal EIN is 82-4193021 (Delaware LLC).",
                    embedding_json=encode_embedding(
                        _legacy_v1830_embed("Acme Holdings LLC federal EIN is 82-4193021 (Delaware LLC)."),
                        "mock",
                    ),
                )
            )
            db.add(
                MemoryRecord(
                    layer="user",
                    key="legacy_noise",
                    text="Weekly kitchen supply checklist for paper towels and coffee beans.",
                    embedding_json=encode_embedding(
                        _legacy_v1830_embed("Weekly kitchen supply checklist for paper towels and coffee beans."),
                        "mock",
                    ),
                )
            )
            db.commit()
        mem.retriever._invalidate_cache()
        hits = mem.search("What is the EIN for Acme Holdings?", k=2)
        assert hits and hits[0][0].key == "legacy_ein"
    finally:
        eng.dispose()


def test_h8_recency_ranks_fresh_correction_above_stale_superseded_fact(tmp_path: Path):
    now = datetime.now(timezone.utc)
    eng = make_engine(tmp_path / "h8_recency.db")
    init_db(eng)
    try:
        idx = SearchIndex(eng)
        idx.sync_thread(
            "t_old_est",
            "chat",
            "Harborview Q1 Est",
            "",
            [
                {
                    "role": "user",
                    "content": "Harborview Dental Q1 estimated tax payment calculation for Harborview Dental quarterly estimate is $18,500",
                    "at": (now - timedelta(days=120)).isoformat(),
                }
            ],
        )
        idx.sync_thread(
            "t_new_est",
            "chat",
            "Harborview Q1 Est Update",
            "",
            [
                {
                    "role": "user",
                    "content": "Correction: Harborview Dental Q1 estimated tax payment is $24,200",
                    "at": (now - timedelta(days=3)).isoformat(),
                }
            ],
        )
        fts_hits = idx.search("Harborview Dental Q1 estimated tax payment", kinds=["chat"])
        assert len(fts_hits) >= 2
        assert fts_hits[0].ref == "t_new_est"

        # MemoryLayers recency: 3-day-old correction beats 120-day-old stale fact
        emb = MockEmbedder()
        mem = MemoryLayers(eng, emb)
        r_old = mem.write(
            "user",
            "harbor_old",
            "Harborview Dental Q1 estimated tax payment is $18,500",
        )
        r_new = mem.write(
            "user",
            "harbor_new",
            "Correction: Harborview Dental Q1 estimated tax payment is $24,200",
        )
        with session_scope(eng) as db:
            old_row = db.get(MemoryRecord, r_old.id)
            new_row = db.get(MemoryRecord, r_new.id)
            assert old_row is not None and new_row is not None
            old_row.created_at = (now - timedelta(days=120)).replace(tzinfo=None)
            new_row.created_at = (now - timedelta(days=3)).replace(tzinfo=None)
            db.add(old_row)
            db.add(new_row)
            db.commit()
        mem.retriever._invalidate_cache()

        mem_hits = mem.search("Harborview Dental Q1 estimated tax payment", k=4)
        assert mem_hits[0][0].key == "harbor_new"

        fab = MemoryFabric(memory=mem, search=idx, engine=eng, embedder=emb)
        fab_hits = fab.recall(
            "Harborview Dental Q1 estimated tax payment",
            sources=["chats", "memory"],
            k=4,
        )
        assert fab_hits and "$24,200" in fab_hits[0].snippet
    finally:
        eng.dispose()


def test_h8_fabric_dedupe_collapses_fts_marked_and_unmarked_duplicates(tmp_path: Path):
    eng = make_engine(tmp_path / "h8_dedupe.db")
    init_db(eng)
    try:
        emb = MockEmbedder()
        mem = MemoryLayers(eng, emb)
        idx = SearchIndex(eng)
        fact = "Acme Holdings LLC federal EIN is 82-4193021 (Delaware LLC)."
        mem.write("user", "acme_ein", fact)
        idx.sync_thread("t_acme", "chat", "Acme EIN", "", [{"role": "user", "content": fact}])

        # Direct _dedupe check
        direct = MemoryFabric._dedupe(
            [
                FabricHit(
                    source="chats",
                    ref="t_acme",
                    title="Acme EIN",
                    snippet="[Acme] [Holdings] LLC [federal] [EIN] is [82]-[4193021] (Delaware LLC).",
                    score=0.95,
                ),
                FabricHit(
                    source="memory",
                    ref="acme_ein",
                    title="acme_ein",
                    snippet="Acme Holdings LLC federal EIN is 82-4193021 (Delaware LLC).",
                    score=0.88,
                ),
            ]
        )
        assert len(direct) == 1

        # End-to-end MemoryFabric.recall collapses cross-source duplicate into 1 slot
        fab = MemoryFabric(memory=mem, search=idx, engine=eng, embedder=emb)
        hits = fab.recall("Acme Holdings LLC federal EIN 82-4193021", sources=["chats", "memory"], k=6)
        ein_hits = [h for h in hits if "4193021" in h.snippet]
        assert len(ein_hits) == 1
    finally:
        eng.dispose()


# =============================================================================
# PERF-5: FTS5 CTE bit-identity, local_only cache/invalidation, recall dedupe,
#         and Session column projection in memory/graph.py
# =============================================================================


def test_perf5_fts_cte_is_bit_identical_to_eager_snippet(tmp_path: Path):
    eng = make_engine(tmp_path / "perf5_fts.db")
    init_db(eng)
    try:
        idx = SearchIndex(eng)
        base_dt = datetime(2026, 3, 1, 12, 0, 0, tzinfo=timezone.utc)
        for i in range(60):
            idx.sync_thread(
                f"thr_{i}",
                "chat",
                f"Hartley basis {i}",
                "",
                [
                    {
                        "role": "user",
                        "content": f"Hartley basis calc {i}-{j} depreciation schedule ledger notes",
                        "at": (base_dt + timedelta(minutes=i)).isoformat(),
                    }
                    for j in range(3)
                ],
            )
        eager_sql = (
            "SELECT d.kind, d.ref, d.thread_id, d.title, d.role, d.at, d.project_id, d.seq, "
            "snippet(searchdoc_fts, -1, '[', ']', '…', 20) AS snip, bm25(searchdoc_fts) AS bm "
            "FROM searchdoc_fts JOIN searchdocrecord AS d ON d.n = searchdoc_fts.rowid "
            "WHERE searchdoc_fts MATCH :q ORDER BY bm ASC, d.at DESC, d.n ASC LIMIT :lim"
        )
        for expr in ("Hartley", "Hartley basis", "Hartley OR depreciation"):
            with eng.connect() as conn:
                expected = [tuple(r) for r in conn.exec_driver_sql(eager_sql, {"q": expr, "lim": 15}).fetchall()]
            got_rows = idx._match(expr, [], None, None, None, 15)
            assert got_rows is not None
            got_prefix = [tuple(r[:10]) for r in got_rows]
            assert got_prefix == expected
    finally:
        eng.dispose()


def test_perf5_local_only_thread_ids_caches_invalidates_fails_closed_and_keeps_private_host(tmp_path: Path):
    # Preserve link-local / scoped IPv6 private_host invariants
    assert egress.private_host("http://169.254.3.4") is True
    assert egress.private_host("http://[fe80::1%25eth0]:8080/v1") is True

    db_path = tmp_path / "perf5_lo.db"
    eng = make_engine(db_path)
    init_db(eng)
    try:
        with session_scope(eng) as db:
            db.add(ChatThreadRecord(id="t_lo_1", title="Private", setup_json=json.dumps({"local_only": True})))
            db.add(ChatThreadRecord(id="t_pub_1", title="Public", setup_json=json.dumps({"provider": "custom"})))
            db.commit()

        egress.invalidate_local_only_cache(eng)
        select_scans: list[str] = []

        def _spy(_conn, _cursor, stmt, *_a):
            if "from chatthreadrecord" in stmt.lower():
                select_scans.append(stmt)

        event.listen(eng, "before_cursor_execute", _spy)
        try:
            # Cold read scans chatthreadrecord once
            first = egress.local_only_thread_ids(eng)
            assert first == frozenset({"t_lo_1"})
            assert len(select_scans) == 1

            # Repeated unchanged reads hit cache -> 0 additional table scans!
            for _ in range(5):
                assert egress.local_only_thread_ids(eng) == frozenset({"t_lo_1"})
            assert len(select_scans) == 1

            # Same-connection write invalidates immediately
            with session_scope(eng) as db:
                db.add(ChatThreadRecord(id="t_lo_2", title="Private 2", setup_json=json.dumps({"local_only": True})))
                db.commit()
            after_same = egress.local_only_thread_ids(eng)
            assert after_same == frozenset({"t_lo_1", "t_lo_2"})
            assert len(select_scans) == 2

            # Cross-connection write (separate sqlite3 connection -> PRAGMA data_version bumps!)
            raw = sqlite3.connect(str(db_path))
            try:
                raw.execute(
                    "UPDATE chatthreadrecord SET setup_json = ? WHERE id = ?",
                    (json.dumps({"local_only": True}), "t_pub_1"),
                )
                raw.commit()
            finally:
                raw.close()
            after_cross = egress.local_only_thread_ids(eng)
            assert after_cross == frozenset({"t_lo_1", "t_lo_2", "t_pub_1"})
            assert len(select_scans) == 3

            # Fail closed on DB error (dropping table invalidates via schema_version -> None!)
            with eng.begin() as conn:
                conn.execute(sa_text("DROP TABLE chatthreadrecord"))
            assert egress.local_only_thread_ids(eng) is None
        finally:
            event.remove(eng, "before_cursor_execute", _spy)
    finally:
        eng.dispose()


def test_perf5_fabric_recall_dedupes_local_only_call_and_graph_projects_session_cols(
    tmp_path: Path, monkeypatch
):
    eng = make_engine(tmp_path / "perf5_fab.db")
    init_db(eng)
    try:
        idx = SearchIndex(eng)
        idx.sync_thread("t1", "chat", "Tax note", "", [{"role": "user", "content": "Hartley basis note"}])
        with session_scope(eng) as db:
            db.add(
                Session(
                    id="s_lo",
                    task="Private run",
                    summary="Secret summary",
                    options_json=json.dumps({"local_only": True}),
                )
            )
            db.add(
                Session(
                    id="s_pub",
                    task="Public run",
                    summary="Normal summary",
                    options_json=json.dumps({"local_only": False}),
                )
            )
            db.commit()

        # Fake learning returning a lesson so BOTH _lessons and _chats need local_only_thread_ids
        fake_lesson = SimpleNamespace(
            id="les_1",
            text="Hartley basis lesson",
            weight=1.0,
            source="preference",
            evidence_json="[]",
            scope="",
        )
        learning = SimpleNamespace(lessons=lambda **kw: [fake_lesson])
        fab = MemoryFabric(learning=learning, search=idx, engine=eng, embedder=MockEmbedder())

        lo_calls = 0
        real_lo = egress.local_only_thread_ids

        def _counting_lo(engine):
            nonlocal lo_calls
            lo_calls += 1
            return real_lo(engine)

        monkeypatch.setattr(egress, "local_only_thread_ids", _counting_lo)
        with egress.local_only_scope(False):
            fab.recall("Hartley basis", sources=["lessons", "chats"], k=6)
        assert lo_calls == 1, f"expected 1 local_only_thread_ids call per recall, got {lo_calls}"

        # memory/graph.py:_local_only_sets projects ONLY Session.id and Session.options_json
        session_sqls: list[str] = []

        def _spy(_conn, _cursor, stmt, *_a):
            low = stmt.lower()
            if "from session" in low:
                session_sqls.append(low)

        event.listen(eng, "before_cursor_execute", _spy)
        try:
            _lt, ls, _lr = _local_only_sets(eng)
        finally:
            event.remove(eng, "before_cursor_execute", _spy)
        assert ls == frozenset({"s_lo"})
        assert session_sqls
        assert all("summary" not in s and "used_json" not in s for s in session_sqls)
    finally:
        eng.dispose()


# =============================================================================
# PERF-7 (memory slice): lazy core._numpy import in embeddings & retrieval
# =============================================================================


def test_perf7_memory_embeddings_and_retrieval_do_not_eagerly_import_numpy():
    code = (
        "import sys; "
        "import iron_jarvis.memory.embeddings; "
        "import iron_jarvis.memory.retrieval; "
        "print('numpy' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    assert out.stdout.strip().splitlines()[-1] == "False"
