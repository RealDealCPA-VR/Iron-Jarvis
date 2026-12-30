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
import stat
from pathlib import Path
from typing import Callable

from ..core.fs_policy import fs_path_allowed, fs_read_ok, is_protected_path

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


_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
_IO_REPARSE_TAG_SYMLINK = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)


def _is_link_or_junction(path: str) -> bool:
    """True for POSIX symlinks and Windows symlinks / NTFS directory junctions,
    without false-flagging Windows cloud placeholder reparse points (OneDrive
    Files-On-Demand)."""
    if os.path.islink(path):
        return True
    isj = getattr(os.path, "isjunction", None)
    if isj is not None:
        try:
            if isj(path):
                return True
        except OSError:
            pass
    try:
        st = os.lstat(path)
        tag = getattr(st, "st_reparse_tag", 0) or 0
        if tag:
            return tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT)
        if isj is None and (getattr(st, "st_file_attributes", 0) & 0x400):
            return True
    except OSError:
        pass
    return False


def _match_segments(rel_parts: tuple[str, ...], pat_parts: tuple[str, ...]) -> bool:
    """Match *rel_parts* against *pat_parts* with ``Path.glob`` segment semantics:
    ``*`` / ``?`` / ``[...]`` match within ONE path segment (never crossing ``/``),
    while a standalone ``**`` segment matches 0 or more path segments."""
    n = len(rel_parts)
    m = len(pat_parts)
    # Small DP over segment indices (paths are shallow, typically <= 12 segments).
    dp = [False] * (m + 1)
    dp[m] = True
    for j in range(m - 1, -1, -1):
        if pat_parts[j] == "**":
            dp[j] = dp[j + 1]
    for i in range(n - 1, -1, -1):
        nxt = [False] * (m + 1)
        seg = rel_parts[i]
        for j in range(m - 1, -1, -1):
            p = pat_parts[j]
            if p == "**":
                # Match 0 segments (nxt[j + 1]) OR consume seg (dp[j]).
                nxt[j] = nxt[j + 1] or dp[j]
            elif fnmatch.fnmatch(seg, p):
                nxt[j] = dp[j + 1]
        dp = nxt
    return dp[0]


def _split_glob_path(path: str) -> tuple[Path, str] | None:
    """Split a glob path like ``/dir/sub/**/*.py`` into ``(base_dir, rel_pattern)``
    at the first segment containing a glob metacharacter."""
    expanded = os.path.expanduser(path)
    parts = Path(expanded).parts
    if not parts:
        return None
    first_glob = next(
        (i for i, part in enumerate(parts) if any(ch in part for ch in _GLOB_CHARS)),
        None,
    )
    if first_glob is None:
        return None
    base = Path(".") if first_glob == 0 else Path(*parts[:first_glob])
    rel_pat = "/".join(parts[first_glob:])
    return base, rel_pat


def _validate_relative_pattern(pattern: str) -> None:
    """C11-B11: reject absolute patterns, ``..`` traversal segments, drive
    prefixes (``:``), leading slashes, and NUL bytes in sentinel globs."""
    if not pattern:
        return
    if "\x00" in pattern:
        raise ValueError(f"Non-relative pattern {pattern!r}")
    if os.path.isabs(pattern) or Path(pattern).is_absolute():
        raise ValueError(f"Non-relative pattern {pattern!r}")
    if ":" in pattern or pattern.startswith(("/", "\\")):
        raise ValueError(f"Non-relative pattern {pattern!r}")
    segs = pattern.replace("\\", "/").split("/")
    if any(seg == ".." for seg in segs):
        raise ValueError(f"Non-relative pattern {pattern!r}")


def _has_link_or_junction_between(path: Path, root: Path) -> bool:
    """True if *path* or any ancestor strictly below *root* is a symlink or
    NTFS directory junction (C11-B11)."""
    if _is_link_or_junction(str(path)):
        return True
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        return True
    cur = root
    for seg in rel_parts:
        cur = cur / seg
        if _is_link_or_junction(str(cur)):
            return True
    return False


_POSIX_OS_SYMLINK_DIRS: frozenset[str] = frozenset(
    {"/var", "/tmp", "/etc", "/bin", "/sbin", "/lib", "/lib64"}
)


def _is_unc_or_device_path(raw: str) -> bool:
    r"""C22-C14: lexically reject UNC shares (``\\``, ``//``, ``\/``, ``/\``),
    Win32/NT device prefixes (``\\?\``, ``\\.\``, ``\??\``, ``/??/``), and
    NUL bytes BEFORE any ``Path.exists()`` / ``os.stat()`` / glob call."""
    if not isinstance(raw, str) or "\x00" in raw:
        return True
    norm = raw.lstrip().replace("/", "\\")
    return norm.startswith(("\\\\", "\\??\\")) or norm == "\\??"


def _has_ancestor_link_or_junction(path: Path) -> bool:
    """C22-C14: True when *path* or any of its non-OS-root ancestors is a
    symlink or NTFS directory junction (closes single-file watches reaching
    through an ancestor junction)."""
    if _is_link_or_junction(str(path)):
        return True
    for parent in path.parents:
        if parent == parent.parent:
            break
        sp = str(parent)
        if os.name != "nt" and sp in _POSIX_OS_SYMLINK_DIRS:
            continue
        if _is_link_or_junction(sp):
            return True
    return False


def _walk_pruned_glob(base: Path, pattern: str):
    """Yield files under ``base`` matching ``pattern`` (both recursive ``**``
    and non-``**`` multi-segment patterns, C22-C14) while pruning heavy
    directories (``.git``, ``node_modules``, etc.) and symlinks/junctions
    in place BEFORE descending, preserving ``Path.glob`` segment semantics."""
    if not pattern:
        raise ValueError(f"Unacceptable pattern: {pattern!r}")
    _validate_relative_pattern(pattern)
    norm_pat = pattern.replace("\\", "/")
    if norm_pat.endswith("/"):
        return  # directory-only pattern matches no regular files
    pat_parts = tuple(p for p in norm_pat.split("/") if p and p != ".")
    if not pat_parts:
        return
    has_doublestar = "**" in pat_parts
    max_dir_depth = len(pat_parts) - 1
    pruned = _pruned_dir_names()
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        rel_dir = os.path.relpath(dirpath, base).replace("\\", "/")
        dir_parts = () if rel_dir == "." else tuple(rel_dir.split("/"))
        depth = len(dir_parts)
        if not has_doublestar and depth >= max_dir_depth:
            dirnames[:] = []
        else:
            next_seg_pat = None if has_doublestar else pat_parts[depth]
            dirnames[:] = [
                d
                for d in dirnames
                if os.path.normcase(d) not in pruned
                and (next_seg_pat is None or fnmatch.fnmatch(d, next_seg_pat))
                and not _is_link_or_junction(os.path.join(dirpath, d))
            ]
        for fname in filenames:
            full = os.path.join(dirpath, fname)
            if _is_link_or_junction(full):
                continue
            if _match_segments((*dir_parts, fname), pat_parts):
                yield Path(full)


def validate_watch_spec(path: str, pattern: str | None = None) -> None:
    """DC-P2-1 / C11-B11 / C22-C14: validate a file-sentinel watch spec in
    pure O(1) without enumerating ``base`` or descending into subdirectories.
    Rejects UNC/NT-device paths lexically BEFORE ``base.exists()`` (zero SMB
    I/O). Mirrors ``default_scanner``'s error conditions (``FileNotFoundError``
    for missing root, ``ValueError`` for UNC/device, non-relative, or traversal
    pattern)."""
    if not path:
        return
    if "\x00" in path:
        raise ValueError(f"Invalid watch path {path!r}")
    if _is_unc_or_device_path(path):
        raise ValueError(f"Network share or device paths cannot be watched: {path!r}")
    base = Path(path).expanduser()
    if not any(ch in path for ch in _GLOB_CHARS) and not base.exists():
        raise FileNotFoundError(f"watch root not found: {path}")
    if any(ch in path for ch in _GLOB_CHARS):
        if any(seg == ".." for seg in path.replace("\\", "/").split("/")):
            raise ValueError(f"Non-relative pattern {path!r}")
        split = _split_glob_path(path)
        if split is not None:
            _validate_relative_pattern(split[1])
    if pattern:
        _validate_relative_pattern(pattern)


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
    if not path or "\x00" in path:
        return {}
    if _is_unc_or_device_path(path):
        raise ValueError(f"Network share or device paths cannot be watched: {path!r}")
    base = Path(path).expanduser()
    if not any(ch in path for ch in _GLOB_CHARS) and not base.exists():
        raise FileNotFoundError(f"watch root not found: {path}")
    walk_root: Path | None = None
    single_file_watch = False
    if pattern:
        if (
            "\x00" in pattern
            or os.path.isabs(pattern)
            or Path(pattern).is_absolute()
            or ":" in pattern
            or pattern.startswith(("/", "\\"))
        ):
            raise ValueError(f"Non-relative pattern {pattern!r}")
        if any(seg == ".." for seg in pattern.replace("\\", "/").split("/")):
            return {}
        walk_root = base
        if base.is_dir():
            matches = _walk_pruned_glob(base, pattern)
        else:
            matches = []
    elif any(ch in path for ch in _GLOB_CHARS):
        if any(seg == ".." for seg in path.replace("\\", "/").split("/")):
            return {}
        split = _split_glob_path(path)
        if split is not None:
            if any(seg == ".." for seg in split[1].replace("\\", "/").split("/")):
                return {}
            walk_root = split[0]
            if split[0].is_dir():
                matches = _walk_pruned_glob(split[0], split[1])
            else:
                matches = []
        else:
            matches = []
    elif base.is_dir():
        walk_root = base
        matches = base.iterdir()
    elif base.is_file():
        single_file_watch = True
        matches = [base]
    else:
        matches = []

    root_resolved: Path | None = None
    if walk_root is not None:
        try:
            root_resolved = walk_root.resolve()
        except OSError:
            return {}

    out: dict[str, float] = {}
    for p in matches:
        try:
            sp = str(p)
            if _is_link_or_junction(sp):
                continue
            if single_file_watch and _has_ancestor_link_or_junction(p):
                continue
            if walk_root is not None and _has_link_or_junction_between(p, walk_root):
                continue
            if root_resolved is not None and not p.resolve().is_relative_to(root_resolved):
                continue
            if not p.is_file():
                continue
            # Same fs_policy every other reader honors: never watch protected
            # (secret/key) paths or anything outside IRONJARVIS_FS_ALLOWLIST.
            if is_protected_path(sp) or not fs_path_allowed(sp):
                continue
            ok_read, _why = fs_read_ok(sp)
            if not ok_read:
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
