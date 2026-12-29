"""On-demand directory browser (dashboard directory-tree panel).

Powers a directory-tree panel that lets the user browse the computer's folders
and pick a project directory to become a terminal's cwd. This is a *tree-on-
demand* lister: each call returns the contents of exactly one directory (a
single level), never a recursive walk, so a click on a huge or system folder
can never hang the UI.

Deliberately independent of ``filesearch.service`` (no shared imports) so the
panel keeps working regardless of the search subsystem. It mirrors that module's
``list_drives`` behaviour for roots but owns its own copy.

Safety: every returned path is absolute; unreadable children are skipped rather
than crashing a listing; a missing path raises ``FileNotFoundError``. The daemon
endpoint that exposes this should additionally apply the existing
``_fs_path_allowed`` guard (``IRONJARVIS_FS_ALLOWLIST``) for public deployments.
"""

from __future__ import annotations

from collections import OrderedDict
import heapq
import os
import stat
import string
import threading
import time
from pathlib import Path
from typing import Callable, TypedDict

#: Hard cap on entries returned for a single directory, so listing a folder
#: with tens of thousands of children stays responsive.
MAX_ENTRIES = 2000

#: Marker file/dir -> project type, checked in this order (first match wins).
_PROJECT_MARKERS: tuple[tuple[str, str], ...] = (
    (".git", "git"),
    ("pyproject.toml", "python"),
    ("package.json", "node"),
    ("Cargo.toml", "rust"),
    ("go.mod", "go"),
)


class FsEntry(TypedDict):
    """A single directory child as surfaced to the dashboard panel."""

    name: str
    path: str  # absolute
    is_dir: bool
    is_project: str | None  # project type when the child is a project root
    size: int | None  # byte size for files; None for directories


#: Bounded mtime+TTL cache for ``detect_project`` (MD-P2-1). Preserves every
#: project badge in the folder picker while avoiding repeated 5-marker probes
#: on unchanged directories (and immediately invalidates when dir mtime changes).
_DETECT_PROJECT_TTL_S = 30.0
_DETECT_PROJECT_MAX = 4096
_DETECT_PROJECT_LOCK = threading.Lock()
_DETECT_PROJECT_CACHE: "OrderedDict[str, tuple[float, int, str | None]]" = OrderedDict()

#: Time budget for uncached ``detect_project`` probes inside a single
#: ``list_dir`` call so slow/stalling network shares never hang the picker.
_LIST_DIR_DETECT_BUDGET_S = 1.5

#: Short TTL cache for ``drives()`` (MD-P2-1), keyed on OS + home + probe
#: function identities so monkeypatches in tests never see stale data.
_DRIVES_TTL_S = 15.0
_DRIVES_LOCK = threading.Lock()
_DRIVES_CACHE: "tuple[tuple[str, str, int, int], float, list[dict]] | None" = None


def _detect_project_cached(
    path: Path, *, dir_mtime_ns: int | None = None
) -> tuple[bool, str | None]:
    """Lookup ``detect_project`` cache; returns ``(hit, kind)``."""
    key = os.path.normcase(str(path))
    now = time.monotonic()
    with _DETECT_PROJECT_LOCK:
        entry = _DETECT_PROJECT_CACHE.get(key)
        if entry is not None:
            ts, cached_mtime, kind = entry
            if (
                now - ts < _DETECT_PROJECT_TTL_S
                and (dir_mtime_ns is None or cached_mtime == dir_mtime_ns)
            ):
                _DETECT_PROJECT_CACHE.move_to_end(key)
                return True, kind
    return False, None


def detect_project(path: Path, *, _dir_mtime_ns: int | None = None) -> str | None:
    """Return a project type if ``path`` looks like a project root, else None.

    Recognises ``.git`` -> ``"git"``, ``pyproject.toml`` -> ``"python"``,
    ``package.json`` -> ``"node"``, ``Cargo.toml`` -> ``"rust"``,
    ``go.mod`` -> ``"go"``. Checked in that order; the first marker present wins.
    """
    p = Path(path)
    mtime_ns = _dir_mtime_ns
    if mtime_ns is None:
        try:
            mtime_ns = p.stat().st_mtime_ns
        except OSError:
            mtime_ns = None
    if mtime_ns is not None:
        hit, cached_kind = _detect_project_cached(p, dir_mtime_ns=mtime_ns)
        if hit:
            return cached_kind
    found: str | None = None
    for marker, kind in _PROJECT_MARKERS:
        try:
            if (p / marker).exists():
                found = kind
                break
        except OSError:
            continue
    if mtime_ns is not None:
        key = os.path.normcase(str(p))
        with _DETECT_PROJECT_LOCK:
            _DETECT_PROJECT_CACHE[key] = (time.monotonic(), mtime_ns, found)
            _DETECT_PROJECT_CACHE.move_to_end(key)
            while len(_DETECT_PROJECT_CACHE) > _DETECT_PROJECT_MAX:
                _DETECT_PROJECT_CACHE.popitem(last=False)
    return found


def home() -> str:
    """Absolute path to the current user's home directory."""
    return str(Path.home())


def _persistent_mappings() -> dict[str, str]:
    """Windows PERSISTENT drive mappings from ``HKCU\\Network``: letter →
    UNC RemotePath. This is the fix for the classic invisibility: mapped
    letters are per-logon-session, so a drive Explorer shows can be absent
    from this process entirely — but the registry records the mapping for the
    USER (shared across the user's sessions, elevated or not), including the
    UNC target we can browse directly."""
    if os.name != "nt":
        return {}
    out: dict[str, str] = {}
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Network") as net:
            i = 0
            while True:
                try:
                    letter = winreg.EnumKey(net, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(net, letter) as k:
                        remote, _ = winreg.QueryValueEx(k, "RemotePath")
                    if isinstance(remote, str) and remote.startswith("\\\\"):
                        out[letter.upper()] = remote
                except OSError:
                    continue
    except Exception:  # noqa: BLE001 — enumeration is best-effort
        return out
    return out


def _drive_kind(root: str) -> str:
    """Windows drive classification via ``GetDriveTypeW``: ``"network"`` for a
    mapped share, ``"removable"`` for USB media, else ``"local"``. Lets the
    pickers badge a file-server letter so client-share drives are obvious.
    Best-effort — any ctypes fault just reads as local."""
    if os.name != "nt":
        return "local"
    try:
        import ctypes

        kind = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
        if kind == 4:  # DRIVE_REMOTE
            return "network"
        if kind == 2:  # DRIVE_REMOVABLE
            return "removable"
    except Exception:  # noqa: BLE001 — classification is cosmetic
        pass
    return "local"


def drives() -> list[dict]:
    """Available roots to seed the tree, as ``[{"path", "label", "kind"}, ...]``.

    On Windows: every existing drive letter ``C:\\`` .. ``Z:\\`` plus the user
    home. On POSIX: the filesystem root ``/`` plus the user home. Only roots
    that actually exist are included, so the current drive is always present.

    Network mappings get two accommodations: ``os.stat`` is used as the
    existence probe for letters Windows DEFINES but ``exists()`` denies —
    touching a lazy "reconnect at sign-in" mapping triggers the OS
    auto-reconnect, so a share Explorer shows no longer hides from the app —
    and every root carries a ``kind`` (local/network/removable) so the UI can
    badge file-server letters.
    """
    global _DRIVES_CACHE
    cache_key = (os.name, home(), id(_drive_kind), id(_persistent_mappings))
    now = time.monotonic()
    with _DRIVES_LOCK:
        cached = _DRIVES_CACHE
        if cached is not None and cached[0] == cache_key and now - cached[1] < _DRIVES_TTL_S:
            return [dict(item) for item in cached[2]]

    out: list[dict] = []
    seen: set[str] = set()

    def _add(path: str, label: str) -> None:
        try:
            if not Path(path).exists():
                # A DEFINED-but-disconnected network mapping often fails
                # exists() until something touches it; os.stat forces the
                # Windows auto-reconnect. Only worth attempting for letters
                # the session actually defines (GetDriveTypeW != NO_ROOT_DIR).
                if os.name != "nt" or _drive_kind(path) == "local":
                    return
                try:
                    os.stat(path)
                except OSError:
                    return
        except OSError:
            return
        key = str(Path(path))
        if key in seen:
            return
        seen.add(key)
        kind = _drive_kind(path) if os.name == "nt" else "local"
        out.append(
            {
                "path": path,
                "label": f"{label} (network)" if kind == "network" else label,
                "kind": kind,
            }
        )

    if os.name == "nt":
        for letter in string.ascii_uppercase[2:]:  # C .. Z
            _add(f"{letter}:\\", f"{letter}:")
        # Persistent mappings the SESSION hides (elevation mismatch etc.):
        # surface them anyway, pointing straight at the UNC target — browsing
        # the share never depends on the letter being visible here.
        listed = {d["label"].split(":", 1)[0].upper() + ":" for d in out}
        for letter, remote in sorted(_persistent_mappings().items()):
            if f"{letter}:" in listed:
                continue
            key = str(Path(remote))
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "path": remote,
                    "label": f"{letter}: (network)",
                    "kind": "network",
                }
            )
        _add(home(), "Home")
    else:
        _add("/", "/")
        _add(home(), "Home")

    with _DRIVES_LOCK:
        _DRIVES_CACHE = (cache_key, time.monotonic(), [dict(item) for item in out])
    return out


def _is_hidden(entry: os.DirEntry) -> bool:
    """True for dot-prefixed names and (on Windows) FILE_ATTRIBUTE_HIDDEN."""
    if entry.name.startswith("."):
        return True
    if os.name == "nt":
        try:
            attrs = entry.stat(follow_symlinks=False).st_file_attributes
        except (OSError, AttributeError):
            return False
        if attrs & getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0):
            return True
    return False


#: Optional process-wide protected-path predicate (wired by ``routes/fsbrowse``
#: to ``core.fs_policy.is_protected_path`` so ``fsbrowser`` stays stdlib-only
#: in the dependency graph while enforcing registered protected roots; C15-C9).
_PROTECTED_CHECKER: Callable[[str | Path], bool] | None = None

#: Protected basenames never surfaced by directory/file listings anywhere (C15-C9).
_PROTECTED_FILE_PREFIXES: tuple[str, ...] = (
    ".secrets.key",
    ".vault.key",
    "ironjarvis.db",
    "iron_jarvis.db",
    "filesearch_cache.db",
    "phone_secure_address.json",
    "token.txt",
)

#: Protected segments always hidden anywhere on disk.
_PROTECTED_ANYWHERE_DIRS: frozenset[str] = frozenset({".iron-proxy", ".ironjarvis"})

#: Protected state children inside an Iron Jarvis state home (C15-C9).
_PROTECTED_STATE_CHILDREN: frozenset[str] = frozenset({
    "secrets",
    "browser",
    "jarvis-browser",
    "undo",
    "backups",
    "terminals-mcp",
    "hosted",
    "phone",
    "shell-logs",
    "terminals-scrollback",
    "trash",
    "terminals.json",
})

#: Markers identifying a directory as an Iron Jarvis state home when ``fsbrowser``
#: is invoked standalone without a daemon/registered protected-root checker.
_STATE_HOME_MARKERS: tuple[str, ...] = (
    "ironjarvis.db",
    "iron_jarvis.db",
    "filesearch_cache.db",
    "phone_secure_address.json",
    "token.txt",
)


def set_protected_checker(fn: Callable[[str | Path], bool] | None) -> None:
    """Register the shared ``is_protected_path`` predicate (C15-C9)."""
    global _PROTECTED_CHECKER
    _PROTECTED_CHECKER = fn


def _clean_leaf(name: str) -> str:
    leaf = str(name or "")
    if os.name == "nt":
        if ":" in leaf:
            leaf = leaf.split(":", 1)[0]
        leaf = leaf.rstrip(". ")
    return leaf.lower()


def _looks_like_state_home(dir_path: Path) -> bool:
    if _clean_leaf(dir_path.name) == ".ironjarvis":
        return True
    try:
        for marker in _STATE_HOME_MARKERS:
            if (dir_path / marker).exists():
                return True
        if (dir_path / "hosted" / "codehost.json").exists():
            return True
        if (dir_path / "phone" / "phones.json").exists():
            return True
        if (dir_path / "config.toml").exists() and (dir_path / "secrets").is_dir():
            return True
    except OSError:
        return False
    return False


def _is_link_or_junction(entry: os.DirEntry) -> bool:
    try:
        if entry.is_symlink():
            return True
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(entry.path):
            return True
        if os.name == "nt":
            attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
            if attrs & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                return True
    except OSError:
        return True
    return False


def _entry_is_protected(
    entry_path: str | Path,
    *,
    in_state_home: bool = False,
    checker: Callable[[str | Path], bool] | None = None,
) -> bool:
    fn = checker if checker is not None else _PROTECTED_CHECKER
    if fn is not None:
        try:
            if fn(entry_path):
                return True
        except Exception:  # noqa: BLE001 — fail closed on predicate error
            return True
    p = Path(entry_path)
    leaf = _clean_leaf(p.name)
    if any(leaf.startswith(pref) for pref in _PROTECTED_FILE_PREFIXES):
        return True
    if leaf in _PROTECTED_ANYWHERE_DIRS:
        return True
    if in_state_home and leaf in _PROTECTED_STATE_CHILDREN:
        return True
    if leaf.startswith("iron-proxy.log") and _clean_leaf(p.parent.name) == "logs":
        if _looks_like_state_home(p.parent.parent):
            return True
    # Walk ancestors so nested protected paths (e.g. symlink -> <state_home>/secrets/vault.enc)
    # are refused even when fsbrowser is used standalone with checker=None (C15-C9).
    # Note: only `.iron-proxy` is unconditionally blocked as an ancestor (never
    # `.ironjarvis` itself, whose non-secret children like `logs/app.log` remain listable).
    cur = p
    for _ in range(32):
        parent = cur.parent
        if parent == cur:
            break
        cur_leaf = _clean_leaf(cur.name)
        if cur_leaf == ".iron-proxy":
            return True
        if cur_leaf in _PROTECTED_STATE_CHILDREN and _looks_like_state_home(parent):
            return True
        cur = parent
    return False


def list_dir(
    path: str | Path,
    *,
    show_hidden: bool = False,
    dirs_only: bool = False,
    is_protected: Callable[[str | Path], bool] | None = None,
) -> dict:
    """List the immediate children of a single directory.

    Returns ``{"path": <abs>, "parent": <abs parent or None>, "entries": [...]}``
    where each entry is an :class:`FsEntry`. Directories sort before files, then
    by case-insensitive name. Hidden children (dot-prefixed or Windows-hidden)
    are skipped unless ``show_hidden``. With ``dirs_only`` files are omitted.

    Raises ``FileNotFoundError`` if ``path`` does not exist and
    ``NotADirectoryError`` if it exists but is not a directory. Children that
    cannot be stat'd (permissions, broken links) are skipped, never fatal; if
    the directory itself is unreadable an empty ``entries`` list is returned.
    """
    p = Path(path)
    try:
        p = p.resolve()
    except OSError as exc:  # pragma: no cover - exotic path errors
        raise FileNotFoundError(str(path)) from exc

    if not p.exists():
        raise FileNotFoundError(str(path))
    if not p.is_dir():
        raise NotADirectoryError(str(path))

    parent = p.parent
    parent_str = str(parent) if parent != p else None

    entries: list[FsEntry] = []
    try:
        scanner = os.scandir(p)
    except (PermissionError, OSError):
        return {"path": str(p), "parent": parent_str, "entries": entries, "truncated": False}

    detect_deadline = time.monotonic() + _LIST_DIR_DETECT_BUDGET_S
    in_state_home = _looks_like_state_home(p)
    with scanner:
        for entry in scanner:
            if len(entries) >= MAX_ENTRIES:
                break
            if not show_hidden and _is_hidden(entry):
                continue
            if _entry_is_protected(entry.path, in_state_home=in_state_home, checker=is_protected):
                continue
            is_link = _is_link_or_junction(entry)
            if is_link:
                try:
                    resolved_target = Path(entry.path).resolve()
                    if _entry_is_protected(
                        resolved_target,
                        in_state_home=_looks_like_state_home(resolved_target.parent),
                        checker=is_protected,
                    ):
                        continue
                except OSError:
                    continue
            try:
                is_dir = entry.is_dir(follow_symlinks=is_link)
            except OSError:
                continue
            if dirs_only and not is_dir:
                continue

            is_project: str | None = None
            if is_dir:
                child_path = Path(entry.path)
                dir_mtime_ns: int | None = None
                try:
                    # Use os.stat on the directory itself (1 stat vs 5 marker
                    # probes): on Windows NTFS DirEntry.stat(follow_symlinks=False)
                    # reads the parent directory index, which lags behind a
                    # child directory's own MFT mtime when files are added.
                    dir_mtime_ns = os.stat(entry.path).st_mtime_ns
                except OSError:
                    dir_mtime_ns = None
                hit, cached_kind = (
                    _detect_project_cached(child_path, dir_mtime_ns=dir_mtime_ns)
                    if dir_mtime_ns is not None
                    else (False, None)
                )
                if hit:
                    is_project = cached_kind
                elif time.monotonic() < detect_deadline:
                    is_project = detect_project(child_path, _dir_mtime_ns=dir_mtime_ns)
            size: int | None = None
            if not is_dir:
                try:
                    # Keep follow_symlinks=True on symlinks so symlinked files
                    # report target size rather than 0, while avoiding extra
                    # stat syscalls on regular files.
                    size = entry.stat(follow_symlinks=is_link).st_size
                except OSError:
                    size = None

            entries.append(
                FsEntry(
                    name=entry.name,
                    path=entry.path,
                    is_dir=is_dir,
                    is_project=is_project,
                    size=size,
                )
            )

    entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
    # Honest cap: past MAX_ENTRIES the listing is partial (raw scandir order) —
    # say so instead of silently pretending the folder ends here.
    return {
        "path": str(p),
        "parent": parent_str,
        "entries": entries,
        "truncated": len(entries) >= MAX_ENTRIES,
    }


#: Directories skipped by the recursive file walk — heavy/noise trees that would
#: bury the files a user actually created with dependency/VCS churn.
_WALK_SKIP_DIRS = frozenset({
    "node_modules", ".git", "__pycache__", ".venv", "venv", ".next", "dist",
    "build", ".turbo", ".cache", ".idea", ".vscode", "target", ".pytest_cache",
    ".mypy_cache", ".gradle", "vendor", ".terraform", ".iron-proxy", ".ironjarvis",
})


#: How many directory entries (files AND folders) one recursive file walk may
#: examine before it stops (v1.311.0). Read at CALL time. Bounds the work by
#: what is SCANNED, not by what is kept — the old bound ("stop at the first 600
#: files") is what made "newest first" false.
WALK_ENTRY_BUDGET = 20_000
#: Wall-clock ceiling for one recursive file walk, in seconds (v1.311.0). Read
#: at CALL time and checked before every directory (and every 512 entries
#: inside a big one): an entry budget alone can take seconds on a OneDrive- or
#: AV-loaded tree (CLAUDE.md: a walk caps entries AND enforces a deadline).
WALK_DEADLINE_S = 2.0
_DEADLINE_EVERY = 512


def list_files_recursive(
    path: str,
    *,
    depth: int = 4,
    limit: int = 600,
    show_hidden: bool = False,
    is_protected: Callable[[str | Path], bool] | None = None,
) -> dict:
    """Every FILE under ``path`` (bounded), NEWEST FIRST — so files a CLI just
    created surface at the top. Walks at most ``depth`` levels, returns at most
    ``limit`` files, and skips heavy/noise dirs (node_modules/.git/…). Each file:
    ``{name, path, rel, size, mtime}``. Unreadable children are skipped.

    v1.311.0 — NEWEST FIRST FOR REAL (finding
    fs-files-newest-first-is-false-and-polled-4s). The walk used to stop at the
    first ``limit`` files in directory order and only then sort, so on this
    repo the panel showed 506 dashboard/ files and nothing from src/ or tests/
    — an agent editing backend code showed no activity at all. Now the walk is
    bounded by what it SCANS (:data:`WALK_ENTRY_BUDGET` entries and
    :data:`WALK_DEADLINE_S`), breadth-first so a cut scan still covers every
    top-level folder before it goes deep, and keeps the newest ``limit`` files
    seen with a heap. Two separate facts are reported:

    * ``truncated`` — more files were found than ``limit`` (the list is the
      newest ``limit`` of them);
    * ``scan_truncated`` — the WALK stopped early (budget or deadline), so
      files it never reached are not considered; ``scanned`` says how many
      entries it examined. A short scan must never read as complete.
    """
    root = Path(path)
    if not root.exists():
        raise FileNotFoundError(f"no such directory: {path}")
    if not root.is_dir():
        raise NotADirectoryError(f"not a directory: {path}")
    depth = max(1, min(int(depth), 8))
    limit = max(1, min(int(limit), MAX_ENTRIES))
    budget = max(1, int(WALK_ENTRY_BUDGET))
    deadline = time.monotonic() + max(0.0, float(WALK_DEADLINE_S))

    root_str = str(root)
    # Min-heap of the newest `limit` files: (mtime, -seq, path, name, size).
    # `-seq` breaks an mtime tie toward the file met FIRST (scan order), and
    # keeps tuples comparable without ever comparing the strings behind it.
    heap: list[tuple[float, int, str, str, int]] = []
    seq = 0
    found = 0
    scanned = 0
    cut = False
    level_dirs = [root_str]
    level = 1
    first_dir = True
    while level_dirs and level <= depth and not cut:
        next_dirs: list[str] = []
        for d in level_dirs:
            # The root is always read (a panel with nothing is no answer);
            # every later directory first checks the clock.
            if not first_dir and time.monotonic() >= deadline:
                cut = True
                break
            first_dir = False
            try:
                it = os.scandir(d)
            except OSError:
                continue
            with it:
                dir_is_state_home = _looks_like_state_home(Path(d))
                for e in it:
                    if scanned >= budget:
                        cut = True
                        break
                    scanned += 1
                    if scanned % _DEADLINE_EVERY == 0 and time.monotonic() >= deadline:
                        cut = True
                        break
                    name = e.name
                    if not show_hidden and name.startswith("."):
                        continue
                    if _entry_is_protected(e.path, in_state_home=dir_is_state_home, checker=is_protected):
                        continue
                    if _is_link_or_junction(e):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if name not in _WALK_SKIP_DIRS and level < depth:
                                next_dirs.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            found += 1
                            seq += 1
                            item = (st.st_mtime, -seq, e.path, name, st.st_size)
                            if len(heap) < limit:
                                heapq.heappush(heap, item)
                            elif item > heap[0]:
                                heapq.heapreplace(heap, item)
                    except OSError:
                        continue
            if cut:
                break
        level_dirs = next_dirs
        level += 1

    files = [
        {
            "name": name,
            "path": fpath,
            "rel": os.path.relpath(fpath, root_str).replace("\\", "/"),
            "size": size,
            "mtime": mtime,
        }
        for mtime, _neg_seq, fpath, name, size in sorted(heap, reverse=True)
    ]
    return {
        "root": root_str,
        "files": files,
        "count": len(files),
        "found": found,
        "truncated": found > limit,
        "scan_truncated": cut,
        "scanned": scanned,
    }
