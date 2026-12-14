"""Next leaps 35-c, review 3: a recorded task runs from its schedule while the
Iron Jarvis window is closed to the tray, or was never opened since sign-in.

``desktop/main.js hideToTray`` destroys the window and start at login boots
with none, so no dashboard page hears ``desktop.acting`` to ask for the Stop
button and key, and the daemon does no step until they are up (H-15). Every
other 35-c test fakes a page that answers each start frame
(``_fakes/desktop_host.stop_control``); these do not:

* the desktop app reads ``GET /desktop/acting/tasks`` itself, with or
  without a window, and answers ``POST /desktop/acting/shown`` for each step
  still waiting: the run does every step through the real routes;
* a saved task's step waits ``acting.STOP_SHOWN_TASK_S`` for that, a chat's
  ``STOP_SHOWN_S``; a chat's actions are never listed (a chat with no app
  window still acts in none);
* with no desktop app at all, the run stops "Needs you" in its own words
  (never "ask again": nobody is there), and the bell's line keeps how many
  steps were done;
* ``desktop/main.js``'s reader, LIFTED VERBATIM and run under node against
  stubbed Electron seams (as ``test_leap35b_overlay.py``): a step still
  waiting gets its border and Stop control and the daemon is told; a step
  the daemon no longer lists is taken away; it reads fast while a task runs
  and slowly otherwise; on Windows only, started once at start-up.
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from iron_jarvis.browser import replay as BR
from iron_jarvis.desktop import acting
from iron_jarvis.desktop import replay as DR

from ._fakes import desktop_host as H
from ._fakes import desktop_task as T
from ._fakes.jarvis_page_host import close_chat_turn, open_chat_turn

TOKEN = "test-bearer-35c-tray"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
REPO = Path(__file__).resolve().parent.parent
DESKTOP = REPO / "desktop"


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    """A scratch daemon app (its own home, no port opened) with a saved,
    allowed task and NO page answering the start frames."""
    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", TOKEN)
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    desk = T.install(monkeypatch, T.FakeDesk())
    T.allow_acting(p)
    T.save_default(p, tmp_path)
    T.add_schedule(p)
    T.allow(p)
    yield app, p, desk
    with DR._LIVE_LOCK:
        DR._LIVE.clear()
    acting._reset_for_tests()


def _fire(p: Any) -> "tuple[str, str, dict[str, Any]]":
    task = p.scheduler.get(T.SCHEDULE)
    return asyncio.run(DR.fire(p, T.SCHEDULE, task.decoded_payload()))


def _bells(p: Any) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    p.event_bus.add_handler(lambda ev: ev.type == BR.EVENT_FINISHED and seen.append(dict(ev.payload)))
    return seen


# ============================== the daemon side ==============================


def test_a_run_with_the_window_in_the_tray_gets_its_stop_control_from_the_desktop_app(daemon, monkeypatch):
    """THE DONE LINE with nobody present and no window: the desktop app's
    reader (here a stand-in that does what main.js's ``desktopTaskTick`` does,
    through the real routes) shows the Stop control for each step, and the
    run does both steps and is Done."""
    app, p, desk = daemon
    monkeypatch.setattr(acting, "STOP_SHOWN_TASK_S", 10.0)
    reads: list[dict[str, Any]] = []
    told: list[Any] = []

    async def tray_app(done: asyncio.Event) -> None:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver", headers=AUTH
        ) as c:
            while not done.is_set():
                got = (await c.get("/desktop/acting/tasks")).json()
                reads.append(got)
                for step in got["steps"]:
                    if step["waiting"]:
                        told.append((await c.post("/desktop/acting/shown", json={"id": step["id"]})).json())
                await asyncio.sleep(0.005)

    async def run() -> "tuple[str, str, dict[str, Any]]":
        done = asyncio.Event()
        reader = asyncio.ensure_future(tray_app(done))
        try:
            task = p.scheduler.get(T.SCHEDULE)
            return await DR.fire(p, T.SCHEDULE, task.decoded_payload())
        finally:
            done.set()
            await reader

    status, words, row = asyncio.run(run())
    assert status == BR.DONE, words
    assert [r["action"] for r in desk.acts] == ["set_value", "press"] and row["steps_done"] == 2
    assert told == [{"ok": True}, {"ok": True}]
    listed = [s for got in reads for s in got["steps"]]
    assert listed and {tuple(sorted(s)) for s in listed} == {("id", "point", "program", "rect", "waiting", "words")}
    assert {s["program"] for s in listed} == {"Notepad"}
    assert any(got["tasks"] == 1 for got in reads)
    # Nothing is left listed once the run is over.
    assert acting.task_steps(DR.task_turns()) == [] and DR.task_turns() == set()


async def test_a_saved_tasks_step_waits_its_own_time_for_the_stop_control(monkeypatch):
    """A chat's step gives up after ``STOP_SHOWN_S`` (here at once); a saved
    task's step waits ``STOP_SHOWN_TASK_S`` for the desktop app's reader."""
    monkeypatch.setattr(acting, "STOP_SHOWN_S", 0.0)
    monkeypatch.setattr(acting, "STOP_SHOWN_TASK_S", 30.0)
    loop = asyncio.get_running_loop()
    task_turn = f"{DR.TURN_PREFIX}wait"
    DR._register(f"{DR.SESSION_PREFIX}wait", DR._Live(None, task_turn, unattended=True))
    try:
        answers = {}
        for turn in (task_turn, "turn-35c-chat-wait"):
            shown = asyncio.Event()
            loop.call_later(0.05, shown.set)
            live = acting._Live(turn, asyncio.Event(), loop)
            answers[turn] = await acting._ActTool._stop_control(shown, live)
    finally:
        DR._unregister(f"{DR.SESSION_PREFIX}wait")
    assert answers == {task_turn: "", "turn-35c-chat-wait": acting._NO_STOP}


EXPORT = [{"depth": 0, "role": "window", "name": "Invoices - Notes", "enabled": True, "id": "42.1"},
          {"depth": 1, "role": "button", "name": "Export", "enabled": True, "id": "42.1.2"}]


async def test_a_chats_action_is_never_listed_for_the_desktop_app(tmp_path, monkeypatch):
    """A chat keeps H-15: with no app window it acts in no window. Its
    waiting action is there (``task_steps`` of its own turn lists it) but the
    desktop app's list, the saved tasks' turns, never holds it: with no
    saved task running, and (review 4) while one runs in another turn."""
    from iron_jarvis.desktop import client as desktop_client
    from iron_jarvis.desktop import tools as desktop_tools

    acting._reset_for_tests()
    seen: dict[str, Any] = {}
    turn = "turn-35c-chat-listed"
    other_task = f"{DR.TURN_PREFIX}other"

    class _Bus(H.Bus):
        async def publish(self, type: str, payload: "dict[str, Any] | None" = None, session_id: Any = None) -> None:
            if type == acting.EVENT_ACTING and (payload or {}).get("state") == "start":
                seen["listed"] = acting.task_steps(DR.task_turns())
                seen["its_own"] = acting.task_steps({turn})
                # A saved task running at the same time in its own turn.
                DR._register(f"{DR.SESSION_PREFIX}other", DR._Live(None, other_task, unattended=True))
                try:
                    seen["task_turns"] = DR.task_turns()
                    seen["listed_while_a_task_runs"] = acting.task_steps(DR.task_turns())
                finally:
                    DR._unregister(f"{DR.SESSION_PREFIX}other")
            await super().publish(type, payload, session_id)

    monkeypatch.setattr(desktop_client, "ask", H.FakeChild([H.NOTES], [dict(n) for n in EXPORT]))
    act = H.FakeAct()
    monkeypatch.setattr(desktop_client, "act", act)
    store = H.store(tmp_path)
    store.answer(H.NOTES["path"], name="Notes", publisher="Example Software", access="read", expect=None)
    store.switch(H.NOTES["path"], "act")
    look = desktop_tools.DesktopLookTool(store, H.Bus())
    tools = {t.name: t for t in acting.acting_tools(store, _Bus())}
    open_chat_turn(H.Answers(), turn)
    try:
        c = H.ctx(tmp_path, turn)
        assert (await look.execute({"program": "Notes"}, c)).ok is True
        res = await tools["desktop_press"].execute({"program": "Notes", "control": "Export"}, c)
    finally:
        close_chat_turn(turn)
    assert res.ok is True, res.error
    assert seen["listed"] == []
    assert seen["task_turns"] == {other_task} and seen["listed_while_a_task_runs"] == []
    assert [(s["program"], s["waiting"]) for s in seen["its_own"]] == [("Notes", True)]
    assert acting._FRAMES == {} and acting._SHOWN == {}


def test_the_route_lists_only_a_saved_tasks_steps_and_the_phone_may_not_read_it(daemon):
    from fastapi.testclient import TestClient

    from iron_jarvis.phone import allowed, census

    app, _p, _desk = daemon
    c = TestClient(app)
    assert c.get("/desktop/acting/tasks", headers=AUTH).json() == {"steps": [], "tasks": 0}
    assert ("GET", "/desktop/acting/tasks") not in census.ALLOWED
    hits = [r for r in allowed.REFUSED if r.pattern.match("/desktop/acting/tasks") and "GET" in r.methods]
    assert hits and hits[0].key == "other_doors"


def test_with_no_desktop_app_a_run_needs_you_in_its_own_words(daemon, monkeypatch):
    """No app at all (nothing reads the list): the first step is not done,
    the run says why in words for a run, never "ask again"."""
    _app, p, desk = daemon
    monkeypatch.setattr(acting, "STOP_SHOWN_TASK_S", 0.0)
    bells = _bells(p)
    status, words, row = _fire(p)
    assert status == BR.NEEDS_YOU, words
    assert words == DR.NO_STOP_IN_RUN.format(n=1, said="type in the document “Text editor” in Notepad"), words
    assert words.endswith("Nothing was done.") and "ask again" not in words, words
    assert desk.acts == [] and row["steps_done"] == 0 and row["step"] == 1
    assert bells and bells[-1]["status"] == BR.NEEDS_YOU


def test_a_run_whose_second_step_gets_no_stop_control_says_one_was_done_and_so_does_its_bell(daemon, monkeypatch):
    """Step 1's Stop control comes up, step 2's does not: the run, its row
    and its bell say 1 of 2 steps were done, and the bell's line keeps that
    within its length, cut at a sentence's end, never inside a word."""
    _app, p, desk = daemon
    monkeypatch.setattr(acting, "STOP_SHOWN_TASK_S", 0.0)
    starts: list[str] = []

    def first_only(ev: Any) -> None:
        payload = dict(ev.payload or {})
        if ev.type == acting.EVENT_ACTING and payload.get("state") == "start":
            starts.append(str(payload["id"]))
            if len(starts) == 1:
                acting.stop_shown(starts[0])

    p.event_bus.add_handler(first_only)
    bells = _bells(p)
    status, words, row = _fire(p)
    count = DR.DONE_BEFORE.format(done=1, total=2, n=2)
    assert status == BR.NEEDS_YOU and len(starts) == 2, words
    assert [r["action"] for r in desk.acts] == ["set_value"] and row["steps_done"] == 1 and row["step"] == 2
    assert count in words and "Nothing was done" not in words, words
    assert words.startswith("Needs you: step 2 (press the menu item “Word wrap” in Notepad) was not done: the Iron "
                            "Jarvis app did not show its Stop Jarvis button and Stop key in time"), words
    assert "Keep the app running on this PC; closed to the tray is enough." in words
    assert len(words) > DR.BELL_MAX  # the bell's line has to cut it
    line = bells[-1]["words"]
    assert line == DR.bell_line(words) and len(line) <= DR.BELL_MAX
    assert line.startswith("Needs you: step 2 (press the menu item “Word wrap” in Notepad) was not done"), line
    assert line.endswith(count), line


# ============================== the bell's line ===============================


def test_the_bells_line_keeps_the_count_of_a_long_stop_the_reviewer_named():
    """The reviewer's case: the act's own NO_STOP words at step 2 after step
    1, 350 characters: the bell kept neither the count nor a whole word."""
    raw = ("Step 2 (press the menu item “Word wrap” in Notepad) could not be done: "
           + acting.NO_STOP.format(name="Notepad"))
    words = DR.after_done(raw, 2, 1, 2, "Notepad")
    assert len(words) > DR.BELL_MAX
    line = DR.bell_line(words)
    assert len(line) <= DR.BELL_MAX and line.endswith(DR.DONE_BEFORE.format(done=1, total=2, n=2)), line
    assert words[:DR.BELL_MAX] != line  # the old cut, mid-word and without the count


_REASON = "One reason the run gave for stopping, said here in plain words. "


@pytest.mark.parametrize("words,want", [
    ("Done: the window shows “note”.", "Done: the window shows “note”."),
    # No sentence end before the limit: cut after a whole word, with "…".
    ("word " * 80, ("word " * 60).strip() + "…"),  # the limit falls on a space
    ("lengthy " * 80, ("lengthy " * 37).strip() + "…"),  # the limit falls inside a word: it is dropped
    # "Nothing was typed." kept whole after the head cut at a sentence's end;
    # what follows it only as whole sentences that fit (here none).
    ("A long reason. " * 25 + "Nothing was typed. No picture was taken.",
     ("A long reason. " * 18).strip() + " Nothing was typed."),
    # Here the sentence after the count fits, so it stays.
    (_REASON * 4 + "1 of 2 steps were done; nothing more was done. No picture was taken.",
     (_REASON * 3).strip() + " 1 of 2 steps were done; nothing more was done. No picture was taken."),
])
def test_the_bells_line_is_cut_at_a_sentence_or_a_word_never_inside_one(words, want):
    line = DR.bell_line(words)
    assert line == want and len(line) <= DR.BELL_MAX


# ============================ desktop/main.js's reader ========================


def _read(name: str) -> str:
    return (DESKTOP / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def _lift() -> str:
    src = _read("main.js")
    start = src.index("const DESKTOP_OVERLAY_MAX_MS = ")
    head = src.index("function installDesktopTaskWatcher() {", start)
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
const process = { platform: "win32" };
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
function desktopLog() {}
const screen = {
  getDisplayMatching: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1040 } }),
  getPrimaryDisplay: () => ({ workArea: { x: 0, y: 0, width: 1920, height: 1040 } }),
};
const windows = [];
class BrowserWindow {
  constructor(opts) {
    this.opts = opts; this.destroyed = false; this.loaded = null; this.handlers = {}; this.sent = [];
    this.webContents = { on: () => {}, setWindowOpenHandler: () => {}, send: (ch, v) => this.sent.push([ch, v]) };
    windows.push(this);
  }
  setIgnoreMouseEvents() {}
  setAlwaysOnTop() {}
  setBounds(b) { this.opts = Object.assign({}, this.opts, b); }
  loadFile(file, o) { this.loaded = { file, query: (o && o.query) || {} }; return Promise.resolve(); }
  once(ev, fn) { if (ev === "ready-to-show") fn(); }
  on(ev, fn) { this.handlers[ev] = fn; }
  showInactive() {}
  isDestroyed() { return this.destroyed; }
  destroy() { if (this.destroyed) return; this.destroyed = true; if (this.handlers.closed) this.handlers.closed(); }
}
const registeredKeys = new Map();
const globalShortcut = {
  register: (accel, fn) => { registeredKeys.set(accel, fn); return true; },
  unregister: (accel) => { registeredKeys.delete(accel); },
};
const requests = [];
const answers = [];
function daemonRequest(method, apiPath, body) {
  requests.push({ method, apiPath, body });
  if (apiPath === "/desktop/acting/tasks") {
    const a = answers.shift();
    return a === undefined || a === "down" ? Promise.reject(new Error("down")) : Promise.resolve(a);
  }
  return Promise.resolve({ ok: true });
}
const handlers = {};
const ipcMain = { handle: (ch, fn) => { handlers[ch] = fn; }, on: (ch, fn) => { handlers[ch] = fn; } };
function isTrustedDashboardSender(event) { return !!event; }

%(lifted)s

const tick = () => new Promise((r) => globalThis.setImmediate(r));
const DASH = { sender: { id: "dashboard" } };
const STEP = { id: "dact9", program: "Notepad", rect: [100, 200, 900, 800], point: [150, 260],
               words: "Typing in Text editor", waiting: true };
const live = (file) => windows.filter((w) => w.loaded && w.loaded.file.endsWith(file) && !w.destroyed);
const border = () => live("acting-border.html")[0];
const stopWin = () => live("acting-stop.html")[0];
const told = () => requests.filter((r) => r.apiPath === "/desktop/acting/shown").map((r) => r.body.id);
const reads = () => requests.filter((r) => r.apiPath === "/desktop/acting/tasks").length;

(async () => {
  const out = {};
  // 1. Nothing under way: the slow pace, nothing drawn.
  answers.push({ steps: [], tasks: 0 });
  out.idle = await desktopTaskTick();
  out.windowsIdle = windows.length;
  // 2. A run's step waits and no dashboard page heard it: border, Stop
  //    button and key, and the daemon is told they are up.
  answers.push({ steps: [STEP], tasks: 1 });
  out.first = await desktopTaskTick();
  out.border = !!border();
  out.query = border() ? border().loaded.query : null;
  out.stop = !!stopWin();
  out.keys = [...registeredKeys.keys()];
  out.told = told();
  // 3. Listed again, now shown: nothing opened twice, the daemon not told again.
  answers.push({ steps: [Object.assign({}, STEP, { waiting: false })], tasks: 1 });
  out.again = await desktopTaskTick();
  out.windowsAgain = windows.length;
  out.toldAgain = told().length;
  // 4. The step ended (not listed) while the run goes on: its border goes,
  //    the Stop button and key stay.
  answers.push({ steps: [], tasks: 1 });
  out.between = await desktopTaskTick();
  out.borderAfterEnd = !!border();
  out.stopAfterEnd = !!stopWin();
  // 5. The run ended: the slow pace; the Stop goes after its linger.
  answers.push({ steps: [], tasks: 0 });
  out.ended = await desktopTaskTick();
  advance(DESKTOP_ACTING_LINGER_MS + 1);
  out.stopAfterLinger = !!stopWin();
  out.keysAfterLinger = [...registeredKeys.keys()];
  // 6. A step a dashboard page already showed is not drawn twice, and is
  //    taken away by this reader once it ends.
  handlers["desktopActing:show"](DASH, Object.assign({}, STEP, { id: "dact10" }));
  const before6 = windows.length;
  answers.push({ steps: [Object.assign({}, STEP, { id: "dact10" })], tasks: 1 });
  await desktopTaskTick();
  out.adoptedNew = windows.length - before6;
  out.adoptedTold = told().filter((id) => id === "dact10").length;
  answers.push({ steps: [], tasks: 1 });
  await desktopTaskTick();
  out.adoptedGone = !border();
  // 7. A step already shown that is not drawn here is not drawn again; one
  //    with no id is skipped.
  const before7 = windows.length;
  answers.push({ steps: [Object.assign({}, STEP, { id: "dact11", waiting: false }), { waiting: true }], tasks: 1 });
  await desktopTaskTick();
  out.notRedrawn = windows.length - before7;
  // 8. The daemon down, or an answer of another shape: the slow pace, nothing drawn.
  const before8 = windows.length;
  answers.push("down");
  out.down = await desktopTaskTick();
  answers.push({ nope: 1 });
  out.odd = await desktopTaskTick();
  out.drawnWhenDown = windows.length - before8;
  // 9. It starts itself on Windows only, and reads again at the pace it returned.
  const r0 = reads();
  process.platform = "linux";
  out.linux = installDesktopTaskWatcher();
  await tick(); await tick();
  out.linuxReads = reads() - r0;
  process.platform = "win32";
  answers.push({ steps: [], tasks: 1 }, { steps: [], tasks: 0 }, { steps: [], tasks: 0 });
  out.win = installDesktopTaskWatcher();
  await tick(); await tick();
  out.winReads = [reads() - r0];
  advance(DESKTOP_TASK_POLL_MS - 1); await tick(); await tick();
  out.winReads.push(reads() - r0);
  advance(1); await tick(); await tick();
  out.winReads.push(reads() - r0);
  advance(DESKTOP_TASK_IDLE_MS - 1); await tick(); await tick();
  out.winReads.push(reads() - r0);
  advance(1); await tick(); await tick();
  out.winReads.push(reads() - r0);
  out.pace = [DESKTOP_TASK_POLL_MS, DESKTOP_TASK_IDLE_MS];
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e && e.stack || e); process.exitCode = 1; });
"""


@pytest.fixture(scope="module")
def reader(tmp_path_factory: pytest.TempPathFactory) -> dict:
    if shutil.which("node") is None:
        pytest.skip("needs node")
    script = tmp_path_factory.mktemp("leap35c_tray") / "harness.js"
    script.write_text(_HARNESS % {"lifted": _lift()}, encoding="utf-8")
    proc = subprocess.run(  # noqa: S603 — node on our own file
        [shutil.which("node") or "node", str(script)], capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_with_no_dashboard_window_a_waiting_step_gets_its_border_and_stop_control(reader: dict) -> None:
    assert reader["idle"] == reader["pace"][1] and reader["windowsIdle"] == 0
    assert reader["first"] == reader["pace"][0]
    assert reader["border"] is True and reader["stop"] is True
    assert reader["query"] == {"program": "Notepad", "words": "Typing in Text editor", "px": "50", "py": "60"}
    assert reader["keys"] == ["Control+Alt+Escape"]
    assert reader["told"] == ["dact9"]


def test_a_step_is_drawn_once_and_taken_away_when_the_daemon_no_longer_lists_it(reader: dict) -> None:
    assert reader["again"] == reader["pace"][0] and reader["windowsAgain"] == 2 and reader["toldAgain"] == 1
    assert reader["between"] == reader["pace"][0]
    assert reader["borderAfterEnd"] is False and reader["stopAfterEnd"] is True
    assert reader["ended"] == reader["pace"][1]
    assert reader["stopAfterLinger"] is False and reader["keysAfterLinger"] == []
    assert reader["adoptedNew"] == 0 and reader["adoptedTold"] == 1 and reader["adoptedGone"] is True
    assert reader["notRedrawn"] == 0


def test_the_reader_keeps_its_slow_pace_when_the_daemon_is_down(reader: dict) -> None:
    assert reader["down"] == reader["pace"][1] and reader["odd"] == reader["pace"][1]
    assert reader["drawnWhenDown"] == 0


def test_the_reader_runs_on_windows_only_at_the_pace_each_answer_sets(reader: dict) -> None:
    assert reader["linux"] is False and reader["linuxReads"] == 0
    assert reader["win"] is True
    # A task under way: the next read a second later; then none: three seconds.
    assert reader["winReads"] == [1, 1, 2, 2, 3]
    # Fast enough that a step's wait (STOP_SHOWN_TASK_S) is never the limit.
    assert reader["pace"][1] / 1000 * 2 < acting.STOP_SHOWN_TASK_S


def test_the_app_starts_the_reader_once_at_start_up() -> None:
    src = _read("main.js")
    body = src[src.index("async function startup() {"):]
    body = body[:body.index("\n}\n")]
    assert len(re.findall(r"^\s*installDesktopTaskWatcher\(\);", body, re.M)) == 1
    assert src.count("installDesktopTaskWatcher()") == 2  # its definition and that one call
