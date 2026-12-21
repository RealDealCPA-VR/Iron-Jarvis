"""P0-4 regression tests: HostedService memory and ``hosted-log-<sid>`` thread
leak fixes on ``archive()`` and ``reap_once()``.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.hosted import programs as PG
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import store
from iron_jarvis.hosted.events import EventLog, make
from tests._build_app_helpers_v1409 import client, frames, new_session, stop_all, until, use_fake


def _log_threads(sid: str) -> list[threading.Thread]:
    name = f"hosted-log-{sid}"
    return [t for t in threading.enumerate() if t.name == name and t.is_alive()]


# --------------------------------------------------------------------------- #
# 1. EventLog thread lifecycle (stop_writer & close)
# --------------------------------------------------------------------------- #


def test_event_log_stop_writer_and_close_terminate_thread(tmp_path):
    sid = "sess_thread_test"
    log_ = EventLog(tmp_path, sid)
    log_.append(make("notice", text="first"))
    assert len(_log_threads(sid)) == 1

    # stop_writer flushes and stops the daemon thread, but stays reusable
    log_.stop_writer()
    assert _log_threads(sid) == []
    assert log_._thread is None
    events, _, _ = log_.read()
    assert [e["text"] for e in events] == ["first"]

    # Appending after stop_writer lazily restarts the writer thread and flushes
    log_.append(make("notice", text="second"))
    assert len(_log_threads(sid)) == 1

    # close permanently stops the writer thread and flushes
    log_.close()
    assert _log_threads(sid) == []
    assert log_._thread is None
    events, _, _ = log_.read()
    assert [e["text"] for e in events] == ["first", "second"]

    # Appending after close does not leak a new thread
    log_.append(make("notice", text="after-close"))
    assert _log_threads(sid) == []


# --------------------------------------------------------------------------- #
# 2. HostedService.archive() evicts LiveSession and closes EventLog thread
# --------------------------------------------------------------------------- #


@pytest.fixture()
def work(tmp_path) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


async def test_archive_evicts_live_session_closes_log_thread_and_reads_from_disk(
    app, work, tmp_path, monkeypatch
):
    use_fake(monkeypatch, "claude_modes", tmp_path / "fake.log")
    svc = S.service_for(app.state.platform)
    try:
        async with client(app) as c:
            s = await new_session(c, work)
            sid = s["id"]
            r = await c.post(
                f"/build/app/sessions/{sid}/turn",
                json={"text": "hello archive", "turn_id": "t1"},
            )
            assert r.status_code == 200, r.text
            assert frames(r.text)[-1]["type"] == "done"
            await until(lambda: sid in svc.live and not (svc.live[sid].turn and svc.live[sid].turn.running))
            assert len(_log_threads(sid)) == 1

            # Archive must stop process, evict from svc.live, and stop log thread
            arch = await c.post(f"/build/app/sessions/{sid}/archive")
            assert arch.status_code == 200, arch.text
            assert arch.json()["archived"] is True
            assert sid not in svc.live
            assert _log_threads(sid) == []

            # Reading archived session lazily reads events from disk without leaking LiveSession
            view = (await c.get(f"/build/app/sessions/{sid}")).json()
            assert view["session"]["archived"] is True
            assert any(e.get("text") == "hello archive" for e in view["events"])
            assert sid not in svc.live
            assert _log_threads(sid) == []

            # Unarchive + send lazily re-hydrates a fresh LiveSession and resumes cleanly
            unarch = await c.post(f"/build/app/sessions/{sid}/unarchive")
            assert unarch.status_code == 200 and unarch.json()["archived"] is False
            assert sid not in svc.live
            r2 = await c.post(
                f"/build/app/sessions/{sid}/turn",
                json={"text": "after unarchive", "turn_id": "t2"},
            )
            assert r2.status_code == 200, r2.text
            assert frames(r2.text)[-1]["type"] == "done"
            assert sid in svc.live
    finally:
        await stop_all(app)


# --------------------------------------------------------------------------- #
# 3. HostedService.reap_once() stops writer thread and evicts idle sessions
# --------------------------------------------------------------------------- #


async def test_reap_once_stops_log_thread_evicts_idle_live_and_rehydrates(
    app, work, tmp_path, monkeypatch
):
    use_fake(monkeypatch, "claude_modes", tmp_path / "fake.log")
    # Avoid OS TCP-table inspection dependency inside sandboxed unit tests
    async def _no_programs(lives):
        return {lv.sid: PG.Reading(known=True, programs=()) for lv in lives}

    monkeypatch.setattr(PG, "read_many", _no_programs)
    svc = S.service_for(app.state.platform)
    try:
        async with client(app) as c:
            s = await new_session(c, work)
            sid = s["id"]
            r = await c.post(
                f"/build/app/sessions/{sid}/turn",
                json={"text": "before idle", "turn_id": "t1"},
            )
            assert r.status_code == 200, r.text
            assert frames(r.text)[-1]["type"] == "done"
            await until(lambda: sid in svc.live and not (svc.live[sid].turn and svc.live[sid].turn.running))
            assert len(_log_threads(sid)) == 1

            # Pass 1: idle past IDLE_S stops process AND stops log writer thread
            t1 = svc.clock() + S.IDLE_S + 1
            stopped = await svc.reap_once(now=t1)
            assert stopped == [sid]
            assert svc.live[sid].proc is None
            assert svc.live[sid].stopped_why == "idle"
            assert _log_threads(sid) == []

            # Pass 2: still inactive past IDLE_S evicts LiveSession completely and closes log
            t2 = t1 + S.IDLE_S + 1
            assert await svc.reap_once(now=t2) == []
            assert sid not in svc.live
            assert _log_threads(sid) == []

            # Reading after eviction re-hydrates events cleanly from disk
            view = (await c.get(f"/build/app/sessions/{sid}")).json()
            assert any(e.get("text") == "before idle" for e in view["events"])
            assert sid not in svc.live

            # Sending a new message lazily creates a fresh LiveSession and succeeds
            r2 = await c.post(
                f"/build/app/sessions/{sid}/turn",
                json={"text": "after eviction", "turn_id": "t2"},
            )
            assert r2.status_code == 200, r2.text
            assert frames(r2.text)[-1]["type"] == "done"
            assert sid in svc.live
    finally:
        await stop_all(app)


async def test_reap_once_never_evicts_active_turn_or_pending_ask(app, work):
    svc = S.service_for(app.state.platform)
    try:
        row_turn = store.create(app.state.platform.engine, harness="claude-code", folder=str(work))
        live_turn = svc._live(row_turn)
        live_turn.log.append(make("notice", text="working"))
        live_turn.turn = S.HostedTurn("t-active", row_turn.id)
        live_turn.last_active = live_turn.last_heard = 0.0

        row_ask = store.create(app.state.platform.engine, harness="claude-code", folder=str(work))
        live_ask = svc._live(row_ask)
        live_ask.log.append(make("notice", text="waiting"))
        live_ask.asks["a1"] = S.Ask("a1", "approval", "Write")
        live_ask.last_active = live_ask.last_heard = 0.0

        row_idle = store.create(app.state.platform.engine, harness="claude-code", folder=str(work))
        live_idle = svc._live(row_idle)
        live_idle.log.append(make("notice", text="stale"))
        live_idle.last_active = live_idle.last_heard = 0.0

        await svc.reap_once(now=S.IDLE_S + 10)
        assert row_turn.id in svc.live, "active turn must not be evicted"
        assert row_ask.id in svc.live, "session with pending ask must not be evicted"
        assert row_idle.id not in svc.live, "inactive idle session must be evicted"
        assert _log_threads(row_idle.id) == []
    finally:
        await stop_all(app)
