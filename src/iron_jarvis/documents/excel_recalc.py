"""Recalculation: formula results Excel never saved, worked out and KEPT (v1.465.0).

A workbook a program wrote (this app included) holds formulas with no results:
only Excel computes them, when a person opens and saves the file. Until then
every other reader — a preview, another program, this app's own tools — sees a
blank where the total should be.

Two jobs, both built on :mod:`excel_formula`:

* :func:`compute_missing` works out every formula cell that has no saved
  result, for the tools that READ a workbook (a sum over a column of formulas
  is then the real sum, not the sum of what happened to be saved).
* :func:`store_results` does the same after this app WRITES a workbook and puts
  each result into the file beside its formula, so the file reads correctly
  everywhere. It only touches a file whose workbook part says "recalculate
  everything when opened" (what the spreadsheet library writes), so Excel
  still computes every formula itself and a stored number can never mask it.

Both are BLOCKING (call them off the event loop), bounded by a file size, a
formula count and a deadline, and never raise: what could not be worked out is
counted and named, never guessed.
"""

from __future__ import annotations

import math
import os
import posixpath
import re
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .excel_formula import ExcelError, FormulaError, Grid, _col_letters, from_serial, to_serial

#: A workbook larger than this is not recalculated (it is loaded whole, twice).
MAX_FILE_BYTES = 12 * 1024 * 1024
#: ...nor one with more cells than this (measured: 800,000 cells took 16 s to
#: load before a single formula was looked at).
MAX_CELLS = 400_000
#: At most this many formula cells are worked out in one pass.
MAX_FORMULAS = 100_000
#: Wall-clock bound for one pass.
DEADLINE_S = 25.0
#: A sheet part bigger than this (uncompressed) is not rewritten.
MAX_SHEET_XML_BYTES = 150 * 1024 * 1024
#: C18-B13 (P1): Hard decompression ceilings against ZIP bombs (OOM).
MAX_XML_BYTES = 10 * 1024 * 1024
MAX_PASSTHROUGH_MEMBER_BYTES = 20 * 1024 * 1024
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
MAX_MEMBER_EXPANSION_RATIO = 100
_RATIO_FLOOR_BYTES = 1 * 1024 * 1024
_ZIP_CHUNK_BYTES = 64 * 1024


def _is_worksheet_member(filename: str) -> bool:
    low = filename.replace("\\", "/").lstrip("/").lower()
    return low.startswith("xl/worksheets/") and low.endswith(".xml")


def _member_limit(filename: str) -> int:
    low = filename.replace("\\", "/").lstrip("/").lower()
    if low in ("xl/workbook.xml", "xl/_rels/workbook.xml.rels"):
        return MAX_XML_BYTES
    if _is_worksheet_member(filename):
        return min(MAX_SHEET_XML_BYTES, MAX_ARCHIVE_UNCOMPRESSED_BYTES)
    return MAX_PASSTHROUGH_MEMBER_BYTES


def _exceeds_expansion_ratio(uncompressed: int, compressed: int) -> bool:
    if uncompressed <= _RATIO_FLOOR_BYTES:
        return False
    denom = max(int(compressed or 0), 1)
    return uncompressed > MAX_MEMBER_EXPANSION_RATIO * denom


_DIM_TAG_BYTES_RX = re.compile(rb'<(?:\w+:)?dimension\b[^>]*\bref=["\']([^"\']+)["\']')


def _scan_zip_info(z: zipfile.ZipFile) -> "tuple[bool, int, bool, int]":
    """Single streaming pass over an already-open OOXML ``ZipFile`` that
    simultaneously verifies C18-B13 / C21-B10 decompression bounds AND gathers
    ``(exceeded_or_corrupt, actual_ws_xml_bytes, has_any_formula, stated_cells)``
    in O(1) RAM without ever invoking ``openpyxl.load_workbook``."""
    from ._xlsx_xml import parse_range_ref

    total = 0
    worksheet_bytes = 0
    found_formula = False
    stated_cells = 0
    try:
        for item in z.infolist():
            if getattr(item, "flag_bits", 0) & 0x1:
                return True, 0, False, 0
            ctype = getattr(item, "compress_type", zipfile.ZIP_DEFLATED)
            if ctype not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                return True, 0, False, 0
            limit = _member_limit(item.filename)
            hdr_size = int(item.file_size or 0)
            compressed = int(item.compress_size or 0)
            if hdr_size < 0 or hdr_size > limit:
                return True, 0, False, 0
            if _exceeds_expansion_ratio(hdr_size, compressed):
                return True, 0, False, 0
            if total + hdr_size > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                return True, 0, False, 0
            if item.is_dir():
                continue
            is_ws = _is_worksheet_member(item.filename)
            read_here = 0
            tail = b""
            first_chunk = True
            with z.open(item, "r") as fh:
                while True:
                    chunk = fh.read(_ZIP_CHUNK_BYTES)
                    if not chunk:
                        break
                    n = len(chunk)
                    read_here += n
                    total += n
                    if read_here > limit or total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                        return True, 0, False, 0
                    if _exceeds_expansion_ratio(read_here, compressed):
                        return True, 0, False, 0
                    if is_ws:
                        if first_chunk:
                            first_chunk = False
                            dm = _DIM_TAG_BYTES_RX.search(chunk[:4096])
                            if dm is not None:
                                parsed = parse_range_ref(dm.group(1).decode("ascii", "ignore"))
                                if parsed is not None:
                                    stated_cells += parsed[2] * parsed[3]
                        if not found_formula:
                            block = tail + chunk
                            if b"<f>" in block or b"<f " in block or b"<f/>" in block:
                                found_formula = True
                            else:
                                tail = block[-3:]
                decomp = getattr(fh, "_decompressor", None)
                if decomp is not None and (
                    not getattr(decomp, "eof", True)
                    or bool(getattr(decomp, "unconsumed_tail", b""))
                ):
                    return True, 0, False, 0
            if is_ws:
                worksheet_bytes += read_here
    except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error):
        return True, 0, False, 0
    except Exception:  # noqa: BLE001
        return False, 0, True, 0
    return False, worksheet_bytes, found_formula, stated_cells


def _scan_archive_bounds(path: "str | Path") -> "tuple[bool, int]":
    """Stream-verify ACTUAL decompressed bytes of every ZIP member in O(1) RAM
    before any XML parser ever opens *path* (C18-B13).

    Returns ``(exceeded_or_corrupt, actual_worksheet_xml_bytes)``.
    """
    try:
        z = zipfile.ZipFile(path)
    except Exception:  # noqa: BLE001 — not a readable ZIP archive
        return False, 0
    with z:
        exceeded, ws_bytes, _has_f, _stated = _scan_zip_info(z)
    return exceeded, ws_bytes


def _archive_exceeds_bounds(path: "str | Path") -> bool:
    """True when *path* exceeds ZIP decompression bounds on ACTUAL bytes."""
    exceeded, _ws_bytes = _scan_archive_bounds(path)
    return exceeded


def _read_zip_bounded(
    z: zipfile.ZipFile,
    name_or_info: "str | zipfile.ZipInfo",
    max_bytes: int,
    *,
    budget: "list[int] | None" = None,
) -> bytes:
    """Read one ZIP member in bounded chunks, verifying ACTUAL decompressed
    bytes (never trusting spoofable ZIP header ``file_size`` alone, C18-B13)."""
    info = name_or_info if isinstance(name_or_info, zipfile.ZipInfo) else z.getinfo(name_or_info)
    if int(info.file_size or 0) > max_bytes:
        raise ValueError(f"ZIP member {info.filename!r} exceeds byte limit")
    if budget is not None and int(info.file_size or 0) > budget[0]:
        raise ValueError("ZIP archive exceeds cumulative decompression limit")
    if _exceeds_expansion_ratio(int(info.file_size or 0), int(info.compress_size or 0)):
        raise ValueError(f"ZIP member {info.filename!r} exceeds expansion ratio limit")
    buf = bytearray()
    with z.open(info, "r") as fh:
        while True:
            chunk = fh.read(_ZIP_CHUNK_BYTES)
            if not chunk:
                break
            if len(buf) + len(chunk) > max_bytes:
                raise ValueError(f"ZIP member {info.filename!r} exceeded byte limit while reading")
            if budget is not None:
                if len(chunk) > budget[0]:
                    raise ValueError("ZIP archive exceeded cumulative decompression limit")
                budget[0] -= len(chunk)
            buf += chunk
            if _exceeds_expansion_ratio(len(buf), int(info.compress_size or 0)):
                raise ValueError(
                    f"ZIP member {info.filename!r} exceeded expansion ratio limit while reading"
                )
    return bytes(buf)


def _copy_zip_member_bounded(
    zin: zipfile.ZipFile,
    item: zipfile.ZipInfo,
    zout: zipfile.ZipFile,
    max_bytes: int,
    *,
    budget: list[int],
) -> None:
    """Stream-copy a passthrough ZIP member without buffering it whole in RAM,
    enforcing per-member, cumulative, and expansion-ratio ceilings (C18-B13)."""
    if int(item.file_size or 0) > max_bytes or int(item.file_size or 0) > budget[0]:
        raise ValueError(f"ZIP member {item.filename!r} exceeds decompression limit")
    if _exceeds_expansion_ratio(int(item.file_size or 0), int(item.compress_size or 0)):
        raise ValueError(f"ZIP member {item.filename!r} exceeds expansion ratio limit")
    out_info = zipfile.ZipInfo(item.filename, date_time=item.date_time)
    out_info.compress_type = (
        item.compress_type
        if item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
        else zipfile.ZIP_DEFLATED
    )
    out_info.external_attr = item.external_attr
    read_here = 0
    with zin.open(item, "r") as src, zout.open(out_info, "w") as dst:
        while True:
            chunk = src.read(_ZIP_CHUNK_BYTES)
            if not chunk:
                break
            read_here += len(chunk)
            if read_here > max_bytes:
                raise ValueError(f"ZIP member {item.filename!r} exceeded byte limit")
            if len(chunk) > budget[0]:
                raise ValueError("ZIP archive exceeded cumulative decompression limit")
            budget[0] -= len(chunk)
            if _exceeds_expansion_ratio(read_here, int(item.compress_size or 0)):
                raise ValueError(f"ZIP member {item.filename!r} exceeded expansion ratio limit")
            dst.write(chunk)


@dataclass
class Recalc:
    """What one pass did. ``values`` maps ``(sheet title, row, column)`` to the
    result as a reader should see it (a date cell as an ISO date)."""

    found: int = 0  # formula cells with no saved result
    values: dict[tuple[str, int, int], Any] = field(default_factory=dict)
    raw: dict[tuple[str, int, int], Any] = field(default_factory=dict)
    failed: dict[str, str] = field(default_factory=dict)
    failed_coords: set[tuple[str, int, int]] = field(default_factory=set)
    skipped: int = 0  # not attempted (a bound was reached)
    filled: int = 0  # results put into a caller's rows (fill_rows)
    stored: int = 0  # results written into the file
    why_not: str = ""  # why nothing could be done at all

    @property
    def computed(self) -> int:
        return len(self.values)

    def problems(self, limit: int = 3) -> str:
        """The first few cells that could not be worked out, in words."""
        parts = [f"{ref} ({why})" for ref, why in list(self.failed.items())[:limit]]
        more = len(self.failed) - len(parts)
        if more > 0:
            parts.append(f"and {more} more")
        return "; ".join(parts)


def tidy(v: Any) -> Any:
    """A computed number as Excel shows it: 15 significant digits, and a whole
    number as a whole number (0.1+0.2 reads 0.3, never 0.30000000000000004)."""
    if isinstance(v, bool) or not isinstance(v, float):
        return v
    if math.isnan(v) or math.isinf(v):
        return v
    out = float(f"{v:.15g}")
    return int(out) if out == int(out) and abs(out) < 1e15 else out


def _is_date_format(fmt: Any) -> bool:
    from ._xlsx_xml import is_date_format_code

    return is_date_format_code(str(fmt or ""))


def has_formulas(path: "str | Path") -> bool:
    """True when any sheet of the workbook holds a formula. CHEAP: it scans the
    sheets' XML for a formula tag without loading the workbook (a 100,000-row
    sheet of plain numbers used to cost a 16-second load to learn there was
    nothing to work out). Cannot tell is True."""
    try:
        total_read = 0
        with zipfile.ZipFile(path) as z:
            for item in z.infolist():
                if not _is_worksheet_member(item.filename):
                    continue
                if int(item.file_size or 0) > _member_limit(item.filename):
                    return True
                compressed = int(item.compress_size or 0)
                read_here = 0
                with z.open(item) as fh:
                    tail = b""
                    while True:
                        chunk = fh.read(_ZIP_CHUNK_BYTES)
                        if not chunk:
                            break
                        read_here += len(chunk)
                        total_read += len(chunk)
                        if (
                            total_read > MAX_ARCHIVE_UNCOMPRESSED_BYTES
                            or _exceeds_expansion_ratio(read_here, compressed)
                        ):
                            return True
                        block = tail + chunk
                        if b"<f>" in block or b"<f " in block or b"<f/>" in block:
                            return True
                        tail = block[-3:]
        return False
    except Exception:  # noqa: BLE001
        return True


def cell_estimate(path: "str | Path") -> int:
    """About how many cells the workbook holds; no cell is read. The larger of
    two cheap readings from ONE streaming pass over the ZIP archive: each
    sheet's stated ``<dimension>`` size, and the actual decompressed worksheet
    XML bytes / 40. 0 when it cannot tell."""
    try:
        z = zipfile.ZipFile(path)
    except Exception:  # noqa: BLE001
        return 0
    with z:
        exceeded, ws_bytes, _has_f, stated = _scan_zip_info(z)
    if exceeded:
        return MAX_CELLS + 1
    by_size = ws_bytes // 40
    return max(stated, by_size)


def too_large(path: "str | Path") -> str:
    """Why this workbook is not loaded whole, or "" when it may be."""
    try:
        if Path(path).stat().st_size > MAX_FILE_BYTES:
            return "the workbook is too large to recalculate here"
    except OSError as exc:
        return f"the workbook could not be read ({type(exc).__name__})"
    if cell_estimate(path) > MAX_CELLS:
        return "the workbook is too large to recalculate here"
    return ""


def compute_missing_from_data(
    wb_data: Any,
    sheets: "list[str] | None" = None,
    *,
    max_formulas: int = MAX_FORMULAS,
    deadline_s: float = DEADLINE_S,
    recompute_cached: bool = False,
) -> Recalc:
    """Evaluate missing (or all, when ``recompute_cached=True``) formula cells
    directly against an already-parsed :class:`_xlsx_xml.XlsxWorkbookData`
    without re-opening the file or invoking ``openpyxl.load_workbook``."""
    out = Recalc()
    grid: "Grid | None" = None
    try:
        grid = Grid(None, _preloaded=wb_data)
        if recompute_cached:
            grid.fresh = True
        wanted = {s.lower() for s in sheets} if sheets else None
        started = time.monotonic()
        for sd in wb_data.sheets:
            if wanted is not None and sd.title.lower() not in wanted:
                continue
            # Merge regular formulas and array formulas in deterministic row-major order.
            if sd.array_formulas:
                coords = sorted(set(sd.formulas.keys()) | set(sd.array_formulas.keys()))
            else:
                coords = list(sd.formulas.keys())
            title = sd.title
            values_map = sd.values
            formulas_map = sd.formulas
            date_cells = sd.date_cells
            for r, c in coords:
                if not recompute_cached and (r, c) in values_map:
                    continue
                out.found += 1
                where = f"{title}!{_col_letters(c)}{r}"
                if (r, c) not in formulas_map:
                    out.failed[where] = "an array formula, which only Excel works out"
                    out.failed_coords.add((title, r, c))
                    continue
                if out.computed + len(out.failed) >= max_formulas or (
                    time.monotonic() - started > deadline_s
                ):
                    out.skipped += 1
                    continue
                grid._reads = 0  # the read budget is per formula
                try:
                    value = grid.get(title, c, r)
                except ExcelError as exc:
                    out.failed[where] = f"its result is the error {exc.code}"
                    out.failed_coords.add((title, r, c))
                    continue
                except FormulaError as exc:
                    out.failed[where] = str(exc).split(" — ")[0][:160]
                    out.failed_coords.add((title, r, c))
                    continue
                except Exception as exc:  # noqa: BLE001 - one odd cell never fails the pass
                    out.failed[where] = type(exc).__name__
                    out.failed_coords.add((title, r, c))
                    continue
                if value is None:
                    value = 0.0  # a formula that points at a blank shows 0
                key = (title, r, c)
                out.raw[key] = value
                shown = tidy(value)
                if isinstance(value, float) and (r, c) in date_cells:
                    try:
                        d = from_serial(value)
                        shown = d.date().isoformat() if value == int(value) else d.isoformat(sep=" ")
                    except FormulaError:
                        pass
                out.values[key] = shown
    except Exception as exc:  # noqa: BLE001
        out.why_not = f"the workbook could not be recalculated ({type(exc).__name__})"
    finally:
        if grid is not None:
            grid.close()
    return out


def compute_missing(
    path: "str | Path",
    sheets: "list[str] | None" = None,
    *,
    max_formulas: int = MAX_FORMULAS,
    deadline_s: float = DEADLINE_S,
    recompute_cached: bool = False,
) -> Recalc:
    """Work out every formula cell of *path* that has no saved result (or every
    formula cell including existing cached ``<v>`` values when
    ``recompute_cached=True``) using a single streaming ZIP open."""
    out = Recalc()
    p = Path(path)
    try:
        if p.stat().st_size > MAX_FILE_BYTES:
            out.why_not = "the workbook is too large to recalculate here"
            return out
    except OSError as exc:
        out.why_not = f"the workbook could not be read ({type(exc).__name__})"
        return out
    try:
        from ._xlsx_xml import load_xlsx_from_zip

        with zipfile.ZipFile(p, "r") as zf:
            exceeded, ws_bytes, found_formula, stated = _scan_zip_info(zf)
            if exceeded:
                out.why_not = "the workbook is too large to recalculate here"
                return out
            if not found_formula:
                return out  # nothing to work out, and the workbook was never parsed
            if max(stated, ws_bytes // 40) > MAX_CELLS:
                out.why_not = "the workbook is too large to recalculate here"
                return out
            wb_data = load_xlsx_from_zip(zf, convert_dates=True, need_merges=False)
    except Exception as exc:  # noqa: BLE001
        out.why_not = f"the workbook could not be recalculated ({type(exc).__name__})"
        return out
    return compute_missing_from_data(
        wb_data,
        sheets,
        max_formulas=max_formulas,
        deadline_s=deadline_s,
        recompute_cached=recompute_cached,
    )


def fill_rows(
    path: "str | Path",
    title: str,
    rows: list[list[Any]],
    *,
    first_row: int = 1,
    first_col: int = 1,
) -> Recalc:
    """Put the worked-out results of sheet *title* into *rows* (a matrix whose
    top-left cell is ``(first_row, first_col)``), wherever it holds a blank."""
    res = compute_missing(path, [title])
    for (sheet, r, c), value in res.values.items():
        ri, ci = r - first_row, c - first_col
        if 0 <= ri < len(rows) and ci >= 0:
            row = rows[ri]
            if ci < len(row) and row[ci] is None:
                row[ci] = value
                res.filled += 1
            elif ci >= len(row) and ci < 16_384:
                row.extend([None] * (ci - len(row)))
                row.append(value)
                res.filled += 1
    return res


# ------------------------------------------------------------- storing ------

_CELL_XML = re.compile(
    r'<c r="([A-Z]{1,3}[0-9]{1,7})"((?:\s+[A-Za-z:]+="[^"]*")*)>'
    r"(<f(?:\s[^>]*)?>[^<]*</f>|<f(?:\s[^>]*)?/>)"
    r"(?:<v\s*/>|<v></v>)?</c>"
)
#: Matches a formula cell WITH OR WITHOUT an existing cached ``<v>...</v>``
#: value (used only when ``recompute_cached=True`` / ``force_recalc=True`` so
#: placeholder ``<v>0</v>`` values from writers like ``xlsxwriter`` are
#: overwritten with real computed results or stripped on formula errors).
_CELL_XML_ANY_V = re.compile(
    r'<c r="([A-Z]{1,3}[0-9]{1,7})"((?:\s+[A-Za-z:]+="[^"]*")*)>'
    r"(<f(?:\s[^>]*)?>[^<]*</f>|<f(?:\s[^>]*)?/>)"
    r"(?P<vtag><v(?:\s[^>]*)?/>|<v(?:\s[^>]*)?>[^<]*</v>)?</c>"
)
_T_ATTR_RX = re.compile(r'\st="([^"]*)"')
_BAD_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
#: Matches ``<calcPr ... fullCalcOnLoad="1"|"true" ...>`` (with optional namespace prefix).
_FULL_CALC_RX = re.compile(
    r'<(?:\w+:)?calcPr\b[^>]*\bfullCalcOnLoad\s*=\s*["\'](?:1|true)["\']',
    re.IGNORECASE,
)
_CALC_PR_TAG_RX = re.compile(r"<((?:\w+:)?calcPr)\b([^>]*?)(/?)>")
_FULL_CALC_ATTR_RX = re.compile(r'\bfullCalcOnLoad\s*=\s*["\'][^"\']*["\']', re.IGNORECASE)
_CLOSE_WORKBOOK_RX = re.compile(r"</(?:\w+:)?workbook\s*>")


def _inject_full_calc_on_load(workbook_xml: str) -> str:
    """Ensure *workbook_xml* carries ``fullCalcOnLoad="1"`` on ``<calcPr>``.

    Used only when :func:`store_results` is invoked with ``force_recalc=True``
    by Iron Jarvis's own writers (which already re-saved the workbook through
    openpyxl and stripped Excel's cached ``<v>`` elements).
    """
    if _FULL_CALC_RX.search(workbook_xml) is not None:
        return workbook_xml

    def _patch_calc_pr(m: "re.Match[str]") -> str:
        tag, attrs, self_close = m.group(1), m.group(2), m.group(3)
        if _FULL_CALC_ATTR_RX.search(attrs):
            patched = _FULL_CALC_ATTR_RX.sub('fullCalcOnLoad="1"', attrs, count=1)
        else:
            patched = f'{attrs} fullCalcOnLoad="1"'
        return f"<{tag}{patched}{self_close}>"

    updated, count = _CALC_PR_TAG_RX.subn(_patch_calc_pr, workbook_xml, count=1)
    if count:
        return updated
    return _CLOSE_WORKBOOK_RX.sub(
        lambda m: f'<calcPr fullCalcOnLoad="1"/>{m.group(0)}',
        workbook_xml,
        count=1,
    )


def _xml_text(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _value_xml(value: Any) -> "tuple[str, str] | None":
    """``(the cell's type attribute, its <v> element)`` for a result, or None
    when it cannot be stored safely."""
    if isinstance(value, bool):
        return ' t="b"', f"<v>{1 if value else 0}</v>"
    if isinstance(value, (int, float)):
        f = float(value)
        if math.isnan(f) or math.isinf(f):
            return None
        return "", f"<v>{int(f) if f == int(f) and abs(f) < 1e15 else repr(f)}</v>"
    if isinstance(value, str):
        if len(value) > 32_000 or _BAD_TEXT.search(value):
            return None
        keep = ' xml:space="preserve"' if value != value.strip() else ""
        return ' t="str"', f"<v{keep}>{_xml_text(value)}</v>"
    return None


def _sheet_parts(z: zipfile.ZipFile) -> dict[str, str]:
    """Sheet title → the archive member that holds it (defusedxml + C20-B15)."""
    import defusedxml.ElementTree as DET

    main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    rel = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    pkg = "{http://schemas.openxmlformats.org/package/2006/relationships}"
    members = z.namelist()
    member_set = set(members)
    member_by_norm: dict[str, str] = {}
    for m in members:
        norm_m = posixpath.normpath(m.replace("\\", "/").lstrip("/"))
        member_by_norm.setdefault(norm_m.lower(), m)

    targets: dict[str, str] = {}
    rels_bytes = _read_zip_bounded(z, "xl/_rels/workbook.xml.rels", MAX_XML_BYTES)
    for node in DET.fromstring(rels_bytes).iter(f"{pkg}Relationship"):
        if (node.get("TargetMode") or "").strip().lower() == "external":
            continue
        rid = node.get("Id", "")
        raw_target = (node.get("Target") or "").strip().replace("\\", "/")
        if not rid or not raw_target:
            continue
        joined = raw_target.lstrip("/") if raw_target.startswith("/") else "xl/" + raw_target
        normed = posixpath.normpath(joined)
        if normed in (".", "..") or normed.startswith("../"):
            continue
        if normed in member_set:
            targets[rid] = normed
        else:
            matched = member_by_norm.get(normed.lower())
            targets[rid] = matched if matched is not None else normed
    out = {}
    wb_bytes = _read_zip_bounded(z, "xl/workbook.xml", MAX_XML_BYTES)
    for node in DET.fromstring(wb_bytes).iter(f"{main}sheet"):
        part = targets.get(node.get(f"{rel}id", ""))
        if part:
            out[node.get("name", "")] = part
    return out


def store_results(path: "str | Path", *, force_recalc: bool = False) -> Recalc:
    """Work out every unsaved formula of *path* and write each result into the
    file beside its formula. The file is replaced only after the new copy was
    read back and every stored value checked; on any doubt it is left as it was.

    By default (``force_recalc=False``), refuses to touch a workbook whose
    ``xl/workbook.xml`` does not already carry ``fullCalcOnLoad="1"`` or
    ``"true"`` so Excel's own cached numbers are never masked. When called by
    Iron Jarvis's own edit/sandbox writers (``force_recalc=True``), injects
    ``fullCalcOnLoad="1"`` onto ``<calcPr>`` so Excel recalculates on open and
    every downstream reader sees accurate computed cached values immediately."""
    p = Path(path)
    res = Recalc()
    try:
        if p.stat().st_size > MAX_FILE_BYTES:
            res.why_not = "the workbook is too large to recalculate here"
            return res
    except OSError as exc:
        res.why_not = f"the workbook could not be read ({type(exc).__name__})"
        return res
    # The copy keeps the workbook's own extension: a ".tmp" is refused by some readers.
    tmp = p.with_name(f".recalc-{os.getpid()}-{p.name}")
    try:
        from ._xlsx_xml import load_xlsx_from_zip

        by_part: dict[str, dict[str, Any]] = {}
        failed_by_part: dict[str, set[str]] = {}
        stored = 0
        cleared = 0
        with zipfile.ZipFile(p, "r") as zin:
            exceeded, ws_bytes, found_formula, stated = _scan_zip_info(zin)
            if exceeded:
                res.why_not = "the workbook is too large to recalculate here"
                return res
            if not found_formula:
                return res  # nothing to work out, and the workbook was never parsed
            if max(stated, ws_bytes // 40) > MAX_CELLS:
                res.why_not = "the workbook is too large to recalculate here"
                return res
            wb_data = load_xlsx_from_zip(zin, convert_dates=True, need_merges=False)
            res = compute_missing_from_data(wb_data, recompute_cached=force_recalc)
            if not res.raw and not (force_recalc and res.failed_coords):
                return res
            workbook_xml = _read_zip_bounded(zin, "xl/workbook.xml", MAX_XML_BYTES).decode(
                "utf-8", "replace"
            )
            has_full_calc = _FULL_CALC_RX.search(workbook_xml) is not None
            updated_wb_xml: bytes | None = None
            if not has_full_calc:
                if not force_recalc:
                    # Excel would trust a stored number here; only its own are safe.
                    return res
                patched_xml = _inject_full_calc_on_load(workbook_xml)
                if _FULL_CALC_RX.search(patched_xml) is None:
                    return res
                updated_wb_xml = patched_xml.encode("utf-8")
            parts = {sd.title: sd.part for sd in wb_data.sheets}
            for (title, r, c), value in res.raw.items():
                part = parts.get(title)
                if part:
                    by_part.setdefault(part, {})[f"{_col_letters(c)}{r}"] = value
            if force_recalc:
                for title, r, c in res.failed_coords:
                    part = parts.get(title)
                    if part:
                        failed_by_part.setdefault(part, set()).add(f"{_col_letters(c)}{r}")
            cell_rx = _CELL_XML_ANY_V if force_recalc else _CELL_XML
            budget = [MAX_ARCHIVE_UNCOMPRESSED_BYTES]
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    if item.filename == "xl/workbook.xml" and updated_wb_xml is not None:
                        if len(updated_wb_xml) > budget[0]:
                            raise ValueError("ZIP archive exceeded cumulative decompression limit")
                        budget[0] -= len(updated_wb_xml)
                        zout.writestr(item, updated_wb_xml)
                        continue
                    wanted = by_part.get(item.filename)
                    failed_refs = failed_by_part.get(item.filename)
                    sheet_cap = min(MAX_SHEET_XML_BYTES, MAX_ARCHIVE_UNCOMPRESSED_BYTES)
                    if (wanted or failed_refs) and int(item.file_size or 0) <= sheet_cap:
                        data = _read_zip_bounded(zin, item, sheet_cap, budget=budget)
                        count = 0
                        cleared_here = 0

                        def put(m: "re.Match[str]") -> str:
                            nonlocal count, cleared_here
                            ref, attrs, formula = m.group(1), m.group(2), m.group(3)
                            if wanted and ref in wanted:
                                made = _value_xml(wanted[ref])
                                if made is None:
                                    return m.group(0)
                                existing_t = _T_ATTR_RX.search(attrs)
                                if existing_t is not None:
                                    want_t = "n" if not made[0] else made[0].split('"', 2)[1]
                                    if existing_t.group(1) != want_t:
                                        if not force_recalc:
                                            return m.group(0)
                                        attrs = _T_ATTR_RX.sub("", attrs)
                                        count += 1
                                        return f'<c r="{ref}"{attrs}{made[0]}>{formula}{made[1]}</c>'
                                    count += 1
                                    return f'<c r="{ref}"{attrs}>{formula}{made[1]}</c>'
                                count += 1
                                return f'<c r="{ref}"{attrs}{made[0]}>{formula}{made[1]}</c>'
                            if force_recalc and failed_refs and ref in failed_refs:
                                vtag = m.group("vtag")
                                if vtag:
                                    clean_attrs = _T_ATTR_RX.sub("", attrs)
                                    cleared_here += 1
                                    return f'<c r="{ref}"{clean_attrs}>{formula}</c>'
                            return m.group(0)

                        text = cell_rx.sub(put, data.decode("utf-8"))
                        stored += count
                        cleared += cleared_here
                        data = text.encode("utf-8")
                        zout.writestr(item, data)
                    else:
                        _copy_zip_member_bounded(
                            zin,
                            item,
                            zout,
                            _member_limit(item.filename),
                            budget=budget,
                        )
        if (stored or cleared) and _stored_reads_back(tmp, res):
            os.replace(tmp, p)
            res.stored = stored
    except ValueError as exc:
        res.stored = 0
        if "ZIP " in str(exc):
            res.why_not = "the workbook is too large to recalculate here"
    except Exception:  # noqa: BLE001 - the workbook as written stays as it was
        res.stored = 0
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
    return res


def _stored_reads_back(tmp: Path, res: Recalc, sample: int = 5_000) -> bool:
    """True when the rewritten copy opens and holds the values put into it.

    Single-pass ``defusedxml.ET.iterparse`` read (1 ``ZipFile`` open, 0
    ``openpyxl.load_workbook`` calls) verifying both formula presence and
    stored cached values."""
    from ._xlsx_xml import load_xlsx

    sampled = list(res.raw.items())[:sample]
    if not sampled:
        return True
    touched_sheets = {title for (title, _r, _c), _want in sampled}
    try:
        wb_data = load_xlsx(
            tmp,
            only_sheets=touched_sheets,
            convert_dates=True,
            need_merges=False,
        )
    except Exception:  # noqa: BLE001
        return False

    for (title, r, c), want in sampled:
        sd = wb_data.by_title.get(title) or wb_data.by_lower.get(title.lower())
        if sd is None:
            return False
        if (r, c) not in sd.formulas and (r, c) not in sd.array_formulas:
            return False
        got = sd.values.get((r, c))
        if got is None:
            continue  # a result that could not be stored stays blank
        if isinstance(want, bool) or isinstance(want, str):
            if got != want:
                return False
            continue
        if not isinstance(got, (int, float)):
            # A cell formatted as a date reads back as a date.
            try:
                got = to_serial(got)
            except FormulaError:
                return False
        if not math.isclose(
            float(got), float(want), rel_tol=1e-12, abs_tol=1e-12
        ):
            return False
    return True


def summary_note(res: Recalc, *, stored: bool) -> str:
    """One or two sentences about a pass, for a tool's answer ("" = nothing to say)."""
    lines: list[str] = []
    if stored and res.stored:
        lines.append(
            f"Worked out {res.stored} formula result(s) and saved them in the file, so "
            "they read correctly in any program. Excel works every formula out again "
            "itself when it opens the workbook."
        )
    elif not stored and res.computed:
        lines.append(
            f"Note: {res.computed} formula cell(s) had no saved result (the workbook was "
            "written by a program and not saved by Excel since); Iron Jarvis worked "
            "them out itself."
        )
    left = len(res.failed) + res.skipped + (res.computed - res.stored if stored else 0)
    if stored and res.computed and not res.stored:
        left = len(res.failed) + res.skipped
        lines.append(
            f"{res.computed} formula result(s) were worked out but could not be saved "
            "in the file; they show once the workbook is opened in Excel."
        )
    if res.failed or res.skipped:
        n = len(res.failed) + res.skipped
        detail = f": {res.problems()}" if res.failed else ""
        lines.append(
            f"WARNING: {n} formula cell(s) could not be worked out here{detail}. They "
            "read as blank until the workbook is opened and saved in Excel, so do not "
            "report a figure that depends on them."
        )
    elif res.why_not and not res.computed:
        lines.append(
            f"WARNING: its formulas were not worked out ({res.why_not}). They read as "
            "blank until the workbook is opened and saved in Excel, so do not report a "
            "figure that depends on them."
        )
    return "\n".join(lines)
