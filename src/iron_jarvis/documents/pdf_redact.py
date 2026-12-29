"""TRUE PDF redaction: the page survives, the PII does not (v1.154.0).

What this replaces, measured on the document that prompted it (a 29-page
Lacerte return): the old path extracted the text, redacted the string, and
REBUILT a PDF. That turned 29 pages into 37, changed the page size to A4,
substituted every font, and dropped all 30 form rules. The PII was genuinely
gone — and the result was not a tax return any more.

The old choice was deliberate and the reasoning was right: pypdf cannot edit
page content, and painting a black box over live text is a FAKE redaction
because the text underneath stays extractable. Given only those two options,
"truly gone, layout approximate" beats "looks right, still leaks". This module
adds the third option rather than picking between them.

HOW IT WORKS — two independent tools, each for what it is good at:

* **pikepdf** (MPL-2.0, so it can ship here) rewrites the CONTENT STREAM. The
  glyphs are removed from the text-showing operators, so the characters are
  actually deleted from the file. Every other page object — form rules, page
  size, fonts, images — is left exactly as it was, because the page is edited
  rather than regenerated.
* **pdfplumber** supplies GEOMETRY. It reports where each word is actually
  rendered, which is used to paint black boxes. Taking the geometry from a
  renderer avoids re-implementing PDF text-matrix arithmetic (``Tm``/``Td``/
  ``TJ`` offsets, per-glyph advances, font widths) — the part of this problem
  that is easy to get subtly, silently wrong.

WHY IT VERIFIES ITS OWN OUTPUT
------------------------------
Matching text inside content streams is heuristic: a value can be split across
several operators, encodings vary, and a font can map bytes to anything. So the
transform is not trusted. :func:`redact_pdf` re-extracts the text from the file
it just wrote and confirms every target value is gone. If ANY survives it
raises :class:`RedactionUnverified` and the caller falls back — because a PDF
that looks redacted while still carrying the SSN is the single worst artifact
this feature could produce, far worse than an ugly rebuild.

The font gate is the other half of that caution: fonts whose bytes cannot be
decoded to characters (Type0/CID, or a symbolic font with no usable encoding)
are refused up front rather than matched against and quietly missed.
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any, Callable

#: Simple-font encodings whose operand bytes decode to text we can match.
_DECODABLE_ENCODINGS = {
    "/WinAnsiEncoding",
    "/MacRomanEncoding",
    "/StandardEncoding",
    "/PDFDocEncoding",
}

#: Text-showing operators. ``'`` and ``"`` also move to the next line first.
_TEXT_OPS = {"Tj", "TJ", "'", '"'}
#: Marked-content operators whose second operand may be an inline property
#: dictionary carrying accessibility text (``/Alt``, ``/ActualText``, ``/E``, ``/T``).
_MARKED_CONTENT_OPS = {"BDC", "DP"}

#: Padding around a word box, in points — a glyph's ink can sit a hair outside
#: its reported box, and a redaction bar that leaves a sliver of a digit
#: showing is not a redaction.
_BOX_PAD = 0.6


class RedactionUnverified(RuntimeError):
    """The output could not be PROVEN free of the target values.

    Raised instead of returning a file that merely looks redacted. The caller
    is expected to fall back to a method whose guarantee it can state.
    """


class EmbeddedFileContainsTarget(RedactionUnverified):
    """An embedded file inside the PDF holds a target value to remove, which
    cannot be edited in place. Callers fail closed rather than silently
    dropping the attachment or certifying the copy clean (C9-B2)."""


class UnsupportedPdf(RuntimeError):
    """This PDF's fonts cannot be matched reliably (Type0/CID or unmapped).

    Distinct from :class:`RedactionUnverified`: nothing was attempted, so there
    is no half-redacted artifact — the caller simply uses another route.
    """


class ValueOnPicture(RuntimeError):
    """A value to remove sits on a PICTURE on the page — a scanned page with
    its words laid over it as an invisible layer (a "searchable" scan).

    Deleting the words and painting a box removes the text layer, but the
    picture underneath still SHOWS the value, and nothing here can prove it
    does not: the check after writing reads text, not pixels. So nothing is
    written and the caller refuses in words. It is deliberately NOT an
    :class:`UnsupportedPdf`: that one sends the caller to the rebuild, and
    rebuilding a scan from its transcribed words is the thing this package
    refuses to call a redaction (see ``redact.py``, NO_TEXT_LAYER_ERROR).
    """

    def __init__(self, pages: list[int]):
        self.pages = sorted(set(pages))
        shown = ", ".join(str(p) for p in self.pages[:5])
        which = f"page {shown}" if len(self.pages) == 1 else f"pages {shown}"
        super().__init__(
            f"{which} of this PDF {'is' if len(self.pages) == 1 else 'are'} a "
            "picture (a scanned page with its words laid over it), and a value "
            "you asked to remove is on that picture. Taking the words out and "
            "drawing a black box would still leave the value visible in the "
            "picture itself, so no redacted copy was made and the original is "
            "unchanged. Black out the value in the image itself, or use a copy "
            "of the document that is not a scan."
        )


def _font_is_decodable(font: Any) -> bool:
    """True when a font's string operands decode to matchable characters."""
    try:
        subtype = str(font.get("/Subtype", ""))
        if subtype == "/Type0":
            return False  # CID: bytes are glyph ids, not characters
        enc = font.get("/Encoding")
        if enc is None:
            # No /Encoding on a simple font means the font's BUILT-IN encoding.
            # For the standard 14 and ordinary TrueType text fonts that is
            # ASCII-compatible in practice; a symbolic font is not, and we
            # cannot tell from here, so this is the one benefit of the doubt —
            # and the output verification below is what makes it safe to give.
            return True
        if hasattr(enc, "get"):  # a dictionary, possibly with /Differences
            base = str(enc.get("/BaseEncoding", "/StandardEncoding"))
            return base in _DECODABLE_ENCODINGS
        return str(enc) in _DECODABLE_ENCODINGS
    except Exception:  # noqa: BLE001 — an unreadable font is an unsupported one
        return False


def _iter_form_xobjects(
    container: Any,
    *,
    seen: "set[tuple[int, int]] | None" = None,
    depth: int = 0,
):
    """Yield every referenced ``/Form`` XObject stream under *container*
    (a Page or another Form XObject), with cycle + depth guards."""
    from pikepdf import Stream

    if depth > _MAX_DEPTH:
        return
    if seen is None:
        seen = set()
    try:
        res = container.get("/Resources") or {}
        xobjects = res.get("/XObject") or {}
        keys = list(xobjects.keys())
    except Exception:  # noqa: BLE001
        return
    for key in keys:
        try:
            child = xobjects.get(key)
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(child, Stream):
            continue
        if str(child.get("/Subtype", "")) != "/Form":
            continue
        og = getattr(child, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen:
                continue
            seen.add(og)
        yield child
        yield from _iter_form_xobjects(child, seen=seen, depth=depth + 1)


def _resources_fonts_decodable(container: Any) -> bool:
    try:
        res = container.get("/Resources") or {}
        fonts = res.get("/Font") or {}
        return all(_font_is_decodable(f) for f in fonts.values())
    except Exception:  # noqa: BLE001
        return False


def _page_fonts_decodable(page: Any) -> bool:
    """True when the page AND every ``/Form`` XObject it references use
    decodable simple fonts."""
    if not _resources_fonts_decodable(page):
        return False
    for form in _iter_form_xobjects(page):
        if not _resources_fonts_decodable(form):
            return False
    return True


_STRIP_PUNCT = ".,;:()[]\"'{}<>"


def _norm_tok(word: str) -> str:
    return word.strip().strip(_STRIP_PUNCT).lower()


def _token_matches_word(word_raw: str, tok: str, *, edge: str = "single") -> bool:
    """True when pdfplumber word *word_raw* matches target token *tok*.

    * ``edge == "single"``: single-word target; accepts exact normalized match
      or punctuation-attached token (e.g. ``SSN:123-45-6789``).
    * ``edge == "first"``: first word of a multi-word target; accepts exact
      match or suffix after delimiter (e.g. ``Name:Jane`` for ``Jane``).
    * ``edge == "last"``: last word of a multi-word target; accepts exact
      match or prefix before delimiter (e.g. ``Roe:`` / ``Roe,``).
    * ``edge == "mid"``: interior word of a multi-word target; exact only.
    """
    norm = _norm_tok(word_raw)
    if norm == tok:
        return True
    raw_low = word_raw.strip().lower()
    if edge == "single":
        if len(tok) >= 3 and tok in raw_low:
            return True
        parts = [p.strip(_STRIP_PUNCT) for p in re.split(r"[:=/|]+", raw_low) if p]
        return tok in parts
    if edge == "first":
        parts = [p.strip(_STRIP_PUNCT) for p in re.split(r"[:=/|]+", raw_low) if p]
        return bool(parts) and parts[-1] == tok
    if edge == "last":
        parts = [p.strip(_STRIP_PUNCT) for p in re.split(r"[:=/|]+", raw_low) if p]
        return bool(parts) and parts[0] == tok
    return False


def _word_boxes(path: Path, targets: list[str]) -> dict[int, list[tuple[float, float, float, float]]]:
    """Per-page black-box rectangles for every occurrence of *targets*.

    Coordinates are converted from pdfplumber's top-left origin to PDF user
    space (bottom-left). Matching is case-insensitive and SEQUENCE-AWARE for
    multi-word targets (handling line wraps and punctuation-attached tokens
    like ``SSN:123-45-6789`` without blacking out isolated short words such as
    ``DR`` from ``5059 ALAMANDA DR``).
    """
    import pdfplumber

    single_tokens: set[str] = set()
    multi_seqs: list[tuple[str, ...]] = []
    compact_targets: list[str] = []
    for t in targets:
        raw = str(t).strip()
        if not raw:
            continue
        seq = tuple(tok for part in raw.split() if (tok := _norm_tok(part)))
        if not seq:
            continue
        if len(seq) == 1:
            if len(seq[0]) >= 2:
                single_tokens.add(seq[0])
        else:
            multi_seqs.append(seq)
            joined = "".join(seq)
            if len(joined) >= 4:
                compact_targets.append(joined)
            low_raw = raw.lower()
            if len(low_raw) >= 4:
                compact_targets.append(low_raw)

    boxes: dict[int, list[tuple[float, float, float, float]]] = {}
    if not single_tokens and not multi_seqs:
        return boxes

    def _box_for(w: dict[str, Any], height: float) -> tuple[float, float, float, float]:
        x0, x1 = float(w["x0"]), float(w["x1"])
        top, bottom = float(w["top"]), float(w["bottom"])
        return (
            x0 - _BOX_PAD,
            height - bottom - _BOX_PAD,
            (x1 - x0) + 2 * _BOX_PAD,
            (bottom - top) + 2 * _BOX_PAD,
        )

    with pdfplumber.open(str(path)) as doc:
        for i, page in enumerate(doc.pages):
            height = float(page.height)
            try:
                words = page.extract_words()
            except Exception:  # noqa: BLE001 — a bad page yields no boxes
                words = []
            if not words:
                continue
            matched_idx: set[int] = set()
            n_words = len(words)
            for idx, w in enumerate(words):
                txt = str(w.get("text") or "")
                low = txt.lower()
                if any(_token_matches_word(txt, tok, edge="single") for tok in single_tokens):
                    matched_idx.add(idx)
                    continue
                if any(ct in low for ct in compact_targets):
                    matched_idx.add(idx)
            for seq in multi_seqs:
                m = len(seq)
                if m > n_words:
                    continue
                for start in range(n_words - m + 1):
                    ok = True
                    for offset in range(m):
                        edge = "first" if offset == 0 else ("last" if offset == m - 1 else "mid")
                        if not _token_matches_word(str(words[start + offset].get("text") or ""), seq[offset], edge=edge):
                            ok = False
                            break
                    if ok:
                        for offset in range(m):
                            matched_idx.add(start + offset)
            if matched_idx:
                boxes[i] = [_box_for(words[idx], height) for idx in sorted(matched_idx)]
    return boxes


#: Text render modes that draw nothing (3 = invisible, 7 = invisible + clip).
#: An OCR word layer over a scanned picture is drawn this way; real text over
#: a background picture (a slide export, a statement's security pattern) is
#: not, and is redacted in place as any other page.
_INVISIBLE_MODES = (3, 7)


def _picture_regions(path: Path) -> dict[int, tuple[float, list[tuple[float, float, float, float]]]]:
    """Per page: ``(page area, [picture rectangles])`` in PDF user space
    (``x0, y0, x1, y1``, bottom-left origin, the same space as the boxes from
    :func:`_word_boxes`). Pages that draw no picture are left out.

    pdfplumber reports every image the page draws, including those inside a
    form XObject and inline images, at the size they are DRAWN.
    """
    import pdfplumber

    regions: dict[int, tuple[float, list[tuple[float, float, float, float]]]] = {}
    with pdfplumber.open(str(path)) as doc:
        for i, page in enumerate(doc.pages):
            try:
                images = list(page.images)
            except Exception:  # noqa: BLE001 — unknown pictures are assumed present
                images = None
            height, width = float(page.height), float(page.width)
            if images is None:
                # Could not list the pictures: treat the whole page as one, so
                # a value on it is never called gone on the strength of a box.
                regions[i] = (width * height, [(0.0, 0.0, width, height)])
                continue
            rects = []
            for im in images:
                try:
                    x0, x1 = float(im["x0"]), float(im["x1"])
                    top, bottom = float(im["top"]), float(im["bottom"])
                except Exception:  # noqa: BLE001
                    x0, x1, top, bottom = 0.0, width, 0.0, height
                rects.append((x0, height - bottom, x1, height - top))
            if rects:
                regions[i] = (width * height, rects)
    return regions


def _boxes_on_picture(
    page_boxes: list[tuple[float, float, float, float]],
    region: "tuple[float, list[tuple[float, float, float, float]]] | None",
) -> bool:
    """True when one of a value's boxes lies over a picture on the page."""
    if not region:
        return False
    _page_area, pictures = region
    for bx, by, bw, bh in page_boxes:
        for x0, y0, x1, y1 in pictures:
            if min(bx + bw, x1) > max(bx, x0) and min(by + bh, y1) > max(by, y0):
                return True
    return False


def _render_modes(ops: list[Any]):
    """Yield ``(instruction, text render mode in force)`` for each instruction.
    The mode is graphics state: set by ``Tr``, saved by ``q``, restored by ``Q``."""
    mode = 0
    stack: list[int] = []
    for ins in ops:
        op = str(ins.operator)
        if op == "q":
            stack.append(mode)
        elif op == "Q":
            mode = stack.pop() if stack else 0
        elif op == "Tr":
            try:
                mode = int(ins.operands[0])
            except Exception:  # noqa: BLE001 — a bad operand leaves the mode
                pass
        yield ins, mode


def _draws_invisible_text(ops: list[Any]) -> bool:
    """True when the page shows any text in an invisible render mode: the
    signature of an OCR word layer laid over a scanned picture."""
    return any(
        str(ins.operator) in _TEXT_OPS and mode in _INVISIBLE_MODES
        for ins, mode in _render_modes(ops)
    )


def _invisible_value_hits(ops: list[Any], targets: list[str]) -> int:
    """How many times a target is SHOWN in an invisible render mode on this
    page — a value in an OCR word layer laid over a picture."""
    hits = 0
    low_targets = [v.lower() for v in targets if v]
    for ins, mode in _render_modes(ops):
        if mode not in _INVISIBLE_MODES or str(ins.operator) not in _TEXT_OPS:
            continue
        strings: list[str] = []
        try:
            for operand in ins.operands:
                _operand_strings(operand, strings)
        except Exception:  # noqa: BLE001 — an odd operand counts as nothing
            continue
        hits += sum(1 for text in strings for v in low_targets if v in text.lower())
    return hits


def _map_joined_to_pieces(pieces: list[str], joined: str, masked: str) -> list[str]:
    """Map *masked* back onto the string elements of a ``TJ`` array."""
    if len(pieces) == 1:
        return [masked]
    if len(masked) == len(joined):
        out: list[str] = []
        pos = 0
        for p in pieces:
            out.append(masked[pos : pos + len(p)])
            pos += len(p)
        return out
    # General length-changing case (e.g. style="remove" or "[SSN]"): walk
    # SequenceMatcher opcodes so untouched pieces stay aligned with their kerns
    # and replacement text lands at the starting piece of each changed span.
    offsets: list[tuple[int, int]] = []
    pos = 0
    for p in pieces:
        offsets.append((pos, pos + len(p)))
        pos += len(p)
    chunks: list[list[str]] = [[] for _ in pieces]
    opcodes = difflib.SequenceMatcher(None, joined, masked, autojunk=False).get_opcodes()
    for tag, i1, i2, j1, j2 in opcodes:
        if tag == "equal":
            for pi, (ps, pe) in enumerate(offsets):
                ov_s = max(ps, i1)
                ov_e = min(pe, i2)
                if ov_e > ov_s:
                    chunks[pi].append(joined[ov_s:ov_e])
        elif tag in ("replace", "insert"):
            repl = masked[j1:j2]
            if not repl:
                continue
            target_pi = len(pieces) - 1
            for pi, (ps, pe) in enumerate(offsets):
                if i1 < pe or (i1 == pe and i1 == ps):
                    target_pi = pi
                    break
            chunks[target_pi].append(repl)
    return ["".join(c) for c in chunks]


def _rewrite_mc_value(
    obj: Any, replace: Callable[[str], "tuple[str, int]"], depth: int = 0
) -> tuple[Any, int]:
    """Recursively rewrite ``pikepdf.String`` entries inside inline ``BDC``/``DP``
    property dictionaries (and nested arrays/dicts) without disturbing names or
    numeric ``/MCID`` keys (C15-B1)."""
    from pikepdf import Array, Dictionary, String

    if depth > _MAX_DEPTH:
        return obj, 0
    if isinstance(obj, String):
        masked, n = replace(str(obj))
        return (String(masked), n) if n else (obj, 0)
    if isinstance(obj, Array):
        items = list(obj)
        total = 0
        for idx, item in enumerate(items):
            new_item, n = _rewrite_mc_value(item, replace, depth + 1)
            if n:
                items[idx] = new_item
                total += n
        return (Array(items) if total else obj), total
    if isinstance(obj, Dictionary):
        total = 0
        updated: dict[Any, Any] = {}
        keys = list(obj.keys())
        for key in keys:
            val = obj.get(key)
            new_val, n = _rewrite_mc_value(val, replace, depth + 1)
            updated[key] = new_val
            if n:
                total += n
        if not total:
            return obj, 0
        out_dict = Dictionary()
        for key in keys:
            out_dict[key] = updated[key]
        return out_dict, total
    return obj, 0


def _rewrite_operands(ops: list[Any], replace: Callable[[str], "tuple[str, int]"]):
    """Apply *replace* to every text operand, reconstructing contiguous text
    across kerning-split ``TJ`` arrays, and to inline ``BDC``/``DP`` property
    dictionaries (C15-B1). Returns (new_ops, hits)."""
    from pikepdf import Array, ContentStreamInstruction, Dictionary, Operator, String

    out: list[Any] = []
    hits = 0
    for ins in ops:
        op = str(ins.operator)
        if op in _MARKED_CONTENT_OPS:
            try:
                operands = list(ins.operands)
                mc_hits = 0
                for idx, operand in enumerate(operands):
                    if isinstance(operand, (Dictionary, Array, String)):
                        new_op, n = _rewrite_mc_value(operand, replace)
                        if n:
                            operands[idx] = new_op
                            mc_hits += n
                if mc_hits:
                    hits += mc_hits
                    ins = ContentStreamInstruction(operands, Operator(op))
            except Exception:  # noqa: BLE001 — never corrupt a stream we can't parse
                pass
            out.append(ins)
            continue
        if op not in _TEXT_OPS:
            out.append(ins)
            continue
        try:
            if op in ("Tj", "'", '"'):
                # The string is the LAST operand ('"' takes two numbers first).
                operands = list(ins.operands)
                original = str(operands[-1])
                masked, n = replace(original)
                if n:
                    hits += n
                    operands[-1] = String(masked)
                    ins = ContentStreamInstruction(operands, Operator(op))
            else:  # TJ — an array of strings interleaved with kern numbers
                array = list(ins.operands[0])
                str_indices = [
                    j for j, item in enumerate(array) if isinstance(item, String)
                ]
                if str_indices:
                    pieces = [str(array[j]) for j in str_indices]
                    joined = "".join(pieces)
                    masked, n = replace(joined)
                    if n:
                        hits += n
                        mapped = _map_joined_to_pieces(pieces, joined, masked)
                        for j, new_piece in zip(str_indices, mapped):
                            array[j] = String(new_piece)
                        ins = ContentStreamInstruction([array], Operator("TJ"))
        except Exception:  # noqa: BLE001 — never corrupt a stream we can't parse
            pass
        out.append(ins)
    return out, hits


def _black_box_ops(boxes: list[tuple[float, float, float, float]]) -> bytes:
    """Content-stream fragment painting opaque rectangles, appended last."""
    parts = ["\nq 0 0 0 rg\n"]
    for x, y, w, h in boxes:
        parts.append(f"{x:.2f} {y:.2f} {w:.2f} {h:.2f} re f\n")
    parts.append("Q\n")
    return "".join(parts).encode("ascii")


def redact_pdf(
    src: Path,
    dst: Path,
    *,
    values: list[str],
    replacement: Callable[[str], str] | None = None,
    draw_boxes: bool = True,
) -> dict[str, int]:
    """Remove *values* from *src* IN PLACE, writing *dst*. Layout survives.

    *replacement* maps a matched value to the text left behind (the caller's
    style: same-width blanks, a ``[SSN]`` label, or ""). Default is spaces,
    which keeps the surrounding line's spacing closest to the original.

    Raises :class:`UnsupportedPdf` when the fonts cannot be matched,
    :class:`ValueOnPicture` when a value sits on a picture (a scanned page),
    and :class:`RedactionUnverified` when the written file still contains a
    target. All leave *dst* absent; the caller chooses what to do instead.
    """
    from pikepdf import Pdf, parse_content_stream, unparse_content_stream

    targets = [str(v) for v in values if str(v).strip()]
    if not targets:
        raise ValueError("no values to redact")
    # Longest first: redacting "GIORDANO" before "NICHOLAS GIORDANO" would leave
    # the first name sitting on the page.
    targets.sort(key=len, reverse=True)
    blank = replacement or (lambda v: " " * len(v))

    counts: dict[str, int] = {}
    # Case-insensitive matching (aligned with _verify), longest target first.
    compiled = [(value, re.compile(re.escape(value), re.IGNORECASE)) for value in targets]

    def _replace(text: str) -> tuple[str, int]:
        hits = 0
        for value, rx in compiled:
            if not value:
                continue
            repl_str = blank(value)
            new_text, n = rx.subn(lambda _m, r=repl_str: r, text)
            if n:
                text = new_text
                counts[value] = counts.get(value, 0) + n
                hits += n
        return text, hits

    with Pdf.open(str(src)) as pdf:
        # Check fonts and invisible-text layers via pikepdf BEFORE opening
        # pdfplumber (_word_boxes / _picture_regions):
        # * An undecodable digital PDF (no invisible text layer on any page)
        #   fails fast with UnsupportedPdf without paying for pdfplumber.
        # * A searchable scan (invisible text layer, often with CID fonts)
        #   still checks ValueOnPicture FIRST so it is refused rather than sent
        #   to the rebuild.
        page_ops: dict[int, list[Any]] = {}
        form_ops_by_page: dict[int, list[list[Any]]] = {}
        invisible_pages: set[int] = set()
        decodable_all = True
        for index, page in enumerate(pdf.pages):
            if not _page_fonts_decodable(page):
                decodable_all = False
            try:
                ops = list(parse_content_stream(page))
                page_ops[index] = ops
                if _draws_invisible_text(ops):
                    invisible_pages.add(index)
                for form in _iter_form_xobjects(page):
                    try:
                        fops = list(parse_content_stream(form))
                        form_ops_by_page.setdefault(index, []).append(fops)
                        if _draws_invisible_text(fops):
                            invisible_pages.add(index)
                    except Exception:  # noqa: BLE001
                        continue
            except Exception:  # noqa: BLE001 — handled in the rewrite loop
                pass

        if not decodable_all and not invisible_pages:
            emb_state: dict[str, bool] = {"truncated": False}
            emb_hits = _embedded_file_hits(pdf, targets, _state=emb_state)
            if emb_hits:
                shown = ", ".join(repr(s) for s in emb_hits[:3])
                raise EmbeddedFileContainsTarget(
                    f"this PDF has an embedded file holding {len(emb_hits)} value(s) "
                    f"you asked to remove ({shown}), which cannot be redacted in place, "
                    "so no redacted copy was kept. The original is unchanged."
                )
            if emb_state["truncated"]:
                raise EmbeddedFileContainsTarget(
                    "this PDF has an embedded file that could not be fully inspected "
                    "(it exceeds safety limits or is unreadable), so no redacted copy "
                    "was kept. The original is unchanged."
                )
            raise UnsupportedPdf(
                "this PDF uses fonts whose text cannot be matched reliably "
                "(embedded CID/Type0 or a symbolic encoding)"
            )

        # Where each value is drawn, and where the pictures are. Both are needed
        # even without boxes: a value on a picture is still in the picture.
        boxes = _word_boxes(src, targets)
        pictures = _picture_regions(src)

        on_picture: list[int] = []
        for index in sorted(invisible_pages):
            if _boxes_on_picture(boxes.get(index, []), pictures.get(index)):
                on_picture.append(index + 1)
            elif index in pictures and (
                _invisible_value_hits(page_ops.get(index, []), targets)
                or any(
                    _invisible_value_hits(fops, targets)
                    for fops in form_ops_by_page.get(index, ())
                )
            ):
                on_picture.append(index + 1)
        if on_picture:
            raise ValueOnPicture(on_picture)

        emb_state2: dict[str, bool] = {"truncated": False}
        emb_hits = _embedded_file_hits(pdf, targets, _state=emb_state2)
        if emb_hits:
            shown = ", ".join(repr(s) for s in emb_hits[:3])
            raise EmbeddedFileContainsTarget(
                f"this PDF has an embedded file holding {len(emb_hits)} value(s) "
                f"you asked to remove ({shown}), which cannot be redacted in place, "
                "so no redacted copy was kept. The original is unchanged."
            )
        if emb_state2["truncated"]:
            raise EmbeddedFileContainsTarget(
                "this PDF has an embedded file that could not be fully inspected "
                "(it exceeds safety limits or is unreadable), so no redacted copy "
                "was kept. The original is unchanged."
            )

        if not decodable_all:
            raise UnsupportedPdf(
                "this PDF uses fonts whose text cannot be matched reliably "
                "(embedded CID/Type0 or a symbolic encoding)"
            )

        rewritten_forms: set[tuple[int, int]] = set()
        for index, page in enumerate(pdf.pages):
            try:
                ops = page_ops.get(index)
                if ops is None:
                    ops = list(parse_content_stream(page))
            except Exception as exc:  # noqa: BLE001
                raise UnsupportedPdf(f"unreadable page content: {exc}") from exc
            if index in pictures and _invisible_value_hits(ops, targets):
                # A value in an invisible word layer the word boxes missed, on
                # a page that shows a picture: the picture may show it.
                on_picture.append(index + 1)
                continue
            new_ops, _hits = _rewrite_operands(ops, _replace)
            body = unparse_content_stream(new_ops)
            if draw_boxes and boxes.get(index):
                body = body + _black_box_ops(boxes[index])
            page.Contents = pdf.make_stream(body)

            # Rewrite referenced /Form XObjects (with cycle + depth guard via
            # _iter_form_xobjects, deduplicated across pages by objgen).
            for form in _iter_form_xobjects(page):
                og = getattr(form, "objgen", (0, 0))
                if og != (0, 0):
                    if og in rewritten_forms:
                        continue
                    rewritten_forms.add(og)
                try:
                    fops = list(parse_content_stream(form))
                except Exception as exc:  # noqa: BLE001
                    raise UnsupportedPdf(f"unreadable form XObject content: {exc}") from exc
                if index in pictures and _invisible_value_hits(fops, targets):
                    on_picture.append(index + 1)
                    continue
                new_fops, fhits = _rewrite_operands(fops, _replace)
                if fhits:
                    form.write(unparse_content_stream(new_fops))

        if on_picture:
            raise ValueOnPicture(on_picture)
        # FORM FIELDS AND NOTES (v1.499.3). A filled field keeps its value in
        # /V and draws it from its own appearance stream, outside the page
        # content above — a filled SSN field survived "verified" redaction.
        _redact_forms_and_notes(pdf, _replace)
        for matched_meta in _scrub_metadata(pdf, _replace, targets):
            counts[matched_meta] = counts.get(matched_meta, 0) + 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        pdf.save(str(dst))

    _verify(dst, targets)
    return counts


def strip_metadata_and_uris(
    src: Path,
    dst: Path,
    *,
    values: list[str],
    replacement: Callable[[str], str] | None = None,
) -> dict[str, int]:
    """Scrub document metadata (``/Info``, XMP ``/Metadata``) and annotation
    ``/URI`` actions for *values* without touching page content streams. Used
    as a confirmed-mode fallback on PDFs whose page fonts cannot be rewritten
    in place before running :func:`_verify`."""
    from pikepdf import Array, Dictionary, Pdf, String

    targets = [str(v) for v in values if str(v).strip()]
    targets.sort(key=len, reverse=True)
    blank = replacement or (lambda v: " " * len(v))
    counts: dict[str, int] = {}
    compiled = [(value, re.compile(re.escape(value), re.IGNORECASE)) for value in targets]

    def _replace(text: str) -> tuple[str, int]:
        hits = 0
        for value, rx in compiled:
            if not value:
                continue
            repl_str = blank(value)
            new_text, n = rx.subn(lambda _m, r=repl_str: r, text)
            if n:
                text = new_text
                counts[value] = counts.get(value, 0) + n
                hits += n
        return text, hits

    def _scrub_action(node: Any, depth: int = 0) -> None:
        if depth > _MAX_DEPTH or not isinstance(node, Dictionary):
            return
        uri = node.get("/URI")
        if isinstance(uri, String):
            masked, n = _replace(str(uri))
            if n:
                node["/URI"] = String(masked)
        nxt = node.get("/Next")
        if isinstance(nxt, Dictionary):
            _scrub_action(nxt, depth + 1)
        elif isinstance(nxt, Array):
            for item in nxt:
                _scrub_action(item, depth + 1)

    with Pdf.open(str(src)) as pdf:
        for annot in _iter_annots(pdf):
            _scrub_action(annot.get("/A"))
            uri = annot.get("/URI")
            if isinstance(uri, String):
                masked, n = _replace(str(uri))
                if n:
                    annot["/URI"] = String(masked)
        for matched_meta in _scrub_metadata(pdf, _replace, targets):
            counts[matched_meta] = counts.get(matched_meta, 0) + 1
        dst.parent.mkdir(parents=True, exist_ok=True)
        pdf.save(str(dst))
    return counts


# ------------------------------------------------- form fields and notes ---
#
# A filled form keeps what was typed OUTSIDE the page content: the field's
# value (/V, and its default /DV) and the field's drawn appearance (/AP), and
# a comment keeps its words in /Contents and its own appearance. pdfplumber's
# page text sees none of it, so before v1.499.3 a filled SSN field was never
# scanned, never redacted, and the note still said "verified gone".

#: Annotation / field keys whose STRING (or string-array) value is text the
#: user or screen reader can see (C9-B4: includes comment author /T, subject
#: /Subj, AcroForm tooltip /TU, and dropdown choices /Opt).
_TEXT_KEYS = ("/V", "/DV", "/Contents", "/RC", "/T", "/Subj", "/TU", "/Opt")
#: AcroForm field-tree keys scrubbed on every field node (widgets inherit /T
#: from annotations too; parent fields also hold /TU and /Opt).
_FIELD_TEXT_KEYS = ("/V", "/DV", "/TU", "/Opt")
#: Digital signature dictionary (/Type /Sig, ISO 32000-1 §12.8.1 Table 252)
#: text metadata fields that commonly hold signer names, SSNs, and emails (C12-B1).
_SIG_TEXT_KEYS = ("/Name", "/Reason", "/Location", "/ContactInfo", "/M")
#: Tagged-PDF /StructTreeRoot accessibility text keys (ISO 32000-1 §14.9).
_STRUCT_TEXT_KEYS = ("/Alt", "/ActualText", "/E", "/T")
#: /Filespec metadata keys for PDF attachments (/Names/EmbeddedFiles & /FileAttachment).
_FILESPEC_TEXT_KEYS = ("/F", "/UF", "/Desc", "/DOS", "/Mac", "/Unix")
#: Non-JS PDF action dictionary string keys (/URI, /Launch, /SubmitForm, /GoToR, /GoToE; C13-B3).
_ACTION_TEXT_KEYS = ("/URI", "/UF", "/P", "/D")
#: Windows-specific /Launch /Win dictionary string keys (ISO 32000-1 §12.6.4.5).
_LAUNCH_WIN_KEYS = ("/F", "/D", "/P", "/O")
#: Action /S subtypes whose string/filespec fields may hold client identifiers.
_NON_JS_ACTION_SUBTYPES = frozenset({
    "/URI",
    "/Launch",
    "/SubmitForm",
    "/GoToR",
    "/GoToE",
    "/GoTo",
    "/Named",
    "/Hide",
})

#: How deep a field tree or an appearance's nested forms are followed.
_MAX_DEPTH = 12
#: Outline bookmark tree limits (C8-B12): siblings walk at the same depth so
#: flat packets with hundreds of bookmarks are never truncated.
_MAX_OUTLINE_DEPTH = 32
_MAX_OUTLINE_NODES = 10_000
#: Tagged-PDF /StructTreeRoot walk limits (C9-B4).
_MAX_STRUCT_DEPTH = 64
_MAX_STRUCT_NODES = 50_000
#: Embedded-file decode caps (C9-B2, C14-B3).
_MAX_EMBEDDED_SCAN_BYTES = 4 * 1024 * 1024
_MAX_EMBEDDED_VERIFY_BYTES = 16 * 1024 * 1024
_MAX_EMBEDDED_ZIP_ENTRIES = 64
_MAX_EMBED_DEPTH = 3
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_PDF_NAME_HEX_RE = re.compile(rb"#([0-9A-Fa-f]{2})")


def _decode_pdf_name(name_obj: Any) -> str:
    """Decode a PDF ``Name`` object (or dictionary key string) to plain text,
    stripping the leading ``/`` and expanding ``#XX`` PDF hex escapes (C14-B2)."""
    s = str(name_obj)
    if s.startswith("/"):
        s = s[1:]
    if "#" not in s:
        return s
    try:
        raw_b = s.encode("latin-1", errors="ignore")
        decoded_b = _PDF_NAME_HEX_RE.sub(lambda m: bytes([int(m.group(1), 16)]), raw_b)
        return decoded_b.decode("utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        return s


def _pdf_name_texts(name_obj: Any) -> list[str]:
    """Return non-empty decoded (and raw, if different) text variants of a PDF
    ``Name`` object or key string (C14-B2)."""
    s = str(name_obj)
    raw = s[1:] if s.startswith("/") else s
    dec = _decode_pdf_name(name_obj)
    out: list[str] = []
    if dec:
        out.append(dec)
    if raw and raw != dec:
        out.append(raw)
    return out


def _dest_texts(dest_obj: Any, depth: int = 0) -> list[str]:
    """Extract matchable text from a PDF destination (``Name``, ``String``,
    explicit ``Array`` containing strings, or destination ``Dictionary`` with
    ``/D``, ISO 32000-1 §12.3.2, C14-B2)."""
    from pikepdf import Array, Dictionary, Name, String

    if dest_obj is None or depth > _MAX_DEPTH:
        return []
    out: list[str] = []
    if isinstance(dest_obj, Name):
        out.extend(_pdf_name_texts(dest_obj))
    elif isinstance(dest_obj, String):
        val = str(dest_obj)
        if val:
            out.append(val)
    elif isinstance(dest_obj, Array):
        for item in dest_obj:
            if isinstance(item, String):
                val = str(item)
                if val:
                    out.append(val)
            elif isinstance(item, Array):
                out.extend(_dest_texts(item, depth + 1))
    elif isinstance(dest_obj, Dictionary):
        try:
            d_val = dest_obj.get("/D")
        except Exception:  # noqa: BLE001
            d_val = None
        if d_val is not None:
            out.extend(_dest_texts(d_val, depth + 1))
    return out


def _iter_struct_elems(pdf: Any):
    """Yield every structure element dictionary under ``/StructTreeRoot`` via
    ``/K`` (single dictionary, array of dictionaries, or nested arrays),
    cycle-guarded by ``objgen`` and bounded in depth and node count (C9-B4)."""
    from pikepdf import Array, Dictionary

    try:
        tree_root = pdf.Root.get("/StructTreeRoot")
    except Exception:  # noqa: BLE001
        return
    if not isinstance(tree_root, Dictionary):
        return
    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()
    stack: list[tuple[Any, int]] = [(tree_root, 0)]
    visited = 0
    while stack and visited < _MAX_STRUCT_NODES:
        node, depth = stack.pop()
        if depth > _MAX_STRUCT_DEPTH:
            continue
        if isinstance(node, Array):
            for item in reversed(list(node)):
                if isinstance(item, (Dictionary, Array)):
                    stack.append((item, depth))
            continue
        if not isinstance(node, Dictionary):
            continue
        og = getattr(node, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                continue
            seen_og.add(og)
        else:
            nid = id(node)
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
        visited += 1
        yield node
        if depth + 1 <= _MAX_STRUCT_DEPTH:
            try:
                kids = node.get("/K")
            except Exception:  # noqa: BLE001
                kids = None
            if isinstance(kids, Dictionary):
                stack.append((kids, depth + 1))
            elif isinstance(kids, Array):
                for item in reversed(list(kids)):
                    if isinstance(item, (Dictionary, Array)):
                        stack.append((item, depth + 1))


def _iter_name_tree_nodes(pdf: Any, tree_name: str):
    """Yield every unique node ``Dictionary`` in ``/Root -> /Names -> <tree_name>``
    (cycle-guarded and bounded, C9-B2, C14-B2)."""
    from pikepdf import Array, Dictionary

    try:
        names_dict = pdf.Root.get("/Names")
        if not isinstance(names_dict, Dictionary):
            return
        tree = names_dict.get(tree_name)
    except Exception:  # noqa: BLE001
        return
    if not isinstance(tree, Dictionary):
        return
    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()
    stack: list[tuple[Any, int]] = [(tree, 0)]
    visited = 0
    while stack and visited < _MAX_OUTLINE_NODES:
        node, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth > _MAX_OUTLINE_DEPTH:
            continue
        og = getattr(node, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                continue
            seen_og.add(og)
        else:
            nid = id(node)
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
        visited += 1
        yield node
        if depth + 1 <= _MAX_OUTLINE_DEPTH:
            try:
                kids = node.get("/Kids")
                if isinstance(kids, Array):
                    for kid in reversed(list(kids)):
                        if isinstance(kid, Dictionary):
                            stack.append((kid, depth + 1))
            except Exception:  # noqa: BLE001
                pass


def _iter_name_tree_entries(pdf: Any, tree_name: str):
    """Yield ``(names_array, key_index, key_obj, value_obj)`` for every entry
    in ``/Root -> /Names -> <tree_name>`` (handling ``/Names`` and recursive
    ``/Kids`` name-tree nodes, cycle-guarded and bounded, C9-B2, C14-B2)."""
    from pikepdf import Array

    for node in _iter_name_tree_nodes(pdf, tree_name):
        try:
            names_arr = node.get("/Names")
            if isinstance(names_arr, Array):
                n_len = len(names_arr)
                for idx in range(0, n_len - 1, 2):
                    yield names_arr, idx, names_arr[idx], names_arr[idx + 1]
        except Exception:  # noqa: BLE001
            pass


def _iter_embedded_name_tree_entries(pdf: Any):
    """Yield ``(names_array, key_index, key_obj, value_obj)`` for every entry
    in ``/Root -> /Names -> /EmbeddedFiles`` (C9-B2)."""
    yield from _iter_name_tree_entries(pdf, "/EmbeddedFiles")


def _iter_filespecs(pdf: Any):
    """Yield every unique ``/Filespec`` dictionary reachable from
    ``/Names/EmbeddedFiles``, ``/FileAttachment`` annotations (``/FS``), or
    direct objects in ``pdf.objects`` (C9-B2)."""
    from pikepdf import Dictionary

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()

    def _fresh(obj: Any) -> bool:
        if not isinstance(obj, Dictionary):
            return False
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                return False
            seen_og.add(og)
            return True
        nid = id(obj)
        if nid in seen_ids:
            return False
        seen_ids.add(nid)
        return True

    for _arr, _idx, _k, val in _iter_embedded_name_tree_entries(pdf):
        if _fresh(val):
            yield val
    for annot in _iter_annots(pdf):
        try:
            fs = annot.get("/FS")
        except Exception:  # noqa: BLE001
            fs = None
        if _fresh(fs):
            yield fs
    for obj in pdf.objects:
        if not isinstance(obj, Dictionary):
            continue
        try:
            is_fs = str(obj.get("/Type", "")) == "/Filespec" or isinstance(
                obj.get("/EF"), Dictionary
            )
        except Exception:  # noqa: BLE001
            is_fs = False
        if is_fs and _fresh(obj):
            yield obj


def _iter_embedded_file_streams(pdf: Any):
    """Yield every unique embedded-file ``Stream`` referenced via ``/Filespec``
    ``/EF`` dictionaries or tagged ``/Type /EmbeddedFile`` in ``pdf.objects``
    (C9-B2)."""
    from pikepdf import Dictionary, Stream

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()

    def _fresh(obj: Any) -> bool:
        if not isinstance(obj, Stream):
            return False
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                return False
            seen_og.add(og)
            return True
        nid = id(obj)
        if nid in seen_ids:
            return False
        seen_ids.add(nid)
        return True

    for fs in _iter_filespecs(pdf):
        try:
            ef = fs.get("/EF")
        except Exception:  # noqa: BLE001
            ef = None
        if isinstance(ef, Dictionary):
            for key in list(ef.keys()):
                try:
                    stream = ef.get(key)
                except Exception:  # noqa: BLE001
                    continue
                if _fresh(stream):
                    yield stream
    for obj in pdf.objects:
        if not isinstance(obj, Stream):
            continue
        try:
            if str(obj.get("/Type", "")) == "/EmbeddedFile" and _fresh(obj):
                yield obj
        except Exception:  # noqa: BLE001
            continue


def _pdf_bytes_texts(
    raw: bytes,
    *,
    for_scan: bool = False,
    _depth: int = 0,
    _budget: list[int] | None = None,
    _state: dict[str, bool] | None = None,
) -> list[str]:
    """Extract text and every PDF string from raw PDF bytes (bounded depth/size).

    Shared by PDF embedded-file verification (C9-B2, C14-B3) and Office
    embedded-PDF / OLE2 scanning and read-back verification (C10-B1, C14-B1).
    Sets ``_state["truncated"] = True`` whenever recursion depth, byte limits,
    or unreadable/corrupt PDF data prevent complete inspection.
    """
    import io

    if not raw:
        return []
    if raw.lstrip()[:5] != b"%PDF-":
        return []
    cap = _MAX_EMBEDDED_SCAN_BYTES if for_scan else _MAX_EMBEDDED_VERIFY_BYTES
    if _depth >= _MAX_EMBED_DEPTH or len(raw) > cap:
        if _state is not None:
            _state["truncated"] = True
        return []
    out: list[str] = []
    chunk = raw[:cap]
    try:
        from pikepdf import Pdf

        with Pdf.open(io.BytesIO(raw)) as sub_pdf:
            out.extend(_form_and_note_text(sub_pdf))
            out.extend(_catalog_structure_texts(sub_pdf))
            out.extend(
                _every_string_in(
                    sub_pdf,
                    _embed_depth=_depth + 1,
                    _embed_state=_state,
                    _embed_budget=_budget,
                )
            )
    except Exception:  # noqa: BLE001
        if _state is not None:
            _state["truncated"] = True
        if not for_scan:
            out.append(chunk.decode("utf-8", errors="ignore"))
            out.append(chunk.decode("utf-16-le", errors="ignore"))
    try:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(raw)) as pl_pdf:
            for page in pl_pdf.pages[:50]:
                pt = page.extract_text() or ""
                if pt:
                    out.append(pt)
    except Exception:  # noqa: BLE001
        pass
    return out


def _embedded_bytes_texts(
    raw: bytes,
    *,
    for_scan: bool = False,
    _depth: int = 0,
    _budget: list[int] | None = None,
    _state: dict[str, bool] | None = None,
) -> list[str]:
    """Recursively decode text from raw embedded-file bytes (ZIP, nested PDF,
    OLE2/CFBF, XML, UTF-8/UTF-16), setting ``_state["truncated"] = True``
    whenever safety caps or unreadable/corrupt archives prevent complete
    inspection (C9-B2, C14-B3)."""
    import io
    import zipfile

    if not raw:
        return []
    cap = _MAX_EMBEDDED_SCAN_BYTES if for_scan else _MAX_EMBEDDED_VERIFY_BYTES
    if _budget is None:
        _budget = [cap]
    if len(raw) > cap and _state is not None:
        _state["truncated"] = True
    chunk = raw[:cap]
    out: list[str] = []

    if chunk[:2] == b"PK":
        if _depth >= _MAX_EMBED_DEPTH:
            if _state is not None and (
                raw[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
                or b"\x00" in raw
            ):
                _state["truncated"] = True
            return out
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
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
                            data = zfh.read(rem + 1)
                    except Exception:  # noqa: BLE001 — encrypted or corrupt ZIP entry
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
                    if not data:
                        continue
                    low = info.filename.lower()
                    if low.endswith((".xml", ".rels", ".vml")):
                        out.extend(_xmp_text_pieces(data))
                    elif data.lstrip()[:5] == b"%PDF-":
                        out.extend(
                            _pdf_bytes_texts(
                                data,
                                for_scan=for_scan,
                                _depth=_depth + 1,
                                _budget=_budget,
                                _state=_state,
                            )
                        )
                    elif data[:2] == b"PK":
                        out.extend(
                            _embedded_bytes_texts(
                                data,
                                for_scan=for_scan,
                                _depth=_depth + 1,
                                _budget=_budget,
                                _state=_state,
                            )
                        )
                    elif data[:8] == _OLE2_MAGIC:
                        from . import redact as _redact

                        out.extend(
                            _redact._ole2_embedded_texts(
                                data,
                                for_scan=for_scan,
                                depth=_depth + 1,
                                _budget=_budget,
                                _state=_state,
                            )
                        )
                    elif b"\x00" not in data:
                        out.append(data.decode("utf-8", errors="replace"))
                    elif data[:2] in (b"\xff\xfe", b"\xfe\xff"):
                        try:
                            decoded = data.decode("utf-16", errors="replace")
                            if decoded:
                                out.append(decoded)
                        except Exception:  # noqa: BLE001
                            pass
                    elif not for_scan:
                        out.append(data.decode("utf-8", errors="ignore"))
                        out.append(data.decode("utf-16-le", errors="ignore"))
        except zipfile.BadZipFile:
            if b"\x00" not in chunk and len(raw) <= cap:
                text = chunk.decode("utf-8", errors="replace")
                if text:
                    out.append(text)
            else:
                if _state is not None:
                    _state["truncated"] = True
                if not for_scan:
                    out.append(chunk.decode("utf-8", errors="ignore"))
                    out.append(chunk.decode("utf-16-le", errors="ignore"))
        except Exception:  # noqa: BLE001
            if _state is not None:
                _state["truncated"] = True
            if not for_scan:
                out.append(chunk.decode("utf-8", errors="ignore"))
                out.append(chunk.decode("utf-16-le", errors="ignore"))
        return out

    if chunk.lstrip()[:5] == b"%PDF-":
        return _pdf_bytes_texts(
            raw, for_scan=for_scan, _depth=_depth, _budget=_budget, _state=_state
        )

    if chunk[:8] == _OLE2_MAGIC:
        from . import redact as _redact

        return _redact._ole2_embedded_texts(
            raw, for_scan=for_scan, depth=_depth, _budget=_budget, _state=_state
        )

    if b"\x00" not in chunk:
        text = chunk.decode("utf-8", errors="replace")
        if text:
            out.append(text)
            head = text[:200].lower()
            if "<" in text and ("<?xml" in head or "</" in text):
                out.extend(_xmp_text_pieces(chunk))
        return out
    if chunk[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            decoded = chunk.decode("utf-16", errors="replace")
            if decoded:
                out.append(decoded)
        except Exception:  # noqa: BLE001
            pass
        return out
    if not for_scan:
        out.append(chunk.decode("utf-8", errors="ignore"))
        out.append(chunk.decode("utf-16-le", errors="ignore"))
    return out


def _embedded_stream_texts(
    stream: Any,
    *,
    for_scan: bool = False,
    _depth: int = 0,
    _budget: list[int] | None = None,
    _state: dict[str, bool] | None = None,
) -> list[str]:
    """Decode text from an embedded file stream for scan or read-back
    verification (C9-B2, C14-B3)."""
    try:
        raw = stream.read_bytes()
    except Exception:  # noqa: BLE001
        if _state is not None:
            _state["truncated"] = True
        return []
    return _embedded_bytes_texts(
        raw, for_scan=for_scan, _depth=_depth, _budget=_budget, _state=_state
    )


def _has_uninspectable_embedded_files(path: Path) -> bool:
    """Return True when *path* contains an embedded file whose contents exceed
    inspection depth/entry/byte limits or fail decompression/parsing (C14-B3)."""
    from pikepdf import Pdf

    try:
        with Pdf.open(str(path)) as pdf:
            state: dict[str, bool] = {"truncated": False}
            for stream in _iter_embedded_file_streams(pdf):
                _embedded_stream_texts(stream, for_scan=False, _depth=0, _state=state)
                if state["truncated"]:
                    return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _embedded_file_hits(
    pdf: Any, targets: list[str], *, _state: dict[str, bool] | None = None
) -> list[str]:
    """Return any target values present in an embedded file stream of *pdf*
    (C9-B2, C14-B3). When *_state* is supplied, sets ``_state["truncated"] = True``
    if any embedded attachment cannot be completely inspected."""
    if not targets and _state is None:
        return []
    matched: list[str] = []
    seen_targets: set[str] = set()
    for stream in _iter_embedded_file_streams(pdf):
        pieces = _embedded_stream_texts(stream, for_scan=False, _state=_state)
        hay = [" ".join(p.split()).lower() for p in pieces if p]
        try:
            raw_low = stream.read_bytes().lower()
        except Exception:  # noqa: BLE001
            raw_low = b""
            if _state is not None:
                _state["truncated"] = True
        for t in targets:
            if t in seen_targets:
                continue
            needle = " ".join(t.split()).lower()
            if not needle:
                continue
            found = any(needle in h for h in hay)
            if not found and raw_low and len(needle) >= 6:
                found = (
                    needle.encode("utf-8") in raw_low
                    or needle.encode("utf-16-le") in raw_low
                )
            if found:
                seen_targets.add(t)
                matched.append(t)
    return matched


def _iter_pdf_actions(pdf: Any):
    """Yield every unique action dictionary reachable from ``/Root /OpenAction``,
    ``/Root /AA``, page/annot/field ``/A`` & ``/AA``, outline ``/A``, or direct
    action dictionaries in ``pdf.objects``, following ``/Next`` chains
    (cycle-guarded and bounded, C13-B3)."""
    from pikepdf import Array, Dictionary

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()
    stack: list[tuple[Any, int]] = []
    visited = 0

    def _push(obj: Any, depth: int = 0) -> None:
        if isinstance(obj, Dictionary) and depth <= _MAX_OUTLINE_DEPTH:
            stack.append((obj, depth))

    def _push_aa(holder: Any) -> None:
        if not isinstance(holder, Dictionary):
            return
        try:
            aa = holder.get("/AA")
        except Exception:  # noqa: BLE001
            aa = None
        if isinstance(aa, Dictionary):
            for k in list(aa.keys()):
                try:
                    _push(aa.get(k), 0)
                except Exception:  # noqa: BLE001
                    continue

    try:
        _push(pdf.Root.get("/OpenAction"), 0)
        _push_aa(pdf.Root)
    except Exception:  # noqa: BLE001
        pass
    try:
        for page in pdf.pages:
            _push_aa(page.obj)
        for annot in _iter_annots(pdf):
            _push(annot.get("/A"), 0)
            _push_aa(annot)
        for field in _iter_fields(pdf):
            _push(field.get("/A"), 0)
            _push_aa(field)
        for item in _iter_outline_items(pdf):
            _push(item.get("/A"), 0)
    except Exception:  # noqa: BLE001
        pass
    try:
        for obj in pdf.objects:
            if not isinstance(obj, Dictionary):
                continue
            if "/AA" in obj:
                _push_aa(obj)
            sub = str(obj.get("/S", ""))
            if sub in _NON_JS_ACTION_SUBTYPES or "/URI" in obj:
                _push(obj, 0)
    except Exception:  # noqa: BLE001
        pass

    while stack and visited < _MAX_OUTLINE_NODES:
        node, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth > _MAX_OUTLINE_DEPTH:
            continue
        og = getattr(node, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                continue
            seen_og.add(og)
        else:
            nid = id(node)
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
        visited += 1
        yield node
        try:
            nxt = node.get("/Next")
        except Exception:  # noqa: BLE001
            nxt = None
        if isinstance(nxt, Dictionary):
            _push(nxt, depth + 1)
        elif isinstance(nxt, Array):
            for item in nxt:
                _push(item, depth + 1)


def _iter_ocg_dicts(pdf: Any):
    """Yield every unique Optional Content Group dictionary from
    ``/Root /OCProperties /OCGs`` or ``/Type /OCG`` objects (C13-B3)."""
    from pikepdf import Array, Dictionary

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()

    def _fresh(obj: Any) -> bool:
        if not isinstance(obj, Dictionary):
            return False
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                return False
            seen_og.add(og)
            return True
        nid = id(obj)
        if nid in seen_ids:
            return False
        seen_ids.add(nid)
        return True

    try:
        ocp = pdf.Root.get("/OCProperties")
        if isinstance(ocp, Dictionary):
            ocgs = ocp.get("/OCGs")
            if isinstance(ocgs, Array):
                for item in ocgs:
                    if _fresh(item):
                        yield item
            elif _fresh(ocgs):
                yield ocgs
    except Exception:  # noqa: BLE001
        pass
    try:
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and str(obj.get("/Type", "")) == "/OCG":
                if _fresh(obj):
                    yield obj
    except Exception:  # noqa: BLE001
        pass


def _iter_oc_config_dicts(pdf: Any):
    """Yield ``/OCProperties /D`` and ``/OCProperties /Configs`` dictionaries (C13-B3)."""
    from pikepdf import Array, Dictionary

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()

    def _fresh(obj: Any) -> bool:
        if not isinstance(obj, Dictionary):
            return False
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                return False
            seen_og.add(og)
            return True
        nid = id(obj)
        if nid in seen_ids:
            return False
        seen_ids.add(nid)
        return True

    try:
        ocp = pdf.Root.get("/OCProperties")
        if not isinstance(ocp, Dictionary):
            return
        d_cfg = ocp.get("/D")
        if _fresh(d_cfg):
            yield d_cfg
        cfgs = ocp.get("/Configs")
        if isinstance(cfgs, Array):
            for cfg in cfgs:
                if _fresh(cfg):
                    yield cfg
    except Exception:  # noqa: BLE001
        pass


def _iter_page_label_dicts(pdf: Any):
    """Yield every page-label dictionary under ``/Root /PageLabels`` (number tree
    walking ``/Nums`` and ``/Kids``, cycle-guarded and bounded, C13-B3)."""
    from pikepdf import Array, Dictionary

    try:
        pl = pdf.Root.get("/PageLabels")
    except Exception:  # noqa: BLE001
        return
    if not isinstance(pl, Dictionary):
        return
    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()
    stack: list[tuple[Any, int]] = [(pl, 0)]
    visited = 0
    while stack and visited < _MAX_OUTLINE_NODES:
        node, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth > _MAX_OUTLINE_DEPTH:
            continue
        og = getattr(node, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                continue
            seen_og.add(og)
        else:
            nid = id(node)
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
        visited += 1
        try:
            nums = node.get("/Nums")
            if isinstance(nums, Array):
                for idx in range(1, len(nums), 2):
                    entry = nums[idx]
                    if isinstance(entry, Dictionary):
                        yield entry
        except Exception:  # noqa: BLE001
            pass
        if depth + 1 <= _MAX_OUTLINE_DEPTH:
            try:
                kids = node.get("/Kids")
                if isinstance(kids, Array):
                    for kid in reversed(list(kids)):
                        if isinstance(kid, Dictionary):
                            stack.append((kid, depth + 1))
            except Exception:  # noqa: BLE001
                pass


def _iter_thread_info_dicts(pdf: Any):
    """Yield every article thread ``/I`` information dictionary under
    ``/Root /Threads`` or ``/Type /Thread`` objects (C13-B3)."""
    from pikepdf import Array, Dictionary

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()

    def _fresh(obj: Any) -> bool:
        if not isinstance(obj, Dictionary):
            return False
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                return False
            seen_og.add(og)
            return True
        nid = id(obj)
        if nid in seen_ids:
            return False
        seen_ids.add(nid)
        return True

    def _yield_info(thread: Any):
        if not isinstance(thread, Dictionary):
            return
        try:
            info = thread.get("/I")
        except Exception:  # noqa: BLE001
            return
        if _fresh(info):
            yield info

    try:
        threads = pdf.Root.get("/Threads")
        if isinstance(threads, Array):
            for th in threads:
                yield from _yield_info(th)
        elif isinstance(threads, Dictionary):
            yield from _yield_info(threads)
    except Exception:  # noqa: BLE001
        pass
    try:
        for obj in pdf.objects:
            if isinstance(obj, Dictionary) and str(obj.get("/Type", "")) == "/Thread":
                yield from _yield_info(obj)
    except Exception:  # noqa: BLE001
        pass


def _catalog_structure_texts(pdf: Any) -> list[str]:
    """Extract strings from non-JS PDF actions (``/OpenAction``, ``/AA``, ``/A``),
    Optional Content Group layer names (``/OCProperties /OCGs /Name`` & configs),
    page-label prefixes (``/PageLabels /Nums /P``), and article thread info dicts
    (``/Threads /I``) (C13-B3)."""
    from pikepdf import Array, Dictionary, String

    out: list[str] = []

    def _collect_order_strings(arr: Any, depth: int = 0) -> None:
        if depth > _MAX_DEPTH or not isinstance(arr, Array):
            return
        for item in arr:
            if isinstance(item, String):
                val = str(item)
                if val:
                    out.append(val)
            elif isinstance(item, Array):
                _collect_order_strings(item, depth + 1)

    # C13-B3 + C14-B2: direct Name, String, or Array destination in /Root /OpenAction.
    try:
        oa = pdf.Root.get("/OpenAction")
        if not isinstance(oa, Dictionary):
            out.extend(_dest_texts(oa))
    except Exception:  # noqa: BLE001
        pass

    # C14-B2: /Root /Dests dictionary keys and values, plus /Names /Dests and
    # /Names /JavaScript name-tree key strings (ISO 32000-1 §12.3.2.3).
    try:
        dests = pdf.Root.get("/Dests")
        if isinstance(dests, Dictionary):
            for dk in list(dests.keys()):
                out.extend(_pdf_name_texts(dk))
                try:
                    out.extend(_dest_texts(dests.get(dk)))
                except Exception:  # noqa: BLE001
                    continue
    except Exception:  # noqa: BLE001
        pass
    try:
        for _arr, _idx, key_obj, val_obj in _iter_name_tree_entries(pdf, "/Dests"):
            if isinstance(key_obj, String):
                ks = str(key_obj)
                if ks:
                    out.append(ks)
            out.extend(_dest_texts(val_obj))
        for _arr, _idx, key_obj, _val in _iter_name_tree_entries(pdf, "/JavaScript"):
            if isinstance(key_obj, String):
                ks = str(key_obj)
                if ks:
                    out.append(ks)
        for tree_name in ("/Dests", "/JavaScript", "/EmbeddedFiles"):
            for node in _iter_name_tree_nodes(pdf, tree_name):
                _collect_order_strings(node.get("/Limits"))
    except Exception:  # noqa: BLE001
        pass

    # C14-B2: /Outlines /Dest and /Annots /Dest (Name, String, or Array).
    try:
        for item in _iter_outline_items(pdf):
            out.extend(_dest_texts(item.get("/Dest")))
        for annot in _iter_annots(pdf):
            out.extend(_dest_texts(annot.get("/Dest")))
    except Exception:  # noqa: BLE001
        pass

    for act in _iter_pdf_actions(pdf):
        for akey in _ACTION_TEXT_KEYS:
            try:
                val = act.get(akey)
            except Exception:  # noqa: BLE001
                continue
            if akey == "/D":
                out.extend(_dest_texts(val))
            elif isinstance(val, String):
                out.append(str(val))
        try:
            fval = act.get("/F")
        except Exception:  # noqa: BLE001
            fval = None
        if isinstance(fval, String):
            out.append(str(fval))
        elif isinstance(fval, Dictionary):
            for fkey in _FILESPEC_TEXT_KEYS:
                try:
                    fv = fval.get(fkey)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(fv, String):
                    out.append(str(fv))
        try:
            win = act.get("/Win")
        except Exception:  # noqa: BLE001
            win = None
        if isinstance(win, Dictionary):
            for wkey in _LAUNCH_WIN_KEYS:
                try:
                    wv = win.get(wkey)
                except Exception:  # noqa: BLE001
                    continue
                if isinstance(wv, String):
                    out.append(str(wv))

    for ocg in _iter_ocg_dicts(pdf):
        try:
            name = ocg.get("/Name")
            if isinstance(name, String):
                out.append(str(name))
        except Exception:  # noqa: BLE001
            continue

    for cfg in _iter_oc_config_dicts(pdf):
        for ckey in ("/Name", "/Creator"):
            try:
                cv = cfg.get(ckey)
                if isinstance(cv, String):
                    out.append(str(cv))
            except Exception:  # noqa: BLE001
                continue
        try:
            _collect_order_strings(cfg.get("/Order"))
        except Exception:  # noqa: BLE001
            pass

    for pl_dict in _iter_page_label_dicts(pdf):
        try:
            prefix = pl_dict.get("/P")
            if isinstance(prefix, String):
                out.append(str(prefix))
        except Exception:  # noqa: BLE001
            continue

    for tinfo in _iter_thread_info_dicts(pdf):
        try:
            for key in list(tinfo.keys()):
                val = tinfo.get(key)
                if isinstance(val, String):
                    out.append(str(val))
        except Exception:  # noqa: BLE001
            continue

    return out


def _iter_outline_items(pdf: Any):
    """Yield every ``/Outlines`` bookmark item dictionary reachable via
    ``/First`` (child) and ``/Next`` (sibling), cycle-guarded by ``objgen``
    and bounded in depth and total node count (C8-B12)."""
    from pikepdf import Dictionary

    try:
        outlines = pdf.Root.get("/Outlines")
    except Exception:  # noqa: BLE001
        return
    if not isinstance(outlines, Dictionary):
        return
    first = outlines.get("/First")
    if not isinstance(first, Dictionary):
        return
    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()
    stack: list[tuple[Any, int]] = [(first, 0)]
    visited = 0
    while stack and visited < _MAX_OUTLINE_NODES:
        node, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth > _MAX_OUTLINE_DEPTH:
            continue
        og = getattr(node, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                continue
            seen_og.add(og)
        else:
            nid = id(node)
            if nid in seen_ids:
                continue
            seen_ids.add(nid)
        visited += 1
        yield node
        try:
            nxt = node.get("/Next")
            if isinstance(nxt, Dictionary):
                stack.append((nxt, depth))
        except Exception:  # noqa: BLE001
            pass
        if depth + 1 <= _MAX_OUTLINE_DEPTH:
            try:
                child = node.get("/First")
                if isinstance(child, Dictionary):
                    stack.append((child, depth + 1))
            except Exception:  # noqa: BLE001
                pass


def _xmp_text_pieces(raw_bytes: bytes, *, include_raw: bool = True) -> list[str]:
    """Extract XML-entity-unescaped text, comments, and attributes from an
    XMP/XFA/XML stream (C8-B4, C10-B2) so entities like ``Smith &amp; Sons`` or
    ``&#49;23-45-6789`` and XML attributes cannot bypass matching or read-back
    verification. When *include_raw* is True, also includes the raw decoded text
    so literal XML substrings remain covered."""
    import html as _html

    out: list[str] = []
    if raw_bytes[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raw_xml = raw_bytes.decode("utf-16", errors="replace")
    else:
        raw_xml = raw_bytes.decode("utf-8", errors="replace")
    if include_raw and raw_xml:
        out.append(raw_xml)
        unescaped_raw = _html.unescape(raw_xml)
        if unescaped_raw != raw_xml:
            out.append(unescaped_raw)
    try:
        from lxml import etree

        parser = etree.XMLParser(
            resolve_entities=False,
            no_network=True,
            recover=True,
        )
        root = etree.fromstring(raw_bytes, parser=parser)
        if root is not None:
            # Also collect XML comments sitting before/after the root element.
            nodes: list[Any] = []
            prev_nodes: list[Any] = []
            cur = root.getprevious()
            while cur is not None:
                prev_nodes.append(cur)
                cur = cur.getprevious()
            nodes.extend(reversed(prev_nodes))
            nodes.extend(root.iter())
            cur = root.getnext()
            while cur is not None:
                nodes.append(cur)
                cur = cur.getnext()
            for el in nodes:
                if el.text and el.text.strip():
                    txt = el.text.strip()
                    out.append(txt)
                    u = _html.unescape(txt)
                    if u != txt:
                        out.append(u)
                if el.tail and el.tail.strip():
                    tail = el.tail.strip()
                    out.append(tail)
                    u = _html.unescape(tail)
                    if u != tail:
                        out.append(u)
                if isinstance(el.tag, str):
                    # Reassemble text split across inline XML comments
                    # (e.g. <Ssn>111-22-<!-- x -->3333</Ssn>, C10-B2).
                    comment_kids = [ch for ch in el if isinstance(ch, etree._Comment)]
                    if comment_kids:
                        joined = "".join(
                            [el.text or ""] + [ch.tail or "" for ch in comment_kids]
                        ).strip()
                        if joined:
                            out.append(joined)
                            u = _html.unescape(joined)
                            if u != joined:
                                out.append(u)
                    for ak, av in el.attrib.items():
                        if isinstance(ak, str) and (
                            ak.startswith("xmlns")
                            or ak.startswith("{http://www.w3.org/2000/xmlns/}")
                            or ak.startswith("{http://www.w3.org/2001/XMLSchema-instance}")
                        ):
                            continue
                        if av and av.strip():
                            val = av.strip()
                            out.append(val)
                            u = _html.unescape(val)
                            if u != val:
                                out.append(u)
    except Exception:  # noqa: BLE001 — regex/html fallback below
        no_comments = re.sub(r"<!--.*?-->", "", raw_xml, flags=re.DOTALL)
        for src_text in (raw_xml, no_comments):
            for piece in re.split(r"<[^>]*>", src_text):
                cleaned = _html.unescape(piece).strip()
                if cleaned:
                    out.append(cleaned)
        for m_attr in re.finditer(r'=(?:"([^"]+)"|\'([^\']+)\')', raw_xml):
            val = m_attr.group(1) if m_attr.group(1) is not None else m_attr.group(2)
            cleaned = _html.unescape(val).strip()
            if cleaned:
                out.append(cleaned)
        for m_com in re.finditer(r"<!--(.*?)-->", raw_xml, re.DOTALL):
            cleaned = _html.unescape(m_com.group(1)).strip()
            if cleaned:
                out.append(cleaned)
    return out


def _decode_js_stream(stream: Any, *, max_bytes: int = _MAX_EMBEDDED_VERIFY_BYTES) -> str:
    """Decode a PDF ``/JavaScript`` ``/JS`` stream (UTF-16 BOM, UTF-8, or latin-1)."""
    try:
        raw = stream.read_bytes()
    except Exception:  # noqa: BLE001
        return ""
    if not raw:
        return ""
    chunk = raw[:max_bytes]
    if chunk[:2] in (b"\xfe\xff", b"\xff\xfe"):
        return chunk.decode("utf-16", errors="replace")
    if chunk[:3] == b"\xef\xbb\xbf":
        return chunk[3:].decode("utf-8", errors="replace")
    try:
        return chunk.decode("utf-8")
    except UnicodeDecodeError:
        return chunk.decode("latin-1", errors="replace")


def _js_action_texts(
    pdf: Any, *, for_scan: bool = False, _seen_streams: set[tuple[int, int]] | None = None
) -> list[str]:
    """Extract text from every ``/JavaScript`` action (``/OpenAction``,
    ``/Names/JavaScript``, ``/AA``, ``/A``, chained ``/Next``, and any dict
    carrying ``/JS``) for both ``String`` and ``Stream`` ``/JS`` entries
    (PDF 1.7 §12.6.4.16, C10-B2)."""
    from pikepdf import Array, Dictionary, Stream, String

    max_bytes = _MAX_EMBEDDED_SCAN_BYTES if for_scan else _MAX_EMBEDDED_VERIFY_BYTES
    out: list[str] = []
    seen_action_og: set[tuple[int, int]] = set()
    seen_action_ids: set[int] = set()
    seen_stream_og: set[tuple[int, int]] = set()
    seen_stream_ids: set[int] = set()
    visited = 0

    def _fresh_stream(obj: Any) -> bool:
        if not isinstance(obj, Stream):
            return False
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_stream_og:
                return False
            seen_stream_og.add(og)
            return True
        nid = id(obj)
        if nid in seen_stream_ids:
            return False
        seen_stream_ids.add(nid)
        return True

    stack: list[tuple[Any, int]] = []

    def _push(obj: Any, depth: int = 0) -> None:
        if obj is not None and depth <= _MAX_OUTLINE_DEPTH:
            stack.append((obj, depth))

    def _push_aa(holder: Any) -> None:
        # Unwrap pikepdf.Page (whose .obj is the underlying Dictionary, C10-B2).
        holder = getattr(holder, "obj", holder)
        if not isinstance(holder, Dictionary):
            return
        try:
            aa = holder.get("/AA")
        except Exception:  # noqa: BLE001
            aa = None
        if isinstance(aa, Dictionary):
            for k in list(aa.keys()):
                try:
                    _push(aa.get(k), 0)
                except Exception:  # noqa: BLE001
                    continue

    # 1. /Root /OpenAction, /Root /AA, and /Root /Names /JavaScript name tree.
    try:
        _push(pdf.Root.get("/OpenAction"), 0)
        _push_aa(pdf.Root)
        names_dict = pdf.Root.get("/Names")
        if isinstance(names_dict, Dictionary):
            js_tree = names_dict.get("/JavaScript")
            if isinstance(js_tree, Dictionary):
                tree_seen_og: set[tuple[int, int]] = set()
                tree_seen_ids: set[int] = set()
                tree_stack: list[tuple[Any, int]] = [(js_tree, 0)]
                tree_visited = 0
                while tree_stack and tree_visited < _MAX_OUTLINE_NODES:
                    node, tdepth = tree_stack.pop()
                    if not isinstance(node, Dictionary) or tdepth > _MAX_OUTLINE_DEPTH:
                        continue
                    og = getattr(node, "objgen", (0, 0))
                    if og != (0, 0):
                        if og in tree_seen_og:
                            continue
                        tree_seen_og.add(og)
                    else:
                        nid = id(node)
                        if nid in tree_seen_ids:
                            continue
                        tree_seen_ids.add(nid)
                    tree_visited += 1
                    names_arr = node.get("/Names")
                    if isinstance(names_arr, Array):
                        for idx in range(0, len(names_arr) - 1, 2):
                            _push(names_arr[idx + 1], 0)
                    kids = node.get("/Kids")
                    if isinstance(kids, Array):
                        for kid in reversed(list(kids)):
                            if isinstance(kid, Dictionary):
                                tree_stack.append((kid, tdepth + 1))
    except Exception:  # noqa: BLE001
        pass

    # 2. Pages, annotations, fields, and outline items.
    try:
        for page in pdf.pages:
            _push_aa(page.obj)
        for annot in _iter_annots(pdf):
            _push(annot.get("/A"), 0)
            _push_aa(annot)
        for field in _iter_fields(pdf):
            _push(field.get("/A"), 0)
            _push_aa(field)
        for item in _iter_outline_items(pdf):
            _push(item.get("/A"), 0)
    except Exception:  # noqa: BLE001
        pass

    # 3. Any dictionary anywhere in pdf.objects carrying /AA, /JS, or /S == /JavaScript.
    try:
        for obj in pdf.objects:
            if not isinstance(obj, Dictionary):
                continue
            if "/AA" in obj:
                _push_aa(obj)
            if "/JS" in obj or str(obj.get("/S", "")) == "/JavaScript":
                _push(obj, 0)
    except Exception:  # noqa: BLE001
        pass

    while stack and visited < _MAX_OUTLINE_NODES:
        node, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth > _MAX_OUTLINE_DEPTH:
            continue
        og = getattr(node, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_action_og:
                continue
            seen_action_og.add(og)
        else:
            nid = id(node)
            if nid in seen_action_ids:
                continue
            seen_action_ids.add(nid)
        visited += 1
        try:
            js = node.get("/JS")
        except Exception:  # noqa: BLE001
            js = None
        if isinstance(js, Stream):
            if _fresh_stream(js):
                if _seen_streams is not None:
                    og_s = getattr(js, "objgen", (0, 0))
                    if og_s != (0, 0):
                        _seen_streams.add(og_s)
                decoded = _decode_js_stream(js, max_bytes=max_bytes)
                if decoded:
                    out.append(decoded)
        elif isinstance(js, String):
            val = str(js)
            if val:
                out.append(val)
        try:
            nxt = node.get("/Next")
        except Exception:  # noqa: BLE001
            nxt = None
        if isinstance(nxt, Dictionary):
            _push(nxt, depth + 1)
        elif isinstance(nxt, Array):
            for item in nxt:
                _push(item, depth + 1)
    return out


def _string_values(obj: Any, depth: int = 0) -> list[str]:
    """The text in a field value: a string, an array of strings, or nested
    ``/Opt`` ``[export, display]`` string arrays (C9-B4)."""
    from pikepdf import Array, String

    if depth > 4:
        return []
    if isinstance(obj, String):
        return [str(obj)]
    if isinstance(obj, Array):
        out: list[str] = []
        for x in obj:
            if isinstance(x, String):
                out.append(str(x))
            elif isinstance(x, Array):
                out.extend(_string_values(x, depth + 1))
        return out
    return []


def _operand_strings(obj: Any, out: list[str], depth: int = 0) -> None:
    """Every string inside a content-stream operand (arrays and dictionaries
    included, so ``/ActualText`` in a marked-content tag is seen too)."""
    from pikepdf import Array, Dictionary, String

    if depth > _MAX_DEPTH:
        return
    if isinstance(obj, String):
        out.append(str(obj))
    elif isinstance(obj, Array):
        # A TJ array is one run of text split by kerning: join its pieces.
        pieces = [str(x) for x in obj if isinstance(x, String)]
        if pieces:
            out.append("".join(pieces))
        for x in obj:
            if isinstance(x, (Array, Dictionary)):
                _operand_strings(x, out, depth + 1)
    elif isinstance(obj, Dictionary):
        for key in list(obj.keys()):
            _operand_strings(obj.get(key), out, depth + 1)


def _is_sig_dict(obj: Any) -> bool:
    """True when *obj* is a PDF signature dictionary (``/Type /Sig`` or
    carrying signature metadata keys like ``/ByteRange``, ``/SubFilter``,
    ``/Name``, ``/Reason``, ``/Location``, ``/ContactInfo``; C12-B1)."""
    from pikepdf import Dictionary

    if not isinstance(obj, Dictionary):
        return False
    try:
        if str(obj.get("/Type", "")) == "/Sig":
            return True
        if "/ByteRange" in obj or "/SubFilter" in obj:
            return True
        return any(k in obj for k in _SIG_TEXT_KEYS)
    except Exception:  # noqa: BLE001
        return False


def _sig_dict_strings(obj: Any) -> list[str]:
    """Extract readable text metadata fields from a ``/Type /Sig`` dictionary."""
    if not _is_sig_dict(obj):
        return []
    out: list[str] = []
    for key in _SIG_TEXT_KEYS:
        try:
            out.extend(_string_values(obj.get(key)))
        except Exception:  # noqa: BLE001
            continue
    return out


def _stream_text(
    stream: Any,
    out: list[str],
    depth: int = 0,
    seen: "set[tuple[int, int]] | None" = None,
) -> None:
    """The strings drawn by a form stream (an appearance), nested forms too."""
    from pikepdf import Stream, parse_content_stream

    if depth > _MAX_DEPTH or not isinstance(stream, Stream):
        return
    if seen is None:
        seen = set()
    og = getattr(stream, "objgen", (0, 0))
    if og != (0, 0):
        if og in seen:
            return
        seen.add(og)
    try:
        instructions = parse_content_stream(stream)
    except Exception:  # noqa: BLE001
        instructions = []
    for ins in instructions:
        for operand in ins.operands:
            _operand_strings(operand, out)
    try:
        xobjects = (stream.get("/Resources") or {}).get("/XObject") or {}
        keys = list(xobjects.keys())
    except Exception:  # noqa: BLE001
        return
    for key in keys:
        try:
            child = xobjects.get(key)
        except Exception:  # noqa: BLE001
            continue
        if isinstance(child, Stream) and str(child.get("/Subtype", "")) == "/Form":
            _stream_text(child, out, depth + 1, seen)


def _appearance_streams(annot: Any) -> list[Any]:
    """Every appearance stream of an annotation (normal, rollover, down; each
    may be one stream or one per on/off state)."""
    from pikepdf import Dictionary, Stream

    ap = annot.get("/AP")
    if not isinstance(ap, Dictionary):
        return []
    found: list[Any] = []
    for key in ("/N", "/R", "/D"):
        entry = ap.get(key)
        if isinstance(entry, Stream):
            found.append(entry)
        elif isinstance(entry, Dictionary):
            for state in list(entry.keys()):
                s = entry.get(state)
                if isinstance(s, Stream):
                    found.append(s)
    return found


def _iter_fields(pdf: Any):
    """Every node of the AcroForm field tree, parents and widgets alike."""
    from pikepdf import Dictionary

    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return
    seen: set[tuple[int, int]] = set()
    stack = [(f, 0) for f in (acro.get("/Fields") or [])]
    while stack:
        node, depth = stack.pop()
        if not isinstance(node, Dictionary) or depth > _MAX_DEPTH:
            continue
        key = node.objgen
        if key != (0, 0):
            if key in seen:
                continue
            seen.add(key)
        yield node
        for kid in node.get("/Kids") or []:
            stack.append((kid, depth + 1))


def _iter_annots(pdf: Any):
    from pikepdf import Dictionary

    for page in pdf.pages:
        for annot in page.get("/Annots") or []:
            if isinstance(annot, Dictionary):
                yield annot


def _xfa_text(pdf: Any) -> str:
    """The XML of an XFA form (where such a form keeps its typed values),
    including XML attributes, comments, and entity-unescaped values (C10-B2)."""
    from pikepdf import Array, Dictionary, Stream

    acro = pdf.Root.get("/AcroForm")
    if not isinstance(acro, Dictionary):
        return ""
    xfa = acro.get("/XFA")
    parts: list[bytes] = []
    if isinstance(xfa, Stream):
        parts.append(xfa.read_bytes())
    elif isinstance(xfa, Array):
        for item in xfa:
            if isinstance(item, Stream):
                parts.append(item.read_bytes())
    if not parts:
        return ""
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        for piece in _xmp_text_pieces(part, include_raw=False):
            for line in str(piece).splitlines():
                line = line.strip()
                if line and line not in seen:
                    seen.add(line)
                    out.append(line)
    # One value per line keeps per-line detection honest.
    return "\n".join(out)


def _form_and_note_text(pdf: Any) -> list[str]:
    lines: list[str] = []
    seen_streams: set[tuple[int, int]] = set()
    for field in _iter_fields(pdf):
        for key in _FIELD_TEXT_KEYS:
            lines.extend(_string_values(field.get(key)))
        # C12-B1: /Type /Sig dictionaries in /V (and /DV) hold signer metadata
        # (/Name, /Reason, /Location, /ContactInfo, /M) as a Dictionary, not String.
        lines.extend(_sig_dict_strings(field.get("/V")))
        lines.extend(_sig_dict_strings(field.get("/DV")))
        for stream in _appearance_streams(field):
            _stream_text(stream, lines, seen=seen_streams)
    for annot in _iter_annots(pdf):
        for key in _TEXT_KEYS:
            lines.extend(_string_values(annot.get(key)))
        lines.extend(_sig_dict_strings(annot.get("/V")))
        lines.extend(_sig_dict_strings(annot.get("/DV")))
        # C12-B1: inspect /AP streams on ALL annotations, including /Widget
        # (digital signature stamps keep signer text in /AP /N -> /FRM -> /n2
        # that does not appear in /V). pdf_form_text deduplicates identical lines.
        for stream in _appearance_streams(annot):
            _stream_text(stream, lines, seen=seen_streams)
    xfa = _xfa_text(pdf)
    if xfa:
        lines.extend(xfa.splitlines())
    js_texts = _js_action_texts(pdf, for_scan=True)
    for js_piece in js_texts:
        lines.extend(js_piece.splitlines())
    return lines


def pdf_form_text(path: Path) -> str:
    """Text a PDF carries OUTSIDE its page content: filled form field values,
    note (comment) text, what notes draw, and an XFA form's data — one entry
    per line, duplicates dropped. "" for a PDF that has none.

    Raises :class:`UnsupportedPdf` when the file's fields cannot be read, so a
    caller can refuse in words instead of calling the file clean.
    """
    from pikepdf import Pdf

    try:
        with Pdf.open(str(path)) as pdf:
            lines = _form_and_note_text(pdf)
    except Exception as exc:  # noqa: BLE001 — unread is not clean
        raise UnsupportedPdf(f"the form fields and notes could not be read: {exc}") from exc
    seen: set[str] = set()
    out: list[str] = []
    for line in lines:
        for piece in str(line).splitlines():
            piece = piece.strip()
            if piece and piece not in seen:
                seen.add(piece)
                out.append(piece)
    return "\n".join(out)


def _redact_forms_and_notes(pdf: Any, replace: Callable[[str], "tuple[str, int]"]) -> int:
    """Remove the target values from field values, notes and their drawings.

    A field whose value held a target gets the masked value and LOSES its
    drawn appearance (viewers redraw it from the masked value, because
    NeedAppearances is set) — rewriting a widget's own drawing in place is
    the same heuristic as the page, and the drawing is only a copy of /V.
    Other notes keep their drawing with the text operands rewritten.
    An XFA form holding a target is refused: its XML is a second copy of
    every value that this module does not rewrite.
    """
    from pikepdf import Array, Dictionary, String, parse_content_stream, unparse_content_stream

    hits = 0
    touched: set[tuple[int, int]] = set()

    def _mask_array(arr: Any, depth: int = 0) -> tuple[Any, int]:
        if depth > 4:
            return arr, 0
        n_total = 0
        items = list(arr)
        for i, item in enumerate(items):
            if isinstance(item, String):
                masked, n = replace(str(item))
                if n:
                    items[i] = String(masked)
                    n_total += n
            elif isinstance(item, Array):
                new_sub, n = _mask_array(item, depth + 1)
                if n:
                    items[i] = new_sub
                    n_total += n
        return (Array(items) if n_total else arr), n_total

    def _mask_key(node: Any, key: str) -> int:
        value = node.get(key)
        if isinstance(value, String):
            masked, n = replace(str(value))
            if n:
                node[key] = String(masked)
            return n
        if isinstance(value, Array):
            new_arr, n_total = _mask_array(value)
            if n_total:
                node[key] = new_arr
            return n_total
        return 0

    def _drop_drawings(node: Any, depth: int = 0) -> None:
        if depth > _MAX_DEPTH or not isinstance(node, Dictionary):
            return
        if "/AP" in node:
            del node["/AP"]
        for kid in node.get("/Kids") or []:
            _drop_drawings(kid, depth + 1)

    seen_sig_dicts: set[tuple[int, int]] = set()
    seen_ap_forms: set[tuple[int, int]] = set()

    def _scrub_sig_dict(node: Any, key: str) -> int:
        val = node.get(key)
        if not _is_sig_dict(val):
            return 0
        og = getattr(val, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_sig_dicts:
                return 0
            seen_sig_dicts.add(og)
        n_sig = 0
        for skey in _SIG_TEXT_KEYS:
            n_sig += _mask_key(val, skey)
        contents = val.get("/Contents")
        contents_hit = 0
        if isinstance(contents, String):
            _masked_c, contents_hit = replace(str(contents))
        if n_sig or contents_hit:
            # Modifying PDF bytes invalidates cryptographic signatures anyway;
            # dropping /Contents and /ByteRange ensures embedded X.509 cert
            # bytes cannot leak or leave a broken signature blob.
            if "/Contents" in val:
                del val["/Contents"]
            if "/ByteRange" in val:
                del val["/ByteRange"]
        return n_sig + contents_hit

    def _is_sig_node(node: Any, parent: Any = None) -> bool:
        try:
            if str(node.get("/FT", "")) == "/Sig" or _is_sig_dict(node.get("/V")):
                return True
            if isinstance(parent, Dictionary) and (
                str(parent.get("/FT", "")) == "/Sig" or _is_sig_dict(parent.get("/V"))
            ):
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    def _redact_stream_tree(stream: Any) -> int:
        """Rewrite *stream* and all nested ``/Form`` XObjects under its
        ``/Resources /XObject`` (e.g. ``/AP /N -> /FRM -> /n2``, C12-B1)."""
        sub_hits = 0
        targets_here = [stream, *list(_iter_form_xobjects(stream))]
        for st in targets_here:
            og = getattr(st, "objgen", (0, 0))
            if og != (0, 0):
                if og in seen_ap_forms:
                    continue
                seen_ap_forms.add(og)
            try:
                ops = list(parse_content_stream(st))
            except Exception:  # noqa: BLE001 — the verification decides
                continue
            new_ops, m = _rewrite_operands(ops, replace)
            if m:
                st.write(unparse_content_stream(new_ops))
                sub_hits += m
        return sub_hits

    xfa = _xfa_text(pdf)
    if xfa:
        _masked, n = replace(xfa)
        if n:
            raise UnsupportedPdf(
                "this is an XFA form, and its form data holds a value to remove; "
                "that copy cannot be edited in place"
            )
    js_texts = _js_action_texts(pdf, for_scan=False)
    if js_texts:
        _masked, n = replace("\n".join(js_texts))
        if n:
            raise UnsupportedPdf(
                "this PDF has a JavaScript action holding a value to remove; "
                "that script cannot be edited in place"
            )

    for field in _iter_fields(pdf):
        is_sig = _is_sig_node(field)
        n_val = (
            _mask_key(field, "/V")
            + _mask_key(field, "/DV")
            + _mask_key(field, "/Opt")
            + _scrub_sig_dict(field, "/V")
            + _scrub_sig_dict(field, "/DV")
        )
        n_tip = _mask_key(field, "/TU")
        n = n_val + n_tip
        if is_sig:
            for stream in _appearance_streams(field):
                n += _redact_stream_tree(stream)
        elif n_val:
            _drop_drawings(field)
            touched.add(field.objgen)
        if n:
            hits += n

    def _scrub_action_uris(node: Any, depth: int = 0) -> int:
        if depth > _MAX_DEPTH or not isinstance(node, Dictionary):
            return 0
        sub = _mask_key(node, "/URI")
        nxt = node.get("/Next")
        if isinstance(nxt, Dictionary):
            sub += _scrub_action_uris(nxt, depth + 1)
        elif isinstance(nxt, Array):
            for item in nxt:
                sub += _scrub_action_uris(item, depth + 1)
        return sub

    for annot in _iter_annots(pdf):
        n = sum(_mask_key(annot, key) for key in _TEXT_KEYS)
        n += _scrub_sig_dict(annot, "/V") + _scrub_sig_dict(annot, "/DV")
        n += _mask_key(annot, "/URI")
        n += _scrub_action_uris(annot.get("/A"))
        parent = annot.get("/Parent")
        is_sig = _is_sig_node(annot, parent)
        inherited = isinstance(parent, Dictionary) and parent.objgen in touched
        if (n or inherited) and str(annot.get("/Subtype", "")) == "/Widget" and not is_sig:
            _drop_drawings(annot)
        else:
            for stream in _appearance_streams(annot):
                n += _redact_stream_tree(stream)
        hits += n

    if hits:
        acro = pdf.Root.get("/AcroForm")
        if isinstance(acro, Dictionary):
            acro.NeedAppearances = True  # viewers redraw from the masked value
    return hits


def _scrub_action_uris_with(
    node: Any, replace: Callable[[str], "tuple[str, int]"], depth: int = 0
) -> int:
    """Scrub ``/URI`` on a PDF action dictionary and any chained ``/Next`` actions."""
    from pikepdf import Array, Dictionary, String

    if depth > _MAX_DEPTH or not isinstance(node, Dictionary):
        return 0
    hits = 0
    uri = node.get("/URI")
    if isinstance(uri, String):
        masked, n = replace(str(uri))
        if n:
            node["/URI"] = String(masked)
            hits += n
    nxt = node.get("/Next")
    if isinstance(nxt, Dictionary):
        hits += _scrub_action_uris_with(nxt, replace, depth + 1)
    elif isinstance(nxt, Array):
        for item in nxt:
            hits += _scrub_action_uris_with(item, replace, depth + 1)
    return hits


def _xmp_matched_targets(stream: Any, targets: list[str]) -> list[str]:
    """Return targets matching any XML-entity-unescaped text inside *stream* (C8-B4)."""
    raw_bytes = stream.read_bytes()
    hay = [" ".join(p.split()).lower() for p in _xmp_text_pieces(raw_bytes) if p]
    matched: list[str] = []
    for t in targets:
        needle = " ".join(t.split()).lower()
        if needle and any(needle in h for h in hay):
            matched.append(t)
    return matched


def _iter_resource_properties(pdf: Any):
    """Yield every unique ``/Resources /Properties`` dictionary reachable from
    pages (including inherited ``/Parent`` resources), ``/Form`` XObjects,
    annotation/field ``/AP`` appearance streams, and any ``/Resources`` holder
    in ``pdf.objects`` (cycle-guarded, C15-B1)."""
    from pikepdf import Dictionary, Stream

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()

    def _fresh(obj: Any) -> bool:
        if not isinstance(obj, Dictionary):
            return False
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0):
            if og in seen_og:
                return False
            seen_og.add(og)
            return True
        nid = id(obj)
        if nid in seen_ids:
            return False
        seen_ids.add(nid)
        return True

    def _props_from(holder: Any) -> Any:
        if not isinstance(holder, (Dictionary, Stream)):
            return None
        try:
            res = holder.get("/Resources")
            if not isinstance(res, Dictionary):
                return None
            props = res.get("/Properties")
            return props if isinstance(props, Dictionary) else None
        except Exception:  # noqa: BLE001
            return None

    for page in pdf.pages:
        cur: Any = getattr(page, "obj", page)
        hop = 0
        seen_parents: set[tuple[int, int]] = set()
        while isinstance(cur, Dictionary) and hop <= _MAX_DEPTH:
            props = _props_from(cur)
            if _fresh(props):
                yield props
            try:
                parent = cur.get("/Parent")
            except Exception:  # noqa: BLE001
                break
            if not isinstance(parent, Dictionary):
                break
            pog = getattr(parent, "objgen", (0, 0))
            if pog != (0, 0):
                if pog in seen_parents:
                    break
                seen_parents.add(pog)
            cur = parent
            hop += 1
        for form in _iter_form_xobjects(page):
            props = _props_from(form)
            if _fresh(props):
                yield props
    for field in _iter_fields(pdf):
        for stream in _appearance_streams(field):
            for st in (stream, *list(_iter_form_xobjects(stream))):
                props = _props_from(st)
                if _fresh(props):
                    yield props
    for annot in _iter_annots(pdf):
        for stream in _appearance_streams(annot):
            for st in (stream, *list(_iter_form_xobjects(stream))):
                props = _props_from(st)
                if _fresh(props):
                    yield props
    for obj in pdf.objects:
        if isinstance(obj, (Dictionary, Stream)):
            props = _props_from(obj)
            if _fresh(props):
                yield props


def _marked_content_and_properties_texts(pdf: Any) -> list[str]:
    """Extract all ``pikepdf.String`` values from inline ``BDC``/``DP`` property
    dictionaries on page and ``/Form`` XObject content streams and from every
    ``/Resources /Properties`` dictionary (cycle-guarded, C15-B1)."""
    from pikepdf import Array, Dictionary, String, parse_content_stream

    out: list[str] = []
    seen_streams: set[tuple[int, int]] = set()

    def _scan_mc_stream(container: Any) -> None:
        try:
            ops = parse_content_stream(container)
        except Exception:  # noqa: BLE001
            return
        for ins in ops:
            if str(ins.operator) not in _MARKED_CONTENT_OPS:
                continue
            for operand in ins.operands:
                if isinstance(operand, (Dictionary, Array, String)):
                    _operand_strings(operand, out)

    for page in pdf.pages:
        _scan_mc_stream(page)
        for form in _iter_form_xobjects(page):
            og = getattr(form, "objgen", (0, 0))
            if og != (0, 0):
                if og in seen_streams:
                    continue
                seen_streams.add(og)
            _scan_mc_stream(form)

    seen_og: set[tuple[int, int]] = set()
    seen_ids: set[int] = set()

    def _walk_props(obj: Any, depth: int = 0) -> None:
        if depth > _MAX_DEPTH or obj is None:
            return
        if isinstance(obj, String):
            val = str(obj)
            if val:
                out.append(val)
            return
        if isinstance(obj, (Dictionary, Array)):
            og = getattr(obj, "objgen", (0, 0))
            if og != (0, 0):
                if og in seen_og:
                    return
                seen_og.add(og)
            else:
                nid = id(obj)
                if nid in seen_ids:
                    return
                seen_ids.add(nid)
        if isinstance(obj, Array):
            for item in obj:
                _walk_props(item, depth + 1)
        elif isinstance(obj, Dictionary):
            for key in list(obj.keys()):
                try:
                    val = obj.get(key)
                except Exception:  # noqa: BLE001
                    continue
                _walk_props(val, depth + 1)

    for props in _iter_resource_properties(pdf):
        _walk_props(props, 0)
    return out


def _scrub_metadata(pdf: Any, replace: Callable[[str], "tuple[str, int]"], targets: list[str]) -> list[str]:
    """The document's title/author/subject fields, ``/Outlines`` bookmarks
    (C8-B12), and every XMP ``/Metadata`` stream on Root, pages, XObjects, or
    any other PDF object (C8-B4): a client name or SSN typed there is a copy
    outside every page. Returns the targets removed from XMP ``/Metadata``
    (``/Info`` and ``/Outlines`` hits are already counted by *replace*)."""
    from pikepdf import Dictionary, Stream, String

    xmp_removed: list[str] = []
    try:
        info = pdf.trailer.get("/Info")
        if info is not None:
            for key in list(info.keys()):
                value = info.get(key)
                if isinstance(value, String):
                    masked, n = replace(str(value))
                    if n:
                        info[key] = String(masked)
    except Exception:  # noqa: BLE001 — the verification decides
        pass

    # C8-B12: scrub /Outlines bookmark /Title and /A /URI strings in place.
    try:
        for item in _iter_outline_items(pdf):
            title = item.get("/Title")
            if isinstance(title, String):
                masked, n = replace(str(title))
                if n:
                    item["/Title"] = String(masked)
            uri = item.get("/URI")
            if isinstance(uri, String):
                masked, n = replace(str(uri))
                if n:
                    item["/URI"] = String(masked)
            _scrub_action_uris_with(item.get("/A"), replace)
    except Exception:  # noqa: BLE001 — the verification decides
        pass

    # C9-B4: scrub Tagged-PDF /StructTreeRoot accessibility strings (/Alt,
    # /ActualText, /E, /T) in place.
    try:
        for elem in _iter_struct_elems(pdf):
            for skey in _STRUCT_TEXT_KEYS:
                sval = elem.get(skey)
                if isinstance(sval, String):
                    masked, n = replace(str(sval))
                    if n:
                        elem[skey] = String(masked)
    except Exception:  # noqa: BLE001 — the verification decides
        pass

    # C9-B2: scrub /Names/EmbeddedFiles name-tree keys and /Filespec metadata
    # (/F, /UF, /Desc, /DOS, /Mac, /Unix) in place.
    try:
        for names_arr, idx, key_obj, _val in _iter_embedded_name_tree_entries(pdf):
            if isinstance(key_obj, String):
                masked, n = replace(str(key_obj))
                if n:
                    names_arr[idx] = String(masked)
        for fs in _iter_filespecs(pdf):
            for fkey in _FILESPEC_TEXT_KEYS:
                fval = fs.get(fkey)
                if isinstance(fval, String):
                    masked, n = replace(str(fval))
                    if n:
                        fs[fkey] = String(masked)
    except Exception:  # noqa: BLE001 — the verification decides
        pass

    # C13-B3 + C14-B2: scrub non-JS catalog/page/annot/field/outline actions
    # (/OpenAction, /AA, /A -> /URI, /F, /UF, /P, /D, /Win), named destinations
    # (/Root /Dests keys, /Names /Dests & /Names /JavaScript keys, /Outlines /Dest,
    # /Annots /Dest, Name /OpenAction & /Action /D), /OCProperties /OCGs /Name &
    # configs, /PageLabels /Nums /P, and /Threads /I info dicts in place.
    try:
        from pikepdf import Array as _Array
        from pikepdf import Name as _Name

        def _scrub_str_key(node: Any, key: str) -> None:
            val = node.get(key)
            if isinstance(val, String):
                masked, n = replace(str(val))
                if n:
                    node[key] = String(masked)

        def _scrub_order_arr(arr: Any, depth: int = 0) -> None:
            if depth > _MAX_DEPTH or not isinstance(arr, _Array):
                return
            for i in range(len(arr)):
                item = arr[i]
                if isinstance(item, String):
                    masked, n = replace(str(item))
                    if n:
                        arr[i] = String(masked)
                elif isinstance(item, _Array):
                    _scrub_order_arr(item, depth + 1)

        dest_rename_map: dict[str, str] = {}
        dest_seq = [0]

        def _safe_dest_name(masked: str, taken: set[str]) -> str:
            cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", masked.lstrip("/")).strip("_")
            low_clean = cleaned.lower()
            if not cleaned or any(t.lower() in low_clean for t in targets if t):
                cleaned = ""
            while True:
                dest_seq[0] += 1
                cand = f"/{cleaned}" if (cleaned and f"/{cleaned}" not in taken) else f"/d_{dest_seq[0]}"
                if cand not in taken:
                    taken.add(cand)
                    return cand

        def _scrub_name_value(name_obj: Any, taken: set[str]) -> Any | None:
            raw_key = str(name_obj)
            if raw_key in dest_rename_map:
                return _Name(dest_rename_map[raw_key])
            dec = _decode_pdf_name(name_obj)
            if dec in dest_rename_map:
                return _Name(dest_rename_map[dec])
            masked, n = replace(dec)
            if not n:
                raw_no_slash = raw_key[1:] if raw_key.startswith("/") else raw_key
                if raw_no_slash != dec:
                    masked, n = replace(raw_no_slash)
            if n:
                new_key = _safe_dest_name(masked, taken)
                dest_rename_map[raw_key] = new_key
                dest_rename_map[dec] = new_key
                return _Name(new_key)
            return None

        def _scrub_dest_slot(holder: Any, key: str, taken: set[str], depth: int = 0) -> None:
            if depth > _MAX_DEPTH or not isinstance(holder, Dictionary):
                return
            val = holder.get(key)
            if isinstance(val, _Name):
                new_name = _scrub_name_value(val, taken)
                if new_name is not None:
                    holder[key] = new_name
            elif isinstance(val, String):
                _scrub_str_key(holder, key)
            elif isinstance(val, _Array):
                _scrub_order_arr(val)
            elif isinstance(val, Dictionary) and "/D" in val:
                _scrub_dest_slot(val, "/D", taken, depth + 1)

        taken_dest_keys: set[str] = set()
        dests = pdf.Root.get("/Dests")
        if isinstance(dests, Dictionary):
            taken_dest_keys.update(str(k) for k in dests.keys())
            for dk in list(dests.keys()):
                dec = _decode_pdf_name(dk)
                masked, n = replace(dec)
                if not n:
                    raw_no_slash = str(dk)[1:] if str(dk).startswith("/") else str(dk)
                    if raw_no_slash != dec:
                        masked, n = replace(raw_no_slash)
                target_key = str(dk)
                if n:
                    new_key = _safe_dest_name(masked, taken_dest_keys)
                    dest_rename_map[str(dk)] = new_key
                    dest_rename_map[dec] = new_key
                    dests[new_key] = dests[dk]
                    del dests[dk]
                    target_key = new_key
                _scrub_dest_slot(dests, target_key, taken_dest_keys)

        # C14-B2: /Names /Dests and /Names /JavaScript name-tree keys (and /Dests values).
        for names_arr, idx, key_obj, val_obj in _iter_name_tree_entries(pdf, "/Dests"):
            if isinstance(key_obj, String):
                masked, n = replace(str(key_obj))
                if n:
                    names_arr[idx] = String(masked)
            if isinstance(val_obj, _Name):
                new_name = _scrub_name_value(val_obj, taken_dest_keys)
                if new_name is not None:
                    names_arr[idx + 1] = new_name
            elif isinstance(val_obj, String):
                masked_v, nv = replace(str(val_obj))
                if nv:
                    names_arr[idx + 1] = String(masked_v)
            elif isinstance(val_obj, _Array):
                _scrub_order_arr(val_obj)
            elif isinstance(val_obj, Dictionary) and "/D" in val_obj:
                _scrub_dest_slot(val_obj, "/D", taken_dest_keys)

        for names_arr, idx, key_obj, _val in _iter_name_tree_entries(pdf, "/JavaScript"):
            if isinstance(key_obj, String):
                masked, n = replace(str(key_obj))
                if n:
                    names_arr[idx] = String(masked)

        # C14-B2: ISO 32000-1 §7.9.6 /Kids /Limits arrays repeat min/max key strings.
        for tree_name in ("/Dests", "/JavaScript", "/EmbeddedFiles"):
            for node in _iter_name_tree_nodes(pdf, tree_name):
                _scrub_order_arr(node.get("/Limits"))

        # C13-B3 + C14-B2: direct Name, String, or Array destination in /Root /OpenAction.
        oa = pdf.Root.get("/OpenAction")
        if not isinstance(oa, Dictionary):
            _scrub_dest_slot(pdf.Root, "/OpenAction", taken_dest_keys)

        # C14-B2: /Outlines /Dest and /Annots /Dest.
        for item in _iter_outline_items(pdf):
            _scrub_dest_slot(item, "/Dest", taken_dest_keys)
        for annot in _iter_annots(pdf):
            _scrub_dest_slot(annot, "/Dest", taken_dest_keys)

        for act in _iter_pdf_actions(pdf):
            for akey in _ACTION_TEXT_KEYS:
                if akey == "/D":
                    _scrub_dest_slot(act, "/D", taken_dest_keys)
                else:
                    _scrub_str_key(act, akey)
            fval = act.get("/F")
            if isinstance(fval, String):
                _scrub_str_key(act, "/F")
            elif isinstance(fval, Dictionary):
                for fkey in _FILESPEC_TEXT_KEYS:
                    _scrub_str_key(fval, fkey)
            win = act.get("/Win")
            if isinstance(win, Dictionary):
                for wkey in _LAUNCH_WIN_KEYS:
                    _scrub_str_key(win, wkey)

        for ocg in _iter_ocg_dicts(pdf):
            _scrub_str_key(ocg, "/Name")

        for cfg in _iter_oc_config_dicts(pdf):
            _scrub_str_key(cfg, "/Name")
            _scrub_str_key(cfg, "/Creator")
            _scrub_order_arr(cfg.get("/Order"))

        for pl_dict in _iter_page_label_dicts(pdf):
            _scrub_str_key(pl_dict, "/P")

        for tinfo in _iter_thread_info_dicts(pdf):
            for key in list(tinfo.keys()):
                _scrub_str_key(tinfo, key)
    except Exception:  # noqa: BLE001 — the verification decides
        pass

    # C15-B1: recursively scrub every string inside /Resources /Properties
    # dictionaries (page, inherited /Parent, Form XObjects, and /AP streams).
    try:
        from pikepdf import Array as _PropArray

        seen_prop_og: set[tuple[int, int]] = set()
        seen_prop_ids: set[int] = set()

        def _scrub_props_node(node: Any, depth: int = 0) -> None:
            if depth > _MAX_DEPTH or not isinstance(node, (Dictionary, _PropArray)):
                return
            og = getattr(node, "objgen", (0, 0))
            if og != (0, 0):
                if og in seen_prop_og:
                    return
                seen_prop_og.add(og)
            else:
                nid = id(node)
                if nid in seen_prop_ids:
                    return
                seen_prop_ids.add(nid)
            if isinstance(node, Dictionary):
                for key in list(node.keys()):
                    try:
                        val = node.get(key)
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(val, String):
                        masked, n = replace(str(val))
                        if n:
                            node[key] = String(masked)
                    elif isinstance(val, (Dictionary, _PropArray)):
                        _scrub_props_node(val, depth + 1)
            else:
                for idx in range(len(node)):
                    try:
                        item = node[idx]
                    except Exception:  # noqa: BLE001
                        continue
                    if isinstance(item, String):
                        masked, n = replace(str(item))
                        if n:
                            node[idx] = String(masked)
                    elif isinstance(item, (Dictionary, _PropArray)):
                        _scrub_props_node(item, depth + 1)

        for props in _iter_resource_properties(pdf):
            _scrub_props_node(props, 0)
    except Exception:  # noqa: BLE001 — the verification decides
        pass

    # C8-B4: scrub XML-entity-unescaped XMP /Metadata streams on Root, pages,
    # XObjects, and any other object carrying a /Metadata stream reference.
    def _scrub_meta_holder(holder: Any) -> None:
        if not isinstance(holder, (Dictionary, Stream)):
            return
        try:
            meta = holder.get("/Metadata")
        except Exception:  # noqa: BLE001
            return
        if not isinstance(meta, Stream):
            return
        try:
            matched = _xmp_matched_targets(meta, targets)
        except Exception:  # noqa: BLE001
            return
        if matched:
            try:
                del holder["/Metadata"]
                xmp_removed.extend(matched)
            except Exception:  # noqa: BLE001
                pass

    try:
        _scrub_meta_holder(pdf.Root)
        for page in pdf.pages:
            _scrub_meta_holder(page)
            res = page.get("/Resources") or {}
            xobjs = res.get("/XObject") or {}
            for key in list(xobjs.keys()):
                try:
                    _scrub_meta_holder(xobjs.get(key))
                except Exception:  # noqa: BLE001
                    continue
            for form in _iter_form_xobjects(page):
                _scrub_meta_holder(form)
        for obj in list(pdf.objects):
            if isinstance(obj, (Dictionary, Stream)) and "/Metadata" in obj:
                _scrub_meta_holder(obj)
    except Exception:  # noqa: BLE001
        pass
    return xmp_removed


#: Streams that carry no text the user reads (fonts, pictures, attachments,
#: the file's own index) — parsing them as drawing commands is meaningless.
_SKIP_STREAM_TYPES = {"/XRef", "/ObjStm", "/EmbeddedFile", "/FontDescriptor"}
_SKIP_STREAM_SUBTYPES = {"/Image", "/Type1C", "/CIDFontType0C", "/OpenType"}


def _every_string_in(
    pdf: Any,
    *,
    _embed_depth: int = 0,
    _embed_state: dict[str, bool] | None = None,
    _embed_budget: list[int] | None = None,
) -> list[str]:
    """Every string anywhere in the file: dictionary values, named destinations
    (``/Dests`` keys, ``Name`` ``/OpenAction``/``/Dest``/``/D``, ``/Names``
    keys), the strings drawn by any page or form stream, field values, notes,
    metadata.

    This is what makes the verification about the FILE rather than about the
    page text pdfplumber renders — a value left in a field, a note, a hidden
    ``/ActualText`` or the document title is found here.
    """
    from pikepdf import Array, Dictionary, Name, Stream, String, parse_content_stream

    out: list[str] = []

    def walk(obj: Any, depth: int) -> None:
        if depth > _MAX_DEPTH:
            return
        if isinstance(obj, String):
            out.append(str(obj))
        elif isinstance(obj, Array):
            for x in obj:
                if not getattr(x, "is_indirect", False):
                    walk(x, depth + 1)
        elif isinstance(obj, Dictionary):
            for key in list(obj.keys()):
                x = obj.get(key)
                if key in ("/Dest", "/OpenAction", "/D") and isinstance(x, Name):
                    out.extend(_pdf_name_texts(x))
                elif key == "/Dests" and isinstance(x, Dictionary):
                    for dk in list(x.keys()):
                        out.extend(_pdf_name_texts(dk))
                        try:
                            out.extend(_dest_texts(x.get(dk)))
                        except Exception:  # noqa: BLE001
                            continue
                if not getattr(x, "is_indirect", False):
                    walk(x, depth + 1)

    js_stream_objgens: set[tuple[int, int]] = set()
    # C10-B2: /JavaScript actions (/OpenAction, /AA, /Names/JavaScript, /JS streams).
    try:
        out.extend(_js_action_texts(pdf, for_scan=False, _seen_streams=js_stream_objgens))
    except Exception:  # noqa: BLE001
        pass

    for obj in pdf.objects:
        if isinstance(obj, Stream):
            walk(obj.stream_dict, 0)
            og = getattr(obj, "objgen", (0, 0))
            if og != (0, 0) and og in js_stream_objgens:
                continue
            kind = str(obj.get("/Type", ""))
            sub = str(obj.get("/Subtype", ""))
            if kind in _SKIP_STREAM_TYPES or sub in _SKIP_STREAM_SUBTYPES:
                continue
            if any(k in obj for k in ("/Length1", "/Length2", "/Length3")):
                continue  # an embedded font program
            if "/N" in obj and sub != "/Form":
                continue  # a colour profile
            if sub == "/XML" or kind == "/Metadata":
                out.extend(_xmp_text_pieces(obj.read_bytes()))
                continue
            try:
                instructions = parse_content_stream(obj)
            except Exception:  # noqa: BLE001 — not drawing commands
                continue
            for ins in instructions:
                for operand in ins.operands:
                    _operand_strings(operand, out)
        else:
            walk(obj, 0)
    try:
        walk(pdf.trailer.get("/Info"), 0)
    except Exception:  # noqa: BLE001
        pass
    xfa = _xfa_text(pdf)
    if xfa:
        out.append(xfa)
    # C9-B4: deep /StructTreeRoot strings beyond _MAX_DEPTH.
    try:
        for elem in _iter_struct_elems(pdf):
            for skey in _STRUCT_TEXT_KEYS:
                sval = elem.get(skey)
                if isinstance(sval, String):
                    out.append(str(sval))
    except Exception:  # noqa: BLE001
        pass
    # C9-B2: /Names/EmbeddedFiles keys, /Filespec metadata, and decoded
    # /EmbeddedFile streams (fail closed in _verify if any target survives).
    try:
        for _arr, _idx, key_obj, _val in _iter_embedded_name_tree_entries(pdf):
            if isinstance(key_obj, String):
                out.append(str(key_obj))
        for fs in _iter_filespecs(pdf):
            for fkey in _FILESPEC_TEXT_KEYS:
                fval = fs.get(fkey)
                if isinstance(fval, String):
                    out.append(str(fval))
        for stream in _iter_embedded_file_streams(pdf):
            out.extend(
                _embedded_stream_texts(
                    stream,
                    for_scan=False,
                    _depth=_embed_depth,
                    _budget=_embed_budget,
                    _state=_embed_state,
                )
            )
    except Exception:  # noqa: BLE001
        if _embed_state is not None:
            _embed_state["truncated"] = True
    # C13-B3 + C14-B2: explicit catalog structures (/OpenAction, /AA, /Dests,
    # /Names/Dests, /Names/JavaScript, /Outlines /Dest, /Annots /Dest, /OCGs,
    # /PageLabels, /Threads /I) so deeply nested direct dicts/arrays never evade _verify().
    try:
        out.extend(_catalog_structure_texts(pdf))
    except Exception:  # noqa: BLE001
        pass
    # C15-B1: inline BDC/DP property dicts & /Resources /Properties dicts.
    try:
        out.extend(_marked_content_and_properties_texts(pdf))
    except Exception:  # noqa: BLE001
        pass
    return out


def _verify(written: Path, targets: list[str]) -> None:
    """Re-read the written file and prove the targets are gone.

    The transform is heuristic; this is not. A PDF that looks redacted while
    still carrying the SSN is the worst thing this module could produce, so the
    guarantee is made against the actual bytes on disk rather than against the
    intent of the code above. Since v1.499.3 that means the page text AND every
    string in the file — field values, what fields and notes draw, metadata —
    not only what the page renders.
    """
    from pikepdf import Pdf

    from .readers import extract_text

    embed_state: dict[str, bool] = {"truncated": False}
    try:
        text = extract_text(written)
        with Pdf.open(str(written)) as pdf:
            strings = _every_string_in(pdf, _embed_state=embed_state)
    except Exception as exc:  # noqa: BLE001 — unverifiable is not verified
        written.unlink(missing_ok=True)
        raise RedactionUnverified(f"could not re-read the output: {exc}") from exc

    hay = " ".join(text.split()).lower()
    hidden = [" ".join(s.split()).lower() for s in strings]
    survivors = []
    for v in targets:
        needle = " ".join(v.split()).lower()
        if needle in hay or any(needle in s for s in hidden):
            survivors.append(v)
    if survivors:
        written.unlink(missing_ok=True)
        shown = ", ".join(repr(s) for s in survivors[:3])
        raise RedactionUnverified(
            f"{len(survivors)} value(s) still extractable after redaction: {shown}"
        )
    if embed_state["truncated"]:
        written.unlink(missing_ok=True)
        raise EmbeddedFileContainsTarget(
            "this PDF has an embedded file that could not be fully inspected "
            "(it exceeds safety limits or is unreadable), so no redacted copy "
            "was kept. The original is unchanged."
        )
