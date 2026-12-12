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
from .test_reply_evidence import _PageBackend, browsers  # noqa: F401 — the fixture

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


async def started(app, monkeypatch, work, text, *, order=None):
    svc = S.service_for(app.state.platform)
    drivers = fake_tool(svc, monkeypatch)
    if order is not None:
        real_send = FakeDriver.send_user

        async def send(self, text, files):
            order.append("sent")
            await real_send(self, text, files)

        monkeypatch.setattr(FakeDriver, "send_user", send)
    row = store.create(app.state.platform.engine, harness="claude-code", folder=str(work))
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
                {"address": PAGE, "start": "npm run dev\nrm -rf x"}, "http://localhost:5173/"):
        with pytest.raises(FD.DefaultsRefused):
            FD.clean_page(bad)
    assert FD.clean_page({"address": "http://app.localhost:8080"})["address"].startswith("http://app.localhost:8080")


# --------------------------------------------------------------------------- #
# Build › Code: a recorded tool reply
# --------------------------------------------------------------------------- #
async def test_a_recorded_tool_reply_gets_its_before_and_after_pictures(app, work, browsers, monkeypatch):
    name_page(app, work)
    order: list[str] = []
    real_shot = _PageBackend.screenshot

    async def shot(self, *, jpeg):
        order.append("picture")
        return await real_shot(self, jpeg=jpeg)

    monkeypatch.setattr(_PageBackend, "screenshot", shot)
    _PageBackend.watch = work / "App.tsx"
    svc, row, _drivers = await started(app, monkeypatch, work, "add a sign-up button and show me it works",
                                       order=order)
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
    async with client(app) as c:
        got = await c.post(f"/build/app/sessions/{row.id}/evidence", json={"turn_id": "t1"})
        assert got.status_code == 409 and got.json()["detail"] == ET.SHOW_ME_EMERGENCY
    assert len(browsers.made) == 1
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


async def test_a_night_tasks_row_carries_its_picture_and_the_page_is_stopped(tmp_path, night_app, browsers):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = night_app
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
    start = _cmd(f"import time;open(r'{listening}','w').write('5173');time.sleep(20)")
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


def test_the_morning_row_reads_the_picture_and_the_notice_never_carries_it():
    pic = {"thread_id": "t1", "turn": "turn-1", "id": "after", "where": "localhost:5173/", "at": "2026-11-29T00:00:00",
           "sha": "abc123"}
    row = M.summary_row({"id": "n1", "state": "done", "morning": {"picture": pic, "picture_note": ""}})
    assert row["picture"] == pic and row["picture_note"] == ""
    assert M.summary_row({"id": "n1", "state": "done", "morning": {"picture": {"id": "../x"}}})["picture"] is None
    shared = M.shared_row(row)
    assert shared["picture"] is None
    assert "localhost" not in " ".join(str(v) for v in M.notice_payload("2026-11-29", [row]).values())
