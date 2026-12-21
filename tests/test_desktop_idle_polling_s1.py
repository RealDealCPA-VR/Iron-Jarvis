"""Phase 2 S1 — verify Electron main.js idle polling reductions under node.

Pins the three S1 optimizations in ``desktop/main.js``:
1. Shared mtime-cached config loader + ONE shared ``fs.watch`` + calm 60s
   fallback collapses the 3×15s ``fs.readFileSync(config.toml)`` loops.
2. ``desktopTaskTick`` / ``installDesktopTaskWatcher`` backs off from 3s to 60s
   when connected to ``/events`` WebSocket and reacts immediately to
   ``desktop.acting`` events.
3. ``installAskWatcher`` and ``installKeepAwake`` back off to 60s while idle
   and connected to ``/events`` WebSocket, and react immediately on relevant
   events.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_MAIN = _ROOT / "desktop" / "main.js"
requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def _src() -> str:
    return _MAIN.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift(start_marker: str, end_after: str | None = None) -> str:
    src = _src()
    start = src.index(start_marker)
    tail = src.index(end_after, start) if end_after else start
    end = src.index("\n}\n", tail) + 3
    return src[start:end]


def _node(script: str, tmp_path: Path, name: str) -> dict:
    f = tmp_path / f"{name}.js"
    f.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(f)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@requires_node
def test_config_text_cache_skips_redundant_disk_reads_and_invalidates_on_change(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text("start_with_windows = true\n", encoding="utf-8")
    block = _lift("// --- Shared config.toml cache + watcher", "function closeConfigWatchers(")
    script = f"""
const realFs = require("fs");
const path = require("path");
let readCount = 0;
const fs = Object.assign({{}}, realFs, {{
  readFileSync(...a) {{ readCount += 1; return realFs.readFileSync(...a); }},
  statSync: (...a) => realFs.statSync(...a),
  existsSync: (...a) => realFs.existsSync(...a),
  watch: () => ({{ on() {{}}, close() {{}} }}),
}});
let shuttingDown = false, isQuitting = false;
function updateChannelHome() {{ return {json.dumps(str(tmp_path))}; }}
function globalConfigFile() {{ return ""; }}
function readAppSwitchState() {{ return {{ pending: {{}} }}; }}
function syncDesktopSwitches() {{}}
function syncVoiceSwitches() {{}}
{block}
const file = {json.dumps(str(cfg))};
const a = readConfigTextCached(file);
const b = readConfigTextCached(file);
const c = readConfigTextCached(file);
const readsAfterCache = readCount;
realFs.writeFileSync(file, "start_with_windows = false\\ntalk_shortcut = 'ctrl+alt+space'\\n");
const d = readConfigTextCached(file);
const readsAfterUpdate = readCount;
console.log(JSON.stringify({{ a, b, c, d, readsAfterCache, readsAfterUpdate }}));
"""
    out = _node(script, tmp_path, "cfg_cache")
    assert out["a"] == out["b"] == out["c"]
    assert out["readsAfterCache"] == 1
    assert "false" in out["d"]
    assert out["readsAfterUpdate"] == 2


@requires_node
def test_event_driven_watchers_back_off_to_60s_when_connected_and_react_immediately(tmp_path: Path) -> None:
    src = _src()
    ev_block = _lift("// --- Shared /events WebSocket for main-process watchers", "function closeDaemonEvents(")
    task_start = src.index("const DESKTOP_TASK_POLL_MS = 1000;")
    task_end = src.index("\n}\n", src.index("function installDesktopTaskWatcher(", task_start)) + 3
    task_block = src[task_start:task_end]
    ask_block = _lift("function installAskWatcher(")
    keep_start = src.index("const KEEP_AWAKE_POLL_MS = 15000;")
    keep_end = keep_start + src[keep_start:].index("const KEEP_AWAKE_MISSES_RELEASE")
    keep_install = _lift("function installKeepAwake(")

    script = f"""
const RUN_OUTCOME_AUDIT_TYPES = "session.completed,workflow.completed";
let shuttingDown = false, isQuitting = false;
const ASK_WATCH_MS = 25000;
let askSeen = {{}}, paneBlockedSeen = {{}}, runOutcomeState = {{ seen: {{}}, announced: {{}} }};
let runOutcomeSince = "", runOutcomeWindowSeenAt = 0;
const desktopActing = new Map();
function openDesktopActing() {{}}
function closeDesktopActing() {{}}
function speakingWindowOpen() {{ return true; }}
function planAskNotifications() {{ return {{ seen: {{}}, notify: [], waiting: 0 }}; }}
function planPaneNotifications() {{ return {{ seen: {{}}, notify: [] }}; }}
function planRunOutcomeNotifications(s) {{ return {{ state: s, notify: [] }}; }}
function setAskWaitingTooltip() {{}}
function showAskNotification() {{}}
function runOutcomePath() {{ return "/audit"; }}
function runOutcomeNewestTs() {{ return ""; }}
function quickOwnsOutcome() {{ return false; }}
let held = false;
function keepAwakeHeld() {{ return held; }}
let keepTicks = 0;
function keepAwakeTick() {{ keepTicks += 1; }}
const reqs = [];
function daemonRequest(method, apiPath) {{
  reqs.push(apiPath);
  if (apiPath === "/desktop/acting/tasks") return Promise.resolve({{ steps: [], tasks: 0 }});
  if (apiPath === "/chat/approvals/pending") return Promise.resolve({{ approvals: [] }});
  if (apiPath === "/terminals/activity") return Promise.resolve({{ panes: [] }});
  return Promise.resolve({{ entries: [] }});
}}
const intervals = [];
const origSetInterval = global.setInterval;
global.setInterval = (fn, ms) => {{ const t = {{ fn, ms, unref() {{}} }}; intervals.push(t); return t; }};
{ev_block}
{task_block}
{ask_block}
{src[keep_start:keep_end]}
{keep_install}

(async () => {{
  const out = {{}};
  // Disconnected: desktopTaskTick returns 3000ms.
  _daemonEventsConnected = false;
  out.taskDisconnectedMs = await desktopTaskTick();
  // Connected: desktopTaskTick backs off to 60000ms.
  _daemonEventsConnected = true;
  out.taskConnectedMs = await desktopTaskTick();

  // Ask watcher: first timer tick runs, second tick within 60s is skipped while connected.
  reqs.length = 0;
  installAskWatcher();
  const askInterval = intervals.find((t) => t.ms === ASK_WATCH_MS);
  askInterval.fn();
  const afterFirstAsk = reqs.length;
  askInterval.fn();
  const afterSecondAsk = reqs.length;
  out.askConnected = {{ afterFirstAsk, afterSecondAsk }};

  // Relevant event triggers immediate ask poll.
  for (const l of _daemonEventListeners) l({{ id: "e1", type: "approval.requested" }});
  await new Promise((r) => setTimeout(r, 320));
  out.askAfterEvent = reqs.length;

  // KeepAwake: backs off while idle + connected, runs immediately on chat event.
  keepTicks = 0;
  installKeepAwake();
  const keepInterval = intervals.find((t) => t.ms === KEEP_AWAKE_POLL_MS);
  const keepAtStart = keepTicks;
  keepInterval.fn();
  const keepAfterIdleTick = keepTicks;
  held = true;
  keepInterval.fn();
  const keepWhileWorking = keepTicks;
  held = false;
  for (const l of _daemonEventListeners) l({{ id: "e2", type: "chat.turn_finished" }});
  await new Promise((r) => setTimeout(r, 360));
  const keepAfterEvent = keepTicks;
  out.keep = {{ keepAtStart, keepAfterIdleTick, keepWhileWorking, keepAfterEvent }};

  console.log(JSON.stringify(out));
}})().catch((e) => {{ console.error(e); process.exitCode = 1; }});
"""
    out = _node(script, tmp_path, "event_watchers")
    assert out["taskDisconnectedMs"] == 3000
    assert out["taskConnectedMs"] == 60000
    assert out["askConnected"]["afterFirstAsk"] == 3
    assert out["askConnected"]["afterSecondAsk"] == 3, "second 25s tick skipped while connected"
    assert out["askAfterEvent"] == 6, "approval.requested triggered immediate refresh"
    assert out["keep"]["keepAtStart"] == 1
    assert out["keep"]["keepAfterIdleTick"] == 1, "15s tick skipped while idle & connected"
    assert out["keep"]["keepWhileWorking"] == 2, "15s tick still runs while sleep blocker is held"
    assert out["keep"]["keepAfterEvent"] == 3, "chat.turn_finished triggered immediate keepAwake check"


def test_startup_wires_daemon_events_and_will_quit_cleans_up() -> None:
    src = _src()
    startup = src[src.index("async function startup() {") :]
    startup = startup[: startup.index("\n}\n")]
    assert "installDaemonEvents();" in startup
    assert "installAskWatcher();" in startup
    will_quit = src[src.index('app.on("will-quit"') :]
    will_quit = will_quit[: will_quit.index("\n  });\n")]
    assert "closeDaemonEvents();" in will_quit
    assert "closeConfigWatchers();" in will_quit
