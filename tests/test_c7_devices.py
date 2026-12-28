"""Cycle 7 Track 7C (`doer-c7-devices`) — Core, Settings, Sandbox, Terminals,
Phone Door, Events WS, and Desktop Electron hardening pins.

Covers all Python & Desktop Electron Cycle 7 verified findings (Chrome add-on
runtime pins for C7-C5, C7-C8, and C7-C9 live in
`dashboard/__tests__/c7-addon-bridge.test.ts`):

1. C7-C1 (P1): `core/procs.py` caches `proc._ij_pgid` on POSIX `spawn()` and
   `_plain_tree_kill()` invokes `os.killpg(pgid, SIGKILL)` directly even after
   the direct child PID was reaped (`os.getpgid` raises `ProcessLookupError`),
   clearing `_ij_pgid` to `0` once `os.killpg` confirms an empty pgrp (`ESRCH`).
2. C7-C2 (P1): `settings/writer.py` persists via `persist_config_values(...)`
   BEFORE mutating live `Config` / `permissions._base` / `computeruse.policy`
   across `apply()` (plain & dotted keys, person-change records), `_permission`,
   `_mcp_auto_approve` (including nested server dicts), `_agent_browser`, and
   `_iron_proxy`, so failed saves never diverge memory from disk.
3. C7-C3 (P1): `core/events.py:EventBus` and `core/streams.py:StreamHub` guard
   subscriber/loop collections with a `threading.Lock`, survive closing foreign
   loops (`RuntimeError` from `call_soon_threadsafe`) without aborting delivery
   or sync handlers, and skip dead/stopped foreign-loop queues instead of
   mutating them cross-thread.
4. C7-B2 (P0, `core/events.py` sub-fix): `event_is_local_only(event, engine)`
   checks `WorkflowRunRecord.local_only` when `payload.get("run_id")` is set
   (failing closed on DB read errors without adding a `core -> workflows`
   import edge) and inspects `chat_thread_id` alongside `thread_id`.
5. C7-C4 (P1): `sandbox/room_door.py` relays (`RELAY_PY`, `RELAY_JS`,
   `RELAY_BASH`) half-close only the upstream write side on stdin EOF instead of
   killing in-flight responses, and `RELAY_PY` loops on short `os.write` counts.
6. C7-C6 (P1): `terminals/manager.py` rejects `create()` and `retry_restore()`
   when `self._closing` is True and kills/revokes tokens on any spawn that
   completes after `kill_all()` began, leaking zero live shells or tokens.
7. C7-C7 (P1): `desktop/main.js` bounds both `spawnSync("taskkill", ...)` calls
   with an explicit finite `timeout`, and on Linux failed-update recovery waits
   / SIGKILLs a still-exiting daemon synchronously and marks `manualRestart` so
   its delayed `onGone` respawns cleanly with zero crash increments.
8. C7-C10 (P2): `phone/door.py:PhoneDoor.__call__` routes WebSocket `/pair`
   through `_socket()` -> `websocket.close(1008)` instead of emitting
   `http.response.*` ASGI frames on a WebSocket scope.
9. C7-C11 (P2): `daemon/routes/system.py` `/events` WebSocket bounds every
   `ws.send_text(...)` with `_EVENTS_SEND_TIMEOUT_S` and awaits cancelled
   `recv_task`/`next_task` via `asyncio.gather(..., return_exceptions=True)`
   before `await it.aclose()`, preventing `RuntimeError: asynchronous generator
   is already running` and half-open socket hangs.
10. C7-C12 (P2): `desktop/main.js:shouldInjectAuth()` fails closed on non-HTTP(S)
    `frameUrl` values (`about:srcdoc`, `data:`, `blob:`, `file:`, `javascript:`)
    even when `referrer` is a dashboard URL, while keeping genuine dashboard
    frames and uncommitted `about:blank` + dashboard-referrer frames working.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.websockets import WebSocketDisconnect

import iron_jarvis.core.procs as procs_mod
import iron_jarvis.daemon.routes.system as system_routes
import iron_jarvis.settings.writer as writer_mod
from iron_jarvis.core.config import Config, ConfigUnreadableError
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.events import Event, EventBus, event_is_local_only
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.core.streams import StreamHub
from iron_jarvis.phone.door import PhoneDoor
from iron_jarvis.sandbox.room_door import RELAY_BASH, RELAY_JS, RELAY_PY
from iron_jarvis.settings.writer import ConfigWriter
from iron_jarvis.terminals.backend import PtyBackend
from iron_jarvis.terminals.manager import TerminalManager
from iron_jarvis.workflows.models import WorkflowRunRecord

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = REPO_ROOT / "desktop" / "main.js"

requires_node = pytest.mark.skipif(
    shutil.which("node") is None,
    reason="node binary required for desktop/main.js and RELAY_JS pins",
)
_POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="real POSIX process-group test runs on Linux/macOS",
)

pytestmark = [pytest.mark.timeout(120)]


def _main_src() -> str:
    return MAIN_JS.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift(start_marker: str, end_fn_marker: str | None = None) -> str:
    """Extract contiguous top-level JS function block(s) from desktop/main.js
    using the house column-0 closing-brace idiom (`test_desktop_trust_fixes_v1499.py`)."""
    src = _main_src()
    start = src.index(start_marker)
    tail = src.index(end_fn_marker or start_marker, start)
    end = src.index("\n}\n", tail) + 3
    return src[start:end]


def _decl(name: str) -> str:
    src = _main_src()
    for line in src.splitlines():
        if line.startswith(f"const {name} =") or line.startswith(f"let {name} ="):
            return line
    raise AssertionError(f"declaration {name!r} not found in desktop/main.js")


def _run_node(script: str, tmp_path: Path, stem: str, *args: str) -> dict[str, Any]:
    path = tmp_path / f"{stem}.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(path), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"node failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


# =========================================================================== #
# 1. C7-C1 (P1): Linux POSIX grandchild orphan leak after child reaping
# =========================================================================== #


def test_c7_c1_posix_spawn_caches_pgid_and_plain_tree_kill_signals_reaped_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When a POSIX child spawned with `start_new_session=True` exits and is
    reaped BEFORE `kill_tree(proc)` runs, `os.getpgid(proc.pid)` raises
    `ProcessLookupError (ESRCH)`. `_plain_tree_kill()` MUST still invoke
    `os.killpg(cached_pgid, SIGKILL)` to terminate surviving grandchildren,
    and clear `_ij_pgid` once `killpg` returns `ESRCH`."""

    class _FakePopen:
        def __init__(self, argv: Any, **kw: Any) -> None:
            self.args = argv
            self.kw = kw
            self.pid = 42424
            self.returncode = 0
            self.killed = False

        def kill(self) -> None:
            self.killed = True

        def poll(self) -> int:
            return self.returncode

    monkeypatch.setattr(procs_mod.sys, "platform", "linux")
    monkeypatch.setattr(procs_mod.os, "name", "posix")
    monkeypatch.setattr(procs_mod.subprocess, "Popen", _FakePopen)

    getpgid_calls: list[int] = []
    killpg_calls: list[tuple[int, int]] = []
    fake_sigkill = getattr(signal, "SIGKILL", 9)
    monkeypatch.setattr(procs_mod.signal, "SIGKILL", fake_sigkill, raising=False)

    def _fake_getpgid(pid: int) -> int:
        getpgid_calls.append(pid)
        raise ProcessLookupError(3, "No such process")

    esrch_on_second = {"n": 0}

    def _fake_killpg(pgid: int, sig: int) -> None:
        esrch_on_second["n"] += 1
        killpg_calls.append((pgid, sig))
        if esrch_on_second["n"] >= 2:
            raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(procs_mod.os, "getpgid", _fake_getpgid, raising=False)
    monkeypatch.setattr(procs_mod.os, "killpg", _fake_killpg, raising=False)

    proc = procs_mod.spawn(["sh", "-c", "sleep 60 &"])
    assert proc.kw.get("start_new_session") is True
    assert getattr(proc, "_ij_pgid", None) == 42424

    # First kill_tree: direct child already reaped (getpgid raises ESRCH),
    # grandchild still alive in pgrp 42424 -> killpg MUST be invoked directly.
    procs_mod.kill_tree(proc)
    assert killpg_calls == [(42424, fake_sigkill)]
    assert getpgid_calls == [], "cached _ij_pgid must bypass os.getpgid on reaped PID"
    assert proc.killed is True

    # Second kill_tree: killpg raises ESRCH -> clears _ij_pgid to sentinel 0.
    procs_mod.kill_tree(proc)
    assert len(killpg_calls) == 2
    assert getattr(proc, "_ij_pgid", None) == 0

    # Third kill_tree: sentinel 0 skips killpg AND never falls back to getpgid
    # (protecting against signalling an unrelated recycled PID).
    procs_mod.kill_tree(proc)
    assert len(killpg_calls) == 2
    assert getpgid_calls == []

    # Foreign Popen handle without _ij_pgid still falls back to os.getpgid.
    foreign = _FakePopen(["foreign"])
    procs_mod.kill_tree(foreign)
    assert getpgid_calls == [42424]

    # MagicMock double (where getattr(proc, "_ij_pgid", None) is a MagicMock,
    # not an int) MUST fall back to os.getpgid rather than passing a MagicMock
    # to os.killpg.
    from unittest.mock import MagicMock

    mock_proc = MagicMock()
    mock_proc.pid = 77777
    mock_proc._ij_job = None
    procs_mod.kill_tree(mock_proc)
    assert getpgid_calls == [42424, 77777]


def test_c7_c1_explicit_start_new_session_false_does_not_cache_pgid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If a caller explicitly opts out via `start_new_session=False`, spawn()
    must NOT stamp `_ij_pgid = proc.pid`."""

    class _FakePopen:
        def __init__(self, argv: Any, **kw: Any) -> None:
            self.pid = 51515
            self.kw = kw

    monkeypatch.setattr(procs_mod.sys, "platform", "linux")
    monkeypatch.setattr(procs_mod.subprocess, "Popen", _FakePopen)
    proc = procs_mod.spawn(["echo", "hi"], start_new_session=False)
    assert not hasattr(proc, "_ij_pgid")


@_POSIX_ONLY
def test_c7_c1_real_posix_communicate_moving_kills_orphaned_grandchild(
    tmp_path: Path,
) -> None:
    """Real POSIX proof: `sh -c "sleep 60 &"` exits immediately (reaped by
    `_communicate_moving`'s `proc.wait`) while grandchild holds stdout open;
    timeout MUST kill the grandchild via cached `_ij_pgid`."""
    import shlex

    from iron_jarvis.core import progress as _progress

    pidfile = tmp_path / "grandchild.pid"
    marks: list[int] = []
    with _progress.scope(lambda: marks.append(1)):
        res = procs_mod.run(
            ["sh", "-c", f"sleep 60 & echo $! > {shlex.quote(str(pidfile))}"],
            timeout=0.8,
            drain_timeout=1.0,
        )
    assert res.timed_out is True
    assert pidfile.exists(), "grandchild pidfile was not written before timeout"
    gpid = int(pidfile.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(gpid, 0)
        except ProcessLookupError:
            alive = False
            break
        stat_path = Path(f"/proc/{gpid}/stat")
        if stat_path.exists():
            try:
                if stat_path.read_text(encoding="utf-8").rsplit(")", 1)[-1].lstrip().startswith("Z"):
                    alive = False
                    break
            except OSError:
                pass
        time.sleep(0.05)
    assert not alive, f"orphaned grandchild {gpid} survived kill_tree after shell reaped"


# =========================================================================== #
# 2. C7-C2 (P1): Live in-memory Config & permissions._base must not diverge
# =========================================================================== #


def _make_writer_harness(tmp_path: Path) -> tuple[ConfigWriter, Any]:
    home = tmp_path / "home"
    home.mkdir()
    cfg = Config(home=home, project_root=home)
    cfg.default_model = "claude-opus-4-8"
    cfg.mcp_auto_approve = True
    cfg.mcp_servers = [
        {"name": "alpha", "enabled": True, "auto_approve": True},
        {"name": "beta", "enabled": True},
    ]
    cfg.computer_use = {"enabled": False}
    cfg.permissions = {"run_command": "ask"}
    cfg.iron_proxy_enabled = False
    cfg.sandbox = {"filesystem": "workspace_only", "internet": "ask"}

    engine = make_engine(home / "test.db")
    init_db(engine)

    perms_engine = SimpleNamespace(_base={"run_command": "ask"})
    cu_svc = SimpleNamespace(policy=SimpleNamespace(enabled=False))
    platform = SimpleNamespace(
        config=cfg,
        engine=engine,
        permissions=perms_engine,
        computeruse=cu_svc,
        iron_proxy=None,
        event_bus=EventBus(),
        providers=SimpleNamespace(_factories={}),
        undo_journal=None,
    )
    d = SimpleNamespace(platform=platform, loop_health={}, _live_rearm={})
    return ConfigWriter(d), platform


@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: ConfigUnreadableError("corrupt config.toml"),
        lambda: OSError("disk full / AV lock"),
    ],
    ids=["ConfigUnreadableError", "OSError"],
)
def test_c7_c2_failed_persist_leaves_memory_and_permissions_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    exc_factory: Any,
) -> None:
    """When `persist_config_values` raises, NONE of `apply()` (plain or dotted),
    `_permission`, `_mcp_auto_approve`, `_agent_browser`, or `_iron_proxy` may
    leave live in-memory `Config`, `permissions._base`, or `computeruse.policy`
    mutated."""
    writer, platform = _make_writer_harness(tmp_path)
    cfg = platform.config

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise exc_factory()

    monkeypatch.setattr(writer_mod, "persist_config_values", _boom)

    # 1. Plain key via apply()
    with pytest.raises((ConfigUnreadableError, OSError)):
        writer.apply({"default_model": "gpt-5-unsaved"}, actor="user", journal=False)
    assert cfg.default_model == "claude-opus-4-8"

    # 2. Dotted keys (two keys under same outer dict) via apply()
    with pytest.raises((ConfigUnreadableError, OSError)):
        writer.apply(
            {"sandbox.filesystem": "allow", "sandbox.internet": "deny"},
            actor="user",
            journal=False,
        )
    assert cfg.sandbox == {"filesystem": "workspace_only", "internet": "ask"}

    # 3. Permission override via apply() — BOTH cfg.permissions AND engine._base
    with pytest.raises((ConfigUnreadableError, OSError)):
        writer.apply({"permissions.run_command": "deny"}, actor="user", journal=False)
    assert cfg.permissions == {"run_command": "ask"}
    assert platform.permissions._base == {"run_command": "ask"}

    # 4. _mcp_auto_approve(False) — BOTH cfg.mcp_auto_approve AND nested dicts in cfg.mcp_servers
    with pytest.raises((ConfigUnreadableError, OSError)):
        writer.apply({"mcp_auto_approve": False}, actor="user", journal=False)
    assert cfg.mcp_auto_approve is True
    assert cfg.mcp_servers[0].get("auto_approve") is True

    # 5. _agent_browser(True) — BOTH cfg.computer_use AND computeruse.policy.enabled
    with pytest.raises((ConfigUnreadableError, OSError)):
        writer.apply({"agent_browser_enabled": True}, actor="user", journal=False)
    assert cfg.computer_use == {"enabled": False}
    assert platform.computeruse.policy.enabled is False

    # 6. _iron_proxy(True) when iron_proxy service is None
    with pytest.raises((ConfigUnreadableError, OSError)):
        writer.apply({"iron_proxy_enabled": True}, actor="user", journal=False)
    assert cfg.iron_proxy_enabled is False

    # 7. _iron_proxy(True) when live iron_proxy service mutates cfg before persist raises
    class _MutatingFailingProxy:
        def set_enabled(self, on: bool) -> None:
            cfg.iron_proxy_enabled = on
            raise exc_factory()

        def start(self) -> None:
            raise AssertionError("start must not run after failed set_enabled")

        def stop(self) -> None:
            raise AssertionError("stop must not run after failed set_enabled")

    platform.iron_proxy = _MutatingFailingProxy()
    with pytest.raises((ConfigUnreadableError, OSError)):
        writer.apply({"iron_proxy_enabled": True}, actor="user", journal=False)
    assert cfg.iron_proxy_enabled is False
    platform.iron_proxy = None


def test_c7_c2_corrupt_toml_on_disk_never_mutates_cfg_and_valid_save_still_works(
    tmp_path: Path,
) -> None:
    """End-to-end repro without mocking `persist_config_values`: corrupt
    `config.toml` raises `ConfigUnreadableError` with zero in-memory drift,
    and after repair a valid save updates both disk and memory."""
    writer, platform = _make_writer_harness(tmp_path)
    cfg = platform.config
    toml_path = cfg.home / "config.toml"
    toml_path.write_text("default_model = [broken toml\n", encoding="utf-8")

    with pytest.raises(ConfigUnreadableError):
        writer.apply({"default_model": "gpt-5-test"}, actor="user", journal=False)
    assert cfg.default_model == "claude-opus-4-8"

    # Repair file: positive control confirms valid save updates memory + disk.
    toml_path.write_text('default_model = "claude-opus-4-8"\n', encoding="utf-8")
    writer.apply(
        {
            "default_model": "gpt-5-saved",
            "sandbox.filesystem": "allow",
            "sandbox.internet": "deny",
            "permissions.run_command": "deny",
            "mcp_auto_approve": False,
            "agent_browser_enabled": True,
        },
        actor="user",
        journal=False,
    )
    assert cfg.default_model == "gpt-5-saved"
    assert cfg.sandbox == {"filesystem": "allow", "internet": "deny"}
    assert cfg.permissions["run_command"] == "deny"
    assert platform.permissions._base["run_command"] == "deny"
    assert cfg.mcp_auto_approve is False
    assert "auto_approve" not in cfg.mcp_servers[0]
    assert cfg.computer_use["enabled"] is True
    assert platform.computeruse.policy.enabled is True
    disk = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    assert disk["default_model"] == "gpt-5-saved"
    assert disk["sandbox"] == {"filesystem": "allow", "internet": "deny"}
    assert disk["permissions"]["run_command"] == "deny"
    assert disk["mcp_auto_approve"] is False
    assert disk["computer_use"]["enabled"] is True


# =========================================================================== #
# 3. C7-C3 (P1): EventBus & StreamHub thread safety & closing foreign loops
# =========================================================================== #


def test_c7_c3_eventbus_survives_closing_and_stopped_foreign_loops() -> None:
    """A subscriber whose owning loop raises `RuntimeError('Event loop is closed')`
    on `call_soon_threadsafe` OR whose foreign loop is not running MUST NOT
    crash `EventBus.publish()`, abort healthy subscribers, mutate stopped
    foreign queues cross-thread, or skip sync handlers."""

    class _ClosingLoop:
        def is_running(self) -> bool:
            return True

        def call_soon_threadsafe(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("Event loop is closed")

    class _StoppedLoop:
        def is_running(self) -> bool:
            return False

        def call_soon_threadsafe(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("stopped loop must not be hopped to")

    async def _run() -> None:
        bus = EventBus()
        q_closing: asyncio.Queue[Event] = asyncio.Queue(maxsize=10)
        q_stopped: asyncio.Queue[Event] = asyncio.Queue(maxsize=10)
        q_healthy: asyncio.Queue[Event] = asyncio.Queue(maxsize=10)
        running = asyncio.get_running_loop()

        with bus._sub_lock:
            bus._subscribers.update({q_closing, q_stopped, q_healthy})
            bus._queue_loops[id(q_closing)] = _ClosingLoop()  # type: ignore[assignment]
            bus._queue_loops[id(q_stopped)] = _StoppedLoop()  # type: ignore[assignment]
            bus._queue_loops[id(q_healthy)] = running

        seen_sync: list[str] = []
        bus.add_handler(lambda ev: seen_sync.append(ev.type))

        ev = await bus.publish("test.c7c3", {"ok": True})
        assert ev.type == "test.c7c3"
        assert q_healthy.qsize() == 1
        assert q_healthy.get_nowait().type == "test.c7c3"
        assert q_closing.qsize() == 0, "closing foreign loop queue must not be mutated cross-thread"
        assert q_stopped.qsize() == 0, "stopped foreign loop queue must not be mutated cross-thread"
        assert seen_sync == ["test.c7c3"], "sync handlers must still run after closing loop"

    asyncio.run(_run())


def test_c7_c3_streamhub_skips_stopped_and_closing_foreign_loops_and_is_thread_safe() -> None:
    """In `StreamHub._deliver()`, a non-running foreign loop (and a closing
    foreign loop when publishing from another running loop) must be skipped
    rather than mutated cross-thread; concurrent subscribe/unsubscribe/publish
    across threads must raise zero `Set changed size during iteration` errors."""

    class _StoppedLoop:
        def is_running(self) -> bool:
            return False

        def call_soon_threadsafe(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("stopped loop must not be called")

    class _ClosingLoop:
        def is_running(self) -> bool:
            return True

        def call_soon_threadsafe(self, *_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("Event loop is closed")

    async def _run() -> None:
        hub = StreamHub()
        q_healthy = hub.subscribe("s1")
        q_stopped: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=10)
        q_closing: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=10)
        with hub._lock:
            hub._subs["s1"].update({q_stopped, q_closing})
            hub._queue_loops[id(q_stopped)] = _StoppedLoop()  # type: ignore[assignment]
            hub._queue_loops[id(q_closing)] = _ClosingLoop()  # type: ignore[assignment]

        hub.publish("s1", {"event": "token", "data": {"text": "hello"}})
        assert q_healthy.qsize() == 1
        assert q_healthy.get_nowait()["data"]["text"] == "hello"
        assert q_stopped.qsize() == 0
        assert q_closing.qsize() == 0

    asyncio.run(_run())

    # Cross-thread concurrency stress on StreamHub & EventBus
    hub = StreamHub()
    errors: list[BaseException] = []
    stop = threading.Event()

    def _churn() -> None:
        try:
            while not stop.is_set():
                q = hub.subscribe("race")
                hub.unsubscribe("race", q)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def _pub() -> None:
        try:
            for i in range(400):
                hub.publish("race", {"event": "token", "data": {"i": i}})
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            stop.set()

    t1 = threading.Thread(target=_churn)
    t2 = threading.Thread(target=_pub)
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert errors == [], errors


# =========================================================================== #
# 4. C7-B2 (P0, core/events.py): event_is_local_only checks run_id & chat_thread_id
# =========================================================================== #


def test_c7_b2_event_is_local_only_checks_workflow_run_and_chat_thread_id(
    tmp_path: Path,
) -> None:
    """`event_is_local_only(event, engine)` MUST return True when:
    - `payload["run_id"]` references a `WorkflowRunRecord` with `local_only=True`
    - `payload["chat_thread_id"]` references a Local-only `ChatThread`
    and False for non-local runs/threads, while failing closed on DB errors."""
    engine = make_engine(tmp_path / "events_b2.db")
    init_db(engine)

    with session_scope(engine) as db:
        db.add(WorkflowRunRecord(id="wfrun_local", workflow_name="client_audit", local_only=True))
        db.add(WorkflowRunRecord(id="wfrun_public", workflow_name="daily_brief", local_only=False))
        db.add(
            ChatThreadRecord(
                id="thr_local",
                title="Local Client",
                setup_json=json.dumps({"local_only": True}),
            )
        )
        db.add(
            ChatThreadRecord(
                id="thr_public",
                title="Public Chat",
                setup_json=json.dumps({"local_only": False}),
            )
        )
        db.commit()

    # WorkflowRunRecord.local_only == True (no local_only stamp on payload, session_id=None)
    assert event_is_local_only(Event(type="workflow.completed", payload={"run_id": "wfrun_local"}), engine) is True
    assert event_is_local_only({"type": "workflow.waiting", "payload": {"run_id": "wfrun_local"}}, engine) is True
    assert event_is_local_only(Event(type="workflow.completed", payload={"run_id": "wfrun_public"}), engine) is False
    assert event_is_local_only(Event(type="workflow.completed", payload={"run_id": "wfrun_missing"}), engine) is False

    # chat_thread_id checked alongside thread_id
    assert (
        event_is_local_only(Event(type="workflow.completed", payload={"chat_thread_id": "thr_local"}), engine)
        is True
    )
    assert (
        event_is_local_only(
            Event(type="workflow.completed", payload={"thread_id": "thr_public", "chat_thread_id": "thr_local"}),
            engine,
        )
        is True
    )
    assert (
        event_is_local_only(Event(type="workflow.completed", payload={"chat_thread_id": "thr_public"}), engine)
        is False
    )

    # Fail closed on DB error when run_id is present
    class _BrokenEngine:
        pass

    assert event_is_local_only(Event(type="workflow.completed", payload={"run_id": "wfrun_any"}), _BrokenEngine()) is True


# =========================================================================== #
# 5. C7-C4 (P1): Sealed-room page Door relays survive client TCP half-close
# =========================================================================== #


def _start_delayed_http_server(body: bytes, delay_s: float = 0.1) -> tuple[socket.socket, int, threading.Thread]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = int(srv.getsockname()[1])

    def _serve() -> None:
        try:
            conn, _ = srv.accept()
            with conn:
                conn.settimeout(5.0)
                # Read until client half-closes (SHUT_WR) — the exact HTTP/1.0 pattern.
                chunks = []
                while True:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    chunks.append(chunk)
                time.sleep(delay_s)
                resp = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
                conn.sendall(resp)
        finally:
            srv.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return srv, port, t


def test_c7_c4_relay_py_survives_stdin_eof_half_close_and_short_writes() -> None:
    """`RELAY_PY` MUST NOT kill the response thread on stdin EOF, and MUST loop
    until every byte of `os.write(1, ...)` is written."""
    payload = (b"0123456789ABCDEF" * 8192)  # 128 KB
    expected = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
    _srv, port, t = _start_delayed_http_server(payload, delay_s=0.1)

    proc = subprocess.Popen(
        [sys.executable, "-c", RELAY_PY, str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n")
    proc.stdin.flush()
    proc.stdin.close()  # client half-close BEFORE server replies!
    out = proc.stdout.read()
    rc = proc.wait(timeout=10)
    t.join(timeout=5)
    assert rc == 0, proc.stderr.read() if proc.stderr else ""
    assert out == expected

    # Short-write loop verification: wrap os.write in the child so each call writes <= 777 bytes.
    small_payload = b"XYZ-" * 4096  # 16 KB
    expected_small = (
        b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(small_payload)).encode() + b"\r\n\r\n" + small_payload
    )
    _srv2, port2, t2 = _start_delayed_http_server(small_payload, delay_s=0.05)
    wrapper = (
        "import os\n"
        "_real_write = os.write\n"
        "def _short_write(fd, data):\n"
        "    if fd == 1 and len(data) > 777:\n"
        "        data = memoryview(data)[:777]\n"
        "    return _real_write(fd, data)\n"
        "os.write = _short_write\n"
        + RELAY_PY
    )
    proc2 = subprocess.Popen(
        [sys.executable, "-c", wrapper, str(port2)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc2.stdin is not None and proc2.stdout is not None
    proc2.stdin.write(b"GET /short HTTP/1.0\r\n\r\n")
    proc2.stdin.flush()
    proc2.stdin.close()
    out2 = proc2.stdout.read()
    rc2 = proc2.wait(timeout=10)
    t2.join(timeout=5)
    assert rc2 == 0
    assert out2 == expected_small


@requires_node
def test_c7_c4_relay_js_survives_stdin_eof_half_close_and_bash_waits() -> None:
    """`RELAY_JS` MUST half-close (`c.end()`) rather than exiting immediately
    on stdin EOF, delivering the entire 128 KB delayed response with exit 0;
    `RELAY_BASH` waits for background `cat <&3` instead of killing it."""
    payload = (b"NODE-RELAY-BYTE-" * 8192)  # 128 KB
    expected = b"HTTP/1.0 200 OK\r\nContent-Length: " + str(len(payload)).encode() + b"\r\n\r\n" + payload
    _srv, port, t = _start_delayed_http_server(payload, delay_s=0.1)

    proc = subprocess.Popen(
        ["node", "-e", RELAY_JS, str(port)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(b"GET / HTTP/1.0\r\nHost: localhost\r\n\r\n")
    proc.stdin.flush()
    proc.stdin.close()
    out = proc.stdout.read()
    rc = proc.wait(timeout=10)
    t.join(timeout=5)
    assert rc == 0, proc.stderr.read() if proc.stderr else ""
    assert out == expected

    assert "wait $!" in RELAY_BASH
    assert "kill $!" not in RELAY_BASH


# =========================================================================== #
# 6. C7-C6 (P1): TerminalManager.create() & retry_restore() honor self._closing
# =========================================================================== #


class _BlockingFakeBackend:
    def __init__(self, entered: threading.Event, gate: threading.Event) -> None:
        self._entered = entered
        self._gate = gate
        self.alive_flag = False
        self.killed = False

    def start(self, argv: list[str], cwd: str, env: dict | None, cols: int, rows: int) -> None:
        self._entered.set()
        self._gate.wait(timeout=5.0)
        self.alive_flag = True

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        return b""

    def write(self, data: str | bytes) -> None:
        pass

    def resize(self, cols: int, rows: int) -> None:
        pass

    def kill(self) -> None:
        self.killed = True
        self.alive_flag = False

    def is_alive(self) -> bool:
        return self.alive_flag

    @property
    def exit_code(self) -> int | None:
        return None if self.alive_flag else 0


assert isinstance(_BlockingFakeBackend(threading.Event(), threading.Event()), PtyBackend)


class _FakeTokenStore:
    def __init__(self) -> None:
        self.active: dict[str, str] = {}

    def issue(self, pane_id: str, *_a: Any, **_k: Any) -> str:
        tok = f"tok-{pane_id}"
        self.active[pane_id] = tok
        return tok

    def revoke(self, pane_id: str) -> None:
        self.active.pop(pane_id, None)

    def revoke_all(self) -> None:
        self.active.clear()


def test_c7_c6_create_and_retry_restore_kill_shell_and_revoke_tokens_when_closing(
    tmp_path: Path,
) -> None:
    """When `kill_all()` runs while `create()` OR `retry_restore()` is blocked
    in backend `start()`, the late-spawning backend MUST be killed, MUST NOT be
    registered into `_sessions`, and MUST leave zero active pane tokens."""
    # --- Part A: create() racing with kill_all() ---
    entered = threading.Event()
    gate = threading.Event()
    fb = _BlockingFakeBackend(entered, gate)
    tokens = _FakeTokenStore()
    mgr = TerminalManager(state_path=tmp_path / "terminals.json")
    mgr.pane_tokens = tokens

    # Mint a token right before spawn to prove cleanup revokes post-kill_all tokens too.
    orig_spawn = mgr._spawn

    def _spawn_with_token(*args: Any, **kwargs: Any) -> Any:
        # Simulate a token minted for the pending pane during create()
        with mgr._lock:
            pending = list(mgr._pending_panes)
        if pending:
            tokens.issue(pending[0])
        return orig_spawn(*args, **kwargs)

    mgr._spawn = _spawn_with_token  # type: ignore[method-assign]

    exc_box: list[BaseException] = []

    def _do_create() -> None:
        try:
            mgr.create(cwd=str(tmp_path), backend=fb)
        except BaseException as exc:  # noqa: BLE001
            exc_box.append(exc)

    th = threading.Thread(target=_do_create)
    th.start()
    assert entered.wait(timeout=5.0), "fake backend never reached start()"
    mgr.kill_all()
    gate.set()
    th.join(timeout=5.0)

    assert len(exc_box) == 1 and isinstance(exc_box[0], RuntimeError)
    assert "shutting down" in str(exc_box[0]).lower()
    assert fb.killed is True and fb.is_alive() is False
    assert mgr._sessions == {}
    assert tokens.active == {}

    # Calling create() AFTER kill_all() rejects immediately without spawning.
    with pytest.raises(RuntimeError, match="shutting down"):
        mgr.create(cwd=str(tmp_path), backend=fb)

    # --- Part B: retry_restore() racing with kill_all() ---
    entered2 = threading.Event()
    gate2 = threading.Event()
    fb2 = _BlockingFakeBackend(entered2, gate2)
    tokens2 = _FakeTokenStore()
    mgr2 = TerminalManager(state_path=tmp_path / "terminals2.json")
    mgr2.pane_tokens = tokens2
    rid = "term_retry_race"
    mgr2._restore_failed[rid] = {
        "id": rid,
        "shell": "sh",
        "argv": ["sh"],
        "cwd": str(tmp_path),
        "cols": 80,
        "rows": 24,
    }
    orig_spawn2 = mgr2._spawn

    def _spawn_fb2(cwd, shell_name, argv, cols, rows, backend=None, env=None, **kw):  # noqa: ANN001
        tokens2.issue(rid)
        return orig_spawn2(cwd, shell_name, argv, cols, rows, fb2, env, **kw)

    mgr2._spawn = _spawn_fb2  # type: ignore[method-assign]

    exc_box2: list[BaseException] = []

    def _do_retry() -> None:
        try:
            mgr2.retry_restore(rid)
        except BaseException as exc:  # noqa: BLE001
            exc_box2.append(exc)

    th2 = threading.Thread(target=_do_retry)
    th2.start()
    assert entered2.wait(timeout=5.0), "retry_restore backend never reached start()"
    mgr2.kill_all()
    gate2.set()
    th2.join(timeout=5.0)

    assert len(exc_box2) == 1 and isinstance(exc_box2[0], RuntimeError)
    assert "shutting down" in str(exc_box2[0]).lower()
    assert fb2.killed is True and fb2.is_alive() is False
    assert mgr2._sessions == {}
    assert tokens2.active == {}
    # Entry kept in _restore_failed so the pane is not silently lost.
    assert rid in mgr2._restore_failed

    with pytest.raises(RuntimeError, match="shutting down"):
        mgr2.retry_restore(rid)


# =========================================================================== #
# 7. C7-C7 (P1): Desktop Linux failed-update recovery & bounded taskkill
# =========================================================================== #


@requires_node
def test_c7_c7_linux_failed_update_respawns_still_exiting_daemon_without_crash_count(
    tmp_path: Path,
) -> None:
    """When `applyPendingUpdate()` fails after Linux `killChild` sent async
    SIGTERM (so `daemonProc` still has `exitCode === null && signalCode === null`),
    it MUST call `waitAndKillLinuxPidsSync([daemonProc.pid])` and mark
    `_services.daemon.manualRestart = true` so the delayed `onGone` respawns the
    daemon with zero crash increments."""
    decls = "\n".join(
        _decl(n)
        for n in (
            "RESTART_BACKOFF_MS",
            "FAST_DEATH_MS",
            "FAST_DEATHS_TO_VERIFY",
            "RESTART_CAP_MAX",
            "RESTART_CAP_WINDOW_MS",
            "DEATHS_DAY_MS",
            "DEATHS_DAY_TOAST_AT",
            "_services",
            "_trayDegraded",
            "UPDATE_TIDY_SHUTDOWN_MS",
        )
    )
    lifted = "\n".join(
        [
            _lift("function markTrayDegraded("),
            _lift("function markTrayHealthy("),
            _lift("function notifyCrashLoop("),
            _lift("function startService("),
            _lift("function respawnStoppedServices("),
            _lift("async function applyPendingUpdate("),
        ]
    )
    script = f"""
const {{ EventEmitter }} = require("events");
Object.defineProperty(process, "platform", {{ value: "linux" }});
let shuttingDown = false, isQuitting = false, windowsSessionEnding = false;
let daemonProc = null, dashboardProc = null;
let updateInstallInFlight = false;
let pendingUpdateInfo = {{ version: "1.813.0" }};
let tray = {{ setToolTip: () => {{}} }};
class Notification {{ constructor() {{}} show() {{}} }}
function desktopLog() {{}}
function fileLogger() {{ return () => {{}}; }}
function verifyInstallIntegrity() {{ return {{ ok: true, checked: 1 }}; }}
function handleCorruptInstall() {{}}
function refreshTrayMenu() {{}}
function armDashboardReload() {{}}
function isWindowsShutdownExit() {{ return false; }}
function adoptOrReplaceExistingDaemon() {{}}
function dropPendingIfOffChannel() {{ return false; }}
function cachedInstallerStateAsync() {{ return Promise.resolve("ok"); }}
function markUpdatePending() {{}}
function codeHostHome() {{ return "/tmp/home"; }}
function quitCodeHost() {{ return Promise.resolve(false); }}
function abortUpdateInstall() {{ updateInstallInFlight = false; }}
function shutdown() {{}}
function sweepOrphanDaemons() {{}}
function requestDaemonShutdown() {{ return Promise.resolve(false); }}
const killedChildren = [];
const waitedLinuxPids = [];
function killChild(child, label, reason) {{
  // Simulates Linux async SIGTERM: child has NOT exited yet when killChild returns.
  killedChildren.push({{ pid: child && child.pid, label, reason }});
}}
function waitAndKillLinuxPidsSync(pids) {{
  waitedLinuxPids.push(pids.slice());
}}
const _autoUpdater = new EventEmitter();
_autoUpdater.quitAndInstall = () => {{ throw new Error("EACCES: read-only AppImage"); }};
{decls}
{lifted}
let spawns = 0;
const spawnFn = () => {{
  spawns += 1;
  const c = new EventEmitter();
  c.pid = 7000 + spawns;
  c.exitCode = null;
  c.signalCode = null;
  return c;
}};
const oldDaemon = startService("daemon", spawnFn);
(async () => {{
  await applyPendingUpdate();
  const manualAfterFail = _services.daemon.manualRestart;
  const spawnsBeforeClose = spawns;
  // Simulate delayed Linux SIGTERM close event arriving on the next tick.
  oldDaemon.signalCode = "SIGTERM";
  oldDaemon.emit("close", null);
  console.log(JSON.stringify({{
    killedChildren,
    waitedLinuxPids,
    manualAfterFail,
    spawnsBeforeClose,
    spawnsAfterClose: spawns,
    newDaemonPid: daemonProc.pid,
    restarts: _services.daemon.restarts || 0,
    fastDeaths: _services.daemon.fastDeaths || 0,
    restartTimes: _services.daemon.restartTimes || [],
    manualAfterClose: _services.daemon.manualRestart,
    isQuitting,
  }}));
}})();
"""
    out = _run_node(script, tmp_path, "c7_c7_linux_update_fail")
    assert out["waitedLinuxPids"] == [[7001]]
    assert out["manualAfterFail"] is True
    assert out["spawnsBeforeClose"] == 1, "must not double-spawn before dying child closes"
    assert out["spawnsAfterClose"] == 2, "delayed onGone must cleanly respawn the daemon"
    assert out["newDaemonPid"] == 7002
    assert out["restarts"] == 0, "updater's own SIGTERM must NOT count as a crash"
    assert out["fastDeaths"] == 0
    assert out["restartTimes"] == []
    assert out["manualAfterClose"] is False
    assert out["isQuitting"] is False


@requires_node
def test_c7_c7_windows_taskkill_spawnsync_calls_have_finite_timeout(tmp_path: Path) -> None:
    """Both `killChild` and `sweepOrphanDaemons` MUST pass an explicit positive
    finite `timeout` to `spawnSync("taskkill", ...)` on Windows."""
    script = "\n".join(
        [
            'const path = require("path");',
            'Object.defineProperty(process, "platform", { value: "win32" });',
            "const calls = [];",
            "function spawnSync(cmd, args, opts) {",
            "  calls.push({ cmd, args, timeout: opts && opts.timeout, hide: !!(opts && opts.windowsHide) });",
            "  return { status: 0 };",
            "}",
            "function fileLogger() { return () => {}; }",
            "function desktopLog() {}",
            "function codeHostHome() { return 'home'; }",
            "function codeHostRecord() { return null; }",
            "function listDaemonProcesses() { return [{ ProcessId: 9191, ExecutablePath: 'C:\\\\App\\\\resources\\\\daemon\\\\ironjarvis.exe' }]; }",
            "function ownDaemonDirs() { return ['C:\\\\App\\\\resources\\\\daemon']; }",
            "function knownDaemonPids() { return [9191]; }",
            _decl("KILL_GRACE_MS"),
            _lift("function pickOwnDaemonPids("),
            _lift("function sweepArgs("),
            _lift("function killChild("),
            _lift("function sweepOrphanDaemons("),
            'killChild({ pid: 8181, exitCode: null, signalCode: null }, "daemon", "quit");',
            "sweepOrphanDaemons();",
            "console.log(JSON.stringify({ calls }));",
        ]
    )
    out = _run_node(script, tmp_path, "c7_c7_taskkill_timeout")
    taskkills = [c for c in out["calls"] if c["cmd"] == "taskkill"]
    assert len(taskkills) == 2, out
    for call in taskkills:
        assert call["hide"] is True
        assert isinstance(call["timeout"], int) and 1000 <= call["timeout"] <= 30000, call


# =========================================================================== #
# 8. C7-C10 (P2): PhoneDoor rejects WebSocket /pair with websocket.close(1008)
# =========================================================================== #


def test_c7_c10_phone_door_ws_pair_closes_with_1008_and_zero_http_frames(
    tmp_path: Path,
) -> None:
    """A WebSocket scope to `/pair` on a Tailscale IP MUST emit ONLY
    `websocket.close` (code `1008`) and ZERO `http.response.*` ASGI messages,
    while HTTP `GET /pair` still serves the pairing page."""
    home = tmp_path / "phone_home"
    home.mkdir()
    engine = make_engine(home / "phone.db")
    init_db(engine)
    platform = SimpleNamespace(
        config=Config(home=home, project_root=home),
        engine=engine,
        event_bus=EventBus(),
    )

    from fastapi import FastAPI

    door = PhoneDoor(platform, FastAPI())

    async def _call(scope: dict[str, Any]) -> list[dict[str, Any]]:
        sent: list[dict[str, Any]] = []

        async def _receive() -> dict[str, Any]:
            return {"type": "websocket.connect"} if scope["type"] == "websocket" else {"type": "http.request", "body": b""}

        async def _send(msg: dict[str, Any]) -> None:
            sent.append(msg)

        await door(scope, _receive, _send)
        return sent

    ws_scope = {
        "type": "websocket",
        "path": "/pair",
        "query_string": b"",
        "headers": [(b"host", b"100.64.0.2:8790")],
        "client": ("100.64.0.1", 54321),
        "server": ("100.64.0.2", 8790),
    }
    ws_sent = asyncio.run(_call(ws_scope))
    assert ws_sent == [{"type": "websocket.close", "code": 1008}]
    assert not any(m.get("type", "").startswith("http.response.") for m in ws_sent)

    # Positive control: HTTP GET /pair still returns 200 HTML.
    http_scope = {
        "type": "http",
        "method": "GET",
        "path": "/pair",
        "query_string": b"",
        "headers": [(b"host", b"100.64.0.2:8790")],
        "client": ("100.64.0.1", 54321),
        "server": ("100.64.0.2", 8790),
    }
    http_sent = asyncio.run(_call(http_scope))
    assert http_sent[0]["type"] == "http.response.start"
    assert http_sent[0]["status"] == 200


# =========================================================================== #
# 9. C7-C11 (P2): /events WebSocket send timeout & clean it.aclose() teardown
# =========================================================================== #


def _extract_events_ws_handler(bus: EventBus) -> Any:
    """Register `daemon/routes/system.py` onto a minimal FastAPI app and return
    the `/events` WebSocket endpoint coroutine function directly."""
    from fastapi import FastAPI

    app = FastAPI()
    platform = SimpleNamespace(event_bus=bus, engine=None, config=SimpleNamespace(home=Path(".")))
    d = SimpleNamespace(platform=platform, loop_health={})
    system_routes.register(app, d)
    for route in app.routes:
        if getattr(route, "path", None) == "/events":
            return route.endpoint
    raise AssertionError("/events WebSocket route not registered")


class _FakeEventsWS:
    def __init__(
        self,
        *,
        recv_queue: asyncio.Queue[Any],
        send_hang: bool = False,
    ) -> None:
        self.headers: dict[str, str] = {}
        self.query_params: dict[str, str] = {}
        self._recv_queue = recv_queue
        self._send_hang = send_hang
        self.accepted = False
        self.closed = False
        self.sent: list[str] = []

    async def accept(self) -> None:
        self.accepted = True

    async def receive(self) -> Any:
        item = await self._recv_queue.get()
        if isinstance(item, BaseException):
            raise item
        return item

    async def send_text(self, text: str) -> None:
        if self._send_hang:
            await asyncio.sleep(3600)
        self.sent.append(text)

    async def close(self, code: int = 1000) -> None:
        self.closed = True


def test_c7_c11_events_ws_teardown_clean_aclose_and_bounded_send_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(a) Normal disconnect awaits cancelled tasks before `it.aclose()`,
    raising zero `RuntimeError: asynchronous generator is already running` and
    emptying `bus._subscribers` immediately.
    (b) A hanging `ws.send_text` times out cleanly on `_EVENTS_SEND_TIMEOUT_S`
    and unsubscribes."""
    monkeypatch.setattr(system_routes, "_ws_token_ok", lambda _ws: True)

    async def _case_normal_disconnect() -> None:
        bus = EventBus()
        aclose_errors: list[BaseException] = []
        aclose_called = False
        real_subscribe = bus.subscribe

        class _SpyAsyncGen:
            def __init__(self, inner: Any) -> None:
                self._inner = inner

            def __aiter__(self) -> Any:
                return self

            async def __anext__(self) -> Any:
                return await self._inner.__anext__()

            async def aclose(self) -> None:
                nonlocal aclose_called
                aclose_called = True
                try:
                    await self._inner.aclose()
                except BaseException as exc:  # noqa: BLE001
                    aclose_errors.append(exc)
                    raise

        monkeypatch.setattr(bus, "subscribe", lambda: _SpyAsyncGen(real_subscribe()))
        handler = _extract_events_ws_handler(bus)
        recv_q: asyncio.Queue[Any] = asyncio.Queue()
        ws = _FakeEventsWS(recv_queue=recv_q)
        task = asyncio.create_task(handler(ws))
        # Let handler accept and park on recv_task + next_task.
        await asyncio.sleep(0.03)
        assert len(bus._subscribers) == 1

        # Trigger normal client disconnect while next_task is parked inside it.__anext__().
        await recv_q.put(WebSocketDisconnect(code=1000))
        await asyncio.wait_for(task, timeout=2.0)

        assert aclose_called is True
        assert aclose_errors == [], f"it.aclose() raised: {aclose_errors}"
        assert len(bus._subscribers) == 0
        assert ws.closed is True

    asyncio.run(_case_normal_disconnect())

    # (b) Hanging ws.send_text on live event AND on keepalive ping times out cleanly.
    monkeypatch.setattr(system_routes, "_EVENTS_SEND_TIMEOUT_S", 0.05)
    monkeypatch.setattr(system_routes, "_EVENTS_KEEPALIVE_S", 0.05)

    async def _case_hanging_send(trigger_event: bool) -> None:
        bus = EventBus()
        handler = _extract_events_ws_handler(bus)
        recv_q: asyncio.Queue[Any] = asyncio.Queue()
        ws = _FakeEventsWS(recv_queue=recv_q, send_hang=True)
        t0 = time.monotonic()
        task = asyncio.create_task(handler(ws))
        await asyncio.sleep(0.02)
        assert len(bus._subscribers) == 1
        if trigger_event:
            await bus.publish("test.stalled", {"x": 1})
        await asyncio.wait_for(task, timeout=2.0)
        assert time.monotonic() - t0 < 1.5
        assert len(bus._subscribers) == 0
        assert ws.closed is True

    asyncio.run(_case_hanging_send(trigger_event=True))
    asyncio.run(_case_hanging_send(trigger_event=False))


def test_c7_c11_events_ws_testclient_teardown_stress_and_outer_cancel(
    tmp_path: Path,
) -> None:
    """Multi-iteration Starlette `TestClient.websocket_connect('/events')` stress
    pin: `WebSocketTestSession.__exit__` calls `close(1000)` + `cs.cancel()` and
    MUST suffer 0 `CancelledError` flakes and leave 0 lingering subscribers.
    Also verifies outer task cancellation inside `/events` still propagates."""
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path))
    bus = app.state.platform.event_bus
    with TestClient(app) as client:
        for i in range(40):
            with client.websocket_connect("/events") as ws:
                client.portal.call(bus.publish, "test.stress", {"i": i})
                frame = ws.receive_json()
                assert frame["type"] == "test.stress"
                assert frame["payload"]["i"] == i
        assert len(bus._subscribers) == 0

    # Outer task cancellation while parked in handler loop still propagates CancelledError
    async def _case_outer_cancel() -> None:
        local_bus = EventBus()
        handler = _extract_events_ws_handler(local_bus)
        orig_ws_ok = system_routes._ws_token_ok
        system_routes._ws_token_ok = lambda _ws: True  # type: ignore[assignment]
        try:
            ws = _FakeEventsWS(recv_queue=asyncio.Queue())
            task = asyncio.create_task(handler(ws))
            await asyncio.sleep(0.02)
            assert len(local_bus._subscribers) == 1
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert len(local_bus._subscribers) == 0
        finally:
            system_routes._ws_token_ok = orig_ws_ok  # type: ignore[assignment]

    asyncio.run(_case_outer_cancel())


# =========================================================================== #
# 10. C7-C12 (P2): shouldInjectAuth() fails closed on non-HTTP(S) frame URLs
# =========================================================================== #


@requires_node
def test_c7_c12_should_inject_auth_rejects_non_http_frame_urls(tmp_path: Path) -> None:
    """`shouldInjectAuth()` MUST fail closed on `about:srcdoc`, `data:`,
    `blob:`, `file:`, `javascript:`, `about:blank?...`, and malformed `http://`
    even when `referrer` is a dashboard origin, while permitting genuine
    dashboard HTTP(S) frames and uncommitted `about:blank` + dashboard referrer."""
    cases = {
        "srcdoc_with_dash_ref": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "about:srcdoc",
        },
        "data_with_dash_ref": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "data:text/html,<script>fetch('http://127.0.0.1:8787/health')</script>",
        },
        "blob_foreign_with_dash_ref": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "blob:http://127.0.0.1:3000/1234-5678",
        },
        "blob_dash_with_dash_ref": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "blob:http://127.0.0.1:8788/1234-5678",
        },
        "file_with_dash_ref": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "file:///C:/Users/evil.html",
        },
        "javascript_with_dash_ref": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "javascript:alert(1)",
        },
        "blank_with_query": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "about:blank?x=1",
        },
        "malformed_http_frame": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "http://",
        },
        "blank_no_referrer": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "",
            "frameUrl": "about:blank",
        },
        "blank_foreign_referrer": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:5173/",
            "frameUrl": "about:blank",
        },
        "blank_dash_referrer": {
            "url": "http://127.0.0.1:8787/documents/file?path=a.pdf",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "about:blank",
        },
        "genuine_dash_frame": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "http://127.0.0.1:8788/",
            "frameUrl": "http://127.0.0.1:8788/chat",
        },
        "genuine_dash_frame_no_ref": {
            "url": "http://127.0.0.1:8787/health",
            "requestHeaders": {},
            "referrer": "",
            "frameUrl": "http://127.0.0.1:8788/chat",
        },
    }
    script = "\n".join(
        [
            'const DASHBOARD_ORIGINS = new Set(["http://localhost:8788", "http://127.0.0.1:8788"]);',
            _lift("function shouldInjectAuth("),
            f"const cases = {json.dumps(cases)};",
            "const out = {};",
            "for (const k of Object.keys(cases)) out[k] = shouldInjectAuth(cases[k], DASHBOARD_ORIGINS, 8787);",
            "console.log(JSON.stringify(out));",
        ]
    )
    got = _run_node(script, tmp_path, "c7_c12_should_inject_auth")
    expected_true = {"blank_dash_referrer", "genuine_dash_frame", "genuine_dash_frame_no_ref"}
    for name, verdict in got.items():
        assert verdict is (name in expected_true), f"{name}: got {verdict}"
