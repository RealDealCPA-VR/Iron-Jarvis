"""Idea 31-c: it learns where things go.

"The second time, bank statements go where you put the first ones without
being asked." Real files in temp folders, the real registry, the real card
routes (Confirm, Undo) and the real Undo journal; only the planning model is
scripted, and it proposes ANOTHER folder the second time, so a learned
folder can only come from Iron Jarvis's own record:

* a folder's file (31-b) and a scan's document (31-a) of the same kind from
  the same sender is planned into the folder the first one went to (the
  user's own choice on the card), and Confirm puts it there;
* the same kind from another sender, or another kind from the same sender,
  keeps the model's folder;
* an Undo un-teaches it; a folder that is gone is never made again from
  memory; a folder outside the one being sorted is not used;
* a sort made in Local only work teaches only Local only plans;
* the client wall: a document that names a confirmed client goes into that
  client's folder; a learned folder inside a client's folder is never used
  for a document that does not name that client.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.documents import sort_memory as M
from iron_jarvis.providers import egress
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.workmap import keys
from iron_jarvis.workmap.clients import names, store
from iron_jarvis.workmap.models import CLIENT_CONFIRMED, WorkClient, WorkClientFolder

pytestmark = pytest.mark.timeout(300)

_LINE_RX = re.compile(r"^\[(\d+)\] (.+?) \(", re.M)

#: What each file is, by the start of its name: (kind, sender, the model's folder).
WHAT = {
    "nw_": ("bank statement", "Northwind Bank", "Statements"),
    "hb_": ("bank statement", "Harbor Bank", "Statements"),
    "nl_": ("letter", "Northwind Bank", "Letters"),
    "cp_": ("electricity bill", "City Power", "Bills"),
}


class SortPlanner:
    """A scripted router for a folder's planning call: every file of a known
    kind is proposed into the model's own folder (never the learned one)."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.answers: list[list[dict]] = []
        self.manager = None
        #: Files the model says to leave where they are.
        self.stay: set[str] = set()

    async def complete(self, *, system="", messages=None, tools=None, **kw):
        prompt = messages[0].content if messages else ""
        self.calls.append({"system": system, "prompt": prompt})
        out = []
        for n, rel in _LINE_RX.findall(prompt):
            name = rel.split("/")[-1]
            what = WHAT.get(name[:3])
            if what is None:
                continue
            out.append({"n": int(n), "folder": what[2], "name": name.rsplit(".", 1)[0], "kind": what[0],
                        "sender": what[1], "reason": "by what it is", "stay": name in self.stay})
        self.answers.append(out)
        return RouteResult(LLMResponse(text=json.dumps({"files": out})), "anthropic", "planner-model")


def _write(folder: Path, name: str, extra: str = "") -> Path:
    kind, sender, _ = WHAT[name[:3]]
    p = folder / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{sender}\nThis is a {kind} for {name[3:6]} 2026.\n{extra}\nAmount 1,204.50\n", encoding="utf-8")
    return p


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    client = TestClient(create_app(str(tmp_path / "home")))
    p = client.app.state.platform
    ws = tmp_path / "Intake"
    ws.mkdir()
    planner = SortPlanner()
    monkeypatch.setattr(p.router, "complete", planner.complete)
    yield p, client, ws, planner
    client.close()


def _ctx(p, ws: Path, turn_id: str) -> ToolContext:
    from iron_jarvis.documents.sources import SourceTurn

    return ToolContext(
        workspace=ws, session_id="chat", agent_run_id="chat", config=p.config,
        event_bus=p.event_bus, engine=p.engine, thread_id="thr_sort",
        source_turn=SourceTurn(thread_id="thr_sort", turn_id=turn_id, engine=p.engine),
    )


def _plan(p, ws: Path, path: "Path | None" = None, turn_id: str = "turn-plan", **extra) -> dict:
    r = asyncio.run(p.registry.invoke(
        "stack_plan", {"path": str(path or ws), **extra}, _ctx(p, ws, turn_id), p.permissions, None,
        session_allow={"stack_plan"}, allowed_names={"stack_plan"},
    ))
    assert r.ok, r.error
    return r.data["stack_plan"]


def _row(card: dict, rel: str) -> dict:
    return next(r for r in card["rows"] if r["from"] == rel)


def _confirm(client, card: dict, rows=None) -> dict:
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={"rows": rows} if rows else {})
    assert res.status_code == 200, res.text
    return res.json()


def _first_sort(p, client, ws: Path) -> dict:
    """The first statement: the model proposes "Statements"; the user puts it
    in Money/Northwind on the card and presses Confirm."""
    _write(ws, "nw_jan.txt")
    card = _plan(p, ws, turn_id="turn-1")
    assert _row(card, "nw_jan.txt")["to"] == "Statements/nw_jan.txt"
    _confirm(client, card, [{"from": "nw_jan.txt", "to": "Money/Northwind/nw_jan.txt"}])
    assert (ws / "Money" / "Northwind" / "nw_jan.txt").is_file()
    return card


# --------------------------------------------------------------------------- #
# a folder's files (31-b)
# --------------------------------------------------------------------------- #
def test_a_second_statement_from_the_same_sender_is_planned_into_the_folder_the_first_one_went_to(desk):
    p, client, ws, planner = desk
    _first_sort(p, client, ws)

    _write(ws, "nw_feb.txt")
    card = _plan(p, ws, turn_id="turn-2")
    # The model proposed its own folder again ...
    said = {a["name"]: a["folder"] for a in planner.answers[-1]}
    assert said["nw_feb"] == "Statements"
    # ... and the plan puts it where the first one went, saying why.
    row = _row(card, "nw_feb.txt")
    assert row["to"] == "Money/Northwind/nw_feb.txt", card["rows"]
    assert row["reason"] == M.LEARNED_REASON
    assert _row(card, "Money/Northwind/nw_jan.txt")["to"] == "Money/Northwind/nw_jan.txt", "the first one stays"
    # The card never shows what it is or who sent it.
    assert all(set(r) <= {"from", "to", "trash", "same_as", "reason", "read"} for r in card["rows"])

    out = _confirm(client, card)
    assert (ws / "Money" / "Northwind" / "nw_feb.txt").is_file() and not (ws / "Statements").exists()
    assert str(ws / "Money" / "Northwind" / "nw_feb.txt") in out["output"], "every path is reported, absolute"


def test_only_the_files_that_arrived_are_planned_and_they_go_where_the_last_one_went(desk):
    p, client, ws, planner = desk
    _first_sort(p, client, ws)
    _write(ws, "cp_feb.txt")  # already here: not part of this plan
    arrived = _write(ws, "nw_mar.txt")
    card = _plan(p, ws, turn_id="turn-2", files=[str(arrived)])
    assert [r["from"] for r in card["rows"]] == ["nw_mar.txt"]
    assert card["rows"][0]["to"] == "Money/Northwind/nw_mar.txt"
    assert "cp_feb.txt" not in planner.calls[-1]["prompt"], "nothing else of the folder is sent"


def test_the_same_kind_from_another_sender_or_another_kind_from_the_same_sender_keeps_the_models_folder(desk):
    p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    _write(ws, "hb_feb.txt")
    _write(ws, "nl_feb.txt")
    _write(ws, "nw_feb.txt")
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "hb_feb.txt")["to"] == "Statements/hb_feb.txt"
    assert _row(card, "nl_feb.txt")["to"] == "Letters/nl_feb.txt"
    assert _row(card, "nw_feb.txt")["to"] == "Money/Northwind/nw_feb.txt"


def test_a_file_the_model_leaves_where_it_is_is_never_moved_from_memory(desk):
    p, client, ws, planner = desk
    _first_sort(p, client, ws)
    _write(ws, "nw_feb.txt")
    planner.stay = {"nw_feb.txt"}
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "nw_feb.txt")["to"] == "nw_feb.txt"
    assert _row(card, "nw_feb.txt")["reason"] != M.LEARNED_REASON


def test_an_undo_unteaches_it(desk):
    p, client, ws, _planner = desk
    # The folder was there before the sort, so the Undo leaves it: only the
    # record of the sort is gone.
    (ws / "Money" / "Northwind").mkdir(parents=True)
    first = _first_sort(p, client, ws)
    res = client.post(f"/documents/stack/{first['plan_id']}/undo")
    assert res.status_code == 200, res.text
    assert (ws / "nw_jan.txt").is_file() and (ws / "Money" / "Northwind").is_dir()
    _write(ws, "nw_feb.txt")
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "nw_feb.txt")["to"] == "Statements/nw_feb.txt"
    assert _row(card, "nw_jan.txt")["to"] == "Statements/nw_jan.txt"


def test_a_folder_that_is_gone_is_never_made_again_from_memory(desk):
    p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    os.replace(ws / "Money" / "Northwind" / "nw_jan.txt", ws / "nw_jan.txt")
    shutil.rmtree(ws / "Money")
    _write(ws, "nw_feb.txt")
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "nw_feb.txt")["to"] == "Statements/nw_feb.txt"


def test_a_learned_folder_outside_the_folder_being_sorted_is_not_used(desk):
    p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    inbox = ws / "Inbox"
    _write(inbox, "nw_feb.txt")
    card = _plan(p, ws, path=inbox, turn_id="turn-2")
    assert _row(card, "nw_feb.txt")["to"] == "Statements/nw_feb.txt"


def test_a_sort_in_local_only_work_teaches_only_local_only_plans(desk):
    p, client, ws, _planner = desk
    _write(ws, "nw_jan.txt")
    with egress.local_only_scope(True):
        card = _plan(p, ws, turn_id="turn-1")
    _confirm(client, card, [{"from": "nw_jan.txt", "to": "Money/Northwind/nw_jan.txt"}])
    _write(ws, "nw_feb.txt")
    plain = _plan(p, ws, turn_id="turn-2")
    assert _row(plain, "nw_feb.txt")["to"] == "Statements/nw_feb.txt"
    with egress.local_only_scope(True):
        local = _plan(p, ws, turn_id="turn-3")
    assert _row(local, "nw_feb.txt")["to"] == "Money/Northwind/nw_feb.txt"


# --------------------------------------------------------------------------- #
# the client wall
# --------------------------------------------------------------------------- #
HARTLEY_ID, HARTLEY = "client_00000000031c", "Hartley"


def _confirmed_client(p, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with session_scope(p.engine) as db:
        db.add(WorkClient(id=HARTLEY_ID, name=HARTLEY, name_key=names.name_key(HARTLEY),
                          signature=names.signature(HARTLEY), status=CLIENT_CONFIRMED))
        db.add(WorkClientFolder(folder_key=keys.folder_key(keys.home_folder(str(folder))),
                                client_id=HARTLEY_ID, folder=str(folder)))
        db.commit()
    store.bump_version()


def test_a_document_naming_a_client_goes_to_their_folder_and_the_wall_keeps_others_out(desk):
    p, client, ws, _planner = desk
    _confirmed_client(p, ws / "Clients" / "Hartley")
    _write(ws, "nw_jan.txt", "Prepared for Hartley")
    card = _plan(p, ws, turn_id="turn-1")
    row = _row(card, "nw_jan.txt")
    assert row["to"] == "Clients/Hartley/Statements/nw_jan.txt", card["rows"]
    assert row["reason"] == "In Hartley's folder, since it names them."
    _confirm(client, card)

    # The same bank's statement for someone else: never into Hartley's folder.
    _write(ws, "nw_feb.txt", "Prepared for Morgan")
    # And one that names Hartley: where the last one went.
    _write(ws, "nw_mar.txt", "Prepared for Hartley")
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "nw_feb.txt")["to"] == "Statements/nw_feb.txt"
    assert _row(card, "nw_mar.txt")["to"] == "Clients/Hartley/Statements/nw_mar.txt"
    assert _row(card, "nw_mar.txt")["reason"] == M.LEARNED_REASON


def test_with_the_client_tables_unreadable_no_learned_folder_is_used(desk, monkeypatch):
    p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    from iron_jarvis.workmap.clients import store as clients_store

    def _broken(_engine):
        raise clients_store.ClientsUnreadable()

    monkeypatch.setattr(clients_store, "load_map", _broken)
    _write(ws, "nw_feb.txt")
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "nw_feb.txt")["to"] == "Statements/nw_feb.txt"


# --------------------------------------------------------------------------- #
# a scan's documents (31-a)
# --------------------------------------------------------------------------- #
def _scan(path: Path, month: str) -> Path:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for head, title in (("Northwind Bank", "Bank statement"), ("City Power", "Electricity bill")):
        for k in (1, 2):
            pdf.add_page()
            pdf.cell(0, 8, head, new_x="LMARGIN", new_y="NEXT")
            pdf.cell(0, 8, f"{title} for {month} 2026", new_x="LMARGIN", new_y="NEXT")
            pdf.cell(0, 8, f"Page {k} of 2", new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(path))
    return path


SCAN_ANSWER = {"documents": [
    {"pages": [1, 2], "title": "Bank statement", "date": "2026-01", "sender": "Northwind Bank",
     "kind": "bank statement", "folder": "Statements"},
    {"pages": [3, 4], "title": "Electricity bill", "date": "2026-01", "sender": "City Power",
     "kind": "electricity bill", "folder": "Bills"},
]}


class ScanPlanner:
    def __init__(self) -> None:
        self.manager = None
        self.calls = 0

    async def complete(self, *, system="", messages=None, tools=None, **kw):
        self.calls += 1
        return RouteResult(LLMResponse(text=json.dumps(SCAN_ANSWER)), "anthropic", "planner-model")


def test_a_scans_statement_goes_where_the_last_one_went_and_an_undo_unteaches_it(desk, monkeypatch):
    p, client, ws, _planner = desk
    monkeypatch.setattr(p.router, "complete", ScanPlanner().complete)
    (ws / "Money" / "Northwind").mkdir(parents=True)  # there before: the Undo leaves it
    first = _plan(p, ws, path=_scan(ws / "scan_jan.pdf", "January"), turn_id="turn-1")
    docs = first["documents"]
    assert [d["folder"] for d in docs] == ["Statements", "Bills"]
    edits = [{"pages": d["pages"], "name": d["name"], "folder": "Money/Northwind" if i == 0 else d["folder"]}
             for i, d in enumerate(docs)]
    res = client.post(f"/documents/stack/{first['plan_id']}/apply", json={"documents": edits})
    assert res.status_code == 200, res.text
    assert any(Path(f["path"]).parent == ws / "Money" / "Northwind" for f in res.json()["files"])

    second = _plan(p, ws, path=_scan(ws / "scan_feb.pdf", "February"), turn_id="turn-2")
    assert [d["folder"] for d in second["documents"]] == ["Money/Northwind", "Bills"]

    res = client.post(f"/documents/stack/{first['plan_id']}/undo")
    assert res.status_code == 200, res.text
    assert (ws / "Money" / "Northwind").is_dir()
    third = _plan(p, ws, path=ws / "scan_feb.pdf", turn_id="turn-3")
    assert [d["folder"] for d in third["documents"]] == ["Statements", "Bills"]
