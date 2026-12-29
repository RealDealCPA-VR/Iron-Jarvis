"""29-b (R4.33): ANY session you choose, in the sealed room — its own switch.

A fake engine on PATH (``tests/_sealed_room_fake``) stands in for Docker; the
real app answers the routes. The tests prove:

* the switch is the SESSION'S own (``POST /build/sessions/{id}/sealed``):
  once on and its room set up, the session's commands run in its room; a
  session PATCH has no way to turn it off;
* turning it OFF ASKS (refused without ``confirm``) and a HELD session (the
  night's) never turns it off, even with ``confirm``;
* it needs the session's OWN copy of the folder, a room that works on this
  PC and the folder's room set up (the card, with the image and its source,
  answered with the Tonight card's own route) — each refused in words with
  nothing sealed;
* while its room is set up, a command WAITS, and a setup that fails refuses
  in words: nothing ever runs on the PC instead;
* the start box makes a sealed session on its own copy, or nothing;
* a switch left on with no room (a restart mid-setup) refuses.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

from iron_jarvis.harness import sealed_session as SS
from iron_jarvis.harness import sessions as S
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox.shell_tool import CONFINEMENT_ROOM, CONFINEMENT_ROOM_REFUSED
from iron_jarvis.tools.base import ToolContext
from tests import _sealed_room_fake as F


@pytest.fixture
def sealed_app(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_git_v1375 import no_real_gh

    no_real_gh(monkeypatch)
    eng = F.install(tmp_path, monkeypatch)
    app = create_app(str(tmp_path / "home"))
    SS.reset_for_tests()
    yield app, eng
    SS.reset_for_tests()
    R.reset_for_tests()


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


async def _session(app, folder: Path, **extra) -> dict:
    from tests.test_build_sessions_v1367 import asgi

    status, view = await asgi(app, "POST", "/build/sessions", {"folder": str(folder), **extra})
    assert status == 201, view
    return view


async def _yes(app, folder: Path, prepare: str = "") -> None:
    from tests.test_build_sessions_v1367 import asgi

    status, view = await asgi(app, "POST", "/build/night/room", {
        "folder": str(folder), "answer": "yes", "image": "alpine:3.20", "prepare": prepare, "dep_paths": [],
    })
    assert status == 200, view


async def _switch(app, sid: str, on: bool, confirm: bool = False) -> "tuple[int, dict]":
    from tests.test_build_sessions_v1367 import asgi

    return await asgi(app, "POST", f"/build/sessions/{sid}/sealed", {"on": on, "confirm": confirm})


async def _state(app, sid: str, want: str) -> dict:
    from tests.test_build_sessions_v1367 import asgi_get

    end = asyncio.get_running_loop().time() + 60
    while asyncio.get_running_loop().time() < end:
        status, view = await asgi_get(app, f"/build/sessions/{sid}")
        assert status == 200
        if (view.get("sealed") or {}).get("state") == want:
            return view
        await asyncio.sleep(0.05)
    raise AssertionError(f"the session's sealed room did not reach {want}: {view.get('sealed')}")


async def _shell(app, sid: str, command: str):
    platform = app.state.platform
    row = S.get_row(platform.engine, sid)
    workspace = Path(S._setup(row)["workspace_dir"])
    ctx = ToolContext(workspace=workspace, session_id=f"build:{sid}", agent_run_id="r-29b",
                      config=platform.config, event_bus=platform.event_bus, engine=platform.engine)
    return await platform.registry.get("shell").execute({"command": command}, ctx), workspace


async def test_the_switch_is_the_sessions_own_and_its_commands_run_in_its_room(tmp_path, sealed_app):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import asgi, setup_of

    app, eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    view = await _session(app, repo, branch=True)
    sid = view["id"]
    assert view["sealed"] is None  # off until the user turns it on
    await _yes(app, repo, prepare="echo ready")
    status, got = await _switch(app, sid, True)
    assert status == 200, got
    assert got["sealed"]["on"] is True and got["sealed"]["state"] in (SS.GETTING_READY_STATE, SS.READY)
    view = await _state(app, sid, SS.READY)
    assert view["sealed"]["image"] == "alpine:3.20" and view["sealed"]["held"] is False
    setup = setup_of(app, sid)
    assert setup[R.SWITCH_KEY] is True and setup[R.SETUP_KEY]["image"] == "alpine:3.20"
    # The setup step ran (on the base commit, with the network) before the room.
    calls = eng.calls()
    prep = [i for i, c in enumerate(calls) if c[:2] == ["run", "--rm"]]
    start = [i for i, c in enumerate(calls) if c[:2] == ["run", "-d"]]
    assert prep and start and prep[0] < start[0]
    assert calls[prep[0]][-1] == "echo ready"
    res, workspace = await _shell(app, sid, _py("open('in-room.txt','w').write('x')"))
    assert res.ok, res
    assert res.data["confinement"] == CONFINEMENT_ROOM
    assert (workspace / "in-room.txt").exists() and not (repo / "in-room.txt").exists()
    # The list row carries the "Sealed" mark.
    status, listing = await asgi(app, "GET", "/build/sessions")
    rows = [s for f in listing["folders"] for s in f["sessions"] if s["id"] == sid]
    assert rows and rows[0].get("sealed") is True
    # A session PATCH has no field for it: the switch stays on.
    status, _v = await asgi(app, "PATCH", f"/build/sessions/{sid}", {"sealed": False, "title": "renamed"})
    assert status == 200
    assert setup_of(app, sid).get(R.SWITCH_KEY) is True
    assert R.sealed_spec(f"build:{sid}") is not None


def _tool_ctx(app, sid: str) -> ToolContext:
    platform = app.state.platform
    row = S.get_row(platform.engine, sid)
    workspace = Path(S._setup(row)["workspace_dir"])
    return ToolContext(workspace=workspace, session_id=f"build:{sid}", agent_run_id="r-29b-p",
                       config=platform.config, event_bus=platform.event_bus, engine=platform.engine)


async def test_turning_it_on_ends_the_sessions_programs_on_the_pc(tmp_path, sealed_app, monkeypatch):
    """Review 1 of 29-b: a program the session started on the PC BEFORE the
    switch went on (a shell, a dev server) is stopped when it goes on, and
    what a finished command left running there is ended too: nothing it
    started keeps running as the user once the screen says Sealed."""
    from iron_jarvis.core import procs
    from iron_jarvis.harness import process as P
    from tests.test_build_git_v1375 import make_repo

    app, _eng = sealed_app
    platform = app.state.platform
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    await _yes(app, repo)
    ctx = _tool_ctx(app, sid)
    res = await platform.registry.get("process_start").execute(
        {"command": _py("import time; time.sleep(120)"), "wait_ms": 100}, ctx)
    assert res.ok and res.data["confinement"] in ("native", "native-unconfined"), res
    mp = P.TABLE.get(f"build:{sid}", res.data["id"])
    assert mp is not None and mp.running()
    kept: list[bool] = []
    real_kept = procs.end_kept_where

    def spy(match):
        kept.append(bool(match(f"build:{sid}")) and not match("build:someone-else"))
        return real_kept(match)

    monkeypatch.setattr(procs, "end_kept_where", spy)
    try:
        status, got = await _switch(app, sid, True)
        assert status == 200, got
        assert not mp.running()  # stopped as the switch went on
        assert P.TABLE.sessions(f"build:{sid}") == []
        assert kept == [True]  # what a finished command left running, for THIS session only
        await _state(app, sid, SS.READY)
    finally:
        for left in P.TABLE.sessions(f"build:{sid}"):
            P._stop(left)
            P.TABLE.remove(left)
        if mp.running():
            P._stop(mp)


async def test_turning_it_off_asks_and_a_held_session_never_turns_it_off(tmp_path, sealed_app):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    await _yes(app, repo)
    assert (await _switch(app, sid, True))[0] == 200
    await _state(app, sid, SS.READY)
    room = R.room_name(app.state.platform.config.home, sid)

    # Off WITHOUT the ask answered: refused, still sealed (setup and memory).
    status, body = await _switch(app, sid, False)
    assert status == 409 and body["code"] == SS.CODE_CONFIRM, body
    assert body["detail"] == SS.OFF_ASK
    assert setup_of(app, sid).get(R.SWITCH_KEY) is True
    res, _ws = await _shell(app, sid, _py("print(1)"))
    assert res.data["confinement"] == CONFINEMENT_ROOM

    # A HELD session never turns it off, even with the ask answered.
    S.update(app.state.platform.engine, sid, setup={R.HOLDS_KEY: ["night"]})
    status, body = await _switch(app, sid, False, confirm=True)
    assert status == 409 and body["code"] == SS.CODE_HELD, body
    assert setup_of(app, sid).get(R.SWITCH_KEY) is True
    S.update(app.state.platform.engine, sid, setup={R.HOLDS_KEY: None})

    # Off with the ask answered: the room is removed; commands run as before.
    status, body = await _switch(app, sid, False, confirm=True)
    assert status == 200 and body["sealed"] is None, body
    setup = setup_of(app, sid)
    assert R.SWITCH_KEY not in setup and R.SETUP_KEY not in setup
    assert ["rm", "-f", room] in eng.calls()
    res, _ws = await _shell(app, sid, _py("print(1)"))
    assert res.ok and res.data["confinement"] in ("native", "native-unconfined")


async def test_a_folder_not_set_up_shows_its_card_and_seals_nothing(tmp_path, sealed_app):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    status, body = await _switch(app, sid, True)
    assert status == 409 and body["code"] == SS.CODE_SETUP, body
    assert body["detail"] == SS.SET_UP_FIRST
    assert body["card"]["image"] and body["card"]["source"] == "Docker Hub" and body["card"]["folder"] == str(repo)
    assert R.SWITCH_KEY not in setup_of(app, sid)
    assert R.sealed_spec(f"build:{sid}", app.state.platform.engine) is None
    # A folder that said NO for its night tasks asks again here too.
    from tests.test_build_sessions_v1367 import asgi

    await asgi(app, "POST", "/build/night/room", {"folder": str(repo), "answer": "no"})
    status, body = await _switch(app, sid, True)
    assert status == 409 and body["code"] == SS.CODE_SETUP


async def test_a_session_on_the_folder_itself_cannot_be_sealed(tmp_path, sealed_app):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    await _yes(app, repo)
    sid = (await _session(app, repo, branch=False))["id"]
    status, body = await _switch(app, sid, True)
    assert status == 409 and body["code"] == SS.CODE_NEEDS_COPY, body
    assert body["detail"] == SS.NEEDS_COPY
    assert R.SWITCH_KEY not in setup_of(app, sid)


async def test_no_room_on_this_pc_is_said_in_words(tmp_path, sealed_app, monkeypatch):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    await _yes(app, repo)
    sid = (await _session(app, repo, branch=True))["id"]
    F.no_engine(monkeypatch)
    status, body = await _switch(app, sid, True)
    assert status == 409 and body["code"] == SS.CODE_NOT_AVAILABLE, body
    assert body["detail"] == R.NO_ENGINE
    assert R.SWITCH_KEY not in setup_of(app, sid)


async def test_while_it_gets_ready_a_command_waits_and_a_failed_setup_never_runs_on_the_pc(
        tmp_path, sealed_app, monkeypatch):
    from tests.test_build_git_v1375 import make_repo

    app, eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    await _yes(app, repo, prepare="npm install")
    eng.set("fail_prepare")
    # Hold the setup step until the command is waiting on it.
    import threading

    from iron_jarvis.harness import night_room as NR

    gate = threading.Event()
    real = NR.prepare

    def slow_prepare(*a, **kw):
        assert gate.wait(30), "the command never started waiting"
        return real(*a, **kw)

    monkeypatch.setattr(NR, "prepare", slow_prepare)
    # The command is seen WAITING (inside the room's own wait), not guessed
    # from a sleep (review 1 of 29-b).
    waiting = threading.Event()
    real_wait = R._ready_after_wait

    def seen_waiting(*a, **kw):
        waiting.set()
        return real_wait(*a, **kw)

    monkeypatch.setattr(R, "_ready_after_wait", seen_waiting)
    status, got = await _switch(app, sid, True)
    assert status == 200 and got["sealed"]["state"] == SS.GETTING_READY_STATE, got
    command = asyncio.ensure_future(_shell(app, sid, _py("open('never.txt','w').write('x')")))
    assert await asyncio.to_thread(waiting.wait, 30), "the command never waited for its room"
    assert not command.done()  # it WAITS for the room (never runs on the PC meanwhile)
    assert not (repo / "never.txt").exists()
    gate.set()
    res, workspace = await asyncio.wait_for(command, 60)
    assert not res.ok
    assert res.data["confinement"] == CONFINEMENT_ROOM_REFUSED
    assert "its setup failed" in (res.error or "") and "Nothing was run" in (res.error or "")
    assert not (workspace / "never.txt").exists() and not (repo / "never.txt").exists()
    view = await _state(app, sid, SS.NOT_READY)
    assert view["sealed"]["why"].startswith("its setup failed")
    # Try again: the switch is pressed on once more and the setup runs again.
    eng.set("fail_prepare", on=False)
    status, got = await _switch(app, sid, True)
    assert status == 200, got
    await _state(app, sid, SS.READY)


async def test_the_start_box_makes_a_sealed_session_on_its_own_copy_or_nothing(tmp_path, sealed_app):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import asgi, setup_of

    app, _eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    status, listing = await asgi(app, "GET", "/build/sessions")
    before = sum(len(f["sessions"]) for f in listing["folders"])
    status, body = await asgi(app, "POST", "/build/sessions", {"folder": str(repo), "sealed": True})
    assert status == 409 and body["code"] == SS.CODE_SETUP, body
    status, listing = await asgi(app, "GET", "/build/sessions")
    assert sum(len(f["sessions"]) for f in listing["folders"]) == before  # nothing was made
    # Working in the folder itself and sealed at once: refused in words.
    status, body = await asgi(app, "POST", "/build/sessions", {"folder": str(repo), "sealed": True,
                                                                "branch": False})
    assert status == 400 and body["code"] == SS.CODE_NEEDS_COPY, body
    await _yes(app, repo)
    status, view = await asgi(app, "POST", "/build/sessions", {"folder": str(repo), "sealed": True})
    assert status == 201, view
    assert view["git"]["worktree"] and view["sealed"]["on"] is True
    assert setup_of(app, view["id"]).get(R.SWITCH_KEY) is True
    await _state(app, view["id"], SS.READY)


async def test_the_start_box_refuses_at_once_a_folder_whose_repository_holds_a_sign_in(
        tmp_path, sealed_app, monkeypatch):
    """Review of 29-e (round 4): a sealed session started in a SUBFOLDER of a
    repository that is, or holds, a sign-in (a home folder kept as a
    repository of settings, the session started in one of its folders). The
    subfolder alone is clean; the start box reads its repository too, as the
    switch does, so it is refused in words at once: no setup card first, no
    session, no copy and nothing asked of the engine."""
    from iron_jarvis.harness.branches import inspect_folder
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import asgi

    app, eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    sub = repo / "scripts"
    sub.mkdir()
    copies = Path(inspect_folder(str(repo))["worktrees_dir"])

    async def sessions() -> int:
        status, listing = await asgi(app, "GET", "/build/sessions")
        assert status == 200
        return sum(len(f["sessions"]) for f in listing["folders"])

    before = await sessions()
    # the control: nothing held, so the folder's room is asked for first
    status, body = await asgi(app, "POST", "/build/sessions", {"folder": str(sub), "sealed": True})
    assert status == 409 and body["code"] == SS.CODE_SETUP and body.get("card"), body
    for where in (repo, repo / ".codex"):  # the repository IS it, then HOLDS it
        where.mkdir(exist_ok=True)
        monkeypatch.setenv("CODEX_HOME", str(where))
        # C15-C5: a subfolder inside the sign-in folder is refused directly too,
        # while a subfolder next to a sibling .codex directory still requires the repo check.
        if where == repo:
            assert "holds Codex's sign-in" in R.sign_in_misfit(("its folder", str(sub))), where
        else:
            assert R.sign_in_misfit(("its folder", str(sub))) == "", where  # only its repository can catch it
        status, body = await asgi(app, "POST", "/build/sessions", {"folder": str(sub), "sealed": True})
        assert status == 409 and body["code"] == SS.CODE_NOT_AVAILABLE, (where, body)
        assert body["detail"].startswith("Its folder holds Codex's sign-in"), body
        assert "card" not in body
    assert await sessions() == before  # nothing was made
    assert not copies.exists() or not any(copies.iterdir())
    assert not [c for c in eng.calls() if c[:1] in (["run"], ["pull"], ["create"])]


async def test_a_folder_set_up_before_page_doors_gets_its_door_from_the_folders_own_guess(tmp_path, sealed_app):
    """Review 1 of 29-b: an answer kept under 29-a names no ports (it was
    never asked). The session's setup takes the folder's own first guess (a
    vite project: 5173), so its dev server can be looked at; an answer given
    since, with NO ports, stays without a door (none is an answer)."""
    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.harness import folder_defaults as FD
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = sealed_app
    engine = app.state.platform.engine
    repo = make_repo(tmp_path / "proj")
    (repo / "package.json").write_text('{"scripts": {"dev": "vite"}}', encoding="utf-8")
    old_answer = {"answer": "yes", "image": "alpine:3.20", "prepare": "", "dep_paths": [], "at": utcnow().isoformat()}
    kept = FD.save_room(engine, str(repo), old_answer)  # as 29-a kept it: no ports key
    assert "ports" not in kept
    sid = (await _session(app, repo, branch=True))["id"]
    assert (await _switch(app, sid, True))[0] == 200
    view = await _state(app, sid, SS.READY)
    assert setup_of(app, sid)[R.SETUP_KEY]["ports"] == [5173]
    assert view["sealed"]["ports"] == [5173]
    # An answer given since 29-b with no ports keeps the room without a door.
    status, _b = await _switch(app, sid, False, confirm=True)
    assert status == 200
    FD.save_room(engine, str(repo), {**old_answer, "ports": []})
    assert (await _switch(app, sid, True))[0] == 200
    await _state(app, sid, SS.READY)
    assert not setup_of(app, sid)[R.SETUP_KEY].get("ports")


def test_the_chat_cards_yes_names_the_page_doors_port():
    from iron_jarvis.settings import records_build as RB

    guess = {"image": "node:22", "source": "Docker Hub", "prepare": "npm ci", "ports": [5173]}
    words = RB.room_card_words("C:/w/shop", guess)
    assert "page door for port 5173" in words and "on this PC only" in words
    assert "page door" not in RB.room_card_words("C:/w/shop", {**guess, "ports": []})


async def test_a_switch_left_on_with_no_room_refuses_after_a_restart(tmp_path, sealed_app):
    from tests.test_build_git_v1375 import make_repo

    app, _eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    S.update(app.state.platform.engine, sid, setup={R.SWITCH_KEY: True})
    R.reset_for_tests()
    SS.reset_for_tests()
    spec = R.sealed_spec(f"build:{sid}", app.state.platform.engine)
    assert spec == {R.PENDING: R.NOT_FINISHED}
    res, workspace = await _shell(app, sid, _py("open('never.txt','w').write('x')"))
    assert not res.ok and res.data["confinement"] == CONFINEMENT_ROOM_REFUSED
    assert not (workspace / "never.txt").exists()
    view = await _state(app, sid, SS.NOT_READY)
    assert view["sealed"]["why"] == R.NOT_FINISHED


# --------------------------------------------------------------------------- #
# from chat: coding_session_sealed
# --------------------------------------------------------------------------- #


def _chat_ctx(app, thread_id: str = "") -> ToolContext:
    platform = app.state.platform
    return ToolContext(workspace=Path(platform.config.home), session_id="chat:t", agent_run_id="r-29b-chat",
                       config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
                       thread_id=thread_id)


async def test_from_chat_off_asks_in_every_posture_and_undo_puts_it_back(tmp_path, sealed_app):
    import json

    from iron_jarvis.settings import records as REC
    from iron_jarvis.settings import records_build as RB
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = sealed_app
    platform = app.state.platform
    tool = platform.registry.get("coding_session_sealed")
    assert tool is not None
    assert RB.TIERS["coding_session_sealed"] == REC.RECORD_TOOL_TIERS["coding_session_sealed"] == "ask"
    assert platform.permissions.authorize("coding_session_sealed", {}).allowed is False  # it asks
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    await _yes(app, repo)
    ctx = _chat_ctx(app, sid)  # asked from inside the session itself
    # ON from chat: its setup runs in the background; Undo puts it back off.
    assert await tool.spend_check({"on": True}, ctx) is None
    desc = await tool.capture_undo({"on": True}, ctx)
    res = await tool.execute({"on": True}, ctx)
    assert res.ok, res
    assert res.data["record_change"]["old"] == RB.sealed_words(False)
    await _state(app, sid, SS.READY)
    meta = json.loads(desc["pre_inline"])
    assert meta["record"] == "session_sealed" and meta["prior"] is False and meta["after"] is True
    said = await asyncio.to_thread(RB.restore_kind, platform, "session_sealed", sid, meta["prior"], meta)
    assert "off" in said
    assert setup_of(app, sid).get(R.SWITCH_KEY) is None
    # OFF asks on its card in EVERY posture ("Don't ask" too): never skipped.
    await _switch(app, sid, True)
    await _state(app, sid, SS.READY)
    check = await tool.spend_check({"on": False}, ctx)
    assert check is not None and check.ask is True and check.dont_ask_skips is False
    # The card names the session it turns off: its title and its folder.
    row = S.get_row(platform.engine, sid)
    assert check.words.startswith("Turn off the sealed room for \"") and str(repo) in check.words, check.words
    assert check.words == SS.OFF_ASK_NAMED.format(session=RB._session_label(row))
    assert (row.title or "untitled")[:80] in check.words
    # A held session never turns it off, from chat either.
    S.update(platform.engine, sid, setup={R.HOLDS_KEY: ["night"]})
    res = await tool.execute({"on": False}, ctx)
    assert not res.ok and res.error.startswith(SS.HELD[:40]) and res.data["code"] == SS.CODE_HELD
    assert setup_of(app, sid).get(R.SWITCH_KEY) is True
    S.update(platform.engine, sid, setup={R.HOLDS_KEY: None})
    # After the card's yes: off, and Undo turns it on again.
    desc = await tool.capture_undo({"on": False}, ctx)
    res = await tool.execute({"on": False}, ctx)
    assert res.ok, res
    assert setup_of(app, sid).get(R.SWITCH_KEY) is None and R.sealed_spec(f"build:{sid}") is None
    meta = json.loads(desc["pre_inline"])
    said = await asyncio.to_thread(RB.restore_kind, platform, "session_sealed", sid, meta["prior"], meta)
    assert "on" in said
    await _state(app, sid, SS.READY)


async def test_from_chat_it_never_guesses_the_session(tmp_path, sealed_app):
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = sealed_app
    platform = app.state.platform
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    await _yes(app, repo)
    tool = platform.registry.get("coding_session_sealed")
    res = await tool.execute({"on": True}, _chat_ctx(app, ""))  # a plain chat, no session named
    assert not res.ok and res.error == RB_NO_SESSION()
    assert setup_of(app, sid).get(R.SWITCH_KEY) is None
    # A folder with no room set up says so, and how.
    other = make_repo(tmp_path / "other")
    sid2 = (await _session(app, other, branch=True))["id"]
    res = await tool.execute({"on": True, "session": sid2}, _chat_ctx(app, ""))
    assert not res.ok and res.data["code"] == SS.CODE_SETUP and "night_room_set" in res.error
    assert setup_of(app, sid2).get(R.SWITCH_KEY) is None


async def test_from_chat_words_that_name_two_sessions_change_neither(tmp_path, sealed_app):
    """Review 1 of 29-b: "turn off the sealed room for login" from a plain
    chat, with two sessions whose titles hold "login": refused in words naming
    both, no card, and neither session changes (never the first of them)."""
    from iron_jarvis.settings import records_build as RB
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import setup_of

    app, _eng = sealed_app
    platform = app.state.platform
    repo = make_repo(tmp_path / "proj")
    await _yes(app, repo)
    a = (await _session(app, repo, branch=True))["id"]
    b = (await _session(app, repo, branch=True))["id"]
    S.update(platform.engine, a, title="Fix the login page")
    S.update(platform.engine, b, title="Login rate limits")
    for sid in (a, b):
        assert (await _switch(app, sid, True))[0] == 200
        await _state(app, sid, SS.READY)
    tool = platform.registry.get("coding_session_sealed")
    ctx = _chat_ctx(app, "")
    assert await tool.spend_check({"on": False, "session": "login"}, ctx) is None  # no card to say yes to
    assert await tool.capture_undo({"on": False, "session": "login"}, ctx) is None
    res = await tool.execute({"on": False, "session": "login"}, ctx)
    assert not res.ok and res.error.startswith("More than one coding session matches \"login\"")
    assert "Fix the login page" in res.error and "Login rate limits" in res.error
    assert setup_of(app, a).get(R.SWITCH_KEY) is True and setup_of(app, b).get(R.SWITCH_KEY) is True
    # More words name one: its card names it.
    check = await tool.spend_check({"on": False, "session": "rate limits"}, ctx)
    assert check is not None and "\"Login rate limits\"" in check.words
    # Words that ARE one title name that one, even inside another's title.
    S.update(platform.engine, a, title="login")
    check = await tool.spend_check({"on": False, "session": "login"}, ctx)
    assert check is not None and check.words.startswith("Turn off the sealed room for \"login\"")


def RB_NO_SESSION() -> str:  # noqa: N802
    from iron_jarvis.settings import records_build as RB

    return RB.NO_CODING_SESSION


def test_chat_arms_the_switch_for_an_order_naming_the_sealed_room():
    from iron_jarvis.settings import records_build as RB

    assert "coding_session_sealed" in RB.build_tools_for("turn on the sealed room for this session")
    assert "coding_session_sealed" not in RB.build_tools_for("is this session in the sealed room?")


async def test_a_command_running_on_the_pc_dies_when_the_room_goes_on(tmp_path, sealed_app):
    """Review 2 of 29-b: a shell command that is RUNNING on the PC as the user
    presses Sealed room is stopped by the switch itself (its tree killed), so
    nothing the session runs keeps running as the user while the screen says
    Sealed. Its result says why."""
    import psutil

    from iron_jarvis.sandbox.shell_tool import ROOM_TURNED_ON
    from tests.test_build_git_v1375 import make_repo

    app, _eng = sealed_app
    repo = make_repo(tmp_path / "proj")
    sid = (await _session(app, repo, branch=True))["id"]
    await _yes(app, repo, prepare="echo ready")
    workspace = Path(S._setup(S.get_row(app.state.platform.engine, sid))["workspace_dir"])
    code = "import os, time; open('pid.txt','w').write(str(os.getpid())); time.sleep(120)"
    running = asyncio.ensure_future(_shell(app, sid, _py(code)))
    end = asyncio.get_running_loop().time() + 30
    while not (workspace / "pid.txt").exists() or not (workspace / "pid.txt").read_text():
        assert asyncio.get_running_loop().time() < end, "the command never started"
        assert not running.done(), running.result()
        await asyncio.sleep(0.05)
    pid = int((workspace / "pid.txt").read_text())
    status, got = await _switch(app, sid, True)
    assert status == 200, got
    res, _ws = await asyncio.wait_for(running, 30)
    assert not res.ok and res.error == ROOM_TURNED_ON, res
    assert res.data.get("stopped_by_room") is True
    try:
        psutil.Process(pid).wait(timeout=10)  # TimeoutExpired: it still runs
    except psutil.NoSuchProcess:
        pass
    assert not psutil.pid_exists(pid)
    await _state(app, sid, SS.READY)
