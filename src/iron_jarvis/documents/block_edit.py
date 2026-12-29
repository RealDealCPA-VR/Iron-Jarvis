"""Change ONLY the selected part of a document, proven by code (idea 34-a).

Two halves:

* ``replace_block`` builds a paragraph or a table from markdown in the block's
  OWN look (its paragraph settings, its first run's font, its table's style,
  borders and cell settings) and puts it where the block was.
* the scope check: after every operation ran on the document in memory, each
  block OUTSIDE the selection must be exactly its earlier self, in the same
  order, and nothing new may appear outside the selection's places. If one
  differs, nothing is written and the error names it.

And the write itself only changes what was selected: for a ``.docx`` the
document part is rebuilt from the ORIGINAL bytes with only the selected
blocks' bytes swapped for the new ones, and every other part of the file is
copied as it was; for a ``.md`` the selected lines are swapped and every other
byte is kept. So "the rest of the document is unchanged" holds byte for byte,
not merely "looks the same".

BLOCKING throughout: callers hop off the loop.
"""

from __future__ import annotations

import copy
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Callable

from ..tools.base import apart

from .blocks import (
    BLOCK_ID_RX,
    W_NS,
    Unit,
    _heading_level,
    _style_name,
    _w,
    docx_units,
    md_split,
    read_md_text,
    split_lines,
    unit_lock,
)

#: How many blocks one call may name in its scope (a selection is a part).
MAX_SCOPE = 50
#: The longest markdown one replace_block takes.
MAX_MARKDOWN = 200_000


class ScopeError(ValueError):
    """A scoped change that could not be made. The message is relayed."""


def clean_scope(raw: Any) -> "list[str]":
    """The block ids of a ``scope_blocks`` argument, checked: a list of ids
    such as ``p:3`` / ``t:1`` / ``l:4-9``. Raises :class:`ScopeError`."""
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [s for s in re.split(r"[\s,]+", raw) if s]
    if not isinstance(raw, (list, tuple)):
        raise ScopeError("scope_blocks must be a list of block ids such as \"p:3\" or \"t:1\"")
    out: list[str] = []
    for v in raw:
        s = str(v or "").strip()
        if not BLOCK_ID_RX.match(s):
            raise ScopeError(f"\"{s}\" is not a block id (they look like p:3, t:1 or l:4-9)")
        if s not in out:
            out.append(s)
    if not out:
        raise ScopeError("scope_blocks is empty: name the selected blocks")
    if len(out) > MAX_SCOPE:
        raise ScopeError(f"scope_blocks names {len(out)} blocks; at most {MAX_SCOPE}")
    return out


# --------------------------------------------------------- markdown parse ---

_TABLE_SEP_RX = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")
_LIST_RX = re.compile(r"^\s*([-*+]|(\d{1,3})[.)])\s+(.*)$")
_HEAD_RX = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")


def _split_row(line: str) -> "list[str]":
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    cells = re.split(r"(?<!\\)\|", s)
    return [c.strip().replace("\\|", "|") for c in cells]


def parse_markdown(md: str) -> "list[dict[str, Any]]":
    """Markdown as a list of pieces: ``{kind: heading, level, text}``,
    ``{kind: paragraph, text}``, ``{kind: item, ordered, text}``, ``{kind:
    table, rows}``. Lines of one paragraph join with a space."""
    lines = md.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[dict[str, Any]] = []
    para: list[str] = []

    def flush() -> None:
        if para:
            out.append({"kind": "paragraph", "text": " ".join(s.strip() for s in para)})
            para.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            flush()
            i += 1
            continue
        if line.lstrip().startswith("|"):
            flush()
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                if not _TABLE_SEP_RX.match(lines[i]):
                    rows.append(_split_row(lines[i]))
                i += 1
            if rows:
                out.append({"kind": "table", "rows": rows})
            continue
        head = _HEAD_RX.match(line)
        if head:
            flush()
            out.append({"kind": "heading", "level": len(head.group(1)), "text": head.group(2)})
            i += 1
            continue
        item = _LIST_RX.match(line)
        if item:
            flush()
            out.append({"kind": "item", "ordered": bool(item.group(2)), "text": item.group(3)})
            i += 1
            continue
        para.append(line)
        i += 1
    flush()
    return out


_INLINE_RX = re.compile(r"(\*\*|__)(.+?)\1|(\*|_)(?=\S)(.+?)(?<=\S)\3|`([^`]+)`")


def inline_runs(text: str) -> "list[tuple[str, bool, bool]]":
    """``(text, bold, italic)`` pieces of one line's inline markdown."""
    out: list[tuple[str, bool, bool]] = []
    pos = 0
    for m in _INLINE_RX.finditer(text):
        if m.start() > pos:
            out.append((text[pos:m.start()], False, False))
        if m.group(2) is not None:
            out.append((m.group(2), True, False))
        elif m.group(4) is not None:
            out.append((m.group(4), False, True))
        else:
            out.append((m.group(5), False, False))
        pos = m.end()
    if pos < len(text):
        out.append((text[pos:], False, False))
    return [(t.replace("\\*", "*").replace("\\_", "_"), b, i) for t, b, i in out if t]


# ------------------------------------------------------------ docx build ---


def _el(tag: str, **attrs: str) -> Any:
    from docx.oxml import OxmlElement

    e = OxmlElement(tag)
    for k, v in attrs.items():
        e.set(_w(k), v)
    return e


def _style_id(doc: Any, name: str) -> str:
    try:
        for st in doc.styles:
            if str(st.name or "").lower() == name.lower():
                return str(st.style_id)
    except Exception:  # noqa: BLE001
        pass
    return ""


def _set_flag(rpr: Any, tag: str, on: bool) -> None:
    existing = rpr.find(_w(tag))
    if existing is not None:
        rpr.remove(existing)
    if on:
        # rPr children have an order; bold and italic come early, so put them
        # after any rStyle / rFonts that lead.
        el = _el(f"w:{tag}")
        lead = [c for c in rpr if c.tag in (_w("rStyle"), _w("rFonts"), _w("b"), _w("bCs"), _w("i"))]
        if lead:
            lead[-1].addnext(el)
        else:
            rpr.insert(0, el)


def _run(text: str, rpr: Any, bold: bool, italic: bool) -> Any:
    r = _el("w:r")
    look = copy.deepcopy(rpr) if rpr is not None else None
    if bold or italic:
        if look is None:
            look = _el("w:rPr")
        if bold:
            _set_flag(look, "b", True)
        if italic:
            _set_flag(look, "i", True)
    if look is not None and len(look):
        r.append(look)
    parts = text.split("\t")
    for n, part in enumerate(parts):
        if n:
            r.append(_el("w:tab"))
        if part:
            t = _el("w:t")
            t.text = part
            if part != part.strip():
                t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            r.append(t)
    return r


def _paragraph(text: str, ppr: Any, rpr: Any) -> Any:
    p = _el("w:p")
    if ppr is not None:
        p.append(copy.deepcopy(ppr))
    for piece, b, i in inline_runs(text):
        p.append(_run(piece, rpr, b, i))
    return p


def _ppr_with_style(ppr: Any, style_id: str) -> Any:
    out = copy.deepcopy(ppr) if ppr is not None else _el("w:pPr")
    for old in out.findall(_w("pStyle")):
        out.remove(old)
    for old in out.findall(_w("numPr")):
        out.remove(old)
    if style_id:
        out.insert(0, _el("w:pStyle", val=style_id))
    return out


def _first_rpr(p: Any) -> Any:
    if p is None:
        return None
    r = p.find(_w("r"))
    if r is None:
        rpr = p.find(f"{_w('pPr')}/{_w('rPr')}")  # the paragraph mark's look
        return rpr
    return r.find(_w("rPr"))


class _Look:
    """The look new content takes: the replaced block's own."""

    def __init__(self, doc: Any, unit: Unit) -> None:
        self.doc = doc
        self.para = unit.el if unit.kind == "paragraph" else None
        self.tbl = unit.el if unit.kind == "table" else None
        ppr = self.para.find(_w("pPr")) if self.para is not None else None
        self.ppr = ppr
        self.rpr = _first_rpr(self.para)
        style = _style_name(doc, self.para, "pPr", "pStyle") if self.para is not None else ""
        self.level = _heading_level(style)
        self.is_list = ppr is not None and ppr.find(_w("numPr")) is not None

    # -- paragraphs --
    def paragraph(self, piece: "dict[str, Any]") -> Any:
        kind = piece["kind"]
        text = str(piece.get("text") or "")
        if kind == "heading":
            level = int(piece.get("level") or 1)
            if self.para is not None and self.level == level:
                return _paragraph(text, self.ppr, self.rpr)
            sid = _style_id(self.doc, "Title" if level == 0 else f"Heading {level}")
            if sid:
                return _paragraph(text, _ppr_with_style(self.ppr if self.level else None, sid), None)
            return _paragraph(f"**{text}**", self.ppr if not self.level else None, self.rpr)
        if kind == "item":
            if self.is_list:
                return _paragraph(text, self.ppr, self.rpr)
            sid = _style_id(self.doc, "List Number" if piece.get("ordered") else "List Bullet")
            if sid:
                plain = None if self.level else self.ppr
                return _paragraph(text, _ppr_with_style(plain, sid), None if self.level else self.rpr)
            return _paragraph("• " + text, None if self.level else self.ppr, None if self.level else self.rpr)
        # a plain paragraph: the block's look, unless the block is a heading
        if self.para is not None and not self.level and not self.is_list:
            return _paragraph(text, self.ppr, self.rpr)
        if self.para is not None and self.is_list and not self.level:
            ppr = copy.deepcopy(self.ppr)
            for old in ppr.findall(_w("numPr")):
                ppr.remove(old)
            for old in ppr.findall(_w("pStyle")):
                ppr.remove(old)
            return _paragraph(text, ppr if len(ppr) else None, self.rpr)
        return _paragraph(text, None, None)

    # -- tables --
    def table(self, rows: "list[list[str]]") -> Any:
        width = max(1, max(len(r) for r in rows))
        rows = [r + [""] * (width - len(r)) for r in rows]
        src = self.tbl
        tbl = _el("w:tbl")
        if src is not None and src.find(_w("tblPr")) is not None:
            tbl.append(copy.deepcopy(src.find(_w("tblPr"))))
        else:
            tblpr = _el("w:tblPr")
            sid = _style_id(self.doc, "Table Grid")
            if sid:
                tblpr.append(_el("w:tblStyle", val=sid))
            tblpr.append(_el("w:tblW", w="0", type="auto"))
            tbl.append(tblpr)
        old_cols: list[Any] = []
        if src is not None and src.find(_w("tblGrid")) is not None:
            old_cols = list(src.find(_w("tblGrid")).iterchildren(_w("gridCol")))
        if len(old_cols) == width:
            widths = [c.get(_w("w")) or "" for c in old_cols]
        else:
            total = 0
            for c in old_cols:
                try:
                    total += int(c.get(_w("w")) or 0)
                except ValueError:
                    pass
            total = total or 9000
            widths = [str(total // width)] * width
        grid = _el("w:tblGrid")
        for w in widths:
            grid.append(_el("w:gridCol", w=w) if w else _el("w:gridCol"))
        tbl.append(grid)
        src_rows = list(src.iterchildren(_w("tr"))) if src is not None else []
        for n, row in enumerate(rows):
            model = None
            if src_rows:
                model = src_rows[0] if n == 0 else (src_rows[1] if len(src_rows) > 1 else src_rows[0])
            tbl.append(self._row(row, model, widths, n == 0))
        return tbl

    def _row(self, cells: "list[str]", model: Any, widths: "list[str]", header: bool) -> Any:
        tr = _el("w:tr")
        model_cells = list(model.iterchildren(_w("tc"))) if model is not None else []
        if model is not None and model.find(_w("trPr")) is not None:
            tr.append(copy.deepcopy(model.find(_w("trPr"))))
        for c, text in enumerate(cells):
            mc = model_cells[min(c, len(model_cells) - 1)] if model_cells else None
            tc = _el("w:tc")
            tcpr = copy.deepcopy(mc.find(_w("tcPr"))) if mc is not None and mc.find(_w("tcPr")) is not None else _el("w:tcPr")
            for gone in ("gridSpan", "vMerge", "hMerge"):
                for old in tcpr.findall(_w(gone)):
                    tcpr.remove(old)
            for old in tcpr.findall(_w("tcW")):
                tcpr.remove(old)
            if widths[c]:
                tcpr.insert(0, _el("w:tcW", w=widths[c], type="dxa"))
            tc.append(tcpr)
            mp = mc.find(_w("p")) if mc is not None else None
            ppr = mp.find(_w("pPr")) if mp is not None else None
            rpr = _first_rpr(mp)
            lines = str(text).split("<br>") if "<br>" in str(text) else [str(text)]
            for line in lines:
                tc.append(_paragraph(line, ppr, rpr))
            tr.append(tc)
        return tr


def _bookmarks(el: Any) -> "tuple[list[Any], list[Any]]":
    starts = [copy.deepcopy(b) for b in el.iter(_w("bookmarkStart"))]
    ends = [copy.deepcopy(b) for b in el.iter(_w("bookmarkEnd"))]
    return starts, ends


def _first_p(el: Any) -> Any:
    return el if el.tag == _w("p") else next(el.iter(_w("p")), None)


def _last_p(el: Any) -> Any:
    if el.tag == _w("p"):
        return el
    ps = list(el.iter(_w("p")))
    return ps[-1] if ps else None


def build_replacement(doc: Any, unit: Unit, markdown: str) -> "list[Any]":
    """The new body elements for *unit* from *markdown*, in its own look.
    Bookmarks the block held are kept (at the start and end of the new part),
    so a cross-reference to it still finds it."""
    pieces = parse_markdown(markdown)
    look = _Look(doc, unit)
    new: list[Any] = []
    for piece in pieces:
        if piece["kind"] == "table":
            new.append(look.table(piece["rows"]))
        else:
            new.append(look.paragraph(piece))
    starts, ends = _bookmarks(unit.el)
    if (starts or ends) and not new:
        new.append(_paragraph("", look.ppr, None))
    if starts:
        p = _first_p(new[0])
        if p is not None:
            ppr = p.find(_w("pPr"))
            at = 1 if ppr is not None else 0
            for b in reversed(starts):
                p.insert(at, b)
    if ends:
        p = _last_p(new[-1])
        if p is not None:
            for b in ends:
                p.append(b)
    return new


def replace_block(doc: Any, units: "dict[str, Unit]", block: str, markdown: str) -> str:
    """Swap *block* (an id from the ORIGINAL file) for *markdown* in place.
    Returns the plain line for the result."""
    block = str(block or "").strip()
    unit = units.get(block)
    if unit is None or unit.kind == "section":
        raise ScopeError(f"there is no block {block or '(none)'} in this document")
    if unit.el.getparent() is None:
        raise ScopeError(f"block {block} was already replaced in this call")
    why = unit_lock(unit)
    if why:
        raise ScopeError(f"block {block} can't be changed by block: {why}")
    if len(markdown) > MAX_MARKDOWN:
        raise ScopeError(f"the new text for {block} is too long ({len(markdown):,} characters)")
    new = build_replacement(doc, unit, markdown)
    anchor = unit.el
    # Word draws two tables with nothing between them as ONE table: an empty
    # paragraph keeps them apart (inside the selected part's place).
    spaced: list[Any] = []
    for el in new:
        if el.tag == _w("tbl") and spaced and spaced[-1].tag == _w("tbl"):
            spaced.append(_el("w:p"))
        spaced.append(el)
    prev, nxt = anchor.getprevious(), anchor.getnext()
    if spaced and spaced[0].tag == _w("tbl") and prev is not None and prev.tag == _w("tbl"):
        spaced.insert(0, _el("w:p"))
    if spaced and spaced[-1].tag == _w("tbl") and nxt is not None and nxt.tag == _w("tbl"):
        spaced.append(_el("w:p"))
    new = spaced
    for el in new:
        anchor.addprevious(el)
    anchor.getparent().remove(anchor)
    tables = sum(1 for el in new if el.tag == _w("tbl"))
    paras = sum(1 for el in new if el.tag == _w("p") and len(el))  # not a spacer
    what = "a table" if unit.kind == "table" else "a paragraph"
    made = ", ".join(x for x in (
        f"{tables} table{'s' if tables != 1 else ''}" if tables else "",
        f"{paras} paragraph{'s' if paras != 1 else ''}" if paras else "",
    ) if x) or "nothing (removed)"
    return f"replaced {what} ({block}) with {made}"


# ---------------------------------------------------------- scope check ---


def _xml(el: Any) -> bytes:
    from lxml import etree

    return etree.tostring(el)


def align(before: "list[tuple[bool, Any]]", after: "list[Any]", same: Callable[[Any, Any], bool]) -> "list[list[Any]] | None":
    """Prove *after* differs from *before* only where *before* is in scope.

    *before* is ``[(in_scope, unit)]``; *after* the new units. The out-of-scope
    units are split into runs (between selected ones); each run must appear in
    *after*, in order, whole, the first run at the very start when nothing
    selected comes before it, the last at the very end when nothing selected
    comes after it. Returns, for each run of selected units in *before*, the
    units of *after* that stand in its place; None when no such reading
    exists (something outside the scope changed, moved or was added)."""
    # Segments: ("out", [units]) / ("in", count)
    segs: list[tuple[str, Any]] = []
    for in_scope, u in before:
        kind = "in" if in_scope else "out"
        if segs and segs[-1][0] == kind:
            segs[-1][1].append(u)
        else:
            segs.append((kind, [u]))
    gaps: list[list[Any]] = []
    j = 0
    n = len(after)
    for k, (kind, units) in enumerate(segs):
        if kind == "in":
            continue
        run = units
        first = k == 0
        last = k == len(segs) - 1

        def matches_at(pos: int) -> bool:
            return pos + len(run) <= n and all(same(run[x], after[pos + x]) for x in range(len(run)))

        if first and last:
            pos = 0 if (n == len(run) and matches_at(0)) else -1
        elif first:
            pos = 0 if matches_at(0) else -1
        elif last:
            pos = n - len(run) if (n - len(run) >= j and matches_at(n - len(run))) else -1
        else:
            pos = next((p for p in range(j, n - len(run) + 1) if matches_at(p)), -1)
        if pos < 0:
            return None
        if k > 0:  # the selected run before this one stands in after[j:pos]
            gaps.append(after[j:pos])
        elif pos != 0:
            return None
        j = pos + len(run)
    if segs and segs[-1][0] == "in":
        gaps.append(after[j:])
    elif j != n:
        return None
    return gaps


def _describe(unit: Unit, xml: bytes) -> str:
    """The block as it WAS (its text read from its bytes before the change)."""
    from lxml import etree

    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        el = etree.fromstring(xml, parser=parser)
        text = "".join(t.text or "" for t in el.iter(_w("t"))).strip()
    except Exception:  # noqa: BLE001 — a name is a nicety
        text = ""
    if len(text) > 40:
        text = text[:39] + "…"
    what = {"paragraph": "the paragraph", "table": "the table", "section": "the page settings"}.get(unit.kind, "a part")
    return f"{unit.id} ({what}{' “' + text + '”' if text else ''})"


def _touched_outside(before: "list[tuple[bool, Unit]]", after_xml: "list[bytes]", before_xml: "dict[str, bytes]") -> str:
    """Name the first out-of-scope block that is not its earlier self."""
    after_set = set(after_xml)
    for in_scope, u in before:
        if not in_scope and before_xml[u.id] not in after_set:
            return _describe(u, before_xml[u.id])
    return "the order of the blocks or a new block outside the selection"


# ------------------------------------------------------------ docx write ---


def _body_child_spans(xml: bytes) -> "list[tuple[int, int, bytes]]":
    """Byte spans of each element directly inside ``<w:body>``, in order, with
    its local name, read from the ORIGINAL bytes (comments, CDATA and
    processing instructions skipped). Raises ValueError on anything odd."""
    spans: list[tuple[int, int, bytes]] = []
    n = len(xml)
    i = 0
    depth = 0
    in_body = False
    body_done = False
    start = -1
    name_rx = re.compile(rb"</?\s*([^\s/>]+)")
    while True:
        lt = xml.find(b"<", i)
        if lt < 0:
            break
        if xml.startswith(b"<!--", lt):
            end = xml.find(b"-->", lt + 4)
            if end < 0:
                raise ValueError("unclosed comment")
            i = end + 3
            continue
        if xml.startswith(b"<![CDATA[", lt):
            end = xml.find(b"]]>", lt)
            if end < 0:
                raise ValueError("unclosed CDATA")
            i = end + 3
            continue
        if xml.startswith(b"<?", lt):
            end = xml.find(b"?>", lt)
            if end < 0:
                raise ValueError("unclosed instruction")
            i = end + 2
            continue
        if xml.startswith(b"<!", lt):
            end = xml.find(b">", lt)
            if end < 0:
                raise ValueError("unclosed declaration")
            i = end + 1
            continue
        j = lt + 1
        quote = 0
        while j < n:
            c = xml[j]
            if quote:
                if c == quote:
                    quote = 0
            elif c in (34, 39):
                quote = c
            elif c == 62:
                break
            j += 1
        if j >= n:
            raise ValueError("unclosed tag")
        tag = xml[lt:j + 1]
        m = name_rx.match(tag)
        if not m:
            raise ValueError("unreadable tag")
        local = m.group(1).split(b":")[-1]
        closing = tag.startswith(b"</")
        selfclose = tag.endswith(b"/>")
        if closing:
            depth -= 1
            if in_body and depth == 2:
                spans.append((start, j + 1, local))
            elif in_body and depth == 1:
                in_body = False
                body_done = True
        else:
            if depth == 1 and local == b"body" and not body_done and not in_body:
                in_body = not selfclose
            elif in_body and depth == 2:
                start = lt
                if selfclose:
                    spans.append((lt, j + 1, local))
            if not selfclose:
                depth += 1
        i = j + 1
    if depth != 0 or not body_done:
        raise ValueError("the document part is not well formed")
    return spans


def _strip_root_ns(fragment: bytes, root_nsmap: "dict[Any, str]") -> bytes:
    """Drop the namespace declarations on *fragment*'s first tag that the
    document's root already declares the same way (lxml repeats them all)."""
    end = fragment.find(b">")
    head, rest = fragment[: end + 1], fragment[end + 1:]
    for prefix, uri in root_nsmap.items():
        if prefix is None:
            continue
        decl = f' xmlns:{prefix}="{uri}"'.encode()
        head = head.replace(decl, b"", 1)
    return head + rest


def write_scoped_docx(
    src: Path,
    dst: Path,
    doc: Any,
    before: "list[tuple[bool, Unit]]",
    gaps: "list[list[Any]]",
) -> None:
    """Write *dst* as *src* with each run of selected blocks swapped for its
    new elements, from the ORIGINAL bytes: every other byte of the document
    part, and every other part of the file, is copied as it was."""
    import tempfile

    from .readers import _check_ooxml_zip_bounds

    partname = str(doc.part.partname).lstrip("/")
    root_nsmap = dict(doc.element.nsmap)
    with zipfile.ZipFile(src) as zin:
        try:
            _check_ooxml_zip_bounds(zin, src.name)
        except ValueError as exc:
            raise ScopeError(f"{exc}, so it was not changed") from exc
        infos = zin.infolist()
        names = [i.filename for i in infos]
        if partname not in names:
            raise ScopeError("this document's main part could not be found, so it was not changed")
        original = zin.read(partname)
        if original[:2] in (b"\xff\xfe", b"\xfe\xff"):
            raise ScopeError("this document is stored in a way that cannot be changed part by part")
        try:
            spans = _body_child_spans(original)
        except ValueError as exc:
            raise ScopeError(f"this document could not be read part by part ({exc}), so it was not changed") from exc
        if len(spans) != len(before) or any(
            sp[2].decode("ascii", "replace") != u.el.tag.rsplit("}", 1)[-1] for sp, (_s, u) in zip(spans, before)
        ):
            raise ScopeError("this document's parts could not be matched to its blocks, so it was not changed")
        out = bytearray()
        pos = 0
        g = 0
        k = 0
        while k < len(before):
            if not before[k][0]:
                k += 1
                continue
            first = k
            while k < len(before) and before[k][0]:
                k += 1
            last = k - 1
            a, b = spans[first][0], spans[last][1]
            out += original[pos:a]
            out += b"".join(_strip_root_ns(_xml(el), root_nsmap) for el in gaps[g])
            pos = b
            g += 1
        out += original[pos:]
        new_part = bytes(out)
        # The bytes written must read back as the document the check passed.
        from lxml import etree

        etree.fromstring(
            new_part, parser=etree.XMLParser(resolve_entities=False, no_network=True)
        )
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{dst.name}.", suffix=".tmp", dir=str(dst.parent))
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp, "w") as zout:
                for info in infos:
                    data = new_part if info.filename == partname else zin.read(info.filename)
                    zout.writestr(info, data, compress_type=info.compress_type)
        except BaseException:
            _unlink(tmp)
            raise
    # Swapped in only once the original is closed (Windows will not replace
    # a file that is open), and never half written: the copy is whole first.
    try:
        os.replace(tmp, dst)
    finally:
        _unlink(tmp)


def _unlink(p: Path) -> None:
    try:
        if p.exists():
            p.unlink()
    except OSError:
        pass


def other_parts(doc: Any) -> "dict[str, bytes]":
    """Every part of the file but the main document, as python-docx would
    write it: the scope check compares these before and after."""
    out: dict[str, bytes] = {}
    main = doc.part
    for part in main.package.iter_parts():
        if part is main:
            continue
        try:
            out[str(part.partname)] = bytes(part.blob)
        except Exception:  # noqa: BLE001 — a part we cannot serialize is compared by identity
            out[str(part.partname)] = b"?"
    return out


def root_skeleton(doc: Any) -> bytes:
    """The document part outside its body's blocks (root attributes, a page
    background...), for the scope check."""
    root = doc.element
    head = repr(sorted(root.attrib.items())).encode()
    rest = b"".join(_xml(c) for c in root.iterchildren() if c.tag != _w("body"))
    body_attr = repr(sorted(root.body.attrib.items())).encode()
    return b"|".join([head, rest, body_attr])


def scoped_docx_edit(
    src: Path,
    dst: Path,
    doc: Any,
    units: "list[Unit]",
    scope: "list[str]",
    before_xml: "dict[str, bytes]",
    parts_before: "dict[str, bytes]",
    skeleton_before: bytes,
) -> None:
    """After the operations ran on *doc* in memory: prove only the *scope*
    blocks changed, then write. Raises :class:`ScopeError` (nothing written)."""
    ids = {u.id for u in units}
    missing = [s for s in scope if s not in ids]
    if missing:
        raise ScopeError(
            f"this document has no block {', '.join(missing)}: it may have changed since it was "
            "selected. Nothing was changed; open it again and select the part"
        )
    for u in units:
        if u.id in scope:
            why = unit_lock(u)
            if why:
                raise ScopeError(f"block {u.id} can't be changed by block: {why} Nothing was changed")
    before = [(u.id in scope, u) for u in units]
    after_units = docx_units(doc)
    after_xml = [_xml(u.el) for u in after_units]
    gaps = align(
        [(s, u) for s, u in before],
        list(range(len(after_units))),
        lambda u, idx: before_xml[u.id] == after_xml[idx],
    )
    if gaps is None:
        raise ScopeError(
            "this change would also have changed "
            + _touched_outside(before, after_xml, before_xml)
            + ", which is outside the selected part, so nothing was written. Change only "
            + ", ".join(scope)
        )
    if other_parts(doc) != parts_before:
        raise ScopeError(
            "this change would also have changed a header, footer or another part of the file outside "
            "the selected part, so nothing was written. Change only " + ", ".join(scope)
        )
    if root_skeleton(doc) != skeleton_before:
        raise ScopeError(
            "this change would also have changed the document's settings outside the selected part, "
            "so nothing was written"
        )
    write_scoped_docx(src, dst, doc, before, [[after_units[i].el for i in g] for g in gaps])


# ------------------------------------------------------------- markdown ---


def _md_scope_lines(text: str, scope: "list[str]") -> "set[int]":
    blocks = {b.id: b for b in md_split(text)}
    missing = [s for s in scope if s not in blocks]
    if missing:
        raise ScopeError(
            f"this file has no block {', '.join(missing)}: it may have changed since it was selected. "
            "Nothing was changed; open it again and select the part"
        )
    lines: set[int] = set()
    for s in scope:
        b = blocks[s]
        lines.update(range(b.start, b.end + 1))
    return lines


def edit_markdown(src: Path, dst: Path, operations: "list[dict[str, Any]]", scope: "list[str]") -> "list[str]":
    """Apply ``replace_block`` / ``replace`` to a markdown file, changing only
    the *scope* blocks' lines (every other byte kept). Raises
    :class:`ScopeError`, with nothing written."""
    text = read_md_text(src)
    bom = "﻿" if text.startswith("﻿") else ""
    body = text[len(bom):]
    nl = "\r\n" if "\r\n" in body else "\n"
    ends_nl = body.endswith("\n")
    lines = split_lines(body)
    if ends_nl:
        lines = lines[:-1]
    in_scope = _md_scope_lines(body, scope) if scope else set(range(1, len(lines) + 1))
    blocks = {b.id: b for b in md_split(body)}
    # Each line is a unit; replace_block swaps a block's lines by its ORIGINAL
    # numbers, so the plan is made against the original first.
    new_lines: list[Any] = [[ln] for ln in lines]  # per original line: what stands there
    out_lines: list[str] = []
    for n, op in enumerate(operations, 1):
        kind = str(op.get("op") or "").strip().lower()
        if kind == "replace_block":
            bid = str(op.get("block") or "").strip()
            b = blocks.get(bid)
            if b is None:
                raise ScopeError(f"operation {n}: there is no block {bid or '(none)'} in this file")
            md = "" if op.get("markdown") is None else str(op.get("markdown"))
            if len(md) > MAX_MARKDOWN:
                raise ScopeError(f"operation {n}: the new text for {bid} is too long")
            repl = split_lines(md.replace("\r\n", "\n").rstrip("\n")) if md.strip() else []
            new_lines[b.start - 1] = repl
            for k in range(b.start, b.end):
                new_lines[k] = []
            out_lines.append(f"replaced {bid} with {len(repl)} line{'s' if len(repl) != 1 else ''}")
        elif kind == "replace":
            find = str(op.get("find") or "")
            if not find:
                raise ScopeError(f"operation {n}: replace needs the `find` text")
            repl = "" if op.get("replace") is None else str(op.get("replace"))
            got = 0
            for k, cur in enumerate(new_lines):
                fixed = []
                for ln in cur:
                    got += ln.count(find)
                    fixed.append(ln.replace(find, repl))
                new_lines[k] = fixed
            if not got:
                # H-31 (review 9): the call's own words (never scanned as the file's).
                raise apart(ScopeError, f"operation {n}: \"{find}\" was not found — nothing was changed or saved")
            out_lines.append(f"replaced \"{find}\" with \"{repl}\" ({got}×)")
        else:
            raise ScopeError(
                f"operation {n}: a markdown file takes replace_block or replace, not \"{kind or '(none)'}\""
            )
    # The proof: every line outside the scope is its earlier self.
    for k, cur in enumerate(new_lines):
        if (k + 1) not in in_scope and cur != [lines[k]]:
            raise ScopeError(
                f"this change would also have changed line {k + 1}, which is outside the selected part, "
                "so nothing was written. Change only " + ", ".join(scope)
            )
    # The write: original bytes for every line outside the scope. Each
    # original line keeps its own line end; new lines take the file's.
    raw = text[len(bom):]
    raw_lines = raw.split("\n")
    if ends_nl:
        raw_lines = raw_lines[:-1]
    out: list[str] = []
    for k, cur in enumerate(new_lines):
        if (k + 1) not in in_scope:
            out.append(raw_lines[k] + ("\n" if (k < len(lines) - 1 or ends_nl) else ""))
        else:
            for ln in cur:
                out.append(ln + nl)
    joined = "".join(out)
    if not ends_nl and joined.endswith(nl) and (len(lines) in in_scope):
        joined = joined[: -len(nl)]
    data = (bom + joined).encode("utf-8", "surrogateescape")
    from ..tools.base import atomic_write_bytes

    dst.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(dst, data)
    return out_lines


__all__ = [
    "MAX_SCOPE",
    "ScopeError",
    "W_NS",
    "align",
    "build_replacement",
    "clean_scope",
    "edit_markdown",
    "other_parts",
    "parse_markdown",
    "replace_block",
    "root_skeleton",
    "scoped_docx_edit",
]
