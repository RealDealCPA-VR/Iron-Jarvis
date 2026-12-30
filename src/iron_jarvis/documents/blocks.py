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

#: The suffixes the BLOCK canvas opens (34-a); workbooks and charts: :func:`opens_on_canvas` (34-c).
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


def _symbol_words(el: Any) -> str:
    """34-b review (round 4): a symbol put in with Word's Insert > Symbol
    (``w:sym``: a font and a character code, which no text holds) as Compare
    reads it: the font and the code the way Word's own Symbol box names them,
    ``[symbol: Wingdings 254]``, so a box changed to a ticked box is a change."""
    font = str(el.get(_w("font")) or "").strip()
    code = str(el.get(_w("char")) or "").strip()
    try:
        n = int(code, 16)
        if 0xF000 <= n <= 0xF0FF:  # a symbol font's own range: Word shows the low byte
            n -= 0xF000
        shown = str(n)
    except ValueError:
        shown = code or "?"
    return f"[symbol: {font} {shown}]" if font else f"[symbol: {shown}]"


def _run_text(r: Any, symbols: bool = False) -> str:
    """A run's text as the canvas shows it; with *symbols* (Compare) a
    ``w:sym`` reads as :func:`_symbol_words` too."""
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
        elif symbols and name == "sym":
            out.append(_symbol_words(c))
    return "".join(out)


def _on(rpr: Any, tag: str) -> bool:
    if rpr is None:
        return False
    el = rpr.find(_w(tag))
    if el is None:
        return False
    val = (el.get(_w("val")) or "").lower()
    return val not in ("0", "false", "none", "off")


def paragraph_runs(p: Any, symbols: bool = False) -> "list[dict[str, Any]]":
    """The paragraph's text as runs ``{t, b?, i?, u?}``, neighbours with the
    same look joined. Text inside anything but plain runs is not read (such a
    paragraph is locked anyway). *symbols*: Compare's read (:func:`_run_text`)."""
    runs: list[dict[str, Any]] = []
    for r in p.iter(_w("r")):
        text = _run_text(r, symbols)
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


def _cell_text(tc: Any, symbols: bool = False) -> str:
    return "\n".join("".join(r["t"] for r in paragraph_runs(p, symbols)) for p in tc.iter(_w("p")))


def _table_rows(tbl: Any, whole: bool = False) -> "tuple[list[list[str]], bool]":
    """A table's cell texts, row by row: the first :data:`MAX_TABLE_ROWS` rows
    and :data:`MAX_TABLE_COLS` columns for the canvas, every one (and every
    symbol, :func:`_symbol_words`) when *whole* (Compare, 34-b review)."""
    rows: list[list[str]] = []
    cut = False
    for tr in tbl.iterchildren(_w("tr")):
        if not whole and len(rows) >= MAX_TABLE_ROWS:
            cut = True
            break
        cells = [_cell_text(tc, whole) for tc in tr.iterchildren(_w("tc"))]
        if not whole and len(cells) > MAX_TABLE_COLS:
            cut = True
            cells = cells[:MAX_TABLE_COLS]
        rows.append(cells)
    return rows, cut


def docx_block(doc: Any, unit: Unit, whole: bool = False) -> "dict[str, Any]":
    """One block as the canvas draws it (JSON only). *whole*: Compare's read
    (:func:`compare_lines`): every row and column of a table, every symbol,
    and each paragraph of any other part on a line of its own."""
    out: dict[str, Any] = {"id": unit.id, "type": unit.kind}
    why = unit_lock(unit)
    if why:
        out["locked"] = why
    if unit.kind == "paragraph":
        style = _style_name(doc, unit.el, "pPr", "pStyle")
        runs = paragraph_runs(unit.el, whole)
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
        paras = list(unit.el.iter(_w("p"))) if whole else []
        if paras:
            out["text"] = "\n".join("".join(r["t"] for r in paragraph_runs(p, True)) for p in paras)
        else:
            out["text"] = "".join(t.text or "" for t in unit.el.iter(_w("t")))
    return out


def load_docx(path: Path) -> Any:
    import docx

    from .readers import _check_ooxml_unpacked_size, _guard_office_encrypted

    _guard_office_encrypted(path)
    _check_ooxml_unpacked_size(path, "DOCX")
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


def readable(text: str) -> str:
    """34-b review (round 4): text read with ``surrogateescape`` as Compare
    shows it: each byte that was not UTF-8 reads as the Windows character it
    most likely is (cp1252; Latin-1 for the five bytes cp1252 leaves out), so
    two different bytes never read the same (the canvas shows a replacement
    mark for every one of them, which would make "100 €" and "100 £" equal)."""
    if not any("\udc80" <= ch <= "\udcff" for ch in text):
        return text
    out: list[str] = []
    for ch in text:
        if "\udc80" <= ch <= "\udcff":
            b = ord(ch) - 0xDC00
            try:
                out.append(bytes([b]).decode("cp1252"))
            except UnicodeDecodeError:
                out.append(chr(b))
        else:
            out.append(ch)
    return "".join(out)


#: A half of a character (a UTF-16 surrogate), which UTF-8 cannot hold.
_HALF_RX = re.compile("[\ud800-\udfff]")


def join_halves(text: str) -> str:
    """34-b review (round 5): *text* with each pair of halves of a character
    (UTF-16 surrogates, high then low) joined into the one character; a half
    alone is kept as it is (see :func:`utf8_safe`)."""
    if not _HALF_RX.search(text):
        return text
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def utf8_safe(line: str) -> str:
    """34-b review (round 5): *line* as text UTF-8 can hold: each pair of
    halves of a character joined into the one character, and a half alone
    read as the replacement mark (U+FFFD). RTF's ``\\uN`` codes and the
    charset a web archive part names can give halves; a line holding one
    cannot be sent, so Compare's routes failed. Every line
    :func:`compare_read` returns goes through it, so a reader added later is
    covered too."""
    if not _HALF_RX.search(line):
        return line
    return line.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def md_blocks(path: Path, compare: bool = False) -> "list[dict[str, Any]]":
    return _md_blocks_of(strip_bom(read_md_text(path)), compare)


def _md_blocks_of(text: str, compare: bool = False) -> "list[dict[str, Any]]":
    lines = split_lines(text)
    out: list[dict[str, Any]] = []
    for b in md_split(text):
        body = "\n".join(lines[b.start - 1:b.end])
        # Shown as text: a byte that is not UTF-8 reads as a replacement mark
        # on the canvas, and as the character it most likely is in Compare.
        shown = readable(body) if compare else body.encode("utf-8", "surrogateescape").decode("utf-8", "replace")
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


def opens_on_canvas(path: "str | Path") -> bool:
    """34-c: a file the canvas opens and keeps versions of: a Word document or
    a markdown file (blocks), a workbook (cells) or a chart (``.chart.json``).
    :func:`is_canvas_file` stays the block canvas's own test."""
    from .chart_file import is_chart_file
    from .sheet_canvas import is_sheet_file

    return is_canvas_file(path) or is_sheet_file(path) or is_chart_file(path)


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
#: diagram's (``a:t``) and a chart's values (``c:v``); round 4: and a symbol
#: (``w:sym``, :func:`_symbol_words`).
_WORD_TEXT_TAGS = (_w("t"), _w("tab"), _w("br"), _w("cr"), _w("sym"),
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
#: 34-b review (round 4): the line a part that cannot be read gives (plain
#: words; a change to it shows in the unread mark, :func:`_docx_unread`).
UNREADABLE_WORDS = "(a part Compare could not read)"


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
        return [label + UNREADABLE_WORDS]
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
        if name == "sym":
            piece = _symbol_words(el)
        elif name in ("tab", "br", "cr"):
            piece = " "
        else:
            piece = el.text or ""
        groups.setdefault(key, []).append(piece)
    out: list[str] = []
    for key, parts in groups.items():
        text = " ".join("".join(parts).split())
        if not text:
            continue
        lead = equation_label if equation_label and key.tag == f"{{{M_NS}}}oMath" else label
        out.append(lead + text)
    return out


# --------------------------------------------- text kept as its own file ---

#: 34-b review (round 4): text a Word file keeps as a file of its own and
#: shows as part of the document (Word's "alternative format" chunks, from a
#: program that wrote HTML, RTF or plain text into it), read by content type.
_HTML_TYPES = ("text/html", "application/xhtml+xml")
_MIME_TYPES = ("message/rfc822", "multipart/related")
_RTF_TYPES = ("application/rtf", "text/rtf")
_PLAIN_TYPES = ("text/plain",)
_TEXT_TYPES = _HTML_TYPES + _MIME_TYPES + _RTF_TYPES + _PLAIN_TYPES


def decode_text(blob: bytes) -> str:
    """Bytes of a text file as text: by its byte order mark, else UTF-8, any
    byte that is not UTF-8 read as :func:`readable` reads it."""
    if blob.startswith(b"\xef\xbb\xbf"):
        blob = blob[3:]
    elif blob.startswith((b"\xff\xfe", b"\xfe\xff")):
        return blob.decode("utf-16", "replace")
    return readable(blob.decode("utf-8", "surrogateescape"))


_BLOCK_TAGS = frozenset({
    "p", "div", "br", "li", "tr", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6",
    "table", "ul", "ol", "blockquote", "pre", "section", "article", "header", "footer", "hr",
})


def html_text(html: str) -> str:
    """The text of an HTML page, a line per block (scripts and styles left
    out). Never runs anything: the standard library's parser only reads."""
    from html.parser import HTMLParser

    class _Text(HTMLParser):
        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.out: list[str] = []
            self.hidden = 0

        def handle_starttag(self, tag: str, attrs: Any) -> None:
            if tag in ("script", "style", "head", "title"):
                self.hidden += 1
            elif tag in _BLOCK_TAGS:
                self.out.append("\n")

        def handle_endtag(self, tag: str) -> None:
            if tag in ("script", "style", "head", "title"):
                self.hidden = max(0, self.hidden - 1)
            elif tag in _BLOCK_TAGS:
                self.out.append("\n")

        def handle_data(self, data: str) -> None:
            if not self.hidden:
                self.out.append(data)

    parser = _Text()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 — a broken page still gives what was read
        pass
    return "".join(parser.out)


def _mime_text(blob: bytes) -> str:
    """The text and HTML parts of a web archive (``.mht``)."""
    import email
    import email.policy

    try:
        msg = email.message_from_bytes(blob, policy=email.policy.compat32)
        pieces: list[str] = []
        for part in msg.walk():
            kind = part.get_content_type()
            if kind not in ("text/html", "text/plain"):
                continue
            data = part.get_payload(decode=True) or b""
            charset = part.get_content_charset() or ""
            try:
                text = data.decode(charset) if charset else decode_text(data)
            except (LookupError, UnicodeDecodeError):
                text = decode_text(data)
            pieces.append(html_text(text) if kind == "text/html" else text)
        if pieces:
            return "\n".join(pieces)
    except Exception:  # noqa: BLE001
        pass
    return decode_text(blob)


#: RTF groups that hold no words of the document (fonts, colours, styles,
#: properties, pictures, Word's own data).
_RTF_SKIP = frozenset({
    "fonttbl", "colortbl", "stylesheet", "info", "pict", "object", "listtable",
    "listoverridetable", "rsidtbl", "generator", "themedata", "colorschememapping",
    "datastore", "latentstyles", "xmlnstbl", "mmathPr", "filetbl", "revtbl",
})
_RTF_RX = re.compile(
    r"\\([a-zA-Z]{1,32})(-?\d{1,10})? ?|\\'([0-9a-fA-F]{2})|\\(.)|([{}])|[\r\n]+|([^\\{}\r\n]+)", re.S,
)


def rtf_text(blob: bytes) -> str:
    """The words of an RTF file: its text, with fonts, colours, styles and
    Word's own data left out (``\\par`` and ``\\line`` start a new line).
    Round 5: Word writes a character past ``\\uFFFF`` (an emoji) as two
    ``\\uN`` halves; they are joined into the one character
    (:func:`join_halves`)."""
    s = blob.decode("latin-1")
    out: list[str] = []
    stack: list[bool] = []
    hidden = False
    skip_next = 0
    for m in _RTF_RX.finditer(s):
        word, arg, hexcode, char, brace, text = m.groups()
        if brace == "{":
            stack.append(hidden)
            continue
        if brace == "}":
            hidden = stack.pop() if stack else False
            continue
        if word:
            if word in _RTF_SKIP:
                hidden = True
            elif hidden:
                pass
            elif word in ("par", "line", "row", "sect", "page"):
                out.append("\n")
            elif word in ("tab", "cell"):
                out.append(" ")
            elif word == "u" and arg:
                out.append(chr(int(arg) % 0x10000))
                skip_next = 1
            continue
        if hexcode:
            if skip_next:
                skip_next -= 1
            elif not hidden:
                out.append(bytes([int(hexcode, 16)]).decode("cp1252", "replace"))
            continue
        if char:
            if char == "*":
                hidden = True
            elif not hidden and char in "\\{}":
                out.append(char)
            elif not hidden and char == "~":
                out.append(" ")
            continue
        if text and not hidden:
            if skip_next:
                text = text[skip_next:]
                skip_next = 0
            out.append(text)
    return join_halves("".join(out))


def _text_part_lines(part: Any, label: str) -> "list[str]":
    """34-b review (round 4): the lines of a part Word shows as text that is
    not Word's own XML (:data:`_TEXT_TYPES`), each starting with *label*."""
    ct = (part.content_type or "").lower()
    blob = bytes(part.blob or b"")
    if ct in _MIME_TYPES:
        text = _mime_text(blob)
    elif ct in _HTML_TYPES:
        text = html_text(decode_text(blob))
    elif ct in _RTF_TYPES:
        text = rtf_text(blob)
    else:
        text = decode_text(blob)
    lines = (" ".join(line.split()) for line in text.split("\n"))
    return [label + line for line in lines if line]


# ------------------------------------------------- what Compare does not read ---

#: 34-b review (round 4): the parts of a Word file that hold only its look,
#: its settings or its properties (by the end of their content type, or the
#: folder they are in). The unread mark (:func:`_docx_unread`) leaves them
#: out: "No words changed. Only the look or the settings may differ." is said
#: only when nothing else differs.
_LOOK_PART_TYPES = (
    "wordprocessingml.styles+xml", ".stylesWithEffects+xml", "wordprocessingml.settings+xml",
    "wordprocessingml.webSettings+xml", "wordprocessingml.fontTable+xml",
    "wordprocessingml.numbering+xml", ".theme+xml", ".themeOverride+xml",
    "core-properties+xml", "extended-properties+xml", "custom-properties+xml",
    "customXmlProperties+xml", ".people+xml", ".commentsExtended+xml", ".commentsIds+xml",
    ".commentsExtensible+xml", ".chartstyle+xml", ".chartcolorstyle+xml", ".obfuscatedFont",
)
_LOOK_PART_DIRS = ("/docProps/", "/customXml/")
#: Elements that hold only the look of what they sit in (a run's, a
#: paragraph's, a table's, a shape's or a picture's size, place and wrapping),
#: left out with all they hold.
_LOOK_TREES = frozenset({
    "rPr", "pPr", "tblPr", "tblPrEx", "tblGrid", "trPr", "tcPr", "sectPr", "sdtPr", "sdtEndPr",
    "background", "ctrlPr", "endParaRPr", "bodyPr", "lstStyle", "spPr", "txPr", "style",
    "simplePos", "positionH", "positionV", "extent", "effectExtent", "wrapNone", "wrapSquare",
    "wrapTight", "wrapThrough", "wrapTopAndBottom", "cNvGraphicFramePr", "sizeRelH", "sizeRelV",
})
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
#: Marks Word writes on every save that show nothing (spelling marks, where a
#: page broke last time, bookmarks such as Word's own "_GoBack", editing
#: permissions), and the copy kept for older programs.
_QUIET_MARKS = frozenset({
    _w("proofErr"), _w("lastRenderedPageBreak"), _w("bookmarkStart"), _w("bookmarkEnd"),
    _w("permStart"), _w("permEnd"), MC_FALLBACK,
})
#: Containers whose number or settings change with the look alone: a run
#: (Word splits one when a word turns bold), a picture's frame (its place and
#: wrapping). What they hold is still read.
_QUIET_CONTAINERS = frozenset({_w("r"), f"{{{WP_NS}}}inline", f"{{{WP_NS}}}anchor"})
#: What Compare reads as words (the lines), counted, not marked.
_READ_TEXT = frozenset({_w("t"), f"{{{M_NS}}}t", f"{{{A_NS}}}t", f"{{{C_NS}}}v"})
_READ_ONE = frozenset({_w("tab"), _w("br"), _w("cr"), _w("noBreakHyphen"), _w("sym")})
#: Attributes Word renews on every save (revision ids, paragraph and
#: drawing ids, the list of extensions it knows).
_RENEWED_ATTRS = frozenset({"paraId", "textId", "anchorId", "editId", "Ignorable"})
_R_PREFIX = f"{{{R_NS}}}"


def _unread_tokens(root: Any, resolve: Any) -> "list[str]":
    """34-b review (round 4): everything under *root* that Compare does not
    read as words and that is not the look: each element left (a symbol's
    font aside, a picture, a link, a field's code, a footnote's mark, a
    tracked change...), with its attributes (a relationship id read as what
    it points at, by *resolve*) and its text, and where it sits: the
    paragraph and the number of characters before it, so a picture or a
    footnote mark moved is a change while a run split by bold is not."""
    out: list[str] = []
    paras = 0
    chars = 0
    stack: list[Any] = [root]
    while stack:
        el = stack.pop()
        tag = el.tag
        if not isinstance(tag, str):
            continue  # a comment or processing instruction
        if tag in _READ_TEXT:
            chars += len(el.text or "")
            continue
        if tag in _READ_ONE:
            chars += 1
            continue
        if tag in _QUIET_MARKS or _local(tag) in _LOOK_TREES:
            continue
        if tag == _w("p"):
            paras += 1
        elif tag not in _QUIET_CONTAINERS:
            attrs = sorted(
                (k, resolve(v) if k.startswith(_R_PREFIX) else v)
                for k, v in el.attrib.items()
                if not (_local(k).startswith("rsid") or _local(k) in _RENEWED_ATTRS)
            )
            text = el.text if el.text and el.text.strip() else ""
            out.append(f"{paras}:{chars}|{tag}|{attrs!r}|{text}")
        stack.extend(reversed([c for c in el]))
    return out


def _docx_unread(doc: Any, root_of: Any) -> str:
    """34-b review (round 4): ONE mark of everything in a Word file that
    Compare does not read and that is not its look, its settings or its
    properties: every part but :data:`_LOOK_PART_TYPES` (Word's own XML
    through :func:`_unread_tokens`; anything else, a picture, an embedded
    file, an HTML chunk, a part that cannot be read, by its bytes), each part
    by what it holds and never by its name (Word renaming ``image1.png`` or
    ``header1.xml`` changes nothing). Two versions with the same lines and
    the same mark differ only in the look, the settings or the properties;
    a different mark means something Compare does not read changed."""
    digests: dict[str, str] = {}

    def bytes_of(part: Any) -> str:
        key = str(part.partname)
        if key not in digests:
            digests[key] = hashlib.sha256(bytes(part.blob or b"")).hexdigest()
        return digests[key]

    marks: list[str] = []
    for part in doc.part.package.iter_parts():
        ct = str(part.content_type or "")
        name = str(part.partname)
        if name.startswith(_LOOK_PART_DIRS) or ct.endswith(_LOOK_PART_TYPES):
            continue
        if not _is_xml(ct):
            marks.append(f"bytes|{ct}|{bytes_of(part)}")
            continue
        root = root_of(part)
        if isinstance(root, _Unreadable):
            marks.append(f"unreadable|{ct}|{root.digest}")
            continue
        rels = part.rels

        def resolve(rid: str, rels: Any = rels) -> str:
            rel = rels.get(rid)
            if rel is None:
                return "missing"
            if rel.is_external:
                return "link:" + str(rel.target_ref)
            target = rel.target_part
            if _is_xml(str(target.content_type or "")):
                return "part:" + str(target.content_type)  # read on its own, by what it holds
            return "bytes:" + bytes_of(target)

        tokens = _unread_tokens(root, resolve)
        body = (ct + "\n" + "\n".join(tokens)).encode("utf-8", "surrogatepass")
        marks.append(f"xml|{ct}|{hashlib.sha256(body).hexdigest()}")
    return hashlib.sha256("\n".join(sorted(marks)).encode("utf-8")).hexdigest()


def _docx_compare(p: Path) -> "tuple[list[str], str]":
    """34-b review (round 3): every word of a Word file, for Compare. The body
    as the canvas reads it (whole, symbols too), each body part followed by
    its equations (``Equation: …``) and any shape text the canvas does not
    read; then each header and footer, section by section in the order the
    document names them (so Word renumbering its parts moves no line); then
    the footnotes, endnotes, comments, charts and any other part that holds
    words, HTML, RTF or plain text included (round 4), each line starting
    with what it is (``Header: …``, ``Footnote: …``). Round 4: with the mark
    of what it does not read (:func:`_docx_unread`): ``(lines, mark)``."""
    doc = load_docx(p)
    roots: dict[str, Any] = {}

    def root_of(part: Any) -> Any:
        key = str(part.partname)
        if key not in roots:
            roots[key] = _part_root(part)
        return roots[key]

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
            lines.extend(_words_lines(root_of(part), _part_label(part.content_type)))

    def rank(part: Any) -> "tuple[int, list[Any]]":
        label = _part_label(part.content_type)
        order = [lbl for _t, lbl in _PART_LABELS]
        natural = [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", str(part.partname))]
        return (order.index(label) if label in order else len(order), natural)

    others = [
        part for part in main.package.iter_parts()
        if part is not main and str(part.partname) not in seen
        and (_is_xml(part.content_type) or _is_text(part.content_type))
    ]
    for part in sorted(others, key=rank):
        if _is_text(part.content_type):
            lines.extend(_text_part_lines(part, OTHER_TEXT_LABEL))
        else:
            lines.extend(_words_lines(root_of(part), _part_label(part.content_type)))
    return lines, _docx_unread(doc, root_of)


def _docx_compare_lines(p: Path) -> "list[str]":
    """The lines of :func:`_docx_compare` alone."""
    return _docx_compare(p)[0]


def _is_xml(content_type: str) -> bool:
    ct = (content_type or "").lower()
    return (ct.endswith("+xml") or ct in ("application/xml", "text/xml")) and ct not in _HTML_TYPES


def _is_text(content_type: str) -> bool:
    return (content_type or "").lower() in _TEXT_TYPES


class _Unreadable:
    """A part whose XML could not be read: one line in plain words
    (:data:`UNREADABLE_WORDS`), and its bytes in the unread mark, so a change
    to it is still a change (never "No words changed")."""

    def __init__(self, blob: bytes) -> None:
        self.digest = hashlib.sha256(blob).hexdigest()


def _part_root(part: Any) -> Any:
    el = getattr(part, "_element", None)
    if el is not None:
        return el
    from docx.oxml.parser import parse_xml

    try:
        return parse_xml(part.blob)
    except Exception:  # noqa: BLE001 — an unreadable part still compares by its bytes
        return _Unreadable(bytes(part.blob or b""))


def _md_compare(p: Path) -> "tuple[list[str], str]":
    """34-b review (round 4): a markdown file for Compare: its blocks' lines
    with every byte that is not UTF-8 shown as :func:`readable` shows it, and
    the mark of what those lines leave out: the file's own bytes without its
    byte order mark, its line ends and its blank lines (which only lay it
    out), so the same lines over different bytes is never "No words changed"."""
    text = strip_bom(read_md_text(p))
    lines = text_lines({"blocks": _md_blocks_of(text, compare=True)})
    kept = [line for line in split_lines(text) if line.strip()]
    mark = hashlib.sha256("\n".join(kept).encode("utf-8", "surrogateescape")).hexdigest()
    return lines, mark


def compare_read(path: "str | Path") -> "tuple[list[str], bool, str]":
    """34-b review: the text of *path* line by line, read the way
    :func:`text_lines` reads a tree, but WHOLE: every body part, every table
    row and column, and (round 3) a Word file's headers, footers, footnotes,
    comments, equations, charts and any other part holding words, each such
    line starting with what it is (:func:`_docx_compare`): ``(lines, cut,
    unread)``. ``cut`` is True when the file is longer than
    :data:`COMPARE_MAX_LINES` lines or :data:`COMPARE_MAX_CHARS` characters
    and only its first lines are returned. Round 4: ``unread`` marks what the
    lines leave out apart from the look, the settings and the properties
    (:func:`_docx_unread`, :func:`_md_compare`): two versions with the same
    lines and different marks are never called "No words changed". Round 5:
    every returned line goes through :func:`utf8_safe`. The one
    reader of both compares: the chat's ``document_versions``
    (``versions.compare``) and the canvas's Compare (``GET /documents/lines``,
    ``/documents/versions/{id}/lines``)."""
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix in CANVAS_SUFFIXES:
        lines, unread = _docx_compare(p) if suffix == ".docx" else _md_compare(p)
    else:
        # 34-c: a workbook (every cell that holds something, as written) and
        # a chart (its words and numbers) are compared the same way.
        from .chart_file import chart_compare, is_chart_file
        from .sheet_canvas import compare_read as sheet_compare
        from .sheet_canvas import is_sheet_file

        if is_sheet_file(p):
            lines, _early, unread = sheet_compare(p, COMPARE_MAX_LINES + 1, COMPARE_MAX_CHARS + 1)
        elif is_chart_file(p):
            lines, unread = chart_compare(p)
        else:
            raise ValueError(f"the canvas opens documents, workbooks and charts, not {suffix or p.name}")
    cut = False
    if len(lines) > COMPARE_MAX_LINES:
        lines = lines[:COMPARE_MAX_LINES]
        cut = True
    # Round 5: the one exit. Every line goes through utf8_safe, whichever
    # reader gave it, so no line holds a half of a character UTF-8 cannot
    # send (the chat's compare and both /lines routes read these lines).
    lines = [utf8_safe(line) for line in lines]
    total = 0
    for i, line in enumerate(lines):
        total += len(line) + 1
        if total > COMPARE_MAX_CHARS:
            lines = lines[:i]
            cut = True
            break
    return lines, cut, unread


def compare_lines(path: "str | Path") -> "tuple[list[str], bool]":
    """``(lines, cut)`` of :func:`compare_read`."""
    lines, cut, _unread = compare_read(path)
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
