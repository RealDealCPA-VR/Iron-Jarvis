"""Cycle 4 Track 4C (`doer-c4-devices`) — Cross-Device, Phone, Peer, Desktop & Bridge tests.

Covers all 8 Cycle 4 verified findings (NEVER imports extensions/chrome/node_modules):
1. C4-4C-1 (P1): `desktop/main.js:daemonPortHeld()` treats Windows `SO_EXCLUSIVEADDRUSE`
                 `EACCES` as port-held (both real dual-stack socket probe on Windows and
                 platform-matrix Node harness), so `restartAdoptedDaemonTidy` sweeps a
                 held adopted daemon instead of treating it as free.
2. C4-4C-2 (P1): `daemon/cli.py:serve` delegates directly to `serve_fast.run_serve(...)`
                 and re-exports `_port_in_use`, `_is_loopback_host`, `_is_ironjarvis_daemon`
                 from `serve_fast` so `uv run ironjarvis serve` gets dual-stack IPv6+IPv4
                 bind and dual-family preflight while preserving monkeypatch seams.
3. C4-4C-3 (P1): `peers/model_relay.py` only stamps global `_peer_models_last_sync_at` on
                 full syncs (`peer_name is None`), tags full-sync tasks (`_ij_full_sync`),
                 tracks `_peer_model_full_sync_pending` separately so single-peer syncs never
                 block/hijack full syncs, and starts a forced wake sync immediately during
                 the cross-thread pending window without duplicate task creation.
4. C4-4C-4 (P1): `extensions/chrome/src/bridge/socket.ts` passes `ws` into `answerCommand`,
                 `answerDirective`, and `sendResponse` and drops stale responses whenever
                 `ws !== this.ws` (runtime pinned in `dashboard/__tests__/c4-addon-bridge.test.ts`).
5. C4-4C-5 (P2): `desktop/main.js:isPermissionAllowed` rejects non-null `secOrigin`
                 mismatches when `!reqUrl` (both `reqOrigin` and `secOrigin` must parse as
                 `http(s):` URLs with identical `.origin` in `origins`).
6. C4-4C-6 (P2): `desktop/main.js` Linux `SIGINT`/`SIGTERM` drives `before-quit` via
                 `app.quit()` (never setting `shuttingDown` first) so `sweepOwnDaemonOnQuit()`
                 and `clearLinuxDaemonPid()` run in order; repeated signal or `will-quit`
                 when `before-quit` was skipped cleans up `daemon-pid.json` too.
7. C4-4C-7 (P2): `serve_fast.run_serve` normalizes bracketed IPv6 host literals (`"[::]"`,
                 `"[::1]"`) before auth checks, preflight probing, dual-stack bind, and
                 `uvicorn.run`.
8. C4-4C-8 (P2): `phone/door.py:PhoneDoor._socket` wraps `touch()`, `who()`, and `self.app(...)`
                 under `try: ... finally: drop_socket(phone_id, number)` so errors or
                 cancellation never leak a closer in `row.sockets`.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
from fastapi import FastAPI
from typer.testing import CliRunner

from iron_jarvis.core.db import open_db
from iron_jarvis.daemon import cli as cli_mod
from iron_jarvis.daemon import serve_fast
from iron_jarvis.peers import model_relay as MR
from iron_jarvis.phone.devices import PhoneDevices, PhoneError, store_for as phone_store_for
from iron_jarvis.phone.door import PhoneDoor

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
# 1. C4-4C-1 (P1): Windows SO_EXCLUSIVEADDRUSE EACCES in daemonPortHeld()
# =========================================================================== #


@requires_node
def test_c4_4c_1_daemon_port_held_handles_win32_eacces_and_real_dual_stack_socket(tmp_path):
    src = _read_lf(MAIN_JS)
    daemon_port_held_src = _lift_js_block(src, "function daemonPortHeld(")
    wait_free_src = _lift_js_block(src, "function waitForDaemonPortFree(")
    restart_adopted_src = _lift_js_block(src, "function restartAdoptedDaemonTidy(")

    # (a) Platform matrix with deterministic error codes + restartAdoptedDaemonTidy sweep
    out = _run_node_json(
        "\n".join(
            [
                'const { EventEmitter } = require("events");',
                "let currentErrCode = null;",
                "const net = {",
                "  createServer() {",
                "    const ee = new EventEmitter();",
                "    ee.listen = (_opts, cb) => {",
                "      if (currentErrCode) {",
                "        process.nextTick(() => ee.emit('error', Object.assign(new Error(currentErrCode), { code: currentErrCode })));",
                "      } else {",
                "        process.nextTick(cb);",
                "      }",
                "    };",
                "    ee.close = (cb) => process.nextTick(cb);",
                "    return ee;",
                "  },",
                "};",
                "const DAEMON_PORT = 18791;",
                "const TIDY_RESTART_KILL_MS = 40;",
                "let shuttingDown = false, isQuitting = false;",
                "const events = [];",
                "function fileLogger() { return () => {}; }",
                "function postDaemonShutdown(body) { events.push(['postShutdown', body]); }",
                "function sweepOrphanDaemons(opts) { events.push(['sweep', opts]); }",
                "function startService(label) { events.push(['start', label]); }",
                daemon_port_held_src,
                wait_free_src,
                restart_adopted_src,
                "(async () => {",
                "  const probe = async (plat, code) => {",
                "    Object.defineProperty(process, 'platform', { value: plat, configurable: true });",
                "    currentErrCode = code;",
                "    return await daemonPortHeld();",
                "  };",
                "  const winEacces = await probe('win32', 'EACCES');",
                "  const winEaddrinuse = await probe('win32', 'EADDRINUSE');",
                "  const winEperm = await probe('win32', 'EPERM');",
                "  const winFree = await probe('win32', null);",
                "  const linuxEacces = await probe('linux', 'EACCES');",
                "  const linuxEaddrinuse = await probe('linux', 'EADDRINUSE');",
                "  // Under win32 + EACCES (SO_EXCLUSIVEADDRUSE), restartAdoptedDaemonTidy MUST sweep before respawning",
                "  Object.defineProperty(process, 'platform', { value: 'win32', configurable: true });",
                "  currentErrCode = 'EACCES';",
                "  const rec = { adopted: true, adoptedRestartInFlight: false, spawnFn: () => {} };",
                "  restartAdoptedDaemonTidy(rec, false);",
                "  await new Promise((r) => setTimeout(r, 320));",
                "  console.log(JSON.stringify({",
                "    winEacces, winEaddrinuse, winEperm, winFree, linuxEacces, linuxEaddrinuse,",
                "    events, adoptedAfter: rec.adopted, inFlightAfter: rec.adoptedRestartInFlight,",
                "  }));",
                "})();",
            ]
        ),
        tmp_path,
        "c4_4c_1_matrix.js",
    )
    assert out["winEacces"] is True
    assert out["winEaddrinuse"] is True
    assert out["winEperm"] is False
    assert out["winFree"] is False
    assert out["linuxEacces"] is False
    assert out["linuxEaddrinuse"] is True
    assert ["postShutdown", {"restart": True}] in out["events"]
    assert ["sweep", {"spareCodeHost": True}] in out["events"]
    assert out["events"].index(["sweep", {"spareCodeHost": True}]) < out["events"].index(["start", "daemon"])
    assert out["adoptedAfter"] is False
    assert out["inFlightAfter"] is False

    # (b) Real live dual-stack socket probe (binds with SO_EXCLUSIVEADDRUSE=1 on Windows!)
    sock = serve_fast._bind_dual_stack(0)
    try:
        port = int(sock.getsockname()[1])
        real_held = _run_node_json(
            "\n".join(
                [
                    'const net = require("net");',
                    f"const DAEMON_PORT = {port};",
                    daemon_port_held_src,
                    "daemonPortHeld().then((held) => console.log(JSON.stringify({ held })));",
                ]
            ),
            tmp_path,
            "c4_4c_1_real_held.js",
        )
        assert real_held["held"] is True, "daemonPortHeld MUST report true while dual-stack socket holds the port"
    finally:
        sock.close()

    real_free = _run_node_json(
        "\n".join(
            [
                'const net = require("net");',
                f"const DAEMON_PORT = {port};",
                daemon_port_held_src,
                "daemonPortHeld().then((held) => console.log(JSON.stringify({ held })));",
            ]
        ),
        tmp_path,
        "c4_4c_1_real_free.js",
    )
    assert real_free["held"] is False


# =========================================================================== #
# 2 & 7. C4-4C-2 (P1) & C4-4C-7 (P2): cli.py:serve parity & bracketed "[::]"
# =========================================================================== #


def test_c4_4c_2_cli_serve_reexports_and_delegates_dual_stack_and_ipv6_preflight(monkeypatch, tmp_path):
    # Re-exports are the exact shared functions from serve_fast
    assert cli_mod._port_in_use is serve_fast._port_in_use
    assert cli_mod._is_loopback_host is serve_fast._is_loopback_host
    assert cli_mod._is_ironjarvis_daemon is serve_fast._is_ironjarvis_daemon

    # 1. `ironjarvis serve --host 0.0.0.0 --git-native` uses dual-stack bind via serve_fast
    import uvicorn
    from iron_jarvis.daemon import app as app_mod

    monkeypatch.setenv("IRONJARVIS_TOKEN", "not-a-real-token-c4-4c-2")
    monkeypatch.delenv("IRONJARVIS_GIT_NATIVE", raising=False)
    monkeypatch.setattr(cli_mod, "_port_in_use", lambda _h, _p: False)
    monkeypatch.setattr(app_mod, "create_app", lambda _root: FastAPI())
    served: dict[str, Any] = {}

    class _FakeServer:
        def __init__(self, config: Any) -> None:
            served["config"] = config

        def run(self, sockets: list[socket.socket] | None = None) -> None:
            served["sockets"] = list(sockets or [])
            if served["sockets"]:
                served["family"] = served["sockets"][0].family
                served["open_in_run"] = served["sockets"][0].fileno() != -1

    monkeypatch.setattr(uvicorn, "Server", _FakeServer)
    res = CliRunner().invoke(
        cli_mod.app,
        ["serve", "--host", "0.0.0.0", "--port", "0", "--root", str(tmp_path / "r_cli"), "--git-native"],
    )
    assert res.exit_code == 0, res.output
    assert os.environ.get("IRONJARVIS_GIT_NATIVE") == "1"
    assert len(served["sockets"]) == 1
    assert served["open_in_run"] is True
    assert served["sockets"][0].fileno() == -1
    if socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
        assert served["family"] == socket.AF_INET6

    # 2. IPv6-only listener on ::1 is caught by `cli.serve(host="0.0.0.0")` preflight
    if socket.has_ipv6 and hasattr(socket, "IPV6_V6ONLY"):
        monkeypatch.setattr(cli_mod, "_port_in_use", serve_fast._port_in_use)
        v6_only = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            v6_only.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            v6_only.bind(("::1", 0))
            v6_only.listen(16)
            v6_port = int(v6_only.getsockname()[1])

            monkeypatch.setattr(cli_mod, "_is_ironjarvis_daemon", lambda h, p: h == "::1" and p == v6_port)
            res_75 = CliRunner().invoke(
                cli_mod.app,
                ["serve", "--host", "0.0.0.0", "--port", str(v6_port), "--root", str(tmp_path / "r_v6_75")],
            )
            assert res_75.exit_code == 75, res_75.output

            monkeypatch.setattr(cli_mod, "_is_ironjarvis_daemon", lambda _h, _p: False)
            res_1 = CliRunner().invoke(
                cli_mod.app,
                ["serve", "--host", "::", "--port", str(v6_port), "--root", str(tmp_path / "r_v6_1")],
            )
            assert res_1.exit_code == 1, res_1.output
        finally:
            v6_only.close()


def test_c4_4c_7_serve_fast_normalizes_bracketed_ipv6_hosts(monkeypatch, tmp_path):
    import uvicorn
    from iron_jarvis.daemon import app as app_mod

    # 1. Bracketed wildcard "[::]" without token refuses with exit code 2
    monkeypatch.delenv("IRONJARVIS_TOKEN", raising=False)
    rc_no_tok = serve_fast.run_serve(host="[::]", port=18792, root=str(tmp_path / "r_notok"))
    assert rc_no_tok == 2

    # 2. Bracketed wildcard "[::]" preflight probes loopback ("127.0.0.1"/"::1"), NOT raw "[::]"
    monkeypatch.setenv("IRONJARVIS_TOKEN", "not-a-real-token-c4-4c-7")
    probed: list[str] = []
    monkeypatch.setattr(serve_fast, "_port_in_use", lambda h, _p: probed.append(h) or (h == "127.0.0.1"))
    monkeypatch.setattr(serve_fast, "_is_ironjarvis_daemon", lambda h, _p: h == "127.0.0.1")
    rc_75 = serve_fast.run_serve(host="[::]", port=18792, root=str(tmp_path / "r_b75"))
    assert rc_75 == 75
    assert probed == ["127.0.0.1"], f"expected loopback probe for '[::]', got {probed}"

    # 3. Bracketed "[::]" when free uses _bind_dual_stack with unbracketed "::" in uvicorn.Config
    monkeypatch.setattr(serve_fast, "_port_in_use", lambda _h, _p: False)
    monkeypatch.setattr(app_mod, "create_app", lambda _root: FastAPI())
    dual_seen: dict[str, Any] = {}

    class _FakeServer:
        def __init__(self, config: Any) -> None:
            dual_seen["host"] = config.host

        def run(self, sockets: list[socket.socket] | None = None) -> None:
            dual_seen["socket_count"] = len(sockets or [])

    monkeypatch.setattr(uvicorn, "Server", _FakeServer)
    rc_dual = serve_fast.run_serve(host="[::]", port=0, root=str(tmp_path / "r_dual"))
    assert rc_dual == 0
    assert dual_seen == {"host": "::", "socket_count": 1}

    # 4. Bracketed loopback "[::1]" needs no token and passes unbracketed "::1" to uvicorn.run
    monkeypatch.delenv("IRONJARVIS_TOKEN", raising=False)
    direct_seen: dict[str, Any] = {}
    monkeypatch.setattr(
        uvicorn,
        "run",
        lambda _app, **kw: direct_seen.update(host=kw.get("host"), port=kw.get("port")),
    )
    rc_loop = serve_fast.run_serve(host="[::1]", port=18793, root=str(tmp_path / "r_loop"))
    assert rc_loop == 0
    assert direct_seen == {"host": "::1", "port": 18793}


# =========================================================================== #
# 3. C4-4C-3 (P1): model_relay single-peer isolation & pending wake window
# =========================================================================== #


async def test_c4_4c_3_single_peer_sync_never_stamps_global_or_hijacks_full_sync(monkeypatch):
    from iron_jarvis.peers import library_door as LD
    from iron_jarvis.peers import store as peer_store

    now_box = [1000.0]
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])

    # (a) Real MR.sync(d, peer_name="Desk") must NOT stamp _peer_models_last_sync_at;
    #     MR.sync(d, peer_name=None) MUST stamp it.
    fake_peers = [SimpleNamespace(id=1, name="Desk"), SimpleNamespace(id=2, name="Laptop")]
    synced_names: list[str] = []

    class _FakeStore:
        def list(self):
            return list(fake_peers)

    class _FakeFleet:
        def peer_nodes(self):
            return []

    monkeypatch.setattr(peer_store, "store_for", lambda _p: _FakeStore())
    monkeypatch.setattr(MR, "_fleet", lambda _d: _FakeFleet())

    async def _fake_sync_one(_d: Any, peer: Any) -> str:
        synced_names.append(peer.name)
        return "shared"

    async def _fake_ld_refresh(_d: Any, _peer: Any) -> None:
        return None

    monkeypatch.setattr(MR, "_sync_one", _fake_sync_one)
    monkeypatch.setattr(LD, "refresh", _fake_ld_refresh)

    loop = asyncio.get_running_loop()
    d = SimpleNamespace(platform=object(), _live_rearm={"loop": loop})

    single_res = await MR.sync(d, peer_name="Desk")
    assert single_res == {"Desk": "shared"}
    assert getattr(d, "_peer_models_last_sync_at", None) is None, "single-peer sync stamped global timestamp!"

    # Because single-peer sync did NOT stamp global timestamp, sync_on_wake(force=False) STILL runs full sync
    full_res = await MR.sync_on_wake(d, force=False)
    assert full_res == {"Desk": "shared", "Laptop": "shared"}
    assert getattr(d, "_peer_models_last_sync_at", None) == pytest.approx(1000.0)


async def test_c4_4c_3_inflight_single_peer_does_not_block_or_coalesce_full_sync(monkeypatch):
    now_box = [2000.0]
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])

    single_started = asyncio.Event()
    single_release = asyncio.Event()
    calls: list[str | None] = []

    async def _spy_sync(d: Any, peer_name: str | None = None) -> dict[str, str]:
        calls.append(peer_name)
        if peer_name is not None:
            single_started.set()
            await single_release.wait()
            return {peer_name: "single"}
        return {"Desk": "shared", "Laptop": "shared"}

    monkeypatch.setattr(MR, "sync", _spy_sync)
    loop = asyncio.get_running_loop()
    d = SimpleNamespace(_live_rearm={"loop": loop})

    # Start a slow single-peer sync in the background
    assert MR.sync_later(d, "Desk") is True
    await asyncio.wait_for(single_started.wait(), timeout=2.0)

    # Single-peer task is tagged _ij_full_sync == False
    tasks = list(getattr(d, "peer_model_syncs", ()))
    assert len(tasks) == 1
    assert getattr(tasks[0], "_ij_full_sync", None) is False
    assert MR._has_inflight_sync(d) is True
    assert MR._has_inflight_full_sync(d) is False

    # Overlapping sync_on_wake(force=True) MUST NOT coalesce onto Desk's single-peer task!
    wake_res = await MR.sync_on_wake(d, force=True)
    assert wake_res == {"Desk": "shared", "Laptop": "shared"}
    assert calls == ["Desk", None]

    # Advance past 60s TTL while single-peer sync is STILL running -> maybe_resync_later MUST still schedule!
    now_box[0] = 2100.0
    assert await asyncio.to_thread(MR.maybe_resync_later, d) is True

    single_release.set()
    await MR.drain_syncs(timeout=2.0)
    assert calls == ["Desk", None, None]


async def test_c4_4c_3_cross_thread_pending_window_runs_forced_wake_without_duplicate(monkeypatch):
    now_box = [3000.0]
    monkeypatch.setattr(MR, "_sync_clock", lambda: now_box[0])

    state = {"full_calls": 0, "active": 0, "max_active": 0}
    release = asyncio.Event()
    started = asyncio.Event()

    async def _slow_full_sync(d: Any, peer_name: str | None = None) -> dict[str, str]:
        if peer_name is None:
            state["full_calls"] += 1
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        started.set()
        try:
            await release.wait()
            return {"Desk": "shared", "Laptop": "shared"}
        finally:
            state["active"] -= 1

    monkeypatch.setattr(MR, "sync", _slow_full_sync)
    loop = asyncio.get_running_loop()
    d = SimpleNamespace(_live_rearm={"loop": loop})

    # Queue a cross-thread full sync via call_soon_threadsafe, then BEFORE the loop
    # runs the queued _schedule callback, enter sync_on_wake(d, force=True) on the loop!
    # Intercept ONLY model_relay's `_schedule` callback (forwarding everything else,
    # such as asyncio.to_thread's own completion wakeup, to real call_soon_threadsafe).
    queued_callbacks: list[tuple[Any, tuple[Any, ...]]] = []
    real_cst = loop.call_soon_threadsafe

    def _capture_cst(cb: Any, *args: Any) -> Any:
        if getattr(cb, "__name__", "") == "_schedule":
            queued_callbacks.append((cb, args))
            return None
        return real_cst(cb, *args)

    monkeypatch.setattr(loop, "call_soon_threadsafe", _capture_cst)
    scheduled_from_thread = await asyncio.to_thread(MR.sync_later, d)
    monkeypatch.setattr(loop, "call_soon_threadsafe", real_cst)
    assert scheduled_from_thread is True
    assert len(queued_callbacks) == 1
    assert getattr(d, "_peer_model_full_sync_pending", 0) == 1
    assert not getattr(d, "peer_model_syncs", set())

    # (1) force=False suppresses while full sync is pending
    assert await MR.sync_on_wake(d, force=False) == {}
    assert state["full_calls"] == 0

    # (2) force=True MUST create & run the full sync immediately (never return {}!)
    t_force = asyncio.create_task(MR.sync_on_wake(d, force=True))
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert state["full_calls"] == 1

    # (3) Now the queued cross-thread _schedule callback fires while t_force's task is active ->
    #     it MUST decrement pending to 0 and SKIP creating a duplicate full-sync task!
    cb, cb_args = queued_callbacks[0]
    cb(*cb_args)
    assert getattr(d, "_peer_model_full_sync_pending", -1) == 0
    assert getattr(d, "_peer_model_sync_pending", -1) == 0

    release.set()
    res = await t_force
    await MR.drain_syncs(timeout=2.0)
    assert res == {"Desk": "shared", "Laptop": "shared"}
    assert state["full_calls"] == 1, f"expected single full sync, got {state}"
    assert state["max_active"] == 1
    assert MR._has_inflight_sync(d) is False


# =========================================================================== #
# 4. C4-4C-4 (P1): Chrome add-on BridgeSocket answerCommand/answerDirective ws guard
# =========================================================================== #


def test_c4_4c_4_chrome_socket_response_ws_guard_source_contract():
    sock_src = _read_lf(ADDON_DIR / "src" / "bridge" / "socket.ts")
    vitest_c4 = _read_lf(REPO_ROOT / "dashboard" / "__tests__" / "c4-addon-bridge.test.ts")

    assert "void this.answerCommand(ws, frame as unknown as CommandFrame);" in sock_src
    assert "void this.answerDirective(ws, frame as unknown as DirectiveFrame);" in sock_src
    assert "private async answerCommand(ws: WebSocket, frame: CommandFrame): Promise<void>" in sock_src
    assert "private async answerDirective(ws: WebSocket, frame: DirectiveFrame): Promise<void>" in sock_src
    assert "private sendResponse(ws: WebSocket, response: ResponseFrame, label: string): void" in sock_src
    assert sock_src.count("if (ws !== this.ws)") >= 10
    assert "C4-4C-4" in vitest_c4


# =========================================================================== #
# 5. C4-4C-5 (P2): isPermissionAllowed rejects !reqUrl secOrigin mismatch
# =========================================================================== #


@requires_node
def test_c4_4c_5_is_permission_allowed_rejects_mismatched_sec_origin_without_req_url(tmp_path):
    src = _read_lf(MAIN_JS)
    wake_path = (REPO_ROOT / "desktop" / "wake.html").resolve()
    perm_set_start = src.index("const ALLOWED_DASHBOARD_PERMISSIONS = new Set([")
    perm_set_end = src.index("]);", perm_set_start) + 3
    allowed_perms_decl = src[perm_set_start:perm_set_end]

    out = _run_node_json(
        "\n".join(
            [
                'const path = require("path");',
                'const { fileURLToPath, pathToFileURL } = require("url");',
                "const DASHBOARD_ORIGINS = new Set(['http://localhost:8788', 'http://127.0.0.1:8788']);",
                f"const fakeDir = {json.dumps(str(wake_path.parent))};",
                allowed_perms_decl,
                _lift_js_block(src, "function isWakePageUrl(").replace("__dirname", "fakeDir"),
                _lift_js_block(src, "function isPermissionAllowed(").replace("__dirname", "fakeDir"),
                f"const wakeFileUrl = pathToFileURL({json.dumps(str(wake_path))}).href;",
                "const wcDash = { getURL: () => 'http://localhost:8788/chat' };",
                "const wcWake = { getURL: () => wakeFileUrl };",
                "const res = {",
                # Mismatched secOrigin when !reqUrl MUST be rejected
                "  diffPort: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', { securityOrigin: 'http://localhost:5173' }),",
                "  evilOrigin: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', { securityOrigin: 'https://evil.example' }),",
                "  fileSec: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', { securityOrigin: 'file:///etc/passwd' }),",
                "  nullSec: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', { securityOrigin: 'null' }),",
                "  invalidSec: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', { securityOrigin: 'not-a-url' }),",
                "  crossLoopback: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', { securityOrigin: 'http://127.0.0.1:8788' }),",
                "  fileReqHttpSec: isPermissionAllowed(wcDash, 'media', 'file:///wake.html', { securityOrigin: 'http://localhost:8788' }),",
                "  evilReqDashSec: isPermissionAllowed(wcDash, 'media', 'https://evil.example', { securityOrigin: 'http://localhost:8788' }),",
                # Identical dashboard origins or single valid dashboard origin MUST be allowed (for allowlisted perms only)
                "  exactMatchMedia: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', { securityOrigin: 'http://localhost:8788/' }),",
                "  exactMatchGeoDenied: isPermissionAllowed(wcDash, 'geolocation', 'http://localhost:8788', { securityOrigin: 'http://localhost:8788' }),",
                "  reqOnly: isPermissionAllowed(wcDash, 'media', 'http://localhost:8788', {}),",
                "  secOnly: isPermissionAllowed(wcDash, 'media', '', { securityOrigin: 'http://127.0.0.1:8788' }),",
                # Hidden wake.html with file:/// securityOrigin stays allowed for media mainFrame
                "  wakeThreeSlash: isPermissionAllowed(wcWake, 'media', 'file:///', { securityOrigin: 'file:///', isMainFrame: true }),",
                "};",
                "console.log(JSON.stringify(res));",
            ]
        ),
        tmp_path,
        "c4_4c_5_perm_sec_origin.js",
    )
    assert out["diffPort"] is False
    assert out["evilOrigin"] is False
    assert out["fileSec"] is False
    assert out["nullSec"] is False
    assert out["invalidSec"] is False
    assert out["crossLoopback"] is False
    assert out["fileReqHttpSec"] is False
    assert out["evilReqDashSec"] is False
    assert out["exactMatchMedia"] is True
    assert out["exactMatchGeoDenied"] is False
    assert out["reqOnly"] is True
    assert out["secOnly"] is True
    assert out["wakeThreeSlash"] is True


# =========================================================================== #
# 6. C4-4C-6 (P2): Linux SIGINT/SIGTERM drives before-quit sweep & PID unlink
# =========================================================================== #


@requires_node
def test_c4_4c_6_linux_sigterm_drives_before_quit_sweep_and_clears_daemon_pid(tmp_path):
    src = _read_lf(MAIN_JS)

    # Source contract: SIGINT & SIGTERM delegate to handleTerminationSignal instead of calling shutdown() first
    sig_tail = src[src.index('process.on("exit", shutdown);'):]
    assert 'process.on("SIGINT", () => handleTerminationSignal("SIGINT"));' in sig_tail
    assert 'process.on("SIGTERM", () => handleTerminationSignal("SIGTERM"));' in sig_tail
    # will-quit also guards Linux daemon-pid cleanup if before-quit was skipped
    will_quit_start = src.index('app.on("will-quit", () => {')
    will_quit_body = src[will_quit_start : src.index('process.on("exit", shutdown);', will_quit_start)]
    assert "clearLinuxDaemonPid();" in will_quit_body

    # Extract actual before-quit & will-quit blocks to prove full runtime teardown order on Linux SIGTERM
    bq_start = src.index('app.on("before-quit", (event) => {')
    bq_end = src.index('app.on("will-quit", () => {', bq_start)
    before_quit_block = src[bq_start:bq_end]
    wq_end = src.index('process.on("exit", shutdown);', bq_end)
    will_quit_block = src[bq_end:wq_end]

    out = _run_node_json(
        "\n".join(
            [
                'const { EventEmitter } = require("events");',
                'Object.defineProperty(process, "platform", { value: "linux", configurable: true });',
                "let shuttingDown = false, isQuitting = false, quitProcessed = false;",
                "let _daemonClaimedThisSession = true, _recordedLinuxDaemonPid = 5000;",
                "let pendingUpdateInfo = null, _dwTimer = null, _hotkeyRetryTimer = null, tray = null;",
                "let pidFilePresent = true;",
                "const order = [];",
                "const appEmitter = new EventEmitter();",
                "const app = {",
                "  on: (ev, fn) => appEmitter.on(ev, fn),",
                "  quit() {",
                "    order.push('app.quit');",
                "    let prevented = false;",
                "    const evt = { preventDefault() { prevented = true; } };",
                "    appEmitter.emit('before-quit', evt);",
                "    if (!prevented) {",
                "      appEmitter.emit('will-quit');",
                "      order.push('exited');",
                "    }",
                "  },",
                "  exit(code) { order.push('app.exit:' + code); },",
                "};",
                "const globalShortcut = { unregisterAll() {} };",
                "function releaseKeepAwake() {} function flushWindowState() {}",
                "function stopKeyHook() {} function closeWakeWindow() {} function closeDaemonEvents() {} function closeConfigWatchers() {}",
                "function codeHostHome() { return '/tmp'; }",
                "function requestDaemonShutdown() { order.push('requestDaemonShutdown'); return Promise.resolve(true); }",
                "function quitCodeHost() { order.push('quitCodeHost'); return Promise.resolve(true); }",
                "function shutdown(why) { if (shuttingDown) return; shuttingDown = true; order.push('shutdown:' + (why || 'quit')); }",
                "function sweepOrphanDaemons() { order.push('sweepOrphanDaemons:pidPresent=' + pidFilePresent); }",
                "function sweepOwnDaemonOnQuit() { order.push('sweepOwnDaemonOnQuit:pidPresent=' + pidFilePresent); if (_daemonClaimedThisSession) sweepOrphanDaemons(); return Promise.resolve(true); }",
                "function dropPendingIfOffChannel() {}",
                "function markUpdatePending() {}",
                "function clearLinuxDaemonPid() { order.push('clearLinuxDaemonPid'); _recordedLinuxDaemonPid = 0; pidFilePresent = false; }",
                _lift_js_block(src, "function handleTerminationSignal("),
                before_quit_block,
                will_quit_block,
                # Scenario 1: Linux SIGTERM while running with adopted daemon -> drives full before-quit sweep -> clearLinuxDaemonPid
                "handleTerminationSignal('SIGTERM');",
                "setTimeout(() => {",
                "  const sigtermOrder = order.slice();",
                "  const sigtermPidPresent = pidFilePresent;",
                "  // Scenario 2: Second SIGINT while quitProcessed is already true -> sync shutdown + sweep + clear + app.exit(0)",
                "  order.length = 0; shuttingDown = false; isQuitting = false; quitProcessed = true;",
                "  _daemonClaimedThisSession = true; pidFilePresent = true; _recordedLinuxDaemonPid = 6000;",
                "  handleTerminationSignal('SIGINT');",
                "  const secondSigOrder = order.slice();",
                "  const secondSigPidPresent = pidFilePresent;",
                "  // Scenario 3: will-quit fires when before-quit was skipped (shuttingDown=true, quitProcessed=false)",
                "  order.length = 0; shuttingDown = true; quitProcessed = false; pidFilePresent = true; _recordedLinuxDaemonPid = 7000;",
                "  appEmitter.emit('will-quit');",
                "  const willQuitSkipOrder = order.slice();",
                "  const willQuitSkipPidPresent = pidFilePresent;",
                "  console.log(JSON.stringify({ sigtermOrder, sigtermPidPresent, secondSigOrder, secondSigPidPresent, willQuitSkipOrder, willQuitSkipPidPresent }));",
                "}, 30);",
            ]
        ),
        tmp_path,
        "c4_4c_6_linux_signals.js",
    )
    # First SIGTERM must enter before-quit, sweep adopted daemon WHILE daemon-pid.json still exists, THEN unlink it!
    sig_order = out["sigtermOrder"]
    assert "requestDaemonShutdown" in sig_order
    assert "sweepOwnDaemonOnQuit:pidPresent=true" in sig_order
    assert "sweepOrphanDaemons:pidPresent=true" in sig_order
    assert "clearLinuxDaemonPid" in sig_order
    assert sig_order.index("sweepOrphanDaemons:pidPresent=true") < sig_order.index("clearLinuxDaemonPid")
    assert sig_order[-1] == "exited"
    assert out["sigtermPidPresent"] is False

    # Second signal during in-flight quit sweeps synchronously & unlinks before app.exit(0)
    assert out["secondSigOrder"] == [
        "shutdown:SIGINT",
        "sweepOrphanDaemons:pidPresent=true",
        "clearLinuxDaemonPid",
        "app.exit:0",
    ]
    assert out["secondSigPidPresent"] is False

    # Skipped before-quit still clears daemon-pid.json in will-quit
    assert out["willQuitSkipOrder"] == ["clearLinuxDaemonPid"]
    assert out["willQuitSkipPidPresent"] is False


# =========================================================================== #
# 8. C4-4C-8 (P2): PhoneDoor._socket never leaks closer in row.sockets
# =========================================================================== #


async def test_c4_4c_8_phone_door_socket_drops_closer_on_touch_who_error_and_cancel(tmp_path, monkeypatch):
    engine = open_db(tmp_path / "phone_c4.db")
    platform = SimpleNamespace(engine=engine)
    store: PhoneDevices = phone_store_for(platform)
    _view, cookie = store.add("Test Phone", address="100.64.1.50")

    inner_app = FastAPI()

    @inner_app.websocket("/events")
    async def _events_ws(ws):
        pytest.fail("inner websocket must not run when touch/who fails")

    door = PhoneDoor(platform, inner_app)

    ws_scope = {
        "type": "websocket",
        "path": "/api/events",
        "raw_path": b"/api/events",
        "query_string": b"",
        "headers": [
            (b"host", b"100.64.1.10:8789"),
            (b"origin", b"http://100.64.1.10:8789"),
            (b"cookie", f"ij_phone={cookie}".encode("ascii")),
        ],
        "client": ("100.64.1.50", 54321),
        "server": ("100.64.1.10", 8789),
        "scheme": "ws",
    }
    headers = {k.decode(): v.decode() for k, v in ws_scope["headers"]}

    async def _receive():
        return {"type": "websocket.disconnect", "code": 1000}

    async def _send(_msg):
        return None

    def _socket_count() -> int:
        with store._lock:
            row = next(iter(store._load().values()))
            return len(row.sockets)

    # 1. OperationalError raised inside store.touch() -> drop_socket MUST clean up row.sockets
    real_touch = store.touch
    monkeypatch.setattr(store, "touch", lambda _pid, _addr: (_ for _ in ()).throw(sqlite3.OperationalError("db locked")))
    with pytest.raises(sqlite3.OperationalError):
        await door._socket(ws_scope, _receive, _send, headers, cookie, "/api/events", False)
    assert _socket_count() == 0, "closer leaked in row.sockets after touch() error!"

    # 2. PhoneError raised inside store.who() -> drop_socket MUST clean up row.sockets
    monkeypatch.setattr(store, "touch", real_touch)
    real_who = store.who
    monkeypatch.setattr(store, "who", lambda _c: (_ for _ in ()).throw(PhoneError("who failed")))
    with pytest.raises(PhoneError):
        await door._socket(ws_scope, _receive, _send, headers, cookie, "/api/events", False)
    assert _socket_count() == 0, "closer leaked in row.sockets after who() error!"

    # 3. Task cancelled while awaiting store.touch() -> drop_socket MUST still clean up row.sockets
    monkeypatch.setattr(store, "who", real_who)
    in_touch = threading.Event()
    release_touch = threading.Event()

    def _blocking_touch(_pid: str, _addr: str) -> bool:
        in_touch.set()
        release_touch.wait(timeout=3.0)
        return False

    monkeypatch.setattr(store, "touch", _blocking_touch)
    task = asyncio.create_task(
        door._socket(ws_scope, _receive, _send, headers, cookie, "/api/events", False)
    )
    assert await asyncio.to_thread(in_touch.wait, 2.0) is True
    assert _socket_count() == 1, "precondition: closer should be registered while touch() runs"
    task.cancel()
    release_touch.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert _socket_count() == 0, "closer leaked in row.sockets after CancelledError during touch()!"
