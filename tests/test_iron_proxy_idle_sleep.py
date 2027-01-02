"""Falsifiable unit tests for v1.837.0 Iron-Proxy on-demand idle-sleep."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.iron_proxy import service as ip_svc

pytestmark = pytest.mark.usefixtures("no_network")


def _make_service(tmp_path: Path, *, enabled: bool = True) -> ip_svc.IronProxyService:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    cfg = SimpleNamespace(home=home, iron_proxy_enabled=enabled)
    return ip_svc.IronProxyService(cfg, register=False)


def _wire_fake_running_owned(
    svc: ip_svc.IronProxyService,
    *,
    owned: bool = True,
    kill_log: list[str] | None = None,
    start_log: list[str] | None = None,
) -> None:
    svc._adopt("http://127.0.0.1:41999", "tok-fake-local", 99999, owned=owned)
    svc._features = frozenset(ip_svc.KNOWN_FEATURES)
    svc._outdated = False
    svc._token_bad = False
    svc.note_accounts(
        [{"id": "acc1", "provider": "anthropic", "lane": "cli", "enabled": True}],
        {"acc1": {"status": "ready"}},
    )
    svc._owned_alive = lambda: True  # type: ignore[method-assign]
    if kill_log is not None:
        svc._kill_owned = lambda: kill_log.append("killed")  # type: ignore[method-assign]
    if start_log is not None:
        def _fake_start() -> None:
            start_log.append("started")
            svc._adopt("http://127.0.0.1:41999", "tok-fake-local", 99999, owned=True)

        svc._start_guarded = _fake_start  # type: ignore[method-assign]


def test_owned_iron_proxy_sleeps_after_idle_keeps_cached_accounts_and_wakes_on_demand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert ip_svc.IDLE_STOP_S == 600.0
    clock = [1000.0]
    svc = _make_service(tmp_path, enabled=True)
    svc._clock = lambda: clock[0]

    kills: list[str] = []
    starts: list[str] = []
    _wire_fake_running_owned(svc, owned=True, kill_log=kills, start_log=starts)
    monkeypatch.setattr(svc, "locate", lambda: None)

    # Before IDLE_STOP_S -> stays awake.
    clock[0] = 1599.0
    assert svc.maybe_sleep_if_idle() is False
    assert svc.running() is True
    assert svc.sleeping is False
    assert kills == []

    # Past IDLE_STOP_S -> owned child stops cleanly, sleeping=True, cached accounts preserved!
    clock[0] = 1601.0
    assert svc.maybe_sleep_if_idle() is True
    assert kills == ["killed"]
    assert svc.running() is False
    assert svc.sleeping is True
    assert svc.status()["sleeping"] is True
    assert svc.status()["error"] is None
    assert svc.has_usable_account("claude-cli") is True
    cached = svc.cached_accounts()
    assert cached is not None and len(cached[0]) == 1

    # Calling client() (Connections routes) transparently wakes the sleeping child.
    c1 = svc.client()
    assert c1 is not None
    assert starts == ["started"]
    assert svc.running() is True
    assert svc.sleeping is False

    # Sleep again, then wake via lease_client() (bypasses cooldown on deliberate sleep).
    clock[0] = 2300.0
    assert svc.maybe_sleep_if_idle() is True
    assert svc.sleeping is True
    svc._last_lease_start = 1e18  # Even if cooldown were hot, deliberate sleep wakes immediately.
    c2 = svc.lease_client()
    assert c2 is not None
    assert starts == ["started", "started"]
    assert svc.running() is True
    assert svc.sleeping is False


def test_external_iron_proxy_is_never_put_to_sleep(tmp_path: Path) -> None:
    clock = [1000.0]
    svc = _make_service(tmp_path, enabled=True)
    svc._clock = lambda: clock[0]

    kills: list[str] = []
    _wire_fake_running_owned(svc, owned=False, kill_log=kills)

    clock[0] = 5000.0
    assert svc.maybe_sleep_if_idle() is False
    assert kills == []
    assert svc.running() is True
    assert svc.sleeping is False


@pytest.mark.asyncio
async def test_watch_loop_puts_idle_owned_proxy_to_sleep_and_keeps_it_asleep(
    tmp_path: Path,
) -> None:
    clock = [100.0]
    svc = _make_service(tmp_path, enabled=True)
    svc._clock = lambda: clock[0]

    kills: list[str] = []
    ensure_calls: list[int] = []
    _wire_fake_running_owned(svc, owned=True, kill_log=kills)
    svc.ensure_running = lambda: (ensure_calls.append(1) or True)  # type: ignore[method-assign]

    ticks: list[tuple[bool, Any]] = []
    clock[0] = 800.0  # past IDLE_STOP_S
    tick_done = asyncio.Event()

    async def _fast_sleep(_delay: float) -> None:
        if len(ticks) >= 3:
            tick_done.set()
            await asyncio.Event().wait()
        await asyncio.sleep(0)

    task = asyncio.create_task(
        ip_svc.watch(
            svc,
            lambda ok, exc: ticks.append((ok, exc)),
            interval=30.0,
            max_interval=600.0,
            idle_stop_s=600.0,
            sleep_fn=_fast_sleep,
        )
    )
    try:
        await asyncio.wait_for(tick_done.wait(), timeout=5.0)
        assert svc.sleeping is True
        assert kills == ["killed"]
        # Watch MUST NOT call ensure_running to wake a sleeping child!
        assert ensure_calls == []
        assert all(ok for ok, _ in ticks)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
