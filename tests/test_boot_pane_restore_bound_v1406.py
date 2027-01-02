"""v1.406.0 part 6: a pane whose shell never starts must not hold the boot.

THE USER BUG, read off the packaged app's own logs (2026-10-27/28): on 5 of
11 first starts after an update the daemon sat in the lifespan after
"Waiting for application startup" until the desktop killed it at 90 s.
v1.400.4's BootWatch named the step every time it was running:
``rehydrate_terminals``, the boot thread in ``rehydrate`` waiting on the
restore pool, and EVERY ``pane-restore_N`` thread inside
``backend._spawn`` -> ``CreateProcessW`` (the WindowsApps ``pwsh.EXE`` alias
under ConPTY). Windows never returned the call; the restart that followed
started in 2 s.

These pins stand in for that call with a backend whose ``start`` blocks
until the test releases it, and check the boot waits at most
``RESTORE_WAIT_S``, the stuck pane is kept (snapshot + listing), and it opens
the moment its shell starts.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.terminals import TerminalManager
from iron_jarvis.terminals import manager as term_mgr
from iron_jarvis.terminals.backend import FakeBackend

STUCK = "stuck-shell"


class _Gate:
    """Holds every spawn of the STUCK shell until released."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.entered = threading.Event()


def _backend_factory(gate: _Gate, start_lag_s: float = 0.0):
    class _MaybeStuck(FakeBackend):
        def start(self, argv, cwd, env, cols, rows):  # noqa: D401 — test double
            if argv and argv[0] == STUCK:
                gate.entered.set()
                gate.release.wait(30)
            elif start_lag_s:
                time.sleep(start_lag_s)  # a loaded runner: a real wait, never a faster one
            return super().start(argv, cwd, env, cols, rows)

    return lambda: _MaybeStuck()


#: How long the boot waits when every restore must END inside it. Only a RED
#: run reaches it: the join returns the moment the restores end. The short
#: 0.5 s is for a boot with a pane STUCK on purpose, which reads what it left
#: over once its shell panes opened (:func:`_rehydrate_leaving_stuck`): on a
#: loaded runner a shell can open a moment after such a boot (the same race
#: failed tests.yml run 49273193593 once, in test_restore_give_up_v14181.py).
_BOUND_S = 60.0
#: A start on that loaded runner (a real wait, longer than the short one).
_SLOW_START_S = 0.7


def _entries(tmp_path: Path, shells: list[str]) -> list[dict]:
    return [
        {
            "id": f"term_b6_{i}",
            "shell": shell,
            "argv": [shell],
            "cwd": str(tmp_path),
            "cols": 80,
            "rows": 24,
        }
        for i, shell in enumerate(shells)
    ]


def _manager(
    tmp_path: Path,
    monkeypatch,
    gate: _Gate,
    shells: list[str],
    *,
    wait_s: float = 0.5,
    start_lag_s: float = 0.0,
) -> tuple[TerminalManager, list[dict]]:
    monkeypatch.setattr(
        "iron_jarvis.terminals.session.default_backend", _backend_factory(gate, start_lag_s)
    )
    monkeypatch.setattr(term_mgr, "RESTORE_WAIT_S", wait_s)
    fake_shells = [
        {"name": s, "argv": [s], "label": s}
        for s in dict.fromkeys(["sh", STUCK, *shells])
    ]
    monkeypatch.setattr("iron_jarvis.terminals.shells.available_shells", lambda: list(fake_shells))
    sp = tmp_path / "terminals.json"
    entries = _entries(tmp_path, shells)
    sp.write_text(json.dumps({"terminals": entries}), encoding="utf-8")
    m = TerminalManager(state_path=sp)
    m._pty_ok = True  # skip the first-spawn liveness verify; not what this pins
    return m, entries


#: How long a read of the saved list is tried again while the manager replaces
#: the file (reached only by a file that never becomes readable: a broken run).
_READABLE_S = 10.0


def _saved_ids(path: Path) -> list[str]:
    """The saved list's ids. The manager REPLACES this file from its own
    threads (a late pane registers, the snapshot loop), and on Windows a file
    being replaced cannot be opened for that instant: one read here met a
    replace on a runner ("Permission denied", Tests 45836967812) and the test
    passed only on its retry. A read that meets a replace is read again."""
    end = time.monotonic() + _READABLE_S
    while True:
        try:
            text = path.read_text(encoding="utf-8")
            break
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.01)
    return [e["id"] for e in json.loads(text)["terminals"]]


def test_a_read_of_the_saved_list_that_meets_a_replace_is_read_again(tmp_path, monkeypatch):
    path = tmp_path / "terminals.json"
    path.write_text(json.dumps({"terminals": [{"id": "term_a"}]}), encoding="utf-8")
    real = Path.read_text
    busy = [PermissionError(13, "Permission denied"), PermissionError(13, "Permission denied")]

    def read_text(self, *a, **kw):
        if self == path and busy:
            raise busy.pop()
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", read_text)
    assert _saved_ids(path) == ["term_a"] and busy == []


def _until(cond, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _rehydrate_leaving_stuck(m: TerminalManager, entries: list[dict], shells_at: list[int]) -> tuple[int, float]:
    """``m.rehydrate()`` for a boot that leaves a STUCK pane over, then wait
    until the shell panes at ``shells_at`` have opened and their restore
    threads are done (a shell that opens after the boot registers, logs and
    saves on its own thread). Returns what ``rehydrate`` returned and how long
    IT took (the wait for the shells is not counted)."""
    before = set(threading.enumerate())
    t0 = time.monotonic()
    restored = m.rehydrate()
    took = time.monotonic() - t0
    names = {f"pane-restore_{i}" for i in shells_at}

    def _opened() -> bool:
        if any(m.get(entries[i]["id"]) is None for i in shells_at):
            return False
        return not any(t.name in names and t not in before for t in threading.enumerate())

    assert _until(_opened), "a shell pane never opened"
    return restored, took


@pytest.mark.parametrize("start_lag_s", [0.0, _SLOW_START_S], ids=["starts-at-once", "each-start-is-slow"])
def test_a_stuck_pane_does_not_hold_the_boot_and_opens_when_its_shell_starts(
    tmp_path, monkeypatch, start_lag_s
):
    gate = _Gate()
    m, entries = _manager(tmp_path, monkeypatch, gate, ["sh", STUCK], start_lag_s=start_lag_s)
    stuck_id, ok_id = entries[1]["id"], entries[0]["id"]
    try:
        restored, took = _rehydrate_leaving_stuck(m, entries, [0])
        assert gate.entered.is_set(), "the stuck spawn never ran"
        # The boot waited the bound, not for the stuck shell.
        assert took < 3.0, f"rehydrate waited {took:.1f} s for a shell that never started"
        # The shell opened with the boot, or a moment after it on a loaded runner.
        assert restored in (0, 1)
        assert m.get(ok_id) is not None
        assert m.get(stuck_id) is None
        assert m.restoring_ids() == [stuck_id]
        # The stuck pane is still the user's pane: every snapshot keeps it.
        assert _saved_ids(m.state_path) == [ok_id, stuck_id]
        m.snapshot()
        assert _saved_ids(m.state_path) == [ok_id, stuck_id]
        # Its slot stays reserved while it starts (the cap still counts it).
        assert m._reserved == 1

        gate.release.set()
        assert _until(lambda: m.get(stuck_id) is not None), "the late pane never registered"
        assert _until(lambda: m.restoring_ids() == [])
        assert m._reserved == 0
        assert _until(lambda: sorted(_saved_ids(m.state_path)) == sorted([ok_id, stuck_id]))
        assert m.get(stuck_id).alive
    finally:
        gate.release.set()
        m.kill_all()


def test_one_stuck_pane_alone_is_bounded_too(tmp_path, monkeypatch):
    """A single entry used to restore inline on the boot thread — the same
    CreateProcessW hang with nothing to bound it."""
    gate = _Gate()
    m, entries = _manager(tmp_path, monkeypatch, gate, [STUCK])
    try:
        t0 = time.monotonic()
        assert m.rehydrate() == 0
        assert time.monotonic() - t0 < 3.0
        assert m.restoring_ids() == [entries[0]["id"]]
    finally:
        gate.release.set()
        m.kill_all()


def test_restore_threads_are_daemon_threads_so_a_stuck_spawn_cannot_hang_exit(tmp_path, monkeypatch):
    """concurrent.futures workers are joined at interpreter exit: a pool
    worker stuck in CreateProcessW would hang the daemon's own shutdown."""
    gate = _Gate()
    m, _entries_ = _manager(tmp_path, monkeypatch, gate, [STUCK, STUCK])
    try:
        m.rehydrate()
        stuck = [t for t in threading.enumerate() if t.name.startswith("pane-restore")]
        assert stuck, "no restore thread is still running"
        assert all(t.daemon for t in stuck), [(t.name, t.daemon) for t in stuck]
    finally:
        gate.release.set()
        m.kill_all()


def test_a_pane_that_starts_after_shutdown_began_is_closed_not_registered(tmp_path, monkeypatch):
    gate = _Gate()
    m, entries = _manager(tmp_path, monkeypatch, gate, [STUCK])
    stuck_id = entries[0]["id"]
    m.rehydrate()
    # v1.418.1 (review, moved on purpose): the late finisher no longer takes
    # the pane out of `restoring` once shutdown began (the shutdown snapshot
    # may not have read the tables yet), so "restoring is empty" is no longer
    # the sign that it ran. Wait for the finisher itself.
    finished = threading.Event()
    real_finish = m._finish_late_restore

    def _finish(*a, **kw):
        try:
            return real_finish(*a, **kw)
        finally:
            finished.set()

    m._finish_late_restore = _finish  # type: ignore[method-assign]
    m.kill_all()
    # The shutdown snapshot kept the entry for the next boot.
    assert _saved_ids(m.state_path) == [stuck_id]
    gate.release.set()
    assert finished.wait(15), "the late restore never finished"
    assert m.get(stuck_id) is None
    # ...and nothing it did afterwards dropped the pane from the snapshot.
    assert _saved_ids(m.state_path) == [stuck_id]


@pytest.mark.parametrize("start_lag_s", [0.0, _SLOW_START_S], ids=["starts-at-once", "each-start-is-slow"])
def test_a_late_pane_that_opens_just_before_shutdown_cannot_wipe_the_shutdown_snapshot(
    tmp_path, monkeypatch, start_lag_s
):
    """Review (v1.406.0 part 6): a late restore registers its pane and THEN
    persists. When the shutdown's ``kill_all`` runs between the two, the
    shutdown snapshot holds every pane -- and the late thread's snapshot, taken
    after the kill, saw no live pane and wrote an EMPTY index over it: every
    pane lost on the next boot. Once shutdown began, only its own (inline)
    snapshot may write."""
    gate = _Gate()
    m, entries = _manager(tmp_path, monkeypatch, gate, ["sh", STUCK], start_lag_s=start_lag_s)
    ok_id, stuck_id = entries[0]["id"], entries[1]["id"]
    # The shell is done first (on a loaded runner it opens after the boot,
    # and its own "opened after the boot" line must not be the one held).
    _rehydrate_leaving_stuck(m, entries, [0])
    real_log = term_mgr.log
    in_between = threading.Event()
    go_on = threading.Event()

    class _HoldingLog:
        def __getattr__(self, name):
            return getattr(real_log, name)

        def info(self, msg, *a, **kw):
            if "after the boot stopped waiting" in str(msg):
                in_between.set()
                go_on.wait(10)
            return real_log.info(msg, *a, **kw)

    monkeypatch.setattr(term_mgr, "log", _HoldingLog())
    late = [t for t in threading.enumerate() if t.name.startswith("pane-restore")]
    try:
        gate.release.set()
        assert in_between.wait(10), "the late restore never registered"
        assert m.get(stuck_id) is not None
        m.kill_all()  # the shutdown lands between registering and persisting
        assert _saved_ids(m.state_path) == [ok_id, stuck_id]
    finally:
        go_on.set()
        gate.release.set()
        for t in late:
            t.join(10)
    assert _saved_ids(m.state_path) == [ok_id, stuck_id], "the late persist wiped the shutdown snapshot"


@pytest.mark.parametrize("start_lag_s", [0.0, _SLOW_START_S], ids=["starts-at-once", "each-start-is-slow"])
def test_a_pane_that_starts_in_time_is_registered_with_the_boot(tmp_path, monkeypatch, start_lag_s):
    """Control: nothing stuck = every pane is registered before rehydrate
    returns, exactly as before (one snapshot, snapshot order). The boot waits
    for them (`_BOUND_S`), so a slow start is still in time."""
    gate = _Gate()
    m, entries = _manager(
        tmp_path, monkeypatch, gate, ["sh", "sh"], wait_s=_BOUND_S, start_lag_s=start_lag_s
    )
    try:
        assert m.rehydrate() == 2
        assert m.restoring_ids() == []
        assert [s["id"] for s in m.list()] == [e["id"] for e in entries]
        assert m._reserved == 0
    finally:
        m.kill_all()


@pytest.mark.timeout(120)
def test_the_daemon_finishes_starting_while_a_pane_shell_is_stuck(tmp_path, monkeypatch):
    """The user's bug end to end: the lifespan must not wait on the stuck
    shell, GET /terminals names it as restoring, and it joins the list once
    its shell starts. The gate opens by itself after HOLD_S, so code that
    waits for it shows up as a slow start rather than a hang."""
    from iron_jarvis.daemon.app import create_app

    hold_s = 8.0
    gate = _Gate()
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", _backend_factory(gate))
    monkeypatch.setattr(term_mgr, "RESTORE_WAIT_S", 2.0)
    monkeypatch.setattr(term_mgr, "LAZY_REHYDRATE", False)
    monkeypatch.setattr(
        "iron_jarvis.terminals.shells.available_shells",
        lambda: [
            {"name": "sh", "argv": ["sh"], "label": "sh"},
            {"name": STUCK, "argv": [STUCK], "label": STUCK},
        ],
    )
    home = tmp_path / ".ironjarvis"
    home.mkdir()
    entries = _entries(tmp_path, ["sh", STUCK])
    (home / "terminals.json").write_text(json.dumps({"terminals": entries}), encoding="utf-8")
    opener = threading.Timer(hold_s, gate.release.set)
    opener.daemon = True
    app = create_app(str(tmp_path))
    try:
        opener.start()
        t0 = time.monotonic()
        with TestClient(app) as client:
            started = time.monotonic() - t0
            assert gate.entered.is_set()
            assert started < hold_s - 2, (
                f"startup took {started:.1f} s: the lifespan waited for the stuck pane shell"
            )
            # The shell opened with the boot, or a moment after it on a loaded
            # runner (the boot waits a real 2 s); the stuck one is reopening.
            def _shell_open() -> bool:
                b = client.get("/terminals").json()
                return [t["id"] for t in b["terminals"]] == [entries[0]["id"]] and b.get(
                    "restoring"
                ) == [entries[1]["id"]]

            # (read before the gate opens by itself)
            left = hold_s - 1 - (time.monotonic() - t0)
            assert _until(_shell_open, max(0.0, left)), client.get("/terminals").json()
            gate.release.set()

            def _both() -> bool:
                b = client.get("/terminals").json()
                return len(b["terminals"]) == 2 and "restoring" not in b

            assert _until(_both, 15), client.get("/terminals").json()
    finally:
        gate.release.set()
        opener.cancel()


def test_the_listing_is_unchanged_when_nothing_is_restoring(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    gate = _Gate()
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", _backend_factory(gate))
    with TestClient(create_app(str(tmp_path))) as client:
        assert client.get("/terminals").json() == {"terminals": []}


# --------------------------------------------------------------------------- #
# The first-spawn verify ends when the console has spoken (v1.406.0 part 6)   #
# --------------------------------------------------------------------------- #
class _Pushing(FakeBackend):
    """Pushes output like the raw ConPTY's reader thread."""

    pushes_output = True
    speaks = True

    def __init__(self) -> None:
        super().__init__()
        self._on_output = None

    def set_output_handler(self, on_output, on_eof=None) -> None:
        self._on_output = on_output

    def start(self, argv, cwd, env, cols, rows):
        super().start(argv, cwd, env, cols, rows)
        if self.speaks and self._on_output is not None:
            threading.Thread(target=self._on_output, args=(b"\x1b[1t\x1b[c",), daemon=True).start()

    def read_nonblocking(self, max_bytes: int = 65536) -> bytes:
        return b""


class _Silent(_Pushing):
    speaks = False


def _timed_spawn(tmp_path, monkeypatch, backend_cls) -> tuple[float, TerminalManager]:
    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", lambda: backend_cls())
    m = TerminalManager(state_path=None)
    t0 = time.monotonic()
    s = m._spawn(str(tmp_path), "sh", ["sh"], 80, 24, None, None)
    took = time.monotonic() - t0
    s.kill()
    return took, m


def test_a_console_that_has_spoken_is_trusted_without_the_full_wait(tmp_path, monkeypatch):
    took, m = _timed_spawn(tmp_path, monkeypatch, _Pushing)
    assert m._pty_ok is True
    assert took < term_mgr._PTY_VERIFY_SECONDS / 2, f"verify still waited {took:.2f} s"


def test_a_silent_pushing_console_still_gets_the_full_wait(tmp_path, monkeypatch):
    took, m = _timed_spawn(tmp_path, monkeypatch, _Silent)
    assert m._pty_ok is True
    assert took >= term_mgr._PTY_VERIFY_SECONDS * 0.9


def test_a_polled_backend_still_gets_the_full_wait(tmp_path, monkeypatch):
    took, m = _timed_spawn(tmp_path, monkeypatch, FakeBackend)
    assert m._pty_ok is True
    assert took >= term_mgr._PTY_VERIFY_SECONDS * 0.9


def test_a_shell_that_dies_still_falls_back_to_the_pipe_shell(tmp_path, monkeypatch):
    class _Dies(_Silent):
        def start(self, argv, cwd, env, cols, rows):
            super().start(argv, cwd, env, cols, rows)
            threading.Timer(0.1, self.kill).start()

    monkeypatch.setattr("iron_jarvis.terminals.session.default_backend", lambda: _Dies())
    m = TerminalManager(state_path=None)
    s = m._spawn(str(tmp_path), "sh", ["sh"], 80, 24, None, None)
    try:
        assert m._pty_ok is False
        assert getattr(s, "degraded", False) is True
    finally:
        s.kill()
