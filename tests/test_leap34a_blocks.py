"""Next leaps 34-a: a document as blocks with ids that stay the same.

The canvas beside the chat shows a .docx or .md as blocks the user selects in,
and a change asked for in chat names those blocks by id. So an id must mean
the same part every time the same file is read, a part the canvas cannot show
faithfully must say why it is locked, and the canvas gets JSON, never HTML.
"""

from __future__ import annotations

import copy
from pathlib import Path

import docx
import pytest
from docx.oxml import parse_xml
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents.blocks import (
    BLOCK_ID_RX,
    blocks_of,
    md_split,
    selected_markdown,
)

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def report(path: Path) -> Path:
    d = docx.Document()
    d.add_heading("Quarterly report", level=1)
    p = d.add_paragraph("Revenue grew ")
    p.add_run("12%").bold = True
    p.add_run(" this year.")
    t = d.add_table(rows=3, cols=3)
    t.style = "Table Grid"
    for r, row in enumerate([["Item", "Q1", "Q2"], ["Fees", "100", "200"], ["Costs", "50", "60"]]):
        for c, v in enumerate(row):
            t.cell(r, c).text = v
    d.add_paragraph("Second table follows.")
    t2 = d.add_table(rows=1, cols=2)
    t2.cell(0, 0).text = "A"
    t2.cell(0, 1).text = "B"
    d.add_paragraph("Closing words.", style="List Bullet")
    d.save(str(path))
    return path


def test_ids_are_the_same_on_every_read_and_count_paragraphs_and_tables_apart(tmp_path):
    p = report(tmp_path / "report.docx")
    one, two = blocks_of(p), blocks_of(p)
    assert one == two, "the same bytes give the same tree"
    ids = [b["id"] for b in one["blocks"]]
    assert ids == ["p:1", "p:2", "t:1", "p:3", "t:2", "p:4"]
    assert all(BLOCK_ID_RX.match(i) for i in ids)
    head, para, table = one["blocks"][:3]
    assert head["level"] == 1 and head["style"] == "Heading 1" and head["text"] == "Quarterly report"
    assert para["runs"] == [{"t": "Revenue grew "}, {"t": "12%", "b": True}, {"t": " this year."}]
    assert table["type"] == "table" and table["rows"][1] == ["Fees", "100", "200"] and table["style"] == "Table Grid"
    assert one["blocks"][-1].get("list") is True
    assert one["kind"] == "docx" and len(one["sha256"]) == 64 and one["truncated"] is False
    # The section settings are a block the canvas never shows.
    assert not any(b["id"].startswith("s:") for b in one["blocks"])


def test_an_edit_elsewhere_keeps_the_ids_before_it(tmp_path):
    p = report(tmp_path / "report.docx")
    before = blocks_of(p)["blocks"]
    d = docx.Document(str(p))
    d.add_paragraph("Added at the end.")
    d.save(str(p))
    after = blocks_of(p)["blocks"]
    assert [(b["id"], b.get("text")) for b in after[: len(before)]] == [(b["id"], b.get("text")) for b in before]
    assert after[-1]["id"] == "p:5"


def _inject(path: Path, index: int, xml: str) -> None:
    d = docx.Document(str(path))
    body = d.element.body
    body.insert(index, parse_xml(xml))
    d.save(str(path))


@pytest.mark.parametrize("inner,why", [
    ('<w:ins w:id="1" w:author="A" w:date="2026-01-01T00:00:00Z"><w:r><w:t>new</w:t></w:r></w:ins>',
     "It holds tracked changes."),
    ('<w:hyperlink><w:r><w:t>a link</w:t></w:r></w:hyperlink>', "It holds a link."),
    ('<w:r><w:fldChar w:fldCharType="begin"/></w:r>', "It holds a field (a page number, a date or a link)."),
    ('<w:r><w:footnoteReference w:id="1"/></w:r>', "It holds a footnote."),
    ('<w:commentRangeStart w:id="0"/><w:r><w:t>noted</w:t></w:r>', "It holds a comment."),
])
def test_a_part_the_canvas_cannot_show_is_locked_and_says_why(tmp_path, inner, why):
    p = report(tmp_path / "report.docx")
    _inject(p, 1, f"<w:p {W}>{inner}</w:p>")
    blocks = blocks_of(p)["blocks"]
    assert blocks[1]["id"] == "p:2" and blocks[1]["locked"] == why
    assert "locked" not in blocks[0] and "locked" not in blocks[2]


def test_a_table_with_merged_cells_is_locked(tmp_path):
    p = report(tmp_path / "report.docx")
    d = docx.Document(str(p))
    t = d.tables[0]
    t.cell(0, 0).merge(t.cell(0, 1))
    d.save(str(p))
    table = next(b for b in blocks_of(p)["blocks"] if b["id"] == "t:1")
    assert table["locked"] == "It has merged cells."


def test_the_tree_is_json_and_never_html(tmp_path):
    p = report(tmp_path / "report.docx")
    _inject(p, 0, f'<w:p {W}><w:r><w:t>&lt;script&gt;alert(1)&lt;/script&gt;</w:t></w:r></w:p>')
    tree = blocks_of(p)
    assert "html" not in tree
    assert tree["blocks"][0]["text"] == "<script>alert(1)</script>", "text stays text; the page escapes it"


MD = (
    "# Title\r\n"
    "\r\n"
    "First paragraph\r\n"
    "still first.\r\n"
    "\r\n"
    "- one\r\n"
    "- two\r\n"
    "\r\n"
    "| a | b |\r\n"
    "|---|---|\r\n"
    "| 1 | 2 |\r\n"
    "\r\n"
    "```\r\n"
    "code\r\n"
    "\r\n"
    "more code\r\n"
    "```\r\n"
    "## Next\r\n"
    "tail"
)


def test_markdown_blocks_are_line_ranges_that_stay_the_same(tmp_path):
    p = tmp_path / "notes.md"
    p.write_bytes(MD.encode())
    one, two = blocks_of(p), blocks_of(p)
    assert one == two
    got = [(b["id"], b["type"]) for b in one["blocks"]]
    assert got == [
        ("l:1-1", "heading"), ("l:3-4", "paragraph"), ("l:6-7", "list"), ("l:9-11", "table"),
        ("l:13-17", "code"), ("l:18-18", "heading"), ("l:19-19", "paragraph"),
    ]
    assert one["blocks"][1]["text"] == "First paragraph\nstill first."
    assert [b.id for b in md_split(MD.replace("\r\n", "\n"))] == [i for i, _k in got], "CRLF or LF, the same ids"


def test_the_selection_reads_from_the_file_as_markdown(tmp_path):
    p = report(tmp_path / "report.docx")
    text, found, sha = selected_markdown(p, ["t:1", "p:9", "bogus", "p:1"])
    assert found == ["t:1", "p:1"] and sha == blocks_of(p)["sha256"]
    assert "[t:1]\n| Item | Q1 | Q2 |\n| --- | --- | --- |\n| Fees | 100 | 200 |" in text
    assert "[p:1]\n# Quarterly report" in text


def test_the_route_answers_blocks_and_keeps_the_read_gate(tmp_path):
    client = TestClient(create_app(str(tmp_path / "home")))
    p = report(tmp_path / "report.docx")
    out = client.get("/documents/blocks", params={"path": str(p)})
    assert out.status_code == 200, out.text
    assert out.json()["blocks"][2]["id"] == "t:1"
    assert client.get("/documents/blocks", params={"path": "report.docx"}).status_code == 400
    pdf = tmp_path / "scan.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    assert client.get("/documents/blocks", params={"path": str(pdf)}).status_code == 422
    assert client.get("/documents/blocks", params={"path": str(tmp_path / "gone.docx")}).status_code == 404


def test_a_long_document_says_it_was_cut(tmp_path, monkeypatch):
    from iron_jarvis.documents import blocks as B

    p = report(tmp_path / "report.docx")
    monkeypatch.setattr(B, "MAX_BLOCKS", 3)
    tree = B.blocks_of(p)
    assert len(tree["blocks"]) == 3 and tree["truncated"] is True
    assert copy.deepcopy(tree)["blocks"][-1]["id"] == "t:1"


def test_a_markdown_file_that_starts_with_a_bom_numbers_its_blocks_as_without_one(tmp_path):
    """Notepad and other Windows tools write a byte order mark first. The
    canvas and the edit must number the blocks the same way, so the first
    heading is a heading with or without it."""
    text = "# Plan\nFirst line under it.\n\nKeep this.\n"
    plain, marked = tmp_path / "plain.md", tmp_path / "marked.md"
    plain.write_bytes(text.encode())
    marked.write_bytes(("\ufeff" + text).encode())
    ids = [(b["id"], b["type"]) for b in blocks_of(marked)["blocks"]]
    assert ids == [(b["id"], b["type"]) for b in blocks_of(plain)["blocks"]]
    assert ids == [("l:1-1", "heading"), ("l:2-2", "paragraph"), ("l:4-4", "paragraph")]
    first = blocks_of(marked)["blocks"][0]
    assert first["text"] == "# Plan" and first["level"] == 1
    assert [b.id for b in md_split("\ufeff" + text)] == [i for i, _k in ids]
