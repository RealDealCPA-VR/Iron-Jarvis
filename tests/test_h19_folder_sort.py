"""H-19, item 4 (31-b): sorting a folder.

(a) The planning step's "inside the chat's folder" reads names as the disk
    does (``core/pathcase.within``, as H-15 did): a look-alike sibling (a
    Kelvin sign for the k of "work") gets no plan, and nothing of it reaches
    the planning request. Before H-19 a plain path comparison read the two
    folders as one on Windows.
(b) The folder card's Confirm (``POST /documents/stack/{id}/move``) and
    "Sort it into documents" (``/pile``) are open to the paired phone's app
    (``phone/census.ALLOWED``): Confirm pressed there moves the files and
    leaves the one Undo, as on the PC. A plan is never MADE from a phone's
    message chat (``stack_tools.folder_phone_words``). Both halves pinned.
(e) ``files_move`` keeps its Undo record and its moves under one lock: a
    capture refused outside the lock (the folder changed in that instant)
    no longer lets files move with no Undo row.

Real files in a temp folder, the real registry, routes, undo journal and
the phone's real door; only the planning model is a script.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from contextlib import aclosing

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation, UndoJournal
from iron_jarvis.documents import stack as S

from .test_leap31b_files_move import FolderPlanner, _ctx, _plan, _state, make_messy

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="what Windows and its disk do")


@pytest.fixture()
def platform(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    client = TestClient(create_app(str(tmp_path / "home")))
    planner = FolderPlanner()
    monkeypatch.setattr(client.app.state.platform.router, "complete", planner.complete)
    yield client.app.state.platform, client, planner
    client.close()


def _rows(p, tool: str) -> list:
    with session_scope(p.engine) as db:
        return [r for r in db.exec(select(ToolInvocation)).all() if r.tool == tool]


# --------------------------------------------------------------------------- #
# (a) a look-alike sibling of the chat's folder
# --------------------------------------------------------------------------- #


@WINDOWS
def test_a_look_alike_sibling_of_the_chats_folder_gets_no_plan(platform, tmp_path):
    """The validator's case: the chat's folder is "work", the folder named
    is "wor\\u212a" beside it (a Kelvin sign). MUTATION (red): put back the
    plain comparison (``root != ws and ws not in root.parents``) in
    ``StackPlanTool._plan_folder`` -> a plan, and the planning request
    carries that folder's files."""
    p, _client, planner = platform
    ws, sibling = tmp_path / "work", tmp_path / "worK"
    ws.mkdir()
    sibling.mkdir()
    if os.path.samefile(ws, sibling):
        pytest.skip("this disk reads the two names as one folder")
    make_messy(sibling)
    r = asyncio.run(p.registry.invoke(
        "stack_plan", {"path": str(sibling)}, _ctx(p, ws, "turn-look-alike"), p.permissions, None,
        session_allow={"stack_plan"}, allowed_names={"stack_plan"},
    ))
    assert not r.ok and "Nothing was planned or moved" in (r.error or ""), r.error
    assert planner.calls == [], "nothing of the outside folder reached the planning request"
    assert not list(S.plans_dir(p.config.home).glob("stk_*.json"))


def test_a_folder_inside_the_chats_folder_still_gets_its_plan(platform, tmp_path):
    """The control on every system: a folder inside the chat's folder."""
    p, _client, planner = platform
    ws = tmp_path / "work"
    inside = ws / "Downloads"
    inside.mkdir(parents=True)
    make_messy(inside)
    r = asyncio.run(p.registry.invoke(
        "stack_plan", {"path": str(inside)}, _ctx(p, ws, "turn-inside"), p.permissions, None,
        session_allow={"stack_plan"}, allowed_names={"stack_plan"},
    ))
    assert r.ok, r.error
    assert len(planner.calls) == 1


# --------------------------------------------------------------------------- #
# (b) the phone: Confirm in its app runs; a plan from its message chat never
# --------------------------------------------------------------------------- #

INSTALL = "install-word-for-the-h19-folder-tests"


def test_confirm_pressed_in_the_phones_app_moves_the_files_and_leaves_the_undo(tmp_path, monkeypatch):
    """The paired phone's app reaches Confirm (``phone/census.ALLOWED``):
    the files move and the card's one Undo is there. MUTATION (red): class
    ``POST /documents/stack/{plan_id}/move`` as refused for the phone
    (drop it from ``phone/census.ALLOWED``) -> the press is refused at the
    door and nothing moves."""
    from iron_jarvis.phone.door import PhoneDoor

    from .test_leap07c_phone import _send, paired

    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    client = TestClient(create_app(str(tmp_path / "pc")), headers={"Authorization": f"Bearer {INSTALL}"})
    p = client.app.state.platform
    monkeypatch.setattr(p.router, "complete", FolderPlanner().complete)
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    before = _state(ws)
    card = _plan(p, ws)
    door = PhoneDoor(p, client.app)
    p.phone_door = door

    async def press():
        c = await paired(door)
        async with aclosing(c):
            return await _send(c, "POST", f"/api/documents/stack/{card['plan_id']}/move", {})

    res = asyncio.run(press())
    assert res.status_code == 200, res.text
    assert _state(ws) != before, "the files moved"
    (row,) = _rows(p, "files_move")
    with session_scope(p.engine) as db:
        assert db.get(UndoJournal, row.id) is not None, "the one Undo is there"
    back = client.post(f"/documents/stack/{card['plan_id']}/undo")
    assert back.status_code == 200, back.text
    assert _state(ws) == before
    client.close()


def test_a_plan_is_never_made_from_a_phones_message_chat(platform, tmp_path):
    """The other half: asked in a phone's message chat (the answer goes to
    the phone, ``failure_words.phone_surface``), no plan and no paid call."""
    from iron_jarvis.providers import failure_words as FW

    p, _client, planner = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)

    async def ask():
        with FW.phone_surface():
            return await p.registry.invoke(
                "stack_plan", {"path": str(ws)}, _ctx(p, ws, "turn-phone"), p.permissions, None,
                session_allow={"stack_plan"}, allowed_names={"stack_plan"},
            )

    r = asyncio.run(ask())
    assert not r.ok and "Iron Jarvis on this PC" in (r.error or ""), r.error
    assert planner.calls == []


def test_sort_this_folder_from_a_phones_message_makes_no_plan_through_the_real_door(tmp_path, monkeypatch):
    """H-19 review 2: the same half through the REAL phone door (the daemon's
    inbound poller reading a fake Telegram, the real chat turn and the real
    ``stack_plan``): a folder named from a phone's message chat gets no plan
    and no planning call, and the phone is told where it is done. Only the
    model (a script) and Telegram's far end are stand-ins. MUTATION (red):
    drop the ``_answers_the_phone()`` check of ``StackPlanTool._plan_folder``
    -> a plan is kept and the planning model is asked."""
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.documents import folder_sort as F

    from ._fakes.phone_files import FakeTelegram, document, telegram
    from .test_leap31a_boundaries import _text_pdf
    from .test_script_power_lanes_v1473 import Model, _call

    app = create_app(str(tmp_path / "home"))
    d = app.state.d
    platform = d.platform
    files_root = tmp_path / "Documents" / "Iron Jarvis"
    platform.config.chat_files_root = str(files_root)
    planner = FolderPlanner()

    def plan_it(_m):
        # The folder the phone's file was saved in: the phone chat's own.
        return _call(1, "stack_plan", path=str(next(files_root.rglob("pile.pdf")).parent))

    def answer(m):
        said = [t for texts in m.tool_texts for t in texts if t]
        return said[-1] if said else "no tool result"

    model = Model([plan_it, answer, answer, answer])

    async def complete(**kw):
        if kw.get("system") in (S.PLAN_SYSTEM, F.PLAN_SYSTEM):
            return await planner.complete(**kw)
        return await model.complete(**kw)

    monkeypatch.setattr(platform.router, "complete", complete)
    fake = FakeTelegram([document(10, "D1", name="pile.pdf", caption="sort this folder")],
                        files={"D1": _text_pdf()})
    poll = d.inbound_poller
    poll.notifier.add_channel("tg", telegram(fake))

    async def go():
        res = await poll.poll_once()
        await poll.drain()
        return res

    results = asyncio.run(go())
    row = next(r for r in results if r.get("channel") == "tg")
    assert row["status"] == "chat", row
    assert model.offered and "stack_plan" in model.offered[0], "the phone's words reach the plan tool"
    assert planner.calls == [], "no planning call for a card nobody can see"
    assert not list(S.plans_dir(platform.config.home).glob("stk_*.json")), "no plan is kept"
    said = fake.texts[-1]
    assert "Sorting the folder" in said and "Iron Jarvis on this PC" in said, said


# --------------------------------------------------------------------------- #
# (d) what the model is offered: never files_move, by words or by a lookup
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_lookup_may_find_files_move_but_never_brings_it(tmp_path):
    """No lane arms ``files_move`` for the model, and the capability lookup
    never brings it: it has phrasings, so a lookup can LIST it (last:
    ``join.usable_first``), but it is not in ``join.joinable()``, so it is
    never offered; the model's call is refused, no card is shown and
    nothing moves. Only the card's Confirm runs it. (Here the lookup's
    three places are taken before it is reached, so no "did not join" line
    names it.) MUTATION (red): put ``files_move`` in
    ``capability_search/join.OWN_PLACE`` -> the lookup brings it behind an
    ask card, and Allow moves the file."""
    from iron_jarvis.capability_search import join as J
    from iron_jarvis.capability_search import tool as CT_TOOL
    from iron_jarvis.daemon.app import create_app

    from .test_script_power_lanes_v1473 import Model, _body, _call, _stream
    from .test_script_power_lanes_v1473 import _rows as _lane_rows

    app = create_app(str(tmp_path / "home"))
    ws = tmp_path / "work"
    ws.mkdir()
    make_messy(ws)
    before = _state(ws)
    app.state.platform.config.capability_search = True
    J.FOUND.clear()
    try:
        model = Model([
            _call(1, CT_TOOL.NAME, query="move all of these files into their folders", limit=20),
            _call(2, "files_move", moves=[{"from": "bill_01.txt", "to": "Bills/bill_01.txt"}]),
            "I could not do that here.",
        ])
        _f, cards, _d = await _stream(app, _body(ws, "hello there"), model)
    finally:
        J.FOUND.clear()
    found = model.tool_texts[1][-1]
    assert "tool files_move" in found, "the lookup lists it (it has phrasings)"
    assert "files_move" not in J.joinable()
    assert not [names for names in model.offered if "files_move" in names], model.offered
    assert cards == [], cards
    assert _state(ws) == before
    assert not [r for r in _lane_rows(app, "files_move") if r.ok]


# --------------------------------------------------------------------------- #
# (e) the Undo record and the moves under one lock
# --------------------------------------------------------------------------- #


def test_a_capture_refused_outside_the_lock_still_leaves_the_undo_of_what_moved(platform, tmp_path, monkeypatch):
    """A hook at the old gap: while ``files_move`` takes its Undo record
    (outside the moves' lock) one file of the plan is not there, so that
    look is refused; it is back before the moves run under the lock, so
    every move runs. The journal must hold exactly what moved, and the
    card's Undo put every file back. MUTATION (red): make ``capture_undo``
    return None when its look is refused (as before H-19) -> the files move
    with no Undo row."""
    p, client, _planner = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    before = _state(ws)
    card = _plan(p, ws)
    tool = p.registry.get("files_move")
    real_capture = tool.capture_undo
    hidden = ws / "statement_03.txt"
    away = tmp_path / "statement_03.txt.away"

    async def capture_undo(args, ctx):
        hidden.rename(away)
        try:
            return await real_capture(args, ctx)
        finally:
            away.rename(hidden)

    monkeypatch.setattr(tool, "capture_undo", capture_undo)
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={})
    assert res.status_code == 200, res.text
    moved = res.json()["moved"]
    assert any(m["from"].endswith("statement_03.txt") for m in moved), "every move ran"
    assert "One Undo puts every file back" in res.json()["output"]
    (row,) = _rows(p, "files_move")
    with session_scope(p.engine) as db:
        journal = db.get(UndoJournal, row.id)
        assert journal is not None, "files moved with no Undo row"
        kept = json.loads(journal.pre_inline)["moves"]
    assert [m["from"] for m in kept] == [m["from"] for m in moved]
    back = client.post(f"/documents/stack/{card['plan_id']}/undo")
    assert back.status_code == 200, back.text
    assert _state(ws) == before


def test_the_record_kept_before_the_moves_start_names_them_when_the_capture_was_refused(
        platform, tmp_path, monkeypatch):
    """Work survives a restart: the Undo record written BEFORE the moves run
    (the call's started row, which a daemon that dies mid-move leaves for
    the next start) must already name the moves, even when the capture's
    own look was refused at the old gap. Read at the instant the first move
    would run (under the moves' lock). MUTATION (red): keep an EMPTY record
    when the capture's look is refused (the first H-19 fix) -> that record
    names no move, and a daemon that died there would leave the moved files
    with no Undo."""
    from iron_jarvis.documents import files_move as FM

    p, client, _planner = platform
    ws = tmp_path / "Downloads"
    ws.mkdir()
    make_messy(ws)
    card = _plan(p, ws)
    tool = p.registry.get("files_move")
    real_capture = tool.capture_undo
    hidden = ws / "statement_03.txt"
    away = tmp_path / "statement_03.txt.away"

    async def capture_undo(args, ctx):
        hidden.rename(away)
        try:
            return await real_capture(args, ctx)
        finally:
            away.rename(hidden)

    seen: list[list[str]] = []
    real_run = FM.run_moves

    def run_moves(moves, ws_):
        with session_scope(p.engine) as db:
            rows = [j for j in db.exec(select(UndoJournal)).all() if j.tool == "files_move"]
            seen.extend([m["from"] for m in json.loads(j.pre_inline or "{}").get("moves") or []] for j in rows)
        return real_run(moves, ws_)

    monkeypatch.setattr(tool, "capture_undo", capture_undo)
    monkeypatch.setattr(FM, "run_moves", run_moves)
    res = client.post(f"/documents/stack/{card['plan_id']}/move", json={})
    assert res.status_code == 200, res.text
    moved = [m["from"] for m in res.json()["moved"]]
    assert len(seen) == 1, f"one record before the moves, not {seen}"
    assert sorted(seen[0]) == sorted(moved), (seen, moved)
