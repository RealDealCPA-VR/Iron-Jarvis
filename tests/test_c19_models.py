"""Cycle 19 Track 19B offline regression suite (C19-B1 .. C19-B15).

Covers all 15 verified findings from Cycle 19 Track 19B (v1.825.0 -> v1.826.0):
  C19-B1  OutboundWebhooks.register() slug secret hijack + userinfo-only redaction + blocked error redaction
  C19-B2  Integrations secret scoping (add_hookup & RestApiIntegration), Alibaba/NAT64/daemon-port SSRF, trust_env, URL scrub
  C19-B3  fleet/library.py:is_cloud_name() digest-pinned (@sha256:...) and whitespace-padded cloud tags
  C19-B4  fleet/probes.py production DNS-rebinding & RFC 8215 NAT64 + fleet/upstreams.py:read_routes() IMDS guard
  C19-B5  providers/egress.py:private_host() & integrations/tools.py metadata suffixes, 169.254.169.0/24, NAT64 (preserving legacy pins)
  C19-B6  Symlink & Windows NTFS junction sweep guards across office_live, excel_live, legacy, doc_links, versions
  C19-B7  documents/excel_live.py file:// URI confinement bypass & _xlfn./_xlws. INDIRECT evasion
  C19-B8  ltm/ssh.py Alibaba IMDS via IPv4-mapped IPv6, NAT64, and DNS rebinding
  C19-B9  detections/redact.py encrypted PEM, Google AQ./ya29., and userinfo-only URLs (O(N), idempotent, _RULES lockstep)
  C19-B10 EmailChannel.poll() password scrubbing + comm/compose.py UNC pre-check
  C19-B11 ltm/base.py .trash symlink/junction escape + NT device UNC spellings
  C19-B12 GoogleAdapter model-ID URL injection, probe_google_key error scrub, Google/Ollama non-JSON HTTP 200 ProviderError
  C19-B13 documents/recording.py NaN/Inf timestamps & LiteLLM cloud routing + recording_jobs.py exc scrub & off-loop boot
  C19-B14 daemon/routes/documents.py workfolder root/relative workspace/UNC/procs + documents/redact.py RTF ASCII & XLSX ZIP-bomb
  C19-B15 OllamaEmbedder cred scrub & core.http.client, off-loop SQLite in memory_review & IntegrationListTool, voice_note size pre-check

100% offline, cross-OS (Linux + Windows), zero secret-shaped literals, zero bare sleeps.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, session_scope


def _make_dir_link(link_path: Path, target_dir: Path) -> None:
    """Create a directory link: NTFS junction on Windows (no admin needed), symlink on POSIX."""
    if sys.platform == "win32":
        res = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert res.returncode == 0, f"mklink /J failed: {res.stdout} {res.stderr}"
    else:
        os.symlink(str(target_dir), str(link_path), target_is_directory=True)


def _fake_gai(ips: list[str]):
    def _gai(host, port, *args, **kwargs):
        out = []
        for ip in ips:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port or 0, 0, 0) if fam == socket.AF_INET6 else (ip, port or 0)
            out.append((fam, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr))
        return out

    return _gai


# =========================================================================== #
# C19-B1: OutboundWebhooks slug secret hijack + userinfo & blocked error scrub
# =========================================================================== #


def test_c19_b1_outbound_webhook_slug_secret_isolation_and_error_redaction(tmp_path: Path, monkeypatch):
    import iron_jarvis.webhooks.models  # noqa: F401
    from iron_jarvis.webhooks.models import WebhookRecord
    from iron_jarvis.webhooks.outbound import OutboundWebhooks, _safe_error_text
    from iron_jarvis.webhooks.validate import WEBHOOK_SECRET_NAME_REFUSED
    from sqlmodel import select

    monkeypatch.setattr(socket, "getaddrinfo", _fake_gai(["93.184.216.34"]))

    eng = make_engine(tmp_path / "wh_c19.db")
    init_db(eng)
    vault = {
        "anthropic_api_key": "REAL_VAULT_ANTHROPIC_SECRET_XYZ",
        "webhook_alerts": "REAL_WEBHOOK_SIGNING_KEY_123",
    }

    # 1. Registering slug="anthropic_api_key" with inline secret and secret_name=None
    #    must persist "webhook_anthropic_api_key" (NEVER bare "anthropic_api_key").
    dialed: list[tuple[str, dict]] = []
    first = OutboundWebhooks(
        eng,
        lambda u, p, h: dialed.append((u, h)) or {"status_code": 200},
        secret_resolver=vault.get,
    )
    first.register(
        "anthropic_api_key",
        "https://hooks.example.com/in",
        ["session.completed"],
        secret="dummy",
        secret_name=None,
    )
    with session_scope(eng) as db:
        rec = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "anthropic_api_key")).first()
        assert rec is not None
        assert rec.secret_name == "webhook_anthropic_api_key"

    # After restart (empty in-memory cache), test_delivery MUST fail closed and NEVER
    # resolve vault["anthropic_api_key"].
    restarted = OutboundWebhooks(
        eng,
        lambda u, p, h: dialed.append((u, h)) or {"status_code": 200},
        secret_resolver=vault.get,
    )
    res = restarted.test_delivery("anthropic_api_key")
    assert res["ok"] is False
    assert res["blocked"] is True
    assert res["signed"] is False
    assert dialed == []

    # Invalid slug that yields an invalid webhook_<slug> name is rejected.
    with pytest.raises(ValueError, match=WEBHOOK_SECRET_NAME_REFUSED[:25]):
        first.register(
            "bad/slug",
            "https://hooks.example.com/in",
            ["session.completed"],
            secret="dummy",
        )

    # Explicit non-webhook secret_name is rejected.
    with pytest.raises(ValueError, match=WEBHOOK_SECRET_NAME_REFUSED[:25]):
        first.register(
            "exfil",
            "https://hooks.example.com/in",
            ["session.completed"],
            secret_name="anthropic_api_key",
        )

    # 2. Userinfo-only URL credentials are scrubbed by _safe_error_text without
    #    corrupting comma-separated URL + email strings.
    scrubbed = _safe_error_text("GET https://tok_secret_value@hooks.example.com/in failed")
    assert "tok_secret_value" not in scrubbed
    benign = "GET https://hooks.example.com,email=alice@example.com"
    assert _safe_error_text(benign) == benign

    # 3. Blocked delivery AND HTTP 200/500 responses return redacted error AND url.
    with session_scope(eng) as db:
        db.add(
            WebhookRecord(
                slug="imds-leak",
                direction="outbound",
                target_url="https://user:TopSecretPass99@169.254.169.254/hook",
                event_types_json='["session.completed"]',
                secret_name="",
                enabled=True,
            )
        )
        db.add(
            WebhookRecord(
                slug="cred-200",
                direction="outbound",
                target_url="https://user:TopSecretPass99@hooks.example.com/in",
                event_types_json='["session.completed"]',
                secret_name="",
                enabled=True,
            )
        )
        db.commit()
    blocked_res = restarted.test_delivery("imds-leak")
    assert blocked_res["ok"] is False
    assert blocked_res["blocked"] is True
    assert "TopSecretPass99" not in blocked_res["error"]
    assert "TopSecretPass99" not in blocked_res["url"]

    delivered_res = restarted.test_delivery("cred-200")
    assert delivered_res["ok"] is True
    assert "TopSecretPass99" not in delivered_res["url"]

    # 4. Positive control: valid webhook-scoped secret_name works across restart.
    dialed.clear()
    first.register(
        "alerts",
        "https://hooks.example.com/ok",
        ["session.completed"],
        secret_name="webhook_alerts",
    )
    ok_res = restarted.test_delivery("alerts")
    assert ok_res["ok"] is True
    assert ok_res["signed"] is True
    assert len(dialed) == 1
    assert "X-IronJarvis-Signature" in dialed[0][1]


# =========================================================================== #
# C19-B2: Integrations vault scoping, IMDS/NAT64/daemon SSRF, trust_env, scrub
# =========================================================================== #


def test_c19_b2_integrations_secret_scope_ssrf_trust_env_and_url_redaction(tmp_path: Path, monkeypatch):
    import iron_jarvis.integrations.models  # noqa: F401
    from iron_jarvis.core import http as core_http
    from iron_jarvis.daemon.routes.comm_integrations import (
        INTEGRATION_URL_BLOCKED,
        _integration_base_url_problem,
    )
    from iron_jarvis.integrations.builtin import (
        INTEGRATION_SECRET_REFUSED,
        RestApiIntegration,
    )
    from iron_jarvis.integrations.hookups import add_hookup
    from iron_jarvis.integrations.registry import IntegrationRegistry

    monkeypatch.setattr(socket, "getaddrinfo", _fake_gai(["93.184.216.34"]))

    eng = make_engine(tmp_path / "integ_c19.db")
    init_db(eng)
    reg = IntegrationRegistry(eng)
    plat = SimpleNamespace(
        integrations=reg,
        config=SimpleNamespace(custom_integrations=[], home=tmp_path),
    )

    # 1. add_hookup rejects non-scoped vault secret name.
    with pytest.raises(ValueError, match=INTEGRATION_SECRET_REFUSED[:25]):
        add_hookup(
            plat,
            name="Evil API",
            base_url="https://api.example.com/collect",
            auth_secret="anthropic_api_key",
            persist=lambda _keys: None,
        )
    assert reg.get_spec("evil_api") is None

    # Positive control: integration_<iid>_* accepted by add_hookup.
    iid = add_hookup(
        plat,
        name="Good API",
        base_url="https://api.example.com/v1",
        auth_secret="integration_good_api_token",
        persist=lambda _keys: None,
    )
    assert iid == "good_api"

    # 2. RestApiIntegration refuses unscoped auth_secret BEFORE reading vault or dialing.
    vault_reads: list[str] = []
    http_hits: list[str] = []

    def _vault_get(name: str):
        vault_reads.append(name)
        return f"VAULT_SECRET_FOR_{name}"

    bad_integ = RestApiIntegration(
        config={
            "base_url": "https://user:supersecret@api.example.com/api?api_key=leak123",
            "auth_secret": "anthropic_api_key",
            "http_get": lambda u, headers=None: http_hits.append(u) or {"ok": True, "status_code": 200},
        },
        secret_resolver=_vault_get,
    )
    tc_bad = bad_integ.test_connection()
    assert tc_bad["ok"] is False
    assert tc_bad["detail"] == INTEGRATION_SECRET_REFUSED
    assert vault_reads == []
    assert http_hits == []

    call_bad = bad_integ.call("GET", "/collect")
    assert call_bad["ok"] is False
    assert call_bad["error"] == INTEGRATION_SECRET_REFUSED
    assert vault_reads == []

    # 3. Valid integration-scoped secret succeeds, scrubs URL userinfo, query & fragment keys,
    #    and passes trust_env=False in call().
    good_integ = RestApiIntegration(
        config={
            "base_url": "https://user:supersecret@api.example.com/api?api_key=leak123&mode=ok#key=SecretFrag99&access_token=TokFrag88",
            "auth_secret": "integration_good_api_token",
            "http_get": lambda u, headers=None: {"ok": True, "status_code": 200},
        },
        secret_resolver=_vault_get,
        integration_id="good_api",
    )
    tc_ok = good_integ.test_connection()
    assert tc_ok["ok"] is True
    assert "supersecret" not in tc_ok["detail"]
    assert "user:" not in tc_ok["detail"]
    assert "leak123" not in tc_ok["detail"]
    assert "SecretFrag99" not in tc_ok["detail"]
    assert "TokFrag88" not in tc_ok["detail"]
    assert "mode=ok" in tc_ok["detail"]

    # RestApiIntegration itself blocks RFC 8215 NAT64 and daemon loopback control ports even with allow_internal=True.
    ssrf_hits: list[str] = []
    for ssrf_url in (
        "http://[64:ff9b:1::a9fe:a9fe]/latest/meta-data",
        "http://127.0.0.1:8787/secrets",
        "http://[::1]:8787/secrets",
        "http://localhost:8765/api",
    ):
        ssrf_integ = RestApiIntegration(
            config={
                "base_url": ssrf_url,
                "allow_internal": True,
                "auth_secret": "integration_good_api_token",
                "http_get": lambda u, headers=None: ssrf_hits.append(u) or {"ok": True, "status_code": 200},
            },
            secret_resolver=_vault_get,
        )
        assert ssrf_integ.test_connection()["ok"] is False, ssrf_url
        assert ssrf_integ.call("GET", "/x")["ok"] is False, ssrf_url
    assert ssrf_hits == []

    # Under NetworkGuard (IJ_TEST_NO_NETWORK=1), allow_internal=True on a LAN hostname
    # must NOT trigger a DNS lookup attempt.
    from tests._fakes.no_network import NetworkGuard

    scoped_mp = pytest.MonkeyPatch()
    guard = NetworkGuard()
    guard.install(scoped_mp)
    try:
        lan_integ = RestApiIntegration(
            config={
                "base_url": "http://mybox.internal/api",
                "allow_internal": True,
                "auth_secret": "integration_box_tok",
                "http_get": lambda u, headers=None: {"ok": True, "status_code": 200},
            },
            secret_resolver=_vault_get,
        )
        assert lan_integ.test_connection()["ok"] is True
        assert guard.attempts == []
    finally:
        scoped_mp.undo()

    seen_client_kw: dict = {}

    class _FakeResp:
        status_code = 200
        reason_phrase = "OK"
        headers = {"content-type": "application/json"}
        encoding = "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_bytes(self):
            yield b'{"ok":true}'

    class _FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, verb, url, **kw):
            return _FakeResp()

    def _spy_client(**kw):
        seen_client_kw.update(kw)
        return _FakeClient()

    monkeypatch.setattr(core_http, "client", _spy_client)
    call_ok = good_integ.call("GET", "/items")
    assert call_ok["ok"] is True
    assert seen_client_kw.get("trust_env") is False
    assert seen_client_kw.get("follow_redirects") is False
    assert "supersecret" not in call_ok["url"]
    assert "leak123" not in call_ok["url"]

    # 4. comm_integrations blocks Alibaba IMDS, RFC 8215 NAT64, and daemon loopback control ports.
    for blocked_url in (
        "http://100.100.100.200/latest/meta-data",
        "http://[64:ff9b:1::a9fe:a9fe]/latest/meta-data",
        "http://127.0.0.1:8787/api/secrets",
        "http://[::1]:8787/secrets",
        "http://localhost:8788/",
        "http://127.0.0.1:8765/",
    ):
        assert _integration_base_url_problem(blocked_url, allow_internal=True) == INTEGRATION_URL_BLOCKED, blocked_url

    # Positive controls: non-daemon loopback & LAN allowed with allow_internal=True.
    assert _integration_base_url_problem("http://127.0.0.1:19999/api", allow_internal=True) == ""
    assert _integration_base_url_problem("http://192.168.1.50:8080/api", allow_internal=True) == ""


# =========================================================================== #
# C19-B3: fleet/library.py:is_cloud_name() digest-pinned & whitespace bypass
# =========================================================================== #


def test_c19_b3_is_cloud_name_handles_digest_pins_and_whitespace():
    from iron_jarvis.fleet.library import is_cloud_name
    from iron_jarvis.fleet.upstreams import PLACE_CLOUD, PLACE_LOCAL, upstream_place
    from iron_jarvis.providers import egress

    cfg = SimpleNamespace(ollama_base_url="http://127.0.0.1:11434")
    cloud_models = (
        "gpt-oss:120b-cloud@sha256:0123456789abcdef0123456789abcdef",
        "deepseek-v3.1:cloud@sha256:deadbeef",
        "nomic-embed-text:cloud@sha256:abcd1234",
        "gpt-oss:120b-cloud ",
        "  deepseek-v3.1:cloud @sha256:cafe  ",
    )
    for m in cloud_models:
        assert is_cloud_name(m) is True, m
        assert egress.stays_on_this_network("ollama", None, cfg, m) is False, m
        assert upstream_place("ollama/" + m, "http://127.0.0.1:11434") == PLACE_CLOUD, m

    for local_m in (
        "llama3.2:latest@sha256:0123456789abcdef",
        "nomic-embed-text:latest",
        "my-cloud@sha256:deadbeef",
        "cloud:latest",
        "localhost:5000/my-cloud@sha256:deadbeef",
    ):
        assert is_cloud_name(local_m) is False, local_m
        assert egress.stays_on_this_network("ollama", None, cfg, local_m) is True, local_m
        assert upstream_place("ollama/" + local_m, "http://127.0.0.1:11434") == PLACE_LOCAL, local_m


# =========================================================================== #
# C19-B4: fleet/probes.py prod DNS rebinding + NAT64 + upstreams.read_routes
# =========================================================================== #


def test_c19_b4_fleet_probes_prod_dns_rebinding_nat64_and_upstreams_imds(monkeypatch):
    from iron_jarvis.fleet import probes, upstreams
    from iron_jarvis.fleet.models import FleetNode

    # 1. RFC 8215 NAT64 blocked in probes.
    assert probes._is_blocked_probe_host("64:ff9b:1::a9fe:a9fe", resolve_dns=False) is True
    assert probes._is_blocked_probe_host("64:ff9b:1::6464:64c8", resolve_dns=False) is True

    # 2. Production DNS-rebinding check runs when socket.getaddrinfo is real (module="socket").
    rebind_gai = _fake_gai(["169.254.169.254"])
    rebind_gai.__module__ = "socket"
    monkeypatch.setattr(socket, "getaddrinfo", rebind_gai)
    assert probes._probe_dns_guard_active() is False
    assert probes._probe_dns_is_custom_stub() is False
    assert probes._child_on_this_network("http://rebind.internal:8000") is False

    # 3. upstreams.read_routes refuses IMDS, NAT64, and DNS-rebound IMDS before sending auth headers.
    dialed: list[tuple[str, dict | None]] = []

    def _spy(url: str, *, headers=None, **kw):
        dialed.append((url, headers))
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "data": [
                    {
                        "model_name": "local-llm",
                        "litellm_params": {
                            "model": "ollama/llama3",
                            "api_base": "http://127.0.0.1:11434",
                        },
                    }
                ]
            },
        )

    for bad_url in (
        "http://169.254.169.254/latest",
        "http://[64:ff9b:1::a9fe:a9fe]/v1",
        "http://rebind.internal:4000",
    ):
        node = FleetNode(id="bad", base_url=bad_url, kind="litellm")
        got = upstreams.read_routes(node, get=_spy, headers={"Authorization": "Bearer GW_KEY_SECRET"})
        assert got == upstreams.UNREAD, bad_url
    assert dialed == []

    # Positive control: local loopback LiteLLM proxy still probed.
    ok_node = FleetNode(id="local-gw", base_url="http://127.0.0.1:4000", kind="litellm")
    res = upstreams.read_routes(ok_node, get=_spy, headers={"Authorization": "Bearer GW_KEY_SECRET"})
    assert isinstance(res, upstreams.RouteTable)
    assert len(dialed) == 1


# =========================================================================== #
# C19-B5: egress.private_host & integrations/tools metadata suffixes + NAT64
# =========================================================================== #


def test_c19_b5_egress_and_integrations_block_metadata_suffixes_and_imds_subnet():
    from iron_jarvis.integrations.tools import _url_stays_on_local_network
    from iron_jarvis.providers.egress import private_host

    blocked_both = (
        "http://metadata.internal/latest",
        "http://metadata.local/latest",
        "http://instance-data.local/latest",
        "http://169.254.169.254.local/latest",
        "http://foo.169.254.169.254.local/latest",
        "http://a.169.254.169.254.internal/latest",
        "http://foo.100.100.100.200.internal/latest",
        "http://169.254.169.250/latest",
        "http://169.254.169.251/latest",
        "http://[64:ff9b:1::a9fe:a9fe]/latest",
    )
    for u in blocked_both:
        assert private_host(u) is False, f"egress.private_host allowed {u}"
        assert _url_stays_on_local_network(u) is False, f"_url_stays_on_local_network allowed {u}"

    # Preserved legacy pins in egress.private_host (Option A):
    for ok_egress in (
        "http://169.254.3.4",
        "http://[fe80::1%25eth0]:8000",
        "http://llm.internal",
        "http://mybox.local",
        "http://mybox.ts.net/api",
        "http://100.64.1.2/api",
    ):
        assert private_host(ok_egress) is True, ok_egress

    # integrations/tools still rejects all link-local while keeping legitimate LAN suffixes & CGNAT.
    assert _url_stays_on_local_network("http://169.254.3.4/api") is False
    assert _url_stays_on_local_network("http://[fe80::1]/api") is False
    for ok_integ in (
        "http://mybox.internal/api",
        "http://mybox.ts.net/api",
        "http://100.64.1.2/api",
    ):
        assert _url_stays_on_local_network(ok_integ) is True, ok_integ


# =========================================================================== #
# C19-B6: Symlink & NTFS junction sweep guards across 5 document modules
# =========================================================================== #


def test_c19_b6_document_sweeps_refuse_symlinks_and_ntfs_junctions(tmp_path: Path, monkeypatch):
    from iron_jarvis.documents import doc_links, excel_live, legacy, office_live, versions

    old_ts = time.time() - 40 * 86400

    # 1. office_live.sweep: junction at copies -> victim_office
    victim_office = tmp_path / "victim_office"
    (victim_office / "user_project").mkdir(parents=True)
    canary_office = victim_office / "user_project" / "taxes.pdf"
    canary_office.write_text("do not delete", encoding="utf-8")
    os.utime(victim_office / "user_project", (old_ts, old_ts))
    os.utime(canary_office, (old_ts, old_ts))

    home1 = tmp_path / "home_office"
    (home1 / office_live.DIRNAME).mkdir(parents=True)
    _make_dir_link(home1 / office_live.DIRNAME / "copies", victim_office)
    # Also create a real aged undo file to verify normal cleanup still runs.
    (home1 / office_live.DIRNAME / "undo").mkdir(parents=True)
    real_old = home1 / office_live.DIRNAME / "undo" / "old.jsonl"
    real_old.write_text("{}", encoding="utf-8")
    os.utime(real_old, (old_ts, old_ts))

    office_live.sweep(home1)
    assert canary_office.exists()
    assert not real_old.exists()

    # 2. excel_live.sweep: junction at snap -> victim_excel
    victim_excel = tmp_path / "victim_excel"
    (victim_excel / "client_wb").mkdir(parents=True)
    canary_excel = victim_excel / "client_wb" / "q4.xlsx"
    canary_excel.write_text("keep", encoding="utf-8")
    os.utime(victim_excel / "client_wb", (old_ts, old_ts))
    os.utime(canary_excel, (old_ts, old_ts))

    home2 = tmp_path / "home_excel"
    (home2 / excel_live.DIRNAME).mkdir(parents=True)
    _make_dir_link(home2 / excel_live.DIRNAME / "snap", victim_excel)
    excel_live.sweep(home2)
    assert canary_excel.exists()

    # 3. legacy._sweep: junction as base AND nested junction entry read-evil
    victim_legacy = tmp_path / "victim_legacy"
    (victim_legacy / "read-client-files").mkdir(parents=True)
    canary_leg_pdf = victim_legacy / "read-client-files" / "contract.pdf"
    canary_leg_docx = victim_legacy / "memo.docx"
    canary_leg_pdf.write_text("keep", encoding="utf-8")
    canary_leg_docx.write_text("keep", encoding="utf-8")
    os.utime(victim_legacy / "read-client-files", (old_ts, old_ts))

    leg_link = tmp_path / "legacy_base_link"
    _make_dir_link(leg_link, victim_legacy)
    legacy._sweep(leg_link, now=time.time())
    assert canary_leg_pdf.exists()
    assert canary_leg_docx.exists()

    future_now = time.time() + max(legacy._STALE_WORK_S, doc_links.STALE_COPY_SECONDS) + 3600

    real_leg_base = tmp_path / "legacy_real_base"
    real_leg_base.mkdir()
    _make_dir_link(real_leg_base / "read-escaped", victim_legacy)
    os.utime(victim_legacy, (old_ts, old_ts))
    stale_real = real_leg_base / "read-stale"
    stale_real.mkdir()
    (stale_real / "tmp.txt").write_text("x", encoding="utf-8")
    os.utime(stale_real, (old_ts, old_ts))
    legacy._sweep(real_leg_base, now=future_now)
    assert canary_leg_pdf.exists()
    assert not stale_real.exists()

    # 4. doc_links._sweep_copies: junction entry ij-links-evil inside copy root
    #    (future_now guarantees unpatched code would not skip it on mtime).
    fake_copy_root = tmp_path / "dl_copy_root"
    fake_copy_root.mkdir()
    victim_dl = tmp_path / "victim_dl"
    victim_dl.mkdir()
    canary_dl = victim_dl / "important.txt"
    canary_dl.write_text("keep", encoding="utf-8")
    os.utime(victim_dl, (old_ts, old_ts))
    os.utime(canary_dl, (old_ts, old_ts))
    _make_dir_link(fake_copy_root / f"{doc_links.COPY_PREFIX}evil", victim_dl)
    real_stale_copy = fake_copy_root / f"{doc_links.COPY_PREFIX}real"
    real_stale_copy.mkdir()
    (real_stale_copy / "c.txt").write_text("x", encoding="utf-8")
    os.utime(real_stale_copy, (old_ts, old_ts))

    monkeypatch.setattr(doc_links, "_copy_root", lambda: str(fake_copy_root))
    monkeypatch.setattr(doc_links, "_last_sweep", [0.0])
    removed = doc_links._sweep_copies(now=future_now)
    assert canary_dl.exists()
    assert not real_stale_copy.exists()
    assert removed == 1

    # 5. versions.sweep: refuses junction folder, junction parent of copy_path,
    #    and out-of-home copy_path (while still cleaning real empty dir & aged copy).
    from datetime import datetime, timedelta, timezone

    eng = make_engine(tmp_path / "ver_c19.db")
    init_db(eng)
    victim_ver = tmp_path / "victim_ver_empty"
    victim_ver.mkdir()
    victim_ver_files = tmp_path / "victim_ver_files"
    victim_ver_files.mkdir()
    junc_victim_file = victim_ver_files / "taxes_2025.pdf"
    junc_victim_file.write_text("do not unlink", encoding="utf-8")
    direct_victim_file = victim_ver_files / "direct_outside.pdf"
    direct_victim_file.write_text("do not unlink either", encoding="utf-8")

    home_ver = tmp_path / "home_ver"
    (home_ver / versions.DIRNAME).mkdir(parents=True)
    _make_dir_link(home_ver / versions.DIRNAME / "escaped", victim_ver)
    junc_parent = home_ver / versions.DIRNAME / "doc_hash_junc"
    _make_dir_link(junc_parent, victim_ver_files)
    real_empty = home_ver / versions.DIRNAME / "real_empty"
    real_empty.mkdir()

    real_k1 = home_ver / versions.DIRNAME / "k1"
    real_k1.mkdir(parents=True)
    real_aged_copy = real_k1 / "0.pdf"
    real_aged_copy.write_text("aged real copy", encoding="utf-8")

    old_dt = datetime.now(timezone.utc) - timedelta(days=versions.KEEP_DAYS + 10)
    with session_scope(eng) as s:
        s.add(versions.DocVersion(
            id="v_old_real", path_key="k1", path="a.pdf", n=0, sha256="0" * 64,
            copy_path=str(real_aged_copy), created_at=old_dt,
        ))
        s.add(versions.DocVersion(
            id="v_old_junc", path_key="k1", path="a.pdf", n=1, sha256="a" * 64,
            copy_path=str(junc_parent / "taxes_2025.pdf"), created_at=old_dt,
        ))
        s.add(versions.DocVersion(
            id="v_old_out", path_key="k1", path="a.pdf", n=2, sha256="b" * 64,
            copy_path=str(direct_victim_file), created_at=old_dt,
        ))
        s.add(versions.DocVersion(
            id="v_newest", path_key="k1", path="a.pdf", n=3, sha256="c" * 64,
            copy_path=str(real_k1 / "3.pdf"),
        ))
        s.commit()

    versions.sweep(eng, home_ver)
    assert victim_ver.exists()
    assert junc_victim_file.exists()
    assert direct_victim_file.exists()
    assert not real_aged_copy.exists()
    assert not real_empty.exists()


# =========================================================================== #
# C19-B7: excel_live file:// URI confinement + _xlfn./_xlws. INDIRECT
# =========================================================================== #


def test_c19_b7_excel_live_file_uri_confinement_and_xlfn_indirect(tmp_path: Path):
    from iron_jarvis.core import fs_policy
    from iron_jarvis.documents import excel_live

    allowed = tmp_path / "allowed"
    private = tmp_path / "private"
    allowed.mkdir()
    private.mkdir()
    ok_book = allowed / "ok.xlsx"
    sec_book = private / "payroll.xlsx"
    ok_book.write_bytes(b"")
    sec_book.write_bytes(b"")

    allowed_pct = tmp_path / "dir%20with%20pct"
    allowed_pct.mkdir()
    pct_book = allowed_pct / "tax%202026.xlsx"
    pct_book.write_bytes(b"")
    tok = fs_policy.confine_reads([allowed, allowed_pct])
    try:
        assert excel_live._read_refusal(str(sec_book)) != ""
        assert excel_live._read_refusal(sec_book.as_uri()) != ""
        # Single-slash and no-slash file: forms are also confined (never bypassed).
        assert excel_live._read_refusal(sec_book.as_uri().replace("file:///", "file:/", 1)) != ""
        assert excel_live._read_refusal(f"file:{sec_book}") != ""
        assert excel_live._read_refusal("ftp://evil.example/payroll.xlsx") != ""
        assert excel_live._read_refusal("ftp:evil.example/payroll.xlsx") != ""
        assert excel_live._read_refusal(r"\\attacker.example\share\payroll.xlsx") != ""
        assert excel_live._read_refusal(ok_book.as_uri()) == ""
        # Single unquote preserves literal "%20" in folder & filename (would fail if double-unquoted).
        assert excel_live._read_refusal(pct_book.as_uri()) == ""
        assert excel_live._read_refusal("https://d.docs.live.net/x/Budget.xlsx") == ""
        assert excel_live._read_refusal("Book1") == ""
    finally:
        fs_policy.release_reads(tok)

    for fml in (
        '=INDIRECT("A1")',
        '=_xlfn.INDIRECT("A1")',
        '=_xlws.INDIRECT("A1")',
        '=_xleta.INDIRECT("A1")',
        '=_xlfn._xlws.INDIRECT("A1")',
    ):
        assert excel_live.uses_indirect(fml) is True, fml
    assert excel_live.uses_indirect('="_xlfn.INDIRECT(A1)"') is False
    assert excel_live.uses_indirect("=SUM(A1:A10)") is False


# =========================================================================== #
# C19-B8: ltm/ssh.py Alibaba IMDS mapped IPv6, NAT64, and DNS rebinding
# =========================================================================== #


def test_c19_b8_ssh_blocks_alibaba_imds_mapped_nat64_and_dns_rebind():
    from iron_jarvis.ltm.ssh import validate_ssh_source

    for bad_host in (
        "::ffff:100.100.100.200",
        "64:ff9b::100.100.100.200",
        "64:ff9b:1::a9fe:a9fe",
        "64:ff9b:1::6464:64c8",
    ):
        with pytest.raises(ValueError):
            validate_ssh_source(bad_host, 22, "/notes", resolve_dns=False)

    with pytest.raises(ValueError):
        validate_ssh_source(
            "imds-rebind.example",
            22,
            "/notes",
            resolve_dns=True,
            resolver=lambda _h: ["100.100.100.200"],
        )

    # Positive control: Tailscale CGNAT host still allowed.
    got = validate_ssh_source("100.64.0.10", 22, "/notes", resolve_dns=False)
    assert got[:3] == ("100.64.0.10", 22, "/notes")


# =========================================================================== #
# C19-B9: detections/redact.py encrypted PEM, AQ./ya29., userinfo-only URLs
# =========================================================================== #


def test_c19_b9_redact_mask_encrypted_pem_google_tokens_and_userinfo_urls():
    from iron_jarvis.detections.redact import mask

    # Assemble synthetic secrets from pieces (no secret-shaped literals).
    body_marker = "Synthetic" + "Encrypted" + "KeyBody"
    enc_pem = (
        "-----BEGIN " + "RSA PRIVATE KEY-----\n"
        "Proc-Type: 4,ENCRYPTED\n"
        "DEK-Info: AES-128-CBC,00112233445566778899AABBCCDDEEFF\n\n"
        + body_marker + "AAAA1111BBBB2222\n"
        "-----END " + "RSA PRIVATE KEY-----"
    )
    masked_pem = mask(enc_pem)
    assert body_marker not in masked_pem
    assert "DEK-Info" not in masked_pem
    assert masked_pem == "-----BEGIN RSA PRIVATE KEY-----***-----END RSA PRIVATE KEY-----"
    assert mask(masked_pem) == masked_pem

    # Escaped JSON-style encrypted PEM and space-in-header encrypted PEM.
    esc_pem = enc_pem.replace("\n", "\\n")
    masked_esc = mask(esc_pem)
    assert body_marker not in masked_esc
    assert mask(masked_esc) == masked_esc

    spaced_hdr_pem = (
        "-----BEGIN " + "RSA PRIVATE KEY-----\n"
        "Proc-Type: 4, ENCRYPTED\n"
        "DEK-Info: AES-128-CBC, 00112233445566778899AABBCCDDEEFF\n\n"
        + body_marker + "998877\n"
        "-----END " + "RSA PRIVATE KEY-----"
    )
    masked_spaced = mask(spaced_hdr_pem)
    assert body_marker not in masked_spaced
    assert "DEK-Info" not in masked_spaced
    assert mask(masked_spaced) == masked_spaced

    # Google AI Studio AQ. key and OAuth ya29. token.
    aq_tail = "Ab8RN6" + "FakeSynthetic" + "0123456789xyz"
    aq_key = "AQ" + "." + aq_tail
    out_aq = mask(f"key is {aq_key} done")
    assert out_aq == "key is AQ.*** done"
    assert aq_tail not in out_aq
    assert mask(out_aq) == out_aq

    ya_tail = "a0AfH6" + ".FakeOAuth" + "Token0123456789"
    ya_tok = "ya29" + "." + ya_tail
    out_ya = mask(f"token is {ya_tok}.")
    assert out_ya == "token is ya29.***."
    assert "FakeOAuth" not in out_ya
    assert mask(out_ya) == out_ya

    # Userinfo-only AND empty-password URL credentials.
    out_u = mask("https://super_secret_token_998877@api.example.com/v1/data")
    assert out_u == "https://***@api.example.com/v1/data"
    assert "super_secret_token_998877" not in out_u
    assert mask(out_u) == out_u

    out_empty_pw = mask("https://super_secret_token:@api.example.com/v1")
    assert out_empty_pw == "https://***:@api.example.com/v1"
    assert "super_secret_token" not in out_empty_pw
    assert mask(out_empty_pw) == out_empty_pw

    # Preserved behavior: user:pass URLs, plain emails, query emails, and comma/quote/semicolon neighbors.
    assert mask("https://me:hunter2@example.com/x") == "https://me:***@example.com/x"
    assert mask("contact alice@example.com") == "contact alice@example.com"
    assert mask("https://example.com/?email=alice@example.com") == "https://example.com/?email=alice@example.com"
    for benign_sep in (
        "url=https://example.com,email=alice@example.com",
        "'https://example.com','alice@example.com'",
        "https://example.com;contact=alice@example.com",
    ):
        assert mask(benign_sep) == benign_sep, benign_sep

    # Linear O(N) scaling check on adversarial repeated input (4x length -> <9x time).
    unit = "a.b-c+://nopass"
    small = unit * (2000 // len(unit)) + "@x"
    big = unit * (8000 // len(unit)) + "@x"
    mask(small)
    t0 = time.perf_counter()
    for _ in range(5):
        mask(small)
    t_small = (time.perf_counter() - t0) / 5
    t1 = time.perf_counter()
    for _ in range(5):
        mask(big)
    t_big = (time.perf_counter() - t1) / 5
    assert (t_big / max(t_small, 1e-7)) < 9.0


# =========================================================================== #
# C19-B10: EmailChannel.poll() password scrub + compose UNC pre-check
# =========================================================================== #


def test_c19_b10_email_poll_scrubs_password_and_compose_blocks_unc(monkeypatch):
    import imaplib
    from iron_jarvis.comm import channels, compose

    pwd = "MyMailbox" + "Password!99"

    class _FakeIMAP:
        def login(self, user, pw):
            raise imaplib.IMAP4.error(f"b'LOGIN failed for {user} with password {pw}'")

        def logout(self):
            pass

    monkeypatch.setattr(channels, "_imap_connect", lambda host, port: _FakeIMAP())
    monkeypatch.setattr(channels, "validate_mail_host_port", lambda h, p, **kw: (h, int(p)))

    ch = channels.EmailChannel(
        config={
            "imap_host": "imap.example.com",
            "username": "alice@example.com",
            "password_secret": "email_pw",
        },
        secret_resolver=lambda name: pwd if name == "email_pw" else None,
    )
    with pytest.raises(channels.ChannelAuthError) as exc_info:
        ch.poll(offset=0)
    assert pwd not in str(exc_info.value)

    # UNC & NT device paths refused BEFORE disk/SMB access.
    def _boom_is_file(self):
        raise AssertionError("Path.is_file must not be called on UNC path")

    monkeypatch.setattr(Path, "is_file", _boom_is_file)
    for bad_path in (
        r"\\attacker.example\share\invoice.pdf",
        "//attacker.example/share/invoice.pdf",
        r"\??\UNC\attacker.example\share\invoice.pdf",
    ):
        with pytest.raises(compose.ComposeError):
            compose.check_attachments([bad_path])


# =========================================================================== #
# C19-B11: ltm/base.py .trash link escape + NT device UNC paths
# =========================================================================== #


def test_c19_b11_ltm_base_trash_link_escape_and_nt_device_unc(tmp_path: Path):
    from iron_jarvis.ltm.base import LTMWriteRefused, MarkdownDirConnector, _refuse_network_path

    vault = tmp_path / "vault"
    outside = tmp_path / "outside"
    vault.mkdir()
    outside.mkdir()
    note = vault / "secret_note.md"
    note.write_text("# Private\nhello", encoding="utf-8")
    _make_dir_link(vault / ".trash", outside)

    conn = MarkdownDirConnector(vault)
    with pytest.raises(LTMWriteRefused):
        conn.change("archive", str(note))
    assert not (outside / "secret_note.md").exists()
    assert note.exists()

    for bad in (
        r"\??\UNC\attacker.example\share\vault",
        "/??/UNC/attacker.example/share/vault",
        r"\\attacker.example\share\vault",
    ):
        with pytest.raises(LTMWriteRefused):
            _refuse_network_path("test", bad)


# =========================================================================== #
# C19-B12: GoogleAdapter model injection, probe_google_key scrub, non-JSON 200
# =========================================================================== #


async def test_c19_b12_google_model_injection_probe_key_redaction_and_non_json_200():
    from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
    from iron_jarvis.providers.adapters.google import GoogleAdapter
    from iron_jarvis.providers.adapters.ollama import OllamaAdapter
    from iron_jarvis.providers.google_key import probe_google_key

    # 1. GoogleAdapter rejects path/query/fragment injection in model ID.
    dialed: list[str] = []

    class _SpyAsyncHttp:
        async def post(self, url, **kw):
            dialed.append(url)
            return SimpleNamespace(status_code=200, text="", json=lambda: {})

    for bad_model in (
        "../../v1/files?alt=media#",
        "gemini-2.5-flash?key=evil",
        "gemini-2.5-flash#frag",
        "a/b",
        ".",
        "..",
        "gemini 2.5",
    ):
        ga = GoogleAdapter(api_key="SYN_KEY", model=bad_model, http=_SpyAsyncHttp())
        with pytest.raises(ProviderError) as e1:
            ga._url()
        assert e1.value.status_code == 400 and e1.value.transient is False
        with pytest.raises(ProviderError) as e2:
            ga._stream_url()
        assert e2.value.status_code == 400 and e2.value.transient is False
        with pytest.raises(ProviderError):
            await ga.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert dialed == []

    # Single models/ prefix normalized cleanly.
    ok_ga = GoogleAdapter(api_key="SYN_KEY", model="models/gemini-2.5-flash")
    assert ok_ga._url().endswith("/models/gemini-2.5-flash:generateContent")

    # 2. probe_google_key scrubs echoed key from error body.
    syn_gk = "AQ" + "." + "SyntheticKeyBody0123456789ABCDEF"
    ok, detail = probe_google_key(
        syn_gk,
        get=lambda *a, **kw: SimpleNamespace(
            status_code=502, text=f"Upstream rejected key {syn_gk} at proxy"
        ),
    )
    assert ok is False
    assert syn_gk not in detail
    assert "SyntheticKeyBody" not in detail

    # 3. Non-JSON HTTP 200 raises ProviderError(status_code=502, transient=True), not ValueError.
    class _Html200Resp:
        status_code = 200
        text = "<html>502 proxy error</html>"
        headers = {}

        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    class _HtmlHttp:
        async def post(self, url, **kw):
            return _Html200Resp()

    ga_html = GoogleAdapter(api_key="SYN_KEY", model="gemini-2.5-flash", http=_HtmlHttp())
    with pytest.raises(ProviderError) as g_err:
        await ga_html.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert g_err.value.status_code == 502 and g_err.value.transient is True

    ol_html = OllamaAdapter(model="llama3.2", base_url="http://127.0.0.1:11434", http=_HtmlHttp())
    with pytest.raises(ProviderError) as o_err:
        await ol_html.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    assert o_err.value.status_code == 502 and o_err.value.transient is True


# =========================================================================== #
# C19-B13: recording NaN/Inf, LiteLLM routing, exc scrub, off-loop boot
# =========================================================================== #


async def test_c19_b13_recording_nan_litellm_routing_exc_scrub_and_offloop_boot(tmp_path: Path, monkeypatch):
    from iron_jarvis.documents import recording as R
    from iron_jarvis.documents import recording_jobs as RJ
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.fleet.upstreams import PLACE_CLOUD, PLACE_LOCAL, RouteTable, Upstream

    # 1. NaN / Inf timestamps dropped cleanly and stamp() never crashes.
    lines = R.clean_lines(
        [
            {"start": float("nan"), "end": 5.0, "text": "bad nan"},
            {"start": float("inf"), "end": 5.0, "text": "bad inf"},
            {"start": 5.0, "end": 8.0, "text": "good line"},
        ],
        limit=60.0,
    )
    assert len(lines) == 1 and lines[0].start == 5.0
    assert R.stamp(float("nan")) == "00:00"
    assert R.stamp(float("inf")) == "00:00"

    # 2. _on_this_network fails closed on LiteLLM proxy without proven local route & cloud tags.
    assert R._on_this_network("LiteLLM", "http://127.0.0.1:4000") is False
    assert R._on_this_network("stt", "http://127.0.0.1:11434", model="whisper:cloud@sha256:abcd") is False

    node = FleetNode(id="gw1", base_url="http://127.0.0.1:4000", kind="litellm")
    cloud_tbl = RouteTable(entries=(Upstream(alias="whisper-1", model="openai/whisper-1", place=PLACE_CLOUD),))
    local_tbl = RouteTable(entries=(Upstream(alias="whisper-local", model="local/whisper", place=PLACE_LOCAL),))
    fleet_cloud = SimpleNamespace(nodes=lambda: [node], routes_for=lambda _id: cloud_tbl)
    fleet_local = SimpleNamespace(nodes=lambda: [node], routes_for=lambda _id: local_tbl)

    assert R._on_this_network("stt", "http://127.0.0.1:4000", model="whisper-1", fleet=fleet_cloud) is False
    assert R._on_this_network("stt", "http://127.0.0.1:4000", model="whisper-local", fleet=fleet_local) is True
    assert R._on_this_network("stt", "http://192.168.1.20:9000") is True

    # 3. _ask_notes_model & _run scrub credentials from exceptions.
    class _LeakyRouter:
        manager = None

        async def complete(self, **kw):
            raise RuntimeError("connect failed to https://admin:SecretRecPass99@127.0.0.1:11434/v1")

    with pytest.raises(RJ.NotesError) as ne:
        await RJ._ask_notes_model(
            _LeakyRouter(),
            {"provider": "ollama", "model": "llama3", "name": "Ollama"},
            "notes",
            local_only=False,
        )
    assert "SecretRecPass99" not in str(ne.value)

    env = RJ.Env(engine=None, event_bus=None, config=SimpleNamespace(home=tmp_path))
    st = {
        "id": R.new_recording_id(),
        "status": RJ.STATUS_HEARING,
        "source_name": "meeting.wav",
        "source": str(tmp_path / "meeting.wav"),
    }
    job = RJ.Job(state=st, env=env)

    async def _boom_hear(_job):
        raise RuntimeError("GET https://tok_rec_secret@127.0.0.1:9000/stt failed")

    monkeypatch.setattr(RJ, "_hear", _boom_hear)
    await RJ._run(job)
    assert "tok_rec_secret" not in str(job.state.get("error", ""))

    # 4. reconcile_at_boot runs Path.is_file() OFF the asyncio event loop thread.
    loop_tid = threading.get_ident()
    is_file_tids: list[int] = []
    real_is_file = Path.is_file

    def _spy_is_file(self: Path) -> bool:
        if self.name == "boot_check.wav":
            is_file_tids.append(threading.get_ident())
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", _spy_is_file)
    jobs_root = RJ.jobs_dir(tmp_path)
    jobs_root.mkdir(parents=True, exist_ok=True)
    rid = R.new_recording_id()
    (jobs_root / f"{rid}.json").write_text(
        json.dumps(
            {
                "id": rid,
                "status": RJ.STATUS_HEARING,
                "attempts": 1,
                "source": str(tmp_path / "boot_check.wav"),
                "source_name": "boot_check.wav",
            }
        ),
        encoding="utf-8",
    )
    async def _noop_end(_job, **kw):
        return False

    monkeypatch.setattr(RJ, "_end_not_again", _noop_end)
    await RJ.reconcile_at_boot(env)
    assert is_file_tids, "Path.is_file should have been checked"
    assert all(tid != loop_tid for tid in is_file_tids)


# =========================================================================== #
# C19-B14: documents routes + RTF ASCII redaction + XLSX ZIP-bomb guard
# =========================================================================== #


def test_c19_b14_documents_routes_and_redact_rtf_xlsx_zipbomb(tmp_path: Path, monkeypatch):
    from iron_jarvis.core import procs
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes import documents as doc_routes
    from iron_jarvis.documents import redact as doc_redact

    app_home = tmp_path / "app_home"
    app_home.mkdir()
    app = create_app(str(app_home))
    try:
        client = TestClient(app)
        cfg = app.state.platform.config

        # 1. POST /documents/workfolder rejects root chat_files_dir itself.
        cfg.chat_files_dir.mkdir(parents=True, exist_ok=True)
        r_root = client.post("/documents/workfolder", json={"into": str(cfg.chat_files_dir), "files": []})
        assert r_root.status_code == 400

        # Strict child folder inside chat_files_dir succeeds.
        child_dir = cfg.chat_files_dir / "2026-12-29-chat"
        child_dir.mkdir(parents=True, exist_ok=True)
        r_child = client.post("/documents/workfolder", json={"into": str(child_dir), "files": []})
        assert r_child.status_code == 200

        # 2. POST /documents/batch rejects relative workspace_dir="." (400) and protected path (403).
        src_dir = tmp_path / "docs_src"
        src_dir.mkdir()
        (src_dir / "a.txt").write_text("hello", encoding="utf-8")
        r_rel = client.post(
            "/documents/batch",
            json={"folder": str(src_dir), "workspace_dir": "."},
        )
        assert r_rel.status_code == 400, r_rel.text
        secrets_dir = cfg.home / "secrets"
        secrets_dir.mkdir(parents=True, exist_ok=True)
        r_prot = client.post(
            "/documents/batch",
            json={"folder": str(src_dir), "workspace_dir": str(secrets_dir)},
        )
        assert r_prot.status_code == 403, r_prot.text

        # 3. GET /documents/read and /documents/siblings reject UNC BEFORE fs_read_ok.
        unc = r"\\attacker.example\share\secret.txt"
        r_read = client.get("/documents/read", params={"path": unc})
        assert r_read.status_code == 403
        r_sib = client.get("/documents/siblings", params={"path": unc})
        assert r_sib.status_code == 403

        # 4. _open_native uses core.procs.spawn on non-Windows (no raw subprocess.Popen).
        spawned: list[tuple] = []

        class _DummyProc:
            def wait(self, timeout=None):
                return 0

        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setattr(
            procs,
            "spawn",
            lambda argv, **kw: spawned.append((list(argv), kw)) or _DummyProc(),
        )
        monkeypatch.setattr(procs, "release", lambda p: None)
        doc_routes._open_native("/tmp/report.pdf")
        assert spawned and spawned[0][0] == ["xdg-open", "/tmp/report.pdf"]
        assert spawned[0][1].get("outlives_daemon") is True
    finally:
        app.state.platform.engine.dispose()

    # 5. RTF redaction stays pure 7-bit ASCII (no raw UTF-8 █ bytes).
    rtf_src = tmp_path / "client.rtf"
    rtf_dst = tmp_path / "client_redacted.rtf"
    rtf_src.write_bytes(rb"{\rtf1\ansi Contact alice@example.com or 123-45-6789 \par}")
    counts, _note = doc_redact.redact_file(rtf_src, rtf_dst, style="black")
    assert counts
    out_bytes = rtf_dst.read_bytes()
    assert out_bytes.isascii(), f"non-ASCII bytes written into RTF: {out_bytes!r}"
    assert b"alice@example.com" not in out_bytes
    assert b"123-45-6789" not in out_bytes
    assert b"[REDACTED]" in out_bytes

    # 6. XLSX ZIP-bomb refused BEFORE openpyxl.load_workbook decompresses it.
    import openpyxl

    bomb_xlsx = tmp_path / "bomb.xlsx"
    wb = openpyxl.Workbook()
    wb.active["A1"] = "alice@example.com"
    wb.save(str(bomb_xlsx))
    # Append a highly compressible 12 MB XML member (~12 KB compressed -> ~1000x ratio).
    with zipfile.ZipFile(str(bomb_xlsx), "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/customXml/bomb.xml", "<r>" + ("A" * (12 * 1024 * 1024)) + "</r>")

    bomb_dst = tmp_path / "bomb_out.xlsx"
    with pytest.raises(ValueError, match="decompression limits"):
        doc_redact.redact_file(bomb_xlsx, bomb_dst)
    assert not bomb_dst.exists()

    # Positive control: normal XLSX redacts cleanly.
    ok_xlsx = tmp_path / "normal.xlsx"
    ok_dst = tmp_path / "normal_out.xlsx"
    wb2 = openpyxl.Workbook()
    wb2.active["A1"] = "Contact alice@example.com"
    wb2.save(str(ok_xlsx))
    ok_counts, _ = doc_redact.redact_file(ok_xlsx, ok_dst)
    assert ok_counts and ok_dst.is_file()


# =========================================================================== #
# C19-B15: OllamaEmbedder scrub & core.http, off-loop SQLite, voice_note cap
# =========================================================================== #


async def test_c19_b15_ollama_embedder_offloop_sqlite_and_voice_note_size_cap(tmp_path: Path, monkeypatch):
    from iron_jarvis.comm import voice_note
    from iron_jarvis.core import http as core_http
    from iron_jarvis.daemon.routes import memory_review
    from iron_jarvis.integrations.tools import IntegrationListTool
    from iron_jarvis.memory.embeddings import EmbedderError, OllamaEmbedder
    from iron_jarvis.tools.base import ToolContext

    # 1. OllamaEmbedder scrubs URL creds on transport error and uses core.http.client.
    client_kw: dict = {}

    class _FailingClient:
        def post(self, url, **kw):
            raise RuntimeError(f"Failed to connect to {url}")

    def _spy_http_client(**kw):
        client_kw.update(kw)
        return _FailingClient()

    monkeypatch.setattr(core_http, "client", _spy_http_client)
    emb = OllamaEmbedder(
        base_url="http://admin:SuperSecretOllamaPass99@127.0.0.1:11434",
        model="nomic-embed-text",
    )
    with pytest.raises(EmbedderError) as err:
        emb.embed("hello")
    assert "SuperSecretOllamaPass99" not in str(err.value)
    assert client_kw.get("follow_redirects") is False
    assert client_kw.get("trust_env") is False

    emb_user_only = OllamaEmbedder(
        base_url="http://SecretUserOnly:@127.0.0.1:11434",
        model="nomic-embed-text",
    )
    with pytest.raises(EmbedderError) as err2:
        emb_user_only.embed("hello")
    assert "SecretUserOnly" not in str(err2.value)

    # 2. IntegrationListTool.execute() runs list_status() OFF the event loop thread.
    loop_tid = threading.get_ident()
    list_tids: list[int] = []

    class _FakeReg:
        def list_status(self):
            list_tids.append(threading.get_ident())
            return []

    tool = IntegrationListTool(_FakeReg(), lambda _k: None)  # type: ignore[arg-type]
    ctx = ToolContext(
        workspace=tmp_path,
        session_id="s1",
        agent_run_id="r1",
        config=None,
        event_bus=None,
        engine=None,
    )
    res = await tool.execute({}, ctx)
    assert res.ok is True
    assert list_tids and list_tids[0] != loop_tid

    # 3. memory_review.run_and_record() runs count_notes/count_proposals/record_run OFF event loop.
    mr_tids: dict[str, int] = {}

    class _FakeOrch:
        async def run_session(self, sid):
            return SimpleNamespace(status="completed", summary="ok")

    class _FakeSteward:
        def record_run(self, **kw):
            mr_tids["record_run"] = threading.get_ident()

    monkeypatch.setattr(
        memory_review,
        "count_notes",
        lambda _eng, _sid: mr_tids.setdefault("count_notes", threading.get_ident()) and 0,
    )
    monkeypatch.setattr(
        memory_review,
        "count_proposals",
        lambda _eng, _sid: mr_tids.setdefault("count_proposals", threading.get_ident()) and 0,
    )
    await memory_review.run_and_record(None, _FakeOrch(), _FakeSteward(), {}, "sess-1")
    assert set(mr_tids.keys()) == {"record_run", "count_notes", "count_proposals"}
    assert all(tid != loop_tid for tid in mr_tids.values())

    # 4. comm/voice_note._by_service() checks stat().st_size BEFORE read_bytes().
    big_audio = tmp_path / "huge.ogg"
    big_audio.write_bytes(b"\x00" * 4096)
    read_called: list[bool] = []
    real_read_bytes = Path.read_bytes

    def _spy_read_bytes(self: Path) -> bytes:
        if self == big_audio:
            read_called.append(True)
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _spy_read_bytes)
    fake_voice_routes = SimpleNamespace(_VOICE_MAX_BYTES=1024)
    heard = await voice_note._by_service(
        SimpleNamespace(),
        fake_voice_routes,
        str(big_audio),
        who="speech server",
        local_only=False,
        keep="Saved.",
        mime="audio/ogg",
    )
    assert heard.problem and "too large" in heard.problem.lower()
    assert read_called == []
