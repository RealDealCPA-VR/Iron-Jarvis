"""H-35, part D (the 21-c validator, reproduced on v1.745.1): a fix's proof is
not fooled by a file its own test left behind, and only a real test failure
counts as red.

``improve/fix_proof`` runs a fix's test twice in Iron Jarvis's own copy of
the folder: at the fix, then on the code before it. ``git checkout --force
--detach <base>`` keeps UNTRACKED files, so a test that does not touch the fix
but makes a folder in its working directory passed at the fix and then failed
before it (the folder was already there): "fails on the code before the fix"
(``red_before`` True), a proof the fix never earned. The copy, and only the
copy, is cleaned between the two runs now (``git clean -ffdx`` inside it);
the owner's own folder is never cleaned.

pytest's exit codes 3 (internal error), 4 (usage error) and 5 (no tests
collected) are not a test that failed: pinned as never red (the validator's
break that read them as red stayed green).
"""

from __future__ import annotations

import sys
import time

import pytest

from iron_jarvis.improve import fix_proof as FP
from iron_jarvis.improve import self_fix as SF
from tests.test_next_leaps_21c_proof import (  # noqa: F401 (the engine fixture)
    FIXED,
    PY,
    _commit_on,
    _config,
    _copies,
    _facts,
    _ready,
    _source,
    engine,
)
from tests.test_build_git_v1375 import git

#: A test that never touches the fix: it only makes a folder where it runs.
#: Run twice in one working directory, the second run fails (the folder is
#: already there).
LEFTOVER_TEST = (b"import os\n\n\ndef test_makes_a_folder_where_it_runs():\n"
                 b"    os.mkdir('leftover-out')\n    with open(os.path.join('leftover-out', 'note.txt'), 'w') as f:\n"
                 b"        f.write('made by the test')\n")


def test_a_test_whose_only_effect_is_a_leftover_folder_is_not_red_before_the_fix(tmp_path, engine):
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/leftover", base, {"calc.py": FIXED, "tests/test_leftover.py": LEFTOVER_TEST},
                     "a fix whose test only leaves a folder")
    # The owner's own folder holds untracked work and an ignored file: the
    # copy is cleaned, never this folder.
    (repo / ".gitignore").write_bytes(b"scratch-ignored.txt\n")
    (repo / "my-notes.txt").write_bytes(b"an afternoon of work not yet committed\n")
    (repo / "scratch-ignored.txt").write_bytes(b"ignored but mine\n")
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is False and proof["why"] == "", proof
    assert SF.state_words("ready", _facts(engine, fix_id)).endswith(
        " The test it added or changed does not fail without the fix, so it may not test the problem.")
    assert (repo / "my-notes.txt").read_bytes() == b"an afternoon of work not yet committed\n"
    assert (repo / "scratch-ignored.txt").read_bytes() == b"ignored but mine\n"
    assert not (repo / "leftover-out").exists(), "the test ran in the copy, never in the owner's folder"
    assert _copies(repo) == []
    assert "proof-" not in git("worktree", "list", cwd=repo)


def test_the_copy_is_cleaned_between_the_two_runs_inside_the_copy_only():
    """The clean is git's own, run in the check's copy (its ``cwd``), with
    the guarded arguments, after the checkout of the code before the fix and
    before the fix's test files are brought over."""
    import inspect

    src = " ".join(inspect.getsource(FP._run_both).replace("\r\n", "\n").split())
    back = src.index('"checkout", "--force", "--detach", str(base)]')
    clean = src.index('B._g([*guard, "clean", "-ffdx"], copy,')
    brought = src.index('"--literal-pathspecs", "checkout", str(sha)')
    assert back < clean < brought, src


@pytest.mark.parametrize("code,outcome", [
    (0, FP.PASSED), (1, FP.FAILED), (2, FP.FAILED),
    (3, FP.NOT_RUN), (4, FP.NOT_RUN), (5, FP.NOT_RUN),
], ids=["passed", "tests failed", "could not collect", "internal error", "usage error", "no tests collected"])
def test_only_a_failed_or_uncollectable_test_is_red(tmp_path, code, outcome):
    """A real child (a one-line Python that exits with *code*, through
    ``core/procs`` as the proof's own runs), read by the proof's own
    reader."""
    got, exit_code = FP.run_tests([sys.executable, "-c", f"import sys; sys.exit({code})"], str(tmp_path), {},
                                  deadline=time.monotonic() + 60, clock=time.monotonic, stop=lambda: False)
    assert exit_code == code
    assert got == outcome, (code, got)
