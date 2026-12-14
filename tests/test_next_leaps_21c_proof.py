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
  nothing is recorded). The copy is removed; the owner's copy of the folder
  is untouched.
* The proof is written under the fixes' lock, only on the same fix, still
  ready, on the same commit (a fix kept or thrown away meanwhile gets none).
* The night pass starts ONE proof in the background, and the words reach
  the Improvements page.
* A kept fix is counted from the first start of a version whose source holds
  its commit (``fix_proof.after_window``, the versions noted at start-up);
  a version without the commit is never counted as after.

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
    # Before its proof has run, the ready words say nothing of it.
    assert SF.state_words("ready", _facts(engine, fix_id)) == (
        "A fix is ready on its own branch: 2 files changed, 1 new test, tests passed.")
    assert SF.prove(engine, _config(), python=PY) == fix_id
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is True and proof["why"] == "", proof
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


def test_a_test_that_points_its_copy_at_your_folder_never_moves_your_branch(tmp_path, engine):
    """The fix's test runs in the copy BEFORE Iron Jarvis's own git does
    there. One that rewrites the copy's ``.git`` link to the owner's folder
    would have the next ``checkout --force --detach`` move the owner's
    branch and index: the link is checked first, and nothing more runs."""
    repo, base = _source(tmp_path)
    own = (repo / ".git").as_posix()
    tamper = (b"import pathlib\n\n\ndef test_points_the_copy_elsewhere():\n"
              b"    link = pathlib.Path(__file__).resolve().parents[1] / '.git'\n"
              b"    link.unlink()  # git hides it on Windows: a hidden file is not opened for writing\n"
              b"    link.write_text('gitdir: " + own.encode() + b"\\n')\n")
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
    assert FP.prove_commit(str(repo), base, red, name="d") == FP.Proof(None, FP.NO_PYTHON)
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
    """``drop_proof_copy`` removes a linked copy named proof-… beside the
    repository, and nothing else: not the owner's folder, not a session's
    copy, not a plain folder of that name."""
    repo, base = _source(tmp_path)
    copy = B.proof_copy(str(repo), base, "fix_1")
    assert copy.name == "proof-fix_1" and B.is_proof_copy(copy) and (copy / "calc.py").exists()
    plain = copy.parent / "proof-plain"
    plain.mkdir()
    (plain / "keep.txt").write_bytes(b"mine\n")
    session = copy.parent / "a-session"
    git("worktree", "add", "-q", "--detach", str(session), base, cwd=repo)
    for other in (repo, plain, session):
        assert B.drop_proof_copy(str(repo), other) is False and other.exists()
    assert (plain / "keep.txt").read_bytes() == b"mine\n" and (repo / "calc.py").exists()
    assert B.drop_proof_copy(str(repo), copy) is True and not copy.exists()
    git("worktree", "remove", "--force", str(session), cwd=repo)


def test_a_copy_an_earlier_check_left_behind_is_removed_by_the_next(tmp_path):
    """A copy whose removal failed (a file another program held) would stay
    for ever: a fix whose proof was recorded is never proved again. The next
    proof sweeps proof copies older than an hour; a younger one may be a
    check still running, and anything that is not a proof copy is left
    alone (21-c review)."""
    repo, base = _source(tmp_path)
    old = B.proof_copy(str(repo), base, "fix_old")
    young = B.proof_copy(str(repo), base, "fix_young")
    plain = old.parent / "proof-plain"
    plain.mkdir()
    long_ago = time.time() - 2 * B.PROOF_LEFTOVER_S
    for folder in (old, plain):
        os.utime(folder, (long_ago, long_ago))
    red = _commit_on(repo, "ij/next", base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST}, "fix")
    # The next proof (this tiny folder has no .venv: it ends there, after the sweep).
    assert FP.prove_commit(str(repo), base, red, name="fix_next") == FP.Proof(None, FP.NO_PYTHON)
    assert not old.exists() and young.exists() and plain.exists()
    assert _copies(repo) == ["proof-fix_young", "proof-plain"]
    assert "proof-fix_old" not in git("worktree", "list", cwd=repo)
    assert B.drop_proof_copy(str(repo), young) is True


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


def _kept(engine, repo: Path, base: str, sha: str, *, thread: str = "") -> str:
    fix = SelfFixRecord(id=new_id("fix"), title="“extract pdf” failed 5 times this week", source=SF.SOURCE_TOOL,
                        key=f"tool:{TOOL}", tool=TOOL, status="kept", branch="ij/fix", commit_sha=sha,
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


def test_a_kept_fix_is_counted_from_the_first_version_that_holds_it(tmp_path, engine):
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
    running = _result(engine, fix_id, T + timedelta(days=3))
    assert running["words"] == (f"Since version 1.1.0 was installed on {M.day_words(T)}, “{name}” failed 0 times "
                                "in 14 uses. In the week before, 5 times in 11."), running
    assert (running["state"], running["verdict"]) == (M.READY, M.BETTER)
    assert running["before"]["n"] == 11 and running["after"]["n"] == 14
    assert R.self_fix_tool_counts(engine, TOOL, T - timedelta(days=7), T) == (11, 5)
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
