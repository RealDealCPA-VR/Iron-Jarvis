"""Next leaps 35-b: the border, pointer, words and Stop button while Jarvis
acts in another program's window (desktop/main.js ``openDesktopActing``).

The 35-b block of ``desktop/main.js`` (with the 35-a border it shares its
bounds with, and the real ``registerLadder``) and its three IPC handlers are
LIFTED VERBATIM and run under node against stubbed Electron seams and a
hand-driven clock, so this proves behaviour, not the presence of a string
(the idiom of ``test_desktop_clipboard_image_v1194.py``):

* the border window ignores the mouse and never takes the focus; the pointer
  lands where the daemon said, inside the window; a bad rectangle draws no
  border, but the Stop button and key still come up (H-15);
* once the Stop button and key are up for an action, the daemon is told
  (``POST /desktop/acting/shown {id}``): it acts in no window before that;
* the Stop button is its own window that takes clicks but never the focus,
  and the Stop key is registered (Ctrl+Alt+Esc, or Ctrl+Alt+F12 when another
  app holds it) only while an action runs or lingers, then unregistered;
* the key, or a press from the Stop button's OWN page, calls the daemon's
  ``POST /desktop/stop`` naming no reply; any other sender is ignored;
* nothing is left behind: a lost "end" closes the border after the two-minute
  cap, and the button and key go after the linger;
* only the dashboard may draw or take away the border (sender-checked).

Electron has no accelerator for the Break key (measured from Electron
42.5.0's own binary when this was built), so the plan's Ctrl+Alt+Break cannot
be a global key; the ladder has no Break, Pause or Cancel in it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DESKTOP = REPO / "desktop"
MAIN = DESKTOP / "main.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _read(name: str) -> str:
    return (DESKTOP / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift() -> str:
    src = _read("main.js")
    start = src.index("const DESKTOP_OVERLAY_MAX_MS = ")
    head = src.index("function openDesktopActing(payload) {", start)
    end = src.index("\n}\n", head) + 3
    block = src[start:end]
    lstart = src.index("function registerLadder(ladder, handler) {")
    ladder = src[lstart:src.index("\n}\n", lstart) + 3]
    hstart = src.index('  ipcMain.handle("desktopActing:show"')
    hend = src.index("\n  });", src.index('  ipcMain.on("desktopActing:stop"', hstart)) + len("\n  });")
    return block + "\n" + ladder + "\n" + src[hstart:hend]


_HARNESS = r"""
const path = { join: (...p) => p.join("/") };
const __dirname = "DESKTOP";
const process = { platform: "linux" };
let _now = 0;
const _timers = [];
const setTimeout = (fn, ms) => { const t = { fn, due: _now + ms, cleared: false, unref() {} }; _timers.push(t); return t; };
const clearTimeout = (t) => { if (t) t.cleared = true; };
function advance(ms) {
  const until = _now + ms;
  for (;;) {
    const next = _timers.filter((t) => !t.cleared && t.due <= until).sort((a, b) => a.due - b.due)[0];
    if (!next) break;
    next.cleared = true;
    _now = next.due;
    next.fn();
  }
  _now = until;
}
const logs = [];
function desktopLog(...a) { logs.push(a.join(" ")); }
const screen = {
  getDisplayMatching: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1040 } }),
  getPrimaryDisplay: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1040 } }),
};
const windows = [];
class BrowserWindow {
  constructor(opts) {
    this.opts = opts; this.destroyed = false; this.ignoreMouse = false; this.shownInactive = false;
    this.focused = false; this.loaded = null; this.sent = []; this.handlers = {};
    this.webContents = {
      on: () => {}, setWindowOpenHandler: () => {},
      send: (ch, v) => this.sent.push([ch, v]),
    };
    windows.push(this);
  }
  setIgnoreMouseEvents(v) { this.ignoreMouse = v; }
  setAlwaysOnTop() {}
  setBounds(b) { this.opts = Object.assign({}, this.opts, b); }
  loadFile(file, o) { this.loaded = { file, query: (o && o.query) || {} }; return Promise.resolve(); }
  once(ev, fn) { if (ev === "ready-to-show") fn(); }
  on(ev, fn) { this.handlers[ev] = fn; }
  showInactive() { this.shownInactive = true; }
  show() { this.focused = true; }
  focus() { this.focused = true; }
  isDestroyed() { return this.destroyed; }
  destroy() { if (this.destroyed) return; this.destroyed = true; if (this.handlers.closed) this.handlers.closed(); }
}
const registeredKeys = new Map();
let takenKeys = new Set();
const globalShortcut = {
  register: (accel, fn) => { if (takenKeys.has(accel)) return false; registeredKeys.set(accel, fn); return true; },
  unregister: (accel) => { registeredKeys.delete(accel); },
};
const requests = [];
let daemonAnswers = true;
function daemonRequest(method, apiPath, body) {
  requests.push({ method, apiPath, body });
  return daemonAnswers ? Promise.resolve({ ok: true, stopped: 1 }) : Promise.reject(new Error("down"));
}
const handlers = {};
const ipcMain = { handle: (ch, fn) => { handlers[ch] = fn; }, on: (ch, fn) => { handlers[ch] = fn; } };
let trusted = true;
function isTrustedDashboardSender(event) { return trusted && !!event; }

%(lifted)s

const tick = () => new Promise((r) => globalThis.setImmediate(r));
const DASH = { sender: { id: "dashboard" } };
const START = { id: "dact1", turn: "turn-1", program: "Notes", rect: [100, 200, 900, 800],
                point: [150, 260], words: "Pressing Export" };
const border = () => windows.find((w) => w.loaded && w.loaded.file.endsWith("acting-border.html") && !w.destroyed);
const stopWin = () => windows.find((w) => w.loaded && w.loaded.file.endsWith("acting-stop.html") && !w.destroyed);

(async () => {
  const out = {};
  // 1. Only the dashboard may draw it.
  trusted = false;
  out.untrusted = handlers["desktopActing:show"](DASH, START);
  out.untrustedHide = handlers["desktopActing:hide"](DASH, "dact1");
  out.windowsAfterUntrusted = windows.length;
  trusted = true;
  // 2. A bad rectangle draws no border, but the Stop button and key come up
  // (H-15), and the daemon is told they are; its end lets them linger.
  out.badRect = handlers["desktopActing:show"](DASH, Object.assign({}, START, { id: "dact0", rect: [1, 2, "x", 4] }));
  out.windowsAfterBad = windows.length;
  out.borderAfterBad = !!border();
  out.stopAfterBad = !!stopWin();
  out.keysAfterBad = [...registeredKeys.keys()];
  out.toldAfterBad = requests.filter((r) => r.apiPath === "/desktop/acting/shown").map((r) => r.body);
  out.hiddenBad = handlers["desktopActing:hide"](DASH, "dact0");
  // 3. A real start: the border, the pointer, the words, the Stop button, the key.
  out.shown = handlers["desktopActing:show"](DASH, START);
  const b = border();
  out.border = b && { focusable: b.opts.focusable, skipTaskbar: b.opts.skipTaskbar, ignoreMouse: b.ignoreMouse,
    inactive: b.shownInactive, focused: b.focused, sandbox: b.opts.webPreferences.sandbox,
    nodeIntegration: b.opts.webPreferences.nodeIntegration, query: b.loaded.query,
    bounds: [b.opts.x, b.opts.y, b.opts.width, b.opts.height] };
  const s = stopWin();
  out.stop = s && { focusable: s.opts.focusable, ignoreMouse: s.ignoreMouse, inactive: s.shownInactive,
    focused: s.focused, sandbox: s.opts.webPreferences.sandbox, preload: s.opts.webPreferences.preload,
    query: s.loaded.query };
  out.keys = [...registeredKeys.keys()];
  out.told = requests.filter((r) => r.apiPath === "/desktop/acting/shown").map((r) => r.body);
  out.again = handlers["desktopActing:show"](DASH, START);  // two dashboard windows heard it
  out.toldAgain = requests.filter((r) => r.apiPath === "/desktop/acting/shown").length;
  out.windowsAfterAgain = windows.length;
  // 4. Its end takes the border away; the button and key linger, then go.
  out.hidden = handlers["desktopActing:hide"](DASH, "dact1");
  out.borderAfterEnd = !!border();
  out.stopAfterEnd = !!stopWin();
  out.keysAfterEnd = [...registeredKeys.keys()];
  advance(DESKTOP_ACTING_LINGER_MS - 1);
  out.stopBeforeLinger = !!stopWin();
  // 5. A next step during the linger keeps them up past it.
  handlers["desktopActing:show"](DASH, Object.assign({}, START, { id: "dact2" }));
  advance(DESKTOP_ACTING_LINGER_MS + 5);
  out.stopDuringStep = !!stopWin();
  out.keysDuringStep = [...registeredKeys.keys()];
  // 6. The key stops it: POST /desktop/stop naming no reply, the border goes.
  registeredKeys.get("Control+Alt+Escape")();
  out.requestsAfterKey = requests.filter((r) => r.apiPath === "/desktop/stop");
  out.borderAfterKey = !!border();
  await tick(); await tick();
  out.sentAfterKey = stopWin() ? stopWin().sent : null;
  advance(DESKTOP_ACTING_STOPPED_MS + 1);
  out.stopAfterStopped = !!stopWin();
  out.keysAfterStopped = [...registeredKeys.keys()];
  // 7. A press from another page is ignored; from the Stop button's own page it stops.
  requests.length = 0;
  handlers["desktopActing:show"](DASH, Object.assign({}, START, { id: "dact3" }));
  const b3 = border();
  const s3 = stopWin();
  handlers["desktopActing:stop"]({ sender: { id: "someone-else" } });
  handlers["desktopActing:stop"]({ sender: b3.webContents });
  const stops = () => requests.filter((r) => r.apiPath === "/desktop/stop");
  out.requestsFromOthers = stops().length;
  out.borderAfterOthers = !b3.destroyed;
  handlers["desktopActing:stop"]({ sender: s3.webContents });
  out.requestsFromButton = stops();
  daemonAnswers = false;
  handlers["desktopActing:show"](DASH, Object.assign({}, START, { id: "dact4" }));
  handlers["desktopActing:stop"]({ sender: stopWin().webContents });
  await tick(); await tick();
  out.sentWhenDown = stopWin() ? stopWin().sent.slice(-1) : null;
  daemonAnswers = true;
  advance(DESKTOP_ACTING_LINGER_MS + 1);
  out.stopAfterDown = !!stopWin();
  // 8. A lost end: the cap closes the border, the linger the rest.
  handlers["desktopActing:show"](DASH, Object.assign({}, START, { id: "dact5" }));
  advance(DESKTOP_OVERLAY_MAX_MS + 1);
  out.borderAfterCap = !!border();
  advance(DESKTOP_ACTING_LINGER_MS + 1);
  out.stopAfterCap = !!stopWin();
  out.keysAfterCap = [...registeredKeys.keys()];
  // 9. The first key taken by another app: the second is used.
  takenKeys = new Set(["Control+Alt+Escape"]);
  handlers["desktopActing:show"](DASH, Object.assign({}, START, { id: "dact6" }));
  out.keysWhenTaken = [...registeredKeys.keys()];
  out.stopKeyWords = stopWin().loaded.query;
  // 10. A pointer outside the window is not drawn.
  handlers["desktopActing:show"](DASH, Object.assign({}, START, { id: "dact7", point: [5000, 5000] }));
  out.outsidePoint = windows.filter((w) => w.loaded && w.loaded.file.endsWith("acting-border.html")).slice(-1)[0].loaded.query;
  out.ladder = DESKTOP_ACTING_STOP_LADDER;
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack || e); process.exitCode = 1; });
"""


@pytest.fixture(scope="module")
def run(tmp_path_factory: pytest.TempPathFactory) -> dict:
    script = tmp_path_factory.mktemp("leap35b") / "harness.js"
    script.write_text(_HARNESS % {"lifted": _lift()}, encoding="utf-8")
    proc = subprocess.run(  # noqa: S603 — node on our own file
        [shutil.which("node") or "node", str(script)], capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_only_the_dashboard_may_draw_it(run: dict) -> None:
    assert run["untrusted"] is None and run["untrustedHide"] is None
    assert run["windowsAfterUntrusted"] == 0


def test_a_rectangle_that_gives_no_bounds_still_brings_up_the_stop_button_and_key(run: dict) -> None:
    # H-15: Jarvis acting with no border it can place still has its Stop.
    assert run["badRect"] is True
    assert run["borderAfterBad"] is False and run["stopAfterBad"] is True and run["windowsAfterBad"] == 1
    assert run["keysAfterBad"] == ["Control+Alt+Escape"]
    assert run["toldAfterBad"] == [{"id": "dact0"}]
    assert run["hiddenBad"] is True


def test_the_daemon_is_told_once_the_stop_control_is_up_for_each_action(run: dict) -> None:
    assert run["told"] == [{"id": "dact0"}, {"id": "dact1"}]
    assert run["toldAgain"] == 2  # the same action heard twice is told once


def test_the_border_ignores_the_mouse_never_takes_the_focus_and_points_where_jarvis_acts(run: dict) -> None:
    b = run["border"]
    assert run["shown"] is True
    assert b["focusable"] is False and b["skipTaskbar"] is True and b["ignoreMouse"] is True
    assert b["inactive"] is True and b["focused"] is False
    assert b["sandbox"] is True and b["nodeIntegration"] is False
    assert b["bounds"] == [100, 200, 800, 600]
    # The pointer is the control's centre, inside the window's own corner.
    assert b["query"] == {"program": "Notes", "words": "Pressing Export", "px": "50", "py": "60"}
    assert run["again"] is True and run["windowsAfterAgain"] == 2  # one border, one Stop button
    assert "px" not in run["outsidePoint"] and "py" not in run["outsidePoint"]


def test_the_stop_button_takes_clicks_but_never_the_focus(run: dict) -> None:
    s = run["stop"]
    assert s["focusable"] is False and s["ignoreMouse"] is False
    assert s["inactive"] is True and s["focused"] is False
    assert s["sandbox"] is True and s["preload"].endswith("acting-stop-preload.js")
    assert s["query"] == {"key": "Ctrl+Alt+Esc"}


def test_the_stop_key_is_up_only_while_jarvis_acts_or_just_acted(run: dict) -> None:
    assert run["keys"] == ["Control+Alt+Escape"]
    assert run["hidden"] is True and run["borderAfterEnd"] is False
    assert run["stopAfterEnd"] is True and run["keysAfterEnd"] == ["Control+Alt+Escape"]
    assert run["stopBeforeLinger"] is True
    assert run["stopDuringStep"] is True and run["keysDuringStep"] == ["Control+Alt+Escape"]
    assert run["stopAfterStopped"] is False and run["keysAfterStopped"] == []
    assert run["keysWhenTaken"] == ["Control+Alt+F12"]
    assert run["stopKeyWords"] == {"key": "Ctrl+Alt+F12"}


def test_the_key_and_the_buttons_own_page_stop_it_through_the_daemon(run: dict) -> None:
    assert run["requestsAfterKey"] == [{"method": "POST", "apiPath": "/desktop/stop", "body": {}}]
    assert run["borderAfterKey"] is False
    assert run["sentAfterKey"] == [["desktopActing:result", True]]
    assert run["requestsFromOthers"] == 0 and run["borderAfterOthers"] is True
    assert run["requestsFromButton"] == [{"method": "POST", "apiPath": "/desktop/stop", "body": {}}]
    # The daemon did not hear it: the button says so, and still goes in time.
    assert run["sentWhenDown"] == [["desktopActing:result", False]]
    assert run["stopAfterDown"] is False


def test_nothing_is_left_behind_when_the_end_is_lost(run: dict) -> None:
    assert run["borderAfterCap"] is False
    assert run["stopAfterCap"] is False and run["keysAfterCap"] == []


def test_the_ladder_has_no_break_key_and_the_pages_ship() -> None:
    src = _read("main.js")
    assert 'const DESKTOP_ACTING_STOP_LADDER = ["Control+Alt+Escape", "Control+Alt+F12"];' in src
    files = json.loads(_read("package.json"))["build"]["files"]
    for name in ("acting-border.html", "acting-stop.html", "acting-stop-preload.js"):
        assert name in files, name
    for page in ("acting-border.html", "acting-stop.html"):
        text = _read(page)
        assert "Content-Security-Policy" in text and "default-src 'none'" in text
        assert "textContent" in text and "innerHTML" not in text
    stop_preload = _read("acting-stop-preload.js")
    assert 'ipcRenderer.send("desktopActing:stop")' in stop_preload
    assert stop_preload.count("ipcRenderer.") == 2  # say stop, hear the answer; nothing else
    preload = _read("preload.js")
    assert 'ipcRenderer.invoke("desktopActing:show"' in preload
    assert 'ipcRenderer.invoke("desktopActing:hide"' in preload
