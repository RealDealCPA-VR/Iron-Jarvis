"""Cycle 21 Track 21B regression and security tests (C21-B1 .. C21-B15).

Offline, deterministic, zero bare sleeps, zero secret-shaped literals.
"""

from __future__ import annotations

import base64
import io
import json
import os
import socket
import struct
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.models import ChatThreadRecord, Project


# =========================================================================== #
# C21-B1 [P0]: _upstream_place callable/string confusion + OllamaEmbedder
# =========================================================================== #


def test_c21_b1_upstream_place_callable_string_and_ollama(tmp_path: Path) -> None:
    from iron_jarvis.memory import meaning, meaning_history
    from iron_jarvis.memory.embeddings import (
        EmbedderError,
        MockEmbedder,
        OllamaEmbedder,
        OpenAICompatEmbedder,
        SwitchableEmbedder,
        _resolve_upstream_place,
    )
    from iron_jarvis.providers.egress import local_only_scope

    # 1. Helper accepts None, strings, and callables (2-arg or 1-arg); fails closed on error.
    assert _resolve_upstream_place(None, "http://127.0.0.1:4000", "m") is None
    assert _resolve_upstream_place("local", "http://127.0.0.1:4000", "m") == "local"
    assert _resolve_upstream_place("CLOUD", "http://127.0.0.1:4000", "m") == "cloud"
    assert _resolve_upstream_place("unknown-tier", "http://127.0.0.1:4000", "m") == "cloud"
    assert _resolve_upstream_place(lambda u, m: "cloud", "http://127.0.0.1:4000", "m") == "cloud"
    assert _resolve_upstream_place(lambda m: "local", "http://127.0.0.1:4000", "m") == "local"

    def _boom(_u: str, _m: str) -> str:
        raise RuntimeError("oracle offline")

    assert _resolve_upstream_place(_boom, "http://127.0.0.1:4000", "m", fail_closed=True) == "cloud"
    with pytest.raises(RuntimeError):
        _resolve_upstream_place(_boom, "http://127.0.0.1:4000", "m", fail_closed=False)

    # 2. SwitchableEmbedder with callable -> "cloud" MUST be rejected by meaning_history.live()
    #    and meaning.reread_pass().
    proxy_emb = OpenAICompatEmbedder("http://127.0.0.1:4000", "proxy-model")
    sw = SwitchableEmbedder(proxy_emb)
    sw.set_upstream_place(lambda _u, _m: "cloud")
    assert meaning_history.live(sw) is None

    cfg = SimpleNamespace(home=str(tmp_path), embedding_provider="openai", embedding_model="proxy-model")
    meaning.update(str(tmp_path), value=f"{meaning.KIND_OPENAI}:proxy-model @ http://127.0.0.1:4000")
    fake_platform = SimpleNamespace(config=cfg, embedder=sw, engine=None)
    res = meaning.reread_pass(fake_platform)
    assert res["skipped"] == "not on this network"

    # 3. String upstream_place="local" (as passed by meaning.prepare) MUST work inside local_only_scope(True).
    sent: list[str] = []

    class _OkHTTP:
        def post(self, url: str, **_kw: Any) -> Any:
            sent.append(url)
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"data": [{"embedding": [0.1, 0.2, 0.3]}], "embeddings": [[0.1, 0.2, 0.3]]},
            )

    local_emb = OpenAICompatEmbedder(
        "http://127.0.0.1:4000", "local-m", http=_OkHTTP(), upstream_place="local"
    )
    with local_only_scope(True):
        vec = local_emb.embed("hello local proxy")
    assert vec == [0.1, 0.2, 0.3]
    assert len(sent) == 1

    # String upstream_place="cloud" MUST fail closed inside local_only_scope(True).
    sent.clear()
    cloud_emb = OpenAICompatEmbedder(
        "http://127.0.0.1:4000", "cloud-m", http=_OkHTTP(), upstream_place="cloud"
    )
    with local_only_scope(True):
        with pytest.raises(EmbedderError, match="cloud"):
            cloud_emb.embed("secret text")
    assert sent == []

    # 4. meaning.build_base forwards upstream_place to OllamaEmbedder too.
    ol = meaning.build_base(
        meaning.KIND_OLLAMA,
        "nomic-embed-text",
        "http://127.0.0.1:11434",
        http=_OkHTTP(),
        upstream_place=lambda _u, _m: "cloud",
    )
    assert isinstance(ol, OllamaEmbedder)
    assert ol._upstream_place is not None
    with local_only_scope(True):
        with pytest.raises(EmbedderError, match="cloud"):
            ol.embed("secret text")
    assert sent == []

    # Positive control: MockEmbedder untouched.
    assert MockEmbedder().embed("ok")


# =========================================================================== #
# C21-B2 [P0]: Client Wall bypass on round-table conversations (kind=="round")
# =========================================================================== #


def test_c21_b2_client_wall_blocks_round_tables_in_fabric_and_steward(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.agents.threads import AgentThreadRecord
    from iron_jarvis.memory.fabric import MemoryFabric
    from iron_jarvis.memory.steward import MemorySteward
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall
    from tests.test_clients_wall_v1499 import make_map

    db_path = tmp_path / "c21_b2.db"
    engine = make_engine(str(db_path))
    init_db(engine)

    acme_dir = tmp_path / "Clients" / "AcmeCorp"
    beta_dir = tmp_path / "Clients" / "BetaLLC"
    plain_dir = tmp_path / "Plain"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    plain_dir.mkdir(parents=True)

    with session_scope(engine) as db:
        db.add(
            ChatThreadRecord(
                id="chat-a",
                title="Planning",
                setup_json=json.dumps({"workspace_dir": str(acme_dir)}),
            )
        )
        db.add(
            ChatThreadRecord(
                id="chat-plain",
                title="General",
                setup_json=json.dumps({"workspace_dir": str(plain_dir)}),
            )
        )
        db.add(Project(id="proj-a", name="Acme Audit", root=str(acme_dir)))
        db.add(Project(id="proj-name-only", name="AcmeCorp Notes", root=""))
        db.add(AgentThreadRecord(id="round-a", title="Team discussion", chat_thread_id="chat-a"))
        db.add(AgentThreadRecord(id="round-home", title="Handoff room", home_chat_id="chat-a"))
        db.add(AgentThreadRecord(id="round-proj", title="Project room", project_id="proj-a"))
        db.add(AgentThreadRecord(id="round-plain", title="General room", chat_thread_id="chat-plain"))
        db.commit()

    cmap = make_map(
        confirmed=[
            ("c_acme", "AcmeCorp", [str(acme_dir)]),
            ("c_beta", "BetaLLC", [str(beta_dir)]),
        ]
    )
    monkeypatch.setattr(client_store, "load_wall_map", lambda _eng: cmap)
    monkeypatch.setattr(client_store, "load_map", lambda _eng: cmap)

    turn_beta = wall.TurnWall(
        ok=True, owner="client:c_beta", folder_key=str(beta_dir), spans=False
    )
    monkeypatch.setattr(wall, "current", lambda: turn_beta)

    fabric = MemoryFabric(engine=engine)
    verdicts = fabric._walled(
        [
            ("chat", "chat-a", "Q4 review", "revenue numbers only"),
            ("round", "round-a", "Team discussion", "revenue numbers only"),
            ("round", "round-home", "Handoff room", "revenue numbers only"),
            ("round", "round-proj", "Project room", "revenue numbers only"),
            ("round", "round-plain", "General room", "general notes"),
        ]
    )
    assert verdicts == [False, False, False, False, True]

    # MemorySteward._client_owned_keys MUST flag round-a, round-home, round-proj,
    # and a project-name-only passage, while keeping round-plain unowned.
    groups = {
        ("chat", "chat-a"): {"kind": "chat", "ref": "chat-a", "thread_id": "chat-a", "title": "Planning", "texts": ["neutral"]},
        ("round", "round-a"): {"kind": "round", "ref": "round-a", "thread_id": "round-a", "title": "Team", "texts": ["neutral"]},
        ("round", "round-home"): {"kind": "round", "ref": "round-home", "thread_id": "round-home", "title": "Handoff", "texts": ["neutral"]},
        ("round", "round-proj"): {"kind": "round", "ref": "round-proj", "thread_id": "round-proj", "title": "Proj", "texts": ["neutral"]},
        ("chat", "chat-pname"): {"kind": "chat", "ref": "chat-pname", "thread_id": "chat-pname", "project_id": "proj-name-only", "title": "Notes", "texts": ["neutral"]},
        ("round", "round-plain"): {"kind": "round", "ref": "round-plain", "thread_id": "round-plain", "title": "General", "texts": ["neutral"]},
    }
    order = list(groups.keys())
    owned = MemorySteward._client_owned_keys(engine, order, groups)
    assert owned is not None
    assert ("chat", "chat-a") in owned
    assert ("round", "round-a") in owned
    assert ("round", "round-home") in owned
    assert ("round", "round-proj") in owned
    assert ("chat", "chat-pname") in owned
    assert ("round", "round-plain") not in owned


# =========================================================================== #
# C21-B3 [P0]: Local-only memory & lesson exfiltration in memory/graph.py
# =========================================================================== #


def test_c21_b3_memory_graph_blocks_local_only_nodes_from_cloud_embedder(
    tmp_path: Path,
) -> None:
    from iron_jarvis.memory.graph import build_memory_graph
    from iron_jarvis.memory.models import MemoryRecord

    engine = make_engine(str(tmp_path / "c21_b3.db"))
    init_db(engine)
    with session_scope(engine) as db:
        db.add(
            ChatThreadRecord(
                id="thr-local",
                title="Private",
                setup_json=json.dumps({"local_only": True}),
            )
        )
        db.add(
            ChatThreadRecord(
                id="thr-pub",
                title="Public",
                setup_json=json.dumps({"local_only": False}),
            )
        )
        db.commit()

    wm_rows = [
        MemoryRecord(layer="global", key="secret_note", text="CONFIDENTIAL_LOCAL_ONLY_DATA", local_only=True),
        MemoryRecord(layer="session", key="origin_note", text="CONFIDENTIAL_ORIGIN_DATA", origin_session="thr-local", local_only=False),
        MemoryRecord(layer="global", key="public_note", text="Public greeting", origin_session="thr-pub", local_only=False),
    ]
    lesson_rows = [
        SimpleNamespace(id="les-lo", text="CONFIDENTIAL_LOCAL_LESSON", source="chat:thr-local", effective_weight=1.0, evidence_json="[]"),
        SimpleNamespace(id="les-ev", text="CONFIDENTIAL_EVIDENCE_LESSON", source="chat:thr-pub", effective_weight=1.0, evidence_json=json.dumps([{"local_only": True}])),
        SimpleNamespace(id="les-pub", text="Public lesson text", source="chat:thr-pub", effective_weight=1.0, evidence_json="[]"),
    ]

    class _FakeMem:
        LAYERS = ("global", "session")
        embedder = None

        def list(self, layer: str, limit: int = 60) -> list[Any]:
            return [r for r in wm_rows if r.layer == layer][:limit]

    class _FakeLearning:
        def lessons(self, scope: Any = None, limit: int = 60) -> list[Any]:
            return lesson_rows[:limit]

    class _FakeLTM:
        def connectors(self) -> list[Any]:
            return []

    sent_remote: list[str] = []

    class _CloudEmbedder:
        model = "text-embedding-3-small"
        base_url = "https://api.example.com"

        def embed_many(self, texts: list[str]) -> list[list[float]]:
            sent_remote.extend(texts)
            return [[1.0, 0.0] for _ in texts]

        def embed(self, text: str) -> list[float]:
            sent_remote.append(text)
            return [1.0, 0.0]

    plat = SimpleNamespace(
        engine=engine,
        memory=_FakeMem(),
        learning=_FakeLearning(),
        ltm=_FakeLTM(),
        embedder=_CloudEmbedder(),
    )
    payload = build_memory_graph(plat)
    assert all("CONFIDENTIAL" not in t for t in sent_remote), sent_remote
    assert any("Public greeting" in t for t in sent_remote)
    assert any("Public lesson text" in t for t in sent_remote)
    assert all("_local_only" not in n and "_text" not in n for n in payload["nodes"])

    # Cloud-routed local proxy must ALSO never receive Local-only texts.
    sent_proxy: list[str] = []

    class _CloudRoutedProxyEmbedder:
        model = "frontier-embed"
        base_url = "http://127.0.0.1:4000"
        _upstream_place = staticmethod(lambda _u, _m: "cloud")

        def embed_many(self, texts: list[str]) -> list[list[float]]:
            sent_proxy.extend(texts)
            return [[1.0, 0.0] for _ in texts]

        def embed(self, text: str) -> list[float]:
            sent_proxy.append(text)
            return [1.0, 0.0]

    plat.embedder = _CloudRoutedProxyEmbedder()
    build_memory_graph(plat)
    assert all("CONFIDENTIAL" not in t for t in sent_proxy), sent_proxy

    # Production wrapper topology: CachingEmbedder(SwitchableEmbedder(OpenAICompatEmbedder(...)))
    # where ONLY SwitchableEmbedder carries _upstream_place -> "cloud" (bounce #1454 #2).
    from iron_jarvis.memory.embeddings import (
        CachingEmbedder,
        OpenAICompatEmbedder,
        SwitchableEmbedder,
    )
    from iron_jarvis.memory.graph import _embedder_stays_local

    sent_wrapped: list[str] = []

    class _SpyWrapHTTP:
        def post(self, _url: str, **kw: Any) -> Any:
            body = kw.get("json") or {}
            inp = body.get("input") or []
            if isinstance(inp, str):
                sent_wrapped.append(inp)
            else:
                sent_wrapped.extend(str(x) for x in inp)
            n = 1 if isinstance(inp, str) else len(inp)
            return SimpleNamespace(
                status_code=200,
                json=lambda: {"data": [{"embedding": [1.0, 0.0]} for _ in range(n)]},
            )

    leaf = OpenAICompatEmbedder("http://127.0.0.1:4000", "proxy-m", http=_SpyWrapHTTP())
    sw = SwitchableEmbedder(leaf)
    sw._upstream_place = lambda _u, _m: "cloud"
    assert leaf._upstream_place is None
    cached = CachingEmbedder(sw, engine=None)
    assert _embedder_stays_local(cached) is False
    plat.embedder = cached
    build_memory_graph(plat)
    assert all("CONFIDENTIAL" not in t for t in sent_wrapped), sent_wrapped


# =========================================================================== #
# C21-B4 [P0]: Client Wall slug & origin bypass in ltm/tools.py
# =========================================================================== #


def test_c21_b4_ltm_wall_blocks_slugged_files_and_connector_origins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.ltm.tools import _wall_check_ltm_append, _wall_filter_ltm_hits
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall
    from tests.test_clients_wall_v1499 import make_map

    acme_dir = tmp_path / "Clients" / "AcmeCorp"
    beta_dir = tmp_path / "Clients" / "BetaLLC"
    brain_dir = tmp_path / "brain"
    vault_dir = tmp_path / "vault"
    for d in (acme_dir, beta_dir, brain_dir, vault_dir):
        d.mkdir(parents=True)

    cmap = make_map(
        confirmed=[
            ("c_acme", "Acme Corp", [str(acme_dir)]),
            ("c_beta", "Beta LLC", [str(beta_dir)]),
        ]
    )
    monkeypatch.setattr(client_store, "load_wall_map", lambda _eng: cmap)
    turn_beta = wall.TurnWall(
        ok=True, owner="client:c_beta", folder_key=str(beta_dir), spans=False
    )
    monkeypatch.setattr(wall, "current", lambda: turn_beta)

    conns = {
        "brain": SimpleNamespace(name="brain", dir=str(brain_dir)),
        "acme-corp-vault": SimpleNamespace(name="acme-corp-vault", dir=str(vault_dir)),
    }
    manager = SimpleNamespace(get=lambda name: conns.get(name))

    hits = [
        {"source": "brain", "ref": "acme-corp-retainer.md", "title": "retainer", "snippet": "monthly fee"},
        {"source": "acme-corp-vault", "ref": "pricing.md", "title": "pricing", "snippet": "hourly rate"},
        {"source": "brain", "ref": "general-checklist.md", "title": "checklist", "snippet": "quarterly steps"},
    ]
    ok, kept, err = _wall_filter_ltm_hits(object(), manager, None, hits)
    assert ok is True and err == ""
    assert [(h["source"], h["ref"]) for h in kept] == [("brain", "general-checklist.md")]

    # ltm_append must refuse both a slugged client title and a client-named connector.
    allowed_slug, _err1 = _wall_check_ltm_append(object(), conns["brain"], "acme-corp-retainer", "fee 500")
    assert allowed_slug is False
    allowed_conn, _err2 = _wall_check_ltm_append(object(), conns["acme-corp-vault"], "pricing", "fee 500")
    assert allowed_conn is False
    # Positive control: Beta LLC's own turn may append to its own slugged note.
    allowed_own, err_own = _wall_check_ltm_append(object(), conns["brain"], "beta-llc-summary", "summary")
    assert allowed_own is True and err_own == ""


# =========================================================================== #
# C21-B5 [P0]: comm/media local_only_now() + phone_send engine=None & card_words
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b5_media_local_only_scope_and_phone_send_wall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.comm import media, phone_send
    from iron_jarvis.providers.egress import local_only_scope
    from iron_jarvis.workmap.clients import TurnWall
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall
    from tests.test_clients_wall_v1499 import make_map

    note = tmp_path / "local_notes.txt"
    note.write_text("private notes", encoding="utf-8")

    uploads: list[str] = []

    class _FakeChan:
        display_name = "Telegram"
        supports_files = True

    class _FakeNotifier:
        def get(self, name: str) -> Any:
            return _FakeChan() if name == "telegram" else None

        def configured_channels(self) -> list[str]:
            return ["telegram"]

        def channels(self) -> list[str]:
            return ["telegram"]

        def notify_file(self, files: list[str], names: list[str], **_kw: Any) -> dict[str, Any]:
            uploads.extend(files)
            return {n: [{"ok": True} for _ in files] for n in names}

        def notify(self, line: str, names: list[str]) -> dict[str, Any]:
            return {n: {"ok": True} for n in names}

    plat = SimpleNamespace(notifier=_FakeNotifier(), engine=None, event_bus=None, prompt_store=None)

    # 1. send_to_phone inside local_only_scope(True) with thread_id="" MUST NOT silently upload.
    with local_only_scope(True):
        res = await media.send_to_phone(
            plat, [str(note)], origin="chat", destination="telegram", folders=[tmp_path], thread_id="", local_only=None, said_yes=False
        )
    assert res.status in ("asked", "kept")
    assert uploads == []

    # 2. _pick_with_client_wall with engine=None and strict TurnWall(ok=False) MUST fail closed.
    picked = phone_send._pick_with_client_wall(
        plat, [str(note)], [tmp_path], wall_turn=TurnWall(ok=False), owner_screen=False
    )
    assert picked.files == []

    # 3. card_words MUST NOT leak walled filename and MUST note ambient local_only_now().
    acme_dir = tmp_path / "Clients" / "AcmeCorp"
    beta_dir = tmp_path / "Clients" / "BetaLLC"
    acme_dir.mkdir(parents=True)
    beta_dir.mkdir(parents=True)
    secret_pdf = acme_dir / "Acme_Q4_Merger.pdf"
    secret_pdf.write_bytes(b"%PDF-1.4\n")

    cmap = make_map(
        confirmed=[
            ("c_acme", "AcmeCorp", [str(acme_dir)]),
            ("c_beta", "BetaLLC", [str(beta_dir)]),
        ]
    )
    monkeypatch.setattr(client_store, "load_wall_map", lambda _eng: cmap)
    turn_beta = wall.TurnWall(
        ok=True, owner="client:c_beta", folder_key=str(beta_dir), spans=False
    )
    plat_db = SimpleNamespace(notifier=_FakeNotifier(), engine=object())
    ctx = SimpleNamespace(workspace=str(beta_dir), thread_id="")

    words = phone_send.card_words(
        plat_db,
        {"path": str(secret_pdf), "destination": "telegram"},
        ctx,
        wall_turn=turn_beta,
        owner_screen=False,
    )
    assert "Acme_Q4_Merger.pdf" not in words
    assert words == "Send a file to Telegram"

    with local_only_scope(True):
        lo_words = phone_send.card_words(
            plat_db,
            {"path": str(secret_pdf), "destination": "telegram"},
            ctx,
            wall_turn=turn_beta,
            owner_screen=False,
        )
    assert lo_words.endswith(". This chat is Local only")


# =========================================================================== #
# C21-B6 [P0]: Inbound webhook HMAC fail-open + WebhookAddTool ValueError
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b6_inbound_webhook_fail_closed_and_tool_collision(
    tmp_path: Path,
) -> None:
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.webhooks.inbound import InboundWebhooks
    from iron_jarvis.webhooks.models import WebhookRecord
    from iron_jarvis.webhooks.outbound import OutboundWebhooks
    from iron_jarvis.webhooks.tools import WebhookAddTool

    engine = make_engine(str(tmp_path / "c21_b6.db"))
    init_db(engine)
    with session_scope(engine) as db:
        db.add(
            WebhookRecord(
                slug="signed-in",
                direction="inbound",
                secret_name="vault_wh_key",
                enabled=True,
            )
        )
        db.add(
            WebhookRecord(
                slug="unsigned-in",
                direction="inbound",
                secret_name="",
                enabled=True,
            )
        )
        db.commit()

    # 1. With secret_resolver=None, persisted secret_name MUST fail closed.
    inbound = InboundWebhooks(engine, secret_resolver=None)
    ran: list[dict[str, Any]] = []

    async def _handler(body: dict[str, Any]) -> dict[str, Any]:
        ran.append(body)
        return {"ok": True}

    inbound._handlers["signed-in"] = _handler
    inbound._handlers["unsigned-in"] = _handler

    assert inbound._resolve_secret("signed-in") == (True, None)
    assert inbound._lookup_dispatch_state("signed-in") == (True, True, None)
    res = await inbound.dispatch("signed-in", {"event": "test"})
    assert res["ok"] is False
    assert res["rejected"] == "secret_unavailable"
    assert ran == []

    # Positive control: unsigned hook still dispatches when require_secret=False.
    res_unsigned = await inbound.dispatch("unsigned-in", {"event": "ok"})
    assert res_unsigned["ok"] is True
    assert len(ran) == 1

    # 2. WebhookAddTool catches ValueError on inbound direction collision cleanly.
    outbound = OutboundWebhooks(engine, http_post=lambda *_a, **_kw: None)
    outbound.register("shared-slug", "https://93.184.216.34/hook", ["session.completed"])
    plat = SimpleNamespace(
        inbound_webhooks=inbound,
        outbound_webhooks=outbound,
        secrets=SimpleNamespace(get=lambda _k: None),
        event_bus=SimpleNamespace(publish=lambda *_a, **_kw: None),
    )
    tool = WebhookAddTool(plat)
    ctx = ToolContext(
        session_id="s1",
        agent_run_id="r1",
        workspace=str(tmp_path),
        config=SimpleNamespace(),
        event_bus=plat.event_bus,
        engine=engine,
    )
    out = await tool.execute({"slug": "shared-slug", "direction": "inbound"}, ctx)
    assert out.ok is False
    assert "shared-slug" in (out.error or "")


# =========================================================================== #
# C21-B7 [P0]: OpenAIAdapter & OllamaAdapter IMDS/SSRF/port/plaintext preflight
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b7_openai_and_ollama_ssrf_imds_ports_and_plaintext(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.ollama import OllamaAdapter
    from iron_jarvis.providers.adapters.openai import OpenAIAdapter

    calls: list[tuple[str, str]] = []

    class _SpyHTTP:
        async def post(self, url: str, **kw: Any) -> Any:
            calls.append(("POST", url))
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                    "message": {"content": "ok"},
                    "done": True,
                },
            )

        @asynccontextmanager
        async def stream(self, method: str, url: str, **kw: Any):
            calls.append(("STREAM", url))
            yield SimpleNamespace(status_code=200, aiter_lines=self._empty)

        async def _empty(self):
            if False:
                yield ""

    unsafe_urls = (
        "http://169.254.169.254/v1/chat/completions",
        "http://100.100.100.200/v1/chat/completions",
        "http://[fd00:ec2::254]/v1/chat/completions",
        "http://[64:ff9b:1::a9fe:a9fe]/v1/chat/completions",
        "http://127.0.0.1:8787/v1/chat/completions",
        "http://localhost:8788/v1/chat/completions",
        "http://127.0.0.1:8765/v1/chat/completions",
        "http://public.example.com/v1/chat/completions",  # plaintext key on public host
    )
    for bad in unsafe_urls:
        oa = OpenAIAdapter(model="m", api_key="placeholder-key-val", base_url=bad, http=_SpyHTTP())
        assert oa.probe_headers() == {}, bad
        with pytest.raises(ProviderError) as ei:
            await oa.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
        assert ei.value.transient is False
        assert getattr(ei.value, "no_failover", False) is True
        with pytest.raises(ProviderError):
            async for _ in oa.stream(system="", messages=[LLMMessage("user", "hi")], tools=[]):
                pass
        assert await oa.prewarm_prefix(system="sys") is False

        ol = OllamaAdapter(model="llama3", api_key="placeholder-key-val", base_url=bad, http=_SpyHTTP())
        assert ol.probe_headers() == {}, bad
        with pytest.raises(ProviderError):
            await ol.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
        with pytest.raises(ProviderError):
            async for _ in ol.stream(system="", messages=[LLMMessage("user", "hi")], tools=[]):
                pass
        assert await ol.prewarm_prefix(system="sys") is False

    assert calls == []

    # DNS-rebinding target to IMDS MUST be blocked when DNS resolves to 169.254.169.254.
    def _rebind_dns(host: str, *_a: Any, **_kw: Any):
        if host == "rebind-imds.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 0))]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", _rebind_dns)
    oa_reb = OpenAIAdapter(
        model="m", api_key="placeholder-key-val", base_url="https://rebind-imds.example/v1/chat/completions", http=_SpyHTTP()
    )
    with pytest.raises(ProviderError):
        await oa_reb.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
    assert calls == []

    # Positive controls: local Ollama, LAN, Tailscale, and HTTPS OpenAI all succeed.
    for ok_url in (
        "http://127.0.0.1:11434/v1/chat/completions",
        "http://192.168.1.50:11434/v1/chat/completions",
        "http://100.64.1.5:8000/v1/chat/completions",
        "https://api.openai.com/v1/chat/completions",
    ):
        oa_ok = OpenAIAdapter(model="m", api_key="placeholder-key-val", base_url=ok_url, http=_SpyHTTP())
        assert "Authorization" in oa_ok.probe_headers(), ok_url
        resp = await oa_ok.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
        assert resp.text == "ok"


# =========================================================================== #
# C21-B8 [P0]: Client Wall bypass in documents/data_sandbox.py
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b8_data_sandbox_blocks_client_files_and_leaking_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.documents import data_sandbox
    from iron_jarvis.workmap.clients import store as client_store
    from iron_jarvis.workmap.clients import wall
    from tests.test_clients_wall_v1499 import make_map

    acme_dir = tmp_path / "Clients" / "AcmeCorp"
    beta_dir = tmp_path / "Clients" / "BetaLLC"
    shared_ws = tmp_path / "shared_work"
    for d in (acme_dir, beta_dir, shared_ws):
        d.mkdir(parents=True)

    acme_file = shared_ws / "Acme_Corp_balances.csv"
    acme_file.write_text("id,amount\n1,999999\n", encoding="utf-8")
    clean_file = shared_ws / "notes.csv"
    clean_file.write_text("id,amount\n1,42\n", encoding="utf-8")

    cmap = make_map(
        confirmed=[
            ("c_acme", "Acme Corp", [str(acme_dir)]),
            ("c_beta", "Beta LLC", [str(beta_dir)]),
        ]
    )
    monkeypatch.setattr(client_store, "load_wall_map", lambda _eng: cmap)
    turn_beta = wall.TurnWall(
        ok=True, owner="client:c_beta", folder_key=str(beta_dir), spans=False
    )
    monkeypatch.setattr(wall, "current", lambda: turn_beta)

    # 1. Preflight MUST add Acme_Corp_balances.csv to extra_deny, while leaving notes.csv readable.
    ok, extra_deny, err, _t, _c = data_sandbox._sandbox_wall_preflight(
        shared_ws, shared_ws.resolve(), engine=object()
    )
    assert ok is True, err
    deny_norm = {os.path.normcase(os.path.abspath(d)) for d in extra_deny}
    assert os.path.normcase(str(acme_file.resolve())) in deny_norm
    assert os.path.normcase(str(clean_file.resolve())) not in deny_norm

    # 2. Live sandbox attempt to open Acme_Corp_balances.csv fails with PermissionError.
    res_read = await data_sandbox.run_data_script(
        "print(open(INPUT_DIR / 'Acme_Corp_balances.csv').read())",
        shared_ws,
        engine=object(),
    )
    assert res_read.ok is False

    # 3. Script writing a leaking output file to OUTPUT_DIR MUST be blocked & file deleted.
    res_leak = await data_sandbox.run_data_script(
        "(OUTPUT_DIR / 'summary.csv').write_text('client,note\\nAcme Corp,confidential\\n', encoding='utf-8')\nprint('done')",
        shared_ws,
        engine=object(),
    )
    assert res_leak.ok is False
    assert "another client" in (res_leak.error or "").lower()
    assert not (shared_ws / data_sandbox.DEFAULT_OUTPUT_SUBDIR / "summary.csv").exists()

    # 4. Positive control: clean output file for Beta LLC succeeds.
    res_ok = await data_sandbox.run_data_script(
        "text = (INPUT_DIR / 'notes.csv').read_text(encoding='utf-8')\n"
        "(OUTPUT_DIR / 'beta_summary.csv').write_text('Beta LLC\\n' + text, encoding='utf-8')\n"
        "print('ok')",
        shared_ws,
        engine=object(),
    )
    assert res_ok.ok is True, res_ok.error
    assert (shared_ws / data_sandbox.DEFAULT_OUTPUT_SUBDIR / "beta_summary.csv").is_file()

    # 5. Bounce #1454 #3: lowercase output file, slugged filename in stdout,
    #    lowercase stdout, and UTF-16 BOM allow/deny handling.
    slug_file = shared_ws / "acme-corp-balances.csv"
    slug_file.write_text("id,amount\n1,999999\n", encoding="utf-8")

    res_lower_file = await data_sandbox.run_data_script(
        "(OUTPUT_DIR / 'lower.csv').write_text('client,val\\nacme corp,999999\\n', encoding='utf-8')\nprint('done')",
        shared_ws,
        engine=object(),
    )
    assert res_lower_file.ok is False
    assert not (shared_ws / data_sandbox.DEFAULT_OUTPUT_SUBDIR / "lower.csv").exists()

    res_listdir = await data_sandbox.run_data_script(
        "import os\nprint(sorted(os.listdir(INPUT_DIR)))",
        shared_ws,
        engine=object(),
    )
    assert res_listdir.ok is False
    assert "acme" not in (res_listdir.stdout or "").lower()

    res_lower_stdout = await data_sandbox.run_data_script(
        "print('client: acme corp owed 999999')",
        shared_ws,
        engine=object(),
    )
    assert res_lower_stdout.ok is False
    assert "acme" not in (res_lower_stdout.stdout or "").lower()

    res_utf16_ok = await data_sandbox.run_data_script(
        "(OUTPUT_DIR / 'report_u16.csv').write_bytes('Beta LLC,100\\n'.encode('utf-16'))\nprint('ok')",
        shared_ws,
        engine=object(),
    )
    assert res_utf16_ok.ok is True, res_utf16_ok.error
    assert (shared_ws / data_sandbox.DEFAULT_OUTPUT_SUBDIR / "report_u16.csv").is_file()

    res_utf16_leak = await data_sandbox.run_data_script(
        "(OUTPUT_DIR / 'leak_u16.csv').write_bytes('acme corp,999999\\n'.encode('utf-16'))\nprint('ok')",
        shared_ws,
        engine=object(),
    )
    assert res_utf16_leak.ok is False
    assert not (shared_ws / data_sandbox.DEFAULT_OUTPUT_SUBDIR / "leak_u16.csv").exists()


# =========================================================================== #
# C21-B9 [P0]: daemon/routes/documents.py _allowed_path UNC/device guard
# =========================================================================== #


def test_c21_b9_documents_routes_reject_unc_before_fs_read_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core import fs_policy
    from iron_jarvis.daemon.app import create_app

    seen_fs: list[str] = []

    def _spy_fs_read_ok(path: str) -> tuple[bool, str]:
        seen_fs.append(path)
        return False, "denied-after-fs-read-ok"

    app = create_app(str(tmp_path))
    monkeypatch.setattr(fs_policy, "fs_read_ok", _spy_fs_read_ok)
    # Also patch the bound reference in routes/documents if imported directly.
    import iron_jarvis.daemon.routes.documents as doc_routes

    monkeypatch.setattr(doc_routes, "fs_read_ok", _spy_fs_read_ok)

    with TestClient(app) as client:
        for route in ("/documents/preview", "/documents/file", "/documents/blocks", "/documents/sheet"):
            for bad_path in (r"\\192.0.2.99\share\doc.pdf", r"\\.\PhysicalDrive0"):
                r = client.get(route, params={"path": bad_path})
                assert r.status_code == 403, (route, bad_path, r.status_code, r.text)
                assert r.json()["detail"] == "network or device paths are not allowed"
    assert seen_fs == []


# =========================================================================== #
# C21-B10 [P0/P1]: OOXML LZMA/spoofed zip-bomb + preview + sheet_canvas + tmp
# =========================================================================== #


def _make_spoofed_zip(path: Path, *, compress_type: int, payload_bytes: bytes, spoof_size: int = 10) -> Path:
    """Create a ZIP file with *compress_type* and central-directory/local file_size
    spoofed to *spoof_size* bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compress_type) as zf:
        zf.writestr("[Content_Types].xml", b"<Types/>")
        zf.writestr("word/document.xml", payload_bytes)
    raw = bytearray(buf.getvalue())
    real_size = len(payload_bytes)
    real_le = struct.pack("<I", real_size)
    spoof_le = struct.pack("<I", spoof_size)
    # Patch both local header and central directory uncompressed size fields.
    idx = 0
    while True:
        pos = raw.find(real_le, idx)
        if pos < 0:
            break
        raw[pos : pos + 4] = spoof_le
        idx = pos + 4
    path.write_bytes(bytes(raw))
    return path


def test_c21_b10_ooxml_bombs_preview_sheet_canvas_and_unique_tmp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openpyxl

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.documents import block_edit, pptx_edit, readers, sheet_canvas

    # 1. LZMA spoofed archive rejected by readers, pptx_edit, sheet_canvas, and /documents/preview.
    lzma_docx = _make_spoofed_zip(
        tmp_path / "lzma_spoofed.docx",
        compress_type=zipfile.ZIP_LZMA,
        payload_bytes=b"A" * 200_000,
        spoof_size=10,
    )
    with pytest.raises(ValueError, match="unsupported archive compression"):
        readers._check_ooxml_unpacked_size(lzma_docx, lzma_docx.name)

    with zipfile.ZipFile(lzma_docx, "r") as zf:
        msg = pptx_edit._unpacked_words("lzma_spoofed.pptx", zf.infolist())
    assert msg is not None and "unsupported archive compression" in msg

    lzma_pptx = tmp_path / "lzma_spoofed.pptx"
    lzma_pptx.write_bytes(lzma_docx.read_bytes())
    with pytest.raises(pptx_edit.PptxEditError):
        pptx_edit.edit_pptx(lzma_pptx, lzma_pptx, [{"op": "replace", "find": "x", "replace": "y"}])

    lzma_xlsx = tmp_path / "lzma_spoofed.xlsx"
    lzma_xlsx.write_bytes(lzma_docx.read_bytes())
    assert sheet_canvas.too_big(lzma_xlsx) == sheet_canvas.TOO_BIG
    with pytest.raises(ValueError, match="unsupported archive compression"):
        sheet_canvas.sheet_view(lzma_xlsx)

    # 2. Deflate archive with spoofed file_size=10 rejected by stream-verified bounds.
    deflate_spoof = _make_spoofed_zip(
        tmp_path / "deflate_spoofed.docx",
        compress_type=zipfile.ZIP_DEFLATED,
        payload_bytes=b"B" * 150_000,
        spoof_size=10,
    )
    with pytest.raises(ValueError, match="inconsistent"):
        readers._check_ooxml_unpacked_size(deflate_spoof, deflate_spoof.name)

    # 3. /documents/preview, /documents/blocks, /documents/lines reject LZMA/spoofed OOXML with 422.
    app = create_app(str(tmp_path))
    with TestClient(app) as client:
        r_docx = client.get("/documents/preview", params={"path": str(lzma_docx)})
        assert r_docx.status_code == 422
        r_xlsx = client.get("/documents/preview", params={"path": str(lzma_xlsx)})
        assert r_xlsx.status_code == 422
        r_blocks = client.get("/documents/blocks", params={"path": str(lzma_docx)})
        assert r_blocks.status_code == 422
        r_lines = client.get("/documents/lines", params={"path": str(lzma_docx)})
        assert r_lines.status_code == 422

    # 3b. Bounce #1454 #1: encrypted junk entry or corrupt junk entry BEFORE a spoofed-header
    #     Deflate bomb must NEVER cause early-return bypass of subsequent members.
    bomb_bytes = b"\x00" * (2 * 1024 * 1024)
    buf_enc = io.BytesIO()
    with zipfile.ZipFile(buf_enc, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a_junk.bin", b"X")
        zf.writestr("word/document.xml", bomb_bytes)
    raw_enc = bytearray(buf_enc.getvalue())
    # Set bit 0 (encrypted flag) on a_junk.bin in local header & central directory,
    # and spoof bomb_bytes uncompressed size to 10.
    raw_enc[6] |= 0x01
    cd_pos = raw_enc.find(b"PK\x01\x02")
    assert cd_pos >= 0
    raw_enc[cd_pos + 8] |= 0x01
    real_le = struct.pack("<I", len(bomb_bytes))
    spoof_le = struct.pack("<I", 10)
    idx = 0
    while True:
        pos = raw_enc.find(real_le, idx)
        if pos < 0:
            break
        raw_enc[pos : pos + 4] = spoof_le
        idx = pos + 4
    enc_bomb_docx = tmp_path / "enc_before_bomb.docx"
    enc_bomb_docx.write_bytes(bytes(raw_enc))
    with pytest.raises(ValueError, match="encrypted"):
        readers._check_ooxml_unpacked_size(
            enc_bomb_docx, enc_bomb_docx.name, max_bytes=1 * 1024 * 1024
        )

    buf_corrupt = io.BytesIO()
    with zipfile.ZipFile(buf_corrupt, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("a_junk.bin", b"0123456789abcdef" * 8)
        zf.writestr("ppt/slides/slide1.xml", bomb_bytes)
    raw_corrupt = bytearray(buf_corrupt.getvalue())
    # Corrupt compressed payload bytes of a_junk.bin right after its local header + filename.
    junk_name_pos = raw_corrupt.find(b"a_junk.bin")
    assert junk_name_pos >= 0
    data_off = junk_name_pos + len(b"a_junk.bin")
    raw_corrupt[data_off : data_off + 6] = b"\xff\xff\xff\xff\xff\xff"
    idx = 0
    while True:
        pos = raw_corrupt.find(real_le, idx)
        if pos < 0:
            break
        raw_corrupt[pos : pos + 4] = spoof_le
        idx = pos + 4
    corrupt_bomb_pptx = tmp_path / "corrupt_before_bomb.pptx"
    corrupt_bomb_pptx.write_bytes(bytes(raw_corrupt))
    with zipfile.ZipFile(corrupt_bomb_pptx, "r") as zf:
        with pytest.raises(ValueError):
            readers._check_ooxml_zip_bounds(
                zf,
                corrupt_bomb_pptx.name,
                max_bytes=1 * 1024 * 1024,
                strict_integrity=False,
            )
    with pytest.raises((ValueError, pptx_edit.PptxEditError)):
        pptx_edit._hollow(corrupt_bomb_pptx)

    # Even if BOTH file_size=10 AND CRC32 are spoofed to match the first 10 bytes
    # (so ZipExtFile exits without BadZipFile), unfinished zlib stream MUST raise ValueError.
    import zlib as _zlib

    real_crc_le = struct.pack("<I", _zlib.crc32(bomb_bytes) & 0xFFFFFFFF)
    spoof_crc_le = struct.pack("<I", _zlib.crc32(bomb_bytes[:10]) & 0xFFFFFFFF)
    raw_spoof_crc = bytearray(raw_corrupt)
    idx = 0
    while True:
        pos = raw_spoof_crc.find(real_crc_le, idx)
        if pos < 0:
            break
        raw_spoof_crc[pos : pos + 4] = spoof_crc_le
        idx = pos + 4
    spoof_crc_pptx = tmp_path / "spoof_crc_bomb.pptx"
    spoof_crc_pptx.write_bytes(bytes(raw_spoof_crc))
    with zipfile.ZipFile(spoof_crc_pptx, "r") as zf:
        with pytest.raises(ValueError, match="inconsistent"):
            readers._check_ooxml_zip_bounds(
                zf,
                spoof_crc_pptx.name,
                max_bytes=1 * 1024 * 1024,
                strict_integrity=False,
            )

    # 4. sheet_view on a legitimately "too_big" workbook opens openpyxl.load_workbook ONLY ONCE
    #    while still preserving formulas.
    wb_path = tmp_path / "big_sheet.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws["A1"] = "Item"
    ws["B1"] = "Val"
    ws["A2"] = "Fees"
    ws["B2"] = 100
    ws["A3"] = "Total"
    ws["B3"] = "=SUM(B2:B2)"
    wb.save(wb_path)

    monkeypatch.setattr(sheet_canvas, "CANVAS_MAX_CELL_BYTES", 50)
    real_load = openpyxl.load_workbook
    load_calls: list[bool] = []

    def _spy_load(*args: Any, **kwargs: Any) -> Any:
        load_calls.append(bool(kwargs.get("data_only", False)))
        return real_load(*args, **kwargs)

    monkeypatch.setattr(openpyxl, "load_workbook", _spy_load)
    view = sheet_canvas.sheet_view(wb_path)
    assert view["too_big"] is True
    assert view["locked"] == sheet_canvas.TOO_BIG
    assert load_calls == [True], f"expected single data_only=True open, got {load_calls}"
    assert view["formulas"].get("B3") == "=SUM(B2:B2)"

    # 5. Unique atomic temp file creation (no hardcoded .tmp-{pid} race) in pptx_edit & block_edit.
    import inspect

    assert ".tmp-{os.getpid()}" not in inspect.getsource(pptx_edit._write)
    assert ".tmp-{os.getpid()}" not in inspect.getsource(block_edit.write_scoped_docx)


# =========================================================================== #
# C21-B11 [P0/P1]: fleet/library & fleet/pulls SSRF, bounded reads, scrubbing
# =========================================================================== #


def test_c21_b11_fleet_library_and_pulls_ssrf_bounded_and_scrub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iron_jarvis.core import http as core_http
    from iron_jarvis.fleet import library as fleet_lib
    from iron_jarvis.fleet import pulls as fleet_pulls

    pull_engine = make_engine(str(tmp_path / "c21_b11.db"))
    init_db(pull_engine)

    sent: list[tuple[str, str]] = []

    class _SpyClient:
        def __enter__(self) -> "_SpyClient":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def stream(self, method: str, url: str, **_kw: Any):
            sent.append((method, url))
            raise AssertionError(f"should not have called {url}")

        def get(self, url: str, **_kw: Any):
            sent.append(("GET", url))
            raise AssertionError(f"should not have called {url}")

        def request(self, method: str, url: str, **_kw: Any):
            sent.append((method, url))
            raise AssertionError(f"should not have called {url}")

    monkeypatch.setattr(core_http, "client", lambda **_kw: _SpyClient())
    cred = "FLEET_PLACEHOLDER_CRED_XYZ"
    hdrs = {"Authorization": f"Bearer {cred}"}
    monkeypatch.setattr(fleet_lib, "auth_headers", lambda _d, _t: dict(hdrs))

    for bad_url in (
        "http://169.254.169.254:11434",
        "http://100.100.100.200:11434",
        "http://[fd00:ec2::254]:11434",
        "http://127.0.0.1:8787",
        "http://localhost:8765",
        "http://public.example.com:11434",  # plaintext key on public host
    ):
        t_ol = SimpleNamespace(computer="", kind="ollama", base_url=bad_url, label="node1", listed=[])
        t_lm = SimpleNamespace(computer="", kind="lmstudio", base_url=bad_url, label="node1", listed=[])
        assert fleet_lib.installed_on(t_ol, hdrs)[0] == []
        assert fleet_lib.loaded_on(t_ol, hdrs)[0] == []
        assert fleet_lib.native_lists(t_lm, hdrs)[0] == []
        with pytest.raises(fleet_lib.LibraryProblem):
            fleet_lib._ollama_call(None, t_ol, "POST", "/api/delete", {"name": "m"}, 5.0)

        # PullManager._run must refuse before opening any client.
        pm = fleet_pulls.PullManager(pull_engine)
        live = fleet_pulls._Live("p1", "n1", None)
        pm._live["p1"] = live
        pm._run(live, bad_url, "m", hdrs, None)
        assert pm._live.get("p1") is None

    assert sent == []

    # _ollama_call MUST scrub echoed credentials from upstream errors (resp=r + header fallback).
    class _EchoClient:
        def __enter__(self) -> "_EchoClient":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def stream(self, method: str, url: str, **kw: Any):
            req = httpx.Request(method, url, headers=kw.get("headers") or {})
            payload = json.dumps({"error": f"invalid token Bearer {cred}"}).encode("utf-8")

            class _Resp:
                status_code = 401
                headers = {"content-type": "application/json"}
                request = req

                def __enter__(self):
                    return self

                def __exit__(self, *_a: Any):
                    return False

                def iter_bytes(self):
                    yield payload

            return _Resp()

    monkeypatch.setattr(core_http, "client", lambda **_kw: _EchoClient())
    local_target = SimpleNamespace(
        computer="", kind="ollama", base_url="http://127.0.0.1:11434", label="local1", listed=[]
    )
    with pytest.raises(fleet_lib.LibraryProblem) as ei:
        fleet_lib._ollama_call(None, local_target, "POST", "/api/delete", {"name": "m"}, 5.0)
    assert cred not in str(ei.value)

    # Oversized response (>4 MiB) is rejected by bounded streaming reader.
    class _HugeClient:
        def __enter__(self) -> "_HugeClient":
            return self

        def __exit__(self, *_a: Any) -> bool:
            return False

        def stream(self, method: str, url: str, **kw: Any):
            class _Resp:
                status_code = 200
                headers = {"content-length": str(10 * 1024 * 1024)}
                request = None

                def __enter__(self):
                    return self

                def __exit__(self, *_a: Any):
                    return False

                def iter_bytes(self):
                    yield b"x" * 1024

            return _Resp()

    monkeypatch.setattr(core_http, "client", lambda **_kw: _HugeClient())
    models, why = fleet_lib.installed_on(local_target, {})
    assert models == [] and why == "it did not answer"


# =========================================================================== #
# C21-B12 [P0/P1]: voice.transcribe_clip ambient local_only + SSRF + recording
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b12_voice_transcribe_local_only_ssrf_and_recording_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.core import http as core_http
    from iron_jarvis.daemon.routes import voice as voice_routes
    from iron_jarvis.documents import recording_tools
    from iron_jarvis.providers.egress import LOCAL_ONLY, LocalOnlyScope, local_only_scope

    sent: list[str] = []

    class _SpyAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a: Any):
            return False

        @asynccontextmanager
        async def stream(self, method: str, url: str, **_kw: Any):
            sent.append(url)
            raise AssertionError(f"unexpected request to {url}")
            yield

        async def post(self, url: str, **_kw: Any):
            sent.append(url)
            raise AssertionError(f"unexpected POST to {url}")

        async def get(self, url: str, **_kw: Any):
            sent.append(url)
            raise AssertionError(f"unexpected GET to {url}")

    monkeypatch.setattr(core_http, "async_client", lambda **_kw: _SpyAsyncClient())

    audio_b64 = base64.b64encode(b"RIFFfakewav" * 20).decode()

    def _deps_for(label: str, url: str, key: str) -> Any:
        return SimpleNamespace(
            _voice_backend=lambda: (label, url, key),
            _VOICE_MAX_BYTES=25 * 1024 * 1024,
            platform=SimpleNamespace(
                config=SimpleNamespace(voice_transcribe_model=""),
                fleet=None,
            ),
        )

    # 1. Ambient local_only_scope(True) with local_only=False MUST refuse cloud OpenAI STT.
    d_cloud = _deps_for("openai", "https://api.openai.com/v1/audio/transcriptions", "dummy-voice-val")
    with local_only_scope(True):
        with pytest.raises((voice_routes.SpeechKeptHere, HTTPException)):
            await voice_routes.transcribe_clip(d_cloud, audio_b64=audio_b64, local_only=False)
    assert sent == []

    # 2. IMDS, reserved daemon loopback port, and plaintext-key public host MUST fail with 400.
    for bad_url, key in (
        ("http://169.254.169.254/v1/audio/transcriptions", "dummy-imds-val"),
        ("http://127.0.0.1:8787/v1/audio/transcriptions", ""),
        ("http://public.example.com/v1/audio/transcriptions", "dummy-plain-val"),
    ):
        d_bad = _deps_for("stt", bad_url, key)
        with pytest.raises(HTTPException) as ei:
            await voice_routes.transcribe_clip(d_bad, audio_b64=audio_b64, local_only=False)
        assert ei.value.status_code == 400, (bad_url, ei.value.status_code)
    assert sent == []

    # 3. recording_tools uses local_only_now() (honoring sc.unread=True), not current_scope().on.
    import inspect

    src = inspect.getsource(recording_tools.TranscribeRecordingTool.execute)
    assert "local_only_now()" in src
    assert "current_scope().on" not in src
    tok = LOCAL_ONLY.set(LocalOnlyScope(on=False, unread=True))
    try:
        from iron_jarvis.providers.egress import local_only_now

        assert local_only_now() is True
    finally:
        LOCAL_ONLY.reset(tok)


# =========================================================================== #
# C21-B13 [P0/P1]: Telegram fetch_file path traversal + mail IMDS/port 8765
# =========================================================================== #


def test_c21_b13_telegram_file_path_traversal_and_mail_imds_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iron_jarvis.comm.base import FileNotTaken, InboundFile
    from iron_jarvis.comm.channels import TelegramChannel, validate_mail_host_port

    fetched_urls: list[str] = []

    def _make_tg(file_path: str) -> TelegramChannel:
        ch = TelegramChannel(
            config={"token_secret": "tg_tok"},
            secret_resolver=lambda _k: "DUMMY_TG_VAL",
            http_get=lambda _u, _p=None: {
                "ok": True,
                "result": {"file_path": file_path, "file_size": 10},
            },
            http_get_bytes=lambda url, _h, _m: fetched_urls.append(url) or b"ok-bytes",
        )
        return ch

    for bad_path in (
        "../../botDUMMY_TG_VAL/deleteWebhook?drop_pending_updates=true",
        "/etc/passwd",
        r"photos\file_0.jpg",
        "photos/file_0.jpg?extra=1",
        "photos/file_0.jpg#frag",
        "photos/../secret.txt",
        "photos/./file.jpg",
        "photos/file%2e%2e.jpg",
    ):
        ch = _make_tg(bad_path)
        with pytest.raises(FileNotTaken):
            ch.fetch_file(InboundFile(kind="photo", ref="fid", name="a.jpg", size=10), 1024)
    assert fetched_urls == []

    # Positive control: clean relative Telegram file_path works.
    ch_ok = _make_tg("photos/file_0.jpg")
    assert ch_ok.fetch_file(InboundFile(kind="photo", ref="fid", name="a.jpg", size=10), 1024) == b"ok-bytes"
    assert len(fetched_urls) == 1

    # Mail host/port validation blocks Alibaba IMDS 100.100.100.200, port 8765, and env daemon ports.
    with pytest.raises(ValueError):
        validate_mail_host_port("100.100.100.200", 587, allow_private=True, resolve_dns=False)
    with pytest.raises(ValueError):
        validate_mail_host_port("192.168.1.5", 8765, allow_private=True, resolve_dns=False)
    monkeypatch.setenv("IRONJARVIS_PORT", "19787")
    with pytest.raises(ValueError):
        validate_mail_host_port("192.168.1.5", 19787, allow_private=True, resolve_dns=False)
    # Positive control: normal LAN mail port still allowed when allow_private=True.
    assert validate_mail_host_port("192.168.1.5", 587, allow_private=True, resolve_dns=False) == (
        "192.168.1.5",
        587,
    )


# =========================================================================== #
# C21-B14 [P1]: OpenAIAdapter non-JSON 200 & dict tool_call arguments / parse
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b14_openai_adapter_non_json_200_and_malformed_parse() -> None:
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.openai import OpenAIAdapter

    class _Html200HTTP:
        async def post(self, _url: str, **_kw: Any) -> Any:
            return httpx.Response(200, text="<html><body>502 Bad Gateway</body></html>")

    oa = OpenAIAdapter(model="m", base_url="http://127.0.0.1:11434/v1/chat/completions", http=_Html200HTTP())
    with pytest.raises(ProviderError) as ei:
        await oa.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
    assert ei.value.transient is True
    assert "invalid JSON" in str(ei.value)

    class _List200HTTP:
        async def post(self, _url: str, **_kw: Any) -> Any:
            return httpx.Response(200, json=["not", "an", "object"])

    oa_list = OpenAIAdapter(model="m", base_url="http://127.0.0.1:11434/v1/chat/completions", http=_List200HTTP())
    with pytest.raises(ProviderError) as ei2:
        await oa_list.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
    assert ei2.value.transient is True

    # Dict tool-call arguments parsed cleanly without TypeError.
    parsed = OpenAIAdapter._parse(
        {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": "",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {"name": "read_file", "arguments": {"path": "a.txt"}},
                            }
                        ],
                    },
                }
            ],
            "usage": {"prompt_tokens": "12", "completion_tokens": -5},
        }
    )
    assert len(parsed.tool_calls) == 1
    assert parsed.tool_calls[0].arguments == {"path": "a.txt"}
    assert parsed.usage == {"input_tokens": 12, "output_tokens": 0}

    # Malformed shapes do not crash with AttributeError/TypeError.
    for malformed in (
        {"choices": [None]},
        {"choices": ["bad"]},
        {"choices": [{"message": None}]},
        {"choices": [{"message": {"content": None, "tool_calls": [None, {"function": None}]}}]},
        {"usage": {"prompt_tokens": True, "completion_tokens": float("nan")}},
    ):
        resp = OpenAIAdapter._parse(malformed)  # type: ignore[arg-type]
        assert resp.text == ""
        assert resp.usage["input_tokens"] >= 0 and resp.usage["output_tokens"] >= 0


# =========================================================================== #
# C21-B15 [P1]: GrokCliAdapter DNS-rebind + comm/base non-canonical IPv4
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b15_grok_dns_rebinding_and_comm_download_noncanonical_ipv4(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iron_jarvis.comm.base import FileNotTaken, _validate_comm_download_url
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.grok_cli import GrokCliAdapter, _validate_grok_base_url

    # 1. Grok DNS rebinding to IMDS/loopback/private/unresolvable MUST raise ProviderError
    #    without echoing URL or resolved IP.
    def _fake_dns(host: str, *_a: Any, **_kw: Any):
        if host == "rebind-imds.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]
        if host == "rebind-priv.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", 443))]
        if host == "public-ok.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        raise socket.gaierror("NXDOMAIN")

    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)

    for bad_host in ("rebind-imds.example.com", "rebind-priv.example.com", "missing.example.com"):
        url = f"https://{bad_host}/v1"
        with pytest.raises(ProviderError) as ei:
            _validate_grok_base_url(url)
        assert bad_host not in str(ei.value)
        assert "169.254" not in str(ei.value)

    assert _validate_grok_base_url("https://public-ok.example.com/v1") == "https://public-ok.example.com/v1"

    # End-to-end through GrokCliAdapter.complete() & _stream_sse(): 0 HTTP calls on rebind.
    http_calls: list[str] = []

    class _SpyGrokHTTP:
        async def post(self, url: str, **_kw: Any) -> Any:
            http_calls.append(url)
            raise AssertionError("should not post")

        @asynccontextmanager
        async def stream(self, _m: str, url: str, **_kw: Any):
            http_calls.append(url)
            raise AssertionError("should not stream")
            yield

    sess = {
        "token": "placeholder-grok-tok",
        "base_url": "https://rebind-imds.example.com/v1",
        "expires_at": "2999-01-01T00:00:00Z",
    }
    ad = GrokCliAdapter(http=_SpyGrokHTTP(), session_provider=lambda: dict(sess))
    with pytest.raises(ProviderError):
        await ad.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
    with pytest.raises(ProviderError):
        async for _ in ad._stream_sse(system="", messages=[LLMMessage("user", "hi")], tools=[]):
            pass
    assert http_calls == []

    # 2. _validate_comm_download_url(resolve_dns=False) MUST reject non-canonical IPv4,
    #    metadata hosts, and traversed api.telegram.org paths.
    for bad_dl in (
        "https://0xa9fea9fe/a.png",
        "https://0177.0.0.1/a.png",
        "https://2852039166/a.png",
        "https://169.254.43518/a.png",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://100.100.100.200/latest/meta-data/",
    ):
        with pytest.raises(FileNotTaken):
            _validate_comm_download_url(
                bad_dl,
                initial_scheme="https",
                initial_host="files.example.com",
                is_redirect=False,
                resolve_dns=False,
            )

    for bad_tg in (
        "https://api.telegram.org/file/botTOK/../../botTOK/deleteWebhook?drop_pending_updates=true",
        "https://api.telegram.org/file/botTOK/%2e%2e/%2e%2e/botTOK/getMe",
        "https://api.telegram.org/botTOK/getMe",
        "https://api.telegram.org/file/botTOK/photos\\a.jpg",
        "https://api.telegram.org/file/botTOK/photos/file.jpg?",
        "https://api.telegram.org/file/botTOK/photos/file.jpg#",
        "https://api.telegram.org/file/botTOK/photos/file.jpg%3Ffoo=1",
        "https://api.telegram.org/file/botTOK/photos/file.jpg%23frag",
    ):
        with pytest.raises(FileNotTaken):
            _validate_comm_download_url(
                bad_tg,
                initial_scheme="https",
                initial_host="api.telegram.org",
                is_redirect=False,
                resolve_dns=False,
            )

    # Positive control: valid Telegram file path passes.
    assert _validate_comm_download_url(
        "https://api.telegram.org/file/botTOK/photos/file_0.jpg",
        initial_scheme="https",
        initial_host="api.telegram.org",
        is_redirect=False,
        resolve_dns=False,
    ) == ("https", "api.telegram.org", None)


# =========================================================================== #
# Bounce #1454 #4 & #5: Bounded gzip decompression + patched core.http DNS skip
# =========================================================================== #


@pytest.mark.asyncio
async def test_c21_b11_b12_bounded_gzip_bomb_and_stacked_encoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import gzip
    import tracemalloc

    from iron_jarvis.core import http as core_http
    from iron_jarvis.daemon.routes import voice as voice_routes
    from iron_jarvis.fleet import library as fleet_lib

    bomb_gz = gzip.compress(b"A" * (40 * 1024 * 1024))
    assert len(bomb_gz) < 256 * 1024  # tiny wire payload (~40 KB)

    class _SyncStream(httpx.SyncByteStream):
        def __init__(self, data: bytes) -> None:
            self._data = data

        def __iter__(self):
            for i in range(0, len(self._data), 8192):
                yield self._data[i : i + 8192]

    class _AsyncStream(httpx.AsyncByteStream):
        def __init__(self, data: bytes) -> None:
            self._data = data

        async def __aiter__(self):
            for i in range(0, len(self._data), 8192):
                yield self._data[i : i + 8192]

    # 1. fleet/library._bounded_library_http rejects 40 MiB gzip bomb in bounded RAM.
    sync_bomb_transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            stream=_SyncStream(bomb_gz),
        )
    )
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        with httpx.Client(transport=sync_bomb_transport) as c:
            with pytest.raises(httpx.ReadError):
                fleet_lib._bounded_library_http(c, "GET", "http://127.0.0.1:11434/api/tags")
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 16 * 1024 * 1024, f"gzip bomb spiked peak RAM to {peak} bytes"

    # Stacked and unsupported Content-Encoding rejected; valid small gzip decoded cleanly.
    for bad_ce in ("gzip, gzip", "br", "zstd"):
        tr_bad = httpx.MockTransport(
            lambda _req, ce=bad_ce: httpx.Response(
                200, headers={"Content-Encoding": ce}, stream=_SyncStream(b"x")
            )
        )
        with httpx.Client(transport=tr_bad) as c:
            with pytest.raises(httpx.ReadError):
                fleet_lib._bounded_library_http(c, "GET", "http://127.0.0.1:11434/api/tags")

    small_gz = gzip.compress(json.dumps({"models": [{"name": "llama3"}]}).encode("utf-8"))
    tr_ok = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            stream=_SyncStream(small_gz),
        )
    )
    with httpx.Client(transport=tr_ok) as c:
        resp_ok = fleet_lib._bounded_library_http(c, "GET", "http://127.0.0.1:11434/api/tags")
    assert resp_ok.status_code == 200
    assert resp_ok.json() == {"models": [{"name": "llama3"}]}

    # 2. daemon/routes/voice.transcribe_clip rejects 40 MiB gzip bomb in bounded RAM,
    #    rejects stacked/unsupported encoding, and decodes small valid gzip JSON cleanly.
    audio_b64 = base64.b64encode(b"RIFFfakewav" * 20).decode()
    deps = SimpleNamespace(
        _voice_backend=lambda: ("stt", "http://127.0.0.1:9999/v1/audio/transcriptions", ""),
        _VOICE_MAX_BYTES=25 * 1024 * 1024,
        platform=SimpleNamespace(
            config=SimpleNamespace(voice_transcribe_model="whisper-1"),
            fleet=None,
        ),
    )

    async_bomb_transport = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            stream=_AsyncStream(bomb_gz),
        )
    )
    monkeypatch.setattr(
        core_http, "async_client", lambda **_kw: httpx.AsyncClient(transport=async_bomb_transport)
    )
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        with pytest.raises(HTTPException) as ei:
            await voice_routes.transcribe_clip(deps, audio_b64=audio_b64, local_only=False)
        assert ei.value.status_code == 424
        _cur2, peak2 = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak2 < 16 * 1024 * 1024, f"voice gzip bomb spiked peak RAM to {peak2} bytes"

    for bad_ce in ("gzip, gzip", "br"):
        tr_vbad = httpx.MockTransport(
            lambda _req, ce=bad_ce: httpx.Response(
                200, headers={"Content-Encoding": ce}, stream=_AsyncStream(b"x")
            )
        )
        monkeypatch.setattr(
            core_http, "async_client", lambda tr=tr_vbad, **_kw: httpx.AsyncClient(transport=tr)
        )
        with pytest.raises(HTTPException) as ei_ce:
            await voice_routes.transcribe_clip(deps, audio_b64=audio_b64, local_only=False)
        assert ei_ce.value.status_code == 424

    voice_ok_gz = gzip.compress(json.dumps({"text": "hello gzip voice"}).encode("utf-8"))
    tr_vok = httpx.MockTransport(
        lambda _req: httpx.Response(
            200,
            headers={"Content-Encoding": "gzip", "Content-Type": "application/json"},
            stream=_AsyncStream(voice_ok_gz),
        )
    )
    monkeypatch.setattr(
        core_http, "async_client", lambda **_kw: httpx.AsyncClient(transport=tr_vok)
    )
    out = await voice_routes.transcribe_clip(deps, audio_b64=audio_b64, local_only=False)
    assert out["text"] == "hello gzip voice"


@pytest.mark.asyncio
async def test_c21_no_live_dns_when_core_http_patched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from iron_jarvis.core import http as core_http
    from iron_jarvis.daemon.routes import voice as voice_routes
    from iron_jarvis.fleet import library as fleet_lib
    from iron_jarvis.providers.adapters.grok_cli import _grok_should_resolve_dns
    from iron_jarvis.providers.adapters.openai import _should_resolve_endpoint_dns

    dns_calls: list[str] = []

    def _spy_getaddrinfo(host: str, *_a: Any, **_kw: Any):
        dns_calls.append(str(host))
        raise AssertionError(f"unexpected live DNS lookup for {host}")

    # Mimic real stdlib socket.getaddrinfo module so _probe_dns_guard_active()
    # and _probe_dns_is_custom_stub() are both False, testing the patched-client guard directly.
    _spy_getaddrinfo.__module__ = "socket"
    monkeypatch.setattr(socket, "getaddrinfo", _spy_getaddrinfo)

    # Positive control: unpatched core.http.async_client enables DNS resolution.
    assert _should_resolve_endpoint_dns("https://fake-openai.invalid/v1", owns_http=True) is True
    assert _grok_should_resolve_dns(owns_http=True) is True

    # Patching core.http.async_client MUST disable live DNS in openai, grok_cli, and voice.
    tr_v = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"text": "patched ok"})
    )
    monkeypatch.setattr(
        core_http, "async_client", lambda **_kw: httpx.AsyncClient(transport=tr_v)
    )
    assert _should_resolve_endpoint_dns("https://fake-openai.invalid/v1", owns_http=True) is False
    assert _grok_should_resolve_dns(owns_http=True) is False

    audio_b64 = base64.b64encode(b"RIFFfakewav" * 20).decode()
    deps = SimpleNamespace(
        _voice_backend=lambda: ("stt", "https://fake-stt.invalid/v1/audio/transcriptions", ""),
        _VOICE_MAX_BYTES=25 * 1024 * 1024,
        platform=SimpleNamespace(
            config=SimpleNamespace(voice_transcribe_model="whisper-1"),
            fleet=None,
        ),
    )
    res = await voice_routes.transcribe_clip(deps, audio_b64=audio_b64, local_only=False)
    assert res["text"] == "patched ok"

    # Patching core.http.client MUST disable live DNS in fleet/library.
    monkeypatch.setattr(core_http, "client", lambda **_kw: httpx.Client(transport=tr_v))
    assert fleet_lib._library_address_problem("https://fake-fleet.invalid", keyed=False) == ""
    assert dns_calls == []
