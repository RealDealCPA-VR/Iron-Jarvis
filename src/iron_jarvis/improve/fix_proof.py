"""PROOF THAT A FIX TO IRON JARVIS IS REAL, AND THAT IT HELPED (next leaps
21-c, build-out plan R5.12, idea 21 "Jarvis fixes itself, and you approve
the change").

TWO PROOFS, each from Iron Jarvis's own records, never from a model's words:

1. THE TEST IT ADDED OR CHANGED FAILS ON THE CODE BEFORE THE FIX
   (:func:`prove_commit`). A
   fix whose night task ended with tests passed (21-b's ``ready``) has its
   test files run twice in Iron Jarvis's OWN copy of the folder
   (``harness/branches.proof_copy``: a detached copy at the fix's commit,
   no branch, no hook of the repository): first at the fix (they must pass
   there, else nothing is shown), then on the code its branch started from
   with only the fix's test files brought over (H-35: the copy is cleaned
   of whatever the first run left, ``git clean -ffdx`` in the copy only, so
   a file a test made is never read as the fix's proof). Failing there is
   ``red_before: true``; passing there is ``false`` (the test may not test
   the problem); anything else is ``null`` with the reason in words.

   Each run is ONE ``python -m pytest`` child (no workers: well under the
   plan's "at most 4"), started through ``core/procs.spawn`` in the
   background lane (below-normal priority, its own Job: :func:`core.procs.
   kill_tree` ends the whole tree), its output thrown away. Both runs share
   ONE bound, :data:`PROOF_S` (10 minutes), read on an injected clock; a
   proof past it is killed and says so. Emergency stop (``stop``) kills the
   child at once and nothing is recorded (it is tried again later). The
   copy is removed in a ``finally``. Only the project's own Python
   environment (``harness/main_env``: the source folder's ``.venv``,
   pointed at the copy's code) runs it; with none, it says so. A fix whose
   night task ran in the sealed room (29-a), or whose coding session cannot
   be read, is never run here (``self_fix.prove``: :data:`SEALED`,
   :data:`ROOM_UNKNOWN`): the room's promise holds for its code.

2. IT HELPED (:func:`after_window`, read by ``improve/results``): a kept fix
   is counted from the FIRST start, on this PC, of a version whose source
   holds its commit — the versions that ran are noted at start-up
   (:func:`note_version`, ``AppVersionRecord``), and whether a version holds
   the commit is read in the source folder (:class:`Holding`: ``git tag
   --contains <commit>``, and for a copy of the same change made by a rebase
   or a pick one ``git rev-list --cherry-mark`` under the highest tag, else
   ``git cherry``, at most :data:`COPIES_MAX` versions asked).
   A version KNOWN to lack it is NEVER counted as after: the after side ends
   where one starts (``ENDED_WITHOUT``). A version NOT KNOWN either way (its
   release tag is not in the source folder, git's answer could not be read,
   past the cap: :data:`UNKNOWN`) is never read as lacking it (21-c review
   4): it ends the after side as ``ENDED_UNREAD``, which never settles, so
   the next count reads it again; before the first version known to hold
   the fix, it keeps the result waiting. No source folder: not counted (fail
   closed; the result waits).

Nothing here merges, pushes or releases, and Iron Jarvis's own steps never
change the owner's own copy of the folder (its git runs only in the check's
copy, hooks off). The fix's TEST is a program a model wrote: it runs as the
owner, as it did in its night task, and could write anywhere they can. So
(21-c review) the source folder is read just before the first run and again
after the check (``harness/night_guard``, the night's own guard: its commit,
branches, files, git hooks and settings, and ``.venv`` packages) and a change
is said (``Proof.moved``). BLOCKING throughout: callers run it off the event
loop.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import new_id, utcnow
from . import metrics as M
from .models import AppVersionRecord

log = logging.getLogger(__name__)

#: The whole proof's bound: both test runs together (the plan: 10 minutes).
PROOF_S = 600.0
#: How often a running child is looked at (its own wait, never a sleep).
POLL_S = 0.5
#: The most test files one proof runs (a fix touches a few).
FILES_MAX = 40
#: The most version starts a fix's "which version holds it" read looks at.
VERSIONS_MAX = 1000

# What one run of the tests came to.
PASSED, FAILED, NOT_RUN, TIMED_OUT, STOPPED = "passed", "failed", "not_run", "timed_out", "stopped"

# Why a proof could not be shown (each ends the sentence
# ``self_fix.PROOF_UNKNOWN``).
NO_TEST = "it added or changed no test file"
NOT_PYTHON = "its test is not a Python test, the only kind this check runs"
NO_BASE = "the commit its branch started from is not known"
NO_PYTHON = "the source folder has no Python environment of its own to run it with"
UNTRUSTED = "the source folder's Python environment could not be pointed at the check's copy"
NO_COPY = "its own copy of the folder could not be made"
NOT_GREEN = "its test did not pass with the fix in its own copy of the folder"
TOO_LONG = "the check did not finish within 10 minutes, so it was stopped"
NOT_RUN_BEFORE = "its test could not be run on the code before the fix"
FAULT = "the check itself failed"
#: The test, run with the fix, changed its copy's link to the folder's
#: records (``.git``): Iron Jarvis's own git never runs there after it
#: (``sandbox/room.git_link_problem``), so the owner's folder is never moved.
LINK_CHANGED = "its test changed how its copy links to your folder, so nothing more was run there"
#: The fix's night task ran in the sealed room (29-a): its test is never run
#: on this PC by itself, outside the room.
SEALED = "its night task ran in the sealed room, and this check runs only on this PC"
#: Whether the night task ran in the sealed room could not be read (its
#: coding session is gone or unreadable): fail closed, nothing is run.
ROOM_UNKNOWN = "whether its night task ran in the sealed room could not be read"

#: pytest's own exit codes: 1 = tests failed, 2 = a test file could not be
#: collected (the code before the fix lacks what the test imports). Never 3
#: (pytest's internal error), 4 (a usage error) or 5 (no tests collected):
#: those say nothing about the fix (H-35 pins them as not red).
_RED = (1, 2)
#: A commit id as git writes it: nothing else reaches a git argument here.
_SHA = re.compile(r"[0-9a-fA-F]{7,64}")


def _is_sha(value: Any) -> bool:
    return bool(_SHA.fullmatch(str(value or "")))


@dataclass(frozen=True)
class Proof:
    """``red_before``: True (fails on the code before the fix), False (passes
    there too) or None (not shown: ``why``). ``stopped``: Emergency stop or
    a shutdown cut it off; nothing is recorded. ``moved`` (21-c review):
    what changed in the owner's source folder while the fix's test ran
    (``harness/night_guard``'s words; ``()`` nothing, or no test ran; None
    when the folder could not be read before or after)."""

    red_before: "bool | None"
    why: str = ""
    stopped: bool = False
    moved: "tuple[str, ...] | None" = ()


def _is_test_side(path: str) -> bool:
    from .self_fix import _TEST_DIRS

    parts = [p for p in str(path or "").replace("\\", "/").split("/") if p]
    return len(parts) >= 2 and any(p.lower() in _TEST_DIRS for p in parts[:-1])


def changed_test_side(main: str, base: str, sha: str) -> "tuple[list[str], list[str]] | None":
    """``(test files, test-side paths)`` the fix ADDED or CHANGED between its
    branch's start ``base`` and ``sha`` (``git diff --name-status``):
    the test files (``self_fix._is_test_file``) are what is run; every
    path under a test folder (a ``conftest.py``, a fixture) is brought over
    to the code before the fix with them. None when it cannot be read."""
    from ..harness import branches as B
    from .self_fix import _is_test_file

    got = B._g(["diff", "--name-status", "--no-renames", "-z", str(base), str(sha)], main, reads=True)
    if not got.ok:
        return None
    files: list[str] = []
    side: list[str] = []
    # ``-z``: status and path alternate, NUL-separated, the path as it is
    # (no quoting of an odd name, a newline in a name is not a new entry).
    fields = str(got.out or "").split("\0")
    for status, path in zip(fields[0::2], fields[1::2]):
        if status.strip().upper()[:1] not in ("A", "M", "T") or not path:
            continue
        if _is_test_side(path):
            side.append(path)
            if _is_test_file(path):
                files.append(path)
    return files, side


def proof_python(main: str, copy: str) -> tuple[str, Any, str]:
    """``(python, the environment found, why not)``: the source folder's own
    ``.venv`` (``harness/main_env.find``, its editable install pointed at the
    COPY's code). ``("", None, why)`` when there is none or it cannot be
    pointed at the copy. BLOCKING (stats)."""
    from ..harness.main_env import find

    found = find(main, copy, main, copy)
    if found is None or not found.venv_bin:
        return "", None, NO_PYTHON
    if found.untrusted:
        return "", None, UNTRUSTED
    exe = Path(found.venv_bin) / ("python.exe" if os.name == "nt" else "python")
    if not exe.exists():
        return "", None, NO_PYTHON
    return str(exe), found, ""


def proof_env(found: Any = None) -> dict[str, str]:
    """The child's environment: a Build session's (``sandbox/native.
    build_env``: no secret, no git pointed elsewhere, no stale bytecode)
    without any pytest or Python path setting of the daemon's own, then the
    source folder's environment in front (``MainEnv.apply``)."""
    from ..sandbox.native import build_env

    env = build_env()
    for name in list(env):
        up = name.upper()
        if up.startswith("PYTEST_") or up in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PYTHONSAFEPATH",
                                               "PYTHONSTARTUP", "PYTHONINSPECT"):
            env.pop(name, None)
    if found is not None:
        env = found.apply(env)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def proof_argv(python: str, copy: str, files: list[str]) -> list[str]:
    """ONE pytest process over the fix's test files: no workers (the
    project's own ``addopts`` are cleared, so none asks for any), no cache
    written, the copy as its root."""
    return [python, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider", "-o", "addopts=",
            f"--rootdir={copy}", *files]


def run_tests(argv: list[str], cwd: str, env: dict[str, str], *, deadline: float,
              clock: Callable[[], float], stop: Callable[[], bool]) -> tuple[str, "int | None"]:
    """Run ONE test child through ``core/procs`` (background lane, its own
    Job) until it ends, ``deadline`` passes on ``clock``, or ``stop()`` says
    so — then its whole tree is killed. ``(outcome, exit code)``. The Job is
    always released (nothing it started outlives the call)."""
    from ..core import procs

    if stop():
        return STOPPED, None
    proc = procs.spawn(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, background=True)
    try:
        while True:
            code = proc.poll()
            if code is not None:
                break
            if stop():
                procs.kill_tree(proc)
                return STOPPED, None
            if clock() >= deadline:
                procs.kill_tree(proc)
                return TIMED_OUT, None
            try:
                proc.wait(timeout=POLL_S)
            except subprocess.TimeoutExpired:
                pass
    except BaseException:
        procs.kill_tree(proc)
        raise
    finally:
        procs.release(proc)
    if code == 0:
        return PASSED, code
    if code in _RED:
        return FAILED, code
    return NOT_RUN, code


def prove_commit(main: str, base: str, sha: str, *, name: str, python: str = "",
                 clock: Callable[[], float] = time.monotonic, stop: Callable[[], bool] = lambda: False,
                 budget_s: float = PROOF_S) -> Proof:
    """The proof (the module docstring, part 1) for the fix at ``sha`` whose
    branch started at ``base``, in the source folder ``main``. ``python``:
    a given interpreter instead of the folder's own (a test). The WHOLE
    proof runs in ``core/procs``' background lane (21-c review): its git
    children too start below normal priority, not only the test child.
    BLOCKING; never raises."""
    from ..core import procs

    with procs.background_lane():
        return _prove_commit(main, base, sha, name=name, python=python, clock=clock, stop=stop,
                             budget_s=budget_s)


def _prove_commit(main: str, base: str, sha: str, *, name: str, python: str,
                  clock: Callable[[], float], stop: Callable[[], bool], budget_s: float) -> Proof:
    from ..harness import branches as B

    deadline = clock() + max(1.0, float(budget_s))
    if not _is_sha(base) or not _is_sha(sha):
        return Proof(None, NO_BASE)
    try:
        listed = changed_test_side(main, base, sha)
    except Exception:  # noqa: BLE001
        log.warning("fix proof: the fix's test files could not be read", exc_info=True)
        listed = None
    if listed is None:
        return Proof(None, FAULT)
    files, side = listed
    if not files:
        return Proof(None, NO_TEST)
    py_files = [f for f in files if f.lower().endswith(".py")][:FILES_MAX]
    if not py_files:
        return Proof(None, NOT_PYTHON)
    if stop():
        return Proof(None, stopped=True)
    # 21-c review: a copy an earlier check could not remove goes now.
    B.sweep_proof_copies(main)
    try:
        copy = B.proof_copy(main, sha, name)
    except B.GitRefused:
        return Proof(None, NO_COPY)
    except Exception:  # noqa: BLE001
        log.warning("fix proof: the check's copy could not be made", exc_info=True)
        return Proof(None, NO_COPY)
    watch: dict[str, Any] = {}
    try:
        got = _run_both(main, base, sha, copy, side, py_files, python=python, clock=clock, stop=stop,
                        deadline=deadline, watch=watch)
    except Exception:  # noqa: BLE001 — a step that raises is a failed check, said so
        log.warning("fix proof: the check failed", exc_info=True)
        got = Proof(None, FAULT)
    finally:
        B.drop_proof_copy(main, copy)
    if "before" in watch and not got.stopped:
        # 21-c review: the fix's test ran as a program on this PC, as it did
        # in its night task, and could write anywhere you can: the source
        # folder is read again (the night's own guard), and a change is said.
        from ..harness import night_guard as G

        moved = G.changes(watch["before"], G.snapshot(main, watch["venv"]))
        got = replace(got, moved=None if moved is None else tuple(moved))
    return got


def _run_both(main: str, base: str, sha: str, copy: Path, side: list[str], py_files: list[str], *,
              python: str, clock: Callable[[], float], stop: Callable[[], bool], deadline: float,
              watch: dict[str, Any]) -> Proof:
    """The two runs in the check's ``copy`` (the module docstring, part 1).
    ``watch`` gets the source folder's state (``harness/night_guard.
    snapshot``) just before the first test runs. RAISES (the caller says
    so)."""
    from ..harness import branches as B
    from ..harness import night_guard as G

    if python:
        exe, env, venv = python, proof_env(None), ""
    else:
        exe, found, why = proof_python(main, str(copy))
        if not exe:
            return Proof(None, why)
        env, venv = proof_env(found), str(getattr(found, "venv", "") or "")
    argv = proof_argv(exe, str(copy), py_files)
    watch.update(before=G.snapshot(main, venv), venv=venv)
    with_fix, _code = run_tests(argv, str(copy), env, deadline=deadline, clock=clock, stop=stop)
    if with_fix == STOPPED:
        return Proof(None, stopped=True)
    if with_fix == TIMED_OUT:
        return Proof(None, TOO_LONG)
    if with_fix != PASSED:
        return Proof(None, NOT_GREEN)
    # The test ran in the copy: its ``.git`` link must still be git's own
    # (a link pointed at the owner's folder would move ITS branch).
    from ..sandbox.room import git_link_problem

    if git_link_problem(copy):
        return Proof(None, LINK_CHANGED)
    guard = B._guarded()
    back = B._g([*guard, "checkout", "--force", "--detach", str(base)], copy, timeout=B.START_S)
    if not back.ok:
        return Proof(None, NO_COPY)
    # H-35 (part D): a checkout keeps UNTRACKED files, so whatever the first
    # run left in the copy (a folder its test made, a cache) would meet the
    # second run, and a test that never touches the fix could fail there for
    # that alone ("fails on the code before the fix"). The COPY is cleaned,
    # ignored files and nested repositories too; ``cwd`` is the copy, never
    # the owner's folder, and git removes a link, never what it points to.
    cleaned = B._g([*guard, "clean", "-ffdx"], copy, timeout=B.START_S)
    if not cleaned.ok:
        return Proof(None, NO_COPY)
    # The paths come from a commit a model wrote: read LITERALLY, never
    # as a pattern or a magic word that could reach code outside them.
    brought = B._g([*guard, "--literal-pathspecs", "checkout", str(sha), "--pathspec-from-file=-",
                    "--pathspec-file-nul"], copy, timeout=B.START_S, input="\0".join(side).encode("utf-8"))
    if not brought.ok:
        return Proof(None, NO_COPY)
    before, _code = run_tests(argv, str(copy), env, deadline=deadline, clock=clock, stop=stop)
    if before == STOPPED:
        return Proof(None, stopped=True)
    if before == TIMED_OUT:
        return Proof(None, TOO_LONG)
    if before == FAILED:
        return Proof(True)
    if before == PASSED:
        return Proof(False)
    return Proof(None, NOT_RUN_BEFORE)


# --------------------------------------------------------------------------- #
# the versions that ran, and which of them holds a fix
# --------------------------------------------------------------------------- #
def note_version(engine: Any, version: str, *, at: "datetime | None" = None) -> bool:
    """Start-up: note ``version`` as running from ``at`` when the last version
    noted is another one. True when a row was written. BLOCKING."""
    version = str(version or "").strip()
    if not version:
        return False
    moment = M.naive(at) or M.naive(utcnow())
    with session_scope(engine) as db:
        last = db.exec(select(AppVersionRecord).order_by(AppVersionRecord.first_at.desc()).limit(1)).first()  # type: ignore[attr-defined]
        if last is not None and last.version == version:
            return False
        db.add(AppVersionRecord(id=new_id("ver"), version=version, first_at=moment))
        db.commit()
        return True


def version_runs(engine: Any, *, since: "datetime | None" = None) -> list[tuple[str, datetime]]:
    """``[(version, first start)]`` oldest first, the ones that started at or
    after ``since``, at most :data:`VERSIONS_MAX`. BLOCKING."""
    floor = M.naive(since)
    with session_scope(engine) as db:
        q = select(AppVersionRecord.version, AppVersionRecord.first_at)
        if floor is not None:
            q = q.where(AppVersionRecord.first_at >= floor)  # type: ignore[operator]
        rows = db.exec(q.order_by(AppVersionRecord.first_at).limit(VERSIONS_MAX)).all()  # type: ignore[arg-type]
    return [(str(v), at) for v, at in ((v, M.naive(a)) for v, a in rows) if at is not None]


def _ask(args: list[str], folder: str) -> Any:
    from ..harness import branches as B

    got = B._g(args, folder, reads=True)
    if getattr(got, "timed_out", False):
        raise TimeoutError("git did not answer in time")
    return got


def _tag_versions(folder: str, args: list[str]) -> "set[str] | None":
    """The versions of the release tags (``v<version>``) ONE ``git tag
    <args> --list v*`` lists in the source folder; None when git's answer
    could not be read. RAISES as :func:`holding_versions`."""
    got = _ask(["tag", *args, "--list", "v*"], folder)
    if not got.ok:
        return None
    return {ln.strip()[1:] for ln in str(got.out or "").splitlines() if ln.strip().startswith("v")}


def holding_versions(folder: str, sha: str) -> set[str]:
    """The versions whose release tag (``v<version>``) has the commit ``sha``
    as an ancestor: ONE ``git tag --contains`` in the source folder. A commit
    git does not know there: none (fail closed). RAISES when the folder is
    gone or git did not answer in time."""
    if not Path(str(folder or "")).is_dir():
        raise LookupError("the source folder is not there")
    if not _is_sha(sha):
        return set()
    return _tag_versions(folder, ["--contains", str(sha)]) or set()


def _copy_of(folder: str, sha: str, version: str) -> "bool | None":
    """``git cherry v<version> <sha> <sha>^``: True when the tag holds a COPY
    of the change ``sha`` made (``-``), False when it does not (``+``), None
    when git's answer could not be read (no such tag, an unknown commit)."""
    if not _is_sha(sha):
        return None
    got = _ask(["cherry", f"refs/tags/v{version}", str(sha), f"{sha}^"], folder)
    lines = [ln.strip() for ln in str(got.out or "").splitlines() if ln.strip()]
    if not got.ok or len(lines) != 1 or lines[0][:2] not in ("- ", "+ "):
        return None
    return lines[0].startswith("- ")


def holds_a_copy(folder: str, sha: str, version: str) -> bool:
    """``v<version>`` holds a COPY of the change ``sha`` made (a rebase or a
    pick gives it another commit): ``git cherry v<version> <sha> <sha>^``
    marks it ``-``. RAISES as :func:`holding_versions`."""
    return _copy_of(folder, sha, version) is True


#: The most versions one count asks ``git cherry`` about for one fix, one
#: by one (after the one read of every tag under the highest, below).
COPIES_MAX = 30
#: The most copies of one change whose tags are read (a change is copied
#: once or twice: a rebase, a pick).
COPY_IDS_MAX = 10


def contains(folder: str, sha: str, version: str) -> bool:
    """Does the source of ``version`` hold the commit ``sha`` (or a copy of
    its change)? RAISES as :func:`holding_versions`."""
    return version in holding_versions(folder, sha) or holds_a_copy(folder, sha, version)


#: What the source of one version that ran is known to hold
#: (:class:`Holding`): the fix (its commit or a copy of its change), NOT the
#: fix (its release tag is in the source folder and holds neither), or NOT
#: KNOWN (its tag is not in the source folder, git's answer could not be
#: read, or it was past :data:`COPIES_MAX`). Not known is never read as
#: either (21-c review 4).
HOLDS, LACKS, UNKNOWN = "holds", "lacks", "unknown"


def _order(version: str) -> tuple[int, ...]:
    return tuple(int(p) if p.isdigit() else -1 for p in re.split(r"[.+-]", str(version)))


class Holding:
    """Which versions hold the fix ``sha``, read in the source ``folder`` for
    ONE count (``versions``: the ones that ran). ``git tag --contains`` (the
    commit itself) and ``git tag --list`` (which tags are there) once; then,
    for the tagged versions that do not hold the commit, ONE ``git rev-list
    --cherry-mark`` from the highest one's tag finds every copy of the change
    under it (a rebase or a pick), and ``git tag --merged`` / ``--contains``
    say which tags hold one: a version under that tag is then known either
    way. Any other is asked with ``git cherry``, at most :data:`COPIES_MAX`.
    RAISES when the folder is gone or git did not answer in time."""

    def __init__(self, folder: str, sha: str, versions: "list[str]") -> None:
        if not Path(str(folder or "")).is_dir():
            raise LookupError("the source folder is not there")
        self.folder, self.sha = str(folder), str(sha)
        self.copies: "dict[str, bool | None]" = {}
        self.asked = 0
        ok = _is_sha(sha)
        self.holders = _tag_versions(self.folder, ["--contains", self.sha]) if ok else None
        self.tags = _tag_versions(self.folder, []) if ok else None
        if self.holders is not None and self.tags is not None:
            rest = [v for v in dict.fromkeys(versions) if v in self.tags and v not in self.holders]
            if rest:
                self._read_under(max(rest, key=_order))

    def _read_under(self, tip: str) -> None:
        under = _tag_versions(self.folder, ["--merged", f"refs/tags/v{tip}"])
        if under is None:
            return
        got = _ask(["rev-list", "--cherry-mark", "--left-only", "--no-merges", f"refs/tags/v{tip}...{self.sha}",
                    f"^{self.sha}^"], self.folder)
        if not got.ok:
            return
        ids = [ln.strip()[1:] for ln in str(got.out or "").splitlines() if ln.strip().startswith("=")]
        if len(ids) > COPY_IDS_MAX or not all(_is_sha(c) for c in ids):
            return
        held: set[str] = set()
        for c in ids:
            tags = _tag_versions(self.folder, ["--contains", c])
            if tags is None:
                return
            held |= tags
        # Every copy reachable from the tip was marked ``=``, so a tag under
        # it that holds no copy commit holds none at all; a tag that holds
        # one (under the tip or not) holds the change.
        self.copies.update({v: v in held for v in under | held})

    def state(self, version: str) -> str:
        """:data:`HOLDS`, :data:`LACKS` or :data:`UNKNOWN`."""
        if self.holders is None or self.tags is None:
            return UNKNOWN
        if version in self.holders:
            return HOLDS
        if version not in self.tags:
            return UNKNOWN  # its release tag is not in the source folder (yet)
        if version not in self.copies:
            if self.asked >= COPIES_MAX:
                return UNKNOWN  # not asked: not known
            self.asked += 1
            self.copies[version] = _copy_of(self.folder, self.sha, version)
        got = self.copies[version]
        return UNKNOWN if got is None else (HOLDS if got else LACKS)


@dataclass(frozen=True)
class Window:
    """Where a kept fix is counted: from ``start`` (the first start of
    ``version``, which holds it) for ``days`` whole days, ended by the days
    (``M.ENDED_DAYS``), by the start of a version KNOWN to lack it
    (``M.ENDED_WITHOUT``) or by the start of one not known either way
    (``M.ENDED_UNREAD``: never final). ``upto``: the version that ended it."""

    version: str
    start: datetime
    days: int
    ended: str
    upto: str = ""

    @property
    def end(self) -> datetime:
        return self.start + timedelta(days=self.days)


def after_window(engine: Any, folder: str, sha: str, *, made_at: Any) -> "Window | None":
    """The kept fix's after side (the module docstring, part 2), or None
    while no version that holds it has started here, and while a version
    that started before the first one known to hold it is not known either
    way (where its after side starts is not known: the result waits). Only
    versions that started after the fix was made are looked at (one from
    before cannot hold a commit made later). RAISES when the source folder
    cannot be read."""
    if not _is_sha(sha):
        return None
    runs = version_runs(engine, since=made_at)
    if not runs:
        return None
    held = Holding(folder, sha, [v for v, _at in runs])
    for i, (version, start) in enumerate(runs):
        state = held.state(version)
        if state == UNKNOWN:
            return None  # it may hold the fix: the after side may start here
        if state == LACKS:
            continue
        end, ended, upto = start + timedelta(days=M.SELF_FIX_DAYS), M.ENDED_DAYS, ""
        for later, at in runs[i + 1:]:
            if at >= end:
                break
            got = held.state(later)
            if got != HOLDS:
                end, upto = at, later
                ended = M.ENDED_WITHOUT if got == LACKS else M.ENDED_UNREAD
                break
        days = M.SELF_FIX_DAYS if ended == M.ENDED_DAYS else int((end - start) // timedelta(days=1))
        return Window(version, start, max(0, days), ended, upto)
    return None


__all__ = [
    "FAILED", "LINK_CHANGED", "NOT_RUN", "PASSED", "POLL_S", "PROOF_S", "Proof", "ROOM_UNKNOWN", "SEALED", "STOPPED", "TIMED_OUT",
    "COPIES_MAX", "COPY_IDS_MAX", "HOLDS", "Holding", "LACKS", "UNKNOWN", "Window", "after_window",
    "changed_test_side", "contains", "holding_versions", "holds_a_copy", "note_version", "proof_env", "proof_python", "prove_commit", "run_tests",
    "proof_argv", "version_runs",
]
