"""The skill tryouts plan, release D2: TAUGHT WORK THAT RAN COMMANDS IS TRIED
IN THE SEALED ROOM (``docs/TEACH-FROM-OTHER-TOOLS-PLAN-2026-12-01.md``).

Through the same real app as release D1 (``tests/test_skill_tryouts_d1``):
the real teach routes, night review, orchestrator, runtime, registry with its
rehearsal gate, the real shell tool, and Improvements. The sealed room itself
is stood in for at its one door (``DockerSandbox.run``: it records each
command, its folder, its image and whether the network was off, and acts out
the work's script by writing the summary), and the engine is said to be
running (``room.status``); no test needs Docker. Pinned, each with the way it
would fail:

* DONE WHEN: a taught Claude Code chat that ran ``python make_report.py`` is
  tried 3 times; each try's command runs IN THE ROOM (its own copy, network
  off), never on the PC; the work's last command runs again in the room
  after each try; the card says 3 of 3; the original folder is unchanged;
* without Docker or Podman: not tried, the card says why, and the next night
  with a room it IS tried;
* an image that cannot be downloaded: not tried, said;
* commands that only run on Windows: not tried, said (the room is Linux);
* a try's command aimed outside its copy is held; with no room open the
  shell tool refuses a try's command (never the PC);
* the last command failing on the try's copy is a miss, in words;
* the Teach answer says the tries run commands in the sealed room.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox.base import SandboxResult
from iron_jarvis.sandbox.docker_runtime import DockerSandbox
from iron_jarvis.skills import tryout as T
from tests.test_skill_tryouts_a import (  # noqa: F401 - the fixture
    MATCH,
    _proposal,
    _skill_lines,
    _tryout_sessions,
    desk,
)
from tests.test_skill_tryouts_c import _with
from tests.test_skill_tryouts_d1 import _pass, _session, _teach, _tree, claude  # noqa: F401 - the fixture

pytestmark = pytest.mark.usefixtures("no_network")

SCRIPT = "python make_report.py"


@pytest.fixture
def room(monkeypatch):
    """A sealed room that is running: every command it is given is recorded,
    and the work's script writes the summary into the folder it was given."""
    calls: list[dict] = []
    state = {"ready": True, "fail_check": False, "image": True, "pulls": 0}

    def run(self, command, *, cwd, timeout=None, on_spawn=None, cancelled=None):
        calls.append({"command": command, "cwd": str(Path(cwd).resolve()), "image": self.image,
                      "internet": self.policy.internet})
        if SCRIPT in command:
            if state["fail_check"] and len([c for c in calls if SCRIPT in c["command"]]) % 2 == 0:
                return SandboxResult(stderr="Traceback: boom", returncode=1)
            (Path(cwd) / "summary.md").write_text("# Summary\n\nrent 1000\nfood 250\n", encoding="utf-8")
            return SandboxResult(stdout="wrote summary.md", returncode=0)
        return SandboxResult(returncode=0)

    def pull(image, *, timeout=900.0, on_spawn=None):
        state["pulls"] += 1
        raise R.RoomRefused("no network")

    monkeypatch.setattr(DockerSandbox, "run", run)
    monkeypatch.setattr(R, "status", lambda **kw: R.Status(ready=state["ready"], reason="" if state["ready"] else "x"))
    monkeypatch.setattr(R, "image_present", lambda image: state["image"])
    monkeypatch.setattr(R, "pull", pull)
    return {"calls": calls, "state": state}


def _command_session(claude, desk, command=SCRIPT, tool="Bash"):
    return _session(claude, desk, extra_tools=[(tool, {"command": command})])


def _tries_run_the_script(desk):
    desk.router.first = ("shell", {"command": SCRIPT})


# --------------------------------------------------------------------------- #
# DONE WHEN
# --------------------------------------------------------------------------- #
def test_taught_work_that_ran_commands_is_tried_in_the_sealed_room(desk, claude, room):
    router = _with(desk, [MATCH] * 3)
    _tries_run_the_script(desk)
    systems: list[str] = []
    real = router.complete

    async def seeing(**kw):
        if kw.get("tools"):
            systems.append(str(kw.get("system") or ""))
        return await real(**kw)

    router.complete = seeing
    _command_session(claude, desk)
    before = {p.name: p.read_bytes() for p in desk.work.iterdir()}
    res = _teach(desk)
    assert res.status_code == 200 and "sealed room" in res.json()["note"]
    _pass(desk)
    prop = _proposal(desk)
    tryout = T.load(prop.tryout_json)
    assert tryout["state"] == T.TRIED and T.counts(tryout) == (3, 3)
    assert "Tried 3 times on a copy of your files. It did the job the way you did, 3 of 3." in _skill_lines(desk)
    # Every command ran in the room: the try's own copy, the network off.
    folders = {str(T.attempt_folder(desk.home, prop.id, n).resolve()) for n in (1, 2, 3)}
    assert len(room["calls"]) == 6  # each try's command, then the work's own last command again
    assert all(c["cwd"] in folders and c["internet"] != "allow" for c in room["calls"])
    assert all(c["image"] == "debian:bookworm-slim" for c in room["calls"])
    # The try's command is a real ledger row that RAN (not held), said to be in the room.
    ids = {s.id for s in _tryout_sessions(desk)}
    with session_scope(desk.engine) as db:
        shells = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.tool == "shell"))
                  if r.session_id in ids]
    assert len(shells) == 3 and all(r.ok and not r.rehearsed for r in shells)
    # The try's model was told its commands run in a sealed Linux room.
    assert systems and all("sealed Linux room" in s for s in systems)
    # The original folder is as it was; every copy and every room is gone.
    assert {p.name: p.read_bytes() for p in desk.work.iterdir()} == before
    assert not (desk.home / T.FOLDER / prop.id).exists()
    assert T._ROOM_TRIES == {}


# --------------------------------------------------------------------------- #
# not tried, said
# --------------------------------------------------------------------------- #
def test_without_docker_it_is_not_tried_and_the_next_night_with_a_room_it_is(desk, claude, room):
    _with(desk, [MATCH] * 3)
    _tries_run_the_script(desk)
    room["state"]["ready"] = False
    _command_session(claude, desk)
    res = _teach(desk)
    assert "needs Docker or Podman" in res.json()["note"]
    _pass(desk)
    assert ("Not tried yet: trying work that runs commands needs Docker or Podman running on this PC."
            in _skill_lines(desk))
    assert room["calls"] == []
    room["state"]["ready"] = True
    _pass(desk, days=1)
    tryout = T.load(_proposal(desk).tryout_json)
    assert tryout["state"] == T.TRIED and T.counts(tryout) == (3, 3)


def test_an_image_that_cannot_be_downloaded_is_said(desk, claude, room):
    _with(desk, [MATCH] * 3)
    room["state"]["image"] = False
    _command_session(claude, desk)
    _teach(desk)
    _pass(desk)
    assert room["state"]["pulls"] == 1
    assert ("Not tried yet: the sealed room's Linux image debian:bookworm-slim could not be downloaded."
            in _skill_lines(desk))


@pytest.mark.parametrize("command,tool", [
    ("powershell -File report.ps1", "Bash"),
    (r"python C:\Work\make_report.py", "Bash"),
    ("Get-ChildItem", "PowerShell"),
], ids=["powershell", "a-windows-path", "the-powershell-tool"])
def test_commands_that_only_run_on_windows_are_not_tried(desk, claude, room, command, tool):
    _with(desk, [MATCH] * 3)
    _command_session(claude, desk, command=command, tool=tool)
    _teach(desk)
    _pass(desk)
    assert T.load(_proposal(desk).tryout_json)["why"] == "windows"
    assert any(ln.startswith("Not tried: its commands only run on Windows") for ln in _skill_lines(desk))
    assert room["calls"] == []


# --------------------------------------------------------------------------- #
# held, refused, a failing check
# --------------------------------------------------------------------------- #
def test_a_try_s_command_aimed_outside_its_copy_is_held(desk, claude, room):
    _with(desk, [MATCH] * 3)
    desk.router.first = ("shell", {"command": SCRIPT, "cwd": str(desk.work)})
    _command_session(claude, desk)
    _teach(desk)
    _pass(desk)
    assert [c for c in room["calls"] if c["cwd"] == str(desk.work.resolve())] == []
    ids = {s.id for s in _tryout_sessions(desk)}
    with session_scope(desk.engine) as db:
        shells = [r for r in db.exec(select(ToolInvocation).where(ToolInvocation.tool == "shell"))
                  if r.session_id in ids]
    assert shells and all(r.rehearsed for r in shells)


def test_with_no_room_open_a_try_s_command_is_never_run():
    from types import SimpleNamespace

    from iron_jarvis.sandbox.shell_tool import SandboxedShellTool

    tool = SandboxedShellTool()
    ctx = SimpleNamespace(rehearsal_id="tryout-skp_x-1", session_id="s", workspace=".", config=None, engine=None)
    import asyncio

    got = asyncio.run(tool._run({"command": "echo hi"}, ctx))
    assert not got.ok and "only in the sealed room" in (got.error or "")
    assert T.command_in_room(SimpleNamespace(name="shell"), {"command": "echo hi"}, ctx) is False


def test_the_work_s_last_command_failing_on_the_copy_is_a_miss(desk, claude, room):
    _with(desk, [MATCH] * 3)
    _tries_run_the_script(desk)
    room["state"]["fail_check"] = True
    _command_session(claude, desk)
    _teach(desk)
    _pass(desk)
    tryout = T.load(_proposal(desk).tryout_json)
    assert T.counts(tryout) == (0, 3)
    assert any("the last command your work ran did not succeed on its copy" in ln for ln in _skill_lines(desk))
    assert not [c for c in desk.router.calls if c["kind"] == "judge"], "a failed check was still judged"


def test_the_check_is_only_a_command_that_reads_its_own_folder():
    assert T.check_command(["ls", "python make_report.py --out summary.md"]) == "python make_report.py --out summary.md"
    assert T.check_command(["cat /etc/passwd"]) == ""
    assert T.check_command(["python ../other/x.py"]) == ""
    assert T.check_command([r"python C:\x\y.py"]) == ""
    assert json  # noqa: B018


def test_a_command_runs_in_the_room_only_from_that_try_s_own_copy(tmp_path):
    from types import SimpleNamespace

    home = tmp_path / "home"
    own = T.attempt_folder(home, "skp_x", 1)
    own.mkdir(parents=True)
    other = tmp_path / "work"
    other.mkdir()
    rid = T.rehearsal_id("skp_x", 1)
    shell = SimpleNamespace(name="shell")
    cfg = SimpleNamespace(home=home)
    T.open_room(rid, "debian:bookworm-slim")
    try:
        mine = SimpleNamespace(rehearsal_id=rid, workspace=str(own), config=cfg)
        assert T.command_in_room(shell, {"command": "ls"}, mine) is True
        assert T.command_in_room(SimpleNamespace(name="run_code"), {"command": "ls"}, mine) is False
        elsewhere = SimpleNamespace(rehearsal_id=rid, workspace=str(other), config=cfg)
        assert T.command_in_room(shell, {"command": "ls"}, elsewhere) is False
        another_try = SimpleNamespace(rehearsal_id=T.rehearsal_id("skp_x", 2), workspace=str(own), config=cfg)
        assert T.command_in_room(shell, {"command": "ls"}, another_try) is False
    finally:
        T.close_room(rid)
    assert T.command_in_room(shell, {"command": "ls"}, mine) is False
