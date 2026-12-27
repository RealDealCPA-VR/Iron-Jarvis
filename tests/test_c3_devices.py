"""Cycle 3 Track 3C (`doer-c3-devices`) — Cross-Device, Phone, Peer, Desktop & Bridge tests.

Covers all 11 Cycle 3 verified findings (NEVER imports extensions/chrome/node_modules):
1.  C3-C1 (P1): `daemon/serve_fast.py` dual-stack IPv6+IPv4 bind (`[::]` with
                `IPV6_V6ONLY=0`, graceful IPv4 fallback) via `uvicorn.Server(config).run(sockets=[sock])`
                and dual-family `_port_in_use()`.
2.  C3-C2 (P1): `peers/model_relay.py` module-level `_SYNC_LOCK` guarding
                `d.peer_model_syncs`, cross-thread pending schedules, and
                `_peer_models_last_sync_at` check-and-stamp; `sync_on_wake()`
                registers/coalesces its task so wake retries & 8 concurrent
                worker threads never spawn overlapping `sync(d)` runs.
3.  C3-C3 (P1): `daemon/routes/phone.py` coordinated `fh_lock` + `{reading,
                want_close, closed}` so mid-read disconnects never stall the
                event loop on CPython's `io.BufferedReader` lock and close once
                on the worker thread catching `(OSError, ValueError)`.
4.  C3-C4 (P1): `daemon/routes/phone.py` `CheckRecord` deliverables compute
                `rel_path` from raw recorded `file`, preserve subdir paths,
                dedupe cleanly with `docs`/`msg.checked`, and never fabricate
                `rel_path` for out-of-workspace files.
5.  C3-C5 (P1): `daemon/routes/browser.py` defers `_schedule_auto_grant` on
                waiting-socket promotion until `conn.hello_seen` is true, and
                `extensions/chrome/src/bridge/socket.ts` re-sends `browser.hello`
                via `announce()` on `active: false -> true` (runtime in
                `c3-addon-bridge.test.ts`).
6.  C3-C6 (P1): `extensions/chrome/src/bridge/socket.ts` guards `onMessage`,
                `onClose`, and `error` with `if (ws !== this.ws) return;`
                (runtime in `c3-addon-bridge.test.ts`).
7.  C3-C7 (P1): `desktop/main.js` `installMediaPermissions()` restricts BOTH
                `setPermissionRequestHandler` and `setPermissionCheckHandler` to
                `DASHBOARD_ORIGINS` (allowlisted permissions only) plus exact
                `file:` `wake.html` (`media` only, main frame only).
8.  C3-C8 (P1): `desktop/main.js` Linux `daemon-pid.json` is written only once
                readiness passes (never clobbering an adopted live AppImage
                daemon on exit 75) and unlinked AFTER `sweepOwnDaemonOnQuit()` /
                `sweepOrphanDaemons()` finishes.
9.  C3-C9 (P2): `phone/door.py` `own_origin()` strips trailing `.` and default
                ports `:443` (https) / `:80` (http) so `origin_ok()` matches
                browser `Origin` headers.
10. C3-C10 (P2): `desktop/main.js` renderer watchdog (`_wdMissed`,
                `_wdUnresponsiveTimer`, `unresponsive` & heartbeat interval)
                pauses and resets across OS suspend/resume grace.
11. C3-C11 (P2): `desktop/main.js` `_connectDaemonEvents()` arms
                `DAEMON_EVENTS_STALE_MS` immediately after assigning
                `_daemonEventsWs = ws` so stalled `CONNECTING` handshakes
                reconnect instead of wedging indefinitely.
"""

from __future__ import annotations

import asyncio
import errno
import json
import shutil
import socket
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from iron_jarvis.browser.extension_backend import ExtensionBackend
from iron_jarvis.browser.pairing import PairingStore
from iron_jarvis.browser.service import BrowserRuntime
from iron_jarvis.checks import record as CR
from iron_jarvis.core.db import open_db, session_scope
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon import serve_fast
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import browser as browser_routes
from iron_jarvis.daemon.routes import phone as phone_routes
from iron_jarvis.peers import model_relay as MR
from iron_jarvis.phone import door as PDOOR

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
# 1. C3-C1 (P1): Dual-stack IPv6+IPv4 bind & dual-family _port_in_use()
# =========================================================================== #


def test_c3_c1_bind_dual_stack_accepts_ipv4_and_ipv6_and_probes_both_families(monkeypatch, tmp_path):
    sock = serve_fast._bind_dual_stack(0)
    try:
        port = int(sock.getsockname()[1])
        assert port > 0
        if socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
            assert sock.family == socket.AF_INET6
            assert sock.getsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY) == 0

            # Real IPv4 connection reaches dual-stack socket
            with socket.create_connection(("127.0.0.1", port), timeout=2.0) as c4:
                assert c4.getsockname()[1] > 0
            # Real IPv6 connection reaches the SAME dual-stack socket
            with socket.create_connection(("::1", port), timeout=2.0) as c6:
                assert c6.getsockname()[1] > 0

            # _port_in_use detects it on wildcard AND explicit IPv4/IPv6 addresses
            assert serve_fast._port_in_use("0.0.0.0", port) is True
            assert serve_fast._port_in_use("::", port) is True
            assert serve_fast._port_in_use("127.0.0.1", port) is True
            assert serve_fast._port_in_use("::1", port) is True
    finally:
        sock.close()

    # IPv6-only listener (IPV6_V6ONLY=1 on ::1) MUST be detected by _port_in_use
    # and by run_serve(host="0.0.0.0") preflight!
    if socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
        v6_only = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            v6_only.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            v6_only.bind(("::1", 0))
            v6_only.listen(32)
            v6_port = int(v6_only.getsockname()[1])
            assert serve_fast._port_in_use("::1", v6_port) is True
            assert serve_fast._port_in_use("0.0.0.0", v6_port) is True
            assert serve_fast._port_in_use("::", v6_port) is True

            monkeypatch.setenv("IRONJARVIS_TOKEN", "not-a-real-token-c3-c1")
            monkeypatch.setattr(serve_fast, "_is_ironjarvis_daemon", lambda _h, _p: False)
            rc_foreign = serve_fast.run_serve(host="0.0.0.0", port=v6_port, root=str(tmp_path / "r1"))
            assert rc_foreign == 1

            monkeypatch.setattr(serve_fast, "_is_ironjarvis_daemon", lambda h, p: h == "::1" and p == v6_port)
            rc_adopted = serve_fast.run_serve(host="0.0.0.0", port=v6_port, root=str(tmp_path / "r2"))
            assert rc_adopted == 75
        finally:
            v6_only.close()

    # Graceful fallback to AF_INET 0.0.0.0 when AF_INET6 is unsupported on host
    real_socket_cls = socket.socket

    def _no_v6_socket(family=socket.AF_INET, *args, **kwargs):
        if family == socket.AF_INET6:
            raise OSError(errno.EAFNOSUPPORT, "IPv6 disabled")
        return real_socket_cls(family, *args, **kwargs)

    monkeypatch.setattr(serve_fast.socket, "socket", _no_v6_socket)
    fb_sock = serve_fast._bind_dual_stack(0)
    try:
        assert fb_sock.family == socket.AF_INET
        assert fb_sock.getsockname()[0] == "0.0.0.0"
    finally:
        fb_sock.close()
    monkeypatch.undo()

    # run_serve(host="0.0.0.0") uses uvicorn.Server(config).run(sockets=[dual_sock])
    import uvicorn
    from iron_jarvis.daemon import app as app_mod

    monkeypatch.setenv("IRONJARVIS_TOKEN", "not-a-real-token-c3-c1-serve")
    monkeypatch.setattr(serve_fast, "_port_in_use", lambda _h, _p: False)
    monkeypatch.setattr(app_mod, "create_app", lambda _root: FastAPI())
    served: dict[str, Any] = {}

    class _FakeServer:
        def __init__(self, config: Any) -> None:
            served["config"] = config

        def run(self, sockets: list[socket.socket] | None = None) -> None:
            served["sockets"] = list(sockets or [])
            if served["sockets"]:
                served["family"] = served["sockets"][0].family
                served["is_open_during_run"] = served["sockets"][0].fileno() != -1

    monkeypatch.setattr(uvicorn, "Server", _FakeServer)
    rc = serve_fast.run_serve(host="0.0.0.0", port=0, root=str(tmp_path / "r3"))
    assert rc == 0
    assert len(served["sockets"]) == 1
    assert served["is_open_during_run"] is True
    if socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
        assert served["family"] == socket.AF_INET6
    # Socket is cleanly closed after run_serve exits
    assert served["sockets"][0].fileno() == -1


# =========================================================================== #
# 2. C3-C2 (P1): model_relay sync_on_wake overlap & 8-thread maybe_resync_later
# =========================================================================== #


async def test_c3_c2_sync_on_wake_registers_inflight_and_blocks_overlap(monkeypatch):
    now_box = [1000.0]
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])

    started = asyncio.Event()
    release = asyncio.Event()
    state = {"active": 0, "max_active": 0, "calls": 0}

    async def _slow_sync(d: Any, peer_name: str | None = None) -> dict[str, str]:
        state["calls"] += 1
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        started.set()
        try:
            await release.wait()
            return {"Desk": "shared"}
        finally:
            state["active"] -= 1

    monkeypatch.setattr(MR, "sync", _slow_sync)
    loop = asyncio.get_running_loop()
    d = SimpleNamespace(_live_rearm={"loop": loop})

    t1 = asyncio.create_task(MR.sync_on_wake(d))
    await asyncio.wait_for(started.wait(), timeout=2.0)

    # While sync_on_wake is in flight: _has_inflight_sync MUST be True
    assert MR._has_inflight_sync(d) is True

    # Retry arrives at t + 16s (> WAKE_DEBOUNCE_S=5s): MUST NOT spawn a 2nd sync(d)
    now_box[0] = 1016.0
    r_retry = await MR.sync_on_wake(d, force=False)
    assert r_retry == {}
    assert state["calls"] == 1

    # Worker-thread maybe_resync_later ALSO sees inflight and refuses
    now_box[0] = 1100.0
    assert await asyncio.to_thread(MR.maybe_resync_later, d) is False
    assert state["calls"] == 1

    # Concurrent force=True coalesces onto the single in-flight task (no 2nd sync)
    t_force = asyncio.create_task(MR.sync_on_wake(d, force=True))
    await asyncio.sleep(0.02)
    assert state["calls"] == 1 and state["max_active"] == 1

    release.set()
    r1, r_force = await asyncio.gather(t1, t_force)
    assert r1 == {"Desk": "shared"}
    assert r_force == {"Desk": "shared"}
    assert state["calls"] == 1 and state["max_active"] == 1
    assert MR._has_inflight_sync(d) is False

    # After completion, a new force=True runs cleanly
    r_after = await MR.sync_on_wake(d, force=True)
    assert r_after == {"Desk": "shared"}
    assert state["calls"] == 2


async def test_c3_c2_maybe_resync_later_8_barrier_threads_spawn_single_sync(monkeypatch):
    now_box = [5000.0]
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])

    sync_done = asyncio.Event()
    state = {"calls": 0, "active": 0, "max_active": 0}

    async def _slow_sync(d: Any, peer_name: str | None = None) -> dict[str, str]:
        state["calls"] += 1
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        try:
            await asyncio.sleep(0.03)
            return {"Desk": "shared"}
        finally:
            state["active"] -= 1
            sync_done.set()

    monkeypatch.setattr(MR, "sync", _slow_sync)
    loop = asyncio.get_running_loop()
    d = SimpleNamespace(_live_rearm={"loop": loop})

    barrier = threading.Barrier(8)

    def _worker() -> bool:
        barrier.wait(timeout=5.0)
        return MR.maybe_resync_later(d)

    def _run_pool() -> list[bool]:
        with ThreadPoolExecutor(max_workers=8) as pool:
            futs = [pool.submit(_worker) for _ in range(8)]
            return [f.result(timeout=5.0) for f in futs]

    results = await asyncio.to_thread(_run_pool)
    assert sum(1 for r in results if r is True) == 1, f"expected exactly 1 True across 8 threads, got {results}"
    await asyncio.wait_for(sync_done.wait(), timeout=2.0)
    await MR.drain_syncs(timeout=2.0)
    assert state["calls"] == 1
    assert state["max_active"] == 1
    assert MR._has_inflight_sync(d) is False


# =========================================================================== #
# 3. C3-C3 (P1): phone.py _close_fh() no event-loop stall on mid-read disconnect
# =========================================================================== #


async def test_c3_c3_mid_read_disconnect_does_not_stall_event_loop_and_closes_on_worker(tmp_path, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    ws.mkdir()
    sample = ws / "slow.bin"
    sample.write_bytes(b"A" * 32768)

    tid = "chat_c3_c3"
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid,
                title="Slow Read Test",
                setup_json=json.dumps({"workspace_dir": str(ws)}),
                messages_json="[]",
            )
        )
        db.commit()

    monkeypatch.setattr(phone_routes, "_DELIVERABLE_CHUNK_BYTES", 8192)
    real_open = phone_routes._open_deliverable_file
    second_read_entered = threading.Event()
    release_second_read = threading.Event()
    closed_done = threading.Event()
    spies: list[Any] = []

    class _BufferedLockSpy:
        """Simulates CPython's io.BufferedReader C mutex: close() blocks while
        read() holds _c_lock. If _close_fh() called close() on the event loop
        while read() was in flight, the event loop would stall for the full wait."""

        def __init__(self, inner: Any) -> None:
            self._inner = inner
            self._c_lock = threading.Lock()
            self.reads = 0
            self.close_calls = 0
            self.read_thread_id: int | None = None
            self.close_thread_id: int | None = None

        @property
        def closed(self) -> bool:
            return self._inner.closed

        def read(self, n: int = -1) -> bytes:
            with self._c_lock:
                self.reads += 1
                self.read_thread_id = threading.get_ident()
                if self.reads == 2:
                    second_read_entered.set()
                    release_second_read.wait(timeout=3.0)
                return self._inner.read(n)

        def close(self) -> None:
            with self._c_lock:
                self.close_calls += 1
                self.close_thread_id = threading.get_ident()
                self._inner.close()
                closed_done.set()

    def _spy_open(*args: Any, **kwargs: Any):
        st, detail, info = real_open(*args, **kwargs)
        if info is None:
            return st, detail, info
        fh, leaf, suf, sz = info
        spy = _BufferedLockSpy(fh)
        spies.append(spy)
        return st, detail, (spy, leaf, suf, sz)

    monkeypatch.setattr(phone_routes, "_open_deliverable_file", _spy_open)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": f"/phone/sessions/{tid}/deliverables/file",
        "raw_path": f"/phone/sessions/{tid}/deliverables/file".encode(),
        "query_string": b"rel_path=slow.bin&download=1",
        "headers": [(b"host", b"127.0.0.1:8787")],
        "server": ("127.0.0.1", 8787),
        "client": ("127.0.0.1", 55556),
    }

    disconnect_gate = asyncio.Event()
    chunks_sent = 0
    disconnect_t0: list[float] = []

    async def _recv():
        await disconnect_gate.wait()
        disconnect_t0.append(time.monotonic())
        return {"type": "http.disconnect"}

    async def _send(msg):
        nonlocal chunks_sent
        if msg["type"] == "http.response.body" and msg.get("body"):
            chunks_sent += 1
            if chunks_sent == 1:
                # Wait until worker thread is blocked INSIDE the 2nd read() holding _c_lock
                async def _wait_and_disconnect():
                    while not second_read_entered.is_set():
                        await asyncio.sleep(0.005)
                    disconnect_gate.set()

                asyncio.create_task(_wait_and_disconnect())

    main_tid = threading.get_ident()
    await app(scope, _recv, _send)
    elapsed_after_disconnect = time.monotonic() - disconnect_t0[0]

    # Event loop MUST return immediately without waiting for release_second_read!
    assert elapsed_after_disconnect < 0.25, f"event loop stalled {elapsed_after_disconnect:.3f}s waiting on fh.close()"
    assert not release_second_read.is_set()
    assert len(spies) == 1
    assert spies[0].close_calls == 0, "must defer close while worker thread holds read lock"

    # Now let the worker read finish -> worker's finally closes fh once on worker thread
    release_second_read.set()
    assert await asyncio.to_thread(closed_done.wait, 2.0) is True
    assert spies[0].closed is True
    assert spies[0].close_calls == 1
    assert spies[0].close_thread_id == spies[0].read_thread_id
    assert spies[0].close_thread_id != main_tid


# =========================================================================== #
# 4. C3-C4 (P1): phone.py CheckRecord deliverables rel_path & no fabrication
# =========================================================================== #


def test_c3_c4_check_record_deliverables_preserve_subdir_dedupe_and_no_outside_fabrication(tmp_path):
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    ws = tmp_path / "ws"
    (ws / "reports").mkdir(parents=True)
    (ws / "sub").mkdir(parents=True)
    q4_xlsx = ws / "reports" / "q4.xlsx"
    q4_xlsx.write_bytes(b"q4-xlsx-bytes")
    budget_pdf = ws / "sub" / "budget.pdf"
    budget_pdf.write_bytes(b"%PDF-1.4\nbudget")

    outside_dir = tmp_path / "desktop_outside"
    outside_dir.mkdir()
    outside_pdf = outside_dir / "outside_tax.pdf"
    outside_pdf.write_bytes(b"%PDF-1.4\noutside-secret")

    tid = "chat_c3_c4"
    messages = [
        {
            "role": "assistant",
            "turnId": "t1",
            "documents": ["reports/q4.xlsx"],
        }
    ]
    with session_scope(platform.engine) as db:
        db.add(
            ChatThreadRecord(
                id=tid,
                title="C3-C4 Subdir & Outside Checks",
                setup_json=json.dumps({"workspace_dir": str(ws), "local_only": False}),
                messages_json=json.dumps(messages),
            )
        )
        db.add(
            CR.CheckRecord(
                thread_id=tid,
                turn_id="t1",
                check=CR.FILE_OPENS,
                file=str(q4_xlsx),
                result=CR.PASSED,
                detail="Clean workbook",
            )
        )
        db.add(
            CR.CheckRecord(
                thread_id=tid,
                turn_id="t2",
                check=CR.REQUIRED_FILE,
                file="sub/budget.pdf",
                result=CR.PASSED,
                detail="Clean budget PDF",
            )
        )
        db.add(
            CR.CheckRecord(
                thread_id=tid,
                turn_id="t3",
                check=CR.REQUIRED_FILE,
                file=str(outside_pdf),
                result=CR.PASSED,
                detail="Checked outside file",
            )
        )
        db.commit()

    client = TestClient(app)
    r = client.get(f"/phone/sessions/{tid}/deliverables")
    assert r.status_code == 200, r.text
    deliverables = r.json()["deliverables"]

    # 1. Subdir file in BOTH docs and CheckRecord appears ONCE with subdir rel_path (not "q4.xlsx"!)
    q4_entries = [d for d in deliverables if d["name"] == "q4.xlsx"]
    assert len(q4_entries) == 1, deliverables
    assert q4_entries[0]["rel_path"] == "reports/q4.xlsx"

    # 2. Subdir file ONLY in CheckRecord keeps "sub/budget.pdf" and downloads 200
    budget_entries = [d for d in deliverables if d["name"] == "budget.pdf"]
    assert len(budget_entries) == 1, deliverables
    assert budget_entries[0]["rel_path"] == "sub/budget.pdf"
    dl = client.get(
        f"/phone/sessions/{tid}/deliverables/file",
        params={"rel_path": budget_entries[0]["rel_path"]},
    )
    assert dl.status_code == 200
    assert dl.content == b"%PDF-1.4\nbudget"

    # 3. Out-of-workspace file MUST have empty rel_path (NEVER fabricated "outside_tax.pdf")
    outside_entries = [d for d in deliverables if d["name"] == "outside_tax.pdf"]
    assert len(outside_entries) == 1, deliverables
    assert outside_entries[0]["rel_path"] == ""


# =========================================================================== #
# 5 & 6. C3-C5 & C3-C6 (P1): Browser waiting promotion + Chrome socket guards
# =========================================================================== #


def test_c3_c5_waiting_promotion_defers_auto_grant_until_hello_and_restores_metadata(tmp_path, monkeypatch):
    from iron_jarvis.browser import protocol as P
    from tests.test_browser_pairing_v1235 import _ADDON_ORIGIN, FakeConfig, _BoundedReader, _RouteDeps

    monkeypatch.setattr(browser_routes, "_ACCESS_POLL_S", 0.05)
    cfg = FakeConfig()
    cfg.browser_access = "off"
    store = PairingStore(open_db(tmp_path / "c3_c5.db"))
    backend = ExtensionBackend()
    runtime = BrowserRuntime(backend=backend, config=cfg, pairing=store)
    app = FastAPI()
    browser_routes.register(app, _RouteDeps(runtime))

    auto_grant_calls: list[dict[str, Any]] = []

    def _spy_auto_grant(rt: Any, conn: Any) -> None:
        auto_grant_calls.append({"hello_seen": bool(getattr(conn, "hello_seen", False)), "host_perm": conn.host_permission})

    monkeypatch.setattr(browser_routes, "_schedule_auto_grant", _spy_auto_grant)

    with TestClient(app) as client:
        # First pair to obtain a real pairing token, then disconnect
        with client.websocket_connect(
            "/browser/ws?pairing=1", headers={"Origin": _ADDON_ORIGIN}
        ) as ws_pair:
            pair_reader = _BoundedReader(ws_pair)
            req_id = pair_reader.frame(P.FRAME_PAIRING_REQUIRED)["request_id"]
            ws_pair.send_json(P.pairing_ack_frame(req_id))
            r_pair = client.post("/browser/pair", json={"request_id": req_id})
            assert r_pair.status_code == 200, r_pair.text
            token = pair_reader.frame(P.FRAME_PAIRED)["token"]
            pair_reader.frame(P.FRAME_READY)

        auto_grant_calls.clear()

        # Reconnect WITH the pairing token while Browser access is OFF ->
        # socket starts directly in _waiting(), which discards the initial hello.
        with client.websocket_connect(
            f"/browser/ws?token={token}", headers={"Origin": _ADDON_ORIGIN}
        ) as ws:
            reader = _BoundedReader(ws)
            ready_off = reader.frame(P.FRAME_READY)
            assert ready_off["active"] is False

            # Initial hello sent on open while waiting is discarded by _waiting()
            ws.send_json(
                {
                    "type": "browser.hello",
                    "extension_id": "ext_c3_c5",
                    "extension_version": "1.808.0",
                    "host_permission": True,
                    "browser": {"name": "Chrome", "version": "135"},
                    "browser_session": "sess_c3_c5",
                }
            )
            time.sleep(0.05)

            # User turns Browser access ON -> daemon promotes waiting socket
            cfg.browser_access = "interactive"

            ready_on = reader.frame(P.FRAME_READY)
            assert ready_on["active"] is True
            assert ready_on["access"] == "interactive"

            # C3-C5 daemon side: _schedule_auto_grant MUST NOT have fired before hello_seen!
            assert backend.connection is not None
            assert backend.connection.hello_seen is False
            assert auto_grant_calls == [], f"auto-grant ran prematurely before hello: {auto_grant_calls}"

            # Add-on re-sends browser.hello on active false -> true promotion
            ws.send_json(
                {
                    "type": "browser.hello",
                    "extension_id": "ext_c3_c5",
                    "extension_version": "1.808.0",
                    "host_permission": True,
                    "browser": {"name": "Chrome", "version": "135"},
                    "browser_session": "sess_c3_c5",
                }
            )

            deadline = time.monotonic() + 2.0
            status: dict[str, Any] = {}
            while time.monotonic() < deadline:
                status = client.get("/browser/status").json()
                if status.get("host_permission") is True and auto_grant_calls:
                    break
                time.sleep(0.02)

            assert status["connected"] is True
            assert status["host_permission"] is True
            assert status["extension_version"] == "1.808.0"
            assert status["browser_name"] == "Chrome"
            assert status["browser_version"] == "135"
            assert backend.connection.hello_seen is True
            assert backend.connection.browser_session == "sess_c3_c5"
            assert auto_grant_calls == [{"hello_seen": True, "host_perm": True}]


def test_c3_c5_and_c3_c6_chrome_socket_source_contract():
    sock_src = _read_lf(ADDON_DIR / "src" / "bridge" / "socket.ts")
    vitest_c3 = _read_lf(REPO_ROOT / "dashboard" / "__tests__" / "c3-addon-bridge.test.ts")

    # C3-C5: onReady re-announces browser.hello on active false -> true
    assert "const wasInactive = !this.active;" in sock_src
    assert "if (wasInactive && this.active && this.token)" in sock_src
    assert "void this.announce();" in sock_src

    # C3-C6: onMessage, onClose, error, and onOpen guard against stale sockets
    assert "private onClose(ws: WebSocket, event: CloseEvent): void" in sock_src
    assert "private async onMessage(ws: WebSocket, event: MessageEvent): Promise<void>" in sock_src
    assert sock_src.count("if (ws !== this.ws)") >= 6

    # Runtime Vitest suite exists in dashboard/__tests__/c3-addon-bridge.test.ts
    assert "C3-C5" in vitest_c3 and "C3-C6" in vitest_c3


# =========================================================================== #
# 7. C3-C7 (P1 / Security): Electron permission allowlist + origin scoping
# =========================================================================== #


@requires_node
def test_c3_c7_electron_permissions_restricted_to_dashboard_and_wake_html(tmp_path):
    src = _read_lf(MAIN_JS)
    wake_path = (REPO_ROOT / "desktop" / "wake.html").resolve()
    other_wake = (tmp_path / "evil" / "wake.html").resolve()
    loading_path = (REPO_ROOT / "desktop" / "loading.html").resolve()

    perm_set_start = src.index("const ALLOWED_DASHBOARD_PERMISSIONS = new Set([")
    perm_set_end = src.index("]);", perm_set_start) + 3
    allowed_perms_decl = src[perm_set_start:perm_set_end]

    out = _run_node_json(
        "\n".join(
            [
                'const path = require("path");',
                'const { fileURLToPath, pathToFileURL } = require("url");',
                "const DASHBOARD_PORT = 8788;",
                "const DASHBOARD_ORIGINS = new Set(['http://localhost:8788', 'http://127.0.0.1:8788']);",
                f"const WAKE_HTML = {json.dumps(str(wake_path))};",
                "const __origDirname = __dirname;",
                f"const fakeDir = {json.dumps(str(wake_path.parent))};",
                "function desktopLog() {}",
                "let reqHandler = null, checkHandler = null;",
                "const session = { defaultSession: {",
                "  setPermissionRequestHandler(fn) { reqHandler = fn; },",
                "  setPermissionCheckHandler(fn) { checkHandler = fn; },",
                "} };",
                allowed_perms_decl,
                _lift_js_block(src, "function isWakePageUrl(").replace("__dirname", "fakeDir"),
                _lift_js_block(src, "function isPermissionAllowed(").replace("__dirname", "fakeDir"),
                _lift_js_block(src, "function installMediaPermissions("),
                "installMediaPermissions();",
                "const askReq = (wcUrl, perm, details) => {",
                "  let ans = null;",
                "  reqHandler({ getURL: () => wcUrl }, perm, (v) => { ans = v; }, details);",
                "  return ans;",
                "};",
                "const askChk = (wcUrl, perm, reqOrigin, details) =>",
                "  checkHandler({ getURL: () => wcUrl }, perm, reqOrigin, details);",
                f"const wakeFileUrl = pathToFileURL({json.dumps(str(wake_path))}).href;",
                f"const evilWakeUrl = pathToFileURL({json.dumps(str(other_wake))}).href;",
                f"const loadingFileUrl = pathToFileURL({json.dumps(str(loading_path))}).href;",
                "const res = {",
                # Dashboard allowed permissions (request + check), including in-window notifications
                "  dashMediaReq: askReq('http://localhost:8788/chat', 'media', { requestingUrl: 'http://localhost:8788/chat', isMainFrame: true }),",
                "  dashMediaChk: askChk('http://localhost:8788/chat', 'media', 'http://localhost:8788', { isMainFrame: true }),",
                "  dashMedia127Req: askReq('http://127.0.0.1:8788/chat', 'mediaKeySystem', { requestingUrl: 'http://127.0.0.1:8788/chat' }),",
                "  dashClipWriteChk: askChk('http://127.0.0.1:8788/chat', 'clipboard-sanitized-write', 'http://127.0.0.1:8788', {}),",
                "  dashNotifyReq: askReq('http://localhost:8788/chat', 'notifications', { requestingUrl: 'http://localhost:8788/chat', isMainFrame: true }),",
                "  dashNotifyChk: askChk('http://localhost:8788/chat', 'notifications', 'http://localhost:8788', {}),",
                # Dashboard DENIED dangerous permissions
                "  dashGeoReq: askReq('http://localhost:8788/chat', 'geolocation', { requestingUrl: 'http://localhost:8788/chat' }),",
                "  dashDisplayReq: askReq('http://localhost:8788/chat', 'display-capture', { requestingUrl: 'http://localhost:8788/chat' }),",
                "  dashClipReadReq: askReq('http://localhost:8788/chat', 'clipboard-read', { requestingUrl: 'http://localhost:8788/chat' }),",
                "  dashUsbReq: askReq('http://localhost:8788/chat', 'usb', { requestingUrl: 'http://localhost:8788/chat' }),",
                "  dashHidChk: askChk('http://localhost:8788/chat', 'hid', 'http://localhost:8788', {}),",
                "  dashSerialReq: askReq('http://localhost:8788/chat', 'serial', { requestingUrl: 'http://localhost:8788/chat' }),",
                "  dashOpenExtReq: askReq('http://localhost:8788/chat', 'openExternal', { requestingUrl: 'http://localhost:8788/chat' }),",
                # Untrusted iframes inside dashboard (BrowserPreview localhost:3000 & PluginScreenFrame evil.example)
                "  iframeDevMediaReq: askReq('http://localhost:8788/code', 'media', { requestingUrl: 'http://127.0.0.1:3000/', isMainFrame: false }),",
                "  iframeDevMediaChk: askChk('http://localhost:8788/code', 'media', 'http://127.0.0.1:3000', { embeddingOrigin: 'http://localhost:8788', isMainFrame: false }),",
                "  iframeDevNotifyReq: askReq('http://localhost:8788/code', 'notifications', { requestingUrl: 'http://127.0.0.1:3000/', isMainFrame: false }),",
                "  iframePluginMediaReq: askReq('http://localhost:8788/apps', 'media', { requestingUrl: 'https://evil.example/widget', isMainFrame: false }),",
                "  iframePluginNotifyChk: askChk('http://localhost:8788/apps', 'notifications', 'https://evil.example', { embeddingOrigin: 'http://localhost:8788', isMainFrame: false }),",
                "  iframePluginClipChk: askChk('http://localhost:8788/apps', 'clipboard-sanitized-write', 'https://evil.example', { embeddingOrigin: 'http://localhost:8788', isMainFrame: false }),",
                "  spoofUserinfoReq: askReq('http://localhost:8788/chat', 'media', { requestingUrl: 'http://localhost:8788@evil.example/' }),",
                "  sandboxNullIframeChk: askChk('http://localhost:8788/chat', 'media', 'null', { isMainFrame: false }),",
                # Opaque 'null' origin bypass attempts with dashboard requestingUrl MUST be denied
                "  opaqueNullReqOrigin: askChk('http://localhost:8788/chat', 'media', 'null', { requestingUrl: 'http://localhost:8788/chat' }),",
                "  opaqueNullSecOrigin: askReq('http://localhost:8788/chat', 'media', { requestingUrl: 'http://localhost:8788/chat', securityOrigin: 'null' }),",
                "  opaqueNullMixedChk: askChk('http://localhost:8788/chat', 'media', 'http://localhost:8788', { securityOrigin: 'null' }),",
                # Hidden wake.html: media ONLY, main frame ONLY, exact file path ONLY (2-slash, 3-slash, and full file URL)
                "  wakeMediaReq: askReq(wakeFileUrl, 'media', { requestingUrl: wakeFileUrl, isMainFrame: true }),",
                "  wakeMediaChkTwoSlash: askChk(wakeFileUrl, 'media', 'file://', { isMainFrame: true }),",
                "  wakeMediaChkThreeSlash: askChk(wakeFileUrl, 'media', 'file:///', { securityOrigin: 'file:///', isMainFrame: true }),",
                "  wakeMediaChkFullFileUrl: askChk(wakeFileUrl, 'media', wakeFileUrl, { isMainFrame: true }),",
                "  wakeNotifyReq: askReq(wakeFileUrl, 'notifications', { requestingUrl: wakeFileUrl, isMainFrame: true }),",
                "  wakeNotifyChkThreeSlash: askChk(wakeFileUrl, 'notifications', 'file:///', { isMainFrame: true }),",
                "  wakeGeoReq: askReq(wakeFileUrl, 'geolocation', { requestingUrl: wakeFileUrl, isMainFrame: true }),",
                "  wakeClipReq: askReq(wakeFileUrl, 'clipboard-sanitized-write', { requestingUrl: wakeFileUrl, isMainFrame: true }),",
                "  wakeSubframeReq: askReq(wakeFileUrl, 'media', { requestingUrl: wakeFileUrl, isMainFrame: false }),",
                "  evilFileWakeReq: askReq(evilWakeUrl, 'media', { requestingUrl: evilWakeUrl, isMainFrame: true }),",
                "  evilFileOriginOnWakeWc: askChk(wakeFileUrl, 'media', evilWakeUrl, { isMainFrame: true }),",
                "  loadingFileReq: askReq(loadingFileUrl, 'media', { requestingUrl: loadingFileUrl, isMainFrame: true }),",
                "  loadingFileThreeSlashChk: askChk(loadingFileUrl, 'media', 'file:///', { isMainFrame: true }),",
                "};",
                "console.log(JSON.stringify(res));",
            ]
        ),
        tmp_path,
        "c3_c7_permissions_pin.js",
    )
    assert out["dashMediaReq"] is True
    assert out["dashMediaChk"] is True
    assert out["dashMedia127Req"] is True
    assert out["dashClipWriteChk"] is True
    assert out["dashNotifyReq"] is True
    assert out["dashNotifyChk"] is True

    assert out["dashGeoReq"] is False
    assert out["dashDisplayReq"] is False
    assert out["dashClipReadReq"] is False
    assert out["dashUsbReq"] is False
    assert out["dashHidChk"] is False
    assert out["dashSerialReq"] is False
    assert out["dashOpenExtReq"] is False

    assert out["iframeDevMediaReq"] is False
    assert out["iframeDevMediaChk"] is False
    assert out["iframeDevNotifyReq"] is False
    assert out["iframePluginMediaReq"] is False
    assert out["iframePluginNotifyChk"] is False
    assert out["iframePluginClipChk"] is False
    assert out["spoofUserinfoReq"] is False
    assert out["sandboxNullIframeChk"] is False
    assert out["opaqueNullReqOrigin"] is False
    assert out["opaqueNullSecOrigin"] is False
    assert out["opaqueNullMixedChk"] is False

    assert out["wakeMediaReq"] is True
    assert out["wakeMediaChkTwoSlash"] is True
    assert out["wakeMediaChkThreeSlash"] is True
    assert out["wakeMediaChkFullFileUrl"] is True
    assert out["wakeNotifyReq"] is False
    assert out["wakeNotifyChkThreeSlash"] is False
    assert out["wakeGeoReq"] is False
    assert out["wakeClipReq"] is False
    assert out["wakeSubframeReq"] is False
    assert out["evilFileWakeReq"] is False
    assert out["evilFileOriginOnWakeWc"] is False
    assert out["loadingFileReq"] is False
    assert out["loadingFileThreeSlashChk"] is False


# =========================================================================== #
# 8. C3-C8 (P1): Linux daemon-pid.json exit-75 non-clobber & post-sweep unlink
# =========================================================================== #


@requires_node
def test_c3_c8_linux_daemon_pid_exit75_and_post_sweep_unlink(tmp_path):
    src = _read_lf(MAIN_JS)

    # Source contract: startService does NOT clobber on spawn; shutdown does NOT unlink pre-sweep
    start_fn = _lift_js_block(src, "function startService(")
    assert "writeLinuxDaemonPid(" not in start_fn
    shutdown_fn = _lift_js_block(src, "function shutdown(")
    assert "clearLinuxDaemonPid(" not in shutdown_fn
    apply_upd_fn = _lift_js_block(src, "function applyPendingUpdate(")
    assert apply_upd_fn.index("sweepOrphanDaemons()") < apply_upd_fn.index("clearLinuxDaemonPid()")

    out = _run_node_json(
        "\n".join(
            [
                'const path = require("path");',
                'const { EventEmitter } = require("events");',
                'Object.defineProperty(process, "platform", { value: "linux" });',
                'Object.defineProperty(process, "pid", { value: 100 });',
                "let live5000 = true;",
                "const procLinks = {",
                "  '/proc/5000/exe': '/tmp/.mount_Iron-JOLD50/resources/daemon/ironjarvis',",
                "};",
                "const procFiles = {",
                "  '/proc/5000/stat': '5000 (ironjarvis) S 1 5000 5000 0 -1 0',",
                "  '/proc/5000/cmdline': '',",
                "};",
                "const files = {};",
                "const unlinkEvents = [];",
                "const fs = {",
                "  readdirSync() { return live5000 ? ['100', '5000'] : ['100']; },",
                "  readlinkSync(p) { const k = p.replace(/\\\\/g, '/'); if (live5000 && procLinks[k]) return procLinks[k]; throw new Error('ENOENT'); },",
                "  readFileSync(p) { const k = p.replace(/\\\\/g, '/'); if (live5000 && procFiles[k] !== undefined) return procFiles[k]; if (files[k] !== undefined) return files[k]; throw new Error('ENOENT'); },",
                "  writeFileSync(p, data) { files[p.replace(/\\\\/g, '/')] = String(data); },",
                "  unlinkSync(p) { const k = p.replace(/\\\\/g, '/'); unlinkEvents.push(k); delete files[k]; },",
                "};",
                "const LINUX_SWEEP_WAIT_MS = 60, LINUX_SWEEP_POLL_MS = 20;",
                "let IS_PACKAGED = true, userDataDir = '/home/u/.config/Iron Jarvis', REPO_ROOT = '/repo';",
                "let shuttingDown = false, isQuitting = false, windowsSessionEnding = false;",
                "let daemonProc = null, dashboardProc = null;",
                "const _services = {};",
                "function codeHostHome() { return ''; } function codeHostRecord() { return null; }",
                "function ownDaemonDirs() { return ['/tmp/.mount_Iron-JNEW99/resources/daemon']; }",
                "function knownDaemonPids() { return []; } function desktopLog() {} function fileLogger() { return () => {}; }",
                "function refreshTrayMenu() {} function armDashboardReload() {} function adoptOrReplaceExistingDaemon() {}",
                "function isWindowsShutdownExit() { return false; } function markTrayHealthy() {} function verifyInstallIntegrity() { return { ok: true }; }",
                "const sigs = [];",
                "process.kill = (pid, sig) => {",
                "  if (Math.abs(pid) === 5000 && !live5000) throw Object.assign(new Error('ESRCH'), { code: 'ESRCH' });",
                "  sigs.push([pid, sig]);",
                "  if (Math.abs(pid) === 5000 && sig === 'SIGKILL') live5000 = false;",
                "};",
                "let _recordedLinuxDaemonPid = 0;",
                _lift_js_block(src, "function linuxDaemonRootDir("),
                _lift_js_block(src, "function linuxDaemonPidPath("),
                _lift_js_block(src, "function writeLinuxDaemonPid("),
                _lift_js_block(src, "function readLinuxDaemonPid("),
                _lift_js_block(src, "function clearLinuxDaemonPid("),
                _lift_js_block(src, "function isLinuxZombiePid("),
                _lift_js_block(src, "function listLinuxDaemonProcesses("),
                _lift_js_block(src, "function pickLinuxOwnDaemonPids("),
                _lift_js_block(src, "function isExistingRecordedLinuxDaemonLive("),
                _lift_js_block(src, "function recordReadyLinuxDaemonPid("),
                _lift_js_block(src, "function _sleepSyncMs("),
                _lift_js_block(src, "function waitAndKillLinuxPidsSync("),
                _lift_js_block(src, "function sweepLinuxOrphanDaemons("),
                _lift_js_block(src, "function killChild("),
                _lift_js_block(src, "function shutdown("),
                _lift_js_block(src, "function startService("),
                # 1. Prior live AppImage daemon PID 5000 recorded in daemon-pid.json
                "writeLinuxDaemonPid(5000);",
                # 2. startService spawns new child PID 6000 -> MUST NOT clobber PID 5000!
                "const child6000 = Object.assign(new EventEmitter(), { pid: 6000, exitCode: null, signalCode: null, kill() {} });",
                "startService('daemon', () => child6000);",
                "const pidAfterSpawn = readLinuxDaemonPid();",
                # 3. Premature readiness check while PID 5000 is still live -> MUST NOT clobber PID 5000!
                "const recDuringRace = recordReadyLinuxDaemonPid('/proc');",
                "const pidAfterRace = readLinuxDaemonPid();",
                # 4. Child 6000 exits 75 and session adopts PID 5000 -> recordReadyLinuxDaemonPid refuses!
                "child6000.exitCode = 75; _services.daemon.adopted = true;",
                "const recWhenAdopted = recordReadyLinuxDaemonPid('/proc');",
                "const pidAfterAdopt = readLinuxDaemonPid();",
                # 5. shutdown('update') runs BEFORE sweepLinuxOrphanDaemons -> MUST NOT unlink daemon-pid.json yet!
                "shutdown('update');",
                "const pidAfterShutdown = readLinuxDaemonPid();",
                "const unlinksAfterShutdown = unlinkEvents.slice();",
                # 6. sweepLinuxOrphanDaemons runs -> reads PID 5000, kills it, THEN unlinks daemon-pid.json!
                "sweepLinuxOrphanDaemons({ procDir: '/proc' });",
                "const sigsDuringSweep = sigs.slice();",
                "const pidAfterSweep = readLinuxDaemonPid();",
                "const unlinksAfterSweep = unlinkEvents.slice();",
                # 7. Fresh boot (PID 5000 dead) -> child 7000 passes readiness -> writes PID 7000!
                "shuttingDown = false; _services.daemon.adopted = false;",
                "daemonProc = { pid: 7000, exitCode: null, signalCode: null };",
                "const recFresh = recordReadyLinuxDaemonPid('/proc');",
                "const pidFresh = readLinuxDaemonPid();",
                "console.log(JSON.stringify({ pidAfterSpawn, recDuringRace, pidAfterRace, recWhenAdopted, pidAfterAdopt, pidAfterShutdown, unlinksAfterShutdown, sigsDuringSweep, pidAfterSweep, unlinksAfterSweep, recFresh, pidFresh }));",
            ]
        ),
        tmp_path,
        "c3_c8_linux_pid_lifecycle.js",
    )
    assert out["pidAfterSpawn"]["pid"] == 5000
    assert out["recDuringRace"] is False
    assert out["pidAfterRace"]["pid"] == 5000
    assert out["recWhenAdopted"] is False
    assert out["pidAfterAdopt"]["pid"] == 5000
    assert out["pidAfterShutdown"]["pid"] == 5000
    assert out["unlinksAfterShutdown"] == []
    assert [-5000, "SIGTERM"] in out["sigsDuringSweep"]
    assert [-5000, "SIGKILL"] in out["sigsDuringSweep"]
    assert out["pidAfterSweep"] is None
    assert any(p.endswith("daemon-pid.json") for p in out["unlinksAfterSweep"])
    assert out["recFresh"] is True
    assert out["pidFresh"]["pid"] == 7000


# =========================================================================== #
# 9. C3-C9 (P2): PhoneDoor own_origin() strips :443 / :80 / trailing dot
# =========================================================================== #


def test_c3_c9_phone_door_own_origin_strips_default_ports_and_trailing_dot():
    scope_http = {"scheme": "http"}
    scope_https = {"scheme": "https"}

    # HTTPS :443 & trailing dot normalized so browser Origin matches (no 403 CSRF)
    assert PDOOR.own_origin(scope_http, {"host": "my-pc.tailnet.ts.net:443"}, secure=True) == "https://my-pc.tailnet.ts.net"
    assert PDOOR.own_origin(scope_http, {"host": "my-pc.tailnet.ts.net.:443"}, secure=True) == "https://my-pc.tailnet.ts.net"
    assert PDOOR.own_origin(scope_https, {"host": "my-pc.tailnet.ts.net."}, secure=False) == "https://my-pc.tailnet.ts.net"
    assert PDOOR.origin_ok(
        scope_http,
        {"host": "my-pc.tailnet.ts.net:443", "origin": "https://my-pc.tailnet.ts.net"},
        secure=True,
    ) is True
    assert PDOOR.origin_ok(
        scope_http,
        {"host": "my-pc.tailnet.ts.net.:443", "origin": "https://my-pc.tailnet.ts.net"},
        secure=True,
    ) is True

    # HTTP :80 & IPv6 bracketed default ports normalized
    assert PDOOR.own_origin(scope_http, {"host": "100.64.1.10:80"}) == "http://100.64.1.10"
    assert PDOOR.origin_ok(
        scope_http,
        {"host": "100.64.1.10:80", "origin": "http://100.64.1.10"},
    ) is True
    assert PDOOR.own_origin(scope_http, {"host": "[fd7a:115c:a1e0::1]:80"}) == "http://[fd7a:115c:a1e0::1]"
    assert PDOOR.own_origin(scope_http, {"host": "[fd7a:115c:a1e0::1]:443"}, secure=True) == "https://[fd7a:115c:a1e0::1]"

    # Non-default ports MUST be preserved; mismatched default ports MUST NOT be stripped
    assert PDOOR.own_origin(scope_http, {"host": "100.64.1.10:8789"}) == "http://100.64.1.10:8789"
    assert PDOOR.own_origin(scope_http, {"host": "my-pc.tailnet.ts.net:8443"}, secure=True) == "https://my-pc.tailnet.ts.net:8443"
    assert PDOOR.own_origin(scope_http, {"host": "100.64.1.10:443"}) == "http://100.64.1.10:443"
    assert PDOOR.own_origin(scope_https, {"host": "my-pc.tailnet.ts.net:80"}) == "https://my-pc.tailnet.ts.net:80"
    assert PDOOR.origin_ok(
        scope_http,
        {"host": "100.64.1.10:8789", "origin": "http://100.64.1.10"},
    ) is False
    assert PDOOR.origin_ok(
        scope_http,
        {"host": "my-pc.tailnet.ts.net:443", "origin": "https://evil.example"},
        secure=True,
    ) is False


# =========================================================================== #
# 10. C3-C10 (P2): Renderer watchdog paused & reset on suspend/resume grace
# =========================================================================== #


@requires_node
def test_c3_c10_renderer_watchdog_paused_and_reset_on_suspend_and_resume(tmp_path):
    src = _read_lf(MAIN_JS)
    out = _run_node_json(
        "\n".join(
            [
                'const { EventEmitter } = require("events");',
                "let shuttingDown = false, isQuitting = false;",
                "let _systemSuspended = false, _resumeGraceUntil = 0, _dwMissed = 0;",
                "const RESUME_WATCHDOG_GRACE_MS = 15000;",
                "const PEER_SYNC_RESUME_DELAY_MS = 60000;",
                "const WATCHDOG_PING_MS = 1000, WATCHDOG_MISSED_LIMIT = 2;",
                "let _wdTimer = null, _wdMissed = 0, _wdUnresponsiveTimer = null, _wdPongInstalled = false;",
                "const recoveries = [], pings = [];",
                "function recoverRenderer(why) { recoveries.push(why); }",
                "function rendererLog() {} function desktopLog() {} function reportIncident() {} function recoveryAllowed() { return true; } function recoveryExhausted() {} function notifyRecovered() {}",
                "function reconnectDaemonEvents() {} function notifyAllWindowsDaemonReady() {}",
                "function kickPeerSyncOnResume() {}",
                "const ipcMain = { on() {} };",
                # Fake deterministic timers
                "let nextId = 1;",
                "const timeouts = new Map();",
                "let intervalFn = null;",
                "global.setTimeout = (fn, ms) => { const id = nextId++; timeouts.set(id, { fn, ms }); return { id, unref() {} }; };",
                "global.clearTimeout = (h) => { if (h && h.id) timeouts.delete(h.id); };",
                "global.setInterval = (fn) => { intervalFn = fn; return 999; };",
                "global.clearInterval = () => { intervalFn = null; };",
                "const wc = Object.assign(new EventEmitter(), { isLoading: () => false, send: (ch) => pings.push(ch), reload() {} });",
                "let mainWin = Object.assign(new EventEmitter(), { webContents: wc, isDestroyed: () => false, isVisible: () => true, isMinimized: () => false });",
                _lift_js_block(src, "function handlePowerSuspend("),
                _lift_js_block(src, "function handlePowerResume("),
                _lift_js_block(src, "function installWatchdogPong("),
                _lift_js_block(src, "function installRendererWatchdog("),
                "installRendererWatchdog(mainWin);",
                # Pre-suspend: 2 missed heartbeats + pending unresponsive timer
                "intervalFn(); intervalFn();",
                "wc.emit('unresponsive');",
                "const preSuspendMissed = _wdMissed;",
                "const preSuspendHadTimer = _wdUnresponsiveTimer !== null;",
                # 1. Suspend resets _wdMissed & cancels _wdUnresponsiveTimer
                "handlePowerSuspend();",
                "const postSuspendMissed = _wdMissed;",
                "const postSuspendTimerNull = _wdUnresponsiveTimer === null;",
                # 2. While suspended: unresponsive & 5 heartbeat ticks do NOT recover
                "wc.emit('unresponsive');",
                "for (let i = 0; i < 5; i++) intervalFn();",
                "const recoveriesWhileSuspended = recoveries.slice();",
                # 3. Resume sets 15s grace, resets counters; unresponsive & 5 ticks inside grace do NOT recover
                "handlePowerResume();",
                "wc.emit('unresponsive');",
                "for (let i = 0; i < 5; i++) intervalFn();",
                "const recoveriesInGrace = recoveries.slice();",
                "const missedInGrace = _wdMissed;",
                # 4. After grace expires: watchdog resumes normally for BOTH heartbeat & unresponsive
                "_resumeGraceUntil = Date.now() - 1;",
                "for (let i = 0; i < 3; i++) intervalFn();",
                "wc.emit('unresponsive');",
                "for (const [id, t] of Array.from(timeouts.entries())) { if (t.ms === 5000) { timeouts.delete(id); t.fn(); } }",
                "console.log(JSON.stringify({ preSuspendMissed, preSuspendHadTimer, postSuspendMissed, postSuspendTimerNull, recoveriesWhileSuspended, recoveriesInGrace, missedInGrace, finalRecoveries: recoveries }));",
            ]
        ),
        tmp_path,
        "c3_c10_renderer_watchdog_pin.js",
    )
    assert out["preSuspendMissed"] == 2
    assert out["preSuspendHadTimer"] is True
    assert out["postSuspendMissed"] == 0
    assert out["postSuspendTimerNull"] is True
    assert out["recoveriesWhileSuspended"] == []
    assert out["recoveriesInGrace"] == []
    assert out["missedInGrace"] == 0
    assert out["finalRecoveries"] == ["heartbeat", "unresponsive"]


# =========================================================================== #
# 11. C3-C11 (P2): _connectDaemonEvents() arms stale timer during CONNECTING
# =========================================================================== #


@requires_node
def test_c3_c11_daemon_events_connecting_stall_trips_stale_watchdog(tmp_path):
    src = _read_lf(MAIN_JS)
    out = _run_node_json(
        "\n".join(
            [
                "let shuttingDown = false, isQuitting = false;",
                "let _daemonEventsStarted = true, _daemonEventsConnected = false, _daemonEventsAttempts = 0;",
                "let _daemonEventsForceReconnected = false, _daemonEventsLastId = '', _daemonEventsWs = null;",
                "const _daemonEventListeners = new Set();",
                "const _daemonEventConnectListeners = new Set();",
                "const DAEMON_PORT = 8787, authToken = 'tok_c3_c11';",
                "const DAEMON_EVENTS_STALE_MS = 50;",
                "let retryCalls = 0;",
                "function _scheduleDaemonEventsRetry() { retryCalls += 1; }",
                "let wsInst = null;",
                "class StalledWS {",
                "  constructor(url) { this.url = url; this.readyState = 0; this.closed = false; wsInst = this; }",
                "  close() { this.closed = true; this.readyState = 3; }",
                "}",
                "global.WebSocket = StalledWS;",
                _lift_js_block(src, "function _connectDaemonEvents("),
                "_connectDaemonEvents();",
                "const armedImmediately = Boolean(wsInst && wsInst._ijStaleTimer);",
                # Never call wsInst.onopen — handshake stays wedged in CONNECTING!
                "setTimeout(() => {",
                "  console.log(JSON.stringify({",
                "    armedImmediately,",
                "    closed: wsInst.closed,",
                "    wsCleared: _daemonEventsWs === null,",
                "    forceReconnected: _daemonEventsForceReconnected,",
                "    retryCalls,",
                "  }));",
                "}, 110);",
            ]
        ),
        tmp_path,
        "c3_c11_connecting_stall_pin.js",
    )
    assert out["armedImmediately"] is True
    assert out["closed"] is True
    assert out["wsCleared"] is True
    assert out["forceReconnected"] is True
    assert out["retryCalls"] == 1
