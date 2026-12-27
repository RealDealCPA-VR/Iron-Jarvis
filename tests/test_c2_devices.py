"""Cycle 2 Track 2C (`doer-c2-devices`) — Cross-Device, Phone, Peer, Desktop & Bridge tests.

Covers all 12 Cycle 2 verified findings (NEVER imports extensions/chrome/node_modules):
1.  C2-05 (P0): Single-flight lock + cooldown + skipping Tailscale DNS on IP/arrival
                checks in `peers/store.py` & `daemon/auth.py` (blocks unauthenticated DoS).
2.  C2-22 (P1): Synchronous `fh.close()` + BackgroundTask + ASGI teardown cleanup on
                aborted/unstarted phone deliverable downloads (`daemon/routes/phone.py`).
3.  C2-23 (P1): IPv6 bracketing in `phone/links.py:door_address()` sharing
                `phone/network.py:http_origin()`.
4.  C2-24 (P1): `desktop/main.js` `handlePowerResume()` CustomEvent `{reason: "resume"}`
                and 65s stale-socket watchdog in `_connectDaemonEvents` (reset on ping).
5.  C2-25 (P1): Source-contract pin for `extensions/chrome` `open_jarvis` eliminating
                blank `ironjarvis://` tabs (runtime tested in `c2-addon-bridge.test.ts`).
6.  C2-26 (P1): Source-contract pin for `extensions/chrome` sidepanel `active: false -> true`
                resync and hiding Grant button while off (runtime in `c2-addon-bridge.test.ts`).
7.  C2-27 (P1): Linux `/proc/<pid>/stat` zombie `Z` check (no 1s spin), detached
                `dashboardProc` synchronous quit/update teardown, AppImage `--root` + PID
                record orphan matching in `desktop/main.js`.
8.  C2-28 (P1): `findCachedInstaller()` requiring non-empty `sha512`, basename/containment
                validation, and returning `null` on Linux (`UPDATE_PLATFORM === "linux"`).
9.  C2-32 (P1): `_read_session_deliverables` reading `str` + `dict` `documents`,
                `checked["checks"]` (`label`/`said`), `size_bytes` alongside `size`, and
                keeping `local_only` flagged + 403 fail-closed on download.
10. C2-48 (P2): `lanAddresses()` including Tailscale IPv6 (`fd7a:115c:a1e0::/48`) and
                `daemonNetwork(true, [])` keeping `IRONJARVIS_LAN_ACCESS=1` + `0.0.0.0`.
11. C2-49 (P2): `kickPeerSyncOnResume()` 3.5s delay + 10s timeout + retry in `desktop/main.js`
                and worker-thread-safe `maybe_resync_later()` in `peers/model_relay.py`.
12. C2-50 (P2): `PhoneDoor._no_cookie` preserving `&next=` alongside `?why=idle`/`?why=off`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon import auth as DA
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import phone as phone_routes
from iron_jarvis.peers import model_relay as MR
from iron_jarvis.peers import store as PS
from iron_jarvis.phone import devices as PD
from iron_jarvis.phone import door as PDOOR
from iron_jarvis.phone import links as PLINKS
from iron_jarvis.phone import network as PN
from iron_jarvis.phone import secure as PSEC

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = REPO_ROOT / "desktop" / "main.js"
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"

HAS_NODE = shutil.which("node") is not None
requires_node = pytest.mark.skipif(not HAS_NODE, reason="node is required to execute JS pins")

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift_js_block(src: str, header: str) -> str:
    start = src.index(header)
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
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"node failed ({proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    assert lines, f"no JSON output from node:\nSTDERR:\n{proc.stderr}"
    return json.loads(lines[-1])


# =========================================================================== #
# 1. C2-05 (P0): Single-flight + cooldown + skipping Tailscale DNS on IPs
# =========================================================================== #


def test_c2_05_single_flight_and_cooldown_coalesces_concurrent_force_refreshes(monkeypatch):
    import psutil

    PS.forget_live_hosts_cache()
    now_box = [100.0]
    counts = {"psutil": 0, "ts_dns": 0}
    count_lock = threading.Lock()
    monkeypatch.setattr(PS, "_live_hosts_clock", lambda: now_box[0])

    def _slow_if_addrs() -> dict[str, list[Any]]:
        time.sleep(0.05)
        with count_lock:
            counts["psutil"] += 1
        return {
            "eth0": [SimpleNamespace(address="192.168.1.44")],
            "tailscale0": [SimpleNamespace(address="100.64.2.3")],
        }

    def _slow_ts_dns() -> str:
        time.sleep(0.05)
        with count_lock:
            counts["ts_dns"] += 1
        return "desk.tail123.ts.net"

    monkeypatch.setattr(psutil, "net_if_addrs", _slow_if_addrs)
    monkeypatch.setattr(PS, "_verified_tailscale_dns_name", _slow_ts_dns)

    try:
        # 12 concurrent force_refresh=True callers coalesce into ONE psutil + ONE ts_dns call.
        with ThreadPoolExecutor(max_workers=12) as pool:
            futs = [pool.submit(PS.live_lan_and_tailscale_hosts, force_refresh=True) for _ in range(12)]
            results = [f.result() for f in futs]
        assert all("desk.tail123.ts.net" in r and "192.168.1.44" in r for r in results)
        assert counts["psutil"] == 1
        assert counts["ts_dns"] == 1

        # Subsequent force_refresh calls inside MIN_FORCE_REFRESH_INTERVAL_S return cached snapshot.
        now_box[0] = 100.0 + PS.MIN_FORCE_REFRESH_INTERVAL_S - 0.1
        for _ in range(10):
            PS.live_lan_and_tailscale_hosts(force_refresh=True)
        assert counts["psutil"] == 1
        assert counts["ts_dns"] == 1

        # Past cooldown, force_refresh genuinely refreshes again.
        now_box[0] = 100.0 + PS.MIN_FORCE_REFRESH_INTERVAL_S + 0.2
        PS.live_lan_and_tailscale_hosts(force_refresh=True)
        assert counts["psutil"] == 2
        assert counts["ts_dns"] == 2
    finally:
        PS.forget_live_hosts_cache()


async def test_c2_05_unauthenticated_rejected_host_flood_does_not_amplify_tailscale(monkeypatch):
    import psutil

    PS.forget_live_hosts_cache()
    monkeypatch.setenv("IRONJARVIS_LAN_ACCESS", "1")
    monkeypatch.delenv("IRONJARVIS_HOST_ALLOWLIST", raising=False)
    now_box = [500.0]
    counts = {"psutil": 0, "ts_dns": 0}
    monkeypatch.setattr(PS, "_live_hosts_clock", lambda: now_box[0])

    def _fake_if_addrs() -> dict[str, list[Any]]:
        counts["psutil"] += 1
        return {
            "eth0": [SimpleNamespace(address="192.168.1.10")],
            "tailscale0": [SimpleNamespace(address="100.64.0.5")],
        }

    def _fake_ts_dns() -> str:
        counts["ts_dns"] += 1
        return "real.tail123.ts.net"

    monkeypatch.setattr(psutil, "net_if_addrs", _fake_if_addrs)
    monkeypatch.setattr(PS, "_verified_tailscale_dns_name", _fake_ts_dns)

    async def _inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    mw = DA.HostOriginGuardMiddleware(_inner)

    async def _send_req(host: str, server_ip: str = "192.168.1.10") -> int:
        sent: list[dict[str, Any]] = []
        scope = {
            "type": "http",
            "path": "/sessions",
            "method": "GET",
            "headers": [(b"host", host.encode("latin-1"))],
            "server": (server_ip, 8787),
            "client": ("192.168.1.99", 50000),
        }

        async def _recv():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def _send(msg):
            sent.append(msg)

        await mw(scope, _recv, _send)
        return int(sent[0]["status"])

    try:
        # 1. Flood of unauthenticated rejected RFC1918 IP Host headers -> NEVER calls tailscale status --json!
        statuses_ip = await asyncio.gather(*[_send_req(f"192.168.99.{i}:8787") for i in range(1, 16)])
        assert all(st == 403 for st in statuses_ip)
        assert counts["ts_dns"] == 0, "IP host checks must never spawn tailscale status --json"
        assert counts["psutil"] == 1

        # 2. Rejected arrival IP (`allow_ts_dns=False`) -> STILL 0 tailscale calls.
        assert await _send_req("192.168.1.10:8787", server_ip="10.99.99.99") == 403
        assert counts["ts_dns"] == 0

        # 3. Flood of rejected *.ts.net Host headers -> coalesced to EXACTLY 1 tailscale subprocess!
        statuses_ts = await asyncio.gather(*[_send_req(f"bogus{i}.tail999.ts.net:8787") for i in range(15)])
        assert all(st == 403 for st in statuses_ts)
        assert counts["ts_dns"] == 1
        assert counts["psutil"] == 1

        # 4. Legitimate verified *.ts.net Host still succeeds (200).
        assert await _send_req("real.tail123.ts.net:8787", server_ip="100.64.0.5") == 200
        assert counts["ts_dns"] == 1
    finally:
        PS.forget_live_hosts_cache()


# =========================================================================== #
# 2. C2-22 (P1): Synchronous fh.close() on aborted & unstarted phone downloads
# =========================================================================== #


async def test_c2_22_deliverable_download_closes_fh_on_disconnect_and_unstarted(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    ws.mkdir()
    big_file = ws / "report.bin"
    big_file.write_bytes(b"X" * (256 * 1024))

    tid = "chat_fd_leak"
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid,
                title="FD Test",
                setup_json=json.dumps({"workspace_dir": str(ws)}),
                messages_json="[]",
            )
        )
        db.commit()

    monkeypatch.setattr(phone_routes, "_DELIVERABLE_CHUNK_BYTES", 8192)
    real_open = phone_routes._open_deliverable_file
    tracked: list[dict[str, Any]] = []

    class _SpyFile:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self.close_calls = 0

        @property
        def closed(self) -> bool:
            return self._inner.closed

        def read(self, n: int = -1) -> bytes:
            return self._inner.read(n)

        def close(self) -> None:
            self.close_calls += 1
            self._inner.close()

    def _spy_open(*args: Any, **kwargs: Any):
        st, detail, info = real_open(*args, **kwargs)
        if info is None:
            return st, detail, info
        fh, leaf, suf, sz = info
        spy = _SpyFile(fh)
        tracked.append({"spy": spy})
        return st, detail, (spy, leaf, suf, sz)

    monkeypatch.setattr(phone_routes, "_open_deliverable_file", _spy_open)

    async def _drive_asgi(mode: str, *, spec_version: str = "2.3") -> int:
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": spec_version},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": f"/phone/sessions/{tid}/deliverables/file",
            "raw_path": f"/phone/sessions/{tid}/deliverables/file".encode(),
            "query_string": b"rel_path=report.bin&download=1",
            "headers": [(b"host", b"127.0.0.1:8787")],
            "server": ("127.0.0.1", 8787),
            "client": ("127.0.0.1", 55555),
        }
        body_chunks = 0
        disconnect_gate = asyncio.Event()
        if mode == "unstarted":
            disconnect_gate.set()

        async def _recv():
            await disconnect_gate.wait()
            return {"type": "http.disconnect"}

        async def _send(msg):
            nonlocal body_chunks
            if msg["type"] == "http.response.start" and mode == "oserror_24":
                raise OSError("broken pipe")
            if msg["type"] == "http.response.body":
                if msg.get("body"):
                    body_chunks += 1
                if mode == "abort_mid" and body_chunks >= 2:
                    disconnect_gate.set()
                    await asyncio.sleep(0.02)
                if not msg.get("more_body", False):
                    disconnect_gate.set()

        try:
            await app(scope, _recv, _send)
        except Exception:
            if mode != "oserror_24":
                raise
        return body_chunks

    # (a) Mid-stream http.disconnect under ASGI 2.3 (exact Uvicorn repro from #346 #2)
    chunks_mid = await _drive_asgi("abort_mid", spec_version="2.3")
    assert chunks_mid >= 2
    assert tracked[-1]["spy"].closed is True
    assert tracked[-1]["spy"].close_calls == 1

    # (b) Immediate disconnect before iteration starts (unstarted stream)
    await _drive_asgi("unstarted", spec_version="2.3")
    assert tracked[-1]["spy"].closed is True
    assert tracked[-1]["spy"].close_calls == 1

    # (c) Early OSError under ASGI 2.4 before body iteration
    await _drive_asgi("oserror_24", spec_version="2.4")
    assert tracked[-1]["spy"].closed is True
    assert tracked[-1]["spy"].close_calls == 1

    # (d) Normal full download closes once cleanly (no double-close)
    chunks_full = await _drive_asgi("full", spec_version="2.3")
    assert chunks_full == 32
    assert tracked[-1]["spy"].closed is True
    assert tracked[-1]["spy"].close_calls == 1

    # On Windows, no open handle remains so the workspace file can be deleted immediately.
    big_file.unlink()
    assert not big_file.exists()


# =========================================================================== #
# 3. C2-23 (P1): IPv6 bracketing in phone/links.py:door_address()
# =========================================================================== #


def test_c2_23_door_address_brackets_ipv6_tailscale_addresses(monkeypatch):
    ts_v6 = "fd7a:115c:a1e0:abcd::42"
    assert PN.http_origin(ts_v6, 8789) == f"http://[{ts_v6}]:8789"
    assert PN.http_origin(f"{ts_v6}%tailscale0", 8789) == f"http://[{ts_v6}]:8789"
    assert PN.http_origin("100.64.1.9", 8789) == "http://100.64.1.9:8789"
    assert PN.pair_address(ts_v6, 8789) == f"http://[{ts_v6}]:8789/pair"

    plat = SimpleNamespace(
        phone_door=SimpleNamespace(running=True, port=8789, wanted=lambda: (True, 8789)),
    )
    monkeypatch.setattr(PLINKS, "_phones_on", lambda _p: True)
    monkeypatch.setattr(PSEC, "recorded_name", lambda _p, _port: "")
    monkeypatch.setattr(PN, "tailscale_addresses", lambda: [ts_v6])

    addr = PLINKS.door_address(plat)
    assert addr == f"http://[{ts_v6}]:8789"
    parsed = urlsplit(addr)
    assert parsed.scheme == "http" and parsed.hostname == ts_v6 and parsed.port == 8789

    link = PLINKS.chat_link(plat, "thread_v6_1")
    assert link == f"http://[{ts_v6}]:8789/chat?thread=thread_v6_1"


# =========================================================================== #
# 4. C2-24 (P1): Desktop resume CustomEvent + 65s stale-socket watchdog
# =========================================================================== #


@requires_node
def test_c2_24_desktop_resume_custom_event_and_65s_stale_watchdog(tmp_path):
    src = _read_lf(MAIN_JS)
    assert "const DAEMON_EVENTS_STALE_MS = 65000;" in src

    out = _run_node_json(
        "\n".join(
            [
                "let shuttingDown = false, isQuitting = false;",
                "let _systemSuspended = false, _resumeGraceUntil = 0, _dwMissed = 0;",
                "const RESUME_WATCHDOG_GRACE_MS = 15000;",
                "const PEER_SYNC_RESUME_DELAY_MS = 3500;",
                "const DAEMON_EVENTS_STALE_MS = 60;",
                "let _daemonEventsStarted = true, _daemonEventsConnected = false, _daemonEventsAttempts = 0;",
                "let _daemonEventsForceReconnected = false, _daemonEventsRetryTimer = null, _daemonEventsLastId = '';",
                "let _daemonEventsWs = null;",
                "const _daemonEventListeners = new Set();",
                "const _daemonEventConnectListeners = new Set();",
                "const DAEMON_PORT = 8787, authToken = 'tok_test';",
                "let retryCalls = 0;",
                "function _scheduleDaemonEventsRetry() { retryCalls += 1; }",
                "const wsLog = [];",
                "let lastWs = null;",
                "class FakeWS {",
                "  constructor(url) { this.url = url; this.closed = false; lastWs = this; wsLog.push(this); }",
                "  close() { this.closed = true; }",
                "}",
                "global.WebSocket = FakeWS;",
                "const winScripts = [];",
                "const mkWin = (name) => ({ isDestroyed() { return false; }, webContents: { executeJavaScript(js) { winScripts.push([name, js]); return Promise.resolve(); } } });",
                "let mainWin = mkWin('main');",
                "const popouts = new Map([['/chat', mkWin('popout')]]);",
                "let quickAnswerWin = mkWin('quick');",
                "function desktopLog() {}",
                "const http = { request() { return { on() {}, setTimeout() {}, end() {} }; } };",
                _lift_js_block(src, "function notifyWindowDaemonReady("),
                _lift_js_block(src, "function notifyAllWindowsDaemonReady("),
                _lift_js_block(src, "function kickPeerSyncOnResume("),
                _lift_js_block(src, "function _connectDaemonEvents("),
                _lift_js_block(src, "function reconnectDaemonEvents("),
                _lift_js_block(src, "function closeDaemonEvents("),
                _lift_js_block(src, "function handlePowerResume("),
                # 1. Plain notifyWindowDaemonReady without detail keeps Event('ij-service-ready')
                "notifyWindowDaemonReady(mainWin);",
                # 2. handlePowerResume dispatches CustomEvent with { detail: { reason: 'resume' } }
                "handlePowerResume();",
                "const ws1 = lastWs;",
                "ws1.onopen();",
                # 3. Receiving ping frames resets the 60ms watchdog (alive past 90ms)
                "setTimeout(() => { ws1.onmessage({ data: JSON.stringify({ type: 'ping', ts: 1 }) }); }, 35);",
                "setTimeout(() => { ws1.onmessage({ data: JSON.stringify({ type: 'ping', ts: 2 }) }); }, 70);",
                "let closedAfterPings = null;",
                "setTimeout(() => { closedAfterPings = ws1.closed; }, 95);",
                # 4. Going silent after t=70ms triggers stale close + retry before t=190ms
                "setTimeout(() => {",
                "  console.log(JSON.stringify({",
                "    winScripts,",
                "    closedAfterPings,",
                "    closedAfterSilence: ws1.closed,",
                "    retryCalls,",
                "    forceReconnectedFlag: _daemonEventsForceReconnected,",
                "    wsCleared: _daemonEventsWs === null,",
                "  }));",
                "}, 190);",
            ]
        ),
        tmp_path,
        "c2_24_watchdog_pin.js",
    )
    assert out["winScripts"][0] == ["main", "window.dispatchEvent(new Event('ij-service-ready'))"]
    resume_scripts = [s for _w, s in out["winScripts"][1:]]
    assert len(resume_scripts) == 3
    for js in resume_scripts:
        assert "CustomEvent('ij-service-ready'" in js
        assert '"reason":"resume"' in js
    assert out["closedAfterPings"] is False, "ping frames must reset the stale watchdog"
    assert out["closedAfterSilence"] is True, "silent socket must be closed by stale watchdog"
    assert out["retryCalls"] == 1
    assert out["forceReconnectedFlag"] is True
    assert out["wsCleared"] is True


# =========================================================================== #
# 5 & 6. C2-25 & C2-26 (P1): Chrome add-on source-contract pin (no node_modules)
# =========================================================================== #


def test_c2_25_and_c2_26_chrome_addon_source_contract():
    bg_src = _read_lf(ADDON_DIR / "src" / "background" / "index.ts")
    panel_src = _read_lf(ADDON_DIR / "src" / "sidepanel" / "sidepanel.ts")
    vitest_c2 = _read_lf(REPO_ROOT / "dashboard" / "__tests__" / "c2-addon-bridge.test.ts")

    # C2-25: no ironjarvis:// chrome.tabs.create blank-tab leak; clean focusOrOpen path
    assert "ironjarvis://" not in bg_src
    assert "export async function openJarvis(" in bg_src
    assert "return focusOrOpen(jarvisUrl, sitePattern(jarvisUrl));" in bg_src

    # C2-26: track lastBridgeActive, resync on active false -> true, hide grant while inactive
    assert "let lastBridgeActive: boolean | null = null;" in panel_src
    assert "beforeActive === false" in panel_src
    assert "el.grant.hidden = !(status.state === \"connected\" && isActive && !status.hostPermission);" in panel_src

    # Twin live runtime test exists in dashboard Vitest suite
    assert "C2-25" in vitest_c2 and "C2-26" in vitest_c2


# =========================================================================== #
# 7. C2-27 (P1): Linux zombie stat, dashboardProc teardown, AppImage orphans
# =========================================================================== #


@requires_node
def test_c2_27_linux_zombie_stat_dashboard_teardown_and_appimage_orphans(tmp_path):
    src = _read_lf(MAIN_JS)
    out = _run_node_json(
        "\n".join(
            [
                'const path = require("path");',
                'Object.defineProperty(process, "platform", { value: "linux" });',
                'Object.defineProperty(process, "pid", { value: 100 });',
                "const procFiles = {",
                "  '/proc/201/stat': '201 (iron (jarvis)) Z 100 201 201 0 -1 0',",
                "  '/proc/202/stat': '202 (node) S 100 202 202 0 -1 0',",
                "  '/proc/203/stat': '203 (ironjarvis) X 1 203 203 0 -1 0',",
                "  '/proc/301/cmdline': '/tmp/.mount_Iron-JOLD99/resources/daemon/ironjarvis\\0serve\\0--host\\0127.0.0.1\\0--port\\08787\\0--root\\0/home/u/.config/Iron Jarvis\\0',",
                "  '/proc/302/cmdline': '/tmp/.mount_Iron-JOLD99/resources/daemon/ironjarvis\\0serve\\0--root\\0/home/other/.config/Iron Jarvis\\0',",
                "  '/proc/304/cmdline': '/usr/bin/bash\\0-c\\0echo hi\\0',",
                "  '/proc/305/cmdline': '/usr/bin/python3.12\\0/home/alice/tax_backup.py\\0',",
                "  '/proc/306/cmdline': '/tmp/.mount_Iron-JOTHER/resources/daemon/ironjarvis\\0serve\\0--root\\0/tmp/other\\0',",
                "};",
                "const procLinks = {",
                "  '/proc/201/exe': '/opt/IronJarvis/resources/daemon/ironjarvis',",
                "  '/proc/301/exe': '/tmp/.mount_Iron-JOLD99/resources/daemon/ironjarvis',",
                "  '/proc/302/exe': '/tmp/.mount_Iron-JOLD99/resources/daemon/ironjarvis',",
                "  '/proc/303/exe': '/tmp/.mount_Iron-JREC/resources/daemon/ironjarvis',",
                "  '/proc/304/exe': '/usr/bin/bash',",
                "  '/proc/305/exe': '/usr/bin/python3.12',",
                "  '/proc/306/exe': '/tmp/.mount_Iron-JOTHER/resources/daemon/ironjarvis',",
                "  '/proc/307/exe': '/usr/bin/python3.12',",
                "};",
                "const writtenFiles = {};",
                "const unlinkedFiles = [];",
                "let failProcRead = false;",
                "const fs = {",
                "  readdirSync() { if (failProcRead) throw new Error('EACCES'); return ['100', '201', '301', '302', '303', '304', '305', '306', '307']; },",
                "  readlinkSync(p) { const k = p.replace(/\\\\/g, '/'); if (procLinks[k]) return procLinks[k]; throw new Error('ENOENT'); },",
                "  readFileSync(p) { const k = p.replace(/\\\\/g, '/'); if (procFiles[k] !== undefined) return procFiles[k]; if (writtenFiles[k] !== undefined) return writtenFiles[k]; throw new Error('ENOENT'); },",
                "  writeFileSync(p, data) { writtenFiles[p.replace(/\\\\/g, '/')] = String(data); },",
                "  unlinkSync(p) { unlinkedFiles.push(p.replace(/\\\\/g, '/')); delete writtenFiles[p.replace(/\\\\/g, '/')]; },",
                "};",
                "const LINUX_SWEEP_WAIT_MS = 120, LINUX_SWEEP_POLL_MS = 30;",
                "let IS_PACKAGED = true, userDataDir = '/home/u/.config/Iron Jarvis', REPO_ROOT = '/repo';",
                "let shuttingDown = false, isQuitting = false;",
                "let daemonProc = null;",
                "let dashboardProc = { pid: 202, exitCode: null, signalCode: null, kill() {}, once() {} };",
                "function codeHostHome() { return ''; } function codeHostRecord() { return null; }",
                "function ownDaemonDirs() { return ['/tmp/.mount_Iron-JNEW11/resources/daemon']; }",
                "function knownDaemonPids() { return []; } function desktopLog() {}",
                "function fileLogger() { return () => {}; }",
                "const sigs = [];",
                "process.kill = (pid, sig) => { sigs.push([pid, sig]); };",
                _lift_js_block(src, "function linuxDaemonRootDir("),
                _lift_js_block(src, "function linuxDaemonPidPath("),
                _lift_js_block(src, "function writeLinuxDaemonPid("),
                _lift_js_block(src, "function readLinuxDaemonPid("),
                _lift_js_block(src, "function clearLinuxDaemonPid("),
                _lift_js_block(src, "function isLinuxZombiePid("),
                _lift_js_block(src, "function listLinuxDaemonProcesses("),
                _lift_js_block(src, "function pickLinuxOwnDaemonPids("),
                _lift_js_block(src, "function _sleepSyncMs("),
                _lift_js_block(src, "function waitAndKillLinuxPidsSync("),
                _lift_js_block(src, "function sweepLinuxOrphanDaemons("),
                _lift_js_block(src, "function killChild("),
                _lift_js_block(src, "function shutdown("),
                # 1. Zombie state parsing (incl. spaces/parens in comm)
                "const zombie201 = isLinuxZombiePid(201, '/proc');",
                "const zombie202 = isLinuxZombiePid(202, '/proc');",
                "const zombie203 = isLinuxZombiePid(203, '/proc');",
                # 2. Persisted PID record + AppImage --root matching:
                #    - 301 matched by --root; 303 matched by ironjarvis exe + empty cmdline
                #    - 304 (bash), 305 (unrelated python3.12 script), 306 (other --root checkout),
                #      and 307 (generic python3.12 with empty cmdline) MUST NEVER be matched!
                "writeLinuxDaemonPid(303);",
                "const rows = listLinuxDaemonProcesses('/proc');",
                "const ownDirs = ['/tmp/.mount_Iron-JNEW11/resources/daemon'];",
                "const pickedAppImage = pickLinuxOwnDaemonPids(rows, ownDirs, 0, 100, { dataDir: '/home/u/.config/Iron Jarvis', recordedPid: 303 });",
                "const pickedRecycledBash = pickLinuxOwnDaemonPids(rows, ownDirs, 0, 100, { dataDir: '/home/u/.config/Iron Jarvis', recordedPid: 304 });",
                "const pickedRecycledPython = pickLinuxOwnDaemonPids(rows, ownDirs, 0, 100, { dataDir: '/home/u/.config/Iron Jarvis', recordedPid: 305 });",
                "const pickedOtherCheckout = pickLinuxOwnDaemonPids(rows, ownDirs, 0, 100, { dataDir: '/home/u/.config/Iron Jarvis', recordedPid: 306 });",
                "const pickedPythonNoCmd = pickLinuxOwnDaemonPids(rows, ownDirs, 0, 100, { dataDir: '/home/u/.config/Iron Jarvis', recordedPid: 307 });",
                # 3. Zombie PID 201 returns immediately without waiting LINUX_SWEEP_WAIT_MS or sending SIGKILL
                "const t0 = Date.now();",
                "waitAndKillLinuxPidsSync([201], '/proc');",
                "const zombieElapsedMs = Date.now() - t0;",
                "const zombieSigs = sigs.slice();",
                # 4. Unreadable /proc fallback does NOT blindly signal unverified recordedPid from daemon-pid.json
                "sigs.length = 0; failProcRead = true; isQuitting = false;",
                "sweepLinuxOrphanDaemons({ procDir: '/proc' });",
                "const unreadableProcSigs = sigs.slice();",
                "failProcRead = false;",
                # 5. Daemon-only restart sweep (spareCodeHost: true, not quitting) does NOT kill dashboardProc 202
                "sigs.length = 0;",
                "sweepLinuxOrphanDaemons({ spareCodeHost: true, procDir: '/proc' });",
                "const restartSweepSigs = sigs.slice();",
                # 6. Quit sweep (isQuitting = true) DOES include hung dashboardProc 202 and escalates to SIGKILL
                "sigs.length = 0; isQuitting = true;",
                "sweepLinuxOrphanDaemons({ procDir: '/proc' });",
                "const quitSweepSigs = sigs.slice();",
                # 7. shutdown() on Linux synchronously kills hung dashboardProc 202 even when daemonProc is null
                "sigs.length = 0; shuttingDown = false;",
                "shutdown('quit');",
                "const shutdownSigs = sigs.slice();",
                "console.log(JSON.stringify({ zombie201, zombie202, zombie203, pickedAppImage, pickedRecycledBash, pickedRecycledPython, pickedOtherCheckout, pickedPythonNoCmd, unreadableProcSigs, zombieElapsedMs, zombieSigs, restartSweepSigs, quitSweepSigs, shutdownSigs, unlinkedFiles }));",
            ]
        ),
        tmp_path,
        "c2_27_linux_sweep_pin.js",
    )
    assert out["zombie201"] is True
    assert out["zombie202"] is False
    assert out["zombie203"] is True
    assert out["pickedAppImage"] == [301, 303]
    assert out["pickedRecycledBash"] == [301]
    assert out["pickedRecycledPython"] == [301], "unrelated python3 script must NEVER be killed on PID recycle"
    assert out["pickedOtherCheckout"] == [301], "another Iron Jarvis checkout (--root mismatch) must NEVER be killed"
    assert out["pickedPythonNoCmd"] == [301], "generic python with empty cmdline must NEVER be killed"
    assert out["unreadableProcSigs"] == [], "unreadable /proc fallback must NEVER blindly signal unverified recordedPid"
    assert out["zombieElapsedMs"] < 80, f"zombie spun for {out['zombieElapsedMs']}ms"
    assert out["zombieSigs"] == []
    assert not any(abs(p) == 202 for p, _s in out["restartSweepSigs"])
    assert [-202, "SIGTERM"] in out["quitSweepSigs"]
    assert [-202, "SIGKILL"] in out["quitSweepSigs"]
    assert [-202, "SIGTERM"] in out["shutdownSigs"]
    assert [-202, "SIGKILL"] in out["shutdownSigs"]
    assert any(p.endswith("daemon-pid.json") for p in out["unlinkedFiles"])


# =========================================================================== #
# 8. C2-28 (P1): findCachedInstaller() security & Linux repair
# =========================================================================== #


@requires_node
def test_c2_28_find_cached_installer_security_and_linux_null(tmp_path):
    src = _read_lf(MAIN_JS)
    local_app = tmp_path / "local_app"
    pending = local_app / "iron-jarvis-desktop-updater" / "pending"
    pending.mkdir(parents=True)
    good_exe = pending / "Iron-Jarvis-Setup-1.807.2.exe"
    payload = b"valid-signed-installer-payload"
    good_exe.write_bytes(payload)
    sha_good = base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")

    # Outside file for path traversal test (even with a matching sha512!)
    outside = tmp_path / "local_app" / "iron-jarvis-desktop-updater" / "evil.exe"
    outside.write_bytes(payload)
    nested_dir = pending / "sub"
    nested_dir.mkdir()
    nested = nested_dir / "nested.exe"
    nested.write_bytes(payload)

    out = _run_node_json(
        "\n".join(
            [
                'const fs = require("fs"), path = require("path"), crypto = require("crypto");',
                f"process.env.LOCALAPPDATA = {json.dumps(str(local_app))};",
                f"process.env.XDG_CACHE_HOME = {json.dumps(str(local_app))};",
                'let UPDATE_PLATFORM = "win32";',
                _lift_js_block(src, "function findCachedInstaller("),
                f"const infoFile = {json.dumps(str(pending / 'update-info.json'))};",
                "const writeInfo = (obj) => fs.writeFileSync(infoFile, JSON.stringify(obj));",
                # 1. Valid win32 installer with matching sha512
                f"writeInfo({{ fileName: {json.dumps(good_exe.name)}, sha512: {json.dumps(sha_good)} }});",
                "const okWin = findCachedInstaller();",
                # 2. Linux ALWAYS returns null (even with valid file + sha512)
                'UPDATE_PLATFORM = "linux";',
                "const onLinux = findCachedInstaller();",
                'UPDATE_PLATFORM = "win32";',
                # 3. Missing sha512 -> null (fail closed)
                f"writeInfo({{ fileName: {json.dumps(good_exe.name)} }});",
                "const missingSha = findCachedInstaller();",
                # 4. Empty/whitespace sha512 -> null
                f"writeInfo({{ fileName: {json.dumps(good_exe.name)}, sha512: '   ' }});",
                "const emptySha = findCachedInstaller();",
                # 5. Path traversal '../evil.exe' with matching sha512 -> null
                f"writeInfo({{ fileName: '../evil.exe', sha512: {json.dumps(sha_good)} }});",
                "const traversalUp = findCachedInstaller();",
                # 6. Subdir 'sub/nested.exe' & 'sub\\nested.exe' -> null
                f"writeInfo({{ fileName: 'sub/nested.exe', sha512: {json.dumps(sha_good)} }});",
                "const subdirSlash = findCachedInstaller();",
                f"writeInfo({{ fileName: 'sub\\\\nested.exe', sha512: {json.dumps(sha_good)} }});",
                "const subdirBackslash = findCachedInstaller();",
                "console.log(JSON.stringify({ okWin, onLinux, missingSha, emptySha, traversalUp, subdirSlash, subdirBackslash }));",
            ]
        ),
        tmp_path,
        "c2_28_cached_installer_pin.js",
    )
    assert out["okWin"] == str(good_exe.resolve())
    assert out["onLinux"] is None
    assert out["missingSha"] is None
    assert out["emptySha"] is None
    assert out["traversalUp"] is None
    assert out["subdirSlash"] is None
    assert out["subdirBackslash"] is None

    # handleCorruptInstall attaches an 'error' listener on spawned repair child
    corrupt_fn = _lift_js_block(src, "function handleCorruptInstall(")
    assert 'child.on("error"' in corrupt_fn


# =========================================================================== #
# 9. C2-32 (P1): _read_session_deliverables str+dict docs, checked.checks, size_bytes
# =========================================================================== #


def test_c2_32_session_deliverables_reads_str_documents_checked_checks_and_size_bytes(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "reports").mkdir()
    q4_xlsx = ws / "reports" / "q4.xlsx"
    q4_xlsx.write_bytes(b"0123456789abcdef")  # 16 bytes
    summary_pdf = ws / "summary.pdf"
    summary_pdf.write_bytes(b"%PDF-1.4\nhello")  # 14 bytes
    notes_md = ws / "notes.md"
    notes_md.write_text("# Notes\n", encoding="utf-8")

    messages = [
        {
            "role": "assistant",
            "turnId": "turn_c2_32",
            # Chat saves string[] paths (and legacy dict entries); blocked paths must be skipped.
            "documents": [
                "reports/q4.xlsx",
                str(summary_pdf),
                "../escape.txt",
                ".env",
                {"path": "notes.md", "kind": "markdown"},
            ],
            # Chat saves checked blocks via checkedForSave() -> checked["checks"] (label/said/who)
            "checked": {
                "line": "Checked 2 items — no problems found",
                "tone": "quiet",
                "checks": [
                    {
                        "check": "excel_audit",
                        "label": "reports/q4.xlsx",
                        "said": "All 14 formulas verified",
                        "result": "passed",
                        "who": "Excel audit",
                    },
                    {
                        "check": "office_audit",
                        "label": "Formula check: summary.pdf",
                        "said": "Zero rendering warnings",
                        "result": "passed",
                        "who": "PDF audit",
                    },
                    {
                        "check": "secret_leak",
                        "label": ".env",
                        "said": "must be skipped",
                        "result": "failed",
                    },
                ],
                "more": 0,
                "more_words": "",
            },
        }
    ]
    tid = "chat_c2_32"
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid,
                title="Q4 Deliverables",
                setup_json=json.dumps({"workspace_dir": str(ws), "local_only": False}),
                messages_json=json.dumps(messages),
            )
        )
        db.add(
            ChatThreadRecord(
                id="chat_c2_32_local",
                title="Local Only Chat",
                setup_json=json.dumps({"workspace_dir": str(ws), "local_only": True}),
                messages_json=json.dumps(messages),
            )
        )
        db.commit()

    client = TestClient(app)
    r = client.get(f"/phone/sessions/{tid}/deliverables")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["local_only"] is False

    # str + dict documents all present, blocked entries excluded
    deliv_rels = {d["rel_path"] for d in data["deliverables"]}
    deliv_names = {d["name"] for d in data["deliverables"]}
    assert "reports/q4.xlsx" in deliv_rels
    assert "summary.pdf" in deliv_rels
    assert "notes.md" in deliv_rels
    assert ".env" not in deliv_names
    assert "escape.txt" not in deliv_names

    # checked["checks"] extracted with label & said, secret entry excluded
    assert any(
        c["check"] == "excel_audit"
        and c["file"] == "q4.xlsx"
        and c["detail"] == "All 14 formulas verified"
        and c["by"] == "Excel audit"
        for c in data["checks"]
    ), data["checks"]
    assert any(
        c["check"] == "office_audit"
        and c["file"] == "Formula check: summary.pdf"
        and c["detail"] == "Zero rendering warnings"
        for c in data["checks"]
    ), data["checks"]
    assert not any(".env" in c["file"] for c in data["checks"])

    # workspace_files expose BOTH size and size_bytes
    by_rel = {f["rel_path"]: f for f in data["workspace_files"]}
    assert by_rel["reports/q4.xlsx"]["size"] == 16
    assert by_rel["reports/q4.xlsx"]["size_bytes"] == 16
    assert by_rel["summary.pdf"]["size"] == 14
    assert by_rel["summary.pdf"]["size_bytes"] == 14

    # Local-only chat flags local_only: True AND fails closed 403 on file download
    r_lo = client.get("/phone/sessions/chat_c2_32_local/deliverables")
    assert r_lo.status_code == 200 and r_lo.json()["local_only"] is True
    r_dl = client.get("/phone/sessions/chat_c2_32_local/deliverables/file", params={"rel_path": "reports/q4.xlsx"})
    assert r_dl.status_code == 403


# =========================================================================== #
# 10. C2-48 (P2): Tailscale IPv6 in lanAddresses() & offline lan_access=true
# =========================================================================== #


@requires_node
def test_c2_48_lan_addresses_tailscale_ipv6_and_offline_boot(tmp_path):
    src = _read_lf(MAIN_JS)
    out = _run_node_json(
        "\n".join(
            [
                'const fs = require("fs"), path = require("path");',
                "function desktopLog() {}",
                _lift_js_block(src, "function lanAddresses("),
                _lift_js_block(src, "function daemonNetwork("),
                "const ifaces = {",
                "  lo: [{ address: '::1', family: 'IPv6', internal: true }],",
                "  ts: [",
                "    { address: 'fd7a:115c:a1e0:1234::5%tailscale0', family: 'IPv6', internal: false },",
                "    { address: 'fe80::1%tailscale0', family: 'IPv6', internal: false },",
                "    { address: '2001:db8::9', family: 'IPv6', internal: false },",
                "    { address: '100.64.5.6', family: 'IPv4', internal: false },",
                "  ],",
                "};",
                "const addrs = lanAddresses(ifaces);",
                "const netOffline = daemonNetwork(true, [], '');",
                "const netV6Only = daemonNetwork(true, ['fd7a:115c:a1e0:1234::5'], '');",
                "const netOff = daemonNetwork(false, ['192.168.1.5'], '');",
                "console.log(JSON.stringify({ addrs, netOffline, netV6Only, netOff }));",
            ]
        ),
        tmp_path,
        "c2_48_lan_pin.js",
    )
    assert out["addrs"] == ["100.64.5.6", "fd7a:115c:a1e0:1234::5"]
    assert out["netOffline"] == {"host": "0.0.0.0", "env": {"IRONJARVIS_LAN_ACCESS": "1"}, "lan": []}
    assert out["netV6Only"] == {
        "host": "0.0.0.0",
        "env": {"IRONJARVIS_LAN_ACCESS": "1", "IRONJARVIS_HOST_ALLOWLIST": "fd7a:115c:a1e0:1234::5"},
        "lan": ["fd7a:115c:a1e0:1234::5"],
    }
    assert out["netOff"] == {"host": "127.0.0.1", "env": {}, "lan": []}


def test_c2_48_offline_boot_env_fails_closed_until_interface_comes_up(monkeypatch):
    import psutil

    PS.forget_live_hosts_cache()
    now_box = [100.0]
    monkeypatch.setattr(PS, "_live_hosts_clock", lambda: now_box[0])
    monkeypatch.setattr(PS, "_verified_tailscale_dns_name", lambda: "")
    monkeypatch.setenv("IRONJARVIS_LAN_ACCESS", "1")
    monkeypatch.delenv("IRONJARVIS_HOST_ALLOWLIST", raising=False)

    cards_box: dict[str, list[Any]] = {}
    monkeypatch.setattr(psutil, "net_if_addrs", lambda: cards_box)
    try:
        # Offline at boot: loopback allowed, non-loopback fails closed
        assert DA._host_ok("127.0.0.1:8787") is True
        assert DA._host_ok("[fd7a:115c:a1e0::7]:8787") is False
        assert DA._host_ok("192.168.1.20:8787") is False

        # Tailscale IPv6 + Wi-Fi come up later -> dynamic allowlist activates without restart!
        now_box[0] = 110.0
        cards_box["tailscale0"] = [SimpleNamespace(address="fd7a:115c:a1e0::7")]
        cards_box["wlan0"] = [SimpleNamespace(address="192.168.1.20")]
        assert DA._host_ok("[fd7a:115c:a1e0::7]:8787") is True
        assert DA._host_ok("192.168.1.20:8787") is True
        assert DA._host_ok("8.8.8.8:8787") is False
    finally:
        PS.forget_live_hosts_cache()


# =========================================================================== #
# 11. C2-49 (P2): Delayed peer sync on resume + worker-thread maybe_resync_later
# =========================================================================== #


@requires_node
def test_c2_49_desktop_peer_sync_delay_timeout_and_retry(tmp_path):
    src = _read_lf(MAIN_JS)
    assert "const PEER_SYNC_RESUME_DELAY_MS = 3500;" in src
    assert "const PEER_SYNC_TIMEOUT_MS = 10000;" in src
    assert "const PEER_SYNC_RETRY_DELAY_MS = 6000;" in src

    out = _run_node_json(
        "\n".join(
            [
                "let shuttingDown = false, isQuitting = false;",
                "let _systemSuspended = false, _resumeGraceUntil = 0, _dwMissed = 0;",
                "const RESUME_WATCHDOG_GRACE_MS = 15000;",
                "const PEER_SYNC_RESUME_DELAY_MS = 35;",
                "const PEER_SYNC_RETRY_DELAY_MS = 35;",
                "const PEER_SYNC_TIMEOUT_MS = 10000;",
                "const DAEMON_PORT = 8787, authToken = 'tok_test';",
                "function reconnectDaemonEvents() {} function notifyAllWindowsDaemonReady() {} function desktopLog() {}",
                "const attempts = [];",
                "const http = {",
                "  request(opts, cb) {",
                "    const rec = { at: Date.now(), path: opts.path, timeout: null };",
                "    attempts.push(rec);",
                "    const handlers = {};",
                "    return {",
                "      on(ev, fn) { handlers[ev] = fn; },",
                "      setTimeout(ms) { rec.timeout = ms; },",
                "      end() {",
                "        if (attempts.length === 1 && handlers.error) handlers.error(new Error('ENETUNREACH'));",
                "        else if (cb) cb({ statusCode: 200, resume() {} });",
                "      },",
                "    };",
                "  },",
                "};",
                _lift_js_block(src, "function kickPeerSyncOnResume("),
                _lift_js_block(src, "function handlePowerSuspend("),
                _lift_js_block(src, "function handlePowerResume("),
                "const tStart = Date.now();",
                "handlePowerResume();",
                "const immediateCount = attempts.length;",
                "setTimeout(() => {",
                "  console.log(JSON.stringify({ immediateCount, count: attempts.length, firstDelayMs: attempts[0] ? attempts[0].at - tStart : -1, timeouts: attempts.map((a) => a.timeout) }));",
                "}, 140);",
            ]
        ),
        tmp_path,
        "c2_49_peer_sync_pin.js",
    )
    assert out["immediateCount"] == 0, "handlePowerResume must NOT race t=0ms Wi-Fi reconnect"
    assert out["count"] == 2, f"expected initial delayed attempt + 1 retry on failure, got {out}"
    assert out["firstDelayMs"] >= 20
    assert out["timeouts"] == [10000, 10000]


async def test_c2_49_maybe_resync_later_worker_thread_and_no_loop_guard(monkeypatch):
    now_box = [2000.0]
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])
    sync_ran = asyncio.Event()
    calls: list[str] = []

    async def _fake_sync(d: Any, peer_name: str | None = None) -> dict[str, str]:
        calls.append(peer_name or "*")
        sync_ran.set()
        return {"Desk": "shared"}

    monkeypatch.setattr(MR, "sync", _fake_sync)

    # 1. Worker thread with NO running loop attached -> returns False and does NOT stamp _peer_models_last_sync_at
    d_no_loop = SimpleNamespace()
    res_no_loop = await asyncio.to_thread(MR.maybe_resync_later, d_no_loop)
    assert res_no_loop is False
    assert getattr(d_no_loop, "_peer_models_last_sync_at", None) is None

    # 2. Worker thread WITH d._live_rearm["loop"] -> hops via call_soon_threadsafe and runs sync()!
    loop = asyncio.get_running_loop()
    d_live = SimpleNamespace(_live_rearm={"loop": loop})
    res_ok = await asyncio.to_thread(MR.maybe_resync_later, d_live)
    assert res_ok is True
    await asyncio.wait_for(sync_ran.wait(), timeout=2.0)
    assert calls == ["*"]
    await MR.drain_syncs(timeout=2.0)

    # 3. Within LAZY_RESYNC_TTL_S, subsequent worker-thread call is debounced (False).
    now_box[0] = 2020.0
    assert await asyncio.to_thread(MR.maybe_resync_later, d_live) is False


# =========================================================================== #
# 12. C2-50 (P2): PhoneDoor._no_cookie preserves &next= on why=idle / why=off
# =========================================================================== #


async def test_c2_50_phone_door_preserves_next_on_why_idle_and_why_off(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    door = PDOOR.PhoneDoor(platform, app)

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

    # 1. Phone switched OFF -> alert deep link preserves &next=... alongside ?why=off
    phone_off, cookie_off = await asyncio.to_thread(door.store().add, "PocketOff")
    await asyncio.to_thread(door.store().switch_off, phone_off["id"])
    st_off, h_off, _ = await _send_door(
        "GET",
        "/chat",
        query="thread=t_alert_off",
        headers=[(b"cookie", f"{PD.COOKIE}={cookie_off}".encode("latin-1"))],
    )
    assert st_off == 303
    assert h_off["location"] == f"/pair?why=off&next={quote('/chat?thread=t_alert_off', safe='')}"

    # 2. Phone IDLE expired -> alert deep link preserves &next=... alongside ?why=idle
    phone_idle, cookie_idle = await asyncio.to_thread(door.store().add, "PocketIdle")
    stale_dt = datetime.now(timezone.utc) - timedelta(days=PD.IDLE_DAYS + 2)
    store = door.store()
    with store._lock:
        row = store._load()[phone_idle["id"]]
        row.created_at = stale_dt
        row.last_seen_at = stale_dt
    st_idle, h_idle, _ = await _send_door(
        "GET",
        "/chat",
        query="thread=t_alert_idle",
        headers=[(b"cookie", f"{PD.COOKIE}={cookie_idle}".encode("latin-1"))],
    )
    assert st_idle == 303
    assert h_idle["location"] == f"/pair?why=idle&next={quote('/chat?thread=t_alert_idle', safe='')}"

    # 3. Non-phone-allowed page on why=idle omits &next= cleanly
    st_bad, h_bad, _ = await _send_door(
        "GET",
        "/settings",
        query="section=general",
        headers=[(b"cookie", f"{PD.COOKIE}={cookie_idle}".encode("latin-1"))],
    )
    assert st_bad == 303
    assert h_bad["location"] == "/pair?why=idle"

    # 4. End-to-end re-pairing from /pair?why=idle&next=... lands back on /chat?thread=t_alert_idle!
    loc_qs = h_idle["location"].split("?", 1)[1]
    st_page, _, html_bytes = await _send_door("GET", "/pair", query=loc_qs)
    assert st_page == 200
    assert '<input type="hidden" name="next" value="/chat?thread=t_alert_idle">' in html_bytes.decode("utf-8")

    code = door.codes.make()[0]
    st_post, h_post, _ = await _send_door(
        "POST",
        "/pair",
        query=loc_qs,
        headers=[
            (b"origin", b"http://100.64.0.2:8789"),
            (b"cookie", f"{PD.COOKIE}={cookie_idle}".encode("latin-1")),
        ],
        body_bytes=urlencode({"code": code, "next": "/chat?thread=t_alert_idle"}).encode("utf-8"),
    )
    assert st_post == 303
    assert h_post["location"] == "/chat?thread=t_alert_idle"
