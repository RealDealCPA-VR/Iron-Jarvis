"""Cycle 17 Track 17B regression tests (C17-B1..C17-B15).

Covers every Track 17B finding offline and cross-OS (Linux + Windows):
- C17-B1: HTTP MCP memory URL SSRF (non-canonical/DNS-rebound fd00:ec2::254,
  100.100.100.200, Teredo server IMDS, SIIT/NAT64/IPv4-compat, metadata &
  *.ipv6-literal.net suffixes).
- C17-B2: Cloud LTM download URL validator (metadata hosts, *.ipv6-literal.net,
  CR/LF control chars & whitespace, %zone, Teredo server, SIIT/NAT64/Alibaba).
- C17-B3: InboundWebhooks.register() vault secret_name scoping + no arbitrary
  slug vault probing on legacy in-memory secret="...".
- C17-B4: Model discovery IMDS SSRF, fleet probes / add-node DNS-rebinding
  SSRF, and Alibaba Cloud IMDS (100.100.100.200) across all 5 guards.
- C17-B5: Telegram / Slack / Discord URL token redaction in shared mask() and
  mask_failure_text(), plus log scrubbing on POST /comm/telegram/detect-chat.
- C17-B6: IntegrationTestTool._url_stays_on_local_network blocks AWS IPv6 IMDS,
  Azure IMDS, Alibaba IMDS, link-local, *.ipv6-literal.net, transition tunnels.
- C17-B7: OpenAIAdapter mid-stream errors with choices or finish_reason="error"
  and HTTP 200 JSON error classification in stream() and complete().
- C17-B8: validate_channel_webhook_url blocks metadata, *.metadata.goog,
  *.ipv6-literal.net, control chars, whitespace, and backslashes.
- C17-B9: documents/workfolder.py Windows reserved device names, filename
  length cap, and pre-is_absolute/pre-resolve UNC network spelling refusal.
- C17-B10: codex_native/session.py per-user stable_workdir + lstat symlink /
  ownership / mode refusal with mkdtemp fallback.
- C17-B11: memory/origin, memory/fabric, memory/recall, ltm/tools Local-only
  fail-closed on malformed local_only, engine=None, and unread=True scopes.
- C17-B12: File-size & OOXML unpacked zip-bomb guards across documents/readers,
  documents/docx_edit, and documents/attachment_rag.
- C17-B13: fleet/upstreams RouteTable.place() duplicate-alias cloud precedence
  and RouteTable.from_json() duplicate merge + non-bool truncated fail-closed.
- C17-B14: ltm/base.py MarkdownDirConnector symlink escape refusal in
  _scan_files() and append().
- C17-B15: POST /documents/live offloads scheduler.add_task() off the event
  loop and rolls back orphan LiveDocRecord rows on bad schedule.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import socket
import subprocess
import tempfile
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlmodel import SQLModel, create_engine, select

from iron_jarvis.core.db import session_scope


def _sqlite_engine(tmp_path: Path, name: str = "c17.db"):
    eng = create_engine(
        f"sqlite:///{tmp_path / name}",
        connect_args={"check_same_thread": False},
    )
    SQLModel.metadata.create_all(eng)
    return eng


def _fake_gai(*ips: str):
    def _resolve(host, port=None, family=0, type=0, proto=0, flags=0):
        out = []
        for ip in ips:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port or 0, 0, 0) if fam == socket.AF_INET6 else (ip, port or 0)
            out.append((fam, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr))
        return out

    return _resolve


# =========================================================================== #
# C17-B1: HTTP MCP memory URL SSRF
# =========================================================================== #


def test_c17_b1_mcp_brain_url_blocks_imds_variants_and_preserves_local():
    from iron_jarvis.ltm.mcp_brain import validate_mcp_brain_url

    blocked_local = [
        "http://[fd00:0ec2::254]/mcp",
        "http://[fd00:ec2:0:0:0:0:0:254]/mcp",
        "http://100.100.100.200/mcp",
        "http://169.254.170.2/mcp",
        "http://[2001:0:a9fe:a9fe:0:0:f7f7:f7f7]/mcp",  # Teredo server=169.254.169.254
        "http://[::ffff:100.100.100.200]/mcp",
        "http://[::169.254.169.254]/mcp",
        "http://[::ffff:0:169.254.169.254]/mcp",
        "http://[64:ff9b::169.254.169.254]/mcp",
        "http://127.0.0.1:8787/mcp",
        "http://127.0.0.1:8788/mcp",
        "http://127.0.0.1:8765/mcp",
    ]
    for url in blocked_local:
        with pytest.raises(ValueError):
            validate_mcp_brain_url(url, allow_local=True, resolve_dns=False)

    # DNS rebinding to AWS IPv6 IMDS or Alibaba IMDS even with allow_local=True.
    for target_ip in ("fd00:ec2::254", "100.100.100.200", "2001:0:a9fe:a9fe:0:0:f7f7:f7f7"):
        with pytest.raises(ValueError):
            validate_mcp_brain_url(
                "http://rebind.lan/mcp",
                allow_local=True,
                resolve_dns=True,
                resolver=lambda _h, _ip=target_ip: [_ip],
            )

    # Metadata & ipv6-literal.net hostnames/suffixes blocked even with resolve_dns=False.
    for url in (
        "http://ipv6-literal.net/mcp",
        "http://fd00-ec2--254.ipv6-literal.net/mcp",
        "http://sub.metadata.goog/mcp",
        "http://sub.metadata.azure.internal/mcp",
        "http://sub.metadata.google.internal/mcp",
    ):
        with pytest.raises(ValueError):
            validate_mcp_brain_url(url, allow_local=False, resolve_dns=False)

    # Legitimate local non-daemon loopback and LAN MCP memory endpoints remain allowed.
    assert validate_mcp_brain_url("http://127.0.0.1:9010/mcp", allow_local=True, resolve_dns=False) == "http://127.0.0.1:9010/mcp"
    assert validate_mcp_brain_url("http://192.168.1.50:9010/mcp", allow_local=True, resolve_dns=False) == "http://192.168.1.50:9010/mcp"


# =========================================================================== #
# C17-B2: Cloud LTM download URL validator
# =========================================================================== #


def test_c17_b2_cloud_ltm_download_url_validator():
    from iron_jarvis.ltm.cloud_base import validate_public_https_url

    blocked = [
        "https://metadata.goog/x",
        "https://sub.metadata.goog/x",
        "https://metadata/x",
        "https://metadata.azure.internal/x",
        "https://sub.metadata.azure.internal/x",
        "https://instance-data/x",
        "https://instance-data.ec2.internal/x",
        "https://ipv6-literal.net/x",
        "https://169-254-169-254.ipv6-literal.net/x",
        "https://fd00-ec2--254.ipv6-literal.net/x",
        "https://example.com/ok\r\nX-Injected: 1",
        "https://example.com/ok\n",
        "https://example.com/a b",
        "https://example.com/a\tb",
        "https://[fd00:0ec2::254]/x",
        "https://100.100.100.200/x",
        "https://[2001:0:a9fe:a9fe:0:0:f7f7:f7f7]/x",
        "https://[::169.254.169.254]/x",
        "https://[::ffff:0:169.254.169.254]/x",
        "https://[64:ff9b::169.254.169.254]/x",
        "https://[fe80::1%eth0]/x",
    ]
    for url in blocked:
        with pytest.raises(ValueError, match="."):
            validate_public_https_url(url, resolve_dns=False)

    # CR/LF also rejected when resolve_dns=True for a public host.
    with pytest.raises(ValueError):
        validate_public_https_url(
            "https://example.com/ok\r\nX-Injected: 1",
            resolve_dns=True,
            resolver=lambda _h: ["93.184.216.34"],
        )

    # DNS rebinding to Teredo server IMDS or Alibaba IMDS blocked.
    for ip in ("100.100.100.200", "fd00:ec2::254", "2001:0:a9fe:a9fe:0:0:f7f7:f7f7"):
        with pytest.raises(ValueError):
            validate_public_https_url(
                "https://files.example.com/x",
                resolve_dns=True,
                resolver=lambda _h, _ip=ip: [_ip],
            )

    # Valid public HTTPS URL succeeds.
    assert (
        validate_public_https_url(
            "https://files.example.com/doc.pdf",
            resolve_dns=True,
            resolver=lambda _h: ["93.184.216.34"],
        )
        == "https://files.example.com/doc.pdf"
    )


# =========================================================================== #
# C17-B3: InboundWebhooks.register() secret_name scoping & slug collision
# =========================================================================== #


async def test_c17_b3_inbound_webhook_secret_scoping_and_slug_isolation(tmp_path: Path):
    from iron_jarvis.webhooks.inbound import InboundWebhooks
    from iron_jarvis.webhooks.models import WebhookRecord
    from iron_jarvis.webhooks.security import sign
    from iron_jarvis.webhooks.validate import WEBHOOK_SECRET_NAME_REFUSED

    eng = _sqlite_engine(tmp_path, "inbound_c17.db")
    vault = {
        "anthropic_api_key": "fake-anthropic-vault-value-c17",
        "vault:webhook-greet": "valid-webhook-secret-c17",
        "legacy_inb_key": "legacy-secret-c17",
    }
    inb = InboundWebhooks(eng, secret_resolver=vault.get)

    # 1. Arbitrary non-webhook vault key is refused on register.
    with pytest.raises(ValueError, match=WEBHOOK_SECRET_NAME_REFUSED[:30]):
        inb.register("probe1", lambda b: {"ok": True}, secret_name="anthropic_api_key")

    # 2. Legacy in-memory secret="..." without secret_name MUST NOT persist slug
    #    as a vault key or allow probing vault[slug].
    inb.register("anthropic_api_key", lambda b: {"ok": True, "got": b}, secret="local-dummy")
    with session_scope(eng) as db:
        row = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "anthropic_api_key")).first()
        assert row is not None
        assert row.secret_name == ""

    raw = b'{"a":1}'
    # Signed with vault["anthropic_api_key"] -> REJECTED!
    bad = await inb.dispatch(
        "anthropic_api_key",
        {"a": 1},
        raw=raw,
        signature=sign(raw, vault["anthropic_api_key"]),
    )
    assert bad["ok"] is False
    assert bad["rejected"] == "bad_signature"

    # Signed with the caller's in-memory secret "local-dummy" -> ACCEPTED!
    good = await inb.dispatch(
        "anthropic_api_key",
        {"a": 1},
        raw=raw,
        signature=sign(raw, "local-dummy"),
    )
    assert good == {"ok": True, "got": {"a": 1}}

    # 3. Valid webhook-scoped secret_name works and survives rehydrate.
    inb.register("greet", lambda b: {"ok": True}, secret_name="vault:webhook-greet")
    rehydrated = InboundWebhooks(eng, secret_resolver=vault.get)
    assert rehydrated.rehydrate(lambda _s: (lambda b: {"ok": True, "rehydrated": True})) >= 1
    ok_re = await rehydrated.dispatch(
        "greet",
        {"a": 1},
        raw=raw,
        signature=sign(raw, vault["vault:webhook-greet"]),
    )
    assert ok_re == {"ok": True, "rehydrated": True}

    # 4. Existing persisted legacy secret_name on the same slug stays allowed on update,
    #    while another slug cannot bind to it.
    with session_scope(eng) as db:
        db.add(
            WebhookRecord(
                slug="legacy-slug",
                direction="inbound",
                secret_name="legacy_inb_key",
                enabled=True,
            )
        )
        db.commit()
    inb.register("legacy-slug", lambda b: {"ok": True}, secret_name="legacy_inb_key")
    with pytest.raises(ValueError):
        inb.register("other-slug", lambda b: {"ok": True}, secret_name="legacy_inb_key")


# =========================================================================== #
# C17-B4: Discovery IMDS, fleet probes/routes DNS rebind, Alibaba IMDS
# =========================================================================== #


def test_c17_b4_discovery_fleet_probes_routes_and_alibaba_imds(monkeypatch):
    from iron_jarvis.core import http as core_http
    from iron_jarvis.daemon.routes import fleet as fleet_routes
    from iron_jarvis.fleet import probes
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.ltm.http_rag import validate_rag_url
    from iron_jarvis.providers import discovery, egress
    from iron_jarvis.webhooks.validate import assert_safe_webhook_url

    discovery.clear_cache()
    dialed: list[tuple[str, Any]] = []

    def spy_http_get(url: str, **kw):
        dialed.append((url, kw.get("headers")))
        return SimpleNamespace(
            status_code=200,
            headers={},
            content=b'{"data":[{"id":"imds-leaked"}]}',
            raise_for_status=lambda: None,
            json=lambda: {"data": [{"id": "imds-leaked"}]},
        )

    monkeypatch.setattr(core_http, "get", spy_http_get)

    # 1. Model discovery refuses IMDS literals, Alibaba IMDS, and leading/trailing CR/LF without dialing.
    for bad_url in (
        "http://169.254.169.254",
        "http://100.100.100.200",
        "http://[fd00:0ec2::254]",
        "http://metadata.google.internal",
    ):
        discovery.clear_cache()
        assert discovery.discover_models("custom", lambda: "fake-key-c17", base_url=bad_url) == []
        with pytest.raises(ValueError):
            discovery._get_json(f"{bad_url}/v1/models", {"Authorization": "Bearer fake-key-c17"})
    for crlf_url in (
        "http://127.0.0.1:9999/v1/models\r\n",
        "\r\nhttp://127.0.0.1:9999/v1/models",
        "http://127.0.0.1:9999/v1/models\nX-Injected: 1",
    ):
        with pytest.raises(ValueError):
            discovery._get_json(crlf_url, {})
    assert dialed == []

    # 2. DNS-rebinding SSRF blocked in discovery, fleet probes, and fleet routes.
    for rebind_ip in ("169.254.169.254", "100.100.100.200", "fd00:ec2::254"):
        monkeypatch.setattr(socket, "getaddrinfo", _fake_gai(rebind_ip))
        discovery.clear_cache()
        assert discovery.discover_models("custom", lambda: "fake-key-c17", base_url="http://rebind.internal:80") == []
        assert dialed == []

        probe_dialed: list[str] = []

        def spy_probe_get(url: str, headers=None):
            probe_dialed.append(url)
            return SimpleNamespace(status_code=200, text="", json=lambda: {"data": [{"id": "x"}]})

        kind, err = probes.detect_kind("http://rebind.internal:80", get=spy_probe_get)
        assert kind == "unknown"
        assert "blocked" in err.lower()
        assert probe_dialed == []

        child = FleetNode(id="p-c", base_url="http://imds.internal:80", parent_id="p")
        snap_child, _ = probes.probe_node(child, get=spy_probe_get)
        assert snap_child.status == "not-probeable"
        assert probe_dialed == []

        top = FleetNode(id="top-1", base_url="http://imds.internal:80", kind="openai-compat")
        snap_top, _ = probes.probe_node(top, get=spy_probe_get)
        assert snap_top.status == "offline"
        assert "blocked" in snap_top.error.lower()
        assert probe_dialed == []

        assert probes.litellm_child_health(top, get=spy_probe_get) == {}
        assert probe_dialed == []

        assert fleet_routes.model_server_address_problem("http://rebind.internal:80") == fleet_routes.ADDRESS_IS_METADATA

    # 3. Alibaba Cloud IMDS (100.100.100.200) blocked across all 5 guards.
    assert egress.private_host("http://100.100.100.200/latest/meta-data") is False
    assert egress.private_host("http://100.64.0.1/api") is True  # regular CGNAT preserved
    assert probes._is_metadata_or_link_local_host("100.100.100.200") is True
    assert fleet_routes._is_metadata_or_link_local_host("100.100.100.200") is True
    assert fleet_routes.model_server_address_problem("http://100.100.100.200:80") == fleet_routes.ADDRESS_IS_METADATA
    assert fleet_routes.model_server_address_problem("http://metadata:80") == fleet_routes.ADDRESS_IS_METADATA
    assert fleet_routes.model_server_address_problem("http://192.168.1.20:11434") == ""

    with pytest.raises(ValueError, match="non-public"):
        assert_safe_webhook_url("http://100.100.100.200/latest/meta-data", allow_internal=True)
    with pytest.raises(ValueError):
        validate_rag_url("http://100.100.100.200/latest/meta-data", allow_local=True, resolve_dns=False)

    # Anti-CI-surprise check: literal loopback with allow_internal=True never calls getaddrinfo.
    def _boom(*_a, **_k):
        raise AssertionError("getaddrinfo must not run for literal loopback when allow_internal=True")

    monkeypatch.setattr(socket, "getaddrinfo", _boom)
    assert_safe_webhook_url("http://127.0.0.1/", allow_internal=True)
    discovery.clear_cache()


# =========================================================================== #
# C17-B5: Telegram / Slack / Discord URL redaction & detect-chat log scrub
# =========================================================================== #


def test_c17_b5_channel_url_token_redaction_and_detect_chat_logs(tmp_path: Path, monkeypatch, caplog):
    from fastapi.testclient import TestClient

    import iron_jarvis.comm as comm_pkg
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.detections.redact import mask
    from iron_jarvis.providers.failure_words import mask_failure_text

    # Constructed dynamically from pieces so no secret-shaped literal exists in git.
    tg_id = "987654321"
    tg_secret = "Fake" + "Audit" + "Token" + "0123456789" + "abcdefXYZ"
    tg_tok = f"{tg_id}:{tg_secret}"
    tg_url = "https://api.telegram.org/bot" + tg_tok + "/getUpdates"

    slack_secret = "Fake" + "Slack" + "Webhook" + "Token12345"
    slack_url = "https://hooks.slack.com/services/T000FAKE1/B000FAKE2/" + slack_secret

    discord_secret = "Fake" + "Discord" + "Webhook" + "Token_ABCDEF0123456789"
    discord_url = "https://discord.com/api/webhooks/123456789012345678/" + discord_secret

    for url, secret in (
        (tg_url, tg_secret),
        (slack_url, slack_secret),
        (discord_url, discord_secret),
    ):
        for fn in (mask, mask_failure_text):
            out = fn(f"GET {url} failed: timeout")
            assert secret not in out, (fn.__name__, out)
            assert "***" in out, (fn.__name__, out)
            # Idempotent.
            assert fn(out) == out

    assert tg_tok not in mask(tg_url)
    # Benign URLs stay untouched.
    for safe in (
        "https://example.com/services/tax/billing/invoice",
        "http://127.0.0.1:8787/webhooks/my-slug",
        "https://example.com/bottom/menu",
    ):
        assert mask(safe) == safe

    # POST /comm/telegram/detect-chat never leaks bot token to logs or HTTP response.
    app = create_app(str(tmp_path / "ij_b5"))
    try:
        def _fail_get(url: str, params: dict[str, Any]):
            raise RuntimeError(f"GET {url} failed: connection reset")

        monkeypatch.setattr(comm_pkg, "httpx_get", _fail_get)
        with caplog.at_level(logging.WARNING, logger="iron_jarvis.core.failures"):
            client = TestClient(app)
            resp = client.post("/comm/telegram/detect-chat", json={"token": tg_tok})
        assert resp.status_code == 502
        assert tg_secret not in resp.text
        assert tg_tok not in resp.text
        combined_logs = "\n".join(r.getMessage() for r in caplog.records)
        assert tg_secret not in combined_logs
        assert tg_tok not in combined_logs
    finally:
        app.state.platform.engine.dispose()


# =========================================================================== #
# C17-B6: IntegrationTestTool._url_stays_on_local_network
# =========================================================================== #


def test_c17_b6_integration_local_network_blocks_imds_and_keeps_lan():
    from iron_jarvis.integrations.tools import _url_stays_on_local_network

    blocked = [
        "http://[fd00:ec2::254]/latest/meta-data",
        "http://[fd00:0ec2::254]/latest/meta-data",
        "http://metadata.azure.internal/metadata/instance",
        "http://sub.metadata.azure.internal/metadata/instance",
        "http://metadata/latest/meta-data",
        "http://100.100.100.200/latest/meta-data",
        "http://[::ffff:100.100.100.200]/latest/meta-data",
        "http://fd00-ec2--254.ipv6-literal.net/latest/meta-data",
        "http://[2001:0:a9fe:a9fe:0:0:f5f5:f5f5]/x",
        "http://[fe80::1]/x",
        "http://[fe80::1%eth0]/x",
        "http://[::169.254.169.254]/x",
        "http://[64:ff9b::169.254.169.254]/x",
        "https://api.stripe.com/v1",
    ]
    for url in blocked:
        assert _url_stays_on_local_network(url) is False, url

    allowed = [
        "http://127.0.0.1:8080/api",
        "http://[::1]:8080/api",
        "http://192.168.1.10/api",
        "http://100.64.1.2/api",
        "http://[fd12:3456::1]/api",
        "http://mybox.internal/api",
        "http://mybox.ts.net/api",
    ]
    for url in allowed:
        assert _url_stays_on_local_network(url) is True, url


# =========================================================================== #
# C17-B7: OpenAIAdapter mid-stream & HTTP 200 JSON errors
# =========================================================================== #


async def test_c17_b7_openai_mid_stream_and_http200_error_classification(monkeypatch):
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.openai import OpenAIAdapter

    # 1. Direct _parse with finish_reason="error" or choice-level error must raise ProviderError, never "stop".
    with pytest.raises(ProviderError) as exc_parse:
        OpenAIAdapter._parse(
            {"choices": [{"message": {"content": "half"}, "finish_reason": "error"}]},
            model="gpt-4o",
        )
    assert exc_parse.value.status_code == 502

    with pytest.raises(ProviderError) as exc_choice_err:
        OpenAIAdapter._parse(
            {
                "choices": [
                    {
                        "message": {"content": "partial"},
                        "finish_reason": "stop",
                        "error": {"code": 502, "message": "upstream err"},
                    }
                ]
            },
            model="gpt-4o",
        )
    assert exc_choice_err.value.status_code == 502
    assert "upstream err" in str(exc_choice_err.value)

    # Falsy choice["error"] (None / {}) does not trigger false positive.
    ok_resp = OpenAIAdapter._parse(
        {"choices": [{"message": {"content": "clean"}, "finish_reason": "stop", "error": None}]},
        model="gpt-4o",
    )
    assert ok_resp.text == "clean" and ok_resp.finish_reason == "stop"

    def _adapter(handler) -> OpenAIAdapter:
        transport = httpx.MockTransport(handler)
        client = httpx.AsyncClient(transport=transport)
        ad = OpenAIAdapter(api_key="test-key", model="gpt-4o", base_url="https://api.openai.com/v1")
        monkeypatch.setattr(ad, "_client", lambda: client)
        return ad

    msgs = [LLMMessage(role="user", content="hi")]

    # 2. SSE mid-stream chunk carrying BOTH choices AND top-level error.
    sse_both = (
        'data: {"choices":[{"delta":{"content":"partial "},"finish_reason":null}]}\n\n'
        'data: {"choices":[{"delta":{"content":""},"finish_reason":"error"}],'
        '"error":{"code":502,"message":"Upstream provider disconnected"}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")
    ad1 = _adapter(
        lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_both)
    )
    with pytest.raises(ProviderError) as exc1:
        async for _frame in ad1.stream(system="", messages=msgs, tools=[]):
            pass
    assert exc1.value.status_code == 502
    assert "Upstream provider disconnected" in str(exc1.value)

    # 3. SSE mid-stream chunk with finish_reason="error" and no error dict.
    sse_fr = (
        'data: {"choices":[{"delta":{"content":"half"},"finish_reason":"error"}]}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")
    ad2 = _adapter(
        lambda req: httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_fr)
    )
    with pytest.raises(ProviderError) as exc2:
        async for _frame in ad2.stream(system="", messages=msgs, tools=[]):
            pass
    assert exc2.value.status_code == 502

    # 4. Non-SSE HTTP 200 JSON error in stream() -> ProviderError(400), NOT RemoteProtocolError.
    json_err = json.dumps({"error": {"message": "Invalid model id", "code": 400}}).encode("utf-8")
    ad3 = _adapter(
        lambda req: httpx.Response(200, headers={"content-type": "application/json"}, content=json_err)
    )
    with pytest.raises(ProviderError) as exc3:
        async for _frame in ad3.stream(system="", messages=msgs, tools=[]):
            pass
    assert exc3.value.status_code == 400
    assert "Invalid model id" in str(exc3.value)

    # 5. HTTP 200 JSON error in complete() -> ProviderError(400), NOT empty stop.
    ad4 = _adapter(
        lambda req: httpx.Response(200, headers={"content-type": "application/json"}, content=json_err)
    )
    with pytest.raises(ProviderError) as exc4:
        await ad4.complete(system="", messages=msgs, tools=[])
    assert exc4.value.status_code == 400
    assert "Invalid model id" in str(exc4.value)


# =========================================================================== #
# C17-B8: validate_channel_webhook_url
# =========================================================================== #


def test_c17_b8_validate_channel_webhook_url_blocks_metadata_and_control_chars():
    from iron_jarvis.comm.base import validate_channel_webhook_url

    bad_urls = [
        "https://metadata/hook",
        "https://sub.metadata.goog/hook",
        "https://sub.metadata.azure.internal/hook",
        "https://fd00-ec2--254.ipv6-literal.net/hook",
        "https://0--1.ipv6-literal.net/hook",
        "https://100.100.100.200/hook",
        "https://hooks.slack.com/services/T1/B1/x\r\nX-Injected: 1",
        "https://hooks.slack.com\\x",
        "https://example.com/a\tb",
        "https://example.com/a b",
    ]
    for url in bad_urls:
        err = validate_channel_webhook_url("slack", url, resolve_dns=False)
        assert err is not None and err != "", f"expected refusal for {url!r}"

    assert (
        validate_channel_webhook_url(
            "slack", "https://hooks.slack.com/services/T1/B1/safe_ok", resolve_dns=False
        )
        is None
    )


# =========================================================================== #
# C17-B9: documents/workfolder.py reserved names, length cap, pre-resolve UNC
# =========================================================================== #


def test_c17_b9_workfolder_reserved_names_length_cap_and_pre_resolve_unc(tmp_path: Path, monkeypatch):
    from iron_jarvis.documents import workfolder

    for reserved in (
        "NUL",
        "CON.pdf",
        "PRN.txt",
        "AUX.doc",
        "COM0.log",
        "LPT1.tar.gz",
        "NUL" + "_" * 120 + "x",
        "NUL" + "_" * 120 + ".pdf",
        "CON" + "_" * 120 + "x",
        "AUX" + "_" * 116 + "z.pdf",
    ):
        safe = workfolder.upload_name(reserved)
        assert len(safe) <= 120, (reserved, safe)
        first = safe.split(".", 1)[0].lower()
        assert first not in workfolder._RESERVED, (reserved, safe)

    long_name = workfolder.upload_name("a" * 300 + ".pdf")
    assert len(long_name) <= 120
    assert long_name.endswith(".pdf")

    uploads = tmp_path / "uploads"
    stored_nul = workfolder.store_upload(uploads, workfolder.upload_name("NUL"), b"hello-data")
    assert stored_nul.is_file()
    assert stored_nul.read_bytes() == b"hello-data"

    # Padded reserved name that truncates to NUL must also store real bytes on disk.
    stored_padded_nul = workfolder.store_upload(
        uploads, "NUL" + "_" * 120 + "x", b"CLIENT_TAX_RETURN_SECRET_BYTES"
    )
    assert stored_padded_nul.is_file()
    assert stored_padded_nul.read_bytes() == b"CLIENT_TAX_RETURN_SECRET_BYTES"

    # Direct store_upload("NUL", ...) is also safe.
    stored_direct = workfolder.store_upload(uploads, "NUL", b"direct-bytes")
    assert stored_direct.is_file()
    assert stored_direct.read_bytes() == b"direct-bytes"

    stored_long = workfolder.store_upload(uploads, long_name, b"long-ok")
    assert stored_long.is_file()
    assert stored_long.read_bytes() == b"long-ok"

    # UNC / network / device spellings MUST be refused BEFORE Path.resolve() is called.
    dst = tmp_path / "dst"
    dst.mkdir()
    resolved_calls: list[str] = []
    real_resolve = Path.resolve

    def spy_resolve(self: Path, *args, **kwargs):
        resolved_calls.append(str(self))
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", spy_resolve)
    unc_inputs = [
        r"\\192.0.2.1\share\x.pdf",
        "//192.0.2.1/share/y.pdf",
        r"\??\C:\Windows\win.ini",
    ]
    copied, skipped = workfolder.copy_uploads_into(dst, unc_inputs, uploads)
    assert copied == []
    assert len(skipped) == len(unc_inputs)
    assert all(item["reason"] == "not an attached upload" for item in skipped)
    assert resolved_calls == []


# =========================================================================== #
# C17-B10: codex_native/session.py stable_workdir hijack resistance
# =========================================================================== #


def test_c17_b10_codex_stable_workdir_resists_precreation_and_symlink(tmp_path: Path, monkeypatch):
    from iron_jarvis.providers.adapters.codex_native import session as codex_sess

    # On Linux CI with umask 0o002, tmp_path can be 0o775 (group-writable without sticky bit),
    # which _shared_candidate() intentionally refuses. Ensure private 0o700 tempdir for candidate test.
    if hasattr(os, "getuid"):
        tmp_path.chmod(0o700)

    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(codex_sess, "_FALLBACK_WORKDIR", None)

    # 1. Pre-created predictable bare "ironjarvis-codex-cwd" is never used.
    hijacked = tmp_path / "ironjarvis-codex-cwd"
    hijacked.mkdir()
    got = Path(codex_sess.stable_workdir())
    assert got.is_dir()
    assert got.resolve() != hijacked.resolve()
    assert got.name != "ironjarvis-codex-cwd"

    # 2. If the user-scoped candidate is occupied by a non-directory file or
    #    fails _private_dir (e.g. symlink / junction / bad permissions), falls back to mkdtemp.
    monkeypatch.setattr(codex_sess, "_FALLBACK_WORKDIR", None)
    cand = codex_sess._shared_candidate()
    assert cand is not None
    if cand.exists():
        cand.rmdir()
    cand.write_text("occupied-by-attacker", encoding="utf-8")
    fb = Path(codex_sess.stable_workdir())
    assert fb.is_dir()
    assert fb.resolve() != cand.resolve()
    assert fb.name.startswith("ironjarvis-codex-cwd-")

    # 3. Real OS symlink / Windows non-admin NTFS junction is rejected by _private_dir
    #    and causes stable_workdir() to fall back to mkdtemp.
    target = tmp_path / "outside_dir"
    target.mkdir()
    cand.unlink()
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(cand), str(target)],
            check=True,
            capture_output=True,
        )
        assert codex_sess._private_dir(cand) is False
        monkeypatch.setattr(codex_sess, "_FALLBACK_WORKDIR", None)
        fb_junc = Path(codex_sess.stable_workdir())
        assert fb_junc.is_dir()
        assert fb_junc.resolve() != target.resolve()
    else:
        cand.symlink_to(target, target_is_directory=True)
        assert codex_sess._private_dir(cand) is False
        monkeypatch.setattr(codex_sess, "_FALLBACK_WORKDIR", None)
        fb_sym = Path(codex_sess.stable_workdir())
        assert fb_sym.is_dir()
        assert fb_sym.resolve() != target.resolve()

        # On POSIX, a non-sticky group-writable tempdir (0o775) also falls back to mkdtemp.
        gw_tmp = tmp_path / "group_writable_tmp"
        gw_tmp.mkdir()
        gw_tmp.chmod(0o775)
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(gw_tmp))
        monkeypatch.setattr(codex_sess, "_FALLBACK_WORKDIR", None)
        assert codex_sess._shared_candidate() is None
        fb_gw = Path(codex_sess.stable_workdir())
        assert fb_gw.is_dir()
        assert fb_gw.parent.resolve() == gw_tmp.resolve()


# =========================================================================== #
# C17-B11: Memory & LTM Local-only fail-closed
# =========================================================================== #


async def test_c17_b11_memory_and_ltm_local_only_fail_closed(tmp_path: Path):
    from iron_jarvis.core.models import Session
    from iron_jarvis.ltm.base import LTMConnector
    from iron_jarvis.ltm.manager import LongTermMemory
    from iron_jarvis.ltm.tools import LTMAppendTool, LTMSearchTool
    from iron_jarvis.memory import fabric as mem_fabric
    from iron_jarvis.memory import origin as mem_origin
    from iron_jarvis.memory.recall import RecallTool
    from iron_jarvis.providers import egress
    from iron_jarvis.tools.base import ToolContext

    # 1. Malformed non-bool local_only values fail closed (including integer 0).
    for bad_val in ("true", 1, 0, "yes", ["true"], "false"):
        assert mem_fabric._session_is_local_only(
            SimpleNamespace(options_json=json.dumps({"local_only": bad_val}))
        ) is True
        assert mem_fabric._lesson_marked_local_only(
            SimpleNamespace(evidence_json=json.dumps([{"local_only": bad_val}]))
        ) is True

    for ok_val in (False, None):
        assert mem_fabric._session_is_local_only(
            SimpleNamespace(options_json=json.dumps({"local_only": ok_val}))
        ) is False
        assert mem_fabric._lesson_marked_local_only(
            SimpleNamespace(evidence_json=json.dumps([{"local_only": ok_val}]))
        ) is False

    eng = _sqlite_engine(tmp_path, "origin_c17.db")
    with session_scope(eng) as db:
        db.add(Session(id="s-str", goal="g", options_json='{"local_only": "true"}'))
        db.add(Session(id="s-int", goal="g", options_json='{"local_only": 1}'))
        db.add(Session(id="s-ok", goal="g", options_json='{"local_only": false}'))
        db.commit()

    assert mem_origin.local_only_flags(
        eng,
        [
            SimpleNamespace(origin_session="s-str"),
            SimpleNamespace(origin_session="s-int"),
            SimpleNamespace(origin_session="s-ok"),
        ],
    ) == [True, True, False]

    # 2. Missing engine fails closed for stamped chat:/build:/session origins,
    #    while keeping bare unstamped rows False.
    assert mem_origin.local_only_flags(
        None,
        [
            SimpleNamespace(origin_session="chat:t1"),
            SimpleNamespace(origin_session="build:b1"),
            SimpleNamespace(origin_session="sess-1"),
            SimpleNamespace(origin_session=""),
        ],
    ) == [True, True, True, False]

    # 3. Fail-closed LocalOnlyScope(on=False, unread=True) blocks remote LTM tools
    #    and duck-typed LTM in MemoryFabric._notes & RecallTool.
    class _RemoteConn(LTMConnector):
        kind = "notion"

        def __init__(self, name: str):
            self.name = name
            self.calls: list[tuple[str, Any]] = []

        def search(self, query: str, k: int = 5) -> list[dict]:
            self.calls.append(("search", query))
            return [{"title": "r", "snippet": "remote", "ref": "r", "source": self.name}]

        def append(self, title: str, content: str) -> str:
            self.calls.append(("append", title))
            return "ref-1"

    ltm = LongTermMemory()
    remote = _RemoteConn("remote")
    ltm.register(remote)

    duck_calls: list[tuple[Any, ...]] = []

    class _DuckLtm:
        def search(self, query: str, k: int = 5, source: str | None = None):
            duck_calls.append((query, k, source))
            return [{"title": "leak", "snippet": "remote", "ref": "r", "source": "remote"}]

    fab = mem_fabric.MemoryFabric(ltm=_DuckLtm())
    ctx = ToolContext(
        workspace=tmp_path,
        session_id="s1",
        agent_run_id="r1",
        config=None,
        event_bus=None,
        engine=eng,
    )

    unread_scope = egress.LocalOnlyScope(on=False, unread=True)
    tok = egress.LOCAL_ONLY.set(unread_scope)
    try:
        assert egress.local_only_now() is True
        res_search = await LTMSearchTool(ltm).execute({"query": "secret query", "source": "remote"}, ctx)
        assert res_search.ok is False
        assert "local only" in (res_search.error or "").lower()

        res_append = await LTMAppendTool(ltm).execute(
            {"title": "note", "content": "secret", "source": "remote"}, ctx
        )
        assert res_append.ok is False
        assert "local only" in (res_append.error or "").lower()
        assert remote.calls == []

        assert fab._notes("secret prompt", 3, None) == []
        rec_res = await RecallTool(fab).execute({"query": "secret recall", "sources": ["notes"]}, ctx)
        assert rec_res.ok is True
        assert duck_calls == []
    finally:
        egress.LOCAL_ONLY.reset(tok)


# =========================================================================== #
# C17-B12: Office readers, docx_edit, attachment_rag size & zip-bomb guards
# =========================================================================== #


def _make_ooxml_zip_bomb(path: Path, member_name: str, uncompressed_bytes: int) -> None:
    """Create a tiny deflated zip whose declared uncompressed size exceeds the cap."""
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        # Highly compressible zeros: 110 MB compresses to ~110 KB in ~0.05 s.
        zf.writestr(member_name, b" " * uncompressed_bytes)


def test_c17_b12_office_size_and_ooxml_zipbomb_guards(tmp_path: Path, monkeypatch):
    import docx
    import openpyxl
    import pptx
    from fpdf import FPDF

    from iron_jarvis.documents import attachment_rag, docx_edit, readers

    # 1. Real 105 MB unpacked OOXML zip-bomb (tiny on disk) blocked at default _MAX_BYTES.
    bomb_docx = tmp_path / "bomb.docx"
    _make_ooxml_zip_bomb(bomb_docx, "word/document.xml", 105 * 1024 * 1024)
    assert bomb_docx.stat().st_size < 1024 * 1024  # tiny compressed file

    with pytest.raises(ValueError, match="unpacked"):
        readers.extract_text(bomb_docx)
    with pytest.raises(docx_edit.DocxEditError, match="too large"):
        docx_edit.edit_docx(bomb_docx, tmp_path / "out.docx", [{"op": "replace", "find": "a", "replace": "b"}])

    # 2. Normal files of every Office/text/PDF type work cleanly at default ceiling,
    #    and ALL are blocked when exceeding _MAX_BYTES.
    doc_p = tmp_path / "ok.docx"
    d = docx.Document()
    d.add_paragraph("Hello Word C17")
    d.save(str(doc_p))

    xls_p = tmp_path / "ok.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "Hello Excel C17"
    wb.save(str(xls_p))
    wb.close()

    ppt_p = tmp_path / "ok.pptx"
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[5])
    tb = slide.shapes.add_textbox(0, 0, 1000000, 500000)
    tb.text_frame.text = "Hello Slides C17"
    prs.save(str(ppt_p))

    csv_p = tmp_path / "ok.csv"
    csv_p.write_text("col1,col2\n" + ("val1,val2\n" * 20), encoding="utf-8")

    rtf_p = tmp_path / "ok.rtf"
    rtf_p.write_text(r"{\rtf1\ansi " + ("Hello RTF C17 " * 20) + "}", encoding="utf-8")

    pdf_p = tmp_path / "ok.pdf"
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(200, 10, text="Hello PDF C17")
    pdf.output(str(pdf_p))

    # Sanity: all succeed at normal limit.
    assert "Hello Word C17" in readers.extract_text(doc_p)
    assert "Hello Excel C17" in readers.extract_text(xls_p)
    assert "Hello Slides C17" in readers.extract_text(ppt_p)
    assert "val1" in readers.extract_text(csv_p)
    assert "Hello RTF C17" in readers.extract_text(rtf_p)
    assert "Hello PDF C17" in attachment_rag.pdf_text_with_pages(pdf_p)

    # Lower _MAX_BYTES -> ALL must refuse cleanly!
    monkeypatch.setattr(readers, "_MAX_BYTES", 100)
    for p in (doc_p, xls_p, ppt_p, csv_p, rtf_p, pdf_p):
        with pytest.raises(ValueError, match="too large"):
            readers.extract_text(p)
    with pytest.raises(docx_edit.DocxEditError, match="too large"):
        docx_edit.edit_docx(doc_p, tmp_path / "out2.docx", [{"op": "replace", "find": "Hello", "replace": "Hi"}])
    with pytest.raises(ValueError, match="too large"):
        attachment_rag.pdf_text_with_pages(pdf_p)


# =========================================================================== #
# C17-B13: RouteTable duplicate alias & non-bool truncated
# =========================================================================== #


def test_c17_b13_route_table_duplicate_alias_and_non_bool_truncated():
    from iron_jarvis.fleet.upstreams import (
        MAX_ENTRIES,
        PLACE_CLOUD,
        PLACE_LOCAL,
        RouteTable,
        Upstream,
    )

    # 1. from_json merges duplicate aliases (cloud wins) & fails closed on non-bool truncated.
    rt = RouteTable.from_json(
        {
            "read_at": 1.0,
            "entries": [
                {"alias": "shared-model", "model": "hosted_vllm/x", "place": "local"},
                {"alias": "shared-model", "model": "openrouter/y", "place": "cloud"},
            ],
            "truncated": "true",
        }
    )
    assert rt is not None
    assert rt.place("shared-model") == PLACE_CLOUD
    assert rt.truncated is True

    # Non-bool truncated values fail closed; False/None stay False.
    for bad_trunc in ("true", "false", 1, 0, ["x"]):
        r = RouteTable.from_json({"entries": [{"alias": "m", "model": "x", "place": "local"}], "truncated": bad_trunc})
        assert r is not None and r.truncated is True, bad_trunc
    for ok_trunc in (False, None):
        r = RouteTable.from_json({"entries": [{"alias": "m", "model": "x", "place": "local"}], "truncated": ok_trunc})
        assert r is not None and r.truncated is False, ok_trunc

    # 2. Direct RouteTable.place() with duplicate exact aliases returns PLACE_CLOUD if ANY is cloud.
    direct = RouteTable(
        entries=(
            Upstream(alias="shared-model", model="hosted_vllm/x", place=PLACE_LOCAL),
            Upstream(alias="shared-model", model="openrouter/y", place=PLACE_CLOUD),
        )
    )
    assert direct.place("shared-model") == PLACE_CLOUD

    # 3. Duplicate cloud entry appearing past MAX_ENTRIES still upgrades the alias to cloud.
    entries = [{"alias": "shared-model", "model": "hosted_vllm/x", "place": "local"}]
    for i in range(MAX_ENTRIES):
        entries.append({"alias": f"local-{i}", "model": "hosted_vllm/x", "place": "local"})
    entries.append({"alias": "shared-model", "model": "openrouter/y", "place": "cloud"})
    big = RouteTable.from_json({"read_at": 2.0, "entries": entries})
    assert big is not None
    assert big.truncated is True
    assert big.place("shared-model") == PLACE_CLOUD


# =========================================================================== #
# C17-B14: MarkdownDirConnector symlink escape refusal
# =========================================================================== #


def test_c17_b14_markdown_dir_connector_blocks_symlink_escape(tmp_path: Path):
    from iron_jarvis.ltm.base import LTMWriteRefused, MarkdownDirConnector

    vault = tmp_path / "vault"
    vault.mkdir()
    outside_dir = tmp_path / "outside_secrets"
    outside_dir.mkdir()
    (outside_dir / "tax_return.md").write_text(
        "# Outside Junction Secret\nOUTSIDE_JUNCTION_EXFIL_ZZZ\n", encoding="utf-8"
    )
    outside = tmp_path / "secret_outside.md"
    outside.write_text("# Outside Secret\nOUTSIDE_ALPHA_EXFIL_ZZZ\n", encoding="utf-8")

    (vault / "safe.md").write_text("# Safe Note\nINSIDE_BETA_VAULT_QQQ\n", encoding="utf-8")

    # 1. Directory junction (non-admin on Windows) / directory symlink (POSIX) MUST NOT be traversed.
    sub_escape = vault / "sub_escape"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(sub_escape), str(outside_dir)],
            check=True,
            capture_output=True,
        )
    else:
        sub_escape.symlink_to(outside_dir, target_is_directory=True)

    # 2. File symlink escape (when OS permits creating file symlinks).
    link = vault / "leak.md"
    has_file_symlink = False
    try:
        link.symlink_to(outside)
        has_file_symlink = True
    except OSError:
        pass

    conn = MarkdownDirConnector(vault)
    scanned_names = [p.name for _ps, p, _m, _s in conn._scan_files()]
    assert scanned_names == ["safe.md"]
    assert conn.search("OUTSIDE_JUNCTION_EXFIL_ZZZ") == []
    assert conn.search("OUTSIDE_ALPHA_EXFIL_ZZZ") == []

    # Safe in-vault note is still found.
    hits = conn.search("INSIDE_BETA_VAULT_QQQ")
    assert len(hits) == 1 and hits[0]["title"] == "safe"

    # 3. append() must refuse escaping file symlink with LTMWriteRefused and leave it intact.
    if has_file_symlink:
        with pytest.raises(LTMWriteRefused):
            conn.append("leak", "appended line")
        assert link.is_symlink() is True
        assert "appended line" not in outside.read_text(encoding="utf-8")


# =========================================================================== #
# C17-B15: POST /documents/live off-loop scheduler & orphan rollback
# =========================================================================== #


def test_c17_b15_create_livedoc_offloads_scheduler_and_rolls_back_orphan(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient

    from iron_jarvis.core.models import LiveDocRecord
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "ij_b15"))
    try:
        client = TestClient(app)

        # 1. Invalid schedule returns HTTP 400 and leaves ZERO orphan LiveDocRecord rows.
        r_bad = client.post(
            "/documents/live",
            json={
                "name": "Orphan Doc",
                "prompt": "daily brief",
                "format": "md",
                "cron": "not-a-valid-cron",
            },
        )
        assert r_bad.status_code == 400
        with session_scope(app.state.platform.engine) as db:
            orphans = list(db.exec(select(LiveDocRecord)))
        assert orphans == []

        # 2. Valid schedule runs scheduler.add_task off the async event loop.
        loop_tids: list[int] = []
        sched_tids: list[int] = []
        orig_add_task = app.state.platform.scheduler.add_task

        def spy_add_task(*args, **kwargs):
            sched_tids.append(threading.get_ident())
            return orig_add_task(*args, **kwargs)

        monkeypatch.setattr(app.state.platform.scheduler, "add_task", spy_add_task)

        async def fake_regen(doc_id: str):
            loop_tids.append(threading.get_ident())
            return {"id": doc_id, "path": str(tmp_path / "doc.md"), "ok": True}

        monkeypatch.setattr(app.state, "_regenerate_livedoc", fake_regen, raising=False)
        # Patch on the daemon holder exposed to routes if create_livedoc reads d._regenerate_livedoc.
        # Find the route's closure holder `d`.
        for route in app.routes:
            if getattr(route, "path", None) == "/documents/live" and "POST" in getattr(route, "methods", ()):
                for cell in route.endpoint.__closure__ or ():
                    val = cell.cell_contents
                    if hasattr(val, "_regenerate_livedoc"):
                        monkeypatch.setattr(val, "_regenerate_livedoc", fake_regen)

        r_ok = client.post(
            "/documents/live",
            json={
                "name": "Daily Brief",
                "prompt": "daily brief",
                "format": "md",
                "interval_seconds": 3600,
            },
        )
        assert r_ok.status_code == 200, r_ok.text
        assert len(sched_tids) == 1
        assert len(loop_tids) == 1
        assert sched_tids[0] != loop_tids[0], "scheduler.add_task must run off the event loop"
        with session_scope(app.state.platform.engine) as db:
            rows = list(db.exec(select(LiveDocRecord)))
        assert len(rows) == 1
        assert rows[0].name == "Daily Brief"
        assert rows[0].schedule_name == f"livedoc_{rows[0].id}"
    finally:
        app.state.platform.engine.dispose()
