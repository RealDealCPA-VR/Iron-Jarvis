"""Next leaps 36-c (build-out plan R4.42): Quick Ask keeps going when you look
away.

Close Quick Ask's window mid-answer and the answer carries on (the turn is
Iron Jarvis's own; the window only hides). While it is written out of sight
the main window's taskbar button shows progress; when it ends unseen a SMALL
DOT waits on the tray icon and on that button, and the hotkey then shows
THAT answer, not an empty box, until a new one starts. By default that is
all: the notice ("Your quick answer is ready") and the taskbar flash come
only under the Notifications row ``quick_ask_notice``, once per answer, and
the notice names no word from the chat, in any chat.

Done when: a quick ask closed mid-answer shows its finished answer on the
next hotkey press (``test_a_quick_ask_closed_mid_answer_...`` below).

House idiom (``test_desktop_idle_v1333.py``, ``test_leap37b_talk_key.py``):
the shipped functions are LIFTED out of ``desktop/main.js`` and run under
node against stubs, never copied, so a change to main.js runs here changed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_MAIN = ROOT / "desktop" / "main.js"
_PRELOAD = ROOT / "desktop" / "preload.js"

requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def _src() -> str:
    return _MAIN.read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift(start_marker: str) -> str:
    """From ``start_marker`` to the column-0 ``}`` that closes it."""
    src = _src()
    start = src.index(start_marker)
    end = src.index("\n}\n", start) + 3
    return src[start:end]


def _decl(name: str) -> str:
    m = re.search(rf"^(?:const|let) {name} = [^\n]*;", _src(), re.M)
    assert m, f"main.js has no top-level decl {name}"
    return m.group(0)


def _run(script: str, tmp_path: Path, name: str):
    f = tmp_path / f"{name}.js"
    f.write_text(script, encoding="utf-8")
    proc = subprocess.run(["node", str(f)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


#: The 36-c state, as main.js declares it.
_DECLS_36C = [
    "QUICK_REMEMBER_MS",
    "QUICK_TURN_POLL_MS",
    "QUICK_TURN_MISSES_MAX",
    "QUICK_TURN_IDS_MAX",
    "QUICK_ASK_NOTICE_KEY",
    "QUICK_READY_WORDS",
    "QUICK_FAILED_WORDS",
    "QUICK_NOTICE_NO_KEY",
    "quickChat",
    "quickWindowThread",
    "quickTurnIds",
    "quickLetGo",
    "quickDotOn",
    "quickProgressOn",
    "quickFlashing",
    "_quickPollTimer",
    "_quickForgetTimer",
    "_quickAsking",
    "_quickReadyDot",
    "_quickTrayReady",
]

#: The 36-c functions.
_FNS_36C = [
    "quickId",
    "quickResumeUrl",
    "quickAnswerOnScreen",
    "quickReadyDot",
    "quickTrayReady",
    "trayWordsNow",
    "trayPictureNow",
    "quickProgress",
    "quickDotSign",
    "stopQuickFlash",
    "quickSigns",
    "forgetQuickChat",
    "armQuickForget",
    "quickRemembered",
    "readQuickAskNotice",
    "quickAskNoticeOn",
    "quickNotice",
    "endQuickTurn",
    "checkQuickTurn",
    "quickPollTick",
    "noteQuickTurn",
    "quickAskTurn",
    "quickSeen",
    "quickLookedAway",
    "watchQuickAnswer",
    "watchMainForQuickSigns",
    "reopenQuickAnswer",
    "quickAskNew",
    "quickOwnsOutcome",
]

#: What they meet: the answer window (36-a), the talk key's sign (37-b), the
#: hotkey (toggleSpotlight), the config reader and the key's label.
_DECLS_AROUND = [
    "SPOTLIGHT_IDLE_DESTROY_MS",
    "QUICK_ASK_TTL_MS",
    "pendingQuickAsk",
    "QUICK_ANSWER_WIDTH",
    "QUICK_ANSWER_HEIGHT",
    "QUICK_ANSWER_ROUTE",
    "QUICK_THREAD_RX",
    "quickAnswerWin",
    "_quickAnswerDestroyTimer",
    "pendingMainCarry",
    "hotkeyState",
    "LISTENING_WORDS",
    "LISTENING_TRAY_TIP",
    "quickListenWanted",
    "quickListenActive",
    "quickMicOpen",
    "quickStopPending",
    "listeningSignOn",
    "trayTipBase",
    "_trayTipRaw",
    "trayImageBase",
    "_listeningBadge",
    # 37-c (moved on purpose): a press says whether the talk key is held, and
    # the tray shows the microphone while "Hey Jarvis" listens (off here);
    # tests/test_leap37c_hold_key.py and test_leap37c_wake_word.py run both.
    "quickHeld",
    "WAKE_TRAY_LINE",
    "wakeState",
]

_FNS_AROUND = [
    "wakeSignOn",  # 37-c (moved on purpose), see _DECLS_AROUND
    "quickAskUrl",
    "quickAnswerUrl",
    "quickAnswerBounds",
    "quickAnswerMainPath",
    "quickAnswerWorkArea",
    "dashboardPathOf",
    "isQuickAnswerPage",
    "liveQuickAnswer",
    "isFromQuickAnswer",
    "cancelQuickAnswerDestroy",
    "scheduleQuickAnswerDestroy",
    "showQuickAnswerWhenDrawn",
    "createQuickAnswerWindow",
    "openQuickAnswer",
    "focusQuickAnswer",
    "hideQuickAnswer",
    "quickAskToMain",
    "quickListenUrl",
    "sendToQuickAnswer",
    "pressTalkKey",
    "listeningBadge",
    "listeningOverlay",
    "setListeningSign",
    "watchMainForListening",
    "keepTrayTip",
    "quickAskListening",
    "endQuickListening",
    "quickListenNavigated",
    "watchQuickListening",
    "toggleSpotlight",
    "desktopSwitchSetting",
    "accelLabel",
]


def _lifted() -> str:
    return "\n".join(
        [_decl(n) for n in _DECLS_AROUND + _DECLS_36C]
        + [_lift(f"function {n}(") for n in _FNS_AROUND + _FNS_36C]
    )


_STUBS = """
let NOW = 1700000000000;
Date.now = () => NOW;
const built = [];
const overlay = [];
const progress = [];
const flashes = [];
let mainShown = 0;
let mainWin = {
  h: {},
  isDestroyed() { return false; },
  on(e, fn) { (this.h[e] = this.h[e] || []).push(fn); },
  setOverlayIcon(img, words) { overlay.push(img ? [img.p, words] : [null, words]); },
  setProgressBar(v) { progress.push(v); },
  flashFrame(on) { flashes.push(on); },
  loadURL() {},
};
const tips = [];
const images = [];
let tray = { setToolTip(t) { tips.push(t); }, setImage(img) { images.push(img.p); } };
const nativeImage = {
  createFromPath(p) { return { p, isEmpty() { return false; } }; },
  createEmpty() { return { p: "", isEmpty() { return true; } }; },
};
const notices = [];
class Notification {
  constructor(o) { this.o = o; this.h = {}; }
  on(e, fn) { this.h[e] = fn; }
  show() { notices.push(this); }
}
const FILES = {};
const fs = {
  readFileSync(f) {
    if (Object.prototype.hasOwnProperty.call(FILES, f)) return FILES[f];
    throw new Error("ENOENT: " + f);
  },
};
function updateChannelHome() { return "HOME"; }
function globalConfigFile() { return "GLOBAL/config.toml"; }
const asked = [];
const turns = {};
function daemonRequest(method, p) {
  asked.push(method + " " + p);
  const id = decodeURIComponent(String(p).split("/").pop());
  const r = turns[id];
  if (r === undefined) return Promise.reject(new Error("no such chat turn: " + id));
  if (r === "down") return Promise.reject(new Error("connect ECONNREFUSED"));
  return Promise.resolve(JSON.parse(JSON.stringify(r)));
}
function showMainWindow() { mainShown += 1; }
function openDashboardPath() { return true; }
function openExternalIfSafe() { return true; }
function quickCarryFor() { return null; }
const DASHBOARD_URL = "http://localhost:8788";
const DASHBOARD_ORIGINS = new Set(["http://localhost:8788", "http://127.0.0.1:8788"]);
function isDashboardUrl(url) { try { return DASHBOARD_ORIGINS.has(new URL(String(url)).origin); } catch { return false; } }
function isTrustedDashboardSender(event) { return !!(event && event.senderFrame && isDashboardUrl(event.senderFrame.url)); }
let authToken = "tok";
let isQuitting = false;
let shuttingDown = false;
const path = { join: (...a) => a.join("/") };
const __dirname = "D";
function windowIcon() { return "icon"; }
function installSpellcheckMenu() {}
function installPopoutCrashReload() {}
function waitForDashboard() { return Promise.resolve(); }
const screen = {
  getDisplayMatching() { return { workArea: { x: 0, y: 0, width: 1920, height: 1040 } }; },
  getPrimaryDisplay() { return { workArea: { x: 0, y: 0, width: 1920, height: 1040 } }; },
};
const timers = [];
function setTimeout(fn, ms) { const t = { fn, ms, live: true, unref() {} }; timers.push(t); return t; }
function clearTimeout(t) { if (t) t.live = false; }
const intervals = [];
function setInterval(fn, ms) { const t = { fn, ms, live: true, unref() {} }; intervals.push(t); return t; }
function clearInterval(t) { if (t) t.live = false; }
const liveIntervals = () => intervals.filter((t) => t.live);
// The box (the hotkey's empty Quick Ask box).
let boxOpened = 0;
const box = {
  visible: false,
  isDestroyed() { return false; },
  isVisible() { return this.visible; },
  isFocused() { return false; },
  show() { this.visible = true; },
  hide() { this.visible = false; },
  focus() {},
  getBounds() { return { x: 650, y: 180, width: 620, height: 150 }; },
  webContents: { send(ch) { if (ch === "spotlight:show") boxOpened += 1; } },
};
let spotlightWin = null;
function createSpotlightWindow() { spotlightWin = box; return box; }
function rememberQuickFront() { return null; }
let quickFront = null;
function quickResetStage() {}
class FakeContents {
  constructor() { this.handlers = {}; this.sent = []; this.loaded = []; this.id = Math.random(); }
  on(ev, fn) { (this.handlers[ev] = this.handlers[ev] || []).push(fn); }
  once(ev, fn) { const w = (...a) => { this.handlers[ev] = this.handlers[ev].filter((f) => f !== w); fn(...a); }; this.on(ev, w); }
  emit(ev, ...a) { for (const fn of [...(this.handlers[ev] || [])]) fn(...a); }
  setWindowOpenHandler() {}
  send(ch) { this.sent.push(ch); }
  executeJavaScript() { return Promise.resolve("present"); }
  reload() {}
}
class BrowserWindow {
  constructor(opts) { this.opts = opts; this.handlers = {}; this.visible = false; this.destroyed = false; this.webContents = new FakeContents(); this.focused = 0; built.push(this); }
  on(ev, fn) { (this.handlers[ev] = this.handlers[ev] || []).push(fn); }
  emit(ev, ...a) { for (const fn of [...(this.handlers[ev] || [])]) fn(...a); }
  isDestroyed() { return this.destroyed; }
  isVisible() { return this.visible; }
  show() { this.visible = true; this.emit("show"); }
  hide() { this.visible = false; this.emit("hide"); }
  focus() { this.focused += 1; }
  destroy() { this.destroyed = true; this.visible = false; this.emit("closed"); }
  setAlwaysOnTop() {}
  setBounds() {}
  getBounds() { return { x: 650, y: 180, width: 620, height: 150 }; }
  loadURL(u) { this.webContents.loaded.push(u); }
}
const flush = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => setImmediate(r)); };
const tickPolls = async () => { for (const t of liveIntervals()) t.fn(); await flush(); };
__LIFTED__
// As createTray and createMainWindow do.
trayImageBase = { p: "TRAY", isEmpty() { return false; } };
keepTrayTip(tray);
tray.setToolTip("Iron Jarvis — running");
watchMainForListening(mainWin);
watchMainForQuickSigns(mainWin);
hotkeyState.spotlight = "CommandOrControl+Shift+Space";
const ev = (win) => ({ senderFrame: { url: "http://localhost:8788/chat" }, sender: win.webContents });
const say = (win, turn, thread, running) => quickAskTurn(ev(win), { turn, thread, running });
const last = (a) => (a.length ? a[a.length - 1] : "none");
const sign = () => ({
  overlay: last(overlay),
  progress: last(progress),
  tip: last(tips),
  img: last(images),
  notices: notices.length,
  flash: last(flashes),
  polling: liveIntervals().length,
});
// A new Quick Ask from the box (runSpotlightTask), drawn.
const ask = () => {
  const win = openQuickAnswer(quickAnswerUrl(DASHBOARD_URL));
  win.webContents.emit("did-finish-load");
  win.webContents.emit("did-navigate", {}, win.webContents.loaded[win.webContents.loaded.length - 1]);
  return win;
};
"""


# ---------------------------------------------------------------------------
# The done line, with nothing turned on: progress while out of sight, a dot
# when it ends unseen, and the hotkey shows THAT answer
# ---------------------------------------------------------------------------

_DEFAULT = (
    _STUBS
    + """
(async () => {
  const out = {};
  const win = ask();
  out.firstLoad = win.webContents.loaded.slice();
  // The page names its turn (before the chat is saved), then its chat.
  out.said = say(win, "t1", "", true);
  say(win, "t1", "c1", true);
  out.onScreen = sign();
  // Closed mid-answer (Esc, the close button): progress, and the check starts.
  win.hide();
  out.closedMid = sign();
  out.pollMs = liveIntervals().map((t) => t.ms);
  // Still being written: the record says so, nothing else changes.
  turns.t1 = { turn_id: "t1", status: "running", running: true, thread_id: "c1" };
  await tickPolls();
  out.stillRunning = sign();
  // It ends while nobody looks: the dot, on the button and the tray, and
  // nothing louder (the Notifications row is off).
  turns.t1 = { turn_id: "t1", status: "done", running: false, thread_id: "c1" };
  await tickPolls();
  out.endedUnseen = sign();
  out.asked = asked.slice();
  // The hidden page's own late word changes nothing (the end is the record's).
  say(win, "t1", "c1", false);
  await flush();
  out.askedAfterLateWord = asked.length;
  // The tray's words change meanwhile: the ready line stays under them.
  tray.setToolTip("Iron Jarvis — update ready");
  out.tipAfterUpdate = last(tips);
  // THE HOTKEY: the finished answer, the same window, not an empty box.
  toggleSpotlight();
  out.reopened = { visible: win.visible, loads: win.webContents.loaded.length, boxOpened, built: built.length };
  out.afterReopen = sign();
  // Seen, then closed again: no dot comes back.
  win.hide();
  out.afterSeenHide = sign();
  // Pressed again within half an hour: still that answer.
  NOW += 10 * 60 * 1000;
  toggleSpotlight();
  out.secondReopen = { visible: win.visible, loads: win.webContents.loaded.length, boxOpened };
  win.hide();
  // Half an hour after it was last on screen it is let go: the box opens.
  NOW += QUICK_REMEMBER_MS + 1;
  if (_quickForgetTimer && _quickForgetTimer.live) _quickForgetTimer.fn();
  out.forgotten = quickChat === null;
  toggleSpotlight();
  out.afterForget = { boxOpened, visible: win.visible };
  out.rememberMs = QUICK_REMEMBER_MS;
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_a_quick_ask_closed_mid_answer_shows_its_finished_answer_on_the_next_hotkey_press(tmp_path):
    out = _run(_DEFAULT.replace("__LIFTED__", _lifted()), tmp_path, "default")
    running = "Iron Jarvis — running"
    ready = "Your quick answer is ready"
    dot = "D/assets/ready-dot.png"
    tray_dot = "D/assets/tray-ready.png"
    assert out["firstLoad"] == ["http://localhost:8788/chat?new=1&quick=1&compact=1&popout=1"]
    assert out["said"] is True
    # On screen: nothing outside the window.
    assert out["onScreen"] == {
        "overlay": "none", "progress": "none", "tip": running, "img": "none",
        "notices": 0, "flash": "none", "polling": 0,
    }
    # Closed mid-answer: the taskbar button shows progress (no number), and
    # Iron Jarvis's record is asked every 5 seconds, by one timer.
    assert out["closedMid"]["progress"] == 2
    assert out["closedMid"]["overlay"] == "none" and out["closedMid"]["notices"] == 0
    assert out["pollMs"] == [5000]
    assert out["stillRunning"]["progress"] == 2 and out["stillRunning"]["overlay"] == "none"
    # Ended unseen: the dot on the button and the tray, the ready line under
    # the tray's words; no notice and no flash by default; the check stops.
    assert out["endedUnseen"] == {
        "overlay": [dot, ready], "progress": -1, "tip": f"{running}\n{ready}", "img": tray_dot,
        "notices": 0, "flash": "none", "polling": 0,
    }
    assert out["asked"] == ["GET /chat/turns/t1", "GET /chat/turns/t1"]
    assert out["askedAfterLateWord"] == 2
    assert out["tipAfterUpdate"] == f"Iron Jarvis — update ready\n{ready}"
    # The next hotkey press shows the finished answer: the same window, no
    # new page, no empty box.
    assert out["reopened"] == {"visible": True, "loads": 1, "boxOpened": 0, "built": 1}
    # On screen, the dot goes, from the button and the tray.
    assert out["afterReopen"]["overlay"] == [None, ""]
    assert out["afterReopen"]["img"] == "TRAY"
    assert out["afterReopen"]["tip"] == "Iron Jarvis — update ready"
    assert out["afterReopen"]["progress"] == -1
    assert out["afterSeenHide"]["overlay"] == [None, ""] and out["afterSeenHide"]["img"] == "TRAY"
    assert out["secondReopen"] == {"visible": True, "loads": 1, "boxOpened": 0}
    # Remembered for half an hour, then the hotkey opens the box again.
    assert out["forgotten"] is True
    assert out["afterForget"] == {"boxOpened": 1, "visible": False}
    # Half an hour, as the Handbook says.
    assert out["rememberMs"] == 30 * 60 * 1000


# ---------------------------------------------------------------------------
# The window was destroyed meanwhile: the hotkey opens that chat again
# ---------------------------------------------------------------------------

_DESTROYED = (
    _STUBS
    + """
(async () => {
  const out = {};
  const win = ask();
  // Closed before the chat was saved: the page named only its turn.
  say(win, "t2", "", true);
  win.hide();
  // The idle timer destroys the hidden window; the answer goes on.
  win.destroy();
  out.afterDestroy = sign();
  turns.t2 = { turn_id: "t2", status: "done", running: false, thread_id: "c2" };
  await tickPolls();
  out.ended = sign();
  // The hotkey opens THAT chat (the record named it), compact, as a pop-out:
  // nothing is sent again.
  toggleSpotlight();
  const again = built[built.length - 1];
  out.built = built.length;
  out.loaded = again.webContents.loaded.slice();
  again.webContents.emit("did-finish-load");
  out.shown = again.visible;
  out.afterShown = sign();
  out.boxOpened = boxOpened;
  // A later answer, then another chat opened in the same window (a chat
  // link stays there) and the window closed: the key opens the ANSWER's
  // chat in it, not the one it was left on.
  say(again, "t3", "c3", true);
  again.hide();
  turns.t3 = { turn_id: "t3", status: "done", running: false, thread_id: "c3" };
  await tickPolls();
  again.show();
  again.webContents.emit("did-navigate", {}, "http://localhost:8788/chat?thread=c9&compact=1&popout=1");
  say(again, "", "c9", false);
  again.hide();
  toggleSpotlight();
  out.otherChatLoads = again.webContents.loaded.slice(1);
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_a_destroyed_window_s_answer_opens_again_on_its_chat(tmp_path):
    out = _run(_DESTROYED.replace("__LIFTED__", _lifted()), tmp_path, "destroyed")
    assert out["afterDestroy"]["progress"] == 2 and out["afterDestroy"]["polling"] == 1
    assert out["ended"]["overlay"] == ["D/assets/ready-dot.png", "Your quick answer is ready"]
    assert out["built"] == 2
    assert out["loaded"] == ["http://localhost:8788/chat?thread=c2&compact=1&popout=1"]
    assert out["shown"] is True
    assert out["afterShown"]["overlay"] == [None, ""] and out["afterShown"]["img"] == "TRAY"
    assert out["boxOpened"] == 0
    assert out["otherChatLoads"] == ["http://localhost:8788/chat?thread=c3&compact=1&popout=1"]


# ---------------------------------------------------------------------------
# Under the Notifications row: ONE notice and a flash per unseen answer, its
# own words only
# ---------------------------------------------------------------------------

_NOTICE = (
    _STUBS
    + """
(async () => {
  const out = {};
  FILES["HOME/config.toml"] = "quick_ask_notice = true\\n";
  // Done, unseen: one notice, a flash.
  let win = ask();
  say(win, "t4", "c4", true);
  win.hide();
  turns.t4 = { turn_id: "t4", status: "done", running: false, thread_id: "c4" };
  await tickPolls();
  out.done = { notices: notices.map((n) => n.o), flash: last(flashes), overlay: last(overlay) };
  // Never twice for one answer: more checks, the page's late word, a second end.
  await tickPolls();
  say(win, "t4", "c4", false);
  endQuickTurn("done", NOW);
  await flush();
  out.stillOne = notices.length;
  // A click on the notice shows the answer, as the key does; the flash stops.
  notices[0].h.click();
  out.click = { visible: win.visible, flash: last(flashes), mainShown, loads: win.webContents.loaded.length };
  // Could not finish: its own words, the same dot.
  win = ask();
  out.newAskClears = { overlay: last(overlay), img: last(images) };
  say(win, "t5", "c5", true);
  win.hide();
  turns.t5 = { turn_id: "t5", status: "error", running: false, thread_id: "c5" };
  await tickPolls();
  out.failed = { title: last(notices).o.title, overlay: last(overlay), count: notices.length };
  // Cut off (an Iron Jarvis restart ended the turn: "interrupted"): it could
  // not finish either, so the same dot, its own words and one flash.
  win = ask();
  const flashesBeforeCut = flashes.filter((f) => f === true).length;
  say(win, "t5r", "c5r", true);
  win.hide();
  turns.t5r = { turn_id: "t5r", status: "interrupted", running: false, thread_id: "c5r" };
  await tickPolls();
  out.interrupted = {
    title: last(notices).o.title,
    overlay: last(overlay),
    count: notices.length,
    flashes: flashes.filter((f) => f === true).length - flashesBeforeCut,
  };
  // Stopped: no dot, no notice.
  win = ask();
  say(win, "t6", "c6", true);
  win.hide();
  turns.t6 = { turn_id: "t6", status: "stopped", running: false, thread_id: "c6" };
  await tickPolls();
  out.stopped = { count: notices.length, overlay: last(overlay), progress: last(progress) };
  // No Quick Ask key set: the notice says where to open it instead.
  hotkeyState.spotlight = null;
  win = ask();
  say(win, "t7", "c7", true);
  win.hide();
  turns.t7 = { turn_id: "t7", status: "done", running: false, thread_id: "c7" };
  await tickPolls();
  out.noKey = last(notices).o;
  // Never shown for half an hour: let go, and its dot with it.
  NOW += QUICK_REMEMBER_MS + 1;
  if (_quickForgetTimer && _quickForgetTimer.live) _quickForgetTimer.fn();
  out.letGo = { chat: quickChat === null, overlay: last(overlay), img: last(images), tip: last(tips) };
  // Ended while on screen: seen, so nothing at all.
  hotkeyState.spotlight = "CommandOrControl+Shift+Space";
  win = ask();
  const before = { notices: notices.length, overlays: overlay.length, flashes: flashes.length };
  say(win, "t8", "c8", true);
  turns.t8 = { turn_id: "t8", status: "done", running: false, thread_id: "c8" };
  say(win, "t8", "c8", false);
  await flush();
  out.seen = {
    asked: asked[asked.length - 1],
    notices: notices.length - before.notices,
    overlays: overlay.length - before.overlays,
    flashes: flashes.length - before.flashes,
    polling: liveIntervals().length,
  };
  // The row turned off again in the state home: its "false" wins over the
  // other file's "true", and no notice comes.
  FILES["HOME/config.toml"] = "quick_ask_notice = false\\n";
  FILES["GLOBAL/config.toml"] = "quick_ask_notice = true\\n";
  win = ask();
  say(win, "t9", "c9", true);
  win.hide();
  turns.t9 = { turn_id: "t9", status: "done", running: false, thread_id: "c9" };
  await tickPolls();
  out.offAgain = { count: notices.length, overlay: last(overlay) };
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_the_notice_and_the_flash_come_only_under_the_row_once_per_answer_in_their_own_words(tmp_path):
    out = _run(_NOTICE.replace("__LIFTED__", _lifted()), tmp_path, "notice")
    dot = ["D/assets/ready-dot.png", "Your quick answer is ready"]
    assert out["done"] == {
        "notices": [{"title": "Your quick answer is ready", "body": "Press Ctrl+Shift+Space to read it."}],
        "flash": True,
        "overlay": dot,
    }
    assert out["stillOne"] == 1
    assert out["click"] == {"visible": True, "flash": False, "mainShown": 0, "loads": 1}
    # A new question lets the last answer go, its dot at once.
    assert out["newAskClears"] == {"overlay": [None, ""], "img": "TRAY"}
    assert out["failed"] == {"title": "Your quick answer could not finish", "overlay": dot, "count": 2}
    # An answer an Iron Jarvis restart cut off could not finish either.
    assert out["interrupted"] == {"title": "Your quick answer could not finish", "overlay": dot, "count": 3, "flashes": 1}
    assert out["stopped"]["count"] == 3
    assert out["stopped"]["overlay"] == [None, ""] and out["stopped"]["progress"] == -1
    assert out["noKey"] == {"title": "Your quick answer is ready", "body": "Open Quick Ask from the tray icon to read it."}
    assert out["letGo"] == {"chat": True, "overlay": [None, ""], "img": "TRAY", "tip": "Iron Jarvis — running"}
    # Ended on screen: asked once (the page said it stopped), nothing shown.
    assert out["seen"] == {"asked": "GET /chat/turns/t8", "notices": 0, "overlays": 0, "flashes": 0, "polling": 0}
    # The state home's "false" wins over the global file's "true".
    assert out["offAgain"] == {"count": 4, "overlay": dot}


# ---------------------------------------------------------------------------
# The record's silence: a turn it does not know, and Iron Jarvis not answering
# ---------------------------------------------------------------------------

_RECORD = (
    _STUBS
    + """
(async () => {
  const out = {};
  // A turn the record never knows: given up after QUICK_TURN_MISSES_MAX checks.
  let win = ask();
  say(win, "u1", "d1", true);
  win.hide();
  for (let i = 0; i < QUICK_TURN_MISSES_MAX - 1; i++) await tickPolls();
  out.beforeGiveUp = sign();
  await tickPolls();
  out.gaveUp = sign();
  // The page says it stopped and the record does not know it: ended, no dot.
  win = ask();
  say(win, "u2", "d2", true);
  say(win, "u2", "d2", false);
  await flush();
  out.pageDoneUnknown = { running: quickChat ? quickChat.running : null, overlay: last(overlay) };
  // Iron Jarvis not answering is not an end: asked again and again.
  win = ask();
  say(win, "u3", "d3", true);
  win.hide();
  turns.u3 = "down";
  for (let i = 0; i < QUICK_TURN_MISSES_MAX + 5; i++) await tickPolls();
  out.down = sign();
  turns.u3 = { turn_id: "u3", status: "done", running: false, thread_id: "d3" };
  await tickPolls();
  out.backUp = sign();
  // A check is on its way (the record still says running) when the window
  // is shown and the page says it stopped: asked again the moment that
  // answer lands, so the end is not missed while nothing checks.
  win = ask();
  say(win, "u4", "d4", true);
  win.hide();
  turns.u4 = { turn_id: "u4", status: "running", running: true, thread_id: "d4" };
  const before = asked.length;
  for (const t of liveIntervals()) t.fn();
  turns.u4 = { turn_id: "u4", status: "done", running: false, thread_id: "d4" };
  win.show();
  say(win, "u4", "d4", false);
  await flush();
  out.inFlight = { asks: asked.length - before, running: quickChat ? quickChat.running : null, overlay: last(overlay) };
  // A check of the LAST answer is on its way when a new one starts and its
  // page says it stopped: the new one is asked once that check lands.
  win.hide();
  win = ask();
  say(win, "u5", "d5", true);
  win.hide();
  turns.u5 = { turn_id: "u5", status: "running", running: true, thread_id: "d5" };
  for (const t of liveIntervals()) t.fn();
  win = ask();
  turns.u6 = { turn_id: "u6", status: "done", running: false, thread_id: "d6" };
  say(win, "u6", "d6", true);
  say(win, "u6", "d6", false);
  await flush();
  out.newTurnAsked = {
    running: quickChat ? quickChat.running : null,
    asks: asked.filter((a) => a.endsWith("/u6")).length,
    overlay: last(overlay),
  };
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_only_the_record_ends_a_turn_and_a_silent_record_is_given_up_without_a_dot(tmp_path):
    out = _run(_RECORD.replace("__LIFTED__", _lifted()), tmp_path, "record")
    assert out["beforeGiveUp"]["progress"] == 2 and out["beforeGiveUp"]["polling"] == 1
    assert out["gaveUp"]["progress"] == -1 and out["gaveUp"]["polling"] == 0
    assert out["gaveUp"]["overlay"] == "none" and out["gaveUp"]["img"] == "none"
    assert out["pageDoneUnknown"] == {"running": False, "overlay": "none"}
    assert out["down"]["progress"] == 2 and out["down"]["polling"] == 1 and out["down"]["overlay"] == "none"
    assert out["backUp"]["overlay"] == ["D/assets/ready-dot.png", "Your quick answer is ready"]
    assert out["backUp"]["polling"] == 0
    assert out["inFlight"] == {"asks": 2, "running": False, "overlay": [None, ""]}
    assert out["newTurnAsked"] == {"running": False, "asks": 1, "overlay": [None, ""]}


# ---------------------------------------------------------------------------
# An end seen on screen stays seen while the record catches up (review of
# 36-c, round 1): the page's word and the record's end are not one moment.
# The daemon sets a turn's status in `_drive`'s finally, after the lane's own
# finally, so the page can say "stopped" (an error frame, a Stop) while the
# record still says running, or while Iron Jarvis does not answer at all.
# Every order of that kind ends the same way: no moving bar, no dot, no
# notice, no flash for an answer whose end the user saw.
# ---------------------------------------------------------------------------

_SEEN_END = (
    _STUBS
    + """
(async () => {
  const out = {};
  // The row is ON: a wrong "unseen" would show a notice and a flash too.
  FILES["HOME/config.toml"] = "quick_ask_notice = true\\n";
  const count = () => ({
    bars: progress.filter((p) => p === 2).length,
    dots: overlay.filter((o) => o[0] === "D/assets/ready-dot.png").length,
    trayDots: images.filter((p) => p === "D/assets/tray-ready.png").length,
    notices: notices.length,
    flashes: flashes.filter((f) => f === true).length,
  });
  const since = (b) => {
    const n = count();
    return {
      bars: n.bars - b.bars, dots: n.dots - b.dots, trayDots: n.trayDots - b.trayDots,
      notices: n.notices - b.notices, flashes: n.flashes - b.flashes,
    };
  };
  const state = () => ({ running: quickChat ? quickChat.running : null, polling: liveIntervals().length });
  const running = (id) => ({ turn_id: id, status: "running", running: true, thread_id: "h" });
  const ended = (id, status) => ({ turn_id: id, status, running: false, thread_id: "h" });

  // 1. The record a moment behind an error the page showed on screen: then
  //    the record says error, then the window is closed, then a check.
  let win = ask();
  let b = count();
  say(win, "x1", "h1", true);
  turns.x1 = running("x1");
  say(win, "x1", "h1", false);
  await flush();
  out.lagOnScreen = state();
  turns.x1 = ended("x1", "error");
  win.hide();
  out.lagHidden = { ...since(b), ...state() };
  await tickPolls();
  out.lag = { ...since(b), ...state(), overlay: last(overlay) };

  // 2. Iron Jarvis not answering at the page's word; done later.
  win = ask();
  b = count();
  say(win, "x2", "h2", true);
  turns.x2 = "down";
  say(win, "x2", "h2", false);
  await flush();
  out.downOnScreen = state();
  turns.x2 = ended("x2", "done");
  win.hide();
  out.downHidden = { ...since(b), ...state() };
  await tickPolls();
  out.down = { ...since(b), ...state() };

  // 3. Stop pressed on screen, the record a moment behind.
  win = ask();
  b = count();
  say(win, "x3", "h3", true);
  turns.x3 = running("x3");
  say(win, "x3", "h3", false);
  await flush();
  turns.x3 = ended("x3", "stopped");
  win.hide();
  out.stopHidden = { ...since(b), ...state() };
  await tickPolls();
  out.stop = { ...since(b), ...state() };

  // 4. Finished out of sight with the record behind, then LOOKED AT before
  //    the record settled, closed again, and only then settled: seen.
  win = ask();
  say(win, "x4", "h4", true);
  win.hide();
  turns.x4 = running("x4");
  say(win, "x4", "h4", false);
  await flush();
  win.show();
  await flush(); // the check the window's showing asks lands: still running
  b = count();
  out.lookedOnScreen = state();
  win.hide();
  out.lookedHidden = { ...since(b), ...state() };
  turns.x4 = ended("x4", "done");
  await tickPolls();
  out.looked = { ...since(b), ...state() };

  // 5. The asking is bounded: a record that never settles after an end seen
  //    on screen is given up after QUICK_TURN_MISSES_MAX checks (the page's
  //    word was the first), with nothing shown; the same for silence.
  win = ask();
  b = count();
  say(win, "x5", "h5", true);
  turns.x5 = running("x5");
  say(win, "x5", "h5", false);
  await flush();
  for (let i = 0; i < QUICK_TURN_MISSES_MAX - 2; i++) await tickPolls();
  out.boundBefore = state();
  await tickPolls();
  out.bound = { ...since(b), ...state() };
  win.hide();
  out.boundHidden = { ...since(b), ...state() };
  win = ask();
  b = count();
  say(win, "x6", "h6", true);
  turns.x6 = "down";
  say(win, "x6", "h6", false);
  await flush();
  for (let i = 0; i < QUICK_TURN_MISSES_MAX - 2; i++) await tickPolls();
  out.silentBefore = state();
  await tickPolls();
  out.silent = { ...since(b), ...state() };

  // 6. NOT seen: finished out of sight with the record behind, and settled
  //    before anyone looked: the dot, and (the row on) one notice and a flash.
  win = ask();
  say(win, "x7", "h7", true);
  win.hide();
  b = count();
  turns.x7 = running("x7");
  say(win, "x7", "h7", false);
  await flush();
  out.unseenLag = state();
  await tickPolls();
  turns.x7 = ended("x7", "done");
  await tickPolls();
  out.unseen = { ...since(b), ...state(), overlay: last(overlay) };

  // 7. The window was destroyed while the answer was written, the record
  //    settled between two checks, and the key opened the chat again: the
  //    new page shows the end without naming the turn (it is over, so it is
  //    not rejoined). Seen; closed again, nothing comes.
  win = ask();
  say(win, "x8", "h8", true);
  win.hide();
  win.destroy();
  turns.x8 = running("x8");
  await tickPolls();
  turns.x8 = ended("x8", "done");
  toggleSpotlight();
  const again = built[built.length - 1];
  again.webContents.emit("did-finish-load");
  b = count();
  say(again, "", "h8", false);
  await flush();
  out.reopenedOnScreen = { ...state(), loaded: again.webContents.loaded.slice(), visible: again.visible };
  again.hide();
  await tickPolls();
  out.reopened = { ...since(b), ...state() };
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_an_end_seen_on_screen_stays_seen_while_the_record_catches_up(tmp_path):
    out = _run(_SEEN_END.replace("__LIFTED__", _lifted()), tmp_path, "seen_end")
    nothing = {"bars": 0, "dots": 0, "trayDots": 0, "notices": 0, "flashes": 0}
    # 1. The record still says running when the page says it stopped on
    # screen: the record is asked again, ON screen, until it settles.
    assert out["lagOnScreen"] == {"running": True, "polling": 1}
    # Closed meanwhile: no moving bar for an answer already read.
    assert out["lagHidden"] == {**nothing, "running": True, "polling": 1}
    # Settled as an error: seen, so no dot, no notice, no flash; the check stops.
    assert out["lag"] == {**nothing, "running": False, "polling": 0, "overlay": "none"}
    # 2. Iron Jarvis silent at the page's word, done later: the same.
    assert out["downOnScreen"] == {"running": True, "polling": 1}
    assert out["downHidden"] == {**nothing, "running": True, "polling": 1}
    assert out["down"] == {**nothing, "running": False, "polling": 0}
    # 3. A Stop, the record a moment behind: no bar for a stopped answer.
    assert out["stopHidden"] == {**nothing, "running": True, "polling": 1}
    assert out["stop"] == {**nothing, "running": False, "polling": 0}
    # 4. Looked at after it finished, before the record settled: seen.
    assert out["lookedOnScreen"] == {"running": True, "polling": 1}
    assert out["lookedHidden"] == {**nothing, "running": True, "polling": 1}
    assert out["looked"] == {**nothing, "running": False, "polling": 0}
    # 5. Bounded: QUICK_TURN_MISSES_MAX checks, then given up with nothing shown.
    assert out["boundBefore"] == {"running": True, "polling": 1}
    assert out["bound"] == {**nothing, "running": False, "polling": 0}
    assert out["boundHidden"] == {**nothing, "running": False, "polling": 0}
    assert out["silentBefore"] == {"running": True, "polling": 1}
    assert out["silent"] == {**nothing, "running": False, "polling": 0}
    # 6. Not seen: the record's late end still brings the dot, the notice
    # (the row is on) and the flash, once.
    assert out["unseenLag"] == {"running": True, "polling": 1}
    assert out["unseen"] == {
        "bars": 0, "dots": 1, "trayDots": 1, "notices": 1, "flashes": 1,
        "running": False, "polling": 0,
        "overlay": ["D/assets/ready-dot.png", "Your quick answer is ready"],
    }
    # 7. Opened again on its chat after the record settled between checks:
    # asked the moment it is on screen, so that end is seen.
    assert out["reopenedOnScreen"] == {
        "running": False, "polling": 0,
        "loaded": ["http://localhost:8788/chat?thread=h8&compact=1&popout=1"], "visible": True,
    }
    assert out["reopened"] == {**nothing, "running": False, "polling": 0}


# ---------------------------------------------------------------------------
# The microphone's sign and the dot share the button and the tray
# ---------------------------------------------------------------------------

_SHARED = (
    _STUBS
    + """
(async () => {
  const out = {};
  const win = ask();
  say(win, "v1", "e1", true);
  win.hide();
  turns.v1 = { turn_id: "v1", status: "done", running: false, thread_id: "e1" };
  await tickPolls();
  out.dot = sign();
  // The talk key's microphone opens (37-b): its badge is in front.
  setListeningSign(true);
  out.listening = sign();
  // It closes: the dot is back, with its line.
  setListeningSign(false);
  out.closed = sign();
  // A main window built again from the tray shows the dot as it shows.
  const again = [];
  const main2 = {
    h: {},
    isDestroyed() { return false; },
    on(e, fn) { (this.h[e] = this.h[e] || []).push(fn); },
    setOverlayIcon(img, words) { again.push(img ? [img.p, words] : [null, words]); },
    setProgressBar() {},
  };
  watchMainForListening(main2);
  watchMainForQuickSigns(main2);
  mainWin = main2;
  for (const fn of main2.h.show) fn();
  out.main2 = again.slice();
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_the_microphone_badge_goes_in_front_of_the_dot_and_the_dot_comes_back(tmp_path):
    out = _run(_SHARED.replace("__LIFTED__", _lifted()), tmp_path, "shared")
    dot = ["D/assets/ready-dot.png", "Your quick answer is ready"]
    badge = "D/assets/listening-badge.png"
    assert out["dot"]["overlay"] == dot
    assert out["listening"]["overlay"] == [badge, "Listening"]
    assert out["listening"]["img"] == badge and out["listening"]["tip"] == "Iron Jarvis — Listening"
    assert out["closed"]["overlay"] == dot
    assert out["closed"]["img"] == "D/assets/tray-ready.png"
    assert out["closed"]["tip"] == "Iron Jarvis — running\nYour quick answer is ready"
    assert dot in out["main2"]


# ---------------------------------------------------------------------------
# Only the answer window's own page speaks; "New question" and "Continue in
# the main window" let the answer go
# ---------------------------------------------------------------------------

_SENDERS = (
    _STUBS
    + """
(async () => {
  const out = {};
  let win = ask();
  const other = { senderFrame: { url: "http://localhost:8788/chat" }, sender: { id: "main" } };
  const offSite = { senderFrame: { url: "https://elsewhere.example.com/" }, sender: win.webContents };
  out.otherTurn = quickAskTurn(other, { turn: "w0", thread: "f0", running: true });
  out.offSiteTurn = quickAskTurn(offSite, { turn: "w0", thread: "f0", running: true });
  out.badIds = quickAskTurn(ev(win), { turn: "../x", thread: "a b", running: true });
  out.chatAfterRefused = quickChat;
  out.otherNew = quickAskNew(other);
  // A dot waits; "New question" lets it go and opens the empty box.
  say(win, "w1", "f1", true);
  win.hide();
  turns.w1 = { turn_id: "w1", status: "done", running: false, thread_id: "f1" };
  await tickPolls();
  out.dotBefore = last(overlay);
  toggleSpotlight();
  out.newQuestion = quickAskNew(ev(win));
  out.afterNew = { chat: quickChat, overlay: last(overlay), visible: win.visible, boxOpened };
  // "Continue in the main window": the chat is the main window's now; the
  // tray's long-reply notice may say its end again.
  box.visible = false;
  win = ask();
  say(win, "w2", "f2", true);
  out.ownedBefore = quickOwnsOutcome({ type: "chat.turn_finished", payload: { turn_id: "w2" } });
  const drawsBefore = progress.length;
  quickAskToMain(ev(win), { thread: "f2" });
  out.afterContinue = {
    chat: quickChat,
    visible: win.visible,
    progress: progress.slice(drawsBefore),
    owned: quickOwnsOutcome({ type: "chat.turn_finished", payload: { turn_id: "w2" } }),
    w1Owned: quickOwnsOutcome({ type: "chat.turn_finished", payload: { turn_id: "w1" } }),
  };
  out.notOwned = [
    quickOwnsOutcome({ type: "session.completed", payload: { turn_id: "w1" } }),
    quickOwnsOutcome({ type: "chat.turn_finished", payload: { turn_id: "nope" } }),
    quickOwnsOutcome({ type: "chat.turn_finished", payload: {} }),
    quickOwnsOutcome(null),
  ];
  // The talk key, with an answer waiting unseen: a new question, so that
  // answer and its dot are let go.
  win.webContents.emit("did-finish-load");
  say(win, "w3", "f3", true);
  win.hide();
  turns.w3 = { turn_id: "w3", status: "done", running: false, thread_id: "f3" };
  await tickPolls();
  out.dotBeforeTalk = last(overlay);
  out.talk = pressTalkKey();
  out.afterTalk = { chat: quickChat, overlay: last(overlay), loaded: win.webContents.loaded[win.webContents.loaded.length - 1] };
  // Only the newest QUICK_TURN_IDS_MAX turns are kept.
  for (let i = 0; i < QUICK_TURN_IDS_MAX + 5; i++) say(win, "n" + i, "g" + i, true);
  out.idsKept = quickTurnIds.length;
  out.oldestGone = !quickTurnIds.includes("w1");
  // And only the newest QUICK_TURN_IDS_MAX answers let go are kept.
  for (let i = 0; i < QUICK_TURN_IDS_MAX + 5; i++) {
    say(win, "L" + i, "h" + i, true);
    forgetQuickChat();
  }
  out.letGoKept = quickLetGo.length;
  out.letGoEnds = [quickLetGo.includes("L0"), quickLetGo.includes("L4"), quickLetGo.includes("L5"), quickLetGo[quickLetGo.length - 1]];
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_only_the_answer_window_names_its_turn_and_new_or_continue_let_the_answer_go(tmp_path):
    out = _run(_SENDERS.replace("__LIFTED__", _lifted()), tmp_path, "senders")
    assert out["otherTurn"] is False and out["offSiteTurn"] is False and out["otherNew"] is False
    # Ids that are not ids name nothing.
    assert out["badIds"] is True and out["chatAfterRefused"] is None
    assert out["dotBefore"] == ["D/assets/ready-dot.png", "Your quick answer is ready"]
    assert out["newQuestion"] is True
    assert out["afterNew"] == {"chat": None, "overlay": [None, ""], "visible": False, "boxOpened": 1}
    assert out["ownedBefore"] is True
    # The window steps aside, and no progress starts: the answer is the main
    # window's to show now.
    assert out["afterContinue"] == {"chat": None, "visible": False, "progress": [], "owned": False, "w1Owned": True}
    assert out["notOwned"] == [False, False, False, False]
    assert out["dotBeforeTalk"] == ["D/assets/ready-dot.png", "Your quick answer is ready"]
    assert out["talk"] == "open"
    assert out["afterTalk"] == {
        "chat": None,
        "overlay": [None, ""],
        "loaded": "http://localhost:8788/chat?new=1&compact=1&popout=1&listen=1",
    }
    assert out["idsKept"] == 20 and out["oldestGone"] is True
    # The let-go list is capped the same way: the 5 oldest of 25 are gone.
    assert out["letGoKept"] == 20
    assert out["letGoEnds"] == [False, False, True, "L24"]


# ---------------------------------------------------------------------------
# An answer you let go stays let go (review of 36-c, round 2). The window
# only HIDES on "Continue in the main window", on "New question" and when a
# fresh answer window takes its place, so a reply still being written goes on
# in its page, which then says its end. That word names a turn Quick Ask let
# go: it brings back no answer, no bar, no dot, no notice and no flash, and
# the key opens (or closes) the empty box, not the old answer. Every press of
# that kind is one order below, with the Notifications row ON (a wrong
# "unseen" would show a notice and a flash too).
# ---------------------------------------------------------------------------

_LET_GO = (
    _STUBS
    + """
(async () => {
  const out = {};
  FILES["HOME/config.toml"] = "quick_ask_notice = true\\n";
  const count = () => ({
    bars: progress.filter((p) => p === 2).length,
    dots: overlay.filter((o) => o[0] === "D/assets/ready-dot.png").length,
    trayDots: images.filter((p) => p === "D/assets/tray-ready.png").length,
    notices: notices.length,
    flashes: flashes.filter((f) => f === true).length,
  });
  const since = (b) => {
    const n = count();
    return {
      bars: n.bars - b.bars, dots: n.dots - b.dots, trayDots: n.trayDots - b.trayDots,
      notices: n.notices - b.notices, flashes: n.flashes - b.flashes,
    };
  };
  const ended = (id) => ({ turn_id: id, status: "done", running: false, thread_id: "m" });
  const asks = (id) => asked.filter((a) => a.endsWith("/" + id)).length;
  const owned = (id) => quickOwnsOutcome({ type: "chat.turn_finished", payload: { turn_id: id } });

  // 1. "Continue in the main window" mid-answer. The hidden page goes on: a
  //    running word, then the record ends and the page says its end.
  let win = ask();
  let b = count();
  say(win, "y1", "m1", true);
  let opened = boxOpened;
  quickAskToMain(ev(win), { thread: "m1" });
  out.continued = { chat: quickChat, visible: win.visible, owned: owned("y1") };
  say(win, "y1", "m1", true);
  turns.y1 = ended("y1");
  say(win, "y1", "m1", false);
  await flush();
  await tickPolls();
  out.continuedEnd = { ...since(b), chat: quickChat, owned: owned("y1"), asks: asks("y1"), polling: liveIntervals().length };
  // The key: the empty box, not the answer the main window has now.
  toggleSpotlight();
  out.continuedKey = { opened: boxOpened - opened, box: box.visible, answer: win.visible };
  box.visible = false;

  // 2. "New question" mid-answer: the box opens; the hidden page says its
  //    end; then the key, pressed in the open box, closes the box.
  win = ask();
  b = count();
  say(win, "y2", "m2", true);
  opened = boxOpened;
  quickAskNew(ev(win));
  out.newQuestion = { chat: quickChat, visible: win.visible, box: box.visible, opened: boxOpened - opened };
  turns.y2 = ended("y2");
  say(win, "y2", "m2", false);
  await flush();
  await tickPolls();
  out.newQuestionEnd = { ...since(b), chat: quickChat, owned: owned("y2"), asks: asks("y2"), polling: liveIntervals().length };
  box.isFocused = () => true;
  toggleSpotlight();
  out.newQuestionKey = { box: box.visible, answer: win.visible, opened: boxOpened - opened };
  box.isFocused = () => false;
  box.visible = false;

  // 3. A fresh answer window (the talk key; the box's Enter goes through the
  //    same openQuickAnswer) while an answer is written out of sight: the
  //    old page's last word lands before the new page has drawn.
  win = ask();
  say(win, "y3", "m3", true);
  win.hide();
  out.talk = pressTalkKey();
  b = count();
  turns.y3 = ended("y3");
  say(win, "y3", "m3", false);
  await flush();
  await tickPolls();
  out.freshEnd = { ...since(b), chat: quickChat, asks: asks("y3"), polling: liveIntervals().length };
  // The new page's own turn is remembered as any answer is.
  win.webContents.emit("did-finish-load");
  say(win, "y4", "m4", true);
  out.newTurn = quickChat ? quickChat.turn : null;
  console.log(JSON.stringify(out));
})();
"""
)


@requires_node
def test_an_answer_you_let_go_stays_let_go_when_its_hidden_page_says_its_end(tmp_path):
    out = _run(_LET_GO.replace("__LIFTED__", _lifted()), tmp_path, "let_go")
    nothing = {"bars": 0, "dots": 0, "trayDots": 0, "notices": 0, "flashes": 0}
    # 1. Continue: the main window has the chat; its end rings there, as any
    # chat's does (the tray's long-reply notice may say it), never here.
    assert out["continued"] == {"chat": None, "visible": False, "owned": False}
    assert out["continuedEnd"] == {**nothing, "chat": None, "owned": False, "asks": 0, "polling": 0}
    assert out["continuedKey"] == {"opened": 1, "box": True, "answer": False}
    # 2. New question: the answer put aside stays aside; the key closes the box.
    assert out["newQuestion"] == {"chat": None, "visible": False, "box": True, "opened": 1}
    assert out["newQuestionEnd"] == {**nothing, "chat": None, "owned": True, "asks": 0, "polling": 0}
    assert out["newQuestionKey"] == {"box": False, "answer": False, "opened": 1}
    # 3. A fresh answer window: the old page's last word brings nothing back.
    assert out["talk"] == "open"
    assert out["freshEnd"] == {**nothing, "chat": None, "asks": 0, "polling": 0}
    assert out["newTurn"] == "y4"


# ---------------------------------------------------------------------------
# The tray's long-reply notice leaves a Quick Ask turn to Quick Ask
# ---------------------------------------------------------------------------

_WATCHER = """
let mainWin = null;
const popouts = new Map();
let tick = null;
const setInterval = (fn) => { tick = fn; };
const ASK_WATCH_MS = 1;
let askSeen = {}, paneBlockedSeen = {}, runOutcomeState = { seen: {}, announced: {} };
let runOutcomeSince = "", runOutcomeWindowSeenAt = 0;
let quickTurnIds = ["q1"];
const planned = [];
const newest = [];
const ENTRIES = [
  { id: "e1", type: "chat.turn_finished", ts: "2026-12-11T10:00:00Z", payload: { turn_id: "q1", thread_id: "c1", outcome: "done" } },
  { id: "e2", type: "chat.turn_finished", ts: "2026-12-11T10:00:01Z", payload: { turn_id: "z9", thread_id: "c2", outcome: "done" } },
];
function daemonRequest(method, path) {
  if (path.startsWith("/chat/approvals")) return Promise.resolve({ approvals: [] });
  if (path.startsWith("/terminals")) return Promise.resolve({ panes: [] });
  return Promise.resolve({ entries: ENTRIES });
}
function planAskNotifications() { return { seen: {}, notify: [], waiting: 0 }; }
function planPaneNotifications() { return { seen: {}, notify: [] }; }
function planRunOutcomeNotifications(s, e) { planned.push(e.map((x) => x.id)); return { state: s, notify: [] }; }
function setAskWaitingTooltip() {}
function showAskNotification() {}
function runOutcomePath() { return "/audit"; }
function runOutcomeNewestTs(list) { newest.push(list.map((x) => x.id)); return "ts"; }
__LIFTED__
installAskWatcher();
(async () => {
  tick();
  await new Promise((r) => setTimeout(r, 20));
  process.stdout.write(JSON.stringify({ planned, newest, since: runOutcomeSince }) + "\\n");
})();
"""


@requires_node
def test_the_tray_s_long_reply_notice_leaves_a_quick_ask_turn_to_quick_ask(tmp_path):
    lifted = "\n".join(
        _lift(f"function {n}(")
        for n in ("popoutPaths", "livePopout", "speakingWindowOpen", "quickOwnsOutcome", "installAskWatcher")
    )
    out = _run(_WATCHER.replace("__LIFTED__", lifted), tmp_path, "watcher")
    # The Quick Ask turn's end is not planned as a tray notice; another chat's is.
    assert out["planned"] == [["e2"]]
    # Its event is still read past: the next read starts after BOTH.
    assert out["newest"] == [["e1", "e2"]]
    assert out["since"] == "ts"


# ---------------------------------------------------------------------------
# The wiring: the hotkey, the window, the IPC, the preload, the pictures
# ---------------------------------------------------------------------------


def test_the_hotkey_the_window_the_main_window_and_the_handlers_are_wired():
    src = _src()
    toggle = _lift("function toggleSpotlight(")
    # The hotkey: back to a window on screen first, then the remembered
    # answer, and only then the empty box.
    assert toggle.index("if (focusQuickAnswer()) return;") < toggle.index("if (reopenQuickAnswer()) return;")
    assert toggle.index("if (reopenQuickAnswer()) return;") < toggle.index("createSpotlightWindow()")
    assert "watchQuickAnswer(win);" in _lift("function createQuickAnswerWindow(")
    assert "watchMainForQuickSigns(mainWin);" in _lift("function createMainWindow(")
    assert "if (!resume) forgetQuickChat();" in _lift("function openQuickAnswer(")
    assert "forgetQuickChat({ release: true });" in _lift("function quickAskToMain(")
    assert 'ipcMain.handle("quick-ask:turn", (event, raw) => quickAskTurn(event, raw));' in src
    assert 'ipcMain.handle("quick-ask:new", (event) => quickAskNew(event));' in src
    # The notice never reads the chat: its words are the fixed ones only.
    notice = _lift("function quickNotice(").replace("new Notification({ title, body })", "")
    for word in ("thread", "title:", "c.turn", "fetch", "daemonRequest"):
        assert word not in notice, word
    # The record is asked only while an answer is written out of sight, or
    # while an end already seen waits for its record (no bar for that one).
    signs = _lift("function quickSigns(")
    assert "const writing = !!(c && c.running && !c.endSeen && !onScreen);" in signs
    assert "const asking = !!(c && c.running && (c.endSeen || !onScreen));" in signs
    assert "if (asking && !_quickPollTimer) {" in signs
    assert "setInterval(quickPollTick, QUICK_TURN_POLL_MS)" in signs


def test_the_preload_hands_over_only_a_turn_a_chat_and_a_flag():
    pre = _PRELOAD.read_text(encoding="utf-8").replace("\r\n", "\n")
    assert 'ipcRenderer.invoke("quick-ask:turn", {' in pre
    assert 'turn: state && typeof state.turn === "string" ? state.turn : "",' in pre
    assert 'thread: state && typeof state.thread === "string" ? state.thread : "",' in pre
    assert "running: !!(state && state.running === true)," in pre
    assert 'newQuestion: () => ipcRenderer.invoke("quick-ask:new"),' in pre


def test_the_two_pictures_are_small_square_pictures_with_see_through_corners():
    from PIL import Image

    for name in ("ready-dot.png", "tray-ready.png"):
        with Image.open(ROOT / "desktop" / "assets" / name) as im:
            assert im.size == (32, 32), name
            assert im.mode == "RGBA", name
            assert im.getpixel((0, 0))[3] == 0, name
    with Image.open(ROOT / "desktop" / "assets" / "ready-dot.png") as im:
        # The accent in its middle.
        assert im.getpixel((16, 16)) == (34, 211, 238, 255)
    with Image.open(ROOT / "desktop" / "assets" / "tray-ready.png") as im:
        assert im.getpixel((25, 25)) == (34, 211, 238, 255)


# ---------------------------------------------------------------------------
# The Notifications row: off by default, changed with an Undo, and read by
# the desktop exactly as Iron Jarvis writes it
# ---------------------------------------------------------------------------


def test_the_row_is_off_by_default_and_in_the_notifications_section():
    from iron_jarvis.core.config import Config
    from iron_jarvis.settings import schema

    assert Config.model_fields["quick_ask_notice"].default is False
    row = schema.get("quick_ask_notice")
    assert row.type == "bool" and row.group == "connections" and row.section == "Notifications"
    assert row.label == "Tell me when a quick answer is ready"
    assert row.tier == "allow"
    assert "once for each answer" in row.help and "no words from the chat" in row.help
    # The desktop reads the very key the settings write.
    assert _decl("QUICK_ASK_NOTICE_KEY") == 'const QUICK_ASK_NOTICE_KEY = "quick_ask_notice";'


@requires_node
def test_turned_on_from_settings_the_desktop_reads_it_on_and_undo_turns_it_off(tmp_path):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "root"))
    home = app.state.platform.config.home  # where config.toml lives (the shell's updateChannelHome)
    client = TestClient(app)
    script = (
        "const fs = require('fs'); const path = require('path');\n"
        + "\n".join(
            [_decl("QUICK_ASK_NOTICE_KEY"), _lift("function desktopSwitchSetting("), _lift("function readQuickAskNotice(")]
        )
        + "\nconsole.log(JSON.stringify({ v: readQuickAskNotice(process.argv[2], '') }));\n"
    )
    f = tmp_path / "read.js"
    f.write_text(script, encoding="utf-8")

    def desktop_reads() -> object:
        proc = subprocess.run(["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.strip().splitlines()[-1])["v"]

    # Never set: off.
    assert desktop_reads() is False
    res = client.put("/settings/values", json={"values": {"quick_ask_notice": True}})
    assert res.status_code == 200, res.text
    action = res.json().get("action_id")
    assert action
    assert desktop_reads() is True
    # Undo (the ledger's) turns it off again.
    undo = client.post(f"/undo/{action}")
    assert undo.status_code == 200, undo.text
    assert desktop_reads() is False
