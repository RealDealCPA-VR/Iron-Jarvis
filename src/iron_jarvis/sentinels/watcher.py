"""Polling filesystem watcher — dependency-light + injectable.

The filesystem Sentinel notices new/changed files by POLLING on a cadence: it
stats the configured path/glob and diffs the result against the last seen state.
This deliberately avoids the ``watchdog`` package (or any new dependency) — only
stdlib ``glob``/``os.stat`` are used. The scan function is injectable so tests
are fully deterministic (a fake scanner returns whatever mtimes the test wants).

A "change" is a file that is NEW (a path not in the seen state) or MODIFIED (a
path whose mtime is strictly newer than the seen mtime). Deletions are not
surfaced as work; they simply drop out of the seen state.
"""

from __future__ import annotations

import fnmatch
import glob as _glob
import os
from pathlib import Path
from typing import Callable

from ..core.fs_policy import fs_path_allowed, is_protected_path

#: A scanner maps a (path, glob) watch spec to ``{filepath: mtime}``. The default
#: stats the real filesystem; tests inject their own for determinism.
Scanner = Callable[[str, "str | None"], "dict[str, float]"]

#: Cap the number of files a single scan will track, so a Sentinel pointed at a
#: huge tree cannot bloat ``last_state_json`` (and the proposal rationale).
_MAX_FILES = 5000

#: Glob metacharacters that mark a path as already being a pattern.
_GLOB_CHARS = "*?["

#: DC-P2-1: heavy VCS/dependency/cache directories pruned during recursive
#: sentinel walks so ``**/*`` never descends into ``.git`` or ``node_modules``.
_PRUNED_DIRS = frozenset({
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".next",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
})


def _pruned_dir_names() -> frozenset[str]:
    return frozenset(os.path.normcase(d) for d in _PRUNED_DIRS)


def _walk_pruned_glob(base: Path, pattern: str):
    """Yield files under ``base`` matching recursive ``pattern`` while pruning
    heavy directories (``.git``, ``node_modules``, etc.) in place."""
    norm_pat = pattern.replace("\\", "/")
    # Support patterns like "**/*.md", "sub/**/*.py", "**"
    pruned = _pruned_dir_names()
    # Pre-validate pattern syntax with Path.glob semantics (raises ValueError on
    # absolute/empty patterns just like Path.glob does).
    if not pattern or os.path.isabs(pattern):
        raise ValueError(f"Unacceptable pattern: {pattern!r}")
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [
            d
            for d in dirnames
            if os.path.normcase(d) not in pruned
            and not os.path.islink(os.path.join(dirpath, d))
            and not getattr(os.path, "isjunction", lambda _p: False)(os.path.join(dirpath, d))
        ]
        rel_dir = os.path.relpath(dirpath, base).replace("\\", "/")
        for fname in filenames:
            rel_posix = fname if rel_dir == "." else f"{rel_dir}/{fname}"
            # Match both standard PurePosixPath.match-style and "**/" prefix
            # (fnmatch alone doesn't match "**/*.md" against top-level "a.md").
            matched = fnmatch.fnmatch(rel_posix, norm_pat)
            if not matched and norm_pat.startswith("**/"):
                matched = fnmatch.fnmatch(rel_posix, norm_pat[3:])
            if not matched and "/**/" in norm_pat:
                matched = fnmatch.fnmatch(rel_posix, norm_pat.replace("/**/", "/"))
            if matched:
                yield Path(dirpath) / fname


def validate_watch_spec(path: str, pattern: str | None = None) -> None:
    """DC-P2-1: validate a file-sentinel watch spec in O(1) without scanning
    up to 5,000 files at add()/update() time. Mirrors ``default_scanner``'s
    error conditions (``FileNotFoundError`` for missing root, ``ValueError`` /
    ``NotImplementedError`` for invalid glob pattern)."""
    if not path:
        return
    base = Path(path).expanduser()
    if not any(ch in path for ch in _GLOB_CHARS) and not base.exists():
        raise FileNotFoundError(f"watch root not found: {path}")
    if pattern:
        if os.path.isabs(pattern):
            raise ValueError(f"Non-relative pattern {pattern!r}")
        # Trigger pathlib's own pattern validation without enumerating the tree.
        it = base.glob(pattern)
        next(it, None)
    elif any(ch in path for ch in _GLOB_CHARS):
        it = _glob.iglob(os.path.expanduser(path), recursive=True)
        next(it, None)


def stat_scanner(path: str, pattern: str | None = None) -> dict[str, list[float]]:
    """Leap 05-a: :func:`default_scanner` with each file's SIZE beside its
    time, ``{filepath: [mtime, size]}`` — what a rule-mode watcher compares
    across two scans so a file still being written never starts a rule. The
    same resolution rules, policy checks and cap (it is the same scan)."""
    out: dict[str, list[float]] = {}
    for fp in default_scanner(path, pattern):
        try:
            st = os.stat(fp)
        except OSError:
            continue
        out[fp] = [st.st_mtime, float(st.st_size)]
    return out


def stat_of(value: object) -> tuple[float, "float | None"]:
    """``(mtime, size)`` from a scan value: a plain mtime (an older or an
    injected scanner: size unknown) or ``[mtime, size]``."""
    if isinstance(value, (list, tuple)) and value:
        try:
            size = float(value[1]) if len(value) > 1 and value[1] is not None else None
            return float(value[0]), size
        except (TypeError, ValueError):
            return 0.0, None
    try:
        return float(value), None  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0, None


def default_scanner(path: str, pattern: str | None = None) -> dict[str, float]:
    """Stat-based scan returning ``{filepath: mtime}`` for the watch spec.

    Resolution rules (dependency-light, stdlib only):
      * ``pattern`` given     → glob ``pattern`` under ``path`` (recursive ``**``
        supported), e.g. path=``~/notes`` pattern=``**/*.md``.
      * ``path`` is a glob    → expand it directly (recursive), e.g. ``*.log``.
      * ``path`` is a dir     → its immediate file children.
      * ``path`` is a file    → just that file (if it exists).

    Only regular files are returned. Unreadable entries are skipped. The ONE
    exception raised on purpose (v1.231.0, audit AE7): a configured root that
    does not exist raises ``FileNotFoundError`` — an empty ``{}`` for a
    vanished USB stick / OneDrive folder read as "every file was deleted",
    the service recorded it as the new baseline, and the replug re-fired for
    every untouched file. A path that is itself a glob keeps the old
    behaviour (it can legitimately match nothing).
    """
    if not path:
        return {}
    base = Path(path).expanduser()
    if not any(ch in path for ch in _GLOB_CHARS) and not base.exists():
        raise FileNotFoundError(f"watch root not found: {path}")
    if pattern:
        if "**" in pattern and base.is_dir():
            matches = _walk_pruned_glob(base, pattern)
        else:
            matches = base.glob(pattern)
    elif any(ch in path for ch in _GLOB_CHARS):
        matches = (Path(p) for p in _glob.glob(os.path.expanduser(path), recursive=True))
    elif base.is_dir():
        matches = base.iterdir()
    elif base.is_file():
        matches = [base]
    else:
        matches = []

    out: dict[str, float] = {}
    for p in matches:
        try:
            if not p.is_file():
                continue
            sp = str(p)
            # Same fs_policy every other reader honors: never watch protected
            # (secret/key) paths or anything outside IRONJARVIS_FS_ALLOWLIST.
            if is_protected_path(sp) or not fs_path_allowed(sp):
                continue
            out[sp] = p.stat().st_mtime
        except OSError:
            continue
        if len(out) >= _MAX_FILES:
            break
    return out


def diff_state(
    previous: dict[str, float], current: dict[str, float]
) -> list[dict]:
    """Return the NEW/MODIFIED files in ``current`` versus ``previous``.

    Each item is ``{"path": str, "mtime": float, "change": "new"|"modified"}``.
    A file is *new* when its path is absent from ``previous``; *modified* when its
    mtime is strictly newer. Unchanged files and deletions yield nothing.
    """
    changed: list[dict] = []
    for fp, mtime in current.items():
        prev = previous.get(fp)
        if prev is None:
            changed.append({"path": fp, "mtime": mtime, "change": "new"})
        elif mtime > prev:
            changed.append({"path": fp, "mtime": mtime, "change": "modified"})
    return changed
