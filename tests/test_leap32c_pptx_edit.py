"""Idea 32, phase 32-c: a CLOSED deck can be edited, and keeps its look.

"Change the date on slide 3 of this deck" on a saved .pptx had no honest
answer: ``write_document`` makes a NEW deck and the theme, layouts and
pictures were gone. ``documents/pptx_edit.py`` (tool ``pptx_edit``) changes
the words of the deck python-pptx opened, on the ``docx_edit`` contract:

* a copy unless ``in_place`` (only for a deck in the chat's folder), all or
  nothing, a ``replace`` that finds nothing fails and writes nothing;
* the file is written FROM THE ORIGINAL BYTES: only the slides (or notes) an
  operation changed are written anew, every other part (theme, layouts,
  master, pictures, the deck's own list of slides) is byte-equal, and a
  change to any part no operation meant to touch writes nothing;
* Undo puts the file back (TX-01), and a deck open in PowerPoint is never
  written under it.

No test here starts PowerPoint: the deck is built with python-pptx.
"""

from __future__ import annotations

import asyncio
import io
import zipfile
from pathlib import Path

import pytest

from iron_jarvis.documents import pptx_edit as P
from iron_jarvis.documents.pptx_edit import PptxEditError, edit_pptx
from iron_jarvis.tools.base import ToolContext

# ------------------------------------------------------------------ a deck --


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (6, 4), (200, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _field(paragraph, text: str) -> None:
    """A date PowerPoint fills in by itself (``a:fld``), as Insert > Date makes."""
    from lxml import etree

    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    fld = etree.SubElement(paragraph._p, f"{{{a}}}fld", id="{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}", type="datetime1")
    etree.SubElement(fld, f"{{{a}}}rPr", lang="en-US")
    etree.SubElement(fld, f"{{{a}}}t").text = text


def _deck(path: Path) -> Path:
    from pptx import Presentation
    from pptx.dml.color import RGBColor
    from pptx.util import Inches, Pt

    prs = Presentation()
    s1 = prs.slides.add_slide(prs.slide_layouts[0])
    s1.shapes.title.text = "Quarterly Review"
    s1.placeholders[1].text = "Northwind team"

    s2 = prs.slides.add_slide(prs.slide_layouts[5])
    s2.shapes.title.text = "The numbers"
    s2.shapes.add_picture(io.BytesIO(_png()), Inches(1), Inches(2), Inches(1), Inches(1))
    box = s2.shapes.add_textbox(Inches(3), Inches(2), Inches(4), Inches(1))
    p = box.text_frame.paragraphs[0]
    p.add_run().text = "Revenue grew "
    bold = p.add_run()
    bold.text = "12%"
    bold.font.bold = True

    s3 = prs.slides.add_slide(prs.slide_layouts[5])
    title = s3.shapes.title
    title.text = "Schedule"
    title.text_frame.paragraphs[0].runs[0].font.size = Pt(40)
    box = s3.shapes.add_textbox(Inches(1), Inches(2), Inches(6), Inches(1))
    box.name = "When"
    p = box.text_frame.paragraphs[0]
    p.add_run().text = "Meeting on "
    date = p.add_run()
    date.text = "March 3, 2026"
    date.font.bold = True
    date.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)
    table = s3.shapes.add_table(2, 2, Inches(1), Inches(4), Inches(4), Inches(1)).table
    for (r, c), text in {(0, 0): "Item", (0, 1): "Date", (1, 0): "Kickoff", (1, 1): "March 3"}.items():
        table.cell(r, c).text = text
    s3.notes_slide.notes_text_frame.text = "Remember March 3"

    s4 = prs.slides.add_slide(prs.slide_layouts[6])
    group = s4.shapes.add_group_shape()
    group.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = "Due March 3"
    footer = s4.shapes.add_textbox(Inches(1), Inches(6), Inches(3), Inches(1))
    footer.name = "Footer box"
    fp = footer.text_frame.paragraphs[0]
    fp.add_run().text = "Printed "
    _field(fp, "3/3/2026")
    link = s4.shapes.add_textbox(Inches(5), Inches(6), Inches(3), Inches(1))
    link.name = "Link box"
    run = link.text_frame.paragraphs[0].add_run()
    run.text = "Read more"
    run.hyperlink.address = "https://example.com/more"
    lines = s4.shapes.add_textbox(Inches(5), Inches(1), Inches(3), Inches(1))
    lines.name = "Two lines"
    lp = lines.text_frame.paragraphs[0]
    lp.add_run().text = "Line one"
    lp.add_line_break()
    lp.add_run().text = "line two"
    merged = s4.shapes.add_table(1, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table
    merged.cell(0, 0).merge(merged.cell(0, 1))
    merged.cell(0, 0).text = "Merged"
    prs.save(str(path))
    return path


def _members(path: Path) -> "dict[str, bytes]":
    with zipfile.ZipFile(path) as z:
        return {i.filename: z.read(i) for i in z.infolist()}


def _names(path: Path) -> "list[str]":
    with zipfile.ZipFile(path) as z:
        return [i.filename for i in z.infolist()]


def _slide_member(path: Path, n: int, notes: bool = False) -> str:
    from pptx import Presentation

    slide = Presentation(str(path)).slides[n - 1]
    part = slide.notes_slide.part if notes else slide.part
    return part.partname.membername


def _changed(a: Path, b: Path) -> "set[str]":
    ma, mb = _members(a), _members(b)
    assert set(ma) == set(mb), "the same parts, none added or taken away"
    return {k for k in ma if ma[k] != mb[k]}


@pytest.fixture()
def deck(tmp_path: Path) -> Path:
    return _deck(tmp_path / "Deck.pptx")


# ----------------------------------------------------- the engine: its look --


def test_a_saved_decks_slide_text_changes_and_its_look_is_byte_equal_elsewhere(deck, tmp_path):
    """The phase's own "done when": a slide's words change, and the theme, the
    layouts and the pictures (every other part) are byte-equal."""
    from pptx import Presentation

    before = deck.read_bytes()
    out = tmp_path / "out" / "Deck (edited).pptx"
    lines = edit_pptx(deck, out, [{"op": "replace", "slide": 3, "find": "March 3, 2026", "replace": "March 10, 2026"}])
    assert lines == ['replaced "March 3, 2026" with "March 10, 2026" (1×: slide 3)']
    assert deck.read_bytes() == before, "the deck itself is untouched; a copy was written"
    assert _changed(deck, out) == {_slide_member(deck, 3)}, "only slide 3 is written anew"
    names = _names(out)
    assert names == _names(deck), "the parts keep their order"
    kinds = {"theme": "ppt/theme/", "layout": "ppt/slideLayouts/", "master": "ppt/slideMasters/", "picture": "ppt/media/"}
    for what, prefix in kinds.items():
        assert any(n.startswith(prefix) for n in names), f"the deck has a {what}"
    runs = [r for sh in Presentation(str(out)).slides[2].shapes if sh.name == "When"
            for r in sh.text_frame.paragraphs[0].runs]
    assert [r.text for r in runs] == ["Meeting on ", "March 10, 2026"]
    assert runs[1].font.bold is True and str(runs[1].font.color.rgb) == "1F4E79", "the date keeps its look"


def test_replace_reaches_every_slide_its_groups_tables_and_notes(deck, tmp_path):
    out = tmp_path / "all.pptx"
    lines = edit_pptx(deck, out, [{"op": "replace", "find": "March 3", "replace": "March 10"}])
    assert lines == ['replaced "March 3" with "March 10" (4×: slide 3, the notes of slide 3, slide 4)']
    assert _changed(deck, out) == {_slide_member(deck, 3), _slide_member(deck, 3, notes=True), _slide_member(deck, 4)}
    from pptx import Presentation

    s3 = Presentation(str(out)).slides[2]
    assert s3.notes_slide.notes_text_frame.text == "Remember March 10"
    one = tmp_path / "one.pptx"
    assert edit_pptx(deck, one, [{"op": "replace", "find": "March 3", "replace": "X", "count": 1}]) == [
        'replaced "March 3" with "X" (1×: slide 3)']


def test_any_failing_operation_writes_nothing(deck, tmp_path):
    before = deck.read_bytes()
    out = tmp_path / "never.pptx"
    with pytest.raises(PptxEditError, match="was not found in Deck.pptx — nothing was changed or saved"):
        edit_pptx(deck, out, [{"op": "replace", "find": "Schedule", "replace": "Plan"},
                              {"op": "replace", "find": "No such words", "replace": "x"}])
    assert not out.exists()
    with pytest.raises(PptxEditError):
        edit_pptx(deck, deck, [{"op": "replace", "find": "Schedule", "replace": "Plan"},
                               {"op": "set_text", "slide": 9, "shape": "title", "text": "x"}])
    assert deck.read_bytes() == before, "in place too: nothing written"
    assert not [p for p in tmp_path.iterdir() if ".tmp-" in p.name], "no half-written file is left"


@pytest.mark.parametrize(
    ("find", "slide", "says"),
    [
        ("3/3/2026", None, "PowerPoint fills in by itself"),
        ("Click to edit Master title style", None, "master or one of its layouts"),
        ("Line one line two", None, "runs across a line break"),
        ("Schedule", 1, "was not found in slide 1 of Deck.pptx"),
    ],
)
def test_words_it_does_not_change_are_named_and_nothing_is_written(deck, tmp_path, find, slide, says):
    out = tmp_path / "x.pptx"
    op = {"op": "replace", "find": find, "replace": "y", **({"slide": slide} if slide else {})}
    with pytest.raises(PptxEditError, match=says):
        edit_pptx(deck, out, [op])
    assert not out.exists()


def test_the_words_on_two_sides_of_a_line_break_or_a_field_never_join_into_one_match(tmp_path):
    """A phrase is matched inside one run group: a line break or a field
    PowerPoint fills in ends it (``_segments``). Joined, "Line one" + "line
    two" and "Due " + "today" would match and the new words would land on one
    side of the break or field, moving it."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    lp = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.paragraphs[0]
    lp.add_run().text = "Line one"
    lp.add_line_break()
    lp.add_run().text = "line two"
    fp = slide.shapes.add_textbox(Inches(1), Inches(3), Inches(4), Inches(1)).text_frame.paragraphs[0]
    fp.add_run().text = "Due "
    _field(fp, "3/3/2026")
    fp.add_run().text = "today"
    src = tmp_path / "Breaks.pptx"
    prs.save(str(src))
    out = tmp_path / "x.pptx"
    for find in ("Line oneline two", "Due today"):
        with pytest.raises(PptxEditError, match="was not found"):
            edit_pptx(src, out, [{"op": "replace", "find": find, "replace": "y"}])
        assert not out.exists(), find
    edit_pptx(src, out, [{"op": "replace", "find": "line two", "replace": "line 2"}])
    assert _changed(src, out) == {"ppt/slides/slide1.xml"}


def test_words_inside_a_chart_are_not_searched_and_the_chart_is_left_alone(tmp_path):
    """A chart keeps its words in a part of its own: ``replace`` reads the
    slides' shapes, tables and notes only, so a word only a chart holds is
    "not found" and nothing is written (the Handbook's "words inside a chart")."""
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    data = CategoryChartData()
    data.categories = ["Zebra quarter", "Other"]
    data.add_series("Sales", (1, 2))
    slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(1), Inches(1), Inches(4), Inches(3), data)
    slide.shapes.add_textbox(Inches(1), Inches(5), Inches(4), Inches(1)).text_frame.text = "Zebra on the slide"
    src = tmp_path / "Chart.pptx"
    prs.save(str(src))
    out = tmp_path / "x.pptx"
    with pytest.raises(PptxEditError, match="was not found"):
        edit_pptx(src, out, [{"op": "replace", "find": "Zebra quarter", "replace": "Lion quarter"}])
    assert not out.exists()
    edit_pptx(src, out, [{"op": "replace", "find": "Zebra", "replace": "Lion"}])
    changed = _changed(src, out)
    assert changed == {"ppt/slides/slide1.xml"}, changed
    assert any(k.startswith("ppt/charts/") for k in _members(out)), "the chart is still there, byte-equal"


def test_set_text_gives_a_shape_new_words_in_its_first_runs_look(deck, tmp_path):
    from pptx import Presentation

    out = tmp_path / "t.pptx"
    lines = edit_pptx(deck, out, [
        {"op": "set_text", "slide": 3, "shape": "title", "text": "New schedule\nSecond line"},
        {"op": "set_text", "slide": 2, "expect": "Revenue  grew 12%", "text": "Revenue grew 15%"},
    ])
    assert lines == ["set the words of 'Title 1' on slide 3 to \"New schedule Second line\"",
                     "set the words of 'TextBox 3' on slide 2 to \"Revenue grew 15%\""]
    prs = Presentation(str(out))
    paras = prs.slides[2].shapes.title.text_frame.paragraphs
    assert [p.text for p in paras] == ["New schedule", "Second line"]
    assert all(p.runs[0].font.size.pt == 40 for p in paras), "each line wears the first run's look"
    assert _changed(deck, out) == {_slide_member(deck, 2), _slide_member(deck, 3)}


@pytest.mark.parametrize(
    ("op", "says"),
    [
        ({"op": "set_text", "slide": 4, "shape": "Link box", "text": "x"}, "holds a link"),
        ({"op": "set_text", "slide": 4, "shape": "Footer box", "text": "x"}, "PowerPoint fills in"),
        ({"op": "set_text", "slide": 3, "shape": "Nope", "text": "x"}, "has no shape named 'Nope'"),
        ({"op": "set_text", "slide": 3, "text": "x"}, "needs `shape`"),
        ({"op": "set_cell", "slide": 4, "row": 1, "column": 2, "value": "x"}, "covered by a merged cell"),
        ({"op": "set_cell", "slide": 3, "table": 2, "row": 1, "column": 1, "value": "x"}, "no table 2 on slide 3"),
        ({"op": "set_notes", "slide": 1, "text": "x"}, "has no speaker notes yet"),
        ({"op": "move_slide", "slide": 1}, "unknown op"),
        ({"op": "replace", "find": "Schedule", "replace": "x", "count": 0}, "`count` must be 1 or more"),
        ({"op": "replace", "find": "Schedule", "replace": "x", "count": "-2"}, r"or \"all\" \(it was -2\)"),
    ],
)
def test_what_it_cannot_change_safely_is_refused_in_words(deck, tmp_path, op, says):
    out = tmp_path / "r.pptx"
    with pytest.raises(PptxEditError, match=says):
        edit_pptx(deck, out, [op])
    assert not out.exists()


def test_set_cell_and_set_notes_change_only_their_own_part(deck, tmp_path):
    from pptx import Presentation

    out = tmp_path / "c.pptx"
    edit_pptx(deck, out, [{"op": "set_cell", "slide": 3, "row": 2, "column": 2, "value": "March 10"}])
    assert Presentation(str(out)).slides[2].shapes[2].table.cell(1, 1).text == "March 10"
    assert _changed(deck, out) == {_slide_member(deck, 3)}
    notes = tmp_path / "n.pptx"
    edit_pptx(deck, notes, [{"op": "set_notes", "slide": 3, "text": "Bring the plan"}])
    assert Presentation(str(notes)).slides[2].notes_slide.notes_text_frame.text == "Bring the plan"
    assert _changed(deck, notes) == {_slide_member(deck, 3, notes=True)}, "the slide itself is untouched"


def test_replace_changes_words_inside_a_link_a_merged_cell_and_beside_a_field(deck, tmp_path):
    """The Handbook's "Words with a link, and merged cells": a replace changes
    the words it finds inside a link (the link stays), inside a merged cell
    (the merge stays) and beside a field PowerPoint fills in (the field
    stays); set_cell reaches a merged cell through its first cell. New words
    for a whole shape holding a link or a field are refused
    (``test_what_it_cannot_change_safely_is_refused_in_words``)."""
    from pptx import Presentation

    out = tmp_path / "links.pptx"
    lines = edit_pptx(deck, out, [
        {"op": "replace", "slide": 4, "find": "Read more", "replace": "Read on"},
        {"op": "replace", "slide": 4, "find": "Merged", "replace": "Joined"},
        {"op": "replace", "slide": 4, "find": "Printed", "replace": "Made"},
    ])
    assert lines == ['replaced "Read more" with "Read on" (1×: slide 4)',
                     'replaced "Merged" with "Joined" (1×: slide 4)',
                     'replaced "Printed" with "Made" (1×: slide 4)']
    s4 = Presentation(str(out)).slides[3]
    shapes = {sh.name: sh for sh in s4.shapes}
    (link_run,) = shapes["Link box"].text_frame.paragraphs[0].runs
    assert link_run.text == "Read on" and link_run.hyperlink.address == "https://example.com/more"
    (table,) = [sh.table for sh in s4.shapes if sh.has_table]
    assert table.cell(0, 0).text == "Joined" and table.cell(0, 0).is_merge_origin and table.cell(0, 1).is_spanned
    footer = shapes["Footer box"].text_frame
    assert footer.text.startswith("Made ") and len(list(footer._txBody.iter(P._FLD))) == 1, "the field stays"
    cell = tmp_path / "cell.pptx"
    assert edit_pptx(deck, cell, [{"op": "set_cell", "slide": 4, "row": 1, "column": 1, "value": "First cell"}]) == [
        'set table 1, row 1, column 1 on slide 4 to "First cell"']
    (table,) = [sh.table for sh in Presentation(str(cell)).slides[3].shapes if sh.has_table]
    assert table.cell(0, 0).text == "First cell" and table.cell(0, 0).is_merge_origin
    assert _changed(deck, out) == _changed(deck, cell) == {_slide_member(deck, 4)}


def test_a_change_to_a_part_no_operation_meant_to_touch_writes_nothing(deck, tmp_path, monkeypatch):
    """The proof the look is kept is code, not care: if anything but the
    touched slides would differ (here a layout), nothing is written."""
    real = P._Edit.set_text

    def and_the_layout(self, *a, **k):
        out = real(self, *a, **k)
        self.prs.slide_layouts[0].name = "Changed unasked"
        return out

    monkeypatch.setattr(P._Edit, "set_text", and_the_layout)
    out = tmp_path / "l.pptx"
    with pytest.raises(PptxEditError, match="which no operation meant to change"):
        edit_pptx(deck, out, [{"op": "set_text", "slide": 3, "shape": "title", "text": "x"}])
    assert not out.exists()


def test_a_slide_changed_by_no_operation_is_never_written(deck, tmp_path, monkeypatch):
    real = P._Edit.replace

    def and_slide_one(self, *a, **k):
        out = real(self, *a, **k)
        self.slides[0].shapes.title.text_frame.paragraphs[0].runs[0].text = "Changed unasked"
        return out

    monkeypatch.setattr(P._Edit, "replace", and_slide_one)
    out = tmp_path / "s.pptx"
    with pytest.raises(PptxEditError, match="which no operation meant to change"):
        edit_pptx(deck, out, [{"op": "replace", "slide": 3, "find": "Schedule", "replace": "Plan"}])
    assert not out.exists()


@pytest.mark.parametrize(("member", "how", "says"), [("ppt/theme/", "copied", "its theme"),
                                                     ("ppt/media/", "copied", "a picture, video or sound in it"),
                                                     ("ppt/slides/slide3.xml", "written anew", "one of its slides")])
def test_the_written_file_is_read_back_before_it_takes_the_place(deck, tmp_path, monkeypatch, member, how, says):
    """A written member that is not what was meant stops the write: one the
    edit did not change (copied from the original a piece at a time, a
    picture included) and the slide it changed alike."""
    if how == "copied":
        real_copy = P._copy_member

        def wrong_copy(src, info, out, zi):
            if info.filename.startswith(member):
                out.writestr(zi, src.read(info) + b" ")
            else:
                real_copy(src, info, out, zi)

        monkeypatch.setattr(P, "_copy_member", wrong_copy)
    else:
        real = zipfile.ZipFile.writestr

        def wrong(self, zinfo, data, *a, **k):
            if str(getattr(zinfo, "filename", zinfo)) == member:
                data = bytes(data) + b" "
            return real(self, zinfo, data, *a, **k)

        monkeypatch.setattr(zipfile.ZipFile, "writestr", wrong)
    before = deck.read_bytes()
    # H-31: in plain words, never the name inside the file.
    with pytest.raises(PptxEditError, match=f"differed in {says} — nothing was saved"):
        edit_pptx(deck, deck, [{"op": "replace", "find": "Schedule", "replace": "Plan"}])
    assert deck.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if ".tmp-" in p.name]


# ------------------------------------------- a big deck: one copy, a limit --


def _video_deck(path: Path, size: int) -> Path:
    import os

    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[6])
    s.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Hello words"
    s.shapes.add_movie(io.BytesIO(os.urandom(size)), Inches(1), Inches(2), Inches(3), Inches(2),
                       mime_type="video/mp4")
    prs.save(str(path))
    return path


def test_one_edit_holds_about_one_copy_of_a_big_deck(tmp_path):
    """Review finding (should): one call held about six copies of a deck
    (the file, every member unpacked, python-pptx's load, every written
    member read back at once, and a second full load), so a deck with a video
    cost several times its size. The file is now the one copy: a 16 MB video
    adds under 2x its size to the call's peak (it was 7.5x; 4.5x with only
    the first load freed), and comes through byte for byte."""
    import tracemalloc

    mb = 1024 * 1024
    video = 16 * mb
    src = _video_deck(tmp_path / "Big.pptx", video)
    out = tmp_path / "Big (edited).pptx"
    started = not tracemalloc.is_tracing()
    if started:
        tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        assert edit_pptx(src, out, [{"op": "replace", "find": "Hello", "replace": "Hi"}]) == [
            'replaced "Hello" with "Hi" (1×: slide 1)']
        peak = tracemalloc.get_traced_memory()[1] - base
    finally:
        if started:
            tracemalloc.stop()
    assert peak < 2 * video, f"one edit peaked at {peak / mb:.1f} MB for a deck holding a {video // mb} MB video"
    assert _changed(src, out) == {"ppt/slides/slide1.xml"}, "the video is byte-equal"


def test_the_size_limit_is_the_readers_whole_file_limit_said_in_megabytes():
    from iron_jarvis.documents.readers import _MAX_BYTES

    assert P.MAX_BYTES == _MAX_BYTES == 100 * 1024 * 1024
    assert P._size(P.MAX_BYTES) == "100 MB" and P._size(3 * 1024) == "3 KB"


def test_a_deck_over_the_size_limit_is_refused_before_any_of_it_is_read(deck, tmp_path, monkeypatch):
    """Refused from its size alone: no byte of it is read, nothing is written."""
    from iron_jarvis.documents import readers

    monkeypatch.setattr(P, "MAX_BYTES", deck.stat().st_size - 1)
    read: list[str] = []
    real = Path.read_bytes

    def spy(self):
        read.append(self.name)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", spy)
    monkeypatch.setattr(readers, "_guard_office_encrypted", lambda p: read.append(f"head of {p.name}"))
    out = tmp_path / "o.pptx"
    with pytest.raises(PptxEditError,
                       match=r"^Deck\.pptx is [\d,]+ bytes \(the limit is [\d,]+\), and a deck over \d+ KB is not edited "
                             r"here — nothing was changed$"):
        edit_pptx(deck, out, [{"op": "replace", "find": "Schedule", "replace": "Plan"}])
    assert read == [] and not out.exists()


def test_a_deck_that_unpacks_past_the_limit_is_refused_before_anything_is_unpacked(deck, tmp_path, monkeypatch):
    """A small file whose parts unpack past the limit (XML packs small, and a
    damaged or hostile file can claim anything) is refused from the zip's own
    list of sizes, before any member is unpacked."""
    with zipfile.ZipFile(deck) as z:
        unpacked = sum(i.file_size for i in z.infolist())
    on_disk = deck.stat().st_size
    assert unpacked > on_disk
    monkeypatch.setattr(P, "MAX_BYTES", on_disk)  # the file passes; its parts do not

    def no_unpacking(self, *a, **k):
        raise AssertionError("a member was unpacked")

    monkeypatch.setattr(zipfile.ZipFile, "open", no_unpacking)
    out = tmp_path / "o.pptx"
    with pytest.raises(PptxEditError, match=r"^Deck\.pptx holds \d+ KB once unpacked, and a deck over \d+ KB "
                                            r"is not edited here — nothing was changed$"):
        edit_pptx(deck, out, [{"op": "replace", "find": "Schedule", "replace": "Plan"}])
    assert not out.exists()


def _rewrite(src: Path, dst: Path, change) -> Path:
    """*src* rewritten member by member: ``change(name, data)`` gives the new
    name and bytes."""
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as out:
        for info in z.infolist():
            name, data = change(info.filename, z.read(info))
            out.writestr(name, data)
    return dst


def test_a_deck_whose_slide_is_not_named_as_xml_is_refused_not_emptied(tmp_path):
    """The edit opens the deck with every member not named .xml or .rels
    emptied (python-pptx never reads a picture or a video). That fails closed:
    a slide stored under another name opens in python-pptx, but is emptied
    here, so the deck does not open and nothing is written."""
    from pptx import Presentation

    def rename(name: str, data: bytes) -> "tuple[str, bytes]":
        data = data.replace(b"slides/slide1.xml", b"slides/slide1.dat")
        name = name.replace("slides/slide1.xml", "slides/slide1.dat")
        return name.replace("_rels/slide1.xml.rels", "_rels/slide1.dat.rels"), data

    odd = _rewrite(_moved_deck(tmp_path / "Moved.pptx"), tmp_path / "Odd.pptx", rename)
    assert "ppt/slides/slide1.dat" in _names(odd)
    assert [s.shapes[0].text_frame.text for s in Presentation(str(odd)).slides][1] == "Words of A", (
        "python-pptx opens it as it is")
    out = tmp_path / "o.pptx"
    with pytest.raises(PptxEditError, match="is damaged, or is not a PowerPoint deck this can open"):
        edit_pptx(odd, out, [{"op": "replace", "find": "Words of B", "replace": "x"}])
    assert not out.exists()


def test_a_damaged_picture_is_named_and_nothing_is_written(deck, tmp_path):
    """A picture is unpacked first when it is copied: damaged, it is named,
    and the deck is not written over."""
    import struct

    with zipfile.ZipFile(deck) as z:
        (pic,) = [i for i in z.infolist() if i.filename.startswith("ppt/media/")]
    raw = bytearray(deck.read_bytes())
    name_len, extra_len = struct.unpack("<HH", raw[pic.header_offset + 26: pic.header_offset + 30])
    start = pic.header_offset + 30 + name_len + extra_len
    for k in range(start + 2, start + pic.compress_size - 2):
        raw[k] ^= 0xFF
    deck.write_bytes(bytes(raw))
    before = deck.read_bytes()
    with pytest.raises(PptxEditError, match="is damaged in a picture, video or sound in it, so it could not be copied"):
        edit_pptx(deck, deck, [{"op": "replace", "find": "Schedule", "replace": "Plan"}])
    assert deck.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if ".tmp-" in p.name]


def test_a_change_to_a_slides_links_or_its_parts_writes_nothing(deck, tmp_path, monkeypatch):
    """Review note: the two guards no operation reaches today, reached. A
    slide's link list lives in a member of its own that the write copies
    from the original, so a link an operation added would be lost; a part
    added (or dropped) would be missing from the copy. Each writes nothing."""
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT

    real = P._Edit.replace
    how = {"do": None}

    def and_more(self, *a, **k):
        out = real(self, *a, **k)
        how["do"](self.slides[2].part)
        return out

    monkeypatch.setattr(P._Edit, "replace", and_more)
    out = tmp_path / "o.pptx"
    how["do"] = lambda part: part.relate_to("https://example.com/new", RT.HYPERLINK, is_external=True)
    with pytest.raises(PptxEditError, match="would alter the links of one of its slides"):
        edit_pptx(deck, out, [{"op": "replace", "slide": 3, "find": "Schedule", "replace": "Plan"}])
    assert not out.exists()
    from PIL import Image

    other = io.BytesIO()
    Image.new("RGB", (5, 5), (10, 200, 30)).save(other, format="PNG")
    how["do"] = lambda part: part.get_or_add_image_part(io.BytesIO(other.getvalue()))
    with pytest.raises(PptxEditError, match="would add a piece to the deck or take one away"):
        edit_pptx(deck, out, [{"op": "replace", "slide": 3, "find": "Schedule", "replace": "Plan"}])
    assert not out.exists()


# ------------------------------------- slide files not numbered as shown --


_PML = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _shown_members(path: Path) -> "list[str]":
    """The zip member of each slide in the order the deck SHOWS them, read
    with zipfile and lxml from the deck's own list of slides and its links
    (python-pptx's ``slides`` renames the parts, so it cannot say this)."""
    from lxml import etree

    with zipfile.ZipFile(path) as z:
        pres = etree.fromstring(z.read("ppt/presentation.xml"))
        rels = etree.fromstring(z.read("ppt/_rels/presentation.xml.rels"))
    target = {rel.get("Id"): rel.get("Target") for rel in rels}
    return ["ppt/" + target[s.get(f"{_REL}id")] for s in pres.iter(f"{_PML}sldId")]


def _notes_member(path: Path, slide_member: str) -> str:
    import posixpath

    from lxml import etree

    folder, name = posixpath.split(slide_member)
    with zipfile.ZipFile(path) as z:
        rels = etree.fromstring(z.read(f"{folder}/_rels/{name}.rels"))
    (target,) = [r.get("Target") for r in rels if r.get("Type", "").endswith("/notesSlide")]
    return posixpath.normpath(posixpath.join(folder, target))


def _words_shown(path: Path) -> "list[tuple[list[str], str | None, int]]":
    """Each slide as the deck shows it: its words (shapes, then table cells),
    its notes' words (None: no notes) and how many pictures it holds."""
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE_TYPE

    out = []
    for s in Presentation(str(path)).slides:
        words = [sh.text_frame.text for sh in s.shapes if sh.has_text_frame]
        words += [c.text for sh in s.shapes if sh.has_table for row in sh.table.rows for c in row.cells]
        notes = s.notes_slide.notes_text_frame.text if s.has_notes_slide else None
        out.append((words, notes, sum(1 for sh in s.shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE)))
    return out


def _moved_deck(path: Path) -> Path:
    """Three slides saved as slide1/2/3.xml with the THIRD shown first, as a
    program that moves a slide without renumbering its files leaves a deck:
    shown C (slide3.xml, a picture and notes), A (slide1.xml, a table), B."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    a = prs.slides.add_slide(prs.slide_layouts[6])
    a.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Words of A"
    a.shapes.add_table(1, 2, Inches(1), Inches(3), Inches(4), Inches(1)).table.cell(0, 0).text = "Cell of A"
    b = prs.slides.add_slide(prs.slide_layouts[6])
    b.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Words of B"
    c = prs.slides.add_slide(prs.slide_layouts[6])
    c.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = "Words of C"
    c.shapes.add_picture(io.BytesIO(_png()), Inches(1), Inches(3), Inches(1), Inches(1))
    c.notes_slide.notes_text_frame.text = "Notes of C"
    lst = prs.part._element.sldIdLst
    third = lst.sldId_lst[2]
    lst.remove(third)
    lst.insert(0, third)
    prs.save(str(path))  # never prs.slides after the move: it would renumber the files
    return path


def test_a_deck_whose_slide_files_are_not_numbered_as_shown_changes_the_slide_shown(tmp_path):
    """Review finding (blocking): python-pptx's ``prs.slides`` renames each
    slide part to its place, so slide3.xml, shown first, was written back as
    slide1.xml, over another slide, and the edit said slide 1 changed. Every
    kind of operation now lands on the slide SHOWN at its number, under the
    file it was read from, and every other member stays byte-equal."""
    src = _moved_deck(tmp_path / "Moved.pptx")
    shown = _shown_members(src)
    assert shown == ["ppt/slides/slide3.xml", "ppt/slides/slide1.xml", "ppt/slides/slide2.xml"], shown
    before = _words_shown(src)
    assert before[0] == (["Words of C"], "Notes of C", 1)
    out = tmp_path / "Moved (edited).pptx"
    lines = edit_pptx(src, out, [
        {"op": "replace", "slide": 1, "find": "Words of C", "replace": "C changed"},
        {"op": "set_cell", "slide": 2, "row": 1, "column": 1, "value": "Cell changed"},
        {"op": "set_notes", "slide": 1, "text": "Notes changed"},
    ])
    assert lines[0] == 'replaced "Words of C" with "C changed" (1×: slide 1)'
    notes = _notes_member(src, "ppt/slides/slide3.xml")
    assert _changed(src, out) == {"ppt/slides/slide3.xml", "ppt/slides/slide1.xml", notes}, (
        "each change under the file it was read from; slide2.xml (shown third) and every other member byte-equal")
    assert _shown_members(out) == shown
    assert _words_shown(out) == [(["C changed"], "Notes changed", 1),
                                 (["Words of A", "Cell changed", ""], None, 0),
                                 before[2]]
    named = tmp_path / "Named.pptx"
    edit_pptx(src, named, [{"op": "set_text", "slide": 3, "expect": "Words of B", "text": "B changed"}])
    assert _changed(src, named) == {"ppt/slides/slide2.xml"}
    assert _words_shown(named) == [*before[:2], (["B changed"], None, 0)]


def test_a_deck_whose_slide_files_skip_a_number_edits_normally(tmp_path):
    """A slide removed by a program that does not renumber leaves slide1.xml
    and slide3.xml: the edit goes ahead (it was refused as "add or remove a
    part"), and only slide3.xml is written anew."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    for i in range(3):
        prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_textbox(
            Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = f"Words {i + 1}"
    lst = prs.part._element.sldIdLst
    middle = lst.sldId_lst[1]
    lst.remove(middle)
    prs.part.drop_rel(middle.rId)
    gap = tmp_path / "Gap.pptx"
    prs.save(str(gap))
    assert _shown_members(gap) == ["ppt/slides/slide1.xml", "ppt/slides/slide3.xml"]
    out = tmp_path / "g.pptx"
    lines = edit_pptx(gap, out, [{"op": "replace", "slide": 2, "find": "Words 3", "replace": "Changed"}])
    assert lines == ['replaced "Words 3" with "Changed" (1×: slide 2)']
    assert _changed(gap, out) == {"ppt/slides/slide3.xml"}
    assert [w for w, _n, _p in _words_shown(out)] == [["Words 1"], ["Changed"]]


def test_a_slide_file_renamed_while_editing_writes_nothing(tmp_path, monkeypatch):
    """A part whose name changed while the edit ran (``prs.slides`` renames
    every slide part to its place) is refused: nothing is written."""
    src = _moved_deck(tmp_path / "Moved.pptx")
    real = P._Edit.replace

    def and_renumber(self, *a, **k):
        out = real(self, *a, **k)
        list(self.prs.slides)
        return out

    monkeypatch.setattr(P._Edit, "replace", and_renumber)
    out = tmp_path / "r.pptx"
    with pytest.raises(PptxEditError, match="would move one of its slides inside the file"):
        edit_pptx(src, out, [{"op": "replace", "slide": 1, "find": "Words of C", "replace": "x"}])
    assert not out.exists()


def test_the_read_back_refuses_a_change_written_under_another_slides_file(deck, tmp_path, monkeypatch):
    """The read-back walks the WRITTEN deck's own list of slides and links,
    not the names the write used: a changed slide put under another slide's
    file name stops the write, and the deck keeps its bytes."""
    real = P._changed_parts

    def under_another_name(*a, **k):
        return {name.replace("slides/slide3.xml", "slides/slide1.xml"): body
                for name, body in real(*a, **k).items()}

    monkeypatch.setattr(P, "_changed_parts", under_another_name)
    before = deck.read_bytes()
    with pytest.raises(PptxEditError, match="would not show slide 1 as changed"):
        edit_pptx(deck, deck, [{"op": "replace", "slide": 3, "find": "Schedule", "replace": "Plan"}])
    assert deck.read_bytes() == before
    assert not [p for p in tmp_path.iterdir() if ".tmp-" in p.name]


@pytest.mark.parametrize(("body", "says"), [(b"not a deck", "is not a PowerPoint deck"),
                                            (bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 64, "protected by a password")])
def test_a_file_that_is_not_an_open_deck_is_refused(tmp_path, body, says):
    f = tmp_path / "Bad.pptx"
    f.write_bytes(body)
    with pytest.raises(PptxEditError, match=says):
        edit_pptx(f, tmp_path / "o.pptx", [{"op": "replace", "find": "a", "replace": "b"}])


# ------------------------------------------------------------- the tool ----


def _ctx(platform, workspace: Path) -> ToolContext:
    workspace.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=workspace, session_id="chat", agent_run_id="deck-r1",
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )


def _tool():
    from iron_jarvis.documents.tools import document_tools

    return next(t for t in document_tools() if t.name == "pptx_edit")


async def test_the_tool_saves_an_edited_copy_says_where_and_undo_removes_it(platform, tmp_path):
    ws = tmp_path / "ws"
    (tmp_path / "uploads").mkdir()
    src = _deck(tmp_path / "uploads" / "Deck.pptx")
    ctx, tool = _ctx(platform, ws), _tool()
    args = {"path": str(src), "operations": [{"op": "replace", "slide": 3, "find": "March 3, 2026", "replace": "March 10, 2026"}]}
    undo = await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert res.ok is True, res.error
    out = ws / "Deck (edited).pptx"
    assert res.data["abs_path"] == str(out.resolve()) and Path(res.data["abs_path"]).is_absolute()
    assert f"Saved to: {out.resolve()}" in res.output and "theme, layouts, master and pictures are unchanged" in res.output
    assert res.created_paths == [str(out.resolve())]
    assert _changed(src, out) == {_slide_member(src, 3)}
    back = await tool.revert(undo, ctx)
    assert back.ok is True and not out.exists(), "Undo takes the new copy away"


async def test_in_place_only_in_the_chats_folder_and_undo_puts_the_bytes_back(platform, tmp_path):
    ws = tmp_path / "ws"
    ctx, tool = _ctx(platform, ws), _tool()
    outside = _deck(tmp_path / "Outside.pptx")
    res = await tool.execute({"path": str(outside), "in_place": True,
                              "operations": [{"op": "replace", "find": "Schedule", "replace": "Plan"}]}, ctx)
    assert res.ok is False and "already in this conversation's folder" in res.error
    inside = _deck(ws / "Deck.pptx")
    before = inside.read_bytes()
    args = {"path": "Deck.pptx", "in_place": True, "operations": [{"op": "replace", "find": "Schedule", "replace": "Plan"}]}
    undo = await tool.capture_undo(args, ctx)
    res = await tool.execute(args, ctx)
    assert res.ok is True, res.error
    assert res.created_paths is None, "it already existed: nothing was created"
    assert inside.read_bytes() != before
    back = await tool.revert(undo, ctx)
    assert back.ok is True and inside.read_bytes() == before, "Undo puts back the exact bytes"


@pytest.mark.parametrize(("name", "says"), [("Old.ppt", "convert it to .pptx first"),
                                            ("Open.odp", "convert it to .pptx first"),
                                            ("Macro.pptm", "not changed here"),
                                            ("Template.potx", "not changed here"),
                                            ("Show.ppsx", "a slide show is not changed here"),
                                            ("Notes.docx", "only a PowerPoint deck saved as .pptx is changed here")])
async def test_other_files_are_refused_with_the_way_forward(platform, tmp_path, name, says):
    ws = tmp_path / "ws"
    ctx, tool = _ctx(platform, ws), _tool()
    (ws / name).write_bytes(b"x")
    res = await tool.execute({"path": name, "operations": [{"op": "replace", "find": "a", "replace": "b"}]}, ctx)
    assert res.ok is False and says in res.error


def _note(path: Path) -> Path:
    import docx

    doc = docx.Document()
    doc.add_paragraph("Meeting on March 3")
    doc.save(str(path))
    return path


#: The two editors of a saved file, each with a file it edits and an operation
#: that would change it.
_EDITORS = {
    "pptx_edit": (_deck, "Deck.pptx", [{"op": "replace", "find": "Schedule", "replace": "Plan"}]),
    "docx_edit": (_note, "Note.docx", [{"op": "replace", "find": "March 3", "replace": "March 10"}]),
}


@pytest.mark.parametrize("name", sorted(_EDITORS))
async def test_a_file_jarvis_may_not_read_is_refused_and_nothing_is_written(platform, tmp_path, monkeypatch, name):
    """Review finding (should): the tool reads its source from anywhere, and
    its read gate (``fs_read_ok``) is the one check that keeps a deck in a
    protected folder, or in a folder outside the ones Jarvis may read, from
    being opened and copied into the chat's folder. The REAL policy refuses
    here (nothing stands in for it): a protected folder, and a folder outside
    the folders Jarvis may read, in copy mode; the chat's own folder outside
    them, in place. Each call goes through the tool's Undo hook first, as the
    registry runs it. ``docx_edit``, the twin editor, keeps the same gate."""
    from iron_jarvis.core import fs_policy
    from iron_jarvis.documents.tools import document_tools

    make, file, ops = _EDITORS[name]
    tool = next(t for t in document_tools() if t.name == name)
    ws = tmp_path / "ws"
    ctx = _ctx(platform, ws)

    async def call(args):
        await tool.capture_undo(args, ctx)
        return await tool.execute(args, ctx)

    for folder in ("Locked", "Private", "Shared"):
        (tmp_path / folder).mkdir()
    # A protected folder, in copy mode.
    locked = make(tmp_path / "Locked" / file)
    fs_policy.register_protected_root(tmp_path / "Locked")
    was = locked.read_bytes()
    res = await call({"path": str(locked), "operations": ops})
    assert res.ok is False and res.error == "path is a protected secrets/key directory and is not readable", res.error
    assert list(ws.iterdir()) == [] and locked.read_bytes() == was

    # A folder outside the ones Jarvis may read, in copy mode.
    private = make(tmp_path / "Private" / file)
    was = private.read_bytes()
    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", f"{tmp_path / 'Shared'},{ws}")
    res = await call({"path": str(private), "operations": ops})
    assert res.ok is False and res.error == fs_policy.READ_REFUSAL_INSTALL, res.error
    assert list(ws.iterdir()) == [] and private.read_bytes() == was

    # In place: the chat's own folder is not one Jarvis may read.
    inside = make(ws / file)
    here = inside.read_bytes()
    monkeypatch.setenv("IRONJARVIS_FS_ALLOWLIST", str(tmp_path / "Shared"))
    res = await call({"path": file, "in_place": True, "operations": ops})
    assert res.ok is False and res.error == fs_policy.READ_REFUSAL_INSTALL, res.error
    assert [p.name for p in ws.iterdir()] == [file] and inside.read_bytes() == here

    # The same calls with the folders readable go ahead: the folder is what
    # refused them, not the file.
    monkeypatch.delenv("IRONJARVIS_FS_ALLOWLIST")
    copy = await call({"path": str(private), "operations": ops})
    assert copy.ok is True, copy.error
    assert private.read_bytes() == was and Path(copy.data["abs_path"]).parent == ws.resolve()
    again = await call({"path": file, "in_place": True, "operations": ops})
    assert again.ok is True and inside.read_bytes() != here, again.error


async def test_a_deck_open_in_powerpoint_is_never_written_under_it(platform, tmp_path, monkeypatch):
    from iron_jarvis.documents import office_live

    ws = tmp_path / "ws"
    ctx, tool = _ctx(platform, ws), _tool()
    deck = _deck(ws / "Deck.pptx")
    (ws / "~$Deck.pptx").write_bytes(b"owner")
    monkeypatch.setenv(office_live.SEEN_ENV, "powerpoint")
    before = deck.read_bytes()
    ops = [{"op": "replace", "find": "Schedule", "replace": "Plan"}]
    res = await tool.execute({"path": "Deck.pptx", "in_place": True, "operations": ops}, ctx)
    assert res.ok is False and "open in PowerPoint" in res.error and "slides_live_edit" in res.error
    assert deck.read_bytes() == before
    copy = await tool.execute({"path": "Deck.pptx", "operations": ops}, ctx)
    assert copy.ok is True and "made from the file as last saved" in copy.output
    # The copy's own name open in PowerPoint (the copy made above, say): not
    # written over under it, and said so.
    made = ws / "Deck (edited).pptx"
    was = made.read_bytes()
    (ws / "~$Deck (edited).pptx").write_bytes(b"owner")
    # H-31: a copy NAMED on purpose (an unnamed one gets a name of its own).
    again = await tool.execute({"path": "Deck.pptx", "output": made.name, "operations": ops}, ctx)
    assert again.ok is False and "Deck (edited).pptx is open in PowerPoint" in again.error, again.error
    assert made.read_bytes() == was
    (ws / "~$Deck (edited).pptx").unlink()
    monkeypatch.setenv(office_live.SEEN_ENV, "word")
    assert office_live.deck_has_open(deck) is False, "PowerPoint not running: an owner file left behind does not count"
    monkeypatch.setenv(office_live.SEEN_ENV, "powerpoint")
    (ws / "~$Deck.pptx").unlink()
    assert office_live.deck_has_open(deck) is False, "no owner file: not open"


async def test_powerpoint_is_looked_for_now_and_only_beside_an_owner_file(platform, tmp_path, monkeypatch):
    """Review 4 (should): on the user's PC ``IRONJARVIS_OFFICE_SEEN`` is not
    set, so PowerPoint looked for NOW (``apps_running``) is all that decides
    whether a deck is open in it. The twin of Word's
    ``test_word_is_looked_for_now_and_only_beside_an_owner_file``: the
    background answer (``slides_seen``) can be seconds old and never decides;
    with no owner file no process listing runs at all; an owner file a closed
    PowerPoint left behind does not count, Word running or not. Then the tool
    through that same path, each of its three uses of ``deck_has_open``: the
    deck itself refused, a copy made from the deck as last saved and said so,
    a copy never written over its own name open in PowerPoint; and once
    PowerPoint has closed, the deck itself changed."""
    from iron_jarvis.documents import office_live as L

    monkeypatch.delenv(L.SEEN_ENV, raising=False)
    monkeypatch.setattr(L, "slides_seen", lambda: False)  # the old background answer
    looked: list[int] = []
    running = {"excel": False, "word": False, "powerpoint": True}
    monkeypatch.setattr(L, "apps_running", lambda: looked.append(1) or dict(running))
    ws = tmp_path / "ws"
    ctx, tool = _ctx(platform, ws), _tool()
    deck = _deck(ws / "Deck.pptx")
    assert L.deck_has_open(deck) is False and looked == [], "no owner file: nothing is looked up"
    (ws / "~$Deck.pptx").write_bytes(b"\x05owner")
    assert L.deck_has_open(deck) is True and looked == [1], "PowerPoint is looked for now, once"
    running.update(powerpoint=False, word=True)
    assert L.deck_has_open(deck) is False, "an owner file a closed PowerPoint left behind does not count"
    running.update(powerpoint=True, word=False)

    before = deck.read_bytes()
    ops = [{"op": "replace", "find": "Schedule", "replace": "Plan"}]
    looked.clear()
    res = await tool.execute({"path": "Deck.pptx", "in_place": True, "operations": ops}, ctx)
    assert res.ok is False and "Deck.pptx is open in PowerPoint" in res.error, res.error
    assert deck.read_bytes() == before and looked, "refused by PowerPoint looked for now"
    copy = await tool.execute({"path": "Deck.pptx", "operations": ops}, ctx)
    assert copy.ok is True and "made from the file as last saved" in copy.output, copy.error
    made = ws / "Deck (edited).pptx"
    was = made.read_bytes()
    (ws / "~$Deck (edited).pptx").write_bytes(b"\x05owner")
    again = await tool.execute({"path": "Deck.pptx", "output": made.name, "operations": ops}, ctx)
    assert again.ok is False and "Deck (edited).pptx is open in PowerPoint" in again.error, again.error
    assert made.read_bytes() == was
    running.update(powerpoint=False)
    done = await tool.execute({"path": "Deck.pptx", "in_place": True, "operations": ops}, ctx)
    assert done.ok is True and deck.read_bytes() != before, done.error
    assert "made from the file as last saved" not in done.output


def _named_deck(path: Path, name: str, words: str) -> Path:
    """One blank slide with one text box called *name* holding *words*."""
    from pptx import Presentation
    from pptx.util import Inches

    prs = Presentation()
    box = prs.slides.add_slide(prs.slide_layouts[6]).shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1))
    box.name = name
    box.text_frame.text = words
    prs.save(str(path))
    return path


def _box_words(path: Path) -> str:
    from pptx import Presentation

    return Presentation(str(path)).slides[0].shapes[0].text_frame.text


async def test_a_figure_link_a_model_wrote_goes_into_the_deck_as_its_words(platform, tmp_path, monkeypatch):
    """Review 4 (note): the 30-c rule, a document Iron Jarvis writes keeps no
    figure link in it. What a ``pptx_edit`` operation WRITES (``replace``,
    ``text``, ``value``, and ``set_notes``' ``text``) is cleaned of a link a
    model put there, on the worker thread; what it FINDS or names (``find``,
    ``expect``, ``shape``) is left as it is, since it must match the deck."""
    from pptx import Presentation

    from iron_jarvis.documents import doc_links

    calls: list[str] = []
    on_loop: list[str] = []
    real = doc_links.clean

    def watched(value):
        calls.append("clean")
        try:
            asyncio.get_running_loop()
            on_loop.append("clean")
        except RuntimeError:
            pass
        return real(value)

    monkeypatch.setattr(doc_links, "clean", watched)
    link = "[48,210](#source/src_0a1b2c3d)"
    ws = tmp_path / "ws"
    ctx, tool = _ctx(platform, ws), _tool()
    _deck(ws / "Deck.pptx")
    res = await tool.execute({"path": "Deck.pptx", "operations": [
        {"op": "replace", "find": "Schedule", "replace": f"Plan {link}"},
        {"op": "set_text", "slide": 1, "shape": "title", "text": f"Review of {link}"},
        {"op": "set_cell", "slide": 3, "row": 2, "column": 2, "value": link},
        {"op": "set_notes", "slide": 3, "text": f"Bring {link}"},
    ]}, ctx)
    assert res.ok is True, res.error
    out = Path(res.data["abs_path"])
    prs = Presentation(str(out))
    assert prs.slides[2].shapes.title.text_frame.text == "Plan 48,210"
    assert prs.slides[0].shapes.title.text_frame.text == "Review of 48,210"
    assert prs.slides[2].shapes[2].table.cell(1, 1).text == "48,210"
    assert prs.slides[2].notes_slide.notes_text_frame.text == "Bring 48,210"
    assert not [n for n, b in _members(out).items() if b"#source/" in b], "no figure link anywhere in the deck"
    assert "#source/" not in res.output, "the reply names the words written"
    assert calls and on_loop == [], "cleaned, and never on the daemon's loop"

    # What an operation finds or names keeps its link: it must match the deck.
    for op, made in (
        ({"op": "replace", "find": link, "replace": "48,210"}, "Total 48,210"),
        ({"op": "set_text", "slide": 1, "expect": f"Total {link}", "text": "Done"}, "Done"),
        ({"op": "set_text", "slide": 1, "shape": f"Box {link}", "text": "Done"}, "Done"),
    ):
        src = _named_deck(ws / "Linked.pptx", f"Box {link}", f"Total {link}")
        got = await tool.execute({"path": "Linked.pptx", "in_place": True, "operations": [op]}, ctx)
        assert got.ok is True, (op, got.error)
        assert _box_words(src) == made, op


async def test_a_file_changed_after_undo_was_taken_is_not_written(platform, tmp_path):
    """The check and the write are under the file's one lock, and they check
    the file is still what this call's Undo will put back."""
    ws = tmp_path / "ws"
    ctx, tool = _ctx(platform, ws), _tool()
    deck = _deck(ws / "Deck.pptx")
    args = {"path": "Deck.pptx", "in_place": True, "operations": [{"op": "replace", "find": "Schedule", "replace": "Plan"}]}
    assert await tool.capture_undo(args, ctx) is not None
    from pptx import Presentation

    prs = Presentation(str(deck))
    prs.slides[0].shapes.title.text = "The user's own change"
    prs.save(str(deck))
    theirs = deck.read_bytes()
    res = await tool.execute(args, ctx)
    assert res.ok is False and "changed while this change was being prepared" in res.error
    assert deck.read_bytes() == theirs, "the user's change is kept"
    again = {**args}
    assert await tool.capture_undo(again, ctx) is not None
    assert (await tool.execute(again, ctx)).ok is True, "a fresh call goes ahead"


async def test_a_file_over_the_size_limit_is_never_read_whole_for_undo_nor_written_over(platform, tmp_path,
                                                                                        monkeypatch):
    """Review finding (should), the rest of its kind: the call's Undo read the
    file it writes whole, and the check against it read it whole again. A
    file over the limit is neither read for Undo nor written over (the edit
    of a deck over the limit is refused, and so is a copy over one); one
    that shrank after Undo looked is refused as changed; the hash of a file
    under the limit is read a piece at a time."""
    from iron_jarvis.documents import office_tools as OT

    ws = tmp_path / "ws"
    ctx, tool = _ctx(platform, ws), _tool()
    deck = _deck(ws / "Deck.pptx")
    big = ws / "Big.pptx"
    big.write_bytes(b"x" * (deck.stat().st_size + 10))
    monkeypatch.setattr(P, "MAX_BYTES", deck.stat().st_size)
    read: list[str] = []
    real = Path.read_bytes

    def spy(self):
        read.append(self.name)
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", spy)
    ops = [{"op": "replace", "find": "Schedule", "replace": "Plan"}]
    args = {"path": "Deck.pptx", "output": "Big.pptx", "operations": ops}
    assert await tool.capture_undo(args, ctx) is None
    assert "Big.pptx" not in read, "Undo did not read the big file whole"
    res = await tool.execute(args, ctx)
    assert res.ok is False and res.error == (
        f"Big.pptx is {P._size_over(big.stat().st_size)}, and a deck over {P._size(P.MAX_BYTES)} is not edited here, "
        "so it was not written over and nothing was changed. Give the copy another name"), res.error
    assert big.read_bytes() == b"x" * (deck.stat().st_size + 10)
    read.clear()
    monkeypatch.setattr(P, "MAX_BYTES", deck.stat().st_size - 1)
    in_place = {"path": "Deck.pptx", "in_place": True, "operations": ops}
    before = real(deck)
    assert await tool.capture_undo(in_place, ctx) is None
    res = await tool.execute(in_place, ctx)
    assert res.ok is False and res.error == (
        f"Deck.pptx is {P._size_over(deck.stat().st_size)}, and a deck over {P._size(P.MAX_BYTES)} is not edited here "
        "— nothing was changed"), res.error
    assert read == [] and real(deck) == before, "never read whole, never written"
    # Over the limit when Undo looked, under it by the write: refused as changed.
    monkeypatch.setattr(P, "MAX_BYTES", deck.stat().st_size)
    args = {"path": "Deck.pptx", "output": "Big.pptx", "operations": ops}
    assert await tool.capture_undo(args, ctx) is None
    big.write_bytes(b"small")
    res = await tool.execute(args, ctx)
    assert res.ok is False and "changed while this change was being prepared" in res.error, res.error
    assert big.read_bytes() == b"small"
    import hashlib

    read.clear()
    assert OT._file_sha(deck) == hashlib.sha256(real(deck)).hexdigest() and read == []
    assert OT._file_sha(ws / "none.pptx") == ""


def test_a_pptx_edit_leaves_an_undo_row_the_chat_rail_can_join_to_the_file(tmp_path):
    from iron_jarvis.platform import build_platform
    from tests.test_office_tools import _assert_offerable, _chat_ctx, _chat_invoke, _rail_row

    platform = build_platform(str(tmp_path / "root"))
    ws = tmp_path / "Board deck"
    ctx = _chat_ctx(platform, ws)
    _deck(ws / "Deck.pptx")
    res = _chat_invoke(platform, ctx, "pptx_edit", {
        "path": "Deck.pptx", "operations": [{"op": "replace", "find": "Schedule", "replace": "Plan"}]})
    assert res.ok is True, res.error
    _assert_offerable(_rail_row(platform, "pptx_edit"), Path(res.data["abs_path"]), ws)


# ------------------------------------------------- every door docx_edit has --

#: Every list a file-changing Office tool must be in, and where it lives. The
#: KIND: wherever ``docx_edit`` is listed, ``pptx_edit`` is listed too (a tool
#: absent from one of these is unarmed, unrecorded, ungated or unworded
#: somewhere). Deliberately NOT here: ``agents/types._DOCUMENT_TOOLS`` (an
#: agent run gets ``pptx_edit`` from its task's words instead:
#: ``test_an_agent_run_asked_to_change_a_deck_gets_the_deck_editor``),
#: ``doc_links.WRITERS`` (figure links
#: beside a written file are 30-c's, for .docx and workbooks) and the canvas
#: arming (``docx_edit`` with ``scope_blocks``: the canvas opens no deck).
def _doors() -> "dict[str, object]":
    from iron_jarvis.agents import mission
    from iron_jarvis.agents.runtime import _WRITE_TIER
    from iron_jarvis.daemon import chat_turn
    from iron_jarvis.deliverables.scope import WRITE_ARGS
    from iron_jarvis.detections.ledger import FILE_WRITE_TOOLS
    from iron_jarvis.harness.folder_changes import JOURNALED_TOOLS
    from iron_jarvis.harness.step_target import KIND_OF
    from iron_jarvis.tools import apply_changes, autoselect, rehearsal, registry, script_values

    return {
        "agents/runtime._WRITE_TIER": _WRITE_TIER,
        "agents/mission._TOOL_WORDS": mission._TOOL_WORDS,
        "agents/mission._STEP_KIND": mission._STEP_KIND,
        "deliverables/scope.WRITE_ARGS": WRITE_ARGS,
        "chat_turn._DOC_WRITING_TOOLS": chat_turn._DOC_WRITING_TOOLS,
        "chat_turn._FILE_WRITING_TOOLS": chat_turn._FILE_WRITING_TOOLS,
        "chat_turn.STRICT_ASK_TOOLS": chat_turn.STRICT_ASK_TOOLS,
        "detections/ledger.FILE_WRITE_TOOLS": FILE_WRITE_TOOLS,
        "harness/folder_changes.JOURNALED_TOOLS": JOURNALED_TOOLS,
        "harness/step_target.KIND_OF": KIND_OF,
        "tools/apply_changes.BATCH_TOOLS": apply_changes.BATCH_TOOLS,
        "tools/apply_changes._VERBS": apply_changes._VERBS,
        "tools/autoselect.AUTO_SAFE_TOOLS": autoselect.AUTO_SAFE_TOOLS,
        "tools/autoselect._CHANGE_TOOLS": autoselect._CHANGE_TOOLS,
        "tools/autoselect._FIGURE_CARRIERS": autoselect._FIGURE_CARRIERS,
        "tools/rehearsal._CHANGES": rehearsal._CHANGES,
        "tools/registry._MUTATING_TOOLS": registry._MUTATING_TOOLS,
        "tools/script_values.FROM_SCRIPT_ARGS": script_values.FROM_SCRIPT_ARGS,
    }


def test_wherever_docx_edit_is_listed_pptx_edit_is_too():
    missing = [where for where, names in _doors().items() if "docx_edit" in names and "pptx_edit" not in names]
    assert missing == [], f"pptx_edit is missing from {missing}"
    assert all("docx_edit" in names for names in _doors().values()), "every door listed still lists docx_edit"


def test_an_agent_run_asked_to_change_a_deck_gets_the_deck_editor(platform):
    """Not on any agent's standing list (every builder step would carry its
    definition): a run whose TASK asks to change a deck gets it from the task's
    words, and a read-only agent never does."""
    from iron_jarvis.agents.runtime import arm_for_task
    from iron_jarvis.agents.types import get_agent_definition
    from iron_jarvis.core.models import AgentType

    task = "change the date on slide 3 of the quarterly deck to March 10"
    builder = list(get_agent_definition(AgentType.BUILDER).tools)
    assert "pptx_edit" not in builder
    assert "pptx_edit" in arm_for_task(platform, task, builder)
    reviewer = list(get_agent_definition(AgentType.REVIEWER).tools)
    assert "pptx_edit" not in arm_for_task(platform, task, reviewer), "a read-only agent never gains a writer"
    assert "pptx_edit" not in arm_for_task(platform, "summarize the quarterly deck", builder)


def test_it_is_registered_allowed_and_offered_by_the_attachment_line(platform):
    from iron_jarvis.documents.attachment_rag import change_verbs_wanted, live_verbs_for

    assert platform.registry.get("pptx_edit") is not None
    assert platform.config.permissions.get("pptx_edit") == "allow"
    verbs = live_verbs_for(".pptx")
    assert verbs.change_phrases[0] == "pptx_edit (changes the words and keeps the theme, layouts and pictures)"
    assert verbs.change.startswith("pptx_edit (changes the words"), "the attachment line names it first"
    assert verbs.change_tools[0] == "pptx_edit"
    assert "pptx_edit" in change_verbs_wanted(".pptx", "change the date on slide 3", attachments=["Deck.pptx"])
    assert change_verbs_wanted(".pptx", "why did you change the date on slide 3?", attachments=["Deck.pptx"]) == []


@pytest.mark.parametrize(
    ("text", "attachments", "armed"),
    [
        ("change the date on slide 3", ["Board deck.pptx"], True),
        ("replace Smith with Jones", ["Board deck.pptx"], True),
        ("change the date on slide 3 of the deck", None, True),
        ("update the title of my presentation", None, True),
        ("why did you change the date on slide 3?", ["Board deck.pptx"], False),
        ("summarize this", ["Board deck.pptx"], False),
        ("replace Smith with Jones", ["letter.docx"], False),
        ("replace Smith with Jones", None, False),
    ],
)
def test_a_change_to_a_deck_arms_the_deck_editor_and_a_question_arms_nothing(text, attachments, armed):
    from iron_jarvis.tools.autoselect import select_auto_tools

    got = select_auto_tools(text, attachments=attachments, cap=99)
    assert ("pptx_edit" in got) is armed, got
    if attachments and attachments[0].endswith(".pptx"):
        assert "docx_edit" not in got, "a deck never arms the Word editor"


def test_the_tool_runs_off_the_event_loop():
    """Every blocking step of execute is in ONE hop (asyncio.to_thread)."""
    import inspect

    from iron_jarvis.documents.office_tools import PptxEditTool

    src = inspect.getsource(PptxEditTool._execute)  # H-31: ``execute`` marks its failures
    assert "await asyncio.to_thread(_edit)" in src
    assert "edit_pptx(" in src.split("def _edit()")[1].split("try:")[0]


def test_capture_and_execute_share_one_arguments_object_through_the_registry(tmp_path):
    """The check against Undo's capture needs the registry to hand both the
    SAME arguments (the H-16 rule); a copy would make the check silent."""
    from iron_jarvis.platform import build_platform
    from tests.test_office_tools import _chat_ctx, _chat_invoke

    platform = build_platform(str(tmp_path / "root"))
    ws = tmp_path / "w"
    ctx = _chat_ctx(platform, ws)
    _deck(ws / "Deck.pptx")
    from iron_jarvis.documents import office_tools as OT

    seen: list[object] = []
    real = OT.PptxEditTool._take_seen

    def spy(args, target):
        got = real(args, target)
        seen.append(got)
        return got

    original = OT.PptxEditTool._take_seen
    OT.PptxEditTool._take_seen = staticmethod(spy)
    try:
        res = _chat_invoke(platform, ctx, "pptx_edit", {
            "path": "Deck.pptx", "in_place": True, "operations": [{"op": "replace", "find": "Schedule", "replace": "Plan"}]})
    finally:
        OT.PptxEditTool._take_seen = original
    assert res.ok is True, res.error
    assert seen and isinstance(seen[0], str) and seen[0], "the write found this call's capture"
