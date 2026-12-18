"""R5.18 (phase 27-c of docs/next-leaps/07-coding-github-evidence-scoreboard-
sealed-room.md, idea 27 "Show me it works"): the before and after pictures for
every coding tool, the night and the sealed room (``harness/evidence_tools``).

* BUILD › CODE: a folder names its PAGE (``folder_defaults.VIEW_PAGE``); a
  recorded tool reply (the in-process ``FakeDriver``, never a real tool) that
  changed a screen file gets Iron Jarvis's OWN before and after pictures — the
  before is taken BEFORE the tool hears the message (asserted by ORDER), the
  after once the reply ended; one that did not ask is only marked and Show me
  takes the after; a folder with no page gets nothing.
* THE NIGHT: a night task that changed a screen file gets its after picture
  from its settle step — the page started from the task's copy of the folder
  through ``core/procs`` (a REAL child that serves a page and ends by itself
  within seconds even if nothing stopped it), pictured, and stopped — on its
  morning row and its reply line.
* SEALED: the picture comes ONLY through the room's page door (a fake engine,
  ``tests/_sealed_room_fake``); with no room: "No picture: the page was not
  started outside the sealed room."
* Emergency stop: nothing starts — no page, no browser.

Every picture goes through the agent browser's real one-shot with a stand-in
backend (``test_reply_evidence._PageBackend``) whose picture is the bytes of a
watched file at the moment it is taken.
"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
from pathlib import Path

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import evidence as E
from iron_jarvis.harness import evidence_tools as ET
from iron_jarvis.harness import folder_defaults as FD
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_morning as M
from iron_jarvis.hosted import service as S
from iron_jarvis.hosted import store
from iron_jarvis.hosted.events import make
from iron_jarvis.sandbox import room as R
from tests import _sealed_room_fake as F

from ._build_app_helpers_v1409 import client, stop_all
from .test_build_app_history_v1418 import FakeDriver, fake_tool, until
from . import test_reply_evidence as _RE
from .test_reply_evidence import _PageBackend

browsers = _RE.browsers  # 27-a's fixture: the agent browser's one-shot with a stand-in page

#: A FAILURE bound for anything that waits on real work (git, a child), never
#: a speed claim.
WAIT_S = 120.0
PAGE = "http://localhost:5173/"


@pytest.fixture
def app(tmp_path):
    return create_app(str(tmp_path / "home"))


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "App.tsx").write_text("old", encoding="utf-8")
    return folder


def name_page(app, folder: Path, address: str = PAGE, start: str = "") -> None:
    FD.save(app.state.platform.engine, str(folder), FD.VIEW_PAGE,
            {"address": address, **({"start": start} if start else {})})


async def started(app, monkeypatch, work, text, *, order=None, harness="claude-code"):
    svc = S.service_for(app.state.platform)
    drivers = fake_tool(svc, monkeypatch)
    if order is not None:
        real_send = FakeDriver.send_user

        async def send(self, text, files):
            order.append("sent")
            await real_send(self, text, files)

        monkeypatch.setattr(FakeDriver, "send_user", send)
    row = store.create(app.state.platform.engine, harness=harness, folder=str(work))
    await svc.start_turn(row.id, text, "t1")
    await until(lambda: row.id in drivers and drivers[row.id].sent, timeout=WAIT_S)
    return svc, row, drivers


def wrote(svc, sid, folder: Path, name: str, body: str, *, item="w1") -> None:
    """The tool edits a file with its own file tool (and it is on disk)."""
    (folder / name).write_text(body, encoding="utf-8")
    svc._emit(svc.live[sid], make("tool", item=item, kind="edit", name="Edit", title=f"Edit {name}",
                                  path=str(folder / name), status="done",
                                  diff=f"--- a/{name}\n+++ b/{name}\n@@ -1 +1 @@\n-old\n+{body}\n"))


async def reply(svc, sid, text="Done: the button is there.", *, stop="completed"):
    live = svc.live[sid]
    replied = live.turn
    svc._emit(live, make("text_done", item=f"a{len(live.log.read(0)[0])}", text=text))
    svc._emit(live, make("done", stop=stop))
    await until(lambda: live.turn is not replied, timeout=WAIT_S)
    # The after picture (if any) is kept in a task: wait for THAT, not a time.
    await until(lambda: not ET.picturing(sid), timeout=WAIT_S)


def _changed_screen(svc, sid, turn_id: str) -> bool:
    """Does the session's log hold reply ``turn_id``'s record, saying it
    changed a screen file (what ``not_offered`` reads)?"""
    live = svc.live[sid]
    live.log.flush()
    rec = ET.records_of(live.log.read(0)[0]).get(turn_id)
    return rec is not None and E.changed_screen(rec)


def pictures(svc, sid):
    live = svc.live[sid]
    live.log.flush()
    return [e for e in live.log.read(0)[0] if e.get("type") == ET.EVENT]


# --------------------------------------------------------------------------- #
# the folder's page (its defaults)
# --------------------------------------------------------------------------- #
def test_a_folders_page_is_a_page_of_this_pc_and_every_other_writer_keeps_it(app, tmp_path):
    engine = app.state.platform.engine
    folder = str(tmp_path / "proj")
    saved = FD.save(engine, folder, FD.VIEW_PAGE, {"address": "http://localhost:5173/app?x=1", "start": "npm  run dev"})
    assert saved["page"] == {"address": "http://localhost:5173/app?x=1", "start": "npm run dev"}
    FD.save(engine, folder, "code", {"approval_mode": "accept_edits"})
    FD.save_checks(engine, folder, {"command": "npm test", "confirmed_at": "2026-11-29T00:00:00"})
    FD.save_room(engine, folder, {"answer": "no", "at": "2026-11-29T00:00:00"})
    assert FD.read_page(engine, folder) == {"address": "http://localhost:5173/app?x=1", "start": "npm run dev"}
    # Another computer's page is never the folder's page; nor is one command
    # that is really two lines.
    for bad in ({"address": "http://example.com/"}, {"address": "http://192.168.1.5:3000/"},
                {"address": "file:///index.html"}, {"address": "http://user:pw@localhost:3000/"},
                {"address": "http://localhost.example.com/"}, {"address": "http://shoplocalhost:3000/"},
                {"address": PAGE, "start": "npm run dev\nrm -rf x"}, "http://localhost:5173/"):
        with pytest.raises(FD.DefaultsRefused):
            FD.clean_page(bad)
    assert FD.clean_page({"address": "http://app.localhost:8080"})["address"].startswith("http://app.localhost:8080")
    assert FD.clean_page({"address": "http://127.0.0.1:8000/"})["address"] == "http://127.0.0.1:8000/"
    assert FD.clean_page({"address": "http://[::1]:3000/"})["address"].startswith("http://[::1]:3000")


# --------------------------------------------------------------------------- #
# Build › Code: a recorded tool reply
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("harness", S.HARNESSES)
async def test_a_recorded_tool_reply_gets_its_before_and_after_pictures(app, work, browsers, monkeypatch, harness):
    """Every coding tool of Build › Code (the hook is the service's own)."""
    name_page(app, work)
    order: list[str] = []
    real_shot = _PageBackend.screenshot

    async def shot(self, *, jpeg):
        order.append("picture")
        return await real_shot(self, jpeg=jpeg)

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "add a sign-up button and show me it works",
                                       order=order, harness=harness)
    # The before picture was taken BEFORE the tool heard the message.
    assert order[:2] == ["picture", "sent"], order
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    [ev] = pictures(svc, row.id)
    assert ev["for_turn"] == "t1"
    rec = ev["evidence"]
    assert [i["id"] for i in rec["items"]] == ["before", "after"]
    assert rec["screen"] is True and rec["note"] == ""
    home = app.state.platform.config.home
    assert E.picture_file(home, row.id, "t1", "before").read_bytes() == b"PIC:old"
    assert E.picture_file(home, row.id, "t1", "after").read_bytes() == b"PIC:new"
    assert all(i["where"] == "localhost:5173" for i in rec["items"])
    # The kept picture is served to the screen through the session's own route.
    async with client(app) as c:
        got = await c.get(f"/build/app/sessions/{row.id}/evidence/t1/after")
        assert got.status_code == 200 and got.content == b"PIC:new"
        assert (await c.get(f"/build/app/sessions/{row.id}/evidence/t1/nope")).status_code == 404
    await stop_all(app)


async def test_a_reply_that_did_not_ask_is_marked_and_show_me_takes_the_after(app, work, browsers, monkeypatch):
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "add a sign-up button")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    [ev] = pictures(svc, row.id)
    assert ev["evidence"]["items"] == [] and ev["evidence"]["beforeNote"] == E.NOT_ASKED_WORDS
    assert browsers.made == []  # nothing was pictured by itself
    async with client(app) as c:
        got = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
        assert got.status_code == 200, got.text
        assert [i["id"] for i in got.json()["evidence"]["items"]] == ["after"]
        assert got.json()["offer"] is True  # the automatic setting, offered once
        again = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
        assert again.status_code == 409 and again.json()["detail"] == E.HAS_AFTER_WORDS
    # The press's record is the newest for that reply, in the session's log.
    assert [i["id"] for i in pictures(svc, row.id)[-1]["evidence"]["items"]] == ["after"]
    # Deleting the session moves its pictures to the trash (never deleted).
    home = Path(app.state.platform.config.home)
    folder = E.session_folder(home, row.id)
    assert folder.is_dir()
    await svc.delete(row.id)
    assert not folder.exists()
    assert list((home / "trash").glob(f"*/{E.DIRNAME}/{folder.name}/t1/after.png"))
    await stop_all(app)


async def test_show_me_is_refused_in_words_wherever_it_is_not_offered(app, work, browsers, monkeypatch):
    """The route's own refusals (the screen offers Show me only where they
    do not apply): an unknown session or reply, an older reply, a reply that
    changed no screen file, while a reply runs, an archived session, a folder
    whose page was forgotten. Nothing is pictured for any of them."""
    from iron_jarvis.daemon.routes import build_app_evidence as BAE
    from iron_jarvis.daemon.routes import build_evidence as BE

    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, drivers = await started(app, monkeypatch, work, "add a sign-up button")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)  # t1: changed a screen file, not asked (a mark)
    url = f"/build/app/sessions/{row.id}/evidence"

    def heard(text: str) -> bool:
        # H-40 part B (Linux run 50200961065: t3 read "changed no screen
        # file"): a message's pictures are decided as it starts (``ET.begin``,
        # off the loop) and only then does the tool hear it; a reply that
        # ends before that has no record. Wait until the tool HEARD it, as
        # ``started`` does for the first message, not until it runs.
        return any(text in t for t, _f in drivers[row.id].sent)

    async with client(app) as c:
        nobody = await c.post("/build/app/sessions/app_nope/evidence", json={"turn_id": "t1"})
        assert nobody.status_code == 404
        unknown = await c.post(url, json={"turn_id": "nope"})
        assert unknown.status_code == 404 and unknown.json()["detail"] == BE.NO_REPLY
        await svc.start_turn(row.id, "now say hello", "t2")
        await until(lambda: svc.live[row.id].turn is not None and svc.live[row.id].turn.running, timeout=WAIT_S)
        await until(lambda: heard("now say hello"), timeout=WAIT_S)
        running = await c.post(url, json={"turn_id": "t1"})
        assert running.status_code == 409 and running.json()["detail"] == BAE.RUNNING
        await reply(svc, row.id, "Hello.")  # t2: changed nothing
        older = await c.post(url, json={"turn_id": "t1"})
        assert older.status_code == 409 and older.json()["detail"] == BE.NOT_NEWEST
        no_screen = await c.post(url, json={"turn_id": "t2"})
        assert no_screen.status_code == 409 and no_screen.json()["detail"] == BE.NO_SCREEN
        await svc.start_turn(row.id, "make it blue", "t3")
        await until(lambda: svc.live[row.id].turn is not None and svc.live[row.id].turn.running, timeout=WAIT_S)
        await until(lambda: heard("make it blue"), timeout=WAIT_S)
        wrote(svc, row.id, work, "App.tsx", "blue", item="w3")
        await reply(svc, row.id)  # t3: the newest, with a mark
        # And its record says it changed a screen file (what the refusal
        # below reads past).
        await until(lambda: _changed_screen(svc, row.id, "t3"), timeout=WAIT_S)
        FD.save(app.state.platform.engine, str(work), FD.VIEW_PAGE, None)  # forgotten
        no_page = await c.post(url, json={"turn_id": "t3"})
        assert no_page.status_code == 409 and no_page.json()["detail"] == ET.SHOW_ME_NO_PAGE
        name_page(app, work)
        await svc.archive(row.id, True)
        archived = await c.post(url, json={"turn_id": "t3"})
        assert archived.status_code == 409 and archived.json()["detail"] == BAE.ARCHIVED
    assert browsers.made == []  # nothing was pictured for any of them
    await stop_all(app)


async def test_an_after_picture_for_a_session_closed_meanwhile_is_never_written_to_its_old_log(app, work, browsers,
                                                                                         monkeypatch):
    """The record goes into the session's log only while that session is the
    one open: closed (and opened again) while the after is taken, nothing is
    written into the old log."""
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    gate = threading.Event()  # the browser's one-shot runs on a loop of its own
    real_shot = _PageBackend.screenshot
    calls = {"n": 0}

    async def shot(self, *, jpeg):
        calls["n"] += 1
        if calls["n"] == 2:
            await asyncio.to_thread(gate.wait, WAIT_S)
        return await real_shot(self, jpeg=jpeg)

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    old = svc.live[row.id]
    replied = old.turn
    svc._emit(old, make("text_done", item="a1", text="Done."))
    svc._emit(old, make("done", stop="completed"))
    await until(lambda: old.turn is not replied and calls["n"] == 2, timeout=WAIT_S)
    svc.live.pop(row.id)  # closed meanwhile
    gate.set()
    await until(lambda: not ET.picturing(row.id), timeout=WAIT_S)
    for _ in range(20):
        await asyncio.sleep(0)
    old.log.flush()
    events, _total, _dropped = old.log.read(0)
    assert [e for e in events if e.get("type") == ET.EVENT] == []
    svc.live[row.id] = old
    await stop_all(app)


async def test_a_session_deleted_while_its_after_picture_is_taken_keeps_no_picture(app, work, browsers, monkeypatch):
    """Deleted while the reply's after picture is under way: that picture is
    stopped, so nothing of the session is kept outside the trash."""
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    # The browser's one-shot runs on a loop of its own: a thread's event,
    # never an asyncio one, holds it.
    gate = threading.Event()
    real_shot = _PageBackend.screenshot
    calls = {"n": 0}

    async def shot(self, *, jpeg):
        calls["n"] += 1
        if calls["n"] == 2:  # the after: held until the session is deleted
            await asyncio.to_thread(gate.wait, WAIT_S)
        return await real_shot(self, jpeg=jpeg)

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    live = svc.live[row.id]
    replied = live.turn
    svc._emit(live, make("text_done", item="a1", text="Done."))
    svc._emit(live, make("done", stop="completed"))
    await until(lambda: live.turn is not replied and calls["n"] == 2, timeout=WAIT_S)
    home = Path(app.state.platform.config.home)
    folder = E.session_folder(home, row.id)
    await svc.delete(row.id)
    gate.set()
    await until(lambda: not ET.picturing(row.id), timeout=WAIT_S)
    # Let anything the cancelled picture still had in hand settle (a few turns
    # of the loop, never a time).
    for _ in range(20):
        await asyncio.sleep(0)
    assert not folder.exists(), list(folder.rglob("*"))
    assert list((home / "trash").glob(f"*/{E.DIRNAME}/{folder.name}/t1/before.png"))
    await stop_all(app)


async def test_a_show_me_press_under_way_when_the_session_is_deleted_keeps_nothing(app, work, browsers, monkeypatch):
    from iron_jarvis.daemon.routes import build_app_evidence as BAE

    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "add a sign-up button")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    gate = threading.Event()  # the browser's one-shot runs on a loop of its own
    real_shot = _PageBackend.screenshot
    calls = {"n": 0}

    async def shot(self, *, jpeg):
        calls["n"] += 1
        await asyncio.to_thread(gate.wait, WAIT_S)
        return await real_shot(self, jpeg=jpeg)

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    home = Path(app.state.platform.config.home)
    folder = E.session_folder(home, row.id)
    async with client(app) as c:
        press = asyncio.ensure_future(c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"}))
        await until(lambda: calls["n"] == 1, timeout=WAIT_S)
        await svc.delete(row.id)
        gate.set()
        got = await press
    assert got.status_code == 409 and got.json()["detail"] == BAE.DELETED
    assert not folder.exists(), list(folder.rglob("*"))
    await stop_all(app)


async def test_a_folder_with_no_page_or_a_reply_with_no_screen_change_gets_nothing(app, work, browsers, monkeypatch):
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    assert pictures(svc, row.id) == [] and browsers.made == []
    await stop_all(app)


async def test_a_reply_that_changed_no_screen_file_keeps_no_before(app, work, browsers, monkeypatch):
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "notes.py", "x = 1")
    await reply(svc, row.id)
    assert pictures(svc, row.id) == []
    assert E.reply_folder(app.state.platform.config.home, row.id, "t1").exists() is False
    await stop_all(app)


async def test_nothing_is_pictured_under_emergency_stop_in_build_code(app, work, browsers, monkeypatch):
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    assert len(browsers.made) == 1  # the before, taken before the tool heard it
    app.state.platform.config.autonomy_kill_switch = True
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    [ev] = pictures(svc, row.id)
    assert [i["id"] for i in ev["evidence"]["items"]] == ["before"]
    assert ET.EMERGENCY_AFTER_WORDS in ev["evidence"]["note"]
    assert len(browsers.made) == 1  # no browser started for the after
    pages: list = []
    real_page = ET.page_of
    monkeypatch.setattr(ET, "page_of", lambda *a, **k: pages.append(a) or real_page(*a, **k))
    async with client(app) as c:
        got = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
        assert got.status_code == 409 and got.json()["detail"] == ET.SHOW_ME_EMERGENCY
    assert len(browsers.made) == 1
    assert pages == []  # refused at once: not even the folder's page was read
    await stop_all(app)


async def test_nothing_is_pictured_when_emergency_stop_was_on_from_the_start(app, work, browsers, monkeypatch):
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    app.state.platform.config.autonomy_kill_switch = True
    early: list = []
    monkeypatch.setattr(ET, "_early_unless_stopped", lambda *a: early.append(a))
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    [ev] = pictures(svc, row.id)
    assert ev["evidence"]["items"] == [] and ev["evidence"]["note"] == ET.EMERGENCY_PICTURES_WORDS
    assert browsers.made == [] and early == []  # the before picture was never even started
    await stop_all(app)


async def test_emergency_stop_pressed_as_the_message_begins_keeps_no_before(app, work, browsers, monkeypatch):
    """Pressed while the before picture is being taken (before the tool hears
    the message): that picture is never kept, and no after is taken."""
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    cfg = app.state.platform.config
    real_early = E._early_take

    async def pressed(address):
        cfg.autonomy_kill_switch = True
        return await real_early(address)

    monkeypatch.setattr(E, "_early_take", pressed)
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    [ev] = pictures(svc, row.id)
    assert ev["evidence"]["items"] == [] and ev["evidence"]["note"] == ET.EMERGENCY_PICTURES_WORDS
    assert E.picture_file(app.state.platform.config.home, row.id, "t1", "before") is None
    assert len(browsers.made) <= 1  # at most the one started before the stop
    await stop_all(app)


class _PressDuring:
    """Stands in for a module's ``asyncio`` (review 3): Emergency stop is
    pressed during the module's ``k``-th own wait (``asyncio.to_thread``) —
    as it begins (``end`` False) or once its work returned (``end`` True) —
    or as a task named ``task_prefix…`` is created (before it ever runs).
    Every other name is asyncio's own."""

    def __init__(self, cfg, events, k=0, end=False, task_prefix=""):
        self.cfg, self.events, self.k, self.end, self.task_prefix = cfg, events, k, end, task_prefix
        self.waits: list[str] = []

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def press(self):
        self.cfg.autonomy_kill_switch = True
        self.events.append("press")

    async def to_thread(self, fn, /, *args, **kwargs):
        name = getattr(fn, "__name__", type(fn).__name__)
        if fn is ET._unless_stopped:  # the start it guards
            name += ":" + getattr(args[1], "__name__", "start")
        self.waits.append(name)
        hit = len(self.waits) == self.k
        if hit and not self.end:
            self.press()
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        finally:
            if hit and self.end:
                self.press()

    def get_running_loop(self):
        loop, outer = asyncio.get_running_loop(), self

        class _Loop:
            def __getattr__(self, name):
                return getattr(loop, name)

            def create_task(self, coro, *, name=None, **kw):
                if outer.task_prefix and str(name or "").startswith(outer.task_prefix):
                    outer.press()  # after the read that let it start, before it runs
                return loop.create_task(coro, name=name, **kw)

        return _Loop()


async def test_emergency_stop_pressed_as_the_before_picture_is_started_starts_no_browser(app, work, browsers,
                                                                                        monkeypatch):
    """Review 3: pressed after ``begin`` read the stop (off) and before the
    before picture's own task ran — the task reads it again as its first
    step: no browser starts, and the record says why."""
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    events: list[str] = []
    monkeypatch.setattr(ET, "asyncio", _PressDuring(app.state.platform.config, events,
                                                    task_prefix="build-app-before-picture"))
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    assert events == ["press"]
    [ev] = pictures(svc, row.id)
    assert ev["evidence"]["items"] == [] and ev["evidence"]["note"] == ET.EMERGENCY_PICTURES_WORDS
    assert browsers.made == []  # no browser started after the press
    await stop_all(app)


async def test_emergency_stop_pressed_while_the_before_is_taken_keeps_no_before(app, work, browsers, monkeypatch):
    """Pressed AFTER hold read the stop (off) and while it waits for the
    before picture: that picture is never kept, and no after is taken."""
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    cfg = app.state.platform.config
    real_early = E._early_take

    async def pressed_meanwhile(address):
        got = await real_early(address)
        # hold has set ``held`` and read the stop in the same step, and now
        # waits for this picture: the stop is pressed only then.
        await until(lambda: any(st.held for st in ET._TURNS.values()), timeout=WAIT_S)
        cfg.autonomy_kill_switch = True
        return got

    monkeypatch.setattr(E, "_early_take", pressed_meanwhile)
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    [ev] = pictures(svc, row.id)
    assert ev["evidence"]["items"] == [] and ev["evidence"]["note"] == ET.EMERGENCY_PICTURES_WORDS
    assert E.picture_file(app.state.platform.config.home, row.id, "t1", "before") is None
    assert len(browsers.made) == 1  # only the before, taken before the stop
    await stop_all(app)


async def test_emergency_stop_pressed_while_the_after_is_taken_keeps_no_after(app, work, browsers, monkeypatch):
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    cfg = app.state.platform.config
    real_shot = _PageBackend.screenshot
    calls = {"n": 0}

    async def shot(self, *, jpeg):
        calls["n"] += 1
        got = await real_shot(self, jpeg=jpeg)
        if calls["n"] == 2:  # the after: the stop is pressed while it is taken
            cfg.autonomy_kill_switch = True
        return got

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    assert calls["n"] == 2
    [ev] = pictures(svc, row.id)
    assert [i["id"] for i in ev["evidence"]["items"]] == ["before"]
    assert ET.EMERGENCY_AFTER_WORDS in ev["evidence"]["note"]
    assert E.picture_file(app.state.platform.config.home, row.id, "t1", "after") is None
    await stop_all(app)


async def test_emergency_stop_pressed_while_show_me_takes_the_picture_keeps_nothing(app, work, browsers, monkeypatch):
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "add a sign-up button")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)  # a mark: Show me is offered
    cfg = app.state.platform.config
    real_shot = _PageBackend.screenshot

    async def shot(self, *, jpeg):
        got = await real_shot(self, jpeg=jpeg)
        cfg.autonomy_kill_switch = True
        return got

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    async with client(app) as c:
        got = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
    assert got.status_code == 409 and got.json()["detail"] == ET.SHOW_ME_EMERGENCY
    assert E.picture_file(app.state.platform.config.home, row.id, "t1", "after") is None
    assert len(browsers.made) == 1
    await stop_all(app)


@pytest.mark.parametrize("where", ["page", "lock"])
async def test_emergency_stop_pressed_while_show_me_waits_its_turn_starts_no_browser(app, work, browsers,
                                                                                    monkeypatch, where):
    """Review 3: pressed after Show me's first look at the stop — while it
    reads the folder's page, or while it waits for the press before it in
    the same session (its lock) — the stop is read again right before the
    browser starts: none starts, and nothing is kept."""
    from iron_jarvis.daemon.routes import build_app_evidence as BAE

    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "add a sign-up button")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)  # a mark: Show me is offered
    assert browsers.made == []
    cfg = app.state.platform.config

    class PressedWhileItWaited(asyncio.Lock):
        async def acquire(self):
            got = await super().acquire()
            cfg.autonomy_kill_switch = True
            return got

    if where == "lock":
        BAE._LOCKS[row.id] = PressedWhileItWaited()
    else:
        real_page = ET.page_of

        def page_then_pressed(engine, folder, **kw):  # H-25 review: the app's settings ride along
            got = real_page(engine, folder, **kw)
            cfg.autonomy_kill_switch = True
            return got

        monkeypatch.setattr(ET, "page_of", page_then_pressed)
    try:
        async with client(app) as c:
            got = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
    finally:
        BAE._LOCKS.pop(row.id, None)
    assert got.status_code == 409 and got.json()["detail"] == ET.SHOW_ME_EMERGENCY
    assert browsers.made == []  # no browser started after the press
    assert E.picture_file(app.state.platform.config.home, row.id, "t1", "after") is None
    await stop_all(app)


async def test_a_session_on_its_own_copy_of_the_folder_is_never_pictured(app, work, tmp_path, browsers, monkeypatch):
    """22-b: a session on its own branch works in its own copy; the folder's
    page shows the picked folder itself. Asked for, the reply says so (and
    Show me is refused in words); not asked, nothing at all."""
    import json

    name_page(app, work)  # the folder the user PICKED names its page
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "App.tsx").write_text("old", encoding="utf-8")
    _PageBackend.watch = work / "App.tsx"
    svc = S.service_for(app.state.platform)
    drivers = fake_tool(svc, monkeypatch)
    facts = {"worktree": str(copy), "repo": str(work), "branch": "ij/make-it-blue", "checkout": str(work)}
    row = store.create(app.state.platform.engine, harness="claude-code", folder=str(copy), git_json=json.dumps(facts))
    assert ET.own_copy(row) and ET._picked(row) == str(work)
    await svc.start_turn(row.id, "make it blue and show me it works", "t1")
    await until(lambda: row.id in drivers and drivers[row.id].sent, timeout=WAIT_S)
    wrote(svc, row.id, copy, "App.tsx", "new")
    await reply(svc, row.id)
    [ev] = pictures(svc, row.id)
    assert ev["evidence"] == {"kind": "pictures", "screen": True, "items": [], "note": ET.OWN_COPY_WORDS}
    assert browsers.made == []
    async with client(app) as c:
        got = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
        assert got.status_code == 409 and got.json()["detail"] == ET.OWN_COPY_WORDS
        await svc.start_turn(row.id, "now make it red", "t2")
        await until(lambda: svc.live[row.id].turn is not None and svc.live[row.id].turn.running, timeout=WAIT_S)
        wrote(svc, row.id, copy, "App.tsx", "red", item="w2")
        await reply(svc, row.id)
        # Not asked: no mark (its Show me would show the folder itself).
        assert [e["for_turn"] for e in pictures(svc, row.id)] == ["t1"]
        refused = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t2"})
        assert refused.status_code == 409 and refused.json()["detail"] == ET.OWN_COPY_WORDS
    assert browsers.made == []
    await stop_all(app)


async def test_the_folders_page_is_never_set_through_the_defaults_route(app, tmp_path):
    """Its start command runs by itself at night: it is named in chat only,
    on the card that shows the command (the defaults route refuses it)."""
    from iron_jarvis.daemon.routes import build_folder_defaults as BFD

    folder = tmp_path / "proj"
    folder.mkdir()
    url = "/build/folders/defaults"
    async with client(app) as c:
        for defaults in ({"address": "http://localhost:5173", "start": "echo page-ran"},
                         {"address": "http://localhost:5173"}, None):
            got = await c.put(url, json={"folder": str(folder), "view": "page", "defaults": defaults})
            assert got.status_code == 400 and got.json()["detail"] == BFD.PAGE_IN_CHAT, defaults
        # Every other view still saves there.
        kept = await c.put(url, json={"folder": str(folder), "view": "branch", "defaults": {"work": "branch"}})
        assert kept.status_code == 200, kept.text
    assert FD.read_page(app.state.platform.engine, str(folder)) is None


def test_a_picture_kept_for_a_session_deleted_meanwhile_follows_it_to_the_trash(tmp_path):
    """A cancelled task cannot stop a thread already keeping a picture: once
    the session is deleted, what that thread kept goes to the trash too."""
    home = tmp_path / "home"
    sid = "app_deleted_meanwhile"
    ET.forget(sid)
    try:
        with pytest.raises(E.PictureProblem):
            ET._keep(home, sid, "t1", "after", b"PIC:new", PAGE, [], "2026-12-12T00:00:00")
        assert not E.session_folder(home, sid).exists()
        assert list((home / "trash").glob(f"*/{E.DIRNAME}/*/t1/after.png"))
    finally:
        ET._GONE.discard(sid)


async def test_show_me_kept_as_its_session_is_deleted_keeps_nothing(app, work, browsers, monkeypatch):
    """Deleted after Show me's last look and before its picture is kept:
    what was kept follows the session's pictures to the trash."""
    from iron_jarvis.daemon.routes import build_app_evidence as BAE

    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "add a sign-up button")
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id)
    home = Path(app.state.platform.config.home)
    real_save = E._save

    def deleted_then_kept(h, thread_id, *a, **k):
        # The delete's two steps land just before the picture does.
        ET.forget(thread_id)
        E.trash_session_evidence(h, thread_id)
        return real_save(h, thread_id, *a, **k)

    monkeypatch.setattr(E, "_save", deleted_then_kept)
    try:
        async with client(app) as c:
            got = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
        assert got.status_code == 409 and got.json()["detail"] == BAE.DELETED
        assert not E.session_folder(home, row.id).exists()
        assert list((home / "trash").glob(f"*/{E.DIRNAME}/*/t1/after.png"))
    finally:
        ET._GONE.discard(row.id)
    await stop_all(app)


async def test_a_reply_that_did_not_finish_keeps_no_picture(app, work, browsers, monkeypatch):
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "show me it works")
    assert len(browsers.made) == 1  # its before was taken
    wrote(svc, row.id, work, "App.tsx", "new")
    await reply(svc, row.id, stop="interrupted")
    assert pictures(svc, row.id) == []
    assert E.reply_folder(app.state.platform.config.home, row.id, "t1").exists() is False
    assert len(browsers.made) == 1  # no after picture
    await stop_all(app)


async def test_the_next_message_waits_for_the_reply_befores_after_picture(app, work, browsers, monkeypatch):
    """The next message reaches the tool only once the reply before it has its
    after picture, so that picture shows the page as THAT reply left it. The
    after picture is held back until the next message's hold has run as far
    as it can by itself (turns of the loop, never a time): that hold must
    still be WAITING for the picture then; released, the picture is kept and
    the message is sent after it."""
    name_page(app, work)
    _PageBackend.watch = work / "App.tsx"
    order: list[str] = []
    real_shot = _PageBackend.screenshot
    calls = {"n": 0}
    # The browser's one-shot runs on a loop of its own: a thread's event.
    release = threading.Event()

    async def shot(self, *, jpeg):
        calls["n"] += 1
        if calls["n"] != 2:
            return await real_shot(self, jpeg=jpeg)
        order.append("after-start")
        assert await asyncio.to_thread(release.wait, WAIT_S), "the after picture was never released"
        got = await real_shot(self, jpeg=jpeg)
        order.append("after-done")
        return got

    real_hold = ET.hold

    async def watched_hold(svc, live, turn):
        if str(getattr(turn, "id", "")) != "t2":
            return await real_hold(svc, live, turn)
        held = asyncio.ensure_future(real_hold(svc, live, turn))
        for _ in range(200):  # as far as it runs by itself
            if held.done():
                break
            await asyncio.sleep(0)
        order.append("hold-done-early" if held.done() else "hold-waiting")
        release.set()
        await held

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    monkeypatch.setattr(ET, "hold", watched_hold)
    svc, row, _drivers = await started(app, monkeypatch, work, "add the button and show me it works", order=order)
    wrote(svc, row.id, work, "App.tsx", "new")
    live = svc.live[row.id]
    replied = live.turn
    svc._emit(live, make("text_done", item="a1", text="Added it."))
    svc._emit(live, make("done", stop="completed"))
    await until(lambda: live.turn is not replied and "after-start" in order, timeout=WAIT_S)
    await svc.start_turn(row.id, "now make it blue", "t2")
    await until(lambda: order.count("sent") == 2, timeout=WAIT_S)
    assert "hold-waiting" in order, order
    sent = [i for i, x in enumerate(order) if x == "sent"]
    assert order.index("after-done") < sent[1], order
    await until(lambda: not ET.picturing(row.id), timeout=WAIT_S)
    t1 = [e for e in pictures(svc, row.id) if e["for_turn"] == "t1"]
    assert [i["id"] for i in t1[-1]["evidence"]["items"]] == ["before", "after"]
    await stop_all(app)


def test_a_branched_session_keeps_the_mark_never_the_pictures():
    from iron_jarvis.hosted.branching import _stripped

    ev = make(ET.EVENT, for_turn="t1", evidence={
        "kind": "pictures", "screen": True, "items": [{"id": "after", "label": "After", "where": "x", "at": "", "sha": "a"}],
        "note": ""})
    out = _stripped(ev)
    assert out["evidence"]["items"] == [] and out["evidence"]["note"] == E.BRANCHED_WORDS


# --------------------------------------------------------------------------- #
# the night: the settle step pictures the page
# --------------------------------------------------------------------------- #
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cmd(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


def _page_command(port: int, marker: Path) -> str:
    """A page that answers on ``port`` and ENDS BY ITSELF after 20 s (never a
    long-running child, even if nothing stopped it); it writes its pid."""
    return _cmd(
        "import http.server as h,os,threading,time;"
        f"open(r'{marker}','w').write(str(os.getpid()));"
        f"s=h.HTTPServer(('127.0.0.1',{port}),h.SimpleHTTPRequestHandler);"
        "threading.Thread(target=s.serve_forever,daemon=True).start();time.sleep(20)"
    )


def _local(h: int, m: int = 0):
    from datetime import datetime

    return datetime(2026, 10, 26, h, m).astimezone()


@pytest.fixture
def night_app(tmp_path, monkeypatch):
    from tests.test_build_git_v1375 import no_real_gh

    no_real_gh(monkeypatch)
    eng = F.install(tmp_path, monkeypatch)
    app = create_app(str(tmp_path / "home"))
    monkeypatch.setattr(N, "CLOCK", lambda: _local(23, 30))
    yield app, eng
    R.reset_for_tests()


async def _ended(app, task_id: str) -> dict:
    from iron_jarvis.daemon.routes import night as night_routes

    d = app.state.d
    end = asyncio.get_running_loop().time() + WAIT_S
    while asyncio.get_running_loop().time() < end:
        await night_routes.settle_running(d)
        task = N.get_task(app.state.platform.engine, task_id)
        if task["state"] in N.ENDED:
            return task
        await asyncio.sleep(0.1)
    raise AssertionError(f"night task {task_id} did not end")


async def _night_task(app, repo: Path, words: str, file_name: str):
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_build_sessions_v1367 import Script, asgi, wire

    wire(app, Script([
        [ToolCall(id="c1", name="Bash", arguments={"command": _cmd(f"open('{file_name}','w').write('new')")})],
        f"Done: wrote {file_name}.",
    ]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": words})
    assert status == 201, task
    return task, night_routes


def _alive(pid: int) -> bool:
    import psutil

    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


async def test_a_night_tasks_row_carries_its_picture_and_the_page_is_stopped(tmp_path, night_app, browsers,
                                                                             monkeypatch):
    from iron_jarvis.core import procs
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = night_app
    # Every child's handle is held here, so a page the settle step did not
    # stop would still run (a dropped handle closes its job, which would end
    # it and hide the missing stop).
    held: list = []
    real_spawn = procs.spawn

    def keep(*a, **k):
        proc = real_spawn(*a, **k)
        held.append(proc)
        return proc

    monkeypatch.setattr(procs, "spawn", keep)
    repo = make_repo(tmp_path / "proj")
    port = _free_port()
    marker = tmp_path / "page-pid.txt"
    name_page(app, repo, f"http://127.0.0.1:{port}/", _page_command(port, marker))
    task, night_routes = await _night_task(app, repo, "PAGE-ONE: change the page", "index.html")
    _PageBackend.watch = None
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]]
    done = await _ended(app, task["id"])
    # The page was started by the settle step (its own child), pictured once,
    # and stopped: the child it started is gone.
    assert marker.exists(), done["notes"]
    pid = int(marker.read_text())
    assert not _alive(pid)
    assert [b.url() for b in browsers.made] == [f"http://127.0.0.1:{port}/"]
    row = M.summary_row(done)
    pic = row["picture"]
    assert pic and pic["thread_id"] == done["thread_id"] and pic["id"] == "after", (row["picture_note"], row["notes"])
    assert pic["where"] == f"127.0.0.1:{port}"
    # The picture is on the task's reply line too (Chat › Code shows it).
    from iron_jarvis.harness import sessions as HS

    msgs = HS._messages(HS.get_row(app.state.platform.engine, done["thread_id"]))
    line = N.last_reply_line(msgs)
    assert [i["id"] for i in line["evidence"]["items"]] == ["after"]
    assert line["evidence"]["beforeNote"] == E.NIGHT_WORDS
    home = app.state.platform.config.home
    assert E.picture_file(home, done["thread_id"], pic["turn"], "after").read_bytes().startswith(b"PIC:")
    # The picture never leaves this PC: the notice's shared row carries none.
    assert M.shared_row(row)["picture"] is None
    assert setup_of(app, done["thread_id"]).get("git", {}).get("worktree")
    for proc in held:
        procs.kill_tree(proc)
        procs.release(proc)


async def test_a_night_task_with_no_page_named_says_why_and_starts_nothing(tmp_path, night_app, browsers):
    from tests.test_build_git_v1375 import make_repo

    app, _eng = night_app
    repo = make_repo(tmp_path / "proj")
    task, night_routes = await _night_task(app, repo, "PAGE-TWO", "index.html")
    await night_routes.night_pass(app.state.d)
    done = await _ended(app, task["id"])
    row = M.summary_row(done)
    assert row["picture"] is None and row["picture_note"] == ET.NO_PAGE_NAMED_WORDS
    assert browsers.made == []


async def test_a_night_task_that_changed_no_screen_file_says_nothing(tmp_path, night_app, browsers):
    from tests.test_build_git_v1375 import make_repo

    app, _eng = night_app
    repo = make_repo(tmp_path / "proj")
    name_page(app, repo)
    task, night_routes = await _night_task(app, repo, "PAGE-THREE", "notes.py")
    await night_routes.night_pass(app.state.d)
    done = await _ended(app, task["id"])
    row = M.summary_row(done)
    assert row["picture"] is None and row["picture_note"] == ""
    assert browsers.made == []


async def test_a_sealed_night_tasks_picture_comes_through_the_page_door(tmp_path, night_app, browsers):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import asgi

    app, eng = night_app
    repo = make_repo(tmp_path / "proj")
    # The page "in the room" says it listens the way the fake engine reads a
    # room's ports (its /proc/net/tcp), and ends by itself after 20 s.
    listening = eng.state / "listening.txt"
    # Its start also writes a file of its own into the task's copy (the room
    # works on that copy): put back once it is stopped, never committed.
    start = _cmd(f"import time;open(r'{listening}','w').write('5173');open('page-made.txt','w').write('x');"
                 "time.sleep(20)")
    name_page(app, repo, "http://localhost:5173/shop", start)
    status, _view = await asgi(app, "POST", "/build/night/room", {
        "folder": str(repo), "answer": "yes", "image": "alpine:3.20", "prepare": "", "dep_paths": []})
    assert status == 200
    task, night_routes = await _night_task(app, repo, "SEALED-PAGE", "page.html")
    await night_routes.night_pass(app.state.d)
    done = await _ended(app, task["id"])
    calls = eng.calls()
    # The page was started IN THE ROOM (the engine's exec, kept open) and its
    # tree stopped there by its token.
    starts = [c for c in calls if c[:2] == ["exec", "-i"] and c[-1] == start]
    assert len(starts) == 1, calls
    token = starts[0][-2]
    assert any(c[:1] == ["exec"] and "kill -KILL" in " ".join(c) and c[-1] == token for c in calls)
    # The picture came through the page door: a port of this PC that leads
    # into the room — never the page's own address on this PC.
    [b] = browsers.made
    assert b.url().startswith("http://127.0.0.1:") and b.url().endswith("/shop")
    assert ":5173" not in b.url()
    row = M.summary_row(done)
    assert row["picture"] and row["picture"]["where"] == "localhost:5173/shop", row["picture_note"]
    commit = done["morning"]["commit"]
    assert commit and _git_out(repo, "show", "--name-only", "--format=", commit["sha"]).split() == ["page.html"]
    said = " ".join(str(n) for n in done["notes"])
    assert 'changed "page-made.txt"' in said and "put it back" in said, said
    assert list((Path(app.state.platform.config.home) / "trash").glob("*/night-page/*/page-made.txt"))


async def test_a_sealed_task_with_no_room_never_starts_the_page_on_this_pc(tmp_path, app, browsers, monkeypatch):
    from iron_jarvis.core import procs

    spawned: list = []
    monkeypatch.setattr(procs, "spawn", lambda *a, **k: spawned.append(a) or (_ for _ in ()).throw(AssertionError))

    def no_room(*_a, **_k):
        raise R.RoomRefused("the engine is not running")

    monkeypatch.setattr(ET, "_room_for", no_room)
    folder = tmp_path / "proj"
    folder.mkdir()
    (folder / "index.html").write_text("x", encoding="utf-8")
    got = await ET.night_picture(
        app.state.platform, thread="t-sealed", turn_id="turn-1", page={"address": PAGE, "start": "npm run dev"},
        worktree=str(folder), sealed_spec={"image": "alpine:3.20", "deps": []},
        session_id="build:t-sealed", local_only=False, env=None, stopped="")
    assert got == {"picture": None, "note": ET.SEALED_NO_ROOM_WORDS}
    assert ET.SEALED_NO_ROOM_WORDS == "No picture: the page was not started outside the sealed room."
    assert spawned == [] and browsers.made == []


async def test_another_program_at_the_pages_address_is_never_pictured(tmp_path, app, browsers, monkeypatch):
    from iron_jarvis.core import procs

    spawned: list = []
    monkeypatch.setattr(procs, "spawn", lambda *a, **k: spawned.append(a) or (_ for _ in ()).throw(AssertionError))
    other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    other.bind(("127.0.0.1", 0))
    other.listen(1)
    port = int(other.getsockname()[1])
    try:
        got = await ET.night_picture(
            app.state.platform, thread="bs_x", turn_id="t1",
            page={"address": f"http://127.0.0.1:{port}/", "start": "npm run dev"},
            worktree=str(tmp_path), sealed_spec=None, session_id="build:bs_x", local_only=False, env=None,
        )
    finally:
        other.close()
    assert got == {"picture": None, "note": ET.PORT_TAKEN_WORDS.format(where=f"127.0.0.1:{port}")}
    assert spawned == [] and browsers.made == []


async def test_nothing_starts_under_emergency_stop_at_night(tmp_path, app, browsers, monkeypatch):
    from iron_jarvis.core import procs

    spawned: list = []
    monkeypatch.setattr(procs, "spawn", lambda *a, **k: spawned.append(a) or (_ for _ in ()).throw(AssertionError))
    folder = tmp_path / "proj"
    folder.mkdir()
    app.state.platform.config.autonomy_kill_switch = True
    for sealed in (None, {"image": "alpine:3.20", "deps": []}):
        got = await ET.night_picture(
            app.state.platform, thread="t-e", turn_id="turn-1", page={"address": PAGE, "start": "npm run dev"},
            worktree=str(folder), sealed_spec=sealed, session_id="build:t-e",
            local_only=False, env=None, stopped="")
        assert got == {"picture": None, "note": ET.EMERGENCY_WORDS}
    assert spawned == [] and browsers.made == []


async def test_emergency_stop_pressed_while_the_page_is_looked_at_starts_nothing(tmp_path, app, browsers, monkeypatch):
    """The stop is read again before the page's start is got ready: pressed
    while the port (or the room's ports) is read, nothing starts and the
    task's changes are not even set aside."""
    from iron_jarvis.core import procs

    spawned: list = []
    set_aside: list = []
    monkeypatch.setattr(procs, "spawn", lambda *a, **k: spawned.append(a) or (_ for _ in ()).throw(AssertionError))
    monkeypatch.setattr(ET, "set_aside", lambda worktree: set_aside.append(worktree) or {})
    cfg = app.state.platform.config

    def port_read(port, session_id):
        cfg.autonomy_kill_switch = True
        return "free"

    monkeypatch.setattr(ET, "_port_state", port_read)

    class Room:
        name = "ij-room-x"

        def listening(self):
            cfg.autonomy_kill_switch = True
            return []

        def program_argv(self, *a, **k):
            raise AssertionError("nothing starts in the room under Emergency stop")

        def kill_command(self, token):
            return None

    monkeypatch.setattr(ET, "_room_for", lambda *a, **k: Room())
    for sealed in (None, {"image": "alpine:3.20", "deps": []}):
        cfg.autonomy_kill_switch = False
        got = await ET.night_picture(
            app.state.platform, thread="t-e", turn_id="turn-1", page={"address": PAGE, "start": "npm run dev"},
            worktree=str(tmp_path), sealed_spec=sealed, session_id="build:t-e", local_only=False, env=None,
            copy=True)
        assert got == {"picture": None, "note": ET.EMERGENCY_WORDS}, sealed
    assert spawned == [] and browsers.made == [] and set_aside == []


class _StartedPage:
    """A started page's handle (nothing runs): the wait reads ``poll``."""

    pid = 4_000_000
    stdin = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


class _Room:
    """A sealed room whose ports are read by ``listening`` (each read is
    counted); the page is started in it once."""

    name = "ij-room-x"

    def __init__(self, on_look):
        self.looks = 0
        self.on_look = on_look
        self.killed: list[str] = []

    def listening(self):
        self.looks += 1
        return [] if self.looks == 1 else self.on_look()

    def program_argv(self, start, *, cwd, token):
        return ["engine", "exec", "-i", self.name, "sh", "-c", start, token]

    def kill_command(self, token):
        self.killed.append(token)


@pytest.mark.parametrize("listens", [False, True])
@pytest.mark.parametrize("sealed", [False, True])
async def test_emergency_stop_pressed_while_the_started_page_comes_up_takes_no_picture(
        tmp_path, app, browsers, monkeypatch, sealed, listens):
    """Pressed AFTER the page was started for the picture — while it comes up
    (``listens`` False: the next look of the wait sees the stop) or as it
    first answers (True: the look right before the picture sees it): the page
    is stopped at once and nothing is pictured, on this PC and in the room.
    A sealed room's ports are looked at every ``ROOM_LOOK_S``, this PC's every
    ``LOOK_S``."""
    from iron_jarvis.core import procs

    cfg = app.state.platform.config
    cfg.autonomy_kill_switch = False
    started_pages: list = []
    stopped: list = []
    pauses: list[float] = []

    def spawn(*a, **k):
        started_pages.append(a)
        return _StartedPage()

    async def pause(s):
        pauses.append(s)

    def press_and_answer():
        cfg.autonomy_kill_switch = True
        return listens

    monkeypatch.setattr(procs, "spawn", spawn)
    monkeypatch.setattr(ET, "_stop", lambda proc: stopped.append(proc))
    monkeypatch.setattr(ET, "PAUSE", pause)
    room = _Room(lambda: [5173] if press_and_answer() else [])
    monkeypatch.setattr(ET, "_room_for", lambda *a, **k: room)
    monkeypatch.setattr(ET, "_port_state", lambda port, session_id: "free")
    monkeypatch.setattr(ET, "_tree_listens", lambda proc, port: press_and_answer())
    got = await ET.night_picture(
        app.state.platform, thread="t-e", turn_id="turn-1", page={"address": PAGE, "start": "npm run dev"},
        worktree=str(tmp_path), sealed_spec={"image": "alpine:3.20", "deps": []} if sealed else None,
        session_id="build:t-e", local_only=False, env={})
    assert got == {"picture": None, "note": ET.EMERGENCY_STOPPED_WORDS}
    assert len(started_pages) == 1 and len(stopped) == 1  # started once, and stopped
    assert browsers.made == []
    if sealed:
        assert len(room.killed) == 1  # its tree in the room stopped by its token
    assert pauses == ([] if listens else [ET.ROOM_LOOK_S if sealed else ET.LOOK_S])
    assert ET.ROOM_LOOK_S >= 1.0  # one engine program per look: never four a second


async def test_emergency_stop_pressed_while_the_night_picture_is_taken_keeps_nothing(tmp_path, app, browsers,
                                                                                    monkeypatch):
    cfg = app.state.platform.config

    async def take(address, local_only):
        cfg.autonomy_kill_switch = True
        return b"PIC:x", [], "2026-12-12T00:00:00"

    monkeypatch.setattr(ET, "_take", take)
    monkeypatch.setattr(ET, "_port_state", lambda port, session_id: "task")  # the task's own page: nothing starts
    got = await ET.night_picture(
        app.state.platform, thread="t-e", turn_id="turn-1", page={"address": PAGE, "start": "npm run dev"},
        worktree=str(tmp_path), sealed_spec=None, session_id="build:t-e", local_only=False, env={})
    assert got == {"picture": None, "note": ET.EMERGENCY_NOT_KEPT_WORDS}
    assert E.picture_file(app.state.platform.config.home, "t-e", "turn-1", "after") is None


@pytest.mark.parametrize("inside", ["set_aside", "build_env", "room set_aside", "program_argv"])
async def test_emergency_stop_pressed_while_the_page_is_got_ready_starts_nothing(tmp_path, app, browsers,
                                                                                  monkeypatch, inside):
    """Review 3: pressed AFTER the stop was read and while the page's start
    is got ready — the task's changes set aside (a git read of up to 5,000
    files), the environment built, the room's line made (an engine call) —
    the page's command never starts, on this PC or in the room, and what was
    set aside is put back by the same ``finally``."""
    from iron_jarvis.core import procs
    from iron_jarvis.sandbox import native

    cfg = app.state.platform.config
    cfg.autonomy_kill_switch = False
    spawned: list = []
    put: list = []

    def press():
        cfg.autonomy_kill_switch = True

    def set_aside(worktree):
        if inside in ("set_aside", "room set_aside"):
            press()
        return {}

    def build_env(*_a, **_k):
        if inside == "build_env":
            press()
        return {}

    class Room(_Room):
        def program_argv(self, start, *, cwd, token):
            if inside == "program_argv":
                press()
            return super().program_argv(start, cwd=cwd, token=token)

    room = Room(lambda: [])
    monkeypatch.setattr(procs, "spawn", lambda *a, **k: spawned.append(a) or _StartedPage())
    monkeypatch.setattr(ET, "_stop", lambda proc: None)
    monkeypatch.setattr(ET, "set_aside", set_aside)
    monkeypatch.setattr(ET, "put_back", lambda worktree, before, **k: put.append(before) or {
        "put_back": [], "not_put_back": [], "unchecked": False})
    monkeypatch.setattr(native, "build_env", build_env)
    monkeypatch.setattr(ET, "_port_state", lambda port, session_id: "free")
    monkeypatch.setattr(ET, "_room_for", lambda *a, **k: room)
    sealed = inside in ("room set_aside", "program_argv")
    got = await ET.night_picture(
        app.state.platform, thread="t-e", turn_id="turn-1", page={"address": PAGE, "start": "npm run dev"},
        worktree=str(tmp_path), sealed_spec={"image": "alpine:3.20", "deps": []} if sealed else None,
        session_id="build:t-e", local_only=False, env=None, copy=True)
    assert got == {"picture": None, "note": ET.EMERGENCY_WORDS}
    assert spawned == [] and browsers.made == []
    assert put == [{}]  # what was set aside is put back
    assert room.killed == []  # nothing started in the room, so nothing to stop there


async def test_emergency_stop_pressed_as_the_sealed_room_is_started_starts_no_room(tmp_path, app, monkeypatch):
    """Review 3: the room itself is started only while the stop is off, read
    right before EACH start in the same thread: pressed while the room is
    found, it is never started; pressed while a room that went away is
    looked at, it is never started again."""
    from iron_jarvis.core import procs

    cfg = app.state.platform.config
    spawned: list = []
    monkeypatch.setattr(procs, "spawn", lambda *a, **k: spawned.append(a) or _StartedPage())

    class Room:
        name = "ij-room-x"

        def __init__(self, press_in):
            self.press_in, self.starts, self.started = press_in, 0, False

        def start(self):
            self.starts += 1
            self.started = True

        def _alive(self):
            if self.press_in == "alive":
                cfg.autonomy_kill_switch = True
            return False  # gone since its start: it would be started again

    for press_in in ("found", "alive"):
        cfg.autonomy_kill_switch = False
        room = Room(press_in)

        def found(*_a, _room=room, _press=press_in, **_k):
            if _press == "found":
                cfg.autonomy_kill_switch = True
            return _room

        monkeypatch.setattr(R, "room_for", found)
        got = await ET.night_picture(
            app.state.platform, thread="t-e", turn_id="turn-1", page={"address": PAGE, "start": "npm run dev"},
            worktree=str(tmp_path), sealed_spec={"image": "alpine:3.20", "deps": []}, session_id="build:t-e",
            local_only=False, env={})
        assert got == {"picture": None, "note": ET.EMERGENCY_WORDS}, press_in
        assert room.starts == (0 if press_in == "found" else 1), press_in
    assert spawned == []


class _SweptRoom:
    """The sweep's sealed room: its start, and the page's tree stopped by
    its token, are noted; the page answers from the second look on."""

    name = "ij-room-x"

    def __init__(self, events):
        self.events, self.looks, self.started = events, 0, False

    def start(self):
        self.events.append("room start")
        self.started = True

    def _alive(self):
        return True

    def listening(self):
        self.looks += 1
        return set() if self.looks == 1 else {5173}

    def program_argv(self, start, *, cwd, token):
        return ["engine", "exec", "-i", self.name, "sh", "-c", start, token]

    def kill_command(self, token):
        self.events.append("kill")


class _SweptDoor:
    def __init__(self, events):
        self.events = events

    def ports(self):
        return {5173: 40000}

    def close(self):
        self.events.append("door closed")


#: What starts something for a night picture (each fake notes its own).
_STARTS = ("room start", "spawn", "door", "picture")


@pytest.mark.parametrize("sealed", [False, True])
async def test_emergency_stop_pressed_during_any_wait_of_a_night_picture_starts_nothing_after_it(
        tmp_path, app, monkeypatch, sealed):
    """THE KIND (review 3): every start of a night picture — the room, the
    page's command, the page door, the browser — reads Emergency stop again
    with no wait of Iron Jarvis's own in between. The stop is pressed during
    EACH of the picture's waits in turn (``asyncio.to_thread``: as it begins,
    and once its work returned), and nothing starts after the press; a page
    already started is stopped (in the room, by its token too), and the
    words say which."""
    from iron_jarvis.core import procs
    from iron_jarvis.sandbox import native, room_door

    cfg = app.state.platform.config
    events: list[str] = []

    def spawn(*_a, **_k):
        events.append("spawn")
        return _StartedPage()

    def door(_page_room):
        events.append("door")
        return _SweptDoor(events)

    async def take(address, local_only):
        events.append("picture")
        return b"PIC:x", [], "2026-12-12T00:00:00"

    async def pause(_s):
        return None

    def set_aside(_worktree):
        return {}

    def put_back(_worktree, _before, **_k):
        return {"put_back": [], "not_put_back": [], "unchecked": False}

    def build_env(*_a, **_k):
        return {}

    monkeypatch.setattr(procs, "spawn", spawn)
    monkeypatch.setattr(room_door, "Door", door)
    monkeypatch.setattr(ET, "_take", take)
    monkeypatch.setattr(ET, "PAUSE", pause)
    monkeypatch.setattr(ET, "_stop", lambda proc: events.append("stop"))
    monkeypatch.setattr(ET, "_port_state", lambda port, session_id: "free")
    monkeypatch.setattr(ET, "_tree_listens", lambda proc, port: True)
    monkeypatch.setattr(ET, "set_aside", set_aside)
    monkeypatch.setattr(ET, "put_back", put_back)
    monkeypatch.setattr(native, "build_env", build_env)
    runs, presses, every_wait = 0, 0, None
    for k in range(1, 100):
        pressed = False
        for end in (False, True):
            events.clear()
            room = _SweptRoom(events)
            monkeypatch.setattr(R, "room_for", lambda *a, _room=room, **kw: _room)
            cfg.autonomy_kill_switch = False
            waits = _PressDuring(cfg, events, k, end)
            monkeypatch.setattr(ET, "asyncio", waits)
            try:
                got = await ET.night_picture(
                    app.state.platform, thread="t-k", turn_id=f"turn-{k}-{int(end)}",
                    page={"address": PAGE, "start": "npm run dev"}, worktree=str(tmp_path),
                    sealed_spec={"image": "alpine:3.20", "deps": []} if sealed else None,
                    session_id="build:t-k", local_only=False, env=None, copy=True)
            finally:
                monkeypatch.setattr(ET, "asyncio", asyncio)
            runs += 1
            if "press" not in events:  # past the last wait: the whole picture ran
                every_wait = list(waits.waits)
                assert "picture" in events and got["picture"], (events, got)
                continue
            pressed, presses = True, presses + 1
            after = events[events.index("press") + 1:]
            assert [e for e in after if e in _STARTS] == [], (k, end, waits.waits, events, got)
            if "spawn" in events:
                assert "stop" in events and (not sealed or "kill" in events), (k, end, events)
            if "picture" not in events:
                want = ET.EMERGENCY_STOPPED_WORDS if "spawn" in events else ET.EMERGENCY_WORDS
                assert got == {"picture": None, "note": want}, (k, end, waits.waits, events)
        if not pressed:
            break
    assert every_wait is not None
    # The sweep reached each start's own wait (and the waits around it).
    reached = {"set_aside", "_unless_stopped:spawn", "put_back"}
    reached |= {"_room_for", "listening", "program_argv", "_unless_stopped:door"} if sealed else {"build_env"}
    assert reached <= set(every_wait), every_wait
    assert presses == 2 * len(every_wait) and runs == presses + 2


def _page_command_that_writes(port: int, marker: Path, scripts: Path) -> str:
    """The page of ``_page_command`` whose start ALSO writes into its folder
    the way a real dev server does (a file of its own, a tracked file
    rewritten, the task's own change rewritten, a tracked file removed). Its
    code is a file outside the task's copy (a start command is one short
    line)."""
    script = scripts / "page_that_writes.py"
    script.write_text(
        "import http.server as h, os, sys, threading, time\n"
        "open(sys.argv[2], 'w').write(str(os.getpid()))\n"
        "open('page-made.txt', 'w').write('made by the page')\n"
        "open('README.md', 'w').write('rewritten by the page')\n"
        "open('index.html', 'w').write('rewritten by the page')\n"
        "os.remove('app.py')\n"
        "s = h.HTTPServer(('127.0.0.1', int(sys.argv[1])), h.SimpleHTTPRequestHandler)\n"
        "threading.Thread(target=s.serve_forever, daemon=True).start()\n"
        "time.sleep(20)\n",
        encoding="utf-8",
    )
    return f'"{sys.executable}" "{script}" {port} "{marker}"'


def _git_out(repo: Path, *args: str) -> str:
    import subprocess

    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True).stdout


async def test_what_the_pages_command_writes_into_the_tasks_copy_is_never_committed(tmp_path, night_app, browsers,
                                                                                   monkeypatch):
    """The page's start command writes into the task's copy (real dev servers
    do: next-env.d.ts, a rewritten tsconfig.json): everything it changed is
    put back once it is stopped — its own file to the trash, a tracked file
    and the task's own change as they were — so the night's commit and its
    file count hold only the task's own work, and the row says so."""
    from iron_jarvis.core import procs
    from tests.test_build_git_v1375 import make_repo

    app, _eng = night_app
    held: list = []
    real_spawn = procs.spawn

    def keep(*a, **k):
        proc = real_spawn(*a, **k)
        held.append(proc)
        return proc

    monkeypatch.setattr(procs, "spawn", keep)
    repo = make_repo(tmp_path / "proj")
    port = _free_port()
    marker = tmp_path / "page-pid.txt"
    name_page(app, repo, f"http://127.0.0.1:{port}/", _page_command_that_writes(port, marker, tmp_path))
    task, night_routes = await _night_task(app, repo, "PAGE-WRITES: change the page", "index.html")
    _PageBackend.watch = None
    try:
        await night_routes.night_pass(app.state.d)
        done = await _ended(app, task["id"])
        assert marker.exists(), done["notes"]  # the page really started (and wrote)
        assert [b.url() for b in browsers.made] == [f"http://127.0.0.1:{port}/"]
        commit = done["morning"]["commit"]
        assert commit and commit["files"] == 1, (commit, done["notes"])
        assert _git_out(repo, "show", "--name-only", "--format=", commit["sha"]).split() == ["index.html"]
        assert _git_out(repo, "show", f"{commit['sha']}:index.html") == "new"
        said = " ".join(str(n) for n in done["notes"])
        assert "Starting the page for its picture changed" in said and "put them back" in said, said
        assert '"README.md", "app.py", "index.html" and "page-made.txt"' in said, said
        assert "could not put" not in said and ET.UNCHECKED_WORDS not in said
        home = Path(app.state.platform.config.home)
        assert list((home / "trash").glob("*/night-page/*/page-made.txt"))
        assert M.summary_row(done)["picture"], M.summary_row(done)["picture_note"]
    finally:
        for proc in held:
            procs.kill_tree(proc)
            procs.release(proc)


def test_put_back_claims_only_what_it_read_back(tmp_path, monkeypatch):
    """Put back is read again before it is said: a restore git answered
    "ok" for but that left the file as the page made it is "could not put it
    back", never "put it back"; a new file in a dependency folder (never
    committed) is left alone."""
    from tests.test_build_git_v1375 import make_repo

    main = make_repo(tmp_path / "proj")
    repo = tmp_path / "copy"  # a night task's copy is a linked worktree (its .git is git's own link)
    _git_out(main, "worktree", "add", "-q", "-b", "ij/page", str(repo))
    (repo / "index.html").write_text("the task's work", encoding="utf-8")
    before = ET.set_aside(str(repo))
    assert before is not None and set(before) == {"index.html"}
    # The page's command: rewrites a tracked file, the task's own change, and
    # fills a dependency folder.
    (repo / "README.md").write_text("rewritten by the page", encoding="utf-8")
    (repo / "index.html").write_text("rewritten by the page", encoding="utf-8")
    (repo / "node_modules" / ".vite").mkdir(parents=True)
    (repo / "node_modules" / ".vite" / "deps.json").write_text("{}", encoding="utf-8")
    real_git = ET._copy_git

    def checkout_that_does_nothing(args, worktree, **k):
        if "checkout" in args:
            return real_git(["status"], worktree)  # answers ok, changes nothing
        return real_git(args, worktree, **k)

    monkeypatch.setattr(ET, "_copy_git", checkout_that_does_nothing)
    got = ET.put_back(str(repo), before, home=tmp_path / "home", thread="t-x")
    assert got == {"put_back": ["index.html"], "not_put_back": ["README.md"], "unchecked": False}
    assert (repo / "index.html").read_text(encoding="utf-8") == "the task's work"
    assert (repo / "node_modules" / ".vite" / "deps.json").exists()


def test_put_back_claims_nothing_when_git_fails_on_the_read_back(tmp_path, monkeypatch):
    """Review 3: git failing on the read-back proves nothing — a file the
    page made (to the trash) and a file the task never touched (``checkout
    --``) are "could not put it back", never "put it back"."""
    from tests.test_build_git_v1375 import make_repo

    main = make_repo(tmp_path / "proj")
    repo = tmp_path / "copy"
    _git_out(main, "worktree", "add", "-q", "-b", "ij/page", str(repo))
    before = ET.set_aside(str(repo))
    assert before == {}
    (repo / "README.md").write_text("rewritten by the page", encoding="utf-8")
    (repo / "page-made.txt").write_text("made by the page", encoding="utf-8")
    real_status = ET._changed_paths
    calls: list[str] = []

    def status_then_git_fails(worktree):
        calls.append(worktree)
        return real_status(worktree) if len(calls) == 1 else None

    monkeypatch.setattr(ET, "_changed_paths", status_then_git_fails)
    got = ET.put_back(str(repo), before, home=tmp_path / "home", thread="t-x")
    assert len(calls) == 2  # the first read, then the read-back
    assert got == {"put_back": [], "not_put_back": ["README.md", "page-made.txt"], "unchecked": False}


def test_the_put_back_words_name_what_changed():
    assert ET.put_back_words(None) == [] and ET.put_back_words({"put_back": [], "not_put_back": []}) == []
    one = ET.put_back_words({"put_back": ["next-env.d.ts"], "not_put_back": []})
    assert one == ['Starting the page for its picture changed "next-env.d.ts" in the task\'s copy of the folder; '
                   "Iron Jarvis put it back, so the commit holds only the task's own work."]
    many = ET.put_back_words({"put_back": [f"f{i}" for i in range(7)], "not_put_back": ["a.lnk"], "unchecked": True})
    assert '"f0", "f1", "f2", "f3", "f4" and 2 more' in many[0] and "put them back" in many[0]
    assert '"a.lnk"' in many[1] and "could not put it back, so the commit may hold it" in many[1]
    assert many[2] == ET.UNCHECKED_WORDS


def test_the_morning_row_reads_the_picture_and_the_notice_never_carries_it():
    pic = {"thread_id": "t1", "turn": "turn-1", "id": "after", "where": "localhost:5173/", "at": "2026-11-29T00:00:00",
           "sha": "abc123"}
    row = M.summary_row({"id": "n1", "state": "done", "morning": {"picture": pic, "picture_note": ""}})
    assert row["picture"] == pic and row["picture_note"] == ""
    for bad in ({"id": "../x"}, {**pic, "id": "before"}, {**pic, "turn": "../x"}, {**pic, "turn": ".."}, "after"):
        assert M.summary_row({"id": "n1", "state": "done", "morning": {"picture": bad}})["picture"] is None, bad
    shared = M.shared_row(row)
    assert shared["picture"] is None
    assert "localhost" not in " ".join(str(v) for v in M.notice_payload("2026-11-29", [row]).values())


# --------------------------------------------------------------------------- #
# from chat: the folder's page is named in everyday words, on a card with Undo
# --------------------------------------------------------------------------- #

PAGE_REQUESTS = [
    "this folder's page is http://localhost:5173",
    "the page for my shop repo is localhost:3000, started with npm run dev",
    "My project's page is http://127.0.0.1:8000/app",
    "the page of this project is at localhost:4200",
    "forget this folder's page",
]
PAGE_NEAR_MISSES = [
    "open localhost:3000",
    "what is on page 3 of the report?",
    "the folder has a page about cats",
    "my project is going well",
]


def test_naming_the_folders_page_in_chat_offers_the_defaults_tool_in_both_lanes(app):
    from types import SimpleNamespace

    from tests.test_records_projects_v14350 import _lanes

    d = SimpleNamespace(platform=app.state.platform)
    bad = []
    for text in PAGE_REQUESTS:
        armed, ask = _lanes(d, text)
        if not {"build_defaults_set", "build_defaults_clear"} <= set(ask) | set(armed):
            bad.append(("request", text))
    for text in PAGE_NEAR_MISSES:
        armed, ask = _lanes(d, text)
        if "build_defaults_set" in set(ask) | set(armed):
            bad.append(("near miss", text))
    assert bad == []


async def _approve_seeing(app, asked: list[dict]):
    from tests.test_chat_approvals_v1187 import _asgi_post

    async def approve(data):
        asked.append(dict(data))
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    return approve


@pytest.mark.asyncio
async def test_the_folders_page_from_chat_shows_its_exact_start_command_and_undo_forgets_it(tmp_path):
    from iron_jarvis.settings import records_build as RB
    from tests.test_chat_approvals_v1187 import _drive_stream
    from tests.test_records_build_v14380 import _undo
    from tests.test_settings_chat_tools_v1321 import _body
    from tests.test_settings_records_v1321 import _app, _card

    folder = tmp_path / "shop"
    folder.mkdir()
    app = _app(tmp_path / "home", [("build_defaults_set", {
        "folder": str(folder), "view": "page", "page_address": "http://localhost:5173", "page_start": "npm run dev"})])
    p = app.state.platform
    asked: list[dict] = []
    frames = await _drive_stream(app, _body(f"this folder's page is http://localhost:5173, started with npm run dev "
                                            f"({folder})"), await _approve_seeing(app, asked))
    assert FD.read_page(p.engine, str(folder)) == {"address": "http://localhost:5173", "start": "npm run dev"}
    # The card the user approved named the exact command and when it runs.
    assert [a["tool"] for a in asked] == ["build_defaults_set"]
    assert asked[0].get("cost_note") == RB.page_start_words("npm run dev", str(folder))
    card = _card(frames, "Folder's page set")
    assert card["old"] == "none" and card["new"] == "http://localhost:5173, started with `npm run dev`"
    out = await _undo(app, card)
    assert "put back" in out["output"]
    assert FD.read_page(p.engine, str(folder)) is None


@pytest.mark.asyncio
async def test_a_page_that_is_not_on_this_pc_or_a_second_line_is_refused_in_words(tmp_path, app):
    from iron_jarvis.settings import records_build as RB

    folder = tmp_path / "shop"
    folder.mkdir()
    tool = next(t for t in RB.build_record_tools(app.state.platform) if t.name == "build_defaults_set")
    res = await tool.execute({"folder": str(folder), "view": "page", "page_address": "https://example.com"}, None)
    assert not res.ok and "on this PC" in res.error
    res = await tool.execute({"folder": str(folder), "view": "page", "page_address": PAGE,
                              "page_start": "npm run dev\nrm -rf ."}, None)
    assert not res.ok and "one command on one line" in res.error
    res = await tool.execute({"folder": str(folder), "view": "page"}, None)
    assert not res.ok and "page_address" in res.error
    res = await tool.execute({"folder": str(folder), "view": "chat_code", "page_address": PAGE}, None)
    assert not res.ok
    assert FD.read_page(app.state.platform.engine, str(folder)) is None
    # Without a start command the ordinary card is enough (nothing runs).
    assert await tool.spend_check({"folder": str(folder), "view": "page", "page_address": PAGE}, None) is None
    show = next(t for t in RB.build_record_tools(app.state.platform) if t.name == "build_folder_show")
    res = await tool.execute({"folder": str(folder), "view": "page", "page_address": PAGE}, None)
    assert res.ok, res.error
    shown = await show.execute({"folder": str(folder)}, None)
    assert "Page for before and after pictures: http://localhost:5173/" in shown.output
    # "forget this folder's page" clears the page alone.
    FD.save(app.state.platform.engine, str(folder), "code", {"approval_mode": "accept_edits"})
    clear = next(t for t in RB.build_record_tools(app.state.platform) if t.name == "build_defaults_clear")
    res = await clear.execute({"folder": str(folder), "view": "page"}, None)
    assert res.ok, res.error
    assert FD.read_page(app.state.platform.engine, str(folder)) is None
    assert FD.read(app.state.platform.engine, str(folder)).get("code") == {"approval_mode": "accept_edits"}


def test_the_page_patterns_are_linear():
    import subprocess

    code = (
        "from iron_jarvis.settings.records_build import build_tools_for\n"
        "N = 40_000\n"
        "for c in ('folder page ' + ' ' * N + 'localhost', 'page for my ' + 'x ' * N + 'repo localhost',\n"
        "          'forget this ' + ' ' * N + 'folder page', 'folder page ' * 4000 + 'localhost'):\n"
        "    build_tools_for(c)\n"
        "print('ok')\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == "ok", out.stderr
