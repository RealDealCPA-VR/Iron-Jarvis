"""Figures in a document Iron Jarvis wrote keep their links (idea 30, phase
30-c, D-30.2).

A reply's figures link to where they were read (30-a) or how they were
worked out (30-b). When Iron Jarvis WRITES a document (``write_document``,
``docx_edit``, ``excel_apply_spec``), the figures it put in it link the same
way, in the preview and on the canvas beside the chat, while THE FILE ITSELF
STAYS CLEAN: the links live in a file beside it, ``<file>.sources.json``
(D-30.2: the file you send holds no odd links).

THE RULE IS 30-a's: a link comes only from Iron Jarvis's own record of what
it read, never from what a model wrote.

* WHAT IS LINKED: after the write, the new file is read back by the same
  readers every read uses (``readers.extract_text`` with its layout,
  ``sources.source_map_for``, ``sources.marks_for_output``), so each figure
  in it has its place in the NEW file (``{paragraph}``, ``{table, row,
  col}``, ``{page, line}``, ``{line}``, ``{row, col}``, ``{sheet, cell}``).
  A figure is linked only when (a) the call itself wrote that value (its key
  is in the content or the operations' new words: :func:`written_keys`) AND
  ADDED it there: a whole file written (``write_document``, even over a file
  that was there) is all the call's; in a file the call CHANGED, read by
  :func:`place_texts` just before the change (``docx_edit``) or by
  :func:`before_write` (``excel_apply_spec``), a figure counts only where
  the change added that value (:func:`_made_by_edit`: each paragraph, line
  and table row compared by its words, never its number; a place the file
  held word for word is left alone; a figure links only when the whole file
  holds more copies of its value after the change than before, counted
  place by place (a paragraph or row held twice counts twice), and the
  place it rewrote did not hold that value; ``excel_apply_spec``: a
  cell it wrote that did not hold that value), so a figure the user's
  document already held, in a place the change left alone or carried into
  what it wrote without adding a copy of its value, is not said to come
  from a file Iron Jarvis read (when the change DID add a copy, which place
  links follows :func:`_pairs`); and (b) the turn (a chat reply, or an
  agent run) has a record of it: a mark of the turn's own reads or
  calculations, matched by value (``sources._places``), never a record of
  the written file itself. Nothing is dotted as having no record: D-30.1's
  dotted line is for replies.
* WHAT THE FILE HOLDS: any figure link a model put in the content
  (``[48,210](#source/…)``, a cell's ``#excel/…``) is turned back into its
  words before the write (:func:`clean`), whatever the turn read.
* THE FILE BESIDE IT: one entry per version of the file's bytes, keyed by
  its sha256 (at most :data:`MAX_VERSIONS`, newest kept), so an Undo or a
  restored version that puts earlier bytes back finds that version's links
  again, and a file changed since shows none. It holds the figure as the new
  file writes it, its place there and the record ids: never a line of the
  file it was read from (those stay in the record, behind the read policy).
  The figures are read from ONE read of the file's bytes (a copy of exactly
  those bytes), and kept under their sha256 only when the file still holds
  those bytes, checked under the same lock the file beside is read and
  written under (written atomically); a file of that name that is not Iron
  Jarvis's is never read, written over or removed.
* THE RECORD IT NAMES lasts as long as the chat: rows a run wrote have no
  chat (they go after ``source_store.ORPHAN_DAYS``), so the rows a file
  beside names are given the chat of the call (``source_store.home_marks``).
* WHAT THE PAGE IS GIVEN (:func:`links_for`): only the entry for the file's
  bytes NOW; each id must be a record that still exists whose value is the
  figure's, and the figure's words must key to that value, so a file beside
  written by anything else links nothing it should not.
* UNDO (:func:`after_undo`): the file Iron Jarvis made is gone again, so
  its file beside it goes too; a file put back to earlier bytes keeps only
  the entry for those bytes.

BLOCKING throughout (file reads, hashing, SQLite, and :func:`clean` and
:func:`written_keys`, which walk every string of a content that may hold
40,000 rows): callers hop off the loop, each door's cleaning and keying
included (``tests/test_leap30c_sidecar.py::
test_no_door_cleans_or_keys_on_the_event_loop``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from ..core.numbers import figures

log = logging.getLogger(__name__)

#: The file beside a document that holds its figures' links (D-30.2).
SIDECAR_SUFFIX = ".sources.json"
#: What the file beside says it is (a file of that name written by anything
#: else is never read, changed or removed).
SIDECAR_KIND = "iron-jarvis-figure-links"
SIDECAR_VERSION = 1
#: Figures kept for one version of a file.
MAX_FIGURES = 400
#: Versions of one file's bytes kept in its file beside.
MAX_VERSIONS = 8
#: A file beside larger than this is not read.
MAX_SIDECAR_BYTES = 2 * 1024 * 1024
#: The writers whose documents keep their links (each pinned by a test in
#: ``tests/test_leap30c_sidecar.py``; ``write_file`` is pinned as NOT one).
WRITERS = ("write_document", "docx_edit", "excel_apply_spec")
#: The places a figure may have in the new file (anything else is dropped).
_PLACE_INTS = ("page", "line", "col", "paragraph", "table", "row")
_PLACE_STRS = ("sheet", "cell")
_ID_RX = re.compile(r"^src_[0-9a-f]{8,32}$")

#: Every read-change-write of a file beside a document is under this lock.
_LOCK = threading.Lock()


def sidecar_path(path: "str | Path") -> Path:
    """``<file>.sources.json`` beside ``path``."""
    return Path(str(path) + SIDECAR_SUFFIX)


# --------------------------------------------------------------------------- #
# what the call wrote
# --------------------------------------------------------------------------- #
def clean(value: Any) -> Any:
    """``value`` with every figure link a model wrote turned back into its
    words, in every string inside it (a document's text, a row's cells, a
    sheet's rows, an operation's new words, an option's text). Same shape
    back; a value with no link is returned as it is."""
    from .sources import has_figure_link, strip_model_links

    if isinstance(value, str):
        return strip_model_links(value) if has_figure_link(value) else value
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, tuple):
        return tuple(clean(v) for v in value)
    if isinstance(value, dict):
        return {k: clean(v) for k, v in value.items()}
    return value


def _strings(value: Any, *, skip: "frozenset[str]" = frozenset()) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, bool) or value is None:
        return
    elif isinstance(value, (int, float)):
        yield repr(value) if isinstance(value, float) else str(value)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v, skip=skip)
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in skip:
                continue
            yield from _strings(v, skip=skip)


def written_keys(value: Any, *, skip: "Iterable[str]" = ()) -> "set[str]":
    """The figures (as compared) in what a call wrote: every string and
    number inside ``value``, leaving out the keys named in ``skip`` (what an
    operation FINDS, never what it writes). BLOCKING (a regex over every
    string): on the worker thread only."""
    out: set[str] = set()
    for text in _strings(value, skip=frozenset(skip)):
        if text:
            out.update(f.key for f in figures(text))
    return out


def _turn_marks(ctx: Any) -> "list[dict]":
    from .sources import SourceTurn

    turn = getattr(ctx, "source_turn", None)
    if not isinstance(turn, SourceTurn):
        return []
    marks, _reads = turn.snapshot()
    return marks


def linkable_keys(ctx: Any, written: Any, *, skip: "Iterable[str]" = ()) -> "set[str]":
    """The figures of what a call wrote (``written``) that the turn has a
    record of; empty, without walking ``written``, when the turn has none.
    BLOCKING: on the worker thread only."""
    from .sources import _places

    marks = _turn_marks(ctx)
    if not marks:
        return set()
    return written_keys(written, skip=skip) & set(_places(marks))


@dataclass(frozen=True)
class Places:
    """What a document holds where a figure may sit (idea 30-c), read just
    before a call changes it, so only a figure the change ADDED links
    (:func:`_made_by_edit`): the words of each paragraph and of each line by
    number, of each table, row by row, by number, and the order of a Word
    document's paragraphs and tables (``order``: ``"p:1"``, ``"t:1"``...);
    for a workbook, the figures each ``(sheet, cell)`` holds (``cells``).
    Nothing in a document is compared by its number: an edit can add or take
    away a paragraph, a row or a table (``insert_after``, ``replace_block``
    turning a paragraph into a table, a table into words, or a table into a
    bigger one), which moves the number of every one after it."""

    paragraphs: "dict[int, str]" = field(default_factory=dict)
    lines: "dict[int, str]" = field(default_factory=dict)
    tables: "dict[int, tuple[tuple[str, ...], ...]]" = field(default_factory=dict)
    order: "tuple[str, ...]" = ()
    cells: "dict[tuple[str, str], frozenset[str]] | None" = None


def _workbook_cells(p: Path) -> "dict[tuple[str, str], frozenset[str]]":
    """The figures each cell of a workbook holds, read by the reader every
    read uses (a formula's kept result, or its words when it has none).
    Raises when the workbook cannot be read."""
    from .readers import extract_text
    from .sources import marks_for_output, source_map_for

    layout: dict[str, Any] = {}
    text = extract_text(p, layout=layout)
    smap = source_map_for(p, text, text, layout)
    out: dict[tuple[str, str], set[str]] = {}
    for m in (marks_for_output(text, smap) if smap else []):
        where = _clean_place(m.locator)
        out.setdefault((str(where.get("sheet") or ""), str(where.get("cell") or "")), set()).add(m.key)
    return {k: frozenset(v) for k, v in out.items()}


def place_texts(path: "str | Path") -> "Places | None":
    """The :class:`Places` of the file at ``path``: a Word document's
    paragraphs and table cells by the canvas's own numbers (``blocks``, the
    numbers the readers give a figure's place) in their order, a workbook's
    figures by cell, any other file's lines as the reader numbers them. None
    when it cannot be read. BLOCKING."""
    p = Path(str(path))
    try:
        suffix = p.suffix.lower()
        if suffix == ".docx":
            from .blocks import docx_blocks

            paragraphs: dict[int, str] = {}
            tables: dict[int, tuple[tuple[str, ...], ...]] = {}
            order: list[str] = []
            for b in docx_blocks(p):
                kind, _, num = str(b.get("id") or "").partition(":")
                if not num.isdigit():
                    continue
                if kind == "p":
                    paragraphs[int(num)] = str(b.get("text") or "")
                elif kind == "t":
                    tables[int(num)] = tuple(tuple(str(c) for c in row) for row in (b.get("rows") or []))
                else:
                    continue
                order.append(f"{kind}:{int(num)}")
            return Places(paragraphs=paragraphs, tables=tables, order=tuple(order))
        if suffix in (".xlsx", ".xlsm"):
            return Places(cells=_workbook_cells(p))
        from .readers import extract_text

        text = extract_text(p)
        return Places(lines={i: ln.rstrip("\r") for i, ln in enumerate(text.split("\n"), start=1)})
    except Exception:  # noqa: BLE001 — an unreadable file: which places changed is not known
        log.info("could not read the places of %s", p, exc_info=True)
        return None


def before_write(ctx: Any, path: "str | Path") -> Any:
    """What the file at ``path`` holds, read just before a call changes it
    (:func:`place_texts`), for ``keep``'s ``before``: :data:`WHOLE_FILE` when
    there is no file yet (every place will be the call's); None, without
    reading it, when the turn has no record (nothing will link) or when it
    cannot be read (nothing links). BLOCKING."""
    if not _turn_marks(ctx):
        return None
    p = Path(str(path))
    if not p.exists():
        return WHOLE_FILE
    return place_texts(p)


#: The most (rewritten place, earlier place) pairs :func:`_pairs` weighs
#: (places with no words not counted); past it, no place the edit rewrote
#: links (a link is never worth one the user's own figure does not deserve).
MAX_PAIRS = 200_000
_WORDS_RX = re.compile(r"\w+(?:[.,]\w+)*")


@dataclass(frozen=True)
class _Unit:
    """One place of a document compared as a whole: a paragraph, a line or
    one table row (its cells), with its position in the document's order."""

    where: tuple  # ("p", n) | ("t", table, row) | ("l", n)
    cells: "tuple[str, ...]"
    pos: int

    @property
    def same(self) -> tuple:
        return (self.where[0], self.cells)


def _units(pl: Places) -> "list[_Unit]":
    out: list[_Unit] = []
    order = pl.order or tuple(
        [f"p:{n}" for n in sorted(pl.paragraphs)] + [f"t:{n}" for n in sorted(pl.tables)])
    for bid in order:
        kind, _, num = bid.partition(":")
        n = int(num)
        if kind == "p" and n in pl.paragraphs:
            out.append(_Unit(("p", n), (pl.paragraphs[n],), len(out)))
        elif kind == "t" and n in pl.tables:
            for r, row in enumerate(pl.tables[n], start=1):
                out.append(_Unit(("t", n, r), tuple(row), len(out)))
    for n in sorted(pl.lines):
        out.append(_Unit(("l", n), (pl.lines[n],), len(out)))
    return out


def _keys(text: str) -> "set[str]":
    return {f.key for f in figures(text)} if text else set()


def _copies_of(counts: "Counter[tuple]") -> "Counter[str]":
    """How many copies of each figure (by its key) the places counted in
    ``counts`` hold (``{place's same: how many such places}``)."""
    out: Counter[str] = Counter()
    for (_kind, cells), n in counts.items():
        for c in cells:
            for f in (figures(c) if c else ()):
                out[f.key] += n
    return out


def _pairs(made: "list[_Unit]", gone: "list[_Unit]",
           taken_away: "Counter[tuple]") -> "dict[tuple, _Unit] | None":
    """Each place the edit rewrote, paired with the earlier place it was:
    among the earlier places the edit took copies of away (``gone``; of a
    place the file held N times and now holds M, ``taken_away`` counts N-M,
    and at most that many of its copies are paired), the one sharing the
    largest part of their words, the nearer first; each earlier place at
    most once; a place that shares no word with any is new. None when there
    are more than :data:`MAX_PAIRS` to weigh."""

    def words(u: _Unit) -> "frozenset[str]":
        return frozenset(_WORDS_RX.findall(" ".join(u.cells).lower()))

    new_words = [(u, words(u)) for u in made]
    new_words = [(u, a) for u, a in new_words if a]
    old_words = [(v, words(v)) for v in gone]
    old_words = [(v, b) for v, b in old_words if b]
    if not new_words or not old_words:
        return {}
    if len(new_words) * len(old_words) > MAX_PAIRS:
        return None
    candidates = []
    for i, (u, a) in enumerate(new_words):
        for j, (v, b) in enumerate(old_words):
            shared = len(a & b)
            if shared:
                candidates.append((-shared / len(a | b), abs(u.pos - v.pos), i, j))
    candidates.sort()
    out: dict[tuple, _Unit] = {}
    taken: set[int] = set()
    used: Counter[tuple] = Counter()
    for _share, _apart, i, j in candidates:
        u, v = new_words[i][0], old_words[j][0]
        if u.where in out or j in taken or used[v.same] >= taken_away[v.same]:
            continue
        out[u.where] = v
        taken.add(j)
        used[v.same] += 1
    return out


def _made_by_edit(now: Places, before: Places):
    """``(where, key) -> bool``: did the edit ADD the figure ``key`` at that
    place? Each paragraph, line and table row is one place, compared by its
    words, never by its number (an edit that adds or takes away one moves
    every later number):

    * a place whose words the file held before (anywhere) is left alone:
      nothing in it links, a row the edit wrote again word for word in a
      table it rebuilt included;
    * the GATE: a figure links only when the WHOLE file holds more copies of
      its value after the edit than before, counted place by place (a
      paragraph or row the file holds twice counts twice), so a figure the
      user's document already held, carried into what the edit wrote (a
      paragraph with one word changed, a table turned into words or into a
      bigger table, one of two identical paragraphs or rows rewritten),
      never links when the edit added no copy of it;
    * a rewritten place is paired with the earlier place it was
      (:func:`_pairs`, among the copies the edit took away), and its figure
      links only when that place did not hold the same value (in a row of
      as many cells, the same column; otherwise anywhere in it); a place
      paired with none is new.

    A place of any other kind, or one that cannot be found, is not."""
    new_units, old_units = _units(now), _units(before)
    old_count = Counter(u.same for u in old_units)
    new_count = Counter(u.same for u in new_units)
    written = new_count - old_count  # copies of a place the edit wrote beyond those there
    taken_away = old_count - new_count  # copies of a place the edit took away
    # Places held in both, as many times, cancel: this is the whole file's count.
    added = _copies_of(written)
    added.subtract(_copies_of(taken_away))
    made = [u for u in new_units if u.same not in old_count]
    gone = [u for u in old_units if taken_away[u.same] > 0]
    pairs = _pairs(made, gone, taken_away)
    by_where = {u.where: u for u in made}

    def made_fn(where: "dict[str, Any]", key: str) -> bool:
        if pairs is None or added.get(key, 0) <= 0:
            return False
        col = 0
        if "paragraph" in where:
            at: tuple = ("p", int(where["paragraph"]))
        elif "table" in where and "row" in where and "col" in where:
            at = ("t", int(where["table"]), int(where["row"]))
            col = int(where["col"])
        elif "line" in where:
            at = ("l", int(where["line"]))
        else:
            return False
        u = by_where.get(at)
        if u is None or (col and not 0 < col <= len(u.cells)):
            return False
        was = pairs.get(at)
        if was is None:
            return True
        if col and was.where[0] == "t" and len(was.cells) == len(u.cells):
            held = _keys(was.cells[col - 1])
        else:
            held = set().union(*(_keys(c) for c in was.cells))
        return key not in held

    return made_fn


def _held_by_cell(before: Places):
    """``(where, key) -> bool`` for a workbook: did the call add ``key`` at
    that cell? Not when the cell held the same value before the write."""
    cells = before.cells or {}

    def made_fn(where: "dict[str, Any]", key: str) -> bool:
        return key not in cells.get((str(where.get("sheet") or ""), str(where.get("cell") or "")), ())

    return made_fn


# --------------------------------------------------------------------------- #
# the new file's figures, and which of them link
# --------------------------------------------------------------------------- #
def figures_in_file(path: "str | Path") -> list:
    """Every figure of the file at ``path``, with its place in it, read by
    the same readers as any read (``[]`` for a file they cannot place)."""
    from .readers import extract_text
    from .sources import marks_for_output, source_map_for

    layout: dict[str, Any] = {}
    try:
        text = extract_text(path, layout=layout)
    except Exception:  # noqa: BLE001 — a file that cannot be read back links nothing
        log.info("could not read %s back for its figures", path, exc_info=True)
        return []
    smap = source_map_for(path, text, text, layout)
    return marks_for_output(text, smap) if smap else []


def _same_file(a: str, b: Path) -> bool:
    if not a:
        return False
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(str(b)))
    except (TypeError, ValueError):
        return False


def _clean_place(where: Any) -> "dict[str, Any]":
    out: dict[str, Any] = {}
    if not isinstance(where, dict):
        return out
    for k in _PLACE_INTS:
        v = where.get(k)
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            out[k] = v
    for k in _PLACE_STRS:
        v = where.get(k)
        if isinstance(v, str) and v and len(v) <= 200:
            out[k] = v
    return out


#: ``keep``/``build``'s ``before`` for a call that wrote the WHOLE file
#: (``write_document``): every place in it is the call's.
WHOLE_FILE: Any = object()


def build(path: "str | Path", turn_marks: "list[dict]", keys: "set[str] | None", *,
          cells: "set[tuple[str, str]] | None" = None, before: Any = WHOLE_FILE,
          read_from: "str | Path | None" = None) -> "list[dict[str, Any]]":
    """The figures of the written file at ``path`` that link: each whose key
    the call wrote (``keys``) AND the turn has a record of (``turn_marks``,
    not counting a record of this very file), with its place in the new file
    and the record ids (at most :data:`sources.MAX_IDS_PER_LINK`). ``cells``
    (a workbook): only these ``(sheet, cell)`` the call wrote; ``keys`` None
    then means whatever those cells hold (a formula's result). ``before``
    (a change): the :class:`Places` of the file just before it, so only a
    figure the change added links (:func:`_made_by_edit`; in a workbook, a
    cell that did not hold that value: :func:`_held_by_cell`); None (they
    could not be read) links nothing. ``read_from``: the bytes to read (a
    copy of exactly the bytes kept)."""
    from .sources import _places

    if (keys is None and cells is None) or before is None:
        return []
    target = Path(str(path))
    source = Path(str(read_from)) if read_from is not None else target
    marks = [m for m in turn_marks if not _same_file(str(m.get("path") or ""), target)]
    by_key = _places(marks)
    want = set(by_key) if keys is None else {k for k in keys if k in by_key}
    if not want:
        return []
    made = None
    if before is not WHOLE_FILE:
        if not isinstance(before, Places):
            return []
        if before.cells is not None:
            made = _held_by_cell(before)
        else:
            now = place_texts(source)
            if now is None:
                return []
            made = _made_by_edit(now, before)
    out: list[dict[str, Any]] = []
    for m in figures_in_file(source):
        if m.key not in want:
            continue
        where = _clean_place(m.locator)
        if cells is not None and (str(where.get("sheet") or ""), str(where.get("cell") or "")) not in cells:
            continue
        if made is not None and not made(where, m.key):
            continue
        out.append({"shown": m.shown, "key": m.key, "where": where, "ids": list(by_key[m.key])})
        if len(out) >= MAX_FIGURES:
            break
    return out


# --------------------------------------------------------------------------- #
# the file beside
# --------------------------------------------------------------------------- #
def _read(sc: Path) -> "dict[str, Any] | None":
    """The file beside, when it is ours and readable; else None."""
    try:
        if not sc.is_file() or sc.stat().st_size > MAX_SIDECAR_BYTES:
            return None
        data = json.loads(sc.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("kind") != SIDECAR_KIND:
        return None
    if not isinstance(data.get("written"), dict):
        data["written"] = {}
    return data


def _write(sc: Path, data: "dict[str, Any]") -> None:
    tmp = sc.with_name(f".{sc.name}.tmp-{os.getpid()}-{threading.get_ident()}")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, sc)
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_UNSET: Any = object()

#: The folder of its own, in the system's temp folder, that holds the copies
#: of written files' bytes (:func:`keep`). Only this folder is ever looked
#: through: the temp folder itself can hold a million entries. Where the
#: temp folder is shared by every account, each has its own
#: (:func:`copy_folder_name`).
COPY_FOLDER = "ij-links"
#: The name of each copy's folder inside it.
COPY_PREFIX = "ij-links-"
#: A copy folder Windows would not let go of (a scanner or a reader still
#: held the copy) is removed by a later write once it is this old.
STALE_COPY_SECONDS = 60 * 60
#: How often a write looks for such folders.
COPY_SWEEP_EVERY = 10 * 60
_sweep_lock = threading.Lock()
_last_sweep = [0.0]


def _account() -> "int | None":
    """This account's number where the temp folder is shared by every
    account on the machine (Linux, macOS: ``/tmp``); None on Windows, whose
    temp folder is the account's own."""
    getuid = getattr(os, "getuid", None)
    return getuid() if getuid is not None else None


def copy_folder_name() -> str:
    """The name of :data:`COPY_FOLDER` for this account: ``ij-links`` on
    Windows, ``ij-links-u<number>`` where the temp folder is shared, so a
    second account never finds the folder another one made."""
    uid = _account()
    return COPY_FOLDER if uid is None else f"{COPY_FOLDER}-u{uid}"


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


def _safe_remove_dir(target: Path, root_res: Path, *, _depth: int = 0) -> bool:
    """Remove *target* only when it is a real directory strictly inside
    *root_res*, never descending into symlinks or Windows NTFS junctions (C19-B6)."""
    import stat

    if _depth > 64 or _is_link_or_junction(target):
        return False
    try:
        res = target.resolve()
        res.relative_to(root_res)
    except (OSError, ValueError):
        return False
    if res == root_res:
        return False
    try:
        with os.scandir(target) as it:
            entries = list(it)
    except OSError:
        return False
    ok = True
    for entry in entries:
        ep = Path(entry.path)
        if _is_link_or_junction(ep):
            ok = False
            continue
        try:
            st = entry.stat(follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                if not _safe_remove_dir(ep, root_res, _depth=_depth + 1):
                    ok = False
            else:
                ep.unlink()
        except OSError:
            ok = False
    if not ok:
        return False
    try:
        target.rmdir()
        return True
    except OSError:
        return False


def _copy_root() -> str:
    """:func:`copy_folder_name` in the system's temp folder, made when
    missing. Where the temp folder is shared, the folder is made for this
    account only (0700), and one that is not this account's own (another
    account made it, or it is a link) is refused: the copy of a written file
    (it may be a client's document) is never put where another account could
    reach it. Raises when refused (``keep`` then keeps no links)."""
    import stat

    root = os.path.join(tempfile.gettempdir(), copy_folder_name())
    uid = _account()
    os.makedirs(root, mode=0o700, exist_ok=True)
    if _is_link_or_junction(Path(root)):
        raise PermissionError(f"{root} is a link or junction, not a safe copy folder")
    if uid is not None:
        st = os.lstat(root)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
            raise PermissionError(f"{root} is not this account's own folder")
        if st.st_mode & 0o077:
            os.chmod(root, 0o700)
    return root


def _remove_copy(folder: str) -> None:
    """Remove the copy of a written file (it may be a client's document).
    When Windows will not let go of it, say so in the log: a later write
    removes it (:func:`_sweep_copies`). Never raises."""
    import shutil

    try:
        shutil.rmtree(folder)
    except OSError as exc:
        log.warning("could not remove the copy of a written file in %s (%s); a later write removes it",
                    folder, type(exc).__name__)


def _sweep_copies(*, now: "float | None" = None) -> int:
    """Remove the copy folders (``ij-links-*`` in :func:`_copy_root`, and
    only those; the temp folder itself is never looked through) older than
    :data:`STALE_COPY_SECONDS`: one a write could not remove when it was
    done. At most once every :data:`COPY_SWEEP_EVERY` seconds. Returns how
    many were removed. Never raises."""
    import stat
    import time

    clock = time.time() if now is None else now
    with _sweep_lock:
        if clock - _last_sweep[0] < COPY_SWEEP_EVERY:
            return 0
        _last_sweep[0] = clock
    removed = 0
    try:
        copy_root = Path(_copy_root())
        if _is_link_or_junction(copy_root):
            return 0
        root_res = copy_root.resolve()
        with os.scandir(copy_root) as entries:
            for e in entries:
                try:
                    ep = Path(e.path)
                    if not e.name.startswith(COPY_PREFIX) or _is_link_or_junction(ep):
                        continue
                    st = e.stat(follow_symlinks=False)
                    if not stat.S_ISDIR(st.st_mode):
                        continue
                    if clock - st.st_mtime < STALE_COPY_SECONDS:
                        continue
                    if _safe_remove_dir(ep, root_res):
                        removed += 1
                except OSError:
                    continue  # still held: the next sweep tries again
    except OSError:
        log.info("could not look for old copies of written files", exc_info=True)
    return removed


def keep(ctx: Any, path: "str | Path", keys: "set[str] | None" = None, *, writer: str,
         cells: "set[tuple[str, str]] | None" = None, written: Any = _UNSET,
         skip: "Iterable[str]" = (), before: Any = WHOLE_FILE) -> "dict[str, Any] | None":
    """After ``writer`` wrote ``path``: the links of the figures it wrote,
    kept in the file beside it, for these bytes. ``keys`` are the figures it
    wrote, or ``written`` what it wrote (its keys are worked out HERE, on the
    worker thread, leaving out ``skip``). ``cells`` and ``before`` as
    :func:`build`. None when nothing links (no turn record, no figure it
    wrote that the turn has a record of, the file changed while it was
    read), in which case the file beside is left as it is (its entries are
    for other bytes and show nothing for these). Never raises: a link is
    never worth a failed write. Returns ``{"path": <the file beside,
    absolute>, "figures": n}``. BLOCKING."""
    from .sources import HASH_MAX_BYTES, SourceTurn, _places, file_hash

    try:
        turn = getattr(ctx, "source_turn", None)
        if not isinstance(turn, SourceTurn):
            return None
        marks, _reads = turn.snapshot()
        if not marks:
            return None
        if written is not _UNSET:
            keys = written_keys(written, skip=skip)
        if (keys is not None and not keys) or (keys is None and not cells) or before is None:
            return None
        target = Path(str(path)).resolve()
        recorded = set(_places([m for m in marks if not _same_file(str(m.get("path") or ""), target)]))
        if not recorded or (keys is not None and not keys & recorded):
            return None  # nothing it wrote has a record: the file is not read again
        if target.stat().st_size > HASH_MAX_BYTES:
            return None
        # ONE read of the bytes: the figures are read from a copy of exactly
        # these bytes and kept under their hash, so a write of the same file
        # meanwhile can never put one call's links under the other's bytes.
        raw = target.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        _sweep_copies()
        tmp = tempfile.mkdtemp(prefix=COPY_PREFIX, dir=_copy_root())
        try:
            copy = Path(tmp) / target.name
            copy.write_bytes(raw)
            del raw
            found = build(target, marks, keys, cells=cells, before=before, read_from=copy)
        finally:
            _remove_copy(tmp)
        if not found:
            return None
        sc = sidecar_path(target)
        with _LOCK:
            if file_hash(target) != sha:
                # Written again while its figures were read: these links are
                # for bytes the file no longer holds (that write keeps its own).
                log.info("kept no links for %s: it changed while it was read", target)
                return None
            data = _read(sc) if sc.exists() else None
            if sc.exists() and data is None:
                # A file of that name that is not ours: never written over.
                log.info("left %s as it is: it is not Iron Jarvis's", sc)
                return None
            data = data or {"kind": SIDECAR_KIND, "version": SIDECAR_VERSION, "written": {}}
            data["file"] = target.name
            versions = dict(data.get("written") or {})
            versions.pop(sha, None)
            versions[sha] = {"made_by": str(writer), "at": _now(), "figures": found}
            if len(versions) > MAX_VERSIONS:
                # Newest kept (insertion order is the order they were written).
                versions = dict(list(versions.items())[-MAX_VERSIONS:])
            data["written"] = versions
            _write(sc, data)
        _home(ctx, turn, found)
        return {"path": str(sc), "figures": len(found)}
    except Exception:  # noqa: BLE001
        log.warning("could not keep the figure links of %s", path, exc_info=True)
        return None


def _home(ctx: Any, turn: Any, found: "list[dict[str, Any]]") -> None:
    """The rows a file beside names last as long as the call's chat: a row
    an agent run wrote has no chat (``AgentRuntime._source_turn_for``), so
    it is given the run's (``ctx.thread_id``); a run with no chat leaves
    them to go after ``source_store.ORPHAN_DAYS``, and its links with them."""
    from .source_store import home_marks

    chat = str(turn.chat() or "") or str(getattr(ctx, "thread_id", "") or "")
    if not chat:
        return
    ids = [str(i) for f in found for i in (f.get("ids") or [])]
    home_marks(getattr(ctx, "engine", None) or turn.engine, ids, chat)


def kept_words(kept: "dict[str, Any] | None") -> str:
    """The line a writer adds to its answer: how many figures link and the
    file beside's ABSOLUTE path (a tool that writes a file says where)."""
    if not kept:
        return ""
    n = int(kept.get("figures") or 0)
    words = "figure links to where they were read" if n != 1 else "figure link to where it was read"
    return f"\n{n} {words}, kept beside it in {kept.get('path')}"


def after_undo(path: "str | Path") -> None:
    """An Undo put ``path`` back (or took it away): the file beside keeps
    only the entry for the bytes there now, and goes when none is left or the
    file is gone. Only a file beside that is Iron Jarvis's. Never raises."""
    from .sources import file_hash

    try:
        target = Path(str(path))
        sc = sidecar_path(target)
        with _LOCK:
            data = _read(sc)
            if data is None:
                return
            sha = file_hash(target) if target.is_file() else ""
            entry = (data.get("written") or {}).get(sha) if sha else None
            if not entry:
                sc.unlink(missing_ok=True)
                return
            data["written"] = {sha: entry}
            _write(sc, data)
    except Exception:  # noqa: BLE001
        log.warning("could not tidy the figure links beside %s", path, exc_info=True)


def after_undo_of(undo: Any, ctx: Any) -> None:
    """:func:`after_undo` for the file a writer's Undo record names (its
    workspace-relative path, resolved as the Undo resolved it)."""
    try:
        from ..tools.base import safe_path
        from ..tools.undo import read_envelope

        rel = read_envelope(undo).get("path") if isinstance(undo, dict) else None
        if not rel:
            return
        after_undo(safe_path(ctx.workspace, str(rel)))
    except Exception:  # noqa: BLE001
        log.info("no figure links to tidy after an undo", exc_info=True)


# --------------------------------------------------------------------------- #
# what the page is given
# --------------------------------------------------------------------------- #
def _marks_by_id(engine: Any, ids: "list[str]") -> "dict[str, dict[str, Any]]":
    from .source_store import get_marks

    out: dict[str, dict[str, Any]] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        for m in get_marks(engine, chunk, cap=len(chunk)):
            out[str(m["id"])] = m
    return out


def links_for(engine: Any, path: "str | Path", *, sha: str = "") -> "list[dict[str, Any]]":
    """The links the page draws for the file at ``path`` as it is NOW:
    ``[{shown, key, where, ids}]``. Only the entry for the file's bytes now
    (``sha``, when the caller already hashed it); each id a record that
    still exists whose value is the figure's; the figure's own words key to
    that value. ``[]`` when there is nothing (no file beside, another
    version, a record gone with its chat). Never raises."""
    from .sources import MAX_IDS_PER_LINK, file_hash, mark_key

    try:
        target = Path(str(path))
        data = _read(sidecar_path(target))
        if data is None:
            return []
        now = sha or file_hash(target)
        entry = (data.get("written") or {}).get(now) if now else None
        if not isinstance(entry, dict):
            return []
        raw = [f for f in (entry.get("figures") or []) if isinstance(f, dict)][:MAX_FIGURES]
        ids = list(dict.fromkeys(
            str(i) for f in raw for i in (f.get("ids") or []) if isinstance(i, str) and _ID_RX.match(i)
        ))
        if not ids:
            return []
        found = _marks_by_id(engine, ids)
        out: list[dict[str, Any]] = []
        for f in raw:
            shown = str(f.get("shown") or "")
            key = str(f.get("key") or "")
            if not shown or not key or mark_key(shown) != key:
                continue
            good = [i for i in (f.get("ids") or [])
                    if isinstance(i, str) and i in found and str(found[i].get("key") or "") == key]
            if not good:
                continue
            out.append({"shown": shown, "key": key, "where": _clean_place(f.get("where")),
                        "ids": good[:MAX_IDS_PER_LINK]})
        return out
    except Exception:  # noqa: BLE001 — a preview never fails for its links
        log.warning("could not read the figure links beside %s", path, exc_info=True)
        return []


def link_lines(text: str, found: "list[dict[str, Any]]", *, first_line: int = 1) -> str:
    """``text`` (markdown or plain lines, its first line being line
    ``first_line`` of the file) with each linked figure on its own line
    written as ``[48,210](#source/<ids>)``, by the reply linker's own rules:
    never in code, a link, an address or a path. Only figures recorded at a
    line; any other figure is left as it is."""
    from .sources import _line_kinds, _link_line

    by_line: dict[int, dict[str, list[str]]] = {}
    for f in found:
        line = (f.get("where") or {}).get("line")
        if isinstance(line, int) and f.get("key") and f.get("ids"):
            by_line.setdefault(line, {})[str(f["key"])] = list(f["ids"])
    if not by_line or not text:
        return text
    lines = text.split("\n")
    kinds = _line_kinds(lines)
    for i, kind in enumerate(kinds):
        want = by_line.get(first_line + i)
        if want and kind == "prose":
            lines[i] = _link_line(lines[i], want, None, False)
    return "\n".join(lines)


__all__ = [
    "MAX_FIGURES", "MAX_SIDECAR_BYTES", "MAX_VERSIONS", "SIDECAR_KIND", "SIDECAR_SUFFIX", "WHOLE_FILE", "WRITERS",
    "Places", "after_undo", "after_undo_of", "before_write", "build", "clean", "figures_in_file", "keep",
    "kept_words",
    "link_lines", "linkable_keys", "links_for", "place_texts", "sidecar_path", "written_keys",
]
