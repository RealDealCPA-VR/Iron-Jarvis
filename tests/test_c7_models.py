"""Cycle 7B hardening regression tests (C7-B1 through C7-B13).

Covers all 13 empirically verified Track 7B findings with falsifiable tests:
  1.  C7-B1  (P0): Local-only / on-network HTTP clients disable httpx trust_env
                   so ambient HTTP_PROXY/HTTPS_PROXY/ALL_PROXY never exfiltrates
                   prompts, audio, gateway keys, or peer tokens.
  2.  C7-B2  (P0): Local-only workflow isolation in comm/prompts.handle_workflow_waiting,
                   workflows/engine resume/fail paths, and editor POST /workflows/run.
  3.  C7-B3  (P0): opencode-cli Local-only enforcement (empty default model,
                   is_local_url decimal/hex/special IPs, HTTP 401/403/5xx fail-closed,
                   and :cloud/-cloud model rejection).
  4.  C7-B4  (P0): OpenAIAdapter._consume_chat_stream raises httpx.RemoteProtocolError
                   on premature SSE EOF with empty tool-call arguments while keeping
                   complete non-empty calls without finish_reason intact.
  5.  C7-B5  (P0): .xlsx formula string literals (="SSN: ...", =HYPERLINK(...))
                   are redacted and verified on read-back (<f> and cached <v>).
  6.  C7-B6  (P1): PDF scan_document() and auto-detect redact_file() discover
                   and scrub /Info metadata, XMP /Metadata, and /Annots /A /URI.
  7.  C7-B7  (P1): Local-first routing (local_models, derive_tiers, _auto_concrete_default)
                   excludes public-URL custom, Ollama :cloud, and cloud-routing fleet proxies.
  8.  C7-B8  (P1): GoalEngine._judge_satisfaction passes pin=bool(session.provider)
                   so transient failures never fail over to another provider.
  9.  C7-B9  (P1): comm/prompts.handle_approval_requested scrubs Local-only build
                   session titles via notifier._title_only.
  10. C7-B10 (P1): async def Workflow and Fleet routes offload SQLite & atomic
                   registry writes via asyncio.to_thread.
  11. C7-B11 (P1): CachingEmbedder backend identity across SwitchableEmbedder.switch(),
                   /v1/chat/completions & /v1 normalization, and "index": None handling.
  12. C7-B12 (P2): comm/voice_note._off_network forwards platform and model to
                   voice._refuse_off_network so cloud-routed STT is refused immediately.
  13. C7-B13 (P2): ModelRouter retry backoff never jitters below Retry-After.
"""

from __future__ import annotations

import asyncio
import http.server
import json
import random
import socket
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import openpyxl
import pikepdf
import pytest
from lxml import etree

from iron_jarvis.comm.channels import DesktopChannel, MockChannel, TelegramChannel
from iron_jarvis.comm.notifier import Notifier, _title_only, format_event
from iron_jarvis.comm.prompts import (
    PendingPromptStore,
    approval_reminder,
    handle_approval_requested,
    handle_workflow_waiting,
)
from iron_jarvis.comm.threads import CommThreadStore
from iron_jarvis.comm import voice_note as VN
from iron_jarvis.core import http as core_http
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventBus, EventType, event_is_local_only
from iron_jarvis.core.models import Session
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import voice as voice_routes
from iron_jarvis.documents import pdf_redact, redact as redact_mod
from iron_jarvis.documents.redact import (
    NO_TEXT_LAYER_ERROR,
    _check_xlsx_output,
    redact_file,
    scan_document,
)
from iron_jarvis.documents.writers import write_document
from iron_jarvis.fleet import anthropic_compat, probes as fleet_probes
from iron_jarvis.fleet.models import FleetNode, ModelEntry, NodeSnapshot
from iron_jarvis.fleet.upstreams import RouteTable, Upstream
from iron_jarvis.goals.engine import GoalEngine
from iron_jarvis.goals.models import GoalContractRecord
from iron_jarvis.memory.embeddings import (
    CachingEmbedder,
    OpenAICompatEmbedder,
    SwitchableEmbedder,
    _ollama_host_root,
    _openai_root,
)
from iron_jarvis.peers import link as peers_link, model_relay
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import (
    discovery,
    egress,
    local as local_mod,
    opencode,
    routing as routing_mod,
)
from iron_jarvis.providers.adapters.base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
)
from iron_jarvis.providers.adapters.ollama import OllamaAdapter
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.adapters.opencode_cli import OpencodeCliAdapter
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.router import ModelRouter
from iron_jarvis.workflows.engine import Step, WorkflowDef, WorkflowEngine
from iron_jarvis.workflows.models import WAITING_UNTIL, WorkflowRunRecord
from iron_jarvis.workflows.store import WorkflowStore


# Inert test sentinels (never shaped like real credentials).
_TOK_GW = "sentinel-c7b1-local-gw-token-not-real"
_TOK_ANT = "sentinel-c7b1-ant-gw-token-not-real"
_TOK_PROBE = "sentinel-c7b1-probe-token-not-real"
_TOK_VOICE = "sentinel-c7b1-voice-token-not-real"
_TOK_PEER = "sentinel-c7b1-peer-token-not-real"
_TOK_RELAY = "sentinel-c7b1-relay-token-not-real"
_TOK_DISC = "sentinel-c7b1-disc-token-not-real"


# =========================================================================== #
# 1. C7-B1 (P0): trust_env=False on local/LAN/Local-only HTTP clients
# =========================================================================== #


def _unused_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _DummyProxy:
    """Ephemeral 127.0.0.1:0 HTTP proxy that records every proxied request."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        captured = self.requests

        class _Handler(http.server.BaseHTTPRequestHandler):
            def _record(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                if length:
                    self.rfile.read(length)
                captured.append((self.command, self.path, dict(self.headers.items())))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"proxied": true}')

            do_GET = _record
            do_POST = _record
            do_CONNECT = _record

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        self._srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)

    def __enter__(self) -> "_DummyProxy":
        self._thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self._srv.shutdown()
        self._srv.server_close()


@pytest.mark.asyncio
async def test_c7_b1_local_clients_ignore_ambient_http_proxy_env(monkeypatch):
    dead_port = _unused_loopback_port()
    dead_base = f"http://127.0.0.1:{dead_port}"

    with _DummyProxy() as proxy:
        monkeypatch.setenv("HTTP_PROXY", proxy.url)
        monkeypatch.setenv("HTTPS_PROXY", proxy.url)
        monkeypatch.setenv("ALL_PROXY", proxy.url)
        monkeypatch.setenv("http_proxy", proxy.url)
        monkeypatch.setenv("https_proxy", proxy.url)
        monkeypatch.setenv("all_proxy", proxy.url)
        monkeypatch.setenv("NO_PROXY", "")
        monkeypatch.setenv("no_proxy", "")

        # Anti-vacuity: bare httpx with trust_env=True DOES route to our dummy proxy.
        resp = httpx.get(f"{dead_base}/canary", timeout=2.0)
        assert resp.status_code == 200 and proxy.requests, "dummy proxy must intercept default httpx"
        proxy.requests.clear()

        # Reset cached fleet probe client so it constructs fresh under the proxy env.
        fleet_probes._close_probe_http_client()

        with egress.local_only_scope(True):
            # 1. OpenAIAdapter (local/custom) via _loop_http_client
            oa = OpenAIAdapter(
                model="local-qwen",
                api_key=_TOK_GW,
                base_url=f"{dead_base}/v1/chat/completions",
                provider_name="custom",
            )
            with pytest.raises(Exception):
                await oa.complete(
                    system="sys",
                    messages=[LLMMessage(role="user", content="LOCAL-SECRET-OPENAI")],
                    tools=[],
                )

            # 2. OllamaAdapter via _loop_http_client
            ol = OllamaAdapter(
                model="qwen3:8b",
                base_url=dead_base,
                provider_name="ollama",
            )
            with pytest.raises(Exception):
                await ol.complete(
                    system="sys",
                    messages=[LLMMessage(role="user", content="LOCAL-SECRET-OLLAMA")],
                    tools=[],
                )

            # 3. AnthropicFleetAdapter (_new_client)
            af = anthropic_compat.AnthropicFleetAdapter(
                node=FleetNode(
                    id="ant1",
                    base_url=dead_base,
                    protocol="anthropic",
                    routable=True,
                    default_model="claude-local",
                ),
                credential=lambda: _TOK_ANT,
            )
            with pytest.raises(Exception):
                await af.complete(
                    system="sys",
                    messages=[LLMMessage(role="user", content="LOCAL-SECRET-FLEET")],
                    tools=[],
                )

            # 4. fleet.probes._probe_http_client / _get
            with pytest.raises(Exception):
                fleet_probes._get(
                    f"{dead_base}/v1/models",
                    headers={"Authorization": f"Bearer {_TOK_PROBE}"},
                )

            # 5. peers.link._client
            async with peers_link._client() as c:
                with pytest.raises(Exception):
                    await c.get(
                        f"{dead_base}/peer/status",
                        headers={"Authorization": f"Bearer {_TOK_PEER}"},
                    )

            # 6. peers.model_relay._client
            async with model_relay._client() as c:
                with pytest.raises(Exception):
                    await c.post(
                        f"{dead_base}/v1/chat/completions",
                        headers={"Authorization": f"Bearer {_TOK_RELAY}"},
                        json={"prompt": "LOCAL-SECRET-RELAY"},
                    )

            # 7. daemon.routes.voice.transcribe_clip(..., local_only=True)
            fake_d = SimpleNamespace(
                _VOICE_MAX_BYTES=25 * 1024 * 1024,
                _voice_backend=lambda: (
                    "stt",
                    f"{dead_base}/v1/audio/transcriptions",
                    _TOK_VOICE,
                ),
                platform=SimpleNamespace(
                    config=SimpleNamespace(voice_transcribe_model="whisper-local"),
                    providers=None,
                    fleet=None,
                ),
            )
            with pytest.raises(Exception):
                await voice_routes.transcribe_clip(
                    fake_d,
                    data=b"RIFF....WAVEfmt ",
                    mime="audio/wav",
                    local_only=True,
                )

            # 8a. providers.opencode._passthrough_aliases
            opencode._passthrough_aliases(f"{dead_base}/v1")

            # 8b. providers.discovery._get_json
            with pytest.raises(Exception):
                discovery._get_json(
                    f"{dead_base}/v1/models",
                    {"Authorization": f"Bearer {_TOK_DISC}"},
                )

            # Also verify core.http helpers honor trust_env=False directly.
            with pytest.raises(Exception):
                core_http.get(f"{dead_base}/core-http", timeout=1.0, trust_env=False)

        assert proxy.requests == [], f"Local-only HTTP clients leaked through proxy: {proxy.requests}"
        fleet_probes._close_probe_http_client()


@pytest.mark.asyncio
async def test_c7_b1_loop_http_client_separates_trust_env_cache_entries():
    """A public-URL adapter cached with trust_env=True outside local_only_scope
    must NOT reuse that client when called inside local_only_scope(True)."""
    ad = OpenAIAdapter(
        model="gpt-4o-mini",
        api_key="sentinel-c7b1-pub",
        base_url="https://api.openai.com/v1/chat/completions",
        provider_name="openai",
    )
    c_public = ad._loop_http_client()
    with egress.local_only_scope(True):
        c_local = ad._loop_http_client()
    assert c_public is not c_local
    assert c_local._trust_env is False
    assert c_public._trust_env is True


# =========================================================================== #
# 2. C7-B2 (P0): Local-only workflow exfiltration (prompts, engine, editor)
# =========================================================================== #


class _ChatSpyChannel(TelegramChannel):
    supports_inbound = True

    def __init__(self) -> None:
        super().__init__(
            {"inbound_enabled": True, "chat_enabled": True, "allowed_senders": ["777"]}
        )
        self.sent: list[str] = []

    def has_credentials(self) -> bool:
        return True

    def is_authorized(self, sender_id: str) -> bool:
        return str(sender_id) == "777"

    def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(message)
        return {"ok": True, "detail": "sent"}


class _DesktopSpyChannel(DesktopChannel):
    def __init__(self) -> None:
        super().__init__({})
        self.sent: list[str] = []

    def send(self, message: str, **kwargs: Any) -> dict[str, Any]:
        self.sent.append(message)
        return {"ok": True, "detail": "sent"}


@pytest.mark.asyncio
async def test_c7_b2_local_only_workflow_waiting_retry_fail_and_editor_run(tmp_path, monkeypatch):
    from iron_jarvis.agents.orchestrator import Orchestrator

    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    platform.orchestrator = Orchestrator(platform)
    platform.goal_engine._orch = platform.orchestrator

    tg = _ChatSpyChannel()
    desk = _DesktopSpyChannel()
    notifier = Notifier()
    notifier.add_channel("telegram", tg)
    notifier.add_channel("desktop", desk)
    platform.notifier = notifier

    tstore = CommThreadStore(platform.engine)
    pstore = PendingPromptStore(platform.engine)
    thread = tstore.resolve("telegram", "777", "Val")

    # (1) handle_workflow_waiting refuses Local-only workflow.waiting (via payload stamp)
    res_lo_payload = handle_workflow_waiting(
        {
            "type": "workflow.waiting",
            "payload": {
                "run_id": "wfrun-secret-1",
                "workflow": "client_audit",
                "question": "Approve wire for Client Acme SSN 123-45-6789?",
                "local_only": True,
            },
        },
        store=pstore,
        notifier=notifier,
        thread_store=tstore,
    )
    assert res_lo_payload == []
    assert tg.sent == []
    assert pstore.newest_open("telegram", "777") is None
    assert tstore.history_body(thread.id) == []

    # (1b) Even WITHOUT payload["local_only"], a DB WorkflowRunRecord with local_only=True is blocked!
    with session_scope(platform.engine) as db:
        db.add(
            WorkflowRunRecord(
                id="wfrun-secret-db",
                workflow_name="client_audit",
                status="waiting",
                local_only=True,
                waiting_json=json.dumps({"index": 0, "step": "Ask", "question": "Secret?"}),
            )
        )
        db.commit()
    res_lo_db = handle_workflow_waiting(
        {
            "type": "workflow.waiting",
            "payload": {
                "run_id": "wfrun-secret-db",
                "workflow": "client_audit",
                "question": "Secret DB wire approval?",
            },
        },
        store=pstore,
        notifier=notifier,
        thread_store=tstore,
    )
    assert res_lo_db == []
    assert tg.sent == []

    # Anti-vacuity: non-local workflow.waiting DOES send and register.
    res_plain = handle_workflow_waiting(
        {
            "type": "workflow.waiting",
            "payload": {
                "run_id": "wfrun-plain-1",
                "workflow": "public_check",
                "question": "Continue public check?",
            },
        },
        store=pstore,
        notifier=notifier,
        thread_store=tstore,
    )
    assert len(res_plain) == 1 and len(tg.sent) == 1
    tg.sent.clear()
    desk.sent.clear()

    # (2) resume_after_answer: expect + retry on a local_only=True run stays off Telegram
    published: list[tuple[Any, dict[str, Any]]] = []
    real_publish = platform.event_bus.publish

    async def _spy_publish(etype, payload, **kw):
        published.append((str(etype), dict(payload or {})))
        return await real_publish(etype, payload, **kw)

    monkeypatch.setattr(platform.event_bus, "publish", _spy_publish)
    wf_engine = WorkflowEngine(platform, platform.orchestrator)

    wf_retry = WorkflowDef(
        name="client_retry_wf",
        local_only=True,
        steps=[
            Step(
                name="Gate",
                kind="ask",
                message="Approve Acme SSN 123-45-6789?",
                expect={"summary_contains": ["APPROVED"]},
                on_failure="retry",
            ),
        ],
    )
    parked = await wf_engine.run(wf_retry)
    assert parked.status == "waiting" and parked.local_only is True
    assert tg.sent == []
    published.clear()
    desk.sent.clear()

    # Unsatisfying answer triggers retry re-park OUTSIDE any outer local_only_scope
    assert egress.local_only_now() is False
    reparked = await wf_engine.resume_after_answer(parked, "nope")
    assert reparked.status == "waiting"
    assert tg.sent == [], "failed expect retry on local_only run must NEVER deliver to Telegram"
    wait_evts = [p for et, p in published if et == "workflow.waiting"]
    assert wait_evts and wait_evts[-1].get("local_only") is True

    # (3) Exhausting retry -> _fail_after_park publishes workflow.completed with local_only=True
    published.clear()
    failed = await wf_engine.resume_after_answer(reparked, "still nope")
    assert failed.status == "failed"
    comp_evts = [p for et, p in published if "workflow.completed" in et]
    assert comp_evts and comp_evts[-1].get("local_only") is True
    evt_obj = {"type": EventType.WORKFLOW_COMPLETED, "payload": comp_evts[-1]}
    assert event_is_local_only(evt_obj, platform.engine) is True
    line = format_event(_title_only(evt_obj))
    assert "client_retry_wf" not in line

    # (4) resume_after_wait enters local_only_scope(True) and stamps completed event
    wf_wait = WorkflowDef(
        name="client_wait_wf",
        local_only=True,
        steps=[
            Step(
                name="Wait",
                kind="wait_until",
                until={"time": {"after_minutes": 5}},
                on_failure="halt",
            )
        ],
    )
    wrec = wf_engine.create_record(wf_wait)
    with session_scope(platform.engine) as db:
        row = db.get(WorkflowRunRecord, wrec.id)
        row.status = WAITING_UNTIL
        row.waiting_json = json.dumps({"kind": "until", "index": 0, "step": "Wait", "line": "wait"})
        db.add(row)
        db.commit()
        db.refresh(row)
        wrec = row
    published.clear()
    wfailed = await wf_engine.resume_after_wait(wrec, "timeout", {"detail": "timed out"})
    assert wfailed.status == "failed"
    wcomp = [p for et, p in published if "workflow.completed" in et]
    assert wcomp and wcomp[-1].get("local_only") is True

    # (4b) resume_interrupted enters local_only_scope(True) and keeps off Telegram
    wf_int = WorkflowDef(
        name="client_interrupted_wf",
        local_only=True,
        steps=[Step(name="Notice", kind="notify", message="Client Acme interrupted secret")],
    )
    irec = wf_engine.create_record(wf_int)
    with session_scope(platform.engine) as db:
        row = db.get(WorkflowRunRecord, irec.id)
        row.status = "interrupted"
        db.add(row)
        db.commit()
        db.refresh(row)
        irec = row
    tg.sent.clear()
    desk.sent.clear()
    published.clear()
    ires = await wf_engine.resume_interrupted(irec)
    assert ires.status == "completed"
    assert tg.sent == [], "resume_interrupted on local_only run must NEVER send to Telegram"
    assert desk.sent and "Client Acme interrupted secret" in desk.sent[-1]
    icomp = [p for et, p in published if "workflow.completed" in et]
    assert icomp and icomp[-1].get("local_only") is True

    # (5) POST /workflows/run with {name, steps} (editor Run path) inherits local_only + folder
    app = create_app(str(tmp_path / "app_home"))
    app_plat = app.state.platform
    ws_dir = str(tmp_path / "client_folder")
    Path(ws_dir).mkdir(parents=True, exist_ok=True)
    WorkflowStore(app_plat.engine).save(
        "client_audit_editor",
        [{"name": "Step1", "kind": "ask", "question": "Confirm?"}],
        folder=ws_dir,
        local_only=True,
    )
    monkeypatch.setattr(app.state.d, "_spawn_bg", lambda _rid, coro: (coro.close(), True)[1])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    ) as client:
        r = await client.post(
            "/workflows/run",
            json={
                "name": "client_audit_editor",
                "steps": [{"name": "Step1", "kind": "ask", "question": "Edited?"}],
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["local_only"] is True
    assert body["folder"] == ws_dir


# =========================================================================== #
# 3. C7-B3 (P0): opencode-cli Local-only enforcement
# =========================================================================== #


def test_c7_b3_opencode_local_only_enforcement():
    # (1) stays_on_this_network("opencode-cli", ..., model="") must NOT return True
    # when the allowlist contains :cloud, hosted entries, or is empty.
    mgr_cloud = ProviderManager(opencode_allowed=lambda: ["ollama/deepseek-r1:cloud"])
    mgr_cloud._opencode_cache = ["ollama/deepseek-r1:cloud"]
    assert egress.stays_on_this_network("opencode-cli", mgr_cloud, None, model="") is False

    mgr_hosted = ProviderManager(opencode_allowed=lambda: ["opencode/big-pickle"])
    mgr_hosted._opencode_cache = ["opencode/big-pickle"]
    assert egress.stays_on_this_network("opencode-cli", mgr_hosted, None, model="") is False

    mgr_empty = ProviderManager(opencode_allowed=lambda: [])
    mgr_empty._opencode_cache = []
    assert egress.stays_on_this_network("opencode-cli", mgr_empty, None, model="") is False

    # Lightweight fake manager without _opencode_cache (uses adapter._allowed)
    fake_mgr_cloud = SimpleNamespace(
        get=lambda p: OpencodeCliAdapter(model="", allowed=lambda: ["ollama/deepseek-r1:cloud"])
    )
    assert egress.stays_on_this_network("opencode-cli", fake_mgr_cloud, None, model="") is False

    # Anti-vacuity: clean local allowlist passes!
    mgr_ok = ProviderManager(opencode_allowed=lambda: ["ollama/qwen3:8b"])
    mgr_ok._opencode_cache = ["ollama/qwen3:8b"]
    assert egress.stays_on_this_network("opencode-cli", mgr_ok, None, model="") is True
    assert egress.stays_on_this_network("opencode-cli", mgr_ok, None, model="ollama/qwen3:8b") is True

    # (2) opencode.is_local_url rejects decimal/hex IPs, 0.0.0.0, TEST-NET, benchmark
    for bad_url in (
        "http://134744072",
        "http://0x08080808",
        "http://0.0.0.0:8080",
        "http://198.18.0.1:4000",
        "http://192.0.2.1:4000",
    ):
        assert opencode.is_local_url(bad_url) is False, bad_url
    for good_url in (
        "http://127.0.0.1:11434",
        "http://100.66.161.52:4000/v1",
        "http://spark-049d:8888/v1",
    ):
        assert opencode.is_local_url(good_url) is True, good_url

    # (3) opencode.local_models strips Ollama :cloud / :*-cloud models
    models_out = "ollama/deepseek-r1:cloud\nollama/gpt-oss:120b-cloud\nollama/qwen3:8b\n"

    def _runner(_argv, **_kw):
        return 0, models_out, ""

    class _Resp:
        def __init__(self, status_code: int, payload: Any = None) -> None:
            self.status_code = status_code
            self._payload = payload or {}

        def json(self) -> Any:
            return self._payload

    got = opencode.local_models(
        runner=_runner,
        which=lambda _n: "/usr/bin/opencode",
        providers={"ollama": "http://127.0.0.1:11434/v1"},
        http_get=lambda _url, **_kw: _Resp(404),
    )
    assert got == ["ollama/qwen3:8b"]

    # (4) HTTP 3xx / 401 / 403 / 429 / 5xx & non-JSON 200 fail CLOSED
    for code in (302, 401, 403, 429, 500, 502):
        got_err = opencode.local_models(
            runner=_runner,
            which=lambda _n: "/usr/bin/opencode",
            providers={"ollama": "http://127.0.0.1:4000/v1"},
            http_get=lambda _url, c=code, **_kw: _Resp(c),
        )
        assert got_err == [], f"HTTP {code} must fail closed, got {got_err}"

    class _Html200:
        status_code = 200

        def json(self) -> Any:
            raise ValueError("not json")

    assert (
        opencode.local_models(
            runner=_runner,
            which=lambda _n: "/usr/bin/opencode",
            providers={"ollama": "http://127.0.0.1:4000/v1"},
            http_get=lambda _url, **_kw: _Html200(),
        )
        == []
    )
    assert (
        opencode.local_models(
            runner=_runner,
            which=lambda _n: "/usr/bin/opencode",
            providers={"ollama": "http://127.0.0.1:4000/v1"},
            http_get=lambda _url, **_kw: _Resp(200, ["not-a-dict"]),
        )
        == []
    )

    # Also fail closed on major hosted cloud provider prefixes in opencode_local_models
    for hosted_entry in (
        "groq/llama3-70b",
        "deepseek/deepseek-chat",
        "together/llama-3",
        "mistral/mistral-large",
        "bedrock/anthropic.claude",
        "vertex/gemini-2.5",
        "azure/gpt-4o",
    ):
        cfg_hosted = SimpleNamespace(opencode_local_models=hosted_entry)
        assert (
            egress.stays_on_this_network("opencode-cli", None, cfg_hosted, model="")
            is False
        ), hosted_entry

    # Also fail closed when http_get raises httpx.HTTPStatusError(401)
    def _raise_401(url: str, **_kw: Any) -> Any:
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("unauth", request=req, response=httpx.Response(401, request=req))

    assert (
        opencode.local_models(
            runner=_runner,
            which=lambda _n: "/usr/bin/opencode",
            providers={"ollama": "http://127.0.0.1:4000/v1"},
            http_get=_raise_401,
        )
        == []
    )


# =========================================================================== #
# 4. C7-B4 (P0): OpenAIAdapter._consume_chat_stream premature SSE EOF
# =========================================================================== #


class _SSELines:
    def __init__(self, chunks: list[Any]) -> None:
        self._lines: list[str] = []
        for c in chunks:
            self._lines.append(c if isinstance(c, str) else f"data: {json.dumps(c)}")
            self._lines.append("")

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


@pytest.mark.asyncio
async def test_c7_b4_openai_stream_premature_eof_empty_tool_args_raises():
    ad = OpenAIAdapter(
        model="m",
        api_key="sentinel-c7b4",
        base_url="http://127.0.0.1:9999/v1/chat/completions",
        provider_name="custom",
    )

    # (a) Tool-call header delta with arguments="" and EOF (no finish_reason, no [DONE])
    header_only = [
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "delete_file", "arguments": ""},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        }
    ]
    with pytest.raises(httpx.RemoteProtocolError):
        _ = [f async for f in ad._consume_chat_stream(_SSELines(header_only))]

    # (b) Tool-call with empty "{}", whitespace "{   }", or corrupt "{not valid json}"
    #     and EOF (no finish_reason, no [DONE]) MUST raise RemoteProtocolError
    for bad_args in ("{}", "{   }", "{not valid json}"):
        bad_eof = [
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "delete_file", "arguments": bad_args},
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            }
        ]
        with pytest.raises(httpx.RemoteProtocolError):
            _ = [f async for f in ad._consume_chat_stream(_SSELines(bad_eof))]

    # (c) First call complete, second call header arrives with arguments="", then EOF
    between_calls = [
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_0",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": '{"path":"a.py"}'},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 1,
                                "id": "call_1",
                                "type": "function",
                                "function": {"name": "delete_file", "arguments": ""},
                            }
                        ]
                    },
                    "finish_reason": None,
                }
            ]
        },
    ]
    with pytest.raises(httpx.RemoteProtocolError):
        _ = [f async for f in ad._consume_chat_stream(_SSELines(between_calls))]

    # (d) Anti-vacuity: legitimate 0-arg tool call WITH finish_reason or [DONE] succeeds
    valid_zero_arg = [
        {
            "choices": [
                {
                    "index": 0,
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_ok",
                                "type": "function",
                                "function": {"name": "list_files", "arguments": "{}"},
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }
    ]
    frames = [f async for f in ad._consume_chat_stream(_SSELines(valid_zero_arg))]
    assert frames[-1]["response"].tool_calls[0].name == "list_files"
    assert frames[-1]["response"].tool_calls[0].arguments == {}


# =========================================================================== #
# 5. C7-B5 (P0): .xlsx formula string literals redacted & verified
# =========================================================================== #


def _inject_cached_formula_value(xlsx_path: Path, cell_ref: str, cached: str) -> None:
    """Inject a cached <v> element into a formula cell <c r=cell_ref> inside sheet1.xml."""
    with zipfile.ZipFile(xlsx_path, "r") as zin:
        entries = [(info, zin.read(info)) for info in zin.infolist()]
    new_entries: list[tuple[zipfile.ZipInfo, bytes]] = []
    for info, data in entries:
        if info.filename == "xl/worksheets/sheet1.xml":
            root = etree.fromstring(data)
            ns = etree.QName(root).namespace
            tag_v = f"{{{ns}}}v" if ns else "v"
            for el in root.iter():
                if isinstance(el.tag, str) and etree.QName(el).localname == "c" and el.get("r") == cell_ref:
                    el.set("t", "str")
                    v_el = etree.SubElement(el, tag_v)
                    v_el.text = cached
            data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        new_entries.append((info, data))
    with zipfile.ZipFile(xlsx_path, "w", zipfile.ZIP_DEFLATED) as zout:
        for info, data in new_entries:
            zout.writestr(info.filename, data)


def test_c7_b5_xlsx_formula_string_literals_redacted_and_verified(tmp_path):
    src = tmp_path / "client.xlsx"
    dst = tmp_path / "client.redacted.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws["A1"] = "Normal cell Bob 555-12-3456"
    ws["A2"] = '="SSN: 123-45-6789"'
    ws["A3"] = '=HYPERLINK("mailto:alice@client.com","Email Alice")'
    ws["A4"] = "=SUM(1,2)"
    ws["A5"] = 42
    wb.save(str(src))
    _inject_cached_formula_value(src, "A2", "SSN: 123-45-6789")

    # Confirmed-mode redaction scrubs ALL THREE including formula literals & cached <v>
    counts, _note = redact_file(
        src,
        dst,
        style="label",
        only_terms=["555-12-3456", "123-45-6789", "alice@client.com"],
    )
    assert sum(counts.values()) >= 3, counts

    with zipfile.ZipFile(dst) as zf:
        all_xml = "\n".join(zf.read(i).decode("utf-8", errors="ignore") for i in zf.infolist()).lower()
    for secret in ("555-12-3456", "123-45-6789", "alice@client.com"):
        assert secret not in all_xml, f"{secret} survived in {dst}"

    out_wb = openpyxl.load_workbook(str(dst))
    out_ws = out_wb.active
    assert out_ws["A4"].value == "=SUM(1,2)"
    assert out_ws["A5"].value == 42

    # Falsifiable verifier test: unredacted formula <f> / cached <v> MUST fail _check_xlsx_output
    surv = tmp_path / "surv.xlsx"
    surv.write_bytes(src.read_bytes())
    with pytest.raises(ValueError, match="still in the copy"):
        _check_xlsx_output(surv, {}, ["123-45-6789", "alice@client.com"])
    assert not surv.exists(), "verifier must delete unverified output file"

    # Anti-corruption test: redacting a numeric or function-matching term ("100", "Max", "Day")
    # must NEVER mangle calculation formulas (=SUM(C1:C100), =A1+100, =MAX(C1:C10)) while
    # still redacting quoted string literals and external workbook refs.
    calc_src = tmp_path / "calc.xlsx"
    calc_dst = tmp_path / "calc.redacted.xlsx"
    wb_calc = openpyxl.Workbook()
    ws_calc = wb_calc.active
    ws_calc["A1"] = "Invoice 100"
    ws_calc["B1"] = "=SUM(C1:C100)"
    ws_calc["B2"] = "=A1+100"
    ws_calc["B3"] = '=IF(A1=100,"Invoice 100","other")'
    ws_calc["B4"] = "=MAX(C1:C10)"
    ws_calc["B5"] = '="Client Day Max"'
    ws_calc["B6"] = "=[alice@client.com.xlsx]Sheet1!A1"
    wb_calc.save(str(calc_src))

    redact_file(
        calc_src,
        calc_dst,
        style="black",
        only_terms=["100", "Max", "Day", "alice@client.com"],
    )
    out_calc = openpyxl.load_workbook(str(calc_dst)).active
    assert out_calc["A1"].value == "Invoice ███"
    assert out_calc["B1"].value == "=SUM(C1:C100)"
    assert out_calc["B2"].value == "=A1+100"
    assert out_calc["B3"].value == '=IF(A1=100,"Invoice ███","other")'
    assert out_calc["B4"].value == "=MAX(C1:C10)"
    assert out_calc["B5"].value == '="Client ███ ███"'
    assert "alice@client.com" not in str(out_calc["B6"].value).lower()


# =========================================================================== #
# 6. C7-B6 (P1): PDF scan_document & auto-detect redact_file cover /Info, XMP, /URI
# =========================================================================== #


def _make_pdf_with_meta_xmp_uri(path: Path, body_text: str) -> None:
    """Create a simple-font digital PDF with PII in /Info, XMP /Metadata, and /Annots /A /URI."""
    # Build a clean WinAnsi simple-font PDF so pikepdf can edit it in place.
    pdf = pikepdf.Pdf.new()
    page = pdf.add_blank_page(page_size=(612, 792))
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
            Encoding=pikepdf.Name("/WinAnsiEncoding"),
        )
    )
    page["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font))
    safe = body_text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    page.Contents = pdf.make_stream(f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1"))

    # Add /Annots link with /A /URI mailto:alice@client.com
    link_annot = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Annot"),
            Subtype=pikepdf.Name("/Link"),
            Rect=pikepdf.Array([72, 700, 200, 715]),
            A=pikepdf.Dictionary(
                S=pikepdf.Name("/URI"),
                URI=pikepdf.String("mailto:alice@client.com"),
            ),
        )
    )
    page["/Annots"] = pikepdf.Array([link_annot])

    # Add /Info metadata
    pdf.trailer["/Info"] = pdf.make_indirect(
        pikepdf.Dictionary(
            Author=pikepdf.String("John Doe"),
            Subject=pikepdf.String("Contact alice@client.com SSN 123-45-6789"),
        )
    )

    # Add XMP /Metadata stream with distinct SSN 987-65-4321
    xmp = (
        b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/">'
        b"<dc:description>Taxpayer ITIN 987-65-4321</dc:description>"
        b"</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
    )
    meta_stream = pikepdf.Stream(pdf, xmp)
    meta_stream["/Type"] = pikepdf.Name("/Metadata")
    meta_stream["/Subtype"] = pikepdf.Name("/XML")
    pdf.Root["/Metadata"] = pdf.make_indirect(meta_stream)
    pdf.save(str(path))


def test_c7_b6_pdf_scan_and_auto_redact_cover_info_xmp_and_uri(tmp_path):
    # Case A: clean page body, PII ONLY in /Info, XMP, and /Annots /A /URI
    pdf_a = tmp_path / "case_a.pdf"
    dst_a = tmp_path / "case_a.redacted.pdf"
    _make_pdf_with_meta_xmp_uri(pdf_a, "Quarterly Financial Summary Q4 2026")

    found_a = {f["value"] for f in scan_document(pdf_a)}
    assert "123-45-6789" in found_a
    assert "alice@client.com" in found_a
    assert "987-65-4321" in found_a

    counts_a, note_a = redact_file(pdf_a, dst_a, style="black")
    assert sum(counts_a.values()) >= 3
    assert "nothing was found" not in note_a.lower()
    with pikepdf.Pdf.open(str(dst_a)) as out_a:
        hay_a = "\n".join(pdf_redact._every_string_in(out_a)).lower()
        assert "123-45-6789" not in hay_a
        assert "alice@client.com" not in hay_a
        assert "987-65-4321" not in hay_a
        assert "/Metadata" not in out_a.Root

    # Case B: body has phone 555-123-4567 while /Info/XMP/URI have distinct SSN/email/ITIN
    pdf_b = tmp_path / "case_b.pdf"
    dst_b = tmp_path / "case_b.redacted.pdf"
    _make_pdf_with_meta_xmp_uri(pdf_b, "Call office at (212) 555-1234 today.")

    found_b = {f["value"] for f in scan_document(pdf_b)}
    assert {"123-45-6789", "alice@client.com", "987-65-4321"} <= found_b
    assert any("555-1234" in v for v in found_b)

    counts_b, _note_b = redact_file(pdf_b, dst_b, style="black")
    assert sum(counts_b.values()) >= 4
    with pikepdf.Pdf.open(str(dst_b)) as out_b:
        hay_b = "\n".join(pdf_redact._every_string_in(out_b)).lower()
        for val in ("555-1234", "123-45-6789", "alice@client.com", "987-65-4321"):
            assert val not in hay_b, f"{val} survived in Case B output"

    # Case C: Adobe XMP attribute shorthand (PII in XML attribute, no element text)
    pdf_c = tmp_path / "case_c_xmp_attr.pdf"
    dst_c = tmp_path / "case_c_xmp_attr.redacted.pdf"
    pdf_obj = pikepdf.Pdf.new()
    pg = pdf_obj.add_blank_page(page_size=(612, 792))
    fnt = pdf_obj.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name("/Font"),
            Subtype=pikepdf.Name("/Type1"),
            BaseFont=pikepdf.Name("/Helvetica"),
            Encoding=pikepdf.Name("/WinAnsiEncoding"),
        )
    )
    pg["/Resources"] = pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=fnt))
    pg.Contents = pdf_obj.make_stream(b"BT /F1 12 Tf 72 720 Td (Quarterly Financial Summary Q4 2026) Tj ET")
    xmp_attr = (
        b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:pdf="http://ns.adobe.com/pdf/1.3/" '
        b'pdf:Keywords="SSN 123-45-6789 contact carol@client.com" />'
        b"</rdf:RDF></x:xmpmeta><?xpacket end=\"w\"?>"
    )
    ms = pikepdf.Stream(pdf_obj, xmp_attr)
    ms["/Type"] = pikepdf.Name("/Metadata")
    ms["/Subtype"] = pikepdf.Name("/XML")
    pdf_obj.Root["/Metadata"] = pdf_obj.make_indirect(ms)
    pdf_obj.save(str(pdf_c))

    found_c = {f["value"] for f in scan_document(pdf_c)}
    assert {"123-45-6789", "carol@client.com"} <= found_c, found_c
    counts_c, note_c = redact_file(pdf_c, dst_c, style="black")
    assert sum(counts_c.values()) >= 2 and "nothing was found" not in note_c.lower()
    with pikepdf.Pdf.open(str(dst_c)) as out_c:
        hay_c = "\n".join(pdf_redact._every_string_in(out_c)).lower()
        assert "123-45-6789" not in hay_c and "carol@client.com" not in hay_c
        assert "/Metadata" not in out_c.Root

    # Anti-vacuity: image-only / blank-text PDF with /Info metadata is STILL refused!
    scan_only = tmp_path / "no_text.pdf"
    pdf_blank = pikepdf.Pdf.new()
    pdf_blank.add_blank_page(page_size=(612, 792))
    pdf_blank.trailer["/Info"] = pdf_blank.make_indirect(
        pikepdf.Dictionary(Subject=pikepdf.String("SSN 123-45-6789"))
    )
    pdf_blank.save(str(scan_only))
    with pytest.raises(ValueError, match="NO TEXT LAYER"):
        scan_document(scan_only)


# =========================================================================== #
# 7. C7-B7 (P1): Local-first excludes cloud custom, Ollama :cloud, cloud proxy
# =========================================================================== #


class _FakeSampler:
    def __init__(self, snaps: list[NodeSnapshot]) -> None:
        self._snaps = snaps

    def snapshots(self) -> list[NodeSnapshot]:
        return list(self._snaps)


def test_c7_b7_local_first_excludes_cloud_custom_ollama_cloud_and_cloud_proxy(monkeypatch):
    monkeypatch.setattr(ProviderManager, "_cli_binary_present", staticmethod(lambda _b: False))
    pm = ProviderManager(
        presence_resolver=lambda _p: False,
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="deepseek-r1:cloud",
        custom_base_url="https://openrouter.ai/api/v1",
        custom_model="anthropic/claude-sonnet-4",
    )
    pm.prefer_local = True
    # Register a local LiteLLM proxy node with one cloud alias & one local alias
    proxy_node = FleetNode(
        id="proxy",
        base_url="http://127.0.0.1:4000/v1",
        kind="litellm",
        routable=True,
        default_model="frontier",
    )
    pm.register(
        "fleet-proxy",
        lambda model=None: SimpleNamespace(
            provider="fleet-proxy",
            model=model or "frontier",
            node=proxy_node,
        ),
    )
    pm.upstream_place = lambda prov, model="": (
        "cloud" if prov == "fleet-proxy" and (model or "frontier") == "frontier" else "local"
    )
    ollama_node = FleetNode(id="ollama", base_url="http://127.0.0.1:11434", kind="ollama", routable=True)
    pm.fleet_sampler = _FakeSampler(
        [
            NodeSnapshot(
                node=ollama_node,
                status="online",
                models=[
                    ModelEntry(id="deepseek-r1:cloud", loaded=True),
                    ModelEntry(id="qwen3:8b", loaded=True),
                ],
            ),
            NodeSnapshot(
                node=proxy_node,
                status="online",
                models=[
                    ModelEntry(id="frontier", loaded=None),
                    ModelEntry(id="local-llama:14b", loaded=None),
                ],
            ),
        ]
    )
    cfg = SimpleNamespace(
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="deepseek-r1:cloud",
        custom_base_url="https://openrouter.ai/api/v1",
        custom_model="anthropic/claude-sonnet-4",
        fleet_nodes=[{"id": "proxy", "default_model": "frontier"}],
        routing_local_ladder=[],
    )

    # 1. local_models() excludes custom (OpenRouter), ollama:cloud, and fleet-proxy/frontier
    locals_list = local_mod.local_models(pm, cfg)
    local_pairs = {(e["provider"], e["model"]) for e in locals_list}
    assert ("ollama", "qwen3:8b") in local_pairs
    assert ("fleet-proxy", "local-llama:14b") in local_pairs
    assert ("custom", "anthropic/claude-sonnet-4") not in local_pairs
    assert ("ollama", "deepseek-r1:cloud") not in local_pairs
    assert ("fleet-proxy", "frontier") not in local_pairs

    # 2. derive_tiers(..., local_first=True) draws all tiers ONLY from genuine local models
    connected = routing_mod.connected_real_models(pm, cfg)
    tiers = routing_mod.derive_tiers(connected, local_first=True)
    for tname, pm_pair in tiers.items():
        assert pm_pair in {("ollama", "qwen3:8b"), ("fleet-proxy", "local-llama:14b")}, (
            f"tier {tname} picked non-local {pm_pair}"
        )

    # Also test bare list without "local" key still excludes :cloud
    bare_tiers = routing_mod.derive_tiers(
        [
            {"provider": "ollama", "model": "deepseek-r1:cloud"},
            {"provider": "ollama", "model": "qwen3:8b"},
        ],
        local_first=True,
    )
    assert set(bare_tiers.values()) == {("ollama", "qwen3:8b")}

    # 3. _auto_concrete_default(prefer_local=True) does NOT pick cloud custom or ollama:cloud
    #    ahead of a genuine local fleet box!
    box_node = FleetNode(
        id="box",
        base_url="http://127.0.0.1:11435/v1",
        kind="ollama",
        routable=True,
        default_model="qwen3:8b",
    )
    pm.register(
        "fleet-box",
        lambda model=None: SimpleNamespace(
            provider="fleet-box",
            model=model or "qwen3:8b",
            node=box_node,
        ),
    )
    picked_prov, _ = pm._auto_concrete_default()
    assert picked_prov == "fleet-box", f"expected genuine local fleet-box, got {picked_prov}"

    # 4. Cold-cache opencode-cli with ONLY a :cloud model MUST NOT bypass
    #    is_local_candidate and win _auto_concrete_default(prefer_local=True)!
    monkeypatch.setattr(ProviderManager, "_cli_binary_present", staticmethod(lambda b: b == "opencode"))
    pm_oc_cloud = ProviderManager(
        presence_resolver=lambda p: p == "openai",
        opencode_allowed=lambda: ["ollama/deepseek-r1:cloud"],
    )
    pm_oc_cloud.prefer_local = True
    assert pm_oc_cloud._opencode_cache is None
    picked_cloud_oc, _ = pm_oc_cloud._auto_concrete_default()
    assert picked_cloud_oc == "openai", (
        f"cold :cloud-only opencode-cli must NOT beat openai, got {picked_cloud_oc}"
    )

    # Anti-vacuity: cold-cache opencode-cli with a genuinely local model IS preferred
    pm_oc_local = ProviderManager(
        presence_resolver=lambda p: p == "openai",
        opencode_allowed=lambda: ["ollama/qwen3:8b"],
    )
    pm_oc_local.prefer_local = True
    assert pm_oc_local._opencode_cache is None
    picked_local_oc, _ = pm_oc_local._auto_concrete_default()
    assert picked_local_oc == "opencode-cli"


# =========================================================================== #
# 8. C7-B8 (P1): GoalEngine._judge_satisfaction pins session.provider
# =========================================================================== #


class _Fail503Adapter(LLMAdapter):
    provider = "openai"
    model = "gpt-4o"

    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, **kw: Any) -> LLMResponse:
        self.calls += 1
        raise ProviderError("503 upstream down", status_code=503, transient=True)


class _SpyGoogleAdapter(LLMAdapter):
    provider = "google"
    model = "gemini-2.5-pro"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def complete(self, **kw: Any) -> LLMResponse:
        self.calls.append(kw)
        return LLMResponse(text="VERDICT: SATISFIED\nall checks look complete")


@pytest.mark.asyncio
@pytest.mark.parametrize("default_provider", ["google", "openai"])
async def test_c7_b8_goal_judge_satisfaction_pins_session_provider(
    tmp_path, monkeypatch, default_provider
):
    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))

    fail_openai = _Fail503Adapter()
    spy_google = _SpyGoogleAdapter()
    mgr = ProviderManager(presence_resolver=lambda p: p in ("openai", "google"))
    mgr.register("openai", lambda _m=None: fail_openai)
    mgr.register("google", lambda _m=None: spy_google)

    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)
    router = ModelRouter(
        mgr,
        default_provider,
        EventBus(),
        strict_pin=lambda: False,
    )
    platform.providers = mgr
    platform.router = router

    ge = GoalEngine(platform)
    goal = GoalContractRecord(
        id="goal-c7b8",
        contract_text="Confidential Client Tax Return Audit SSN 123-45-6789",
        local_only=False,
    )
    sess = Session(
        id="sess-c7b8",
        provider="openai",
        model="gpt-4o",
        summary="Completed audit draft",
    )

    verdict, _detail = await ge._judge_satisfaction(goal, sess)
    assert verdict == "pending"
    assert fail_openai.calls >= 1
    assert spy_google.calls == [], (
        f"judge failed over to google when default_provider={default_provider!r}!"
    )


# =========================================================================== #
# 9. C7-B9 (P1): handle_approval_requested scrubs Local-only build title
# =========================================================================== #


def test_c7_b9_handle_approval_requested_scrubs_local_only_build_title(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_HOME", str(tmp_path / "home"))
    platform = build_platform(str(tmp_path))
    tg = _ChatSpyChannel()
    notifier = Notifier()
    notifier.add_channel("telegram", tg)
    tstore = CommThreadStore(platform.engine)
    pstore = PendingPromptStore(platform.engine)
    thread = tstore.resolve("telegram", "777", "Val")

    secret_title = "Acme Merger Secret Audit (Client SSNs)"
    out = handle_approval_requested(
        {
            "type": "approval.requested",
            "payload": {
                "approval_id": "appr-lo-1",
                "surface": "build",
                "title": secret_title,
                "tool": "run_command",
                "local_only": True,
            },
        },
        store=pstore,
        notifier=notifier,
        thread_store=tstore,
    )
    assert len(out) == 1
    prompt = pstore.newest_open("telegram", "777")
    assert prompt is not None
    assert "Acme Merger" not in prompt.question
    assert "Client SSNs" not in prompt.question
    assert "coding session" in prompt.question.lower()
    reminder = approval_reminder(prompt.question)
    assert "Acme Merger" not in reminder and "Client SSNs" not in reminder
    hist = tstore.history_body(thread.id)
    assert hist and "Acme Merger" not in hist[-1]["content"]

    # Anti-vacuity: non-local approval keeps the title
    out_plain = handle_approval_requested(
        {
            "type": "approval.requested",
            "payload": {
                "approval_id": "appr-plain-2",
                "surface": "build",
                "title": "Fix public README typo",
                "tool": "run_command",
                "local_only": False,
            },
        },
        store=pstore,
        notifier=notifier,
        thread_store=tstore,
    )
    assert len(out_plain) == 1
    prompt2 = pstore.newest_open("telegram", "777")
    assert prompt2 is not None and "Fix public README typo" in prompt2.question


# =========================================================================== #
# 10. C7-B10 (P1): Workflow & Fleet async routes offload blocking DB/disk I/O
# =========================================================================== #


@pytest.mark.asyncio
async def test_c7_b10_workflow_and_fleet_async_routes_offload_blocking_io(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    d = app.state.d
    loop_tid = threading.get_ident()
    observed: dict[str, list[int]] = {
        "wf_store_init": [],
        "get_project_id": [],
        "load_def": [],
        "fleet_add": [],
        "fleet_update": [],
        "record_check": [],
    }

    # Save a workflow to trigger both POST /workflows/run branches
    WorkflowStore(d.platform.engine).save(
        "offload_wf", [{"name": "S1", "kind": "ask", "question": "Ready?"}]
    )
    real_init = WorkflowStore.__init__
    real_gpid = WorkflowStore.get_project_id
    real_ldef = WorkflowStore.load_def

    def _spy_init(self, engine):
        observed["wf_store_init"].append(threading.get_ident())
        return real_init(self, engine)

    def _spy_gpid(self, name: str):
        observed["get_project_id"].append(threading.get_ident())
        return real_gpid(self, name)

    def _spy_ldef(self, name: str):
        observed["load_def"].append(threading.get_ident())
        return real_ldef(self, name)

    monkeypatch.setattr(WorkflowStore, "__init__", _spy_init)
    monkeypatch.setattr(WorkflowStore, "get_project_id", _spy_gpid)
    monkeypatch.setattr(WorkflowStore, "load_def", _spy_ldef)
    # Also exercise _spawn_run_or_interrupt fallback (when _spawn_bg returns None)
    monkeypatch.setattr(d, "_spawn_bg", lambda _rid, coro: (coro.close(), None)[1])

    real_add = d.fleet.add
    real_update = d.fleet.update
    real_rc = d.fleet.record_check

    def _spy_add(node):
        observed["fleet_add"].append(threading.get_ident())
        return real_add(node)

    def _spy_update(node_id, **fields):
        observed["fleet_update"].append(threading.get_ident())
        return real_update(node_id, **fields)

    def _spy_rc(node_id, model, **kw):
        observed["record_check"].append(threading.get_ident())
        return real_rc(node_id, model, **kw)

    monkeypatch.setattr(d.fleet, "add", _spy_add)
    monkeypatch.setattr(d.fleet, "update", _spy_update)
    monkeypatch.setattr(d.fleet, "record_check", _spy_rc)

    # Stub network probes and adapter complete for fleet routes
    from iron_jarvis.fleet import probes as fp

    monkeypatch.setattr(fp, "detect_kind", lambda _u, **_kw: ("ollama", "mock"))
    monkeypatch.setattr(
        fp,
        "probe_node",
        lambda n, **_kw: (NodeSnapshot(node=n, status="online", models=[]), []),
    )

    class _VerifyAdapter(LLMAdapter):
        provider = "fleet-testbox"
        model = "qwen3:8b"

        async def complete(self, *, tools, **kw):
            if tools:
                from iron_jarvis.providers.adapters.base import ToolCall

                return LLMResponse(
                    text="", tool_calls=[ToolCall(id="c1", name="ping", arguments={})]
                )
            return LLMResponse(text="red")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    ) as client:
        r1 = await client.post(
            "/workflows/run",
            json={"name": "offload_wf", "steps": [{"name": "S1", "kind": "ask", "question": "Q?"}]},
        )
        assert r1.status_code == 200, r1.text

        r2 = await client.post("/workflows/run", json={"name": "offload_wf"})
        assert r2.status_code == 200, r2.text

        r3 = await client.post(
            "/fleet/nodes",
            json={
                "id": "testbox",
                "label": "Test Box",
                "base_url": "http://127.0.0.1:11434",
                "routable": True,
                "default_model": "qwen3:8b",
            },
        )
        assert r3.status_code == 200, r3.text

        r4 = await client.post("/fleet/nodes/testbox/detect")
        assert r4.status_code == 200, r4.text

        d.platform.providers.register("fleet-testbox", lambda _m=None: _VerifyAdapter())
        r5 = await client.post("/fleet/nodes/testbox/verify")
        assert r5.status_code == 200, r5.text

    for key, tids in observed.items():
        assert tids, f"{key} was never called"
        assert all(t != loop_tid for t in tids), (
            f"{key} ran synchronously on the asyncio event loop thread {loop_tid}!"
        )


# =========================================================================== #
# 11. C7-B11 (P1): Embeddings cache switch, URL roots, and "index": None
# =========================================================================== #


def test_c7_b11_embeddings_cache_switch_url_roots_and_null_index(tmp_path, monkeypatch):
    # (1) CachingEmbedder over SwitchableEmbedder.switch() with same alias, different dims
    class _FixedEmbedder:
        def __init__(self, model: str, vec: list[float], base_url: str) -> None:
            self.model = model
            self._vec = vec
            self.base_url = base_url

        def embed(self, text: str) -> list[float]:
            return list(self._vec)

    platform = build_platform(str(tmp_path))
    b3 = _FixedEmbedder("embed-alias", [1.0, 2.0, 3.0], "http://127.0.0.1:11434")
    b5 = _FixedEmbedder("embed-alias", [1.0, 2.0, 3.0, 4.0, 5.0], "http://127.0.0.1:4000")
    sw = SwitchableEmbedder(b3)
    cache = CachingEmbedder(sw, platform.engine)

    v1 = cache.embed_query("same query")
    assert len(v1) == 3
    sw.switch(b5)
    v2 = cache.embed_query("same query")
    assert len(v2) == 5, f"stale 3-dim vector poisoned after switch(): {v2}"

    # (2) URL root stripping for /v1, /v1/chat/completions, /v1/embeddings
    for raw in (
        "http://127.0.0.1:11434",
        "http://127.0.0.1:11434/v1",
        "http://127.0.0.1:11434/v1/",
        "http://127.0.0.1:11434/v1/chat/completions",
        "http://127.0.0.1:11434/chat/completions",
        "http://127.0.0.1:11434/v1/embeddings",
    ):
        assert _ollama_host_root(raw) == "http://127.0.0.1:11434", raw
        assert _openai_root(raw) == "http://127.0.0.1:11434", raw

    seen_urls: list[str] = []

    def _fake_get_json(url: str, _headers: dict[str, str]) -> Any:
        seen_urls.append(url)
        return {"models": [{"name": "qwen3:8b"}]}

    monkeypatch.setattr(discovery, "_get_json", _fake_get_json)
    assert discovery._ollama_models("http://127.0.0.1:11434/v1") == ["qwen3:8b"]
    assert discovery._ollama_models("http://127.0.0.1:11434/v1/chat/completions") == ["qwen3:8b"]
    assert seen_urls == [
        "http://127.0.0.1:11434/api/tags",
        "http://127.0.0.1:11434/api/tags",
    ]

    # (3) OpenAICompatEmbedder handles {"index": None, "embedding": [...]} cleanly
    class _NullIndexClient:
        def post(self, _url: str, *, json: dict[str, Any], headers: dict[str, str]):
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "data": [
                        {"index": None, "embedding": [0.1, 0.2]},
                        {"index": None, "embedding": [0.3, 0.4]},
                    ]
                },
            )

    emb = OpenAICompatEmbedder(
        "http://127.0.0.1:4000/v1/chat/completions",
        model="text-embed",
        http=_NullIndexClient(),
    )
    assert emb.base_url == "http://127.0.0.1:4000"
    vecs = emb.embed_many(["first", "second"])
    assert vecs == [[0.1, 0.2], [0.3, 0.4]]


# =========================================================================== #
# 12. C7-B12 (P2): voice_note._off_network forwards platform and model
# =========================================================================== #


@pytest.mark.asyncio
async def test_c7_b12_voice_note_off_network_refuses_cloud_proxy_and_ollama_cloud(tmp_path):
    rec_path = tmp_path / "note.ogg"
    rec_path.write_bytes(b"OggS\x00dummy")

    # (a) Local LiteLLM proxy routing whisper-cloud to cloud
    proxy_url = "http://127.0.0.1:4000/v1/audio/transcriptions"
    deps_proxy = SimpleNamespace(
        _vosk_model_path=lambda: None,
        _voice_backend=lambda: ("custom", proxy_url, "sentinel-c7b12"),
        _VOICE_MAX_BYTES=25 * 1024 * 1024,
        platform=SimpleNamespace(
            config=SimpleNamespace(
                voice_transcribe_model="whisper-cloud",
                phone_voice_service="ask",
                phone_voice_service_for="",
            ),
            providers=SimpleNamespace(
                upstream_place=lambda prov, m="": "cloud" if m == "whisper-cloud" else "local",
                upstream_place_for_url=lambda _u, m="", _c=None: "cloud" if m == "whisper-cloud" else "local",
            ),
            fleet=None,
        ),
    )
    heard_proxy = await VN.transcribe_note(
        deps_proxy, str(rec_path), local_only=True, kept_in="chat folder"
    )
    assert heard_proxy.ask == "", f"must NOT ask consent for cloud-routed proxy: {heard_proxy}"
    assert heard_proxy.problem and "local only" in heard_proxy.problem.lower()

    # (b) Local Ollama with whisper:cloud model
    ollama_url = "http://127.0.0.1:11434/v1/audio/transcriptions"
    deps_ollama_cloud = SimpleNamespace(
        _vosk_model_path=lambda: None,
        _voice_backend=lambda: ("stt", ollama_url, ""),
        _VOICE_MAX_BYTES=25 * 1024 * 1024,
        platform=SimpleNamespace(
            config=SimpleNamespace(
                voice_transcribe_model="whisper:cloud",
                phone_voice_service="ask",
                phone_voice_service_for="",
            ),
            providers=None,
            fleet=None,
        ),
    )
    heard_ol = await VN.transcribe_note(
        deps_ollama_cloud, str(rec_path), local_only=True, kept_in="chat folder"
    )
    assert heard_ol.ask == "", f"must NOT ask consent for Ollama :cloud model: {heard_ol}"
    assert heard_ol.problem and "local only" in heard_ol.problem.lower()

    # Anti-vacuity: genuinely local model on local server with consent="ask" DOES ask
    deps_local_ok = SimpleNamespace(
        _vosk_model_path=lambda: None,
        _voice_backend=lambda: ("stt", ollama_url, ""),
        _VOICE_MAX_BYTES=25 * 1024 * 1024,
        platform=SimpleNamespace(
            config=SimpleNamespace(
                voice_transcribe_model="whisper-local",
                phone_voice_service="ask",
                phone_voice_service_for="",
            ),
            providers=None,
            fleet=None,
        ),
    )
    heard_ok = await VN.transcribe_note(
        deps_local_ok, str(rec_path), local_only=True, kept_in="chat folder"
    )
    assert heard_ok.ask != "" and heard_ok.problem == ""


# =========================================================================== #
# 13. C7-B13 (P2): ModelRouter retry backoff never halves Retry-After
# =========================================================================== #


class _Flaky429Adapter(LLMAdapter):
    provider = "openai"
    model = "gpt-4o"

    def __init__(self, retry_after: float) -> None:
        self.retry_after = retry_after
        self.complete_calls = 0
        self.stream_calls = 0

    async def complete(self, **kw: Any) -> LLMResponse:
        self.complete_calls += 1
        if self.complete_calls == 1:
            raise ProviderError(
                "429 rate limited",
                status_code=429,
                transient=True,
                retry_after=self.retry_after,
            )
        return LLMResponse(text="ok")

    async def stream(self, **kw: Any):
        self.stream_calls += 1
        if self.stream_calls == 1:
            raise ProviderError(
                "429 rate limited",
                status_code=429,
                transient=True,
                retry_after=self.retry_after,
            )
        yield {"type": "text", "text": "ok"}
        yield {"type": "final", "response": LLMResponse(text="ok")}


@pytest.mark.asyncio
@pytest.mark.parametrize("uniform_stub", [lambda a, _b: a, lambda _a, _b: 0.5])
async def test_c7_b13_router_retry_backoff_never_halves_retry_after(monkeypatch, uniform_stub):
    sleeps: list[float] = []

    async def _fake_sleep(secs: float) -> None:
        sleeps.append(float(secs))

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)
    monkeypatch.setattr(random, "uniform", uniform_stub)

    ad = _Flaky429Adapter(retry_after=20.0)
    mgr = ProviderManager(presence_resolver=lambda p: p == "openai")
    mgr.register("openai", lambda _m=None: ad)
    router = ModelRouter(mgr, "openai", EventBus(), deadline_s=120.0)

    res = await router.complete(
        provider="openai",
        system="s",
        messages=[LLMMessage(role="user", content="hi")],
        tools=[],
    )
    assert res.response.text == "ok"
    assert len(sleeps) == 1 and sleeps[0] >= 20.0, f"complete() slept {sleeps} < 20.0"

    sleeps.clear()
    frames = [
        f
        async for f in router.stream(
            provider="openai",
            system="s",
            messages=[LLMMessage(role="user", content="hi")],
            tools=[],
        )
    ]
    assert frames[-1]["response"].text == "ok"
    assert len(sleeps) == 1 and sleeps[0] >= 20.0, f"stream() slept {sleeps} < 20.0"
