"""Next leaps 34-a: change ONLY the selected part, proven by code.

Through the real registry, as a chat reaches it: ``docx_edit`` with
``scope_blocks`` (the ids the user selected on the canvas) changes the file in
place; every block outside the selection, and every other part of the file,
is byte-for-byte what it was; a change that would touch anything else writes
NOTHING and says which part; and the chat's Undo puts the file back.
"""

from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path

import docx
import pytest
from docx.oxml import parse_xml

from iron_jarvis.documents.blocks import blocks_of
from iron_jarvis.tools.base import ToolContext

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'

SPLIT = (
    "| Item | Q1 |\n|---|---|\n| Fees | 100 |\n| Costs | 50 |\n\n"
    "| Item | Q2 |\n|---|---|\n| Fees | 200 |\n| Costs | 60 |"
)


def report(path: Path) -> Path:
    d = docx.Document()
    d.add_heading("Quarterly report", level=1)
    p = d.add_paragraph("Revenue grew ", style="Body Text")
    p.add_run("12%").bold = True
    t = d.add_table(rows=3, cols=3)
    t.style = "Table Grid"
    for r, row in enumerate([["Item", "Q1", "Q2"], ["Fees", "100", "200"], ["Costs", "50", "60"]]):
        for c, v in enumerate(row):
            t.cell(r, c).text = v
    t.cell(0, 0).paragraphs[0].runs[0].bold = True
    d.add_paragraph("Closing words with Q1 in them.")
    d.sections[0].header.paragraphs[0].text = "Northwind Q1"
    d.save(str(path))
    return path


def word_like(path: Path) -> Path:
    """Rewrite the file the way Word and other programs write theirs: line
    ends and indents between elements, attributes in single quotes. A program
    that re-serializes the XML (python-docx's own save) changes these bytes;
    a change made by block must not."""
    import re

    with zipfile.ZipFile(path) as z:
        items = [(i, z.read(i.filename)) for i in z.infolist()]
    out = path.with_suffix(".tmp")
    with zipfile.ZipFile(out, "w") as z:
        for info, data in items:
            if info.filename.endswith(".xml"):
                data = data.replace(b"><w:", b">\r\n  <w:")
                data = re.sub(rb'w:val="([^"]*)"', rb"w:val='\1'", data)
            z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    out.replace(path)
    docx.Document(str(path))  # still a document
    return path


def parts(path: Path) -> "dict[str, bytes]":
    with zipfile.ZipFile(path) as z:
        return {i.filename: z.read(i.filename) for i in z.infolist()}


def _ctx(platform, workspace: Path) -> ToolContext:
    return ToolContext(
        workspace=workspace, session_id="chat", agent_run_id="chat",
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )


def invoke(platform, ctx, args: dict):
    return asyncio.run(platform.registry.invoke(
        "docx_edit", args, ctx, platform.permissions, session_allow=["docx_edit"],
    ))


@pytest.fixture()
def scene(platform, tmp_path):
    ws = tmp_path / "work"
    ws.mkdir()
    return platform, _ctx(platform, ws), word_like(report(ws / "report.docx"))


def _span(xml: bytes, start_tag: bytes, end_tag: bytes) -> "tuple[int, int]":
    a = xml.index(start_tag)
    return a, xml.index(end_tag, a) + len(end_tag)


def test_a_selected_table_is_replaced_and_every_other_block_is_byte_for_byte_unchanged(scene):
    platform, ctx, p = scene
    before = parts(p)
    tree = blocks_of(p)
    res = invoke(platform, ctx, {
        "path": str(p), "scope_blocks": ["t:1"], "base_sha256": tree["sha256"],
        "operations": [{"op": "replace_block", "block": "t:1", "markdown": SPLIT}],
    })
    assert res.ok, res.error
    assert "changed only t:1" in res.output and "Everything else in the file is unchanged" in res.output
    after = parts(p)
    # Every part of the file but the document's own text is the same bytes.
    assert {k for k in before if before[k] != after[k]} == {"word/document.xml"}
    assert set(before) == set(after)
    # And inside it, everything before and after the table is the same bytes.
    old, new = before["word/document.xml"], after["word/document.xml"]
    a, b = _span(old, b"<w:tbl>", b"</w:tbl>")
    assert b"\r\n  <w:p" in old[:a] and b"w:val='" in old[:a], "the fixture is written as Word writes"
    assert new.startswith(old[:a]) and new.endswith(old[b:])
    blocks = blocks_of(p)["blocks"]
    assert [x["id"] for x in blocks] == ["p:1", "p:2", "t:1", "p:3", "t:2", "p:4"]
    assert blocks[2]["rows"] == [["Item", "Q1"], ["Fees", "100"], ["Costs", "50"]]
    assert blocks[4]["rows"] == [["Item", "Q2"], ["Fees", "200"], ["Costs", "60"]]
    assert blocks[3]["text"] == "", "Word would join two tables with nothing between them"
    # The new tables wear the old one's look: its style and its header's bold.
    d = docx.Document(str(p))
    assert [t.style.name for t in d.tables] == ["Table Grid", "Table Grid"]
    assert d.tables[1].cell(0, 0).paragraphs[0].runs[0].bold is True


def test_a_change_that_also_touched_another_paragraph_writes_nothing(scene):
    platform, ctx, p = scene
    before = p.read_bytes()
    res = invoke(platform, ctx, {
        "path": str(p), "scope_blocks": ["t:1"],
        # "Q1" is in the table AND in the closing paragraph: the replace would
        # change both, so nothing may be written.
        "operations": [{"op": "replace", "find": "Q1", "replace": "First quarter"}],
    })
    assert not res.ok
    assert "p:3" in res.error and "Closing words" in res.error and "nothing was written" in res.error
    assert p.read_bytes() == before


@pytest.mark.parametrize("op,words", [
    ({"op": "insert_after", "anchor": "Closing words", "text": "More."}, "nothing was written"),
    ({"op": "set_header_footer", "part": "header", "text": "New head"}, "header, footer"),
    ({"op": "replace_block", "block": "p:3", "markdown": "Other."}, "outside the selected part"),
    ({"op": "set_cell", "table": 1, "row": 2, "column": 2, "value": "999"}, None),
])
def test_only_what_stays_inside_the_selection_is_written(scene, op, words):
    platform, ctx, p = scene
    before = p.read_bytes()
    res = invoke(platform, ctx, {"path": str(p), "scope_blocks": ["t:1"], "operations": [op]})
    if words is None:  # a cell of the selected table: inside, so it is written
        assert res.ok, res.error
        assert blocks_of(p)["blocks"][2]["rows"][1][1] == "999"
        return
    assert not res.ok and words in res.error, res.error
    assert p.read_bytes() == before


def test_a_paragraph_is_rebuilt_in_its_own_look(scene):
    platform, ctx, p = scene
    res = invoke(platform, ctx, {
        "path": str(p), "scope_blocks": ["p:2"],
        "operations": [{"op": "replace_block", "block": "p:2", "markdown": "Revenue rose **a lot**.\n\nA second one."}],
    })
    assert res.ok, res.error
    d = docx.Document(str(p))
    assert d.paragraphs[1].style.name == "Body Text" and d.paragraphs[2].style.name == "Body Text"
    runs = d.paragraphs[1].runs
    assert [(r.text, bool(r.bold)) for r in runs] == [("Revenue rose ", False), ("a lot", True), (".", False)]
    assert d.paragraphs[0].text == "Quarterly report" and d.paragraphs[3].text.startswith("Closing")


def test_a_locked_block_is_refused_in_words(scene):
    platform, ctx, p = scene
    d = docx.Document(str(p))
    d.element.body.insert(1, parse_xml(f'<w:p {W}><w:hyperlink><w:r><w:t>site</w:t></w:r></w:hyperlink></w:p>'))
    d.save(str(p))
    before = p.read_bytes()
    res = invoke(platform, ctx, {
        "path": str(p), "scope_blocks": ["p:2"],
        "operations": [{"op": "replace_block", "block": "p:2", "markdown": "x"}],
    })
    assert not res.ok and "It holds a link." in res.error and p.read_bytes() == before


def test_a_file_changed_since_the_selection_is_refused(scene):
    platform, ctx, p = scene
    stale = blocks_of(p)["sha256"]
    d = docx.Document(str(p))
    d.add_paragraph("Typed in Word since.")
    d.save(str(p))
    before = p.read_bytes()
    res = invoke(platform, ctx, {
        "path": str(p), "scope_blocks": ["t:1"], "base_sha256": stale,
        "operations": [{"op": "replace_block", "block": "t:1", "markdown": SPLIT}],
    })
    assert not res.ok and "changed after the part was selected" in res.error and p.read_bytes() == before


def test_a_bad_selection_is_refused_before_anything_is_read(scene):
    platform, ctx, p = scene
    for scope, words in ((["drop table"], "is not a block id"), (["t:9"], "no block t:9")):
        res = invoke(platform, ctx, {
            "path": str(p), "scope_blocks": scope,
            "operations": [{"op": "replace_block", "block": scope[0], "markdown": "x"}],
        })
        assert not res.ok and words in res.error, res.error


def test_a_selection_outside_the_chats_folder_is_never_changed(platform, tmp_path):
    ws = tmp_path / "work"
    ws.mkdir()
    elsewhere = report(tmp_path / "elsewhere.docx")
    before = elsewhere.read_bytes()
    res = invoke(platform, _ctx(platform, ws), {
        "path": str(elsewhere), "scope_blocks": ["t:1"],
        "operations": [{"op": "replace_block", "block": "t:1", "markdown": SPLIT}],
    })
    assert not res.ok and "folder" in res.error and elsewhere.read_bytes() == before
    assert not list(ws.iterdir()), "never a copy beside it either"


def test_the_chats_undo_puts_the_file_back(scene):
    from types import SimpleNamespace

    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation
    from iron_jarvis.daemon.routes import undo as undo_routes

    platform, ctx, p = scene
    before = p.read_bytes()
    res = invoke(platform, ctx, {
        "path": str(p), "scope_blocks": ["t:1"],
        "operations": [{"op": "replace_block", "block": "t:1", "markdown": SPLIT}],
    })
    assert res.ok and p.read_bytes() != before
    with session_scope(platform.engine) as s:
        inv = s.exec(select(ToolInvocation).where(ToolInvocation.tool == "docx_edit")).one()
    asyncio.run(undo_routes.perform_undo(SimpleNamespace(platform=platform), inv.id))
    assert p.read_bytes() == before


MD = "# Plan\r\n\r\nKeep this.\r\n\r\n| a | b |\r\n|---|---|\r\n| 1 | 2 |\r\n\r\nAnd this, with b in it.\r\n"


def test_a_markdown_selection_changes_only_its_lines_every_other_byte_kept(scene):
    platform, ctx, _p = scene
    md = Path(ctx.workspace) / "plan.md"
    md.write_bytes(MD.encode())
    res = invoke(platform, ctx, {
        "path": str(md), "scope_blocks": ["l:5-7"],
        "operations": [{"op": "replace_block", "block": "l:5-7", "markdown": "| a | b | c |\n|---|---|---|\n| 1 | 2 | 3 |"}],
    })
    assert res.ok, res.error
    assert md.read_bytes() == MD.replace(
        "| a | b |\r\n|---|---|\r\n| 1 | 2 |", "| a | b | c |\r\n|---|---|---|\r\n| 1 | 2 | 3 |",
    ).encode()
    before = md.read_bytes()
    res = invoke(platform, ctx, {
        "path": str(md), "scope_blocks": ["l:5-7"],
        "operations": [{"op": "replace", "find": "b", "replace": "B"}],
    })
    assert not res.ok and "line 9" in res.error and md.read_bytes() == before


def test_the_tool_tells_the_model_how_to_change_a_selection(platform):
    spec = platform.registry.get("docx_edit")
    schema = json.dumps(spec.input_schema)
    assert "scope_blocks" in schema and "replace_block" in schema and "base_sha256" in schema
    assert "canvas" in spec.description


def test_a_markdown_file_with_a_bom_changes_its_first_block_and_keeps_the_bom(scene):
    platform, ctx, _p = scene
    md = Path(ctx.workspace) / "bom.md"
    text = "\ufeff# Plan\nFirst line under it.\n\nKeep this.\n"
    md.write_bytes(text.encode())
    first = blocks_of(md)["blocks"][0]["id"]
    res = invoke(platform, ctx, {
        "path": str(md), "scope_blocks": [first],
        "operations": [{"op": "replace_block", "block": first, "markdown": "# The plan"}],
    })
    assert res.ok, res.error
    assert md.read_bytes() == "\ufeff# The plan\nFirst line under it.\n\nKeep this.\n".encode()


def test_a_locked_block_is_refused_without_a_selection_too(scene):
    """replace_block with no scope_blocks has only its own lock check: a
    paragraph holding a link must never be rebuilt without it."""
    platform, ctx, p = scene
    d = docx.Document(str(p))
    d.element.body.insert(1, parse_xml(f'<w:p {W}><w:hyperlink><w:r><w:t>site</w:t></w:r></w:hyperlink></w:p>'))
    d.save(str(p))
    before = p.read_bytes()
    names = sorted(x.name for x in Path(ctx.workspace).iterdir())
    res = invoke(platform, ctx, {
        "path": str(p), "in_place": True,
        "operations": [{"op": "replace_block", "block": "p:2", "markdown": "x"}],
    })
    assert not res.ok and "It holds a link." in res.error, res.error
    assert p.read_bytes() == before
    assert sorted(x.name for x in Path(ctx.workspace).iterdir()) == names, "no copy written either"
