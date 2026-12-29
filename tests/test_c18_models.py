"""Cycle 18 Track 18B regression tests (`C18-B1`..`C18-B15`).

100% offline (`IJ_TEST_NO_NETWORK=1` clean), cross-OS Linux+Windows portable,
zero bare sleeps, dynamically constructed synthetic test secrets (never matching
GitHub secret-scanning patterns).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import socket
import threading
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, search_index, session_scope

pytestmark = pytest.mark.usefixtures("no_network")


def _syn_anthropic_key() -> str:
    return "sk-" + "ant-" + "api03-TESTC18SECRET9876543210abcdef"


def _syn_google_key() -> str:
    return "AI" + "za" + "SyC18Test" + "0123456789abcdefghijklmno"


def _syn_gh_token() -> str:
    return "gh" + "p_" + "C18SyntheticToken0123456789abcdef01"


def _syn_slack_app_tok() -> str:
    return "x" + "app-" + "1-C18TEST-999999999-SyntheticSecret"


def _add_confirmed_client(engine: Any, name: str, folder: str) -> dict[str, Any]:
    from iron_jarvis.workmap.clients import store as client_store

    return client_store.create(
        SimpleNamespace(engine=engine, event_bus=None),
        name=name,
        folder=folder,
    )


# =========================================================================== #
# C18-B1 (P0): MemorySteward._window() & plan() past contiguous client block
# =========================================================================== #
def test_c18_b1_steward_paginates_past_contiguous_client_walled_block(tmp_path: Path, monkeypatch):
    from iron_jarvis.core.models import Project
    from iron_jarvis.memory import steward as steward_mod
    from iron_jarvis.memory.steward import MemorySteward
    from iron_jarvis.workmap.clients import store as client_store

    eng = make_engine(str(tmp_path / "b1.db"))
    init_db(eng)
    idx = search_index(eng)

    acme_dir = tmp_path / "clients" / "acme"
    ops_dir = tmp_path / "internal_ops"
    acme_dir.mkdir(parents=True)
    ops_dir.mkdir(parents=True)
    _add_confirmed_client(eng, "Acme Corp", str(acme_dir))

    with session_scope(eng) as db:
        db.add(Project(id="proj_acme", name="Acme", root=str(acme_dir)))
        db.add(Project(id="proj_ops", name="Ops", root=str(ops_dir)))
        db.commit()

    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    # 3 contiguous client-owned chats followed by 2 non-client chats.
    for i in range(3):
        idx.sync_thread(
            f"chat_acme_{i}",
            "chat",
            f"Acme Tax {i}",
            "proj_acme",
            [{"role": "user", "content": f"Confidential Acme return {i}", "at": (now + timedelta(minutes=i)).isoformat()}],
        )
    for i in range(2):
        idx.sync_thread(
            f"chat_ops_{i}",
            "chat",
            f"Ops Note {i}",
            "proj_ops",
            [{"role": "user", "content": f"Team coffee preference {i}", "at": (now + timedelta(minutes=10 + i)).isoformat()}],
        )

    st = MemorySteward(SimpleNamespace(engine=eng, search_index=idx, config=SimpleNamespace()))
    win = st.window(limit=3)
    assert [h.ref for h in win.hits] == ["chat_ops_0", "chat_ops_1"]
    assert all("acme" not in h.ref for h in win.hits)

    plan = st.plan(limit=3)
    assert plan["empty"] is False
    assert plan["conversations"] == 2
    assert plan["refs"] == ["chat_ops_0", "chat_ops_1"]
    assert "Confidential Acme" not in plan["task"]
    assert "Team coffee preference" in plan["task"]

    # When an entire bounded scan cap consists only of excluded client chats,
    # plan() advances the cursor cleanly so the next plan() reaches later non-client chats.
    eng2 = make_engine(str(tmp_path / "b1_cap.db"))
    init_db(eng2)
    idx2 = search_index(eng2)
    _add_confirmed_client(eng2, "Acme Corp", str(acme_dir))
    with session_scope(eng2) as db:
        db.add(Project(id="proj_acme", name="Acme", root=str(acme_dir)))
        db.add(Project(id="proj_ops", name="Ops", root=str(ops_dir)))
        db.commit()
    for i in range(6):
        idx2.sync_thread(
            f"c_client_{i}",
            "chat",
            f"Acme {i}",
            "proj_acme",
            [{"role": "user", "content": f"Secret {i}", "at": (now + timedelta(minutes=i)).isoformat()}],
        )
    idx2.sync_thread(
        "c_ops_after",
        "chat",
        "After Wall",
        "proj_ops",
        [{"role": "user", "content": "Non-client fact after block", "at": (now + timedelta(minutes=30)).isoformat()}],
    )
    monkeypatch.setattr(steward_mod, "MIN_SCAN", 2)
    monkeypatch.setattr(steward_mod, "DOCS_PER_CONVERSATION", 1)
    monkeypatch.setattr(steward_mod, "MAX_SKIP_PAGES", 2)
    st2 = MemorySteward(SimpleNamespace(engine=eng2, search_index=idx2, config=SimpleNamespace()))

    p1 = st2.plan(limit=2)
    assert p1["empty"] is True
    assert p1["cursor"] != ""
    assert st2.cursor() == p1["cursor"]

    p2 = st2.plan(limit=2)
    assert p2["empty"] is False
    assert p2["refs"] == ["c_ops_after"]
    assert "Non-client fact after block" in p2["task"]

    # Fail closed if Client Wall cannot be read: never leaks and never advances cursor.
    eng3 = make_engine(str(tmp_path / "b1_fail.db"))
    init_db(eng3)
    idx3 = search_index(eng3)
    idx3.sync_thread(
        "c_any",
        "chat",
        "Any",
        "",
        [{"role": "user", "content": "Hello", "at": now.isoformat()}],
    )
    monkeypatch.setattr(
        client_store,
        "load_wall_map",
        lambda _e: (_ for _ in ()).throw(client_store.ClientsUnreadable("db locked")),
    )
    st3 = MemorySteward(SimpleNamespace(engine=eng3, search_index=idx3, config=SimpleNamespace()))
    p_fail = st3.plan()
    assert p_fail["empty"] is True
    assert "Client Wall" in p_fail["reason"]
    assert st3.cursor() == ""


# =========================================================================== #
# C18-B2 (P0): Search by Meaning blocks Ollama :cloud & LiteLLM cloud aliases
# =========================================================================== #
def test_c18_b2_meaning_blocks_ollama_cloud_and_litellm_cloud_aliases(tmp_path: Path, monkeypatch):
    from iron_jarvis.fleet.upstreams import PLACE_CLOUD, PLACE_LOCAL, RouteTable, Upstream
    from iron_jarvis.memory import meaning as M
    from iron_jarvis.memory import meaning_history as MH

    home = tmp_path / "home"
    home.mkdir()
    cloud_choice = M.choice_id(M.KIND_OLLAMA, "nomic-embed-text:cloud", "http://127.0.0.1:11434")
    M.update(home, value=cloud_choice)

    # 1. boot_embedder holds saved Ollama :cloud choice as HELD_UNUSABLE.
    cfg = SimpleNamespace(home=home, embedder_provider="auto", ollama_base_url="http://127.0.0.1:11434", embedder_model="nomic-embed-text")
    sw = M.boot_embedder(cfg, reachable=lambda _u: True)
    assert sw.model == "mock"
    assert sw.held == cloud_choice
    assert sw.held_why == M.HELD_UNUSABLE

    # 2. boot_embedder in "auto" mode refuses embedder_model="nomic-embed-text:cloud".
    home_auto = tmp_path / "home_auto"
    home_auto.mkdir()
    cfg_auto = SimpleNamespace(
        home=home_auto,
        embedder_provider="auto",
        ollama_base_url="http://127.0.0.1:11434",
        embedder_model="nomic-embed-text:cloud",
    )
    sw_auto = M.boot_embedder(cfg_auto, reachable=lambda _u: True)
    assert sw_auto.model == "mock"

    # 3. meaning_history.live() returns None for :cloud embedder on localhost.
    cloud_emb = SimpleNamespace(model="nomic-embed-text:cloud", base_url="http://127.0.0.1:11434")
    assert MH.live(cloud_emb) is None
    local_emb = SimpleNamespace(model="nomic-embed-text:latest", base_url="http://127.0.0.1:11434")
    assert MH.live(local_emb) is not None

    # 4. _resolve() & prepare() refuse Ollama :cloud even on registered local server.
    ollama_target = SimpleNamespace(
        id="ollama", label="Ollama", kind="ollama", base_url="http://127.0.0.1:11434", this_pc=True, listed=()
    )
    litellm_target = SimpleNamespace(
        id="proxy1",
        label="Local LiteLLM",
        kind="litellm",
        base_url="http://127.0.0.1:4000",
        this_pc=True,
        listed=[{"id": "text-embedding-3-small"}, {"id": "bge-m3-local"}],
    )
    monkeypatch.setattr(M, "TARGETS", lambda _d: [ollama_target, litellm_target])
    monkeypatch.setattr(M, "BUILTIN", lambda: None)
    monkeypatch.setattr(
        M,
        "MODELS_ON",
        lambda _d, t: (list(t.listed), "") if t.kind != "ollama" else ([{"id": "nomic-embed-text:cloud"}], ""),
    )

    d_no_routes = SimpleNamespace(platform=SimpleNamespace(config=cfg), fleet=SimpleNamespace(routes_for=lambda _id: None))
    with pytest.raises(ValueError, match="leave your network"):
        M._resolve(d_no_routes, cloud_choice)
    with pytest.raises(ValueError, match="leave your network"):
        M.prepare(d_no_routes, cloud_choice)

    # 5. discover() fails closed on LiteLLM without RouteTable (excludes text-embedding-3-small).
    found_no_routes, _probs = M.discover(d_no_routes)
    assert found_no_routes == []

    # 6. discover() with RouteTable excludes cloud upstream and allows proven local upstream.
    rt = RouteTable(
        entries=(
            Upstream(alias="text-embedding-3-small", model="openai/text-embedding-3-small", place=PLACE_CLOUD),
            Upstream(alias="bge-m3-local", model="ollama/bge-m3", place=PLACE_LOCAL),
        )
    )
    d_with_routes = SimpleNamespace(
        platform=SimpleNamespace(config=cfg),
        fleet=SimpleNamespace(routes_for=lambda tid: rt if tid == "proxy1" else None),
    )
    found_routes, _probs2 = M.discover(d_with_routes)
    assert [c["model"] for c in found_routes] == ["bge-m3-local"]

    cloud_litellm_choice = M.choice_id(M.KIND_OPENAI, "text-embedding-3-small", "http://127.0.0.1:4000")
    with pytest.raises(ValueError, match="leave your network"):
        M._resolve(d_with_routes, cloud_litellm_choice)

    # Unlisted LiteLLM alias (table.place() is None) also fails closed.
    unknown_litellm_choice = M.choice_id(M.KIND_OPENAI, "unlisted-embed", "http://127.0.0.1:4000")
    with pytest.raises(ValueError, match="leave your network"):
        M._resolve(d_with_routes, unknown_litellm_choice)
    assert M._stays_local("litellm", "unlisted-embed", "http://127.0.0.1:4000") is False

    # 7. Stale cached LiteLLM choice in meaning-search.json when TARGETS(d) no longer
    #    lists that server MUST NOT pass _resolve("on") or _resolve("<bare name>").
    stale_home = tmp_path / "home_stale"
    stale_home.mkdir()
    M.update(
        stale_home,
        value=None,
        last_choice=cloud_litellm_choice,
        found=[{"choice": cloud_litellm_choice, "kind": M.KIND_OPENAI, "model": "text-embedding-3-small", "where": "http://127.0.0.1:4000"}],
    )
    stale_cfg = SimpleNamespace(home=stale_home, embedder_provider="auto", ollama_base_url="http://127.0.0.1:11434", embedder_model="nomic-embed-text")
    d_empty = SimpleNamespace(platform=SimpleNamespace(config=stale_cfg), fleet=SimpleNamespace(routes_for=lambda _id: None))
    with monkeypatch.context() as mp:
        mp.setattr(M, "TARGETS", lambda _d: [])
        with pytest.raises(ValueError):
            M._resolve(d_empty, "on")
        with pytest.raises(ValueError):
            M._resolve(d_empty, "text-embedding-3-small")

    # 8. meaning_history.live() & reread_pass() reject OpenAICompatEmbedder with
    #    _upstream_place=PLACE_CLOUD even when d=None, and build_base/prepare propagate it.
    from iron_jarvis.memory.embeddings import OpenAICompatEmbedder, SwitchableEmbedder

    cloud_compat = OpenAICompatEmbedder("http://127.0.0.1:4000", "text-embedding-3-small", upstream_place=PLACE_CLOUD)
    assert MH.live(cloud_compat) is None
    sw_cloud = SwitchableEmbedder(cloud_compat)
    plat_cloud = SimpleNamespace(
        config=stale_cfg,
        embedder=sw_cloud,
        engine=None,
    )
    M.update(stale_home, value=cloud_litellm_choice)
    assert M.reread_pass(plat_cloud)["skipped"] == "not on this network"

    local_built = M.build_base(M.KIND_OPENAI, "bge-m3-local", "http://127.0.0.1:4000", upstream_place=PLACE_LOCAL)
    assert getattr(local_built, "_upstream_place", None) == PLACE_LOCAL

    # 9. boot_embedder refuses Ollama :cloud even when provider="ollama" on non-private URL.
    home_pub_cloud = tmp_path / "home_pub_cloud"
    home_pub_cloud.mkdir()
    cfg_pub_cloud = SimpleNamespace(
        home=home_pub_cloud,
        embedder_provider="ollama",
        ollama_base_url="http://public-ollama.example.com:11434",
        embedder_model="nomic-embed-text:cloud",
    )
    sw_pub_cloud = M.boot_embedder(cfg_pub_cloud, reachable=lambda _u: True)
    assert sw_pub_cloud.model == "mock"


# =========================================================================== #
# C18-B3 (P0): Client Wall isolation in phone_send.phone_card & media.send_to_phone
# =========================================================================== #
def test_c18_b3_phone_send_and_media_enforce_client_wall(tmp_path: Path):
    from iron_jarvis.comm import media, phone_send
    from iron_jarvis.comm.notifier import Notifier
    from iron_jarvis.comm.prompts import PendingPromptStore
    from iron_jarvis.workmap.clients import wall as client_wall
    from tests._fakes.phone_back import FakeTelegramBack, telegram_back

    eng = make_engine(str(tmp_path / "b3.db"))
    init_db(eng)

    folder_a = tmp_path / "AcmeCorp"
    folder_b = tmp_path / "BetaIndustries"
    folder_a.mkdir()
    folder_b.mkdir()
    acme_file = folder_a / "acme_memo.txt"
    beta_file = folder_b / "beta_tax_return.pdf"
    acme_file.write_bytes(b"Acme memo content")
    beta_file.write_bytes(b"Beta confidential tax return")

    _add_confirmed_client(eng, "Acme Corp", str(folder_a))
    _add_confirmed_client(eng, "Beta Industries", str(folder_b))

    fake = FakeTelegramBack([])
    notifier = Notifier()
    notifier.add_channel("telegram", telegram_back(fake, chat_id="4242"))

    plat = SimpleNamespace(engine=eng, notifier=notifier, event_bus=None)
    who = SimpleNamespace(
        channel="telegram",
        sender_id="u1",
        thread_id="t1",
        local_only=False,
        store=PendingPromptStore(eng),
    )

    acme_turn, _acme_map = client_wall.turn_and_map(eng, str(folder_a), "")
    assert acme_turn.owner is not None and acme_turn.owner.startswith("client:")

    tok_screen = client_wall.OWNER_SCREEN.set(False)
    try:
        with client_wall.turn_scope(acme_turn):
            # 1. phone_card MUST block Client B's file during Client A's turn.
            card_b = phone_send.phone_card(plat, who, beta_file)
            assert card_b.ok is False

            # 2. phone_card ALLOWS Client A's own file during Client A's turn.
            card_a = phone_send.phone_card(plat, who, acme_file)
            assert card_a.ok is True

            # 3. send_to_phone MUST block Client B's file during Client A's turn (across to_thread).
            out_b = asyncio.run(
                media.send_to_phone(
                    plat,
                    str(beta_file),
                    origin=media.ORIGIN_CHAT,
                    destination="telegram",
                    said_yes=True,
                )
            )
            assert out_b.status == "nothing"
            assert fake.uploads == []

            # 4. send_to_phone ALLOWS Client A's own file during Client A's turn.
            out_a = asyncio.run(
                media.send_to_phone(
                    plat,
                    str(acme_file),
                    origin=media.ORIGIN_CHAT,
                    destination="telegram",
                    said_yes=True,
                )
            )
            assert out_a.status == "sent"
            assert [u["name"] for u in fake.uploads] == ["acme_memo.txt"]
    finally:
        client_wall.OWNER_SCREEN.reset(tok_screen)


# =========================================================================== #
# C18-B4 (P0): Secret masking across external LTM connectors & error paths
# =========================================================================== #
def test_c18_b4_ltm_external_append_and_errors_mask_secrets():
    from iron_jarvis.ltm.http_rag import HttpRagConfig, HttpRagConnector
    from iron_jarvis.ltm.mcp_brain import McpBrainConnector
    from iron_jarvis.ltm.onedrive import OneDriveConnector
    from iron_jarvis.ltm.ssh import SSHBrainConnector

    sec_a = _syn_anthropic_key()
    sec_gh = _syn_gh_token()

    # 1. CloudDriveConnector (via OneDriveConnector) masks title & content before upload.
    uploaded: list[tuple[str, str]] = []

    def _od_handler(req: httpx.Request) -> httpx.Response:
        uploaded.append((str(req.url), req.content.decode("utf-8")))
        return httpx.Response(201, json={"id": "ok1", "webUrl": "https://onedrive.live.com/ok1"})

    od = OneDriveConnector(
        token_resolver=lambda: "tok",
        http=httpx.Client(transport=httpx.MockTransport(_od_handler)),
    )
    od.append(f"Key {sec_a}", f"Body has {sec_a} and {sec_gh}")
    assert uploaded
    assert sec_a not in uploaded[0][0]
    assert sec_a not in uploaded[0][1]
    assert sec_gh not in uploaded[0][1]

    # 2. SSHBrainConnector masks title & content before SFTP write.
    written_ssh: dict[str, str] = {}

    class _FakeSftpFile:
        def __init__(self, path: str, mode: str) -> None:
            self._path = path
            self._mode = mode

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self) -> bytes:
            return b""

        def write(self, data: str) -> None:
            written_ssh[self._path] = data

    class _FakeSftp:
        def open(self, path: str, mode: str = "r"):
            if mode == "r":
                raise FileNotFoundError(path)
            return _FakeSftpFile(path, mode)

        def stat(self, path: str):
            raise FileNotFoundError(path)

    ssh_conn = SSHBrainConnector(
        host="notes.example.com",
        remote_path="/srv/notes",
        sftp_factory=lambda: _FakeSftp(),
    )
    ssh_conn.append(f"SSH {sec_a}", f"Secret {sec_a} and {sec_gh}")
    assert written_ssh
    for p, body in written_ssh.items():
        assert sec_a not in p and sec_a not in body and sec_gh not in body

    # 3. HttpRagConnector masks title & content on append, and masks error details.
    rag_bodies: list[dict[str, Any]] = []

    def _rag_ok(req: httpx.Request) -> httpx.Response:
        rag_bodies.append(json.loads(req.content.decode("utf-8")))
        return httpx.Response(200, json={"id": "doc1"})

    rag = HttpRagConnector(
        name="rag1",
        endpoint_url="https://rag.example.com/search",
        http=httpx.Client(transport=httpx.MockTransport(_rag_ok)),
        config=HttpRagConfig(ingest_url="https://rag.example.com/ingest"),
    )
    rag.append(f"RAG {sec_a}", f"Payload {sec_a}")
    assert rag_bodies
    assert sec_a not in json.dumps(rag_bodies)

    def _rag_fail(_req: httpx.Request) -> httpx.Response:
        raise RuntimeError(f"upstream failed with {sec_a}")

    rag_bad = HttpRagConnector(
        name="rag_bad",
        endpoint_url="https://rag.example.com/search",
        http=httpx.Client(transport=httpx.MockTransport(_rag_fail)),
        config=HttpRagConfig(ingest_url="https://rag.example.com/ingest"),
    )
    with pytest.raises(RuntimeError) as ei:
        rag_bad.append("t", "c")
    assert sec_a not in str(ei.value)

    # 4. McpBrainConnector._failure_detail masks secrets.
    detail = McpBrainConnector._failure_detail(RuntimeError(f"auth failed: {sec_a} {sec_gh}"))
    assert sec_a not in detail
    assert sec_gh not in detail


# =========================================================================== #
# C18-B5 (P1): AnthropicFleetAdapter SSRF/plaintext guard + fleet route fixes
# =========================================================================== #
def test_c18_b5_anthropic_compat_and_fleet_routes(tmp_path: Path, monkeypatch):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.fleet.anthropic_compat import AnthropicFleetAdapter, address_problem
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.providers.adapters.base import ProviderError

    # 1. address_problem blocks IMDS, creds, query/fragment, plaintext public key.
    assert address_problem("http://169.254.169.254/v1") != ""
    assert address_problem("http://[fd00:ec2::254]/v1") != ""
    assert address_problem("http://[64:ff9b:1::169.254.169.254]/v1") != ""
    assert address_problem("http://[64:ff9b:1::100.100.100.200]/v1") != ""
    assert address_problem("http://metadata.google.internal/v1") != ""
    assert address_problem("http://user:pass@127.0.0.1:4000") != ""
    assert address_problem("http://127.0.0.1:4000/v1?x=1") != ""
    assert address_problem("http://127.0.0.1:4000/v1#frag") != ""
    assert address_problem("http://public.example.com/v1", keyed=True) != ""
    assert address_problem("https://public.example.com/v1", keyed=True) == ""
    assert address_problem("http://127.0.0.1:4000/v1", keyed=True) == ""
    assert address_problem("http://192.168.1.20:4000/v1", keyed=True) == ""
    assert address_problem("http://100.66.161.52:4000/v1", keyed=True) == ""

    # 2. _preflight & probe_headers enforce guard.
    key = _syn_anthropic_key()
    for bad_url in ("http://public.example.com/v1", "http://169.254.169.254/v1"):
        node = FleetNode(id="bad", base_url=bad_url, protocol="anthropic")
        ad = AnthropicFleetAdapter(node=node, credential=lambda: key)
        with pytest.raises(ProviderError):
            ad._preflight(key)
        hdrs = ad.probe_headers()
        assert "x-api-key" not in hdrs

    good_node = FleetNode(id="ok", base_url="http://127.0.0.1:4000", protocol="anthropic")
    good_ad = AnthropicFleetAdapter(node=good_node, credential=lambda: key)
    good_ad._preflight(key)
    assert good_ad.probe_headers().get("x-api-key") == key

    # 3. PATCH /fleet/nodes/{id} catches DNS-rebinding IMDS when attaching api_key_name.
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    fleet = app.state.d.fleet
    fleet.add(
        FleetNode(
            id="rebind1",
            label="Rebind",
            base_url="https://rebind.example.com/v1",
            source="user",
            routable=False,
        )
    )
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))],
    )
    r_patch = client.patch("/fleet/nodes/rebind1", json={"api_key_name": "endpoint_rebind_key"})
    assert r_patch.status_code == 400
    assert "metadata" in r_patch.json()["detail"].lower()

    # 4. POST /fleet/verify-all masks credentials in legacy base_url.
    fleet.add(
        FleetNode(
            id="cred1",
            label="Legacy Cred",
            base_url="http://alice:TopSecretCred99@127.0.0.1:9",
            source="user",
            routable=False,
        )
    )
    r_va = client.post("/fleet/verify-all")
    assert r_va.status_code == 200, r_va.text
    rows = {row["id"]: row for row in r_va.json().get("results") or r_va.json().get("nodes") or []}
    assert "cred1" in rows
    assert "TopSecretCred99" not in str(rows["cred1"]["base_url"])


# =========================================================================== #
# C18-B6 (P1): String-boolean allow_local: "false" SSRF bypass in LTM sources
# =========================================================================== #
def test_c18_b6_allow_local_string_false_cannot_bypass_ssrf(tmp_path: Path):
    from iron_jarvis.ltm.http_rag import HttpRagConfig, parse_ltm_bool
    from iron_jarvis.ltm.sources import CustomSourceStore, LTMSourceRecord, connector_from_record

    for falsy in ("false", "FALSE", "0", "no", "off", "", False, 0, None):
        assert parse_ltm_bool(falsy) is False
    for truthy in ("true", "TRUE", "1", "yes", "on", True, 1):
        assert parse_ltm_bool(truthy) is True

    cfg = HttpRagConfig.from_dict({"allow_local": "false"})
    assert cfg.allow_local is False

    eng = make_engine(str(tmp_path / "b6.db"))
    init_db(eng)
    store = CustomSourceStore(eng)

    with pytest.raises(ValueError):
        store.add(
            name="bad_rag",
            kind="http_rag",
            endpoint_url="http://127.0.0.1:8080/search",
            config_json=json.dumps({"allow_local": "false"}),
        )
    with pytest.raises(ValueError):
        store.add(
            name="bad_mcp",
            kind="mcp",
            endpoint_url="http://10.0.0.5:8080/mcp",
            config_json=json.dumps({"allow_local": "false"}),
        )

    rag_rec = LTMSourceRecord(
        name="r1",
        kind="http_rag",
        endpoint_url="https://rag.example.com/search",
        config_json=json.dumps({"allow_local": "false"}),
    )
    rag_conn = connector_from_record(rag_rec, secret_resolver=lambda _n: None, http_factory=lambda: None)
    assert rag_conn.config.allow_local is False

    mcp_rec = LTMSourceRecord(
        name="m1",
        kind="mcp",
        endpoint_url="https://mcp.example.com/sse",
        config_json=json.dumps({"allow_local": "false"}),
    )
    mcp_conn = connector_from_record(mcp_rec, secret_resolver=lambda _n: None, http_factory=lambda: None)
    assert mcp_conn._allow_local is False

    # Direct McpBrainConnector instantiation with string "false" must also coerce to False.
    from iron_jarvis.ltm.mcp_brain import McpBrainConnector

    direct_mcp = McpBrainConnector(name="m_direct", url="http://10.0.0.5:9000/sse", allow_local="false")  # type: ignore[arg-type]
    assert direct_mcp._allow_local is False


# =========================================================================== #
# C18-B7 (P1): OpenCode blocks LiteLLM Ollama :cloud & malformed litellm_params
# =========================================================================== #
def test_c18_b7_opencode_passthrough_blocks_ollama_cloud_and_malformed_shapes():
    from iron_jarvis.providers import opencode as oc

    class _Resp:
        def __init__(self, payload: Any) -> None:
            self._payload = payload
            self.status_code = 200

        def json(self) -> Any:
            return self._payload

    # 1. Local api_base + Ollama :cloud upstream model is classified as passthrough/cloud.
    payload_cloud = {
        "data": [
            {
                "model_name": "qwen-cloud-alias",
                "litellm_params": {
                    "api_base": "http://127.0.0.1:11434",
                    "model": "ollama/qwen3-coder:480b-cloud",
                },
            },
            {
                "model_name": "local-ok",
                "litellm_params": {
                    "api_base": "http://127.0.0.1:11434",
                    "model": "ollama/qwen3:8b",
                },
            },
            {
                "model_name": "bad-params",
                "litellm_params": "not-a-dict",
            },
        ]
    }
    pt = oc._passthrough_aliases("http://127.0.0.1:4000", http_get=lambda _u: _Resp(payload_cloud))
    assert pt == {"qwen-cloud-alias", "bad-params"}

    got = oc.local_models(
        runner=lambda *_a, **_kw: (0, "litellm/qwen-cloud-alias\nlitellm/bad-params\nlitellm/local-ok\n", ""),
        which=lambda _n: "/usr/bin/opencode",
        providers={"litellm": "http://127.0.0.1:4000/v1"},
        http_get=lambda _u: _Resp(payload_cloud),
    )
    assert got == ["litellm/local-ok"]

    # 2. Malformed non-list data fails closed -> None -> zero models admitted.
    pt_bad = oc._passthrough_aliases("http://127.0.0.1:4000", http_get=lambda _u: _Resp({"data": "not-a-list"}))
    assert pt_bad is None


# =========================================================================== #
# C18-B8 (P1): GrokCliAdapter validates base_url, handles non-dict SSE, masks errors
# =========================================================================== #
@pytest.mark.asyncio
async def test_c18_b8_grok_base_url_validation_and_sse_hardening():
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.grok_cli import GrokCliAdapter

    calls: list[str] = []

    class _RecordingHTTP:
        async def post(self, url, **_kw):
            calls.append(url)
            return SimpleNamespace(status_code=200, text="")

        @asynccontextmanager
        async def stream(self, method, url, **_kw):
            calls.append(url)
            yield SimpleNamespace(status_code=200, aiter_lines=self._lines)

        async def _lines(self):
            yield 'data: "not-a-dict-string"'
            ev = {
                "type": "response.completed",
                "response": {
                    "output": [{"type": "message", "content": [{"type": "output_text", "text": "safe"}]}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            }
            yield f"data: {json.dumps(ev)}"

    # 1. Unsafe base_url blocked on BOTH complete() and stream() with 0 HTTP calls.
    for bad_url in (
        "http://169.254.169.254/v1",
        "http://cli-chat-proxy.grok.com/v1",
        "https://user:pw@cli-chat-proxy.grok.com/v1",
        "https://127.0.0.1/v1",
        "https://[64:ff9b:1::169.254.169.254]/v1",
    ):
        sess = {"token": "tok-c18", "base_url": bad_url, "expires_at": "2999-01-01T00:00:00Z"}
        ad = GrokCliAdapter(http=_RecordingHTTP(), session_provider=lambda s=sess: dict(s))
        with pytest.raises(ProviderError):
            await ad.complete(system="", messages=[LLMMessage("user", "hi")], tools=[])
        with pytest.raises(ProviderError):
            async for _ in ad._stream_sse(system="", messages=[LLMMessage("user", "hi")], tools=[]):
                pass
    assert calls == []

    # 2. Non-dict JSON SSE frame does not crash _stream_sse().
    good_sess = {
        "token": "tok-c18",
        "base_url": "https://cli-chat-proxy.grok.com/v1",
        "expires_at": "2999-01-01T00:00:00Z",
    }
    ad_ok = GrokCliAdapter(http=_RecordingHTTP(), session_provider=lambda: dict(good_sess))
    frames = [f async for f in ad_ok._stream_sse(system="", messages=[LLMMessage("user", "hi")], tools=[])]
    assert frames[-1]["type"] == "final"
    assert frames[-1]["response"].text == "safe"

    # 3. _parse_sse masks secret-shaped values when stream ends without response.completed.
    sec = _syn_anthropic_key()
    with pytest.raises(RuntimeError) as ei:
        GrokCliAdapter._parse_sse(f"data: leak {sec}\n")
    assert "response.completed" in str(ei.value)
    assert sec not in str(ei.value)


# =========================================================================== #
# C18-B9 (P1): comm/base SSRF on httpx_get/httpx_post_file + SlackSocketMode
# =========================================================================== #
@pytest.mark.asyncio
async def test_c18_b9_comm_ssrf_and_slack_socket_hardening(monkeypatch, caplog):
    from iron_jarvis.comm import base as comm_base
    from iron_jarvis.comm import slack_socket

    seen: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(httpx, "get", lambda url, **kw: seen.append(url))
        mp.setattr(httpx, "post", lambda url, **kw: seen.append(url))

        with pytest.raises(ValueError):
            comm_base.httpx_get("http://169.254.169.254/latest/meta-data/", {})
        with pytest.raises(ValueError):
            comm_base.httpx_post_file("http://169.254.169.254/latest/meta-data/", {}, None)
    assert seen == []

    # SlackSocketMode._default_open_ws rejects ws:// and IMDS URLs without echoing ticket.
    app_tok = _syn_slack_app_tok()

    class _BadPool:
        def post(self, _url: str, **_kw):
            return SimpleNamespace(
                json=lambda: {"ok": True, "url": f"ws://169.254.169.254:80/hijack?ticket={app_tok}"}
            )

    monkeypatch.setattr(comm_base, "_comm_http_client", lambda: _BadPool())
    with pytest.raises(ValueError) as ei:
        slack_socket._default_open_ws(app_tok)
    assert app_tok not in str(ei.value)

    # Accepts valid Slack wss:// URL.
    class _GoodPool:
        def post(self, _url: str, **_kw):
            return SimpleNamespace(
                json=lambda: {"ok": True, "url": "wss://wss-primary.slack.com/link/?ticket=abc"}
            )

    monkeypatch.setattr(comm_base, "_comm_http_client", lambda: _GoodPool())
    assert slack_socket._default_open_ws(app_tok).startswith("wss://wss-primary.slack.com/")

    # Malformed Slack hostnames (empty/leading-hyphen labels) are rejected.
    for bad_ws in (
        "wss://.slack.com/link",
        "wss://..slack.com/link",
        "wss://a..slack.com/link",
        "wss://-bad.slack.com/link",
    ):
        with pytest.raises(ValueError):
            slack_socket._validate_slack_ws_url(bad_ws)

    # _pump passes proxy=None when connect supports it and masks both logs and on_tick exceptions.
    got_kw: list[dict[str, Any]] = []
    tick_events: list[tuple[bool, BaseException | None]] = []
    stop = asyncio.Event()

    @asynccontextmanager
    async def _fake_connect(url: str, *, proxy: Any = "UNSET"):
        got_kw.append({"url": url, "proxy": proxy})
        stop.set()
        raise RuntimeError(f"handshake failed for wss://wss-primary.slack.com/?ticket={app_tok}")
        yield  # pragma: no cover

    sock = slack_socket.SlackSocketMode(
        SimpleNamespace(),
        SimpleNamespace(),
        lambda _n: None,
        lambda: {},
        open_ws=lambda _tok: f"wss://wss-primary.slack.com/link/?ticket={app_tok}",
        ws_connect=_fake_connect,
        on_tick=lambda ok, exc: tick_events.append((ok, exc)),
    )
    with caplog.at_level(logging.WARNING):
        await sock._pump("hq", app_tok, _fake_connect, stop=stop)
    assert got_kw and got_kw[0]["proxy"] is None
    assert app_tok not in caplog.text
    assert tick_events and tick_events[0][0] is False
    assert isinstance(tick_events[0][1], RuntimeError)
    assert app_tok not in str(tick_events[0][1])


# =========================================================================== #
# C18-B10 (P1): OneDrive Graph API path-traversal & empty-ID URL forgery
# =========================================================================== #
def test_c18_b10_onedrive_rejects_traversal_and_empty_ids():
    from iron_jarvis.ltm.onedrive import OneDriveConnector

    calls: list[str] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        calls.append(str(req.url))
        return httpx.Response(200, json={"value": []})

    client = httpx.Client(transport=httpx.MockTransport(_handler))
    for bad_folder in ("..", ".", "../other", "a/b", "a:b", "abc\n", " abc", "abc\r"):
        od = OneDriveConnector(token_resolver=lambda: "tok", http=client, folder=bad_folder)
        with pytest.raises(ValueError):
            od._search_files("tax", {}, 5)
        with pytest.raises(ValueError):
            od._upload("note", "body", {})

    od_ok = OneDriveConnector(token_resolver=lambda: "tok", http=client)
    for bad_id in ("", "..", ".", "id/../../etc", "id:colon", "bad id", "abc\n", " abc"):
        with pytest.raises(ValueError):
            od_ok._download({"id": bad_id}, {})
    assert calls == []

    # Valid OneDrive ID containing '!' works.
    od_good = OneDriveConnector(token_resolver=lambda: "tok", http=client, folder="01BYE5RZ!123_abc-9")
    assert od_good._search_files("tax", {}, 5) == []
    assert len(calls) == 1
    assert "/me/drive/items/01BYE5RZ%21123_abc-9/search" in calls[0]


# =========================================================================== #
# C18-B11 (P1): Provider failure EventBus payload masks secrets & bounds size
# =========================================================================== #
def test_c18_b11_router_failed_payload_masks_secrets_and_clips():
    from iron_jarvis.providers.router import _failed_payload

    sec_a = _syn_anthropic_key()
    sec_g = _syn_google_key()
    exc = RuntimeError(
        f"upstream failed with {sec_a} and {sec_g} at https://api.example.com?key=QuerySecret999 "
        + ("x" * 1000)
    )
    payload = _failed_payload("openai", exc)
    err = payload["error"]
    assert sec_a not in err
    assert sec_g not in err
    assert "QuerySecret999" not in err
    assert len(err) <= 500


# =========================================================================== #
# C18-B12 (P1): Mail password & secret scrubbing in compose & email route
# =========================================================================== #
def test_c18_b12_compose_and_email_route_scrub_passwords_and_tokens(tmp_path: Path, monkeypatch):
    from email.message import EmailMessage

    from iron_jarvis.comm import channels as comm_channels
    from iron_jarvis.comm import compose
    from iron_jarvis.daemon.app import create_app

    pw = r"P@ss'word\99"
    tok = _syn_anthropic_key()

    class _FakeEmailChannel:
        config = {
            "imap_host": "imap.example.com",
            "imap_port": 993,
            "host": "smtp.example.com",
            "port": 587,
            "username": "user@example.com",
            "password_secret": "email_pw",
        }

        def _resolve_secret(self, _name: str | None) -> str:
            return pw

    # 1. save_draft scrubs literal, repr-escaped, and bytes-wrapped password + token.
    class _BadImap:
        def login(self, _u: str, _p: str) -> None:
            raise RuntimeError(f"NO LOGIN failed raw={pw} repr={pw!r} bytes={pw.encode()!r} tok={tok}")

        def logout(self) -> None:
            pass

    monkeypatch.setattr(comm_channels, "validate_mail_host_port", lambda h, p, **_kw: (h, int(p)))
    monkeypatch.setattr(comm_channels, "_imap_connect", lambda h, p: _BadImap())
    msg = EmailMessage()
    msg["Subject"] = "Test"
    msg["From"] = "user@example.com"
    msg["To"] = "dest@example.com"
    msg.set_content("hello")

    draft_res = compose.save_draft(_FakeEmailChannel(), msg)
    assert draft_res["ok"] is False
    for leaked in (pw, repr(pw)[1:-1], pw.replace("\\", "\\\\"), tok):
        assert leaked not in draft_res["detail"]

    # 2. send_mail scrubs literal, repr-escaped, and bytes-wrapped password + token.
    class _BadSmtp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def starttls(self, **_kw) -> None:
            pass

        def login(self, _u: str, _p: str) -> None:
            raise RuntimeError(f"535 auth rejected ({pw!r}, {pw.encode()!r}, {tok})")

    monkeypatch.setattr(compose, "_smtp_connect", lambda h, p, **_kw: _BadSmtp())
    send_res = compose.send_mail(_FakeEmailChannel(), msg)
    assert send_res["ok"] is False
    for leaked in (pw, repr(pw)[1:-1], pw.replace("\\", "\\\\"), tok):
        assert leaked not in send_res["detail"]

    # 3. ledger_payload masks secrets in detail & subject.
    plan = compose.ComposePlan(
        mode="send",
        to=["dest@example.com"],
        cc=[],
        subject=f"Invoice {tok}",
        text="body",
        html="",
    )
    ledger = compose.ledger_payload("mail", plan, {"ok": False, "detail": f"err {tok}"})
    assert tok not in ledger["detail"]
    assert tok not in ledger["subject"]

    # 4. Route 502 masks secrets in response detail.
    app = create_app(str(tmp_path / "home"))
    ch = comm_channels.EmailChannel(
        {"host": "smtp.example.com", "port": 587, "username": "u@example.com", "from_addr": "u@example.com"}
    )
    app.state.platform.notifier.add_channel("mail", ch)
    monkeypatch.setattr(
        compose,
        "run_compose",
        lambda *_a, **_kw: {"ok": False, "detail": f"refused with {tok}"},
    )
    client = TestClient(app)
    resp = client.post(
        "/comm/email/compose",
        json={"mode": "send", "to": ["dest@example.com"], "subject": "Hi", "text": "Hello"},
    )
    assert resp.status_code == 502
    assert tok not in resp.json()["detail"]


# =========================================================================== #
# C18-B13 (P1): ZIP bomb decompression protection in excel_recalc
# =========================================================================== #
def test_c18_b13_excel_recalc_blocks_zip_bomb_and_keeps_normal_workbooks(tmp_path: Path, monkeypatch):
    import struct

    import openpyxl
    from openpyxl import Workbook

    from iron_jarvis.documents import excel_recalc as ER

    # 1. Normal workbook with formulas still recalculates and stores cleanly.
    normal = tmp_path / "normal.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["A1"] = 10
    ws["A2"] = 32
    ws["A3"] = "=SUM(A1:A2)"
    wb.save(normal)

    assert ER.too_large(normal) == ""
    res_ok = ER.store_results(normal, force_recalc=True)
    assert res_ok.stored == 1

    # 2. Zip-bomb .xlsx: tiny on disk (< 100 KB) with 30 MiB xl/media/bomb.bin.
    bomb = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(normal, "r") as zin, zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            zout.writestr(item, zin.read(item.filename))
        zout.writestr("xl/media/bomb.bin", b"\x00" * (30 * 1024 * 1024))

    assert bomb.stat().st_size < 100_000
    assert ER.too_large(bomb) != ""
    assert ER.cell_estimate(bomb) > ER.MAX_CELLS
    res_bomb = ER.store_results(bomb, force_recalc=True)
    assert res_bomb.stored == 0
    assert res_bomb.why_not != ""

    # 3. Spoofed-header ZIP bomb: 25 MiB xl/styles.xml whose local + central
    #    file_size headers are forged to 50 bytes MUST be caught BEFORE
    #    openpyxl.load_workbook ever runs.
    spoof_raw = tmp_path / "spoof_raw.xlsx"
    big_styles = b"<styleSheet>" + (b" " * (25 * 1024 * 1024)) + b"</styleSheet>"
    with zipfile.ZipFile(normal, "r") as zin, zipfile.ZipFile(spoof_raw, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            if item.filename == "xl/styles.xml":
                zout.writestr("xl/styles.xml", big_styles)
            else:
                zout.writestr(item, zin.read(item.filename))
    raw_bytes = bytearray(spoof_raw.read_bytes())
    real_len_le = struct.pack("<I", len(big_styles))
    forged_le = struct.pack("<I", 50)
    assert raw_bytes.count(real_len_le) >= 2
    spoof = tmp_path / "spoof_forged.xlsx"
    spoof.write_bytes(bytes(raw_bytes).replace(real_len_le, forged_le))
    with zipfile.ZipFile(spoof, "r") as zchk:
        assert zchk.getinfo("xl/styles.xml").file_size == 50

    loaded: list[str] = []
    with monkeypatch.context() as mp:
        mp.setattr(openpyxl, "load_workbook", lambda *a, **kw: loaded.append(str(a)))
        assert ER.too_large(spoof) != ""
        assert ER.cell_estimate(spoof) > ER.MAX_CELLS
        res_spoof = ER.store_results(spoof, force_recalc=True)
        assert res_spoof.stored == 0
        assert res_spoof.why_not != ""
    assert loaded == []

    # 4. _read_zip_bounded enforces ACTUAL decompressed bytes even if header is spoofed.
    import io

    class _SpoofZip:
        def __init__(self, payload: bytes) -> None:
            self._payload = payload
            self._info = zipfile.ZipInfo("xl/workbook.xml")
            self._info.file_size = 10  # spoofed tiny header
            self._info.compress_size = 10

        def getinfo(self, _name: str) -> zipfile.ZipInfo:
            return self._info

        def open(self, _info: Any, _mode: str = "r"):
            return io.BytesIO(self._payload)

    spoof_zip = _SpoofZip(b"<workbook>" + b"A" * 200_000 + b"</workbook>")
    with pytest.raises(ValueError, match="limit"):
        ER._read_zip_bounded(spoof_zip, spoof_zip._info, max_bytes=1024)  # type: ignore[arg-type]


# =========================================================================== #
# C18-B14 (P1): Slack Events post-dedup, post-allowlist, masked slack.event
# =========================================================================== #
def test_c18_b14_slack_events_dedup_allowlist_and_masked_bus(tmp_path: Path):
    from iron_jarvis.daemon.app import create_app

    signing = "8f742231b10e8888abcd99yyyzzz85a5"
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)

    r_add = client.post(
        "/comm/channels",
        json={
            "type": "slack",
            "name": "slack1",
            "config": {
                "token": "xoxb-test",
                "channel": "#general",
                "signing_secret": signing,
                "inbound_enabled": "true",
                "allowed_senders": "U_OK",
            },
        },
    )
    assert r_add.status_code == 200, r_add.text

    published: list[tuple[str, dict[str, Any]]] = []
    app.state.platform.event_bus.add_handler(lambda ev: published.append((str(ev.type), dict(ev.payload or {}))))

    def _post_event(payload_dict: dict[str, Any]) -> None:
        raw = json.dumps(payload_dict).encode("utf-8")
        ts = str(int(time.time()))
        sig = "v0=" + hmac.new(signing.encode(), f"v0:{ts}:".encode() + raw, hashlib.sha256).hexdigest()
        resp = client.post(
            "/comm/slack/events/slack1",
            content=raw,
            headers={"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig},
        )
        assert resp.status_code == 200 and resp.json().get("ok") is True

    sec = _syn_anthropic_key()

    # 1. Unauthorized user (posted twice) publishes ZERO slack.event.
    unauth = {
        "type": "event_callback",
        "event_id": "EvUnauth1",
        "event": {"type": "message", "text": f"leak {sec}", "user": "U_UNAUTHORIZED", "channel": "C1"},
    }
    _post_event(unauth)
    _post_event(unauth)
    assert [e for e in published if e[0] == "slack.event"] == []

    # 2. Bot message publishes ZERO slack.event.
    _post_event(
        {
            "type": "event_callback",
            "event_id": "EvBot1",
            "event": {"type": "message", "text": f"bot {sec}", "user": "U_OK", "bot_id": "B1", "channel": "C1"},
        }
    )
    assert [e for e in published if e[0] == "slack.event"] == []

    # 3. Authorized user posted twice with same event_id -> EXACTLY 1 slack.event, masked.
    auth = {
        "type": "event_callback",
        "event_id": "EvAuth1",
        "event": {"type": "app_mention", "text": f"deploy key {sec}", "user": "U_OK", "channel": "C1"},
    }
    _post_event(auth)
    _post_event(auth)
    slack_evs = [pl for t, pl in published if t == "slack.event"]
    assert len(slack_evs) == 1
    assert sec not in slack_evs[0]["text"]
    comm_evs = [pl for t, pl in published if t == "comm.received"]
    assert len(comm_evs) == 1
    assert sec not in comm_evs[0]["text"]


# =========================================================================== #
# C18-B15 (P1): WebhookAddTool.execute() offloads blocking DNS/vault/DB calls
# =========================================================================== #
@pytest.mark.asyncio
async def test_c18_b15_webhook_add_tool_offloads_blocking_calls_off_event_loop(tmp_path: Path, monkeypatch):
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.webhooks.outbound import OutboundWebhooks
    from iron_jarvis.webhooks.tools import WebhookAddTool

    eng = make_engine(str(tmp_path / "b15.db"))
    init_db(eng)

    loop_tid = threading.get_ident()
    dns_tids: list[int] = []
    secret_tids: list[int] = []
    inbound_tids: list[int] = []

    def _fake_dns(host, port, *a, **kw):
        dns_tids.append(threading.get_ident())
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", _fake_dns)

    class _FakeSecrets:
        def get(self, name: str) -> str:
            secret_tids.append(threading.get_ident())
            return "wh-secret-val"

    class _FakeInbound:
        def register(self, slug, handler, *, secret=None, secret_name=None):
            inbound_tids.append(threading.get_ident())

    plat = SimpleNamespace(
        engine=eng,
        secrets=_FakeSecrets(),
        outbound_webhooks=OutboundWebhooks(eng, http_post=lambda *_a, **_kw: None),
        inbound_webhooks=_FakeInbound(),
        event_bus=None,
        reflex_router=None,
    )
    tool = WebhookAddTool(plat)
    ctx = ToolContext(
        session_id="s1",
        agent_run_id="r1",
        config=SimpleNamespace(),
        event_bus=None,
        engine=eng,
        workspace=str(tmp_path),
    )

    res_out = await tool.execute(
        {
            "slug": "hook_out",
            "direction": "outbound",
            "target_url": "https://hooks.example.com/cb",
            "event_types": ["session.completed"],
            "secret_name": "webhook_hook_out",
        },
        ctx,
    )
    assert res_out.ok is True, res_out.error
    assert dns_tids and all(tid != loop_tid for tid in dns_tids)
    assert secret_tids and all(tid != loop_tid for tid in secret_tids)

    res_in = await tool.execute(
        {
            "slug": "hook_in",
            "direction": "inbound",
            "secret_name": "webhook_hook_in",
        },
        ctx,
    )
    assert res_in.ok is True, res_in.error
    assert inbound_tids and all(tid != loop_tid for tid in inbound_tids)
