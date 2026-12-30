r"""PII detection + format-preserving redaction (the ``redact_pii`` tool).

Detection is DETERMINISTIC — regex patterns for structured identifiers (SSN,
ITIN, EIN, email, phone, credit card with a Luhn check, context-gated bank
numbers and dates of birth, street addresses, IPs) plus caller-supplied
``extra_terms`` for the unstructured PII only a reader can spot (person names,
employers). No LLM in the loop here: what gets redacted is exactly what the
rules + terms say, auditable from the tool call itself.

Detection runs PER LINE (v1.154.0). The separators in these patterns include
``\s``, which matches a newline, so a value ending one line and a number
starting the next were welded into a match: on a real tax return six of seven
"phone" hits were that, and ownership percentages were being blacked out. A PII
value never spans a line break, so scoping detection costs nothing.

Redaction PRESERVES the document: docx/xlsx/pptx are rewritten in place
(styles, tables, headers/footers intact — only matched characters change;
Word and PowerPoint over the XML of EVERY part, then read back, see
:func:`_redact_office`),
plain-text formats are string-rewritten, and PDFs are edited IN PLACE by
``pdf_redact`` (pikepdf rewrites the content stream so the glyphs are really
deleted, pdfplumber supplies the geometry for true black boxes, and the written
file is re-read to PROVE the values are gone). A PDF whose fonts cannot be
matched, or whose output cannot be verified, falls back to the old rebuild from
extracted text — layout approximate, PII genuinely gone — and the note says
which path produced the file. The source is NEVER touched; output always lands
in a new file.

A source with NO TEXT LAYER — a scanned/photographed PDF, or an image — is
REFUSED by BOTH entry points (v1.174.0, :data:`NO_TEXT_LAYER_ERROR`): the one
that rewrites a document (:func:`redact_file`) and the one that CERTIFIES it
(:func:`scan_document`). Detection here runs over extracted text, so such a
file used to produce zero findings, an identical "redacted" copy, and the
sentence "no PII found": a certification of cleanliness for a document the tool
never read a word of. Guarding only the rewrite is not enough — nobody redacts
a file they have just been told is clean. OCR can recover the text for REVIEW
(``redact_scan`` passes it in via ``text=``), but recovered text cannot be
rewritten out of an image, so redaction refuses rather than shipping a copy
that looks safe.

Styles: ``black`` = same-length █ blocks (layout preserved), ``label`` =
``[SSN]``-style category tags, ``remove`` = deleted outright.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Iterable

# --------------------------------------------------------------- detection ---

#: Category -> compiled pattern. Group 1, when present, is the PII portion
#: (context words stay); otherwise the whole match is the PII.
_PATTERNS: dict[str, re.Pattern[str]] = {
    # 123-45-6789 (also space-separated). Area 9xx is an ITIN, matched below.
    # Use ASCII alphanumeric boundaries (not \b) so underscore-delimited IDs
    # such as Layer_123-45-6789, Pfx_123-45-6789_, and field_123-45-6789 match (C13-B2/B3).
    "ssn": re.compile(r"(?<![A-Za-z0-9])(?!000|666|9\d\d)\d{3}[- ](?!00)\d{2}[- ](?!0000)\d{4}(?![A-Za-z0-9])"),
    "itin": re.compile(r"(?<![A-Za-z0-9])9\d{2}[- ]\d{2}[- ]\d{4}(?![A-Za-z0-9])"),
    # Labeled contiguous 9-digit SSN/ITIN ("SSN: 123456789").
    "ssn_labeled": re.compile(
        r"(?<![A-Za-z0-9])(?:ssn|itin|social security(?:\s+(?:number|no\.?))?)\s*[:#]?\s*"
        r"(\d{3}[- ]?\d{2}[- ]?\d{4})(?![A-Za-z0-9])",
        re.IGNORECASE,
    ),
    "ein": re.compile(r"(?<![A-Za-z0-9])\d{2}-\d{7}(?![A-Za-z0-9])"),
    "email": re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"),
    "phone": re.compile(r"(?:\+?1[-.\s]?)?\(?\d{3}\)?[-.\s]\d{3}[-.\s]?\d{4}\b"),
    # 13-19 digits (spaces/dashes allowed) — confirmed by Luhn below.
    "credit_card": re.compile(r"\b(?:\d[ -]?){12,18}\d\b"),
    "bank_account": re.compile(
        r"\b(?:account|acct|routing|aba)\s*(?:number|no\.?|#)?\s*[:#]?\s*(\d{6,17})\b",
        re.IGNORECASE,
    ),
    "dob": re.compile(
        r"\b(?:dob|date of birth|born(?:\s+on)?|birth\s*date)\s*[:#]?\s*"
        r"((?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4})|(?:[A-Z][a-z]+\.?\s+\d{1,2},?\s+\d{4}))",
        re.IGNORECASE,
    ),
    "address": re.compile(
        r"\b\d{1,6}\s+(?:[A-Z][\w'.-]*\s){0,4}?"
        r"(?:Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Lane|Ln|Drive|Dr|"
        r"Court|Ct|Circle|Cir|Way|Place|Pl|Terrace|Ter|Highway|Hwy|Parkway|"
        r"Pkwy|Trail|Trl|Loop)\.?\b"
        r"(?:\s*,?\s*(?:#|Apt\.?|Suite|Ste\.?|Unit)\s*\w+)?",
        # CASE-INSENSITIVE (v1.154.0). Without this the street suffixes only
        # matched mixed case, and TAX DOCUMENTS ARE UPPERCASE: "5059 ALAMANDA
        # DR" on a real K-1 was not detected, so a client's home address stayed
        # in a file the user believed was redacted. The trade is a few more
        # candidates ("12 St" in prose), and it is the right way round — this
        # tool is confirm-first, so a false positive costs one glance while a
        # miss leaks a home address.
        re.IGNORECASE,
    ),
    "ip": re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
}

#: Short display tags for the ``label`` style.
_LABELS: dict[str, str] = {
    "ssn": "SSN",
    "itin": "ITIN",
    "ssn_labeled": "SSN",
    "ein": "EIN",
    "email": "EMAIL",
    "phone": "PHONE",
    "credit_card": "CARD",
    "bank_account": "ACCOUNT",
    "dob": "DOB",
    "address": "ADDRESS",
    "ip": "IP",
    "custom": "REDACTED",
}

#: Display labels for the REVIEW list, which has different needs from the
#: in-document replacement text. "custom" renders as "[REDACTED]" inside a
#: document — correct there — but as a badge next to a value the user typed
#: themselves it reads as a status ("this was redacted"), not as what it is:
#: the one candidate that came from THEM rather than from a pattern.
_SCAN_LABELS: dict[str, str] = {**_LABELS, "custom": "TERM"}

ALL_CATEGORIES: frozenset[str] = frozenset(_LABELS)

#: Redaction styles the tool accepts.
STYLES = ("black", "label", "remove")


def _luhn_ok(digits: str) -> bool:
    ds = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(ds) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(ds)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _categorize_term(term: str) -> str:
    """The category a CONFIRMED literal term belongs to (first pattern that
    matches the whole term wins), so 'label'-style redaction still tags it
    ``[SSN]`` rather than a generic ``[REDACTED]``."""
    for cat, rx in _PATTERNS.items():
        m = rx.fullmatch(term) or rx.match(term)
        if m is not None and m.group(0) == term:
            if cat == "credit_card" and not _luhn_ok(term):
                continue
            return cat
    return "custom"


def _iter_lines(text: str):
    """Yield ``(offset, line)`` for each line, offsets into the ORIGINAL text.

    Used to scope pattern detection to a single line — see the note in
    :func:`find_pii_spans`. Keeps the caller's span coordinates absolute, so
    nothing downstream has to know detection was chunked.
    """
    offset = 0
    for line in text.splitlines(keepends=True):
        yield offset, line
        offset += len(line)


def find_pii_spans(
    text: str,
    *,
    extra_terms: list[str] | None = None,
    categories: set[str] | frozenset[str] | None = None,
    only_terms: list[str] | None = None,
) -> list[tuple[int, int, str]]:
    """Return non-overlapping ``(start, end, category)`` spans, sorted by start.
    ``extra_terms`` are matched literally (case-insensitive) as ``custom``.
    ``only_terms`` switches to CONFIRMED mode: pattern detection is skipped
    entirely and exactly those literal values are redacted (case-insensitive),
    each categorized for labeling — the human-in-the-loop contract where what
    gets removed is precisely what was confirmed, nothing else.
    Earlier-starting/longer spans win overlaps."""
    raw: list[tuple[int, int, str]] = []
    if only_terms is not None:
        for term in only_terms:
            t = (term or "").strip()
            if len(t) < 2:
                continue  # a 1-char term would shred the document
            cat = _categorize_term(t)
            for m in re.finditer(re.escape(t), text, re.IGNORECASE):
                raw.append((m.start(), m.end(), cat))
    else:
        wanted = set(categories) if categories else set(_PATTERNS) | {"custom"}
        # PER LINE, never across a line break (v1.154.0). The separators in
        # these patterns include ``\s``, which matches a NEWLINE, so a value
        # ending one line and a number starting the next were being welded into
        # a match. On the tax return that prompted this, SIX of seven "phone"
        # hits were that: '1096\n100.0000' and '416\n100.0000' are ownership
        # percentages, and the redactor was blacking out real financial figures
        # while the user had no way to see why. A PII value never spans a line
        # break in a real document, so scoping detection to one line costs
        # nothing and removes the whole class of false positive.
        for line_start, line in _iter_lines(text):
            for cat, rx in _PATTERNS.items():
                if cat not in wanted:
                    continue
                for m in rx.finditer(line):
                    start, end = (m.span(1) if m.groups() and m.group(1) else m.span())
                    value = line[start:end]
                    if cat == "credit_card" and not _luhn_ok(value):
                        continue
                    if cat == "ip" and any(
                        int(p) > 255 for p in re.findall(r"\d+", value)
                    ):
                        continue
                    raw.append((line_start + start, line_start + end, cat))
        if "custom" in wanted:
            for term in extra_terms or []:
                t = (term or "").strip()
                if len(t) < 2:
                    continue  # a 1-char term would shred the document
                for m in re.finditer(re.escape(t), text, re.IGNORECASE):
                    raw.append((m.start(), m.end(), "custom"))
    # Resolve overlaps: sort by (start, -length); keep spans that don't overlap
    # an already-kept one.
    raw.sort(key=lambda s: (s[0], -(s[1] - s[0])))
    kept: list[tuple[int, int, str]] = []
    last_end = -1
    for start, end, cat in raw:
        if start >= last_end:
            kept.append((start, end, cat))
            last_end = end
    return kept


def _replacement(value: str, category: str, style: str) -> str:
    if style == "remove":
        return ""
    if style == "label":
        return f"[{_LABELS.get(category, 'REDACTED')}]"
    return "█" * len(value)  # "black" — same length keeps layout intact


#: A resolved span ready to apply: (start, end, category, replacement).
_Span = tuple[int, int, str, str]


def _make_spans_fn(
    style: str,
    extra_terms: list[str] | None,
    categories: set[str] | frozenset[str] | None,
    only_terms: list[str] | None = None,
) -> Callable[[str], list[_Span]]:
    def spans_for(text: str) -> list[_Span]:
        found = find_pii_spans(
            text, extra_terms=extra_terms, categories=categories,
            only_terms=only_terms,
        )
        return [(s, e, cat, _replacement(text[s:e], cat, style)) for s, e, cat in found]

    return spans_for


def _apply_spans(text: str, spans: list[_Span]) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}
    out: list[str] = []
    cursor = 0
    for start, end, cat, repl in spans:
        out.append(text[cursor:start])
        out.append(repl)
        counts[cat] = counts.get(cat, 0) + 1
        cursor = end
    out.append(text[cursor:])
    return "".join(out), counts


def mask_text(
    text: str,
    *,
    style: str = "black",
    extra_terms: list[str] | None = None,
    categories: set[str] | frozenset[str] | None = None,
    only_terms: list[str] | None = None,
) -> tuple[str, dict[str, int]]:
    """Redact *text*; returns ``(redacted, counts_by_category)``."""
    spans = _make_spans_fn(style, extra_terms, categories, only_terms)(text)
    return _apply_spans(text, spans)


# ----------------------------------------------------------------- scanning ---

#: Context chars shown either side of a finding in scan results.
_SCAN_CONTEXT = 40
#: Findings cap — a pathological document must not flood the review.
_MAX_FINDINGS = 120


def scan_text(
    text: str,
    *,
    extra_terms: list[str] | None = None,
    categories: set[str] | frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    """STEP 1 of confirmed redaction: every distinct PII candidate in *text*,
    grouped by (category, value) with an occurrence count and one context
    snippet — the reviewable list a human confirms before anything is
    removed. Ordered by first appearance; capped with an honest flag."""
    spans = find_pii_spans(text, extra_terms=extra_terms, categories=categories)
    findings: dict[tuple[str, str], dict[str, Any]] = {}
    for start, end, cat in spans:
        value = text[start:end]
        key = (cat, value.lower())
        if key in findings:
            findings[key]["count"] += 1
            continue
        ctx_start = max(0, start - _SCAN_CONTEXT)
        ctx_end = min(len(text), end + _SCAN_CONTEXT)
        context = " ".join(text[ctx_start:ctx_end].split())
        findings[key] = {
            "category": cat,
            "label": _SCAN_LABELS.get(cat, "REDACTED"),
            "value": value,
            "count": 1,
            "context": context,
        }
        if len(findings) >= _MAX_FINDINGS:
            break
    out = list(findings.values())
    for i, f in enumerate(out, start=1):
        f["id"] = i
    return out


def scan_document(
    path: Path,
    *,
    extra_terms: list[str] | None = None,
    categories: set[str] | frozenset[str] | None = None,
    text: str | None = None,
) -> list[dict[str, Any]]:
    """Scan a document file for PII candidates (see :func:`scan_text`).

    ``text`` (v1.174.0) supplies text the caller ALREADY has — specifically an
    OCR transcription of a scanned document, which has no text layer for
    ``extract_text`` to find. Omitted, this reads the file itself — and then
    REFUSES a file whose words are pixels (:data:`NO_TEXT_LAYER_ERROR`).

    That refusal is the whole point of the function's safety story, and it was
    missing from the leg that matters most. ``POST /documents/redact/scan``
    calls this with no ``text``: on a scanned tax return the patterns ran over
    the "no extractable text" sentinel, found nothing, and the Documents page
    rendered a green shield reading "No personal data found." for a document
    the app had never read a word of. The APPLY leg refusing is not enough —
    a user told the file is clean never reaches apply. A file some earlier OCR
    already transcribed is NOT refused: ``extract_text`` serves that
    transcription (it carries the OCR marker), so the candidates below are the
    ones really in the document.
    """
    from .readers import extract_text

    if text is None:
        text = extract_text(path)
        _refuse_if_no_text_layer(Path(path), text)
    suffix = Path(path).suffix.lower()
    if suffix == ".pdf":
        # Filled FORM FIELDS and notes live outside the page text (v1.499.3):
        # a typed SSN in a W-9 field was never scanned, so the list said
        # nothing about it. Read on every scan, supplied text or not.
        text = _with_pdf_form_text(Path(path), text)
        # C7-B6 + C8-B12: also include /Info metadata, XMP /Metadata, /Outlines
        # bookmarks, and /Annots /A /URI links so scan_document surfaces PII
        # hidden outside page content.
        meta_text = _pdf_metadata_and_uri_text(Path(path))
        if meta_text:
            text = f"{text}\n{meta_text}" if text else meta_text
    elif suffix in (".docx", ".xlsx", ".pptx") and Path(path).is_file():
        # C8-B3: also scan Office non-body parts (core/app/custom properties,
        # comments, headers/footers, data validations, defined names, charts,
        # drawings, tracked deletions, textboxes, and hyperlink targets) so
        # confirm-first redaction matches _redact_office / _redact_xlsx scope.
        aux_text = _office_aux_scan_text(Path(path), text)
        if aux_text:
            text = f"{text}\n{aux_text}" if text else aux_text
    return scan_text(text, extra_terms=extra_terms, categories=categories)


#: Said when a PDF's filled fields or notes cannot be read: the page text may
#: have been scanned, but a field is where a typed SSN lives, so an empty list
#: here would be a false "clean".
FORM_UNREADABLE_ERROR = (
    "the filled form fields and notes in this PDF could not be read, so it was "
    "NOT fully checked for personal data — an empty list would not mean clean. "
    "Print it to a new PDF (which flattens the form) and try again, or review "
    "the form by eye"
)


_PDF_ACTION_MAX_DEPTH = 12


def _pdf_metadata_and_uri_text(path: Path) -> str:
    """Extract text from PDF ``/Info`` metadata, XMP ``/Metadata`` streams
    (Root, pages, XObjects, and any other object — C8-B4), ``/Outlines``
    bookmarks (C8-B12), and ``/Annots`` ``/URI`` / ``/A`` ``/URI`` links
    (C7-B6).

    Deduplicates non-empty lines while preserving order. Never weakens
    :func:`_refuse_if_no_text_layer` (callers evaluate the text layer on page
    body text first).
    """
    import html as _html

    try:
        from pikepdf import Array, Dictionary, Pdf, Stream, String
    except ImportError:
        return ""
    from .pdf_redact import (
        _FILESPEC_TEXT_KEYS,
        _STRUCT_TEXT_KEYS,
        _catalog_structure_texts,
        _embedded_stream_texts,
        _iter_embedded_file_streams,
        _iter_embedded_name_tree_entries,
        _iter_filespecs,
        _iter_outline_items,
        _iter_struct_elems,
        _marked_content_and_properties_texts,
    )

    lines: list[str] = []

    def _collect_action_uris(node: Any, depth: int = 0) -> None:
        if depth > _PDF_ACTION_MAX_DEPTH or not isinstance(node, Dictionary):
            return
        uri = node.get("/URI")
        if isinstance(uri, String):
            lines.append(str(uri))
        nxt = node.get("/Next")
        if isinstance(nxt, Dictionary):
            _collect_action_uris(nxt, depth + 1)
        elif isinstance(nxt, Array):
            for item in nxt:
                _collect_action_uris(item, depth + 1)

    def _collect_xmp_stream(meta: Any) -> None:
        if not isinstance(meta, Stream):
            return
        try:
            raw_bytes = meta.read_bytes()
            extracted_xmp: list[str] = []
            try:
                from lxml import etree

                parser = etree.XMLParser(
                    resolve_entities=False,
                    no_network=True,
                    recover=True,
                )
                root = etree.fromstring(raw_bytes, parser=parser)
                if root is not None:
                    for el in root.iter():
                        if el.text and el.text.strip():
                            extracted_xmp.append(_html.unescape(el.text.strip()))
                        if el.tail and el.tail.strip():
                            extracted_xmp.append(_html.unescape(el.tail.strip()))
                        for ak, av in el.attrib.items():
                            if isinstance(ak, str) and ak.startswith("xmlns"):
                                continue
                            if av and av.strip():
                                extracted_xmp.append(_html.unescape(av.strip()))
            except Exception:  # noqa: BLE001 — fallback to regex below
                extracted_xmp = []
            if extracted_xmp:
                lines.extend(extracted_xmp)
            else:
                raw_xml = raw_bytes.decode("utf-8", errors="replace")
                for piece in re.split(r"<[^>]*>", raw_xml):
                    cleaned = _html.unescape(piece).strip()
                    if cleaned:
                        lines.append(cleaned)
                for m_attr in re.finditer(r'="([^"]+)"', raw_xml):
                    cleaned = _html.unescape(m_attr.group(1)).strip()
                    if cleaned:
                        lines.append(cleaned)
        except Exception:  # noqa: BLE001
            pass

    try:
        with Pdf.open(str(path)) as pdf:
            info = pdf.trailer.get("/Info")
            if info is not None:
                for key in list(info.keys()):
                    val = info.get(key)
                    if isinstance(val, String):
                        lines.append(str(val))
            seen_meta: set[tuple[int, int]] = set()
            for obj in [pdf.Root, *list(pdf.pages), *list(pdf.objects)]:
                if not isinstance(obj, (Dictionary, Stream)):
                    continue
                try:
                    meta = obj.get("/Metadata")
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(meta, Stream):
                    og = getattr(meta, "objgen", (0, 0))
                    if og != (0, 0):
                        if og in seen_meta:
                            continue
                        seen_meta.add(og)
                    _collect_xmp_stream(meta)
            # C8-B12 + C14-B2: /Outlines bookmarks (/Title, /URI, /Dest, and /A /URI).
            from .pdf_redact import _dest_texts

            for item in _iter_outline_items(pdf):
                title = item.get("/Title")
                if isinstance(title, String):
                    lines.append(str(title))
                uri = item.get("/URI")
                if isinstance(uri, String):
                    lines.append(str(uri))
                lines.extend(_dest_texts(item.get("/Dest")))
                _collect_action_uris(item.get("/A"))
            # C9-B4: Tagged-PDF /StructTreeRoot accessibility text (/Alt, /ActualText, /E, /T).
            for elem in _iter_struct_elems(pdf):
                for skey in _STRUCT_TEXT_KEYS:
                    sval = elem.get(skey)
                    if isinstance(sval, String):
                        lines.append(str(sval))
            # C9-B2: /Names/EmbeddedFiles keys, /Filespec metadata, and text-decodable
            # /EmbeddedFile streams (including /FileAttachment /FS /EF).
            for _arr, _idx, key_obj, _val in _iter_embedded_name_tree_entries(pdf):
                if isinstance(key_obj, String):
                    lines.append(str(key_obj))
            for fs in _iter_filespecs(pdf):
                for fkey in _FILESPEC_TEXT_KEYS:
                    fval = fs.get(fkey)
                    if isinstance(fval, String):
                        lines.append(str(fval))
            for stream in _iter_embedded_file_streams(pdf):
                lines.extend(_embedded_stream_texts(stream, for_scan=True))
            for page in pdf.pages:
                for annot in page.get("/Annots") or []:
                    if not isinstance(annot, Dictionary):
                        continue
                    uri = annot.get("/URI")
                    if isinstance(uri, String):
                        lines.append(str(uri))
                    lines.extend(_dest_texts(annot.get("/Dest")))
                    _collect_action_uris(annot.get("/A"))
            # C13-B3 + C14-B2: non-JS /OpenAction & /AA actions, /Root /Dests,
            # /Names/Dests & /Names/JavaScript keys, /OCProperties /OCGs /Name,
            # /PageLabels /Nums /P, and /Threads /I info dicts.
            lines.extend(_catalog_structure_texts(pdf))
            # C15-B1: inline BDC/DP marked-content property dicts and
            # /Resources /Properties dicts on pages and Form XObjects.
            lines.extend(_marked_content_and_properties_texts(pdf))
    except Exception:  # noqa: BLE001 — unread PDF handled by _with_pdf_form_text
        return ""

    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        for piece in str(line).splitlines():
            piece = piece.strip()
            if piece and piece not in seen:
                seen.add(piece)
                out.append(piece)
    return "\n".join(out)


_OFFICE_SKIP_SCAN_PARTS = frozenset({
    "[content_types].xml",
    "word/styles.xml",
    "word/fonttable.xml",
    "word/numbering.xml",
    "word/websettings.xml",
    "xl/styles.xml",
    "xl/calcchain.xml",
})
_XLSX_HF_CODE_RE = re.compile(r'&"[^"]*"|&[0-9]+|&[LCRBIEUKSlcrbieuks]')
#: Bounded recursion and decompressed byte budget for embedded Office ZIPs & OLE2 (C13-B1, C14-B1).
_MAX_EMBEDDED_ZIP_DEPTH = 3
_MAX_EMBEDDED_ZIP_TOTAL_BYTES = 16 * 1024 * 1024
_MAX_EMBEDDED_ZIP_ENTRIES = 128
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLE2_MAXREGSECT = 0xFFFFFFFA
_OLE2_ENDOFCHAIN = 0xFFFFFFFE
_OLE2_FREESECT = 0xFFFFFFFF
_MAX_OLE2_FAT_SECTORS = 4096
_MAX_OLE2_SECTORS = 32_768
_MAX_OLE2_DIR_BYTES = 1024 * 1024
_MAX_OLE2_ENTRIES = 256


def _read_cstr(buf: bytes, pos: int) -> tuple[str, int] | None:
    """Read a NUL-terminated ANSI/UTF-8 string from *buf* starting at *pos*."""
    end = buf.find(b"\x00", pos)
    if end < 0:
        return None
    return buf[pos:end].decode("utf-8", errors="replace"), end + 1


def _looks_like_utf16le_text(buf: bytes) -> bool:
    """Heuristic for BOM-less UTF-16-LE ASCII text payloads inside OLE streams."""
    if len(buf) < 4 or len(buf) % 2 != 0 or len(buf) > 2_000_000:
        return False
    sample = buf[: min(len(buf), 512)]
    pairs = len(sample) // 2
    zero_hi = sum(1 for i in range(1, len(sample), 2) if sample[i] == 0)
    printable_lo = sum(
        1
        for i in range(0, len(sample), 2)
        if sample[i] in (9, 10, 13) or 32 <= sample[i] <= 126
    )
    return zero_hi >= int(pairs * 0.85) and printable_lo >= int(pairs * 0.8)


def _scan_magic_offsets(buf: bytes, *, start: int = 0, limit: int = 4) -> list[bytes]:
    """Bounded scan of *buf* starting at *start* for embedded PDF/ZIP/OLE2
    signatures (C14-B1)."""
    hits: list[bytes] = []
    seen_pos: set[int] = set()
    for magic in (b"%PDF-", b"PK\x03\x04", _OLE2_MAGIC):
        pos = start
        while len(hits) < limit:
            idx = buf.find(magic, pos)
            if idx < 0:
                break
            if idx not in seen_pos:
                seen_pos.add(idx)
                hits.append(buf[idx:])
            pos = idx + len(magic)
    return hits


def _unpack_ole_container_stream(
    stream_name: str,
    raw: bytes,
    _state: dict[str, bool] | None = None,
) -> tuple[list[str], list[tuple[bytes, bool]]]:
    """Unpack ``\\x01Ole10Native``, ``Package``, ``CONTENTS``, or arbitrary
    OLE2 streams into ``(header_strings, [(payload_bytes, speculative), ...])``
    (C14-B1). Also inspects trailing bytes past ``data_len`` and scans any
    non-standard stream for embedded ``%PDF-``/``PK\\x03\\x04``/OLE2 headers."""
    import struct

    meta: list[str] = []
    payloads: list[tuple[bytes, bool]] = []
    low = stream_name.strip().lstrip("\x01\x02\x03\x05").lower()
    tail: bytes = b""

    if low == "ole10native" and len(raw) >= 4:
        parsed_native = False
        try:
            total_size = struct.unpack_from("<I", raw, 0)[0]
            if total_size > len(raw) - 4 and _state is not None:
                _state["truncated"] = True
            # Standard Ole10Native record: [u32 total][u16 flags1][label\0][fname\0][u16 flags2][u8 unk][u32 cmd_len][cmd][u32 data_len][data]
            if len(raw) >= 10:
                flags1 = struct.unpack_from("<H", raw, 4)[0]
                if flags1 == 2:
                    r1 = _read_cstr(raw, 6)
                    if r1 is not None:
                        label, pos = r1
                        r2 = _read_cstr(raw, pos)
                        if r2 is not None:
                            fname, pos = r2
                            if pos + 7 <= len(raw):
                                pos += 3  # flags2 (2) + unknown (1)
                                cmd_len = struct.unpack_from("<I", raw, pos)[0]
                                pos += 4
                                if cmd_len <= len(raw) - pos and pos + cmd_len + 4 <= len(raw):
                                    cmd = raw[pos : pos + cmd_len].rstrip(b"\x00").decode(
                                        "utf-8", errors="replace"
                                    )
                                    pos += cmd_len
                                    data_len = struct.unpack_from("<I", raw, pos)[0]
                                    pos += 4
                                    for s in (label, fname, cmd):
                                        if s.strip():
                                            meta.append(s.strip())
                                    if data_len > len(raw) - pos:
                                        if _state is not None:
                                            _state["truncated"] = True
                                        if pos < len(raw):
                                            payloads.append((raw[pos:], False))
                                    else:
                                        if data_len > 0:
                                            payloads.append((raw[pos : pos + data_len], False))
                                        if pos + data_len < len(raw):
                                            tail = raw[pos + data_len :]
                                    parsed_native = True
            # Simplified Ole10Native: [u32 payload_len][payload]
            if not parsed_native and 0 < total_size <= len(raw) - 4:
                inner = raw[4 : 4 + total_size]
                if (
                    inner.lstrip()[:5] == b"%PDF-"
                    or inner[:2] == b"PK"
                    or inner[:8] == _OLE2_MAGIC
                    or b"\x00" not in inner
                    or inner[:2] in (b"\xff\xfe", b"\xfe\xff")
                ):
                    payloads.append((inner, False))
                    if 4 + total_size < len(raw):
                        tail = raw[4 + total_size :]
                    parsed_native = True
        except Exception:  # noqa: BLE001
            pass

    elif low == "package" and len(raw) >= 8:
        try:
            sig = struct.unpack_from("<H", raw, 0)[0]
            if sig == 2:
                r1 = _read_cstr(raw, 2)
                if r1 is not None:
                    label, pos = r1
                    r2 = _read_cstr(raw, pos)
                    if r2 is not None:
                        icon_path, pos = r2
                        for s in (label, icon_path):
                            if s.strip():
                                meta.append(s.strip())
                        # icon_index (4) + type (2)
                        if pos + 10 <= len(raw):
                            pos += 4
                            pkg_type = struct.unpack_from("<H", raw, pos)[0]
                            pos += 2
                            if pkg_type == 3:
                                path_len = struct.unpack_from("<I", raw, pos)[0]
                                pos += 4
                                if path_len <= len(raw) - pos and pos + path_len + 4 <= len(raw):
                                    orig_path = raw[pos : pos + path_len].rstrip(b"\x00").decode(
                                        "utf-8", errors="replace"
                                    )
                                    if orig_path.strip():
                                        meta.append(orig_path.strip())
                                    pos += path_len
                                    data_len = struct.unpack_from("<I", raw, pos)[0]
                                    pos += 4
                                    if data_len > len(raw) - pos:
                                        if _state is not None:
                                            _state["truncated"] = True
                                        if pos < len(raw):
                                            payloads.append((raw[pos:], False))
                                    else:
                                        if data_len > 0:
                                            payloads.append((raw[pos : pos + data_len], False))
                                        if pos + data_len < len(raw):
                                            tail = raw[pos + data_len :]
        except Exception:  # noqa: BLE001
            pass

    if tail:
        if tail.lstrip()[:5] == b"%PDF-" or tail[:2] == b"PK" or tail[:8] == _OLE2_MAGIC:
            payloads.append((tail, True))
        else:
            for hit in _scan_magic_offsets(tail, start=0):
                payloads.append((hit, True))
            if b"\x00" not in tail and len(tail) <= 2_000_000:
                t_str = tail.decode("utf-8", errors="replace").strip()
                if t_str:
                    meta.append(t_str)
            elif _looks_like_utf16le_text(tail):
                t_str = tail.decode("utf-16-le", errors="replace").strip("\x00 \r\n\t")
                if t_str:
                    meta.append(t_str)

    if not payloads:
        payloads.append((raw, False))
        # Bounded magic-offset scan across ANY OLE2 stream not starting with PDF/ZIP/OLE2
        # so custom-prefixed binary streams cannot hide FlateDecode PDFs or ZIPs (C14-B1).
        if not (
            raw.lstrip()[:5] == b"%PDF-" or raw[:2] == b"PK" or raw[:8] == _OLE2_MAGIC
        ):
            for hit in _scan_magic_offsets(raw, start=1):
                payloads.append((hit, True))
    return meta, payloads


def _ole2_embedded_texts(
    data: bytes,
    *,
    for_scan: bool = False,
    depth: int = 0,
    _budget: list[int] | None = None,
    _state: dict[str, bool] | None = None,
) -> list[str]:
    """Bounded pure-Python MS-CFB (OLE2) Compound Binary File stream extractor
    for ``*/embeddings/oleObject*.bin`` (C14-B1).

    Unpacks OLE10Native (``\\x01Ole10Native``), ``CONTENTS``, ``Package``, and
    other CFBF streams, recursively dispatching nested ``%PDF-``, ``PK`` ZIP /
    OOXML, nested OLE2, and UTF-8/UTF-16 streams. Sets
    ``_state["truncated"] = True`` whenever the container is corrupt, truncated,
    cyclic, or exceeds recursion/entry/byte caps so verification fails closed."""
    import struct

    if not data or data[:8] != _OLE2_MAGIC:
        return []
    if depth >= _MAX_EMBEDDED_ZIP_DEPTH:
        if _state is not None:
            _state["truncated"] = True
        return []
    if _budget is None:
        _budget = [_MAX_EMBEDDED_ZIP_TOTAL_BYTES]
    if len(data) < 512:
        if _state is not None:
            _state["truncated"] = True
        return []

    def _fail_truncated() -> list[str]:
        if _state is not None:
            _state["truncated"] = True
        return []

    try:
        major_ver = struct.unpack_from("<H", data, 26)[0]
        byte_order = struct.unpack_from("<H", data, 28)[0]
        sector_shift = struct.unpack_from("<H", data, 30)[0]
        mini_sector_shift = struct.unpack_from("<H", data, 32)[0]
        num_fat_sectors = struct.unpack_from("<I", data, 44)[0]
        first_dir_sector = struct.unpack_from("<I", data, 48)[0]
        mini_stream_cutoff = struct.unpack_from("<I", data, 56)[0]
        first_minifat_sector = struct.unpack_from("<I", data, 60)[0]
        num_minifat_sectors = struct.unpack_from("<I", data, 64)[0]
        first_difat_sector = struct.unpack_from("<I", data, 68)[0]
        num_difat_sectors = struct.unpack_from("<I", data, 72)[0]
    except struct.error:
        return _fail_truncated()

    if (
        major_ver not in (3, 4)
        or byte_order != 0xFFFE
        or sector_shift not in (9, 12)
        or not (4 <= mini_sector_shift <= sector_shift)
        or num_fat_sectors == 0
        or num_fat_sectors > _MAX_OLE2_FAT_SECTORS
    ):
        return _fail_truncated()

    sector_size = 1 << sector_shift
    mini_sector_size = 1 << mini_sector_shift
    if len(data) < sector_size:
        return _fail_truncated()

    def _read_sector(sect_id: int) -> bytes | None:
        off = (sect_id + 1) * sector_size
        if sect_id < 0 or off + sector_size > len(data):
            return None
        return data[off : off + sector_size]

    # 1. DIFAT -> FAT sector IDs.
    difat: list[int] = [
        sid
        for sid in struct.unpack_from("<109I", data, 76)
        if sid <= _OLE2_MAXREGSECT
    ]
    cur_difat = first_difat_sector
    seen_difat: set[int] = set()
    difat_steps = 0
    ents_per_sect = sector_size // 4
    while cur_difat <= _OLE2_MAXREGSECT and difat_steps < num_difat_sectors:
        if cur_difat in seen_difat or difat_steps >= _MAX_OLE2_FAT_SECTORS:
            return _fail_truncated()
        seen_difat.add(cur_difat)
        sec = _read_sector(cur_difat)
        if sec is None:
            return _fail_truncated()
        vals = struct.unpack(f"<{ents_per_sect}I", sec)
        for sid in vals[:-1]:
            if sid <= _OLE2_MAXREGSECT:
                difat.append(sid)
        cur_difat = vals[-1]
        difat_steps += 1

    if len(difat) < num_fat_sectors:
        return _fail_truncated()

    # 2. Build FAT table.
    fat: list[int] = []
    for fsid in difat[:num_fat_sectors]:
        sec = _read_sector(fsid)
        if sec is None:
            return _fail_truncated()
        fat.extend(struct.unpack(f"<{ents_per_sect}I", sec))

    def _read_fat_chain(start: int, max_bytes: int) -> bytes:
        chunks: list[bytes] = []
        seen: set[int] = set()
        cur = start
        total = 0
        steps = 0
        while cur <= _OLE2_MAXREGSECT:
            if cur in seen or cur >= len(fat) or steps >= _MAX_OLE2_SECTORS:
                if _state is not None:
                    _state["truncated"] = True
                break
            seen.add(cur)
            sec = _read_sector(cur)
            if sec is None:
                if _state is not None:
                    _state["truncated"] = True
                break
            if total + len(sec) > max_bytes:
                rem = max(0, max_bytes - total)
                if rem:
                    chunks.append(sec[:rem])
                if _state is not None:
                    _state["truncated"] = True
                break
            chunks.append(sec)
            total += len(sec)
            cur = fat[cur]
            steps += 1
        else:
            if cur not in (_OLE2_ENDOFCHAIN, _OLE2_FREESECT) and _state is not None:
                _state["truncated"] = True
        return b"".join(chunks)

    # 3. Directory stream.
    if first_dir_sector > _OLE2_MAXREGSECT:
        return _fail_truncated()
    dir_bytes = _read_fat_chain(first_dir_sector, _MAX_OLE2_DIR_BYTES)
    if len(dir_bytes) < 128:
        return _fail_truncated()

    entries: list[tuple[str, int, int, int]] = []
    num_dir_slots = len(dir_bytes) // 128
    for idx in range(num_dir_slots):
        if len(entries) >= _MAX_OLE2_ENTRIES:
            if _state is not None:
                _state["truncated"] = True
            break
        off = idx * 128
        obj_type = dir_bytes[off + 66]
        if obj_type == 0:
            continue
        name_len = min(struct.unpack_from("<H", dir_bytes, off + 64)[0], 64)
        raw_name = dir_bytes[off : off + max(0, name_len - 2)]
        name = raw_name.decode("utf-16-le", errors="replace").rstrip("\x00")
        start_sect = struct.unpack_from("<I", dir_bytes, off + 116)[0]
        if major_ver == 3:
            stream_size = struct.unpack_from("<I", dir_bytes, off + 120)[0]
        else:
            stream_size = struct.unpack_from("<Q", dir_bytes, off + 120)[0]
        entries.append((name, obj_type, start_sect, stream_size))

    if not entries or entries[0][1] != 5:
        return _fail_truncated()

    # 4. Mini-stream + MiniFAT (when present).
    _rname, _rtype, root_start, root_size = entries[0]
    mini_stream = b""
    minifat: list[int] = []
    if root_size > 0 and root_start <= _OLE2_MAXREGSECT:
        ms_cap = min(root_size, _MAX_EMBEDDED_ZIP_TOTAL_BYTES)
        if root_size > _MAX_EMBEDDED_ZIP_TOTAL_BYTES and _state is not None:
            _state["truncated"] = True
        raw_ms = _read_fat_chain(root_start, ms_cap + sector_size)
        if len(raw_ms) < ms_cap and _state is not None:
            _state["truncated"] = True
        mini_stream = raw_ms[:ms_cap]
    if first_minifat_sector <= _OLE2_MAXREGSECT and num_minifat_sectors > 0:
        mf_cap = min(num_minifat_sectors * sector_size, _MAX_OLE2_DIR_BYTES)
        if num_minifat_sectors * sector_size > _MAX_OLE2_DIR_BYTES and _state is not None:
            _state["truncated"] = True
        mf_bytes = _read_fat_chain(first_minifat_sector, mf_cap)
        cnt = len(mf_bytes) // 4
        if cnt:
            minifat = list(struct.unpack(f"<{cnt}I", mf_bytes[: cnt * 4]))

    def _read_minifat_chain(start: int, size: int) -> bytes:
        chunks: list[bytes] = []
        seen: set[int] = set()
        cur = start
        total = 0
        steps = 0
        while cur <= _OLE2_MAXREGSECT and total < size:
            if cur in seen or cur >= len(minifat) or steps >= _MAX_OLE2_SECTORS:
                if _state is not None:
                    _state["truncated"] = True
                break
            seen.add(cur)
            off = cur * mini_sector_size
            if off + mini_sector_size > len(mini_stream):
                if _state is not None:
                    _state["truncated"] = True
                break
            chunks.append(mini_stream[off : off + mini_sector_size])
            total += mini_sector_size
            cur = minifat[cur]
            steps += 1
        raw_out = b"".join(chunks)
        if len(raw_out) < size and _state is not None:
            _state["truncated"] = True
        return raw_out[:size]

    # 5. Extract and dispatch every stream entry (and emit all directory names).
    out: list[str] = []
    for sname, obj_type, start_sect, stream_size in entries[1:]:
        clean_sname = sname.strip().lstrip("\x01\x02\x03\x05")
        if clean_sname:
            out.append(clean_sname)
        if obj_type != 2 or stream_size == 0:
            continue
        if _budget[0] <= 0:
            if _state is not None:
                _state["truncated"] = True
            break
        if start_sect > _OLE2_MAXREGSECT:
            if _state is not None:
                _state["truncated"] = True
            continue
        rem = _budget[0]
        read_size = min(stream_size, rem)
        if stream_size > rem and _state is not None:
            _state["truncated"] = True
        if stream_size < mini_stream_cutoff:
            sdata = _read_minifat_chain(start_sect, read_size)
        else:
            raw_chain = _read_fat_chain(start_sect, read_size + sector_size)
            if len(raw_chain) < read_size and _state is not None:
                _state["truncated"] = True
            sdata = raw_chain[:read_size]
        _budget[0] = max(0, _budget[0] - len(sdata))
        if not sdata:
            continue

        meta_strs, payloads = _unpack_ole_container_stream(sname, sdata, _state=_state)
        out.extend(meta_strs)
        low_sname = clean_sname.lower()
        for payload, speculative in payloads:
            if not payload:
                continue
            p_state = None if speculative else _state
            if payload.lstrip()[:5] == b"%PDF-":
                try:
                    from . import pdf_redact as _pdf_redact

                    out.extend(
                        _pdf_redact._pdf_bytes_texts(
                            payload,
                            for_scan=for_scan,
                            _depth=depth + 1,
                            _budget=_budget,
                            _state=p_state,
                        )
                    )
                except Exception:  # noqa: BLE001
                    if p_state is not None:
                        p_state["truncated"] = True
            elif payload[:2] == b"PK":
                out.extend(
                    _embedded_zip_scan_texts(
                        payload,
                        depth=depth + 1,
                        _budget=_budget,
                        _state=p_state,
                    )
                )
            elif payload[:8] == _OLE2_MAGIC:
                out.extend(
                    _ole2_embedded_texts(
                        payload,
                        for_scan=for_scan,
                        depth=depth + 1,
                        _budget=_budget,
                        _state=p_state,
                    )
                )
            elif not speculative and len(payload) > 2_000_000:
                if p_state is not None:
                    p_state["truncated"] = True
                if not for_scan:
                    out.append(payload.decode("utf-8", errors="ignore"))
                    out.append(payload.decode("utf-16-le", errors="ignore"))
            elif len(payload) <= 2_000_000 and b"\x00" not in payload:
                out.append(payload.decode("utf-8", errors="replace"))
            elif payload[:2] in (b"\xff\xfe", b"\xfe\xff"):
                try:
                    decoded = payload.decode("utf-16", errors="replace")
                    if decoded:
                        out.append(decoded)
                except Exception:  # noqa: BLE001
                    pass
            elif _looks_like_utf16le_text(payload):
                out.append(payload.decode("utf-16-le", errors="replace"))
            elif not for_scan and not speculative:
                out.append(payload.decode("utf-8", errors="ignore"))
                out.append(payload.decode("utf-16-le", errors="ignore"))
            elif for_scan and not speculative:
                out.extend(_extract_binary_runs(payload))
    return out
#: Standard OOXML / OPC / XML namespaces whose structural attributes are not custom data.
_OOXML_STRUCT_NS_PREFIXES = (
    "http://schemas.openxmlformats.org/",
    "http://purl.oclc.org/ooxml/",
    "http://schemas.microsoft.com/office/",
    "urn:schemas-microsoft-com:",
    "http://purl.org/dc/",
    "http://www.w3.org/",
)


def _is_unknown_xml_el(el: Any, part_name: str = "") -> bool:
    """True when *el* sits in a non-structural XML part and carries no standard
    OOXML/OPC namespace (e.g. unknown custom XML parts under ``.docx``/``.pptx``/``.xlsx``,
    C13-B2)."""
    from lxml import etree

    low = (part_name or "").lower()
    if low == "[content_types].xml" or low.endswith(".rels"):
        return False
    if not isinstance(el.tag, str):
        return False
    ns = etree.QName(el).namespace or ""
    if not ns:
        return True
    return not ns.startswith(_OOXML_STRUCT_NS_PREFIXES)


def _uneditable_xml_scan_texts(root: Any, part_name: str = "") -> list[str]:
    """Extract non-binary element text and unknown-XML attributes that
    ``_rewrite_xml`` does not edit, so ``scan_document()`` and fail-closed
    post-redaction verification catch PII in uneditable XML parts (C13-B2)."""
    from lxml import etree

    low = (part_name or "").lower()
    if low == "[content_types].xml" or low.endswith(".rels"):
        return []
    out: list[str] = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = etree.QName(el).localname
        if local in _ENCODED_LOCAL:
            continue
        if (
            el.text
            and el.text.strip()
            and el.tag not in _STREAM_OF
            and not _standalone_rewritable(el, part_name)
        ):
            out.append(el.text)
        if _is_unknown_xml_el(el, part_name) or low.startswith("customxml/"):
            for ak, av in el.attrib.items():
                if _is_custom_xml_data_attr(ak) and av and av.strip():
                    out.append(av)
    return out


def _embedded_zip_scan_texts(
    data: bytes,
    *,
    depth: int = 0,
    _budget: list[int] | None = None,
    _state: dict[str, bool] | None = None,
) -> list[str]:
    """Recursively extract scannable text from an embedded Office/ZIP archive
    (``b"PK"``) under ``*/embeddings/*``, bounded in recursion depth, entry
    count, and total decompressed bytes to defeat zip bombs (C13-B1).

    Falls back to plain-text UTF-8 decoding when a ``b"PK"``-prefixed part is
    not actually a ZIP archive (e.g. plain text starting with ``PK``), and sets
    ``_state["truncated"] = True`` whenever safety limits or unreadable ZIP
    content prevent complete inspection so ``redact_file`` can fail closed."""
    import io
    import zipfile

    if not data or data[:2] != b"PK":
        return []
    if depth >= _MAX_EMBEDDED_ZIP_DEPTH:
        if _state is not None:
            _state["truncated"] = True
        return []
    if _budget is None:
        _budget = [_MAX_EMBEDDED_ZIP_TOTAL_BYTES]
    out: list[str] = []
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if zf.comment:
                zc = zf.comment.decode("utf-8", errors="replace").strip()
                if zc:
                    out.append(zc)
            for idx, info in enumerate(zf.infolist()):
                if idx >= _MAX_EMBEDDED_ZIP_ENTRIES or _budget[0] <= 0:
                    if _state is not None:
                        _state["truncated"] = True
                    break
                if info.filename and info.filename.strip():
                    out.append(info.filename.strip())
                if info.comment:
                    ic = info.comment.decode("utf-8", errors="replace").strip()
                    if ic:
                        out.append(ic)
                if info.is_dir():
                    continue
                rem = _budget[0]
                try:
                    with zf.open(info) as zfh:
                        part_data = zfh.read(rem + 1)
                except Exception:  # noqa: BLE001
                    if _state is not None:
                        _state["truncated"] = True
                    continue
                if len(part_data) > rem:
                    _budget[0] = 0
                    if _state is not None:
                        _state["truncated"] = True
                    part_data = part_data[:rem]
                else:
                    _budget[0] -= len(part_data)
                if not part_data:
                    continue
                name = info.filename
                low = name.lower()
                if low.endswith(_XML_PART_SUFFIXES):
                    if (
                        low in _OFFICE_SKIP_SCAN_PARTS
                        or low.startswith("word/theme/")
                        or low.startswith("ppt/theme/")
                        or low.startswith("xl/theme/")
                    ):
                        continue
                    root = _parse_part(part_data)
                    if root is None:
                        continue
                    if low.startswith("xl/worksheets/") and not low.endswith(".rels"):
                        for piece in _xlsx_worksheet_texts(root):
                            out.append(piece)
                            cleaned = _clean_xlsx_hf_text(piece)
                            if cleaned != piece:
                                out.append(cleaned)
                    elif low.startswith("xl/"):
                        plain, _enc = _xlsx_part_texts(root, name)
                        out.extend(plain)
                        out.extend(_uneditable_xml_scan_texts(root, name))
                    else:
                        plain, _enc = _xml_texts(root, name)
                        out.extend(plain)
                        out.extend(_uneditable_xml_scan_texts(root, name))
                elif part_data.lstrip()[:5] == b"%PDF-":
                    try:
                        from . import pdf_redact as _pdf_redact

                        out.extend(
                            _pdf_redact._pdf_bytes_texts(
                                part_data,
                                for_scan=(_state is None),
                                _depth=depth + 1,
                                _budget=_budget,
                                _state=_state,
                            )
                        )
                    except Exception:  # noqa: BLE001
                        if _state is not None:
                            _state["truncated"] = True
                elif part_data[:2] == b"PK":
                    out.extend(
                        _embedded_zip_scan_texts(
                            part_data,
                            depth=depth + 1,
                            _budget=_budget,
                            _state=_state,
                        )
                    )
                elif part_data[:8] == _OLE2_MAGIC:
                    out.extend(
                        _ole2_embedded_texts(
                            part_data,
                            for_scan=(_state is None),
                            depth=depth + 1,
                            _budget=_budget,
                            _state=_state,
                        )
                    )
                elif (
                    (_is_binary_container_path(low) or _is_embedded(low))
                    and len(part_data) > 2_000_000
                ):
                    if _state is not None:
                        _state["truncated"] = True
                elif (
                    not _is_picture(low)
                    and len(part_data) <= 2_000_000
                    and b"\x00" not in part_data
                ):
                    out.append(part_data.decode("utf-8", errors="replace"))
                elif _is_binary_container_path(low) and len(part_data) <= 2_000_000:
                    out.extend(_extract_binary_runs(part_data))
    except zipfile.BadZipFile:
        # Fake b"PK" plain-text file (not a real ZIP): decode as text so
        # scan_document() and auto redact_file() still catch PII inside it.
        if len(data) <= 2_000_000 and b"\x00" not in data:
            return [data.decode("utf-8", errors="replace")]
        if _state is not None and data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
            _state["truncated"] = True
        return out
    except Exception:  # noqa: BLE001
        if _state is not None:
            _state["truncated"] = True
        return out
    return out


def _clean_xlsx_hf_text(raw: str) -> str:
    """Strip Excel header/footer formatting markers (``&L``, ``&C``, ``&R``,
    ``&"Arial"``, ``&10``) so PII glued directly after ``&C`` matches cleanly."""
    if "&" not in raw:
        return raw
    return _XLSX_HF_CODE_RE.sub("\n", raw)


_BIN_ASCII_RUN_RE = re.compile(rb"[\x20-\x7e\t]{6,}")
_BIN_UTF16LE_RUN_RE = re.compile(rb"(?:[\x20-\x7e]\x00){6,}")
_ZIP_LOCAL_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def _extract_binary_runs(data: bytes) -> list[str]:
    """Bounded extraction of printable ASCII and UTF-16-LE string runs from
    binary Office containers (ActiveX, VBA, printerSettings, OLE2 streams) so
    auto-scan and auto-redact catch PII mixed with binary structs (C15-B2)."""
    if not data or len(data) > 2_000_000:
        return []
    out: list[str] = []
    for m in _BIN_ASCII_RUN_RE.finditer(data):
        s = m.group(0).decode("ascii", errors="ignore").strip()
        if s:
            out.append(s)
    for m in _BIN_UTF16LE_RUN_RE.finditer(data):
        s = m.group(0).decode("utf-16-le", errors="ignore").strip()
        if s:
            out.append(s)
    return out


def _is_binary_container_path(name: str) -> bool:
    """True for OOXML binary container paths outside ``*/embeddings/`` such as
    ActiveX controls, VBA macro projects, and printer settings (C15-B2)."""
    low = f"/{name.lower().lstrip('/')}"
    if not low.endswith(".bin"):
        return False
    tail = low.rsplit("/", 1)[-1]
    return (
        "/activex/" in low
        or "/printersettings/" in low
        or tail.startswith("vbaproject")
    )


def _non_xml_part_scan_texts(
    name: str, data: bytes, *, _state: dict[str, bool] | None = None
) -> list[str]:
    """Extract scannable text from non-XML Office parts: ``*/embeddings/*``,
    ``*/activeX/*.bin``, ``*/vbaProject*.bin``, ``*/printerSettings/*.bin``,
    or ANY non-XML part whose leading magic bytes match OLE2, ZIP, or PDF
    (C15-B2)."""
    if not data:
        return []
    low = name.lower()
    is_emb = _is_embedded(low)
    is_bin = _is_binary_container_path(low)
    if data.lstrip()[:5] == b"%PDF-":
        try:
            from . import pdf_redact as _pdf_redact

            return _pdf_redact._pdf_bytes_texts(data, for_scan=True, _state=_state)
        except Exception:  # noqa: BLE001
            if _state is not None:
                _state["truncated"] = True
            return []
    if data[:4] in _ZIP_LOCAL_MAGICS or (is_emb and data[:2] == b"PK"):
        return _embedded_zip_scan_texts(data, _state=_state)
    if data[:8] == _OLE2_MAGIC:
        return _ole2_embedded_texts(data, for_scan=True, _state=_state)
    if is_emb or is_bin:
        if len(data) > 2_000_000:
            if _state is not None:
                _state["truncated"] = True
            return []
        if b"\x00" not in data:
            return [data.decode("utf-8", errors="replace")]
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            try:
                decoded = data.decode("utf-16", errors="replace")
                if decoded:
                    return [decoded]
            except Exception:  # noqa: BLE001
                pass
        if _looks_like_utf16le_text(data):
            return [data.decode("utf-16-le", errors="replace")]
        if is_bin:
            return _extract_binary_runs(data)
    return []


def _office_aux_scan_text(path: Path, body_text: str = "") -> str:
    """Extract non-body text from ``.docx``, ``.xlsx``, and ``.pptx`` XML parts
    for :func:`scan_document` (C8-B3), matching ``_redact_office`` and
    ``_redact_xlsx`` scope without double-counting lines already in
    *body_text*."""
    import zipfile

    suffix = path.suffix.lower()
    if suffix not in (".docx", ".xlsx", ".pptx"):
        return ""
    from .readers import _check_ooxml_unpacked_size

    _check_ooxml_unpacked_size(path, suffix.lstrip(".").upper())
    body_lines = {
        " ".join(ln.split()).lower()
        for ln in (body_text or "").splitlines()
        if ln.strip()
    }
    body_lower = (body_text or "").lower()
    raw_items: list[str] = []

    try:
        with zipfile.ZipFile(str(path)) as zf:
            zip_budget = [_MAX_XLSX_TOTAL_BYTES]
            if zf.comment:
                zc = zf.comment.decode("utf-8", errors="replace").strip()
                if zc:
                    raw_items.append(zc)
            for info in zf.infolist():
                if info.comment:
                    ic = info.comment.decode("utf-8", errors="replace").strip()
                    if ic:
                        raw_items.append(ic)
                if info.is_dir():
                    continue
                name = info.filename
                low = name.lower()
                if not low.endswith(_XML_PART_SUFFIXES):
                    # C15-B2: scan */embeddings/*, */activeX/*.bin, */vbaProject*.bin,
                    # */printerSettings/*.bin, and ANY non-XML part with OLE2/ZIP/PDF magic.
                    want_read = _is_embedded(low) or _is_binary_container_path(low)
                    if not want_read:
                        try:
                            with zf.open(info) as zfh:
                                head = zfh.read(16)
                        except Exception:  # noqa: BLE001
                            continue
                        want_read = (
                            head[:8] == _OLE2_MAGIC
                            or head[:4] in _ZIP_LOCAL_MAGICS
                            or head.lstrip()[:5] == b"%PDF-"
                        )
                    if want_read:
                        try:
                            emb_data = _read_xlsx_zip_member(zf, info, budget=zip_budget)
                        except ValueError:
                            raise
                        except Exception:  # noqa: BLE001
                            continue
                        raw_items.extend(_non_xml_part_scan_texts(name, emb_data))
                    continue
                if (
                    low in _OFFICE_SKIP_SCAN_PARTS
                    or low.startswith("word/theme/")
                    or low.startswith("ppt/theme/")
                    or low.startswith("xl/theme/")
                ):
                    continue
                try:
                    data = _read_xlsx_zip_member(zf, info, budget=zip_budget)
                except ValueError:
                    raise
                except Exception:  # noqa: BLE001
                    continue
                root = _parse_part(data)
                if root is None:
                    continue
                if suffix == ".xlsx":
                    if low.startswith("xl/worksheets/") and not low.endswith(".rels"):
                        for piece in _xlsx_worksheet_texts(root):
                            norm = " ".join(piece.split()).lower()
                            if norm and norm not in body_lines:
                                raw_items.append(piece)
                                cleaned = _clean_xlsx_hf_text(piece)
                                if cleaned != piece:
                                    raw_items.append(cleaned)
                    else:
                        plain, _enc = _xlsx_part_texts(root, name)
                        is_shared = low == "xl/sharedstrings.xml"
                        for piece in plain:
                            norm = " ".join(piece.split()).lower()
                            if not norm:
                                continue
                            if is_shared and (norm in body_lines or piece.lower() in body_lower):
                                continue
                            raw_items.append(piece)
                        if not is_shared:
                            raw_items.extend(_uneditable_xml_scan_texts(root, name))
                else:
                    # .docx / .pptx
                    is_body_part = (
                        low == "word/document.xml"
                        or low.startswith("word/header")
                        or low.startswith("word/footer")
                        or low in ("word/footnotes.xml", "word/endnotes.xml")
                        or low.startswith("ppt/slides/slide")
                        or low.startswith("ppt/notesslides/notesslide")
                    )
                    if is_body_part:
                        paragraphs, standalone, attrs = _xml_layout(root, name)
                        for segs in paragraphs:
                            joined = "".join(s.text for s in segs)
                            norm = " ".join(joined.split()).lower()
                            if norm and norm not in body_lines:
                                raw_items.append(joined)
                        for el in standalone:
                            if _standalone_rewritable(el, name) and el.text and el.text.strip():
                                raw_items.append(el.text)
                        for el, key in attrs:
                            val = el.get(key) or ""
                            if val.strip():
                                raw_items.append(val)
                        for comment_node in _iter_xml_comments(root):
                            if comment_node.text and comment_node.text.strip():
                                raw_items.append(comment_node.text)
                        for el in root.iter():
                            if isinstance(el.tag, str):
                                joined_cs = _comment_split_text(el).strip()
                                if joined_cs:
                                    raw_items.append(joined_cs)
                        raw_items.extend(_uneditable_xml_scan_texts(root, name))
                    else:
                        plain, _enc = _xml_texts(root, name)
                        raw_items.extend(plain)
                        raw_items.extend(_uneditable_xml_scan_texts(root, name))
    except ValueError:
        raise
    except Exception:  # noqa: BLE001 — unreadable zip handled by extract_text
        return ""

    seen: set[str] = set()
    out: list[str] = []
    for item in raw_items:
        for line in str(item).splitlines():
            line = line.strip()
            if line and line not in seen:
                seen.add(line)
                out.append(line)
    return "\n".join(out)


def _with_pdf_form_text(path: Path, text: str) -> str:
    """*text* plus the PDF's form-field values and note text, one per line.
    Refuses in words (ValueError) when the fields cannot be read."""
    try:
        from .pdf_redact import UnsupportedPdf
        from . import pdf_redact
    except ImportError as exc:  # pikepdf missing: the fields were never read
        raise ValueError(f"{FORM_UNREADABLE_ERROR} ({exc})") from exc
    try:
        extra = pdf_redact.pdf_form_text(path)
    except UnsupportedPdf as exc:
        raise ValueError(f"{FORM_UNREADABLE_ERROR} ({exc})") from exc
    return f"{text}\n{extra}" if extra else text


# -------------------------------------------------------- format redactors ---


def _merge_counts(total: dict[str, int], part: dict[str, int]) -> None:
    for k, v in part.items():
        total[k] = total.get(k, 0) + v


def _redact_runs(
    runs: list[Any], spans_for: Callable[[str], list[_Span]]
) -> dict[str, int]:
    """Redact PII across a paragraph's runs, PRESERVING run formatting.

    Matches are found on the CONCATENATED text (PII often spans runs — e.g.
    a bold SSN split by the editor), then each run's slice is rewritten. A
    replacement whose length differs (label/remove styles) lands wholly in the
    run where the match STARTS; later runs' matched characters are dropped.
    """
    texts = [r.text or "" for r in runs]
    combined = "".join(texts)
    if not combined:
        return {}
    spans = spans_for(combined)
    if not spans:
        return {}
    counts: dict[str, int] = {}
    for _s, _e, cat, _r in spans:
        counts[cat] = counts.get(cat, 0) + 1
    offsets: list[int] = []
    pos = 0
    for t in texts:
        offsets.append(pos)
        pos += len(t)
    span_iter = iter(spans)
    span = next(span_iter, None)
    for i, t in enumerate(texts):
        rs, re_ = offsets[i], offsets[i] + len(t)
        cursor = rs
        parts: list[str] = []
        while cursor < re_:
            if span is None or span[0] >= re_:
                parts.append(combined[cursor:re_])
                break
            s, e, _cat, repl = span
            if s > cursor:
                parts.append(combined[cursor:s])
                cursor = s
                continue
            # Inside the span: the replacement is emitted only by the run where
            # the span STARTS; runs it merely continues into contribute nothing.
            if s >= rs:
                parts.append(repl)
            cursor = min(e, re_)
            if e <= re_:
                span = next(span_iter, None)
        new_text = "".join(parts)
        if (t or "") != new_text:
            runs[i].text = new_text
    return counts


# ------------------------------------------------ Word and PowerPoint files ---
#
# A .docx or .pptx is a zip of XML parts, and the text a reader shows lives in
# MANY of them: the body, every header and footer (first-page and even-page
# ones too), footnotes, endnotes, comments, text boxes, slides, grouped shapes,
# speaker notes, charts, and the document properties (author, title, ...).
# Before this, Word redaction rewrote only python-docx's ``paragraph.runs``,
# which in python-docx 1.2 holds only a paragraph's DIRECT runs: a value inside
# a hyperlink, a tracked insertion or a content control, a footnote, a text
# box, a first-page header or the author field was never touched, while the
# scan (``readers._read_docx``) DID read hyperlink text and footnotes. The user
# confirmed values the redactor could not reach, and with nothing rewritten the
# tool handed back the original file and said "no PII found". PowerPoint had
# the same gap for grouped shapes and speaker notes.
#
# So redaction works on the XML of EVERY part, never on a library's view of
# it, and the written file is READ BACK (with the scan's own reader and over
# every part) before it is handed over: a value still present means no copy.

_W_NSS = (
    "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "http://purl.oclc.org/ooxml/wordprocessingml/main",
)
_A_NSS = (
    "http://schemas.openxmlformats.org/drawingml/2006/main",
    "http://purl.oclc.org/ooxml/drawingml/main",
)
_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"


def _qtags(nss: tuple[str, ...], *names: str) -> frozenset[str]:
    return frozenset(f"{{{ns}}}{n}" for ns in nss for n in names)


_M_NSS = (
    "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "http://purl.oclc.org/ooxml/officeDocument/math",
)
_PARA_TAGS = _qtags(_W_NSS, "p") | _qtags(_A_NSS, "p")
_W_TEXT_TAGS = _qtags(_W_NSS, "t", "delText", "instrText", "delInstrText")
#: Text element -> the stream it belongs to inside one paragraph. Visible text,
#: deleted (tracked) text and field codes are matched separately, so a deleted
#: word between two visible halves of a value does not hide the value.
_STREAM_OF: dict[str, str] = {
    **{t: "text" for t in _qtags(_W_NSS, "t") | _qtags(_A_NSS, "t")},
    **{t: "deleted" for t in _qtags(_W_NSS, "delText")},
    **{t: "field" for t in _qtags(_W_NSS, "instrText", "delInstrText")},
    **{t: "math" for t in _qtags(_M_NSS, "t")},
}
#: Elements that stand for a character in a paragraph's visible text (what
#: python-docx's ``paragraph.text`` maps them to), so detection sees the same
#: text the scan saw.
_SEPARATORS: dict[str, str] = {
    **{t: "\t" for t in _qtags(_W_NSS, "tab", "ptab")},
    **{t: "\n" for t in _qtags(_W_NSS, "br", "cr") | _qtags(_A_NSS, "br")},
    **{t: "-" for t in _qtags(_W_NSS, "noBreakHyphen")},
}
#: Elements OUTSIDE a paragraph whose own text is text a person wrote, and
#: so is rewritten: document properties (title, author, ...), the company and
#: part titles in app.xml, custom properties, PowerPoint's comment text. Every
#: other element's text is structure (``false``, ``left``, a chart formula),
#: and rewriting a short term inside it would corrupt the file; the read-back
#: still checks it, so a value left there is refused rather than shipped.
_DC = "http://purl.org/dc/elements/1.1/"
_CP = "http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
_EP = "http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"
_VT = "http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes"
_PML = "http://schemas.openxmlformats.org/presentationml/2006/main"
_P_NSS = (
    "http://schemas.openxmlformats.org/presentationml/2006/main",
    "http://purl.oclc.org/ooxml/presentationml/main",
)
_P_TAG = _qtags(_P_NSS, "tag")
#: Word legacy form-field (<w:ffData>) descendant elements whose w:val holds user text (C13-B2).
_FFDATA_VAL_LOCALS = frozenset({"default", "helpText", "statusText", "listEntry", "name"})
_CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_TEXT_HOLDERS = frozenset(
    {f"{{{_DC}}}{n}" for n in ("title", "subject", "creator", "description")}
    | {f"{{{_CP}}}{n}" for n in ("lastModifiedBy", "keywords", "category", "contentStatus")}
    | {f"{{{_EP}}}{n}" for n in ("Company", "Manager")}
    | {f"{{{_VT}}}{n}" for n in ("lpstr", "lpwstr", "bstr")}
    | {f"{{{_PML}}}text"}
) | frozenset(_STREAM_OF)
_CHART_V = f"{{{_CHART}}}v"
#: Elements whose text is encoded binary: never rewritten, and searched by the
#: read-back only for values long enough not to turn up by chance.
_ENCODED_LOCAL = frozenset({"binData", "fldData", "binaryData", "blob"})
_W_RUN = _qtags(_W_NSS, "r")
_A_BR = _qtags(_A_NSS, "br")
_FLD_SIMPLE = _qtags(_W_NSS, "fldSimple")
_DOC_VAR = _qtags(_W_NSS, "docVar")
_W_INSTR = tuple(f"{{{ns}}}instr" for ns in _W_NSS)
_W_VAL = tuple(f"{{{ns}}}val" for ns in _W_NSS)
_XML_PART_SUFFIXES = (".xml", ".rels", ".vml")
_ATTR_PERSON_LOCAL = frozenset({"author", "initials", "userId"})
_W_ALIAS_TAG = _qtags(_W_NSS, "alias", "tag")
_W_LIST_ITEM = _qtags(_W_NSS, "listItem")
_W_DISPLAY = tuple(f"{{{ns}}}{n}" for ns in _W_NSS for n in ("displayText", "value"))
#: Word ``word/settings.xml`` ``<w:mailMerge>`` descendant elements whose
#: ``w:val`` attribute can carry SQL queries, connection strings, or PII (C9-B3).
_MAIL_MERGE_VAL_LOCALS = frozenset({
    "query",
    "connectString",
    "dataSource",
    "headerSource",
    "udl",
    "table",
    "name",
    "mappedName",
})
#: Shortest value looked for in a part's raw bytes (see _zip_survivors).
_RAW_MIN_LEN = 6


class _Seg:
    """One piece of a paragraph's text, with the ``.text`` get/set that
    :func:`_redact_runs` expects. A separator (tab, line break) reads as its
    character; a value that runs over one removes it, so nothing of the value
    is left beside it."""

    __slots__ = ("el", "sep")

    def __init__(self, el: Any, sep: str | None = None) -> None:
        self.el = el
        self.sep = sep

    @property
    def text(self) -> str:
        return self.sep if self.sep is not None else (self.el.text or "")

    @text.setter
    def text(self, value: str) -> None:
        if self.sep is not None and value:
            # A replacement that STARTS at a separator: it cannot live inside
            # an empty element, so the separator becomes a text element.
            self._become_text(value)
            return
        if self.sep is not None:
            if value == "":
                parent = self.el.getparent()
                if parent is not None:
                    if self.el.tail:  # keep any text after it (never in practice)
                        prev = self.el.getprevious()
                        if prev is not None:
                            prev.tail = (prev.tail or "") + self.el.tail
                        else:
                            parent.text = (parent.text or "") + self.el.tail
                    parent.remove(self.el)
            return
        self.el.text = value
        if self.el.tag in _W_TEXT_TAGS:
            self.el.set(_XML_SPACE, "preserve")  # keep spaces at either end

    def _become_text(self, value: str) -> None:
        from lxml import etree

        ns = etree.QName(self.el).namespace
        if self.el.tag in _A_BR:  # a:br sits in the paragraph: add a run
            holder = etree.Element(f"{{{ns}}}r")
            t = etree.SubElement(holder, f"{{{ns}}}t")
        else:  # a Word separator sits in a run: a w:t beside it
            holder = t = etree.Element(f"{{{ns}}}t")
            t.set(_XML_SPACE, "preserve")
        t.text = value
        holder.tail = self.el.tail
        self.el.addprevious(holder)
        parent = self.el.getparent()
        if parent is not None:
            parent.remove(self.el)
        self.el, self.sep = t, None


def _owner_paragraph(el: Any) -> Any:
    for anc in el.iterancestors():
        if anc.tag in _PARA_TAGS:
            return anc
    return None


def _standalone_rewritable(el: Any, part_name: str) -> bool:
    """True for an element outside a paragraph whose own text is a person's
    words (see :data:`_TEXT_HOLDERS`), a chart's text label, or a value in the
    form data a content control is bound to."""
    from lxml import etree

    if el.tag in _TEXT_HOLDERS:
        return True
    if el.tag == _CHART_V:  # a chart's text label (series name, category)
        parent = el.getparent()
        if parent is not None and etree.QName(parent).localname == "tx":
            return True
        return any(
            isinstance(a.tag, str) and etree.QName(a).localname == "strCache"
            for a in el.iterancestors()
        )
    name = part_name.lower()
    if name.startswith("customxml/item") and not name.startswith("customxml/itemprops"):
        # Bound form data: Word refills a content control from here on open,
        # so a value left here comes back. Leaf values only (ignore comment kids).
        return not any(isinstance(ch.tag, str) for ch in el)
    return False


def _iter_xml_comments(root: Any):
    """Yield every XML comment node in *root*'s document (including sibling
    comments placed before or after the root element, C10-B1)."""
    from lxml import etree

    prev_comments: list[Any] = []
    cur = root.getprevious()
    while cur is not None:
        if isinstance(cur, etree._Comment):
            prev_comments.append(cur)
        cur = cur.getprevious()
    for c in reversed(prev_comments):
        yield c
    for c in root.iter(etree.Comment):
        yield c
    cur = root.getnext()
    while cur is not None:
        if isinstance(cur, etree._Comment):
            yield cur
        cur = cur.getnext()


def _scrub_zip_comment(
    raw_comment: bytes, fn: Callable[[str], list[_Span]]
) -> tuple[bytes, dict[str, int]]:
    """Scrub a ZIP archive or member comment if it matches *fn* (C10-B1)."""
    if not raw_comment:
        return raw_comment, {}
    txt = raw_comment.decode("utf-8", errors="replace")
    masked, part = _apply_spans(txt, fn(txt))
    if part:
        return masked.encode("utf-8"), part
    return raw_comment, {}


def _text_attr_keys(el: Any, part_name: str = "") -> list[str]:
    """Attributes that hold text a person wrote: alt text and names of
    pictures and shapes, hyperlink tooltips, a simple field's code, a document
    variable's value, an external link's address (``mailto:`` ...), the
    authors of comments and tracked changes, WordArt, a content control's
    title, tag and list choices, and customXml data attributes (C10-B1)."""
    from lxml import etree

    local = etree.QName(el).localname
    keys: list[str] = []
    if local in ("docPr", "cNvPr"):
        keys += [k for k in ("descr", "title", "name") if k in el.attrib]
    if local in ("cmAuthor", "author") and "name" in el.attrib:
        keys.append("name")  # PowerPoint's comment authors (old and new)
    if local == "textpath" and "string" in el.attrib:
        keys.append("string")  # WordArt drawn as a shape
    for k in el.attrib:
        # Who wrote a comment or a tracked change: w:author, w:initials,
        # w15:author and w15:userId in people.xml, initials/userId on a
        # PowerPoint author (a userId can be an email address).
        if k.rsplit("}", 1)[-1] in _ATTR_PERSON_LOCAL:
            keys.append(k)
        elif el.tag in _W_ALIAS_TAG and k in _W_VAL:
            keys.append(k)  # a content control's title and tag
        elif el.tag in _W_LIST_ITEM and k in _W_DISPLAY:
            keys.append(k)  # a content control's list choices
    if "tooltip" in el.attrib:
        keys.append("tooltip")
    for k in el.attrib:
        if el.tag in _FLD_SIMPLE and k in _W_INSTR:
            keys.append(k)
        elif el.tag in _DOC_VAR and k in _W_VAL:
            keys.append(k)
        elif k.endswith("}tooltip"):
            keys.append(k)
    if local == "Relationship" and el.get("TargetMode") == "External" and "Target" in el.attrib:
        keys.append("Target")
    if local == "hyperlink":
        for k in ("location", "display"):
            if k in el.attrib:
                keys.append(k)
    # C9-B3: docProps/custom.xml custom property names and Word mailMerge values.
    if local == "property" and "name" in el.attrib:
        keys.append("name")
    if local in _MAIL_MERGE_VAL_LOCALS:
        in_mm = any(
            isinstance(a.tag, str) and etree.QName(a).localname == "mailMerge"
            for a in el.iterancestors()
        )
        if in_mm:
            for k in el.attrib:
                if k in _W_VAL or k == "val":
                    keys.append(k)
    # C13-B2: PowerPoint custom tags (<p:tag name="..." val="..."/> in ppt/tags/tag*.xml).
    if el.tag in _P_TAG or (local == "tag" and part_name.lower().startswith("ppt/tags/")):
        for k in ("name", "val"):
            if k in el.attrib:
                keys.append(k)
    # C13-B2: Word legacy form fields (<w:ffData> default, helpText, statusText, listEntry, name).
    if local in _FFDATA_VAL_LOCALS:
        in_ff = any(
            isinstance(a.tag, str) and etree.QName(a).localname == "ffData"
            for a in el.iterancestors()
        )
        if in_ff:
            for k in el.attrib:
                if k in _W_VAL or k == "val":
                    keys.append(k)
    # C10-B1: customXml/item*.xml user/schema data attributes in .docx/.pptx/.xlsx.
    if part_name:
        low_part = part_name.lower()
        if low_part.startswith("customxml/item") and not low_part.startswith("customxml/itemprops"):
            for k in el.attrib:
                if _is_custom_xml_data_attr(k):
                    keys.append(k)
    return list(dict.fromkeys(keys))


def _xml_layout(
    root: Any, part_name: str = ""
) -> tuple[list[list[_Seg]], list[Any], list[tuple[Any, str]]]:
    """Split one part's XML into what holds text: per-paragraph streams of
    segments (in document order), elements whose own text stands alone
    (document properties, chart labels, comments in PowerPoint, stored data),
    and text-bearing attributes."""
    groups: dict[tuple[Any, str], list[_Seg]] = {}
    standalone: list[Any] = []
    attrs: list[tuple[Any, str]] = []
    for el in root.iter():
        tag = el.tag
        if not isinstance(tag, str):  # a comment or processing instruction
            continue
        for key in _text_attr_keys(el, part_name):
            attrs.append((el, key))
        stream = _STREAM_OF.get(tag)
        sep = _SEPARATORS.get(tag)
        if sep is not None and tag not in _A_BR:
            # A Word tab or break is text only inside a run: ``w:tab`` is also
            # a tab-stop setting in a paragraph's properties.
            parent = el.getparent()
            if parent is None or parent.tag not in _W_RUN:
                continue
        if stream is not None or sep is not None:
            para = _owner_paragraph(el)
            if para is not None:
                key2 = (para, stream or "text")
                groups.setdefault(key2, []).append(_Seg(el, sep))
                continue
            if sep is not None:
                continue
        if el.text and el.text.strip():
            standalone.append(el)
    return list(groups.values()), standalone, attrs


def _comment_split_text(el: Any) -> str:
    """Reassemble an element's text across inline XML comment children
    (e.g. ``<Ssn>111-22-<!-- x -->3333</Ssn>`` -> ``"111-22-3333"``, C10-B1)."""
    from lxml import etree

    comment_kids = [ch for ch in el if isinstance(ch, etree._Comment)]
    if not comment_kids:
        return ""
    return "".join([el.text or ""] + [ch.tail or "" for ch in comment_kids])


def _rewrite_xml(
    root: Any, spans_for: Callable[[str], list[_Span]], part_name: str = ""
) -> dict[str, int]:
    from lxml import etree
    from urllib.parse import quote

    counts: dict[str, int] = {}
    paragraphs, standalone, attrs = _xml_layout(root, part_name)
    for segs in paragraphs:
        _merge_counts(counts, _redact_runs(segs, spans_for))
    for el in standalone:
        if not _standalone_rewritable(el, part_name):
            continue
        comment_kids = [ch for ch in el if isinstance(ch, etree._Comment)]
        if comment_kids and not any(isinstance(ch.tag, str) for ch in el):
            joined = "".join([el.text or ""] + [ch.tail or "" for ch in comment_kids])
            masked, part = _apply_spans(joined, spans_for(joined))
            if part:
                el.text = masked
                for ch in comment_kids:
                    ch.tail = ""
                if el.tag in _W_TEXT_TAGS:
                    el.set(_XML_SPACE, "preserve")
                _merge_counts(counts, part)
                continue
        masked, part = _apply_spans(el.text, spans_for(el.text))
        if part:
            el.text = masked
            if el.tag in _W_TEXT_TAGS:
                el.set(_XML_SPACE, "preserve")
            _merge_counts(counts, part)
    for el, key in attrs:
        value = el.get(key) or ""
        masked, part = _apply_spans(value, spans_for(value))
        if part:
            if key == "Target":
                # Still a valid address: "mailto:%E2%96%88..." not raw blocks.
                masked = quote(masked, safe=":/?#@!$&'()*+,;=%-._~")
            el.set(key, masked)
            _merge_counts(counts, part)
    for comment_node in _iter_xml_comments(root):
        value = comment_node.text or ""
        if not value:
            continue
        masked, part = _apply_spans(value, spans_for(value))
        if part:
            try:
                comment_node.text = masked
            except ValueError:
                # XML comments forbid '--' and trailing '-'.
                safe = masked.replace("--", " ").rstrip("-")
                comment_node.text = safe
            _merge_counts(counts, part)
    return counts


def _xml_parser() -> Any:
    from lxml import etree

    # No entity expansion and no network: a part is data, never instructions.
    return etree.XMLParser(
        resolve_entities=False, no_network=True, huge_tree=True, remove_blank_text=False
    )


def _parse_part(data: bytes) -> Any:
    from lxml import etree

    try:
        return etree.fromstring(data, _xml_parser())
    except Exception:  # noqa: BLE001 — not XML (or not well-formed): a raw part
        return None


def _serialize_part(root: Any) -> bytes:
    from lxml import etree

    tree = root.getroottree()
    standalone = tree.docinfo.standalone
    kwargs: dict[str, Any] = {"xml_declaration": True, "encoding": "UTF-8"}
    if standalone is not None:
        kwargs["standalone"] = standalone
    return etree.tostring(tree, **kwargs)


def _is_embedded(name: str) -> bool:
    return "/embeddings/" in f"/{name.lower()}"


def _is_picture(name: str) -> bool:
    return "/media/" in f"/{name.lower()}"


def _is_thumbnail(name: str) -> bool:
    """The preview picture Office saves (PowerPoint: a picture of slide 1)."""
    return name.lower().startswith("docprops/thumbnail.")


def _drop_thumbnails(entries: list[list[Any]]) -> None:
    """Remove the preview picture, its package relationship and its content
    type: it is a picture of the ORIGINAL first page, values included, and
    Office makes a new one on the next save. *entries* are
    ``[info, data, root, changed]``."""
    names = {e[0].filename.lower() for e in entries if _is_thumbnail(e[0].filename)}
    if not names:
        return
    entries[:] = [e for e in entries if e[0].filename.lower() not in names]
    for entry in entries:
        info, root = entry[0], entry[2]
        if root is None:
            continue
        fname = info.filename.lower()
        if fname == "_rels/.rels":
            doomed = [
                el for el in root
                if (el.get("Target") or "").lstrip("/").lower() in names
            ]
        elif fname == "[content_types].xml":
            doomed = [
                el for el in root
                if (el.get("PartName") or "").lstrip("/").lower() in names
            ]
        else:
            continue
        for el in doomed:
            root.remove(el)
        if doomed:
            entry[3] = True


def _part_label(name: str) -> str:
    """Plain words for where in the file a part is."""
    n = name.lower()
    tail = n.rsplit("/", 1)[-1]
    if n == "[zip-comment]":
        return "the file's zip comment"
    if _is_embedded(n):
        return "an embedded file"
    if _is_binary_container_path(n):
        return "an embedded control or macro"
    if _is_picture(n):
        return "a picture"
    if _is_thumbnail(n):
        return "the file's preview picture"
    if n.endswith(".rels"):
        return "a link"
    if n.startswith("docprops/"):
        return "the document properties"
    if n.startswith("customxml/"):
        return "the document's stored form data"
    if "/charts/" in n or "/diagrams/" in n:
        return "a chart or diagram"
    if n == "word/document.xml":
        return "the document body"
    if tail.startswith("header"):
        return "a header"
    if tail.startswith("footer"):
        return "a footer"
    if tail.startswith("footnotes"):
        return "the footnotes"
    if tail.startswith("endnotes"):
        return "the endnotes"
    if "comment" in tail:
        return "the comments"
    if n.startswith("ppt/notesslides/"):
        return "the speaker notes"
    if n.startswith("ppt/slides/slide"):
        digits = "".join(c for c in tail if c.isdigit())
        return f"slide {digits}" if digits else "a slide"
    if n == "xl/sharedstrings.xml":
        return "the worksheet text"
    if n.startswith("xl/worksheets/"):
        return "a worksheet"
    if n.startswith("xl/tables/"):
        return "a table"
    if n.startswith("xl/threadedcomments/"):
        return "the comments"
    if n.startswith("xl/persons/"):
        return "the document properties"
    if n == "xl/workbook.xml":
        return "the workbook structure"
    if n.startswith(("xl/pivotcache/", "xl/pivottables/")):
        return "a pivot table"
    if n.startswith(("xl/slicers/", "xl/slicercaches/")):
        return "a slicer"
    if n.startswith(("xl/timelines/", "xl/timelinecaches/")):
        return "a timeline"
    if n.startswith("xl/externallinks/"):
        return "an external link"
    if n == "xl/connections.xml":
        return "a data connection"
    if n.startswith("xl/querytables/"):
        return "a query table"
    if n.startswith("xl/richdata/"):
        return "rich cell data"
    if n == "word/settings.xml":
        return "the document settings"
    return "another part of the file"


def _xml_texts(root: Any, part_name: str = "") -> tuple[list[str], list[str]]:
    """Every piece of text a part holds, as the read-back sees it: each
    paragraph's streams joined, every element's own text (including the ones
    never rewritten), and the text-bearing attributes. Returns ``(text,
    guarded)``: the second list is encoded binary (``w:binData``, ``vt:blob``)
    and structural text that is never rewritten (``false``, ``left``, a chart
    formula), searched only for values long enough not to turn up there by
    chance — a two-letter name is in ``false``, and refusing every file over
    it would make short names impossible to redact."""
    from lxml import etree

    out: list[str] = []
    encoded: list[str] = []
    paragraphs, standalone, attrs = _xml_layout(root, part_name)
    for segs in paragraphs:
        out.append("".join(s.text for s in segs))
    for el in standalone:
        local = etree.QName(el).localname
        if local in _ENCODED_LOCAL:
            encoded.append(el.text)
        elif _standalone_rewritable(el, part_name) or _is_unknown_xml_el(el, part_name):
            out.append(el.text)
        else:
            encoded.append(el.text)
    out.extend(el.get(key) or "" for el, key in attrs)
    low_part = (part_name or "").lower()
    if low_part != "[content_types].xml" and not low_part.endswith(".rels"):
        attr_seen = {(id(el), k) for el, k in attrs}
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            if _is_unknown_xml_el(el, part_name):
                for ak, av in el.attrib.items():
                    if (id(el), ak) not in attr_seen and _is_custom_xml_data_attr(ak) and av:
                        out.append(av)
            elif low_part.startswith("customxml/"):
                for ak, av in el.attrib.items():
                    if (id(el), ak) not in attr_seen and _is_custom_xml_data_attr(ak) and av:
                        encoded.append(av)
    for comment_node in _iter_xml_comments(root):
        if comment_node.text and comment_node.text.strip():
            out.append(comment_node.text)
    for el in root.iter():
        if isinstance(el.tag, str):
            joined = _comment_split_text(el).strip()
            if joined:
                out.append(joined)
    return out, encoded


def _embedded_zip_truncated_parts(path: Path) -> list[str]:
    """Return embedded archive part names inside *path* whose contents could not
    be completely inspected within recursion-depth, entry-count, or byte-budget
    safety limits (or that failed to parse as a readable ZIP, C13-B1)."""
    import zipfile

    from .readers import _check_ooxml_unpacked_size

    _check_ooxml_unpacked_size(path, path.suffix.lstrip(".").upper() or "OFFICE")
    truncated_parts: list[str] = []
    zip_budget = [_MAX_XLSX_TOTAL_BYTES]
    with zipfile.ZipFile(str(path)) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename
            low = name.lower()
            if low.endswith(_XML_PART_SUFFIXES):
                continue
            data = _read_xlsx_zip_member(zf, info, budget=zip_budget)
            if not data:
                continue
            if data[:4] in _ZIP_LOCAL_MAGICS or (_is_embedded(low) and data[:2] == b"PK"):
                state: dict[str, bool] = {"truncated": False}
                _embedded_zip_scan_texts(data, depth=0, _state=state)
                if state["truncated"]:
                    truncated_parts.append(name)
            elif data[:8] == _OLE2_MAGIC:
                state = {"truncated": False}
                _ole2_embedded_texts(data, for_scan=False, depth=0, _state=state)
                if state["truncated"]:
                    truncated_parts.append(name)
            elif data.lstrip()[:5] == b"%PDF-":
                state = {"truncated": False}
                try:
                    from . import pdf_redact as _pdf_redact

                    _pdf_redact._pdf_bytes_texts(data, for_scan=False, _depth=0, _state=state)
                except Exception:  # noqa: BLE001
                    state["truncated"] = True
                if state["truncated"]:
                    truncated_parts.append(name)
            elif (_is_binary_container_path(low) or _is_embedded(low)) and len(data) > 2_000_000:
                truncated_parts.append(name)
    return truncated_parts


def _zip_survivors(
    data_or_path: Any,
    needles: list[str],
    depth: int = 0,
    _budget: list[int] | None = None,
    _state: dict[str, bool] | None = None,
) -> list[tuple[str, str]]:
    """``(value, part name)`` for each value still found in an Office zip —
    over the XML of every part, ZIP archive and member comments, embedded PDFs,
    the raw bytes of every other part, and recursively into embedded Office
    archives (bounded in depth, entry count, and decompressed bytes, C13-B1)."""
    import io
    import zipfile

    found: list[tuple[str, str]] = []
    if not needles:
        return found
    if _budget is None and depth > 0:
        _budget = [_MAX_EMBEDDED_ZIP_TOTAL_BYTES]
    if depth == 0 and not isinstance(data_or_path, bytes):
        from .readers import _check_ooxml_unpacked_size

        p_check = Path(data_or_path)
        _check_ooxml_unpacked_size(p_check, p_check.suffix.lstrip(".").upper() or "OFFICE")
    top_budget = [_MAX_XLSX_TOTAL_BYTES]
    src = io.BytesIO(data_or_path) if isinstance(data_or_path, bytes) else str(data_or_path)
    with zipfile.ZipFile(src) as zf:
        if zf.comment:
            zc_low = zf.comment.decode("utf-8", errors="replace").lower()
            for v in needles:
                if v in zc_low:
                    found.append((v, "[zip-comment]"))
        for idx, info in enumerate(zf.infolist()):
            if depth > 0 and (
                idx >= _MAX_EMBEDDED_ZIP_ENTRIES
                or (_budget is not None and _budget[0] <= 0)
            ):
                if _state is not None:
                    _state["truncated"] = True
                break
            name = info.filename
            if depth > 0 and name:
                name_low = name.lower()
                for v in needles:
                    if v in name_low:
                        found.append((v, name))
            if info.comment:
                ic_low = info.comment.decode("utf-8", errors="replace").lower()
                for v in needles:
                    if v in ic_low:
                        found.append((v, name))
            if info.is_dir():
                continue
            if depth > 0 and _budget is not None:
                rem = _budget[0]
                try:
                    with zf.open(info) as zfh:
                        data = zfh.read(rem + 1)
                except Exception:  # noqa: BLE001
                    if _state is not None:
                        _state["truncated"] = True
                    continue
                if len(data) > rem:
                    _budget[0] = 0
                    if _state is not None:
                        _state["truncated"] = True
                    data = data[:rem]
                else:
                    _budget[0] -= len(data)
            else:
                data = _read_xlsx_zip_member(zf, info, budget=top_budget)
            hay: list[str] = []
            coded: list[str] = []
            low_name = name.lower()
            root = _parse_part(data) if low_name.endswith(_XML_PART_SUFFIXES) else None
            if root is not None:
                if low_name.startswith("xl/worksheets/") and not low_name.endswith(".rels"):
                    hay = [h.lower() for h in _xlsx_worksheet_texts(root)]
                    coded = []
                elif low_name.startswith("xl/"):
                    plain, enc = _xlsx_part_texts(root, name)
                    hay = [h.lower() for h in plain]
                    coded = [h.lower() for h in enc]
                else:
                    plain, enc = _xml_texts(root, name)
                    hay = [h.lower() for h in plain]
                    coded = [h.lower() for h in enc]
            elif data[:2] == b"PK":
                if depth >= _MAX_EMBEDDED_ZIP_DEPTH:
                    if _state is not None and (
                        data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
                        or b"\x00" in data
                    ):
                        _state["truncated"] = True
                else:
                    sub_budget = _budget if _budget is not None else [_MAX_EMBEDDED_ZIP_TOTAL_BYTES]
                    try:
                        for v, _inner in _zip_survivors(
                            data, needles, depth + 1, _budget=sub_budget, _state=_state
                        ):
                            found.append((v, name))
                        continue
                    except zipfile.BadZipFile:
                        if _state is not None and (
                            data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
                            and (b"\x00" in data or len(data) > 2_000_000)
                        ):
                            _state["truncated"] = True
                        # Not actually a valid zip: fall through to raw-byte check
                    except Exception:  # noqa: BLE001 — an unreadable embedded zip
                        if _state is not None:
                            _state["truncated"] = True
                        continue
            elif data.lstrip()[:5] == b"%PDF-" and depth < _MAX_EMBEDDED_ZIP_DEPTH:
                # C10-B1: embedded FlateDecode/text PDFs inside Office archives.
                pdf_hay: list[str] = []
                try:
                    from . import pdf_redact as _pdf_redact

                    pdf_hay = [
                        " ".join(piece.split()).lower()
                        for piece in _pdf_redact._pdf_bytes_texts(
                            data, for_scan=False, _depth=depth, _state=_state
                        )
                        if piece
                    ]
                except Exception:  # noqa: BLE001
                    pdf_hay = []
                    if _state is not None:
                        _state["truncated"] = True
                raw = data.lower()
                for v in needles:
                    nv = " ".join(v.split()).lower()
                    if any(v in h or (nv and nv in h) for h in pdf_hay) or (
                        len(v) >= _RAW_MIN_LEN
                        and (v.encode("utf-8") in raw or v.encode("utf-16-le") in raw)
                    ):
                        found.append((v, name))
                continue
            elif data[:8] == _OLE2_MAGIC:
                # C14-B1: embedded OLE2/CFBF packages (*/embeddings/oleObject*.bin).
                sub_budget = _budget if _budget is not None else [_MAX_EMBEDDED_ZIP_TOTAL_BYTES]
                ole_hay = [
                    " ".join(piece.split()).lower()
                    for piece in _ole2_embedded_texts(
                        data,
                        for_scan=False,
                        depth=depth,
                        _budget=sub_budget,
                        _state=_state,
                    )
                    if piece
                ]
                raw = data.lower()
                for v in needles:
                    nv = " ".join(v.split()).lower()
                    if any(v in h or (nv and nv in h) for h in ole_hay) or (
                        len(v) >= _RAW_MIN_LEN
                        and (v.encode("utf-8") in raw or v.encode("utf-16-le") in raw)
                    ):
                        found.append((v, name))
                continue
            if root is None:
                # A picture, a font or an embedded object, as bytes. Short
                # values are skipped on binary parts: a 2-letter name turns up
                # by chance in any compressed picture, which would refuse every
                # file. Plain-text embeddings are checked for all needle lengths.
                raw = data.lower()
                is_text_emb = (
                    (
                        _is_embedded(low_name)
                        or _is_binary_container_path(low_name)
                        or (depth > 0 and not _is_picture(low_name))
                    )
                    and b"\x00" not in data
                )
                for v in needles:
                    if not is_text_emb and len(v) < _RAW_MIN_LEN:
                        continue
                    if v.encode("utf-8") in raw or (
                        not is_text_emb and v.encode("utf-16-le") in raw
                    ):
                        found.append((v, name))
                continue
            for v in needles:
                if any(v in h for h in hay) or (
                    len(v) >= _RAW_MIN_LEN and any(v in h for h in coded)
                ):
                    found.append((v, name))
    return found


def _redact_office(
    src: Path,
    dst: Path,
    spans_for: Callable[[str], list[_Span]],
    *,
    confirmed: list[str] | None,
) -> tuple[dict[str, int], str]:
    """Redact a .docx or .pptx over EVERY part of the file, then read the
    written file back and refuse (ValueError, no file left) if any value it
    was asked to remove is still there. Returns ``(counts, note)``."""
    import shutil
    import zipfile

    from .readers import _guard_office_encrypted

    _guard_office_encrypted(src)  # a password-protected file says so plainly

    def style_black(repl: str) -> bool:
        return bool(repl) and set(repl) == {"█"}
    kind = "Word" if src.suffix.lower() == ".docx" else "PowerPoint"

    # Every value a span removed, with what replaced it — the read-back list.
    removed: dict[str, tuple[str, str]] = {}

    def recording(text: str) -> list[_Span]:
        spans = spans_for(text)
        for s, e, cat, repl in spans:
            if e > s:
                removed.setdefault(text[s:e].lower(), (cat, repl))
        return spans

    from .readers import _check_ooxml_unpacked_size

    _check_ooxml_unpacked_size(src, src.suffix.lstrip(".").upper() or "OFFICE")
    counts: dict[str, int] = {}
    pictures = embedded = 0
    # [info, data, parsed root or None, changed, entry_comment]
    entries: list[list[Any]] = []
    zip_budget = [_MAX_XLSX_TOTAL_BYTES]
    try:
        with zipfile.ZipFile(str(src)) as zin:
            for info in zin.infolist():
                data = _read_xlsx_zip_member(zin, info, budget=zip_budget)
                root = None
                changed = False
                entry_comment, c_part = _scrub_zip_comment(info.comment, recording)
                if c_part:
                    _merge_counts(counts, c_part)
                if info.filename.lower().endswith(_XML_PART_SUFFIXES):
                    root = _parse_part(data)
                    if root is not None:
                        part = _rewrite_xml(root, recording, info.filename)
                        if part:
                            _merge_counts(counts, part)
                            changed = True
                elif (
                    not info.is_dir()
                    and confirmed is None
                    and data
                ):
                    bin_texts = _non_xml_part_scan_texts(info.filename, data)
                    if bin_texts:
                        recording("\n".join(bin_texts))
                entries.append([info, data, root, changed, entry_comment])
            comment, zc_part = _scrub_zip_comment(zin.comment, recording)
            if zc_part:
                _merge_counts(counts, zc_part)
    except zipfile.BadZipFile as exc:
        raise ValueError(f"this is not a readable {kind} file ({exc})") from exc

    if counts and confirmed is None and removed:
        # SECOND, LITERAL PASS (auto-detect only). The patterns found a value
        # where its label made it one ("SSN: 123456789"); the same digits
        # elsewhere, unlabelled, are the same value and are removed too —
        # as the PDF path does — rather than refused by the read-back as a
        # value that "could not be taken out".
        labels = [r.lower() for _c, r in removed.values()]
        literal_values = [v for v in removed if not any(v in lab for lab in labels)]
        literal_values.sort(key=len, reverse=True)

        def literal(text: str) -> list[_Span]:
            spans = find_pii_spans(text, only_terms=literal_values)
            out: list[_Span] = []
            for s_, e_, cat in spans:
                rec_cat, repl = removed.get(text[s_:e_].lower(), (cat, ""))
                if style_black(repl):
                    repl = "█" * (e_ - s_)
                out.append((s_, e_, rec_cat, repl))
            return out

        comment, zc_lit = _scrub_zip_comment(comment, literal)
        if zc_lit:
            _merge_counts(counts, zc_lit)
        for entry in entries:
            if entry[2] is not None:
                part = _rewrite_xml(entry[2], literal, entry[0].filename)
                if part:
                    _merge_counts(counts, part)
                    entry[3] = True
            ec, ec_lit = _scrub_zip_comment(entry[4], literal)
            if ec_lit:
                entry[4] = ec
                _merge_counts(counts, ec_lit)

    if counts:
        # The preview picture shows the ORIGINAL first page.
        _drop_thumbnails(entries)
    for entry in entries:
        name = entry[0].filename
        if entry[0].is_dir():
            continue
        if _is_embedded(name):
            embedded += 1
        elif _is_picture(name) or _is_thumbnail(name):
            pictures += 1

    try:
        if counts:
            with zipfile.ZipFile(str(dst), "w") as zout:
                zout.comment = comment
                for info, data, root, changed, entry_comment in entries:
                    if changed:
                        data = _serialize_part(root)
                    copy = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                    copy.compress_type = info.compress_type
                    copy.external_attr = info.external_attr
                    copy.create_system = info.create_system
                    copy.comment = entry_comment
                    zout.writestr(copy, data)
        else:
            # Nothing was changed: the copy is the original file itself, never
            # a re-save through a library that drops what it does not model.
            shutil.copyfile(src, dst)
    except Exception:
        dst.unlink(missing_ok=True)
        raise

    # C13-B2: fail-closed auto-detect verification across every remaining XML
    # and embedded part of *dst* (mirroring _redact_xlsx) so uneditable XML or
    # embedded archives carrying auto-detectable PII never pass clean.
    verify_removed = dict(removed)
    if confirmed is None:
        leftover_aux = _office_aux_scan_text(dst, "")
        if leftover_aux:
            emitted_labels = [r.lower() for _c, r in removed.values() if r]
            for s, e, cat, repl in spans_for(leftover_aux):
                if e <= s:
                    continue
                val_low = leftover_aux[s:e].lower()
                if any(val_low in lab for lab in emitted_labels):
                    continue
                verify_removed.setdefault(val_low, (cat, repl))

    _check_office_output(src, dst, verify_removed, confirmed, kind)

    extra = ""
    if pictures or embedded:
        bits = []
        if pictures:
            bits.append(f"{pictures} picture{'s' if pictures != 1 else ''}")
        if embedded:
            bits.append(f"{embedded} embedded file{'s' if embedded != 1 else ''}")
        extra = (
            f" It also holds {' and '.join(bits)}, which are not read or "
            "redacted here: look at them before sharing."
        )
    if not counts:
        return counts, (
            "nothing was found to remove, so the copy is identical to the "
            "original, byte for byte." + extra
        )
    return counts, (
        "redacted throughout the file, including notes, comments and the "
        "document's properties, and the copy was read back to confirm the "
        "removed values are gone." + extra
    )


def _check_office_output(
    src: Path,
    dst: Path,
    removed: dict[str, tuple[str, str]],
    confirmed: list[str] | None,
    kind: str,
) -> None:
    """THE READ-BACK. Re-read *dst* with the scan's own reader and over every
    part; if a value that was removed — or that the user confirmed — is still
    there, delete *dst* and refuse in words."""
    from .readers import extract_text

    # C13-B1: fail closed whenever an embedded ZIP archive exceeds recursion,
    # entry-count, or decompressed byte limits (or is unreadable), even when
    # auto-detect found nothing in the truncated prefix.
    try:
        truncated_zips = _embedded_zip_truncated_parts(dst)
    except Exception as exc:  # noqa: BLE001 — unread is not verified
        dst.unlink(missing_ok=True)
        raise ValueError(
            f"the redacted {kind} copy could not be read back to check it, so it "
            f"was not kept. The original is unchanged. ({type(exc).__name__}: {exc})"
        ) from exc
    if truncated_zips:
        dst.unlink(missing_ok=True)
        raise ValueError(
            f"an embedded archive in this {kind} file could not be fully inspected "
            "(it exceeds safety limits or is unreadable), so no redacted copy was "
            "kept. The original is unchanged."
        )

    needles: dict[str, str] = {v: cat for v, (cat, _r) in removed.items()}
    for term in confirmed or []:
        t = (term or "").strip()
        if len(t) >= 2:  # find_pii_spans ignores shorter terms too
            needles.setdefault(t.lower(), _categorize_term(t))
    # A value inside the label put in its place ("ssn" in "[SSN]") cannot be
    # told apart from the label, so it is not looked for.
    labels = [r.lower() for _c, r in removed.values()]
    needles = {v: c for v, c in needles.items() if not any(v in lab for lab in labels)}
    if not needles:
        return

    where: list[str] = []
    zip_state: dict[str, bool] = {"truncated": False}
    try:
        text = extract_text(dst).lower()
        survivors = {v for v in needles if v in text}
        if survivors:
            where.append("the document text")
        for v, name in _zip_survivors(dst, list(needles), _state=zip_state):
            survivors.add(v)
            label = _part_label(name)
            if label not in where:
                where.append(label)
    except Exception as exc:  # noqa: BLE001 — unread is not verified
        dst.unlink(missing_ok=True)
        raise ValueError(
            f"the redacted {kind} copy could not be read back to check it, so it "
            f"was not kept. The original is unchanged. ({type(exc).__name__}: {exc})"
        ) from exc
    if zip_state["truncated"] and not survivors:
        dst.unlink(missing_ok=True)
        raise ValueError(
            f"an embedded archive in this {kind} file could not be fully inspected "
            "(it exceeds safety limits or is unreadable), so no redacted copy was "
            "kept. The original is unchanged."
        )
    if not survivors:
        return
    dst.unlink(missing_ok=True)
    cats = sorted({_SCAN_LABELS.get(needles[v], "REDACTED") for v in survivors})
    raise ValueError(
        f"{len(survivors)} value(s) you asked to remove ({', '.join(cats)}) are "
        f"still in the copy, in {', '.join(where)}, where they could not be "
        "taken out, so no redacted copy was kept. The original is unchanged."
    )


_XLSX_PROP_ATTRS = (
    "creator",
    "title",
    "description",
    "subject",
    "identifier",
    "language",
    "lastModifiedBy",
    "category",
    "contentStatus",
    "keywords",
    "revision",
    "version",
)
_XLSX_HF_NAMES = (
    "oddHeader",
    "oddFooter",
    "evenHeader",
    "evenFooter",
    "firstHeader",
    "firstFooter",
)


_XLSX_RICH_CONTAINERS = frozenset({"si", "text", "is", "rph"})
_XLSX_PLAIN_TEXT_TAGS = frozenset({"t", "author", "text", "definedname", "comment", "lpwstr", "lpstr", "bstr"})
_XLSX_PLAIN_ATTRS: dict[str, tuple[str, ...]] = {
    "sheet": ("name",),
    "definedname": ("name", "refersto"),
    "tablecolumn": ("name", "totalsrowlabel"),
    "table": ("name", "displayname"),
    "person": ("displayname", "userid", "providerid"),
    "threadedcomment": ("personid",),
    "comment": ("author",),
    "property": ("name",),
    "sheetname": ("val",),
    "hyperlink": ("location", "display", "tooltip"),
    "datavalidation": ("prompt", "prompttitle", "error", "errortitle"),
    # C9-B1: PivotCache / PivotTable string items and metadata attributes.
    "s": ("v",),
    "pivotcachedefinition": ("refreshedby",),
    "worksheetsource": ("sheet", "name"),
    "cachefield": ("name", "caption", "formula"),
    "pivottabledefinition": ("name", "datacaption", "rowheadercaption", "colheadercaption"),
    "pivotfield": ("name",),
    "datafield": ("name",),
    "pagefield": ("name",),
    "item": ("n",),
    # C11-B1: Slicer / SlicerCache / Timeline / TimelineCache metadata & cached items.
    "slicercachedefinition": ("name", "sourcename"),
    "slicer": ("name", "caption", "cache"),
    "i": ("n", "c"),
    "level": ("uniquename", "sourcecaption"),
    "timeline": ("name", "caption", "cache"),
    "timelinecachedefinition": ("name", "sourcename"),
    # C12-B2: connection, queryTable, and richData metadata (scanned, scrubbed,
    # and verified on read-back).
    "connection": ("name", "description", "ssoid", "odcfile", "sourcefile"),
    "dbpr": ("connection", "command"),
    "olappr": ("connection",),
    "webpr": ("url", "post", "editpage", "tables"),
    "textpr": ("sourcefile",),
    "parameter": ("name", "prompt", "cell"),
    "querytable": ("name",),
    "querytablefield": ("name",),
    "k": ("n",),
}
_XLSX_CONN_QT_ATTR_LOCALS = frozenset({
    "connection",
    "dbpr",
    "olappr",
    "webpr",
    "textpr",
    "parameter",
    "querytable",
    "querytablefield",
})
_XLSX_RICHDATA_ATTR_LOCALS = frozenset({"k"})
_XLSX_PIVOT_ATTR_LOCALS = frozenset({
    "s",
    "pivotcachedefinition",
    "worksheetsource",
    "cachefield",
    "pivottabledefinition",
    "pivotfield",
    "datafield",
    "pagefield",
    "item",
})
_XLSX_SLICER_TIMELINE_PREFIXES = (
    "xl/slicers/",
    "xl/slicercaches/",
    "xl/timelines/",
    "xl/timelinecaches/",
)
_XLSX_SLICER_TIMELINE_ATTR_LOCALS = frozenset({
    "slicercachedefinition",
    "slicer",
    "i",
    "level",
    "timeline",
    "timelinecachedefinition",
})
_XML_STRUCT_ATTR_NS = (
    "{http://www.w3.org/2000/xmlns/}",
    "{http://www.w3.org/XML/1998/namespace}",
    "{http://www.w3.org/2001/XMLSchema-instance}",
)


def _is_custom_xml_data_attr(attr_key: str) -> bool:
    """True for user/schema data attributes in ``customXml/item*.xml`` (excluding
    structural ``xmlns`` / ``xml:*`` / ``xsi:*`` attributes, C9-B1)."""
    if not attr_key:
        return False
    if attr_key.startswith(_XML_STRUCT_ATTR_NS):
        return False
    low = attr_key.lower()
    if low == "xmlns" or low.startswith(("xmlns:", "xml:", "xsi:")):
        return False
    return True


def _xlsx_joined_runs(el: Any) -> str:
    """Concatenate descendant ``<t>`` run text inside a SpreadsheetML rich-text
    container (``<si>``, ``<text>``, ``<is>``, ``<rPh>``) so split-run PII
    such as ``<r><t>123-</t></r><r><t>45-6789</t></r>`` is seen whole."""
    from lxml import etree

    chunks: list[str] = []
    for desc in el.iter():
        if isinstance(desc.tag, str) and etree.QName(desc).localname.lower() == "t":
            if desc.text:
                chunks.append(desc.text)
    return "".join(chunks)


#: Text-carrying segments inside Excel formulas (C7-B5):
#: 1. double-quoted string literals (``"..."`` with ``""`` escapes),
#: 2. single-quoted sheet/external references (``'...'`` with ``''`` escapes),
#: 3. bracketed external workbook filenames (``[...]``).
#: Unquoted Excel function names (``SUM``, ``DAY``, ``MAX``, ...), cell
#: coordinates (``C1:C100``), and numeric constants are intentionally excluded
#: so calculation formulas are never corrupted by redacting a numeric/name term.
_XLSX_FORMULA_TEXT_RE = re.compile(r'"(?:""|[^"])*"|\'(?:\'\'|[^\'])*\'|\[[^\]]+\]')


def _xlsx_formula_segment_texts(expr: str) -> list[str]:
    """Extract unescaped text from text-carrying segments of an Excel formula."""
    out: list[str] = []
    for m in _XLSX_FORMULA_TEXT_RE.finditer(expr or ""):
        seg = m.group(0)
        if seg.startswith('"'):
            inner = seg[1:-1].replace('""', '"')
        elif seg.startswith("'"):
            inner = seg[1:-1].replace("''", "'")
        else:
            inner = seg[1:-1]
        if inner and inner.strip():
            out.append(inner)
    return out


def _xlsx_worksheet_texts(
    root: Any, *, renamed_old: set[str] | None = None
) -> list[str]:
    """Text in a worksheet XML part for read-back verification (C7-B5).

    Includes text-carrying segments inside formula expressions (``<f>``:
    double-quoted string literals, single-quoted sheet/external refs, and
    bracketed external workbook filenames, plus any surviving renamed sheet
    name) and cached formula results (``<v>`` inside formula cells or
    ``t="str"`` / ``t="inlineStr"`` cells) so PII in formula string literals or
    stale cached ``<v>`` values never passes read-back undetected, while pure
    calculation syntax (function names, cell coordinates, numeric constants) is
    never false-flagged.
    """
    from lxml import etree

    out: list[str] = []
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = etree.QName(el).localname.lower()
        if local == "f":
            if el.text and el.text.strip():
                out.extend(_xlsx_formula_segment_texts(el.text))
                if renamed_old:
                    low_f = el.text.lower()
                    if any(old_name in low_f for old_name in renamed_old):
                        out.append(el.text)
            continue
        if local in ("formula1", "formula2"):
            if el.text and el.text.strip():
                segs = _xlsx_formula_segment_texts(el.text)
                if segs:
                    out.extend(segs)
                elif not el.text.strip().startswith("="):
                    out.append(el.text)
                if renamed_old:
                    low_f = el.text.lower()
                    if any(old_name in low_f for old_name in renamed_old):
                        out.append(el.text)
            continue
        if local == "v":
            parent = el.getparent()
            if parent is not None and isinstance(parent.tag, str) and etree.QName(parent).localname.lower() == "c":
                has_formula = any(
                    isinstance(ch.tag, str) and etree.QName(ch).localname.lower() == "f"
                    for ch in parent
                )
                cell_type = parent.get("t") or ""
                if cell_type == "s":
                    continue
                if not has_formula and cell_type not in ("inlineStr", "str"):
                    continue
        if local in _XLSX_RICH_CONTAINERS:
            joined = _xlsx_joined_runs(el)
            if joined:
                out.append(joined)
        if el.text and el.text.strip():
            out.append(el.text)
        seen_attr: set[str] = set()
        for key in _text_attr_keys(el):
            val = el.get(key) or ""
            if val:
                out.append(val)
                seen_attr.add(key)
        for attr_key in _XLSX_PLAIN_ATTRS.get(local, ()):
            for raw_k, raw_v in el.attrib.items():
                if raw_k not in seen_attr and raw_k.rsplit("}", 1)[-1].lower() == attr_key and raw_v:
                    out.append(raw_v)
                    seen_attr.add(raw_k)
    for comment_node in _iter_xml_comments(root):
        if comment_node.text and comment_node.text.strip():
            out.append(comment_node.text)
    return out


def _xlsx_part_texts(root: Any, part_name: str) -> tuple[list[str], list[str]]:
    """Extract ``(plain, coded)`` text from a non-worksheet XML part of an
    ``.xlsx`` workbook.

    Unlike :func:`_xml_texts` (designed for Word/PowerPoint), SpreadsheetML
    text elements (``<t>``, ``<author>``, ``<text>``, ``<definedName>``),
    joined rich-text containers (``<si>``, ``<text>``, ``<is>``), and
    SpreadsheetML name/identity attributes (``sheet/@name``,
    ``tableColumn/@name``, ``table/@name``, ``table/@displayName``,
    ``person/@displayName``, ``person/@userId``, ``definedName/@name``) go
    directly into ``plain`` so even short (<6-char) confirmed terms and
    split-run values are verified honestly on read-back.
    """
    from lxml import etree

    plain, coded = _xml_texts(root, part_name)
    low_part = part_name.lower()
    is_ext_link = low_part.startswith("xl/externallinks/")
    is_rich_data = low_part.startswith("xl/richdata/")
    is_custom_item = low_part.startswith("customxml/item") and not low_part.startswith(
        "customxml/itemprops"
    )
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = etree.QName(el).localname.lower()
        if local in _XLSX_RICH_CONTAINERS:
            joined = _xlsx_joined_runs(el)
            if joined:
                plain.append(joined)
        if local in _XLSX_PLAIN_TEXT_TAGS and el.text and el.text.strip():
            plain.append(el.text)
        if (is_ext_link or is_rich_data) and local == "v" and el.text and el.text.strip():
            plain.append(el.text)
        for attr_key in _XLSX_PLAIN_ATTRS.get(local, ()):
            for raw_k, raw_v in el.attrib.items():
                if raw_k.rsplit("}", 1)[-1].lower() == attr_key and raw_v:
                    plain.append(raw_v)
        if is_custom_item:
            for raw_k, raw_v in el.attrib.items():
                if _is_custom_xml_data_attr(raw_k) and raw_v:
                    plain.append(raw_v)
    return plain, coded


def _check_xlsx_output(
    dst: Path,
    removed: dict[str, tuple[str, str]],
    confirmed: list[str] | None,
    *,
    renamed_old: Iterable[str] | None = None,
) -> None:
    """THE READ-BACK for ``.xlsx``: inspect every non-formula XML part of *dst*
    (shared strings, comments, threaded comments, tables, persons,
    headers/footers, workbook properties/structure, charts, drawings, custom
    XML). If any removed or confirmed value survives, delete *dst* and refuse
    in plain words (matching :func:`_check_office_output`)."""
    import zipfile

    # C13-B1: fail closed whenever an embedded ZIP archive exceeds recursion,
    # entry-count, or decompressed byte limits (or is unreadable), even when
    # auto-detect found nothing in the truncated prefix.
    try:
        truncated_zips = _embedded_zip_truncated_parts(dst)
    except Exception as exc:  # noqa: BLE001 — unread is not verified
        dst.unlink(missing_ok=True)
        raise ValueError(
            "the redacted Excel copy could not be read back to check it, so it "
            f"was not kept. The original is unchanged. ({type(exc).__name__}: {exc})"
        ) from exc
    if truncated_zips:
        dst.unlink(missing_ok=True)
        raise ValueError(
            "an embedded archive in this Excel file could not be fully inspected "
            "(it exceeds safety limits or is unreadable), so no redacted copy was "
            "kept. The original is unchanged."
        )

    renamed_old_set = {r.lower() for r in (renamed_old or ()) if r}
    needles: dict[str, str] = {v: cat for v, (cat, _r) in removed.items()}
    for term in confirmed or []:
        t = (term or "").strip()
        if len(t) >= 2:
            needles.setdefault(t.lower(), _categorize_term(t))
    labels = [r.lower() for _c, r in removed.values()]
    needles = {v: c for v, c in needles.items() if not any(v in lab for lab in labels)}
    if not needles:
        return

    survivors: set[str] = set()
    where: list[str] = []
    zip_state: dict[str, bool] = {"truncated": False}
    try:
        with zipfile.ZipFile(str(dst)) as zf:
            if zf.comment:
                zc_low = zf.comment.decode("utf-8", errors="replace").lower()
                for v in needles:
                    if v in zc_low:
                        survivors.add(v)
                        label = _part_label("[zip-comment]")
                        if label not in where:
                            where.append(label)
            for info in zf.infolist():
                name = info.filename
                if info.comment:
                    ic_low = info.comment.decode("utf-8", errors="replace").lower()
                    for v in needles:
                        if v in ic_low:
                            survivors.add(v)
                            label = _part_label(name)
                            if label not in where:
                                where.append(label)
                if info.is_dir():
                    continue
                low = name.lower()
                if not low.endswith(_XML_PART_SUFFIXES):
                    # C9-B1 / C10-B1: mirror _check_office_output's non-XML and
                    # embedded-file (including embedded PDF) read-back so PII
                    # inside xl/embeddings/* fails closed.
                    data = zf.read(info)
                    if data[:2] == b"PK":
                        try:
                            for v, _inner in _zip_survivors(
                                data, list(needles), depth=1, _state=zip_state
                            ):
                                survivors.add(v)
                                label = _part_label(name)
                                if label not in where:
                                    where.append(label)
                            continue
                        except zipfile.BadZipFile:
                            if data[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08") and (
                                b"\x00" in data or len(data) > 2_000_000
                            ):
                                zip_state["truncated"] = True
                            # Not a valid zip: fall through to raw-byte check
                        except Exception:  # noqa: BLE001 — unreadable embedded zip
                            zip_state["truncated"] = True
                            continue
                    if data.lstrip()[:5] == b"%PDF-":
                        pdf_hay: list[str] = []
                        try:
                            from . import pdf_redact as _pdf_redact

                            pdf_hay = [
                                " ".join(piece.split()).lower()
                                for piece in _pdf_redact._pdf_bytes_texts(
                                    data, for_scan=False, _depth=0, _state=zip_state
                                )
                                if piece
                            ]
                        except Exception:  # noqa: BLE001
                            pdf_hay = []
                            zip_state["truncated"] = True
                        raw = data.lower()
                        for v in needles:
                            nv = " ".join(v.split()).lower()
                            if any(v in h or (nv and nv in h) for h in pdf_hay) or (
                                len(v) >= _RAW_MIN_LEN
                                and (v.encode("utf-8") in raw or v.encode("utf-16-le") in raw)
                            ):
                                survivors.add(v)
                                label = _part_label(name)
                                if label not in where:
                                    where.append(label)
                        continue
                    if data[:8] == _OLE2_MAGIC:
                        ole_hay = [
                            " ".join(piece.split()).lower()
                            for piece in _ole2_embedded_texts(
                                data, for_scan=False, depth=0, _state=zip_state
                            )
                            if piece
                        ]
                        raw = data.lower()
                        for v in needles:
                            nv = " ".join(v.split()).lower()
                            if any(v in h or (nv and nv in h) for h in ole_hay) or (
                                len(v) >= _RAW_MIN_LEN
                                and (v.encode("utf-8") in raw or v.encode("utf-16-le") in raw)
                            ):
                                survivors.add(v)
                                label = _part_label(name)
                                if label not in where:
                                    where.append(label)
                        continue
                    raw = data.lower()
                    is_text_emb = (
                        _is_embedded(low) or _is_binary_container_path(low)
                    ) and b"\x00" not in data
                    for v in needles:
                        if not is_text_emb and len(v) < _RAW_MIN_LEN:
                            continue
                        if v.encode("utf-8") in raw or (
                            not is_text_emb and v.encode("utf-16-le") in raw
                        ):
                            survivors.add(v)
                            label = _part_label(name)
                            if label not in where:
                                where.append(label)
                    continue
                data = zf.read(info)
                root = _parse_part(data)
                if root is None:
                    continue
                if low.startswith("xl/worksheets/") and not low.endswith(".rels"):
                    hay = [
                        h.lower()
                        for h in _xlsx_worksheet_texts(
                            root, renamed_old=renamed_old_set
                        )
                    ]
                    coded: list[str] = []
                else:
                    plain, enc = _xlsx_part_texts(root, name)
                    hay = [h.lower() for h in plain]
                    coded = [h.lower() for h in enc]
                for v in needles:
                    if any(v in h for h in hay) or (
                        len(v) >= _RAW_MIN_LEN and any(v in h for h in coded)
                    ):
                        survivors.add(v)
                        label = _part_label(name)
                        if label not in where:
                            where.append(label)
    except Exception as exc:  # noqa: BLE001 — unread is not verified
        dst.unlink(missing_ok=True)
        raise ValueError(
            "the redacted Excel copy could not be read back to check it, so it "
            f"was not kept. The original is unchanged. ({type(exc).__name__}: {exc})"
        ) from exc
    if zip_state["truncated"] and not survivors:
        dst.unlink(missing_ok=True)
        raise ValueError(
            "an embedded archive in this Excel file could not be fully inspected "
            "(it exceeds safety limits or is unreadable), so no redacted copy was "
            "kept. The original is unchanged."
        )
    if not survivors:
        return
    dst.unlink(missing_ok=True)
    cats = sorted({_SCAN_LABELS.get(needles[v], "REDACTED") for v in survivors})
    raise ValueError(
        f"{len(survivors)} value(s) you asked to remove ({', '.join(cats)}) are "
        f"still in the copy, in {', '.join(where)}, where they could not be "
        "taken out, so no redacted copy was kept. The original is unchanged."
    )


#: C19-B14 (P1): Hard decompression ceilings for XLSX redaction against ZIP bombs.
_MAX_XLSX_ZIP_ENTRIES = 10_000
_MAX_XLSX_XML_MEMBER_BYTES = 10 * 1024 * 1024
_MAX_XLSX_BIN_MEMBER_BYTES = 20 * 1024 * 1024
_MAX_XLSX_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_XLSX_EXPANSION_RATIO = 100
_XLSX_RATIO_FLOOR_BYTES = 1 * 1024 * 1024
_XLSX_ZIP_CHUNK_BYTES = 64 * 1024


def _xlsx_member_cap(filename: str) -> int:
    low = (filename or "").lower()
    if low.endswith((".xml", ".rels", ".vml", ".txt", ".csv", ".json")):
        return _MAX_XLSX_XML_MEMBER_BYTES
    return _MAX_XLSX_BIN_MEMBER_BYTES


def _xlsx_ratio_exceeded(uncompressed: int, compressed: int) -> bool:
    if uncompressed <= _XLSX_RATIO_FLOOR_BYTES:
        return False
    return uncompressed > _MAX_XLSX_EXPANSION_RATIO * max(int(compressed or 0), 1)


def _guard_xlsx_zip_bomb(path: Path) -> None:
    """Stream-verify ACTUAL decompressed bytes of an XLSX archive in O(1) RAM
    before ``openpyxl.load_workbook`` or ZIP rewriting opens it (C19-B14)."""
    import zipfile
    import zlib

    try:
        zf = zipfile.ZipFile(str(path), "r")
    except zipfile.BadZipFile:
        return
    total = 0
    try:
        with zf:
            infos = zf.infolist()
            if len(infos) > _MAX_XLSX_ZIP_ENTRIES:
                raise ValueError(
                    f"spreadsheet archive has too many entries ({len(infos)} > {_MAX_XLSX_ZIP_ENTRIES})"
                )
            for info in infos:
                cap = _xlsx_member_cap(info.filename)
                hdr = int(info.file_size or 0)
                comp = int(info.compress_size or 0)
                if hdr < 0 or hdr > cap or _xlsx_ratio_exceeded(hdr, comp) or total + hdr > _MAX_XLSX_TOTAL_BYTES:
                    raise ValueError(
                        f"spreadsheet archive member {info.filename!r} exceeds safe decompression limits"
                    )
                if info.is_dir():
                    continue
                read_here = 0
                with zf.open(info, "r") as fh:
                    while True:
                        chunk = fh.read(_XLSX_ZIP_CHUNK_BYTES)
                        if not chunk:
                            break
                        n = len(chunk)
                        read_here += n
                        total += n
                        if read_here > cap or total > _MAX_XLSX_TOTAL_BYTES or _xlsx_ratio_exceeded(read_here, comp):
                            raise ValueError(
                                f"spreadsheet archive member {info.filename!r} exceeds safe decompression limits"
                            )
    except (zipfile.BadZipFile, EOFError, RuntimeError, zlib.error) as exc:
        raise ValueError(f"spreadsheet archive failed integrity check: {type(exc).__name__}") from exc


def _read_xlsx_zip_member(
    zf: Any,
    info: Any,
    *,
    budget: list[int],
) -> bytes:
    """Read one ZIP member inside ``_redact_xlsx`` in bounded chunks verifying
    actual decompressed size and expansion ratio (C19-B14)."""
    cap = _xlsx_member_cap(info.filename)
    comp = int(info.compress_size or 0)
    hdr = int(info.file_size or 0)
    if hdr < 0 or hdr > cap or hdr > budget[0] or _xlsx_ratio_exceeded(hdr, comp):
        raise ValueError(
            f"spreadsheet archive member {info.filename!r} exceeds safe decompression limits"
        )
    if info.is_dir():
        return b""
    buf = bytearray()
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(_XLSX_ZIP_CHUNK_BYTES)
            if not chunk:
                break
            n = len(chunk)
            if len(buf) + n > cap or n > budget[0]:
                raise ValueError(
                    f"spreadsheet archive member {info.filename!r} exceeds safe decompression limits"
                )
            budget[0] -= n
            buf += chunk
            if _xlsx_ratio_exceeded(len(buf), comp):
                raise ValueError(
                    f"spreadsheet archive member {info.filename!r} exceeds safe decompression limits"
                )
    return bytes(buf)


def _redact_xlsx(
    src: Path,
    dst: Path,
    spans_for: Callable[[str], list[_Span]],
    *,
    confirmed: list[str] | None = None,
) -> tuple[dict[str, int], str]:
    import shutil
    import zipfile

    from openpyxl import load_workbook

    from .readers import _check_ooxml_unpacked_size, _guard_office_encrypted

    _guard_office_encrypted(src)
    _guard_xlsx_zip_bomb(src)
    _check_ooxml_unpacked_size(src, "XLSX")

    def style_black(repl: str) -> bool:
        return bool(repl) and set(repl) == {"█"}

    removed: dict[str, tuple[str, str]] = {}

    def recording(text: str) -> list[_Span]:
        spans = spans_for(text)
        for s, e, cat, repl in spans:
            if e > s:
                removed.setdefault(text[s:e].lower(), (cat, repl))
        return spans

    wb = load_workbook(str(src))  # formulas preserved (not data_only)
    counts: dict[str, int] = {}
    renamed_sheets: dict[str, str] = {}

    def _safe_sheet_title(masked: str, used_lower: set[str], fallback_idx: int) -> str:
        # Excel sheet titles: <= 31 chars, no \ / ? * [ ] :, no leading/trailing '.
        cleaned = re.sub(r"[:\\/?*\[\]]+", "_", masked).strip().strip("'")
        if not cleaned:
            cleaned = f"Sheet{fallback_idx}"
        cand = cleaned[:31]
        if cand.lower() not in used_lower:
            return cand
        n = 2
        while True:
            suffix = f"_{n}"
            cand = f"{cleaned[: 31 - len(suffix)]}{suffix}"
            if cand.lower() not in used_lower:
                return cand
            n += 1

    def _safe_excel_ident(masked: str, used_lower: set[str], prefix: str, idx: int) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_.]", "_", masked).strip("_")
        if not cleaned or not (cleaned[0].isalpha() or cleaned[0] == "_"):
            cleaned = f"{prefix}_{idx}"
        if re.fullmatch(r"(?:[A-Za-z]{1,3}\d+|R\d*C\d*|[CcRr])", cleaned):
            cleaned = f"{prefix}_{cleaned}"
        cand = cleaned[:250]
        if cand.lower() not in used_lower:
            return cand
        n = 2
        while True:
            suffix = f"_{n}"
            cand = f"{cleaned[: 250 - len(suffix)]}{suffix}"
            if cand.lower() not in used_lower:
                return cand
            n += 1

    def _rewrite_sheet_refs(expr: str) -> str:
        out_expr = expr
        for old_t, new_t in sorted(
            renamed_sheets.items(), key=lambda kv: len(kv[0]), reverse=True
        ):
            if not old_t or old_t == new_t:
                continue
            old_q = old_t.replace("'", "''")
            new_q = new_t.replace("'", "''")
            out_expr = re.sub(
                re.escape(f"'{old_q}'!"),
                lambda _m, rep=f"'{new_q}'!": rep,
                out_expr,
                flags=re.IGNORECASE,
            )
            out_expr = re.sub(
                r"(?<![A-Za-z0-9_.'])" + re.escape(old_t) + r"!",
                lambda _m, rep=f"'{new_q}'!": rep,
                out_expr,
                flags=re.IGNORECASE,
            )
        return out_expr

    def _scrub_defined_names(dn_container: Any, fn: Callable[[str], list[_Span]]) -> None:
        if not dn_container:
            return
        keys = list(dn_container.keys())
        used_dn = {str(k).lower() for k in keys}
        for dn_idx, key in enumerate(keys, start=1):
            dn = dn_container[key]
            dcomment = getattr(dn, "comment", None)
            if isinstance(dcomment, str) and dcomment:
                masked_c, part_c = _apply_spans(dcomment, fn(dcomment))
                if part_c:
                    dn.comment = masked_c
                    _merge_counts(counts, part_c)
            attr_text = getattr(dn, "attr_text", None)
            if isinstance(attr_text, str) and attr_text:
                updated_attr = _rewrite_sheet_refs(attr_text)
                if updated_attr != attr_text:
                    dn.attr_text = updated_attr
                    attr_text = updated_attr
                masked_a, part_a = _apply_spans(attr_text, fn(attr_text))
                if part_a:
                    dn.attr_text = masked_a
                    _merge_counts(counts, part_a)
            dname = getattr(dn, "name", None) or str(key)
            if isinstance(dname, str) and dname:
                masked_n, part_n = _apply_spans(dname, fn(dname))
                if part_n:
                    used_dn.discard(str(key).lower())
                    safe_n = _safe_excel_ident(masked_n, used_dn, "Name", dn_idx)
                    del dn_container[key]
                    dn.name = safe_n
                    dn_container.add(dn)
                    used_dn.add(safe_n.lower())
                    _merge_counts(counts, part_n)

    def _scrub_workbook(fn: Callable[[str], list[_Span]]) -> None:
        from urllib.parse import quote

        used_titles = {str(w.title or "").lower() for w in wb.worksheets}
        used_table_names: set[str] = set()
        for w in wb.worksheets:
            for t in list((getattr(w, "tables", None) or {}).values()):
                for tattr in ("name", "displayName"):
                    tv = getattr(t, tattr, None)
                    if isinstance(tv, str) and tv:
                        used_table_names.add(tv.lower())
        tbl_counter = 0

        # Pass 1: rename ALL sheet titles first so renamed_sheets is complete
        # before scanning any sheet's formulas, hyperlinks, or defined names.
        for s_idx, ws in enumerate(wb.worksheets, start=1):
            old_title = getattr(ws, "title", None)
            if isinstance(old_title, str) and old_title:
                masked_title, part_title = _apply_spans(old_title, fn(old_title))
                if part_title:
                    used_titles.discard(old_title.lower())
                    new_title = _safe_sheet_title(masked_title, used_titles, s_idx)
                    ws.title = new_title
                    used_titles.add(new_title.lower())
                    for orig_k, cur_v in list(renamed_sheets.items()):
                        if cur_v == old_title:
                            renamed_sheets[orig_k] = new_title
                    renamed_sheets[old_title] = new_title
                    _merge_counts(counts, part_title)

        def _redact_formula(expr: str) -> tuple[str, dict[str, int]]:
            """Scrub PII inside text-carrying Excel formula segments (double-
            quoted string literals, single-quoted sheet/external refs, and
            bracketed external workbook filenames) while leaving unquoted
            function names, cell coordinates, and numeric constants untouched
            (C7-B5)."""
            f_counts: dict[str, int] = {}

            def _repl_seg(match: re.Match[str]) -> str:
                seg = match.group(0)
                if seg.startswith('"'):
                    raw_inner = seg[1:-1].replace('""', '"')
                    masked_inner, part_inner = _apply_spans(raw_inner, fn(raw_inner))
                    if not part_inner:
                        return seg
                    _merge_counts(f_counts, part_inner)
                    return '"' + masked_inner.replace('"', '""') + '"'
                if seg.startswith("'"):
                    raw_inner = seg[1:-1].replace("''", "'")
                    masked_inner, part_inner = _apply_spans(raw_inner, fn(raw_inner))
                    if not part_inner:
                        return seg
                    _merge_counts(f_counts, part_inner)
                    return "'" + masked_inner.replace("'", "''") + "'"
                raw_inner = seg[1:-1]
                masked_inner, part_inner = _apply_spans(raw_inner, fn(raw_inner))
                if not part_inner:
                    return seg
                _merge_counts(f_counts, part_inner)
                return "[" + masked_inner.replace("[", "_").replace("]", "_") + "]"

            out_expr = _XLSX_FORMULA_TEXT_RE.sub(_repl_seg, expr)
            return out_expr, f_counts

        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    v = cell.value
                    # Rewrite renamed sheet references and redact string
                    # literals inside formulas while leaving pure calculation
                    # formulas untouched (C7-B5).
                    if isinstance(v, str) and v.startswith("="):
                        updated_f = _rewrite_sheet_refs(v)
                        masked_f, part_f = _redact_formula(updated_f)
                        if part_f:
                            _merge_counts(counts, part_f)
                        if masked_f != v:
                            cell.value = masked_f
                    elif isinstance(getattr(v, "text", None), str) and v.text.startswith("="):
                        updated_f = _rewrite_sheet_refs(v.text)
                        masked_f, part_f = _redact_formula(updated_f)
                        if part_f:
                            _merge_counts(counts, part_f)
                        if masked_f != v.text:
                            v.text = masked_f
                    elif isinstance(v, str):
                        masked, part = _apply_spans(v, fn(v))
                        if part:
                            cell.value = masked
                            _merge_counts(counts, part)
                    hl = getattr(cell, "hyperlink", None)
                    if hl is not None:
                        for hattr, is_uri in (
                            ("target", True),
                            ("location", False),
                            ("tooltip", False),
                            ("display", False),
                        ):
                            hval = getattr(hl, hattr, None)
                            if isinstance(hval, str) and hval:
                                if hattr == "location" or (
                                    hattr == "target" and hval.startswith("#")
                                ):
                                    updated_h = _rewrite_sheet_refs(hval)
                                    if updated_h != hval:
                                        setattr(hl, hattr, updated_h)
                                        hval = updated_h
                                masked_h, part_h = _apply_spans(hval, fn(hval))
                                if part_h:
                                    if is_uri:
                                        masked_h = quote(masked_h, safe=":/?#@!$&'()*+,;=%-._~")
                                    setattr(hl, hattr, masked_h)
                                    _merge_counts(counts, part_h)
                    comment = cell.comment
                    if comment is not None:
                        ctext = getattr(comment, "text", None)
                        if isinstance(ctext, str) and ctext:
                            masked, part = _apply_spans(ctext, fn(ctext))
                            if part:
                                comment.text = masked
                                _merge_counts(counts, part)
                        cauthor = getattr(comment, "author", None)
                        if isinstance(cauthor, str) and cauthor:
                            masked, part = _apply_spans(cauthor, fn(cauthor))
                            if part:
                                comment.author = masked
                                _merge_counts(counts, part)
            for hf_name in _XLSX_HF_NAMES:
                hf = getattr(ws, hf_name, None)
                if hf is None:
                    continue
                for side_name in ("left", "center", "right"):
                    side = getattr(hf, side_name, None)
                    htext = getattr(side, "text", None) if side is not None else None
                    if isinstance(htext, str) and htext:
                        masked, part = _apply_spans(htext, fn(htext))
                        if part:
                            side.text = masked
                            _merge_counts(counts, part)
            tables = getattr(ws, "tables", None)
            if tables:
                for tbl in list(tables.values()):
                    tbl_counter += 1
                    tname = getattr(tbl, "name", None)
                    tdname = getattr(tbl, "displayName", None)
                    part_tn: dict[str, int] = {}
                    part_td: dict[str, int] = {}
                    masked_tn = tname
                    masked_td = tdname
                    if isinstance(tname, str) and tname:
                        masked_tn, part_tn = _apply_spans(tname, fn(tname))
                    if isinstance(tdname, str) and tdname:
                        masked_td, part_td = _apply_spans(tdname, fn(tdname))
                    if part_tn or part_td:
                        if isinstance(tname, str):
                            used_table_names.discard(tname.lower())
                        if isinstance(tdname, str):
                            used_table_names.discard(tdname.lower())
                        basis = (
                            masked_td if part_td and isinstance(masked_td, str)
                            else (masked_tn if isinstance(masked_tn, str) else "")
                        )
                        safe_t = _safe_excel_ident(basis, used_table_names, "Table", tbl_counter)
                        tbl.name = safe_t
                        tbl.displayName = safe_t
                        used_table_names.add(safe_t.lower())
                        _merge_counts(counts, part_tn)
                        if tdname != tname:
                            _merge_counts(counts, part_td)
                    cols = getattr(tbl, "tableColumns", None) or []
                    seen_names: set[str] = set()
                    for idx, col in enumerate(cols, start=1):
                        cname = getattr(col, "name", None)
                        if isinstance(cname, str) and cname:
                            masked, part = _apply_spans(cname, fn(cname))
                            if part:
                                cand = masked if masked.strip() else f"Column{getattr(col, 'id', None) or idx}"
                                base_cand = cand
                                suffix_n = 2
                                while cand.lower() in seen_names:
                                    cand = f"{base_cand} {suffix_n}"
                                    suffix_n += 1
                                col.name = cand
                                _merge_counts(counts, part)
                            seen_names.add(str(col.name or "").lower())
                        tlabel = getattr(col, "totalsRowLabel", None)
                        if isinstance(tlabel, str) and tlabel:
                            masked_t, part_t = _apply_spans(tlabel, fn(tlabel))
                            if part_t:
                                col.totalsRowLabel = masked_t
                                _merge_counts(counts, part_t)
            dvs = getattr(getattr(ws, "data_validations", None), "dataValidation", None) or []
            for dv in dvs:
                for dv_attr in ("prompt", "promptTitle", "error", "errorTitle"):
                    dval = getattr(dv, dv_attr, None)
                    if isinstance(dval, str) and dval:
                        masked_dv, part_dv = _apply_spans(dval, fn(dval))
                        if part_dv:
                            setattr(dv, dv_attr, masked_dv)
                            _merge_counts(counts, part_dv)
                for f_attr in ("formula1", "formula2"):
                    fval = getattr(dv, f_attr, None)
                    if isinstance(fval, str) and fval:
                        updated_dv = _rewrite_sheet_refs(fval)
                        if _XLSX_FORMULA_TEXT_RE.search(updated_dv):
                            masked_dv, part_dv = _redact_formula(updated_dv)
                        elif not updated_dv.strip().startswith("="):
                            masked_dv, part_dv = _apply_spans(updated_dv, fn(updated_dv))
                        else:
                            masked_dv, part_dv = updated_dv, {}
                        if part_dv:
                            _merge_counts(counts, part_dv)
                        if masked_dv != fval:
                            setattr(dv, f_attr, masked_dv)
            ws_dn = getattr(ws, "defined_names", None)
            if ws_dn:
                _scrub_defined_names(ws_dn, fn)
        _scrub_defined_names(getattr(wb, "defined_names", None), fn)
        props = getattr(wb, "properties", None)
        if props is not None:
            for attr in _XLSX_PROP_ATTRS:
                pval = getattr(props, attr, None)
                if isinstance(pval, str) and pval:
                    masked, part = _apply_spans(pval, fn(pval))
                    if part:
                        setattr(props, attr, masked)
                        _merge_counts(counts, part)

    _scrub_workbook(recording)

    def _make_literal_fn() -> Callable[[str], list[_Span]] | None:
        if confirmed is not None or not removed:
            return None
        labels = [r.lower() for _c, r in removed.values()]
        literal_values = [v for v in removed if not any(v in lab for lab in labels)]
        literal_values.sort(key=len, reverse=True)
        if not literal_values:
            return None

        def literal(text: str) -> list[_Span]:
            spans = find_pii_spans(text, only_terms=literal_values)
            out: list[_Span] = []
            for s_, e_, cat in spans:
                rec_cat, repl = removed.get(text[s_:e_].lower(), (cat, ""))
                if style_black(repl):
                    repl = "█" * (e_ - s_)
                out.append((s_, e_, rec_cat, repl))
            return out

        return literal

    if counts and confirmed is None and removed:
        lit_fn = _make_literal_fn()
        if lit_fn is not None:
            _scrub_workbook(lit_fn)

    pictures = embedded = 0
    try:
        from .readers import _check_ooxml_zip_bounds

        with zipfile.ZipFile(str(src)) as zin:
            _check_ooxml_zip_bounds(zin, "XLSX")
            for info in zin.infolist():
                if info.is_dir():
                    continue
                if _is_embedded(info.filename):
                    embedded += 1
                elif _is_picture(info.filename) or _is_thumbnail(info.filename):
                    pictures += 1
    except zipfile.BadZipFile:
        pass

    try:
        if counts:
            wb.save(str(dst))
        else:
            shutil.copyfile(src, dst)
    except Exception:
        dst.unlink(missing_ok=True)
        raise

    # C6-B5: scrub auxiliary XML parts that openpyxl does not expose or
    # serializes verbatim (charts, drawings, threaded comments, persons,
    # docProps/custom.xml, and .rels external targets), and update renamed
    # sheet references inside chart formulas.
    def _is_aux_xlsx_xml(name: str) -> bool:
        low = name.lower()
        if not low.endswith(_XML_PART_SUFFIXES):
            return False
        return (
            low.startswith("xl/charts/")
            or low.startswith("xl/drawings/")
            or low.startswith("xl/threadedcomments/")
            or low.startswith("xl/persons/")
            or low.startswith("xl/pivotcache/")
            or low.startswith("xl/pivottables/")
            or low.startswith(_XLSX_SLICER_TIMELINE_PREFIXES)
            or low.startswith("xl/externallinks/")
            or low.startswith("xl/querytables/")
            or low.startswith("xl/richdata/")
            or (low.startswith("customxml/item") and not low.startswith("customxml/itemprops"))
            or low == "docprops/custom.xml"
            or low == "docprops/app.xml"
            or low.endswith(".rels")
        )

    def _scrub_aux_xml_part(root: Any, part_name: str, fn: Callable[[str], list[_Span]]) -> bool:
        from lxml import etree

        changed_here = False
        part_counts = _rewrite_xml(root, fn, part_name)
        if part_counts:
            _merge_counts(counts, part_counts)
            changed_here = True
        low = part_name.lower()
        is_pivot = low.startswith(("xl/pivotcache/", "xl/pivottables/"))
        is_slicer_timeline = low.startswith(_XLSX_SLICER_TIMELINE_PREFIXES)
        is_ext_link = low.startswith("xl/externallinks/")
        is_qt = low.startswith("xl/querytables/")
        is_rich_data = low.startswith("xl/richdata/")
        is_custom_item = low.startswith("customxml/item") and not low.startswith(
            "customxml/itemprops"
        )
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            local = etree.QName(el).localname.lower()
            if low.startswith("xl/charts/") and local == "f" and el.text:
                updated_f = _rewrite_sheet_refs(el.text)
                if updated_f != el.text:
                    el.text = updated_f
                    changed_here = True
            if (
                (low.startswith("xl/threadedcomments/") and local == "text")
                or (low == "docprops/custom.xml" and local in ("lpwstr", "lpstr", "bstr"))
                or (is_pivot and local in ("t", "text"))
                or (is_slicer_timeline and local in ("t", "text"))
                or (is_ext_link and local in ("v", "t"))
                or (is_rich_data and local in ("v", "t"))
            ) and el.text and el.text.strip():
                masked_el, part_el = _apply_spans(el.text, fn(el.text))
                if part_el:
                    el.text = masked_el
                    _merge_counts(counts, part_el)
                    changed_here = True
            if low.startswith("xl/persons/") and local == "person":
                for attr_k in list(el.attrib):
                    if attr_k.rsplit("}", 1)[-1].lower() in ("displayname", "userid", "providerid"):
                        raw_v = el.get(attr_k) or ""
                        if raw_v:
                            masked_p, part_p = _apply_spans(raw_v, fn(raw_v))
                            if part_p:
                                el.set(attr_k, masked_p)
                                _merge_counts(counts, part_p)
                                changed_here = True
            if is_pivot and local in _XLSX_PIVOT_ATTR_LOCALS:
                target_attrs = _XLSX_PLAIN_ATTRS.get(local, ())
                for attr_k in list(el.attrib):
                    if attr_k.rsplit("}", 1)[-1].lower() in target_attrs:
                        raw_v = el.get(attr_k) or ""
                        if raw_v:
                            masked_pv, part_pv = _apply_spans(raw_v, fn(raw_v))
                            if part_pv:
                                el.set(attr_k, masked_pv)
                                _merge_counts(counts, part_pv)
                                changed_here = True
            if is_slicer_timeline and local in _XLSX_SLICER_TIMELINE_ATTR_LOCALS:
                target_attrs = _XLSX_PLAIN_ATTRS.get(local, ())
                for attr_k in list(el.attrib):
                    if attr_k.rsplit("}", 1)[-1].lower() in target_attrs:
                        raw_v = el.get(attr_k) or ""
                        if raw_v:
                            masked_st, part_st = _apply_spans(raw_v, fn(raw_v))
                            if part_st:
                                el.set(attr_k, masked_st)
                                _merge_counts(counts, part_st)
                                changed_here = True
            if is_ext_link and local in ("sheetname", "definedname"):
                target_attrs = _XLSX_PLAIN_ATTRS.get(local, ())
                for attr_k in list(el.attrib):
                    if attr_k.rsplit("}", 1)[-1].lower() in target_attrs:
                        raw_v = el.get(attr_k) or ""
                        if raw_v:
                            masked_ex, part_ex = _apply_spans(raw_v, fn(raw_v))
                            if part_ex:
                                el.set(attr_k, masked_ex)
                                _merge_counts(counts, part_ex)
                                changed_here = True
            if is_qt and local in _XLSX_CONN_QT_ATTR_LOCALS:
                target_attrs = _XLSX_PLAIN_ATTRS.get(local, ())
                for attr_k in list(el.attrib):
                    if attr_k.rsplit("}", 1)[-1].lower() in target_attrs:
                        raw_v = el.get(attr_k) or ""
                        if raw_v:
                            masked_cq, part_cq = _apply_spans(raw_v, fn(raw_v))
                            if part_cq:
                                el.set(attr_k, masked_cq)
                                _merge_counts(counts, part_cq)
                                changed_here = True
            if is_rich_data and local in _XLSX_RICHDATA_ATTR_LOCALS:
                target_attrs = _XLSX_PLAIN_ATTRS.get(local, ())
                for attr_k in list(el.attrib):
                    if attr_k.rsplit("}", 1)[-1].lower() in target_attrs:
                        raw_v = el.get(attr_k) or ""
                        if raw_v:
                            masked_rd, part_rd = _apply_spans(raw_v, fn(raw_v))
                            if part_rd:
                                el.set(attr_k, masked_rd)
                                _merge_counts(counts, part_rd)
                                changed_here = True
            if low == "docprops/custom.xml" and local == "property":
                pname = el.get("name") or ""
                if pname:
                    masked_pn, part_pn = _apply_spans(pname, fn(pname))
                    if part_pn:
                        el.set("name", masked_pn)
                        _merge_counts(counts, part_pn)
                        changed_here = True
            if is_custom_item:
                for attr_k in list(el.attrib):
                    if _is_custom_xml_data_attr(attr_k):
                        raw_v = el.get(attr_k) or ""
                        if raw_v:
                            masked_cx, part_cx = _apply_spans(raw_v, fn(raw_v))
                            if part_cx:
                                el.set(attr_k, masked_cx)
                                _merge_counts(counts, part_cx)
                                changed_here = True
        return changed_here

    try:
        entries: list[list[Any]] = []
        any_xml_changed = False
        with zipfile.ZipFile(str(dst)) as zf:
            z_comment, zc_part = _scrub_zip_comment(zf.comment, recording)
            if zc_part:
                _merge_counts(counts, zc_part)
                any_xml_changed = True
            infos = zf.infolist()
            if len(infos) > _MAX_XLSX_ZIP_ENTRIES:
                raise ValueError(
                    f"spreadsheet archive has too many entries ({len(infos)} > {_MAX_XLSX_ZIP_ENTRIES})"
                )
            zip_budget = [_MAX_XLSX_TOTAL_BYTES]
            for info in infos:
                data = _read_xlsx_zip_member(zf, info, budget=zip_budget)
                root = None
                part_changed = False
                entry_comment, ec_part = _scrub_zip_comment(info.comment, recording)
                if ec_part:
                    _merge_counts(counts, ec_part)
                    any_xml_changed = True
                if not info.is_dir() and _is_aux_xlsx_xml(info.filename):
                    root = _parse_part(data)
                    if root is not None and _scrub_aux_xml_part(root, info.filename, recording):
                        part_changed = True
                        any_xml_changed = True
                elif (
                    not info.is_dir()
                    and confirmed is None
                    and not info.filename.lower().endswith(_XML_PART_SUFFIXES)
                    and data
                ):
                    # Record auto-detected PII in embedded/binary/OLE2/ZIP/PDF parts
                    # so _check_xlsx_output fails closed rather than certifying clean (C15-B2).
                    bin_texts = _non_xml_part_scan_texts(info.filename, data)
                    if bin_texts:
                        recording("\n".join(bin_texts))
                entries.append([info, data, root, part_changed, entry_comment])
        if removed and confirmed is None:
            lit_fn = _make_literal_fn()
            if lit_fn is not None:
                z_comment, zc_lit = _scrub_zip_comment(z_comment, lit_fn)
                if zc_lit:
                    _merge_counts(counts, zc_lit)
                    any_xml_changed = True
                for entry in entries:
                    if entry[2] is not None and _scrub_aux_xml_part(entry[2], entry[0].filename, lit_fn):
                        entry[3] = True
                        any_xml_changed = True
                    ec, ec_lit = _scrub_zip_comment(entry[4], lit_fn)
                    if ec_lit:
                        entry[4] = ec
                        _merge_counts(counts, ec_lit)
                        any_xml_changed = True
        has_thumbs = any(_is_thumbnail(e[0].filename) for e in entries)
        if counts and has_thumbs:
            for entry in entries:
                fname_low = entry[0].filename.lower()
                if fname_low in ("_rels/.rels", "[content_types].xml") and entry[2] is None:
                    entry[2] = _parse_part(entry[1])
            _drop_thumbnails(entries)
            any_xml_changed = True
        if any_xml_changed:
            tmp_dst = dst.with_name(f".{dst.name}.tmp")
            try:
                with zipfile.ZipFile(str(tmp_dst), "w") as zout:
                    zout.comment = z_comment
                    for info, data, root, part_changed, entry_comment in entries:
                        if part_changed and root is not None:
                            data = _serialize_part(root)
                        copy = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                        copy.compress_type = info.compress_type
                        copy.external_attr = info.external_attr
                        copy.create_system = info.create_system
                        copy.comment = entry_comment
                        zout.writestr(copy, data)
                tmp_dst.replace(dst)
            except Exception:
                tmp_dst.unlink(missing_ok=True)
                raise
    except Exception:
        dst.unlink(missing_ok=True)
        raise

    # C12-B2: fail-closed auto-detect verification across every remaining XML
    # part of *dst* so uneditable parts carrying auto-detectable PII can never
    # pass as "nothing was found to remove" or "verified on read-back".
    verify_removed = dict(removed)
    if confirmed is None:
        leftover_aux = _office_aux_scan_text(dst, "")
        if leftover_aux:
            emitted_labels = [r.lower() for _c, r in removed.values() if r]
            for s, e, cat, repl in spans_for(leftover_aux):
                if e <= s:
                    continue
                val_low = leftover_aux[s:e].lower()
                if any(val_low in lab for lab in emitted_labels):
                    continue
                verify_removed.setdefault(val_low, (cat, repl))

    _check_xlsx_output(dst, verify_removed, confirmed, renamed_old=renamed_sheets.keys())

    extra = ""
    if pictures or embedded:
        bits = []
        if pictures:
            bits.append(f"{pictures} picture{'s' if pictures != 1 else ''}")
        if embedded:
            bits.append(f"{embedded} embedded file{'s' if embedded != 1 else ''}")
        extra = (
            f" It also holds {' and '.join(bits)}, which are not read or "
            "redacted here: look at them before sharing."
        )
    if not counts:
        return counts, (
            "nothing was found to remove, so the copy is identical to the "
            "original, byte for byte." + extra
        )
    return counts, (
        "string cells, formula string literals, comments, headers/footers, and "
        "workbook properties redacted and verified on read-back; numeric cells "
        "and calculation formulas are untouched." + extra
    )


#: Raised (as a ValueError) for a source whose words are PIXELS. Every redactor
#: below rewrites TEXT, so on a scanned PDF the old path found no spans, wrote
#: an identical copy, and reported "no PII found" — a tax return full of SSNs
#: certified clean by a tool that never read a word of it. Refusing is the only
#: honest answer: there is no rewrite of a text layer that does not exist.
NO_TEXT_LAYER_ERROR = (
    "this document has NO TEXT LAYER (it is a scan/photo/image) — nothing was "
    "scanned for PII and nothing can be redacted by rewriting text. A rebuilt "
    "copy would look redacted and still carry every value, and an empty finding "
    "list here means NOT SCANNED, never CLEAN. Transcribe or re-scan it with a "
    "text layer, or redact the image itself"
)


def _refuse_if_no_text_layer(src: Path, text: str) -> None:
    """Guard EVERY entry point that reads a file here — :func:`scan_document`
    (the leg that CERTIFIES a document clean) and :func:`redact_file` (the leg
    that rewrites one), tool and route alike.

    ``needs_ocr`` rather than ``looks_scanned_pdf``: a ``.png``/``.jpg`` of a
    W-2 has no text layer either and would otherwise be scanned for PII as the
    string ``"[image PNG 900x1200, mode RGB]"`` — clean by construction. It
    also recognises a transcript we already produced (the OCR marker), so a
    file whose text was recovered earlier is scanned, not refused.
    """
    from .ocr import needs_ocr

    if needs_ocr(src, text):
        raise ValueError(NO_TEXT_LAYER_ERROR)


def _literal_second_pass(
    masked: str,
    spans: list[_Span],
    source_text: str,
    counts: dict[str, int],
    *,
    extra_removed: dict[str, tuple[str, str]] | None = None,
) -> str:
    """Second literal pass for auto-detect redaction (C8-B6): context-gated
    values found in pass 1 (e.g. ``SSN: 123456789``) are masked wherever the
    same literal value repeats later without its label."""
    removed: dict[str, tuple[str, str]] = dict(extra_removed or {})
    for s, e, cat, repl in spans:
        if e > s:
            removed.setdefault(source_text[s:e].lower(), (cat, repl))
    if not removed:
        return masked
    labels = [r.lower() for _c, r in removed.values()]
    literal_values = [v for v in removed if not any(v in lab for lab in labels)]
    if not literal_values:
        return masked
    literal_values.sort(key=len, reverse=True)
    lit_hits = find_pii_spans(masked, only_terms=literal_values)
    if not lit_hits:
        return masked
    lit_spans: list[_Span] = []
    for s_, e_, cat in lit_hits:
        rec_cat, repl = removed.get(masked[s_:e_].lower(), (cat, ""))
        if repl and set(repl) == {"█"}:
            repl = "█" * (e_ - s_)
        lit_spans.append((s_, e_, rec_cat, repl))
    updated, lit_counts = _apply_spans(masked, lit_spans)
    _merge_counts(counts, lit_counts)
    return updated


def _redact_pdf(
    src: Path,
    dst: Path,
    spans_for,
    *,
    confirmed: list[str] | None = None,
) -> tuple[dict[str, int], str]:
    """Redact a PDF IN PLACE when we can prove it worked; rebuild when we can't.

    The in-place path (``pdf_redact``, v1.154.0) keeps the real page — form
    rules, page size, fonts — and deletes the PII glyphs from the content
    stream, then RE-READS the written file to prove the values are gone. The
    rebuild below is what shipped before and stays as the fallback, because
    "truly gone, layout approximate" still beats "looks right, still leaks".

    The order matters and is the whole point: try to keep the document, but
    never keep it at the cost of the guarantee.
    """
    import shutil

    from .readers import extract_text
    from .writers import write_document

    # The file's REAL text layer: `use_ocr_cache=False` because a cached
    # transcription proves the words are there, it does not make them
    # rewritable — rebuilding a scan from OCR text would destroy the document
    # AND leave the original pixels in whatever the user shares next.
    text = extract_text(src, use_ocr_cache=False)
    _refuse_if_no_text_layer(src, text)
    # Filled form fields and notes are scanned too (v1.499.3): the in-place
    # path removes a found value from them, and the rebuild below writes the
    # masked field text rather than dropping it. When they cannot be read the
    # in-place path is not offered (its verification would be about the page
    # only); the rebuild carries no fields at all, so nothing can leak.
    form_unreadable = ""
    try:
        text = _with_pdf_form_text(src, text)
    except ValueError as exc:
        form_unreadable = str(exc)
    spans = spans_for(text)
    masked, counts = _apply_spans(text, spans)

    # C7-B6: auto-detect redaction must also discover PII inside /Info
    # metadata, XMP /Metadata, /Outlines, and /Annots /A /URI links (not just
    # page body and AcroForm fields). Kept separate from `masked` so any rebuild
    # fallback does not print raw metadata/XML lines onto PDF pages.
    meta_text = _pdf_metadata_and_uri_text(src)
    meta_spans = spans_for(meta_text) if meta_text else []
    meta_replacements: dict[str, str] = {}
    if meta_spans:
        _, meta_counts = _apply_spans(meta_text, meta_spans)
        _merge_counts(counts, meta_counts)
        for s, e, _cat, repl in meta_spans:
            if e > s:
                meta_replacements.setdefault(meta_text[s:e], repl)

    # C8-B6: second literal pass in auto-detect mode so unlabeled repeats of
    # context-gated values (ssn_labeled, bank_account, dob) are also masked in
    # the rebuilt text and counted accurately.
    if confirmed is None and (spans or meta_spans):
        extra_removed = {
            meta_text[s:e].lower(): (cat, repl)
            for s, e, cat, repl in meta_spans
            if e > s
        }
        masked = _literal_second_pass(
            masked, spans, text, counts, extra_removed=extra_removed
        )

    # The exact strings the caller's rules matched — the same values the
    # in-place path must remove and then fail to find.
    body_values = {text[s:e] for s, e, _cat, _repl in spans if e > s}
    meta_values = {meta_text[s:e] for s, e, _cat, _repl in meta_spans if e > s}
    values = sorted(body_values | meta_values, key=len, reverse=True)
    confirmed_terms = sorted(
        {t.strip() for t in (confirmed or []) if isinstance(t, str) and t.strip()},
        key=len,
        reverse=True,
    )
    if not values and not form_unreadable and not confirmed_terms:
        # C14-B3: fail closed if an embedded attachment could not be fully
        # inspected (corrupt/encrypted ZIP, nested PDF/ZIP depth/entry/byte cap).
        from .pdf_redact import _has_uninspectable_embedded_files

        if _has_uninspectable_embedded_files(src):
            raise ValueError(
                "this PDF has an embedded file that could not be fully inspected "
                "(it exceeds safety limits or is unreadable), so no redacted copy "
                "was kept. The original is unchanged."
            )
        # NOTHING FOUND: hand back the file itself, byte for byte (v1.499.3).
        # This used to fall through to the rebuild — a legal-size page came
        # back A4 — while the tool told the user "identical copy".
        shutil.copyfile(src, dst)
        return counts, (
            "nothing was found to remove, so the copy is identical to the "
            "original, byte for byte."
        )
    if not values and not form_unreadable and confirmed_terms:
        # C6-B5: confirmed-mode terms may sit in /Info metadata, /Annots /A /URI,
        # XMP /Metadata, or kerning-split TJ arrays that extract_text missed.
        # Still scrub them in place and run pdf_redact._verify, failing closed
        # on any survivor.
        from .pdf_redact import (
            EmbeddedFileContainsTarget,
            RedactionUnverified,
            UnsupportedPdf,
            ValueOnPicture,
            _verify,
            redact_pdf,
            strip_metadata_and_uris,
        )

        term_repls: dict[str, str] = {}
        for t in confirmed_terms:
            sp = spans_for(t)
            term_repls[t] = sp[0][3] if sp else (" " * len(t))
        repl_fn = lambda v: term_repls.get(v, " " * len(v))  # noqa: E731
        try:
            pdf_counts = redact_pdf(
                src, dst, values=confirmed_terms, replacement=repl_fn
            )
        except (ValueOnPicture, EmbeddedFileContainsTarget) as exc:
            dst.unlink(missing_ok=True)
            raise ValueError(str(exc)) from exc
        except RedactionUnverified as exc:
            dst.unlink(missing_ok=True)
            raise ValueError(
                f"confirmed term(s) could not be removed from the PDF, so no "
                f"redacted copy was kept: {exc}"
            ) from exc
        except UnsupportedPdf as exc:
            try:
                stripped = strip_metadata_and_uris(
                    src, dst, values=confirmed_terms, replacement=repl_fn
                )
                _verify(dst, confirmed_terms)
            except RedactionUnverified as ver_exc:
                dst.unlink(missing_ok=True)
                raise ValueError(
                    f"confirmed term(s) could not be removed from the PDF, so no "
                    f"redacted copy was kept: {ver_exc}"
                ) from ver_exc
            except Exception as inner_exc:  # noqa: BLE001 — fail closed
                dst.unlink(missing_ok=True)
                raise ValueError(
                    f"confirmed term(s) could not be verified on this PDF ({exc}; {inner_exc})"
                ) from inner_exc
            if stripped:
                for val, n in stripped.items():
                    cat = _categorize_term(val)
                    counts[cat] = counts.get(cat, 0) + n
                return counts, (
                    "redacted in place — the original pages, form lines and fonts "
                    "are untouched, and the removed text is verified gone from the "
                    "output (not merely covered)."
                )
            shutil.copyfile(src, dst)
            try:
                _verify(dst, confirmed_terms)
            except RedactionUnverified as ver_exc:
                dst.unlink(missing_ok=True)
                raise ValueError(
                    f"confirmed term(s) could not be removed from the PDF, so no "
                    f"redacted copy was kept: {ver_exc}"
                ) from ver_exc
            return counts, (
                "nothing was found to remove, so the copy is identical to the "
                "original, byte for byte."
            )
        if pdf_counts:
            for val, n in pdf_counts.items():
                cat = _categorize_term(val)
                counts[cat] = counts.get(cat, 0) + n
            return counts, (
                "redacted in place — the original pages, form lines and fonts "
                "are untouched, and the removed text is verified gone from the "
                "output (not merely covered)."
            )
        shutil.copyfile(src, dst)
        try:
            _verify(dst, confirmed_terms)
        except RedactionUnverified as ver_exc:
            dst.unlink(missing_ok=True)
            raise ValueError(
                f"confirmed term(s) could not be removed from the PDF, so no "
                f"redacted copy was kept: {ver_exc}"
            ) from ver_exc
        return counts, (
            "nothing was found to remove, so the copy is identical to the "
            "original, byte for byte."
        )
    if form_unreadable:
        reason = form_unreadable
    elif values:
        try:
            from .pdf_redact import (
                EmbeddedFileContainsTarget,
                RedactionUnverified,
                UnsupportedPdf,
                ValueOnPicture,
                redact_pdf,
            )
        except ImportError as exc:
            reason = str(exc)
        else:
            replacements = {text[s:e]: repl for s, e, _cat, repl in spans if e > s}
            for k, v in meta_replacements.items():
                replacements.setdefault(k, v)
            for t in confirmed_terms:
                if t not in replacements:
                    sp = spans_for(t)
                    replacements[t] = sp[0][3] if sp else (" " * len(t))
            all_targets = sorted(set(values) | set(confirmed_terms), key=len, reverse=True)
            try:
                redact_pdf(
                    src,
                    dst,
                    values=all_targets,
                    replacement=lambda v: replacements.get(v, " " * len(v)),
                )
                return counts, (
                    "redacted in place — the original pages, form lines and fonts "
                    "are untouched, and the removed text is verified gone from the "
                    "output (not merely covered)."
                )
            except (ValueOnPicture, EmbeddedFileContainsTarget) as exc:
                # A SCANNED PAGE with its words laid over the picture, or an
                # unredactable embedded file holding a value to remove: refuse
                # honestly without handing back a partial or rebuilt copy.
                dst.unlink(missing_ok=True)
                raise ValueError(str(exc)) from exc
            except UnsupportedPdf as exc:
                if not body_values and meta_values:
                    # C7-B6: all auto-detected PII sat in /Info, XMP, or /URI
                    # (body had zero hits), so scrub metadata/URIs in place and
                    # verify without rebuilding pages.
                    from .pdf_redact import _verify, strip_metadata_and_uris

                    try:
                        strip_metadata_and_uris(
                            src,
                            dst,
                            values=all_targets,
                            replacement=lambda v: replacements.get(v, " " * len(v)),
                        )
                        _verify(dst, all_targets)
                        return counts, (
                            "redacted in place — the original pages, form lines and fonts "
                            "are untouched, and the removed text is verified gone from the "
                            "output (not merely covered)."
                        )
                    except Exception:  # noqa: BLE001 — fall back to rebuild below
                        dst.unlink(missing_ok=True)
                reason = str(exc)
            except RedactionUnverified as exc:
                reason = str(exc)
            except Exception as exc:  # noqa: BLE001 — any surprise falls back too
                reason = f"{type(exc).__name__}: {exc}"
    else:
        reason = ""

    write_document(dst, masked, kind="pdf")
    # C8-B6: verify the rebuilt PDF unconditionally in BOTH confirmed and
    # auto-detect modes so no detected or confirmed PII can survive rebuild.
    emitted_labels = [
        repl.lower()
        for _s, _e, _c, repl in (*spans, *meta_spans)
        if repl
    ]
    verify_targets = (
        list(confirmed_terms)
        if confirmed_terms
        else [
            v
            for v in values
            if not any(v.lower() in lab for lab in emitted_labels)
        ]
    )
    if verify_targets:
        from .pdf_redact import RedactionUnverified, _verify

        try:
            _verify(dst, verify_targets)
        except RedactionUnverified as exc:
            dst.unlink(missing_ok=True)
            if confirmed_terms:
                raise ValueError(
                    f"confirmed term(s) still present after PDF rebuild, so no "
                    f"redacted copy was kept: {exc}"
                ) from exc
            raise ValueError(
                f"detected value(s) still present after PDF rebuild, so no "
                f"redacted copy was kept: {exc}"
            ) from exc
    note = (
        "PDF REBUILT from extracted text — the content is truly removed but the "
        "layout is approximate (page size, form lines and fonts are not "
        "preserved)."
        + (f" In-place redaction was not usable here: {reason}" if reason else "")
    )
    return counts, note


_TEXT_SUFFIXES = {
    ".txt", ".md", ".csv", ".tsv", ".html", ".htm", ".json", ".log", ".xml",
    ".yaml", ".yml", ".rtf",
}


def redact_file(
    src: Path,
    dst: Path,
    *,
    style: str = "black",
    extra_terms: list[str] | None = None,
    categories: set[str] | frozenset[str] | None = None,
    only_terms: list[str] | None = None,
) -> tuple[dict[str, int], str]:
    """Redact *src* into *dst* (same format). Returns ``(counts, note)``.
    ``only_terms`` = CONFIRMED mode: exactly those values are redacted and
    nothing else (see :func:`find_pii_spans`). The source is never modified."""
    if style not in STYLES:
        raise ValueError(f"unknown style: {style!r} (use black, label, or remove)")
    spans_for = _make_spans_fn(style, extra_terms, categories, only_terms)
    suffix = src.suffix.lower()
    note = ""
    if suffix in (".docx", ".pptx"):
        # Every part of the file, then a read-back that refuses a copy still
        # holding a removed or confirmed value (see _redact_office).
        counts, note = _redact_office(src, dst, spans_for, confirmed=only_terms)
    elif suffix == ".xlsx":
        counts, note = _redact_xlsx(src, dst, spans_for, confirmed=only_terms)
    elif suffix == ".pdf":
        counts, note = _redact_pdf(src, dst, spans_for, confirmed=only_terms)
    elif suffix in _TEXT_SUFFIXES or suffix == "":
        # Decode the way every other reader in this package does (utf-8-sig →
        # strict cp1252 → charset-normalizer → latin-1) instead of hard-coding
        # utf-8 with errors="replace". That old read turned EVERY non-UTF-8
        # character of a legacy Windows/office export into U+FFFD and then wrote
        # it into the deliverable, so a copy whose only advertised change was
        # the PII differed from the original everywhere — and `read_document`
        # on the same file rendered it correctly, because it decodes properly.
        # Detection is unaffected (the patterns are ASCII), so this was purely
        # collateral corruption of a file the user then shares.
        from .readers import _decode_bytes

        raw = src.read_bytes()
        text = _decode_bytes(raw)
        txt_spans = spans_for(text)
        if suffix == ".rtf":
            # C19-B14 (P1): Keep 7-bit ASCII RTF syntax valid by replacing
            # raw UTF-8 block chars (█) with ASCII-safe [REDACTED] tokens.
            txt_spans = [
                (
                    s,
                    e,
                    cat,
                    "[REDACTED]" if (repl and not repl.isascii()) else repl,
                )
                for s, e, cat, repl in txt_spans
            ]
        masked, counts = _apply_spans(text, txt_spans)
        # C8-B6: second literal pass in auto-detect mode for unlabeled repeats
        # of context-gated values (ssn_labeled, bank_account, dob).
        if only_terms is None and counts:
            masked = _literal_second_pass(masked, txt_spans, text, counts)
        # newline="" — the bytes decode carries the source's own CRLF/CR through
        # verbatim, and the default translation would re-expand each "\n" into
        # os.linesep (CR CR LF on Windows). Keep a UTF-8 BOM if the source had
        # one: Excel opens a BOM-less CSV in the legacy codepage, so dropping it
        # would mojibake the very file this fix exists to keep intact.
        enc = "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"
        dst.write_text(masked, encoding=enc, newline="")
    else:
        raise ValueError(
            f"unsupported format for redaction: {suffix or '(no extension)'} — "
            "supported: .docx .xlsx .pptx .pdf and text formats "
            "(.txt .md .csv .tsv .html .json …)"
        )
    if not counts and suffix not in (".pdf", ".docx", ".pptx", ".xlsx"):
        # Nothing was changed: the copy is the original file itself (v1.499.3),
        # never a re-save through a library that can drop what it does not
        # model (an Excel chart, a Word field). The PDF path decides this
        # itself, because there an unread form is not "nothing found"; Word
        # and PowerPoint do too, because their copy is read back first.
        import shutil

        shutil.copyfile(src, dst)
        note = (
            "nothing was found to remove, so the copy is identical to the "
            "original, byte for byte."
        )
    return counts, note
