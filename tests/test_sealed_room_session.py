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
    status, got = await _switch(app, sid, True)
    assert status == 200 and got["sealed"]["state"] == SS.GETTING_READY_STATE, got
    command = asyncio.ensure_future(_shell(app, sid, _py("open('never.txt','w').write('x')")))
    await asyncio.sleep(0.5)
    assert not command.done()  # it WAITS for the room (never runs on the PC meanwhile)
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
    assert check.words == SS.OFF_ASK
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


def RB_NO_SESSION() -> str:  # noqa: N802
    from iron_jarvis.settings import records_build as RB

    return RB.NO_CODING_SESSION


def test_chat_arms_the_switch_for_an_order_naming_the_sealed_room():
    from iron_jarvis.settings import records_build as RB

    assert "coding_session_sealed" in RB.build_tools_for("turn on the sealed room for this session")
    assert "coding_session_sealed" not in RB.build_tools_for("is this session in the sealed room?")
