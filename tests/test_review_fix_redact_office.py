"""Word and PowerPoint redaction reaches every part the scan reads, and more.

The bug (review, 2026-12-20): Word redaction rewrote only python-docx's
``paragraph.runs``, which holds a paragraph's DIRECT runs only. A value inside
a hyperlink, a tracked insertion or a content control, in a footnote, a text
box, a first-page or even-page header or footer, a comment, or the author and
title fields was never touched — while the scan DID read hyperlink text and
footnotes, so the user confirmed values the redactor could not reach. With
nothing rewritten, the original was copied byte for byte and the tool said
"no PII found". PowerPoint skipped grouped shapes and speaker notes the same
way. Nothing read the copy back.

Each test here fails on that code: the value is still in the "redacted" copy
(or the copy is handed back without a refusal).
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

docx = pytest.importorskip("docx")
pptx = pytest.importorskip("pptx")

from iron_jarvis.documents.readers import extract_text  # noqa: E402
from iron_jarvis.documents.redact import redact_file, scan_document  # noqa: E402

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
V_NS = "urn:schemas-microsoft-com:vml"
HYPERLINK_RT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"

SSN = "123-45-6789"
SSN2 = "987-65-4321"
EMAIL = "bruce@wayne.example.com"
NAME = "Bruce Wayne"


def _every_byte_lower(path: Path) -> str:
    """Every part of an Office zip as text, for an independent search: not the
    redactor's own read-back."""
    out = []
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            out.append(zf.read(info).decode("utf-8", errors="ignore"))
    return "\n".join(out).lower()


def _el(xml: str):
    from docx.oxml import parse_xml

    return parse_xml(xml)


def _add_hyperlink(paragraph, text: str, url: str) -> None:
    r_id = paragraph.part.relate_to(url, HYPERLINK_RT, is_external=True)
    paragraph._p.append(_el(
        f'<w:hyperlink xmlns:w="{W_NS}" xmlns:r="{R_NS}" r:id="{r_id}">'
        f"<w:r><w:t>{text}</w:t></w:r></w:hyperlink>"
    ))


def _add_tracked_insertion(paragraph, text: str) -> None:
    paragraph._p.append(_el(
        f'<w:ins xmlns:w="{W_NS}" w:id="91" w:author="Reviewer" '
        f'w:date="2026-01-01T00:00:00Z"><w:r><w:t>{text}</w:t></w:r></w:ins>'
    ))


def _add_content_control(paragraph, text: str) -> None:
    paragraph._p.append(_el(
        f'<w:sdt xmlns:w="{W_NS}"><w:sdtPr><w:id w:val="7"/></w:sdtPr>'
        f"<w:sdtContent><w:r><w:t>{text}</w:t></w:r></w:sdtContent></w:sdt>"
    ))


def _add_text_box(paragraph, text: str) -> None:
    paragraph._p.append(_el(
        f'<w:r xmlns:w="{W_NS}" xmlns:v="{V_NS}"><w:pict>'
        '<v:shape style="width:200pt;height:40pt"><v:textbox><w:txbxContent>'
        f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"
        "</w:txbxContent></v:textbox></v:shape></w:pict></w:r>"
    ))


def _add_footnotes(path: Path, text: str) -> None:
    """Add a word/footnotes.xml part (python-docx's template has none)."""
    with zipfile.ZipFile(path) as zf:
        entries = [(i, zf.read(i)) for i in zf.infolist()]
    out = []
    for info, data in entries:
        if info.filename == "word/_rels/document.xml.rels":
            data = data.replace(
                b"</Relationships>",
                b'<Relationship Id="rIdFn9" Type="http://schemas.openxmlformats.org/'
                b'officeDocument/2006/relationships/footnotes" Target="footnotes.xml"/>'
                b"</Relationships>",
            )
        elif info.filename == "[Content_Types].xml":
            data = data.replace(
                b"</Types>",
                b'<Override PartName="/word/footnotes.xml" ContentType="application/'
                b'vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"/>'
                b"</Types>",
            )
        out.append((info.filename, data))
    out.append((
        "word/footnotes.xml",
        (
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:footnotes xmlns:w="{W_NS}"><w:footnote w:id="1"><w:p><w:r>'
            f"<w:t>{text}</w:t></w:r></w:p></w:footnote></w:footnotes>"
        ).encode("utf-8"),
    ))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in out:
            zf.writestr(name, data)


# --------------------------------------------------------------------- Word ---


def test_docx_values_in_hyperlinks_insertions_and_content_controls_are_removed(tmp_path):
    src, dst = tmp_path / "letter.docx", tmp_path / "letter.redacted.docx"
    d = docx.Document()
    par = d.add_paragraph("Client file. ")
    _add_hyperlink(par, EMAIL, f"mailto:{EMAIL}")
    _add_tracked_insertion(d.add_paragraph("Added later: "), SSN)
    _add_content_control(d.add_paragraph("Name: "), NAME)
    d.save(str(src))

    # The scan reads the hyperlink: the user is shown, and confirms, the email.
    assert EMAIL in {f["value"] for f in scan_document(src)}

    counts, note = redact_file(src, dst, style="label", only_terms=[EMAIL, SSN, NAME])
    assert sum(counts.values()) >= 3, counts
    assert "nothing was found" not in note
    raw = _every_byte_lower(dst)
    for value in (EMAIL, SSN, NAME):
        assert value.lower() not in raw, value  # not in the text, nor the mailto link
    assert "[email]" in raw and "[ssn]" in raw and "[redacted]" in raw
    assert "Client file. [EMAIL]" in extract_text(dst)
    docx.Document(str(dst))  # still a Word file python-docx opens


def test_docx_values_in_every_other_part_are_removed(tmp_path):
    src, dst = tmp_path / "return.docx", tmp_path / "return.redacted.docx"
    d = docx.Document()
    d.add_paragraph("Body text without values.")
    _add_text_box(d.add_paragraph("See box: "), SSN)
    section = d.sections[0]
    section.different_first_page_header_footer = True
    section.first_page_header.paragraphs[0].text = f"Prepared for {NAME}"
    d.settings.odd_and_even_pages_header_footer = True
    section.even_page_footer.paragraphs[0].text = f"Contact {EMAIL}"
    d.add_comment(d.paragraphs[0].runs, text=f"Spouse SSN {SSN2}", author="Preparer")
    d.core_properties.author = NAME
    d.core_properties.title = f"Return for {NAME}"
    d.core_properties.comments = f"SSN {SSN}"
    d.core_properties.last_modified_by = NAME
    d.save(str(src))
    _add_footnotes(src, f"Dependent SSN {SSN2}")

    # The scan reads the footnote: its value is confirmed with the rest.
    assert SSN2 in {f["value"] for f in scan_document(src)}

    counts, _note = redact_file(src, dst, style="black", only_terms=[SSN, SSN2, NAME, EMAIL])
    assert sum(counts.values()) >= 8, counts
    raw = _every_byte_lower(dst)
    for value in (SSN, SSN2, NAME, EMAIL):
        assert value.lower() not in raw, value
    out = docx.Document(str(dst))
    assert out.paragraphs[0].text == "Body text without values."
    assert "█" in out.core_properties.author


def test_docx_every_scanned_value_is_gone_from_the_copy(tmp_path):
    """The contract in one line: what the scan lists, the copy no longer has."""
    src, dst = tmp_path / "w2.docx", tmp_path / "w2.redacted.docx"
    d = docx.Document()
    _add_hyperlink(d.add_paragraph("Email: "), EMAIL, f"mailto:{EMAIL}")
    d.save(str(src))
    _add_footnotes(src, f"Spouse SSN {SSN2}")

    values = [f["value"] for f in scan_document(src)]
    assert {EMAIL, SSN2} <= set(values)  # the hyperlink and the footnote
    redact_file(src, dst, style="black", only_terms=values)
    left = extract_text(dst).lower()
    assert not [v for v in values if v.lower() in left]


def test_docx_copy_that_still_holds_a_confirmed_value_is_refused(tmp_path):
    """A value the redactor cannot take out (a phone number split over two
    table cells, which the scan reads as one line) is refused in words — the
    old code copied the original and said nothing was found."""
    src, dst = tmp_path / "cells.docx", tmp_path / "cells.redacted.docx"
    d = docx.Document()
    row = d.add_table(rows=1, cols=2).rows[0]
    row.cells[0].text = "212"
    row.cells[1].text = "555-0199"
    d.save(str(src))
    found = [f["value"] for f in scan_document(src)]
    assert "212\t555-0199" in found  # the scan joins the cells with a tab

    with pytest.raises(ValueError, match="still in the copy"):
        redact_file(src, dst, style="black", only_terms=found)
    assert not dst.exists()  # no "redacted" file is left behind


def test_docx_clean_document_is_still_an_identical_copy(tmp_path):
    src, dst = tmp_path / "plain.docx", tmp_path / "plain.redacted.docx"
    d = docx.Document()
    d.add_paragraph("Nothing personal here.")
    d.save(str(src))
    counts, note = redact_file(src, dst, style="black")
    assert counts == {}
    assert dst.read_bytes() == src.read_bytes()
    assert "identical to the original" in note


def test_docx_split_run_value_keeps_its_formatting(tmp_path):
    src, dst = tmp_path / "runs.docx", tmp_path / "runs.redacted.docx"
    d = docx.Document()
    par = d.add_paragraph()
    par.add_run("Client SSN ").bold = True
    par.add_run("123-45-").bold = True
    par.add_run("6789 attached.")
    d.save(str(src))
    counts, _ = redact_file(src, dst, style="black")
    assert counts == {"ssn": 1}
    out = docx.Document(str(dst)).paragraphs[0]
    assert "123-45" not in out.text and "6789" not in out.text
    assert out.runs[0].bold is True and out.text.endswith(" attached.")


# --------------------------------------------------------------- PowerPoint ---


def _deck_with_group_table_and_notes(path: Path) -> None:
    from pptx.util import Inches

    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])  # blank
    group = slide.shapes.add_group_shape()
    box = group.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    box.text_frame.text = f"Grouped: SSN {SSN}"
    inner = group.shapes.add_group_shape()
    deep = inner.shapes.add_textbox(Inches(1), Inches(2), Inches(4), Inches(1))
    deep.text_frame.text = f"Deeper: {NAME}"
    # A table INSIDE the group: python-pptx can only add one to the slide, so
    # move its frame into the group's shape tree.
    frame = slide.shapes.add_table(1, 2, Inches(1), Inches(3), Inches(4), Inches(1))
    frame.table.cell(0, 0).text = "Spouse"
    frame.table.cell(0, 1).text = SSN2
    group._element.append(frame._element)
    slide.notes_slide.notes_text_frame.text = f"Say: reach them at {EMAIL}"
    prs.save(str(path))


def test_pptx_grouped_shapes_tables_in_groups_and_notes_are_redacted(tmp_path):
    src, dst = tmp_path / "deck.pptx", tmp_path / "deck.redacted.pptx"
    _deck_with_group_table_and_notes(src)

    scanned = {f["value"] for f in scan_document(src)}
    assert {SSN, EMAIL} <= scanned  # group text and notes ARE read by the scan

    counts, note = redact_file(src, dst, style="label", only_terms=[SSN, SSN2, NAME, EMAIL])
    assert sum(counts.values()) >= 4, counts
    assert "nothing was found" not in note
    raw = _every_byte_lower(dst)
    for value in (SSN, SSN2, NAME, EMAIL):
        assert value.lower() not in raw, value
    text = extract_text(dst)
    assert "[SSN]" in text and "[EMAIL]" in text
    pptx.Presentation(str(dst))  # still opens


def test_pptx_auto_detect_reaches_notes_and_groups(tmp_path):
    src, dst = tmp_path / "deck.pptx", tmp_path / "deck.redacted.pptx"
    _deck_with_group_table_and_notes(src)
    counts, _ = redact_file(src, dst, style="black")
    # SSN in a group, 987-65-4321 (an ITIN) in a table inside it, the email in
    # the speaker notes.
    assert counts.get("ssn") and counts.get("itin") and counts.get("email"), counts
    left = extract_text(dst)
    assert SSN not in left and SSN2 not in left and EMAIL not in left


# ------------------------------------------------- second review (2026-12-20) ---


def _add_part(
    path: Path, name: str, xml: str, *, rels: str, rel_type: str, target: str, content_type: str
) -> None:
    """Add one XML part to an Office zip, with its relationship and type."""
    with zipfile.ZipFile(path) as zf:
        entries = [(i.filename, zf.read(i)) for i in zf.infolist()]
    out = []
    for fname, data in entries:
        if fname == rels:
            data = data.replace(
                b"</Relationships>",
                f'<Relationship Id="rIdX{len(out)}" Type="{rel_type}" Target="{target}"/>'
                "</Relationships>".encode(),
            )
        elif fname == "[Content_Types].xml":
            data = data.replace(
                b"</Types>",
                f'<Override PartName="/{name}" ContentType="{content_type}"/></Types>'.encode(),
            )
        out.append((fname, data))
    out.append((name, ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + xml).encode()))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fname, data in out:
            zf.writestr(fname, data)


W15_NS = "http://schemas.microsoft.com/office/word/2012/wordml"


def test_docx_authors_people_wordart_and_content_control_titles_are_removed(tmp_path):
    """Who wrote a comment or a tracked change, the people list, WordArt and a
    content control's title, tag and list choices are all text a person
    wrote: rewritten, and read back."""
    src, dst = tmp_path / "authors.docx", tmp_path / "authors.redacted.docx"
    d = docx.Document()
    par = d.add_paragraph("Reviewed.")
    d.add_comment(par.runs, text="Looks fine", author=NAME, initials="BW")
    par._p.append(_el(
        f'<w:ins xmlns:w="{W_NS}" w:id="92" w:author="{NAME}" '
        'w:date="2026-01-01T00:00:00Z"><w:r><w:t> ok</w:t></w:r></w:ins>'
    ))
    par._p.append(_el(
        f'<w:sdt xmlns:w="{W_NS}"><w:sdtPr><w:alias w:val="{NAME} SSN"/>'
        f'<w:tag w:val="{SSN}"/><w:dropDownList>'
        f'<w:listItem w:displayText="{NAME}" w:value="{SSN2}"/></w:dropDownList></w:sdtPr>'
        "<w:sdtContent><w:r><w:t>choice</w:t></w:r></w:sdtContent></w:sdt>"
    ))
    par._p.append(_el(
        f'<w:r xmlns:w="{W_NS}" xmlns:v="{V_NS}"><w:pict><v:shape style="width:90pt">'
        f'<v:textpath string="{NAME}"/></v:shape></w:pict></w:r>'
    ))
    d.save(str(src))
    _add_part(
        src, "word/people.xml",
        f'<w15:people xmlns:w15="{W15_NS}"><w15:person w15:author="{NAME}">'
        f'<w15:presenceInfo w15:providerId="AD" w15:userId="S::{EMAIL}::1"/>'
        "</w15:person></w15:people>",
        rels="word/_rels/document.xml.rels",
        rel_type="http://schemas.microsoft.com/office/2011/relationships/people",
        target="people.xml",
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.people+xml",
    )

    redact_file(src, dst, style="black", only_terms=[NAME, SSN, SSN2, EMAIL])
    raw = _every_byte_lower(dst)
    for value in (NAME, SSN, SSN2, EMAIL):
        assert value.lower() not in raw, value
    docx.Document(str(dst))


def test_pptx_comment_authors_are_removed(tmp_path):
    src, dst = tmp_path / "deck.pptx", tmp_path / "deck.redacted.pptx"
    prs = pptx.Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    from pptx.util import Inches

    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = (
        f"Prepared by {NAME}"
    )
    prs.save(str(src))
    p_ns = "http://schemas.openxmlformats.org/presentationml/2006/main"
    _add_part(
        src, "ppt/commentAuthors.xml",
        f'<p:cmAuthorLst xmlns:p="{p_ns}"><p:cmAuthor id="0" name="{NAME}" '
        'initials="BW" lastIdx="1" clrIdx="0"/></p:cmAuthorLst>',
        rels="ppt/_rels/presentation.xml.rels",
        rel_type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/commentAuthors",
        target="commentAuthors.xml",
        content_type="application/vnd.openxmlformats-officedocument.presentationml.commentAuthors+xml",
    )
    redact_file(src, dst, style="black", only_terms=[NAME])
    assert NAME.lower() not in _every_byte_lower(dst)
    pptx.Presentation(str(dst))


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_preview_picture_of_the_original_is_dropped_and_the_file_opens(tmp_path, kind):
    """Office saves a picture of the first page (PowerPoint: slide 1). It shows
    the ORIGINAL, values included, so a redacted copy drops it, with its
    relationship and content type, and still opens."""
    src, dst = tmp_path / f"f.{kind}", tmp_path / f"f.redacted.{kind}"
    if kind == "docx":
        d = docx.Document()
        d.add_paragraph(f"SSN {SSN}")
        d.save(str(src))
    else:
        from pptx.util import Inches

        prs = pptx.Presentation()
        s = prs.slides.add_slide(prs.slide_layouts[6])
        s.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1)).text_frame.text = SSN
        prs.save(str(src))
    with zipfile.ZipFile(src) as zf:
        assert "docProps/thumbnail.jpeg" in zf.namelist()

    counts, _ = redact_file(src, dst, style="black")
    assert counts.get("ssn") == 1
    with zipfile.ZipFile(dst) as zf:
        names = zf.namelist()
        rels = zf.read("_rels/.rels").decode()
        types = zf.read("[Content_Types].xml").decode()
    assert not [n for n in names if n.lower().startswith("docprops/thumbnail")]
    assert "thumbnail" not in rels.lower()
    assert "/docProps/thumbnail" not in types
    if kind == "docx":
        docx.Document(str(dst))
    else:
        pptx.Presentation(str(dst))
    assert SSN not in extract_text(dst)


def test_auto_detect_removes_the_same_value_where_it_has_no_label(tmp_path):
    """The labelled pattern finds "SSN: 123456789"; the same digits elsewhere
    without the label are the same value. They are removed, not refused as a
    value that "could not be taken out"."""
    src, dst = tmp_path / "auto.docx", tmp_path / "auto.redacted.docx"
    d = docx.Document()
    d.add_paragraph("SSN: 123456789")
    d.add_paragraph("Reference 123456789 on page two.")
    d.save(str(src))
    counts, _ = redact_file(src, dst, style="black")
    assert sum(counts.values()) == 2, counts
    assert "123456789" not in _every_byte_lower(dst)


def test_a_short_term_does_not_corrupt_structural_text(tmp_path):
    """A two-letter name must not turn <ScaleCrop>false</ScaleCrop> into
    "f██se" (or a chart formula, an alignment...), and must not make the
    read-back refuse the file over the letters in "false"."""
    src, dst = tmp_path / "short.docx", tmp_path / "short.redacted.docx"
    d = docx.Document()
    d.add_paragraph("Client Al Brown, file 7.")
    d.save(str(src))
    counts, _ = redact_file(src, dst, style="black", only_terms=["Al"])
    assert counts == {"custom": 1}, counts
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst) as b:
        assert a.read("docProps/app.xml") == b.read("docProps/app.xml")
        assert b"<ScaleCrop>false</ScaleCrop>" in b.read("docProps/app.xml")
    assert docx.Document(str(dst)).paragraphs[0].text == "Client ██ Brown, file 7."


def test_a_replacement_that_starts_at_a_separator_becomes_text(tmp_path):
    """A value that starts at a no-break hyphen: its label must land in a text
    element, not vanish inside an empty one."""
    src, dst = tmp_path / "hyph.docx", tmp_path / "hyph.redacted.docx"
    d = docx.Document()
    par = d.add_paragraph()
    par.add_run("123")
    par._p.append(_el(f'<w:r xmlns:w="{W_NS}"><w:noBreakHyphen/></w:r>'))
    par.add_run("45-6789 end")
    d.save(str(src))
    assert docx.Document(str(src)).paragraphs[0].text == "123-45-6789 end"

    redact_file(src, dst, style="label", only_terms=["-45-6789"])
    assert docx.Document(str(dst)).paragraphs[0].text == "123[REDACTED] end"


def test_seg_turns_a_drawing_line_break_into_a_run():
    from lxml import etree

    from iron_jarvis.documents.redact import _Seg

    a_ns = "http://schemas.openxmlformats.org/drawingml/2006/main"
    p = etree.fromstring(f'<a:p xmlns:a="{a_ns}"><a:r><a:t>x</a:t></a:r><a:br/></a:p>')
    seg = _Seg(p[1], "\n")
    seg.text = "[SSN]"
    assert etree.QName(p[1]).localname == "r"
    assert p[1][0].text == "[SSN]" and seg.text == "[SSN]"
