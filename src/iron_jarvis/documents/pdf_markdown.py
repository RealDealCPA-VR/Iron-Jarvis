"""Structure-preserving PDF (and office/HTML) -> Markdown conversion.

The legacy path flattens a PDF to plain text: :func:`extract_text` runs pypdf's
``extract_text()`` per page and the result is written verbatim into a ``.md``,
so headings, lists and tables are lost. This module upgrades that with
`markitdown <https://github.com/microsoft/markitdown>`_ (MIT), which emits
real Markdown — ``#`` headings, ``-`` bullets, ``|`` tables — for the formats
whose optional dependencies are installed (``markitdown[pdf]`` here covers PDF
and HTML; docx/pptx/xlsx need their own extras).

Two design constraints, both for the frozen Windows build:

* **Type detection by extension, not content-sniffing.** markitdown ships
  magika (an onnxruntime model) to guess a file's type from its bytes. We pass
  an explicit ``StreamInfo(extension=...)`` hint built from the real filename,
  so detection is by suffix and the model is never *invoked* for our calls.
  (Note: ``import markitdown`` still imports magika/onnxruntime eagerly, so a
  frozen build must bundle them regardless — this only avoids running the
  model, not loading it.)
* **Never raise for a readable file.** Any markitdown failure — a missing
  optional dependency, a corrupt file, an empty result — falls back to the
  existing :func:`extract_text` flattened text and logs a warning. Callers get
  the best available text, never an exception.

Public surface:

* :func:`pdf_to_markdown` — a PDF path to structured Markdown.
* :func:`document_to_markdown` — the same, generalised to the other formats
  markitdown can handle (docx/pptx/xlsx/html), with the ``extract_text``
  fallback for anything it can't.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from .readers import extract_text

logger = logging.getLogger("iron_jarvis.documents.pdf_markdown")

_MD_LOCAL = threading.local()

#: Suffixes we route through markitdown for structure-preserving Markdown.
#: PDF and HTML work with the installed ``markitdown[pdf]`` extra; the office
#: formats need their own extras and otherwise fall back to ``extract_text``.
MARKITDOWN_SUFFIXES: frozenset[str] = frozenset(
    {".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm"}
)


def _clean_md_cell(value: object) -> str:
    """Normalize a ``pdfplumber`` table cell to a single clean GFM table cell."""
    if value is None:
        return ""
    text = " ".join(str(value).replace("\r\n", "\n").replace("\r", "\n").split())
    return text.replace("|", "\\|")


def _format_gfm_table(rows: list[list[object]]) -> str:
    """Render a 2D list of table cells as a GitHub-Flavored Markdown table."""
    cleaned: list[list[str]] = [
        [_clean_md_cell(c) for c in row] for row in rows
    ]
    cleaned = [r for r in cleaned if any(cell != "" for cell in r)]
    if len(cleaned) < 2:
        return ""
    ncols = max(len(r) for r in cleaned)
    if ncols < 2:
        return ""
    norm = [r + [""] * (ncols - len(r)) for r in cleaned]
    lines = [
        "| " + " | ".join(norm[0]) + " |",
        "| " + " | ".join("---" for _ in range(ncols)) + " |",
    ]
    for row in norm[1:]:
        lines.append("| " + " | ".join(row) + " |")
    return "\n".join(lines)


def _char_in_bboxes(obj: dict, bboxes: list[tuple[float, float, float, float]], tol: float = 1.0) -> bool:
    """True when a pdfplumber character/word center lies inside any table bbox."""
    x0 = obj.get("x0")
    x1 = obj.get("x1")
    top = obj.get("top")
    bottom = obj.get("bottom")
    if x0 is None or x1 is None or top is None or bottom is None:
        return False
    cx = (float(x0) + float(x1)) * 0.5
    cy = (float(top) + float(bottom)) * 0.5
    for bx0, btop, bx1, bbot in bboxes:
        if (bx0 - tol) <= cx <= (bx1 + tol) and (btop - tol) <= cy <= (bbot + tol):
            return True
    return False


def _render_pdf_page_with_tables(page: object, tables: list[tuple[tuple[float, float, float, float], str]]) -> str:
    """Interleave non-table prose bands with GFM Markdown tables in reading order."""
    ordered = sorted(tables, key=lambda item: (item[0][1], item[0][0]))
    bboxes = [bbox for bbox, _md in ordered]
    non_table_page = page.filter(lambda obj: not _char_in_bboxes(obj, bboxes))  # type: ignore[attr-defined]
    page_w = float(getattr(page, "width", 0.0) or 0.0)
    page_h = float(getattr(page, "height", 0.0) or 0.0)

    blocks: list[str] = []
    cursor_y = 0.0
    for (bx0, btop, bx1, bbot), md_table in ordered:
        band_top = max(0.0, cursor_y)
        band_bot = min(page_h, max(band_top, float(btop)))
        if band_bot - band_top > 1.0 and page_w > 0.0:
            cropped = non_table_page.crop((0.0, band_top, page_w, band_bot))
            txt = (cropped.extract_text() or "").strip()
            if txt:
                blocks.append(txt)
        blocks.append(md_table)
        cursor_y = max(cursor_y, float(bbot))

    if page_h - cursor_y > 1.0 and page_w > 0.0:
        cropped = non_table_page.crop((0.0, max(0.0, cursor_y), page_w, page_h))
        txt = (cropped.extract_text() or "").strip()
        if txt:
            blocks.append(txt)

    return "\n\n".join(blocks)


def _pdf_to_markdown_with_tables(path: Path) -> str | None:
    """When ``pdfplumber`` detects structured tables (``>= 2`` rows and ``>= 2``
    cols) on any page, render the PDF with clean GFM Markdown tables interleaved
    with non-table prose. Returns ``None`` for prose-only PDFs (keeping
    ``markitdown`` untouched) or if ``pdfplumber`` cannot inspect the file."""
    from .readers import _check_size

    _check_size(path, "PDF")
    import pdfplumber

    with pdfplumber.open(str(path)) as pdf:
        if not pdf.pages:
            return None
        page_tables: list[list[tuple[tuple[float, float, float, float], str]]] = []
        any_table = False
        for page in pdf.pages:
            # Fast gate: pdfplumber's default table finder relies on vector
            # lines/rects/curves; prose-only pages skip geometry extraction.
            if not (page.lines or page.rects or page.curves):
                page_tables.append([])
                continue
            found: list[tuple[tuple[float, float, float, float], str]] = []
            for tbl in page.find_tables():
                raw_rows = tbl.extract() or []
                if len(raw_rows) < 2:
                    continue
                md = _format_gfm_table(raw_rows)
                if md:
                    bbox = tuple(float(v) for v in tbl.bbox)
                    found.append((bbox, md))  # type: ignore[arg-type]
            if found:
                any_table = True
            page_tables.append(found)

        if not any_table:
            return None

        rendered_pages: list[str] = []
        for page, found in zip(pdf.pages, page_tables):
            if found:
                page_md = _render_pdf_page_with_tables(page, found)
            else:
                page_md = (page.extract_text() or "").strip()
            if page_md:
                rendered_pages.append(page_md)
        result = "\n\n".join(rendered_pages)
        return result if result.strip() else None


def _markitdown_convert(path: Path, *, _ooxml_checked: bool = False) -> str:
    """Convert ``path`` via markitdown, passing an explicit extension hint.

    Reuses one ``MarkItDown(enable_plugins=False)`` instance per thread so
    repeated conversions avoid re-instantiating the converter registry while
    remaining thread-safe. Raises whatever markitdown raises so the callers
    can decide to fall back. Returns the Markdown text content.
    """
    from markitdown import MarkItDown, StreamInfo

    ext = path.suffix.lower()
    if ext in (".docx", ".pptx", ".xlsx", ".xlsm") and not _ooxml_checked:
        from .readers import _check_ooxml_unpacked_size, _guard_office_encrypted

        _guard_office_encrypted(path)
        _check_ooxml_unpacked_size(path, ext.lstrip(".").upper())
    # Extension-only hint => type detection is by suffix, not the magika model.
    stream_info = StreamInfo(extension=ext)
    md = getattr(_MD_LOCAL, "instance", None)
    if md is None or getattr(_MD_LOCAL, "cls", None) is not MarkItDown:
        md = MarkItDown(enable_plugins=False)
        _MD_LOCAL.instance = md
        _MD_LOCAL.cls = MarkItDown
    result = md.convert(str(path), stream_info=stream_info)
    return result.text_content or ""


def document_to_markdown(path: str | Path) -> str:
    """Return Markdown for ``path``, structure-preserving where possible.

    PDFs with structured tables detected by ``pdfplumber`` render clean GFM
    Markdown tables interleaved with prose; prose-only PDFs and other
    markitdown formats go through markitdown; everything else (and any
    conversion failure) falls back to :func:`extract_text`. Never raises for a
    readable file — a conversion problem degrades to plain text with a logged
    warning.
    """
    p = Path(path)
    suffix = p.suffix.lower()
    ooxml_checked = False
    if suffix in (".docx", ".pptx", ".xlsx", ".xlsm"):
        from .readers import _check_ooxml_unpacked_size, _guard_office_encrypted

        _guard_office_encrypted(p)
        _check_ooxml_unpacked_size(p, suffix.lstrip(".").upper())
        ooxml_checked = True

    if suffix == ".pdf":
        try:
            table_md = _pdf_to_markdown_with_tables(p)
        except Exception as exc:  # corrupt/encrypted PDF -> fall through to markitdown / extract_text
            logger.debug(
                "pdfplumber table pass skipped for %s (%s: %s)",
                p.name,
                type(exc).__name__,
                exc,
            )
        else:
            if table_md and table_md.strip():
                return table_md

    if suffix in MARKITDOWN_SUFFIXES:
        try:
            text = _markitdown_convert(p, _ooxml_checked=ooxml_checked)
        except Exception as exc:  # missing extra, corrupt file, etc.
            logger.warning(
                "markitdown could not convert %s (%s: %s); "
                "falling back to flattened text",
                p.name,
                type(exc).__name__,
                exc,
            )
        else:
            if text.strip():
                return text
            # An empty markitdown result may just mean a scanned/image PDF;
            # the legacy extractor sometimes still finds text, so try it.
            logger.warning(
                "markitdown returned empty text for %s; "
                "falling back to flattened text",
                p.name,
            )

    return extract_text(p, _ooxml_checked=ooxml_checked)


def pdf_to_markdown(path: str | Path) -> str:
    """Convert a PDF to structured Markdown (falls back to flattened text).

    Thin specialisation of :func:`document_to_markdown` for the priority PDF
    case. Passing a non-PDF path still works — it is routed the same way — but
    the intent (and the docstring contract) is PDF in, Markdown out.
    """
    return document_to_markdown(path)
