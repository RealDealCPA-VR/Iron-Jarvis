"""Idea 30-b: a cell of a workbook open in Excel jumps there, with no link
written by the model (v1.710.0).

Every door that reads a workbook OPEN in Excel records its figures at their
cells there (``{workbook, sheet, cell}``, kind ``excel``), by code:

* ``excel_live_look`` with a range;
* ``excel_trace`` on ``live:`` (the cells a worked-out cell is made from);
* ``excel_read`` / ``excel_query`` on ``live:`` (they read a fresh copy: its
  cells are recorded as the open workbook's, never as the copy that is
  swept ten minutes later);
* ``excel_live_edit``: the cells it changed, as they are now (it reads
  nothing, so it is not a read).

The reply draws a figure read only from such cells as the existing
``#excel/`` press, and a cell named in it (``Data!B2``, ``'Q1 Sales'!B13``)
the same way. The answers no longer tell the model how to write such a link
(``link_hint`` is retired), and a ``#excel/`` link the model writes anyway
is turned back into words, in both lanes, and in the history sent back.

Excel is a stand-in here (the child's answers, scripted); the real child is
exercised on Windows by ``tests/test_excel_live_real_v1466.py``.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.documents import excel_live as L
from iron_jarvis.documents import sources as S
from iron_jarvis.documents.sources import CALC, EXCEL, SourceTurn, link_reply, strip_model_links
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.tools.base import ToolContext
from tests.test_wave3_chat_lanes_v1311 import _post_turn, _scripted_router

LANES = ("post", "stream")
_CELL_LINK = re.compile(r"\[([^\]]+)\]\((#excel/[^)]+)\)")


def _budget(path: Path) -> Path:
    from openpyxl import Workbook

    from iron_jarvis.documents.excel_recalc import store_results

    wb = Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(("Item", "Amount"))
    ws.append(("Travel", 1655.80))
    ws.append(("Tax", 120.05))
    ws.append(("Total", "=B2+B3"))
    wb.save(str(path))
    store_results(path)
    return path


class StandInExcel:
    """The child's answers: a look at Data!A1:B3 of Budget.xlsx, a copy of
    the open workbook (``book``) for the file tools, and a change."""

    def __init__(self, book: "Path | None" = None, source: str = "") -> None:
        self.book, self.source = book, source
        self.asked: list[dict] = []

    def __call__(self, request: dict, timeout: float) -> dict:
        self.asked.append(request)
        op = request["op"]
        if op == "look":
            out = {"ok": True, "excel_open": True, "protected_view": [],
                   "workbooks": [{"name": "Budget.xlsx", "path": self.source, "saved": True, "active": True,
                                  "sheets": [{"name": "Data", "visible": True, "used": "A1:B4"}]}],
                   "active": {"workbook": "Budget.xlsx", "sheet": "Data", "selection": "B2", "cell": "B2"}}
            if request.get("range"):
                out["range"] = {"workbook": "Budget.xlsx", "path": self.source, "sheet": "Data", "address": "A1:B3",
                                "rows": [["Item", "Amount"], ["Travel", 1655.8], ["Tax", 120.05]],
                                "formulas": {}, "truncated": False, "total_rows": 3}
            return out
        if op == "snapshot":
            out = Path(request["dir"]) / "Budget.xlsx"
            shutil.copy(self.book, out)
            return {"ok": True, "path": str(out), "workbook": "Budget.xlsx", "source": self.source, "saved": True}
        if op == "goto":
            return {"ok": True, "workbook": request["workbook"], "sheet": request["sheet"], "address": request["cell"]}
        return {"ok": False, "error": f"no stand-in for {op}"}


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


def _live(marks: "list[dict]") -> "list[tuple[str, dict]]":
    return sorted((m["key"], m["locator"]) for m in marks if m["kind"] == EXCEL)


WANT = [("120.05", {"workbook": "Budget.xlsx", "sheet": "Data", "cell": "B3"}),
        ("1655.8", {"workbook": "Budget.xlsx", "sheet": "Data", "cell": "B2"})]


# --------------------------------------------------------------------------- #
# what each door records
# --------------------------------------------------------------------------- #
def test_the_two_addresses_are_the_same(tmp_path):
    assert S.EXCEL_LINK_PREFIX == L.CELL_LINK_PREFIX
    for parts in (("Budget 2026.xlsx", "Q1 Sales", "B13"), ("a/b%.xlsx", "Data", "C7")):
        assert S.excel_cell_link(*parts) == L.cell_link(*parts)


def test_a_look_records_each_figure_at_its_cell_and_says_nothing_of_links(tmp_path, client, monkeypatch):
    monkeypatch.setattr(L, "_ask_worker", StandInExcel(source=str(tmp_path / "Budget.xlsx")))
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    res = _invoke(platform, "excel_live_look", {"range": "A1:B3"}, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert "#excel/" not in res.output and "jump" not in res.output and "source_map" not in res.output
    marks, reads = turn.snapshot()
    assert reads == 1 and _live(marks) == WANT
    assert {m["path"] for m in marks} == {str(tmp_path / "Budget.xlsx")}


def test_a_look_with_no_range_records_nothing(tmp_path, client, monkeypatch):
    monkeypatch.setattr(L, "_ask_worker", StandInExcel())
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    assert _invoke(platform, "excel_live_look", {}, _ctx(tmp_path, platform, turn)).ok
    assert turn.snapshot() == ([], 0)


@pytest.mark.parametrize(("tool", "args"), [
    ("excel_read", {"path": "live:Budget.xlsx", "sheet": "Data"}),
    ("excel_query", {"path": "live:Budget.xlsx", "sheet": "Data", "op": "filter",
                     "where": [{"column": "Item", "op": "ne", "value": "Total"}]}),
])
def test_a_file_tool_reading_the_open_workbook_records_its_cells_there_not_the_copy(
        tmp_path, client, monkeypatch, tool, args):
    (tmp_path / "saved").mkdir()
    book = _budget(tmp_path / "saved" / "Budget.xlsx")
    monkeypatch.setattr(L, "_ask_worker", StandInExcel(book, source=str(book)))
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    res = _invoke(platform, tool, args, _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    marks, _ = turn.snapshot()
    got = [x for x in _live(marks) if x[0] in ("1655.8", "120.05")]
    assert got == WANT
    assert not [m for m in marks if m["kind"] == "sheet"], "never a mark of the copy that is swept"
    assert {m["path"] for m in marks} == {str(book)}


def test_a_trace_of_the_open_workbook_works_out_its_cell_from_cells_there(tmp_path, client, monkeypatch):
    (tmp_path / "saved").mkdir()
    book = _budget(tmp_path / "saved" / "Budget.xlsx")
    monkeypatch.setattr(L, "_ask_worker", StandInExcel(book, source=str(book)))
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    res = _invoke(platform, "excel_trace", {"path": "live:Budget.xlsx", "cell": "Data!B4"},
                  _ctx(tmp_path, platform, turn))
    assert res.ok, res.error
    assert "#excel/" not in res.output and "jump" not in res.output
    marks, reads = turn.snapshot()
    assert reads == 1
    (calc,) = [m for m in marks if m["kind"] == CALC]
    assert {k: calc["locator"][k] for k in ("workbook", "sheet", "cell")} == {
        "workbook": "Budget.xlsx", "sheet": "Data", "cell": "B4"}
    cells = {m["id"]: m["locator"] for m in marks if m["kind"] == EXCEL}
    assert [cells[i["ids"][0]] for i in calc["locator"]["inputs"]] == [WANT[1][1], WANT[0][1]]


def test_a_change_records_the_cells_as_they_are_now_and_is_not_a_read():
    smap = L.changed_cells_map("Budget.xlsx", [
        {"sheet": "Data", "cell": "B2", "before": 1655.8, "after": 1700.25},
        {"sheet": "Data", "cell": "$C$9", "before": None, "after": "note"},
    ])
    assert smap and smap["read"] is False and smap["kind"] == EXCEL
    assert [c[:3] for c in smap["cells"]] == [["Data", "B2", "1700.25"]]


def test_the_change_tool_hands_its_changed_cells_to_the_record(tmp_path, monkeypatch):
    from tests.test_excel_live_v1466 import EDIT, FakeExcel
    from tests.test_excel_live_v1466 import _ctx as live_ctx

    fake = FakeExcel()
    fake.apply["changes"] = [{"sheet": "Data", "cell": "B4", "before": 0.05, "after": 0.08}]
    monkeypatch.setattr(L, "_ask_worker", fake)
    tool = L.ExcelLiveEditTool()
    args = dict(EDIT)

    async def go():
        await tool.capture_undo(args, live_ctx(tmp_path))
        return await tool.execute(args, live_ctx(tmp_path))

    res = asyncio.run(go())
    assert res.ok, res.error
    assert "#excel/" not in res.output and "jump" not in res.output
    smap = res.data["source_map"]
    assert smap["kind"] == EXCEL and smap["read"] is False and smap["workbook"] == "Budget.xlsx"
    assert [c[:3] for c in smap["cells"]] == [["Data", "B4", "0.08"]]


def test_no_answer_says_how_to_write_a_cell_link():
    import inspect

    from iron_jarvis.documents import excel_trace as T

    assert not hasattr(L, "link_hint")
    for module in (L, T):
        assert "To let the user jump to a cell" not in inspect.getsource(module)


# --------------------------------------------------------------------------- #
# the reply
# --------------------------------------------------------------------------- #
def _live_marks() -> "list[dict]":
    return [{"id": f"src_{i:016x}", "key": key, "kind": EXCEL, "path": "", "locator": loc}
            for i, (key, loc) in enumerate(WANT, start=1)]


def test_a_figure_read_only_in_excel_shows_its_cell_and_a_cell_name_does_too():
    out = link_reply("Travel is 1,655.80 (Data!B2), tax 120.05 in data!$B$3; Notes!B2 is not read.", _live_marks())
    assert out == (
        "Travel is [1,655.80](#excel/Budget.xlsx/Data/B2) ([Data!B2](#excel/Budget.xlsx/Data/B2)), "
        "tax [120.05](#excel/Budget.xlsx/Data/B3) in [data!$B$3](#excel/Budget.xlsx/Data/B3); Notes!B2 is not read."
    )


def test_a_quoted_sheet_and_a_name_with_a_space_are_read_whole():
    marks = [{"id": "src_aaaa1111aaaa1111", "key": "400.5", "kind": EXCEL, "path": "",
              "locator": {"workbook": "Plan.xlsx", "sheet": "My Notes", "cell": "A1"}},
             {"id": "src_bbbb2222bbbb2222", "key": "250.25", "kind": EXCEL, "path": "",
              "locator": {"workbook": "Plan.xlsx", "sheet": "Notes", "cell": "A1"}},
             {"id": "src_cccc3333cccc3333", "key": "330.5", "kind": EXCEL, "path": "",
              "locator": {"workbook": "Plan.xlsx", "sheet": "Q1 Sales", "cell": "A1"}}]
    out = link_reply("See My Notes!A2, 'Q1 Sales'!B13 and `Notes!A1`.", marks)
    assert out == ("See [My Notes!A2](#excel/Plan.xlsx/My%20Notes/A2), "
                   "['Q1 Sales'!B13](#excel/Plan.xlsx/Q1%20Sales/B13) and `Notes!A1`.")


def test_a_sheet_two_open_workbooks_share_is_not_guessed():
    marks = _live_marks() + [{"id": "src_dddd4444dddd4444", "key": "999.5", "kind": EXCEL, "path": "",
                              "locator": {"workbook": "Other.xlsx", "sheet": "Data", "cell": "A1"}}]
    assert link_reply("Look at Data!B2.", marks) == "Look at Data!B2."


def test_a_figure_also_read_from_a_file_keeps_its_chooser():
    marks = _live_marks() + [{"id": "src_eeee5555eeee5555", "key": "1655.8", "kind": "pdf", "path": "C:/f/a.pdf",
                              "locator": {"page": 1, "line": 2}}]
    out = link_reply("Travel is 1,655.80.", marks)
    assert out == "Travel is [1,655.80](#source/src_0000000000000002,src_eeee5555eeee5555)."


def test_one_figure_in_two_cells_offers_a_chooser_not_the_first_cell():
    """30-a: several places with the same value are one link to a chooser.
    A figure read only in Excel but in two cells is no exception; one read
    twice at ONE cell still shows that cell."""
    two = [{"id": "src_aaaa1111aaaa1111", "key": "1200", "kind": EXCEL, "path": "",
            "locator": {"workbook": "B.xlsx", "sheet": "Data", "cell": "B2"}},
           {"id": "src_bbbb2222bbbb2222", "key": "1200", "kind": EXCEL, "path": "",
            "locator": {"workbook": "B.xlsx", "sheet": "Data", "cell": "C9"}}]
    out = link_reply("Q1 was 1,200 and Q4 was 1,200 too.", two)
    assert "#excel/" not in out
    assert out == ("Q1 was [1,200](#source/src_aaaa1111aaaa1111,src_bbbb2222bbbb2222) and "
                   "Q4 was [1,200](#source/src_aaaa1111aaaa1111,src_bbbb2222bbbb2222) too.")
    once = [two[0], {**two[0], "id": "src_cccc3333cccc3333"}]
    assert link_reply("Q1 was 1,200.", once) == "Q1 was [1,200](#excel/B.xlsx/Data/B2)."


@pytest.mark.parametrize("forged", [
    "[Data!B2](#excel/Budget.xlsx/Data/B2)",
    "[Data!B2](<#excel/Budget.xlsx/Data/B2>)",
    "[Data!B2](&#35;excel/Budget.xlsx/Data/B2)",
    "[Data!B2][c]\n\n[c]: #excel/Budget.xlsx/Data/B2",
])
def test_a_model_written_cell_link_is_turned_back_into_words(forged):
    assert "#excel" not in strip_model_links(forged).lower() and "Data!B2" in strip_model_links(forged)
    # Even with no record at all (a plain chat), and in what goes back to the model.
    assert "excel/" not in link_reply(forged, [], read_any=False)
    hist = S.history_without_figure_links([{"role": "assistant", "content": forged}])
    assert "#excel/" not in hist[0]["content"]


# --------------------------------------------------------------------------- #
# every door that hands a saved reply on: a reply holding only a cell's link
# --------------------------------------------------------------------------- #
#: A saved reply whose one link is a cell's (no ``#source/`` in it). The cell
#: is B13: its digits are no number on record.
CELL_LINKED = "Total [48,210.00](#excel/Budget.xlsx/Data/B13) for the year."


def test_the_gate_of_every_door_sees_a_cell_link():
    assert S.has_figure_link(CELL_LINKED) and S.has_figure_link("[x](#source/none)")
    assert not S.has_figure_link("Total 48,210.00 [see](https://example.test/a).")


def test_a_shared_chat_carries_a_cells_words_not_its_link():
    from iron_jarvis.daemon.routes.chat import _share_transcript

    out = _share_transcript("Wages", "", None, [
        {"role": "user", "content": "what were the wages?"}, {"role": "assistant", "content": CELL_LINKED},
    ])
    assert "excel/" not in out and "Total 48,210.00 for the year." in out


def test_an_earlier_chat_added_to_a_message_reaches_the_model_without_a_cells_link():
    from iron_jarvis.daemon.chat_refs import render_snapshot

    text, _short = render_snapshot([{"role": "assistant", "content": CELL_LINKED}], 4000)
    assert "excel/" not in text and "Total 48,210.00 for the year." in text


def test_the_recap_never_reads_a_cells_link():
    from iron_jarvis.workmap.recap import check, lines_of, transcript_text

    msgs = [{"role": "user", "content": "what were the wages?"}, {"role": "assistant", "content": CELL_LINKED}]
    shown = transcript_text(lines_of(msgs))
    assert "excel/" not in shown and "Total 48,210.00 for the year." in shown
    # The check's own reading of what was shown: the cell's address is gone.
    for text in (shown, "Assistant: " + CELL_LINKED):
        assert not check("Done: 13 invoices were filed.", shown=text).lines
    assert check("Done: wages were 48,210.", shown=shown).lines


def test_the_recap_check_drops_a_cells_link_from_what_was_shown(monkeypatch):
    """The second door of the recap: ``check(shown=...)`` itself reads the
    shown text through the gate (a transcript passed in raw)."""
    import iron_jarvis.documents.sources as src
    from iron_jarvis.workmap.recap import check

    seen: list[str] = []
    real = src.without_figure_links
    monkeypatch.setattr(src, "without_figure_links", lambda t: seen.append(t) or real(t))
    check("Done: wages were 48,210.", shown="Assistant: " + CELL_LINKED)
    assert seen == ["Assistant: " + CELL_LINKED]


def test_history_search_keeps_a_cells_words_never_its_link(tmp_path):
    from iron_jarvis.core.db import init_db, make_engine
    from iron_jarvis.search import SearchIndex

    engine = make_engine(tmp_path / "history.db")
    init_db(engine)
    index = SearchIndex(engine)
    index.sync_thread("thr_wages", "chat", "Wages", "", [
        {"role": "user", "content": "what were the wages?", "at": "2026-11-20T08:00:00+00:00"},
        {"role": "assistant", "content": CELL_LINKED, "at": "2026-11-20T08:00:01+00:00"},
    ])
    hits = index.search("wages year", limit=10)
    assert hits, "the saved reply was not found"
    text = " ".join(f"{h.snippet} {h.title}" for h in hits)
    assert "excel/" not in text and "Budget.xlsx" not in text


async def test_a_round_given_the_chat_carries_a_cells_words_not_its_link(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from iron_jarvis.agents.remote import RemoteAgentRegistry
    from iron_jarvis.agents.threads import AgentThreads, clean_participants
    from iron_jarvis.daemon.auth import TASK_DOOR_PATH

    monkeypatch.delenv("IRONJARVIS_TOKEN", raising=False)
    app = create_app(str(tmp_path / "laptop"))
    platform = app.state.platform
    RemoteAgentRegistry(platform.engine).upsert("desk", f"http://b-pc:8787{TASK_DOOR_PATH}", "http-task")
    seen: list[dict] = []

    async def fake_run(self, record, task, secret_get, **kw):
        seen.append(kw)
        return {"ok": True, "result": "noted"}

    monkeypatch.setattr(RemoteAgentRegistry, "run", fake_run)
    threads = AgentThreads(platform.engine)
    room = threads.create("room", clean_participants([{"source": "remote", "name": "desk", "role": "participant"}]))
    await threads.run_round(
        room.id, "@desk go on", SimpleNamespace(platform=platform), directed=["desk"],
        chat_history=[{"who": "user", "content": "what were the wages?"},
                      {"who": "jarvis", "content": CELL_LINKED}],
    )
    assert seen, "the other computer was not asked"
    sent = json.dumps(seen[-1].get("history"), default=str)
    assert "48,210.00" in sent, sent
    assert "excel/" not in sent and "Budget.xlsx" not in sent, sent


# --------------------------------------------------------------------------- #
# both chat lanes, end to end
# --------------------------------------------------------------------------- #
REPLY = "Travel is 1,655.80 in Data!B2. [The tax](#excel/Other.xlsx/Hidden/A1) is next to it."


@pytest.mark.parametrize("lane", LANES)
def test_a_look_turn_links_its_figure_and_cell_to_excel_from_the_record(client, tmp_path, monkeypatch, lane):
    monkeypatch.setattr(L, "_ask_worker", StandInExcel(source=str(tmp_path / "Budget.xlsx")))
    _scripted_router(client.app.state.platform, monkeypatch,
                     [[ToolCall(id="c1", name="excel_live_look", arguments={"range": "A1:B3"})]], REPLY)
    body, _ = _post_turn(client, lane, {
        "messages": [{"role": "user", "content": "what is travel in the open workbook?"}],
        "tools": ["excel_live_look"], "approval_mode": "yolo",
    })
    head = body["reply"].split("\n\n")[0]
    assert _CELL_LINK.findall(head) == [
        ("1,655.80", "#excel/Budget.xlsx/Data/B2"), ("Data!B2", "#excel/Budget.xlsx/Data/B2"),
    ], head
    # The model's own cell link lost its link; the words stay.
    assert "The tax is next to it." in head


def test_the_sources_route_names_an_excel_mark_by_its_workbook(client, tmp_path, monkeypatch):
    monkeypatch.setattr(L, "_ask_worker", StandInExcel(source=""))  # a workbook never saved
    platform = client.app.state.platform
    turn = SourceTurn(engine=platform.engine)
    assert _invoke(platform, "excel_live_look", {"range": "A1:B3"}, _ctx(tmp_path, platform, turn)).ok
    ids = ",".join(m["id"] for m in turn.snapshot()[0])
    marks = client.get(f"/sources/{ids}").json()["marks"]
    assert [(m["name"], m["kind"], m["present"], bool(m["context"])) for m in marks] == [
        ("Budget.xlsx", EXCEL, True, True)] * 2
