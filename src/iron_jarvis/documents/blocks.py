"""A document as BLOCKS with stable ids, for the canvas beside the chat (idea 34-a).

The canvas shows a report as a page the user can select in, and a change asked
for in chat touches only the selected part. Both halves need one shared idea of
"a part": a block with an id that is the same every time the file is read.

* ``.docx``: every element directly in the document's body is one block, in
  order. A paragraph is ``p:<n>`` (the n-th body paragraph, from 1), a table
  ``t:<n>``, anything else (a form box, a table of contents control) ``x:<n>``.
  Paragraphs inside a table belong to their table. The section settings at the
  end of the body are a block too (``s:1``), never shown and never changed.
* ``.md``: a block is a run of lines (``l:<first>-<last>``, from 1): a heading
  line, a fenced code block, or lines up to the next blank line.

Ids depend only on the file's content, so two reads of the same bytes give the
same ids (``tests/test_leap34a_blocks.py``).

What the canvas cannot show faithfully is a LOCKED block that says why
(tracked changes, a picture, a text box, a field, a comment, merged cells...):
a change by block refuses it, and the canvas will not select it. The block
tree is built from the file's XML into plain JSON; nothing here returns HTML,
so the page renders it as its own elements and no document markup ever runs.

BLOCKING throughout (file reads, XML parsing): callers hop off the loop.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The suffixes the canvas opens (34-a). Sheets wait for 34-c.
CANVAS_SUFFIXES = (".docx", ".md", ".markdown")
#: At most this many blocks are returned for the canvas; the answer says when
#: there were more ("truncated"), never a list that looks complete.
MAX_BLOCKS = 3000
#: The text the canvas receives, in all (a long report still opens quickly).
MAX_TEXT_CHARS = 400_000
#: Rows and columns of one table shown on the canvas.
MAX_TABLE_ROWS = 400
MAX_TABLE_COLS = 40

BLOCK_ID_RX = re.compile(r"^(?:[ptx]:[1-9]\d{0,5}|l:[1-9]\d{0,6}-[1-9]\d{0,6})$")

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _w(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


# --------------------------------------------------------------- locking ---

#: Paragraph children the canvas models. Anything else locks the block.
_PARA_CHILDREN = {
    _w("pPr"), _w("r"), _w("bookmarkStart"), _w("bookmarkEnd"), _w("proofErr"),
    _w("permStart"), _w("permEnd"),
}
#: Run children the canvas models.
_RUN_CHILDREN = {
    _w("rPr"), _w("t"), _w("tab"), _w("br"), _w("cr"), _w("lastRenderedPageBreak"),
    _w("noBreakHyphen"), _w("softHyphen"),
}

#: Why a block is locked, by the first element that locks it (plain words, as
#: the canvas and the tool say them).
_LOCK_WORDS = {
    "ins": "It holds tracked changes.",
    "del": "It holds tracked changes.",
    "moveFrom": "It holds tracked changes.",
    "moveTo": "It holds tracked changes.",
    "rPrChange": "It holds tracked changes.",
    "pPrChange": "It holds tracked changes.",
    "txbxContent": "It holds a text box.",
    "drawing": "It holds a picture.",
    "pict": "It holds a picture.",
    "object": "It holds a picture.",
    "AlternateContent": "It holds a shape or a text box.",
    "fldSimple": "It holds a field (a page number, a date or a link).",
    "fldChar": "It holds a field (a page number, a date or a link).",
    "instrText": "It holds a field (a page number, a date or a link).",
    "hyperlink": "It holds a link.",
    "footnoteReference": "It holds a footnote.",
    "endnoteReference": "It holds a footnote.",
    "commentRangeStart": "It holds a comment.",
    "commentRangeEnd": "It holds a comment.",
    "commentReference": "It holds a comment.",
    "sdt": "It holds a form box.",
    "sectPr": "It ends a section of the document.",
    "oMath": "It holds an equation.",
    "oMathPara": "It holds an equation.",
}
_OTHER_WORDS = "It holds something the canvas cannot show."


def _local(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _paragraph_lock(p: Any) -> str:
    """Why paragraph *p* cannot be shown and changed as a block, or ""."""
    for el in p.iter():
        name = _local(el.tag)
        if name in _LOCK_WORDS and el is not p:
            # A section break inside pPr is a lock; a bookmark never is.
            return _LOCK_WORDS[name]
    for child in p:
        if not isinstance(child.tag, str):
            continue
        if child.tag not in _PARA_CHILDREN:
            return _OTHER_WORDS
        if child.tag == _w("r"):
            for rc in child:
                if isinstance(rc.tag, str) and rc.tag not in _RUN_CHILDREN:
                    return _LOCK_WORDS.get(_local(rc.tag), _OTHER_WORDS)
    return ""


def _table_lock(tbl: Any) -> str:
    """Why table *tbl* cannot be shown and changed as a block, or ""."""
    for el in tbl.iter():
        if el is tbl:
            continue
        name = _local(el.tag)
        if name == "tbl":
            return "It holds a table inside a table."
        if name in ("vMerge", "hMerge") or (name == "gridSpan" and el.get(_w("val"), "1") != "1"):
            return "It has merged cells."
        if name == "tblPrChange" or name == "trPrChange" or name == "tcPrChange":
            return "It holds tracked changes."
    for p in tbl.iter(_w("p")):
        why = _paragraph_lock(p)
        if why:
            return why
    return ""


# ------------------------------------------------------------ docx units ---


@dataclass
class Unit:
    """One element of the document's body, with its id."""

    id: str
    el: Any
    kind: str  # paragraph | table | other | section


def docx_units(doc: Any) -> "list[Unit]":
    """Every element directly in *doc*'s body, in order, with its block id
    (the section settings included, as ``s:1``)."""
    units: list[Unit] = []
    n_p = n_t = n_x = 0
    for el in doc.element.body.iterchildren():
        if not isinstance(el.tag, str):
            continue  # a comment or processing instruction: not an element
        if el.tag == _w("p"):
            n_p += 1
            units.append(Unit(f"p:{n_p}", el, "paragraph"))
        elif el.tag == _w("tbl"):
            n_t += 1
            units.append(Unit(f"t:{n_t}", el, "table"))
        elif el.tag == _w("sectPr"):
            units.append(Unit("s:1", el, "section"))
        else:
            n_x += 1
            units.append(Unit(f"x:{n_x}", el, "other"))
    return units


def unit_lock(unit: Unit) -> str:
    if unit.kind == "paragraph":
        return _paragraph_lock(unit.el)
    if unit.kind == "table":
        return _table_lock(unit.el)
    if unit.kind == "section":
        return "It holds the page settings."
    return _LOCK_WORDS.get(_local(unit.el.tag), _OTHER_WORDS)


def _run_text(r: Any) -> str:
    out: list[str] = []
    for c in r:
        name = _local(c.tag)
        if name == "t":
            out.append(c.text or "")
        elif name == "tab":
            out.append("\t")
        elif name in ("br", "cr"):
            out.append("\n")
        elif name == "noBreakHyphen":
            out.append("-")
    return "".join(out)


def _on(rpr: Any, tag: str) -> bool:
    if rpr is None:
        return False
    el = rpr.find(_w(tag))
    if el is None:
        return False
    val = (el.get(_w("val")) or "").lower()
    return val not in ("0", "false", "none", "off")


def paragraph_runs(p: Any) -> "list[dict[str, Any]]":
    """The paragraph's text as runs ``{t, b?, i?, u?}``, neighbours with the
    same look joined. Text inside anything but plain runs is not read (such a
    paragraph is locked anyway)."""
    runs: list[dict[str, Any]] = []
    for r in p.iter(_w("r")):
        text = _run_text(r)
        if not text:
            continue
        rpr = r.find(_w("rPr"))
        look = {k: True for k, tag in (("b", "b"), ("i", "i"), ("u", "u")) if _on(rpr, tag)}
        if runs and {k: v for k, v in runs[-1].items() if k != "t"} == look:
            runs[-1]["t"] += text
        else:
            runs.append({"t": text, **look})
    return runs


def _style_name(doc: Any, el: Any, prop: str, ref: str) -> str:
    """The style NAME of a paragraph or table (``Heading 1``), from its id."""
    pr = el.find(_w(prop))
    sid = ""
    if pr is not None:
        s = pr.find(_w(ref))
        if s is not None:
            sid = s.get(_w("val")) or ""
    if not sid:
        return ""
    try:
        for st in doc.styles:
            if getattr(st, "style_id", "") == sid:
                return str(st.name or sid)
    except Exception:  # noqa: BLE001 — a name is a nicety
        pass
    return sid


def _heading_level(style: str) -> int:
    s = (style or "").strip().lower()
    if s == "title":
        return 1
    m = re.match(r"heading\s*(\d)$", s)
    return int(m.group(1)) if m else 0


def _cell_text(tc: Any) -> str:
    return "\n".join("".join(r["t"] for r in paragraph_runs(p)) for p in tc.iter(_w("p")))


def _table_rows(tbl: Any, whole: bool = False) -> "tuple[list[list[str]], bool]":
    """A table's cell texts, row by row: the first :data:`MAX_TABLE_ROWS` rows
    and :data:`MAX_TABLE_COLS` columns for the canvas, every one when *whole*
    (Compare, 34-b review)."""
    rows: list[list[str]] = []
    cut = False
    for tr in tbl.iterchildren(_w("tr")):
        if not whole and len(rows) >= MAX_TABLE_ROWS:
            cut = True
            break
        cells = [_cell_text(tc) for tc in tr.iterchildren(_w("tc"))]
        if not whole and len(cells) > MAX_TABLE_COLS:
            cut = True
            cells = cells[:MAX_TABLE_COLS]
        rows.append(cells)
    return rows, cut


def docx_block(doc: Any, unit: Unit, whole: bool = False) -> "dict[str, Any]":
    """One block as the canvas draws it (JSON only). *whole*: every row and
    column of a table, for Compare (:func:`compare_lines`)."""
    out: dict[str, Any] = {"id": unit.id, "type": unit.kind}
    why = unit_lock(unit)
    if why:
        out["locked"] = why
    if unit.kind == "paragraph":
        style = _style_name(doc, unit.el, "pPr", "pStyle")
        runs = paragraph_runs(unit.el)
        out["style"] = style
        out["runs"] = runs
        out["text"] = "".join(r["t"] for r in runs)
        level = _heading_level(style)
        if level:
            out["level"] = level
        ppr = unit.el.find(_w("pPr"))
        if ppr is not None and ppr.find(_w("numPr")) is not None:
            out["list"] = True
        elif style.lower().startswith("list"):
            out["list"] = True
    elif unit.kind == "table":
        rows, cut = _table_rows(unit.el, whole)
        out["style"] = _style_name(doc, unit.el, "tblPr", "tblStyle")
        out["rows"] = rows
        if cut:
            out["cut"] = True
        out["text"] = "\n".join("\t".join(r) for r in rows)
    else:
        out["text"] = "".join(t.text or "" for t in unit.el.iter(_w("t")))
    return out


def load_docx(path: Path) -> Any:
    import docx

    from .readers import _guard_office_encrypted

    _guard_office_encrypted(path)
    return docx.Document(str(path))


def docx_blocks(path: Path, whole: bool = False) -> "list[dict[str, Any]]":
    doc = load_docx(path)
    return [docx_block(doc, u, whole) for u in docx_units(doc) if u.kind != "section"]


# -------------------------------------------------------------- markdown ---

_FENCE_RX = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_HEADING_RX = re.compile(r"^\s{0,3}#{1,6}(\s|$)")


@dataclass
class MdBlock:
    start: int  # first line, from 1
    end: int  # last line, from 1
    kind: str

    @property
    def id(self) -> str:
        return f"l:{self.start}-{self.end}"


def split_lines(text: str) -> "list[str]":
    """The file's lines WITHOUT their line ends (a trailing "\\r" is kept off
    too). Split on "\\n" only, as editors number lines."""
    return [ln[:-1] if ln.endswith("\r") else ln for ln in text.split("\n")]


def strip_bom(text: str) -> str:
    """*text* without a leading byte order mark (Notepad writes one). It adds
    no line, so the line numbers are the same with or without it; dropping it
    lets the first line read as the heading it is. The canvas and the edit
    both number blocks through :func:`md_split`, so they agree."""
    return text[1:] if text.startswith("\ufeff") else text


def md_split(text: str) -> "list[MdBlock]":
    """The markdown blocks of *text*: a heading line, a fenced block, or lines
    up to the next blank line."""
    text = strip_bom(text)
    lines = split_lines(text)
    if lines and lines[-1] == "" and text.endswith("\n"):
        lines = lines[:-1]  # the empty piece after the last line end
    blocks: list[MdBlock] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        fence = _FENCE_RX.match(line)
        if fence:
            mark = fence.group(1)[0] * 3
            j = i + 1
            while j < n and not lines[j].lstrip().startswith(mark):
                j += 1
            end = min(j, n - 1)
            blocks.append(MdBlock(i + 1, end + 1, "code"))
            i = end + 1
            continue
        if _HEADING_RX.match(line):
            blocks.append(MdBlock(i + 1, i + 1, "heading"))
            i += 1
            continue
        j = i
        while j + 1 < n and lines[j + 1].strip() and not _HEADING_RX.match(lines[j + 1]) \
                and not _FENCE_RX.match(lines[j + 1]):
            j += 1
        first = line.lstrip()
        if first.startswith("|"):
            kind = "table"
        elif re.match(r"^([-*+]|\d{1,3}[.)])\s", first):
            kind = "list"
        elif first.startswith(">"):
            kind = "quote"
        else:
            kind = "paragraph"
        blocks.append(MdBlock(i + 1, j + 1, kind))
        i = j + 1
    return blocks


def read_md_text(path: Path) -> str:
    """The file as text, every byte kept (``surrogateescape``) so a write
    puts back exactly what it did not change."""
    return path.read_bytes().decode("utf-8", "surrogateescape")


def md_blocks(path: Path) -> "list[dict[str, Any]]":
    text = strip_bom(read_md_text(path))
    lines = split_lines(text)
    out: list[dict[str, Any]] = []
    for b in md_split(text):
        body = "\n".join(lines[b.start - 1:b.end])
        # Shown as text: a byte that is not UTF-8 reads as a replacement mark.
        shown = body.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
        block: dict[str, Any] = {"id": b.id, "type": b.kind, "text": shown}
        if b.kind == "heading":
            block["level"] = len(shown.lstrip().split(" ", 1)[0]) or 1
        out.append(block)
    return out


# ---------------------------------------------------------------- public ---


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_canvas_file(path: "str | Path") -> bool:
    return Path(str(path)).suffix.lower() in CANVAS_SUFFIXES


def blocks_of(path: "str | Path") -> "dict[str, Any]":
    """The block tree of *path* for the canvas: ``{kind, path, name, sha256,
    blocks, truncated}``. Raises ``ValueError`` for a file the canvas does
    not open (the caller says so in words)."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix not in CANVAS_SUFFIXES:
        raise ValueError(f"the canvas opens Word documents and markdown files, not {suffix or p.name}")
    blocks = docx_blocks(p) if suffix == ".docx" else md_blocks(p)
    truncated = False
    if len(blocks) > MAX_BLOCKS:
        blocks = blocks[:MAX_BLOCKS]
        truncated = True
    total = 0
    kept: list[dict[str, Any]] = []
    for b in blocks:
        total += len(b.get("text") or "")
        if total > MAX_TEXT_CHARS and kept:
            truncated = True
            break
        kept.append(b)
    return {
        "kind": "docx" if suffix == ".docx" else "md",
        "path": str(p),
        "name": p.name,
        "sha256": file_sha256(p),
        "blocks": kept,
        "truncated": truncated,
    }


def _md_table(rows: "list[list[str]]") -> str:
    if not rows:
        return ""

    def cell(v: str) -> str:
        return v.replace("|", "\\|").replace("\n", " ")

    width = max(len(r) for r in rows)
    padded = [r + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(cell(v) for v in padded[0]) + " |",
             "| " + " | ".join("---" for _ in range(width)) + " |"]
    lines += ["| " + " | ".join(cell(v) for v in r) + " |" for r in padded[1:]]
    return "\n".join(lines)


def block_markdown(block: "dict[str, Any]") -> str:
    """One canvas block as markdown, the way the model reads (and writes) it."""
    if block.get("type") == "table" and "rows" in block:
        return _md_table(block["rows"])
    level = int(block.get("level") or 0)
    text = str(block.get("text") or "")
    if "runs" in block and level:
        return "#" * level + " " + text
    if "runs" in block and block.get("list"):
        return "- " + text
    return text


def text_lines(tree: "dict[str, Any]") -> "list[str]":
    """34-b: a block tree as lines of plain text, for comparing two versions:
    each line of a paragraph or markdown block, and each row of a table as its
    cells joined by " | ". Both compares read a file through it, whole
    (:func:`compare_lines`)."""
    out: list[str] = []
    for b in tree.get("blocks") or []:
        if b.get("type") == "table" and "rows" in b:
            out.extend(" | ".join(str(c).replace("\n", " ") for c in row) for row in b["rows"])
        else:
            out.extend(str(b.get("text") or "").split("\n"))
    return out


#: 34-b review: Compare reads a document WHOLE (every part, every row and
#: column of a table), past the canvas's :data:`MAX_BLOCKS`,
#: :data:`MAX_TEXT_CHARS` and table caps, up to this many lines...
COMPARE_MAX_LINES = 50_000
#: ...and this much text. Past either, only the first part is compared, and
#: both compares say so: never "No words changed" over lines nobody read.
COMPARE_MAX_CHARS = 5_000_000


M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
C_NS = "http://schemas.openxmlformats.org/drawingml/2006/chart"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"

#: 34-b review (round 3): the words of a Word file outside the body's runs,
#: which the canvas never draws: Word's own text (``w:t``, with a tab or a
#: line break read as a space), an equation's (``m:t``), a shape's or a
#: diagram's (``a:t``) and a chart's values (``c:v``).
_WORD_TEXT_TAGS = (_w("t"), _w("tab"), _w("br"), _w("cr"),
                   f"{{{M_NS}}}t", f"{{{A_NS}}}t", f"{{{C_NS}}}v")
#: The nearest of these above a piece of text makes one line of it.
_LINE_TAGS = {_w("p"), f"{{{M_NS}}}oMath", f"{{{A_NS}}}p", f"{{{C_NS}}}pt"}
#: The words that start a line Compare reads from outside the body, by the
#: kind of part it is in (one word for each thing: an endnote is a footnote,
#: as the canvas's lock words say). Anything else is "Other text".
_PART_LABELS = (
    ("wordprocessingml.header+xml", "Header: "),
    ("wordprocessingml.footer+xml", "Footer: "),
    ("wordprocessingml.footnotes+xml", "Footnote: "),
    ("wordprocessingml.endnotes+xml", "Footnote: "),
    ("wordprocessingml.comments+xml", "Comment: "),
    ("drawingml.chart+xml", "Chart: "),
)
EQUATION_LABEL = "Equation: "
OTHER_TEXT_LABEL = "Other text: "


def _part_label(content_type: str) -> str:
    for tail, label in _PART_LABELS:
        if content_type.endswith(tail):
            return label
    return OTHER_TEXT_LABEL


def _words_lines(root: Any, label: str, tags: "tuple[str, ...]" = _WORD_TEXT_TAGS,
                 equation_label: str = "") -> "list[str]":
    """34-b review (round 3): the words under *root*, one line per paragraph
    (or equation, or chart value), each starting with *label* (an equation's
    with *equation_label* when given). Empty lines are left out; a copy Word
    keeps only for older programs (``mc:Fallback``) is not read twice."""
    if isinstance(root, _Unreadable):
        return [f"{label}(could not be read: {root.mark})"]
    groups: dict[Any, list[str]] = {}
    for el in root.iter(*tags):
        key = None
        skip = False
        anc = el.getparent()
        while anc is not None:
            if anc.tag == MC_FALLBACK:
                skip = True
                break
            if key is None and anc.tag in _LINE_TAGS:
                key = anc
            if anc is root:
                break
            anc = anc.getparent()
        if skip:
            continue
        key = key if key is not None else root
        name = _local(el.tag)
        groups.setdefault(key, []).append(" " if name in ("tab", "br", "cr") else (el.text or ""))
    out: list[str] = []
    for key, parts in groups.items():
        text = " ".join("".join(parts).split())
        if not text:
            continue
        lead = equation_label if equation_label and key.tag == f"{{{M_NS}}}oMath" else label
        out.append(lead + text)
    return out


def _docx_compare_lines(p: Path) -> "list[str]":
    """34-b review (round 3): every word of a Word file, for Compare. The body
    as the canvas reads it (whole), each body part followed by its equations
    (``Equation: …``) and any shape text the canvas does not read; then each
    header and footer, section by section in the order the document names
    them (so Word renumbering its parts moves no line); then the footnotes,
    endnotes, comments, charts and any other part that holds words, each line
    starting with what it is (``Header: …``, ``Footnote: …``). Pictures, the
    document's properties and its settings are not words and are not read."""
    doc = load_docx(p)
    lines: list[str] = []
    extra_tags = (f"{{{M_NS}}}t", f"{{{A_NS}}}t")
    for u in docx_units(doc):
        if u.kind == "section":
            continue
        lines.extend(text_lines({"blocks": [docx_block(doc, u, whole=True)]}))
        lines.extend(_words_lines(u.el, OTHER_TEXT_LABEL, extra_tags, EQUATION_LABEL))
    main = doc.part
    seen: set[str] = set()
    related = main.rels.related_parts
    for sect in doc.element.body.iter(_w("sectPr")):
        for ref in sect:
            if ref.tag not in (_w("headerReference"), _w("footerReference")):
                continue
            part = related.get(ref.get(f"{{{R_NS}}}id") or "")
            if part is None or str(part.partname) in seen:
                continue
            seen.add(str(part.partname))
            lines.extend(_words_lines(_part_root(part), _part_label(part.content_type)))

    def rank(part: Any) -> "tuple[int, list[Any]]":
        label = _part_label(part.content_type)
        order = [lbl for _t, lbl in _PART_LABELS]
        natural = [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", str(part.partname))]
        return (order.index(label) if label in order else len(order), natural)

    others = [
        part for part in main.package.iter_parts()
        if part is not main and str(part.partname) not in seen and _is_xml(part.content_type)
    ]
    for part in sorted(others, key=rank):
        lines.extend(_words_lines(_part_root(part), _part_label(part.content_type)))
    return lines


def _is_xml(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return ct.endswith("+xml") or ct in ("application/xml", "text/xml")


class _Unreadable:
    """A part whose XML could not be read: one line that holds its bytes'
    hash, so a change to it is still a change (never "No words changed")."""

    def __init__(self, blob: bytes) -> None:
        self.mark = hashlib.sha256(blob).hexdigest()[:12]


def _part_root(part: Any) -> Any:
    el = getattr(part, "_element", None)
    if el is not None:
        return el
    from docx.oxml.parser import parse_xml

    try:
        return parse_xml(part.blob)
    except Exception:  # noqa: BLE001 — an unreadable part still compares by its bytes
        return _Unreadable(bytes(part.blob or b""))


def compare_lines(path: "str | Path") -> "tuple[list[str], bool]":
    """34-b review: the text of *path* line by line, read the way
    :func:`text_lines` reads a tree, but WHOLE: every body part, every table
    row and column, and (round 3) a Word file's headers, footers, footnotes,
    comments, equations, charts and any other part holding words, each such
    line starting with what it is (:func:`_docx_compare_lines`):
    ``(lines, cut)``. ``cut`` is True when the file is longer than
    :data:`COMPARE_MAX_LINES` lines or :data:`COMPARE_MAX_CHARS` characters
    and only its first lines are returned. The one reader of both compares:
    the chat's ``document_versions`` (``versions.compare``) and the canvas's
    Compare (``GET /documents/lines``, ``/documents/versions/{id}/lines``)."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix not in CANVAS_SUFFIXES:
        raise ValueError(f"the canvas opens Word documents and markdown files, not {suffix or p.name}")
    lines = _docx_compare_lines(p) if suffix == ".docx" else text_lines({"blocks": md_blocks(p)})
    cut = False
    if len(lines) > COMPARE_MAX_LINES:
        lines = lines[:COMPARE_MAX_LINES]
        cut = True
    total = 0
    for i, line in enumerate(lines):
        total += len(line) + 1
        if total > COMPARE_MAX_CHARS:
            lines = lines[:i]
            cut = True
            break
    return lines, cut


def selected_markdown(path: "str | Path", ids: "list[str]", cap: int = 12_000) -> "tuple[str, list[str], str]":
    """The selected blocks of *path* as markdown, read from the file itself:
    ``(text, ids found, sha256)``. Ids the file does not hold are left out.
    The text is cut to *cap* with a marker."""
    tree = blocks_of(path)
    wanted = [i for i in ids if BLOCK_ID_RX.match(i)]
    by_id = {b["id"]: b for b in tree["blocks"]}
    found = [i for i in wanted if i in by_id]
    parts = [f"[{i}]\n{block_markdown(by_id[i])}" for i in found]
    text = "\n\n".join(parts)
    if len(text) > cap:
        text = text[: cap - 40] + "\n…(cut: the rest of the selection)"
    return text, found, str(tree["sha256"])
