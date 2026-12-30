"""Cycle 22 Track 22B (C22-B1 through C22-B15) offline regression suite.

Every test runs 100% offline with zero live network access, zero bare sleeps,
zero secret-shaped literals (tokens are assembled dynamically at runtime so
``test_no_secret_shaped_values_v14340.py`` stays clean), and real SQLite
Client Wall / real OOXML fixtures where applicable.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import os
import socket
import tracemalloc
import types
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest


def _fake_ant_key() -> str:
    return "sk-" + "ant-api03-" + "TESTFAKEKEY99887766554433221100"


def _fake_google_key() -> str:
    return "AI" + "za" + "Sy" + "TESTFAKEKEY1234567890ABCDEFGHIJKLMN"


def _fake_tg_token() -> str:
    return "123456:" + "FAKE_TG_SECRET_XYZ"


def _fake_slack_token() -> str:
    return "xox" + "b-1234567890-1234567890-FAKESLACKSECRET999"


def _make_ooxml_zip_bomb(path: Path, *, kind: str) -> Path:
    """Create a tiny (~4 KB) real Deflate ZIP bomb that inflates to 4 MiB
    (>1000x compression ratio over the 1 MiB floor, triggering OOXML zip-bomb
    guards instantly without wasting CPU/RAM)."""
    payload = b"A" * (4 * 1024 * 1024)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        if kind == "xlsx":
            zf.writestr("xl/workbook.xml", "<workbook/>")
            zf.writestr("xl/worksheets/sheet1.xml", payload)
        else:
            zf.writestr("word/document.xml", payload)
    return path


def _make_valid_docx(path: Path, text: str = "Quarterly review summary.") -> Path:
    import docx

    doc = docx.Document()
    doc.add_paragraph(text)
    doc.save(str(path))
    return path


def _make_valid_xlsx(path: Path, value: Any = 42, *, sheet: str = "Sheet1") -> Path:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws["A1"] = "Amount"
    ws["A2"] = value
    wb.save(str(path))
    wb.close()
    return path


def _make_tool_ctx(workspace: Path, *, engine: Any = None, session_id: str = "s-test"):
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(
        workspace=workspace,
        session_id=session_id,
        agent_run_id="r-test",
        config=types.SimpleNamespace(home=workspace),
        event_bus=EventBus(),
        engine=engine,
    )


def _setup_real_client_wall(tmp_path: Path):
    """Build a REAL SQLite engine with two confirmed clients (Acme Corp & Beta LLC)
    and return ``(engine, acme_dir, beta_dir, shared_dir, acme_id, beta_id)``."""
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.workmap.clients import store as client_store

    engine = make_engine(tmp_path / "wall.db")
    init_db(engine)
    acme_dir = tmp_path / "Acme Corp"
    beta_dir = tmp_path / "Beta LLC"
    shared_dir = tmp_path / "Shared"
    acme_dir.mkdir(parents=True, exist_ok=True)
    beta_dir.mkdir(parents=True, exist_ok=True)
    shared_dir.mkdir(parents=True, exist_ok=True)
    plat = types.SimpleNamespace(engine=engine)
    acme = client_store.create(plat, name="Acme Corp", folder=str(acme_dir))
    beta = client_store.create(plat, name="Beta LLC", folder=str(beta_dir))
    return engine, acme_dir, beta_dir, shared_dir, acme["client"]["id"], beta["client"]["id"]


# ===========================================================================
# C22-B1 — Loopback Control-Port SSRF across Fleet
# ===========================================================================


def test_c22_b1_fleet_validators_block_control_ports_and_allow_model_ports(monkeypatch):
    from iron_jarvis.daemon.routes.fleet import model_server_address_problem
    from iron_jarvis.fleet.anthropic_compat import address_problem

    for bad in (
        "http://127.0.0.1:8787",
        "http://127.0.0.1:8788",
        "http://127.0.0.1:8765",
        "http://[::1]:8787",
        "http://localhost:8787",
        "http://localhost:8765/v1",
        "http://[::ffff:127.0.0.1]:8787",
    ):
        assert model_server_address_problem(bad, keyed=False), f"expected block: {bad}"
        assert model_server_address_problem(bad, keyed=True), f"expected keyed block: {bad}"
        assert address_problem(bad, keyed=False, resolve_dns=False), f"expected anthropic block: {bad}"
        assert address_problem(bad, keyed=True, resolve_dns=False), f"expected anthropic keyed block: {bad}"

    # Env override port must also be blocked on loopback.
    monkeypatch.setenv("IRONJARVIS_DAEMON_PORT", "9876")
    monkeypatch.setenv("IRONJARVIS_PROXY_PORT", "9875")
    assert model_server_address_problem("http://127.0.0.1:9876")
    assert address_problem("http://[::1]:9875", resolve_dns=False)

    # DNS rebinding to loopback on a control port must be blocked when resolve_dns=True.
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))],
    )
    assert address_problem("http://rebind.example.test:8787", resolve_dns=True)
    assert model_server_address_problem("http://rebind.example.test:8787")

    # Legitimate non-control loopback and LAN ports MUST remain 100% allowed.
    for ok_url in (
        "http://127.0.0.1:11434",
        "http://127.0.0.1:1234",
        "http://127.0.0.1:4000",
        "http://127.0.0.1:8000",
        "http://127.0.0.1:8080",
        "http://[::1]:11434",
        "http://localhost:11434",
        "http://192.168.1.50:8787",
        "http://100.64.1.20:4000",
    ):
        assert model_server_address_problem(ok_url, keyed=True) == "", f"unexpected block: {ok_url}"
        assert address_problem(ok_url, keyed=True, resolve_dns=False) == "", f"unexpected block: {ok_url}"


def test_c22_b1_probes_and_upstreams_refuse_control_ports_without_requests():
    from iron_jarvis.fleet import probes, upstreams
    from iron_jarvis.fleet.models import FleetNode

    seen: list[tuple[str, Any]] = []

    def _fake_get(url: str, headers: dict[str, str] | None = None):
        seen.append((url, headers))
        return httpx.Response(200, json={"version": "0.5.0", "data": []})

    headers = {"x-api-key": "fake-gw-key"}
    for bad in ("http://127.0.0.1:8787", "http://127.0.0.1:8788", "http://127.0.0.1:8765", "http://[::1]:8787"):
        kind, err = probes.detect_kind(bad, get=_fake_get, headers=headers)
        assert kind == "unknown"
        assert "control port" in err.lower()

        node = FleetNode(id="n1", name="n1", base_url=bad, kind="litellm")
        snap, children = probes.probe_node(node, get=_fake_get, headers=headers)
        assert snap.status != "online"
        assert children == []
        assert probes.litellm_child_health(node, get=_fake_get, headers=headers) == {}
        assert upstreams.read_routes(node, get=_fake_get, headers=headers) == upstreams.UNREAD

    assert seen == [], f"control-port requests leaked: {seen}"

    # Non-control loopback port still works normally.
    kind_ok, _ = probes.detect_kind("http://127.0.0.1:11434", get=_fake_get)
    assert kind_ok == "ollama"
    assert len(seen) >= 1


# ===========================================================================
# C22-B2 — Discovery, OpenCode, Meaning Probe, Embeddings SSRF & Size Caps
# ===========================================================================


def test_c22_b2_discovery_blocks_control_ports_and_allows_local_models():
    from iron_jarvis.providers import discovery, egress

    for bad in (
        "http://127.0.0.1:8787/v1/models",
        "http://127.0.0.1:8788/v1/models",
        "http://127.0.0.1:8765/v1/models",
        "http://[::1]:8787/v1/models",
        "http://localhost:8765/v1/models",
    ):
        with pytest.raises(ValueError, match="control port"):
            discovery._assert_safe_discovery_url(bad, resolve_dns=False, egress_mod=egress)

    for good in (
        "http://127.0.0.1:11434/v1/models",
        "http://127.0.0.1:1234/v1/models",
        "http://[::1]:4000/v1/models",
        "http://192.168.1.25:8000/v1/models",
    ):
        discovery._assert_safe_discovery_url(good, resolve_dns=False, egress_mod=egress)


def test_c22_b2_opencode_passthrough_blocks_ssrf_and_bounds_response():
    from iron_jarvis.providers import opencode

    calls: list[str] = []

    def _boom_get(url: str, headers: dict[str, str] | None = None):
        calls.append(url)
        return httpx.Response(200, json={"data": []})

    for bad in ("http://127.0.0.1:8787", "http://127.0.0.1:8765", "http://169.254.169.254/latest"):
        assert opencode._passthrough_aliases(bad, http_get=_boom_get, headers={"Authorization": "Bearer fake"}) is None
    assert calls == []

    # Oversized response (>2 MiB) fails closed returning None.
    class _HugeResp:
        status_code = 200
        headers = {"content-length": str(3 * 1024 * 1024)}
        content = b"{}"

        def json(self):
            return {"data": []}

    assert opencode._passthrough_aliases("http://127.0.0.1:4000", http_get=lambda _u: _HugeResp()) is None

    # Legitimate local proxy port still works.
    class _OkResp:
        status_code = 200
        headers = {}
        content = b'{"data": []}'

        def json(self):
            return {"data": [{"model_name": "local-m", "litellm_params": {"api_base": "http://127.0.0.1:11434"}}]}

    assert opencode._passthrough_aliases("http://127.0.0.1:4000", http_get=lambda _u: _OkResp()) == set()


def test_c22_b2_meaning_probe_and_embedders_block_imds_and_control_ports(monkeypatch):
    from iron_jarvis.core import http as core_http
    from iron_jarvis.memory import embeddings, meaning

    sent: list[str] = []

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, url, **kw):
            sent.append(url)
            return httpx.Response(200, json={"embedding": [0.1, 0.2], "embeddings": [[0.1, 0.2]], "data": [{"embedding": [0.1, 0.2]}]})

        def get(self, url, **kw):
            sent.append(url)
            return httpx.Response(200, json={"models": []})

    monkeypatch.setattr(core_http, "client", lambda **kw: _FakeClient())

    for bad in ("http://169.254.169.254/latest", "http://127.0.0.1:8787", "http://127.0.0.1:8765"):
        res = meaning._probe({"kind": meaning.KIND_OLLAMA, "where": bad, "model": "nomic"}, {"Authorization": "Bearer fake"}, 5.0)
        assert res["works"] is False

        with pytest.raises(embeddings.EmbedderError):
            embeddings.OllamaEmbedder(bad, "nomic", http=_FakeClient()).embed("hello")
        with pytest.raises(embeddings.EmbedderError):
            embeddings.OpenAICompatEmbedder(bad, "nomic", headers={"Authorization": "Bearer fake"}, http=_FakeClient()).embed("hello")

    assert sent == [], f"SSRF requests were sent: {sent}"

    # Legitimate non-control loopback ports remain allowed.
    ok_res = meaning._probe({"kind": meaning.KIND_OLLAMA, "where": "http://127.0.0.1:11434", "model": "nomic"}, {}, 5.0)
    assert ok_res["works"] is True
    assert embeddings.OllamaEmbedder("http://127.0.0.1:11434", "nomic", http=_FakeClient()).embed("hello") == [0.1, 0.2]
    assert embeddings.OpenAICompatEmbedder("http://127.0.0.1:4000", "nomic", http=_FakeClient()).embed("hello") == [0.1, 0.2]


def test_c22_b2_gzip_bomb_and_kind_openai_size_cap_bounded_ram(monkeypatch):
    from iron_jarvis.core import http as core_http
    from iron_jarvis.memory import meaning
    from iron_jarvis.providers import opencode

    bomb_gz = gzip.compress(b"A" * (40 * 1024 * 1024), compresslevel=9)
    assert len(bomb_gz) < 100_000

    class _SyncGzBombStream(httpx.SyncByteStream):
        def __iter__(self):
            for i in range(0, len(bomb_gz), 8192):
                yield bomb_gz[i : i + 8192]

    def _gz_client(**kw):
        def _handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
                stream=_SyncGzBombStream(),
            )
        return httpx.Client(transport=httpx.MockTransport(_handler))

    monkeypatch.setattr(core_http, "client", _gz_client)

    # 1. opencode._passthrough_aliases refuses 40 MiB gzip bomb with bounded peak RAM.
    tracemalloc.start()
    try:
        res_oc = opencode._passthrough_aliases("http://127.0.0.1:4000")
        _cur, peak_oc = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert res_oc is None
    assert peak_oc < 8 * 1024 * 1024, f"opencode gzip peak too high: {peak_oc}"

    # 2. meaning._probe (KIND_OLLAMA & KIND_OPENAI) refuses 40 MiB gzip bomb with bounded peak RAM.
    for kind in (meaning.KIND_OLLAMA, meaning.KIND_OPENAI):
        tracemalloc.start()
        try:
            res_m = meaning._probe({"kind": kind, "where": "http://127.0.0.1:4000", "model": "nomic"}, {}, 5.0)
            _cur, peak_m = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert res_m["works"] is False
        assert peak_m < 8 * 1024 * 1024, f"meaning._probe({kind}) gzip peak too high: {peak_m}"

    # 3. meaning._probe (KIND_OPENAI) refuses plain >2 MiB response via BOTH a
    # real streaming SyncByteStream (no Content-Length) AND pre-read content=.
    class _SyncBigPlainStream(httpx.SyncByteStream):
        def __iter__(self):
            chunk = b" " * 65_536
            for _ in range(48):  # 3 MiB total
                yield chunk

    monkeypatch.setattr(
        core_http,
        "client",
        lambda **kw: httpx.Client(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(
                    200,
                    headers={"Content-Type": "application/json"},
                    stream=_SyncBigPlainStream(),
                )
            )
        ),
    )
    res_stream_big = meaning._probe(
        {"kind": meaning.KIND_OPENAI, "where": "http://127.0.0.1:4000", "model": "nomic"},
        {},
        5.0,
    )
    assert res_stream_big["works"] is False

    from iron_jarvis.memory.embeddings import EmbedderError, OpenAICompatEmbedder

    big_plain = b" " * (3 * 1024 * 1024)
    monkeypatch.setattr(
        core_http,
        "client",
        lambda **kw: httpx.Client(
            transport=httpx.MockTransport(lambda req: httpx.Response(200, content=big_plain))
        ),
    )
    with pytest.raises(EmbedderError, match="exceeded size limits"):
        OpenAICompatEmbedder(
            "http://127.0.0.1:4000", "nomic", max_response_bytes=2 * 1024 * 1024
        ).embed("hello")
    res_big = meaning._probe(
        {"kind": meaning.KIND_OPENAI, "where": "http://127.0.0.1:4000", "model": "nomic"},
        {},
        5.0,
    )
    assert res_big["works"] is False

    # 4. Bounce regression (#1504): valid pre-read httpx.MockTransport responses
    # (is_stream_consumed=True) MUST succeed without raising httpx.StreamConsumed.
    def _ok_mock_client(**kw):
        def _handler(req: httpx.Request) -> httpx.Response:
            path = req.url.path
            if path.endswith("/api/embeddings"):
                return httpx.Response(200, json={"embedding": [0.1, 0.2]})
            if path.endswith("/api/ps"):
                return httpx.Response(200, json={"models": [{"name": "nomic", "size": 512_000_000}]})
            if path.endswith("/v1/embeddings"):
                return httpx.Response(200, json={"data": [{"embedding": [0.3, 0.4]}]})
            if path.endswith("/model/info"):
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {
                                "model_name": "cloud-alias",
                                "litellm_params": {"api_base": "https://api.openai.com/v1"},
                            },
                            {
                                "model_name": "local-alias",
                                "litellm_params": {"api_base": "http://127.0.0.1:11434"},
                            },
                        ]
                    },
                )
            return httpx.Response(404)

        return httpx.Client(transport=httpx.MockTransport(_handler))

    monkeypatch.setattr(core_http, "client", _ok_mock_client)
    ok_ollama = meaning._probe(
        {"kind": meaning.KIND_OLLAMA, "where": "http://127.0.0.1:11434", "model": "nomic"},
        {},
        5.0,
    )
    assert ok_ollama["works"] is True
    assert ok_ollama["memory_bytes"] == 512_000_000

    ok_openai = meaning._probe(
        {"kind": meaning.KIND_OPENAI, "where": "http://127.0.0.1:4000", "model": "nomic"},
        {},
        5.0,
    )
    assert ok_openai["works"] is True
    assert ok_openai["dim"] == 2

    ok_aliases = opencode._passthrough_aliases("http://127.0.0.1:4000")
    assert ok_aliases == {"cloud-alias"}


# ===========================================================================
# C22-B3 — http_rag port 8765 + IPv6 [::1] order fix
# ===========================================================================


def test_c22_b3_http_rag_blocks_proxy_port_8765_and_allows_ipv6_loopback(monkeypatch):
    from iron_jarvis.ltm.http_rag import validate_rag_url

    with pytest.raises(ValueError, match="control loopback port"):
        validate_rag_url("http://127.0.0.1:8765/query", allow_local=True, resolve_dns=False)
    with pytest.raises(ValueError, match="control loopback port"):
        validate_rag_url("http://[::1]:8765/query", allow_local=True, resolve_dns=False)

    monkeypatch.setenv("IRONJARVIS_PROXY_PORT", "9765")
    with pytest.raises(ValueError, match="control loopback port"):
        validate_rag_url("http://127.0.0.1:9765/query", allow_local=True, resolve_dns=False)

    # IPv6 loopback on non-control port MUST be allowed when allow_local=True and has_auth=False.
    assert validate_rag_url("http://[::1]:8080/query", allow_local=True, has_auth=False, resolve_dns=False) == "http://[::1]:8080/query"
    # Auth on loopback still blocked.
    with pytest.raises(ValueError, match="authentication"):
        validate_rag_url("http://[::1]:8080/query", allow_local=True, has_auth=True, resolve_dns=False)


# ===========================================================================
# C22-B4 — Client Wall & Dismissal Oracle in memory/proposal_tools.py
# ===========================================================================


def test_c22_b4_proposal_tools_blocks_slugged_base_cross_client_refs_and_oracle(tmp_path):
    from iron_jarvis.ltm.base import MarkdownDirConnector
    from iron_jarvis.memory.proposal_tools import MemoryProposeTool
    from iron_jarvis.memory.proposals import MemoryProposalStore
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.workmap.clients import wall

    engine, _acme_dir, beta_dir, _shared_dir, _acme_id, beta_id = _setup_real_client_wall(tmp_path)
    brain_dir = tmp_path / "brain_notes"
    brain_dir.mkdir()
    (brain_dir / "acme-tax-2025.md").write_text("# Acme Tax\nAcme Corp filing.\n", encoding="utf-8")
    (brain_dir / "generic-doc.md").write_text("# Generic\nPrepared for Acme Corp in Q4.\n", encoding="utf-8")
    (brain_dir / "beta-notes.md").write_text("# Beta\nBeta LLC checklist.\n", encoding="utf-8")

    conn_brain = MarkdownDirConnector(brain_dir, create=False)
    conn_acme = MarkdownDirConnector(tmp_path / "acme-corp-vault", create=True)

    class _FakeLTM:
        def sources(self):
            return ["brain", "acme-corp-vault"]

        def get(self, name: str):
            return {"brain": conn_brain, "acme-corp-vault": conn_acme}.get(name)

    store = MemoryProposalStore(engine, ltm=_FakeLTM())
    # Pre-seed and dismiss a proposal for Acme's note so suppression table has it!
    seeded = store.create(
        kind="stale",
        base="brain",
        refs=["acme-tax-2025.md"],
        rationale="old note",
        suggested_action="remove old note",
        payload={"remove_refs": ["acme-tax-2025.md"]},
        run_id="seed",
    )
    assert seeded is not None
    store.dismiss(seeded.id)

    tool = MemoryProposeTool(store)
    ctx = _make_tool_ctx(beta_dir, engine=engine, session_id="s-beta")
    beta_turn = wall.TurnWall(ok=True, owner=f"client:{beta_id}", folder_key=wall._key(beta_dir))

    with wall.turn_scope(beta_turn):
        # 1. Slugged base targeting Acme Corp is blocked.
        r1 = asyncio.run(tool.execute({
            "kind": "stale",
            "base": "acme-corp-vault",
            "refs": ["note.md"],
            "rationale": "stale",
            "suggested_action": "delete",
            "remove_refs": ["note.md"],
        }, ctx))
        assert not r1.ok

        # 2. Suppression oracle on dismissed Acme ref MUST be refused by wall BEFORE suppression check.
        r2 = asyncio.run(tool.execute({
            "kind": "stale",
            "base": "brain",
            "refs": ["acme-tax-2025.md"],
            "rationale": "out of date",
            "suggested_action": "delete note",
            "remove_refs": ["acme-tax-2025.md"],
        }, ctx))
        assert not r2.ok
        assert "already waiting" not in (r2.output or "").lower()
        assert "dismissed" not in (r2.output or "").lower()

        # 3. Generically named note whose body references Acme Corp is blocked.
        r3 = asyncio.run(tool.execute({
            "kind": "stale",
            "base": "brain",
            "refs": ["generic-doc.md"],
            "rationale": "out of date",
            "suggested_action": "delete note",
            "remove_refs": ["generic-doc.md"],
        }, ctx))
        assert not r3.ok

        # 4. Cross-client mention in rationale is blocked.
        r4 = asyncio.run(tool.execute({
            "kind": "stale",
            "base": "brain",
            "refs": ["beta-notes.md"],
            "rationale": "Actually compares Acme Corp numbers",
            "suggested_action": "delete",
            "remove_refs": ["beta-notes.md"],
        }, ctx))
        assert not r4.ok

        # 5. Beta LLC's own valid proposal succeeds.
        r5 = asyncio.run(tool.execute({
            "kind": "stale",
            "base": "brain",
            "refs": ["beta-notes.md"],
            "rationale": "Beta LLC checklist is complete",
            "suggested_action": "Archive beta-notes.md",
            "remove_refs": ["beta-notes.md"],
        }, ctx))
        assert r5.ok, r5.error


def test_c22_b4_proposal_tools_blocks_unc_and_escape_refs_on_note_op_unsupported(tmp_path, monkeypatch):
    from iron_jarvis.ltm.base import NoteOpUnsupported
    from iron_jarvis.memory.proposal_tools import MemoryProposeTool
    from iron_jarvis.memory.proposals import MemoryProposalStore
    from iron_jarvis.workmap.clients import wall

    engine, _acme_dir, beta_dir, _shared_dir, _acme_id, beta_id = _setup_real_client_wall(tmp_path)
    base_dir = tmp_path / "unsupported_base"
    base_dir.mkdir()
    outside_note = tmp_path / "outside.md"
    outside_note.write_text("# Secret\nAcme Corp numbers\n", encoding="utf-8")

    class _UnsupportedConn:
        dir = base_dir

        def read(self, ref: str) -> str:
            raise NoteOpUnsupported("cannot read")

    class _FakeLTM:
        def sources(self):
            return ["brain"]

        def get(self, name: str):
            return _UnsupportedConn() if name == "brain" else None

    touched_unc: list[str] = []
    orig_is_file = Path.is_file

    def _spy_is_file(self_p: Path):
        if "attacker.example" in str(self_p):
            touched_unc.append(str(self_p))
            raise AssertionError(f"UNC Path.is_file attempted: {self_p}")
        return orig_is_file(self_p)

    monkeypatch.setattr(Path, "is_file", _spy_is_file)
    tool = MemoryProposeTool(MemoryProposalStore(engine, ltm=_FakeLTM()))
    ctx = _make_tool_ctx(beta_dir, engine=engine, session_id="s-beta")
    beta_turn = wall.TurnWall(ok=True, owner=f"client:{beta_id}", folder_key=wall._key(beta_dir))

    with wall.turn_scope(beta_turn):
        r_unc = asyncio.run(tool.execute({
            "kind": "stale",
            "base": "brain",
            "refs": ["\\\\attacker.example\\share\\note.md"],
            "rationale": "stale",
            "suggested_action": "delete",
            "remove_refs": ["\\\\attacker.example\\share\\note.md"],
        }, ctx))
        assert not r_unc.ok
        assert touched_unc == []

        r_esc = asyncio.run(tool.execute({
            "kind": "stale",
            "base": "brain",
            "refs": ["../outside.md"],
            "rationale": "stale",
            "suggested_action": "delete",
            "remove_refs": ["../outside.md"],
        }, ctx))
        assert not r_esc.ok


# ===========================================================================
# C22-B5 — Client Wall in memory/fabric.py:_walled_files
# ===========================================================================


def test_c22_b5_fabric_walled_files_blocks_slugged_and_post_280_client_text(tmp_path):
    from iron_jarvis.memory.fabric import MemoryFabric
    from iron_jarvis.workmap.clients import wall

    engine, _acme_dir, beta_dir, shared_dir, _acme_id, beta_id = _setup_real_client_wall(tmp_path)
    slugged_file = shared_dir / "acme-corp-ledger.txt"
    long_file = shared_dir / "notes.txt"
    beta_file = shared_dir / "beta-llc-summary.txt"
    for f in (slugged_file, long_file, beta_file):
        f.write_text("placeholder", encoding="utf-8")

    long_text = ("Invoice total $99,500 due Friday. " * 12) + " Prepared exclusively for Acme Corp."
    assert len(long_text) > 350

    class _FakeFS:
        def search(self, query: str, mode: str = "semantic", limit: int = 20):
            return [
                {"path": str(slugged_file), "line": 1, "text": "Q4 net tax liability is $42,000.", "score": 0.9},
                {"path": str(long_file), "line": 1, "text": long_text, "score": 0.85},
                {"path": str(beta_file), "line": 1, "text": "Beta LLC quarterly status.", "score": 0.8},
            ]

    fabric = MemoryFabric(engine=engine, filesearch=_FakeFS())
    beta_turn = wall.TurnWall(ok=True, owner=f"client:{beta_id}", folder_key=wall._key(beta_dir))

    with wall.turn_scope(beta_turn):
        hits = fabric._files("tax invoice", k=5)

    returned_names = [Path(h.extra["path"]).name for h in hits]
    assert "acme-corp-ledger.txt" not in returned_names
    assert "notes.txt" not in returned_names
    assert "beta-llc-summary.txt" in returned_names


# ===========================================================================
# C22-B6 — Client Wall Slugged Filenames in documents/tools.py & excel_tools.py
# ===========================================================================


def test_c22_b6_document_and_excel_tools_block_slugged_client_filenames(tmp_path):
    from iron_jarvis.documents.excel_tools import _excel_wall_check_path
    from iron_jarvis.documents.tools import _wall_check_path
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.workmap.clients import wall

    engine, _acme_dir, beta_dir, shared_dir, _acme_id, beta_id = _setup_real_client_wall(tmp_path)
    slug_doc = shared_dir / "acme-corp-taxes.txt"
    slug_doc.write_text("numbers", encoding="utf-8")
    beta_doc = shared_dir / "beta-llc-notes.txt"
    beta_doc.write_text("beta", encoding="utf-8")
    slug_xlsx = _make_valid_xlsx(shared_dir / "acme-corp-ledger.xlsx")
    beta_xlsx = _make_valid_xlsx(shared_dir / "beta-llc-ledger.xlsx")

    ctx = _make_tool_ctx(tmp_path, engine=engine)
    beta_turn = wall.TurnWall(ok=True, owner=f"client:{beta_id}", folder_key=wall._key(beta_dir))

    with wall.turn_scope(beta_turn):
        assert _wall_check_path(slug_doc, ctx)[0] is False
        assert _wall_check_path(beta_doc, ctx)[0] is True
        assert _excel_wall_check_path(slug_xlsx, ctx)[0] is False
        assert _excel_wall_check_path(beta_xlsx, ctx)[0] is True


# ===========================================================================
# C22-B7 — Client Wall External Workbook Link Injection in Excel
# ===========================================================================


def test_c22_b7_excel_blocks_cross_client_external_workbook_links(tmp_path):
    from openpyxl import load_workbook

    from iron_jarvis.documents.excel_formula import OutsideFormula, for_file, link_reason
    from iron_jarvis.documents.excel_tools import ExcelApplySpecTool, ExcelEditTool
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.workmap.clients import wall

    engine, acme_dir, beta_dir, _shared_dir, _acme_id, beta_id = _setup_real_client_wall(tmp_path)
    _make_valid_xlsx(acme_dir / "taxes.xlsx", value=99999)
    beta_wb = _make_valid_xlsx(beta_dir / "beta.xlsx", value=100)

    abs_formula = f"='{acme_dir}{os.sep}[taxes.xlsx]Sheet1'!A2"
    rel_formula = "='..\\Acme Corp\\[taxes.xlsx]Sheet1'!A2"
    ctx = _make_tool_ctx(tmp_path, engine=engine)
    beta_turn = wall.TurnWall(ok=True, owner=f"client:{beta_id}", folder_key=wall._key(beta_dir))

    with wall.turn_scope(beta_turn):
        assert link_reason(abs_formula, workbook_path=beta_wb, engine=engine)
        assert link_reason(rel_formula, workbook_path=beta_wb, engine=engine)
        with pytest.raises(OutsideFormula):
            for_file(abs_formula, workbook_path=beta_wb, engine=engine)

        edit_tool = ExcelEditTool()
        r_abs = asyncio.run(edit_tool.execute({
            "path": str(beta_wb.relative_to(tmp_path)),
            "edits": [{"cell": "B1", "formula": abs_formula}],
        }, ctx))
        assert not r_abs.ok

        r_rel = asyncio.run(edit_tool.execute({
            "path": str(beta_wb.relative_to(tmp_path)),
            "edits": [{"cell": "B1", "value": rel_formula}],
        }, ctx))
        assert not r_rel.ok

        # Bounce regression (C22-B7b): cross-client text in features is refused.
        r_feat_note = asyncio.run(edit_tool.execute({
            "path": str(beta_wb.relative_to(tmp_path)),
            "edits": [],
            "features": [{"op": "note", "cell": "A1", "text": "Copied from Acme Corp tax filing"}],
        }, ctx))
        assert not r_feat_note.ok

        # Bounce regression (C22-B7c): >3500-char slugged value is refused.
        r_long_slug = asyncio.run(edit_tool.execute({
            "path": str(beta_wb.relative_to(tmp_path)),
            "edits": [{"cell": "C1", "value": ("x" * 3600) + " acme-corp-secret"}],
        }, ctx))
        assert not r_long_slug.ok

        spec_tool = ExcelApplySpecTool()
        r_spec = asyncio.run(spec_tool.execute({
            "path": str(beta_wb.relative_to(tmp_path)),
            "spec": {"sheet": "Sheet1", "cells": {"B2": {"formula": rel_formula}}},
        }, ctx))
        assert not r_spec.ok

        # Bounce regression (C22-B7d): cross-client chart title in spec["charts"] is refused.
        r_chart = asyncio.run(spec_tool.execute({
            "path": str(beta_wb.relative_to(tmp_path)),
            "spec": {
                "sheet": "Sheet1",
                "cells": {},
                "charts": [{"type": "bar", "title": "Acme Corp Confidential", "data_range": "A1:A2"}],
            },
        }, ctx))
        assert not r_chart.ok

        # Verify workbook stayed untouched on disk.
        wb = load_workbook(str(beta_wb), data_only=False)
        assert wb["Sheet1"]["B1"].value is None
        assert wb["Sheet1"]["B2"].value is None
        assert wb["Sheet1"]["C1"].value is None
        wb.close()

        # Legitimate intra-workbook formula still succeeds.
        r_ok = asyncio.run(edit_tool.execute({
            "path": str(beta_wb.relative_to(tmp_path)),
            "edits": [{"cell": "B1", "formula": "=A2*2"}],
        }, ctx))
        assert r_ok.ok, r_ok.error

    # Bounce regression (C22-B7a): unowned turn (owner=None, named=frozenset())
    # injecting external link via features conditional_format is refused.
    work_dir = tmp_path / "Work"
    work_dir.mkdir(exist_ok=True)
    work_wb = _make_valid_xlsx(work_dir / "book.xlsx", value=10)
    unowned_turn = wall.TurnWall(ok=True, owner=None, named=frozenset(), folder_key=wall._key(work_dir))
    with wall.turn_scope(unowned_turn):
        r_cf = asyncio.run(ExcelEditTool().execute({
            "path": str(work_wb.relative_to(tmp_path)),
            "edits": [],
            "features": [{
                "op": "conditional_format",
                "range": "A1",
                "rule": "formula",
                "formula": f"='{acme_dir}{os.sep}[taxes.xlsx]Sheet1'!A1>0",
                "fill": "FF0000",
            }],
        }, ctx))
        assert not r_cf.ok


# ===========================================================================
# C22-B8 — Router PROVIDER_FAILED Secret Scrubbing across all 5 sites
# ===========================================================================


def test_c22_b8_router_scrubs_all_provider_failed_event_sites():
    from iron_jarvis.core.events import EventBus, EventType
    from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage
    from iron_jarvis.providers.router import ModelRouter

    secret_tok = _fake_ant_key()
    q_secret = _fake_google_key()
    big_msg = (
        f"upstream failed Authorization: Bearer {secret_tok} "
        f"https://api.example.test/v1/chat?api_key={q_secret} "
        + ("x" * 700)
    )

    class _FailAdapter(LLMAdapter):
        def __init__(self, prov: str, *, partial: bool = False):
            self.provider = prov
            self.model = f"{prov}-m"
            self._partial = partial

        async def complete(self, *, system="", messages=None, tools=None, **kw):
            raise RuntimeError(big_msg)

        async def stream(self, *, system="", messages=None, tools=None, **kw):
            if self._partial:
                yield {"type": "text_delta", "text": "hello "}
            raise RuntimeError(big_msg)

    class _Mgr:
        def __init__(self, adapters: dict[str, LLMAdapter]):
            self._adapters = adapters

        def get(self, name: str, model: str | None = None):
            return self._adapters[name]

        def available(self, name: str | None = None):
            if name is not None:
                return name in self._adapters
            return list(self._adapters.keys())

    bus = EventBus()
    captured: list[dict[str, Any]] = []
    bus.add_handler(
        lambda ev: captured.append(dict(ev.payload)) if ev.type == EventType.PROVIDER_FAILED else None
    )

    mgr = _Mgr({
        "openai": _FailAdapter("openai"),
        "anthropic": _FailAdapter("anthropic"),
        "google": _FailAdapter("google", partial=True),
    })
    router = ModelRouter(mgr, "anthropic", bus)

    async def _run():
        # 1. complete() primary + default fallback failures
        with pytest.raises(RuntimeError):
            await router.complete(
                system="", messages=[LLMMessage(role="user", content="hi")],
                tools=[], provider="openai",
            )
        # 2. stream() primary + default fallback failures
        with pytest.raises(RuntimeError):
            async for _ in router.stream(
                system="", messages=[LLMMessage(role="user", content="hi")],
                tools=[], provider="openai",
            ):
                pass
        # 3. stream() committed partial failure
        with pytest.raises(RuntimeError):
            async for _ in router.stream(
                system="", messages=[LLMMessage(role="user", content="hi")],
                tools=[], provider="google",
            ):
                pass

    asyncio.run(_run())
    assert len(captured) >= 5, f"expected >=5 PROVIDER_FAILED events, got {len(captured)}"
    for payload in captured:
        err = str(payload.get("error") or "")
        assert secret_tok not in err
        assert q_secret not in err
        assert len(err) <= 500
    assert any(p.get("partial") is True for p in captured)


# ===========================================================================
# C22-B9 — Comm & Integrations Exception Scrubbing
# ===========================================================================


def test_c22_b9_comm_and_integrations_scrub_credentials(tmp_path):
    from iron_jarvis.comm.inbound import ChannelAuthError, InboundPoller
    from iron_jarvis.comm.notifier import Notifier
    from iron_jarvis.comm.slack_socket import own_channel_words
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.integrations.base import IntegrationSpec
    from iron_jarvis.integrations.registry import IntegrationRegistry

    tg = _fake_tg_token()
    ant = _fake_ant_key()
    slack = _fake_slack_token()

    # 1. Notifier.notify
    class _FailChan:
        def send(self, msg, **kw):
            raise RuntimeError(f"POST https://api.telegram.org/bot{tg}/sendMessage Bearer {ant}")

    class _PlainFailChan:
        def send(self, msg, **kw):
            raise RuntimeError("connection refused")

    class _ReturnFailChan:
        def send(self, msg, **kw):
            return {
                "ok": False,
                "detail": f"RuntimeError: https://api.telegram.org/bot{tg}/sendMessage Bearer {ant}",
            }

    class _ReturnPlainFailChan:
        def send(self, msg, **kw):
            return {"ok": False, "detail": "connection refused"}

    notifier = Notifier()
    notifier.add_channel("tg1", _FailChan())
    notifier.add_channel("plain", _PlainFailChan())
    notifier.add_channel("ret_secret", _ReturnFailChan())
    notifier.add_channel("ret_plain", _ReturnPlainFailChan())
    res = notifier.notify("hello", ["tg1", "plain", "ret_secret", "ret_plain"])
    assert res["tg1"]["ok"] is False
    assert tg not in res["tg1"]["detail"]
    assert ant not in res["tg1"]["detail"]
    assert len(res["tg1"]["detail"]) <= 300
    assert res["plain"] == {"ok": False, "detail": "RuntimeError: connection refused"}
    assert res["ret_secret"]["ok"] is False
    assert tg not in res["ret_secret"]["detail"]
    assert ant not in res["ret_secret"]["detail"]
    assert res["ret_plain"] == {"ok": False, "detail": "connection refused"}

    # 2. InboundPoller.poll_once
    engine = make_engine(tmp_path / "comm.db")
    init_db(engine)

    class _PollBoom:
        inbound_enabled = True

        def poll(self, offset, timeout=1):
            raise RuntimeError(f"GET https://api.telegram.org/bot{tg}/getUpdates?token={ant}")

    class _PollAuthBoom:
        inbound_enabled = True

        def poll(self, offset, timeout=1):
            raise ChannelAuthError(f"invalid token={slack}")

    poll_notifier = Notifier()
    poll_notifier.add_channel("tg_in", _PollBoom())
    poll_notifier.add_channel("sl_in", _PollAuthBoom())
    poller = InboundPoller(
        engine=engine,
        orchestrator=None,  # type: ignore[arg-type]
        notifier=poll_notifier,
    )
    poller.inbound_channels = lambda: [("tg_in", _PollBoom()), ("sl_in", _PollAuthBoom())]  # type: ignore[method-assign]
    asyncio.run(poller.poll_once())
    assert tg not in poller.poll_errors["tg_in"]["detail"]
    assert ant not in poller.poll_errors["tg_in"]["detail"]
    assert slack not in poller.poll_errors["sl_in"]["detail"]

    # 3. slack_socket.own_channel_words
    words = own_channel_words("#ops", f"token={slack} https://slack.com/api?token={ant}")
    assert slack not in words
    assert ant not in words
    assert "channels:read" in own_channel_words("#ops", "missing_scope")

    # 4. IntegrationRegistry.test
    reg = IntegrationRegistry(engine)

    class _BoomInteg:
        def test_connection(self):
            raise RuntimeError(f"auth failed Authorization: Bearer {ant}")

    reg.register(
        IntegrationSpec(id="demo", kind="webhook", display_name="Demo", description="d"),
        lambda _cfg, _sec: _BoomInteg(),
    )
    out = reg.test("demo", lambda _k: None)
    assert out["ok"] is False
    assert ant not in out["detail"]


# ===========================================================================
# C22-B10 — SSH, OCR, and OpenCode CLI Credential Scrubbing
# ===========================================================================


def test_c22_b10_ssh_ocr_opencode_cli_scrub_credentials(tmp_path, monkeypatch):
    from iron_jarvis.documents import ocr
    from iron_jarvis.ltm.ssh import SSHBrainConnector
    from iron_jarvis.providers.adapters.base import LLMMessage
    from iron_jarvis.providers.adapters.opencode_cli import OpencodeCliAdapter

    ant = _fake_ant_key()
    gkey = _fake_google_key()

    # 1. SSHBrainConnector._connect
    class _FakeParamiko:
        class RejectPolicy:
            pass

        class SSHClient:
            def load_system_host_keys(self):
                pass

            def set_missing_host_key_policy(self, _p):
                pass

            def connect(self, **kw):
                raise RuntimeError(f"SSH auth failed token={ant} https://x.test/?api_key={gkey}")

            def close(self):
                pass

    import sys

    monkeypatch.setitem(sys.modules, "paramiko", _FakeParamiko)
    ssh = SSHBrainConnector(host="example.invalid", port=22, remote_path="/notes", username="u")
    with pytest.raises(ValueError) as exc_ssh:
        ssh._connect()
    assert ant not in str(exc_ssh.value)
    assert gkey not in str(exc_ssh.value)

    # 2. ocr_document error note
    img = tmp_path / "scan.png"
    from PIL import Image

    Image.new("RGB", (64, 64), "white").save(img)

    class _FailRouter:
        async def complete(self, **kw):
            raise RuntimeError(f"vision error Bearer {ant} https://api.example.test/v1?api_key={gkey}")

    monkeypatch.setattr(ocr, "_windows_ocr_blobs", lambda *a, **kw: None, raising=False)
    monkeypatch.setattr(ocr, "ocr_image_local", lambda *a, **kw: "", raising=False)
    _txt, note = asyncio.run(ocr.ocr_document(img, _FailRouter(), config=types.SimpleNamespace(
        home=tmp_path, ocr_enabled=True, ocr_max_pages=2, ocr_local_first=False,
    )))
    assert ant not in note
    assert gkey not in note

    # 3. OpencodeCliAdapter CLI stderr scrubbing
    adapter = OpencodeCliAdapter(
        model="local/qwen",
        allowed=lambda: ["local/qwen"],
        which=lambda _n: "opencode",
        runner=lambda argv, prompt, env=None: (
            1,
            "",
            f"Error: Authorization: Bearer {ant} https://api.example.test/v1?api_key={gkey}",
        ),
    )
    with pytest.raises(RuntimeError) as exc_oc:
        asyncio.run(adapter.complete(
            system="", messages=[LLMMessage(role="user", content="hi")], tools=[]
        ))
    assert ant not in str(exc_oc.value)
    assert gkey not in str(exc_oc.value)


# ===========================================================================
# C22-B11 & C22-B12 — OOXML ZIP-Bomb Guards across Redact & Document Modules
# ===========================================================================


def test_c22_b11_redact_blocks_ooxml_zip_bombs_and_preserves_valid_files(tmp_path):
    from iron_jarvis.documents import redact

    bomb_docx = _make_ooxml_zip_bomb(tmp_path / "bomb.docx", kind="docx")
    bomb_xlsx = _make_ooxml_zip_bomb(tmp_path / "bomb.xlsx", kind="xlsx")

    with pytest.raises(ValueError, match="read safely|decompression"):
        redact._office_aux_scan_text(bomb_docx, "")
    with pytest.raises(ValueError, match="read safely|decompression"):
        redact._redact_office(bomb_docx, tmp_path / "out.docx", lambda _t: [], confirmed=None)
    with pytest.raises(ValueError, match="read safely|decompression"):
        redact._embedded_zip_truncated_parts(bomb_docx)
    with pytest.raises(ValueError, match="read safely|decompression"):
        redact._zip_survivors(bomb_docx, ["needle"])
    with pytest.raises(ValueError, match="read safely|decompression"):
        redact._redact_xlsx(bomb_xlsx, tmp_path / "out.xlsx", lambda _t: [], confirmed=None)

    # Valid .docx still scans and redacts cleanly.
    ok_docx = _make_valid_docx(tmp_path / "valid.docx", "Contact alice@example.com for details.")
    assert isinstance(redact._office_aux_scan_text(ok_docx, ""), str)
    counts, _note = redact.redact_file(ok_docx, tmp_path / "valid_redacted.docx", style="label")
    assert counts.get("email", 0) >= 1


def test_c22_b12_excel_lint_compare_blocks_tools_markitdown_refuse_zip_bombs(tmp_path):
    from iron_jarvis.documents import blocks, compare, excel_formula, lint, pdf_markdown, tools as doc_tools
    from iron_jarvis.documents.excel_tools import (
        ExcelAccountsDiffTool,
        ExcelApplySpecTool,
        ExcelEditTool,
        ExcelFormulaCheckTool,
        ExcelProfileTool,
        ExcelQueryTool,
        ExcelReadTool,
        ExcelSheetSpecTool,
    )
    from iron_jarvis.tools.base import ToolContext

    bomb_xlsx = _make_ooxml_zip_bomb(tmp_path / "bomb.xlsx", kind="xlsx")
    bomb_docx = _make_ooxml_zip_bomb(tmp_path / "bomb.docx", kind="docx")
    ok_xlsx = _make_valid_xlsx(tmp_path / "ok.xlsx")
    ctx = _make_tool_ctx(tmp_path)

    # All Excel tools must refuse the bomb cleanly.
    for tool_obj, args in (
        (ExcelReadTool(), {"path": "bomb.xlsx"}),
        (ExcelEditTool(), {"path": "bomb.xlsx", "edits": [{"cell": "A1", "value": 1}]}),
        (ExcelQueryTool(), {"path": "bomb.xlsx"}),
        (ExcelProfileTool(), {"path": "bomb.xlsx"}),
        (ExcelFormulaCheckTool(), {"path": "bomb.xlsx", "cell": "A1", "sheet": "Sheet1"}),
        (ExcelSheetSpecTool(), {"path": "bomb.xlsx"}),
        (ExcelApplySpecTool(), {"path": "bomb.xlsx", "spec": {"sheet": "Sheet1", "cells": {}}}),
        (ExcelAccountsDiffTool(), {"path_a": "bomb.xlsx", "path_b": "ok.xlsx"}),
    ):
        res = asyncio.run(tool_obj.execute(args, ctx))
        assert not res.ok, f"{tool_obj.name} unexpectedly accepted zip bomb"

    # Lint returns ok=False with an unreadable finding instead of OOMing.
    lr_x = lint.lint_document(bomb_xlsx)
    assert lr_x["ok"] is False
    lr_d = lint.lint_document(bomb_docx)
    assert lr_d["ok"] is False

    # Direct helpers refuse with ValueError.
    with pytest.raises(ValueError):
        compare._load_sheets_with_truncation(bomb_xlsx)
    with pytest.raises(ValueError):
        blocks.load_docx(bomb_docx)
    with pytest.raises(ValueError):
        excel_formula.Grid(bomb_xlsx)
    with pytest.raises(ValueError):
        doc_tools._xlsx_content(bomb_xlsx, keep_sheets=True)
    with pytest.raises(ValueError):
        doc_tools._put_chart_pictures(bomb_docx, [{"how": "docx", "token": "T", "name": "c", "title": "c", "chart": {}}])
    with pytest.raises(ValueError):
        pdf_markdown._markitdown_convert(bomb_docx)
    with pytest.raises(ValueError):
        pdf_markdown.document_to_markdown(bomb_xlsx)

    # Legitimate .xlsx still works end-to-end.
    ok_res = asyncio.run(ExcelReadTool().execute({"path": "ok.xlsx"}, ctx))
    assert ok_res.ok, ok_res.error


# ===========================================================================
# C22-B13 — Bounded Streaming Error-Body Reads across 5 Adapters
# ===========================================================================


def test_c22_b13_streaming_error_reads_are_bounded_across_adapters():
    from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.providers.adapters.base import LLMMessage
    from iron_jarvis.providers.adapters.google import GoogleAdapter
    from iron_jarvis.providers.adapters.grok_cli import GrokCliAdapter
    from iron_jarvis.providers.adapters.ollama import OllamaAdapter
    from iron_jarvis.providers.adapters.openai import OpenAIAdapter, _read_bounded_error_body

    class _HugeErrorStream:
        def __init__(self, status_code: int = 500, total_bytes: int = 10 * 1024 * 1024):
            self.status_code = status_code
            self.headers = {"content-type": "text/plain"}
            self.total_bytes = total_bytes
            self.bytes_read = 0
            self.aread_called = False
            self._content = b""

        @property
        def text(self) -> str:
            return self._content.decode("utf-8", errors="replace")

        def json(self):
            return json.loads(self.text)

        async def aiter_bytes(self):
            chunk = b"E" * 16_384
            remaining = self.total_bytes
            while remaining > 0:
                piece = chunk[:remaining]
                self.bytes_read += len(piece)
                remaining -= len(piece)
                yield piece

        async def aread(self):
            self.aread_called = True
            raise AssertionError("unbounded aread() must not be called when aiter_bytes exists")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _StreamClient:
        def __init__(self, resp: _HugeErrorStream):
            self.resp = resp

        def stream(self, *a, **kw):
            return self.resp

    msgs = [LLMMessage(role="user", content="hi")]

    async def _check_all():
        # 1. OpenAIAdapter.stream
        r1 = _HugeErrorStream(500)
        oa = OpenAIAdapter(model="gpt-4o-mini", api_key="k", base_url="http://127.0.0.1:4000/v1", http=_StreamClient(r1))
        with pytest.raises(Exception):
            async for _ in oa.stream(system="", messages=msgs, tools=[]):
                pass
        assert not r1.aread_called and r1.bytes_read <= 65_536

        # 2. OllamaAdapter.stream
        r2 = _HugeErrorStream(500)
        ol = OllamaAdapter(model="llama3", base_url="http://127.0.0.1:11434/v1", http=_StreamClient(r2))
        with pytest.raises(Exception):
            async for _ in ol.stream(system="", messages=msgs, tools=[]):
                pass
        assert not r2.aread_called and r2.bytes_read <= 65_536

        # 3. GoogleAdapter.stream
        r3 = _HugeErrorStream(500)
        gg = GoogleAdapter(model="gemini-2.5-flash", api_key="k", http=_StreamClient(r3))
        with pytest.raises(Exception):
            async for _ in gg.stream(system="", messages=msgs, tools=[]):
                pass
        assert not r3.aread_called and r3.bytes_read <= 65_536

        # 4. GrokCliAdapter.stream
        r4 = _HugeErrorStream(500)
        gk = GrokCliAdapter(
            model="grok-4",
            http=_StreamClient(r4),
            session_provider=lambda: {
                "base_url": "http://127.0.0.1:4000/v1",
                "token": "t",
                "version": "1.0",
            },
        )
        with pytest.raises(Exception):
            async for _ in gk.stream(system="", messages=msgs, tools=[]):
                pass
        assert not r4.aread_called and r4.bytes_read <= 65_536

        # 5. AnthropicFleetAdapter.stream
        r5 = _HugeErrorStream(500)
        af = AnthropicFleetAdapter(
            node=FleetNode(id="f1", name="f1", base_url="http://127.0.0.1:4000", kind="openai-compat", protocol="anthropic"),
            model="claude-local",
            http=_StreamClient(r5),
        )
        with pytest.raises(Exception):
            async for _ in af.stream(system="", messages=msgs, tools=[]):
                pass
        assert not r5.aread_called and r5.bytes_read <= 65_536

        # Legacy mock without aiter_bytes still falls back to aread cleanly.
        class _LegacyResp:
            async def aread(self):
                return b"legacy-err"

        assert await _read_bounded_error_body(_LegacyResp()) == b"legacy-err"

        # Bounce regression (C22-B13): real 40 MiB gzip bomb through real httpx.Response
        # must stay strictly bounded in BOTH output bytes and peak RAM (no 85 MiB blowup).
        bomb_gz = gzip.compress(b"E" * (40 * 1024 * 1024), compresslevel=9)

        class _AsyncGzBombStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                for i in range(0, len(bomb_gz), 8192):
                    yield bomb_gz[i : i + 8192]

        real_gz_resp = httpx.Response(
            500,
            headers={"Content-Encoding": "gzip", "Content-Type": "text/plain"},
            stream=_AsyncGzBombStream(),
        )
        tracemalloc.start()
        try:
            got_gz = await _read_bounded_error_body(real_gz_resp, limit=65_536)
            _cur, peak_gz = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert len(got_gz) == 65_536
        assert len(real_gz_resp.text) == 65_536
        assert peak_gz < 4 * 1024 * 1024, f"gzip bomb peak RAM too high: {peak_gz}"

        # Stacked encoding ("gzip, gzip") must be refused without decompressing.
        stacked_resp = httpx.Response(
            500,
            headers={"Content-Encoding": "gzip, gzip"},
            stream=_AsyncGzBombStream(),
        )
        assert await _read_bounded_error_body(stacked_resp, limit=65_536) == b""

        # Bounce regression (#1504): pre-read AsyncClient(MockTransport(Response(500, json=...)))
        # AND real streaming gzipped JSON error responses both work cleanly without StreamConsumed.
        from iron_jarvis.providers.adapters.openai import _error_detail

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(500, json={"error": {"message": "mock json err"}})
            )
        ) as mock_ac:
            async with mock_ac.stream("POST", "http://127.0.0.1:4000/v1/chat/completions") as mock_resp:
                mock_raw = await _read_bounded_error_body(mock_resp, limit=65_536)
                assert b"mock json err" in mock_raw
                assert _error_detail(mock_resp) == "mock json err"

        gz_json_err = gzip.compress(b'{"error": {"message": "gzipped json err"}}')

        class _AsyncGzJsonStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield gz_json_err[:12]
                yield gz_json_err[12:]

        gz_err_resp = httpx.Response(
            500,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            stream=_AsyncGzJsonStream(),
        )
        gz_raw = await _read_bounded_error_body(gz_err_resp, limit=65_536)
        assert b"gzipped json err" in gz_raw
        assert _error_detail(gz_err_resp) == "gzipped json err"

    asyncio.run(_check_all())


# ===========================================================================
# C22-B14 — AnthropicAdapter raw_blocks on Default-On Thinking Models
# ===========================================================================


def test_c22_b14_anthropic_preserves_raw_blocks_on_default_on_thinking_models():
    from iron_jarvis.providers.adapters.anthropic import AnthropicAdapter
    from iron_jarvis.providers.adapters.base import LLMMessage

    class _FakeBlock:
        def __init__(self, **kw: Any):
            self._data = dict(kw)
            for k, v in kw.items():
                setattr(self, k, v)

        def model_dump(self, exclude_none: bool = True) -> dict[str, Any]:
            return {k: v for k, v in self._data.items() if not exclude_none or v is not None}

    thinking_blk = _FakeBlock(
        type="thinking", thinking="Let me check the file.", signature="sig_abc123",
    )
    redacted_blk = _FakeBlock(type="redacted_thinking", data="opaque_sig_data")
    tool_blk = _FakeBlock(
        type="tool_use", id="toolu_1", name="read_file", input={"path": "a.txt"},
    )
    text_blk = _FakeBlock(type="text", text="Plain answer.")
    usage = types.SimpleNamespace(input_tokens=10, output_tokens=20)

    def _make_fake_client(blocks, stop_reason="tool_use"):
        final_msg = types.SimpleNamespace(content=blocks, stop_reason=stop_reason, usage=usage)

        class _FakeStreamCtx:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def __aiter__(self):
                async def _empty():
                    if False:
                        yield None
                return _empty()

            async def get_final_message(self):
                return final_msg

        class _FakeMessages:
            async def create(self, **kw):
                return final_msg

            def stream(self, **kw):
                return _FakeStreamCtx()

        return types.SimpleNamespace(messages=_FakeMessages())

    # 1. Default-on thinking model (claude-opus-5) with reasoning="" -> raw_blocks MUST be preserved!
    adapter = AnthropicAdapter(model="claude-opus-5", api_key="k")
    fake_thinking_client = _make_fake_client([thinking_blk, tool_blk])
    adapter._client = lambda: fake_thinking_client
    resp = asyncio.run(adapter.complete(
        system="", messages=[LLMMessage(role="user", content="check a.txt")], tools=[], reasoning="",
    ))
    assert resp.thinking == "Let me check the file."
    assert len(resp.tool_calls) == 1
    assert any(b.get("type") == "thinking" and b.get("signature") == "sig_abc123" for b in resp.raw_blocks)
    assert any(b.get("type") == "tool_use" and b.get("id") == "toolu_1" for b in resp.raw_blocks)

    replayed = AnthropicAdapter._to_anthropic_messages([
        LLMMessage(role="assistant", content="", tool_calls=resp.tool_calls, raw_blocks=resp.raw_blocks),
    ])
    assert replayed[0]["content"][0]["type"] == "thinking"
    assert replayed[0]["content"][0]["signature"] == "sig_abc123"

    # Stream path must match complete()!
    async def _run_stream():
        final = None
        async for ev in adapter.stream(
            system="", messages=[LLMMessage(role="user", content="check a.txt")], tools=[], reasoning="",
        ):
            if ev.get("type") == "final":
                final = ev["response"]
        return final

    sresp = asyncio.run(_run_stream())
    assert sresp is not None
    assert any(b.get("type") == "thinking" and b.get("signature") == "sig_abc123" for b in sresp.raw_blocks)

    # 2. Redacted thinking block on reasoning="" also preserves raw_blocks.
    redacted_adapter = AnthropicAdapter(model="claude-opus-5", api_key="k")
    fake_redacted_client = _make_fake_client([redacted_blk, tool_blk])
    redacted_adapter._client = lambda: fake_redacted_client
    r_red = asyncio.run(redacted_adapter.complete(
        system="", messages=[LLMMessage(role="user", content="check")], tools=[], reasoning="",
    ))
    assert any(b.get("type") == "redacted_thinking" and b.get("data") == "opaque_sig_data" for b in r_red.raw_blocks)

    # 3. Ordinary non-thinking reply keeps raw_blocks == [].
    plain_adapter = AnthropicAdapter(model="claude-opus-5", api_key="k")
    fake_plain_client = _make_fake_client([text_blk], stop_reason="end_turn")
    plain_adapter._client = lambda: fake_plain_client
    plain_resp = asyncio.run(plain_adapter.complete(
        system="", messages=[LLMMessage(role="user", content="hi")], tools=[], reasoning="",
    ))
    assert plain_resp.raw_blocks == []


# ===========================================================================
# C22-B15 — Unvalidated markdown & mcp Stdio Paths in ltm/sources.py & ltm/base.py
# ===========================================================================


def test_c22_b15_ltm_sources_and_markdown_connector_block_unc_and_device_paths(tmp_path, monkeypatch):
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.ltm.base import LTMWriteRefused, MarkdownDirConnector
    from iron_jarvis.ltm.sources import CustomSourceStore

    engine = make_engine(tmp_path / "ltm.db")
    init_db(engine)
    store = CustomSourceStore(engine)

    for bad_path in (
        "",
        "   ",
        "\\\\attacker.example\\share\\vault",
        "//attacker.example/share/vault",
        "\\\\.\\pipe\\evil",
        "\\\\?\\C:\\evil",
        "\\??\\UNC\\attacker.example\\share",
        "/tmp/vault\x00evil",
        "/tmp/vault\nevil",
    ):
        with pytest.raises(ValueError):
            store.add(name="bad_md", kind="markdown", path=bad_path)

    for bad_cmd in (
        "\\\\attacker.example\\share\\srv.exe",
        "//attacker.example/share/srv.exe",
        "\\\\.\\pipe\\evil",
        "mcp\x00evil",
    ):
        with pytest.raises(ValueError):
            store.add(name="bad_mcp", kind="mcp", config_json=json.dumps({"command": bad_cmd, "args": []}))

    # Normal local directories and normal MCP commands remain 100% allowed.
    ok_vault = tmp_path / "my_vault"
    ok_vault.mkdir()
    rec_md = store.add(name="good_md", kind="markdown", path=str(ok_vault))
    assert rec_md.path == str(ok_vault)
    rec_mcp = store.add(name="good_mcp", kind="mcp", config_json=json.dumps({"command": "npx", "args": ["-y", "srv"]}))
    assert rec_mcp.name == "good_mcp"

    # Pre-existing DB row pointing at UNC share must NEVER trigger filesystem/SMB I/O.
    fs_touched: list[str] = []
    orig_is_dir = Path.is_dir

    def _guard_is_dir(self_p: Path):
        if "attacker.example" in str(self_p):
            fs_touched.append(str(self_p))
            raise AssertionError(f"UNC SMB touch attempted on {self_p}")
        return orig_is_dir(self_p)

    monkeypatch.setattr(Path, "is_dir", _guard_is_dir)
    conn = MarkdownDirConnector("\\\\attacker.example\\share\\vault", create=True)
    assert conn.missing is True
    assert conn.health()["available"] is False
    assert conn._scan_files() == []
    assert conn.search("anything") == []
    with pytest.raises(LTMWriteRefused):
        conn.append("Title", "Body")
    assert fs_touched == []
