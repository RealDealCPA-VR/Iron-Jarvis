"""Excel parity tools: structured reads + IN-PLACE edits of real workbooks.

What made "Claude works with Excel" magic is not the model — it's the pair of
capabilities these tools provide: reading a workbook as STRUCTURE (sheets,
cells, formulas, ranges — not a text dump) and editing an EXISTING workbook
in place (set cells, write formulas, add sheets) while everything untouched
keeps its formatting. Any tool-capable model — local or frontier — drives
them identically, so a verified local endpoint gets full parity.

Honesty & safety:
* reads reach any policy-allowed path; edits are WORKSPACE-confined (the
  project folder in practice) via ``safe_path`` like every write tool;
* edits are TX-01 reversible (prior bytes captured — undo restores the exact
  workbook);
* openpyxl preserves cell formatting/formulas it doesn't touch, but exotic
  content (macros beyond .xlsm passthrough, some chart types) can be
  simplified — the tool says so rather than pretending otherwise.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from ..core.fs_policy import fs_read_ok
from ..tools.base import (
    Reversibility,
    Tool,
    ToolContext,
    ToolResult,
    atomic_target,
    marks_its_failures,
    own_words,
    safe_path,
    said_apart,
)
from ..tools.undo import make_file_descriptor, revert_workspace_file, sha256_bytes

_MAX_CELLS = 4000  # structured-read cap: keeps a huge sheet from flooding context
_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300


def _cmap_non_empty(cmap: Any) -> bool:
    return bool(
        getattr(cmap, "confirmed", None)
        or getattr(cmap, "waiting", None)
        or getattr(cmap, "names", None)
        or getattr(cmap, "waiting_names", None)
    )


def _excel_wall_context(ctx: ToolContext) -> tuple[bool, Any, Any, str]:
    from ..workmap.clients import store as client_store
    from ..workmap.clients import wall

    if wall.on_owner_screen():
        return False, None, None, ""
    turn = wall.current()
    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    if not getattr(turn, "ok", True):
        return True, turn, client_store.EMPTY_MAP, ""
    engine = getattr(ctx, "engine", None)
    try:
        cmap = client_store.load_wall_map(engine)
        if not isinstance(cmap, client_store.ClientMap):
            if engine is None and not strict:
                return False, turn, None, ""
            return True, turn, None, "The Client Wall could not be verified, so this workbook was not read."
    except Exception:  # noqa: BLE001 — fail closed when unreadable
        if engine is None and not strict:
            return False, turn, None, ""
        return True, turn, None, "The Client Wall could not be verified, so this workbook was not read."
    if not (strict or _cmap_non_empty(cmap) or bool(getattr(turn, "folder_key", ""))):
        return False, turn, None, ""
    return True, turn, cmap, ""


def _check_excel_ooxml(path: Path) -> None:
    """Guard .xlsx/.xlsm workbooks against OOXML zip bombs before openpyxl
    opens them (C22-B12)."""
    if path.suffix.lower() in (".xlsx", ".xlsm", ".xltx", ".xltm"):
        from .readers import _check_ooxml_unpacked_size

        _check_ooxml_unpacked_size(path, path.suffix.lstrip(".").upper())


def _excel_wall_slug_ok(wall_mod: Any, turn: Any, cmap: Any, label: str) -> bool:
    """Unslugified client-name guard for workbook stems & path segments (C22-B6)."""
    spaced = " ".join(re.sub(r"[-_./\\]+", " ", str(label or "")).split())
    if not spaced:
        return True
    try:
        found = wall_mod.names_in(cmap, spaced)
    except Exception:  # noqa: BLE001 — fail closed
        return False
    if found is None:
        return False
    if not found:
        return True
    if getattr(turn, "outside", False):
        return False
    owner = getattr(turn, "owner", None)
    if owner is not None:
        return found <= {owner}
    confirmed = {
        o[len("client:") :]
        for o in found
        if str(o).startswith("client:")
    }
    if confirmed and not confirmed <= set(getattr(turn, "named", ()) or ()):
        return False
    return True


def _excel_wall_check_path(path: Path, ctx: ToolContext) -> tuple[bool, str]:
    from ..workmap.clients import wall

    active, turn, cmap, err = _excel_wall_context(ctx)
    if not active:
        return True, ""
    if err:
        return False, err
    candidates: list[Path] = [path]
    try:
        resolved = path.resolve()
        if str(resolved) != str(path):
            candidates.append(resolved)
    except OSError:
        return False, "That workbook path could not be verified against the Client Wall."
    for cand in candidates:
        if not wall.may_tell(turn, cmap, folder=str(cand.parent), title=cand.stem, files=[str(cand)]):
            return False, "That workbook belongs to a client and cannot be shared here."
        if (
            not _excel_wall_slug_ok(wall, turn, cmap, cand.stem)
            or not _excel_wall_slug_ok(wall, turn, cmap, cand.name)
            or any(part and not _excel_wall_slug_ok(wall, turn, cmap, part) for part in cand.parts)
        ):
            return False, "That workbook belongs to a client and cannot be shared here."
    return True, ""


def _collect_nested_strings(obj: Any, *, _depth: int = 0) -> list[str]:
    """Recursively collect string payloads from Excel ``features``, ``charts``,
    and ``options`` structures so Client Wall & external-link checks inspect
    every written string (C22-B7). Prepends ``"="`` for ``formula`` entries
    matching ``excel_features.py:165``."""
    if _depth > 8 or obj is None:
        return []
    out: list[str] = []
    if isinstance(obj, str):
        if obj.strip():
            out.append(obj)
        return out
    if isinstance(obj, dict):
        is_formula_rule = str(obj.get("rule") or "").strip().lower() == "formula"
        for k, v in obj.items():
            key_low = str(k or "").strip().lower()
            if isinstance(v, str):
                s = v.strip()
                if not s:
                    continue
                if key_low == "formula" or (is_formula_rule and key_low in ("formula", "value")):
                    out.append(s if s.startswith("=") else "=" + s)
                else:
                    out.append(v)
            elif isinstance(v, (dict, list, tuple)):
                out.extend(_collect_nested_strings(v, _depth=_depth + 1))
        return out
    if isinstance(obj, (list, tuple)):
        for item in obj:
            out.extend(_collect_nested_strings(item, _depth=_depth + 1))
    return out


def _excel_wall_slug_ok_chunked(wall_mod: Any, turn: Any, cmap: Any, text: str) -> bool:
    """Sliding-window unslugified client-name guard across the ENTIRE string
    (3500-char window, 3000-char step, no truncation blind spot, C22-B7)."""
    full = str(text or "")
    if not full:
        return True
    if not _excel_wall_slug_ok(wall_mod, turn, cmap, full[:_WALL_CHUNK_CHARS]):
        return False
    if len(full) <= _WALL_CHUNK_CHARS:
        return True
    pos = 3000
    while pos < len(full):
        if not _excel_wall_slug_ok(wall_mod, turn, cmap, full[pos : pos + _WALL_CHUNK_CHARS]):
            return False
        pos += 3000
    return True


def _excel_wall_check_write_payload(
    target: Path,
    texts: list[str],
    ctx: ToolContext,
) -> tuple[bool, str]:
    """C22-B7 (P0): Wall-check written cell formulas, values, features, charts,
    options, and sheet names (including external workbook link targets) under
    an active Client Wall."""
    from .excel_formula import link_reason

    active, turn, cmap, err = _excel_wall_context(ctx)
    if not active:
        return True, ""
    if err:
        return False, err
    from ..workmap.clients import wall

    eng = getattr(ctx, "engine", None)
    for raw in texts:
        s = str(raw or "")
        if not s:
            continue
        stripped = s.lstrip()
        if stripped[:1] in ("=", "+", "-", "@"):
            why = link_reason(s, workbook_path=target, engine=eng)
            if why:
                return False, (
                    f"that formula is not written from chat: {why}. "
                    "The user can type it in Excel themselves."
                )
        elif "[" in stripped and "]" in stripped and "!" in stripped:
            why = link_reason("=" + stripped, workbook_path=target, engine=eng)
            if why:
                return False, (
                    f"that formula is not written from chat: {why}. "
                    "The user can type it in Excel themselves."
                )
        t_ok, t_err = _excel_wall_check_text(target, s, ctx)
        if not t_ok:
            return False, t_err
        if not _excel_wall_slug_ok_chunked(wall, turn, cmap, s):
            return False, "That workbook edit references another client's work and cannot be written here."
    return True, ""


def _excel_wall_check_text(path: Path, text: str, ctx: ToolContext) -> tuple[bool, str]:
    from ..workmap.clients import wall

    active, turn, cmap, err = _excel_wall_context(ctx)
    if not active:
        return True, ""
    if err:
        return False, err
    full = str(text or "")
    if not wall.may_tell(
        turn,
        cmap,
        folder=str(path.parent),
        title=path.stem,
        files=[str(path)],
        snippet=full[:_WALL_CHUNK_CHARS],
    ):
        return False, "That workbook references client work and cannot be shared here."
    if len(full) > _WALL_CHUNK_CHARS:
        pos = _WALL_CHUNK_STEP
        while pos < len(full):
            if not wall.may_tell(
                turn,
                cmap,
                folder=str(path.parent),
                title="",
                files=(),
                snippet=full[pos : pos + _WALL_CHUNK_CHARS],
            ):
                return False, "That workbook references client work and cannot be shared here."
            pos += _WALL_CHUNK_STEP
    return True, ""


def _excel_wall_check_workbook(path: Path, ctx: ToolContext) -> tuple[bool, str]:
    """When the Client Wall is active, scan ALL sheet names, cell values, and
    formula text in *path* (chunked via ``wall.may_tell``) before returning
    any slice, formula result, profile, spec, or diff — preventing a non-client
    folder workbook from leaking numeric slices of a client sheet. Fails closed
    if the workbook cannot be read for verification. BLOCKING."""
    from ..workmap.clients import wall

    active, turn, cmap, err = _excel_wall_context(ctx)
    if not active:
        return True, ""
    if err:
        return False, err
    p_ok, p_err = _excel_wall_check_path(path, ctx)
    if not p_ok:
        return False, p_err

    folder_s = str(path.parent)
    stem_s = path.stem
    files_arg = [str(path)]
    buf = ""
    first_chunk = True

    def _flush_piece(piece: str) -> bool:
        nonlocal buf, first_chunk
        if not piece:
            return True
        buf = f"{buf}\n{piece}" if buf else piece
        while len(buf) >= _WALL_CHUNK_CHARS:
            chunk = buf[:_WALL_CHUNK_CHARS]
            if not wall.may_tell(
                turn,
                cmap,
                folder=folder_s,
                title=stem_s if first_chunk else "",
                files=files_arg if first_chunk else (),
                snippet=chunk,
            ):
                return False
            first_chunk = False
            buf = buf[_WALL_CHUNK_STEP:]
        return True

    def _finish() -> bool:
        if buf or first_chunk:
            return wall.may_tell(
                turn,
                cmap,
                folder=folder_s,
                title=stem_s if first_chunk else "",
                files=files_arg if first_chunk else (),
                snippet=buf[:_WALL_CHUNK_CHARS],
            )
        return True

    try:
        suffix = path.suffix.lower()
        if suffix == ".xls":
            from .legacy import read_xls_sheets

            sheets = read_xls_sheets(path)
            for sname, srows in sheets.items():
                if not _flush_piece(str(sname)):
                    return False, "That workbook references client work and cannot be shared here."
                for row in srows:
                    line = " ".join(str(v) for v in row if v is not None and str(v).strip())
                    if line and not _flush_piece(line):
                        return False, "That workbook references client work and cannot be shared here."
        elif suffix in (".xlsx", ".xlsm"):
            from openpyxl import load_workbook

            _check_excel_ooxml(path)
            for data_only in (True, False):
                wb = load_workbook(str(path), read_only=True, data_only=data_only)
                try:
                    for ws in wb.worksheets:
                        if data_only and not _flush_piece(str(ws.title)):
                            return False, "That workbook references client work and cannot be shared here."
                        for row in ws.iter_rows(values_only=True):
                            parts: list[str] = []
                            for v in row:
                                if v is None:
                                    continue
                                if not data_only and not (isinstance(v, str) and v.startswith("=")):
                                    continue
                                s = str(v).strip()
                                if s:
                                    parts.append(s)
                            if parts and not _flush_piece(" ".join(parts)):
                                return False, "That workbook references client work and cannot be shared here."
                finally:
                    wb.close()
        else:
            return False, "That workbook could not be verified against the Client Wall."
        if not _finish():
            return False, "That workbook references client work and cannot be shared here."
    except Exception:  # noqa: BLE001 — fail closed when workbook cannot be scanned
        return False, "That workbook could not be verified against the Client Wall."
    return True, ""


def _resolve_read_path(raw: str, ctx: ToolContext) -> Path:
    from ..core.model_cwd import remap

    p = Path(remap(raw, ctx.workspace))  # v1.465.0: the model's scratch folder
    return p if p.is_absolute() else Path(ctx.workspace) / raw


#: What a workbook reader that is armed ONLY because it stayed for the chat
#: answers for a ``live:`` path (the intelligence plan, release 7): it starts
#: no helper and takes no copy of the workbook that is open in Excel.
STAYED_NO_LIVE = (
    "the workbook that is open in Excel was not opened in this reply (to have it read, the user "
    "can ask about the workbook they have open in Excel in a message)"
)


async def _read_target(raw: str, ctx: ToolContext, tool: str = "") -> "tuple[Path, bool, str]":
    """The workbook a read tool was pointed at, and whether it may be read.

    ``live:<workbook name>`` (v1.466.0) is a workbook OPEN in Excel: the tool
    reads a fresh copy of it as it is on screen (``documents/excel_live``),
    whose source was already checked against the folders Jarvis may read.
    *tool* is the calling tool's name: armed only because it stayed for the
    chat (``ctx.stayed_only``), it does not open a live workbook."""
    if raw.strip().lower().startswith("live:"):
        if tool and tool in (getattr(ctx, "stayed_only", None) or ()):
            return Path(raw), False, STAYED_NO_LIVE
        from .excel_live import _unlink, live_path_with_source

        got, source_raw, why = await live_path_with_source(raw.strip(), ctx)
        if not got:
            return Path(raw), False, why
        live_p = Path(got)

        def _check_live_wall() -> tuple[bool, str]:
            if source_raw:
                ok_src, err_src = _excel_wall_check_path(Path(source_raw), ctx)
                if not ok_src:
                    return False, err_src
            return _excel_wall_check_path(live_p, ctx)

        w_ok, w_err = await asyncio.to_thread(_check_live_wall)
        if not w_ok:
            await asyncio.to_thread(_unlink, live_p)
            return live_p, False, w_err
        return live_p, True, ""

    def _gate_excel() -> "tuple[Path, bool, str]":
        p = _resolve_read_path(raw, ctx)
        ok, reason = fs_read_ok(str(p))
        if not ok:
            return p, False, reason
        w_ok, w_err = _excel_wall_check_path(p, ctx)
        if not w_ok:
            return p, False, w_err
        return p, True, ""

    return await asyncio.to_thread(_gate_excel)


def _open_error(exc: Exception, path: Path) -> str:
    """An honest message for a workbook openpyxl could not open.

    THE LIVE FAILURE (v1.205.0): ``excel_profile`` on a user's tax-document
    folder surfaced a raw ``BadZipFile: File is not a zip file`` — which tells
    an agent nothing it can act on. A .xlsx is a zip container, so BadZipFile's
    real-world meaning is a legacy .xls (or another format) wearing an .xlsx
    name — the suffix gate above this already passed, so only the BYTES can be
    wrong. Wording matches the documented known limit ("Legacy Office formats
    (.doc/.xls/.ppt/.odt) must be converted before preview/extraction",
    docs/TODO.md) and readers.py's ``_LEGACY_HINTS``. Every other exception is
    reported exactly as before.
    """
    from zipfile import BadZipFile

    if isinstance(exc, BadZipFile):
        return (
            f"{path.name} is not a valid .xlsx — likely a legacy .xls or a "
            "renamed file; convert it to .xlsx first (legacy Office formats "
            "need conversion)"
        )
    return f"{type(exc).__name__}: {exc}"


def _propagate_merges(
    rows: list[list[Any]],
    merges: list[tuple[int, int, int, int]],
    *,
    first_row: int = 1,
    first_col: int = 1,
    external_anchors: dict[tuple[int, int], Any] | None = None,
    fill_empty_str_row0: bool = False,
) -> None:
    """Propagate each merged range's top-left value across empty cells within
    *rows* (bounded by ``MAX_MERGE_CELLS`` per range so pathological merges
    cannot OOM or spin CPU)."""
    from ._xlsx_xml import MAX_MERGE_CELLS

    if not merges or not rows:
        return
    last_row = first_row + len(rows) - 1
    for r1, c1, r2, c2 in merges:
        if r2 < first_row or r1 > last_row:
            continue
        if (r2 - r1 + 1) * (c2 - c1 + 1) > MAX_MERGE_CELLS:
            continue
        top_val: Any = None
        top_ri = r1 - first_row
        top_ci = c1 - first_col
        if 0 <= top_ri < len(rows) and 0 <= top_ci < len(rows[top_ri]):
            top_val = rows[top_ri][top_ci]
        elif external_anchors and (r1, c1) in external_anchors:
            top_val = external_anchors[(r1, c1)]
        if top_val is None or (isinstance(top_val, str) and not top_val.strip()):
            continue
        r_start = max(r1, first_row)
        r_end = min(r2, last_row)
        for r in range(r_start, r_end + 1):
            ri = r - first_row
            row_vals = rows[ri]
            c_start = max(c1, first_col)
            c_end = min(c2, first_col + 16_384 - 1)
            for c in range(c_start, c_end + 1):
                if r == r1 and c == c1:
                    continue
                ci = c - first_col
                if ci >= len(row_vals):
                    continue
                cur = row_vals[ci]
                is_empty = cur is None or (
                    fill_empty_str_row0 and ri == 0 and isinstance(cur, str) and not cur.strip()
                )
                if is_empty:
                    row_vals[ci] = top_val


def _read_workbook(path: Path, sheet: "str | None", cell_range: "str | None",
                   include_formulas: bool) -> dict[str, Any]:
    from openpyxl import load_workbook
    from openpyxl.utils import range_boundaries

    _check_excel_ooxml(path)
    wb = load_workbook(str(path), read_only=True, data_only=not include_formulas)
    try:
        out: dict[str, Any] = {"sheets": wb.sheetnames}
        if sheet is None and cell_range is None:
            # Overview mode: names + dimensions per sheet. In read_only mode,
            # sheets without a <dimension> tag can report max_row/max_column as
            # None; compute exact bounds cleanly when absent.
            overview = []
            for ws in wb.worksheets:
                mr, mc = ws.max_row, ws.max_column
                if mr is None or mc is None:
                    mr = 0
                    mc = 0
                    for row in ws.iter_rows(values_only=True):
                        mr += 1
                        if len(row) > mc:
                            mc = len(row)
                overview.append({"sheet": ws.title, "rows": mr, "cols": mc})
            out["overview"] = overview
            return out
        ws = wb[sheet] if sheet else wb.active
        title = ws.title
        out["sheet"] = title
        if cell_range:
            min_col, min_row, max_col, max_row = range_boundaries(cell_range)
        else:
            min_col, min_row = 1, 1
            max_col, max_row = ws.max_column, ws.max_row
        cells = 0
        rows: list[list[Any]] = []
        iter_kw: dict[str, Any] = {"min_row": min_row, "min_col": min_col, "values_only": True}
        if max_row is not None:
            iter_kw["max_row"] = max_row
        if max_col is not None:
            iter_kw["max_col"] = max_col
        for row in ws.iter_rows(**iter_kw):
            r: list[Any] = []
            for v in row:
                r.append(str(v) if v is not None and not isinstance(v, (int, float, bool)) else v)
                cells += 1
            rows.append(r)
            if cells >= _MAX_CELLS:
                out["truncated"] = True
                break
        out["rows"] = rows
        eff_max_row = max_row if max_row is not None else (min_row + len(rows) - 1)
        eff_max_col = max_col if max_col is not None else (
            min_col + max((len(r) for r in rows), default=0) - 1
        )
    finally:
        wb.close()
    recalc_res: Any = None
    if not include_formulas and any(v is None for r in rows for v in r):
        # v1.465.0: a formula no program saved a result for read as a blank
        # (null), which a model then reported as "no total". It is worked out.
        if uncached_formulas(path, title):
            from .excel_recalc import fill_rows

            res = fill_rows(path, title, rows, first_row=min_row, first_col=min_col)
            recalc_res = res
            if res.filled:
                out["worked_out"] = res.filled
                out["worked_out_note"] = (
                    "these formula cells had no saved result; Iron Jarvis worked them out"
                )
            # Only the cells this read asked for are named.
            inside = {}
            for where, why in res.failed.items():
                col, row = _cell_cr(where.rsplit("!", 1)[-1])
                if min_row <= row <= eff_max_row and min_col <= col <= eff_max_col:
                    inside[where] = why
            if inside:
                out["not_worked_out"] = dict(list(inside.items())[:20])
                out["not_worked_out_count"] = len(inside)
    # H3: preserve & resolve merged cells cleanly in excel_read.
    try:
        from ._xlsx_xml import index_to_col, load_xlsx, read_sheet_merges

        merges = read_sheet_merges(path, title)
        active_merges = [
            m
            for m in merges
            if not (m[2] < min_row or m[0] > eff_max_row or m[3] < min_col or m[1] > eff_max_col)
        ]
        if active_merges:
            out["merged_ranges"] = [
                f"{index_to_col(c1)}{r1}:{index_to_col(c2)}{r2}"
                for (r1, c1, r2, c2) in active_merges[:200]
            ]
            if not include_formulas:
                # If a merge's top-left anchor sits outside the requested window,
                # read its value (falling back to recalculated values when the
                # anchor itself is an uncached formula) so clipped reads resolve it.
                external_anchors: dict[tuple[int, int], Any] = {}
                outside = [
                    (r1, c1)
                    for (r1, c1, _r2, _c2) in active_merges
                    if r1 < min_row or c1 < min_col
                ]
                if outside:
                    wb_fast = load_xlsx(path, only_sheets={title}, convert_dates=True, need_merges=False)
                    sd_fast = wb_fast.by_title.get(title) or wb_fast.by_lower.get(title.lower())
                    if sd_fast is not None:
                        need_anchor_recalc = False
                        for coord in outside:
                            av = sd_fast.values.get(coord)
                            if av is None and coord in sd_fast.formulas:
                                if recalc_res is not None:
                                    av = recalc_res.values.get((title, coord[0], coord[1]))
                                else:
                                    need_anchor_recalc = True
                            if av is not None:
                                external_anchors[coord] = (
                                    str(av) if not isinstance(av, (int, float, bool)) else av
                                )
                        if need_anchor_recalc:
                            from .excel_recalc import compute_missing

                            anchor_res = compute_missing(path, [title])
                            for coord in outside:
                                if coord in external_anchors:
                                    continue
                                av = anchor_res.values.get((title, coord[0], coord[1]))
                                if av is not None:
                                    external_anchors[coord] = (
                                        str(av) if not isinstance(av, (int, float, bool)) else av
                                    )
                _propagate_merges(
                    rows,
                    active_merges,
                    first_row=min_row,
                    first_col=min_col,
                    external_anchors=external_anchors,
                )
    except Exception:  # noqa: BLE001 - merge resolution never breaks a read
        pass
    return out


@marks_its_failures
class ExcelReadTool(Tool):
    name = "excel_read"
    reversibility = Reversibility.READONLY
    returns_untrusted_content = True  # spreadsheet text can carry planted instructions
    description = (
        "Read an Excel workbook as STRUCTURE, not text: with only a path you "
        "get the sheet list + dimensions; add `sheet` and/or `range` (e.g. "
        "'A1:D20') for cell values as rows. Set include_formulas=true to see "
        "formulas instead of computed values. A formula with no saved result is "
        "worked out for you (`worked_out`); one that cannot be is named in "
        "`not_worked_out` and reads as null. Any policy-allowed path."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "sheet": {"type": "string", "description": "Sheet name (default: active)"},
            "range": {"type": "string", "description": "A1-style range, e.g. B2:F30"},
            "include_formulas": {"type": "boolean"},
        },
        "required": ["path"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path, ok, reason = await _read_target(str(args.get("path", "")), ctx, self.name)
        if not ok:
            return ToolResult(ok=False, error=f"read denied: {reason}")
        if path.suffix.lower() not in (".xlsx", ".xlsm", ".xls"):
            return ToolResult(ok=False, error=f"not an Excel workbook: {path.name}")
        wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, path, ctx)
        if not wb_ok:
            return ToolResult(ok=False, error=wb_err)
        try:
            if path.suffix.lower() == ".xls":
                # C-10: a legacy workbook reads through xlrd. Values only —
                # the format stores no formula text — and the payload says so
                # (`legacy_xls`) rather than returning silently different data.
                from .legacy import read_xls_workbook

                data = await asyncio.to_thread(
                    read_xls_workbook, path, args.get("sheet"), args.get("range"),
                )
            else:
                data = await asyncio.to_thread(
                    _read_workbook, path, args.get("sheet"), args.get("range"),
                    bool(args.get("include_formulas")),
                )
        except Exception as exc:  # noqa: BLE001 — real files must not crash the runtime
            return ToolResult(ok=False, error=_open_error(exc, path))
        import json

        output = json.dumps(data, ensure_ascii=False)
        w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, path, output, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        # v1.549.0 (30-a): where each figure of the block sits, AFTER the
        # answer is written (the model's answer is unchanged).
        if path.suffix.lower() != ".xls" and data.get("rows") and not args.get("include_formulas"):
            smap = await asyncio.to_thread(_read_cells_map, path, data, args.get("range"))
            if smap:
                data = {**data, "source_map": smap}
        return ToolResult(ok=True, output=output, data=data)


def _read_cells_map(path: Path, data: dict[str, Any], cell_range: "str | None") -> "dict | None":
    """The ``cells`` map of an ``excel_read`` block (v1.549.0). Never raises."""
    try:
        from openpyxl.utils import range_boundaries

        from .sources import cells_map, grid_entries

        first_col, first_row = 1, 1
        if cell_range:
            first_col, first_row, _c, _r = range_boundaries(str(cell_range))
        return cells_map(path, grid_entries(
            str(data.get("sheet") or ""), data.get("rows") or [],
            first_row=int(first_row or 1), first_col=int(first_col or 1),
        ))
    except Exception:  # noqa: BLE001 — a map is never worth a failed read
        return None


def _apply_edits(path: Path, sheet: "str | None", edits: list[dict[str, Any]],
                 add_sheets: list[str], features: "list[dict[str, Any]] | None" = None,
                 *, rich_text: bool = False, engine: Any = None) -> dict[str, Any]:
    from openpyxl import load_workbook

    _check_excel_ooxml(path)
    # keep_vba MUST track the extension: this saves back over the SAME path, and
    # openpyxl drops the vbaProject part when keep_vba is False — a .xlsm saved
    # that way loses every macro and Excel often refuses to open it at all.
    # Idea 34-c: a change to a selected range keeps the rich text of every
    # other cell (``rich_text``), which a plain load would flatten.
    wb = load_workbook(str(path), keep_vba=path.suffix.lower() == ".xlsm", rich_text=rich_text)
    for name in add_sheets:
        if name not in wb.sheetnames:
            wb.create_sheet(title=name)
    applied = 0
    written: list[tuple[str, str, str]] = []  # (sheet, cell, formula)
    for e in edits:
        target = wb[str(e.get("sheet"))] if e.get("sheet") else (
            wb[sheet] if sheet else wb.active
        )
        cell = str(e.get("cell", "")).strip()
        if not cell:
            raise ValueError("every edit needs a cell (e.g. 'B2')")
        if "formula" in e:
            text = str(e["formula"]).strip()
            if text and not text.startswith("="):
                text = "=" + text
            from .excel_formula import for_file

            target[cell] = for_file(text, workbook_path=path, engine=engine)
            written.append((target.title, cell.upper().replace("$", ""), text))
        elif "value" in e or not any(k in e for k in _FORMAT_KEYS):
            # A text value that starts with "=" IS a formula once it is in the
            # file, so it takes the formula's way in (prefixes, and the
            # refusal of a formula that would reach outside the workbook).
            from .excel_formula import for_file as _for_file

            target[cell] = _for_file(e.get("value"), workbook_path=path, engine=engine)
        # else: a formatting-only edit (it may name a range) changes no value
        _apply_cell_format(target, cell, e)
        applied += 1
    feature_lines: list[str] = []
    if features:
        # v1.469.0: Excel's own features (colour rules, dropdowns, frozen
        # headings...). A step that fails raises BEFORE the save, so the file
        # is left exactly as it was. A step must know its sheet: the call's
        # 'sheet', or the only sheet of a one-sheet workbook.
        from .excel_features import apply_features

        only = wb.sheetnames[0] if len(wb.sheetnames) == 1 else None
        feature_lines = apply_features(wb, sheet or only, features)
    formulas = _count_formulas(wb)
    if formulas:
        # Ensure openpyxl writes fullCalcOnLoad="1" even when editing an
        # existing Excel-saved workbook whose <calcPr> omitted it (openpyxl
        # strips cached <v> values on save, so store_results must be able to
        # compute & write them back and Excel must recalculate on open).
        wb.calculation.fullCalcOnLoad = True
    # v1.504.0 (4.4): saved beside, then swapped — a save that fails half-way
    # (a full disk) leaves the workbook as it was, never a truncated file.
    with atomic_target(path) as tmp:
        wb.save(str(tmp))
    sheets = list(wb.sheetnames)
    wb.close()
    out: dict[str, Any] = {"applied": applied, "sheets": sheets, "formulas": formulas}
    if feature_lines:
        out["features"] = feature_lines
    if formulas:
        # v1.465.0: saving from here drops every result Excel had worked out.
        # They are worked out again and saved in the file, and each formula
        # this edit wrote is answered with what it comes to.
        from .excel_recalc import store_results, summary_note

        res = store_results(path, force_recalc=True)
        results = []
        for title, cell, text in written:
            col, row = _cell_cr(cell)
            key = (title, row, col)
            entry: dict[str, Any] = {"sheet": title, "cell": cell, "formula": text}
            if key in res.values:
                entry["value"] = res.values[key]
            else:
                entry["error"] = res.failed.get(f"{title}!{cell}", "could not be worked out here")
            results.append(entry)
        out["results"] = results
        out["recalc"] = {"worked_out": res.computed, "saved_in_file": res.stored,
                         "not_worked_out": len(res.failed) + res.skipped}
        out["note"] = summary_note(res, stored=True)
    return out


_FORMAT_KEYS = ("number_format", "bold", "italic", "fill", "font_color", "align", "wrap")


def _apply_cell_format(ws: Any, cell: str, edit: dict[str, Any]) -> None:
    """Formatting an edit asked for (v1.465.0). A range ("A1:D1") is allowed
    for formatting-only edits; an unknown value is ignored, never an error."""
    if not any(k in edit for k in _FORMAT_KEYS):
        return
    from openpyxl.styles import Alignment, Font, PatternFill

    target = ws[cell]
    cells = [c for row in target for c in row] if isinstance(target, tuple) else [target]
    for c in cells[:20_000]:
        if edit.get("number_format"):
            c.number_format = str(edit["number_format"])
        if "bold" in edit or "italic" in edit or edit.get("font_color"):
            f = c.font
            raw_color = str(edit["font_color"]).strip().lstrip("#").upper() if edit.get("font_color") else ""
            # C10-A13 (P2): Validate 6-digit hex just like `fill` so 6-letter
            # CSS color names ("yellow", "orange", "purple", "silver") never
            # crash openpyxl.styles.Font with invalid aRGB values.
            font_rgb = ("FF" + raw_color) if re.fullmatch(r"[0-9A-F]{6}", raw_color) else f.color
            c.font = Font(
                name=f.name, size=f.size,
                bold=bool(edit["bold"]) if "bold" in edit else f.bold,
                italic=bool(edit["italic"]) if "italic" in edit else f.italic,
                underline=f.underline, strike=f.strike,
                color=font_rgb,
            )
        if edit.get("fill"):
            color = str(edit["fill"]).strip().lstrip("#").upper()
            if re.fullmatch(r"[0-9A-F]{6}", color):
                c.fill = PatternFill("solid", fgColor="FF" + color)
        if edit.get("align") or "wrap" in edit:
            a = c.alignment
            horiz = str(edit.get("align") or "").lower()
            c.alignment = Alignment(
                horizontal=horiz if horiz in ("left", "center", "right") else a.horizontal,
                vertical=a.vertical,
                wrap_text=bool(edit["wrap"]) if "wrap" in edit else a.wrap_text,
            )


#: Said after an edit of a workbook that holds formulas (v1.464.0). Saving a
#: workbook from here drops every result Excel had worked out; until Excel
#: opens and saves it again a total reads as blank, and a later question about
#: it would be answered from nothing.
FORMULAS_UNSAVED_NOTE = (
    "Note: this workbook has {n} formula cell(s). Their results are worked out by "
    "Excel, so they read as blank until the workbook is opened and saved in Excel. "
    "Do not report a total from those cells before then; work it out from the "
    "input cells instead."
)

#: Said by a query that met formula cells with no saved result (v1.464.0).
FORMULAS_LEFT_OUT_NOTE = (
    "\nWARNING: {n} cell(s) on this sheet hold a formula that has no saved result "
    "and that Iron Jarvis could not work out. They were LEFT OUT, so this answer "
    "is incomplete. Open and save the workbook in Excel, or work the figure out "
    "from the input columns."
)

#: Said by a query that worked formula results out itself (v1.465.0).
FORMULAS_WORKED_OUT_NOTE = (
    "\nNote: {n} formula cell(s) on this sheet had no saved result; Iron Jarvis "
    "worked them out and included them."
)


def _count_formulas(wb: Any, limit: int = 200_000) -> int:
    """How many cells of an open workbook hold a formula. Bounded; never raises."""
    count = seen = 0
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    seen += 1
                    if cell.data_type == "f":
                        count += 1
                if seen > limit:
                    return count
    except Exception:  # noqa: BLE001 - a note must never fail the edit
        return count
    return count


def uncached_formulas(path: Path, sheet: "str | None", max_rows: int = 50_000) -> int:
    """How many cells of one sheet hold a formula whose result was never saved.

    BLOCKING (two read-only passes over the sheet, walked row by row in step).
    Never raises: cannot tell is 0."""
    try:
        from openpyxl import load_workbook

        from .excel_recalc import has_formulas

        if not has_formulas(path):
            return 0  # v1.465.0: no formula anywhere, so neither pass is paid

        _check_excel_ooxml(path)
        values = load_workbook(str(path), data_only=True, read_only=True)
        formulas = load_workbook(str(path), data_only=False, read_only=True)
        try:
            vs = values[sheet] if sheet else values.active
            fs = formulas[vs.title]
            count = 0
            pairs = zip(vs.iter_rows(values_only=True), fs.iter_rows(values_only=True))
            for i, (vrow, frow) in enumerate(pairs):
                if i >= max_rows:
                    break
                for v, f in zip(vrow, frow):
                    if v is None and isinstance(f, str) and f.startswith("="):
                        count += 1
            return count
        finally:
            values.close()
            formulas.close()
    except Exception:  # noqa: BLE001
        return 0


@marks_its_failures
class ExcelEditTool(Tool):
    name = "excel_edit"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('path',)
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior workbook bytes captured
    #: H-31 (B1, review 6): its answers quote the workbook (every sheet's
    #: name, and the text of a cell a formula it wrote reads; a refusal lists
    #: the sheets), so they are fenced and scanned as data in both chat lanes
    #: and in agent runs; every failure it gives is marked
    #: (``quoting_content``) so the chat lanes fence that too.
    returns_untrusted_content = True
    #: H-31 (review 10): what it changed and where the workbook is are its own
    #: words (``tools.base.own_words``), said apart from what it read from the
    #: workbook (its sheets' names, a cell a formula it wrote reads): so a
    #: flagged cell never hides that the change was made, or where. Declared
    #: here, in code, so the registry keeps that mark and the fence reads it.
    marks_own_words = True
    description = (
        "Edit an EXISTING Excel workbook IN PLACE inside the workspace: set "
        "cell values and formulas ({cell:'B2', value:…} or {cell:'C3', "
        "formula:'=SUM(A1:A10)'}, optional per-edit sheet), format cells "
        "(number_format like '#,##0.00' or '0.0%' or 'yyyy-mm-dd', bold, "
        "italic, fill and font_color as hex, align, wrap; a formatting-only "
        "edit may name a range like 'A1:D1'), and add sheets. 'features' adds "
        "Excel's own features, each {op, sheet?, ...} with the same fields as "
        "for an open workbook: conditional_format {range, rule, value?, "
        "value2?, formula?, fill?, font_color?, bold?}, validation {range, "
        "list | source | type+min/max, message?}, freeze {cell | 'none'}, "
        "column_width {columns, width}, autofit {columns?}, name {name, "
        "refers_to}, table {range, name?}, note {cell, text}, print_setup "
        "{orientation?, fit_width?, print_area?, title_rows?, header?, "
        "footer?}. Inserting or deleting rows and columns, sorting, filtering, "
        "pivot tables and charts need the workbook open in Excel: tell the "
        "user to open it and ask again, and never do them another way (not "
        "by rewriting the cells in another order, not with a command or "
        "code). Every formula "
        "you write is WORKED OUT and its result is returned and saved in the "
        "file: read the results and report those numbers, never your own "
        "arithmetic. Untouched cells keep their formatting/formulas. Undoable. "
        "Note: exotic content (some charts, macros) may be simplified by the "
        "editor — mention it when the workbook looks complex."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Workspace-relative workbook path"},
            "sheet": {"type": "string", "description": "Default sheet for edits"},
            "edits": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "cell": {"type": "string"},
                        "value": {},
                        "formula": {"type": "string"},
                        "sheet": {"type": "string"},
                        "number_format": {"type": "string"},
                        "bold": {"type": "boolean"},
                        "italic": {"type": "boolean"},
                        "fill": {"type": "string", "description": "Hex colour, e.g. FFF2CC"},
                        "font_color": {"type": "string", "description": "Hex colour"},
                        "align": {"type": "string", "enum": ["left", "center", "right"]},
                        "wrap": {"type": "boolean"},
                    },
                    "required": ["cell"],
                },
            },
            "add_sheets": {"type": "array", "items": {"type": "string"}},
            "features": {
                "type": "array",
                "description": "Excel's own features to add, each {op, ...} (see the description)",
                "items": {"type": "object", "properties": {"op": {"type": "string"}, "sheet": {"type": "string"}}, "required": ["op"]},
            },
            "scope_range": {
                "type": "string",
                "description": (
                    "Canvas-selected cells ('Data!B2:D5'): only these change."
                ),
            },
            "base_sha256": {
                "type": "string",
                "description": "Given with the selection.",
            },
        },
        "required": ["path"],
    }

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        try:
            target = safe_path(ctx.workspace, args["path"])
        except Exception:
            return None

        # OFF THE EVENT LOOP — the same hop `tools/builtins.py:369-402` applies
        # to write_file's hook, copied here. `registry.invoke` awaits
        # capture_undo BEFORE execute, so the full read of a client workbook,
        # its sha256, AND the pre-image spill (anything over INLINE_MAX_BYTES —
        # 8 KB — is written to <home>/undo/, i.e. every real workbook) all ran
        # on the daemon's one loop, and then execute read the same file again.
        def _capture() -> "dict[str, Any] | None":
            w_ok, _w_err = _excel_wall_check_path(target, ctx)
            if not w_ok:
                return None
            if not target.is_file():
                return None
            try:
                prior = target.read_bytes()
            except OSError:
                return None
            return make_file_descriptor(
                ctx.config.home, kind="file_restore", path=args["path"],
                mode="raw", prior_bytes=prior, pre_sha256=sha256_bytes(prior),
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        try:
            target = safe_path(ctx.workspace, args["path"])
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=str(exc))
        # C8-A4 (P0): Enforce Client Wall on target path & workbook contents
        # before reading, editing, or evaluating formulas.
        w_ok, w_err = await asyncio.to_thread(_excel_wall_check_path, target, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        if not target.is_file():
            return ToolResult(
                ok=False,
                error=f"no such workbook in the workspace: {args.get('path')} "
                      "(use write_document to create one first)",
            )
        if target.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(ok=False, error=f"not an Excel workbook: {target.name}")
        wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, target, ctx)
        if not wb_ok:
            return ToolResult(ok=False, error=wb_err)
        edits = [e for e in (args.get("edits") or []) if isinstance(e, dict)]
        add_sheets = [str(s) for s in (args.get("add_sheets") or []) if str(s).strip()]
        features = args.get("features") or []
        write_texts: list[str] = list(add_sheets)
        if isinstance(args.get("sheet"), str) and args["sheet"].strip():
            write_texts.append(args["sheet"].strip())
        for e in edits:
            if "formula" in e and e.get("formula") is not None:
                f_txt = str(e["formula"]).strip()
                if f_txt and not f_txt.startswith("="):
                    f_txt = "=" + f_txt
                write_texts.append(f_txt)
            elif "value" in e and isinstance(e.get("value"), str):
                write_texts.append(e["value"])
        if features:
            write_texts.extend(_collect_nested_strings(features))
        if write_texts:
            p_ok, p_err = await asyncio.to_thread(
                _excel_wall_check_write_payload, target, write_texts, ctx
            )
            if not p_ok:
                return ToolResult(ok=False, error=f"{p_err} Nothing was changed.")
        if str(args.get("scope_range") or "").strip():
            # Idea 34-c: only the cells the user selected on the canvas.
            if add_sheets or features:
                return ToolResult(ok=False, error=(
                    "only the selected cells may change, and adding sheets or Excel's own "
                    "features reaches outside them, so nothing was changed"
                ))
            return await self._scoped(args, ctx, target, edits)
        if features:
            # Checked before the workbook is opened: a step only Excel itself
            # can make safely (a sort, an inserted row) is refused in words.
            from .excel_features import FeatureRefused, check_features

            try:
                check_features(features)
            except FeatureRefused as exc:
                return ToolResult(ok=False, error=f"{exc} Nothing was changed.")
        if not edits and not add_sheets and not features:
            return ToolResult(ok=False, error="nothing to do — pass edits, add_sheets and/or features")
        try:
            result = await asyncio.to_thread(
                _apply_edits,
                target,
                args.get("sheet"),
                edits,
                add_sheets,
                features,
                engine=ctx.engine,
            )
        except Exception as exc:  # noqa: BLE001
            from .excel_features import FeatureRefused
            from .excel_formula import OutsideFormula

            if isinstance(exc, (FeatureRefused, OutsideFormula)):
                # A step's own refusal (a bad range, an unknown sheet, a
                # formula that would reach outside the workbook): raised
                # before the save, so the file is as it was.
                return ToolResult(ok=False, error=f"{exc} Nothing was changed.")
            return ToolResult(ok=False, error=_open_error(exc, target))
        rel = str(target.relative_to(Path(ctx.workspace).resolve())).replace("\\", "/")
        # ABSOLUTE, like write_document and redact_pii (the v1.153.2 rule): a
        # workspace-relative name IS a bare filename when the workbook sits in
        # the workspace root, and the model relays it to the user verbatim.
        _abs = str(target.resolve())
        # H-31 (review 10): what was changed and where are this call's own
        # words; everything after them was read from the workbook (its
        # sheets' names, the text of a cell a formula reads), said apart, so
        # only those are fenced and scanned and a flagged cell never hides
        # the change or its path.
        own = f"applied {result['applied']} edit(s) to {rel}\nSaved to: {_abs}"
        lines = [f"The workbook's sheets: {', '.join(result['sheets'])}"]
        for r in (result.get("results") or [])[:40]:
            shown = (_shown(r["value"]) if "value" in r
                     else f"NOT WORKED OUT ({r['error']})")
            lines.append(f"{r['sheet']}!{r['cell']} {r['formula']} = {shown}")
        if result.get("features"):
            lines.append("added: " + "; ".join(result["features"]))
        if result.get("note"):
            lines.append(result["note"])
        return own_words(ToolResult(
            ok=True,
            output=said_apart(own, "\n".join(lines)),
            data={"path": rel, "abs_path": _abs, **result},
        ), own)

    async def _scoped(
        self, args: dict[str, Any], ctx: ToolContext, target: Path, edits: "list[dict[str, Any]]",
    ) -> ToolResult:
        """Idea 34-c: change ONLY the cells the user selected on the sheet
        canvas, proven by code (``sheet_canvas.apply_scoped``); checked and
        written under the file's one lock; the workbook as it was is kept as a
        version first and the change as a version made by Jarvis."""
        from . import versions
        from .excel_formula import OutsideFormula
        from .sheet_canvas import TOO_BIG_SCOPED, SheetRefused, apply_scoped, file_sha256, split_scope, too_big

        if target.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(ok=False, error=f"not an Excel workbook: {target.name}")
        try:
            sheet, rng = split_scope(args.get("scope_range"), str(args.get("sheet") or ""))
        except SheetRefused as exc:
            return ToolResult(ok=False, error=f"{exc}, so nothing was changed")
        if args.get("sheet") and sheet and str(args.get("sheet")) != sheet:
            return ToolResult(ok=False, error=(
                f"the selected cells are on {sheet!r}, not {args.get('sheet')!r}, so nothing was changed"
            ))
        base = str(args.get("base_sha256") or "").strip().lower()
        engine = ctx.engine
        home = ctx.config.home

        def _run() -> "tuple[dict[str, Any], Any]":
            with versions.file_lock(target):
                if versions.open_in_excel(target):
                    raise SheetRefused(
                        "this workbook is open in Excel, so nothing was changed here. Change it "
                        "there (excel_live_edit changes the open workbook), or close it in Excel first"
                    )
                if base and file_sha256(target) != base:
                    raise SheetRefused(
                        "the workbook changed after the cells were selected, so nothing was changed. "
                        "Open it again on the canvas and select the cells"
                    )
                if too_big(target):  # before a version is kept or the workbook loaded whole
                    raise SheetRefused(TOO_BIG_SCOPED)
                if versions.keep_current(engine, home, target) is None:
                    raise SheetRefused(
                        "the workbook as it is now could not be kept as a version first, so nothing "
                        "was changed"
                    )
                done = apply_scoped(target, target, edits, sheet, rng)
                row = versions.record(
                    engine, home, target, target.read_bytes(), made_by="jarvis",
                    turn_id=getattr(ctx, "turn_id", "") or "",
                    words=f"changed cells {done['range']} on {done['sheet']} ({done['applied']} edit(s))",
                )
                return done, row

        try:
            result, row = await asyncio.to_thread(_run)
        except SheetRefused as exc:
            return ToolResult(ok=False, error=str(exc))
        except OutsideFormula as exc:
            return ToolResult(ok=False, error=f"{exc} Nothing was changed.")
        except Exception as exc:  # noqa: BLE001 — a real file must never crash the runtime
            return ToolResult(ok=False, error=_open_error(exc, target))
        _abs = str(target.resolve())
        try:
            await ctx.event_bus.publish("document.version", {"path": _abs, "n": getattr(row, "n", 0)})
        except Exception:  # noqa: BLE001 — the canvas also reads it when it opens
            pass
        rel = str(target.relative_to(Path(ctx.workspace).resolve())).replace("\\", "/")
        version_words = f" Kept as version {row.n}." if row is not None else " No version could be kept."
        # 34-c review: the sheet's name is read from the workbook (H-31), so
        # it is said apart with the other read words, never in these own words.
        own = (
            f"changed only the selected cells ({result['range']}) in {target.name}: applied "
            f"{result['applied']} edit(s). Every cell outside them is unchanged.{version_words}\nSaved to: {_abs}"
        )
        lines: list[str] = [f"The selected cells' sheet: {result['sheet']}"]
        for r in (result.get("results") or [])[:40]:
            shown = (_shown(r["value"]) if "value" in r
                     else f"NOT WORKED OUT ({r['error']})")
            lines.append(f"{r['sheet']}!{r['cell']} {r['formula']} = {shown}")
        if result.get("note"):
            lines.append(result["note"])
        return own_words(ToolResult(
            ok=True,
            output=said_apart(own, "\n".join(lines)),
            data={"path": rel, "abs_path": _abs, **result, "scope_range": f"{result['sheet']}!{result['range']}",
                  "version": getattr(row, "n", None)},
        ), own)


# --------------------------------------------------------------------------- #
# Engine-computed analysis (v1.89.0): profile + query. Local models hallucinate
# most on ARITHMETIC — so numbers must come from the engine, never the model.
# Both tools return compact text (headers + exact figures), sized for small
# context windows. Pure openpyxl row iteration — no pandas dependency.
# --------------------------------------------------------------------------- #

_SCAN_ROW_CAP = 50_000  # rows scanned per query — bounded, with an honest flag


def _cell_str(v: Any) -> str:
    return "" if v is None else str(v)


def _load_table(path: Path, sheet: "str | None") -> tuple[str, list[str], list[list[Any]], bool]:
    """(sheet_title, headers, data_rows, truncated) — headers = first row.

    Resolves merged cells (e.g. category labels spanning ``A2:A3``) so
    ``excel_query`` aggregates and filters never drop non-first rows."""
    from openpyxl import load_workbook

    _check_excel_ooxml(path)
    wb = load_workbook(str(path), data_only=True, read_only=True)
    ws = wb[sheet] if sheet else wb.active
    headers: list[str] = []
    rows: list[list[Any]] = []
    truncated = False
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i == 0:
            headers = [_cell_str(v).strip() for v in row]
            continue
        if len(rows) >= _SCAN_ROW_CAP:
            truncated = True
            break
        rows.append(list(row))
    title = ws.title
    wb.close()
    try:
        from ._xlsx_xml import read_sheet_merges

        merges = read_sheet_merges(path, title)
        if merges:
            matrix: list[list[Any]] = [list(headers)] + rows
            _propagate_merges(
                matrix,
                merges,
                first_row=1,
                first_col=1,
                fill_empty_str_row0=True,
            )
            headers = [_cell_str(v).strip() for v in matrix[0]]
            rows = matrix[1:]
    except Exception:  # noqa: BLE001 - merge resolution never fails a query
        pass
    return title, headers, rows, truncated


def _query_cells(path: Path, sheet: str, headers: list[str], rows: "list[tuple[int, list[Any]]]",
                 *, only_col: int = -1) -> dict[str, Any]:
    """``{"source_map": …}`` for the cells an ``excel_query`` answer shows
    (v1.549.0, idea 30-a): ``rows`` are ``(row number, values)``; with
    ``only_col``, just that column. ``{}`` when none holds a figure."""
    try:
        from .sources import cell_entry, cells_map

        entries = []
        for row_no, values in rows:
            label = next((_cell_str(v).strip() for v in values
                          if isinstance(v, str) and v.strip()), "")
            for j, value in enumerate(values):
                if only_col >= 0 and j != only_col:
                    continue
                entries.append(cell_entry(
                    sheet, row_no, j + 1, value,
                    header=headers[j] if j < len(headers) else "",
                    label=label if not (isinstance(value, str) and value.strip() == label) else "",
                ))
        smap = cells_map(path, entries)
    except Exception:  # noqa: BLE001 — a map is never worth a failed query
        return {}
    return {"source_map": smap} if smap else {}


def _cell_inputs(title: str, ci: int, rows: "list[tuple[int, list[Any]]]",
                 header: str = "") -> "tuple[list[dict[str, Any]], int]":
    """The cells a column figure was made from, as a calculation's inputs
    (``documents/sources.calc_map``): at most ``MAX_CALC_INPUTS``, and how
    many more there were."""
    from openpyxl.utils import get_column_letter

    from .sources import MAX_CALC_INPUTS

    col = get_column_letter(ci + 1)
    out: list[dict[str, Any]] = []
    more = 0
    for row_no, values in rows:
        v = values[ci] if ci < len(values) else None
        if _as_number(v) is None:
            continue
        if len(out) >= MAX_CALC_INPUTS:
            more += 1
            continue
        text = repr(v) if isinstance(v, float) else str(v)
        out.append({"sheet": title, "cell": f"{col}{row_no}", "shown": text,
                    "context": f"{title}!{col}{row_no}" + (f" · {header}" if header else "") + f": {text}"})
    return out, more


def _query_calcs(path: Path, calcs: "list[dict[str, Any]]") -> dict[str, Any]:
    """``{"source_map": …}`` for the figures an ``excel_query`` worked out
    (v1.710.0, idea 30-b): a sum or an average opens "How this was worked
    out", each cell it was made from linked. ``{}`` when there is none.
    Never raises."""
    try:
        from .sources import calc_map

        smap = calc_map(calcs, path=str(path), read=True)
    except Exception:  # noqa: BLE001 — a record is never worth a failed query
        return {}
    return {"source_map": smap} if smap else {}


def _shown(v: Any) -> str:
    """A worked-out result as it is reported back."""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return _fmt_num(float(v))
    return repr(v) if isinstance(v, str) else str(v)


def _load_table_computed(path: Path, sheet: "str | None") -> tuple[Any, ...]:
    """:func:`_load_table`, with formula cells nobody saved a result for worked
    out (v1.465.0). Returns ``(title, headers, rows, truncated, recalc)``;
    ``recalc`` is None when every formula already had its result."""
    title, headers, rows, truncated = _load_table(path, sheet)
    has_blank = any(v is None for r in rows for v in r)
    if not has_blank:
        return title, headers, rows, truncated, None
    missing = uncached_formulas(path, title)
    if not missing:
        return title, headers, rows, truncated, None
    from .excel_recalc import fill_rows

    matrix = [list(headers)] + rows
    res = fill_rows(path, title, matrix, first_row=1, first_col=1)
    if res.filled:
        try:
            from ._xlsx_xml import read_sheet_merges

            merges = read_sheet_merges(path, title)
            if merges:
                _propagate_merges(
                    matrix, merges, first_row=1, first_col=1, fill_empty_str_row0=True
                )
        except Exception:  # noqa: BLE001
            pass
    if res.why_not and not res.computed:
        # Too large to work out: reuse the already-counted unsaved formula count.
        res.skipped = missing
    return title, [_cell_str(v).strip() for v in matrix[0]], matrix[1:], truncated, res


def _col_index(column: str, headers: list[str]) -> int:
    """Resolve a column by HEADER NAME (case-insensitive) or Excel letter."""
    want = (column or "").strip()
    if not want:
        raise ValueError("a column is required (header name or letter like 'B')")
    lowered = [h.lower() for h in headers]
    if want.lower() in lowered:
        return lowered.index(want.lower())
    if want.isalpha() and len(want) <= 3:  # Excel letter(s)
        from openpyxl.utils import column_index_from_string

        return column_index_from_string(want.upper()) - 1
    raise ValueError(
        f"no column {want!r} — headers are: {', '.join(h for h in headers if h) or '(none)'}"
    )


def _as_number(v: Any) -> "float | None":
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        import math

        f = float(v)
        return f if math.isfinite(f) else None
    from .excel_formula import _parse_numeric_text

    return _parse_numeric_text(str(v))


_WHERE_OPS = ("eq", "ne", "contains", "gt", "lt", "ge", "le")


def _as_date(v: Any) -> "Any | None":
    """A calendar date from a cell or a typed value, or None (v1.465.0).

    A date cell arrives as a ``datetime``; a filter value arrives as text
    ("2026-02-01", "2/1/2026"). Compared as text they never matched: every
    date filter answered 0 rows."""
    import datetime as _dt

    if isinstance(v, _dt.datetime):
        return v.date()
    if isinstance(v, _dt.date):
        return v
    if not isinstance(v, str):
        return None
    text = v.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return _dt.datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _fmt_num(v: float) -> str:
    """A figure as it is reported: two decimals, unless that would round a
    real difference away (0.0419 was reported as 0.04, 0.004 as 0.00). Then
    up to six decimals, trailing zeros dropped."""
    if round(v, 2) == round(v, 10):
        return f"{v:,.2f}"
    text = f"{v:,.6f}".rstrip("0")
    return text + "0" if text.endswith(".") else text


def _row_matches(row: list[Any], cond: dict[str, Any], headers: list[str]) -> bool:
    idx = _col_index(str(cond.get("column", "")), headers)
    cell = row[idx] if idx < len(row) else None
    op = str(cond.get("op", "eq")).lower()
    want = cond.get("value")
    import datetime as _dt

    if isinstance(cell, (_dt.date, _dt.datetime)) and op != "contains":
        da, db = _as_date(cell), _as_date(want)
        if da is None or db is None:
            return False
        return {"eq": da == db, "ne": da != db, "gt": da > db, "lt": da < db,
                "ge": da >= db, "le": da <= db}.get(op, False)
    if op in ("gt", "lt", "ge", "le"):
        a, b = _as_number(cell), _as_number(want)
        if a is None or b is None:
            return False
        return {"gt": a > b, "lt": a < b, "ge": a >= b, "le": a <= b}[op]
    a_s, b_s = _cell_str(cell).strip().lower(), _cell_str(want).strip().lower()
    if op == "eq":
        return a_s == b_s
    if op == "ne":
        return a_s != b_s
    if op == "contains":
        return b_s in a_s
    raise ValueError(f"unknown where op {op!r} — use one of {_WHERE_OPS}")


@marks_its_failures
class ExcelProfileTool(Tool):
    name = "excel_profile"
    reversibility = Reversibility.READONLY
    returns_untrusted_content = True  # sheet text can carry planted instructions
    description = (
        "UNDERSTAND an Excel workbook before you touch it: for every sheet, "
        "what it looks like (an income statement, a budget, a data table), "
        "where its header row is, what each column holds and how it is "
        "formatted, how its formulas are filled down, its totals and what "
        "they come to, which sheets it reads from, named ranges, hidden "
        "sheets, and anything WORTH A LOOK (a typed number in a column of "
        "formulas, a SUM that stops short, a typed total that does not equal "
        "the cells above it, numbers stored as text). A compact map, not a "
        "data dump. Call this FIRST, then excel_query for figures. Any "
        "policy-allowed path (local, network share, or tailnet folder)."
    )
    input_schema = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
        "required": ["path"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path, ok, reason = await _read_target(str(args.get("path", "")), ctx, self.name)
        if not ok:
            return ToolResult(ok=False, error=f"read denied: {reason}")
        if path.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(ok=False, error=f"not an Excel workbook: {path.name}")
        wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, path, ctx)
        if not wb_ok:
            return ToolResult(ok=False, error=wb_err)

        def _profile() -> dict[str, Any]:
            from openpyxl import load_workbook

            _check_excel_ooxml(path)
            wb = load_workbook(str(path), data_only=True, read_only=True)
            sheets = []
            for ws in wb.worksheets:
                first = next(ws.iter_rows(values_only=True, max_row=1), tuple())
                second = next(
                    ws.iter_rows(values_only=True, min_row=2, max_row=2), tuple()
                )
                sheets.append({
                    "sheet": ws.title,
                    "rows": ws.max_row,
                    "cols": ws.max_column,
                    "headers": [_cell_str(v).strip() for v in first[:24]],
                    "sample": [_cell_str(v)[:40] for v in second[:24]],
                })
            wb.close()
            return {"sheets": sheets}

        # v1.465.0: the full map first (structure, formulas, totals, checks).
        # A workbook too large or too odd for it gets the quick profile below,
        # exactly as before, and says that is what it is.
        try:
            from .excel_map import render, workbook_map

            mapped = await asyncio.to_thread(workbook_map, path)
        except Exception:  # noqa: BLE001 - the quick profile is the fallback
            mapped = None
        if mapped is not None:
            rendered = render(path.name, mapped)
            w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, path, rendered, ctx)
            if not w_ok:
                return ToolResult(ok=False, error=w_err)
            return ToolResult(ok=True, output=rendered, data=mapped)
        try:
            data = await asyncio.to_thread(_profile)
        except Exception as exc:  # noqa: BLE001 — real files must not crash the runtime
            return ToolResult(ok=False, error=_open_error(exc, path))
        data["quick"] = True
        lines = [f"{path.name} — {len(data['sheets'])} sheet(s) (quick view: sizes and "
                 "headers only)"]
        for s in data["sheets"]:
            heads = ", ".join(h for h in s["headers"] if h) or "(no header row)"
            lines.append(f"- {s['sheet']}: {s['rows']}x{s['cols']} | headers: {heads}")
        quick_out = "\n".join(lines)
        w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, path, quick_out, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        return ToolResult(ok=True, output=quick_out, data=data)


@marks_its_failures
class ExcelQueryTool(Tool):
    name = "excel_query"
    reversibility = Reversibility.READONLY
    returns_untrusted_content = True  # spreadsheet text can carry planted instructions
    description = (
        "Compute over an Excel sheet with the ENGINE — exact numbers, never "
        "mental math: op sum/avg/min/max/count on a column, group (group_by + "
        "agg per group), or filter (matching rows). Columns by header name or "
        "letter; optional `where` conditions (eq/ne/contains/gt/lt/ge/le) "
        "combine with AND. ALWAYS use this for figures — report its results "
        "exactly. Any policy-allowed path."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "sheet": {"type": "string", "description": "Sheet name (default: active)"},
            "op": {
                "type": "string",
                "enum": ["sum", "avg", "min", "max", "count", "group", "filter"],
            },
            "column": {"type": "string", "description": "Target column (aggregates)"},
            "group_by": {"type": "string", "description": "Grouping column (op=group)"},
            "agg": {
                "type": "string",
                "enum": ["sum", "avg", "count"],
                "description": "Per-group aggregate (op=group, default sum)",
            },
            "where": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string"},
                        "op": {"type": "string", "enum": list(_WHERE_OPS)},
                        "value": {},
                    },
                    "required": ["column"],
                },
            },
            "limit": {"type": "integer", "description": "Rows/groups returned (default 20)"},
        },
        "required": ["path", "op"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path, ok, reason = await _read_target(str(args.get("path", "")), ctx, self.name)
        if not ok:
            return ToolResult(ok=False, error=f"read denied: {reason}")
        if path.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(ok=False, error=f"not an Excel workbook: {path.name}")
        wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, path, ctx)
        if not wb_ok:
            return ToolResult(ok=False, error=wb_err)
        op = str(args.get("op", "")).lower()
        limit = max(1, min(int(args.get("limit") or 20), 200))
        try:
            title, headers, rows, truncated, recalc = await asyncio.to_thread(
                _load_table_computed, path, args.get("sheet")
            )
            # C2-02: validate loaded sheet title, headers, and cell text against
            # the Client Wall BEFORE computing aggregates so a numeric SUM over
            # a client's rows can never leak even when the output string omits
            # the client name column.
            def _sheet_wall_ok() -> tuple[bool, str]:
                active, _t, _cm, _e = _excel_wall_context(ctx)
                if not active:
                    return True, ""
                parts = [str(title), " ".join(str(h) for h in headers)]
                for r in rows:
                    parts.append(" ".join(_cell_str(v) for v in r if v is not None))
                return _excel_wall_check_text(path, "\n".join(parts), ctx)

            w_tbl_ok, w_tbl_err = await asyncio.to_thread(_sheet_wall_ok)
            if not w_tbl_ok:
                return ToolResult(ok=False, error=w_tbl_err)
            # v1.465.0: formulas with no saved result are worked out before
            # anything is added up; only the ones that could not be are missing.
            missing = (len(recalc.failed) + recalc.skipped) if recalc else 0
            worked = recalc.computed if recalc else 0
            conds = [c for c in (args.get("where") or []) if isinstance(c, dict)]
            # v1.549.0 (30-a): each data row's own row number in the sheet
            # (row 1 is the headings), kept through the filter.
            row_nos = list(range(2, len(rows) + 2))
            if conds:
                kept = [(n, r) for n, r in zip(row_nos, rows)
                        if all(_row_matches(r, c, headers) for c in conds)]
                row_nos = [n for n, _r in kept]
                rows = [r for _n, r in kept]

            if op == "filter":
                shown = rows[:limit]
                head = " | ".join(h or "·" for h in headers)
                body = "\n".join(
                    " | ".join(_cell_str(v)[:40] for v in r) for r in shown
                )
                note = f" (showing {len(shown)} of {len(rows)} matching rows)"
                out = f"{title}: {len(rows)} matching row(s){note}\n{head}\n{body}"
                if worked:
                    out += FORMULAS_WORKED_OUT_NOTE.format(n=worked)
                if missing:
                    out += FORMULAS_LEFT_OUT_NOTE.format(n=missing)
                placed = await asyncio.to_thread(
                    _query_cells, path, title, headers, list(zip(row_nos, shown)),
                )
                w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, path, out, ctx)
                if not w_ok:
                    return ToolResult(ok=False, error=w_err)
                return ToolResult(ok=True, output=out, data={
                    "sheet": title, "matches": len(rows), "headers": headers,
                    "rows": [[_cell_str(v) for v in r] for r in shown],
                    "scan_truncated": truncated,
                    **placed,
                })

            if op == "group":
                gi = _col_index(str(args.get("group_by", "")), headers)
                agg = str(args.get("agg") or "sum").lower()
                ci = _col_index(str(args.get("column", "")), headers) if agg != "count" else -1
                groups: dict[str, list[float]] = {}
                counts: dict[str, int] = {}
                members: dict[str, list[tuple[int, list[Any]]]] = {}
                for row_no, r in zip(row_nos, rows):
                    key = _cell_str(r[gi] if gi < len(r) else None).strip() or "(blank)"
                    counts[key] = counts.get(key, 0) + 1
                    members.setdefault(key, []).append((row_no, r))
                    if ci >= 0:
                        n = _as_number(r[ci] if ci < len(r) else None)
                        if n is not None:
                            groups.setdefault(key, []).append(n)
                # v1.465.0: every group is counted even when only some are
                # listed. The list used to stop at 20 with no word, ranked so
                # that the most NEGATIVE group (a refund) was the first to go.
                # Groups are now ranked by size either way, the cut is said,
                # and the total of ALL groups is always given.
                if agg == "count":
                    everything = sorted(counts.items(), key=lambda kv: -kv[1])
                    ranked = everything[:limit]
                    result = [{"group": k, "count": v} for k, v in ranked]
                    body = "\n".join(f"- {k}: {v}" for k, v in ranked)
                    rest = everything[limit:]
                    tail = (f"\n(+{len(rest)} more group(s) not listed, {sum(v for _, v in rest)} row(s))"
                            if rest else "")
                    tail += f"\nAll {len(everything)} group(s): {sum(counts.values())} row(s)"
                    all_groups = len(everything)
                    placed_groups: dict[str, Any] = {}
                else:
                    scored = {
                        k: (sum(v) if agg == "sum" else sum(v) / len(v))
                        for k, v in groups.items() if v
                    }
                    everything2 = sorted(scored.items(), key=lambda kv: -abs(kv[1]))
                    ranked2 = everything2[:limit]
                    result = [{"group": k, agg: v, "count": counts.get(k, 0)}
                              for k, v in ranked2]
                    body = "\n".join(f"- {k}: {_fmt_num(v)}" for k, v in ranked2)
                    rest2 = everything2[limit:]
                    tail = ""
                    if rest2 and agg == "sum":
                        tail = (f"\n(+{len(rest2)} more group(s) not listed, together "
                                f"{_fmt_num(sum(v for _, v in rest2))})")
                    elif rest2:
                        tail = f"\n(+{len(rest2)} more group(s) not listed)"
                    if agg == "sum":
                        tail += (f"\nTotal of all {len(everything2)} group(s): "
                                 f"{_fmt_num(sum(scored.values()))}")
                    all_groups = len(everything2)
                    # v1.710.0 (30-b): each listed group's figure, and the
                    # total of all, show how they were worked out.
                    column = str(args.get("column") or "")
                    by = str(args.get("group_by") or "")
                    head = headers[ci] if 0 <= ci < len(headers) else column

                    def group_calcs() -> dict[str, Any]:
                        calcs: list[dict[str, Any]] = []
                        for n, (k, v) in enumerate(ranked2):
                            cells, more = _cell_inputs(title, ci, members.get(k, []), str(head or ""))
                            calcs.append({"ref": f"g{n}", "label": f"{k}",
                                          "expression": f"{_excel_word(agg)} of {column} where {by} is {k}",
                                          "shown": _fmt_num(v), "inputs": cells, "more": more})
                        if agg == "sum" and scored:
                            calcs.append({"ref": "all", "label": f"Total of all {len(everything2)} group(s)",
                                          "expression": f"SUM of {column} by {by}",
                                          "shown": _fmt_num(sum(scored.values())),
                                          "inputs": [{"name": str(c["label"]), "ref": c["ref"], "shown": c["shown"]}
                                                     for c in calcs],
                                          "more": len(rest2)})
                        return _query_calcs(path, calcs)

                    placed_groups = await asyncio.to_thread(group_calcs)
                out = f"{title}: {agg} by {args.get('group_by')} ({len(rows)} rows)\n{body}{tail}"
                if worked:
                    out += FORMULAS_WORKED_OUT_NOTE.format(n=worked)
                if missing:
                    out += FORMULAS_LEFT_OUT_NOTE.format(n=missing)
                w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, path, out, ctx)
                if not w_ok:
                    return ToolResult(ok=False, error=w_err)
                return ToolResult(ok=True, output=out, data={
                    "sheet": title, "groups": result, "rows_scanned": len(rows),
                    "groups_total": all_groups,
                    "scan_truncated": truncated,
                    **placed_groups,
                })

            # Column aggregates: sum / avg / min / max / count.
            ci = _col_index(str(args.get("column", "")), headers)
            nums = [n for r in rows
                    if (n := _as_number(r[ci] if ci < len(r) else None)) is not None]
            nonempty = sum(1 for r in rows if _cell_str(r[ci] if ci < len(r) else None).strip())
            if op == "count":
                value: float = float(nonempty)
            elif not nums:
                return ToolResult(
                    ok=False,
                    error=f"column {args.get('column')!r} has no numeric values"
                          f" in the {len(rows)} row(s) considered"
                          + (FORMULAS_WORKED_OUT_NOTE.format(n=worked) if worked else "")
                          + (FORMULAS_LEFT_OUT_NOTE.format(n=missing) if missing else ""),
                )
            elif op == "sum":
                value = sum(nums)
            elif op == "avg":
                value = sum(nums) / len(nums)
            elif op == "min":
                value = min(nums)
            elif op == "max":
                value = max(nums)
            else:
                return ToolResult(ok=False, error=f"unknown op {op!r}")
            skipped = nonempty - len(nums) if op != "count" else 0
            extra = f", {skipped} non-numeric skipped" if skipped > 0 else ""
            trunc = " [scan capped — figures cover the first 50k rows]" if truncated else ""
            out = (
                f"{title}: {op.upper()} of {args.get('column')} = {_fmt_num(value)} "
                f"({len(rows)} row(s) considered{extra}){trunc}"
            )
            if worked:
                out += FORMULAS_WORKED_OUT_NOTE.format(n=worked)
            if missing:
                out += FORMULAS_LEFT_OUT_NOTE.format(n=missing)
            # v1.549.0 (30-a): a smallest or largest value IS a cell the sheet
            # holds (a sum or an average is worked out: idea 30-b).
            placed: dict[str, Any] = {}
            if op in ("min", "max"):
                where = [(n, r) for n, r in zip(row_nos, rows)
                         if _as_number(r[ci] if ci < len(r) else None) == value][:5]
                placed = _query_cells(path, title, headers, where, only_col=ci)
            elif op in ("sum", "avg"):
                # v1.710.0 (30-b): a worked-out total or average shows how
                # it was built, each cell it was made from linked.
                head = headers[ci] if ci < len(headers) else ""
                said = f"{_excel_word(op)} of {args.get('column')}"
                count = len(nums)

                def total_calc() -> dict[str, Any]:
                    cells, more = _cell_inputs(title, ci, list(zip(row_nos, rows)), str(head or ""))
                    return _query_calcs(path, [{
                        "ref": "q", "label": said,
                        "expression": f"{said} on {title} ({count} figures)",
                        "shown": _fmt_num(value), "inputs": cells, "more": more,
                    }])

                placed = await asyncio.to_thread(total_calc)
            w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, path, out, ctx)
            if not w_ok:
                return ToolResult(ok=False, error=w_err)
            return ToolResult(ok=True, output=out, data={
                "sheet": title, "op": op, "column": args.get("column"),
                "value": value, "rows_considered": len(rows),
                "numeric_values": len(nums), "scan_truncated": truncated,
                **placed,
            })
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — real files must not crash the runtime
            return ToolResult(ok=False, error=_open_error(exc, path))


def _excel_word(op: str) -> str:
    """A worked-out figure's operation as Excel names it ("AVERAGE", never
    the tool's own "avg"), for the words "How this was worked out" shows."""
    return {"avg": "AVERAGE"}.get(str(op).lower(), str(op).upper())


# --------------------------------------------------------------------------- #
# Formula intelligence (v1.90.0): derive → CHECK → reproduce → keep current.
# The evaluator (documents/excel_formula.py) computes a formula against the
# real sheet so a written formula is VALIDATED, not assumed; sheet specs
# capture formulas + formatting for faithful reproduction; the accounts diff
# keeps label-anchored formulas honest when rows come and go.
# --------------------------------------------------------------------------- #


@marks_its_failures
class ExcelFormulaCheckTool(Tool):
    name = "excel_formula_check"
    reversibility = Reversibility.READONLY
    returns_untrusted_content = True  # sheet text can carry planted instructions
    description = (
        "VALIDATE a formula against the real workbook before trusting or "
        "writing it: computes the formula (SUM/AVERAGE/MIN/MAX/COUNT/ABS/"
        "ROUND/IF/SUBTOTAL, cell refs + ranges + arithmetic) over the sheet's "
        "actual values and, when `expected` or `expect_cell` is given, "
        "compares within `tolerance`. Pass `cell` instead of `formula` to "
        "check the formula already stored in that cell. Workflow: derive a "
        "formula → check it here → only then excel_edit it in. Any "
        "policy-allowed path."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "sheet": {"type": "string", "description": "Sheet name (default: active)"},
            "formula": {"type": "string", "description": "Formula to evaluate, e.g. '=SUM(B2:B9)'"},
            "cell": {"type": "string", "description": "Check the formula stored IN this cell"},
            "expected": {"type": "number", "description": "Expected numeric result"},
            "expect_cell": {"type": "string", "description": "Cell whose stored value the result should equal"},
            "tolerance": {"type": "number", "description": "Comparison tolerance (default 0.01)"},
        },
        "required": ["path"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .excel_formula import FormulaError, Grid, evaluate_formula

        path, ok, reason = await _read_target(str(args.get("path", "")), ctx, self.name)
        if not ok:
            return ToolResult(ok=False, error=f"read denied: {reason}")
        if path.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(ok=False, error=f"not an Excel workbook: {path.name}")
        wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, path, ctx)
        if not wb_ok:
            return ToolResult(ok=False, error=wb_err)

        def _check() -> dict[str, Any]:
            grid = Grid(path)
            try:
                sheet = str(args.get("sheet") or "").strip() or grid.active
                formula = str(args.get("formula") or "").strip()
                cell = str(args.get("cell") or "").strip()
                if not formula and not cell:
                    raise FormulaError("pass a formula or a cell to check")
                cached = None
                if cell and not formula:
                    from openpyxl import load_workbook

                    _check_excel_ooxml(path)
                    fwb = load_workbook(str(path), data_only=False, read_only=True)
                    raw = fwb[sheet][cell].value if sheet in fwb.sheetnames else None
                    fwb.close()
                    if not (isinstance(raw, str) and raw.startswith("=")):
                        raise FormulaError(f"cell {cell} holds no formula (value: {raw!r})")
                    formula = raw
                    # The value Excel SAVED, never the engine's own answer: a
                    # formula checked against itself always matches.
                    cached = grid.saved(sheet, *_cell_cr(cell))
                computed = evaluate_formula(formula, grid, sheet)
                out: dict[str, Any] = {
                    "formula": formula, "sheet": sheet, "computed": computed,
                }
                tol = float(args.get("tolerance") or 0.01)
                target = None
                target_src = ""
                if args.get("expected") is not None:
                    target, target_src = float(args["expected"]), "expected"
                elif str(args.get("expect_cell") or "").strip():
                    ec = str(args["expect_cell"]).strip()
                    target = grid.get(sheet, *_cell_cr(ec))
                    target_src = f"cell {ec}"
                elif cached is not None:
                    target, target_src = cached, f"cached value of {cell}"
                if target is not None:
                    try:
                        delta = abs(float(computed) - float(target))
                    except (TypeError, ValueError):
                        raise FormulaError(
                            f"cannot compare {computed!r} to {target!r} numerically"
                        )
                    out.update(target=float(target), target_source=target_src,
                               delta=delta, match=delta <= tol, tolerance=tol)
                elif cell and cached is None:
                    out["note"] = (
                        "no cached value to compare against (the file was not "
                        "saved by Excel) — pass expected= or expect_cell="
                    )
                return out
            finally:
                grid.close()

        try:
            data = await asyncio.to_thread(_check)
        except FormulaError as exc:
            return ToolResult(ok=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — real files must not crash the runtime
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        comp = data["computed"]
        comp_s = f"{comp:,.2f}" if isinstance(comp, (int, float)) else repr(comp)
        if "match" in data:
            verdict = (
                f"MATCH (Δ {data['delta']:.4f} ≤ {data['tolerance']})"
                if data["match"]
                else f"MISMATCH — computed {comp_s} vs {data['target']:,.2f} "
                     f"({data['target_source']}, Δ {data['delta']:.4f})"
            )
            out = f"{data['formula']} on {data['sheet']} = {comp_s} → {verdict}"
        else:
            out = f"{data['formula']} on {data['sheet']} = {comp_s}"
            if data.get("note"):
                out += f" ({data['note']})"
        w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, path, out, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        return ToolResult(ok=True, output=out, data=data)


def _cell_cr(ref: str) -> tuple[int, int]:
    """A1 → (col, row) for Grid.get."""
    import re as _re

    m = _re.match(r"^\$?([A-Za-z]{1,3})\$?([0-9]{1,7})$", ref.strip())
    if m is None:
        raise ValueError(f"not a cell reference: {ref!r}")
    from openpyxl.utils import column_index_from_string

    return column_index_from_string(m.group(1).upper()), int(m.group(2))


@marks_its_failures
class ExcelSheetSpecTool(Tool):
    name = "excel_sheet_spec"
    reversibility = Reversibility.READONLY
    returns_untrusted_content = True
    description = (
        "Capture a sheet's REUSABLE STRUCTURE as a spec: every formula cell "
        "(with its cached value when the file was saved by Excel), non-default "
        "formatting (number formats, bold, fills), column widths, merges, and "
        "the account labels in `label_column`. Feed the spec to "
        "excel_apply_spec to reproduce the sheet elsewhere, and save the "
        "workflow as a skill (skill_create) for future reuse."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "sheet": {"type": "string", "description": "Sheet name (default: active)"},
            "label_column": {"type": "string", "description": "Account-label column (default A)"},
        },
        "required": ["path"],
    }

    _MAX_SPEC_CELLS = 400

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        path, ok, reason = await _read_target(str(args.get("path", "")), ctx, self.name)
        if not ok:
            return ToolResult(ok=False, error=f"read denied: {reason}")
        if path.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(ok=False, error=f"not an Excel workbook: {path.name}")
        wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, path, ctx)
        if not wb_ok:
            return ToolResult(ok=False, error=wb_err)

        def _capture() -> dict[str, Any]:
            from openpyxl import load_workbook
            from openpyxl.utils import get_column_letter, column_index_from_string

            _check_excel_ooxml(path)
            fwb = load_workbook(str(path), data_only=False)
            vwb = load_workbook(str(path), data_only=True)
            want = str(args.get("sheet") or "").strip()
            fws = fwb[want] if want and want in fwb.sheetnames else fwb.active
            vws = vwb[fws.title]
            label_col = str(args.get("label_column") or "A").strip().upper()
            li = column_index_from_string(label_col)
            cells: dict[str, dict[str, Any]] = {}
            truncated = False
            for row in fws.iter_rows():
                for c in row:
                    entry: dict[str, Any] = {}
                    if isinstance(c.value, str) and c.value.startswith("="):
                        entry["formula"] = c.value
                        cached = vws.cell(row=c.row, column=c.column).value
                        if isinstance(cached, (int, float)) and not isinstance(cached, bool):
                            entry["value"] = float(cached)
                    if c.number_format and c.number_format != "General":
                        entry["number_format"] = c.number_format
                    if c.font is not None and bool(c.font.bold):
                        entry["bold"] = True
                    fill = c.fill
                    if (
                        fill is not None and fill.patternType == "solid"
                        and getattr(fill.fgColor, "rgb", None)
                        and fill.fgColor.rgb != "00000000"
                    ):
                        entry["fill"] = str(fill.fgColor.rgb)
                    if entry:
                        if len(cells) >= self._MAX_SPEC_CELLS:
                            truncated = True
                            break
                        cells[c.coordinate] = entry
                if truncated:
                    break
            labels: dict[str, str] = {}
            for r in range(1, min(fws.max_row, 2000) + 1):
                v = fws.cell(row=r, column=li).value
                if v is not None and str(v).strip() and not str(v).startswith("="):
                    labels[str(r)] = str(v).strip()
            widths = {
                letter: dim.width
                for letter, dim in fws.column_dimensions.items()
                if dim.width is not None
            }
            merges = [str(m) for m in fws.merged_cells.ranges]
            spec = {
                "sheet": fws.title, "label_column": label_col, "labels": labels,
                "cells": cells, "column_widths": widths, "merges": merges,
                "truncated": truncated,
            }
            fwb.close()
            vwb.close()
            return spec

        try:
            spec = await asyncio.to_thread(_capture)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        formulas = sum(1 for c in spec["cells"].values() if "formula" in c)
        out = (
            f"spec of {spec['sheet']}: {formulas} formula cell(s), "
            f"{len(spec['cells'])} styled/formula cell(s), "
            f"{len(spec['labels'])} label(s) in column {spec['label_column']}, "
            f"{len(spec['merges'])} merge(s)"
            + (" [cell capture capped at 400]" if spec["truncated"] else "")
        )
        import json as _json

        w_ok, w_err = await asyncio.to_thread(
            _excel_wall_check_text, path, _json.dumps(spec, ensure_ascii=False), ctx
        )
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        return ToolResult(ok=True, output=out, data=spec)


@marks_its_failures
class ExcelApplySpecTool(Tool):
    name = "excel_apply_spec"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('path',)
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior bytes captured
    returns_untrusted_content = True  # C8-A4: sheet names and evaluated workbook content are untrusted data
    description = (
        "REPRODUCE a captured sheet spec (excel_sheet_spec) onto a workbook in "
        "the workspace: writes the formulas, number formats, bold/fills, "
        "column widths and merges, then VALIDATES by computing every written "
        "formula against the target's real values. With "
        "verify_against_source=true it also compares each computed result to "
        "the spec's recorded values — proving the reproduction matches the "
        "original. The spec may also carry beauty `options` (theme "
        "professional/minimal/warm, autosize, freeze_header, banded, "
        "number_formats) and `charts` ([{type: bar/line/pie, title, "
        "data_range, categories_range, anchor}]) — the engine applies them; "
        "invalid charts are skipped with warnings, never a failed write. "
        "Creates the file/sheet when missing. Undoable."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Workspace-relative target workbook"},
            "sheet": {"type": "string", "description": "Target sheet (default: the spec's)"},
            "spec": {"type": "object", "description": "A spec from excel_sheet_spec"},
            "verify_against_source": {
                "type": "boolean",
                "description": "Also compare computed formulas to the spec's recorded values",
            },
            "tolerance": {"type": "number", "description": "Comparison tolerance (default 0.01)"},
        },
        "required": ["path", "spec"],
    }

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> "dict[str, Any] | None":
        try:
            target = safe_path(ctx.workspace, args["path"])
        except Exception:  # noqa: BLE001
            return None

        # Offloaded for the same reason ExcelEditTool's hook is (see there):
        # read + sha256 + pre-image spill of a whole workbook, awaited before
        # execute, on the daemon's single event loop.
        def _capture() -> "dict[str, Any] | None":
            w_ok, _w_err = _excel_wall_check_path(target, ctx)
            if not w_ok:
                return None
            if not target.is_file():
                return None
            try:
                prior = target.read_bytes()
            except OSError:
                return None
            return make_file_descriptor(
                ctx.config.home, kind="file_restore", path=args["path"],
                mode="raw", prior_bytes=prior, pre_sha256=sha256_bytes(prior),
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import doc_links as _doc_links

        res = await revert_workspace_file(undo, ctx)
        if res.ok:
            # Idea 30-c: the figure links beside the workbook follow the Undo.
            await asyncio.to_thread(_doc_links.after_undo_of, undo, ctx)
        return res

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import doc_links as _doc_links
        from .excel_formula import FormulaError, Grid, evaluate_formula

        try:
            target = safe_path(ctx.workspace, args["path"])
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=str(exc))
        # C8-A4 (P0): Enforce Client Wall on target path & existing workbook
        # contents before writing or evaluating formulas.
        w_ok, w_err = await asyncio.to_thread(_excel_wall_check_path, target, ctx)
        if not w_ok:
            return ToolResult(ok=False, error=w_err)
        if target.is_file() and target.suffix.lower() in (".xlsx", ".xlsm"):
            wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, target, ctx)
            if not wb_ok:
                return ToolResult(ok=False, error=wb_err)
        # Idea 30-c (D-30.2): a figure link a model put in the spec (a
        # formula, a value) is turned back into its words: the file holds none.
        # On the worker: it walks every string of every cell.
        spec = await asyncio.to_thread(_doc_links.clean, args.get("spec"))
        if not isinstance(spec, dict) or not isinstance(spec.get("cells"), dict):
            return ToolResult(ok=False, error="spec must be an excel_sheet_spec object")
        if target.suffix.lower() not in (".xlsx", ".xlsm"):
            return ToolResult(ok=False, error=f"target must be a workbook: {target.name}")
        spec_texts: list[str] = []
        for s_cand in (args.get("sheet"), spec.get("sheet")):
            if isinstance(s_cand, str) and s_cand.strip():
                spec_texts.append(s_cand.strip())
        for _ref, entry in spec["cells"].items():
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("formula"), str):
                f_s = entry["formula"].strip()
                spec_texts.append(f_s if f_s.startswith("=") else "=" + f_s)
            if isinstance(entry.get("value"), str):
                spec_texts.append(entry["value"])
        if spec.get("charts"):
            spec_texts.extend(_collect_nested_strings(spec.get("charts")))
        if spec.get("options"):
            spec_texts.extend(_collect_nested_strings(spec.get("options")))
        if spec_texts:
            sp_ok, sp_err = await asyncio.to_thread(
                _excel_wall_check_write_payload, target, spec_texts, ctx
            )
            if not sp_ok:
                return ToolResult(ok=False, error=f"{sp_err} Nothing was changed.")
        links: dict[str, Any] = {}

        def _apply() -> dict[str, Any]:
            from openpyxl import Workbook, load_workbook
            from openpyxl.styles import Font, PatternFill

            # Idea 30-c: what each cell held just before the write (only when
            # the turn has a record), so a cell that already held the value
            # it is given never links. Never fails the write.
            try:
                links["before"] = _doc_links.before_write(ctx, target)
            except Exception:  # noqa: BLE001
                links["before"] = None
            sheet_name = (
                str(args.get("sheet") or "").strip()
                or str(spec.get("sheet") or "").strip() or "Sheet1"
            )
            if target.is_file():
                # Same in-place save hazard as _apply_edits: without keep_vba an
                # existing .xlsm comes back macro-free (and often unopenable).
                _check_excel_ooxml(target)
                wb = load_workbook(str(target), keep_vba=target.suffix.lower() == ".xlsm")
            else:
                wb = Workbook()
                wb.active.title = sheet_name
            ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.create_sheet(sheet_name)
            applied = {"formulas": 0, "formats": 0}
            formula_cells: list[str] = []
            for ref, entry in spec["cells"].items():
                if not isinstance(entry, dict):
                    continue
                if isinstance(entry.get("formula"), str):
                    from .excel_formula import for_file

                    ws[ref] = for_file(
                        entry["formula"], workbook_path=target, engine=ctx.engine
                    )
                    applied["formulas"] += 1
                    formula_cells.append(ref)
                styled = False
                if entry.get("number_format"):
                    ws[ref].number_format = str(entry["number_format"])
                    styled = True
                if entry.get("bold"):
                    ws[ref].font = Font(bold=True)
                    styled = True
                if entry.get("fill"):
                    rgb = str(entry["fill"])
                    ws[ref].fill = PatternFill(
                        start_color=rgb, end_color=rgb, fill_type="solid"
                    )
                    styled = True
                if styled:
                    applied["formats"] += 1
            for letter, width in (spec.get("column_widths") or {}).items():
                try:
                    ws.column_dimensions[str(letter)].width = float(width)
                except (TypeError, ValueError):
                    pass
            for rng in spec.get("merges") or []:
                try:
                    ws.merge_cells(str(rng))
                except Exception:  # noqa: BLE001 — a bad merge must not abort the rest
                    pass

            # BEAUTY (v1.134.0): a spec MAY carry declarative "options"
            # (theme/autosize/freeze_header/banded/number_formats) and
            # "charts" — applied via the SAME engine helpers write_document
            # uses, with invalid charts skipped into `warnings`. Legacy specs
            # carry neither key, so this block is a no-op for them and the
            # historical behavior is untouched.
            from .themes import get_theme
            from .writers import xlsx_add_charts, xlsx_apply_beauty

            warnings: list[str] = []
            charts_added = 0
            if isinstance(spec.get("charts"), list):
                charts_added = xlsx_add_charts(ws, spec["charts"], warnings)
            beauty = spec.get("options")
            if isinstance(beauty, dict) and beauty:
                theme = get_theme(str(beauty.get("theme") or ""))
                if beauty.get("theme") and theme is None:
                    warnings.append(f"unknown theme {beauty['theme']!r}")
                xlsx_apply_beauty(ws, theme, beauty, warnings)
            total_formulas = _count_formulas(wb)
            if formula_cells or total_formulas:
                wb.calculation.fullCalcOnLoad = True
            with atomic_target(target) as tmp:  # v1.504.0 (4.4): beside, then swap
                wb.save(str(tmp))
            wb.close()
            recalc = None
            if formula_cells or total_formulas:
                from .excel_recalc import store_results

                recalc = store_results(target, force_recalc=True)  # v1.465.0: results kept in the file

            # VALIDATE: reuse results computed by store_results where available,
            # opening Grid(target) lazily only for cells not covered by recalc.
            tol = float(args.get("tolerance") or 0.01)
            verify = bool(args.get("verify_against_source"))
            grid: "Grid | None" = None
            checks: list[dict[str, Any]] = []
            failed = 0
            try:
                for ref in formula_cells:
                    entry = spec["cells"][ref]
                    row: dict[str, Any] = {"cell": ref, "formula": entry["formula"]}
                    try:
                        col_i, row_i = _cell_cr(ref)
                        key = (sheet_name, row_i, col_i)
                        where = f"{sheet_name}!{ref.replace('$', '').upper()}"
                        if recalc is not None and key in recalc.raw:
                            computed = recalc.raw[key]
                        elif recalc is not None and where in recalc.failed:
                            raise FormulaError(recalc.failed[where])
                        else:
                            if grid is None:
                                grid = Grid(target)
                            computed = evaluate_formula(entry["formula"], grid, sheet_name)
                        row["computed"] = computed
                        if verify and isinstance(entry.get("value"), (int, float)):
                            delta = abs(float(computed) - float(entry["value"]))
                            row.update(source_value=float(entry["value"]),
                                       delta=delta, match=delta <= tol)
                            if not row["match"]:
                                failed += 1
                    except FormulaError as exc:
                        row["error"] = str(exc)  # honest: couldn't verify this one
                    checks.append(row)
            finally:
                if grid is not None:
                    grid.close()
            return {"sheet": sheet_name, "applied": applied,
                    "validation": checks, "failed": failed, "verified": verify,
                    "charts_added": charts_added, "beauty_warnings": warnings}

        try:
            data = await asyncio.to_thread(_apply)
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        rel = str(target.relative_to(Path(ctx.workspace).resolve())).replace("\\", "/")
        head = (
            f"VALIDATION FAILED — {data['failed']} formula(s) do not match the source"
            if data["failed"]
            else "reproduced + validated"
        )
        out = (
            f"{head}: {data['applied']['formulas']} formula(s) + "
            f"{data['applied']['formats']} formatted cell(s) on {data['sheet']} of {rel}"
        )
        # Beauty extras surface only when the spec asked for them — a legacy
        # spec's output line reads exactly as it always has.
        if data["charts_added"]:
            out += f" + {data['charts_added']} chart(s)"
        if data["beauty_warnings"]:
            out += "\n" + "\n".join(f"warning: {w}" for w in data["beauty_warnings"])
        # ABSOLUTE too (the v1.153.2 rule) — same reason as excel_edit above.
        _abs = str(target.resolve())
        out += f"\nSaved to: {_abs}"
        # Idea 30-c: a cell this call wrote whose result the turn read (or
        # worked out), and which did not hold that value before, keeps its
        # link in the file beside the workbook.
        def _keep() -> "dict[str, Any] | None":
            # On the worker, as the cleaning: one entry per cell of the spec.
            written = {
                (str(data["sheet"]), str(ref).replace("$", "").upper())
                for ref, entry in spec["cells"].items()
                if isinstance(entry, dict) and isinstance(entry.get("formula"), str)
            }
            if not written:
                return None
            return _doc_links.keep(ctx, target, None, writer=self.name, cells=written,
                                   before=links.get("before"))

        kept = await asyncio.to_thread(_keep)
        out += _doc_links.kept_words(kept)
        return ToolResult(ok=True, output=out, data={
            "path": rel, "abs_path": _abs, **data, **({"figure_links": kept} if kept else {})})


@marks_its_failures
class ExcelAccountsDiffTool(Tool):
    name = "excel_accounts_diff"
    reversibility = Reversibility.READONLY
    returns_untrusted_content = True
    description = (
        "Compare the ACCOUNT LABELS of two sheets (or two versions of a "
        "statement): which accounts were added, removed, or moved to a "
        "different row. Use it when a financial statement changed to see "
        "exactly which label-anchored ranges a working formula must absorb — "
        "then rebuild the formula from the new rows and prove it with "
        "excel_formula_check. Any policy-allowed paths."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path_a": {"type": "string", "description": "The ORIGINAL workbook"},
            "sheet_a": {"type": "string"},
            "path_b": {"type": "string", "description": "The CURRENT workbook (default: path_a)"},
            "sheet_b": {"type": "string"},
            "label_column": {"type": "string", "description": "Account-label column (default A)"},
        },
        "required": ["path_a"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        def _gate_diff() -> "tuple[Path, Path, bool, str]":
            p_a = _resolve_read_path(str(args.get("path_a", "")), ctx)
            p_b = _resolve_read_path(str(args.get("path_b") or args.get("path_a", "")), ctx)
            for p in (p_a, p_b):
                ok, reason = fs_read_ok(str(p))
                if not ok:
                    return p_a, p_b, False, f"read denied: {reason}"
                w_ok, w_err = _excel_wall_check_path(p, ctx)
                if not w_ok:
                    return p_a, p_b, False, w_err
                if p.suffix.lower() not in (".xlsx", ".xlsm"):
                    return p_a, p_b, False, f"not an Excel workbook: {p.name}"
            return p_a, p_b, True, ""

        pa, pb, diff_ok, diff_err = await asyncio.to_thread(_gate_diff)
        if not diff_ok:
            return ToolResult(ok=False, error=diff_err)
        for p in (pa, pb) if pb != pa else (pa,):
            wb_ok, wb_err = await asyncio.to_thread(_excel_wall_check_workbook, p, ctx)
            if not wb_ok:
                return ToolResult(ok=False, error=wb_err)

        def _labels(path: Path, sheet: "str | None") -> dict[str, int]:
            from openpyxl import load_workbook
            from openpyxl.utils import column_index_from_string

            _check_excel_ooxml(path)
            wb = load_workbook(str(path), data_only=True, read_only=True)
            ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.active
            li = column_index_from_string(
                str(args.get("label_column") or "A").strip().upper()
            )
            out: dict[str, int] = {}
            for r, row in enumerate(ws.iter_rows(min_col=li, max_col=li,
                                                 values_only=True), start=1):
                if r > 5000:
                    break
                v = row[0]
                label = str(v).strip() if v is not None else ""
                if label and label not in out:  # first occurrence anchors
                    out[label] = r
            wb.close()
            return out

        try:
            a = await asyncio.to_thread(_labels, pa, args.get("sheet_a"))
            b = await asyncio.to_thread(
                _labels, pb, args.get("sheet_b") or args.get("sheet_a")
            )
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        added = sorted((lbl, r) for lbl, r in b.items() if lbl not in a)
        removed = sorted((lbl, r) for lbl, r in a.items() if lbl not in b)
        moved = sorted(
            (lbl, a[lbl], b[lbl]) for lbl in a if lbl in b and a[lbl] != b[lbl]
        )
        lines = [
            f"accounts: {len(a)} before, {len(b)} now — "
            f"{len(added)} added, {len(removed)} removed, {len(moved)} moved"
        ]
        lines += [f"+ {lbl} (row {r})" for lbl, r in added[:20]]
        lines += [f"- {lbl} (was row {r})" for lbl, r in removed[:20]]
        lines += [f"~ {lbl}: row {r1} → {r2}" for lbl, r1, r2 in moved[:20]]
        if added or removed or moved:
            lines.append(
                "Update label-anchored ranges to the NEW rows, then prove the "
                "updated formula with excel_formula_check before writing it."
            )
        diff_out = "\n".join(lines)
        for p in (pa, pb):
            w_ok, w_err = await asyncio.to_thread(_excel_wall_check_text, p, diff_out, ctx)
            if not w_ok:
                return ToolResult(ok=False, error=w_err)
        return ToolResult(ok=True, output=diff_out, data={
            "added": [{"label": lbl, "row": r} for lbl, r in added],
            "removed": [{"label": lbl, "row": r} for lbl, r in removed],
            "moved": [{"label": lbl, "from": r1, "to": r2} for lbl, r1, r2 in moved],
            "labels_now": b,
        })


def excel_tools() -> list[Tool]:
    return [
        ExcelReadTool(), ExcelEditTool(), ExcelProfileTool(), ExcelQueryTool(),
        ExcelFormulaCheckTool(), ExcelSheetSpecTool(), ExcelApplySpecTool(),
        ExcelAccountsDiffTool(),
    ]
