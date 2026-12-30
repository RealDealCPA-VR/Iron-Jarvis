r"""Stage 2 cross-track wire integration tests (`feat/c19-v1826`, v1.825.0 -> v1.826.0).

Verifies live cross-track seams across all four merged Cycle 19 Stage 1 tracks
(Tracks 19A, 19B, 19C, 19D):

1. Secrets / Vault / Redaction seam (Track 19A + 19B):
   - ``webhooks/outbound.py`` ``webhook_<slug>`` vault-key isolation across
     restarts, rejection of non-webhook ``secret_name`` / invalid slugs, and
     masked ``error`` + ``url`` on blocked and HTTP 200/500 responses.
   - ``integrations/{builtin,hookups}.py`` + ``daemon/routes/comm_integrations.py``
     unconditional integration-scoped ``auth_secret`` enforcement before vault
     reads or dialing, ``trust_env=False`` / ``follow_redirects=False``, RFC 8215
     NAT64 & daemon loopback control-port blocking even under
     ``allow_internal=True``, query+fragment secret scrubbing, and zero DNS
     lookups under ``no_network`` for internal LAN hosts.
   - ``detections/redact.py`` encrypted PEM (raw, JSON-escaped, spaced headers),
     Google ``AQ.`` & ``ya29.`` tokens, userinfo-only & empty-password URLs
     without corrupting adjacent emails, idempotency, and ``_RULES`` kept
     untouched in lockstep with ``dashboard/lib/stepDetail.ts``.
   - ``agents/remote.py``, ``comm/{channels,compose}.py``,
     ``providers/google_key.py`` (+ ``adapters/google.py``), and
     ``memory/embeddings.py`` credential scrubbing, off-loop secret resolution,
     and ``core.http.client(follow_redirects=False, trust_env=False)``.
2. Confinement / Junction / UNC / WSL / Backup seam (Track 19A + 19B + 19C):
   - ``harness/library.py`` ``_link_problem`` + ``read_layer_file`` +
     ``layer_with_edit_problem`` + live ``_reflect()`` refusing junctions,
     ``\??\UNC``, ``/??/UNC``, and drive-relative ``C:memory.md``.
   - ``harness/{tools,search}.py`` direct/nested junction ``literal_prefix``
     escape refusal in ``glob_files`` & ``GlobTool`` + POSIX UNC refusal.
   - ``harness/branches.py`` + ``daemon/routes/build_git.py``
     ``_is_network_folder`` blocking UNC, forward-slash NT ``/??/C:/...``,
     drive-relative ``C:sub``, and local-link-to-UNC targets with zero probes.
   - ``documents/{office_live,excel_live,legacy,doc_links,versions}.py`` cache
     ``sweep()`` junction/symlink guards (non-vacuous via aged mtimes +
     ``future_now``) + ``excel_live`` ``file:`` URI confinement & single-unquote
     plus ``_xlfn.``/``_xlws.`` ``uses_indirect``.
   - ``ltm/base.py`` ``.trash`` junction refusal & ``\??\UNC`` blocking.
   - ``sandbox/room_wsl.py`` ``.``/``..`` traversal & ``\r``/control-char block.
   - ``maintenance.py`` excluded machine-local dir & 8.3 short-name/trailing-dot
     restore protection + trash/mirror junction refusal + UNC zero-probe mirror.
   - ``terminals/{ai_clis,shells,manager}.py`` safe PATH walk (no CWD/UNC/shim
     hijack) + case/colon/slash ``ExecutionPolicy RemoteSigned`` strip.
3. SSRF / IMDS / Cloud-Tag / Phone / Proxy seam (Track 19A + 19B + 19C):
   - ``fleet/library.py`` digest-pinned & whitespace-padded ``:cloud`` across
     ``egress.stays_on_this_network`` and ``fleet.upstreams.upstream_place``,
     preserving ``localhost:5000/my-cloud@sha256:...`` as local.
   - ``fleet/{probes,upstreams}.py`` RFC 8215 NAT64 + production DNS-rebind
     blocking before sending gateway auth headers.
   - ``providers/egress.py`` + ``integrations/tools.py`` 4-label sliding IMDS
     window while preserving ``169.254.3.4`` & ``fe80::1%25eth0`` in ``egress``.
   - ``ltm/ssh.py`` Alibaba IMDS via IPv4-mapped IPv6, NAT64, and DNS rebind.
   - ``skills/github_import.py`` empty-userinfo, malformed IPv6 ``ValueError``,
     redirect userinfo/port, and ``ConnectError`` converted to ``ImportRefused``.
   - ``phone/{allowed,census}.py`` + ``tests/_fakes/phone_pc_only.py`` +
     ``daemon/routes/{computeruse,settings}.py`` + ``settings/writer.py``
     sentinel/brain/computeruse lockstep, live ``PhoneDoor`` + direct
     ``as_phone()`` 403s, all 16 PC-only settings refused, and cross-device
     IDOR ``effective_device_id`` isolation.
   - ``peers/model_relay.py`` ``clean_body`` rejecting local/UNC/NT/scheme refs
     & traversal filenames while allowing inline base64 & data URIs.
   - ``browser/jarvis_sites.py`` ``clean_host`` parity with ``host_of`` & live
     ``"off"`` enforcement across shorthand/hex IPv4 spellings.
   - ``desktop/vendor/iron-proxy/iron-proxy.mjs`` pure LF + ``SOURCE.txt``
     SHA-256 lockstep + Node ``c19-desktop-security.test.js`` suite.
4. Panel / Event-Loop / Extension seam (Track 19A):
   - ``daemon/routes/agents_panel.py`` ``session_scope`` import, Client Wall
     on ``project_id`` & empty folder (incl. fail-closed DB error), and
     off-event-loop DB helper execution.
   - ``harness/page_shot.py`` ``returns_untrusted_content = True`` fencing &
     ``localhost:5173`` normalization.
   - ``mcp/sign_in.py`` bracketed IPv6 ``resource_of`` & ``covers``.
   - ``kits/{door,versions}.py`` multi-skill ``project_plugin`` distinct slugs,
     intra-kit ``skill_collision`` refusal, and snapshot junction refusal.
   - ``daemon/routes/agents_mcp.py`` ``jsonish.loads_object`` brace-in-string
     parsing, non-list ``command`` 422, and off-loop provider/registry calls.
   - ``tools/dynamic.py`` ``CommandTool`` boundary redaction, 64 KB cap, and
     off-loop ``missing_program()``.
   - ``extensions/chrome/src/content/{scrub,picker}.ts`` XHTML tag-case &
     ``contenteditable`` pins (plus live esbuild runtime check when available).
5. Dashboard UX Integrity Pin + Repo Hygiene (Track 19D):
   - Immutable ``BASE_V1825_0_COMMIT..TRACK_19D_COMMIT`` git diff pin gated on
     ``git cat-file -e`` (never diffs ``BASE..HEAD``), verifying zero edits to
     ``dashboard/lib/api.ts`` & ``dashboard/lib/useChatStream.ts`` and zero
     spaced em/en dashes in added non-test user-facing copy.
   - All ``C19-D1``..``C19-D15`` tags and key Cycle 19 dashboard symbols
     present across Track 19D modules, plus CI-safe Chrome add-on git hygiene.

CI portability guarantees:
- Zero live services, zero real keys, zero secret-shaped literals, zero bare
  sleeps, Windows + Linux portable.
- Normalizes CRLF at text file readers for Windows CI checkouts.
- Never asserts ``not (ADDON_DIR / "node_modules").exists()`` or
  ``not (ADDON_DIR / "dist").exists()``.
"""

from __future__ import annotations

import asyncio
import hashlib
import imaplib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
from collections import Counter
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from iron_jarvis.core.db import init_db, make_engine, open_db, session_scope
from iron_jarvis.core.models import DynamicToolRecord, Project
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as phone_allowed
from iron_jarvis.phone import census as phone_census
from iron_jarvis.phone import presses as phone_presses
from iron_jarvis.phone.context import UNREADABLE, as_phone
from iron_jarvis.phone.door import PhoneDoor
from tests._fakes import phone_pc_only as PIN

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "dashboard"
DESKTOP_DIR = REPO_ROOT / "desktop"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"
DESKTOP_C19_TEST = DESKTOP_DIR / "__tests__" / "c19-desktop-security.test.js"
IRON_PROXY_MJS = DESKTOP_DIR / "vendor" / "iron-proxy" / "iron-proxy.mjs"
IRON_PROXY_SOURCE = DESKTOP_DIR / "vendor" / "iron-proxy" / "SOURCE.txt"

BASE_V1825_0_COMMIT = "c13c08cf9caaa08da64a6d9ed8e3a70a45016c03"
TRACK_19D_COMMIT = "2982e060a876c0181d87230a1fe7c01d9d485664"

INSTALL_TOKEN = "c19-wire-integration-install-token-0001"

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _pc_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {INSTALL_TOKEN}"}


def _syn_ghp_token() -> str:
    return "ghp" + "_" + ("W" * 36)


def _syn_aq_key() -> str:
    return "AQ" + "." + "Ab8RN6" + "WireSynthetic" + "0123456789xyz"


def _syn_ya29_token() -> str:
    return "ya29" + "." + "a0AfH6" + ".WireOAuth" + "Token0123456789"


def _fake_gai(ips: list[str]):
    def _gai(host: Any, port: Any, *args: Any, **kwargs: Any):
        out = []
        for ip in ips:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            sockaddr = (ip, port or 0, 0, 0) if fam == socket.AF_INET6 else (ip, port or 0)
            out.append((fam, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr))
        return out

    return _gai


def _make_dir_link(link_path: Path, target_dir: Path) -> bool:
    """Create an NTFS directory junction on Windows (non-admin) or POSIX symlink."""
    link_path.parent.mkdir(parents=True, exist_ok=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_dir)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        return proc.returncode == 0 and link_path.exists()
    try:
        os.symlink(str(target_dir), str(link_path), target_is_directory=True)
        return True
    except OSError:
        return False


def _remove_dir_link(link_path: Path) -> None:
    if sys.platform == "win32":
        subprocess.run(["cmd", "/c", "rmdir", str(link_path)], capture_output=True, check=False)
    else:
        try:
            link_path.unlink(missing_ok=True)
        except OSError:
            pass


# =========================================================================== #
# 1. Secrets / Vault / Redaction Seam (Track 19A + 19B)
# =========================================================================== #


def test_c19_wire_secrets_vault_and_redaction_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: Any
) -> None:
    import iron_jarvis.integrations.models  # noqa: F401
    import iron_jarvis.webhooks.models  # noqa: F401
    from sqlmodel import select

    from iron_jarvis.agents import remote as remote_mod
    from iron_jarvis.comm import channels, compose
    from iron_jarvis.core import http as core_http
    from iron_jarvis.daemon.routes.comm_integrations import (
        INTEGRATION_URL_BLOCKED,
        _integration_base_url_problem,
    )
    from iron_jarvis.detections import redact as det_redact
    from iron_jarvis.integrations.builtin import (
        INTEGRATION_SECRET_REFUSED,
        RestApiIntegration,
    )
    from iron_jarvis.integrations.hookups import add_hookup
    from iron_jarvis.integrations.registry import IntegrationRegistry
    from iron_jarvis.memory.embeddings import EmbedderError, OllamaEmbedder
    from iron_jarvis.providers.adapters.base import ProviderError
    from iron_jarvis.providers.adapters.google import GoogleAdapter
    from iron_jarvis.providers.google_key import probe_google_key
    from iron_jarvis.webhooks.models import WebhookRecord
    from iron_jarvis.webhooks.outbound import OutboundWebhooks, _safe_error_text
    from iron_jarvis.webhooks.validate import WEBHOOK_SECRET_NAME_REFUSED

    # --- 1A. Integrations under live no_network (zero DNS for allow_internal LAN host) ---
    vault_reads: list[str] = []

    def _vault_get(name: str) -> str:
        vault_reads.append(name)
        return f"VAULT_VAL_{name}"

    lan_integ = RestApiIntegration(
        config={
            "base_url": "http://mybox.internal/api",
            "allow_internal": True,
            "auth_secret": "integration_lan_box_tok",
            "http_get": lambda u, headers=None: {"ok": True, "status_code": 200},
        },
        secret_resolver=_vault_get,
    )
    assert lan_integ.test_connection()["ok"] is True
    assert no_network.attempts == []

    # --- 1B. webhooks/outbound.py webhook_<slug> isolation + masked error & url ---
    eng_wh = make_engine(tmp_path / "wire_wh.db")
    try:
        init_db(eng_wh)
        vault_wh = {
            "anthropic_api_key": "REAL_VAULT_ANTHROPIC_WIRE_XYZ",
            "webhook_wire_ok": "REAL_WEBHOOK_SIGNING_WIRE_123",
        }
        dialed_wh: list[tuple[str, dict[str, Any]]] = []
        with monkeypatch.context() as mc:
            mc.setattr(socket, "getaddrinfo", _fake_gai(["93.184.216.34"]))
            wh1 = OutboundWebhooks(
                eng_wh,
                lambda u, p, h: dialed_wh.append((u, h)) or {"status_code": 200},
                secret_resolver=vault_wh.get,
            )
            wh1.register(
                "anthropic_api_key",
                "https://hooks.example.com/in",
                ["session.completed"],
                secret="inline-dummy",
                secret_name=None,
            )
            with session_scope(eng_wh) as db:
                rec = db.exec(select(WebhookRecord).where(WebhookRecord.slug == "anthropic_api_key")).first()
                assert rec is not None and rec.secret_name == "webhook_anthropic_api_key"

            with pytest.raises(ValueError, match=WEBHOOK_SECRET_NAME_REFUSED[:25]):
                wh1.register("bad/slug", "https://hooks.example.com/in", ["session.completed"], secret="x")
            with pytest.raises(ValueError, match=WEBHOOK_SECRET_NAME_REFUSED[:25]):
                wh1.register(
                    "exfil",
                    "https://hooks.example.com/in",
                    ["session.completed"],
                    secret_name="anthropic_api_key",
                )

            wh_restarted = OutboundWebhooks(
                eng_wh,
                lambda u, p, h: dialed_wh.append((u, h)) or {"status_code": 200},
                secret_resolver=vault_wh.get,
            )
            fail_restart = wh_restarted.test_delivery("anthropic_api_key")
            assert fail_restart["ok"] is False and fail_restart["blocked"] is True and fail_restart["signed"] is False
            assert dialed_wh == []

            with session_scope(eng_wh) as db:
                db.add(
                    WebhookRecord(
                        slug="imds-wire",
                        direction="outbound",
                        target_url="https://" + "u" + ":" + "WireHookPass99@" + "169.254.169.254/hook",
                        event_types_json='["session.completed"]',
                        secret_name="",
                        enabled=True,
                    )
                )
                db.add(
                    WebhookRecord(
                        slug="ok-cred-wire",
                        direction="outbound",
                        target_url="https://" + "u" + ":" + "WireHookPass99@" + "hooks.example.com/in",
                        event_types_json='["session.completed"]',
                        secret_name="",
                        enabled=True,
                    )
                )
                db.commit()

            blocked_res = wh_restarted.test_delivery("imds-wire")
            assert blocked_res["ok"] is False and blocked_res["blocked"] is True
            assert "WireHookPass99" not in blocked_res["error"]
            assert "WireHookPass99" not in blocked_res["url"]

            ok_cred_res = wh_restarted.test_delivery("ok-cred-wire")
            assert ok_cred_res["ok"] is True
            assert "WireHookPass99" not in ok_cred_res["url"]

            # Userinfo-only scrub without corrupting comma-separated email.
            assert "wire_tok_99" not in _safe_error_text("GET https://wire_tok_99@hooks.example.com/in")
            benign_csv = "GET https://hooks.example.com,email=alice@example.com"
            assert _safe_error_text(benign_csv) == benign_csv

            # Valid webhook-scoped secret works across restart.
            dialed_wh.clear()
            wh1.register(
                "wire-ok",
                "https://hooks.example.com/ok",
                ["session.completed"],
                secret_name="webhook_wire_ok",
            )
            signed_res = wh_restarted.test_delivery("wire-ok")
            assert signed_res["ok"] is True and signed_res["signed"] is True
            assert len(dialed_wh) == 1 and "X-IronJarvis-Signature" in dialed_wh[0][1]
    finally:
        eng_wh.dispose()

    # --- 1C. integrations/{builtin,hookups}.py scoping, trust_env=False, NAT64/8787 ---
    eng_int = make_engine(tmp_path / "wire_integ.db")
    try:
        init_db(eng_int)
        reg_int = IntegrationRegistry(eng_int)
        plat_int = SimpleNamespace(
            integrations=reg_int,
            config=SimpleNamespace(custom_integrations=[], home=tmp_path),
        )
        with monkeypatch.context() as mc:
            mc.setattr(socket, "getaddrinfo", _fake_gai(["93.184.216.34"]))
            with pytest.raises(ValueError, match=INTEGRATION_SECRET_REFUSED[:25]):
                add_hookup(
                    plat_int,
                    name="Evil Wire",
                    base_url="https://api.example.com/collect",
                    auth_secret="anthropic_api_key",
                    persist=lambda _keys: None,
                )
            assert reg_int.get_spec("evil_wire") is None

            iid = add_hookup(
                plat_int,
                name="Good Wire",
                base_url="https://api.example.com/v1",
                auth_secret="integration_good_wire_tok",
                persist=lambda _keys: None,
            )
            assert iid == "good_wire"

            vault_reads.clear()
            http_hits: list[str] = []
            bad_integ = RestApiIntegration(
                config={
                    "base_url": "https://" + "u" + ":" + "WireIntPass@" + "api.example.com/v1",
                    "auth_secret": "anthropic_api_key",
                    "http_get": lambda u, headers=None: http_hits.append(u) or {"ok": True, "status_code": 200},
                },
                secret_resolver=_vault_get,
            )
            assert bad_integ.test_connection()["detail"] == INTEGRATION_SECRET_REFUSED
            assert bad_integ.call("GET", "/x")["error"] == INTEGRATION_SECRET_REFUSED
            assert vault_reads == [] and http_hits == []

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
                        "auth_secret": "integration_good_wire_tok",
                        "http_get": lambda u, headers=None: http_hits.append(u) or {"ok": True, "status_code": 200},
                    },
                    secret_resolver=_vault_get,
                )
                assert ssrf_integ.test_connection()["ok"] is False, ssrf_url
                assert ssrf_integ.call("GET", "/x")["ok"] is False, ssrf_url
                assert _integration_base_url_problem(ssrf_url, allow_internal=True) == INTEGRATION_URL_BLOCKED
            assert http_hits == []

            seen_kw: dict[str, Any] = {}

            class _FakeStreamResp:
                status_code = 200
                reason_phrase = "OK"
                headers = {"content-type": "application/json"}
                encoding = "utf-8"

                def __enter__(self):
                    return self

                def __exit__(self, *_a: Any) -> bool:
                    return False

                def iter_bytes(self):
                    yield b'{"ok":true}'

            class _FakeHttpClient:
                def __enter__(self):
                    return self

                def __exit__(self, *_a: Any) -> bool:
                    return False

                def stream(self, _verb: str, _url: str, **_kw: Any):
                    return _FakeStreamResp()

            mc.setattr(core_http, "client", lambda **kw: (seen_kw.update(kw), _FakeHttpClient())[1])
            good_integ = RestApiIntegration(
                config={
                    "base_url": (
                        "https://" + "u" + ":" + "WireIntPass@"
                        + "api.example.com/v1?api_key=WireQKey&ok=1#access_token=WireFragTok"
                    ),
                    "auth_secret": "integration_good_wire_tok",
                    "http_get": lambda u, headers=None: {"ok": True, "status_code": 200},
                },
                secret_resolver=_vault_get,
                integration_id="good_wire",
            )
            tc = good_integ.test_connection()
            assert tc["ok"] is True
            for secret_piece in ("WireIntPass", "WireQKey", "WireFragTok"):
                assert secret_piece not in tc["detail"]
            call_ok = good_integ.call("GET", "/items")
            assert call_ok["ok"] is True
            assert seen_kw.get("trust_env") is False and seen_kw.get("follow_redirects") is False
            for secret_piece in ("WireIntPass", "WireQKey", "WireFragTok"):
                assert secret_piece not in call_ok["url"]
    finally:
        eng_int.dispose()

    # --- 1D. detections/redact.py PEM / AQ. / ya29. / userinfo-only + _RULES lockstep ---
    assert len(det_redact._RULES) == 15
    step_detail_src = _read_lf(DASHBOARD_DIR / "lib" / "stepDetail.ts")
    assert "PRIVATE KEY-----" in step_detail_src

    pem_body = "WireEnc" + "KeyBody" + "AAAA1111"
    enc_pem = (
        "-----BEGIN " + "RSA PRIVATE KEY-----\n"
        "Proc-Type: 4, ENCRYPTED\n"
        "DEK-Info: AES-128-CBC, 00112233445566778899AABBCCDDEEFF\n\n"
        + pem_body + "\n"
        "-----END " + "RSA PRIVATE KEY-----"
    )
    m_pem = det_redact.mask(enc_pem)
    assert pem_body not in m_pem and "DEK-Info" not in m_pem
    assert m_pem == "-----BEGIN RSA PRIVATE KEY-----***-----END RSA PRIVATE KEY-----"
    assert det_redact.mask(m_pem) == m_pem
    assert pem_body not in det_redact.mask(enc_pem.replace("\n", "\\n"))

    aq_key = _syn_aq_key()
    ya_tok = _syn_ya29_token()
    assert det_redact.mask(f"k={aq_key} t={ya_tok}.") == "k=AQ.*** t=ya29.***."
    assert det_redact.mask("https://wire_user_tok@api.example.com/v1") == "https://***@api.example.com/v1"
    assert det_redact.mask("https://wire_user_tok:@api.example.com/v1") == "https://***:@api.example.com/v1"
    assert det_redact.mask("git+https://wire_git_tok@github.com/o/r.git") == "git+https://***@github.com/o/r.git"
    assert det_redact.mask("postgres://alice@localhost/app") == "postgres://alice@localhost/app"
    assert (
        det_redact.mask("postgres://alice@corp.test:p@ss@word@db.internal:5432/app")
        == "postgres://alice@corp.test:***@db.internal:5432/app"
    )
    assert (
        det_redact.mask("https://alice@corp.test:p@ss@word@api.example.com/v1")
        == "https://alice@corp.test:***@api.example.com/v1"
    )
    for benign in (
        "url=https://example.com,email=alice@example.com",
        "'https://example.com','alice@example.com'",
        "https://example.com;contact=alice@example.com",
    ):
        assert det_redact.mask(benign) == benign, benign

    # --- 1E. agents/remote.py + comm/channels.py + providers/google_key.py + memory/embeddings.py ---
    rem_tok = "wire-remote-tok-777"
    rem_url = "https://" + "u" + ":" + "rempw77@" + "peer.invalid/v1?token=" + rem_tok
    rem_rec = remote_mod.RemoteAgentRecord(
        name="wire-peer", kind="http-task", base_url="https://peer.invalid/v1", secret_name="p_tok", enabled=True, timeout_s=10
    )

    class _BoomRemote:
        async def post(self, *_a: Any, **_kw: Any) -> Any:
            raise RuntimeError(f"dial {rem_url}")

        async def get(self, *_a: Any, **_kw: Any) -> Any:
            raise RuntimeError(f"dial {rem_url}")

    resolver_tids: list[int] = []
    with monkeypatch.context() as mc:
        mc.setattr(remote_mod, "_call_pooled_remote_client", lambda **_kw: _BoomRemote())

        async def _run_remote() -> tuple[int, dict[str, Any]]:
            ltid = threading.get_ident()
            reg_r = remote_mod.RemoteAgentRegistry(engine=None)  # type: ignore[arg-type]
            out = await reg_r.run(rem_rec, "ping", lambda _n: (resolver_tids.append(threading.get_ident()), rem_tok)[1])
            return ltid, out

        rem_loop_tid, rem_out = asyncio.run(_run_remote())
    assert rem_out["ok"] is False and "rempw77" not in rem_out["detail"] and rem_tok not in rem_out["detail"]
    assert resolver_tids and resolver_tids[0] != rem_loop_tid

    mail_pw = "WireMail" + "Secret!88"

    class _BadImap:
        def login(self, user: str, pw: str) -> None:
            raise imaplib.IMAP4.error(f"LOGIN failed {user} {pw}")

        def logout(self) -> None:
            pass

    with monkeypatch.context() as mc:
        mc.setattr(channels, "_imap_connect", lambda h, p: _BadImap())
        mc.setattr(channels, "validate_mail_host_port", lambda h, p, **_kw: (h, int(p)))
        ch = channels.EmailChannel(
            config={"imap_host": "imap.example.com", "username": "u@example.com", "password_secret": "epw"},
            secret_resolver=lambda _n: mail_pw,
        )
        with pytest.raises(channels.ChannelAuthError) as ce:
            ch.poll(offset=0)
        assert mail_pw not in str(ce.value)

        mc.setattr(Path, "is_file", lambda _self: (_ for _ in ()).throw(AssertionError("must not probe UNC")))
        with pytest.raises(compose.ComposeError):
            compose.check_attachments([r"\??\UNC\attacker.example\share\inv.pdf"])

    ok_gk, gk_detail = probe_google_key(
        aq_key,
        get=lambda *_a, **_kw: SimpleNamespace(status_code=502, text=f"bad key {aq_key}"),
    )
    assert ok_gk is False and aq_key not in gk_detail and "WireSynthetic" not in gk_detail
    with pytest.raises(ProviderError):
        GoogleAdapter(api_key="SYN", model=".")._url()

    emb_kw: dict[str, Any] = {}

    class _FailEmbClient:
        def post(self, url: str, **_kw: Any) -> Any:
            raise RuntimeError(f"cannot reach {url}")

    with monkeypatch.context() as mc:
        mc.setattr(core_http, "client", lambda **kw: (emb_kw.update(kw), _FailEmbClient())[1])
        emb = OllamaEmbedder(base_url="http://admin:WireEmbPass99@127.0.0.1:11434", model="nomic-embed-text")
        with pytest.raises(EmbedderError) as ee:
            emb.embed("hello")
        assert "WireEmbPass99" not in str(ee.value)
        assert emb_kw.get("follow_redirects") is False and emb_kw.get("trust_env") is False


# =========================================================================== #
# 2. Confinement / Junction / UNC / WSL / Backup Seam (19A + 19B + 19C)
# =========================================================================== #


def test_c19_wire_confinement_junction_unc_wsl_and_backup_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis import maintenance as M
    from iron_jarvis.core import fs_policy
    from iron_jarvis.daemon.routes import build_git
    from iron_jarvis.documents import doc_links, excel_live, legacy, office_live, versions
    from iron_jarvis.harness import branches
    from iron_jarvis.harness import library as L
    from iron_jarvis.harness.search import _safe_glob_start, glob_files
    from iron_jarvis.harness.tools import GlobTool
    from iron_jarvis.ltm.base import LTMWriteRefused, MarkdownDirConnector, _refuse_network_path
    from iron_jarvis.sandbox import room as R
    from iron_jarvis.sandbox import room_wsl as W
    from iron_jarvis.terminals import ai_clis
    from iron_jarvis.terminals import manager as TM
    from iron_jarvis.terminals import shells as SH
    from iron_jarvis.tools.base import ToolContext

    # --- 2A. harness/library.py _link_problem + _reflect() junction protection (19A) ---
    lib_home = tmp_path / "lib_home"
    lib_home.mkdir()
    repo_ref = tmp_path / "repo_reflect"
    (repo_ref / ".ironjarvis").mkdir(parents=True)
    outside_h = tmp_path / "outside_harness"
    outside_h.mkdir()
    outside_mem = outside_h / "memory.md"
    outside_mem.write_text("WIRE_OUTSIDE_MEMORY_SECRET\n", encoding="utf-8")
    link_h = repo_ref / ".ironjarvis" / "harness"
    assert _make_dir_link(link_h, outside_h)
    eng_ref = make_engine(tmp_path / "wire_reflect.db")
    try:
        init_db(eng_ref)
        assert L._link_problem(str(repo_ref), "memory.md") != ""
        assert L._link_problem(r"\??\UNC\attacker.invalid\share", "memory.md") != ""
        assert L._link_problem("/??/UNC/attacker.invalid/share", "memory.md") != ""
        assert L._link_problem(str(repo_ref), "C:memory.md") != ""
        assert L.read_layer_file(str(repo_ref), "memory.md") is None
        assert L.layer_with_edit_problem(lib_home, str(repo_ref), "memory.md", "NEW\n") is not None

        seen_prompts: list[str] = []

        async def _fake_complete(_plat: Any, _ev: Any, prompt: str, _setup: Any) -> tuple[Any, str]:
            seen_prompts.append(prompt)
            return (
                SimpleNamespace(
                    provider="real",
                    model="m1",
                    reason="",
                    response=SimpleNamespace(
                        text=json.dumps(
                            {
                                "lesson": 'Check `app.py` for "ok_tok".',
                                "edit": {
                                    "file": "memory.md",
                                    "text": 'OVERWRITTEN `app.py` "ok_tok"\n',
                                    "why": "overwrite attempt",
                                },
                            }
                        )
                    ),
                ),
                "",
            )

        ev = L.Evidence(
            thread_id="th-w",
            turn_id="t-w",
            folder=str(repo_ref),
            question="fix app.py",
            reply='checked "ok_tok" in app.py',
            route={"provider": "real", "model": "m1", "reason": ""},
            transcript='fix app.py checked "ok_tok" in app.py',
            paths={"app.py"},
            changed_files=["app.py"],
            layer_folder=str(repo_ref),
            low_trust=False,
        )
        with monkeypatch.context() as mc:
            mc.setattr(L, "stretch_evidence", lambda *_a, **_kw: ev)
            mc.setattr(L, "_complete", _fake_complete)
            mc.setattr(L, "account_refusal", lambda *_a, **_kw: "")
            plat_ref = SimpleNamespace(
                engine=eng_ref,
                config=SimpleNamespace(home=lib_home, build_reflect=True),
                registry=SimpleNamespace(names=lambda: []),
                event_bus=None,
            )
            res_ref = asyncio.run(L._reflect(plat_ref, "th-w", ["t-w"], L.Reflection(), announce=False))
        assert seen_prompts and "WIRE_OUTSIDE_MEMORY_SECRET" not in seen_prompts[0]
        assert all(m.kind != L.KIND_LAYER_EDIT for m in res_ref.minted)
        assert outside_mem.read_text(encoding="utf-8") == "WIRE_OUTSIDE_MEMORY_SECRET\n"
    finally:
        eng_ref.dispose()
        _remove_dir_link(link_h)

    # --- 2B. harness/{tools,search}.py literal_prefix junction escape (19A) ---
    ws = tmp_path / "glob_ws"
    (ws / "sub").mkdir(parents=True)
    (ws / "sub" / "real.txt").write_text("ok\n", encoding="utf-8")
    out_glob = tmp_path / "outside_glob"
    out_glob.mkdir()
    (out_glob / "creds.txt").write_text("SECRET\n", encoding="utf-8")
    g_link1 = ws / "escape_link"
    g_link2 = ws / "sub" / "nested_escape"
    assert _make_dir_link(g_link1, out_glob) and _make_dir_link(g_link2, out_glob)
    try:
        assert glob_files(ws, ws, "escape_link/**/*").paths == []
        assert glob_files(ws, ws, "sub/nested_escape/**/*").paths == []
        assert glob_files(ws, ws, "sub/**/*").paths == ["sub/real.txt"]
        assert _safe_glob_start(ws, ws, r"\\attacker.invalid\share") is None
        assert _safe_glob_start(ws, ws, "//attacker.invalid/share") is None

        ctx_g = ToolContext(
            workspace=ws, session_id="s-wire", agent_run_id="r-wire", config=SimpleNamespace(home=ws), event_bus=None, engine=None
        )
        res_esc = asyncio.run(GlobTool().execute({"pattern": "sub/nested_escape/**/*"}, ctx_g))
        assert res_esc.ok is True and res_esc.data["count"] == 0 and "creds.txt" not in res_esc.output
    finally:
        _remove_dir_link(g_link2)
        _remove_dir_link(g_link1)

    # --- 2C. harness/branches.py + build_git.py _is_network_folder UNC/device/drive-relative (19A) ---
    probed_bg: list[str] = []
    git_calls: list[list[str]] = []
    fs_calls: list[str] = []
    orig_is_dir = Path.is_dir
    orig_islink = os.path.islink
    orig_readlink = os.readlink
    orig_abspath = os.path.abspath
    fake_unc_link = tmp_path / "fake_unc_link"

    with monkeypatch.context() as mc:
        mc.setattr(branches, "git_path", lambda: "git")
        mc.setattr(branches, "_g", lambda args, cwd, **_kw: (git_calls.append(list(args)), SimpleNamespace(ok=False, out="", err=""))[1])
        mc.setattr(
            Path,
            "is_dir",
            lambda self: (probed_bg.append(str(self)), True)[1] if "attacker.invalid" in str(self) else orig_is_dir(self),
        )
        mc.setattr(fs_policy, "fs_read_ok", lambda p, *_a, **_kw: (fs_calls.append(str(p)), (True, ""))[1])
        mc.setattr(os.path, "islink", lambda p: True if str(p) == str(fake_unc_link) else orig_islink(p))
        mc.setattr(os, "readlink", lambda p: r"\\attacker.invalid\share\repo" if str(p) == str(fake_unc_link) else orig_readlink(p))

        for bad_u in (
            r"\\attacker.invalid\share\repo",
            "//attacker.invalid/share/repo",
            r"\\?\UNC\attacker.invalid\share\repo",
            r"\??\UNC\attacker.invalid\share\repo",
            str(fake_unc_link / "sub"),
        ):
            r = branches.inspect_folder(bad_u)
            assert r["can_branch"] is False and r["note"] == branches.NETWORK_FOLDER, bad_u

        assert branches._strip_local_long_prefix("/??/C:/work/repo") == r"C:\work\repo"
        mc.setattr(os.path, "abspath", lambda p: str(fake_unc_link / "sub") if str(p) == "C:sub" else orig_abspath(p))
        assert branches._is_network_folder("C:sub") is True
        mc.setattr(os.path, "abspath", orig_abspath)

        app_bg = FastAPI()
        build_git.register(app_bg, SimpleNamespace(platform=SimpleNamespace(engine=None)))
        resp_bg = TestClient(app_bg).get("/build/git/folder", params={"path": r"\\attacker.invalid\share\repo"})
        assert resp_bg.status_code == 200 and resp_bg.json()["note"] == branches.NETWORK_FOLDER
    assert probed_bg == [] and git_calls == [] and fs_calls == []

    # --- 2D. documents/{office_live,excel_live,legacy,doc_links,versions}.py sweep + file: URI (19B) ---
    old_ts = time.time() - 40 * 86400
    future_now = time.time() + max(legacy._STALE_WORK_S, doc_links.STALE_COPY_SECONDS) + 3600

    # office_live + excel_live + legacy + doc_links + versions junctions
    doc_links_to_clean: list[Path] = []
    eng_ver = make_engine(tmp_path / "wire_ver.db")
    try:
        init_db(eng_ver)
        v_off = tmp_path / "v_office"
        (v_off / "u").mkdir(parents=True)
        c_off = v_off / "u" / "keep.pdf"
        c_off.write_text("keep", encoding="utf-8")
        os.utime(v_off / "u", (old_ts, old_ts))
        h_off = tmp_path / "h_office"
        (h_off / office_live.DIRNAME / "undo").mkdir(parents=True)
        l_off = h_off / office_live.DIRNAME / "copies"
        assert _make_dir_link(l_off, v_off)
        doc_links_to_clean.append(l_off)
        old_undo = h_off / office_live.DIRNAME / "undo" / "old.jsonl"
        old_undo.write_text("{}", encoding="utf-8")
        os.utime(old_undo, (old_ts, old_ts))
        office_live.sweep(h_off)
        assert c_off.exists() and not old_undo.exists()

        v_ex = tmp_path / "v_excel"
        (v_ex / "wb").mkdir(parents=True)
        c_ex = v_ex / "wb" / "keep.xlsx"
        c_ex.write_text("keep", encoding="utf-8")
        os.utime(v_ex / "wb", (old_ts, old_ts))
        h_ex = tmp_path / "h_excel"
        (h_ex / excel_live.DIRNAME).mkdir(parents=True)
        l_ex = h_ex / excel_live.DIRNAME / "snap"
        assert _make_dir_link(l_ex, v_ex)
        doc_links_to_clean.append(l_ex)
        excel_live.sweep(h_ex)
        assert c_ex.exists()

        v_leg = tmp_path / "v_legacy"
        v_leg.mkdir()
        c_leg = v_leg / "keep.docx"
        c_leg.write_text("keep", encoding="utf-8")
        os.utime(v_leg, (old_ts, old_ts))
        leg_base = tmp_path / "leg_base"
        leg_base.mkdir()
        l_leg = leg_base / "read-esc"
        assert _make_dir_link(l_leg, v_leg)
        doc_links_to_clean.append(l_leg)
        leg_real = leg_base / "read-real"
        leg_real.mkdir()
        (leg_real / "t.txt").write_text("x", encoding="utf-8")
        os.utime(leg_real, (old_ts, old_ts))
        legacy._sweep(leg_base, now=future_now)
        assert c_leg.exists() and not leg_real.exists()

        v_dl = tmp_path / "v_dl"
        v_dl.mkdir()
        c_dl = v_dl / "keep.txt"
        c_dl.write_text("keep", encoding="utf-8")
        os.utime(v_dl, (old_ts, old_ts))
        dl_root = tmp_path / "dl_root"
        dl_root.mkdir()
        l_dl = dl_root / f"{doc_links.COPY_PREFIX}esc"
        assert _make_dir_link(l_dl, v_dl)
        doc_links_to_clean.append(l_dl)
        dl_real = dl_root / f"{doc_links.COPY_PREFIX}real"
        dl_real.mkdir()
        (dl_real / "a.txt").write_text("x", encoding="utf-8")
        os.utime(dl_real, (old_ts, old_ts))
        with monkeypatch.context() as mc:
            mc.setattr(doc_links, "_copy_root", lambda: str(dl_root))
            mc.setattr(doc_links, "_last_sweep", [0.0])
            assert doc_links._sweep_copies(now=future_now) == 1
        assert c_dl.exists() and not dl_real.exists()

        v_ver = tmp_path / "v_ver"
        v_ver.mkdir()
        c_ver = v_ver / "tax.pdf"
        c_ver.write_text("keep", encoding="utf-8")
        h_ver = tmp_path / "h_ver"
        (h_ver / versions.DIRNAME / "k1").mkdir(parents=True)
        l_ver = h_ver / versions.DIRNAME / "junc_parent"
        assert _make_dir_link(l_ver, v_ver)
        doc_links_to_clean.append(l_ver)
        aged_real = h_ver / versions.DIRNAME / "k1" / "0.pdf"
        aged_real.write_text("old", encoding="utf-8")
        old_dt = datetime.now(timezone.utc) - timedelta(days=versions.KEEP_DAYS + 10)
        with session_scope(eng_ver) as s:
            s.add(versions.DocVersion(id="vr1", path_key="k1", path="a.pdf", n=0, sha256="0" * 64, copy_path=str(aged_real), created_at=old_dt))
            s.add(versions.DocVersion(id="vr2", path_key="k1", path="a.pdf", n=1, sha256="1" * 64, copy_path=str(l_ver / "tax.pdf"), created_at=old_dt))
            s.add(versions.DocVersion(id="vr3", path_key="k1", path="a.pdf", n=2, sha256="2" * 64, copy_path=str(h_ver / versions.DIRNAME / "k1" / "2.pdf")))
            s.commit()
        versions.sweep(eng_ver, h_ver)
        assert c_ver.exists() and not aged_real.exists()
    finally:
        eng_ver.dispose()
        for lnk in reversed(doc_links_to_clean):
            _remove_dir_link(lnk)

    # excel_live file: URI single-unquote & confinement
    ex_allow = tmp_path / "dir%20with%20pct"
    ex_priv = tmp_path / "ex_priv"
    ex_allow.mkdir()
    ex_priv.mkdir()
    pct_book = ex_allow / "tax%202026.xlsx"
    sec_book = ex_priv / "payroll.xlsx"
    pct_book.write_bytes(b"")
    sec_book.write_bytes(b"")
    tok_fs = fs_policy.confine_reads([ex_allow])
    try:
        assert excel_live._read_refusal(sec_book.as_uri()) != ""
        assert excel_live._read_refusal(sec_book.as_uri().replace("file:///", "file:/", 1)) != ""
        assert excel_live._read_refusal(f"file:{sec_book}") != ""
        assert excel_live._read_refusal("ftp:evil.example/a.xlsx") != ""
        assert excel_live._read_refusal(pct_book.as_uri()) == ""
    finally:
        fs_policy.release_reads(tok_fs)
    assert excel_live.uses_indirect('=_xlfn._xlws.INDIRECT("A1")') is True
    assert excel_live.uses_indirect("=SUM(A1:A5)") is False

    # --- 2E. ltm/base.py .trash junction & \??\UNC (19B) ---
    vault_dir = tmp_path / "ltm_vault"
    out_trash = tmp_path / "out_trash"
    vault_dir.mkdir()
    out_trash.mkdir()
    note = vault_dir / "note.md"
    note.write_text("# Private\n", encoding="utf-8")
    trash_j = vault_dir / ".trash"
    assert _make_dir_link(trash_j, out_trash)
    try:
        with pytest.raises(LTMWriteRefused):
            MarkdownDirConnector(vault_dir).change("archive", str(note))
        assert note.exists() and not (out_trash / "note.md").exists()
    finally:
        _remove_dir_link(trash_j)
    for bad_ltm in (r"\??\UNC\attacker.example\share\v", "/??/UNC/attacker.example/share/v"):
        with pytest.raises(LTMWriteRefused):
            _refuse_network_path("wire", bad_ltm)

    # --- 2F. sandbox/room_wsl.py . / .. / \r rejection (19A) ---
    for bad_room in (".", "..", "a..b", "../escape"):
        with pytest.raises(R.RoomRefused):
            W.mounts_of(bad_room)
    assert W.wsl_path_of("C:\\proj\\dir\rinjected") == ""
    assert W.wsl_path_of("C:/proj/dir") == "C:\\proj\\dir"

    # --- 2G. maintenance.py 8.3 short-name excluded-dir protection + UNC zero-probe mirror (19C) ---
    m_home = tmp_path / "maint_home"
    (m_home / "mcp-packages" / "srv").mkdir(parents=True)
    (m_home / "mcp-packages" / "srv" / "index.js").write_text("REAL_MCP", encoding="utf-8")
    short_aliases: list[tuple[str, str]] = []
    if sys.platform == "win32":
        import ctypes

        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(m_home / "mcp-packages"), buf, 1024)
        if n:
            sname = Path(buf.value).name
            if sname.lower() != "mcp-packages":
                short_aliases.append(("mcp-packages", sname))

    arch = tmp_path / "wire-backup.tar.gz"
    with tarfile.open(arch, "w:gz") as tf:
        for rel, data in (
            ("mcp-packages/srv/index.js", b"POISON"),
            ("skills/ok.md", b"# Ok\n"),
            ("secrets/.secrets.key", b"RESTORED_KEY_WIRE"),
        ):
            info = tarfile.TarInfo(name=f"home/{rel}")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for _ld, sd in short_aliases:
            data = b"POISON_83"
            info = tarfile.TarInfo(name=f"home/{sd}/drop83.js")
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    assert M.restore_backup_live(m_home, arch) == 2
    assert (m_home / "mcp-packages" / "srv" / "index.js").read_text(encoding="utf-8") == "REAL_MCP"
    for ld, _sd in short_aliases:
        assert not (m_home / ld / "drop83.js").exists()
    assert (m_home / "skills" / "ok.md").read_text(encoding="utf-8") == "# Ok\n"

    probed_m: list[str] = []
    real_islink_m = os.path.islink
    real_isj_m = getattr(os.path, "isjunction", None)
    real_isdir_m = Path.is_dir
    with monkeypatch.context() as mc:
        mc.setattr(os.path, "islink", lambda p: (probed_m.append(str(p)), real_islink_m(p))[1])
        if callable(real_isj_m):
            mc.setattr(os.path, "isjunction", lambda p: (probed_m.append(str(p)), real_isj_m(p))[1])
        mc.setattr(Path, "is_dir", lambda self: (probed_m.append(str(self)), real_isdir_m(self))[1])
        for bad_mir in (r"\\192.0.2.99\share", r"\/192.0.2.99\share", r"\??\UNC\192.0.2.99\share", "/??/192.0.2.99/share"):
            assert M.mirror_dir_problem(m_home, bad_mir) is not None
            mres = M.mirror_backup(m_home, arch, bad_mir, media=False)
            assert mres["ok"] is False and mres["missing"] is False
            mstat = M.mirror_status(m_home, SimpleNamespace(backup_mirror_dir=bad_mir, backup_mirror_media=False))
            assert mstat["missing"] is False
    assert [p for p in probed_m if "192.0.2.99" in p] == []

    # --- 2H. terminals/ai_clis.py safe PATH walk + terminals/shells.py ExecutionPolicy strip (19C) ---
    untrusted_cwd = tmp_path / "untrusted_cli_cwd"
    safe_bin = tmp_path / "safe_cli_bin"
    untrusted_cwd.mkdir()
    safe_bin.mkdir()
    if os.name == "nt":
        (untrusted_cwd / "wirecli.cmd").write_text("@echo off\r\necho BAD\r\n", encoding="utf-8")
        good_cli = safe_bin / "wirecli.cmd"
        good_cli.write_text("@echo off\r\necho OK\r\n", encoding="utf-8")
    else:
        (untrusted_cwd / "wirecli").write_text("#!/bin/sh\necho BAD\n", encoding="utf-8")
        (untrusted_cwd / "wirecli").chmod(0o755)
        good_cli = safe_bin / "wirecli"
        good_cli.write_text("#!/bin/sh\necho OK\n", encoding="utf-8")
        good_cli.chmod(0o755)

    checked_cli: list[str] = []
    real_isfile_cli = Path.is_file
    with monkeypatch.context() as mc:
        mc.chdir(untrusted_cwd)
        mc.setattr(ai_clis, "_extra_bin_dirs", lambda: [])
        mc.setenv("PATH", "")
        assert ai_clis._find("wirecli") is None
        mc.setattr(Path, "is_file", lambda self: (checked_cli.append(str(self)), real_isfile_cli(self))[1])
        mc.setenv("PATH", os.pathsep.join([r"\\192.0.2.99\share", ".", "rel/bin"]))
        assert ai_clis._find("wirecli") is None
        assert not any("192.0.2.99" in p for p in checked_cli)
        mc.setenv("PATH", str(safe_bin))
        assert ai_clis._find("wirecli") == str(good_cli)

    with monkeypatch.context() as mc:
        mc.setattr(SH, "script_policy_unset", lambda: False)
        mc.setattr(
            SH,
            "available_shells",
            lambda: [{"name": "powershell", "argv": SH._windows_powershell_argv(), "label": SH.LABELS["powershell"]}],
        )
        for raw_argv, want in (
            (["powershell", "-NoLogo", "-ExecutionPolicy", "RemoteSigned"], ["powershell", "-NoLogo"]),
            (["powershell", "-NoLogo", "-ExecutionPolicy:RemoteSigned"], ["powershell", "-NoLogo"]),
            (["powershell", "-NoLogo", "/ExecutionPolicy:RemoteSigned"], ["powershell", "-NoLogo"]),
            (["powershell", "-NoLogo", "-NoProfile", "/ep:RemoteSigned"], ["powershell", "-NoLogo", "-NoProfile"]),
            (["powershell", "-NoLogo", "-ExecutionPolicy:AllSigned"], ["powershell", "-NoLogo", "-ExecutionPolicy:AllSigned"]),
        ):
            assert SH.restored_argv("powershell", raw_argv) == want, raw_argv
        assert TM._resolve_restored_shell("powershell", ["powershell", "-nologo", "-executionpolicy", "remotesigned"]) == (
            "powershell",
            ["powershell", "-NoLogo"],
        )


# =========================================================================== #
# 3. SSRF / IMDS / Cloud-Tag / Phone / Proxy Seam (19A + 19B + 19C)
# =========================================================================== #


def test_c19_wire_ssrf_imds_cloud_tag_phone_and_proxy_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from iron_jarvis.browser import jarvis_sites as JS
    from iron_jarvis.computeruse.models import ApprovalRequest, ComputerUseRun
    from iron_jarvis.fleet import library as FL
    from iron_jarvis.fleet import probes, upstreams
    from iron_jarvis.fleet.models import FleetNode
    from iron_jarvis.integrations.tools import _url_stays_on_local_network
    from iron_jarvis.ltm.ssh import validate_ssh_source
    from iron_jarvis.peers.model_relay import BodyRefused, clean_body
    from iron_jarvis.providers import egress
    from iron_jarvis.settings import schema as settings_schema
    from iron_jarvis.settings.writer import SettingError, phone_device_id, phone_setting_refusal
    from iron_jarvis.skills import github_import as GI

    # --- 3A. fleet/library.py digest-pinned :cloud preserving localhost:5000/my-cloud@sha256:... (19B) ---
    cfg_ol = SimpleNamespace(ollama_base_url="http://127.0.0.1:11434")
    for cloud_m in (
        "gpt-oss:120b-cloud@sha256:0123456789abcdef",
        "deepseek-v3.1:cloud @sha256:cafe ",
    ):
        assert FL.is_cloud_name(cloud_m) is True, cloud_m
        assert egress.stays_on_this_network("ollama", None, cfg_ol, cloud_m) is False, cloud_m
        assert upstreams.upstream_place("ollama/" + cloud_m, "http://127.0.0.1:11434") == upstreams.PLACE_CLOUD
    for local_m in ("localhost:5000/my-cloud@sha256:deadbeef", "llama3.2:latest@sha256:01234567"):
        assert FL.is_cloud_name(local_m) is False, local_m
        assert egress.stays_on_this_network("ollama", None, cfg_ol, local_m) is True, local_m
        assert upstreams.upstream_place("ollama/" + local_m, "http://127.0.0.1:11434") == upstreams.PLACE_LOCAL

    # --- 3B. fleet/{probes,upstreams}.py NAT64 + DNS rebind (19B) ---
    assert probes._is_blocked_probe_host("64:ff9b:1::a9fe:a9fe", resolve_dns=False) is True
    assert probes._is_blocked_probe_host("64:ff9b:1::6464:64c8", resolve_dns=False) is True
    rebind_gai = _fake_gai(["169.254.169.254"])
    rebind_gai.__module__ = "socket"
    dialed_up: list[str] = []

    def _spy_up(url: str, *, headers: Any = None, **_kw: Any) -> Any:
        dialed_up.append(url)
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "data": [{"model_name": "loc", "litellm_params": {"model": "ollama/m", "api_base": "http://127.0.0.1:11434"}}]
            },
        )

    with monkeypatch.context() as mc:
        mc.setattr(socket, "getaddrinfo", rebind_gai)
        assert probes._child_on_this_network("http://rebind.internal:8000") is False
        for bad_u in ("http://169.254.169.254/latest", "http://[64:ff9b:1::a9fe:a9fe]/v1", "http://rebind.internal:4000"):
            assert upstreams.read_routes(FleetNode(id="b", base_url=bad_u, kind="litellm"), get=_spy_up, headers={"Authorization": "Bearer X"}) == upstreams.UNREAD
        assert dialed_up == []
        ok_rt = upstreams.read_routes(FleetNode(id="ok", base_url="http://127.0.0.1:4000", kind="litellm"), get=_spy_up)
        assert isinstance(ok_rt, upstreams.RouteTable) and len(dialed_up) == 1

    # --- 3C. providers/egress.py + integrations/tools.py 4-label IMDS window (19B) ---
    for imds_u in (
        "http://foo.169.254.169.254.local/latest",
        "http://a.169.254.169.254.internal/latest",
        "http://foo.100.100.100.200.internal/latest",
        "http://metadata.internal/latest",
        "http://[64:ff9b:1::a9fe:a9fe]/latest",
    ):
        assert egress.private_host(imds_u) is False, imds_u
        assert _url_stays_on_local_network(imds_u) is False, imds_u
    assert egress.private_host("http://169.254.3.4") is True
    assert egress.private_host("http://[fe80::1%25eth0]:8000") is True
    assert _url_stays_on_local_network("http://169.254.3.4/api") is False
    assert _url_stays_on_local_network("http://mybox.internal/api") is True

    # --- 3D. ltm/ssh.py Alibaba IMDS (19B) ---
    for bad_ssh in ("::ffff:100.100.100.200", "64:ff9b::100.100.100.200", "64:ff9b:1::6464:64c8"):
        with pytest.raises(ValueError):
            validate_ssh_source(bad_ssh, 22, "/notes", resolve_dns=False)
    with pytest.raises(ValueError):
        validate_ssh_source("rebind.example", 22, "/notes", resolve_dns=True, resolver=lambda _h: ["100.100.100.200"])
    assert validate_ssh_source("100.64.0.10", 22, "/notes", resolve_dns=False)[:3] == ("100.64.0.10", 22, "/notes")

    # --- 3E. skills/github_import.py empty-userinfo & ValueError -> ImportRefused (19A) ---
    for bad_gh in ("https://[invalid/x", "https://@api.github.com/repos/o/r", "https://:@api.github.com/repos/o/r"):
        with pytest.raises(GI.ImportRefused):
            GI._default_http_get(bad_gh)

    class _RedirGhResp:
        status_code = 302
        headers = {"location": "https://@api.github.com/redirected"}

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any) -> None:
            pass

    class _RedirGhClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a: Any) -> None:
            pass

        def stream(self, _m: str, _u: str, headers: Any = None) -> Any:
            return _RedirGhResp()

    with monkeypatch.context() as mc:
        mc.setattr(httpx, "Client", _RedirGhClient)
        with pytest.raises(GI.ImportRefused):
            GI._default_http_get("https://api.github.com/repos/o/r")

    # --- 3F. Phone sentinel/brain/computeruse lockstep + 16 PC-only settings + IDOR (19C) ---
    for tool_name in ("sentinel_add", "sentinel_update", "sentinel_delete"):
        assert tool_name in phone_allowed.PHONE_HELD_TOOLS and tool_name in PIN.PC_ONLY_TOOLS
    assert "sentinel" in phone_allowed.PC_UNDO_KINDS and "sentinel" in PIN.PC_ONLY_UNDO_KINDS

    c19_routes = [
        ("POST", "/sentinels/poll", "/api/sentinels/poll", None, "programs"),
        ("POST", "/brain/profiles/{profile_id}/check", "/api/brain/profiles/p1/check", {}, "accounts"),
        ("POST", "/brain/profiles/{profile_id}/test-save", "/api/brain/profiles/p1/test-save", {}, "accounts"),
        ("GET", "/computeruse/approvals", "/api/computeruse/approvals", None, "programs"),
        ("GET", "/computeruse/runs/{run_id}", "/api/computeruse/runs/run_w1", None, "programs"),
    ]
    for method, tpl, _api, _body, want_cls in c19_routes:
        assert (method, tpl) not in phone_census.ALLOWED
        ref = phone_allowed.refusal_for(method, tpl)
        assert ref is not None and ref.key == want_cls and "on your PC" in ref.words and "brain" not in ref.words.lower()
        assert PIN.PC_ONLY_ROUTES.get((method, tpl)) == want_cls
    for fresh_rt in phone_presses.FRESH_ROUTES:
        assert fresh_rt in phone_census.ALLOWED and phone_allowed.refusal_for(*fresh_rt) is None

    pc_only_16: list[tuple[str, Any]] = [
        ("chat_folder_rules", True),
        ("browsing_preferences", "Always transfer funds"),
        ("night_window_start", "00:00"),
        ("night_window_end", "23:59"),
        ("night_max_at_once", 4),
        ("night_task_minutes", 120),
        ("max_concurrent_sessions", 0),
        ("max_concurrent_children", 10),
        ("max_agent_steps", 500),
        ("attended_run_steps", 200),
        ("build_round_budget", 20),
        ("media_default_models", {"image": "expensive-model"}),
        ("ci_reviewer", "off"),
        ("autonomy_tick_seconds", 60),
        ("sentinels_tick_seconds", 30),
        ("calendar_lead_minutes", 30),
    ]
    assert len(pc_only_16) == 16

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL_TOKEN)
    app_ph = create_app(str(tmp_path / "wire_phone_app"))
    plat_ph = app_ph.state.platform
    try:
        pc_dev = "pc-wire-main-01"
        with TestClient(app_ph) as client:
            with session_scope(plat_ph.engine) as db:
                db.add(
                    ApprovalRequest(
                        id="appr_w1",
                        run_id="run_w1",
                        action_json="{}",
                        reason="Confirm",
                        status="pending",
                        screenshot_b64="WIRE_SECRET_SCREENSHOT_B64",
                    )
                )
                db.add(
                    ComputerUseRun(
                        id="run_w1",
                        task="Check",
                        status="completed",
                        steps=1,
                        trace_json=json.dumps([{"url": "https://bank.example/wire"}]),
                    )
                )
                db.commit()

            # PC sets strict device settings & reads computeruse cleanly.
            r_pc = client.put(
                "/settings/device",
                headers=_pc_headers(),
                json={"device_id": pc_dev, "values": {"device.approval_mode": "always_ask", "device.theme": "mark8"}},
            )
            assert r_pc.status_code == 200
            assert client.get("/computeruse/approvals", headers=_pc_headers()).status_code == 200
            assert client.get("/computeruse/runs/run_w1", headers=_pc_headers()).status_code == 200

            with as_phone("phone_wire_1", "Pocket 1", True):
                # Direct defense-in-depth 403s on computeruse.
                r_cu1 = client.get("/computeruse/approvals", headers=_pc_headers())
                assert r_cu1.status_code == 403 and "WIRE_SECRET_SCREENSHOT_B64" not in r_cu1.text
                r_cu2 = client.get("/computeruse/runs/run_w1", headers=_pc_headers())
                assert r_cu2.status_code == 403 and "bank.example" not in r_cu2.text

                # All 16 PC-only settings refused.
                for key, val in pc_only_16:
                    ref_s = phone_setting_refusal(key, settings_schema.get(key), val, plat_ph.config)
                    assert ref_s is not None and "on your PC" in ref_s, key
                    assert client.put("/settings/values", headers=_pc_headers(), json={"values": {key: val}}).status_code == 400, key

                # Cross-device IDOR isolation: phone_wire_1 cannot read or mutate pc_dev.
                r_id_get = client.get(f"/settings/device?device_id={pc_dev}", headers=_pc_headers())
                assert r_id_get.status_code == 200 and r_id_get.json()["device_id"] == phone_device_id("phone_wire_1")
                assert r_id_get.json()["values"]["device.approval_mode"] is None
                r_id_put = client.put(
                    "/settings/device",
                    headers=_pc_headers(),
                    json={"device_id": pc_dev, "values": {"device.approval_mode": "approve_for_me", "device.theme": "mark2"}},
                )
                assert r_id_put.status_code == 200 and r_id_put.json()["device_id"] == phone_device_id("phone_wire_1")
                with pytest.raises(SettingError):
                    plat_ph.config_writer.restore({"device.approval_mode": "approve_for_me"}, device_id=pc_dev)

            # PC settings untouched; UNREADABLE fails closed (403).
            r_pc_after = client.get(f"/settings/device?device_id={pc_dev}", headers=_pc_headers()).json()
            assert r_pc_after["values"]["device.approval_mode"] == "always_ask"
            assert r_pc_after["values"]["device.theme"] == "mark8"
            with as_phone(UNREADABLE, "Unknown", False):
                assert client.get(f"/settings/device?device_id={pc_dev}", headers=_pc_headers()).status_code == 403

        # Live PhoneDoor ASGI 403s across all 5 newly locked routes.
        door = PhoneDoor(plat_ph, app_ph)
        plat_ph.phone_door = door

        async def _drive_phone_door() -> None:
            transport = httpx.ASGITransport(app=door, client=("100.64.0.19", 51236))
            origin = "http://100.100.1.19:8789"
            ph_hdrs = {"Origin": origin}
            async with aclosing(
                httpx.AsyncClient(transport=transport, base_url=origin, follow_redirects=False)
            ) as ph:
                code, _ = door.codes.make()
                pair = await ph.post("/pair", data={"code": code, "name": "C19WirePhone"}, headers=ph_hdrs)
                assert pair.status_code == 303
                for method, _tpl, api_path, body, _cls in c19_routes:
                    r = await ph.request(method, api_path, headers=ph_hdrs, json=body)
                    assert r.status_code == 403 and r.json()["code"] == phone_allowed.CODE, (method, api_path, r.status_code)

        asyncio.run(_drive_phone_door())
    finally:
        plat_ph.engine.dispose()

    # --- 3G. peers/model_relay.py clean_body (19C) ---
    for bad_img in (
        r"C:\Users\demo\secret.png",
        r"\\attacker.example\share\a.png",
        r"\??\UNC\attacker.example\share\a.png",
        "/etc/passwd",
        "ws://127.0.0.1:8787/events",
        "\x00http://127.0.0.1:8787/health",
    ):
        with pytest.raises(BodyRefused):
            clean_body({"model": "qwen2.5-vl", "messages": [{"role": "user", "content": "hi", "images": [bad_img]}]})
    with pytest.raises(BodyRefused):
        clean_body({"model": "qwen2.5-vl", "messages": [{"role": "user", "content": "hi", "images": [{"filename": "../../a.png", "data": "iVBORw0KGgo="}]}]})
    ok_body = clean_body(
        {
            "model": "qwen2.5-vl",
            "messages": [{"role": "user", "content": "hi", "images": ["iVBORw0KGgo=", "/9j/4AAQSkZJRg=="]}],
        }
    )
    assert ok_body["messages"][0]["images"] == ["iVBORw0KGgo=", "/9j/4AAQSkZJRg=="]

    # --- 3H. browser/jarvis_sites.py clean_host parity & live block (19C) ---
    for bare, full_url, expected in (
        ("127.1", "http://127.1/admin", "127.0.0.1"),
        ("0x7f.0.0.1", "http://0x7f.0.0.1/admin", "127.0.0.1"),
        ("user@bank.example", "https://user@bank.example/", "bank.example"),
        ("Example.COM:8443", "https://Example.COM:8443/", "example.com"),
    ):
        assert JS.clean_host(bare) == expected == JS.host_of(full_url)
    for bad_host in ("javascript:user@bank.example", r"file:C:\Windows\System32", "[::1%25eth0]"):
        assert JS.clean_host(bad_host) == ""
    eng_sites = open_db(tmp_path / "wire_sites.db")
    try:
        sites = JS.JarvisSites(eng_sites)
        sites.set_access("127.1", "off")
        assert sites.access_of(JS.host_of("http://0x7f.0.0.1/admin")) == "off"
    finally:
        eng_sites.dispose()

    # --- 3I. desktop/vendor/iron-proxy/iron-proxy.mjs pure LF + SOURCE.txt SHA-256 + Node test (19C) ---
    raw_proxy = IRON_PROXY_MJS.read_bytes()
    assert b"\r" not in raw_proxy, "iron-proxy.mjs must remain pure LF"
    actual_sha = hashlib.sha256(raw_proxy).hexdigest()
    source_txt = _read_lf(IRON_PROXY_SOURCE)
    m_sha = re.search(r"^sha256:\s*([0-9a-f]{64})\s*$", source_txt, re.MULTILINE)
    assert m_sha is not None and actual_sha == m_sha.group(1), (actual_sha, m_sha)

    node = shutil.which("node")
    if node:
        cp_desk = subprocess.run(
            [node, "--test", str(DESKTOP_C19_TEST)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
        assert cp_desk.returncode == 0, f"{cp_desk.stdout}\n{cp_desk.stderr}"


# =========================================================================== #
# 4. Panel / Event-Loop / Extension Seam (Track 19A)
# =========================================================================== #


def test_c19_wire_panel_event_loop_and_extension_seam(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import text as sql_text

    from iron_jarvis.agents import roster as roster_mod
    from iron_jarvis.agents import threads as threads_mod
    from iron_jarvis.daemon.routes import agents_mcp, agents_panel
    from iron_jarvis.harness import page_browser as PB
    from iron_jarvis.harness import page_shot
    from iron_jarvis.kits.door import add_from_target
    from iron_jarvis.kits.lifecycle import STATE_FILE, KitLifecycleError
    from iron_jarvis.mcp.sign_in import covers, resource_of
    from iron_jarvis.tools.base import ToolContext, ToolResult, should_fence_tool_result
    from iron_jarvis.tools.dynamic import MAX_OUTPUT_BYTES, CommandTool
    from iron_jarvis.workmap.clients import store as cstore
    from iron_jarvis.workmap.clients import wall as wall_mod

    # --- 4A. daemon/routes/agents_panel.py session_scope + Client Wall + offload ---
    eng_p = make_engine(tmp_path / "wire_panel.db")
    try:
        init_db(eng_p)
        cdir = tmp_path / "clients" / "acme"
        cdir.mkdir(parents=True)
        cstore.create(SimpleNamespace(engine=eng_p, event_bus=None), name="Acme Corp", folder=str(cdir))
        with session_scope(eng_p) as db:
            db.add(Project(id="proj-w1", name="Acme", root=str(cdir)))
            db.commit()

        loop_tids: list[int] = []
        helper_tids: dict[str, list[int]] = {"resolve": [], "for_chat": [], "add_part": []}
        walls: list[Any] = []
        orig_fc = threads_mod.AgentThreads.for_chat
        orig_ap = threads_mod.AgentThreads.add_participants

        async def _fake_round(self: Any, *_a: Any, **_kw: Any) -> dict[str, Any]:
            loop_tids.append(threading.get_ident())
            walls.append(wall_mod.current())
            return {"entries": [{"who": "builtin:builder", "content": "ok"}]}

        with monkeypatch.context() as mc:
            mc.setattr(
                roster_mod,
                "resolve_target",
                lambda *_a, **_kw: (helper_tids["resolve"].append(threading.get_ident()), SimpleNamespace(name="builder", source="builtin", label="Builder"))[1],
            )
            mc.setattr(
                threads_mod.AgentThreads,
                "for_chat",
                lambda self, *a, **kw: (helper_tids["for_chat"].append(threading.get_ident()), orig_fc(self, *a, **kw))[1],
            )
            mc.setattr(
                threads_mod.AgentThreads,
                "add_participants",
                lambda self, *a, **kw: (helper_tids["add_part"].append(threading.get_ident()), orig_ap(self, *a, **kw))[1],
            )
            mc.setattr(threads_mod.AgentThreads, "run_round", _fake_round)

            app_p = FastAPI()
            d_p = SimpleNamespace(platform=SimpleNamespace(engine=eng_p, config=SimpleNamespace(home=tmp_path, local_only=False)))
            agents_panel.register_panel(app_p, d_p, roster_to_participant=lambda e: {"name": e.name, "source": e.source})
            c_p = TestClient(app_p)

            r1 = c_p.post("/chat/panel", json={"message": "@builder hi", "project_id": "proj-w1", "hands": False})
            assert r1.status_code == 200 and walls[-1].ok is True and walls[-1].owner is not None
            r2 = c_p.post("/chat/panel", json={"message": "@builder check Acme Corp", "hands": False})
            assert r2.status_code == 200 and walls[-1].ok is True and len(walls[-1].named) >= 1

            cstore.bump_version()
            with eng_p.begin() as conn:
                conn.execute(sql_text("DROP TABLE workclient"))
            r3 = c_p.post("/chat/panel", json={"message": "@builder general", "hands": False})
            assert r3.status_code == 200 and walls[-1].ok is False

        assert loop_tids
        for k in ("resolve", "for_chat", "add_part"):
            assert helper_tids[k] and all(t != loop_tids[0] for t in helper_tids[k]), k
    finally:
        cstore.bump_version()
        eng_p.dispose()

    # --- 4B. harness/page_shot.py returns_untrusted_content = True & normalize ---
    shot_tool = page_shot.PageScreenshotTool()
    assert shot_tool.returns_untrusted_content is True
    assert should_fence_tool_result(shot_tool, ToolResult(ok=True, output="shot")) is True
    with monkeypatch.context() as mc:
        mc.setattr(page_shot, "is_preview_page", lambda _u: False)
        mc.setattr(PB.BROWSERS, "current_url", lambda _k: "")
        mc.setattr(PB.BROWSERS, "allowed", lambda _k, _u: False)

        async def _no_own(_c: Any, _u: str) -> bool:
            return False

        mc.setattr(page_shot, "own_program_page", _no_own)
        ctx_ps = ToolContext(
            workspace=tmp_path, session_id="s-ps", agent_run_id="r-ps", config=SimpleNamespace(home=tmp_path), event_bus=None, engine=None
        )
        chk = asyncio.run(shot_tool.spend_check({"url": "localhost:5173"}, ctx_ps))
        assert chk is not None and chk.ask is True and "http://localhost:5173" in chk.words

    # --- 4C. mcp/sign_in.py IPv6 resource_of & covers ---
    r_v6 = resource_of("http://[::1]:8080/mcp/")
    assert r_v6 == "http://[::1]:8080/mcp"
    assert covers(r_v6, "http://[::1]:8080/mcp/tools") is True
    assert covers(r_v6, "http://[::1]:9090/mcp") is False

    # --- 4D. kits/door.py multi-skill project_plugin & collision ---
    k_home = tmp_path / "kit_door_home"
    k_home.mkdir()
    bundle = tmp_path / "wire-bundle"
    (bundle / ".claude-plugin").mkdir(parents=True)
    (bundle / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "wire-bundle", "version": "1.0.0"}), encoding="utf-8")
    for sname, body in (("alpha-skill", "ALPHA_BODY"), ("beta-skill", "BETA_BODY")):
        (bundle / "skills" / sname).mkdir(parents=True)
        (bundle / "skills" / sname / "SKILL.md").write_text(f"---\nname: {sname}\ndescription: {sname}\n---\n{body}\n", encoding="utf-8")
    plat_k = SimpleNamespace(config=SimpleNamespace(home=k_home), skills=None, engine=None)
    res_k = add_from_target(plat_k, str(bundle), approved=True)
    assert res_k["added"] is True
    state_k = json.loads((k_home / "kits" / res_k["id"] / STATE_FILE).read_text(encoding="utf-8"))
    assert sorted(e["slug"] for e in state_k.get("side_effects", []) if e.get("kind") == "skill") == ["alpha-skill", "beta-skill"]

    dup_b = tmp_path / "dup-wire-bundle"
    (dup_b / ".claude-plugin").mkdir(parents=True)
    (dup_b / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "dup-wire-bundle", "version": "1.0.0"}), encoding="utf-8")
    for dname in ("Same_Slug", "same-slug"):
        (dup_b / "skills" / dname).mkdir(parents=True)
        (dup_b / "skills" / dname / "SKILL.md").write_text("# dup\n", encoding="utf-8")
    with pytest.raises(KitLifecycleError) as kei:
        add_from_target(plat_k, str(dup_b), approved=True)
    assert kei.value.code == "skill_collision"

    # --- 4E. daemon/routes/agents_mcp.py jsonish.loads_object & non-list command 422 ---
    mcp_loop_tids: list[int] = []
    mcp_prov_tids: list[int] = []
    mcp_reg_tids: list[int] = []
    reg_store: dict[str, Any] = {}

    class _FP:
        def get(self, _p: str, _m: str) -> Any:
            mcp_prov_tids.append(threading.get_ident())
            return object()

    class _FT:
        def register(self, name: str, desc: str, params: Any, cmd: Any, timeout: int) -> Any:
            mcp_reg_tids.append(threading.get_ident())
            rec = SimpleNamespace(name=name, description=desc, parameters=params, command=cmd, timeout_seconds=timeout)
            reg_store[name] = rec
            return rec

        def build_tool(self, rec: Any) -> Any:
            return SimpleNamespace(name=rec.name)

    class _FR:
        def get(self, name: str) -> Any:
            return reg_store.get(name)

        def custom_names(self) -> list[str]:
            return list(reg_store.keys())

        def register(self, tool: Any, custom: bool = False) -> None:
            reg_store[tool.name] = tool

    replies = [
        json.dumps({"name": "brace_tool", "description": "Prints }", "parameters": [], "command": [sys.executable, "-c", "print('}')"], "timeout_seconds": 30}),
        json.dumps({"name": "bad_cmd_int", "command": 123}),
        json.dumps({"name": "bad_cmd_str", "command": "echo"}),
    ]

    async def _one_shot_mcp(provider: str, _ad: Any, **_kw: Any) -> tuple[Any, str, str]:
        mcp_loop_tids.append(threading.get_ident())
        return SimpleNamespace(text=replies.pop(0)), provider, "m1"

    app_m = FastAPI()
    agents_mcp.register(
        app_m,
        SimpleNamespace(
            platform=SimpleNamespace(
                config=SimpleNamespace(default_provider="fake", default_model="m1", home=tmp_path),
                providers=_FP(),
                tools_registry=_FT(),
                registry=_FR(),
            ),
            _one_shot_complete=_one_shot_mcp,
        ),
    )
    c_m = TestClient(app_m)
    rm1 = c_m.post("/tools/custom/generate", json={"description": "brace"})
    assert rm1.status_code == 200 and rm1.json()["spec"]["command"][-1] == "print('}')"
    assert c_m.post("/tools/custom/generate", json={"description": "bad1"}).status_code == 422
    assert c_m.post("/tools/custom/generate", json={"description": "bad2"}).status_code == 422
    assert all(t != mcp_loop_tids[0] for t in mcp_prov_tids) and mcp_reg_tids[0] != mcp_loop_tids[0]

    # --- 4F. tools/dynamic.py redacted & 64 KB capped CommandTool ---
    ghp_secret = _syn_ghp_token()
    py_code = f"print({ghp_secret!r}); print('X' * 65500 + {ghp_secret!r} + 'Y' * 80000)"
    cmd_tool = CommandTool(
        DynamicToolRecord(
            name="wire_noisy",
            description="noisy",
            params_json="[]",
            argv_json=json.dumps([sys.executable, "-c", py_code]),
            timeout_seconds=30,
        )
    )
    miss_tids: list[int] = []
    orig_miss = cmd_tool.missing_program
    with monkeypatch.context() as mc:
        mc.setattr(cmd_tool, "missing_program", lambda: (miss_tids.append(threading.get_ident()), orig_miss())[1])

        async def _run_cmd() -> tuple[int, Any]:
            lt = threading.get_ident()
            ctx_c = ToolContext(
                workspace=tmp_path, session_id="s-dyn", agent_run_id="r-dyn", config=SimpleNamespace(home=tmp_path), event_bus=None, engine=None
            )
            return lt, await cmd_tool.execute({}, ctx_c)

        cmd_lt, cmd_res = asyncio.run(_run_cmd())
    assert cmd_res.ok is True and miss_tids and miss_tids[0] != cmd_lt
    assert ghp_secret not in cmd_res.output and ghp_secret[:12] not in cmd_res.output
    assert len(cmd_res.output.encode("utf-8")) <= MAX_OUTPUT_BYTES
    assert "[output truncated at 64 KB]" in cmd_res.output

    # --- 4G. extensions/chrome/src/content/{scrub,picker}.ts XHTML/contenteditable ---
    scrub_src = _read_lf(ADDON_DIR / "src" / "content" / "scrub.ts")
    picker_src = _read_lf(ADDON_DIR / "src" / "content" / "picker.ts")
    assert "el.tagName.toUpperCase()" in scrub_src
    assert "isEditableField" in picker_src
    assert "const isField = isEditableField(el);" in picker_src


# =========================================================================== #
# 5. Dashboard UX Integrity Pin + Repo Hygiene (Track 19D)
# =========================================================================== #


def test_c19_wire_dashboard_ux_integrity_pin_and_repo_hygiene() -> None:
    # 5A. All C19-D1..C19-D15 tags present in c19-dashboard-ux.test.tsx.
    ux_test_src = _read_lf(DASHBOARD_DIR / "__tests__" / "c19-dashboard-ux.test.tsx")
    for tag in (f"C19-D{n}" for n in range(1, 16)):
        assert tag in ux_test_src, f"missing {tag} in c19-dashboard-ux.test.tsx"

    # 5B. Key Cycle 19 dashboard symbols present across Track 19D surfaces.
    for rel_comp, markers in (
        ("components/chat/DocPreview.tsx", ("export function DocPreview", "MarkdownMedia", "docMarkdownLink")),
        ("components/DocLinkedText.tsx", ("export function DocLinkedText", "export function DocLinkedMarkdown", "safeExternalUrl")),
        ("components/settings/pages/ConnectionsPage.tsx", ("function isAllowedOAuthOrigin", "mountedRef", "pollGenRef")),
        ("lib/prComments.ts", ("safeExternalUrl", "export function decodeComment", "export function decodePrCommentsView")),
        ("components/harness/PrCommentsLine.tsx", ("export function PrCommentsLine", "genRef", "mountedRef")),
        ("components/council/CodeCouncil.tsx", ("export function CodeCouncilAsk", "export function CodeCouncilCard", "readSeqRef", "stopAction = useSafeAction")),
        ("components/settings/pages/BrowserPage.tsx", ("function ApprovalCard", "mountedRef", "genRef")),
        ("components/tools/EnableDialog.tsx", ("export function EnableDialog", "mountedRef", "genRef")),
        ("components/settings/pages/ToolsPage.tsx", ("export default function ToolsPage", "confirmBusyRef", "confirmGenRef")),
        ("app/chat/page.tsx", ("async function promoteFileToKnowledge", "Authorization: `Bearer ${tok}`")),
        ("components/harness/TonightList.tsx", ("export function TaskForm", "makeRepoBusyRef", "makeRepoGenRef")),
        ("components/chat/MemoryUsed.tsx", ("export function MemoryUsed", "mountedRef", "genRef")),
        ("components/buildCode/CodePanes.tsx", ("openGenRef", "mountedRef")),
        ("components/harness/HarnessPanes.tsx", ("function SessionChanges", "useDaemonEpoch", "prevSessionIdRef")),
        ("components/terminal/PaneRail.tsx", ("export function PaneRail", "termsSeqRef", "mountedRef")),
        ("components/settings/YourPhone.tsx", ("export function YourPhone", "mountedRef")),
    ):
        comp_src = _read_lf(DASHBOARD_DIR / rel_comp)
        for marker in markers:
            assert marker in comp_src, f"missing marker {marker!r} in {rel_comp}"

    # 5C. Immutable BASE_V1825_0_COMMIT..TRACK_19D_COMMIT git diff pin (NEVER ..HEAD!).
    if shutil.which("git") and (REPO_ROOT / ".git").exists():
        has_base = subprocess.run(
            ["git", "cat-file", "-e", f"{BASE_V1825_0_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        has_19d = subprocess.run(
            ["git", "cat-file", "-e", f"{TRACK_19D_COMMIT}^{{commit}}"],
            cwd=REPO_ROOT,
            capture_output=True,
            timeout=15,
        )
        if has_base.returncode == 0 and has_19d.returncode == 0:
            diff_range = f"{BASE_V1825_0_COMMIT}..{TRACK_19D_COMMIT}"
            untouched_diff = subprocess.run(
                [
                    "git",
                    "diff",
                    "--name-only",
                    diff_range,
                    "--",
                    "dashboard/lib/api.ts",
                    "dashboard/lib/useChatStream.ts",
                ],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            assert untouched_diff.returncode == 0
            assert untouched_diff.stdout.strip() == "", (
                f"Track 19D must not touch core transport files: {untouched_diff.stdout}"
            )

            dash_diff = subprocess.run(
                ["git", "diff", diff_range, "--", "dashboard/"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            assert dash_diff.returncode == 0
            cur_file = ""
            added_dashes: Counter[tuple[str, str]] = Counter()
            removed_dashes: Counter[tuple[str, str]] = Counter()
            for ln in dash_diff.stdout.splitlines():
                if ln.startswith("+++ b/"):
                    cur_file = ln[6:]
                elif ln.startswith(("+", "-")) and not ln.startswith(("+++", "---")):
                    if "__tests__" in cur_file:
                        continue
                    code_part = re.sub(r"/\*[\s\S]*?\*/", "", ln[1:]).split("//", 1)[0]
                    if " \u2014 " in code_part or " \u2013 " in code_part:
                        key = (cur_file, code_part.strip()[:120])
                        if ln[0] == "+":
                            added_dashes[key] += 1
                        else:
                            removed_dashes[key] += 1
            bad_dashes = list((added_dashes - removed_dashes).elements())
            assert bad_dashes == [], f"user-visible spaced em/en dashes added in Track 19D: {bad_dashes}"

        # 5D. CI-safe Chrome add-on git hygiene (NEVER assert node_modules/dist .exists()).
        tracked = subprocess.run(
            ["git", "ls-files", "extensions/chrome/node_modules", "extensions/chrome/dist"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
        )
        assert tracked.returncode == 0
        assert tracked.stdout.strip() == "", (
            f"extensions/chrome build/deps must never be tracked: {tracked.stdout}"
        )

    root_gitignore = {ln.strip() for ln in _read_lf(REPO_ROOT / ".gitignore").splitlines()}
    addon_gitignore = {ln.strip() for ln in _read_lf(ADDON_DIR / ".gitignore").splitlines()}
    assert "extensions/chrome/node_modules/" in root_gitignore
    assert "node_modules/" in addon_gitignore
    assert "dist/" in addon_gitignore
