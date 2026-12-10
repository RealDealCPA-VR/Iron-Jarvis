"""Figures in a reply link to the place they were read (v1.549.0, idea 30-a).

THE RULE: a link comes only from Iron Jarvis's own record of what it read,
written by code at the moment of the read, never from what a model wrote.

* WHEN A FILE IS READ (``read_document``, ``extract_pdf``, ``excel_read``,
  ``excel_query``, and a file attached to a chat message), the reader says
  how its answer is laid out: a ``source_map`` in ``ToolResult.data`` (which
  stretch of the answer is the file's own text, where each page, paragraph,
  table row or sheet row starts). After the call's ledger row is written,
  the registry turns the answer and its map into MARKS (:func:`record_marks`):
  every figure in the file's text, by code (``core/numbers.figures``), with
  its place (``{page, line}``, ``{paragraph}``, ``{table, row, col}``,
  ``{line}``, ``{row, col}`` for a CSV record, ``{sheet, cell}``) and the line it
  sat on (secret-masked). They are kept in ``sourcemark``
  (``documents/source_store``). At most :data:`MAX_MARKS_PER_READ` a read.
  Marks are written only for a chat turn (its tool context carries the
  turn's :class:`SourceTurn`); an agent run writes none yet (idea 30-c).
* WHEN THE REPLY SETTLES, both chat lanes call :func:`link_reply` on the
  model's own words (never on Iron Jarvis's notes under them): a figure
  whose key matches a mark of THIS turn becomes ``[48,210](#source/<id>)``
  (several places with the same value: one link, several ids, a chooser);
  any other figure becomes ``[73,519](#source/none)``, which the page draws
  with a faint dotted line and whose press says there is no record. Only
  when the turn read at least one file: a plain chat is left alone. A
  ``#source/`` link the MODEL wrote is turned back into plain text first
  (by the address the page would resolve, in any of Markdown's forms), so a
  model can never mint one; the history sent back to the model carries no
  figure link, so it never sees a record's id; and the page opens a record
  only for a figure whose value is the record's. Code, links, addresses,
  file names and paths, and HTML are never touched. The linked text is what
  the done frame carries, so the saved chat keeps its links.

What a classifier (or this module) may never do: change what is read. Marks
are computed from text that was already extracted for the model; nothing
here reads a file a second time except to hash it.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import threading
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..core.numbers import figures, number_key

log = logging.getLogger(__name__)

#: A figure's link: ``#source/<id>[,<id>…]``. Twinned in
#: ``dashboard/lib/sourceLink.ts`` (pinned equal by the tests).
SOURCE_LINK_PREFIX = "#source/"
#: The link of a figure the turn has no record for.
NO_RECORD = "none"
#: What pressing such a figure says (twinned in ``lib/sourceLink.ts``).
NO_RECORD_WORDS = "No record of where this came from: Jarvis worked it out or wrote it itself."

MAX_MARKS_PER_READ = 3000
#: A turn that reads many files keeps at most this many marks in memory.
MAX_MARKS_PER_TURN = 20_000
CONTEXT_CHARS = 200
#: The most places one link offers (a chooser).
MAX_IDS_PER_LINK = 6
#: A file larger than this is not hashed (the mark keeps no fingerprint).
HASH_MAX_BYTES = 64 * 1024 * 1024
#: How far into a reader's text the layout is kept (the model is shown at
#: most 16,000 characters of it).
LAYOUT_LIMIT = 65_536

#: A page label: ``[page 7]`` on a line of its own (the OCR transcript and the
#: attachment reader both write it).
PAGE_LABEL_RX = re.compile(r"^\[page (\d+)\][ \t]*$", re.MULTILINE)

#: Files read as plain lines. A CSV or TSV also gets a column.
TEXT_KINDS = frozenset({".txt", ".md", ".markdown", ".log", ".json", ".yaml", ".yml", ".xml", ".rtf"})
TABLE_TEXT = frozenset({".csv", ".tsv"})
SHEET_SUFFIXES = frozenset({".xlsx", ".xlsm"})


@dataclass(frozen=True)
class Mark:
    """One figure read from a file: where (``locator``), as written
    (``shown``), as compared (``key``), and the line it sat on (``context``,
    at most 200 characters, secret-masked)."""

    locator: dict
    shown: str
    key: str
    context: str
    #: v1.710.0 (30-b): an id chosen before the write, so the marks of one
    #: call can point at each other (a calculation at its inputs); "" = new.
    mark_id: str = ""
    #: v1.710.0 (30-b): this mark's own kind when it differs from the
    #: read's (a calculation's ``calc`` beside the cells it was made from).
    kind: str = ""


# --------------------------------------------------------------------------- #
# finding the figures
# --------------------------------------------------------------------------- #
def _mask(text: str) -> str:
    from ..detections.redact import mask

    return mask(text) if text else text


def _clip(line: str, start: int, end: int, cap: int = CONTEXT_CHARS) -> str:
    """The line around ``line[start:end]``, at most ``cap`` characters."""
    text = line.replace("\t", "  ") if "\t" in line else line
    if len(text.strip()) <= cap:
        return text.strip()
    room = cap - 2  # the two ellipses
    a = max(0, start - (room - (end - start)) // 2)
    b = min(len(text), a + room)
    a = max(0, b - room)
    return ("…" if a > 0 else "") + text[a:b].strip() + ("…" if b < len(text) else "")


def _col_letter(col: int) -> str:
    out = ""
    while col > 0:
        col, rem = divmod(col - 1, 26)
        out = chr(65 + rem) + out
    return out


#: How a stretch of text is placed: ``lines`` (a line number), ``lines_cols``
#: (line and column, a CSV), ``cols`` (a Word table row: its column),
#: ``cells`` (a sheet row: the cell), ``plain`` (the stretch's own place).
_MODES = frozenset({"lines", "lines_cols", "cols", "cells", "plain"})


def _marks(segments: Iterable[tuple], *, limit: int = MAX_MARKS_PER_READ,
           visible: "Any | None" = None) -> "list[Mark]":
    """Marks for ``segments``: ``(base locator, absolute start, text, mode,
    context override)``. ``visible(start, end)`` (optional) says whether a
    line at those absolute offsets was shown."""
    out: list[Mark] = []
    for seg in segments:
        base, at, text, mode = seg[0], seg[1], seg[2], seg[3]
        over = seg[4] if len(seg) > 4 else ""
        if mode not in _MODES or not text:
            continue
        pos = at
        tabs_before = 0
        for n, line in enumerate(text.split("\n"), start=1):
            line_at = pos
            pos += len(line) + 1
            if not line.strip():
                tabs_before += line.count("\t")
                continue
            if visible is not None and at >= 0 and not visible(line_at, line_at + len(line)):
                tabs_before += line.count("\t")
                continue
            masked = _mask(line)
            for fig in figures(masked):
                loc = dict(base)
                if mode in ("lines", "lines_cols"):
                    loc["line"] = n
                if mode == "lines_cols":
                    loc["col"] = masked.count("\t", 0, fig.start) + 1
                elif mode == "cols":
                    # A Word table row or a CSV record: a cell that holds a
                    # line break carries its tabs into the next line.
                    loc["col"] = tabs_before + masked.count("\t", 0, fig.start) + 1
                elif mode == "cells":
                    col = tabs_before + masked.count("\t", 0, fig.start) + 1
                    row = loc.pop("row", 0)
                    loc["cell"] = f"{_col_letter(col)}{row}"
                context = _mask(over) if over else _clip(masked, fig.start, fig.end)
                out.append(Mark(loc, fig.raw, fig.key, context[: CONTEXT_CHARS + 2]))
                if len(out) >= limit:
                    return out
            tabs_before += line.count("\t")
    return out


def marks_from_pages(pages: "Iterable[tuple[dict, str]]", kind: str, *,
                     limit: int = MAX_MARKS_PER_READ) -> "list[Mark]":
    """Every figure in already-extracted text, by code. ``pages`` is
    ``(place, text)`` per stretch: ``({"page": 7}, page_text)`` for a PDF,
    ``({}, whole)`` for a text file or CSV, ``({"paragraph": 4}, text)`` or
    ``({"table": 1, "row": 3}, row_text)`` for Word, ``({"sheet": "Summary",
    "row": 7}, row_text)`` for a sheet row (tabs between the cells)."""
    mode = {"pdf": "lines", "text": "lines", "pptx": "lines", "csv": "lines_cols",
            "sheet": "cells"}.get(kind)
    segs = []
    for base, text in pages:
        m = mode
        if kind == "docx":
            m = "cols" if "table" in base else "plain"
        segs.append((dict(base), -1, str(text or ""), m or "plain"))
    return _marks(segs, limit=limit)


# --------------------------------------------------------------------------- #
# the map a reader returns, and the marks it gives
# --------------------------------------------------------------------------- #
def _shift(rows: list, start: int, end: int, *, spans: int = 1) -> list:
    """Layout rows (their first ``spans`` items are offsets into the reader's
    text) moved to the answer's offsets and cut to what was shown."""
    out = []
    for row in rows:
        moved = [int(v) + start for v in row[:spans]] + list(row[spans:])
        if moved[0] >= end:
            break
        out.append(moved)
    return out


def source_map_for(path: "str | Path", raw: str, text: str, layout: "dict | None", *,
                   note: str = "", start: int = 0, shown: "int | None" = None) -> "dict | None":
    """The ``source_map`` of a read: ``raw`` is what the reader returned,
    ``text`` what the model was given after OCR (``start`` characters into
    the answer, ``shown`` of them). None when the place of a figure could
    not be told (an image, a transcript merged into the native pages, a
    text the safety scan changed)."""
    layout = layout or {}
    p = Path(str(path))
    suffix = p.suffix.lower()
    end = start + (len(text) if shown is None else max(0, int(shown)))
    base: dict[str, Any] = {"path": str(p), "start": int(start), "end": int(end)}
    changed = text != raw
    kind = layout.get("kind") or ""
    if kind == "pdf" or (suffix == ".pdf" and not kind):
        if not changed and layout.get("pages"):
            pages = [[int(n), int(off) + start] for n, off in layout["pages"] if int(off) + start < end]
            return {**base, "kind": "pdf", "pages": pages} if pages else None
        if PAGE_LABEL_RX.search(text or "") and "merged into" not in (note or ""):
            return {**base, "kind": "pdf", "labels": True}
        return None
    if changed:
        return None
    if kind == "docx" and layout.get("blocks"):
        blocks = _shift(layout["blocks"], start, end, spans=2)
        return {**base, "kind": "docx", "blocks": blocks} if blocks else None
    if kind == "sheet" and layout.get("rows"):
        rows = _shift(layout["rows"], start, end, spans=2)
        return {**base, "kind": "sheet", "rows": rows} if rows else None
    if kind == "csv" and layout.get("rows"):
        # One stretch per CSV record (a quoted cell may hold a line break, so
        # a record is not a line): the place is its row and column, the row
        # the preview shows.
        rows = _shift(layout["rows"], start, end, spans=2)
        return {**base, "kind": "csv", "rows": rows} if rows else None
    if suffix in TABLE_TEXT:
        return {**base, "kind": "csv"}
    if suffix == ".pptx":
        return {**base, "kind": "pptx"}
    if suffix in TEXT_KINDS:
        return {**base, "kind": "text"}
    return None


def cell_entry(sheet: str, row: int, col: int, value: Any, *, header: str = "",
               label: str = "") -> "list | None":
    """One sheet cell for a ``cells`` map: ``[sheet, cell, text, context]``,
    or None when it holds no figure."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        text = repr(value) if isinstance(value, float) else str(value)
    elif isinstance(value, str):
        text = value
    else:
        return None
    if not figures(text):
        return None
    coord = f"{_col_letter(int(col))}{int(row)}"
    lead = " · ".join(s for s in (str(label or "").strip(), str(header or "").strip()) if s)
    context = f"{sheet}!{coord}" + (f" · {lead}" if lead else "") + f": {text}"
    return [str(sheet), coord, text, context[:CONTEXT_CHARS]]


def cells_map(path: "str | Path", entries: "Iterable[list | None]") -> "dict | None":
    cells = [e for e in entries if e][:MAX_MARKS_PER_READ]
    if not cells:
        return None
    return {"path": str(path), "kind": "cells", "cells": cells}


def grid_entries(sheet: str, rows: "list[list[Any]]", *, first_row: int = 1,
                 first_col: int = 1) -> "list[list]":
    """Cells of a block read from a sheet (``excel_read``), with the column's
    heading (row 1, when it was read) and the row's first words as context."""
    out: list[list] = []
    headers = rows[0] if rows and first_row == 1 else []
    for i, row in enumerate(rows):
        label = next((v for v in row if isinstance(v, str) and v.strip() and not figures(v)), "")
        for j, value in enumerate(row):
            header = headers[j] if i > 0 and j < len(headers) and isinstance(headers[j], str) else ""
            entry = cell_entry(sheet, first_row + i, first_col + j, value,
                               header=header, label=label if label is not value else "")
            if entry:
                out.append(entry)
                if len(out) >= MAX_MARKS_PER_READ:
                    return out
    return out


def _segments(output: str, smap: dict) -> list:
    start = max(0, int(smap.get("start") or 0))
    end = min(len(output), int(smap.get("end") if smap.get("end") is not None else len(output)))
    kind = smap.get("kind")
    segs: list = []
    if kind == "pdf":
        if smap.get("labels"):
            body = output[start:end]
            labels = list(PAGE_LABEL_RX.finditer(body))
            for i, m in enumerate(labels):
                stop = labels[i + 1].start() if i + 1 < len(labels) else len(body)
                segs.append(({"page": int(m.group(1))}, start + m.end() + 1,
                             body[m.end() + 1: stop], "lines"))
        else:
            pages = smap.get("pages") or []
            for i, (n, off) in enumerate(pages):
                s = max(int(off), start)
                e = min(int(pages[i + 1][1]) - 1 if i + 1 < len(pages) else end, end)
                if s < e:
                    segs.append(({"page": int(n)}, s, output[s:e], "lines"))
    elif kind in ("text", "pptx"):
        segs.append(({}, start, output[start:end], "lines"))
    elif kind == "csv" and smap.get("rows"):
        for r in smap.get("rows") or []:
            s, e = int(r[0]), min(int(r[1]), end)
            if s < e:
                segs.append(({"row": int(r[2])}, s, output[s:e], "cols"))
    elif kind == "csv":
        segs.append(({}, start, output[start:end], "lines_cols"))
    elif kind == "docx":
        for blk in smap.get("blocks") or []:
            s, e = int(blk[0]), min(int(blk[1]), end)
            if s >= e:
                continue
            if blk[2] == "t":
                segs.append(({"table": int(blk[3]), "row": int(blk[4])}, s, output[s:e], "cols"))
            else:
                segs.append(({"paragraph": int(blk[3])}, s, output[s:e], "plain"))
    elif kind == "sheet":
        for r in smap.get("rows") or []:
            s, e = int(r[0]), min(int(r[1]), end)
            if s < e:
                segs.append(({"sheet": str(r[2]), "row": int(r[3])}, s, output[s:e], "cells"))
    elif kind == "cells":
        for c in smap.get("cells") or []:
            segs.append(({"sheet": str(c[0]), "cell": str(c[1])}, -1, str(c[2]), "plain",
                         str(c[3]) if len(c) > 3 else ""))
    return segs


def marks_for_output(output: str, smap: "dict | None", *,
                     spans: "list[tuple[int, int]] | None" = None) -> "list[Mark]":
    """The marks of one read's answer and its map. ``spans`` (optional): only
    lines inside these stretches of ``output`` were shown (an attachment's
    retrieved excerpts)."""
    if not isinstance(smap, dict) or not output:
        return []
    visible = None
    if spans is not None:
        cuts = [(int(a), int(b)) for a, b in spans]

        def visible(a: int, b: int) -> bool:
            return any(a < e and b > s for s, e in cuts)

    try:
        return _marks(_segments(output, smap), visible=visible)
    except Exception:  # noqa: BLE001 — a mark is never worth a failed read
        log.warning("could not read the figures of a read", exc_info=True)
        return []


def _store_kind(smap: dict) -> str:
    kind = str(smap.get("kind") or "")
    return "sheet" if kind == "cells" else kind


def file_hash(path: "str | Path") -> str:
    """The file's sha256, or "" when it is missing, unreadable or too big."""
    try:
        p = Path(str(path))
        if p.stat().st_size > HASH_MAX_BYTES:
            return ""
        h = hashlib.sha256()
        with p.open("rb") as fh:
            for block in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return ""


# --------------------------------------------------------------------------- #
# one chat turn's record
# --------------------------------------------------------------------------- #
#: The turns running now, by turn id, so a new chat's first turn that the
#: page links to its chat while it runs writes its later rows under that chat.
_LIVE: "weakref.WeakValueDictionary[str, SourceTurn]" = weakref.WeakValueDictionary()
_LIVE_LOCK = threading.Lock()
#: Chats the page named for a turn that has not started yet (a new chat is
#: saved before its first turn is sent, so the link can land first): turn id
#: -> chat id, taken by the turn's record when it is made. Bounded, oldest
#: dropped first (the turn log keeps its own waiting links the same way).
_WAITING: "dict[str, str]" = {}
MAX_WAITING_LINKS = 200


@dataclass
class SourceTurn:
    """What one chat turn read: its marks (``id``, ``key``, ``path``,
    ``kind``, ``locator``) and how many files it read. Both chat lanes make
    one per turn and hand it to the tool context and the attachment step;
    the registry adds to it from its worker threads."""

    thread_id: str = ""
    turn_id: str = ""
    engine: Any = None
    marks: list = field(default_factory=list)
    reads: int = 0
    #: The page named the turn's chat while it ran (``link_live_turn``).
    linked_late: bool = False
    _lock: Any = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        self.thread_id = str(self.thread_id or "")
        self.turn_id = str(self.turn_id or "")
        if self.turn_id:
            with _LIVE_LOCK:
                _LIVE[self.turn_id] = self
                # A chat the page named before this turn started.
                waiting = _WAITING.pop(self.turn_id, "")
                if waiting and not self.thread_id:
                    self.thread_id = waiting

    def took(self, rows: "list[dict]", *, read: bool = True) -> None:
        """Add a call's marks. ``read`` False (v1.710.0, 30-b): the call read
        no file (``calculate``, a change made in Excel), so a figure the
        reply cannot place is still not called one with no record."""
        with self._lock:
            if read:
                self.reads += 1
            room = MAX_MARKS_PER_TURN - len(self.marks)
            if room > 0:
                self.marks.extend(rows[:room])

    def chat(self) -> str:
        with self._lock:
            return self.thread_id

    def snapshot(self) -> "tuple[list[dict], int]":
        with self._lock:
            return list(self.marks), self.reads


def link_live_turn(turn_id: str, thread_id: str) -> bool:
    """The page named a turn's chat: its rows from now on are that chat's
    (the rows already written are homed by ``source_store.home_turn``, and
    again when the reply settles). A turn whose record is not made yet (the
    link landed before the turn started) takes the chat when it is made.
    True when a running turn took it now."""
    turn_id, thread_id = str(turn_id or ""), str(thread_id or "")
    if not turn_id or not thread_id:
        return False
    with _LIVE_LOCK:
        turn = _LIVE.get(turn_id)
        if turn is None:
            # Under the same lock as the record's own registering, so a turn
            # made at this moment either is found above or finds this.
            _WAITING.pop(turn_id, None)
            while len(_WAITING) >= MAX_WAITING_LINKS:
                _WAITING.pop(next(iter(_WAITING)))
            _WAITING[turn_id] = thread_id
            return False
    with turn._lock:
        if not turn.thread_id:
            turn.thread_id = str(thread_id)
            turn.linked_late = True
    return True


def _write(engine: Any, turn: SourceTurn, marks: "list[Mark]", smap: dict, invocation_id: str) -> int:
    from .source_store import write_marks

    path = str(smap.get("path") or "")
    kind = _store_kind(smap)
    hashed = True
    if kind == "sheet":
        # v1.710.0 (30-b): a sheet read through ``live:`` is a reading copy
        # of a workbook OPEN in Excel (swept after ten minutes): its cells
        # are recorded as that workbook's, so a figure jumps to the cell in
        # Excel, never to a copy that is gone.
        book, source = live_workbook(path)
        if book:
            marks = [_in_workbook(m, book) for m in marks]
            path, kind, hashed = source, EXCEL, False
    rows = write_marks(
        engine, marks, path=path, kind=kind,
        thread_id=turn.chat(), turn_id=turn.turn_id, invocation_id=invocation_id,
        file_sha256=file_hash(path) if marks and hashed and path else "",
    ) if marks else []
    turn.took(rows, read=smap.get("read") is not False)
    return len(rows)


def record_marks(ctx: Any, output: str, smap: "dict | None", invocation_id: str = "") -> int:
    """After a read's ledger row (``tools/registry._record``, on its worker
    thread): its marks, written and added to the turn. Only for a chat turn
    (``ctx.source_turn``); never from a model's argument (``smap`` is the
    reader's own, its ``path`` the file the reader opened).

    v1.710.0 (30-b): a call that worked figures out (``calculate``,
    ``excel_trace``, an ``excel_query`` total) gives a ``calc`` map
    (:func:`calc_map`), and a look at or a change in a workbook open in
    Excel an ``excel`` map (:func:`excel_map`)."""
    turn = getattr(ctx, "source_turn", None)
    if not isinstance(turn, SourceTurn) or not isinstance(smap, dict):
        return 0
    kind = smap.get("kind")
    if kind == CALC:
        return _write_calc(ctx.engine, turn, smap, invocation_id)
    if kind == EXCEL:
        return _write_excel(ctx.engine, turn, smap, invocation_id)
    if not smap.get("path"):
        return 0
    marks = marks_for_output(output or "", smap)
    return _write(ctx.engine, turn, marks, smap, invocation_id)


# --------------------------------------------------------------------------- #
# worked-out figures, and cells of a workbook open in Excel (v1.710.0, 30-b)
# --------------------------------------------------------------------------- #
#: A figure Iron Jarvis worked out: its locator holds the calculation and,
#: for each input, the marks it was matched to.
CALC = "calc"
#: A cell of a workbook open in Excel: ``{workbook, sheet, cell}``.
EXCEL = "excel"
#: The address the chat draws as a press that shows a cell in Excel (twin of
#: ``documents/excel_live.CELL_LINK_PREFIX``, pinned equal by the tests).
EXCEL_LINK_PREFIX = "#excel/"
#: Calculations recorded from one call, inputs kept for one calculation (the
#: rest are counted), and how much of an expression is kept.
MAX_CALCS = 60
MAX_CALC_INPUTS = 40
EXPRESSION_CHARS = 400
#: Copies of open workbooks this process made, and the workbook each is of
#: (``documents/excel_live.snapshot`` tells them; bounded, oldest first).
_COPIES: "dict[str, tuple[str, str]]" = {}
_COPIES_LOCK = threading.Lock()
MAX_COPIES = 200

#: A text in quotes inside an expression (never a figure).
_EXPR_STRING_RX = re.compile(r'"(?:[^"]|"")*"')
#: A number written in an expression: not part of a cell, a name or a
#: function (``A1``, ``rate2``, ``LOG10(``), with a percent sign after it.
_EXPR_NUMBER_RX = re.compile(r"(?<![\w.$:!'])(\d+(?:\.\d+)?|\.\d+)(?![\w.(:$!])([ \t]*%)?")
#: A name in an expression (an earlier result's label), never a function.
_EXPR_NAME_RX = re.compile(r"(?<![\w.$:!'\"])([A-Za-z_][A-Za-z0-9_]*)(?![\w(!:])")


def remember_copy(path: "str | Path", workbook: str, source: str = "") -> None:
    """``documents/excel_live.snapshot``: ``path`` is a reading copy of the
    open workbook ``workbook`` (whose file is ``source``)."""
    key = str(path or "")
    if not key or not workbook:
        return
    with _COPIES_LOCK:
        _COPIES.pop(key, None)
        while len(_COPIES) >= MAX_COPIES:
            _COPIES.pop(next(iter(_COPIES)))
        _COPIES[key] = (str(workbook), str(source or ""))


def live_workbook(path: "str | Path") -> "tuple[str, str]":
    """``(workbook name, its file)`` when ``path`` is a reading copy of a
    workbook open in Excel, else ``("", "")``. A copy this process did not
    note is named as its file (the copy is named after the workbook)."""
    key = str(path or "")
    if not key:
        return "", ""
    with _COPIES_LOCK:
        known = _COPIES.get(key)
    if known:
        return known
    try:
        from .excel_live import is_live_copy

        if is_live_copy(key):
            return Path(key).name, ""
    except Exception:  # noqa: BLE001 — a place is never worth a failed read
        pass
    return "", ""


def _in_workbook(mark: Mark, book: str) -> Mark:
    return Mark({**mark.locator, "workbook": book}, mark.shown, mark.key, mark.context,
                mark.mark_id, mark.kind)


def cell_entry_at(sheet: str, cell: str, value: Any, *, label: str = "") -> "list | None":
    """:func:`cell_entry` for a cell written as ``B13``."""
    m = re.fullmatch(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})", str(cell or "").strip())
    if not m:
        return None
    col = 0
    for ch in m.group(1).upper():
        col = col * 26 + (ord(ch) - 64)
    return cell_entry(sheet, int(m.group(2)), col, value, label=label)


def excel_map(workbook: str, entries: "Iterable[list | None]", *, path: str = "",
              read: bool = True) -> "dict | None":
    """The ``source_map`` of a look at, or a change in, a workbook open in
    Excel: ``entries`` from :func:`cell_entry`. ``path`` is the workbook's
    file when it has one (the read policy is asked again when a figure is
    pressed); ``read`` False for a change (it read nothing)."""
    cells = [e for e in entries if e][:MAX_MARKS_PER_READ]
    if not cells or not workbook:
        return None
    return {"kind": EXCEL, "path": str(path or ""), "workbook": str(workbook)[:260],
            "cells": cells, "read": bool(read)}


def _write_excel(engine: Any, turn: SourceTurn, smap: dict, invocation_id: str) -> int:
    from .source_store import write_marks

    book = str(smap.get("workbook") or "")
    marks = [_in_workbook(m, book) for m in marks_for_output(" ", {**smap, "kind": "cells"})] if book else []
    rows = write_marks(
        engine, marks, path=str(smap.get("path") or ""), kind=EXCEL,
        thread_id=turn.chat(), turn_id=turn.turn_id, invocation_id=invocation_id,
    ) if marks else []
    turn.took(rows, read=smap.get("read") is not False)
    return len(rows)


def expression_inputs(expression: str, names: "dict[str, str] | None" = None) -> "list[dict]":
    """The inputs of a calculation as it is written, in order: each figure
    (by the rule a file's figures are found by: a hundred or more, decimals,
    or a percent sign), and each earlier result used by its label
    (``names``: label, lower case → that result's ref). A text in quotes,
    a cell (``A1``) and a function's name are not inputs."""
    text = _EXPR_STRING_RX.sub(lambda m: " " * len(m.group(0)), str(expression or ""))
    found: list[tuple[int, dict]] = []
    keys: set[str] = set()
    from ..core.numbers import worth_a_record

    for m in _EXPR_NUMBER_RX.finditer(text):
        digits = m.group(1)
        if digits.startswith("."):
            digits = "0" + digits
        pct = bool(m.group(2))
        if not worth_a_record(digits, scaled=False, money=False, percent=pct):
            continue
        key = number_key(digits)
        if key in keys:
            continue
        keys.add(key)
        found.append((m.start(), {"figure": digits + ("%" if pct else ""), "key": key}))
    if names:
        used: set[str] = set()
        for m in _EXPR_NAME_RX.finditer(text):
            low = m.group(1).lower()
            ref = names.get(low)
            if ref and low not in used:
                used.add(low)
                found.append((m.start(), {"name": m.group(1), "ref": ref}))
    return [item for _at, item in sorted(found, key=lambda t: t[0])]


def calc_map(calcs: "Iterable[dict]", *, path: str = "", workbook: str = "",
             read: bool = False) -> "dict | None":
    """The ``source_map`` of a call that worked figures out. Each calc:
    ``ref`` (its name inside this call), ``label``, ``expression``,
    ``shown`` (the result as the answer says it), optional ``place``
    (``{sheet, cell}``: the cell it is), ``inputs`` (each ``{"figure":
    "612.40"}``, matched by value among the marks of the turn so far;
    ``{"name": "travel", "ref": "r1"}``, an earlier result of this call; or
    ``{"sheet", "cell", "shown"}``, a cell of ``path`` recorded now) and
    ``more`` (inputs left out). ``workbook``: the cells are of a workbook
    open in Excel. ``read``: the call read a file."""
    rows = [c for c in calcs if isinstance(c, dict)][:MAX_CALCS]
    if not rows:
        return None
    return {"kind": CALC, "path": str(path or ""), "workbook": str(workbook or "")[:260],
            "read": bool(read), "calcs": rows}


def _first_figure(text: str) -> "Any | None":
    found = figures(str(text or ""))
    return found[0] if found else None


def calc_marks(smap: dict, turn_marks: "list[dict]") -> "tuple[list[Mark], str, bool]":
    """The marks of a ``calc`` map: the cells it was made from (new marks of
    ``path`` or of the open workbook) and one ``calc`` mark per result worth
    a record, its inputs pointing at their marks. Returns the marks, the
    path to keep them under and whether the file may be fingerprinted.
    Pure apart from the ids (``turn_marks``: the turn's marks so far)."""
    from .source_store import new_mark_id

    path = str(smap.get("path") or "")
    book = str(smap.get("workbook") or "")
    hashed = bool(path)
    if not book and path:
        book, source = live_workbook(path)
        if book:
            path, hashed = source, False
    if book:
        hashed = False
    cell_kind = EXCEL if book else "sheet"
    by_key = _places(turn_marks)
    calcs = [c for c in (smap.get("calcs") or []) if isinstance(c, dict)][:MAX_CALCS]
    # Ids first, so a result can name an earlier (or a later) one.
    refs: dict[str, tuple[str, Any, str]] = {}
    for c in calcs:
        ref = str(c.get("ref") or "")
        fig = _first_figure(c.get("shown"))
        if ref and fig is not None and ref not in refs:
            refs[ref] = (new_mark_id(), fig, str(c.get("shown") or ""))
    out: list[Mark] = []
    cells: dict[tuple[str, str], str] = {}

    def where(sheet: str, cell: str) -> dict:
        loc = {"sheet": sheet, "cell": cell}
        if book:
            loc["workbook"] = book
        return loc

    def cell_mark(sheet: str, cell: str, shown: str, context: str) -> str:
        place = (sheet, cell)
        if place in cells:
            return cells[place]
        fig = _first_figure(shown)
        if fig is None or len(cells) >= MAX_MARKS_PER_READ:
            return ""
        mid = new_mark_id()
        words = _mask(context or f"{sheet}!{cell}: {shown}")[:CONTEXT_CHARS]
        out.append(Mark(where(sheet, cell), fig.raw, fig.key, words, mid, cell_kind))
        cells[place] = mid
        return mid

    for c in calcs:
        got = refs.get(str(c.get("ref") or ""))
        if got is None:
            continue
        mid, fig, shown = got
        inputs: list[dict] = []
        more = max(0, int(c.get("more") or 0))
        for inp in c.get("inputs") or []:
            if not isinstance(inp, dict):
                continue
            if len(inputs) >= MAX_CALC_INPUTS:
                more += 1
                continue
            if inp.get("cell"):
                sheet = str(inp.get("sheet") or "")[:31]
                cell = str(inp.get("cell") or "").replace("$", "").upper()[:12]
                text = str(inp.get("shown") or "")[:80]
                cid = cell_mark(sheet, cell, text, str(inp.get("context") or ""))
                inputs.append({"shown": text, "sheet": sheet, "cell": cell, "ids": [cid] if cid else []})
            elif inp.get("name"):
                named = refs.get(str(inp.get("ref") or ""))
                inputs.append({"name": _mask(str(inp["name"]))[:80],
                               "shown": (named[2] if named else str(inp.get("shown") or ""))[:80],
                               "ids": [named[0]] if named and named[0] != mid else []})
            elif inp.get("figure"):
                text = str(inp["figure"])[:40]
                key = str(inp.get("key") or "") or mark_key(text)
                inputs.append({"shown": text, "ids": list(by_key.get(key, []))[:MAX_IDS_PER_LINK]})
        label = _mask(str(c.get("label") or "").strip())[:80]
        expr = _mask(str(c.get("expression") or "").strip())[:EXPRESSION_CHARS]
        loc: dict[str, Any] = {"expression": expr, "inputs": inputs}
        if label:
            loc["label"] = label
        if more:
            loc["more"] = more
        place = c.get("place") if isinstance(c.get("place"), dict) else None
        if place and place.get("cell"):
            loc.update(where(str(place.get("sheet") or "")[:31],
                             str(place.get("cell") or "").replace("$", "").upper()[:12]))
        said = f"{label}: {expr} = {shown}" if label else f"{expr} = {shown}"
        out.append(Mark(loc, fig.raw, fig.key, _clip(said, 0, 0), mid, CALC))
    return out, path, hashed


def _write_calc(engine: Any, turn: SourceTurn, smap: dict, invocation_id: str) -> int:
    from .source_store import write_marks

    so_far, _reads = turn.snapshot()
    marks, path, hashed = calc_marks(smap, so_far)
    rows = write_marks(
        engine, marks, path=path, kind=CALC,
        thread_id=turn.chat(), turn_id=turn.turn_id, invocation_id=invocation_id,
        file_sha256=file_hash(path) if marks and hashed and path else "",
    ) if marks else []
    turn.took(rows, read=smap.get("read") is True)
    return len(rows)


def record_attachment(engine: Any, turn: "SourceTurn | None", text: str, smap: "dict | None", *,
                      spans: "list[tuple[int, int]] | None" = None) -> int:
    """An attached file's marks (both chat lanes' attachment step): the text
    the model was given (``spans``: only the excerpts retrieved for it)."""
    if not isinstance(turn, SourceTurn) or not isinstance(smap, dict) or not text:
        return 0
    marks = marks_for_output(text, smap, spans=spans)
    return _write(engine, turn, marks, smap, "")


# --------------------------------------------------------------------------- #
# the reply
# --------------------------------------------------------------------------- #
#: A fence opens or closes a code block (at any depth: a fence inside a
#: nested list item is indented too).
_FENCE_RX = re.compile(r"^\s*(`{3,}|~{3,})")
#: A list item's marker ("- ", "* ", "+ ", "1. ", "2) ").
_LIST_ITEM_RX = re.compile(r"^\s*(?:[-*+]|\d{1,9}[.)])(?:\s|$)")
#: One line break inside a paragraph (never a blank line, which ends it):
#: link words, a label and the space around a link's address may hold one.
_NL = r"\n(?![ \t]*\n)"
#: One character of link words or a label: a backslash escapes, and a line
#: break is allowed. The three forms start differently, so nothing backtracks.
_LINK_CHAR = r"(?:[^\[\]\n\\]|\\[^\n]|\\?" + _NL + r")"
#: Link words: brackets may nest one level.
_LINK_TEXT = r"(?:" + _LINK_CHAR + r"|\[" + _LINK_CHAR + r"*\])*"
#: A link's address: the ``<…>`` form, or a run with balanced parentheses.
_LINK_DEST = r"<[^<>\n]*>|(?:[^\s()\\]|\\.|\((?:[^\s()\\]|\\.)*\))+"
_LINK_TITLE = r"""(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\))"""
#: Spaces with at most one line break (around an address and its title).
_GAP = r"[ \t]*(?:\n[ \t]*)?"
#: An inline link or picture: ``[words](address "title")``.
_INLINE_LINK_RX = re.compile(
    r"!?\[(" + _LINK_TEXT + r")\]\(" + _GAP + r"(" + _LINK_DEST + r")?(?:(?:[ \t]+|[ \t]*\n[ \t]*)"
    + _LINK_TITLE + r")?" + _GAP + r"\)"
)
#: A blockquote's marks at the start of a line (``> ``, ``> > ``).
_QUOTE = r"(?:[ ]{0,3}>[ ]?)*"
#: A link definition, ``[label]: address`` (the address may sit on the next
#: line), in a blockquote too.
_DEFINITION_RX = re.compile(
    r"^" + _QUOTE + r"[ ]{0,3}\[(" + _LINK_CHAR + r"+)\]:[ \t]*(?:\n" + _QUOTE + r")?[ \t]*("
    + _LINK_DEST + r")(?:[ \t]+" + _LINK_TITLE + r")?[ \t]*(?:\n|$)",
    re.MULTILINE,
)
#: A reference to a definition: ``[words][label]``, ``[label][]``, ``[label]``.
_REFERENCE_RX = re.compile(
    r"\[(" + _LINK_TEXT + r")\](?:\[(" + _LINK_CHAR + r"*)\])?(?![(\[:])"
)
_ESCAPE_RX = re.compile(r"\\([!-/:-@\[-`{-~])")
#: What a figure inside is never linked in: inline code, a link or picture
#: (its words and its address), a reference-style link, an autolink, a bare
#: web address, an HTML tag, a link definition.
_PROTECTED_RX = re.compile(
    r"(`+)[^`\n]*?\1"
    r"|!?\[" + _LINK_TEXT + r"\]\([^)\n]*\)"
    r"|!?\[" + _LINK_TEXT + r"\]\[(?:[^\[\]\n\\]|\\.)*\]"
    r"|<[a-zA-Z][^<>\n]*>|</[a-zA-Z][^<>\n]*>"
    r"|\b(?:https?|ftp|file)://[^\s)\]>]+"
    r"|\bwww\.[^\s)\]>]+"
    r"|^\s{0,3}\[[^\]\n]+\]:\s*\S.*$"
)
#: A word of the reply (for telling a file name or a path).
_WORD_RX = re.compile(r"\S+")
_FILE_EXT_RX = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,4}$")
_DRIVE_RX = re.compile(r"^[A-Za-z]:[\\/]")


def _address(dest: str) -> str:
    """A link address as the page's Markdown reads it: the ``<…>`` form
    opened, backslash escapes and character references resolved."""
    d = (dest or "").strip()
    if d.startswith("<") and d.endswith(">"):
        d = d[1:-1]
    return html.unescape(_ESCAPE_RX.sub(r"\1", d)).strip()


def _is_figure_address(dest: str) -> bool:
    """A figure's link, or (v1.710.0, 30-b) a cell of a workbook open in
    Excel: only Iron Jarvis's own record makes either."""
    address = _address(dest).lower()
    return address.startswith(SOURCE_LINK_PREFIX) or address.startswith(EXCEL_LINK_PREFIX)


def has_figure_link(text: str) -> bool:
    """``text`` holds a figure's link (``#source/``) or a cell's (``#excel/``):
    the gate of every door that hands a saved reply on (an export, a
    referenced chat, a panel agent, history search, a recap)."""
    return SOURCE_LINK_PREFIX in str(text or "") or EXCEL_LINK_PREFIX in str(text or "")


_has_place_link = has_figure_link


def _label(text: str) -> str:
    return " ".join(str(text or "").split()).casefold()


def _line_kinds(lines: "list[str]") -> "list[str]":
    """Each line of a reply as ``code``, ``blank`` or ``prose``. Code: a
    fenced block (its fences too), and an indented code block (four spaces
    or a tab after a blank line, outside a list). A nested list item or a
    list item's next line indented as deep is prose."""
    kinds: list[str] = []
    fence = ""
    in_code = False
    in_list = False
    after_blank = True
    for line in lines:
        m = _FENCE_RX.match(line)
        if fence:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence):
                fence = ""
            kinds.append("code")
            continue
        if not line.strip():
            after_blank = True
            kinds.append("blank")
            continue
        deep = _indent(line) >= 4
        if in_code:
            if deep:
                kinds.append("code")
                continue
            in_code = False
        if deep and after_blank and not in_list:
            in_code = True
            after_blank = False
            kinds.append("code")
            continue
        if m:
            fence = m.group(1)
            after_blank = False
            kinds.append("code")
            continue
        if _LIST_ITEM_RX.match(line):
            in_list = True
        elif after_blank and _indent(line) == 0:
            in_list = False  # a paragraph at the margin after a blank line ends a list
        after_blank = False
        kinds.append("prose")
    return kinds


def _stretches(text: str) -> "list[tuple[bool, str]]":
    """``text`` cut into ``(is_code, stretch)`` runs of whole lines (their
    line breaks kept), so joining them gives ``text`` back."""
    lines = text.split("\n")
    kinds = _line_kinds(lines)
    out: list[tuple[bool, list[str]]] = []
    for line, kind in zip(lines, kinds):
        code = kind == "code"
        if out and out[-1][0] == code:
            out[-1][1].append(line)
        else:
            out.append((code, [line]))
    return [(code, "\n".join(chunk)) for code, chunk in out]


def _drop_definitions(text: str, labels: "set[str]") -> str:
    def drop(m: "re.Match[str]") -> str:
        if not _is_figure_address(m.group(2)):
            return m.group(0)
        labels.add(_label(m.group(1)))
        return ""

    return _DEFINITION_RX.sub(drop, text) if "]:" in text else text


def _unlink(text: str, labels: "set[str]") -> str:
    def unlink(m: "re.Match[str]") -> str:
        return m.group(1) if _is_figure_address(m.group(2) or "") else m.group(0)

    # A link inside another link's words is undone on the next pass.
    for _ in range(4):
        out = _INLINE_LINK_RX.sub(unlink, text) if "](" in text else text
        if out == text:
            break
        text = out
    if labels:
        def unref(m: "re.Match[str]") -> str:
            words, label = m.group(1), m.group(2)
            return words if _label(label if label else words) in labels else m.group(0)

        text = _REFERENCE_RX.sub(unref, text)
    return text


def strip_model_links(text: str) -> str:
    """Every figure link in ``text`` turned back into its words: only Iron
    Jarvis's own record makes one. v1.710.0 (30-b): a cell link
    (``#excel/…``) too: the answers no longer tell the model how to write
    one (``excel_live.link_hint`` is retired), a cell's link is drawn from
    the record of what was read in Excel. By the address the page would RESOLVE,
    whatever way it is written: ``[x](#source/…)``, ``[x](<#source/…>)``,
    ``[x](\\#source/…)``, ``[x](&#35;source/…)``, link words with brackets
    inside or a line break, a line break before the address, and a
    reference (``[x][1]`` with ``[1]: #source/…``, in a blockquote too: the
    definition goes and every use of it becomes its words). Code (a fenced
    or indented block, see :func:`_line_kinds`) is left as it is: the page
    shows it as written, never as a link."""
    text = str(text or "")
    if "](" not in text and "]:" not in text:
        return text
    parts = _stretches(text)
    labels: set[str] = set()
    # Definitions first, from every stretch of words: a reference may sit
    # above its definition, or on the other side of a code block.
    parts = [(code, s if code else _drop_definitions(s, labels)) for code, s in parts]
    return "\n".join(s if code else _unlink(s, labels) for code, s in parts)


#: A reply's words without its figure links (the phone, a copy, a check that
#: reads a saved chat, the history sent back to the model).
without_figure_links = strip_model_links


def history_without_figure_links(messages: Any) -> list:
    """A chat's history with the figure links of Iron Jarvis's own replies
    turned back into words (both lanes plan their history through
    ``chat_turn._plan_context``, which calls this): the model never sees a
    record's id, so it has none to copy. A user's line is never changed.
    Never raises (the messages as they came)."""
    items = list(messages or [])
    try:
        out: list = []
        for m in items:
            role = m.get("role") if isinstance(m, dict) else getattr(m, "role", None)
            content = m.get("content") if isinstance(m, dict) else getattr(m, "content", None)
            if role != "assistant" or not isinstance(content, str) or not _has_place_link(content):
                out.append(m)
                continue
            plain = strip_model_links(content)
            if isinstance(m, dict):
                out.append({**m, "content": plain})
            else:
                out.append(m.model_copy(update={"content": plain}))
        return out
    except Exception:  # noqa: BLE001 — a link never takes out a turn
        log.warning("could not take the figure links out of the history", exc_info=True)
        return items


def _places(marks: "list[dict]") -> "dict[str, list[str]]":
    """key → mark ids, one per place (path + locator), in reading order."""
    by_key: dict[str, list[str]] = {}
    seen: set[tuple] = set()
    for m in marks:
        key = str(m.get("key") or "")
        mid = str(m.get("id") or "")
        if not key or not mid:
            continue
        place = (key, str(m.get("path") or ""), json.dumps(m.get("locator") or {}, sort_keys=True))
        if place in seen:
            continue
        seen.add(place)
        ids = by_key.setdefault(key, [])
        if len(ids) < MAX_IDS_PER_LINK:
            ids.append(mid)
    return by_key


def _is_path_word(word: str) -> bool:
    """A word that names a file or a folder: a drive or network path, two
    or more separators (``clients/10432/return.pdf``), or a name that ends in
    a file type (``statement-48210.pdf``, ``10432\\return.pdf``). A link
    inside one would break the name."""
    w = word.strip("\"'([{<*_").rstrip(".,;:!?)]}>\"'*_")
    if not w:
        return False
    if _DRIVE_RX.match(w) or w.startswith("\\\\"):
        return True
    if w.count("/") + w.count("\\") >= 2:
        return True
    return bool(_FILE_EXT_RX.search(w))


def _blank_paths(scan: str) -> str:
    if "." not in scan and "/" not in scan and "\\" not in scan:
        return scan
    return _WORD_RX.sub(
        lambda m: "\x00" * (m.end() - m.start()) if _is_path_word(m.group(0)) else m.group(0), scan)


def excel_cell_link(workbook: str, sheet: str, cell: str) -> str:
    """``#excel/<workbook>/<sheet>/<cell>``, each part percent-encoded (the
    same address as ``excel_live.cell_link``, pinned equal)."""
    from urllib.parse import quote

    return EXCEL_LINK_PREFIX + "/".join(quote(str(x), safe="") for x in (workbook, sheet, cell))


def _live_cells(marks: "list[dict]") -> "dict[str, tuple[str, str, str]]":
    """key → (workbook, sheet, cell) for a figure whose EVERY record is ONE
    cell of a workbook open in Excel: drawn as the press that shows that
    cell. A figure also read from a file or worked out, or (as 30-a has it
    for every place) one that sits in two or more cells, keeps its
    ``#source/`` link: its chooser offers each cell."""
    places: dict[str, set[tuple[str, str, str]]] = {}
    other: set[str] = set()
    for m in marks:
        key = str(m.get("key") or "")
        if not key:
            continue
        loc = m.get("locator") or {}
        if m.get("kind") == EXCEL and loc.get("workbook") and loc.get("sheet") and loc.get("cell"):
            places.setdefault(key, set()).add((str(loc["workbook"]), str(loc["sheet"]), str(loc["cell"])))
        else:
            other.add(key)
    return {k: next(iter(v)) for k, v in places.items() if k not in other and len(v) == 1}


#: The most sheet names one reply's cell names are looked for by.
MAX_LIVE_SHEETS = 64


def _live_sheets(marks: "list[dict]") -> "dict[str, set[tuple[str, str]]]":
    """sheet name (case folded) → {(workbook, sheet)} of the workbooks open
    in Excel this turn read a cell of (or worked a cell out in)."""
    out: dict[str, set[tuple[str, str]]] = {}
    for m in marks:
        loc = m.get("locator") or {}
        book, sheet = str(loc.get("workbook") or ""), str(loc.get("sheet") or "")
        if book and sheet and m.get("kind") in (EXCEL, CALC):
            if sheet.casefold() not in out and len(out) >= MAX_LIVE_SHEETS:
                continue
            out.setdefault(sheet.casefold(), set()).add((book, sheet))
    return out


def _cell_ref_rx(sheets: "dict[str, set[tuple[str, str]]]") -> "re.Pattern[str] | None":
    """A cell named in a reply on one of ``sheets``: ``Monthly!E14``,
    ``'Q1 Sales'!B13`` (a quote doubled inside), ``$B$13``. A name with a
    space is read whole ("My Notes!B1" when "My Notes" was read: the match
    starts at its first word)."""
    if not sheets:
        return None
    names = sorted({s for pairs in sheets.values() for _b, s in pairs}, key=len, reverse=True)
    bare = "|".join(re.escape(n) for n in names)
    return re.compile(
        r"(?:'((?:[^'\n]|'')+)'|(?<![\w'.])(" + bare + r"))!\$?([A-Za-z]{1,3})\$?([0-9]{1,7})(?![\w:(!$])",
        re.IGNORECASE,
    )


def _link_line(line: str, by_key: "dict[str, list[str]]", seen: "set[str] | None",
               dot: bool = True, cells: "dict[str, tuple[str, str, str]] | None" = None,
               sheets: "dict[str, set[tuple[str, str]]] | None" = None,
               cell_rx: "re.Pattern[str] | None" = None) -> str:
    # Protected stretches are blanked (same length) for the search, so every
    # position still points into the real line.
    scan = _PROTECTED_RX.sub(lambda m: "\x00" * (m.end() - m.start()), line)
    scan = _blank_paths(scan)
    spans: list[tuple[int, int, str]] = []
    if cell_rx is not None and sheets and "!" in scan:
        # v1.710.0 (30-b): a cell of a workbook open in Excel that this turn
        # read, named in the reply, shows that cell when pressed.
        for m in cell_rx.finditer(scan):
            if "\x00" in scan[m.start():m.end()]:
                continue
            sheet = (m.group(1) or "").replace("''", "'") if m.group(1) is not None else m.group(2)
            books = sheets.get(str(sheet).casefold()) or set()
            if len(books) != 1:
                continue  # no such sheet read, or two open workbooks have one
            book, real = next(iter(books))
            cell = (m.group(3) + m.group(4)).upper()
            spans.append((m.start(), m.end(),
                          f"[{line[m.start():m.end()]}]({excel_cell_link(book, real, cell)})"))
    for fig in figures(scan):
        if "\x00" in scan[fig.start:fig.end]:
            continue
        if any(fig.start < e and fig.end > s for s, e, _t in spans):
            continue
        ids = by_key.get(fig.key)
        live = (cells or {}).get(fig.key)
        if live:
            # v1.710.0 (30-b): read only from cells of a workbook open in
            # Excel: the press shows the cell there.
            address = excel_cell_link(*live)
        elif ids:
            address = SOURCE_LINK_PREFIX + ",".join(ids)
        elif (seen is not None and fig.key in seen) or not dot:
            # In something the model was given this turn (a page, an e-mail,
            # memory, the user's own words) but not at a recorded place:
            # left as it is, never called "worked out". (``dot`` False: the
            # model was shown a picture, whose figures no text can tell, or
            # the turn read no file.)
            continue
        else:
            address = SOURCE_LINK_PREFIX + NO_RECORD
        spans.append((fig.start, fig.end, f"[{line[fig.start:fig.end]}]({address})"))
    if not spans:
        return line
    out: list[str] = []
    last = 0
    for start, end, linked in sorted(spans):
        out.append(line[last:start])
        out.append(linked)
        last = end
    out.append(line[last:])
    return "".join(out)


def given_figures(*texts: Any) -> "set[str]":
    """Every number (as compared) in what the model was given: the system
    prompt and every message's words (``LLMMessage`` or dict)."""
    from ..core.numbers import figures_in

    out: set[str] = set()

    def take(value: Any) -> None:
        if isinstance(value, str):
            if value:
                # A saved reply's figure link: its words count, never the
                # digits of the record's id.
                out.update(figures_in(strip_model_links(value) if _has_place_link(value) else value))
        elif isinstance(value, dict):
            take(value.get("content"))
            take(value.get("text"))
        elif isinstance(value, (list, tuple)):
            for item in value:
                take(item)
        elif value is not None and hasattr(value, "content"):
            take(getattr(value, "content", ""))

    for t in texts:
        take(t)
    return out


def _indent(line: str) -> int:
    """How far a line is indented, a tab counting to the next multiple of 4."""
    width = 0
    for ch in line:
        if ch == " ":
            width += 1
        elif ch == "\t":
            width += 4 - width % 4
        else:
            break
    return width


def link_reply(reply: str, marks: "list[dict]", *, read_any: bool = True,
               seen: "set[str] | None" = None, dot: bool = True) -> str:
    """The reply with its figures linked (see the module docstring). A
    model-written ``#source/`` link always loses its link; figures are
    linked only when ``read_any`` (the turn read at least one file). With
    ``seen`` (the numbers of everything the model was given this turn), a
    figure with no mark that IS in it is left plain: only a figure found in
    nothing the model was given is called one with no record. ``dot`` False
    (the model was shown a picture): no figure is called one with no record.

    Code is never touched: a fenced block, and an indented code block (four
    spaces or a tab after a blank line, outside a list). A nested list item
    or a list item's next line indented as deep is words, and linked."""
    text = strip_model_links(str(reply or ""))
    if not text or (not read_any and not marks):
        return text
    # v1.710.0 (30-b): a turn that read no file but worked a figure out (or
    # changed a cell in Excel) links what it has a record of, and calls no
    # figure one with no record (D-30.1: only in replies that read a file).
    dot = dot and read_any
    by_key = _places(marks)
    cells = _live_cells(marks)
    sheets = _live_sheets(marks)
    cell_rx = _cell_ref_rx(sheets)
    lines = text.split("\n")
    for i, kind in enumerate(_line_kinds(lines)):
        if kind == "prose":
            lines[i] = _link_line(lines[i], by_key, seen, dot, cells, sheets, cell_rx)
    return "\n".join(lines)


def _not_the_reply(given: Any, head: str) -> list:
    """``given`` without the reply itself (a lane that kept the final words
    as an assistant message must not count them as something given)."""
    want = head.strip()
    out = []
    for item in (given if isinstance(given, (list, tuple)) else [given]):
        if isinstance(item, (list, tuple)):
            out.append([
                m for m in item
                if not (getattr(m, "role", None) == "assistant"
                        and str(getattr(m, "content", "") or "").strip() == want)
            ])
        else:
            out.append(item)
    return out


def shown_a_picture(*given: Any) -> bool:
    """True when anything the model was given carries a picture (an image
    attached to a message): figures read off it have no text to find them in."""
    def has(value: Any) -> bool:
        if isinstance(value, (list, tuple)):
            return any(has(v) for v in value)
        if isinstance(value, dict):
            return bool(value.get("images"))
        return bool(getattr(value, "images", None))

    return any(has(g) for g in given)


def _link_given(head: str, marks: "list[dict]", read_any: bool, given: Any) -> str:
    seen = given_figures(*_not_the_reply(given, head)) if (read_any and given is not None) else None
    dot = not (read_any and given is not None and shown_a_picture(given))
    return link_reply(head, marks, read_any=read_any, seen=seen, dot=dot)


async def link_turn_reply(head: str, turn: "SourceTurn | None", *, given: Any = None) -> str:
    """Both chat lanes: the model's own words with their figures linked
    (``given``: the system prompt and the messages the model was sent, read
    on a worker thread). Off the event loop; the text unchanged when there
    is nothing to do."""
    if isinstance(turn, SourceTurn) and turn.linked_late and turn.engine is not None:
        # Rows a running turn wrote before the page named its chat.
        from .source_store import home_turn

        try:
            await asyncio.to_thread(home_turn, turn.engine, turn.turn_id, turn.chat())
        except Exception:  # noqa: BLE001
            log.warning("could not home the figures of turn %s", turn.turn_id, exc_info=True)
    if not head:
        return head
    marks, reads = turn.snapshot() if isinstance(turn, SourceTurn) else ([], 0)
    if not reads and not marks and "](" not in head and "]:" not in head:
        # No read and no link of any kind: nothing a model could have minted.
        return head
    try:
        return await asyncio.to_thread(_link_given, head, marks, reads > 0, given)
    except Exception:  # noqa: BLE001 — a reply is never lost to its links
        log.warning("could not link the figures of a reply", exc_info=True)
        return head


def with_linked_head(reply: str, head: str, linked: str) -> str:
    """``reply`` (the model's words, then Iron Jarvis's notes) with the
    model's words swapped for their linked form. Unchanged when the words
    are no longer at the start of the reply."""
    if not head or linked == head:
        return reply
    i = reply.find(head)
    if i < 0 or reply[:i].strip():
        return reply
    return reply[:i] + linked + reply[i + len(head):]


def mark_key(text: str) -> str:
    """How a figure written as ``text`` is compared (for the routes and the
    tests)."""
    found = figures(text)
    return found[0].key if found else number_key(text)


__all__ = [
    "CALC", "CONTEXT_CHARS", "EXCEL", "EXCEL_LINK_PREFIX", "MAX_CALCS", "MAX_CALC_INPUTS",
    "MAX_IDS_PER_LINK", "MAX_MARKS_PER_READ", "MAX_MARKS_PER_TURN", "Mark",
    "calc_map", "calc_marks", "cell_entry_at", "excel_cell_link", "excel_map", "expression_inputs",
    "live_workbook", "remember_copy",
    "NO_RECORD", "NO_RECORD_WORDS", "PAGE_LABEL_RX", "SOURCE_LINK_PREFIX", "SourceTurn",
    "cell_entry", "cells_map", "file_hash", "given_figures", "grid_entries", "link_live_turn",
    "has_figure_link", "history_without_figure_links", "link_reply", "link_turn_reply", "mark_key",
    "marks_for_output", "marks_from_pages", "record_attachment", "record_marks",
    "shown_a_picture", "source_map_for", "strip_model_links", "with_linked_head",
    "without_figure_links",
]
