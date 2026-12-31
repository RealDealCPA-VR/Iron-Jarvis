"""Regression pins for the headless-browser CPU freeze and desktop watchdog cascade.

Covers four compounding defects from the 2026-12-30 live freeze:

1. ``core.procs`` treated every ``IMAGE_SUBSYSTEM_WINDOWS_GUI`` binary as a user
   window forever — including ``msedge.exe --headless=new --screenshot=...`` and
   its ``--type=gpu-process`` (SwiftShader) / ``--type=renderer`` workers — so
   detached headless browser trees were neither settled/swept when their shell
   command exited nor stopped at ``end_session`` / ``end_all``.
2. ``desktop/main.js`` ``killChild`` on Windows called ``taskkill /T /F`` with a
   15s ``spawnSync`` timeout even on live ``watchdog`` kills and ignored
   ``spawnSync`` timeouts/errors (WMI stalled under 100% CPU), freezing
   Electron's main thread for 19s while leaving the wedged daemon PID alive.
3. ``desktop/main.js`` ``recoverRenderer`` called ``forcefullyCrashRenderer()``,
   which on Windows fires ``render-process-gone`` as ``crashed (exit 2)`` rather
   than ``killed`` — double-counting every freeze recovery, stranding the 2nd
   freeze on an un-reloaded crashed renderer, and stacking duplicate modal
   ``recoveryExhausted()`` dialogs on every subsequent 15s heartbeat cycle.
4. ``desktop/main.js`` ``app.relaunch()`` paths left ``pendingUpdateInfo`` and
   ``_autoUpdater.autoInstallOnAppQuit = true`` armed, so clicking "Restart Iron
   Jarvis" launched a new app instance concurrently with silent NSIS extraction.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from iron_jarvis.core import procs

ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = ROOT / "desktop" / "main.js"
WINDOWS = sys.platform == "win32"

requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def _main_src() -> str:
    return MAIN_JS.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift(start_marker: str, end_after: str | None = None) -> str:
    src = _main_src()
    start = src.index(start_marker)
    tail = src.index(end_after, start) if end_after else start
    end = src.index("\n}\n", tail) + 3
    return src[start:end]


def _run_node(script: str, tmp_path: Path, name: str) -> dict:
    path = tmp_path / f"{name}.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


def _wait_until(pred, cap: float = 15.0) -> bool:
    end = time.monotonic() + cap
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def _gone(pid: int | None) -> bool:
    if not pid:
        return True
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


def _force_kill(pid: int | None) -> None:
    if not pid:
        return
    try:
        psutil.Process(pid).kill()
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# 1. Headless GUI binaries and Chromium --type=* workers in core.procs        #
# --------------------------------------------------------------------------- #


def test_headless_and_browser_worker_cmdline_predicates():
    assert procs._is_headless_cmdline(["msedge.exe", "--headless=new", "file:///a.html"]) is True
    assert procs._is_headless_cmdline(["chrome", "--headless", "https://localhost"]) is True
    assert procs._is_headless_cmdline(["msedge", "-headless"]) is True
    assert procs._is_headless_cmdline(["msedge", "--dump-dom", "file:///a.html"]) is True
    assert procs._is_headless_cmdline(["msedge", "--screenshot=C:\\out.png", "file:///a.html"]) is True
    assert procs._is_headless_cmdline(["notepad.exe", "notes.txt"]) is False
    assert procs._is_headless_cmdline(["msedge.exe", "https://example.com"]) is False
    assert procs._is_headless_cmdline(["pythonw.exe", "-c", "import time; time.sleep(10)"]) is False

    assert procs._is_browser_worker_cmdline(["msedge.exe", "--type=gpu-process", "--use-angle=swiftshader"]) is True
    assert procs._is_browser_worker_cmdline(["msedge.exe", "--type=renderer"]) is True
    assert procs._is_browser_worker_cmdline(["C:\\Edge\\crashpad_handler.exe", "--database=x"]) is True
    assert procs._is_browser_worker_cmdline(["msedge.exe", "--headless=new"]) is False
    assert procs._is_browser_worker_cmdline(["notepad.exe"]) is False


def test_is_window_program_distinguishes_headless_and_visible_browser_trees(monkeypatch):
    monkeypatch.setattr(procs.os, "name", "nt")

    # Fake process table: pid -> (pe_is_gui, state, argv, ppid)
    table: dict[int, tuple[bool | None, str, list[str], int]] = {
        # Console script runner
        100: (False, "ok", ["python.exe", "shots.py"], 1),
        # Headless Edge root + its SwiftShader GPU & renderer workers
        200: (True, "ok", ["msedge.exe", "--headless=new", "--screenshot=a.png"], 100),
        201: (True, "ok", ["msedge.exe", "--type=gpu-process", "--use-angle=swiftshader"], 200),
        202: (True, "ok", ["msedge.exe", "--type=renderer"], 200),
        # Orphaned --type=renderer whose headless launcher stub (pid 299) already exited
        299: (True, "gone", [], 0),
        300: (True, "ok", ["msedge.exe", "--type=renderer"], 299),
        # Interactive visible Edge root + its renderer worker (MUST be spared!)
        400: (True, "ok", ["msedge.exe", "https://example.com"], 100),
        401: (True, "ok", ["msedge.exe", "--type=renderer"], 400),
        # Ordinary user GUI apps (Notepad / pythonw) (MUST be spared!)
        500: (True, "ok", ["notepad.exe", "tax-notes.txt"], 100),
        501: (True, "ok", ["pythonw.exe", "-c", "time.sleep(30)"], 100),
    }

    monkeypatch.setattr(procs, "_pe_is_gui", lambda pid: table[pid][0])
    monkeypatch.setattr(procs, "_cmdline_or_state", lambda pid: (table[pid][1], table[pid][2]))
    monkeypatch.setattr(procs, "_parent_pid_of", lambda pid: table[pid][3])

    assert procs._is_window_program(100) is False
    assert procs._is_window_program(200) is False, "headless browser root treated as user window"
    assert procs._is_window_program(201) is False, "SwiftShader GPU worker under headless root spared"
    assert procs._is_window_program(202) is False, "renderer worker under headless root spared"
    assert procs._is_window_program(300) is False, "orphaned --type=renderer worker spared after stub exit"

    assert procs._is_window_program(400) is True, "interactive browser root misclassified as windowless"
    assert procs._is_window_program(401) is True, "interactive browser's renderer worker would crash user tab"
    assert procs._is_window_program(500) is True
    assert procs._is_window_program(501) is True


@pytest.mark.skipif(not WINDOWS, reason="Windows Job objects and PE GUI subsystem")
def test_detached_headless_gui_trees_are_drained_or_swept_while_real_gui_and_servers_keep_contract(
    tmp_path, monkeypatch
):
    """Real Windows Job + real PE GUI binary (``pythonw.exe``):
    - A wedged detached ``--headless=new`` GUI child and its ``--type=gpu-process``
      worker are lowered and terminated when ``HEADLESS_DRAIN_S`` expires on
      command exit (never piled up or leaked past the call).
    - A console background server (``python.exe``) started by the same command
      stays alive in ``_KEPT`` until ``end_session`` stops it.
    - A real user GUI process (``pythonw.exe`` without ``--headless``) survives
      both command exit and ``end_session``."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("no pythonw.exe beside this interpreter")

    procs.end_all()
    monkeypatch.setattr(procs, "HEADLESS_DRAIN_S", 0.25)

    headless_pid_file = tmp_path / "headless.pid"
    worker_pid_file = tmp_path / "worker.pid"
    server_pid_file = tmp_path / "server.pid"
    user_gui_pid_file = tmp_path / "user_gui.pid"

    # Script that spawns:
    # 1) pythonw ... --headless=new (which spawns pythonw ... --type=gpu-process)
    # 2) python.exe background server
    # 3) pythonw.exe real user GUI app (no --headless)
    # and exits 0 immediately (just like shots.py / Edge 157's launcher stub).
    worker_code = (
        "import os, pathlib, time; "
        f"pathlib.Path(r'{worker_pid_file}').write_text(str(os.getpid())); "
        "time.sleep(120)"
    )
    headless_code = (
        "import os, pathlib, subprocess, time; "
        f"subprocess.Popen([r'{pythonw}', '-c', {worker_code!r}, '--type=gpu-process'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        f"pathlib.Path(r'{headless_pid_file}').write_text(str(os.getpid())); "
        "time.sleep(120)"
    )
    hold_code = (
        "import os, pathlib, sys, time; "
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid())); "
        "time.sleep(120)"
    )
    launcher = tmp_path / "launch.py"
    launcher.write_text(
        "\n".join(
            [
                "import pathlib, subprocess, sys, time",
                f"subprocess.Popen([r'{pythonw}', '-c', {headless_code!r}, '--headless=new'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                f"subprocess.Popen([r'{sys.executable}', '-c', {hold_code!r}, r'{server_pid_file}'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                f"subprocess.Popen([r'{pythonw}', '-c', {hold_code!r}, r'{user_gui_pid_file}'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                f"targets = [r'{headless_pid_file}', r'{worker_pid_file}', r'{server_pid_file}', r'{user_gui_pid_file}']",
                "for _ in range(400):",
                "    if all(pathlib.Path(t).exists() and pathlib.Path(t).read_text().strip() for t in targets):",
                "        break",
                "    time.sleep(0.05)",
            ]
        ),
        encoding="utf-8",
    )

    h_pid = w_pid = s_pid = g_pid = None
    try:
        with procs.owned_by("sess-vox"):
            res = procs.run_to_files(
                [sys.executable, str(launcher)],
                timeout=30,
                no_window=False,
                keep_windows=True,
                breakaway_ok=False,
            )
        # Because the detached headless browser hung past HEADLESS_DRAIN_S and
        # had to be forcibly terminated, run_to_files MUST report incomplete
        # termination rather than false exit-0 completion (audit P1-2), while
        # still keeping the session's console server and user GUI app alive.
        assert res.returncode != 0 and res.timed_out is False and res.terminated is True

        h_pid = int(headless_pid_file.read_text().strip())
        w_pid = int(worker_pid_file.read_text().strip())
        s_pid = int(server_pid_file.read_text().strip())
        g_pid = int(user_gui_pid_file.read_text().strip())

        # Both the wedged headless GUI browser and its --type=gpu-process worker
        # are already dead when the command returns!
        assert _wait_until(lambda: _gone(h_pid)), "headless GUI root leaked past command return"
        assert _wait_until(lambda: _gone(w_pid)), "headless --type=gpu-process worker leaked past command return"

        # Meanwhile the console dev server and real user GUI app are still alive.
        assert not _gone(s_pid), "console background server was killed early"
        assert not _gone(g_pid), "real user GUI process was killed"

        # Ending the session stops the console dev server and spares the real GUI app.
        stopped = procs.end_session("sess-vox")
        assert s_pid in stopped and g_pid not in stopped
        assert _wait_until(lambda: _gone(s_pid))
        assert not _gone(g_pid)
    finally:
        procs.end_all()
        for pid in (h_pid, w_pid, s_pid, g_pid):
            _force_kill(pid)


@pytest.mark.skipif(not WINDOWS, reason="Windows Job objects and PE GUI subsystem")
def test_fast_detached_headless_screenshot_finishes_writing_before_run_to_files_returns(
    tmp_path, monkeypatch
):
    """When Edge 157's launcher stub exits 0 in 50ms while its detached
    ``--headless=new --screenshot=...`` child writes the PNG 200ms later,
    ``_drain_headless_browsers`` lets it finish cleanly within ``HEADLESS_DRAIN_S``
    so the screenshot is already on disk when the tool call returns."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("no pythonw.exe beside this interpreter")

    monkeypatch.setattr(procs, "HEADLESS_DRAIN_S", 5.0)
    shot = tmp_path / "noon_village.png"
    writer_code = (
        "import pathlib, time; "
        "time.sleep(0.2); "
        f"pathlib.Path(r'{shot}').write_bytes(b'PNG-DATA')"
    )
    stub = tmp_path / "edge_stub.py"
    stub.write_text(
        "import subprocess\n"
        f"subprocess.Popen([r'{pythonw}', '-c', {writer_code!r}, '--headless=new', '--screenshot=out.png'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n",
        encoding="utf-8",
    )
    res = procs.run_to_files(
        [sys.executable, str(stub)],
        timeout=15,
        no_window=False,
        keep_windows=True,
        breakaway_ok=False,
    )
    assert res.returncode == 0
    assert shot.exists() and shot.read_bytes() == b"PNG-DATA"


# --------------------------------------------------------------------------- #
# 2. Desktop killChild: fast watchdog budget + direct TerminateProcess fallback
# --------------------------------------------------------------------------- #


@requires_node
def test_kill_child_watchdog_uses_short_timeout_and_falls_back_when_taskkill_stalls(tmp_path):
    lifted = _lift("function killChild(")
    out = _run_node(
        f"""
Object.defineProperty(process, "platform", {{ value: "win32" }});
const spawnCalls = [];
const directKills = [];
const warnings = [];
const fileLogs = [];
let nextResult = {{ status: 0 }};

function spawnSync(cmd, args, opts) {{
  spawnCalls.push({{ cmd, args, timeout: opts && opts.timeout, hide: !!(opts && opts.windowsHide) }});
  return nextResult;
}}
process.kill = (pid) => {{ directKills.push(["process.kill", pid]); }};
function desktopLog(lvl, ...args) {{ if (lvl === "warn") warnings.push(args.join(" ")); }}
function fileLogger(lbl) {{ return (line) => fileLogs.push([lbl, line]); }}
console.log = () => {{}};

{lifted}

// Case 1: quit with working taskkill -> 15000ms budget, NO fallback direct kill.
nextResult = {{ status: 0, error: null }};
killChild({{ pid: 1001, exitCode: null, signalCode: null, kill() {{ directKills.push(["child.kill", 1001]); return true; }} }}, "daemon", "quit");

// Case 2: watchdog with timed-out WMI taskkill -> 2500ms budget + direct TerminateProcess fallback!
nextResult = {{ status: null, signal: "SIGTERM", error: new Error("spawnSync taskkill ETIMEDOUT") }};
killChild({{ pid: 54564, exitCode: null, signalCode: null, kill() {{ directKills.push(["child.kill", 54564]); return true; }} }}, "daemon", "watchdog");

process.stdout.write(JSON.stringify({{ spawnCalls, directKills, warnings, fileLogs }}) + "\\n");
""",
        tmp_path,
        "kill_child_win32",
    )
    assert out["spawnCalls"][0]["timeout"] == 15000
    assert out["spawnCalls"][1]["timeout"] == 2500
    # Case 1 did NOT invoke direct kill; Case 2 DID invoke both child.kill and process.kill(54564).
    assert ["process.kill", 1001] not in out["directKills"]
    assert ["child.kill", 54564] in out["directKills"]
    assert ["process.kill", 54564] in out["directKills"]
    assert len(out["warnings"]) == 1 and "54564" in out["warnings"][0]


# --------------------------------------------------------------------------- #
# 3. Renderer watchdog: Windows crashed (exit 2) after forcefullyCrashRenderer
#    never double-counts, never strands a dead renderer, never stacks dialogs
# --------------------------------------------------------------------------- #


@requires_node
def test_renderer_watchdog_force_crash_exit2_counts_once_reloads_and_never_stacks_dialogs(tmp_path):
    block = _lift("const WATCHDOG_PING_MS =", "function installRendererWatchdog(")
    reload_fn = _lift("function reloadUI(")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let now = 100000;
Date.now = () => now;
let shuttingDown = false, isQuitting = false, authToken = "tok";
const DAEMON_PORT = 8787;
let pendingUpdateInfo = {{ version: "1.833.1" }};
const _autoUpdater = {{ autoInstallOnAppQuit: true }};
const incidents = [], toasts = [], reloads = [], dialogs = [];
let resolveDialog = null;
let intervalFn = null;

function fileLogger() {{ return () => {{}}; }}
function redactSecrets(s) {{ return s; }}
function fetch() {{ return Promise.resolve(); }}
function writeDesktopSetting() {{}}
function showMainWindow() {{}}
class Notification {{ constructor(o) {{ this.o = o; }} show() {{ toasts.push(this.o.body); }} }}
const dialog = {{
  showMessageBox(_win, opts) {{
    dialogs.push(opts.title);
    return new Promise((r) => {{ resolveDialog = r; }});
  }},
}};
const app = {{ relaunch() {{}}, quit() {{}} }};
let pongHandler = null;
const ipcMain = {{ on(ch, fn) {{ if (ch === "watchdog:pong") pongHandler = fn; }} }};

global.setTimeout = (fn) => {{ fn(); return {{ unref() {{}} }}; }};
global.clearTimeout = () => {{}};
global.setInterval = (fn) => {{ intervalFn = fn; return 1; }};
global.clearInterval = () => {{}};

let forceCrashes = 0;
const wc = Object.assign(new EventEmitter(), {{
  isLoading: () => false,
  send() {{}},
  forcefullyCrashRenderer() {{ forceCrashes += 1; }},
  reload() {{ reloads.push(now); }},
  reloadIgnoringCache() {{ reloads.push(now); }},
}});
let mainWin = Object.assign(new EventEmitter(), {{
  webContents: wc,
  isDestroyed: () => false,
  isVisible: () => true,
  isMinimized: () => false,
}});

{block}
{reload_fn}

const origReport = reportIncident;
reportIncident = (kind, detail) => {{ incidents.push([kind, detail]); origReport(kind, detail); }};

installRendererWatchdog(mainWin);

// Helper: simulate one heartbeat freeze (WATCHDOG_MISSED_LIMIT + 1 ticks)
// followed 3s later by Windows Electron's 'crashed' (exit 2) event.
function simulateWindowsFreeze() {{
  for (let i = 0; i <= WATCHDOG_MISSED_LIMIT; i++) {{ now += 5000; intervalFn(); }}
  now += 3000;
  wc.emit("render-process-gone", {{}}, {{ reason: "crashed", exitCode: 2 }});
}}

// Freeze 1, Freeze 2, Freeze 3 within 5 minutes MUST ALL reload cleanly (1 count each, not 2!).
simulateWindowsFreeze();
const after1 = {{ count: _wdRecoveries.length, toasts: toasts.length, reloads: reloads.length, dialogs: dialogs.length }};
simulateWindowsFreeze();
const after2 = {{ count: _wdRecoveries.length, toasts: toasts.length, reloads: reloads.length, dialogs: dialogs.length }};
simulateWindowsFreeze();
const after3 = {{ count: _wdRecoveries.length, toasts: toasts.length, reloads: reloads.length, dialogs: dialogs.length }};

// A 4th freeze within 5 minutes hits the breaker BEFORE killing the renderer.
const crashesBefore4 = forceCrashes;
for (let i = 0; i <= WATCHDOG_MISSED_LIMIT; i++) {{ now += 5000; intervalFn(); }}
const after4 = {{
  dialogs: dialogs.length,
  crashesAdded: forceCrashes - crashesBefore4,
  exhaustedIncidents: incidents.filter((x) => x[0] === "recovery-exhausted").length,
}};

// While the modal dialog is open on screen, 12 more heartbeat ticks (60s) MUST NOT
// stack more dialogs or emit duplicate recovery-exhausted incidents!
for (let i = 0; i < 12; i++) {{ now += 5000; intervalFn(); }}
const whileDialogOpen = {{
  dialogs: dialogs.length,
  exhaustedIncidents: incidents.filter((x) => x[0] === "recovery-exhausted").length,
}};

// User clicks "Not now" (response: 2) -> auto-heal stays paused until pong/reloadUI.
(async () => {{
  resolveDialog({{ response: 2 }});
  await Promise.resolve();
  for (let i = 0; i < 8; i++) {{ now += 5000; intervalFn(); }}
  const whilePaused = {{ dialogs: dialogs.length, paused: _wdAutoHealPaused }};
  // Renderer comes back to life and sends watchdog:pong -> unpauses auto-heal.
  pongHandler();
  const afterPong = {{ paused: _wdAutoHealPaused }};
  process.stdout.write(JSON.stringify({{ after1, after2, after3, after4, whileDialogOpen, whilePaused, afterPong }}) + "\\n");
}})();
""",
        tmp_path,
        "renderer_watchdog_exit2",
    )

    assert out["after1"] == {"count": 1, "toasts": 1, "reloads": 1, "dialogs": 0}
    assert out["after2"] == {"count": 2, "toasts": 2, "reloads": 2, "dialogs": 0}
    assert out["after3"] == {"count": 3, "toasts": 3, "reloads": 3, "dialogs": 0}
    assert out["after4"] == {"dialogs": 1, "crashesAdded": 0, "exhaustedIncidents": 1}
    assert out["whileDialogOpen"] == {"dialogs": 1, "exhaustedIncidents": 1}
    assert out["whilePaused"] == {"dialogs": 1, "paused": True}
    assert out["afterPong"] == {"paused": False}


# --------------------------------------------------------------------------- #
# 4. Every app.relaunch() path disarms install-on-quit so NSIS never races it
# --------------------------------------------------------------------------- #


@requires_node
def test_every_relaunch_path_disarms_pending_update_and_auto_install_on_quit(tmp_path):
    lifted = "\n".join(
        [
            _lift("function handleStartupFailure("),
            _lift("function recoveryExhausted("),
            _lift("let _gpuCrashes =", "function installGpuFallback("),
            _lift("function setHwAccelPref("),
        ]
    )
    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let isQuitting = false, hwAccelDisabled = false;
let _wdExhaustedOpen = false, _wdAutoHealPaused = false;
let pendingUpdateInfo = null;
const _autoUpdater = {{ autoInstallOnAppQuit: true }};
const results = {{}};
let dialogChoice = 0;

const app = Object.assign(new EventEmitter(), {{
  relaunch() {{
    results[currentCase] = {{
      pendingAtRelaunch: pendingUpdateInfo,
      autoInstallAtRelaunch: _autoUpdater.autoInstallOnAppQuit,
    }};
  }},
  quit() {{}},
  exit() {{}},
}});
const dialog = {{
  showMessageBoxSync() {{ return dialogChoice; }},
  showMessageBox() {{ return Promise.resolve({{ response: dialogChoice }}); }},
}};
let mainWin = {{ isDestroyed: () => false }};
const STARTUP_LOG_LINE = "Logs";
const RELEASES_PREVIOUS_HOW = "prev";
const DATA_STAYS = "safe";
const RELEASES_PAGE = "https://example.com";
const shell = {{ openExternal() {{}} }};
function releasesHow(s) {{ return s; }}
function classifyStartupFailure() {{ return {{ cause: "timeout", message: "m", detail: "d" }}; }}
function readLogTail() {{ return ""; }}
function desktopLog() {{}}
function openLogsFolder() {{}}
function shutdown() {{}}
function reportIncident() {{}}
function writeDesktopSetting() {{}}
function refreshMenus() {{}}

{lifted}

function arm() {{
  isQuitting = false;
  _wdExhaustedOpen = false;
  _wdAutoHealPaused = false;
  pendingUpdateInfo = {{ version: "1.833.1" }};
  _autoUpdater.autoInstallOnAppQuit = true;
}}

(async () => {{
  // 1) handleStartupFailure -> Retry (choice 0)
  let currentCase = "startupRetry";
  global.currentCase = currentCase;
  arm(); dialogChoice = 0;
  handleStartupFailure("Title", "msg", null, {{ label: "daemon" }});

  // 2) recoveryExhausted -> Restart Iron Jarvis (choice 0)
  currentCase = "recoveryExhausted";
  global.currentCase = currentCase;
  arm(); dialogChoice = 0;
  recoveryExhausted();
  await Promise.resolve();

  // 3) installGpuFallback -> 2nd GPU crash -> Restart without hw accel (choice 0)
  currentCase = "gpuFallback";
  global.currentCase = currentCase;
  arm(); dialogChoice = 0;
  installGpuFallback();
  app.emit("child-process-gone", {{}}, {{ type: "GPU", reason: "crashed" }});
  app.emit("child-process-gone", {{}}, {{ type: "GPU", reason: "crashed" }});
  await Promise.resolve();

  // 4) setHwAccelPref -> Restart now (choice 0)
  currentCase = "setHwAccelPref";
  global.currentCase = currentCase;
  arm(); dialogChoice = 0;
  setHwAccelPref(true);
  await Promise.resolve();

  process.stdout.write(JSON.stringify(results) + "\\n");
}})();
""",
        tmp_path,
        "relaunch_disarms_updater",
    )

    for case in ("startupRetry", "recoveryExhausted", "gpuFallback", "setHwAccelPref"):
        assert case in out, f"{case} did not call app.relaunch()"
        assert out[case] == {
            "pendingAtRelaunch": None,
            "autoInstallAtRelaunch": False,
        }, f"{case} left install-on-quit armed during app.relaunch(): {out[case]}"
