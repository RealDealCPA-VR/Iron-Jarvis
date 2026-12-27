"""Cycle 6 Track 6C (`doer-c6-devices`) — DB, PTY, Desktop & Phone Door hardening pins.

Covers all Python & Desktop Electron Cycle 6 verified findings (runtime pins
for Chrome add-on C6-C4 and C6-C9 live in `dashboard/__tests__/c6-addon-bridge.test.ts`):

1. C6-C1 (P0): `POST /diagnostics/repair {"action": "db_vacuum"}` in
   `daemon/routes/settings.py` restores `dbapi.isolation_level = old_iso`
   inside an inner `try/finally:` and calls `raw.invalidate()` on restoration
   failure or error on file-backed pools, preventing pooled SQLite connections
   from sticking in permanent autocommit and silently committing rolled-back
   transactions.
2. C6-C2 (P1): `terminals/backend.py:PosixPtyBackend` synchronizes master PTY
   FD lifetime via an in-use refcount/condition under `_fd_lock` plus a
   self-pipe wakeup for `_read_loop`, so `_close_fd()` waits for
   `_reader_thread` to exit and all in-flight `write`/`resize`/`read_nonblocking`
   calls to finish before closing the FD (never touching an unrelated recycled FD).
3. C6-C3 (P1): `core/db.py:_EventWriteBatcher` acquires SQLite's write lock
   (`BEGIN IMMEDIATE`) with a short bounded `PRAGMA busy_timeout` (restored in
   `finally`) BEFORE popping `self._pending` on external flushes (`conn is None`),
   preserving in-transaction read-after-write consistency across >50ms write
   transactions and eliminating the 30s `_flush_lock` stall.
4. C6-C5 (P1): `desktop/main.js:waitForDaemon()` skips the fast-fail non-zero
   `exitCode` check while `_services.daemon?.manualRestart` is true so
   hung-daemon startup self-recovery never aborts with a false port-in-use error
   between the superseded child's `"exit"` and `"close"` events.
5. C6-C6 (P1): `phone/allowed.py` (`is_canonical_path`, `is_asset`,
   `page_allowed`) and `phone/door.py:PhoneDoor._page()` reject dot-segments
   (`"."`, `".."`), backslashes, double slashes, and percent-encoded traversals
   BEFORE allowlist checks and proxying so `GET /_next/../settings` and
   `GET /settings/.` cannot bypass `PHONE_PAGES` / `on_your_pc_page()`.
6. C6-C7 (P2): `desktop/main.js:applyPendingUpdate()` clears
   `_services.daemon.adopted = false` after stopping the daemon so
   `respawnStoppedServices()` respawns an adopted daemon if `quitAndInstall()`
   fails.
7. C6-C8 (P2): `phone/devices.py:PhoneDevices.sign_in_again()` clears and
   returns open socket closers, and `phone/door.py:PhoneDoor._pair()` invokes
   `D.close_all(closers)` so re-signing-in revokes existing open WebSockets
   immediately.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import select

import iron_jarvis.core.db as db_mod
import iron_jarvis.terminals.backend as backend_mod
from iron_jarvis.core.db import (
    _EVENT_BATCHER_ATTR,
    flush_events,
    init_db,
    make_engine,
    persist_event,
    session_scope,
    shutdown_event_batcher,
)
from iron_jarvis.core.events import Event
from iron_jarvis.core.models import EventRecord, Session as IJSession
from iron_jarvis.daemon.app import create_app
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone import devices as D
from iron_jarvis.phone import door as PD
from iron_jarvis.phone.door import PhoneDoor

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = REPO_ROOT / "desktop" / "main.js"

_POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="real fork/pty test runs on Linux/macOS",
)
requires_node = pytest.mark.skipif(
    shutil.which("node") is None,
    reason="node binary required to execute lifted desktop/main.js helpers",
)

pytestmark = [pytest.mark.timeout(120)]


def _main_src() -> str:
    return MAIN_JS.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift(start_marker: str, end_fn_marker: str) -> str:
    """Extract contiguous top-level JS function block(s) from desktop/main.js."""
    src = _main_src()
    start = src.index(start_marker)
    end_head = src.index(end_fn_marker, start)
    brace = src.index("{", end_head)
    depth = 0
    in_str: str | None = None
    in_line_comment = False
    in_block_comment = False
    i = brace
    n = len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
        elif in_block_comment:
            if ch == "*" and nxt == "/":
                in_block_comment = False
                i += 1
        elif in_str is not None:
            if ch == "\\":
                i += 1
            elif ch == in_str:
                in_str = None
        else:
            if ch == "/" and nxt == "/":
                in_line_comment = True
                i += 1
            elif ch == "/" and nxt == "*":
                in_block_comment = True
                i += 1
            elif ch in ("'", '"', "`"):
                in_str = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return src[start : i + 1]
        i += 1
    raise AssertionError(f"unclosed block starting at {start_marker!r}")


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
        timeout=30,
    )
    assert proc.returncode == 0, f"node failed ({proc.returncode}):\n{proc.stderr}\n{proc.stdout}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def _is_fd_closed(fd: int) -> bool:
    try:
        os.fstat(fd)
        return False
    except OSError as exc:
        return exc.errno == errno.EBADF


def _wait_until(predicate, *, timeout_s: float = 3.0, step_s: float = 0.01) -> bool:
    end = time.monotonic() + timeout_s
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(step_s)
    return bool(predicate())


# =========================================================================== #
# 1. C6-C1 (P0): POST /diagnostics/repair {"action": "db_vacuum"} pool safety
# =========================================================================== #


def test_c6_c1_failed_db_vacuum_restores_isolation_level_and_preserves_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exact C6-C1 reproducer: when VACUUM fails with sqlite3.OperationalError
    ('database is locked'), the pooled SQLite connection MUST restore
    `isolation_level` and MUST NOT stay in autocommit mode (so subsequent
    `session_scope` rollbacks truly roll back)."""
    install_word = "c6-diag-local-word"
    monkeypatch.setenv("IRONJARVIS_TOKEN", install_word)
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    engine = platform.engine
    db_file = Path(str(engine.url.database))
    assert db_file.is_file()

    # Use a short busy_timeout on a fresh file-backed engine bound to the app
    # so the external SQLite lock fails VACUUM deterministically in milliseconds.
    fast_engine = make_engine(db_file, busy_timeout_ms=60)
    init_db(fast_engine)
    orig_engine = platform.engine

    # Wrap raw_connection so we observe both dbapi.isolation_level restoration
    # AND raw.invalidate() on the real SQLAlchemy QueuePool fairy.
    real_raw_conn = fast_engine.raw_connection
    observed: dict[str, Any] = {"dbapi": None, "iso_before_invalidate": "UNSET", "invalidated": 0}

    class _SpyFairy:
        def __init__(self, inner: Any) -> None:
            self._inner = inner
            observed["dbapi"] = getattr(inner, "dbapi_connection", None) or inner.connection

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        def invalidate(self, *args: Any, **kwargs: Any) -> Any:
            # Capture isolation_level right before SQLAlchemy closes the DBAPI handle!
            observed["iso_before_invalidate"] = observed["dbapi"].isolation_level
            observed["invalidated"] += 1
            return self._inner.invalidate(*args, **kwargs)

        def close(self) -> Any:
            return self._inner.close()

    ext = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            # Hold the external SQLite write lock ONLY around the repair POST so
            # app lifespan startup/shutdown on orig_engine never block on it.
            platform.engine = fast_engine
            monkeypatch.setattr(fast_engine, "raw_connection", lambda: _SpyFairy(real_raw_conn()))
            ext.execute("BEGIN IMMEDIATE")
            try:
                resp = client.post(
                    "/diagnostics/repair",
                    json={"action": "db_vacuum"},
                    headers={"Authorization": f"Bearer {install_word}"},
                )
            finally:
                try:
                    ext.execute("ROLLBACK")
                except Exception:
                    pass
                monkeypatch.setattr(fast_engine, "raw_connection", real_raw_conn)
                platform.engine = orig_engine
        assert resp.status_code == 500, f"expected VACUUM error under external lock, got {resp.status_code}"

        # Both defenses MUST have executed: isolation_level restored AND connection invalidated.
        assert observed["dbapi"] is not None
        assert observed["iso_before_invalidate"] == "", (
            f"isolation_level was not restored before invalidate: {observed['iso_before_invalidate']!r}"
        )
        assert observed["invalidated"] == 1, "failed VACUUM should invalidate pooled connection"

        # Verify ACID rollback semantics on the pool after failed VACUUM!
        with session_scope(fast_engine) as db:
            db.add(IJSession(id="should-rollback-c6", task="rollback-check"))
            db.flush()
            db.rollback()

        with session_scope(fast_engine) as db:
            assert db.get(IJSession, "should-rollback-c6") is None, (
                "rolled-back row persisted! pooled SQLite connection stuck in autocommit"
            )

        # Happy-path db_vacuum succeeds and also preserves rollback semantics afterward.
        with TestClient(app) as client:
            platform.engine = fast_engine
            try:
                ok_resp = client.post(
                    "/diagnostics/repair",
                    json={"action": "db_vacuum"},
                    headers={"Authorization": f"Bearer {install_word}"},
                )
            finally:
                platform.engine = orig_engine
        assert ok_resp.status_code == 200
        assert ok_resp.json() == {"action": "db_vacuum", "ok": True, "result": "vacuumed"}

        with session_scope(fast_engine) as db:
            db.add(IJSession(id="should-rollback-after-ok", task="rollback-check"))
            db.flush()
            db.rollback()
        with session_scope(fast_engine) as db:
            assert db.get(IJSession, "should-rollback-after-ok") is None
    finally:
        try:
            ext.close()
        except Exception:
            pass
        platform.engine = orig_engine
        fast_engine.dispose()
        orig_engine.dispose()


def test_c6_c1_db_vacuum_invalidates_when_isolation_restore_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Even if VACUUM itself succeeds (or fails) and restoring `isolation_level`
    raises, `raw.invalidate()` MUST run before `raw.close()`."""
    install_word = "c6-diag-restore-word"
    monkeypatch.setenv("IRONJARVIS_TOKEN", install_word)
    app = create_app(str(tmp_path / "home2"))
    platform = app.state.platform
    events: list[str] = []

    class _FakeDbapi:
        def __init__(self) -> None:
            self._iso: Any = ""

        @property
        def isolation_level(self) -> Any:
            return self._iso

        @isolation_level.setter
        def isolation_level(self, val: Any) -> None:
            if val is None:
                self._iso = None
                return
            raise sqlite3.ProgrammingError("cannot restore isolation_level on closed handle")

        def execute(self, sql: str) -> None:
            events.append(f"exec:{sql}")
            raise sqlite3.OperationalError("database is locked")

    class _FakeRaw:
        dbapi_connection = _FakeDbapi()

        def invalidate(self) -> None:
            events.append("invalidate")

        def close(self) -> None:
            events.append("close")

    from types import SimpleNamespace
    from iron_jarvis.daemon.routes import system as system_routes

    orig_engine = platform.engine
    fake_engine = SimpleNamespace(
        raw_connection=lambda: _FakeRaw(),
        url=SimpleNamespace(database="c6-fake.db"),
    )
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            # Swap platform.engine + activity_snapshot ONLY for this repair POST so
            # background lifespan threads (which captured orig_engine) stay isolated.
            monkeypatch.setattr(
                system_routes,
                "activity_snapshot",
                lambda _d: {"active_sessions": 0, "writing_workflow_runs": 0},
            )
            platform.engine = fake_engine
            try:
                resp = client.post(
                    "/diagnostics/repair",
                    json={"action": "db_vacuum"},
                    headers={"Authorization": f"Bearer {install_word}"},
                )
            finally:
                platform.engine = orig_engine
        assert resp.status_code == 500
        assert events == ["exec:VACUUM", "invalidate", "close"], events
    finally:
        orig_engine.dispose()


# =========================================================================== #
# 2. C6-C2 (P1): PosixPtyBackend FD-reuse race & self-pipe wakeup
# =========================================================================== #


def test_c6_c2_posix_pty_kill_waits_for_inflight_read_and_never_touches_recycled_fd(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cross-platform reproducer of C6-C2:
    1. `_reader_thread` is mid-`os.read(r1, ...)` when `kill()` runs.
    2. `kill()` MUST NOT close `r1` while `os.read` is still in flight.
    3. Once `os.read` finishes, `kill()` joins `_reader_thread` (so
       `_reader_thread.is_alive() is False`), closes `r1` AND the self-pipe FDs.
    4. Immediately opening a new `os.pipe()` that recycles the closed FD number
       MUST NOT have any bytes stolen by the stale backend."""
    import select as select_mod
    import signal as signal_mod

    monkeypatch.setattr(os, "WNOHANG", 1, raising=False)
    monkeypatch.setattr(os, "WIFEXITED", lambda st: True, raising=False)
    monkeypatch.setattr(os, "WEXITSTATUS", lambda st: st >> 8, raising=False)
    monkeypatch.setattr(os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: None, raising=False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: None, raising=False)
    monkeypatch.setattr(os, "waitpid", lambda pid, flags: (pid, 0), raising=False)
    monkeypatch.setattr(signal_mod, "SIGKILL", 9, raising=False)

    r1, w1 = os.pipe()
    entered_read = threading.Event()
    release_read = threading.Event()
    real_read = os.read
    reads_on_fds: list[int] = []

    def _gated_read(fd: int, n: int) -> bytes:
        reads_on_fds.append(fd)
        if fd == r1 and not entered_read.is_set():
            entered_read.set()
            assert release_read.wait(timeout=3.0), "test never released gated os.read"
        return real_read(fd, n)

    monkeypatch.setattr(os, "read", _gated_read)
    monkeypatch.setattr(select_mod, "select", lambda r, w, x, t=None: (list(r), [], []))

    received: list[bytes] = []
    eof_seen = threading.Event()
    b = backend_mod.PosixPtyBackend()
    b.set_output_handler(received.append, eof_seen.set)
    b._pid = 4242
    b._fd = r1

    os.write(w1, b"first-chunk")
    t_reader = threading.Thread(target=b._read_loop, name="test-posix-reader", daemon=True)
    b._reader_thread = t_reader
    t_reader.start()

    assert entered_read.wait(timeout=2.0), "_read_loop never entered os.read"
    wake_r = b._wake_r
    wake_w = b._wake_w
    assert wake_r is not None and wake_w is not None, "self-pipe was not created for _read_loop"

    kill_done = threading.Event()
    t_kill = threading.Thread(target=lambda: (b.kill(), kill_done.set()), daemon=True)
    t_kill.start()

    # Wait until kill() has marked closing and signalled the self-pipe.
    assert _wait_until(lambda: b._fd_closing is True and b._woken is True, timeout_s=2.0)
    time.sleep(0.05)

    # CRITICAL: r1 MUST still be open while _reader_thread holds its FD refcount!
    assert not kill_done.is_set(), "kill() returned while os.read was still in flight!"
    assert not _is_fd_closed(r1), "master FD was closed while os.read was still in flight!"

    # Release os.read -> _reader_thread finishes, closes FDs, exits, kill() returns.
    release_read.set()
    assert kill_done.wait(timeout=3.0), "kill() hung after in-flight read completed"
    assert not t_reader.is_alive(), "_reader_thread still alive after kill() returned"
    assert eof_seen.wait(timeout=1.0)
    assert _is_fd_closed(r1)
    assert _is_fd_closed(wake_r), "self-pipe read end leaked"
    assert _is_fd_closed(wake_w), "self-pipe write end leaked"
    assert b._fd is None and b._closed is True

    # Recycle the closed FD with an unrelated pipe and verify zero stolen bytes!
    os.close(w1)
    monkeypatch.setattr(os, "read", real_read)
    r2, w2 = os.pipe()
    try:
        os.write(w2, b"UNRELATED_PIPE_DATA")
        time.sleep(0.05)
        assert real_read(r2, 64) == b"UNRELATED_PIPE_DATA"
    finally:
        os.close(r2)
        os.close(w2)


def test_c6_c2_posix_pty_self_pipe_wakes_select_and_protects_inflight_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(a) `_close_fd` wakes a blocked `_read_loop` select immediately via the
    self-pipe (far below the 250ms select poll timeout).
    (b) An in-flight `write()` holds `_fd_users` so `kill()` waits before
    closing the FD, and subsequent `write()`/`resize()`/`read_nonblocking()`
    become safe no-ops."""
    import select as select_mod
    import signal as signal_mod

    monkeypatch.setattr(os, "WNOHANG", 1, raising=False)
    monkeypatch.setattr(os, "getpgid", lambda pid: pid, raising=False)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: None, raising=False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: None, raising=False)
    monkeypatch.setattr(os, "waitpid", lambda pid, flags: (pid, 0), raising=False)
    monkeypatch.setattr(signal_mod, "SIGKILL", 9, raising=False)

    # --- (a) Self-pipe wakes select immediately ---
    r_sel, w_sel = os.pipe()
    select_entered = threading.Event()
    woke_via_pipe = {"yes": False}
    real_write = os.write

    def _wait_select(rlist, wlist, xlist, timeout=None):
        if len(rlist) == 2 and r_sel in rlist:
            select_entered.set()
            wake_fd = rlist[1]
            # wake_fd is non-blocking: wait for the byte written by _close_fd!
            end = time.monotonic() + (timeout or 0.25)
            while time.monotonic() < end:
                try:
                    byte = os.read(wake_fd, 1)
                except BlockingIOError:
                    time.sleep(0.005)
                    continue
                if byte:
                    woke_via_pipe["yes"] = True
                    return ([wake_fd], [], [])
                break
        return ([], [], [])

    monkeypatch.setattr(select_mod, "select", _wait_select)
    b1 = backend_mod.PosixPtyBackend()
    b1._fd = r_sel
    t_r = threading.Thread(target=b1._read_loop, daemon=True)
    b1._reader_thread = t_r
    t_r.start()
    try:
        assert select_entered.wait(timeout=2.0), "_read_loop never called select([fd, wake_r])"
        t0 = time.monotonic()
        b1.kill()
        elapsed = time.monotonic() - t0
        assert woke_via_pipe["yes"] is True, "self-pipe was never written to wake select"
        assert not t_r.is_alive()
        assert elapsed < 0.5
        assert _is_fd_closed(r_sel)
    finally:
        os.close(w_sel)

    # --- (b) In-flight write() holds FD refcount against concurrent kill() ---
    r_wr, w_wr = os.pipe()
    write_entered = threading.Event()
    write_release = threading.Event()

    def _gated_write(fd: int, data: Any) -> int:
        if fd == w_wr and not write_entered.is_set():
            write_entered.set()
            assert write_release.wait(timeout=3.0)
        return real_write(fd, data)

    monkeypatch.setattr(os, "write", _gated_write)
    b2 = backend_mod.PosixPtyBackend()
    b2._fd = w_wr
    t_wr = threading.Thread(target=lambda: b2.write(b"hello"), daemon=True)
    t_wr.start()
    try:
        assert write_entered.wait(timeout=2.0), "write() never entered os.write"
        kill_done = threading.Event()
        t_k = threading.Thread(target=lambda: (b2.kill(), kill_done.set()), daemon=True)
        t_k.start()
        assert _wait_until(lambda: b2._fd_closing is True, timeout_s=2.0)
        time.sleep(0.04)
        assert not kill_done.is_set(), "kill() closed FD while write() was still in flight!"
        assert not _is_fd_closed(w_wr)

        write_release.set()
        t_wr.join(timeout=2.0)
        assert kill_done.wait(timeout=2.0)
        assert _is_fd_closed(w_wr)
        assert os.read(r_wr, 16) == b"hello"
        # Post-kill calls are safe no-ops
        b2.write(b"ignored")
        b2.resize(80, 24)
        assert b2.read_nonblocking() == b""
    finally:
        os.close(r_wr)


@_POSIX_ONLY
def test_c6_c2_posix_real_pty_kill_joins_reader_and_closes_all_fds() -> None:
    """On Linux/macOS, killing a live real PTY shell joins `_reader_thread`
    before returning and closes the master PTY FD and self-pipe cleanly."""
    b = backend_mod.PosixPtyBackend()
    b.set_output_handler(lambda _chunk: None, lambda: None)
    b.start(["/bin/sh", "-c", "sleep 30"], cwd="/tmp", env=None, cols=80, rows=24)
    master_fd = b._fd
    wake_r = b._wake_r
    wake_w = b._wake_w
    reader = b._reader_thread
    assert master_fd is not None and wake_r is not None and wake_w is not None
    assert reader is not None and reader.is_alive()

    b.kill()
    assert not reader.is_alive(), "_reader_thread still alive after kill()"
    assert _is_fd_closed(master_fd)
    assert _is_fd_closed(wake_r)
    assert _is_fd_closed(wake_w)


# =========================================================================== #
# 3. C6-C3 (P1): _EventWriteBatcher pop-after-BEGIN-IMMEDIATE & no 30s stall
# =========================================================================== #


def test_c6_c3_in_tx_eventrecord_query_sees_events_past_50ms_timer_zero_monkeypatch(
    tmp_path: Path,
) -> None:
    """Exact zero-monkeypatch reproducer of C6-C3:
    Inside `session_scope(eng)`, take SQLite's write lock (`s.flush()`), call
    `persist_event()`, wait 250ms (well past the 50ms timer AND the short
    bounded timer `busy_timeout`), then query `EventRecord` in the SAME
    transaction:
      - `_pending` stays intact (not popped before `BEGIN IMMEDIATE`)
      - `_flush_lock` is NOT stalled for 30s
      - `s.exec(select(EventRecord)).all()` flushes inline and sees the row!
      - Pooled connection `PRAGMA busy_timeout` is restored to 30,000 ms."""
    engine = make_engine(tmp_path / "c6_c3_repro.db", busy_timeout_ms=30_000)
    init_db(engine)
    try:
        ev = Event(type="tool.executed", payload={"check": "c6-c3"}, session_id="s-c6-c3")
        with session_scope(engine) as db:
            db.add(IJSession(id="c6-c3-writer", task="hold-write-lock"))
            db.flush()  # holds SQLite write lock (in_tx == True)

            persist_event(engine, ev)
            batcher = getattr(engine, _EVENT_BATCHER_ATTR)
            assert batcher is not None

            # Wait past 50ms flush timer + bounded timer busy_timeout (~150ms)
            time.sleep(0.30)

            # Event MUST still be in `_pending`, NOT stranded in `_in_flight`!
            assert len(batcher._pending) == 1, f"timer popped _pending before write lock! in_flight={batcher._in_flight}"
            assert batcher._in_flight == 0

            # `_flush_lock` MUST NOT be stalled for 30s!
            got_lock = batcher._flush_lock.acquire(timeout=0.6)
            assert got_lock, "_flush_lock stalled by background timer flush!"
            batcher._flush_lock.release()

            # Read-after-write consistency inside the SAME uncommitted transaction!
            visible_ids = {r.id for r in db.exec(select(EventRecord)).all()}
            assert ev.id in visible_ids, "just-persisted event missing from in-tx eventrecord query!"
            db.commit()

        # Verify event is durable and pooled busy_timeout was cleanly restored to 30,000 ms.
        with engine.connect() as conn:
            bt = conn.exec_driver_sql("PRAGMA busy_timeout").scalar()
            ids = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
        assert bt == 30_000, f"PRAGMA busy_timeout was not restored (got {bt})"
        assert ev.id in ids
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()


def test_c6_c3_external_lock_timer_backs_off_fast_without_30s_flush_lock_stall(
    tmp_path: Path,
) -> None:
    """When an external SQLite writer holds the write lock on a 30s-timeout
    engine, the background 50ms timer MUST back off within the short bounded
    timeout (well under 1s, never 30s), leave `_pending` intact, release
    `_flush_lock`, restore `PRAGMA busy_timeout`, and flush cleanly once the
    external lock clears."""
    db_file = tmp_path / "c6_c3_stall.db"
    engine = make_engine(db_file, busy_timeout_ms=30_000)
    init_db(engine)
    ext = sqlite3.connect(str(db_file), isolation_level=None)
    try:
        ev0 = Event(type="session.created", payload={"n": 0}, session_id="s0")
        persist_event(engine, ev0)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 0.02

        ext.execute("BEGIN IMMEDIATE")
        ev1 = Event(type="tool.executed", payload={"n": 1}, session_id="s1")
        t0 = time.monotonic()
        persist_event(engine, ev1)

        # Wait for the timer to attempt and back off (consecutive_failures >= 1).
        assert _wait_until(lambda: batcher._consecutive_failures >= 1, timeout_s=1.5), (
            "timer flush stalled instead of backing off quickly under 30s busy_timeout"
        )
        backoff_elapsed = time.monotonic() - t0
        assert backoff_elapsed < 1.0, f"timer backoff took {backoff_elapsed:.2f}s (expected bounded short timeout)"

        # `_flush_lock` must be acquirable promptly while external lock is still held!
        assert batcher._flush_lock.acquire(timeout=0.5), "_flush_lock remained stalled"
        batcher._flush_lock.release()
        assert len(batcher._pending) == 1
        assert batcher._in_flight == 0

        # Release external lock -> re-armed timer drains ev1 automatically.
        ext.execute("ROLLBACK")
        assert _wait_until(lambda: not batcher.has_pending(), timeout_s=2.0)

        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 30_000
            ids = {r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()}
        assert {ev0.id, ev1.id} <= ids
    finally:
        try:
            ext.close()
        except Exception:
            pass
        shutdown_event_batcher(engine)
        engine.dispose()


def test_c6_c3_inline_flush_waits_for_external_in_flight_without_deadlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When an external flush has ALREADY acquired `BEGIN IMMEDIATE` and
    incremented `_external_in_flight`, a concurrent `_flush_inline` waits for
    it to finish (atomically observing either commit or re-queued rows) without
    AB-BA deadlock."""
    engine = make_engine(tmp_path / "c6_c3_wait_inflight.db")
    init_db(engine)
    try:
        ev0 = Event(type="session.created", payload={"k": 0}, session_id="w0")
        persist_event(engine, ev0)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 10.0

        # Hold _external_in_flight = 1 artificially on a background thread that
        # releases it after 80ms, while an inline flush waits on _in_flight_cond.
        ev1 = Event(type="tool.executed", payload={"k": 1}, session_id="w1")
        with batcher._in_flight_cond:
            batcher._in_flight += 1
            batcher._external_in_flight += 1

        def _finish_external() -> None:
            time.sleep(0.08)
            with batcher._in_flight_cond:
                batcher._pending.append(
                    db_mod.row_values(
                        EventRecord,
                        id=ev1.id,
                        type=ev1.type,
                        session_id=ev1.session_id,
                        payload_json="{}",
                    )
                )
                batcher._in_flight -= 1
                batcher._external_in_flight -= 1
                batcher._in_flight_cond.notify_all()

        t_ext = threading.Thread(target=_finish_external, daemon=True)
        t_ext.start()

        t0 = time.monotonic()
        with session_scope(engine) as db:
            db.add(IJSession(id="inline-waiter", task="wait"))
            db.flush()
            ids = {r.id for r in db.exec(select(EventRecord)).all()}
            db.commit()
        elapsed = time.monotonic() - t0
        t_ext.join(timeout=2.0)

        assert elapsed >= 0.05, "inline flush did not wait for _external_in_flight == 0"
        assert elapsed < 1.0, f"inline flush stalled ({elapsed:.2f}s)"
        assert ev1.id in ids
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()


def test_c6_c3_retry_after_claim_releases_in_flight_and_prevents_ab_ba_deadlock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Falsifiable regression pin for retry-after-claim AB-BA deadlock:
    On a `max_attempts > 1` external flush, if Attempt 0 acquires `BEGIN IMMEDIATE`
    and claims `_pending` (`_external_in_flight = 1`) and then `INSERT` raises
    `OperationalError`, `release_batch()` MUST restore the rows to `_pending`
    and drop `_external_in_flight` to `0` BEFORE `time.sleep()` so a concurrent
    `session_scope` writer taking SQLite's write lock and querying `EventRecord`
    completes in < 0.5s with zero deadlock."""
    from sqlalchemy import event as sa_event
    from sqlalchemy.exc import OperationalError as SAOperationalError

    engine = make_engine(tmp_path / "c6_c3_retry_claim.db", busy_timeout_ms=1000)
    init_db(engine)
    try:
        ev0 = Event(type="session.created", payload={"k": "seed"}, session_id="rc0")
        persist_event(engine, ev0)
        flush_events(engine)
        batcher = getattr(engine, _EVENT_BATCHER_ATTR)
        batcher.flush_interval_s = 10.0

        ev_retry = Event(type="tool.executed", payload={"k": "retry-after-claim"}, session_id="rc1")
        persist_event(engine, ev_retry)

        injected = {"done": False}
        sleep_entered = threading.Event()
        release_sleep = threading.Event()
        real_sleep = db_mod.time.sleep

        def _fail_first_insert(_conn, _cursor, statement, _params, _ctx, _em):
            if (
                not injected["done"]
                and threading.current_thread().name == "c6-retry-flusher"
                and "insert" in statement.lower()
                and "eventrecord" in statement.lower()
            ):
                injected["done"] = True
                raise SAOperationalError(
                    statement, {}, sqlite3.OperationalError("database is locked")
                )

        sa_event.listen(engine, "before_cursor_execute", _fail_first_insert)

        def _gated_sleep(secs: float) -> None:
            if threading.current_thread().name == "c6-retry-flusher" and not sleep_entered.is_set():
                sleep_entered.set()
                assert release_sleep.wait(timeout=3.0)
                return
            real_sleep(secs)

        monkeypatch.setattr(db_mod.time, "sleep", _gated_sleep)

        flusher_errors: list[BaseException] = []

        def _run_external_flush() -> None:
            try:
                batcher.flush(raise_on_error=True, max_attempts=3)
            except BaseException as exc:
                flusher_errors.append(exc)

        t_flush = threading.Thread(target=_run_external_flush, name="c6-retry-flusher", daemon=True)
        t_flush.start()
        try:
            assert sleep_entered.wait(timeout=2.0), "external flush never hit retry sleep after claim"

            # During the retry sleep, SQLite's write lock is released AND
            # `_external_in_flight` MUST already be 0 with ev_retry restored in `_pending`!
            assert batcher._external_in_flight == 0, (
                f"AB-BA deadlock hazard: _external_in_flight={batcher._external_in_flight} during retry sleep!"
            )
            assert len(batcher._pending) == 1

            # Concurrent writer takes SQLite's write lock and queries EventRecord (_flush_inline):
            # MUST complete immediately (< 0.5s) and see ev_retry with ZERO deadlock!
            t0 = time.monotonic()
            with session_scope(engine) as db:
                db.add(IJSession(id="rc-writer", task="concurrent-writer"))
                db.flush()
                seen = {r.id for r in db.exec(select(EventRecord)).all()}
                db.commit()
            elapsed = time.monotonic() - t0

            assert elapsed < 0.5, f"AB-BA deadlock during retry-after-claim ({elapsed:.3f}s)"
            assert ev_retry.id in seen
        finally:
            release_sleep.set()
            t_flush.join(timeout=3.0)
            sa_event.remove(engine, "before_cursor_execute", _fail_first_insert)

        assert flusher_errors == [], f"retrying flush errored: {flusher_errors}"
        with engine.connect() as conn:
            ids = [r[0] for r in conn.execute(text("SELECT id FROM eventrecord")).all()]
        assert ids.count(ev_retry.id) == 1
    finally:
        shutdown_event_batcher(engine)
        engine.dispose()


# =========================================================================== #
# 4. C6-C5 (P1): desktop/main.js waitForDaemon manualRestart race
# =========================================================================== #

_C6_C5_HARNESS = r"""
const { EventEmitter } = require("node:events");
let now = 0;
const timers = [];
function setTimeout(fn, ms) {
  const t = { at: now + (ms || 0), fn, cancelled: false };
  timers.push(t);
  return t;
}
function clearTimeout(t) { if (t) t.cancelled = true; }
const origDateNow = Date.now;
Date.now = () => now;
async function advance(ms) {
  const target = now + ms;
  while (true) {
    let next = null;
    for (const t of timers) {
      if (!t.cancelled && t.at <= target && (!next || t.at < next.at)) next = t;
    }
    if (!next) break;
    next.cancelled = true;
    now = next.at;
    next.fn();
    await new Promise((r) => setImmediate(r));
  }
  now = target;
}

const MODE = process.argv[2];
let daemonHealthy = false;
const http = {
  get(url, opts, cb) {
    const req = new EventEmitter();
    req.setTimeout = () => {};
    req.destroy = () => {};
    setImmediate(() => {
      if (!daemonHealthy) {
        req.emit("error", Object.assign(new Error("connect ECONNREFUSED"), { code: "ECONNREFUSED" }));
        return;
      }
      const res = new EventEmitter();
      res.statusCode = 200;
      res.setEncoding = () => {};
      cb(res);
      const body = url.includes("/health")
        ? JSON.stringify({ status: "ok", version: "1.811.0" })
        : JSON.stringify({ ok: true });
      res.emit("data", body);
      res.emit("end");
    });
    return req;
  },
};

let daemonProc = null;
let dashboardProc = null;
let authToken = "c6-test-token";
const DAEMON_PORT = 8787;
const app = { getVersion: () => "1.811.0" };
let shuttingDown = false, isQuitting = false, windowsSessionEnding = false;
const _services = {};
let _dwKills = [], _dwBreakerTripped = false;
const _trayDegraded = new Set();
let tray = null;
const FAST_DEATH_MS = 10000, DEATHS_DAY_MS = 86400000, FAST_DEATHS_TO_VERIFY = 3;
const RESTART_CAP_WINDOW_MS = 900000, RESTART_CAP_MAX = 10, DEATHS_DAY_TOAST_AT = 5;
const RESTART_BACKOFF_MS = [1000, 2000];
const WINDOWS_SHUTDOWN_GRACE_MS = 5000;
const userDataDir = "";
function fileLogger() { return () => {}; }
function desktopLog() {}
function refreshTrayMenu() {}
function isWindowsShutdownExit() { return false; }
function adoptOrReplaceExistingDaemon() {}
function armDashboardReload() {}
function verifyInstallIntegrity() { return { ok: true, checked: 1 }; }
function handleCorruptInstall() {}
function notifyCrashLoop() {}
function probeDaemonOwnership() { return Promise.resolve("ours"); }

const spawned = [];
function makeFakeChild(id) {
  const c = new EventEmitter();
  c.pid = id;
  c.exitCode = null;
  c.signalCode = null;
  spawned.push(c);
  return c;
}
function killChild(child) {
  // Simulate Windows `taskkill /T /F`: emits "exit" (code 1) BEFORE "close"!
  setTimeout(() => {
    child.exitCode = 1;
    child.emit("exit", 1, null);
  }, 50);
  setTimeout(() => {
    child.emit("close", 1, null);
  }, 400);
}

__LIFTED__

(async () => {
  let nextPid = 100;
  startService("daemon", () => makeFakeChild(++nextPid));
  const oldChild = daemonProc;

  if (MODE === "hung_recovery") {
    // Hung-daemon recovery: restartDaemonFromShell sets manualRestart = true,
    // kills oldChild (exits code 1 at t=50ms, closes at t=400ms -> respawns),
    // and startup() calls waitForDaemon() immediately.
    const started = restartDaemonFromShell("hung at startup");
    let result = null;
    waitForDaemon(3000, 100).then(
      () => { result = { ok: true, at: now }; },
      (e) => { result = { ok: false, at: now, message: e.message }; }
    );
    // Advance past t=50ms ("exit" code 1 while manualRestart === true) and t=400ms ("close" -> respawn)
    await advance(500);
    const respawnedChild = daemonProc;
    // New daemon becomes healthy at t=600ms
    daemonHealthy = true;
    await advance(500);
    process.stdout.write(JSON.stringify({
      started,
      result,
      spawnCount: spawned.length,
      replacedProc: respawnedChild !== oldChild,
      manualRestartAfter: _services.daemon.manualRestart,
    }) + "\n");
  } else if (MODE === "new_child_crashes") {
    // Once manualRestart clears and new child replaces daemonProc, a real
    // non-zero exit of the NEW child MUST still fast-fail!
    restartDaemonFromShell("hung at startup");
    let result = null;
    waitForDaemon(3000, 100).then(
      () => { result = { ok: true, at: now }; },
      (e) => { result = { ok: false, at: now, message: e.message }; }
    );
    await advance(450); // old child closed & new child spawned, manualRestart === false
    daemonProc.exitCode = 1; // new child crashed on port conflict
    await advance(300);
    process.stdout.write(JSON.stringify({
      result,
      spawnCount: spawned.length,
      manualRestartAfter: _services.daemon.manualRestart,
    }) + "\n");
  }
})().catch((e) => { process.stderr.write(String(e && e.stack)); process.exit(1); });
"""


@requires_node
def test_c6_c5_wait_for_daemon_ignores_superseded_exit_during_manual_restart(
    tmp_path: Path,
) -> None:
    """`waitForDaemon()` MUST NOT fast-fail with 'port in use?' when the
    superseded daemon emits non-zero exitCode between 'exit' and 'close'
    during `restartDaemonFromShell()` (`manualRestart === true`), and MUST
    still fast-fail if the newly spawned replacement itself crashes."""
    lifted = "\n".join([
        _lift("function markTrayHealthy", "function markTrayHealthy"),
        _lift("function startService", "function startService"),
        _lift("function restartDaemonFromShell", "function restartDaemonFromShell"),
        _lift("function waitForDaemon(timeoutMs, intervalMs)", "function waitForDaemon(timeoutMs, intervalMs)"),
    ])
    script = _C6_C5_HARNESS.replace("__LIFTED__", lifted)

    ok_out = _run_node(script, tmp_path, "c6_c5_ok", "hung_recovery")
    assert ok_out["started"] is True
    assert ok_out["spawnCount"] == 2
    assert ok_out["replacedProc"] is True
    assert ok_out["manualRestartAfter"] is False
    assert ok_out["result"]["ok"] is True, f"false port-in-use abort during manualRestart: {ok_out}"

    crash_out = _run_node(script, tmp_path, "c6_c5_crash", "new_child_crashes")
    assert crash_out["spawnCount"] == 2
    assert crash_out["manualRestartAfter"] is False
    assert crash_out["result"]["ok"] is False
    assert "port in use?" in crash_out["result"]["message"]
    assert crash_out["result"]["at"] < 1000, "replacement child crash must still fast-fail"


# =========================================================================== #
# 5. C6-C6 (P1): PhoneDoor / allowed.py dot-segment & backslash path gate
# =========================================================================== #


def test_c6_c6_is_asset_and_page_allowed_reject_dot_segments_and_backslashes() -> None:
    """Non-canonical traversal paths MUST fail `is_canonical_path`, `is_asset`,
    and `page_allowed`, while real assets and phone pages stay allowed."""
    bad_paths = [
        "/_next/../settings",
        "/settings/.",
        "/settings/./",
        "/_next/static/../../settings",
        "/_next/%2e%2e/settings",
        "/settings/%2e",
        "/_next/..%2fsettings",
        "/_next\\..\\settings",
        "/_next/%5c../settings",
        "//settings",
        "/chat/../settings",
        "/chat/.",
        "/.",
        "/..",
    ]
    for bad in bad_paths:
        assert A.is_canonical_path(bad) is False, f"expected non-canonical: {bad!r}"
        assert A.is_asset(bad) is False, f"is_asset must reject traversal: {bad!r}"
        assert A.page_allowed(bad, {}) is False, f"page_allowed must reject traversal: {bad!r}"

    # Legitimate Next.js assets (including URL-encoded dynamic route chunks) & phone pages stay allowed
    good_assets = [
        "/_next/static/chunks/app/page.js",
        "/_next/static/chunks/%5Bid%5D.js",
        "/_next/image",
        "/favicon.ico",
        "/manifest.webmanifest",
        "/icon-192.png",
    ]
    for good in good_assets:
        assert A.is_canonical_path(good) is True, good
        assert A.is_asset(good) is True, good

    for page in ("/", "/chat", "/chat/"):
        assert A.is_canonical_path(page) is True, page
        assert A.page_allowed(page, {}) is True, page


async def _raw_asgi_get(
    door: PhoneDoor,
    raw_path: str,
    *,
    cookie: str,
    pc_ip: str = "100.100.1.1",
    phone_ip: str = "100.64.0.5",
) -> tuple[int, bytes]:
    """Invoke PhoneDoor ASGI directly with exact unnormalized `scope['path']`
    (no client-side RFC-3986 normalization)."""
    status = 0
    chunks: list[bytes] = []
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": raw_path,
        "raw_path": raw_path.encode("latin-1"),
        "query_string": b"",
        "headers": [
            (b"host", f"{pc_ip}:8789".encode("ascii")),
            (b"cookie", f"{D.COOKIE}={cookie}".encode("ascii")),
        ],
        "client": (phone_ip, 51234),
        "server": (pc_ip, 8789),
    }

    async def _receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def _send(msg: dict[str, Any]) -> None:
        nonlocal status
        if msg["type"] == "http.response.start":
            status = int(msg["status"])
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body") or b"")

    await door(scope, _receive, _send)
    return status, b"".join(chunks)


async def test_c6_c6_phone_door_blocks_dot_segment_and_backslash_bypasses_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Full ASGI PhoneDoor + httpx.MockTransport reproducer:
    `GET /_next/../settings`, `GET /settings/.`, `GET /_next/%2e%2e/settings`,
    and `GET /_next\\..\\settings` MUST NEVER reach upstream dashboard `:8788`
    and MUST return the PC-only gate instead of PC-only HTML."""
    monkeypatch.setenv("IRONJARVIS_TOKEN", "c6-phone-gate-word")
    app = create_app(str(tmp_path / "pc"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    upstream_hits: list[str] = []

    def _mock_dashboard(req: httpx.Request) -> httpx.Response:
        upstream_hits.append(req.url.path)
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            stream=httpx.ByteStream(f"<html>DASHBOARD:{req.url.path}</html>".encode("utf-8")),
        )

    door._http = httpx.AsyncClient(
        base_url="http://127.0.0.1:8788",
        transport=httpx.MockTransport(_mock_dashboard),
    )
    try:
        _view, cookie = door.store().add("Pocket", address="100.64.0.5")

        # Direct PC-only page -> 200 on_your_pc_page, zero upstream hits
        st_settings, body_settings = await _raw_asgi_get(door, "/settings", cookie=cookie)
        assert st_settings == 200
        assert A.ON_YOUR_PC in body_settings.decode("utf-8")
        assert upstream_hits == []

        # Traversal bypass attempts -> 400 rejected with on_your_pc_page, ZERO upstream hits!
        for bypass_path in (
            "/_next/../settings",
            "/settings/.",
            "/settings/./",
            "/_next/static/../../plugins",
            "/_next/%2e%2e/settings",
            "/_next\\..\\settings",
            "//settings",
        ):
            st, body = await _raw_asgi_get(door, bypass_path, cookie=cookie)
            text_body = body.decode("utf-8")
            assert st == 400, f"expected 400 for {bypass_path!r}, got {st} ({text_body[:80]!r})"
            assert "DASHBOARD:" not in text_body, f"PC-only dashboard leaked via {bypass_path!r}!"
            assert A.ON_YOUR_PC in text_body
        assert upstream_hits == [], f"traversal requests leaked upstream to dashboard: {upstream_hits}"

        # Legitimate phone page & Next.js static asset still proxy cleanly
        st_chat, body_chat = await _raw_asgi_get(door, "/chat", cookie=cookie)
        assert st_chat == 200 and "DASHBOARD:/chat" in body_chat.decode("utf-8")
        st_js, body_js = await _raw_asgi_get(door, "/_next/static/chunks/app.js", cookie=cookie)
        assert st_js == 200 and "DASHBOARD:/_next/static/chunks/app.js" in body_js.decode("utf-8")
        assert upstream_hits == ["/chat", "/_next/static/chunks/app.js"]
    finally:
        await door._http.aclose()
        platform.engine.dispose()


# =========================================================================== #
# 6. C6-C7 (P2): desktop/main.js applyPendingUpdate respawns adopted daemon
# =========================================================================== #

_C6_C7_HARNESS = r"""
const { EventEmitter } = require("node:events");
const MODE = process.argv[2];
const calls = [];
let pendingUpdateInfo = { version: "1.812.0" };
let updateInstallInFlight = false, isQuitting = false, shuttingDown = false;
let tray = { setToolTip: (s) => calls.push(["tooltip", s]) };
const app = { quit: () => calls.push(["app.quit"]) };
const dialog = { showMessageBoxSync: (o) => { calls.push(["dialog", String(o && o.message)]); return 0; } };
// Model an exit-75 adopted daemon: daemonProc exited 75, _services.daemon.adopted === true!
let daemonProc = { pid: 11, exitCode: 75, signalCode: null };
let dashboardProc = { pid: 12, exitCode: null, signalCode: null };
const _services = {
  daemon: {
    spawnFn: () => ({ pid: 99, exitCode: null, signalCode: null }),
    restarts: 0,
    adopted: true,
  },
};
function startService(label) {
  calls.push(["startService", label]);
  const child = { pid: 99, exitCode: null, signalCode: null };
  if (label === "daemon") daemonProc = child;
  return child;
}
function cachedInstallerState() { return "ok"; }
function requestDaemonShutdown(ms) {
  calls.push(["requestDaemonShutdown", ms]);
  return Promise.resolve(MODE !== "nostop");
}
function killChild(child, label, reason) { calls.push(["killChild", label, reason]); }
function quitCodeHost() { return Promise.resolve(); }
function codeHostHome() { return ""; }
function markUpdatePending(v) { calls.push(["markUpdatePending", v]); }
function clearUpdatePending() { calls.push(["clearUpdatePending"]); }
function shutdown(reason) { calls.push(["shutdown", String(reason)]); shuttingDown = true; }
function sweepOrphanDaemons() { calls.push(["sweepOrphanDaemons"]); }
function dropPendingIfOffChannel() { return false; }
function refreshTrayMenu() { calls.push(["refreshTrayMenu"]); }
function friendlyUpdateError(m) { return m; }
function _emitUpdateState(p) { calls.push(["updateState", p.status]); }
function desktopLog() {}
__LIFTED__
class FailingUpdater extends EventEmitter {
  quitAndInstall(...args) {
    calls.push(["quitAndInstall", JSON.stringify(args)]);
    this.emit("error", new Error("installer failed to launch"));
  }
}
let _autoUpdater = new FailingUpdater();
(async () => {
  await applyPendingUpdate();
  process.stdout.write(JSON.stringify({
    calls,
    adoptedAfter: _services.daemon.adopted,
    adoptedDaemonRespawned: calls.filter((c) => c[0] === "startService" && c[1] === "daemon").length,
    isQuitting,
    shuttingDown,
  }) + "\n");
})().catch((e) => { process.stderr.write(String(e && e.stack)); process.exit(1); });
"""


@requires_node
def test_c6_c7_apply_pending_update_clears_adopted_and_respawns_daemon_on_fail(
    tmp_path: Path,
) -> None:
    """When an exit-75 adopted daemon (`_services.daemon.adopted === true`) is
    stopped by `applyPendingUpdate()` and `quitAndInstall()` fails, `adopted`
    MUST be cleared so `respawnStoppedServices()` brings the daemon back BEFORE
    the abort dialog."""
    lifted = (
        _decl("UPDATE_TIDY_SHUTDOWN_MS")
        + "\n"
        + _lift("function respawnStoppedServices", "function abortUpdateInstall")
        + '\nconst UPDATE_PLATFORM = "win32";\n'
        + _lift("function releasesHow", "function releasesHow")
    )
    script = _C6_C7_HARNESS.replace("__LIFTED__", lifted)
    out = _run_node(script, tmp_path, "c6_c7_adopted_fail", "fail")

    names = [c[0] for c in out["calls"]]
    assert out["adoptedAfter"] is False, "applyPendingUpdate left _services.daemon.adopted = true!"
    assert out["adoptedDaemonRespawned"] == 1, f"adopted daemon was NOT respawned: {out}"
    assert names.index("startService") < names.index("dialog")
    assert out["isQuitting"] is False
    assert out["shuttingDown"] is False


# =========================================================================== #
# 7. C6-C8 (P2): sign_in_again() revokes existing open WebSockets immediately
# =========================================================================== #


def test_c6_c8_sign_in_again_clears_and_returns_open_socket_closers(tmp_path: Path) -> None:
    """Unit pin on `PhoneDevices.sign_in_again()`: rotating a phone's cookie
    MUST clear `row.sockets`, report `view['sockets'] == 0`, and return every
    registered socket closer so existing streams are closed immediately."""
    engine = make_engine(tmp_path / "phones.db")
    init_db(engine)
    try:
        store = D.PhoneDevices(engine)
        view1, cookie1 = store.add("Pocket", address="100.64.0.5")
        pid = view1["id"]

        closed: list[str] = []
        assert store.admit_socket(cookie1, lambda: closed.append("ws1"))[0] == pid
        assert store.admit_socket(cookie1, lambda: closed.append("ws2"))[0] == pid
        assert store.list()[0]["sockets"] == 2

        res = store.sign_in_again(cookie1, address="100.64.0.5")
        assert res is not None
        view2, cookie2, closers = res

        assert cookie2 != cookie1 and cookie2.startswith(f"{pid}.")
        assert store.check(cookie1) == ("", D.NONE)
        assert store.check(cookie2) == (pid, D.OK)
        assert view2["sockets"] == 0, "sign_in_again left stale sockets attached to phone row"
        assert store.list()[0]["sockets"] == 0
        assert len(closers) == 2

        ran = D.close_all(closers)
        assert ran == 2
        assert closed == ["ws1", "ws2"]
    finally:
        engine.dispose()


async def test_c6_c8_phone_door_pair_re_signin_closes_existing_sockets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End-to-end `PhoneDoor._pair` pin: when a paired phone re-signs-in with a
    new pairing code, the door MUST call `D.close_all(closers)` so open
    WebSockets authenticated under the rotated cookie are terminated immediately."""
    monkeypatch.setenv("IRONJARVIS_TOKEN", "c6-phone-signin-word")
    pc = "100.100.1.1"
    phone = "100.64.0.5"
    origin = f"http://{pc}:8789"
    app = create_app(str(tmp_path / "pc_signin"))
    platform = app.state.platform
    door = PhoneDoor(platform, app)
    try:
        transport = httpx.ASGITransport(app=door, client=(phone, 52000))
        async with httpx.AsyncClient(
            transport=transport, base_url=f"http://{pc}:8789", follow_redirects=False
        ) as client:
            code1, _ = door.codes.make()
            r1 = await client.post("/pair", data={"code": code1, "name": "Pocket"}, headers={"Origin": origin})
            assert r1.status_code == 303
            cookie1 = r1.cookies.get(D.COOKIE) or ""
            assert cookie1
            pid = cookie1.split(".", 1)[0]

            # Attach an active WebSocket closer tied to the first cookie
            ws_closed: list[bool] = []
            assert door.store().admit_socket(cookie1, lambda: ws_closed.append(True))[0] == pid
            assert door.store().list()[0]["sockets"] == 1

            # Re-sign-in with a fresh pairing code while holding cookie1
            code2, _ = door.codes.make()
            r2 = await client.post("/pair", data={"code": code2, "name": "Pocket"}, headers={"Origin": origin})
            assert r2.status_code == 303
            cookie2 = r2.cookies.get(D.COOKIE) or ""
            assert cookie2 and cookie2 != cookie1 and cookie2.startswith(f"{pid}.")

            # Existing WebSocket MUST be closed immediately and cleared from row.sockets!
            assert ws_closed == [True], "PhoneDoor._pair did not close existing WebSockets on sign_in_again!"
            assert door.store().list()[0]["sockets"] == 0
            assert door.store().check(cookie1) == ("", D.NONE)
            assert door.store().check(cookie2) == (pid, D.OK)
    finally:
        platform.engine.dispose()
