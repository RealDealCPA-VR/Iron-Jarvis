"""Focused regression tests for Phase 2 optimizations S3 and S5.

S3: Persistent ``(path, mtime_ns, size)`` SQLite text cache for FileSearchService
    & elimination of triple extraction across index + semantic + snippet + content.
S5:
  (a) Lazy-by-default cached stdio MCP servers (0 spawns at boot, spawns on first call)
  (b) Boot retry reuses the live probed client (1 spawn, not 2)
  (c) Pinned ``uvx`` direct binary resolution (``pkg==ver`` and ``--from pkg==ver cmd``)
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.filesearch.cache import DEFAULT_CACHE_FILENAME, FileTextCache
from iron_jarvis.filesearch.defaults import FolderPlan
from iron_jarvis.filesearch.service import (
    MAX_FILE_BYTES,
    FileSearchService,
    SearchNotes,
)
from iron_jarvis.mcp import direct_launch as dl
from iron_jarvis.mcp import resilience
from iron_jarvis.mcp.client import FakeTransport, StdioTransport
from iron_jarvis.mcp.tools import (
    close_tools_clients,
    forget_live_client,
    forget_load_record,
    live_client,
    load_status,
    mcp_tools,
    reload_pack,
)
from iron_jarvis.memory.embeddings import MockEmbedder

STDIO_FIXTURE = str(Path(__file__).parent / "fixtures" / "stdio_mcp_server_v1291.py")


# =========================================================================== #
# S3: FileSearch persistent SQLite text cache & single extraction pass
# =========================================================================== #


def test_s3_single_extraction_across_index_semantic_snippet_and_content_and_persists(
    tmp_path: Path, monkeypatch
):
    """Indexing + semantic search (with snippet read) + content search extracts
    each PDF/DOCX/XLSX exactly ONCE (not 3x), survives a fresh FileSearchService
    instance via SQLite, and invalidates immediately when mtime/content changes."""
    root = tmp_path / "docs"
    root.mkdir()
    state = tmp_path / "state"
    state.mkdir()

    pdf = root / "k1_2025.pdf"
    docx = root / "engagement.docx"
    xlsx = root / "trial_balance.xlsx"
    txt = root / "memo.txt"

    pdf.write_bytes(b"%PDF-1.7\noriginal-pdf")
    docx.write_bytes(b"PK\x03\x04original-docx")
    xlsx.write_bytes(b"PK\x03\x04original-xlsx")
    txt.write_text("Partner distribution alpha_token\n", encoding="utf-8")

    extracted: dict[str, str] = {
        pdf.name: "Schedule K-1 alpha_token ordinary income 42500",
        docx.name: "Engagement letter alpha_token tax preparation",
        xlsx.name: "Trial balance alpha_token cash 100000",
    }
    calls: dict[str, int] = {}

    import iron_jarvis.documents as docs_pkg

    def counting_extract(p: Path) -> str:
        name = Path(p).name
        calls[name] = calls.get(name, 0) + 1
        return extracted[name]

    monkeypatch.setattr(docs_pkg, "extract_text", counting_extract)

    # 1. Index + semantic search (builds embeddings + fetches top snippets) +
    #    content search on the same service -> each doc extracted ONCE, never 3x.
    svc1 = FileSearchService([root], embedder=MockEmbedder(), cache_dir=state)
    assert svc1.index() == 4
    sem_hits = svc1.search_semantic("Schedule K-1 ordinary income alpha_token", k=4)
    assert sem_hits and any("k1_2025.pdf" in h["path"] for h in sem_hits)
    content_hits = svc1.search_content("alpha_token")
    assert len(content_hits) == 4
    assert calls == {pdf.name: 1, docx.name: 1, xlsx.name: 1}
    assert (state / DEFAULT_CACHE_FILENAME).is_file()

    # 2. Fresh FileSearchService instance (simulates daemon restart): hits the
    #    persistent SQLite cache -> ZERO additional calls to extract_text!
    svc2 = FileSearchService([root], embedder=MockEmbedder(), cache_dir=state)
    hits2 = svc2.search_content("alpha_token")
    assert len(hits2) == 4
    sem_hits2 = svc2.search_semantic("Engagement letter tax preparation", k=3)
    assert sem_hits2
    assert calls == {pdf.name: 1, docx.name: 1, xlsx.name: 1}

    # 3. Mutate pdf content & mtime -> cache invalidates immediately and
    #    re-extracts ONLY the modified PDF (once).
    extracted[pdf.name] = "Schedule K-1 updated_beta_token amended return"
    pdf.write_bytes(b"%PDF-1.7\nupdated-pdf-with-new-bytes")
    st = pdf.stat()
    os.utime(pdf, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

    updated_hits = svc2.search_content("updated_beta_token")
    assert len(updated_hits) == 1 and Path(updated_hits[0]["path"]).name == pdf.name
    assert calls == {pdf.name: 2, docx.name: 1, xlsx.name: 1}

    # 4. A third fresh service sees the updated cached text with 0 extractions.
    svc3 = FileSearchService([root], cache_dir=state)
    hits3 = svc3.search_content("updated_beta_token")
    assert len(hits3) == 1
    assert calls == {pdf.name: 2, docx.name: 1, xlsx.name: 1}

    # 5. Zero dangling file handles on Windows: cache_dir deletes cleanly.
    shutil.rmtree(state)
    assert not state.exists()


def test_s3_cold_semantic_search_without_prior_index_extracts_once(tmp_path: Path, monkeypatch):
    """Calling search_semantic directly on a cold service (without calling
    index() first) still extracts each document only ONCE."""
    root = tmp_path / "docs"
    root.mkdir()
    pdf = root / "return.pdf"
    pdf.write_bytes(b"%PDF-1.7\ncontent")

    count = {"n": 0}
    import iron_jarvis.documents as docs_pkg

    def counting_extract(p: Path) -> str:
        count["n"] += 1
        return "Form 1040 adjusted gross income refund calculation"

    monkeypatch.setattr(docs_pkg, "extract_text", counting_extract)

    # Plain in-memory LRU fallback (no cache_dir passed).
    svc = FileSearchService([root], embedder=MockEmbedder())
    hits = svc.search_semantic("adjusted gross income", k=2)
    assert len(hits) == 1
    assert "adjusted gross income" in hits[0]["text"]
    assert count["n"] == 1


def test_s3_lru_pruning_and_corrupt_db_recovery(tmp_path: Path):
    """SQLite cache enforces bounded rows/bytes via LRU pruning and recovers
    gracefully if the database file is corrupted on disk."""
    db_path = tmp_path / "filesearch_cache.db"
    cache = FileTextCache(db_path=db_path, max_rows=5, max_disk_bytes=1024 * 1024)

    with cache.session():
        for i in range(12):
            cache.put(tmp_path / f"f{i}.txt", 1000 + i, 50, f"payload-{i}-" + ("x" * 100))
            time.sleep(0.002)

    with sqlite3.connect(str(db_path)) as conn:
        row_count = conn.execute("SELECT COUNT(*) FROM file_text_cache").fetchone()[0]
    assert row_count <= 5

    # Corrupt the DB file with non-SQLite garbage: searches must never crash.
    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.txt").write_text("survivor_needle\n", encoding="utf-8")
    db_path.write_bytes(b"NOT A VALID SQLITE DATABASE" * 50)

    svc = FileSearchService([root], cache_path=db_path)
    hits = svc.search_content("survivor_needle")
    assert len(hits) == 1 and "survivor_needle" in hits[0]["text"]


def test_s3_folder_plan_auto_discovers_state_home_and_preserves_c7_guards(tmp_path: Path):
    """FolderPlan-wired FileSearchService (platform.py shape) automatically
    stores its cache in <config.home>/filesearch_cache.db, while keeping C7's
    75 MiB cap and binary NUL sniff intact."""
    home = tmp_path / "home"
    home.mkdir()
    docs = tmp_path / "client_docs"
    docs.mkdir()
    (docs / "ledger.txt").write_text("revenue_marker 999\n", encoding="utf-8")
    (docs / "blob.bin").write_bytes(b"\x89PNG\x00\x00revenue_marker")
    oversize = docs / "huge.log"
    with open(oversize, "wb") as fh:
        fh.seek(MAX_FILE_BYTES)
        fh.write(b"revenue_marker\n")

    cfg = SimpleNamespace(home=str(home), search_roots=[str(docs)], chat_files_root="")
    plan = FolderPlan(cfg, engine=None)
    svc = FileSearchService(plan.search, meaning_roots=plan.meaning)
    assert svc._text_cache.db_path == home / DEFAULT_CACHE_FILENAME

    notes = SearchNotes()
    hits = svc.search_content("revenue_marker", notes=notes)
    assert len(hits) == 1 and Path(hits[0]["path"]).name == "ledger.txt"
    assert notes.oversize == 1
    assert (home / DEFAULT_CACHE_FILENAME).is_file()
    shutil.rmtree(home)


# =========================================================================== #
# S5(a): Lazy-by-default cached stdio MCP servers
# =========================================================================== #


def test_s5a_cached_stdio_mcp_starts_lazily_and_spawns_on_first_tool_call(
    tmp_path: Path, monkeypatch
):
    """A stdio MCP server with a fresh tool cache defaults to lazy activation:
    0 spawns at boot, spawns ONCE on first tool call, and respects explicit
    opt-outs (lazy=False, eager=True, always_on=True, and reload_pack)."""
    home = tmp_path / "home"
    name = "s5a_stdio"
    cfg = {
        "name": name,
        "command": sys.executable,
        "args": [STDIO_FIXTURE],
    }

    # 1. First boot (no cache yet): connects eagerly once and populates tool cache.
    first_tools = mcp_tools([cfg], home=home)
    try:
        assert len(first_tools) == 5
        assert first_tools[0].client.transport.spawn_count == 1
        assert resilience.cache_path(home, name).is_file()
    finally:
        close_tools_clients(first_tools)
        forget_live_client(name)
        forget_load_record(name)

    # 2. Second boot (fresh cache on disk, NO explicit lazy key):
    #    lazy by default -> 0 spawns at boot, pid is None, tools registered!
    assert resilience.is_lazy(cfg) is True
    lazy_tools = mcp_tools([cfg], home=home)
    try:
        assert len(lazy_tools) == 5
        transport = lazy_tools[0].client.transport
        assert isinstance(transport, StdioTransport)
        assert transport.spawn_count == 0, "cached stdio MCP must not spawn at boot"
        assert transport.pid is None
        assert load_status(name)["state"] == "ok"

        # 3. First tool call spawns the process ONCE and returns the real answer.
        out = asyncio.run(lazy_tools[0].client.call_tool("echo", {"text": "hello-lazy"}))
        assert transport.spawn_count == 1
        assert out["content"][0]["text"] == "hello-lazy"
    finally:
        close_tools_clients(lazy_tools)
        forget_live_client(name)
        forget_load_record(name)

    # 4. Explicit opt-outs force eager boot spawn.
    for opt_out in (
        {"lazy": False},
        {"lazy": "false"},
        {"eager": True},
        {"always_on": True},
    ):
        assert resilience.is_lazy({**cfg, **opt_out}) is False

    eager_tools = mcp_tools([{**cfg, "lazy": False}], home=home)
    try:
        assert eager_tools[0].client.transport.spawn_count == 1
    finally:
        close_tools_clients(eager_tools)
        forget_live_client(name)
        forget_load_record(name)

    # 5. Non-stdio (HTTP) and injected transport_obj stay eager unless lazy=True.
    assert resilience.is_lazy({"name": "h", "transport": "http", "url": "https://x"}) is False
    assert resilience.is_lazy({"name": "h", "transport": "http", "url": "https://x", "lazy": True}) is True
    assert resilience.is_lazy({"name": "f", "command": "x", "transport_obj": FakeTransport()}) is False

    # 6. Explicit reload_pack ALWAYS connects live instead of serving stale cache.
    app = create_app(str(tmp_path / "reload_root"))
    platform = app.state.platform
    platform.config.mcp_servers.append(cfg)
    resilience.save_specs(platform.config.home, cfg, [{"name": "stale_tool"}])
    try:
        res = reload_pack(platform, name, home=platform.config.home)
        assert res["ok"] is True
        assert res["tools_loaded"] == 5
        assert live_client(name).transport.spawn_count == 1
    finally:
        close_tools_clients([platform.registry.get(n) for n in platform.registry.mcp_names(name)])
        forget_live_client(name)
        forget_load_record(name)


def test_s5a_stale_tool_cache_expires_after_ttl(tmp_path: Path):
    """A cached tool catalog older than CACHE_TTL_S returns None so it refreshes."""
    home = tmp_path / "home"
    cfg = {"name": "aged", "command": "npx", "args": ["-y", "pkg"]}
    resilience.save_specs(home, cfg, [{"name": "t1"}])
    p = resilience.cache_path(home, "aged")
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["at"] = time.time() - resilience.CACHE_TTL_S - 60.0
    p.write_text(json.dumps(doc), encoding="utf-8")
    assert resilience.load_specs(home, cfg) is None


# =========================================================================== #
# S5(b): Boot retry reuses the live probed client (1 spawn, not 2)
# =========================================================================== #


def test_s5b_retry_failed_packs_reuses_live_probed_client_single_spawn(
    tmp_path: Path, monkeypatch
):
    """When background retry succeeds in connecting/probing an MCP client, it
    adopts that EXACT live client instead of closing it and re-spawning a 2nd copy."""
    app = create_app(str(tmp_path / "root"))
    platform = app.state.platform
    name = "s5b_retry"

    created: list[StdioTransport] = []
    attempt = {"n": 0}
    real_build = __import__("iron_jarvis.mcp.tools", fromlist=["_build_transport"])._build_transport

    def flaky_build(cfg, secret_resolver):
        attempt["n"] += 1
        if attempt["n"] == 1:
            raise RuntimeError("transient boot failure")
        t = real_build(cfg, secret_resolver)
        created.append(t)
        return t

    monkeypatch.setattr("iron_jarvis.mcp.tools._build_transport", flaky_build)
    announced = []
    monkeypatch.setattr("iron_jarvis.mcp.tools._publish_pack_failed", lambda p, b: announced.append(p))

    platform.config.mcp_servers.append(
        {"name": name, "command": sys.executable, "args": [STDIO_FIXTURE]}
    )

    slept: list[float] = []

    async def fake_sleep(s: float) -> None:
        slept.append(s)

    try:
        done = asyncio.run(resilience.retry_failed_packs(platform, [name], sleep=fake_sleep))
        assert done == {name: True}
        assert slept == [10.0, 30.0]
        assert announced == [], "failed retry attempt must stay silent"
        assert len(created) == 1, "must reuse the live probed transport (1 spawn, not 2)"
        assert created[0].spawn_count == 1
        client = live_client(name)
        assert client is not None and client.closed is False
        assert client.transport is created[0]
        registered_tool = platform.registry.get(f"mcp__{name}__echo")
        assert registered_tool is not None
        assert registered_tool.client is client
        out = asyncio.run(client.call_tool("echo", {"text": "reused"}))
        assert out["content"][0]["text"] == "reused"
        assert created[0].spawn_count == 1, "live reused process answered without respawn"
    finally:
        close_tools_clients([platform.registry.get(n) for n in platform.registry.mcp_names(name)])
        forget_live_client(name)
        forget_load_record(name)


# =========================================================================== #
# S5(c): Pinned uvx direct binary resolution
# =========================================================================== #


def _make_fake_uv_env(prefix: Path, pkg: str, version: str, *, exe_name: str | None = None) -> Path:
    bin_name = exe_name or pkg
    (prefix / "Scripts").mkdir(parents=True, exist_ok=True)
    (prefix / "pyvenv.cfg").write_text("home = C:\\Python312\n", encoding="utf-8")
    exe = prefix / "Scripts" / f"{bin_name}.exe"
    exe.write_bytes(b"MZ")
    dist = pkg.replace("-", "_")
    (prefix / "Lib" / "site-packages" / f"{dist}-{version}.dist-info").mkdir(
        parents=True, exist_ok=True
    )
    return exe


@pytest.mark.skipif(os.name != "nt", reason="direct_launch is Windows-only")
def test_s5c_pinned_uvx_resolves_directly_from_cache_and_tool_dirs_and_falls_back(
    tmp_path: Path, monkeypatch
):
    """Pinned uvx specs (``pkg==ver`` and ``--from pkg==ver cmd``) resolve
    directly to the cached entry-point binary without needing a prior launcher
    ask, and fall back cleanly to normal uvx when uncached or mismatched."""
    monkeypatch.delenv(dl.ENV_SWITCH, raising=False)
    home = tmp_path / "home"
    dl.set_state_dir(home, ask=False)
    try:
        uv_cache = tmp_path / "uv-cache"
        uv_tools = tmp_path / "uv-tools"
        env = {
            "PATH": "C:\\Windows\\System32",
            "UV_CACHE_DIR": str(uv_cache),
            "UV_TOOL_DIR": str(uv_tools),
            "APPDATA": str(tmp_path / "empty-appdata"),
            "LOCALAPPDATA": str(tmp_path / "empty-localappdata"),
        }

        # 1. Uncached pinned spec falls back cleanly to normal uvx.
        s_plain = dl.parse("C:/u/uvx.exe", ["mcp-server-fetch==2026.1.1", "--port", "9"], env=env)
        assert s_plain is not None and s_plain.pinned is True and s_plain.fresh is False
        plan, why = dl.plan(s_plain)
        assert plan is None and "not been asked" in why

        # 2. Populate uv's archive-v0 cache with matching version -> resolves directly!
        exe1 = _make_fake_uv_env(
            uv_cache / "archive-v0" / "abc123", "mcp-server-fetch", "2026.1.1"
        )
        plan, why = dl.plan(s_plain)
        assert why == "" and plan is not None
        assert plan.argv == (str(exe1), "--port", "9")
        assert plan.version == "2026.1.1"

        # 3. Pinned ``--from pkg==ver cmd`` (both space and ``=`` forms) resolves
        #    distinct entry-point binary directly from uv's archive cache!
        exe_cli = _make_fake_uv_env(
            uv_cache / "archive-v0" / "def456", "acme-mcp-pkg", "1.4.2", exe_name="acme-srv"
        )
        for args in (
            ["--from", "acme-mcp-pkg==1.4.2", "acme-srv", "--flag"],
            ["--from=acme-mcp-pkg==1.4.2", "acme-srv", "--flag"],
            ["--from", "acme-mcp-pkg@1.4.2", "acme-srv", "--flag"],
        ):
            s_from = dl.parse("C:/u/uvx.exe", args, env=env)
            assert s_from is not None and s_from.entry == "acme-srv" and s_from.pinned
            p_from, w_from = dl.plan(s_from)
            assert w_from == "" and p_from is not None
            assert p_from.argv == (str(exe_cli), "--flag")

        # 4. Unpinned ``--from`` still defers to uvx (never guesses).
        assert dl.parse("C:/u/uvx.exe", ["--from", "acme-mcp-pkg", "acme-srv"], env=env) is None
        assert dl.parse("C:/u/uvx.exe", ["--from", "acme-mcp-pkg@latest", "acme-srv"], env=env) is None

        # 5. Version mismatch in cache falls back cleanly to normal uvx.
        s_other = dl.parse("C:/u/uvx.exe", ["mcp-server-fetch==9.9.9"], env=env)
        assert dl.plan(s_other)[0] is None

        # 6. Pinned spec installed in UV_TOOL_DIR resolves directly too.
        tool_exe = _make_fake_uv_env(uv_tools / "tool-pack", "tool-pack", "2.0.0")
        s_tool = dl.parse("C:/u/uvx.exe", ["tool-pack==2.0.0", "--go"], env=env)
        p_tool, w_tool = dl.plan(s_tool)
        assert w_tool == "" and p_tool is not None
        assert p_tool.argv == (str(tool_exe), "--go")

        # 7. A failed probed direct start respects FAILED_HOLD_S.
        dl.note_direct_failed(s_plain, "crashed", now=10_000.0)
        assert dl.plan(s_plain, now=10_000.0 + 60.0)[0] is None
        assert dl.plan(s_plain, now=10_000.0 + dl.FAILED_HOLD_S + 1.0)[0] is not None
    finally:
        dl.set_state_dir(None)
