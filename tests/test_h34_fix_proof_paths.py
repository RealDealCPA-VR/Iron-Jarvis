"""H-34 part C (21-c's open lines): what a fix brings over to the code before
it, pinned with a break that goes red.

21-c checks a ready fix's test on the code before the fix
(``improve/fix_proof.prove_commit``): its test files and every other path
the fix added or changed under a test folder (a ``conftest.py``, a fixture,
a data file) are brought over to that code, read LITERALLY (``git
--literal-pathspecs checkout <commit> --pathspec-from-file``) from the list
``git diff -z`` gave. Its rules entry said two of these had no test that
fails when they are cut:

* a ``conftest.py`` with a fixture the fix's new test uses: brought over,
  so a test that passes without the fix says so ("does not fail without the
  fix"), never "fails on the code before the fix" because its fixture was
  missing there;
* the literal read: a path a model's commit holds may read as a PATTERN
  (``calc.p[y/tests/]`` is a path under a test folder, and as a pattern it
  also names ``calc.py``, the fix itself), or hold a newline (one path,
  never two, and never git's quoted spelling of it).

Every repository is a tiny one made in the test's own folder; the only
child is one ``python -m pytest`` of a two-line test, as 21-c's own tests.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from iron_jarvis.improve import fix_proof as FP
from iron_jarvis.improve import self_fix as SF
from tests.test_build_git_v1375 import git
from tests.test_next_leaps_21c_proof import (  # noqa: F401 — engine is a fixture
    FIXED,
    PY,
    RED_TEST,
    _commit_on,
    _config,
    _facts,
    _ready,
    _source,
    engine,
)

#: A fixture the fix adds, and a new test that uses it and passes whatever
#: the code (it tests nothing of the fix).
CONFTEST = b"import pytest\n\n\n@pytest.fixture\ndef pair():\n    return (2, 3)\n"
PAIR_TEST = b"def test_pair(pair):\n    assert pair == (2, 3)\n"
#: A path under a test folder (``tests`` is one of its folders) that, read as
#: a pattern, ALSO names ``calc.py``: ``[y/tests/]`` is one character of
#: "y/tes". A file named "]" in a folder named "calc.p[y" may exist on
#: Windows and on Linux alike.
PATTERN_PATH = "calc.p[y/tests/]"


def test_a_conftest_the_fix_adds_is_brought_over_so_a_test_that_always_passes_says_so(tmp_path, engine):
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/fixture", base,
                     {"calc.py": FIXED, "tests/conftest.py": CONFTEST, "tests/test_pair.py": PAIR_TEST},
                     "a fix whose test uses a fixture it adds")
    # The conftest is brought over beside the test file, but never run as one.
    assert FP.changed_test_side(str(repo), base, sha) == (
        ["tests/test_pair.py"], ["tests/conftest.py", "tests/test_pair.py"])
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    facts = _facts(engine, fix_id)
    assert facts["proof"]["red_before"] is False and facts["proof"]["why"] == "", facts
    assert SF.state_words("ready", facts).endswith(" " + SF.PROOF_GREEN), SF.state_words("ready", facts)


def test_a_path_that_reads_as_a_pattern_brings_over_only_itself(tmp_path, engine):
    """Read as a pattern, the odd path would bring the FIX over too (its
    ``calc.py``), and the test would pass on the code "before" the fix."""
    repo, base = _source(tmp_path)
    sha = _commit_on(repo, "ij/odd", base,
                     {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST, PATTERN_PATH: b"a stray file\n"},
                     "a fix with an odd path")
    files, side = FP.changed_test_side(str(repo), base, sha)
    assert files == ["tests/test_calc_new.py"] and PATTERN_PATH in side, side
    assert "calc.py" not in side
    fix_id = _ready(engine, repo, base, sha)
    assert SF.prove(engine, _config(), python=PY) == fix_id
    proof = _facts(engine, fix_id)["proof"]
    assert proof["red_before"] is True and proof["why"] == "", proof


def _commit_paths(repo: Path, base: str, files: dict[str, bytes]) -> str:
    """A commit on ``base`` holding ``files`` made with git's own plumbing
    (a path no file system here may hold, such as one with a newline, is
    still a path git can commit); the checkout and its index are left as
    they were."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0",
           "GIT_INDEX_FILE": str(repo / ".git" / "h34-index")}

    def run(*args: str, data: bytes | None = None) -> str:
        r = subprocess.run(["git", "-c", "core.protectNTFS=false", *args], cwd=str(repo), env=env,
                           input=data, capture_output=True)
        assert r.returncode == 0, (args, r.stderr.decode("utf-8", "replace"))
        return r.stdout.decode("utf-8").strip()

    run("read-tree", base)
    for path, body in files.items():
        blob = run("hash-object", "-w", "--stdin", data=body)
        run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
    tree = run("write-tree")
    sha = run("commit-tree", tree, "-p", base, "-m", "a fix with a path that holds a newline")
    (repo / ".git" / "h34-index").unlink()
    return sha


def test_a_test_side_path_with_a_newline_is_one_path_spelled_as_it_is(tmp_path):
    """``git diff -z``: a path holding a newline is ONE path, never two and
    never git's quoted spelling ("tests/data/two\\nlines.txt" in quotes),
    which would bring nothing over (or another file) on the code before the
    fix."""
    repo, base = _source(tmp_path)
    odd = "tests/data/two\nlines.txt"
    sha = _commit_paths(repo, base, {"calc.py": FIXED, "tests/test_calc_new.py": RED_TEST, odd: b"data\n"})
    assert git("status", "--porcelain", cwd=repo) == ""  # the checkout is untouched
    assert FP.changed_test_side(str(repo), base, sha) == (
        ["tests/test_calc_new.py"], [odd, "tests/test_calc_new.py"])
