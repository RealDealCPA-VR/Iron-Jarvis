"""Idea 31-b: a messy folder is sorted the same way — CONFIRM and UNDO.

Real files in a temp folder, the real registry, the real undo journal and the
real ``POST /undo`` path (through the card's own routes):

* a folder of 40 files (a sub-folder, two identical copies, files this PC
  cannot read) is sorted by ONE Confirm: ONE ``files_move`` call, ONE journal
  row of kind ``files_rename``; a copy is set aside in Iron Jarvis's trash
  folder, not gone; ONE Undo puts every file back where it was, byte for
  byte, and removes the folders the sort made;
* a file renamed since, or an old name taken since, is NAMED by the Undo and
  left alone, and the rest are put back all the same;
* every move is checked before any is made (nothing is written over), and a
  move that fails puts back the ones before it (no journal row is left for
  nothing);
* the gate is the registry's: without the press nothing moves; Never run
  stays refused; a plan made in this very turn is refused; a plan is carried
  out once, even when two presses race;
* a hidden file, or Git's or Iron Jarvis's own files, are never moved; a
  move outside the chat's folder is refused.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from iron_jarvis.documents import files_move as FM
from iron_jarvis.documents import folder_sort as F
from iron_jarvis.documents import stack as S
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.tools.base import ToolContext

pytestmark = pytest.mark.timeout(300)

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")


def make_messy(root: Path) -> "dict[str, bytes]":
    """Forty files to sort (and three that are never part of a plan)."""
    files: dict[str, bytes] = {}
    for i in range(1, 13):
        files[f"statement_{i:02d}.txt"] = (
            f"First Harbor Bank\nAccount statement for 2026-{i:02d}\nClosing balance {i},204.50\n").encode()
    for i in range(1, 11):
        files[f"bill_{i:02d}.txt"] = f"City Power and Light\nElectricity bill number {i}\nAmount due {i}9.20\n".encode()
    for i in range(1, 7):
        files[f"photo_{i}.png"] = PNG + bytes([i])
    for i in range(1, 5):
        files[f"setup_{i}.exe"] = b"MZ\x90\x00" + bytes(range(i, i + 40))
    files["statement_01 (1).txt"] = files["statement_01.txt"]  # an identical copy
    files["bill_02 copy.txt"] = files["bill_02.txt"]  # another
    for i in range(1, 5):
        files[f"old/letter_{i}.txt"] = f"Dear neighbour,\nThis is letter {i} about the garden fence.\n".encode()
    files["notes.md"] = b"# my notes\nthings to remember\n"
    files["todo.txt"] = b"buy milk\ncall the plumber\n"
    assert len(files) == 40
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    # Never part of a plan: hidden, a system file, a download in progress.
    (root / ".hidden.txt").write_text("hidden", encoding="utf-8")
    (root / "desktop.ini").write_text("[.ShellClassInfo]", encoding="utf-8")
    (root / "big_movie.mp4.crdownload").write_bytes(b"partial")
    return files


#: Words the card must never show (VOCABULARY.md: a tool's name, "a call").
ENGINE_WORDS = re.compile(r"files_move|\bcalls?\b")

_LINE_RX = re.compile(r"^\[(\d+)\] (.+?) \(", re.M)


def folder_answer(prompt: str) -> dict:
    """What a model might answer, worked out from the files it was shown."""
    out = []
    for n, rel in _LINE_RX.findall(prompt):
        name = rel.split("/")[-1]
        row: dict = {"n": int(n), "reason": "by what it is"}
        if name.startswith("statement_"):
            row.update(folder="Bank statements", name=f"2026-{name[10:12]} Bank statement")
        elif name.startswith("bill_"):
            row.update(folder="Bills", name=f"Electricity bill {name[5:7]}")
        elif name.startswith("photo_"):
            row.update(folder="Photos", name=name.rsplit(".", 1)[0])
        elif name.startswith("setup_"):
            row.update(folder="Installers", name="renamed by the model")  # not read: the name is kept
        elif name.startswith("letter_"):
            row.update(folder="Letters", name=f"Garden letter {name[7]}")
        elif name == "notes.md":
            row.update(stay=True, reason="your own notes")
        else:
            continue  # todo.txt: the model forgets it, so it stays
        out.append(row)
    return {"files": out}


class FolderPlanner:
    """A scripted router for the folder's planning call."""

    def __init__(self, provider: str = "anthropic") -> None:
        self.provider = provider
        self.calls: list[dict] = []
        self.manager = None

    async def complete(self, *, system="", messages=None, tools=None, **kw):
        self.calls.append({"system": system, "messages": messages, "kw": kw})
        prompt = messages[0].content if messages else ""
        return RouteResult(LLMResponse(text=json.dumps(folder_answer(prompt))), self.provider, "planner-model")


@pytest.fixture()
def desk(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    client = TestClient(create_app(str(tmp_path / "home")))
    p = client.app.state.platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    files = make_messy(ws)
    planner = FolderPlanner()
    monkeypatch.setattr(p.router, "complete", planner.complete)
    yield p, client, ws, files, planner
    client.close()


def _ctx(p, ws: Path, turn_id: str) -> ToolContext:
    from iron_jarvis.documents.sources import SourceTurn

    return ToolContext(
        workspace=ws, session_id="chat", agent_run_id="chat", config=p.config,
        event_bus=p.event_bus, engine=p.engine, thread_id="thr_sort",
        source_turn=SourceTurn(thread_id="thr_sort", turn_id=turn_id, engine=p.engine),
    )


def _plan(p, ws: Path, turn_id: str = "turn-plan") -> dict:
    r = asyncio.run(p.registry.invoke(
        "stack_plan", {"path": str(ws)}, _ctx(p, ws, turn_id), p.permissions, None,
        session_allow={"stack_plan"}, allowed_names={"stack_plan"},
    ))
    assert r.ok, r.error
    return r.data["stack_plan"]


def _state(root: Path) -> "dict[str, str]":
    """Every file under ``root`` and the hash of its bytes."""
    return {x.relative_to(root).as_posix(): hashlib.sha256(x.read_bytes()).hexdigest()
            for x in root.rglob("*") if x.is_file()}


def _dirs(root: Path) -> "list[str]":
    return sorted(x.relative_to(root).as_posix() for x in root.rglob("*") if x.is_dir())


def _rows(tool: str, p) -> list:
    with session_scope(p.engine) as db:
        return [r for r in db.exec(select(ToolInvocation)).all() if r.tool == tool]


def test_forty_files_are_sorted_by_one_confirm_and_one_undo_puts_every_file_back(desk):
    p, client, ws, files, planner = desk
    before = _state(ws)
    dirs_before = _dirs(ws)
    card = _plan(p, ws)
    assert card["kind"] == "folder_sort"
    assert (card["total"], card["moves"], card["duplicates"], card["stays"]) == (40, 36, 2, 2)
    assert len(planner.calls) == 1, "ONE planning call"
    assert _state(ws) == before, "the plan moves nothing"

    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={})
    assert res.status_code == 200, res.text
    out = res.json()
    after = _state(ws)
    assert after["Bank statements/2026-03 Bank statement.txt"] == before["statement_03.txt"]
    assert after["Bills/Electricity bill 07.txt"] == before["bill_07.txt"]
    assert after["Letters/Garden letter 2.txt"] == before["old/letter_2.txt"]
    assert after["Installers/setup_3.exe"] == before["setup_3.exe"], "a file not read keeps its name"
    assert after["notes.md"] == before["notes.md"] and after["todo.txt"] == before["todo.txt"]
    assert "statement_01 (1).txt" not in after and "bill_02 copy.txt" not in after
    # A copy is in Iron Jarvis's trash folder, not gone.
    trash = Path(p.config.home) / "trash"
    aside = {x.name: hashlib.sha256(x.read_bytes()).hexdigest() for x in trash.rglob("*") if x.is_file()}
    assert aside == {"statement_01 (1).txt": before["statement_01.txt"], "bill_02 copy.txt": before["bill_02.txt"]}
    # Hidden, system and half-downloaded files were never touched.
    assert {".hidden.txt", "desktop.ini", "big_movie.mp4.crdownload"} <= set(after)
    # Every path is reported absolute.
    assert str(ws / "statement_03.txt") in out["output"] and str(ws / "Bank statements") in out["output"]
    assert out["card"]["applied"] is True and out["card"]["trash_dir"]

    # ONE ledger row, ONE journal row of kind files_rename over every move.
    rows = _rows("files_move", p)
    assert len(rows) == 1 and rows[0].ok and out["action_id"] == rows[0].id
    with session_scope(p.engine) as db:
        journal = db.get(UndoJournal, rows[0].id)
        assert journal is not None and journal.kind == "files_rename"
        meta = json.loads(journal.pre_inline)
    assert len(meta["moves"]) == 38 and sum(1 for m in meta["moves"] if m["trash"]) == 2

    # ONE Undo, through the card: every file back where it was, byte for byte.
    res = client.post(f"/documents/stack/{card['plan_id']}/undo")
    assert res.status_code == 200, res.text
    assert _state(ws) == before
    assert _dirs(ws) == dirs_before, "the folders the sort made are removed again"
    assert not [x for x in trash.rglob("*") if x.is_file()], "the copies came back from the trash"
    said = res.json()["output"]
    assert said.startswith("Put back 38 files where they were in Downloads."), said
    assert "2 copies came back from Iron Jarvis's trash" in said
    assert res.json()["card"]["applied"] is False


def test_a_file_renamed_since_is_named_and_left_and_the_rest_come_back(desk):
    p, client, ws, files, _planner = desk
    before = _state(ws)
    card = _plan(p, ws)
    assert client.post(f"/documents/stack/{card['plan_id']}/move", json={}).status_code == 200
    (ws / "Bills" / "Electricity bill 03.txt").rename(ws / "Bills" / "renamed by me.txt")
    res = client.post(f"/documents/stack/{card['plan_id']}/undo")
    assert res.status_code == 200, res.text
    said = res.json()["output"]
    assert said.startswith("Put back 37 files"), said
    assert "Could not put back 1: bill_03.txt: it is no longer at" in said
    now = _state(ws)
    assert now["Bills/renamed by me.txt"] == before["bill_03.txt"], "the renamed file is left where the user put it"
    assert {k: v for k, v in now.items() if not k.startswith("Bills/")} == {
        k: v for k, v in before.items() if k != "bill_03.txt"}


def test_an_old_name_taken_since_is_never_written_over(desk):
    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    assert client.post(f"/documents/stack/{card['plan_id']}/move", json={}).status_code == 200
    (ws / "statement_05.txt").write_text("a new file with the old name", encoding="utf-8")
    res = client.post(f"/documents/stack/{card['plan_id']}/undo")
    assert res.status_code == 200, res.text
    said = res.json()["output"]
    assert "statement_05.txt: something else has that name now" in said, said
    assert (ws / "statement_05.txt").read_text(encoding="utf-8") == "a new file with the old name"
    assert (ws / "Bank statements" / "2026-05 Bank statement.txt").read_bytes() == files["statement_05.txt"]


def test_a_move_that_fails_puts_back_the_ones_before_it_and_leaves_no_undo(desk, monkeypatch):
    p, client, ws, files, _planner = desk
    before = _state(ws)
    card = _plan(p, ws)
    real = FM._move_one
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 5:
            raise PermissionError(13, "in use by another program", str(src))
        return real(src, dst)

    monkeypatch.setattr(FM, "_move_one", flaky)
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={})
    assert res.status_code == 409 and "Nothing was moved" in res.json()["detail"]
    assert _state(ws) == before
    assert not (ws / "Bank statements").exists(), "no folder is left behind"
    (row,) = _rows("files_move", p)
    assert not row.ok
    with session_scope(p.engine) as db:
        assert db.get(UndoJournal, row.id) is None, "no Undo is offered for a change that left nothing"
    # The plan is not marked done: a second Confirm works.
    monkeypatch.setattr(FM, "_move_one", real)
    assert client.post(f"/documents/stack/{card['plan_id']}/move", json={}).status_code == 200


def test_every_move_is_checked_before_any_is_made_and_nothing_is_written_over(desk):
    p, _client, ws, files, _planner = desk
    before = _state(ws)
    moves = [{"from": "statement_01.txt", "to": "Sorted/a.txt"}, {"from": "bill_01.txt", "to": "notes.md"}]
    r = asyncio.run(p.registry.invoke(
        "files_move", {"moves": moves}, _ctx(p, ws, "turn-x"), p.permissions, None,
        session_allow={"files_move"}, allowed_names={"files_move"},
    ))
    assert not r.ok and "notes.md already exists" in (r.error or "") and "never written over" in r.error
    assert _state(ws) == before and not (ws / "Sorted").exists()


@pytest.mark.parametrize("moves, words", [
    ([{"from": ".hidden.txt", "to": "x.txt"}], "hidden"),
    ([{"from": "notes.md", "to": ".git/hooks/pre-commit"}], "hidden"),
    ([{"from": "todo.txt", "to": "../outside.txt"}], "outside this chat's folder"),
    ([{"from": "todo.txt", "to": "a.txt"}, {"from": "notes.md", "to": "a.txt"}], "Two files would end up as a.txt"),
    ([{"from": "todo.txt", "to": "a.txt"}, {"from": "todo.txt", "to": "b.txt"}], "moved twice"),
    ([{"from": "old", "to": "older"}], "no file at"),
    ([{"from": "todo.txt", "to": "notes.md"}, {"from": "notes.md", "to": "z.md"}], "moved away in the same list"),
    ([{"from": "missing.txt", "to": "a.txt"}], "no file at"),
    ([{"from": "todo.txt"}], "Say where todo.txt goes"),
    ([{"from": "todo.txt", "to": "notes.md/inside.txt"}], "is a file"),
    ([{"from": "todo.txt", "to": "notes.md"}], "already exists, and a file is never written over"),
    ([{"from": "bill_02 copy.txt", "trash": True}], "Say which file bill_02 copy.txt is the same as"),
    ([{"from": "bill_02 copy.txt", "trash": True, "same_as": "bill_02 copy.txt"}], "a copy of itself"),
    ([{"from": "bill_02 copy.txt", "trash": True, "same_as": "bill_02.txt"},
      {"from": "bill_02.txt", "trash": True, "same_as": "bill_02 copy.txt"}], "is set aside too"),
    ([{"from": "todo.txt", "trash": True, "same_as": "notes.md"}], "is no longer the same as notes.md"),
    ([{"from": "bill_02 copy.txt", "trash": True, "same_as": "gone.txt"}], "gone.txt is gone"),
    ([{"from": f"f{i}.txt", "to": f"g{i}.txt"} for i in range(FM.MAX_MOVES + 1)], "Split the list"),
])
def test_a_list_of_moves_that_cannot_be_made_moves_nothing(desk, moves, words):
    p, _client, ws, files, _planner = desk
    before = _state(ws)
    r = asyncio.run(p.registry.invoke(
        "files_move", {"moves": moves}, _ctx(p, ws, "turn-x"), p.permissions, None,
        session_allow={"files_move"}, allowed_names={"files_move"},
    ))
    assert not r.ok and words in (r.error or ""), r.error
    # The card shows these words as they are: no engine word reaches it.
    assert not ENGINE_WORDS.search(r.error), r.error
    assert _state(ws) == before
    assert not (Path(p.config.home) / "trash").exists() or not any((Path(p.config.home) / "trash").rglob("*.txt"))


def test_without_the_press_the_registry_refuses_and_moves_nothing(desk):
    p, _client, ws, files, _planner = desk
    before = _state(ws)
    card = _plan(p, ws)
    plan = S.load_plan(p.config.home, card["plan_id"])
    moves = F.moves_of(plan, F.edited_rows(plan, None))
    r = asyncio.run(p.registry.invoke(
        "files_move", {"plan_id": card["plan_id"], "moves": moves}, _ctx(p, ws, "turn-later"), p.permissions,
        None, allowed_names={"files_move"},
    ))
    assert not r.ok
    assert _state(ws) == before


def test_never_run_stays_refused_even_with_the_press(desk, monkeypatch):
    p, client, ws, files, _planner = desk
    before = _state(ws)
    card = _plan(p, ws)
    monkeypatch.setitem(p.permissions._base, "files_move", "deny")  # the user's "Never run"
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={})
    assert res.status_code == 409
    assert _state(ws) == before


def test_a_plan_made_in_this_turn_is_not_carried_out_in_it(desk):
    p, _client, ws, files, _planner = desk
    before = _state(ws)
    card = _plan(p, ws, turn_id="turn-same")
    plan = S.load_plan(p.config.home, card["plan_id"])
    r = asyncio.run(p.registry.invoke(
        "files_move", {"plan_id": card["plan_id"], "moves": F.moves_of(plan, F.edited_rows(plan, None))},
        _ctx(p, ws, "turn-same"), p.permissions, None,
        session_allow={"files_move"}, allowed_names={"files_move"},
    ))
    assert not r.ok and "has not seen it yet" in (r.error or "")
    assert _state(ws) == before


def test_a_plan_is_carried_out_once_even_when_two_presses_race(desk):
    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    codes: list[int] = []
    gate = threading.Barrier(2)

    def press():
        gate.wait()
        codes.append(client.post(f"/documents/stack/{card['plan_id']}/move", json={}).status_code)

    threads = [threading.Thread(target=press) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert sorted(codes) == [200, 409]
    assert len([r for r in _rows("files_move", p) if r.ok]) == 1
    twice = client.post(f"/documents/stack/{card['plan_id']}/move", json={})
    assert twice.status_code == 409 and "already carried out" in twice.json()["detail"]


def test_the_users_changes_on_the_card_are_what_is_moved(desk):
    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    edits = [
        {"from": "statement_02.txt", "to": "Money/February.txt"},  # another folder and name
        {"from": "bill_01.txt", "to": "bill_01.txt"},  # left where it is
        {"from": "statement_01 (1).txt", "trash": False},  # "Keep": the copy stays
        {"from": "photo_1.png", "to": "Photos/holiday.jpg"},  # the type is kept
    ]
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={"rows": edits})
    assert res.status_code == 200, res.text
    now = _state(ws)
    assert now["Money/February.txt"] == hashlib.sha256(files["statement_02.txt"]).hexdigest()
    assert "bill_01.txt" in now and "statement_01 (1).txt" in now
    assert "Photos/holiday.jpg.png" in now, "a new name never changes the file's type"
    shown = {r["from"]: r for r in res.json()["card"]["rows"]}
    assert shown["statement_02.txt"]["to"] == "Money/February.txt"
    assert shown["bill_01.txt"]["to"] == "bill_01.txt" and shown["statement_01 (1).txt"]["trash"] is False


@pytest.mark.parametrize("edits, words", [
    ([{"from": "todo.txt", "to": "../../Windows/todo.txt"}], "outside this chat's folder"),
    ([{"from": "nothere.txt", "to": "x.txt"}], "not in this plan"),
    ([{"from": "todo.txt", "trash": True}], "not a copy"),
    ([{"from": "todo.txt", "to": "Same.txt"}, {"from": "bill_01.txt", "to": "same.txt"}], "Two files would be called"),
    # A name a staying file has now, and the name a moving file has now.
    ([{"from": "bill_01.txt", "to": "todo.txt"}], "todo.txt is already called that in this folder"),
    ([{"from": "bill_01.txt", "to": "statement_04.txt"}], "statement_04.txt is already called that in this folder"),
])
def test_a_change_on_the_card_that_cannot_be_made_moves_nothing(desk, edits, words):
    p, client, ws, files, _planner = desk
    before = _state(ws)
    card = _plan(p, ws)
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={"rows": edits})
    assert res.status_code == 409 and words in res.json()["detail"], res.text
    assert not ENGINE_WORDS.search(res.json()["detail"]), res.json()["detail"]
    assert _state(ws) == before


def test_a_folder_plan_is_never_written_as_a_scan_and_a_scan_plan_never_moves_files(desk):
    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    assert client.post(f"/documents/stack/{card['plan_id']}/apply", json={}).status_code == 409
    assert client.post(f"/documents/stack/{card['plan_id']}/read-more", json={"provider": "x"}).status_code == 409
    r = asyncio.run(p.registry.invoke(
        "stack_apply", {"plan_id": card["plan_id"]}, _ctx(p, ws, "turn-later"), p.permissions, None,
        session_allow={"stack_apply"}, allowed_names={"stack_apply"},
    ))
    assert not r.ok and "sorts a folder" in (r.error or "")
    assert client.get(f"/documents/stack/{card['plan_id']}").json()["card"]["kind"] == "folder_sort"


def test_a_cut_off_or_failed_move_keeps_its_undo_unless_nothing_moved(tmp_path):
    from iron_jarvis.tools.undo import INTERRUPTED_KEY, read_envelope, settle_unfinished

    a, b = tmp_path / "a.txt", tmp_path / "sub" / "b.txt"
    a.write_text("x", encoding="utf-8")
    desc = FM.envelope(FM.MovePlan(moves=[FM.Move(src=a, dst=b)]), tmp_path)
    # Nothing moved: no Undo is kept.
    assert settle_unfinished(desc, workspace=tmp_path, home=tmp_path, finished=True) is None
    # Cut off while it may still be moving: kept, marked.
    kept = settle_unfinished(desc, workspace=tmp_path, home=tmp_path, finished=False)
    assert kept is not None and read_envelope(kept).get(INTERRUPTED_KEY) is True
    # It moved the file and then failed: kept, so Undo can put it back.
    b.parent.mkdir()
    a.rename(b)
    assert settle_unfinished(desc, workspace=tmp_path, home=tmp_path, finished=True) is desc


def test_a_rehearsal_says_what_the_move_would_refuse(desk):
    p, _client, ws, files, _planner = desk
    tool = p.registry.get("files_move")
    ctx = _ctx(p, ws, "turn-r")
    assert "already exists" in tool.rehearsal_preflight({"moves": [{"from": "todo.txt", "to": "notes.md"}]}, ctx)
    assert tool.rehearsal_preflight({"moves": [{"from": "todo.txt", "to": "Done/todo.txt"}]}, ctx) == ""
    # After a held change only WHERE the paths point is tested.
    assert tool.rehearsal_preflight({"moves": [{"from": "todo.txt", "to": "notes.md"}]}, ctx, after_held=True) == ""
    assert "outside" in tool.rehearsal_preflight({"moves": [{"from": "todo.txt", "to": "../x.txt"}]}, ctx,
                                                 after_held=True)


def test_the_undo_words_for_each_case():
    words = FM.undo_words(FM.PutBack(back=1), "Downloads")
    assert words == "Put back 1 file where it was in Downloads."
    words = FM.undo_words(FM.PutBack(back=3, trash_back=2, already=1, folders=2,
                                     left=["a.txt: it is no longer at X"]), "Downloads")
    assert words == ("Put back 5 files where they were in Downloads. 2 copies came back from Iron Jarvis's trash. "
                     "1 was already in its old place. Removed 2 empty folders the sort had made. "
                     "Could not put back 1: a.txt: it is no longer at X.")


def test_a_scans_plan_never_moves_files(desk):
    """files_move carries out a FOLDER's plan only: a scan's plan id moves
    nothing, whatever moves come with it."""
    p, _client, ws, files, _planner = desk
    before = _state(ws)
    plan = {"id": S.new_plan_id(), "kind": "stack", "workspace": str(ws), "turn_id": "turn-old", "documents": []}
    S.save_plan(p.config.home, plan)
    r = asyncio.run(p.registry.invoke(
        "files_move", {"plan_id": plan["id"], "moves": [{"from": "todo.txt", "to": "Notes/todo.txt"}]},
        _ctx(p, ws, "turn-later"), p.permissions, None,
        session_allow={"files_move"}, allowed_names={"files_move"},
    ))
    assert not r.ok and "sorts a scan, not a folder" in (r.error or ""), r.error
    assert _state(ws) == before


def test_one_move_never_writes_over_a_file_even_where_a_rename_would(tmp_path, monkeypatch):
    """On some file systems a rename replaces a file that has the new name;
    the move checks the name itself, so a file is never written over."""
    from iron_jarvis.documents import files_move as FM

    a, b = tmp_path / "a.txt", tmp_path / "b.txt"
    a.write_text("moved", encoding="utf-8")
    b.write_text("already here", encoding="utf-8")
    monkeypatch.setattr(FM.os, "rename", os.replace)
    monkeypatch.setattr(FM.os, "link", lambda s, d: os.replace(s, d))
    with pytest.raises(FileExistsError):
        FM._move_one(a, b)
    assert b.read_text(encoding="utf-8") == "already here" and a.read_text(encoding="utf-8") == "moved"


def test_a_second_press_waits_for_the_first_and_then_finds_it_done(desk, monkeypatch):
    """The plan check and the moves run under ONE lock: while the first
    press moves files, the second never starts moving; when it gets its
    turn the plan is already carried out. (Bounded wait: with the lock the
    second press can never enter, whatever the timing.)"""
    from iron_jarvis.documents import files_move as FM

    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    real = FM.run_moves
    inside: list[str] = []
    second_in = threading.Event()
    first_in = threading.Event()

    def run_moves(plan, root):
        inside.append("in")
        if len(inside) == 1:
            first_in.set()
            second_in.wait(5)  # the second press must NOT get here meanwhile
        else:
            second_in.set()
        try:
            return real(plan, root)
        finally:
            inside.append("out")

    monkeypatch.setattr(FM, "run_moves", run_moves)
    codes: dict[str, int] = {}

    def press(name: str):
        codes[name] = client.post(f"/documents/stack/{card['plan_id']}/move", json={}).status_code

    a = threading.Thread(target=press, args=("first",))
    a.start()
    assert first_in.wait(60)
    b = threading.Thread(target=press, args=("second",))
    b.start()
    a.join(120)
    b.join(120)
    assert inside[:2] == ["in", "out"], f"the two presses moved files at the same time: {inside}"
    assert codes == {"first": 200, "second": 409}
    assert len([r for r in _rows("files_move", p) if r.ok]) == 1


def test_a_name_taken_on_disk_since_the_plan_is_refused_in_the_cards_words(desk):
    """The plan was made; then a file appears where a row is going. Confirm
    says so in the card's words (``folder_sort.check_targets``) and moves
    nothing."""
    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    (ws / "Bank statements").mkdir()
    (ws / "Bank statements" / "2026-03 Bank statement.txt").write_text("made since", encoding="utf-8")
    before = _state(ws)
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={})
    detail = res.json()["detail"]
    assert res.status_code == 409, res.text
    assert detail.startswith("statement_03.txt cannot go to Bank statements/2026-03 Bank statement.txt: "
                             "something is already called"), detail
    assert not ENGINE_WORDS.search(detail), detail
    assert _state(ws) == before
    assert not _rows("files_move", p), "the press stops before the move is asked for"


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_a_copy_changed_or_left_alone_since_the_plan_is_never_set_aside(desk, change):
    """A plan can sit on its card for hours. At Confirm the copy and the file
    it is the same as are compared again, under the lock: an edited copy, or
    a kept file that is gone, means the copy is NOT set aside, and nothing
    moves."""
    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    edits: list = []
    if change == "edit":
        (ws / "statement_01 (1).txt").write_bytes(files["statement_01.txt"] + b"my own note\n")
        words = "statement_01 (1).txt is no longer the same as statement_01.txt"
    else:
        # The kept file was to stay where it is, and the user removed it since.
        edits = [{"from": "statement_01.txt", "to": "statement_01.txt"}]
        (ws / "statement_01.txt").unlink()
        words = "statement_01.txt is gone, so statement_01 (1).txt may be the only one left"
    before = _state(ws)
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={"rows": edits})
    assert res.status_code == 409 and words in res.json()["detail"], res.text
    assert "Press Keep on its row" in res.json()["detail"]
    assert _state(ws) == before
    trash = Path(p.config.home) / "trash"
    assert not trash.exists() or not [x for x in trash.rglob("*") if x.is_file()]
    # Keep on that row, and the rest is carried out.
    res = client.post(f"/documents/stack/{card['plan_id']}/move",
                      json={"rows": edits + [{"from": "statement_01 (1).txt", "trash": False}]})
    assert res.status_code == 200, res.text
    assert (ws / "statement_01 (1).txt").exists()


def test_a_refused_second_press_leaves_no_undo(desk, monkeypatch):
    """A second call takes its Undo record BEFORE the moves' lock, while the
    files are still where they started; the first press then moves them and
    the second is refused under the lock. The refused call must leave no
    Undo: its Undo would move the first press's files back. (The card's
    route checks under the lock first, so here the second call comes through
    the registry, as any caller's would.)"""
    from iron_jarvis.documents import files_move as FM

    p, client, ws, files, _planner = desk
    card = _plan(p, ws)
    plan = S.load_plan(p.config.home, card["plan_id"])
    moves = F.moves_of(plan, F.edited_rows(plan, None))
    tool = p.registry.get("files_move")
    real_capture = tool.capture_undo
    captured: list[bool] = []
    second_captured = threading.Event()

    async def capture_undo(args, ctx):
        desc = await real_capture(args, ctx)
        captured.append(desc is not None and bool(json.loads(desc["pre_inline"])["moves"]))
        if len(captured) == 2:
            second_captured.set()
        return desc

    monkeypatch.setattr(tool, "capture_undo", capture_undo)
    real_run = FM.run_moves
    first_in = threading.Event()

    def run_moves(plan, root):
        if not first_in.is_set():
            first_in.set()
            second_captured.wait(60)
        return real_run(plan, root)

    monkeypatch.setattr(FM, "run_moves", run_moves)
    out: dict = {}

    def first():
        out["first"] = client.post(f"/documents/stack/{card['plan_id']}/move", json={}).status_code

    def second():
        out["second"] = asyncio.run(p.registry.invoke(
            "files_move", {"plan_id": card["plan_id"], "moves": moves}, _ctx(p, ws, "turn-later"), p.permissions,
            None, session_allow={"files_move"}, allowed_names={"files_move"},
        ))

    a = threading.Thread(target=first)
    a.start()
    assert first_in.wait(60)
    b = threading.Thread(target=second)
    b.start()
    a.join(120)
    b.join(120)
    assert out["first"] == 200
    assert not out["second"].ok and "already carried out" in (out["second"].error or "")
    assert captured == [True, True], "both took a full Undo record before the lock"
    rows = _rows("files_move", p)
    (failed,) = [r for r in rows if not r.ok]
    (done,) = [r for r in rows if r.ok]
    with session_scope(p.engine) as db:
        assert db.get(UndoJournal, failed.id) is None, "the refused call offers no Undo"
        assert db.get(UndoJournal, done.id) is not None
