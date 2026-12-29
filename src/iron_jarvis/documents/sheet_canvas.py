"""The sheet canvas (next leaps 34-c): a workbook beside the chat, as cells
the user selects in and types into, where a change asked for in chat touches
only the selected range, proven by code.

* READ: the canvas's cells and the chat's selected cells come through
  ``excel_read``'s own reader (``excel_tools._read_workbook``: values, a
  formula with no saved result worked out), and each formula's text from the
  workbook itself. JSON only; nothing in a workbook runs.
* ONLY THE SELECTED RANGE: :func:`apply_scoped` runs the edits on a copy,
  then reads EVERY cell of every sheet outside the range back from both (its
  value or formula, its look, its link and its note) and the workbook's other
  settings (sheets, merged cells, column widths, row heights, frozen panes,
  colour rules, dropdowns, tables, filters, names); one that differs, or a
  part of the file the copy lost, and NOTHING is written (the error names
  it). Only then is the copy written over the file (``atomic_write_bytes``).
  An edit that names a cell outside the range is refused before anything is
  opened.
* LOCKED: a workbook holding what this editor cannot keep (a chart, a
  picture, a pivot table, a slicer, a link to another workbook, an embedded
  object, a control, threaded comments, a part the reader warns it drops) is
  shown but never changed here (:func:`sheet_lock`): "change it in Excel".
* TYPING (:func:`type_cell`): one cell, under the file's ONE lock
  (``versions.file_lock``), refused when Excel has the workbook open or the
  file changed since the canvas showed it; the file as it was is kept as a
  version first and the typed change is a version "yours".
* LIGHT ON THE PC (34-c review): the canvas's cells and the chat's selected
  cells are read with the reader's read-only mode, only the rows and columns
  shown. A workbook past :func:`too_big`'s bound (the file's size, or the
  size of its sheets' cells as the file itself records it, read from the
  zip's directory without opening a sheet) is shown as it is and never
  changed here: typing and a change to selected cells are refused in words
  before the workbook is loaded whole.

BLOCKING throughout: callers hop off the loop.
"""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import warnings
import zipfile
import zlib
from copy import copy
from pathlib import Path
from typing import Any

#: The workbooks the sheet canvas opens and changes.
SHEET_SUFFIXES = (".xlsx", ".xlsm")
#: What the canvas draws at most of one sheet (the reader's own cap is 4000 cells).
VIEW_MAX_ROWS = 200
VIEW_MAX_COLS = 40
VIEW_MAX_CELLS = 4000
#: How many cells of a selection the chat is shown.
SELECTED_MAX_CELLS = 600
#: A formula's text, as the canvas shows it, at most.
FORMULA_MAX_CHARS = 500
#: Excel's own limit for one cell's text.
CELL_MAX_CHARS = 32_767
#: 34-c review (G7, light on the PC): past either bound a workbook is shown
#: on the canvas as it is and never changed there, because the proof that only
#: the selected cells changed loads it whole several times. The cells' size
#: is the sheets' and the shared words' parts unpacked, as the zip's directory
#: records them: 2,500,000 bytes is about 60,000 cells, one whole load about a
#: second and 25 MB here (a 100,000-cell sheet took 2.3 s and 39 MB).
CANVAS_MAX_FILE_BYTES = 10_000_000
CANVAS_MAX_CELL_BYTES = 2_500_000
CANVAS_MAX_UNPACKED_BYTES = 50_000_000
TOO_BIG = (
    "This workbook is too big to change on the canvas, so it is shown here as it is. "
    "Ask in the chat about it, or change it in Excel."
)

#: A cell ("B3", "$B$3") and a range ("B2:D5"), A1 style.
CELL_RX = re.compile(r"^\$?([A-Za-z]{1,3})\$?([1-9]\d{0,6})$")
RANGE_RX = re.compile(r"^\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6}(?::\$?[A-Za-z]{1,3}\$?[1-9]\d{0,6})?$")

OPEN_IN_EXCEL = "Open in Excel: change it there."
CHANGED = (
    "This workbook changed after the canvas showed it, so what you typed was not saved. "
    "The canvas shows the workbook as it is now."
)
NO_BASE = "The canvas did not say which version of the workbook it showed, so nothing was saved."
KEEP_FAILED = (
    "The workbook as it is now could not be kept as a version first, so what you typed "
    "was not saved. Nothing was changed."
)
OUTSIDE = "What you typed would also have changed another cell, so nothing was saved."
TOO_BIG_TYPED = "This workbook is too big to change on the canvas, so what you typed was not saved. Change it in Excel."
TOO_BIG_SCOPED = (
    "this workbook is too big to change only the selected cells and prove nothing else "
    "changed, so nothing was changed. Change it in Excel"
)

#: Parts of a workbook this editor cannot keep, and what each is in words.
_LOCK_PARTS: "tuple[tuple[str, str], ...]" = (
    ("xl/charts/", "a chart"),
    ("xl/chartsheets/", "a chart"),
    ("xl/drawings/drawing", "a picture or a shape"),
    ("xl/media/", "a picture"),
    ("xl/pivotTables/", "a pivot table"),
    ("xl/pivotCache/", "a pivot table"),
    ("xl/slicers/", "a slicer"),
    ("xl/slicerCaches/", "a slicer"),
    ("xl/timelines/", "a timeline"),
    ("xl/timelineCaches/", "a timeline"),
    ("xl/externalLinks/", "a link to another workbook"),
    ("xl/embeddings/", "an embedded object"),
    ("xl/activeX/", "a control"),
    ("xl/ctrlProps/", "a control"),
    ("xl/threadedComments/", "threaded comments"),
    ("xl/persons/", "threaded comments"),
    ("xl/model/", "a data model"),
    ("xl/queryTables/", "a query"),
    ("xl/connections.xml", "a data connection"),
    ("xl/richData/", "a picture in a cell"),
)
#: Parts the editor writes anew from what it read (the cells are compared
#: one by one instead), or that only Excel's own bookkeeping holds. Any OTHER
#: part the copy no longer has refuses the change.
_REWRITTEN = re.compile(
    r"^(?:\[Content_Types\]\.xml|_rels/|docProps/|xl/workbook\.xml|xl/_rels/|xl/worksheets/"
    r"|xl/sharedStrings\.xml|xl/styles\.xml|xl/theme/|xl/calcChain\.xml|xl/printerSettings/"
    r"|xl/comments|xl/drawings/(?:_rels/)?(?:vmlDrawing|commentsDrawing)|xl/tables/)",
    re.IGNORECASE,
)


def _norm_zip_name(name: str) -> str:
    """Normalize an OOXML ZIP member name for case-insensitive matching."""
    return str(name or "").replace("\\", "/").lstrip("/").lower()


class SheetRefused(ValueError):
    """A change to a workbook refused in words; nothing was written. ``code``
    is what the canvas's route answers by: ``changed`` and ``open_in_excel``
    are 409, the rest 422. The message is a sentence for the user."""

    def __init__(self, message: str, code: str = "refused") -> None:
        super().__init__(message)
        self.code = code


def is_sheet_file(path: "str | Path") -> bool:
    return Path(str(path)).suffix.lower() in SHEET_SUFFIXES


def file_sha256(path: "str | Path") -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ----------------------------------------------------------------- ranges ---


def norm_range(raw: Any) -> str:
    """A range as one spelling: "b2:d5" and "$B$2:$D$5" read "B2:D5", the
    corners in order; a range of one cell reads as that cell. Raises
    :class:`SheetRefused` for anything that is not a cell or a range."""
    from openpyxl.utils import get_column_letter, range_boundaries

    s = str(raw or "").strip()
    if not RANGE_RX.match(s):
        raise SheetRefused(f"{s or 'that'} is not a cell or a range of cells (like B2:D5)")
    c1, r1, c2, r2 = range_boundaries(s.replace("$", "").upper())
    c1, c2 = min(c1, c2), max(c1, c2)
    r1, r2 = min(r1, r2), max(r1, r2)
    if c2 > 16_384 or r2 > 1_048_576:
        raise SheetRefused(f"{s} is past the edge of a sheet")
    a = f"{get_column_letter(c1)}{r1}"
    b = f"{get_column_letter(c2)}{r2}"
    return a if a == b else f"{a}:{b}"


def bounds(rng: str) -> "tuple[int, int, int, int]":
    """``(first column, first row, last column, last row)`` of a range."""
    from openpyxl.utils import range_boundaries

    c1, r1, c2, r2 = range_boundaries(norm_range(rng))
    return int(c1), int(r1), int(c2), int(r2)


def split_scope(raw: Any, default_sheet: str = "") -> "tuple[str, str]":
    """``"'My sheet'!B2:D5"`` or ``"B2:D5"`` → ``(sheet, range)``: the sheet
    named before the ``!`` (quotes taken off), else *default_sheet*."""
    s = str(raw or "").strip()
    sheet = default_sheet
    if "!" in s:
        head, s = s.rsplit("!", 1)
        head = head.strip()
        if len(head) >= 2 and head[0] == head[-1] == "'":
            head = head[1:-1].replace("''", "'")
        sheet = head
    return str(sheet or ""), norm_range(s)


def _inside(cell_or_range: str, box: "tuple[int, int, int, int]") -> bool:
    c1, r1, c2, r2 = bounds(cell_or_range)
    b1, s1, b2, s2 = box
    return b1 <= c1 and c2 <= b2 and s1 <= r1 and r2 <= s2


# ------------------------------------------------------------------ locks ---


def _load(path: Path, *, data_only: bool = False, rich_text: bool = True) -> "tuple[Any, list[str]]":
    """The workbook, and what the reader warned it would drop."""
    from openpyxl import load_workbook

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        wb = load_workbook(
            str(path), data_only=data_only, rich_text=rich_text,
            keep_vba=path.suffix.lower() == ".xlsm",
        )
    said = [str(w.message) for w in caught if issubclass(w.category, UserWarning)]
    return wb, said


def _dropped(said: "list[str]") -> bool:
    return any(("not supported" in m.lower() or "will be removed" in m.lower()) for m in said)


def sheet_lock(path: "str | Path", said: "list[str] | None" = None) -> str:
    """Why this workbook cannot be changed here ("" when it can): a part this
    editor would lose. *said* are the reader's warnings when the caller has
    already loaded it (else it is loaded here). Never raises: a workbook that
    cannot be read says so."""
    p = Path(str(path))
    try:
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
    except (OSError, zipfile.BadZipFile):
        return "This workbook could not be read, so it can't be changed here."
    norm_names = [_norm_zip_name(name) for name in names]
    what: list[str] = []
    for prefix, words in _LOCK_PARTS:
        low_prefix = prefix.lower()
        if words not in what and any(name.startswith(low_prefix) for name in norm_names):
            what.append(words)
    if "a picture or a shape" in what and ("a chart" in what or "a picture" in what):
        # A chart and a picture sit on a drawing of their own: said once.
        what.remove("a picture or a shape")
    if said is None:
        try:
            wb, said = _load(p)
            wb.close()
        except Exception:  # noqa: BLE001
            return "This workbook could not be read, so it can't be changed here."
    if _dropped(said) and "a part this canvas cannot read" not in what:
        what.append("a part this canvas cannot read")
    if not what:
        return ""
    listed = what[0] if len(what) == 1 else ", ".join(what[:-1]) + " and " + what[-1]
    return f"This workbook holds {listed}, which this canvas cannot keep, so it can't be changed here: change it in Excel."


def parts_lost(before: Path, after: Path) -> "list[str]":
    """Parts of *before* that *after* no longer holds, besides the parts the
    editor writes anew (``_REWRITTEN``)."""
    with zipfile.ZipFile(before) as a, zipfile.ZipFile(after) as b:
        kept = {_norm_zip_name(n) for n in b.namelist()}
        return [
            n
            for n in a.namelist()
            if not n.endswith(("/", "\\"))
            and _norm_zip_name(n) not in kept
            and not _REWRITTEN.match(_norm_zip_name(n))
        ]


def too_big(path: "str | Path") -> str:
    """:data:`TOO_BIG` when *path* is past the canvas's bound (the file over
    :data:`CANVAS_MAX_FILE_BYTES`, its sheets' and shared words' parts over
    :data:`CANVAS_MAX_CELL_BYTES` unpacked, or the total unpacked archive over
    :data:`CANVAS_MAX_UNPACKED_BYTES`), else "". Checks both central-directory
    sizes and actual decompressed byte counts so spoofed headers cannot bypass
    the cap. A file that is not a zip is "" (the reader says it could not be
    read)."""
    p = Path(str(path))
    try:
        if p.stat().st_size > CANVAS_MAX_FILE_BYTES:
            return TOO_BIG
        with zipfile.ZipFile(p) as z:
            infos = z.infolist()
            declared_cells = 0
            declared_total = 0
            cell_flags: list[tuple[zipfile.ZipInfo, bool]] = []
            for info in infos:
                ctype = getattr(info, "compress_type", zipfile.ZIP_DEFLATED)
                if ctype not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    return TOO_BIG
                low = _norm_zip_name(info.filename)
                is_cell_part = (
                    (low.startswith("xl/worksheets/") and not low.startswith("xl/worksheets/_rels/"))
                    or low == "xl/sharedstrings.xml"
                )
                sz = max(0, int(info.file_size or 0))
                declared_total += sz
                if is_cell_part:
                    declared_cells += sz
                if declared_cells > CANVAS_MAX_CELL_BYTES or declared_total > CANVAS_MAX_UNPACKED_BYTES:
                    return TOO_BIG
                if not info.is_dir():
                    cell_flags.append((info, is_cell_part))
            actual_cells = 0
            actual_total = 0
            for info, is_cell_part in cell_flags:
                with z.open(info, "r") as stream:
                    while True:
                        chunk = stream.read(65536)
                        if not chunk:
                            break
                        n = len(chunk)
                        actual_total += n
                        if is_cell_part:
                            actual_cells += n
                        if actual_cells > CANVAS_MAX_CELL_BYTES or actual_total > CANVAS_MAX_UNPACKED_BYTES:
                            return TOO_BIG
    except (OSError, zipfile.BadZipFile, RuntimeError, ValueError, zlib.error, EOFError):
        return ""
    return ""


# ------------------------------------------------------------------- read ---


def _shown(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        if isinstance(v, float) and v != v:  # NaN
            return None
        return v
    return str(v)


def _formulas(ws: Any, c1: int, r1: int, c2: int, r2: int) -> "dict[str, str]":
    out: dict[str, str] = {}
    for row in ws.iter_rows(min_row=r1, max_row=r2, min_col=c1, max_col=c2):
        for c in row:
            v = c.value
            text = getattr(v, "text", None) if not isinstance(v, str) else v
            if isinstance(text, str) and text.startswith("="):
                out[c.coordinate] = text[:FORMULA_MAX_CHARS]
    return out


def _pick(wb: Any, sheet: "str | None") -> Any:
    """The worksheet named *sheet*, else the active one, else the first; a
    chart sheet is never picked (it has no cells). None when the workbook has
    no worksheet. *sheet* not found is the caller's to say."""
    names = [ws.title for ws in wb.worksheets]
    if sheet and sheet in names:
        return wb[sheet]
    active = wb.active
    if active is not None and getattr(active, "title", None) in names:
        return active
    return wb[names[0]] if names else None


def _formulas_from_archive(
    wb: Any, ws: Any, c1: int, r1: int, c2: int, r2: int
) -> "dict[str, str]":
    """Extract cell formulas within ``(c1, r1, c2, r2)`` directly from the
    already-open read-only workbook archive in a single bounded streaming XML
    pass, avoiding a second ``openpyxl.load_workbook(data_only=False)`` open
    when the workbook is marked too big (C21-B10)."""
    archive = getattr(wb, "_archive", None)
    ws_path = getattr(ws, "_worksheet_path", None)
    if archive is None or not ws_path:
        return {}
    from lxml import etree
    from openpyxl.utils.cell import coordinate_to_tuple

    out: dict[str, str] = {}
    member = str(ws_path).lstrip("/")
    try:
        info = archive.getinfo(member)
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            return {}
        with archive.open(info, "r") as stream:
            cur_row = 0
            for _ev, elem in etree.iterparse(
                stream,
                events=("end",),
                resolve_entities=False,
                no_network=True,
                huge_tree=False,
            ):
                tag = elem.tag.rsplit("}", 1)[-1] if isinstance(elem.tag, str) else ""
                if tag == "row":
                    r_attr = elem.get("r")
                    if r_attr and r_attr.isdigit():
                        cur_row = int(r_attr)
                    else:
                        cur_row += 1
                    elem.clear()
                    if cur_row > r2:
                        break
                elif tag == "c":
                    coord = elem.get("r") or ""
                    if coord:
                        try:
                            row_i, col_i = coordinate_to_tuple(coord)
                        except Exception:  # noqa: BLE001
                            row_i, col_i = 0, 0
                        if r1 <= row_i <= r2 and c1 <= col_i <= c2:
                            for child in elem:
                                ctag = child.tag.rsplit("}", 1)[-1] if isinstance(child.tag, str) else ""
                                if ctag == "f":
                                    ftext = (child.text or "").strip()
                                    if ftext:
                                        val = ftext if ftext.startswith("=") else f"={ftext}"
                                        out[coord.upper()] = val[:FORMULA_MAX_CHARS]
                                    break
                        elif row_i > r2:
                            elem.clear()
                            break
                    elem.clear()
    except Exception:  # noqa: BLE001 — fall back to empty formulas on unreadable XML
        return {}
    return out


def _light_read(
    p: Path, sheet: "str | None", box: "tuple[int, int, int, int] | None", *, work_out: bool,
    strict: bool = False, skip_formula_reopen: bool = False,
) -> "dict[str, Any] | None":
    """One worksheet of *p* read in the reader's read-only mode, only the
    cells of *box* (``(first column, first row, last column, last row)``;
    None: as much as the canvas draws from A1): ``{sheets, sheet, max_row,
    max_col, box, rows, formulas}``. ``rows`` are the saved values; a formula
    whose result was never saved is worked out by ``excel_read``'s own
    working-out when *work_out*. ``sheets`` are the worksheets (a chart sheet
    has no cells). None when *strict* and *sheet* is not a worksheet of it."""
    from openpyxl import load_workbook

    formulas: dict[str, str] = {}
    values = load_workbook(str(p), read_only=True, data_only=True)
    try:
        sheets = [ws.title for ws in values.worksheets]
        if strict and sheet and sheet not in sheets:
            return None
        ws = _pick(values, sheet)
        if ws is None:
            raise ValueError("this workbook has no sheet of cells")
        title = ws.title
        if ws.max_row is None or ws.max_column is None:
            ws.calculate_dimension(force=True)
        max_row, max_col = int(ws.max_row or 1), int(ws.max_column or 1)
        if box is None:
            cols = max(1, min(max_col, VIEW_MAX_COLS))
            box = (1, 1, cols, max(1, min(max_row, VIEW_MAX_ROWS, VIEW_MAX_CELLS // cols)))
        c1, r1, c2, r2 = box
        width = c2 - c1 + 1
        rows: list[list[Any]] = []
        for row in ws.iter_rows(min_row=r1, max_row=r2, min_col=c1, max_col=c2, values_only=True):
            r = list(row)[:width]
            rows.append(r + [None] * (width - len(r)))
        while len(rows) < r2 - r1 + 1:
            rows.append([None] * width)
        if skip_formula_reopen:
            formulas = _formulas_from_archive(values, ws, c1, r1, c2, r2)
    finally:
        values.close()
    if not skip_formula_reopen:
        texts = load_workbook(str(p), read_only=True, data_only=False)
        try:
            formulas = _formulas(texts[title], c1, r1, c2, r2)
        finally:
            texts.close()
    if work_out and formulas:
        from openpyxl.utils import get_column_letter

        unsaved = any(
            rows[ri][ci] is None and f"{get_column_letter(c1 + ci)}{r1 + ri}" in formulas
            for ri in range(len(rows)) for ci in range(width)
        )
        if unsaved:
            try:
                from .excel_recalc import fill_rows

                fill_rows(p, title, rows, first_row=r1, first_col=c1)
            except Exception:  # noqa: BLE001 — a result that cannot be worked out reads blank
                pass
    return {
        "sheets": sheets, "sheet": title, "max_row": max_row, "max_col": max_col,
        "box": (c1, r1, c2, r2), "rows": [[_shown(v) for v in r[:width]] for r in rows],
        "formulas": formulas,
    }


def sheet_view(path: "str | Path", sheet: "str | None" = None) -> "dict[str, Any]":
    """One sheet of *path* for the canvas: ``{kind: "sheet", path, name,
    sha256, sheets, sheet, rows, first_row, first_col, columns, formulas,
    max_row, max_col, truncated, locked, too_big}``. Read in the reader's
    read-only mode, only the cells shown (:func:`_light_read`): ``rows`` are
    the values (a formula's result worked out when it was never saved, as
    ``excel_read`` does); a formula's text is in ``formulas`` by cell. At most
    ``VIEW_MAX_ROWS`` rows and ``VIEW_MAX_COLS`` columns (``truncated`` says
    so). A workbook past :func:`too_big`'s bound is ``locked`` with those
    words and is never loaded whole here."""
    from openpyxl.utils import get_column_letter

    from .readers import _check_ooxml_unpacked_size

    p = Path(str(path))
    if not is_sheet_file(p):
        raise ValueError(f"the sheet canvas opens .xlsx and .xlsm workbooks, not {p.suffix or p.name}")
    _check_ooxml_unpacked_size(p, p.name)
    sha = file_sha256(p)
    big = too_big(p)
    got = _light_read(p, sheet, None, work_out=not big, skip_formula_reopen=bool(big))
    if got is None:  # only a strict read answers None
        raise ValueError("that sheet is not in this workbook")
    cols, rows_n = got["box"][2], got["box"][3]
    max_row, max_col, title, names = got["max_row"], got["max_col"], got["sheet"], got["sheets"]
    formulas = got["formulas"]
    rows = got["rows"]
    return {
        "kind": "sheet",
        "path": str(p),
        "name": p.name,
        "sha256": sha,
        "sheets": names,
        "sheet": title,
        "rows": rows,
        "first_row": 1,
        "first_col": 1,
        "columns": [get_column_letter(i) for i in range(1, cols + 1)],
        "formulas": formulas,
        "max_row": max_row,
        "max_col": max_col,
        "truncated": max_row > rows_n or max_col > cols,
        "locked": big or sheet_lock(p),
        "too_big": bool(big),
    }


def _md_cell(v: Any) -> str:
    s = "" if v is None else str(v)
    return s.replace("|", "\\|").replace("\n", " ")[:200]


def selected_cells(path: "str | Path", sheet: str, rng: str,
                   cap: int = SELECTED_MAX_CELLS) -> "tuple[str, str, str, str]":
    """The selected cells of *path* read from the file itself (through
    ``excel_read``'s reader), as a table with the row numbers and column
    letters, and each formula's text: ``(text, sheet found, range, sha256)``;
    the sheet is "" when the workbook has no such sheet any more. At most
    *cap* cells are shown (the text says how many more)."""
    from openpyxl.utils import get_column_letter

    from .readers import _check_ooxml_unpacked_size

    p = Path(str(path))
    _check_ooxml_unpacked_size(p, p.name)
    sha = file_sha256(p)
    rng = norm_range(rng)
    c1, r1, c2, r2 = bounds(rng)
    cols = c2 - c1 + 1
    last = min(r2, r1 + max(1, cap // max(1, cols)) - 1) if cols <= cap else r1
    c_last = min(c2, c1 + cap - 1)
    big = too_big(p)
    got = _light_read(
        p, sheet or None, (c1, r1, c_last, last),
        work_out=not big, strict=True, skip_formula_reopen=bool(big),
    )
    if got is None:
        return "", "", rng, sha
    title, formulas, rows = got["sheet"], got["formulas"], got["rows"]
    head = ["", *[get_column_letter(c) for c in range(c1, c_last + 1)]]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for i, r in enumerate(rows):
        lines.append("| " + " | ".join([str(r1 + i), *[_md_cell(v) for v in r]]) + " |")
    total = (c2 - c1 + 1) * (r2 - r1 + 1)
    shown_n = (c_last - c1 + 1) * (last - r1 + 1)
    out = "\n".join(lines)
    if formulas:
        out += "\n\nFormulas (cell: formula):\n" + "\n".join(f"{k}: {v}" for k, v in list(formulas.items())[:200])
    if total > shown_n:
        out += f"\n\n({total - shown_n} more selected cells are not shown here.)"
    return out, title, rng, sha


# -------------------------------------------------------------- the proof ---


def _value_key(v: Any) -> Any:
    try:
        from openpyxl.cell.rich_text import CellRichText

        if isinstance(v, CellRichText):
            return ("rich", repr([(getattr(b, "text", b), repr(getattr(b, "font", None))) for b in v]))
    except Exception:  # noqa: BLE001
        pass
    text = getattr(v, "text", None)
    if text is not None and not isinstance(v, str):
        return ("formula", type(v).__name__, str(text), str(getattr(v, "ref", "")))
    return v


def _cell_state(c: Any) -> tuple:
    link = c.hyperlink
    note = c.comment
    return (
        _value_key(c.value),
        c.data_type,
        c.number_format,
        copy(c.font),
        copy(c.fill),
        copy(c.border),
        copy(c.alignment),
        copy(c.protection),
        (getattr(link, "target", None), getattr(link, "location", None)) if link else None,
        (note.text, note.author) if note else None,
    )


def _sheet_settings(ws: Any) -> "dict[str, Any]":
    def safe(fn: Any) -> Any:
        try:
            return fn()
        except Exception:  # noqa: BLE001 — a setting the reader lacks reads alike on both
            return None

    return {
        "the merged cells": safe(lambda: sorted(str(r) for r in ws.merged_cells.ranges)),
        "the frozen panes": safe(lambda: str(ws.freeze_panes or "")),
        "the column widths": safe(lambda: sorted(
            (k, d.width, bool(d.hidden), d.min, d.max) for k, d in ws.column_dimensions.items())),
        "the row heights": safe(lambda: sorted(
            (k, d.height, bool(d.hidden)) for k, d in ws.row_dimensions.items())),
        "the colour rules": safe(lambda: sorted(
            (str(cf.sqref), sorted((r.type or "", r.operator or "", tuple(r.formula or ())) for r in cf.rules))
            for cf in ws.conditional_formatting)),
        "the dropdowns": safe(lambda: sorted(
            (str(dv.sqref), dv.type or "", dv.formula1 or "", dv.formula2 or "")
            for dv in ws.data_validations.dataValidation)),
        "the tables": safe(lambda: sorted((t.name, t.ref) for t in ws.tables.values())),
        "the filter": safe(lambda: str(ws.auto_filter.ref or "")),
        "the print area": safe(lambda: str(ws.print_area or "")),
        "the sheet's state": safe(lambda: str(ws.sheet_state)),
        "the sheet's names": safe(lambda: sorted((k, str(v.attr_text)) for k, v in ws.defined_names.items())),
    }


def outside_changes(before: Path, after: Path, sheet: str, rng: str) -> str:
    """What changed outside *sheet*!*rng* between the two workbooks, in words
    ("cell C9 on Data"), or "" when nothing did. Every cell of every sheet is
    read back (formulas as written, never their results, which a change in
    the range may rightly move), with its look, link and note, and every
    setting :func:`_sheet_settings` names."""
    box = bounds(rng)
    a, _sa = _load(before)
    b, _sb = _load(after)
    try:
        if list(a.sheetnames) != list(b.sheetnames):
            return "the workbook's sheets"
        try:
            names_a = sorted((k, str(v.attr_text)) for k, v in a.defined_names.items())
            names_b = sorted((k, str(v.attr_text)) for k, v in b.defined_names.items())
        except Exception:  # noqa: BLE001
            names_a = names_b = []
        if names_a != names_b:
            return "the workbook's names"
        for title in a.sheetnames:
            wa, wb_ = a[title], b[title]
            sa, sb = _sheet_settings(wa), _sheet_settings(wb_)
            for what in sa:
                if sa[what] != sb[what]:
                    return f"{what} on {title}"
            keys = sorted(set(wa._cells) | set(wb_._cells))
            for r, c in keys:
                if title == sheet and box[0] <= c <= box[2] and box[1] <= r <= box[3]:
                    continue
                if _cell_state(wa.cell(r, c)) != _cell_state(wb_.cell(r, c)):
                    return f"cell {wa.cell(r, c).coordinate} on {title}"
        return ""
    finally:
        a.close()
        b.close()


def _sheet_titles(path: Path) -> "tuple[list[str], str]":
    """The worksheets' names (a chart sheet has no cells) and the one a
    change names by default (:func:`_pick`). Read-only: light."""
    from openpyxl import load_workbook

    wb = load_workbook(str(path), read_only=True)
    try:
        ws = _pick(wb, None)
        return [w.title for w in wb.worksheets], (ws.title if ws is not None else "")
    finally:
        wb.close()


def apply_scoped(
    source: Path, target: Path, edits: "list[dict[str, Any]]", scope_sheet: str, scope_range: str,
    *, lock: "str | None" = None,
) -> "dict[str, Any]":
    """Run ``excel_edit``'s *edits* on a copy of *source* and write it over
    *target* only when nothing outside *scope_sheet*!*scope_range* changed
    (:func:`outside_changes`) and no part of the file was lost
    (:func:`parts_lost`). Raises :class:`SheetRefused` with nothing written.
    Returns ``_apply_edits``' answer plus ``sheet`` and ``range``. The caller
    holds the file's lock. *lock*: :func:`sheet_lock`'s answer when the
    caller already has it (else it is worked out here). A workbook past
    :func:`too_big`'s bound is refused before it is loaded whole, and so is a
    range that names no sheet in a workbook of several (which sheet the user
    selected is never guessed)."""
    from ..tools.base import atomic_write_bytes
    from .excel_tools import _apply_edits

    rng = norm_range(scope_range)
    box = bounds(rng)
    if too_big(source):
        raise SheetRefused(TOO_BIG_SCOPED, code="locked")
    names, active = _sheet_titles(source)
    if not scope_sheet and len(names) > 1:
        raise SheetRefused(
            "this workbook has more than one sheet and the range names none, so nothing was changed. "
            "Give scope_range with the selected cells' sheet, as the selection gives it (like 'Sheet'!B2:D5)"
        )
    sheet = scope_sheet or active
    if sheet not in names:
        raise SheetRefused(f"this workbook has no sheet named {sheet!r} any more, so nothing was changed")
    if not edits:
        raise SheetRefused("there was nothing to change in the selected cells")
    for e in edits:
        on = str(e.get("sheet") or sheet)
        cell = str(e.get("cell") or "").strip()
        if on != sheet:
            raise SheetRefused(
                f"only the selected cells ({sheet}!{rng}) may change, and an edit names the sheet "
                f"{on!r}, so nothing was changed"
            )
        try:
            ok = _inside(cell, box)
        except SheetRefused:
            raise SheetRefused(f"an edit names {cell or 'no cell'}, which is not a cell, so nothing was changed") from None
        if not ok:
            raise SheetRefused(
                f"only the selected cells ({sheet}!{rng}) may change, and an edit names {cell}, "
                "outside them, so nothing was changed"
            )
    lock = sheet_lock(source) if lock is None else lock
    if lock:
        raise SheetRefused(lock + " Nothing was changed.", code="locked")
    with tempfile.TemporaryDirectory(prefix="ij-sheet-") as tmp:
        work = Path(tmp) / source.name
        shutil.copyfile(source, work)
        result = _apply_edits(work, sheet, [{**e, "sheet": sheet} for e in edits], [], None, rich_text=True)
        where = outside_changes(source, work, sheet, rng)
        if where:
            raise SheetRefused(
                f"the change would also have changed {where}, outside the selected cells "
                f"({sheet}!{rng}), so nothing was changed",
            )
        lost = parts_lost(source, work)
        if lost:
            raise SheetRefused(
                f"the change would have lost a part of the workbook this canvas cannot keep ({lost[0]}), "
                "so nothing was changed. Change it in Excel",
                code="locked",
            )
        atomic_write_bytes(target, work.read_bytes())
    return {**result, "sheet": sheet, "range": rng}


# ----------------------------------------------------------------- typing ---


_NUMBER_RX = re.compile(r"^-?(?:0|[1-9]\d{0,14}|[1-9]\d{0,2}(?:,\d{3}){1,4})(?:\.\d{1,15})?$")


def typed_edit(cell: str, text: str) -> "dict[str, Any]":
    """What the user typed into *cell* as one ``excel_edit`` edit: nothing
    clears it, ``=…`` is a formula, a plain number ("1,234.5") a number, and
    anything else the words as typed."""
    t = text.strip()
    if not t:
        return {"cell": cell, "value": None}
    if t.startswith("="):
        return {"cell": cell, "formula": t}
    if _NUMBER_RX.match(t):
        n = t.replace(",", "")
        return {"cell": cell, "value": float(n) if "." in n else int(n)}
    return {"cell": cell, "value": text}


def _cell_now(path: Path, sheet: str, cell: str) -> "tuple[str, str, list[str]]":
    """``(sheet title, what the cell holds as typed text, the reader's
    warnings)``: its formula, or its value; "" when empty. The warnings are
    :func:`sheet_lock`'s, so the workbook is loaded whole once for both."""
    wb, said = _load(path)
    try:
        if sheet not in [ws.title for ws in wb.worksheets]:
            raise SheetRefused(f"this workbook has no sheet named {sheet!r} any more, so nothing was saved", code="no_cell")
        v = wb[sheet][cell].value
    finally:
        wb.close()
    if v is None:
        return sheet, "", said
    if isinstance(v, bool):
        return sheet, "TRUE" if v else "FALSE", said
    text = getattr(v, "text", None) if not isinstance(v, str) and getattr(v, "text", None) is not None else v
    return sheet, str(text), said


def type_cell(
    engine: Any,
    home: "str | Path",
    path: "str | Path",
    *,
    sheet: str,
    cell: str,
    text: Any,
    base_sha256: str,
) -> "dict[str, Any]":
    """Save what the user typed into one cell on the sheet canvas, as a
    version made by them: ``{changed, path, sha256, version, words}``
    (``changed`` False, nothing written and no version, when the cell already
    holds *text*). Raises :class:`SheetRefused` with nothing written."""
    from . import versions
    from .user_edit import clean_typed

    p = Path(str(path))
    if not is_sheet_file(p):
        raise SheetRefused("The sheet canvas types into .xlsx and .xlsm workbooks.")
    raw = str(cell or "").strip()
    m = CELL_RX.match(raw)
    if not m:
        raise SheetRefused("That is not a cell of this sheet, so nothing was saved.", code="no_cell")
    cell = f"{m.group(1).upper()}{m.group(2)}"
    typed = clean_typed(text)
    if len(typed) > CELL_MAX_CHARS:
        raise SheetRefused(
            f"That is too long for one cell ({len(typed):,} characters; at most {CELL_MAX_CHARS:,}), "
            "so nothing was saved.",
            code="too_long",
        )
    base = str(base_sha256 or "").strip().lower()
    if not base:
        raise SheetRefused(NO_BASE, code="changed")
    with versions.file_lock(p):
        if versions.open_in_excel(p):
            raise SheetRefused(OPEN_IN_EXCEL, code="open_in_excel")
        if file_sha256(p) != base:
            raise SheetRefused(CHANGED, code="changed")
        if too_big(p):  # before the workbook is loaded whole
            raise SheetRefused(TOO_BIG_TYPED, code="locked")
        title, now, said = _cell_now(p, str(sheet or "") or _sheet_titles(p)[1], cell)
        if now == typed.strip() or (not typed.strip() and not now):
            return {"changed": False, "path": str(p), "sha256": base, "version": None, "words": ""}
        lock = sheet_lock(p, said)
        if lock:
            raise SheetRefused(lock, code="locked")
        if versions.keep_current(engine, home, p) is None:
            raise SheetRefused(KEEP_FAILED, code="refused")
        words = f"{'typed into' if typed.strip() else 'emptied'} cell {cell} on {title}"
        try:
            apply_scoped(p, p, [typed_edit(cell, typed)], title, cell, lock="")
        except SheetRefused as exc:
            if exc.code == "locked":
                raise
            raise SheetRefused(OUTSIDE if "outside the selected" in str(exc) else str(exc), code="refused") from exc
        data = p.read_bytes()
        kept = versions.record(engine, home, p, data, made_by="you", words=words)
    return {
        "changed": True,
        "path": str(p),
        "sha256": versions._sha(data),
        "version": versions.as_dict(kept) if kept is not None else None,
        "words": words,
    }


# ---------------------------------------------------------------- compare ---


def compare_read(path: "str | Path", max_lines: int, max_chars: int) -> "tuple[list[str], bool, str]":
    """A workbook line by line for the canvas's Compare: every cell that
    holds something, sheet by sheet in row order, as ``Data!B3: =B2*2`` (a
    formula as written) or ``Data!B2: 5``, and a cell's note as ``Note
    Data!B2: …``: ``(lines, cut, unread)``. ``unread`` marks the parts these
    lines leave out besides the look and the workbook's own bookkeeping (a
    picture, a chart), so "No words changed" is never said over them. A
    workbook past :func:`too_big`'s bound is read in the reader's read-only
    mode (light on the PC), which reads no notes: its notes' parts are then
    marked in ``unread`` instead."""
    from openpyxl import load_workbook

    p = Path(str(path))
    big = bool(too_big(p))
    wb = load_workbook(str(p), read_only=True) if big else _load(p)[0]
    lines: list[str] = []
    chars = 0
    cut = False
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for c in row:
                    v = c.value
                    note = None if big else c.comment
                    if v is None and note is None:
                        continue
                    if v is not None:
                        t = getattr(v, "text", None) if not isinstance(v, str) else v
                        shown = t if isinstance(t, str) else str(v)
                        line = f"{ws.title}!{c.coordinate}: {shown}".replace("\n", " ")
                        lines.append(line)
                        chars += len(line)
                    if note is not None:
                        lines.append(f"Note {ws.title}!{c.coordinate}: {note.text}".replace("\n", " "))
                    if len(lines) >= max_lines or chars >= max_chars:
                        cut = True
                        break
                if cut:
                    break
            if cut:
                break
    finally:
        wb.close()
    h = hashlib.sha256()
    try:
        with zipfile.ZipFile(p) as z:
            for name in sorted(z.namelist()):
                if _REWRITTEN.match(name) and not (big and name.startswith("xl/comments")):
                    continue
                h.update(name.encode("utf-8", "replace") + b"\0" + hashlib.sha256(z.read(name)).digest())
    except (OSError, zipfile.BadZipFile):
        h.update(b"unreadable")
    return lines[:max_lines], cut, "sheet:" + h.hexdigest()[:32]


__all__ = [
    "CHANGED",
    "OPEN_IN_EXCEL",
    "SHEET_SUFFIXES",
    "SheetRefused",
    "apply_scoped",
    "bounds",
    "compare_read",
    "is_sheet_file",
    "norm_range",
    "outside_changes",
    "parts_lost",
    "selected_cells",
    "sheet_lock",
    "sheet_view",
    "split_scope",
    "too_big",
    "type_cell",
    "typed_edit",
]
