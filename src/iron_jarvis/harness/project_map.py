"""THE PROJECT MAP (IJ harness part 3, Phase 3 — ``docs/IJ-HARNESS-PLAN-3.md``,
the user's decision 7).

A Build session's turn starts KNOWING THE SHAPE OF ITS PROJECT: the harness
block carries the folder's tree to :data:`MAP_DEPTH` levels and, beside each
source file, its top-level classes and functions. The Phase 1 measurement
(Jarvis on Claude, 126 runs) spent 0.38 calls a run on ``glob`` /
``list_files`` and 0.40 on shell listings (``ls``, ``dir``, ``find``) before
it knew where anything was; the map answers those questions before the first
call.

THE RULES IT KEEPS:

* NEVER RUNS PROJECT CODE. Python names come from ``ast.parse`` (a parse,
  never an import or an exec); JavaScript / TypeScript names from a BOUNDED,
  honest text scan of top-level lines (:func:`script_names` — the map says
  so: a declaration inside a comment can show, a name built at run time
  cannot). Other files are listed by name only.
* THE SAME WALK AS ``list_files``: the heavy and hidden folders it prunes
  (``tools/builtins._SKIP_DIRS`` and every ``.``-folder) and its entry cap
  (``_MAX_WALK_ENTRIES``), with a shorter deadline (:data:`WALK_DEADLINE_S` —
  the map is built at the start of EVERY turn) — and, like ``list_files``,
  a walk that stopped SAYS where it stopped.
* A FIXED SHARE OF THE WINDOW (:func:`share_chars`): at most
  :data:`MAP_SHARE` of the answering model's context window, never more than
  :data:`MAP_MAX_CHARS`. A folder too big for the share is shown SMALLER, in
  steps (fewer files with their names, then fewer levels, then fewer
  entries), and the map's last line names exactly what was left out — never a
  silent cut. Added to the system prompt BEFORE the history planner, so its
  cost is counted like every other part of the prompt.
* CACHED UNTIL THE FILES CHANGE: a file is parsed again only when its size or
  modification time changed (:data:`_NAMES`), and a folder whose files did
  not change reuses its rendered map (:data:`_MAPS`). v1.418.0 (C3.4): the
  folder is no longer WALKED at the start of every turn either — the map is
  kept per (folder, the TOP TWO LEVELS' signature, :data:`MAP_VERSION`)
  (:data:`_MAP_CACHE`, at most :data:`MAP_CACHE_MAX` maps), and a turn reads
  only the folder's own listing and one listing per top-level folder it keeps
  (:func:`_top_signature`: every entry's name, kind, size and modification
  time there — a folder's time moves when a file is added to, removed from or
  renamed in it). A change deeper than that (an edit inside ``a/b/c.py``)
  shows in the map at the next change of the top two levels: the map is a
  starting point, and the model reads the files it works on. Built OFF the
  event loop.
* UNTRUSTED TEXT: file and symbol names are the folder's words, so the map
  goes through ``core.promptguard`` like every folder text.
* NOT IN THE FINGERPRINT: the map is per folder and per turn, like the date
  and the branch line (``mode.HarnessTurn.block``). The bench's identity
  carries this module's SOURCE instead, so a change to how maps are made is a
  new harness configuration.
* ONLY IN A BUILD SESSION'S TURN (``build:<id>`` — the benchmark's turns
  are Build sessions too); never in plain chat, never in an agent run.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import logging
import os
import re
import shutil
import threading
import time
import warnings
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: The map's share of the answering model's context window (small/default windows).
MAP_SHARE = 0.02
#: Share of the window used when scaling up on large-window models (> 65,536 tokens).
MAP_LARGE_SHARE = 0.035
#: Never more than this many characters for small/default windows (<= 65,536 or None).
MAP_MAX_CHARS = 8_000
#: Scaled ceiling for medium-large windows (65,536 < window < 200,000).
MAP_MEDIUM_MAX_CHARS = 18_000
#: Scaled ceiling for frontier large windows (window >= 200,000; 256K-1M).
MAP_LARGE_MAX_CHARS = 36_000
#: Window threshold below which the legacy 8,000-char ceiling & caps apply verbatim.
MAP_SMALL_WINDOW_MAX = 65_536
#: Window threshold at or above which the 36,000-char ceiling & deep caps apply.
MAP_LARGE_WINDOW_MIN = 200_000
#: Below this many characters a map is not worth its tokens: one line says so.
MAP_MIN_CHARS = 400
#: The planner's own estimate (``context/budget``: ~4 characters a token).
CHARS_PER_TOKEN = 4
#: Folder levels shown (1 = only the folder's own entries).
MAP_DEPTH = 3
#: Deeper tree levels unlocked when the map budget scales above MAP_MAX_CHARS.
MAP_MEDIUM_DEPTH = 4
MAP_LARGE_DEPTH = 5
#: Files named per folder; the rest of a bigger folder is one count line
#: ("… and 1,430 more files"), so one huge folder (a tests/ of 1,500 files)
#: does not push the whole map down to one level.
MAX_FILES_PER_FOLDER = 40
MAX_FILES_PER_FOLDER_MEDIUM = 60
MAX_FILES_PER_FOLDER_LARGE = 80
#: Top-level names shown per file (the rest counted).
MAX_NAMES = 12
MAX_NAMES_LARGE = 16
MAX_NAME_CHARS = 60
#: A bigger source file is listed by name only (``ast.parse`` holds the GIL).
MAX_SOURCE_BYTES = 256 * 1024
#: The walk's own deadline (``list_files`` allows 10 s for ONE call; the map
#: is built at the start of every turn).
WALK_DEADLINE_S = 3.0
#: Reading and parsing files for their top-level names stops here in ONE
#: build (Phase 3 review: with no deadline, a 4,800-file tree of 43 KB
#: Python files took 88 s before the turn's first model call — to show a
#: 3,084-character map). Names already read are kept per file, so the next
#: turn reads on from where this one stopped; a map built with names unread
#: says so and is never served from the cache as if it were whole.
NAMES_DEADLINE_S = 1.5
#: The clock the deadlines read (one name, so a test can drive it).
_now = time.monotonic
#: Files whose names are read.
PY_SUFFIXES = frozenset({".py", ".pyi"})
SCRIPT_SUFFIXES = frozenset({".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"})
HEADING = "## Project map"
#: The file name ``ast.parse`` is given: a source file's own SyntaxWarnings
#: ("invalid escape sequence") are the project's business, never the daemon
#: log's — silenced for THIS name only (any other parse warns as before).
_PARSE_NAME = "<ij-project-map>"
for _category in (SyntaxWarning, DeprecationWarning):
    warnings.filterwarnings("ignore", category=_category, module=re.escape(_PARSE_NAME))
#: How many folders' maps / files' names are remembered.
_MAX_MAPS = 16
_MAX_NAMED_FILES = 20_000
#: v1.418.0 (C3.4) / v1.804.0: how a map is made — part of the turn cache's
#: key, so a change to the rendering never serves a map an older version made.
MAP_VERSION = 2
#: The turn cache's bound (maps kept per folder, share and top signature).
MAP_CACHE_MAX = 64
#: Review (v1.418.0): the most entries the top-two-levels check reads before
#: it gives up (the turn then walks, bounded, as before) — a folder holding
#: 100,000 files at level two must not be listed whole before every turn. The
#: walk's own file cap; the check also stops at :data:`WALK_DEADLINE_S`.
TOP_SIGNATURE_MAX_ENTRIES = 5000


@dataclass
class MapResult:
    """One turn's map. ``text`` is the prompt section ("" = no map)."""

    text: str
    #: files the walk found (at most the walk cap)
    files: int = 0
    #: files the tree shows by name / files shown WITH their top-level names
    shown: int = 0
    named: int = 0
    #: nothing was left out (the whole tree to MAP_DEPTH and every name)
    complete: bool = True
    #: the character share it was given
    limit: int = 0
    #: why the walk stopped early ("" = it saw the whole folder)
    walk_note: str = ""
    #: promptguard placeholders in the text
    blocked: int = 0
    left_out: list[str] = field(default_factory=list)

    @property
    def chars(self) -> int:
        return len(self.text)

    def receipt(self) -> dict[str, Any]:
        """What the turn's route says about its map (``route.harness.map``)."""
        out: dict[str, Any] = {
            "files": self.files, "chars": self.chars, "limit": self.limit,
            "complete": bool(self.complete),
        }
        if self.left_out:
            out["left_out"] = list(self.left_out)
        return out


def share_chars(window_tokens: "int | None") -> int:
    """The legacy bounded character share for a model with this window
    (capped at :data:`MAP_MAX_CHARS` = 8,000; ``None`` = ``DEFAULT_WINDOW``)."""
    from ..context.budget import DEFAULT_WINDOW

    try:
        window = int(window_tokens or DEFAULT_WINDOW)
    except (TypeError, ValueError):
        window = DEFAULT_WINDOW
    return max(0, min(MAP_MAX_CHARS, int(window * MAP_SHARE * CHARS_PER_TOKEN)))


def map_budget_chars(window_tokens: "int | None") -> int:
    """Window-scaled character budget for the project map (v1.804.0).

    * ``window <= 65_536`` (or ``None``): byte-identical to :func:`share_chars`
      (capped at :data:`MAP_MAX_CHARS` = 8,000).
    * ``65_536 < window < 200_000``: scales up to :data:`MAP_MEDIUM_MAX_CHARS`
      (18,000 chars, <= 3.5% of window).
    * ``window >= 200_000`` (256K-1M): scales up to :data:`MAP_LARGE_MAX_CHARS`
      (36,000 chars, < 2-4% of window, cached once in the static KV prefix).
    """
    from ..context.budget import DEFAULT_WINDOW

    if window_tokens is None:
        return share_chars(None)
    try:
        window = int(window_tokens or DEFAULT_WINDOW)
    except (TypeError, ValueError):
        return share_chars(None)
    if window <= MAP_SMALL_WINDOW_MAX:
        return max(0, min(MAP_MAX_CHARS, int(window * MAP_SHARE * CHARS_PER_TOKEN)))
    ceiling = MAP_LARGE_MAX_CHARS if window >= MAP_LARGE_WINDOW_MIN else MAP_MEDIUM_MAX_CHARS
    return max(0, min(ceiling, int(window * MAP_LARGE_SHARE * CHARS_PER_TOKEN)))


def _folder_cap_steps(limit: int, max_files_per_folder: int) -> tuple[int, ...]:
    """Candidate ``max_files_per_folder`` caps tried before collapsing a tree
    level. Legacy/small budgets (``limit <= MAP_MAX_CHARS``) keep the single
    fixed cap; large-window maps step down ``(cap, 40, 20, 12)`` so massive
    repos stay deep (levels 4-5) instead of collapsing ``src/<pkg>/*`` to
    bare file counts."""
    cap = max(1, int(max_files_per_folder))
    if limit <= MAP_MAX_CHARS:
        return (cap,)
    steps: list[int] = [cap]
    for fallback in (40, 20, 12):
        if fallback < cap and fallback not in steps:
            steps.append(fallback)
    return tuple(steps)


def _caps_for_limit(
    limit: int,
    *,
    depth: "int | None" = None,
    max_files_per_folder: "int | None" = None,
    max_names: "int | None" = None,
) -> tuple[int, int, int]:
    """Resolve ``(depth, max_files_per_folder, max_names)`` for a map budget.

    For ``limit <= MAP_MAX_CHARS`` (all small/default windows and legacy
    callers passing ``share_chars(...)``), returns the exact historical defaults
    ``(MAP_DEPTH=3, MAX_FILES_PER_FOLDER=40, MAX_NAMES=12)``. Larger budgets
    unlock deeper levels and wider folder/symbol caps so 18K-36K maps actually
    populate module signatures on deep repositories like Iron Jarvis."""
    if limit <= MAP_MAX_CHARS:
        d_def, f_def, n_def = MAP_DEPTH, MAX_FILES_PER_FOLDER, MAX_NAMES
    elif limit <= MAP_MEDIUM_MAX_CHARS:
        d_def, f_def, n_def = MAP_MEDIUM_DEPTH, MAX_FILES_PER_FOLDER_MEDIUM, MAX_NAMES
    else:
        d_def, f_def, n_def = MAP_LARGE_DEPTH, MAX_FILES_PER_FOLDER_LARGE, MAX_NAMES_LARGE
    return (
        int(d_def if depth is None else depth),
        int(f_def if max_files_per_folder is None else max_files_per_folder),
        int(n_def if max_names is None else max_names),
    )


# --------------------------------------------------------------------------- #
# top-level names — never running the project's code
# --------------------------------------------------------------------------- #


def python_names(source: str) -> list[str]:
    """The module's top-level classes (``Name``) and functions (``name()``),
    from ``ast.parse`` — a parse, never an import. [] for a file that does
    not parse."""
    try:
        tree = ast.parse(source, filename=_PARSE_NAME)
    except (SyntaxError, ValueError, MemoryError, RecursionError):
        return []
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            out.append(node.name)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append(node.name + "()")
    return out


_IDENT = r"[A-Za-z_$][\w$]{0,80}"
#: A declaration that STARTS a line (top level, by indentation): function,
#: class, and TypeScript's interface / type / enum, optionally exported.
_SCRIPT_DECL = re.compile(
    r"^(?:export[ \t]+(?:default[ \t]+)?)?(?:declare[ \t]+)?(?:abstract[ \t]+)?(?:async[ \t]+)?"
    rf"(function\*?|class|interface|type|enum)[ \t]+({_IDENT})",
    re.MULTILINE,
)
#: ``const name = (…) =>`` / ``= function`` / ``= async x =>`` at the start
#: of a line.
_SCRIPT_CONST_FN = re.compile(
    rf"^(?:export[ \t]+)?(?:const|let|var)[ \t]+({_IDENT})[ \t]*(?::[^=\n]{{0,80}})?=[ \t]*(?:async[ \t]+)?"
    rf"(?:function\b|\([^)\n]{{0,200}}\)[ \t]*(?::[^=\n]{{0,80}})?=>|{_IDENT}[ \t]*=>)",
    re.MULTILINE,
)


def script_names(source: str) -> list[str]:
    """Top-level declarations of a JavaScript / TypeScript file, by a
    BOUNDED text scan of lines that start at column 0 — never by running or
    bundling it. Functions as ``name()``. Honest about what it is: it cannot
    see a name built at run time, and a declaration written at the start of a
    line inside a comment would show."""
    found: list[tuple[int, str]] = []
    for m in _SCRIPT_DECL.finditer(source):
        kind, name = m.group(1), m.group(2)
        found.append((m.start(), name + "()" if kind.startswith("function") else name))
    for m in _SCRIPT_CONST_FN.finditer(source):
        found.append((m.start(), m.group(1) + "()"))
    out: list[str] = []
    for _pos, name in sorted(found):
        if name not in out:
            out.append(name)
    return out


def _names_of(path: Path, suffix: str) -> list[str]:
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    if len(raw) > MAX_SOURCE_BYTES:
        return []
    try:
        source = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    except UnicodeDecodeError:
        return []
    if suffix in PY_SUFFIXES:
        return python_names(source)
    return script_names(source)


# --------------------------------------------------------------------------- #
# the walk — list_files' pruning and caps
# --------------------------------------------------------------------------- #


@dataclass
class _Entry:
    parts: tuple[str, ...]
    is_dir: bool
    mtime_ns: int = 0
    size: int = 0


def _walk(base: Path) -> tuple[list[_Entry], int, str]:
    """``(entries, files, note)``: every folder and file under ``base`` in a
    stable order (names sorted), pruned like ``list_files`` (heavy folders,
    ``.``-folders, no links followed), stopping at its file cap or deadline
    and saying so. BLOCKING."""
    from ..tools.builtins import _MAX_WALK_ENTRIES, _SKIP_DIRS

    started = _now()
    entries: list[_Entry] = []
    files = 0
    note = ""
    stack: list[tuple[Path, tuple[str, ...]]] = [(base, ())]
    while stack:
        here, parts = stack.pop()
        try:
            with os.scandir(here) as it:
                children = sorted(it, key=lambda e: (e.name.lower(), e.name))
        except OSError:
            continue
        subdirs: list[tuple[Path, tuple[str, ...]]] = []
        for child in children:
            try:
                # A link or a Windows junction may point OUTSIDE the folder:
                # never followed, never listed (Python counts a junction as a
                # plain folder unless asked).
                if child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                    continue
                is_dir = child.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if child.name in _SKIP_DIRS or child.name.startswith("."):
                    continue
                entries.append(_Entry(parts + (child.name,), True))
                subdirs.append((Path(child.path), parts + (child.name,)))
                continue
            if child.name in _SKIP_DIRS:
                continue  # (a worktree's `.git` is a FILE)
            try:
                if not child.is_file(follow_symlinks=False):
                    continue
                st = child.stat(follow_symlinks=False)
            except OSError:
                continue
            entries.append(_Entry(parts + (child.name,), False, int(st.st_mtime_ns), int(st.st_size)))
            files += 1
            if files >= _MAX_WALK_ENTRIES:
                return entries, files, f"the walk stopped at {_MAX_WALK_ENTRIES:,} files"
        if _now() - started >= WALK_DEADLINE_S:
            note = f"the walk stopped after {WALK_DEADLINE_S:g} s"
            break
        # depth-first in name order: push in reverse so the first is next
        stack.extend(reversed(subdirs))
    return entries, files, note


# --------------------------------------------------------------------------- #
# rendering within the share
# --------------------------------------------------------------------------- #


class _Node:
    __slots__ = ("dirs", "files", "total")

    def __init__(self) -> None:
        self.dirs: dict[str, _Node] = {}
        self.files: list[tuple[str, tuple[str, ...]]] = []
        self.total = 0  # files at or below this folder


def _tree(entries: list[_Entry]) -> _Node:
    root = _Node()
    for e in entries:
        node = root
        for name in e.parts[:-1]:
            node = node.dirs.setdefault(name, _Node())
        if e.is_dir:
            node.dirs.setdefault(e.parts[-1], _Node())
        else:
            node.files.append((e.parts[-1], e.parts))
    def count(n: _Node) -> int:
        n.total = len(n.files) + sum(count(d) for d in n.dirs.values())
        return n.total
    count(root)
    return root


def _names_line(names: list[str], *, max_names: int = MAX_NAMES) -> str:
    cap = max(1, int(max_names))
    shown = [n if len(n) <= MAX_NAME_CHARS else n[: MAX_NAME_CHARS - 1] + "…" for n in names[:cap]]
    more = f", +{len(names) - cap} more" if len(names) > cap else ""
    return ", ".join(shown) + more


#: Priority top-level source directories preferred when trimming or allocating
#: symbol-name budgets under tight context limits (v1.790.0, F5).
_PRIORITY_ROOT_DIRS = frozenset({"src", "lib", "app"})
_GIT_STATUS_TIMEOUT_S = 0.8


def _git_changed_relpaths(base: Path) -> frozenset[str]:
    """Relative POSIX paths reported modified or untracked by ``git status``.

    Fast, bounded (0.8s via ``core.procs.run``), skipped immediately when
    ``.git`` or ``git`` is absent. Never raises."""
    try:
        if not (base / ".git").exists():
            return frozenset()
        git = shutil.which("git")
        if not git:
            return frozenset()
        from ..core import procs

        res = procs.run(
            [git, "-C", str(base), "status", "--porcelain", "-uall"],
            timeout=_GIT_STATUS_TIMEOUT_S,
        )
        if res.timed_out or res.returncode != 0:
            return frozenset()
        out: set[str] = set()
        for raw_line in procs.text(res.stdout, encoding="utf-8").splitlines():
            if len(raw_line) < 4:
                continue
            path_part = raw_line[3:].strip()
            if " -> " in path_part:
                path_part = path_part.split(" -> ", 1)[1].strip()
            path_part = path_part.strip('"').replace("\\", "/").lstrip("./")
            if path_part:
                out.add(path_part)
        return frozenset(out)
    except Exception:  # noqa: BLE001
        return frozenset()


def _priority_rank(parts: tuple[str, ...], priority_paths: frozenset[str]) -> tuple[int, tuple[str, ...]]:
    """Lower rank wins when trimming entries or allocating symbol-name budget:
    0 = git-modified/untracked file (or folder containing one),
    1 = under ``src/`` / ``lib/`` / ``app/``,
    2 = everything else (alphabetical tie-break)."""
    rel = "/".join(parts)
    if priority_paths:
        if rel in priority_paths:
            return (0, tuple(p.lower() for p in parts))
        prefix = rel + "/"
        if any(p.startswith(prefix) for p in priority_paths):
            return (0, tuple(p.lower() for p in parts))
    if parts and parts[0].lower() in _PRIORITY_ROOT_DIRS:
        return (1, tuple(p.lower() for p in parts))
    return (2, tuple(p.lower() for p in parts))


def _render_lines(
    root: _Node,
    names: dict[tuple[str, ...], list[str]],
    *,
    depth: int,
    name_budget: int,
    named_allow: "set[tuple[str, ...]] | None" = None,
    max_files_per_folder: int = MAX_FILES_PER_FOLDER,
    max_names: int = MAX_NAMES,
) -> tuple[list[str], list[bool], list[bool], bool, list[tuple[str, ...]]]:
    """``(lines, is a file, carries names, deeper levels collapsed, line_parts)``
    — one entry per line. When ``named_allow`` is provided, only files in that
    set carry symbol names (used to prioritize dirty & ``src/``/``lib/``/``app/``
    files under tight budgets while preserving alphabetical tree order)."""
    lines: list[str] = []
    is_file: list[bool] = []
    has_names: list[bool] = []
    line_parts: list[tuple[str, ...]] = []
    named = 0
    collapsed = False

    def walk(node: _Node, level: int, prefix: tuple[str, ...]) -> None:
        nonlocal named, collapsed
        pad = "  " * level
        for count, (fname, parts) in enumerate(node.files):
            if count >= max_files_per_folder:
                more = len(node.files) - max_files_per_folder
                lines.append(f"{pad}… and {more:,} more file{'' if more == 1 else 's'}")
                is_file.append(False)
                has_names.append(False)
                line_parts.append(prefix)
                break
            got = names.get(parts) or []
            allow_this = (parts in named_allow) if named_allow is not None else (named < name_budget)
            if got and allow_this:
                named += 1
                lines.append(f"{pad}{fname} — {_names_line(got, max_names=max_names)}")
                has_names.append(True)
            else:
                lines.append(f"{pad}{fname}")
                has_names.append(False)
            is_file.append(True)
            line_parts.append(parts)
        for dname in sorted(node.dirs, key=lambda n: (n.lower(), n)):
            child = node.dirs[dname]
            dparts = prefix + (dname,)
            if level + 1 >= depth:
                if child.total or child.dirs:
                    collapsed = True
                lines.append(f"{pad}{dname}/ ({child.total} file{'' if child.total == 1 else 's'})")
                is_file.append(False)
                has_names.append(False)
                line_parts.append(dparts)
                continue
            lines.append(f"{pad}{dname}/")
            is_file.append(False)
            has_names.append(False)
            line_parts.append(dparts)
            walk(child, level + 1, dparts)

    walk(root, 0, ())
    return lines, is_file, has_names, collapsed, line_parts


def _header(
    folder_name: str,
    files: int,
    depth: int,
    any_names: bool,
    *,
    max_files_per_folder: int = MAX_FILES_PER_FOLDER,
) -> str:
    named = (
        ", each source file followed by its top-level classes and functions() — read "
        "without running any code (Python's parser; a text scan of JavaScript / "
        "TypeScript lines, which can miss a name)"
    ) if any_names else ""
    return (
        f"{HEADING}\n"
        f"The session folder ({folder_name}) to {depth} level{'' if depth == 1 else 's'} (at most "
        f"{max_files_per_folder} files named per folder){named}. "
        f"Heavy and hidden folders (node_modules, .git, build output) are left out. "
        f"{files:,} file{'' if files == 1 else 's'}. You need not list what it shows."
    )


def _footer(parts: list[str], walk_note: str, limit: int) -> str:
    bits = []
    if walk_note:
        bits.append(f"This folder is big: {walk_note}, so the map is not the whole folder.")
    if parts:
        bits.append(
            f"Left out to keep this map within its share of the window ({limit:,} characters): "
            + "; ".join(parts) + "."
        )
    if bits:
        bits.append("Use your file-listing and search tools for the rest.")
    return " ".join(bits)


def _compose(head: str, lines: list[str], foot: str) -> str:
    body = "\n".join(lines)
    return "\n".join(p for p in (head, body, foot) if p)


def render(
    folder_name: str, entries: list[_Entry], names: dict[tuple[str, ...], list[str]],
    *, files: int, walk_note: str, limit: int, depth: int = MAP_DEPTH, names_unread: int = 0,
    priority_paths: frozenset[str] = frozenset(),
    max_files_per_folder: int = MAX_FILES_PER_FOLDER,
    max_names: int = MAX_NAMES,
) -> MapResult:
    """The richest map that fits ``limit`` characters, and what it left out.
    Pure. The steps, each tried only when the one before does not fit:

    1. the tree to ``depth`` levels with every shown source file's names
       (alphabetical order preserved verbatim when ``complete`` fits);
    2. the deepest tree that fits (``depth`` down to 1 levels), with names
       prioritized to git-modified/untracked files and ``src/``/``lib/``/``app/``;
    3. the folder's own entries, prioritizing git-modified and ``src/``/``lib/``/``app/``;
    4. one sentence saying the folder is too big for the share.

    Whatever a step leaves out is named on the map's last line — and in
    :attr:`MapResult.left_out` — never cut silently. ``names_unread`` (Phase 3
    review): source files whose names were not read before
    :data:`NAMES_DEADLINE_S` — said too."""
    if limit < MAP_MIN_CHARS:
        text = (
            f"{HEADING}\nNo map of the session folder ({files:,} files): this model's window "
            "leaves it too little room. Use your file-listing and search tools."
        )
        return MapResult(
            text=text if len(text) <= limit else "", files=files, complete=False, limit=limit,
            walk_note=walk_note, left_out=["the whole map (the window is too small)"],
        )
    root = _tree(entries)
    #: source files with names that a tree to ``(d, f_cap)`` shows (ordered by
    #: priority so tight name budgets keep dirty & src/lib/app symbols first)
    namable_ordered: dict[tuple[int, int], list[tuple[str, ...]]] = {}

    def namable_files_at(d: int, f_cap: int = max_files_per_folder) -> list[tuple[str, ...]]:
        ck = (d, f_cap)
        if ck not in namable_ordered:
            _lines, _is_file, has_names, _c, line_parts = _render_lines(
                root,
                names,
                depth=d,
                name_budget=len(entries) + 1,
                max_files_per_folder=f_cap,
                max_names=max_names,
            )
            eligible = [p for p, hn in zip(line_parts, has_names) if hn]
            eligible.sort(key=lambda p: _priority_rank(p, priority_paths))
            namable_ordered[ck] = eligible
        return namable_ordered[ck]

    def namable_at(d: int, f_cap: int = max_files_per_folder) -> int:
        return len(namable_files_at(d, f_cap))

    def attempt(
        d: int,
        budget: int,
        keep: "int | None" = None,
        f_cap: int = max_files_per_folder,
    ) -> tuple[str, int, int, list[str]]:
        all_namable = namable_files_at(d, f_cap)
        named_allow = (
            set(all_namable[:budget]) if budget < len(all_namable) else None
        )
        lines, is_file, has_names, collapsed, line_parts = _render_lines(
            root,
            names,
            depth=d,
            name_budget=budget,
            named_allow=named_allow,
            max_files_per_folder=f_cap,
            max_names=max_names,
        )
        dropped = 0
        if keep is not None and keep < len(lines):
            dropped = len(lines) - keep
            # Pick the top `keep` entries by priority, then preserve alphabetical order.
            ranked = sorted(
                range(len(lines)),
                key=lambda i: (_priority_rank(line_parts[i], priority_paths), i),
            )
            chosen = sorted(ranked[:keep])
            lines = [lines[i] for i in chosen]
            is_file = [is_file[i] for i in chosen]
            has_names = [has_names[i] for i in chosen]
        named = sum(has_names)
        parts: list[str] = []
        if names_unread:
            parts.append(
                f"the top-level names of {names_unread} more source file"
                f"{'' if names_unread == 1 else 's'} (not read in time; a later turn reads them)"
            )
        if named < namable_at(d, f_cap):
            left = namable_at(d, f_cap) - named
            parts.append(f"the top-level names of {left} source file{'' if left == 1 else 's'}")
        if d < depth and collapsed:
            parts.append(f"the folders below level {d} (shown as file counts)")
        if dropped:
            parts.append(f"{dropped} of the folder's own {dropped + len(lines)} entries")
        text = _compose(
            _header(
                folder_name,
                files,
                d,
                named > 0,
                max_files_per_folder=f_cap,
            ),
            lines,
            _footer(parts, walk_note, limit),
        )
        return text, sum(is_file), named, parts

    best = attempt(depth, namable_at(depth))  # 1.
    if len(best[0]) > limit:
        found = None
        f_steps = _folder_cap_steps(limit, max_files_per_folder)
        for d in range(depth, 0, -1):
            # 2. the deepest tree that fits (stepping down per-folder file cap
            #    on large-window maps before collapsing an entire depth level),
            #    with the most prioritized names that fit in it
            for f_cap in f_steps:
                lo, hi = 0, namable_at(d, f_cap)
                while lo <= hi:
                    mid = (lo + hi) // 2
                    cand = attempt(d, mid, f_cap=f_cap)
                    if len(cand[0]) <= limit:
                        found, lo = cand, mid + 1
                    else:
                        hi = mid - 1
                if found is not None:
                    break
            if found is not None:
                break
        if found is None:  # 3. the folder's own entries, as many as fit
            total = len(
                _render_lines(
                    root,
                    names,
                    depth=1,
                    name_budget=0,
                    max_files_per_folder=max_files_per_folder,
                    max_names=max_names,
                )[0]
            )
            lo, hi = 1, total
            while lo <= hi:
                mid = (lo + hi) // 2
                cand = attempt(1, 0, keep=mid)
                if len(cand[0]) <= limit:
                    found, lo = cand, mid + 1
                else:
                    hi = mid - 1
        if found is None:  # 4. too big even for that
            text = (
                f"{HEADING}\nThe session folder ({folder_name}) is too big to map in this "
                f"map's share of the window ({limit:,} characters): {files:,} files. Use your "
                "file-listing and search tools."
            )
            found = (text if len(text) <= limit else "", 0, 0,
                     ["the whole map (the folder is too big for its share)"])
        best = found
    text, shown, named, parts = best
    return MapResult(
        text=text, files=files, shown=shown, named=named, complete=not parts and not walk_note,
        limit=limit, walk_note=walk_note, left_out=list(parts) + ([walk_note] if walk_note else []),
    )


# --------------------------------------------------------------------------- #
# the cache, and the one entry point
# --------------------------------------------------------------------------- #

_LOCK = threading.Lock()
#: (folder, limit, depth, max_files, max_names) -> (signature, MapResult)
_MAPS: "OrderedDict[tuple[str, int, int, int, int], tuple[str, MapResult]]" = OrderedDict()
#: v1.418.0 (C3.4): (folder, limit, depth, max_files, max_names, top-two-levels
#: signature, MAP_VERSION) -> MapResult — the turn cache that spares the WALK.
_MAP_CACHE: "OrderedDict[tuple[str, int, int, int, int, str, int], MapResult]" = OrderedDict()
#: absolute file path -> (mtime_ns, size, names)
_NAMES: "OrderedDict[str, tuple[int, int, list[str]]]" = OrderedDict()


def _git_state_sig(base: Path) -> bytes:
    """Fast stat fingerprint of ``.git/index`` and ``.git/HEAD`` (following a
    worktree ``.git`` pointer file when present) so ``git add`` / ``git commit``
    invalidates the project map cache and refreshes dirty-file priority."""
    try:
        dot_git = base / ".git"
        if dot_git.is_file():
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.lower().startswith("gitdir:"):
                gd = Path(raw.split(":", 1)[1].strip())
                git_dir = gd if gd.is_absolute() else (base / gd)
            else:
                return b""
        elif dot_git.is_dir():
            git_dir = dot_git
        else:
            return b""
        parts: list[str] = []
        for fname in ("index", "HEAD"):
            p = git_dir / fname
            try:
                st = p.stat()
                parts.append(f"{fname}:{int(st.st_mtime_ns)}:{int(st.st_size)}")
            except OSError:
                parts.append(f"{fname}:missing")
        return ("git\0" + "\0".join(parts) + "\n").encode("utf-8", "replace")
    except OSError:
        return b""


def _signature(entries: list[_Entry], note: str, base: "Path | None" = None) -> str:
    h = hashlib.sha1()
    for e in entries:
        h.update(("\0".join(e.parts) + f"\0{int(e.is_dir)}\0{e.mtime_ns}\0{e.size}\n").encode("utf-8", "replace"))
    if base is not None:
        h.update(_git_state_sig(base))
    h.update(note.encode("utf-8"))
    return h.hexdigest()


def _top_signature(base: Path) -> "str | None":
    """A signature of the folder's TOP TWO LEVELS (v1.418.0, C3.4): the name,
    kind, size and modification time of every entry the map's walk would keep
    in the folder itself and in each folder directly inside it (pruned as
    :func:`_walk` prunes — heavy and ``.``-folders, links and junctions never
    followed). One listing of the folder and one per top-level folder kept;
    nothing deeper is listed. None when the folder cannot be listed, or
    (review) when the check passes :data:`TOP_SIGNATURE_MAX_ENTRIES` entries
    or :data:`WALK_DEADLINE_S` — the turn then walks, bounded, as before.
    BLOCKING."""
    from ..tools.builtins import _SKIP_DIRS

    h = hashlib.sha1()
    started = _now()
    seen = [0]

    class _TooBig(Exception):
        pass

    def listing(here: Path, parts: tuple[str, ...]) -> "list[Path] | None":
        if _now() - started >= WALK_DEADLINE_S:
            raise _TooBig
        try:
            with os.scandir(here) as it:
                children = sorted(it, key=lambda e: (e.name.lower(), e.name))
        except OSError:
            return None
        seen[0] += len(children)
        if seen[0] > TOP_SIGNATURE_MAX_ENTRIES:
            raise _TooBig
        subdirs: list[Path] = []
        for child in children:
            try:
                if child.is_symlink() or (hasattr(child, "is_junction") and child.is_junction()):
                    continue
                is_dir = child.is_dir(follow_symlinks=False)
                if is_dir and (child.name in _SKIP_DIRS or child.name.startswith(".")):
                    continue
                if not is_dir and child.name in _SKIP_DIRS:
                    continue
                # A folder's time is read from the FOLDER (one stat): on NTFS
                # the copy in its parent's listing is updated lazily, so it
                # can lag a file just added inside it — and the next turn
                # would read a different signature for an unchanged folder.
                st = os.stat(child.path, follow_symlinks=False) if is_dir else child.stat(follow_symlinks=False)
            except OSError:
                continue
            key = "\0".join(parts + (child.name,))
            h.update(f"{key}\0{int(is_dir)}\0{int(st.st_mtime_ns)}\0{int(st.st_size)}\n"
                     .encode("utf-8", "replace"))
            if is_dir:
                subdirs.append(Path(child.path))
        return subdirs

    try:
        top = listing(base, ())
        if top is None:
            return None
        for sub in top:
            if listing(sub, (sub.name,)) is None:
                h.update(f"{sub.name}\0unreadable\n".encode("utf-8", "replace"))
        h.update(_git_state_sig(base))
    except _TooBig:
        return None
    return h.hexdigest()


def _remember(ckey: "tuple[str, int, int, int, int, str, int] | None", result: MapResult) -> None:
    """Keep ``result`` in the turn cache (bounded). Under :data:`_LOCK`."""
    if ckey is None:
        return
    _MAP_CACHE[ckey] = result
    _MAP_CACHE.move_to_end(ckey)
    while len(_MAP_CACHE) > MAP_CACHE_MAX:
        _MAP_CACHE.popitem(last=False)


def _copy(result: MapResult) -> MapResult:
    return MapResult(**{**result.__dict__, "left_out": list(result.left_out)})


def _names_for(
    base: Path,
    entries: list[_Entry],
    depth: int = MAP_DEPTH,
    *,
    max_files_per_folder: int = MAX_FILES_PER_FOLDER,
    deeper_max_files: "int | None" = None,
    priority_paths: frozenset[str] = frozenset(),
) -> tuple[dict[tuple[str, ...], list[str]], int]:
    """``(names, unread)``: the top-level names of every source file the map
    can SHOW (at most ``depth`` levels down — a deeper file is only counted,
    so it is never parsed), from the per-file cache when the file did not
    change; ``unread`` counts the files not read because reading passed
    :data:`NAMES_DEADLINE_S` (a cached file's names are still used — they
    cost no read). Candidate source files are prioritized (git-dirty and
    ``src/``/``lib/``/``app/`` first) so big repos populate core modules
    before the 1.5 s deadline.

    When ``deeper_max_files`` is provided and ``< max_files_per_folder``,
    folders at ``len(e.parts) == depth`` are capped at ``deeper_max_files``
    while shallower folders (``len(e.parts) < depth``) keep
    ``max_files_per_folder`` so a ``render()`` fallback to ``depth - 1`` with
    the wider folder cap never drops parsed symbol names."""
    out: dict[tuple[str, ...], list[str]] = {}
    per_folder: dict[tuple[str, ...], int] = {}
    started = _now()
    unread = 0
    candidates: list[tuple[_Entry, str]] = []
    for e in entries:
        if e.is_dir or len(e.parts) > depth:
            continue
        folder_key = e.parts[:-1]
        per_folder[folder_key] = per_folder.get(folder_key, 0) + 1
        level_cap = (
            deeper_max_files
            if (deeper_max_files is not None and len(e.parts) == depth)
            else max_files_per_folder
        )
        if per_folder[folder_key] > level_cap:
            continue  # shown as a count, never named
        suffix = os.path.splitext(e.parts[-1])[1].lower()
        if suffix not in PY_SUFFIXES and suffix not in SCRIPT_SUFFIXES:
            continue
        if e.size > MAX_SOURCE_BYTES:
            continue
        candidates.append((e, suffix))
    candidates.sort(key=lambda item: _priority_rank(item[0].parts, priority_paths))
    for e, suffix in candidates:
        path = base.joinpath(*e.parts)
        key = os.path.normcase(str(path))
        with _LOCK:
            hit = _NAMES.get(key)
            if hit is not None and hit[0] == e.mtime_ns and hit[1] == e.size:
                _NAMES.move_to_end(key)
                names = hit[2]
            else:
                names = None
        if names is None:
            if _now() - started >= NAMES_DEADLINE_S:
                unread += 1
                continue
            names = _names_of(path, suffix)
            with _LOCK:
                BUILDS["parsed"] += 1
                _NAMES[key] = (e.mtime_ns, e.size, names)
                _NAMES.move_to_end(key)
                while len(_NAMES) > _MAX_NAMED_FILES:
                    _NAMES.popitem(last=False)
        if names:
            out[e.parts] = names
    return out, unread


#: How many times a map was built rather than reused (the cache pin reads it).
BUILDS = {"maps": 0, "parsed": 0}


def _names_depth_and_cap(
    entries: list[_Entry],
    limit: int,
    depth: int = MAP_DEPTH,
    *,
    max_files_per_folder: int = MAX_FILES_PER_FOLDER,
) -> tuple[int, int]:
    """Return ``(fit_depth, fit_folder_cap)`` — the deepest level and widest
    per-folder file cap whose nameless tree fits ``limit`` characters."""
    if limit < MAP_MIN_CHARS:
        return 0, max_files_per_folder
    root = _tree(entries)
    f_steps = _folder_cap_steps(limit, max_files_per_folder)
    for d in range(depth, 0, -1):
        for f_cap in f_steps:
            lines = _render_lines(
                root,
                {},
                depth=d,
                name_budget=0,
                max_files_per_folder=f_cap,
            )[0]
            if sum(len(line) + 1 for line in lines) <= limit:
                return d, f_cap
    return 0, max_files_per_folder


def _names_depth(
    entries: list[_Entry],
    limit: int,
    depth: int = MAP_DEPTH,
    *,
    max_files_per_folder: int = MAX_FILES_PER_FOLDER,
) -> int:
    """The deepest level (``depth`` down to 1; 0 = none) whose tree, with no
    names at all, fits ``limit`` characters — the levels whose files the map
    can show by name. Pure. (A share too small for any map reads none.)"""
    return _names_depth_and_cap(
        entries, limit, depth, max_files_per_folder=max_files_per_folder
    )[0]


def build(
    folder: Any,
    *,
    limit: int,
    depth: "int | None" = None,
    max_files_per_folder: "int | None" = None,
    max_names: "int | None" = None,
) -> "MapResult | None":
    """The map of ``folder`` within ``limit`` characters, or None when the
    folder cannot be used. BLOCKING (a walk, and a parse of changed source
    files): async callers use :func:`for_turn`. Never raises."""
    try:
        base = Path(str(folder)).resolve()
        if not base.is_dir():
            return None
    except (OSError, ValueError):
        return None
    eff_depth, eff_files, eff_names = _caps_for_limit(
        int(limit),
        depth=depth,
        max_files_per_folder=max_files_per_folder,
        max_names=max_names,
    )
    key = (os.path.normcase(str(base)), int(limit), eff_depth, eff_files, eff_names)
    # v1.418.0 (C3.4): the top two levels unchanged -> the map this process
    # already made, with NO walk. (Read before the walk below, so a change
    # made while it walks is stored under the OLD signature and the next
    # turn walks again.)
    top = _top_signature(base)
    ckey = (*key, top, MAP_VERSION) if top is not None else None
    if ckey is not None:
        with _LOCK:
            fast = _MAP_CACHE.get(ckey)
            if fast is not None:
                _MAP_CACHE.move_to_end(ckey)
                return _copy(fast)
    entries, files, note = _walk(base)
    sig = _signature(entries, note, base)
    with _LOCK:
        hit = _MAPS.get(key)
        if hit is not None and hit[0] == sig:
            _MAPS.move_to_end(key)
            cached = hit[1]
            _remember(ckey, cached)
            return _copy(cached)
    priority_paths = _git_changed_relpaths(base)
    # Only the levels a tree WITHOUT names could even fit are read for names
    # (Phase 3 review): a deeper file can only ever be inside a "(N files)"
    # count at this share, so reading it is wasted time. The test is the
    # tree's own lines alone (no header, no footer) — a NECESSARY condition
    # for a level to fit, so this never reads less than render can show.
    fit_depth, fit_files = _names_depth_and_cap(
        entries, limit, eff_depth, max_files_per_folder=eff_files
    )
    names, unread = _names_for(
        base,
        entries,
        fit_depth,
        max_files_per_folder=eff_files,
        deeper_max_files=fit_files if fit_files < eff_files else None,
        priority_paths=priority_paths,
    )
    result = render(
        base.name or str(base),
        entries,
        names,
        files=files,
        walk_note=note,
        limit=limit,
        depth=eff_depth,
        names_unread=unread,
        priority_paths=priority_paths,
        max_files_per_folder=eff_files,
        max_names=eff_names,
    )
    with _LOCK:
        BUILDS["maps"] += 1
        if unread:
            # Names were left unread at the deadline: never served as the map
            # of this folder — the next turn reads on and renders again.
            _MAPS.pop(key, None)
        else:
            _MAPS[key] = (sig, result)
            _MAPS.move_to_end(key)
            while len(_MAPS) > _MAX_MAPS:
                _MAPS.popitem(last=False)
            _remember(ckey, result)
    return _copy(result)


def forget() -> None:
    """Drop every remembered map and name (tests)."""
    with _LOCK:
        _MAPS.clear()
        _NAMES.clear()
        _MAP_CACHE.clear()


async def for_turn(
    folder: Any, *, window: "int | None", event_bus: Any = None, session_id: "str | None" = "chat",
) -> "MapResult | None":
    """THE ONE ENTRY POINT: the map for a turn whose model has ``window``
    tokens — built OFF THE LOOP, then scanned by promptguard (the folder's
    names are untrusted text). None when there is no usable folder; never
    raises."""
    limit = map_budget_chars(window)
    try:
        result = await asyncio.to_thread(build, folder, limit=limit)
    except Exception:  # noqa: BLE001 — a map must never break a turn
        log.warning("project map could not be built", exc_info=True)
        return None
    if result is None or not result.text:
        return result
    try:
        from ..core.promptguard import publish_blocked, scan_context

        scanned = scan_context(result.text, source="project map", cap=None)
        if scanned.blocked:
            publish_blocked(event_bus, session_id, scanned)
            text = scanned.text
            if len(text) > limit:
                # A placeholder is longer than what it replaced: keep the share.
                text = text[: max(0, limit - 40)].rsplit("\n", 1)[0] + "\n… (cut to fit its share)"
            result.text = text
            result.blocked = len(scanned.blocked)
            result.complete = False
    except Exception:  # noqa: BLE001 — a map we could not scan is not shown
        log.warning("project map could not be scanned; not shown", exc_info=True)
        return None
    return result


__all__ = [
    "BUILDS", "HEADING", "MAP_CACHE_MAX", "MAP_DEPTH", "MAP_LARGE_DEPTH",
    "MAP_LARGE_MAX_CHARS", "MAP_LARGE_SHARE", "MAP_LARGE_WINDOW_MIN",
    "MAP_MAX_CHARS", "MAP_MEDIUM_DEPTH", "MAP_MEDIUM_MAX_CHARS", "MAP_MIN_CHARS",
    "MAP_SHARE", "MAP_SMALL_WINDOW_MAX", "MAP_VERSION",
    "MAX_FILES_PER_FOLDER", "MAX_FILES_PER_FOLDER_LARGE", "MAX_FILES_PER_FOLDER_MEDIUM",
    "MAX_NAMES", "MAX_NAMES_LARGE", "MapResult", "TOP_SIGNATURE_MAX_ENTRIES",
    "build", "for_turn", "forget", "map_budget_chars", "python_names", "render",
    "script_names", "share_chars",
]
