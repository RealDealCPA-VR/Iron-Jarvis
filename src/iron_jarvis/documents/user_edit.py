"""What the user TYPES on the canvas beside the chat (next leaps 34-b).

Double-click a paragraph, a table cell or (in a markdown file) a block on the
canvas, type, and leave it: ``POST /documents/blocks/edit`` writes the change
into the file itself. What holds:

* The look is kept. Only the words that changed are rewritten: every run before
  and after the change keeps its own XML, and new words take the look of the
  run they were typed after (the run they were typed before, at the start), as
  Word does. A line break (Shift+Enter) is a line break in that paragraph; in a
  table cell it starts a new paragraph of the cell, in the look of the
  paragraph it follows.
* Only that part changes, proven the way a change Jarvis makes is
  (``block_edit.scoped_docx_edit`` / ``block_edit.edit_markdown``): every other
  block is byte for byte as it was, or nothing is written.
* Nothing is lost. The file as it was is kept as a version first (when no
  version holds it yet), the typed change becomes a version made by YOU, and a
  file that changed after the canvas read it (another window, Word, a change
  from the chat) is refused by its sha256, as is a Word document Word has open
  ("Open in Word: change it there"). The check and the write happen under the
  file's one lock (``versions.file_lock``), which every canvas writer takes.

BLOCKING throughout: the route hops off the loop.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any

from . import versions
from .blocks import (
    BLOCK_ID_RX,
    MAX_TABLE_COLS,
    MAX_TABLE_ROWS,
    _local,
    _w,
    docx_units,
    file_sha256,
    is_canvas_file,
    load_docx,
    md_split,
    paragraph_runs,
    read_md_text,
    split_lines,
    strip_bom,
    unit_lock,
)

#: The most one part may hold after typing (a page or two is far less).
MAX_TYPED_CHARS = 100_000

OPEN_IN_WORD = "Open in Word: change it there."
CHANGED = (
    "This file changed after the canvas showed it, so what you typed was not saved. "
    "The canvas shows the file as it is now."
)
NO_BASE = "The canvas did not say which version of the file it showed, so nothing was saved."
GONE = "That part is not in this document any more, so nothing was saved."
OUTSIDE = "What you typed would also have changed another part of the document, so nothing was saved."
NOT_TYPED = "This part holds something the canvas can't type into, so nothing was saved. Ask in the chat to change it."

_XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
#: What an XML document cannot hold (and a lone surrogate, which no file can).
_UNWRITABLE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f￾￿\ud800-\udfff]")
#: The one-character pieces of a run, as the canvas reads them (blocks._run_text).
_ONE_CHAR = {"tab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-"}


class TypedEditRefused(ValueError):
    """What was typed could not be saved. The message is a sentence for the
    user; ``code`` is what the route answers by: ``changed`` and
    ``open_in_word`` are 409 (the file is not as the canvas showed it, or Word
    holds it), the rest 422."""

    def __init__(self, words: str, code: str = "refused") -> None:
        super().__init__(words)
        self.code = code


def clean_typed(text: Any) -> str:
    """Typed text as a file can hold it: one kind of line end, nothing an XML
    document refuses."""
    s = "" if text is None else str(text)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    return _UNWRITABLE.sub("", s)


# ------------------------------------------------------------- paragraphs ---


def _el(tag: str) -> Any:
    from docx.oxml import OxmlElement

    return OxmlElement(tag)


def _set_t(t: Any, text: str) -> None:
    t.text = text
    if text != text.strip():
        t.set(_XML_SPACE, "preserve")


def _new_t(text: str) -> Any:
    t = _el("w:t")
    _set_t(t, text)
    return t


def text_elements(text: str) -> "list[Any]":
    """``w:t`` / ``w:tab`` / ``w:br`` elements that read as *text*."""
    out: list[Any] = []
    buf: list[str] = []

    def flush() -> None:
        if buf:
            out.append(_new_t("".join(buf)))
            buf.clear()

    for ch in text:
        if ch == "\t":
            flush()
            out.append(_el("w:tab"))
        elif ch == "\n":
            flush()
            out.append(_el("w:br"))
        else:
            buf.append(ch)
    flush()
    return out


def _pieces(p: Any) -> "list[list[Any]]":
    """``[run, child, start, text]`` for every child of the paragraph's runs
    that carries text, in order (a run's look, a page-break mark and a soft
    hyphen carry none)."""
    out: list[list[Any]] = []
    pos = 0
    for r in p.iterchildren(_w("r")):
        for c in r:
            if not isinstance(c.tag, str):
                continue
            name = _local(c.tag)
            if name == "t":
                s = c.text or ""
            elif name in _ONE_CHAR:
                s = _ONE_CHAR[name]
            else:
                continue
            if s:
                out.append([r, c, pos, s])
                pos += len(s)
    return out


def paragraph_text(p: Any) -> str:
    """The paragraph's text exactly as the canvas shows it."""
    return "".join(r["t"] for r in paragraph_runs(p))


#: What only a paragraph MARK's look holds, never a run's (a tracked change
#: locks the paragraph anyway).
_MARK_ONLY = ("ins", "del", "moveFrom", "moveTo", "rPrChange")


def _new_words_look(p: Any) -> Any:
    """A copy of the look (``w:rPr``) new words take in paragraph *p* when no
    word is there to follow: its first run's, else its paragraph mark's. None
    when it has none."""
    r = p.find(_w("r"))
    if r is not None:
        rpr = r.find(_w("rPr"))
        return copy.deepcopy(rpr) if rpr is not None else None
    ppr = p.find(_w("pPr"))
    mark = ppr.find(_w("rPr")) if ppr is not None else None
    if mark is None:
        return None
    out = _el("w:rPr")
    for child in mark:
        if isinstance(child.tag, str) and _local(child.tag) not in _MARK_ONLY:
            out.append(copy.deepcopy(child))
    return out if len(out) else None


#: Above this many characters (old and new together) a paragraph is compared
#: as one changed stretch instead of word by word. 34-b review (round 4):
#: below it the word diff is ``versions.bounded_opcodes`` (at most
#: ``DIFF_PIECE_MAX`` words a side per comparison, ``DIFF_CELLS_MAX`` in
#: all), so a long paragraph rewritten never holds the file's lock for long.
WORD_DIFF_MAX = 20_000
_TOKEN_RX = re.compile(r"\w+|\s+|[^\w\s]")


def _changes(old: str, new: str) -> "list[tuple[int, int, str]]":
    """What turns *old* into *new*: ``(start, end, text)`` stretches of *old*
    to replace, word by word (whole words stay whole, so a word keeps its own
    look), earliest first. Bounded (``versions.bounded_opcodes``): a stretch
    past its bounds is one change, in the look of its first word."""
    if len(old) + len(new) > WORD_DIFF_MAX:
        a = 0
        while a < len(old) and a < len(new) and old[a] == new[a]:
            a += 1
        s = 0
        while s < len(old) - a and s < len(new) - a and old[-1 - s] == new[-1 - s]:
            s += 1
        return [(a, len(old) - s, new[a:len(new) - s])]
    ta, tb = _TOKEN_RX.findall(old), _TOKEN_RX.findall(new)
    oa, ob = [0], [0]
    for t in ta:
        oa.append(oa[-1] + len(t))
    for t in tb:
        ob.append(ob[-1] + len(t))
    out: list[tuple[int, int, str]] = []
    for tag, i1, i2, j1, j2 in versions.bounded_opcodes(ta, tb):
        if tag != "equal":
            out.append((oa[i1], oa[i2], new[ob[j1]:ob[j2]]))
    return out


def _piece_at(pieces: "list[list[Any]]", pos: int) -> "list[Any] | None":
    for pc in pieces:
        if pc[2] <= pos < pc[2] + len(pc[3]):
            return pc
    return None


def _change_one(p: Any, a: int, b: int, mid: str) -> None:
    """Replace characters ``[a, b)`` of paragraph *p*'s text with *mid*.

    New words take the look of the words they replace (the first of them);
    words only put in take the look of the character before them (the one
    after them, at the very start), as Word does. Every run the change does
    not reach keeps its XML as it was."""
    pieces = _pieces(p)
    if not pieces:
        run = p.find(_w("r"))
        if run is None:
            run = _el("w:r")
            look = _new_words_look(p)
            if look is not None:
                run.append(look)
            p.append(run)
        for el in text_elements(mid):
            run.append(el)
        return
    if b > a:
        anchor = _piece_at(pieces, a)
    elif a > 0:
        anchor = _piece_at(pieces, a - 1)
    else:
        anchor = pieces[0]
    if anchor is None:  # past the end: after the last character
        anchor = pieces[-1]
    off = a - anchor[2]
    anchor_child = anchor[1]
    anchor_is_t = _local(anchor_child.tag) == "t"
    new_els = text_elements(mid) if mid else []
    if not anchor_is_t and new_els:
        # A tab or a line break: the words go just before it (its place is
        # replaced, or the change starts at it) or just after it.
        if off <= 0:
            for el in new_els:
                anchor_child.addprevious(el)
        else:
            at = anchor_child
            for el in new_els:
                at.addnext(el)
                at = el
    touched: list[Any] = []
    for pc in pieces:
        run, child, st, txt = pc
        en = st + len(txt)
        if en <= a or st >= b:
            continue
        lo, hi = max(a, st) - st, min(b, en) - st
        touched.append(run)
        if _local(child.tag) == "t":
            pc[3] = txt[:lo] + txt[hi:]
            _set_t(child, pc[3])
        else:
            run.remove(child)
    if anchor_is_t and mid:
        txt = anchor_child.text or ""
        if "\t" not in mid and "\n" not in mid:
            _set_t(anchor_child, txt[:off] + mid + txt[off:])
        else:
            head, tail = txt[:off], txt[off:]
            _set_t(anchor_child, head)
            at = anchor_child
            for el in new_els:
                at.addnext(el)
                at = el
            if tail:
                at.addnext(_new_t(tail))
    # Tidy: an emptied w:t goes, and so does a run left with only its look.
    for pc in pieces:
        child = pc[1]
        if _local(child.tag) == "t" and child.getparent() is not None and not (child.text or ""):
            parent = child.getparent()
            parent.remove(child)
            touched.append(parent)
    for run in touched:
        if run.getparent() is not None and all(
            _local(ch.tag) == "rPr" for ch in run if isinstance(ch.tag, str)
        ):
            run.getparent().remove(run)


def set_paragraph_text(p: Any, new: str) -> bool:
    """Make paragraph *p* read *new*, rewriting only the words that changed
    (:func:`_changes`, applied from the last to the first so no change moves
    another's place; :func:`_change_one` keeps the look). Returns False when
    nothing changed. Raises :class:`TypedEditRefused` when the paragraph would
    not then read *new* (it holds something the canvas does not model)."""
    old = "".join(pc[3] for pc in _pieces(p))
    if old != paragraph_text(p):
        raise TypedEditRefused(NOT_TYPED, code="locked")
    if old == new:
        return False
    for a, b, mid in reversed(_changes(old, new)):
        _change_one(p, a, b, mid)
    if paragraph_text(p) != new:
        raise TypedEditRefused(NOT_TYPED, code="locked")
    return True


def _paragraph_like(model: Any, text: str) -> Any:
    """A new paragraph in *model*'s look (its settings and its first run's
    look) reading *text*."""
    p = _el("w:p")
    ppr = model.find(_w("pPr")) if model is not None else None
    if ppr is not None:
        p.append(copy.deepcopy(ppr))
    run = _el("w:r")
    look = _new_words_look(model) if model is not None else None
    if look is not None:
        run.append(look)
    for el in text_elements(text):
        run.append(el)
    if len(run):
        p.append(run)
    return p


def _bookmarks_of(p: Any) -> "list[Any]":
    return [b for b in p if isinstance(b.tag, str) and _local(b.tag) in ("bookmarkStart", "bookmarkEnd")]


def set_cell_text(tc: Any, new: str) -> bool:
    """Make table cell *tc* read *new* (its paragraphs joined by line ends, as
    the canvas shows a cell). Lines that did not change keep their paragraphs
    as they are; changed lines are typed into the paragraph in their place
    (look kept); a new line is a new paragraph in the look of the one before
    it; a line taken away takes its paragraph (its bookmarks move to the one
    before). Returns False when nothing changed."""
    paras = list(tc.iterchildren(_w("p")))
    if not paras or list(tc.iter(_w("p"))) != paras:
        raise TypedEditRefused(NOT_TYPED, code="locked")
    texts = [paragraph_text(p) for p in paras]
    old = "\n".join(texts)
    if old == new:
        return False
    lines = new.split("\n")
    if any("\n" in t for t in texts):
        # A line break INSIDE one of the cell's paragraphs: a line cannot be
        # told from a paragraph, so each paragraph keeps its own lines.
        old_lines = old.split("\n")
        if len(lines) != len(old_lines):
            raise TypedEditRefused(
                "This cell has line breaks inside a paragraph, so a line can't be added or "
                "taken away here. Nothing was saved. Ask in the chat to change it.",
                code="locked",
            )
        k = 0
        for p, t in zip(paras, texts):
            count = t.count("\n") + 1
            set_paragraph_text(p, "\n".join(lines[k:k + count]))
            k += count
        return True
    i = 0
    while i < len(texts) and i < len(lines) and texts[i] == lines[i]:
        i += 1
    j = 0
    while j < len(texts) - i and j < len(lines) - i and texts[-1 - j] == lines[-1 - j]:
        j += 1
    old_mid = paras[i:len(paras) - j]
    new_mid = lines[i:len(lines) - j]
    for p, line in zip(old_mid, new_mid):
        set_paragraph_text(p, line)
    if len(new_mid) > len(old_mid):
        at = old_mid[-1] if old_mid else (paras[i - 1] if i > 0 else None)
        model = at if at is not None else paras[0]
        for line in new_mid[len(old_mid):]:
            np_ = _paragraph_like(model, line)
            if at is None:
                paras[0].addprevious(np_)
            else:
                at.addnext(np_)
            at = np_
    elif len(old_mid) > len(new_mid):
        extra = old_mid[len(new_mid):]
        keep = old_mid[len(new_mid) - 1] if new_mid else (paras[i - 1] if i > 0 else None)
        if keep is None:  # every leading paragraph went: the first one left
            rest = [p for p in paras if p not in extra]
            keep = rest[0] if rest else None
        for p in extra:
            for b in _bookmarks_of(p):
                if keep is not None:
                    keep.append(b)
            tc.remove(p)
    got = "\n".join(paragraph_text(p) for p in tc.iterchildren(_w("p")))
    if got != new:
        raise TypedEditRefused(NOT_TYPED, code="locked")
    return True


# ------------------------------------------------------------------ files ---


def _cell(tbl: Any, row: Any, column: Any) -> Any:
    try:
        r, c = int(row), int(column)
    except (TypeError, ValueError):
        raise TypedEditRefused("Say which cell of the table was typed into.", code="no_block") from None
    trs = list(tbl.iterchildren(_w("tr")))[:MAX_TABLE_ROWS]
    if not 1 <= r <= len(trs):
        raise TypedEditRefused(GONE, code="no_block")
    tcs = list(trs[r - 1].iterchildren(_w("tc")))[:MAX_TABLE_COLS]
    if not 1 <= c <= len(tcs):
        raise TypedEditRefused(GONE, code="no_block")
    return tcs[c - 1]


def _type_docx(path: Path, block: str, text: str, row: Any, column: Any) -> "tuple[Any, str] | None":
    """Type into *block* of the Word document in memory. Returns the edit's
    state for the write, or None when what was typed is what is there."""
    from .block_edit import _xml, other_parts, root_skeleton

    doc = load_docx(path)
    units = docx_units(doc)
    unit = next((u for u in units if u.id == block), None)
    if unit is None or unit.kind == "section":
        raise TypedEditRefused(GONE, code="no_block")
    why = unit_lock(unit)  # never empty for a part that is not a paragraph or a table
    if why or unit.kind not in ("paragraph", "table"):
        raise TypedEditRefused(f"This part can't be changed here: {why}", code="locked")
    before_xml = {u.id: _xml(u.el) for u in units}
    parts_before = other_parts(doc)
    skeleton = root_skeleton(doc)
    if unit.kind == "paragraph":
        if row is not None or column is not None:
            raise TypedEditRefused(GONE, code="no_block")
        said = paragraph_text(unit.el)
        changed = set_paragraph_text(unit.el, text)
        words = (
            f"typed into a paragraph ({_quoted(text)})" if text.strip()
            else f"emptied a paragraph (it said {_quoted(said)})"
        )
    else:
        tc = _cell(unit.el, row, column)
        changed = set_cell_text(tc, text)
        tables = [u for u in units if u.kind == "table"]
        which = "the table" if len(tables) == 1 else f"table {tables.index(unit) + 1}"
        words = f"typed into {which}, row {int(row)}, column {int(column)}"
    if not changed:
        return None
    return (doc, units, before_xml, parts_before, skeleton), words


#: 34-b review: how much of a paragraph its version's words quote.
QUOTE_CHARS = 40


def _quoted(text: str) -> str:
    """A paragraph in a version's words: its first words, in quotes, on one
    line (a user reads words, never a block id)."""
    one = " ".join(str(text or "").split())
    if len(one) > QUOTE_CHARS:
        cut = one[:QUOTE_CHARS]
        if " " in cut[QUOTE_CHARS // 2:]:  # end on a whole word
            cut = cut[:cut.rfind(" ")]
        one = cut.rstrip(" ,;:") + "…"
    return f'"{one}"'


def _md_block(path: Path, block: str) -> str:
    """The raw text of markdown block *block* (its lines, as the file holds
    them). Refuses a block holding bytes that are not text: the canvas shows
    those as a replacement mark, and typing would write the mark."""
    text = strip_bom(read_md_text(path))
    found = next((b for b in md_split(text) if b.id == block), None)
    if found is None:
        raise TypedEditRefused(GONE, code="no_block")
    lines = split_lines(text)
    body = "\n".join(lines[found.start - 1:found.end])
    if any("\udc80" <= ch <= "\udcff" for ch in body):
        raise TypedEditRefused(
            "This part holds characters the canvas can't show, so nothing was saved. "
            "Change it in another program, or ask in the chat.",
            code="locked",
        )
    return body


KEEP_FAILED = (
    "The file as it is now could not be kept as a version first, so what you typed "
    "was not saved. Nothing was changed."
)


def _keep_first(engine: Any, home: "str | Path", p: Path) -> None:
    """The file as it is now is kept as a version BEFORE the typed change is
    written, or nothing is written: a change is never made over a state that
    is kept nowhere."""
    if versions.keep_current(engine, home, p) is None:
        raise TypedEditRefused(KEEP_FAILED, code="refused")


def type_into(
    engine: Any,
    home: "str | Path",
    path: "str | Path",
    *,
    block: str,
    text: Any,
    base_sha256: str,
    row: Any = None,
    column: Any = None,
) -> "dict[str, Any]":
    """Save what the user typed into one part of a canvas file, as a version
    made by them. Answers ``{changed, path, sha256, version, words}``
    (``changed`` False, nothing written and no version, when the part already
    reads *text*). Raises :class:`TypedEditRefused` with nothing written."""
    from .block_edit import ScopeError, edit_markdown, scoped_docx_edit

    p = Path(str(path))
    block = str(block or "").strip()
    if not BLOCK_ID_RX.match(block):
        raise TypedEditRefused(GONE, code="no_block")
    if not is_canvas_file(p):
        raise TypedEditRefused("The canvas types into Word documents and markdown files.", code="refused")
    typed = clean_typed(text)
    if len(typed) > MAX_TYPED_CHARS:
        raise TypedEditRefused(
            f"That is too long for one part ({len(typed):,} characters; at most {MAX_TYPED_CHARS:,}), "
            "so nothing was saved.",
            code="too_long",
        )
    base = str(base_sha256 or "").strip().lower()
    if not base:
        raise TypedEditRefused(NO_BASE, code="changed")
    docx_file = p.suffix.lower() == ".docx"
    if docx_file != block.startswith(("p:", "t:", "x:")):
        raise TypedEditRefused(GONE, code="no_block")
    with versions.file_lock(p):
        if docx_file and versions.open_in_word(p):
            raise TypedEditRefused(OPEN_IN_WORD, code="open_in_word")
        if file_sha256(p) != base:
            raise TypedEditRefused(CHANGED, code="changed")
        if docx_file:
            planned = _type_docx(p, block, typed, row, column)
            if planned is None:
                return {"changed": False, "path": str(p), "sha256": base, "version": None, "words": ""}
            (doc, units, before_xml, parts_before, skeleton), words = planned
            _keep_first(engine, home, p)
            try:
                scoped_docx_edit(p, p, doc, units, [block], before_xml, parts_before, skeleton)
            except ScopeError as exc:
                raise TypedEditRefused(OUTSIDE, code="refused") from exc
        else:
            if row is not None or column is not None:
                raise TypedEditRefused(GONE, code="no_block")
            if _md_block(p, block) == typed.rstrip("\n"):
                return {"changed": False, "path": str(p), "sha256": base, "version": None, "words": ""}
            first, last = block[2:].split("-")
            # 34-b review: an emptied block says so, like an emptied paragraph.
            words = ("typed into " if typed.strip() else "emptied ") + (
                f"line {first}" if first == last else f"lines {first} to {last}"
            )
            _keep_first(engine, home, p)
            try:
                edit_markdown(p, p, [{"op": "replace_block", "block": block, "markdown": typed}], [block])
            except ScopeError as exc:
                raise TypedEditRefused(OUTSIDE, code="refused") from exc
        data = p.read_bytes()
        kept = versions.record(engine, home, p, data, made_by="you", words=words)
    return {
        "changed": True,
        "path": str(p),
        "sha256": versions._sha(data),
        "version": versions.as_dict(kept) if kept is not None else None,
        "words": words,
    }


__all__ = [
    "CHANGED",
    "MAX_TYPED_CHARS",
    "OPEN_IN_WORD",
    "TypedEditRefused",
    "clean_typed",
    "paragraph_text",
    "set_cell_text",
    "set_paragraph_text",
    "text_elements",
    "type_into",
]
