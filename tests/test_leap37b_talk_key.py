"""Talk to it from any program: the talk key (next leaps 37-b, R4.9, D-37.2).

A press of the talk key in any program opens Quick Ask's answer window
LISTENING (`/chat?new=1&compact=1&popout=1&listen=1`); a pause or a second
press sends what was heard, and that one reply is read aloud. While the
microphone is open there is a sign outside the window too: the tray's picture
turns into the microphone badge with the tooltip "Iron Jarvis — Listening"
(the tray always exists; a main window closed to the tray does not), and the
main window's taskbar button, when there is one, wears the badge too; set
EXACTLY while the page says its microphone is open, and cleared when it
closes, and also when the window is hidden, navigates, crashes or is
destroyed, whatever the page said last.

The key is never registered by itself (D-37.2): it is the `talk_shortcut` setting,
read from config.toml by the desktop shell; not set (never answered, so the
page offers it once) and "off" hold no key, and a key another program holds
is never replaced by another one.

House idiom (``test_desktop_idle_v1333.py``, ``test_leap36a_answer_window.py``):
the shipped functions are LIFTED out of ``desktop/main.js`` and run under node
against stubs, never copied, so a change to main.js runs here changed.
"""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path

from fastapi.testclient import TestClient

from iron_jarvis.core.config import TALK_KEY_CHOICES, Config, is_secret_config_key
from iron_jarvis.daemon.app import create_app
from iron_jarvis.settings import schema
from tests.test_desktop_idle_v1333 import _decl, _lift, _run, _src, requires_node

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


def _talk_decls() -> list[str]:
    return [
        _decl("TALK_KEY_ACCELERATORS"),
        _decl("TALK_KEY_SETTING"),
        _decl("LISTENING_WORDS"),
        _decl("LISTENING_TRAY_TIP"),
        _decl("quickListenWanted"),
        _decl("quickListenActive"),
        _decl("quickMicOpen"),
        _decl("quickStopPending"),
        _decl("listeningSignOn"),
        _decl("trayTipBase"),
        _decl("_trayTipRaw"),
        _decl("trayImageBase"),
        _decl("_listeningBadge"),
        _decl("_talkChoiceSeen"),
        # 37-c (moved on purpose): a press says whether the key is held
        # (Hold to talk); tests/test_leap37c_hold_key.py runs that for real.
        _decl("quickHeld"),
    ]


def _voice_37c() -> list[str]:
    """37-c (moved on purpose): the global key presses through
    ``talkShortcutPressed`` (it hands the press to Hold to talk's hook while
    that is live), the shell's state carries Hold to talk and "Hey Jarvis",
    and the tray shows the microphone while "Hey Jarvis" listens. Nothing of
    37-c is on in these harnesses; tests/test_leap37c_*.py run it for real."""
    return [
        _decl("TALK_HOOK_GRACE_MS"),
        _decl("holdState"),
        _decl("WAKE_TRAY_LINE"),
        _decl("WAKE_LOW_BATTERY"),
        _decl("wakeState"),
        _lift("function talkShortcutPressed("),
        _lift("function wakePauseWhy("),
        _lift("function wakeSignOn("),
        _lift("function voiceSwitchState("),
    ]


# ---------------------------------------------------------------------------
# The key: never registered by itself, only the one the user picked
# ---------------------------------------------------------------------------

_KEYS = """
const fs = require("fs");
const path = require("path");
const HOME = process.argv[2];
const GLOBAL = path.join(HOME, "global-config.toml");
const registered = [];
const unregistered = [];
const handlers = {};
const taken = new Set();
const globalShortcut = {
  register(accel, fn) { if (taken.has(accel)) return false; registered.push(accel); handlers[accel] = fn; return true; },
  unregister(accel) { unregistered.push(accel); delete handlers[accel]; },
};
const logs = [];
function desktopLog(...a) { logs.push(a.join(" ")); }
let menus = 0;
function refreshMenus() { menus += 1; }
let pressed = 0;
function pressTalkKey() { pressed += 1; }
function updateChannelHome() { return HOME; }
function globalConfigFile() { return GLOBAL; }
function serviceState() { return {}; }
const HOTKEY = "CommandOrControl+Shift+J";
const SPOTLIGHT_HOTKEY = "CommandOrControl+Shift+Space";
const hotkeyState = { window: null, spotlight: null };
__LIFTED__
const write = (text) => fs.writeFileSync(path.join(HOME, "config.toml"), text);
const snap = () => ({ registered: registered.slice(), unregistered: unregistered.slice(), state: shellState(), talk: talkKeyState() });
const out = {};
out.read = [
  talkKeySetting('talk_shortcut = "ctrl+alt+space"\\n'),
  talkKeySetting("talk_shortcut = 'off'"),
  talkKeySetting('talk_shortcut = "CTRL+ALT+SPACE"  # picked in Settings'),
  talkKeySetting('"talk_shortcut" = "ctrl+alt+enter"'),
  talkKeySetting('talk_shortcut = "ctrl+alt+delete"'),
  talkKeySetting("talk_shortcut = true"),
  talkKeySetting('[voice]\\ntalk_shortcut = "ctrl+alt+space"'),
  talkKeySetting('talk_shortcut_other = "ctrl+alt+space"'),
  talkKeySetting(""),
  talkKeySetting(null),
];
// The layers: the state home's file first, then the global one.
fs.writeFileSync(GLOBAL, 'talk_shortcut = "ctrl+alt+enter"\\n');
write("other = 1\\n");
out.layerGlobal = readTalkKeySetting(HOME, GLOBAL);
write('talk_shortcut = "off"\\n');
out.layerHome = readTalkKeySetting(HOME, GLOBAL);
fs.unlinkSync(GLOBAL);
// Never answered: no key at all, and the page is told so (it offers it once).
write("other = 1\\n");
syncTalkKey();
out.unset = snap();
// Off: still no key.
write('talk_shortcut = "off"\\n');
syncTalkKey();
out.off = snap();
// Yes: exactly the key picked, once (a second read changes nothing).
write('talk_shortcut = "ctrl+alt+space"\\n');
syncTalkKey();
syncTalkKey();
out.on = snap();
out.menusAfterOn = menus;
handlers["CommandOrControl+Alt+Space"]();
out.pressed = pressed;
// Another key picked: the old one is let go first.
write('talk_shortcut = "ctrl+alt+enter"\\n');
syncTalkKey();
out.changed = snap();
// The key picked is held by another program: NOTHING else is taken in its place.
taken.add("CommandOrControl+Shift+Alt+Space");
write('talk_shortcut = "ctrl+shift+alt+space"\\n');
syncTalkKey();
out.taken = snap();
// Free later: tried again, the same key.
taken.clear();
syncTalkKey({ retry: true });
out.retried = snap();
// Back to not set (an Undo): let go, and nothing registered again.
write("");
syncTalkKey();
out.undone = snap();
console.log(JSON.stringify(out));
"""


def _keys_lifted() -> str:
    return "\n".join(
        _talk_decls()
        + _voice_37c()
        + [
            _lift("function talkLadder("),
            _lift("function talkKeySetting("),
            _lift("function readTalkKeySetting("),
            _lift("function accelLabel("),
            _lift("function registerLadder("),
            _lift("function applyTalkKey("),
            _lift("function talkKeyState("),
            _lift("function syncTalkKey("),
            _lift("function shellState("),
        ]
    )


def _run_keys(tmp_path: Path) -> dict:
    script = _KEYS.replace("__LIFTED__", _keys_lifted())
    f = tmp_path / "keys.js"
    f.write_text(script, encoding="utf-8")
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    proc = subprocess.run(
        ["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@requires_node
def test_the_talk_key_is_never_registered_by_itself_and_only_the_key_picked(tmp_path):
    out = _run_keys(tmp_path)
    assert out["read"] == [
        "ctrl+alt+space",
        "off",
        "ctrl+alt+space",
        "ctrl+alt+enter",
        None,  # not a key that is offered
        None,  # not a key at all
        None,  # inside a table, not the setting
        None,  # another setting
        None,
        None,
    ]
    assert out["layerGlobal"] == "ctrl+alt+enter" and out["layerHome"] == "off"
    # Never answered: no key held, and the page is told it was never answered.
    assert out["unset"]["registered"] == []
    assert out["unset"]["state"]["hotkeys"]["talk"] is None
    assert out["unset"]["state"]["talkKey"] == {"choice": None, "taken": False}
    # Off: still none.
    assert out["off"]["registered"] == []
    assert out["off"]["state"]["talkKey"] == {"choice": "off", "taken": False}
    # Yes: exactly that key, once, named as the user presses it.
    assert out["on"]["registered"] == ["CommandOrControl+Alt+Space"]
    assert out["on"]["state"]["hotkeys"]["talk"] == "Ctrl+Alt+Space"
    assert out["on"]["state"]["preferred"]["talk"] == "Ctrl+Alt+Space"
    assert out["on"]["talk"] == {"choice": "ctrl+alt+space", "key": "Ctrl+Alt+Space", "wanted": "Ctrl+Alt+Space", "taken": False}
    assert out["menusAfterOn"] >= 1  # the tray's item names the key
    assert out["pressed"] == 1  # the key presses talk
    # Another key: the old one let go first.
    assert out["changed"]["unregistered"] == ["CommandOrControl+Alt+Space"]
    assert out["changed"]["registered"][-1] == "CommandOrControl+Alt+Enter"
    # Taken by another program: the key it held is let go, nothing else is taken.
    assert out["taken"]["registered"] == out["changed"]["registered"]
    assert out["taken"]["unregistered"] == ["CommandOrControl+Alt+Space", "CommandOrControl+Alt+Enter"]
    assert out["taken"]["state"]["hotkeys"]["talk"] is None
    assert out["taken"]["state"]["talkKey"] == {"choice": "ctrl+shift+alt+space", "taken": True}
    assert out["taken"]["state"]["preferred"]["talk"] == "Ctrl+Shift+Alt+Space"
    # Free later: the same key, no other.
    assert out["retried"]["registered"][-1] == "CommandOrControl+Shift+Alt+Space"
    assert out["retried"]["talk"]["taken"] is False
    # Not set again (an Undo): let go, nothing new.
    assert out["undone"]["unregistered"][-1] == "CommandOrControl+Shift+Alt+Space"
    assert out["undone"]["registered"] == out["retried"]["registered"]
    assert out["undone"]["state"]["talkKey"] == {"choice": None, "taken": False}


# ---------------------------------------------------------------------------
# Armed at start-up: the 15-second read, and a taken key tried again later
# ---------------------------------------------------------------------------

_INSTALL = """
const fs = require("fs");
const path = require("path");
const HOME = process.argv[2];
const registered = [];
const handlers = {};
const taken = new Set();
const globalShortcut = {
  register(accel, fn) { if (taken.has(accel)) return false; registered.push(accel); handlers[accel] = fn; return true; },
  unregister(accel) { delete handlers[accel]; },
};
function desktopLog() {}
function refreshMenus() {}
function pressTalkKey() {}
function updateChannelHome() { return HOME; }
function globalConfigFile() { return path.join(HOME, "no-global.toml"); }
const hotkeyState = { window: null, spotlight: null };
const intervals = [];
function setInterval(fn, ms) { const t = { fn, ms, unrefd: false, unref() { this.unrefd = true; } }; intervals.push(t); return t; }
const appHandlers = {};
const app = { on(ev, fn) { (appHandlers[ev] = appHandlers[ev] || []).push(fn); } };
__LIFTED__
const write = (text) => fs.writeFileSync(path.join(HOME, "config.toml"), text);
const focus = () => { for (const fn of appHandlers["browser-window-focus"] || []) fn(); };
const out = {};
// Picked, but another program holds the key when the app starts.
write('talk_shortcut = "ctrl+alt+space"\\n');
taken.add("CommandOrControl+Alt+Space");
installTalkKey();
installTalkKey(); // armed once, however often it is called
out.start = { registered: registered.slice(), talk: talkKeyState() };
out.intervals = intervals.map((t) => ({ ms: t.ms, unref: t.unrefd }));
out.focusHooks = (appHandlers["browser-window-focus"] || []).length;
const poll = intervals.find((t) => t.ms === DESKTOP_SWITCHES_POLL_MS);
const again = intervals.find((t) => t.ms === HOTKEY_RETRY_MS);
// The other program lets it go: the 15-second read alone sees no change ...
taken.clear();
poll.fn();
out.afterPoll = registered.slice();
// ... the retry takes it.
again.fn();
out.afterRetry = { registered: registered.slice(), talk: talkKeyState() };
// Held: neither retry takes anything more.
const held = registered.length;
again.fn();
focus();
out.heldNoMore = registered.length - held;
// Another key picked, held by another program: read by the poll ...
taken.add("CommandOrControl+Alt+Enter");
write('talk_shortcut = "ctrl+alt+enter"\\n');
poll.fn();
out.takenAgain = { registered: registered.slice(), talk: talkKeyState() };
// ... and taken when a window of the app gets the focus after it is free.
taken.clear();
focus();
out.afterFocus = { registered: registered.slice(), talk: talkKeyState() };
// Off, read by the poll: let go.
write('talk_shortcut = "off"\\n');
poll.fn();
out.off = talkKeyState();
console.log(JSON.stringify(out));
"""


@requires_node
def test_installed_once_a_taken_key_is_tried_again_by_the_retry_and_on_focus(tmp_path):
    lifted = "\n".join(
        _talk_decls()
        + _voice_37c()
        + [_decl("_talkKeyTimer"), _decl("DESKTOP_SWITCHES_POLL_MS"), _decl("HOTKEY_RETRY_MS")]
        + [
            _lift("function talkLadder("),
            _lift("function talkKeySetting("),
            _lift("function readTalkKeySetting("),
            _lift("function accelLabel("),
            _lift("function registerLadder("),
            _lift("function applyTalkKey("),
            _lift("function talkKeyState("),
            _lift("function syncTalkKey("),
            _lift("function installTalkKey("),
        ]
    )
    script = _INSTALL.replace("__LIFTED__", lifted)
    f = tmp_path / "install.js"
    f.write_text(script, encoding="utf-8")
    import subprocess

    home = tmp_path / "home"
    home.mkdir()
    proc = subprocess.run(
        ["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    # Read at once: the key picked is held by another program, so none is.
    assert out["start"]["registered"] == []
    assert out["start"]["talk"]["taken"] is True and out["start"]["talk"]["key"] is None
    # Armed once: the 15-second read and the retry, neither keeping the app up.
    assert out["intervals"] == [{"ms": 15000, "unref": True}, {"ms": 30 * 60 * 1000, "unref": True}]
    assert out["focusHooks"] == 1
    # Freed: the 15-second read alone does not take it (nothing changed) ...
    assert out["afterPoll"] == []
    # ... the retry does, the same key and no other.
    assert out["afterRetry"]["registered"] == ["CommandOrControl+Alt+Space"]
    assert out["afterRetry"]["talk"] == {
        "choice": "ctrl+alt+space", "key": "Ctrl+Alt+Space", "wanted": "Ctrl+Alt+Space", "taken": False,
    }
    assert out["heldNoMore"] == 0
    # Another pick, taken: the poll reads it and nothing else is held ...
    assert out["takenAgain"]["registered"] == ["CommandOrControl+Alt+Space"]
    assert out["takenAgain"]["talk"]["taken"] is True and out["takenAgain"]["talk"]["key"] is None
    # ... and the window's focus takes it once it is free.
    assert out["afterFocus"]["registered"][-1] == "CommandOrControl+Alt+Enter"
    assert out["afterFocus"]["talk"]["taken"] is False
    assert out["off"] == {"choice": "off", "key": None, "wanted": None, "taken": False}


# ---------------------------------------------------------------------------
# A press: one opens listening, a second sends; the sign exactly while the
# microphone is open, and gone on hide, navigate, crash and destroy
# ---------------------------------------------------------------------------

_PRESS = """
const built = [];
let mainLoaded = [];
const overlay = [];
let mainWin = {
  isDestroyed() { return false; },
  loadURL(u) { mainLoaded.push(u); },
  setOverlayIcon(img, words) { overlay.push(img ? [img.p, words] : [null, words]); },
};
const tips = [];
const images = [];
let tray = { setToolTip(t) { tips.push(t); }, setImage(img) { images.push(img.p); } };
const nativeImage = {
  createFromPath(p) { return { p, isEmpty() { return false; } }; },
  createEmpty() { return { p: "", isEmpty() { return true; } }; },
};
function openDashboardPath() { return true; }
function openExternalIfSafe() { return true; }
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
function desktopLog() {}
// 36-c (moved on purpose): a fresh answer window lets the remembered quick
// answer go, and the window's moments feed it; nothing is remembered here.
// tests/test_leap36c_quick_finishes_unseen.py runs both for real.
function forgetQuickChat() {}
function watchQuickAnswer() {}
let spotlightWin = null;
const screen = {
  getDisplayMatching() { return { workArea: { x: 0, y: 0, width: 1920, height: 1040 } }; },
  getPrimaryDisplay() { return { workArea: { x: 0, y: 0, width: 1920, height: 1040 } }; },
};
const timers = [];
function setTimeout(fn, ms) { const t = { fn, ms, live: true, unref() {} }; timers.push(t); return t; }
function clearTimeout(t) { if (t) t.live = false; }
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
__LIFTED__
// As createTray does: the tray's own picture is kept, then its words.
trayImageBase = { p: "TRAY", isEmpty() { return false; } };
keepTrayTip(tray);
tray.setToolTip("Iron Jarvis — running");
const ev = (win) => ({ senderFrame: { url: "http://localhost:8788/chat" }, sender: win.webContents });
const page = (win, active, mic) => quickAskListening(ev(win), { active, mic });
const sign = () => ({
  overlay: overlay.length ? overlay[overlay.length - 1] : "none",
  tip: tips[tips.length - 1],
  img: images.length ? images[images.length - 1] : "none",
});
const out = {};
// 1. The first press, with no window: the answer window opens listening.
out.first = pressTalkKey();
const win = built[0];
out.loaded = win.webContents.loaded.slice();
out.signBeforeMic = sign();
win.webContents.emit("did-finish-load");
out.visible = win.visible;
win.webContents.emit("did-navigate", {}, out.loaded[0]);
// The page is listening but its microphone is not open yet: no sign.
page(win, true, false);
out.signStarting = sign();
// The microphone opens: the sign, an icon with its words, and the tray says so.
page(win, true, true);
out.signOpen = sign();
// Meanwhile the tray's own words change (an update): kept for later.
tray.setToolTip("Iron Jarvis — update installs when the work finishes");
out.tipWhileOpen = tips[tips.length - 1];
// 2. The second press: the page is told to send what it heard.
out.second = pressTalkKey();
out.sentAfterSecond = win.webContents.sent.slice();
// The page sends and closes its microphone: the sign goes at once.
page(win, false, false);
out.signAfterSend = sign();
// 3. A press while the window is on screen and not listening: listen again.
out.third = pressTalkKey();
out.sentAfterThird = win.webContents.sent.slice();
out.loadsAfterThird = win.webContents.loaded.length;
page(win, true, true);
out.signThird = sign();
// 4. Esc hides the window: its page is told to close the microphone, and the
// sign goes whatever the page said last.
win.hide();
out.sentAfterHide = win.webContents.sent.slice();
out.signAfterHide = sign();
// 5. A report from another window (the main one) never sets the sign.
const other = { senderFrame: { url: "http://localhost:8788/chat" }, sender: { id: "main" } };
out.otherRefused = quickAskListening(other, { active: true, mic: true });
const offSite = { senderFrame: { url: "https://evil.example.com/" }, sender: win.webContents };
out.offSiteRefused = quickAskListening(offSite, { active: true, mic: true });
out.signAfterRefused = sign();
// 6. A press while hidden: the same window, listening again. A second press
// before its page said anything: the stop is said again once it does.
out.fourth = pressTalkKey();
out.loadsAfterFourth = win.webContents.loaded.slice(1);
out.fifth = pressTalkKey();
const sentBefore = win.webContents.sent.length;
page(win, true, true);
out.stopSaidAgain = win.webContents.sent.slice(sentBefore);
page(win, false, false);
out.signAfterLateStop = sign();
// 7. The page crashes with the microphone open: the sign goes.
pressTalkKey();
page(win, true, true);
out.signBeforeCrash = sign();
win.webContents.emit("render-process-gone", {}, { reason: "crashed" });
out.signAfterCrash = sign();
// 8. Another Quick Ask loads a page that is not listening: the sign goes, and
// the next press opens listening again (it is not taken for a second press).
pressTalkKey();
page(win, true, true);
win.webContents.emit("did-navigate", {}, "http://localhost:8788/chat?new=1&quick=1&compact=1&popout=1");
out.signAfterNavigate = sign();
win.visible = true;
out.afterNavigatePress = pressTalkKey();
// 9. Destroyed with the microphone open: the sign goes.
page(win, true, true);
out.signBeforeDestroy = sign();
win.destroy();
out.signAfterDestroy = sign();
out.liveAfterDestroy = liveQuickAnswer();
// 10. Closed to the tray, the most common state: the main window is
// destroyed (hideToTray), so there is no taskbar button to badge. The tray is
// the sign: its picture turns into the microphone, with its words.
mainWin = null;
const overlaysBefore = overlay.length;
out.tenth = pressTalkKey();
const win2 = built[built.length - 1];
win2.webContents.emit("did-finish-load");
page(win2, true, true);
out.trayOnlyOpen = sign();
out.trayOnlyOverlays = overlay.length - overlaysBefore;
// The main window opened from the tray mid-listen: its button wears the badge.
const main2Overlay = [];
const main2 = {
  h: {},
  isDestroyed() { return false; },
  on(e, fn) { this.h[e] = fn; },
  setOverlayIcon(img, words) { main2Overlay.push(img ? [img.p, words] : [null, words]); },
};
watchMainForListening(main2);
mainWin = main2;
main2.h.show();
out.main2OnShow = main2Overlay.slice();
// The microphone closes: the tray's own picture and words come back, and the
// new main window's badge goes.
page(win2, false, false);
out.trayOnlyClosed = sign();
out.main2AfterClose = main2Overlay.slice();
// Shown again with the microphone closed: nothing is put on it.
main2.h.show();
out.main2ShownQuiet = main2Overlay.length;
// 11. A press on the window on screen whose microphone cannot open: the page
// says {active: false, mic: false} at once (it never said it listened), and
// the next press listens again; it is not taken for the second press.
out.failPress = pressTalkKey();
page(win2, false, false);
out.afterFailPress = pressTalkKey();
out.sentAfterFail = win2.webContents.sent.slice(-2);
console.log(JSON.stringify(out));
"""


def _press_lifted() -> str:
    return "\n".join(
        [
            _decl("SPOTLIGHT_IDLE_DESTROY_MS"),
            _decl("QUICK_ASK_TTL_MS"),
            _decl("pendingQuickAsk"),
            _decl("QUICK_ANSWER_WIDTH"),
            _decl("QUICK_ANSWER_HEIGHT"),
            _decl("QUICK_ANSWER_ROUTE"),
            _decl("QUICK_THREAD_RX"),
            _decl("quickAnswerWin"),
            _decl("_quickAnswerDestroyTimer"),
        ]
        + _talk_decls()
        + _voice_37c()
        + [
            _lift("function quickAskUrl("),
            _lift("function quickAnswerUrl("),
            _lift("function quickAnswerBounds("),
            _lift("function quickAnswerMainPath("),
            _lift("function quickAnswerWorkArea("),
            _lift("function dashboardPathOf("),
            _lift("function isQuickAnswerPage("),
            _lift("function liveQuickAnswer("),
            _lift("function isFromQuickAnswer("),
            _lift("function cancelQuickAnswerDestroy("),
            _lift("function scheduleQuickAnswerDestroy("),
            _lift("function showQuickAnswerWhenDrawn("),
            _lift("function createQuickAnswerWindow("),
            _lift("function openQuickAnswer("),
            _lift("function quickListenUrl("),
            _lift("function sendToQuickAnswer("),
            _lift("function pressTalkKey("),
            _lift("function listeningBadge("),
            # 36-c (moved on purpose): the tray and the button say what they
            # show without the microphone through these (no dot here).
            _decl("QUICK_READY_WORDS"),
            _decl("quickDotOn"),
            _decl("_quickReadyDot"),
            _decl("_quickTrayReady"),
            _lift("function quickReadyDot("),
            _lift("function quickTrayReady("),
            _lift("function trayWordsNow("),
            _lift("function trayPictureNow("),
            _lift("function listeningOverlay("),
            _lift("function setListeningSign("),
            _lift("function watchMainForListening("),
            _lift("function keepTrayTip("),
            _lift("function quickAskListening("),
            _lift("function endQuickListening("),
            _lift("function quickListenNavigated("),
            _lift("function watchQuickListening("),
        ]
    )


@requires_node
def test_one_press_opens_listening_a_second_sends_and_the_sign_is_on_exactly_while_the_mic_is(tmp_path):
    out = _run(_PRESS.replace("__LIFTED__", _press_lifted()), tmp_path, "press")
    badge = "D/assets/listening-badge.png"
    running = "Iron Jarvis — running"
    listening = "Iron Jarvis — Listening"
    update = "Iron Jarvis — update installs when the work finishes"
    # 1. One press: the answer window, on a new chat, compact, listening;
    # never `quick=1` (a press carries no words) and never the main window.
    assert out["first"] == "open"
    assert out["loaded"] == ["http://localhost:8788/chat?new=1&compact=1&popout=1&listen=1"]
    assert out["visible"] is True
    # No sign before the microphone is open, even while the page starts; a
    # report that leaves the sign off draws nothing (36-c's sign is its own).
    assert out["signBeforeMic"] == {"overlay": "none", "tip": running, "img": "none"}
    assert out["signStarting"] == {"overlay": "none", "tip": running, "img": "none"}
    # The microphone opens: the tray's picture turns into the microphone badge
    # with its words, and the main window's button wears the badge too.
    assert out["signOpen"] == {"overlay": [badge, "Listening"], "tip": listening, "img": badge}
    assert out["tipWhileOpen"] == listening
    # 2. The second press sends what was heard.
    assert out["second"] == "send"
    assert out["sentAfterSecond"] == ["quick-ask:stop-listening"]
    # The microphone closed: the sign goes, the tray's own picture and its
    # NEWEST words return.
    assert out["signAfterSend"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    # 3. On screen and not listening: the same window listens again, no reload.
    assert out["third"] == "listen"
    assert out["sentAfterThird"] == ["quick-ask:stop-listening", "quick-ask:listen"]
    assert out["loadsAfterThird"] == 1
    assert out["signThird"] == {"overlay": [badge, "Listening"], "tip": listening, "img": badge}
    # 4. Hidden (Esc, its close button): the page closes its microphone, and the
    # sign is gone at once, whatever the page said last.
    assert out["sentAfterHide"][-1] == "quick-ask:mic-off"
    assert out["signAfterHide"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    # 5. Only the answer window's own dashboard frame moves the sign.
    assert out["otherRefused"] is False and out["offSiteRefused"] is False
    assert out["signAfterRefused"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    # 6. Hidden, a press opens the same window listening again; a second press
    # before the page said anything is said again once the page listens.
    assert out["fourth"] == "open"
    assert out["loadsAfterFourth"] == ["http://localhost:8788/chat?new=1&compact=1&popout=1&listen=1"]
    assert out["fifth"] == "send"
    assert out["stopSaidAgain"] == ["quick-ask:stop-listening"]
    assert out["signAfterLateStop"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    # 7. A crash with the microphone open: the sign goes.
    assert out["signBeforeCrash"]["overlay"] == [badge, "Listening"]
    assert out["signBeforeCrash"]["img"] == badge
    assert out["signAfterCrash"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    # 8. Another page loaded in the window: the sign goes and the next press
    # listens (it is not taken for a second press).
    assert out["signAfterNavigate"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    assert out["afterNavigatePress"] == "listen"
    # 9. Destroyed with the microphone open: the sign goes.
    assert out["signBeforeDestroy"]["overlay"] == [badge, "Listening"]
    assert out["signAfterDestroy"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    assert out["liveAfterDestroy"] is None
    # 10. Closed to the tray (no main window, so no taskbar button): the press
    # still opens listening and the TRAY says so, picture and words; nothing
    # is drawn on a window that is gone.
    assert out["tenth"] == "open"
    assert out["trayOnlyOpen"] == {"overlay": [None, ""], "tip": listening, "img": badge}
    assert out["trayOnlyOverlays"] == 0
    # A main window opened mid-listen wears the badge as it shows ...
    assert out["main2OnShow"] == [[badge, "Listening"]]
    # ... and loses it, with the tray's, when the microphone closes.
    assert out["trayOnlyClosed"] == {"overlay": [None, ""], "tip": update, "img": "TRAY"}
    assert out["main2AfterClose"] == [[badge, "Listening"], [None, ""]]
    assert out["main2ShownQuiet"] == 2
    # 11. A press whose microphone could not open is answered by the page's
    # report, so the next press listens again (not swallowed as a "send").
    assert out["failPress"] == "listen"
    assert out["afterFailPress"] == "listen"
    assert out["sentAfterFail"] == ["quick-ask:listen", "quick-ask:listen"]


# ---------------------------------------------------------------------------
# The tray's item: a click is a press, and it names the key only while held
# ---------------------------------------------------------------------------

_TRAY = """
let pendingUpdateInfo = null;
function keepAwakeHeld() { return false; }
const KEEP_AWAKE_TRAY_WORDS = "";
const _services = {};
let keepRunningPref = true;
let hwAccelDisabled = false;
const IS_PACKAGED = false;
function getStartAtLogin() { return false; }
const Menu = { buildFromTemplate: (t) => t };
let presses = 0;
function pressTalkKey() { presses += 1; }
function showMainWindow() {}
function toggleSpotlight() {}
function reloadUI() {}
function openLogsFolder() {}
const hotkeyState = { window: "CommandOrControl+Shift+J", spotlight: "CommandOrControl+Shift+Space", talk: null, talkTaken: false };
__LIFTED__
const item = () => buildTrayContextMenu().find((i) => String(i.label || "").startsWith("Talk to Iron Jarvis"));
const out = {};
out.off = item().label;
hotkeyState.talk = "CommandOrControl+Alt+Space";
out.on = item().label;
hotkeyState.talk = null;
hotkeyState.talkTaken = true;
out.taken = item().label;
item().click();
out.presses = presses;
console.log(JSON.stringify(out));
"""


@requires_node
def test_the_tray_item_is_a_press_and_names_the_key_only_while_it_is_held(tmp_path):
    lifted = "\n".join([_lift("function accelLabel("), _lift("function buildTrayContextMenu(")])
    out = _run(_TRAY.replace("__LIFTED__", lifted), tmp_path, "tray")
    assert out["off"] == "Talk to Iron Jarvis"
    assert out["on"] == "Talk to Iron Jarvis  (Ctrl+Alt+Space)"
    assert out["taken"] == "Talk to Iron Jarvis — talk key taken by another app"
    assert out["presses"] == 1


# ---------------------------------------------------------------------------
# The wiring: IPC, start-up, the preload, the badge, the tray's words
# ---------------------------------------------------------------------------


def test_the_handlers_the_preload_and_the_start_up_are_wired():
    src = _src()
    at = src.index('ipcMain.handle("quick-ask:listening"')
    assert "quickAskListening(event, raw)" in src[at : at + 120]
    at = src.index('ipcMain.handle("talk-key:refresh"')
    block = src[at : at + 200]
    assert "isTrustedDashboardSender(event)" in block and "syncTalkKey({ retry: true })" in block
    # Armed once at start-up, after the desktop's own switches.
    assert src.count("installTalkKey();") == 1
    assert src.index("installDesktopSwitches(); //") < src.index("installTalkKey();")
    # The answer window's ends are watched, and the tray keeps its own words.
    assert "watchQuickListening(win);" in _lift("function createQuickAnswerWindow(")
    tray = _lift("function createTray(")
    assert tray.index("keepTrayTip(tray);") < tray.index('tray.setToolTip("Iron Jarvis — running")')
    # The tray's own picture is kept to come back after the microphone badge,
    # and it IS the picture the tray is made with.
    assert "trayImageBase = image.isEmpty() ? nativeImage.createEmpty() : image;" in tray
    assert "tray = new Tray(trayImageBase);" in tray
    # A main window made while listening wears the badge as it shows.
    main = _lift("function createMainWindow(")
    assert "watchMainForListening(mainWin);" in main
    pre = _read("desktop/preload.js")
    at = pre.index("quickAsk: {")
    block = pre[at : pre.index("\n  },", at)]
    assert 'ipcRenderer.invoke("quick-ask:listening", {' in block
    assert 'onListen: (cb) => quickHear("quick-ask:listen", cb),' in block
    assert 'onStopListening: (cb) => quickHear("quick-ask:stop-listening", cb),' in block
    assert 'onMicOff: (cb) => quickHear("quick-ask:mic-off", cb),' in block
    assert 'refresh: () => ipcRenderer.invoke("talk-key:refresh"),' in pre


def test_the_badge_is_a_real_picture_the_build_carries():
    png = ROOT / "desktop" / "assets" / "listening-badge.png"
    data = png.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = struct.unpack(">II", data[16:24])
    assert (width, height) == (32, 32)
    assert data[25] == 6  # RGBA: the badge sits on any taskbar colour
    pkg = json.loads(_read("desktop/package.json"))
    assert "assets/**" in pkg["build"]["files"]


# ---------------------------------------------------------------------------
# The setting: one row, offered once, Undo, and the shell reads what it wrote
# ---------------------------------------------------------------------------


def _accelerator_keys() -> list[str]:
    decl = _decl("TALK_KEY_ACCELERATORS")
    return re.findall(r'"([a-z+]+)": "CommandOrControl\+', decl)


def test_the_choices_are_one_list_in_the_schema_the_config_and_the_shell(tmp_path):
    d = schema.get("talk_shortcut")
    # The setting's name holds no "key": a name that does is taken for a
    # secret, which is never journaled, so it would have no Undo.
    assert not is_secret_config_key(d.key)
    assert d.type == "enum" and d.unset_ok and d.section == "Desktop app" and d.group == "system"
    assert tuple(v for v, _ in d.options) == TALK_KEY_CHOICES
    assert TALK_KEY_CHOICES[0] == "off"
    assert _accelerator_keys() == list(TALK_KEY_CHOICES[1:])
    # Suggested is named as such, and is the first key (D-37.2).
    assert dict(d.options)["ctrl+alt+space"] == "Ctrl+Alt+Space (suggested)"
    # Turning a key on from chat asks every time (it takes a key from every
    # other program); off applies at once.
    for key in TALK_KEY_CHOICES[1:]:
        assert d.tier_for(key) == "ask-floor", key
    assert d.tier_for("off") == "allow"
    # Never answered by default; a hand edit never names a key nobody picked.
    def cfg(**kw):
        return Config(home=tmp_path, project_root=tmp_path, **kw)

    assert cfg().talk_shortcut is None
    assert cfg(talk_shortcut="CTRL+ALT+SPACE").talk_shortcut == "ctrl+alt+space"
    assert cfg(talk_shortcut="ctrl+alt+delete").talk_shortcut is None
    assert cfg(talk_shortcut=True).talk_shortcut is None


def _sign_sentences() -> dict[str, str]:
    """Every user-facing text that says where the listening sign shows: the
    Settings row's help (drawn under the row, and what chat reads when it
    describes the row), the Handbook section and the word list's row."""
    hb = _read("docs/HANDBOOK.md")
    at = hb.index("\n## Talk to Iron Jarvis from any program with the talk key")
    section = hb[at + 1 : hb.index("\n## ", at + 1)]
    vocab = next(line for line in _read("VOCABULARY.md").splitlines() if "| **talk key**;" in line)
    return {"settings row": schema.get("talk_shortcut").help, "Handbook": section, "word list": vocab}


def test_every_sentence_that_says_where_the_sign_shows_names_the_tray():
    # The tray is the sign that always exists: a main window closed to the
    # tray is destroyed and the answer window has no taskbar button (step 10
    # of the press test). So each text says the tray turns into a microphone,
    # and a taskbar is named only as the MAIN WINDOW's, in the same sentence.
    for where, text in _sign_sentences().items():
        flat = " ".join(text.split())
        assert re.search(r"tray[^.]*?turns into a (red )?microphone", flat), where
        assert "Listening" in flat, where
        for sentence in re.split(r"(?<=[.!?])\s+", flat):
            if "taskbar" in sentence.lower():
                assert "main window" in sentence, (where, sentence)


@requires_node
def test_a_key_saved_in_settings_is_the_key_the_shell_reads_and_undo_lets_it_go(tmp_path):
    app = create_app(str(tmp_path / "root"))
    home = app.state.platform.config.home  # where config.toml lives (the shell's updateChannelHome)
    client = TestClient(app)
    res = client.put("/settings/values", json={"values": {"talk_shortcut": "ctrl+alt+space"}})
    assert res.status_code == 200, res.text
    action = res.json().get("action_id")
    assert action
    script = (
        "const fs = require('fs'); const path = require('path');\n"
        + "\n".join([_decl("TALK_KEY_ACCELERATORS"), _decl("TALK_KEY_SETTING")])
        + "\n"
        + _lift("function talkLadder(")
        + _lift("function talkKeySetting(")
        + _lift("function readTalkKeySetting(")
        + "\nconsole.log(JSON.stringify({ v: readTalkKeySetting(process.argv[2], '') }));\n"
    )
    f = tmp_path / "read.js"
    f.write_text(script, encoding="utf-8")
    import subprocess

    def shell_reads() -> object:
        proc = subprocess.run(
            ["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60
        )
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.strip().splitlines()[-1])["v"]

    assert shell_reads() == "ctrl+alt+space"
    # Undo (the ledger's) puts it back to never answered: the shell holds nothing.
    undo = client.post(f"/undo/{action}")
    assert undo.status_code == 200, undo.text
    assert shell_reads() is None
