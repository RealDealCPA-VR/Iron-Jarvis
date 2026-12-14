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
* a sort made in Local only work (a folder's or a scan's) teaches only
  Local only plans; only a call that succeeded, was not undone and was not a
  rehearsal teaches; a "Not sure" document is never filed from memory; a
  learned folder a scan's plan would spell another way, or deeper than a
  plan may write, is not used;
* the client wall: a document that names a confirmed client goes into that
  client's folder; a learned folder inside a client's folder (a confirmed
  client's, or a name under a Clients folder) is never used for a document
  that does not name that client, unless the folder being sorted is inside
  that same folder; a folder whose owner cannot be read is never used; a
  document naming two clients goes into neither's folder.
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
    # A sender written in another script is learned like any other.
    "sb_": ("bank statement", "Сбербанк", "Statements"),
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


def test_a_sender_in_any_script_is_learned(desk):
    p, client, ws, _planner = desk
    _write(ws, "sb_jan.txt")
    card = _plan(p, ws, turn_id="turn-1")
    _confirm(client, card, [{"from": "sb_jan.txt", "to": "Money/Sber/sb_jan.txt"}])
    _write(ws, "sb_feb.txt")
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "sb_feb.txt")["to"] == "Money/Sber/sb_feb.txt", card["rows"]
    assert _row(card, "sb_feb.txt")["reason"] == M.LEARNED_REASON
    # Words in any script, accents kept whole; nothing of it is dropped.
    assert M.place_key("выписка", "Сбербанк") == "выписка|сбербанк"
    assert M.place_key("bank statement", "みずほ銀行") == "bank statement|みずほ銀行"
    assert M.place_key("Bank Statements", "Société Générale Ltd") == "bank statement|société générale"
    assert M.place_key("bank_statement", "x") == "bank statement|x", "an underscore is not part of a word"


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


def test_a_folder_sorted_in_a_local_only_turn_teaches_only_local_only_plans(desk):
    """Review 2: the other half of the folder's Local only flag: a plan made
    outside Local only, carried out in a Local only turn."""
    p, client, ws, _planner = desk
    _write(ws, "nw_jan.txt")
    card = _plan(p, ws, turn_id="turn-1")
    root = Path(card["root"])
    moves = [{"from": str(root / "nw_jan.txt"), "to": str(root / "Money" / "Northwind" / "nw_jan.txt")}]
    with egress.local_only_scope(True):
        r = asyncio.run(p.registry.invoke(
            "files_move", {"plan_id": card["plan_id"], "moves": moves}, _ctx(p, ws, "turn-2"), p.permissions, None,
            session_allow={"files_move"}, allowed_names={"files_move"},
        ))
    assert r.ok, r.error
    _write(ws, "nw_feb.txt")
    assert _row(_plan(p, ws, turn_id="turn-3"), "nw_feb.txt")["to"] == "Statements/nw_feb.txt"
    with egress.local_only_scope(True):
        assert _row(_plan(p, ws, turn_id="turn-4"), "nw_feb.txt")["to"] == "Money/Northwind/nw_feb.txt"


# --------------------------------------------------------------------------- #
# the client wall
# --------------------------------------------------------------------------- #
HARTLEY_ID, HARTLEY = "client_00000000031c", "Hartley"


def _confirmed_client(p, folder: Path, client_id: str = HARTLEY_ID, name: str = HARTLEY) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with session_scope(p.engine) as db:
        db.add(WorkClient(id=client_id, name=name, name_key=names.name_key(name),
                          signature=names.signature(name), status=CLIENT_CONFIRMED))
        db.add(WorkClientFolder(folder_key=keys.folder_key(keys.home_folder(str(folder))),
                                client_id=client_id, folder=str(folder)))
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


def test_sorting_a_clients_own_folder_never_files_into_a_folder_of_another_client_inside_it(desk):
    p, client, ws, _planner = desk
    hartley = ws / "Clients" / "Hartley"
    _confirmed_client(p, hartley)
    _confirmed_client(p, hartley / "Shared" / "Morgan", client_id="client_00000000031d", name="Morgan")
    _write(hartley, "nw_jan.txt", "Prepared for Morgan")
    card = _plan(p, ws, path=hartley, turn_id="turn-1")
    assert _row(card, "nw_jan.txt")["to"] == "Statements/nw_jan.txt", card["rows"]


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
def _scan(path: Path, month: str, extra: str = "") -> Path:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_font("Helvetica", size=11)
    for head, title in (("Northwind Bank", "Bank statement"), ("City Power", "Electricity bill")):
        for k in (1, 2):
            pdf.add_page()
            pdf.cell(0, 8, head, new_x="LMARGIN", new_y="NEXT")
            pdf.cell(0, 8, f"{title} for {month} 2026", new_x="LMARGIN", new_y="NEXT")
            if extra:
                pdf.cell(0, 8, extra, new_x="LMARGIN", new_y="NEXT")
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


def test_a_scan_keeps_its_learned_folder_after_more_pages_are_read(desk, monkeypatch):
    from iron_jarvis.documents import ocr as _ocr
    from iron_jarvis.documents import stack as S

    p, client, ws, _planner = desk
    monkeypatch.setattr(p.router, "complete", ScanPlanner().complete)
    first = _plan(p, ws, path=_scan(ws / "scan_jan.pdf", "January"), turn_id="turn-1")
    edits = [{"pages": d["pages"], "name": d["name"], "folder": "Money/Northwind" if i == 0 else d["folder"]}
             for i, d in enumerate(first["documents"])]
    res = client.post(f"/documents/stack/{first['plan_id']}/apply", json={"documents": edits})
    assert res.status_code == 200, res.text
    second = _plan(p, ws, path=_scan(ws / "scan_feb.pdf", "February"), turn_id="turn-2")
    assert [d["folder"] for d in second["documents"]] == ["Money/Northwind", "Bills"]

    # A page this PC could not read (a scan's usual case), then the press
    # "Read 1 more page with Claude?": the new plan keeps the learned folder.
    plan = S.load_plan(p.config.home, second["plan_id"])
    plan["pages"]["2"] = {"how": S.HOW_UNREAD, "text": ""}
    S.save_plan(p.config.home, plan)
    monkeypatch.setattr(S, "vision_choice", lambda router, config: {"provider": "anthropic", "model": None,
                                                                     "name": "Claude"})
    monkeypatch.setattr(_ocr, "pdf_page_scan_images", lambda path, max_pages=0, pages=None: (
        [b"picture"] * len(pages or ()), 4, [n + 1 for n in pages or ()]))

    async def transcribe(blobs, router, *, route_kwargs, label_pages, page_numbers=None):
        return [f"[page {n}]\nNorthwind Bank\nBank statement for February 2026, page {n}"
                for n in page_numbers], ""

    monkeypatch.setattr(_ocr, "_transcribe", transcribe)
    res = client.post(f"/documents/stack/{second['plan_id']}/read-more", json={"provider": "anthropic"})
    assert res.status_code == 200, res.text
    assert res.json()["read"] == 1 and res.json()["card"]["unread"] == []
    assert [d["folder"] for d in res.json()["card"]["documents"]] == ["Money/Northwind", "Bills"]


def _edits(card: dict, folder: str = "Money/Northwind") -> list:
    """The card's documents with the first (the statement) moved to ``folder``."""
    return [{"pages": d["pages"], "name": d["name"], "folder": folder if i == 0 else d["folder"]}
            for i, d in enumerate(card["documents"])]


def _folders(card: dict) -> list:
    return [d["folder"] for d in card["documents"]]


def test_a_scan_sorted_in_local_only_work_teaches_only_local_only_plans(desk, monkeypatch):
    """Review 2: a scan's documents written for a plan made in Local only
    work (Confirm on its card), or written in a Local only turn, teach only
    Local only plans."""
    p, client, ws, _planner = desk
    monkeypatch.setattr(p.router, "complete", ScanPlanner().complete)
    (ws / "Money" / "Northwind").mkdir(parents=True)  # there before: an Undo leaves it
    # Planned in Local only work, written by Confirm on its card.
    with egress.local_only_scope(True):
        first = _plan(p, ws, path=_scan(ws / "scan_jan.pdf", "January"), turn_id="turn-1")
    res = client.post(f"/documents/stack/{first['plan_id']}/apply", json={"documents": _edits(first)})
    assert res.status_code == 200, res.text
    feb = _scan(ws / "scan_feb.pdf", "February")
    assert _folders(_plan(p, ws, path=feb, turn_id="turn-2")) == ["Statements", "Bills"]
    with egress.local_only_scope(True):
        assert _folders(_plan(p, ws, path=feb, turn_id="turn-3")) == ["Money/Northwind", "Bills"]
    assert client.post(f"/documents/stack/{first['plan_id']}/undo").status_code == 200

    # Planned outside it, written in a Local only turn.
    second = _plan(p, ws, path=feb, turn_id="turn-4")
    assert _folders(second) == ["Statements", "Bills"], "the Undo un-taught it"
    with egress.local_only_scope(True):
        r = asyncio.run(p.registry.invoke(
            "stack_apply", {"plan_id": second["plan_id"], "documents": _edits(second)}, _ctx(p, ws, "turn-5"),
            p.permissions, None, session_allow={"stack_apply"}, allowed_names={"stack_apply"},
        ))
    assert r.ok, r.error
    mar = _scan(ws / "scan_mar.pdf", "March")
    assert _folders(_plan(p, ws, path=mar, turn_id="turn-6")) == ["Statements", "Bills"]
    with egress.local_only_scope(True):
        assert _folders(_plan(p, ws, path=mar, turn_id="turn-7")) == ["Money/Northwind", "Bills"]


def test_a_learned_folder_a_scans_plan_would_spell_another_way_is_never_used(desk, monkeypatch):
    """Review 2: a folder's plan keeps "_", a scan's writes it as a space. A
    folder learned from a folder's sort that a scan's plan would respell is
    never used by the scan (it would write into a NEW look-alike folder)."""
    p, client, ws, _planner = desk
    _write(ws, "nw_jan.txt")
    card = _plan(p, ws, turn_id="turn-1")
    _confirm(client, card, [{"from": "nw_jan.txt", "to": "Money/North_wind/nw_jan.txt"}])
    assert (ws / "Money" / "North_wind" / "nw_jan.txt").is_file()
    _write(ws, "nw_feb.txt")
    assert _row(_plan(p, ws, turn_id="turn-2"), "nw_feb.txt")["to"] == "Money/North_wind/nw_feb.txt"
    monkeypatch.setattr(p.router, "complete", ScanPlanner().complete)
    scan = _plan(p, ws, path=_scan(ws / "scan_jan.pdf", "January"), turn_id="turn-3")
    assert _folders(scan) == ["Statements", "Bills"]


class OneDocumentPlanner:
    """A scan's planning call that places only the statement (pages 1-2):
    pages 3-4 become a "Not sure" document."""

    def __init__(self) -> None:
        self.manager = None

    async def complete(self, *, system="", messages=None, tools=None, **kw):
        return RouteResult(LLMResponse(text=json.dumps({"documents": SCAN_ANSWER["documents"][:1]})),
                           "anthropic", "planner-model")


def test_a_not_sure_document_is_never_filed_from_memory(desk, monkeypatch):
    """Review 2: pages the model could not place stay in the chat's folder
    for the user to look at, even when their words name a client."""
    p, client, ws, _planner = desk
    _confirmed_client(p, ws / "Clients" / "Hartley")
    monkeypatch.setattr(p.router, "complete", OneDocumentPlanner().complete)
    card = _plan(p, ws, path=_scan(ws / "scan_jan.pdf", "January", "Prepared for Hartley"), turn_id="turn-1")
    assert [(d["pages"], d["folder"]) for d in card["documents"]] == [
        ([1, 2], "Clients/Hartley/Statements"), ([3, 4], ""),
    ], card["documents"]


def test_only_a_sort_that_succeeded_was_kept_and_was_not_a_rehearsal_teaches(desk):
    """Review 2: ``learned_places`` reads a row only when its call succeeded,
    neither mark of an Undo is on it (each read alone), and it was not a
    rehearsal."""
    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.core.models import ToolInvocation, UndoJournal

    p, _client, ws, _planner = desk
    folder = str(ws / "Money" / "Northwind")
    cases = {
        "kept": {},
        "failed": {"ok": False},
        "undone": {"undone_at": utcnow()},
        "consumed": {"applied_at": utcnow()},
        "rehearsed": {"rehearsed": True},
    }
    with session_scope(p.engine) as db:
        for name, marks in cases.items():
            inv = ToolInvocation(session_id="chat", agent_run_id="chat", tool="files_move",
                                 **{k: v for k, v in marks.items() if k != "applied_at"})
            db.add(inv)
            db.add(UndoJournal(action_id=inv.id, session_id="chat", tool="files_move", kind="files_rename",
                               applied_at=marks.get("applied_at"),
                               pre_inline=json.dumps({"placed": [{"key": f"bank statement|{name}", "folder": folder,
                                                                  "local_only": False}]})))
        db.commit()
    assert M.learned_places(p.engine, local_only=False) == {"bank statement|kept": [folder]}


def test_a_folder_under_a_clients_folder_is_used_only_when_sorting_inside_it(desk):
    """Review 2: the client wall for a folder nobody confirmed (a name under
    a Clients-type folder, as a waiting name's home is read too): a folder
    learned inside it is used when the folder being sorted is inside that
    same folder, and never from outside it."""
    p, client, ws, _planner = desk
    morgan = ws / "Clients" / "Morgan"
    _write(ws, "nw_jan.txt")
    card = _plan(p, ws, turn_id="turn-1")
    _confirm(client, card, [{"from": "nw_jan.txt", "to": "Clients/Morgan/Bank/nw_jan.txt"}])
    assert (morgan / "Bank" / "nw_jan.txt").is_file()
    _write(ws, "nw_feb.txt")
    assert _row(_plan(p, ws, turn_id="turn-2"), "nw_feb.txt")["to"] == "Statements/nw_feb.txt"
    _write(morgan, "nw_mar.txt")
    inside = _plan(p, ws, path=morgan, turn_id="turn-3")
    assert _row(inside, "nw_mar.txt")["to"] == "Bank/nw_mar.txt", inside["rows"]


def test_a_folder_whose_owner_cannot_be_read_is_never_used(desk, monkeypatch):
    """Review 2: who owns a folder could not be read: it is owned by someone
    unknown, never the same as the folder being sorted, so it is not used."""
    p, client, ws, _planner = desk
    _first_sort(p, client, ws)
    monkeypatch.setattr(M.Clients, "owner", lambda self, folder: M.Clients.UNKNOWN)
    _write(ws, "nw_feb.txt")
    assert _row(_plan(p, ws, turn_id="turn-2"), "nw_feb.txt")["to"] == "Statements/nw_feb.txt"


def test_a_document_naming_two_clients_goes_into_neither_folder(desk):
    """Review 2: a client's folder only for a document that names exactly
    ONE confirmed client."""
    p, client, ws, _planner = desk
    _confirmed_client(p, ws / "Clients" / "Hartley")
    _confirmed_client(p, ws / "Clients" / "Morgan", client_id="client_00000000031d", name="Morgan")
    _write(ws, "nw_jan.txt", "Prepared for Hartley and Morgan")
    _write(ws, "nw_feb.txt", "Prepared for Morgan")
    card = _plan(p, ws, turn_id="turn-1")
    assert _row(card, "nw_jan.txt")["to"] == "Statements/nw_jan.txt", card["rows"]
    assert _row(card, "nw_feb.txt")["to"] == "Clients/Morgan/Statements/nw_feb.txt", card["rows"]


def test_a_learned_folder_deeper_than_a_plan_may_write_is_not_used(desk):
    """Review 2: a plan writes at most ``FOLDER_DEPTH_MAX`` folders down. A
    folder learned deeper than that, seen from the folder being sorted, is
    not used (the plan's cleaner would cut it into another folder); from the
    folder it was learned in, it is."""
    p, client, ws, _planner = desk
    inbox = ws / "Inbox"
    _write(inbox, "nw_jan.txt")
    card = _plan(p, ws, path=inbox, turn_id="turn-1")
    _confirm(client, card, [{"from": "nw_jan.txt", "to": "A/B/C/nw_jan.txt"}])
    assert (inbox / "A" / "B" / "C" / "nw_jan.txt").is_file()
    _write(ws, "nw_feb.txt")
    assert _row(_plan(p, ws, turn_id="turn-2"), "nw_feb.txt")["to"] == "Statements/nw_feb.txt"
    _write(inbox, "nw_mar.txt")
    assert _row(_plan(p, ws, path=inbox, turn_id="turn-3"), "nw_mar.txt")["to"] == "A/B/C/nw_mar.txt"


def test_a_clients_folder_the_plan_would_spell_another_way_is_never_used(desk, monkeypatch):
    from iron_jarvis.documents import stack as S

    p, client, ws, planner = desk
    _confirmed_client(p, ws / "Clients" / "Hartley_Co")
    # A scan's plan writes "_" as a space: the client's folder would become a
    # NEW look-alike folder, so the model's folder stays.
    monkeypatch.setattr(p.router, "complete", ScanPlanner().complete)
    card = _plan(p, ws, path=_scan(ws / "scan_jan.pdf", "January", "Prepared for Hartley"), turn_id="turn-1")
    assert [d["folder"] for d in card["documents"]] == ["Statements", "Bills"]
    # A folder's plan keeps "_": the same client's folder is used as it is.
    monkeypatch.setattr(p.router, "complete", planner.complete)
    _write(ws, "nw_jan.txt", "Prepared for Hartley")
    card = _plan(p, ws, turn_id="turn-2")
    assert _row(card, "nw_jan.txt")["to"] == "Clients/Hartley_Co/Statements/nw_jan.txt", card["rows"]
    # A folder put under a client's never changes the client's part.
    assert M.under("Clients/Hartley_Co", "Statements", clean=S.clean_folder,
                   depth_max=S.FOLDER_DEPTH_MAX) == "Clients/Hartley_Co"


def test_a_read_more_press_keeps_the_local_only_wall(desk, monkeypatch):
    """Review 3: the third door that reads learned folders, the "Read N more
    pages" press, under the plan's OWN Local only verdict: a scan planned
    outside Local only work never takes a folder learned in it (its pages
    went to the model the card named, and Confirm would report the paths to
    the chat's model), and a Local only scan keeps the folder it learned."""
    from iron_jarvis.documents import ocr as _ocr
    from iron_jarvis.documents import stack as S

    p, client, ws, _planner = desk
    monkeypatch.setattr(p.router, "complete", ScanPlanner().complete)
    (ws / "Money" / "Northwind").mkdir(parents=True)
    with egress.local_only_scope(True):
        first = _plan(p, ws, path=_scan(ws / "scan_jan.pdf", "January"), turn_id="turn-1")
    res = client.post(f"/documents/stack/{first['plan_id']}/apply", json={"documents": _edits(first)})
    assert res.status_code == 200, res.text

    monkeypatch.setattr(S, "vision_choice", lambda router, config: {"provider": "anthropic", "model": None,
                                                                     "name": "Claude"})
    monkeypatch.setattr(_ocr, "pdf_page_scan_images", lambda path, max_pages=0, pages=None: (
        [b"picture"] * len(pages or ()), 4, [n + 1 for n in pages or ()]))

    async def transcribe(blobs, router, *, route_kwargs, label_pages, page_numbers=None):
        return [f"[page {n}]\nNorthwind Bank\nBank statement for February 2026, page {n}"
                for n in page_numbers], ""

    monkeypatch.setattr(_ocr, "_transcribe", transcribe)

    def read_more(card: dict) -> list:
        plan = S.load_plan(p.config.home, card["plan_id"])
        plan["pages"]["2"] = {"how": S.HOW_UNREAD, "text": ""}
        S.save_plan(p.config.home, plan)
        res = client.post(f"/documents/stack/{card['plan_id']}/read-more", json={"provider": "anthropic"})
        assert res.status_code == 200, res.text
        assert res.json()["read"] == 1, res.json()
        return _folders(res.json()["card"])

    feb = _scan(ws / "scan_feb.pdf", "February")
    plain = _plan(p, ws, path=feb, turn_id="turn-2")
    assert _folders(plain) == ["Statements", "Bills"]
    assert read_more(plain) == ["Statements", "Bills"], "a folder learned in Local only work, used outside it"
    with egress.local_only_scope(True):
        local = _plan(p, ws, path=feb, turn_id="turn-3")
    assert _folders(local) == ["Money/Northwind", "Bills"]
    assert read_more(local) == ["Money/Northwind", "Bills"], "a Local only scan lost what it learned"


def test_a_client_with_two_folders_inside_the_folder_sorted_gets_neither(desk):
    """Review 3: a document naming one client goes into that client's folder
    only when the client has exactly ONE folder inside the folder sorted;
    with two, the plan cannot tell which, and keeps the model's folder."""
    p, client, ws, _planner = desk
    _confirmed_client(p, ws / "Clients" / "Hartley")
    second = ws / "Archive" / "Hartley"
    second.mkdir(parents=True)
    with session_scope(p.engine) as db:
        db.add(WorkClientFolder(folder_key=keys.folder_key(keys.home_folder(str(second))),
                                client_id=HARTLEY_ID, folder=str(second)))
        db.commit()
    store.bump_version()
    _write(ws, "nw_jan.txt", "Prepared for Hartley")
    card = _plan(p, ws, turn_id="turn-1")
    assert _row(card, "nw_jan.txt")["to"] == "Statements/nw_jan.txt", card["rows"]


def test_a_learned_folder_that_is_a_link_is_never_used(tmp_path):
    """Review 3: a learned folder is used only while it is a PLAIN folder:
    never a link (or, on Windows, a junction) that leads somewhere else."""
    base = tmp_path / "Intake"
    real = tmp_path / "Elsewhere"
    plain = base / "Bills"
    plain.mkdir(parents=True)
    real.mkdir()
    link = base / "Money"
    try:
        os.symlink(real, link, target_is_directory=True)
    except OSError:
        pytest.skip("this system makes no folder links for this user")
    places = {"link": [str(link)], "plain": [str(plain)]}
    opts = {"text": "", "clients": None, "clean": lambda rel: rel, "depth_max": 3}
    assert M.place_for("plain", places, base, **opts) == "Bills"
    assert M.place_for("link", places, base, **opts) is None
    if os.name == "nt":
        import _winapi

        junction = base / "Letters"
        _winapi.CreateJunction(str(real), str(junction))
        assert M.place_for("junction", {"junction": [str(junction)]}, base, **opts) is None
