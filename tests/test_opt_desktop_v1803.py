"""Falsifiable optimization proof tests for desktop, packaging, and Chrome extension (FE-P1/FE-P2, v1.803).

Covers:
  - FE-P1-1: async verifyManifestAsync in desktop/integrity.js + cached repeat-boot wiring in desktop/main.js
  - FE-P1-3: streaming cachedInstallerStateAsync() in applyPendingUpdate() (sync cachedInstallerState() intact)
  - FE-P1-4: before-quit chains quitCodeHost(...).finally(...) before shutdown()
  - FE-P1-5: ironjarvis.spec excludes numpy/**/tests, numpy.f2py, unused SQLAlchemy dialects, drops dup websockets, keeps winrt
  - FE-P1-9: tabs.ts runInPage() tries sendMessage first after hostPermission/refuseUnsupported, injects only on missing receiver
  - FE-P1-10: cold Spotlight ready-to-show/did-finish-load, openBeside fresh pop-out ready-to-show, pop-out bounds flush on close
  - FE-P2-3: scoped in-flight guards inside installAskWatcher() and keepAwakeTick()
  - FE-P2-4: elements.ts iterates NodeList directly (no Array.from) and keeps observe() intact
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAIN_JS = ROOT / "desktop" / "main.js"
INTEGRITY_JS = ROOT / "desktop" / "integrity.js"
SPEC_FILE = ROOT / "packaging" / "ironjarvis.spec"
TABS_TS = ROOT / "extensions" / "chrome" / "src" / "background" / "tabs.ts"
ELEMENTS_TS = ROOT / "extensions" / "chrome" / "src" / "content" / "elements.ts"

requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift(src: str, start_marker: str) -> str:
    start = src.index(start_marker)
    end = src.index("\n}\n", start) + 3
    return src[start:end]


def _run_node(script: str, tmp_path: Path, name: str = "probe.js") -> dict:
    script_path = tmp_path / name
    script_path.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(script_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert proc.returncode == 0, f"node failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    return json.loads(lines[-1])


# --------------------------------------------------------------------------- #
# FE-P1-1 — verifyManifestAsync (already landed v1.788.0) + sync parity
# --------------------------------------------------------------------------- #


@requires_node
def test_fe_p1_1_integrity_async_already_present_and_matches_sync(tmp_path):
    res_dir = tmp_path / "resources"
    (res_dir / "daemon").mkdir(parents=True)
    (res_dir / "daemon" / "ok.bin").write_bytes(b"abc123")
    (res_dir / "daemon" / "bad.bin").write_bytes(b"12345")

    out = _run_node(
        f"""
const fs = require("fs");
const path = require("path");
const integrity = require({json.dumps(str(INTEGRITY_JS))});
(async () => {{
  const resDir = {json.dumps(str(res_dir))};
  const m = integrity.buildManifest(resDir, ["daemon"], "1.803.0");
  const cleanAsync = await integrity.verifyManifestAsync(resDir, m, 2);
  fs.writeFileSync(path.join(resDir, "daemon", "bad.bin"), "truncated");
  const syncRes = integrity.verifyManifest(resDir, m);
  const asyncRes = await integrity.verifyManifestAsync(resDir, m, 2);
  console.log(JSON.stringify({{ cleanAsync, syncRes, asyncRes }}));
}})();
""",
        tmp_path,
        "fe_p1_1.js",
    )
    assert out["cleanAsync"]["ok"] is True
    assert out["syncRes"] == out["asyncRes"]
    assert out["asyncRes"]["mismatched"] == ["daemon/bad.bin"]


# --------------------------------------------------------------------------- #
# FE-P1-3 — streaming cachedInstallerStateAsync() in applyPendingUpdate()
# --------------------------------------------------------------------------- #


@requires_node
def test_fe_p1_3_cached_installer_state_async_streams_and_matches_sync(tmp_path):
    src = _read(MAIN_JS)
    sync_fn = _lift(src, "function cachedInstallerState()")
    async_fn = _lift(src, "async function cachedInstallerStateAsync()")
    assert "fs.createReadStream" in async_fn, "cachedInstallerStateAsync must stream via fs.createReadStream"
    assert "readFileSync(exe)" not in async_fn, "cachedInstallerStateAsync must not readFileSync the installer"
    assert "readFileSync(exe)" in sync_fn, "sync cachedInstallerState() must remain intact for callers/tests"

    local_app = tmp_path / "local"
    pending = local_app / "iron-jarvis-desktop-updater" / "pending"
    pending.mkdir(parents=True)
    payload = b"installer-payload-bytes-" * 4096
    installer = pending / "Iron-Jarvis-Setup.exe"
    installer.write_bytes(payload)
    good_sha = base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")

    out = _run_node(
        f"""
const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const UPDATE_PLATFORM = "win32";
process.env.LOCALAPPDATA = {json.dumps(str(local_app))};
{sync_fn}
{async_fn}
(async () => {{
  const pending = {json.dumps(str(pending))};
  const infoPath = path.join(pending, "update-info.json");
  // Case 1: valid checksum
  fs.writeFileSync(infoPath, JSON.stringify({{ fileName: "Iron-Jarvis-Setup.exe", sha512: {json.dumps(good_sha)} }}));
  const okSync = cachedInstallerState();
  const okAsync = await cachedInstallerStateAsync();
  // Case 2: corrupt checksum
  fs.writeFileSync(infoPath, JSON.stringify({{ fileName: "Iron-Jarvis-Setup.exe", sha512: "AAAA" }}));
  const corruptSync = cachedInstallerState();
  const corruptAsync = await cachedInstallerStateAsync();
  // Case 3: missing file
  fs.writeFileSync(infoPath, JSON.stringify({{ fileName: "Missing.exe", sha512: {json.dumps(good_sha)} }}));
  const missingSync = cachedInstallerState();
  const missingAsync = await cachedInstallerStateAsync();
  // Case 4: no metadata file
  fs.unlinkSync(infoPath);
  const unknownSync = cachedInstallerState();
  const unknownAsync = await cachedInstallerStateAsync();
  console.log(JSON.stringify({{
    ok: [okSync, okAsync],
    corrupt: [corruptSync, corruptAsync],
    missing: [missingSync, missingAsync],
    unknown: [unknownSync, unknownAsync],
  }}));
}})();
""",
        tmp_path,
        "fe_p1_3.js",
    )
    assert out == {
        "ok": ["ok", "ok"],
        "corrupt": ["corrupt", "corrupt"],
        "missing": ["missing", "missing"],
        "unknown": ["unknown", "unknown"],
    }


@requires_node
def test_fe_p1_3_apply_pending_update_awaits_async_hash_when_available(tmp_path):
    src = _read(MAIN_JS)
    apply_fn = _lift(src, "async function applyPendingUpdate()")
    assert "await cachedInstallerStateAsync()" in apply_fn

    out = _run_node(
        f"""
let isQuitting = false;
let updateInstallInFlight = false;
let pendingUpdateInfo = {{ version: "1.803.0" }};
const _autoUpdater = {{ once() {{}}, removeListener() {{}}, quitAndInstall() {{}} }};
const events = [];
function dropPendingIfOffChannel() {{ return false; }}
function cachedInstallerState() {{ events.push("sync"); return "ok"; }}
async function cachedInstallerStateAsync() {{
  events.push("async:start");
  await new Promise((r) => setTimeout(r, 15));
  events.push("async:corrupt");
  return "corrupt";
}}
function abortUpdateInstall(err) {{ events.push("abort:" + err.message); }}
function markUpdatePending() {{ events.push("mark"); }}
async function requestDaemonShutdown() {{ events.push("daemon"); return true; }}
function killChild() {{ events.push("kill"); }}
function codeHostHome() {{ return ""; }}
async function quitCodeHost() {{ events.push("codehost"); return true; }}
function respawnStoppedServices() {{}}
function shutdown() {{ events.push("shutdown"); }}
function sweepOrphanDaemons() {{ events.push("sweep"); }}
{apply_fn}
(async () => {{
  await applyPendingUpdate();
  console.log(JSON.stringify({{ events }}));
}})();
""",
        tmp_path,
        "fe_p1_3_apply.js",
    )
    assert out["events"][:2] == ["async:start", "async:corrupt"]
    assert any(e.startswith("abort:") for e in out["events"])
    assert "sync" not in out["events"]
    assert "daemon" not in out["events"]


# --------------------------------------------------------------------------- #
# FE-P1-4 — before-quit chains quitCodeHost(...).finally(...) before shutdown()
# --------------------------------------------------------------------------- #


@requires_node
def test_fe_p1_4_before_quit_awaits_quit_code_host_before_shutdown(tmp_path):
    src = _read(MAIN_JS)
    m = re.search(r"requestDaemonShutdown\(5000\)\.finally\(\(\) => \{(.{0,1600}?)\n    \}\);", src, re.S)
    assert m, "before-quit block must remain inside the v1226/v1192 1600-char regex pin"
    body = m.group(1)
    assert body.index("quitCodeHost(") < body.index("shutdown();")
    assert ".finally(() => {" in body[body.index("quitCodeHost(") : body.index("shutdown();")]

    # Execute the actual extracted teardown body with an async quitCodeHost
    # that rejects after 20ms, proving shutdown() waits for it to settle.
    out = _run_node(
        f"""
const order = [];
let pendingUpdateInfo = null;
function requestDaemonShutdown() {{ order.push("daemon:start"); return Promise.resolve(); }}
function codeHostHome() {{ return "/tmp"; }}
function quitCodeHost() {{
  order.push("codehost:start");
  return new Promise((_, reject) => setTimeout(() => {{
    order.push("codehost:settled");
    reject(new Error("simulated"));
  }}, 20));
}}
function shutdown() {{ order.push("shutdown"); }}
function sweepOwnDaemonOnQuit() {{ order.push("sweep"); return Promise.resolve(); }}
function dropPendingIfOffChannel() {{}}
function markUpdatePending() {{}}
function sweepOrphanDaemons() {{}}
const app = {{ quit() {{ order.push("app.quit"); console.log(JSON.stringify({{ order }})); }} }};
requestDaemonShutdown(5000).finally(() => {{{body}
}});
""",
        tmp_path,
        "fe_p1_4.js",
    )
    assert out["order"] == [
        "daemon:start",
        "codehost:start",
        "codehost:settled",
        "shutdown",
        "sweep",
        "app.quit",
    ]


# --------------------------------------------------------------------------- #
# FE-P1-5 — packaging/ironjarvis.spec excludes & runtime imports
# --------------------------------------------------------------------------- #


def test_fe_p1_5_spec_excludes_bloat_drops_dup_websockets_keeps_winrt():
    spec = _read(SPEC_FILE)
    assert 'collect_submodules("numpy", filter=_keep_numpy_submodule)' in spec
    assert 'hiddenimports += collect_submodules("websockets")' not in spec
    assert '_collect("websockets")' in spec or '"websockets",' in spec
    for excluded in (
        '"numpy.f2py"',
        '"numpy.tests"',
        '"sqlalchemy.dialects.postgresql"',
        '"sqlalchemy.dialects.mysql"',
        '"sqlalchemy.dialects.oracle"',
        '"sqlalchemy.dialects.mssql"',
    ):
        assert excluded in spec, f"missing spec exclude {excluded}"
    # Guardrail: NEVER remove winrt collection!
    assert '_collect("winrt")' in spec
    assert 'collect_submodules("winrt")' in spec


def test_fe_p1_5_runtime_imports_clean_when_excluded_submodules_blocked():
    """Verify numpy, onnxruntime, magika, and sqlalchemy (SQLite) work cleanly
    even when numpy/**/tests, numpy.f2py, and non-SQLite SQLAlchemy dialects
    cannot be imported."""
    code = """
import sys
from importlib.abc import MetaPathFinder

BLOCKED_PREFIXES = (
    "numpy.f2py",
    "sqlalchemy.dialects.postgresql",
    "sqlalchemy.dialects.mysql",
    "sqlalchemy.dialects.oracle",
    "sqlalchemy.dialects.mssql",
)

class Blocker(MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        parts = fullname.split(".")
        if fullname.startswith("numpy.") and "tests" in parts:
            raise ImportError(f"blocked test module: {fullname}")
        for p in BLOCKED_PREFIXES:
            if fullname == p or fullname.startswith(p + "."):
                raise ImportError(f"blocked excluded module: {fullname}")
        return None

sys.meta_path.insert(0, Blocker())

import numpy as np
arr = np.array([1.0, 2.0], dtype=np.float32)
assert float(arr @ arr) == 5.0

import onnxruntime
import magika
m = magika.Magika()
res = m.identify_bytes(b"hello world plain text")
assert res is not None

import sqlalchemy
from sqlalchemy import text
eng = sqlalchemy.create_engine("sqlite:///:memory:")
with eng.connect() as conn:
    assert conn.execute(text("SELECT 1")).scalar() == 1
eng.dispose()
print("ALL_IMPORTS_OK")
"""
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert proc.returncode == 0 and "ALL_IMPORTS_OK" in proc.stdout, proc.stdout + proc.stderr


# --------------------------------------------------------------------------- #
# FE-P1-9 — Chrome extension runInPage() sendMessage-first + inject on missing receiver
# --------------------------------------------------------------------------- #


def _strip_tabs_ts_to_cjs(tabs_src: str) -> str:
    """Lift runInPage() and its real helpers from tabs.ts and strip TypeScript
    annotations so backend CI shards (which do not install extensions/chrome
    node_modules / esbuild) still execute the real tabs.ts logic under Node."""
    protocol_src = _read(ROOT / "extensions" / "chrome" / "src" / "protocol.ts")
    m_schemes = re.search(r"export const UNSUPPORTED_SCHEMES\b.*?=\s*(\[[\s\S]*?\])\s*(?:as const)?;", protocol_src)
    m_hosts = re.search(r"export const UNSUPPORTED_HOSTS\b.*?=\s*(\[[\s\S]*?\])\s*(?:as const)?;", protocol_src)
    m_missing_re = re.search(r"const MISSING_RECEIVER_RE\s*=\s*[^;]+;", tabs_src)
    assert m_schemes and m_hosts, "could not extract UNSUPPORTED_SCHEMES/UNSUPPORTED_HOSTS from protocol.ts"
    assert m_missing_re, "could not extract MISSING_RECEIVER_RE from tabs.ts"

    chunks = [
        _lift(tabs_src, "export function unsupportedScheme("),
        _lift(tabs_src, "export async function currentTab("),
        _lift(tabs_src, "async function pageTab("),
        _lift(tabs_src, "function refuseUnsupported("),
        _lift(tabs_src, "function reason("),
        _lift(tabs_src, "async function inject("),
        m_missing_re.group(0),
        _lift(tabs_src, "export async function runInPage("),
    ]
    body = "\n\n".join(chunks)
    # Strip `export ` and TypeScript type annotations used in these helpers.
    body = re.sub(r"\bexport\s+", "", body)
    body = re.sub(r"\)\s*:\s*Promise<[^\n{]+>\s*\{", ") {", body)
    body = re.sub(r"\)\s*:\s*(?:string|void|boolean|number)\s*\{", ") {", body)
    body = re.sub(
        r"(\b\w+)\s*:\s*(?:string|number|boolean|unknown|chrome\.tabs\.Tab|Record<string,\s*unknown>|PageRequest|PageReply\s*\|\s*undefined)",
        r"\1",
        body,
    )
    body = re.sub(r"\s+as\s+(?:PageReply\s*\|\s*undefined|number)\b", "", body)
    emitted = f"""
const UNSUPPORTED_SCHEMES = {m_schemes.group(1)};
const UNSUPPORTED_HOSTS = {m_hosts.group(1)};
const PAGE_CHANNEL = "ironjarvis.page.v1";
const CONTENT_SCRIPT_FILE = "dist/content.js";
class BridgeError extends Error {{
  constructor(code, fmt = {{}}) {{
    super(String(code));
    this.name = "BridgeError";
    this.code = String(code);
    this.fmt = fmt;
  }}
}}
{body}
module.exports = {{ runInPage, unsupportedScheme, BridgeError }};
"""
    assert emitted.count("async function runInPage(") == 1, "runInPage must be emitted exactly once"
    return emitted


def _build_tabs_cjs(tmp_path: Path, *, force_fallback: bool = False) -> Path:
    bundle_out = tmp_path / ("tabs_fallback.cjs" if force_fallback else "tabs_bundle.cjs")
    esbuild = ROOT / "extensions" / "chrome" / "node_modules" / ".bin" / (
        "esbuild.cmd" if sys.platform == "win32" else "esbuild"
    )
    if not force_fallback and esbuild.exists():
        build = subprocess.run(
            [
                str(esbuild),
                str(TABS_TS),
                "--bundle",
                "--format=cjs",
                "--platform=node",
                f"--outfile={bundle_out}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert build.returncode == 0, build.stderr
        return bundle_out
    bundle_out.write_text(_strip_tabs_ts_to_cjs(_read(TABS_TS)), encoding="utf-8")
    return bundle_out


@requires_node
def test_fe_p1_9_run_in_page_send_message_first_and_only_injects_on_missing_receiver(tmp_path):
    """Drive real runInPage() from tabs.ts against stubbed chrome APIs (via
    esbuild when installed, and via pure-Node TS stripping on backend CI shards
    without extensions/chrome/node_modules)."""
    targets = [_build_tabs_cjs(tmp_path, force_fallback=True)]
    esbuild = ROOT / "extensions" / "chrome" / "node_modules" / ".bin" / (
        "esbuild.cmd" if sys.platform == "win32" else "esbuild"
    )
    if esbuild.exists():
        targets.append(_build_tabs_cjs(tmp_path, force_fallback=False))

    for idx, bundle_out in enumerate(targets):
        out = _run_node(
            f"""
const tabsMod = require({json.dumps(str(bundle_out))});
const log = [];
let sendMode = "ok";
let sendAttempt = 0;
let tabUrl = "https://example.com/form";

global.chrome = {{
  tabs: {{
    async get(id) {{ return {{ id, url: tabUrl, active: true }}; }},
    async query() {{ return [{{ id: 7, url: tabUrl, active: true }}]; }},
    async sendMessage(tabId, req) {{
      sendAttempt += 1;
      log.push("send:" + sendAttempt + ":" + req.op);
      if (sendMode === "ok") return {{ ok: true, result: {{ hit: "cached" }} }};
      if (sendMode === "missing_once") {{
        if (sendAttempt === 1) throw new Error("Could not establish connection. Receiving end does not exist.");
        return {{ ok: true, result: {{ hit: "after_inject" }} }};
      }}
      if (sendMode === "port_closed") {{
        throw new Error("The message port closed before a response was received.");
      }}
    }},
  }},
  scripting: {{
    async executeScript(spec) {{
      log.push("inject:" + spec.target.tabId);
      return [];
    }},
  }},
}};

(async () => {{
  // 1. Permission denied fires BEFORE sendMessage or inject.
  let permErr = null;
  try {{ await tabsMod.runInPage("read_page", {{}}, false); }} catch (e) {{ permErr = e.code; }}

  // 2. Unsupported chrome:// URL fires BEFORE sendMessage or inject.
  tabUrl = "chrome://settings";
  let unsupErr = null;
  try {{ await tabsMod.runInPage("read_page", {{}}, true); }} catch (e) {{ unsupErr = e.code; }}
  const logBeforeSupported = [...log];

  // 3. Content script already installed -> sendMessage succeeds, ZERO executeScript calls.
  tabUrl = "https://example.com/form";
  sendMode = "ok"; sendAttempt = 0; log.length = 0;
  const r1 = await tabsMod.runInPage("read_page", {{}}, true);
  const logAlreadyInstalled = [...log];

  // 4. Missing receiver -> inject ONCE, retry sendMessage ONCE, succeeds.
  sendMode = "missing_once"; sendAttempt = 0; log.length = 0;
  const r2 = await tabsMod.runInPage("read_page", {{}}, true);
  const logMissingReceiver = [...log];

  // 5. Mid-action lost reply (message port closed) -> NO inject, NO retry!
  sendMode = "port_closed"; sendAttempt = 0; log.length = 0;
  let portClosedErr = null;
  try {{ await tabsMod.runInPage("click", {{ ref: "e1" }}, true); }} catch (e) {{ portClosedErr = e.code; }}
  const logPortClosed = [...log];

  console.log(JSON.stringify({{
    permErr,
    unsupErr,
    logBeforeSupported,
    r1,
    logAlreadyInstalled,
    r2,
    logMissingReceiver,
    portClosedErr,
    logPortClosed,
  }}));
}})();
""",
            tmp_path,
            f"fe_p1_9_tabs_{idx}.js",
        )
        assert out["permErr"] == "PERMISSION_DENIED"
        assert out["unsupErr"] == "UNSUPPORTED_PAGE"
        assert out["logBeforeSupported"] == []
        assert out["r1"] == {"hit": "cached"}
        assert out["logAlreadyInstalled"] == ["send:1:read_page"]
        assert out["r2"] == {"hit": "after_inject"}
        assert out["logMissingReceiver"] == ["send:1:read_page", "inject:7", "send:2:read_page"]
        assert out["portClosedErr"] == "EXTENSION_ERROR"
        assert out["logPortClosed"] == ["send:1:click"]


# --------------------------------------------------------------------------- #
# FE-P1-10 — Spotlight cold IPC, openBeside fresh show, pop-out close flush
# --------------------------------------------------------------------------- #


@requires_node
def test_fe_p1_10_spotlight_cold_ipc_and_open_beside_and_popout_close_flush(tmp_path):
    src = _read(MAIN_JS)
    toggle_fn = _lift(src, "function toggleSpotlight()")
    open_beside_fn = _lift(src, "function openBeside(app, fromWin)")
    open_popout_fn = _lift(src, "function openPopout(rawPath)")

    # 1. Cold vs warm toggleSpotlight: both event orders + hide/dismiss between events
    out_spot = _run_node(
        f"""
function makeEmitter() {{
  const map = new Map();
  return {{
    once(ev, fn) {{ (map.get(ev) || map.set(ev, []).get(ev)).push(fn); }},
    emit(ev) {{ const list = map.get(ev) || []; map.delete(ev); for (const fn of list) fn(); }},
  }};
}}
let quickFront = null;
function focusQuickAnswer() {{ return false; }}
function reopenQuickAnswer() {{ return false; }}
function rememberQuickFront() {{ return {{ front: true }}; }}
function quickResetStage() {{}}

function makeWin(loading) {{
  const em = makeEmitter();
  const wcEm = makeEmitter();
  let visible = false;
  let focused = false;
  const events = [];
  return {{
    events,
    emit: em.emit,
    emitWc: wcEm.emit,
    once: em.once,
    isDestroyed() {{ return false; }},
    isVisible() {{ return visible; }},
    isFocused() {{ return focused; }},
    show() {{ visible = true; events.push("show"); }},
    focus() {{ focused = true; events.push("focus"); }},
    hide() {{ visible = false; focused = false; events.push("hide"); em.emit("hide"); }},
    webContents: {{
      isLoading() {{ return loading; }},
      once: wcEm.once,
      send(ch) {{ events.push("send:" + ch); }},
    }},
  }};
}}

let currentWin = null;
function createSpotlightWindow() {{ return currentWin; }}
{toggle_fn}

// Case A: normal local-file order (did-finish-load BEFORE ready-to-show) ->
// zero unpainted show on did-finish-load; single show, single focus, single IPC on ready-to-show.
currentWin = makeWin(true);
toggleSpotlight();
const loadFirstBefore = [...currentWin.events];
currentWin.emitWc("did-finish-load");
const loadFirstAfterLoad = [...currentWin.events];
currentWin.emit("ready-to-show");
const loadFirstAfterReady = [...currentWin.events];

// Case B: reverse order (ready-to-show BEFORE did-finish-load) ->
// show + focus once on ready-to-show, IPC only on did-finish-load (no second focus).
currentWin = makeWin(true);
toggleSpotlight();
const readyFirstBefore = [...currentWin.events];
currentWin.emit("ready-to-show");
const readyFirstAfterReady = [...currentWin.events];
currentWin.emitWc("did-finish-load");
const readyFirstAfterLoad = [...currentWin.events];

// Case C: user dismisses/hides Spotlight (e.g. Esc/blur/IPC hide) between
// ready-to-show and did-finish-load -> no ghost re-show, no late spotlight:show.
currentWin = makeWin(true);
toggleSpotlight();
currentWin.emit("ready-to-show");
currentWin.hide();
currentWin.emitWc("did-finish-load");
const hideBetweenEvents = [...currentWin.events];

// Case D: second hotkey press hides focused Spotlight between ready-to-show
// and did-finish-load -> no ghost re-show, no late spotlight:show.
currentWin = makeWin(true);
toggleSpotlight();
currentWin.emit("ready-to-show");
toggleSpotlight();
currentWin.emitWc("did-finish-load");
const hotkeyHideBetween = [...currentWin.events];

// Case E: warm window -> immediate show + focus + send.
currentWin = makeWin(false);
toggleSpotlight();
const warmImmediate = [...currentWin.events];

console.log(JSON.stringify({{
  loadFirstBefore,
  loadFirstAfterLoad,
  loadFirstAfterReady,
  readyFirstBefore,
  readyFirstAfterReady,
  readyFirstAfterLoad,
  hideBetweenEvents,
  hotkeyHideBetween,
  warmImmediate,
}}));
""",
        tmp_path,
        "fe_p1_10_spot.js",
    )
    assert out_spot["loadFirstBefore"] == []
    assert out_spot["loadFirstAfterLoad"] == [], "did-finish-load must not show an unpainted window early"
    assert out_spot["loadFirstAfterReady"] == ["show", "focus", "send:spotlight:show"]
    assert out_spot["readyFirstBefore"] == []
    assert out_spot["readyFirstAfterReady"] == ["show", "focus"]
    assert out_spot["readyFirstAfterLoad"] == ["show", "focus", "send:spotlight:show"]
    assert out_spot["hideBetweenEvents"] == ["show", "focus", "hide"]
    assert out_spot["hotkeyHideBetween"] == ["show", "focus", "hide"]
    assert out_spot["warmImmediate"] == ["show", "focus", "send:spotlight:show"]

    # 2. openBeside fresh pop-out defers show() to ready-to-show
    out_beside = _run_node(
        f"""
const besideWins = new WeakMap();
const userDataDir = "";
const screen = {{ getAllDisplays() {{ return []; }} }};
const windowState = {{
  BESIDE_MIN_WIDTH: 360,
  BESIDE_MIN_HEIGHT: 480,
  loadBesideBounds() {{ return null; }},
  besidePlacement() {{ return {{ x: 100, y: 100, width: 420, height: 700 }}; }},
}};
function desktopLog() {{}}
function besideAppOf(a) {{ return a === "excel" ? "excel" : null; }}
function tellBeside() {{}}
let curWin = null;
let reusedFlag = false;
function openPopout() {{ return {{ ok: true, reused: reusedFlag }}; }}
function livePopout() {{ return curWin; }}

function makePopout(loading) {{
  const onceMap = new Map();
  const events = [];
  return {{
    events,
    emit(ev) {{ for (const fn of onceMap.get(ev) || []) fn(); onceMap.delete(ev); }},
    once(ev, fn) {{ (onceMap.get(ev) || onceMap.set(ev, []).get(ev)).push(fn); }},
    isDestroyed() {{ return false; }},
    isMaximized() {{ return false; }},
    isMinimized() {{ return false; }},
    isVisible() {{ return false; }},
    setMinimumSize() {{}},
    setBounds() {{}},
    setSize() {{}},
    setAlwaysOnTop() {{}},
    restore() {{}},
    show() {{ events.push("show"); }},
    focus() {{ events.push("focus"); }},
    webContents: {{
      isLoading() {{ return loading; }},
      on() {{}},
      send() {{}},
    }},
  }};
}}
{open_beside_fn}

reusedFlag = false;
curWin = makePopout(true);
openBeside("excel", null);
const freshBeforeReady = [...curWin.events];
curWin.emit("ready-to-show");
const freshAfterReady = [...curWin.events];

reusedFlag = true;
curWin = makePopout(false);
openBeside("excel", null);
const reusedImmediate = [...curWin.events];

console.log(JSON.stringify({{ freshBeforeReady, freshAfterReady, reusedImmediate }}));
""",
        tmp_path,
        "fe_p1_10_beside.js",
    )
    assert out_beside["freshBeforeReady"] == []
    assert out_beside["freshAfterReady"] == ["focus"]
    assert out_beside["reusedImmediate"] == ["show", "focus"]

    # 3. openPopout flushes bounds on `close` immediately without intercepting close
    assert 'win.once("close"' in open_popout_fn
    assert 'win.on("close"' not in open_popout_fn
    out_popout = _run_node(
        f"""
const path = require("path");
const saved = [];
const popouts = new Map();
const besideWins = new WeakMap();
const userDataDir = "/tmp/ud";
const authToken = "tok";
const windowState = {{
  BESIDE_KEY: "__beside__",
  savePopoutBounds(dir, key, bounds) {{ saved.push({{ dir, key, bounds }}); }},
}};
function normalizePopoutPath(p) {{ return p; }}
function livePopout() {{ return null; }}
function initialPopoutBounds() {{ return {{ width: 900, height: 700, x: 10, y: 20 }}; }}
function windowIcon() {{ return ""; }}
function installSpellcheckMenu() {{}}
function installPopoutCrashReload() {{}}
function announcePopoutSpeaker() {{}}
function popoutUrl(r) {{ return "http://127.0.0.1:8788" + r; }}
function isDashboardUrl() {{ return true; }}
function openExternalIfSafe() {{}}
function waitForDashboard() {{ return Promise.resolve(); }}

let created = null;
class BrowserWindow {{
  constructor() {{
    this._handlers = new Map();
    this._bounds = {{ x: 10, y: 20, width: 900, height: 700 }};
    this.webContents = {{
      on() {{}},
      setWindowOpenHandler() {{}},
      executeJavaScript() {{ return Promise.resolve("present"); }},
    }};
    created = this;
  }}
  on(ev, fn) {{ (this._handlers.get(ev) || this._handlers.set(ev, []).get(ev)).push(fn); }}
  once(ev, fn) {{ this.on(ev, fn); }}
  emit(ev, ...args) {{ for (const fn of this._handlers.get(ev) || []) fn(...args); }}
  isDestroyed() {{ return false; }}
  isMinimized() {{ return false; }}
  isFullScreen() {{ return false; }}
  isVisible() {{ return true; }}
  getBounds() {{ return this._bounds; }}
  loadURL() {{}}
}}
{open_popout_fn}

openPopout("/sessions");
created._bounds = {{ x: 333, y: 444, width: 1024, height: 768 }};
created.emit("move");
const savedBeforeClose = saved.length;
const closeEvt = {{ prevented: false, preventDefault() {{ this.prevented = true; }} }};
created.emit("close", closeEvt);
const savedAfterClose = [...saved];
created.emit("closed");
console.log(JSON.stringify({{ savedBeforeClose, savedAfterClose, prevented: closeEvt.prevented }}));
""",
        tmp_path,
        "fe_p1_10_popout.js",
    )
    assert out_popout["savedBeforeClose"] == 0
    assert out_popout["prevented"] is False
    assert out_popout["savedAfterClose"] == [
        {"dir": "/tmp/ud", "key": "/sessions", "bounds": {"x": 333, "y": 444, "width": 1024, "height": 768}}
    ]


# --------------------------------------------------------------------------- #
# FE-P2-3 — scoped in-flight guards inside installAskWatcher() and keepAwakeTick()
# --------------------------------------------------------------------------- #


@requires_node
def test_fe_p2_3_electron_poller_in_flight_guards(tmp_path):
    src = _read(MAIN_JS)
    ask_fn = _lift(src, "function installAskWatcher()")
    awake_fn = _lift(src, "function keepAwakeTick()")

    out = _run_node(
        f"""
let isQuitting = false;
let shuttingDown = false;
const ASK_WATCH_MS = 25000;
const ACTIVITY_PROBE_TIMEOUT_MS = 2000;
let askSeen = new Map();
let paneBlockedSeen = new Map();
let runOutcomeState = {{}};
let runOutcomeSince = "";
let runOutcomeWindowSeenAt = 0;
let keepAwakeState = {{ misses: 0, id: null }};
const powerSaveBlocker = {{}};
function speakingWindowOpen() {{ return false; }}
function planAskNotifications(s) {{ return {{ seen: s, waiting: 0, notify: [] }}; }}
function planPaneNotifications(s) {{ return {{ seen: s, notify: [] }}; }}
function planRunOutcomeNotifications(s) {{ return {{ state: s, notify: [] }}; }}
function setAskWaitingTooltip() {{}}
function showAskNotification() {{}}
function runOutcomePath() {{ return "/events"; }}
function quickOwnsOutcome() {{ return false; }}
function runOutcomeNewestTs() {{ return ""; }}
function maybeReportIdle() {{}}
function keepAwakeDecision() {{ return {{ want: false, misses: 0 }}; }}
function applyKeepAwake() {{ return false; }}
function desktopLog() {{}}
function refreshTrayMenu() {{}}

// Capture interval callback cleanly without real timers
let askIntervalCb = null;
const _origSetInterval = setInterval;
global.setInterval = (cb) => {{ askIntervalCb = cb; return {{ unref() {{}} }}; }};

let askReqCount = 0;
const askResolvers = [];
function daemonRequest() {{
  askReqCount += 1;
  return new Promise((r) => askResolvers.push(() => r({{ approvals: [], panes: [], entries: [] }})));
}}

let awakeReqCount = 0;
const awakeResolvers = [];
function probeDaemonActivity() {{
  awakeReqCount += 1;
  return new Promise((r) => awakeResolvers.push(() => r({{ active: false }})));
}}

{ask_fn}
{awake_fn}

(async () => {{
  installAskWatcher();
  // Fire two overlapping ticks while the first 3 requests are still pending
  askIntervalCb();
  const afterFirstAsk = askReqCount;
  askIntervalCb();
  const afterOverlapAsk = askReqCount;
  // Settle first batch -> next tick should fire again
  for (const r of askResolvers.splice(0)) r();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  askIntervalCb();
  const afterSettledAsk = askReqCount;
  for (const r of askResolvers.splice(0)) r();

  // keepAwakeTick overlap guard
  keepAwakeTick();
  const afterFirstAwake = awakeReqCount;
  keepAwakeTick();
  const afterOverlapAwake = awakeReqCount;
  for (const r of awakeResolvers.splice(0)) r();
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
  keepAwakeTick();
  const afterSettledAwake = awakeReqCount;
  for (const r of awakeResolvers.splice(0)) r();

  console.log(JSON.stringify({{
    afterFirstAsk,
    afterOverlapAsk,
    afterSettledAsk,
    afterFirstAwake,
    afterOverlapAwake,
    afterSettledAwake,
  }}));
}})();
""",
        tmp_path,
        "fe_p2_3.js",
    )
    assert out["afterFirstAsk"] == 3
    assert out["afterOverlapAsk"] == 3, "overlapping ask tick must be skipped while in flight"
    assert out["afterSettledAsk"] == 6, "ask tick must resume once prior poll settles"
    assert out["afterFirstAwake"] == 1
    assert out["afterOverlapAwake"] == 1, "overlapping keepAwakeTick must be skipped while in flight"
    assert out["afterSettledAwake"] == 2, "keepAwakeTick must resume once prior probe settles"


# --------------------------------------------------------------------------- #
# FE-P2-4 — elements.ts direct NodeList iteration (no Array.from, observe intact)
# --------------------------------------------------------------------------- #


def test_fe_p2_4_elements_iterates_nodelist_directly_and_keeps_observe_intact():
    src = _read(ELEMENTS_TS)
    touches = _lift(src, "export function touchesInteractive(")
    assert "Array.from(list)" not in touches, "touchesInteractive should iterate NodeList directly"
    assert "list.length" in touches and "list[i]" in touches
    # Guardrail: observe() must NOT short-circuit on this.moved
    observe_start = src.index("observe(): void {")
    observe_end = src.index("export function touchesInteractive(", observe_start)
    observe_body = src[observe_start:observe_end]
    assert "this.moved" not in observe_body
    assert 'this.bump("interactive mutation")' in observe_body
