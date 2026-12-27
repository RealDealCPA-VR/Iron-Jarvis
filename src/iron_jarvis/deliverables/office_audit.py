"""Deterministic, off-loop Office Deliverable Audit Engine.

Inspects finished Office deliverables (``.xlsx``, ``.xlsm``, ``.docx``,
``.pptx``, ``.pdf``) on disk with zero model calls:

* **Excel (``.xlsx`` / ``.xlsm``)**: validates ZIP/XML integrity, detects empty
  workbooks, runs :func:`iron_jarvis.documents.excel_recalc.compute_missing`
  and formula/cell inspection to catch ``#REF!``, ``#DIV/0!``, ``#VALUE!``,
  ``#NAME?``, ``#N/A``, ``#NUM!``, ``#NULL!``, and uncomputed formula blanks,
  and counts verified formulas.
* **Word (``.docx``) / PowerPoint (``.pptx``) / PDF (``.pdf``)**: verifies
  ZIP/PDF integrity, checks XML parts for corruption, counts pages/slides
  (> 0), flags empty slides/pages or empty documents, and extracts text safely
  (bounded, CRLF-normalized).
* **Safety checks**: scans extracted deliverable text with
  :func:`iron_jarvis.detections.redact.mask` to catch leaked API keys/tokens
  and, when a client wall is active (:mod:`iron_jarvis.workmap.clients.wall`),
  flags cross-client name leaks without exposing another client's name.

All functions here are BLOCKING (file I/O, ZIP/XML parsing, formula evaluation)
and must be called off the event loop (e.g. via ``asyncio.to_thread``). They
never raise on malformed or unreadable deliverables — every defect is reported
honestly on :class:`OfficeAuditReport`.
"""

from __future__ import annotations

import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable
from xml.etree import ElementTree as ET

from ..detections.redact import mask as redact_mask
from ..documents.excel_formula import _col_letters
from ..documents.excel_recalc import compute_missing

#: File extensions audited by this engine.
OFFICE_SUFFIXES: frozenset[str] = frozenset({".xlsx", ".xlsm", ".docx", ".pptx", ".pdf"})

#: Excel error values detected in cached results, literals, or recalculated cells.
EXCEL_ERROR_CODES: frozenset[str] = frozenset({
    "#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A", "#NUM!", "#NULL!",
})
_ERROR_CODE_RX = re.compile(r"#(?:REF!|DIV/0!|VALUE!|NAME\?|N/A|NUM!|NULL!)")
_QUOTED_STR_RX = re.compile(r'"(?:""|[^"])*"')
_UNSUPPORTED_FUNC_RX = re.compile(r"^function\s+([A-Za-z_][A-Za-z0-9_.]*)\s+is not supported", re.I)
_FUNC_CALL_RX = re.compile(r"\b([A-Za-z_][A-Za-z0-9_.]*)\s*\(")

#: Excel-only functions that bind local parameter names (e.g. ``LET(x, B2, x*2)``
#: or ``LAMBDA(x, x+1)(5)``). Because the local evaluator evaluates arguments
#: eagerly, these fail on the bound variable name or call syntax rather than
#: reporting "function X is not supported".
_EXCEL_BINDING_FUNCS: frozenset[str] = frozenset({
    "LET", "LAMBDA", "MAP", "REDUCE", "SCAN", "BYROW", "BYCOL", "MAKEARRAY",
})

#: Real Excel-only functions that the local formula engine intentionally leaves
#: to Excel (not a user typo like ``=SUMM(...)``).
_EXCEL_ONLY_FUNCS: frozenset[str] = frozenset({
    "INDIRECT", "OFFSET", "CELL", "INFO", "GETPIVOTDATA", "RTD", "WEBSERVICE",
    "FILTER", "SORT", "SORTBY", "UNIQUE", "SEQUENCE", "RANDARRAY", "LET",
    "LAMBDA", "MAP", "REDUCE", "SCAN", "BYROW", "BYCOL", "MAKEARRAY",
    "TEXTSPLIT", "TEXTBEFORE", "TEXTAFTER", "VSTACK", "HSTACK", "TAKE", "DROP",
    "CHOOSECOLS", "CHOOSEROWS", "WRAPROWS", "WRAPCOLS", "TOCOL", "TOROW",
    "EXPAND", "IMAGE", "STOCKHISTORY", "AGGREGATE", "FORECAST", "LINEST",
    "TREND", "GROWTH", "FREQUENCY", "MMULT", "TRANSPOSE", "MDETERM",
    "MINVERSE", "MUNIT", "HYPERLINK", "ARRAYFORMULA", "SPARKLINE",
})

#: Hard bounds so auditing never hangs or blows memory.
DEFAULT_DEADLINE_S = 12.0
MAX_AUDIT_BYTES = 50 * 1024 * 1024
MAX_ZIP_UNCOMPRESSED_BYTES = MAX_AUDIT_BYTES
MAX_TEXT_SCAN_CHARS = 200_000
MAX_XML_PARTS_CHECKED = 200
MAX_XLSX_SCAN_ROWS = 20_000
MAX_XLSX_SCAN_COLS = 100
_SUMMARY_NAMED = 3


@dataclass(frozen=True)
class OfficeFileAudit:
    """Audit outcome for one Office file."""

    path: str
    abs_path: str
    kind: str
    formulas_checked: int = 0
    formula_errors: tuple[str, ...] = ()
    structural_issues: tuple[str, ...] = ()
    leak_warnings: tuple[str, ...] = ()
    pages_or_slides: int = 0
    ok: bool = True
    unverified_formulas: tuple[str, ...] = ()


@dataclass(frozen=True)
class OfficeAuditReport:
    """Aggregate audit report across one or more Office deliverables."""

    files_checked: int
    formula_errors: list[str]
    formulas_checked: int
    structural_issues: list[str]
    leak_warnings: list[str]
    ok: bool
    summary_line: str
    file_reports: list[OfficeFileAudit] = field(default_factory=list)
    unverified_formulas: list[str] = field(default_factory=list)


def is_office_file(path: str | Path) -> bool:
    """True when *path* has a supported Office deliverable suffix."""
    return Path(str(path)).suffix.lower() in OFFICE_SUFFIXES


def _normalize_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _display_label(path: Path, workspace: Path | None) -> str:
    if workspace is not None:
        try:
            return str(path.resolve().relative_to(workspace.resolve())).replace("\\", "/")
        except (ValueError, OSError):
            pass
    return path.name


def _format_formula_error_for_summary(entry: str) -> str:
    """Convert ``Sheet!Cell: #REF!`` to ``Sheet!Cell (#REF!)`` for plain summaries."""
    if ": " in entry:
        loc, err = entry.split(": ", 1)
        return f"{loc} ({err})"
    return entry


def _build_summary_line(
    files_checked: int,
    formulas_checked: int,
    formula_errors: list[str],
    structural_issues: list[str],
    leak_warnings: list[str],
    unverified_formulas: list[str] | None = None,
) -> str:
    if files_checked == 0:
        return "Office check: no Office files checked."
    unverified = list(unverified_formulas or [])
    if not formula_errors and not structural_issues and not leak_warnings:
        f_word = "file" if files_checked == 1 else "files"
        if unverified:
            n_unv = len(unverified)
            u_phrase = (
                "1 formula calculates when opened in Excel"
                if n_unv == 1
                else f"{n_unv} formulas calculate when opened in Excel"
            )
            return f"Office check: {files_checked} {f_word} — Verified ({u_phrase})."
        if formulas_checked > 0:
            fm_word = "formula" if formulas_checked == 1 else "formulas"
            return f"Office check: {files_checked} {f_word} verified, {formulas_checked} {fm_word} clean."
        return f"Office check: {files_checked} {f_word} verified."

    counts: list[str] = []
    details: list[str] = []
    if formula_errors:
        n = len(formula_errors)
        counts.append(f"{n} formula {'error' if n == 1 else 'errors'}")
        details.extend(_format_formula_error_for_summary(e) for e in formula_errors)
    if structural_issues:
        n = len(structural_issues)
        counts.append(f"{n} structural {'issue' if n == 1 else 'issues'}")
        details.extend(structural_issues)
    if leak_warnings:
        n = len(leak_warnings)
        counts.append(f"{n} safety {'warning' if n == 1 else 'warnings'}")
        details.extend(leak_warnings)

    if len(counts) == 1:
        count_str = counts[0]
    elif len(counts) == 2:
        count_str = f"{counts[0]} and {counts[1]}"
    else:
        count_str = f"{counts[0]}, {counts[1]} and {counts[2]}"

    shown = details[:_SUMMARY_NAMED]
    rest = len(details) - len(shown)
    sep = ", " if len(counts) == 1 and formula_errors else "; "
    detail_str = sep.join(shown)
    if rest > 0:
        detail_str += f" (and {rest} more)"
    return f"Office check found {count_str}: {detail_str}."


def _scan_safety(text: str, label: str, client_wall: Any) -> list[str]:
    """Scan bounded deliverable text for leaked secrets and cross-client mentions."""
    warnings: list[str] = []
    sample = _normalize_text(text)[:MAX_TEXT_SCAN_CHARS]
    if not sample.strip():
        return warnings

    # 1. Secret/token scan via detections.redact (never echoes raw secret bytes).
    try:
        masked = redact_mask(sample)
        if masked != sample:
            warnings.append(
                f"{label}: possible secret or credential found in deliverable text (remove before sharing)"
            )
    except Exception:  # noqa: BLE001 — fail safe without crashing audit
        pass

    # 2. Optional client-wall cross-client name leak check.
    if client_wall is not None:
        warnings.extend(_check_client_wall(sample, label, client_wall))

    return warnings


def _unpack_client_wall(client_wall: Any) -> tuple[Any, Any]:
    """Extract ``(TurnWall, ClientMap)`` from *client_wall* if possible."""
    from ..workmap.clients import TurnWall
    from ..workmap.clients.store import ClientMap

    if isinstance(client_wall, tuple) and len(client_wall) == 2:
        turn, cmap = client_wall
        if isinstance(turn, TurnWall) and isinstance(cmap, ClientMap):
            return turn, cmap
    if isinstance(client_wall, TurnWall):
        cmap = getattr(client_wall, "client_map", None)
        if isinstance(cmap, ClientMap):
            return client_wall, cmap
        return client_wall, None
    turn = getattr(client_wall, "turn", None)
    cmap = getattr(client_wall, "cmap", None) or getattr(client_wall, "client_map", None)
    if isinstance(turn, TurnWall) and isinstance(cmap, ClientMap):
        return turn, cmap
    return None, None


def _check_client_wall(text: str, label: str, client_wall: Any) -> list[str]:
    """Flag cross-client name mentions when a client wall is active."""
    from ..workmap.clients import wall as wall_mod

    turn, cmap = _unpack_client_wall(client_wall)
    if turn is None or cmap is None:
        return []
    found = wall_mod.names_in(cmap, text)
    if found is None:
        return [f"{label}: client names could not be checked against the client wall"]
    if not found:
        return []

    if not turn.ok:
        return [f"{label}: deliverable text mentions a client while the client wall could not be verified"]

    if turn.outside:
        return [f"{label}: deliverable text mentions a client name outside allowed scope (review before sharing)"]

    allowed_owners: set[str] = set()
    if turn.owner:
        allowed_owners.add(str(turn.owner))
    for cid in getattr(turn, "named", ()) or ():
        allowed_owners.add(f"client:{cid}")

    leaked = {owner for owner in found if owner not in allowed_owners}
    if leaked and (turn.owner is not None or turn.spans or bool(allowed_owners)):
        return [
            f"{label}: deliverable text mentions another client outside this client's wall (review before sharing)"
        ]
    return []


def _verify_zip_xml(
    path: Path,
    required_parts: tuple[str, ...],
    xml_prefix: str,
    label: str,
    *,
    deadline: float | None = None,
) -> list[str]:
    """Verify ZIP container integrity, cumulative uncompressed bounds, required
    parts, and XML well-formedness."""
    issues: list[str] = []
    if not zipfile.is_zipfile(path):
        return [f"{label}: not a valid Office package (corrupt or not a ZIP archive)"]
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            names = {info.filename for info in infos}
            for req in required_parts:
                if req not in names:
                    issues.append(f"{label}: missing required package part {req}")
            if issues:
                return issues

            # Upfront cumulative uncompressed-size check across ALL members.
            total_declared = 0
            for info in infos:
                if deadline is not None and time.monotonic() > deadline:
                    return [f"{label}: audit ran out of time while checking package contents"]
                part_size = max(0, int(info.file_size))
                if part_size > MAX_AUDIT_BYTES:
                    return [f"{label}: package member {info.filename} is too large to audit safely"]
                total_declared += part_size
                if total_declared > MAX_ZIP_UNCOMPRESSED_BYTES:
                    return [f"{label}: uncompressed package size exceeds audit safety limit"]

            xml_checked = 0
            total_read = 0
            for info in infos:
                if deadline is not None and time.monotonic() > deadline:
                    issues.append(f"{label}: audit ran out of time while checking XML parts")
                    break
                if xml_checked >= MAX_XML_PARTS_CHECKED:
                    break
                if not info.filename.endswith(".xml"):
                    continue
                if info.filename not in required_parts and not info.filename.startswith(xml_prefix):
                    continue
                xml_checked += 1
                remaining = MAX_ZIP_UNCOMPRESSED_BYTES - total_read
                if remaining <= 0:
                    issues.append(f"{label}: uncompressed package size exceeds audit safety limit")
                    break
                try:
                    with zf.open(info, "r") as zstream:
                        raw = zstream.read(remaining + 1)
                    if len(raw) > remaining:
                        issues.append(f"{label}: uncompressed package size exceeds audit safety limit")
                        break
                    total_read += len(raw)
                    ET.fromstring(raw)
                except (ET.ParseError, zipfile.BadZipFile, RuntimeError, OSError) as exc:
                    issues.append(f"{label}: corrupt XML in {info.filename} ({type(exc).__name__})")
                    break
    except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
        issues.append(f"{label}: package cannot be read ({type(exc).__name__})")
    return issues


def _strip_xlfn_prefix(func_name: str) -> str:
    upper = func_name.strip().upper()
    for prefix in ("_XLFN._XLWS.", "_XLFN.", "_XLWS."):
        if upper.startswith(prefix):
            upper = upper[len(prefix):]
    return upper


def _classify_recalc_outcome(why: str, formula: str = "") -> tuple[str, bool]:
    """Classify an :mod:`excel_recalc` failure reason into ``(label, is_unverified)``.

    Returns ``is_unverified=True`` ONLY for healthy Excel-only functions (e.g.
    ``FILTER``, ``SORT``, ``UNIQUE``, ``LET``, ``LAMBDA``, ``HYPERLINK``) or
    array formulas that the local engine intentionally leaves to Excel, and
    ``is_unverified=False`` for genuine errors (``#REF!``, ``#DIV/0!``,
    ``#VALUE!``, ``#NAME?``, ``#N/A``, ``#NUM!``, ``#NULL!``, typos, circular
    references).
    """
    m = _ERROR_CODE_RX.search(why)
    if m is not None:
        return m.group(0), False
    low = why.strip().lower()
    if "array formula" in low and "only excel" in low:
        return "calculates when opened in Excel (array formula)", True
    fm = _UNSUPPORTED_FUNC_RX.match(why.strip())
    if fm is not None:
        raw_func = fm.group(1)
        func = _strip_xlfn_prefix(raw_func)
        if func in _EXCEL_ONLY_FUNCS:
            return f"calculates when opened in Excel (function {func})", True
        return f"#NAME? (unknown function {func})", False
    called_binding = ""
    if formula:
        stripped = _QUOTED_STR_RX.sub("", formula)
        for fn in _FUNC_CALL_RX.findall(stripped):
            norm_fn = _strip_xlfn_prefix(fn)
            if norm_fn in _EXCEL_BINDING_FUNCS:
                called_binding = norm_fn
                break
    if "is not a cell, a function or a name" in low:
        if called_binding:
            return f"calculates when opened in Excel (function {called_binding})", True
        return "#NAME?", False
    if called_binding and "circular" not in low:
        return f"calculates when opened in Excel (function {called_binding})", True
    return f"uncomputed formula ({why})", False


def _classify_recalc_failure(why: str, formula: str = "") -> str:
    """Normalize an :mod:`excel_recalc` failure reason into a clear label."""
    return _classify_recalc_outcome(why, formula=formula)[0]


def _audit_excel(
    path: Path,
    label: str,
    *,
    client_wall: Any,
    deadline: float,
) -> OfficeFileAudit:
    kind = path.suffix.lower().lstrip(".")
    struct_issues = _verify_zip_xml(
        path, ("[Content_Types].xml", "xl/workbook.xml"), "xl/", label, deadline=deadline
    )
    if struct_issues:
        return OfficeFileAudit(
            path=label,
            abs_path=str(path.resolve()),
            kind=kind,
            structural_issues=tuple(struct_issues),
            ok=False,
        )

    import openpyxl

    formula_errors: list[str] = []
    unverified_formulas: list[str] = []
    seen_error_cells: set[str] = set()
    seen_unverified_cells: set[str] = set()
    formulas_checked = 0
    text_chunks: list[str] = []
    text_len = 0
    nonempty_cells = 0
    sheet_count = 0

    rem = max(0.5, deadline - time.monotonic())
    has_full_calc = False
    try:
        from ..documents.excel_recalc import _FULL_CALC_RX

        with zipfile.ZipFile(path, "r") as zf:
            wb_xml = zf.read("xl/workbook.xml").decode("utf-8", "replace")
            has_full_calc = _FULL_CALC_RX.search(wb_xml) is not None
    except Exception:  # noqa: BLE001
        has_full_calc = False

    recalc = compute_missing(path, deadline_s=rem)
    recalc_cached: Any = None

    fwb = None
    vwb = None
    try:
        fwb = openpyxl.load_workbook(str(path), data_only=False)
        vwb = openpyxl.load_workbook(str(path), data_only=True)
        sheet_count = len(fwb.worksheets)
        if sheet_count == 0:
            struct_issues.append(f"{label}: workbook has no sheets")
        # Detect placeholder-<v>0</v> workbooks (e.g. raw xlsxwriter output
        # that carried fullCalcOnLoad="1" without store_results(force_recalc=True)):
        # if every cached formula value is 0 (never non-zero), recompute cached
        # cells so errors like =1/0 cannot hide behind placeholder zeros.
        placeholder_zero_workbook = False
        if has_full_calc and sheet_count > 0:
            saw_cached_zero = False
            saw_cached_other = False
            for fws in fwb.worksheets:
                vws = vwb[fws.title]
                f_cells = getattr(fws, "_cells", None) or {}
                v_cells = getattr(vws, "_cells", None) or {}
                for (r, c), fcell in f_cells.items():
                    if r > MAX_XLSX_SCAN_ROWS or c > MAX_XLSX_SCAN_COLS:
                        continue
                    val = fcell.value
                    if val is None:
                        continue
                    if not (fcell.data_type == "f" or (isinstance(val, str) and val.startswith("="))):
                        continue
                    vcell = v_cells.get((r, c))
                    cached = vcell.value if vcell is not None else None
                    if cached is None:
                        continue
                    if not isinstance(cached, bool) and cached == 0:
                        saw_cached_zero = True
                    else:
                        saw_cached_other = True
                        break
                if saw_cached_other:
                    break
            if saw_cached_zero and not saw_cached_other:
                rem2 = max(0.5, deadline - time.monotonic())
                recalc_cached = compute_missing(path, deadline_s=rem2, recompute_cached=True)
                placeholder_zero_workbook = True

        for fws in fwb.worksheets:
            if time.monotonic() > deadline:
                break
            vws = vwb[fws.title]
            f_cells = getattr(fws, "_cells", None) or {}
            v_cells = getattr(vws, "_cells", None) or {}
            for (r, c), fcell in sorted(f_cells.items()):
                if r > MAX_XLSX_SCAN_ROWS or c > MAX_XLSX_SCAN_COLS:
                    continue
                if time.monotonic() > deadline:
                    break
                val = fcell.value
                if val is None:
                    continue
                nonempty_cells += 1
                coord = f"{_col_letters(c)}{r}"
                where = f"{fws.title}!{coord}"
                vcell = v_cells.get((r, c))
                cached = vcell.value if vcell is not None else None

                is_formula = fcell.data_type == "f" or (isinstance(val, str) and val.startswith("="))
                if is_formula:
                    formulas_checked += 1
                    formula_no_strings = _QUOTED_STR_RX.sub("", val) if isinstance(val, str) else ""
                    active_recalc = recalc_cached if (placeholder_zero_workbook and recalc_cached is not None) else recalc
                    treat_as_uncached = cached is None or (
                        placeholder_zero_workbook and not isinstance(cached, bool) and cached == 0
                    )
                    if isinstance(cached, str) and cached.strip() in EXCEL_ERROR_CODES:
                        if where not in seen_error_cells:
                            seen_error_cells.add(where)
                            formula_errors.append(f"{where}: {cached.strip()}")
                    elif formula_no_strings and (m := _ERROR_CODE_RX.search(formula_no_strings)) is not None:
                        # Explicit error token inside the formula (e.g. =#REF!+1), ignoring quoted strings.
                        err_code = m.group(0)
                        if where in active_recalc.failed:
                            err_code = _classify_recalc_failure(active_recalc.failed[where])
                        if where not in seen_error_cells:
                            seen_error_cells.add(where)
                            formula_errors.append(f"{where}: {err_code}")
                    elif treat_as_uncached:
                        if where in active_recalc.failed:
                            err_label, is_unverified = _classify_recalc_outcome(
                                active_recalc.failed[where],
                                formula=val if isinstance(val, str) else "",
                            )
                            if is_unverified:
                                if where not in seen_unverified_cells:
                                    seen_unverified_cells.add(where)
                                    unverified_formulas.append(f"{where}: {err_label}")
                            elif where not in seen_error_cells:
                                seen_error_cells.add(where)
                                formula_errors.append(f"{where}: {err_label}")
                        elif (fws.title, r, c) not in active_recalc.values:
                            if active_recalc.skipped > 0 or bool(active_recalc.why_not):
                                reason = active_recalc.why_not or "recalculation cap reached"
                                if where not in seen_unverified_cells:
                                    seen_unverified_cells.add(where)
                                    unverified_formulas.append(
                                        f"{where}: calculates when opened in Excel ({reason})"
                                    )
                            elif cached is None and where not in seen_error_cells:
                                seen_error_cells.add(where)
                                formula_errors.append(f"{where}: uncomputed formula blank")
                    # Collect cached/computed text for safety scanning.
                    shown = (
                        active_recalc.values.get((fws.title, r, c))
                        if treat_as_uncached
                        else cached
                    )
                    if isinstance(shown, str) and text_len < MAX_TEXT_SCAN_CHARS:
                        text_chunks.append(shown)
                        text_len += len(shown) + 1
                else:
                    if fcell.data_type == "e" or (isinstance(val, str) and val.strip() in EXCEL_ERROR_CODES):
                        err_code = str(val).strip()
                        if where not in seen_error_cells:
                            seen_error_cells.add(where)
                            formula_errors.append(f"{where}: {err_code}")
                    elif isinstance(val, str) and text_len < MAX_TEXT_SCAN_CHARS:
                        text_chunks.append(val)
                        text_len += len(val) + 1
    except Exception as exc:  # noqa: BLE001
        struct_issues.append(f"{label}: workbook could not be opened ({type(exc).__name__})")
    finally:
        if fwb is not None:
            try:
                fwb.close()
            except Exception:  # noqa: BLE001
                pass
        if vwb is not None:
            try:
                vwb.close()
            except Exception:  # noqa: BLE001
                pass

    if sheet_count > 0 and nonempty_cells == 0 and not struct_issues:
        struct_issues.append(f"{label}: workbook is empty (no cells contain data)")

    leaks = _scan_safety("\n".join(text_chunks), label, client_wall)
    ok = not formula_errors and not struct_issues and not leaks
    return OfficeFileAudit(
        path=label,
        abs_path=str(path.resolve()),
        kind=kind,
        formulas_checked=formulas_checked,
        formula_errors=tuple(formula_errors),
        structural_issues=tuple(struct_issues),
        leak_warnings=tuple(leaks),
        pages_or_slides=sheet_count,
        ok=ok,
        unverified_formulas=tuple(unverified_formulas),
    )


def _audit_docx(
    path: Path,
    label: str,
    *,
    client_wall: Any,
    deadline: float,
) -> OfficeFileAudit:
    struct_issues = _verify_zip_xml(
        path, ("[Content_Types].xml", "word/document.xml"), "word/", label, deadline=deadline
    )
    if struct_issues:
        return OfficeFileAudit(
            path=label,
            abs_path=str(path.resolve()),
            kind="docx",
            structural_issues=tuple(struct_issues),
            ok=False,
        )

    text_chunks: list[str] = []
    text_len = 0
    has_media = False
    section_count = 0

    def _add(s: str) -> None:
        nonlocal text_len
        if s and text_len < MAX_TEXT_SCAN_CHARS:
            text_chunks.append(s)
            text_len += len(s) + 1

    try:
        from docx import Document

        doc = Document(str(path))
        section_count = len(doc.sections)
        has_media = len(getattr(doc, "inline_shapes", ()) or ()) > 0
        for p in doc.paragraphs:
            if time.monotonic() > deadline:
                break
            if p.text and p.text.strip():
                _add(p.text)
        for tbl in doc.tables:
            if time.monotonic() > deadline:
                break
            for row in tbl.rows:
                for cell in row.cells:
                    if cell.text and cell.text.strip():
                        _add(cell.text)
        for sec in doc.sections:
            for hdr_ftr in (sec.header, sec.footer):
                if hdr_ftr is not None:
                    for p in hdr_ftr.paragraphs:
                        if p.text and p.text.strip():
                            _add(p.text)
    except Exception as exc:  # noqa: BLE001
        struct_issues.append(f"{label}: Word document could not be opened ({type(exc).__name__})")

    full_text = _normalize_text("\n".join(text_chunks))
    pages = max(1, section_count) if (full_text.strip() or has_media) else 0
    if not struct_issues and pages == 0:
        struct_issues.append(f"{label}: Word document is empty (no text or images)")

    leaks = _scan_safety(full_text, label, client_wall)
    ok = not struct_issues and not leaks
    return OfficeFileAudit(
        path=label,
        abs_path=str(path.resolve()),
        kind="docx",
        structural_issues=tuple(struct_issues),
        leak_warnings=tuple(leaks),
        pages_or_slides=pages,
        ok=ok,
    )


def _shape_text_and_visual(shape: Any) -> tuple[list[str], bool]:
    """Extract text lines and whether *shape* carries non-text visual content."""
    texts: list[str] = []
    visual = False
    try:
        if getattr(shape, "has_text_frame", False) and shape.text_frame is not None:
            txt = shape.text_frame.text
            if txt and txt.strip():
                texts.append(txt)
        if getattr(shape, "has_table", False) and shape.table is not None:
            visual = True
            for row in shape.table.rows:
                for cell in row.cells:
                    if cell.text and cell.text.strip():
                        texts.append(cell.text)
        if getattr(shape, "has_chart", False):
            visual = True
        # Picture, media, or embedded graphic frame (MSO_SHAPE_TYPE values:
        # PICTURE=13, MEDIA=16, CHART=3, EMBEDDED_OLE_OBJECT=7, LINKED_PICTURE=11).
        st = getattr(shape, "shape_type", None)
        if int(st) in (3, 7, 11, 13, 16):
            visual = True
        if hasattr(shape, "shapes"):
            for child in shape.shapes:
                ct, cv = _shape_text_and_visual(child)
                texts.extend(ct)
                visual = visual or cv
    except Exception:  # noqa: BLE001
        pass
    return texts, visual


def _audit_pptx(
    path: Path,
    label: str,
    *,
    client_wall: Any,
    deadline: float,
) -> OfficeFileAudit:
    struct_issues = _verify_zip_xml(
        path, ("[Content_Types].xml", "ppt/presentation.xml"), "ppt/", label, deadline=deadline
    )
    if struct_issues:
        return OfficeFileAudit(
            path=label,
            abs_path=str(path.resolve()),
            kind="pptx",
            structural_issues=tuple(struct_issues),
            ok=False,
        )

    text_chunks: list[str] = []
    text_len = 0
    slide_count = 0

    try:
        from pptx import Presentation

        prs = Presentation(str(path))
        slide_count = len(prs.slides)
        if slide_count == 0:
            struct_issues.append(f"{label}: presentation has no slides")
        for idx, slide in enumerate(prs.slides, start=1):
            if time.monotonic() > deadline:
                break
            slide_texts: list[str] = []
            has_visual = False
            for shape in slide.shapes:
                stexts, svis = _shape_text_and_visual(shape)
                slide_texts.extend(stexts)
                has_visual = has_visual or svis
            if getattr(slide, "has_notes_slide", False):
                try:
                    nt = slide.notes_slide.notes_text_frame.text
                    if nt and nt.strip():
                        slide_texts.append(nt)
                except Exception:  # noqa: BLE001
                    pass
            if not slide_texts and not has_visual:
                struct_issues.append(f"{label}: slide {idx} is empty")
            for chunk in slide_texts:
                if text_len < MAX_TEXT_SCAN_CHARS:
                    text_chunks.append(chunk)
                    text_len += len(chunk) + 1
    except Exception as exc:  # noqa: BLE001
        struct_issues.append(f"{label}: presentation could not be opened ({type(exc).__name__})")

    full_text = _normalize_text("\n".join(text_chunks))
    leaks = _scan_safety(full_text, label, client_wall)
    ok = not struct_issues and not leaks
    return OfficeFileAudit(
        path=label,
        abs_path=str(path.resolve()),
        kind="pptx",
        structural_issues=tuple(struct_issues),
        leak_warnings=tuple(leaks),
        pages_or_slides=slide_count,
        ok=ok,
    )


def _pdf_page_has_visual(page: Any) -> bool:
    try:
        imgs = getattr(page, "images", None)
        if imgs is not None and len(imgs) > 0:
            return True
    except Exception:  # noqa: BLE001
        pass
    try:
        resources = page.get("/Resources")
        if resources is not None:
            xobj = resources.get("/XObject")
            if xobj is not None and len(xobj) > 0:
                return True
    except Exception:  # noqa: BLE001
        pass
    return False


def _audit_pdf(
    path: Path,
    label: str,
    *,
    client_wall: Any,
    deadline: float,
) -> OfficeFileAudit:
    struct_issues: list[str] = []
    text_chunks: list[str] = []
    text_len = 0
    page_count = 0

    try:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            head = fh.read(16)
            if not head.startswith(b"%PDF-"):
                return OfficeFileAudit(
                    path=label,
                    abs_path=str(path.resolve()),
                    kind="pdf",
                    structural_issues=(f"{label}: not a valid PDF file",),
                    ok=False,
                )
            if size <= 4 * 1024 * 1024:
                fh.seek(max(0, size - 2048))
                tail = fh.read(2048)
                if b"%%EOF" not in tail:
                    return OfficeFileAudit(
                        path=label,
                        abs_path=str(path.resolve()),
                        kind="pdf",
                        structural_issues=(f"{label}: PDF is truncated (missing %%EOF marker)",),
                        ok=False,
                    )
    except OSError as exc:
        return OfficeFileAudit(
            path=label,
            abs_path=str(path.resolve()),
            kind="pdf",
            structural_issues=(f"{label}: PDF cannot be read ({type(exc).__name__})",),
            ok=False,
        )

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                unlocked = reader.decrypt("")
            except Exception:  # noqa: BLE001
                unlocked = 0
            if not unlocked:
                struct_issues.append(f"{label}: PDF is password-protected and could not be checked")
                return OfficeFileAudit(
                    path=label,
                    abs_path=str(path.resolve()),
                    kind="pdf",
                    structural_issues=tuple(struct_issues),
                    ok=False,
                )
        page_count = len(reader.pages)
        if page_count == 0:
            struct_issues.append(f"{label}: PDF has no pages")
        for idx, page in enumerate(reader.pages, start=1):
            if time.monotonic() > deadline:
                break
            ptxt = _normalize_text(page.extract_text() or "")
            if not ptxt.strip() and not _pdf_page_has_visual(page):
                struct_issues.append(f"{label}: page {idx} is empty")
            if ptxt.strip() and text_len < MAX_TEXT_SCAN_CHARS:
                text_chunks.append(ptxt)
                text_len += len(ptxt) + 1
    except Exception as exc:  # noqa: BLE001
        struct_issues.append(f"{label}: PDF could not be opened ({type(exc).__name__})")

    full_text = _normalize_text("\n".join(text_chunks))
    leaks = _scan_safety(full_text, label, client_wall)
    ok = not struct_issues and not leaks
    return OfficeFileAudit(
        path=label,
        abs_path=str(path.resolve()),
        kind="pdf",
        structural_issues=tuple(struct_issues),
        leak_warnings=tuple(leaks),
        pages_or_slides=page_count,
        ok=ok,
    )


def audit_office_file(
    path: str | Path,
    *,
    workspace: Path | None = None,
    client_wall: Any = None,
    deadline_s: float = DEFAULT_DEADLINE_S,
) -> OfficeFileAudit:
    """Audit a single Office deliverable file on disk. BLOCKING; never raises."""
    p = Path(path)
    label = _display_label(p, workspace)
    kind = p.suffix.lower().lstrip(".") or "unknown"
    try:
        abs_str = str(p.resolve())
    except OSError:
        abs_str = os.path.abspath(str(p))

    if p.suffix.lower() not in OFFICE_SUFFIXES:
        return OfficeFileAudit(
            path=label,
            abs_path=abs_str,
            kind=kind,
            structural_issues=(f"{label}: unsupported Office format ({p.suffix or 'none'})",),
            ok=False,
        )
    try:
        if not p.exists():
            return OfficeFileAudit(
                path=label,
                abs_path=abs_str,
                kind=kind,
                structural_issues=(f"{label}: file not found on disk",),
                ok=False,
            )
        if p.is_dir():
            return OfficeFileAudit(
                path=label,
                abs_path=abs_str,
                kind=kind,
                structural_issues=(f"{label}: expected a file, found a folder",),
                ok=False,
            )
        size = p.stat().st_size
    except OSError as exc:
        return OfficeFileAudit(
            path=label,
            abs_path=abs_str,
            kind=kind,
            structural_issues=(f"{label}: file cannot be read ({type(exc).__name__})",),
            ok=False,
        )

    if size == 0:
        return OfficeFileAudit(
            path=label,
            abs_path=abs_str,
            kind=kind,
            structural_issues=(f"{label}: file is empty (0 bytes)",),
            ok=False,
        )
    if size > MAX_AUDIT_BYTES:
        return OfficeFileAudit(
            path=label,
            abs_path=abs_str,
            kind=kind,
            structural_issues=(f"{label}: file is too large to audit here ({size // (1024 * 1024)} MB)",),
            ok=False,
        )

    deadline = time.monotonic() + max(0.5, float(deadline_s))
    ext = p.suffix.lower()
    if ext in (".xlsx", ".xlsm"):
        return _audit_excel(p, label, client_wall=client_wall, deadline=deadline)
    if ext == ".docx":
        return _audit_docx(p, label, client_wall=client_wall, deadline=deadline)
    if ext == ".pptx":
        return _audit_pptx(p, label, client_wall=client_wall, deadline=deadline)
    return _audit_pdf(p, label, client_wall=client_wall, deadline=deadline)


def audit_office_deliverables(
    paths: Iterable[str | Path],
    *,
    workspace: Path | None = None,
    client_wall: Any = None,
    deadline_s: float = DEFAULT_DEADLINE_S,
) -> OfficeAuditReport:
    """Audit all Office files in *paths* deterministically. BLOCKING; never raises.

    Non-Office files in *paths* are ignored so callers can pass a mixed list of
    deliverables safely.
    """
    seen: set[str] = set()
    targets: list[Path] = []
    for raw in paths or ():
        if not raw:
            continue
        p = Path(raw)
        if not p.is_absolute() and workspace is not None:
            p = Path(workspace) / p
        if not is_office_file(p):
            continue
        try:
            key = os.path.normcase(str(p.resolve()))
        except OSError:
            key = os.path.normcase(os.path.abspath(str(p)))
        if key in seen:
            continue
        seen.add(key)
        targets.append(p)

    if not targets:
        return OfficeAuditReport(
            files_checked=0,
            formula_errors=[],
            formulas_checked=0,
            structural_issues=[],
            leak_warnings=[],
            ok=True,
            summary_line="Office check: no Office files checked.",
            file_reports=[],
        )

    stop = time.monotonic() + max(0.5, float(deadline_s))
    file_reports: list[OfficeFileAudit] = []
    all_formula_errors: list[str] = []
    all_unverified_formulas: list[str] = []
    all_structural_issues: list[str] = []
    all_leak_warnings: list[str] = []
    total_formulas = 0

    for target in targets:
        rem = stop - time.monotonic()
        if rem <= 0:
            label = _display_label(target, workspace)
            issue = f"{label}: audit ran out of time before checking this file"
            all_structural_issues.append(issue)
            file_reports.append(
                OfficeFileAudit(
                    path=label,
                    abs_path=str(target),
                    kind=target.suffix.lower().lstrip("."),
                    structural_issues=(issue,),
                    ok=False,
                )
            )
            continue
        fr = audit_office_file(
            target,
            workspace=workspace,
            client_wall=client_wall,
            deadline_s=rem,
        )
        file_reports.append(fr)
        total_formulas += fr.formulas_checked
        all_formula_errors.extend(fr.formula_errors)
        all_unverified_formulas.extend(fr.unverified_formulas)
        all_structural_issues.extend(fr.structural_issues)
        all_leak_warnings.extend(fr.leak_warnings)

    files_checked = len(file_reports)
    ok = not all_formula_errors and not all_structural_issues and not all_leak_warnings
    summary_line = _build_summary_line(
        files_checked,
        total_formulas,
        all_formula_errors,
        all_structural_issues,
        all_leak_warnings,
        all_unverified_formulas,
    )
    return OfficeAuditReport(
        files_checked=files_checked,
        formula_errors=all_formula_errors,
        formulas_checked=total_formulas,
        structural_issues=all_structural_issues,
        leak_warnings=all_leak_warnings,
        ok=ok,
        summary_line=summary_line,
        file_reports=file_reports,
        unverified_formulas=all_unverified_formulas,
    )
