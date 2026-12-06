"""29-a (R3.9): a SEALED session's ``shell`` runs in its sealed room, and
nowhere else.

A fake engine on PATH (``tests/_sealed_room_fake``) stands in for Docker: it
logs every call and runs an ``exec``'s command in the folder the room's
``/workspace`` was bound to. The tests prove:

* a sealed session's command goes through the engine (``run -d`` with no
  network, then ``exec``) and its result says ``confinement: "room"`` — on the
  ledger row too;
* with no engine (or one that cannot start the room) NOTHING runs: the call
  is refused in words, and the marker file the command would have written is
  not there (the mutation "fall back to native" goes red);
* a Stop reaches the command INSIDE the room (the kill script runs there),
  and a time-out does too;
* ``process_start`` is refused in a sealed session; a build session that is
  not sealed runs natively, exactly as before.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox.shell_tool import CONFINEMENT_ROOM, CONFINEMENT_ROOM_REFUSED
from iron_jarvis.tools.base import ToolContext
from tests import _sealed_room_fake as F


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def _repo(tmp_path: Path) -> Path:
    """A session's own copy of a folder: a LINKED copy (its .git is git's
    link file, as every night task's copy is)."""
    main = tmp_path / "main-proj"
    main.mkdir()
    _git("init", "-q", "-b", "main", cwd=main)
    (main / "a.txt").write_text("a\n", encoding="utf-8")
    _git("add", "-A", cwd=main)
    _git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "one", cwd=main)
    repo = tmp_path / "proj"
    _git("worktree", "add", "-q", "-b", "ij/t", str(repo), cwd=main)
    return repo


@pytest.fixture
def fake(tmp_path, monkeypatch):
    eng = F.install(tmp_path, monkeypatch)
    yield eng
    R.reset_for_tests()


def _seal(platform, thread: str, repo: Path) -> R.Room:
    spec = {"image": "alpine:3.20", "deps": [], "at": "2026-11-29T00:00:00"}
    R.seal(thread, spec)
    room = R.Room(thread, home=platform.config.home, worktree=str(repo), branch="main", image="alpine:3.20",
                  deps=[])
    with R._LOCK:
        R._ROOMS[thread] = room
    return room


def _ctx(platform, workspace: Path, thread: str) -> ToolContext:
    return ToolContext(workspace=workspace, session_id=f"build:{thread}", agent_run_id="room-r1",
                       config=platform.config, event_bus=platform.event_bus, engine=platform.engine)


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


async def test_a_sealed_sessions_command_runs_in_its_room_and_says_so(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    thread = "sealed-shell-1"
    room = _seal(platform, thread, repo)
    ctx = _ctx(platform, repo, thread)
    res = await platform.registry.invoke(
        "shell", {"command": _py("open('made.txt','w').write('x')")}, ctx, platform.permissions,
        session_allow={"shell"},
    )
    assert res.ok, res
    assert res.data["confinement"] == CONFINEMENT_ROOM
    assert (repo / "made.txt").exists()  # the fake ran it in the folder bound to /workspace
    calls = fake.calls()
    runs = [c for c in calls if c[:2] == ["run", "-d"]]
    assert len(runs) == 1
    run = runs[0]
    assert run[run.index("--network") + 1] == "none"
    assert run[run.index("--name") + 1] == room.name
    execs = [c for c in calls if c[:1] == ["exec"] and "kill -KILL" not in " ".join(c)]
    assert execs and execs[-1][-1].endswith("open('made.txt','w').write('x')\"")
    assert execs[-1][execs[-1].index("-w") + 1] == "/workspace"
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.session_id == f"build:{thread}")))
    assert [r.confinement for r in rows] == [CONFINEMENT_ROOM]
    # A second command reuses the SAME room (started once).
    res2 = await platform.registry.get("shell").execute({"command": _py("print(1)")}, ctx)
    assert res2.ok, res2
    assert len([c for c in fake.calls() if c[:2] == ["run", "-d"]]) == 1


async def test_a_room_that_went_away_is_started_again_before_the_next_command(platform, tmp_path, fake):
    import json

    repo = _repo(tmp_path)
    thread = "sealed-shell-gone"
    _seal(platform, thread, repo)
    ctx = _ctx(platform, repo, thread)
    assert (await platform.registry.get("shell").execute({"command": _py("print(1)")}, ctx)).ok
    (fake.state / "rooms.json").write_text(json.dumps({}), encoding="utf-8")  # the engine lost it
    res = await platform.registry.get("shell").execute({"command": _py("open('again.txt','w').write('x')")}, ctx)
    assert res.ok, res
    assert (repo / "again.txt").exists()
    assert len([c for c in fake.calls() if c[:2] == ["run", "-d"]]) == 2


async def test_the_history_copy_survives_a_restart_and_a_removed_room_moves_it_to_the_trash(
        platform, tmp_path, fake):
    """Review (29-a): a room started again mid-session keeps its history copy
    (every commit made in the room); a removed room's copy MOVES to
    ``<home>/trash/<stamp>/`` — never deleted — like a removed copy of the
    folder."""
    import json

    repo = _repo(tmp_path)
    thread = "sealed-shell-history"
    room = _seal(platform, thread, repo)
    ctx = _ctx(platform, repo, thread)
    assert (await platform.registry.get("shell").execute({"command": _py("print(1)")}, ctx)).ok
    made_in_room = room.git_copy / "made-in-room.txt"
    made_in_room.write_text("a commit made in the room\n", encoding="utf-8")
    (fake.state / "rooms.json").write_text(json.dumps({}), encoding="utf-8")  # the engine lost it
    assert (await platform.registry.get("shell").execute({"command": _py("print(2)")}, ctx)).ok
    assert len([c for c in fake.calls() if c[:2] == ["run", "-d"]]) == 2
    assert made_in_room.exists(), "the room's history copy was made again over its own commits"
    assert R.end_room(thread)
    assert not room.git_copy.exists()
    home = Path(str(platform.config.home))
    kept = list((home / "trash").glob(f"*/room-{room.name}/git/made-in-room.txt"))
    assert len(kept) == 1, "a removed room's history copy is moved to the trash, never deleted"


async def test_a_subfolder_is_the_same_place_inside_the_room(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    (repo / "sub").mkdir()
    thread = "sealed-shell-sub"
    _seal(platform, thread, repo)
    res = await platform.registry.get("shell").execute(
        {"command": _py("open('here.txt','w').write('x')"), "cwd": "sub"}, _ctx(platform, repo, thread))
    assert res.ok, res
    assert (repo / "sub" / "here.txt").exists()
    ex = [c for c in fake.calls() if c[:1] == ["exec"]][-1]
    assert ex[ex.index("-w") + 1] == "/workspace/sub"


@pytest.mark.parametrize("broken", ["down", "fail_run", "no_image"])
async def test_no_room_means_nothing_runs_never_the_pc(platform, tmp_path, fake, broken):
    repo = _repo(tmp_path)
    thread = f"sealed-shell-refused-{broken}"
    _seal(platform, thread, repo)
    if broken == "no_image":
        (fake.state / "images.txt").unlink()
    else:
        fake.set(broken)
    R.forget_status()
    res = await platform.registry.get("shell").execute(
        {"command": _py("open('ran.txt','w').write('x')")}, _ctx(platform, repo, thread))
    assert not res.ok
    assert res.data["confinement"] == CONFINEMENT_ROOM_REFUSED
    assert "Nothing was run" in (res.error or "")
    assert "never runs them on your PC" in (res.error or "")
    assert not (repo / "ran.txt").exists()  # the command did not run anywhere


@pytest.mark.parametrize("args", [{"command": "   "}, {"command": "echo hi", "cwd": "../.."}],
                         ids=["no-command", "cwd-outside"])
async def test_a_call_refused_before_it_runs_in_a_sealed_session_says_room_refused(platform, tmp_path, fake, args):
    repo = _repo(tmp_path)
    thread = "sealed-shell-refused-early"
    _seal(platform, thread, repo)
    res = await platform.registry.get("shell").execute(args, _ctx(platform, repo, thread))
    assert not res.ok
    assert res.data["confinement"] == CONFINEMENT_ROOM_REFUSED
    assert not [c for c in fake.calls() if c[:1] == ["exec"]]


async def test_git_the_branch_rules_refuse_is_refused_in_a_sealed_session_too(platform, tmp_path, fake):
    from iron_jarvis.harness import branches as B

    repo = _repo(tmp_path)
    thread = "sealed-shell-git"
    _seal(platform, thread, repo)
    facts = {"repo": str(repo), "worktree": str(repo), "branch": "ij/x", "base": "main", "checkout": str(repo)}
    token = B.set_turn_branch(facts, str(repo))
    try:
        res = await platform.registry.get("shell").execute({"command": "git push --force origin ij/x"},
                                                          _ctx(platform, repo, thread))
    finally:
        B.reset_turn_branch(token)
    assert not res.ok
    assert res.data["confinement"] == CONFINEMENT_ROOM_REFUSED
    assert not [c for c in fake.calls() if c[:1] == ["exec"]]


async def test_stop_reaches_the_command_inside_the_room(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    thread = "sealed-shell-stop"
    _seal(platform, thread, repo)
    ctx = _ctx(platform, repo, thread)
    task = asyncio.ensure_future(platform.registry.get("shell").execute(
        {"command": _py("import time; time.sleep(60); open('late.txt','w').write('x')")}, ctx))
    deadline = time.monotonic() + 30
    while not fake.pid_files() and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    assert fake.pid_files(), "the command never started inside the room"
    token = fake.pid_files()[0].name[len("pid-"):]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # The worker thread finishes the stop: the kill script runs IN the room
    # for THIS command's token.
    deadline = time.monotonic() + 30
    kills: list[list[str]] = []
    while time.monotonic() < deadline:
        kills = [c for c in fake.calls() if c[:1] == ["exec"] and "kill -KILL" in " ".join(c)]
        if kills:
            break
        await asyncio.sleep(0.05)
    assert kills and kills[-1][-1] == token
    assert not (repo / "late.txt").exists()


async def test_a_time_out_kills_the_command_inside_the_room(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    thread = "sealed-shell-timeout"
    _seal(platform, thread, repo)
    res = await platform.registry.get("shell").execute(
        {"command": _py("import time; time.sleep(60)"), "timeout_s": 2}, _ctx(platform, repo, thread))
    assert not res.ok and res.data["timed_out"] is True
    assert res.data["confinement"] == CONFINEMENT_ROOM
    assert [c for c in fake.calls() if c[:1] == ["exec"] and "kill -KILL" in " ".join(c)]


async def test_a_background_program_runs_in_the_sealed_room_not_on_the_pc(platform, tmp_path, fake):
    """29-b: a background program of a sealed session starts IN ITS ROOM (the
    engine's ``exec -i``), never on this PC (29-a refused it; the rest is in
    ``tests/test_sealed_room_programs.py``)."""
    from iron_jarvis.harness import process as P

    repo = _repo(tmp_path)
    thread = "sealed-shell-programs"
    _seal(platform, thread, repo)
    res = await platform.registry.get("process_start").execute(
        {"command": _py("open('bg.txt','w').write('x')"), "wait_ms": 3000}, _ctx(platform, repo, thread))
    try:
        assert res.ok, res
        assert res.data["confinement"] == CONFINEMENT_ROOM
        assert res.data["pid"] is None
        for _ in range(100):
            if [c for c in fake.calls() if c[:2] == ["exec", "-i"]]:
                break
            await asyncio.sleep(0.1)
        assert [c for c in fake.calls() if c[:2] == ["exec", "-i"]]
    finally:
        for mp in P.TABLE.sessions(f"build:{thread}"):
            P._stop(mp)
            P.TABLE.remove(mp)


async def test_a_command_waited_on_runs_in_the_room_until_it_ends(platform, tmp_path, fake):
    """Codex's exec_command (``process_start`` with ``until_exit``) in a sealed
    session runs in the room and answers like a program that ended."""
    repo = _repo(tmp_path)
    thread = "sealed-shell-until-exit"
    _seal(platform, thread, repo)
    res = await platform.registry.get("process_start").execute(
        {"command": _py("open('w.txt','w').write('x'); print('hello'); raise SystemExit(3)"), "until_exit": True},
        _ctx(platform, repo, thread))
    assert res.ok, res
    assert res.data["confinement"] == CONFINEMENT_ROOM
    assert res.data["running"] is False and res.data["exit_code"] == 3
    assert "hello" in res.output
    assert (repo / "w.txt").exists()
    assert [c for c in fake.calls() if c[:1] == ["exec"]]


async def test_a_waited_on_command_keeps_its_time_in_the_room_not_the_shells_default(
        platform, tmp_path, fake, monkeypatch):
    """Review (29-a): a waited-on ``process_start`` cannot be left running and
    read later in the room, so it gets the caller's whole time (the finish
    check passes its budget as ``timeout_s``), else the check's own budget —
    never the shell policy's default. The policy here says one second; the
    command takes about three."""
    from iron_jarvis.sandbox import shell_tool as ST
    from iron_jarvis.sandbox.policy import SandboxPolicy

    monkeypatch.setattr(ST.SandboxPolicy, "from_config", classmethod(lambda cls, raw: SandboxPolicy(timeout_s=1.0)))
    repo = _repo(tmp_path)
    thread = "sealed-shell-long-wait"
    _seal(platform, thread, repo)
    slow = _py("import time; time.sleep(3); print('finished')")
    res = await platform.registry.get("process_start").execute(
        {"command": slow, "until_exit": True, "wait_ms": 1000}, _ctx(platform, repo, thread))
    assert res.ok, res
    assert res.data["exit_code"] == 0 and res.data["stopped"] is False
    assert "finished" in res.output
    # the caller's own time is kept (and still bounds it)
    cut = await platform.registry.get("process_start").execute(
        {"command": slow, "until_exit": True, "timeout_s": 1}, _ctx(platform, repo, thread))
    assert cut.data.get("stopped") is True or not cut.ok, cut


async def test_a_build_session_that_is_not_sealed_runs_as_before(platform, tmp_path, fake):
    repo = _repo(tmp_path)
    res = await platform.registry.get("shell").execute(
        {"command": _py("print(1)")}, _ctx(platform, repo, "not-sealed-1"))
    assert res.ok, res
    assert res.data["confinement"] in ("native", "native-unconfined")
    assert not fake.calls()  # the engine was never asked


def test_the_start_up_sweep_removes_only_this_homes_rooms(tmp_path, fake):
    import json

    home, other = tmp_path / "home", tmp_path / "other-home"
    mine, theirs = R.room_name(home, "t1"), R.room_name(other, "t1")
    (fake.state / "rooms.json").write_text(json.dumps({
        mine: {"workspace": ""}, theirs: {"workspace": ""}, "owners-own-box": {"workspace": ""},
    }), encoding="utf-8")
    # A home that never made a room: no engine call at all.
    assert R.sweep(home) == 0
    assert fake.calls() == []
    (home / "rooms" / mine).mkdir(parents=True)
    assert R.sweep(home) == 1
    removed = [c[-1] for c in fake.calls() if c[:2] == ["rm", "-f"]]
    assert removed == [mine]
    assert not (home / "rooms" / mine).exists()
    assert list((home / "trash").glob(f"*/room-{mine}")), "a leftover history copy is moved, never deleted"
    left = json.loads((fake.state / "rooms.json").read_text(encoding="utf-8"))
    assert set(left) == {theirs, "owners-own-box"}


async def test_a_sealed_session_is_read_back_from_its_setup_after_a_restart(platform, tmp_path, fake):
    """A restart forgets memory; the session's stored setup still seals it."""
    from iron_jarvis.harness import sessions as S

    row = S.create(platform.engine, folder=str(tmp_path), title="sealed")
    spec = {"image": "alpine:3.20", "deps": [], "at": "2026-11-29T00:00:00"}
    assert S.update(platform.engine, row.id, setup={R.SETUP_KEY: spec}) is not None
    R.reset_for_tests()
    got = await asyncio.to_thread(R.sealed_spec, f"build:{row.id}", platform.engine)
    assert got is not None and got["image"] == "alpine:3.20"
    # A later write of the setup keeps it (a sealed session never quietly stops being sealed).
    S.update(platform.engine, row.id, setup={"mode": "plan"})
    R.reset_for_tests()
    assert R.sealed_spec(f"build:{row.id}", platform.engine) is not None
