"""Listen for "Hey Jarvis" (next leaps 37-c, R5.30, D-37.3).

Off until the user turns it on. While it is on, one hidden window in the
desktop app holds the microphone and the app's main process streams it to
Iron Jarvis's ``/voice/wake`` (a page loaded from the app's files could not:
its ``Origin: null`` is refused), where the
bundled offline model listens with a grammar of exactly two phrases, ``["hey
jarvis", "[unk]"]``; hearing the phrase opens Quick Ask listening, as the talk
key does. It pauses under Emergency stop (Iron Jarvis checks before anything
is built and again for every frame; the desktop app closes the microphone),
while the PC is locked and on battery below 20%. While it really listens the
tray is the microphone and says so. What it costs the processor is measured
and shown.

The model itself is never loaded here (it is not in the test install): a
stand-in ``vosk`` module records what the socket builds and says what a
recognizer would hear. The desktop halves (main.js and the listening page)
are LIFTED and run under node against stand-ins.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import types
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from iron_jarvis import voice_wake
from iron_jarvis.core.config import Config, is_secret_config_key
from iron_jarvis.daemon.app import create_app
from iron_jarvis.settings import schema
from tests.test_desktop_idle_v1333 import _decl, _lift, _run, _src, requires_node

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


# ---------------------------------------------------------------------------
# A stand-in for the offline model: each frame says what a recognizer hears
# ---------------------------------------------------------------------------


class _Rec:
    """A recognizer stand-in. A frame ``b"P<text>"`` is a partial result and
    ``b"F<text>"`` a final one, holding <text>."""

    made: list[tuple] = []
    #: text -> a moment that happens WHILE that frame is decoded (on the
    #: socket's own worker thread, in frame order): the test never races the
    #: socket by changing things from outside between two frames.
    hooks: dict = {}

    def __init__(self, model, rate, grammar) -> None:
        _Rec.made.append((model, rate, grammar))
        self.text = ""
        self.resets = 0

    def AcceptWaveform(self, pcm: bytes) -> bool:  # noqa: N802 — vosk's name
        self.text = pcm[1:].decode("utf-8")
        hook = _Rec.hooks.get(self.text)
        if hook:
            hook()
        return pcm[:1] == b"F"

    def Result(self) -> str:  # noqa: N802
        return json.dumps({"text": self.text})

    def PartialResult(self) -> str:  # noqa: N802
        return json.dumps({"partial": self.text})

    def Reset(self) -> None:  # noqa: N802
        self.resets += 1


@pytest.fixture
def wake_app(tmp_path, monkeypatch):
    """The app with the stand-in model, a fresh meter on a hand clock, and a
    record of what ran in worker threads."""
    monkeypatch.delenv("IRONJARVIS_TOKEN", raising=False)
    monkeypatch.delenv("IRONJARVIS_VOSK_MODEL", raising=False)
    _Rec.made = []
    _Rec.hooks = {}
    monkeypatch.setitem(sys.modules, "vosk", types.SimpleNamespace(KaldiRecognizer=_Rec))
    clock = {"t": 1000.0}
    monkeypatch.setattr(voice_wake, "now", lambda: clock["t"])
    meter = voice_wake.WakeMeter(clock=lambda: clock["t"], cores=4)
    monkeypatch.setattr(voice_wake, "METER", meter)
    threads: list[str] = []
    real_to_thread = asyncio.to_thread

    async def to_thread(fn, *a, **kw):
        threads.append(getattr(fn, "__name__", repr(fn)))
        return await real_to_thread(fn, *a, **kw)

    monkeypatch.setattr(asyncio, "to_thread", to_thread)
    app = create_app(str(tmp_path / "root"))
    loads: list[int] = []
    model = object()

    def fake_model():
        loads.append(1)
        return model

    fake_model.__name__ = "_vosk_model"
    monkeypatch.setattr(app.state.d, "_vosk_model", fake_model)
    return types.SimpleNamespace(
        app=app,
        client=TestClient(app),
        config=app.state.platform.config,
        clock=clock,
        meter=meter,
        threads=threads,
        loads=loads,
        model=model,
    )


# ---------------------------------------------------------------------------
# Off by default
# ---------------------------------------------------------------------------


def test_it_is_off_by_default_and_asks_before_it_goes_on(tmp_path):
    assert Config(home=tmp_path, project_root=tmp_path).wake_word is False
    for v in ("yes", 1, "true"):
        assert Config(home=tmp_path, project_root=tmp_path, wake_word=v).wake_word is False
    d = schema.get("wake_word")
    assert d.type == "bool" and d.section == "Voice"
    assert d.label == 'Voice: listen for "Hey Jarvis"'
    assert not is_secret_config_key(d.key)  # a secret has no Undo
    assert d.tier_for(True) == "ask-floor" and d.tier_for(False) == "allow"
    # The help says the costly parts plainly: the microphone stays open, the
    # tray says so, it pauses, and nothing is kept.
    for words in ("microphone stays open", "tray", "Emergency stop", "battery below 20%", "nothing is kept"):
        assert words in d.help


def test_while_off_the_socket_refuses_and_builds_nothing(wake_app):
    w = wake_app
    assert w.config.wake_word is False
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"paused": "off"}
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    # No model loaded, no recognizer built, nothing measured.
    assert w.loads == [] and _Rec.made == []
    st = w.client.get("/voice/wake/status").json()
    assert st == {"on": False, "paused": "", "listening": False, "cpu_percent": None, "measured_seconds": 0.0}


def test_a_socket_without_the_token_is_refused(wake_app, monkeypatch):
    w = wake_app
    w.config.wake_word = True
    monkeypatch.setenv("IRONJARVIS_TOKEN", "wake-test-token")
    with pytest.raises(WebSocketDisconnect) as no:
        with w.client.websocket_connect("/voice/wake") as ws:
            ws.receive_json()
    assert no.value.code == 1008
    assert w.loads == [] and _Rec.made == []


def test_a_page_opened_from_a_file_cannot_open_the_socket_so_the_desktop_app_holds_it(wake_app):
    """Why the socket is the desktop app's main process's, not the hidden
    page's: a page loaded from the app's files sends ``Origin: null`` (an
    opaque origin), which Iron Jarvis's origin guard refuses on every socket.
    The main process's own WebSocket sends no Origin at all, which it lets
    through (the token still applies)."""
    w = wake_app
    w.config.wake_word = True
    for origin in ("null", "file://"):
        with pytest.raises(WebSocketDisconnect) as no:
            with w.client.websocket_connect("/voice/wake", headers={"origin": origin}) as ws:
                ws.receive_json()
        assert no.value.code == 1008
    assert w.loads == [] and _Rec.made == []
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"ready": True}
    # And the page never tries: it opens no socket, and its rules allow none.
    page = _read("desktop/wake-page.js")
    assert "WebSocket" not in page and "?token" not in page and "ws://" not in page
    html = _read("desktop/wake.html")
    assert "connect-src" not in html and "default-src 'none'" in html


# ---------------------------------------------------------------------------
# The grammar is the two phrases; the phrase wakes; Emergency stop pauses
# ---------------------------------------------------------------------------


def test_the_grammar_is_the_two_phrases_and_nothing_else():
    assert voice_wake.WAKE_GRAMMAR == ("hey jarvis", "[unk]")
    assert json.loads(voice_wake.grammar_json()) == ["hey jarvis", "[unk]"]
    # The phrase is heard only as "hey" then "jarvis".
    assert voice_wake.heard_wake("hey jarvis") is True
    assert voice_wake.heard_wake("[unk] hey jarvis [unk]") is True
    assert voice_wake.heard_wake("Hey Jarvis") is True
    for not_it in ("", "[unk]", "hey [unk]", "jarvis hey", "hey", "jarvis", None):
        assert voice_wake.heard_wake(not_it) is False


def test_the_socket_listens_with_the_grammar_wakes_on_the_phrase_and_pauses_under_emergency_stop(wake_app):
    w = wake_app
    w.config.wake_word = True
    # 1. Anything that is not the phrase, then Emergency stop mid-stream
    # (engaged while the last of those frames is decoded): the first word
    # back is the pause (nothing woke), and the socket closes.
    _Rec.hooks["[unk] [unk]"] = lambda: setattr(w.config, "autonomy_kill_switch", True)
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"ready": True}
        assert _Rec.made == [(w.model, 16000, '["hey jarvis", "[unk]"]')]
        ws.send_bytes(b"P[unk]")
        ws.send_bytes(b"Phey [unk]")
        ws.send_text("not audio")
        ws.send_bytes(b"P" + b"x" * voice_wake.MAX_FRAME_BYTES)  # too big: dropped unread
        ws.send_bytes(b"")
        ws.send_bytes(b"F[unk] [unk]")
        ws.send_bytes(b"Phey jarvis")  # after the stop: never decoded
        assert ws.receive_json() == {"paused": "emergency_stop"}
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert w.threads.count("feed") == 3
    # 2. Emergency stop engaged before it starts: refused before anything is built.
    loads, made = len(w.loads), len(_Rec.made)
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"paused": "emergency_stop"}
    assert len(w.loads) == loads and len(_Rec.made) == made
    # 3. Released: the phrase wakes, once per 3 seconds. The clock moves on
    # while the third frame is decoded, so the second is surely inside the
    # cooldown and the third surely past it.
    w.config.autonomy_kill_switch = False
    _Rec.hooks["[unk] hey jarvis"] = lambda: w.clock.__setitem__("t", w.clock["t"] + voice_wake.COOLDOWN_S)
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"ready": True}
        ws.send_bytes(b"Phey jarvis")
        assert ws.receive_json() == {"wake": True}
        w.clock["t"] += 1.0  # the socket waits for the next frame meanwhile
        ws.send_bytes(b"Fhey jarvis")  # inside the cooldown: not said again
        ws.send_bytes(b"F[unk] hey jarvis")
        assert ws.receive_json() == {"wake": True}
        # Turned off mid-stream: the next frame says so and it closes.
        w.config.wake_word = False
        ws.send_bytes(b"P[unk]")
        assert ws.receive_json() == {"paused": "off"}
    assert _Rec.made[-1][2] == '["hey jarvis", "[unk]"]'
    # The model, the recognizer and every decode ran in worker threads.
    assert {"_vosk_model", "recognizer", "feed"} <= set(w.threads)
    # 3 frames decoded in the first stream, 3 in the third (never the frames
    # after a pause).
    assert w.threads.count("feed") == 3 + 3


def test_no_model_is_an_honest_error_not_a_crash(wake_app, monkeypatch):
    w = wake_app
    w.config.wake_word = True
    monkeypatch.setattr(w.app.state.d, "_vosk_model", lambda: None)
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"error": "offline speech model not available"}
    assert _Rec.made == []


# ---------------------------------------------------------------------------
# What it costs, measured
# ---------------------------------------------------------------------------


def test_the_processor_share_is_measured_over_the_last_minute_of_listening():
    t = {"now": 100.0}
    m = voice_wake.WakeMeter(clock=lambda: t["now"], cores=2)
    assert m.snapshot() == {"listening": False, "cpu_percent": None, "measured_seconds": 0.0}
    m.started()
    t["now"] = 110.0
    m.add(0.2)
    m.add(0.1)
    # 0.3 processor seconds over 10 seconds, on 2 cores: 1.5% of the PC.
    assert m.snapshot() == {"listening": True, "cpu_percent": 1.5, "measured_seconds": 10.0}
    # Over a minute, only the last minute counts.
    t["now"] = 200.0
    m.add(0.6)
    assert m.snapshot() == {"listening": True, "cpu_percent": 0.5, "measured_seconds": 60.0}
    m.ended()
    assert m.snapshot()["listening"] is False
    # A fresh listen is measured from its own start, never against an old one.
    t["now"] = 300.0
    m.started()
    assert m.snapshot()["cpu_percent"] is None


def test_the_status_shows_the_share_while_it_listens(wake_app):
    w = wake_app
    w.config.wake_word = True
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"ready": True}
        ws.send_bytes(b"P[unk]")
        ws.send_bytes(b"P[unk]")
        ws.send_bytes(b"Phey jarvis")
        assert ws.receive_json() == {"wake": True}  # all three decoded
        w.clock["t"] += 5  # five seconds of listening
        st = w.client.get("/voice/wake/status").json()
        assert st["on"] is True and st["paused"] == "" and st["listening"] is True
        assert isinstance(st["cpu_percent"], float) and st["cpu_percent"] >= 0
        assert st["measured_seconds"] == 5.0
    w.config.autonomy_kill_switch = True
    assert w.client.get("/voice/wake/status").json()["paused"] == "emergency_stop"


def test_turning_it_on_in_settings_reaches_the_socket_and_undo_turns_it_off(wake_app):
    w = wake_app
    res = w.client.put("/settings/values", json={"values": {"wake_word": True}})
    assert res.status_code == 200, res.text
    assert w.config.wake_word is True
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"ready": True}
    undo = w.client.post(f"/undo/{res.json()['action_id']}")
    assert undo.status_code == 200, undo.text
    assert w.config.wake_word is False
    with w.client.websocket_connect("/voice/wake") as ws:
        assert ws.receive_json() == {"paused": "off"}


# ---------------------------------------------------------------------------
# The desktop app: one hidden window while it is on, paused when it must be,
# and the tray says so exactly while its microphone is open
# ---------------------------------------------------------------------------

_SHELL = """
const fs = require("fs");
const HOME = process.argv[2];
const path = require("path").posix;
// The shipped functions read `__dirname` (the app's folder): "D" here, as a
// parameter (a top-level `const __dirname` would make node read this file as
// an ES module, where `require` does not exist).
(function (__dirname) {
const DAEMON_PORT = 18787;
let authToken = "wake-test-token";
const built = [];
class FakeContents {
  constructor() { this.handlers = {}; this.sent = []; this.id = Math.random(); }
  on(ev, fn) { (this.handlers[ev] = this.handlers[ev] || []).push(fn); }
  emit(ev, ...a) { for (const fn of [...(this.handlers[ev] || [])]) fn(...a); }
  setWindowOpenHandler(fn) { this.openHandler = fn; }
  send(ch, p) { this.sent.push([ch, p]); }
}
class BrowserWindow {
  constructor(opts) { this.opts = opts; this.handlers = {}; this.destroyed = false; this.files = []; this.webContents = new FakeContents(); built.push(this); }
  on(ev, fn) { (this.handlers[ev] = this.handlers[ev] || []).push(fn); }
  emit(ev, ...a) { for (const fn of [...(this.handlers[ev] || [])]) fn(...a); }
  isDestroyed() { return this.destroyed; }
  destroy() { if (this.destroyed) return; this.destroyed = true; this.emit("closed"); }
  loadFile(f) { this.files.push(f); }
}
// Iron Jarvis's socket, as the main process's own WebSocket (a stand-in).
const sockets = [];
class WebSocket {
  constructor(url) { this.url = url; this.sent = []; this.closed = 0; sockets.push(this); }
  send(b) { this.sent.push(b.byteLength); }
  close() { this.closed += 1; }
}
const tips = [];
const images = [];
let tray = { setToolTip(t) { tips.push(t); }, setImage(img) { images.push(img.p); } };
const nativeImage = {
  createFromPath(p) { return { p, isEmpty() { return false; } }; },
  createEmpty() { return { p: "", isEmpty() { return true; } }; },
};
function quickTrayReady() { return nativeImage.createEmpty(); }
let presses = 0;
function pressTalkKey() { presses += 1; return "open"; }
const holds = [];
function applyTalkHold(on) { holds.push(on); return false; }
function desktopLog() {}
function updateChannelHome() { return HOME; }
function globalConfigFile() { return ""; }
const intervals = [];
function setInterval(fn, ms) { const t = { fn, ms, unref() { this.unrefd = true; } }; intervals.push(t); return t; }
// The system's lock as getSystemIdleState says it ("throw": the read fails).
const powerMonitor = {
  h: {}, idle: "active", reads: 0, threshold: null,
  on(ev, fn) { this.h[ev] = fn; },
  getSystemIdleState(t) { this.reads += 1; this.threshold = t; if (this.idle === "throw") throw new Error("no reading"); return this.idle; },
};
// No process figures here (the listening window's share is run on its own).
const app = { getAppMetrics() { return []; } };
__LIFTED__
// Steps 1-12 run on a system whose lock this shell hears (Windows); step 13
// on Linux, where it cannot.
wakeState.platform = "win32";
trayImageBase = { p: "TRAY", isEmpty() { return false; } };
keepTrayTip(tray);
tray.setToolTip("Iron Jarvis — running");
const write = (t) => fs.writeFileSync(path.join(HOME, "config.toml"), t);
const sign = () => ({ tip: tips[tips.length - 1], img: images.length ? images[images.length - 1] : "none" });
const runs = (win) => win.webContents.sent.filter(([c]) => c === "wake:run").map(([, p]) => p);
const lastRun = (win) => runs(win).slice(-1)[0];
const from = (win) => ({ sender: win.webContents });
const other = { sender: { id: "someone-else" } };
const say = (ws, m, now) => wakeSocketSaid(ws, JSON.stringify(m), now);
const frame = (n) => new Uint8Array(n);
const out = {};
// 1. Never turned on: no window, no socket, the tray as it was.
write("other = 1\\n");
installVoiceSwitches();
installVoiceSwitches();
out.off = { built: built.length, sockets: sockets.length, wanted: wakeState.wanted, sign: sign(), state: voiceSwitchState().wakeWord,
            intervals: intervals.map((t) => [t.ms, !!t.unrefd]), lockWatched: typeof powerMonitor.h["lock-screen"], holds: holds.slice() };
// 2. Turned on: ONE hidden window on the app's own page, and ONE socket to
// Iron Jarvis opened HERE; the page is told to listen only once it is ready.
write("wake_word = true\\n");
syncVoiceSwitches();
syncVoiceSwitches();
const win = built[0];
out.on = { built: built.length, opts: win.opts, files: win.files, runsBeforeLoad: runs(win).length,
           sockets: sockets.length, url: sockets[0] && sockets[0].url, binary: sockets[0] && sockets[0].binaryType };
let prevented = 0;
win.webContents.emit("will-navigate", { preventDefault() { prevented += 1; } }, "https://example.com/");
out.navPrevented = prevented;
out.popup = win.webContents.openHandler({ url: "https://example.com/" });
win.webContents.emit("did-finish-load");
out.runBeforeReady = lastRun(win);
out.stateBeforeReady = voiceSwitchState().wakeWord;
out.saidReady = say(sockets[0], { ready: true });
out.runAfterReady = lastRun(win);
// A word from a socket that is not the live one does nothing.
out.staleSaid = say({}, { ready: true });
// The tray is unchanged until the page says its microphone is really open,
// and no frame is passed on before it is.
out.signBeforeMic = sign();
out.frameBeforeMic = wakeFrame(from(win), frame(8192));
out.reportOther = wakeReport(other, { mic: true });
out.signAfterOther = sign();
wakeReport(from(win), { mic: true });
out.signListening = sign();
out.stateListening = voiceSwitchState().wakeWord;
// 3. Frames: only the listening window's, never empty, never more than a second.
out.frames = [wakeFrame(from(win), frame(8192)), wakeFrame(other, frame(8192)), wakeFrame(from(win), frame(40000)),
              wakeFrame(from(win), frame(0)), wakeFrame(from(win), null)];
out.sent = sockets[0].sent.slice();
// 4. The phrase heard (Iron Jarvis says so): a press of the talk key, once
// per 3 seconds, never while the talk key already listens, never from a
// socket that is not the live one; through the socket's own message handler too.
out.heard = [say(sockets[0], { wake: true }, 50000), say(sockets[0], { wake: true }, 51000), say({}, { wake: true }, 60000)];
quickListenWanted = true;
out.heardWhileTalking = say(sockets[0], { wake: true }, 60000);
quickListenWanted = false;
out.heardAgain = say(sockets[0], { wake: true }, 60000);
wakeState.heardAt = 0;
sockets[0].onmessage({ data: JSON.stringify({ wake: true }) });
out.presses = presses;
wakeState.heardAt = 0;
// 4b. The socket ready, but the page says its microphone could not open: the
// phrase (whatever the socket says) is no press.
wakeReport(from(win), { mic: false, why: "no-mic" });
out.heardNoMic = say(sockets[0], { wake: true }, 70000);
out.pressesNoMic = presses;
out.stateNoMic = voiceSwitchState().wakeWord;
wakeReport(from(win), { mic: true });
wakeState.heardAt = 0;
// 5. The PC locked: paused, the socket closed, the page told to stop; no
// frame is passed on and the phrase does nothing. Unlocked: a new socket,
// and the page listens again once it is ready.
powerMonitor.idle = "locked";
powerMonitor.h["lock-screen"]();
out.runLocked = lastRun(win);
out.lockedClosed = sockets[0].closed;
out.frameLocked = wakeFrame(from(win), frame(8192));
out.heardLocked = say(sockets[0], { wake: true }, 90000);
wakeReport(from(win), { mic: false, why: "" });
out.signLocked = sign();
out.stateLocked = voiceSwitchState().wakeWord;
powerMonitor.idle = "active";
powerMonitor.h["unlock-screen"]();
out.runUnlocked = lastRun(win);
out.socketsUnlocked = sockets.length;
say(sockets[1], { ready: true });
out.runUnlockedReady = lastRun(win);
// 6. On battery below 20%: paused; above it, or charging, or not known: it listens.
out.batteryOther = wakeBattery(other, { charging: false, level: 0.1 });
wakeBattery(from(win), { charging: false, level: 0.15 });
out.runLow = lastRun(win);
out.lowClosed = sockets[1].closed;
out.stateLow = voiceSwitchState().wakeWord;
wakeBattery(from(win), { charging: false, level: 0.5 });
say(sockets[2], { ready: true });
out.runHalf = lastRun(win);
wakeBattery(from(win), { charging: true, level: 0.05 });
out.runCharging = lastRun(win);
wakeBattery(from(win), { level: "unknown" });
out.runUnknown = lastRun(win);
out.socketsBattery = sockets.length;
// 7. Emergency stop: paused, whatever else holds.
wakeReport(from(win), { mic: true });
write("wake_word = true\\nautonomy_kill_switch = true\\n");
syncVoiceSwitches();
out.runEmergency = lastRun(win);
out.emergencyClosed = sockets[2].closed;
out.heardEmergency = wakeHeard(200000);
wakeReport(from(win), { mic: false, why: "" });
out.stateEmergency = voiceSwitchState().wakeWord;
out.signEmergency = sign();
// 8. Iron Jarvis's own word: it pauses (Emergency stop it knows of), or has
// no speech model: the socket closes, the page is told, and it is not tried
// again before its wait.
write("wake_word = true\\n");
syncVoiceSwitches();
const s3 = sockets[3];
say(s3, { ready: true });
wakeReport(from(win), { mic: true });
out.saidPaused = say(s3, { paused: "emergency_stop" }, 1000);
out.runServerPaused = lastRun(win);
out.serverPausedClosed = s3.closed;
out.retryPaused = wakeState.retryAt;
wakeReport(from(win), { mic: false, why: "" });
out.stateServerPaused = voiceSwitchState().wakeWord;
wakeState.retryAt = 0;
syncVoiceSwitches();
const s4 = sockets[4];
out.saidNoModel = say(s4, { error: "offline speech model not available" }, 1000);
out.runNoModel = lastRun(win);
out.retryNoModel = wakeState.retryAt;
out.stateNoModel = voiceSwitchState().wakeWord;
out.openInWait = openWakeSocket(30000);
out.openAfterWait = openWakeSocket(61001);
// 9. The socket lost (Iron Jarvis restarting): the page is told to stop at
// once, and it waits before trying again.
const s5 = sockets[5];
say(s5, { ready: true });
out.runBeforeLost = lastRun(win);
const before = sockets.length;
s5.onclose();
out.runLost = lastRun(win);
out.stateLost = voiceSwitchState().wakeWord;
syncVoiceSwitches();
out.reopenedAtOnce = sockets.length - before;
// 10. The talk key's sign stays in front while its microphone is open.
wakeState.retryAt = 0;
syncVoiceSwitches();
say(sockets[sockets.length - 1], { ready: true });
wakeReport(from(win), { mic: true });
listeningSignOn = true;
out.wordsTalking = trayWordsNow();
listeningSignOn = false;
// 11. Turned off: the window, the socket, the microphone and the sign go.
const last = sockets[sockets.length - 1];
write("wake_word = false\\n");
syncVoiceSwitches();
out.offAgain = { destroyed: win.destroyed, wakeWin: wakeWin === null, socketClosed: last.closed, sign: sign(),
                 state: voiceSwitchState().wakeWord, frame: wakeFrame(from(win), frame(8192)), heard: wakeHeard(900000),
                 socketsAfterOff: sockets.length };
syncVoiceSwitches();
out.offAgain.socketsLater = sockets.length;
// 12. A window that keeps crashing is not built again until the setting
// changes. Each one listening (its socket ready, its microphone open) when
// it crashes: the socket closes with it, and at the cap nothing stays open
// and it says it stopped.
write("wake_word = true\\n");
const firstCrashSocket = sockets.length;
for (let i = 0; i < 5; i++) {
  syncVoiceSwitches();
  const w = built[built.length - 1];
  if (w.destroyed) continue;
  w.webContents.emit("did-finish-load");
  if (wakeSocket) say(wakeSocket, { ready: true });
  wakeReport(from(w), { mic: true });
  out.crashListening = (out.crashListening || 0) + (voiceSwitchState().wakeWord.listening ? 1 : 0);
  w.webContents.emit("render-process-gone", {}, { reason: "crashed" });
  out.crashSocketGone = (out.crashSocketGone || 0) + (wakeSocket === null ? 1 : 0);
}
out.crashBuilt = built.length;
out.crashSockets = sockets.length - firstCrashSocket;
out.crashOpen = sockets.slice(firstCrashSocket).filter((s) => s.closed === 0).length;
out.crashWakeSocket = wakeSocket === null;
out.crashState = voiceSwitchState().wakeWord;
out.crashSign = sign();
out.crashHeard = wakeHeard(5000000);
out.crashOpenNow = openWakeSocket(6000000);
write("wake_word = false\\n");
syncVoiceSwitches();
write("wake_word = true\\n");
syncVoiceSwitches();
out.afterReset = built.length;
out.afterResetState = voiceSwitchState().wakeWord;
// 13. Linux: this shell cannot hear the PC lock there, so it never listens:
// the window and the socket go, none is opened again, the phrase is no press
// even with a microphone said open, and Settings is told why.
const linuxBuilt = built.length;
const linuxSockets = sockets.length;
const linuxWin = built[built.length - 1];
const lockReadsLinux = powerMonitor.reads;
wakeState.platform = "linux";
syncVoiceSwitches();
syncVoiceSwitches();
const pressesLinux = presses;
wakeState.mic = true;
wakeState.heardAt = 0;
out.linux = { destroyed: linuxWin.destroyed, wakeWin: wakeWin === null, socket: wakeSocket === null,
              built: built.length - linuxBuilt, sockets: sockets.length - linuxSockets,
              heard: wakeHeard(7000000), open: openWakeSocket(7000000), presses: presses - pressesLinux,
              sign: (wakeState.mic = false, setWakeMic(false), sign()), state: voiceSwitchState().wakeWord };
// The lock events never arrive there, and the lock is not read; the phrase
// from a socket never opened is nothing.
out.linux.lockReads = powerMonitor.reads - lockReadsLinux;
out.linux.saidStale = say(sockets[sockets.length - 1], { wake: true }, 8000000);
console.log(JSON.stringify(out));
})("D");
"""

# The same stand-ins, for a run of its own (the steps above start with it off).
_SHELL_HEAD = _SHELL.split("// 1. Never turned on:")[0]
_SHELL_TAIL = 'console.log(JSON.stringify(out));\n})("D");\n'

# The app STARTS at a PC that is already locked, with "Hey Jarvis" on: no lock
# event ever comes (an update that installed itself overnight restarts it
# there). The lock is read from the system on every read of the settings.
_LOCKED_AT_START = """
powerMonitor.idle = "locked";
write("wake_word = true\\n");
installVoiceSwitches();
const win = built[0];
win.webContents.emit("did-finish-load");
out.start = { reads: powerMonitor.reads, threshold: powerMonitor.threshold, built: built.length, sockets: sockets.length,
              run: lastRun(win), state: voiceSwitchState().wakeWord };
// A page that says its microphone is open anyway: nothing passes, the phrase is no press.
wakeReport(from(win), { mic: true });
out.start.heard = wakeHeard(50000);
out.start.frame = wakeFrame(from(win), frame(8192));
out.start.presses = presses;
wakeReport(from(win), { mic: false, why: "" });
// Still locked at the next read: still nothing.
syncVoiceSwitches();
out.stillLocked = { sockets: sockets.length, run: lastRun(win) };
// Unlocked with no event (one missed): the next read opens the socket, and
// the page listens once it is ready.
powerMonitor.idle = "active";
syncVoiceSwitches();
out.unlocked = { sockets: sockets.length, run: lastRun(win) };
say(sockets[0], { ready: true });
out.unlockedReady = lastRun(win);
// Away but not locked ("idle"): it keeps listening.
powerMonitor.idle = "idle";
syncVoiceSwitches();
out.idle = { run: lastRun(win), closed: sockets[0].closed };
// Locked with the event missed: the next read pauses it and closes the socket.
powerMonitor.idle = "locked";
syncVoiceSwitches();
out.lockedMissed = { run: lastRun(win), closed: sockets[0].closed, state: voiceSwitchState().wakeWord };
// No reading ("unknown", or the read failing): what was last known stands.
powerMonitor.idle = "unknown";
syncVoiceSwitches();
out.unknownLocked = lastRun(win);
powerMonitor.idle = "throw";
syncVoiceSwitches();
out.throwLocked = lastRun(win);
// The unlock event still counts, and "unknown" then keeps it unlocked.
powerMonitor.h["unlock-screen"]();
out.eventUnlocked = { sockets: sockets.length, run: lastRun(win) };
powerMonitor.idle = "unknown";
syncVoiceSwitches();
out.unknownUnlocked = { sockets: sockets.length, closed: sockets[1].closed };
// While it is off, the lock is never read.
const readsOff = powerMonitor.reads;
write("wake_word = false\\n");
syncVoiceSwitches();
syncVoiceSwitches();
syncVoiceSwitches();
out.readsOff = powerMonitor.reads - readsOff;
"""


def _shell_lifted() -> str:
    return "\n".join(
        [
            _decl("TALK_HOLD_SETTING"),
            _decl("WAKE_WORD_SETTING"),
            _decl("EMERGENCY_STOP_SETTING"),
            _decl("DESKTOP_SWITCHES_POLL_MS"),
            _decl("holdState"),
            _decl("WAKE_TRAY_LINE"),
            _decl("WAKE_LOW_BATTERY"),
            _decl("WAKE_COOLDOWN_MS"),
            _decl("WAKE_CRASHES_MAX"),
            _decl("WAKE_PAGE_WHY"),
            _decl("WAKE_LOCK_PLATFORMS"),
            _decl("WAKE_FRAME_MAX"),
            _decl("WAKE_SOCKET_RETRY_MS"),
            _decl("WAKE_NO_MODEL_RETRY_MS"),
            _decl("wakeState"),
            _decl("WAKE_CPU_WINDOW_MS"),
            _decl("wakeCpu"),
            _decl("wakeWin"),
            _decl("wakeSocket"),
            _decl("_voiceSwitchesTimer"),
            _decl("LISTENING_TRAY_TIP"),
            _decl("quickListenWanted"),
            _decl("quickListenActive"),
            _decl("quickMicOpen"),
            _decl("listeningSignOn"),
            _decl("trayTipBase"),
            _decl("_trayTipRaw"),
            _decl("trayImageBase"),
            _decl("_listeningBadge"),
            _decl("QUICK_READY_WORDS"),
            _decl("quickDotOn"),
            _lift("function desktopSwitchSetting("),
            _lift("function readVoiceSwitches("),
            _lift("function wakePauseWhy("),
            _lift("function wakeSignOn("),
            _lift("function liveWake("),
            _lift("function isFromWake("),
            _lift("function redrawTraySign("),
            _lift("function setWakeMic("),
            _lift("function wakeCpuCores("),
            _lift("function wakeWindowCpu("),
            _lift("function sampleWakeCpu("),
            _lift("function wakeCpuShare("),
            _lift("function openWakeSocket("),
            _lift("function wakeSocketSaid("),
            _lift("function wakeSocketClosed("),
            _lift("function closeWakeSocket("),
            _lift("function tellWake("),
            _lift("function wakeGone("),
            _lift("function ensureWakeWindow("),
            _lift("function closeWakeWindow("),
            _lift("function applyWakeWord("),
            _lift("function lockedNow("),
            _lift("function wakeFrame("),
            _lift("function wakeReport("),
            _lift("function wakeBattery("),
            _lift("function wakeHeard("),
            _lift("function voiceSwitchState("),
            _lift("function syncVoiceSwitches("),
            _lift("function installVoiceSwitches("),
            _lift("function listeningBadge("),
            _lift("function trayWordsNow("),
            _lift("function trayPictureNow("),
            _lift("function keepTrayTip("),
        ]
    )


@requires_node
def test_the_desktop_app_listens_only_while_on_pauses_when_it_must_and_the_tray_says_so(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    f = tmp_path / "shell.js"
    f.write_text(_SHELL.replace("__LIFTED__", _shell_lifted()), encoding="utf-8")
    proc = subprocess.run(["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    running = "Iron Jarvis — running"
    listening = running + '\nListening for "Hey Jarvis"'
    badge = "D/assets/listening-badge.png"
    listen = {"run": True, "why": None}
    # 1. Off by default: no window, no socket, the tray as it was, one 15-second read.
    assert out["off"]["built"] == 0 and out["off"]["sockets"] == 0 and out["off"]["wanted"] is False
    assert out["off"]["sign"] == {"tip": running, "img": "none"}
    assert out["off"]["state"] == {"on": False, "listening": False, "why": None, "cpu": None}
    assert out["off"]["intervals"] == [[15000, True]]
    assert out["off"]["lockWatched"] == "function"
    assert out["off"]["holds"] == [False]
    # 2. On: one hidden window that never shows, takes no focus, has no
    # taskbar button, keeps hearing while hidden, and loads only its page;
    # ONE socket, opened by the main process with the token.
    on = out["on"]
    assert on["built"] == 1
    o = on["opts"]
    assert o["show"] is False and o["skipTaskbar"] is True and o["focusable"] is False
    wp = o["webPreferences"]
    assert wp["preload"] == "D/wake-preload.js"
    assert wp["contextIsolation"] is True and wp["nodeIntegration"] is False and wp["sandbox"] is True
    assert wp["backgroundThrottling"] is False
    assert on["files"] == ["D/wake.html"]
    assert on["sockets"] == 1 and on["binary"] == "arraybuffer"
    assert on["url"] == "ws://127.0.0.1:18787/voice/wake?token=wake-test-token"
    assert out["navPrevented"] == 1 and out["popup"] == {"action": "deny"}
    assert on["runsBeforeLoad"] == 0
    # Loaded but the socket not yet ready: the page is told to wait.
    assert out["runBeforeReady"] == {"run": False, "why": "starting"}
    assert out["stateBeforeReady"] == {"on": True, "listening": False, "why": None, "cpu": None}
    assert out["saidReady"] == "ready" and out["runAfterReady"] == listen
    assert out["staleSaid"] is None
    # The tray says it listens exactly while the page's microphone is open.
    assert out["signBeforeMic"] == {"tip": running, "img": "none"}
    assert out["frameBeforeMic"] is False
    assert out["reportOther"] is False and out["signAfterOther"] == out["signBeforeMic"]
    assert out["signListening"] == {"tip": listening, "img": badge}
    assert out["stateListening"] == {"on": True, "listening": True, "why": None, "cpu": None}
    # 3. Only the listening window's frames, at most a second each, reach Iron Jarvis.
    assert out["frames"] == [True, False, False, False, False]
    assert out["sent"] == [8192]
    # 4. Heard: a press, once per 3 seconds, not while talking, not from a dead socket.
    assert out["heard"] == ["pressed", "ignored", None]
    assert out["heardWhileTalking"] == "ignored" and out["heardAgain"] == "pressed"
    assert out["presses"] == 3
    # 4b. The page's microphone not open: the phrase is no press.
    assert out["heardNoMic"] == "ignored" and out["pressesNoMic"] == 3
    assert out["stateNoMic"] == {"on": True, "listening": False, "why": "no-mic", "cpu": None}
    # 5. Locked: paused, socket closed, deaf; the sign goes once the microphone closes.
    assert out["runLocked"] == {"run": False, "why": "locked"}
    assert out["lockedClosed"] == 1
    assert out["frameLocked"] is False
    assert out["heardLocked"] is None
    assert out["signLocked"] == {"tip": running, "img": "TRAY"}
    assert out["stateLocked"] == {"on": True, "listening": False, "why": "locked", "cpu": None}
    assert out["runUnlocked"] == {"run": False, "why": "starting"}
    assert out["socketsUnlocked"] == 2
    assert out["runUnlockedReady"] == listen
    # 6. Battery below 20%: paused; otherwise it listens.
    assert out["batteryOther"] is False
    assert out["runLow"] == {"run": False, "why": "battery"}
    assert out["lowClosed"] == 1
    assert out["stateLow"]["why"] == "battery"
    assert out["runHalf"] == listen
    assert out["runCharging"] == listen and out["runUnknown"] == listen
    assert out["socketsBattery"] == 3  # charging or unknown keeps the same socket
    # 7. Emergency stop: paused and deaf.
    assert out["runEmergency"] == {"run": False, "why": "emergency"}
    assert out["emergencyClosed"] == 1
    assert out["heardEmergency"] is False
    assert out["stateEmergency"] == {"on": True, "listening": False, "why": "emergency", "cpu": None}
    assert out["signEmergency"] == {"tip": running, "img": "TRAY"}
    # 8. Iron Jarvis's own refusal and a missing model: closed, told, waited on.
    assert out["saidPaused"] == "paused"
    assert out["runServerPaused"] == {"run": False, "why": "emergency"}
    assert out["serverPausedClosed"] == 1
    assert out["retryPaused"] == 1000 + 15000
    assert out["stateServerPaused"] == {"on": True, "listening": False, "why": "emergency", "cpu": None}
    assert out["saidNoModel"] == "no-model"
    assert out["runNoModel"] == {"run": False, "why": "no-model"}
    assert out["retryNoModel"] == 1000 + 60000
    assert out["stateNoModel"] == {"on": True, "listening": False, "why": "no-model", "cpu": None}
    assert out["openInWait"] is False and out["openAfterWait"] is True
    # 9. Lost: told to stop at once, and not opened again at once.
    assert out["runBeforeLost"] == listen
    assert out["runLost"] == {"run": False, "why": "lost"}
    assert out["stateLost"]["why"] == "lost"
    assert out["reopenedAtOnce"] == 0
    # 10. The talk key's own sign stays in front.
    assert out["wordsTalking"] == "Iron Jarvis — Listening"
    # 11. Off: window, socket and sign gone, nothing passed on, none opened again.
    off = out["offAgain"]
    assert off["destroyed"] is True and off["wakeWin"] is True and off["socketClosed"] == 1
    assert off["sign"] == {"tip": running, "img": "TRAY"}
    assert off["state"] == {"on": False, "listening": False, "why": None, "cpu": None}
    assert off["frame"] is False and off["heard"] is False
    assert off["socketsLater"] == off["socketsAfterOff"]
    # 12. Three crashes, then no more windows until the setting changes; each
    # crash closes its socket, and at the cap nothing is open and it says so.
    assert out["crashBuilt"] == 1 + 3
    assert out["crashListening"] == 3 and out["crashSocketGone"] == 3
    assert out["crashSockets"] == 3 and out["crashOpen"] == 0 and out["crashWakeSocket"] is True
    assert out["crashState"] == {"on": True, "listening": False, "why": "failed", "cpu": None}
    assert out["crashSign"] == {"tip": running, "img": "TRAY"}
    assert out["crashHeard"] is False and out["crashOpenNow"] is False
    assert out["afterReset"] == 1 + 3 + 1
    assert out["afterResetState"]["why"] != "failed"
    # 13. Linux: never listens; window and socket gone, none again, no press.
    lx = out["linux"]
    assert lx["destroyed"] is True and lx["wakeWin"] is True and lx["socket"] is True
    assert lx["built"] == 0 and lx["sockets"] == 0
    assert lx["heard"] is False and lx["open"] is False and lx["presses"] == 0
    assert lx["sign"] == {"tip": running, "img": "TRAY"}
    assert lx["state"] == {"on": True, "listening": False, "why": "unsupported", "cpu": None}
    assert lx["saidStale"] is None
    assert lx["lockReads"] == 0


@requires_node
def test_an_app_started_at_a_locked_pc_never_listens_until_the_system_says_it_is_unlocked(tmp_path):
    """No lock event comes for a PC that was locked before the app started
    (an update that installed itself overnight restarts the app there): the
    lock is read from the system (getSystemIdleState) on every read of the
    settings while "Hey Jarvis" is on, which also covers a missed event."""
    home = tmp_path / "home"
    home.mkdir()
    f = tmp_path / "locked.js"
    f.write_text((_SHELL_HEAD + _LOCKED_AT_START + _SHELL_TAIL).replace("__LIFTED__", _shell_lifted()), encoding="utf-8")
    proc = subprocess.run(["node", str(f), str(home)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    locked = {"run": False, "why": "locked"}
    listen = {"run": True, "why": None}
    # Started locked: the window is built and told to stay closed; no socket,
    # nothing passed on, the phrase is no press, and Settings says why.
    s = out["start"]
    assert s["reads"] >= 1 and s["threshold"] == 1
    assert s["built"] == 1 and s["sockets"] == 0
    assert s["run"] == locked
    assert s["state"] == {"on": True, "listening": False, "why": "locked", "cpu": None}
    assert s["heard"] is False and s["frame"] is False and s["presses"] == 0
    assert out["stillLocked"] == {"sockets": 0, "run": locked}
    # Unlocked (the event missed): the next read opens the socket; ready: it listens.
    assert out["unlocked"] == {"sockets": 1, "run": {"run": False, "why": "starting"}}
    assert out["unlockedReady"] == listen
    # Away but not locked: it keeps listening on the same socket.
    assert out["idle"] == {"run": listen, "closed": 0}
    # Locked with the event missed: the next read pauses it and closes the socket.
    assert out["lockedMissed"] == {"run": locked, "closed": 1,
                                   "state": {"on": True, "listening": False, "why": "locked", "cpu": None}}
    # No reading: the last word stands, either way.
    assert out["unknownLocked"] == locked and out["throwLocked"] == locked
    assert out["eventUnlocked"] == {"sockets": 2, "run": {"run": False, "why": "starting"}}
    assert out["unknownUnlocked"] == {"sockets": 2, "closed": 0}
    # Off: the lock is never read.
    assert out["readsOff"] == 0


_CPU = """
const metrics = { list: [] };
const app = { getAppMetrics() { return metrics.list; } };
class Win {
  constructor(pid) { this.pid = pid; this.destroyed = false; this.webContents = { getOSProcessId: () => this.pid }; }
  isDestroyed() { return this.destroyed; }
}
__LIFTED__
wakeState.platform = "win32";
wakeState.wanted = true;
const out = { cores: wakeCpuCores() };
wakeWin = new Win(4242);
metrics.list = [{ pid: 4242, cpu: { cumulativeCPUUsage: 10 } }, { pid: 1, cpu: { cumulativeCPUUsage: 999 } }];
// Its microphone not open: nothing is sampled.
out.notListening = [sampleWakeCpu(1000), wakeCpu.samples.length, voiceSwitchState().wakeWord.cpu];
// Listening: one sample is not a share yet; two are.
wakeState.mic = true;
out.first = [sampleWakeCpu(1000), voiceSwitchState().wakeWord.cpu];
metrics.list[0].cpu.cumulativeCPUUsage = 10.5;
out.second = sampleWakeCpu(16000);
out.state = voiceSwitchState().wakeWord;
// Five more reads 15 seconds apart: only the last minute counts.
for (const [i, s] of [[1, 10.75], [2, 11], [3, 11.25], [4, 11.5], [5, 14.5]]) {
  metrics.list[0].cpu.cumulativeCPUUsage = s;
  sampleWakeCpu(16000 + i * 15000);
}
out.windowed = { share: wakeCpuShare(), oldest: wakeCpu.samples[0].t, newest: wakeCpu.samples[wakeCpu.samples.length - 1].t,
                 n: wakeCpu.samples.length };
// The same moment again: no new sample.
out.sameMoment = [sampleWakeCpu(91000), wakeCpu.samples.length];
// A new listening window (a new process): a new count.
wakeWin = new Win(5151);
metrics.list = [{ pid: 5151, cpu: { cumulativeCPUUsage: 2 } }];
out.newWindow = [sampleWakeCpu(100000), wakeCpu.samples.length, wakeCpu.pid];
// No figure for it, or no figures at all: no share is made up.
metrics.list = [{ pid: 5151, cpu: {} }];
out.noFigure = [sampleWakeCpu(115000), wakeCpu.samples.length];
app.getAppMetrics = () => { throw new Error("gone"); };
out.throws = sampleWakeCpu(130000);
// Its microphone closed: the count goes, and Settings is told no share.
app.getAppMetrics = () => metrics.list;
wakeState.mic = false;
out.closed = [sampleWakeCpu(145000), wakeCpu.samples.length, voiceSwitchState().wakeWord.cpu];
console.log(JSON.stringify(out));
"""


def _js_share(used: float, span_ms: float, cores: int) -> float:
    """wakeCpuShare's own arithmetic, in the same order (JS Math.round)."""
    import math

    return math.floor((used / (span_ms / 1000) / cores) * 100 * 100 + 0.5) / 100


@requires_node
def test_the_listening_windows_own_processor_share_is_measured_while_it_listens(tmp_path):
    """Settings shows what listening takes: the speech model's share (Iron
    Jarvis measures it) PLUS the hidden listening window's, which the desktop
    app measures from that window's own process (app.getAppMetrics), over the
    last minute, only while its microphone is open."""
    lifted = "\n".join(
        [
            _decl("holdState"),
            _decl("WAKE_LOW_BATTERY"),
            _decl("WAKE_CRASHES_MAX"),
            _decl("WAKE_LOCK_PLATFORMS"),
            _decl("wakeState"),
            _decl("WAKE_CPU_WINDOW_MS"),
            _decl("wakeCpu"),
            _decl("wakeWin"),
            _lift("function wakePauseWhy("),
            _lift("function wakeSignOn("),
            _lift("function liveWake("),
            _lift("function wakeCpuCores("),
            _lift("function wakeWindowCpu("),
            _lift("function sampleWakeCpu("),
            _lift("function wakeCpuShare("),
            _lift("function voiceSwitchState("),
        ]
    )
    out = _run(_CPU.replace("__LIFTED__", lifted), tmp_path, "cpu")
    cores = out["cores"]
    assert isinstance(cores, int) and cores >= 1
    assert out["notListening"] == [None, 0, None]
    assert out["first"] == [None, None]
    assert out["second"] == _js_share(0.5, 15000, cores)
    assert out["state"] == {"on": True, "listening": True, "why": None, "cpu": _js_share(0.5, 15000, cores)}
    # Seven samples taken; the two older than a minute went.
    assert out["windowed"] == {"share": _js_share(14.5 - 10.75, 60000, cores), "oldest": 31000, "newest": 91000, "n": 5}
    assert out["sameMoment"] == [out["windowed"]["share"], 5]
    assert out["newWindow"] == [None, 1, 5151]
    assert out["noFigure"] == [None, 1]
    assert out["throws"] is None
    assert out["closed"] == [None, 0, None]
    # It is sampled when the microphone opens and on every read of the settings.
    assert "sampleWakeCpu();" in _lift("function setWakeMic(")
    sync = _lift("function syncVoiceSwitches(")
    assert sync.index("applyWakeWord(sw);") < sync.index("sampleWakeCpu();") < sync.index("return voiceSwitchState();")


def test_the_wake_window_is_wired_and_packed():
    src = _src()
    for channel, fn in (
        ("wake:state", "wakeReport(event, raw)"),
        ("wake:battery", "wakeBattery(event, raw)"),
    ):
        assert f'ipcMain.handle("{channel}"' in src and fn in src
    assert 'ipcMain.on("wake:frame", (event, buf) => wakeFrame(event, buf))' in src
    # Every report is checked against the listening window itself.
    for fn in ("wakeFrame", "wakeReport", "wakeBattery"):
        assert "isFromWake(event)" in _lift(f"function {fn}(")
    # The phrase comes only from Iron Jarvis's socket, never from a page.
    assert "wake:heard" not in src and "wake:address" not in src
    # Quit closes it (and its socket); start-up reads the switches once.
    at = src.index('app.on("will-quit"')
    assert "closeWakeWindow();" in src[at : src.index("\n  });\n", at)]
    assert "closeWakeSocket();" in _lift("function closeWakeWindow(")
    assert src.count("installVoiceSwitches();") == 1
    pkg = json.loads(_read("desktop/package.json"))
    for name in ("wake.html", "wake-page.js", "wake-preload.js"):
        assert name in pkg["build"]["files"]
    # The page reaches nothing over the network, and loads only its script.
    html = _read("desktop/wake.html")
    assert "default-src 'none'" in html and "connect-src" not in html
    assert '<script src="wake-page.js"></script>' in html
    pre = _read("desktop/preload.js")
    assert "wake:" not in pre  # the dashboard never gets the wake window's channels
    wpre = _read("desktop/wake-preload.js")
    assert 'contextBridge.exposeInMainWorld("wake"' in wpre
    for channel in ("wake:frame", "wake:state", "wake:battery", "wake:run"):
        assert f'"{channel}"' in wpre
    assert "wake:address" not in wpre and "wake:heard" not in wpre


# ---------------------------------------------------------------------------
# The listening page: the microphone opens only when main says listen (its
# socket to Iron Jarvis is ready), and closes the moment it says pause
# ---------------------------------------------------------------------------

_PAGE = """
const page = require(process.argv[2]);
const tick = () => new Promise((r) => setImmediate(r));
let NOW = 1000;
const states = [];
const batteries = [];
const frames = [];
const bridge = {
  frame: (b) => { frames.push(b.byteLength); },
  state: async (s) => { states.push(s); return true; },
  battery: async (b) => { batteries.push(b); return true; },
};
let micAsks = 0;
let micFails = false;
const tracks = [];
async function getUserMedia(c) {
  micAsks += 1;
  if (micFails) throw new Error("NotAllowedError");
  const t = { stopped: 0, stop() { this.stopped += 1; } };
  tracks.push(t);
  return { getTracks: () => [t] };
}
const contexts = [];
class FakeCtx {
  constructor(o) { this.sampleRate = (o && o.sampleRate) || 48000; this.closed = 0; this.destination = {}; contexts.push(this); }
  async resume() {}
  createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
  createScriptProcessor() { const p = { connect() {}, disconnect() {}, onaudioprocess: null }; this.proc = p; return p; }
  close() { this.closed += 1; return Promise.resolve(); }
}
let batteryHandlers = {};
const battery = { charging: false, level: 0.42, addEventListener(ev, fn) { batteryHandlers[ev] = fn; } };
const listener = page.createListener({ bridge, getUserMedia, AudioContext: FakeCtx, getBattery: async () => battery, now: () => NOW });
const audio = (ctx) => ctx.proc.onaudioprocess({ inputBuffer: { getChannelData: () => new Float32Array(4096) } });
(async () => {
  const out = {};
  // Told to pause before anything: nothing is opened, nothing said.
  listener.onRun({ run: false, why: "starting" });
  await tick();
  out.idle = { micAsks, states: states.slice() };
  // Told to listen: the microphone opens once, even if told twice.
  listener.onRun({ run: true });
  listener.onRun({ run: true });
  await tick(); await tick(); await tick();
  out.micAsks = micAsks;
  out.stateOpen = states.slice(-1)[0];
  // Audio goes to main as 16 kHz PCM16, a frame at a time.
  audio(contexts[0]);
  out.frames = frames.slice();
  // Told to pause: the microphone closes at once, and says so.
  listener.onRun({ run: false, why: "locked" });
  await tick();
  out.paused = { stopped: tracks[0].stopped, ctxClosed: contexts[0].closed, state: states.slice(-1)[0] };
  // The closed microphone's audio goes nowhere: its handler is gone.
  out.lateHandler = contexts[0].proc.onaudioprocess === null;
  // Paused while the microphone was still being asked for: it never opens.
  listener.onRun({ run: true });
  listener.onRun({ run: false, why: "emergency" });
  await tick(); await tick(); await tick();
  out.pausedMidOpen = { asks: micAsks, stopped: tracks[1].stopped, contexts: contexts.length, state: states.slice(-1)[0] };
  // The microphone refused: said so, and not asked again for a minute.
  micFails = true;
  listener.onRun({ run: true });
  await tick(); await tick(); await tick();
  out.noMic = states.slice(-1)[0];
  const asksAfterRefusal = micAsks;
  micFails = false;
  listener.onRun({ run: true });
  await tick(); await tick();
  out.asksInWait = micAsks - asksAfterRefusal;
  NOW += page.RETRY_AFTER_MS + 1;
  listener.onRun({ run: true });
  await tick(); await tick(); await tick();
  out.asksAfterWait = micAsks - asksAfterRefusal;
  out.stateAfterWait = states.slice(-1)[0];
  // The battery: said once, and again as it changes.
  out.watched = await listener.watchBattery();
  battery.level = 0.12;
  batteryHandlers.levelchange();
  battery.charging = true;
  batteryHandlers.chargingchange();
  out.batteries = batteries.slice();
  out.pcm = Array.from(new Int16Array(page.floatTo16kPCM(new Float32Array([0, 1, -1, 2]), 16000)));
  out.down = new Int16Array(page.floatTo16kPCM(new Float32Array(4800), 48000)).length;
  console.log(JSON.stringify(out));
})();
"""


@requires_node
def test_the_listening_page_opens_the_microphone_only_when_told_and_closes_it_on_pause(tmp_path):
    f = tmp_path / "page.js"
    f.write_text(_PAGE, encoding="utf-8")
    proc = subprocess.run(
        ["node", str(f), str(ROOT / "desktop" / "wake-page.js")],
        capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["idle"] == {"micAsks": 0, "states": []}
    assert out["micAsks"] == 1  # a second "listen" while on its way does nothing
    assert out["stateOpen"] == {"mic": True, "why": ""}
    assert out["frames"] == [4096 * 2]
    assert out["paused"] == {"stopped": 1, "ctxClosed": 1, "state": {"mic": False, "why": ""}}
    assert out["lateHandler"] is True
    # Asked for, then paused before it came: the track is stopped at once and
    # no audio is ever set up.
    assert out["pausedMidOpen"] == {"asks": 2, "stopped": 1, "contexts": 1, "state": {"mic": False, "why": ""}}
    assert out["noMic"] == {"mic": False, "why": "no-mic"}
    assert out["asksInWait"] == 0 and out["asksAfterWait"] == 1
    assert out["stateAfterWait"] == {"mic": True, "why": ""}
    assert out["watched"] is True
    assert out["batteries"] == [
        {"charging": False, "level": 0.42},
        {"charging": False, "level": 0.12},
        {"charging": True, "level": 0.12},
    ]
    assert out["pcm"] == [0, 32767, -32768, 32767]
    assert out["down"] == 1600


def test_the_page_words_main_accepts_are_the_pages_own():
    # main.js takes only the reasons the page can give.
    page = _read("desktop/wake-page.js")
    main_why = _decl("WAKE_PAGE_WHY")
    import re

    page_words = re.findall(r':\s*"([a-z_-]+)"', page[page.index("const WHY = Object.freeze({") :].split("\n")[0])
    assert sorted(page_words) == sorted(re.findall(r'"([a-z_-]+)"', main_why))


# ---------------------------------------------------------------------------
# H-29 (the validator's breaks c7 and c3 stayed green: 32 passed each)
# ---------------------------------------------------------------------------


def test_what_the_recognizer_heard_is_written_nowhere(monkeypatch, capsys):
    """``feed`` gives back only yes or no: none of the words a frame held
    reaches a log (any logger, any level: every one is read here as if it
    were on) or the console."""
    import logging

    written: list[str] = []

    def handle(self, record):  # every record any logger makes, never passed on
        written.append(record.getMessage())
        written.extend(str(a) for a in (record.args or ()) if not isinstance(record.args, dict))

    monkeypatch.setattr(logging.Logger, "isEnabledFor", lambda self, level: True)
    monkeypatch.setattr(logging.Logger, "handle", handle)
    rec = _Rec(None, voice_wake.SAMPLE_RATE, voice_wake.grammar_json())
    heard = ["the blue bicycle", "[unk] hey jarvis", "an umbrella by the door"]
    got = [voice_wake.feed(rec, b"P" + heard[0].encode()), voice_wake.feed(rec, b"F" + heard[1].encode()),
           voice_wake.feed(rec, b"F" + heard[2].encode())]
    assert [hit for hit, _cpu in got] == [False, True, False]
    out = capsys.readouterr()
    for words in heard:
        for line in written + [out.out, out.err]:
            assert words not in line, (words, line)
        assert words.split()[-1] not in " ".join(written + [out.out, out.err]), words


@requires_node
def test_the_listener_is_off_unless_it_was_turned_on_and_nothing_else_says_why(tmp_path):
    """``wakePauseWhy``'s own first answer: not wanted (or wanted by anything
    but a plain yes) is "off", before any other reason, on a PC where it
    could otherwise listen; turned on there, nothing pauses it."""
    script = "\n".join([
        _decl("WAKE_LOW_BATTERY"),
        _decl("WAKE_CRASHES_MAX"),
        _decl("WAKE_LOCK_PLATFORMS"),
        _lift("function wakePauseWhy("),
        "const ready = {platform: WAKE_LOCK_PLATFORMS[0], crashes: 0, emergency: false, locked: false,",
        "               battery: {charging: true, level: 1}};",
        "const out = {",
        "  none: wakePauseWhy(null),",
        "  notWanted: wakePauseWhy({...ready, wanted: false}),",
        "  unsaid: wakePauseWhy({...ready}),",
        "  saidInWords: wakePauseWhy({...ready, wanted: 'true'}),",
        "  saidAsOne: wakePauseWhy({...ready, wanted: 1}),",
        "  offAndBroken: wakePauseWhy({...ready, wanted: false, crashes: 99, emergency: true, locked: true}),",
        "  on: wakePauseWhy({...ready, wanted: true}),",
        "};",
        "console.log(JSON.stringify(out));",
    ])
    out = _run(script, tmp_path, "wake_pause_off")
    assert out == {"none": "off", "notWanted": "off", "unsaid": "off", "saidInWords": "off", "saidAsOne": "off",
                   "offAndBroken": "off", "on": None}, out
