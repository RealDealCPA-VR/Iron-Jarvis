"""29-c (R5.20): the sealed room on Linux WITHOUT a container program.

On a Linux PC with no working Docker or Podman, bubblewrap makes the room
(``sandbox/room_bwrap``): no image, no setup step, nothing downloaded or
asked. These pin:

* the ONE command line of a command in that room (pure): its own network,
  processes and session, the system folders read-only, the session's copy
  read-write, its ``.git`` link read-only, the history copy, the borrowed
  folders read-only, ``env -i`` and nothing of the app's environment, and
  never a flag that would open it (``NEVER_FLAGS``);
* what it borrows: the MAIN folder's ``.venv`` and ``node_modules`` read-only
  (``harness/main_env``'s own search), a program's own folder from the home
  only two folders down and never from a private top folder;
* the order: Docker or Podman first, then bubblewrap, and when neither, why
  for both; a room with an IMAGE (the try room, a taught skill's tries)
  never takes bubblewrap;
* the probe runs a REAL room and says why it was blocked;
* night tasks use it with NOTHING asked (a folder's "no" still holds), its
  setup downloads nothing, and the record says the sealed sentence AND that
  this room shares the PC's system core, so it is weaker (no "container");
* a sealed session's model is told what this room is; a page picture never
  starts in it (it has no page door).

On a Linux runner (``tests/windows_only.py`` ``LINUX_ONLY``, skipped by name
everywhere else) the SAME FIVE PROOFS as ``ironjarvis room-check`` run in a
real room, and a night task runs sealed with no Docker — required where the
release gate sets ``IJ_ROOM_BWRAP_REQUIRED=1``.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.core import procs
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.harness import night_room as NR
from iron_jarvis.sandbox import room as R
from iron_jarvis.sandbox import room_bwrap as RB
from tests import _sealed_room_fake as F

BWRAP = R.Engine("bwrap", "/usr/bin/bwrap")
DOCKER = R.Engine("docker", "/usr/bin/docker")
SYSTEM = [("ro", "/usr"), ("link:usr/bin", "/bin"), ("ro", "/etc")]


def _line(**over):
    kw = dict(
        env_cmd="/usr/bin/env", system=SYSTEM, workspace="/srv/work/proj-wt", git_dir="/srv/ij/rooms/r1/git",
        git_link="/srv/work/proj-wt/.git", binds=[("/srv/work/proj/.venv", "/workspace/.venv")],
        env=RB.room_env({"PATH": "/workspace/.venv/bin:" + RB.BASE_PATH, "VIRTUAL_ENV": "/workspace/.venv"}),
        cwd="/workspace", command="pytest -q", token="t0k",
    )
    kw.update(over)
    return RB.room_argv("/usr/bin/bwrap", **kw)


def _pairs(argv: list[str], flag: str) -> list[tuple[str, str]]:
    return [(argv[i + 1], argv[i + 2]) for i, a in enumerate(argv) if a == flag]


# --------------------------------------------------------------------------- #
# the room's command line (pure)
# --------------------------------------------------------------------------- #


def test_the_room_line_is_pinned():
    argv = _line()
    # the environment is ONLY the room's: env -i, then each name it gets
    assert argv[:2] == ["/usr/bin/env", "-i"]
    at = argv.index("/usr/bin/bwrap")
    names = sorted(a.split("=", 1)[0] for a in argv[2:at])
    assert names == sorted(["PATH", "HOME", "TMPDIR", "LANG", "TERM", "GIT_DIR", "GIT_WORK_TREE", "VIRTUAL_ENV"])
    assert f"HOME={R.ROOM_HOME}" in argv[2:at] and f"GIT_DIR={R.GIT_DIR}" in argv[2:at]
    # its own network, processes and session; it dies with the app
    assert argv[at + 1:at + 4] == ["--unshare-all", "--die-with-parent", "--new-session"]
    for flag in RB.NEVER_FLAGS:
        assert flag not in argv, flag
    # the system folders read-only (a folder that is a link stays a link)
    assert ("/usr", "/usr") in _pairs(argv, "--ro-bind") and ("/etc", "/etc") in _pairs(argv, "--ro-bind")
    assert ("usr/bin", "/bin") in _pairs(argv, "--symlink")
    # the copy read-write, its .git link read-only over its own place, the history copy
    assert _pairs(argv, "--bind") == [("/srv/work/proj-wt", "/workspace"), ("/srv/ij/rooms/r1/git", "/room/git")]
    assert ("/srv/work/proj-wt/.git", "/workspace/.git") in _pairs(argv, "--ro-bind")
    # the borrowed .venv read-only; nothing of the PC's home, /run or /var
    assert ("/srv/work/proj/.venv", "/workspace/.venv") in _pairs(argv, "--ro-bind")
    shown = [src for src, _d in _pairs(argv, "--ro-bind") + _pairs(argv, "--bind")]
    assert not any(s == "/" or s.startswith(("/home", "/root", "/run", "/var")) for s in shown), shown
    # an empty /tmp and home; the command last, under the same wrapper as every room
    assert ["--tmpfs", R.ROOM_HOME] == argv[argv.index(R.ROOM_HOME) - 1:argv.index(R.ROOM_HOME) + 1]
    assert argv[-6:] == ["/bin/sh", "-c", RB.ROOM_WRAPPER, "ij", "t0k", "pytest -q"]
    assert argv[argv.index("--chdir") + 1] == "/workspace"


def test_the_room_line_refuses_what_would_open_it():
    with pytest.raises(R.RoomRefused):
        _line(git_link="")  # the copy's .git link is never left writable
    with pytest.raises(R.RoomRefused):
        _line(system=[("ro", "/home")])  # only the listed system folders
    with pytest.raises(R.RoomRefused):
        _line(binds=[("relative/.venv", "/workspace/.venv")])
    with pytest.raises(R.RoomRefused):
        _line(env={"PATH": "/usr/bin", "BAD=NAME": "x"})


def test_the_probe_line_is_the_same_room():
    argv = RB.probe_argv("/usr/bin/bwrap", env_cmd="/usr/bin/env", system=SYSTEM)
    at = argv.index("/usr/bin/bwrap")
    assert argv[at:at + 4] == ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session"]
    assert argv[-1] == RB.PROBE_SCRIPT and "/proc/net/dev" in RB.PROBE_SCRIPT
    assert RB.interfaces("Inter-|\n face |\n    lo: 0 0\n  eth0: 1 2\n") == ["lo", "eth0"]


# --------------------------------------------------------------------------- #
# what it borrows
# --------------------------------------------------------------------------- #


def _venv(folder: Path) -> Path:
    venv = folder / ".venv"
    exe = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    exe.parent.mkdir(parents=True)
    exe.write_text("", encoding="utf-8")
    return venv


def test_it_borrows_the_main_folders_venv_and_node_modules_read_only(tmp_path, monkeypatch):
    monkeypatch.setattr(RB.shutil, "which", lambda _name: None)
    main = tmp_path / "proj"
    venv = _venv(main)
    (main / "node_modules" / ".bin").mkdir(parents=True)
    copy = tmp_path / "proj-wt"
    copy.mkdir()
    binds, env, words = RB.borrowed(str(copy), checkout=str(main), repo=str(main), user_home=tmp_path / "home")
    real_venv = os.path.realpath(venv)
    assert (real_venv, "/workspace/.venv") in binds
    assert (real_venv, real_venv) in binds  # its programs name this path inside them
    assert (os.path.realpath(main / "node_modules"), "/workspace/node_modules") in binds
    assert env["VIRTUAL_ENV"] == "/workspace/.venv"
    assert env["PATH"].split(":")[:2] == ["/workspace/.venv/bin", "/workspace/node_modules/.bin"]
    assert words == [".venv", "node_modules"]
    # the main folder itself is never one of them
    assert os.path.realpath(main) not in [src for src, _d in binds]
    # a copy with its own .venv borrows none
    _venv(copy)
    binds, env, _words = RB.borrowed(str(copy), checkout=str(main), repo=str(main), user_home=tmp_path / "home")
    assert not any(d.endswith(".venv") for _s, d in binds) and "VIRTUAL_ENV" not in env


def test_a_programs_own_folder_is_borrowed_only_deep_in_the_home(tmp_path):
    home = tmp_path / "home"

    def prog(rel: str) -> str:
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
        return str(path)

    keep = [str(tmp_path / "work")]
    nvm = prog(".nvm/versions/node/v20.1.0/bin/node")
    assert RB.tool_prefix(nvm, home=home, keep_out=keep) == os.path.realpath(home / ".nvm/versions/node/v20.1.0")
    # one folder down only (~/.local holds far more than one program)
    assert RB.tool_prefix(prog(".local/bin/uv"), home=home, keep_out=keep) == ""
    # never the home itself, never a private top folder
    assert RB.tool_prefix(prog("bin/tool"), home=home, keep_out=keep) == ""
    # never a folder that HOLDS the home (review of 29-c): a home at users/u
    # and a program at users/bin/x would show all of users/ in the room
    users = tmp_path / "users"
    (users / "u").mkdir(parents=True)
    above = users / "bin" / "x"
    above.parent.mkdir(parents=True)
    above.write_text("", encoding="utf-8")
    assert RB.tool_prefix(str(above), home=users / "u", keep_out=keep) == ""
    assert RB.tool_prefix(prog(".config/app/bin/x"), home=home, keep_out=keep) == ""
    assert RB.tool_prefix(prog(".ssh/keys/bin/x"), home=home, keep_out=keep) == ""
    # never a folder that holds the session's copy (or sits in it)
    assert RB.tool_prefix(prog("work/env/bin/x"), home=home, keep_out=[str(home / "work")]) == ""
    # not a program's own folder at all
    assert RB.tool_prefix(prog("tools/node/node"), home=home, keep_out=keep) == ""
    # never a top folder of the PC, never where a service's socket lives
    assert RB.tool_prefix("/var/bin/tool", home=home, keep_out=keep) == ""
    assert RB.tool_prefix("/run/user/1000/app/bin/tool", home=home, keep_out=keep) == ""


def test_a_folder_inside_a_system_folder_is_refused_before_anything_is_made(monkeypatch, tmp_path):
    """Every command sees the system folders whole (read-only): a session's
    copy, main folder, repository or the app's home inside one would show it
    and everything beside it, so ``start`` refuses it, naming the folder, and
    makes nothing (review of 29-c, mutation M1)."""
    made: list[str] = []
    monkeypatch.setattr(RB, "engine", lambda: BWRAP)
    monkeypatch.setattr(R, "guard_host_git", lambda *_a, **_k: made.append("guard"))
    monkeypatch.setattr(R, "mark_sealed", lambda *_a, **_k: made.append("mark"))
    monkeypatch.setattr(RB.BwrapRoom, "_clone", lambda self: made.append("clone"))
    monkeypatch.setattr(RB, "borrowed", lambda *_a, **_k: (made.append("borrowed"), ([], {}, []))[1])
    copy = tmp_path / "proj-wt"
    copy.mkdir()
    main = str(tmp_path / "proj")
    home = tmp_path / "home"
    # a test's own system folder, so the copy inside it exists on any PC
    own = tmp_path / "sys"
    (own / "proj-wt").mkdir(parents=True)
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, str(own)))
    cases = [
        ({"worktree": str(copy), "checkout": "/opt/work/app", "repo": "/opt/work/app", "home": home}, "/opt"),
        ({"worktree": str(copy), "checkout": main, "repo": "/usr/src/proj", "home": home}, "/usr"),
        ({"worktree": str(copy), "checkout": main, "repo": main, "home": "/etc/ij-home"}, "/etc"),
        ({"worktree": str(own / "proj-wt"), "checkout": main, "repo": main, "home": home}, str(own)),
    ]
    for kw, top in cases:
        room = RB.BwrapRoom("t-sys", branch="ij/t", **kw)
        with pytest.raises(R.RoomRefused) as got:
            room.start()
        assert f"inside {top}," in str(got.value), (kw, str(got.value))
        assert room.started is False
    assert made == []  # nothing marked, cloned or borrowed
    # the same room with every folder outside them starts
    room = RB.BwrapRoom("t-sys", worktree=str(copy), branch="ij/t", checkout=main, repo=main, home=home)
    room.start()
    assert room.started is True and made == ["guard", "mark", "clone", "borrowed"]


def _link(link: Path, target: Path) -> None:
    """A link the way a command in an earlier room could make one: a symbolic
    link, or on a Windows PC that may not make one, a junction."""
    try:
        os.symlink(target, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        if os.name != "nt":
            pytest.skip("this PC cannot make a link")
        import _winapi

        _winapi.CreateJunction(str(target), str(link))


def test_the_pc_never_makes_a_folder_through_a_link_in_the_copy(monkeypatch, tmp_path):
    """Review of 29-c: the empty folder a borrowed ``.venv`` or ``node_modules``
    is shown at is made in the session's copy by the PC — one part at a time,
    never through a link (or a junction) and never over a file: the room is
    refused in words and nothing is made where the link points."""
    copy = tmp_path / "proj-wt"
    copy.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    # an ordinary place: made, parts and all
    RB._make_place(str(copy), "app/.venv", ".venv")  # noqa: SLF001
    assert (copy / "app" / ".venv").is_dir()
    # a part a command replaced with a link to a folder of the PC's
    _link(copy / "web", outside)
    with pytest.raises(R.RoomRefused) as got:
        RB._make_place(str(copy), "web/node_modules", "node_modules")  # noqa: SLF001
    assert str(got.value) == RB.LINK_IN_COPY.format(name="node_modules", place="web/node_modules")
    assert not (outside / "node_modules").exists()
    # the last part itself a link, and a part that is a file
    _link(copy / ".venv", outside)
    with pytest.raises(R.RoomRefused):
        RB._make_place(str(copy), ".venv", ".venv")  # noqa: SLF001
    (copy / "lib").write_text("x", encoding="utf-8")
    with pytest.raises(R.RoomRefused):
        RB._make_place(str(copy), "lib/.venv", ".venv")  # noqa: SLF001
    with pytest.raises(R.RoomRefused):
        RB._make_place(str(copy), "../escape", ".venv")  # noqa: SLF001
    assert sorted(p.name for p in outside.iterdir()) == []
    # through the room's own start: refused, nothing made outside, not started
    monkeypatch.setattr(RB, "engine", lambda: BWRAP)
    monkeypatch.setattr(R, "guard_host_git", lambda *_a, **_k: None)
    monkeypatch.setattr(R, "mark_sealed", lambda *_a, **_k: None)
    monkeypatch.setattr(RB.BwrapRoom, "_clone", lambda self: None)
    venv = tmp_path / "proj" / "web" / ".venv"
    monkeypatch.setattr(RB, "borrowed", lambda *_a, **_k: ([(str(venv), "/workspace/web/.venv")], {}, [".venv"]))
    room = RB.BwrapRoom("t-link", home=tmp_path / "home", worktree=str(copy), branch="ij/t",
                        checkout=str(tmp_path / "proj"), repo=str(tmp_path / "proj"))
    with pytest.raises(R.RoomRefused) as got:
        room.start()
    assert "web/.venv" in str(got.value) and room.started is False
    assert not (outside / ".venv").exists()


def test_a_bubblewrap_spec_makes_a_bubblewrap_room_for_the_sessions_own_folder(monkeypatch, tmp_path):
    from iron_jarvis.harness import branches as B
    from iron_jarvis.harness import sessions as S

    F._isolate(monkeypatch)  # noqa: SLF001
    repo, wt = tmp_path / "repo", tmp_path / "repo-wt"
    facts = {"worktree": str(wt), "branch": "ij/t", "checkout": str(repo / "app"), "repo": str(repo)}
    monkeypatch.setattr(S, "get_row", lambda _e, _t: object())
    monkeypatch.setattr(S, "_setup", lambda _row: {})
    monkeypatch.setattr(B, "facts_of", lambda _setup: facts)
    room = R.room_for("t-bw", {"kind": "bwrap"}, home=tmp_path / "home", engine=object())
    assert isinstance(room, RB.BwrapRoom) and room.has_door is False and room.ports == []
    assert room.folder == os.path.join(str(wt), "app") and room.checkout == str(repo / "app")
    other = R.room_for("t-dk", {"image": "alpine:3.20", "deps": []}, home=tmp_path / "home", engine=object())
    assert type(other) is R.Room and other.has_door is True


# --------------------------------------------------------------------------- #
# which room, and why none
# --------------------------------------------------------------------------- #


@pytest.fixture
def rooms(monkeypatch):
    """Docker's and bubblewrap's answers, set by the test (nothing real)."""
    F._isolate(monkeypatch)  # noqa: SLF001
    box = {"container": R.Status(False, None, R.NO_ENGINE), "bwrap": R.Status(True, BWRAP, "")}
    monkeypatch.setattr(R, "_probe", lambda: box["container"])
    monkeypatch.setattr(RB, "NAMES", ("bwrap",))
    monkeypatch.setattr(RB, "on_linux", lambda: True)
    monkeypatch.setattr(RB, "probe", lambda: box["bwrap"])

    def set_(container=None, bwrap=None):
        if container is not None:
            box["container"] = container
        if bwrap is not None:
            box["bwrap"] = bwrap
        R.forget_status()

    yield set_
    R.reset_for_tests()


def test_docker_or_podman_first_then_bubblewrap_and_why_for_both(rooms):
    st = R.status()
    assert st.ready and st.kind == "bwrap" and st.engine.label == "bubblewrap"
    shown = st.public()
    assert shown["kind"] == "bwrap" and shown["engine"] == "bubblewrap" and shown["note"] == RB.WEAKER
    rooms(container=R.Status(True, DOCKER, ""))
    assert R.status().kind == "container" and "note" not in R.status().public()
    rooms(container=R.Status(False, None, R.NO_ENGINE), bwrap=R.Status(False, None, RB.NOT_FOUND))
    assert R.status().reason == RB.NO_ROOM and "bubblewrap" in RB.NO_ROOM
    down = R.ENGINE_DOWN.format(name="Docker")
    blocked = RB.BLOCKED.format(detail="setting up uid map: Permission denied")
    rooms(container=R.Status(False, DOCKER, down), bwrap=R.Status(False, BWRAP, blocked))
    assert R.status().reason == f"{down} {blocked}"


def test_off_linux_there_is_no_bubblewrap_room(rooms, monkeypatch):
    monkeypatch.setattr(RB, "on_linux", lambda: False)
    R.forget_status()
    assert R.status() == R.Status(False, None, R.NO_ENGINE)


def test_the_doctor_says_what_this_room_is_and_how_to_get_one(rooms, monkeypatch):
    import importlib

    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")  # the package's name is a function too
    row = doctor.check_sealed_room()
    assert row["ok"] is True and "Sealed room: ready (bubblewrap)." in row["detail"]
    assert RB.WEAKER in row["detail"]
    rooms(bwrap=R.Status(False, None, RB.NOT_FOUND))
    monkeypatch.setattr(doctor, "_ON_LINUX", True)
    row = doctor.check_sealed_room()
    assert row["ok"] is False and RB.NO_ROOM in row["detail"] and "bubblewrap" in row["fix"]
    assert row["fix"].startswith("Install the package bubblewrap")
    # installed but not allowed to make a room: never "install it" (review of 29-c)
    blocked = RB.BLOCKED.format(detail="setting up uid map: Permission denied")
    rooms(bwrap=R.Status(False, BWRAP, blocked))
    row = doctor.check_sealed_room()
    assert row["ok"] is False and blocked in row["detail"] and row["fix"] == doctor.BWRAP_BLOCKED_FIX
    assert "Install the package" not in row["fix"]
    rooms(container=R.Status(True, DOCKER, ""))
    assert "note" not in R.status().public() and "weaker" not in doctor.check_sealed_room()["detail"]


def test_a_room_with_an_image_never_takes_bubblewrap(rooms):
    from iron_jarvis.sandbox.docker_runtime import DockerSandbox
    from iron_jarvis.skills import teach

    assert R.status().kind == "bwrap"
    assert R.container_status().ready is False
    with pytest.raises(R.RoomRefused):
        R._engine()  # noqa: SLF001 — the image calls' engine
    assert DockerSandbox().available() is False
    assert "needs Docker or Podman" in teach.room_note("alpine:3.20")


def _done(out: str = "", err: str = "", rc: int = 0, timed_out: bool = False) -> procs.Result:
    return procs.Result(returncode=rc, stdout=out.encode(), stderr=err.encode(), timed_out=timed_out)


def test_the_probe_runs_a_real_room_and_says_why_it_was_blocked(monkeypatch):
    seen: list[list[str]] = []
    answer = {"r": _done("Inter-|\n face |\n    lo: 0 0\nij-room-ok\n")}

    def run(argv, **kw):
        seen.append(list(argv))
        assert kw["env"] == RB.HOST_ENV  # none of the app's own environment
        return answer["r"]

    monkeypatch.setattr(RB, "NAMES", ("bwrap",))
    monkeypatch.setattr(RB, "on_linux", lambda: True)
    monkeypatch.setattr(RB, "find", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(RB, "as_admin", lambda: False)  # the same answer when the suite runs as root
    monkeypatch.setattr(RB.procs, "run", run)
    st = RB.probe()
    assert st.ready and st.engine == BWRAP
    assert "--unshare-all" in seen[-1] and seen[-1][-1] == RB.PROBE_SCRIPT
    answer["r"] = _done(err="bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted\n", rc=1)
    st = RB.probe()
    assert not st.ready and st.engine == BWRAP
    assert st.reason == RB.BLOCKED  # bubblewrap's own line only in the log (review of 29-c)
    answer["r"] = _done("Inter-|\n face |\n    lo: 0\n  eth0: 1\nij-room-ok\n")
    st = RB.probe()
    assert st.ready is False and st.reason == RB.OPEN_NETWORK  # a room that still sees a network is no room
    # Review of 29-c: a room that listed NO network (a PC whose own programs
    # the room does not show: its ``cat`` not found) could not be checked —
    # never said as "could still reach a network", and never used.
    for out, err in (("ij-room-ok\n", "/bin/sh: 1: cat: not found\n"), ("Inter-|\n face |\nij-room-ok\n", "")):
        answer["r"] = _done(out, err=err)
        st = RB.probe()
        assert st == R.Status(False, BWRAP, RB.UNCHECKED), st
    # H-39 (validator V1 on 29-c): bubblewrap's own exit code decides too: a
    # room that printed the loopback alone and its mark but exited non-zero
    # (a step after the look failed) is not ready.
    for rc in (1, 2, 125, -9):
        answer["r"] = _done("Inter-|\n face |\n    lo: 0 0\nij-room-ok\n", err="bwrap: x\n", rc=rc)
        st = RB.probe()
        assert st == R.Status(False, BWRAP, RB.BLOCKED), (rc, st)
    answer["r"] = _done(timed_out=True, rc=None)
    assert RB.probe().reason == RB.SLOW.format(s=int(RB.PROBE_TIMEOUT_S))
    monkeypatch.setattr(RB, "find", lambda: None)
    assert RB.probe() == R.Status(False, None, RB.NOT_FOUND)
    monkeypatch.setattr(RB, "NAMES", ())
    assert RB.probe() is None  # not looked for at all


def test_iron_jarvis_running_as_the_administrator_never_starts_bubblewrap(monkeypatch, platform):
    """Review of 29-c: bubblewrap started by root keeps every capability
    (bubblewrap's own rule for a caller whose user is 0), so a command could
    make the room's read-only folders writable. Running as root (its real
    or its effective user 0), the probe answers ``AS_ADMIN`` BEFORE
    bubblewrap is started, and the room's answer, Settings, the doctor (with
    what to do), a night task and ``room-check`` all say it."""
    import importlib

    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")
    F._isolate(monkeypatch)  # noqa: SLF001
    monkeypatch.setattr(R, "_probe", lambda: R.Status(False, None, R.NO_ENGINE))
    monkeypatch.setattr(RB, "NAMES", ("bwrap",))
    monkeypatch.setattr(RB, "on_linux", lambda: True)
    monkeypatch.setattr(RB, "find", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(doctor, "_ON_LINUX", True)
    started: list[list[str]] = []
    real_run = RB.procs.run

    def run(argv, **kw):
        # H-40 part B: ``procs.run`` is one function for the whole process;
        # only bubblewrap's own lines are this test's. Any other start (on
        # Windows the fence's once-per-process trial, from whatever thread
        # meets it first) runs as it would and is never counted here.
        if not any(str(x).endswith("bwrap") for x in argv or ()):
            return real_run(argv, **kw)
        started.append(list(argv))
        return _done("Inter-|\n face |\n    lo: 0\nij-room-ok\n")

    monkeypatch.setattr(RB.procs, "run", run)
    ids = {"geteuid": 1000, "getuid": 1000}
    monkeypatch.setattr(os, "geteuid", lambda: ids["geteuid"], raising=False)
    monkeypatch.setattr(os, "getuid", lambda: ids["getuid"], raising=False)
    try:
        assert RB.probe() == R.Status(True, BWRAP, "") and len(started) == 1  # an ordinary user: made
        for who in ("geteuid", "getuid"):
            ids.update(geteuid=1000, getuid=1000)
            ids[who] = 0
            started.clear()
            assert RB.probe() == R.Status(False, BWRAP, RB.AS_ADMIN), who
            assert started == [], who  # bubblewrap never started
        R.forget_status()
        st = R.status()
        assert st.ready is False and st.reason == f"{R.NO_ENGINE} {RB.AS_ADMIN}"
        view = NR.view(platform.config, platform.engine)
        assert view["ready"] is False and RB.AS_ADMIN in view["reason"] and "note" not in view
        row = doctor.check_sealed_room()
        assert row["ok"] is False and RB.AS_ADMIN in row["detail"] and row["fix"] == RB.FIX_AS_ADMIN
        assert NR.decide(platform.config, platform.engine, {"folder": "/srv/proj"}) == (None, st.reason)
        checked = R.self_check(bubblewrap=True)
        # H-39: only bubblewrap's own starts count here (``run`` above).
        assert checked["ok"] is False and checked["error"] == RB.AS_ADMIN and started == []
    finally:
        R.reset_for_tests()


#: VOCABULARY.md's 29-c row: never on screen for the sealed room.
NEVER_ON_SCREEN = ("sandbox", "container", "namespace", "kernel", "bwrap")


def _plain(text: str) -> list[str]:
    import re

    return [w for w in NEVER_ON_SCREEN if re.search(rf"\b{w}s?\b", text, re.IGNORECASE)]


def test_a_blocked_room_is_said_in_plain_words_and_the_log_keeps_bubblewraps_own(
        monkeypatch, platform, caplog):
    """Review of 29-c: bubblewrap's own first line names the PC's insides
    (namespaces, the kernel). Wherever a blocked room is said — the probe's
    reason, the room's one answer with Docker's, Settings, the doctor's row
    and fix, a night task's "Not sealed" — it is :data:`room_bwrap.BLOCKED`'s
    plain words, never that line; the log keeps it."""
    import importlib
    import logging

    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")
    F._isolate(monkeypatch)  # noqa: SLF001
    monkeypatch.setattr(R, "_probe", lambda: R.Status(False, None, R.NO_ENGINE))
    monkeypatch.setattr(RB, "NAMES", ("bwrap",))
    monkeypatch.setattr(RB, "on_linux", lambda: True)
    monkeypatch.setattr(RB, "find", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(RB, "as_admin", lambda: False)  # the same answer when the suite runs as root
    monkeypatch.setattr(doctor, "_ON_LINUX", True)
    said = {"r": None}

    def run(_argv, **_kw):
        if isinstance(said["r"], Exception):
            raise said["r"]
        return said["r"]

    monkeypatch.setattr(RB.procs, "run", run)
    raw = [
        "bwrap: No permissions to creating new namespace, likely because the kernel does not allow non-privileged "
        "user namespaces. On e.g. debian this can be enabled with 'sysctl kernel.unprivileged_userns_clone=1'.",
        "bwrap: setting up uid map: Permission denied",
        "bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted",
    ]
    cases = [(_done(err=line + "\n", rc=1), RB.BLOCKED, line) for line in raw]
    cases.append((PermissionError("blocked"), RB.BLOCKED, "PermissionError"))
    cases.append((_done("Inter-|\n face |\n    lo: 0\n  eth0: 1\nij-room-ok\n"), RB.OPEN_NETWORK, "eth0"))
    try:
        for result, want, logged in cases:
            said["r"] = result
            R.forget_status()
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger=RB.log.name):
                st = R.status()
            assert st.ready is False and st.reason == f"{R.NO_ENGINE} {want}", st
            assert logged[:120] in caplog.text, caplog.text  # the PC's own words, for whoever looks
            row = doctor.check_sealed_room()
            why = NR.decide(platform.config, platform.engine, {"folder": "/srv/proj"})[1]
            shown = [st.reason, R.status().public()["reason"], NR.view(platform.config, platform.engine)["reason"],
                     row["detail"], row["fix"], NR.not_sealed_words(why)]
            for text in shown:
                assert _plain(text) == [], (text, _plain(text))
                assert logged[:40] not in text and "Permission denied" not in text and "RTM_NEWADDR" not in text
            assert row["fix"] == doctor.BWRAP_BLOCKED_FIX
    finally:
        R.reset_for_tests()
    # Every sentence of this room that can reach the screen, in the same words.
    for text in (RB.NOT_LINUX, RB.NOT_FOUND, RB.SLOW, RB.BLOCKED, RB.OPEN_NETWORK, RB.NO_ROOM, RB.WEAKER,
                 RB.IN_SYSTEM_FOLDER, RB.LINK_IN_COPY, NR.SEALED_BWRAP, doctor.BWRAP_BLOCKED_FIX, RB.UNCHECKED,
                 RB.AS_ADMIN, RB.HOME_IN_SYSTEM, RB.FIX_AS_ADMIN, RB.FIX_HOME_IN_SYSTEM):
        assert _plain(text) == [], text


# --------------------------------------------------------------------------- #
# night tasks: nothing asked, nothing downloaded, the truth on the record
# --------------------------------------------------------------------------- #


def test_a_night_task_uses_bubblewrap_with_nothing_asked_and_a_no_still_holds(rooms, platform, tmp_path):
    from iron_jarvis.harness import folder_defaults as FD

    folder = str(tmp_path / "proj")
    task = {"folder": folder, "try_on": []}
    cfg = platform.config
    assert NR.decide(cfg, platform.engine, task) == ({"kind": "bwrap"}, "")
    FD.save_room(platform.engine, folder, {"answer": "no", "at": "2026-12-14T00:00:00"})
    assert NR.decide(cfg, platform.engine, task) == (None, NR.DECLINED)
    FD.save_room(platform.engine, folder, {"answer": "yes", "image": "alpine:3.20", "prepare": "",
                                           "dep_paths": [], "at": "2026-12-14T00:00:00"})
    assert NR.decide(cfg, platform.engine, task) == ({"kind": "bwrap"}, "")
    assert NR.decide(cfg, platform.engine, {**task, "try_on": [{"provider": "a"}]}) == (None, NR.TRY_ON)
    cfg.night_sealed = False
    assert NR.decide(cfg, platform.engine, task) == (None, NR.OFF)


def test_the_tonight_list_asks_nothing_when_bubblewrap_makes_the_room(rooms, platform, tmp_path):
    from iron_jarvis.daemon.routes.night_room import list_part
    from iron_jarvis.harness import night as N

    d = SimpleNamespace(platform=platform)
    part = list_part(d, [{"state": N.QUEUED, "folder": str(tmp_path / "proj")}])
    assert part["ready"] is True and part["kind"] == "bwrap" and part["asks"] == []
    rooms(container=R.Status(True, DOCKER, ""))
    assert [a["folder"] for a in list_part(d, [{"state": N.QUEUED, "folder": str(tmp_path / "proj")}])["asks"]] \
        == [str(tmp_path / "proj")]


def test_its_setup_downloads_nothing_and_refuses_when_bubblewrap_cannot(rooms, monkeypatch, tmp_path):
    def no_engine_call():
        raise AssertionError("no Docker or Podman call for bubblewrap's room")

    monkeypatch.setattr(R, "_engine", no_engine_call)
    spec = NR.prepare({"kind": "bwrap", "image": "node:20", "prepare": "npm ci"}, folder=str(tmp_path), git={},
                      home=tmp_path / "home")
    assert spec["kind"] == "bwrap" and spec["image"] == "" and spec["deps"] == []
    assert R.clean_spec({**spec, "ports": [3000], "image": "node:20"}) == spec
    rooms(bwrap=R.Status(False, BWRAP, RB.BLOCKED.format(detail="x")))
    with pytest.raises(R.RoomRefused):
        NR.prepare({"kind": "bwrap"}, folder=str(tmp_path), git={}, home=tmp_path / "home")


async def test_from_chat_a_yes_downloads_nothing_where_bubblewrap_makes_the_room(rooms, platform, tmp_path):
    """Asked in chat ("set up the sealed room for this folder") where
    bubblewrap makes the room: no card names a download, nothing is
    downloaded or set up, no image is kept (one is named only on a PC that
    uses it, on its own card), and a yes only takes a "no" back; the
    folder's reader, the tools' descriptions and the setting say the same
    (review of 29-c)."""
    from iron_jarvis.harness import folder_defaults as FD
    from iron_jarvis.settings import records_build as RBT
    from iron_jarvis.settings import schema

    folder = tmp_path / "shop"
    folder.mkdir()
    (folder / "pyproject.toml").write_text("[project]\nname='shop'\n", encoding="utf-8")
    tools = {t.name: t for t in RBT.build_record_tools(platform)}
    tool, show = tools["night_room_set"], tools["build_folder_show"]
    sealed = f"sealed: {RBT.ROOM_BWRAP_WORDS}"
    yes = {"folder": str(folder), "answer": "yes"}
    assert await tool.spend_check(yes, None) is None  # the ordinary card: no download to consent to
    res = await tool.execute(yes, None)
    assert res.ok and res.output.startswith("Nothing was changed") and RBT.ROOM_BWRAP_WORDS in res.output
    assert "record_change" not in (res.data or {})
    assert FD.read_room(platform.engine, str(folder)) is None  # no image kept
    assert f"Sealed room for night tasks: {sealed}" in (await show.execute({"folder": str(folder)}, None)).output
    # a "no" holds; a yes takes it back, with Undo
    res = await tool.execute({"folder": str(folder), "answer": "no"}, None)
    assert res.ok and FD.read_room(platform.engine, str(folder))["answer"] == "no"
    assert res.data["record_change"]["old"] == sealed
    assert "Sealed room for night tasks: no" in (await show.execute({"folder": str(folder)}, None)).output
    res = await tool.execute(yes, None)
    assert res.ok and "sealed room again" in res.output and RBT.ROOM_BWRAP_WORDS in res.output
    for word in ("download ", "downloads ", "install step", "page door"):
        assert word not in res.output, word
    assert FD.read_room(platform.engine, str(folder)) is None
    card = res.data["record_change"]
    assert card["old"].startswith("no:") and card["new"] == sealed
    # forget: nothing is asked again where bubblewrap makes the room
    FD.save_room(platform.engine, str(folder), {"answer": "no", "at": "2026-12-14T00:00:00"})
    res = await tool.execute({"folder": str(folder), "answer": "forget"}, None)
    assert res.ok and "asks again" not in res.output and RBT.ROOM_BWRAP_WORDS in res.output
    # where Docker or Podman makes it, the yes names the download on its card, as before
    rooms(container=R.Status(True, DOCKER, ""))
    check = await tool.spend_check(yes, None)
    assert check is not None and check.ask is True and "downloads" in check.words
    out = (await show.execute({"folder": str(folder)}, None)).output
    assert "Sealed room for night tasks: not answered yet" in out
    # the words the model and Settings read
    assert "or on Linux bubblewrap" in tool.description and 'only takes a "no" back' in tool.description
    assert "or on Linux bubblewrap, which needs nothing set up" in RBT.CodingSessionSealedTool.description
    assert "(bubblewrap's room has none)" in RBT.CodingSessionSealedTool.description
    help_ = schema.get("night_sealed").help
    assert "On Linux with bubblewrap instead" in help_ and "there is nothing to set up and nothing is asked" in help_


#: Review 4 of 29-c: what bubblewrap's room SHOWS read-only, so no sentence a
#: bubblewrap PC reaches may say the room holds only the copy, or none of the
#: user's other files.
_NEVER_SAID_OF_BWRAP = (
    "holds only", "held only", "none of your other files", "none of the user's other files",
    "none of the PC's other files", "Your home folder, your other projects",
)


def _bwrap_part(text: str, start: str) -> str:
    """The bubblewrap clause of a sentence that names both rooms."""
    assert start in text, start
    return text[text.index(start):]


def test_no_sentence_says_bubblewrap_s_room_holds_only_the_copy():
    """Review 4 of 29-c: bubblewrap's room shows, read-only, the PC's system
    folders, the main folder's .venv and node_modules and the folder of a
    Python or Node installed elsewhere (``borrowed``/``tool_prefix``). Every
    sentence a bubblewrap PC reaches says what it can read, never "only" or
    "none of your other files": the setting's help, both chat tools, what
    the model is told (a session's and a night task's), the switch's refusal,
    Settings' note, the record, and this release's Handbook section."""
    from iron_jarvis.daemon.routes.night import SEALED_MODEL_NOTE_BWRAP
    from iron_jarvis.harness.night_room import SEALED_BWRAP
    from iron_jarvis.harness.sealed_session import MODEL_NOTE_BWRAP, NEEDS_COPY
    from iron_jarvis.settings import records_build as RBT
    from iron_jarvis.settings import schema

    shows = "/usr, /etc, /opt"
    parts = {
        "setting": _bwrap_part(schema.get("night_sealed").help, "On Linux with bubblewrap instead"),
        "night_room_set": _bwrap_part(RBT.NightRoomSetTool.description, "on Linux with bubblewrap it holds"),
        "coding_session_sealed": _bwrap_part(RBT.CodingSessionSealedTool.description, "with bubblewrap it holds"),
        "session model": MODEL_NOTE_BWRAP,
        "night model": SEALED_MODEL_NOTE_BWRAP,
    }
    for name, text in parts.items():
        for said in _NEVER_SAID_OF_BWRAP:
            assert said not in text, (name, said)
        assert shows in text and "read-only" in text and ".venv" in text, name
        assert "Python or Node" in text, name
    for name, text in {"refusal": NEEDS_COPY, "Settings": RB.WEAKER, "record": SEALED_BWRAP,
                       "chat": RBT.ROOM_BWRAP_WORDS}.items():
        for said in _NEVER_SAID_OF_BWRAP:
            assert said not in text, (name, said)
    assert "read-only" in RB.WEAKER and "It has no network" in RB.WEAKER
    # this release's Handbook section
    import re

    hb = (Path(__file__).resolve().parents[1] / "docs" / "HANDBOOK.md").read_text(encoding="utf-8")
    hb = hb.replace("\r\n", "\n")
    head = re.search(r"^## On Linux, the sealed room is ready with nothing to download \(v[0-9.]+\)$", hb, re.M)
    assert head is not None
    section = hb[head.end():].split("\n## ", 1)[0]
    for said in _NEVER_SAID_OF_BWRAP:
        assert said not in section, said
    flat = " ".join(section.split())
    assert "the folder of the Python your `.venv` was made from, or of your Node" in flat
    assert "`/usr`, `/etc`, `/opt`" in flat


def test_a_bubblewrap_tasks_tests_never_say_its_main_folders_code_ran():
    """The main folder itself is never in bubblewrap's room (only its .venv
    and node_modules), so an editable install that could not be pointed at
    the branch is no reason to doubt a pass there (review of 29-c)."""
    from iron_jarvis.daemon.routes.night import MAIN_CODE_NOT_IN_ROOM, tests_record_words
    from iron_jarvis.harness.main_env import MainEnv

    odd = MainEnv(venv="/srv/proj/.venv", venv_bin="/srv/proj/.venv/bin", untrusted="an editable install of x")
    words, trusted = tests_record_words("passed", odd, in_room=True)
    assert trusted is True and words.endswith(MAIN_CODE_NOT_IN_ROOM) and "NOT TRUSTED" not in words
    words, trusted = tests_record_words("passed", odd, in_room=False)  # on the PC: as before
    assert trusted is False and "NOT TRUSTED: an editable install of x." in words
    plain = MainEnv(venv="/srv/proj/.venv", venv_bin="/srv/proj/.venv/bin")
    assert tests_record_words("failed", plain, in_room=True) == (
        "Its tests failed. They ran with your main folder's environment.", True)
    assert tests_record_words("passed", None, in_room=True) == ("Its tests passed.", True)


async def test_a_folder_inside_a_system_folder_runs_as_before_where_bubblewrap_makes_the_room(
        rooms, platform, tmp_path, monkeypatch):
    """Review of 29-c: bubblewrap's room shows every system folder whole, so
    it cannot hold a folder inside one (``/opt``, ``/usr``, ...). Its night
    tasks then run as before, "Not sealed" and why (D-29.1), never refused;
    a session's switch and the start box refuse in words before anything is
    set up; chat and Settings say the same (``room_bwrap.misfit``)."""
    from iron_jarvis.harness import folder_defaults as FD
    from iron_jarvis.harness import sealed_session as SS
    from iron_jarvis.settings import records_build as RBT

    own = tmp_path / "sys"  # a test's own system folder, so a folder inside it exists on any PC
    folder = own / "shop"
    folder.mkdir(parents=True)
    outside = tmp_path / "proj"
    outside.mkdir()
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, str(own)))
    why = RB.IN_SYSTEM_FOLDER.format(what="its folder", top=str(own))
    cfg = platform.config
    # night tasks: as before, and why
    assert NR.decide(cfg, platform.engine, {"folder": str(folder)}) == (None, why)
    copy_why = RB.IN_SYSTEM_FOLDER.format(what="its copy of the folder", top=str(own))
    assert NR.decide(cfg, platform.engine, {"folder": str(outside)},
                     (("its copy of the folder", str(folder)),)) == (None, copy_why)
    assert NR.decide(cfg, platform.engine, {"folder": str(outside)}) == ({"kind": "bwrap"}, "")
    assert NR.not_sealed_words(why) == f"Not sealed: {why}."
    # a session: refused in words, nothing set up
    with pytest.raises(SS.SealRefused) as got:
        SS.folder_ready(platform, str(folder))
    assert got.value.code == SS.CODE_NOT_AVAILABLE and str(got.value) == why[:1].upper() + why[1:] + "."
    with pytest.raises(SS.SealRefused):
        SS.folder_ready(platform, str(outside), (("its copy of the folder", str(folder)),))
    assert SS.folder_ready(platform, str(outside)) == {"kind": "bwrap"}
    # chat: the folder's words, and a yes says it cannot be
    tools = {t.name: t for t in RBT.build_record_tools(platform)}
    shown = (await tools["build_folder_show"].execute({"folder": str(folder)}, None)).output
    assert f"Sealed room for night tasks: not sealed: {why}" in shown
    res = await tools["night_room_set"].execute({"folder": str(folder), "answer": "yes"}, None)
    assert not res.ok and why in res.error and FD.read_room(platform.engine, str(folder)) is None
    # Settings: a kept answer's row says why
    FD.save_room(platform.engine, str(folder), {"answer": "no", "at": "2026-12-14T00:00:00"})
    FD.save_room(platform.engine, str(outside), {"answer": "no", "at": "2026-12-14T00:00:00"})
    rows = {os.path.basename(r["folder"]): r["why"] for r in NR.view(cfg, platform.engine)["folders"]}
    assert rows == {"shop": why, "proj": ""}


async def test_iron_jarvis_own_folder_in_a_system_folder_means_no_bubblewrap_room_anywhere(
        rooms, platform, tmp_path, monkeypatch):
    """Review of 29-c: Iron Jarvis's own folder (``build_platform`` notes it)
    inside a system folder is the whole PC's answer, said ONCE in
    ``room.bwrap_status``: the room is not available, so every door, Settings,
    the doctor (with what to do), the Tonight list, chat and the room's own
    start agree — never "ready (bubblewrap)" beside a folder that cannot use it."""
    import importlib

    from iron_jarvis.daemon.routes.night_room import list_part
    from iron_jarvis.harness import night as N
    from iron_jarvis.harness import sealed_session as SS
    from iron_jarvis.settings import records_build as RBT

    doctor = importlib.import_module("iron_jarvis.onboarding.doctor")
    monkeypatch.setattr(doctor, "_ON_LINUX", True)
    own = tmp_path / "sys"  # a test's own system folder
    home = own / "ij"
    home.mkdir(parents=True)
    outside = tmp_path / "proj"
    outside.mkdir()
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, str(own)))
    cfg = platform.config
    assert R.status().kind == "bwrap"  # the app's own folder (the fixture's) is outside: ready
    R.note_app_home(str(home))
    why = RB.HOME_IN_SYSTEM.format(top=str(own))
    assert RB.home_misfit(home) == why
    assert R.bwrap_status() == R.Status(False, BWRAP, why)  # the remembered answer
    # review 4: a FRESH ask (the memory dropped, or "check again") says the
    # same: the home check holds on the probe's own path too
    R.forget_status()
    assert R.bwrap_status() == R.Status(False, BWRAP, why)
    assert R.bwrap_status(refresh=True) == R.Status(False, BWRAP, why)
    R.forget_status()
    st = R.status()
    assert st.ready is False and st.kind == "" and st.reason == f"{R.NO_ENGINE} {why}"
    # night tasks: as before, and why
    assert NR.decide(cfg, platform.engine, {"folder": str(outside)}) == (None, st.reason)
    # a session's switch and the start box: refused in words, nothing set up
    with pytest.raises(SS.SealRefused) as got:
        SS.folder_ready(platform, str(outside))
    assert got.value.code == SS.CODE_NOT_AVAILABLE and why in str(got.value)
    # Settings and the Tonight list: not available, and why; nothing asked
    view = NR.view(cfg, platform.engine)
    assert view["ready"] is False and why in view["reason"] and "note" not in view
    part = list_part(SimpleNamespace(platform=platform), [{"state": N.QUEUED, "folder": str(outside)}])
    assert part["ready"] is False and part["asks"] == [] and why in part["reason"]
    # the doctor: what to do, never "install it" or "this PC's settings"
    row = doctor.check_sealed_room()
    assert row["ok"] is False and why in row["detail"] and row["fix"] == RB.FIX_HOME_IN_SYSTEM
    # chat never says this folder's night tasks run sealed
    tools = {t.name: t for t in RBT.build_record_tools(platform)}
    shown = (await tools["build_folder_show"].execute({"folder": str(outside)}, None)).output
    assert RBT.ROOM_BWRAP_WORDS not in shown and "Sealed room for night tasks:" in shown
    # the room itself refuses to start
    room = RB.BwrapRoom("t-home", home=home, worktree=str(outside), branch="ij/t")
    with pytest.raises(R.RoomRefused) as refused:
        room.start()
    assert str(refused.value) == why and room.started is False
    # the same PC with the app's own folder outside: ready again
    R.note_app_home(str(tmp_path / "home"))
    assert R.status().kind == "bwrap" and NR.view(cfg, platform.engine)["ready"] is True


def _row(engine, session_id: str, confinement: str) -> None:
    with session_scope(engine) as db:
        db.add(ToolInvocation(session_id=session_id, agent_run_id="r", tool="shell", ok=True,
                              confinement=confinement))
        db.commit()


def test_the_record_says_bubblewrap_made_it_and_that_it_is_weaker(platform):
    spec = {"kind": "bwrap", "at": "2026-12-14T00:00:00"}
    _row(platform.engine, "build:t-bw", "room")
    assert NR.record_words(platform.engine, "t-bw", [], {R.SETUP_KEY: spec}) == (True, NR.SEALED_BWRAP)
    # Review of 29-c: its own first clause — that room also held this PC's own
    # programs and the main folder's packages, read-only: never "only".
    assert NR.SEALED_BWRAP.startswith(
        "Its commands ran in a sealed room that held this task's copy of the folder, with this PC's own programs "
        "and your main folder's packages read-only, and had no network. ")
    assert "held only" not in NR.SEALED_BWRAP and "held only" in NR.SEALED
    for words in (NR.SEALED_BWRAP, RB.WEAKER, RB.NO_ROOM):
        assert "bubblewrap" in words or "Docker" in words
        low = words.lower()
        assert "container" not in low and "sandbox" not in low, words
    assert "system core" in NR.SEALED_BWRAP and "weaker" in NR.SEALED_BWRAP
    # one row that ran on the PC: not sealed, whatever made the room
    _row(platform.engine, "build:t-bw", "native")
    assert NR.record_words(platform.engine, "t-bw", [], {R.SETUP_KEY: spec})[0] is False
    # a container room's record is unchanged
    _row(platform.engine, "build:t-dk", "room")
    assert NR.record_words(platform.engine, "t-dk", [], {R.SETUP_KEY: {"image": "alpine:3.20", "deps": []}}) \
        == (True, NR.SEALED)


def test_the_model_is_told_what_this_room_is(rooms, platform):
    from iron_jarvis.daemon.routes.night import SEALED_MODEL_NOTE, SEALED_MODEL_NOTE_BWRAP, sealed_model_note
    from iron_jarvis.harness import sealed_session as SS

    assert sealed_model_note("bwrap") == SEALED_MODEL_NOTE_BWRAP
    assert sealed_model_note("container") == SEALED_MODEL_NOTE and sealed_model_note("") == ""
    assert SS.model_note("t1", {R.SETUP_KEY: {"kind": "bwrap"}}) == SS.MODEL_NOTE_BWRAP
    assert SS.model_note("t1", {R.SETUP_KEY: {"image": "alpine:3.20"}}) == SS.MODEL_NOTE
    assert SS.model_note("t1", {R.SWITCH_KEY: True}) == SS.MODEL_NOTE
    for note in (SEALED_MODEL_NOTE_BWRAP, SS.MODEL_NOTE_BWRAP):
        assert "read-only" in note and "/workspace" in note and "no network" in note
        # programs installed in the home folder are not in the room (review of 29-c)
        assert "home folder are NOT there" in note and "~/.local/bin" in note and "python -m pytest" in note
    # a background program's port: nothing else reaches it, the session's commands included
    assert "your other commands cannot reach it either" in SS.MODEL_NOTE_BWRAP
    # the session switch needs no folder set-up: nothing to download
    assert SS.folder_ready(platform, "/srv/proj") == {"kind": "bwrap"}
    rooms(container=R.Status(True, DOCKER, ""))
    with pytest.raises(SS.SealRefused) as got:
        SS.folder_ready(platform, "/srv/proj")
    assert got.value.code == SS.CODE_SETUP


async def test_a_background_program_in_a_bubblewrap_room_starts_with_the_rooms_own_environment(
        platform, tmp_path, monkeypatch):
    """29-b's ``process_start`` in a bubblewrap room: its ``env`` and ``bwrap``
    start with ``HOST_ENV`` (never the app's own, a frozen build's library
    path above all), and its line is the room's (review of 29-c, M5)."""
    from iron_jarvis.harness import process as P
    from iron_jarvis.tools.base import ToolContext

    F._isolate(monkeypatch)  # noqa: SLF001
    thread = "bw-program"
    copy = tmp_path / "proj"
    copy.mkdir()
    R.seal(thread, {"kind": "bwrap", "image": "", "deps": [], "at": "2026-12-14T00:00:00"})
    room = RB.BwrapRoom(thread, home=platform.config.home, worktree=str(copy), branch="ij/t")
    room.started = True  # nothing real: the line below stands in for the room's
    monkeypatch.setattr(room, "program_argv", lambda command, *, cwd, token: ["room-line", command, token])
    with R._LOCK:  # noqa: SLF001
        R._ROOMS[thread] = room  # noqa: SLF001
    seen: dict = {}

    def spawn(argv, **kw):
        seen.update(argv=list(argv), env=kw.get("env"))
        raise OSError("a stand-in: nothing starts")

    monkeypatch.setattr(P.procs, "spawn", spawn)
    ctx = ToolContext(workspace=copy, session_id=f"build:{thread}", agent_run_id="bw-p1", config=platform.config,
                      event_bus=platform.event_bus, engine=platform.engine)
    try:
        res = await platform.registry.get("process_start").execute({"command": "npm run dev", "wait_ms": 0}, ctx)
    finally:
        R.reset_for_tests()
    assert not res.ok  # the stand-in started nothing
    assert seen["argv"][:2] == ["room-line", "npm run dev"]
    assert seen["env"] == RB.HOST_ENV


async def test_a_page_picture_never_starts_in_a_room_with_no_door(monkeypatch):
    from iron_jarvis.harness import evidence_tools as ET

    def never(*_a, **_k):
        raise AssertionError("nothing starts for a picture in bubblewrap's room")

    monkeypatch.setattr(ET, "_room_for", never)
    got = await ET._sealed_shot(  # noqa: SLF001
        SimpleNamespace(), "t1", {"kind": "bwrap", "image": "", "deps": []},
        {"address": "http://localhost:5173", "start": "npm run dev"}, "/srv/wt", False)
    assert got == ET.BWRAP_NO_DOOR_WORDS


# --------------------------------------------------------------------------- #
# the real app, on any PC: bubblewrap's answer and its one command stood in
# --------------------------------------------------------------------------- #


def _local(h: int, m: int = 0) -> datetime:
    return datetime(2026, 10, 26, h, m).astimezone()


def _told(call: dict) -> str:
    """Everything one model call was given: its system text and its messages."""
    return "\n".join([str(call.get("system") or ""),
                      *(str(getattr(m, "content", m)) for m in call.get("messages") or [])])


@pytest.fixture
def bwrap_app(rooms, tmp_path, monkeypatch):
    """The REAL app where bubblewrap makes the room (``rooms``: its answer is
    ready, Docker's is not), with the room's own start; only its one command
    is stood in for: ``BwrapRoom.run`` runs the command ON THIS PC in the
    session's copy (nothing real is sealed), so the night's, the session's
    and the turn's own code is what runs. Yields ``(app, commands run)``."""
    import sys
    import time as _time

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.harness import night as N
    from iron_jarvis.harness import sealed_session as SS
    from iron_jarvis.sandbox.base import SandboxResult
    from tests.test_build_git_v1375 import no_real_gh

    no_real_gh(monkeypatch)
    ran: list[str] = []

    def run(self, command, *, cwd, timeout, on_spawn=None, cancelled=None):
        self.start()
        ran.append(str(command))
        env = {**os.environ, "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ.get("PATH", "")}
        extra = {k: v for k, v in (("on_spawn", on_spawn), ("cancelled", cancelled)) if v is not None}
        began = _time.monotonic()
        r = procs.run(str(command), shell=True, cwd=str(cwd), timeout=timeout or 120.0, env=env, **extra)
        return SandboxResult(stdout=procs.text(r.stdout), stderr=procs.text(r.stderr),
                             returncode=r.returncode if r.returncode is not None else -1,
                             timed_out=bool(r.timed_out), duration_s=_time.monotonic() - began)

    monkeypatch.setattr(RB.BwrapRoom, "run", run)
    monkeypatch.setattr(N, "CLOCK", lambda: _local(23, 30))
    app = create_app(str(tmp_path / "home"))
    SS.reset_for_tests()
    try:
        yield app, ran
    finally:
        SS.reset_for_tests()
        R.reset_for_tests()


async def _night_ends(app, task_id: str) -> dict:
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.harness import night as N

    end = asyncio.get_running_loop().time() + 120
    while True:
        await night_routes.settle_running(app.state.d)
        done = N.get_task(app.state.platform.engine, task_id)
        if done["state"] in N.ENDED:
            return done
        assert asyncio.get_running_loop().time() < end, done
        await asyncio.sleep(0.1)


def _main_venv_with_an_editable_install(repo: Path) -> None:
    """The main folder's ``.venv`` as ``harness/main_env.find`` reads it (its
    python and its site-packages; nothing runs it), with an editable install
    of a folder this branch does not have (``generated``, ignored): on the
    PC, a pass would be NOT TRUSTED."""
    venv = repo / ".venv"
    py = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    py.parent.mkdir(parents=True)
    py.write_bytes(b"")
    sp = venv / ("Lib/site-packages" if os.name == "nt" else "lib/python3.12/site-packages")
    sp.mkdir(parents=True)
    (repo / "generated").mkdir()
    (sp / "_editable_impl_gen.pth").write_text(str(repo / "generated") + "\n", encoding="utf-8")


async def test_a_night_task_in_bubblewraps_room_tells_its_model_and_its_record_what_that_room_is(
        tmp_path, bwrap_app):
    """Review of 29-c: a night task sealed by bubblewrap, through the real
    night pass. Its model is told THIS room (``_seal_or_say`` returns the
    room's kind; ``start_task`` passes ``sealed_model_note(kind)``: the
    ``.venv``'s own programs, not ``uv``), its commands go through the room,
    and its record says it borrowed the main folder's environment and that
    the main folder's own code was not in the room — never NOT TRUSTED, so
    it ends Done (``settle_running``'s ``borrowed_in_room``)."""
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.daemon.routes.night import MAIN_CODE_NOT_IN_ROOM, SEALED_MODEL_NOTE, SEALED_MODEL_NOTE_BWRAP
    from iron_jarvis.harness import night as N
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_build_git_v1375 import git, make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, asgi_get, setup_of, wire

    app, ran = bwrap_app
    repo = make_repo(tmp_path / "proj")
    (repo / ".gitignore").write_bytes(b".venv/\ngenerated/\n__pycache__/\n")
    (repo / "test_ok.py").write_bytes(b"import unittest\n\n\nclass T(unittest.TestCase):\n"
                                      b"    def test_ok(self):\n        self.assertTrue(True)\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "tests", cwd=repo)
    _main_venv_with_an_editable_install(repo)
    script = wire(app, Script([
        [ToolCall(id="w1", name="Write", arguments={"file_path": "note.txt", "content": "x\n"})],
        [ToolCall(id="c1", name="Bash", arguments={"command": "python -m unittest -q test_ok"})],
        "Done: wrote note.txt and ran the tests.",
    ]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "BWRAP-STOOD-IN: a note"})
    assert status == 201, task
    status, listing = await asgi_get(app, "/build/night")
    assert status == 200 and listing["room"]["kind"] == "bwrap" and listing["room"]["asks"] == []
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]], out
    done = await _night_ends(app, task["id"])
    told = _told(script.calls[0])
    assert SEALED_MODEL_NOTE_BWRAP in told and SEALED_MODEL_NOTE not in told
    assert "python -m unittest -q test_ok" in ran  # it went through the room
    setup = setup_of(app, done["thread_id"])
    assert setup.get(R.SETUP_KEY, {}).get("kind") == "bwrap"
    kinds = [(n["kind"], n["text"]) for n in done["notes"]]
    assert ("sealed", NR.SEALED_BWRAP) in kinds, kinds
    want = f"Its tests passed. They ran with your main folder's environment. {MAIN_CODE_NOT_IN_ROOM}"
    assert ("tests", want) in kinds, kinds
    assert any(k == "env" and str(repo / ".venv") in t for k, t in kinds), kinds
    assert not any("NOT TRUSTED" in t for _k, t in kinds), kinds
    assert done["state"] == N.DONE, (done["state"], kinds)
    assert (Path(setup["git"]["worktree"]) / "note.txt").exists() and not (repo / "note.txt").exists()


async def test_a_night_task_whose_folders_bubblewrap_cannot_hold_runs_as_before_and_says_why(
        tmp_path, bwrap_app, monkeypatch):
    """Review of 29-c: the night's choice reads the task's OTHER folders too
    once they are known (``_seal_or_say`` passes its copy, the repository and
    Iron Jarvis's own folder): with Iron Jarvis's own folder inside a system
    folder, the task runs as before, "Not sealed" and why — never failed
    with "Its sealed room could not be set up"."""
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.harness import night as N
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import Script, asgi, wire

    app, ran = bwrap_app
    home = str(app.state.platform.config.home)
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, home))
    repo = make_repo(tmp_path / "proj")
    wire(app, Script(["Done: nothing to do."]))
    status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "BWRAP-MISFIT: look"})
    assert status == 201, task
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [task["id"]], out
    done = await _night_ends(app, task["id"])
    kinds = [(n["kind"], n["text"]) for n in done["notes"]]
    said = [t for k, t in kinds if k == NR.KIND_NOT_SEALED]
    assert said and said[0].startswith("Not sealed: ") and f"is inside {home}, which a sealed room made by " \
        "bubblewrap shows whole to every command" in said[0], kinds
    assert done["state"] != N.FAILED and not any("could not be set up" in t for _k, t in kinds), kinds
    assert ran == []


async def test_a_sealed_sessions_model_is_told_it_works_in_bubblewraps_room(tmp_path, bwrap_app, monkeypatch):
    """Review of 29-c: a Chat › Code session the user sealed where bubblewrap
    makes the room — turned on through its own switch, set up with nothing
    downloaded — and its next turn's model is told THIS room
    (``start_build_turn`` passes ``sealed_session.model_note(thread, setup)``).
    A session whose copy that room cannot hold is refused in words at the
    switch (``check_on`` passes its copy), before anything is set up."""
    from iron_jarvis.harness import sealed_session as SS
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import CLAUDE, Script, asgi, asgi_get, open_turn, wire

    app, _ran = bwrap_app
    repo = make_repo(tmp_path / "proj")
    status, view = await asgi(app, "POST", "/build/sessions", {
        "folder": str(repo), "provider": CLAUDE[0], "model": CLAUDE[1], "branch": True})
    assert status == 201, view
    sid = view["id"]
    status, got = await asgi(app, "POST", f"/build/sessions/{sid}/sealed", {"on": True, "confirm": False})
    assert status == 200, got
    end = asyncio.get_running_loop().time() + 60
    while True:
        status, view = await asgi_get(app, f"/build/sessions/{sid}")
        if (view.get("sealed") or {}).get("state") == SS.READY:
            break
        assert asyncio.get_running_loop().time() < end, view.get("sealed")
        await asyncio.sleep(0.05)
    assert view["sealed"]["kind"] == "bwrap"
    script = wire(app, Script(["Done."]))
    status, _raw = await open_turn(app, sid, {"text": "BWRAP-SESSION: look around", "turn_id": "bw-s1"}, timeout=90)
    assert status == 200 and script.calls, _raw[-500:]
    told = _told(script.calls[0])
    assert SS.MODEL_NOTE_BWRAP in told and SS.MODEL_NOTE not in told
    # its copies beside the folder (``<folder>.ij-worktrees``) inside a system folder
    shop = make_repo(tmp_path / "shop")
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, str(tmp_path / "shop.ij-worktrees")))
    status, view = await asgi(app, "POST", "/build/sessions", {
        "folder": str(shop), "provider": CLAUDE[0], "model": CLAUDE[1], "branch": True})
    assert status == 201, view
    status, got = await asgi(app, "POST", f"/build/sessions/{view['id']}/sealed", {"on": True, "confirm": False})
    assert status == 409 and "Its copy of the folder is inside" in json.dumps(got), (status, got)
    status, view = await asgi_get(app, f"/build/sessions/{view['id']}")
    assert view.get("sealed") is None  # nothing was turned on or set up


async def test_a_session_bubblewraps_room_cannot_hold_is_carried_on_tonight_as_before(
        tmp_path, bwrap_app, monkeypatch):
    """Review of 29-c: the three doors that carry a Chat › Code session on
    tonight — the board's drop (``board_act.plan_from_card``), the night's
    start of it (``night._start_continued``) and the phone's Carry on
    (``phone_code._carry_facts``) — read the session's copy and repository
    too (``night_room.session_places``), and Iron Jarvis's own folder through
    the room's own answer. A session that room cannot hold is carried on as
    before ("Not sealed"), never refused with "Turn on Sealed room" — which
    its switch would refuse in turn."""
    from iron_jarvis.daemon.routes import board_act as BA
    from iron_jarvis.daemon.routes import build as build_routes
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.harness import night as N
    from iron_jarvis.harness import phone_code as PC
    from tests.test_build_git_v1375 import make_repo
    from tests.test_build_sessions_v1367 import CLAUDE, asgi

    app, _ran = bwrap_app
    engine = app.state.platform.engine
    seen: list[str] = []

    async def fake_turn(d, thread, *a, **kw):
        seen.append(thread)

    monkeypatch.setattr(build_routes, "start_build_turn", fake_turn)
    monkeypatch.setattr(night_routes, "pay_problem", lambda platform, provider, model: "")

    async def session(folder: Path) -> str:
        status, view = await asgi(app, "POST", "/build/sessions", {
            "folder": str(folder), "provider": CLAUDE[0], "model": CLAUDE[1], "branch": True})
        assert status == 201, view
        return view["id"]

    async def carried_on(sid: str) -> None:
        # the phone's Carry on, BEFORE the board puts the session on the list
        work = PC.Work(tasks=[{"id": f"phone-{sid}", "thread_id": sid}], report={"name": "shop"})
        why, _facts = await asyncio.to_thread(PC._carry_facts, app.state.platform,  # noqa: SLF001
                                              PC.Asking(channel="tg", sender_id="1"), work)
        assert why == "" and _facts["folder"], why  # never PC.CARRY_SEALED
        # the board's drop on Queued, then the night's start of it
        status, task = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": sid}})
        assert status == 201 and task.get("detail") != BA.CONTINUE_SEALED, (status, task)
        started = await night_routes.start_task(app.state.d, N.get_task(engine, task["id"]))
        notes = [n["text"] for n in N.get_task(engine, task["id"])["notes"]]
        assert started is True and seen[-1] == sid, notes
        assert not any(BA.CONTINUE_SEALED in t for t in notes), notes

    # its copies beside the folder (``<folder>.ij-worktrees``) inside a system folder
    shop = make_repo(tmp_path / "shop")
    sid = await session(shop)
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, str(tmp_path / "shop.ij-worktrees")))
    assert R.status().kind == "bwrap"  # the room works here: only this session's copy cannot be held
    await carried_on(sid)
    # Iron Jarvis's own folder inside a system folder: no room at all
    proj = make_repo(tmp_path / "proj")
    sid = await session(proj)
    monkeypatch.setattr(RB, "SYSTEM_DIRS", (*RB.SYSTEM_DIRS, str(app.state.platform.config.home)))
    assert R.status().ready is False
    await carried_on(sid)


# --------------------------------------------------------------------------- #
# on a Linux runner: a REAL room (tests/windows_only.py LINUX_ONLY)
# --------------------------------------------------------------------------- #


def _need_bwrap(monkeypatch) -> None:
    """bubblewrap looked for again for THIS test; skipped when it cannot
    make a room here, unless the release gate requires it."""
    F._isolate(monkeypatch)  # noqa: SLF001
    monkeypatch.setattr(RB, "NAMES", ("bwrap",))
    R.forget_status()
    st = R.bwrap_status(refresh=True)
    if not st.ready:
        if os.environ.get("IJ_ROOM_BWRAP_REQUIRED") == "1":
            pytest.fail(f"bubblewrap's room is required here and cannot start: {st.reason}")
        pytest.skip(f"no room bubblewrap can make here: {st.reason}")


def test_the_five_proofs_of_room_check_hold_in_a_room_bubblewrap_makes(monkeypatch):
    _need_bwrap(monkeypatch)
    try:
        out = R.self_check(bubblewrap=True)
    finally:
        R.reset_for_tests()
    print("room-check --bubblewrap:", out)
    assert out.get("engine") == "bubblewrap", out
    assert out["proofs"] == {
        "inside_file_visible": True, "outside_file_not_visible": True, "home_not_visible": True,
        "no_network": True, "stop_kills": True, "nothing_left": True,
    }, out
    assert out["ok"] is True
    # H-39: each program's own memory limit, read INSIDE a real room (the
    # suite never tries the PC's resource group: ``whole_room`` False here).
    assert out["limits"]["memory_kb"] == str(RB.MEMORY_KB), out
    release = os.uname().release
    major, minor = (int(x) for x in release.split(".")[:2])
    # Review of H-39: the room's own user namespace, read inside it.
    assert out["limits"]["own_namespace"] in (True, False), out
    if (major, minor) >= (5, 14) and out["limits"]["own_namespace"]:
        assert out["limits"]["programs"] == str(RB.PROGRAMS), (release, out)
    print("room's own user namespace:", out["limits"]["own_namespace"], "core:", release)
    assert out["limits"]["whole_room"] is False and "4 GB" in out["limits"]["words"]


async def test_a_night_task_runs_sealed_with_bubblewrap_and_no_docker(tmp_path, monkeypatch):
    from sqlmodel import select

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.daemon.routes.night import SEALED_MODEL_NOTE_BWRAP
    from iron_jarvis.harness import night as N
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_build_git_v1375 import make_repo, no_real_gh
    from tests.test_build_sessions_v1367 import Script, asgi, asgi_get, setup_of, wire

    no_real_gh(monkeypatch)
    F.no_engine(monkeypatch)  # no Docker and no Podman on this PC, as Iron Jarvis sees it
    _need_bwrap(monkeypatch)
    app = create_app(str(tmp_path / "home"))
    monkeypatch.setattr(N, "CLOCK", lambda: _local(23, 30))
    left = f"ij-left-behind-{os.getpid()}-{id(app)}"
    try:
        repo = make_repo(tmp_path / "proj")
        script = wire(app, Script([
            [ToolCall(id="c1", name="Bash", arguments={
                "command": "echo sealed > sealed.txt; cat /proc/net/dev > net.txt; ls -A \"$HOME\" | wc -l > home.txt; "
                           f"(sleep 300; : {left}) > /dev/null 2>&1 &",
            })],
            "Done: wrote sealed.txt.",
        ]))
        status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "BWRAP-ONE: write it"})
        assert status == 201, task
        status, listing = await asgi_get(app, "/build/night")
        assert status == 200 and listing["room"]["asks"] == [] and listing["room"]["kind"] == "bwrap"
        out = await night_routes.night_pass(app.state.d)
        assert out["started"] == [task["id"]]
        end = asyncio.get_running_loop().time() + 120
        while True:
            await night_routes.settle_running(app.state.d)
            done = N.get_task(app.state.platform.engine, task["id"])
            if done["state"] in N.ENDED:
                break
            assert asyncio.get_running_loop().time() < end, done
            await asyncio.sleep(0.1)
        kinds = [(n["kind"], n["text"]) for n in done["notes"]]
        assert ("sealed", NR.SEALED_BWRAP) in kinds, kinds
        assert SEALED_MODEL_NOTE_BWRAP in _told(script.calls[0])  # the model was told this room
        setup = setup_of(app, done["thread_id"])
        assert setup.get(R.SETUP_KEY, {}).get("kind") == "bwrap"
        worktree = Path(setup["git"]["worktree"])
        assert (worktree / "sealed.txt").read_text(encoding="utf-8").strip() == "sealed"
        assert not (repo / "sealed.txt").exists()
        assert RB.interfaces((worktree / "net.txt").read_text(encoding="utf-8")) == ["lo"]
        assert (worktree / "home.txt").read_text(encoding="utf-8").strip() == "0"
        with session_scope(app.state.platform.engine) as db:
            rows = list(db.exec(select(ToolInvocation.confinement).where(
                ToolInvocation.session_id == f"build:{done['thread_id']}").where(ToolInvocation.tool == "shell")))
        assert rows and set(rows) == {"room"}
        # a program the command left running in the background ended with it
        assert RB._gone(left), RB.host_processes_with(left)  # noqa: SLF001
    finally:
        R.reset_for_tests()


# --------------------------------------------------------------------------- #
# the package and the Linux release's own gate
# --------------------------------------------------------------------------- #

ROOT = Path(__file__).resolve().parents[1]


def _read(rel: str) -> str:
    # CI's Windows runners check out with CRLF: normalized here, at the reader.
    return (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


def test_the_package_recommends_bubblewrap_and_its_install_check_proves_it():
    import json

    assert "bubblewrap" in json.loads(_read("desktop/package.json"))["build"]["deb"]["recommends"]
    check = _read("scripts/linux_app_check.sh")
    deb = check[check.index("  deb)"):check.index("    ;;", check.index("  deb)"))]
    assert 'dpkg-deb -f "./$file" Recommends | grep -qw bubblewrap || {' in deb
    assert deb.index("apt-get install") < deb.index("dpkg-deb -f")
    # The INSTALLED package's own frozen service makes the room (review of
    # 29-c: a child-process change is proved on the frozen build): last, in
    # the .deb's own block, after the app's start was checked, and a failure
    # fails the check.
    room = 'bash "$(dirname "$0")/linux_room_check.sh" "/opt/Iron Jarvis/resources/daemon/ironjarvis" || exit 1\n'
    assert check.count(room) == 1
    block = check[check.rindex('if [ "$kind" = "deb" ]; then\n'):]
    assert room in block and block.index("--no-sandbox") < block.index(room)
    assert check.index('echo "FAIL: programs were left running') < check.index(room)
    assert block[block.index(room) + len(room):] == "fi\nexit 0\n"


def test_the_frozen_room_check_passes_only_on_every_proof():
    """``scripts/linux_room_check.sh`` (the installed package's check) runs
    ``room-check --bubblewrap`` and passes only when ok is true, the engine
    is bubblewrap and every proof ``room_bwrap.self_check`` makes is true;
    the user-namespace limit is lifted only after a failed check, and put
    back."""
    import re

    script = _read("scripts/linux_room_check.sh")
    assert 'timeout 300 "$prog" room-check --bubblewrap' in script
    want = re.search(r"WANT = \((.*?)\)\n", script, re.S)
    assert want and tuple(re.findall(r'"(\w+)"', want.group(1))) == RB.PROOFS
    assert 'got.get("ok") is True and got.get("engine") == "bubblewrap" and not missing' in script
    first = script.index('out="$(run)"')
    lift = script.index("sysctl -w kernel.apparmor_restrict_unprivileged_userns=0")
    assert first < script.index('if ! why="$(verdict "$out")"; then') < lift
    assert lift < script.index("sysctl -w kernel.apparmor_restrict_unprivileged_userns=1")
    assert "|| true" not in script


def test_the_linux_release_gate_runs_this_room_required_with_no_docker():
    flow = _read(".github/workflows/linux-release.yml")
    start = flow.index("      - name: The sealed room with bubblewrap, and no Docker\n")
    step = flow[start:flow.index("      - name: ", start + 10)]
    assert "if: matrix.shard == 1\n" in step
    assert 'IJ_ROOM_BWRAP_REQUIRED: "1"' in step and "DOCKER_HOST: tcp://127.0.0.1:9" in step
    assert "sudo apt-get install -y --no-install-recommends bubblewrap" in step
    assert 'uv run pytest -q --no-header -p no:cacheprovider -rA "$t"' in step and "t=tests/test_sealed_room_bwrap.py" in step
    # the limit is lifted only after the app's own probe said it could not make a room
    assert step.index("RB.probe()") < step.index("sysctl -w kernel.apparmor_restrict_unprivileged_userns=0")
    # ... and put back when the step ends, passed or failed (review of 29-c): the
    # rest of the shard's suite runs with the limit as a user's PC has it
    back = "trap 'sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=1 > /dev/null"
    assert step.count(back) == 1 and " EXIT\n" in step[step.index(back):]
    assert step.index(back) < step.index("sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0")
    assert "|| true" not in step and "continue-on-error" not in step
    # it runs before the suite (whose Docker is dead too), in the python job
    assert start < flow.index("      - name: Run this part of the suite on Linux\n")
    assert flow.rindex("\n  python:", 0, start) > flow.rindex("\n  plan:", 0, start)


def test_the_session_tab_says_the_no_door_words_of_the_daemon():
    from iron_jarvis.harness import sealed_session as SS

    assert f'"{SS.NO_DOOR_BWRAP}"' in _read("dashboard/lib/sessionRail.ts")


# --------------------------------------------------------------------------- #
# H-39 (29-c's gap): the room's limits — the Docker room's own numbers
# --------------------------------------------------------------------------- #


def test_every_bubblewrap_room_holds_each_program_to_the_docker_rooms_limits():
    """Inside every room of this kind (bubblewrap's on Linux, and the small
    Linux's on Windows, whose line is ``room_argv`` too) each program is held
    to the Docker room's 4 GB, and the room to its 512 programs where the
    Linux core counts a room's programs apart (5.14 or later), before the
    same wrapper as every room."""
    assert RB.MEMORY_KB == R.MEMORY_MB * 1024 == 4194304 and RB.PROGRAMS == R.PIDS_LIMIT == 512
    assert RB.ROOM_WRAPPER == RB.LIMITS_SCRIPT + R.WRAPPER
    assert RB.LIMITS_SCRIPT.startswith("ulimit -d 4194304 2>/dev/null; ")
    assert "*) ulimit -u 512 2>/dev/null || ulimit -p 512 2>/dev/null;; esac;; esac; " in RB.LIMITS_SCRIPT
    for old in ("[0-4].*", "5.[0-9].*", "5.1[0-3].*", f'"{RB.PC_UID_MAP}"', RB.UID_MAP):
        assert old in RB.LIMITS_SCRIPT.split("ulimit -u")[0], old
    argv = _line()
    assert argv[argv.index("-c") + 1] == RB.ROOM_WRAPPER  # every command
    from iron_jarvis.sandbox import room_wsl as RW

    line = RW.room_line("ij-room-x-t1", command="ls", cwd="/workspace", token="0123456789abcdef")
    assert line[line.index("-c") + 1] == RB.ROOM_WRAPPER  # the small Linux's room too
    # Docker's and Podman's room keep their own engine limits, unchanged.
    assert R.WRAPPER.startswith("echo $$")


#: A room's own user namespace as bubblewrap maps it (the user's own id to
#: itself), and the PC's whole one (every id to itself: no namespace of the
#: room's own, as under a setuid bubblewrap where the PC refuses one).
OWN_MAP = "      1000       1000          1\n"
PC_MAP = "         0          0 4294967295\n"


def _posix_sh() -> "str | None":
    if os.name != "nt":
        return "/bin/sh" if os.path.isfile("/bin/sh") else None
    from iron_jarvis.sandbox import git_bash

    found = git_bash.find()
    return found.path if found else None


@pytest.mark.parametrize("release,uid_map,limited", [
    ("6.8.0-51-generic", OWN_MAP, True), ("5.14.0-1", OWN_MAP, True), ("5.13.9", OWN_MAP, False),
    ("4.19.0", OWN_MAP, False), ("6.8.0-51-generic", PC_MAP, False), ("5.15.0", PC_MAP, False),
    ("6.8.0-51-generic", None, False), ("6.8.0-51-generic", "", False),
])
def test_the_program_limit_needs_the_rooms_own_user_namespace_on_a_core_of_5_14_or_later(
        tmp_path, release, uid_map, limited):
    """Review of H-39: from 5.14 the program limit counts per user namespace,
    so it is the ROOM's count only where bubblewrap gave the room its own.
    A setuid bubblewrap on a PC that refuses one (``--unshare-all`` tries,
    then goes on without) leaves the room in the PC's: there the count is
    every program the user runs, and the PC's own limit stays. The memory
    limit holds everywhere. ``ulimit`` and ``uname`` are the shell's own
    stand-ins here, so the decision runs under any POSIX shell."""
    import subprocess

    sh = _posix_sh()
    if sh is None:
        pytest.skip("no POSIX shell on this PC")
    assert RB.UID_MAP in RB.LIMITS_SCRIPT and RB.PC_UID_MAP == "0 0 4294967295"
    fake = tmp_path / "uid_map"
    if uid_map is not None:
        fake.write_text(uid_map, encoding="utf-8", newline="\n")
    script = RB.LIMITS_SCRIPT.replace(RB.UID_MAP, fake.as_posix())
    stand_ins = f'ulimit() {{ echo "ulimit $*"; }}; uname() {{ echo "{release}"; }}; '
    got = subprocess.run([sh, "-c", stand_ins + script + "echo end"], capture_output=True, text=True,
                         timeout=30).stdout.splitlines()
    assert got[0] == f"ulimit -d {RB.MEMORY_KB}" and got[-1] == "end", got
    assert (f"ulimit -u {RB.PROGRAMS}" in got) is limited, (release, uid_map, got)


@pytest.mark.skipif(not os.path.isfile("/bin/sh") or os.name == "nt", reason="read by a Linux shell")
@pytest.mark.parametrize("release,programs", [("6.8.0-51-generic", "512"), ("5.15.0", "512"),
                                              ("5.14.0-1", "512"), ("5.13.9", "same"), ("5.4.0-200", "same"),
                                              ("4.19.0", "same")])
@pytest.mark.parametrize("uid_map", [OWN_MAP, PC_MAP])
def test_the_limits_read_back_in_a_shell_as_the_linux_core_allows(tmp_path, release, programs, uid_map):
    """The limits script under a real shell, with ``uname`` answering each
    Linux core and the room's user namespace its own or the PC's: 4 GB a
    program always, 512 programs only from 5.14 on AND in a namespace of the
    room's own (an older core, or the PC's namespace, counts the user's
    whole PC; the PC's own limit stays)."""
    import subprocess

    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "uname").write_text(f"#!/bin/sh\necho {release}\n", encoding="utf-8")
    os.chmod(fake / "uname", 0o755)
    (tmp_path / "uid_map").write_text(uid_map, encoding="utf-8")
    if uid_map == PC_MAP:
        programs = "same"
    env = {"PATH": f"{fake}:/usr/bin:/bin"}
    before = subprocess.run(["/bin/sh", "-c", "ulimit -u 2>/dev/null || ulimit -p"], capture_output=True, text=True,
                            env=env, timeout=30).stdout.strip()
    script = RB.LIMITS_SCRIPT.replace(RB.UID_MAP, str(tmp_path / "uid_map"))
    got = subprocess.run(["/bin/sh", "-c", script + RB.LIMITS_READ], capture_output=True,
                         text=True, env=env, timeout=30).stdout.split()
    assert got[0] == str(RB.MEMORY_KB), got
    assert got[1] == (before if programs == "same" else programs), (release, before, got)


class _ScopeRun:
    def __init__(self, out: str = "", rc: int = 0, timed_out: bool = False) -> None:
        self.calls: list[tuple[list[str], dict]] = []
        self.answer = _done(out, rc=rc, timed_out=timed_out)

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), dict(kw)))
        return self.answer


def _scope_world(monkeypatch, run: "_ScopeRun", *, program: str = "/usr/bin/systemd-run") -> None:
    monkeypatch.setattr(RB, "on_linux", lambda: True)
    monkeypatch.setattr(RB, "as_admin", lambda: False)
    monkeypatch.setattr(RB, "scope_program", lambda: program)
    monkeypatch.setattr(RB, "_SCOPE", {"at": None, "prefix": None})
    monkeypatch.setattr(RB.procs, "run", run)


HELD = "\n".join(RB.SCOPE_WANT) + "\n"


def test_the_whole_room_goes_in_a_resource_group_only_where_its_limits_read_back(monkeypatch):
    """Where systemd's manager of the user's own programs can make a
    resource group that HOLDS the Docker room's limits (each read back in a
    throwaway group), every room's line starts in one: 4 GB, two processors
    and 512 programs for the command and all it starts. Anywhere else the
    line is bubblewrap's own, and each program keeps its own limits."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("IJ_SOME_OTHER_SETTING", "never-passed-along")
    run = _ScopeRun(HELD)
    _scope_world(monkeypatch, run)
    prefix = RB.limits_prefix()
    assert prefix == ["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect", "-p", "MemoryMax=4096M",
                      "-p", "CPUQuota=200%", "-p", "TasksMax=512", "--"]
    (argv, kw), = run.calls
    assert argv[:len(prefix)] == prefix and argv[-1] == RB.SCOPE_CHECK_SCRIPT
    assert kw["env"] == {"PATH": RB.HOST_ENV["PATH"], "XDG_RUNTIME_DIR": "/run/user/1000"}
    assert kw["timeout"] == RB.SCOPE_TIMEOUT_S
    assert RB.SCOPE_WANT == ("4294967296", "512", "200000 100000")
    assert RB.limits_prefix() == prefix and len(run.calls) == 1  # remembered
    assert "2 processors and 512 programs" in RB.limits_words()
    # Each way it does not hold: no group, and the words say what still holds.
    for out, rc, slow in (("max\nmax\nmax 100000\n", 0, False), (HELD, 1, False), ("", 0, True),
                          ("4294967296\n512\n", 0, False), ("4294967296\nmax\n200000 100000\n", 0, False)):
        RB.forget_limits()
        run.answer = _done(out, rc=rc, timed_out=slow)
        assert RB.limits_prefix() == [], (out, rc, slow)
    assert "4 GB of memory" in RB.limits_words() and "not limited" in RB.limits_words()
    # No systemd-run at a system place: nothing is started to ask.
    _scope_world(monkeypatch, run, program="")
    n = len(run.calls)
    assert RB.limits_prefix() == [] and len(run.calls) == n
    # Off Linux, or for the administrator, never tried.
    _scope_world(monkeypatch, run)
    monkeypatch.setattr(RB, "on_linux", lambda: False)
    assert RB.limits_prefix() == [] and len(run.calls) == n
    monkeypatch.setattr(RB, "on_linux", lambda: True)
    monkeypatch.setattr(RB, "as_admin", lambda: True)
    assert RB.limits_prefix() == [] and len(run.calls) == n


def test_each_command_and_background_program_starts_in_the_rooms_group(monkeypatch, tmp_path):
    """A room's command and its background program both start with the
    group's words when it holds (``env -i`` then drops the group's two
    variables before bubblewrap), and with bubblewrap's own words when not."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    run = _ScopeRun(HELD)
    _scope_world(monkeypatch, run)
    monkeypatch.setattr(RB, "room_argv", lambda *a, **k: ["/usr/bin/env", "-i", "PATH=/usr/bin", "/usr/bin/bwrap",
                                                          "--", "/bin/sh", "-c", RB.ROOM_WRAPPER, "ij",
                                                          k["token"], k["command"]])
    room = RB.BwrapRoom("t1", home=tmp_path / "home", worktree=str(tmp_path / "wt"), branch="ij/t1")
    room.started = True
    room.run("pytest -q", cwd=tmp_path / "wt", timeout=30)
    argv, kw = run.calls[-1]
    prefix = RB.scope_argv("/usr/bin/systemd-run")
    assert argv[:len(prefix)] == prefix and argv[len(prefix):len(prefix) + 2] == ["/usr/bin/env", "-i"]
    assert argv[-1] == "pytest -q" and kw["env"]["XDG_RUNTIME_DIR"] == "/run/user/1000"
    line = room.program_argv("python -m http.server", cwd=tmp_path / "wt", token="t0k")
    assert line[:len(prefix)] == prefix and room.program_env()["XDG_RUNTIME_DIR"] == "/run/user/1000"
    # Where it does not hold: bubblewrap's own line and the room's own PATH only.
    RB.forget_limits()
    run.answer = _done("max\nmax\nmax 100000\n")
    room.run("pytest -q", cwd=tmp_path / "wt", timeout=30)
    argv, kw = run.calls[-1]
    assert argv[:2] == ["/usr/bin/env", "-i"] and kw["env"] == RB.HOST_ENV
    assert room.program_argv("x", cwd=tmp_path / "wt", token="t0k")[:2] == ["/usr/bin/env", "-i"]
