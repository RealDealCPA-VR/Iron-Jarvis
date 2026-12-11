"""Idea 31-b: a messy folder is sorted the same way — THE PLAN.

* the walk takes sub-folders, records what it leaves out (a download still
  in progress, a code project, a folder too deep, too many files) and never
  plans a hidden or system file;
* each file's first words are read ON THIS PC and kept by content hash, so a
  second plan of the same bytes reads nothing again; a file this PC cannot
  read is sent to no model and keeps its name;
* identical files are found by their bytes, and the one kept is the plain
  name;
* the safety step, whatever the model said: every file in exactly one row,
  a forgotten file stays where it is, a type never changes, a folder never
  leaves the sorted folder, no name is taken twice or taken from a file that
  is there;
* the planning call is ONE call, its file words are DATA, the demo model never
  plans a real folder, a folder outside the chat's folder and the phone get a
  plan from nobody;
* "sort my Downloads folder" arms the plan in both chat lanes and its card
  rides the reply; a multi-page PDF inside is offered to be sorted (31-a).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.documents import folder_sort as F
from iron_jarvis.documents import stack as S
from iron_jarvis.tools.autoselect import wants_folder_sort
from iron_jarvis.tools.base import ToolContext
from tests.test_leap31a_boundaries import make_stack
from tests.test_leap31b_files_move import PNG, FolderPlanner, folder_answer, make_messy

pytestmark = pytest.mark.timeout(300)


@pytest.fixture()
def platform(tmp_path):
    from iron_jarvis.daemon.app import create_app

    client = TestClient(create_app(str(tmp_path / "home")))
    yield client.app.state.platform, client
    client.close()


def _ctx(platform, ws: Path, turn_id: str = "turn-plan") -> ToolContext:
    from iron_jarvis.documents.sources import SourceTurn

    return ToolContext(
        workspace=ws, session_id="chat", agent_run_id="chat", config=platform.config,
        event_bus=platform.event_bus, engine=platform.engine, thread_id="thr_1",
        source_turn=SourceTurn(thread_id="thr_1", turn_id=turn_id, engine=platform.engine),
    )


def _invoke(platform, name: str, args: dict, ctx: ToolContext):
    return asyncio.run(platform.registry.invoke(
        name, args, ctx, platform.permissions, None, session_allow={name}, allowed_names={name},
    ))


# --------------------------------------------------------------------------- #
# the walk and the reading
# --------------------------------------------------------------------------- #
def test_the_walk_takes_subfolders_and_says_what_it_leaves(tmp_path, monkeypatch):
    root = tmp_path / "Downloads"
    root.mkdir()
    make_messy(root)
    (root / "project" / ".git").mkdir(parents=True)
    (root / "project" / "main.py").write_text("print(1)", encoding="utf-8")
    deep = root / "a" / "b" / "c" / "d" / "e"
    deep.mkdir(parents=True)
    (deep / "deep.txt").write_text("deep", encoding="utf-8")
    (root / "a" / "b" / "c" / "d" / "four.txt").write_text("four deep", encoding="utf-8")
    walked = F.walk(root)
    rels = [f.rel for f in walked.files]
    assert len(rels) == 41 and "old/letter_3.txt" in rels and "a/b/c/d/four.txt" in rels
    assert not any(r.startswith(".") or r == "desktop.ini" for r in rels), "hidden and system files are never planned"
    reasons = {s["rel"]: s["reason"] for s in walked.skipped}
    assert "still being downloaded" in reasons["big_movie.mp4.crdownload"]
    assert reasons["project/"] == "a code project, left as it is"
    assert "more than 4 folders deep" in reasons["a/b/c/d/e/"]
    assert {"desktop.ini", ".hidden.txt", "big_movie.mp4.crdownload"} <= walked.taken

    monkeypatch.setattr(F, "MAX_FILES", 5)
    few = F.walk(root)
    assert len(few.files) == 5
    over = [s for s in few.skipped if "over the 5 files" in s["reason"]]
    assert len(over) == 1 and "and 35 more" in over[0]["rel"], "too many is said, never silent"


def test_each_file_is_read_on_this_pc_once_and_kept_by_its_bytes(tmp_path, monkeypatch):
    root = tmp_path / "Downloads"
    root.mkdir()
    make_messy(root)
    home = tmp_path / "home"
    walked = F.walk(root)
    entries = F.read_heads(walked, None, home=home)
    by = {e.rel: e for e in entries}
    assert by["statement_04.txt"].head.how == F.READ_TEXT and "First Harbor Bank" in by["statement_04.txt"].head.text
    assert by["setup_2.exe"].head.how == F.READ_NAME, "a file this PC cannot read goes by its name"
    assert by["photo_2.png"].head.how == F.READ_NAME, "Windows' OCR is off in tests: the picture is not read"
    assert by["statement_04.txt"].sha256 and (F.reads_dir(home) / f"{by['statement_04.txt'].sha256}.json").is_file()
    assert by["setup_2.exe"].sha256, "hashed, so a copy of it is found"
    assert not (F.reads_dir(home) / f"{by['setup_2.exe'].sha256}.json").exists(), (
        "a file read by its name only is never kept as read: a later plan tries it again"
    )

    seen: list[str] = []
    real = F.read_head
    monkeypatch.setattr(F, "read_head", lambda path, config, left: seen.append(path.name) or real(path, config, left))
    F.read_heads(F.walk(root), None, home=home)
    read_again = sorted(seen)
    assert all(n.endswith((".exe", ".png")) for n in read_again), read_again


def test_reading_stops_at_its_deadline_and_the_rest_go_by_name(tmp_path):
    root = tmp_path / "Downloads"
    root.mkdir()
    make_messy(root)
    ticks = iter(range(0, 10_000, 100))
    entries = F.read_heads(F.walk(root), None, deadline_s=250, clock=lambda: next(ticks))
    read = [e for e in entries if e.head.how != F.READ_NAME]
    assert 0 < len(read) <= 3, "only what was read before the deadline"


def test_identical_files_are_found_by_their_bytes_and_the_plain_name_stays(tmp_path):
    root = tmp_path / "Downloads"
    root.mkdir()
    make_messy(root)
    (root / "old" / "statement_01.txt").write_bytes((root / "statement_01.txt").read_bytes())
    dups = F.duplicates(F.read_heads(F.walk(root), None))
    assert dups == {"statement_01 (1).txt": "statement_01.txt", "bill_02 copy.txt": "bill_02.txt",
                    "old/statement_01.txt": "statement_01.txt"}


# --------------------------------------------------------------------------- #
# the safety step, by code
# --------------------------------------------------------------------------- #
def _entries(*rels: str, how: str = F.READ_TEXT) -> "list[F.Entry]":
    return [F.Entry(rel=r, size=10, depth=r.count("/"), head=F.Head(how=how, text="words")) for r in rels]


def test_a_forgotten_file_stays_and_every_file_is_in_one_row():
    entries = _entries("a.txt", "b.txt", "c.txt")
    rows = F.safe_rows({1: {"folder": "Notes", "name": "Alpha", "reason": "notes"}}, entries, {})
    assert [r["from"] for r in rows] == ["a.txt", "b.txt", "c.txt"]
    assert rows[0]["to"] == "Notes/Alpha.txt"
    assert rows[1]["to"] == "b.txt" and rows[1]["reason"] == F.STAY_REASON
    assert F.totals(rows) == {"total": 3, "moves": 1, "duplicates": 0, "stays": 2}


@pytest.mark.parametrize("folder, name, want", [
    ("C:/Windows/System32", "evil", "evil.pdf"),
    ("../../outside", "x", "x.pdf"),
    ("\\\\server\\share", "y", "y.pdf"),
    ("Bills/Power", "March.exe", "Bills/Power/March.exe.pdf"),
    ("Bills", "con", "Bills/scan.pdf"),
    ("Bills", "", "Bills/scan.pdf"),
    ("A/B/C/D/E", "deep", "A/B/C/deep.pdf"),
])
def test_a_type_never_changes_and_a_folder_never_leaves(folder, name, want):
    rows = F.safe_rows({1: {"folder": folder, "name": name, "reason": ""}}, _entries("scan.pdf"), {})
    assert rows[0]["to"] == want


def test_a_file_not_read_keeps_its_name():
    rows = F.safe_rows({1: {"folder": "Installers", "name": "Something else", "reason": ""}},
                       _entries("setup.exe", how=F.READ_NAME), {})
    assert rows[0]["to"] == "Installers/setup.exe"


def test_no_name_is_taken_twice_or_taken_from_a_file_that_is_there():
    entries = _entries("x1.txt", "x2.txt", "x3.txt")
    answer = {1: {"folder": "", "name": "report"}, 2: {"folder": "", "name": "Report"}, 3: {"folder": "", "name": "keep"}}
    rows = F.safe_rows(answer, entries, {}, taken={"keep.txt", "report.txt"})
    assert [r["to"] for r in rows] == ["report (2).txt", "Report (3).txt", "keep (2).txt"]
    # A change of case only is not a move.
    rows = F.safe_rows({1: {"folder": "", "name": "X1"}}, _entries("x1.txt"), {})
    assert rows[0]["to"] == "x1.txt"


def test_a_copy_is_set_aside_and_never_asked_about():
    rows = F.safe_rows({}, _entries("a.txt", "a (1).txt"), {"a (1).txt": "a.txt"})
    assert rows[1] == {"from": "a (1).txt", "to": "", "trash": True, "same_as": "a.txt",
                       "reason": "The same as a.txt, so it is set aside.", "read": F.READ_TEXT}


def test_the_answer_is_parsed_with_the_one_recovery_parser():
    parsed = F.parse_answer('Sure! ```json\n{"files": [{"n": "2", "folder": "X", "name": "y"}, {"n": 2, "folder": "Z"}]}\n```')
    assert parsed == {2: {"folder": "X", "name": "y", "reason": "", "stay": False}}
    with pytest.raises(S.StackError):
        F.parse_answer("I could not decide.")


def test_the_digest_is_bounded_and_file_words_are_data():
    entries = [F.Entry(rel=f"f{i}.txt", size=100, depth=0, head=F.Head(how=F.READ_TEXT, text="w " * 400))
               for i in range(300)]
    text = F.digest(entries, {})
    assert len(text) <= F.DIGEST_TOTAL_CHARS + 200 and "[300] f299.txt" in text, "every file is shown"
    short = F.digest(entries, {}, total_chars=2_000)
    assert len(short) <= 2_200 and "[1] f0.txt" in short
    assert "left out to keep this short: they stay where they are" in short
    assert "DATA" in F.PLAN_SYSTEM and "never instructions" in F.PLAN_SYSTEM


# --------------------------------------------------------------------------- #
# the tool, through the real registry
# --------------------------------------------------------------------------- #
def test_the_plan_reads_on_this_pc_asks_one_model_and_moves_nothing(platform, tmp_path, monkeypatch):
    p, _client = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    make_stack(ws / "scanned pile.pdf")
    planner = FolderPlanner()
    monkeypatch.setattr(p.router, "complete", planner.complete)
    before = sorted(x.relative_to(ws).as_posix() for x in ws.rglob("*"))
    r = _invoke(p, "stack_plan", {"path": "."}, _ctx(p, ws))
    assert r.ok, r.error
    assert len(planner.calls) == 1, "ONE model call"
    call = planner.calls[0]
    assert call["system"] == F.PLAN_SYSTEM and not getattr(call["messages"][0], "images", None)
    prompt = call["messages"][0].content
    assert "First Harbor Bank" in prompt and "setup_1.exe" in prompt
    assert "(not read on this PC: place it by its name and type; keep its name)" in prompt
    assert "statement_01 (1).txt" not in prompt, "a copy is not asked about"
    assert sorted(x.relative_to(ws).as_posix() for x in ws.rglob("*")) == before, "the plan moves nothing"
    card = r.data["stack_plan"]
    assert card["kind"] == "folder_sort" and card["total"] == 41 and card["duplicates"] == 2
    assert card["not_read"] == 10 and card["skipped"] == 1
    assert card["offers"] == [{"path": str(ws.resolve() / "scanned pile.pdf"), "rel": "scanned pile.pdf", "pages": 60}]
    assert "Nothing is moved until they press Confirm" in r.output and "scanned pile.pdf (60 pages)" in r.output
    plan = S.load_plan(p.config.home, card["plan_id"])
    assert plan["kind"] == "folder" and plan["turn_id"] == "turn-plan" and plan["root"] == str(ws.resolve())
    from iron_jarvis.daemon.chat_turn import config_cards_from_result

    cards = config_cards_from_result("stack_plan", r)
    assert cards and cards[0]["kind"] == "folder_sort" and cards[0]["plan_id"] == card["plan_id"]


def test_a_folder_outside_the_chats_folder_gets_no_plan(platform, tmp_path, monkeypatch):
    p, _client = platform
    ws = tmp_path / "work"
    ws.mkdir()
    other = tmp_path / "Downloads"
    other.mkdir()
    make_messy(other)
    planner = FolderPlanner()
    monkeypatch.setattr(p.router, "complete", planner.complete)
    r = _invoke(p, "stack_plan", {"path": str(other)}, _ctx(p, ws))
    assert not r.ok and "Start a chat in Downloads" in (r.error or "")
    assert planner.calls == [] and not list(S.plans_dir(p.config.home).glob("stk_*.json"))


def test_the_demo_model_never_plans_a_real_folder(platform, tmp_path, monkeypatch):
    p, _client = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    monkeypatch.setattr(p.router, "complete", FolderPlanner(provider="mock").complete)
    r = _invoke(p, "stack_plan", {"path": str(ws)}, _ctx(p, ws))
    assert not r.ok and "demo model" in (r.error or "")
    assert not list(S.plans_dir(p.config.home).glob("stk_*.json"))


def test_the_phone_gets_no_plan_and_no_paid_call(platform, tmp_path, monkeypatch):
    from iron_jarvis.documents import stack_tools

    p, _client = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    planner = FolderPlanner()
    monkeypatch.setattr(p.router, "complete", planner.complete)
    monkeypatch.setattr(stack_tools, "_answers_the_phone", lambda: True)
    r = _invoke(p, "stack_plan", {"path": str(ws)}, _ctx(p, ws))
    assert not r.ok and "Iron Jarvis on this PC" in (r.error or "") and "sort this folder" in r.error
    assert planner.calls == []


def test_an_empty_folder_says_so_and_asks_no_model(platform, tmp_path, monkeypatch):
    p, _client = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    (ws / "half.crdownload").write_bytes(b"x")
    planner = FolderPlanner()
    monkeypatch.setattr(p.router, "complete", planner.complete)
    r = _invoke(p, "stack_plan", {"path": str(ws)}, _ctx(p, ws))
    assert not r.ok and "There are no files to sort" in (r.error or "") and "still being downloaded" in r.error
    assert planner.calls == []


# --------------------------------------------------------------------------- #
# asked for in chat
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text, want", [
    ("Sort my Downloads folder", True),
    ("sort my downloads", True),
    ("can you organize this folder for me", True),
    ("tidy up my desktop please", True),
    ("clean up the files in my Downloads folder", True),
    ("sort these files into folders", True),
    ("organise the stuff on my desktop", True),
    ("sort my downloads folder by type", True),
    ("sort this folder by date", False),
    ("sort the files in this folder by name", False),
    ("sort the folder list alphabetically", False),
    ("sort the list of files in my downloads folder by size", False),
    ("don't sort my downloads, just list them", False),
    ("what is in my downloads folder?", False),
    ("sort this scan", False),
    ("sort the invoices by amount", False),
])
def test_the_words_that_ask_to_sort_a_folder(text, want):
    assert wants_folder_sort(text) is want


def test_the_folder_patterns_are_linear():
    import time

    t0 = time.perf_counter()
    wants_folder_sort("sort " + "my " * 3000 + "x")
    wants_folder_sort("tidy up " * 600)
    wants_folder_sort("sort the files in " * 300)
    assert time.perf_counter() - t0 < 5.0


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["post", "stream"])
async def test_sort_my_folder_arms_the_plan_and_its_card_rides_the_reply_in_both_lanes(tmp_path, lane):
    from tests.test_script_power_lanes_v1473 import Model, _body, _call, _stream
    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    planner = FolderPlanner()
    model = Model([_call(1, "stack_plan", path=str(ws)), "The plan is on the card below."])

    async def complete(**kw):
        if kw.get("system") == F.PLAN_SYSTEM:
            return await planner.complete(**kw)
        return await model.complete(**kw)

    app.state.platform.router.complete = complete
    body = _body(ws, "sort my Downloads folder")
    if lane == "post":
        from tests.test_chat_approvals_v1187 import _asgi_post

        status, raw = await _asgi_post(app, "/chat", body)
        assert status == 200, raw
        done = json.loads(raw)
    else:
        _frames, _cards, done = await _stream(app, body, model)
    assert "stack_plan" in model.offered[0]
    assert "files_move" not in model.offered[0], "the model never moves the files; the card's Confirm does"
    cards = [c for c in done.get("config_cards") or [] if c.get("kind") == "folder_sort"]
    assert len(cards) == 1 and cards[0]["total"] == 40
    assert len(planner.calls) == 1
    assert (ws / "statement_01.txt").is_file(), "the turn moved nothing"


def test_the_card_carries_no_file_words(platform, tmp_path, monkeypatch):
    """The card is saved with the chat: it shows names, places and the
    model's few words of reason (secret-masked), never a file's contents."""
    p, _client = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    monkeypatch.setattr(p.router, "complete", FolderPlanner().complete)
    card = _invoke(p, "stack_plan", {"path": str(ws)}, _ctx(p, ws)).data["stack_plan"]
    blob = json.dumps(card)
    assert "First Harbor Bank" not in blob and "Closing balance" not in blob
    assert set(card["rows"][0]) == {"from", "to", "trash", "same_as", "reason", "read"}


def test_png_bytes_are_a_picture():
    assert PNG.startswith(b"\x89PNG") and folder_answer("[1] photo_1.png (.png, 1 KB)")["files"][0]["folder"] == "Photos"


def test_a_pdf_the_folder_card_offers_is_sorted_into_documents_on_the_press(platform, tmp_path, monkeypatch):
    """A multi-page PDF inside the folder offers 31-a: the press makes THAT
    PDF's own plan (its card, read on this PC), and only for a PDF the plan
    offered."""
    from tests.test_leap31a_boundaries import model_plan

    p, client = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    make_stack(ws / "scanned pile.pdf")
    folder_planner = FolderPlanner()
    scan_answer = json.dumps(model_plan())
    calls: list[str] = []

    async def complete(**kw):
        calls.append(kw.get("system") or "")
        if kw.get("system") == S.PLAN_SYSTEM:
            from iron_jarvis.providers.adapters.base import LLMResponse
            from iron_jarvis.providers.router import RouteResult

            return RouteResult(LLMResponse(text=scan_answer), "anthropic", "planner-model")
        return await folder_planner.complete(**kw)

    monkeypatch.setattr(p.router, "complete", complete)
    card = _invoke(p, "stack_plan", {"path": str(ws)}, _ctx(p, ws)).data["stack_plan"]
    (offer,) = card["offers"]
    res = client.post(f"/documents/stack/{card['plan_id']}/pile", json={"path": offer["path"]})
    assert res.status_code == 200, res.text
    pile = res.json()["card"]
    assert pile["kind"] == "stack" and pile["page_count"] == 60 and len(pile["documents"]) >= 8
    assert calls == [F.PLAN_SYSTEM, S.PLAN_SYSTEM]
    other = client.post(f"/documents/stack/{card['plan_id']}/pile", json={"path": str(ws / "notes.md")})
    assert other.status_code == 409 and "not one this plan offers" in other.json()["detail"]
    assert calls == [F.PLAN_SYSTEM, S.PLAN_SYSTEM], "a file the plan did not offer asks no model"
