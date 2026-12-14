"""Idea 30-c: a document Iron Jarvis writes keeps its figures' links beside
it, and the file itself stays clean (D-30.2).

``write_document``, ``docx_edit`` (both its paths) and ``excel_apply_spec``
(the doors of the kind, each pinned below) read the file they wrote back with
the same readers every read uses, and keep, in ``<file>.sources.json`` beside
it, each figure the call wrote, in a place it wrote, that the turn has a
record of: the figure, its place in the NEW file and the record ids. A link
comes only from the record (never from a model's words): a link a model put
in the content is turned back into its words before the write (checked in
the file's BYTES: a reader's text never shows a hyperlink's address), a
figure the turn never read is not linked, and a figure the user's document
already held is not linked where the change left it, nor where the change
carried it into what it wrote without adding a copy (each case of that kind
pinned below). Each door cleans and keys on its worker thread, never on the
daemon's loop.

``GET /documents/preview`` and ``GET /documents/blocks`` hand the page the
links for the file's bytes NOW, each id checked against the record; a file
changed since, a forged id or a figure whose value is not the record's links
nothing. An Undo that takes the file away takes its file beside away too.

Driven through the REAL registry (``registry.invoke``: the real tools, the
real ledger, the real ``record_marks``), the real routes, the real Undo, and
both chat lanes end to end.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import doc_links
from iron_jarvis.documents.blocks import blocks_of
from iron_jarvis.documents.readers import extract_text
from iron_jarvis.documents.sources import SourceTurn, file_hash, mark_key
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.tools.base import ToolContext
from tests.test_wave3_chat_lanes_v1311 import _post_turn, _scripted_router

FORGED = "src_ffffffffffffffff"
STATEMENT = "Pay statement for the year\nWages 48,210.00\nBonus 3,500.00\n"


@pytest.fixture()
def client(tmp_path):
    c = TestClient(create_app(str(tmp_path / "home")))
    yield c
    c.close()


def _ctx(tmp_path: Path, platform, turn: "SourceTurn | None") -> ToolContext:
    return ToolContext(
        workspace=tmp_path, session_id="chat", agent_run_id="chat",
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
        thread_id=turn.thread_id if turn else "", source_turn=turn,
    )


def _invoke(platform, name: str, args: dict, ctx: ToolContext):
    async def go():
        return await platform.registry.invoke(
            name, args, ctx, platform.permissions, {name: "allow"}, session_allow={name},
        )

    return asyncio.run(go())


def _read_statement(tmp_path: Path, platform, turn: SourceTurn) -> dict:
    """The turn reads the statement; answers its marks by the figure."""
    stmt = tmp_path / "in" / "statement.txt"
    stmt.parent.mkdir(exist_ok=True)
    stmt.write_text(STATEMENT, encoding="utf-8")
    res = _invoke(platform, "read_document", {"path": str(stmt)}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    marks = {m["key"]: m for m in turn.snapshot()[0]}
    assert {"48210", "3500"} <= set(marks), marks
    return marks


def _sidecar(path: Path) -> dict:
    return json.loads(doc_links.sidecar_path(path).read_text(encoding="utf-8"))


def _entry(path: Path) -> dict:
    return _sidecar(path)["written"][file_hash(path)]


def _paragraph_of(path: Path, words: str) -> int:
    """The canvas's ``p:<n>`` of the paragraph holding ``words``."""
    (block,) = [b for b in blocks_of(path)["blocks"] if b["id"].startswith("p:") and words in b["text"]]
    return int(block["id"][2:])


def _docx_bytes_hold(path: Path, needle: bytes) -> bool:
    """Does any part of the Word file (its text, its link targets) hold
    ``needle``? The text a reader gives back never shows a hyperlink's
    address, so a file's cleanliness is read from its bytes."""
    import zipfile

    with zipfile.ZipFile(path) as z:
        return any(needle in z.read(name) for name in z.namelist())


def _docx_is_clean(path: Path) -> bool:
    return not _docx_bytes_hold(path, b"#source/") and not _docx_bytes_hold(path, b"src_")


REPORT = ("# Year in review\n\nWages were [48,210.00](#source/" + FORGED + ") last year.\n\n"
          "Planned savings 7,777.77 next year.")


# --------------------------------------------------------------------------- #
# write_document
# --------------------------------------------------------------------------- #
def test_a_written_docx_links_the_figures_it_read_and_the_file_holds_no_link(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    res = _invoke(platform, "write_document", {"path": "report.docx", "content": REPORT},
                  _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    report = tmp_path / "report.docx"
    text = extract_text(report)
    # The file you send: the figure as words, no link, no record id, in its
    # text and in its bytes (a hyperlink's address is in the bytes only).
    assert "Wages were 48,210.00 last year." in text
    assert "#source" not in text and "src_" not in text and "](" not in text
    assert _docx_is_clean(report)
    side = doc_links.sidecar_path(report)
    assert side.is_file()
    data = _sidecar(report)
    assert data["kind"] == doc_links.SIDECAR_KIND and data["file"] == "report.docx"
    entry = _entry(report)
    assert entry["made_by"] == "write_document"
    # Only the figure the turn read; the forged id is never kept; the figure
    # nothing read (7,777.77) is not linked; the paragraph is the canvas's.
    assert [(f["shown"], f["key"], f["where"], f["ids"]) for f in entry["figures"]] == [
        ("48,210.00", "48210", {"paragraph": _paragraph_of(report, "Wages were")}, [marks["48210"]["id"]]),
    ]
    # The file beside holds no line of what was read.
    raw = side.read_text(encoding="utf-8")
    assert "Pay statement" not in raw and "Bonus" not in raw and FORGED not in raw
    # A tool that writes a file says where: the file beside, absolute.
    assert str(side.resolve()) in res.output


def test_with_no_record_no_file_beside_and_the_model_link_still_goes(tmp_path, client):
    platform = client.app.state.platform
    res = _invoke(platform, "write_document", {"path": "report.docx", "content": REPORT},
                  _ctx(tmp_path, platform, None))
    assert res.ok, res.error
    report = tmp_path / "report.docx"
    assert "#source" not in extract_text(report)
    assert _docx_is_clean(report)
    assert not doc_links.sidecar_path(report).exists()
    assert "sources.json" not in res.output


def test_a_turn_that_read_but_wrote_none_of_it_keeps_no_file_beside(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    res = _invoke(platform, "write_document", {"path": "notes.md", "content": "Savings 7,777.77 planned."},
                  _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert not doc_links.sidecar_path(tmp_path / "notes.md").exists()


def test_a_written_sheet_and_a_markdown_file_place_their_figures(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    res = _invoke(platform, "write_document", {
        "path": "pay.xlsx",
        "content": {"sheets": {"Pay": [["Item", "Amount"], ["Wages", 48210], ["Other", 999.25]]}},
    }, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    figs = _entry(tmp_path / "pay.xlsx")["figures"]
    assert [(f["key"], f["where"], f["ids"]) for f in figs] == [
        ("48210", {"sheet": "Pay", "cell": "B2"}, [marks["48210"]["id"]])]
    res = _invoke(platform, "write_document", {
        "path": "pay.md", "content": "# Pay\n\nBonus [3,500.00](#source/" + FORGED + ").\n\n```\n3,500.00\n```\n",
    }, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    md = (tmp_path / "pay.md").read_text(encoding="utf-8")
    assert "Bonus 3,500.00." in md and "#source" not in md
    figs = _entry(tmp_path / "pay.md")["figures"]
    # Line 3 of the new file; the same figure in code is the file's, but the
    # page links only words (the code line is placed, the linker skips it).
    assert [(f["shown"], f["where"]) for f in figs][0] == ("3,500.00", {"line": 3})


def test_a_written_pdf_places_its_figure_at_its_page_and_line(tmp_path, client):
    """A PDF is read back from the copy of its bytes (whose folder is
    removed after, the reader's handle closed or not) and placed by page and
    line, as a read of any PDF is."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    res = _invoke(platform, "write_document", {
        "path": "report.pdf", "content": f"# Pay\n\nWages were [48,210.00](#source/{FORGED}) last year.\n"},
        _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    pdf = tmp_path / "report.pdf"
    assert b"#source/" not in pdf.read_bytes() and FORGED.encode() not in pdf.read_bytes()
    assert "Wages were 48,210.00 last year." in extract_text(pdf) and "#source" not in extract_text(pdf)
    (fig,) = _entry(pdf)["figures"]
    assert fig["shown"] == "48,210.00" and fig["ids"] == [marks["48210"]["id"]]
    assert fig["where"].get("page") == 1 and isinstance(fig["where"].get("line"), int)


def test_a_record_of_the_written_file_itself_is_never_its_own_source(tmp_path, client):
    """The turn read the report, then wrote it again: the figure it read
    there is the file's own, never where the new figure came from."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    ctx = _ctx(tmp_path, platform, turn)
    (tmp_path / "pay.md").write_text("Wages 48,210.00.\n", encoding="utf-8")
    assert _invoke(platform, "read_document", {"path": str(tmp_path / "pay.md")}, ctx).ok
    assert [m["key"] for m in turn.snapshot()[0]] == ["48210"]
    assert _invoke(platform, "write_document", {"path": "pay.md", "content": "Wages 48,210.00 in all.\n"}, ctx).ok
    assert not doc_links.sidecar_path(tmp_path / "pay.md").exists()


def test_a_link_never_names_the_written_file_among_its_records(tmp_path, client):
    """The turn read the report AND the statement, both holding 48,210.00,
    then wrote the report again: the figure links to the statement only,
    never to the report's own earlier words."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    ctx = _ctx(tmp_path, platform, turn)
    (tmp_path / "pay.md").write_text("Wages 48,210.00.\n", encoding="utf-8")
    assert _invoke(platform, "read_document", {"path": str(tmp_path / "pay.md")}, ctx).ok
    _read_statement(tmp_path, platform, turn)
    by_path = {Path(m["path"]).name: m["id"] for m in turn.snapshot()[0] if m["key"] == "48210"}
    assert set(by_path) == {"pay.md", "statement.txt"}
    assert _invoke(platform, "write_document", {"path": "pay.md", "content": "Wages 48,210.00 in all.\n"}, ctx).ok
    assert [f["ids"] for f in _entry(tmp_path / "pay.md")["figures"]] == [[by_path["statement.txt"]]]


def test_a_figure_in_a_written_table_links_at_the_canvas_cell(tmp_path, client):
    """The place of a figure in a Word table is the row and column the canvas
    draws (``rows[row - 1][col - 1]`` of its ``t:<n>`` block)."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    content = "# Pay\n\n| Item | Amount |\n|---|---|\n| Wages | 48,210.00 |\n| Bonus | 3,500.00 |\n"
    assert _invoke(platform, "write_document", {"path": "pay.docx", "content": content},
                   _ctx(tmp_path, platform, turn)).ok
    report = tmp_path / "pay.docx"
    figs = {f["shown"]: f for f in _entry(report)["figures"]}
    assert set(figs) == {"48,210.00", "3,500.00"}
    assert figs["48,210.00"]["ids"] == [marks["48210"]["id"]]
    tables = {b["id"]: b for b in blocks_of(report)["blocks"] if b["id"].startswith("t:")}
    for shown, f in figs.items():
        w = f["where"]
        assert set(w) == {"table", "row", "col"}, w
        assert tables[f"t:{w['table']}"]["rows"][w["row"] - 1][w["col"] - 1] == shown
    r = client.get("/documents/blocks", params={"path": str(report)})
    assert r.status_code == 200, r.text
    assert sorted((ln["shown"], ln["block"]) for ln in r.json()["links"]) == [("3,500.00", "t:1"), ("48,210.00", "t:1")]


def test_a_total_worked_out_in_the_turn_links_to_how_it_was_worked_out(tmp_path, client):
    """A record is any of the turn's: a total worked out with the calculator
    (30-b) links to its calculation, never to a guess."""
    from iron_jarvis.documents.sources import CALC

    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    ctx = _ctx(tmp_path, platform, turn)
    _read_statement(tmp_path, platform, turn)
    assert _invoke(platform, "calculate", {"expressions": ["=48210+3500"]}, ctx).ok
    (calc,) = [m for m in turn.snapshot()[0] if m["kind"] == CALC]
    assert calc["key"] == "51710"
    assert _invoke(platform, "write_document", {"path": "sum.md", "content": "Total 51,710.00 for the year.\n"}, ctx).ok
    assert [(f["shown"], f["ids"]) for f in _entry(tmp_path / "sum.md")["figures"]] == [("51,710.00", [calc["id"]])]


def test_an_existing_file_beside_that_is_not_ours_is_never_written_over(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    side = doc_links.sidecar_path(tmp_path / "report.docx")
    side.write_text('{"mine": true}', encoding="utf-8")
    res = _invoke(platform, "write_document", {"path": "report.docx", "content": REPORT},
                  _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert side.read_text(encoding="utf-8") == '{"mine": true}'
    assert "sources.json" not in res.output


def test_write_file_is_not_a_door_its_bytes_stay_exactly_as_written(tmp_path, client):
    """``write_file`` writes code and text exactly (a test file or a rules
    page may hold such links on purpose): nothing is taken out, nothing is
    kept beside it."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    res = _invoke(platform, "write_file", {"path": "notes.md", "content": REPORT}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == REPORT
    assert not doc_links.sidecar_path(tmp_path / "notes.md").exists()


# --------------------------------------------------------------------------- #
# docx_edit and excel_apply_spec
# --------------------------------------------------------------------------- #
def _letter(path: Path) -> Path:
    from docx import Document

    doc = Document()
    doc.add_paragraph("Dear reader,")
    doc.add_paragraph("Wages: TBD")
    doc.add_paragraph("Ref 48,210.00 TBC")
    doc.save(str(path))
    return path


def test_docx_edit_links_only_what_its_operations_wrote(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    _letter(tmp_path / "letter.docx")
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "Wages: TBD", "replace": "Wages: [48,210.00](#source/" + FORGED + ")"},
        {"op": "insert_after", "anchor": "Dear reader", "text": "Bonus 3,500.00 this year."},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "letter (edited).docx"
    text = extract_text(out)
    assert "Wages: 48,210.00" in text and "#source" not in text
    assert _docx_is_clean(out)
    figs = _entry(out)["figures"]
    got = sorted((f["shown"], f["where"]["paragraph"], tuple(f["ids"])) for f in figs)
    # "Ref 48,210.00 TBC" was in the letter already, the same value the edit
    # wrote elsewhere: the user's own figure is never said to come from the
    # statement. Only the paragraphs the edit made link.
    assert got == sorted([
        ("48,210.00", _paragraph_of(out, "Wages:"), (marks["48210"]["id"],)),
        ("3,500.00", _paragraph_of(out, "Bonus"), (marks["3500"]["id"],)),
    ])
    assert _paragraph_of(out, "Ref") not in {f["where"]["paragraph"] for f in figs}
    assert _entry(out)["made_by"] == "docx_edit"


def test_docx_edit_links_a_table_cell_it_changed_never_one_it_left(tmp_path, client):
    """A table cell is compared at its own place: the cell the edit set
    links, the cell that already held the same value does not."""
    from docx import Document

    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    doc = Document()
    doc.add_paragraph("Pay")
    table = doc.add_table(rows=3, cols=2)
    for r, (a, b) in enumerate([("Item", "Amount"), ("Fee", "48,210.00"), ("Wages", "TBD")]):
        table.cell(r, 0).text, table.cell(r, 1).text = a, b
    doc.save(str(tmp_path / "pay.docx"))
    res = _invoke(platform, "docx_edit", {"path": "pay.docx", "operations": [
        {"op": "set_cell", "table": 1, "row": 3, "column": 2, "value": "48,210.00"}]},
        _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    figs = _entry(tmp_path / "pay (edited).docx")["figures"]
    assert [(f["where"], f["ids"]) for f in figs] == [
        ({"table": 1, "row": 3, "col": 2}, [marks["48210"]["id"]])]


def _doc_of(path: Path, parts: list) -> Path:
    """A Word file of ``parts``: a string is a paragraph, a list of rows is a
    table."""
    from docx import Document

    doc = Document()
    for part in parts:
        if isinstance(part, str):
            doc.add_paragraph(part)
            continue
        table = doc.add_table(rows=len(part), cols=len(part[0]))
        for r, row in enumerate(part):
            for c, words in enumerate(row):
                table.cell(r, c).text = words
    doc.save(str(path))
    return path


def _table_holding(path: Path, words: str) -> int:
    """The canvas's ``t:<n>`` of the table holding ``words``."""
    (block,) = [b for b in blocks_of(path)["blocks"] if b["id"].startswith("t:") and words in b["text"]]
    return int(block["id"][2:])


def _replace_block(platform, ctx, path: Path, block: str, markdown: str, scoped: bool) -> Path:
    """``docx_edit``'s ``replace_block`` on ``path``, by the canvas's door
    (``scope_blocks``: the file is changed where it is) or by operations
    alone (written to ``<name> (edited).docx``). Answers the file written."""
    args: dict = {"path": path.name, "operations": [{"op": "replace_block", "block": block, "markdown": markdown}]}
    if scoped:
        args["scope_blocks"] = [block]
    res = _invoke(platform, "docx_edit", args, ctx)
    assert res.ok, res.error
    return path if scoped else path.with_name(f"{path.stem} (edited).docx")


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_an_edit_that_adds_a_table_never_links_a_later_table_it_left(tmp_path, client, scoped):
    """A paragraph turned into a table moves every later table's number: the
    user's own table, left alone, is still the same table by its words, so
    its figure (the same value) never links; the new table's figure does."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", ["Summary: to follow", "Notes", [["Item", "Amount"], ["Fee", "48,210.00"]]])
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, f"p:{_paragraph_of(pay, 'Summary')}",
                         "| Item | Amount |\n|---|---|\n| Wages | 48,210.00 |", scoped)
    assert (_table_holding(out, "Wages"), _table_holding(out, "Fee")) == (1, 2)  # the user's table moved
    assert [(f["where"], f["ids"]) for f in _entry(out)["figures"]] == [
        ({"table": 1, "row": 2, "col": 2}, [marks["48210"]["id"]])]


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_an_edit_that_turns_a_table_into_words_never_links_a_later_table_it_left(tmp_path, client, scoped):
    """The reverse: a table replaced by a paragraph moves every later table
    up a number. The user's table that moved into its place holds the same
    value the edit wrote, and is never linked; the new paragraph is."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", [
        "Pay", [["Item", "Amount"], ["Wages", "TBD"]], "Between", [["Item", "Amount"], ["Fee", "48,210.00"]]])
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, f"t:{_table_holding(pay, 'Wages')}",
                         "Wages came to 48,210.00 this year.", scoped)
    assert _table_holding(out, "Fee") == 1  # the user's table moved up
    assert [(f["where"], f["ids"]) for f in _entry(out)["figures"]] == [
        ({"paragraph": _paragraph_of(out, "Wages came")}, [marks["48210"]["id"]])]


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_a_table_replaced_by_a_bigger_one_links_its_new_cells(tmp_path, client, scoped):
    """A table replaced by one of another size: the row whose words the
    edit changed links its new figure, and the row it added would too."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", ["Pay", [["Item", "Amount"], ["Wages", "TBD"]]])
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, "t:1",
                         "| Item | Amount |\n|---|---|\n| Other | 1.25 |\n| Wages | 48,210.00 |", scoped)
    assert [(f["where"], f["ids"]) for f in _entry(out)["figures"]] == [
        ({"table": 1, "row": 3, "col": 2}, [marks["48210"]["id"]])]


def test_a_table_changed_in_place_beside_a_new_table_links_only_the_cell_it_set(tmp_path, client):
    """One edit sets a cell of the user's table AND puts a new table of the
    same size before it: the changed table is matched to the one it was by
    its words (never by its number, never by order), so only the cell it set
    links there, never the cell that already held the same value."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", [
        "Summary: to follow", "Notes", [["Item", "Amount"], ["Fee", "48,210.00"], ["Wages", "TBD"]]])
    res = _invoke(platform, "docx_edit", {"path": "pay.docx", "operations": [
        {"op": "set_cell", "table": 1, "row": 3, "column": 2, "value": "48,210.00"},
        {"op": "replace_block", "block": f"p:{_paragraph_of(pay, 'Summary')}",
         "markdown": "| Item | Amount |\n|---|---|\n| Bonus | 3,500.00 |\n| Other | 1.25 |"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "pay (edited).docx"
    assert (_table_holding(out, "Bonus"), _table_holding(out, "Fee")) == (1, 2)
    got = sorted((f["shown"], tuple(sorted(f["where"].items())), tuple(f["ids"])) for f in _entry(out)["figures"])
    assert got == sorted([
        ("3,500.00", (("col", 2), ("row", 2), ("table", 1)), (marks["3500"]["id"],)),
        ("48,210.00", (("col", 2), ("row", 3), ("table", 2)), (marks["48210"]["id"],)),
    ])


# A figure the user's document already held, carried into what a change
# rewrote, is the user's: each case of that kind, one test each.
def _links(out: Path) -> list:
    path = doc_links.sidecar_path(out)
    if not path.exists() or file_hash(out) not in _sidecar(out)["written"]:
        return []
    return sorted((tuple(sorted(f["where"].items())), tuple(f["ids"])) for f in _entry(out)["figures"])


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_a_table_rebuilt_with_a_row_added_never_links_the_rows_it_wrote_again(tmp_path, client, scoped):
    """The usual "add a row" change on the canvas: the table is written
    again with one more row, and the user's own row, written again word for
    word, holds the same value as the new row. Only the new row links."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", ["Pay", [["Item", "Amount"], ["Fee", "48,210.00"]]])
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, "t:1",
                         "| Item | Amount |\n|---|---|\n| Fee | 48,210.00 |\n| Wages | 48,210.00 |", scoped)
    assert _links(out) == [((("col", 2), ("row", 3), ("table", 1)), (marks["48210"]["id"],))]


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_a_table_rebuilt_with_a_row_taken_away_links_only_the_row_it_changed(tmp_path, client, scoped):
    """The reverse: one row taken away and one filled in. The user's row
    left as it was never links; the row filled in does."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", [
        "Pay", [["Item", "Amount"], ["Fee", "48,210.00"], ["Wages", "TBD"], ["Other", "5.00"]]])
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, "t:1",
                         "| Item | Amount |\n|---|---|\n| Fee | 48,210.00 |\n| Wages | 48,210.00 |", scoped)
    assert _links(out) == [((("col", 2), ("row", 3), ("table", 1)), (marks["48210"]["id"],))]


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_a_row_written_twice_word_for_word_never_links(tmp_path, client, scoped):
    """A row whose words the document already held, written again (here a
    second copy), is never linked: the user's words are not the edit's."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", ["Pay", [["Item", "Amount"], ["Fee", "48,210.00"]]])
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, "t:1",
                         "| Item | Amount |\n|---|---|\n| Fee | 48,210.00 |\n| Fee | 48,210.00 |", scoped)
    assert extract_text(out).count("48,210.00") == 2
    assert _links(out) == []


def test_a_word_changed_in_the_users_paragraph_never_links_its_figure(tmp_path, client):
    """One edit fills in "Wages: TBD" with the figure it read AND changes a
    word in the user's own "Ref 48,210.00 TBC": that paragraph is rewritten,
    but its figure was the user's. Only the paragraph filled in links."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    _letter(tmp_path / "letter.docx")
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "Wages: TBD", "replace": "Wages: 48,210.00"},
        {"op": "replace", "find": "TBC", "replace": "to be confirmed"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "letter (edited).docx"
    assert "Ref 48,210.00 to be confirmed" in extract_text(out)
    assert _links(out) == [((("paragraph", _paragraph_of(out, "Wages:")),), (marks["48210"]["id"],))]


def test_a_new_paragraph_before_the_users_rewritten_one_is_the_one_that_links(tmp_path, client):
    """A paragraph added AND a word changed in the user's paragraph after
    it: the rewritten paragraph is paired with the one it was by its words,
    never by order, so the new paragraph links and the user's does not."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    _doc_of(tmp_path / "letter.docx", ["Dear reader,", "Ref 48,210.00 TBC"])
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "insert_after", "anchor": "Dear reader", "text": "Wages 48,210.00 this year."},
        {"op": "replace", "find": "TBC", "replace": "to be confirmed"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "letter (edited).docx"
    assert _links(out) == [((("paragraph", _paragraph_of(out, "Wages")),), (marks["48210"]["id"],))]


def test_a_figure_the_edit_moved_from_one_paragraph_to_another_never_links(tmp_path, client):
    """The user's figure taken out of one paragraph and put in another: the
    edit added no copy of the value, so it never links, whichever earlier
    paragraph the rewritten one is paired with."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    _doc_of(tmp_path / "letter.docx", ["Fee: 48,210.00", "Wages: TBD"])
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "Fee: 48,210.00", "replace": "Fee: see below"},
        {"op": "replace", "find": "Wages: TBD", "replace": "Wages: TBD; fee 48,210.00"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "letter (edited).docx"
    assert "fee 48,210.00" in extract_text(out)
    assert _links(out) == []


def test_a_cell_whose_words_changed_keeps_the_users_figure_unlinked(tmp_path, client):
    """In a table changed in place, a cell whose words the edit changed but
    which held the same value is the user's; the cell filled in links. In a
    row of as many cells as before, a cell is compared with the same column
    only: the value next to it does not stop it linking."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    _doc_of(tmp_path / "pay.docx", ["Pay", [
        ["Item", "Amount", "Paid"], ["Fee", "48,210.00", "TBD"], ["Wages", "TBD", "no"]]])
    res = _invoke(platform, "docx_edit", {"path": "pay.docx", "operations": [
        {"op": "set_cell", "table": 1, "row": 2, "column": 2, "value": "48,210.00 due"},
        {"op": "set_cell", "table": 1, "row": 2, "column": 3, "value": "48,210.00"},
        {"op": "set_cell", "table": 1, "row": 3, "column": 2, "value": "48,210.00"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "pay (edited).docx"
    assert _links(out) == sorted([
        ((("col", 3), ("row", 2), ("table", 1)), (marks["48210"]["id"],)),
        ((("col", 2), ("row", 3), ("table", 1)), (marks["48210"]["id"],)),
    ])


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
@pytest.mark.parametrize("parts,block,markdown", (
    (["Pay", [["Item", "Amount"], ["Fee", "48,210.00"]]], "t:1", "Fee came to 48,210.00 this year."),
    (["Pay", "Fee 48,210.00 paid"], "p:2", "| Item | Amount |\n|---|---|\n| Fee | 48,210.00 |"),
), ids=("table-into-words", "words-into-a-table"))
def test_the_users_figure_carried_into_another_kind_of_block_never_links(
        tmp_path, client, scoped, parts, block, markdown):
    """A table turned into words, or words into a table, carrying the
    user's own figure: the edit added no copy of it, so it never links."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", parts)
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, block, markdown, scoped)
    assert "48,210.00" in extract_text(out)
    assert _links(out) == []


def test_a_markdown_line_rewritten_keeps_the_users_figure_unlinked(tmp_path, client):
    """The same in a markdown file changed on the canvas: of two lines
    rewritten, only the one the change filled in links."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    md = tmp_path / "letter.md"
    md.write_text("Wages: TBD\n\nRef 48,210.00 TBC\n", encoding="utf-8")
    res = _invoke(platform, "docx_edit", {"path": "letter.md", "scope_blocks": ["l:1-1", "l:3-3"], "operations": [
        {"op": "replace_block", "block": "l:1-1", "markdown": "Wages: 48,210.00"},
        {"op": "replace_block", "block": "l:3-3", "markdown": "Ref 48,210.00 to be confirmed"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert md.read_text(encoding="utf-8") == "Wages: 48,210.00\n\nRef 48,210.00 to be confirmed\n"
    assert _links(md) == [((("line", 1),), (marks["48210"]["id"],))]


# The same paragraph, row or line held TWICE, one copy rewritten: its twin is
# still in the file word for word, yet the change took one copy of the value
# away. Copies are counted over the whole file, place by place.
def _last_block(path: Path, kind: str, words: str) -> str:
    """The canvas id of the LAST ``kind`` block (``p`` or ``t``) holding
    ``words`` (a document holding the same words twice)."""
    return [b["id"] for b in blocks_of(path)["blocks"] if b["id"].startswith(f"{kind}:") and words in b["text"]][-1]


TWIN_TABLES = ["Detail", [["Item", "Amount"], ["Total", "48,210.00"]],
               "Summary", [["Item", "Amount"], ["Total", "48,210.00"]]]


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_one_of_two_twin_paragraphs_rewritten_never_links_the_users_figure(tmp_path, client, scoped):
    """A paragraph the document holds twice, one copy rewritten with the
    user's own figure carried over: no copy of the value was added."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    letter = _doc_of(tmp_path / "letter.docx", ["Dear reader,", "Fee 48,210.00", "Notes", "Fee 48,210.00"])
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), letter, _last_block(letter, "p", "Fee"),
                         "Wages 48,210.00", scoped)
    text = extract_text(out)
    assert text.count("48,210.00") == 2 and "Wages 48,210.00" in text
    assert _links(out) == []


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_one_of_two_twin_table_rows_rewritten_never_links_the_users_figure(tmp_path, client, scoped):
    """A summary table repeating a detail table's total row: the summary
    rewritten, its total carried over. No copy of the value was added."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", TWIN_TABLES)
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, "t:2",
                         "| Item | Amount |\n|---|---|\n| Sum | 48,210.00 |", scoped)
    assert extract_text(out).count("48,210.00") == 2
    assert _links(out) == []


def test_one_of_two_twin_markdown_lines_rewritten_never_links_the_users_figure(tmp_path, client):
    """The same in a markdown file changed on the canvas."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    md = tmp_path / "letter.md"
    md.write_text("Fee 48,210.00\n\nNotes\n\nFee 48,210.00\n", encoding="utf-8")
    res = _invoke(platform, "docx_edit", {"path": "letter.md", "scope_blocks": ["l:5-5"], "operations": [
        {"op": "replace_block", "block": "l:5-5", "markdown": "Wages 48,210.00"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert md.read_text(encoding="utf-8") == "Fee 48,210.00\n\nNotes\n\nWages 48,210.00\n"
    assert _links(md) == []


def test_a_twin_rewritten_beside_a_heading_renamed_never_links_the_users_figure(tmp_path, client):
    """The whole-file count is the gate, whatever the pairing: a heading
    renamed to words its twin's twin shares more of ("Fee") is paired with
    that twin, so the rewritten twin pairs with nothing; still no copy of
    the value was added, so nothing links."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    letter = _doc_of(tmp_path / "letter.docx", ["Fee 48,210.00", "Notes", "Fee 48,210.00"])
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "Notes", "replace": "Fee"},
        {"op": "replace_block", "block": _last_block(letter, "p", "Fee"), "markdown": "Wages 48,210.00"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "letter (edited).docx"
    assert [b["text"] for b in blocks_of(out)["blocks"]] == ["Fee 48,210.00", "Fee", "Wages 48,210.00"]
    assert _links(out) == []


@pytest.mark.parametrize("scoped", (True, False), ids=("canvas", "operations"))
def test_a_twin_row_rewritten_beside_a_new_row_links_only_the_new_row(tmp_path, client, scoped):
    """One of two twin total rows rewritten AND a row added with the same
    value: the change added ONE copy. The rewritten row is paired with the
    copy it took away (copies counted one by one, the nearer first), so the
    new row links and the user's row it rewrote does not."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    pay = _doc_of(tmp_path / "pay.docx", TWIN_TABLES)
    out = _replace_block(platform, _ctx(tmp_path, platform, turn), pay, "t:2",
                         "| Item | Amount |\n|---|---|\n| Sum | 48,210.00 |\n| Wages | 48,210.00 |", scoped)
    assert extract_text(out).count("48,210.00") == 3
    assert _links(out) == [((("col", 2), ("row", 3), ("table", 2)), (marks["48210"]["id"],))]


def test_past_the_pairs_it_weighs_a_rewritten_place_links_nothing(tmp_path, client, monkeypatch):
    """Too many rewritten and earlier places to weigh: no rewritten place
    links (never a link the user's own figure does not deserve)."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    _letter(tmp_path / "letter.docx")
    monkeypatch.setattr(doc_links, "MAX_PAIRS", 1)
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "Wages: TBD", "replace": "Wages: 48,210.00"},
        {"op": "replace", "find": "TBC", "replace": "to be confirmed"},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert _links(tmp_path / "letter (edited).docx") == []


def test_places_with_no_words_are_not_counted_against_the_pairs_it_weighs(monkeypatch):
    """Blank rows and lines pair with nothing, so a table with many blank
    rows, one taken away, never pushes a change past ``MAX_PAIRS``."""
    from collections import Counter

    unit = doc_links._Unit
    made = [unit(("p", 1), ("Wages 48,210.00",), 0)]
    gone = [unit(("p", 1), ("Fee 48,210.00",), 0)] + [unit(("t", 1, r), ("", ""), r) for r in range(1, 50)]
    monkeypatch.setattr(doc_links, "MAX_PAIRS", 1)
    assert doc_links._pairs(made, gone, Counter(v.same for v in gone)) == {("p", 1): gone[0]}


def test_a_canvas_change_of_a_selected_part_keeps_its_links(tmp_path, client):
    """The canvas's own door (``scope_blocks``): the part rebuilt with a
    figure the turn read keeps its link; the part left alone does not."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    letter = _letter(tmp_path / "letter.docx")
    block = f"p:{_paragraph_of(letter, 'Wages: TBD')}"
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "scope_blocks": [block], "operations": [
        {"op": "replace_block", "block": block, "markdown": f"Wages: [48,210.00](#source/{FORGED})"}]},
        _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert "Everything else in the file is unchanged" in res.output
    assert _docx_is_clean(letter)
    figs = _entry(letter)["figures"]
    assert [(f["shown"], f["where"], f["ids"]) for f in figs] == [
        ("48,210.00", {"paragraph": _paragraph_of(letter, "Wages:")}, [marks["48210"]["id"]])]
    assert _entry(letter)["made_by"] == "docx_edit"
    assert str(doc_links.sidecar_path(letter).resolve()) in res.output


def test_docx_edit_that_wrote_no_read_figure_keeps_nothing(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    _letter(tmp_path / "letter.docx")
    # The letter holds 48,210.00 already, but this edit only wrote words: a
    # figure in what an operation FINDS (its anchor) is not one it wrote.
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "TBC", "replace": "to be confirmed"},
        {"op": "insert_after", "anchor": "Ref 48,210.00", "text": "A new line."}]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert not doc_links.sidecar_path(tmp_path / "letter (edited).docx").exists()


def test_docx_edit_never_links_a_read_figure_it_did_not_write(tmp_path, client):
    """The letter already holds 48,210.00, which the turn read too; the edit
    wrote 3,500.00 only. Only what the call wrote is linked."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    _letter(tmp_path / "letter.docx")
    res = _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "insert_after", "anchor": "Dear reader", "text": "Bonus 3,500.00 this year."},
    ]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    out = tmp_path / "letter (edited).docx"
    assert "Ref 48,210.00" in extract_text(out)
    assert [(f["shown"], f["ids"]) for f in _entry(out)["figures"]] == [("3,500.00", [marks["3500"]["id"]])]


def test_excel_apply_spec_links_only_the_cells_it_wrote(tmp_path, client):
    from openpyxl import Workbook

    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["B5"] = 48210  # the same value, typed in before: not this call's
    wb.save(str(tmp_path / "summary.xlsx"))
    res = _invoke(platform, "excel_apply_spec", {"path": "summary.xlsx", "spec": {
        "sheet": "Summary", "cells": {"B2": {"formula": "=48210"}, "B3": {"formula": "=1000+2.5"}}}},
        _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    figs = _entry(tmp_path / "summary.xlsx")["figures"]
    assert [(f["where"], f["ids"]) for f in figs] == [({"sheet": "Summary", "cell": "B2"}, [marks["48210"]["id"]])]
    assert _entry(tmp_path / "summary.xlsx")["made_by"] == "excel_apply_spec"


def test_excel_apply_spec_never_links_a_cell_that_already_held_the_value(tmp_path, client):
    """A cell the spec writes again that already held the same value (typed
    in, or a formula's kept result) is the user's; a cell that held another
    value links."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    ctx = _ctx(tmp_path, platform, turn)
    # The user's workbook: B2 typed in, B3 a formula with its result kept.
    assert _invoke(platform, "write_document", {"path": "summary.xlsx", "content": {"sheets": {"Summary": [
        ["Item", "Amount"], ["Wages", 48210], ["Fee", "=48000+210"], ["Bonus", 1]]}}}, ctx).ok
    doc_links.sidecar_path(tmp_path / "summary.xlsx").unlink()
    res = _invoke(platform, "excel_apply_spec", {"path": "summary.xlsx", "spec": {"sheet": "Summary", "cells": {
        "B2": {"formula": "=48000+210"}, "B3": {"formula": "=48000+210"}, "B4": {"formula": "=48210"}}}}, ctx)
    assert res.ok, res.error
    assert [(f["where"], f["ids"]) for f in _entry(tmp_path / "summary.xlsx")["figures"]] == [
        ({"sheet": "Summary", "cell": "B4"}, [marks["48210"]["id"]])]


def test_excel_apply_spec_writes_a_figure_link_in_its_spec_as_words(tmp_path, client):
    """A link a model put in a formula or a chart title is turned back into
    its words before the workbook is written: the file holds none."""
    import zipfile

    from openpyxl import load_workbook

    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    res = _invoke(platform, "excel_apply_spec", {"path": "book.xlsx", "spec": {
        "sheet": "Pay", "cells": {
            "B2": {"formula": f"=[48210](#source/{FORGED})+0"},
            "B3": {"formula": f'="Wages [48,210.00](#source/{FORGED})"'}}}},
        _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    ws = load_workbook(str(tmp_path / "book.xlsx"))["Pay"]
    assert ws["B2"].value == "=48210+0"
    assert ws["B3"].value == '="Wages 48,210.00"'
    with zipfile.ZipFile(tmp_path / "book.xlsx") as z:
        assert not any(b"#source/" in z.read(n) or FORGED.encode() in z.read(n) for n in z.namelist())


def test_a_file_written_again_while_its_figures_are_read_keeps_no_links_for_it(tmp_path, client, monkeypatch):
    """Two writes of one file at once: the figures are read from one read of
    the bytes and kept under THEIR hash only while the file still holds
    them, so one call's links never land under the other's bytes."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    ctx = _ctx(tmp_path, platform, turn)
    real = doc_links.figures_in_file
    target = tmp_path / "pay.md"
    seen: list[str] = []

    def another_write_meanwhile(path):
        seen.append(str(path))
        # The other call's bytes, holding the same figure at another place.
        target.write_text("Total so far\n48,210.00 again.\n", encoding="utf-8")
        return real(path)

    monkeypatch.setattr(doc_links, "figures_in_file", another_write_meanwhile)
    res = _invoke(platform, "write_document", {"path": "pay.md", "content": "Wages 48,210.00 in all.\n"}, ctx)
    assert res.ok, res.error
    # The figures were read from a copy of the bytes this call wrote, never
    # from the file itself, and nothing was kept: not under the other bytes,
    # not under these (the file no longer holds them).
    assert seen and all(Path(p).resolve() != target.resolve() for p in seen)
    assert target.read_text(encoding="utf-8") == "Total so far\n48,210.00 again.\n"
    assert not doc_links.sidecar_path(target).exists()
    assert "sources.json" not in res.output


def test_a_copy_that_could_not_be_removed_is_logged_and_removed_by_a_later_write(
        tmp_path, client, monkeypatch, caplog):
    """The figures are read from a copy of the written bytes (it may be a
    client's document) in the temp folder. When it cannot be removed (a
    scanner held it), the links are still kept, the log says so, and a
    later write removes it once it is an hour old; nothing else in the temp
    folder is touched."""
    import logging
    import os
    import shutil
    import time

    root = tmp_path / "temp"
    root.mkdir()
    monkeypatch.setattr(doc_links, "_copy_root", lambda: str(root))
    monkeypatch.setattr(doc_links, "_last_sweep", [0.0])
    not_ours = root / "ij-other"
    not_ours.mkdir()
    real = shutil.rmtree
    held: list[Path] = []

    def held_once(path, *a, **kw):
        p = Path(path)
        if not held and p.parent == root and p.name.startswith(doc_links.COPY_PREFIX):
            held.append(p)
            raise PermissionError("held by another program")
        return real(path, *a, **kw)

    monkeypatch.setattr(shutil, "rmtree", held_once)
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    ctx = _ctx(tmp_path, platform, turn)

    def write(words: str) -> None:
        monkeypatch.setattr(doc_links, "_last_sweep", [0.0])
        assert _invoke(platform, "write_document", {"path": "pay.md", "content": words}, ctx).ok

    with caplog.at_level(logging.WARNING, logger=doc_links.log.name):
        write("Wages 48,210.00 in all.\n")
    assert len(held) == 1 and held[0].is_dir()
    assert any("could not remove the copy" in rec.getMessage() for rec in caplog.records)
    assert [f["shown"] for f in _entry(tmp_path / "pay.md")["figures"]] == ["48,210.00"]
    write("Wages 48,210.00 again.\n")  # within the hour: left (it may still be held)
    assert held[0].is_dir()
    old = time.time() - doc_links.STALE_COPY_SECONDS - 60
    os.utime(held[0], (old, old))
    os.utime(not_ours, (old, old))  # as old, but not a copy: never touched
    write("Wages 48,210.00 once more.\n")
    assert not held[0].exists()
    assert sorted(p.name for p in root.iterdir()) == ["ij-other"]


def test_the_copies_have_a_folder_of_their_own_and_only_it_is_looked_through(tmp_path, client, monkeypatch):
    """The system's temp folder can hold a million entries: the copies are
    made in a folder of their own inside it, and a write's sweep looks
    through that folder only, never the temp folder itself."""
    import os
    import tempfile

    temp = tmp_path / "system-temp"
    temp.mkdir()
    (temp / "someone-elses-file.tmp").write_text("x", encoding="utf-8")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp))
    monkeypatch.setattr(doc_links, "_last_sweep", [0.0])
    scanned: list[str] = []
    made: list[str] = []
    real_scandir, real_mkdtemp = os.scandir, tempfile.mkdtemp

    def scandir(path=".", *a, **kw):
        scanned.append(os.path.normcase(os.path.abspath(str(path))))
        return real_scandir(path, *a, **kw)

    def mkdtemp(*a, **kw):
        out = real_mkdtemp(*a, **kw)
        made.append(out)
        return out

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(tempfile, "mkdtemp", mkdtemp)
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    assert _invoke(platform, "write_document", {"path": "pay.md", "content": "Wages 48,210.00 in all.\n"},
                   _ctx(tmp_path, platform, turn)).ok
    own = temp / doc_links.copy_folder_name()
    assert [f["shown"] for f in _entry(tmp_path / "pay.md")["figures"]] == ["48,210.00"]
    assert made and all(Path(m).parent == own for m in made), made
    assert os.path.normcase(os.path.abspath(str(own))) in scanned
    assert os.path.normcase(os.path.abspath(str(temp))) not in scanned
    assert sorted(p.name for p in temp.iterdir()) == [doc_links.copy_folder_name(), "someone-elses-file.tmp"]


def test_where_the_temp_folder_is_shared_each_account_has_its_own_copy_folder(
        tmp_path, client, monkeypatch, caplog):
    """On Linux the temp folder (``/tmp``) is every account's: the copies go
    in a folder named for this account, and a folder of that name another
    account made (or a link) is refused: no copy is put in it, the write
    goes on, and only its links are not kept."""
    import logging
    import os
    import tempfile

    temp = tmp_path / "shared-temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(temp))
    monkeypatch.setattr(doc_links, "_last_sweep", [0.0])
    me = os.stat(tmp_path).st_uid  # the owner of what this process makes (0 on Windows)
    monkeypatch.setattr(doc_links, "_account", lambda: me)
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    ctx = _ctx(tmp_path, platform, turn)
    assert doc_links.copy_folder_name() == f"ij-links-u{me}"
    assert _invoke(platform, "write_document", {"path": "pay.md", "content": "Wages 48,210.00 in all.\n"}, ctx).ok
    assert [f["shown"] for f in _entry(tmp_path / "pay.md")["figures"]] == ["48,210.00"]
    assert sorted(p.name for p in temp.iterdir()) == [f"ij-links-u{me}"]
    # Another account's folder of the name this account would use.
    other = me + 1
    monkeypatch.setattr(doc_links, "_account", lambda: other)
    theirs = temp / f"ij-links-u{other}"
    theirs.mkdir()
    with caplog.at_level(logging.WARNING, logger=doc_links.log.name):
        res = _invoke(platform, "write_document", {"path": "other.md", "content": "Wages 48,210.00 here.\n"}, ctx)
    assert res.ok, res.error
    assert (tmp_path / "other.md").read_text(encoding="utf-8") == "Wages 48,210.00 here.\n"
    assert not doc_links.sidecar_path(tmp_path / "other.md").exists()
    assert list(theirs.iterdir()) == []
    assert any("could not keep the figure links" in rec.getMessage() for rec in caplog.records)


def test_no_door_cleans_or_keys_on_the_event_loop(tmp_path, client, monkeypatch):
    """Cleaning and keying walk every string of what a call wrote (a
    40,000-row workbook is a second of work): each door does them on its
    worker thread, never on the daemon's loop."""
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    ctx = _ctx(tmp_path, platform, turn)
    calls: dict[str, int] = {}
    on_loop: list[str] = []

    def watch(name):
        real = getattr(doc_links, name)

        def wrapped(*a, **kw):
            calls[name] = calls.get(name, 0) + 1
            try:
                asyncio.get_running_loop()
                on_loop.append(name)
            except RuntimeError:
                pass
            return real(*a, **kw)

        monkeypatch.setattr(doc_links, name, wrapped)

    for name in ("clean", "written_keys", "linkable_keys", "place_texts", "figures_in_file", "before_write"):
        watch(name)
    link = f"[48,210.00](#source/{FORGED})"
    assert _invoke(platform, "write_document", {"path": "report.docx", "content": f"Wages {link}.",
                                                "options": {"subtitle": f"Pay {link}"}}, ctx).ok
    letter = _letter(tmp_path / "letter.docx")
    assert _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "TBD", "replace": link}]}, ctx).ok
    block = f"p:{_paragraph_of(letter, 'Ref')}"
    assert _invoke(platform, "docx_edit", {"path": "letter.docx", "scope_blocks": [block], "operations": [
        {"op": "replace_block", "block": block, "markdown": f"Ref {link} confirmed"}]}, ctx).ok
    assert _invoke(platform, "excel_apply_spec", {"path": "book.xlsx", "spec": {
        "sheet": "Pay", "cells": {"B2": {"formula": "=48210"}}}}, ctx).ok
    assert on_loop == []
    assert {"clean", "written_keys", "linkable_keys", "place_texts", "figures_in_file", "before_write"} <= set(calls), calls


# --------------------------------------------------------------------------- #
# what the page is given
# --------------------------------------------------------------------------- #
def _written_report(tmp_path, client) -> "tuple[Path, str]":
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    assert _invoke(platform, "write_document", {"path": "report.docx", "content": REPORT},
                   _ctx(tmp_path, platform, turn)).ok
    return tmp_path / "report.docx", marks["48210"]["id"]


def test_the_preview_and_the_canvas_are_given_the_links(tmp_path, client):
    report, wid = _written_report(tmp_path, client)
    n = _paragraph_of(report, "Wages were")
    r = client.get("/documents/preview", params={"path": str(report)})
    assert r.status_code == 200, r.text
    assert r.json()["links"] == [{"shown": "48,210.00", "key": "48210", "where": {"paragraph": n}, "ids": [wid]}]
    r = client.get("/documents/blocks", params={"path": str(report)})
    assert r.status_code == 200, r.text
    assert r.json()["links"] == [{"shown": "48,210.00", "key": "48210", "where": {"paragraph": n},
                                  "ids": [wid], "block": f"p:{n}"}]


def test_a_file_changed_since_links_nothing(tmp_path, client):
    from docx import Document

    report, _wid = _written_report(tmp_path, client)
    doc = Document(str(report))
    doc.add_paragraph("Added by hand.")
    doc.save(str(report))
    assert client.get("/documents/preview", params={"path": str(report)}).json()["links"] == []
    assert client.get("/documents/blocks", params={"path": str(report)}).json()["links"] == []


def test_a_markdown_preview_is_given_its_lines_linked(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    marks = _read_statement(tmp_path, platform, turn)
    assert _invoke(platform, "write_document", {
        "path": "pay.md", "content": "# Pay\n\nWages 48,210.00 and Bonus 3,500.00.\n\n```\n48,210.00\n```\n"},
        _ctx(tmp_path, platform, turn)).ok
    body = client.get("/documents/preview", params={"path": str(tmp_path / "pay.md")}).json()
    w, b = marks["48210"]["id"], marks["3500"]["id"]
    # (The file's own line ends are kept; compared without them.)
    assert body["linked_content"].replace("\r\n", "\n") == (
        f"# Pay\n\nWages [48,210.00](#source/{w}) and Bonus [3,500.00](#source/{b}).\n\n```\n48,210.00\n```\n")
    # The canvas: each markdown block with its own lines linked (never code).
    blocks = client.get("/documents/blocks", params={"path": str(tmp_path / "pay.md")}).json()
    linked = [(b["id"], b["linked"]) for b in blocks["blocks"] if b.get("linked")]
    assert linked == [(next(x["id"] for x in blocks["blocks"] if "Wages" in x["text"]),
                       f"Wages [48,210.00](#source/{w}) and Bonus [3,500.00](#source/{b}).")]


def _forge(report: Path, figures: list) -> None:
    doc_links.sidecar_path(report).write_text(json.dumps({
        "kind": doc_links.SIDECAR_KIND, "version": 1, "file": report.name,
        "written": {file_hash(report): {"made_by": "write_document", "figures": figures}},
    }), encoding="utf-8")


def test_a_forged_file_beside_links_nothing_it_should_not(tmp_path, client):
    report, wid = _written_report(tmp_path, client)
    engine = client.app.state.platform.engine
    good = {"shown": "48,210.00", "key": "48210", "where": {"paragraph": 2}, "ids": [wid]}
    # A record id that does not exist; a real id for another value; words
    # that are not the key they claim; an id that is not one.
    _forge(report, [
        {**good, "ids": [FORGED]},
        {**good, "shown": "9,999.00", "key": "9999"},
        {**good, "shown": "9,999.00"},
        {**good, "ids": ["../../etc"]},
    ])
    assert doc_links.links_for(engine, report) == []
    _forge(report, [good])
    assert doc_links.links_for(engine, report) == [good]
    # One forged figure beside a good one: the good one still links.
    _forge(report, [good, {**good, "where": {"paragraph": 3}, "ids": [FORGED]}])
    assert doc_links.links_for(engine, report) == [good]
    # Another version of the bytes: nothing.
    assert doc_links.links_for(engine, report, sha="0" * 64) == []
    # Not ours, or too big: nothing.
    doc_links.sidecar_path(report).write_text(json.dumps({"written": {}}), encoding="utf-8")
    assert doc_links.links_for(engine, report) == []
    doc_links.sidecar_path(report).write_text(" " * (doc_links.MAX_SIDECAR_BYTES + 1), encoding="utf-8")
    assert doc_links.links_for(engine, report) == []


def test_each_version_of_the_bytes_keeps_its_own_links_newest_kept(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    ctx = _ctx(tmp_path, platform, turn)
    shas = []
    for i in range(doc_links.MAX_VERSIONS + 2):
        assert _invoke(platform, "write_document", {
            "path": "pay.md", "content": f"Wages 48,210.00 (draft {i + 1}).\n"}, ctx).ok
        shas.append(file_hash(tmp_path / "pay.md"))
    written = _sidecar(tmp_path / "pay.md")["written"]
    assert list(written) == shas[-doc_links.MAX_VERSIONS:]


# --------------------------------------------------------------------------- #
# Undo
# --------------------------------------------------------------------------- #
def _undo(platform, tool: str) -> None:
    from iron_jarvis.daemon.routes.undo import perform_undo

    with session_scope(platform.engine) as db:
        (row,) = db.exec(select(ToolInvocation).where(ToolInvocation.tool == tool)).all()
        action = row.id
    asyncio.run(perform_undo(SimpleNamespace(platform=platform), action, pressed=True))


def test_undo_of_a_new_document_takes_its_file_beside_away(tmp_path, client):
    report, _wid = _written_report(tmp_path, client)
    assert doc_links.sidecar_path(report).is_file()
    _undo(client.app.state.platform, "write_document")
    assert not report.exists()
    assert not doc_links.sidecar_path(report).exists()


def test_undo_of_an_edit_keeps_only_the_links_of_the_bytes_put_back(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    _read_statement(tmp_path, platform, turn)
    _letter(tmp_path / "letter.docx")
    ctx = _ctx(tmp_path, platform, turn)
    out = tmp_path / "letter (edited).docx"
    assert _invoke(platform, "docx_edit", {"path": "letter.docx", "operations": [
        {"op": "replace", "find": "TBD", "replace": "48,210.00"}]}, ctx).ok
    first = file_hash(out)
    # H-31: a second change makes a copy of its own unless it NAMES the first.
    assert _invoke(platform, "docx_edit", {"path": "letter.docx", "in_place": False, "output": out.name,
                                           "operations": [{"op": "replace", "find": "TBD", "replace": "3,500.00"}]},
                   ctx).ok
    assert set(_sidecar(out)["written"]) == {first, file_hash(out)}
    from iron_jarvis.daemon.routes.undo import perform_undo

    with session_scope(platform.engine) as db:
        rows = db.exec(select(ToolInvocation).where(ToolInvocation.tool == "docx_edit")
                       .order_by(ToolInvocation.created_at)).all()  # type: ignore[arg-type]
        newest = rows[-1].id
    asyncio.run(perform_undo(SimpleNamespace(platform=platform), newest, pressed=True))
    assert file_hash(out) == first
    assert list(_sidecar(out)["written"]) == [first]


# --------------------------------------------------------------------------- #
# both chat lanes
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("lane", ("post", "stream"))
def test_both_chat_lanes_keep_the_links_of_a_document_written_in_a_reply(tmp_path, monkeypatch, lane):
    c = TestClient(create_app(str(tmp_path / "home")))
    try:
        stmt = tmp_path / "statement.txt"
        stmt.write_text(STATEMENT, encoding="utf-8")
        _scripted_router(c.app.state.platform, monkeypatch, [
            [ToolCall(id="c1", name="read_document", arguments={"path": str(stmt)})],
            [ToolCall(id="c2", name="write_document", arguments={"path": "report.docx", "content": REPORT})],
        ], "Wrote report.docx.")
        _post_turn(c, lane, {
            "messages": [{"role": "user", "content": "write a report of my pay statement"}],
            "tools": ["read_document", "write_document"], "approval_mode": "yolo",
        })
        (report,) = list((tmp_path / "home").rglob("report.docx"))
        figs = _entry(report)["figures"]
        assert [f["shown"] for f in figs] == ["48,210.00"]
        assert re.fullmatch(r"src_[0-9a-f]{16}", figs[0]["ids"][0]) and figs[0]["ids"][0] != FORGED
        assert mark_key(figs[0]["shown"]) == figs[0]["key"]
        assert "#source" not in extract_text(report)
        assert _docx_is_clean(report)
    finally:
        c.close()
