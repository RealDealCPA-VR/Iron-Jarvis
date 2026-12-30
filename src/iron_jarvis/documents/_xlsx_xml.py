"""Single-pass streaming OOXML (.xlsx/.xlsm) reader using ``defusedxml``.

Replaces redundant full-DOM ``openpyxl.load_workbook`` passes (``data_only=True``
plus ``data_only=False``) across :mod:`excel_formula`, :mod:`excel_recalc`,
:mod:`readers`, and :mod:`excel_tools` with ONE streaming
``defusedxml.ElementTree.iterparse`` pass per worksheet.

Security & correctness guarantees:

* All XML parsing uses ``defusedxml.ElementTree`` (DTD / entity expansion / XXE
  blocked by default; never bare ``xml.etree.ElementTree`` on untrusted XML).
* OOXML relationship targets are normalized identically to C20-B15: backslashes
  converted to ``/``, leading ``/`` anchored at archive root, ``posixpath.normpath``
  applied, ``TargetMode="External"`` and package-root escapes (``..``) rejected,
  with case-insensitive member fallback.
* Supports shared strings (ignoring ``<rPh>`` phonetic runs), inline strings
  (``t="inlineStr"``), formula string/bool/error/numeric/date results, shared
  formulas (``<f t="shared" si="..."/>``) with relative reference translation,
  array/dataTable formulas, 1900 & 1904 date systems, built-in + custom Excel
  date number formats, defined names, and ``<mergeCells>``.
"""

from __future__ import annotations

import datetime as _dt
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import defusedxml.ElementTree as DET

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

_TAG_SI = f"{{{_NS_MAIN}}}si"
_TAG_T = f"{{{_NS_MAIN}}}t"
_TAG_RPH = f"{{{_NS_MAIN}}}rPh"
_TAG_ROW = f"{{{_NS_MAIN}}}row"
_TAG_C = f"{{{_NS_MAIN}}}c"
_TAG_F = f"{{{_NS_MAIN}}}f"
_TAG_V = f"{{{_NS_MAIN}}}v"
_TAG_IS = f"{{{_NS_MAIN}}}is"
_TAG_DIM = f"{{{_NS_MAIN}}}dimension"
_TAG_MERGE_CELL = f"{{{_NS_MAIN}}}mergeCell"
_TAG_SHEET = f"{{{_NS_MAIN}}}sheet"
_TAG_WB_PR = f"{{{_NS_MAIN}}}workbookPr"
_TAG_WB_VIEW = f"{{{_NS_MAIN}}}workbookView"
_TAG_DEF_NAME = f"{{{_NS_MAIN}}}definedName"
_TAG_CALC_PR = f"{{{_NS_MAIN}}}calcPr"
_TAG_NUM_FMT = f"{{{_NS_MAIN}}}numFmt"
_TAG_CELL_XFS = f"{{{_NS_MAIN}}}cellXfs"
_TAG_XF = f"{{{_NS_MAIN}}}xf"
_TAG_PKG_REL = f"{{{_NS_PKG_REL}}}Relationship"
_ATTR_REL_ID = f"{{{_NS_REL}}}id"

#: Hard per-member ceiling for workbook / rels / styles / sharedStrings XML.
MAX_META_XML_BYTES = 20 * 1024 * 1024
#: Maximum cells expanded from one merged range (guards pathological merges).
MAX_MERGE_CELLS = 10_000
#: Excel worksheet bounds.
_MAX_EXCEL_ROW = 1_048_576
_MAX_EXCEL_COL = 16_384

_WINDOWS_EPOCH = _dt.datetime(1899, 12, 30)
_MAC_EPOCH = _dt.datetime(1904, 1, 1)
_SECS_PER_DAY = 86_400

#: Built-in ECMA-376 date/time format IDs matching openpyxl's BUILTIN_FORMATS.
_BUILTIN_DATE_FORMATS: dict[int, str] = {
    14: "mm-dd-yy",
    15: "d-mmm-yy",
    16: "d-mmm",
    17: "mmm-yy",
    18: "h:mm AM/PM",
    19: "h:mm:ss AM/PM",
    20: "h:mm",
    21: "h:mm:ss",
    22: "m/d/yy h:mm",
    45: "mm:ss",
    46: "[h]:mm:ss",
    47: "mmss.0",
}

_DATE_STRIP_RX = re.compile(r'".*?"|\[(?!hh?\]|mm?\]|ss?\])[^\]]*\]')
_DATE_TOKEN_RX = re.compile(r"(?<![_\\])[dmhysDMHYS]")
_TIMEDELTA_RX = re.compile(r"\[(?:hh?|mm?|ss?)\]", re.IGNORECASE)

_SHARED_REF_RX = re.compile(
    r'"(?:[^"]|"")*"'
    r"|'(?:[^']|'')*'"
    r"|(?<![A-Za-z0-9_.$])(\$?)([A-Za-z]{1,3})(\$?)([0-9]{1,7})(?![A-Za-z0-9_(])"
    r"|(?<![A-Za-z0-9_.$])(\$?)([A-Za-z]{1,3}):(\$?)([A-Za-z]{1,3})(?![A-Za-z0-9_(])"
)
_DEST_RX = re.compile(
    r"^(?:'((?:[^']|'')+)'|([^'!,\[\]]+))!(\$?[A-Za-z]{1,3}\$?[0-9]{1,7}(?::\$?[A-Za-z]{1,3}\$?[0-9]{1,7})?)$"
)


def is_date_format_code(fmt: str | None) -> bool:
    """True when an Excel number format code represents a date or time."""
    if not fmt:
        return False
    first = str(fmt).split(";")[0]
    cleaned = _DATE_STRIP_RX.sub("", first)
    return _DATE_TOKEN_RX.search(cleaned) is not None


def _is_timedelta_format(fmt: str | None) -> bool:
    if not fmt:
        return False
    first = str(fmt).split(";")[0]
    return _TIMEDELTA_RX.search(first) is not None


def excel_serial_to_datetime(
    value: float,
    *,
    date1904: bool = False,
    is_timedelta: bool = False,
) -> Any:
    """Convert an Excel date serial to ``datetime`` / ``time`` / ``timedelta``
    matching ``openpyxl.utils.datetime.from_excel``."""
    try:
        if is_timedelta:
            td = _dt.timedelta(days=value)
            if td.microseconds:
                td = _dt.timedelta(
                    seconds=td.total_seconds() // 1,
                    microseconds=round(td.microseconds, -3),
                )
            return td
        day, fraction = divmod(value, 1)
        diff = _dt.timedelta(milliseconds=round(fraction * _SECS_PER_DAY * 1000))
        if 0 <= value < 1 and diff.days == 0:
            total_s = int(diff.seconds)
            h, rem = divmod(total_s, 3600)
            m, s = divmod(rem, 60)
            return _dt.time(h, m, s, diff.microseconds)
        epoch = _MAC_EPOCH if date1904 else _WINDOWS_EPOCH
        if not date1904 and 0 < value < 60:
            day += 1
        return epoch + _dt.timedelta(days=day) + diff
    except (OverflowError, ValueError):
        return value


def col_to_index(letters: str) -> int:
    n = 0
    for ch in letters:
        o = ord(ch)
        if 65 <= o <= 90:
            n = n * 26 + (o - 64)
        elif 97 <= o <= 122:
            n = n * 26 + (o - 96)
        else:
            return 0
    return n


def index_to_col(n: int) -> str:
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


_COL_CACHE: dict[str, int] = {
    chr(65 + i): i + 1 for i in range(26)
}
for _i in range(26):
    for _j in range(26):
        _COL_CACHE[chr(65 + _i) + chr(65 + _j)] = (_i + 1) * 26 + (_j + 1)


def parse_cell_ref(ref: str) -> tuple[int, int]:
    """Parse ``"AB12"`` -> ``(row=12, col=28)``; returns ``(0, 0)`` if invalid."""
    # Fast path for standard un-dollar-ed refs like "A1", "D872", "AA12"
    if len(ref) >= 2 and ref[0] >= "A":
        ch1 = ref[1]
        if "0" <= ch1 <= "9":
            c = _COL_CACHE.get(ref[0])
            if c is not None:
                try:
                    return int(ref[1:]), c
                except ValueError:
                    pass
        elif len(ref) >= 3 and "0" <= ref[2] <= "9":
            c = _COL_CACHE.get(ref[:2])
            if c is not None:
                try:
                    return int(ref[2:]), c
                except ValueError:
                    pass
    col = 0
    i = 0
    n = len(ref)
    while i < n:
        ch = ref[i]
        o = ord(ch)
        if 65 <= o <= 90:
            col = col * 26 + (o - 64)
            i += 1
        elif 97 <= o <= 122:
            col = col * 26 + (o - 96)
            i += 1
        elif ch == "$":
            i += 1
        else:
            break
    if col <= 0 or i >= n:
        return 0, 0
    row_s = ref[i:].lstrip("$")
    if not row_s.isdigit():
        return 0, 0
    return int(row_s), col


def parse_range_ref(ref: str) -> tuple[int, int, int, int] | None:
    """Parse ``"A1:D10"`` or ``"B3"`` -> ``(r1, c1, r2, c2)`` (1-based)."""
    s = (ref or "").strip()
    if not s:
        return None
    if ":" in s:
        a, _, b = s.partition(":")
        r1, c1 = parse_cell_ref(a)
        r2, c2 = parse_cell_ref(b)
    else:
        r1, c1 = parse_cell_ref(s)
        r2, c2 = r1, c1
    if r1 <= 0 or c1 <= 0 or r2 <= 0 or c2 <= 0:
        return None
    return (min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2))


def translate_shared_formula(formula: str, dr: int, dc: int) -> str:
    """Translate a master shared formula (without leading ``=``) by ``(dr, dc)``."""
    if dr == 0 and dc == 0:
        return formula

    def _shift(m: re.Match[str]) -> str:
        # Cell ref match (groups 1..4)
        if m.group(2) is not None:
            col_abs, col_s, row_abs, row_s = m.group(1), m.group(2), m.group(3), m.group(4)
            c = col_to_index(col_s)
            r = int(row_s)
            if not col_abs:
                c += dc
            if not row_abs:
                r += dr
            if not (1 <= c <= _MAX_EXCEL_COL and 1 <= r <= _MAX_EXCEL_ROW):
                return "#REF!"
            return f"{col_abs}{index_to_col(c)}{row_abs}{r}"
        # Column range match (groups 5..8), e.g. B:D
        if m.group(6) is not None:
            ca1, cs1, ca2, cs2 = m.group(5), m.group(6), m.group(7), m.group(8)
            c1 = col_to_index(cs1) + (0 if ca1 else dc)
            c2 = col_to_index(cs2) + (0 if ca2 else dc)
            if not (1 <= c1 <= _MAX_EXCEL_COL and 1 <= c2 <= _MAX_EXCEL_COL):
                return "#REF!"
            return f"{ca1}{index_to_col(c1)}:{ca2}{index_to_col(c2)}"
        # Quoted string literal or sheet name — keep untouched.
        return m.group(0)

    return _SHARED_REF_RX.sub(_shift, formula)


@dataclass
class XlsxSheetData:
    """Parsed data for one worksheet from a single XML stream pass."""

    title: str
    part: str
    state: str = "visible"
    values: dict[tuple[int, int], Any] = field(default_factory=dict)
    formulas: dict[tuple[int, int], str] = field(default_factory=dict)
    array_formulas: dict[tuple[int, int], tuple[str, str]] = field(default_factory=dict)
    number_formats: dict[tuple[int, int], str] = field(default_factory=dict)
    date_cells: set[tuple[int, int]] = field(default_factory=set)
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)
    max_row: int = 0
    max_col: int = 0
    stated_rows: int = 0
    stated_cols: int = 0


@dataclass
class XlsxWorkbookData:
    """Parsed workbook metadata and worksheet data."""

    sheets: list[XlsxSheetData]
    by_title: dict[str, XlsxSheetData]
    by_lower: dict[str, XlsxSheetData]
    sheetnames: list[str]
    active: str
    date1904: bool = False
    full_calc_on_load: bool = False
    defined_names: dict[str, list[tuple[str, str]]] = field(default_factory=dict)


def _member_lookup(zf: zipfile.ZipFile) -> tuple[set[str], dict[str, str]]:
    members = zf.namelist()
    member_set = set(members)
    member_by_norm: dict[str, str] = {}
    for m in members:
        norm_m = posixpath.normpath(m.replace("\\", "/").lstrip("/"))
        member_by_norm.setdefault(norm_m.lower(), m)
    return member_set, member_by_norm


def _resolve_member(
    raw_target: str,
    member_set: set[str],
    member_by_norm: dict[str, str],
    base_dir: str = "xl",
) -> str | None:
    cleaned = (raw_target or "").strip().replace("\\", "/")
    if not cleaned:
        return None
    joined = cleaned.lstrip("/") if cleaned.startswith("/") else f"{base_dir}/{cleaned}"
    normed = posixpath.normpath(joined)
    if normed in (".", "..") or normed.startswith("../"):
        return None
    if normed in member_set:
        return normed
    return member_by_norm.get(normed.lower())


def _read_member_limited(
    zf: zipfile.ZipFile,
    name: str,
    max_bytes: int = MAX_META_XML_BYTES,
) -> bytes:
    info = zf.getinfo(name)
    buf = bytearray()
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            if len(buf) + len(chunk) > max_bytes:
                raise ValueError(f"OOXML member {name!r} exceeds safe byte limit")
            buf += chunk
    return bytes(buf)


def resolve_sheet_parts(
    zf: zipfile.ZipFile,
    *,
    max_xml_bytes: int = 10 * 1024 * 1024,
) -> dict[str, str]:
    """Map worksheet title -> normalized archive member name using ``defusedxml``.

    Preserves C20-B15 hardening (backslashes, relative ``./`` & ``../xl/``,
    mixed-case members, external target exclusion, package-root escape guard).
    """
    member_set, member_by_norm = _member_lookup(zf)
    rels_name = _resolve_member("_rels/workbook.xml.rels", member_set, member_by_norm)
    wb_name = _resolve_member("workbook.xml", member_set, member_by_norm)
    if not rels_name or not wb_name:
        return {}

    targets: dict[str, str] = {}
    rels_bytes = _read_member_limited(zf, rels_name, max_xml_bytes)
    for node in DET.fromstring(rels_bytes).iter(_TAG_PKG_REL):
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

    out: dict[str, str] = {}
    wb_bytes = _read_member_limited(zf, wb_name, max_xml_bytes)
    for node in DET.fromstring(wb_bytes).iter(_TAG_SHEET):
        part = targets.get(node.get(_ATTR_REL_ID, ""))
        if part:
            out[node.get("name", "")] = part
    return out


def _parse_workbook_meta(
    zf: zipfile.ZipFile,
    member_set: set[str],
    member_by_norm: dict[str, str],
) -> tuple[
    list[tuple[str, str, str]],
    int,
    bool,
    bool,
    dict[str, list[tuple[str, str]]],
    str | None,
    str | None,
]:
    """Parse ``xl/workbook.xml`` + ``xl/_rels/workbook.xml.rels`` in one shot."""
    rels_name = _resolve_member("_rels/workbook.xml.rels", member_set, member_by_norm)
    wb_name = _resolve_member("workbook.xml", member_set, member_by_norm)
    if not wb_name:
        raise ValueError("workbook archive is missing xl/workbook.xml")

    rel_targets: dict[str, str] = {}
    shared_strings_part: str | None = None
    styles_part: str | None = None
    if rels_name:
        rels_root = DET.fromstring(_read_member_limited(zf, rels_name))
        for node in rels_root.iter(_TAG_PKG_REL):
            if (node.get("TargetMode") or "").strip().lower() == "external":
                continue
            rid = node.get("Id", "")
            raw_target = node.get("Target") or ""
            resolved = _resolve_member(raw_target, member_set, member_by_norm)
            if not resolved:
                continue
            if rid:
                rel_targets[rid] = resolved
            rtype = (node.get("Type") or "").lower()
            if rtype.endswith("/sharedstrings"):
                shared_strings_part = resolved
            elif rtype.endswith("/styles"):
                styles_part = resolved

    if shared_strings_part is None:
        shared_strings_part = _resolve_member("sharedStrings.xml", member_set, member_by_norm)
    if styles_part is None:
        styles_part = _resolve_member("styles.xml", member_set, member_by_norm)

    wb_root = DET.fromstring(_read_member_limited(zf, wb_name))
    date1904 = False
    for pr in wb_root.iter(_TAG_WB_PR):
        v = (pr.get("date1904") or "").strip().lower()
        if v in ("1", "true"):
            date1904 = True

    active_tab = 0
    for view in wb_root.iter(_TAG_WB_VIEW):
        tab_s = view.get("activeTab")
        if tab_s and tab_s.isdigit():
            active_tab = int(tab_s)
            break

    full_calc_on_load = False
    for cpr in wb_root.iter(_TAG_CALC_PR):
        v = (cpr.get("fullCalcOnLoad") or "").strip().lower()
        if v in ("1", "true"):
            full_calc_on_load = True

    sheet_entries: list[tuple[str, str, str]] = []
    for node in wb_root.iter(_TAG_SHEET):
        title = node.get("name", "")
        rid = node.get(_ATTR_REL_ID, "")
        state = node.get("state") or "visible"
        part = rel_targets.get(rid, "")
        if part and part in member_set:
            sheet_entries.append((title, part, state))

    defined_names: dict[str, list[tuple[str, str]]] = {}
    for dn in wb_root.iter(_TAG_DEF_NAME):
        name = (dn.get("name") or "").strip()
        text = (dn.text or "").strip()
        if not name or not text:
            continue
        dests = _parse_defined_destinations(text)
        if dests:
            defined_names.setdefault(name.lower(), []).extend(dests)

    return (
        sheet_entries,
        active_tab,
        date1904,
        full_calc_on_load,
        defined_names,
        shared_strings_part,
        styles_part,
    )


def _parse_defined_destinations(attr_text: str) -> list[tuple[str, str]]:
    """Extract ``[(sheet_title, coord_without_dollars), ...]`` from a defined name."""
    out: list[tuple[str, str]] = []
    # Split top-level commas outside single quotes.
    parts: list[str] = []
    cur: list[str] = []
    in_sq = False
    for ch in attr_text:
        if ch == "'":
            in_sq = not in_sq
            cur.append(ch)
        elif ch == "," and not in_sq:
            parts.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if cur:
        parts.append("".join(cur).strip())
    for part in parts:
        cleaned_part = part.lstrip("=").strip()
        m = _DEST_RX.match(cleaned_part)
        if not m:
            continue
        title = (m.group(1).replace("''", "'") if m.group(1) is not None else m.group(2)) or ""
        coord = m.group(3).replace("$", "")
        if title and coord:
            out.append((title, coord))
    return out


def _collect_text_skip_rph(elem: Any) -> str:
    """Collect ``<t>`` text inside ``<si>`` or ``<is>``, ignoring ``<rPh>``."""
    parts: list[str] = []
    stack: list[Any] = [elem]
    while stack:
        node = stack.pop()
        tag = node.tag
        if tag == _TAG_RPH:
            continue
        if tag == _TAG_T:
            if node.text:
                parts.append(node.text)
            continue
        children = list(node)
        if children:
            stack.extend(reversed(children))
    return "".join(parts)


def _parse_shared_strings(zf: zipfile.ZipFile, part: str | None) -> list[str]:
    if not part:
        return []
    strings: list[str] = []
    with zf.open(part, "r") as fh:
        for _event, elem in DET.iterparse(fh, events=("end",)):
            if elem.tag == _TAG_SI:
                strings.append(_collect_text_skip_rph(elem))
                elem.clear()
    return strings


def _parse_styles(
    zf: zipfile.ZipFile,
    part: str | None,
) -> tuple[list[str], list[bool], list[bool]]:
    """Return ``(xf_format_code, xf_is_date, xf_is_timedelta)`` indexed by style ``s``."""
    if not part:
        return [], [], []
    custom: dict[int, str] = {}
    xf_fmts: list[str] = []
    xf_is_date: list[bool] = []
    xf_is_td: list[bool] = []
    root = DET.fromstring(_read_member_limited(zf, part))
    for nf in root.iter(_TAG_NUM_FMT):
        nid_s = nf.get("numFmtId")
        code = nf.get("formatCode") or ""
        if nid_s and nid_s.isdigit():
            custom[int(nid_s)] = code
    cell_xfs = root.find(f".//{_TAG_CELL_XFS}")
    if cell_xfs is not None:
        for xf in cell_xfs.findall(_TAG_XF):
            nid_s = xf.get("numFmtId") or "0"
            nid = int(nid_s) if nid_s.isdigit() else 0
            code = custom.get(nid) or _BUILTIN_DATE_FORMATS.get(nid, "")
            is_d = (nid in _BUILTIN_DATE_FORMATS) or is_date_format_code(code)
            is_td = is_d and _is_timedelta_format(code)
            xf_fmts.append(code)
            xf_is_date.append(is_d)
            xf_is_td.append(is_td)
    return xf_fmts, xf_is_date, xf_is_td


def _parse_number_str(raw: str) -> int | float | None:
    s = raw.strip()
    if not s:
        return None
    try:
        if "." not in s and "e" not in s and "E" not in s:
            return int(s)
        return float(s)
    except ValueError:
        return None


def _parse_worksheet(
    zf: zipfile.ZipFile,
    title: str,
    part: str,
    state: str,
    shared_strings: list[str],
    xf_fmts: list[str],
    xf_is_date: list[bool],
    xf_is_td: list[bool],
    *,
    date1904: bool,
    convert_dates: bool = True,
    need_merges: bool = True,
) -> XlsxSheetData:
    values: dict[tuple[int, int], Any] = {}
    formulas: dict[tuple[int, int], str] = {}
    array_formulas: dict[tuple[int, int], tuple[str, str]] = {}
    number_formats: dict[tuple[int, int], str] = {}
    date_cells: set[tuple[int, int]] = set()
    merges: list[tuple[int, int, int, int]] = []
    shared_masters: dict[str, tuple[int, int, str]] = {}
    deferred_shared: list[tuple[int, int, str]] = []

    max_row = 0
    max_col = 0
    stated_rows = 0
    stated_cols = 0
    last_row_num = 0
    cur_col = 0
    pending_rless: list[tuple[int, dict[str, Any]]] = []
    n_xf = len(xf_is_date)
    n_ss = len(shared_strings)

    def _store_cell(
        r: int,
        c: int,
        s_attr: str | None,
        ctype: str,
        f_info: tuple[str, str | None, str | None, str | None] | None,
        v_present: bool,
        vtext: str | None,
        inline_text: str | None,
    ) -> None:
        nonlocal max_row, max_col
        if r > max_row:
            max_row = r
        if c > max_col:
            max_col = c
        key = (r, c)
        is_date = False
        is_td = False
        if s_attr and s_attr.isdigit():
            s_idx = int(s_attr)
            if 0 <= s_idx < n_xf:
                fmt = xf_fmts[s_idx]
                if fmt:
                    number_formats[key] = fmt
                if xf_is_date[s_idx]:
                    is_date = True
                    is_td = xf_is_td[s_idx]
                    date_cells.add(key)

        if f_info is not None:
            ftype, ftext, fref, fsi = f_info
            if ftype in ("array", "datatable"):
                aref = fref or f"{index_to_col(c)}{r}"
                atext = f"={ftext}" if ftext else "(a data table)"
                array_formulas[key] = (aref, atext)
            elif ftype == "shared":
                if ftext is not None and ftext != "":
                    if fsi is not None:
                        shared_masters[fsi] = (r, c, ftext)
                    formulas[key] = "=" + ftext
                elif fsi is not None:
                    master = shared_masters.get(fsi)
                    if master is not None:
                        mr, mc, mtext = master
                        formulas[key] = "=" + translate_shared_formula(mtext, r - mr, c - mc)
                    else:
                        deferred_shared.append((r, c, fsi))
            elif ftext is not None and ftext != "":
                formulas[key] = "=" + ftext

        if ctype == "inlineStr":
            if inline_text is not None:
                values[key] = inline_text
        elif v_present:
            if ctype == "s":
                if vtext is not None and vtext.strip().isdigit():
                    idx = int(vtext.strip())
                    if 0 <= idx < n_ss:
                        values[key] = shared_strings[idx]
            elif ctype == "str":
                values[key] = vtext if vtext is not None else ""
            elif ctype == "b":
                if vtext is not None:
                    values[key] = vtext.strip() in ("1", "true", "TRUE")
            elif ctype == "e":
                if vtext is not None:
                    values[key] = vtext
            elif ctype == "d":
                if vtext:
                    try:
                        values[key] = _dt.datetime.fromisoformat(vtext.replace("Z", "+00:00"))
                    except ValueError:
                        values[key] = vtext
            else:  # numeric ("n" or omitted)
                if vtext is not None:
                    num = _parse_number_str(vtext)
                    if num is not None:
                        if is_date and convert_dates:
                            values[key] = excel_serial_to_datetime(
                                float(num), date1904=date1904, is_timedelta=is_td
                            )
                        else:
                            values[key] = num

    with zf.open(part, "r") as fh:
        for _event, elem in DET.iterparse(fh, events=("end",)):
            tag = elem.tag
            if tag == _TAG_C:
                attrib = elem.attrib
                ref = attrib.get("r")
                s_attr = attrib.get("s")
                ctype = attrib.get("t") or "n"
                f_info = None
                v_present = False
                vtext = None
                inline_text = None
                for child in elem:
                    ctag = child.tag
                    if ctag == _TAG_V:
                        v_present = True
                        vtext = child.text
                    elif ctag == _TAG_F:
                        ca = child.attrib
                        f_info = (
                            (ca.get("t") or "").strip().lower(),
                            child.text,
                            ca.get("ref"),
                            ca.get("si"),
                        )
                    elif ctag == _TAG_IS:
                        inline_text = _collect_text_skip_rph(child)

                if ref:
                    r, c = parse_cell_ref(ref)
                    if r > 0 and c > 0:
                        cur_col = c
                        _store_cell(r, c, s_attr, ctype, f_info, v_present, vtext, inline_text)
                else:
                    cur_col += 1
                    pending_rless.append(
                        (
                            cur_col,
                            {
                                "s": s_attr,
                                "t": ctype,
                                "f": f_info,
                                "vp": v_present,
                                "vt": vtext,
                                "it": inline_text,
                            },
                        )
                    )
                elem.clear()
            elif tag == _TAG_ROW:
                r_attr = elem.attrib.get("r")
                row_num = int(r_attr) if (r_attr and r_attr.isdigit()) else (last_row_num + 1)
                last_row_num = row_num
                if pending_rless:
                    for col_idx, info in pending_rless:
                        _store_cell(
                            row_num,
                            col_idx,
                            info["s"],
                            info["t"],
                            info["f"],
                            info["vp"],
                            info["vt"],
                            info["it"],
                        )
                    pending_rless.clear()
                cur_col = 0
                elem.clear()
            elif tag == _TAG_DIM:
                dim_ref = elem.attrib.get("ref") or ""
                parsed = parse_range_ref(dim_ref)
                if parsed is not None:
                    stated_rows = max(stated_rows, parsed[2])
                    stated_cols = max(stated_cols, parsed[3])
                elem.clear()
            elif tag == _TAG_MERGE_CELL:
                if need_merges:
                    mref = elem.attrib.get("ref") or ""
                    parsed = parse_range_ref(mref)
                    if parsed is not None:
                        merges.append(parsed)
                elem.clear()

    for r, c, si in deferred_shared:
        master = shared_masters.get(si)
        if master is not None:
            mr, mc, mtext = master
            formulas[(r, c)] = "=" + translate_shared_formula(mtext, r - mr, c - mc)

    return XlsxSheetData(
        title=title,
        part=part,
        state=state,
        values=values,
        formulas=formulas,
        array_formulas=array_formulas,
        number_formats=number_formats,
        date_cells=date_cells,
        merges=merges,
        max_row=max_row,
        max_col=max_col,
        stated_rows=stated_rows,
        stated_cols=stated_cols,
    )


def load_xlsx_from_zip(
    zf: zipfile.ZipFile,
    *,
    only_sheets: set[str] | None = None,
    sheet_selector: str | int | None = None,
    convert_dates: bool = True,
    need_merges: bool = True,
) -> XlsxWorkbookData:
    """Parse an already-open OOXML ``ZipFile`` in one streaming pass per sheet."""
    member_set, member_by_norm = _member_lookup(zf)
    (
        sheet_entries,
        active_tab,
        date1904,
        full_calc_on_load,
        defined_names,
        ss_part,
        styles_part,
    ) = _parse_workbook_meta(zf, member_set, member_by_norm)

    all_names = [t for t, _p, _s in sheet_entries]
    if sheet_selector is not None:
        selected_titles: set[str] | None = None
        if isinstance(sheet_selector, int) or (
            isinstance(sheet_selector, str)
            and sheet_selector.strip().lstrip("-").isdigit()
        ):
            idx = int(sheet_selector)
            if 0 <= idx < len(all_names):
                selected_titles = {all_names[idx]}
        if selected_titles is None and isinstance(sheet_selector, str) and sheet_selector in all_names:
            selected_titles = {sheet_selector}
        if selected_titles is None:
            raise ValueError(
                f"sheet {sheet_selector!r} not found — available sheets: {', '.join(all_names)}"
            )
    elif only_sheets is not None:
        want_low = {s.lower() for s in only_sheets}
        selected_titles = {t for t in all_names if t.lower() in want_low}
    else:
        selected_titles = None

    shared_strings = _parse_shared_strings(zf, ss_part)
    xf_fmts, xf_is_date, xf_is_td = _parse_styles(zf, styles_part)

    sheets: list[XlsxSheetData] = []
    by_title: dict[str, XlsxSheetData] = {}
    by_lower: dict[str, XlsxSheetData] = {}
    for title, part, state in sheet_entries:
        if selected_titles is not None and title not in selected_titles:
            continue
        sd = _parse_worksheet(
            zf,
            title,
            part,
            state,
            shared_strings,
            xf_fmts,
            xf_is_date,
            xf_is_td,
            date1904=date1904,
            convert_dates=convert_dates,
            need_merges=need_merges,
        )
        sheets.append(sd)
        by_title[title] = sd
        by_lower[title.lower()] = sd

    active = all_names[active_tab] if 0 <= active_tab < len(all_names) else (all_names[0] if all_names else "")
    return XlsxWorkbookData(
        sheets=sheets,
        by_title=by_title,
        by_lower=by_lower,
        sheetnames=all_names,
        active=active,
        date1904=date1904,
        full_calc_on_load=full_calc_on_load,
        defined_names=defined_names,
    )


def load_xlsx(
    path: str | Path,
    *,
    only_sheets: set[str] | None = None,
    sheet_selector: str | int | None = None,
    convert_dates: bool = True,
    need_merges: bool = True,
    check_zip: Callable[[zipfile.ZipFile], None] | None = None,
) -> XlsxWorkbookData:
    """Open *path* ONCE, optionally run *check_zip(zf)* on that same open
    ``ZipFile``, and parse in a single streaming pass."""
    with zipfile.ZipFile(path, "r") as zf:
        if check_zip is not None:
            check_zip(zf)
        return load_xlsx_from_zip(
            zf,
            only_sheets=only_sheets,
            sheet_selector=sheet_selector,
            convert_dates=convert_dates,
            need_merges=need_merges,
        )


def read_sheet_merges(
    path: str | Path,
    sheet_title: str | None = None,
    *,
    check_zip: Callable[[zipfile.ZipFile], None] | None = None,
) -> list[tuple[int, int, int, int]]:
    """Fast streaming read of ONLY ``<mergeCell>`` ranges for one worksheet."""
    merges: list[tuple[int, int, int, int]] = []
    with zipfile.ZipFile(path, "r") as zf:
        if check_zip is not None:
            check_zip(zf)
        member_set, member_by_norm = _member_lookup(zf)
        sheet_entries, active_tab, *_ = _parse_workbook_meta(zf, member_set, member_by_norm)
        if not sheet_entries:
            return merges
        target_part: str | None = None
        if sheet_title is None:
            idx = active_tab if 0 <= active_tab < len(sheet_entries) else 0
            target_part = sheet_entries[idx][1]
        else:
            for title, part, _state in sheet_entries:
                if title == sheet_title or title.lower() == sheet_title.lower():
                    target_part = part
                    break
        if not target_part:
            return merges
        with zf.open(target_part, "r") as fh:
            for _event, elem in DET.iterparse(fh, events=("end",)):
                if elem.tag == _TAG_MERGE_CELL:
                    parsed = parse_range_ref(elem.get("ref") or "")
                    if parsed is not None:
                        merges.append(parsed)
                elem.clear()
    return merges


def stated_cell_count_from_zip(zf: zipfile.ZipFile) -> int:
    """Sum of ``max_row * max_col`` across every worksheet's ``<dimension>``
    tag, stopping early per sheet as soon as ``<sheetData>`` begins (O(1) bytes
    per sheet, zero openpyxl open)."""
    total = 0
    parts = resolve_sheet_parts(zf)
    seen: set[str] = set()
    tag_sheet_data = f"{{{_NS_MAIN}}}sheetData"
    for part in parts.values():
        if part in seen:
            continue
        seen.add(part)
        try:
            with zf.open(part, "r") as fh:
                for event, elem in DET.iterparse(fh, events=("start",)):
                    if elem.tag == _TAG_DIM:
                        parsed = parse_range_ref(elem.get("ref") or "")
                        if parsed is not None:
                            total += parsed[2] * parsed[3]
                        break
                    if elem.tag == tag_sheet_data:
                        break
        except Exception:  # noqa: BLE001
            continue
    return total
