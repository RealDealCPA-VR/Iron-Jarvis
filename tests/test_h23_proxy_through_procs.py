"""H-23: Iron-Proxy's child starts through ``core/procs``, bounded and killed
as a tree, and still outlives a daemon that dies.

H-20's validator found ``IronProxyService._spawn`` calling ``subprocess.Popen``
itself, with ``taskkill /T`` as its stop: a helper whose parent had already
exited sat in no process's tree, so stopping Iron-Proxy left it running. Now
the child comes through ``procs.spawn(outlives_daemon=True)``: its own Job on
Windows (its own session elsewhere), so the stop ends every member at once,
and that Job has no kill-on-close, so a daemon that dies leaves Iron-Proxy for
the next daemon to re-adopt.

The child is the stdlib fake (``tests/fixtures/fake_iron_proxy_v1301.py``);
nothing here reaches a real Iron-Proxy, a real account or ``~/.iron-proxy``.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from iron_jarvis.core import procs
from iron_jarvis.iron_proxy import service as svc_mod
from iron_jarvis.iron_proxy.service import IronProxyService

FIXTURE = Path(__file__).parent / "fixtures" / "fake_iron_proxy_v1301.py"


def _reap(needle: str) -> None:
    """A failed test must not leave a child behind: kill any process whose
    command line names this test's folder."""
    for proc in psutil.process_iter(["cmdline"]):
        try:
            if needle in " ".join(proc.info.get("cmdline") or []):
                proc.kill()
        except (psutil.Error, OSError):
            pass


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("IRON_PROXY_DATA_DIR", str(tmp_path / "ipd"))
    monkeypatch.setenv("IRONJARVIS_IRON_PROXY_NODE", sys.executable)
    monkeypatch.setenv("IRONJARVIS_IRON_PROXY_BUNDLE", str(FIXTURE))
    for k in ("FAKE_IRON_PROXY_EXIT", "FAKE_IRON_PROXY_START_DELAY", "FAKE_IRON_PROXY_HELPER"):
        monkeypatch.delenv(k, raising=False)
    # A hang detector, not a speed bar (the v1301 file's reason).
    monkeypatch.setattr(svc_mod, "START_TIMEOUT_S", 60.0)
    monkeypatch.setattr(svc_mod, "HEALTH_TIMEOUT_S", 30.0)
    monkeypatch.setattr(svc_mod._health, "__defaults__", (30.0,))
    yield
    _reap(str(tmp_path))


def _cfg(tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    return SimpleNamespace(home=home, iron_proxy_enabled=True)


@pytest.mark.timeout(120)
def test_stopping_iron_proxy_ends_its_whole_tree(tmp_path, monkeypatch):
    """A helper Iron-Proxy started, whose parent has already exited (so no
    tree walk from Iron-Proxy finds it), ends when Iron-Proxy is stopped.
    MUTATION (red on Windows): start it with a raw ``subprocess.Popen`` and
    stop it with the plain ``taskkill /T`` (the H-20 shape)."""
    pid_file = tmp_path / "ipd" / "helper.pid"
    monkeypatch.setenv("FAKE_IRON_PROXY_HELPER", str(pid_file))
    s = IronProxyService(_cfg(tmp_path), register=False)
    st = s.start()
    try:
        assert st["running"] is True and st["owned"] is True, st
        # The fake wrote the helper's pid before it listened.
        helper = psutil.Process(int(pid_file.read_text(encoding="utf-8").strip()))
        assert helper.is_running()
        server = psutil.Process(int(s._pid))
        assert helper.pid not in {c.pid for c in server.children(recursive=True)}, (
            "the helper must sit outside Iron-Proxy's process tree for this test to mean anything"
        )
    finally:
        s.stop()
    try:
        helper.wait(timeout=30)
    except psutil.TimeoutExpired:
        pytest.fail("stopping Iron-Proxy left the helper it started running")
    try:
        server.wait(timeout=30)
    except psutil.TimeoutExpired:
        pytest.fail("stopping Iron-Proxy left its server running")


def test_iron_proxy_is_started_through_the_process_door(tmp_path, monkeypatch):
    """The start goes through ``procs.spawn`` with ``outlives_daemon=True``
    at normal priority. MUTATION (red): a raw ``subprocess.Popen`` in
    ``_spawn``, or ``outlives_daemon`` dropped."""
    seen: list[dict] = []
    real = procs.spawn

    def _spy(argv, **kw):
        seen.append({"argv": list(argv), **{k: kw.get(k) for k in ("outlives_daemon", "background")}})
        return real(argv, **kw)

    monkeypatch.setattr(procs, "spawn", _spy)
    s = IronProxyService(_cfg(tmp_path), register=False)
    try:
        assert s.start()["owned"] is True
    finally:
        s.stop()
    assert len(seen) == 1, seen
    assert seen[0]["outlives_daemon"] is True and seen[0]["background"] is False
    assert seen[0]["argv"][-6:] == [
        "serve",
        "--port",
        "0",
        "--data-dir",
        str(tmp_path / "ipd"),
        "--require-auth-for-models",
    ]


_SLEEPER = "import time\nend = time.monotonic() + 120\nwhile time.monotonic() < end:\n    time.sleep(0.5)\n"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Jobs")
@pytest.mark.parametrize("outlives", [True, False])
def test_an_outliving_job_leaves_its_child_when_the_daemon_lets_go(tmp_path, outlives):
    """The daemon dying closes its last handle on the Job. ``outlives_daemon``:
    the child keeps running (the next daemon re-adopts Iron-Proxy); a normal
    child dies with the handle. ``release`` closes the handle exactly as a
    dying daemon does. MUTATION (red): give the outliving Job kill-on-close."""
    proc = procs.spawn([sys.executable, "-c", _SLEEPER, str(tmp_path)], background=False,
                       outlives_daemon=outlives, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        job = procs._job_of(proc)
        assert job is not None and job.kill_on_close is (not outlives)
        procs.release(proc)
        assert job.closed is True and getattr(job, "kept", False) is False
        try:
            proc.wait(timeout=2)
            died = True
        except subprocess.TimeoutExpired:
            died = False
        assert died is (not outlives)
    finally:
        _reap(str(tmp_path))


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Jobs")
def test_kill_tree_ends_an_outliving_job_whole(tmp_path):
    """``kill_tree`` on an ``outlives_daemon`` child ends every member, a
    window program too (``pythonw`` is one), never the keep-windows sweep that
    spares window programs. MUTATION (red): treat it as a keep-windows Job."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.is_file():
        pytest.skip("no pythonw beside this interpreter")
    proc = procs.spawn([str(pythonw), "-c", _SLEEPER, str(tmp_path)], background=False,
                       outlives_daemon=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        members = procs._job_of(proc).member_pids()
        assert proc.pid in members, members
        procs.kill_tree(proc)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pytest.fail("kill_tree left the Iron-Proxy Job's window program running")
        for pid in members:
            try:
                psutil.Process(pid).wait(timeout=30)
            except psutil.NoSuchProcess:
                pass
            except psutil.TimeoutExpired:
                pytest.fail(f"kill_tree left member {pid} running")
    finally:
        procs.release(proc)
        _reap(str(tmp_path))
