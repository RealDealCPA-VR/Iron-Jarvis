"""Centralized safe filesystem path, lexical UNC/device, and symlink/NTFS junction
choke point (Pattern 2).

Pure stdlib (+ sibling :mod:`.pathcase` inside ``core``): zero third-party
dependencies and zero upward imports into ``tools/`` or higher packages so
``core`` remains the eager-import-free base of the dependency graph.

Design invariants:
- Lexical UNC/device checks NEVER touch the filesystem (zero SMB/NTLM I/O).
- Symlink/junction checks are Linux- and Windows-portable (zero bare
  ``os.path.isjunction(`` calls) and use a single ``os.lstat`` fast path
  (preserving ``PERF-2``) while honoring test monkeypatches on
  ``os.path.islink``, ``os.path.isjunction``, ``Path.is_symlink``, and
  ``Path.is_junction``.
- Windows reparse points distinguish name-surrogate links (NTFS junctions
  ``0xA0000003``, symlinks ``0xA000000C``, WSL symlinks ``0xA000001D``) from
  same-file cloud placeholders (OneDrive Files On-Demand ``0x9000?01A``,
  ProjFS ``0x9000001C``, WOF/dedup) via ``allow_cloud_placeholders``.
- Ancestor and multi-hop link walkers always traverse TOP-DOWN before any
  ``Path.resolve()`` or child ``lstat()`` so a junction pointing at a remote
  UNC share is refused before Windows can initiate an SMB/NTLM handshake.
"""

from __future__ import annotations

import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import pathcase

#: Standard POSIX top-level OS symlink directories (e.g. macOS ``/var`` ->
#: ``/private/var``, ``/tmp`` -> ``/private/tmp``, ``/etc`` -> ``/private/etc``).
#: Never exempted on Windows.
POSIX_OS_SYMLINK_DIRS: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})

#: Default hop limit for iterative top-down symlink/junction walkers.
DEFAULT_MAX_LINK_HOPS: int = 16

#: Windows reparse-point metadata constants (stdlib-safe off Windows).
FILE_ATTRIBUTE_REPARSE_POINT: int = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
IO_REPARSE_TAG_MOUNT_POINT: int = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)
IO_REPARSE_TAG_SYMLINK: int = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
#: WinNT ``IsReparseTagNameSurrogate`` bit (0x20000000): set on junctions,
#: symlinks, and WSL symlinks; clear on OneDrive cloud placeholders, ProjFS,
#: WOF compression, and deduplication reparse points.
REPARSE_TAG_NAME_SURROGATE_BIT: int = 0x20000000
#: Windows OneDrive Files On-Demand cloud placeholder tags (``IO_REPARSE_TAG_CLOUD*``).
CLOUD_REPARSE_TAG: int = 0x9000001A
CLOUD_REPARSE_MASK: int = 0xFFFF0FFF
#: Non-redirecting same-file reparse tags (NTFS deduplication, WOF compression,
#: and Projected File System).
SAME_FILE_REPARSE_TAGS: frozenset[int] = frozenset({
    0x80000013,  # IO_REPARSE_TAG_DEDUP
    0x80000017,  # IO_REPARSE_TAG_WOF
    0x9000001C,  # IO_REPARSE_TAG_PROJFS
})

#: Import-time snapshots of stdlib predicates so production takes the single-
#: ``lstat`` fast path (PERF-2) while test monkeypatches are always honored.
_REAL_OS_ISLINK = os.path.islink
_REAL_OS_ISJUNCTION = getattr(os.path, "isjunction", None)
_REAL_PATH_IS_SYMLINK = Path.is_symlink
_REAL_PATH_IS_JUNCTION = getattr(Path, "is_junction", None)
_NATIVE_REPARSE_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)

_LOCAL_WIN32_LONG_RX = re.compile(r"^\\\\[?.]\\[A-Za-z]:(\\|$)")
_LOCAL_NT_LONG_RX = re.compile(r"^\\\?\?\\[A-Za-z]:(\\|$)")
_STRIP_LOCAL_LONG_RX = re.compile(r"^(?:\\\\[?.]\\|\\\?\?\\)([A-Za-z]:(?:\\|$).*)$")


# --------------------------------------------------------------------------- #
# Pure lexical UNC / device / network-spelling helpers (ZERO filesystem I/O)
# --------------------------------------------------------------------------- #


def _coerce_path_text(raw: Any) -> str:
    if raw is None:
        return ""
    try:
        val = os.fspath(raw)
    except TypeError:
        val = str(raw)
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="surrogateescape")
    return val if isinstance(val, str) else str(val)


def is_unc_or_device_path(
    raw: Any,
    *,
    allow_local_long_drive: bool = False,
    reject_nul: bool = True,
    reject_drive_relative: bool = False,
    strip_quotes: bool = False,
    reject_non_str: bool = False,
) -> bool:
    r"""Pure lexical check (ZERO filesystem/SMB/NTLM I/O) for UNC shares
    (``\\host\share``, ``//host/share``, ``\/host\share``, ``/\host/share``),
    Win32/NT device & Object Manager paths (``\\?\...``, ``\\.\...``,
    ``\??\...``, ``/??/...``, ``\??``), embedded NUL bytes, and (optionally)
    Windows drive-relative paths (``C:sub``).

    When ``allow_local_long_drive=True`` (equivalent to
    :func:`is_network_spelling`), a local drive behind a single-separator
    extended prefix (``\\?\C:\...``, ``\\.\C:\...``, ``\??\C:\...``) is
    permitted; repeated-slash NT variants like ``\??\\C:\...`` and
    ``/??//C:/...`` (C22-C6) are still rejected.
    """
    if reject_non_str and not isinstance(raw, str):
        return True
    text = _coerce_path_text(raw)
    if reject_nul and "\x00" in text:
        return True
    s = text.strip()
    if strip_quotes:
        s = s.strip("\"'").strip()
    if not s:
        return False
    norm = s.replace("/", "\\")
    if norm == "\\??":
        return True
    if norm.startswith("\\??\\"):
        if allow_local_long_drive:
            return _LOCAL_NT_LONG_RX.match(norm) is None
        return True
    if norm.startswith("\\\\"):
        if allow_local_long_drive:
            return _LOCAL_WIN32_LONG_RX.match(norm) is None
        return True
    if reject_drive_relative and _is_drive_relative(s):
        return True
    return False


def is_network_spelling(raw: Any) -> bool:
    r"""Backward-compatible equivalent of ``tools.base._network_spelling``:
    True for UNC shares (``\\``, ``//``, ``\/``, ``/\``), Win32/NT device
    paths (``\\?\UNC\...``, ``\\.\pipe\...``, ``\??\UNC\...``, ``\??``),
    repeated-slash NT paths (``\??\\C:\...``), or NUL bytes; False for a local
    drive behind a single extended prefix (``\\?\C:\x``, ``\\.\C:\x``,
    ``\??\C:\x``). Pure lexical check (zero I/O)."""
    return is_unc_or_device_path(raw, allow_local_long_drive=True, reject_nul=True)


def is_network_arg_spelling(text: Any) -> bool:
    r"""Lexical check for CLI / tool-record argument values (C21-C12): catches
    UNC/device paths, ``file:``/``smb:``/``unc:`` URIs, embedded Win32/NT
    device prefixes (``\\?\``, ``\\.\``, ``\??\``), NUL bytes, and
    ``--flag=<network-path>`` suffixes (while allowing ``http://`` /
    ``https://`` URLs). Pure lexical check (zero I/O)."""
    raw = _coerce_path_text(text)
    if "\x00" in raw:
        return True
    t = raw.strip()
    if not t:
        return False
    low = t.lower()
    if low.startswith(("file:", "smb:", "unc:")):
        return True
    if not low.startswith(("http://", "https://")) and is_unc_or_device_path(t):
        return True
    norm = t.replace("/", "\\")
    if "\\\\?\\" in norm or "\\\\.\\" in norm or "\\??\\" in norm:
        return True
    if "=" in t and not low.startswith(("http://", "https://")):
        _, rhs = t.split("=", 1)
        rhs_clean = rhs.strip().strip("\"'")
        if rhs_clean and is_network_arg_spelling(rhs_clean):
            return True
    return False


def network_spelling_reason(raw: Any, *, label: str | None = None) -> str:
    """Return the backward-compatible workspace refusal sentence when *raw* is
    a network/device spelling, or ``""`` when it is safe."""
    text = _coerce_path_text(raw)
    if not is_network_spelling(text):
        return ""
    shown = (label if label is not None else text)[:120]
    return (
        f"path '{shown}' is on another computer; Iron Jarvis opens "
        "files in the session workspace on this PC only"
    )


def strip_local_long_prefix(raw: str) -> str:
    r"""Strip a single-separator local-drive extended prefix
    (``\\?\C:\...``, ``\\.\C:\...``, ``\??\C:\...``, ``/??/C:/...``) AFTER
    network/device checks have verified *raw* is a local drive path.
    Non-matching paths are returned unchanged."""
    text = _coerce_path_text(raw)
    norm = text.strip().replace("/", "\\")
    m = _STRIP_LOCAL_LONG_RX.match(norm)
    return m.group(1) if m else text


def _is_win_rooted(s: str) -> bool:
    """True only for rooted Windows drive paths (``C:\\...`` or ``C:/...``),
    never drive-relative paths like ``C:sub``."""
    return len(s) >= 3 and s[0].isalpha() and s[1] == ":" and s[2] in ("\\", "/")


def _has_win_drive_prefix(s: str) -> bool:
    return len(s) >= 2 and s[0].isalpha() and s[1] == ":"


def _is_drive_relative(s: str) -> bool:
    return _has_win_drive_prefix(s) and (len(s) == 2 or s[2] not in ("\\", "/"))


def is_inside_share_workspace(spelled: str, workspace: Path, root: Path) -> bool:
    """True when the workspace itself lives on a network share and *spelled*
    lies lexically inside it (case-insensitive, ``..`` folded). Zero I/O."""

    def _key(value: Any) -> str:
        return os.path.normcase(os.path.normpath(str(value).replace("/", "\\"))).rstrip("\\")

    try:
        target = _key(spelled)
        if "\\..\\" in target + "\\" or target.endswith("\\.."):
            return False
        for home in (workspace, root):
            base = _key(home)
            if is_network_spelling(base) and (target == base or target.startswith(base + "\\")):
                return True
    except (TypeError, ValueError):
        return False
    return False


# --------------------------------------------------------------------------- #
# Reparse tag helpers & Linux-portable symlink / NTFS junction inspection
# --------------------------------------------------------------------------- #


def is_cloud_placeholder_tag(tag: int) -> bool:
    """True for Windows OneDrive Files On-Demand cloud placeholder tags
    (``IO_REPARSE_TAG_CLOUD`` .. ``IO_REPARSE_TAG_CLOUD_F``)."""
    return bool(tag) and (int(tag) & CLOUD_REPARSE_MASK) == CLOUD_REPARSE_TAG


def is_same_file_reparse_tag(tag: int) -> bool:
    """True for Windows reparse tags that keep a file or folder in place
    (OneDrive Files On-Demand cloud placeholders, ProjFS, NTFS dedup, WOF)."""
    return is_cloud_placeholder_tag(tag) or int(tag) in SAME_FILE_REPARSE_TAGS


def is_name_surrogate_reparse_tag(tag: int) -> bool:
    """True when *tag* carries the WinNT ``IsReparseTagNameSurrogate`` bit
    (junctions ``0xA0000003``, symlinks ``0xA000000C``, WSL symlinks)."""
    return bool(int(tag) & REPARSE_TAG_NAME_SURROGATE_BIT)


def is_junction(path: str | os.PathLike[str]) -> bool:
    """Linux-portable ``os.path.isjunction`` wrapper (returns False off Windows
    unless ``os.path.isjunction`` or ``Path.is_junction`` is monkeypatched)."""
    raw = _coerce_path_text(path)
    cur_isj = getattr(os.path, "isjunction", None)
    if callable(cur_isj):
        try:
            return bool(cur_isj(raw))
        except (OSError, ValueError):
            return False
    cur_path_isj = getattr(Path, "is_junction", None)
    if cur_path_isj is not _REAL_PATH_IS_JUNCTION and callable(cur_path_isj):
        try:
            return bool(cur_path_isj(Path(raw)))
        except (OSError, ValueError):
            return False
    return False


def _reparse_stat_is_link(
    st: Any,
    *,
    allow_cloud_placeholders: bool,
) -> bool:
    """Classify an ``lstat`` result's Windows reparse metadata (fail-closed)."""
    tag = getattr(st, "st_reparse_tag", 0) or 0
    attrs = getattr(st, "st_file_attributes", 0) or 0
    if tag:
        if (
            tag == IO_REPARSE_TAG_MOUNT_POINT
            or tag == IO_REPARSE_TAG_SYMLINK
            or is_name_surrogate_reparse_tag(tag)
        ):
            return True
        if is_same_file_reparse_tag(tag):
            return not allow_cloud_placeholders
        # Any other non-zero reparse tag (e.g. AppExecLink 0x8000001B,
        # HSM 0xC0000004, unknown) fails closed.
        return True
    if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
        # Reparse attribute set with missing/zero tag: fail closed.
        return True
    return False


def lstat_link_or_junction(
    path: str | os.PathLike[str],
    *,
    allow_cloud_placeholders: bool = True,
    fail_closed: bool = True,
    raise_on_error: bool = False,
    ignore_winerrors: frozenset[int] = frozenset(),
) -> tuple[bool, os.stat_result | None]:
    """Single-``lstat`` symlink, Windows NTFS junction, and reparse-point check.

    Returns ``(is_link_or_error, stat_result_or_None)``. A missing path returns
    ``(False, None)``. Unexpected OS errors return ``(fail_closed, None)`` (or
    re-raise when ``raise_on_error=True``). Honors test monkeypatches on
    ``os.path.islink``, ``os.path.isjunction``, ``Path.is_symlink``, and
    ``Path.is_junction`` without incurring extra syscalls in production.
    """
    raw = _coerce_path_text(path)
    if not raw:
        return False, None

    # Honor monkeypatched predicates without paying extra syscalls in production.
    cur_islink = os.path.islink
    if cur_islink is not _REAL_OS_ISLINK and callable(cur_islink):
        try:
            if cur_islink(raw):
                return True, None
        except OSError as exc:
            if getattr(exc, "winerror", None) in ignore_winerrors:
                return False, None
            if raise_on_error:
                raise
            return fail_closed, None

    cur_isj = getattr(os.path, "isjunction", None)
    if cur_isj is not _REAL_OS_ISJUNCTION and callable(cur_isj):
        try:
            if cur_isj(raw):
                return True, None
        except OSError as exc:
            if getattr(exc, "winerror", None) in ignore_winerrors:
                return False, None
            if raise_on_error:
                raise
            return fail_closed, None

    cur_path_sym = Path.is_symlink
    if cur_path_sym is not _REAL_PATH_IS_SYMLINK and callable(cur_path_sym):
        try:
            if cur_path_sym(Path(raw)):
                return True, None
        except OSError as exc:
            if getattr(exc, "winerror", None) in ignore_winerrors:
                return False, None
            if raise_on_error:
                raise
            return fail_closed, None

    cur_path_isj = getattr(Path, "is_junction", None)
    if cur_path_isj is not _REAL_PATH_IS_JUNCTION and callable(cur_path_isj):
        try:
            if cur_path_isj(Path(raw)):
                return True, None
        except OSError as exc:
            if getattr(exc, "winerror", None) in ignore_winerrors:
                return False, None
            if raise_on_error:
                raise
            return fail_closed, None

    try:
        st = os.lstat(raw)
    except (FileNotFoundError, NotADirectoryError):
        return False, None
    except OSError as exc:
        if getattr(exc, "winerror", None) in ignore_winerrors:
            return False, None
        if raise_on_error:
            raise
        return fail_closed, None
    except ValueError:
        if raise_on_error:
            raise
        return fail_closed, None

    if stat.S_ISLNK(st.st_mode):
        return True, st
    if _reparse_stat_is_link(st, allow_cloud_placeholders=allow_cloud_placeholders):
        return True, st
    if os.name == "nt" and _NATIVE_REPARSE_MOUNT_POINT is None and callable(_REAL_OS_ISJUNCTION):
        try:
            if _REAL_OS_ISJUNCTION(raw):
                return True, st
        except OSError as exc:
            if getattr(exc, "winerror", None) in ignore_winerrors:
                return False, st
            if raise_on_error:
                raise
            return fail_closed, st
    return False, st


def is_link_or_junction(
    path: str | os.PathLike[str],
    *,
    allow_cloud_placeholders: bool = True,
    fail_closed: bool = True,
    raise_on_error: bool = False,
    ignore_winerrors: frozenset[int] = frozenset(),
) -> bool:
    """True if *path* is a symlink, Windows NTFS directory junction, or
    redirecting/unknown Windows reparse point. Same-file cloud/WOF/ProjFS/dedup
    reparse tags are permitted by default (``allow_cloud_placeholders=True``)
    and rejected when ``allow_cloud_placeholders=False``. Never follows the
    final link target."""
    return lstat_link_or_junction(
        path,
        allow_cloud_placeholders=allow_cloud_placeholders,
        fail_closed=fail_closed,
        raise_on_error=raise_on_error,
        ignore_winerrors=ignore_winerrors,
    )[0]


def entry_is_link_or_junction(
    entry: os.DirEntry[Any],
    *,
    allow_cloud_placeholders: bool = True,
    fail_closed: bool = True,
) -> bool:
    """Zero-syscall symlink/junction check on an :class:`os.DirEntry`
    (delegates to :func:`is_link_or_junction` when stdlib link predicates are
    monkeypatched)."""
    if (
        os.path.islink is not _REAL_OS_ISLINK
        or getattr(os.path, "isjunction", None) is not _REAL_OS_ISJUNCTION
        or Path.is_symlink is not _REAL_PATH_IS_SYMLINK
        or getattr(Path, "is_junction", None) is not _REAL_PATH_IS_JUNCTION
    ):
        return is_link_or_junction(
            entry.path,
            allow_cloud_placeholders=allow_cloud_placeholders,
            fail_closed=fail_closed,
        )
    try:
        if entry.is_symlink():
            return True
        ent_is_junc = getattr(entry, "is_junction", None)
        if callable(ent_is_junc) and ent_is_junc():
            return True
        if os.name == "nt":
            # On Windows, DirEntry.stat(follow_symlinks=False) uses cached
            # FindNextFileW metadata (zero extra lstat syscall).
            st = entry.stat(follow_symlinks=False)
            if _reparse_stat_is_link(st, allow_cloud_placeholders=allow_cloud_placeholders):
                return True
    except (OSError, ValueError):
        return fail_closed
    return False


# --------------------------------------------------------------------------- #
# Top-down ancestor & multi-hop network-link walkers
# --------------------------------------------------------------------------- #


def _anchor_without_resolve(raw: str) -> Path:
    """Anchor *raw* to an absolute path without resolving symlinks/junctions
    or prematurely collapsing ``..`` segments."""
    p = Path(raw)
    if _is_win_rooted(raw) or (not _has_win_drive_prefix(raw) and p.is_absolute()):
        return p
    if ".." in p.parts and not _has_win_drive_prefix(raw):
        return Path(os.getcwd()) / p
    return Path(os.path.abspath(raw))


def has_link_or_junction_ancestor(
    path: str | os.PathLike[str],
    root: str | os.PathLike[str] | None = None,
    *,
    stop_at: str | os.PathLike[str] | None = None,
    allow_cloud_placeholders: bool = True,
    fail_closed: bool = True,
    reject_unc: bool = False,
    skip_self: bool = False,
    _skip_self: bool | None = None,
    check_stop_at: bool = True,
    require_under_root: bool = False,
    max_depth: int = 129,
    posix_os_symlink_dirs: frozenset[str] = POSIX_OS_SYMLINK_DIRS,
    _cache: dict[str, bool] | None = None,
    link_check: Callable[[Path], bool] | None = None,
) -> bool:
    """Top-down check for symlinks or Windows NTFS junctions on *path* or any
    ancestor (optionally bounded by *root* / *stop_at*), executed BEFORE any
    ``Path.resolve()`` or child ``lstat()``.

    Exempts standard POSIX OS symlink directories (``/var``, ``/tmp``,
    ``/etc``) off Windows. Optional per-scan ``_cache`` memoizes ancestor
    verdicts strictly within a single discovery pass (PERF-2).
    """
    raw = _coerce_path_text(path)
    if not raw:
        return False
    if _skip_self is not None:
        skip_self = bool(_skip_self)
    if reject_unc and is_unc_or_device_path(raw):
        return True

    boundary = root if root is not None else stop_at
    check_fn: Callable[[Path], bool] = (
        link_check
        if link_check is not None
        else lambda p: is_link_or_junction(
            p,
            allow_cloud_placeholders=allow_cloud_placeholders,
            fail_closed=fail_closed,
        )
    )

    try:
        cur_abs = _anchor_without_resolve(raw)
    except (OSError, ValueError):
        return fail_closed
    if reject_unc and is_unc_or_device_path(str(cur_abs)):
        return True

    # Bounded walk under root/stop_at: inspect boundary itself BEFORE any resolve()
    # so a junctioned root is rejected without resolving it (C15-A5 / C18-A6).
    if boundary is not None:
        b_raw = _coerce_path_text(boundary)
        if reject_unc and is_unc_or_device_path(b_raw):
            return True
        try:
            stop_abs = _anchor_without_resolve(b_raw)
        except (OSError, ValueError):
            return fail_closed
        if check_stop_at:
            if check_fn(Path(b_raw)) or (stop_abs != Path(b_raw) and check_fn(stop_abs)):
                return True
        try:
            rel_parts = cur_abs.relative_to(stop_abs).parts
        except ValueError:
            rel_parts = None
        if rel_parts is not None:
            if len(rel_parts) > max_depth:
                return True
            walk = stop_abs
            limit = len(rel_parts) - 1 if skip_self else len(rel_parts)
            for idx in range(limit):
                seg = rel_parts[idx]
                if seg in ("", "."):
                    continue
                if seg == "..":
                    if walk == stop_abs:
                        return True
                    walk = walk.parent
                    continue
                walk = walk / seg
                if check_fn(walk):
                    return True
            return False
        if require_under_root:
            return True

    # Unbounded top-down walk from anchor (or fallback when path is not lexically
    # under boundary).
    parts = cur_abs.parts
    if not parts:
        return False
    if len(parts) > max_depth:
        return True
    walk = type(cur_abs)(parts[0])
    rest = parts[1:]
    limit = len(rest) - 1 if skip_self else len(rest)
    for idx in range(limit):
        seg = rest[idx]
        if seg in ("", "."):
            continue
        if seg == "..":
            walk = walk.parent
            continue
        walk = walk / seg
        is_last = idx == len(rest) - 1
        if (
            os.name != "nt"
            and (not is_last or skip_self)
            and str(walk) in posix_os_symlink_dirs
        ):
            continue
        if _cache is not None:
            key = os.path.normcase(str(walk))
            cached = _cache.get(key)
            if cached is not None:
                if cached:
                    return True
                continue
            bad = check_fn(walk)
            _cache[key] = bad
            if bad:
                return True
        else:
            if check_fn(walk):
                return True
    return False


def has_network_link(
    path: str | os.PathLike[str],
    *,
    max_hops: int = DEFAULT_MAX_LINK_HOPS,
    allow_local_long_drive: bool = True,
) -> bool:
    """True when *path*, any ancestor component, or any symlink/NTFS junction
    chain (walked strictly top-down up to *max_hops* hops) spells or targets a
    UNC/SMB/device path.

    Checked BEFORE any ``Path.resolve()``, ``Path.is_dir()``, or child
    ``lstat()`` so Windows never opens an outbound SMB/NTLM connection.
    """
    raw = _coerce_path_text(path).strip()
    if not raw:
        return False
    if is_unc_or_device_path(raw, allow_local_long_drive=allow_local_long_drive):
        return True
    cleaned_root = strip_local_long_prefix(raw)
    try:
        cur_path = _anchor_without_resolve(cleaned_root)
    except (OSError, ValueError):
        return True

    hops = 0
    while True:
        parts = cur_path.parts
        if not parts:
            return False
        walk = type(cur_path)(parts[0])
        if is_network_spelling(str(walk)):
            return True
        rest = list(parts[1:])
        restarted = False
        for idx, part in enumerate(rest):
            if part in ("", "."):
                continue
            if part == "..":
                walk = walk.parent
                continue
            walk = walk / part
            if is_network_spelling(str(walk)):
                return True
            if os.name != "nt" and str(walk) in POSIX_OS_SYMLINK_DIRS:
                continue
            if is_link_or_junction(walk, allow_cloud_placeholders=True, fail_closed=True):
                hops += 1
                if hops > max_hops:
                    return True
                try:
                    raw_target = os.readlink(str(walk))
                except (OSError, ValueError):
                    return True
                if is_network_spelling(raw_target):
                    return True
                cleaned = strip_local_long_prefix(raw_target)
                if _is_win_rooted(cleaned) or (
                    not _has_win_drive_prefix(cleaned) and Path(cleaned).is_absolute()
                ):
                    next_base = Path(cleaned)
                elif _has_win_drive_prefix(cleaned):
                    try:
                        next_base = Path(os.path.abspath(cleaned))
                    except (OSError, ValueError):
                        return True
                else:
                    next_base = walk.parent / cleaned
                tail = rest[idx + 1 :]
                cur_path = next_base.joinpath(*tail) if tail else next_base
                restarted = True
                break
        if not restarted:
            return False


def walk_links_safe(
    candidate: Path,
    *,
    label: str,
    allow_share_bases: tuple[Path, ...] = (),
    max_hops: int = DEFAULT_MAX_LINK_HOPS,
) -> tuple[Path, int]:
    """C15-A2 (P0): Top-down iterative symlink/junction walker executed BEFORE
    ``Path.resolve()``.

    Inspects every path component via :func:`is_link_or_junction` and
    ``os.readlink`` (up to *max_hops* hops) so 1-hop or multi-hop junctions /
    symlinks targeting ``\\\\host\\share`` or device paths are refused BEFORE
    ``Path.resolve()`` can trigger Windows SMB/NTLM negotiation.
    Returns ``(walked_path, hop_count)``.
    """

    def _allowed_share(spelled: str) -> bool:
        if not allow_share_bases:
            return False
        w0 = allow_share_bases[0]
        w1 = allow_share_bases[1] if len(allow_share_bases) > 1 else w0
        return is_inside_share_workspace(spelled, w0, w1)

    cur_raw = _coerce_path_text(candidate)
    if is_network_spelling(cur_raw) and not _allowed_share(cur_raw):
        raise PermissionError(network_spelling_reason(cur_raw, label=label))
    if is_network_spelling(cur_raw):
        return candidate, 0

    cur_clean = strip_local_long_prefix(cur_raw)
    cur_path = (
        Path(cur_clean)
        if (_is_win_rooted(cur_clean) or (not _has_win_drive_prefix(cur_clean) and Path(cur_clean).is_absolute()))
        else Path(os.path.abspath(cur_clean))
    )
    hops = 0
    while True:
        parts = cur_path.parts
        if not parts:
            return cur_path, hops
        walk = type(cur_path)(parts[0])
        rest = list(parts[1:])
        restarted = False
        for idx, part in enumerate(rest):
            if part in ("", "."):
                continue
            if part == "..":
                walk = walk.parent
                continue
            walk = walk / part
            if os.name != "nt" and str(walk) in POSIX_OS_SYMLINK_DIRS:
                continue
            if is_link_or_junction(walk, allow_cloud_placeholders=True, fail_closed=False):
                hops += 1
                if hops > max_hops:
                    raise PermissionError(
                        f"path '{label[:120]}' follows too many symbolic links or junctions"
                    )
                try:
                    target_raw = os.readlink(str(walk))
                except OSError:
                    raise PermissionError(
                        f"path '{label[:120]}' contains an unreadable symbolic link or junction"
                    ) from None
                if is_network_spelling(target_raw) and not _allowed_share(target_raw):
                    raise PermissionError(
                        f"path '{label[:120]}' points to another computer or device via a link; "
                        "Iron Jarvis opens files in the session workspace on this PC only"
                    )
                if is_network_spelling(target_raw):
                    tail = rest[idx + 1 :]
                    dest = Path(target_raw).joinpath(*tail) if tail else Path(target_raw)
                    return dest, hops
                cleaned = strip_local_long_prefix(target_raw)
                if _is_win_rooted(cleaned) or (
                    not _has_win_drive_prefix(cleaned) and Path(cleaned).is_absolute()
                ):
                    base_next = Path(cleaned)
                elif _has_win_drive_prefix(cleaned):
                    raise PermissionError(
                        f"path '{label[:120]}' contains a drive-relative symbolic link or junction target"
                    )
                else:
                    base_next = walk.parent / cleaned
                tail = rest[idx + 1 :]
                cur_path = base_next.joinpath(*tail) if tail else base_next
                restarted = True
                break
        if not restarted:
            return walk, hops


# --------------------------------------------------------------------------- #
# Safe resolution & pathcase.within confinement
# --------------------------------------------------------------------------- #


def safe_resolve(
    path: str | os.PathLike[str],
    *,
    reject_network: bool = True,
    reject_links: bool = False,
    allow_cloud_placeholders: bool = True,
) -> Path:
    """Resolve *path* safely after lexical UNC/device checks and top-down
    link/junction inspection."""
    raw = _coerce_path_text(path)
    if reject_network and is_network_spelling(raw):
        raise PermissionError(network_spelling_reason(raw))
    if reject_links and has_link_or_junction_ancestor(
        raw,
        allow_cloud_placeholders=allow_cloud_placeholders,
        reject_unc=reject_network,
    ):
        raise PermissionError(f"path '{raw[:120]}' is or traverses a symbolic link or junction")
    cleaned = strip_local_long_prefix(raw)
    if reject_network:
        walked, _hops = walk_links_safe(Path(cleaned), label=raw)
        return walked.resolve()
    return Path(cleaned).resolve()


def resolve_confined(
    path: str | os.PathLike[str],
    root: str | os.PathLike[str],
    *,
    allow_equal: bool = True,
    allow_cloud_placeholders: bool = True,
    reject_links: bool = False,
) -> Path:
    """Resolve *path* confined inside *root* with Windows+Linux
    :func:`iron_jarvis.core.pathcase.within` parity.

    Lexically blocks UNC/device paths and walks links top-down BEFORE any
    ``Path.resolve()`` so SMB/NTLM probes never occur. Raises
    :class:`PermissionError` on network/device spellings, forbidden links,
    or confinement escapes.
    """
    raw_root = _coerce_path_text(root)
    raw_path = _coerce_path_text(path)
    if is_network_spelling(raw_root):
        raise PermissionError(network_spelling_reason(raw_root))
    if is_network_spelling(raw_path):
        raise PermissionError(network_spelling_reason(raw_path))
    if reject_links and has_link_or_junction_ancestor(
        raw_root,
        allow_cloud_placeholders=allow_cloud_placeholders,
        reject_unc=True,
    ):
        raise PermissionError(f"root '{raw_root[:120]}' is or traverses a symbolic link or junction")

    root_walked, _ = walk_links_safe(Path(strip_local_long_prefix(raw_root)), label=raw_root)
    root_resolved = root_walked.resolve()

    clean_path = strip_local_long_prefix(raw_path)
    if _is_drive_relative(clean_path):
        raise PermissionError(f"drive-relative path '{raw_path[:120]}' is not allowed")

    p = Path(clean_path)
    if _is_win_rooted(clean_path) or (not _has_win_drive_prefix(clean_path) and p.is_absolute()):
        candidate = p
    else:
        candidate = root_resolved / p

    if is_network_spelling(str(candidate)):
        raise PermissionError(network_spelling_reason(raw_path))

    if reject_links and has_link_or_junction_ancestor(
        candidate,
        root=root_resolved,
        allow_cloud_placeholders=allow_cloud_placeholders,
        reject_unc=True,
    ):
        raise PermissionError(f"path '{raw_path[:120]}' is or traverses a symbolic link or junction")

    walked, _ = walk_links_safe(candidate, label=raw_path)
    target = walked.resolve()

    if not pathcase.within(target, root_resolved):
        raise PermissionError(f"path '{raw_path[:120]}' escapes root '{raw_root[:120]}'")
    if not allow_equal and pathcase.same(target, root_resolved):
        raise PermissionError(f"path '{raw_path[:120]}' must be strictly inside root '{raw_root[:120]}'")
    return target


__all__ = [
    "CLOUD_REPARSE_MASK",
    "CLOUD_REPARSE_TAG",
    "DEFAULT_MAX_LINK_HOPS",
    "FILE_ATTRIBUTE_REPARSE_POINT",
    "IO_REPARSE_TAG_MOUNT_POINT",
    "IO_REPARSE_TAG_SYMLINK",
    "POSIX_OS_SYMLINK_DIRS",
    "REPARSE_TAG_NAME_SURROGATE_BIT",
    "SAME_FILE_REPARSE_TAGS",
    "entry_is_link_or_junction",
    "has_link_or_junction_ancestor",
    "has_network_link",
    "is_cloud_placeholder_tag",
    "is_inside_share_workspace",
    "is_junction",
    "is_link_or_junction",
    "is_name_surrogate_reparse_tag",
    "is_network_arg_spelling",
    "is_network_spelling",
    "is_same_file_reparse_tag",
    "is_unc_or_device_path",
    "lstat_link_or_junction",
    "network_spelling_reason",
    "resolve_confined",
    "safe_resolve",
    "strip_local_long_prefix",
    "walk_links_safe",
]
