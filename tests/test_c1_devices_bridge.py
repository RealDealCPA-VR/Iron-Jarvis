"""Cycle 1 Stage 1 (1C) — Cross-Device, Sleep/Wake, Phone, Peer & Browser Bridge tests.

Covers all four deliverables across Windows and Linux code paths:
1. Phone deliverables scoped download, SameSite=Lax + CSRF origin + POST /pair
   next-carry, Tailscale IPv6 (fd7a:115c:a1e0::/48) & stale target re-validation.
2. /events WebSocket keepalive ping, Desktop Electron suspend/resume hooks,
   Linux process-group kill, /proc own-folder orphan sweep, XDG cache lookup,
   before-quit async installer guard, and constrained folder/shortcut IPC.
3. Live LAN/Tailscale host resolver, authenticated PATCH /peers/{name}/address
   proving out_token before updating without wiping switches/folders, transport
   error classification (ConnectTimeout / Refused / DNS / TLS), and debounced
   wake / lazy 60s peer model sync.
4. Chrome add-on 2.5x keepalive staleness on daemon & socket.ts, active:false
   neutral status, paintHistory reconnect reconciliation, ironjarvis://computeruse
   opener with fallback, recent_errors forwarding, and Linux Chromium fallback +
   process-group isolation in browser/edge_host.py.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
import importlib
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from iron_jarvis.browser import edge_host
from iron_jarvis.browser import protocol as BP
from iron_jarvis.browser.extension_backend import ExtensionBackend
from iron_jarvis.browser.pairing import PairingStore
from iron_jarvis.browser.service import BrowserRuntime
from iron_jarvis.core.db import open_db, session_scope
from iron_jarvis.core.models import ChatThreadRecord, Session
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import browser as browser_routes
from iron_jarvis.daemon.routes import phone as phone_routes
from iron_jarvis.daemon.routes import system as system_routes
from iron_jarvis.peers import link as PL
from iron_jarvis.peers import model_relay as MR
from iron_jarvis.peers import store as PS
from iron_jarvis.phone import allowed as PA
from iron_jarvis.phone import census as PC
from iron_jarvis.phone import devices as PD
from iron_jarvis.phone import door as PDOOR
from iron_jarvis.phone import network as PN
from iron_jarvis.phone import secure as PSEC
from iron_jarvis.phone.context import UNREADABLE, as_phone

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = REPO_ROOT / "desktop" / "main.js"
PRELOAD_JS = REPO_ROOT / "desktop" / "preload.js"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"

HAS_NODE = shutil.which("node") is not None
requires_node = pytest.mark.skipif(not HAS_NODE, reason="node is required to execute JS/TS pins")

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift_js_block(src: str, header: str) -> str:
    start = src.index(header)
    # Skip parameter list (which may contain default object literals like `opts = {}`)
    # before locating the function body opening brace.
    open_paren = src.find("(", start)
    scan_from = start
    if open_paren != -1:
        pdepth = 0
        for idx in range(open_paren, len(src)):
            if src[idx] == "(":
                pdepth += 1
            elif src[idx] == ")":
                pdepth -= 1
                if pdepth == 0:
                    scan_from = idx + 1
                    break
    brace = src.index("{", scan_from)
    depth = 0
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False
    escaped = False
    i = brace
    n = len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "/":
            in_line_comment = True
            i += 2
            continue
        if ch == "/" and nxt == "*":
            in_block_comment = True
            i += 2
            continue
        if ch in ('"', "'", "`"):
            in_str = ch
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src[start : i + 1]
        i += 1
    raise AssertionError(f"Unclosed JS block for {header}")


def _run_node_json(script: str, tmp_path: Path, name: str = "pin.js") -> Any:
    js_file = tmp_path / name
    js_file.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(js_file)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"node failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, f"no JSON output from node:\nSTDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


def _seed_thread(
    platform: Any,
    *,
    thread_id: str,
    setup_json: str,
    title: str = "Q4 Review",
) -> str:
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id=thread_id,
                title=title,
                setup_json=setup_json,
                messages_json="[]",
            )
        )
        db.commit()
    return thread_id


# =========================================================================== #
# 1. Phone deliverables download, SameSite=Lax, next carry, Tailscale IPv6
# =========================================================================== #


def test_deliverables_file_route_is_in_phone_census_allowed(tmp_path):
    assert ("GET", "/phone/sessions/{thread_id}/deliverables/file") in PC.ALLOWED
    app = create_app(str(tmp_path / "home"))
    matcher = PA.RouteMatcher(app)
    verdict, body = PA.verdict(matcher, "http", "GET", "/phone/sessions/chat_1/deliverables/file")
    assert verdict == "ok" and body is None


def test_deliverables_file_zero_stat_lexical_rejects_before_db_or_fs(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    called = {"resolve": 0}

    def _must_not_run(*_args: Any, **_kwargs: Any) -> Any:
        called["resolve"] += 1
        raise AssertionError("lexical check must reject BEFORE touching DB or filesystem")

    monkeypatch.setattr(phone_routes, "_open_deliverable_file", _must_not_run)
    client = TestClient(app)

    bad_paths = [
        "",
        "   ",
        "../outside.txt",
        "sub/../../outside.txt",
        "./report.pdf",
        ".env",
        ".env.local",
        ".git/config",
        "sub/.bashrc",
        "credentials.json",
        "signing.key",
        "server.pem",
        "token.txt",
        "my_secret_notes.txt",
        r"\\192.0.2.1\share\a.txt",
        "//192.0.2.1/share/a.txt",
        r"\/192.0.2.1\share\a.txt",
        "/etc/passwd",
        r"C:\Windows\win.ini",
        "report.pdf:stream",
        "report\x00.pdf",
        "node_modules/pkg/index.js",
        # Windows trailing dot / space normalization bypass attempts rejected lexically (zero stat/DB)
        "token.txt.",
        "credentials.json ",
        " .env",
        "sub /ok.txt",
        "sub./ok.txt",
    ]
    for bad in bad_paths:
        r = client.get("/phone/sessions/chat_any/deliverables/file", params={"rel_path": bad})
        assert r.status_code == 400, (bad, r.status_code, r.text)
        assert str(tmp_path) not in r.text
    assert called["resolve"] == 0


def test_deliverables_file_cross_thread_isolation_and_no_content_length(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws_a = tmp_path / "ws_a"
    ws_b = tmp_path / "ws_b"
    ws_a.mkdir()
    ws_b.mkdir()
    (ws_a / "alpha.txt").write_text("alpha-only", encoding="utf-8")
    (ws_b / "beta.txt").write_text("beta-only", encoding="utf-8")

    tid_a = _seed_thread(platform, thread_id="chat_iso_a", setup_json=json.dumps({"workspace_dir": str(ws_a)}))
    tid_b = _seed_thread(platform, thread_id="chat_iso_b", setup_json=json.dumps({"workspace_dir": str(ws_b)}))

    client = TestClient(app)
    r_a_ok = client.get(f"/phone/sessions/{tid_a}/deliverables/file", params={"rel_path": "alpha.txt"})
    assert r_a_ok.status_code == 200 and r_a_ok.text == "alpha-only"
    assert "content-length" not in {k.lower() for k in r_a_ok.headers}
    r_a_cross = client.get(f"/phone/sessions/{tid_a}/deliverables/file", params={"rel_path": "beta.txt"})
    assert r_a_cross.status_code == 404
    assert str(ws_a) not in r_a_cross.text and str(ws_b) not in r_a_cross.text

    r_b_ok = client.get(f"/phone/sessions/{tid_b}/deliverables/file", params={"rel_path": "beta.txt"})
    assert r_b_ok.status_code == 200 and r_b_ok.text == "beta-only"
    r_b_cross = client.get(f"/phone/sessions/{tid_b}/deliverables/file", params={"rel_path": "alpha.txt"})
    assert r_b_cross.status_code == 404


def test_deliverables_file_enforces_local_only_and_corrupt_setup_fail_closed(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "summary.txt").write_text("clean summary", encoding="utf-8")

    tid_local = _seed_thread(
        platform,
        thread_id="chat_lo",
        setup_json=json.dumps({"workspace_dir": str(ws), "local_only": True}),
    )
    tid_corrupt = _seed_thread(
        platform,
        thread_id="chat_corrupt",
        setup_json="{not-valid-json",
    )
    tid_open = _seed_thread(
        platform,
        thread_id="chat_open",
        setup_json=json.dumps({"workspace_dir": str(ws), "local_only": False}),
    )

    client = TestClient(app)
    r_lo = client.get(f"/phone/sessions/{tid_local}/deliverables/file", params={"rel_path": "summary.txt"})
    assert r_lo.status_code == 403
    assert "Local only" in r_lo.json()["detail"]
    assert str(ws) not in r_lo.text

    r_corrupt = client.get(f"/phone/sessions/{tid_corrupt}/deliverables/file", params={"rel_path": "summary.txt"})
    assert r_corrupt.status_code == 403

    r_ok = client.get(f"/phone/sessions/{tid_open}/deliverables/file", params={"rel_path": "summary.txt"})
    assert r_ok.status_code == 200
    assert r_ok.text == "clean summary"


def test_deliverables_file_rejects_symlinks_junctions_and_directories(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "subdir").mkdir()
    (ws / "subdir" / "ok.txt").write_text("inside", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside data", encoding="utf-8")

    tid = _seed_thread(
        platform,
        thread_id="chat_links",
        setup_json=json.dumps({"workspace_dir": str(ws)}),
    )
    client = TestClient(app)

    # Directory target -> 403
    r_dir = client.get(f"/phone/sessions/{tid}/deliverables/file", params={"rel_path": "subdir"})
    assert r_dir.status_code == 403
    assert str(ws) not in r_dir.text

    # Simulated NTFS junction / reparse point on subdir -> 403
    real_reparse = phone_routes._is_reparse_or_link

    def _fake_junction(p: Any) -> bool:
        if Path(p).name == "subdir":
            return True
        return real_reparse(p)

    monkeypatch.setattr(phone_routes, "_is_reparse_or_link", _fake_junction)
    r_junc = client.get(f"/phone/sessions/{tid}/deliverables/file", params={"rel_path": "subdir/ok.txt"})
    assert r_junc.status_code == 403
    assert str(ws) not in r_junc.text
    monkeypatch.setattr(phone_routes, "_is_reparse_or_link", real_reparse)

    # Real symlink escape (if OS privileges allow creating symlinks)
    link_path = ws / "escape.txt"
    try:
        os.symlink(outside, link_path)
    except OSError:
        pass
    else:
        r_sym = client.get(f"/phone/sessions/{tid}/deliverables/file", params={"rel_path": "escape.txt"})
        assert r_sym.status_code == 403
        assert "outside data" not in r_sym.text
        assert str(ws) not in r_sym.text


async def test_deliverables_file_streams_via_phone_door_with_masking_and_device_checks(tmp_path, monkeypatch):
    # Use a test-only non-secret-shaped install token.
    install_tok = "unit-install-token-for-phone-door-masking-check"
    monkeypatch.setenv("IRONJARVIS_TOKEN", install_tok)
    monkeypatch.setattr(PN, "ALLOWED_NETWORKS", (PN.ipaddress.ip_network("100.64.0.0/10"),))

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "memo.pdf").write_bytes(b"%PDF-1.4\ncontains " + install_tok.encode("utf-8") + b"\n%%EOF")
    (ws / "page.html").write_text("<script>alert(1)</script>", encoding="utf-8")

    tid = _seed_thread(
        platform,
        thread_id="chat_stream_door",
        setup_json=json.dumps({"workspace_dir": str(ws)}),
    )

    door = PDOOR.PhoneDoor(platform, app)
    phone_view, cookie_val = await asyncio.to_thread(door.store().add, "Pocket")

    async def _call_door(path: str, query: str = "", *, cookie: str = cookie_val) -> tuple[int, dict[str, str], bytes]:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": query.encode("latin-1"),
            "headers": [
                (b"host", b"100.64.0.2:8789"),
                (b"cookie", f"{PD.COOKIE}={cookie}".encode("latin-1")),
            ],
            "server": ("100.64.0.2", 8789),
            "client": ("100.64.0.9", 54321),
        }
        status = 0
        resp_headers: dict[str, str] = {}
        body = bytearray()
        sent_req = False
        done_ev = asyncio.Event()

        async def _recv() -> dict[str, Any]:
            nonlocal sent_req
            if not sent_req:
                sent_req = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await done_ev.wait()
            return {"type": "http.disconnect"}

        async def _send(msg: dict[str, Any]) -> None:
            nonlocal status
            if msg["type"] == "http.response.start":
                status = int(msg["status"])
                for k, v in msg.get("headers") or []:
                    resp_headers[k.decode("latin-1").lower()] = v.decode("latin-1")
            elif msg["type"] == "http.response.body":
                body.extend(msg.get("body") or b"")
                if not msg.get("more_body", False):
                    done_ev.set()

        await door(scope, _recv, _send)
        return status, resp_headers, bytes(body)

    # 1. download=1 -> attachment, octet-stream, nosniff, sandbox CSP, token masked, zero host paths
    st, hdrs, raw = await _call_door(
        f"/api/phone/sessions/{tid}/deliverables/file", "rel_path=memo.pdf&download=1"
    )
    assert st == 200
    assert hdrs["content-disposition"].startswith('attachment; filename="memo.pdf"')
    assert hdrs["x-content-type-options"] == "nosniff"
    assert hdrs["cache-control"] == "no-store"
    assert "sandbox" in hdrs["content-security-policy"]
    assert hdrs["content-type"].startswith("application/octet-stream")
    assert install_tok.encode("utf-8") not in raw
    assert b"*" * len(install_tok) in raw
    assert str(ws) not in json.dumps(hdrs)

    # 2. download=0 on PDF -> inline application/pdf; download=0 on HTML -> STILL attachment octet-stream
    st_pdf, hdrs_pdf, _ = await _call_door(
        f"/api/phone/sessions/{tid}/deliverables/file", "rel_path=memo.pdf&download=0"
    )
    assert st_pdf == 200
    assert hdrs_pdf["content-disposition"].startswith('inline; filename="memo.pdf"')
    assert hdrs_pdf["content-type"].startswith("application/pdf")

    st_html, hdrs_html, _ = await _call_door(
        f"/api/phone/sessions/{tid}/deliverables/file", "rel_path=page.html&download=0"
    )
    assert st_html == 200
    assert hdrs_html["content-disposition"].startswith('attachment; filename="page.html"')
    assert hdrs_html["content-type"].startswith("application/octet-stream")

    # 3. Direct route re-checks switched-off phone and UNREADABLE fail-closed (403)
    await asyncio.to_thread(door.store().switch_off, phone_view["id"])
    auth_hdr = {"Authorization": f"Bearer {install_tok}"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    ) as ac:
        with as_phone(phone_view["id"], "Pocket", True):
            r_off = await ac.get(
                f"/phone/sessions/{tid}/deliverables/file",
                params={"rel_path": "memo.pdf"},
                headers=auth_hdr,
            )
            assert r_off.status_code == 403
        with as_phone(UNREADABLE, "", False):
            r_bad = await ac.get(
                f"/phone/sessions/{tid}/deliverables/file",
                params={"rel_path": "memo.pdf"},
                headers=auth_hdr,
            )
            assert r_bad.status_code == 403


async def test_phone_cookie_samesite_lax_csrf_origin_and_post_pair_next_carry(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    door = PDOOR.PhoneDoor(platform, app)

    # Cookie headers use SameSite=Lax (preserving HttpOnly, Path=/, Secure on https).
    _k, hdr_http = PDOOR.set_cookie_header({"scheme": "http"}, "id.val", secure=False)
    _k2, hdr_https = PDOOR.set_cookie_header({"scheme": "http"}, "id.val", secure=True)
    _k3, hdr_clear = PDOOR.clear_cookie_header()
    assert b"SameSite=Lax" in hdr_http and b"HttpOnly" in hdr_http and b"SameSite=Strict" not in hdr_http
    assert b"SameSite=Lax" in hdr_https and b"Secure" in hdr_https
    assert b"SameSite=Lax" in hdr_clear and b"Max-Age=0" in hdr_clear

    async def _send_door(
        method: str,
        path: str,
        *,
        query: str = "",
        headers: list[tuple[bytes, bytes]] | None = None,
        body_bytes: bytes = b"",
    ) -> tuple[int, dict[str, str], bytes]:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("utf-8"),
            "query_string": query.encode("latin-1"),
            "headers": [(b"host", b"100.64.0.2:8789"), *(headers or [])],
            "server": ("100.64.0.2", 8789),
            "client": ("100.64.0.9", 54321),
        }
        sent_body = False
        status = 0
        out_hdrs: dict[str, str] = {}
        out_body = bytearray()

        async def _recv() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body_bytes, "more_body": False}
            return {"type": "http.disconnect"}

        async def _send(msg: dict[str, Any]) -> None:
            nonlocal status
            if msg["type"] == "http.response.start":
                status = int(msg["status"])
                for k, v in msg.get("headers") or []:
                    out_hdrs[k.decode("latin-1").lower()] = v.decode("latin-1")
            elif msg["type"] == "http.response.body":
                out_body.extend(msg.get("body") or b"")

        await door(scope, _recv, _send)
        return status, out_hdrs, bytes(out_body)

    # GET /pair?why=link&next=... renders hidden next field for POST carry.
    target = "/chat?thread=t_deep_1"
    st_get, _h_get, html_get = await _send_door("GET", "/pair", query=f"why=link&next={quote(target, safe='')}")
    assert st_get == 200
    assert f'<input type="hidden" name="next" value="{target}">' in html_get.decode("utf-8")

    # POST /pair without Origin is STILL refused (strict CSRF defense).
    code1 = door.codes.make()[0]
    st_csrf, _, _ = await _send_door(
        "POST",
        "/pair",
        body_bytes=urlencode({"code": code1, "name": "Phone", "next": target}).encode("utf-8"),
    )
    assert st_csrf == 403

    # POST /pair with own Origin carries validated `next` through 303 redirect + SameSite=Lax cookie.
    st_ok, h_ok, _ = await _send_door(
        "POST",
        "/pair",
        headers=[(b"origin", b"http://100.64.0.2:8789")],
        body_bytes=urlencode({"code": code1, "name": "Phone", "next": target}).encode("utf-8"),
    )
    assert st_ok == 303
    assert h_ok["location"] == target
    assert "SameSite=Lax" in h_ok["set-cookie"]

    # Mutating /api request with valid cookie but foreign Origin is STILL refused 403.
    cookie_val = h_ok["set-cookie"].split(";", 1)[0].split("=", 1)[1]
    st_mut, _, _ = await _send_door(
        "POST",
        "/api/chat",
        headers=[
            (b"cookie", f"{PD.COOKIE}={cookie_val}".encode("latin-1")),
            (b"origin", b"https://evil.example"),
        ],
        body_bytes=b"{}",
    )
    assert st_mut == 403

    # POST /pair with malicious `next` falls back safely to /chat.
    for evil_next in ("https://evil.example/p", "//evil.example/p", "/settings", "/api/health"):
        code_n = door.codes.make()[0]
        st_e, h_e, _ = await _send_door(
            "POST",
            "/pair",
            headers=[(b"origin", b"http://100.64.0.2:8789")],
            body_bytes=urlencode({"code": code_n, "name": "Phone2", "next": evil_next}).encode("utf-8"),
        )
        assert st_e == 303
        assert h_e["location"] == "/chat", evil_next


def test_tailscale_ipv6_support_and_secure_target_revalidation(tmp_path, monkeypatch):
    # Tailscale IPv6 ULA prefix fd7a:115c:a1e0::/48 is allowed alongside 100.64.0.0/10.
    ts_v6 = "fd7a:115c:a1e0:1234::5"
    assert PN.allowed("100.64.1.2") is True
    assert PN.allowed(ts_v6) is True
    assert PN.allowed(f"[{ts_v6}]%tailscale0") is True
    assert PN.allowed("2001:db8::1") is False
    assert PN.allowed("fe80::1") is False
    assert PN.allowed("192.168.1.10") is False

    # pair_address and door_target bracket IPv6 literals cleanly.
    assert PN.pair_address(ts_v6, 8789) == f"http://[{ts_v6}]:8789/pair"
    assert PN.pair_address("100.64.1.2", 8789) == "http://100.64.1.2:8789/pair"
    assert PSEC.door_target(ts_v6, 8789) == f"http://[{ts_v6}]:8789"
    assert PSEC._serves_door({"proxies": {"pc.tail.ts.net:443": f"http://[{ts_v6}]:8789"}}, "pc.tail.ts.net", 8789)

    # tailscale_addresses includes IPv4 first, then IPv6, skipping loopback/link-local/LAN.
    import psutil

    fake_cards = {
        "tailscale0": [
            SimpleNamespace(address=f"{ts_v6}%tailscale0"),
            SimpleNamespace(address="100.64.0.7"),
            SimpleNamespace(address="fe80::1%tailscale0"),
        ],
        "eth0": [
            SimpleNamespace(address="192.168.1.50"),
            SimpleNamespace(address="127.0.0.1"),
        ],
    }
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: fake_cards)
    assert PN.tailscale_addresses() == ["100.64.0.7", ts_v6]

    # Re-validation of phone_secure_address.json detects stale target IP without deleting the record.
    PSEC.forget_cache()
    home = tmp_path / "home"
    home.mkdir()
    plat = SimpleNamespace(config=SimpleNamespace(home=str(home)))
    (home / PSEC.RECORD_FILE).write_text(
        json.dumps({"name": "pc.tail.ts.net", "port": 8789, "target": "http://100.64.0.2:8789"}),
        encoding="utf-8",
    )
    try:
        assert PSEC.recorded_name(plat, 8789) == "pc.tail.ts.net"
        # Live IP moved to 100.64.0.7 -> stale!
        res_stale = PSEC.revalidate_target(plat, live_ips=["100.64.0.7"])
        assert res_stale["valid"] is False and res_stale["stale_ip"] is True
        assert PSEC.recorded_name(plat, 8789) == ""
        assert PSEC.recorded(plat) is not None  # preserved for turn_off cleanup

        # Even if tailscale CLI is missing/unreadable, offer() must NOT pre-fill stale address!
        plat_with_door = SimpleNamespace(
            config=SimpleNamespace(home=str(home)),
            phone_door=SimpleNamespace(running=True, port=8789),
        )
        monkeypatch.setattr(PSEC, "find_program", lambda: "")
        offer_stale = PSEC.offer(plat_with_door)
        assert offer_stale["address"] == ""

        # Live IP matches again -> valid!
        res_ok = PSEC.revalidate_target(plat, live_ips=["100.64.0.2"])
        assert res_ok["valid"] is True and res_ok["stale_ip"] is False
        assert PSEC.recorded_name(plat, 8789) == "pc.tail.ts.net"
    finally:
        PSEC.forget_cache()

    # Dual-stack _bind works on an ephemeral port and closes cleanly.
    sock = PDOOR._bind(0)
    try:
        assert sock.family in (socket.AF_INET6, socket.AF_INET)
    finally:
        sock.close()


# =========================================================================== #
# 2. /events WS keepalive + Desktop Electron sleep/wake, Linux parity, IPC
# =========================================================================== #


def test_events_websocket_keepalive_ping_and_client_ping(tmp_path, monkeypatch):
    monkeypatch.setattr(system_routes, "_EVENTS_KEEPALIVE_S", 0.05)
    app = create_app(str(tmp_path / "home"))
    with TestClient(app) as client:
        with client.websocket_connect("/events") as ws:
            frame = json.loads(ws.receive_text())
            assert frame["type"] == "ping"
            assert "id" not in frame
            assert isinstance(frame["ts"], (int, float))

            ws.send_text(json.dumps({"type": "ping"}))
            reply = json.loads(ws.receive_text())
            # Either another keepalive ping or our explicit pong arrives next.
            if reply["type"] == "ping":
                reply = json.loads(ws.receive_text())
            assert reply["type"] == "pong"


@requires_node
def test_desktop_power_monitor_suspend_resume_and_events_ping_ignore(tmp_path):
    src = _read_lf(MAIN_JS)
    assert 'powerMonitor.on("suspend"' in src
    assert 'powerMonitor.on("resume"' in src

    out = _run_node_json(
        "\n".join(
            [
                "let shuttingDown = false, isQuitting = false, updateInstallInFlight = false;",
                "let _systemSuspended = false, _resumeGraceUntil = 0, _dwMissed = 2;",
                "const RESUME_WATCHDOG_GRACE_MS = 15000;",
                "let _daemonEventsStarted = true, _daemonEventsConnected = true, _daemonEventsAttempts = 0;",
                "let _daemonEventsForceReconnected = false;",
                "let _daemonEventsRetryTimer = null, _daemonEventsLastId = 'ev_42';",
                "const calls = [];",
                "let closedOld = false;",
                "let _daemonEventsWs = { close() { closedOld = true; } };",
                "const _daemonEventListeners = [(d) => calls.push(['event', d])];",
                "const _daemonEventConnectListeners = [() => calls.push(['onReconnectListener'])];",
                "const DAEMON_PORT = 8787; const authToken = 'tok_test';",
                "const DAEMON_EVENTS_RETRY_CAP_MS = 10000, DAEMON_EVENTS_RETRY_BASE_MS = 1000;",
                "function _scheduleDaemonEventsRetry() {}",
                "let createdWs = null;",
                "class FakeWS { constructor(url) { this.url = url; createdWs = this; } close() {} }",
                "global.WebSocket = FakeWS;",
                "let mainWin = { isDestroyed() { return false; }, webContents: { executeJavaScript(js) { calls.push(['mainWin', js]); return Promise.resolve(); } } };",
                "const popouts = new Map([['/chat', { isDestroyed() { return false; }, webContents: { executeJavaScript(js) { calls.push(['popout', js]); return Promise.resolve(); } } }]]);",
                "let quickAnswerWin = null;",
                "function desktopLog() {}",
                "const http = { request(opts) { calls.push(['http', opts.method, opts.path]); return { on() {}, setTimeout() {}, end() {} }; } };",
                _lift_js_block(src, "function daemonWatchdogPaused("),
                _lift_js_block(src, "function notifyWindowDaemonReady("),
                _lift_js_block(src, "function notifyAllWindowsDaemonReady("),
                _lift_js_block(src, "function kickPeerSyncOnResume("),
                _lift_js_block(src, "function _connectDaemonEvents("),
                _lift_js_block(src, "function reconnectDaemonEvents("),
                _lift_js_block(src, "function handlePowerSuspend("),
                _lift_js_block(src, "function handlePowerResume("),
                "handlePowerSuspend();",
                "const pausedOnSuspend = daemonWatchdogPaused();",
                "const missedAfterSuspend = _dwMissed;",
                "handlePowerResume();",
                "const pausedOnResumeGrace = daemonWatchdogPaused();",
                "const graceRemaining = _resumeGraceUntil - Date.now();",
                "if (createdWs && createdWs.onopen) createdWs.onopen();",
                "if (createdWs && createdWs.onmessage) createdWs.onmessage({ data: JSON.stringify({ type: 'ping', ts: 1 }) });",
                "const lastIdAfterPing = _daemonEventsLastId;",
                "console.log(JSON.stringify({ pausedOnSuspend, missedAfterSuspend, pausedOnResumeGrace, graceRemaining, closedOld, lastIdAfterPing, calls }));",
            ]
        ),
        tmp_path,
        "power_monitor_pin.js",
    )
    assert out["pausedOnSuspend"] is True
    assert out["missedAfterSuspend"] == 0
    assert out["pausedOnResumeGrace"] is True
    assert 10000 <= out["graceRemaining"] <= 15500
    assert out["closedOld"] is True
    assert out["lastIdAfterPing"] == "ev_42"
    assert ["onReconnectListener"] in out["calls"]
    assert not any(c[0] == "event" for c in out["calls"])
    assert ["http", "POST", "/peers/sync"] in out["calls"]
    assert any(c[0] == "mainWin" and "ij-service-ready" in c[1] for c in out["calls"])
    assert any(c[0] == "popout" and "ij-service-ready" in c[1] for c in out["calls"])


@requires_node
def test_desktop_linux_parity_pgroup_kill_proc_sweep_xdg_cache_and_before_quit(tmp_path):
    src = _read_lf(MAIN_JS)
    preload = _read_lf(PRELOAD_JS)

    # 1. spawnChild passes detached: process.platform !== "win32"
    spawn_fn = _lift_js_block(src, "function spawnChild(")
    assert 'detached: process.platform !== "win32"' in spawn_fn

    # 2. killChild on Linux signals process group (-pid) with bounded SIGKILL escalation
    kill_out = _run_node_json(
        "\n".join(
            [
                'Object.defineProperty(process, "platform", { value: "linux" });',
                "const signals = [];",
                "process.kill = (pid, sig) => { signals.push([pid, sig]); };",
                "const KILL_GRACE_MS = 20;",
                "function fileLogger() { return () => {}; }",
                "function desktopLog() {}",
                _lift_js_block(src, "function killChild("),
                "const child = { pid: 4321, exitCode: null, signalCode: null, kill(s) { signals.push(['child', s]); }, once() {} };",
                "killChild(child, 'daemon', 'quit');",
                "setTimeout(() => { console.log(JSON.stringify({ signals })); }, 60);",
            ]
        ),
        tmp_path,
        "linux_kill_pin.js",
    )
    assert kill_out["signals"][0] == [-4321, "SIGTERM"]
    assert [-4321, "SIGKILL"] in kill_out["signals"]

    # 3. Linux /proc own-folder orphan sweep picks own folder (incl. "(deleted)") and skips others
    sweep_out = _run_node_json(
        "\n".join(
            [
                'const path = require("path");',
                "const fs = {",
                "  readdirSync() { return ['101', '202', '303', '404', '505', 'self', 'cmdline']; },",
                "  readlinkSync(p) {",
                "    if (p.includes('101')) return '/opt/IronJarvis/resources/daemon/ironjarvis';",
                "    if (p.includes('202')) return '/opt/IronJarvis/resources/daemon/ironjarvis (deleted)';",
                "    if (p.includes('303')) return '/home/dev/other-repo/.venv/bin/ironjarvis';",
                "    if (p.includes('404')) return '/opt/IronJarvis/resources/daemon/ironjarvis';",
                "    throw Object.assign(new Error('EACCES'), { code: 'EACCES' });",
                "  },",
                "};",
                _lift_js_block(src, "function listLinuxDaemonProcesses("),
                _lift_js_block(src, "function pickLinuxOwnDaemonPids("),
                "const rows = listLinuxDaemonProcesses('/proc');",
                "const picked = pickLinuxOwnDaemonPids(rows, ['/opt/IronJarvis/resources/daemon'], 404, 101);",
                "const sigs = [];",
                "const LINUX_SWEEP_WAIT_MS = 80, LINUX_SWEEP_POLL_MS = 20;",
                "function codeHostHome() { return ''; } function codeHostRecord() { return { pid: 404 }; }",
                "function ownDaemonDirs() { return ['/opt/IronJarvis/resources/daemon']; }",
                "function knownDaemonPids() { return []; } function desktopLog() {}",
                "Object.defineProperty(process, 'pid', { value: 101 });",
                "process.kill = (pid, sig) => { sigs.push([pid, sig]); };",
                _lift_js_block(src, "function _sleepSyncMs("),
                _lift_js_block(src, "function sweepLinuxOrphanDaemons("),
                "sweepLinuxOrphanDaemons({ spareCodeHost: true });",
                "const sigsAtReturn = sigs.slice();",
                "console.log(JSON.stringify({ rows, picked, sigsAtReturn }));",
            ]
        ),
        tmp_path,
        "linux_proc_sweep_pin.js",
    )
    assert sweep_out["picked"] == [202]
    # Synchronous SIGTERM -> liveness poll -> SIGKILL before sweepLinuxOrphanDaemons returns,
    # while code host PID 404 is spared!
    assert sweep_out["sigsAtReturn"][0] == [-202, "SIGTERM"]
    assert [202, 0] in sweep_out["sigsAtReturn"]
    assert sweep_out["sigsAtReturn"][-1] == [-202, "SIGKILL"]
    assert not any(abs(p) == 404 for p, _s in sweep_out["sigsAtReturn"])

    # 4. findCachedInstaller reads XDG_CACHE_HOME on Linux and verifies sha512
    xdg = tmp_path / "xdg_cache"
    pending = xdg / "iron-jarvis-desktop-updater" / "pending"
    pending.mkdir(parents=True)
    appimage = pending / "Iron-Jarvis-1.807.0.AppImage"
    payload = b"fake-appimage-bytes"
    appimage.write_bytes(payload)
    digest = hashlib.sha512(payload).digest()
    import base64

    sha_b64 = base64.b64encode(digest).decode("ascii")
    (pending / "update-info.json").write_text(
        json.dumps({"fileName": appimage.name, "sha512": sha_b64}), encoding="utf-8"
    )
    cache_out = _run_node_json(
        "\n".join(
            [
                'const fs = require("fs"), path = require("path"), crypto = require("crypto");',
                'const UPDATE_PLATFORM = "linux";',
                f"process.env.XDG_CACHE_HOME = {json.dumps(str(xdg))};",
                'delete process.env.LOCALAPPDATA;',
                _lift_js_block(src, "function findCachedInstaller("),
                "const good = findCachedInstaller();",
                f"fs.writeFileSync({json.dumps(str(pending / 'update-info.json'))}, JSON.stringify({{ fileName: {json.dumps(appimage.name)}, sha512: 'BADHASH' }}));",
                "const corrupt = findCachedInstaller();",
                "console.log(JSON.stringify({ good, corrupt }));",
            ]
        ),
        tmp_path,
        "linux_cache_pin.js",
    )
    assert cache_out["good"] == str(appimage)
    assert cache_out["corrupt"] is None

    # 5. before-quit guards pendingUpdateInfo with cachedInstallerStateAsync()
    quit_guard_out = _run_node_json(
        "\n".join(
            [
                "let pendingUpdateInfo = { version: '1.807.0' };",
                "let _autoUpdater = { autoInstallOnAppQuit: true };",
                "let mode = 'corrupt';",
                "function desktopLog() {}",
                "async function cachedInstallerStateAsync() { return mode; }",
                _lift_js_block(src, "async function verifyPendingUpdateBeforeQuit("),
                "(async () => {",
                "  await verifyPendingUpdateBeforeQuit();",
                "  const afterCorrupt = { pending: pendingUpdateInfo, autoInstall: _autoUpdater.autoInstallOnAppQuit };",
                "  pendingUpdateInfo = { version: '1.807.0' }; _autoUpdater.autoInstallOnAppQuit = true; mode = 'ok';",
                "  await verifyPendingUpdateBeforeQuit();",
                "  const afterOk = { pending: pendingUpdateInfo, autoInstall: _autoUpdater.autoInstallOnAppQuit };",
                "  console.log(JSON.stringify({ afterCorrupt, afterOk }));",
                "})();",
            ]
        ),
        tmp_path,
        "quit_guard_pin.js",
    )
    assert quit_guard_out["afterCorrupt"] == {"pending": None, "autoInstall": False}
    assert quit_guard_out["afterOk"] == {"pending": {"version": "1.807.0"}, "autoInstall": True}

    # 6. Safe openFolder validation rejects UNC, files, relative paths, secrets folder, and allows real local dirs
    state_home = tmp_path / "state"
    (state_home / "secrets").mkdir(parents=True)
    ok_dir = tmp_path / "my_folder"
    ok_dir.mkdir()
    bad_file = ok_dir / "tool.exe"
    bad_file.write_bytes(b"MZ")
    folder_out = _run_node_json(
        "\n".join(
            [
                'const fs = require("fs"), path = require("path");',
                _lift_js_block(src, "function validateOpenFolderPath("),
                f"const home = {json.dumps(str(state_home))};",
                "console.log(JSON.stringify({",
                f"  okDir: validateOpenFolderPath({json.dumps(str(ok_dir))}, home).ok,",
                f"  exeFile: validateOpenFolderPath({json.dumps(str(bad_file))}, home).ok,",
                f"  secretsDir: validateOpenFolderPath({json.dumps(str(state_home / 'secrets'))}, home).ok,",
                "  unc: validateOpenFolderPath('\\\\\\\\server\\\\share', home).ok,",
                "  rel: validateOpenFolderPath('relative/dir', home).ok,",
                "  nul: validateOpenFolderPath('/tmp/a\\0b', home).ok,",
                "  winRootRel: (() => { const orig = process.platform; Object.defineProperty(process, 'platform', { value: 'win32', configurable: true }); const r = validateOpenFolderPath('/Windows', home).ok; Object.defineProperty(process, 'platform', { value: orig, configurable: true }); return r; })(),",
                "  symlinkedStateHomeSecrets: (() => { const realHome = fs.realpathSync(home); const origReal = fs.realpathSync; fs.realpathSync = (p) => (p === '/sym/state' ? realHome : origReal(p)); const r = validateOpenFolderPath(path.join(realHome, 'secrets'), '/sym/state').ok; fs.realpathSync = origReal; return r; })(),",
                "}));",
            ]
        ),
        tmp_path,
        "open_folder_pin.js",
    )
    assert folder_out == {
        "okDir": True,
        "exeFile": False,
        "secretsDir": False,
        "unc": False,
        "rel": False,
        "nul": False,
        "winRootRel": False,
        "symlinkedStateHomeSecrets": False,
    }
    for channel in ("shell:openCustomTools", "shell:openFolder", "shell:quickAskShortcut"):
        assert f'ipcMain.handle("{channel}"' in src
        assert f'ipcRenderer.invoke("{channel}"' in preload


# =========================================================================== #
# 3. Peers: live hosts, PATCH /peers/{name}/address, link diagnostics, sync
# =========================================================================== #


def test_live_lan_and_tailscale_hosts_filters_strictly_and_caches(monkeypatch):
    import psutil

    PS.forget_live_hosts_cache()
    now_box = [100.0]
    probe_calls = {"n": 0}
    monkeypatch.setattr(PS, "_live_hosts_clock", lambda: now_box[0])
    monkeypatch.setattr(PS, "_verified_tailscale_dns_name", lambda: "desk.tail123.ts.net")

    def _fake_if_addrs() -> dict[str, list[Any]]:
        probe_calls["n"] += 1
        return {
            "eth0": [
                SimpleNamespace(address="192.168.1.44"),
                SimpleNamespace(address="10.20.30.40"),
                SimpleNamespace(address="172.16.5.6"),
                SimpleNamespace(address="8.8.8.8"),  # public IPv4 -> excluded
                SimpleNamespace(address="169.254.1.9"),  # link-local -> excluded
            ],
            "lo": [
                SimpleNamespace(address="127.0.0.1"),
                SimpleNamespace(address="::1"),
            ],
            "tailscale0": [
                SimpleNamespace(address="100.64.2.3"),
                SimpleNamespace(address="fd7a:115c:a1e0::9%tailscale0"),
                SimpleNamespace(address="2001:db8::9"),  # public IPv6 -> excluded
                SimpleNamespace(address="fe80::2%tailscale0"),  # link-local -> excluded
            ],
        }

    monkeypatch.setattr(psutil, "net_if_addrs", _fake_if_addrs)
    try:
        hosts = PS.live_lan_and_tailscale_hosts()
        assert hosts == frozenset(
            {
                "192.168.1.44",
                "10.20.30.40",
                "172.16.5.6",
                "100.64.2.3",
                "fd7a:115c:a1e0::9",
                "desk.tail123.ts.net",
            }
        )
        assert probe_calls["n"] == 1
        # Cached within TTL
        now_box[0] = 105.0
        assert PS.live_lan_and_tailscale_hosts() == hosts
        assert probe_calls["n"] == 1
        # Force refresh bypasses TTL
        PS.live_lan_and_tailscale_hosts(force_refresh=True)
        assert probe_calls["n"] == 2
        # Expired TTL re-probes
        now_box[0] = 130.0
        PS.live_lan_and_tailscale_hosts()
        assert probe_calls["n"] == 3

        # this_computers_addresses stays empty when LAN access is off & allowlist empty
        monkeypatch.delenv("IRONJARVIS_HOST_ALLOWLIST", raising=False)
        monkeypatch.delenv("IRONJARVIS_LAN_ACCESS", raising=False)
        assert PS.this_computers_addresses(8787) == []

        # When IRONJARVIS_LAN_ACCESS=1, live LAN + Tailscale hosts are included
        monkeypatch.setenv("IRONJARVIS_LAN_ACCESS", "1")
        addrs = PS.this_computers_addresses(8787)
        assert "192.168.1.44:8787" in addrs
        assert "100.64.2.3:8787" in addrs
        assert "[fd7a:115c:a1e0::9]:8787" in addrs
        assert "desk.tail123.ts.net:8787" in addrs
    finally:
        PS.forget_live_hosts_cache()

    # Tailscale .ts.net HTTPS defaults to port 443 (no :8787 appended), while others keep :8787.
    assert PS.normalize_address("https://desk.tail123.ts.net") == "https://desk.tail123.ts.net"
    assert PS.normalize_address("https://desk.tail123.ts.net:8443") == "https://desk.tail123.ts.net:8443"
    assert PS.normalize_address("https://desk.example.test") == "https://desk.example.test:8787"


async def test_patch_peer_address_proves_token_and_preserves_switches_and_folders(tmp_path, monkeypatch):
    from iron_jarvis.agents.remote import RemoteAgentRegistry

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    store = PS.store_for(platform)
    folder = tmp_path / "shared_records"
    folder.mkdir()
    code_folder = tmp_path / "shared_code"
    code_folder.mkdir()

    peer = store.add(
        name="Desk",
        their_name="Desk",
        address="http://192.168.1.10:8787",
        in_token="in_token_placeholder_0123456789abcdef",
        out_token="out_token_placeholder_0123456789abcdef",
        my_address="http://192.168.1.5:8787",
    )
    store.set_allows(
        peer.id,
        {
            "may_send_tasks": True,
            "may_use_models": True,
            "may_code": True,
            "record_folders": [str(folder)],
            "code_folders": [str(code_folder)],
        },
    )
    store.set_send_queued(peer.id, True)

    checked: list[tuple[str, str]] = []

    async def _fake_check(address: str, token: str) -> dict[str, Any]:
        checked.append((address, token))
        if address == "http://192.168.1.99:8787":
            raise PL.LinkFailed("That computer no longer knows this one.", 401)
        return {"allows": ["may_send_tasks", "may_use_models"], "older": False}

    monkeypatch.setattr(PL, "check", _fake_check)
    monkeypatch.setattr(MR, "sync_later", lambda *_a, **_k: None)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    ) as ac:
        # 0. SSRF / token-exfiltration guard: public IPs, loopback, link-local/metadata,
        #    obfuscated numeric/octal/hex IPs, and public domains MUST fail 400 with ZERO L.check calls!
        ssrf_targets = [
            "8.8.8.8",
            "[2001:db8::1]:8787",
            "[::ffff:8.8.8.8]:8787",
            "169.254.169.254",
            "[fe80::1]:8787",
            "127.0.0.1",
            "localhost",
            "[::1]:8787",
            "2130706433",
            "0x7f000001",
            "0177.0.0.1",
            "https://evil.example.com",
            "http://evil.example.com:8787",
        ]
        for bad_addr in ssrf_targets:
            r_ssrf = await ac.patch("/peers/Desk/address", json={"address": bad_addr})
            assert r_ssrf.status_code == 400, (bad_addr, r_ssrf.status_code, r_ssrf.text)
        assert checked == [], f"SSRF targets must never trigger L.check: {checked}"

        # 1. Failed proof on a valid LAN IP leaves address and remote URL completely untouched.
        r_fail = await ac.patch("/peers/Desk/address", json={"address": "192.168.1.99:8787"})
        assert r_fail.status_code == 409
        still = store.get("Desk")
        assert still is not None and still.address == "http://192.168.1.10:8787"

        # 2. Proven Tailscale .ts.net HTTPS address updates PeerRecord + RemoteAgentRecord
        #    WITHOUT wiping switches, record_folders, code_folders, may_code, tokens, or send_queued!
        r_ok = await ac.patch("/peers/Desk/address", json={"address": "https://desk.tail123.ts.net"})
        assert r_ok.status_code == 200, r_ok.text
        data = r_ok.json()
        assert data["ok"] is True
        assert data["peer"]["address"] == "https://desk.tail123.ts.net"
        assert checked[-1] == ("https://desk.tail123.ts.net", "out_token_placeholder_0123456789abcdef")

        updated = store.get("Desk")
        assert updated is not None
        assert updated.address == "https://desk.tail123.ts.net"
        allows = store.allows(updated)
        assert allows["may_send_tasks"] is True
        assert allows["may_use_models"] is True
        assert allows["may_code"] is True
        assert allows["record_folders"] == [str(folder.resolve())]
        assert allows["code_folders"] == [str(code_folder.resolve())]
        assert updated.send_queued is True
        assert store.out_token(updated) == "out_token_placeholder_0123456789abcdef"

        rem = RemoteAgentRegistry(platform.engine).get("Desk")
        assert rem is not None
        assert rem.base_url == "https://desk.tail123.ts.net/agents/task-door/task"
        assert rem.secret_name == updated.out_secret

        # Private LAN hostnames (.local, .lan, .home.arpa) and Tailscale IPv6 also pass validation.
        for valid_addr in ("desk.local:8787", "desk.lan:8787", "desk.home.arpa:8787", "[fd7a:115c:a1e0::5]:8787"):
            r_v = await ac.patch("/peers/Desk/address", json={"address": valid_addr})
            assert r_v.status_code == 200, (valid_addr, r_v.status_code, r_v.text)

    # 3. Route is PC-only on paired phones.
    matcher = PA.RouteMatcher(app)
    for m, p in (("PATCH", "/peers/Desk/address"), ("POST", "/peers/sync")):
        verdict, body = PA.verdict(matcher, "http", m, p)
        assert verdict == "refused" and body is not None


def test_peer_link_unreached_classifies_timeout_refused_dns_tls():
    ct = PL._unreached("http://192.168.1.20:8787", httpx.ConnectTimeout("timed out"), False, 6.0)
    assert ct.kind == "connect_timeout" and ct.timed_out is True and "firewall" in ct.words.lower()

    rt = PL._unreached("http://192.168.1.20:8787", TimeoutError("read"), True, 6.0)
    assert rt.kind == "timeout" and rt.timed_out is True and "did not answer within 6 seconds" in rt.words

    refused_exc = httpx.ConnectError("connect failed")
    refused_exc.__cause__ = ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
    ref = PL._unreached("http://192.168.1.20:8787", refused_exc, False, 6.0)
    assert ref.kind == "refused" and "refused the connection" in ref.words.lower()

    dns_exc = httpx.ConnectError("lookup failed")
    dns_exc.__cause__ = socket.gaierror(11001, "getaddrinfo failed")
    dns = PL._unreached("http://unknown-host:8787", dns_exc, False, 6.0)
    assert dns.kind == "dns" and "name lookup failed" in dns.words.lower()

    tls_exc = httpx.ConnectError("tls failed")
    tls_exc.__cause__ = ssl.SSLError("CERTIFICATE_VERIFY_FAILED")
    tls = PL._unreached("https://desk.tail.ts.net", tls_exc, False, 6.0)
    assert tls.kind == "tls" and "tls" in tls.words.lower()

    generic = PL._unreached("http://10.0.0.9:8787", httpx.ConnectError("not reachable"), False, 6.0)
    assert generic.kind == "unreached" and "No computer answered at http://10.0.0.9:8787" in generic.words


async def test_peer_wake_sync_debounce_lazy_resync_and_route(tmp_path, monkeypatch):
    now_box = [1000.0]
    sync_calls: list[str] = []
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])

    async def _fake_sync(d: Any, peer_name: str | None = None) -> dict[str, str]:
        sync_calls.append(peer_name or "*")
        return {"Desk": "shared"}

    monkeypatch.setattr(MR, "sync", _fake_sync)

    d = SimpleNamespace()
    # First wake sync runs
    r1 = await MR.sync_on_wake(d)
    assert r1 == {"Desk": "shared"} and len(sync_calls) == 1
    # Second wake inside WAKE_DEBOUNCE_S is debounced
    now_box[0] = 1002.0
    r2 = await MR.sync_on_wake(d)
    assert r2 == {} and len(sync_calls) == 1
    # force=True bypasses debounce
    r3 = await MR.sync_on_wake(d, force=True)
    assert r3 == {"Desk": "shared"} and len(sync_calls) == 2

    # Lazy 60s re-probe helper respects LAZY_RESYNC_TTL_S
    scheduled: list[int] = []
    monkeypatch.setattr(MR, "sync_later", lambda *_a, **_k: scheduled.append(1))
    now_box[0] = 1030.0
    assert MR.maybe_resync_later(d) is False
    now_box[0] = 1065.0
    assert MR.maybe_resync_later(d) is True and len(scheduled) == 1
    assert MR.maybe_resync_later(d) is False

    # POST /peers/sync route invokes sync_on_wake + phone_door.revalidate_secure
    app = create_app(str(tmp_path / "home"))
    reval_calls: list[int] = []

    class _FakeDoor:
        async def revalidate_secure(self) -> dict[str, Any]:
            reval_calls.append(1)
            return {"valid": True}

    app.state.platform.phone_door = _FakeDoor()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    ) as ac:
        resp = await ac.post("/peers/sync", json={"force": True})
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert len(reval_calls) == 1


# =========================================================================== #
# 4. Chrome add-on reliability, recent_errors, Linux managed browser host
# =========================================================================== #


def test_browser_status_forwards_recent_errors_and_closes_stale_socket(tmp_path, monkeypatch):
    monkeypatch.setattr(browser_routes, "KEEPALIVE_S", 0.08)

    class _FakeCfg:
        browser_access = "interactive"

    store = PairingStore(open_db(tmp_path / "browser.db"))
    backend = ExtensionBackend()
    backend.note_error("sample browser drop 1")
    runtime = BrowserRuntime(backend=backend, config=_FakeCfg(), pairing=store)
    app = FastAPI()
    browser_routes.register(app, SimpleNamespace(platform=SimpleNamespace(browser=runtime)))

    with TestClient(app) as client:
        st0 = client.get("/browser/status").json()
        assert isinstance(st0["recent_errors"], list) and len(st0["recent_errors"]) == 1
        assert st0["recent_errors"][0]["detail"] == "sample browser drop 1"

        # Pair a socket and stay silent (send NO browser.pong) -> daemon closes after ~2.5x KEEPALIVE_S.
        origin = "chrome-extension://ironjarvis-dev"
        with client.websocket_connect("/browser/ws?pairing=1", headers={"Origin": origin}) as ws:
            req = ws.receive_json()
            assert req["type"] == BP.FRAME_PAIRING_REQUIRED
            ws.send_json(BP.pairing_ack_frame(req["request_id"]))
            pr = client.post("/browser/pair", json={"request_id": req["request_id"]})
            assert pr.status_code == 200
            assert ws.receive_json()["type"] == BP.FRAME_PAIRED
            assert ws.receive_json()["type"] == BP.FRAME_READY
            # Read pings until the server closes the silent socket past 2.5x KEEPALIVE_S.
            closed = False
            for _ in range(10):
                try:
                    frame = ws.receive_json()
                    assert frame["type"] == BP.FRAME_PING
                except Exception:
                    closed = True
                    break
            assert closed, "daemon must close a silent paired browser socket past 2.5x KEEPALIVE_S"

        st1 = client.get("/browser/status").json()
        assert any("keepalive" in row["detail"].lower() for row in st1["recent_errors"])


@requires_node
def test_chrome_addon_staleness_active_false_reconcile_and_protocol_open(tmp_path):
    # Bundle our TS modules into testable ESM/CJS via esbuild (installed in extensions/chrome).
    esbuild_js = ADDON_DIR / "node_modules" / "esbuild" / "lib" / "main.js"
    assert esbuild_js.is_file(), "extensions/chrome node_modules missing; run pnpm install"

    out = _run_node_json(
        f"""
const esbuild = require({json.dumps(str(esbuild_js))});
const path = require("path");
const root = {json.dumps(str(ADDON_DIR))};

async function load(entry, defines = {{}}) {{
  const res = await esbuild.build({{
    entryPoints: [path.join(root, entry)],
    bundle: true,
    write: false,
    format: "cjs",
    platform: "node",
    define: {{
      __IJ_DAEMON_WS__: JSON.stringify("ws://127.0.0.1:8787/browser/ws"),
      __IJ_JARVIS_URL__: JSON.stringify("http://127.0.0.1:8788/computeruse"),
      ...defines,
    }},
  }});
  const mod = {{ exports: {{}} }};
  const fn = new Function("require", "module", "exports", res.outputFiles[0].text);
  fn(require, mod, mod.exports);
  return mod.exports;
}}

(async () => {{
  // Fake browser globals
  global.chrome = {{
    runtime: {{
      id: "ext_test",
      getManifest: () => ({{ version: "1.806.1" }}),
      onMessage: {{ addListener() {{}} }},
      onStartup: {{ addListener() {{}} }},
      onInstalled: {{ addListener() {{}} }},
      sendMessage: () => Promise.resolve({{}}),
      getURL: (p) => "chrome-extension://ext_test/" + p,
    }},
    storage: {{
      local: {{ get: async () => ({{ "ij.browser.pairing_token": "tok_1" }}), set: async () => {{}}, remove: async () => {{}} }},
      session: {{ get: async () => ({{ "ij.browser.session": "sess_1" }}), set: async () => {{}} }},
    }},
    tabs: {{
      _created: [],
      async create(opts) {{
        this._created.push(opts);
        if (this._failProtocol && String(opts.url).startsWith("ironjarvis://")) throw new Error("scheme blocked");
        return {{ id: 42 }};
      }},
      async query() {{ return []; }},
      onActivated: {{ addListener() {{}} }},
      onRemoved: {{ addListener() {{}} }},
      onUpdated: {{ addListener() {{}} }},
    }},
    downloads: {{ onChanged: {{ addListener() {{}} }}, onCreated: {{ addListener() {{}} }} }},
    permissions: {{ contains: async () => true, onAdded: {{ addListener() {{}} }}, onRemoved: {{ addListener() {{}} }} }},
    sidePanel: {{ setPanelBehavior: async () => {{}} }},
    commands: {{ onCommand: {{ addListener() {{}} }} }},
  }};
  const transcriptChildren = [];
  const fakeTranscript = {{
    appendChild(node) {{ transcriptChildren.push(node); return node; }},
    querySelector(sel) {{ return transcriptChildren.find((n) => n.className === "turn" || n.className === "work") || null; }},
    querySelectorAll(sel) {{ return transcriptChildren.filter((n) => n.className === "turn" || n.className === "work"); }},
    scrollTo() {{}},
    scrollHeight: 0,
    scrollTop: 0,
    clientHeight: 0,
  }};
  global.document = {{
    body: {{ dataset: {{}} }},
    getElementById: (id) => (id === "transcript" ? fakeTranscript : null),
    createElement(tag) {{
      const node = {{
        tagName: tag.toUpperCase(),
        className: "",
        dataset: {{}},
        textContent: "",
        remove() {{
          const idx = transcriptChildren.indexOf(node);
          if (idx >= 0) transcriptChildren.splice(idx, 1);
        }},
      }};
      return node;
    }},
    addEventListener() {{}},
  }};
  global.window = {{ addEventListener() {{}} }};

  // Fake WebSocket to verify staleness timer + active:false handling
  let lastWs = null;
  class FakeWS {{
    constructor(url) {{
      this.url = url;
      this.readyState = 1;
      this.sent = [];
      this.closedWith = null;
      this._listeners = {{}};
      lastWs = this;
      setTimeout(() => this._emit("open", {{}}), 5);
    }}
    addEventListener(ev, cb) {{ (this._listeners[ev] ||= []).push(cb); }}
    _emit(ev, payload) {{ for (const cb of this._listeners[ev] || []) cb(payload); }}
    send(d) {{ this.sent.push(d); }}
    close(code, reason) {{
      this.readyState = 3;
      this.closedWith = [code, reason];
      this._emit("close", {{ code, reason }});
    }}
  }}
  FakeWS.OPEN = 1;
  FakeWS.CONNECTING = 0;
  global.WebSocket = FakeWS;

  const sockMod = await load("src/bridge/socket.ts");
  const panelMod = await load("src/sidepanel/sidepanel.ts");
  const bgMod = await load("src/background/index.ts");

  // 1. active:false -> BridgeStatus.active === false & neutral "Browser access is off"
  const bridge = new sockMod.BridgeSocket({{
    dispatcher: {{ pending: 0, dispatch: async () => ({{}}) }},
    hostPermission: async () => true,
    onDirective: async () => ({{}}),
    extensionId: "ext_test",
    extensionVersion: "1.806.1",
    stalenessMs: 40,
  }});
  await bridge.start();
  await new Promise((r) => setTimeout(r, 15));
  lastWs._emit("message", {{ data: JSON.stringify({{ type: "browser.ready", active: false, access: "off" }}) }});
  const inactiveStatus = bridge.status();
  const inactiveDescribed = panelMod.describe(inactiveStatus);

  // 2. Keepalive staleness deadline closes silent socket with 4000
  await new Promise((r) => setTimeout(r, 65));
  const timedOutClose = lastWs.closedWith;
  await bridge.suspend();

  // 3. paintHistory reconciliation decision + live DOM check: notice survives reconcile
  //    and live bubbles / PANEL_EVENT_RESET do NOT inflate lastPaintedTurns!
  const recSameTab = panelMod.shouldReconcileHistory({{
    hasExistingNodes: true, needsSync: false, incomingTurns: 2, paintedTurns: 2,
    incomingLiveSig: "", paintedLiveSig: "", currentlyRunning: false,
  }});
  const recReconnect = panelMod.shouldReconcileHistory({{
    hasExistingNodes: true, needsSync: true, incomingTurns: 2, paintedTurns: 2,
    incomingLiveSig: "", paintedLiveSig: "", currentlyRunning: false,
  }});
  const recMissedTurn = panelMod.shouldReconcileHistory({{
    hasExistingNodes: true, needsSync: false, incomingTurns: 4, paintedTurns: 2,
    incomingLiveSig: "", paintedLiveSig: "", currentlyRunning: false,
  }});

  // Drive applyPanelEvent("history", ...) with BOTH notice + turns + live
  // on an already-populated transcript so `hasExisting === true` runs `clearTranscript()`.
  panelMod.applyPanelEvent("history", {{
    turns: [{{ role: "user", text: "Old" }}],
  }});
  panelMod.applyPanelEvent("history", {{
    notice: "Previous conversation was reset.",
    turns: [{{ role: "user", text: "Hi" }}, {{ role: "assistant", text: "Hello" }}],
    live: {{ question: "In progress?", answer: "Working..." }},
  }});
  const noticeKept = transcriptChildren.some((n) => n.dataset.who === "tool" && n.textContent === "Previous conversation was reset.");
  const turnsCountWithLive = panelMod._historyDebugState().lastPaintedTurns;

  // PANEL_EVENT_DELTA + PANEL_EVENT_RESET must not inflate lastPaintedTurns
  panelMod.applyPanelEvent("done", {{}});
  panelMod.applyPanelEvent("delta", {{ text: "draft" }});
  panelMod.applyPanelEvent("reset", {{}});
  const turnsCountAfterReset = panelMod._historyDebugState().lastPaintedTurns;

  // 4. Open Jarvis prefers ironjarvis://computeruse, falls back on error or dev override port
  const protoOk = await bgMod.openJarvisDesktopProtocol("http://127.0.0.1:8788/computeruse");
  const protoDev = await bgMod.openJarvisDesktopProtocol("http://127.0.0.1:8798/computeruse");
  global.chrome.tabs._failProtocol = true;
  const protoFallback = await bgMod.openJarvisDesktopProtocol("http://127.0.0.1:8788/computeruse");

  console.log(JSON.stringify({{
    stalenessMs: sockMod.STALENESS_DEADLINE_MS,
    inactiveActive: inactiveStatus.active,
    inactiveDescribed,
    timedOutClose,
    recSameTab,
    recReconnect,
    recMissedTurn,
    noticeKept,
    turnsCountWithLive,
    turnsCountAfterReset,
    protoOk,
    protoDev,
    protoFallback,
    createdUrls: global.chrome.tabs._created.map((c) => c.url),
  }}));
  process.exit(0);
}})();
""",
        tmp_path,
        "addon_pin.js",
    )

    assert out["stalenessMs"] == 50000
    assert out["inactiveActive"] is False
    assert out["inactiveDescribed"]["word"] == "Browser access is off"
    assert out["inactiveDescribed"]["tone"] == "off"
    assert out["timedOutClose"] == [4000, "keepalive timeout"]
    assert out["recSameTab"] is False
    assert out["recReconnect"] is True
    assert out["recMissedTurn"] is True
    assert out["noticeKept"] is True
    assert out["turnsCountWithLive"] == 2
    assert out["turnsCountAfterReset"] == 2
    assert out["protoOk"] == {"tab_id": 42, "reused": False}
    assert out["protoDev"] is None
    assert out["protoFallback"] is None
    assert out["createdUrls"] == ["ironjarvis://computeruse", "ironjarvis://computeruse"]


def test_edge_host_windows_edge_only_linux_chromium_fallback_and_pgroup_kill(monkeypatch):
    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")

    # 1. Windows: Edge ONLY (D-07.2); Chrome alone is NOT picked on Windows.
    monkeypatch.setattr(edge_host.sys, "platform", "win32")
    monkeypatch.setattr(doctor, "_browser_candidates", lambda: [r"C:\Program Files\Google\Chrome\Application\chrome.exe"])
    monkeypatch.setattr(edge_host.os.path, "isfile", lambda p: True)
    assert edge_host.edge_executable() == ""

    # 2. Linux: Edge FIRST when both Edge and Chrome exist; falls back to Chrome/Chromium when Edge is absent.
    monkeypatch.setattr(edge_host.sys, "platform", "linux")
    monkeypatch.setattr(
        doctor,
        "_browser_candidates",
        lambda: ["/usr/bin/microsoft-edge", "/usr/bin/google-chrome", "/usr/bin/chromium"],
    )
    existing = {"/usr/bin/microsoft-edge", "/usr/bin/google-chrome"}
    monkeypatch.setattr(edge_host.os.path, "isfile", lambda p: str(p) in existing)
    monkeypatch.setattr(edge_host.shutil, "which", lambda _n: None)
    assert edge_host.edge_executable() == "/usr/bin/microsoft-edge"

    existing.remove("/usr/bin/microsoft-edge")
    assert edge_host.edge_executable() == "/usr/bin/google-chrome"

    existing.clear()
    existing.add("/usr/bin/chromium")
    assert edge_host.edge_executable() == "/usr/bin/chromium"

    # 3. Linux process-group kill signals pgid (SIGTERM then SIGKILL) without signaling own pgrp.
    killed_groups: list[tuple[int, int]] = []
    monkeypatch.setattr(edge_host.os, "killpg", lambda pgid, sig: killed_groups.append((pgid, sig)), raising=False)
    monkeypatch.setattr(edge_host.os, "getpgrp", lambda: 1000, raising=False)
    procs = edge_host.EdgeProcesses()
    procs.pgid = 5555
    procs.kill()
    assert (5555, signal.SIGTERM) in killed_groups
    if hasattr(signal, "SIGKILL"):
        assert (5555, signal.SIGKILL) in killed_groups

    # Never signals our own process group!
    killed_groups.clear()
    procs_self = edge_host.EdgeProcesses()
    procs_self.pgid = 1000
    procs_self.kill()
    assert killed_groups == []
