"""29-a (R3.9): host git in a SEALED session's folder runs with hooks off.

A hook file the room wrote must never run on the PC at the night's commit.
Real git: a repository whose ``core.hooksPath`` is ``.husky`` (husky's own
setting), and a ``.husky/pre-commit`` planted in the session's copy — the
way a model's command inside the room would write it. With ``hooks_off``
(a sealed session) the commit is made and the hook does NOT run; without it
(the control: an ordinary night commit) the very same hook runs. End to end,
a sealed night task that plants the hook ends committed, the hook never ran,
and the morning row names ``.husky/pre-commit`` among the files that run by
themselves.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from iron_jarvis.harness import branches as B
from iron_jarvis.harness import night as N
from iron_jarvis.sandbox import room as R
from tests import _sealed_room_fake as F


def _git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout


def _hook(marker: Path) -> str:
    # A POSIX sh hook (Git for Windows runs hooks in its own sh).
    target = str(marker).replace("\\", "/")
    return f"#!/bin/sh\necho ran > '{target}'\nexit 0\n"


def _session_copy(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    repo = tmp_path / "proj"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "dev@example.com", cwd=repo)
    _git("config", "user.name", "Dev", cwd=repo)
    _git("config", "core.hooksPath", ".husky", cwd=repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", "first", cwd=repo)
    wt = tmp_path / "proj-worktrees" / "t"
    _git("worktree", "add", "-q", "-b", "ij/t", str(wt), cwd=repo)
    facts = {"repo": str(repo), "worktree": str(wt), "branch": "ij/t", "base": "main", "checkout": str(repo)}
    return repo, wt, facts


@pytest.mark.parametrize("hooks_off", [True, False], ids=["sealed", "not-sealed-control"])
def test_a_planted_husky_hook_does_not_run_at_a_sealed_sessions_commit(tmp_path, hooks_off):
    _repo, wt, facts = _session_copy(tmp_path)
    marker = tmp_path / "outside-marker.txt"
    (wt / ".husky").mkdir()
    hook = wt / ".husky" / "pre-commit"
    hook.write_text(_hook(marker), encoding="utf-8", newline="\n")
    hook.chmod(0o755)
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    done = B.commit(facts, "night work", hooks_off=hooks_off)
    assert done["committed"] is True
    assert _git("log", "-1", "--format=%s", cwd=wt).strip() == "night work"
    if hooks_off:
        assert not marker.exists(), "a hook the room wrote ran on the PC"
    else:
        assert marker.exists(), "the control: without hooks off the planted hook runs"


def _set_link(wt: Path, text: str) -> None:
    # Git for Windows marks a copy's .git file hidden, and Windows refuses to
    # open a hidden file for writing: replaced, not written over.
    link = wt / ".git"
    if link.is_file():
        link.unlink()
    link.write_bytes(text.encode("utf-8"))


def _forge_link(wt: Path, marker: Path) -> None:
    """What a command in the room could do to a copy whose ``.git`` link were
    writable: build a history of its own inside the copy, with a config whose
    ``core.fsmonitor`` is a command, and point ``.git`` at it."""
    fake = wt / ".cache" / "g"
    subprocess.run(["git", "init", "-q", "--bare", str(fake)], check=True, capture_output=True)
    target = str(marker).replace("\\", "/")
    (wt / ".cache" / "fsm.sh").write_text(f"#!/bin/sh\necho ran > '{target}'\nexit 1\n", encoding="utf-8",
                                         newline="\n")
    subprocess.run(["git", "--git-dir", str(fake), "config", "core.bare", "false"], check=True, capture_output=True)
    # on the session's own branch, so nothing but the link gives it away
    subprocess.run(["git", "--git-dir", str(fake), "symbolic-ref", "HEAD", "refs/heads/ij/t"], check=True,
                   capture_output=True)
    subprocess.run(["git", "--git-dir", str(fake), "config", "core.fsmonitor", "sh .cache/fsm.sh"], check=True,
                   capture_output=True)
    _set_link(wt, "gitdir: .cache/g\n")


@pytest.mark.parametrize("hooks_off", [True, False], ids=["sealed", "not-sealed-control"])
def test_a_forged_git_link_never_runs_a_command_at_a_sealed_sessions_commit(tmp_path, hooks_off):
    """Review (29-a, blocking): the copy's ``.git`` link rewritten to a
    history built inside the copy, whose config names a file system monitor
    command. A sealed session's commit refuses in words before any git runs;
    the control (an ordinary commit) shows the command really would run."""
    _repo, wt, facts = _session_copy(tmp_path)
    marker = tmp_path / "fsmonitor-ran.txt"
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    _forge_link(wt, marker)
    assert R.git_link_problem(wt) == R.LINK_CHANGED
    if hooks_off:
        with pytest.raises(B.GitRefused) as refused:
            B.commit(facts, "night work", hooks_off=True)
        assert "committed nothing" in str(refused.value) and ".git file" in str(refused.value)
        assert not marker.exists(), "a command named by a forged .git link ran on the PC"
    else:
        try:
            B.commit(facts, "night work", hooks_off=False)
        except B.GitRefused:
            pass
        assert marker.exists(), "the control: git runs the forged link's file system monitor"


def test_gits_own_link_passes_and_every_forgery_fails(tmp_path):
    _repo, wt, _facts = _session_copy(tmp_path)
    assert R.git_link_problem(wt) == ""
    own = (wt / ".git").read_text(encoding="utf-8")
    # another copy's history: its gitdir file names that copy, not this one
    other = tmp_path / "proj-worktrees" / "u"
    _git("worktree", "add", "-q", "-b", "ij/u", str(other), cwd=tmp_path / "proj")
    _set_link(wt, (other / ".git").read_text(encoding="utf-8"))
    assert R.git_link_problem(wt) == R.LINK_CHANGED
    # a link to the main history itself (not in a worktrees folder)
    _set_link(wt, f"gitdir: {tmp_path / 'proj' / '.git'}\n")
    assert R.git_link_problem(wt) == R.LINK_CHANGED
    # a folder in place of the file
    (wt / ".git").unlink()
    (wt / ".git").mkdir()
    assert R.git_link_problem(wt) == R.LINK_CHANGED
    (wt / ".git").rmdir()
    assert R.git_link_problem(wt) == R.LINK_CHANGED  # gone
    _set_link(wt, own)
    assert R.git_link_problem(wt) == ""


def test_the_night_rows_self_running_list_names_a_forged_link_and_runs_no_git(tmp_path):
    from iron_jarvis.harness import night_room as NR

    _repo, wt, _facts = _session_copy(tmp_path)
    base = _git("rev-parse", "HEAD", cwd=wt).strip()
    marker = tmp_path / "fsmonitor-ran.txt"
    _forge_link(wt, marker)
    assert NR.self_running(str(wt), base) == [".git"]
    assert not marker.exists()


def test_the_empty_hooks_folder_stays_empty_and_is_never_reused_once_written_to(tmp_path):
    first = R.no_hooks_dir()
    assert Path(first).is_dir() and not any(Path(first).iterdir())
    (Path(first) / "pre-commit").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    second = R.no_hooks_dir()
    assert second != first and not any(Path(second).iterdir())
    assert (Path(first) / "pre-commit").exists()  # never deleted


def _local(h: int, m: int = 0) -> datetime:
    return datetime(2026, 10, 26, h, m).astimezone()


async def test_a_sealed_night_task_that_plants_a_hook_is_committed_and_the_hook_never_runs(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.providers.adapters.base import ToolCall
    from tests.test_build_git_v1375 import no_real_gh
    from tests.test_build_sessions_v1367 import Script, asgi, setup_of, wire

    no_real_gh(monkeypatch)
    F.install(tmp_path, monkeypatch)
    try:
        repo, _wt, _facts = _session_copy(tmp_path)
        marker = tmp_path / "outside-marker.txt"
        app = create_app(str(tmp_path / "home"))
        monkeypatch.setattr(N, "CLOCK", lambda: _local(23, 30))
        target = str(marker).replace("\\", "/")
        plant = (
            "import os; os.makedirs('.husky', exist_ok=True); "
            f"open('.husky/pre-commit','w', newline='').write('#!/bin/sh' + chr(10) + 'echo ran > {target}' + chr(10)); "
            "open('app.py','w').write('x = 3' + chr(10))"
        )
        wire(app, Script([
            [ToolCall(id="h1", name="Bash", arguments={"command": f'"{sys.executable}" -c "{plant}"'})],
            "Done.",
        ]))
        status, task = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "HOOK-TASK"})
        assert status == 201, task
        status, _v = await asgi(app, "POST", "/build/night/room", {
            "folder": str(repo), "answer": "yes", "image": "alpine:3.20", "prepare": "", "dep_paths": [],
        })
        assert status == 200
        out = await night_routes.night_pass(app.state.d)
        assert out["started"] == [task["id"]]
        end = asyncio.get_running_loop().time() + 120
        done = task
        while asyncio.get_running_loop().time() < end:
            await night_routes.settle_running(app.state.d)
            done = N.get_task(app.state.platform.engine, task["id"])
            if done["state"] in N.ENDED:
                break
            await asyncio.sleep(0.1)
        assert done["state"] in N.ENDED, done
        wt = Path(setup_of(app, done["thread_id"])["git"]["worktree"])
        assert (wt / ".husky" / "pre-commit").exists()
        assert done.get("commit_sha"), done  # Iron Jarvis committed the night's work
        assert not marker.exists(), "the planted hook ran on the PC at the night's commit"
        runs = [n["text"] for n in done["notes"] if n["kind"] == "runs_itself"]
        assert runs and ".husky/pre-commit" in runs[0]
    finally:
        R.reset_for_tests()
