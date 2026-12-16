"""Hold to talk (next leaps 37-c, R5.30): down opens, up sends.

Hold the talk key in any program, talk while it is down, let go to send what
was heard. Electron's global keys report a press and never a release, so key
UP needs a low-level keyboard hook (``uiohook-napi``). The master plan's calm
note: THE KEYBOARD HOOK LOADS ONLY WHILE HOLD TO TALK IS ON, WHICH STARTS OFF.
The hook hears every key the system hears; the shell acts on the talk key's
own key and returns at once for any other (nothing read past its number,
kept, counted or logged). A tap still works as the press-twice key, and if
the hook cannot load, the press-twice key keeps working and Settings and the
doctor say why.

House idiom (``test_leap37b_talk_key.py``): the shipped functions are LIFTED
out of ``desktop/main.js`` and run under node against stand-ins, never copied.
"""

from __future__ import annotations

import importlib
import json
import os
import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from iron_jarvis.core.config import Config, is_secret_config_key
from iron_jarvis.daemon.app import create_app
from iron_jarvis.settings import schema
from tests.test_desktop_idle_v1333 import _decl, _lift, _run, _src, requires_node
from tests.test_leap37b_talk_key import _PRESS, _press_lifted

ROOT = Path(__file__).resolve().parents[1]
# ``from iron_jarvis.onboarding import doctor`` hands back the doctor
# FUNCTION (the package re-exports it), not the module.
doctor = importlib.import_module("iron_jarvis.onboarding.doctor")


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


def _hold_decls() -> list[str]:
    return [
        _decl("TALK_HOLD_SETTING"),
        _decl("WAKE_WORD_SETTING"),
        _decl("EMERGENCY_STOP_SETTING"),
        _decl("TALK_HOLD_KEYCODES"),
        _decl("TALK_HOLD_MIN_MS"),
        _decl("TALK_HOOK_GRACE_MS"),
        _decl("holdState"),
        _decl("_keyHook"),
        _decl("_keyHookHandlers"),
        _decl("_holdReported"),
        _decl("KEY_HOOK_UNSUPPORTED_DETAIL"),
        _decl("KEY_HOOK_NO_DISPLAY_DETAIL"),
    ]


def _hold_funcs() -> list[str]:
    return [
        _lift("function talkHoldCodes("),
        _lift("function talkHoldMatch("),
        _lift("function onTalkHookEvent("),
        _lift("function releaseTalkKey("),
        _lift("function holdTapped("),
        _lift("function talkShortcutPressed("),
        _lift("function quickAskHeld("),
        _lift("function loadKeyHook("),
        _lift("function holdFailed("),
        _lift("function startKeyHook("),
        _lift("function stopKeyHook("),
        _lift("function writeHoldReport("),
        _lift("function keyHookUnsupported("),
        _lift("function applyTalkHold("),
    ]


# ---------------------------------------------------------------------------
# The hook loads only while Hold to talk is on (and a talk key is picked)
# ---------------------------------------------------------------------------

_LOAD = """
// A system whose hook hears keys, whatever desktop runs these tests (on
// Linux: an X display, and no Wayland session).
delete process.env.XDG_SESSION_TYPE;
delete process.env.WAYLAND_DISPLAY;
process.env.DISPLAY = ":0";
const fs = require("fs");
const path = require("path");
const HOME = process.argv[2];
const requested = [];
let failLoad = false;
const hook = {
  listeners: { keydown: [], keyup: [] }, starts: 0, stops: 0,
  on(ev, fn) { (this.listeners[ev] = this.listeners[ev] || []).push(fn); },
  removeListener(ev, fn) { this.listeners[ev] = (this.listeners[ev] || []).filter((f) => f !== fn); },
  start() { this.starts += 1; },
  stop() { this.stops += 1; },
};
function fakeRequire(name) {
  requested.push(name);
  if (name !== "uiohook-napi") throw new Error("unexpected require " + name);
  if (failLoad) throw new Error("Cannot find module 'uiohook-napi'");
  return { uIOhook: hook, UiohookKey: { Space: 57 } };
}
(function (require) {
  const logs = [];
  function desktopLog(...a) { logs.push(a.join(" ")); }
  function updateChannelHome() { return HOME; }
  function globalConfigFile() { return path.join(HOME, "no-global.toml"); }
  let presses = 0;
  function pressTalkKey() { presses += 1; return "open"; }
  function liveQuickAnswer() { return null; }
  function sendToQuickAnswer() { return false; }
  let quickHeld = false;
  let quickListenWanted = false;
  let quickListenActive = false;
  let quickMicOpen = false;
  let quickStopPending = false;
  const hotkeyState = { talk: null, talkChoice: null };
  __LIFTED__
  const write = (text) => fs.writeFileSync(path.join(HOME, "config.toml"), text);
  const report = () => { try { return JSON.parse(fs.readFileSync(path.join(HOME, "hold-to-talk.json"), "utf8")); } catch { return null; } };
  const snap = () => ({
    requested: requested.length, starts: hook.starts, stops: hook.stops,
    downs: hook.listeners.keydown.length, ups: hook.listeners.keyup.length,
    state: { wanted: holdState.wanted, live: holdState.live, why: holdState.why },
    report: report(),
  });
  const out = {};
  // Never turned on: nothing is required, nothing is put in, nothing written.
  write("other = 1\\n");
  out.read = [readVoiceSwitches(HOME).hold];
  applyTalkHold(readVoiceSwitches(HOME).hold);
  out.off = snap();
  // Hand edits that are not a real true never turn it on.
  for (const v of ['"true"', "1", "yes", "True"]) {
    write("talk_hold = " + v + "\\n");
    out.read.push(readVoiceSwitches(HOME).hold);
  }
  // On, but no talk key picked: still nothing loaded; why says so.
  write("talk_hold = true\\n");
  out.read.push(readVoiceSwitches(HOME).hold);
  applyTalkHold(readVoiceSwitches(HOME).hold);
  out.noKey = snap();
  // A talk key picked: loaded once, put in once, listening for down and up.
  hotkeyState.talkChoice = "ctrl+alt+space";
  hotkeyState.talk = "CommandOrControl+Alt+Space";
  applyTalkHold(true);
  applyTalkHold(true);
  out.on = snap();
  // Off: taken out, both listeners gone.
  applyTalkHold(false);
  out.offAgain = snap();
  // On again: put in again, the module NOT required again.
  applyTalkHold(true);
  out.onAgain = snap();
  // The talk key turned off: Hold to talk has no key, the hook goes.
  hotkeyState.talkChoice = "off";
  hotkeyState.talk = null;
  applyTalkHold(true);
  out.keyOff = snap();
  console.log(JSON.stringify({ out, logs }));
})(fakeRequire);
"""


@requires_node
def test_the_hook_loads_only_while_hold_to_talk_is_on_and_a_talk_key_is_picked(tmp_path):
    lifted = "\n".join(
        _hold_decls() + [_lift("function desktopSwitchSetting("), _lift("function readVoiceSwitches("),
                         _decl("TALK_KEY_ACCELERATORS"), _lift("function talkLadder(")] + _hold_funcs()
    )
    home = tmp_path / "home"
    home.mkdir()
    f = tmp_path / "load.js"
    f.write_text(_LOAD.replace("__LIFTED__", lifted), encoding="utf-8")
    proc = subprocess.run(["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    out = got["out"]
    # Not set, and every hand edit that is not a literal true, is off.
    assert out["read"] == [False, False, False, False, False, True]
    # Off (the default): the module is never required and nothing is put in;
    # not even the doctor's file is written.
    assert out["off"]["requested"] == 0 and out["off"]["starts"] == 0
    assert out["off"]["state"] == {"wanted": False, "live": False, "why": None}
    assert out["off"]["report"] is None
    # On with no talk key: still nothing loaded, and why says so.
    assert out["noKey"]["requested"] == 0 and out["noKey"]["starts"] == 0
    assert out["noKey"]["state"] == {"wanted": True, "live": False, "why": "no-key"}
    assert out["noKey"]["report"]["on"] is True and out["noKey"]["report"]["why"] == "no-key"
    # A key picked: required once, put in once, listening for down and up.
    assert out["on"]["requested"] == 1 and out["on"]["starts"] == 1
    assert out["on"]["downs"] == 1 and out["on"]["ups"] == 1
    assert out["on"]["state"] == {"wanted": True, "live": True, "why": None}
    assert out["on"]["report"]["live"] is True
    # Off: taken out of the system, and its listeners with it.
    assert out["offAgain"]["stops"] == 1 and out["offAgain"]["downs"] == 0 and out["offAgain"]["ups"] == 0
    assert out["offAgain"]["state"]["live"] is False
    assert out["offAgain"]["report"] == {**out["offAgain"]["report"], "on": False, "live": False}
    # On again: put in again; the module is not required a second time.
    assert out["onAgain"]["requested"] == 1 and out["onAgain"]["starts"] == 2 and out["onAgain"]["downs"] == 1
    # The talk key turned off: the hook goes.
    assert out["keyOff"]["stops"] == 2 and out["keyOff"]["state"] == {"wanted": True, "live": False, "why": "no-key"}
    # The log says on and off, never a key.
    assert any("Hold to talk is on" in line for line in got["logs"])


_FAIL = """
delete process.env.XDG_SESSION_TYPE;
delete process.env.WAYLAND_DISPLAY;
process.env.DISPLAY = ":0";
const fs = require("fs");
const path = require("path");
const HOME = process.argv[2];
const requested = [];
function fakeRequire(name) { requested.push(name); throw new Error("Cannot find module 'uiohook-napi'"); }
(function (require) {
  const logs = [];
  function desktopLog(...a) { logs.push(a.join(" ")); }
  function updateChannelHome() { return HOME; }
  let presses = 0;
  function pressTalkKey() { presses += 1; return "open"; }
  function liveQuickAnswer() { return null; }
  function sendToQuickAnswer() { return false; }
  let quickHeld = false, quickListenWanted = false, quickListenActive = false, quickMicOpen = false, quickStopPending = false;
  const hotkeyState = { talk: "CommandOrControl+Alt+Space", talkChoice: "ctrl+alt+space" };
  __LIFTED__
  const out = {};
  out.started = applyTalkHold(true);
  out.state = { live: holdState.live, why: holdState.why, detail: holdState.detail };
  out.report = JSON.parse(fs.readFileSync(path.join(HOME, "hold-to-talk.json"), "utf8"));
  // The press-twice key keeps working: the global key presses at once.
  out.shortcut = talkShortcutPressed(1000);
  out.presses = presses;
  // Not tried again every 15 seconds with the same key ...
  applyTalkHold(true);
  applyTalkHold(true);
  out.requestedSameKey = requested.length;
  // ... but again once the key changes.
  hotkeyState.talkChoice = "ctrl+alt+enter";
  hotkeyState.talk = "CommandOrControl+Alt+Enter";
  applyTalkHold(true);
  out.requestedNewKey = requested.length;
  out.logs = logs;
  console.log(JSON.stringify(out));
})(fakeRequire);
"""


@requires_node
def test_a_hook_that_cannot_load_leaves_the_press_twice_key_and_says_why(tmp_path):
    lifted = "\n".join(_hold_decls() + [_decl("TALK_KEY_ACCELERATORS"), _lift("function talkLadder(")] + _hold_funcs())
    home = tmp_path / "home"
    home.mkdir()
    f = tmp_path / "fail.js"
    f.write_text(_FAIL.replace("__LIFTED__", lifted), encoding="utf-8")
    proc = subprocess.run(["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["started"] is False
    assert out["state"]["live"] is False and out["state"]["why"] == "failed"
    assert "uiohook-napi" in out["state"]["detail"]
    # The doctor reads the same report.
    assert out["report"]["on"] is True and out["report"]["live"] is False and out["report"]["why"] == "failed"
    assert "uiohook-napi" in out["report"]["detail"]
    # The global key presses as before (press twice).
    assert out["shortcut"] == "open" and out["presses"] == 1
    assert out["requestedSameKey"] == 1
    assert out["requestedNewKey"] == 2


# ---------------------------------------------------------------------------
# A Linux Wayland session: the hook could start but never hear a key there,
# so it is never loaded and Settings and the doctor say so
# ---------------------------------------------------------------------------

_WAYLAND = """
const fs = require("fs");
const path = require("path");
const HOME = process.argv[2];
const requested = [];
const hook = { starts: 0, on() {}, removeListener() {}, start() { this.starts += 1; }, stop() {} };
function fakeRequire(name) { requested.push(name); return { uIOhook: hook }; }
const cases = JSON.parse(process.argv[3]);
(function (require) {
  function desktopLog() {}
  function updateChannelHome() { return HOME; }
  let presses = 0;
  function pressTalkKey() { presses += 1; return "open"; }
  function liveQuickAnswer() { return null; }
  function sendToQuickAnswer() { return false; }
  let quickHeld = false, quickListenWanted = false, quickListenActive = false, quickMicOpen = false, quickStopPending = false;
  const hotkeyState = { talk: "CommandOrControl+Alt+Space", talkChoice: "ctrl+alt+space" };
  __LIFTED__
  const out = {};
  out.pure = cases.map(([platform, env]) => keyHookUnsupported(platform, env));
  // This process as a Linux Wayland session.
  Object.defineProperty(process, "platform", { value: "linux" });
  process.env.XDG_SESSION_TYPE = "wayland";
  out.started = applyTalkHold(true);
  applyTalkHold(true);
  out.state = { live: holdState.live, why: holdState.why, detail: holdState.detail };
  out.requested = requested.length;
  out.starts = hook.starts;
  out.report = JSON.parse(fs.readFileSync(path.join(HOME, "hold-to-talk.json"), "utf8"));
  out.shell = voiceSwitchState().talkHold;
  // The talk key presses at once (no wait for a hook that never speaks).
  out.shortcut = talkShortcutPressed(1000);
  out.presses = presses;
  // An X11 session on the same system: the hook loads.
  process.env.XDG_SESSION_TYPE = "x11";
  delete process.env.WAYLAND_DISPLAY;
  process.env.DISPLAY = ":0";
  out.x11 = applyTalkHold(true);
  out.requestedX11 = requested.length;
  console.log(JSON.stringify(out));
})(fakeRequire);
"""


@requires_node
def test_a_wayland_session_never_loads_the_hook_and_says_pressing_twice_works(tmp_path):
    lifted = "\n".join(
        _hold_decls()
        + [_decl("TALK_KEY_ACCELERATORS"), _lift("function talkLadder(")]
        + _hold_funcs()
        + [_decl("WAKE_TRAY_LINE"), _decl("WAKE_LOW_BATTERY"), _decl("WAKE_CRASHES_MAX"), _decl("WAKE_LOCK_PLATFORMS"),
           _decl("wakeState"), _lift("function wakePauseWhy("), _lift("function wakeSignOn("),
           _lift("function voiceSwitchState(")]
    )
    home = tmp_path / "home"
    home.mkdir()
    f = tmp_path / "wayland.js"
    f.write_text(_WAYLAND.replace("__LIFTED__", lifted), encoding="utf-8")
    cases = [
        ["linux", {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"}],
        ["linux", {"XDG_SESSION_TYPE": "Wayland", "DISPLAY": ":0"}],
        ["linux", {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}],
        ["linux", {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}],
        ["linux", {"XDG_SESSION_TYPE": "x11", "DISPLAY": ":0"}],
        ["linux", {"DISPLAY": ":0"}],
        ["win32", {"XDG_SESSION_TYPE": "wayland", "WAYLAND_DISPLAY": "wayland-0"}],
        ["darwin", {"XDG_SESSION_TYPE": "wayland"}],
        ["linux", {"XDG_SESSION_TYPE": "wayland"}],
    ]
    proc = subprocess.run(["node", str(f), str(home), json.dumps(cases)], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["pure"] == ["wayland", "wayland", "wayland", "", "", "", "", "", "wayland"]
    # Never required, never started; why says so, for Settings and the doctor.
    assert out["started"] is False and out["requested"] == 0 and out["starts"] == 0
    assert out["state"]["live"] is False and out["state"]["why"] == "unsupported"
    assert "Wayland" in out["state"]["detail"]
    assert out["report"]["on"] is True and out["report"]["live"] is False and out["report"]["why"] == "unsupported"
    assert out["shell"] == {"on": True, "live": False, "why": "unsupported"}
    # The talk key presses at once, the press-twice way.
    assert out["shortcut"] == "open" and out["presses"] == 1
    # An X11 session loads it.
    assert out["x11"] is True and out["requestedX11"] == 1


_NO_X_DISPLAY = """
const fs = require("fs");
const path = require("path");
const HOME = process.argv[2];
const requested = [];
// The real module with no X display (libuiohook's own source): it loads, its
// start fails, and when the process ends its X toolkit ends it with exit 1
// (libXt: "Couldn't find per display information").
function fakeRequire(name) {
  requested.push(name);
  process.on("exit", () => { console.error("Error: Couldn't find per display information"); process.exitCode = 1; });
  return { uIOhook: { on() {}, removeListener() {}, start() { throw new Error("Failed to open X11 display."); }, stop() {} } };
}
const cases = JSON.parse(process.argv[3]);
(function (require) {
  function desktopLog() {}
  function updateChannelHome() { return HOME; }
  let presses = 0;
  function pressTalkKey() { presses += 1; return "open"; }
  function liveQuickAnswer() { return null; }
  function sendToQuickAnswer() { return false; }
  let quickHeld = false, quickListenWanted = false, quickListenActive = false, quickMicOpen = false, quickStopPending = false;
  const hotkeyState = { talk: "CommandOrControl+Alt+Space", talkChoice: "ctrl+alt+space" };
  __LIFTED__
  const out = {};
  out.pure = cases.map(([platform, env]) => keyHookUnsupported(platform, env));
  // This process as a Linux desktop that gives the app no X display, and is
  // not a Wayland session by its own words either.
  Object.defineProperty(process, "platform", { value: "linux" });
  delete process.env.XDG_SESSION_TYPE;
  delete process.env.WAYLAND_DISPLAY;
  delete process.env.DISPLAY;
  out.started = applyTalkHold(true);
  applyTalkHold(true);
  out.state = { live: holdState.live, why: holdState.why, detail: holdState.detail };
  out.requested = requested.length;
  out.report = JSON.parse(fs.readFileSync(path.join(HOME, "hold-to-talk.json"), "utf8"));
  out.shell = voiceSwitchState().talkHold;
  out.shortcut = talkShortcutPressed(1000);
  out.presses = presses;
  console.log(JSON.stringify(out));
})(fakeRequire);
"""


@requires_node
def test_a_linux_desktop_with_no_x_display_never_loads_the_hook_and_says_so(tmp_path):
    """The hook reads X11 only. Loaded on a Linux desktop that gives the app
    no X display, its start fails, so Settings and the doctor would say
    "could not start", restart or reinstall (neither can help), and when the
    app ends the hook's X toolkit ends it with exit 1 (libXt's "Couldn't find
    per display information", the words GitHub's screenless Linux builder
    printed in run 49018793271). So with no DISPLAY it is never loaded:
    Settings says Hold to talk does not work on this desktop, the doctor
    names why, the talk key presses at once, and the app ends cleanly."""
    lifted = "\n".join(
        _hold_decls()
        + [_decl("TALK_KEY_ACCELERATORS"), _lift("function talkLadder(")]
        + _hold_funcs()
        + [_decl("WAKE_TRAY_LINE"), _decl("WAKE_LOW_BATTERY"), _decl("WAKE_CRASHES_MAX"), _decl("WAKE_LOCK_PLATFORMS"),
           _decl("wakeState"), _lift("function wakePauseWhy("), _lift("function wakeSignOn("),
           _lift("function voiceSwitchState(")]
    )
    home = tmp_path / "home"
    home.mkdir()
    f = tmp_path / "nodisplay.js"
    f.write_text(_NO_X_DISPLAY.replace("__LIFTED__", lifted), encoding="utf-8")
    cases = [
        ["linux", {}],
        ["linux", {"XDG_SESSION_TYPE": "x11"}],
        ["linux", {"XDG_SESSION_TYPE": "tty", "DISPLAY": ""}],
        ["linux", {"DISPLAY": "   "}],
        ["linux", None],
        ["linux", {"DISPLAY": ":1"}],
        ["win32", {}],
        ["darwin", {}],
    ]
    proc = subprocess.run(["node", str(f), str(home), json.dumps(cases)], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["started"] is False and out["requested"] == 0, out
    # Never loaded, so nothing of it ends the app with an error.
    assert proc.returncode == 0, proc.stderr
    assert out["pure"] == ["no-display", "no-display", "no-display", "no-display", "no-display", "", "", ""]
    assert out["state"]["live"] is False and out["state"]["why"] == "unsupported"
    assert "no X11 display" in out["state"]["detail"] and "Wayland" not in out["state"]["detail"]
    assert out["report"]["on"] is True and out["report"]["why"] == "unsupported"
    assert "no X11 display" in out["report"]["detail"]
    # Settings says Hold to talk does not work on this desktop ("unsupported");
    # the talk key presses at once, the press-twice way.
    assert out["shell"] == {"on": True, "live": False, "why": "unsupported"}
    assert out["shortcut"] == "open" and out["presses"] == 1


# ---------------------------------------------------------------------------
# Down opens, up sends; a tap keeps the press-twice rule; only the talk key
# ---------------------------------------------------------------------------

_HOLD_STEPS = """
const hotkeyState = { talk: "CommandOrControl+Alt+Space", talkChoice: "ctrl+alt+space" };
trayImageBase = { p: "TRAY", isEmpty() { return false; } };
keepTrayTip(tray);
holdState.live = true; // the hook is in (startKeyHook is pinned on its own)
const ev = (win) => ({ senderFrame: { url: "http://localhost:8788/chat" }, sender: win.webContents });
const page = (win, active, mic) => quickAskListening(ev(win), { active, mic });
const key = (code, mods = {}) => ({ keycode: code, ctrlKey: !!mods.ctrl, altKey: !!mods.alt, shiftKey: !!mods.shift, metaKey: !!mods.meta });
const TALK = key(57, { ctrl: true, alt: true });
const out = {};
// 1. Down (another program in front): Quick Ask opens listening, held.
out.down = onTalkHookEvent("keydown", TALK, 1000);
const win = built[0];
out.loaded = win.webContents.loaded.slice();
win.webContents.emit("did-finish-load");
out.heldAsked = quickAskHeld(ev(win));
out.heldOther = quickAskHeld({ senderFrame: { url: "http://localhost:8788/chat" }, sender: { id: "main" } });
page(win, true, true);
// The key repeats while it is held: nothing more happens.
out.repeats = [onTalkHookEvent("keydown", TALK, 1030), onTalkHookEvent("keydown", TALK, 1060)];
out.sentWhileHeld = win.webContents.sent.slice();
// Another key let go while the talk key is still down (Ctrl or Alt before
// Space, either side, or a letter): nothing is sent, the key is still held.
out.othersUp = [key(29, { alt: true }), key(3613, { alt: true }), key(56, { ctrl: true }), key(3640, { ctrl: true }),
                key(30, { ctrl: true, alt: true })].map((k, i) => onTalkHookEvent("keyup", k, 1600 + i));
out.downAfterOthers = holdState.down;
out.heldAfterOthers = quickAskHeld(ev(win));
out.sentAfterOthers = win.webContents.sent.slice();
// Up after a real hold: what was heard is sent.
out.up = onTalkHookEvent("keyup", key(57), 2500);
out.sentAfterUp = win.webContents.sent.slice();
out.heldAfterUp = quickAskHeld(ev(win));
page(win, false, false);
// 2. A tap: the press is the same, and the press-twice rule goes on.
out.tapDown = onTalkHookEvent("keydown", TALK, 5000);
out.heldOnTap = quickAskHeld(ev(win));
out.tapUp = onTalkHookEvent("keyup", key(57, { ctrl: true }), 5200);
out.heldAfterTap = quickAskHeld(ev(win));
out.sentAfterTap = win.webContents.sent.slice(out.sentAfterUp.length);
page(win, true, true);
// The next down is the second press: it sends on the way down ...
out.secondDown = onTalkHookEvent("keydown", TALK, 8000);
out.sentAfterSecond = win.webContents.sent.slice(out.sentAfterUp.length);
page(win, false, false);
// ... and its up sends nothing more.
out.secondUp = onTalkHookEvent("keyup", key(57), 9500);
out.sentAfterSecondUp = win.webContents.sent.slice(out.sentAfterUp.length);
// 3. Let go before the page said it listens: the send is said again once it does.
win.hide();
out.lateDown = onTalkHookEvent("keydown", TALK, 12000);
win.webContents.emit("did-finish-load"); // shown again once drawn
out.lateUp = onTalkHookEvent("keyup", key(57), 13000);
const before = win.webContents.sent.length;
page(win, true, true);
out.stopSaidAgain = win.webContents.sent.slice(before);
page(win, false, false);
// 4. The hook taken out while the key is down: it counts as let go.
out.stopDown = onTalkHookEvent("keydown", TALK, 20000);
page(win, true, true);
const beforeStop = win.webContents.sent.length;
_keyHook = { removeListener() {}, stop() {} };
_keyHookHandlers = { down() {}, up() {} };
stopKeyHook();
out.sentOnStop = win.webContents.sent.slice(beforeStop);
out.liveAfterStop = holdState.live;
page(win, false, false);
// 5. Held, and the page ends listening itself (Esc in it, or the microphone
// could not open) while the key is still down: nothing is held any more, so
// a page that asks again sends on a pause.
holdState.live = true;
out.endDown = onTalkHookEvent("keydown", TALK, 30000);
page(win, true, true);
out.heldBeforePageEnd = quickAskHeld(ev(win));
page(win, false, false);
out.heldAfterPageEnd = quickAskHeld(ev(win));
onTalkHookEvent("keyup", key(57), 31000);
page(win, false, false);
// 6. Held, and the window goes (hidden, crashed, closed): nothing is held.
out.goneDown = onTalkHookEvent("keydown", TALK, 40000);
page(win, true, true);
out.heldBeforeGone = quickAskHeld(ev(win));
endQuickListening(win, "hide");
out.heldAfterGone = quickAskHeld(ev(win));
console.log(JSON.stringify(out));
"""


def _hold_steps_lifted() -> str:
    # The 37-b press harness already carries holdState, the wake word's state
    # and talkShortcutPressed (test_leap37b_talk_key._voice_37c).
    return "\n".join(
        [_press_lifted()]
        + [_decl("TALK_HOLD_KEYCODES"), _decl("TALK_HOLD_MIN_MS"), _decl("_keyHook"), _decl("_keyHookHandlers")]
        + [
            _lift("function talkHoldCodes("),
            _lift("function talkHoldMatch("),
            _lift("function onTalkHookEvent("),
            _lift("function releaseTalkKey("),
            _lift("function holdTapped("),
            _lift("function quickAskHeld("),
            _lift("function stopKeyHook("),
        ]
    )


@requires_node
def test_down_opens_up_sends_and_a_tap_keeps_the_press_twice_rule(tmp_path):
    prelude = _PRESS.split("__LIFTED__")[0]
    script = prelude + _hold_steps_lifted() + "\n" + _HOLD_STEPS
    out = _run(script, tmp_path, "hold")
    listen = "http://localhost:8788/chat?new=1&compact=1&popout=1&listen=1"
    # 1. Down opens Quick Ask listening (a new chat, compact, never quick=1),
    # and the page hears the key is held: it sends on the release, not a pause.
    assert out["down"] == "open"
    assert out["loaded"] == [listen]
    assert out["heldAsked"] is True
    assert out["heldOther"] is False  # only the answer window's own frame is told
    # The key's own repeats while held do nothing.
    assert out["repeats"] == [None, None]
    assert out["sentWhileHeld"] == []
    # Letting go of Ctrl, Alt or another key first sends nothing: only the
    # talk key's own key up does.
    assert out["othersUp"] == [None] * 5
    assert out["downAfterOthers"] is True and out["heldAfterOthers"] is True
    assert out["sentAfterOthers"] == []
    # Up after the hold sends exactly what was heard: the second press's send.
    assert out["up"] == "send"
    assert out["sentAfterUp"] == ["quick-ask:stop-listening"]
    assert out["heldAfterUp"] is False
    # 2. A tap is the same press, then the page sends on a pause again.
    assert out["tapDown"] == "listen"
    assert out["heldOnTap"] is True
    assert out["tapUp"] == "tap"
    assert out["heldAfterTap"] is False
    assert out["sentAfterTap"] == ["quick-ask:listen", "quick-ask:hold"]
    # The next down is the second press: it sends on the way down, its up sends nothing.
    assert out["secondDown"] == "send"
    assert out["sentAfterSecond"] == ["quick-ask:listen", "quick-ask:hold", "quick-ask:stop-listening"]
    assert out["secondUp"] is None
    assert out["sentAfterSecondUp"] == out["sentAfterSecond"]
    # 3. Let go before the page listened: the send is said again once it does.
    assert out["lateDown"] == "open" and out["lateUp"] == "send"
    assert out["stopSaidAgain"] == ["quick-ask:stop-listening"]
    # 4. The hook taken out while the key is down: what was heard is sent.
    assert out["stopDown"] == "listen"
    assert out["sentOnStop"] == ["quick-ask:stop-listening"]
    assert out["liveAfterStop"] is False
    # 5. and 6. Whatever ends the listening ends the hold: the page's own end
    # (the key still down) and the window going.
    assert out["endDown"] in ("listen", "open") and out["goneDown"] in ("listen", "open")
    assert out["heldBeforePageEnd"] is True and out["heldAfterPageEnd"] is False
    assert out["heldBeforeGone"] is True and out["heldAfterGone"] is False


_ONLY = """
const hotkeyState = { talk: "CommandOrControl+Alt+Space", talkChoice: "ctrl+alt+space" };
holdState.live = true;
const key = (code, mods = {}) => ({ keycode: code, ctrlKey: !!mods.ctrl, altKey: !!mods.alt, shiftKey: !!mods.shift, metaKey: !!mods.meta });
const others = [
  ["keydown", key(30, { ctrl: true, alt: true })],            // Ctrl+Alt+A
  ["keydown", key(57)],                                       // Space alone (typing)
  ["keydown", key(57, { ctrl: true })],                       // Ctrl+Space
  ["keydown", key(57, { alt: true })],                        // Alt+Space
  ["keydown", key(57, { ctrl: true, alt: true, shift: true })], // not the key picked
  ["keydown", key(57, { ctrl: true, alt: true, meta: true })],  // the Windows key too
  ["keydown", key(28, { ctrl: true, alt: true })],            // Ctrl+Alt+Enter: another choice
  ["keyup", key(57)],                                         // a Space let go, nothing held
  ["keyup", key(30)],
  ["keydown", { x: 10, y: 20 }],                              // no key at all
  ["keydown", null],
  ["mousemove", key(57, { ctrl: true, alt: true })],          // not a key event
];
const before = JSON.stringify(holdState);
const out = { results: others.map(([t, e]) => onTalkHookEvent(t, e, 1000)), presses, logs: logs.length };
out.stateKept = JSON.stringify(holdState) === before;
// The Enter choice: both Enter keys are the key; Space is not.
hotkeyState.talkChoice = "ctrl+alt+enter";
hotkeyState.talk = "CommandOrControl+Alt+Enter";
out.enter = [
  onTalkHookEvent("keydown", key(57, { ctrl: true, alt: true }), 2000),
  onTalkHookEvent("keydown", key(28, { ctrl: true, alt: true }), 2000),
];
holdState.down = false;
out.numpadEnter = onTalkHookEvent("keydown", key(3612, { ctrl: true, alt: true }), 3000);
holdState.down = false;
// A key another program holds is that program's: the hook does nothing.
hotkeyState.talk = null;
out.taken = onTalkHookEvent("keydown", key(28, { ctrl: true, alt: true }), 4000);
// The hook out: nothing.
hotkeyState.talk = "CommandOrControl+Alt+Enter";
holdState.live = false;
out.notLive = onTalkHookEvent("keydown", key(28, { ctrl: true, alt: true }), 5000);
out.presses = presses;
console.log(JSON.stringify(out));
"""


@requires_node
def test_the_hook_reports_only_the_configured_key(tmp_path):
    lifted = "\n".join(
        [_decl("TALK_HOLD_KEYCODES"), _decl("TALK_HOLD_MIN_MS"), _decl("holdState")]
        + [_lift("function talkHoldCodes("), _lift("function talkHoldMatch("), _lift("function onTalkHookEvent(")]
    )
    script = (
        "const logs = []; function desktopLog(...a) { logs.push(a.join(' ')); }\n"
        "let presses = 0; function pressTalkKey() { presses += 1; return 'open'; }\n"
        "function releaseTalkKey() { return 'send'; } function holdTapped() { return 'tap'; }\n"
        + lifted + "\n" + _ONLY
    )
    out = _run(script, tmp_path, "only")
    # Every other key, every other combination, and anything that is not a
    # key event: nothing happens, nothing is kept, nothing is logged.
    assert out["results"] == [None] * 12
    assert out["stateKept"] is True
    assert out["logs"] == 0
    # The Enter choice takes both Enter keys and not Space.
    assert out["enter"] == [None, "open"]
    assert out["numpadEnter"] == "open"
    # A key another program holds, or the hook out: nothing.
    assert out["taken"] is None and out["notLive"] is None
    assert out["presses"] == 2


def test_the_hook_keys_are_the_talk_key_choices():
    # Every talk key has its own key's number, and nothing else does.
    acc = _decl("TALK_KEY_ACCELERATORS")
    codes = _decl("TALK_HOLD_KEYCODES")
    import re

    choices = re.findall(r'"([a-z+]+)": "CommandOrControl\+', acc)
    held = re.findall(r'"([a-z+]+)": \[', codes)
    assert held == choices
    # Space is 57, Enter 28 and the number pad's Enter 3612 (the hook's numbers).
    assert '"ctrl+alt+space": [57]' in codes and '"ctrl+alt+enter": [28, 3612]' in codes


# ---------------------------------------------------------------------------
# The global key and the hook are one press
# ---------------------------------------------------------------------------

_ONE = """
let presses = 0;
function pressTalkKey() { presses += 1; return "open"; }
const timers = [];
function setTimeout(fn, ms) { const t = { fn, ms, unref() {} }; timers.push(t); return t; }
__LIFTED__
const out = {};
// Without the hook it is the press it always was.
out.noHook = talkShortcutPressed(1000);
out.pressesNoHook = presses;
holdState.live = true;
// The hook reported the down just before: the hook has this press.
holdState.lastDownAt = 2000;
out.afterHook = talkShortcutPressed(2100);
// While the key is held (the key repeating), nothing.
holdState.down = true;
out.whileDown = talkShortcutPressed(2600);
holdState.down = false;
// No word from the hook: after the grace it is an ordinary press, once even
// when the key repeats.
out.wait = talkShortcutPressed(5000);
out.repeat = talkShortcutPressed(5030);
out.timers = timers.length;
timers[0].fn();
out.pressesAfterWait = presses;
// The hook's down comes a moment AFTER the global key: the hook has it.
out.wait2 = talkShortcutPressed(9000);
holdState.lastDownAt = 9100;
timers[timers.length - 1].fn();
out.pressesAfterLateHook = presses;
out.grace = timers.map((t) => t.ms);
console.log(JSON.stringify(out));
"""


@requires_node
def test_the_global_key_and_the_hook_are_one_press(tmp_path):
    lifted = "\n".join([_decl("TALK_HOOK_GRACE_MS"), _decl("holdState"), _lift("function talkShortcutPressed(")])
    out = _run(_ONE.replace("__LIFTED__", lifted), tmp_path, "one")
    assert out["noHook"] == "open" and out["pressesNoHook"] == 1
    assert out["afterHook"] == "hook" and out["whileDown"] == "hook"
    assert out["wait"] == "wait" and out["repeat"] == "wait" and out["timers"] == 1
    assert out["pressesAfterWait"] == 2
    assert out["wait2"] == "wait" and out["pressesAfterLateHook"] == 2
    assert out["grace"] == [250, 250]


# ---------------------------------------------------------------------------
# The wiring: the key, start-up, quit, IPC, the preload, the build
# ---------------------------------------------------------------------------


def test_the_key_start_up_quit_ipc_and_preload_are_wired():
    src = _src()
    # The global key presses through the one function that knows the hook.
    assert "registerLadder(ladder, () => talkShortcutPressed())" in _lift("function applyTalkKey(")
    # Armed once at start-up, after the talk key.
    assert src.count("installVoiceSwitches();") == 1
    assert src.index("installTalkKey(); //") < src.index("installVoiceSwitches();")
    # Quit takes the system's hook out.
    at = src.index('app.on("will-quit"')
    assert "stopKeyHook();" in src[at : src.index("\n  });\n", at)]
    # The page asks whether the key is held, sender-checked.
    assert 'ipcMain.handle("quick-ask:held", (event) => quickAskHeld(event));' in src
    held = _lift("function quickAskHeld(")
    assert "isTrustedDashboardSender(event)" in held and "isFromQuickAnswer(event)" in held
    # A refresh from Settings re-reads Hold to talk at once.
    at = src.index('ipcMain.handle("talk-key:refresh"')
    assert "syncVoiceSwitches();" in src[at : at + 300]
    assert 'ipcMain.handle("voice-switches:refresh", (event) => voiceSwitchesRefresh(event));' in src
    assert "isTrustedDashboardSender(event)" in _lift("function voiceSwitchesRefresh(")
    # The module is required in ONE place, and only from startKeyHook's loader.
    assert src.count('require("uiohook-napi")') == 1
    assert 'require("uiohook-napi")' in _lift("function loadKeyHook(")
    assert "loadKeyHook()" in _lift("function startKeyHook(")
    # The shell's state carries Hold to talk for Settings.
    assert "...voiceSwitchState()," in _lift("function shellState(")
    pre = _read("desktop/preload.js")
    at = pre.index("quickAsk: {")
    block = pre[at : pre.index("\n  },", at)]
    assert 'held: () => ipcRenderer.invoke("quick-ask:held"),' in block
    assert 'ipcRenderer.on("quick-ask:hold", handler);' in block
    assert 'refresh: () => ipcRenderer.invoke("voice-switches:refresh"),' in pre


def test_the_build_carries_the_hook_outside_the_archive_and_fails_without_it(tmp_path):
    pkg = json.loads(_read("desktop/package.json"))
    assert pkg["dependencies"]["uiohook-napi"].startswith("^1.5")
    b = pkg["build"]
    assert "**/node_modules/uiohook-napi/**" in b["asarUnpack"]
    # The prebuilt file ships as is: no rebuild of it for Electron (it uses
    # the stable add-on interface), and pnpm never runs its build script.
    assert b["npmRebuild"] is False
    assert pkg["pnpm"]["ignoredBuiltDependencies"] == ["uiohook-napi"]
    lock = _read("desktop/pnpm-lock.yaml")
    assert "  uiohook-napi@1.5.5:\n    resolution:" in lock
    # afterPack fails the BUILD when the native file is not unpacked.
    app = tmp_path / "out"
    bridge = app / "resources" / "bridge"
    bridge.mkdir(parents=True)
    (bridge / "ironjarvis-bridge.exe").write_bytes(b"MZ")
    (bridge / "bridge-id.txt").write_text("a" * 64, encoding="utf-8")
    script = (
        "const a = require(process.argv[2]);\n"
        "const ctx = { appOutDir: process.argv[3], electronPlatformName: 'win32', arch: 1 };\n"
        "a.default(ctx).then(() => console.log(JSON.stringify({ ok: true, file: a.holdHookFile('X', 'win32', a.holdHookArch(1)) })),\n"
        "  (e) => console.log(JSON.stringify({ ok: false, error: String(e.message), file: a.holdHookFile('X', 'win32', a.holdHookArch(1)) })));\n"
    )
    f = tmp_path / "pack.js"
    f.write_text(script, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(f), str(ROOT / "desktop" / "afterPack.js"), str(app)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["ok"] is False and "Hold to talk" in out["error"]
    # The build checks the same place the doctor looks.
    suffix = ["app.asar.unpacked", "node_modules", "uiohook-napi", "prebuilds", "win32-x64", "uiohook-napi.node"]
    assert Path(out["file"].replace("\\", "/")).parts[-len(suffix):] == tuple(suffix)
    assert list(doctor.HOLD_HOOK_PARTS) == suffix[:4] and doctor.HOLD_HOOK_FILE == suffix[-1]


_THIS_SYSTEM = "win32" if os.name == "nt" else "linux"


def _packed_app(tmp_path: Path, *, hook: bool = True, source: bool = True, notices: bool = True,
                system: str = _THIS_SYSTEM) -> Path:
    """A packed app's folder as afterPack sees it, up to Hold to talk's checks."""
    app = tmp_path / "out"
    bridge = app / "resources" / "bridge"
    bridge.mkdir(parents=True)
    (bridge / ("ironjarvis-bridge.exe" if system == "win32" else "ironjarvis-bridge")).write_bytes(b"MZ")
    (bridge / "bridge-id.txt").write_text("a" * 64, encoding="utf-8")
    pkg = app / "resources" / "app.asar.unpacked" / "node_modules" / "uiohook-napi"
    if hook:
        f = pkg / "prebuilds" / f"{system}-x64" / "uiohook-napi.node"
        f.parent.mkdir(parents=True)
        f.write_bytes(b"\x7fELF")
    if source:
        (pkg / "libuiohook" / "src").mkdir(parents=True)
        (pkg / "libuiohook" / "src" / "logger.c").write_text("/* libuiohook */\n", encoding="utf-8")
    if notices:
        lic = app / "resources" / "licenses"
        lic.mkdir(parents=True)
        for name in ("THIRD-PARTY-NOTICES.txt", "LGPL-3.0.txt", "GPL-3.0.txt", "LGPL-2.1.txt"):
            (lic / name).write_text("text\n", encoding="utf-8")
    return app


_AFTER_PACK_RUN = """
const a = require(process.argv[2]);
const calls = [];
const spawn = (exe, args, opts) => { calls.push({ exe, args, env: opts.env.ELECTRON_RUN_AS_NODE, timeout: opts.timeout });
  return JSON.parse(process.argv[5]); };
const ctx = { appOutDir: process.argv[3], electronPlatformName: process.argv[4], arch: 1,
  packager: { appInfo: { productFilename: "Iron Jarvis", version: "0.0.0" }, executableName: "iron-jarvis" } };
a.default(ctx, { spawn }).then(() => console.log(JSON.stringify({ ok: true, calls })),
  (e) => console.log(JSON.stringify({ ok: false, error: String(e.message), calls })));
"""


def _after_pack(tmp_path: Path, app: Path, answer: dict) -> dict:
    f = tmp_path / "after.js"
    f.write_text(_AFTER_PACK_RUN, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(f), str(ROOT / "desktop" / "afterPack.js"), str(app), _THIS_SYSTEM, json.dumps(answer)],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@requires_node
def test_the_hooks_licence_ships_with_it_and_the_build_fails_without_it(tmp_path):
    """libuiohook (LGPL-3.0-or-later) is compiled into the hook's native file:
    its notice, the full LGPL-3.0 and GPL-3.0 texts (and LGPL-2.1, for a part
    of its Linux source) ship in resources/licenses, and its source ships
    unchanged beside the native file. A build without any of them fails."""
    pkg = json.loads(_read("desktop/package.json"))
    assert {"from": "licenses", "to": "licenses"} in pkg["build"]["extraResources"]
    after = _read("desktop/afterPack.js")
    inventory = re.search(r"buildManifest\(resourcesDir, \[([^\]]*)\]", after)
    assert inventory and '"licenses"' in inventory.group(1)  # a half-installed copy is caught
    notice = _read("desktop/licenses/THIRD-PARTY-NOTICES.txt")
    for words in ("libuiohook", "Copyright (C) 2006-2023 Alexander Barker", "GNU Lesser General Public License",
                  "either version 3 of the License, or (at\n    your option) any later version", "LGPL-3.0.txt",
                  "GPL-3.0.txt", "LGPL-2.1.txt", "https://github.com/kwhat/libuiohook/",
                  "app.asar.unpacked/node_modules/uiohook-napi/libuiohook/", "uiohook-napi 1.5.5",
                  "Copyright (c) 2020 Alexander Drozdov", "Fabrice Bellard", "Anthony Liguori"):
        assert words in notice, words
    lgpl3 = _read("desktop/licenses/LGPL-3.0.txt").splitlines()
    assert lgpl3[0].strip() == "GNU LESSER GENERAL PUBLIC LICENSE" and lgpl3[1].strip() == "Version 3, 29 June 2007"
    assert len(lgpl3) == 165
    gpl3 = _read("desktop/licenses/GPL-3.0.txt").splitlines()
    assert gpl3[0].strip() == "GNU GENERAL PUBLIC LICENSE" and gpl3[1].strip() == "Version 3, 29 June 2007"
    assert len(gpl3) == 674 and gpl3[-1] == "<https://www.gnu.org/licenses/why-not-lgpl.html>."
    lgpl21 = _read("desktop/licenses/LGPL-2.1.txt").splitlines()
    assert lgpl21[0].strip() == "GNU LESSER GENERAL PUBLIC LICENSE" and lgpl21[1].strip() == "Version 2.1, February 1999"
    loads = {"status": 0, "stdout": "hold-to-talk-hook-loads\n", "stderr": ""}
    # No source beside the native file: the build fails.
    out = _after_pack(tmp_path / "a", _packed_app(tmp_path / "a", source=False), loads)
    assert out["ok"] is False and "libuiohook's source" in out["error"]
    # No notices: the build fails, naming the file.
    out = _after_pack(tmp_path / "b", _packed_app(tmp_path / "b", notices=False), loads)
    assert out["ok"] is False and "THIRD-PARTY-NOTICES.txt" in out["error"]
    assert out["calls"] == []


@requires_node
def test_the_build_fails_when_the_hook_does_not_load_from_the_packed_app(tmp_path):
    """The packed program is run as Node and requires the hook from
    resources/app.asar (only required, never started); a build where that
    fails is refused, with the reason."""
    app = _packed_app(tmp_path)
    out = _after_pack(tmp_path, app, {"status": 1, "stdout": "", "stderr": "Error: The specified module could not be found."})
    assert out["ok"] is False
    assert "does not load from the packed app" in out["error"] and "could not be found" in out["error"]
    assert len(out["calls"]) == 1
    call = out["calls"][0]
    exe = Path(call["exe"])
    assert exe.parent == app.resolve() or exe.parent == app
    assert exe.name == ("Iron Jarvis.exe" if _THIS_SYSTEM == "win32" else "iron-jarvis")
    assert call["env"] == "1" and call["timeout"] == 60000
    assert call["args"][0] == "-e" and "require(process.argv[1])" in call["args"][1]
    assert ".start()" not in call["args"][1]  # required only: no keyboard on the build machine is hooked
    assert Path(call["args"][2]).parts[-4:] == ("resources", "app.asar", "node_modules", "uiohook-napi")


_HOLD_PACKED = """
const a = require(process.argv[2]);
const cases = JSON.parse(process.argv[3]);
const out = [];
for (const c of cases) {
  const warned = [];
  const warn = console.warn;
  console.warn = (...m) => warned.push(m.join(" "));
  const calls = [];
  const screens = [];
  const spawn = (exe, args, opts) => { calls.push(exe); screens.push(opts.env.DISPLAY === undefined ? null : opts.env.DISPLAY);
    return c.answer; };
  const ctx = { appOutDir: c.app, electronPlatformName: c.system, arch: 1,
    packager: { appInfo: { productFilename: "Iron Jarvis", version: "0.0.0" }, executableName: "iron-jarvis" } };
  const deps = { spawn, platform: c.system, arch: "x64" };
  if (c.env) deps.env = c.env;
  try {
    const r = a.checkHoldToTalkPacked(ctx, deps);
    out.push({ ok: true, r, warned, calls: calls.length, screens });
  } catch (e) {
    out.push({ ok: false, error: String(e.message), warned, calls: calls.length, screens });
  } finally {
    console.warn = warn;
  }
}
console.log(JSON.stringify(out));
"""


@requires_node
def test_on_linux_a_system_library_the_build_machine_lacks_is_named_and_anything_else_fails_the_build(tmp_path):
    """GitHub's Linux builder may not have every X11 library the hook's
    native file links (libXt, libXtst, libXrandr): that is the build
    machine's, not the packed file's, so on Linux it is SAID (named) and the
    build goes on, and the .deb recommends libxt6. A missing or broken packed
    file, a library named by a path, the packed program not starting, and
    anything at all on Windows still fail the build."""
    pkg = json.loads(_read("desktop/package.json"))
    assert pkg["build"]["deb"]["recommends"][:2] == ["libappindicator3-1", "libxt6"]
    apps = {s: _packed_app(tmp_path / s, system=s) for s in ("linux", "win32")}
    xt = "node:internal/modules/cjs/loader:1460\n\nError: libXt.so.6: cannot open shared object file: No such file or directory\n    at Module._extensions..node"
    cases = [
        ("linux", {"status": 0, "stdout": "hold-to-talk-hook-loads\n", "stderr": ""}),
        ("linux", {"status": 1, "stdout": "", "stderr": xt}),
        ("linux", {"status": 1, "stdout": "", "stderr": "Error: libXtst.so.6: cannot open shared object file: No such file or directory"}),
        ("linux", {"status": 1, "stdout": "", "stderr": "Error: Cannot find module '/x/resources/app.asar/node_modules/uiohook-napi'"}),
        ("linux", {"status": 1, "stdout": "", "stderr": "Error: /x/prebuilds/linux-x64/uiohook-napi.node: invalid ELF header"}),
        ("linux", {"status": 1, "stdout": "", "stderr": "Error: /x/app.asar.unpacked/node_modules/uiohook-napi/libuiohook.so.1: cannot open shared object file: No such file or directory"}),
        ("linux", {"status": 127, "stdout": "", "stderr": "/x/iron-jarvis: error while loading shared libraries: libgtk-3.so.0: cannot open shared object file: No such file or directory"}),
        ("linux", {"status": None, "stdout": "", "stderr": "", "error": {"message": "spawnSync ETIMEDOUT"}}),
        ("win32", {"status": 1, "stdout": "", "stderr": xt}),
        ("win32", {"status": 1, "stdout": "", "stderr": "Error: The specified module could not be found."}),
    ]
    f = tmp_path / "packed.js"
    f.write_text(_HOLD_PACKED, encoding="utf-8")
    arg = json.dumps([{"system": s, "app": str(apps[s]), "answer": a} for s, a in cases])
    proc = subprocess.run(["node", str(f), str(ROOT / "desktop" / "afterPack.js"), arg],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert [o["calls"] for o in out] == [1] * len(cases)
    # Loads: proven, nothing said.
    assert out[0]["ok"] is True and out[0]["r"]["loads"] == "yes" and out[0]["warned"] == []
    # A system library this machine lacks: named, not proven, the build goes on.
    for o, lib in ((out[1], "libXt.so.6"), (out[2], "libXtst.so.6")):
        assert o["ok"] is True, o
        assert o["r"] == {"checked": True, "loads": "not-proven", "missingLib": lib}
        assert len(o["warned"]) == 1 and lib in o["warned"][0] and "libxt6" in o["warned"][0]
    # Everything else fails the build, with the reason.
    for o, said in zip(out[3:], ("Cannot find module", "invalid ELF header", "libuiohook.so.1", "error while loading",
                                 "ETIMEDOUT", "libXt.so.6", "could not be found")):
        assert o["ok"] is False, o
        assert "does not load from the packed app" in o["error"] and said in o["error"], (said, o["error"])
        assert o["warned"] == []


# libXt's own error when the hook's X11 toolkit finds no screen: the words GitHub's
# Linux builder printed in Linux release run 49018793271 (v1.732.0), which failed
# the build for a reason that says nothing about the package.
_NO_SCREEN = "Error: Couldn't find per display information"


@requires_node
def test_on_linux_a_build_machine_with_no_screen_warns_and_any_other_load_failure_still_fails(tmp_path):
    """A build machine with no screen (no X display) cannot prove the hook
    loads: its X11 toolkit has no display to open and ends the check with
    exit 1. That is the MACHINE's, not the package's, so on Linux it is said
    in plain words ("not proven here") and the build goes on. A screen that
    WAS there, any other failure, a time-out, and anything at all on Windows
    still fail the build; and the check runs the probe with the environment
    it judged, so a virtual screen (xvfb-run) reaches the packed program."""
    apps = {s: _packed_app(tmp_path / s, system=s) for s in ("linux", "win32")}
    loads = {"status": 0, "stdout": "hold-to-talk-hook-loads\n", "stderr": ""}
    cases = [
        # 0-2: no screen and the toolkit's no-screen words, alone or after the
        # probe said the hook loaded: said, not proven, the build goes on.
        ("linux", {"PATH": "/usr/bin"}, {"status": 1, "stdout": "", "stderr": _NO_SCREEN}),
        ("linux", {}, {"status": 1, "stdout": "hold-to-talk-hook-loads\n", "stderr": "[eval]:1\n" + _NO_SCREEN}),
        ("linux", {"DISPLAY": "  "}, {"status": 1, "stdout": "", "stderr": "Error: Can't open display: "}),
        # 3: a screen WAS there and the same words: the build fails.
        ("linux", {"DISPLAY": ":99"}, {"status": 1, "stdout": "", "stderr": _NO_SCREEN}),
        # 4-9: no screen, but the load failed for another reason: the build fails.
        ("linux", {}, {"status": 1, "stdout": "", "stderr": "Error: Cannot find module '/x/resources/app.asar/node_modules/uiohook-napi'"}),
        ("linux", {}, {"status": 1, "stdout": "", "stderr": "Error: /x/prebuilds/linux-x64/uiohook-napi.node: invalid ELF header"}),
        ("linux", {}, {"status": 3, "stdout": "", "stderr": "uiohook-napi loaded with no hook in it"}),
        ("linux", {}, {"status": 127, "stdout": "", "stderr": "/x/iron-jarvis: error while loading shared libraries: libgtk-3.so.0: cannot open shared object file: No such file or directory\n" + _NO_SCREEN}),
        ("linux", {}, {"status": None, "stdout": "", "stderr": _NO_SCREEN, "error": {"message": "spawnSync ETIMEDOUT"}}),
        ("linux", {}, {"status": 0, "stdout": "", "stderr": _NO_SCREEN}),
        # 10: Windows is never let off, screen or not.
        ("win32", {}, {"status": 1, "stdout": "", "stderr": _NO_SCREEN}),
        # 11-12: exit 1 from a program that did not start, or a spawn that failed: the build fails.
        ("linux", {}, {"status": 1, "stdout": "", "stderr": "/x/iron-jarvis: error while loading shared libraries: libnss3.so: cannot open shared object file: No such file or directory\n" + _NO_SCREEN}),
        ("linux", {}, {"status": 1, "stdout": "", "stderr": _NO_SCREEN, "error": {"message": "spawnSync ENOBUFS"}}),
        # 13-14: the native library loaded (so its toolkit's words come at the
        # end, and the exit becomes 1), but the module is broken: never let off.
        ("linux", {}, {"status": 1, "stdout": "", "stderr": "uiohook-napi loaded with no hook in it\n" + _NO_SCREEN}),
        ("linux", {}, {"status": 1, "stdout": "", "stderr": "[eval]:1\nTypeError: Cannot read properties of undefined (reading 'uIOhook')\n" + _NO_SCREEN}),
        # 15-16: the probe said the hook loaded, then exit 1 with no words
        # about a screen (another error, or nothing at all): never let off.
        ("linux", {}, {"status": 1, "stdout": "hold-to-talk-hook-loads\n", "stderr": "Error: something else went wrong"}),
        ("linux", {}, {"status": 1, "stdout": "hold-to-talk-hook-loads\n", "stderr": ""}),
        # 17: under a virtual screen it loads: proven, nothing said, and the probe got that screen.
        ("linux", {"DISPLAY": ":99"}, loads),
    ]
    f = tmp_path / "packed.js"
    f.write_text(_HOLD_PACKED, encoding="utf-8")
    arg = json.dumps([{"system": s, "app": str(apps[s]), "env": e, "answer": a} for s, e, a in cases])
    proc = subprocess.run(["node", str(f), str(ROOT / "desktop" / "afterPack.js"), arg],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert [o["calls"] for o in out] == [1] * len(cases)
    for o in out[:3]:
        assert o["ok"] is True, o
        assert o["r"] == {"checked": True, "loads": "not-proven", "noScreen": True}
        assert len(o["warned"]) == 1, o["warned"]
        said = o["warned"][0]
        assert "no screen" in said and "not proven here" in said and "xvfb-run" in said, said
    assert "Couldn't find per display information" in out[0]["warned"][0]
    assert "Can't open display" in out[2]["warned"][0]
    for i, o in enumerate(out[3:17], start=3):
        assert o["ok"] is False, (i, o)
        assert "does not load from the packed app" in o["error"], (i, o["error"])
        assert o["warned"] == [], (i, o["warned"])
    assert "something else went wrong" in out[15]["error"]
    assert out[17]["ok"] is True and out[17]["r"] == {"checked": True, "loads": "yes"} and out[17]["warned"] == []
    # The probe runs with the environment the check judged (no screen stays none).
    assert [o["screens"] for o in out] == [[None], [None], ["  "], [":99"]] + [[None]] * 13 + [[":99"]]


_PROBE = """
const a = require(process.argv[2]);
const res = process.argv[3];
console.log(JSON.stringify({
  good: a.checkHoldHookLoads(process.execPath, require("path").join(res, "good")),
  empty: a.checkHoldHookLoads(process.execPath, require("path").join(res, "empty")),
  none: a.checkHoldHookLoads(process.execPath, require("path").join(res, "none")),
  win: a.packedExecutable({ appOutDir: "OUT", electronPlatformName: "win32", packager: { appInfo: { productFilename: "Iron Jarvis" } } }),
  linux: a.packedExecutable({ appOutDir: "OUT", electronPlatformName: "linux", packager: { appInfo: { productFilename: "Iron Jarvis" }, executableName: "iron-jarvis" } }),
}));
"""


@requires_node
def test_the_load_check_really_requires_the_module_and_never_starts_it(tmp_path):
    """The probe script itself, run by a real Node as the packed program would
    run it: a module with a hook loads; one with no hook, or none, does not;
    the hook is never started."""
    started = tmp_path / "started.txt"
    stub = (
        "module.exports = { uIOhook: { on() {}, stop() {}, start() { require('fs').writeFileSync(%s, 'x'); } } };\n"
        % json.dumps(str(started))
    )
    for name, body in (("good", stub), ("empty", "module.exports = { UiohookKey: {} };\n")):
        mod = tmp_path / "res" / name / "app.asar" / "node_modules" / "uiohook-napi"
        mod.mkdir(parents=True)
        (mod / "index.js").write_text(body, encoding="utf-8")
    f = tmp_path / "probe.js"
    f.write_text(_PROBE, encoding="utf-8")
    proc = subprocess.run(["node", str(f), str(ROOT / "desktop" / "afterPack.js"), str(tmp_path / "res")],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["good"]["ok"] is True and "hold-to-talk-hook-loads" in out["good"]["detail"]
    assert not started.exists()
    assert out["empty"]["ok"] is False and "no hook in it" in out["empty"]["detail"]
    assert out["none"]["ok"] is False and "Cannot find module" in out["none"]["detail"]
    assert Path(out["win"]).name == "Iron Jarvis.exe" and Path(out["linux"]).name == "iron-jarvis"


# ---------------------------------------------------------------------------
# The setting: off by default, asked before it goes on, Undo, the shell reads it
# ---------------------------------------------------------------------------


def test_the_setting_starts_off_asks_before_it_goes_on_and_is_never_a_secret(tmp_path):
    d = schema.get("talk_hold")
    assert d.type == "bool" and d.section == "Desktop app" and d.group == "system"
    assert d.label == "Hold to talk"
    assert not is_secret_config_key(d.key)  # a secret has no Undo
    assert d.tier_for(True) == "ask-floor" and d.tier_for(False) == "allow"
    assert "no other key is read or kept" in d.help
    cfg = Config(home=tmp_path, project_root=tmp_path)
    assert cfg.talk_hold is False
    for v in ("yes", 1, "true"):
        assert Config(home=tmp_path, project_root=tmp_path, talk_hold=v).talk_hold is False
    assert Config(home=tmp_path, project_root=tmp_path, talk_hold=True).talk_hold is True


@requires_node
def test_turning_it_on_in_settings_is_what_the_shell_reads_and_undo_turns_it_off(tmp_path):
    app = create_app(str(tmp_path / "root"))
    home = app.state.platform.config.home
    client = TestClient(app)
    res = client.put("/settings/values", json={"values": {"talk_hold": True}})
    assert res.status_code == 200, res.text
    action = res.json().get("action_id")
    assert action
    script = (
        "const fs = require('fs'); const path = require('path');\n"
        + "\n".join([_decl("TALK_HOLD_SETTING"), _decl("WAKE_WORD_SETTING"), _decl("EMERGENCY_STOP_SETTING")])
        + "\n" + _lift("function desktopSwitchSetting(") + _lift("function readVoiceSwitches(")
        + "\nconsole.log(JSON.stringify(readVoiceSwitches(process.argv[2], '')));\n"
    )
    f = tmp_path / "read.js"
    f.write_text(script, encoding="utf-8")

    def shell_reads() -> dict:
        proc = subprocess.run(["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert proc.returncode == 0, proc.stderr
        return json.loads(proc.stdout.strip().splitlines()[-1])

    assert shell_reads()["hold"] is True
    undo = client.post(f"/undo/{action}")
    assert undo.status_code == 200, undo.text
    assert shell_reads()["hold"] is False


# ---------------------------------------------------------------------------
# The doctor: the build carries the hook, and what the desktop app reported
# ---------------------------------------------------------------------------


class _Platform:
    def __init__(self, home: Path, on: bool) -> None:
        self.config = Config(home=home, project_root=home, talk_hold=on)


def test_the_doctor_says_whether_the_hook_is_in_the_build_and_whether_it_started(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    exe = tmp_path / "Iron Jarvis" / "resources" / "daemon" / "ironjarvis.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    hook = doctor.hold_hook_file(str(exe), "AMD64")
    assert hook.parts[-6:-2] == tuple(doctor.HOLD_HOOK_PARTS)
    assert hook.parents[5] == (tmp_path / "Iron Jarvis" / "resources").resolve()
    assert hook.parent.name.endswith("-x64") and doctor.hold_hook_file(str(exe), "aarch64").parent.name.endswith("-arm64")
    # From source: there is no build to look in.
    assert doctor.hold_hook_file() is None
    off = _Platform(home, False)
    on = _Platform(home, True)
    # An installed app without the native file: named, whether or not it is on.
    row = doctor.check_hold_to_talk(off, executable=str(exe))
    assert row["name"] == "hold_to_talk" and row["ok"] is False and "Reinstall" in row["fix"]
    hook.parent.mkdir(parents=True)
    hook.write_bytes(b"\x7fELF")
    assert doctor.check_hold_to_talk(off, executable=str(exe))["ok"] is True
    # On: the desktop app's own report says whether it really started.
    assert "not said yet" in doctor.check_hold_to_talk(on, executable=str(exe))["detail"]
    report = home / doctor.HOLD_REPORT_FILE
    report.write_text(json.dumps({"on": True, "live": True, "why": None, "detail": ""}), encoding="utf-8")
    assert doctor.check_hold_to_talk(on, executable=str(exe))["ok"] is True
    report.write_text(json.dumps({"on": True, "live": False, "why": "no-key", "detail": ""}), encoding="utf-8")
    row = doctor.check_hold_to_talk(on, executable=str(exe))
    assert row["ok"] is False and "talk key" in row["fix"]
    report.write_text(json.dumps({"on": True, "live": False, "why": "failed", "detail": "the system refused the hook"}), encoding="utf-8")
    row = doctor.check_hold_to_talk(on, executable=str(exe))
    assert row["ok"] is False and "the system refused the hook" in row["detail"] and "twice" in row["detail"]
    assert row["level"] == doctor.RECOMMENDED
    # A Linux Wayland session: not a fault to fix by restarting; it says so.
    report.write_text(json.dumps({"on": True, "live": False, "why": "unsupported",
                                  "detail": "this Linux desktop is a Wayland session"}), encoding="utf-8")
    row = doctor.check_hold_to_talk(on, executable=str(exe))
    assert row["ok"] is False and "Wayland" in row["detail"] and "twice" in row["detail"]
    assert "Restart" not in row["fix"] and "X11" in row["fix"]
    # It is one of the doctor's live checks.
    names = [c["name"] for c in doctor.runtime_checks(_Platform(home, False), probe=False)]
    assert "hold_to_talk" in names
