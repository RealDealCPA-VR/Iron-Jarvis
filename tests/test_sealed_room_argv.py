"""29-a (R3.9): the sealed room's command lines, read as data (PURE).

The ONE line that starts a room (``sandbox/room.room_argv``) never holds the
home folder, the engine's socket or a privilege flag; its network is none;
the only folders of the PC in it are the session's own copy and the history
copy; each dependency volume is read-only; and nothing of the PC's
environment is passed in. The setup step's line (``prepare_argv``) is the ONE
run with the network (D-29.2), on a read-only copy of the base commit.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from iron_jarvis.sandbox import room as R

PRIVILEGE_FLAGS = ("--privileged", "--cap-add", "--pid", "--ipc", "--userns", "--uts", "--device",
                   "--volumes-from", "-v", "--volume", "--security-opt=seccomp=unconfined", "--net",
                   "--add-host", "--group-add")


def _room(tmp_path: Path, deps=(("ij-room-abc123-dep-1", ".venv"), ("ij-room-abc123-dep-2", "node_modules"))):
    ws = tmp_path / "proj-worktrees" / "fix-login"
    git = tmp_path / "home" / "rooms" / "ij-room-abc123-t1" / "git"
    return R.room_argv("docker", name="ij-room-abc123-t1", image="python:3.12-slim", workspace=str(ws),
                       git_dir=str(git), git_link=str(ws / ".git"), deps=list(deps), label="abc123",
                       user="1000:1000"), ws, git


def _mounts(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"]


def test_the_network_is_none_and_every_capability_is_dropped(tmp_path):
    argv, _ws, _git = _room(tmp_path)
    assert argv[argv.index("--network") + 1] == "none"
    assert argv.count("--network") == 1
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
    assert argv[argv.index("--pids-limit") + 1] == str(R.PIDS_LIMIT)
    for flag in PRIVILEGE_FLAGS:
        assert flag not in argv, flag
    assert not any(a.startswith("--privileged") or a.startswith("--cap-add") or a.startswith("--network=")
                   for a in argv)


def test_the_only_pc_folders_are_its_own_copy_and_the_history_copy(tmp_path):
    argv, ws, git = _room(tmp_path)
    binds = [m for m in _mounts(argv) if m.startswith("type=bind")]
    assert binds == [
        f"type=bind,src={ws},dst=/workspace",
        # review (29-a): the copy's .git LINK, read-only over its own place, so
        # the room cannot point the PC's git at a history of its making
        f"type=bind,src={ws / '.git'},dst=/workspace/.git,readonly",
        f"type=bind,src={git},dst=/room/git",
    ]
    home = str(Path.home())
    for m in _mounts(argv):
        src = m.split("src=", 1)[1].split(",dst=", 1)[0]
        assert os.path.normcase(src) != os.path.normcase(home)
        assert not os.path.normcase(home).startswith(os.path.normcase(src.rstrip("\\/")) + os.sep)
        if src.rstrip("\\/").endswith(".git"):
            # never the real history: only the copy's own link file, read-only
            assert m == f"type=bind,src={ws / '.git'},dst=/workspace/.git,readonly"


def test_a_room_cannot_be_started_without_its_read_only_git_link(tmp_path):
    with pytest.raises(R.RoomRefused):
        R.room_argv("docker", name="ij-room-x-t", image="alpine:3.20", workspace=str(tmp_path / "a"),
                    git_dir=str(tmp_path / "g"), git_link="", deps=[], label="x")


def test_the_engine_socket_is_never_in_the_room(tmp_path):
    argv, _ws, _git = _room(tmp_path)
    line = " ".join(argv).lower()
    for sock in R.ENGINE_SOCKETS:
        assert sock.lower() not in line, sock
    assert "/var/run" not in line


def test_every_dependency_volume_is_read_only(tmp_path):
    argv, _ws, _git = _room(tmp_path)
    volumes = [m for m in _mounts(argv) if m.startswith("type=volume")]
    assert volumes == [
        "type=volume,src=ij-room-abc123-dep-1,dst=/workspace/.venv,readonly",
        "type=volume,src=ij-room-abc123-dep-2,dst=/workspace/node_modules,readonly",
    ]


def test_nothing_of_the_pcs_environment_goes_in(tmp_path):
    argv, _ws, _git = _room(tmp_path)
    envs = [argv[i + 1] for i, a in enumerate(argv) if a in ("-e", "--env")]
    assert envs == ["HOME=/room/home", "GIT_DIR=/room/git", "GIT_WORK_TREE=/workspace"]
    assert "--env-file" not in argv
    assert not any(a.startswith("--env") for a in argv)


def test_the_setup_step_has_the_network_on_a_read_only_copy_of_the_base(tmp_path):
    src = tmp_path / "prep"
    argv = R.prepare_argv("docker", name="ij-room-abc123-prep-1", image="node:20-slim", src_dir=str(src),
                          deps=[("ij-room-abc123-dep-2", "node_modules")], command="npm ci", label="abc123")
    assert "--network" not in argv  # D-29.2: the ONE step with the internet
    assert "--rm" in argv and "--privileged" not in argv
    binds = [m for m in _mounts(argv) if m.startswith("type=bind")]
    assert binds == [f"type=bind,src={src},dst=/room/src,readonly"]
    assert "type=volume,src=ij-room-abc123-dep-2,dst=/workspace/node_modules" in _mounts(argv)
    line = " ".join(argv).lower()
    assert not any(sock.lower() in line for sock in R.ENGINE_SOCKETS)
    assert argv[-1] == "npm ci" and argv[-2] == "ij"


@pytest.mark.parametrize("bad", ["../x", "/abs", ".git", "a/../b", "x y", ".", "a/.git/hooks"])
def test_a_package_folder_must_be_a_plain_folder_inside_the_project(bad):
    with pytest.raises(R.RoomRefused):
        R.check_dep_paths([bad])


def test_good_package_folders_pass():
    assert R.check_dep_paths([".venv", "node_modules", "web/node_modules"]) == [".venv", "node_modules",
                                                                                 "web/node_modules"]


@pytest.mark.parametrize("bad", ["", "a b", "--privileged", "x;rm", "a/../b"])
def test_an_image_name_is_checked(bad):
    with pytest.raises(R.RoomRefused):
        R.check_image(bad)


def test_a_path_with_a_comma_cannot_be_smuggled_into_a_mount(tmp_path):
    with pytest.raises(R.RoomRefused):
        R.room_argv("docker", name="ij-room-x-t", image="alpine:3.20", workspace=str(tmp_path / "a,dst=/etc"),
                    git_dir=str(tmp_path / "g"), git_link=str(tmp_path / "a" / ".git"), deps=[], label="x")


def test_the_home_folder_or_a_folder_above_it_is_never_a_room(tmp_path):
    home = tmp_path / "Users" / "me"
    home.mkdir(parents=True)
    with pytest.raises(R.RoomRefused):
        R.check_workspace(home, home)
    with pytest.raises(R.RoomRefused):
        R.check_workspace(tmp_path / "Users", home)
    assert R.check_workspace(home / "Projects" / "app-worktrees" / "x", home)


def test_rooms_are_named_by_this_home_so_two_apps_never_touch_each_others(tmp_path):
    a = R.room_name(tmp_path / "one", "t1")
    b = R.room_name(tmp_path / "two", "t1")
    assert a != b and a.startswith(R.ROOM_PREFIX) and b.startswith(R.ROOM_PREFIX)
    odd = R.room_name(tmp_path / "one", "../../x y")
    assert "/" not in odd and " " not in odd and "\\" not in odd


def test_where_an_image_comes_from_is_named():
    assert R.image_source("python:3.12-slim") == "Docker Hub"
    assert R.image_source("library/python:3.12") == "Docker Hub"
    assert R.image_source("ghcr.io/acme/tools:1") == "ghcr.io"
