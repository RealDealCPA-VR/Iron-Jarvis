"""Cycle 5 Track 5C (`doer-c5-devices`) — DB, Terminals, Backup Restore & Bridge tests.

Covers all 5 Cycle 5 verified findings (NEVER imports extensions/chrome/node_modules):
1. C5-C1 (P0): SQLite `_EventWriteBatcher` in `core/db.py`:
   (a) Eliminates the AB-BA deadlock (~152 s DB freeze) between a transaction
       holding SQLite's write lock (e.g. `prune_events`, write-then-`eventrecord`
       queries) and a concurrent background timer flush (`_on_timer`) holding
       `_flush_lock`; `_on_timer` uses single-attempt flush (`max_attempts=1`),
       re-queues on `OperationalError`, and re-arms the flush timer.
   (b) Eliminates silent audit-event loss when buffered events are flushed inline
       onto an uncommitted external `conn` that subsequently rolls back (both
       full transaction rollbacks in `Session`/`engine.begin()` and nested
       savepoint rollbacks via `begin_nested()`), while discarding saved copies
       on commit and preserving Engine garbage collection.
2. C5-C2 (P1): `extensions/chrome/src/bridge/{dispatch,socket}.ts` scopes
   `Dispatcher.inFlight` by monotonic socket generation and suppresses `onResult`
   (glow/UI feedback) for stale sockets (runtime pinned in
   `dashboard/__tests__/c5-addon-bridge.test.ts`).
3. C5-C3 (P1): `terminals/backend.py:PosixPtyBackend` adds lock-guarded
   idempotent `_close_fd()` and invokes it unconditionally in `kill()` (even
   when `_pid is None` and regardless of `_reader_thread`) and in `_read_loop()`
   `finally` on EOF/stop, preventing permanent master PTY FD leaks.
4. C5-C4 (P1): `maintenance.py:restore_backup_live` moves live `-wal`/`-shm`
   sidecars into `staging` (instead of unlinking) before `os.replace(db_src,
   home / "ironjarvis.db")` and restores them on `BaseException`, preserving
   uncheckpointed live WAL writes on `PermissionError` / aborted restores.
5. C5-C5 (P2): `extensions/chrome/src/sidepanel/{sidepanel,recording}.ts` resets
   dictation (`resetVoice()` + plain notice) and clears `recording.saving` (with
   retryable notice) on disconnect or `active === false`, and tears down the mic
   when `post(...)` returns `false` in `proc.onaudioprocess` (runtime pinned in
   `dashboard/__tests__/c5-addon-bridge.test.ts`).
"""

from __future__ import annotations

import errno
import gc
import os
import sqlite3
import sys
import tarfile
import threading
import time
import weakref
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete as sa_delete
from sqlalchemy import text
from sqlmodel import select

import iron_jarvis.core.db as db_mod
import iron_jarvis.maintenance as maintenance_mod
import iron_jarvis.terminals.backend as backend_mod
from iron_jarvis.core.db import (
    _EVENT_BATCHER_ATTR,
    _INLINE_TX_STATE,
    flush_events,
    init_db,
    make_engine,
    persist_event,
    prune_events,
    row_values,
    session_scope,
    shutdown_event_batcher,
)
from iron_jarvis.core.events import Event
from iron_jarvis.core.models import EventRecord, Session as IJSession, SessionStatus, UndoJournal
from iron_jarvis.daemon import app as app_mod
from iron_jarvis.daemon.app import create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
ADDON_DIR = REPO_ROOT / "extensions" / "chrome"

_POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="real fork/pty test runs on Linux/macOS",
)

pytestmark = [pytest.mark.timeout(120)]


def _read_lf(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _wait_until(predicate, *, timeout_s: float = 3.0, step_s: float = 0.01) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step_s)
    return bool(predicate())


# =========================================================================== #
# 1. C5-C1 (P0): SQLite _EventWriteBatcher AB-BA deadlock & rollback loss
# =========================================================================== #


def test_c5_c1_no_ab_ba_deadlock_between_write_tx_and_timer_flush(tmp_path, monkeypatch):
    """Real threaded SQLite reproducer for the AB-BA deadlock:
    Thread A holds SQLite's write lock (Lock A) while Thread B (`_on_timer`)
    holds `_flush_lock` (Lock B) waiting on Lock A. Thread A then touches
    `eventrecord` and MUST complete immediately without deadlocking on Lock B."""
    engine = make_engine(tmp_path / "deadlock.db", busy_timeout_ms=600)
    init_db(engine)
    try:
        # Ensure batcher exists with a fast timer interval for this test
        ev_seed = Event(type="session.created", payload={"k": "seed"}, session_id="s0")
        persist_event(engine, ev_seed)
        flush_events(engine)

        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 0.02

        timer_entered_write = threading.Event()
        timer_errors: list[BaseException] = []
        real_write = db_mod._write_event_rows

        def _spy_write(eng, batch, *, conn=None, max_attempts=5):
            if conn is None and threading.current_thread().name == "ij-event-batch-flush":
                timer_entered_write.set()
            try:
                return real_write(eng, batch, conn=conn, max_attempts=max_attempts)
            except BaseException as exc:
                if threading.current_thread().name == "ij-event-batch-flush":
                    timer_errors.append(exc)
                raise

        monkeypatch.setattr(db_mod, "_write_event_rows", _spy_write)

        ev_bg = Event(type="tool.executed", payload={"who": "bg"}, session_id="s-bg")
        ev_inline = Event(type="tool.executed", payload={"who": "inline"}, session_id="s-in")

        with session_scope(engine) as db:
            # Thread A acquires SQLite's write lock (Lock A)
            db.add(IJSession(id="writer-a", task="hold-write-lock"))
            db.flush()

            # Background event arrives -> 20ms timer starts and blocks on Lock A inside SQLite
            persist_event(engine, ev_bg)
            assert timer_entered_write.wait(timeout=2.0), "timer thread never entered SQLite write"
            # Give the timer thread a brief moment to actually block inside SQLite's engine.begin()
            time.sleep(0.05)

            # Enqueue a second event while Thread B holds _flush_lock so inline flush also has work
            persist_event(engine, ev_inline)

            t0 = time.monotonic()
            # Thread A now queries and deletes on eventrecord while holding Lock A!
            cutoff = datetime.now(timezone.utc) - timedelta(days=365)
            db.execute(sa_delete(EventRecord).where(EventRecord.created_at < cutoff))
            seen_in_tx = [r.id for r in db.exec(select(EventRecord)).all()]
            db.commit()
            elapsed = time.monotonic() - t0

        # Old code deadlocked for > 4.5s (5x busy_timeout + backoff) and threw OperationalError!
        assert elapsed < 0.5, f"AB-BA deadlock detected: Thread A blocked for {elapsed:.3f}s"
        assert ev_inline.id in seen_in_tx

        # Once Thread A committed, Thread B immediately acquired Lock A and committed ev_bg cleanly
        assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)
        assert timer_errors == [], f"timer flush failed unexpectedly: {timer_errors}"

        with session_scope(engine) as db:
            all_ids = {r.id for r in db.exec(select(EventRecord)).all()}
        assert {ev_seed.id, ev_bg.id, ev_inline.id} <= all_ids
    finally:
        engine.dispose()


def test_c5_c1_prune_events_no_deadlock_with_concurrent_timer_flush(tmp_path, monkeypatch):
    """End-to-end `prune_events` (writes SecretRecord delete -> holds Lock A ->
    deletes EventRecord) completes immediately while `_on_timer` is concurrently
    waiting on SQLite's write lock."""
    from iron_jarvis.secrets.models import SecretRecord

    engine = make_engine(tmp_path / "prune_deadlock.db", busy_timeout_ms=600)
    init_db(engine)
    try:
        old_ts = datetime.now(timezone.utc) - timedelta(days=60)
        with session_scope(engine) as db:
            db.add(SecretRecord(name="__undo__bak_old", value_enc="not-a-real-secret-blob", nonce="00" * 12))
            db.add(
                UndoJournal(
                    action_id="undo_old_1",
                    session_id="s_old",
                    tool="secret_set",
                    kind="secret_restore",
                    pre_inline='{"backup": "__undo__bak_old"}',
                    created_at=old_ts,
                )
            )
            db.add(
                EventRecord(
                    id="ev_old_1",
                    type="tool.executed",
                    session_id="s_old",
                    payload_json="{}",
                    created_at=old_ts,
                )
            )
            db.commit()

        # Attach batcher with fast timer
        ev_live = Event(type="session.created", payload={"live": True}, session_id="s_live")
        ev_init = Event(type="session.created", payload={"init": True}, session_id="s_init")
        persist_event(engine, ev_init)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 0.02

        timer_entered = threading.Event()
        real_write = db_mod._write_event_rows

        def _spy_write(eng, batch, *, conn=None, max_attempts=5):
            if conn is None and threading.current_thread().name == "ij-event-batch-flush":
                timer_entered.set()
            return real_write(eng, batch, conn=conn, max_attempts=max_attempts)

        monkeypatch.setattr(db_mod, "_write_event_rows", _spy_write)

        # Trigger persist_event right after prune_events deletes SecretRecord (while holding Lock A)
        orig_drop = db_mod.search_index

        def _hook_search_index(eng):
            persist_event(eng, ev_live)
            assert timer_entered.wait(timeout=2.0), "timer thread never entered during prune_events"
            time.sleep(0.05)
            return orig_drop(eng)

        monkeypatch.setattr(db_mod, "search_index", _hook_search_index)

        t0 = time.monotonic()
        deleted = prune_events(engine, older_than_days=30, vacuum=False)
        elapsed = time.monotonic() - t0

        assert elapsed < 1.0, f"prune_events stalled for {elapsed:.3f}s"
        assert deleted >= 2  # ev_old_1 + undo_old_1
        assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)

        with session_scope(engine) as db:
            ids = {r.id for r in db.exec(select(EventRecord)).all()}
        assert "ev_old_1" not in ids
        assert ev_live.id in ids
    finally:
        engine.dispose()


def test_c5_c1_timer_flush_uses_single_attempt_requeues_and_rearms_on_sqlite_lock(tmp_path, monkeypatch):
    """When another process/connection holds SQLite's write lock longer than
    `busy_timeout_ms`, `_on_timer` must try ONCE (`max_attempts=1`, never 5x),
    re-queue the batch, and re-arm the timer so the events flush automatically
    once the lock clears."""
    db_file = tmp_path / "locked_timer.db"
    engine = make_engine(db_file, busy_timeout_ms=60)
    init_db(engine)
    raw = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        ev_init = Event(type="session.created", payload={}, session_id="init")
        persist_event(engine, ev_init)
        flush_events(engine)

        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 0.02

        timer_calls: list[int] = []
        first_failed = threading.Event()
        real_write = db_mod._write_event_rows

        def _spy_write(eng, batch, *, conn=None, max_attempts=5):
            if conn is None and threading.current_thread().name == "ij-event-batch-flush":
                timer_calls.append(max_attempts)
            try:
                return real_write(eng, batch, conn=conn, max_attempts=max_attempts)
            except Exception:
                if threading.current_thread().name == "ij-event-batch-flush":
                    first_failed.set()
                raise

        monkeypatch.setattr(db_mod, "_write_event_rows", _spy_write)

        # Hold SQLite's write lock externally
        raw.execute("BEGIN IMMEDIATE")

        ev_retry = Event(type="tool.executed", payload={"retry": 1}, session_id="s-retry")
        t0 = time.monotonic()
        persist_event(engine, ev_retry)
        assert first_failed.wait(timeout=2.0), "timer flush never attempted under lock"
        fail_elapsed = time.monotonic() - t0

        # Must be single attempt (no 5x backoff loop of 0.2+0.4+0.6+0.8s + 5*60ms!)
        assert timer_calls and timer_calls[0] == 1
        assert fail_elapsed < 0.8, f"timer flush retried instead of failing fast ({fail_elapsed:.3f}s)"

        # Give the except block a moment to re-queue and re-arm the timer
        assert _wait_until(lambda: len(batcher._pending) == 1 and batcher._timer is not None, timeout_s=1.0)

        # Release the external SQLite write lock -> re-armed timer MUST flush automatically!
        raw.execute("ROLLBACK")
        assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)

        with engine.connect() as conn:
            ids = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
        assert ev_retry.id in ids
    finally:
        try:
            raw.close()
        except Exception:
            pass
        engine.dispose()


def test_c5_c1_unrelated_rollback_and_savepoint_rollback_preserve_buffered_events(tmp_path):
    """Inline-flushed buffered events must survive an unrelated transaction
    rollback (`Session` or `engine.begin()`) AND a rolled-back nested savepoint
    inside a committed outer transaction, while committed transactions discard
    their saved copies and never pin the Engine against GC."""
    engine = make_engine(tmp_path / "rollback.db")
    init_db(engine)
    ref = weakref.ref(engine)
    try:
        # Attach batcher with long timer so inline flush onto conn is guaranteed
        ev0 = Event(type="session.created", payload={"n": 0}, session_id="s0")
        persist_event(engine, ev0)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 10.0

        # (1) Session rollback on exception preserves unrelated concurrent events
        ev1 = Event(type="tool.executed", payload={"n": 1}, session_id="unrelated-1")
        ev2 = Event(type="tool.executed", payload={"n": 2}, session_id="unrelated-2")
        persist_event(engine, ev1)
        persist_event(engine, ev2)

        with pytest.raises(RuntimeError, match="unrelated boom"):
            with session_scope(engine) as db:
                db.add(IJSession(id="failing-session", task="will-rollback"))
                db.flush()  # holds SQLite write lock -> in_tx == True
                in_tx_ids = {r.id for r in db.exec(select(EventRecord)).all()}
                # Same-tx visibility MUST still work
                assert {ev1.id, ev2.id} <= in_tx_ids
                raise RuntimeError("unrelated boom")

        # After rollback: failing-session is rolled back, but ev1/ev2 are re-queued!
        assert batcher.has_pending() is True
        assert batcher._timer is not None

        # Next query flushes them durably
        with session_scope(engine) as db:
            assert db.get(IJSession, "failing-session") is None
            survived = {r.id for r in db.exec(select(EventRecord)).all()}
        assert {ev0.id, ev1.id, ev2.id} <= survived
        assert not batcher.has_pending()

        # (2) Core engine.begin() rollback ALSO preserves events & re-arms timer
        batcher.flush_interval_s = 0.03
        # Pause timer temporarily by setting long interval just for inline trigger
        batcher.flush_interval_s = 10.0
        ev3 = Event(type="tool.executed", payload={"n": 3}, session_id="unrelated-3")
        persist_event(engine, ev3)
        with pytest.raises(ValueError, match="core fail"):
            with engine.begin() as conn:
                conn.execute(IJSession.__table__.insert(), [row_values(IJSession, id="core-fail")])
                rows = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
                assert ev3.id in rows
                raise ValueError("core fail")
        assert batcher.has_pending() is True
        assert flush_events(engine) == 1
        with engine.connect() as conn:
            survived_core = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
        assert ev3.id in survived_core

        # (3) Nested savepoint rollback inside a COMMITTED outer transaction preserves ev4
        ev4 = Event(type="tool.executed", payload={"n": 4}, session_id="unrelated-4")
        with session_scope(engine) as db:
            db.add(IJSession(id="outer-committed", task="keeps-outer"))
            db.flush()
            persist_event(engine, ev4)
            try:
                with db.begin_nested():
                    sp_ids = {r.id for r in db.exec(select(EventRecord)).all()}
                    assert ev4.id in sp_ids
                    raise RuntimeError("inner savepoint fails")
            except RuntimeError:
                pass
            db.commit()

        assert batcher.has_pending() is True
        with session_scope(engine) as db:
            assert db.get(IJSession, "outer-committed") is not None
            after_sp = {r.id for r in db.exec(select(EventRecord)).all()}
        assert ev4.id in after_sp

        # (4) Committed transaction discards saved copy cleanly (nothing re-enqueued)
        ev5 = Event(type="tool.executed", payload={"n": 5}, session_id="commit-ok")
        persist_event(engine, ev5)
        with session_scope(engine) as db:
            conn = db.connection()
            db.add(IJSession(id="commit-ok-session", task="ok"))
            db.flush()
            db.exec(select(EventRecord)).all()
            assert conn in _INLINE_TX_STATE
            db.commit()
            assert conn not in _INLINE_TX_STATE
        assert not batcher.has_pending()
        with session_scope(engine) as db:
            ids_final = [r.id for r in db.exec(select(EventRecord)).all()]
        assert ids_final.count(ev5.id) == 1
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()

    # (5) Engine GC: verify in a helper frame (no lingering local Session/Conn refs)
    # that none of the commit/rollback/savepoint listeners pin Engine against GC.
    del batcher
    del engine
    del conn

    def _make_and_exercise_gc() -> weakref.ref:
        eng = make_engine(tmp_path / "rollback_gc.db")
        init_db(eng)
        wref = weakref.ref(eng)
        persist_event(eng, Event(type="session.created", payload={"gc": 1}, session_id="gc"))
        with pytest.raises(RuntimeError):
            with session_scope(eng) as sdb:
                sdb.add(IJSession(id="gc-fail", task="rb"))
                sdb.flush()
                sdb.exec(select(EventRecord)).all()
                raise RuntimeError("rb")
        with session_scope(eng) as sdb:
            sdb.add(IJSession(id="gc-ok", task="ok"))
            sdb.flush()
            sdb.exec(select(EventRecord)).all()
            sdb.commit()
        shutdown_event_batcher(eng)
        eng.dispose()
        return wref

    gc_ref = _make_and_exercise_gc()
    gc.collect()
    gc.collect()
    assert gc_ref() is None, "event batcher transaction listeners pinned SQLAlchemy Engine against GC"


def test_c5_c1_invalidated_connection_does_not_crash_and_preserves_inline_events(tmp_path):
    """Invalidating a Connection mid-transaction after an inline flush must NOT
    crash `rollback()`/`close()` with `PendingRollbackError`, and must preserve
    the inline-flushed events on both `connect()+invalidate()+rollback()` AND
    `begin()+invalidate()` paths."""
    from sqlalchemy.exc import PendingRollbackError

    engine = make_engine(tmp_path / "invalidated.db")
    init_db(engine)
    try:
        ev0 = Event(type="session.created", payload={"k": 0}, session_id="s0")
        persist_event(engine, ev0)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 10.0

        # (a) engine.connect() -> write -> inline flush -> invalidate() -> rollback()
        ev1 = Event(type="tool.executed", payload={"k": 1}, session_id="inv-a")
        persist_event(engine, ev1)
        with engine.connect() as conn:
            conn.execute(IJSession.__table__.insert(), [row_values(IJSession, id="s-inv-a")])
            seen = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
            assert ev1.id in seen
            conn.invalidate()
            # Must NOT raise PendingRollbackError (previously caused by touching conn.info)
            conn.rollback()
        assert batcher.has_pending() is True
        # No double-requeue: exactly one pending copy of ev1
        assert [r["id"] for r in batcher._pending].count(ev1.id) == 1
        flush_events(engine)

        # (b) engine.begin() -> write -> inline flush -> invalidate() -> PendingRollbackError on exit
        ev2 = Event(type="tool.executed", payload={"k": 2}, session_id="inv-b")
        persist_event(engine, ev2)
        with pytest.raises(PendingRollbackError):
            with engine.begin() as conn:
                conn.execute(IJSession.__table__.insert(), [row_values(IJSession, id="s-inv-b")])
                seen2 = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
                assert ev2.id in seen2
                conn.invalidate()
        assert batcher.has_pending() is True
        assert [r["id"] for r in batcher._pending].count(ev2.id) == 1
        flush_events(engine)

        with engine.connect() as conn:
            ids = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
        assert {ev0.id, ev1.id, ev2.id} <= ids
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()


def test_c5_c1_nested_core_savepoint_outer_rollback_preserves_both_levels(tmp_path):
    """Rolling back an outer Core savepoint (`sp1.rollback()`, skipping `sp2`)
    while the enclosing transaction commits must re-enqueue inline-flushed
    events from BOTH `sp1` and nested `sp2` (never leaving `sp1` misaligned)."""
    engine = make_engine(tmp_path / "nested_sp.db")
    init_db(engine)
    try:
        ev0 = Event(type="session.created", payload={"k": 0}, session_id="sp0")
        persist_event(engine, ev0)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 10.0

        ev1 = Event(type="tool.executed", payload={"sp": 1}, session_id="sp1")
        ev2 = Event(type="tool.executed", payload={"sp": 2}, session_id="sp2")
        ev_outer = Event(type="tool.executed", payload={"sp": 0}, session_id="sp-outer")

        with engine.begin() as conn:
            conn.execute(IJSession.__table__.insert(), [row_values(IJSession, id="outer-row")])
            persist_event(engine, ev_outer)
            assert ev_outer.id in {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}

            sp1 = conn.begin_nested()
            persist_event(engine, ev1)
            assert ev1.id in {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}

            _sp2 = conn.begin_nested()
            persist_event(engine, ev2)
            assert ev2.id in {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}

            # Roll back outer sp1 directly (skipping _sp2.rollback()!)
            sp1.rollback()
            # Outer transaction commits cleanly

        assert batcher.has_pending() is True
        pending_ids = {r["id"] for r in batcher._pending}
        assert {ev1.id, ev2.id} <= pending_ids
        assert ev_outer.id not in pending_ids

        with engine.connect() as conn:
            ids = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
            outer_present = conn.execute(text("SELECT id FROM session WHERE id = 'outer-row'")).first()
        assert outer_present is not None
        assert {ev0.id, ev_outer.id, ev1.id, ev2.id} <= ids
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()


def test_c5_c1_shutdown_race_with_inflight_flush_failure_and_post_shutdown_rollback(tmp_path, monkeypatch):
    """(a) If `shutdown()` sets `_closed = True` and waits on `_flush_lock`
    while an in-flight flush hits `OperationalError`, the failed batch MUST be
    restored to `_pending` so `shutdown()` drains it durably.
    (b) If an uncommitted inline tx rolls back AFTER `shutdown_event_batcher()`,
    its events are flushed directly while the engine is still open."""
    from sqlalchemy.exc import OperationalError

    engine = make_engine(tmp_path / "shutdown_race.db")
    init_db(engine)
    try:
        ev_seed = Event(type="session.created", payload={"k": "seed"}, session_id="sr0")
        persist_event(engine, ev_seed)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 10.0

        # --- (a) In-flight flush fails AFTER shutdown() sets _closed = True ---
        ev_c = Event(type="tool.executed", payload={"k": "race"}, session_id="sr-c")
        persist_event(engine, ev_c)

        entered_write = threading.Event()
        release_fail = threading.Event()
        real_write = db_mod._write_event_rows
        failed_once = {"done": False}

        def _fail_first_external(eng, batch, *, conn=None, max_attempts=5):
            if conn is None and not failed_once["done"]:
                failed_once["done"] = True
                entered_write.set()
                assert release_fail.wait(timeout=3.0)
                raise OperationalError("INSERT", {}, Exception("database is locked"))
            return real_write(eng, batch, conn=conn, max_attempts=max_attempts)

        monkeypatch.setattr(db_mod, "_write_event_rows", _fail_first_external)

        bg_thread = threading.Thread(
            target=lambda: batcher.flush(raise_on_error=False, max_attempts=1),
            daemon=True,
        )
        bg_thread.start()
        assert entered_write.wait(timeout=2.0), "in-flight flush never entered _write_event_rows"

        # Start shutdown() on another thread while bg_thread holds _flush_lock
        shut_done = threading.Event()
        shut_count: list[int] = []

        def _do_shutdown():
            shut_count.append(batcher.shutdown())
            shut_done.set()

        shut_thread = threading.Thread(target=_do_shutdown, daemon=True)
        shut_thread.start()
        # Wait until shutdown() has set _closed = True and is blocked on _flush_lock
        assert _wait_until(lambda: batcher._closed is True, timeout_s=2.0)
        time.sleep(0.03)

        # Now let bg_thread fail with OperationalError -> must re-queue ev_c for shutdown()!
        release_fail.set()
        bg_thread.join(timeout=3.0)
        assert shut_done.wait(timeout=3.0), "shutdown() did not complete"
        assert shut_count == [1], f"shutdown() should have drained ev_c, got {shut_count}"

        with engine.connect() as conn:
            ids_a = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
        assert ev_c.id in ids_a

        # --- (b) Inline rollback AFTER shutdown_event_batcher() still persists ev_d ---
        monkeypatch.undo()
        engine2 = make_engine(tmp_path / "post_shutdown_rb.db")
        init_db(engine2)
        try:
            ev_s2 = Event(type="session.created", payload={}, session_id="ps0")
            persist_event(engine2, ev_s2)
            flush_events(engine2)
            b2 = getattr(engine2, _EVENT_BATCHER_ATTR)
            b2.flush_interval_s = 10.0

            ev_d = Event(type="tool.executed", payload={"k": "post-shut"}, session_id="ps-d")
            persist_event(engine2, ev_d)
            with engine2.connect() as conn:
                conn.execute(IJSession.__table__.insert(), [row_values(IJSession, id="ps-tx")])
                assert ev_d.id in {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
                # Shutdown batcher BEFORE this uncommitted transaction rolls back!
                shutdown_event_batcher(engine2)
                t0 = time.monotonic()
                conn.rollback()
                assert time.monotonic() - t0 < 1.0, "post-shutdown rollback must not self-deadlock on SQLite lock"

            assert _wait_until(lambda: not b2.has_pending(), timeout_s=2.0)
            with engine2.connect() as conn:
                ids_b = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
            assert ev_d.id in ids_b
        finally:
            engine2.dispose()
    finally:
        engine.dispose()


# =========================================================================== #
# 2. C5-C3 (P1): PosixPtyBackend permanent master PTY FD leak
# =========================================================================== #


def _is_fd_closed(fd: int) -> bool:
    try:
        os.fstat(fd)
        return False
    except OSError as exc:
        return exc.errno == errno.EBADF


def test_c5_c3_posix_pty_closes_master_fd_in_read_loop_and_kill_all_modes(monkeypatch):
    """Cross-platform proof using real `os.pipe()` FDs + stand-ins for POSIX
    `pty.fork`/`waitpid`/`kill`/`killpg`:
      (a) Pushing mode (`_read_loop`): EOF closes master FD in `finally`.
      (b) Natural exit (`is_alive()` sets `_pid = None`), then `kill()`:
          `kill()` MUST still close master FD unconditionally.
      (c) Polled mode (`_reader_thread is None`) live `kill()` when `_reap()`
          succeeds: `kill()` MUST still close master FD unconditionally.
      (d) Concurrent `_close_fd()` across 8 threads closes the FD at most once."""
    import select as select_mod
    import signal as signal_mod

    # Ensure POSIX constants exist on Windows for the stand-in test
    monkeypatch.setattr(os, "WNOHANG", 1, raising=False)
    monkeypatch.setattr(os, "WIFEXITED", lambda st: True, raising=False)
    monkeypatch.setattr(os, "WEXITSTATUS", lambda st: st >> 8, raising=False)
    monkeypatch.setattr(os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: None, raising=False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: None, raising=False)
    monkeypatch.setattr(signal_mod, "SIGKILL", 9, raising=False)

    # --- (a) Reader thread (_read_loop) closes master FD on EOF ---
    r_a, w_a = os.pipe()
    received: list[bytes] = []
    eof_seen = threading.Event()
    b_a = backend_mod.PosixPtyBackend()
    b_a.set_output_handler(received.append, eof_seen.set)
    b_a._pid = 1001
    b_a._fd = r_a
    # On Windows, select.select doesn't accept pipe FDs; drive _read_loop with ready stub
    monkeypatch.setattr(select_mod, "select", lambda r, w, x, t=None: (list(r), [], []))
    os.write(w_a, b"hello-pty")
    os.close(w_a)  # EOF on master pipe

    t_reader = threading.Thread(target=b_a._read_loop, daemon=True)
    b_a._reader_thread = t_reader
    t_reader.start()
    assert eof_seen.wait(timeout=2.0), "_read_loop never signaled EOF"
    t_reader.join(timeout=2.0)

    assert b"".join(received) == b"hello-pty"
    assert b_a._fd is None
    assert b_a._closed is True
    assert _is_fd_closed(r_a), "master FD leaked after _read_loop EOF!"
    # Subsequent kill() & write() are idempotent and never raise
    b_a._pid = None
    b_a.kill()
    b_a.write("ignored")

    # --- (b) Natural exit reaped by is_alive() -> _pid becomes None -> kill() closes FD ---
    r_b, w_b = os.pipe()
    try:
        b_b = backend_mod.PosixPtyBackend()
        b_b._pid = 2002
        b_b._fd = r_b
        monkeypatch.setattr(os, "waitpid", lambda pid, flags: (pid, 0))

        assert b_b.is_alive() is False
        assert b_b._pid is None
        assert b_b._fd == r_b  # still readable until caller drains/kills

        b_b.kill()
        assert b_b._fd is None
        assert b_b._closed is True
        assert _is_fd_closed(r_b), "master FD leaked when kill() ran after is_alive() cleared _pid!"
        b_b.kill()  # second kill() is idempotent
    finally:
        try:
            os.close(w_b)
        except OSError:
            pass
        if not _is_fd_closed(r_b):
            os.close(r_b)

    # --- (c) Polled mode (_reader_thread is None): live kill() + fast _reap closes FD ---
    r_c, w_c = os.pipe()
    try:
        b_c = backend_mod.PosixPtyBackend()
        b_c._pid = 3003
        b_c._fd = r_c
        assert b_c._reader_thread is None
        monkeypatch.setattr(os, "waitpid", lambda pid, flags: (pid, 0))

        b_c.kill()
        assert b_c._pid is None
        assert b_c._fd is None
        assert b_c._closed is True
        assert _is_fd_closed(r_c), "master FD leaked in polled mode when kill() reaped child!"
    finally:
        try:
            os.close(w_c)
        except OSError:
            pass
        if not _is_fd_closed(r_c):
            os.close(r_c)

    # --- (d) Concurrent _close_fd() closes the underlying FD AT MOST ONCE ---
    r_d, w_d = os.pipe()
    closed_calls: list[int] = []
    real_close = os.close

    def _counting_close(fd: int) -> None:
        if fd == r_d:
            closed_calls.append(fd)
        real_close(fd)

    monkeypatch.setattr(os, "close", _counting_close)
    try:
        b_d = backend_mod.PosixPtyBackend()
        b_d._fd = r_d
        barrier = threading.Barrier(8)
        threads = [
            threading.Thread(target=lambda: (barrier.wait(), b_d._close_fd()))
            for _ in range(8)
        ]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5.0)
        assert closed_calls == [r_d], f"expected exactly 1 os.close(r_d), got {closed_calls}"
        assert b_d._fd is None and b_d._closed is True
    finally:
        monkeypatch.undo()
        try:
            real_close(w_d)
        except OSError:
            pass
        if not _is_fd_closed(r_d):
            real_close(r_d)


@_POSIX_ONLY
def test_c5_c3_posix_real_pty_natural_exit_closes_master_fd():
    """On Linux/macOS, a real shell exiting normally closes its master PTY FD."""
    eof = threading.Event()
    b = backend_mod.PosixPtyBackend()
    b.set_output_handler(lambda _chunk: None, eof.set)
    b.start([sys.executable, "-c", "print('done')"], cwd="", env=None, cols=80, rows=24)
    master_fd = b._fd
    assert master_fd is not None
    assert eof.wait(timeout=10.0)
    assert _wait_until(lambda: not b.is_alive(), timeout_s=5.0)
    assert b._fd is None
    assert _is_fd_closed(master_fd), "real POSIX master PTY FD leaked after natural shell exit"
    b.kill()


# =========================================================================== #
# 3. C5-C4 (P1): restore_backup_live preserves live -wal/-shm on failure
# =========================================================================== #


def _make_backup_archive(tmp_path: Path, *, db_bytes: bytes, config_text: str, name: str = "bak.tar.gz") -> Path:
    src = tmp_path / f"src_{name}" / ".ironjarvis"
    src.mkdir(parents=True, exist_ok=True)
    (src / "ironjarvis.db").write_bytes(db_bytes)
    (src / "config.toml").write_text(config_text, encoding="utf-8")
    archive = tmp_path / name
    with tarfile.open(archive, "w:gz") as tar:
        for p in src.rglob("*"):
            if p.is_file():
                tar.add(p, arcname=str(p.relative_to(src.parent)))
    return archive


def test_c5_c4_restore_backup_live_preserves_wal_and_shm_on_db_replace_permission_error(tmp_path, monkeypatch):
    """If `os.replace(db_src, home / 'ironjarvis.db')` raises `PermissionError`,
    live `-wal` and `-shm` sidecars MUST be restored intact — including real
    uncheckpointed SQLite WAL transactions!"""
    home = tmp_path / ".ironjarvis"
    home.mkdir()
    live_db = home / "ironjarvis.db"
    (home / "config.toml").write_text("live = true\n", encoding="utf-8")

    # Build a real WAL-mode SQLite DB with an uncheckpointed write living ONLY in -wal
    con = sqlite3.connect(str(live_db))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
    con.execute("INSERT INTO notes VALUES (1, 'baseline')")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    # Snapshot the baseline DB bytes BEFORE the uncheckpointed live write
    baseline_bytes = live_db.read_bytes()

    # Keep a read snapshot open while writing so SQLite cannot auto-checkpoint on close
    reader = sqlite3.connect(str(live_db))
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM notes").fetchone()

    con.execute("INSERT INTO notes VALUES (2, 'uncheckpointed-live-wal-tx')")
    con.commit()
    wal_path = home / "ironjarvis.db-wal"
    shm_path = home / "ironjarvis.db-shm"
    assert wal_path.exists() and wal_path.stat().st_size > 0
    assert shm_path.exists()
    orig_wal = wal_path.read_bytes()
    orig_shm = shm_path.read_bytes()

    # Release connections without checkpointing so -wal holds row 2 (simulate daemon/OS lock via os.replace)
    # Copy out the exact db + wal + shm files into a clean home so closing sqlite doesn't checkpoint them
    frozen_home = tmp_path / "frozen_home"
    frozen_home.mkdir()
    (frozen_home / "ironjarvis.db").write_bytes(live_db.read_bytes())
    (frozen_home / "ironjarvis.db-wal").write_bytes(orig_wal)
    (frozen_home / "ironjarvis.db-shm").write_bytes(orig_shm)
    (frozen_home / "config.toml").write_text("live = true\n", encoding="utf-8")
    reader.close()
    con.close()

    archive = _make_backup_archive(tmp_path, db_bytes=baseline_bytes, config_text="restored = true\n")

    # (1) Inject PermissionError ONLY on replacing ironjarvis.db (after -wal and -shm moved into staging!)
    real_replace = os.replace
    target_db = frozen_home / "ironjarvis.db"

    def _deny_db_replace(src, dst):
        if Path(dst) == target_db:
            raise PermissionError(32, "The process cannot access the file", str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _deny_db_replace)
    with pytest.raises(PermissionError):
        maintenance_mod.restore_backup_live(frozen_home, archive)
    monkeypatch.undo()

    # -wal and -shm MUST have been restored with exact original bytes, config untouched, no staging left
    assert (frozen_home / "ironjarvis.db-wal").read_bytes() == orig_wal
    assert (frozen_home / "ironjarvis.db-shm").read_bytes() == orig_shm
    assert (frozen_home / "config.toml").read_text(encoding="utf-8") == "live = true\n"
    assert not list(frozen_home.glob(".restore-*"))

    # Proves the uncheckpointed live WAL transaction genuinely survived!
    verify_con = sqlite3.connect(str(target_db))
    try:
        rows = verify_con.execute("SELECT id, body FROM notes ORDER BY id").fetchall()
    finally:
        verify_con.close()
    assert rows == [(1, "baseline"), (2, "uncheckpointed-live-wal-tx")]


def test_c5_c4_restore_backup_live_restores_wal_if_shm_move_fails_and_succeeds_cleanly(tmp_path, monkeypatch):
    """If moving `-shm` raises `PermissionError` after `-wal` already moved to
    staging, `-wal` is restored too; and when no error occurs, old sidecars are
    discarded with staging after `os.replace` succeeds."""
    home = tmp_path / ".ironjarvis"
    home.mkdir()
    (home / "ironjarvis.db").write_bytes(b"live-db-bytes")
    (home / "ironjarvis.db-wal").write_bytes(b"live-wal-bytes")
    (home / "ironjarvis.db-shm").write_bytes(b"live-shm-bytes")
    (home / "config.toml").write_text("live = 1\n", encoding="utf-8")

    archive = _make_backup_archive(tmp_path, db_bytes=b"backup-db-bytes", config_text="restored = 1\n")

    real_replace = os.replace
    live_shm = home / "ironjarvis.db-shm"

    def _deny_shm_move(src, dst):
        if Path(src) == live_shm:
            raise PermissionError(32, "held", str(src))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", _deny_shm_move)
    with pytest.raises(PermissionError):
        maintenance_mod.restore_backup_live(home, archive)
    monkeypatch.undo()

    assert (home / "ironjarvis.db").read_bytes() == b"live-db-bytes"
    assert (home / "ironjarvis.db-wal").read_bytes() == b"live-wal-bytes"
    assert (home / "ironjarvis.db-shm").read_bytes() == b"live-shm-bytes"
    assert not list(home.glob(".restore-*"))

    # Now succeed cleanly -> DB replaced, old sidecars discarded, staging cleaned up
    moved = maintenance_mod.restore_backup_live(home, archive)
    assert moved == 2
    assert (home / "ironjarvis.db").read_bytes() == b"backup-db-bytes"
    assert not (home / "ironjarvis.db-wal").exists()
    assert not (home / "ironjarvis.db-shm").exists()
    assert (home / "config.toml").read_text(encoding="utf-8") == "restored = 1\n"
    assert not list(home.glob(".restore-*"))


def test_c5_c4_maintenance_restore_409_preserves_live_wal_sidecars(tmp_path, monkeypatch):
    """End-to-end `POST /maintenance/restore` returning 409 on a held DB must
    leave live data and any live `-wal`/`-shm` sidecars intact."""
    monkeypatch.setattr(app_mod, "_graceful_stop", lambda: None)
    app = create_app(str(tmp_path))
    with TestClient(app) as client:
        assert client.post("/diagnostics/repair", json={"action": "backup_now"}).json()["ok"] is True
        name = client.get("/maintenance/backups").json()["backups"][0]["name"]

        # Write a live completed row AFTER the backup so we prove it survives an aborted restore
        engine = app.state.d.platform.engine
        with session_scope(engine) as db:
            db.add(IJSession(id="live-after-backup", task="must-survive-409", status=SessionStatus.COMPLETED))
            db.commit()

        home = Path(engine.url.database).parent
        target_db = home / "ironjarvis.db"
        wal = home / "ironjarvis.db-wal"
        real_replace = os.replace
        real_restore = maintenance_mod.restore_backup_live
        wal_snapshots: list[tuple[bool, bool]] = []

        def _deny_db(src, dst):
            if Path(dst) == target_db:
                raise PermissionError(32, "held", str(dst))
            return real_replace(src, dst)

        def _spy_restore(h, arch):
            # Ensure a live -wal exists right before the real restore_backup_live runs
            if not wal.exists():
                wal.write_bytes(b"live-uncheckpointed-wal-sentinel")
            before_bytes = wal.read_bytes()
            try:
                return real_restore(h, arch)
            finally:
                after_ok = wal.exists() and wal.read_bytes() == before_bytes
                wal_snapshots.append((True, after_ok))

        monkeypatch.setattr(os, "replace", _deny_db)
        monkeypatch.setattr(maintenance_mod, "restore_backup_live", _spy_restore)
        from iron_jarvis.daemon.routes import settings as settings_routes

        monkeypatch.setattr(settings_routes, "_RESTORE_RETRY_S", 0.0)
        resp = client.post("/maintenance/restore", json={"name": name})
        monkeypatch.undo()

        assert resp.status_code == 409
        assert "Nothing was restored" in resp.json()["detail"]
        assert wal_snapshots and all(after for _, after in wal_snapshots), (
            f"live -wal sidecar was lost during aborted restore retries: {wal_snapshots}"
        )
        # Live post-backup row is still intact in the DB
        with session_scope(engine) as db:
            assert db.get(IJSession, "live-after-backup") is not None


# =========================================================================== #
# 4 & 5. C5-C2 & C5-C5 source contracts (runtime pinned in Vitest c5-addon-bridge)
# =========================================================================== #


def test_c5_c2_and_c5_c5_chrome_addon_source_contracts():
    dispatch_src = _read_lf(ADDON_DIR / "src" / "bridge" / "dispatch.ts")
    socket_src = _read_lf(ADDON_DIR / "src" / "bridge" / "socket.ts")
    panel_src = _read_lf(ADDON_DIR / "src" / "sidepanel" / "sidepanel.ts")
    rec_src = _read_lf(ADDON_DIR / "src" / "sidepanel" / "recording.ts")
    vitest_c5 = _read_lf(REPO_ROOT / "dashboard" / "__tests__" / "c5-addon-bridge.test.ts")

    # C5-C2: connection-scoped inFlight key + isCurrent guard on onResult
    assert "export interface DispatchOptions" in dispatch_src
    assert "isCurrent?: () => boolean;" in dispatch_src
    assert "private socketGen = 0;" in socket_src
    assert "isCurrent: () => ws === this.ws" in socket_src

    # C5-C5: paintStatus resets voiceState & recording.saving on disconnect/inactive + onaudioprocess !sent + voiceGen/saveGen
    assert "recording?.onConnectionLost(inactive);" in panel_src
    assert 'if (!sent && gen === voiceGen && voiceState === "listening")' in panel_src
    assert "let voiceGen = 0;" in panel_src
    assert "onConnectionLost(inactive = false): boolean" in rec_src
    assert "private saveGen = 0;" in rec_src
    # No spaced em-dash in RecordingPanel.onConnectionLost user-visible strings
    on_lost = rec_src[rec_src.index("onConnectionLost(") : rec_src.index("private paintRows(")]
    assert " \u2014 " not in on_lost

    assert "C5-C2" in vitest_c5 and "C5-C5" in vitest_c5
