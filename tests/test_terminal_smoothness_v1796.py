"""Focused regression tests for terminal PTY smoothness, wire safety, and
6-CLI handoff fixes (session.py, modes.py, backend.py, agent_state.py,
folder_check.py, schemas.py, routes/terminals.py).
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
from types import SimpleNamespace

import anyio
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import terminals as term_routes
from iron_jarvis.terminals import agent_state
from iron_jarvis.terminals import backend as B
from iron_jarvis.terminals import folder_check as FC
from iron_jarvis.terminals.backend import FakeBackend, PosixPtyBackend
from iron_jarvis.terminals.manager import TerminalManager
from iron_jarvis.terminals.modes import ModeTracker
from iron_jarvis.terminals.session import (
    ATTACH_BACKLOG_MAX_BYTES,
    OUTPUT_FRAME_MAX_BYTES,
    TAIL_MAX_BYTES,
    OutputSubscription,
    TerminalSession,
    _TailRing,
)


class _PushingFake(FakeBackend):
    pushes_output = True

    def __init__(self) -> None:
        super().__init__()
        self._on_output = None
        self._on_eof = None
        self._eof = threading.Event()
        self.resizes: list[tuple[int, int]] = []
        self.written: list[bytes] = []

    def set_output_handler(self, on_output, on_eof=None) -> None:
        self._on_output = on_output
        self._on_eof = on_eof

    @property
    def output_finished(self) -> bool:
        return self._eof.is_set()

    def emit(self, data: bytes) -> None:
        if self._on_output is not None:
            self._on_output(data)

    def write(self, data) -> None:
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self.written.append(raw)
        super().write(raw)
        chunk = super().read_nonblocking(1 << 30)
        if chunk and self._on_output is not None:
            self._on_output(chunk)

    def resize(self, cols: int, rows: int) -> None:
        self.resizes.append((cols, rows))
        super().resize(cols, rows)

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        return b""

    def kill(self) -> None:
        super().kill()
        self._eof.set()
        if self._on_eof is not None:
            self._on_eof()


def _recv(ws, timeout: float = 5.0) -> bytes:
    async def _get():
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    msg = ws.portal.call(_get)
    ws._raise_on_close(msg)
    return msg["bytes"]


def _until(ws, needle: bytes, max_frames: int = 100) -> bytes:
    got = b""
    for _ in range(max_frames):
        got += _recv(ws)
        if needle in got:
            return got
    raise AssertionError(f"{needle!r} never arrived (got {got!r})")


# --------------------------------------------------------------------------- #
# 1. Binary WS stdin + JSON paste safety
# --------------------------------------------------------------------------- #


def test_binary_stdin_json_paste_never_pauses_stdout_or_resizes(tmp_path, monkeypatch):
    backends: list[_PushingFake] = []

    def make():
        b = _PushingFake()
        backends.append(b)
        return b

    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", make)
    client = TestClient(create_app(str(tmp_path)))
    tid = client.post("/terminals", json={}).json()["id"]
    with client.websocket_connect(f"/terminals/{tid}/ws") as ws:
        assert _recv(ws) == b""  # replay end
        # Pasting control-shaped JSON over BINARY frames must reach PTY verbatim
        # and MUST NOT pause flow control or resize the terminal.
        ws.send_bytes(b'{"type":"flow","paused":true}\n')
        ws.send_bytes(b'{"type":"resize","cols":12,"rows":5}\n')
        ws.send_bytes(b"still-streaming\n")
        got = _until(ws, b"still-streaming")
        assert b'{"type":"flow","paused":true}\n' in got
        assert b'{"type":"resize","cols":12,"rows":5}\n' in got
        assert backends[0].resizes == []
    client.delete(f"/terminals/{tid}")


# --------------------------------------------------------------------------- #
# 2. Flow-pause no-busy-spin + <= 128 KB slicing
# --------------------------------------------------------------------------- #


def test_flow_paused_subscription_suppresses_wakes_until_unpause_or_overflow():
    lock = threading.Lock()
    sub = OutputSubscription(lock, limit=1024)
    wakes = 0

    def wake() -> None:
        nonlocal wakes
        wakes += 1

    sub.set_waker(wake)
    sub.set_paused(True)
    with lock:
        for _ in range(50):
            sub._push(b"a" * 10)
    # Zero wakeups while paused and under overflow limit.
    assert wakes == 0

    # Unpausing with queued data wakes once so the pump drains.
    sub.set_paused(False)
    assert wakes == 1
    assert sub.take() == b"a" * 500

    # Overflow while paused MUST still wake immediately so the route sends 1013.
    wakes = 0
    sub.set_paused(True)
    with lock:
        sub._push(b"b" * 2048)
    assert sub.overflowed is True
    assert wakes == 1


def test_output_subscription_slices_bursts_to_128kb_frames(tmp_path, monkeypatch):
    lock = threading.Lock()
    sub = OutputSubscription(lock, limit=ATTACH_BACKLOG_MAX_BYTES)
    payload = b"0123456789abcdef" * (40 * 1024)  # 640 KiB
    with lock:
        sub._push(payload)
    frames: list[bytes] = []
    while True:
        chunk = sub.take()
        if not chunk:
            break
        assert len(chunk) <= OUTPUT_FRAME_MAX_BYTES
        frames.append(chunk)
    assert len(frames) == 5
    assert b"".join(frames) == payload

    # End-to-end over WebSocket: a 512 KiB burst arrives as >=4 frames, each <= 128 KiB.
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", _PushingFake)
    client = TestClient(create_app(str(tmp_path)))
    tid = client.post("/terminals", json={}).json()["id"]
    session = client.app.state.platform.terminals.get(tid)
    with client.websocket_connect(f"/terminals/{tid}/ws") as ws:
        assert _recv(ws) == b""
        ws.send_text(json.dumps({"type": "flow", "paused": True}))
        ws.send_bytes(b"sync\n")
        sub_live = session._subscribers[0]
        deadline = time.monotonic() + 3.0
        while not sub_live.has_pending and time.monotonic() < deadline:
            time.sleep(0.01)
        big = b"Z" * (400 * 1024)
        session.backend.emit(big)
        ws.send_text(json.dumps({"type": "flow", "paused": False}))
        received = bytearray()
        ws_frames: list[int] = []
        while len(received) < len(big) + 5:
            frame = _recv(ws)
            ws_frames.append(len(frame))
            assert len(frame) <= OUTPUT_FRAME_MAX_BYTES
            received.extend(frame)
        assert len(ws_frames) >= 4
        assert bytes(received).endswith(big)
    client.delete(f"/terminals/{tid}")


# --------------------------------------------------------------------------- #
# 3. Deque tail ring buffer + ModeTracker seam without 64 KB copies
# --------------------------------------------------------------------------- #


def test_tail_ring_buffer_preserves_exact_tail_past_cap_and_prepend():
    ring = _TailRing(limit=100)
    for i in range(50):
        ring.append(f"{i:02d}abcdefgh".encode("ascii"))  # 10 bytes each -> 500 bytes total
    assert len(ring) == 100
    expected = b"".join(f"{i:02d}abcdefgh".encode("ascii") for i in range(40, 50))
    assert bytes(ring) == expected
    assert ring.tail_bytes(25) == expected[-25:]

    # Session integration: _tail is a _TailRing and handles overflow + prepend.
    s = TerminalSession(shell="fake", argv=["fake"], backend=FakeBackend()).start()
    assert isinstance(s._tail, _TailRing)
    big = b"A" * (TAIL_MAX_BYTES // 2) + b"B" * (TAIL_MAX_BYTES // 2) + b"TAIL-END"
    s._ingest(big[:128 * 1024])
    s._ingest(big[128 * 1024:])
    assert s._tail_truncated is True
    assert len(s._tail) == TAIL_MAX_BYTES
    assert s.output_tail().endswith("TAIL-END")
    s._tail[:0] = b"PRIOR-"
    assert bytes(s._tail).startswith(b"PRIOR-")
    s.kill()


def test_concurrent_ingest_and_scrollback_bytes_never_races():
    """Concurrent PTY reader `_ingest` appending/trimming `_TailRing` deque
    while snapshot/attach readers call `scrollback_bytes()` must never raise
    `RuntimeError: deque mutated during iteration`."""
    s = TerminalSession(shell="fake", argv=["fake"], backend=FakeBackend()).start()
    stop = threading.Event()
    errors: list[BaseException] = []
    ready = threading.Barrier(2)

    def writer() -> None:
        chunk = b"line-of-terminal-output-0123456789\r\n" * 64
        try:
            ready.wait(timeout=5.0)
            for _ in range(400):
                s._ingest(chunk)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            stop.set()

    def reader() -> None:
        try:
            ready.wait(timeout=5.0)
            while not stop.is_set():
                snap = s.scrollback_bytes()
                assert len(snap) <= TAIL_MAX_BYTES
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    try:
        t1 = threading.Thread(target=writer, daemon=True)
        t2 = threading.Thread(target=reader, daemon=True)
        t1.start()
        t2.start()
        t1.join(timeout=15.0)
        t2.join(timeout=15.0)
        assert not t1.is_alive() and not t2.is_alive()
        assert errors == []
        assert len(s.scrollback_bytes()) <= TAIL_MAX_BYTES
    finally:
        s.kill()


def test_mode_tracker_handles_chunk_boundaries_and_large_plain_chunks():
    mt = ModeTracker()
    # Split ESC[?1000;1006h across chunk boundary
    mt.feed(b"plain " * 10000 + b"\x1b[?1000;")
    assert mt.mouse_on is False
    mt.feed(b"1006h" + b"more " * 10000)
    assert mt.mouse_on is True
    assert 1000 in mt.tracking
    # Split RIS (ESC c) across chunk boundary
    mt.feed(b"text\x1b")
    assert mt.mouse_on is True
    mt.feed(b"c")
    assert mt.mouse_on is False
    # Split alt screen on/off across boundary
    mt.feed(b"\x1b[?10")
    mt.feed(b"49h")
    assert mt.alt is True
    mt.feed(b"\x1b[?1049l")
    assert mt.alt is False


# --------------------------------------------------------------------------- #
# 4. PosixPtyBackend pushing reader thread + partial-write loop (OS-agnostic)
# --------------------------------------------------------------------------- #


def test_posix_pty_write_loops_over_partial_writes_and_blocking_io(monkeypatch):
    b = PosixPtyBackend()
    b._fd = 42
    written_parts: list[bytes] = []
    calls = {"n": 0}

    def fake_write(fd, buf):
        assert fd == 42
        calls["n"] += 1
        if calls["n"] == 2:
            raise BlockingIOError()
        take = bytes(buf[:3])
        written_parts.append(take)
        return len(take)

    import select as select_mod

    monkeypatch.setattr(os, "write", fake_write)
    monkeypatch.setattr(select_mod, "select", lambda r, w, x, t=None: ([], list(w), []))
    b.write("hello world!")
    assert b"".join(written_parts) == b"hello world!"
    assert calls["n"] >= 5


def test_posix_pty_reader_thread_pushes_chunks_and_eof(monkeypatch):
    assert PosixPtyBackend.pushes_output is True
    b = PosixPtyBackend()
    b._fd = 99
    chunks_in = [b"chunk-1", b"chunk-2", b""]
    seen: list[bytes] = []
    eof = threading.Event()
    b.set_output_handler(seen.append, eof.set)

    import select as select_mod

    monkeypatch.setattr(select_mod, "select", lambda r, w, x, t=None: (list(r), [], []))
    monkeypatch.setattr(os, "read", lambda fd, n: chunks_in.pop(0) if chunks_in else b"")
    b._eof.clear()
    b._reader_thread = threading.Thread(target=b._read_loop, daemon=True)
    b._reader_thread.start()
    assert eof.wait(5.0)
    assert seen == [b"chunk-1", b"chunk-2"]
    assert b.output_finished is True


# --------------------------------------------------------------------------- #
# 5. Optional cols/rows + smart resize wiggle after restart_at_size
# --------------------------------------------------------------------------- #


def test_optional_cols_rows_on_create_and_launch(tmp_path, monkeypatch):
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", _PushingFake)
    client = TestClient(create_app(str(tmp_path)))

    r1 = client.post("/terminals", json={"cols": 132, "rows": 42})
    assert r1.status_code == 200
    assert (r1.json()["cols"], r1.json()["rows"]) == (132, 42)

    r2 = client.post("/terminals", json={"cols": None, "rows": None})
    assert r2.status_code == 200
    assert (r2.json()["cols"], r2.json()["rows"]) == (80, 24)

    r3 = client.post("/terminals/launch", json={"cli": "claude", "cols": 140, "rows": 45})
    assert r3.status_code == 200
    assert (r3.json()["cols"], r3.json()["rows"]) == (140, 45)

    r4 = client.post("/terminals/launch", json={"cli": "claude", "cols": None, "rows": None})
    assert r4.status_code == 200
    assert (r4.json()["cols"], r4.json()["rows"]) == (100, 30)

    for r in (r1, r2, r3, r4):
        client.delete(f"/terminals/{r.json()['id']}")


def test_no_wiggle_right_after_restart_at_size_succeeds(tmp_path, monkeypatch):
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", _PushingFake)
    app = create_app(str(tmp_path))
    m: TerminalManager = app.state.platform.terminals
    entry = {
        "id": "term_restored",
        "shell": "sh",
        "argv": ["sh"],
        "cwd": str(tmp_path),
        "cols": 80,
        "rows": 24,
        "scrollback_b64": base64.b64encode(b"old prompt> ").decode("ascii"),
    }
    session = m.restore(entry, backend=_PushingFake())
    client = TestClient(app)
    with client.websocket_connect(f"/terminals/{session.id}/ws") as ws:
        _recv(ws)  # history
        _recv(ws)  # replay end
        ws.send_text(json.dumps({"type": "resize", "cols": 120, "rows": 36}))
        deadline = time.monotonic() + 3.0
        while (session.cols, session.rows) != (120, 36) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert (session.cols, session.rows) == (120, 36)
        # New backend was spawned directly at (120, 36): zero post-restart resize/wiggle!
        assert session.backend.resizes == []
    m.kill_all()


# --------------------------------------------------------------------------- #
# 6. Background folder_check + launch_pane shell readiness wait
# --------------------------------------------------------------------------- #


def test_activity_route_never_blocks_on_slow_folder_check_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", FakeBackend)
    FC.reset()
    started = threading.Event()
    release = threading.Event()

    def slow_snapshot(folder: str):
        started.set()
        release.wait(timeout=5.0)
        return FC.NOT_GIT

    monkeypatch.setattr(FC, "snapshot", slow_snapshot)
    client = TestClient(create_app(str(tmp_path)))
    tid = client.post("/terminals", json={"cwd": str(tmp_path), "agent_cli": "claude"}).json()["id"]
    try:
        # GET /terminals/activity MUST return while slow_snapshot is still blocked!
        resp = client.get("/terminals/activity")
        assert resp.status_code == 200
        assert started.wait(timeout=3.0), "background folder_check worker did not start"
        assert not release.is_set()
    finally:
        release.set()
        FC.wait_pending(timeout=5.0)
        FC.reset()
        client.delete(f"/terminals/{tid}")


def test_wait_for_shell_output_waits_for_real_pid_backend():
    b = _PushingFake()
    b.pid = 4321
    s = TerminalSession(shell="sh", argv=["sh"], backend=b).start()
    try:
        def delayed_prompt():
            time.sleep(0.08)
            b.emit(b"$ ")

        t = threading.Thread(target=delayed_prompt, daemon=True)
        t.start()
        assert term_routes._wait_for_shell_output(s, timeout_s=2.0) is True
        assert s.output_seq > 0
        t.join(timeout=2.0)
    finally:
        s.kill()


# --------------------------------------------------------------------------- #
# 7. _code_view_flag for all 6 CLIs + PATCH claude_session_id + agent_state marks
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("cli", ["claude", "codex", "pi", "opencode", "grok", "agy"])
def test_code_view_flag_supports_all_six_clis(tmp_path, monkeypatch, cli):
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", FakeBackend)
    app = create_app(str(tmp_path))
    s = app.state.platform.terminals.create(
        cwd=str(tmp_path),
        backend=FakeBackend(),
        agent_cli=cli,
        claude_session_id="11111111-2222-4333-8444-555555555555" if cli == "claude" else None,
    )
    s.shell = "pwsh"
    s._ingest(b"Bye!\r\nPS C:\\work> ")
    try:
        row: dict = {}
        term_routes._code_view_flag(app.state.platform, s.info(), row)
        assert row.get("can_open_in_code") is True, f"can_open_in_code missing for {cli}"
    finally:
        app.state.platform.terminals.kill_all()


def test_patch_terminal_records_and_clears_claude_session_id(tmp_path, monkeypatch):
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", FakeBackend)
    client = TestClient(create_app(str(tmp_path)))
    tid = client.post("/terminals", json={"cwd": str(tmp_path)}).json()["id"]
    sid = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
    r = client.patch(f"/terminals/{tid}", json={"agent_cli": "claude", "claude_session_id": sid})
    assert r.status_code == 200
    assert r.json()["claude_session_id"] == sid
    r2 = client.patch(f"/terminals/{tid}", json={"claude_session_id": ""})
    assert r2.status_code == 200
    assert "claude_session_id" not in r2.json()
    client.delete(f"/terminals/{tid}")


@pytest.mark.parametrize(
    "tail,expected_cli",
    [
        ("Welcome to opencode v0.4.1\n> ", "opencode"),
        ("Grok CLI v1.2 — ready\n> ", "grok"),
        ("xai/grok-code-fast\n> ", "grok"),
        ("Antigravity CLI v1.6.1\n> ", "agy"),
        ("agy acp ready\n> ", "agy"),
    ],
)
def test_agent_state_sniffs_opencode_grok_and_agy(tail, expected_cli):
    act = agent_state.classify(tail, cli=None, seen=True, alive=True)
    assert act.cli == expected_cli
    assert act.state is agent_state.AgentState.IDLE


def test_agent_state_marks_do_not_false_positive_on_plain_shell():
    act = agent_state.classify("PS C:\\Users\\VR> echo strategy\nPS C:\\Users\\VR> ", cli=None)
    assert act.cli is None
    assert act.state is agent_state.AgentState.UNKNOWN
