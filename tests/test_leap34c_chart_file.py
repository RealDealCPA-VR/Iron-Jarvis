"""Next leaps 34-c: a chart kept as a ``.chart.json`` file, with versions, and
put into a document.

* ``chart_file.clean_chart`` is the daemon's ONE strict reader of a chart,
  and it agrees with the dashboard's (``dashboard/lib/chartSpec.ts``) on the
  shapes and bounds, read from that file here.
* ``write_document`` with a ``.chart.json`` path saves a chart (refusing what
  is not one), under the file's one lock, keeping versions; one selected on
  the canvas is not written over when it changed since (``base_sha256``).
* ``write_document`` with a line ``![title](x.chart.json)`` places the chart:
  a picture in a Word document or a web page, its numbers as a table in any
  other file; a chart that cannot be read writes nothing.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import docx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import chart_file as CF
from iron_jarvis.documents import versions as V
from iron_jarvis.documents.sheet_canvas import file_sha256
from iron_jarvis.tools.base import ToolContext

_ROOT = Path(__file__).resolve().parents[1]
SALES = {"type": "bar", "title": "Sales", "unit": "$", "labels": ["Q1", "Q2", "Q3"],
         "series": [{"name": "North", "values": [10, 12, 9]}, {"name": "South", "values": [4, 6, 7]}]}


def _spec() -> str:
    return (_ROOT / "dashboard" / "lib" / "chartSpec.ts").read_text(encoding="utf-8").replace("\r\n", "\n")


def test_both_readers_name_the_same_shapes_and_bounds():
    src = _spec()
    m = re.search(r"CHART_TYPES\s*=\s*\[(.*?)\]", src, re.S)
    assert m and set(re.findall(r"[\"']([^\"']+)[\"']", m.group(1))) == set(CF.CHART_TYPES)
    for name, value in (("LABELS", CF.MAX_LABELS), ("SERIES", CF.MAX_SERIES), ("TITLE", CF.MAX_TITLE),
                        ("UNIT", CF.MAX_UNIT), ("NAME", CF.MAX_NAME)):
        assert re.search(rf"CHART_MAX_{name}\s*=\s*{value};", src), name


@pytest.mark.parametrize("bad,words", [
    ({**SALES, "colour": "red"}, "no 'colour'"),
    ({**SALES, "type": "donut"}, "type is one of"),
    ({**SALES, "series": [{"name": "N", "values": ["10", 12, 9]}]}, "one plain number per label"),
    ({**SALES, "series": [{"name": "N", "values": [10, 12]}]}, "one plain number per label"),
    ({**SALES, "series": [{"name": "N", "values": [10, float("nan"), 9]}]}, "one plain number per label"),
    ({**SALES, "type": "pie"}, "pie chart has one series"),
    ({**SALES, "type": "scatter"}, "scatter chart needs x"),
    ({**SALES, "type": "scatter", "x": [1, 2]}, "scatter chart needs x: one plain number per label"),
    ({**SALES, "type": "scatter", "x": [1, 2, 3, 4]}, "scatter chart needs x: one plain number per label"),
    ({**SALES, "type": "scatter", "x": [1, "2", 3]}, "scatter chart needs x: one plain number per label"),
    ({**SALES, "x": [1, 2, 3]}, "only a scatter chart takes x"),
    ({**SALES, "type": "bar_line", "series": SALES["series"][:1]}, "two series at least"),
    ("not json", "not JSON"),
])
def test_what_is_not_a_chart_is_refused_in_words(bad, words):
    with pytest.raises(CF.ChartRefused, match=re.escape(words)):
        CF.clean_chart(bad)


@pytest.mark.parametrize("kind", CF.CHART_TYPES)
def test_every_shape_is_drawn_as_a_picture_on_this_pc(kind):
    chart = {**SALES, "type": kind}
    if kind == "pie":
        chart["series"] = SALES["series"][:1]
    if kind == "scatter":
        chart["x"] = [1.5, 3, 4.25]
    png = CF.render_png(chart, 600, 360)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    from PIL import Image
    import io

    img = Image.open(io.BytesIO(png))
    assert img.size == (600, 360)
    # Something was drawn in the series' colour, not a blank page.
    assert any(px[:3] == CF._COLOURS[0] for px in img.getdata())


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("IRONJARVIS_OFFICE_SEEN", "0")
    a = create_app(str(tmp_path / "home"))
    ws = tmp_path / "work"
    ws.mkdir()
    platform = a.state.platform
    ctx = ToolContext(
        workspace=ws, session_id="chat", agent_run_id="chat", config=platform.config,
        event_bus=platform.event_bus, engine=platform.engine, turn_id="turn-34c",
    )
    return a, platform, ctx, ws


def write(platform, ctx, args: dict):
    return asyncio.run(platform.registry.invoke(
        "write_document", args, ctx, platform.permissions, session_allow=["write_document"],
    ))


def test_a_chart_is_saved_as_a_file_with_versions(app):
    _a, platform, ctx, ws = app
    p = ws / "sales.chart.json"
    res = write(platform, ctx, {"path": "sales.chart.json", "content": SALES})
    assert res.ok, res.error
    assert "saved the bar chart “Sales”" in res.output and "![Sales](sales.chart.json)" in res.output
    assert json.loads(p.read_text(encoding="utf-8")) == SALES
    res = write(platform, ctx, {"path": "sales.chart.json", "base_sha256": file_sha256(p),
                                "content": json.dumps({**SALES, "type": "stacked"})})
    assert res.ok and "changed the stacked bar chart" in res.output
    rows = V.versions_of(platform.engine, p)
    assert [(r.n, r.made_by, r.words) for r in rows] == [(1, "jarvis", "made the chart"), (2, "jarvis", "changed the chart")]
    diff = V.compare(platform.engine, p, 2)
    assert ("-", "Shape: bar chart") in diff["lines"] and ("+", "Shape: stacked bar chart") in diff["lines"]


def test_a_chart_that_changed_since_it_was_selected_or_is_not_a_chart_is_not_written(app):
    _a, platform, ctx, ws = app
    p = ws / "sales.chart.json"
    assert write(platform, ctx, {"path": str(p), "content": SALES}).ok
    raw = p.read_bytes()
    stale = write(platform, ctx, {"path": str(p), "base_sha256": "0" * 64, "content": {**SALES, "type": "line"}})
    assert not stale.ok and "changed after it was selected" in stale.error
    bad = write(platform, ctx, {"path": str(p), "content": {**SALES, "type": "donut"}})
    assert not bad.ok and "nothing was written" in bad.error
    gone = write(platform, ctx, {"path": "other.chart.json", "base_sha256": "0" * 64, "content": SALES})
    assert not gone.ok and not (ws / "other.chart.json").exists()
    assert p.read_bytes() == raw and len(V.versions_of(platform.engine, p)) == 1


def test_a_chart_save_checks_and_writes_under_the_files_lock(app, monkeypatch):
    _a, platform, ctx, ws = app
    p = ws / "sales.chart.json"
    assert write(platform, ctx, {"path": str(p), "content": SALES}).ok
    seen = []
    real = V.keep_current

    def spy(engine, home, path):
        seen.append(V.file_lock(p)._is_owned())  # type: ignore[attr-defined]
        return real(engine, home, path)

    monkeypatch.setattr(V, "keep_current", spy)
    assert write(platform, ctx, {"path": str(p), "base_sha256": file_sha256(p), "content": {**SALES, "type": "line"}}).ok
    assert seen == [True]


def test_the_chats_undo_of_a_new_chart_takes_it_away(app):
    from types import SimpleNamespace

    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation
    from iron_jarvis.daemon.routes import undo as undo_routes

    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    with session_scope(platform.engine) as s:
        inv = s.exec(select(ToolInvocation).where(ToolInvocation.tool == "write_document")).one()
    asyncio.run(undo_routes.perform_undo(SimpleNamespace(platform=platform), inv.id))
    assert not (ws / "sales.chart.json").exists()


def test_a_chart_is_put_into_a_word_document_as_a_picture(app):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": "report.docx", "content": (
        "# Quarterly report\n\nSales rose.\n\n![Sales by quarter](sales.chart.json)\n\nThat is all."
    )})
    assert res.ok, res.error
    assert "placed 1 chart(s) from sales.chart.json" in res.output
    d = docx.Document(str(ws / "report.docx"))
    assert len(d.inline_shapes) == 1
    texts = [p.text for p in d.paragraphs]
    assert "Sales rose." in texts and "That is all." in texts
    assert not any("IJCHART" in t for t in texts), "the placeholder never stays"
    xml = d.element.xml
    assert 'descr="Sales by quarter"' in xml


#: A picture a browser draws: the page's own <img> element, never the text
#: of a markdown picture.
_IMG = '<img src="data:image/png;base64,'


@pytest.mark.parametrize("name,expect", [
    ("notes.md", "| Q1 | 10 | 4 |"),
    ("page.html", _IMG),
    ("notes.txt", "Q1"),
])
def test_any_other_file_gets_the_chart_as_its_numbers_or_a_picture(app, name, expect):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": name, "content": "Before.\n\n![Sales](sales.chart.json)\n\nAfter."})
    assert res.ok, res.error
    text = (ws / name).read_text(encoding="utf-8")
    assert expect in text and "sales.chart.json" not in text
    if name.endswith(".html"):
        assert text.count(_IMG) == 1 and "![" not in text


@pytest.mark.parametrize("name", ["page.html", "page.htm"])
def test_a_whole_web_page_gets_the_chart_as_its_own_img_element(app, name):
    """A page written whole (it starts <!DOCTYPE or <html) is written as it
    is, with no markdown step: the chart goes in as a real <img>, its title
    as the picture's words, and "placed" is said of it."""
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    page = ('<!DOCTYPE html><html><body>\n<p>Before</p>\n\n![Sales "A" <b>](sales.chart.json)\n\n'
            "<p>After</p></body></html>")
    res = write(platform, ctx, {"path": name, "content": page})
    assert res.ok, res.error
    assert "placed 1 chart(s) from sales.chart.json" in res.output
    text = (ws / name).read_text(encoding="utf-8")
    assert text.startswith("<!DOCTYPE html><html><body>\n<p>Before</p>") and "<p>After</p></body></html>" in text
    assert text.count(_IMG) == 1 and "![" not in text and "sales.chart.json" not in text
    assert 'alt="Sales &quot;A&quot; &lt;b&gt;">' in text
    res = write(platform, ctx, {"path": "upper.html", "content": page.replace("<!DOCTYPE html>", "  <HTML>")})
    assert res.ok and (ws / "upper.html").read_text(encoding="utf-8").count(_IMG) == 1


def test_every_kind_of_file_shows_what_placed_says(app):
    """The kind closed: for every writer, "placed N chart(s)" is said only of
    what the written file shows, read back with the app's own reader: the
    numbers in a file that takes a table (each writer that renders markdown,
    and the ones that write the text as it is), a picture in Word and on a web
    page, written from markdown or whole."""
    from iron_jarvis.documents.readers import extract_text

    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    body = "# Report\n\nBefore.\n\n![Sales](sales.chart.json)\n\nAfter."
    page = "<!DOCTYPE html><html><body>\n<p>Before.</p>\n![Sales](sales.chart.json)\n<p>After.</p></body></html>"
    for name in ("t.md", "t.txt", "t.rst", "t.pdf", "t.pptx", "t.docx", "t.html", "page.htm"):
        res = write(platform, ctx, {"path": name, "content": page if name == "page.htm" else body})
        assert res.ok, (name, res.error)
        assert "placed 1 chart(s) from sales.chart.json" in res.output, name
        if name.endswith(("html", "htm")):
            text = (ws / name).read_text(encoding="utf-8")
            assert text.count(_IMG) == 1 and "![" not in text, name
        elif name.endswith(".docx"):
            assert len(docx.Document(str(ws / name)).inline_shapes) == 1
        else:
            text = extract_text(ws / name)
            assert all(w in text for w in ("North", "South", "Q1", "Q3", "12")), name
            assert "chart.json" not in text and "IJCHART" not in text, name


def test_a_chart_titled_with_brackets_is_still_a_picture_in_a_web_page(app):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "eu.chart.json", "content": {**SALES, "title": "Sales [EU]"}}).ok
    res = write(platform, ctx, {"path": "eu.html", "content": "Before.\n\n![](eu.chart.json)\n\nAfter."})
    assert res.ok, res.error
    assert "placed 1 chart(s) from eu.chart.json" in res.output
    text = (ws / "eu.html").read_text(encoding="utf-8")
    assert text.count(_IMG) == 1 and "![" not in text and 'alt="Sales (EU)"' in text


@pytest.mark.parametrize("name,content", [
    ("fence.html", "Before.\n\n```\n![Sales](sales.chart.json)\n```\n\nAfter."),
    ("comment.html", "<!DOCTYPE html><html><body>\n<!--\n![Sales](sales.chart.json)\n-->\n</body></html>"),
    ("script.html", "<html><body><script>\n![Sales](sales.chart.json)\n</script></body></html>"),
    ("area.html", "<html><body><textarea>\n![Sales](sales.chart.json)\n</textarea></body></html>"),
])
def test_a_chart_a_web_page_would_not_draw_is_refused_and_the_file_put_back(app, name, content):
    """The page is read back after the write: a chart that is there only as
    words (a code block) or where a browser draws nothing (a comment, a
    script, a text box) is refused, never counted as placed."""
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": name, "content": content})
    assert not res.ok and "the chart sales.chart.json could not be put in the page as a picture" in res.error
    assert "nothing was written" in res.error and not (ws / name).exists()
    (ws / name).write_text("<p>Kept.</p>", encoding="utf-8")
    res = write(platform, ctx, {"path": name, "content": content})
    assert not res.ok and (ws / name).read_text(encoding="utf-8") == "<p>Kept.</p>"


def test_a_web_page_whose_writer_drops_the_picture_is_refused(app, monkeypatch):
    from iron_jarvis.documents import tools as T

    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    real = T.write_document

    def drops(path, content, **kw):
        # A writer that leaves the second of two pictures out.
        first = content.index("![")
        second = content.index("![", first + 1)
        return real(path, content[:second] + "(gone)" + content[content.index(")", second) + 1:], **kw)

    monkeypatch.setattr(T, "write_document", drops)
    res = write(platform, ctx, {"path": "two.html", "content": (
        "![Sales](sales.chart.json)\n\n![Sales](sales.chart.json)"
    )})
    assert not res.ok and "could not be put in the page as a picture" in res.error
    assert not (ws / "two.html").exists()
    monkeypatch.setattr(T, "write_document", real)
    res = write(platform, ctx, {"path": "two.html", "content": "![Sales](sales.chart.json)\n\n![Sales](sales.chart.json)"})
    assert res.ok and "placed 2 chart(s)" in res.output
    assert (ws / "two.html").read_text(encoding="utf-8").count(_IMG) == 2


#: A chart line with words directly above and below it, no blank line: the
#: shape a model writes when told only "write a line ![title](path)".
_TIGHT = "# Report\n\nHere is the chart:\n![Sales](sales.chart.json)\nAs you see, it rose."


def test_a_chart_line_with_words_right_above_and_below_is_still_a_picture_in_word(app):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": "tight.docx", "content": _TIGHT})
    assert res.ok, res.error
    assert "placed 1 chart(s) from sales.chart.json" in res.output
    d = docx.Document(str(ws / "tight.docx"))
    assert len(d.inline_shapes) == 1
    texts = [p.text for p in d.paragraphs]
    assert "Here is the chart:" in texts and "As you see, it rose." in texts
    assert not any("IJCHART" in t for t in texts)
    # Right under a table, a line with no blank line would be one more row.
    res = write(platform, ctx, {"path": "under_table.docx", "content": (
        "| a | b |\n|---|---|\n| 1 | 2 |\n![Sales](sales.chart.json)\nAfter."
    )})
    assert res.ok, res.error
    d = docx.Document(str(ws / "under_table.docx"))
    cells = [c.text for t in d.tables for row in t.rows for c in row.cells]
    assert len(d.inline_shapes) == 1 and not any("IJCHART" in c for c in cells)


@pytest.mark.parametrize("name", ["notes.md", "notes.txt", "page.html"])
def test_a_chart_line_with_words_right_above_and_below_stands_as_its_own_block(app, name):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": name, "content": _TIGHT})
    assert res.ok, res.error
    text = (ws / name).read_text(encoding="utf-8").replace("\r\n", "\n")
    if name == "page.html":
        # The picture is not inside the words' paragraph, and it is a real
        # <img>, not the text of a markdown picture.
        para = re.search(r"<p>[^<]*Here is the chart:.*?</p>", text, re.S)
        assert para and "<img" not in para.group(0)
        assert text.count(_IMG) == 1 and "![" not in text
        return
    # The numbers table has a blank line above its title and below its last row,
    # so neither neighbour becomes a row or a heading of it.
    assert "Here is the chart:\n\n**Sales ($)**\n\n| Label |" in text
    assert "| Q3 | 9 | 7 |\n\nAs you see, it rose." in text


def test_a_chart_line_with_windows_line_ends_is_placed_too(app):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": "crlf.docx", "content": _TIGHT.replace("\n", "\r\n")})
    assert res.ok, res.error
    assert "placed 1 chart(s)" in res.output and len(docx.Document(str(ws / "crlf.docx")).inline_shapes) == 1


@pytest.mark.parametrize("name", ["list.docx", "list.md", "list.html"])
@pytest.mark.parametrize("line", ["- first\n- ![Sales](sales.chart.json)", "See ![Sales](sales.chart.json) here."])
def test_a_chart_not_on_a_line_of_its_own_is_refused_never_dropped(app, name, line):
    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    res = write(platform, ctx, {"path": name, "content": f"# Report\n\n{line}\n"})
    assert not res.ok and "is not on a line of its own" in res.error and "nothing was written" in res.error
    assert not (ws / name).exists()


def test_a_placeholder_in_a_tables_cell_becomes_the_picture_there(app, monkeypatch):
    from iron_jarvis.documents import tools as T

    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    real = T.write_document

    def into_a_cell(path, content, **kw):
        return real(path, content.replace("\n\nIJCHARTPLACE1\n\n", "\n\n| a | b |\n|---|---|\n| IJCHARTPLACE1 | x |\n\n"), **kw)

    monkeypatch.setattr(T, "write_document", into_a_cell)
    res = write(platform, ctx, {"path": "cell.docx", "content": _TIGHT})
    assert res.ok, res.error
    d = docx.Document(str(ws / "cell.docx"))
    cells = [c.text for t in d.tables for row in t.rows for c in row.cells]
    assert len(d.inline_shapes) == 1 and "x" in cells and not any("IJCHART" in c for c in cells)


@pytest.mark.parametrize("how", ["joined", "twice"])
def test_a_placeholder_left_in_a_word_document_is_refused_and_the_file_put_back(app, monkeypatch, how):
    from iron_jarvis.documents import tools as T

    _a, platform, ctx, ws = app
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    real = T.write_document

    def joins(path, content, **kw):
        # A writer that runs the placeholder into the words around it, or
        # leaves a second copy of it beside the one that is replaced.
        swap = " IJCHARTPLACE1 " if how == "joined" else "\n\nIJCHARTPLACE1\n\nIJCHARTPLACE1 again\n\n"
        return real(path, content.replace("\n\nIJCHARTPLACE1\n\n", swap), **kw)

    monkeypatch.setattr(T, "write_document", joins)
    res = write(platform, ctx, {"path": "new.docx", "content": _TIGHT})
    assert not res.ok and "the chart sales.chart.json could not be put in" in res.error
    assert "nothing was written" in res.error
    assert not (ws / "new.docx").exists(), "a new file is taken away"
    monkeypatch.setattr(T, "write_document", real)
    assert write(platform, ctx, {"path": "old.docx", "content": "Kept words."}).ok
    before = (ws / "old.docx").read_bytes()
    monkeypatch.setattr(T, "write_document", joins)
    res = write(platform, ctx, {"path": "old.docx", "content": _TIGHT})
    assert not res.ok and "placed" not in (res.output or "")
    assert (ws / "old.docx").read_bytes() == before, "the file is put back as it was"


def test_a_chart_that_cannot_be_read_writes_nothing(app, monkeypatch):
    _a, platform, ctx, ws = app
    res = write(platform, ctx, {"path": "report.docx", "content": "![Sales](missing.chart.json)"})
    assert not res.ok and "there is no chart missing.chart.json" in res.error and "nothing was written" in res.error
    assert not (ws / "report.docx").exists()
    (ws / "broken.chart.json").write_text("{\"type\": \"donut\"}", encoding="utf-8")
    res = write(platform, ctx, {"path": "report.docx", "content": "![x](broken.chart.json)"})
    assert not res.ok and "could not be read" in res.error and not (ws / "report.docx").exists()
    assert write(platform, ctx, {"path": "sales.chart.json", "content": SALES}).ok
    from iron_jarvis.core import fs_policy

    monkeypatch.setattr(fs_policy, "fs_read_ok", lambda path: (False, "that folder is private"))
    from iron_jarvis.documents import tools as T

    monkeypatch.setattr(T, "fs_read_ok", lambda path: (False, "that folder is private"))
    res = write(platform, ctx, {"path": "report.docx", "content": "![Sales](sales.chart.json)"})
    assert not res.ok and "that folder is private" in res.error and not (ws / "report.docx").exists()


def test_the_canvas_reads_a_chart_and_its_versions(app):
    a, platform, ctx, ws = app
    client = TestClient(a)
    p = ws / "sales.chart.json"
    assert write(platform, ctx, {"path": str(p), "content": SALES}).ok
    got = client.get("/documents/chart", params={"path": str(p)})
    assert got.status_code == 200 and got.json()["chart"] == SALES and got.json()["sha256"] == file_sha256(p)
    assert write(platform, ctx, {"path": str(p), "content": {**SALES, "title": "Sales, again"}}).ok
    first = V.versions_of(platform.engine, p)[0]
    old = client.get(f"/documents/versions/{first.id}/chart").json()
    assert old["version"] == 1 and old["chart"]["title"] == "Sales"
    lines = client.get("/documents/lines", params={"path": str(p)}).json()["lines"]
    assert "Title: Sales, again" in lines and "Q1: North 10, South 4" in lines
    (ws / "bad.chart.json").write_text("[]", encoding="utf-8")
    assert client.get("/documents/chart", params={"path": str(ws / "bad.chart.json")}).status_code == 422
