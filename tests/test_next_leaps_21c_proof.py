"""Next leaps 21-c (build-out plan R5.12): proof the fix is real, and that it
helped (idea 21, "Jarvis fixes itself, and you approve the change").

Pinned here:

* A ready fix's new test is run on the code BEFORE the fix, in Iron Jarvis's
  own copy of the folder (``improve/fix_proof.prove_commit``): a real
  failing-then-passing test reads "The test it added or changed fails on the
  code before the fix." (a test added to an existing file too); a test that
  always passes reads "…may not test the problem."; a
  test that does not pass even with the fix, no test, no environment: said
  so, never a guess.
* The test child goes through ``core/procs.spawn`` in the background lane,
  is bounded at 10 minutes on an injected clock (never a sleep), and its
  tree is killed and released at the bound and on Emergency stop (then
  nothing is recorded). The copy is removed, also when the test changed its
  ``.git`` link (the link cut first); Iron Jarvis's own steps leave the
  owner's copy of the folder untouched, and a change the TEST made there (or
  a folder that could not be read) is said.
* A ready fix not checked yet says so and when it will be; while one waits
  in the night window the PC is held awake for it (``/system/activity``).
* The proof is written under the fixes' lock, only on the same fix, still
  ready, on the same commit (a fix kept or thrown away meanwhile gets none).
* The night pass starts ONE proof in the background, and the words reach
  the Improvements page.
* A kept fix is counted from the first start of a version whose source holds
  its commit (``fix_proof.after_window``, the versions noted at start-up,
  from the tags already in the folder: never a fetch); a version without
  the commit is never counted as after; each source (a tool, a problem in
  coding sessions, a note) counts only its own problem.
* Review 4: a version NOT KNOWN either way (its tag not in the folder, past
  the ``git cherry`` cap, an answer not read) is never "a version without
  the fix": it ends the count with words that say so, never settles, and
  before the first version known to hold the fix it keeps the result
  waiting.

Every repository here is a tiny one made in the test's own folder; no test
starts a coding tool, a model or a long-running child.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core import procs
from iron_jarvis.core.db import init_db, make_engine, session_scope
from iron_jarvis.core.ids import new_id
from iron_jarvis.core.models import ChatThreadRecord, PermissionMode, ToolInvocation
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import failure_kind as FK
from iron_jarvis.harness import night as N
from iron_jarvis.improve import fix_proof as FP
from iron_jarvis.improve import metrics as M
from iron_jarvis.improve import results as R
from iron_jarvis.improve import self_fix as SF
from iron_jarvis.improve.models import AppVersionRecord, ChangeResultRecord, SelfFixRecord
from tests.test_build_git_v1375 import git, make_repo, snapshot

PY = sys.executable
YEAR = datetime.now(timezone.utc).year
#: The first start of the version that holds the fix (naive UTC).
T = datetime(YEAR, 3, 12, 12, 0)
TOOL = "extract_pdf"
#: Iron Jarvis's own code failing (the 21-a example), never a person's file.
FAULT = (
    "Traceback (most recent call last):\n"
    '  File "C:/app/iron_jarvis/documents/pdf.py", line 88, in read_pages\n'
    "ValueError: page 3 is rotated 90 degrees"
)

BUGGY = b"def add(a, b):\n    return a - b\n"
FIXED = b"def add(a, b):\n    return a + b\n"
RED_TEST = b"from calc import add\n\n\ndef test_add_adds():\n    assert add(2, 3) == 5\n"
ALWAYS_TEST = b"def test_always():\n    assert True\n"
NEVER_TEST = b"def test_never():\n    assert False\n"
#: A fix that ADDS what its test imports: on the code before it the test
#: cannot even be collected (pytest's exit 2).
MUL_FIXED = FIXED + b"\n\ndef mul(a, b):\n    return a * b\n"
MUL_TEST = b"from calc import mul\n\n\ndef test_mul_multiplies():\n    assert mul(2, 3) == 6\n"


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(tmp_path / "ij.db")
    init_db(eng)
    return eng


def _config(**kw) -> SimpleNamespace:
    return SimpleNamespace(**{"self_dev_enabled": True, "autonomy_kill_switch": False, **kw})


def _commit_on(repo: Path, branch: str, start: str, files: dict[str, bytes], message: str) -> str:
    """A commit on its own branch from ``start``; the main checkout is back
    on ``main`` after (its files as they were)."""
    git("switch", "-q", "-c", branch, start, cwd=repo)
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", message, cwd=repo)
    sha = git("rev-parse", "HEAD", cwd=repo)
    git("switch", "-q", "main", cwd=repo)
    return sha


def _source(tmp_path: Path) -> tuple[Path, str]:
    """A tiny source folder whose ``add`` subtracts: ``(folder, base commit)``."""
    repo = make_repo(tmp_path / "ij-source")
    (repo / "calc.py").write_bytes(BUGGY)
    (repo / "tests").mkdir()
    (repo / "tests" / "__init__.py").write_bytes(b"")
    (repo / "tests" / "test_old.py").write_bytes(b"def test_old():\n    assert 1 == 1\n")
    git("add", "-A", cwd=repo)
    git("commit", "-q", "-m", "calc", cwd=repo)
    return repo, git("rev-parse", "HEAD", cwd=repo)


def _ready(engine, repo: Path, base: str, sha: str, *, title: str = "the PDF reader fails",
           setup: "str | None" = "", new_tests: int = 1) -> str:
    """A ready fix and its night task's coding session (``setup`` its stored
    setup; None = no session row, as when it was deleted). ``new_tests``: the
    test files it ADDED, as 21-b's ``task_facts`` counts them."""
    thread = new_id("chat")
    fix = SelfFixRecord(id=new_id("fix"), title=title, source=SF.SOURCE_TOOL, key=f"tool:{TOOL}", tool=TOOL,
                        status="ready", night_task_id="night_x", thread_id=thread, branch="ij/fix",
                        commit_sha=sha,
                        facts_json=json.dumps({"files": 2, "new_tests": new_tests, "tests": "passed", "commit": sha,
                                               "folder": str(repo), "base_commit": base, "ready": True}))
    with session_scope(engine) as db:
        if setup is not None:
            db.add(ChatThreadRecord(id=thread, title="Fix", setup_json=setup))
        db.add(fix)
        db.commit()
        return fix.id


def _facts(engine, fix_id: str) -> dict:
    with session_scope(engine) as db:
        return json.loads(db.get(SelfFixRecord, fix_id).facts_json)


def _copies(repo: Path) -> list[str]:
    wt_dir = Path(B.worktrees_dir_for(str(repo)))
    return sorted(p.name for p in wt_dir.iterdir()) if wt_dir.is_dir() else []


# --------------------------------------------------------------------------- #
# the proof: a real test, run on the code before the fix
# --------------------------------------------------------------------------- #
def _hook(repo: Path, marker: Path) -> None:
    """A ``post-checkout`` hook of the repository that leaves a mark when it
    runs: the check's copy must never run one."""
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_bytes(f"#!/bin/sh\necho ran > '{marker.as_posix()}'\n".encode())
    hook.chmod(0o755)


def test_a_fix_whose_new_test_fails_before_it_says_so_and_the_folder_is_untouched(tmp_path, engine):
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/red", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "the fix")
    marker = tmp_path / "hook-ran"
    _hook(repo, marker)
    git("checkout", "-q", "main", cwd=repo)  # the hook is live: git's own checkout runs it
    assert marker.exists()
    marker.unlink()
    before = snapshot(repo)
    fix_id = _ready(engine, repo, base, sha)
    # 21-c review: before its check has run, the ready words say it is not
    # checked yet, and when it will be.
    assert SF.state_words("ready", _facts(engine, fix_id)) == (
        "A fix is ready on its own branch: 2 files changed, 1 new test, tests passed. "
        "Its test is not checked yet: Iron Jarvis runs it on the code before the fix at night, while the PC is idle.")
    assert SF.prove(engine, _config(), python=PY) == fix_id
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is True and proof["why"] == "", proof
    assert proof["moved"] == [], proof  # a test that wrote nothing: the source folder read the same
    words = SF.state_words("ready", _facts(engine, fix_id))
    assert words == ("A fix is ready on its own branch: 2 files changed, 1 new test, tests passed. "
                     "The test it added or changed fails on the code before the fix."), words
    # No hook of the repository ran; its own copy is gone, git forgot it, and
    # the owner's copy is as it was.
    assert not marker.exists()
    assert _copies(repo) == []
    assert "proof-" not in git("worktree", "list", cwd=repo)
    assert snapshot(repo) == before
    # Proved once: nothing is left to prove.
    assert SF.to_prove(engine) is None and SF.prove(engine, _config(), python=PY) is None


def test_a_fix_whose_new_test_always_passes_says_it_may_not_test_the_problem(tmp_path, engine):
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/weak", base, {"calc.py": FIXED, "tests/test_always.py": ALWAYS_TEST}, "a weak fix")
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    facts = _facts(engine, fix_id)
    assert facts["proof"]["red_before"] is False, facts
    assert SF.state_words("ready", facts).endswith(
        " The test it added or changed does not fail without the fix, so it may not test the problem.")


def test_a_test_that_fails_even_with_the_fix_shows_nothing_it_cannot_prove(tmp_path, engine):
    """Red with the fix too: no claim either way, the reason in words."""
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/never", base, {"calc.py": FIXED, "tests/test_never.py": NEVER_TEST}, "a broken test")
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    facts = _facts(engine, fix_id)
    assert facts["proof"]["red_before"] is None and facts["proof"]["why"] == FP.NOT_GREEN
    assert SF.proof_words(facts) == (
        "Whether the test it added or changed fails without the fix could not be shown: its test did not pass "
        "with the fix in its own copy of the folder.")


def test_a_changed_test_file_is_checked_with_the_old_code(tmp_path, engine):
    """A fix that adds its test to an EXISTING test file: that file, as the
    fix left it, is what runs on the code before the fix. 21-b counts no NEW
    test file then ("no new tests"), so the proof's sentence speaks of the
    test it added OR CHANGED, never of "its new test" (21-c review 1)."""
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/changed", base, {"calc.py": FIXED, "tests/test_old.py": RED_TEST}, "fix in place")
    assert FP.changed_test_side(str(repo), base, sha) == (["tests/test_old.py"], ["tests/test_old.py"])
    assert SF.new_test_files(str(repo), sha, base=base) == []  # 21-b's count: no new test file
    fix_id = _ready(engine, repo, base, sha, new_tests=0)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    assert _facts(engine, fix_id)["proof"]["red_before"] is True
    assert SF.state_words("ready", _facts(engine, fix_id)) == (
        "A fix is ready on its own branch: 2 files changed, no new tests, tests passed. "
        "The test it added or changed fails on the code before the fix.")


def test_a_test_of_something_only_the_fix_adds_fails_before_it(tmp_path, engine, monkeypatch):
    """The commonest real proof: the test imports what only the fix adds
    (``calc.mul``), so on the code before the fix pytest cannot even collect
    it and ends with exit 2, never 1. That is "fails before", never "could
    not be run" (21-c review 2)."""
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/mul", base, {"calc.py": MUL_FIXED, "tests/test_mul.py": MUL_TEST}, "add mul")
    runs: list = []
    real = FP.run_tests

    def spy(*a, **kw):
        got = real(*a, **kw)
        runs.append(got)
        return got

    monkeypatch.setattr(FP, "run_tests", spy)
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    assert runs == [(FP.PASSED, 0), (FP.FAILED, 2)], runs  # with the fix; then not collected before it
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is True and proof["why"] == "", proof


#: What a fix's test may do to its copy's ``.git`` link (21-c review: each
#: one left the copy behind for good, git refusing to remove it).
_TAMPER = {
    # Pointed at the owner's own repository records.
    "pointed": b"    link.write_text('gitdir: {own}\\n')\n",
    # Removed.
    "removed": b"",
    # A folder in its place (a repository of its own, made inside the copy).
    "a-folder": b"    link.mkdir()\n    (link / 'HEAD').write_text('ref: refs/heads/main\\n')\n",
    # A symbolic link to the owner's records (needs no special right on Linux;
    # on Windows only where links are allowed, as on a PC in developer mode).
    "a-link": b"    link.symlink_to(r'{own}', target_is_directory=True)\n",
}


def _links_allowed(tmp_path: Path) -> bool:
    """This PC lets a program make a symbolic link to a folder (review 3: the
    a-link case runs wherever it can, not only on Linux)."""
    target, link = tmp_path / "link-target", tmp_path / "can-link"
    target.mkdir()
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        return False
    link.unlink()
    return True


@pytest.mark.parametrize("how", list(_TAMPER))
def test_a_test_that_points_its_copy_at_your_folder_never_moves_your_branch(tmp_path, engine, how):
    """The fix's test runs in the copy BEFORE Iron Jarvis's own git does
    there. One that rewrites the copy's ``.git`` link to the owner's folder
    would have the next ``checkout --force --detach`` move the owner's
    branch and index: the link is checked first, and nothing more runs.
    21-c review: and the copy is still REMOVED, its link cut first (git
    refuses to remove a copy whose link is not its own, even with
    ``--force``): never left beside the folder pointing at the owner's
    branch, whatever the test did to the link."""
    if how == "a-link" and not _links_allowed(tmp_path):
        pytest.skip("this PC does not let a program make a symbolic link")
    repo, base = _source(tmp_path)
    own = (repo / ".git").as_posix()
    tamper = (b"import pathlib\n\n\ndef test_points_the_copy_elsewhere():\n"
              b"    link = pathlib.Path(__file__).resolve().parents[1] / '.git'\n"
              b"    link.unlink()  # git hides it on Windows: a hidden file is not opened for writing\n"
              + _TAMPER[how].replace(b"{own}", own.encode()))
    sha = _commit_on(repo, "ij/tamper", base, {"calc.py": FIXED, "tests/test_tamper.py": tamper}, "a fix")
    before = snapshot(repo)
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    # The owner's folder first: still on its branch, nothing changed.
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) == "main"
    assert git("status", "--porcelain", cwd=repo) == ""
    assert snapshot(repo) == before
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is None and proof["why"] == FP.LINK_CHANGED, proof
    # The check's copy is gone, and git forgot it.
    assert _copies(repo) == []
    assert "proof-" not in git("worktree", "list", cwd=repo)


@pytest.mark.parametrize("how", ["pointed", "removed"])
def test_a_leftover_whose_link_was_changed_is_removed_by_the_next_check(tmp_path, how):
    """A copy that could not be removed after its check (a file another
    program held) and whose link its test had changed: the next check's
    sweep removes it too (21-c review), and only from git's OWN record of
    it: the owner's folder is as it was."""
    repo, base = _source(tmp_path)
    left = B.proof_copy(str(repo), base, "fix_00a1")
    link = left / ".git"
    link.unlink()
    if how == "pointed":
        link.write_bytes(f"gitdir: {(repo / '.git').as_posix()}\n".encode())
    long_ago = time.time() - 2 * B.PROOF_LEFTOVER_S
    os.utime(left, (long_ago, long_ago))
    before = snapshot(repo)
    assert B.sweep_proof_copies(str(repo)) == 1
    assert not left.exists() and _copies(repo) == []
    assert "proof-" not in git("worktree", "list", cwd=repo)
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) == "main" and snapshot(repo) == before


def test_a_copy_that_cannot_be_removed_has_its_link_cut_first(tmp_path, monkeypatch):
    """A copy whose link its test pointed at the owner's records, and whose
    folder cannot be removed just now (a file another program holds): its
    ``.git`` link is cut FIRST, so the leftover reaches no repository's
    records (a git command run in it never acts on the owner's branch), and
    the next check's sweep removes the rest (21-c review)."""
    repo, base = _source(tmp_path)
    left = B.proof_copy(str(repo), base, "fix_00b2")
    link = left / ".git"
    link.unlink()
    link.write_bytes(f"gitdir: {(repo / '.git').as_posix()}\n".encode())

    def held(path, **_kw):
        raise PermissionError(f"a file another program holds in {path}")

    monkeypatch.setattr(B.shutil, "rmtree", held)
    assert B.drop_proof_copy(str(repo), left) is False
    monkeypatch.undo()
    assert left.exists() and (left / "calc.py").exists()
    assert not link.exists() and not link.is_symlink()  # the link went first
    long_ago = time.time() - 2 * B.PROOF_LEFTOVER_S
    os.utime(left, (long_ago, long_ago))
    assert B.sweep_proof_copies(str(repo)) == 1 and not left.exists()
    assert "proof-" not in git("worktree", "list", cwd=repo)
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo) == "main"


@pytest.mark.parametrize("case", ["writes-into-your-folder", "folder-unreadable"])
def test_a_change_to_your_folder_while_its_test_ran_is_said(tmp_path, engine, monkeypatch, case):
    """21-c review: the fix's test is a program and runs as you, so it could
    write anywhere you can, your source folder included. The folder is read
    just before the first run and after the check (the night's own guard,
    ``harness/night_guard``): a change is said, and so is a folder that
    could not be read."""
    from iron_jarvis.harness import night_guard as G

    repo, base = _source(tmp_path)
    mark = (repo / "left-by-the-test.txt").as_posix()
    body = RED_TEST
    if case == "writes-into-your-folder":
        body = (b"import pathlib\n\nfrom calc import add\n\n\ndef test_add_adds():\n"
                b"    pathlib.Path('" + mark.encode() + b"').write_text('x')\n"
                b"    assert add(2, 3) == 5\n")
    else:
        real = G.snapshot
        reads: list = []

        def second_read_fails(main, venv=""):
            reads.append(main)
            return real(main, venv) if len(reads) == 1 else {"error": "git could not read it"}

        monkeypatch.setattr(G, "snapshot", second_read_fails)
    sha = _commit_on(repo, "ij/watch", base, {"calc.py": FIXED, "tests/test_calc_new.py": body}, "fix")
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is True, proof
    if case == "writes-into-your-folder":
        assert Path(mark).exists()
        assert proof["moved"] == ["its files changed (new, changed or deleted files)"], proof
        tail = SF.PROOF_MOVED
        assert tail == "Your source folder itself changed while its test was checked: look at what changed there."
    else:
        assert len(reads) == 2 and proof["moved"] is None, proof
        tail = SF.PROOF_UNREAD
    assert SF.state_words("ready", _facts(engine, fix_id)) == (
        "A fix is ready on its own branch: 2 files changed, 1 new test, tests passed. "
        "The test it added or changed fails on the code before the fix. " + tail)


def test_no_test_file_and_no_python_environment_are_said_not_guessed(tmp_path, engine):
    repo, base = _source(tmp_path)
    no_test = _commit_on(repo, "ij/notest", base, {"calc.py": FIXED}, "no test")
    assert FP.prove_commit(str(repo), base, no_test, name="a", python=PY) == FP.Proof(None, FP.NO_TEST)
    js = _commit_on(repo, "ij/js", base, {"calc.py": FIXED, "tests/calc.test.ts": b"it('adds', () => {});\n"}, "js")
    assert FP.prove_commit(str(repo), base, js, name="b", python=PY) == FP.Proof(None, FP.NOT_PYTHON)
    assert FP.prove_commit(str(repo), "", js, name="c", python=PY) == FP.Proof(None, FP.NO_BASE)
    # Only a commit id reaches git: an option in its place is never passed on.
    leak = tmp_path / "leak.txt"
    assert FP.prove_commit(str(repo), f"--output={leak}", js, name="e", python=PY) == FP.Proof(None, FP.NO_BASE)
    assert FP.prove_commit(str(repo), base, f"--output={leak}", name="f", python=PY) == FP.Proof(None, FP.NO_BASE)
    assert not leak.exists()
    assert FP.holding_versions(str(repo), f"--contains={base}") == set()
    # The folder's OWN environment only: this tiny folder has no .venv.
    red = _commit_on(repo, "ij/red2", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    assert FP.prove_commit(str(repo), base, red, name="fix_000d") == FP.Proof(None, FP.NO_PYTHON)
    assert _copies(repo) == []


@pytest.mark.parametrize("setup, why", [
    (json.dumps({"sealed_room": {"image": "python:3.12-slim", "deps": [], "at": "x"}}), FP.SEALED),
    (json.dumps({"sealed": True}), FP.SEALED),
    (json.dumps({"sealed_holds": ["night"]}), FP.SEALED),
    (json.dumps({"sealed_room": {"image": "not checked"}}), FP.SEALED),  # any spec, checked or not
    (None, FP.ROOM_UNKNOWN),  # the session is gone
    ("{not json", FP.ROOM_UNKNOWN),  # its setup cannot be read
], ids=["room", "switch", "hold", "unchecked-spec", "gone", "unreadable"])
def test_a_fix_whose_night_task_ran_sealed_is_never_run_on_this_pc(tmp_path, engine, monkeypatch, setup, why):
    """29-a: a night task in the sealed room ran its commands there, with no
    network and no home folder. Its test is never run here, outside the
    room, by itself; a session that cannot be read is treated the same."""
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/sealed", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    fix_id = _ready(engine, repo, base, sha, setup=setup)
    clock = [0.0]
    seen = _fake_procs(monkeypatch, clock, step=100.0)
    # The fake clock: a guard that let it through would end at the bound
    # at once (TOO_LONG), never wait ten real minutes.
    assert SF.prove(engine, _config(), python=PY, clock=lambda: clock[0]) == fix_id
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is None and proof["why"] == why, proof
    assert seen["spawned"] == [] and _copies(repo) == []  # no test child, no copy
    assert SF.proof_words(_facts(engine, fix_id)) == (
        f"Whether the test it added or changed fails without the fix could not be shown: {why}.")
    # No session named: not known either. (An unsealed one, every other
    # test's default, runs it.)
    assert SF.sealed_of(engine, "") is None


def test_the_folders_own_python_environment_is_the_one_used(tmp_path):
    """``proof_python``: the source folder's ``.venv`` (Scripts\\python.exe on
    Windows, bin/python elsewhere), never this process's interpreter."""
    main, copy = tmp_path / "src-main", tmp_path / "copy"
    copy.mkdir()
    for part in (("Scripts", "python.exe"), ("bin", "python")):
        exe = main.joinpath(".venv", *part)
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_bytes(b"")
    py, found, why = FP.proof_python(str(main), str(copy))
    assert why == "" and found is not None
    assert Path(py).parent.parent == (main / ".venv").resolve() and Path(py).name.startswith("python")
    env = FP.proof_env(found)
    path_key = next(k for k in env if k.upper() == "PATH")
    assert env[path_key].split(";" if sys.platform == "win32" else ":")[0] == found.venv_bin
    assert not any(k.upper().startswith("PYTEST_") for k in env) and env["PYTHONDONTWRITEBYTECODE"] == "1"


def test_only_a_proof_copy_is_ever_removed(tmp_path):
    """``drop_proof_copy`` removes a linked copy named proof-fix_<hex> beside
    the repository, and nothing else: not the owner's folder, not a session's
    copy, not a plain folder named proof-… (review 3: a session's copy named
    proof-…, below)."""
    repo, base = _source(tmp_path)
    copy = B.proof_copy(str(repo), base, "fix_1")
    assert copy.name == "proof-fix_1" and B.is_proof_copy(copy) and (copy / "calc.py").exists()
    plain = copy.parent / "proof-plain"
    plain.mkdir()
    (plain / "keep.txt").write_bytes(b"mine\n")
    # Review 3: a plain folder with a check's whole name, that git's record
    # does not list, is not one either.
    unlisted = copy.parent / "proof-fix_00cd"
    unlisted.mkdir()
    (unlisted / "keep.txt").write_bytes(b"mine\n")
    session = copy.parent / "a-session"
    git("worktree", "add", "-q", "--detach", str(session), base, cwd=repo)
    for other in (repo, plain, unlisted, session):
        assert B.drop_proof_copy(str(repo), other) is False and other.exists()
    assert (plain / "keep.txt").read_bytes() == b"mine\n" and (repo / "calc.py").exists()
    assert (unlisted / "keep.txt").read_bytes() == b"mine\n"
    assert B.drop_proof_copy(str(repo), copy) is True and not copy.exists()
    git("worktree", "remove", "--force", str(session), cwd=repo)


def test_a_copy_an_earlier_check_left_behind_is_removed_by_the_next(tmp_path):
    """A copy whose removal failed (a file another program held) would stay
    for ever: a fix whose proof was recorded is never proved again. The next
    proof sweeps proof copies older than an hour; a younger one may be a
    check still running, and anything that is not a proof copy is left
    alone (21-c review)."""
    repo, base = _source(tmp_path)
    old = B.proof_copy(str(repo), base, "fix_0001")
    young = B.proof_copy(str(repo), base, "fix_0002")
    plain = old.parent / "proof-plain"
    plain.mkdir()
    long_ago = time.time() - 2 * B.PROOF_LEFTOVER_S
    for folder in (old, plain):
        os.utime(folder, (long_ago, long_ago))
    red = _commit_on(repo, "ij/next", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    # The next proof (this tiny folder has no .venv: it ends there, after the sweep).
    assert FP.prove_commit(str(repo), base, red, name="fix_0003") == FP.Proof(None, FP.NO_PYTHON)
    assert not old.exists() and young.exists() and plain.exists()
    assert _copies(repo) == ["proof-fix_0002", "proof-plain"]
    assert "proof-fix_0001" not in git("worktree", "list", cwd=repo)
    assert B.drop_proof_copy(str(repo), young) is True


#: 21-c review 3: titles a session (Build › Code, a branched session, a
#: night task's words, an attempt, a landing) may carry. Its copy of the
#: folder is named ``branches.short_name(title)``: each of these starts
#: "proof-", the shape the sweep used to take for a check's copy.
_PROOF_LIKE_TITLES = ["Proof of concept for login", "proof-read the README", "proof_fix_00ab", "PROOF FIX 00ab"]
WORK = b"an afternoon of work not yet committed\n"


@pytest.mark.parametrize("title", _PROOF_LIKE_TITLES)
@pytest.mark.parametrize("state", ["on-its-branch", "looking-at-an-older-commit"])
def test_a_sessions_copy_named_like_a_check_is_never_removed(tmp_path, title, state):
    """21-c review 3: every check first sweeps leftover check copies beside
    the repository, and the sessions' own copies of the folder sit beside
    them, each named after its title. A session titled "Proof of concept…"
    had a folder named proof-…, so the sweep removed it once it was an hour
    old, with the work in it not yet committed (nothing to the trash). A
    check's copy is now one only by a name no session can have
    (``proof-fix_<hex>``: a session's name is letters, digits and hyphens)
    AND git's own record showing it detached, as the check made it. A
    session on its branch, and one the owner detached to look at an older
    commit, are both kept, by the sweep, by name, and by the next check."""
    repo, base = _source(tmp_path)
    wt = Path(B.start(str(repo), title=title)["worktree"])
    assert wt.name.startswith("proof-"), wt.name  # the shape the sweep took
    if state == "looking-at-an-older-commit":
        git("switch", "-q", "--detach", base, cwd=wt)
    work = wt / "src" / "my-work.txt"
    work.parent.mkdir(parents=True, exist_ok=True)
    work.write_bytes(WORK)
    long_ago = time.time() - 2 * B.PROOF_LEFTOVER_S
    os.utime(wt, (long_ago, long_ago))
    assert B.sweep_proof_copies(str(repo)) == 0
    assert B.drop_proof_copy(str(repo), wt) is False
    # The next check's own sweep (this tiny folder has no .venv: it ends after it).
    red = _commit_on(repo, "ij/next", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    assert FP.prove_commit(str(repo), base, red, name="fix_0003") == FP.Proof(None, FP.NO_PYTHON)
    assert work.read_bytes() == WORK and B.listed_by_git(str(repo), wt)


def test_no_sessions_name_is_ever_a_checks_name(tmp_path):
    """The name half of the guard, without git: whatever a session's title,
    its folder (``short_name``) is never named as a check's copy, and a
    check's copy is ``proof-fix_<hex>`` and nothing looser."""
    wt_dir = tmp_path / "ij-source.ij-worktrees"
    for title in [*_PROOF_LIKE_TITLES, "proof-fix_00ab", "Proof-Fix_0A", "fix_00ab", "proof", "", "Pröof fix 1"]:
        assert not B._proof_shaped(wt_dir / B.short_name(title)), title
    assert B._proof_shaped(wt_dir / "proof-fix_0a1b2c3d4e5f")
    for name in ("proof-plain", "proof-fix_", "proof-fix_00ab-1234", "proof-fix-00ab", "proof-FIX_00ab",
                 "proof-fix_00g1"):
        assert not B._proof_shaped(wt_dir / name), name


def test_a_copy_with_a_checks_name_that_git_does_not_show_detached_is_never_removed(tmp_path):
    """The record half: a worktree named exactly as a check's copy
    (proof-fix_<hex>) but on a branch (made by hand, or one a fix's test
    moved onto a branch) holds work Iron Jarvis did not make there. The
    sweep, a removal by name and a new check under that name all leave it,
    with its files."""
    repo, base = _source(tmp_path)
    wt = Path(B.worktrees_dir_for(str(repo))) / "proof-fix_00ab"
    git("worktree", "add", "-q", "-b", "mine", str(wt), base, cwd=repo)
    work = wt / "my-work.txt"
    work.write_bytes(WORK)
    assert B.is_proof_copy(wt) and B.listed_by_git(str(repo), wt)  # its name and its link are a check's
    long_ago = time.time() - 2 * B.PROOF_LEFTOVER_S
    os.utime(wt, (long_ago, long_ago))
    assert B.sweep_proof_copies(str(repo)) == 0
    assert B.drop_proof_copy(str(repo), wt) is False
    with pytest.raises(B.GitRefused):
        B.proof_copy(str(repo), base, "fix_00ab")
    assert work.read_bytes() == WORK and B.listed_by_git(str(repo), wt)
    assert git("rev-parse", "--abbrev-ref", "HEAD", cwd=wt) == "mine"


def test_a_checks_copy_is_made_only_under_a_fixs_own_name(tmp_path):
    """``proof_copy`` makes a copy only under a name the removal will know
    again (``fix_<hex>``, a fix's id): any other name is refused before git
    runs, so no copy is made that could never be removed."""
    repo, base = _source(tmp_path)
    for name in ("plain", "of-concept-88a8", "fix_", "fix_00ab/../x", "FIX_00AB", "fix-00ab", ""):
        with pytest.raises(B.GitRefused):
            B.proof_copy(str(repo), base, name)
    assert _copies(repo) == [] and "proof-" not in git("worktree", "list", cwd=repo)


# --------------------------------------------------------------------------- #
# the child: core/procs, bounded, killed as a tree
# --------------------------------------------------------------------------- #
class _Child:
    """A test child that never ends by itself; each wait moves the clock."""

    def __init__(self, clock: list[float], step: float) -> None:
        self.clock, self.step, self.killed = clock, step, False

    def poll(self):
        return -9 if self.killed else None

    def wait(self, timeout=None):
        self.clock[0] += self.step
        raise subprocess.TimeoutExpired("pytest", timeout)

    def kill(self):
        self.killed = True


def _fake_procs(monkeypatch, clock: list[float], step: float) -> dict:
    """Only the TEST child is a stand-in; git still runs for real."""
    seen: dict = {"spawned": [], "killed": 0, "released": 0, "git_lanes": []}
    real_spawn, real_kill, real_release = procs.spawn, procs.kill_tree, procs.release

    def spawn(argv, **kw):
        if list(argv[1:3]) != ["-m", "pytest"]:
            if Path(str(argv[0])).stem.lower() == "git":
                seen["git_lanes"].append(kw.get("background") or procs.in_background_lane())
            return real_spawn(argv, **kw)
        seen["spawned"].append((list(argv), kw))
        return _Child(clock, step)

    def kill_tree(proc):
        if not isinstance(proc, _Child):
            return real_kill(proc)
        seen["killed"] += 1
        proc.killed = True

    def release(proc, **kw):
        if not isinstance(proc, _Child):
            return real_release(proc, **kw)
        seen["released"] += 1

    monkeypatch.setattr(procs, "spawn", spawn)
    monkeypatch.setattr(procs, "kill_tree", kill_tree)
    monkeypatch.setattr(procs, "release", release)
    return seen


def test_the_test_child_goes_through_core_procs_and_is_killed_at_ten_minutes(tmp_path, engine, monkeypatch):
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/slow", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    fix_id = _ready(engine, repo, base, sha)
    clock = [1000.0]
    seen = _fake_procs(monkeypatch, clock, step=100.0)
    assert SF.prove(engine, _config(), python=PY, clock=lambda: clock[0]) == fix_id
    assert _facts(engine, fix_id)["proof"] == {**_facts(engine, fix_id)["proof"], "red_before": None,
                                               "why": FP.TOO_LONG}
    assert FP.PROOF_S == 600.0 and 1600.0 <= clock[0] <= 1700.0, clock  # stopped at the bound, not before
    ((argv, kw),) = seen["spawned"]
    assert argv[:3] == [PY, "-m", "pytest"] and argv[-1] == "tests/test_calc_new.py"
    assert "-n" not in argv and argv[argv.index("-o") + 1] == "addopts=", argv  # one process, no workers
    assert kw["background"] is True and kw["stdout"] == subprocess.DEVNULL and kw["stdin"] == subprocess.DEVNULL
    assert Path(kw["cwd"]).name == f"proof-{fix_id}"
    assert seen["killed"] == 1 and seen["released"] == 1
    # 21-c review: its git children run below normal priority too (the
    # whole proof is in the background lane), not only the test child.
    assert seen["git_lanes"] and all(seen["git_lanes"]), seen["git_lanes"]
    assert _copies(repo) == []
    assert SF.proof_words(_facts(engine, fix_id)).endswith(
        "could not be shown: the check did not finish within 10 minutes, so it was stopped.")


@pytest.mark.parametrize("switch", ["emergency_stop", "self_development_off"])
def test_emergency_stop_kills_the_child_and_records_nothing(tmp_path, engine, monkeypatch, switch):
    """Emergency stop, or Self-development switched off, WHILE the test
    child runs: its tree is killed at once and nothing is recorded."""
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/stopme", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    fix_id = _ready(engine, repo, base, sha)
    clock = [0.0]
    seen = _fake_procs(monkeypatch, clock, step=1.0)
    config = _config()

    def stop_after_first_wait() -> bool:
        if clock[0] >= 1.0:
            if switch == "emergency_stop":
                config.autonomy_kill_switch = True
            else:
                config.self_dev_enabled = False
        return False

    assert SF.prove(engine, config, python=PY, clock=lambda: clock[0], stop=stop_after_first_wait) is None
    assert seen["killed"] == 1 and seen["released"] == 1 and len(seen["spawned"]) == 1
    assert "proof" not in _facts(engine, fix_id) and _copies(repo) == []
    # While it is engaged, and while Self-development is off, no proof starts.
    seen["spawned"].clear()
    tick = lambda: clock[0]  # noqa: E731 — the same injected clock: a break here ends at the bound
    assert SF.prove(engine, config, python=PY, clock=tick) is None
    assert SF.prove(engine, _config(self_dev_enabled=False), python=PY, clock=tick) is None
    assert seen["spawned"] == [] and "proof" not in _facts(engine, fix_id)


def test_the_proof_is_written_only_on_the_same_ready_fix(tmp_path, engine, monkeypatch):
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/cas", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    fix_id = _ready(engine, repo, base, sha)

    def kept_meanwhile(*_a, **_kw):
        with session_scope(engine) as db:
            row = db.get(SelfFixRecord, fix_id)
            row.status = "kept"
            db.add(row)
            db.commit()
        return FP.Proof(True)

    monkeypatch.setattr(FP, "prove_commit", kept_meanwhile)
    assert SF.prove(engine, _config()) is None
    assert "proof" not in _facts(engine, fix_id)
    # A fix on another commit than the one proved gets none either.
    with session_scope(engine) as db:
        row = db.get(SelfFixRecord, fix_id)
        row.status = "ready"
        db.add(row)
        db.commit()
    assert SF._write_proof(engine, fix_id, "0" * 40, {"red_before": True}) is False
    assert SF._write_proof(engine, fix_id, sha, {"red_before": True}) is True
    assert SF._write_proof(engine, fix_id, sha, {"red_before": False}) is False  # once
    assert _facts(engine, fix_id)["proof"] == {"red_before": True}


# --------------------------------------------------------------------------- #
# the night pass: ONE proof in the background, the words on the page
# --------------------------------------------------------------------------- #
def _night_at(day: datetime, hour: int) -> datetime:
    """``hour`` o'clock local on the day after ``day``: always later than
    every row this test writes on the real clock, so none of them reads as a
    chat used in the last 30 minutes."""
    nxt = (day + timedelta(days=1)).date()
    return datetime(nxt.year, nxt.month, nxt.day, hour, 0).astimezone()


async def test_the_night_pass_proves_a_ready_fix_and_the_page_says_so(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes import night as night_routes
    from tests.test_build_sessions_v1367 import asgi_get

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.config.self_dev_enabled = True
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/night", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    fix_id = _ready(platform.engine, repo, base, sha)
    # The tiny folder has no .venv of its own: this process's Python stands in.
    monkeypatch.setattr(FP, "proof_python", lambda main, copy: (PY, None, ""))
    # 21-c review (G7, "Night window, idle"): in the working day (2 PM,
    # outside the default 11 PM to 7 AM window) the pass starts none.
    now = datetime.now()
    monkeypatch.setattr(N, "CLOCK", lambda: _night_at(now, 14))
    await night_routes.night_pass(app.state.d)
    assert getattr(platform, night_routes._PROOF_ATTR, None) is None
    # At 2 AM, with a chat used five minutes ago: the PC is not idle, so the
    # task it starts runs nothing, and the next pass tries again.
    night = _night_at(now, 2)
    monkeypatch.setattr(N, "CLOCK", lambda: night)
    used = (night - timedelta(minutes=5)).astimezone(timezone.utc).replace(tzinfo=None)
    with session_scope(platform.engine) as db:
        chat = ChatThreadRecord(title="A chat", updated_at=used)
        db.add(chat)
        db.commit()
        chat_id = chat.id
    await night_routes.night_pass(app.state.d)
    assert getattr(platform, night_routes._PROOF_ATTR, None) is not None
    await night_routes.proof_settled(app.state.d)
    assert "proof" not in _facts(platform.engine, fix_id)
    # Idle (that chat last used two hours ago): the proof runs.
    with session_scope(platform.engine) as db:
        row = db.get(ChatThreadRecord, chat_id)
        row.updated_at = used - timedelta(hours=2)
        db.add(row)
        db.commit()
    await night_routes.night_pass(app.state.d)
    started = getattr(platform, night_routes._PROOF_ATTR, None)
    assert started is not None
    await night_routes.proof_settled(app.state.d)
    assert _facts(platform.engine, fix_id)["proof"]["red_before"] is True
    status, got = await asgi_get(app, "/improvements")
    assert status == 200, got
    item = next(i for i in got["items"] if i["id"] == f"self_fix:{fix_id}")
    assert "tests passed. The test it added or changed fails on the code before the fix." in item["why"], item["why"]
    # Chat's list of improvements carries the same sentence.
    from iron_jarvis.inbox.tools import SuggestionListTool

    listed = (await SuggestionListTool(platform).execute({}, None)).output
    line = next(ln for ln in listed.splitlines() if f"[self_fix:{fix_id}]" in ln)
    assert "The test it added or changed fails on the code before the fix." in line, line
    # Self-development off, or Emergency stop: the pass starts none.
    platform.config.self_dev_enabled = False
    assert night_routes.start_proof(app.state.d) is False
    platform.config.self_dev_enabled = True
    platform.config.autonomy_kill_switch = True
    assert night_routes.start_proof(app.state.d) is False
    # One at a time: while a proof runs, the pass starts no other and keeps
    # the running one.
    platform.config.autonomy_kill_switch = False
    running = asyncio.get_running_loop().create_future()
    setattr(platform, night_routes._PROOF_ATTR, running)
    assert night_routes.start_proof(app.state.d) is False
    assert getattr(platform, night_routes._PROOF_ATTR) is running
    running.set_result(None)
    assert night_routes.start_proof(app.state.d) is True  # it ended: the next pass may start one
    await night_routes.proof_settled(app.state.d)
    # Shutting down stops it, and none starts after.
    night_routes.stop_proof(platform)
    assert night_routes.start_proof(app.state.d) is False


async def test_a_fix_waiting_for_its_check_keeps_the_pc_awake_only_in_the_night_window(tmp_path, monkeypatch):
    """21-c review: the night task that made the fix lets the PC sleep when
    it ends, and the check then waits 30 quiet minutes (its own session was
    just used): the PC slept, and in the morning the window was shut. The
    desktop's sleep blocker reads ``/system/activity``'s ``night_shift``: it
    now also holds while a ready fix waits for its check in the night window
    (``self_fix.proof_waiting``), never by day, never with Self-development
    off or under Emergency stop, and no longer once it is checked."""
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import asgi_get

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    platform.config.self_dev_enabled = True
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/awake", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    now = datetime.now()

    async def held(hour: int) -> tuple:
        monkeypatch.setattr(N, "CLOCK", lambda: _night_at(now, hour))
        status, act = await asgi_get(app, "/system/activity")
        assert status == 200, act
        return act["night_shift"], act["working"]

    assert await held(2) == (False, False)  # no fix waits
    fix_id = _ready(platform.engine, repo, base, sha)
    assert await held(14) == (False, False)  # by day
    assert await held(2) == (True, False)  # at night; "working" keeps its own meaning
    platform.config.autonomy_kill_switch = True
    assert await held(2) == (False, False)
    platform.config.autonomy_kill_switch = False
    platform.config.self_dev_enabled = False
    assert await held(2) == (False, False)
    platform.config.self_dev_enabled = True
    assert await held(2) == (True, False)
    assert SF.prove(platform.engine, platform.config, python=PY) == fix_id
    assert await held(2) == (False, False)  # checked: nothing waits


def test_the_start_notes_the_running_version_once_and_closing_stops_a_proof(tmp_path):
    from fastapi.testclient import TestClient

    from iron_jarvis import __version__
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.routes import night as night_routes

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    with TestClient(app):
        assert getattr(platform, night_routes._PROOF_STOP_ATTR, None) is None
    # 21-c review 3: closing Iron Jarvis sets the proof's stop through the
    # app's own shutdown (a running proof kills its child; none starts
    # after), even when no proof had started.
    stop = getattr(platform, night_routes._PROOF_STOP_ATTR, None)
    assert stop is not None and stop.is_set()
    engine = app.state.platform.engine
    with session_scope(engine) as db:
        rows = list(db.exec(select(AppVersionRecord.version)))
    assert rows == [__version__]
    # The same version again writes nothing; another one is a new start.
    assert FP.note_version(engine, __version__) is False
    assert FP.note_version(engine, "0.0.1") is True and FP.note_version(engine, "0.0.1") is False


# --------------------------------------------------------------------------- #
# it helped: counted from the first start of a version that holds it
# --------------------------------------------------------------------------- #
def _released(tmp_path) -> tuple[Path, str, str]:
    """The source with tags: v1.0.0 and v1.0.1 WITHOUT the fix, v1.1.0 with
    it (merged), v1.2.0 with a picked copy of it. ``(folder, base, fix)``."""
    repo, base = _source(tmp_path)
    git("tag", "v1.0.0", base, cwd=repo)
    other = _commit_on(repo, "other", base, {"notes.txt": b"other work\n"}, "other work")
    git("tag", "v1.0.1", other, cwd=repo)
    sha = _commit_on(repo, "ij/fix", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "the fix")
    git("merge", "-q", "--no-ff", "-m", "merge the fix", "ij/fix", cwd=repo)
    git("tag", "v1.1.0", "HEAD", cwd=repo)
    git("switch", "-q", "-c", "picked", other, cwd=repo)
    git("cherry-pick", "-x", sha, cwd=repo)
    git("tag", "v1.2.0", "HEAD", cwd=repo)
    git("switch", "-q", "main", cwd=repo)
    return repo, base, sha


def _kept(engine, repo: Path, base: str, sha: str, *, thread: str = "", source: str = SF.SOURCE_TOOL,
          key: str = f"tool:{TOOL}", tool: str = TOOL) -> str:
    fix = SelfFixRecord(id=new_id("fix"), title="“extract pdf” failed 5 times this week", source=source,
                        key=key, tool=tool, status="kept", branch="ij/fix", commit_sha=sha,
                        thread_id=thread,
                        facts_json=json.dumps({"folder": str(repo), "base_commit": base, "commit": sha}),
                        created_at=T - timedelta(days=3), decided_at=T - timedelta(days=2))
    with session_scope(engine) as db:
        db.add(fix)
        db.commit()
        return fix.id


def _calls(engine, start: datetime, n: int, *, failed: int = 0) -> None:
    """``n`` calls of the tool from ``start``, an hour apart, the first
    ``failed`` of them failing in Iron Jarvis's own code."""
    with session_scope(engine) as db:
        for i in range(n):
            bad = i < failed
            db.add(ToolInvocation(session_id="chat", agent_run_id="chat", tool=TOOL, ok=not bad,
                                  output=FAULT if bad else "3 pages read", created_at=start + timedelta(hours=i)))
        db.commit()


#: A failed call that is NOT Iron Jarvis's own fault: the PC (a file another
#: program holds) and the model (an argument it left out).
NOT_OURS = ("The process cannot access the file because it is being used by another process",
            "the argument `path` is required")


def _noise(engine, at: datetime) -> None:
    """Beside the counted calls: one failure of the PC, one of the model,
    and one call that was REFUSED (with Iron Jarvis's own fault as its text,
    so counting it would add a use AND a failure)."""
    with session_scope(engine) as db:
        for i, text in enumerate(NOT_OURS):
            db.add(ToolInvocation(session_id="chat", agent_run_id="chat", tool=TOOL, ok=False, output=text,
                                  created_at=at + timedelta(minutes=i)))
        db.add(ToolInvocation(session_id="chat", agent_run_id="chat", tool=TOOL, ok=False, output=FAULT,
                              verdict=PermissionMode.DENY, created_at=at + timedelta(minutes=5)))
        db.commit()


def _result(engine, fix_id: str, now: datetime) -> dict:
    R.refresh(engine, now=now)
    return next(r for r in R.page(engine, now=now) if r["id"] == f"self_fix:{fix_id}")


def test_which_versions_hold_the_fix_is_read_in_the_source_folder(tmp_path):
    repo, _base, sha = _released(tmp_path)
    assert FP.holding_versions(str(repo), sha) == {"1.1.0"}
    assert FP.contains(str(repo), sha, "1.1.0") is True
    assert FP.contains(str(repo), sha, "1.2.0") is True  # a picked copy of the same change
    assert FP.contains(str(repo), sha, "1.0.1") is False and FP.contains(str(repo), sha, "1.0.0") is False
    assert FP.contains(str(repo), sha, "9.9.9") is False  # no such release: never counted
    with pytest.raises(LookupError):
        FP.holding_versions(str(tmp_path / "gone"), sha)


def test_a_kept_fix_is_counted_from_the_first_version_that_holds_it(tmp_path, engine, monkeypatch):
    assert FK.classify(TOOL, "{}", FAULT) == FK.HARNESS  # the failures seeded are Iron Jarvis's own
    assert [FK.classify(TOOL, "{}", t) for t in NOT_OURS] == [FK.ENVIRONMENT, FK.MODEL]  # these are not
    repo, base, sha = _released(tmp_path)
    fix_id = _kept(engine, repo, base, sha)
    FP.note_version(engine, "1.0.0", at=T - timedelta(days=20))
    FP.note_version(engine, "1.0.1", at=T - timedelta(days=1))  # after the fix was made, without it
    # The week before the version that holds it: 5 failures in 9 uses, and
    # on each side a failure of the PC, one of the model (two more uses,
    # never failures of Iron Jarvis) and a refused call (never a use).
    _calls(engine, T - timedelta(days=6), 9, failed=5)
    _noise(engine, T - timedelta(days=4))
    # Kept, but no version that holds it has started: it waits, no number.
    waiting = _result(engine, fix_id, T - timedelta(hours=1))
    assert waiting["state"] == M.WAITING and waiting["words"] == M.WAITS_FOR[M.KIND_SELF_FIX]
    assert waiting["before"] is None and waiting["after"] is None and not re.search(r"\d", waiting["words"])
    # Version 1.1.0 starts at T: 12 uses since, none failing.
    FP.note_version(engine, "1.1.0", at=T)
    _calls(engine, T + timedelta(hours=1), 12)
    _noise(engine, T + timedelta(days=2))
    name = SF._name(TOOL)
    # The release tags already in the source folder are read: git is asked
    # only ``tag``, ``rev-list`` and ``cherry``, never to fetch anything.
    asked: list = []
    real_g = B._g

    def spy_g(args, *a, **kw):
        asked.append(list(args))
        return real_g(args, *a, **kw)

    monkeypatch.setattr(B, "_g", spy_g)
    running = _result(engine, fix_id, T + timedelta(days=3))
    assert asked and {a[0] for a in asked} <= {"tag", "rev-list", "cherry"}, asked
    monkeypatch.setattr(B, "_g", real_g)
    assert running["words"] == (f"Since version 1.1.0 was installed on {M.day_words(T)}, “{name}” failed 0 times "
                                "in 14 uses. In the week before, 5 times in 11."), running
    assert (running["state"], running["verdict"]) == (M.READY, M.BETTER)
    assert running["before"]["n"] == 11 and running["after"]["n"] == 14
    assert R.self_fix_tool_counts(engine, TOOL, T - timedelta(days=7), T) == (11, 5)
    # Review 4: a call's text is read only for the calls that failed: one
    # that WORKED is never a failure, whatever its output says.
    with session_scope(engine) as db:
        db.add(ToolInvocation(session_id="chat", agent_run_id="chat", tool=TOOL, ok=True, output=FAULT,
                              created_at=T + timedelta(days=20)))
        db.commit()
    assert R.self_fix_tool_counts(engine, TOOL, T + timedelta(days=20), T + timedelta(days=21)) == (1, 0)
    over = _result(engine, fix_id, T + timedelta(days=9))
    assert over["words"].startswith(f"In the week after version 1.1.0 was installed on {M.day_words(T)}, "), over
    # Like every result, it is shown for the two months after the fix was
    # kept (``results.LOOK_DAYS``), and no longer counted after them.
    assert R.LOOK_DAYS == 60
    R.refresh(engine, now=T + timedelta(days=57))
    assert any(r["id"] == f"self_fix:{fix_id}" for r in R.page(engine, now=T + timedelta(days=57)))
    R.refresh(engine, now=T + timedelta(days=59))
    assert not any(r["id"] == f"self_fix:{fix_id}" for r in R.page(engine, now=T + timedelta(days=59)))


def test_a_version_without_the_fix_is_never_counted_as_after(tmp_path, engine):
    repo, base, sha = _released(tmp_path)
    fix_id = _kept(engine, repo, base, sha)
    FP.note_version(engine, "1.1.0", at=T)
    _calls(engine, T - timedelta(days=3), 6, failed=3)
    _calls(engine, T + timedelta(hours=1), 6)
    # Three days later a version WITHOUT the fix starts again, and fails.
    FP.note_version(engine, "1.0.1", at=T + timedelta(days=3))
    _calls(engine, T + timedelta(days=3, hours=1), 6, failed=6)
    win = FP.after_window(engine, str(repo), sha, made_at=T - timedelta(days=3))
    assert (win.version, win.start, win.days, win.ended) == ("1.1.0", T, 3, M.ENDED_WITHOUT)
    got = _result(engine, fix_id, T + timedelta(days=10))
    assert got["after"]["detail"]["times"] == 0 and got["after"]["n"] == 6, got
    assert got["words"] == (f"In the 3 days after version 1.1.0 was installed on {M.day_words(T)} (until a "
                            f"version without the fix started), “{SF._name(TOOL)}” failed 0 times in 6 uses. "
                            "In the 3 days before, 3 times in 6."), got["words"]
    # Only versions that started after the fix was made are looked at.
    assert FP.after_window(engine, str(repo), sha, made_at=T + timedelta(days=1)) is None


# --------------------------------------------------------------------------- #
# review 4: a version NOT KNOWN either way is never read as one without it
# --------------------------------------------------------------------------- #
def _final(engine, fix_id: str) -> bool:
    """The result's row is settled (``results._settled``: never counted again)."""
    with session_scope(engine) as db:
        row = db.get(ChangeResultRecord, f"self_fix:{fix_id}")
        return json.loads(row.after_json or "{}").get("final") is True


def _git_spy(monkeypatch) -> list:
    asked: list = []
    real_g = B._g

    def spy_g(args, *a, **kw):
        asked.append(list(args))
        return real_g(args, *a, **kw)

    monkeypatch.setattr(B, "_g", spy_g)
    return asked


def test_the_versions_that_hold_a_fix_are_read_in_one_go_under_the_highest_tag(tmp_path, monkeypatch):
    """Every tagged version is known either way from ONE read under the
    highest tag (the commit itself, a picked copy, neither), so no version is
    asked one by one; a version with no tag in the folder is not known."""
    repo, _base, sha = _released(tmp_path)
    asked = _git_spy(monkeypatch)
    held = FP.Holding(str(repo), sha, ["1.0.0", "1.0.1", "1.1.0", "1.2.0", "1.3.0"])
    states = {v: held.state(v) for v in ("1.0.0", "1.0.1", "1.1.0", "1.2.0", "1.3.0")}
    assert states == {"1.0.0": FP.LACKS, "1.0.1": FP.LACKS, "1.1.0": FP.HOLDS, "1.2.0": FP.HOLDS,
                      "1.3.0": FP.UNKNOWN}, states
    assert held.asked == 0 and not [a for a in asked if a[0] == "cherry"], asked
    assert {a[0] for a in asked} <= {"tag", "rev-list"}, asked  # reads only: never a fetch
    # A fix of TWO commits (``sha``, then ``more``): a tag holding a copy of
    # the first only does not hold the fix (its last commit); one holding a
    # copy of the last does. Each is the highest tag of its own read.
    more = _commit_on(repo, "ij/fix2", sha, {"more.txt": b"more\n"}, "more")
    for tag, pick in (("v1.4.0", sha), ("v1.5.0", more)):
        git("switch", "-q", "-c", f"picked-{tag}", git("rev-parse", "v1.0.1", cwd=repo), cwd=repo)
        git("cherry-pick", "-x", pick, cwd=repo)
        git("tag", tag, "HEAD", cwd=repo)
        git("switch", "-q", "main", cwd=repo)
    for version, state in (("1.4.0", FP.LACKS), ("1.5.0", FP.HOLDS)):
        held = FP.Holding(str(repo), more, [version])
        assert (held.state(version), held.asked) == (state, 0), version


@pytest.mark.parametrize("later", [timedelta(hours=6), timedelta(days=3)])
def test_a_later_version_whose_tag_is_not_in_the_folder_is_never_said_to_lack_the_fix(tmp_path, engine,
                                                                                       monkeypatch, later):
    """Review 4: version 1.1.1 is built from main after the merge, but its tag
    has not reached the source folder. It is NOT KNOWN either way, never
    "a version without the fix": the count ends there and says so, never
    settles, and once the tag is there it counts the whole week."""
    repo, base, sha = _released(tmp_path)
    fix_id = _kept(engine, repo, base, sha)
    FP.note_version(engine, "1.1.0", at=T)
    _calls(engine, T - timedelta(days=2), 9, failed=5)
    _calls(engine, T + timedelta(hours=1), 5)
    FP.note_version(engine, "1.1.1", at=T + later)
    _calls(engine, T + timedelta(days=4), 7)
    asked = _git_spy(monkeypatch)
    win = FP.after_window(engine, str(repo), sha, made_at=T - timedelta(days=3))
    days = later // timedelta(days=1)
    assert (win.version, win.start, win.days, win.ended, win.upto) == ("1.1.0", T, days, M.ENDED_UNREAD, "1.1.1")
    # Its tag is not there: git is never asked about it.
    assert not [a for a in asked if any("1.1.1" in str(x) for x in a)], asked
    name, day = SF._name(TOOL), M.day_words(T)
    for at in (T + later + timedelta(days=2), T + timedelta(days=12)):
        got = _result(engine, fix_id, at)
        assert "without the fix" not in got["words"], got["words"]
        if days < 1:
            assert got["words"] == (f"Not enough time to tell yet: version 1.1.1 started within a day after version "
                                    f"1.1.0 was installed on {day}, and whether it contains the fix is not known "
                                    "yet."), got["words"]
            assert got["state"] == M.NOT_ENOUGH
        else:
            assert got["words"] == (f"In the 3 days after version 1.1.0 was installed on {day} (until version 1.1.1 "
                                    f"started; whether it contains the fix is not known yet), “{name}” failed 0 "
                                    "times in 5 uses. In the 3 days before, 5 times in 9."), got["words"]
        assert not _final(engine, fix_id)  # read again at the next count
    # The tag reaches the folder (the owner fetched): the next count reads
    # 1.1.1 as holding the fix, and counts the whole week.
    git("tag", "v1.1.1", "main", cwd=repo)
    got = _result(engine, fix_id, T + timedelta(days=13))
    assert got["words"] == (f"In the week after version 1.1.0 was installed on {day}, “{name}” failed 0 times in "
                            "12 uses. In the week before, 5 times in 9."), got["words"]
    assert (got["state"], got["verdict"]) == (M.READY, M.BETTER) and _final(engine, fix_id)


@pytest.mark.parametrize("why", ["past-the-cap", "answer-not-read"])
def test_a_version_past_the_cherry_cap_is_never_said_to_lack_the_fix(tmp_path, engine, monkeypatch, why):
    """Review 4: a version that is not under the highest tag is asked on its
    own with ``git cherry``; one past :data:`FP.COPIES_MAX` was never asked,
    and one whose answer could not be read was not answered, so either is
    not known either way, never "without the fix"."""
    repo, base, sha = _released(tmp_path)
    # v1.0.2: a release on a line of its own, without the fix; v1.0.1 is not
    # under its tag, so v1.0.1 is asked about one by one.
    side = _commit_on(repo, "side", base, {"side.txt": b"side work\n"}, "side work")
    git("tag", "v1.0.2", side, cwd=repo)
    fix_id = _kept(engine, repo, base, sha)
    FP.note_version(engine, "1.1.0", at=T)
    FP.note_version(engine, "1.0.1", at=T + timedelta(days=3))
    FP.note_version(engine, "1.0.2", at=T + timedelta(days=5))
    _calls(engine, T - timedelta(days=2), 9, failed=5)
    _calls(engine, T + timedelta(hours=1), 5)
    name, day = SF._name(TOOL), M.day_words(T)
    real_g = B._g
    if why == "past-the-cap":
        monkeypatch.setattr(FP, "COPIES_MAX", 0)
    else:
        def failing_cherry(args, *a, **kw):
            if args and args[0] == "cherry":
                return SimpleNamespace(ok=False, code=128, out="", err="fatal: bad revision", timed_out=False)
            return real_g(args, *a, **kw)

        monkeypatch.setattr(B, "_g", failing_cherry)
    win = FP.after_window(engine, str(repo), sha, made_at=T - timedelta(days=3))
    assert (win.days, win.ended, win.upto) == (3, M.ENDED_UNREAD, "1.0.1")
    got = _result(engine, fix_id, T + timedelta(days=5))
    assert got["words"] == (f"In the 3 days after version 1.1.0 was installed on {day} (until version 1.0.1 "
                            f"started; whether it contains the fix is not known yet), “{name}” failed 0 times in 5 "
                            "uses. In the 3 days before, 5 times in 9."), got["words"]
    assert not _final(engine, fix_id)
    # Asked and answered: 1.0.1 is KNOWN to lack it, and the count settles.
    monkeypatch.setattr(FP, "COPIES_MAX", 30)
    monkeypatch.setattr(B, "_g", real_g)
    got = _result(engine, fix_id, T + timedelta(days=6))
    assert got["words"] == (f"In the 3 days after version 1.1.0 was installed on {day} (until a version without the "
                            f"fix started), “{name}” failed 0 times in 5 uses. In the 3 days before, 5 times in 9."), \
        got["words"]
    assert _final(engine, fix_id)


@pytest.mark.parametrize("found", ["without", "with"])
def test_a_version_not_known_before_the_first_that_holds_it_keeps_the_fix_waiting(tmp_path, engine, found):
    """Review 4: version 1.0.5 started after the fix was made, before 1.1.0
    (which holds it), and its tag is not in the folder: it may hold the fix,
    so where the after side starts is not known and the result waits. Once
    its tag is there, the count starts at the first version that holds it."""
    repo, base, sha = _released(tmp_path)
    fix_id = _kept(engine, repo, base, sha)
    FP.note_version(engine, "1.0.5", at=T - timedelta(days=1))
    FP.note_version(engine, "1.1.0", at=T)
    _calls(engine, T + timedelta(hours=1), 6)
    assert FP.after_window(engine, str(repo), sha, made_at=T - timedelta(days=3)) is None
    waiting = _result(engine, fix_id, T + timedelta(days=3))
    assert waiting["state"] == M.WAITING and waiting["words"] == M.WAITS_FOR[M.KIND_SELF_FIX], waiting
    git("tag", "v1.0.5", git("rev-parse", "v1.0.1" if found == "without" else "main", cwd=repo), cwd=repo)
    win = FP.after_window(engine, str(repo), sha, made_at=T - timedelta(days=3))
    expected = ("1.1.0", T) if found == "without" else ("1.0.5", T - timedelta(days=1))
    assert (win.version, win.start, win.ended) == (*expected, M.ENDED_DAYS), win


def test_a_fix_that_may_be_making_things_worse_opens_its_coding_session(tmp_path, engine):
    """A counted fix can now read WORSE. It can't be undone here (it is
    taken out in the source folder), and its Open goes to the coding session
    that made it, never to Improvements, the page it is already on, where a
    kept fix is not listed (21-c review)."""
    from iron_jarvis.improve import undo_change as UC

    repo, base, sha = _released(tmp_path)
    fix_id = _kept(engine, repo, base, sha, thread="chat_fix_session")
    FP.note_version(engine, "1.1.0", at=T)
    _calls(engine, T - timedelta(days=6), 10, failed=1)
    _calls(engine, T + timedelta(hours=1), 10, failed=6)
    got = _result(engine, fix_id, T + timedelta(days=9))
    assert (got["verdict"], got["warning"]) == (M.WORSE, True), got
    session = {"href": "/chat?view=code&session=chat_fix_session", "label": R.OPEN_LABEL}
    assert got["home"] == session and got["cannot"] == {"words": UC.CANNOT, "home": session}, got
    assert got["undo"] is None and got["keep"] is not None
    # A row whose way back was kept before 21-c names no session: Chat › Code.
    with session_scope(engine) as db:
        row = db.get(ChangeResultRecord, f"self_fix:{fix_id}")
        row.undo_json = json.dumps({"way": "none", "why": ""})
        db.add(row)
        db.commit()
    older = next(r for r in R.page(engine, now=T + timedelta(days=9)) if r["id"] == f"self_fix:{fix_id}")
    assert older["home"] == {"href": "/chat?view=code", "label": R.OPEN_LABEL}, older


def _coding_session(engine, at: datetime, faults: "list[tuple[str, str, dict]]") -> None:
    """One coding session (Chat › Code) with ONE reply at ``at``; each of
    ``faults`` (``(tool, output, args)``) a failed call of a helper it ran,
    a minute apart (``agents/fix_request.gather`` reads them)."""
    from iron_jarvis.core.models import AgentRun, Session
    from iron_jarvis.harness import helpers as HELP

    thread = new_id("chat")
    stamp = lambda t: t.replace(tzinfo=timezone.utc).isoformat()  # noqa: E731
    with session_scope(engine) as db:
        db.add(ChatThreadRecord(id=thread, title="Fix the cart total", surface="build", messages_json=json.dumps([
            {"role": "user", "content": "Fix it", "at": stamp(at)},
            {"role": "assistant", "content": "Done.", "at": stamp(at + timedelta(minutes=30)),
             "route": {"provider": "claude-cli", "model": "claude-opus-5-5"}},
        ]), setup_json=json.dumps({"provider": "claude-cli"}), created_at=at, updated_at=at + timedelta(minutes=30)))
        if faults:
            helper = new_id("session")
            db.add(Session(id=helper, origin=HELP.HELPER_ORIGIN, agent_name="custom:worker", provider="custom",
                           model="m", trust="full", options_json=json.dumps({HELP.BUILD_SESSION_OPTION: thread}),
                           created_at=at + timedelta(minutes=1)))
            db.add(AgentRun(id=new_id("run"), session_id="chat", thread_id=thread, provider="claude-cli",
                            model="claude-opus-5-5", created_at=at, finished_at=at + timedelta(minutes=30)))
            for i, (tool, output, args) in enumerate(faults):
                db.add(ToolInvocation(session_id=helper, agent_run_id=helper, tool=tool, ok=False,
                                      args_json=json.dumps(args), output=output,
                                      created_at=at + timedelta(minutes=2 + i)))
        db.commit()


#: A command the shell could not find, in a helper of a coding session.
NOT_FOUND = ("shell", "exit 255\n[output]\n'head' is not recognized as an internal or external command,",
             {"command": "git log | head -5"})


def test_a_fix_for_a_problem_in_coding_sessions_counts_only_that_problem(tmp_path, engine):
    """The database side of a coding-session problem's count (21-c review):
    the coding sessions on each side and how often THAT problem (its key)
    came up there; another problem in the same days is not counted."""
    from iron_jarvis.agents import fix_request as FR

    repo, base, sha = _released(tmp_path)
    # The week before version 1.1.0 (T): 6 coding sessions, the problem 4
    # times in two of them.
    for i in range(6):
        _coding_session(engine, T - timedelta(days=6, hours=-12 * i), [NOT_FOUND] * {0: 3, 1: 1}.get(i, 0))
    # Since: 6 coding sessions, the problem never; ANOTHER problem (a fault
    # in Iron Jarvis's own code, in another tool) twice.
    other = (TOOL, FAULT, {"path": "a.pdf"})
    for i in range(6):
        _coding_session(engine, T + timedelta(hours=2 + 6 * i), [other, other] if i == 0 else [])
    (problem,) = [p for p in FR.gather(engine, days=7, now=T.replace(tzinfo=timezone.utc)).problems
                  if p.kind == "command_not_found"]
    key = SF._problem_key(problem)
    after = FR.gather(engine, days=7, now=(T + timedelta(days=7)).replace(tzinfo=timezone.utc)).problems
    assert [p.count for p in after if SF._problem_key(p) != key] == [2], after  # the other one is there
    fix_id = _kept(engine, repo, base, sha, source=SF.SOURCE_FIX_REQUEST, key=key, tool="")
    FP.note_version(engine, "1.1.0", at=T)
    got = _result(engine, fix_id, T + timedelta(days=3))
    assert got["words"] == (f"Since version 1.1.0 was installed on {M.day_words(T)}, this problem came up 0 times "
                            "in 6 coding sessions. In the week before, 4 times in 6."), got
    assert (got["before"]["n"], got["after"]["n"], got["verdict"]) == (6, 6, ""), got


def test_a_fix_built_for_a_note_counts_only_its_own_asks(tmp_path, engine):
    """The database side of a note's count (21-c review): the chat tasks on
    each side and the asks of THAT group with no way to do them; another
    group's asks in the same days are not counted."""
    from iron_jarvis.capability_search.miss_models import CapabilityMiss, MissGroup

    repo, base, sha = _released(tmp_path)
    own = MissGroup(title="send a fax", key="fax send", count=4, first_at=T - timedelta(days=6),
                    last_at=T - timedelta(days=3))
    other = MissGroup(title="print a label", key="label print", count=2, first_at=T + timedelta(days=1),
                      last_at=T + timedelta(days=2))
    stamp = lambda t: t.replace(tzinfo=timezone.utc).isoformat()  # noqa: E731
    with session_scope(engine) as db:
        db.add(own)
        db.add(other)
        db.commit()
        own_id, other_id = own.id, other.id
        for i in range(4):
            db.add(CapabilityMiss(words="send this as a fax", query="send fax", group_id=own_id,
                                  created_at=T - timedelta(days=6 - i)))
        for i in range(2):
            db.add(CapabilityMiss(words="print a label", query="print label", group_id=other_id,
                                  created_at=T + timedelta(days=1 + i)))
        for start in (T - timedelta(days=6), T + timedelta(hours=1)):
            for i in range(6):
                at = start + timedelta(hours=6 * i)
                db.add(ChatThreadRecord(title="t", created_at=at, updated_at=at + timedelta(minutes=3),
                                        messages_json=json.dumps([
                                            {"role": "user", "content": f"write the summary of report {i}",
                                             "at": stamp(at)},
                                            {"role": "assistant", "content": "Here it is.",
                                             "at": stamp(at + timedelta(seconds=20))}])))
        db.commit()
    fix_id = _kept(engine, repo, base, sha, source=SF.SOURCE_MISSING, key=SF.KEY_MISSING + own_id, tool="")
    FP.note_version(engine, "1.1.0", at=T)
    got = _result(engine, fix_id, T + timedelta(days=3))
    assert got["words"] == (f"Since version 1.1.0 was installed on {M.day_words(T)}, you asked for this 0 times "
                            "with no way to do it in 6 chat tasks. In the week before, 4 times in 6."), got
    assert (got["before"]["n"], got["after"]["n"], got["verdict"]) == (6, 6, ""), got


def test_too_little_use_on_a_side_gives_no_comparison():
    """Under five uses on either side: "Not enough", no verdict (D-18.1)."""
    def judged(before, after, now):
        c = M.self_fix_sides(before, after, source=SF.SOURCE_TOOL, thing="“reader”", version="1.1.0", start=T,
                             days=M.SELF_FIX_DAYS, ended=M.ENDED_DAYS)
        return M.judge(M.KIND_SELF_FIX, c, accepted_at=T, now=now)

    day = M.day_words(T)
    few = judged((9, 5), (3, 0), T + timedelta(days=2))
    assert (few.state, few.verdict) == (M.NOT_ENOUGH, "")
    assert few.words == f"Not enough uses yet: 3 of 5 since version 1.1.0 was installed on {day}."
    early = judged((2, 2), (9, 0), T + timedelta(days=9))
    assert (early.state, early.verdict) == (M.NOT_ENOUGH, "")
    assert early.words == f"Not enough earlier uses to compare: 2 of 5 in the week before version 1.1.0 was installed on {day}."
    worse = judged((10, 1), (10, 6), T + timedelta(days=9))
    assert (worse.state, worse.verdict) == (M.READY, M.WORSE)
    # A problem coding sessions ran into: how often, no verdict.
    c = M.self_fix_sides((6, 4), (7, 0), source=SF.SOURCE_FIX_REQUEST, thing="", version="1.1.0", start=T,
                         days=M.SELF_FIX_DAYS, ended=M.ENDED_DAYS)
    j = M.judge(M.KIND_SELF_FIX, c, accepted_at=T, now=T + timedelta(days=2))
    assert (j.state, j.verdict) == (M.READY, "")
    assert j.words == (f"Since version 1.1.0 was installed on {day}, this problem came up 0 times in 7 coding "
                       "sessions. In the week before, 4 times in 6.")


def test_a_row_an_older_version_called_not_measured_now_waits(tmp_path, engine):
    """18-c wrote ``not_measured`` for every kept fix; 21-c's count turns it
    into ``waiting`` (never a stale "nothing to count")."""
    repo, base, sha = _released(tmp_path)
    fix_id = _kept(engine, repo, base, sha)
    with session_scope(engine) as db:
        db.add(ChangeResultRecord(id=f"self_fix:{fix_id}", kind=M.KIND_SELF_FIX, ref=fix_id, target="Iron Jarvis",
                                  accepted_at=T - timedelta(days=2), state=M.NOT_MEASURED))
        db.commit()
    got = _result(engine, fix_id, T)
    assert got["state"] == M.WAITING and got["words"] == M.WAITS_FOR[M.KIND_SELF_FIX]
    with session_scope(engine) as db:
        assert db.get(ChangeResultRecord, f"self_fix:{fix_id}").state == M.WAITING
