"""Document text extraction (readers).

``extract_text(path)`` reads a real-world file and returns its text content,
dispatching on the lowercased filename suffix:

* ``.pdf``  -> pypdf (join every page's ``extract_text()``); optional ``page_range``.
* ``.docx`` -> python-docx (headers/footers + body in document order + tables +
  footnotes/endnotes).
* ``.xlsx`` -> openpyxl (typed date formatting + formula fallback); optional ``sheet``.
* ``.pptx`` -> python-pptx (shapes + tables + speaker notes + groups); optional
  ``page_range`` (slides).
* ``.csv``  -> stdlib csv (tab-joined rows), encoding-detected.
* ``.rtf``  -> striprtf if available, else a control-word stripper.
* ``.txt/.md/.json/.py/.js/.ts/.html/.yaml/.yml/.log`` and any unknown-but-text
  file -> encoding-detected decode (utf-8-sig → charset-normalizer → cp1252 →
  latin-1, so cp1252/latin-1 office exports survive instead of turning into
  replacement chars).
* ``.png/.jpg/.jpeg/.gif/.bmp/.webp`` -> Pillow, returning a concise note such as
  ``"[image PNG 800x600, mode RGB]"``. Transcription of an image (or of an
  image-only PDF) needs a vision model and therefore an async router call, so
  it lives in :mod:`.ocr`; what this module does is serve an ALREADY-CACHED
  transcription of the same bytes when one exists, so callers that never learned
  about OCR still see the text instead of a size note.

Reliability guarantees the office-daily-driver path depends on:

* Encrypted PDFs and OLE/CFB-wrapped (password-protected) Office files raise a
  CLEAR error instead of a cryptic ``BadZipFile`` / garbage.
* A PDF/docx/pptx that extracts to effectively nothing returns a sentinel string
  so an agent can distinguish "scanned/image-only, unreadable" from "genuinely
  empty" rather than an ambiguous ``""``.
* Files above ~100 MB short-circuit with a clear error (PDF/text/unknown paths)
  instead of blowing up memory.

A clear :class:`ValueError` is raised for a genuinely unsupported / binary type
or a named legacy format (.doc/.xls/.ppt/.odt) that needs conversion first.
"""

from __future__ import annotations

import csv
import datetime as _dt
import io
import re
from collections.abc import Iterable
from pathlib import Path

#: A stray leading BOM (U+FEFF) survives some decodes; strip it so callers never
#: see it as the first character of otherwise-clean text.
_FEFF = "﻿"

#: Hard ceiling for the whole-file read paths (PDF/text/unknown/Office). Reading
#: the user's real files must never OOM the daemon; slices go through page_range.
_MAX_BYTES = 100 * 1024 * 1024
#: Hard cap on zip archive member count inside OOXML files (.docx/.xlsx/.pptx; C17-B12).
_MAX_OOXML_MEMBERS = 10_000

#: Returned when a PDF yields no extractable text — almost always a scanned /
#: image-only document. Kept as an exact, greppable sentinel so agents (and the
#: dashboard) can branch on "unreadable" vs. "genuinely empty".
_SCANNED_PDF_SENTINEL = (
    "[no extractable text — likely a scanned/image-only PDF; OCR not available]"
)

#: Public alias — callers that must branch on "unreadable scan" (redaction, the
#: batch pipeline, the OCR reach point) compare against THIS rather than
#: re-spelling the sentence, so the two can never drift apart.
SCANNED_PDF_SENTINEL = _SCANNED_PDF_SENTINEL

#: OLE2 / Compound File Binary magic. Encrypted OOXML (a password-protected
#: .docx/.xlsx/.pptx) is wrapped in this container, so python-docx/openpyxl see
#: it as "not a zip file". Detect it up front to give an honest error.
_OLE_MAGIC = b"\xd0\xcf\x11\xe0"

#: OOXML suffixes — zip containers, so their bytes are checkable up front.
_OOXML_SUFFIXES: frozenset[str] = frozenset({".docx", ".xlsx", ".pptx"})

#: PDF magic. A file NAMED .xlsx whose bytes start with this is a PDF someone
#: renamed — real, and in the acceptance folder this wave was built from
#: ("ORGANIZED NUMBERS FOR HOUSES 2025.xlsx", 71 KB, `%PDF-1.4`). openpyxl
#: reported ``BadZipFile: File is not a zip file``, which tells an agent
#: nothing it can act on, so the file was simply unreadable — on a job whose
#: whole point was to notice that filenames do not match contents.
_PDF_MAGIC = b"%PDF-"


def _head_bytes(p: Path, n: int = 8) -> bytes:
    try:
        with open(p, "rb") as f:
            return f.read(n)
    except OSError:
        return b""

#: Suffixes read verbatim as encoding-detected text.
_TEXT_SUFFIXES: frozenset[str] = frozenset(
    {
        ".txt",
        ".md",
        ".json",
        ".py",
        ".js",
        ".ts",
        ".html",
        ".htm",
        ".yaml",
        ".yml",
        ".log",
    }
)

#: Raster image suffixes -> described, never OCR'd.
_IMAGE_SUFFIXES: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}
)

#: Structured document suffixes handled by dedicated parsers.
_DOC_SUFFIXES: frozenset[str] = frozenset(
    {".pdf", ".docx", ".xlsx", ".pptx", ".csv", ".rtf"}
)

#: Legacy binary Office / ODF formats we cannot parse — mapped to an honest
#: error naming the format and the modern target to convert to.
#:
#: ``.doc`` AND ``.xls`` LEFT THIS TABLE IN C-10: both are read now (xlrd, and
#: Word's own conversion), and their branches in :func:`extract_text` return
#: before this dict is consulted — so the two rows had become unreachable text
#: still telling a reader that the app cannot open a file it opens.
_LEGACY_HINTS: dict[str, str] = {
    ".ppt": "legacy PowerPoint 97-2003 (.ppt) — convert it to .pptx first",
    ".odt": "OpenDocument Text (.odt) — convert it to .docx first",
    ".ods": "OpenDocument Spreadsheet (.ods) — convert it to .xlsx first",
    ".odp": "OpenDocument Presentation (.odp) — convert it to .pptx first",
}

#: Every suffix ``extract_text`` knows how to read (unknown text files also work,
#: but are not advertised here).
#:
#: THE LEGACY PAIR IS IN IT (C-10), and leaving them out was not cosmetic:
#: ``convert_document`` GATES on this set, so "turn this .doc into a .docx" was
#: refused with "supported source formats: ..." before the branch that does
#: exactly that could run — the mechanism shipped and the feature did not
#: (measured against a live daemon). ``.xls`` reads through xlrd and ``.doc``
#: through Word; a ``.doc`` on a PC with no Word still fails, but with the
#: reader's honest "Microsoft Word is not installed" reason instead of a list
#: implying the format is unknown.
SUPPORTED_READ: set[str] = set(
    _DOC_SUFFIXES | _TEXT_SUFFIXES | _IMAGE_SUFFIXES | {".xls", ".doc"}
)


def _cached_ocr_text(p: Path, *, keep: str = "") -> str:
    """A PREVIOUS OCR transcription of these exact bytes, or ``keep``.

    This is the one place OCR reaches callers that know nothing about it —
    ``read_file``'s office redirect, the CLI's ``read`` command, the project
    ingest route. It can only ever REPLACE a useless sentinel with text that a
    vision model really produced (the cache stores successes only, keyed by
    content hash), and the returned text carries its own disclosure line, so
    nobody downstream can mistake a transcription for a text layer. A miss —
    the common case, and the only case before anything has ever been OCR'd —
    costs one dictionary check and returns ``keep`` unchanged.

    The banner SAYS "cached" (v1.174.0), using the same constant
    ``ocr_document`` appends on its own cache hit. The two lanes serve the same
    stored record and told different stories: the async one disclosed the hit
    and this one reported a fresh transcription, which is the honesty rule
    ("a skipped-because-cached read must say so") broken in the lane the user
    reaches through ``read_file``.
    """
    try:
        # lazy: ocr imports this module
        from .ocr import CACHED_NOTE_SUFFIX, lookup_cached_text

        hit = lookup_cached_text(p)
    except Exception:  # noqa: BLE001 — a cache fault must never fail a read
        return keep
    if hit is None:
        return keep
    text, note = hit
    banner = f"[{note or 'text recovered via OCR'}{CACHED_NOTE_SUFFIX}]"
    return f"{keep}\n{banner}\n\n{text}" if keep else f"{banner}\n\n{text}"


def extract_text(
    path: str | Path,
    *,
    page_range: str | None = None,
    sheet: str | int | None = None,
    use_ocr_cache: bool = True,
    layout: "dict | None" = None,
    _ooxml_checked: bool = False,
) -> str:
    """Return the text content of ``path``, dispatched by file suffix.

    ``layout`` (v1.549.0, idea 30-a; optional): a dict the PDF, Word and
    sheet readers fill with WHERE each page, paragraph, table row or sheet
    row starts in the returned text (``documents/sources.source_map_for``
    turns it into a read's map of figures). The text itself is exactly the
    same with or without it.

    ``page_range`` (e.g. ``"2"``, ``"1-3"``, ``"2-"``, ``"1,4-6"``; 1-based,
    inclusive) slices PDF pages / PPTX slides. ``sheet`` (name or 0-based index)
    selects a single worksheet of an XLSX. Both are ignored by formats they do
    not apply to.

    ``use_ocr_cache`` (v1.174.0) lets an image-only PDF or a raster image be
    served from a PREVIOUS OCR transcription of the same bytes instead of the
    "no extractable text" sentinel (see :func:`_cached_ocr_text`). It applies
    only to the whole document (never a ``page_range`` slice, which the
    document-level transcript does not answer) and only when the extraction
    produced nothing. Redaction passes ``False``: a redactor must see the file's
    REAL text layer, or it would rebuild a scan from transcribed text and call
    that a redaction.

    Raises :class:`ValueError` for a truly unsupported / binary file type (or a
    password-protected / oversized / legacy file) and :class:`FileNotFoundError`
    if the path does not exist.
    """
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"no such file: {p}")
    if p.is_dir():
        raise ValueError(f"path is a directory, not a document: {p}")

    suffix = p.suffix.lower()
    # CONTENT BEATS EXTENSION when the two disagree (v1.174.0). A PDF renamed
    # .xlsx used to die on `BadZipFile: File is not a zip file` — a cryptic no
    # for a file we can read perfectly, on the very job (rename these by their
    # contents) that exists because names lie. Read it as what it IS and SAY
    # SO: the mismatch is itself the answer the caller was looking for.
    mislabel = ""
    if suffix in _OOXML_SUFFIXES and _head_bytes(p, 5) == _PDF_MAGIC:
        mislabel = (
            f"[NOTE: this file is named {p.name} but its contents are a PDF — "
            "reading it as a PDF; the extension does not match the file]\n"
        )
        suffix = ".pdf"
    # A slice asks about specific pages; the cached transcript covers the whole
    # document and cannot honestly answer it.
    ocr_cache_ok = use_ocr_cache and not str(page_range or "").strip()
    if suffix == ".pdf":
        text = _read_pdf(p, page_range=page_range, layout=layout)
        if ocr_cache_ok and text == _SCANNED_PDF_SENTINEL:
            # DROP the sentinel on a hit — do not stack the transcript on top of
            # it. Keeping both handed the model "[no extractable text — likely a
            # scanned/image-only PDF; OCR not available]" immediately followed by
            # the OCR output, and a model relaying the first half tells the user
            # their document could not be read while holding its text.
            # (Images keep their size note: dimensions are real information the
            # transcription does not contain, and callers branch on it.)
            text = _cached_ocr_text(p) or text
            if layout is not None:
                layout.pop("pages", None)  # a transcript: its own page labels say where
        if layout is not None and mislabel and layout.get("pages"):
            layout["pages"] = [[n, off + len(mislabel)] for n, off in layout["pages"]]
        return mislabel + text
    if suffix == ".docx":
        return _read_docx(p, layout=layout, _ooxml_checked=_ooxml_checked)
    if suffix == ".xlsx":
        return _read_xlsx(p, sheet=sheet, layout=layout, _ooxml_checked=_ooxml_checked)
    if suffix == ".pptx":
        return _read_pptx(p, page_range=page_range, _ooxml_checked=_ooxml_checked)
    if suffix == ".csv":
        return _read_csv(p, layout=layout)
    if suffix == ".rtf":
        return _read_rtf(p)
    if suffix in _IMAGE_SUFFIXES:
        # The size note is KEPT as the first line: an image's dimensions are
        # real information, and existing callers branch on it.
        described = _describe_image(p)
        return _cached_ocr_text(p, keep=described) if ocr_cache_ok else described
    if suffix == ".xls":
        # C-10: legacy workbooks are read directly (xlrd, pure Python) instead
        # of stopping the job with "convert it first".
        from .legacy import xls_text

        return xls_text(p, sheet=sheet)
    if suffix == ".doc":
        # C-10: Word itself re-saves it as .docx (cached by content) — faithful,
        # and honestly refused with the reason when Word is not installed.
        from .legacy import doc_text

        return doc_text(p)
    if suffix in _LEGACY_HINTS:
        # Named legacy format: fail with a useful next step, not "binary file".
        raise ValueError(f"cannot read {_LEGACY_HINTS[suffix]}")
    if suffix in _TEXT_SUFFIXES:
        _check_size(p, "text file")
        return _decode_bytes(p.read_bytes())

    # Unknown suffix: sniff for binary content; decode if it looks like text.
    return _read_unknown(p)


# --- encoding + size helpers --------------------------------------------------


def _decode_bytes(data: bytes) -> str:
    """Best-effort decode of arbitrary text bytes, never raising.

    Order matters and is deliberate: utf-8 (with BOM stripping) is correct for
    the vast majority and for Excel/Windows CSV exports that prepend a UTF-8 BOM;
    cp1252 (strict) is the single most common Windows legacy codepage and MUST
    win over statistical guessing — charset-normalizer notoriously mis-detects
    short cp1252 strings as Latin-2 (turning 0xEF 'ï' into 'ď'), which is exactly
    the corruption we are here to prevent; charset-normalizer therefore runs only
    for bytes cp1252 rejects (its 5 undefined code points), where a smart guess
    genuinely helps; latin-1 maps all 256 byte values so it never raises and acts
    as the final safety net. Hard-coding utf-8 (the old behaviour) silently
    corrupted cp1252/latin-1 files into � characters.
    """
    if not data:
        return ""
    # 0. UTF-16 with its marker (v1.464.0). Excel's "Unicode Text" export and
    #    Windows PowerShell's ">" both write it. Every byte of it is also valid
    #    cp1252, so step 2 used to return it as letters with a NUL after each
    #    one, and no error. The marker is unambiguous: UTF-8 text cannot start
    #    with either pair of bytes.
    if data[:2] in (bytes([0xFF, 0xFE]), bytes([0xFE, 0xFF])) and len(data) % 2 == 0:
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    # 1. UTF-8 (utf-8-sig also consumes a leading BOM). Strict so non-UTF-8
    #    bytes fall through to the legacy attempts instead of mojibake.
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    # 2. Windows-1252 (strict): the deterministic, correct answer for the common
    #    legacy-office case. Its 5 undefined bytes raise and fall through.
    try:
        return data.decode("cp1252").lstrip(_FEFF)
    except UnicodeDecodeError:
        pass
    # 3. charset-normalizer (optional) — only reached for cp1252-invalid bytes,
    #    where statistical detection of the real codepage beats a blind fallback.
    try:
        from charset_normalizer import from_bytes  # optional dependency

        best = from_bytes(data).best()
        if best is not None:
            return str(best).lstrip(_FEFF)
    except Exception:  # missing dep or detection failure — degrade gracefully
        pass
    # 4. latin-1 is total (all 256 bytes map) so this is the guaranteed decode.
    try:
        return data.decode("latin-1").lstrip(_FEFF)
    except UnicodeDecodeError:
        # 5. Truly pathological — never lose the read; replace the bad bytes.
        return data.decode("utf-8", errors="replace").lstrip(_FEFF)


def _check_size(p: Path, label: str) -> None:
    """Raise a clear error if ``p`` exceeds the whole-file read ceiling."""
    size = p.stat().st_size
    if size > _MAX_BYTES:
        mb = size / (1024 * 1024)
        raise ValueError(
            f"{label} is too large to read safely ({mb:.0f} MB > 100 MB) — "
            "extract a slice (page_range/sheet) or use a smaller export"
        )


#: Only Stored and Deflate are valid OOXML (ECMA-376) compression methods;
#: LZMA/BZIP2 lack bounded max_length decompression in CPython ZipExtFile (C21-B10).
_ALLOWED_OOXML_COMPRESS = frozenset({0, 8})  # ZIP_STORED=0, ZIP_DEFLATED=8
_OOXML_RATIO_FLOOR_BYTES = 4 * 1024 * 1024
_OOXML_MAX_RATIO = 200
_OOXML_READ_CHUNK = 65536


def _check_ooxml_zip_bounds(
    zf: Any,
    label: str,
    *,
    max_bytes: int | None = None,
    strict_integrity: bool = True,
) -> None:
    """Validate an open OOXML :class:`zipfile.ZipFile` against member count,
    unsupported compression methods (LZMA/BZIP2), extreme compression ratio,
    and spoofed-header zip bombs via bounded chunked streaming (C17-B12,
    C21-B10)."""
    import zipfile
    import zlib

    limit = _MAX_BYTES if max_bytes is None else max_bytes
    infos = zf.infolist()
    if len(infos) > _MAX_OOXML_MEMBERS:
        raise ValueError(
            f"{label} contains too many archive entries to read safely "
            f"({len(infos)} > {_MAX_OOXML_MEMBERS})"
        )
    declared_total = 0
    compressed_total = 0
    for info in infos:
        if getattr(info, "flag_bits", 0) & 0x1:
            raise ValueError(
                f"{label} contains encrypted archive entries and cannot be read safely"
            )
        ctype = getattr(info, "compress_type", zipfile.ZIP_DEFLATED)
        if ctype not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise ValueError(
                f"{label} uses an unsupported archive compression method and cannot be read safely"
            )
        declared_total += max(0, int(getattr(info, "file_size", 0) or 0))
        compressed_total += max(0, int(getattr(info, "compress_size", 0) or 0))
    if declared_total > limit:
        mb = declared_total / (1024 * 1024)
        limit_mb = limit / (1024 * 1024)
        raise ValueError(
            f"{label} is too large once unpacked to read safely "
            f"({mb:.1f} MB > {limit_mb:.0f} MB)"
        )
    if (
        declared_total > _OOXML_RATIO_FLOOR_BYTES
        and compressed_total > 0
        and (declared_total / compressed_total) > _OOXML_MAX_RATIO
    ):
        raise ValueError(
            f"{label} has an unsafe archive compression ratio and cannot be read safely"
        )
    actual_total = 0
    for info in infos:
        if info.is_dir():
            continue
        declared_member = max(0, int(getattr(info, "file_size", 0) or 0))
        member_actual = 0
        stream: Any = None
        try:
            with zf.open(info, "r") as stream:
                while True:
                    chunk = stream.read(_OOXML_READ_CHUNK)
                    if not chunk:
                        break
                    n = len(chunk)
                    member_actual += n
                    actual_total += n
                    if member_actual > declared_member:
                        raise ValueError(
                            f"{label} has inconsistent archive size metadata and cannot be read safely"
                        )
                    if actual_total > limit:
                        mb = actual_total / (1024 * 1024)
                        limit_mb = limit / (1024 * 1024)
                        raise ValueError(
                            f"{label} is too large once unpacked to read safely "
                            f"({mb:.1f} MB > {limit_mb:.0f} MB)"
                        )
                    if (
                        actual_total > _OOXML_RATIO_FLOOR_BYTES
                        and compressed_total > 0
                        and (actual_total / compressed_total) > _OOXML_MAX_RATIO
                    ):
                        raise ValueError(
                            f"{label} has an unsafe archive compression ratio and cannot be read safely"
                        )
                # Python's ZipExtFile truncates reads at info.file_size, so a
                # spoofed-header Deflate bomb (even with matching spoofed CRC)
                # leaves the zlib stream unfinished after EOF (C21-B10).
                decomp = getattr(stream, "_decompressor", None)
                if decomp is not None and (
                    not getattr(decomp, "eof", True)
                    or bool(getattr(decomp, "unconsumed_tail", b""))
                ):
                    raise ValueError(
                        f"{label} has inconsistent archive size metadata and cannot be read safely"
                    )
        except ValueError:
            raise
        except RuntimeError:
            # Office encryption is OLE EncryptedPackage, never per-entry ZIP
            # encryption; never abort scanning remaining members (C21-B10).
            raise ValueError(
                f"{label} contains encrypted archive entries and cannot be read safely"
            ) from None
        except zipfile.BadZipFile:
            decomp = getattr(stream, "_decompressor", None) if stream is not None else None
            truncated_deflate = decomp is not None and (
                not getattr(decomp, "eof", True)
                or bool(getattr(decomp, "unconsumed_tail", b""))
            )
            if strict_integrity or truncated_deflate:
                raise ValueError(
                    f"{label} has inconsistent or damaged archive size metadata and cannot be read safely"
                ) from None
            continue
        except (zlib.error, EOFError):
            if strict_integrity:
                raise ValueError(
                    f"{label} has inconsistent or damaged archive size metadata and cannot be read safely"
                ) from None
            continue
        except OSError:
            continue


def _check_ooxml_unpacked_size(
    p: Path, label: str, *, max_bytes: int | None = None
) -> None:
    """Guard OOXML zip containers (.docx/.xlsx/.pptx) against zip bombs before
    handing them to python-docx/openpyxl/python-pptx (C17-B12, C21-B10)."""
    import zipfile

    try:
        with zipfile.ZipFile(p, "r") as zf:
            _check_ooxml_zip_bounds(zf, label, max_bytes=max_bytes)
    except (zipfile.BadZipFile, OSError):
        return


def _read_unknown(p: Path) -> str:
    """Read an unknown-suffix file as text, streaming-limited and NUL-sniffed."""
    _check_size(p, "file")
    # Sniff the head for a NUL byte (a reliable binary marker) BEFORE committing
    # to decode the whole file, and read in bounded chunks rather than one big
    # read_bytes() of a potentially huge unknown blob.
    chunks: list[bytes] = []
    with open(p, "rb") as f:
        head = f.read(65536)
        if b"\x00" in head:
            raise ValueError(f"unsupported binary file type: {p.suffix or p.name!r}")
        chunks.append(head)
        while True:
            block = f.read(1024 * 1024)
            if not block:
                break
            if b"\x00" in block:
                raise ValueError(
                    f"unsupported binary file type: {p.suffix or p.name!r}"
                )
            chunks.append(block)
    return _decode_bytes(b"".join(chunks))


def _guard_office_encrypted(p: Path) -> None:
    """Raise a clear error if an OOXML file is really an encrypted OLE container.

    A password-protected .docx/.xlsx/.pptx is not a zip — it is an OLE/CFB
    "EncryptedPackage". python-docx/openpyxl would otherwise surface the
    misleading ``BadZipFile: File is not a zip file``.
    """
    try:
        with open(p, "rb") as f:
            head = f.read(8)
    except OSError:
        return
    if head.startswith(_OLE_MAGIC):
        kind = p.suffix.lstrip(".") or "office"
        raise ValueError(
            f"{kind} file is password-protected/encrypted — provide an "
            "unprotected copy to read it"
        )


def _nonempty_or_sentinel(text: str, *, kind: str) -> str:
    """Return ``text``, or a clear sentinel when it is effectively empty.

    Lets an agent tell "unreadable (scanned/image-only)" apart from a document
    that legitimately contains no text, instead of an ambiguous empty string.
    """
    if text.strip():
        return text
    if kind == "pdf":
        return _SCANNED_PDF_SENTINEL
    return (
        f"[no extractable text in this {kind} — it may be image-only, "
        "empty, or password-protected]"
    )


#: C15-B11: maximum comma-separated tokens accepted by :func:`_page_indices`.
_MAX_PAGE_SPEC_TOKENS = 512


def _page_indices(spec: str | None, total: int) -> Iterable[int]:
    """Parse a 1-based inclusive page/slide spec into sorted 0-based indices.

    Accepts single pages, ``a-b`` ranges (open-ended ``a-`` allowed), and
    comma-separated lists, e.g. ``"1,3-5,8-"``. Negative page numbers are
    refused, ranges are clamped to ``[1, total]`` BEFORE iterating, and token
    count is bounded (C15-B11). ``None`` means "everything".
    """
    if spec is None or str(spec).strip() == "":
        return range(max(0, total))
    raw_parts = str(spec).split(",")
    if len(raw_parts) > _MAX_PAGE_SPEC_TOKENS:
        raise ValueError(f"invalid page_range {spec!r}: too many range segments")
    keep: set[int] = set()
    for raw in raw_parts:
        part = raw.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, _, b = part.partition("-")
                a_s, b_s = a.strip(), b.strip()
                if not a_s:
                    # Reject negative page numbers like "-5" (not a 1-based range).
                    raise ValueError("negative or missing start page")
                start = int(a_s)
                end = int(b_s) if b_s else total
                if start < 1 or (b_s and end < 1):
                    raise ValueError("page numbers must be >= 1")
            else:
                start = end = int(part)
                if start < 1:
                    raise ValueError("page numbers must be >= 1")
        except ValueError:
            raise ValueError(f"invalid page_range {spec!r}") from None
        if total <= 0:
            continue
        lo = max(1, start)
        hi = min(total, end)
        if lo <= hi:
            keep.update(range(lo - 1, hi))
    return sorted(keep)


# --- structured-format readers ------------------------------------------------


def _layout_starts(parts: "list[str]", limit: int = 65_536) -> "list[int]":
    """Where each of ``parts`` starts once they are joined with newlines,
    up to ``limit`` characters in (the model is shown far less)."""
    out: list[int] = []
    at = 0
    for part in parts:
        if at > limit:
            break
        out.append(at)
        at += len(part) + 1
    return out


def _read_pdf(p: Path, *, page_range: str | None = None, layout: "dict | None" = None) -> str:
    _check_size(p, "PDF")
    from pypdf import PdfReader

    reader = PdfReader(str(p))
    if reader.is_encrypted:
        # Try the empty password (common for owner-only restrictions). A return
        # of 0 / PasswordType.NOT_DECRYPTED means it is still locked.
        try:
            unlocked = reader.decrypt("")
        except Exception:
            unlocked = 0
        if not unlocked:
            # H-31 (review 8): never "provide the password". Every failure of
            # a marked reader goes through the chat's injection scan, which
            # reads that as a request for a secret: the chat lost trust and
            # the model never learned why (test_h31_deck_words's guard).
            raise ValueError(
                "PDF is password-protected, so it cannot be read; an "
                "unlocked copy of it can be"
            )
    pages = reader.pages
    idxs = list(_page_indices(page_range, len(pages)))
    texts = [(pages[i].extract_text() or "") for i in idxs]
    text = "\n".join(texts)
    if layout is not None:
        # v1.549.0 (30-a): where each page starts, by its own number.
        layout["kind"] = "pdf"
        if text.strip():
            layout["pages"] = [[i + 1, at] for i, at in zip(idxs, _layout_starts(texts))]
    return _nonempty_or_sentinel(text, kind="pdf")


def _iter_block_items(doc):
    """Yield the document body's paragraphs and tables IN DOCUMENT ORDER.

    ``doc.paragraphs`` and ``doc.tables`` are separate flat lists that lose the
    interleaving, so a table between two paragraphs would float out of place.
    Walking the body XML keeps tables inline with the surrounding prose.
    """
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


def _docx_notes(doc) -> list[str]:
    """Extract footnote/endnote text (python-docx has no first-class API).

    The notes live in the ``word/footnotes.xml`` / ``word/endnotes.xml`` parts;
    parse their ``w:t`` runs directly. Default separator entries carry no text
    and are naturally skipped by the strip check.
    """
    W_T = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t"
    notes: list[str] = []
    try:
        from lxml import etree

        parts = list(doc.part.package.iter_parts())
    except Exception:
        return notes
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    for part in parts:
        name = str(getattr(part, "partname", ""))
        if not (name.endswith("footnotes.xml") or name.endswith("endnotes.xml")):
            continue
        try:
            root = etree.fromstring(part.blob, parser=parser)
        except Exception:
            continue
        for t in root.iter(W_T):
            if t.text and t.text.strip():
                notes.append(t.text)
    return notes


def _docx_table_lines(table, *, depth: int = 0) -> list[str]:
    """Render rows of a python-docx Table, deduplicating merged cells by
    ``cell._tc`` element identity and recursing into nested tables inside cells."""
    lines: list[str] = []
    seen_tc: set = set()
    for row in table.rows:
        row_cells: list[str] = []
        nested_lines: list[str] = []
        for cell in row.cells:
            tc = cell._tc
            if tc in seen_tc:
                continue
            seen_tc.add(tc)
            row_cells.append(cell.text)
            if depth < 4:
                for nested in getattr(cell, "tables", ()):
                    nested_lines.extend(_docx_table_lines(nested, depth=depth + 1))
        if row_cells:
            lines.append("\t".join(row_cells))
        lines.extend(nested_lines)
    return lines


def _docx_hf_parts(container) -> list[str]:
    """Paragraphs and tables from a Word header/footer container."""
    out: list[str] = []
    if container is None or container.is_linked_to_previous:
        return out
    for para in container.paragraphs:
        if para.text.strip():
            out.append(para.text)
    for tbl in getattr(container, "tables", ()):
        for line in _docx_table_lines(tbl):
            if line.strip():
                out.append(line)
    return out


def _read_docx(
    p: Path,
    *,
    layout: "dict | None" = None,
    _ooxml_checked: bool = False,
) -> str:
    if not _ooxml_checked:
        _guard_office_encrypted(p)
    _check_size(p, "docx")
    if not _ooxml_checked:
        _check_ooxml_unpacked_size(p, "docx")
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = docx.Document(str(p))
    parts: list[str] = []
    # v1.549.0 (30-a): which part is which body paragraph / table row.
    places: list[tuple[int, tuple]] = []

    # Section headers first — letterheads, document titles and running banners
    # (often the single highest-value text) live here, including header tables.
    for section in doc.sections:
        parts.extend(_docx_hf_parts(section.header))
        if getattr(section, "different_first_page_header_footer", False):
            parts.extend(_docx_hf_parts(getattr(section, "first_page_header", None)))
        even_hdr = getattr(section, "even_page_header", None)
        if even_hdr is not None:
            parts.extend(_docx_hf_parts(even_hdr))

    # Body in document order so tables stay inline with surrounding paragraphs.
    paragraph_no = table_no = 0
    for block in _iter_block_items(doc):
        if isinstance(block, Paragraph):
            paragraph_no += 1
            places.append((len(parts), ("p", paragraph_no)))
            parts.append(block.text)
        elif isinstance(block, Table):
            table_no += 1
            seen_tc: set = set()
            for row_no, row in enumerate(block.rows, start=1):
                row_cells: list[str] = []
                nested_lines: list[str] = []
                for cell in row.cells:
                    tc = cell._tc
                    if tc in seen_tc:
                        continue
                    seen_tc.add(tc)
                    row_cells.append(cell.text)
                    for nested in getattr(cell, "tables", ()):
                        nested_lines.extend(_docx_table_lines(nested, depth=1))
                places.append((len(parts), ("t", table_no, row_no)))
                parts.append("\t".join(row_cells))
                for nline in nested_lines:
                    if nline.strip():
                        parts.append(nline)

    # Section footers (page footers, disclaimers, addresses, footer tables).
    for section in doc.sections:
        parts.extend(_docx_hf_parts(section.footer))
        if getattr(section, "different_first_page_header_footer", False):
            parts.extend(_docx_hf_parts(getattr(section, "first_page_footer", None)))
        even_ftr = getattr(section, "even_page_footer", None)
        if even_ftr is not None:
            parts.extend(_docx_hf_parts(even_ftr))

    parts.extend(_docx_notes(doc))
    text = "\n".join(parts)
    if layout is not None:
        layout["kind"] = "docx"
        starts = _layout_starts(parts)
        layout["blocks"] = [
            [starts[i], starts[i] + len(parts[i]), *place]
            for i, place in places if i < len(starts)
        ]
    return _nonempty_or_sentinel(text, kind="docx")


def _fmt_has_time(number_format: str | None) -> bool:
    """True if an Excel number-format code renders a time component.

    ``h``/``s``/``AM/PM``/``A/P`` are unambiguous time tokens; ``m`` alone is
    skipped because it is month-or-minute depending on neighbours.
    """
    if not number_format:
        return False
    fmt = number_format.lower()
    return any(tok in fmt for tok in ("h", "s", "am/pm", "a/p"))


def _fmt_cell(value, number_format: str | None) -> str:
    """Render a cell value as text, formatting dates/times by TYPE.

    A date-only value (midnight and no time in its number-format) becomes a bare
    ISO date — no spurious ``" 00:00:00"`` — while a value that actually carries
    a time keeps it.
    """
    if value is None:
        return ""
    # datetime is a subclass of date, so test it FIRST.
    if isinstance(value, _dt.datetime):
        midnight = value.hour == 0 and value.minute == 0 and value.second == 0
        if midnight and not _fmt_has_time(number_format):
            return value.date().isoformat()
        return value.isoformat(sep=" ")
    if isinstance(value, _dt.date):
        return value.isoformat()
    if isinstance(value, _dt.time):
        return value.isoformat()
    return str(value)


def _read_xlsx(
    p: Path,
    *,
    sheet: str | int | None = None,
    layout: "dict | None" = None,
    _ooxml_checked: bool = False,
) -> str:
    if not _ooxml_checked:
        _guard_office_encrypted(p)
    _check_size(p, "xlsx")

    from ._xlsx_xml import MAX_MERGE_CELLS, load_xlsx

    def _zip_guard(zf):
        if not _ooxml_checked:
            _check_ooxml_zip_bounds(zf, "xlsx")

    # Single-pass streaming XML load (1 ZipFile open, 0 openpyxl.load_workbook
    # calls; C21-B10 ZIP-bomb checks run on the same open ZipFile).
    # Load all sheets when uncached cross-sheet formulas may need evaluation, or
    # just the selected sheet if no formulas need cross-sheet lookup.
    wb_data = load_xlsx(
        p,
        sheet_selector=sheet if sheet is not None else None,
        convert_dates=True,
        need_merges=True,
        check_zip=_zip_guard,
    )

    targets = wb_data.sheets
    # Check whether any target sheet contains uncached formulas (no <v>).
    uncached_sheets: list[str] = []
    for sd in targets:
        if any(coord not in sd.values for coord in sd.formulas):
            uncached_sheets.append(sd.title)

    computed_vals: dict[tuple[str, int, int], Any] = {}
    if uncached_sheets:
        from .excel_recalc import (
            MAX_CELLS,
            MAX_FILE_BYTES,
            compute_missing_from_data,
        )

        # Guard recalculation size identically to excel_recalc.too_large.
        file_ok = p.stat().st_size <= MAX_FILE_BYTES
        est_cells = sum(
            max(sd.stated_rows * sd.stated_cols, sd.max_row * sd.max_col)
            for sd in targets
        )
        if file_ok and est_cells <= MAX_CELLS:
            # If the caller selected one sheet of a multi-sheet workbook and
            # that sheet's formulas may reference other sheets, load full
            # workbook data once for accurate cross-sheet evaluation.
            calc_data = wb_data
            if sheet is not None and len(wb_data.sheetnames) > 1:
                calc_data = load_xlsx(
                    p,
                    convert_dates=True,
                    need_merges=False,
                    check_zip=None,
                )
            recalc = compute_missing_from_data(calc_data, sheets=uncached_sheets)
            computed_vals = recalc.values

    places: list[tuple[int, str, int]] = []
    parts: list[str] = []
    for sd in targets:
        title = sd.title
        parts.append(f"## {title}")
        if sd.max_row <= 0 or sd.max_col <= 0:
            continue

        # Resolve effective cell value (cached -> computed -> None) plus merged
        # cell propagation (H3) bounded by MAX_MERGE_CELLS per merge.
        merged_fill: dict[tuple[int, int], str] = {}
        if sd.merges:
            for r1, c1, r2, c2 in sd.merges:
                if (r2 - r1 + 1) * (c2 - c1 + 1) > MAX_MERGE_CELLS:
                    continue
                anchor_key = (r1, c1)
                anchor_val = sd.values.get(anchor_key)
                if anchor_val is None and (title, r1, c1) in computed_vals:
                    anchor_val = computed_vals[(title, r1, c1)]
                if anchor_val is None:
                    anchor_f = sd.formulas.get(anchor_key)
                    if anchor_f is not None:
                        anchor_text = anchor_f
                    else:
                        continue
                else:
                    anchor_text = _fmt_cell(anchor_val, sd.number_formats.get(anchor_key))
                if not anchor_text:
                    continue
                for mr in range(r1, min(r2, sd.max_row) + 1):
                    for mc in range(c1, min(c2, sd.max_col) + 1):
                        if (mr, mc) != anchor_key:
                            merged_fill[(mr, mc)] = anchor_text

        values_map = sd.values
        formulas_map = sd.formulas
        fmts_map = sd.number_formats
        max_col = sd.max_col

        def _render_cell(r_idx: int, c_idx: int) -> str:
            key = (r_idx, c_idx)
            v = values_map.get(key)
            if v is not None:
                tv = type(v)
                if tv is str:
                    return v
                if tv is int or tv is float or tv is bool:
                    return str(v)
                return _fmt_cell(v, fmts_map.get(key))
            if (title, r_idx, c_idx) in computed_vals:
                cv = computed_vals[(title, r_idx, c_idx)]
                tcv = type(cv)
                if tcv is str:
                    return cv
                if tcv is int or tcv is float or tcv is bool:
                    return str(cv)
                return _fmt_cell(cv, fmts_map.get(key))
            if key in formulas_map:
                # Uncomputable / unsupported / error formula: fall back to raw formula text.
                return formulas_map[key]
            if key in merged_fill:
                return merged_fill[key]
            return ""

        # Dense row/col padding only for normal-sized sheets (<= 400k grid
        # cells); sparse / huge-coordinate sheets (e.g. A1 + XFD1048576) walk
        # strictly populated rows/cols so a tiny 1 KB sparse XLSX can never DoS.
        if sd.max_row * max_col <= 400_000:
            for r in range(1, sd.max_row + 1):
                rendered = [_render_cell(r, c) for c in range(1, max_col + 1)]
                if layout is not None:
                    places.append((len(parts), title, r))
                parts.append("\t".join(rendered))
        else:
            by_row: dict[int, set[int]] = {}
            for r, c in values_map:
                by_row.setdefault(r, set()).add(c)
            for r, c in formulas_map:
                by_row.setdefault(r, set()).add(c)
            for r, c in merged_fill:
                by_row.setdefault(r, set()).add(c)
            for (st, r, c) in computed_vals:
                if st == title:
                    by_row.setdefault(r, set()).add(c)
            for r in sorted(by_row):
                cols = sorted(by_row[r])
                if cols[-1] <= 256:
                    rendered = [_render_cell(r, c) for c in range(1, cols[-1] + 1)]
                else:
                    rendered = [_render_cell(r, c) for c in cols]
                if layout is not None:
                    places.append((len(parts), title, r))
                parts.append("\t".join(rendered))

    if layout is not None:
        layout["kind"] = "sheet"
        starts = _layout_starts(parts)
        layout["rows"] = [
            [starts[i], starts[i] + len(parts[i]), title, row]
            for i, title, row in places if i < len(starts)
        ]
    return "\n".join(parts)


def _select_sheets(wb, sheet: str | int | None):
    """Resolve ``sheet`` (name or 0-based index) to a list of worksheets."""
    if sheet is None:
        return list(wb.worksheets)
    names = wb.sheetnames
    if isinstance(sheet, int) or (isinstance(sheet, str) and sheet.strip().lstrip("-").isdigit()):
        idx = int(sheet)
        if 0 <= idx < len(names):
            return [wb[names[idx]]]
    if isinstance(sheet, str) and sheet in names:
        return [wb[sheet]]
    raise ValueError(
        f"sheet {sheet!r} not found — available sheets: {', '.join(names)}"
    )


def _collect_pptx_shapes(shapes, out: list[str]) -> None:
    """Append text from shapes, recursing groups and emitting table cells."""
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            _collect_pptx_shapes(shape.shapes, out)  # recurse group members
            continue
        if getattr(shape, "has_table", False) and shape.has_table:
            for row in shape.table.rows:
                out.append("\t".join(cell.text for cell in row.cells))
            continue
        if shape.has_text_frame and shape.text:
            out.append(shape.text)


def _read_pptx(
    p: Path,
    *,
    page_range: str | None = None,
    _ooxml_checked: bool = False,
) -> str:
    if not _ooxml_checked:
        _guard_office_encrypted(p)
    _check_size(p, "pptx")
    if not _ooxml_checked:
        _check_ooxml_unpacked_size(p, "pptx")
    import pptx

    prs = pptx.Presentation(str(p))
    slides = list(prs.slides)
    idxs = _page_indices(page_range, len(slides))
    parts: list[str] = []
    for i in idxs:
        slide = slides[i]
        texts: list[str] = []
        _collect_pptx_shapes(slide.shapes, texts)
        # Speaker notes carry the real narrative of many decks — include them.
        if slide.has_notes_slide:
            note = slide.notes_slide.notes_text_frame.text
            if note and note.strip():
                texts.append(note)
        parts.append("\n".join(texts))
    return _nonempty_or_sentinel("\n".join(parts), kind="pptx")


def _read_csv(p: Path, *, layout: "dict | None" = None) -> str:
    _check_size(p, "csv")
    # Encoding-detected: Excel/Windows CSVs are frequently UTF-8-BOM or cp1252,
    # which the old hard-coded utf-8 read corrupted into replacement chars.
    text = _decode_bytes(p.read_bytes())
    rows: list[str] = ["\t".join(row) for row in csv.reader(io.StringIO(text))]
    if layout is not None:
        # v1.549.0 (30-a): where each RECORD starts, by its row number. A
        # quoted cell may hold a line break, so a record is not a line; the
        # row is what the preview shows.
        layout["kind"] = "csv"
        starts = _layout_starts(rows)
        layout["rows"] = [[at, at + len(rows[i]), i + 1] for i, at in enumerate(starts)]
    return "\n".join(rows)


def _read_rtf(p: Path) -> str:
    _check_size(p, "rtf")
    raw = _decode_bytes(p.read_bytes())
    try:
        from striprtf.striprtf import rtf_to_text  # optional, best fidelity

        return rtf_to_text(raw)
    except Exception:
        # Fallback: strip control words / groups so the user sees the prose
        # instead of raw ``\rtf1\ansi...`` noise.
        return _strip_rtf_controls(raw)


def _strip_rtf_controls(rtf: str) -> str:
    """Minimal RTF-to-text: drop hex escapes, control words and group braces."""
    text = re.sub(r"\\'[0-9a-fA-F]{2}", "", rtf)  # \'hh escaped bytes
    text = re.sub(r"\\par[d]?", "\n", text)  # paragraph breaks -> newlines
    text = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", text)  # remaining control words
    text = text.replace("{", "").replace("}", "")  # group delimiters
    # Collapse the runs of blank lines the stripping leaves behind.
    return re.sub(r"\n[ \t]*\n+", "\n\n", text).strip()


def _describe_image(p: Path) -> str:
    try:
        from PIL import Image
    except ImportError:  # Pillow not installed (e.g. trimmed from a frozen build)
        return f"[image {p.suffix.lstrip('.').upper() or 'IMAGE'}: Pillow not available for metadata]"

    with Image.open(p) as img:
        fmt = img.format or (p.suffix.lstrip(".").upper() or "IMAGE")
        width, height = img.size
        mode = img.mode
    return f"[image {fmt} {width}x{height}, mode {mode}]"
