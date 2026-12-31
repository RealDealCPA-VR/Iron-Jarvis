"""Independent reproduction and behavioral regression tests for the v1.833.2 audit.

Covers all six findings:
- P1-1: Persistent restart-in-progress state blocking async updater callbacks
        from rearming automatic installation during shutdown or relaunch across
        every restart and update entry point.
- P1-2: Accurate termination, timeout, and incomplete-execution status propagation
        when detached headless browser operations are forcibly terminated after
        their launcher exits 0.
- P2-3: Single-flight renderer watchdog recovery across overlapping heartbeat
        failures, Chromium ``unresponsive`` timers, and in-flight reloads.
- P2-4: Recovery breaker attribution bound to a specific recovery operation and
        renderer generation so external ``killed`` terminations and subsequent
        generation crashes count toward the breaker.
- P2-5: Separation of health monitoring from recovery authorization so heartbeat
        pings continue while auto-recovery is paused and ``watchdog:pong`` can
        clear the pause without deadlock or unauthorized recovery.
- P2-6: Verified process identity and termination with bounded retries, PID-reuse
        protection, surviving-process reporting, and preservation of legitimate
        browser sessions, user GUI applications, and persistent services.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
import types
from pathlib import Path

import psutil
import pytest

from iron_jarvis.core import procs
from iron_jarvis.sandbox.native import NativeSandbox
from iron_jarvis.sandbox.policy import SandboxPolicy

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


def _slice_between(start_marker: str, stop_before: str) -> str:
    src = _main_src()
    start = src.index(start_marker)
    stop = src.index(stop_before, start)
    return src[start:stop]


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


def _wait_pid_gone(pid: int | None, cap: float = 15.0) -> bool:
    if not pid:
        return True
    try:
        proc = psutil.Process(pid)
        if proc.status() == psutil.STATUS_ZOMBIE:
            return True
        proc.wait(timeout=cap)
        return True
    except psutil.NoSuchProcess:
        return True
    except psutil.TimeoutExpired:
        return _gone(pid)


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


# =========================================================================== #
# P1-1: Persistent restart-in-progress state vs async updater callbacks       #
# =========================================================================== #


@requires_node
def test_p1_1_async_updater_callbacks_cannot_rearm_install_during_relaunch_or_shutdown(tmp_path):
    """After any restart entry point (or active shutdown / corrupt-install repair)
    begins, asynchronous ``update-downloaded`` callbacks, late ``initUpdater()``,
    ``installWhenIdle`` ticks, ``requestUpdateInstall()``, and ``applyPendingUpdate()``
    MUST NOT rearm ``pendingUpdateInfo`` or ``autoInstallOnAppQuit``."""
    src = _main_src()
    maybe_restart_helpers = ""
    if "let _restartingApp =" in src:
        maybe_restart_helpers = _slice_between(
            "let _restartingApp =",
            "// --- Per-install auth token",
        )

    updater_init = _slice_between("function initUpdater()", "function buildMenu()")
    apply_block = _lift("async function applyPendingUpdate(")
    idle_block = _lift("const INSTALL_WHEN_IDLE_MS =", "function installWhenIdle(")
    req_block = _lift("function requestUpdateInstall(")
    startup_fail = _lift("function handleStartupFailure(")
    exhausted_fn = _lift("function recoveryExhausted(")
    gpu_fn = _lift("let _gpuCrashes =", "function installGpuFallback(")
    hw_fn = _lift("function setHwAccelPref(")
    corrupt_fn = _lift("function handleCorruptInstall(")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let shuttingDown = false;
let isQuitting = false;
let hwAccelDisabled = false;
let _wdExhaustedOpen = false;
let _wdAutoHealPaused = false;
let pendingUpdateInfo = null;
let updateInstallInFlight = false;
let updatePromptInFlight = false;
let _autoUpdater = null;
let _updateSource = "manifest";
let _updateRetryTimer = null;
let _updateFallbackArmed = false;
let _inFlight = null;
const _foundOn = new Map();
const UPDATE_PLATFORM = "win32";
const IS_PACKAGED = true;
const DAEMON_PORT = 8787;
const ACTIVITY_PROBE_TIMEOUT_MS = 3000;
const UPDATE_TIDY_SHUTDOWN_MS = 5000;
const UPDATE_DROP_RECHECK_MS = 15000;
const STARTUP_LOG_LINE = "Logs";
const RELEASES_PREVIOUS_HOW = "prev";
const RELEASES_LATEST_HOW = "latest";
const DATA_STAYS = "safe";
const RELEASES_PAGE = "https://example.com";

let dialogChoice = 0;
let quitAndInstallCalls = 0;
let notificationsShown = 0;
let fakeAu = null;

function createFakeUpdater() {{
  const au = Object.assign(new EventEmitter(), {{
    autoDownload: false,
    autoInstallOnAppQuit: false,
    setFeedURL() {{}},
    checkForUpdates() {{ return Promise.resolve(null); }},
    quitAndInstall() {{ quitAndInstallCalls += 1; }},
  }});
  return au;
}}

const origRequire = require;
require = (mod) => {{
  if (mod === "electron-updater") return {{ autoUpdater: fakeAu }};
  return origRequire(mod);
}};

const app = Object.assign(new EventEmitter(), {{
  relaunch() {{}},
  quit() {{}},
  exit() {{}},
  getVersion: () => "1.833.2",
}});
const dialog = {{
  showMessageBoxSync() {{ return dialogChoice; }},
  showMessageBox() {{ return Promise.resolve({{ response: dialogChoice }}); }},
}};
let mainWin = {{ isDestroyed: () => false, webContents: {{ send() {{}} }} }};
let tray = {{ setToolTip() {{}} }};
const shell = {{ openExternal() {{}} }};
class Notification extends EventEmitter {{ show() {{ notificationsShown += 1; }} }}

function releasesHow(s) {{ return s; }}
function classifyStartupFailure() {{ return {{ cause: "timeout", message: "m", detail: "d" }}; }}
function readLogTail() {{ return ""; }}
function desktopLog() {{}}
function openLogsFolder() {{}}
function shutdown() {{ shuttingDown = true; }}
function reportIncident() {{}}
function writeDesktopSetting() {{}}
function refreshMenus() {{}}
function refreshTrayMenu() {{}}
function _emitUpdateState() {{}}
function onUpdaterError() {{}}
function _setUpdateSource() {{}}
function noteFoundOn() {{}}
function downloadFitsChannel() {{ return true; }}
function readUpdateChannel() {{ return "fresh"; }}
function updateChannelHome() {{ return "home"; }}
function updateRehearsalUrl() {{ return ""; }}
function linuxCanSelfUpdate() {{ return false; }}
function forgetPendingUpdate(au) {{ pendingUpdateInfo = null; if (au) au.autoInstallOnAppQuit = false; }}
function dropPendingIfOffChannel() {{ return false; }}
function cachedInstallerStateAsync() {{ return Promise.resolve("ok"); }}
function cachedInstallerState() {{ return "ok"; }}
function abortUpdateInstall() {{ updateInstallInFlight = false; }}
function markUpdatePending() {{}}
function requestDaemonShutdown() {{ return Promise.resolve(true); }}
function killChild() {{}}
function quitCodeHost() {{ return Promise.resolve(true); }}
function codeHostHome() {{ return "home"; }}
function sweepOrphanDaemons() {{}}
function respawnStoppedServices() {{}}
function probeDaemonActivity() {{ return Promise.resolve({{ busy: false }}); }}
function describeBusyWork() {{ return "busy"; }}
function runUpdateCheck() {{ return Promise.resolve(null); }}
function findCachedInstaller() {{ return "C:\\\\Temp\\\\Setup.exe"; }}
function spawn() {{ return Object.assign(new EventEmitter(), {{ unref() {{}} }}); }}

{maybe_restart_helpers}
{updater_init}
{apply_block}
{idle_block}
{req_block}
{startup_fail}
{exhausted_fn}
{gpu_fn}
{hw_fn}
{corrupt_fn}

function resetEnv() {{
  shuttingDown = false;
  isQuitting = false;
  if (typeof _restartingApp !== "undefined") _restartingApp = false;
  _wdExhaustedOpen = false;
  _wdAutoHealPaused = false;
  _gpuCrashes = 0;
  _gpuPromptShown = false;
  updateInstallInFlight = false;
  updatePromptInFlight = false;
  notificationsShown = 0;
  quitAndInstallCalls = 0;
  _autoUpdater = null;
  fakeAu = createFakeUpdater();
  initUpdater();
  pendingUpdateInfo = {{ version: "1.833.2" }};
  _autoUpdater.autoInstallOnAppQuit = true;
}}

(async () => {{
  const cases = {{}};

  async function exercisePostRestartRace(name, triggerFn) {{
    resetEnv();
    let tokenCancelled = false;
    _inFlight = {{ version: "1.833.3", token: {{ cancel() {{ tokenCancelled = true; }} }} }};
    dialogChoice = 0;
    await triggerFn();

    // Simulate an in-flight download finishing asynchronously DURING the 5-7s
    // before-quit teardown window right after relaunch/shutdown began!
    fakeAu.emit("update-downloaded", {{ version: "1.833.3" }});
    // Also simulate async update entry points firing late during teardown:
    requestUpdateInstall();
    await Promise.resolve();
    await applyPendingUpdate();

    cases[name] = {{
      pendingAfterAsyncDownload: pendingUpdateInfo,
      autoInstallAfterAsyncDownload: _autoUpdater.autoInstallOnAppQuit,
      quitAndInstallCalls,
      notificationsShown,
      tokenCancelled,
    }};
  }}

  await exercisePostRestartRace("startupRetry", async () => {{
    handleStartupFailure("Title", "msg", null, {{ label: "daemon" }});
  }});

  await exercisePostRestartRace("recoveryExhausted", async () => {{
    recoveryExhausted();
    await Promise.resolve();
  }});

  await exercisePostRestartRace("gpuFallback", async () => {{
    installGpuFallback();
    app.emit("child-process-gone", {{}}, {{ type: "GPU", reason: "crashed" }});
    app.emit("child-process-gone", {{}}, {{ type: "GPU", reason: "crashed" }});
    await Promise.resolve();
  }});

  await exercisePostRestartRace("setHwAccelPref", async () => {{
    setHwAccelPref(true);
    await Promise.resolve();
  }});

  await exercisePostRestartRace("corruptInstallRepair", async () => {{
    handleCorruptInstall({{ ok: false, checked: 10, missing: ["a.js"], mismatched: [] }});
  }});

  // Also test: late initUpdater() called FOR THE FIRST TIME while restarting
  shuttingDown = false;
  isQuitting = false;
  if (typeof _restartingApp !== "undefined") _restartingApp = false;
  _autoUpdater = null;
  fakeAu = createFakeUpdater();
  dialogChoice = 0;
  setHwAccelPref(true);
  await Promise.resolve();
  const lateAu = initUpdater();
  if (lateAu) lateAu.emit("update-downloaded", {{ version: "1.833.3" }});
  cases.lateInitDuringRestart = {{
    pending: pendingUpdateInfo,
    autoInstall: lateAu ? lateAu.autoInstallOnAppQuit : false,
  }};

  // Also test: async update-downloaded arriving mid-shutdown (isQuitting=true,
  // e.g. user clicked Quit when NO update was ready yet) MUST NOT arm an
  // unverified/unswept autoInstallOnAppQuit mid-teardown!
  resetEnv();
  pendingUpdateInfo = null;
  _autoUpdater.autoInstallOnAppQuit = false;
  isQuitting = true;
  fakeAu.emit("update-downloaded", {{ version: "1.833.3" }});
  cases.asyncDownloadDuringQuit = {{
    pending: pendingUpdateInfo,
    autoInstall: _autoUpdater.autoInstallOnAppQuit,
    notificationsShown,
  }};

  // Control: normal update-downloaded while running (not quitting, not restarting)
  // MUST still arm pendingUpdateInfo + autoInstallOnAppQuit!
  resetEnv();
  pendingUpdateInfo = null;
  _autoUpdater.autoInstallOnAppQuit = false;
  fakeAu.emit("update-downloaded", {{ version: "1.833.3" }});
  cases.normalRunningDownload = {{
    pending: pendingUpdateInfo,
    autoInstall: _autoUpdater.autoInstallOnAppQuit,
    notificationsShown,
  }};

  process.stdout.write(JSON.stringify(cases) + "\\n");
}})();
""",
        tmp_path,
        "p1_1_restart_update_race",
    )

    for name in (
        "startupRetry",
        "recoveryExhausted",
        "gpuFallback",
        "setHwAccelPref",
        "corruptInstallRepair",
    ):
        assert out[name]["pendingAfterAsyncDownload"] is None, (
            f"{name}: async update-downloaded rearmed pendingUpdateInfo: {out[name]}"
        )
        assert out[name]["autoInstallAfterAsyncDownload"] is False, (
            f"{name}: async update-downloaded rearmed autoInstallOnAppQuit: {out[name]}"
        )
        assert out[name]["quitAndInstallCalls"] == 0, f"{name}: ran quitAndInstall during restart!"
        assert out[name]["notificationsShown"] == 0, f"{name}: showed update toast during restart!"

    assert out["lateInitDuringRestart"] == {"pending": None, "autoInstall": False}
    assert out["asyncDownloadDuringQuit"] == {
        "pending": None,
        "autoInstall": False,
        "notificationsShown": 0,
    }
    assert out["normalRunningDownload"] == {
        "pending": {"version": "1.833.3"},
        "autoInstall": True,
        "notificationsShown": 1,
    }


# =========================================================================== #
# P1-2: Forcibly terminated headless browser operations never report success  #
# =========================================================================== #


@pytest.mark.skipif(not WINDOWS, reason="Windows Job objects and PE GUI subsystem")
def test_p1_2_forcibly_terminated_headless_browser_never_reports_success(tmp_path, monkeypatch):
    """When a launcher exits 0 while its detached ``--headless=new`` browser
    stalls past ``HEADLESS_DRAIN_S`` (or call ``timeout`` or ``cancelled``) and
    must be forcibly terminated, ``procs.run``, ``procs.run_to_files``, and
    ``NativeSandbox.run`` MUST NOT report ``returncode == 0`` / success."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("no pythonw.exe beside this interpreter")

    procs.end_all()
    monkeypatch.setattr(procs, "HEADLESS_DRAIN_S", 0.25)

    pid_file = tmp_path / "wedged_headless.pid"
    wedged_code = (
        "import os, pathlib, time; "
        f"pathlib.Path(r'{pid_file}').write_text(str(os.getpid())); "
        "time.sleep(120)"
    )
    stub = tmp_path / "stub_launcher.py"
    stub.write_text(
        "\n".join(
            [
                "import pathlib, subprocess, time",
                f"p = pathlib.Path(r'{pid_file}')",
                "p.unlink(missing_ok=True)",
                f"subprocess.Popen([r'{pythonw}', '-c', {wedged_code!r}, '--headless=new', '--screenshot=out.png'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                "for _ in range(200):",
                "    if p.exists() and p.read_text().strip():",
                "        break",
                "    time.sleep(0.02)",
            ]
        ),
        encoding="utf-8",
    )

    h_pid = None
    try:
        # 1) Drain-budget expiry via run_to_files (launcher exited 0, call timeout=30s not hit)
        res_files = procs.run_to_files(
            [sys.executable, str(stub)],
            timeout=30,
            no_window=False,
            keep_windows=True,
            breakaway_ok=False,
        )
        h_pid = int(pid_file.read_text().strip())
        assert _wait_pid_gone(h_pid), "wedged headless browser survived cleanup"
        assert res_files.returncode != 0, (
            f"run_to_files falsely reported returncode=0 after forcibly terminating headless browser: {res_files}"
        )
        assert getattr(res_files, "terminated", False) is True
        assert b"headless" in res_files.stderr.lower()

        # 2) Overall call timeout expiry during headless drain via NativeSandbox.run (cmd / procs.run)
        monkeypatch.setattr(procs, "HEADLESS_DRAIN_S", 10.0)
        sb = NativeSandbox(SandboxPolicy(timeout_s=1))
        sb_res = sb.run(
            f'"{sys.executable}" "{stub}"',
            cwd=tmp_path,
            timeout=0.5,
            keep_windows=True,
        )
        h_pid = int(pid_file.read_text().strip())
        assert _wait_pid_gone(h_pid)
        assert sb_res.timed_out is True, f"NativeSandbox missed headless-drain timeout: {sb_res}"
        assert sb_res.returncode != 0

        # 3) Cancellation during headless drain -> cancelled=True and returncode != 0
        calls = 0

        def _cancel_during_drain() -> bool:
            nonlocal calls
            calls += 1
            return calls >= 3  # false when launcher exits, true once inside _drain_headless_browsers

        res_cancel = procs.run(
            [sys.executable, str(stub)],
            timeout=30,
            no_window=False,
            keep_windows=True,
            cancelled=_cancel_during_drain,
        )
        h_pid = int(pid_file.read_text().strip())
        assert _wait_pid_gone(h_pid)
        assert res_cancel.cancelled is True
        assert res_cancel.returncode != 0
    finally:
        procs.end_all()
        _force_kill(h_pid)


# =========================================================================== #
# P2-3: Single-flight watchdog recovery under overlapping events              #
# =========================================================================== #


@requires_node
def test_p2_3_concurrent_heartbeat_and_unresponsive_events_are_single_flight(tmp_path):
    """Overlapping ``unresponsive`` timers and missed-heartbeat intervals for
    the same incident MUST NOT initiate duplicate recoveries or consume multiple
    breaker allowances."""
    block = _lift("const WATCHDOG_PING_MS =", "function installRendererWatchdog(")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let now = 100000;
Date.now = () => now;
let shuttingDown = false, isQuitting = false, authToken = "tok";
const DAEMON_PORT = 8787;
const incidents = [], toasts = [], reloads = [];
let intervalFn = null;
let timers = [];
let nextId = 1;

function fileLogger() {{ return () => {{}}; }}
function redactSecrets(s) {{ return s; }}
function fetch() {{ return Promise.resolve(); }}
function writeDesktopSetting() {{}}
class Notification {{ constructor(o) {{ this.o = o; }} show() {{ toasts.push(this.o.body); }} }}
const dialog = {{ showMessageBox() {{ return new Promise(() => {{}}); }} }};
const app = {{ relaunch() {{}}, quit() {{}} }};
const ipcMain = {{ on() {{}} }};

global.setTimeout = (fn, ms) => {{
  const id = nextId++;
  timers.push({{ id, due: now + (Number(ms) || 0), fn }});
  return {{ id, unref() {{}} }};
}};
global.clearTimeout = (h) => {{
  const id = h && typeof h === "object" ? h.id : h;
  timers = timers.filter((t) => t.id !== id);
}};
global.setInterval = (fn) => {{ intervalFn = fn; return 1; }};
global.clearInterval = () => {{}};

function flushDueTimers() {{
  timers.sort((a, b) => a.due - b.due);
  while (timers.length && timers[0].due <= now) {{
    const t = timers.shift();
    t.fn();
  }}
}}

let forceCrashes = 0;
const wc = Object.assign(new EventEmitter(), {{
  isLoading: () => false,
  send() {{}},
  forcefullyCrashRenderer() {{ forceCrashes += 1; }},
  reload() {{ reloads.push(now); }},
}});
let mainWin = Object.assign(new EventEmitter(), {{
  webContents: wc,
  isDestroyed: () => false,
  isVisible: () => true,
  isMinimized: () => false,
}});

{block}
const origReport = reportIncident;
reportIncident = (kind, detail) => {{ incidents.push([kind, detail]); origReport(kind, detail); }};

installRendererWatchdog(mainWin);

// Incident 1 (adversarial ordering A):
// - Heartbeat misses 3 ticks (t=+5s, +10s, +15s).
// - At t=+16s Chromium emits 'unresponsive' (arming 5s timer for t=+21s).
// - At t=+20s heartbeat hits missed-limit+1 -> starts recovery #1.
// - At t=+21s (BEFORE render-process-gone arrives at t=+23s!), the unresponsive
//   timer would fire if not cancelled / single-flight guarded, AND at t=+25s
//   another heartbeat interval fires while termination/reload is still in flight!
now += 5000; intervalFn();
now += 5000; intervalFn();
now += 5000; intervalFn();
now += 1000; wc.emit("unresponsive"); // t = +16s (due +21s)
now += 4000; intervalFn();            // t = +20s -> heartbeat triggers recovery
now += 1500; flushDueTimers();        // t = +21.5s -> unresponsive timer due window
for (let k = 0; k < 4; k++) {{ now += 1000; intervalFn(); }} // more ticks before gone!
wc.emit("render-process-gone", {{}}, {{ reason: "crashed", exitCode: 2 }}); // gone arrives, schedules 250ms reload
// Before 250ms reload fires, another unresponsive + heartbeat bursts arrive:
wc.emit("unresponsive");
intervalFn();
now += 300; flushDueTimers(); // 250ms reload executes

const afterIncident1 = {{
  recoveriesUsed: _wdRecoveries.length,
  forceCrashes,
  reloads: reloads.length,
  toasts: toasts.length,
  frozenIncidents: incidents.filter((x) => x[0] === "renderer-frozen").length,
}};

process.stdout.write(JSON.stringify({{ afterIncident1 }}) + "\\n");
""",
        tmp_path,
        "p2_3_single_flight",
    )

    assert out["afterIncident1"] == {
        "recoveriesUsed": 1,
        "forceCrashes": 1,
        "reloads": 1,
        "toasts": 1,
        "frozenIncidents": 1,
    }, f"Overlapping heartbeat + unresponsive consumed multiple recoveries: {out}"


# =========================================================================== #
# P2-4: External termination & next-generation crashes count toward breaker   #
# =========================================================================== #


@requires_node
def test_p2_4_external_kills_and_next_generation_crashes_count_toward_breaker(tmp_path):
    """1) External renderer termination (``reason === 'killed'`` with no active
          watchdog recovery) MUST count toward the breaker and trip
          ``recoveryExhausted()`` on the 4th kill.
       2) Once watchdog recovery's target generation exits and reloads into the
          next generation, an immediate crash/kill of the NEW generation inside
          the grace window MUST count as a distinct failure."""
    block = _lift("const WATCHDOG_PING_MS =", "function installRendererWatchdog(")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let now = 200000;
Date.now = () => now;
let shuttingDown = false, isQuitting = false, authToken = "tok";
const DAEMON_PORT = 8787;
let dialogs = 0, reloads = 0;
let intervalFn = null;

function fileLogger() {{ return () => {{}}; }}
function redactSecrets(s) {{ return s; }}
function fetch() {{ return Promise.resolve(); }}
function writeDesktopSetting() {{}}
class Notification {{ show() {{}} }}
const dialog = {{
  showMessageBox() {{
    dialogs += 1;
    return new Promise(() => {{}});
  }},
}};
const app = {{ relaunch() {{}}, quit() {{}} }};
const ipcMain = {{ on() {{}} }};

global.setTimeout = (fn) => {{ fn(); return {{ unref() {{}} }}; }};
global.clearTimeout = () => {{}};
global.setInterval = (fn) => {{ intervalFn = fn; return 1; }};
global.clearInterval = () => {{}};

let currentPid = 4100;
const wc = Object.assign(new EventEmitter(), {{
  isLoading: () => false,
  getOSProcessId: () => currentPid,
  send() {{}},
  forcefullyCrashRenderer() {{}},
  reload() {{ reloads += 1; currentPid += 1; }},
}});
let mainWin = Object.assign(new EventEmitter(), {{
  webContents: wc,
  isDestroyed: () => false,
  isVisible: () => true,
  isMinimized: () => false,
}});

{block}
installRendererWatchdog(mainWin);

// Part A: 3 unexpected external kills (reason: "killed", e.g. taskkill on renderer)
// must count toward _wdRecoveries, and a 4th must trip recoveryExhausted()!
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
const afterExt1 = _wdRecoveries.length;
now += 1000;
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
now += 1000;
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
const afterExt3 = {{ count: _wdRecoveries.length, reloads, dialogs }};
now += 1000;
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
const afterExt4 = {{ count: _wdRecoveries.length, reloads, dialogs }};

// Reset for Part B: watchdog kills gen N -> gen N exits (reason: "killed", counted ONCE)
// -> reloads into gen N+1 -> 500ms later (well inside 15s grace!) gen N+1 is killed/crashes:
// gen N+1's death MUST count as failure #2!
_wdRecoveries = [];
_wdExhaustedOpen = false;
_wdAutoHealPaused = false;
dialogs = 0;
reloads = 0;

for (let i = 0; i <= WATCHDOG_MISSED_LIMIT; i++) {{ now += 5000; intervalFn(); }}
// Watchdog's own kill arrives 200ms later:
now += 200;
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
const afterOwnKill = {{ count: _wdRecoveries.length, reloads }};
// 500ms later (still inside FORCE_CRASH_GRACE_MS), the NEW generation crashes/is killed!
now += 500;
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
const afterNextGenKill = {{ count: _wdRecoveries.length, reloads }};

process.stdout.write(JSON.stringify({{ afterExt1, afterExt3, afterExt4, afterOwnKill, afterNextGenKill }}) + "\\n");
""",
        tmp_path,
        "p2_4_breaker_attribution",
    )

    assert out["afterExt1"] == 1, f"External 'killed' bypassed breaker: {out}"
    assert out["afterExt3"] == {"count": 3, "reloads": 3, "dialogs": 0}
    assert out["afterExt4"] == {"count": 3, "reloads": 3, "dialogs": 1}, (
        f"4th external 'killed' did not trip recoveryExhausted: {out}"
    )
    assert out["afterOwnKill"] == {"count": 1, "reloads": 1}
    assert out["afterNextGenKill"] == {"count": 2, "reloads": 2}, (
        f"Next-generation termination inside grace window bypassed breaker: {out}"
    )


# =========================================================================== #
# P2-5: Paused watchdog continues heartbeat pings without unauthorized heal   #
# =========================================================================== #


@requires_node
def test_p2_5_paused_watchdog_continues_heartbeat_monitoring_and_recovers_from_deadlock(tmp_path):
    """Under the real ``preload.js`` contract (``watchdog:pong`` is ONLY sent in
    response to ``wc.send('watchdog:ping')``), pausing auto-recovery after
    clicking 'Not now' MUST keep sending ``watchdog:ping`` without initiating
    unauthorized recovery, so once the renderer becomes responsive again its
    pong automatically clears ``_wdAutoHealPaused``."""
    block = _lift("const WATCHDOG_PING_MS =", "function installRendererWatchdog(")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let now = 300000;
Date.now = () => now;
let shuttingDown = false, isQuitting = false, authToken = "tok";
const DAEMON_PORT = 8787;
let dialogs = 0, reloads = 0, forceCrashes = 0, pingsWhilePaused = 0;
let resolveDialog = null;
let intervalFn = null;
let pongHandler = null;
let rendererFrozen = true;

function fileLogger() {{ return () => {{}}; }}
function redactSecrets(s) {{ return s; }}
function fetch() {{ return Promise.resolve(); }}
function writeDesktopSetting() {{}}
class Notification {{ show() {{}} }}
const dialog = {{
  showMessageBox() {{
    dialogs += 1;
    return new Promise((r) => {{ resolveDialog = r; }});
  }},
}};
const app = {{ relaunch() {{}}, quit() {{}} }};
const ipcMain = {{ on(ch, fn) {{ if (ch === "watchdog:pong") pongHandler = fn; }} }};

global.setTimeout = (fn) => {{ fn(); return {{ unref() {{}} }}; }};
global.clearTimeout = () => {{}};
global.setInterval = (fn) => {{ intervalFn = fn; return 1; }};
global.clearInterval = () => {{}};

const wc = Object.assign(new EventEmitter(), {{
  isLoading: () => false,
  // Real preload.js behaviour: renderer ONLY pongs when main sends watchdog:ping
  // AND the renderer main thread is not frozen!
  send(ch) {{
    if (ch === "watchdog:ping") {{
      if (_wdAutoHealPaused) pingsWhilePaused += 1;
      if (!rendererFrozen && pongHandler) pongHandler();
    }}
  }},
  forcefullyCrashRenderer() {{ forceCrashes += 1; }},
  reload() {{ reloads += 1; }},
}});
let mainWin = Object.assign(new EventEmitter(), {{
  webContents: wc,
  isDestroyed: () => false,
  isVisible: () => true,
  isMinimized: () => false,
}});

{block}
installRendererWatchdog(mainWin);

// Trip the breaker (3 recoveries + 4th freeze -> dialog opens).
for (let f = 0; f < 3; f++) {{
  for (let i = 0; i <= WATCHDOG_MISSED_LIMIT; i++) {{ now += 5000; intervalFn(); }}
  now += 1000;
  wc.emit("render-process-gone", {{}}, {{ reason: "crashed", exitCode: 2 }});
}}
for (let i = 0; i <= WATCHDOG_MISSED_LIMIT; i++) {{ now += 5000; intervalFn(); }}

(async () => {{
  // User clicks "Not now" (response: 2) -> _wdAutoHealPaused = true.
  resolveDialog({{ response: 2 }});
  await Promise.resolve();

  const crashesBeforePauseTicks = forceCrashes;
  const reloadsBeforePauseTicks = reloads;

  // Renderer is STILL frozen for 6 ticks (30s), AND even ages past the 5-minute
  // breaker window while paused: NO unauthorized recovery or dialog may occur!
  for (let i = 0; i < 6; i++) {{ now += 60000; intervalFn(); }}
  wc.emit("unresponsive");
  const stillFrozenWhilePaused = {{
    paused: _wdAutoHealPaused,
    pingsWhilePaused,
    unauthorizedCrashes: forceCrashes - crashesBeforePauseTicks,
    unauthorizedReloads: reloads - reloadsBeforePauseTicks,
    dialogs,
  }};

  // Now the renderer unfreezes on its own (without user clicking Reload UI)!
  // Next heartbeat tick MUST send watchdog:ping -> preload replies watchdog:pong
  // -> _wdAutoHealPaused clears automatically!
  rendererFrozen = false;
  now += 5000;
  intervalFn();
  const afterRendererRecovers = {{
    paused: _wdAutoHealPaused,
    missed: _wdMissed,
  }};

  process.stdout.write(JSON.stringify({{ stillFrozenWhilePaused, afterRendererRecovers }}) + "\\n");
}})();
""",
        tmp_path,
        "p2_5_paused_watchdog_deadlock",
    )

    assert out["stillFrozenWhilePaused"]["paused"] is True
    assert out["stillFrozenWhilePaused"]["pingsWhilePaused"] >= 6, (
        f"Heartbeat monitoring stopped sending pings while paused (deadlock!): {out}"
    )
    assert out["stillFrozenWhilePaused"]["unauthorizedCrashes"] == 0
    assert out["stillFrozenWhilePaused"]["unauthorizedReloads"] == 0
    assert out["stillFrozenWhilePaused"]["dialogs"] == 1
    assert out["afterRendererRecovers"] == {"paused": False, "missed": 0}, (
        f"Paused watchdog failed to detect renderer responsiveness via ping/pong: {out}"
    )


# =========================================================================== #
# P2-6: Process identity, PID reuse, bounded retries, survivor reporting      #
# =========================================================================== #


def test_p2_6_pid_reuse_protection_bounded_retries_and_survivor_reporting(monkeypatch, caplog):
    """Unit-level adversarial test of verified termination in ``core.procs``:
    1) A PID whose ``CreationTime`` changed (PID reuse) or left the job MUST NOT
       be terminated.
    2) A transient ``TerminateProcess`` failure retries boundedly until the
       target exits.
    3) A stubborn process that survives all bounded retries is logged and
       reported as a survivor."""
    assert hasattr(procs, "_terminate_verified_pid"), (
        "core.procs lacks verified PID-identity / bounded-retry termination"
    )

    # Case 1: PID reuse — expected_ctime=100, live process at same PID has ctime=999
    terminated_handles: list[int] = []

    class FakeK32:
        def OpenProcess(self, access, inherit, pid):
            return 7000 + int(pid)

        def GetExitCodeProcess(self, h, code_ptr):
            code_ptr._obj.value = 259  # STILL_ACTIVE
            return 1

        def TerminateProcess(self, h, code):
            terminated_handles.append(h)
            return 1

        def WaitForSingleObject(self, h, ms):
            return 0

        def CloseHandle(self, h):
            return 1

    monkeypatch.setattr(procs, "_process_ctime_from_handle", lambda h, k=None: 999)
    fake_kernel = types.SimpleNamespace(
        k32=FakeK32(),
        w=types.SimpleNamespace(DWORD=lambda v=0: types.SimpleNamespace(_obj=None, value=v)),
        ctypes=types.SimpleNamespace(byref=lambda obj: types.SimpleNamespace(_obj=obj)),
    )
    monkeypatch.setattr(procs, "_kernel", lambda: fake_kernel)

    reused_ok = procs._terminate_verified_pid(4242, expected_ctime=100)
    assert reused_ok is True
    assert terminated_handles == [], "TerminateProcess was called on a reused PID!"

    # Case 2: Transient failure on attempts 1 & 2, exits on attempt 3
    attempts = 0
    alive = True

    class RetryK32(FakeK32):
        def GetExitCodeProcess(self, h, code_ptr):
            code_ptr._obj.value = 259 if alive else 1
            return 1

        def TerminateProcess(self, h, code):
            nonlocal attempts, alive
            attempts += 1
            if attempts >= 3:
                alive = False
                return 1
            return 0

        def WaitForSingleObject(self, h, ms):
            return 0 if not alive else 0x00000102  # WAIT_TIMEOUT

    monkeypatch.setattr(procs, "_process_ctime_from_handle", lambda h, k=None: 555)
    fake_kernel.k32 = RetryK32()
    assert procs._terminate_verified_pid(5150, expected_ctime=555) is True
    assert attempts == 3

    # Case 3: Stubborn survivor refuses all bounded retries -> returns False and logs survivor
    alive = True

    class StubbornK32(FakeK32):
        def GetExitCodeProcess(self, h, code_ptr):
            code_ptr._obj.value = 259
            return 1

        def TerminateProcess(self, h, code):
            return 0

        def WaitForSingleObject(self, h, ms):
            return 0x00000102

    fake_kernel.k32 = StubbornK32()
    with caplog.at_level(logging.WARNING):
        survived = procs._terminate_verified_pid(6160, expected_ctime=555)
    assert survived is False


# =========================================================================== #
# Expanded adversarial, end-to-end tool, saturation & browser-safety tests    #
# =========================================================================== #


@requires_node
def test_p1_1_inflight_async_probes_and_ipc_handlers_blocked_across_relaunch_and_before_quit(tmp_path):
    """Adversarial interleaving:
    1) ``requestUpdateInstall()``, ``installWhenIdle()``, and ``applyPendingUpdate()``
       start their async probes/hashing BEFORE a restart is triggered, and resolve
       AFTER ``disarmUpdaterForRestart()`` latches ``_restartingApp = true``.
       None of them may call ``quitAndInstall`` or ``markUpdatePending``.
    2) ``update:check`` and ``update:apply`` IPC handlers reject work while blocked.
    3) ``verifyPendingUpdateBeforeQuit()`` disarms any residual state when
       ``_restartingApp`` is latched."""
    restart_helpers = _slice_between("let _restartingApp =", "// --- Per-install auth token")
    apply_block = _lift("async function applyPendingUpdate(")
    idle_block = _lift("const INSTALL_WHEN_IDLE_MS =", "function installWhenIdle(")
    req_block = _lift("function requestUpdateInstall(")
    verify_quit_fn = _lift("async function verifyPendingUpdateBeforeQuit(")
    ipc_check = _slice_between('ipcMain.handle("update:check"', "\n}\n\n// --- System tray")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let shuttingDown = false;
let isQuitting = false;
let pendingUpdateInfo = {{ version: "1.833.3" }};
let updateInstallInFlight = false;
let updatePromptInFlight = false;
let _updateRetryTimer = null;
let _inFlight = null;
let _updateState = {{ status: "downloaded", version: "1.833.3" }};
let _updateSource = "manifest";
const ACTIVITY_PROBE_TIMEOUT_MS = 3000;
const UPDATE_TIDY_SHUTDOWN_MS = 5000;

let quitAndInstallCalls = 0;
let markPendingCalls = 0;
let initUpdaterCalls = 0;
let _autoUpdater = Object.assign(new EventEmitter(), {{
  autoInstallOnAppQuit: true,
  quitAndInstall() {{ quitAndInstallCalls += 1; }},
}});
const app = {{ relaunch() {{}} }};
let tray = {{ setToolTip() {{}} }};
const dialog = {{ showMessageBoxSync() {{ return 0; }} }};

let resolveHash = null;
let resolveActivity = null;
let intervalCb = null;
global.setInterval = (fn) => {{ intervalCb = fn; return 77; }};
global.clearInterval = () => {{ intervalCb = null; }};

function cachedInstallerStateAsync() {{
  return new Promise((r) => {{ resolveHash = r; }});
}}
function probeDaemonActivity() {{
  return new Promise((r) => {{ resolveActivity = r; }});
}}
function dropPendingIfOffChannel() {{ return false; }}
function abortUpdateInstall() {{ updateInstallInFlight = false; }}
function markUpdatePending() {{ markPendingCalls += 1; }}
function requestDaemonShutdown() {{ return Promise.resolve(true); }}
function killChild() {{}}
function quitCodeHost() {{ return Promise.resolve(true); }}
function codeHostHome() {{ return "home"; }}
function shutdown() {{ shuttingDown = true; }}
function sweepOrphanDaemons() {{}}
function respawnStoppedServices() {{}}
function desktopLog() {{}}
function describeBusyWork() {{ return "busy"; }}
function isTrustedDashboardSender() {{ return true; }}
function initUpdater() {{ initUpdaterCalls += 1; return _autoUpdater; }}
function _emitUpdateState(p) {{ _updateState = {{ ..._updateState, ...p }}; }}
function runUpdateCheck() {{ return Promise.resolve(); }}
function friendlyStableError(m) {{ return m; }}
function friendlyUpdateError(m) {{ return m; }}

const ipcHandlers = {{}};
const ipcMain = {{
  handle(ch, fn) {{ ipcHandlers[ch] = fn; }},
}};

{restart_helpers}
{apply_block}
{idle_block}
{req_block}
{verify_quit_fn}
function registerUpdateIpc() {{
{ipc_check}
}}
registerUpdateIpc();

(async () => {{
  // A) Start applyPendingUpdate() -> parked inside cachedInstallerStateAsync().
  const applyPromise = applyPendingUpdate();
  // Trigger app.relaunch() while hashing is still in flight!
  app.relaunch();
  resolveHash("ok");
  await applyPromise;
  const afterMidHashRestart = {{
    quitAndInstallCalls,
    markPendingCalls,
    updateInstallInFlight,
    restarting: _restartingApp,
  }};

  // B) Reset flags to test requestUpdateInstall() + installWhenIdle() in-flight probes
  _restartingApp = false;
  isQuitting = false;
  shuttingDown = false;
  pendingUpdateInfo = {{ version: "1.833.3" }};
  _autoUpdater.autoInstallOnAppQuit = true;
  installWhenIdle();
  intervalCb(); // starts probeDaemonActivity
  const resolveIdleProbe = resolveActivity;
  requestUpdateInstall(); // starts another probeDaemonActivity
  const resolveReqProbe = resolveActivity;

  // Now restart begins BEFORE those activity probes resolve:
  disarmUpdaterForRestart();
  resolveIdleProbe({{ busy: false }});
  resolveReqProbe({{ busy: false }});
  await Promise.resolve();
  await Promise.resolve();

  // C) IPC handlers update:check and update:apply while _restartingApp is true:
  const ipcApplyRes = ipcHandlers["update:apply"]({{}});
  await ipcHandlers["update:check"]({{}});

  // D) verifyPendingUpdateBeforeQuit enforces disarm if pendingUpdateInfo were non-null:
  pendingUpdateInfo = {{ version: "1.833.3" }};
  _autoUpdater.autoInstallOnAppQuit = true;
  await verifyPendingUpdateBeforeQuit();

  process.stdout.write(JSON.stringify({{
    afterMidHashRestart,
    quitAndInstallCalls,
    markPendingCalls,
    ipcApplyRes,
    initUpdaterCalls,
    finalPending: pendingUpdateInfo,
    finalAutoInstall: _autoUpdater.autoInstallOnAppQuit,
  }}) + "\\n");
}})();
""",
        tmp_path,
        "p1_1_adversarial_inflight",
    )

    assert out["afterMidHashRestart"] == {
        "quitAndInstallCalls": 0,
        "markPendingCalls": 0,
        "updateInstallInFlight": False,
        "restarting": True,
    }
    assert out["quitAndInstallCalls"] == 0
    assert out["markPendingCalls"] == 0
    assert out["ipcApplyRes"] is False
    assert out["initUpdaterCalls"] == 0
    assert out["finalPending"] is None
    assert out["finalAutoInstall"] is False


@requires_node
def test_p2_3_reverse_ordering_unresponsive_first_then_heartbeat_and_shutdown_guard(tmp_path):
    """Reverse adversarial ordering:
    - Chromium ``unresponsive`` timer fires FIRST and initiates recovery.
    - While ``forcefullyCrashRenderer`` is still waiting for ``render-process-gone``,
      4 missed heartbeat intervals fire AND another ``unresponsive`` event arrives.
    - Only 1 breaker slot is consumed and 1 crash initiated.
    - Finally, ``render-process-gone`` arriving during ``isQuitting = true`` does
      not schedule a reload or consume a breaker slot."""
    block = _lift("const WATCHDOG_PING_MS =", "function installRendererWatchdog(")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let now = 500000;
Date.now = () => now;
let shuttingDown = false, isQuitting = false, authToken = "tok";
const DAEMON_PORT = 8787;
let reloads = 0, forceCrashes = 0;
let intervalFn = null;
let timers = [];
let nextId = 1;

function fileLogger() {{ return () => {{}}; }}
function redactSecrets(s) {{ return s; }}
function fetch() {{ return Promise.resolve(); }}
function writeDesktopSetting() {{}}
class Notification {{ show() {{}} }}
const dialog = {{ showMessageBox() {{ return new Promise(() => {{}}); }} }};
const app = {{ relaunch() {{}}, quit() {{}} }};
const ipcMain = {{ on() {{}} }};

global.setTimeout = (fn, ms) => {{
  const id = nextId++;
  timers.push({{ id, due: now + (Number(ms) || 0), fn }});
  return {{ id, unref() {{}} }};
}};
global.clearTimeout = (h) => {{
  const id = h && typeof h === "object" ? h.id : h;
  timers = timers.filter((t) => t.id !== id);
}};
global.setInterval = (fn) => {{ intervalFn = fn; return 1; }};
global.clearInterval = () => {{}};
function flushDue() {{
  timers.sort((a, b) => a.due - b.due);
  while (timers.length && timers[0].due <= now) timers.shift().fn();
}}

const wc = Object.assign(new EventEmitter(), {{
  isLoading: () => false,
  send() {{}},
  forcefullyCrashRenderer() {{ forceCrashes += 1; }},
  reload() {{ reloads += 1; }},
}});
let mainWin = Object.assign(new EventEmitter(), {{
  webContents: wc,
  isDestroyed: () => false,
  isVisible: () => true,
  isMinimized: () => false,
}});

{block}
installRendererWatchdog(mainWin);

// 1) unresponsive fires first -> 5s later triggers recoverRenderer("unresponsive")
wc.emit("unresponsive");
now += 5000;
flushDue();
// 2) Before render-process-gone arrives, 5 heartbeat intervals + another unresponsive fire
for (let i = 0; i < 5; i++) {{ now += 2000; intervalFn(); }}
wc.emit("unresponsive");
flushDue();
// 3) render-process-gone arrives and completes 250ms reload
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
now += 300;
flushDue();
const afterReverse = {{ count: _wdRecoveries.length, forceCrashes, reloads }};

// 4) During shutdown (isQuitting=true), render-process-gone does nothing
isQuitting = true;
wc.emit("render-process-gone", {{}}, {{ reason: "killed", exitCode: 1 }});
now += 500;
flushDue();
const afterQuitGone = {{ count: _wdRecoveries.length, reloads }};

process.stdout.write(JSON.stringify({{ afterReverse, afterQuitGone }}) + "\\n");
""",
        tmp_path,
        "p2_3_reverse_ordering",
    )

    assert out["afterReverse"] == {"count": 1, "forceCrashes": 1, "reloads": 1}
    assert out["afterQuitGone"] == {"count": 1, "reloads": 1}


@pytest.mark.asyncio
@pytest.mark.skipif(not WINDOWS, reason="Windows Job objects and PE GUI subsystem")
async def test_p1_2_shell_tool_and_runcode_propagate_headless_termination_to_agent(
    tmp_path, monkeypatch
):
    """End-to-end tool contract: ``SandboxedShellTool`` and ``RunCodeTool``
    propagate ``ok=False`` and a clear incomplete-execution / timeout error to
    the calling agent when a script's launcher exits 0 leaving a wedged
    headless browser that must be forcibly terminated, while reporting ``ok=True``
    when the detached headless browser finishes cleanly."""
    from iron_jarvis.core.config import Config
    from iron_jarvis.sandbox.shell_tool import SandboxedShellTool
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.runcode import RunCodeTool

    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("no pythonw.exe beside this interpreter")

    procs.end_all()
    monkeypatch.setattr(procs, "HEADLESS_DRAIN_S", 0.25)

    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    cfg = Config(home=home, project_root=ws)
    ctx = ToolContext(
        workspace=ws,
        session_id="sess-agent-p1-2",
        agent_run_id="run-p1-2",
        event_bus=None,
        engine=None,
        config=cfg,
    )

    pid_file = ws / "headless_tool.pid"
    wedged_child = (
        "import os, pathlib, time; "
        f"pathlib.Path(r'{pid_file}').write_text(str(os.getpid())); "
        "time.sleep(120)"
    )
    script_code = "\n".join(
        [
            "import pathlib, subprocess, time",
            f"p = pathlib.Path(r'{pid_file}')",
            "p.unlink(missing_ok=True)",
            f"subprocess.Popen([r'{pythonw}', '-c', {wedged_child!r}, '--headless=new'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
            "for _ in range(200):",
            "    if p.exists() and p.read_text().strip():",
            "        break",
            "    time.sleep(0.02)",
            "print('launcher exited 0')",
        ]
    )
    launcher_py = ws / "run_shot.py"
    launcher_py.write_text(script_code, encoding="utf-8")

    shell_tool = SandboxedShellTool()
    runcode_tool = RunCodeTool()

    h_pid = None
    try:
        # 1) SandboxedShellTool -> ok=False, data["terminated"] is True, error names headless termination
        shell_res = await shell_tool.execute(
            {"command": f'"{sys.executable}" "{launcher_py}"'},
            ctx,
        )
        h_pid = int(pid_file.read_text().strip())
        assert _wait_pid_gone(h_pid)
        assert shell_res.ok is False, f"Shell tool reported ok=True after forced termination: {shell_res}"
        assert shell_res.data.get("terminated") is True
        assert shell_res.data.get("returncode") != 0
        assert "headless browser" in (shell_res.error or "").lower()

        # 2) RunCodeTool -> ok=False, exit_code != 0, error explains forced termination
        rc_res = await runcode_tool.execute(
            {"language": "python", "code": script_code, "timeout_s": 20},
            ctx,
        )
        h_pid = int(pid_file.read_text().strip())
        assert _wait_pid_gone(h_pid)
        assert rc_res.ok is False, f"RunCode tool reported ok=True after forced termination: {rc_res}"
        assert rc_res.data.get("exit_code") != 0
        assert "headless browser" in (rc_res.error or "").lower()
    finally:
        procs.end_all()
        _force_kill(h_pid)


@pytest.mark.skipif(not WINDOWS, reason="Windows Job objects, priority classes, and PE GUI subsystem")
def test_p2_6_windows_multi_tree_saturation_and_legitimate_browser_preservation(
    tmp_path, monkeypatch
):
    """Windows process-tree saturation + legitimate browser session preservation:
    - Spawns 3 concurrent detached ``--headless=new`` trees (each with nested
      ``--type=gpu-process`` and ``--type=renderer`` workers doing active CPU loops)
      to exercise multi-tree saturation, Below-Normal priority lowering, and
      verified multi-pass tree termination.
    - Simultaneously spawns:
      (a) a legitimate interactive browser session tree (GUI binary with URL arg,
          NO ``--headless`` flag, plus its ``--type=renderer`` tab worker),
      (b) a user GUI app with a positional argument named ``screenshot``
          (``pythonw.exe ... screenshot`` — NOT a ``--screenshot`` flag!), and
      (c) an intentionally persistent console service (``python.exe``).
    - Verifies:
      1) Every headless root and nested worker is lowered from Normal priority
         during drain, then forcibly terminated and confirmed dead.
      2) ``Result`` reports ``terminated=True`` and ``returncode != 0``.
      3) The legitimate interactive browser root AND its ``--type=renderer`` tab
         worker, the ``pythonw.exe ... screenshot`` user GUI app, and the console
         service ALL survive command completion undisturbed!"""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        pytest.skip("no pythonw.exe beside this interpreter")

    # Also unit-verify positional filename safety on _is_headless_cmdline:
    assert procs._is_headless_cmdline(["notepad.exe", "headless"]) is False
    assert procs._is_headless_cmdline(["notepad.exe", "screenshot"]) is False
    assert procs._is_headless_cmdline(["msedge.exe", "--", "--headless"]) is False

    procs.end_all()
    monkeypatch.setattr(procs, "HEADLESS_DRAIN_S", 0.35)

    headless_files = [tmp_path / f"h_root_{i}.pid" for i in range(3)]
    gpu_files = [tmp_path / f"h_gpu_{i}.pid" for i in range(3)]
    ren_files = [tmp_path / f"h_ren_{i}.pid" for i in range(3)]
    prio_dir = tmp_path / "observed_below_normal"
    prio_dir.mkdir()
    legit_browser_file = tmp_path / "legit_browser.pid"
    legit_tab_file = tmp_path / "legit_tab.pid"
    positional_gui_file = tmp_path / "positional_gui.pid"
    console_srv_file = tmp_path / "console_srv.pid"

    # Active CPU spin + one-shot per-PID priority marker (never re-truncating a
    # shared file while TerminateProcess races the loop).
    busy_worker = (
        "import os, pathlib, sys, time, psutil\n"
        "pid = os.getpid()\n"
        "pathlib.Path(sys.argv[1]).write_text(str(pid))\n"
        "p = psutil.Process(pid)\n"
        f"mark = pathlib.Path(r'{prio_dir}') / f'{{pid}}.ok'\n"
        "noted = False\n"
        "end = time.monotonic() + 60\n"
        "x = 0\n"
        "while time.monotonic() < end:\n"
        "    for _ in range(5000): x = (x + 1) & 0xFFFF\n"
        "    if not noted and p.nice() == psutil.BELOW_NORMAL_PRIORITY_CLASS:\n"
        "        tmp = mark.with_suffix('.tmp')\n"
        "        tmp.write_text('below_normal')\n"
        "        os.replace(tmp, mark)\n"
        "        noted = True\n"
        "    time.sleep(0.005)\n"
    )
    busy_script = tmp_path / "busy_worker.py"
    busy_script.write_text(busy_worker, encoding="utf-8")

    headless_root_script = tmp_path / "headless_root.py"
    headless_root_script.write_text(
        "\n".join(
            [
                "import os, pathlib, subprocess, sys, time",
                "root_f, gpu_f, ren_f = sys.argv[1], sys.argv[2], sys.argv[3]",
                f"subprocess.Popen([r'{pythonw}', r'{busy_script}', gpu_f, '--type=gpu-process'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                f"subprocess.Popen([r'{pythonw}', r'{busy_script}', ren_f, '--type=renderer'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                "pathlib.Path(root_f).write_text(str(os.getpid()))",
                "time.sleep(120)",
            ]
        ),
        encoding="utf-8",
    )

    hold_script = tmp_path / "hold.py"
    hold_script.write_text(
        "import os, pathlib, sys, time\n"
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "time.sleep(120)\n",
        encoding="utf-8",
    )

    legit_browser_script = tmp_path / "msedge_interactive.py"
    legit_browser_script.write_text(
        "\n".join(
            [
                "import os, pathlib, subprocess, sys, time",
                f"subprocess.Popen([r'{pythonw}', r'{hold_script}', r'{legit_tab_file}', '--type=renderer'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
                f"pathlib.Path(r'{legit_browser_file}').write_text(str(os.getpid()))",
                "time.sleep(120)",
            ]
        ),
        encoding="utf-8",
    )

    all_pid_files = [
        *headless_files,
        *gpu_files,
        *ren_files,
        legit_browser_file,
        legit_tab_file,
        positional_gui_file,
        console_srv_file,
    ]
    master_launcher = tmp_path / "master_launch.py"
    spawn_lines = [
        "import pathlib, subprocess, time",
    ]
    for i in range(3):
        spawn_lines.append(
            f"subprocess.Popen([r'{pythonw}', r'{headless_root_script}', r'{headless_files[i]}', "
            f"r'{gpu_files[i]}', r'{ren_files[i]}', '--headless=new'], "
            "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
        )
    # Legitimate interactive browser session + tab worker
    spawn_lines.append(
        f"subprocess.Popen([r'{pythonw}', r'{legit_browser_script}', 'https://example.com'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
    )
    # User GUI app with positional argument 'screenshot' (not a switch!)
    spawn_lines.append(
        f"subprocess.Popen([r'{pythonw}', r'{hold_script}', r'{positional_gui_file}', 'screenshot'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
    )
    # Intentionally persistent console server
    spawn_lines.append(
        f"subprocess.Popen([r'{sys.executable}', r'{hold_script}', r'{console_srv_file}'], "
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)"
    )
    spawn_lines.extend(
        [
            f"files = {[str(p) for p in all_pid_files]!r}",
            "for _ in range(400):",
            "    if all(pathlib.Path(f).exists() and pathlib.Path(f).read_text().strip() for f in files):",
            "        break",
            "    time.sleep(0.03)",
        ]
    )
    master_launcher.write_text("\n".join(spawn_lines), encoding="utf-8")

    spawned_pids: list[int] = []
    try:
        with procs.owned_by("sess-saturation"):
            res = procs.run_to_files(
                [sys.executable, str(master_launcher)],
                timeout=30,
                no_window=False,
                keep_windows=True,
                breakaway_ok=False,
            )

        for pf in all_pid_files:
            spawned_pids.append(int(pf.read_text().strip()))

        headless_pids = [int(pf.read_text().strip()) for pf in (*headless_files, *gpu_files, *ren_files)]
        legit_root_pid = int(legit_browser_file.read_text().strip())
        legit_tab_pid = int(legit_tab_file.read_text().strip())
        pos_gui_pid = int(positional_gui_file.read_text().strip())
        srv_pid = int(console_srv_file.read_text().strip())

        assert res.terminated is True and res.returncode != 0
        assert any(
            m.read_text().strip() == "below_normal" for m in prio_dir.glob("*.ok")
        ), "saturated headless browser workers were not lowered to Below-Normal priority"
        for hpid in headless_pids:
            assert _wait_pid_gone(hpid), f"headless tree pid {hpid} leaked!"

        # Legitimate interactive browser + tab worker, positional-filename GUI app,
        # and persistent console service MUST ALL still be alive!
        assert not _gone(legit_root_pid), "legitimate interactive browser root was destroyed!"
        assert not _gone(legit_tab_pid), "legitimate interactive browser tab worker was destroyed!"
        assert not _gone(pos_gui_pid), "GUI app with positional 'screenshot' arg was destroyed!"
        assert not _gone(srv_pid), "intentionally persistent console service was destroyed!"

        # Ending the session stops ONLY the console service, still sparing interactive browser & GUI apps!
        stopped = procs.end_session("sess-saturation")
        assert srv_pid in stopped
        assert _wait_pid_gone(srv_pid)
        assert not _gone(legit_root_pid)
        assert not _gone(legit_tab_pid)
        assert not _gone(pos_gui_pid)
    finally:
        procs.end_all()
        for pid in spawned_pids:
            _force_kill(pid)


@requires_node
def test_p2_6_desktop_kill_child_and_linux_sweep_pid_reuse_retries_and_survivors(tmp_path):
    """Desktop-side verified cleanup (``killChild`` & ``waitAndKillLinuxPidsSync``):
    1) Windows ``killChild`` with a real ``_handle`` retries up to 3 times when
       ``taskkill`` fails and the child stays alive, reporting a surviving PID
       explicitly in logs when it refuses to exit, and never calls ``process.kill(pid)``
       once ``child.exitCode !== null`` (PID-reuse guard).
    2) Linux ``waitAndKillLinuxPidsSync`` checks ``/proc/<pid>/stat`` ``starttime``
       so a recycled PID is never sent ``SIGKILL``, and logs + returns surviving
       PIDs after bounded ``SIGKILL`` retries."""
    kill_fn = _lift("function killChild(")
    linux_wait_fn = _lift("function _sleepSyncMs(", "function waitAndKillLinuxPidsSync(")

    out = _run_node(
        f"""
const fs = require("fs");
const path = require("path");
Object.defineProperty(process, "platform", {{ value: "win32" }});

const warnings = [], errors = [], fileLines = [], killSignals = [];
function spawnSync() {{
  return {{ status: null, error: new Error("ETIMEDOUT") }};
}}
function desktopLog(lvl, ...args) {{
  if (lvl === "warn") warnings.push(args.join(" "));
  if (lvl === "error") errors.push(args.join(" "));
}}
function fileLogger() {{ return (line) => fileLines.push(line); }}
console.log = () => {{}};

const origProcessKill = process.kill;
let stubbornAlive = true;
process.kill = (pid, sig) => {{
  killSignals.push([pid, sig === undefined ? "TERM" : sig]);
  if (pid === 7070 && stubbornAlive) return true;
  const e = new Error("ESRCH");
  e.code = "ESRCH";
  throw e;
}};

{linux_wait_fn}
{kill_fn}

// A) Stubborn real-handle Windows child (pid 7070) survives all 3 retries -> logged!
const stubbornChild = {{
  pid: 7070,
  _handle: {{}},
  exitCode: null,
  signalCode: null,
  kill() {{ return false; }},
}};
killChild(stubbornChild, "daemon", "watchdog");
const winSurvivorErrors = errors.slice();
const winSurvivorFile = fileLines.slice();
const win7070Terms = killSignals.filter((x) => x[0] === 7070 && x[1] === "TERM").length;

// B) Child whose child.kill() reaps it immediately (sets exitCode=1) -> process.kill(pid)
// MUST NOT be called on the raw integer PID (protects against instant PID reuse!).
killSignals.length = 0;
const reapedChild = {{
  pid: 8080,
  _handle: {{}},
  exitCode: null,
  signalCode: null,
  kill() {{ this.exitCode = 1; return true; }},
}};
killChild(reapedChild, "daemon", "watchdog");
const rawPidKillsAfterReap = killSignals.filter((x) => x[0] === 8080);

// C) Linux waitAndKillLinuxPidsSync: PID 901 gets reused (starttime changes from 111 to 999),
// while PID 902 is a stubborn EPERM survivor across all 3 SIGKILL retries!
const fakeProc = {json.dumps(str(tmp_path / "fake_proc"))};
fs.mkdirSync(path.join(fakeProc, "901"), {{ recursive: true }});
fs.mkdirSync(path.join(fakeProc, "902"), {{ recursive: true }});
const makeStat = (pid, state, startTime) => {{
  const rest = Array(20).fill("0");
  rest[19] = String(startTime);
  return `${{pid}} (ironjarvis) ${{state}} ` + rest.slice(1).join(" ");
}};
fs.writeFileSync(path.join(fakeProc, "901", "stat"), makeStat(901, "R", 111));
fs.writeFileSync(path.join(fakeProc, "902", "stat"), makeStat(902, "D", 222));

const LINUX_SWEEP_WAIT_MS = 10;
const LINUX_SWEEP_POLL_MS = 5;
const linuxSignals = [];
warnings.length = 0;
// Simulate PID 901 exiting and immediately being reused with starttime=999 BEFORE SIGKILL phase:
let checks901 = 0;
process.kill = (pid, sig) => {{
  if (sig === 0) {{
    if (pid === 901) {{
      checks901 += 1;
      if (checks901 >= 1) {{
        fs.writeFileSync(path.join(fakeProc, "901", "stat"), makeStat(901, "R", 999));
      }}
      return true;
    }}
    if (pid === 902) {{
      const err = new Error("EPERM");
      err.code = "EPERM";
      throw err;
    }}
  }}
  linuxSignals.push([pid, sig]);
  if (pid === -902 || pid === 902) {{
    const err = new Error("EPERM");
    err.code = "EPERM";
    throw err;
  }}
  return true;
}};

const linuxSurvivors = waitAndKillLinuxPidsSync([901, 902], fakeProc);
process.kill = origProcessKill;

process.stdout.write(JSON.stringify({{
  win7070Terms,
  winSurvivorErrors,
  winSurvivorFile,
  rawPidKillsAfterReap,
  linuxSignals,
  linuxSurvivors,
  linuxWarnings: warnings,
}}) + "\\n");
""",
        tmp_path,
        "p2_6_desktop_and_linux_verified_kill",
    )

    assert out["win7070Terms"] == 3
    assert any("survived 3 termination retries" in e for e in out["winSurvivorErrors"]), out
    assert any("survived termination retries pid=7070" in ln for ln in out["winSurvivorFile"]), out
    assert out["rawPidKillsAfterReap"] == [], (
        f"process.kill(pid) was called on raw PID after child handle already exited: {out}"
    )
    # Reused PID 901 MUST NOT receive SIGKILL (-901 or 901); stubborn PID 902 is reported!
    assert not any(abs(pid) == 901 and sig == "SIGKILL" for pid, sig in out["linuxSignals"]), (
        f"SIGKILL sent to reused Linux PID 901: {out['linuxSignals']}"
    )
    assert out["linuxSurvivors"] == [902]
    assert any("902" in w and "survived SIGKILL" in w for w in out["linuxWarnings"]), out


# =========================================================================== #
# Round-2 independent diff-audit regression pins                              #
# =========================================================================== #


@requires_node
def test_review_round2_desktop_os_shutdown_pending_marker_popout_pause_and_win_sweep(tmp_path):
    """Pins all desktop round-2 diff-audit catches:
    1.1) Concurrent restart during ``applyPendingUpdate()``'s post-hash shutdown
         awaits clears ``.update-pending.json`` (``clearUpdatePending``) and never
         calls ``quitAndInstall``; off-channel drop during that await restores
         ``isQuitting = false`` and calls ``respawnStoppedServices()``.
    1.2) ``markWindowsSessionEnding`` disarms ``autoInstallOnAppQuit`` and
         ``pendingUpdateInfo`` WITHOUT setting ``isQuitting = true``; second
         termination signal in ``handleTerminationSignal`` disarms updater before
         ``app.exit(0)``.
    4/5.1) Pop-out exhaustion parents dialog to the pop-out window even when
           ``mainWin`` is hidden/null, keeps per-popout pause independent of
           ``mainWin``'s 5s ``watchdog:pong``, and clears stale ``_wdAutoHealPaused``
           when ``mainWin`` closes / reattaches.
    6.1) Windows ``sweepOrphanDaemons`` falls back to bounded direct termination
         retries when ``taskkill`` times out on WMI and logs surviving PIDs."""
    restart_helpers = _slice_between("let _restartingApp =", "// --- Per-install auth token")
    session_end_fn = _lift("function markWindowsSessionEnding(")
    term_sig_fn = _lift("function handleTerminationSignal(")
    sweep_fn = _lift("function sweepOrphanDaemons(")
    sleep_fn = _lift("function _sleepSyncMs(")
    apply_fn = _lift("async function applyPendingUpdate(")
    watchdog_block = _lift("const WATCHDOG_PING_MS =", "function reloadUI(")
    popout_fn = _lift("function installPopoutCrashReload(")

    out = _run_node(
        f"""
const {{ EventEmitter }} = require("events");
let shuttingDown = false, isQuitting = false, quitProcessed = false, windowsSessionEnding = false;
let _daemonClaimedThisSession = false;
let pendingUpdateInfo = null, updateInstallInFlight = false;
let _inFlight = null, installWhenIdleTimer = null, _updateRetryTimer = null;
let authToken = "tok";
const DAEMON_PORT = 8787;
const UPDATE_TIDY_SHUTDOWN_MS = 5000;

let pendingMarkerPresent = false;
let quitAndInstallCalls = 0;
let respawnCalls = 0;
let dialogParents = [];
let dialogResponse = 2; // "Not now"
const errors = [], warnings = [];

let _autoUpdater = Object.assign(new EventEmitter(), {{
  autoInstallOnAppQuit: true,
  quitAndInstall() {{ quitAndInstallCalls += 1; }},
}});
const app = {{
  relaunch() {{}},
  quit() {{}},
  exit() {{}},
}};
const dialog = {{
  showMessageBox(parent, _opts) {{
    dialogParents.push(parent && parent.name ? parent.name : "unknown");
    return Promise.resolve({{ response: dialogResponse }});
  }},
}};
class Notification {{ show() {{}} }}
let mainWin = null;
let daemonProc = null;

function markUpdatePending() {{ pendingMarkerPresent = true; }}
function clearUpdatePending() {{ pendingMarkerPresent = false; }}
function cachedInstallerStateAsync() {{ return Promise.resolve("ok"); }}
function cachedInstallerState() {{ return "ok"; }}
let dropNow = false;
function dropPendingIfOffChannel() {{
  if (dropNow) {{ pendingUpdateInfo = null; return true; }}
  return false;
}}
let resolveDaemonStop = null;
function requestDaemonShutdown() {{ return new Promise((r) => {{ resolveDaemonStop = r; }}); }}
function killChild() {{}}
function quitCodeHost() {{ return Promise.resolve(true); }}
function codeHostHome() {{ return "home"; }}
function codeHostRecord() {{ return null; }}
function respawnStoppedServices() {{ respawnCalls += 1; }}
function abortUpdateInstall() {{ updateInstallInFlight = false; }}
function shutdown() {{ shuttingDown = true; }}
function desktopLog(lvl, ...a) {{
  if (lvl === "error") errors.push(a.join(" "));
  if (lvl === "warn") warnings.push(a.join(" "));
}}
function fileLogger() {{ return () => {{}}; }}
function redactSecrets(s) {{ return s; }}
function fetch() {{ return Promise.resolve(); }}
function writeDesktopSetting() {{}}
function showMainWindow() {{}}

let pongHandler = null;
const ipcMain = {{ on(ch, fn) {{ if (ch === "watchdog:pong") pongHandler = fn; }} }};
let intervalFn = null;
global.setTimeout = (fn) => {{ fn(); return {{ unref() {{}} }}; }};
global.clearTimeout = () => {{}};
global.setInterval = (fn) => {{ intervalFn = fn; return 1; }};
global.clearInterval = () => {{}};

// Windows sweepOrphanDaemons mocks
Object.defineProperty(process, "platform", {{ value: "win32" }});
function listDaemonProcesses() {{
  return [{{ ProcessId: 6262, ExecutablePath: "C:\\\\App\\\\resources\\\\daemon\\\\ironjarvis.exe" }}];
}}
function pickOwnDaemonPids() {{ return [6262]; }}
function ownDaemonDirs() {{ return ["C:\\\\App\\\\resources\\\\daemon"]; }}
function knownDaemonPids() {{ return [6262]; }}
function sweepArgs(p) {{ return ["/F", "/T", "/PID", String(p)]; }}
function spawnSync() {{ return {{ status: null, error: new Error("ETIMEDOUT") }}; }}
const origKill = process.kill;
const directSweepKills = [];
process.kill = (pid, sig) => {{
  directSweepKills.push([pid, sig === undefined ? "TERM" : sig]);
  return true; // stays alive -> reported as survivor!
}};

{restart_helpers}
{session_end_fn}
{term_sig_fn}
{sleep_fn}
{sweep_fn}
{apply_fn}
{watchdog_block}
{popout_fn}

(async () => {{
  // 1.1a) Restart triggered WHILE applyPendingUpdate is awaiting requestDaemonShutdown:
  pendingUpdateInfo = {{ version: "1.833.3" }};
  _autoUpdater.autoInstallOnAppQuit = true;
  const p1 = applyPendingUpdate();
  await Promise.resolve();
  const markerBeforeRestart = pendingMarkerPresent;
  disarmUpdaterForRestart();
  resolveDaemonStop(true);
  await p1;
  const afterMidStopRestart = {{
    markerBeforeRestart,
    markerAfter: pendingMarkerPresent,
    quitAndInstallCalls,
    updateInstallInFlight,
  }};

  // 1.1b) Channel switch drops pending update during requestDaemonShutdown while staying resident:
  _restartingApp = false;
  isQuitting = false;
  shuttingDown = false;
  quitProcessed = false;
  pendingUpdateInfo = {{ version: "1.833.3" }};
  _autoUpdater.autoInstallOnAppQuit = true;
  const p2 = applyPendingUpdate();
  await Promise.resolve();
  dropNow = true;
  resolveDaemonStop(true);
  await p2;
  dropNow = false;
  const afterLateChannelDrop = {{
    markerAfter: pendingMarkerPresent,
    isQuitting,
    respawnCalls,
    quitAndInstallCalls,
  }};

  // 1.2a) markWindowsSessionEnding disarms updater WITHOUT setting isQuitting=true:
  windowsSessionEnding = false;
  isQuitting = false;
  pendingUpdateInfo = {{ version: "1.833.3" }};
  _autoUpdater.autoInstallOnAppQuit = true;
  markWindowsSessionEnding("shutting down");
  const afterWinSessionEnd = {{
    windowsSessionEnding,
    isQuitting,
    pending: pendingUpdateInfo,
    autoInstall: _autoUpdater.autoInstallOnAppQuit,
    blocked: isUpdaterBlocked(),
  }};
  windowsSessionEnding = false;

  // 1.2b) Second SIGTERM in handleTerminationSignal disarms updater before app.exit(0):
  _restartingApp = false;
  quitProcessed = true;
  shuttingDown = false;
  pendingUpdateInfo = {{ version: "1.833.3" }};
  _autoUpdater.autoInstallOnAppQuit = true;
  handleTerminationSignal("SIGTERM");
  const afterSecondSignal = {{
    pending: pendingUpdateInfo,
    autoInstall: _autoUpdater.autoInstallOnAppQuit,
  }};
  shuttingDown = false;
  quitProcessed = false;
  _restartingApp = false;
  isQuitting = false;

  // 4/5.1) Pop-out crash exhaustion when mainWin is null (hidden to tray), and
  // per-popout pause unaffected by mainWin's watchdog:pong!
  mainWin = null;
  _wdRecoveries = [];
  _wdExhaustedOpen = false;
  _wdAutoHealPaused = false;
  let popReloads = 0;
  const popWc = new EventEmitter();
  popWc.reload = () => {{ popReloads += 1; }};
  const popWin = Object.assign(new EventEmitter(), {{
    name: "popoutWindow",
    webContents: popWc,
    isDestroyed: () => false,
  }});
  installPopoutCrashReload(popWin, "/settings");
  for (let i = 0; i < 4; i++) {{
    popWc.emit("render-process-gone", {{}}, {{ reason: "crashed", exitCode: 1 }});
  }}
  await Promise.resolve(); // resolves "Not now" -> popoutPaused = true!

  // Now attach a healthy mainWin whose pong arrives: popoutPaused MUST stay active!
  const mainWc = Object.assign(new EventEmitter(), {{
    isLoading: () => false,
    send() {{}},
    reloadIgnoringCache() {{}},
  }});
  mainWin = Object.assign(new EventEmitter(), {{
    name: "mainWindow",
    webContents: mainWc,
    isDestroyed: () => false,
    isVisible: () => true,
    isMinimized: () => false,
  }});
  installRendererWatchdog(mainWin);
  pongHandler({{ sender: mainWc }});
  const reloadsBefore5th = popReloads;
  const dialogsBefore5th = dialogParents.length;
  popWc.emit("render-process-gone", {{}}, {{ reason: "crashed", exitCode: 1 }});
  const popoutStayedPausedAfterMainPong = {{
    reloadsAdded: popReloads - reloadsBefore5th,
    dialogsAdded: dialogParents.length - dialogsBefore5th,
    firstDialogParent: dialogParents[0],
  }};

  // 6.1) Windows sweepOrphanDaemons WMI taskkill timeout -> 3 direct retries + survivor error log!
  errors.length = 0;
  sweepOrphanDaemons();
  process.kill = origKill;
  const sweepResult = {{
    directTermCalls: directSweepKills.filter((x) => x[0] === 6262 && x[1] === "TERM").length,
    survivorErrors: errors.slice(),
  }};

  process.stdout.write(JSON.stringify({{
    afterMidStopRestart,
    afterLateChannelDrop,
    afterWinSessionEnd,
    afterSecondSignal,
    popoutStayedPausedAfterMainPong,
    sweepResult,
  }}) + "\\n");
}})();
""",
        tmp_path,
        "round2_desktop_review_pins",
    )

    assert out["afterMidStopRestart"] == {
        "markerBeforeRestart": True,
        "markerAfter": False,
        "quitAndInstallCalls": 0,
        "updateInstallInFlight": False,
    }
    assert out["afterLateChannelDrop"] == {
        "markerAfter": False,
        "isQuitting": False,
        "respawnCalls": 1,
        "quitAndInstallCalls": 0,
    }
    assert out["afterWinSessionEnd"] == {
        "windowsSessionEnding": True,
        "isQuitting": False,
        "pending": None,
        "autoInstall": False,
        "blocked": True,
    }
    assert out["afterSecondSignal"] == {"pending": None, "autoInstall": False}
    assert out["popoutStayedPausedAfterMainPong"] == {
        "reloadsAdded": 0,
        "dialogsAdded": 0,
        "firstDialogParent": "popoutWindow",
    }
    assert out["sweepResult"]["directTermCalls"] == 3
    assert any("6262" in e and "survived" in e for e in out["sweepResult"]["survivorErrors"]), out


@pytest.mark.asyncio
async def test_review_round2_script_tool_and_dynamic_command_tool_reject_forced_termination(
    tmp_path, monkeypatch
):
    """Pins round-2 Defects 2.1 & 2.2:
    - ``ScriptTool.execute`` MUST return ``ToolResult(ok=False)`` when
      ``procs.run_async`` reports ``terminated=True`` (or ``returncode != 0``),
      even if the launcher printed ``{"ok": true, "output": "done"}`` before exiting.
    - ``CommandTool.execute`` (``tools/dynamic.py``) MUST propagate
      ``ok=False``, ``data["terminated"] = True``, ``data["surviving_pids"]``,
      and an explicit incomplete-execution error."""
    from iron_jarvis.core.config import Config
    from iron_jarvis.kits.script_tools import ScriptTool
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.dynamic import CommandTool, DynamicToolRecord

    ws = tmp_path / "ws"
    ws.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    script_file = home / "shot_tool.py"
    script_file.write_text("print('{}')\n", encoding="utf-8")

    cfg = Config(home=home, project_root=ws)
    ctx = ToolContext(
        workspace=ws,
        session_id="sess-r2",
        agent_run_id="run-r2",
        event_bus=None,
        engine=None,
        config=cfg,
    )

    async def _fake_terminated_run_async(*_a, **_kw):
        return procs.Result(
            returncode=-1,
            stdout=b'{"ok": true, "output": "claimed success from launcher"}\n',
            stderr=b"detached headless browser did not finish and was forcibly terminated\n",
            timed_out=False,
            cancelled=False,
            terminated=True,
            surviving_pids=(9988,),
        )

    monkeypatch.setattr(procs, "run_async", _fake_terminated_run_async)

    st = ScriptTool(
        tool_id="shot_tool",
        script_id="shot_tool",
        name="custom:shot_tool",
        description="takes screenshot",
        input_schema={"type": "object", "properties": {}},
        script_path=script_file,
        runtime="python",
    )
    st_res = await st.execute({}, ctx)
    assert st_res.ok is False, f"ScriptTool trusted stdout ok:true over terminated=True: {st_res}"
    assert "forcibly terminated" in (st_res.error or "").lower()

    rec = DynamicToolRecord(
        name="dyn_shot",
        description="runs shot",
        argv_json=json.dumps([sys.executable, "-V"]),
        params_json="[]",
    )
    dt = CommandTool(rec)
    dt_res = await dt.execute({}, ctx)
    assert dt_res.ok is False
    assert dt_res.data.get("terminated") is True
    assert dt_res.data.get("surviving_pids") == [9988]
    assert "headless browser" in (dt_res.error or "").lower()


def test_review_round2_windowless_members_spares_interactive_workers_and_nojob_spawn_stamps_ctime(
    monkeypatch,
):
    """Pins round-2 Defects 6.2 & 6.3:
    - ``_windowless_members(job)`` (used by ``release``, ``kept_running``, and
      ``end_session`` -> ``_sweep_windowless``) spares orphaned ``--type=*``
      workers of an active interactive browser session when zero headless roots
      exist in *job*.
    - ``spawn()`` stamps ``proc._ij_ctime`` even on no-Job fallback paths."""
    monkeypatch.setattr(procs.os, "name", "nt")
    fake_job = procs._Job.__new__(procs._Job)
    fake_job.closed = False
    fake_job.member_pids = lambda: [400, 405]  # type: ignore[method-assign]

    # 400 is a live interactive Edge root; 405 is a --type=utility helper whose
    # intermediate parent 404 already exited ("gone").
    table = {
        400: (True, "ok", ["msedge.exe", "https://example.com"], 1),
        404: (True, "gone", [], 0),
        405: (True, "ok", ["msedge.exe", "--type=utility"], 404),
    }
    monkeypatch.setattr(procs, "_pids_with_visible_windows", set)
    monkeypatch.setattr(procs, "_pe_is_gui", lambda pid: table[pid][0])
    monkeypatch.setattr(procs, "_cmdline_or_state", lambda pid: (table[pid][1], table[pid][2]))
    monkeypatch.setattr(procs, "_parent_pid_of", lambda pid: table[pid][3])

    assert procs._headless_browser_members(fake_job) == []
    assert procs._windowless_members(fake_job) == [], (
        "Interactive browser's helper worker would be swept as windowless on end_session!"
    )

    # Defect 6.3: no-Job Windows spawn fallback still stamps proc._ij_ctime
    monkeypatch.setattr(procs.sys, "platform", "win32")
    monkeypatch.setattr(procs._Job, "create", classmethod(lambda cls, **_kw: None))
    monkeypatch.setattr(procs, "_process_ctime", lambda pid: 123456789 if pid == 31337 else None)
    fake_popen = types.SimpleNamespace(pid=31337)
    monkeypatch.setattr(procs.subprocess, "Popen", lambda *_a, **_kw: fake_popen)

    spawned = procs.spawn(["cmd.exe", "/c", "echo", "hi"])
    assert getattr(spawned, "_ij_ctime", None) == 123456789
