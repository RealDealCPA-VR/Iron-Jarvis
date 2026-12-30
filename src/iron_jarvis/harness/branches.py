"""A Build session on its OWN git branch (v1.375.0, IJ harness part 2 Phase 4).

The user's decisions (``docs/IJ-HARNESS-PLAN-2.md``, decisions 1–3, final):

1. When the folder a NEW session works in is inside a git repository, the
   session works on its own branch ``ij/<short-name>`` in a separate git
   WORKTREE by default; New session has a switch to work in the folder
   directly (exactly the old behaviour). A folder that is not in a git
   repository works exactly as before (nothing here runs for it but one
   ``git rev-parse``).
2. Worktrees live BESIDE the repository:
   ``<repo-parent>/<repo>.ij-worktrees/<short-name>`` — never inside it, so
   they never show as changes there.
3. Finishing: **Create PR** (GitHub CLI installed and signed in; otherwise
   the compare link), **Merge into <base>** (a normal merge — never a force
   push, never a rewrite of the base branch, never a deleted branch) and
   **Discard** (the worktree folder MOVES to ``<home>/trash/<stamp>/``,
   git forgets that worktree (only it), and the BRANCH STAYS until the user
   deletes it).

THE FACTS (:func:`clean_git_record`) live on the session's setup under
``git`` — the repository, the folder the user picked (``checkout``), the
worktree, the branch, its base and the base commit at the start — written
ONLY by the /build routes (the v1.367.0/v1.368.0 rule; a PATCH or a chat PUT
cannot forge them). The session's working folder (``setup.workspace_dir``)
IS the worktree (or its copy of the folder the user picked inside it).

EVERY git and gh call goes through ``git.integration.run_git`` /
``core.procs`` (its own Job, bounded, the tree killed on a timeout that says
so in words), with ``GIT_TERMINAL_PROMPT=0`` — nothing waits on a password
typed into a terminal nobody sees. Every function here is BLOCKING: the
routes hop them off the event loop. Technical output never reaches a
sentence: it rides ``details``, masked (``detections.redact.mask`` — a
remote address can carry a token).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import time
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ..core.ids import utcnow
from ..git.integration import (
    GitError,
    GitSession,
    default_identity,
    git_env,
    has_identity,
    run_git,
)

log = logging.getLogger(__name__)

#: Every session branch starts with this (the user's decision 1).
BRANCH_PREFIX = "ij/"
#: The folder beside the repository that holds its session worktrees.
WORKTREES_SUFFIX = ".ij-worktrees"
#: The setup key the facts live under.
SETUP_KEY = "git"

#: Bounds, each said in words when it runs out.
QUICK_S = 30.0  # a read: status, diff, a ref
START_S = 300.0  # making a worktree of a big repository
PUSH_S = 120.0  # a push (a sign-in window may be waiting on the user)
GH_S = 60.0  # one GitHub CLI call
GH_AUTH_S = 20.0  # gh auth status
#: How long "is gh signed in" is remembered (it makes a network call).
GH_AUTH_TTL_S = 60.0

#: The branch view's bounds (the Changes pane's own, routes/chat_changes).
MAX_FILES = 50
READ_CAP = 1_000_000
DIFF_CAP = 200_000
#: What a commit-message draft is shown of the change, at most.
DRAFT_DIFF_CHARS = 12_000
#: A commit message, at most (the box's limit too).
MAX_MESSAGE_CHARS = 5_000
#: A pull request's title / body, at most.
MAX_TITLE_CHARS = 250
MAX_BODY_CHARS = 20_000

NO_GIT = "Git is not installed on this PC, so sessions work in the folder directly."
NOT_A_REPO = "This folder is not in a git repository, so the session works in it directly."
NO_COMMITS = (
    "This repository has no commits yet, so a branch cannot start from it. Make a first "
    "commit, or work in the folder directly."
)
DRIVE_ROOT = (
    "This repository is at the top of a drive, so there is no folder beside it for the "
    "session's branch. Work in the folder directly."
)
BARE_REPO = "This is a bare repository with no files to work on. Work in the folder directly."
SUBMODULE = (
    "This folder is inside a git submodule, so a branch for it would sit inside the repository "
    "that holds it. Work in the folder directly."
)
NO_BRANCH = "This session works in its folder directly; it has no branch of its own."
GONE = "This session's worktree is gone (discarded or removed), so there is nothing to do here."
DETACHED_BASE = (
    "This session started from a commit, not from a branch, so there is no branch to merge "
    "into or open a pull request against."
)
NOTHING_TO_COMMIT = "Nothing to commit: the branch has no changes that are not committed yet."
EMPTY_MESSAGE = "Write a commit message first."
NO_REMOTE = "This repository has no remote to push to. Add one with git, then push again."
NOTHING_TO_MERGE = "Nothing to merge: {base} already has everything on this branch."
UNCOMMITTED_BEFORE_MERGE = (
    "This branch has changes that are not committed yet. Commit them first, or they would "
    "not be part of the merge. Nothing was merged."
)
NOT_A_WORKTREE = "That folder does not look like this session's worktree, so it was left alone."

#: git's own words in a push refusal that means "the remote moved".
_REJECTED_RX = re.compile(r"\[rejected\]|non-fast-forward|fetch first|stale info", re.I)
#: … and in one that means "the remote would not let you in".
_AUTH_RX = re.compile(
    r"authentication failed|could not read username|permission denied|access denied|"
    r"403|401|terminal prompts disabled|could not read from remote",
    re.I,
)


class GitRefused(Exception):
    """A git action refused or failed, in ONE plain sentence. ``status`` is the
    HTTP status a route answers with; ``details`` is git's own output, already
    masked (the screen folds it under Details)."""

    def __init__(self, message: str, status: int = 409, details: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.details = details


# --------------------------------------------------------------------------- #
# tools on PATH
# --------------------------------------------------------------------------- #


def git_path() -> str | None:
    """Where ``git`` is on PATH (the frozen app inherits the desktop's), or
    None — then sessions work in their folder directly."""
    return shutil.which("git")


def gh_path() -> str | None:
    """Where the GitHub CLI (``gh``) is on PATH, or None — then Create PR
    offers the compare link instead."""
    return shutil.which("gh")


def _masked(text: str, cap: int = 4_000) -> str:
    """Technical output for Details: masked (a remote address can carry a
    token), trimmed, never in a sentence."""
    from ..detections.redact import mask

    out = str(mask(str(text or "").strip()))
    return out if len(out) <= cap else out[:cap] + "\n[…]"


def _g(args: list[str], cwd: Any, *, timeout: float = QUICK_S, reads: bool = False,
       identity: bool = False, input: "bytes | None" = None) -> Any:
    """One git call of a Build session: :func:`git_env` (no terminal prompt;
    ``GIT_OPTIONAL_LOCKS=0`` for a read, so a status never takes the index
    lock of a checkout the user works in), UTF-8 output, the user's own
    identity unless ``identity``. In a SEALED copy (29-a,
    ``sandbox/room.sealed_copy``) every call is a guarded one: hooks off, no
    file system monitor, never into a repository the room made inside it."""
    env = git_env({"GIT_OPTIONAL_LOCKS": "0"} if reads else None)
    return run_git(["-c", "core.quotepath=off", *_sealed_args(cwd), *args], Path(cwd), timeout=timeout, env=env,
                   identity=identity, input=input, encoding="utf-8")


def _sealed_args(cwd: Any) -> list[str]:
    # 29-f: a FENCED copy's git is guarded the same way (``room.guarded_copy``).
    from ..sandbox.room import guarded_copy, host_git_args

    return host_git_args() if guarded_copy(cwd) else []


def _timed_out_words(what: str, seconds: float) -> str:
    mins = int(seconds // 60)
    span = f"{mins} minute{'s' if mins != 1 else ''}" if mins >= 1 else f"{int(seconds)} seconds"
    return f"{what} did not finish within {span}, so it was stopped."


# --------------------------------------------------------------------------- #
# the session's facts (the setup whitelist)
# --------------------------------------------------------------------------- #

#: The keys of ``setup.git`` — the facts at the start, then what happened.
GIT_KEYS: tuple[str, ...] = (
    "repo", "checkout", "main", "worktree", "branch", "base", "base_commit", "name",
    "created_at", "remote", "pushed_at", "pr_url", "pr_number", "merged_at",
    "merged_into", "merge_commit", "removed_at", "trash",
    # 25-a: the merge commit a Merge all's Undo reversed (``landing.merge_reversed``).
    "merge_reversed",
    # Next leaps 11-b: the paired phone a Push, an Open a pull request or a
    # Merge was pressed on (its name; emptied by the same press made on the
    # PC). ``phone/presses``.
    "pushed_on", "pr_on", "merged_on",
)


def clean_git_record(raw: Any) -> "dict[str, str] | None":
    """``setup.git`` as stored: only :data:`GIT_KEYS`, strings, bounded — and
    nothing at all unless it names a worktree, a repository and an ``ij/``
    branch (the whitelist of ``routes/chat._clean_setup``)."""
    if not isinstance(raw, dict):
        return None
    out: dict[str, str] = {}
    for key in GIT_KEYS:
        v = raw.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and key == "pr_number":
            v = str(int(v))
        if isinstance(v, str) and v.strip():
            out[key] = v.strip()[:1000]
    if not out.get("worktree") or not out.get("repo") or not str(out.get("branch", "")).startswith(BRANCH_PREFIX):
        return None
    return out


def facts_of(setup: Any) -> "dict[str, str] | None":
    """The session's git facts (``setup.git``), or None for a session that
    works in its folder directly."""
    if not isinstance(setup, dict):
        return None
    return clean_git_record(setup.get(SETUP_KEY))


def view(facts: "dict[str, str] | None") -> "dict[str, Any] | None":
    """What a session's view says about its branch (``git`` on
    ``GET /build/sessions/{id}``), or None. No git call."""
    if not facts:
        return None
    return {
        "branch": facts.get("branch", ""),
        "base": facts.get("base", ""),
        "base_commit": facts.get("base_commit", "")[:12],
        "worktree": facts.get("worktree", ""),
        "checkout": facts.get("checkout", ""),
        "repo": facts.get("repo", ""),
        "merged": bool(facts.get("merged_at")),
        "merged_into": facts.get("merged_into", ""),
        "removed": bool(facts.get("removed_at")),
        "pr_url": facts.get("pr_url", ""),
        # Next leaps 11-b: "Pushed, pressed on Pocket." (``phone/presses``).
        "pressed": _pressed_lines(facts),
    }


def _pressed_lines(facts: "dict[str, str] | None") -> list[str]:
    from ..phone.presses import pressed_lines

    return pressed_lines(facts)


# --------------------------------------------------------------------------- #
# the folder: is it in a repository, and where would its worktrees go
# --------------------------------------------------------------------------- #


def _norm(path: str) -> str:
    """git prints ``C:/Users/…`` on Windows; this app stores ``C:\\Users\\…``."""
    try:
        return os.path.normpath(str(path).strip())
    except (TypeError, ValueError):
        return str(path or "").strip()


def _main_checkout(root: str) -> "tuple[str, bool]":
    """The repository's MAIN working tree (the first entry of ``git worktree
    list``) and whether it is bare. A pick inside a linked worktree still
    gets its session worktree beside the main one."""
    got = _g(["worktree", "list", "--porcelain"], root, reads=True)
    if not got.ok:
        return root, False
    first, bare = "", False
    for line in got.out.splitlines():
        if line.startswith("worktree ") and not first:
            first = _norm(line[len("worktree "):])
        elif first and line.strip() == "bare":
            bare = True
        elif first and not line.strip():
            break
    return (first or root), bare


def worktrees_dir_for(main: str) -> str:
    """``<repo-parent>/<repo>.ij-worktrees`` (the user's decision 2), or ""
    when the repository is a drive's top folder (there is no beside)."""
    p = Path(_norm(main))
    if not p.name or p.parent == p:
        return ""
    return str(p.parent / f"{p.name}{WORKTREES_SUFFIX}")


_POSIX_OS_SYMLINK_DIRS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})
_MAX_LINK_HOPS = 16


def _is_net_or_device_spelling(text: str) -> bool:
    """True for UNC shares (``\\\\host\\share``, ``//host/share``,
    ``\\\\?\\UNC\\...``, ``\\??\\UNC\\...``) or device paths; lets through
    local drives behind extended prefixes (``\\\\?\\C:\\...``, ``\\\\.\\C:\\...``,
    ``\\??\\C:\\...``). Checked purely on text BEFORE any filesystem call."""
    from .sessions import _network_spelling

    s = str(text or "").strip().replace("/", "\\")
    if s.startswith("\\??\\"):
        return re.match(r"^\\\?\?\\[A-Za-z]:(\\|$)", s) is None
    return _network_spelling(s)


def _strip_local_long_prefix(raw: str) -> str:
    norm = str(raw or "").strip().replace("/", "\\")
    m = re.match(r"^(?:\\\\[?.]\\|\\\?\?\\)([A-Za-z]:(?:\\|$).*)$", norm)
    return m.group(1) if m else raw


def _is_win_rooted(s: str) -> bool:
    """True only for rooted Windows drive paths (``C:\\...`` or ``C:/...``),
    never drive-relative paths like ``C:sub``."""
    return len(s) >= 3 and s[0].isalpha() and s[1] == ":" and s[2] in ("\\", "/")


def _has_win_drive_prefix(s: str) -> bool:
    return len(s) >= 2 and s[0].isalpha() and s[1] == ":"


def _is_network_folder(folder: str) -> bool:
    """C19-A3: True when *folder* is a UNC/SMB/device path OR traverses any
    symlink/Windows NTFS junction that resolves to one — checked top-down
    before ``Path.is_dir()``, ``Path.resolve()``, or ``git`` can trigger an
    outbound SMB/NTLM handshake."""
    text = str(folder or "").strip()
    if not text:
        return False
    # Check network spelling BEFORE Path.is_absolute() (PosixPath("\\...") is False on Linux).
    if _is_net_or_device_spelling(text):
        return True
    cleaned_root = _strip_local_long_prefix(text)
    if _is_win_rooted(cleaned_root) or (
        not _has_win_drive_prefix(cleaned_root) and Path(cleaned_root).is_absolute()
    ):
        cur_path = Path(cleaned_root)
    else:
        cur_path = Path(os.path.abspath(cleaned_root))

    is_junc = getattr(os.path, "isjunction", None)
    hops = 0
    while True:
        parts = cur_path.parts
        if not parts:
            return False
        walk = Path(parts[0])
        rest = list(parts[1:])
        restarted = False
        for idx, part in enumerate(rest):
            if part in ("", "."):
                continue
            if part == "..":
                walk = walk.parent
                continue
            walk = walk / part
            if os.name != "nt" and str(walk) in _POSIX_OS_SYMLINK_DIRS:
                continue
            try:
                linked = os.path.islink(walk) or (callable(is_junc) and bool(is_junc(walk)))
            except OSError:
                linked = False
            if linked:
                hops += 1
                if hops > _MAX_LINK_HOPS:
                    return True
                try:
                    target_raw = os.readlink(str(walk))
                except OSError:
                    return True
                if _is_net_or_device_spelling(target_raw):
                    return True
                cleaned = _strip_local_long_prefix(target_raw)
                if _is_win_rooted(cleaned) or (
                    not _has_win_drive_prefix(cleaned) and Path(cleaned).is_absolute()
                ):
                    next_base = Path(cleaned)
                elif _has_win_drive_prefix(cleaned):
                    next_base = Path(os.path.abspath(cleaned))
                else:
                    next_base = walk.parent / cleaned
                tail = rest[idx + 1 :]
                cur_path = next_base.joinpath(*tail) if tail else next_base
                restarted = True
                break
        if not restarted:
            return False


def inspect_folder(folder: str) -> dict[str, Any]:
    """What New session needs to know about ``folder`` (``GET
    /build/git/folder``): ``git`` (installed), ``repo`` (inside a
    repository), its top folder (``root``), the branch checked out there
    (``branch``, "" when detached), whether it has a commit, where a session
    worktree would go, and — when a branch cannot be made — ``note`` (why, in
    words) with ``can_branch`` False. Never raises."""
    out: dict[str, Any] = {
        "git": False, "repo": False, "root": "", "branch": "", "has_commits": False,
        "worktrees_dir": "", "can_branch": False, "note": "",
    }
    try:
        if not git_path():
            out["note"] = NO_GIT
            return out
        out["git"] = True
        text = str(folder or "").strip()
        if text and _is_network_folder(text):
            out["note"] = NETWORK_FOLDER
            return out
        if not text or not Path(text).is_dir():
            out["note"] = NOT_A_REPO
            return out
        top = _g(["rev-parse", "--show-toplevel"], text, reads=True)
        if not top.ok or not top.out.strip():
            out["note"] = NOT_A_REPO
            return out
        root = _norm(top.out.strip())
        out.update(repo=True, root=root)
        head = _g(["symbolic-ref", "--short", "-q", "HEAD"], root, reads=True)
        out["branch"] = head.out.strip() if head.ok else ""
        out["has_commits"] = _g(["rev-parse", "--verify", "-q", "HEAD"], root, reads=True).ok
        main, bare = _main_checkout(root)
        out["worktrees_dir"] = worktrees_dir_for(main)
        # Review (v1.375.0): a SUBMODULE's ``git worktree list`` names its git
        # folder (``<super>/.git/modules/<name>``) as the main checkout, so
        # its session worktrees landed INSIDE the superproject's .git, and a
        # merge then ran in a git folder that has no files.
        sup = _g(["rev-parse", "--show-superproject-working-tree"], root, reads=True)
        if sup.ok and sup.out.strip():
            out["note"] = SUBMODULE
        elif bare and _norm(main) == root:
            out["note"] = BARE_REPO
        elif not out["has_commits"]:
            out["note"] = NO_COMMITS
        elif not out["worktrees_dir"]:
            out["note"] = DRIVE_ROOT
        else:
            out["can_branch"] = True
    except Exception:  # noqa: BLE001 — a folder that cannot be read is "not in a repository"
        log.debug("inspecting %s for git failed", folder, exc_info=True)
        out["can_branch"] = False
        out["note"] = out["note"] or NOT_A_REPO
    return out


# --------------------------------------------------------------------------- #
# making a folder a repository (v1.449.0, Wave D item 36)
# --------------------------------------------------------------------------- #

#: The first commit's message when Iron Jarvis makes a folder a repository.
FIRST_COMMIT_MESSAGE = "First commit (made by Iron Jarvis so the night shift can branch from here)"
ALREADY_A_REPO = "This folder is already in a git repository."
NETWORK_FOLDER = (
    "That folder is on a network location, so Iron Jarvis cannot make it a repository. "
    "Pick a folder on this PC."
)
INIT_NEEDS_FILES = (
    "This folder holds nothing a first commit could take, so no repository was made. "
    "Put the files to work on in it first."
)


#: AN review (v1.449.0): what a first commit may take at most. ``git add -A``
#: of a home or a whole drive would copy every file into ``.git`` (gigabytes,
#: minutes); a folder past either bound is refused in words, nothing kept.
MAX_INIT_FILES = 10_000
MAX_INIT_BYTES = 1024 * 1024 * 1024
INIT_TOO_BIG = (
    "This folder holds too much for a first commit ({what}), so no repository was made. "
    "Pick the project's own folder, not one that holds everything."
)
INIT_TOP_FOLDER = (
    "That is the top of a drive or your home folder, so Iron Jarvis will not make it a "
    "repository. Pick the project's own folder inside it."
)
INIT_INSIDE_REPO = (
    "This folder is inside another git repository, so making it one would put a repository "
    "inside a repository. Pick a folder outside it, or work in that repository."
)
#: An empty hooks folder for the first commit: neither a template's hooks nor
#: the user's ``core.hooksPath`` run code on a press that only meant "init".
_NO_HOOKS = ".git/ij-no-hooks"


def _remove_new_git(where: Path) -> None:
    """Take back the ``.git`` folder :func:`init_repo` just made (AN review):
    a refused first commit must leave the folder as it was, or the next
    press reads "already a repository" over an empty, commit-less one. Git
    writes its object files read-only on Windows, so those are made writable
    first. Never raises."""
    import stat

    def _writable(func, path, _exc):  # noqa: ANN001 — shutil's onerror shape
        try:
            os.chmod(path, stat.S_IWRITE)
            func(path)
        except Exception:  # noqa: BLE001
            pass

    target = where / ".git"
    try:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, onerror=_writable)
    except Exception:  # noqa: BLE001
        log.warning("could not take back the new repository in %s", where, exc_info=True)


def _top_folder(path: Path) -> bool:
    """A drive's top or the user's home folder (by its spelling, never
    resolved across a link). Unsure = True (refused)."""
    try:
        norm = os.path.normcase(os.path.normpath(str(path))).rstrip("\\/")
        anchor = os.path.normcase(os.path.normpath(path.anchor)).rstrip("\\/")
        if not norm or norm == anchor:
            return True
        home = os.path.normcase(os.path.normpath(str(Path.home()))).rstrip("\\/")
        return norm == home
    except Exception:  # noqa: BLE001
        return True


def _inside_a_repo(path: Path) -> bool:
    """Is there a ``.git`` in ``path`` or any folder above it? Read by name
    (``lstat``) — a repository git refuses to read (dubious ownership) still
    counts, so a press never nests a repository inside one."""
    for folder in (path, *path.parents):
        try:
            os.lstat(folder / ".git")
            return True
        except OSError:
            continue
    return False


def init_repo(folder: str) -> dict[str, Any]:
    """Make ``folder`` a git repository with ONE first commit holding its
    files (``git init``, ``git add -A``, the night commit's own screen
    (``harness/night_commit.screen``: secret-named files, key-shaped text,
    files over 50 MB, dependency folders are LEFT OUT and named), ``git
    commit``), so a night task — which works on its own branch — can start
    from it. The same rules as :func:`start`: a network spelling is refused
    by its TEXT before anything is looked at, ``fs_policy.root_problem``
    decides whether the folder may be worked in, git must be installed, and
    a folder already in a repository is left exactly as it is (``made``
    False). AN review: a drive's top and the home folder are refused, a
    folder inside another repository (even one git cannot read) is refused,
    a folder past :data:`MAX_INIT_FILES` / :data:`MAX_INIT_BYTES` is refused,
    no hook runs, and every refusal after ``git init`` takes the new ``.git``
    back. Answers :func:`inspect_folder`'s facts plus ``made`` and
    ``left_out``; raises :class:`GitRefused` in words. BLOCKING."""
    from ..core.fs_policy import root_problem
    from .night_commit import screen
    from .sessions import _network_spelling

    text = str(folder or "").strip()
    if not text:
        raise GitRefused("Choose the folder first.", 400)
    if _network_spelling(text):
        raise GitRefused(NETWORK_FOLDER, 400)
    where = Path(text)
    if where.is_absolute() and _top_folder(where):
        raise GitRefused(INIT_TOP_FOLDER, 400)
    problem = root_problem(text)
    if problem:
        raise GitRefused(f"This folder cannot be used: {problem}", 400)
    if not git_path():
        raise GitRefused(NO_GIT, 400)
    before = inspect_folder(text)
    if before.get("repo"):
        return {**before, "made": False, "left_out": [], "note": before.get("note") or ALREADY_A_REPO}
    if _inside_a_repo(where):
        raise GitRefused(INIT_INSIDE_REPO, 409)
    made = _g(["init", "-q", "--template="], where)
    if not made.ok:
        _remove_new_git(where)
        raise GitRefused("Git could not make a repository in this folder.", 409, _masked(made.err or made.out))
    try:
        listed = _g(["ls-files", "-z", "--others", "--exclude-standard"], where, timeout=START_S)
        if not listed.ok:
            raise GitRefused("Git could not list this folder's files, so no repository was made.", 409,
                             _masked(listed.err or listed.out))
        names = [n for n in listed.out.split("\0") if n]
        if len(names) > MAX_INIT_FILES:
            raise GitRefused(INIT_TOO_BIG.format(what=f"more than {MAX_INIT_FILES:,} files"), 409)
        total = 0
        for rel in names:
            try:
                total += (where / rel).lstat().st_size
            except OSError:
                continue
            if total > MAX_INIT_BYTES:
                raise GitRefused(INIT_TOO_BIG.format(what="more than 1 GB of files"), 409)
        added = _g(["add", "-A"], where, timeout=START_S)
        if not added.ok:
            raise GitRefused("Git made the repository but could not stage its files.", 409,
                             _masked(added.err or added.out))
        left_out: list[dict[str, str]] = []
        try:
            left_out = list(screen(where) or [])
        except GitRefused:
            raise
        except Exception as exc:  # noqa: BLE001 — unscreened is never committed
            raise GitRefused(
                "Iron Jarvis could not check what it was about to commit, so it committed nothing.", 409,
                _masked(f"{type(exc).__name__}: {exc}"),
            ) from exc
        if _g(["diff", "--cached", "--quiet"], where, reads=True).code == 0:
            raise GitRefused(INIT_NEEDS_FILES, 409)
        own = has_identity(where, git_env())
        args = ([] if own else default_identity()) + [
            "-c", f"core.hooksPath={_NO_HOOKS}", "commit", "-q", "--no-verify", "-F", "-",
        ]
        got = _g(args, where, timeout=START_S, input=(FIRST_COMMIT_MESSAGE + "\n").encode("utf-8"))
        if got.timed_out:
            raise GitRefused(_timed_out_words("The first commit", START_S), 504)
        if not got.ok:
            raise GitRefused("Git made the repository but did not make the first commit.", 409,
                             _masked(got.err or got.out))
    except BaseException:
        _remove_new_git(where)
        raise
    after = inspect_folder(text)
    return {**after, "made": True, "left_out": left_out}


# --------------------------------------------------------------------------- #
# starting a session's branch
# --------------------------------------------------------------------------- #

_SLUG_RX = re.compile(r"[^a-z0-9]+")


def short_name(title: str = "") -> str:
    """The session's short name: a slug of its title (``session`` when it has
    none yet) and four hex digits, so two sessions never share one —
    ``session-3f2a``. The branch is ``ij/<it>`` and the worktree folder
    ``<it>``."""
    slug = _SLUG_RX.sub("-", str(title or "").lower()).strip("-")[:30].strip("-") or "session"
    return f"{slug}-{secrets.token_hex(2)}"


def start(folder: str, *, title: str = "", start_point: str = "", base: "str | None" = None) -> dict[str, str]:
    """Make the session's branch and worktree for ``folder`` (the folder the
    user picked; already checked by ``fs_policy.root_problem``). Returns the
    facts to store; raises :class:`GitRefused` in words.

    ``start_point`` / ``base`` (v1.377.0, a session BRANCHED from another's
    message): the new branch starts from that commit and names that base,
    instead of the main checkout's HEAD and current branch.

    ``git worktree add -b ij/<name> <worktree> HEAD`` through
    ``GitSession.start`` (the review system's own start, with this branch
    name): the main checkout's files, index and current branch are not
    touched — git writes only its own records under ``.git`` and the new
    branch ref. The session's working folder is the worktree's copy of the
    folder the user picked (``facts["folder"]`` is returned beside them)."""
    from ..core.fs_policy import root_problem

    info = inspect_folder(folder)
    if not info["git"] or not info["repo"]:
        raise GitRefused(info["note"] or NOT_A_REPO, 400)
    if not info["can_branch"]:
        raise GitRefused(info["note"], 400)
    root = info["root"]
    wt_dir = Path(info["worktrees_dir"])
    made_dir = not wt_dir.exists()
    try:
        wt_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise GitRefused(
            f"The folder for the session's branch could not be made beside the repository ({wt_dir}).",
            400, _masked(str(exc)),
        ) from None
    problem = root_problem(str(wt_dir))
    if problem:
        if made_dir:
            with contextlib.suppress(OSError):
                wt_dir.rmdir()
        raise GitRefused(f"The folder for the session's branch cannot be used: {problem}", 400)
    name, branch = "", ""
    for _ in range(12):
        candidate = short_name(title)
        exists = _g(["show-ref", "--verify", "--quiet", f"refs/heads/{BRANCH_PREFIX}{candidate}"],
                    root, reads=True).ok
        if not exists and not (wt_dir / candidate).exists():
            name, branch = candidate, BRANCH_PREFIX + candidate
            break
    if not name:
        raise GitRefused("No free name for the session's branch was found. Try again.", 409)
    worktree = wt_dir / name
    start_sha = _ref_sha(Path(root), "HEAD")
    try:
        gs = GitSession.start(Path(root), worktree, name, branch=branch, env=git_env(),
                              **({"start_point": start_point} if start_point else {}))
    except GitError as exc:
        left = _undo_start(root, worktree, branch, start_sha)
        if made_dir:
            with contextlib.suppress(OSError):
                wt_dir.rmdir()  # only when it is still empty
        raise GitRefused(
            "Git could not make the session's branch and worktree, so nothing was made."
            if not left else
            f"Git could not make the session's branch and worktree; {left} is left behind.",
            409, _masked(str(exc)),
        ) from None
    base_commit = _g(["rev-parse", "HEAD"], worktree, reads=True).out.strip()
    base_name = info["branch"] or ("" if gs.base == "HEAD" else gs.base)
    if base is not None:
        base_name = base  # v1.377.0: a branched session names its origin's base
    # The folder the user picked, inside the worktree (a pick may be a folder
    # INSIDE the repository; the session then works in the worktree's copy).
    try:
        rel = os.path.relpath(os.path.realpath(folder), os.path.realpath(root))
    except ValueError:  # another drive
        rel = "."
    work = worktree if rel in (".", "") or rel.startswith("..") else worktree / rel
    if not work.is_dir():
        # A folder the repository does not hold (untracked): the worktree
        # gets an empty one in its place, so the session still works there.
        work.mkdir(parents=True, exist_ok=True)
    main, _bare = _main_checkout(root)
    facts = {
        "repo": root,
        "checkout": _norm(folder),
        "main": main,
        "worktree": str(worktree),
        "branch": branch,
        "base": base_name,
        "base_commit": base_commit,
        "name": name,
        "created_at": utcnow().isoformat(),
    }
    return {**facts, "folder": str(work)}


def _undo_start(root: str, worktree: Path, branch: str, start_sha: str) -> str:
    """Review (v1.375.0): ``git worktree add -b`` that FAILS can still leave
    its branch (made first) and even a whole worktree (a ``post-checkout``
    hook that exits non-zero — Git LFS's own, when git-lfs is missing, is
    one — fails the command AFTER the checkout). Each retry left another
    stray ``ij/`` branch and worktree that no session knows. Undone here:
    the just-made worktree (a fresh checkout, nothing of the user's in it)
    and the branch, only while it still points at the commit it was made
    from and is checked out nowhere. Returns what could not be undone, in
    words ("" = nothing left)."""
    left: list[str] = []
    if (worktree / ".git").is_file():
        _g(["worktree", "remove", "--force", str(worktree)], root)
        if worktree.exists():
            left.append(f"the folder {worktree}")
    if branch and start_sha and _ref_sha(Path(root), f"refs/heads/{branch}") == start_sha:
        if not _worktree_of_branch(Path(root), branch):
            _g(["update-ref", "-d", f"refs/heads/{branch}", start_sha], root)
        if _ref_sha(Path(root), f"refs/heads/{branch}"):
            left.append(f"the branch {branch}")
    return " and ".join(left)


# --------------------------------------------------------------------------- #
# this turn's branch (the harness reads it)
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class TurnBranch:
    """The branch a build turn works on (set by ``start_build_turn`` while the
    turn's driver task is created — the task and its helpers copy it)."""

    checkout: str  # the folder the user picked (in the main checkout)
    folder: str  # the session's working folder (in the worktree)
    repo: str  # the pick's repository top folder (main checkout side)
    worktree: str  # the worktree's top folder
    branch: str
    base: str


TURN_BRANCH: "ContextVar[TurnBranch | None]" = ContextVar("ij_build_branch", default=None)


def set_turn_branch(facts: "dict[str, str] | None", folder: str) -> "Token[TurnBranch | None]":
    """Arm this turn's branch (None for a session that works in its folder)."""
    if not facts or facts.get("removed_at"):
        return TURN_BRANCH.set(None)
    return TURN_BRANCH.set(TurnBranch(
        checkout=facts.get("checkout", ""), folder=str(folder or facts.get("worktree", "")),
        repo=facts.get("repo", ""), worktree=facts.get("worktree", ""),
        branch=facts.get("branch", ""), base=facts.get("base", ""),
    ))


def reset_turn_branch(token: "Token[TurnBranch | None]") -> None:
    TURN_BRANCH.reset(token)


def current() -> "TurnBranch | None":
    return TURN_BRANCH.get()


def _within(child: str, parent: str) -> bool:
    c = os.path.normcase(_norm(child))
    p = os.path.normcase(_norm(parent))
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


def in_worktree(path: str) -> str:
    """``path`` as this turn's worktree holds it: a folder of the user's
    repository maps to its copy in the worktree; anything else (no branch
    this turn, a folder outside the repository) is returned as it is."""
    tb = current()
    if tb is None or not path or not tb.repo or not tb.worktree:
        return path
    if not _within(path, tb.repo):
        return path
    rel = os.path.relpath(_norm(path), _norm(tb.repo))
    return tb.worktree if rel in (".", "") else str(Path(tb.worktree) / rel)


def prompt_line() -> str:
    """One paragraph for the harness prompt while the turn works on a branch:
    where, from what, and that the main checkout is the user's. "" without a
    branch (the prompt is then exactly as before)."""
    tb = current()
    if tb is None:
        return ""
    base = f" (started from {tb.base})" if tb.base else ""
    return (
        f"\n\nThis session works on its own git branch, {tb.branch}{base}, in a worktree at "
        f"{tb.worktree}. The user's main checkout at {tb.repo} is theirs: make every change "
        "here, never there. Commit or push only when the user asks; every commit, push and pull "
        "request asks the user first, and a force push, deleting a branch or rewriting history is "
        "refused."
    )


# --------------------------------------------------------------------------- #
# reading the branch
# --------------------------------------------------------------------------- #


def _live(facts: dict[str, str]) -> Path:
    """The worktree, or :class:`GitRefused` when it is gone."""
    wt = Path(facts.get("worktree", ""))
    if facts.get("removed_at") or not wt.is_dir():
        raise GitRefused(GONE, 409)
    return wt


def _ref_sha(cwd: Path, ref: str) -> str:
    got = _g(["rev-parse", "--verify", "-q", ref], cwd, reads=True)
    return got.out.strip() if got.ok else ""


def _require_on_branch(facts: dict[str, str], wt: Path) -> None:
    """Review (v1.375.0): every action reads the worktree's HEAD as the
    session's branch. A ``git switch main`` (or a detached checkout) run in
    the worktree moved it — and Commit then committed onto the USER'S
    ``main``. Refused in words, nothing changed, until it is switched back."""
    branch = facts.get("branch", "")
    got = None
    for attempt in range(max(1, COMMIT_LOCK_TRIES)):
        got = _g(["symbolic-ref", "-q", "HEAD"], wt, reads=True)
        if got.ok or not _is_transient_git_lock(got) or attempt >= COMMIT_LOCK_TRIES - 1:
            break
        time.sleep(COMMIT_LOCK_RETRY_S)
    now = got.out.strip() if (got is not None and got.ok) else ""
    if now == f"refs/heads/{branch}":
        return
    where = (f"the branch {now[len('refs/heads/'):]}" if now.startswith("refs/heads/")
             else "a single commit (detached)")
    raise GitRefused(
        f"This session's worktree is on {where} instead of its branch {branch}, so nothing was "
        f"changed. Switch it back (git switch {branch}) and try again.", 409,
    )


def merge_base(facts: dict[str, str], wt: Path) -> str:
    """The commit the branch's diff is measured from: where it meets its base
    branch now, else the commit it started from."""
    base = facts.get("base", "")
    if base:
        # One call: a base branch that is gone fails here, and the commit the
        # branch started from stands in.
        got = _g(["merge-base", f"refs/heads/{base}", "HEAD"], wt, reads=True)
        if got.ok and got.out.strip():
            return got.out.strip()
    return facts.get("base_commit", "") or "HEAD"


def branch_point(facts: "dict[str, str] | None", when: Any, kept: bool = True) -> dict[str, Any]:
    """WHERE A BRANCHED SESSION'S CODE STARTS (v1.377.0 review): the newest
    commit ON THE ORIGINAL SESSION'S BRANCH made at or before ``when`` (the
    time of the last line the new session holds — a reply's own time; for a
    question, the line before it), so the new session's code holds exactly
    the committed work its conversation describes; else (nothing committed
    by then, or ``kept`` False: no line is kept) the commit the original
    session STARTED from. Never the base branch's current tip (the doer's
    first cut: the new session's conversation described work its code did
    not have) and never the branch's current tip when later turns committed
    after the message. Work NOT committed is not carried (it lives only in
    the original worktree and may be from later turns): ``uncommitted`` says
    whether the original worktree holds any now, so the screen can say so.

    ``{commit, short, subject, from: "branch"|"start", uncommitted}``; {}
    when no commit can be named (no facts / no repository) — the caller then
    starts from the checkout's HEAD. BLOCKING (git); never raises."""
    from datetime import datetime, timezone

    try:
        if not facts:
            return {}
        branch = facts.get("branch", "")
        start = facts.get("base_commit", "")
        wt = facts.get("worktree", "")
        wt_ok = bool(wt) and not facts.get("removed_at") and Path(wt).is_dir()
        cwd = wt if wt_ok else facts.get("repo", "")
        if not cwd or not Path(cwd).is_dir():
            return {}
        floor: "int | None" = None
        if kept and when not in (None, ""):
            try:
                at = when if isinstance(when, datetime) else datetime.fromisoformat(str(when))
                if at.tzinfo is None:
                    at = at.replace(tzinfo=timezone.utc)  # the daemon stamps naive UTC
                floor = int(at.timestamp())
            except (TypeError, ValueError):
                floor = None
        commit, subject, origin = "", "", "start"
        if kept and branch:
            rng = f"{start}..refs/heads/{branch}" if start else f"refs/heads/{branch}"
            got = _g(["log", "--first-parent", "--format=%H%x1f%ct%x1f%s%x1e", "-n", "1000", rng],
                     cwd, reads=True)
            if got.ok:
                for rec in got.out.split("\x1e"):
                    bits = rec.strip("\n").split("\x1f")
                    if len(bits) < 3 or not bits[0].strip():
                        continue
                    try:
                        ct = int(bits[1].strip())
                    except ValueError:
                        continue
                    # No time known for the message: the branch as it is.
                    if floor is None or ct <= floor:
                        commit, subject, origin = bits[0].strip(), bits[2].strip(), "branch"
                        break
        if not commit:
            commit = start
            if commit:
                got = _g(["log", "-1", "--format=%s", commit], cwd, reads=True)
                subject = got.out.strip() if got.ok else ""
        if not commit:
            return {}
        uncommitted = False
        if wt_ok:
            got = _g(["status", "--porcelain", "--untracked-files=normal"], wt, reads=True)
            uncommitted = bool(got.ok and got.out.strip())
        return {"commit": commit, "short": commit[:7], "subject": subject[:200], "from": origin,
                "uncommitted": uncommitted}
    except Exception:  # noqa: BLE001 — not knowing is "from the checkout", never a crash
        return {}


#: At most this many commits are named by :func:`commits_since`.
COMMITS_SINCE_MAX = 50


def commits_since(facts: "dict[str, str] | None", since: Any) -> list[dict[str, str]]:
    """The commits ON THE SESSION'S BRANCH made at or after ``since`` (a
    datetime, naive = UTC) — newest first, ``{sha, subject}``, at most
    :data:`COMMITS_SINCE_MAX` (v1.377.0: a REWIND to before a message whose
    work was committed says so — the files go back, the commits stay). Only
    the branch's own commits (from where it meets its base). [] for a session
    with no branch, a gone worktree or any git failure. BLOCKING; never raises."""
    from datetime import datetime, timezone

    try:
        if not facts or facts.get("removed_at") or since is None:
            return []
        wt = Path(facts.get("worktree", ""))
        branch = facts.get("branch", "")
        if not wt.is_dir() or not branch:
            return []
        when = since if isinstance(since, datetime) else datetime.fromisoformat(str(since))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        floor = int(when.timestamp())
        mb = merge_base(facts, wt)
        got = _g(["log", "--format=%h%x1f%ct%x1f%s%x1e", "-n", str(COMMITS_SINCE_MAX),
                  f"{mb}..refs/heads/{branch}"], wt, reads=True)
        if not got.ok:
            return []
        out: list[dict[str, str]] = []
        for rec in got.out.split("\x1e"):
            bits = rec.strip("\n").split("\x1f")
            if len(bits) < 3 or not bits[0].strip():
                continue
            try:
                at = int(bits[1].strip())
            except ValueError:
                continue
            if at >= floor:
                out.append({"sha": bits[0].strip(), "subject": bits[2].strip()[:200]})
        return out
    except Exception:  # noqa: BLE001 — not knowing is no commits named, never a refusal
        return []


def commits_note(commits: list[dict[str, str]], branch: str) -> str:
    """What a rewind says about COMMITTED work (v1.377.0): "" when none."""
    if not commits:
        return ""
    n = len(commits)
    shown = ", ".join(f"“{c['subject']}”" for c in commits[:3] if c.get("subject"))
    more = f" and {n - 3} more" if n > 3 else ""
    what = f"{n} commit{'s' if n != 1 else ''} on {branch}" + (f" ({shown}{more})" if shown else "")
    return (
        f"Some of this work was committed: {what} came after this message. Rewinding puts "
        "the files back, but the commits stay on the branch, so the files show as changes "
        "that are not committed yet."
    )


def pick_remote(wt: Path, branch: str) -> str:
    """The remote a push goes to: the branch's own, else ``origin``, else the
    only one there is; "" for none."""
    own = _g(["config", "--get", f"branch.{branch}.remote"], wt, reads=True)
    if own.ok and own.out.strip():
        return own.out.strip()
    got = _g(["remote"], wt, reads=True)
    remotes = [r.strip() for r in got.out.splitlines() if r.strip()] if got.ok else []
    if "origin" in remotes:
        return "origin"
    return remotes[0] if len(remotes) == 1 else ""


def _remote_url(wt: Path, remote: str) -> str:
    if not remote:
        return ""
    got = _g(["remote", "get-url", remote], wt, reads=True)
    return got.out.strip() if got.ok else ""


_URL_RX = re.compile(
    r"^(?:(?:https?|ssh|git)://(?:[^@/]+@)?(?P<h1>[^/:]+)(?::\d+)?/|(?:[^@]+@)?(?P<h2>[^/:]+):)"
    r"(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?$"
)
_GH_HOST_RX = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$"
)
_GH_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def is_github_host(host: Any) -> bool:
    """True only for strict DNS hostnames belonging to github.com, *.github.com,
    or *.ghe.com (never arbitrary attacker domains containing 'github' or
    leading-hyphen option tokens; C13-A11)."""
    h = str(host or "").strip().lower()
    if not h or len(h) > 200 or not _GH_HOST_RX.fullmatch(h):
        return False
    return h == "github.com" or h.endswith(".github.com") or h.endswith(".ghe.com")


def github_repo(url: str) -> "tuple[str, str, str] | None":
    """``(host, owner, repo)`` for a GitHub remote address (github.com,
    ``*.github.com``, or ``*.ghe.com``) with safe owner/repo tokens, else None."""
    m = _URL_RX.match(str(url or "").strip())
    if not m:
        return None
    host = (m.group("h1") or m.group("h2") or "").lower()
    if not is_github_host(host):
        return None
    owner = m.group("owner") or ""
    repo = m.group("repo") or ""
    if not _GH_NAME_RX.fullmatch(owner) or not _GH_NAME_RX.fullmatch(repo):
        return None
    return host, owner, repo


def compare_url(facts: dict[str, str], url: str) -> str:
    """The web page that opens a pull request of the branch against its base
    (``…/compare/<base>...<branch>?expand=1``), or "" when the remote is not
    on GitHub or there is no base branch."""
    gh = github_repo(url)
    base = facts.get("base", "")
    if gh is None or not base:
        return ""
    host, owner, repo = gh
    return (
        f"https://{host}/{owner}/{repo}/compare/{quote(base, safe='/')}..."
        f"{quote(facts.get('branch', ''), safe='/')}?expand=1"
    )


def _worktree_of_branch(cwd: Path, branch: str) -> str:
    """The working tree that has ``branch`` checked out, or ""."""
    got = _g(["worktree", "list", "--porcelain"], cwd, reads=True)
    if not got.ok:
        return ""
    cur = ""
    for line in got.out.splitlines():
        if line.startswith("worktree "):
            cur = _norm(line[len("worktree "):])
        elif line.startswith("branch ") and line[len("branch "):].strip() == f"refs/heads/{branch}":
            return cur
    return ""


def _porcelain(cwd: Path, *, untracked: bool = True) -> list[str]:
    args = ["status", "--porcelain=v1", "-z", "--untracked-files=" + ("all" if untracked else "no")]
    got = _g(args, cwd, reads=True)
    if not got.ok:
        return []
    out: list[str] = []
    parts = got.out.split("\0")
    i = 0
    while i < len(parts):
        entry = parts[i]
        i += 1
        if not entry:
            continue
        out.append(entry[3:])
        if entry[:1] in ("R", "C"):
            i += 1  # the rename's old name
    return out


def status(facts: dict[str, str], *, closes: str = "") -> dict[str, Any]:
    """The branch as the screen shows it: commits ahead of the base, files not
    committed yet, the remote and whether it has the branch, where the base
    is checked out, the commits (newest first, at most 20), a pull request's
    prefill, the compare link and the GitHub CLI's state. ``closes`` (26-c):
    the ``<owner>/<repo>#<n>`` of the GitHub issue the session's night task
    came from — the prefill then says "Closes #n". BLOCKING; raises
    :class:`GitRefused` only for a gone worktree."""
    out: dict[str, Any] = {**(view(facts) or {})}
    wt = Path(facts.get("worktree", ""))
    out["exists"] = wt.is_dir() and not facts.get("removed_at")
    if not out["exists"]:
        return out
    base = facts.get("base", "")
    mb = merge_base(facts, wt)
    head = _ref_sha(wt, "HEAD")
    count = _g(["rev-list", "--count", f"{mb}..HEAD"], wt, reads=True)
    out["ahead"] = int(count.out.strip() or 0) if count.ok else 0
    base_sha = _ref_sha(wt, f"refs/heads/{base}") if base else ""
    out["base_exists"] = bool(base_sha)
    if base_sha:
        behind = _g(["rev-list", "--count", f"HEAD..refs/heads/{base}"], wt, reads=True)
        out["behind"] = int(behind.out.strip() or 0) if behind.ok else 0
        out["in_base"] = bool(head) and _g(
            ["merge-base", "--is-ancestor", "HEAD", f"refs/heads/{base}"], wt, reads=True,
        ).ok
        out["base_checked_out_at"] = _worktree_of_branch(wt, base)
    else:
        out["behind"] = 0
        out["in_base"] = False
        out["base_checked_out_at"] = ""
    out["uncommitted"] = len(_porcelain(wt))
    branch = facts.get("branch", "")
    remote = pick_remote(wt, branch)
    out["remote"] = remote
    url = _remote_url(wt, remote)
    out["remote_host"] = (github_repo(url) or ("", "", ""))[0] or _host_of(url)
    tracking = _ref_sha(wt, f"refs/remotes/{remote}/{branch}") if remote else ""
    out["pushed"] = bool(tracking) and tracking == head
    if tracking:
        unp = _g(["rev-list", "--count", f"refs/remotes/{remote}/{branch}..HEAD"], wt, reads=True)
        out["unpushed"] = int(unp.out.strip() or 0) if unp.ok else 0
    else:
        out["unpushed"] = out["ahead"]
    log_ = _g(["log", "--format=%h%x1f%s%x1f%b%x1e", "-n", "20", f"{mb}..HEAD"], wt, reads=True)
    commits: list[dict[str, str]] = []
    if log_.ok:
        for rec in log_.out.split("\x1e"):
            bits = rec.strip("\n").split("\x1f")
            if len(bits) >= 2 and bits[0].strip():
                commits.append({"sha": bits[0].strip(), "subject": bits[1].strip()[:300],
                                "body": (bits[2] if len(bits) > 2 else "").strip()[:2000]})
    out["commits"] = [{"sha": c["sha"], "subject": c["subject"]} for c in commits]
    out["pr_draft"] = pr_draft(commits, facts, closes=closes, remote=github_repo(url))
    out["compare_url"] = compare_url(facts, url)
    host = (github_repo(url) or ("github.com", "", ""))[0]
    out["gh"] = gh_state(host) if github_repo(url) else {"installed": bool(gh_path()), "signed_in": None,
                                                         "note": "This remote is not on GitHub."}
    return out


def _host_of(url: str) -> str:
    m = re.match(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([^/:]+)", str(url or "").strip(), re.I)
    return m.group(1).lower() if m else ""


def pr_draft(commits: list[dict[str, str]], facts: dict[str, str], *, closes: str = "",
             remote: "tuple[str, str, str] | None" = None) -> dict[str, str]:
    """A pull request's title and body, prefilled from the branch's commits
    (oldest first): one commit = its subject and body; several = the first
    subject and a list of every subject. The user edits both. ``closes``
    (26-c, D-26.4): the issue a night task came from — the body ends with
    "Closes #12" ("Closes owner/repo#12" when ``remote`` is another
    repository), the only note Iron Jarvis leaves on the issue."""
    if not commits:
        draft = {"title": facts.get("branch", ""), "body": ""}
    else:
        ordered = list(reversed(commits))
        if len(ordered) == 1:
            draft = {"title": ordered[0]["subject"][:MAX_TITLE_CHARS], "body": ordered[0].get("body", "")}
        else:
            draft = {
                "title": ordered[0]["subject"][:MAX_TITLE_CHARS],
                "body": "\n".join(f"- {c['subject']}" for c in ordered),
            }
    if closes:
        from .github_issues import closes_line

        line = closes_line(closes, remote)
        if line and line not in draft["body"]:
            draft["body"] = f"{draft['body'].rstrip()}\n\n{line}" if draft["body"].strip() else line
    return draft


# --------------------------------------------------------------------------- #
# the Branch view: the whole diff against the base, committed and not
# --------------------------------------------------------------------------- #


def _split_z(text: str) -> list[str]:
    return [p for p in text.split("\0")]


def _name_status(wt: Path, mb: str, to: str = "") -> list[tuple[str, str, str]]:
    """``[(code, old, new)]`` of the working tree against ``mb`` (tracked
    files, committed and not); with ``to`` (25-a), of commit ``to`` against
    ``mb`` (no working tree read)."""
    got = _g(["diff", "--no-color", "--no-ext-diff", "-M", "--name-status", "-z", mb, *([to] if to else [])],
             wt, reads=True)
    if not got.ok:
        raise GitRefused("The branch's changes could not be read.", 409, _masked(got.err))
    parts = _split_z(got.out)
    out: list[tuple[str, str, str]] = []
    i = 0
    while i < len(parts):
        code = parts[i]
        i += 1
        if not code:
            continue
        if code[:1] in ("R", "C"):
            old, new = parts[i], parts[i + 1] if i + 1 < len(parts) else ""
            i += 2
            out.append((code[:1], old, new))
        else:
            path = parts[i] if i < len(parts) else ""
            i += 1
            out.append((code[:1], path, path))
    return out


def _numstat(wt: Path, mb: str, to: str = "") -> dict[str, tuple[int | None, int | None]]:
    got = _g(["diff", "--no-color", "--no-ext-diff", "-M", "--numstat", "-z", mb, *([to] if to else [])],
             wt, reads=True)
    out: dict[str, tuple[int | None, int | None]] = {}
    if not got.ok:
        return out
    parts = _split_z(got.out)
    i = 0
    while i < len(parts):
        head = parts[i]
        i += 1
        if not head:
            continue
        bits = head.split("\t")
        if len(bits) < 3:
            continue
        added = None if bits[0] == "-" else int(bits[0])
        removed = None if bits[1] == "-" else int(bits[1])
        if bits[2] == "":  # a rename: old and new follow
            new = parts[i + 1] if i + 1 < len(parts) else ""
            i += 2
            out[new] = (added, removed)
        else:
            out[bits[2]] = (added, removed)
    return out


def _file_patch(wt: Path, mb: str, old: str, new: str) -> str:
    paths = [old, new] if old != new else [new]
    got = _g(["diff", "--no-color", "--no-ext-diff", "-M", mb, "--", *paths], wt, reads=True)
    return got.out if got.ok else ""


def _untracked(wt: Path) -> list[str]:
    got = _g(["ls-files", "--others", "--exclude-standard", "-z"], wt, reads=True)
    return [p for p in _split_z(got.out) if p] if got.ok else []


def _size_now(path: Path) -> int:
    """A file's size on disk now; 0 when it is gone or unreadable."""
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _new_file_change(wt: Path, rel: str) -> dict[str, Any]:
    path = wt / rel
    row: dict[str, Any] = {
        "path": str(path), "rel": rel, "name": rel.rsplit("/", 1)[-1], "status": "created",
        "added": None, "removed": 0, "diff": "",
    }
    try:
        size = path.stat().st_size
        if size > READ_CAP:
            row.update(note="too large to compare")
            return row
        data = path.read_bytes()
    except OSError:
        row.update(note="could not be read")
        return row
    if b"\0" in data[:8192]:
        # v1.405.0 review: its size, the one thing that tells a later look
        # (the review pane's Reviewed mark) that it changed again.
        row.update(binary=True, diff="binary file", removed=None, size=size)
        return row
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    body = "".join(f"+{ln}\n" for ln in lines)
    diff = f"--- /dev/null\n+++ b/{rel}\n@@ -0,0 +1,{len(lines)} @@\n{body}"
    row["added"] = len(lines)
    if len(diff) > DIFF_CAP:
        diff, row["truncated"] = diff[:DIFF_CAP], True
    row["diff"] = diff
    return row


def branch_changes(facts: dict[str, str]) -> dict[str, Any]:
    """The Branch view (``GET /build/sessions/{id}/git/diff``): every file the
    branch changed against its base — measured from where it meets the base
    (:func:`merge_base`), committed AND not, new files included — in the
    Changes pane's own shape (``routes/chat_changes``: path, rel, name,
    status created/modified/deleted, added/removed, unified diff text,
    binary, truncated). Read-only: no index, ref or file is written (new
    files are read straight off the disk). At most :data:`MAX_FILES` files."""
    wt = _live(facts)
    mb = merge_base(facts, wt)
    entries = _name_status(wt, mb)
    counts = _numstat(wt, mb)
    changes: list[dict[str, Any]] = []
    more = False
    for code, old, new in entries:
        if len(changes) >= MAX_FILES:
            more = True
            break
        status = {"A": "created", "D": "deleted"}.get(code, "modified")
        rel = new or old
        added, removed = counts.get(rel, (None, None))
        diff = _file_patch(wt, mb, old, new)
        row: dict[str, Any] = {
            "path": str(wt / rel), "rel": rel, "name": rel.rsplit("/", 1)[-1],
            "status": status, "added": added, "removed": removed, "diff": diff,
        }
        if added is None and removed is None:
            row.update(binary=True, diff="binary file", size=_size_now(wt / rel))
        if code == "R" and old != new:
            row["note"] = f"renamed from {old}"
        if len(row["diff"]) > DIFF_CAP:
            row["diff"], row["truncated"] = row["diff"][:DIFF_CAP], True
        changes.append(row)
    for rel in _untracked(wt):
        if len(changes) >= MAX_FILES:
            more = True
            break
        changes.append(_new_file_change(wt, rel))
    return {
        "changes": changes,
        "files": len(changes),
        "added": sum(int(c.get("added") or 0) for c in changes),
        "removed": sum(int(c.get("removed") or 0) for c in changes),
        "truncated_files": more,
        "base": facts.get("base", ""),
        "merge_base": mb[:12],
    }


def branch_summary(facts: dict[str, str]) -> dict[str, Any]:
    """The branch in NUMBERS (v1.399.0, night shift N2 — the morning
    summary's record of a night task's branch): the files it changed against
    its base (where they meet, :func:`merge_base` — committed and not, new
    files included, like the Branch view), lines added and removed, its
    commits ahead of the base, the files not committed yet, and whether it
    has a remote to push to. The status's own reads (:func:`status`) without
    the GitHub CLI's sign-in check (a network call nobody asked for at
    night) and without one patch per file (:func:`branch_changes`).
    Read-only. :class:`GitRefused` for a gone worktree."""
    wt = _live(facts)
    mb = merge_base(facts, wt)
    entries = _name_status(wt, mb)
    counts = _numstat(wt, mb)
    added = removed = 0
    for code, old, new in entries:
        a, r = counts.get(new or old, (None, None))
        added += int(a or 0)
        removed += int(r or 0)
    new_files = _untracked(wt)
    for rel in new_files:
        row = _new_file_change(wt, rel)
        added += int(row.get("added") or 0)
    count = _g(["rev-list", "--count", f"{mb}..HEAD"], wt, reads=True)
    branch = facts.get("branch", "")
    return {
        "files": len(entries) + len(new_files),
        "added": added,
        "removed": removed,
        "ahead": int(count.out.strip() or 0) if count.ok else 0,
        "uncommitted": len(_porcelain(wt)),
        "remote": pick_remote(wt, branch) if branch else "",
    }


# --------------------------------------------------------------------------- #
# commit
# --------------------------------------------------------------------------- #


def draft_material(facts: dict[str, str]) -> str:
    """What the commit-message draft is shown: the uncommitted changes
    (``git status --short`` and the diff against the last commit, new files
    by name), cut to :data:`DRAFT_DIFF_CHARS`. "" when nothing is waiting."""
    wt = _live(facts)
    short = _g(["status", "--short", "--untracked-files=all"], wt, reads=True)
    if not short.ok or not short.out.strip():
        return ""
    diff = _g(["diff", "--no-color", "--no-ext-diff", "HEAD"], wt, reads=True)
    text = "Files:\n" + short.out.strip() + "\n\nChanges:\n" + (diff.out if diff.ok else "")
    if len(text) > DRAFT_DIFF_CHARS:
        text = text[:DRAFT_DIFF_CHARS] + "\n[… the rest of the change is not shown]"
    return text


def clean_message(text: str) -> str:
    """A model's draft as a commit message: no code fence, no quotes around
    it, no trailing spaces, bounded."""
    t = str(text or "").strip()
    fence = re.match(r"^```[a-zA-Z]*\n(.*?)\n```$", t, re.S)
    if fence:
        t = fence.group(1).strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1].strip()
    lines = [ln.rstrip() for ln in t.replace("\r\n", "\n").split("\n")]
    return "\n".join(lines).strip()[:MAX_MESSAGE_CHARS]


#: A brief lock or file hold during commit (Windows Defender opening a new
#: file or index.lock, a transient ref-lock race) is retried this many times
#: before giving up (the same v1.341.1 lesson as ``RENAME_TRIES``).
COMMIT_LOCK_TRIES = 3
COMMIT_LOCK_RETRY_S = 0.25
_TRANSIENT_GIT_LOCK_RX = re.compile(
    r"unable to create ['\"]?[^'\"]*\.lock['\"]?|"
    r"another git process seems to be running|"
    r"cannot lock ref|"
    r"permission denied|"
    r"device or resource busy|"
    r"failed to rename|"
    r"unlink of file .* failed",
    re.I,
)


def _is_transient_git_lock(got: Any) -> bool:
    """Did *got* fail on a transient lock or Windows file-hold error (never a
    hook refusal, a timeout, or an Emergency-stop kill)?"""
    if got.ok or got.timed_out or got.code == -1:
        return False
    text = f"{got.err or ''}\n{got.out or ''}".strip()
    return bool(text and _TRANSIENT_GIT_LOCK_RX.search(text))


def commit(facts: dict[str, str], message: str, *, screen: Any = None, timeout: float = START_S,
           on_spawn: Any = None, recheck: Any = None, hooks_off: bool = False) -> dict[str, Any]:
    """Commit everything in the worktree on the session's branch (``git add
    -A`` then ``git commit -F -``) as the user (their own git identity; Iron
    Jarvis's default name only when git names no one — said in ``note``).
    Never amends. :class:`GitRefused` for no message, nothing to commit, or a
    commit git refused (a hook, …).

    v1.399.0 review (night shift N2) — three seams only Iron Jarvis's OWN
    night commit passes (a person's Commit press is unchanged): ``screen(wt)``
    runs after staging and unstages what must not be committed
    (``harness/night_commit.screen``; answered as ``left_out``, and carried on
    a :data:`NOTHING_TO_COMMIT` refusal as ``exc.left_out``); ``timeout``
    bounds the commit (its hooks); ``on_spawn(proc)`` publishes the commit's
    process so Emergency stop can end it (``procs.run``'s seam);
    ``recheck(wt)`` judges what WENT INTO the commit (a hook may have staged
    again what the screen left out) and the commit is undone when it holds
    anything (``night_commit.check_commit``)."""
    wt = _live(facts)
    msg = str(message or "").replace("\r\n", "\n").strip()
    if not msg:
        raise GitRefused(EMPTY_MESSAGE, 400)
    if len(msg) > MAX_MESSAGE_CHARS:
        raise GitRefused(f"A commit message holds at most {MAX_MESSAGE_CHARS:,} characters.", 400)
    # 29-a: a SEALED session's folder holds files its room wrote. Before ANY
    # git runs in it, its .git link must still be git's own (the room cannot
    # point this git at a history of its making); then git runs with hooks
    # pointed at an empty folder and no file system monitor
    # (``sandbox/room.host_git_args``).
    # A person's Commit press in a sealed copy gets the same guard. A
    # repository the room made inside the copy is never gone into, and never
    # staged (``sandbox/room.add_all_plan``: ``add`` goes into one whatever
    # the config says) — and each such folder is SAID as left out, never
    # dropped from the commit silently (29-a review).
    safe: list[str] = []
    add_args = ["add", "-A"]
    repos: list[str] = []
    from ..sandbox.room import guarded_copy

    if hooks_off or guarded_copy(wt):  # 29-f: a fenced copy too
        hooks_off = True
        from ..sandbox.room import RoomRefused, add_all_plan, guard_host_git, host_git_args

        try:
            guard_host_git(wt)
            safe = host_git_args()
            add_args, repos = add_all_plan(wt)
        except RoomRefused as exc:
            raise GitRefused(f"Iron Jarvis committed nothing: {exc}.", 409) from None
    _require_on_branch(facts, wt)
    added = None
    ok = False
    for attempt in range(max(1, COMMIT_LOCK_TRIES)):
        if hooks_off:
            from ..sandbox.room import ADD_QUIET, only_ignored_exclusions

            added = _g([*safe, *ADD_QUIET, *add_args], wt)
            # 29-a review: an exclusion that names an ignored path (a submodule
            # entry under an ignored folder) makes ``add`` exit 1 after staging
            # everything else; that is git's note about OUR exclusion, not a
            # failure. The ``diff --cached`` check below still decides.
            ok = added.ok or only_ignored_exclusions(add_args, added.code, str(added.err or ""))
        else:
            added = _g(add_args, wt)
            ok = added.ok
        if ok or not _is_transient_git_lock(added) or attempt >= COMMIT_LOCK_TRIES - 1:
            break
        time.sleep(COMMIT_LOCK_RETRY_S)
    if not ok:
        if hooks_off or screen is not None:
            # 29-a review: ``add`` may have staged part of the change before it
            # failed; Iron Jarvis's own (night or sealed) attempt leaves nothing
            # staged behind, as a failed screen does. A person's own Commit
            # press keeps the index they made.
            _g([*safe, "reset", "-q"], wt)
        raise GitRefused("Git could not stage the changes.", 409, _masked(added.err or added.out))
    left_out: list[dict[str, str]] = []
    if screen is not None:
        try:
            left_out = list(screen(wt) or [])
        except GitRefused:
            raise
        except Exception as exc:  # noqa: BLE001 — unscreened is never committed
            _g([*safe, "reset", "-q"], wt)
            raise GitRefused(
                "Iron Jarvis could not check what it was about to commit, so it committed nothing.", 409,
                _masked(f"{type(exc).__name__}: {exc}"),
            ) from exc
    if repos:
        from .night_commit import REPOSITORY

        named = {str(x.get("path")) for x in left_out if isinstance(x, dict)}
        left_out += [{"path": r, "why": REPOSITORY} for r in repos if r not in named]
    if _g([*safe, "diff", "--cached", "--quiet"], wt, reads=True).code == 0:
        refused = GitRefused(NOTHING_TO_COMMIT, 409)
        refused.left_out = left_out  # type: ignore[attr-defined]
        raise refused
    own = has_identity(wt, git_env())
    args = ([] if own else default_identity()) + ["commit", "-F", "-"]
    if hooks_off:
        # 29-a: a SEALED session's folder — a hook file its room wrote (a
        # ``.husky/pre-commit`` under ``core.hooksPath``) never runs on the PC.
        args = [*safe, *args]
    got = None
    for attempt in range(max(1, COMMIT_LOCK_TRIES)):
        if on_spawn is None:
            got = _g(args, wt, timeout=timeout, input=(msg + "\n").encode("utf-8"))
        else:
            got = run_git(["-c", "core.quotepath=off", *args], Path(wt), timeout=timeout, env=git_env(),
                          identity=False, input=(msg + "\n").encode("utf-8"), encoding="utf-8", on_spawn=on_spawn,
                          breakaway_ok=False)
        if got.ok or not _is_transient_git_lock(got) or attempt >= COMMIT_LOCK_TRIES - 1:
            break
        time.sleep(COMMIT_LOCK_RETRY_S)
    if got.timed_out:
        raise GitRefused(_timed_out_words("The commit", timeout), 504)
    if not got.ok:
        raise GitRefused("Git did not make the commit.", 409, _masked(got.err or got.out))
    sha = ""
    for attempt in range(max(1, COMMIT_LOCK_TRIES)):
        sha = _ref_sha(wt, "HEAD")
        if sha or attempt >= COMMIT_LOCK_TRIES - 1:
            break
        time.sleep(COMMIT_LOCK_RETRY_S)
    if recheck is not None:
        # v1.399.0 review: the repository's hooks ran between the screen and
        # the commit — one that stages everything again put back what the
        # screen left out. What WENT IN is checked; a commit holding what must
        # not be committed is undone (Iron Jarvis's own, seconds old, never
        # pushed — only while HEAD is still that commit on the branch).
        try:
            bad = list(recheck(wt) or [])
        except Exception as exc:  # noqa: BLE001 — an unchecked commit is not kept
            bad = [{"path": "?", "why": f"could not be checked ({type(exc).__name__})"}]
        if bad:
            undone = False
            if _ref_sha(wt, "HEAD") == sha:
                with contextlib.suppress(GitRefused):
                    _require_on_branch(facts, wt)
                    undone = _g([*safe, "reset", "-q", "--soft", "HEAD~1"], wt).ok
            if undone:
                _g([*safe, "reset", "-q"], wt)
                refused = GitRefused(
                    "A git hook of the repository put back files Iron Jarvis had left out ("
                    + ", ".join(str(b.get("path")) for b in bad[:5])
                    + "), so Iron Jarvis undid its own commit and committed nothing.", 409,
                )
            else:
                refused = GitRefused(
                    "A git hook of the repository put back files Iron Jarvis had left out ("
                    + ", ".join(str(b.get("path")) for b in bad[:5])
                    + f") and Iron Jarvis could not undo that commit ({sha[:12]}): do not push this branch "
                    "before you look at it.", 409,
                )
            refused.left_out = left_out or bad  # type: ignore[attr-defined]
            raise refused
    files = _g(["diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"], wt, reads=True)
    out: dict[str, Any] = {
        "committed": True, "sha": sha[:12], "subject": msg.split("\n", 1)[0][:300],
        "files": len([f for f in files.out.splitlines() if f.strip()]) if files.ok else 0,
    }
    if left_out:
        out["left_out"] = left_out
    if not own:
        out["note"] = (
            "Git has no name and e-mail set on this PC, so the commit is signed \"Iron Jarvis\". "
            "Set yours with git config to commit as you."
        )
    return out


# --------------------------------------------------------------------------- #
# push
# --------------------------------------------------------------------------- #


def _is_local_git_remote(url: str) -> bool:
    """True only when *url* targets a local filesystem repo or a private-network
    remote host (LAN/tailnet). Fails closed (False) on empty/unreadable URLs,
    git remote-helper syntax (``ext::...``), and public internet hosts (C22-A4)."""
    from urllib.parse import urlsplit

    from ..providers import egress as _egress

    raw = str(url or "").strip()
    if not raw:
        return False
    if raw.startswith(("\\\\", "//", "-")) or "::" in raw:
        return False
    if "://" in raw:
        try:
            parsed = urlsplit(raw)
        except ValueError:
            return False
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").strip()
        if scheme == "file":
            return (not host) or bool(_egress.private_host(host))
        return bool(host) and bool(_egress.private_host(host))
    if (len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":") or raw.startswith(
        ("/", "./", "../", ".\\", "..\\")
    ):
        return True
    if ":" in raw:
        host = raw.split(":", 1)[0].rsplit("@", 1)[-1].strip()
        return bool(host) and bool(_egress.private_host(host))
    return True


def _check_local_only_remote(remote_url: str, what: str = "contact that remote service") -> None:
    """Refuse outbound git network calls to non-private hosts when Local only is on."""
    from ..providers import egress as _egress

    if not _egress.local_only_now():
        return
    if _is_local_git_remote(remote_url):
        return
    raise GitRefused(f"Local only is on, so Iron Jarvis will not {what}.", 409)


def _gh_target_hosts(args: list[str]) -> list[str]:
    """Collect every target host named by ``gh`` CLI arguments (explicit
    ``--hostname``, ``-R``/``--repo`` host or URL, and any ``http(s)://`` URL
    argument), falling back to ``GH_HOST`` or ``github.com`` when none is given."""
    from urllib.parse import urlsplit

    hosts: list[str] = []

    def _add_url_host(raw_url: str) -> None:
        try:
            parsed = urlsplit(raw_url)
            host = (parsed.hostname or "").strip()
        except ValueError:
            host = ""
        hosts.append(host or "<invalid-url>")

    def _add_repo_val(val: str) -> None:
        v = val.strip()
        if not v:
            return
        if "://" in v:
            _add_url_host(v)
            return
        parts = [p for p in v.split("/") if p]
        if len(parts) >= 3 and "." in parts[0]:
            hosts.append(parts[0])

    skip_value_flags = frozenset({"-t", "--title", "-b", "--body", "-m", "--message", "-F", "--body-file"})
    skip_next = False
    for idx, tok in enumerate(args):
        s = str(tok or "").strip()
        if skip_next:
            skip_next = False
            continue
        if not s:
            continue
        if s in skip_value_flags:
            skip_next = True
            continue
        if s == "--hostname" and idx + 1 < len(args):
            val = str(args[idx + 1] or "").strip()
            if "://" in val:
                _add_url_host(val)
            else:
                hosts.append(val or "github.com")
            skip_next = True
            continue
        if s.startswith("--hostname="):
            val = s.split("=", 1)[1].strip()
            if "://" in val:
                _add_url_host(val)
            else:
                hosts.append(val or "github.com")
            continue
        if s in ("-R", "--repo") and idx + 1 < len(args):
            _add_repo_val(str(args[idx + 1] or ""))
            skip_next = True
            continue
        if s.startswith("--repo="):
            _add_repo_val(s.split("=", 1)[1])
            continue
        if "://" in s and not s.startswith(("--title=", "--body=", "--message=")):
            candidate = s.split("=", 1)[1] if s.startswith("-") and "=" in s else s
            if "://" in candidate:
                _add_url_host(candidate)

    if not hosts:
        hosts.append(os.environ.get("GH_HOST", "").strip() or "github.com")
    return hosts


def _gh_target_host(args: list[str]) -> str:
    """Primary target GitHub host inferred from ``gh`` CLI arguments."""
    return _gh_target_hosts(args)[0]


def _check_local_only_gh(args: list[str]) -> None:
    """Refuse outbound ``gh`` invocations to any non-private host when Local only is on."""
    from ..providers import egress as _egress

    if not _egress.local_only_now():
        return
    hosts = _gh_target_hosts(args)
    if hosts and all(_egress.private_host(h) for h in hosts):
        return
    raise GitRefused(
        "Local only is on, so Iron Jarvis will not contact that remote service.",
        409,
    )


def push(facts: dict[str, str], *, on_spawn: Any = None) -> dict[str, Any]:
    """``git push -u <remote> ij/<name>:ij/<name>`` — NEVER ``--force`` in any
    form (the arguments are fixed here; nothing the user or a model typed is
    passed). A credential window the user's git opens is allowed; the call is
    bounded by :data:`PUSH_S` and says so when it runs out.

    v1.406.0 part 3 follow-ups: ``on_spawn(proc)`` (``procs.run``'s seam,
    as :func:`commit` takes it) publishes the push's process so Emergency stop
    can end it and its pre-push hook; ``None`` = exactly as before."""
    wt = _live(facts)
    branch = facts.get("branch", "")
    if not branch.startswith(BRANCH_PREFIX):
        raise GitRefused(NO_BRANCH, 409)
    remote = pick_remote(wt, branch)
    if not remote:
        raise GitRefused(NO_REMOTE, 409)
    _check_local_only_remote(_remote_url(wt, remote), f'push to "{remote}"')
    args = ["push", "-u", remote, f"{branch}:{branch}"]
    if on_spawn is None:
        got = _g(args, wt, timeout=PUSH_S)
    else:
        got = run_git(["-c", "core.quotepath=off", *args], Path(wt), timeout=PUSH_S, env=git_env(),
                      identity=False, encoding="utf-8", on_spawn=on_spawn, breakaway_ok=False)
    details = _masked((got.err or "") + ("\n" + got.out if got.out.strip() else ""))
    if got.timed_out:
        raise GitRefused(
            _timed_out_words("The push", PUSH_S)
            + " If a sign-in window opened, finish it and push again.", 504, details,
        )
    if not got.ok:
        text = (got.err or "") + (got.out or "")
        if _REJECTED_RX.search(text):
            raise GitRefused(
                f"The remote has commits on {branch} that this branch does not, so nothing was "
                "pushed (a push here would overwrite them).", 409, details,
            )
        if _AUTH_RX.search(text):
            raise GitRefused(
                f"Git could not sign in to the remote \"{remote}\", so nothing was pushed. Check "
                "your git sign-in for it, then push again.", 409, details,
            )
        raise GitRefused("The push did not go through.", 409, details)
    return {"pushed": True, "remote": remote, "branch": branch, "details": details}


# --------------------------------------------------------------------------- #
# the GitHub CLI: pull request and checks
# --------------------------------------------------------------------------- #

_GH_AUTH: dict[tuple[str, str], tuple[float, bool | None]] = {}

#: What cmd.exe reads as syntax in an argument handed to a batch file.
_BATCH_UNSAFE_RX = re.compile(r'["%!^&|<>\r\n]')
GH_BATCH_UNSAFE = (
    "The GitHub CLI on this PC runs through a batch file, which cannot be handed quotes or any "
    "of % ! ^ & | < > safely. Take them out of the title, or install GitHub CLI's own gh.exe."
)


def _gh_batch_unsafe(exe: "str | None", args: list[str]) -> bool:
    """True when ``exe`` is a batch file (Windows) and an argument holds
    something cmd.exe would read as syntax."""
    return bool(
        exe and os.name == "nt" and exe.lower().endswith((".cmd", ".bat"))
        and any(_BATCH_UNSAFE_RX.search(str(a)) for a in args)
    )


def gh_env() -> dict[str, str]:
    return git_env({
        "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1",
        "GH_SPINNER_DISABLED": "1", "CLICOLOR": "0",
    })


def _gh(args: list[str], cwd: Path, *, timeout: float = GH_S, input: "bytes | None" = None) -> Any:
    """One bounded call of the user's own GitHub CLI (``core/procs``).
    ``input`` (26-b): bytes handed to it on stdin — a reply's words go there
    (``-F body=@-``), never in an argument, so nothing a person typed is ever
    read by cmd.exe as syntax."""
    _check_local_only_gh(args)
    from ..core import procs
    from ..git.integration import GitRun

    exe = gh_path()
    if not exe:
        raise GitRefused("The GitHub CLI is not installed on this PC.", 409)
    if _gh_batch_unsafe(exe, args):
        # Review (v1.375.0): a gh that is a BATCH FILE runs through cmd.exe,
        # which reads quotes, %, & and | in its arguments as commands — a
        # pull request title `x" & del … & "` RAN them. A title that cannot
        # be handed over safely is refused; nothing runs.
        raise GitRefused(GH_BATCH_UNSAFE, 400)
    res = procs.run([exe, *args], cwd=cwd, timeout=timeout, env=gh_env(), input=input)
    return GitRun(
        code=-1 if res.timed_out else res.returncode,
        out=procs.text(res.stdout, "utf-8"), err=procs.text(res.stderr, "utf-8"),
        timed_out=bool(res.timed_out),
    )


def forget_gh_state() -> None:
    """Forget the remembered sign-in (tests; a sign-in that just changed)."""
    _GH_AUTH.clear()


def gh_state(host: str = "github.com", *, cwd: "Path | None" = None) -> dict[str, Any]:
    """Is the GitHub CLI installed, and signed in for ``host``? ``signed_in``
    None = it could not tell (it took too long). Remembered
    :data:`GH_AUTH_TTL_S` (``gh auth status`` makes a network call). Never
    raises. ``note`` says, in words, what Create PR does instead."""
    exe = gh_path()
    if not exe:
        return {"installed": False, "signed_in": False,
                "note": "The GitHub CLI (gh) is not installed, so Create PR opens GitHub's own page instead."}
    from ..providers import egress as _egress

    if _egress.local_only_now() and not _egress.private_host(host):
        return {
            "installed": True,
            "signed_in": None,
            "note": "Local only is on, so GitHub CLI sign-in was not checked.",
        }
    key = (exe, host)
    now = time.monotonic()
    hit = _GH_AUTH.get(key)
    if hit is not None and now - hit[0] < GH_AUTH_TTL_S:
        signed = hit[1]
    else:
        try:
            got = _gh(["auth", "status", "--hostname", host], cwd or Path.home(), timeout=GH_AUTH_S)
            signed = None if got.timed_out else got.ok
        except Exception:  # noqa: BLE001 — unknown, never a crash
            signed = None
        _GH_AUTH[key] = (now, signed)
    note = "" if signed else (
        "The GitHub CLI is not signed in, so Create PR opens GitHub's own page instead. Sign in "
        "with gh auth login to make pull requests here."
        if signed is False else
        "The GitHub CLI did not answer in time, so Create PR opens GitHub's own page instead."
    )
    return {"installed": True, "signed_in": signed, "note": note}


_PR_URL_RX = re.compile(r"https?://\S+/pull/(\d+)")


def create_pr(facts: dict[str, str], title: str, body: str) -> dict[str, Any]:
    """Open a pull request of the branch against its base with ``gh pr
    create`` (pushing the branch first when the remote does not have its
    newest commit — :func:`push`, never a force). Answers ``{url, number}``;
    a pull request that already exists is answered with its own link."""
    wt = _live(facts)
    base = facts.get("base", "")
    if not base:
        raise GitRefused(DETACHED_BASE, 409)
    title = " ".join(str(title or "").split())[:MAX_TITLE_CHARS]
    if not title:
        raise GitRefused("Give the pull request a title first.", 400)
    body = str(body or "")[:MAX_BODY_CHARS]
    _require_on_branch(facts, wt)
    st = status(facts)
    if st.get("ahead", 0) == 0:
        raise GitRefused(f"This branch has no commits that {base} does not have, so there is nothing "
                         "for a pull request. Commit first.", 409)
    gh = gh_state(st.get("remote_host") or "github.com")
    if not gh["installed"] or not gh["signed_in"]:
        raise GitRefused(gh["note"], 409)
    if _gh_batch_unsafe(gh_path(), [title, base, facts["branch"]]):
        raise GitRefused(GH_BATCH_UNSAFE, 400)  # before the push, so nothing happens
    pushed: dict[str, Any] = {}
    if not st.get("pushed"):
        pushed = push(facts)
    fd, tmp = tempfile.mkstemp(prefix="ij-pr-", suffix=".md")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(body)
        got = _gh(["pr", "create", "--base", base, "--head", facts["branch"], "--title", title,
                   "--body-file", tmp], wt)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    text = (got.out or "") + "\n" + (got.err or "")
    m = _PR_URL_RX.search(text)
    if got.timed_out:
        raise GitRefused(_timed_out_words("Making the pull request", GH_S), 504, _masked(text))
    if not got.ok and not (m and "already exists" in text):
        raise GitRefused("GitHub did not make the pull request.", 409, _masked(text))
    if not m:
        raise GitRefused("GitHub made no pull request link.", 409, _masked(text))
    return {"url": m.group(0).rstrip(".,"), "number": int(m.group(1)),
            "existed": not got.ok, "pushed": bool(pushed)}


def _check_state(item: dict[str, Any]) -> str:
    """One check of ``statusCheckRollup`` as passed | failed | pending."""
    if "conclusion" in item or item.get("__typename") == "CheckRun":
        if str(item.get("status") or "").upper() != "COMPLETED":
            return "pending"
        c = str(item.get("conclusion") or "").upper()
        return "passed" if c in ("SUCCESS", "NEUTRAL", "SKIPPED") else "failed"
    s = str(item.get("state") or "").upper()
    if s == "SUCCESS":
        return "passed"
    if s in ("PENDING", "EXPECTED", ""):
        return "pending"
    return "failed"


def checks_words(passed: int, failed: int, pending: int) -> str:
    total = passed + failed + pending
    if total == 0:
        return "No checks ran on this pull request."
    if failed:
        return f"{failed} of {total} check{'s' if total != 1 else ''} failed."
    if pending:
        return f"{pending} of {total} check{'s' if total != 1 else ''} still running."
    return f"All {total} check{'s' if total != 1 else ''} passed." if total > 1 else "The check passed."


def pr_status(facts: dict[str, str]) -> dict[str, Any]:
    """The branch's pull request and its checks (``gh pr view --json``):
    ``{url, number, state, draft, checks: {passed, failed, pending}, words}``
    — read when the user asks (or on a slow poll), never in a loop here."""
    wt = _live(facts)
    got = _gh(["pr", "view", facts.get("branch", ""), "--json",
               "url,number,state,isDraft,statusCheckRollup"], wt)
    if got.timed_out:
        raise GitRefused(_timed_out_words("Reading the pull request", GH_S), 504)
    if not got.ok:
        text = (got.err or "") + (got.out or "")
        if "no pull requests found" in text.lower():
            return {"url": "", "state": "", "words": "This branch has no pull request yet."}
        raise GitRefused("The pull request could not be read.", 409, _masked(text))
    try:
        data = json.loads(got.out or "{}")
    except ValueError:
        raise GitRefused("The pull request could not be read.", 409, _masked(got.out)) from None
    counts = {"passed": 0, "failed": 0, "pending": 0}
    for item in data.get("statusCheckRollup") or []:
        if isinstance(item, dict):
            counts[_check_state(item)] += 1
    return {
        "url": str(data.get("url") or ""), "number": data.get("number"),
        "state": str(data.get("state") or "").lower(), "draft": bool(data.get("isDraft")),
        "checks": counts, "words": checks_words(counts["passed"], counts["failed"], counts["pending"]),
    }


# --------------------------------------------------------------------------- #
# merge into the base
# --------------------------------------------------------------------------- #


def merge_check(cwd: Any, onto: str, head: str) -> dict[str, Any]:
    """WOULD ``head`` MERGE INTO ``onto`` CLEANLY? (25-a: the read Merge made
    inline, as its own function — Merge, and each step of a landing, call it.)
    ``git merge-tree --write-tree`` of the two commits: no working tree, index
    or ref is touched (git writes only the merged tree's objects).
    ``{clean, files, tree}``: ``files`` are the paths that would clash (git's
    own list, every one), ``tree`` the merged tree when clean.
    :class:`GitRefused` when git could not tell. BLOCKING."""
    check = _g(["merge-tree", "--write-tree", "--name-only", "--no-messages", onto, head], cwd, reads=True)
    lines = [ln for ln in check.out.splitlines() if ln.strip()]
    if check.code == 1:
        seen: list[str] = []
        for ln in lines[1:]:
            name = ln.strip()
            if name and name not in seen:
                seen.append(name)
        return {"clean": False, "files": seen, "tree": ""}
    if not check.ok or not lines:
        raise GitRefused("Git could not check whether the merge would go through.", 409,
                         _masked(check.err or check.out))
    return {"clean": True, "files": [], "tree": lines[0].strip()}


def commit_files(cwd: Any, since: str, head: str, *, cap: int = MAX_FILES) -> dict[str, Any]:
    """The files commit ``head`` changes against commit ``since`` (25-a: what
    a branch would add to its base, from where they meet): ``{files: [{path,
    status, added, removed}], added, removed, count, more}`` — at most ``cap``
    listed, ``count`` every one. Commits only: no working tree is read.
    :class:`GitRefused` when git could not read them. BLOCKING."""
    entries = _name_status(Path(cwd), since, head)
    counts = _numstat(Path(cwd), since, head)
    files: list[dict[str, Any]] = []
    added = removed = 0
    for code, old, new in entries:
        rel = new or old
        a, r = counts.get(rel, (None, None))
        added += int(a or 0)
        removed += int(r or 0)
        if len(files) < cap:
            row: dict[str, Any] = {"path": rel, "status": {"A": "created", "D": "deleted"}.get(code, "modified"),
                                   "added": a, "removed": r}
            if code == "R" and old != new:
                row["from"] = old
            files.append(row)
    return {"files": files, "added": added, "removed": removed, "count": len(entries),
            "more": max(0, len(entries) - len(files))}


def merge(facts: dict[str, str]) -> dict[str, Any]:
    """MERGE INTO <base> — a normal merge of ``ij/<name>`` into its base.

    Refused, in words, with NOTHING changed: no base branch (the session
    started from a commit, or the base was deleted); changes in the worktree
    not committed yet; nothing to merge; a merge that would CONFLICT (checked
    first with ``git merge-tree --write-tree`` — no working tree is touched
    by the check); the checkout that has the base checked out has changes of
    its own. Then:

    * the base is CHECKED OUT (usually the user's main checkout): ``git merge
      --no-ff`` there — the user's files change, which is what a merge is.
      Should it still fail (a hook), ``git merge --abort`` puts the checkout
      back and the answer says so; a half-merge is never left behind;
    * the base is checked out NOWHERE: the same merge commit is made without
      touching any working tree (``commit-tree`` of the checked tree, then
      ``update-ref`` with the old value, so a base that moved meanwhile is
      not overwritten).

    Never a force, never a rebase, never a deleted branch."""
    wt = _live(facts)
    base, branch = facts.get("base", ""), facts.get("branch", "")
    if not base:
        raise GitRefused(DETACHED_BASE, 409)
    base_sha = _ref_sha(wt, f"refs/heads/{base}")
    if not base_sha:
        raise GitRefused(f"The branch {base} no longer exists, so there is nothing to merge into.", 409)
    _require_on_branch(facts, wt)
    if _porcelain(wt):
        raise GitRefused(UNCOMMITTED_BEFORE_MERGE, 409)
    head = _ref_sha(wt, "HEAD")
    if _g(["merge-base", "--is-ancestor", head, base_sha], wt, reads=True).ok:
        raise GitRefused(NOTHING_TO_MERGE.format(base=base), 409)
    check = merge_check(wt, base_sha, head)
    if not check["clean"]:
        files = check["files"][:8]
        more = "" if len(check["files"]) <= 8 else f" and {len(check['files']) - 8} more"
        raise GitRefused(
            # VOCABULARY.md (25-a): two branches that change the same lines CLASH.
            f"Merging would clash in {', '.join(files) or 'some files'}{more}. Nothing was changed: "
            f"bring {base}'s changes into this branch and settle them first, then merge.", 409,
        )
    tree = check["tree"]
    message = f"Merge branch '{branch}' into {base}"
    where = _worktree_of_branch(wt, base)
    if where and not Path(where).is_dir():
        # Review (v1.375.0): a checkout of the base on a drive that is not
        # plugged in (or a folder that moved) used to crash the merge (a git
        # call whose working folder does not exist).
        raise GitRefused(
            f"{base} is checked out at {where}, a folder that is not there right now (a drive that "
            "is not plugged in, or a folder that moved), so nothing was merged. Bring it back, or "
            "merge there with git.", 409,
        )
    if where:
        place = Path(where)
        if _porcelain(place, untracked=False):
            raise GitRefused(
                f"Your checkout of {base} at {where} has changes that are not committed. Commit or "
                "put them away first; nothing was merged.", 409,
            )
        ident = [] if has_identity(place, git_env()) else default_identity()
        got = _g([*ident, "merge", "--no-ff", "--no-edit", "-m", message, branch], place, timeout=START_S)
        if not got.ok:
            _g(["merge", "--abort"], place)
            back = not _ref_sha(place, "MERGE_HEAD") and _ref_sha(place, "HEAD") == base_sha
            words = (
                "The merge did not go through, and your checkout was put back as it was."
                if back else
                f"The merge did not go through. Check your checkout of {base} at {where}."
            )
            if back and "untracked working tree files would be overwritten" in (got.err or ""):
                # Review (v1.375.0): git's own refusal, said in words.
                words = (
                    f"Your checkout of {base} at {where} has files that are not in git which the merge "
                    "would overwrite, so nothing was merged. Move them away first (Details names them)."
                )
            if got.timed_out:
                words = _timed_out_words("The merge", START_S) + " " + words
            raise GitRefused(words, 409, _masked(got.err or got.out))
        new = _ref_sha(place, "HEAD")
    else:
        ident = [] if has_identity(wt, git_env()) else default_identity()
        made = _g([*ident, "commit-tree", tree, "-p", base_sha, "-p", head, "-F", "-"], wt,
                  input=(message + "\n").encode("utf-8"))
        new = made.out.strip()
        if not made.ok or not new:
            raise GitRefused("Git could not make the merge commit.", 409, _masked(made.err))
        # Review (v1.375.0): "checked out nowhere" is read off ``git worktree
        # list``, which shows a checkout in the middle of a REBASE (or a
        # bisect) of the base as "detached" — and moving the base under it
        # broke the user's rebase at its end ("could not update
        # refs/heads/main"). git's own guard knows: a dry-run fetch into the
        # base is refused while any checkout uses it. Nothing is written.
        guard = _g(["fetch", "--dry-run", "--no-tags", "--no-write-fetch-head",
                    "--no-recurse-submodules", ".", f"{new}:refs/heads/{base}"], wt)
        if not guard.ok:
            if "refusing to fetch into branch" in (guard.err or ""):
                raise GitRefused(
                    f"{base} is in use in one of your checkouts (a rebase or a bisect may be under "
                    "way), so nothing was merged. Finish that first, then merge again.", 409,
                    _masked(guard.err),
                )
            raise GitRefused(
                f"{base} changed while merging, so nothing was changed. Merge again.", 409,
                _masked(guard.err or guard.out),
            )
        moved = _g(["update-ref", "-m", message, f"refs/heads/{base}", new, base_sha], wt)
        if not moved.ok:
            raise GitRefused(
                f"{base} changed while merging, so nothing was changed. Merge again.", 409,
                _masked(moved.err),
            )
    return {"merged": True, "into": base, "where": where, "commit": new[:12]}


# --------------------------------------------------------------------------- #
# discard: the worktree folder to the trash, the branch stays
# --------------------------------------------------------------------------- #


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def looks_like_worktree(facts: dict[str, str]) -> bool:
    """A last check before a folder is moved: it is a LINKED worktree (its
    ``.git`` is a file, not a folder) inside a ``<repo>.ij-worktrees`` folder,
    named as the facts name it. A record that points anywhere else is never
    moved."""
    wt = Path(facts.get("worktree", ""))
    name = facts.get("name", "")
    return (
        wt.is_absolute() and wt.parent.name.endswith(WORKTREES_SUFFIX)
        and (not name or wt.name == name) and (wt / ".git").is_file()
    )


#: A worktree held for a moment (a git read still running in it, a virus
#: scanner opening a new file) is retried this many times, this far apart,
#: before Discard says it is in use (the v1.341.1 lesson: a step that must
#: own a file retries a brief hold and names a long one).
RENAME_TRIES = 20
RENAME_RETRY_S = 0.25


def _rename_retrying(src: Path, dst: Path) -> None:
    """``os.rename`` that retries a brief hold; the last failure is raised."""
    for attempt in range(max(1, RENAME_TRIES)):
        try:
            os.rename(src, dst)
            return
        except OSError as exc:
            if _cross_device(exc) or attempt >= RENAME_TRIES - 1:
                raise
            time.sleep(RENAME_RETRY_S)


def _cross_device(exc: OSError) -> bool:
    """A rename that failed only because the trash is on another drive
    (Windows ERROR_NOT_SAME_DEVICE, POSIX EXDEV)."""
    import errno

    return getattr(exc, "winerror", None) == 17 or exc.errno == errno.EXDEV


IN_USE = (
    "Some files in the worktree are in use (a program or a terminal may be open in it), so "
    "nothing was moved. Close it and try again."
)


def _forget_worktree(main: str, wt: Path) -> None:
    """Make git forget THIS worktree only, once its folder has moved away:
    ``git worktree remove <path>`` (no ``--force``) drops just its record in
    the repository — and refuses, deleting nothing, if a folder is back at
    that path. Review (v1.375.0): ``git worktree prune`` forgot EVERY
    worktree whose folder was missing right then, so a user's own worktree
    on an unplugged drive lost its record (its index, its HEAD) and read
    "not a git repository" once plugged back in. On a failure nothing else
    is tried: git keeps listing ours as "prunable", which is harmless."""
    if main and Path(main).is_dir() and not wt.exists():
        _g(["worktree", "remove", str(wt)], main)


def remove_worktree(home: Any, facts: dict[str, str]) -> dict[str, Any]:
    """DISCARD (and "remove the worktree" after a merge): the worktree folder
    MOVES to ``<home>/trash/<stamp>/worktree-<name>`` — never deleted — and
    git forgets that worktree (:func:`_forget_worktree`). THE BRANCH STAYS
    (its commits are kept until the user deletes the branch themself). A
    folder in use (a program or a terminal open in it) is refused in words
    with NOTHING moved.

    The trash on ANOTHER DRIVE (review, v1.375.0): a move across drives is a
    copy and a delete, and the delete used to find a file in use only part
    of the way through — leaving a half-deleted worktree (its ``.git`` file
    gone first, so every later Discard and Delete refused it for good).
    Now the folder is first RENAMED beside itself on its own drive (one
    step, refused while a program holds a file in it, nothing moved), then
    copied to the trash (a failed copy renames it back: nothing moved), and
    only then is the renamed folder deleted; should a file there still be
    held, the full copy is in the trash and the answer names the leftover
    (``leftover``). Answers ``{moved, trash}``."""
    wt = Path(facts.get("worktree", ""))
    main = facts.get("main") or facts.get("repo") or ""
    dest, leftover = "", ""
    if wt.exists():
        if not looks_like_worktree(facts):
            raise GitRefused(NOT_A_WORKTREE, 409)
        stamp = _stamp()
        trash = Path(home) / "trash" / stamp
        target = trash / f"worktree-{wt.name}"
        n = 2
        while target.exists():
            target = trash / f"worktree-{wt.name}-{n}"
            n += 1
        trash.mkdir(parents=True, exist_ok=True)
        try:
            _rename_retrying(wt, target)
        except OSError as exc:
            if not _cross_device(exc):
                raise GitRefused(IN_USE, 409, _masked(str(exc))) from None
            stage = wt.parent / f".{wt.name}.discarding-{stamp}"
            n = 2
            while stage.exists():
                stage = wt.parent / f".{wt.name}.discarding-{stamp}-{n}"
                n += 1
            try:
                _rename_retrying(wt, stage)
            except OSError as exc1:
                raise GitRefused(IN_USE, 409, _masked(str(exc1))) from None
            try:
                shutil.copytree(stage, target, symlinks=True)
            except OSError as exc2:
                with contextlib.suppress(OSError):
                    shutil.rmtree(target)
                try:
                    os.rename(stage, wt)
                except OSError:
                    raise GitRefused(
                        f"The worktree could not be copied to the trash, and it is now at {stage} "
                        f"(rename it back to {wt.name}). Nothing in it was deleted.", 409,
                        _masked(str(exc2)),
                    ) from None
                raise GitRefused("The worktree could not be copied to the trash, so nothing was moved.",
                                 409, _masked(str(exc2))) from None
            try:
                shutil.rmtree(stage)
            except OSError:
                leftover = str(stage)
        dest = str(target)
    _forget_worktree(main, wt)
    out: dict[str, Any] = {"moved": bool(dest), "trash": dest}
    if leftover:
        out["leftover"] = leftover
    return out


# --------------------------------------------------------------------------- #
# 21-c: a proof's own copy of the folder
# --------------------------------------------------------------------------- #

#: Next leaps 21-c: the name a fix's PROOF copy starts with, beside the
#: sessions' copies in ``<repo>.ij-worktrees`` (``improve/fix_proof``).
PROOF_PREFIX = "proof-"
#: 21-c review 3: a proof copy's WHOLE folder name: ``proof-`` and a fix's
#: id (``fix_<hex>``, ``core/ids.new_id("fix")``). The sessions' copies sit
#: in the same folder named ``short_name(title)``, letters, digits and
#: hyphens only, so a session titled "Proof of concept…" is
#: ``proof-of-concept-…``: never this shape, whatever its title.
_PROOF_FOLDER = re.compile(r"proof-fix_[0-9a-f]{1,32}")


def _guarded() -> list[str]:
    from ..sandbox.room import host_git_args

    return host_git_args()


def _proof_shaped(p: Path) -> bool:
    """Named as a proof copy (:data:`_PROOF_FOLDER`, the whole name) inside a
    ``<repo>.ij-worktrees`` folder, and a real folder (never a link to
    somewhere else)."""
    return (p.is_absolute() and _PROOF_FOLDER.fullmatch(p.name) is not None
            and p.parent.name.endswith(WORKTREES_SUFFIX) and not p.is_symlink() and not os.path.isjunction(p))


def is_proof_copy(path: Any) -> bool:
    """A proof's own copy by its look: a LINKED worktree (its ``.git`` is a
    file) named as one (:func:`_proof_shaped`). Removing one also needs
    git's own record of it (:func:`drop_proof_copy`)."""
    p = Path(str(path or ""))
    return _proof_shaped(p) and (p / ".git").is_file()


def _same_place(path: Any) -> str:
    return os.path.normcase(os.path.realpath(str(path)))


def git_record_of(main: str, path: Any) -> "dict[str, Any] | None":
    """21-c review: git's OWN record of ``path`` in the repository ``main``,
    kept OUTSIDE the copy (``git worktree list --porcelain`` in ``main``),
    when it names ``path`` as one of its LINKED worktrees (never the main
    one): ``{"path", "detached", "branch"}``. What a test run in a copy did
    to the copy's own ``.git`` (pointed elsewhere, removed, a folder made in
    its place) does not change that record. None when it is not listed or
    git cannot say. BLOCKING."""
    got = _g([*_guarded(), "worktree", "list", "--porcelain"], main, reads=True)
    if not got.ok:
        return None
    records: list[dict[str, Any]] = []
    for ln in str(got.out or "").splitlines():
        if ln.startswith("worktree "):
            records.append({"path": ln[len("worktree "):], "detached": False, "branch": ""})
        elif records and ln == "detached":
            records[-1]["detached"] = True
        elif records and ln.startswith("branch "):
            records[-1]["branch"] = ln[len("branch "):]
    want = _same_place(path)
    return next((r for r in records[1:] if _same_place(r["path"]) == want), None)


def listed_by_git(main: str, path: Any) -> bool:
    """Git's own record names ``path`` as a linked worktree
    (:func:`git_record_of`). False when git cannot say. BLOCKING."""
    return git_record_of(main, path) is not None


def _writable_again(func: Any, path: Any, _exc: Any) -> None:
    """``shutil.rmtree``'s ``onexc``: a read-only file is made writable and
    removed again; anything else stays (the copy is then a leftover)."""
    import stat

    os.chmod(path, stat.S_IWRITE)
    func(path)


def _cut_link(p: Path) -> None:
    """Remove the copy's ``.git`` LINK itself (a file, a symbolic link or a
    junction: never what it names), so a copy that cannot be removed whole
    no longer reaches any repository's records. A ``.git`` FOLDER (a
    repository made inside the copy) goes with the copy."""
    link = p / ".git"
    if link.is_symlink():
        os.unlink(link)
    elif os.path.isjunction(link):
        os.rmdir(link)  # the junction only, never the folder it names
    elif link.is_file():
        try:
            os.unlink(link)
        except PermissionError:
            _writable_again(os.unlink, link, None)


def drop_proof_copy(main: str, path: Any) -> bool:
    """Remove a proof's own copy: ``git worktree remove --force`` for one
    whose ``.git`` is still git's own link (:func:`is_proof_copy` and
    ``sandbox/room.git_link_problem``) — a fresh checkout of a commit that
    Iron Jarvis made for one check, nothing of the user's in it — then git
    forgets it (:func:`_forget_worktree`). Hooks off.

    21-c review: the fix's test runs IN the copy and may point its ``.git``
    at the owner's own repository, remove it, or put a folder there. Git
    then refuses to remove the copy, even with ``--force`` (it checks the
    link first), so it stayed for good, its ``.git`` naming the owner's
    branch and index. Now a copy still there that git's OWN record names
    (:func:`listed_by_git`, outside the copy) has its link CUT first
    (:func:`_cut_link`) and is then removed as a folder (links inside it
    are removed, never followed), and git forgets it. A folder git's record
    does not name is never removed. True when it is gone.

    21-c review 3: a session's own copy of the folder sits beside the proof
    copies, named after its title, so "Proof of concept…" made a folder
    named ``proof-…`` that the sweep removed with its uncommitted work.
    Nothing is removed now unless it is a proof copy on BOTH counts: its
    whole name is a proof copy's (:func:`_proof_shaped`, ``proof-fix_<hex>``,
    a name no session can have) and git's own record shows it DETACHED, as
    :func:`proof_copy` made it (sessions sit on ``ij/…`` branches; a
    worktree with a proof copy's name on a branch is someone's work). A
    proof copy that its test moved onto a branch is therefore left, never
    removed. BLOCKING; never raises."""
    p = Path(str(path or ""))
    try:
        if not (main and Path(main).is_dir() and _proof_shaped(p)):
            return not p.exists()
        record = git_record_of(main, p)
        if record is None or not record["detached"]:
            return not p.exists()
        from ..sandbox.room import git_link_problem

        if is_proof_copy(p) and not git_link_problem(p):
            _g([*_guarded(), "worktree", "remove", "--force", str(p)], main, timeout=START_S)
        if p.exists():
            _cut_link(p)
            shutil.rmtree(p, onexc=_writable_again)
        _forget_worktree(main, p)
        return not p.exists()
    except Exception:  # noqa: BLE001 — a leftover is removed by the next proof (sweep_proof_copies)
        log.warning("a proof's copy of the folder could not be removed", exc_info=True)
        return False


#: 21-c review: a proof's copy older than this is a LEFTOVER (a proof is
#: bounded at 10 minutes): the next proof removes it.
PROOF_LEFTOVER_S = 3600.0
#: The most leftovers one sweep removes.
SWEEP_MAX = 10


def sweep_proof_copies(main: str, *, older_than_s: float = PROOF_LEFTOVER_S,
                       now: "float | None" = None) -> int:
    """21-c review: remove the proof copies beside ``main`` whose folder last
    changed more than ``older_than_s`` ago (:func:`drop_proof_copy`: only
    one git's own record names, whatever its ``.git`` now holds). A copy
    whose removal failed after its proof (a file another program held) is
    otherwise never removed: a fix whose proof was recorded is never
    proved again. A younger copy may be a check still running: left alone.
    ``now``: the wall clock the folders' times are read on (injected by a
    test). Review 3: a session's copy beside them is never one, whatever
    its title (:func:`drop_proof_copy`). At most :data:`SWEEP_MAX`. How
    many are gone. BLOCKING; never raises."""
    gone = 0
    try:
        wt_dir = worktrees_dir_for(main)
        if not wt_dir or not Path(wt_dir).is_dir():
            return 0
        moment = time.time() if now is None else float(now)
        for child in sorted(Path(wt_dir).iterdir()):
            if gone >= SWEEP_MAX:
                break
            if not _proof_shaped(child):
                continue
            try:
                age = moment - child.stat().st_mtime
            except OSError:
                continue
            if age > older_than_s and drop_proof_copy(main, child):
                gone += 1
    except Exception:  # noqa: BLE001 — tried again at the next proof
        log.warning("leftover copies of the folder could not be swept", exc_info=True)
    return gone


def proof_copy(main: str, sha: str, name: str) -> Path:
    """Next leaps 21-c: Iron Jarvis's OWN copy of the folder at commit
    ``sha``, for ONE proof (``improve/fix_proof``): ``git worktree add
    --detach <repo>.ij-worktrees/proof-<name> <sha>`` in the source folder
    ``main`` — no branch is made, the main checkout's files, index and
    branch are untouched, and no hook of the repository runs (hooks pointed
    at an empty folder, ``sandbox/room.host_git_args``). A leftover of an
    earlier proof of the same name is removed first. ``name`` is the fix's
    id (``fix_<hex>``): any other is refused before git runs (review 3: a
    copy made under another name would never be removed). Bounded by
    :data:`START_S`. Raises :class:`GitRefused` in words."""
    wt_dir = worktrees_dir_for(main)
    if not wt_dir or not Path(main).is_dir():
        raise GitRefused(NOT_A_REPO, 400)
    folder = f"{PROOF_PREFIX}{name or ''}"
    if _PROOF_FOLDER.fullmatch(folder) is None:
        raise GitRefused("The check's copy of the folder is made only under a fix's own name.", 400)
    path = Path(wt_dir) / folder
    if path.exists():
        drop_proof_copy(main, path)
        if path.exists():
            raise GitRefused("A copy of the folder from an earlier check is still there.", 409)
    try:
        Path(wt_dir).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise GitRefused("The folder for the check's copy could not be made.", 400, _masked(str(exc))) from None
    got = _g([*_guarded(), "worktree", "add", "--detach", str(path), str(sha)], main, timeout=START_S)
    if not got.ok or not is_proof_copy(path):
        drop_proof_copy(main, path)
        raise GitRefused("Git could not make the check's copy of the folder.", 409, _masked(got.err or got.out))
    return path


# --------------------------------------------------------------------------- #
# Native Swarm (v1.805.0): per-worker isolated sub-worktrees
# --------------------------------------------------------------------------- #

#: Branch prefix for temporary parallel Swarm worker worktrees.
#: Cleanup helpers ONLY delete branches matching :data:`_SWARM_BRANCH_RX` and
#: NEVER touch user branches.
SWARM_BRANCH_PREFIX = "ij/swarm/"
_SWARM_SLUG_RX = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_SWARM_BRANCH_RX = re.compile(r"^ij/swarm/([a-z0-9][a-z0-9_-]{0,47})/([a-z0-9][a-z0-9_-]{0,47})$")
_WIN_RESERVED_NAMES: frozenset[str] = frozenset({
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
})


@dataclass(frozen=True)
class WorkerWorktree:
    """One temporary isolated git worktree owned by a Swarm author worker."""

    worker: str
    path: Path
    branch: str
    base_branch: str
    base_commit: str


def _validate_swarm_slug(raw: Any, *, label: str) -> str:
    """Validate a strict lowercase slug (``[a-z0-9][a-z0-9_-]{0,47}``) that can
    never escape ``<repo>.ij-worktrees``, collide with Windows reserved device
    names, or inject git ref/path traversal."""
    text = str(raw or "").strip()
    if label == "session id" and text.startswith("build:"):
        text = text[len("build:"):]
    low = text.lower()
    if (
        not low
        or low in _WIN_RESERVED_NAMES
        or "/" in low
        or "\\" in low
        or ".." in low
        or "\x00" in low
        or _SWARM_SLUG_RX.fullmatch(low) is None
    ):
        raise GitRefused(
            f"Invalid {label} '{str(raw or '')[:40]}': use lowercase letters, digits, hyphens, or underscores.",
            400,
        )
    return low


def _is_valid_swarm_branch(branch: Any) -> bool:
    """True only when *branch* matches ``^ij/swarm/<slug>/<slug>$`` with safe non-reserved slugs."""
    if not isinstance(branch, str):
        return False
    m = _SWARM_BRANCH_RX.fullmatch(branch)
    if m is None:
        return False
    return m.group(1) not in _WIN_RESERVED_NAMES and m.group(2) not in _WIN_RESERVED_NAMES


def _is_swarm_worktree_path(wt_path: Path, wt_root: Path) -> bool:
    """True only when *wt_path* sits strictly at ``<wt_root>/<session>/<worker>``
    where ``wt_root`` ends with :data:`WORKTREES_SUFFIX`, neither ``wt_path``
    nor its parent is a link/junction, and its parent is NOT itself a git
    worktree (preventing a subdir inside a regular Build session worktree from
    ever matching)."""
    try:
        if wt_path.is_symlink() or os.path.isjunction(wt_path):
            return False
        if wt_path.parent.is_symlink() or os.path.isjunction(wt_path.parent):
            return False
        if (wt_path.parent / ".git").exists():
            return False
        resolved_root = wt_root.resolve()
        resolved_wt = wt_path.resolve()
        if not resolved_root.name.endswith(WORKTREES_SUFFIX):
            return False
        if not resolved_wt.is_relative_to(resolved_root):
            return False
        rel = resolved_wt.relative_to(resolved_root)
        return (
            len(rel.parts) == 2
            and all(
                _SWARM_SLUG_RX.fullmatch(p) is not None and p not in _WIN_RESERVED_NAMES
                for p in rel.parts
            )
        )
    except OSError:
        return False


def create_worker_worktree(
    session_folder: Path,
    worker_name: str,
    *,
    session_id: str = "",
) -> WorkerWorktree:
    """Create an isolated sub-worktree for one parallel Swarm worker.

    Creates ``<repo-parent>/<repo>.ij-worktrees/<session-slug>/<worker-slug>``
    on branch ``ij/swarm/<session-slug>/<worker-slug>`` branched off
    ``session_folder``'s current HEAD. Validates safe slug characters and
    strictly enforces containment inside :data:`WORKTREES_SUFFIX`.

    BLOCKING: callers on the event loop MUST run via ``asyncio.to_thread``.
    """
    folder = Path(session_folder)
    if not git_path():
        raise GitRefused(NO_GIT, 400)
    if not folder.is_dir():
        raise GitRefused(NOT_A_REPO, 400)
    top = _g(["rev-parse", "--show-toplevel"], folder, reads=True)
    if not top.ok or not top.out.strip():
        raise GitRefused(NOT_A_REPO, 400)
    root = _norm(top.out.strip())
    sup = _g(["rev-parse", "--show-superproject-working-tree"], root, reads=True)
    if sup.ok and sup.out.strip():
        raise GitRefused(SUBMODULE, 400)
    main, bare = _main_checkout(root)
    if bare and _norm(main) == root:
        raise GitRefused(BARE_REPO, 400)
    wt_root_str = worktrees_dir_for(main)
    if not wt_root_str:
        raise GitRefused(DRIVE_ROOT, 400)
    wt_root = Path(wt_root_str)

    worker_slug = _validate_swarm_slug(worker_name, label="worker name")
    session_slug = (
        _validate_swarm_slug(session_id, label="session id")
        if str(session_id or "").strip()
        else f"swarm-{secrets.token_hex(3)}"
    )

    base_commit = _ref_sha(folder, "HEAD")
    if not base_commit:
        raise GitRefused(NO_COMMITS, 400)
    head_sym = _g(["symbolic-ref", "--short", "-q", "HEAD"], folder, reads=True)
    base_branch = head_sym.out.strip() if head_sym.ok else ""

    branch = f"{SWARM_BRANCH_PREFIX}{session_slug}/{worker_slug}"
    session_dir = wt_root / session_slug
    if (session_dir / ".git").exists():
        raise GitRefused(f"Session worktree folder '{session_slug}' collides with an existing git worktree.", 409)
    wt_path = session_dir / worker_slug
    if not _is_swarm_worktree_path(wt_path, wt_root):
        raise GitRefused("Worker folder path is outside the session worktrees directory.", 400)

    if wt_path.exists() or _g(["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], main, reads=True).ok:
        raise GitRefused(f"Worker copy for '{worker_slug}' already exists on branch {branch}.", 409)

    try:
        session_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise GitRefused(
            f"Could not create worker folder beside the repository ({session_dir}).",
            400,
            _masked(str(exc)),
        ) from None

    got = _g([*_guarded(), "worktree", "add", "-b", branch, str(wt_path), base_commit], main, timeout=START_S)
    if not got.ok or not (wt_path / ".git").is_file():
        _undo_start(main, wt_path, branch, base_commit)
        with contextlib.suppress(OSError):
            session_dir.rmdir()
        raise GitRefused(
            f"Git could not create the worker copy for '{worker_slug}'.",
            409,
            _masked(got.err or got.out),
        )
    return WorkerWorktree(
        worker=worker_slug,
        path=wt_path,
        branch=branch,
        base_branch=base_branch,
        base_commit=base_commit,
    )


def _merge_conflicts(cwd: Path) -> list[str]:
    """Read conflicted paths while a failed merge is still active (before abort)."""
    seen: list[str] = []
    got = _g(["diff", "--name-only", "--diff-filter=U"], cwd, reads=True)
    if got.ok:
        for ln in got.out.splitlines():
            p = ln.strip()
            if p and p not in seen:
                seen.append(p)
    if not seen:
        porc = _g(["status", "--porcelain"], cwd, reads=True)
        if porc.ok:
            for ln in porc.out.splitlines():
                if len(ln) >= 4 and ln[:2] in ("UU", "AA", "DD", "AU", "UA", "DU", "UD"):
                    p = ln[3:].strip()
                    if p and p not in seen:
                        seen.append(p)
    return seen


def _symlink_target_escapes_repo(rel: str, target_raw: str) -> bool:
    """True when a committed symlink target (*target_raw*) at repo-relative path
    *rel* names a network/UNC/device path, an absolute path, a drive path, or
    traverses above the repository root (C15-A6)."""
    import posixpath

    from ..tools.base import _network_spelling

    raw = str(target_raw or "").strip()
    if not raw:
        return True
    if _network_spelling(raw):
        return True
    if raw.startswith(("/", "\\")):
        return True
    if len(raw) >= 2 and raw[0].isalpha() and raw[1] == ":":
        return True
    norm_rel = str(rel or "").replace("\\", "/").lstrip("/")
    parent = posixpath.dirname(norm_rel)
    joined = posixpath.normpath(posixpath.join(parent, raw.replace("\\", "/")))
    if joined == ".." or joined.startswith("../") or joined.startswith("/"):
        return True
    return False


def _screen_branch_commits(wt_path: Path, base_sha: str, head_sha: str) -> list[dict[str, str]]:
    """Screen EVERY commit introduced between ``merge-base(base_sha, head_sha)``
    and ``head_sha`` reading committed blobs directly from git (C15-A6: inspects
    every individual commit in ``mb..head_sha``, not only the collapsed net tree
    diff, so intermediate commits containing ``.env``, secrets, heavy deps, or
    escaping/UNC symlinks cannot enter ``--no-ff`` git history even if deleted
    in a later commit). Fail-closed on read errors. BLOCKING."""
    from .night_commit import (
        DEPENDENCY,
        LARGE,
        MAX_COMMIT_FILE_BYTES,
        SECRET,
        _heavy,
        _old_blobs,
        _text,
        parse_diff_raw,
        secret_name,
        secrets_in,
    )

    mb_res = _g(["merge-base", base_sha, head_sha], wt_path, reads=True)
    mb = mb_res.out.strip() if (mb_res.ok and mb_res.out.strip()) else base_sha
    rev_res = _g(["rev-list", "--reverse", f"{mb}..{head_sha}"], wt_path, reads=True)
    if not rev_res.ok:
        raise GitRefused("Could not inspect commits on the worker branch before merging.", 409)
    commits = [ln.strip() for ln in rev_res.out.splitlines() if ln.strip()]
    left: dict[str, str] = {}

    for commit in commits:
        dt_res = _g(
            [
                "diff-tree",
                "--no-commit-id",
                "--raw",
                "-z",
                "--no-renames",
                "--no-abbrev",
                "--ignore-submodules=dirty",
                "-r",
                "-m",
                "--first-parent",
                "--root",
                commit,
            ],
            wt_path,
            reads=True,
        )
        if not dt_res.ok:
            raise GitRefused("Could not inspect commits on the worker branch before merging.", 409)
        entries = parse_diff_raw(dt_res.out)
        to_inspect: list[tuple[str, str]] = []
        symlinks_to_inspect: list[str] = []
        for status, mode, rel in entries:
            if status == "D":
                continue
            if secret_name(rel):
                left[rel] = SECRET
                continue
            if status == "A" and _heavy(rel, wt_path):
                left[rel] = DEPENDENCY
                continue
            if mode == "120000":
                symlinks_to_inspect.append(rel)
                continue
            if mode == "160000":
                continue
            to_inspect.append((status, rel))

        if symlinks_to_inspect:
            sym_blobs = _old_blobs(wt_path, symlinks_to_inspect, commit)
            for rel in symlinks_to_inspect:
                raw_bytes = sym_blobs.get(rel)
                if raw_bytes is None:
                    left[rel] = "symlink"
                    continue
                target_raw = raw_bytes.decode("utf-8", errors="replace")
                if _symlink_target_escapes_repo(rel, target_raw):
                    left[rel] = "symlink"

        if to_inspect:
            new_blobs = _old_blobs(wt_path, [rel for _st, rel in to_inspect], commit)
            non_added = [rel for st, rel in to_inspect if st != "A"]
            old_blobs = _old_blobs(wt_path, non_added, f"{commit}^") if non_added else {}
            for status, rel in to_inspect:
                data = new_blobs.get(rel)
                if data is None:
                    continue
                if len(data) > MAX_COMMIT_FILE_BYTES:
                    left[rel] = LARGE
                    continue
                text = _text(data)
                if text is None:
                    continue
                found = secrets_in(text)
                if found and status != "A" and rel in old_blobs:
                    before = _text(old_blobs[rel]) or ""
                    found -= secrets_in(before)
                if found:
                    left[rel] = SECRET
    return [{"path": rel, "why": left[rel]} for rel in sorted(left)]


def merge_worker_worktree(
    session_folder: Path,
    wt: WorkerWorktree,
    *,
    message: str = "",
) -> dict[str, Any]:
    """Commit clean changes in *wt* (refusing/excluding secret files via
    :func:`night_commit.screen`), screen all worker branch commits, and merge
    ``--no-ff`` into *session_folder*.

    On any merge conflict, runs ``git merge --abort`` cleanly so *session_folder*
    is NEVER left dirty or half-merged, and returns
    ``{"ok": False, "conflicts": [...], "summary": ...}``.

    BLOCKING: callers on the event loop MUST run via ``asyncio.to_thread``.
    """
    from .night_commit import check_commit, screen

    folder = Path(session_folder)
    if not _is_valid_swarm_branch(wt.branch):
        raise GitRefused("Refusing to merge a branch outside ij/swarm/<session>/<worker>.", 400)
    if not wt.path.is_dir() or not (wt.path / ".git").is_file():
        raise GitRefused(f"Worker copy for '{wt.worker}' is no longer present.", 409)
    if not folder.is_dir():
        raise GitRefused(NOT_A_REPO, 400)

    safe = _guarded()

    # Verify worker worktree is still checked out on its own ij/swarm/ branch
    # (never committing onto a detached HEAD or a switched user branch).
    wt_head_sym = _g(["symbolic-ref", "-q", "HEAD"], wt.path, reads=True)
    if not wt_head_sym.ok or wt_head_sym.out.strip() != f"refs/heads/{wt.branch}":
        where = wt_head_sym.out.strip() if wt_head_sym.ok else "a detached commit"
        return {
            "ok": False,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": [],
            "excluded": [],
            "files": [],
            "summary": (
                f"Worker {wt.worker}'s folder is on {where} instead of {wt.branch}; "
                "refusing to commit or merge."
            ),
        }

    left_out: list[dict[str, str]] = []
    committed_on_worker = False

    # 1. Stage and screen any uncommitted worker edits (never auto-committing
    #    .env, *.pem, *.key, secrets.*, secret-shaped values, heavy deps, >50 MB).
    if _porcelain(wt.path):
        added = _g([*safe, "add", "-A"], wt.path, timeout=START_S)
        if not added.ok:
            _g([*safe, "reset", "-q"], wt.path)
            return {
                "ok": False,
                "merged": False,
                "commit": "",
                "branch": wt.branch,
                "conflicts": [],
                "excluded": [],
                "files": [],
                "summary": f"Could not stage changes from {wt.worker}: {_masked(added.err or added.out, 300)}",
            }
        try:
            left_out = list(screen(wt.path) or [])
        except GitRefused as exc:
            _g([*safe, "reset", "-q"], wt.path)
            return {
                "ok": False,
                "merged": False,
                "commit": "",
                "branch": wt.branch,
                "conflicts": [],
                "excluded": [],
                "files": [],
                "summary": str(exc),
            }
        except Exception as exc:  # noqa: BLE001 — unscreened files are never committed
            _g([*safe, "reset", "-q"], wt.path)
            return {
                "ok": False,
                "merged": False,
                "commit": "",
                "branch": wt.branch,
                "conflicts": [],
                "excluded": [],
                "files": [],
                "summary": f"Could not check files before commit ({type(exc).__name__}); nothing was committed.",
            }
        if _g([*safe, "diff", "--cached", "--quiet"], wt.path, reads=True).code != 0:
            commit_msg = clean_message(message) or f"Swarm worker {wt.worker}: apply changes"
            ident = [] if has_identity(wt.path, git_env()) else default_identity()
            got = None
            for attempt in range(max(1, COMMIT_LOCK_TRIES)):
                got = _g(
                    [*safe, *ident, "commit", "-q", "--no-verify", "-F", "-"],
                    wt.path,
                    timeout=START_S,
                    input=(commit_msg + "\n").encode("utf-8"),
                )
                if got.ok or not _is_transient_git_lock(got) or attempt >= COMMIT_LOCK_TRIES - 1:
                    break
                time.sleep(COMMIT_LOCK_RETRY_S)
            if got is None or not got.ok:
                _g([*safe, "reset", "-q"], wt.path)
                return {
                    "ok": False,
                    "merged": False,
                    "commit": "",
                    "branch": wt.branch,
                    "conflicts": [],
                    "excluded": left_out,
                    "files": [],
                    "summary": f"Could not commit changes for {wt.worker}.",
                }
            # Belt-and-suspenders post-commit screen (fail closed on error).
            try:
                bad = list(check_commit(wt.path) or [])
            except Exception as exc:  # noqa: BLE001 — an unchecked commit is never kept
                bad = [{"path": "?", "why": f"could not be checked ({type(exc).__name__})"}]
            if bad:
                _g([*safe, "reset", "-q", "--soft", "HEAD~1"], wt.path)
                _g([*safe, "reset", "-q"], wt.path)
                names = ", ".join(str(b.get("path") or "") for b in bad[:5])
                return {
                    "ok": False,
                    "merged": False,
                    "commit": "",
                    "branch": wt.branch,
                    "conflicts": [],
                    "excluded": left_out or bad,
                    "files": [],
                    "summary": f"Refused to commit disallowed files ({names}); nothing was merged.",
                }
            committed_on_worker = True

    wt_head = _ref_sha(wt.path, f"refs/heads/{wt.branch}")
    session_before = _ref_sha(folder, "HEAD")
    if not wt_head or not session_before:
        return {
            "ok": False,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": [],
            "excluded": left_out,
            "files": [],
            "summary": "Could not resolve commit state before merging.",
        }

    # Nothing ahead of session_folder HEAD.
    if _g(["merge-base", "--is-ancestor", wt_head, session_before], folder, reads=True).ok:
        if left_out and not committed_on_worker:
            names = ", ".join(str(x.get("path") or "") for x in left_out[:5])
            return {
                "ok": False,
                "merged": False,
                "commit": "",
                "branch": wt.branch,
                "conflicts": [],
                "excluded": left_out,
                "files": [],
                "summary": f"Refused to commit excluded secret or disallowed files ({names}); nothing was merged.",
            }
        return {
            "ok": True,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": [],
            "excluded": left_out,
            "files": [],
            "summary": f"No new changes to merge from {wt.worker}.",
        }

    # Screen ALL commits on wt.branch ahead of merge-base (catches secrets the
    # worker manually committed directly via git commit!).
    try:
        branch_bad = _screen_branch_commits(wt.path, session_before, wt_head)
    except Exception as exc:  # noqa: BLE001 — unscreened branch is never merged
        return {
            "ok": False,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": [],
            "excluded": left_out,
            "files": [],
            "summary": f"Could not screen commits on {wt.branch} ({type(exc).__name__}); nothing was merged.",
        }
    if branch_bad:
        names = ", ".join(str(x.get("path") or "") for x in branch_bad[:5])
        merged_excluded = [*left_out, *[x for x in branch_bad if x not in left_out]]
        return {
            "ok": False,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": [],
            "excluded": merged_excluded,
            "files": [],
            "summary": f"Refused to merge {wt.worker}: committed disallowed or secret files ({names}).",
        }

    # Never merge into a session folder that already has a merge in progress or
    # uncommitted tracked edits (never abort a user's pre-existing merge!).
    if _ref_sha(folder, "MERGE_HEAD"):
        return {
            "ok": False,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": [],
            "excluded": left_out,
            "files": [],
            "summary": "Session folder already has a merge in progress; finish or abort it before merging.",
        }
    if _porcelain(folder, untracked=False):
        return {
            "ok": False,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": [],
            "excluded": left_out,
            "files": [],
            "summary": "Session folder has uncommitted changes; commit or settle them before merging.",
        }

    merge_msg = clean_message(message) or f"Merge swarm worker '{wt.worker}' ({wt.branch})"
    ident = [] if has_identity(folder, git_env()) else default_identity()
    got = _g(
        [*safe, *ident, "merge", "--no-ff", "--no-edit", "--no-verify", "-m", merge_msg, wt.branch],
        folder,
        timeout=START_S,
    )
    if not got.ok:
        conflicts = _merge_conflicts(folder)
        if _ref_sha(folder, "MERGE_HEAD") or conflicts:
            _g([*safe, "merge", "--abort"], folder)
        clean_after = not _ref_sha(folder, "MERGE_HEAD") and _ref_sha(folder, "HEAD") == session_before
        if conflicts:
            listed = ", ".join(conflicts[:8])
            more = "" if len(conflicts) <= 8 else f" and {len(conflicts) - 8} more"
            summary = (
                f"Merging {wt.worker} clashed in {listed}{more}; merge aborted cleanly so the session folder is unchanged."
                if clean_after
                else f"Merging {wt.worker} clashed in {listed}{more}."
            )
        else:
            summary = (
                f"Merging {wt.worker} did not go through; the session folder was left unchanged."
                if clean_after
                else f"Merging {wt.worker} did not go through."
            )
        return {
            "ok": False,
            "merged": False,
            "commit": "",
            "branch": wt.branch,
            "conflicts": conflicts,
            "excluded": left_out,
            "files": [],
            "summary": summary,
        }

    merge_sha = _ref_sha(folder, "HEAD")
    diff_files = _g(["diff-tree", "--no-commit-id", "--name-only", "-r", "-m", "--first-parent", merge_sha], folder, reads=True)
    merged_files = [ln.strip() for ln in diff_files.out.splitlines() if ln.strip()] if diff_files.ok else []
    note = ""
    if left_out:
        note = f" (excluded {len(left_out)} disallowed file{'s' if len(left_out) != 1 else ''})"
    return {
        "ok": True,
        "merged": True,
        "commit": merge_sha[:12],
        "branch": wt.branch,
        "conflicts": [],
        "excluded": left_out,
        "files": merged_files,
        "summary": f"Merged {wt.worker} ({len(merged_files)} file{'s' if len(merged_files) != 1 else ''} changed, commit {merge_sha[:12]}){note}.",
    }


def cleanup_worker_worktree(
    session_folder: Path,
    wt: WorkerWorktree,
    *,
    delete_branch: bool = True,
) -> None:
    """Remove ONLY a temporary Swarm worker worktree and its ``ij/swarm/...``
    branch. Verifies ``wt.branch`` matches ``^ij/swarm/<slug>/<slug>$``,
    confirms path containment under ``<repo>.ij-worktrees/<session>/<worker>``,
    and requires a matching linked-worktree record in ``git worktree list``
    before deleting anything on disk so a subdir of another session's worktree
    or user checkout can NEVER be touched.

    BLOCKING: callers on the event loop MUST run via ``asyncio.to_thread``.
    """
    if not _is_valid_swarm_branch(wt.branch):
        raise GitRefused("Refusing to clean up a branch outside ij/swarm/<session>/<worker>.", 400)
    folder = Path(session_folder)
    top = _g(["rev-parse", "--show-toplevel"], folder, reads=True)
    if not top.ok or not top.out.strip():
        raise GitRefused(NOT_A_REPO, 400)
    root = _norm(top.out.strip())
    main, _bare = _main_checkout(root)
    wt_root_str = worktrees_dir_for(main)
    if not wt_root_str:
        raise GitRefused(DRIVE_ROOT, 400)
    wt_root = Path(wt_root_str)
    if not _is_swarm_worktree_path(wt.path, wt_root):
        raise GitRefused("Refusing to remove a folder outside the temporary swarm worktrees directory.", 400)
    if _same_place(wt.path) in (_same_place(main), _same_place(folder)):
        raise GitRefused("Refusing to remove the active checkout.", 400)

    safe = _guarded()
    if wt.path.exists():
        # Match drop_proof_copy: git's own out-of-tree record MUST name wt.path
        # as a linked worktree on a swarm branch (never a subdir of another
        # Build session's worktree or an unrelated directory).
        rec = git_record_of(main, wt.path)
        if rec is None:
            raise GitRefused(
                "Refusing to remove a folder that is not registered as a linked swarm worktree.",
                409,
            )
        rec_branch = str(rec.get("branch") or "")
        if rec_branch and rec_branch != f"refs/heads/{wt.branch}" and not rec_branch.startswith(
            f"refs/heads/{SWARM_BRANCH_PREFIX}"
        ):
            raise GitRefused(
                f"Refusing to remove a worktree checked out on non-swarm branch '{rec_branch}'.",
                409,
            )
        _g([*safe, "worktree", "remove", "--force", str(wt.path)], main, timeout=START_S)
        if wt.path.exists():
            for attempt in range(max(1, COMMIT_LOCK_TRIES)):
                try:
                    _cut_link(wt.path)
                    shutil.rmtree(wt.path, onexc=_writable_again)
                    break
                except OSError:
                    if attempt >= COMMIT_LOCK_TRIES - 1:
                        raise
                    time.sleep(COMMIT_LOCK_RETRY_S)
    _forget_worktree(main, wt.path)

    with contextlib.suppress(OSError):
        wt.path.parent.rmdir()

    if delete_branch and _is_valid_swarm_branch(wt.branch):
        if not _worktree_of_branch(Path(main), wt.branch):
            if _g(["show-ref", "--verify", "--quiet", f"refs/heads/{wt.branch}"], main, reads=True).ok:
                _g([*safe, "branch", "-D", wt.branch], main, timeout=QUICK_S)


__all__ = [
    "BRANCH_PREFIX",
    "GitRefused",
    "SWARM_BRANCH_PREFIX",
    "TURN_BRANCH",
    "TurnBranch",
    "WorkerWorktree",
    "branch_changes",
    "branch_point",
    "clean_git_record",
    "cleanup_worker_worktree",
    "commit",
    "commit_files",
    "compare_url",
    "create_pr",
    "create_worker_worktree",
    "current",
    "facts_of",
    "gh_path",
    "gh_state",
    "git_path",
    "in_worktree",
    "inspect_folder",
    "merge",
    "merge_check",
    "merge_worker_worktree",
    "pr_status",
    "prompt_line",
    "push",
    "remove_worktree",
    "set_turn_branch",
    "start",
    "status",
    "view",
]
