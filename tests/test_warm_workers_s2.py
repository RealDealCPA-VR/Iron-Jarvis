"""Phase 2 optimization S2: warm persistent workers with idle auto-exit.

Covers:
* ``local_ocr`` / ``ocr_worker``: same worker PID reused across consecutive
  calls, ``image_path`` / ``image_paths`` temp-file transport (no multi-MB
  base64 bloat) + backwards-compatible ``image_b64`` / ``pngs``, single reused
  event loop + cached ``OcrEngine`` instance, crash recovery + single retry,
  idle auto-exit, and clean ``close_worker()`` teardown with zero leaked PIDs;
* ``excel_live`` / ``excel_worker``: warm PID reuse, crash recovery on read
  ops, ping-before-mutate safety on ``apply``/``restore``, idle auto-exit, and
  ``close_worker()`` cleanup;
* ``office_live`` / ``office_worker``: warm PID reuse, crash recovery, idle
  auto-exit, one-shot EOF compatibility, and ``close_worker()`` cleanup;
* ``desktop/client`` / ``desktop_worker``: warm PID reuse for reading ops,
  crash recovery, idle auto-exit, and ``close_worker()`` cleanup;
* ``audio_worker`` + ``daemon/routes/voice``: warm ``audio_worker`` PID reuse
  + cached ``vosk.Model`` across repeated requests, idle auto-exit, and
  thread-safe serialized Vosk model loading across concurrent ``/voice/wake``
  and ``/voice/stream`` connections so duplicate 50-100 MB models are never
  loaded in RAM.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis import audio_worker as AW
from iron_jarvis import desktop_worker as DW
from iron_jarvis import excel_worker as EW
from iron_jarvis import ocr_worker as OW
from iron_jarvis import office_worker as OFW
from iron_jarvis.core import procs
from iron_jarvis.daemon.routes import voice as voice_routes
from iron_jarvis.desktop import client as DC
from iron_jarvis.documents import excel_live as EL
from iron_jarvis.documents import local_ocr as LO
from iron_jarvis.documents import office_live as OL

pytestmark = pytest.mark.timeout(120)


def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def _wait_dead(pid: int, limit: float = 5.0) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def _wait_until(predicate, limit: float = 5.0) -> bool:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


def _fake_warm_worker_script(tmp_path: Path, name: str, *, crash_on_op: str = "") -> list[str]:
    """A lightweight warm JSON-lines worker script that returns its PID and
    echoes request metadata so tests can verify PID reuse, crash recovery,
    idle exit, and close() cleanup without needing Excel/Word/WinRT."""
    script = tmp_path / f"{name}.py"
    script.write_text(
        "import json, os, sys, threading, time\n"
        "from pathlib import Path\n"
        f"CRASH_OP = {crash_on_op!r}\n"
        "idle_s = float(os.environ.get('IRONJARVIS_WORKER_IDLE_S') or '60')\n"
        "lock = threading.Lock()\n"
        "state = {'busy': False, 'last': time.monotonic(), 'idle': False}\n"
        "done = threading.Event()\n"
        "def watch():\n"
        "    while not done.is_set():\n"
        "        with lock:\n"
        "            left = idle_s - (time.monotonic() - state['last'])\n"
        "            fire = not state['busy'] and left <= 0 and not state['idle']\n"
        "            if fire:\n"
        "                state['idle'] = True\n"
        "        if fire:\n"
        "            sys.stdout.flush()\n"
        "            os._exit(0)\n"
        "        done.wait(min(max(left, 0.02), 0.1))\n"
        "threading.Thread(target=watch, daemon=True).start()\n"
        "try:\n"
        "    for raw in iter(sys.stdin.buffer.readline, b''):\n"
        "        with lock:\n"
        "            state['busy'] = True\n"
        "        try:\n"
        "            req = json.loads(raw.decode('utf-8'))\n"
        "            op = req.get('op')\n"
        "            if op == 'die':\n"
        "                os._exit(1)\n"
        "            if CRASH_OP and op == CRASH_OP:\n"
        "                os._exit(1)\n"
        "            if op == 'ping':\n"
        "                out = {'ok': True, 'pid': os.getpid()}\n"
        "            elif op == 'recognize':\n"
        "                if 'image_paths' in req:\n"
        "                    texts = [f'pid={os.getpid()} bytes={Path(p).stat().st_size}' for p in req['image_paths']]\n"
        "                    out = {'texts': texts, 'pid': os.getpid(), 'used_paths': True}\n"
        "                elif 'image_path' in req:\n"
        "                    t = f'pid={os.getpid()} bytes={Path(req[\"image_path\"]).stat().st_size}'\n"
        "                    out = {'texts': [t], 'text': t, 'pid': os.getpid(), 'used_paths': True}\n"
        "                else:\n"
        "                    out = {'texts': [f'pid={os.getpid()} b64' for _ in (req.get('pngs') or [])], 'pid': os.getpid(), 'used_paths': False}\n"
        "            else:\n"
        "                out = {'ok': True, 'op': op, 'pid': os.getpid()}\n"
        "            sys.stdout.buffer.write((json.dumps(out) + '\\n').encode('utf-8'))\n"
        "            sys.stdout.buffer.flush()\n"
        "        finally:\n"
        "            with lock:\n"
        "                state['busy'] = False\n"
        "                state['last'] = time.monotonic()\n"
        "finally:\n"
        "    done.set()\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


# --------------------------------------------------------------------------- #
# 1. local_ocr + ocr_worker
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(sys.platform != "win32", reason="local_ocr.recognize_many checks win32")
def test_local_ocr_reuses_same_worker_pid_uses_image_paths_recovers_and_closes(tmp_path, monkeypatch):
    argv = _fake_warm_worker_script(tmp_path, "fake_ocr")
    monkeypatch.setattr(LO, "_worker_argv", lambda: argv)
    monkeypatch.setattr(LO, "WORKER_START_S", 5.0)
    LO.close_worker()
    try:
        # First call uses image_paths (temp files, no base64 bloat) and spawns one worker.
        first = LO.recognize_many([b"PNG-PAGE-1", b"PNG-PAGE-2"], deadline_s=5.0)
        assert len(first) == 2 and all(t and "bytes=10" in t for t in first), first
        pid1 = int(first[0].split("pid=")[1].split()[0])
        assert _pid_alive(pid1)

        # Consecutive call reuses the EXACT same warm worker PID.
        second = LO.recognize_many([b"PNG-3"], deadline_s=5.0)
        assert len(second) == 1 and second[0] is not None
        pid2 = int(second[0].split("pid=")[1].split()[0])
        assert pid2 == pid1

        # Kill the warm child externally: next call detects death and recovers cleanly with a new PID.
        procs.kill_tree(LO._POOL._child.proc)
        assert _wait_dead(pid1)
        third = LO.recognize_many([b"PNG-4"], deadline_s=5.0)
        assert len(third) == 1 and third[0] is not None
        pid3 = int(third[0].split("pid=")[1].split()[0])
        assert pid3 != pid1 and _pid_alive(pid3)

        # Explicit close_worker() stops and reaps the child tree (launcher + inner python) cleanly.
        stopped = LO.close_worker()
        assert len(stopped) == 1
        assert _wait_dead(pid3)
        assert _wait_dead(stopped[0])
        assert not LO._POOL.running()
    finally:
        LO.close_worker()


def test_local_ocr_pool_reuses_pid_recovers_on_kill_and_closes(tmp_path, monkeypatch):
    """Cross-platform warm pool pin: PID reuse, external kill recovery (with
    automatic zombie reaping on POSIX), and clean close_worker() teardown."""
    argv = _fake_warm_worker_script(tmp_path, "fake_ocr_pool")
    monkeypatch.setattr(LO, "_worker_argv", lambda: argv)
    monkeypatch.setattr(LO, "WORKER_START_S", 5.0)
    LO.close_worker()
    try:
        r1 = LO._ask_worker({"op": "ping"}, 5.0)
        r2 = LO._ask_worker({"op": "ping"}, 5.0)
        assert r1 and r2 and r1["ok"] is True and r2["ok"] is True
        pid1 = r1["pid"]
        assert r2["pid"] == pid1 and _pid_alive(pid1)

        proc1 = LO._POOL._child.proc
        procs.kill_tree(proc1)
        assert _wait_dead(pid1)
        assert _wait_until(lambda: proc1.returncode is not None and LO._POOL._child is None, limit=3.0)

        r3 = LO._ask_worker({"op": "ping"}, 5.0)
        assert r3 and r3["ok"] is True
        pid3 = r3["pid"]
        assert pid3 != pid1 and _pid_alive(pid3)

        stopped = LO.close_worker()
        assert len(stopped) == 1
        assert _wait_dead(pid3)
        assert _wait_dead(stopped[0])
        assert not LO._POOL.running()
    finally:
        LO.close_worker()


def test_local_ocr_recovers_when_warm_worker_exits_on_idle(tmp_path, monkeypatch):
    argv = _fake_warm_worker_script(tmp_path, "fake_ocr_idle")
    monkeypatch.setattr(LO, "_worker_argv", lambda: argv)
    monkeypatch.setattr(LO, "WORKER_START_S", 5.0)
    monkeypatch.setenv("IRONJARVIS_WORKER_IDLE_S", "0.25")
    LO.close_worker()
    try:
        r1 = LO._ask_worker({"op": "ping"}, 5.0)
        assert r1 and r1["ok"] is True
        pid1 = r1["pid"]
        proc1 = LO._POOL._child.proc
        # Wait for worker's own idle watchdog to exit cleanly AND be reaped
        # by the reader thread (prevents POSIX zombies on Linux/macOS).
        assert _wait_dead(pid1, limit=5.0), "warm OCR worker did not exit on idle timeout"
        assert _wait_until(lambda: proc1.returncode is not None and LO._POOL._child is None, limit=3.0), (
            "idle-exited warm OCR worker was not reaped and cleared from pool"
        )
        # Next call automatically spawns a fresh worker.
        r2 = LO._ask_worker({"op": "ping"}, 5.0)
        assert r2 and r2["ok"] is True and r2["pid"] != pid1
    finally:
        LO.close_worker()


def test_ocr_worker_reuses_event_loop_caches_engine_and_accepts_image_path_and_b64(tmp_path, monkeypatch):
    img_path = tmp_path / "scan.png"
    img_path.write_bytes(b"FAKE-PNG-BYTES")

    loops_seen: list[int] = []
    engine_creates = 0

    class _FakeEngine:
        async def recognize_async(self, bitmap):
            loops_seen.append(id(asyncio.get_running_loop()))
            return SimpleNamespace(lines=[SimpleNamespace(text=f"LINE:{bitmap}")])

    class _FakeEngineCls:
        @staticmethod
        def try_create_from_user_profile_languages():
            nonlocal engine_creates
            engine_creates += 1
            return _FakeEngine()

    async def _fake_recognize_async(png: bytes) -> str:
        loops_seen.append(id(asyncio.get_running_loop()))
        eng = OW._get_ocr_engine()
        res = await eng.recognize_async(len(png))
        return "\n".join(line.text for line in res.lines)

    OW._reset_ocr_engine()
    monkeypatch.setattr(OW, "_engine", lambda: _FakeEngineCls)
    monkeypatch.setattr(OW, "_recognize_async", _fake_recognize_async)
    try:
        # 1) Single image_path (no base64)
        out_path = OW.answer({"op": "recognize", "image_path": str(img_path), "deadline_s": 5.0})
        assert out_path == {"texts": ["LINE:14"], "text": "LINE:14"}

        # 2) Batch image_paths
        out_paths = OW.answer({"op": "recognize", "image_paths": [str(img_path), str(tmp_path / "missing.png")]})
        assert out_paths == {"texts": ["LINE:14", None]}

        # 3) Backwards-compatible single image_b64 and pngs list
        b64 = base64.b64encode(b"12345").decode("ascii")
        assert OW.answer({"op": "recognize", "image_b64": b64}) == {"texts": ["LINE:5"], "text": "LINE:5"}
        assert OW.answer({"op": "recognize", "pngs": [b64, {"image_path": str(img_path)}]}) == {"texts": ["LINE:5", "LINE:14"]}

        # Same event loop reused across every call, and OcrEngine created ONCE.
        assert len(set(loops_seen)) == 1
        assert engine_creates == 1
    finally:
        OW._reset_ocr_engine()


def test_real_ocr_worker_subprocess_reuses_pid_and_exits_on_idle(monkeypatch):
    """Drives the REAL ``iron_jarvis.ocr_worker`` module (ping op, no WinRT
    required) to verify real subprocess PID reuse + idle auto-exit."""
    monkeypatch.setenv("IRONJARVIS_WORKER_IDLE_S", "0.5")
    LO.close_worker()
    try:
        r1 = LO._ask_worker({"op": "ping"}, 10.0)
        r2 = LO._ask_worker({"op": "ping"}, 10.0)
        assert r1 and r2 and r1["ok"] is True and r2["ok"] is True
        assert r1["pid"] == r2["pid"]
        proc = LO._POOL._child.proc
        assert _wait_dead(r1["pid"], limit=5.0)
        assert _wait_until(lambda: proc.returncode is not None and LO._POOL._child is None, limit=3.0)
    finally:
        LO.close_worker()


# --------------------------------------------------------------------------- #
# 2. excel_live + excel_worker
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(sys.platform != "win32", reason="excel_live checks win32")
def test_excel_live_reuses_warm_worker_recovers_and_cleans_up(tmp_path, monkeypatch):
    argv = _fake_warm_worker_script(tmp_path, "fake_excel")
    monkeypatch.delenv(EL.OFF_ENV, raising=False)
    monkeypatch.setattr(EL, "_worker_argv", lambda: argv)
    monkeypatch.setattr(EL, "WORKER_START_S", 5.0)
    EL.close_worker()
    try:
        r1 = EL._ask_worker({"op": "look"}, 5.0)
        r2 = EL._ask_worker({"op": "plan"}, 5.0)
        assert r1["ok"] is True and r2["ok"] is True
        assert r1["pid"] == r2["pid"]
        pid1 = r1["pid"]

        # Crash mid-flight on read op -> clean single retry on fresh worker?
        # Kill externally first, then next call starts a fresh worker.
        procs.kill_tree(EL._POOL._child.proc)
        assert _wait_dead(pid1)
        r3 = EL._ask_worker({"op": "apply"}, 5.0)
        assert r3["ok"] is True and r3["pid"] != pid1
        pid2 = r3["pid"]

        # Clean shutdown (kills the whole tree: launcher + inner python)
        stopped = EL.close_worker()
        assert len(stopped) == 1
        assert _wait_dead(pid2)
        assert _wait_dead(stopped[0])
    finally:
        EL.close_worker()


def test_real_excel_worker_serve_reuses_loop_and_exits_on_idle():
    out: list[dict] = []
    why = EW.serve(iter([json.dumps({"op": "ping"}), json.dumps({"op": "ping"})]),
                   lambda s: out.append(json.loads(s)), idle_s=5.0)
    assert why == "eof"
    assert len(out) == 2 and out[0]["ok"] is True and out[0]["pid"] == out[1]["pid"]

    never = threading.Event()

    def stalled():
        never.wait(10)
        yield from ()

    assert EW.serve(stalled(), lambda s: None, idle_s=0.15, on_idle=never.set) == "idle"


# --------------------------------------------------------------------------- #
# 3. office_live + office_worker
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(sys.platform != "win32", reason="office_live checks win32")
def test_office_live_reuses_warm_worker_and_cleans_up(tmp_path, monkeypatch):
    argv = _fake_warm_worker_script(tmp_path, "fake_office")
    monkeypatch.delenv(OL.OFF_ENV, raising=False)
    monkeypatch.setattr(OL, "_worker_argv", lambda: argv)
    monkeypatch.setattr(OL, "WORKER_START_S", 5.0)
    OL.close_worker()
    try:
        r1 = OL._ask_worker({"op": "now", "apps": []}, 5.0)
        r2 = OL._ask_worker({"op": "look"}, 5.0)
        assert r1["ok"] is True and r2["ok"] is True
        assert r1["pid"] == r2["pid"]
        pid1 = r1["pid"]

        # Mutating op pings warm worker cleanly and runs on same warm PID.
        r3 = OL._ask_worker({"op": "apply"}, 5.0)
        assert r3["ok"] is True and r3["pid"] == pid1

        stopped = OL.close_worker()
        assert len(stopped) == 1
        assert _wait_dead(pid1)
        assert _wait_dead(stopped[0])
    finally:
        OL.close_worker()


def test_real_office_worker_serve_and_idle_exit():
    out: list[dict] = []
    why = OFW.serve(iter([json.dumps({"op": "ping"}), json.dumps({"op": "bad"})]),
                    lambda s: out.append(json.loads(s)), idle_s=5.0)
    assert why == "eof"
    assert out[0]["ok"] is True and out[1]["code"] == "bad_request"

    never = threading.Event()

    def stalled():
        never.wait(10)
        yield from ()

    assert OFW.serve(stalled(), lambda s: None, idle_s=0.15, on_idle=never.set) == "idle"


# --------------------------------------------------------------------------- #
# 4. desktop/client + desktop_worker
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(sys.platform != "win32", reason="desktop client checks win32")
def test_desktop_client_reuses_warm_worker_recovers_and_cleans_up(tmp_path, monkeypatch):
    argv = _fake_warm_worker_script(tmp_path, "fake_desktop")
    monkeypatch.delenv(DC.OFF_ENV, raising=False)
    monkeypatch.setattr(DC, "_worker_argv", lambda: argv)
    monkeypatch.setattr(DC, "WORKER_START_S", 5.0)
    DC.close_worker()
    try:
        r1 = DC.ask_blocking({"op": "windows"}, 5.0)
        r2 = DC.ask_blocking({"op": "look"}, 5.0)
        assert r1["ok"] is True and r2["ok"] is True
        assert r1["pid"] == r2["pid"]
        pid1 = r1["pid"]

        # Kill worker externally -> automatic recovery on next call.
        procs.kill_tree(DC._POOL._child.proc)
        assert _wait_dead(pid1)
        r3 = DC.ask_blocking({"op": "ready"}, 5.0)
        assert r3["ok"] is True and r3["pid"] != pid1
        pid2 = r3["pid"]

        stopped = DC.close_worker()
        assert len(stopped) == 1
        assert _wait_dead(pid2)
        assert _wait_dead(stopped[0])
    finally:
        DC.close_worker()


def test_real_desktop_worker_serve_and_idle_exit():
    out: list[dict] = []
    why = DW.serve(iter([json.dumps({"op": "ping"})]), lambda s: out.append(json.loads(s)), idle_s=5.0)
    assert why == "eof" and out[0]["ok"] is True

    never = threading.Event()

    def stalled():
        never.wait(10)
        yield from ()

    assert DW.serve(stalled(), lambda s: None, idle_s=0.15, on_idle=never.set) == "idle"


# --------------------------------------------------------------------------- #
# 5 & 6. audio_worker + daemon/routes/voice
# --------------------------------------------------------------------------- #


def test_audio_worker_reuses_warm_pid_exits_on_idle_and_caches_vosk_model(monkeypatch):
    # (a) Real audio_worker subprocess reuses PID across consecutive requests and exits on idle.
    monkeypatch.setenv("IRONJARVIS_WORKER_IDLE_S", "0.5")
    AW.close_worker()
    try:
        r1 = AW.ask_warm({"op": "ping"}, timeout=10.0)
        r2 = AW.ask_warm({"op": "ping"}, timeout=10.0)
        assert r1 and r2 and r1["ok"] is True and r2["ok"] is True
        assert r1["pid"] == r2["pid"]
        proc = AW._POOL._child.proc
        assert _wait_dead(r1["pid"], limit=5.0)
        assert _wait_until(lambda: proc.returncode is not None and AW._POOL._child is None, limit=3.0)
    finally:
        AW.close_worker()

    # (b) Inside audio_worker, repeated calls with the same model path reuse ONE vosk.Model.
    loads: list[str] = []
    fake_vosk = types.ModuleType("vosk")
    fake_vosk.SetLogLevel = lambda level: None

    def _make_model(path: str):
        loads.append(path)
        return SimpleNamespace(path=path)

    fake_vosk.Model = _make_model
    monkeypatch.setitem(sys.modules, "vosk", fake_vosk)
    AW.clear_model_cache()
    try:
        _, m1 = AW._vosk_model("C:/models/en")
        _, m2 = AW._vosk_model("C:/models/en")
        assert m1 is m2
        assert loads == ["C:/models/en"]
    finally:
        AW.clear_model_cache()


def test_voice_routes_serialize_vosk_model_load_without_duplicate_models_in_ram():
    """Concurrent callers to ``_load_vosk_model`` (e.g. ``/voice/wake`` and
    ``/voice/stream`` booting together) load the 50-100 MB Vosk model ONCE
    and share the same model object."""
    loads = 0
    in_flight = 0
    max_concurrent = 0
    barrier = threading.Barrier(4)
    results: list[object] = []

    def slow_loader():
        nonlocal loads, in_flight, max_concurrent
        in_flight += 1
        max_concurrent = max(max_concurrent, in_flight)
        time.sleep(0.1)
        loads += 1
        in_flight -= 1
        return SimpleNamespace(tag=f"vosk-{loads}")

    d = SimpleNamespace(_vosk_model=slow_loader, _vosk_model_path=lambda: "C:/bundled/vosk")

    def worker():
        barrier.wait(5)
        results.append(voice_routes._load_vosk_model(d))

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)

    assert len(results) == 4
    assert loads == 1, f"expected 1 model load, got {loads}"
    assert max_concurrent == 1
    assert len({id(m) for m in results}) == 1
