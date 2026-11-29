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
        assert R.sealed_copy(wt), "the room's start marks its copy: every later git of it is guarded"
        assert done.get("commit_sha"), done  # Iron Jarvis committed the night's work
        assert not marker.exists(), "the planted hook ran on the PC at the night's commit"
        runs = [n["text"] for n in done["notes"] if n["kind"] == "runs_itself"]
        assert runs and ".husky/pre-commit" in runs[0]
    finally:
        R.reset_for_tests()


# --------------------------------------------------------------------------- #
# review of 29-a (blocking): a repository the room made INSIDE the copy
# --------------------------------------------------------------------------- #


def _sh(marker: Path, word: str) -> str:
    target = str(marker).replace("\\", "/")
    return f"sh -c 'echo {word} >> \"{target}\"; cat'"


def _plant_repo(where: Path, marker: Path) -> None:
    """What a command in the room can write anywhere under ``/workspace``: a
    repository whose own config names programs (a clean filter, a file system
    monitor), so any git that goes into it runs them."""
    where.mkdir(parents=True, exist_ok=True)
    _git("init", "-q", cwd=where)
    _git("config", "user.email", "room@example.com", cwd=where)
    _git("config", "user.name", "Room", cwd=where)
    (where / ".gitattributes").write_text("*.txt filter=x\n", encoding="utf-8", newline="\n")
    (where / "a.txt").write_text("a\n", encoding="utf-8", newline="\n")
    _git("-c", "filter.x.clean=cat", "add", "-A", cwd=where)
    _git("-c", "filter.x.clean=cat", "commit", "-q", "-m", "inner", cwd=where)
    _git("config", "filter.x.clean", _sh(marker, "filter"), cwd=where)
    _git("config", "core.fsmonitor", _sh(marker, "fsmonitor"), cwd=where)


def _stale(where: Path) -> None:
    """A new mtime only: the inner repository's index no longer trusts it."""
    import os
    import time

    later = time.time() + 120
    os.utime(where / "a.txt", (later, later))


def _with_a_submodule_entry(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A folder that already HAS a submodule entry ``N``: its copy holds an
    empty ``N`` folder, which the room can fill."""
    repo = tmp_path / "proj"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "dev@example.com", cwd=repo)
    _git("config", "user.name", "Dev", cwd=repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("update-index", "--add", "--cacheinfo", "160000,1111111111111111111111111111111111111111,N", cwd=repo)
    _git("commit", "-q", "-m", "first", cwd=repo)
    wt = tmp_path / "proj-worktrees" / "t"
    _git("worktree", "add", "-q", "-b", "ij/t", str(wt), cwd=repo)
    facts = {"repo": str(repo), "worktree": str(wt), "branch": "ij/t", "base": "main", "checkout": str(repo),
             "base_commit": _git("rev-parse", "HEAD", cwd=repo).strip()}
    return repo, wt, facts


@pytest.mark.parametrize("sealed", [True, False], ids=["sealed", "not-sealed-control"])
def test_a_repository_the_room_fills_into_a_submodule_folder_never_runs_on_the_pc(tmp_path, sealed):
    """Review (29-a, blocking), path (a): the folder has a submodule entry,
    the room fills its empty folder with a repository of its own. Every git
    of Iron Jarvis's in a sealed copy (the morning row's, the Build page's
    changes and status, a person's commit, the room's own history copy) runs
    nothing of it; the control shows the very same Build read runs its
    programs."""
    from iron_jarvis.harness import night_room as NR

    _repo, wt, facts = _with_a_submodule_entry(tmp_path)
    marker = tmp_path / "ran.txt"
    if sealed:
        R.mark_sealed(wt)
    assert R.sealed_copy(wt) is sealed
    _plant_repo(wt / "N", marker)
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    _stale(wt / "N")
    if sealed:
        runs = NR.self_running(str(wt), facts["base_commit"])
        assert "N/.git" in runs, runs
        B.branch_changes(facts)
        B.status(facts)
        room = R.Room("t", home=tmp_path / "home", worktree=str(wt), branch="ij/t", image="alpine:3.20", deps=[])
        room._clone()
        done = B.commit(facts, "a person's commit")  # no hooks_off: the mark guards it
        assert done["committed"] is True
        assert _git("ls-files", "-s", "N", cwd=wt).startswith("160000 1111111")  # the entry left as it was
        assert not marker.exists(), f"git went into the room's repository: {marker.read_text()}"
    else:
        B.branch_changes(facts)
        assert marker.exists(), "the control: the Build page's plain git runs the inner repository's programs"


@pytest.mark.parametrize("sealed", [True, False], ids=["sealed", "not-sealed-control"])
def test_a_repository_the_room_makes_is_never_committed_and_a_second_commit_runs_nothing(tmp_path, sealed):
    """Review (29-a, blocking), path (b): the night commit's ``add -A``
    recorded a new repository as a submodule entry (the screen let 160000
    through), and every later git went into it. Sealed: the night's commit
    leaves it out, the morning row names its ``.git``, and a second commit
    in the same copy runs nothing of it. The control shows what the old
    commit did."""
    from iron_jarvis.harness import night_commit as NC
    from iron_jarvis.harness import night_room as NR

    _repo, wt, facts = _session_copy(tmp_path)
    base = _git("rev-parse", "HEAD", cwd=wt).strip()
    marker = tmp_path / "ran.txt"
    if sealed:
        R.mark_sealed(wt)
    _plant_repo(wt / "lib" / "N", marker)
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    if sealed:
        done = B.commit(facts, "night work", screen=NC.screen, recheck=NC.check_commit, hooks_off=True)
        assert done["committed"] is True
        assert _git("ls-files", "-s", "lib/N", cwd=wt) == ""  # never an entry of the index
        assert done.get("left_out") == [{"path": "lib/N", "why": NC.REPOSITORY}]  # said, never silent
        assert NR.self_running(str(wt), base) == ["lib/N/.git"]
        _stale(wt / "lib" / "N")
        (wt / "app.py").write_text("x = 3\n", encoding="utf-8")
        B.commit(facts, "night work 2", screen=NC.screen, recheck=NC.check_commit, hooks_off=True)
        B.branch_changes(facts)
        assert not marker.exists(), f"git went into the room's repository: {marker.read_text()}"
    else:
        B.commit(facts, "night work", screen=NC.screen, recheck=NC.check_commit)
        assert _git("ls-files", "-s", "lib/N", cwd=wt).startswith("160000 ")
        _stale(wt / "lib" / "N")
        B.branch_changes(facts)
        assert marker.exists(), "the control: once in the index, the Build page's git runs its programs"


def test_a_new_crate_made_as_a_repository_is_named_as_left_out_never_dropped_silently(tmp_path):
    """Review (29-a, should): ``cargo new crates/foo`` in the room makes
    ``crates/foo/.git``. The night's commit leaves the folder out (git would
    go into it) and SAYS so: the folder is in ``left_out`` as a repository,
    while the workspace file that names it is committed. A repository in an
    ignored folder is not "left out" (git would never have taken it), and a
    commit that leaves out only a repository still says which one."""
    from iron_jarvis.harness import night_commit as NC

    _repo, wt, facts = _session_copy(tmp_path)
    (wt / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    _git("add", ".gitignore", cwd=wt)
    _git("commit", "-q", "-m", "ignore", cwd=wt)
    R.mark_sealed(wt)
    crate = wt / "crates" / "foo"
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "foo"\n', encoding="utf-8")
    (crate / "src" / "lib.rs").write_text("pub fn f() {}\n", encoding="utf-8")
    _git("init", "-q", cwd=crate)
    (wt / "node_modules" / "x").mkdir(parents=True)
    _git("init", "-q", cwd=wt / "node_modules" / "x")
    (wt / "Cargo.toml").write_text('[workspace]\nmembers = ["crates/foo"]\n', encoding="utf-8")
    done = B.commit(facts, "night work", screen=NC.screen, recheck=NC.check_commit, hooks_off=True)
    assert done["committed"] is True
    files = _git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD", cwd=wt).split()
    assert files == ["Cargo.toml"]
    assert done.get("left_out") == [{"path": "crates/foo", "why": NC.REPOSITORY}]
    words = NC.left_out_words(done["left_out"])
    assert "crates/foo (a git repository made inside the folder)" in words
    # only the repository is new: nothing to commit, and the refusal names it
    (wt / "crates" / "bar").mkdir()
    _git("init", "-q", cwd=wt / "crates" / "bar")
    (wt / "crates" / "bar" / "x.txt").write_text("x\n", encoding="utf-8")
    with pytest.raises(B.GitRefused) as got:
        B.commit(facts, "night work 2", screen=NC.screen, recheck=NC.check_commit, hooks_off=True)
    assert [x["path"] for x in got.value.left_out] == ["crates/bar", "crates/foo"]


def test_each_exclusion_of_the_sealed_add_stands_on_its_own(tmp_path):
    """Review note: the two exclusions of ``add_all_args`` (the copy's
    submodule entries, and every folder the walk finds holding a ``.git``)
    are each pinned alone. A submodule entry whose folder holds no ``.git``
    yet is left out by the index; a repository not in the index, by the
    walk. Only the walk's folder is said as left out (an existing submodule
    entry is the folder's own, not the room's)."""
    _repo, wt, _facts = _with_a_submodule_entry(tmp_path)
    assert not (wt / "N" / ".git").exists()
    args, repos = R.add_all_plan(wt)
    assert ":(exclude,literal)N" in args
    assert repos == []
    (wt / "M").mkdir()
    _git("init", "-q", cwd=wt / "M")
    (wt / "M" / "sub").mkdir()
    _git("init", "-q", cwd=wt / "M" / "sub")  # inside a left-out folder: named once, by its outer folder
    args, repos = R.add_all_plan(wt)
    assert ":(exclude,literal)M" in args and ":(exclude,literal)N" in args
    assert repos == ["M"]
    assert R.add_all_args(wt) == args
    _git("init", "-q", cwd=wt / "N")  # the room fills the submodule's folder: left out, not said
    assert R.add_all_plan(wt)[1] == ["M"]


@pytest.mark.parametrize("sealed", [True, False], ids=["sealed", "not-sealed"])
def test_the_morning_row_names_an_inner_repository_only_in_a_sealed_copy(tmp_path, sealed):
    """Review note: a night task that ran on the PC (no room) and fetched a
    submodule, or left a ``.venv/src/<pkg>/.git``, made nothing the room
    could plant: its morning row raises no alarm for it."""
    from iron_jarvis.harness import night_room as NR

    _repo, wt, _facts = _session_copy(tmp_path)
    base = _git("rev-parse", "HEAD", cwd=wt).strip()
    if sealed:
        R.mark_sealed(wt)
    (wt / "sub").mkdir()
    _git("init", "-q", cwd=wt / "sub")
    assert NR.self_running(str(wt), base) == (["sub/.git"] if sealed else [])


def test_the_screen_leaves_out_a_new_repository_entry_of_a_sealed_copy(tmp_path):
    """A repository made AFTER the walk is only recorded by ``add`` (its HEAD
    read, nothing run): the night's screen still leaves it out, by name."""
    from iron_jarvis.harness import night_commit as NC

    _repo, wt, _facts = _session_copy(tmp_path)
    R.mark_sealed(wt)
    _plant_repo(wt / "N", tmp_path / "ran.txt")
    _git("add", "N", cwd=wt)  # what a plain ``add -A`` would have done
    left = NC.screen(wt)
    assert left == [{"path": "N", "why": NC.REPOSITORY}]
    assert _git("ls-files", "-s", "N", cwd=wt) == ""
    assert NC.why_words(NC.REPOSITORY) == "a git repository made inside the folder"


def test_nested_git_finds_every_inner_git_entry_and_never_follows_a_link(tmp_path):
    _repo, wt, _facts = _session_copy(tmp_path)
    assert R.nested_git(wt) == []
    (wt / "a" / ".git").mkdir(parents=True)
    (wt / "b").mkdir()
    (wt / "b" / ".GIT").write_text("gitdir: ../x\n", encoding="utf-8")  # Windows opens it as .git
    (wt / "c" / "d" / ".git").mkdir(parents=True)
    assert R.nested_git(wt) == ["a/.git", "b/.GIT", "c/d/.git"]
    assert R.nested_git(wt, cap=1) == []  # the walk stops at its cap


def test_the_sealed_mark_lives_outside_the_copy_and_needs_gits_own_link(tmp_path):
    _repo, wt, _facts = _session_copy(tmp_path)
    assert R.sealed_copy(wt) is False
    R.mark_sealed(wt)
    assert R.sealed_copy(wt) is True
    assert not any(p.name == R.SEALED_MARK for p in wt.rglob("*"))  # never inside the copy
    assert R.sealed_copy(tmp_path / "proj") is False  # the main checkout is not a copy
    _set_link(wt, "gitdir: .cache/g\n")
    with pytest.raises(R.RoomRefused):
        R.mark_sealed(wt)


def _ignored_submodule_entry(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """A folder whose ``.gitignore`` names ``vendor/`` and whose index holds
    a submodule entry ``vendor/lib`` UNDER it: ``git add`` refuses an
    exclusion that names an ignored path."""
    repo = tmp_path / "proj"
    repo.mkdir()
    _git("init", "-q", "-b", "main", cwd=repo)
    _git("config", "user.email", "dev@example.com", cwd=repo)
    _git("config", "user.name", "Dev", cwd=repo)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    (repo / ".gitignore").write_text("vendor/\n", encoding="utf-8")
    _git("add", "-A", cwd=repo)
    _git("update-index", "--add", "--cacheinfo", "160000,1111111111111111111111111111111111111111,vendor/lib",
         cwd=repo)
    _git("commit", "-q", "-m", "first", cwd=repo)
    wt = tmp_path / "proj-worktrees" / "t"
    _git("worktree", "add", "-q", "-b", "ij/t", str(wt), cwd=repo)
    facts = {"repo": str(repo), "worktree": str(wt), "branch": "ij/t", "base": "main", "checkout": str(repo)}
    return repo, wt, facts


def _tracked_ignored_folder(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    """``lib/keep.py`` is tracked, then ``.gitignore`` names ``lib/``:
    ``check-ignore`` calls the folder not ignored (it holds tracked files),
    yet ``git add`` refuses an exclusion that names it."""
    _repo, wt, facts = _session_copy(tmp_path)
    (wt / "lib").mkdir()
    (wt / "lib" / "keep.py").write_text("k = 1\n", encoding="utf-8")
    _git("add", "-A", cwd=wt)
    _git("commit", "-q", "-m", "lib", cwd=wt)
    (wt / ".gitignore").write_text("lib/\n", encoding="utf-8")
    _git("add", ".gitignore", cwd=wt)
    _git("commit", "-q", "-m", "ignore lib", cwd=wt)
    return _repo, wt, facts


@pytest.mark.parametrize("kind", ["submodule-under-ignored", "tracked-ignored-folder"])
def test_an_exclusion_under_an_ignored_path_still_commits_the_nights_work(tmp_path, kind):
    """Review (29-a, should): ``git add`` exits 1 ("paths are ignored") when
    an exclusion of the sealed add names a path ``.gitignore`` covers — a
    submodule entry under an ignored folder, or an ignored folder that holds
    tracked files and a repository the room made. That refusal is git's
    note about OUR exclusion, not a failure: everything else is staged, the
    night's change is committed, and the planted repository's programs never
    run. The tracked folder is said as left out."""
    from iron_jarvis.harness import night_commit as NC

    if kind == "submodule-under-ignored":
        _repo, wt, facts = _ignored_submodule_entry(tmp_path)
        inner = wt / "vendor" / "lib"
    else:
        _repo, wt, facts = _tracked_ignored_folder(tmp_path)
        inner = wt / "lib"
    marker = tmp_path / "ran.txt"
    R.mark_sealed(wt)
    _plant_repo(inner, marker)
    _stale(inner)
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    done = B.commit(facts, "night work", screen=NC.screen, recheck=NC.check_commit, hooks_off=True)
    assert done["committed"] is True
    files = _git("diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD", cwd=wt).split()
    assert files == ["app.py"]
    assert not marker.exists(), f"git went into the room's repository: {marker.read_text()}"
    if kind == "tracked-ignored-folder":
        assert done.get("left_out") == [{"path": "lib", "why": NC.REPOSITORY}]
    else:
        assert _git("ls-files", "-s", "vendor/lib", cwd=wt).startswith("160000 1111111")


def test_a_failed_stage_leaves_nothing_staged_behind(tmp_path, monkeypatch):
    """Review note (29-a): ``git add`` can stage part of the change and then
    exit non-zero. The night's commit (or a sealed copy's) that refuses for
    it unstages what that attempt staged, as a failed screen does, so a later
    Commit press does not pick up half of a failed attempt."""
    _repo, wt, facts = _session_copy(tmp_path)
    R.mark_sealed(wt)
    (wt / "app.py").write_text("x = 2\n", encoding="utf-8")
    real = B._g

    def failing_add(args, cwd, **kw):
        got = real(args, cwd, **kw)
        if "add" in args and "-A" in args:
            from types import SimpleNamespace

            return SimpleNamespace(ok=False, code=128, out="", err="error: something else went wrong",
                                   timed_out=False)
        return got

    monkeypatch.setattr(B, "_g", failing_add)
    with pytest.raises(B.GitRefused):
        B.commit(facts, "night work", hooks_off=True)
    monkeypatch.setattr(B, "_g", real)
    assert subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=str(wt)).returncode == 0, \
        _git("status", "--short", cwd=wt)


def test_only_an_ignored_exclusion_is_forgiven_never_another_failure():
    """Review (29-a, should): the sealed add forgives exit 1 ONLY when every
    path git names as ignored is one of its exclusions or a folder above one.
    A path it never excluded, an ``error:``/``fatal:`` line, or another exit
    code stays a failure; a line-endings ``warning:`` does not make one."""
    args = ["add", "-A", "--", ".", ":(exclude,literal)vendor/lib", ":(exclude,literal)lib"]
    head = "The following paths are ignored by one of your .gitignore files:\n"
    warn = "warning: in the working copy of 'app.py', CRLF will be replaced by LF\n"
    assert R.only_ignored_exclusions(args, 1, head + "vendor\n")
    assert R.only_ignored_exclusions(args, 1, warn + head + "vendor/lib\nlib\nhint: Use -f\n")
    assert not R.only_ignored_exclusions(args, 1, head + "secrets.env\n")
    assert not R.only_ignored_exclusions(args, 1, head + "vendor\nlibrary\n")
    assert not R.only_ignored_exclusions(args, 1, head + "vendor\nerror: unable to index file 'app.py'\n")
    assert not R.only_ignored_exclusions(args, 128, head + "vendor\n")
    assert not R.only_ignored_exclusions(args, 1, head)
    assert not R.only_ignored_exclusions(["add", "-A", "--", "."], 1, head + "vendor\n")
