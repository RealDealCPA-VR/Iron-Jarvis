"""Document tools (§19).

Four tools that let agents work with a user's real files:

* ``read_document``     — extract text from ANY local path (reading the user's
  real files is the point), absolute or workspace-relative.
* ``write_document``    — create a document WITHIN the session workspace only.
* ``extract_pdf``       — read_document specialised to PDFs.
* ``convert_document``  — read any supported source and re-write it as any
  supported target format (csv<->xlsx keep real rows/cells).

``document_tools()`` is a plain factory (no platform needed).
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import re
from pathlib import Path
from typing import Any

from ..core.events import EventType
from ..core.fs_policy import fs_read_ok
from ..tools.base import (
    Reversibility,
    Tool,
    ToolContext,
    ToolResult,
    marks_its_failures,
    safe_path,
    unwritable_workspace_error,
)
from ..tools.undo import make_file_descriptor, revert_workspace_file, sha256_bytes
from . import doc_links as _doc_links
from .lint import lint_document
from .pdf_markdown import MARKITDOWN_SUFFIXES, document_to_markdown
from .readers import SUPPORTED_READ, _decode_bytes, extract_text
from .writers import SUPPORTED_WRITE, write_document

#: Cap on tool output to keep large documents from flooding the context window.
_MAX_OUTPUT = 16_000
_WALL_CHUNK_CHARS = 3500
_WALL_CHUNK_STEP = 3300


def _cmap_non_empty(cmap: Any) -> bool:
    return bool(
        getattr(cmap, "confirmed", None)
        or getattr(cmap, "waiting", None)
        or getattr(cmap, "names", None)
        or getattr(cmap, "waiting_names", None)
    )


def _wall_context(ctx: ToolContext) -> tuple[bool, Any, Any, str]:
    """Return ``(active, turn, cmap, err)`` for Client Wall checks whenever
    ``not wall.on_owner_screen()`` and either ``not turn.ok`` or a client wall
    rule can apply (outside, owner, spans, non-empty client map, or folder_key).
    Fails closed when the Client Wall cannot be loaded. BLOCKING."""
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
            return True, turn, None, "The Client Wall could not be verified, so this file was not read."
    except Exception:  # noqa: BLE001 — fail closed when unreadable
        if engine is None and not strict:
            return False, turn, None, ""
        return True, turn, None, "The Client Wall could not be verified, so this file was not read."
    if not (strict or _cmap_non_empty(cmap) or bool(getattr(turn, "folder_key", ""))):
        return False, turn, None, ""
    return True, turn, cmap, ""


def _wall_may_tell_chunked(
    wall: Any,
    turn: Any,
    cmap: Any,
    *,
    folder: str = "",
    title: str = "",
    files: list[str] | tuple[str, ...] = (),
    text: str = "",
) -> bool:
    full = str(text or "")
    if not wall.may_tell(
        turn, cmap, folder=folder, title=title, files=files, snippet=full[:_WALL_CHUNK_CHARS]
    ):
        return False
    if len(full) <= _WALL_CHUNK_CHARS:
        return True
    pos = _WALL_CHUNK_STEP
    while pos < len(full):
        if not wall.may_tell(
            turn, cmap, folder=folder, title="", files=(), snippet=full[pos : pos + _WALL_CHUNK_CHARS]
        ):
            return False
        pos += _WALL_CHUNK_STEP
    return True


def _wall_slug_ok(wall_mod: Any, turn: Any, cmap: Any, label: str) -> bool:
    """Unslugified client-name guard for file/folder stems & segments (C22-B6)."""
    spaced = " ".join(re.sub(r"[-_.]+", " ", str(label or "")).split())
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


def _wall_check_path(path: Path, ctx: ToolContext, *, is_dir: bool = False) -> tuple[bool, str]:
    """Verify *path* against the active Client Wall (both as written and
    resolved, including unslugified filename stems and path segments, C22-B6).
    BLOCKING."""
    from ..workmap.clients import wall

    active, turn, cmap, err = _wall_context(ctx)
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
        return False, "That path could not be verified against the Client Wall."
    for cand in candidates:
        if is_dir:
            if not wall.may_tell(turn, cmap, folder=str(cand), title=cand.name):
                return False, "That folder belongs to a client and cannot be shared here."
            if not _wall_slug_ok(wall, turn, cmap, cand.name) or any(
                part and not _wall_slug_ok(wall, turn, cmap, part) for part in cand.parts
            ):
                return False, "That folder belongs to a client and cannot be shared here."
        else:
            if not wall.may_tell(
                turn, cmap, folder=str(cand.parent), title=cand.stem, files=[str(cand)]
            ):
                return False, "That document belongs to a client and cannot be shared here."
            if (
                not _wall_slug_ok(wall, turn, cmap, cand.stem)
                or not _wall_slug_ok(wall, turn, cmap, cand.name)
                or any(part and not _wall_slug_ok(wall, turn, cmap, part) for part in cand.parts)
            ):
                return False, "That document belongs to a client and cannot be shared here."
    return True, ""


def _wall_check_text(path: Path, text: str, ctx: ToolContext) -> tuple[bool, str]:
    """Verify extracted document *text* against the active Client Wall in
    overlapping chunks (no length cap). BLOCKING."""
    from ..workmap.clients import wall

    active, turn, cmap, err = _wall_context(ctx)
    if not active:
        return True, ""
    if err:
        return False, err
    if not _wall_may_tell_chunked(
        wall,
        turn,
        cmap,
        folder=str(path.parent),
        title=path.stem,
        files=[str(path)],
        text=str(text or ""),
    ):
        return False, "That document references client work and cannot be shared here."
    return True, ""


def _wall_check_full_file(path: Path, ctx: ToolContext) -> tuple[bool, str]:
    """When the Client Wall is active and a reader was asked for a page/sheet
    slice, verify the ENTIRE file's text so a client header on page 1 or sheet 1
    cannot be bypassed by slicing page 2 / sheet 2. Fail closed on read errors.
    BLOCKING."""
    active, _turn, _cmap, err = _wall_context(ctx)
    if not active:
        return True, ""
    if err:
        return False, err
    try:
        full_text = str(extract_text(path) or "")
    except ValueError as exc:
        # H-31 (review 8): an encrypted/password-protected file cannot be read
        # by anyone and leaks no content; surface the honest lock refusal
        # (never quoting file content) instead of claiming a Client Wall error.
        msg = str(exc)
        if "password-protected" in msg.lower():
            return False, msg
        return False, "That document could not be verified against the Client Wall."
    except Exception:  # noqa: BLE001 — fail closed when whole document cannot be checked
        return False, "That document could not be verified against the Client Wall."
    return _wall_check_text(path, full_text, ctx)


def _wall_check_existing_target(path: Path, ctx: ToolContext) -> tuple[bool, str]:
    """C9-A1 (P0): Verify a write/output target path (and its existing text if
    a file is already there) against the active Client Wall. BLOCKING."""
    ok, err = _wall_check_path(path, ctx, is_dir=False)
    if not ok:
        return False, err
    if not path.is_file():
        return True, ""
    active, _turn, _cmap, cerr = _wall_context(ctx)
    if not active:
        return True, ""
    if cerr:
        return False, cerr
    if path.suffix.lower() in SUPPORTED_READ:
        return _wall_check_full_file(path, ctx)
    try:
        if path.stat().st_size > 4 * 1024 * 1024:
            return False, "That document could not be verified against the Client Wall."
        raw = path.read_bytes()
        if b"\x00" in raw and raw[:2] not in (b"\xff\xfe", b"\xfe\xff"):
            return True, ""
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — fail closed on unreadable existing target
        return False, "That document could not be verified against the Client Wall."
    return _wall_check_text(path, text, ctx)


def _pdf_wall_text(source: Path, text: str, ctx: ToolContext) -> tuple[str, str]:
    """C6-A14 (P2): For ``.pdf`` sources, include AcroForm field and note text
    (``redact._with_pdf_form_text``) in the text verified by ``_wall_check_text``.

    Preserves password-locked PDF honest refusal; fails closed if PDF form
    fields cannot be read while the Client Wall is active. BLOCKING."""
    if source.suffix.lower() != ".pdf":
        return text, ""
    try:
        from .redact import _with_pdf_form_text

        return _with_pdf_form_text(source, text), ""
    except ValueError as exc:
        msg = str(exc)
        if "password-protected" in msg.lower():
            return "", msg
        active, _turn, _cmap, err = _wall_context(ctx)
        if active:
            return "", err or "That PDF's form fields could not be verified against the Client Wall."
        return text, ""
    except Exception:  # noqa: BLE001 — fail closed when Client Wall is active
        active, _turn, _cmap, err = _wall_context(ctx)
        if active:
            return "", err or "That PDF's form fields could not be verified against the Client Wall."
        return text, ""


def _resolve_read_path(raw: str, ctx: ToolContext) -> Path:
    """Absolute paths are used as-is; relative paths resolve under the workspace.
    A path inside the model's own scratch folder is read as the same name in
    the workspace (v1.465.0, core/model_cwd)."""
    from ..core.model_cwd import remap

    p = Path(remap(raw, ctx.workspace))
    if p.is_absolute():
        return p
    return (Path(ctx.workspace) / raw)


def _truncate(text: str) -> tuple[str, bool]:
    if len(text) <= _MAX_OUTPUT:
        return text, False
    note = f"\n\n... [truncated to {_MAX_OUTPUT} of {len(text)} characters]"
    return text[:_MAX_OUTPUT] + note, True


def _answer(text: str, note: str) -> tuple[str, str, bool, "str | None"]:
    """``(output, lead, truncated, whole)`` for a document reader: its answer
    as it always was (the first ``_MAX_OUTPUT`` characters and the words that
    say so, under the note of how the text was got), and, ONLY when that cap
    cut it, the same answer uncut (``ToolResult.whole``: the intelligence
    plan, release 8). A lane that can keep a long result shows the start of
    the whole and keeps the rest (``tools/kept_results``); every other caller
    reads ``output``, exactly as before."""
    out, truncated = _truncate(text)
    whole = text if truncated else None
    lead = ""
    if note:
        lead = f"[{note}]\n" if out.strip() else ""
        out = f"[{note}]\n{out}" if out.strip() else f"[{note}]"
        if whole is not None:
            whole = f"[{note}]\n{whole}"
    return out, lead, truncated, whole


def _source_map(path: Path, raw: str, text: str, layout: dict, note: str, lead: str) -> dict:
    """``{"source_map": …}`` for a read's data (v1.549.0, idea 30-a): where
    the file's own text sits in the answer (after ``lead``, at most
    ``_MAX_OUTPUT`` characters of it) and where its pages, paragraphs or rows
    start. ``{}`` when the place of a figure cannot be told. Never raises: a
    map is never worth a failed read."""
    try:
        from .sources import source_map_for

        smap = source_map_for(
            path, raw, text, layout, note=note, start=len(lead),
            shown=min(len(text), _MAX_OUTPUT),
        )
    except Exception:  # noqa: BLE001
        return {}
    return {"source_map": smap} if smap else {}


#: What a caller is told when it asked for PAGES of a document whose text is
#: pixels. OCR transcribes pages 1..cap of the WHOLE document, so honouring the
#: request was never on offer — and doing it silently meant `page_range="3"` on
#: a 4-page scan made FOUR vision calls and returned pages 1-4 labelled with the
#: document's own numbering. On a 200-page scan an agent narrowing to one page
#: pays the full cap every time and cannot tell that it did.
_SLICE_NO_OCR_NOTE = (
    "scanned/image-only document AND a page_range was requested — OCR was "
    "SKIPPED and NOTHING was transcribed. A transcription covers the whole "
    "document (pages 1..cap) and cannot answer a page slice, so re-read this "
    "file WITHOUT page_range to have it transcribed"
)


async def _with_ocr(
    path: Path,
    text: str,
    resolver: "Any | None",
    ctx: ToolContext,
    *,
    page_range: "str | None" = None,
    tool: str = "",
) -> tuple[str, str]:
    """``(text, note)`` after the shared OCR reach point (v1.174.0).

    *tool* (the intelligence plan, release 7) is the calling tool's name.
    Armed on a chat reply ONLY because it stayed (``ctx.stayed_only``), it
    starts no new reading of a scan: the text the file has comes back, with a
    reading already made of that file when there is one, and one sentence.

    EVERY document-reading tool goes through this one call. Before it,
    ``read_document`` transcribed a scan and ``extract_pdf`` returned silence
    for the SAME file — so which capability an agent got depended on which of
    two interchangeable tools it happened to name. The measured cost of that
    was a job that spent 12 steps and renamed nothing: ``extract_pdf`` returned
    nothing, the agent retried with ``read_document``, and half the folder was
    scans.

    ``page_range`` mirrors ``readers.extract_text``'s cache guard onto the lane
    that SPENDS MONEY: a slice and a transcription are different questions, so
    the slice wins and the caller is told, in words, that no OCR happened.

    Returns ``(text, "")`` unchanged when there is nothing to recover, so a
    caller can route through it unconditionally.
    """
    from .ocr import ocr_if_unreadable

    config = getattr(ctx, "config", None)
    if resolver is not None and str(page_range or "").strip():
        try:
            wanted = await asyncio.to_thread(_no_text_layer, path, text)
        except Exception:  # noqa: BLE001 — a detection fault is simply "no OCR"
            wanted = False
        if wanted:
            return text, _SLICE_NO_OCR_NOTE
        return text, ""
    stayed = bool(tool) and tool in (getattr(ctx, "stayed_only", None) or ())
    return await ocr_if_unreadable(path, text, resolver, config=config, cached_only=stayed)


def _no_text_layer(path: Path, text: str) -> bool:
    """True when *path* carries no readable text layer (scan / image)."""
    from .ocr import needs_ocr

    return needs_ocr(path, text)


def _carries_ocr_mark(note_or_text: str) -> bool:
    """True when a note (or a served text) carries the contract marker
    :data:`ocr.OCR_MARK` — i.e. a transcription really happened.

    Judging "is this still unreadable?" by re-running ``needs_ocr`` on the text
    OCR just returned is WRONG and was measurably wrong: the transcript is not
    marked (the marker lives in the NOTE), so an image — for which ``needs_ocr``
    is True by definition — was declared "NO TEXT LAYER … nothing was scanned"
    in the same breath as "image file — text recovered via OCR", after spending
    a real vision call. The identical call then SUCCEEDED on the second run,
    because by then the readers' cache prepended a banner carrying the marker.
    Same file, same config, opposite answers.
    """
    from .ocr import OCR_MARK

    return OCR_MARK in (note_or_text or "")


#: The message a redaction path gives for a file whose text lives in PIXELS.
#: This is the highest-consequence honesty rule in the module: the patterns in
#: :mod:`.redact` run over EXTRACTED TEXT, and a scanned tax return extracts to
#: nothing — so the tools reported "no PII candidates found" and "no PII found
#: (output is an identical copy)" for a document full of SSNs. A silent clean
#: scan on a tax return is the worst possible failure here, so these paths
#: refuse loudly instead of returning a reassuring nothing.
_NO_TEXT_LAYER_MSG = (
    "this document has NO TEXT LAYER — it is a scan/photo, so its words live "
    "in the page image and NOTHING was scanned for PII. Do not report it as "
    "clean"
)


class ListFolderTool(Tool):
    name = "list_folder"
    reversibility = Reversibility.READONLY  # a listing has no side effect
    description = (
        "List a REAL folder anywhere on this machine (e.g. the user's Downloads "
        "or Documents) — name, size, modified time per entry, biggest first. Use "
        "ABSOLUTE paths for the user's actual files (the session workspace is "
        "only a scratch area). Reads are policy-gated."
    )
    permission_key = "list_folder"
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Absolute folder path (or workspace-relative)"},
            "limit": {"type": "number", "description": "Max entries (default 200)"},
            # Idea 09 (09-a): a workflow's "For each" lists a folder through
            # this tool, so the folder's read rules apply; the pattern is
            # matched BEFORE the limit, so a big folder's small PDFs are not
            # cut off by its big files.
            "pattern": {"type": "string", "description": "Only names like *.pdf"},
        },
        "required": ["path"],
    }

    #: Bounds for the folder scan (v1.167.0): an unhydrated OneDrive folder or a
    #: dead network share must neither hang the request nor spin forever. The
    #: scan runs in a thread (never on the event loop) AND stops at whichever
    #: bound hits first — and a capped scan SAYS SO (silent truncation reads as
    #: complete, the v1.153.1 lesson).
    _SCAN_CAP = 20_000
    _SCAN_DEADLINE_S = 10.0

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        def _gate_folder() -> "tuple[Path, bool, str]":
            fld = _resolve_read_path(str(args.get("path", "")), ctx)
            ok, reason = fs_read_ok(str(fld))
            if not ok:
                return fld, False, f"read denied: {reason}"
            w_ok, w_err = _wall_check_path(fld, ctx, is_dir=True)
            if not w_ok:
                return fld, False, w_err
            if not fld.is_dir():
                return fld, False, f"not a folder: {fld}"
            return fld, True, ""

        folder, gate_ok, gate_err = await asyncio.to_thread(_gate_folder)
        if not gate_ok:
            return ToolResult(ok=False, error=gate_err)
        limit = max(1, min(int(args.get("limit") or 200), 1000))
        pattern = str(args.get("pattern") or "").strip().casefold()

        def _collect() -> tuple[list[tuple[str, bool, int, float]], bool, str | None]:
            import fnmatch as _fnmatch
            import time as _time
            from ..workmap.clients import wall

            wall_active, turn, cmap, wall_err = _wall_context(ctx)
            if wall_active and wall_err:
                return [], False, wall_err

            deadline = _time.monotonic() + self._SCAN_DEADLINE_S
            out: list[tuple[str, bool, int, float]] = []
            capped = False
            try:
                for p in folder.iterdir():
                    if len(out) >= self._SCAN_CAP or _time.monotonic() > deadline:
                        capped = True
                        break
                    if pattern and not _fnmatch.fnmatchcase(p.name.casefold(), pattern):
                        continue
                    try:
                        st = p.stat()
                        is_dir = p.is_dir()
                        if wall_active:
                            try:
                                rp = p.resolve()
                            except OSError:
                                continue
                            cands = [p] if str(rp) == str(p) else [p, rp]
                            blocked = False
                            for cand in cands:
                                cand_is_dir = is_dir if cand is p else cand.is_dir()
                                if cand_is_dir:
                                    if not wall.may_tell(turn, cmap, folder=str(cand), title=cand.name):
                                        blocked = True
                                        break
                                else:
                                    if not wall.may_tell(
                                        turn,
                                        cmap,
                                        folder=str(cand.parent),
                                        title=cand.stem,
                                        files=[str(cand)],
                                    ):
                                        blocked = True
                                        break
                            if blocked:
                                continue
                        # A folder's own size is 0 on Windows and one disk block
                        # (4,096) on Linux and macOS, which sorted it above the files.
                        out.append((p.name, is_dir, 0 if is_dir else st.st_size, st.st_mtime))
                    except OSError:
                        continue
            except OSError as exc:
                return [], False, str(exc)
            out.sort(key=lambda e: e[2], reverse=True)  # biggest first
            return out, capped, None

        entries, capped, err = await asyncio.to_thread(_collect)
        if err is not None:
            return ToolResult(ok=False, error=f"could not list {folder}: {err}")
        shown = entries[:limit]
        from datetime import datetime

        lines = [
            f"{'DIR  ' if is_dir else ''}{name}  —  {size:,} bytes  —  "
            f"{datetime.fromtimestamp(mtime):%Y-%m-%d %H:%M}"
            for name, is_dir, size, mtime in shown
        ]
        header = f"{folder} — {len(entries)}{'+' if capped else ''} entries" + (
            f" (showing {len(shown)})" if len(shown) < len(entries) else ""
        )
        if capped:
            header += (
                f" — SCAN CAPPED at {len(entries)} entries/"
                f"{self._SCAN_DEADLINE_S:.0f}s; the folder holds more"
            )
        body = header + ("\n" + "\n".join(lines) if lines else "\n(empty)")
        return ToolResult(
            ok=True,
            output=body,
            data={
                "path": str(folder),
                "total": len(entries),
                "scan_capped": capped,
                # Idea 09 (09-a): the entries shown, as data, so a For each
                # works through the same names the text lists.
                "entries": [
                    {"name": name, "dir": is_dir, "size": size}
                    for name, is_dir, size, _mtime in shown
                ],
            },
        )


#: Said above a CSV file's text (v1.473.0): the cells are SHOWN with tabs.
CSV_SHOWN_NOTE = (
    "a CSV file: its cells are shown here with tabs between them; in the file "
    "itself they are separated by commas"
)


@marks_its_failures
class ReadDocumentTool(Tool):
    name = "read_document"
    reversibility = Reversibility.READONLY  # extraction has no side effect
    returns_untrusted_content = True  # a read file can carry planted instructions
    description = (
        "Extract text from a document of any type — PDF, Word (.docx), Excel "
        "(.xlsx), PowerPoint (.pptx), CSV, or plain text/code. Scanned "
        "(image-only) PDFs are OCR-transcribed via the vision model when one "
        "is available. May target ANY local path (absolute, or relative to "
        "the workspace)."
    )

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        #: () -> the platform's ModelRouter — powers the scanned-PDF OCR
        #: fallback. Optional so a bare factory (tests) still constructs.
        self._router_resolver = router_resolver
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "page_range": {
                "type": "string",
                "description": (
                    "Optional 1-based page (PDF) / slide (PPTX) slice, e.g. "
                    "'2', '1-3', '2-', '1,4-6'. Ignored by other formats."
                ),
            },
            "sheet": {
                "description": (
                    "Optional worksheet to read from an .xlsx — a sheet NAME or "
                    "0-based index. Ignored by other formats."
                ),
            },
        },
        "required": ["path"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        def _gate() -> "tuple[Path, tuple[bool, str]]":
            p = _resolve_read_path(args["path"], ctx)
            ok, why = fs_read_ok(p)
            if not ok:
                return p, (False, why)
            w_ok, w_err = _wall_check_path(p, ctx, is_dir=False)
            if not w_ok:
                return p, (False, w_err)
            return p, (True, "")

        # OFF THE LOOP (v1.499.3): the read gate resolves the path, and a path
        # on a sleeping network share can hold that for seconds.
        path, (allowed, reason) = await asyncio.to_thread(_gate)
        if not allowed:
            return ToolResult(ok=False, error=reason)
        layout: dict[str, Any] = {}
        try:
            text = await asyncio.to_thread(  # CPU-bound parse off the loop
                extract_text,
                path,
                page_range=args.get("page_range"),
                sheet=args.get("sheet"),
                layout=layout,
            )
        except Exception as exc:  # reading real files must never crash the runtime
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        raw = text
        # C12-B3: enforce the Client Wall on already-extracted native text (and
        # the full file when slicing by page_range/sheet) BEFORE invoking vision
        # OCR or writing <home>/ocr/ cache entries.
        w_pre_ok, w_pre_err = await asyncio.to_thread(_wall_check_text, path, raw, ctx)
        if not w_pre_ok:
            return ToolResult(ok=False, error=w_pre_err)
        if args.get("page_range") is not None or args.get("sheet") is not None:
            w_full_ok, w_full_err = await asyncio.to_thread(_wall_check_full_file, path, ctx)
            if not w_full_ok:
                return ToolResult(ok=False, error=w_full_err)
        # SCANNED fallback: image-only pages (and raster images) have no text
        # layer — recover via vision OCR (never the mock; the note names the
        # method) instead of handing the model empty silence about a real
        # document. Cached by content hash, so the same scan is paid for once.
        text, note = await _with_ocr(
            path, text, self._router_resolver, ctx,
            page_range=args.get("page_range"), tool=self.name,
        )
        w_text_ok, w_text_err = await asyncio.to_thread(_wall_check_text, path, text, ctx)
        if not w_text_ok:
            return ToolResult(ok=False, error=w_text_err)
        if not note and path.suffix.lower() == ".csv" and chr(9) in text:
            # v1.473.0: the reader shows a CSV's cells with TABS between them.
            # Seen live twice: the model took the file for tab-separated,
            # split each line on tabs in its script, and wrote a workbook
            # with every line in one column.
            note = CSV_SHOWN_NOTE
        out, lead, truncated, whole = _answer(text, note)
        return ToolResult(
            ok=True,
            output=out,
            data={
                "path": str(path),
                "chars": len(text),
                "truncated": truncated,
                **({"note": note} if note else {}),
                **_source_map(path, raw, text, layout, note, lead),
            },
            whole=whole,
        )


class WriteDocumentTool(Tool):
    name = "write_document"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('path',)
    reversibility = Reversibility.REVERSIBLE  # TX-01: prior file bytes are captured
    description = (
        "Create a document inside the session workspace. The file type follows "
        "the path suffix (.docx/.xlsx/.pptx/.pdf/.csv/.html/.txt/.md), or the "
        "optional `kind` override. String content is markdown-aware: '# ' "
        "headings, -/1. lists, **bold**/*italic*, ``` code fences, | pipe | "
        "tables and '---' rules become REAL headings, lists, tables and slides "
        "in .docx/.pdf/.pptx/.html (plain text still works everywhere). A list "
        "of rows (list[list]) writes spreadsheet/CSV rows, and .xlsx also "
        "accepts {'sheets': {name: rows}} for a multi-sheet workbook. For a "
        "POLISHED .docx/.xlsx pick a `theme` (never write styling code) and "
        "optionally pass `options`; an .xlsx sheet value may be {'rows': "
        "[...], 'charts': [{type: bar/line/pie, title, data_range, "
        "categories_range, anchor}]} for engine-drawn charts. Every "
        ".docx/.xlsx write is QA-linted (empty sections, zero-row tables, "
        "error cells...) and findings are reported back — fix and rewrite "
        "when they matter. A .chart.json path saves ```chart JSON; a line "
        "![title](x.chart.json) places it."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {
                "description": (
                    "A string (markdown renders as rich formatting; plain text "
                    "becomes paragraphs/lines), a list of rows for "
                    "spreadsheet/CSV output, or {'sheets': {name: rows}} for a "
                    "multi-sheet .xlsx (a sheet value may also be {'rows': "
                    "[...], 'charts': [...]})."
                )
            },
            "kind": {
                "type": "string",
                "description": "Optional format override, e.g. 'pdf' or 'docx'.",
            },
            "theme": {
                "type": "string",
                # Must mirror themes.THEME_NAMES — pinned by the beauty tests.
                "enum": ["professional", "minimal", "warm"],
                "description": (
                    "Named look for .docx/.xlsx — the engine applies fonts, "
                    "colors, header fills and margins. Just pick one."
                ),
            },
            "options": {
                "type": "object",
                "description": (
                    "Beauty options. .docx: cover (bool title page from the "
                    "first '# ' heading), subtitle, header_text, footer "
                    "('page-numbers', or text where '{page}' becomes the live "
                    "page number). .xlsx: autosize (bool, default on with a "
                    "theme), freeze_header (bool), banded (bool), "
                    "number_formats ({column letter: Excel format, e.g. "
                    "{'B': '#,##0.00'}})."
                ),
            },
            "base_sha256": {
                "type": "string",
                "description": "Given with a selected chart.",
            },
        },
        "required": ["path", "content"],
    }

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> "dict[str, Any] | None":
        """Snapshot the inverse: prior RAW bytes when overwriting an existing
        document (``file_restore``), else a delete of the created file
        (``file_delete``). Documents are binary, so ``mode`` is ``raw`` and no
        ``post_sha256`` is predicted (the writer's exact bytes aren't known before
        it runs) — the pre-image still restores the prior file faithfully."""
        try:
            target = safe_path(ctx.workspace, args["path"])
        except Exception:
            return None

        # ONE hop for the whole hook, not just the read. The read was already
        # offloaded here, but `make_file_descriptor` sha256s the same payload and
        # — above INLINE_MAX_BYTES (8 KB, so every real document) — WRITES the
        # pre-image to <home>/undo/, both of which stayed on the loop. Same shape
        # as tools/builtins.py:369-402.
        def _capture() -> "dict[str, Any] | None":
            w_ok, _w_err = _wall_check_existing_target(target, ctx)
            if not w_ok:
                return None
            if target.is_file():
                try:
                    prior = target.read_bytes()
                except OSError:
                    return None
                return make_file_descriptor(
                    ctx.config.home,
                    kind="file_restore",
                    path=args["path"],
                    mode="raw",
                    prior_bytes=prior,
                    pre_sha256=sha256_bytes(prior),
                )
            return make_file_descriptor(
                ctx.config.home,
                kind="file_delete",
                path=args["path"],
                mode="raw",
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        res = await revert_workspace_file(undo, ctx)
        if res.ok:
            # Idea 30-c: the figure links beside the file follow the Undo.
            await asyncio.to_thread(_doc_links.after_undo_of, undo, ctx)
        return res

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # Fold the flat `theme` shortcut into the options dict; with neither,
        # options stays None and the writer takes its exact legacy path.
        opts = dict(args["options"]) if isinstance(args.get("options"), dict) else {}
        if str(args.get("theme") or "").strip():
            opts["theme"] = str(args["theme"]).strip()
        warns: list[str] = []
        written: dict[str, Any] = {}
        placed: list[dict[str, Any]] = []

        def _clean_and_write() -> Path:
            # Idea 30-c (D-30.2): a figure link a model put in the content or
            # the options is turned back into its words: the file holds none.
            # Here, on the worker: the cleaning walks every string of a
            # content that may hold 40,000 rows.
            written["content"] = _doc_links.clean(args["content"])
            cleaned = _doc_links.clean(opts) if opts else opts
            # Idea 34-c: a saved chart placed by a line ![title](x.chart.json),
            # read (through the read gate) BEFORE anything is written.
            content, wanted = _place_charts(written["content"], target, args.get("kind"), ctx)
            pictures = [w for w in wanted if w["how"] != "table"]
            # A Word document's pictures go in after the write, and a web
            # page's are looked for in what was written; what was there before
            # is held so a placeholder or an undrawn picture never reaches the
            # user.
            prior = target.read_bytes() if pictures and target.is_file() else None
            out = write_document(
                target,
                content,
                kind=args.get("kind"),
                options=cleaned or None,
                warnings=warns,
            )
            if pictures:
                try:
                    done = _put_chart_pictures(out, pictures) | _html_pictures_drawn(out, pictures)
                except BaseException:
                    _put_back(out, prior)
                    raise
                placed.extend(w for w in wanted if w["how"] == "table" or w["token"] in done)
            else:
                placed.extend(wanted)
            return out

        try:
            target = await asyncio.to_thread(safe_path, ctx.workspace, args["path"])
            w_ok, w_err = await asyncio.to_thread(_wall_check_existing_target, target, ctx)
            if not w_ok:
                return ToolResult(ok=False, error=w_err)
            from .chart_file import is_chart_file

            if is_chart_file(target):
                return await self._save_chart(args, ctx, target)
            # The render is CPU-bound (docx/xlsx/pdf generation) — off the loop,
            # exactly as ConvertDocumentTool always did (v1.167.0: a 40k-row
            # workbook rendered inline froze the whole daemon for ~2s, the
            # "Daemon offline" class the v1.153.1 hard rule exists to prevent).
            def _write_and_stat() -> "tuple[Path, str, int, str]":
                o = _clean_and_write()
                ws_res = Path(ctx.workspace).resolve()
                r = str(o.relative_to(ws_res)).replace("\\", "/")
                sz = o.stat().st_size
                return o, r, sz, str(target.resolve())

            out, rel, size, _abs = await asyncio.to_thread(_write_and_stat)
        except PermissionError as exc:
            # v1.228.0: the OS refusing the write used to reach the model as
            # "Permission denied: '...\\.<name>.docx.tmp-4711'" — a hidden
            # sibling temp file nobody can act on. Name the folder instead.
            return ToolResult(
                ok=False, error=unwritable_workspace_error(exc, ctx.workspace)
            )
        except ChartPlaceRefused as exc:
            return ToolResult(ok=False, error=f"{exc}, so nothing was written")
        except Exception as exc:
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        # Self-review QA (v1.134.0): lint the written .docx/.xlsx and SURFACE
        # the findings — no refinement round here, the CALLING agent is the
        # refiner (it has the content and can rewrite); other formats have no
        # linter and get no lint chatter. QA must never fail a landed write.
        try:
            lint = await asyncio.to_thread(lint_document, out, kind=args.get("kind"))
        except Exception:  # noqa: BLE001 — pragma: no cover (lint never raises)
            lint = None
        qa_line = ""
        if lint is not None:
            if lint["findings"]:
                n_err = sum(1 for f in lint["findings"] if f["severity"] == "error")
                shown = lint["findings"][:12]
                qa_line = (
                    f"\nqa lint: {n_err} error(s), "
                    f"{len(lint['findings']) - n_err} warning(s)"
                    + "".join(
                        f"\n- [{f['severity']}] {f['code']} {f['where']}: {f['detail']}"
                        for f in shown
                    )
                    + (
                        f"\n- ...and {len(lint['findings']) - len(shown)} more"
                        if len(lint["findings"]) > len(shown)
                        else ""
                    )
                )
            else:
                qa_line = "\nqa lint: clean"
        # v1.465.0: a workbook's totals, and anything worth a look in what was
        # just written, in the same answer (a workbook with no formula adds
        # nothing and costs nothing).
        sheet_line, sheet_data = "", {}
        if out.suffix.lower() == ".xlsx":
            from .excel_map import written_summary

            text, sheet_data = await asyncio.to_thread(written_summary, out)
            sheet_line = f"\n{text}" if text else ""
        # Idea 30-c: the figures this call wrote that the turn read (or worked
        # out) keep their links in the file beside it (never in the file);
        # what it wrote is keyed on the worker too.
        kept = await asyncio.to_thread(
            _doc_links.keep, ctx, out, written=written.get("content"), writer=self.name,
        )
        return ToolResult(
            ok=True,
            output=f"wrote {size} bytes to {_abs}"
            + ("".join(f"\nwarning: {w}" for w in warns))
            + sheet_line
            + qa_line
            + _placed_words(placed)
            + _doc_links.kept_words(kept),
            data={
                "path": rel,
                "abs_path": _abs,
                "bytes": size,
                **({"charts_placed": [c["name"] for c in placed]} if placed else {}),
                **({"figure_links": kept} if kept else {}),
                **({"warnings": warns} if warns else {}),
                **({"workbook": sheet_data} if sheet_data else {}),
                **({"lint": lint} if lint is not None else {}),
            },
        )


    async def _save_chart(self, args: dict[str, Any], ctx: ToolContext, target: Path) -> ToolResult:
        """Idea 34-c: a chart saved as a ``.chart.json`` file (the fence's
        JSON, checked by ``chart_file.clean_chart``), checked and written under
        the file's one lock: a chart changed since it was selected
        (``base_sha256``) is refused, the chart as it was is kept as a version
        first, and the new one is a version made by Jarvis."""
        from . import versions
        from .chart_file import TYPE_WORDS, ChartRefused, chart_bytes, clean_chart, title_of

        try:
            chart = clean_chart(args.get("content"))
            data = chart_bytes(chart)
        except ChartRefused as exc:
            return ToolResult(ok=False, error=f"{exc}, so nothing was written")
        base = str(args.get("base_sha256") or "").strip().lower()
        engine, home = ctx.engine, ctx.config.home

        def _run() -> "tuple[bool, Any]":
            from ..tools.base import atomic_write_bytes

            with versions.file_lock(target):
                existed = target.is_file()
                if existed:
                    if base and sha256_bytes(target.read_bytes()) != base:
                        raise ChartRefused(
                            "the chart changed after it was selected, so nothing was written. "
                            "Open it again on the canvas and select it"
                        )
                    if versions.keep_current(engine, home, target) is None:
                        raise ChartRefused(
                            "the chart as it is now could not be kept as a version first, so "
                            "nothing was written"
                        )
                elif base:
                    raise ChartRefused("the chart that was selected is not there any more, so nothing was written")
                target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(target, data)
                row = versions.record(
                    engine, home, target, data, made_by="jarvis",
                    turn_id=getattr(ctx, "turn_id", "") or "",
                    words=("changed the chart" if existed else "made the chart"),
                )
                return existed, row

        try:
            existed, row = await asyncio.to_thread(_run)
        except ChartRefused as exc:
            return ToolResult(ok=False, error=str(exc))
        except PermissionError as exc:
            return ToolResult(ok=False, error=unwritable_workspace_error(exc, ctx.workspace))
        _abs = str(target.resolve())
        try:
            await ctx.event_bus.publish("document.version", {"path": _abs, "n": getattr(row, "n", 0)})
        except Exception:  # noqa: BLE001 — the canvas also reads it when it opens
            pass
        rel = str(target.relative_to(Path(ctx.workspace).resolve())).replace("\\", "/")
        kept = f" Kept as version {row.n}." if row is not None else " No version could be kept."
        title = title_of(chart)
        return ToolResult(
            ok=True,
            output=(
                f"{'changed' if existed else 'saved'} the {TYPE_WORDS[chart['type']]} "
                f"\u201c{title}\u201d in {_abs}.{kept} It opens on the canvas beside the chat; "
                f"to put it in a document, write a line ![{title}]({target.name}) there."
            ),
            data={"path": rel, "abs_path": _abs, "bytes": len(data), "chart": chart,
                  "version": getattr(row, "n", None)},
            created_paths=None if existed else [_abs],
        )


class ChartPlaceRefused(ValueError):
    """A chart a document places could not be read; nothing is written."""


#: Idea 34-c: the kinds of file that get a placed chart as a PICTURE; any
#: other kind gets its numbers as a table.
_PICTURE_KINDS = ("docx", "html", "htm")
_CHART_PLACEHOLDER = "IJCHARTPLACE"
_CHART_TOKEN = _CHART_PLACEHOLDER + "{n}"
_MAX_PLACED = 20


def _place_charts(content: Any, target: Path, kind: Any, ctx: ToolContext) -> "tuple[Any, list[dict[str, Any]]]":
    """Idea 34-c: every line ``![title](x.chart.json)`` of a markdown *content*
    replaced by the chart it names: a placeholder for a Word document (the
    picture goes in after the write, :func:`_put_chart_pictures`), the picture
    itself for a web page, and the chart's numbers as a table for any other
    kind. Each chart is read through the read gate; one that cannot be read
    raises :class:`ChartPlaceRefused` before anything is written. BLOCKING."""
    import base64
    import html as html_mod

    from .chart_file import PLACE_RX, STRAY_RX, ChartRefused, chart_table, read_chart, render_png, title_of

    if not isinstance(content, str) or ".chart.json" not in content.lower():
        return content, []
    fmt = str(kind or target.suffix.lstrip(".")).lower().lstrip(".")
    if fmt in ("xlsx", "xlsm", "csv", "json", "yaml", "yml"):
        return content, []
    wanted: list[dict[str, Any]] = []
    # The same test as writers._write_html: a whole page is written untouched.
    from .writers import is_whole_page

    page = fmt in ("html", "htm") and is_whole_page(content)

    def one(m: "re.Match[str]") -> str:
        if len(wanted) >= _MAX_PLACED:
            raise ChartPlaceRefused(f"a document places at most {_MAX_PLACED} charts")
        raw = m.group(2).strip()
        p = Path(raw) if Path(raw).is_absolute() else Path(ctx.workspace) / raw
        ok, why = fs_read_ok(str(p))
        if not ok:
            raise ChartPlaceRefused(f"the chart {raw} may not be read ({why})")
        w_ok, w_err = _wall_check_path(p, ctx, is_dir=False)
        if not w_ok:
            raise ChartPlaceRefused(f"the chart {raw} may not be read ({w_err})")
        try:
            chart = read_chart(p)
        except FileNotFoundError:
            raise ChartPlaceRefused(f"there is no chart {raw}") from None
        except (ChartRefused, OSError) as exc:
            raise ChartPlaceRefused(f"the chart {raw} could not be read: {exc}") from None
        wt_ok, wt_err = _wall_check_text(p, json.dumps(chart, default=str), ctx)
        if not wt_ok:
            raise ChartPlaceRefused(f"the chart {raw} may not be read ({wt_err})")
        title = m.group(1).strip() or title_of(chart)
        entry = {"name": p.name, "title": title, "chart": chart, "token": _CHART_TOKEN.format(n=len(wanted) + 1)}
        if fmt == "docx":
            wanted.append({**entry, "how": "docx"})
            return _own_block(content, m, entry["token"])
        if fmt in ("html", "htm"):
            png = base64.b64encode(render_png(chart)).decode("ascii")
            wanted.append({**entry, "how": "html", "src": f"data:image/png;base64,{png}"})
            if page:
                # A whole page is written as it is, with no markdown step:
                # the picture goes in as the page's own <img> element.
                alt = html_mod.escape(title, quote=True)
                return _own_block(content, m, f'<img src="data:image/png;base64,{png}" alt="{alt}">')
            # A bracket in the title would end the markdown picture early.
            alt = title.replace("[", "(").replace("]", ")")
            return _own_block(content, m, f"![{alt}](data:image/png;base64,{png})")
        wanted.append({**entry, "how": "table"})
        return _own_block(content, m, chart_table(chart))

    out = PLACE_RX.sub(one, content)
    stray = STRAY_RX.search(out)
    if stray:
        raw = stray.group(1).strip()
        raise ChartPlaceRefused(
            f"the chart {raw} is not on a line of its own (write it as a line ![title]({raw}))"
        )
    return out, wanted


def _own_block(content: str, m: "re.Match[str]", block: str) -> str:
    """*block* (a placeholder, a picture or a numbers table) standing in for
    the chart line *m* of *content*, with a blank line above and below it
    wherever the line next to it holds words: markdown runs a line with no
    blank line around it into its neighbours' paragraph (or into the table
    above it as one more row), and the placeholder would never be found."""
    before = content[: m.start()]
    after = content[m.end():]
    above = before[:-1].rsplit("\n", 1)[-1] if before else ""
    below = after[1:].split("\n", 1)[0] if after else ""
    return ("\n" if above.strip() else "") + block + ("\n" if below.strip() else "")


def _put_chart_pictures(path: Path, wanted: "list[dict[str, Any]]") -> "set[str]":
    """Idea 34-c: each placeholder paragraph of the Word document *path*
    (in the body or a table's cell) becomes its chart, drawn on this PC
    (``chart_file.render_png``), centred, 6 inches wide, its title as the
    picture's alternative text. Saved beside, then swapped. Returns the
    placeholders replaced; one left anywhere in the document raises
    :class:`ChartPlaceRefused` with nothing saved. BLOCKING."""
    todo = [w for w in wanted if w["how"] == "docx"]
    if not todo:
        return set()
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Inches
    from docx.text.paragraph import Paragraph

    from ..tools.base import atomic_target
    from .chart_file import render_png
    from .readers import _check_ooxml_unpacked_size

    _check_ooxml_unpacked_size(path, "DOCX")
    doc = docx.Document(str(path))
    by_token = {w["token"]: w for w in todo}
    done: set[str] = set()
    paras = [Paragraph(p, doc._body) for p in doc.element.body.iter(qn("w:p"))]
    for para in paras:
        w = by_token.get(para.text.strip())
        if w is None or w["token"] in done:
            continue
        done.add(w["token"])
        para.clear()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        para.add_run().add_picture(io.BytesIO(render_png(w["chart"])), width=Inches(6.0))
        for pr in para._p.iter("{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr"):
            pr.set("descr", w["title"])
            pr.set("title", w["title"])
    left = [w for w in todo if w["token"] not in done]
    if left or any(_CHART_PLACEHOLDER in para.text for para in paras):
        names = ", ".join(sorted({w["name"] for w in (left or todo)}))
        raise ChartPlaceRefused(f"the chart {names} could not be put in the document as a picture")
    with atomic_target(path) as tmp:
        doc.save(str(tmp))
    return done


#: Elements whose content a browser never draws as the page's own pictures:
#: text (script, style, a text box, a title, raw-text elements), a template,
#: another document (iframe), what shows only when the thing itself cannot
#: (a video's, an audio's, a canvas's, an object's fallback), and SVG or
#: MathML, where an ``<img>`` is not an HTML picture.
_HTML_UNDRAWN = frozenset({
    "script", "style", "textarea", "title", "template", "noscript", "xmp", "iframe", "noembed",
    "noframes", "video", "audio", "canvas", "object", "svg", "math", "select", "head",
    # H-37 review: hidden by the browser's own style sheet (datalist, rp), or
    # a frame set, whose pictures a browser never draws.
    "datalist", "rp", "frameset",
})
#: What a browser keeps in ``<head>``; any other start tag closes the head
#: (``</head>`` may be left out), so what follows is the body's.
_HTML_HEAD_PARTS = frozenset({
    "html", "head", "base", "basefont", "bgsound", "link", "meta", "noframes", "script", "style",
    "template", "title", "noscript",
})
#: Start tags that close an open ``<p>`` first (``</p>`` may be left out).
_HTML_CLOSES_P = frozenset({
    "address", "article", "aside", "blockquote", "center", "details", "dialog", "dir", "div", "dl",
    "dd", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5",
    "h6", "header", "hgroup", "hr", "li", "listing", "main", "menu", "nav", "ol", "p", "pre",
    "search", "section", "summary", "table", "ul", "xmp",
})
#: An open ``<p>`` behind one of these is not closed by a block inside it.
_HTML_P_SCOPE = frozenset({
    "applet", "button", "caption", "html", "marquee", "object", "table", "td", "template", "th",
})
#: Elements that never have content (no end tag to wait for).
_HTML_VOID = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
    "track", "wbr",
})
#: A style that hides what it is on (inline, or anywhere in a style sheet).
_HTML_HIDES = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse)|content-visibility\s*:\s*hidden"
    r"|opacity\s*:\s*0*(?:\.0*)?\s*%?\s*(?:[;!}]|$)"
    # H-37 review: ``filter: opacity(0)`` (or 0%) hides it too.
    r"|filter\s*:[^;}]*\bopacity\(\s*0*(?:\.0*)?\s*%?\s*\))",
    re.I,
)
_CSS_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)


def _css_hides(css: str) -> "str | None":
    """Why the CSS *css* may hide a picture ("" when it plainly hides it),
    or None when it hides nothing this reads. An escape (``\\64isplay``)
    or an ``@import`` cannot be read: it may hide."""
    text = _CSS_COMMENT.sub("", css or "")
    if "\\" in text or "@import" in text.lower():
        return "a style on the page that cannot be read could hide it"
    return "" if _HTML_HIDES.search(text) else None


def _html_drawn_srcs(text: str) -> "tuple[list[str], str]":
    """H-37 (34-c validator): ``(srcs, unsure)``: the ``src`` of every
    ``<img>`` a browser DRAWS in the web page *text*, parsed
    (``html.parser``), never by a pattern: not inside an attribute value, a
    comment or any :data:`_HTML_UNDRAWN` element; not under ``hidden``,
    ``popover``, a style that hides it (``_css_hides``), a closed
    ``<dialog>`` or a closed ``<details>`` (outside its ``<summary>``);
    nothing after ``<plaintext>``. A head or paragraph left open is closed
    where a browser closes it (``_close_implied``). Where the page could change or hide what
    it shows in ways this does not read, it counts NOTHING and ``unsure``
    says why (any script or ``on…`` handler: it could change the page, and
    a script holding ``<!--`` keeps a later ``</script>`` in the script for
    a browser but not for this parser; a style sheet that hides anything;
    another style sheet it links; an end tag that closes a hidden part out
    of order, which a browser may not do): the write is refused in words,
    never said "placed"."""
    from html.parser import HTMLParser

    class _Pictures(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            #: (tag, its children hidden, its <summary> hidden)
            self.stack: list[tuple[str, bool, bool]] = []
            self.srcs: list[str] = []
            self.stopped = False
            self.unsure = ""

        def _doubt(self, why: str) -> None:
            self.unsure = self.unsure or why

        def _close_implied(self, tag: str) -> None:
            """What a browser closes itself before ``tag`` starts: the head
            at the first part of the body, an open paragraph at a block.
            Only when nothing a browser reads as text or never draws is open
            inside them (``<head><noscript><img>``: a browser with scripts
            on reads the noscript's tags as text), so a part this parser
            cannot follow stays hidden (fail closed)."""
            if not self.stack:
                return
            if self.stack[-1][0] == "head" and tag not in _HTML_HEAD_PARTS:
                self.stack.pop()
            if tag in _HTML_CLOSES_P:
                for i in range(len(self.stack) - 1, -1, -1):
                    t = self.stack[i][0]
                    if t == "p":
                        del self.stack[i:]
                        break
                    if t in _HTML_P_SCOPE or t in _HTML_UNDRAWN:
                        break

        def handle_starttag(self, tag: str, attrs: "list[tuple[str, str | None]]") -> None:
            if self.stopped:
                return
            if tag == "plaintext":
                self.stopped = True
                return
            self._close_implied(tag)
            names = {k.lower(): (v or "") for k, v in attrs}
            if any(k.startswith("on") for k in names):
                self._doubt("a script on the page could change what it shows")
            if tag == "script":
                self._doubt("a script on the page could change what it shows")
            if tag == "link" and "stylesheet" in names.get("rel", "").lower():
                self._doubt("a style sheet the page links to could hide it")
            style = _css_hides(names.get("style", "")) if "style" in names else None
            if style:
                self._doubt(style)
            own = (
                tag in _HTML_UNDRAWN or "hidden" in names or "popover" in names or style is not None
                or (tag == "dialog" and "open" not in names)
            )
            if self.stack:
                parent = self.stack[-1]
                above = parent[2] if tag == "summary" and parent[0] == "details" else parent[1]
            else:
                above = False
            hidden = above or own
            if tag == "source" and any(t == "picture" for t, _h, _s in self.stack):
                # H-37 review: a <picture> with a <source> shows the source's
                # image, not its <img>'s, where the browser picks it.
                self._doubt("the page lets the browser choose another image")
            if tag == "img":
                src = next((v for k, v in attrs if k.lower() == "src"), None)
                if src is not None and not hidden:
                    self.srcs.append(src)
                return
            if tag in _HTML_VOID:
                return
            closed = tag == "details" and "open" not in names
            self.stack.append((tag, hidden or closed, hidden))

        def handle_startendtag(self, tag: str, attrs: "list[tuple[str, str | None]]") -> None:
            self.handle_starttag(tag, attrs)
            if tag not in _HTML_VOID and self.stack and self.stack[-1][0] == tag:
                self.stack.pop()

        def handle_endtag(self, tag: str) -> None:
            if self.stopped:
                return
            for i in range(len(self.stack) - 1, -1, -1):
                if self.stack[i][0] == tag:
                    if i < len(self.stack) - 1 and any(h for _t, h, _s in self.stack[i:]):
                        self._doubt("the page closes a hidden part out of order")
                    del self.stack[i:]
                    return

        def handle_data(self, data: str) -> None:
            last = self.stack[-1][0] if self.stack else ""
            if last == "style":
                why = _css_hides(data)
                if why is not None:
                    self._doubt(why or "a style sheet on the page hides parts of it")

    parser = _Pictures()
    try:
        parser.feed(text)
        parser.close()
    except Exception:  # noqa: BLE001 — a page that cannot be read shows nothing we can count
        return [], "the page could not be read back"
    return ([], parser.unsure) if parser.unsure else (parser.srcs, "")


def _html_pictures_drawn(path: Path, wanted: "list[dict[str, Any]]") -> "set[str]":
    """Idea 34-c: the web page *path* read back after the write: each chart
    placed in it must be there as a real ``<img>`` element a browser draws
    (:func:`_html_drawn_srcs`: parsed, not its markdown text, nor inside a
    comment, a script, a code block's words, an attribute, a hidden part or
    a fallback). Returns the charts found; one missing raises
    :class:`ChartPlaceRefused`, so "placed" is said only of a picture the page
    shows. BLOCKING."""
    todo = [w for w in wanted if w["how"] == "html"]
    if not todo:
        return set()
    srcs, unsure = _html_drawn_srcs(path.read_text(encoding="utf-8", errors="replace"))
    done: set[str] = set()
    left: list[dict[str, Any]] = []
    for src in dict.fromkeys(w["src"] for w in todo):
        same = [w for w in todo if w["src"] == src]
        found = srcs.count(src)
        done.update(w["token"] for w in same[:found])
        left += same[found:]
    if left:
        names = ", ".join(sorted({w["name"] for w in left}))
        why = f" ({unsure})" if unsure else ""
        raise ChartPlaceRefused(f"the chart {names} could not be put in the page as a picture{why}")
    return done


def _put_back(path: Path, prior: "bytes | None") -> None:
    """The file *path* as it was before a write whose charts could not go in:
    its old bytes, or no file when it is new. BLOCKING."""
    from ..tools.base import atomic_write_bytes

    if prior is None:
        path.unlink(missing_ok=True)
    else:
        atomic_write_bytes(path, prior)


def _placed_words(placed: "list[dict[str, Any]]") -> str:
    if not placed:
        return ""
    names = ", ".join(sorted({c["name"] for c in placed}))
    return f"\nplaced {len(placed)} chart(s) from {names}"


@marks_its_failures
class ExtractPdfTool(Tool):
    name = "extract_pdf"
    reversibility = Reversibility.READONLY  # extraction has no side effect
    returns_untrusted_content = True  # a PDF can carry planted instructions
    description = (
        "Extract the text of a PDF file (absolute or workspace-relative path). "
        "Scanned (image-only) PDFs are OCR-transcribed via the vision model "
        "when one is available — the same as read_document."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "page_range": {
                "type": "string",
                "description": (
                    "Optional 1-based page slice, e.g. '2', '1-3', '2-', "
                    "'1,4-6' — read only part of a large PDF."
                ),
            },
        },
        "required": ["path"],
    }

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        #: () -> the platform's ModelRouter. extract_pdf is in the Builder,
        #: Planner and Reviewer rosters, so an agent that reaches for it on a
        #: scan used to get SILENCE for a file read_document would have
        #: transcribed — the capability depended on the tool name. Same
        #: resolver, same OCR, same honest notes.
        self._router_resolver = router_resolver

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .ocr import is_pdf_file

        def _gate_and_sniff() -> "tuple[Path, bool, str, bool]":
            p = _resolve_read_path(args["path"], ctx)
            ok, why = fs_read_ok(p)
            if not ok:
                return p, False, why, False
            w_ok, w_err = _wall_check_path(p, ctx, is_dir=False)
            if not w_ok:
                return p, False, w_err, False
            return p, True, "", is_pdf_file(p)

        path, allowed, reason, pdf_ok = await asyncio.to_thread(_gate_and_sniff)
        if not allowed:
            return ToolResult(ok=False, error=reason)
        if not pdf_ok:
            return ToolResult(ok=False, error=f"not a PDF file: {args['path']}")
        layout: dict[str, Any] = {}
        try:
            text = await asyncio.to_thread(  # CPU-bound parse off the loop
                extract_text, path, page_range=args.get("page_range"), layout=layout,
            )
        except Exception as exc:
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        raw = text
        # C12-B3: enforce the Client Wall on extracted native text (and full PDF
        # when page_range is set) BEFORE invoking vision OCR.
        w_pre_ok, w_pre_err = await asyncio.to_thread(_wall_check_text, path, raw, ctx)
        if not w_pre_ok:
            return ToolResult(ok=False, error=w_pre_err)
        if args.get("page_range") is not None:
            w_full_ok, w_full_err = await asyncio.to_thread(_wall_check_full_file, path, ctx)
            if not w_full_ok:
                return ToolResult(ok=False, error=w_full_err)
        text, note = await _with_ocr(
            path, text, self._router_resolver, ctx,
            page_range=args.get("page_range"), tool=self.name,
        )
        w_text_ok, w_text_err = await asyncio.to_thread(_wall_check_text, path, text, ctx)
        if not w_text_ok:
            return ToolResult(ok=False, error=w_text_err)
        out, lead, truncated, whole = _answer(text, note)
        return ToolResult(
            ok=True,
            output=out,
            data={
                "path": str(path),
                "chars": len(text),
                "truncated": truncated,
                **({"note": note} if note else {}),
                **_source_map(path, raw, text, layout, note, lead),
            },
            whole=whole,
        )


#: Formats where a conversion must preserve real rows/cells, not flattened text.
_TABULAR = {".csv", ".xlsx"}
#: Legacy workbooks can SOURCE a tabular conversion (C-10) — .xls -> .xlsx/.csv
#: keeps real rows instead of a text dump — but nothing writes .xls, so the
#: suffix stays out of ``_TABULAR`` (which is also the TARGET vocabulary).
_TABULAR_SOURCES = _TABULAR | {".xls"}


def _load_for_conversion(source: Path, src_suffix: str, tgt_suffix: str) -> Any:
    """Read ``source`` as the richest content shape the target can accept."""
    if src_suffix == ".xls" and tgt_suffix in _TABULAR:
        from .legacy import read_xls_sheets

        sheets = read_xls_sheets(source)
        if tgt_suffix == ".xlsx" and len(sheets) > 1:
            return {"sheets": sheets}
        return [row for rows in sheets.values() for row in rows]
    if src_suffix in _TABULAR_SOURCES and tgt_suffix in _TABULAR:
        if src_suffix == ".csv":  # real csv parsing, not text lines
            # Encoding-DETECTED, exactly like readers._read_csv: Excel/Windows
            # CSVs are frequently UTF-8-BOM or cp1252, and the old hard-coded
            # utf-8 read turned every accented byte into U+FFFD inside the
            # produced workbook (and glued the BOM to the first header cell).
            # newline="" so csv sees line terminators untranslated.
            text = _decode_bytes(source.read_bytes())
            return [list(row) for row in csv.reader(io.StringIO(text, newline=""))]
        return _xlsx_content(source, keep_sheets=(tgt_suffix == ".xlsx"))
    # PDF/office/HTML -> Markdown: preserve real structure (headings, lists,
    # tables) instead of flattening to plain text. Written verbatim into the
    # .md by write_document's text writer. Falls back to extract_text inside
    # document_to_markdown if markitdown can't handle the source.
    if tgt_suffix == ".md" and src_suffix in MARKITDOWN_SUFFIXES:
        return document_to_markdown(source)
    return extract_text(source)


def _xlsx_content(source: Path, *, keep_sheets: bool) -> Any:
    """Re-extract real rows from a workbook via openpyxl (not flattened text)."""
    from openpyxl import load_workbook

    from .readers import _check_ooxml_unpacked_size

    _check_ooxml_unpacked_size(source, "XLSX")
    # xlsx->xlsx keeps formulas (data_only=False); xlsx->csv wants cached values.
    wb = load_workbook(
        filename=str(source), read_only=True, data_only=not keep_sheets
    )
    try:
        raw_sheets = {
            ws.title: [list(row) for row in ws.iter_rows(values_only=True)]
            for ws in wb.worksheets
        }
    finally:
        wb.close()
    if not keep_sheets:
        # P0-8: workbooks written by programs (never saved by Excel) have no
        # cached formula values, so data_only=True reads None. Work out any
        # unsaved formulas before turning remaining blanks into "".
        from .excel_recalc import fill_rows, has_formulas

        if has_formulas(source):
            for title, rows in raw_sheets.items():
                if any(c is None for r in rows for c in r):
                    fill_rows(source, title, rows, first_row=1, first_col=1)
    sheets = {
        title: [["" if c is None else c for c in row] for row in rows]
        for title, rows in raw_sheets.items()
    }
    if keep_sheets and len(sheets) > 1:
        return {"sheets": sheets}
    return [row for rows in sheets.values() for row in rows]


class ConvertDocumentTool(Tool):
    name = "convert_document"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('target',)
    description = (
        "Convert a document from one format to another: read any supported "
        "source (PDF, .docx, .xlsx, .pptx, .csv, text/code) and re-write it as "
        "any supported target (.docx/.xlsx/.pptx/.pdf/.csv/.html/.txt/.md). "
        "csv<->xlsx conversions preserve real rows and cells; other sources "
        "are extracted to text and rendered with markdown-aware formatting. "
        "The source may be ANY local path (absolute or workspace-relative); "
        "the target is created inside the session workspace. A scanned "
        "(image-only) PDF or an image is OCR-transcribed first when a vision "
        "model is available, so converting a scan produces its real text "
        "instead of an empty document."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "description": "Path of the document to read.",
            },
            "target": {
                "type": "string",
                "description": (
                    "Path of the document to create; its suffix picks the "
                    "output format."
                ),
            },
        },
        "required": ["source", "target"],
    }

    #: v1.504.0 (north-star 4.5): a convert onto an EXISTING file replaced it
    #: with nothing kept, unasked (tier "allow"). Now its prior bytes are
    #: journaled (Undo puts them back) and a copy goes to the app's trash.
    reversibility = Reversibility.REVERSIBLE

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        #: () -> the platform's ModelRouter — powers the scanned-source OCR
        #: below. Optional so a bare factory (tests) still constructs.
        self._router_resolver = router_resolver

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> "dict[str, Any] | None":
        """The target's prior bytes (it exists) or a delete of the new file."""
        from ..tools.undo import capture_file_inverse

        def _capture() -> "dict[str, Any] | None":
            try:
                target = safe_path(ctx.workspace, args["target"])
            except Exception:  # noqa: BLE001 — execute refuses it in words
                return None
            w_ok, _w_err = _wall_check_existing_target(target, ctx)
            if not w_ok:
                return None
            return capture_file_inverse(ctx.config.home, ctx.workspace, target)

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..tools.builtins import keep_before_overwrite, replaced_words

        def _resolve_convert() -> "tuple[Path, str, Path, str, bool] | str":
            src = _resolve_read_path(args["source"], ctx)
            s_suf = src.suffix.lower()
            if s_suf not in SUPPORTED_READ:
                return (
                    f"cannot read {s_suf or src.name!r} — supported "
                    f"source formats: {', '.join(sorted(SUPPORTED_READ))}"
                )
            ok, why = fs_read_ok(src)
            if not ok:
                return why
            w_ok, w_err = _wall_check_path(src, ctx, is_dir=False)
            if not w_ok:
                return w_err
            try:
                tgt = safe_path(ctx.workspace, args["target"])
            except Exception as exc:
                return f"{type(exc).__name__}: {exc}"
            wt_ok, wt_err = _wall_check_existing_target(tgt, ctx)
            if not wt_ok:
                return wt_err
            t_suf = tgt.suffix.lower()
            if t_suf not in SUPPORTED_WRITE:
                return (
                    f"cannot write {t_suf or tgt.name!r} — supported "
                    f"target formats: {', '.join(sorted(SUPPORTED_WRITE))}"
                )
            return src, s_suf, tgt, t_suf, tgt.exists()

        resolved = await asyncio.to_thread(_resolve_convert)
        if isinstance(resolved, str):
            return ToolResult(ok=False, error=resolved)
        source, src_suffix, target, tgt_suffix, existed = resolved
        note = ""
        try:
            if src_suffix == ".doc" and tgt_suffix == ".docx":
                # C-10: Word re-saves its own 1997 format FAITHFULLY — going
                # through extracted text here would turn a letter into flat
                # paragraphs, which is exactly the loss this pair fixes.
                import shutil
                import tempfile

                from .legacy import convert_doc_to_docx

                # C5-A5: When the Client Wall is active, convert .doc into a
                # temporary .docx and check its full extracted text BEFORE
                # calling keep_before_overwrite or touching target.
                wall_active, _wt, _wc, wall_err = await asyncio.to_thread(_wall_context, ctx)
                if wall_err:
                    return ToolResult(ok=False, error=wall_err)

                if wall_active:
                    def _stage_and_check_doc() -> "tuple[Path, bool, str]":
                        tmp_dir = Path(tempfile.mkdtemp(prefix=".ij-doc-wall-"))
                        tmp_docx = tmp_dir / f"{target.stem or 'converted'}.docx"
                        try:
                            convert_doc_to_docx(source, tmp_docx)
                            try:
                                full_text = str(extract_text(tmp_docx) or "")
                            except Exception:  # noqa: BLE001 — fail closed
                                shutil.rmtree(tmp_dir, ignore_errors=True)
                                return (
                                    tmp_docx,
                                    False,
                                    "That document could not be verified against the Client Wall.",
                                )
                            wt_ok, wt_err = _wall_check_text(source, full_text, ctx)
                            if not wt_ok:
                                shutil.rmtree(tmp_dir, ignore_errors=True)
                                return tmp_docx, False, wt_err
                            return tmp_docx, True, ""
                        except Exception:
                            shutil.rmtree(tmp_dir, ignore_errors=True)
                            raise

                    tmp_docx, doc_ok, doc_err = await asyncio.to_thread(_stage_and_check_doc)
                    if not doc_ok:
                        return ToolResult(ok=False, error=doc_err)
                    try:
                        # v1.504.0 (4.5): a file already at the target is KEPT before overwrite.
                        replacing, kept, refused = await keep_before_overwrite(ctx, target, self.name)
                        if refused:
                            return ToolResult(ok=False, error=refused)
                        replaced = replaced_words(kept) if replacing else ""

                        def _commit_staged_doc() -> "tuple[int, str, str]":
                            target.parent.mkdir(parents=True, exist_ok=True)
                            tmp_local = target.parent / f".{target.name}.{os.getpid()}.tmp"
                            try:
                                shutil.copy2(tmp_docx, tmp_local)
                                os.replace(tmp_local, target)
                            finally:
                                if tmp_local.exists():
                                    try:
                                        tmp_local.unlink()
                                    except OSError:
                                        pass
                            res_t = target.resolve()
                            ws_res = Path(ctx.workspace).resolve()
                            return (
                                target.stat().st_size,
                                str(res_t),
                                str(res_t.relative_to(ws_res)).replace("\\", "/"),
                            )

                        size, _abs, rel_doc = await asyncio.to_thread(_commit_staged_doc)
                    finally:
                        await asyncio.to_thread(shutil.rmtree, tmp_docx.parent, True)
                else:
                    # v1.504.0 (4.5): a file already at the target is KEPT before overwrite.
                    replacing, kept, refused = await keep_before_overwrite(ctx, target, self.name)
                    if refused:
                        return ToolResult(ok=False, error=refused)
                    replaced = replaced_words(kept) if replacing else ""

                    def _convert_doc() -> "tuple[int, str, str]":
                        convert_doc_to_docx(source, target)
                        res_t = target.resolve()
                        ws_res = Path(ctx.workspace).resolve()
                        return (
                            target.stat().st_size,
                            str(res_t),
                            str(res_t.relative_to(ws_res)).replace("\\", "/"),
                        )

                    size, _abs, rel_doc = await asyncio.to_thread(_convert_doc)
                return ToolResult(
                    ok=True,
                    output=f"converted {source.name} -> {_abs} ({size} bytes)" + replaced,
                    data={
                        "source": str(source),
                        "path": rel_doc,
                        "abs_path": _abs,
                        "bytes": size,
                        **({"replaced_kept": kept} if kept else {}),
                    },
                    created_paths=None if existed else [_abs],
                )
            content = await asyncio.to_thread(  # CPU-bound parse off the loop
                _load_for_conversion, source, src_suffix, tgt_suffix
            )
            content_for_wall = (
                content if isinstance(content, str) else json.dumps(content, default=str)
            )
            wt_ok, wt_err = await asyncio.to_thread(
                _wall_check_text, source, content_for_wall, ctx
            )
            if not wt_ok:
                return ToolResult(ok=False, error=wt_err)
            # A scanned source converts to an EMPTY document unless its text is
            # recovered first — the tabular paths return rows and are untouched.
            if isinstance(content, str):
                content, note = await _with_ocr(
                    source, content, self._router_resolver, ctx
                )
                wt2_ok, wt2_err = await asyncio.to_thread(
                    _wall_check_text, source, content, ctx
                )
                if not wt2_ok:
                    return ToolResult(ok=False, error=wt2_err)

            # v1.504.0 (4.5): a file already at the target is KEPT (a copy in the
            # app's trash) before it is written over; if it cannot be, nothing is.
            replacing, kept, refused = await keep_before_overwrite(ctx, target, self.name)
            if refused:
                return ToolResult(ok=False, error=refused)
            replaced = replaced_words(kept) if replacing else ""

            def _write_and_stat() -> "tuple[str, int, str]":
                o = write_document(target, content)
                ws_res = Path(ctx.workspace).resolve()
                return (
                    str(o.relative_to(ws_res)).replace("\\", "/"),
                    o.stat().st_size,
                    str(o.resolve()),
                )

            rel, size, _abs = await asyncio.to_thread(_write_and_stat)
        except Exception as exc:  # converting real files must never crash the runtime
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        return ToolResult(
            ok=True,
            output=f"converted {source.name} -> {_abs} ({size} bytes)"
            + replaced
            + (f"\nNote: {note}" if note else ""),
            data={
                "source": str(source),
                "path": rel,
                "abs_path": _abs,
                "bytes": size,
                **({"note": note} if note else {}),
                **({"replaced_kept": kept} if kept else {}),
            },
            # Created-files contract (v1.166.0): absolute, success-only, and only
            # when this call brought the file into existence — an overwrite
            # journaled as "created" would let undo unlink a pre-existing file.
            created_paths=None if existed else [_abs],
        )


@marks_its_failures
class RedactScanTool(Tool):
    name = "redact_scan"
    reversibility = Reversibility.READONLY  # detection only — nothing written
    returns_untrusted_content = True  # document text can carry planted instructions
    description = (
        "STEP 1 of RELIABLE redaction: scan a document and return every "
        "distinct PII candidate (SSN/ITIN/EIN, emails, phones, cards, "
        "accounts, DOBs, addresses, IPs + any extra_terms you spotted) as a "
        "NUMBERED list with counts and context. Present the list to the user "
        "and ask exactly which items to remove (and what to add) — then call "
        "redact_pii with terms=[the confirmed values]. Never redact without "
        "this confirmation when the user is available. A scanned (image-only) "
        "document is OCR-transcribed first and the candidates are found in "
        "that transcription; if it cannot be transcribed the scan FAILS rather "
        "than reporting the document clean."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Source document (absolute, or workspace-relative)",
            },
            "extra_terms": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Exact strings to also flag as candidates (person names, "
                    "employers…) — case-insensitive"
                ),
            },
            "categories": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional subset to scan for: ssn, itin, ein, email, phone, "
                    "credit_card, bank_account, dob, address, ip, custom "
                    "(default: all)"
                ),
            },
        },
        "required": ["path"],
    }

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        #: () -> the platform's ModelRouter — a scanned document is transcribed
        #: before detection runs, so the numbered candidate list covers scans
        #: instead of silently coming back empty.
        self._router_resolver = router_resolver

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .redact import ALL_CATEGORIES, scan_document

        def _gate_scan() -> "Path | str":
            source = _resolve_read_path(str(args.get("path", "")), ctx)
            ok, why = fs_read_ok(str(source))
            if not ok:
                return f"read denied: {why}"
            w_ok, w_err = _wall_check_path(source, ctx, is_dir=False)
            if not w_ok:
                return w_err
            if not source.is_file():
                from ..tools.builtins import unreadable_reason

                return unreadable_reason(source, str(args.get("path"))) or f"not a file: {args.get('path')}"
            return source

        gated = await asyncio.to_thread(_gate_scan)
        if isinstance(gated, str):
            return ToolResult(ok=False, error=gated)
        source = gated
        raw_cats = [str(c).strip().lower() for c in (args.get("categories") or [])]
        unknown = [c for c in raw_cats if c and c not in ALL_CATEGORIES]
        if unknown:
            return ToolResult(
                ok=False,
                error=f"unknown categories: {', '.join(unknown)} — "
                      f"valid: {', '.join(sorted(ALL_CATEGORIES))}",
            )
        try:
            # Detection runs over EXTRACTED TEXT, so a scan must be transcribed
            # first or the answer is a confident, wrong "clean".
            raw_text = await asyncio.to_thread(extract_text, source)
            # C12-B3: check Client Wall against native text + PDF form/note text
            # BEFORE invoking vision OCR or persisting <home>/ocr/ transcripts.
            pre_wall_text, form_err = await asyncio.to_thread(
                _pdf_wall_text, source, raw_text, ctx
            )
            if form_err:
                return ToolResult(ok=False, error=form_err)
            w_pre_ok, w_pre_err = await asyncio.to_thread(
                _wall_check_text, source, pre_wall_text, ctx
            )
            if not w_pre_ok:
                return ToolResult(ok=False, error=w_pre_err)
            # Classify BEFORE OCR, then ask whether OCR delivered. Re-running the
            # detector on the returned text answered "no text layer" for every
            # freshly transcribed image (see _carries_ocr_mark) — a refusal that
            # contradicted itself in one sentence, after paying for the vision
            # call, and that flipped to success on an identical second call.
            no_layer = await asyncio.to_thread(_no_text_layer, source, raw_text)
            text, ocr_note = await _with_ocr(
                source, raw_text, self._router_resolver, ctx, tool=self.name
            )
            if text != raw_text:
                w_text_ok, w_text_err = await asyncio.to_thread(
                    _wall_check_text, source, text, ctx
                )
                if not w_text_ok:
                    return ToolResult(ok=False, error=w_text_err)
            unreadable = no_layer and not _carries_ocr_mark(ocr_note)
            if not ocr_note and _carries_ocr_mark(text):
                # The readers served an EARLIER transcription of these exact
                # bytes (no vision call was needed), so the OCR reach point had
                # nothing to do and returned no note. The provenance is still
                # true and still changes what redaction can do — say it, or the
                # SECOND scan of a file presents the same candidates as if they
                # had come off a real text layer.
                from .ocr import CACHED_NOTE_SUFFIX, OCR_MARK

                ocr_note = f"scanned document — {OCR_MARK}{CACHED_NOTE_SUFFIX}"
            findings = (
                []
                if unreadable
                else await asyncio.to_thread(
                    scan_document,
                    source,
                    extra_terms=[str(t) for t in (args.get("extra_terms") or [])],
                    categories=set(raw_cats) or None,
                    text=text,
                )
            )
        except Exception as exc:  # noqa: BLE001 — real files must not crash the loop
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        if unreadable:
            # FAIL, never "clean". An empty finding list here would be read by
            # the model as "this file is safe to share".
            return ToolResult(
                ok=False,
                error=(
                    f"{source.name}: {_NO_TEXT_LAYER_MSG}."
                    + (f" OCR: {ocr_note}" if ocr_note else "")
                    + " Connect a vision-capable model so the scan can be "
                    "transcribed, or review this document by eye."
                ),
            )
        header = ""
        if ocr_note:
            # The values below came out of a TRANSCRIPTION, not a text layer —
            # say so before the list, because it changes what redaction can do.
            header = (
                f"[{ocr_note}] — candidates below were found in the OCR "
                "transcription; PII in a scan cannot be removed by rewriting "
                "text, so redact the ORIGINAL image or a text-layer version.\n"
            )
        if not findings:
            return ToolResult(
                ok=True,
                output=header + "no PII candidates found — nothing to confirm",
                data={"findings": [], **({"note": ocr_note} if ocr_note else {})},
            )
        lines = [f"{len(findings)} PII candidate(s) in {source.name} — confirm"
                 " which to redact:"]
        for f in findings:
            times = f" ×{f['count']}" if f["count"] > 1 else ""
            lines.append(f"{f['id']}. [{f['label']}] {f['value']}{times} — …{f['context']}…")
        return ToolResult(
            ok=True,
            output=header + "\n".join(lines),
            data={"findings": findings, **({"note": ocr_note} if ocr_note else {})},
        )


class RedactPiiTool(Tool):
    name = "redact_pii"
    #: Leap 06-b review: checked in a rehearsal (``Tool.rehearsal_preflight``).
    workspace_paths = ('output_path',)
    reversibility = Reversibility.REVERSIBLE  # only the NEW output file to undo
    description = (
        "Redact PII from a document and write a NEW file in the SAME format — "
        "the original is never modified. RELIABLE workflow: redact_scan first, "
        "have the user confirm the numbered candidates, then pass the "
        "confirmed values via `terms` — ONLY those exact strings are redacted, "
        "nothing else. Without `terms` it auto-detects SSN/ITIN/EIN, emails, "
        "phones, credit cards, labeled account numbers, dates of birth, street "
        "addresses, and IPs (+ extra_terms). Styles: 'black' (same-length █ "
        "blocks), 'label' ([SSN]-style tags), 'remove' (deleted). Formats: "
        ".docx/.xlsx/.pptx keep their styling; text formats rewrite in place; "
        ".pdf is REBUILT from extracted text (content truly removed, layout "
        "approximate). A scanned/image-only document is REFUSED — its text is "
        "pixels, so no text rewrite can remove it. Never quote the redacted "
        "PII values back in your reply."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Source document (absolute, or workspace-relative)",
            },
            "style": {
                "type": "string",
                "enum": ["black", "label", "remove"],
                "description": "black = █ blocks (default), label = [SSN] tags, remove = delete",
            },
            "terms": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "CONFIRMED mode: the exact values the user approved (from "
                    "redact_scan) — ONLY these strings are redacted, "
                    "case-insensitive, auto-categorized for labeling. "
                    "Auto-detection is skipped entirely."
                ),
            },
            "extra_terms": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Exact strings to also redact (person names, employers, "
                    "spouse/dependent names…) — case-insensitive. Ignored "
                    "when `terms` is given."
                ),
            },
            "categories": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional subset to redact: ssn, itin, ein, email, phone, "
                    "credit_card, bank_account, dob, address, ip, custom "
                    "(default: all)"
                ),
            },
            "output_path": {
                "type": "string",
                "description": (
                    "Workspace-relative output file (default: "
                    "<name>.redacted.<ext> beside the source when it lives in "
                    "the workspace, else in the workspace root)"
                ),
            },
        },
        "required": ["path"],
    }

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        #: () -> the platform's ModelRouter. Not used to redact (a scan is
        #: refused, see execute) — held so the refusal can name what a prior
        #: transcription already found, without spending a single vision call.
        self._router_resolver = router_resolver

    def _output_target(self, source: Path, args: dict[str, Any], ctx: ToolContext) -> Path:
        raw = str(args.get("output_path") or "").strip()
        if raw:
            return safe_path(ctx.workspace, raw)
        redacted_name = f"{source.stem}.redacted{source.suffix}"
        ws = Path(ctx.workspace).resolve()
        try:
            source.resolve().relative_to(ws)
            return safe_path(ctx.workspace, str(source.parent / redacted_name))
        except ValueError:
            # Source lives outside the workspace — the redacted copy lands in
            # the workspace root (writes are always workspace-confined).
            return safe_path(ctx.workspace, redacted_name)

    async def capture_undo(
        self, args: dict[str, Any], ctx: ToolContext
    ) -> "dict[str, Any] | None":
        """The ONLY side effect is the new output file — undo deletes it (or
        restores prior bytes if the target already existed).

        OFF THE EVENT LOOP (tools/builtins.py:369-402's shape). Awaited by
        `registry.invoke` BEFORE execute, and the target here is a tax document:
        path resolution stats, the pre-image is a full read + sha256, and above
        8 KB it is also written back out to <home>/undo/."""

        def _capture() -> "dict[str, Any] | None":
            try:
                source = _resolve_read_path(str(args.get("path", "")), ctx)
                target = self._output_target(source, args, ctx)
                rel = str(target.relative_to(Path(ctx.workspace).resolve())).replace("\\", "/")
            except Exception:
                return None
            ws_ok, _ws_err = _wall_check_path(source, ctx, is_dir=False)
            wt_ok, _wt_err = _wall_check_existing_target(target, ctx)
            if not ws_ok or not wt_ok:
                return None
            if target.is_file():
                try:
                    prior = target.read_bytes()
                except OSError:
                    return None
                return make_file_descriptor(
                    ctx.config.home,
                    kind="file_restore",
                    path=rel,
                    mode="raw",
                    prior_bytes=prior,
                    pre_sha256=sha256_bytes(prior),
                )
            return make_file_descriptor(
                ctx.config.home, kind="file_delete", path=rel, mode="raw"
            )

        return await asyncio.to_thread(_capture)

    async def revert(self, undo: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return await revert_workspace_file(undo, ctx)

    @staticmethod
    def _known_pii_hint(source: Path) -> str:
        """What an EARLIER transcription of these exact bytes already found —
        counts only, never values, and never a new vision call. Silent when
        nothing was ever transcribed; a refusal must not depend on this."""
        try:
            from .ocr import lookup_cached_text
            from .redact import scan_text

            hit = lookup_cached_text(source)
            if hit is None:
                return ""
            findings = scan_text(hit[0])
            if not findings:
                return ""
            total = sum(int(f.get("count") or 1) for f in findings)
            cats = sorted({str(f.get("label")) for f in findings})
            return (
                f"A previous OCR of this file found {total} PII candidate(s) "
                f"({', '.join(cats)}) — they are still in it. "
            )
        except Exception:  # noqa: BLE001 — the hint is a bonus, never a blocker
            return ""

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from .redact import ALL_CATEGORIES, STYLES, redact_file

        def _gate_redact() -> "Path | str":
            source = _resolve_read_path(str(args.get("path", "")), ctx)
            ok, why = fs_read_ok(str(source))
            if not ok:
                return f"read denied: {why}"
            w_ok, w_err = _wall_check_path(source, ctx, is_dir=False)
            if not w_ok:
                return w_err
            try:
                tgt_preview = self._output_target(source, args, ctx)
            except Exception as exc:  # noqa: BLE001
                return f"{type(exc).__name__}: {exc}"
            wt_ok, wt_err = _wall_check_existing_target(tgt_preview, ctx)
            if not wt_ok:
                return wt_err
            if not source.is_file():
                from ..tools.builtins import unreadable_reason

                return unreadable_reason(source, str(args.get("path"))) or f"not a file: {args.get('path')}"
            return source

        gated = await asyncio.to_thread(_gate_redact)
        if isinstance(gated, str):
            return ToolResult(ok=False, error=gated)
        source = gated
        style = str(args.get("style") or "black").strip().lower()
        if style not in STYLES:
            return ToolResult(
                ok=False, error=f"unknown style {style!r} — use black, label, or remove"
            )
        cats_raw = args.get("categories") or []
        categories = None
        if cats_raw:
            categories = {str(c).strip().lower() for c in cats_raw if str(c).strip()}
            unknown = categories - ALL_CATEGORIES
            if unknown:
                return ToolResult(
                    ok=False,
                    error=(
                        f"unknown categories: {', '.join(sorted(unknown))} — "
                        f"valid: {', '.join(sorted(ALL_CATEGORIES))}"
                    ),
                )
            categories |= {"custom"}  # extra_terms always apply when provided
        extra_terms = [
            str(t) for t in (args.get("extra_terms") or []) if str(t).strip()
        ]
        # CONFIRMED mode: the user approved these exact values (redact_scan →
        # confirmation) — detection is skipped and precisely they are removed.
        only_terms = [str(t) for t in (args.get("terms") or []) if str(t).strip()]
        # SCANNED SOURCE = REFUSE (v1.174.0). Every redactor in this app rewrites
        # TEXT; a scan has none, so the old path wrote an "identical copy" and
        # reported "no PII found" for a tax return full of SSNs. The check reads
        # the file's REAL text layer (use_ocr_cache=False on purpose — a cached
        # transcription proves the words exist, it does NOT make the pixels
        # editable), so a transcribed scan is refused just as loudly as a fresh
        # one. Nothing is written before this returns.
        try:
            raw_text = await asyncio.to_thread(
                extract_text, source, use_ocr_cache=False
            )
            wall_text, form_err = await asyncio.to_thread(_pdf_wall_text, source, raw_text, ctx)
            if form_err:
                return ToolResult(ok=False, error=form_err)
            wt_ok, wt_err = await asyncio.to_thread(_wall_check_text, source, wall_text, ctx)
            if not wt_ok:
                return ToolResult(ok=False, error=wt_err)
            scanned = await asyncio.to_thread(_no_text_layer, source, raw_text)
        except Exception:  # noqa: BLE001 — an unreadable file falls through to
            # C5-A5: fail closed when Client Wall is active and file text could not be read.
            wf_ok, wf_err = await asyncio.to_thread(_wall_check_full_file, source, ctx)
            if not wf_ok:
                return ToolResult(ok=False, error=wf_err)
            scanned = False  # the redactor's own, already-honest error
        if scanned:
            hint = await asyncio.to_thread(self._known_pii_hint, source)
            return ToolResult(
                ok=False,
                error=(
                    f"{source.name}: {_NO_TEXT_LAYER_MSG}. Redaction is refused "
                    "— rewriting the text would neither preserve this document "
                    "nor remove anything from the image, and the copy would "
                    "LOOK redacted while still carrying every value. "
                    + hint
                    + "Use redact_scan to see what a transcription finds, then "
                    "redact the original image (or a text-layer version of it) "
                    "before sharing."
                ),
            )
        try:
            def _run_redact() -> "tuple[dict[str, int], str, str, str] | str":
                tgt = self._output_target(source, args, ctx)
                tgt_res = tgt.resolve()
                if tgt_res == source.resolve():
                    return "output_path must differ from the source — the original is never overwritten"
                tgt.parent.mkdir(parents=True, exist_ok=True)
                cts, nt = redact_file(
                    source,
                    tgt,
                    style=style,
                    extra_terms=extra_terms,
                    categories=categories,
                    only_terms=only_terms or None,
                )
                r = str(tgt.relative_to(Path(ctx.workspace).resolve())).replace("\\", "/")
                return cts, nt, r, str(tgt_res)

            redacted = await asyncio.to_thread(_run_redact)
            if isinstance(redacted, str):
                return ToolResult(ok=False, error=redacted)
            counts, note, rel, abs_path = redacted
        except Exception as exc:
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        total = sum(counts.values())
        summary = (
            ", ".join(f"{cat}: {n}" for cat, n in sorted(counts.items()))
            if counts
            # The note says whether the copy is identical (v1.499.3): a PDF
            # whose form could not be read is rebuilt even with nothing found.
            else "no PII found"
        )
        return ToolResult(
            ok=True,
            output=(
                f"redacted {total} PII item(s) [{summary}] (style: {style})\n"
                f"Saved to: {abs_path}"
                + (f"\nNote: {note}" if note else "")
                + "\nThe original file was not modified."
            ),
            data={
                # `path` stays workspace-relative: chat_turn resolves the chat
                # preview as `tool_ws / path`, and the agent-side undo journal
                # is keyed on the relative form too.
                "path": rel,
                "abs_path": abs_path,
                "source": str(source),
                "style": style,
                "counts": counts,
                "total": total,
                "note": note,
            },
        )


#: Directories skipped during recursive ``batch_documents`` walks (lowercase).
_BATCH_SKIP_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        ".ironjarvis",
        "__pycache__",
        "node_modules",
        ".next",
        "dist",
        "build",
        ".cache",
        ".idea",
        ".vscode",
        ".pytest_cache",
        "$recycle.bin",
        "system volume information",
    }
)
#: Hard safety bounds for recursive ``batch_documents`` walks.
_BATCH_MAX_WALK = 20_000
_BATCH_MAX_DEPTH = 12


def _is_batch_ignored_dir(name: str) -> bool:
    return name.startswith(".") or name.casefold() in _BATCH_SKIP_DIRS


def _has_batch_subfolders(folder: Path) -> bool:
    """True if *folder* has at least one non-ignored child directory. BLOCKING."""
    try:
        for entry in folder.iterdir():
            if entry.is_dir() and not _is_batch_ignored_dir(entry.name):
                return True
    except OSError:
        return False
    return False


def _sweep_recursive(
    folder: Path,
    max_files: int,
    *,
    include_images: bool = False,
    max_walk: int = _BATCH_MAX_WALK,
    max_depth: int = _BATCH_MAX_DEPTH,
    recurse: bool = True,
    ctx: "ToolContext | None" = None,
) -> tuple[list[Path], list[dict[str, str]]]:
    """Recursively list supported documents under *folder*, pruning hidden and
    system directories, honouring :func:`fs_read_ok` and the Client Wall,
    enforcing root containment and walk/depth limits, and recording every
    exclusion honestly. BLOCKING."""
    from . import batch as _batch

    root = folder.resolve()
    max_files = max(1, int(max_files))
    wanted = _batch.SWEEP_SUFFIXES_WITH_OCR if include_images else _batch.SWEEP_SUFFIXES
    files: list[Path] = []
    skipped: list[dict[str, str]] = []
    walked = 0
    capped = False

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        cur = Path(dirpath)
        try:
            rel_parts = cur.relative_to(root).parts
        except ValueError:
            dirnames[:] = []
            continue
        depth = len(rel_parts)

        # Deterministically sort and prune hidden/system/denied/deep subdirs.
        kept_dirs: list[str] = []
        if recurse:
            for d in sorted(dirnames, key=lambda n: (n.casefold(), n)):
                if _is_batch_ignored_dir(d):
                    continue
                sub = cur / d
                if depth >= max_depth:
                    skipped.append(
                        {
                            "file": str(sub),
                            "reason": f"subfolder past max depth ({max_depth}) — not descended",
                        }
                    )
                    continue
                ok, reason = fs_read_ok(str(sub))
                if not ok:
                    skipped.append({"file": str(sub), "reason": f"read denied: {reason}"})
                    continue
                if ctx is not None:
                    w_ok, _w_err = _wall_check_path(sub, ctx, is_dir=True)
                    if not w_ok:
                        continue
                kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fn in sorted(filenames, key=lambda n: (n.casefold(), n)):
            if fn.startswith(".") or fn.startswith("~$"):
                continue
            walked += 1
            if walked > max_walk:
                capped = True
                dirnames[:] = []
                break
            p = cur / fn
            try:
                rp = p.resolve()
                if not rp.is_relative_to(root):
                    skipped.append(
                        {"file": str(p), "reason": "escapes target folder — skipped"}
                    )
                    continue
            except OSError:
                continue
            if p.suffix.lower() not in wanted:
                skipped.append(
                    {
                        "file": str(p),
                        "reason": f"unsupported type {p.suffix or p.name!r}",
                    }
                )
                continue
            ok, reason = fs_read_ok(str(p))
            if not ok:
                skipped.append({"file": str(p), "reason": f"read denied: {reason}"})
                continue
            if ctx is not None:
                wp_ok, _wp_err = _wall_check_path(p, ctx, is_dir=False)
                if not wp_ok:
                    continue
                wf_ok, _wf_err = _wall_check_full_file(p, ctx)
                if not wf_ok:
                    continue
            files.append(p)
        if capped:
            break

    if capped:
        skipped.append(
            {
                "file": str(root),
                "reason": (
                    f"walk cap reached ({max_walk:,} files inspected) — "
                    "run on a specific subfolder for complete coverage"
                ),
            }
        )

    files.sort(
        key=lambda p: (
            str(p.relative_to(root)).replace("\\", "/").casefold(),
            str(p.relative_to(root)).replace("\\", "/"),
        )
    )
    if len(files) > max_files:
        for p in files[max_files:]:
            skipped.append(
                {
                    "file": str(p),
                    "reason": (
                        f"over the max_files limit ({max_files}) — run the "
                        "batch again with a higher max_files or on a subfolder"
                    ),
                }
            )
        files = files[:max_files]
    return files, skipped


async def _run_batch_recursive(
    folder: Path,
    out_dir: Path,
    router: Any,
    *,
    instructions: str = "",
    output: str = "both",
    max_files: int = 25,
    config: Any = None,
    on_file: Any = None,
    recurse: bool = True,
    ctx: "ToolContext | None" = None,
) -> dict[str, Any]:
    """Recursive twin of ``documents.batch.run_batch`` for nested client
    folders (e.g. ``2025/K-1s/``, ``2025/Bank Statements/``), reusing the
    pipeline's extraction, content-hash resume cache, and synthesis/QA steps."""
    import inspect
    from datetime import datetime, timezone

    from . import batch as _batch
    from .ocr import ocr_settings

    extract_llm = synth_llm = None
    if config is not None:
        from ..providers.roles import resolve_role

        manager = getattr(router, "manager", None)
        extract_llm = resolve_role(
            config, manager, "extract", fallback_provider=None, fallback_model=None
        )
        synth_llm = resolve_role(
            config, manager, "synthesize", fallback_provider=None, fallback_model=None
        )
    formats = _batch._OUTPUT_FORMATS.get(str(output).strip().lower())
    if formats is None:
        raise ValueError(f"unknown output {output!r} — use xlsx, docx, or both")

    ocr_on, _ocr_pages = ocr_settings(config)
    root = folder.resolve()
    files, skipped = await asyncio.to_thread(
        _sweep_recursive, folder, max_files, include_images=ocr_on, recurse=recurse, ctx=ctx
    )
    ext_dir = out_dir / "extractions"
    await asyncio.to_thread(ext_dir.mkdir, parents=True, exist_ok=True)
    processed = 0
    cached = 0
    failed: list[dict[str, str]] = []
    extractions: list[dict[str, Any]] = []
    total = len(files)

    async def _report(index: int, name: str, status: str) -> None:
        if on_file is None:
            return
        try:
            outcome = on_file(index, total, name, status)
            if inspect.isawaitable(outcome):
                await outcome
        except Exception:  # noqa: BLE001
            pass

    def _hash_and_cache(p: Path) -> "tuple[str, str, Path, dict[str, Any] | None]":
        try:
            rn = str(p.resolve().relative_to(root)).replace("\\", "/")
        except ValueError:
            rn = p.name
        sha = _batch._sha256_file(p)
        rp = ext_dir / f"{_batch.slug_for(p)}.json"
        return rn, sha, rp, _batch._load_cached(rp, sha)

    def _stat_and_persist(
        p: Path, rn: str, rp: Path, sha: str, extraction: dict[str, Any]
    ) -> dict[str, Any]:
        st = p.stat()
        rec = {
            "source": str(p),
            "name": rn,
            "mtime": st.st_mtime,
            "size": st.st_size,
            "sha256": sha,
            "extracted_at": datetime.now(timezone.utc).isoformat(),
            "extraction": extraction,
        }
        _batch._persist_record(rp, rec)
        return rec

    def _wall_gate_text(p: Path, text: str) -> tuple[bool, str]:
        if ctx is None:
            return True, ""
        if p.suffix.lower() == ".pdf":
            full, pdf_err = _pdf_wall_text(p, text, ctx)
            if pdf_err:
                return False, pdf_err
            text = full
        return _wall_check_text(p, text, ctx)

    def _wall_gate_cached_record(p: Path, rec: dict[str, Any]) -> bool:
        if ctx is None:
            return True
        src_val = str(rec.get("source") or "").strip()
        if src_val:
            sp_ok, _sp_err = _wall_check_path(Path(src_val), ctx, is_dir=False)
            if not sp_ok:
                return False
        ext_payload = rec.get("extraction")
        parts = [
            str(rec.get("name") or ""),
            src_val,
            json.dumps(ext_payload, ensure_ascii=False) if ext_payload is not None else "",
        ]
        ok, _err = _wall_check_text(p, "\n".join(x for x in parts if x), ctx)
        return ok

    wall_blocked = 0
    text_gate = _wall_gate_text if ctx is not None else None

    concurrency = _batch._batch_concurrency(router, extract_llm)
    if concurrency <= 1 or len(files) <= 1:
        for i, path in enumerate(files, start=1):
            rel_name = path.name
            try:
                rel_name, sha, record_path, record = await asyncio.to_thread(_hash_and_cache, path)
                if record is not None:
                    if not await asyncio.to_thread(_wall_gate_cached_record, path, record):
                        wall_blocked += 1
                        continue
                    cached += 1
                    extractions.append(record)
                    await _report(i, rel_name, "cached")
                    continue
                extraction = await _batch.extract_one(
                    path,
                    router,
                    instructions,
                    llm=extract_llm,
                    config=config,
                    text_gate=text_gate,
                )
                record = await asyncio.to_thread(
                    _stat_and_persist, path, rel_name, record_path, sha, extraction
                )
                processed += 1
                extractions.append(record)
                await _report(i, rel_name, "extracted")
            except _batch.BatchWallBlocked:
                # C11-B3: silently omit wall-blocked scanned docs without leaking
                # client names or writing extraction cache files.
                wall_blocked += 1
            except Exception as exc:  # noqa: BLE001
                failed.append({"file": str(path), "error": f"{type(exc).__name__}: {exc}"})
                await _report(i, rel_name, "failed")
    else:
        sem = asyncio.Semaphore(concurrency)

        async def _process_one(i: int, path: Path) -> "tuple[str, dict[str, Any]]":
            async with sem:
                rel_name = path.name
                try:
                    rel_name, sha, record_path, record = await asyncio.to_thread(_hash_and_cache, path)
                    if record is not None:
                        if not await asyncio.to_thread(_wall_gate_cached_record, path, record):
                            return "wall_blocked", {}
                        await _report(i, rel_name, "cached")
                        return "cached", record
                    extraction = await _batch.extract_one(
                        path,
                        router,
                        instructions,
                        llm=extract_llm,
                        config=config,
                        text_gate=text_gate,
                    )
                    record = await asyncio.to_thread(
                        _stat_and_persist, path, rel_name, record_path, sha, extraction
                    )
                    await _report(i, rel_name, "extracted")
                    return "extracted", record
                except _batch.BatchWallBlocked:
                    return "wall_blocked", {}
                except Exception as exc:  # noqa: BLE001
                    await _report(i, rel_name, "failed")
                    return "failed", {"file": str(path), "error": f"{type(exc).__name__}: {exc}"}

        outcomes = await asyncio.gather(
            *(_process_one(i, path) for i, path in enumerate(files, start=1))
        )
        for status, payload in outcomes:
            if status == "wall_blocked":
                wall_blocked += 1
            elif status == "cached":
                cached += 1
                extractions.append(payload)
            elif status == "extracted":
                processed += 1
                extractions.append(payload)
            else:
                failed.append(payload)

    deliverable_paths: list[Path] = []
    synthesis_errors: list[dict[str, str]] = []
    qa: dict[str, Any] = {}
    if extractions:
        deliverable_paths, synthesis_errors, qa = await _batch.synthesize(
            extractions,
            router=router,
            instructions=instructions,
            out_dir=out_dir,
            formats=formats,
            failed=failed,
            skipped=skipped,
            llm=synth_llm,
        )
    elif len(files) > wall_blocked:
        synthesis_errors.append(
            {
                "output": ",".join(formats),
                "error": "no successful extractions — nothing to synthesize",
            }
        )
    return {
        "processed": processed,
        "cached": cached,
        "failed": failed,
        "skipped": skipped,
        "deliverables": [str(p) for p in deliverable_paths],
        "synthesis_errors": synthesis_errors,
        "qa": qa,
        "extraction_dir": str(ext_dir),
    }


@marks_its_failures
class BatchDocumentsTool(Tool):
    name = "batch_documents"
    # Default IRREVERSIBLE stands: a batch spends real provider tokens and
    # writes a whole tree of files — there is no single pre-image an undo
    # could honestly restore.
    returns_untrusted_content = True  # digests of read files can carry planted text
    description = (
        "Process a WHOLE FOLDER of documents without blowing the context "
        "window: each supported file (recursing into nested subfolders by "
        "default; pass recursive=false for top level only) is extracted ALONE "
        "— first ~12k characters per document — into structured facts, "
        "persisted as JSON under the workspace, then the deliverable(s) are "
        "synthesized from those extractions — never from raw document text. "
        "Re-running the same folder RESUMES: files whose content hash is "
        "unchanged are not re-extracted. Per-file failures are collected and "
        "reported, never fatal. Reads are policy-gated. Every deliverable is "
        "QA-linted (empty sections, zero-row tables, error cells...) with ONE "
        "bounded refinement round on errors; per-deliverable results are "
        "reported under `qa`."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "folder": {
                "type": "string",
                "description": "Folder of documents (absolute, or workspace-relative)",
            },
            "instructions": {
                "type": "string",
                "description": (
                    "What to extract per document and what the deliverable "
                    "should cover"
                ),
            },
            "output": {
                "type": "string",
                "enum": ["xlsx", "docx", "both"],
                "description": "Deliverable format(s) — default both",
            },
            "max_files": {
                "type": "number",
                "description": "Max documents per run (default 25, cap 100)",
            },
            "recursive": {
                "type": "boolean",
                "description": (
                    "Recurse into nested subfolders (default true; set false for top level only)"
                ),
            },
        },
        "required": ["folder"],
    }

    def __init__(self, router_resolver: "Any | None" = None) -> None:
        #: () -> the platform's ModelRouter — powers extraction + synthesis.
        #: Optional so a bare factory (tests) still constructs; execute then
        #: reports honestly instead of crashing.
        self._router_resolver = router_resolver

    @staticmethod
    def _folder_problem(
        folder: Path,
        args: dict[str, Any],
        *,
        state: bool = True,
        ctx: "ToolContext | None" = None,
    ) -> str:
        """Why ``execute`` would refuse this folder or output, or "".
        ``state``: also test that the folder is there. BLOCKING."""
        ok, reason = fs_read_ok(str(folder))
        if not ok:
            return f"read denied: {reason}"
        if ctx is not None:
            w_ok, w_err = _wall_check_path(folder, ctx, is_dir=True)
            if not w_ok:
                return w_err
        if state and not folder.is_dir():
            return f"not a folder: {folder}"
        output = str(args.get("output") or "both").strip().lower()
        if output not in ("xlsx", "docx", "both"):
            return f"unknown output {output!r} — use xlsx, docx, or both"
        return ""

    preflight_state_tests = ("the folder it reads is there",)

    def rehearsal_preflight(
        self, args: dict[str, Any], ctx: ToolContext, *, after_held: bool = False
    ) -> str:
        """Leap 06-b review: ``execute``'s own checks: the folder it reads
        (that it is there only before a held change), the output it makes,
        and the folder it writes (inside the work folder). BLOCKING."""
        from . import batch as _batch

        try:
            folder = _resolve_read_path(str(args.get("folder", "")), ctx)
            problem = self._folder_problem(folder, args, state=not after_held, ctx=ctx)
            if problem:
                return problem
            safe_path(ctx.workspace, f"batch/{_batch.slug_for(folder)}")
        except (PermissionError, ValueError, OSError) as exc:
            return str(exc)
        return ""

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import batch as _batch

        if self._router_resolver is None:
            return ToolResult(
                ok=False,
                error="batch_documents needs a model router and none is wired",
            )
        def _gate_batch() -> "tuple[Path, Path, bool, bool] | str":
            fld = _resolve_read_path(str(args.get("folder", "")), ctx)
            prob = self._folder_problem(fld, args, ctx=ctx)
            if prob:
                return prob
            try:
                od = safe_path(ctx.workspace, f"batch/{_batch.slug_for(fld)}")
            except Exception as exc:
                return f"{type(exc).__name__}: {exc}"
            rec = True if args.get("recursive") is None else bool(args.get("recursive"))
            wall_on, _t, _c, wall_err = _wall_context(ctx)
            if wall_on and wall_err:
                return wall_err
            return fld, od, (rec and _has_batch_subfolders(fld)), wall_on

        gated_batch = await asyncio.to_thread(_gate_batch)
        if isinstance(gated_batch, str):
            return ToolResult(ok=False, error=gated_batch)
        folder, out_dir, use_recursive, wall_on = gated_batch
        output = str(args.get("output") or "both").strip().lower()
        # 0/omitted falls to the default — the same `or`-default convention as
        # list_folder's `limit` (a 0-document batch is never what was meant).
        max_files = max(1, min(int(args.get("max_files") or 25), 100))
        # PER-FILE PROGRESS (v1.251.0, C-04). A folder of 30 documents is ~30
        # model calls and several minutes, and the registry can only speak once
        # — when this call RETURNS — so without this the user watches nothing
        # happen while real money is spent. Publishing from inside `execute` is
        # unusual here (every other event comes from `registry.invoke`); it is
        # warranted because no per-item channel exists above this layer.
        #
        # GUARDED, and `run_batch` guards it again: a reporting failure must
        # never cost extractions that have already been paid for.
        async def _on_file(index: int, total: int, name: str, status: str) -> None:
            bus = getattr(ctx, "event_bus", None)
            if bus is None:
                return
            try:
                await bus.publish(
                    EventType.BATCH_FILE_DONE,
                    {
                        "folder": str(folder),
                        "index": index,
                        "total": total,
                        "name": name,
                        "status": status,
                    },
                    session_id=ctx.session_id,
                )
            except Exception:  # noqa: BLE001 — progress is never worth the batch
                pass

        try:
            if use_recursive or wall_on:
                result = await _run_batch_recursive(
                    folder,
                    out_dir,
                    self._router_resolver(),
                    instructions=str(args.get("instructions") or ""),
                    output=output,
                    max_files=max_files,
                    on_file=_on_file,
                    config=ctx.config,
                    recurse=use_recursive,
                    ctx=ctx,
                )
            else:
                result = await _batch.run_batch(
                    folder,
                    out_dir,
                    self._router_resolver(),
                    instructions=str(args.get("instructions") or ""),
                    output=output,
                    max_files=max_files,
                    on_file=_on_file,
                    # Step-aware routing (v1.135.0): the live config carries
                    # model_roles so extraction/synthesis can resolve their roles.
                    config=ctx.config,
                )
        except Exception as exc:  # noqa: BLE001 — a batch fails as a report, not a crash
            return ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        ws = Path(ctx.workspace).resolve()

        def _rel(p: str) -> str:
            try:
                return str(Path(p).resolve().relative_to(ws)).replace("\\", "/")
            except ValueError:  # pragma: no cover - deliverables are ws-confined
                return p

        # Capture the absolute deliverables BEFORE relativizing for display —
        # created_paths must be absolute (relative entries are dropped by chat).
        abs_deliverables = [str(Path(p).resolve()) for p in result["deliverables"]]
        result["deliverables"] = [_rel(p) for p in result["deliverables"]]
        result["abs_deliverables"] = abs_deliverables
        parts = [
            f"{result['processed']} extracted",
            f"{result['cached']} cached",
        ]
        if result["failed"]:
            parts.append(f"{len(result['failed'])} FAILED")
        if result["skipped"]:
            parts.append(f"{len(result['skipped'])} skipped")
        lines = [f"batch over {folder}: " + ", ".join(parts)]
        if not result["processed"] and not result["cached"] and not result["failed"]:
            lines.append("no supported documents found in the folder")
        lines += [
            f"deliverable: {rel_p} ({abs_p})"
            for rel_p, abs_p in zip(result["deliverables"], abs_deliverables)
        ]
        lines += [
            f"synthesis ({e['output']}) FAILED: {e['error']}"
            for e in result["synthesis_errors"]
        ]
        # Self-review QA (v1.134.0): one honest line per deliverable — clean,
        # refined, or the findings/refinement failure that remain on disk.
        for name, entry in (result.get("qa") or {}).items():
            n_err = sum(1 for f in entry["findings"] if f["severity"] == "error")
            n_warn = len(entry["findings"]) - n_err
            status = (
                "clean"
                if not entry["findings"]
                else f"{n_err} error(s), {n_warn} warning(s)"
            )
            if entry["refined"]:
                status += " after one refinement round"
            elif entry["refinement_error"]:
                status += f" (refinement kept the original: {entry['refinement_error']})"
            lines.append(f"qa {name}: {status}")
        lines += [
            f"failed: {Path(f['file']).name} — {f['error']}"
            for f in result["failed"]
        ]
        return ToolResult(
            ok=True,
            output="\n".join(lines),
            data=result,
            # v1.166.0: safe again — registry._record now collapses multiple
            # post-hoc creations into ONE `files_delete` envelope row, so a
            # multi-deliverable batch no longer IntegrityErrors the ledger.
            created_paths=abs_deliverables or None,
        )


def document_tools(router_resolver: "Any | None" = None) -> list[Tool]:
    """Build the document tools. ``router_resolver`` (() -> ModelRouter) is
    optional and powers OCR on EVERY reading path — ``read_document``,
    ``extract_pdf``, ``convert_document``, ``redact_scan`` and
    ``batch_documents`` (v1.174.0: it used to reach ``read_document`` alone, so
    the same scan was readable or silent depending on which tool the model
    picked). Without it the tools behave exactly as before (no platform
    dependency)."""
    from .calculate_tool import CalculateTool
    from .data_sandbox import DataSandboxTool
    from .excel_live import excel_live_tools
    from .excel_reconcile import ExcelReconcileTool
    from .excel_trace import ExcelTraceTool
    from .excel_tools import excel_tools
    from .office_live import office_live_tools
    from .office_tools import office_tools
    from .pdf_tools import pdf_page_tools
    from .recording_tools import recording_tools
    from .stack_tools import stack_tools

    return [
        ReadDocumentTool(router_resolver),
        WriteDocumentTool(),
        ExtractPdfTool(router_resolver),
        ConvertDocumentTool(router_resolver),
        ListFolderTool(),
        RedactScanTool(router_resolver),
        RedactPiiTool(router_resolver),
        BatchDocumentsTool(router_resolver),
        *excel_tools(),
        *excel_live_tools(),  # v1.466.0: the workbook that is open in Excel
        *office_live_tools(),  # idea 32-a: the document that is open in Word
        ExcelTraceTool(),  # v1.467.0: how a number is built, and what would change it
        ExcelReconcileTool(),  # v1.469.0: match two lists of transactions, in whole cents
        CalculateTool(),  # v1.465.0: exact arithmetic for every stated figure
        *pdf_page_tools(),
        # v1.564.0 (idea 31-a): a scanned pile becomes named documents — the
        # plan (read on this PC, shown on a card) and its writing (asks).
        *stack_tools(router_resolver),
        # Idea 33-a: a recording becomes a transcript and checked notes,
        # turned into text on this PC (new files in the chat's folder).
        *recording_tools(router_resolver),
        # C-03/C-07/C-09 — docx_edit, compare_documents, pdf_form_fields,
        # pdf_form_fill. A tool that is not in THIS list is registered nowhere,
        # however complete its module is (the v1.218.0 lesson).
        *office_tools(),
        DataSandboxTool(),
    ]
