"""Versions of a document changed on the canvas (idea 34-a, D-34.1).

Every change made on the canvas keeps the file as it was and as it became, so
"Version 3 of 3" can go back. One ``docversion`` row per version: the file's
path, its number for that file (1, 2, 3…), the bytes' sha256, where the copy
is kept (``<home>/versions/<key>/<n><suffix>``), who made it (``jarvis`` or
``you``: the file as it was before Jarvis's first change, or as it was found
changed since, counts as yours), the chat turn, and one line of what changed.

* The first version is the file as it was before the first change on the
  canvas. A file changed somewhere else since its last version (in Word, by
  an Undo, by a change Jarvis made from the chat to the whole file) gets a
  version of its own before the next change, so nothing is ever lost by
  going back. Its words say only "changed outside the canvas".
* Restoring a version writes its copy back (``atomic_write_bytes``) as a NEW
  version, so a restore can itself be undone by restoring the one before.
* D-34.1: the last 50 versions of each document, and none older than 30
  days, on this PC only: ``<home>/versions`` is left out of backups
  (``maintenance.py``). The newest version of a document is always kept. The
  sweep runs when a version is written and in the daily tidy (``daemon/app``).
* 34-b: every writer of a canvas file (what the user types,
  ``documents/user_edit``; a change Jarvis makes to a selected part,
  ``office_tools.DocxEditTool._scoped``; a restore, here) checks the file and
  writes it under ONE lock per file (:func:`file_lock`), so two of them never
  both pass the "has it changed?" check and both write. A Word document open
  in Word is not written here at all: Word holds it ("Open in Word: change
  it there", ``office_live.word_has_open``).

BLOCKING throughout: callers hop off the loop.
"""

from __future__ import annotations

import difflib
import hashlib
import logging
import os
import re
import shutil
import stat
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlmodel import Field, SQLModel, select

from ..core.db import session_scope, storable_text
from ..core.ids import new_id, utcnow

log = logging.getLogger(__name__)

DIRNAME = "versions"
#: D-34.1: how many versions of each document are kept.
KEEP_VERSIONS = 50
#: D-34.1: and for how long.
KEEP_DAYS = 30
#: A file larger than this is not copied (a version must not fill the disk).
MAX_COPY_BYTES = 200 * 1024 * 1024

MADE_BY = ("jarvis", "you")

#: 34-b: the words of a kept state nobody on the canvas made: the file before
#: its first change here, and the file as it was found changed since. 34-b
#: review: only what is known. Another program, an Undo and a change Jarvis
#: makes from the chat to the whole file all change it without a version, and
#: nothing records which of them it was.
FIRST_WORDS = "as it was before the first change here"
CHANGED_WORDS = "changed outside the canvas"

#: 34-b review: the block ids a version's words may carry (a change Jarvis
#: made says "replaced a table (t:1) with 2 tables", a markdown one "replaced
#: l:3-5 with 4 lines"). A user reads words, never ids (``plain_words``).
_IDS_IN_BRACKETS = re.compile(r"\s*\((?:[ptx]:[1-9]\d{0,5})(?:,\s*[ptx]:[1-9]\d{0,5})*\)")
_MD_LINES_ID = re.compile(r"(?<![\w:])l:([1-9]\d{0,6})-([1-9]\d{0,6})(?![\w-])")

#: 34-b: what a restore says when Word has the document open.
RESTORE_IN_WORD = (
    "This document is open in Word, so it was not changed here: close it in Word "
    "first, then restore this version."
)


#: 34-c: what a restore says when Excel has the workbook open.
RESTORE_IN_EXCEL = (
    "This workbook is open in Excel, so it was not changed here: close it in Excel "
    "first, then restore this version."
)


class OpenInWord(OSError):
    """A canvas write refused because Word has the document open (34-b), or
    Excel the workbook (34-c). Its message is a sentence for the user
    (``core/failures.own_sentence`` keeps it: the class lives in this
    package)."""


_LOCKS_GUARD = threading.Lock()
_LOCKS: "dict[str, threading.RLock]" = {}


def _lock_key(path: "str | Path") -> str:
    """The file itself, whatever the spelling: links followed, case folded on
    Windows (the canvas, the chat's folder and a version's row may spell one
    file three ways)."""
    try:
        p = os.path.realpath(os.path.abspath(str(path)))
    except (OSError, ValueError):
        p = os.path.abspath(str(path))
    return os.path.normcase(os.path.normpath(p))


def file_lock(path: "str | Path") -> "threading.RLock":
    """34-b: THE lock every canvas writer holds while it checks the file and
    writes it (``with file_lock(path): ...``). One per file, kept for the
    process's life (a few bytes each). Re-entrant, so a writer may call
    another that takes it too."""
    key = _lock_key(path)
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def open_in_word(path: "str | Path") -> bool:
    """Whether Word has *path* open now (``office_live.word_has_open``).
    Never raises: a check that cannot answer says no."""
    try:
        from .office_live import word_has_open

        return bool(word_has_open(path))
    except Exception:  # noqa: BLE001
        return False


def open_in_excel(path: "str | Path") -> bool:
    """34-c: whether Excel has the workbook *path* open now
    (``office_live.workbook_has_open``). Never raises: a check that cannot
    answer says no."""
    try:
        from .office_live import workbook_has_open

        return bool(workbook_has_open(path))
    except Exception:  # noqa: BLE001
        return False


class DocVersion(SQLModel, table=True):
    """One kept state of a document changed on the canvas."""

    __tablename__ = "docversion"

    id: str = Field(default_factory=lambda: new_id("ver"), primary_key=True)
    #: The file, as one short key (``path_key``): its folder in versions/.
    path_key: str = Field(default="", index=True)
    path: str = ""
    #: 1, 2, 3… for this file; never reused.
    n: int = 0
    sha256: str = ""
    size: int = 0
    copy_path: str = ""
    #: jarvis | you
    made_by: str = "jarvis"
    #: The chat turn that made it ("" for yours).
    turn_id: str = ""
    #: One line: what changed ("replaced a table (t:1) with 2 tables").
    words: str = ""
    created_at: datetime = Field(default_factory=utcnow, index=True)


def path_key(path: "str | Path") -> str:
    """One key per file: the absolute path, case folded on Windows."""
    p = os.path.normpath(os.path.abspath(str(path)))
    if os.name == "nt":
        p = p.lower()
    return hashlib.sha256(p.encode("utf-8", "surrogatepass")).hexdigest()[:24]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def copy_suffix(path: "str | Path") -> str:
    """The ending a kept copy of *path* is named with, so it is read as the
    same kind of file: its suffix, and a chart's whole ``.chart.json`` (34-c:
    ``.json`` alone would read as any JSON file)."""
    name = Path(str(path)).name.lower()
    if name.endswith(".chart.json"):
        return ".chart.json"
    return Path(name).suffix[:12]


def as_dict(v: DocVersion) -> "dict[str, Any]":
    """One version as the canvas and the tools read it."""
    return _row(v)


def plain_words(words: str) -> str:
    """34-b review: a version's words as a user reads them, with no block id
    in them: "replaced a table (t:1) with 2 tables" reads "replaced a table
    with 2 tables", "replaced l:3-5 with 4 lines" reads "replaced lines 3 to 5
    with 4 lines". Every reader of a version (the canvas's Versions list and
    version line, ``document_versions``) gets them through :func:`_row`, rows
    kept before this release included; the row itself keeps what was written."""

    def lines(m: "re.Match[str]") -> str:
        a, b = m.group(1), m.group(2)
        return f"line {a}" if a == b else f"lines {a} to {b}"

    return _MD_LINES_ID.sub(lines, _IDS_IN_BRACKETS.sub("", str(words or "")))


def _row(v: DocVersion) -> "dict[str, Any]":
    return {
        "id": v.id,
        "n": v.n,
        "sha256": v.sha256,
        "size": v.size,
        "made_by": v.made_by,
        "words": plain_words(v.words),
        "created_at": v.created_at.isoformat() if v.created_at else "",
    }


def versions_of(engine: Any, path: "str | Path") -> "list[DocVersion]":
    key = path_key(path)
    with session_scope(engine) as s:
        rows = list(s.exec(select(DocVersion).where(DocVersion.path_key == key).order_by(DocVersion.n)))
        for r in rows:
            s.expunge(r)
    return rows


def get_version(engine: Any, version_id: str) -> "DocVersion | None":
    with session_scope(engine) as s:
        row = s.get(DocVersion, str(version_id or ""))
        if row is not None:
            s.expunge(row)
        return row


def record(
    engine: Any,
    home: "str | Path",
    path: "str | Path",
    data: bytes,
    *,
    made_by: str = "jarvis",
    turn_id: str = "",
    words: str = "",
) -> "DocVersion | None":
    """Keep *data* as the newest version of *path*, unless the newest already
    holds these exact bytes. Returns the newest version. None (logged) when it
    could not be kept: a version is never worth a failed change."""
    if made_by not in MADE_BY:
        made_by = "jarvis"
    if len(data) > MAX_COPY_BYTES:
        log.info("a version of a %d-byte file was not kept (too large)", len(data))
        return None
    key = path_key(path)
    sha = _sha(data)
    suffix = copy_suffix(path)
    try:
        # C15-B12: serialize version allocation, copy write, DB insert, and
        # sweep under the document's re-entrant lock, and give each version a
        # unique copy filename so concurrent saves can never collide on one file.
        with file_lock(path):
            existing = versions_of(engine, path)
            if existing and existing[-1].sha256 == sha:
                return existing[-1]
            n = (existing[-1].n + 1) if existing else 1
            row_id = new_id("ver")
            folder = Path(home) / DIRNAME / key
            folder.mkdir(parents=True, exist_ok=True)
            copy = folder / f"{n}-{row_id}{suffix}"
            from ..tools.base import atomic_write_bytes

            atomic_write_bytes(copy, data)
            row = DocVersion(
                id=row_id,
                path_key=key, path=storable_text(str(path)), n=n, sha256=sha, size=len(data),
                copy_path=str(copy), made_by=made_by, turn_id=str(turn_id or "")[:80],
                words=str(words or "")[:300],
            )
            with session_scope(engine) as s:
                s.add(row)
                s.commit()
                s.refresh(row)
                s.expunge(row)
            sweep(engine, home, path=path)
            return row
    except Exception:  # noqa: BLE001
        log.warning("a version of a document could not be kept", exc_info=True)
        return None


def keep_current(engine: Any, home: "str | Path", path: "str | Path") -> "DocVersion | None":
    """Before a change: keep the file as it is now, as YOURS, when no version
    holds it yet (the first change, or the file changed elsewhere since). 34-b:
    it says which of the two it is, so the Versions list never shows a
    nameless row."""
    with file_lock(path):
        try:
            data = Path(path).read_bytes()
        except OSError:
            return None
        try:
            had = bool(versions_of(engine, path))
        except Exception:  # noqa: BLE001 — record() says so if the store is down
            had = False
        return record(engine, home, path, data, made_by="you", words=CHANGED_WORDS if had else FIRST_WORDS)


def listing(engine: Any, path: "str | Path") -> "dict[str, Any]":
    """What the canvas's version line reads: every version, and whether the
    file still holds the newest one."""
    rows = versions_of(engine, path)
    try:
        current = _sha(Path(path).read_bytes())
    except OSError:
        current = ""
    return {
        "path": str(path),
        "versions": [_row(v) for v in rows],
        "current_sha256": current,
        "current_n": next((v.n for v in reversed(rows) if v.sha256 == current), 0),
    }


def read_copy(v: DocVersion) -> bytes:
    p = Path(v.copy_path)
    data = p.read_bytes()
    if _sha(data) != v.sha256:
        raise ValueError("this version's kept copy was changed, so it was not used")
    return data


#: Lines a comparison names before it says how many more there are.
COMPARE_LINES_MAX = 200

#: 34-b review (round 4): the most items (lines, or a paragraph's words) a
#: side that one ``difflib`` comparison is given. Its matcher grows with the
#: cube of a side when items repeat (blank lines, spaces): 200 a side takes
#: about 0.04 s at worst here, 5,000 took 202 s...
DIFF_PIECE_MAX = 200
#: ...and the most cells (items a side multiplied) all its comparisons in one
#: diff are given together (about 0.4 s at worst). A stretch past either is
#: one change: every item of both sides once, coarser and never wrong.
DIFF_CELLS_MAX = 400_000
#: How deep the stretches between anchor lines are split again.
_DIFF_DEPTH_MAX = 64


def bounded_opcodes(a: "list[Any]", b: "list[Any]") -> "list[tuple[str, int, int, int, int]]":
    """34-b review (round 4): ``difflib``'s opcodes for *a* → *b*, in a
    bounded time whatever the input, for both diffs this phase runs (the
    chat's Compare, :func:`compare`, and the word diff of what the user types,
    ``user_edit._changes``, under the file's lock). The items both sides share
    at the start and at the end are set aside first; a middle of at most
    :data:`DIFF_PIECE_MAX` items a side goes through ``difflib`` while
    :data:`DIFF_CELLS_MAX` lasts; a longer middle is cut at the items that
    occur once on each side, in the same order (the longest such chain, as
    the canvas's ``lib/diff`` does), and each stretch between them is diffed
    the same way. Anything left is one ``replace``. Neighbouring changes are
    joined, as ``difflib`` gives them."""
    budget = [DIFF_CELLS_MAX]
    out: list[tuple[str, int, int, int, int]] = []
    _diff_into(out, a, b, 0, len(a), 0, len(b), budget, 0)
    return _joined(out)


def _diff_into(out: "list[Any]", a: "list[Any]", b: "list[Any]", i0: int, i1: int, j0: int, j1: int,
               budget: "list[int]", depth: int) -> None:
    h = 0
    while i0 + h < i1 and j0 + h < j1 and a[i0 + h] == b[j0 + h]:
        h += 1
    if h:
        out.append(("equal", i0, i0 + h, j0, j0 + h))
    i0, j0 = i0 + h, j0 + h
    t = 0
    while i0 < i1 - t and j0 < j1 - t and a[i1 - 1 - t] == b[j1 - 1 - t]:
        t += 1
    _diff_middle(out, a, b, i0, i1 - t, j0, j1 - t, budget, depth)
    if t:
        out.append(("equal", i1 - t, i1, j1 - t, j1))


def _diff_middle(out: "list[Any]", a: "list[Any]", b: "list[Any]", i0: int, i1: int, j0: int, j1: int,
                 budget: "list[int]", depth: int) -> None:
    n, m = i1 - i0, j1 - j0
    if not n and not m:
        return
    if not n:
        out.append(("insert", i0, i0, j0, j1))
        return
    if not m:
        out.append(("delete", i0, i1, j0, j0))
        return
    if n <= DIFF_PIECE_MAX and m <= DIFF_PIECE_MAX:
        if n * m <= budget[0]:
            budget[0] -= n * m
            matcher = difflib.SequenceMatcher(None, a[i0:i1], b[j0:j1], autojunk=False)
            for tag, a1, a2, b1, b2 in matcher.get_opcodes():
                out.append((tag, i0 + a1, i0 + a2, j0 + b1, j0 + b2))
            return
    elif depth < _DIFF_DEPTH_MAX:
        chain = _anchors(a, b, i0, i1, j0, j1)
        if chain:
            pi, pj = i0, j0
            for i, j in chain:
                _diff_into(out, a, b, pi, i, pj, j, budget, depth + 1)
                out.append(("equal", i, i + 1, j, j + 1))
                pi, pj = i + 1, j + 1
            _diff_into(out, a, b, pi, i1, pj, j1, budget, depth + 1)
            return
    out.append(("replace", i0, i1, j0, j1))


def _anchors(a: "list[Any]", b: "list[Any]", i0: int, i1: int, j0: int, j1: int) -> "list[tuple[int, int]]":
    """The items that occur exactly once in ``a[i0:i1]`` and once in
    ``b[j0:j1]``, as the longest chain whose places rise on both sides
    (patience sorting)."""
    import bisect

    once_a: dict[Any, int] = {}
    for i in range(i0, i1):
        once_a[a[i]] = -1 if a[i] in once_a else i
    once_b: dict[Any, int] = {}
    for j in range(j0, j1):
        once_b[b[j]] = -1 if b[j] in once_b else j
    pairs = [(i, once_b[x]) for x, i in once_a.items() if i >= 0 and once_b.get(x, -1) >= 0]
    pairs.sort()
    tails: list[int] = []  # the j of the last pair of the best chain of each length
    tail_at: list[int] = []  # ...and that pair's index
    before = [-1] * len(pairs)
    for k, (_i, j) in enumerate(pairs):
        pos = bisect.bisect_left(tails, j)
        if pos:
            before[k] = tail_at[pos - 1]
        if pos == len(tails):
            tails.append(j)
            tail_at.append(k)
        else:
            tails[pos] = j
            tail_at[pos] = k
    chain: list[tuple[int, int]] = []
    k = tail_at[-1] if tail_at else -1
    while k >= 0:
        chain.append(pairs[k])
        k = before[k]
    return chain[::-1]


def _joined(ops: "list[tuple[str, int, int, int, int]]") -> "list[tuple[str, int, int, int, int]]":
    out: list[tuple[str, int, int, int, int]] = []
    for op in ops:
        if op[1] == op[2] and op[3] == op[4]:
            continue
        if out and (out[-1][0] == "equal") == (op[0] == "equal"):
            _tag, i1, _i2, j1, _j2 = out[-1]
            i2, j2 = op[2], op[4]
            tag = "equal" if op[0] == "equal" else (
                "replace" if i2 > i1 and j2 > j1 else "delete" if i2 > i1 else "insert"
            )
            out[-1] = (tag, i1, i2, j1, j2)
        else:
            out.append(op)
    return out


def version_read(v: DocVersion) -> "tuple[list[str], bool, str]":
    """A kept version's text, line by line, read WHOLE from its sha-checked
    copy (``blocks.compare_read``): ``(lines, cut, unread)``. 34-b review:
    never the canvas's capped tree, so a change past its 3000th part or a
    table's 400th row is compared too; round 4: ``unread`` marks what the
    lines leave out, apart from the look, the settings and the properties."""
    import tempfile

    from .blocks import compare_read

    data = read_copy(v)
    with tempfile.TemporaryDirectory(prefix="ij-version-") as tmp:
        copy = Path(tmp) / f"v{v.n}{copy_suffix(v.path)}"
        copy.write_bytes(data)
        return compare_read(copy)


def version_lines(v: DocVersion) -> "tuple[list[str], bool]":
    """``(lines, cut)`` of :func:`version_read`."""
    lines, cut, _unread = version_read(v)
    return lines, cut


def compare(engine: Any, path: "str | Path", n: int) -> "dict[str, Any]":
    """34-b: what changed in version *n* of *path*, compared with the kept
    version before it, line by line: ``{n, before, removed, added, lines,
    more, cut, compared}`` where ``lines`` is ``[("-" | "+", text)]`` in
    document order (at most :data:`COMPARE_LINES_MAX`; ``more`` counts the
    rest). Both versions are read whole; ``cut`` says one was longer than
    ``blocks.COMPARE_MAX_LINES`` lines (or ``COMPARE_MAX_CHARS``) and only
    its first ``compared`` lines were read, so the answer covers only the
    first part (and must never say no words changed). Round 4: the diff is
    :func:`bounded_opcodes` (bounded whatever the two versions hold), and
    ``other_changed`` says the lines are the same but what Compare does not
    read (besides the look, the settings and the properties) is not
    (``blocks.compare_read``'s mark), so "No words changed" is never said
    over it. Raises ``LookupError`` in words when there is no such version
    or none before it."""
    rows = versions_of(engine, path)
    name = Path(str(path)).name
    idx = next((i for i, r in enumerate(rows) if r.n == n), None)
    if idx is None:
        have = ", ".join(str(r.n) for r in rows) or "none"
        raise LookupError(f"{name} has no version {n} (kept: {have})")
    if idx == 0:
        raise LookupError(f"version {n} is the first kept version of {name}, so there is none before it to compare with")
    before, after = rows[idx - 1], rows[idx]
    (a, cut_a, unread_a), (b, cut_b, unread_b) = version_read(before), version_read(after)
    cut = cut_a or cut_b
    # How many lines were read of the version(s) that were cut short.
    compared = min(len(x) for x, c in ((a, cut_a), (b, cut_b)) if c) if cut else max(len(a), len(b))
    lines: list[tuple[str, str]] = []
    removed = added = 0
    for tag, i1, i2, j1, j2 in bounded_opcodes(a, b):
        if tag == "equal":
            continue
        for line in a[i1:i2]:
            lines.append(("-", line))
            removed += 1
        for line in b[j1:j2]:
            lines.append(("+", line))
            added += 1
    return {
        "n": after.n, "before": before.n, "removed": removed, "added": added,
        "lines": lines[:COMPARE_LINES_MAX], "more": max(0, len(lines) - COMPARE_LINES_MAX),
        "cut": cut, "compared": compared,
        "other_changed": not cut and not lines and unread_a != unread_b,
    }


def restore(engine: Any, home: "str | Path", version_id: str) -> "dict[str, Any]":
    """Write a version back to its file as a NEW version. The file as it is
    now is kept first when no version holds it, so the restore can be undone
    by restoring that one. Raises ``LookupError`` / ``ValueError`` /
    ``OSError`` with plain words."""
    v = get_version(engine, version_id)
    if v is None:
        raise LookupError("that version is not kept any more")
    target = Path(v.path)
    # 34-b: the check and the write under the file's one lock, and never a
    # write over a Word document that Word has open.
    with file_lock(target):
        if open_in_word(target):
            raise OpenInWord(RESTORE_IN_WORD)
        if open_in_excel(target):
            raise OpenInWord(RESTORE_IN_EXCEL)
        return _restore_locked(engine, home, v, target)


def _restore_locked(engine: Any, home: "str | Path", v: DocVersion, target: Path) -> "dict[str, Any]":
    data = read_copy(v)
    if keep_current(engine, home, target) is None and target.exists():
        # 34-a review: the file as it is now could not be kept (too large, a
        # read or disk fault). Writing over it would leave it kept nowhere, so
        # the restore goes on only when an earlier version already holds it.
        try:
            now = _sha(target.read_bytes())
        except OSError:
            now = ""
        if not now or not any(r.sha256 == now for r in versions_of(engine, target)):
            raise OSError(
                "The file as it is now could not be kept first, so it was not "
                "replaced. Nothing was changed."
            )
    from ..tools.base import atomic_write_bytes

    atomic_write_bytes(target, data)
    row = record(
        engine, home, target, data, made_by="you",
        words=f"restored version {v.n}",
    )
    # The restore always shows as its own version, even when the bytes match
    # the newest (a restore of the newest is a no-op and says so).
    return {"restored": v.n, "version": _row(row) if row else None, "path": str(target)}


def _is_link_or_junction(path: Path) -> bool:
    """True for POSIX/Windows symlinks AND Windows NTFS directory junctions (C19-B6)."""
    try:
        if path.is_symlink():
            return True
        is_junc = getattr(os.path, "isjunction", None)
        if callable(is_junc) and is_junc(path):
            return True
    except OSError:
        return True
    return False


def _safe_copy_inside_root(cp: Path, root: Path, root_res: Path) -> bool:
    """True only when *cp* resolves strictly inside *root_res* AND neither *cp*
    nor any component from *root* down to *cp* is a symlink or NTFS junction
    (C19-B6)."""
    if _is_link_or_junction(cp):
        return False
    try:
        cp_res = cp.resolve()
        cp_res.relative_to(root_res)
    except (OSError, ValueError):
        return False
    if cp_res == root_res:
        return False
    # Walk lexical path components from root -> cp (when cp is spelled under
    # root or root_res) AND parent chain of cp so an intermediate NTFS junction
    # or symlink parent (e.g. home/versions/doc_hash_junc/file.pdf) is refused.
    for base in (root, root_res):
        try:
            rel = cp.relative_to(base)
        except ValueError:
            continue
        cur = base
        if _is_link_or_junction(cur):
            return False
        for part in rel.parts:
            cur = cur / part
            if _is_link_or_junction(cur):
                return False
        return True
    # Spelled differently (e.g. case or unnormalized) — walk parents up to root_res.
    cur = cp
    while True:
        if _is_link_or_junction(cur):
            return False
        parent = cur.parent
        if parent == cur:
            break
        try:
            if parent.resolve() == root_res:
                return not _is_link_or_junction(parent)
        except OSError:
            return False
        cur = parent
    return False


def sweep(engine: Any, home: "str | Path", *, path: "str | Path | None" = None) -> int:
    """D-34.1: drop versions past the newest 50 of a document, and versions
    older than 30 days, never a document's newest. One document (*path*) or
    all. Returns how many were removed. Never raises."""
    removed = 0
    try:
        home_p = Path(home)
        root = home_p / DIRNAME
        home_res = home_p.resolve()
        root_safe = False
        root_res: Path | None = None
        if not _is_link_or_junction(root):
            try:
                cand_root = root.resolve()
                cand_root.relative_to(home_res)
                if cand_root != home_res:
                    root_res = cand_root
                    root_safe = True
            except (OSError, ValueError):
                root_safe = False
        cutoff = utcnow() - timedelta(days=KEEP_DAYS)
        with session_scope(engine) as s:
            q = select(DocVersion)
            if path is not None:
                q = q.where(DocVersion.path_key == path_key(path))
            rows = list(s.exec(q.order_by(DocVersion.path_key, DocVersion.n)))
            by_key: dict[str, list[DocVersion]] = {}
            for r in rows:
                by_key.setdefault(r.path_key, []).append(r)
            gone: list[DocVersion] = []
            for _key, vs in by_key.items():
                newest = vs[-1]
                for idx, r in enumerate(vs):
                    if r is newest:
                        continue
                    too_many = idx < len(vs) - KEEP_VERSIONS
                    created = r.created_at
                    if created is not None and created.tzinfo is None and cutoff.tzinfo is not None:
                        created = created.replace(tzinfo=cutoff.tzinfo)
                    too_old = created is not None and created < cutoff
                    if too_many or too_old:
                        gone.append(r)
            for r in gone:
                try:
                    cp = Path(r.copy_path)
                    if not root_safe or root_res is None or not _safe_copy_inside_root(cp, root, root_res):
                        continue
                    cp.unlink(missing_ok=True)
                except OSError:
                    continue  # kept until the copy can go
                s.delete(r)
                removed += 1
            s.commit()
        if root_safe and root_res is not None and root.is_dir():
            for folder in root.iterdir():
                try:
                    if _is_link_or_junction(folder):
                        continue
                    folder_res = folder.resolve()
                    folder_res.relative_to(root_res)
                    if folder_res == root_res:
                        continue
                    st = os.lstat(folder)
                    if stat.S_ISDIR(st.st_mode) and not any(folder.iterdir()):
                        folder.rmdir()
                except (OSError, ValueError):
                    continue
    except Exception:  # noqa: BLE001 — a tidy-up never fails a change
        log.warning("the document versions could not be tidied", exc_info=True)
    return removed
