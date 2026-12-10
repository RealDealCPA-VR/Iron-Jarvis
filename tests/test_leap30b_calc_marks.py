"""Idea 30-b: a worked-out figure shows how it was built (v1.710.0).

Every door that works a figure out records it as a ``calc`` mark, by code,
when the work is done (never from the model's words), with the marks of its
inputs:

* ``calculate``: each result, its expression, each figure written in it
  matched by value to where THIS turn read it, each earlier result used by
  its label pointing at that result's own mark;
* ``excel_trace`` 'how' on a saved workbook: each worked-out cell is a
  calculation (its formula, its cell), made from the cells it reads: a
  typed-in cell is recorded at its cell, another worked-out cell by its mark;
* ``excel_query``: a sum and an average, and each group's figure, made from
  the cells it added up.

A worked-out figure in the reply links to its calculation (both lanes), and
``GET /sources`` answers it with its inputs' places in one ask. A turn that
read no file and only worked something out links what it has a record of
and calls no figure one with no record (D-30.1: only in replies that read a
file). The done-when: "travel plus tax" links to a calculation whose two
inputs open their cells.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import sources as S
from iron_jarvis.documents.calculate_tool import calc_record, run
from iron_jarvis.documents.sources import (
    CALC,
    NO_RECORD,
    SourceTurn,
    calc_marks,
    expression_inputs,
    link_reply,
)
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.tools.base import ToolContext
from tests.test_wave3_chat_lanes_v1311 import _post_turn, _scripted_router

LANES = ("post", "stream")
_LINK = re.compile(r"\[([^\]]+)\]\(#source/([^)]+)\)")


def _expenses(path: Path, *, total: bool = True) -> Path:
    """A small sheet: travel in B2, tax in B3, and (``total``) a Total
    formula in B4."""
    from openpyxl import Workbook

    from iron_jarvis.documents.excel_recalc import store_results

    wb = Workbook()
    ws = wb.active
    ws.title = "Expenses"
    ws.append(("Item", "Amount"))
    ws.append(("Travel", 1655.80))
    ws.append(("Tax", 120.05))
    if total:
        ws.append(("Total", "=B2+B3"))
    wb.save(str(path))
    store_results(path)
    return path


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


def _of(marks: "list[dict]", kind: str) -> "list[dict]":
    return [m for m in marks if m["kind"] == kind]


# --------------------------------------------------------------------------- #
# what a calculation is made from
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(("expression", "want"), [
    ("=612.40*2+431", ["612.40", "431"]),
    # Commas between arguments are not thousands separators.
    ("=SUM(1333.60,1043.40,219.75)", ["1333.60", "1043.40", "219.75"]),
    # A percent sign makes a small number a figure; 2 is not one.
    ("=ROUND(1655.80*7.25%, 2)", ["1655.80", "7.25%"]),
    # A cell, a name's digits, a function's digits and a text in quotes
    # are not inputs; one value written twice is one input.
    ('=A100+rate2*LOG10(100)+"4,500"+300+300', ["100", "300"]),
])
def test_the_figures_written_in_an_expression_are_its_inputs(expression, want):
    assert [i["figure"] for i in expression_inputs(expression) if "figure" in i] == want


def test_an_earlier_result_used_by_its_label_is_an_input_and_a_function_is_not():
    got = expression_inputs("=ROUND(travel*7.25%,2)+tax+SUM(travel)", {"travel": "r1", "tax": "r2"})
    assert got == [
        {"name": "travel", "ref": "r1"}, {"figure": "7.25%", "key": "7.25"}, {"name": "tax", "ref": "r2"},
    ]


def _travel_plus_tax() -> dict:
    rows = run([
        {"label": "travel", "expression": "=1655.80"},
        {"label": "tax", "expression": "=ROUND(travel*7.25%,2)"},
        {"label": "total", "expression": "=travel+tax+120.05"},
    ])
    smap = calc_record(rows)
    assert smap and smap["kind"] == CALC and smap["read"] is False
    return smap


def test_calculate_records_each_result_its_inputs_by_value_and_by_name():
    read = [{"id": "src_aaaa1111aaaa1111", "key": "1655.8", "path": "C:/f/a.xlsx", "kind": "sheet",
             "locator": {"sheet": "Expenses", "cell": "B2"}},
            {"id": "src_bbbb2222bbbb2222", "key": "120.05", "path": "C:/f/a.xlsx", "kind": "sheet",
             "locator": {"sheet": "Expenses", "cell": "B3"}}]
    marks, path, hashed = calc_marks(_travel_plus_tax(), read)
    assert (path, hashed) == ("", False)
    assert [(m.kind, m.shown, m.key) for m in marks] == [
        (CALC, "1,655.80", "1655.8"), (CALC, "120.05", "120.05"), (CALC, "1,895.90", "1895.9"),
    ]
    travel, tax, total = marks
    assert travel.locator["inputs"] == [{"shown": "1655.80", "ids": ["src_aaaa1111aaaa1111"]}]
    assert tax.locator["inputs"] == [
        {"name": "travel", "shown": "1,655.80", "ids": [travel.mark_id]},
        {"shown": "7.25%", "ids": []},  # read nowhere this turn: no record
    ]
    assert total.locator["inputs"] == [
        {"name": "travel", "shown": "1,655.80", "ids": [travel.mark_id]},
        {"name": "tax", "shown": "120.05", "ids": [tax.mark_id]},
        {"shown": "120.05", "ids": ["src_bbbb2222bbbb2222"]},
    ]
    assert total.locator["expression"] == "=travel+tax+120.05" and total.locator["label"] == "total"
    assert total.context == "total: =travel+tax+120.05 = 1,895.90"


def test_a_result_that_is_not_a_figure_gets_no_mark_and_a_failed_one_none():
    rows = run([{"label": "n", "expression": "=3*4"}, {"label": "bad", "expression": "=NOPE(1)"},
                {"label": "big", "expression": "=n*1000"}])
    marks, _p, _h = calc_marks(calc_record(rows), [])
    assert [m.shown for m in marks] == ["12,000"]
    # The small result has no mark, so its name links nowhere (said, not dropped).
    assert marks[0].locator["inputs"] == [{"name": "n", "shown": "", "ids": []}, {"shown": "1000", "ids": []}]


def test_at_most_forty_inputs_are_kept_and_the_rest_counted():
    expression = "=" + "+".join(f"{1000 + n}.5" for n in range(45))
    marks, _p, _h = calc_marks(calc_record(run([expression])), [])
    assert len(marks[0].locator["inputs"]) == S.MAX_CALC_INPUTS == 40
    assert marks[0].locator["more"] == 5


def test_the_kept_calculation_is_secret_masked():
    rows = run([{"label": "k", "expression": '=LEN("api_key=sk-livekeyvalue123456789")*100'}])
    marks, _p, _h = calc_marks(calc_record(rows), [])
    assert marks and marks[0].shown == "3,200"
    assert "livekeyvalue" not in marks[0].context and "livekeyvalue" not in marks[0].locator["expression"]


# --------------------------------------------------------------------------- #
# the reply
# --------------------------------------------------------------------------- #
def _rows(marks) -> "list[dict]":
    return [{"id": m.mark_id, "key": m.key, "kind": m.kind, "path": "", "locator": m.locator} for m in marks]


def test_a_turn_that_only_worked_something_out_links_it_and_dots_nothing():
    marks, _p, _h = calc_marks(_travel_plus_tax(), [])
    out = link_reply("Travel plus tax comes to 1,895.90 (fee 9,999).", _rows(marks), read_any=False)
    assert out == f"Travel plus tax comes to [1,895.90](#source/{marks[2].mark_id}) (fee 9,999)."


def test_a_turn_that_read_a_file_still_dots_a_figure_found_nowhere():
    marks, _p, _h = calc_marks(_travel_plus_tax(), [])
    out = link_reply("Total 1,895.90; fee 9,999.", _rows(marks), read_any=True)
    assert out == f"Total [1,895.90](#source/{marks[2].mark_id}); fee [9,999](#source/{NO_RECORD})."


def test_a_rounded_worked_out_figure_is_not_linked():
    marks, _p, _h = calc_marks(_travel_plus_tax(), [])
    assert link_reply("About 1.9k, or 1,896 rounded.", _rows(marks), read_any=False) == "About 1.9k, or 1,896 rounded."


@pytest.mark.parametrize("args", [
    {"mode": "what_if", "set": {"Expenses!B2": 2000}, "watch": ["Expenses!B4"]},
    {"mode": "goal_seek", "cell": "Expenses!B4", "goal": 2500, "change": "Expenses!B2"},
    {"mode": "affects", "cell": "Expenses!B2"},
])
def test_a_what_if_a_goal_seek_and_affects_record_no_figure(tmp_path, args):
    """What a cell WOULD come to is not what the workbook holds: never a
    record of a cell's value or of how it was built."""
    from iron_jarvis.documents.excel_trace import ExcelTraceTool

    book = _expenses(tmp_path / "expenses.xlsx")
    ctx = ToolContext(workspace=tmp_path, session_id="s", agent_run_id="r", config=None, event_bus=None, engine=None)
    res = asyncio.run(ExcelTraceTool().execute({"path": str(book), **args}, ctx))
    assert res.ok, res.error
    assert "source_map" not in res.data


def test_a_turn_with_no_record_at_all_is_left_alone():
    assert link_reply("Total 1,895.90.", [], read_any=False) == "Total 1,895.90."


def test_calculate_alone_is_not_a_read(tmp_path, client):
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    res = _invoke(platform, "calculate", {"expressions": ["=612.40*2+431"]}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    marks, reads = turn.snapshot()
    assert reads == 0 and [m["kind"] for m in marks] == [CALC]
    # The model's answer is what it was: no record in it.
    assert res.output == "#1: =612.40*2+431 = 1,655.80"


# --------------------------------------------------------------------------- #
# the workbook's own formulas, and a sheet's totals
# --------------------------------------------------------------------------- #
def test_a_trace_of_a_saved_workbook_records_how_the_cell_is_built(tmp_path, client):
    book = _expenses(tmp_path / "expenses.xlsx")
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    res = _invoke(platform, "excel_trace", {"path": str(book), "cell": "Expenses!B4"},
                  _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert "#excel/" not in res.output and "source_map" not in res.output
    marks, reads = turn.snapshot()
    assert reads == 1, "a trace reads a file"
    (calc,) = _of(marks, CALC)
    assert calc["key"] == "1775.85" and calc["path"] == str(book)
    assert calc["locator"]["sheet"] == "Expenses" and calc["locator"]["cell"] == "B4"
    assert calc["locator"]["expression"] == "=B2+B3"
    cells = {m["id"]: m for m in _of(marks, "sheet")}
    got = [(i["cell"], i["shown"], cells[i["ids"][0]]["locator"]) for i in calc["locator"]["inputs"]]
    assert got == [("B2", "1,655.8", {"sheet": "Expenses", "cell": "B2"}),
                   ("B3", "120.05", {"sheet": "Expenses", "cell": "B3"})]


def test_a_trace_two_levels_deep_points_a_worked_out_input_at_its_own_calculation(tmp_path, client):
    from openpyxl import Workbook

    from iron_jarvis.documents.excel_recalc import store_results

    path = tmp_path / "deep.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Plan"
    ws["A1"], ws["A2"], ws["A3"], ws["A4"] = 400.5, 250.25, "=A1+A2", "=A3*2"
    wb.save(str(path))
    store_results(path)
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    assert _invoke(platform, "excel_trace", {"path": str(path), "cell": "Plan!A4"},
                   _ctx(tmp_path, platform, turn)).ok
    calcs = {m["locator"]["cell"]: m for m in _of(turn.snapshot()[0], CALC)}
    assert set(calcs) == {"A3", "A4"}
    assert calcs["A4"]["locator"]["inputs"] == [{"name": "Plan!A3", "shown": "650.75", "ids": [calcs["A3"]["id"]]}]


@pytest.mark.parametrize("op", ["sum", "avg"])
def test_a_sheets_sum_and_average_are_worked_out_from_their_cells(tmp_path, client, op):
    book = _expenses(tmp_path / "expenses.xlsx")
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    res = _invoke(platform, "excel_query", {"path": str(book), "sheet": "Expenses", "op": op,
                                            "column": "Amount", "where": [{"column": "Item", "op": "ne", "value": "Total"}]},
                  _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    marks, reads = turn.snapshot()
    assert reads == 1
    (calc,) = _of(marks, CALC)
    assert calc["key"] == {"sum": "1775.85", "avg": "887.925"}[op]
    # Excel's own word for the operation, never the tool's "avg".
    word = {"sum": "SUM", "avg": "AVERAGE"}[op]
    assert calc["locator"]["expression"].startswith(f"{word} of Amount on Expenses"), calc["locator"]
    cells = {m["id"]: m["locator"] for m in _of(marks, "sheet")}
    assert [cells[i["ids"][0]] for i in calc["locator"]["inputs"]] == [
        {"sheet": "Expenses", "cell": "B2"}, {"sheet": "Expenses", "cell": "B3"}]


def test_each_groups_figure_and_the_total_of_all_are_worked_out(tmp_path, client):
    from openpyxl import Workbook

    path = tmp_path / "trips.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Trips"
    ws.append(("City", "Cost"))
    for city, cost in (("Oslo", 410.5), ("Oslo", 220.25), ("Rome", 300.75)):
        ws.append((city, cost))
    wb.save(str(path))
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    assert _invoke(platform, "excel_query", {"path": str(path), "op": "group", "group_by": "City",
                                             "column": "Cost", "agg": "sum"}, _ctx(tmp_path, platform, turn)).ok
    marks = turn.snapshot()[0]
    calcs = {m["key"]: m for m in _of(marks, CALC)}
    assert set(calcs) == {"630.75", "300.75", "931.5"}
    cells = {m["id"]: m["locator"]["cell"] for m in _of(marks, "sheet")}
    assert [cells[i["ids"][0]] for i in calcs["630.75"]["locator"]["inputs"]] == ["B2", "B3"]
    assert [i["ids"] for i in calcs["931.5"]["locator"]["inputs"]] == [
        [calcs["630.75"]["id"]], [calcs["300.75"]["id"]]]


# --------------------------------------------------------------------------- #
# both chat lanes, end to end: "travel plus tax"
# --------------------------------------------------------------------------- #
REPLY = "Travel plus tax comes to 1,775.85."


def _travel_plus_tax_turn(client, tmp_path, monkeypatch, lane) -> str:
    # No Total row: the sum is found in no cell, only in the calculation.
    book = _expenses(tmp_path / "expenses.xlsx", total=False)
    _scripted_router(client.app.state.platform, monkeypatch, [
        [ToolCall(id="c1", name="excel_read", arguments={"path": str(book), "sheet": "Expenses"})],
        [ToolCall(id="c2", name="calculate", arguments={"expressions": [
            {"label": "total", "expression": "=1655.80+120.05"}]})],
    ], REPLY)
    body, _frames = _post_turn(client, lane, {
        "messages": [{"role": "user", "content": "what are travel plus tax in my expenses?"}],
        "tools": ["excel_read", "calculate"],
        "approval_mode": "yolo",
    })
    return body["reply"]


@pytest.mark.parametrize("lane", LANES)
def test_travel_plus_tax_links_to_a_calculation_whose_two_inputs_open_their_cells(
        client, tmp_path, monkeypatch, lane):
    reply = _travel_plus_tax_turn(client, tmp_path, monkeypatch, lane)
    head = reply.split("\n\n")[0]
    links = _LINK.findall(head)
    assert [t for t, _ids in links] == ["1,775.85"], head
    r = client.get(f"/sources/{links[0][1]}")
    assert r.status_code == 200, r.text
    (calc,) = r.json()["marks"]
    assert calc["kind"] == CALC and calc["locator"]["expression"] == "=1655.80+120.05"
    assert calc["context"] == "total: =1655.80+120.05 = 1,775.85" and calc["present"] is True
    places = [[(m["name"], m["locator"], m["present"]) for m in i["marks"]] for i in calc["inputs"]]
    assert places == [
        [("expenses.xlsx", {"sheet": "Expenses", "cell": "B2"}, True)],
        [("expenses.xlsx", {"sheet": "Expenses", "cell": "B3"}, True)],
    ]
    assert [i["shown"] for i in calc["inputs"]] == ["1655.80", "120.05"]


def test_both_lanes_give_the_same_reply(tmp_path, monkeypatch):
    heads = []
    for lane in LANES:
        root = tmp_path / lane
        root.mkdir()
        c = TestClient(create_app(str(root / "home")))
        try:
            with monkeypatch.context() as mp:
                heads.append(re.sub(r"src_[0-9a-f]{16}", "src_X",
                                    _travel_plus_tax_turn(c, root, mp, lane).split("\n\n")[0]))
        finally:
            c.close()
    assert heads[0] == heads[1] == "Travel plus tax comes to [1,775.85](#source/src_X)."


@pytest.mark.parametrize("lane", LANES)
def test_a_total_the_sheet_holds_too_offers_both_places(client, tmp_path, monkeypatch, lane):
    """The sheet's own Total cell and the calculation say the same figure:
    one link, a chooser of the two (the page shows both)."""
    book = _expenses(tmp_path / "expenses.xlsx")
    _scripted_router(client.app.state.platform, monkeypatch, [
        [ToolCall(id="c1", name="excel_read", arguments={"path": str(book), "sheet": "Expenses"})],
        [ToolCall(id="c2", name="calculate", arguments={"expression": "=1655.80+120.05"})],
    ], REPLY)
    body, _ = _post_turn(client, lane, {
        "messages": [{"role": "user", "content": "travel plus tax?"}],
        "tools": ["excel_read", "calculate"], "approval_mode": "yolo",
    })
    (link,) = _LINK.findall(body["reply"].split("\n\n")[0])
    marks = client.get(f"/sources/{link[1]}").json()["marks"]
    assert sorted((m["kind"], m["locator"].get("cell", "")) for m in marks) == [(CALC, ""), ("sheet", "B4")]


@pytest.mark.parametrize("lane", LANES)
def test_a_chat_that_only_calculated_links_the_result_and_dots_nothing(client, monkeypatch, lane):
    _scripted_router(client.app.state.platform, monkeypatch, [
        [ToolCall(id="c1", name="calculate", arguments={"expression": "=612.40*2+431"})],
    ], "It comes to 1,655.80, a bit under 9,999.")
    body, _ = _post_turn(client, lane, {
        "messages": [{"role": "user", "content": "what is 612.40 twice plus 431?"}],
        "tools": ["calculate"], "approval_mode": "yolo",
    })
    head = body["reply"].split("\n\n")[0]
    assert [t for t, _ids in _LINK.findall(head)] == ["1,655.80"], head
    assert "#source/none" not in head and "9,999." in head


def test_the_sources_route_hides_an_input_the_read_policy_refuses_now(client, tmp_path, monkeypatch):
    platform = client.app.state.platform
    book = _expenses(tmp_path / "expenses.xlsx")
    turn = SourceTurn(engine=platform.engine)
    assert _invoke(platform, "excel_trace", {"path": str(book), "cell": "Expenses!B4"},
                   _ctx(tmp_path, platform, turn)).ok
    (calc,) = _of(turn.snapshot()[0], CALC)
    import iron_jarvis.daemon.routes.documents as D

    monkeypatch.setattr(D, "fs_read_ok", lambda p: (False, "not a folder Jarvis may read"))
    (got,) = client.get(f"/sources/{calc['id']}").json()["marks"]
    assert got["context"] == "" and got["locator"]["expression"] == "" and got["present"] is False
    assert [i["shown"] for i in got["inputs"]] == ["", ""]
    assert all(m["context"] == "" and m["present"] is False for i in got["inputs"] for m in i["marks"])


def test_the_sources_route_hides_a_groups_names_the_read_policy_refuses_now(client, tmp_path, monkeypatch):
    """A group's key and an input's name are the file's words: the read
    policy saying no now hides them with the line (30-a: not even the
    line)."""
    from openpyxl import Workbook

    path = tmp_path / "trips.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.title = "Trips"
    ws.append(("Team", "Cost"))
    for team, cost in (("Northwind Blue", 410.5), ("Southgate Green", 300.75)):
        ws.append((team, cost))
    wb.save(str(path))
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    assert _invoke(platform, "excel_query", {"path": str(path), "op": "group", "group_by": "Team",
                                             "column": "Cost", "agg": "sum"}, _ctx(tmp_path, platform, turn)).ok
    calcs = {m["key"]: m for m in _of(turn.snapshot()[0], CALC)}
    ids = ",".join(m["id"] for m in calcs.values())
    seen = client.get(f"/sources/{ids}").json()["marks"]
    # Allowed: the names are there (so the refusal below is what hides them).
    assert any("Northwind Blue" in str(m["locator"]) for m in seen)
    import iron_jarvis.daemon.routes.documents as D

    monkeypatch.setattr(D, "fs_read_ok", lambda p: (False, "not a folder Jarvis may read"))
    got = client.get(f"/sources/{ids}").json()["marks"]
    assert len(got) == 3
    for word in ("Northwind", "Southgate", "Team", "Cost"):
        assert word not in str(got), (word, got)
    assert all(not m["locator"].get("label") and not m["locator"]["expression"] for m in got)
    assert all(i["name"] == "" and i["shown"] == "" for m in got for i in m["inputs"])


def test_the_link_prefixes_are_the_dashboards():
    ts = (Path(__file__).resolve().parents[1] / "dashboard" / "lib" / "sourceLink.ts").read_text(encoding="utf-8")
    assert f'CALC_KIND = "{S.CALC}"' in ts and f'EXCEL_KIND = "{S.EXCEL}"' in ts
