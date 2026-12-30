"""OCR for SCANNED documents — image-only PDFs and raster images (v1.174.0).

A scanned PDF — a death certificate, a signed engagement letter, a W-2 photo —
extracts to EMPTY text: ``extract_text`` reads the PDF's text layer and an
image-only page has none. A ``.png``/``.jpg`` is worse than empty: it extracts
to ``"[image PNG 800x600, mode RGB]"``, a size note a fact-extraction model
will happily treat as the document's contents. This module recovers the real
text by pulling each page's embedded scan image (``pypdf`` ``page.images`` — no
PDF rasterizer needed; a scanned page is one big embedded image), or the image
file itself, and transcribing it with the current vision-capable model through
the router.

WHY THIS MODULE GREW (v1.174.0): on a real job — "rename all files in this
folder to something more appropriate" over 26 tax documents — ELEVEN of the 22
PDFs were image-only scans. ``extract_pdf`` returned silence, so the agent
retried each one with ``read_document``, burned its whole step budget
compensating for a missing capability, and renamed nothing. OCR now reaches
every document path through :func:`ocr_if_unreadable`, and every transcription
is CACHED by content hash (:func:`ocr_document`) so no scan is ever paid for
twice — one page took >180s live, and that folder holds eleven of them.

Honest by construction:

* the result NAMES the method ("recovered via OCR") and the page cap;
* the offline mock must never fabricate a legal document's contents — a
  route that resolves to the mock is treated as "no transcription" with a
  clear note, never as text;
* with no vision-capable provider the caller gets an explanation instead of
  empty silence;
* a FAILED transcription is never cached — only real recovered text is, so a
  transient provider outage can never freeze into a permanent empty answer.

Bounded by construction: one vision call PER PAGE, capped by
``config.ocr_max_pages`` (default 10, hard ceiling 50), skippable entirely with
``config.ocr_enabled = false``, and every blocking step (hashing, PDF parsing,
JPEG re-encoding, cache IO) runs through ``asyncio.to_thread`` — the v1.153.1
hard rule.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .readers import _IMAGE_SUFFIXES as IMAGE_SUFFIXES

#: Pages transcribed at most per document via paid vision calls.
MAX_OCR_PAGES = 10
#: Hard ceiling on the configurable cap: a 400-page scan must not become 400
#: vision calls because a config file said so.
MAX_OCR_PAGES_CEILING = 50
#: Free on-PC Windows OCR cap (~0.05 s/page, $0 spend): lets multi-page scanned
#: tax returns and closing packets read beyond the 10-page vision cap while
#: vision fallback calls remain strictly bounded by ``config.ocr_max_pages``.
LOCAL_OCR_MAX_PAGES = MAX_OCR_PAGES_CEILING
#: A PDF whose ENTIRE text layer is under this many characters is effectively
#: image-only (real text PDFs clear this on the first line of page one).
_SCANNED_TEXT_THRESHOLD = 80
#: Mirror view_image's provider payload cap (base64 inflates ~33%).
_MAX_IMAGE_BYTES = 8 * 1024 * 1024

#: The phrase every successful transcription note carries. It is a CONTRACT,
#: not decoration: :func:`needs_ocr` looks for it to tell "this text came out of
#: a scan we already transcribed" from "this scan still needs transcribing", so
#: a cached transcript can never trigger a second (paid) OCR pass.
_OCR_QUERY_SECRET_RE = re.compile(
    r"([?&](?:key|api[_-]?key|token|access_token|secret|auth)=)[^&\s'\"]+",
    re.IGNORECASE,
)


def _scrub_ocr_error(exc: BaseException, *, limit: int = 300) -> str:
    """Mask credential/token shapes and URL query secrets in OCR failure notes
    surfaced to chat/LLM/document routes (C22-B10)."""
    raw = f"{type(exc).__name__}: {exc}"
    try:
        from ..detections.redact import mask as _redact_mask

        cleaned = str(_redact_mask(raw))
    except Exception:  # noqa: BLE001
        cleaned = type(exc).__name__
    cleaned = _OCR_QUERY_SECRET_RE.sub(r"\1***", cleaned)
    return cleaned[:limit]


OCR_MARK = "text recovered via OCR"

_OCR_SYSTEM = "You transcribe scanned documents verbatim."
_OCR_PROMPT = (
    "This is a scanned document page. Transcribe ALL text on it verbatim as "
    "plain text, reading order top to bottom. Preserve line breaks so the "
    "layout stays readable. Output ONLY the transcription — no commentary, "
    "no summaries."
)

_MOCK_NOTE = (
    "scanned document — only the demo model is connected, and "
    "fabricated OCR is worse than none; connect a vision-capable model and retry"
)
_DISABLED_NOTE = (
    "scanned document — reading scanned pages is turned off, so "
    "this file's text was NOT recovered; nothing here was read"
)


# --------------------------------------------------------------- settings ---


def ocr_settings(config: Any) -> "tuple[bool, int]":
    """``(enabled, max_pages)`` from a live Config — tolerant of ``None``.

    Tools receive ``ctx.config`` which is ``None`` in plenty of unit tests and
    in the bare ``document_tools()`` factory, so every lookup falls back to the
    module defaults rather than raising. The page cap is clamped to
    ``1..MAX_OCR_PAGES_CEILING``: this number is a SPEND (one vision call per
    page), so neither 0 nor 400 may come out of a config file.
    """
    enabled = getattr(config, "ocr_enabled", True)
    enabled = True if enabled is None else bool(enabled)
    try:
        pages = int(getattr(config, "ocr_max_pages", MAX_OCR_PAGES) or MAX_OCR_PAGES)
    except (TypeError, ValueError):
        pages = MAX_OCR_PAGES
    return enabled, max(1, min(pages, MAX_OCR_PAGES_CEILING))


def ocr_home(config: Any) -> "Path | None":
    """The state home the OCR cache lives under, or ``None`` when unknown."""
    home = getattr(config, "home", None)
    return Path(home) if home else None


# ------------------------------------------------------------- detection ---


def is_image(path: Path) -> bool:
    """True for a raster image file — it has no text layer, ever."""
    return Path(path).suffix.lower() in IMAGE_SUFFIXES


def _text_body(extracted_text: str) -> str:
    """The document's OWN text, with the reader's METADATA removed.

    ``extract_text`` can prepend a ``[NOTE: ...]`` line (a file whose extension
    lies about its contents) and returns a sentinel sentence for a PDF with no
    text layer. Both are the reader talking ABOUT the file, not text FROM it —
    counting them toward the "does this have a text layer?" threshold made a
    mislabeled scan look readable, which is precisely backwards.
    """
    from .readers import SCANNED_PDF_SENTINEL

    body = "\n".join(
        line
        for line in (extracted_text or "").splitlines()
        if not line.startswith("[NOTE:")
    )
    return body.replace(SCANNED_PDF_SENTINEL, "").strip()


def is_pdf_file(path: Path) -> bool:
    """PDF by suffix — or by CONTENT for a file whose extension lies.

    The acceptance folder holds a 71 KB PDF named ``...2025.xlsx``. Keying OCR
    on the suffix alone would leave exactly that file — a mislabeled scan — the
    one document in the folder nobody could read.
    """
    from .readers import _OOXML_SUFFIXES, _PDF_MAGIC, _head_bytes

    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        return True
    if suffix in _OOXML_SUFFIXES:
        return _head_bytes(path, 5) == _PDF_MAGIC
    return False


def looks_scanned_pdf(path: Path, extracted_text: str) -> bool:
    """True when *path* is a PDF whose text layer is effectively empty AND
    whose first page carries an embedded image (the scan). Both signals are
    required: a short-but-real digital PDF ("Invoice #1") has little text but
    no page image, and must never be mislabeled as scanned."""
    path = Path(path)
    if not is_pdf_file(path):
        return False
    if len(_text_body(extracted_text)) >= _SCANNED_TEXT_THRESHOLD:
        return False
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        first = reader.pages[0] if reader.pages else None
        return bool(first is not None and list(first.images))
    except Exception:  # noqa: BLE001 — unreadable structure = not OCR-able anyway
        return False


def ocr_page_plan(path: Path, extracted_text: str) -> "tuple[int, ...] | None":
    """The 0-indexed PDF pages worth transcribing, or ``None`` when unknown.

    THE MIXED-DOCUMENT FIX (v1.176.0). :func:`looks_scanned_pdf` asks one
    question of the whole file and so cannot see a native-text return with a
    SCANNED page stapled into the middle of it: the document's text clears
    :data:`_SCANNED_TEXT_THRESHOLD` on page one and page one carries no image,
    so both signals say "not a scan" while page 12 stays invisible. Measured on
    a 3-page fixture (2 native + 1 scan): 3,178 characters extracted,
    ``needs_ocr`` False, the scanned page silently absent from every answer.

    :mod:`.pdf_classify` answers per PAGE instead. ``None`` means it had
    nothing to say and the caller keeps the old behaviour; ``()`` means it
    positively cleared the file.

    Already-transcribed text short-circuits here exactly as in
    :func:`needs_ocr` — a cached transcript must never buy a second round of
    vision calls for the same bytes.
    """
    if OCR_MARK in (extracted_text or ""):
        return ()
    path = Path(path)
    if not is_pdf_file(path):
        return None
    from .pdf_classify import scan_pages  # lazy: keeps the import graph flat

    return scan_pages(path)


def needs_ocr(path: Path, extracted_text: str) -> bool:
    """THE classifier every document path shares: would OCR add anything here?

    True for a raster image (never has a text layer) and for a PDF that
    :func:`looks_scanned_pdf` recognises. Text already carrying :data:`OCR_MARK`
    is a transcript we produced earlier — transcribing it again would spend a
    second round of vision calls for the same bytes, so it is False. Blocking
    (it parses the PDF), so callers run it off the event loop.

    Since v1.176.0 the per-page classifier can ADD a reason to say yes: a MIXED
    document (native text plus stapled-in scans) that the whole-document
    heuristic clears. The two are deliberately combined with OR and never with
    AND — a classifier that is wrong, absent, or newly-broken may cause us to
    read MORE of a client's document than before, never less. That asymmetry is
    the whole safety argument for taking the dependency at all.
    """
    if OCR_MARK in (extracted_text or ""):
        return False
    path = Path(path)
    if is_image(path):
        return True
    if looks_scanned_pdf(path, extracted_text):
        return True
    return bool(ocr_page_plan(path, extracted_text))


# ------------------------------------------------- cache (FROZEN CONTRACT 5) ---
#
# Keyed by (sha256 of the file BYTES, page cap) and persisted under
# <home>/ocr/, so the same scan is never transcribed twice — across sessions,
# across re-runs, across tools. Content-addressed rather than path-addressed on
# purpose: the acceptance job RENAMES the files it reads, and a path key would
# miss every one of them on the second pass.

#: Cache record schema version — a bump invalidates old records by construction.
#:
#: 2 (v1.176.0): per-PAGE routing changed WHICH pages a transcript covers for
#: the same (digest, cap). A v1 record for a MIXED document transcribed the
#: first N pages — mostly native-text pages, missing the stapled-in scan — and
#: serving it after the upgrade would freeze that exact blindness into the
#: cache permanently, which is the one failure this module's contract 5 says it
#: must never cause. The bump costs a one-time re-transcription of scans seen
#: before the upgrade; a wrong answer served forever costs more.
_CACHE_VERSION = 2

#: Cache roots seen this process, most recent first. :func:`lookup_cached_text`
#: is SYNCHRONOUS (it serves ``extract_text``, which has no config in scope) and
#: needs somewhere to look. This list can only be non-empty once a real OCR call
#: has STORED or SERVED a transcription with a known home — which is also the
#: only way a cache entry can exist — so it is a memo of work already done,
#: never ambient configuration. A MISS deliberately does not arm it: arming on
#: an attempt made every later synchronous ``extract_text`` of an image or scan
#: pay a full-file sha256 plus a directory glob to discover the same nothing.
_CACHE_ROOTS: list[Path] = []
_MAX_CACHE_ROOTS = 4
#: This list is written from ``asyncio.to_thread`` workers AND from FastAPI's
#: sync-endpoint threadpool (``extract_text`` serves ``/documents/preview``,
#: project knowledge ingest, filesearch), so it is genuinely concurrent. The old
#: check-then-``remove`` let two threads both see a root and the loser raise
#: ``ValueError: list.remove(x): x not in list`` — which escaped ``store_cached``
#: and surfaced as "OCR fallback failed" on a transcription that had SUCCEEDED.
_CACHE_LOCK = threading.Lock()

#: Appended to a note when the transcription came out of the contract-5 cache —
#: i.e. when ZERO vision calls were made. Both lanes that can serve a cache hit
#: (:func:`ocr_document` and the readers' synchronous ``_cached_ocr_text``) use
#: THIS constant, so a cached read can never claim to be a fresh transcription
#: in one lane and disclose itself in the other. ``attachment_rag`` parses for
#: this exact phrase to charge a hit nothing.
CACHED_NOTE_SUFFIX = " [cached — already transcribed earlier]"
#: What a file reader that is armed ONLY because it stayed for the chat says
#: for a scan nobody has read yet (the intelligence plan, release 7).
STAYED_NO_OCR = (
    "scanned pages were NOT read in this reply: only the text the file already has is returned "
    "(to have the scan read, the user can name this file, or ask to read it, in a message)"
)


def cache_dir(home: "str | Path") -> Path:
    return Path(home) / "ocr"


def remember_cache_root(root: Path) -> None:
    """Record a cache root for the synchronous lookup (most recent first).

    REBUILT under a lock rather than mutated in place: a check-then-``remove``
    across two threads is a race whose loser raises, and nothing here is worth
    failing a successful transcription over.
    """
    global _CACHE_ROOTS

    root = Path(root)
    with _CACHE_LOCK:
        _CACHE_ROOTS = [root, *(r for r in _CACHE_ROOTS if r != root)][
            :_MAX_CACHE_ROOTS
        ]


def cache_roots() -> "list[Path]":
    """A stable snapshot of the remembered roots (never the live list)."""
    with _CACHE_LOCK:
        return list(_CACHE_ROOTS)


def seed_cache_root(home: "str | Path | None") -> bool:
    """Register ``<home>/ocr`` in :data:`_CACHE_ROOTS` ONLY when at least one
    ``*.json`` transcription already exists on disk (survives daemon reboot
    without paying sha256 hashing on installs that have never cached OCR).
    BLOCKING; never raises."""
    if not home:
        return False
    root = cache_dir(home)
    try:
        if not root.is_dir():
            return False
        with os.scandir(root) as it:
            for entry in it:
                if entry.name.endswith(".json") and entry.is_file(follow_symlinks=False):
                    remember_cache_root(root)
                    return True
    except OSError:
        return False
    return False


def file_digest(path: "str | Path") -> str:
    """Chunked sha256 of the file's bytes — the cache key's first half."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _method_of(note: str) -> str:
    """Which engine produced a transcript, from its note (C-05): ``"local"``
    when any page was read on this PC, else ``""`` (vision only)."""
    from .local_ocr import LOCAL_NOTE

    return "local" if LOCAL_NOTE in (note or "") else ""


def _record_name(digest: str, max_pages: int, method: str = "") -> str:
    """The cache file for these bytes, this page cap and this METHOD.

    A vision-only transcript keeps the pre-C-05 name, so every record already
    on a user's disk stays valid. A transcript with locally-read pages gets its
    own file: the two engines read the same bytes to different text, and
    serving a local transcript under the vision key would freeze the cheaper
    answer in place on the day a vision model is finally connected.
    """
    suffix = ".local" if method == "local" else ""
    return f"{digest}.p{int(max_pages)}{suffix}.json"


def _read_record(record_path: Path) -> "dict[str, Any] | None":
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(record, dict)
        or record.get("version") != _CACHE_VERSION
        or not isinstance(record.get("text"), str)
        or not record["text"].strip()
    ):
        return None
    return record


def load_cached(home: "str | Path", digest: str, max_pages: int) -> "dict[str, Any] | None":
    """A prior transcription of these exact bytes at this exact page cap.

    A missing/corrupt/foreign-version record simply means "not cached" — the
    cache may never be the reason a document fails to read. A VISION record
    wins over a local one for the same bytes: it is the more expensive read and
    the one the user paid for.
    """
    root = cache_dir(home)
    for method in ("", "local"):
        record = _read_record(root / _record_name(digest, max_pages, method))
        if record is not None:
            # Only a HIT arms the synchronous lookup: this root demonstrably
            # holds transcriptions, so the hashing the sync path pays can pay off.
            remember_cache_root(root)
            return record
    return None


def store_cached(
    home: "str | Path", digest: str, max_pages: int, text: str, note: str
) -> None:
    """Persist ONE successful transcription (sibling temp + ``os.replace``, the
    writers' atomic convention). Callers only reach here with real text — a
    failure is never cached, or a provider outage would freeze into a permanent
    "this scan is empty".

    A DOUBTFUL local read (C-05) is not cached either, for the same reason one
    layer along: it is the best this PC could do with no vision model to check
    it, and freezing it in would rob the next run of the better answer a
    connected vision model would give.
    """
    from .local_ocr import LOW_CONFIDENCE

    if not (text or "").strip() or LOW_CONFIDENCE in (note or ""):
        return
    root = cache_dir(home)
    root.mkdir(parents=True, exist_ok=True)
    remember_cache_root(root)
    method = _method_of(note)
    record_path = root / _record_name(digest, max_pages, method)
    tmp = record_path.with_name(f".{record_path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
    record = {
        "version": _CACHE_VERSION,
        "sha256": digest,
        "max_pages": int(max_pages),
        "text": text,
        "note": note,
        # "" = vision only; "local" = at least one page read on this PC.
        "method": method,
        "at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, record_path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def lookup_cached_text(path: "str | Path") -> "tuple[str, str] | None":
    """``(text, note)`` from ANY earlier OCR of this exact file, or ``None``.

    Synchronous and config-free so ``extract_text`` — and therefore every caller
    that never learned about OCR, including ``read_file``'s office redirect —
    can serve a scan that some other path already transcribed. The widest page
    cap wins (it is the most complete transcript of the same bytes).
    """
    roots = cache_roots()
    if not roots:
        return None  # nothing has ever been transcribed: skip the hashing
    try:
        digest = file_digest(path)
    except OSError:
        return None
    # Ranked by (page cap, then vision over local): the widest cap is the most
    # complete transcript of the same bytes, and at the same cap a vision
    # transcript is the more expensive read — the one the user paid for (C-05).
    best: "tuple[tuple[int, int], dict[str, Any]] | None" = None
    for root in roots:
        try:
            candidates = list(root.glob(f"{digest}.p*.json"))
        except OSError:  # pragma: no cover — an unreadable cache dir is a miss
            continue
        for candidate in candidates:
            record = _read_record(candidate)
            if record is None:
                continue
            pages = int(record.get("max_pages") or 0)
            rank = (pages, 0 if str(record.get("method") or "") == "local" else 1)
            if best is None or rank > best[0]:
                best = (rank, record)
    if best is None:
        return None
    return best[1]["text"], str(best[1].get("note") or "")


def saved_readings(home: "str | Path", digest: str) -> "list[dict[str, Any]]":
    """Every kept transcription of these exact bytes under ``<home>/ocr`` (any
    page cap, either method), ranked as :func:`lookup_cached_text` ranks them:
    the widest cap first, and at one cap a vision reading before a local one.
    A missing or broken record is a miss, never an error. BLOCKING.

    Idea 31-a: the sorting plan takes a page this PC cannot read from here
    before it offers to send it, so a page a model already read (an earlier
    turn, or this turn's attachment step) is never sent, or paid for, twice."""
    if not digest or not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
        return []
    try:
        candidates = list(cache_dir(home).glob(f"{digest}.p*.json"))
    except OSError:
        return []
    ranked: "list[tuple[tuple[int, int], dict[str, Any]]]" = []
    for candidate in candidates:
        record = _read_record(candidate)
        if record is None or str(record.get("sha256") or digest) != digest:
            continue
        rank = (int(record.get("max_pages") or 0), 0 if str(record.get("method") or "") == "local" else 1)
        ranked.append((rank, record))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [record for _rank, record in ranked]


# ------------------------------------------------------------ image harvest ---


def _encode_jpeg(data: bytes) -> "bytes | None":
    """Re-encode arbitrary image bytes as upright JPEG under the vision payload
    cap, honoring EXIF Orientation and halving the resolution until it fits
    (C16-B7). ``None`` = undecodable."""
    from PIL import Image, ImageOps

    try:
        with Image.open(io.BytesIO(data)) as im:
            im = ImageOps.exif_transpose(im)
            rgb = im.convert("RGB")
            while True:
                buf = io.BytesIO()
                rgb.save(buf, format="JPEG", quality=85)
                blob = buf.getvalue()
                if len(blob) <= _MAX_IMAGE_BYTES or min(rgb.size) < 512:
                    return blob
                rgb = rgb.resize((rgb.width // 2, rgb.height // 2))
    except Exception:  # noqa: BLE001 — an undecodable image is skipped
        return None


def _page_rotation(page: Any) -> int:
    """Normalized PDF ``/Rotate`` clockwise degrees in ``{0, 90, 180, 270}``."""
    try:
        rot = getattr(page, "rotation", None)
        if rot is None and hasattr(page, "get"):
            rot = page.get("/Rotate", 0)
        deg = int(rot or 0) % 360
        return deg if deg in (0, 90, 180, 270) else 0
    except Exception:  # noqa: BLE001
        return 0


def _rotate_image_bytes(data: bytes, degrees_cw: int) -> bytes:
    """Rotate image bytes clockwise by ``degrees_cw`` (90/180/270) as PNG.

    Returns *data* unchanged when ``degrees_cw`` is 0 or decoding fails.
    """
    deg = int(degrees_cw or 0) % 360
    if deg not in (90, 180, 270):
        return data
    from PIL import Image

    transpose_map = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    try:
        with Image.open(io.BytesIO(data)) as im:
            rotated = im.convert("RGB").transpose(transpose_map[deg])
            buf = io.BytesIO()
            rotated.save(buf, format="PNG")
            return buf.getvalue()
    except Exception:  # noqa: BLE001
        return data


#: Max rendered pixel side for pdfium OCR rasterization (crisp ~200 DPI letter).
_OCR_RENDER_MAX_PX = 2400
_OCR_RENDER_TARGET_PX = 2000.0


def _render_pdf_page_png(path: Path, page_index: int) -> "bytes | None":
    """Render one 0-indexed PDF page via ``pypdfium2`` under the shared pdfium
    lock. Honors PDF ``/Rotate``, content-stream CTM rotations, Form XObjects,
    and composites multi-strip scans into one upright PNG. Returns ``None``
    when pdfium is unavailable or the file cannot be rendered."""
    try:
        import pypdfium2 as pdfium
        from .page_image import _PDFIUM_LOCK
    except Exception:  # noqa: BLE001
        return None
    try:
        with _PDFIUM_LOCK:
            doc = pdfium.PdfDocument(str(path))
            try:
                if page_index < 0 or page_index >= len(doc):
                    return None
                pg = doc[page_index]
                try:
                    w_pt, h_pt = pg.get_size()
                    long_pt = max(1.0, float(max(w_pt, h_pt)))
                    scale = min(
                        _OCR_RENDER_MAX_PX / long_pt,
                        max(1.5, _OCR_RENDER_TARGET_PX / long_pt),
                    )
                    scale = max(0.5, min(scale, 3.0))
                    img = pg.render(scale=scale).to_pil().convert("RGB")
                finally:
                    pg.close()
            finally:
                doc.close()
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return None


def _harvest_pdf_scan_images(
    path: Path,
    *,
    max_pages: int = MAX_OCR_PAGES,
    pages: "tuple[int, ...] | None" = None,
    encode_jpeg: bool = True,
) -> "tuple[list[bytes], int, list[int]]":
    """Internal PDF image harvester. When ``encode_jpeg=False`` returns raw
    embedded image bytes (or lossless rendered PNG bytes for rotated /
    multi-strip pages) so local WinRT OCR avoids lossy JPEG->PNG double
    encoding while honoring PDF ``/Rotate`` and multi-strip scans."""
    from PIL import Image
    from pypdf import PdfReader

    blobs: list[bytes] = []
    numbers: list[int] = []
    reader = PdfReader(str(path))
    total = len(reader.pages)
    if pages is None:
        wanted = range(min(max_pages, total))
    else:
        wanted = sorted({p for p in pages if 0 <= p < total})[:max_pages]
    for index in wanted:
        try:
            page = reader.pages[index]
        except Exception:  # noqa: BLE001 — an unreachable page is skipped
            continue
        rotation = _page_rotation(page)
        best: bytes | None = None
        try:
            page_images = list(page.images)
        except Exception:  # noqa: BLE001 — a malformed page is skipped, not fatal
            page_images = []
        for img in page_images:
            data = getattr(img, "data", None)
            if data and (best is None or len(data) > len(best)):
                best = data
        # Rotated pages (/Rotate 90/180/270), multi-strip scans (>1 embedded
        # image per page), or classifier-flagged scan pages whose image lives
        # inside a Form XObject are rendered with pypdfium2 so the full page is
        # upright and complete; if pdfium cannot open it, fall back to the
        # largest embedded image rotated by /Rotate.
        candidate: bytes | None = None
        if rotation != 0 or len(page_images) > 1 or (not best and pages is not None):
            candidate = _render_pdf_page_png(path, index)
        if candidate is None:
            if not best:
                continue
            candidate = _rotate_image_bytes(best, rotation) if rotation != 0 else best
        if encode_jpeg:
            blob = _encode_jpeg(candidate)
            if blob is not None:
                blobs.append(blob)
                numbers.append(index + 1)
        else:
            # Verify decodable without lossy JPEG round-trip.
            try:
                with Image.open(io.BytesIO(candidate)) as im:
                    im.verify()
            except Exception:  # noqa: BLE001 — undecodable image skipped
                continue
            blobs.append(candidate)
            numbers.append(index + 1)
    return blobs, total, numbers


def pdf_page_scan_images(
    path: Path,
    *,
    max_pages: int = MAX_OCR_PAGES,
    pages: "tuple[int, ...] | None" = None,
) -> "tuple[list[bytes], int, list[int]]":
    """The LARGEST embedded image per page (a scan page is one big image),
    re-encoded as JPEG under the vision payload cap.

    Returns ``(blobs, total_pages, page_numbers)`` where ``page_numbers`` are
    the 1-INDEXED pages each blob came from — the caller labels the transcript
    with them, so a mixed document's output says "page 12" and not "page 1".

    ``pages`` (0-indexed, from :func:`ocr_page_plan`) selects WHICH pages to
    harvest; without it the first *max_pages* are taken, exactly as before
    v1.176.0. Selecting matters twice over: the whole point is to reach page 12
    of a 20-page return, and the page cap now bounds the pages that are
    actually SCANS rather than being spent on the native-text pages in front of
    them.

    An empty blob list = nothing OCR could work on (vector-only, encrypted, or
    no embedded images).
    """
    return _harvest_pdf_scan_images(
        path, max_pages=max_pages, pages=pages, encode_jpeg=True
    )


_ORIG_PDF_PAGE_SCAN_IMAGES = pdf_page_scan_images


def _raw_image_bytes(path: Path) -> "bytes | None":
    """Read raw image file bytes if Pillow can decode them, avoiding lossy JPEG
    re-encoding before local OCR."""
    from PIL import Image

    try:
        data = Path(path).read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        return data
    except Exception:  # noqa: BLE001
        return None


def _raw_image_frames_numbered(
    path: Path, *, max_pages: int = MAX_OCR_PAGES
) -> "tuple[list[bytes], list[int], int]":
    """Return ``(frame_blobs, page_numbers_1based, total_frames)`` for a raster
    image file (C16-B14).

    * Multi-frame expansion is restricted to ``TIFF`` document scans; animated
      GIF/WebP/APNG files read only frame 0 as a single image so they never
      explode into 50-page OCR jobs.
    * Damaged TIFF frames are skipped while preserving the true 1-based page
      numbers of every decoded frame.
    """
    from PIL import Image, ImageOps

    try:
        data = Path(path).read_bytes()
        with Image.open(io.BytesIO(data)) as im:
            fmt = str(getattr(im, "format", "") or "").upper()
            raw_frames = max(1, int(getattr(im, "n_frames", 1) or 1))
            if fmt != "TIFF":
                if raw_frames <= 1:
                    im.verify()
                    return [data], [1], 1
                im.seek(0)
                frame0 = ImageOps.exif_transpose(im).convert("RGB")
                buf = io.BytesIO()
                frame0.save(buf, format="PNG")
                return [buf.getvalue()], [1], 1
            if raw_frames <= 1:
                im.verify()
                return [data], [1], 1
            frames: list[bytes] = []
            numbers: list[int] = []
            limit = max(1, min(int(max_pages), MAX_OCR_PAGES_CEILING))
            for idx in range(min(raw_frames, limit)):
                try:
                    im.seek(idx)
                    frame = ImageOps.exif_transpose(im).convert("RGB")
                    buf = io.BytesIO()
                    frame.save(buf, format="PNG")
                    frames.append(buf.getvalue())
                    numbers.append(idx + 1)
                except Exception:  # noqa: BLE001 — skip a damaged frame
                    continue
            return frames, numbers, raw_frames
    except Exception:  # noqa: BLE001
        return [], [], 0


def _raw_image_frames(path: Path, *, max_pages: int = MAX_OCR_PAGES) -> "tuple[list[bytes], int]":
    """Return ``(frame_blobs, total_frames)`` for a raster image file.

    Single-frame images (PNG/JPEG/BMP/single-page TIFF) return raw file bytes
    unchanged. Animated GIF/WebP/APNG return only frame 0 as a single image.
    Multi-page TIFF scans return up to *max_pages* lossless RGB PNG frames.
    """
    frames, _numbers, total = _raw_image_frames_numbered(path, max_pages=max_pages)
    return frames, total


_ORIG_RAW_IMAGE_FRAMES = _raw_image_frames


def image_scan_blob(path: Path) -> "bytes | None":
    """The image FILE itself as a vision-ready JPEG, or ``None``."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    return _encode_jpeg(data)


_ORIG_IMAGE_SCAN_BLOB = image_scan_blob


# ------------------------------------------------------------ transcription ---


def _vision_route_kwargs(router: Any, config: Any) -> "dict[str, Any]":
    """``model_roles["vision"]`` resolved to router kwargs, or ``{}``.

    OCR used to pass ``task_class="ocr"`` and nothing else, so a user who had
    pinned a vision model saw ``view_image`` use the pin while OCR quietly did
    not — the two vision consumers disagreeing about which model does vision.
    Same defensive shape as :mod:`.batch`: resolution failures fall back to the
    router's own default route, never to an exception.
    """
    # A BUILD TURN'S HOLD (v1.372.0 review): OCR inside a Build session (a
    # picture or scanned PDF read with read_file, a scanned attachment) is
    # read by the session's model — never the vision role's or the default.
    from ..providers.hold import current_hold

    hold = current_hold()
    if hold is not None and hold.provider and hold.provider != "auto":
        return {"provider": hold.provider, "model": hold.model or None}
    if config is None:
        return {}
    try:
        from ..providers.roles import resolve_role  # lazy: no import cycle

        llm = resolve_role(
            config,
            getattr(router, "manager", None),
            "vision",
            fallback_provider=None,
            fallback_model=None,
        )
        if getattr(llm, "applied", False):
            return {"provider": llm.provider, "model": llm.model}
    except Exception:  # noqa: BLE001 — a role miss must never break OCR
        return {}
    return {}


def local_only_ocr_note(name: str) -> str:
    """The note a scan carries when a local-only chat could not read it
    (v1.332.0): reading it needs *name*, a model off this PC, so nothing was
    sent. It tells the answering model to say so, because this note is the
    only way an unread attachment reaches the user."""
    return (
        f"scanned document — NOT read: this chat is local only, and reading"
        f" this scan needs {name}, which is not on this PC, so nothing was sent."
        " Tell the user this file was not read. They can pick a local model"
        f" that can read images, or allow {name} for this one message"
    )


def picture_kept_ocr_note(name: str, chosen: str) -> str:
    """The note a scan carries when the model chosen for it (*chosen*) cannot
    see and the one that could (*name*) runs off this network (v1.502.0, the
    owner's decision D1): nothing was sent. Like :func:`local_only_ocr_note`
    it tells the answering model to say so."""
    return (
        f"scanned document — NOT read: {chosen} can't see pictures, and reading"
        f" this scan needs {name}, which runs off this network, so nothing was"
        " sent. Tell the user this file was not read. They can pick a model on"
        f" this network that can read images, or send it to {name} once"
    )


def _is_local_vision_provider(provider: str, router: Any) -> bool:
    """True when *provider* is a local/LAN server that shouldn't be fanned out
    concurrently (avoid single-GPU VRAM contention)."""
    p = str(provider or "").strip().lower()
    if p in ("ollama", "lmstudio", "vllm", "llamacpp", "local"):
        return True
    try:
        from ..providers.egress import stays_on_this_network

        mgr = getattr(router, "manager", None)
        if mgr is not None and p:
            return bool(stays_on_this_network(p, mgr))
    except Exception:  # noqa: BLE001
        pass
    return False


#: Max concurrent cloud vision OCR calls after page 1 succeeds.
_CLOUD_OCR_CONCURRENCY = 3


async def _transcribe(
    blobs: "list[bytes]",
    router: Any,
    *,
    route_kwargs: "dict[str, Any]",
    label_pages: bool,
    page_numbers: "list[int] | None" = None,
) -> "tuple[list[str], str]":
    """Transcribe each blob with one vision call. Returns ``(pages, fatal_note)``
    — a non-empty ``fatal_note`` means NOTHING may be reported as text (the mock
    guard, or a first-call failure). A failure AFTER some pages succeeded keeps
    what was transcribed; the caller's note discloses the page count.

    Page 1 runs FIRST to fail fast on auth/local_only/mock/network faults and
    identify whether the active vision provider is local or cloud. Remaining
    pages fan out with bounded concurrency (``Semaphore(3)``) for cloud
    providers while staying serial for local providers."""
    from ..providers.adapters.base import LLMMessage
    from ..providers.hold import held_model_cannot_see

    if held_model_cannot_see(getattr(router, "manager", None)):
        # v1.372.0 review: a Build session's model is never swapped for one
        # that can see; a model without vision must not "read" a scan it was
        # never shown. What this PC read itself is kept by the caller.
        return [], (
            "scanned document — the model this coding session uses cannot read "
            "pictures, so the scan was not read by a model; choose a model that "
            "can (Claude or Codex) for the session"
        )
    if not blobs:
        return [], ""

    labels = list(page_numbers or range(1, len(blobs) + 1))

    def _msg_for(blob: bytes) -> Any:
        return LLMMessage(
            role="user",
            content=_OCR_PROMPT,
            images=[
                {
                    "data_b64": base64.b64encode(blob).decode("ascii"),
                    "media_type": "image/jpeg",
                }
            ],
        )

    def _first_error_note(exc: Exception) -> str:
        from ..providers.egress import PictureKeptHere, friendly_name, refusal_of

        refused = refusal_of(exc)
        if refused is not None:
            name = friendly_name(refused.provider, getattr(router, "manager", None))
            if isinstance(refused, PictureKeptHere):
                chosen = friendly_name(refused.primary, getattr(router, "manager", None))
                return picture_kept_ocr_note(name, chosen)
            return local_only_ocr_note(name)
        return (
            "scanned document — OCR needs a vision-capable model and the "
            f"current one failed ({_scrub_ocr_error(exc)}); connect a "
            "vision model (Anthropic/Google, or a local llava/qwen-VL) and "
            "retry"
        )

    # Page 1 first: fail fast on auth / local_only / mock / unreachable.
    first_label, first_blob = labels[0], blobs[0]
    try:
        first_route = await router.complete(
            system=_OCR_SYSTEM,
            messages=[_msg_for(first_blob)],
            tools=[],
            task_class="ocr",
            **route_kwargs,
        )
    except Exception as exc:  # noqa: BLE001 — first-call fault ends OCR honestly
        return [], _first_error_note(exc)

    first_provider = str(getattr(first_route, "provider", "") or "")
    if first_provider == "mock":
        return [], _MOCK_NOTE

    pages: list[str] = []
    first_text = (first_route.response.text or "").strip()
    if first_text:
        pages.append(f"[page {first_label}]\n{first_text}" if label_pages else first_text)

    rest = list(zip(labels[1:], blobs[1:]))
    if not rest:
        return pages, ""

    if len(rest) == 1 or _is_local_vision_provider(first_provider, router):
        # Local model (or single remaining page): run serially.
        for i, blob in rest:
            try:
                route = await router.complete(
                    system=_OCR_SYSTEM,
                    messages=[_msg_for(blob)],
                    tools=[],
                    task_class="ocr",
                    **route_kwargs,
                )
            except Exception as exc:  # noqa: BLE001 — keep what already succeeded
                if pages:
                    break
                return [], _first_error_note(exc)
            if getattr(route, "provider", "") == "mock":
                return [], _MOCK_NOTE
            text = (route.response.text or "").strip()
            if text:
                pages.append(f"[page {i}]\n{text}" if label_pages else text)
        return pages, ""

    # Cloud vision: bounded concurrency across remaining pages, deterministic order.
    sem = asyncio.Semaphore(_CLOUD_OCR_CONCURRENCY)

    async def _one(label: int, blob: bytes) -> "tuple[int, str, bool, Exception | None]":
        async with sem:
            try:
                route = await router.complete(
                    system=_OCR_SYSTEM,
                    messages=[_msg_for(blob)],
                    tools=[],
                    task_class="ocr",
                    **route_kwargs,
                )
            except Exception as exc:  # noqa: BLE001
                return label, "", False, exc
            if getattr(route, "provider", "") == "mock":
                return label, "", True, None
            return label, (route.response.text or "").strip(), False, None

    results = await asyncio.gather(*(_one(lbl, b) for lbl, b in rest))
    first_exc: Exception | None = None
    for label, text, is_mock, exc in results:
        if is_mock:
            return [], _MOCK_NOTE
        if exc is not None:
            if first_exc is None:
                first_exc = exc
            continue
        if text:
            pages.append(f"[page {label}]\n{text}" if label_pages else text)
    if not pages and first_exc is not None:
        return [], _first_error_note(first_exc)
    return pages, ""


_LEADING_PAGE_RE = re.compile(r"^\[page (\d+)\][ \t]*(?:\r?\n)?")


def _assign_vision_pages(
    vision_pages: "list[str]",
    requested_numbers: "list[int]",
    by_page: "dict[int, str]",
) -> None:
    """Assign each element of *vision_pages* ONLY to its own requested page
    number, never re-parsing untrusted ``[page N]`` markers inside model output
    so a vision response cannot clobber another page (C16-B8)."""
    requested_set = set(requested_numbers)
    positional_ok = len(vision_pages) == len(requested_numbers)
    for idx, entry in enumerate(vision_pages):
        text = str(entry or "").replace("\r\n", "\n").replace("\r", "\n")
        m = _LEADING_PAGE_RE.match(text)
        if m:
            num = int(m.group(1))
            if num not in requested_set:
                continue
            body = text[m.end() :].strip()
        elif positional_ok:
            num = requested_numbers[idx]
            body = text.strip()
        else:
            continue
        if not body:
            continue
        # Neutralize any embedded standalone "[page N]" lines inside the
        # untrusted body so downstream transcript_pages()/merge_transcript()
        # cannot attribute them to a different page.
        safe_body = _PAGE_LABEL_RE.sub(r"(page \1)", body)
        by_page[num] = safe_body


def _harvest_page_cap(max_pages: int, config: Any) -> int:
    """How many pages to harvest for OCR: paid vision fallback stays bounded
    by *max_pages*, while free on-PC Windows OCR reads up to
    :data:`LOCAL_OCR_MAX_PAGES` when *max_pages* was not explicitly tightened
    below :data:`MAX_OCR_PAGES`. BLOCKING (may probe local OCR availability)."""
    from .local_ocr import available, local_enabled

    if max_pages >= MAX_OCR_PAGES and local_enabled(config) and available():
        return max(max_pages, LOCAL_OCR_MAX_PAGES)
    return max_pages


async def ocr_pdf(
    path: Path,
    router: Any,
    *,
    max_pages: int = MAX_OCR_PAGES,
    config: Any = None,
    pages_needing_ocr: "tuple[int, ...] | None" = None,
    vision: bool = True,
) -> "tuple[str, str]":
    """Transcribe up to *max_pages* scanned pages via the router's vision path.

    ``vision=False`` (v1.564.0, idea 31-a, D-31.2): read on THIS PC only.
    Windows' OCR reads every page as always (a doubtful reading is kept), and
    no page picture is sent to a model; a page this PC could not read is
    left out (``("", "")`` when it read none).

    ``pages_needing_ocr`` (0-indexed, from :func:`ocr_page_plan`) targets the
    pages that are actually scans; without it the first *max_pages* are taken,
    the pre-v1.176.0 behaviour. Resolved HERE rather than demanded of every
    caller, so ``ocr_pdf`` cannot be called in a way that silently reverts to
    reading page one of a mixed return.

    Returns ``(text, note)``. ``text == ""`` means nothing was recovered and
    the note says why — the caller shows the note either way, so the user
    always learns HOW their text was (or wasn't) produced."""
    p = Path(path)
    routed = pages_needing_ocr
    if routed is None:
        # A classification failure returns None and we harvest as before.
        routed = await asyncio.to_thread(ocr_page_plan, p, "")
    # An EMPTY plan on a file we were nonetheless asked to OCR means the
    # classifier disagrees with the caller (e.g. looks_scanned_pdf matched a
    # vector-only page). Trust the caller and fall back to the first N — the
    # asymmetry rule: never read LESS because of the classifier.
    selection = routed or None
    # Harvest raw embedded images for local OCR (avoiding lossy JPEG->PNG
    # double encoding), unless a test monkeypatched pdf_page_scan_images.
    # Free on-PC Windows OCR reads up to LOCAL_OCR_MAX_PAGES (50) pages while
    # paid vision fallback calls stay strictly bounded by `max_pages` (default 10).
    harvest_cap = await asyncio.to_thread(_harvest_page_cap, max_pages, config)
    using_raw = pdf_page_scan_images is _ORIG_PDF_PAGE_SCAN_IMAGES
    if using_raw:
        blobs, total, numbers = await asyncio.to_thread(
            _harvest_pdf_scan_images,
            p,
            max_pages=harvest_cap,
            pages=selection,
            encode_jpeg=False,
        )
    else:
        blobs, total, numbers = await asyncio.to_thread(
            pdf_page_scan_images, p, max_pages=harvest_cap, pages=selection
        )
    if not blobs:
        return "", (
            "scanned/image-only PDF with no readable embedded page images — "
            "there is no text layer, and nothing OCR could work on"
        )
    # READ EVERY PAGE ON THIS PC FIRST (C-05). A page Windows' recognizer is
    # confident about never reaches a vision model: no call, no spend, and the
    # client's scan never leaves the machine. One thread hop for all pages.
    from .local_ocr import CHECK_FIGURES, LOCAL_NOTE, LOW_CONFIDENCE, read_pages

    local = await asyncio.to_thread(read_pages, blobs, numbers, config)
    confident = {n: r for n, r in local.items() if r.confident}
    todo = [(b, n) for b, n in zip(blobs, numbers) if n not in confident]
    by_page: dict[int, str] = {n: r.text for n, r in confident.items()}
    local_used = set(confident)
    fatal = ""
    vision_capped_nums: list[int] = []
    if todo and vision:
        vision_candidates = todo[:max_pages]
        vision_capped_nums = [n for _b, n in todo[max_pages:]]
        if using_raw:
            def _encode_todo() -> "list[tuple[bytes, int]]":
                encoded: list[tuple[bytes, int]] = []
                for raw_b, num in vision_candidates:
                    jpg = _encode_jpeg(raw_b)
                    if jpg is not None:
                        encoded.append((jpg, num))
                return encoded

            vision_todo = await asyncio.to_thread(_encode_todo)
        else:
            vision_todo = vision_candidates
        if vision_todo:
            req_nums = [n for _b, n in vision_todo]
            vision_pages, fatal = await _transcribe(
                [b for b, _n in vision_todo],
                router,
                route_kwargs=_vision_route_kwargs(router, config),
                label_pages=True,
                page_numbers=req_nums,
            )
            _assign_vision_pages(vision_pages, req_nums, by_page)
    # A page the model could not answer for — it failed, it is the offline mock,
    # or it came back empty — keeps whatever this PC read, doubtful or not. The
    # asymmetry rule: never read LESS because the check was unavailable.
    for _blob, number in todo:
        if number in by_page:
            continue
        fallback = local.get(number)
        if fallback is not None:
            by_page[number] = fallback.text
            local_used.add(number)
    if not by_page:
        if not vision:
            return "", ""
        if fatal:
            return "", fatal
        return "", (
            "scanned PDF — the current model returned no transcription; it may "
            "not support vision (connect a vision-capable model and retry). "
            "All orientations were already tried locally; do not create "
            "rotated or converted scratch copies — tell the user this scan "
            "needs a vision-capable model"
        )
    ordered = [n for n in numbers if n in by_page]
    pages = [f"[page {n}]\n{by_page[n]}" for n in ordered]
    local_count = sum(1 for n in ordered if n in local_used)
    local_doubtful = any(
        n in local_used and not local[n].confident for n in ordered
    )
    local_figures = any(n in local_used and local[n].number_heavy for n in ordered)
    unchecked = [n for _b, n in todo if n not in by_page]
    # The second number is the count of pages that were CANDIDATES, not the
    # document's length: `attachment_rag.ocr_pages_spent` charges the turn
    # `min(cap, that number)`, and billing a 20-page return for 20 vision calls
    # when 2 pages were scans is the same lie in the other direction. The
    # "(N of M page(s) transcribed" prefix is a PARSED CONTRACT — keep it exact.
    candidates = len(selection) if selection else total
    capped = candidates > len(blobs)
    # MIXED = the scans are a strict subset of the document. Only then is "which
    # pages" worth saying: on a wholly-scanned file every page is a scan and the
    # clause would be noise on the most common case. This is also what keeps the
    # note byte-identical to pre-v1.176.0 for every document that is not mixed.
    mixed = selection is not None and len(selection) < total
    where = ""
    if mixed:
        shown = ", ".join(str(n) for n in numbers[:12])
        where = (
            f"; the scanned page(s) of a {total}-page document: {shown}"
            + (" …" if len(numbers) > 12 else "")
        )
    # C-05: how many pages this PC read, and whether to double-check them.
    # ``attachment_rag.ocr_pages_spent`` parses "; N read on this PC by machine
    # OCR" to charge the turn's VISION budget only for vision calls — keep the
    # wording and the constant in step.
    local_clause = ""
    if local_count:
        local_clause = f"; {local_count} {LOCAL_NOTE}"
        if local_doubtful:
            local_clause += f" — {LOW_CONFIDENCE}"
        if local_figures or local_doubtful:
            local_clause += f" — {CHECK_FIGURES}"
    skipped_vision = [n for n in vision_capped_nums if n not in by_page]
    unchecked_clause = ""
    if unchecked and fatal:
        unchecked_clause = f"; {len(unchecked)} page(s) a vision model could not check"
    elif skipped_vision:
        unchecked_clause = (
            f"; {len(skipped_vision)} page(s) left unread (vision cap is {max_pages} pages)"
        )
    note = (
        f"scanned PDF — {OCR_MARK} ({len(pages)} of {candidates} page(s) transcribed"
        + where
        + (
            f"; only the first {harvest_cap} {'scanned ' if mixed else ''}pages "
            "are attempted"
            if capped
            else ""
        )
        + local_clause
        + unchecked_clause
        + ")"
    )
    return "\n\n".join(pages), note


async def ocr_image(
    path: Path,
    router: Any,
    *,
    config: Any = None,
    vision: bool = True,
    max_pages: int = MAX_OCR_PAGES,
) -> "tuple[str, str]":
    """Transcribe a raster image file (a photographed/scanned page, including
    multi-page TIFFs).

    ``vision=False`` (C6-B13): read on THIS PC only via Windows local OCR
    (matching :func:`ocr_pdf`'s local-first path); no image bytes are sent to
    a vision model.

    Without this, EVERY document path served a ``.png`` scan as
    ``"[image PNG 800x600, mode RGB]"`` — and ``batch_documents`` fed that
    string to the extraction model as the document's content, which is worse
    than empty: it is an invitation to invent."""
    p = Path(path)
    harvest_cap = await asyncio.to_thread(_harvest_page_cap, max_pages, config)
    using_raw = image_scan_blob is _ORIG_IMAGE_SCAN_BLOB
    if using_raw:
        if _raw_image_frames is _ORIG_RAW_IMAGE_FRAMES:
            frames, frame_numbers, total_frames = await asyncio.to_thread(
                _raw_image_frames_numbered, p, max_pages=harvest_cap
            )
        else:
            res = await asyncio.to_thread(_raw_image_frames, p, max_pages=harvest_cap)
            if len(res) == 3:
                frames, frame_numbers, total_frames = res  # type: ignore[misc]
            else:
                frames, total_frames = res  # type: ignore[misc]
                frame_numbers = list(range(1, len(frames) + 1))
    else:
        one = await asyncio.to_thread(image_scan_blob, p)
        frames = [one] if one is not None else []
        frame_numbers = [1] if frames else []
        total_frames = len(frames)
    if not frames:
        return "", (
            "image file — the image could not be decoded, so there was nothing "
            "OCR could work on"
        )
    if len(frames) == 1 and total_frames <= 1:
        raw_blob = frames[0]
        # THIS PC FIRST (C-05): a photographed form is read by Windows' recognizer,
        # using raw lossless bytes when available so JPEG compression never blurs
        # fine text before local OCR.
        from .local_ocr import note_for, read_pages

        local = (await asyncio.to_thread(read_pages, [raw_blob], [1], config)).get(1)
        if local is not None and local.confident:
            return local.text, f"image file — {OCR_MARK} ({note_for(local)})"
        if not vision:
            if local is not None:
                return local.text, f"image file — {OCR_MARK} ({note_for(local)})"
            return "", ""
        vision_blob = (await asyncio.to_thread(_encode_jpeg, raw_blob)) if using_raw else raw_blob
        if vision_blob is None:
            if local is not None:
                return local.text, f"image file — {OCR_MARK} ({note_for(local)})"
            return "", (
                "image file — the image could not be decoded, so there was nothing "
                "OCR could work on"
            )
        pages, fatal = await _transcribe(
            [vision_blob],
            router,
            route_kwargs=_vision_route_kwargs(router, config),
            label_pages=False,
        )
        # No model could check this PC's doubtful read — keep it rather than hand
        # back nothing (the asymmetry rule), labelled so nobody trusts it blindly.
        if (fatal or not pages) and local is not None:
            return local.text, f"image file — {OCR_MARK} ({note_for(local)})"
        if fatal:
            return "", fatal
        if not pages:
            return "", (
                "image file — the current model returned no transcription; it may "
                "not support vision (connect a vision-capable model and retry). "
                "All orientations were already tried locally; do not create "
                "rotated or converted scratch copies — tell the user this scan "
                "needs a vision-capable model"
            )
        return pages[0], f"image file — {OCR_MARK} (vision transcription)"

    # Multi-page raster scan (e.g., multi-page TIFF from a scanner/fax):
    # mirror ocr_pdf's local-first + vision-fallback per-page path.
    from .local_ocr import CHECK_FIGURES, LOCAL_NOTE, LOW_CONFIDENCE, read_pages

    numbers = list(frame_numbers)
    local_map = await asyncio.to_thread(read_pages, frames, numbers, config)
    confident = {n: r for n, r in local_map.items() if r.confident}
    todo = [(b, n) for b, n in zip(frames, numbers) if n not in confident]
    by_page: dict[int, str] = {n: r.text for n, r in confident.items()}
    local_used = set(confident)
    fatal = ""
    vision_capped_nums: list[int] = []
    if todo and vision:
        vision_candidates = todo[:max_pages]
        vision_capped_nums = [n for _b, n in todo[max_pages:]]

        def _encode_frames() -> "list[tuple[bytes, int]]":
            encoded: list[tuple[bytes, int]] = []
            for raw_b, num in vision_candidates:
                jpg = _encode_jpeg(raw_b)
                if jpg is not None:
                    encoded.append((jpg, num))
            return encoded

        vision_todo = await asyncio.to_thread(_encode_frames)
        if vision_todo:
            req_nums = [n for _b, n in vision_todo]
            vision_pages, fatal = await _transcribe(
                [b for b, _n in vision_todo],
                router,
                route_kwargs=_vision_route_kwargs(router, config),
                label_pages=True,
                page_numbers=req_nums,
            )
            _assign_vision_pages(vision_pages, req_nums, by_page)
    for _blob, number in todo:
        if number in by_page:
            continue
        fallback = local_map.get(number)
        if fallback is not None:
            by_page[number] = fallback.text
            local_used.add(number)
    if not by_page:
        if not vision:
            return "", ""
        if fatal:
            return "", fatal
        return "", (
            "image file — the current model returned no transcription; it may "
            "not support vision (connect a vision-capable model and retry). "
            "All orientations were already tried locally; do not create "
            "rotated or converted scratch copies — tell the user this scan "
            "needs a vision-capable model"
        )
    ordered = [n for n in numbers if n in by_page]
    out_pages = [f"[page {n}]\n{by_page[n]}" for n in ordered]
    local_count = sum(1 for n in ordered if n in local_used)
    local_doubtful = any(n in local_used and not local_map[n].confident for n in ordered)
    local_figures = any(n in local_used and local_map[n].number_heavy for n in ordered)
    unchecked = [n for _b, n in todo if n not in by_page]
    skipped_vision = [n for n in vision_capped_nums if n not in by_page]
    capped = total_frames > harvest_cap
    local_clause = ""
    if local_count:
        local_clause = f"; {local_count} {LOCAL_NOTE}"
        if local_doubtful:
            local_clause += f" — {LOW_CONFIDENCE}"
        if local_figures or local_doubtful:
            local_clause += f" — {CHECK_FIGURES}"
    unchecked_clause = ""
    if unchecked and fatal:
        unchecked_clause = f"; {len(unchecked)} page(s) a vision model could not check"
    elif skipped_vision:
        unchecked_clause = (
            f"; {len(skipped_vision)} page(s) left unread (vision cap is {max_pages} pages)"
        )
    note = (
        f"image file — {OCR_MARK} ({len(out_pages)} of {total_frames} page(s) transcribed"
        + (f"; only the first {harvest_cap} pages are attempted" if capped else "")
        + local_clause
        + unchecked_clause
        + ")"
    )
    return "\n\n".join(out_pages), note


# --------------------------------------------------- merge (mixed documents) ---
#
# A MIXED document is native text with scanned page(s) stapled into it, and
# :func:`ocr_pdf` transcribes ONLY the scanned pages — so its transcript answers
# for PART of the file and must be MERGED back into the extraction, never
# substituted for it. Substitution is what v1.176.0 actually shipped
# (``return (text or extracted_text), note``) and it was strictly worse than the
# blindness it replaced: a 20-page return with one scanned K-1 came back AS that
# K-1, so ``read_document``, ``convert_document``, batch extraction and — worst
# — ``redact_scan`` never saw the SSN on page 1, with nothing saying 19 pages
# had been dropped. Same asymmetry rule as :func:`needs_ocr`: the classifier may
# make the app read MORE of a client's document, never less.

#: The label :func:`ocr_pdf` writes in front of each transcribed PDF page.
#: Parsing it back is what tells the merge WHICH pages the transcript answers
#: for — and it reads identically for a fresh transcription and for a contract-5
#: cache hit, which carries the same labels and no plan.
_PAGE_LABEL_RE = re.compile(r"^\[page (\d+)\]$", re.MULTILINE)


def transcript_pages(ocr_text: str) -> "dict[int, str]":
    """``{1-indexed page number: that page's transcript}`` from an OCR result.

    ``{}`` for an UNLABELED transcript (an image file, or any shape this does
    not recognise) — the caller then keeps the pre-merge behaviour rather than
    guessing where the text belongs.
    """
    text = ocr_text or ""
    marks = list(_PAGE_LABEL_RE.finditer(text))
    out: dict[int, str] = {}
    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[mark.end() : end].strip()
        number = int(mark.group(1))
        out[number] = f"{out[number]}\n{body}".strip() if number in out else body
    return out


def merge_transcript(
    path: Path,
    extracted_text: str,
    ocr_text: str,
    *,
    mark_native_pages: bool = False,
) -> "tuple[str, int]":
    """``(merged_text, native_pages_kept)`` — the transcript put back IN PLACE.

    Every page contributes its own text: the OCR transcript for a page that was
    transcribed, the native text layer for every page that was not.

    When ``mark_native_pages=True`` (used by ``attachment_rag``), kept native
    pages retain ``[page N]`` markers so downstream chunk refs stay real page
    numbers.

    Returns ``("", 0)`` whenever there is nothing to merge — an unlabeled
    transcript, an unreadable PDF, a label naming a page the file does not have,
    or a document with no native text to keep — so the caller falls back to
    returning the transcript unchanged. A merge fault must never cost the caller
    the text OCR just recovered.

    Blocking (pypdf parses the file), so callers run it off the event loop.
    """
    transcribed = transcript_pages(ocr_text)
    if not transcribed:
        return "", 0
    natives: list[str] = []
    try:
        from pypdf import PdfReader

        for page in PdfReader(str(path)).pages:
            try:
                natives.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001 — a malformed page contributes nothing
                natives.append("")
    except Exception:  # noqa: BLE001 — an unreadable PDF simply cannot be merged
        return "", 0
    total = len(natives)
    if not total or any(n < 1 or n > total for n in transcribed):
        return "", 0
    parts: list[str] = []
    # The reader's own "[NOTE: ...]" line (a file whose extension lies) is about
    # the FILE, not about a page, and rides along at the top as it did before.
    lead = "\n".join(
        line
        for line in (extracted_text or "").splitlines()
        if line.startswith("[NOTE:")
    )
    if lead:
        parts.append(lead)
    kept = 0
    for number in range(1, total + 1):
        native = (natives[number - 1] or "").strip()
        chunk = transcribed.get(number)
        if chunk is not None:
            parts.append(f"[page {number}]\n{chunk}")
            # A transcribed page that ALSO carries a real text layer keeps it.
            # Duplication is cheap; losing a page of a client's document because
            # a classifier called it a picture is the thing this module may
            # never do.
            if len(native) >= _SCANNED_TEXT_THRESHOLD:
                parts.append(native)
            continue
        if native:
            parts.append(f"[page {number}]\n{native}" if mark_native_pages else native)
            kept += 1
    if not kept:
        return "", 0
    return "\n\n".join(parts), kept


def merged_note(note: str, kept: int) -> str:
    """*note* with an honest account of the merge appended.

    The existing wording is preserved byte for byte and only ADDED to:
    ``ocr_pdf``'s ``"(N of M page(s) transcribed"`` prefix is a contract
    ``attachment_rag`` parses for the vision spend, and ``ocr_document``'s
    cache suffix has to stay recognisable in the same string.
    """
    return (
        f"{note} — merged into the document's own text: the {kept} page(s) that "
        "were not scanned kept their native text"
    )


# ------------------------------------------------------------- entry points ---


async def ocr_document(
    path: "str | Path",
    router: Any,
    *,
    config: Any = None,
    max_pages: "int | None" = None,
    home: "str | Path | None" = None,
    vision: bool = True,
    cached_only: bool = False,
    pages_needing_ocr: "tuple[int, ...] | None" = None,
) -> "tuple[str, str]":
    """Transcribe a scanned PDF or image, THROUGH THE CACHE (contract 5).

    The cache is keyed by (sha256 of the file bytes, page cap) under
    ``<home>/ocr/`` — so re-running the same job, or reading the same scan from
    a second tool, costs nothing. Only successful transcriptions are stored.
    With no home in scope (a bare factory, a unit test) the cache is simply
    skipped and the transcription runs as normal.

    ``vision=False`` (v1.564.0): read on this PC only (:func:`ocr_pdf`); a
    cached reading is still served (it sends nothing), and what this PC read
    is not stored, so a later turn that may use a vision model still does.
    """
    p = Path(path)
    enabled, cap = ocr_settings(config)
    if max_pages is not None:
        try:
            cap = max(1, min(int(max_pages), MAX_OCR_PAGES_CEILING))
        except (TypeError, ValueError):
            pass
    if not enabled:
        return "", _DISABLED_NOTE
    root_home = Path(home) if home is not None else ocr_home(config)
    digest: "str | None" = None
    if root_home is not None:
        def _digest_and_check() -> "tuple[str | None, dict[str, Any] | None]":
            seed_cache_root(root_home)
            try:
                d = file_digest(p)
            except OSError:
                return None, None
            return d, load_cached(root_home, d, cap)

        digest, cached = await asyncio.to_thread(_digest_and_check)
        if cached is not None:
            note = str(cached.get("note") or f"scanned document — {OCR_MARK}")
            return cached["text"], f"{note}{CACHED_NOTE_SUFFIX}"
    if cached_only:
        # The intelligence plan, release 7: the caller may start NO new
        # reading (no child process, no model call). A reading already made
        # of this exact file was served just above (and by ``extract_text``
        # before this was reached); otherwise the caller is told, in one
        # sentence, that the scanned pages were not read.
        return "", STAYED_NO_OCR
    if is_image(p):
        text, note = await ocr_image(
            p,
            router,
            config=config,
            max_pages=cap,
            **({} if vision else {"vision": False}),
        )
    elif is_pdf_file(p):  # by content, so a mislabeled scan is reachable
        text, note = await ocr_pdf(
            p,
            router,
            max_pages=cap,
            config=config,
            pages_needing_ocr=pages_needing_ocr,
            vision=vision,
        )
    else:
        return "", (
            f"OCR applies to PDFs and images only — {p.suffix or p.name!r} is "
            "neither, so nothing was transcribed"
        )
    if text and vision and digest is not None and root_home is not None:
        try:
            await asyncio.to_thread(store_cached, root_home, digest, cap, text, note)
        except Exception:  # noqa: BLE001 — see below
            # ANY failure to cache is swallowed, not just OSError. A successful
            # transcription must never be turned into "OCR fallback failed
            # (ValueError: ...)" by the bookkeeping that was supposed to make
            # the NEXT read free — the text in hand is the answer either way.
            pass
    return text, note


_ORIG_NEEDS_OCR = needs_ocr


def _classify_pdf_for_ocr(
    p: Path, extracted_text: str
) -> "tuple[bool, tuple[int, ...] | None]":
    """Run ``needs_ocr`` and capture ``ocr_page_plan`` in one pass so ``ocr_pdf``
    does not invoke ``pdf_classify.scan_pages`` a second time. Preserves any
    monkeypatch of ``needs_ocr``."""
    if needs_ocr is not _ORIG_NEEDS_OCR:
        return bool(needs_ocr(p, extracted_text)), None
    if OCR_MARK in (extracted_text or ""):
        return False, ()
    if is_image(p):
        return True, None
    plan = ocr_page_plan(p, extracted_text)
    if plan:
        return True, plan
    if looks_scanned_pdf(p, extracted_text):
        return True, plan
    return False, plan


async def ocr_if_unreadable(
    path: "str | Path",
    extracted_text: str,
    router_resolver: Any,
    *,
    config: Any = None,
    cached_only: bool = False,
) -> "tuple[str, str]":
    """THE shared reach point: ``(text, note)`` for any document path.

    Returns ``extracted_text`` unchanged with an EMPTY note when the file has a
    real text layer or no router is wired — so every caller can route through
    this unconditionally and behave exactly as before when there is nothing to
    recover. Never raises: an OCR fault becomes a note, because failing to
    transcribe a scan must not turn a successful read into a failed one.

    A MIXED document's transcript is MERGED into the extraction rather than
    replacing it (see :func:`merge_transcript`): the transcript answers only for
    the pages that were scans, and handing it back alone deleted every
    native-text page from ``read_document``, ``convert_document``, batch
    extraction and ``redact_scan``.
    """
    if router_resolver is None:
        return extracted_text, ""
    p = Path(path)
    try:
        # Classify once off the event loop and forward the page plan so
        # ocr_pdf does not re-run pdf_classify.scan_pages.
        wanted, plan = await asyncio.to_thread(_classify_pdf_for_ocr, p, extracted_text)
    except Exception:  # noqa: BLE001 — a detection fault is simply "no OCR"
        return extracted_text, ""
    if not wanted:
        return extracted_text, ""
    try:
        router = router_resolver() if callable(router_resolver) else router_resolver
        text, note = await ocr_document(
            p,
            router,
            config=config,
            cached_only=cached_only,
            pages_needing_ocr=plan,
        )
    except Exception as exc:  # noqa: BLE001 — OCR failure ≠ read failure
        return extracted_text, (
            f"scanned document — OCR fallback failed ({_scrub_ocr_error(exc)})"
        )
    if not text:
        return extracted_text, note
    if not _text_body(extracted_text):
        # Wholly-scanned or an image: there is no native text to keep and the
        # transcript IS the document. Byte-identical to the pre-merge behaviour,
        # which is the common case and the one every existing test pins.
        return text, note
    try:
        merged, kept = await asyncio.to_thread(
            merge_transcript, p, extracted_text, text
        )
    except Exception:  # noqa: BLE001 — a merge fault must not cost the transcript
        return text, note
    if not kept:
        return text, note
    return merged, merged_note(note, kept)
