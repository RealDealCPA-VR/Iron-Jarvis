"""Falsifiable tests for v1.837.0 idle memory optimizations (Phase 1 + Phase 2):
- SQLite pool & cache right-sizing (pool_size=4, max_overflow=24, pool_recycle=1800, cache_size=-4000)
- daemon/memory_trim.py (PRAGMA shrink_memory, gc.collect, OpenAPI schema release, OS WS trim, idle loop)
- Zero eager PIL / pdf_inspector / phrasings imports at boot and GET /onboarding
- Lazy ConPTY terminal rehydration (zero spawn at boot; seamless wake + scrollback on attach/write/resize)
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core import db as db_mod
from iron_jarvis.daemon import memory_trim as MT
from iron_jarvis.terminals.manager import TerminalManager

pytestmark = pytest.mark.usefixtures("no_network")


def test_sqlite_pool_and_cache_right_sized_for_low_idle_ram(tmp_path: Path) -> None:
    eng = db_mod.make_engine(tmp_path / "idle.db")
    try:
        assert eng.pool.size() == 4
        assert eng.pool._max_overflow == 24
        assert eng.pool._recycle == 1800
        with eng.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA cache_size").scalar() == -4000
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == db_mod.BUSY_TIMEOUT_MS
    finally:
        eng.dispose()


def test_trim_idle_memory_shrinks_sqlite_restores_busy_timeout_clears_openapi_and_calls_os_trim(
    tmp_path: Path,
) -> None:
    eng = db_mod.make_engine(tmp_path / "trim.db")
    db_mod.init_db(eng)
    try:
        fake_app = SimpleNamespace(openapi_schema={"openapi": "3.1.0", "paths": {}})
        os_calls: list[int] = []

        res = MT.trim_idle_memory(
            eng,
            app=fake_app,
            os_trim_fn=lambda: (os_calls.append(1) or True),
        )
        assert res["sqlite_shrunk"] is True
        assert res["openapi_cleared"] is True
        assert fake_app.openapi_schema is None
        assert res["os_trimmed"] is True
        assert os_calls == [1]
        assert isinstance(res["gc_collected"], int)

        # Standard busy_timeout MUST be restored after the short-timeout shrink.
        with eng.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == db_mod.BUSY_TIMEOUT_MS
    finally:
        eng.dispose()

    # In-memory engine is safely skipped.
    mem = db_mod.make_engine(":memory:")
    try:
        assert MT.shrink_sqlite_memory(mem) is False
    finally:
        mem.dispose()


@pytest.mark.asyncio
async def test_idle_trim_loop_runs_once_after_boot_and_once_per_idle_window(tmp_path: Path) -> None:
    eng = db_mod.make_engine(tmp_path / "loop.db")
    db_mod.init_db(eng)
    try:
        clock = [100.0]
        last_act = [100.0]
        busy = [False]
        trims: list[dict[str, Any]] = []
        ticks: list[tuple[bool, Any]] = []
        gate = asyncio.Event()
        waiting = asyncio.Event()

        async def _step_sleep(_delay: float) -> None:
            waiting.set()
            await gate.wait()
            gate.clear()

        async def _advance() -> None:
            await waiting.wait()
            waiting.clear()
            gate.set()
            await waiting.wait()

        task = asyncio.create_task(
            MT.idle_trim_loop(
                eng,
                is_busy=lambda: busy[0],
                last_activity=lambda: last_act[0],
                boot_settle_s=30.0,
                idle_after_s=120.0,
                check_every_s=15.0,
                clock=lambda: clock[0],
                sleep_fn=_step_sleep,
                os_trim_fn=lambda: True,
                on_trim=lambda r: trims.append(r),
                on_tick=lambda ok, exc: ticks.append((ok, exc)),
            )
        )
        try:
            # 1. Boot settle trim fires once when boot_settle_s completes.
            await _advance()
            assert len(trims) == 1

            # 2. Staying idle with no new activity MUST NOT re-trim repeatedly.
            clock[0] = 500.0
            await _advance()
            await _advance()
            assert len(trims) == 1

            # 3. New activity while busy does not trim.
            last_act[0] = 500.0
            busy[0] = True
            clock[0] = 700.0
            await _advance()
            assert len(trims) == 1

            # 4. Once idle for >= idle_after_s after new activity, trims ONCE more.
            busy[0] = False
            await _advance()
            assert len(trims) == 2

            # 5. Still no repeat without another activity advance.
            clock[0] = 1200.0
            await _advance()
            assert len(trims) == 2
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    finally:
        eng.dispose()


def test_boot_and_onboarding_do_not_eagerly_import_pil_pdf_inspector_or_phrasings(
    tmp_path: Path,
) -> None:
    """Fresh subprocess proof: create_app + lifespan + GET /health + GET /onboarding
    must NOT pull PIL, pdf_inspector, or capability_search.phrasings into sys.modules."""
    code = f"""
import json, sys
from fastapi.testclient import TestClient
from iron_jarvis.daemon.app import create_app

app = create_app({str(tmp_path / "home")!r})
with TestClient(app) as client:
    r1 = client.get("/health")
    r2 = client.get("/onboarding")
    assert r1.status_code == 200
    assert r2.status_code == 200
    loaded = [
        m for m in (
            "PIL",
            "PIL._imaging",
            "pdf_inspector",
            "iron_jarvis.capability_search.phrasings",
        )
        if m in sys.modules
    ]
    print(json.dumps({{"loaded": loaded}}))
app.state.platform.engine.dispose()
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    payload = json.loads(proc.stdout.strip().splitlines()[-1])
    assert payload["loaded"] == [], f"Unexpected eager imports: {payload['loaded']}"


class _FakePtyBackend:
    """Lightweight deterministic backend recording spawns, writes, resizes, and kills."""

    pushes_output = False

    def __init__(self, log_list: list[str]) -> None:
        self._log = log_list
        self._alive = False
        self.exit_code: int | None = None
        self.pid = 42424
        self.written: list[bytes] = []
        self.resized: list[tuple[int, int]] = []

    def start(self, argv: list[str], cwd: str, env: dict | None, cols: int, rows: int) -> None:
        self._alive = True
        self._log.append(f"start:{cols}x{rows}")

    def is_alive(self) -> bool:
        return self._alive

    def read(self, max_bytes: int = 65536) -> bytes:
        return b""

    def write(self, data: str | bytes) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self.written.append(raw)
        self._log.append(f"write:{raw.decode('utf-8', errors='replace')}")

    def resize(self, cols: int, rows: int) -> None:
        self.resized.append((cols, rows))
        self._log.append(f"resize:{cols}x{rows}")

    def kill(self) -> None:
        self._alive = False
        self._log.append("kill")


def test_lazy_terminal_rehydration_defers_spawn_preserves_scrollback_and_wakes_on_demand(
    tmp_path: Path,
) -> None:
    state_path = tmp_path / "terminals.json"
    sb_dir = tmp_path / "terminals-scrollback"
    sb_dir.mkdir(parents=True)
    (sb_dir / "term_lazy_1.bin").write_bytes(b"prior output line 1\r\n")
    (sb_dir / "term_lazy_2.bin").write_bytes(b"pane 2 history\r\n")
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "terminals": [
                    {
                        "id": "term_lazy_1",
                        "name": "Dev Shell",
                        "cwd": str(tmp_path),
                        "cols": 100,
                        "rows": 30,
                        "scrollback_file": "term_lazy_1.bin",
                    },
                    {
                        "id": "term_lazy_2",
                        "name": "Idle Shell",
                        "cwd": str(tmp_path),
                        "cols": 80,
                        "rows": 24,
                        "scrollback_file": "term_lazy_2.bin",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    events: list[str] = []
    fake_backend = _FakePtyBackend(events)
    mgr = TerminalManager(state_path=state_path)

    # 1. Lazy rehydrate restores both panes immediately with ZERO backend spawns!
    count = mgr.rehydrate(backend=fake_backend, lazy=True)
    assert count == 2
    assert events == []

    s1 = mgr.get("term_lazy_1")
    s2 = mgr.get("term_lazy_2")
    assert s1 is not None and s2 is not None
    assert s1.alive and s1.dormant
    assert s2.alive and s2.dormant
    assert b"prior output line 1" in s1.scrollback_bytes()
    assert len(mgr.list()) == 2

    # 2. Killing a dormant pane NEVER spawns a shell!
    assert mgr.kill("term_lazy_2") is True
    assert events == []
    assert not s2.alive

    # 3. First subscribe() wakes the real shell single-flight and replays saved scrollback!
    history, sub = s1.subscribe()
    try:
        assert b"prior output line 1" in history
        assert not s1.dormant
        assert events == ["start:100x30"]
        # Subsequent writes go straight to the live backend without spawning again.
        s1.write("echo hi\r")
        assert events == ["start:100x30", "write:echo hi\r"]
    finally:
        s1.unsubscribe(sub)
        mgr.kill_all()


def test_lazy_terminal_rehydration_reports_missing_shell_in_restore_failed_panes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_path = tmp_path / "terminals.json"
    gone = "definitely-not-a-real-shell-binary-v1837"
    monkeypatch.setattr(
        "iron_jarvis.terminals.shells.available_shells",
        lambda: [{"name": "fish", "argv": [gone], "label": "fish"}],
    )
    state_path.write_text(
        json.dumps(
            {
                "version": 1,
                "terminals": [
                    {
                        "id": "term_gone_1",
                        "name": "Gone Shell",
                        "cwd": str(tmp_path),
                        "shell": "fish",
                        "argv": [gone],
                        "cols": 80,
                        "rows": 24,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    mgr = TerminalManager(state_path=state_path)
    assert mgr.rehydrate(lazy=True) == 0
    failed = mgr.restore_failed_panes()
    assert [row["id"] for row in failed] == ["term_gone_1"]
    assert "no longer on this pc" in failed[0]["reason"].lower()

