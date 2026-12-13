"""Edit a SAVED PowerPoint deck and keep its look (idea 32, phase 32-c).

``write_document`` builds a NEW deck from markdown, so "change the date on
slide 3 of this deck" on a saved file used to have no honest answer: the deck
would come back retyped, its theme, layouts and pictures gone. This module
changes the words of the deck python-pptx OPENED, on the ``docx_edit``
contract, and proves the rest of the file is untouched:

* ``replace`` swaps exact text run by run through the SAME helper redaction
  uses (:func:`.redact._redact_runs`), so a bold figure stays bold; it looks in
  every slide's shapes (groups and table cells included) and their speaker
  notes, or only in one slide (``slide``), never across a line break or a
  field;
* ``set_text`` / ``set_cell`` / ``set_notes`` give one shape, one table cell or
  one slide's notes new words, each line a paragraph that keeps the look of
  the first paragraph and its first run.

THE FILE IS WRITTEN FROM THE ORIGINAL BYTES. Only the parts an operation
changed (a slide, or a slide's notes) are written anew; every other part of
the file (the theme, the layouts, the master, the pictures, the deck's own
list of slides) is copied byte for byte from the original, and a change to
any part no operation meant to touch writes NOTHING (``_changed_parts``). The
written file is read back before it takes the file's place: every part it was
not meant to change is compared with the original, the deck must open, and
each slide it SHOWS, in the order it shows them, must be the slide the edit
made (``_prove``).

THE SLIDE FILES' NAMES ARE NEVER TRUSTED TO MATCH THE ORDER. A deck's slide
files need not be numbered as they are shown (a slide moved by a program that
does not renumber, or a slide removed without renumbering). python-pptx's
``Presentation.slides`` renames every slide part to its place in the deck, so
this module never reads it: it walks the deck's own list of slides
(``_shown_slides``), keys every part by the part ITSELF, and writes each one
under the file name it was read from.

HONESTY, as in ``docx_edit``: a replacement that matches nothing is an ERROR
naming the text (and, when the words are a date or number PowerPoint fills in
itself, or sit in a layout or the master, it says so), never "Done" over an
unchanged file; and a batch with any failing operation writes NOTHING.

ONE COPY OF THE DECK IN MEMORY, for a deck of any size up to the limit: the
daemon runs on the user's own PC. The file is read once (its bytes are what
is opened, copied and compared); python-pptx opens it with every member
that is not XML EMPTIED (``_hollow``: a picture, video, sound, font or
embedded file, which python-pptx keeps as plain bytes and never reads, and
no operation touches); every member the edit did not change is copied from
the original and compared with it a piece at a time (``_copy_member``,
``_same_member``), never held whole; and the read-back opens the written
copy hollowed the same way. Emptying fails closed: a member python-pptx
needs as XML that is emptied does not open, and nothing is written. A deck
over :data:`MAX_BYTES`, on disk or once unpacked, is refused in words
before it is read (``too_big``, ``_unpacked_words``).

Known limits, stated rather than hidden: words inside charts, SmartArt and
pictures are not searched; slides are not added, copied, moved or removed here
(the deck open in PowerPoint can be: ``slides_live_edit``); notes are changed
only on a slide that already has notes.
"""

from __future__ import annotations

import io
import os
import re
import shutil
import zipfile
import zlib
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterator

#: Operations per call, as ``docx_edit``.
MAX_OPERATIONS = 200

#: The biggest deck this edits, on disk AND once unpacked: the whole-file
#: ceiling ``readers._MAX_BYTES`` keeps for a read. The call holds the
#: file's bytes and unpacks its XML whole, so a bigger deck is refused in
#: words before any of it is read.
MAX_BYTES = 100 * 1024 * 1024

#: How much of one member is held at a time while it is copied or compared.
_CHUNK = 1024 * 1024

#: What a damaged member raises while it is unpacked.
_DAMAGED = (zipfile.BadZipFile, zlib.error, EOFError)

OPS = ("replace", "set_text", "set_cell", "set_notes")

#: The deck types this edits: the file python-pptx opens as a deck. A macro
#: deck (.pptm), an old .ppt and a template are refused in words.
SUFFIXES = (".pptx",)

_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_R, _BR, _FLD = f"{_A}r", f"{_A}br", f"{_A}fld"
_LINKS = (f"{_A}hlinkClick", f"{_A}hlinkMouseOver")


class PptxEditError(ValueError):
    """An operation that could not be applied. The message is shown to the
    model (and relayed to the user), so it names what was not found."""


def _size(n: int) -> str:
    mb = 1024 * 1024
    return f"{n / mb:.0f} MB" if n >= mb else f"{max(1, round(n / 1024))} KB"


def too_big(path: Path) -> "str | None":
    """Words refusing *path* when the file is over :data:`MAX_BYTES`, read
    from its size alone (nothing of it is read); None when it is not (or
    there is no file)."""
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size <= MAX_BYTES:
        return None
    return f"{path.name} is {_size(size)}, and a deck over {_size(MAX_BYTES)} is not edited here"


def _unpacked_words(name: str, infos: "list[zipfile.ZipInfo]") -> "str | None":
    """Words refusing a deck whose parts unpack to more than
    :data:`MAX_BYTES`, read from the zip's own list (nothing unpacked yet:
    ``zipfile`` never unpacks a member past the size this list gives it)."""
    total = sum(max(0, int(i.file_size)) for i in infos)
    if total <= MAX_BYTES:
        return None
    return f"{name} holds {_size(total)} once unpacked, and a deck over {_size(MAX_BYTES)} is not edited here"


# --------------------------------------------------------------- traversal ---


def _shapes(shapes: Any) -> Iterator[Any]:
    """Every shape in *shapes*, the members of groups included."""
    for shape in shapes:
        yield shape
        if _is_group(shape):
            yield from _shapes(shape.shapes)


def _is_group(shape: Any) -> bool:
    try:
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        return shape.shape_type == MSO_SHAPE_TYPE.GROUP
    except Exception:  # noqa: BLE001 — an unknown shape is not a group
        return False


def _txbody(el: Any) -> Any:
    """The ``txBody`` element of a shape or a table cell, WITHOUT making one
    (python-pptx's ``text_frame`` adds a body to a cell that has none, which
    would change a slide no operation meant to change)."""
    for child in el.iterchildren():
        if child.tag.endswith("}txBody"):
            return child
    return None


def _frames(slide: Any) -> Iterator["tuple[str, Any]"]:
    """(where, txBody) for every shape and table cell on *slide* that holds
    words, in the order the slide lists them."""
    for shape in _shapes(slide.shapes):
        if getattr(shape, "has_table", False):
            for r, row in enumerate(shape.table.rows, 1):
                for c, cell in enumerate(row.cells, 1):
                    body = _txbody(cell._tc)
                    if body is not None:
                        yield f"table '{shape.name}' row {r} column {c}", body
            continue
        if getattr(shape, "has_text_frame", False):
            body = _txbody(shape._element)
            if body is not None:
                yield f"'{shape.name}'", body


def _notes_body(slide: Any) -> Any:
    """The speaker notes' body of *slide*, or None (never makes notes)."""
    if not slide.has_notes_slide:
        return None
    tf = slide.notes_slide.notes_text_frame
    return None if tf is None else tf._txBody


def _segments(body: Any) -> Iterator["list[Any]"]:
    """The runs of *body* as python-pptx run objects, in groups that a line
    break or a field ends: a phrase never matches across either."""
    from pptx.text.text import _Run

    for p in body.iterchildren(f"{_A}p"):
        group: list[Any] = []
        for child in p.iterchildren():
            if child.tag == _R:
                group.append(_Run(child, None))
            elif child.tag in (_BR, _FLD):
                if group:
                    yield group
                group = []
        if group:
            yield group


def _plain(body: Any) -> str:
    """The words of *body*, paragraphs on lines, fields included."""
    lines = []
    for p in body.iterchildren(f"{_A}p"):
        parts = []
        for child in p.iterchildren():
            if child.tag in (_R, _FLD):
                t = child.find(f"{_A}t")
                parts.append("" if t is None or t.text is None else t.text)
            elif child.tag == _BR:
                parts.append("\n")
        lines.append("".join(parts))
    return "\n".join(lines)


def _fields(body: Any) -> str:
    return " ".join(
        (t.text or "") for f in body.iter(_FLD) for t in f.iterchildren(f"{_A}t")
    )


def _has_link(body: Any) -> bool:
    return any(True for tag in _LINKS for _ in body.iter(tag))


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def _shown_slides(prs: Any) -> "list[Any]":
    """The deck's slides in the order it SHOWS them, read from its own list of
    slides WITHOUT renaming a part. ``prs.slides`` (python-pptx) renames each
    slide part to match its place, so in a deck whose slide files are not
    numbered in that order the part read as slide3.xml would be written back
    as slide1.xml: over another slide."""
    lst = prs.part._element.sldIdLst
    if lst is None:
        return []
    return [prs.part.related_slide(sld.rId) for sld in lst.sldId_lst]


# ---------------------------------------------------------------- the ops ---


class _Edit:
    """One call's operations on one opened deck: which parts they touched."""

    def __init__(self, prs: Any, name: str) -> None:
        self.prs, self.name = prs, name
        self.slides = _shown_slides(prs)  # never prs.slides: it renames parts
        self.touched: set[Any] = set()

    def slide(self, n: int, op_no: int) -> Any:
        if not 1 <= n <= len(self.slides):
            raise PptxEditError(
                f"operation {op_no}: there is no slide {n} — {self.name} has {len(self.slides)} slide(s)"
            )
        return self.slides[n - 1]

    # -- replace --

    def replace(self, find: str, repl: str, *, match_case: bool, limit: "int | None",
                only: "int | None", op_no: int) -> str:
        from .redact import _redact_runs

        rx = re.compile(re.escape(find), 0 if match_case else re.IGNORECASE)
        remaining: list["int | None"] = [limit]
        total = 0
        places: list[str] = []
        numbers = [only] if only is not None else list(range(1, len(self.slides) + 1))

        def spans_for(text: str) -> "list[tuple[int, int, str, str]]":
            out: list[tuple[int, int, str, str]] = []
            for m in rx.finditer(text):
                if remaining[0] is not None:
                    if remaining[0] <= 0:
                        break
                    remaining[0] -= 1
                out.append((m.start(), m.end(), "replace", repl))
            return out

        def in_body(body: Any, part: Any, where: str) -> None:
            nonlocal total
            got = 0
            for runs in _segments(body):
                if remaining[0] is not None and remaining[0] <= 0:
                    break
                if not rx.search("".join(r.text or "" for r in runs)):
                    continue
                got += _redact_runs(runs, spans_for).get("replace", 0)
            if got:
                total += got
                self.touched.add(part)
                if where not in places:
                    places.append(where)

        for n in numbers:
            slide = self.slide(n, op_no)
            for _where, body in _frames(slide):
                in_body(body, slide.part, f"slide {n}")
            notes = _notes_body(slide)
            if notes is not None:
                in_body(notes, slide.notes_slide.part, f"the notes of slide {n}")
        if total == 0:
            raise PptxEditError(f"operation {op_no}: " + self._not_found(find, rx, numbers))
        return f"replaced \"{find}\" with \"{repl}\" ({total}×: {', '.join(places)})"

    def _not_found(self, find: str, rx: "re.Pattern[str]", numbers: "list[int]") -> str:
        where = f"slide {numbers[0]} of {self.name}" if len(numbers) == 1 else self.name
        for n in numbers:
            slide = self.slides[n - 1]
            bodies = [b for _w, b in _frames(slide)]
            notes = _notes_body(slide)
            if notes is not None:
                bodies.append(notes)
            if any(rx.search(_fields(b)) for b in bodies):
                return (
                    f"\"{find}\" on slide {n} is a date, slide number or footer that PowerPoint fills in "
                    "by itself, so it was not changed (PowerPoint's Insert > Header & Footer sets it) — "
                    "nothing was changed or saved"
                )
            if any(rx.search(_plain(b).replace("\n", " ")) for b in bodies):
                return (
                    f"\"{find}\" on slide {n} runs across a line break, so it was not changed: replace the "
                    "words on each side of the break, or give the shape new words with set_text — "
                    "nothing was changed or saved"
                )
        for owner in (*self.prs.slide_layouts, *self.prs.slide_masters):
            if any(rx.search(_plain(b)) for _w, b in _frames(owner)):
                return (
                    f"\"{find}\" is in the deck's master or one of its layouts, which this keeps exactly "
                    "as it is (it is the deck's look) — nothing was changed or saved"
                )
        return f"\"{find}\" was not found in {where} — nothing was changed or saved"

    # -- set_text / set_cell / set_notes --

    def set_text(self, n: int, shape: str, expect: str, text: str, op_no: int) -> str:
        slide = self.slide(n, op_no)
        found = []
        for sh in _shapes(slide.shapes):
            if getattr(sh, "has_table", False) or not getattr(sh, "has_text_frame", False):
                continue
            body = _txbody(sh._element)
            if body is None:
                continue
            if shape:
                if shape.strip().lower() == "title":
                    if not _is_title(sh):
                        continue
                elif sh.name != shape and sh.name.casefold() != shape.strip().casefold():
                    continue
            if expect and _norm(_plain(body)) != _norm(expect):
                continue
            found.append((sh, body))
        if not found:
            names = ", ".join(f"'{sh.name}'" for sh in _shapes(slide.shapes)
                              if getattr(sh, "has_text_frame", False) and not getattr(sh, "has_table", False))
            asked = " and ".join(x for x in (f"named '{shape}'" if shape else "",
                                            f"holding \"{expect}\"" if expect else "") if x)
            raise PptxEditError(
                f"operation {op_no}: slide {n} has no shape {asked} (its shapes with words: "
                f"{names or 'none'}) — nothing was changed or saved"
            )
        if len(found) > 1:
            raise PptxEditError(
                f"operation {op_no}: more than one shape on slide {n} fits "
                f"({', '.join(repr(sh.name) for sh, _b in found)}); give `shape` (its name) and `expect` "
                "(its words now) — nothing was changed or saved"
            )
        sh, body = found[0]
        self._guard(body, f"'{sh.name}' on slide {n}", op_no)
        _set_body_text(body, text)
        self.touched.add(slide.part)
        return f"set the words of '{sh.name}' on slide {n} to \"{_short(text)}\""

    def set_cell(self, n: int, table: int, row: int, column: int, value: str, op_no: int) -> str:
        slide = self.slide(n, op_no)
        tables = [sh for sh in _shapes(slide.shapes) if getattr(sh, "has_table", False)]
        if not 1 <= table <= len(tables):
            raise PptxEditError(
                f"operation {op_no}: there is no table {table} on slide {n} — it has {len(tables)} table(s)"
            )
        t = tables[table - 1].table
        rows = list(t.rows)
        if not 1 <= row <= len(rows):
            raise PptxEditError(f"operation {op_no}: table {table} on slide {n} has {len(rows)} row(s), not {row}")
        cells = list(rows[row - 1].cells)
        if not 1 <= column <= len(cells):
            raise PptxEditError(
                f"operation {op_no}: row {row} of table {table} on slide {n} has {len(cells)} column(s), not {column}"
            )
        cell = cells[column - 1]
        if cell.is_spanned:
            raise PptxEditError(
                f"operation {op_no}: row {row}, column {column} of table {table} on slide {n} is covered by a "
                "merged cell; change the merged cell's first cell — nothing was changed or saved"
            )
        body = _txbody(cell._tc)
        if body is None:
            raise PptxEditError(
                f"operation {op_no}: row {row}, column {column} of table {table} on slide {n} holds no words "
                "this can change — nothing was changed or saved"
            )
        self._guard(body, f"row {row}, column {column} of table {table} on slide {n}", op_no)
        _set_body_text(body, value)
        self.touched.add(slide.part)
        return f"set table {table}, row {row}, column {column} on slide {n} to \"{_short(value)}\""

    def set_notes(self, n: int, text: str, op_no: int) -> str:
        slide = self.slide(n, op_no)
        body = _notes_body(slide)
        if body is None:
            raise PptxEditError(
                f"operation {op_no}: slide {n} has no speaker notes yet, and notes are added only to a deck "
                "open in PowerPoint (slides_live_edit) — nothing was changed or saved"
            )
        self._guard(body, f"the notes of slide {n}", op_no)
        _set_body_text(body, text)
        self.touched.add(slide.notes_slide.part)
        return f"set the notes of slide {n} to \"{_short(text)}\""

    @staticmethod
    def _guard(body: Any, where: str, op_no: int) -> None:
        if any(True for _ in body.iter(_FLD)):
            raise PptxEditError(
                f"operation {op_no}: {where} holds a date, slide number or footer that PowerPoint fills in "
                "by itself, so its words are not replaced whole; use replace for the other words — "
                "nothing was changed or saved"
            )
        if _has_link(body):
            raise PptxEditError(
                f"operation {op_no}: {where} holds a link, which new words would lose or move; use replace "
                "for the words around it — nothing was changed or saved"
            )


def _is_title(shape: Any) -> bool:
    try:
        if not shape.is_placeholder:
            return False
        from pptx.enum.shapes import PP_PLACEHOLDER

        return shape.placeholder_format.type in (PP_PLACEHOLDER.TITLE, PP_PLACEHOLDER.CENTER_TITLE)
    except Exception:  # noqa: BLE001
        return False


def _short(text: str, cap: int = 80) -> str:
    one = " ".join(str(text or "").split())
    return one if len(one) <= cap else one[: cap - 1] + "…"


def _set_body_text(body: Any, text: str) -> None:
    """New words for *body*, one paragraph per line, each keeping the FIRST
    paragraph's look (its own paragraph settings and the look its first run
    wears): the font a title or a cell already uses is the one the new words
    should wear."""
    from pptx.oxml.xmlchemy import OxmlElement

    paras = list(body.iterchildren(f"{_A}p"))
    first = paras[0] if paras else None
    ppr = None if first is None else first.find(f"{_A}pPr")
    run = None if first is None else first.find(_R)
    rpr = None if run is None else run.find(f"{_A}rPr")
    end = None if first is None else first.find(f"{_A}endParaRPr")
    for p in paras:
        body.remove(p)
    for line in str(text).split("\n"):
        p = OxmlElement("a:p")
        if ppr is not None:
            p.append(deepcopy(ppr))
        if line:
            r = p.add_r()
            if rpr is not None:
                r.insert(0, deepcopy(rpr))
            r.text = line
        if end is not None:
            p.append(deepcopy(end))
        body.append(p)


# ------------------------------------------------------------------ write ---


def _part_bytes(part: Any) -> bytes:
    """What *part* would be written as: its XML as python-pptx serializes it,
    or its own bytes for a part that is not XML."""
    el = getattr(part, "_element", None)
    if el is None:
        return bytes(part.blob)
    from pptx.opc.oxml import serialize_part_xml

    return serialize_part_xml(el)


def _rels_bytes(part: Any) -> bytes:
    try:
        return bytes(part.rels.xml)
    except Exception:  # noqa: BLE001 — a part with no rels has none to change
        return b""


def _snapshot(prs: Any) -> "list[tuple[Any, str, bytes, bytes]]":
    """Every part as the deck was opened: the part ITSELF, the zip member it
    was read from, its bytes and its links. Keyed by the part, never by its
    name, which python-pptx can change (``prs.slides`` renames slides)."""
    return [
        (part, part.partname.membername, _part_bytes(part), _rels_bytes(part))
        for part in prs.part.package.iter_parts()
    ]


def _changed_parts(prs: Any, before: "list[tuple[Any, str, bytes, bytes]]", touched: "set[Any]",
                   names: "set[str]") -> "dict[str, bytes]":
    """The zip members to write anew, each under the name its part was READ
    from: the parts an operation changed, each one a slide or a slide's notes
    an operation touched. Anything else that changed (a new part, a part
    gone, a part renamed, a link list, any other part's XML) is refused, so
    nothing but those slides can differ from the original."""
    from pptx.parts.slide import NotesSlidePart, SlidePart

    out: dict[str, bytes] = {}
    after = {id(p) for p in prs.part.package.iter_parts()}
    if after != {id(part) for part, *_rest in before}:
        raise PptxEditError("the change would add or remove a part of the deck — nothing was changed or saved")
    for part, member, was, rels in before:
        if part.partname.membername != member:
            raise PptxEditError(
                f"the change would rename {member} — nothing was changed or saved"
            )
        now = _part_bytes(part)
        if _rels_bytes(part) != rels:
            raise PptxEditError(
                f"the change would alter the links of {member} — nothing was changed or saved"
            )
        if now == was:
            continue
        if part not in touched or not isinstance(part, (SlidePart, NotesSlidePart)):
            raise PptxEditError(
                f"the change would alter {member}, which no operation meant to change — nothing was changed or saved"
            )
        if member not in names:
            raise PptxEditError(f"{member} is not where the deck's file lists it — nothing was changed or saved")
        out[member] = now
    return out


def _shown(prs: Any) -> "list[tuple[bytes, bytes | None]]":
    """Each slide the deck shows, in order: its XML and its notes' XML (None
    when it has none), as written. What the read-back compares."""
    out: list[tuple[bytes, bytes | None]] = []
    for slide in _shown_slides(prs):
        notes = slide.notes_slide.part if slide.has_notes_slide else None
        out.append((_part_bytes(slide.part), None if notes is None else _part_bytes(notes)))
    return out


def _is_xml(member: str) -> bool:
    low = member.lower()
    return low.endswith(".xml") or low.endswith(".rels")


def _hollow(deck: "bytes | Path") -> "io.BytesIO":
    """*deck* as python-pptx is given it: every XML member (the deck's list
    of slides, every slide, layout, master, theme and link list) as it is,
    and every other member EMPTY. python-pptx keeps a picture, a video, a
    sound, a font or an embedded file as plain bytes it never reads, and no
    operation touches one; the write copies each from the original and the
    read-back compares it there. So the deck is never unpacked whole. It
    fails closed: a member python-pptx needs as XML that was emptied does
    not open, and nothing is written."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(deck) if isinstance(deck, bytes) else deck) as z, \
            zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as hollow:
        for info in z.infolist():
            hollow.writestr(info.filename, z.read(info) if _is_xml(info.filename) else b"")
    out.seek(0)
    return out


def _copy_member(src: zipfile.ZipFile, info: zipfile.ZipInfo, out: zipfile.ZipFile,
                 zi: zipfile.ZipInfo) -> None:
    """One member the edit did not change, copied from the original a piece
    at a time: a deck's video is never held whole."""
    with src.open(info) as r, out.open(zi, "w") as w:
        shutil.copyfileobj(r, w, _CHUNK)


def _same_member(a: Any, b: Any) -> bool:
    """Whether two open members hold the same bytes, compared a piece at a
    time (``zipfile`` checks each one's CRC as it reaches its end)."""
    while True:
        x, y = a.read(_CHUNK), b.read(_CHUNK)
        if x != y:
            return False
        if not x:
            return True


def _write(src_name: str, original: bytes, infos: "list[zipfile.ZipInfo]",
           changed: "dict[str, bytes]", dst: Path, shown: "list[tuple[bytes, bytes | None]]") -> None:
    """Write *dst* from the original file's members, in their order, with
    only *changed* written anew; read it back before it takes *dst*'s place."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.tmp-{os.getpid()}")
    try:
        with zipfile.ZipFile(io.BytesIO(original)) as src, zipfile.ZipFile(tmp, "w") as out:
            for info in infos:
                zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
                zi.compress_type = (info.compress_type if info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                                    else zipfile.ZIP_DEFLATED)
                zi.external_attr = info.external_attr
                if info.filename in changed:
                    out.writestr(zi, changed[info.filename])
                    continue
                zi.file_size = info.file_size
                try:
                    _copy_member(src, info, out, zi)
                except _DAMAGED as exc:  # first unpacked here: a damaged picture, say
                    raise PptxEditError(
                        f"{src_name} has a damaged part ({info.filename}), so it was not copied — nothing was changed"
                    ) from exc
        _prove(src_name, tmp, original, changed, shown)
        os.replace(tmp, dst)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _prove(src_name: str, written: Path, original: bytes, changed: "dict[str, bytes]",
           shown: "list[tuple[bytes, bytes | None]]") -> None:
    """Read the written file back: the same members, each one the original's
    bytes unless an operation changed it (compared one member at a time, a
    piece at a time), a deck that opens (hollowed as the edit opened it:
    every member it empties was just compared byte for byte), and, through
    the written deck's OWN list of slides and links (not the names this
    module wrote under), every slide it shows, in order, with its notes, the
    very slide the edit made: changed words written under another slide's
    file name cannot pass."""
    from pptx import Presentation

    with zipfile.ZipFile(written) as z, zipfile.ZipFile(io.BytesIO(original)) as src:
        got = [i.filename for i in z.infolist()]
        if len(got) != len(set(got)) or set(got) != set(src.namelist()):
            raise PptxEditError(f"the written copy of {src_name} did not hold the same parts — nothing was saved")
        for info in z.infolist():
            name = info.filename
            try:
                if name in changed:
                    same = z.read(info) == changed[name]
                else:
                    with z.open(info) as a, src.open(name) as b:
                        same = _same_member(a, b)
            except _DAMAGED:
                same = False
            if not same:
                raise PptxEditError(f"the written copy of {src_name} differed in {name} — nothing was saved")
    try:
        back = _shown(Presentation(_hollow(written)))
    except Exception as exc:  # noqa: BLE001
        raise PptxEditError(f"the written copy of {src_name} did not open as a deck ({exc}) — nothing was saved") from exc
    if len(back) != len(shown):
        raise PptxEditError(f"the written copy of {src_name} did not show the same slides — nothing was saved")
    for n, (got_slide, meant) in enumerate(zip(back, shown), 1):
        if got_slide != meant:
            raise PptxEditError(
                f"the written copy of {src_name} would not show slide {n} as changed — nothing was saved"
            )


# ------------------------------------------------------------------ entry ---


def _as_int(value: Any, what: str, op_no: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise PptxEditError(f"operation {op_no}: `{what}` must be a number") from exc


def edit_pptx(src: Path, dst: Path, operations: "list[dict[str, Any]]") -> "list[str]":
    """Apply *operations* to the deck *src* and save to *dst* (which may be
    *src*).

    Returns one plain line per operation. Raises :class:`PptxEditError`, with
    NOTHING written, when any operation cannot be applied or the written file
    would differ from the original anywhere an operation did not change."""
    from .readers import _guard_office_encrypted

    if not operations:
        raise PptxEditError("nothing to do — pass at least one operation")
    if len(operations) > MAX_OPERATIONS:
        raise PptxEditError(f"too many operations ({len(operations)}); the limit is {MAX_OPERATIONS}")
    big = too_big(src)
    if big:
        raise PptxEditError(f"{big} — nothing was changed")
    try:
        _guard_office_encrypted(src)
    except ValueError as exc:
        raise PptxEditError(str(exc)) from exc
    # The deck is read ONCE: these bytes are what is opened, copied and
    # compared, so a save made meanwhile can never mix into the copy.
    original = src.read_bytes()
    if len(original) > MAX_BYTES:  # it grew after its size was read
        raise PptxEditError(f"{src.name} is {_size(len(original))}, and a deck over {_size(MAX_BYTES)} "
                            "is not edited here — nothing was changed")
    try:
        with zipfile.ZipFile(io.BytesIO(original)) as z:
            infos = z.infolist()
    except zipfile.BadZipFile as exc:
        raise PptxEditError(f"{src.name} is not a PowerPoint deck this can open — nothing was changed") from exc
    names = {i.filename for i in infos}
    if len(names) != len(infos):
        raise PptxEditError(f"{src.name} lists one of its parts twice — nothing was changed")
    unpacked = _unpacked_words(src.name, infos)
    if unpacked:
        raise PptxEditError(f"{unpacked} — nothing was changed")
    lines, changed, shown = _apply(src.name, original, names, operations)
    _write(src.name, original, infos, changed, dst, shown)
    return lines


def _apply(name: str, original: bytes, names: "set[str]", operations: "list[dict[str, Any]]"
           ) -> "tuple[list[str], dict[str, bytes], list[tuple[bytes, bytes | None]]]":
    """Open the deck (hollowed: ``_hollow``), apply *operations*, and return
    what the write needs: one line per operation, the members to write anew,
    and the slides as they will be shown."""
    from pptx import Presentation

    try:
        prs = Presentation(_hollow(original))
    except Exception as exc:  # noqa: BLE001 — a damaged member included
        raise PptxEditError(f"{name} did not open as a deck ({exc}) — nothing was changed") from exc
    before = _snapshot(prs)
    edit = _Edit(prs, name)
    lines: list[str] = []
    for n, op in enumerate(operations, 1):
        if not isinstance(op, dict):
            raise PptxEditError(f"operation {n} is not an object")
        kind = str(op.get("op") or "").strip().lower()
        slide = op.get("slide")
        if kind == "replace":
            find = str(op.get("find") or "")
            if not find:
                raise PptxEditError(f"operation {n}: replace needs the `find` text")
            raw_count = op.get("count")
            limit = None if raw_count in (None, "", "all") else _as_int(raw_count, "count", n)
            if limit is not None and limit < 1:
                raise PptxEditError(
                    f"operation {n}: `count` must be 1 or more, or \"all\" (it was {limit}) — "
                    "nothing was changed or saved"
                )
            lines.append(edit.replace(
                find, "" if op.get("replace") is None else str(op.get("replace")),
                match_case=op.get("match_case", True) is not False,
                limit=limit,
                only=None if slide in (None, "", "all") else _as_int(slide, "slide", n),
                op_no=n,
            ))
        elif kind == "set_text":
            shape = str(op.get("shape") or "").strip()
            expect = str(op.get("expect") or "")
            if not shape and not expect.strip():
                raise PptxEditError(
                    f"operation {n}: set_text needs `shape` (its name, or \"title\") or `expect` (its words now)"
                )
            lines.append(edit.set_text(_as_int(slide, "slide", n), shape, expect,
                                       "" if op.get("text") is None else str(op.get("text")), n))
        elif kind == "set_cell":
            lines.append(edit.set_cell(
                _as_int(slide, "slide", n), _as_int(op.get("table", 1), "table", n),
                _as_int(op.get("row"), "row", n), _as_int(op.get("column"), "column", n),
                "" if op.get("value") is None else str(op.get("value")), n,
            ))
        elif kind == "set_notes":
            lines.append(edit.set_notes(_as_int(slide, "slide", n),
                                        "" if op.get("text") is None else str(op.get("text")), n))
        else:
            raise PptxEditError(f"operation {n}: unknown op \"{kind}\" — use one of {', '.join(OPS)}")
    return lines, _changed_parts(prs, before, edit.touched, names), _shown(prs)
