"""H-38 part A: the chat tools that read Build › Code sessions, night tasks
and the board keep the TURN's client wall, and so does an undo by its ids.

H-36 part F walled ``code_list``, ``code_carry_on``, ``coding_reply_check``,
``pr_comments_list`` and ``goal_list``. The 29-e validator's probe then found
``coding_tool_protection`` (29-e's reader of a coding tool's own protection)
in a chat in one client's folder telling ANOTHER client's session title and
folder. The same look found ``night_task_list``, ``coding_board`` and
``night_land_preview`` (OPEN since H-34) and ``change_undo`` by its ids
(OPEN since H-35). Each now passes ``settings/records_day_wall.DayWall`` the
way H-36 F's tools do: what the wall refuses is never picked nor named; it is
left out and COUNTED in one sentence that names nobody.

Two made-up clients, Larkspur and Mossgiel, each with its folder, through the
REAL wall (``wall.turn_wall``, as the chat lanes build it). No test reaches a
real coding tool, GitHub or a model.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from iron_jarvis.harness import night as N
from iron_jarvis.settings import records_build as RB
from iron_jarvis.workmap.clients import wall
from tests.test_chat_history_tools_v14350 import _ctx
from tests.test_h36_tools_wall import _clients, _in_larkspur

pytestmark = pytest.mark.usefixtures("no_network")

OTHER_CLIENTS = "from other clients' work"


def _row(folder, title: str, sid: str, harness: str = "codex"):
    return SimpleNamespace(id=sid, title=title, folder=str(folder), harness=harness, mode=None, setup_json="{}")


# --------------------------------------------------------------------------- #
# coding_tool_protection (29-e): the validator's probe, through the real store
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_coding_tools_protection_of_another_clients_session_is_never_told(tmp_path, monkeypatch):
    """No session named, in Larkspur's chat: Mossgiel's session (the only
    one) is never picked nor named; it is counted, naming nobody."""
    from iron_jarvis.hosted import store
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    rows = [_row(c.moss, "Kiln glaze trials", "hs_moss")]
    monkeypatch.setattr(store, "list_rows", lambda engine: list(rows))
    tool = p.registry.get("coding_tool_protection")
    with _in_larkspur(p, c, "does my Codex session run in a sandbox?"):
        res = await tool.execute({}, _ctx(p, c.lark))
    said = (res.output or "") + (res.error or "") + json.dumps(res.data or {})
    assert "Kiln glaze trials" not in said and "Mossgiel" not in said and "hs_moss" not in said, said
    assert res.ok and OTHER_CLIENTS in res.output and (res.data or {}).get("left_out") == 1, said


@pytest.mark.asyncio
async def test_a_clients_chat_hears_its_own_sessions_protection_and_the_other_is_counted(tmp_path, monkeypatch):
    """Mossgiel's session is the NEWER one: the newest session the wall
    allows (Larkspur's) is the one told, and Mossgiel's is counted."""
    from iron_jarvis.hosted import store
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    rows = [_row(c.moss, "Kiln glaze trials", "hs_moss"), _row(c.lark, "Hedge plan", "hs_lark")]
    monkeypatch.setattr(store, "list_rows", lambda engine: list(rows))
    tool = p.registry.get("coding_tool_protection")
    with _in_larkspur(p, c, "does my Codex session run in a sandbox?"):
        res = await tool.execute({"session": "Codex"}, _ctx(p, c.lark))
    assert res.ok, res.error
    assert "Hedge plan" in res.output and str(c.lark) in res.output, res.output
    assert "Kiln glaze trials" not in res.output and "Mossgiel" not in res.output, res.output
    assert OTHER_CLIENTS in res.output and res.data["session"] == "hs_lark", res.output
    # The owner's own screen (no wall) tells the newest, as before.
    with wall.owner_screen():
        res = await tool.execute({"session": "Codex"}, _ctx(p, c.lark))
    assert res.ok and "Kiln glaze trials" in res.output, res.output


@pytest.mark.asyncio
async def test_the_validators_probe_a_session_handed_back_unwalled_is_still_held(tmp_path, monkeypatch):
    """The 29-e validator's own probe: ``protection_answer`` hands back
    Mossgiel's session; the answer still names nothing of it."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    view = {"line": "Codex reports that its own protection is off.", "source": "", "sealed_room": "", "known": True}
    monkeypatch.setattr(RB, "protection_answer", lambda platform, ref: (_row(c.moss, "Kiln glaze trials", "s1"), view))
    monkeypatch.setattr(RB, "walled_session_rows", lambda platform, ref, turn_wall: ([_row(c.lark, "x", "s1")], "", 0))
    tool = p.registry.get("coding_tool_protection")
    with _in_larkspur(p, c, "does my Codex session run in a sandbox?"):
        res = await tool.execute({}, _ctx(p, c.lark))
    assert "Kiln glaze trials" not in (res.output or "") and "Mossgiel" not in (res.output or ""), res.output
    assert res.ok and OTHER_CLIENTS in res.output and (res.data or {}).get("left_out") == 1, res.output


# --------------------------------------------------------------------------- #
# night_task_list: Tonight's tasks, by their folder and words
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_tonights_list_leaves_out_another_clients_tasks_and_counts_them(tmp_path):
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    N.add_task(p.engine, folder=str(c.moss), words="Glaze the kiln shelf notes")
    N.add_task(p.engine, folder=str(c.lark), words="Trim the hedge plan")
    N.add_task(p.engine, folder=str(c.plain), words="Tidy the shop list")
    tool = p.registry.get("night_task_list")
    with _in_larkspur(p, c, "what is on tonight?"):
        res = await tool.execute({}, _ctx(p, c.lark))
    assert res.ok, res.error
    said = res.output + json.dumps(res.data or {})
    assert "kiln" not in said.lower() and "Mossgiel" not in said, res.output
    assert "Trim the hedge plan" in res.output and "Tidy the shop list" in res.output, res.output
    assert OTHER_CLIENTS in res.output and res.data["left_out"] == 1 and res.data["count"] == 2, res.output
    # The numbers are the told tasks' own: 1 and 2, never a gap.
    first, second = RB._tq({"words": "Trim the hedge plan"}), RB._tq({"words": "Tidy the shop list"})
    assert f"1. {first}" in res.output and f"2. {second}" in res.output, res.output


# --------------------------------------------------------------------------- #
# coding_board: the board's Coding view, card by card
# --------------------------------------------------------------------------- #


def _card(cid: str, folder, title: str, lane: str = "working", **kw):
    return {"id": cid, "lane": lane, "title": title, "folder": str(folder), "folder_name": folder.name,
            "why": "It is working.", **kw}


@pytest.mark.asyncio
async def test_the_boards_coding_view_leaves_out_another_clients_cards_and_counts_them(tmp_path, monkeypatch):
    from iron_jarvis.harness import board as BD
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    cards = [_card("code:moss", c.moss, "Kiln glaze trials", tonight=True, merge=True),
             _card("code:moss_helper", c.moss, "Kiln helper"),
             _card("code:lark", c.lark, "Hedge plan", lane=BD.READY, merge=True)]
    view = {"cards": cards, "parents": {"code:moss_helper": "code:moss"},
            "counts": {**{lane: 0 for lane in BD.LANES}, BD.WORKING: 1, BD.READY: 1}}
    monkeypatch.setattr(RB, "coding_board_view", lambda platform, folder="": json.loads(json.dumps(view)))
    tool = p.registry.get("coding_board")
    with _in_larkspur(p, c, "what is on the board?"):
        res = await tool.execute({}, _ctx(p, c.lark))
    assert res.ok, res.error
    said = res.output + json.dumps(res.data or {})
    assert "Kiln" not in said and "Mossgiel" not in said and "code:moss" not in said, said
    assert "Hedge plan" in res.output and "code:lark" in res.output, res.output
    assert res.data["counts"][BD.WORKING] == 0 and res.data["counts"][BD.READY] == 1, res.data
    assert OTHER_CLIENTS in res.output and res.data["left_out"] == 1, res.output


# --------------------------------------------------------------------------- #
# night_land_preview: what a merge would do
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_the_merge_preview_leaves_out_another_clients_landing_and_counts_it(tmp_path, monkeypatch):
    from iron_jarvis.settings import records_merge as RM
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)

    def landing(lid, folder, title):
        return {"id": lid, "folder": str(folder), "into": f"main in {folder}", "words": "1 ready to merge.",
                "steps": [{"ready": True, "title": title, "branch": f"ij/{lid}", "commit_count": 1,
                           "file_count": 1, "added": 2, "removed": 0}], "ready": 1}

    out = {"night": "", "landings": [landing("l_moss", c.moss, "Kiln glaze trials"),
                                     landing("l_lark", c.lark, "Hedge plan")]}

    async def look(platform, args, *, put_back=False):
        return json.loads(json.dumps(out)), ""

    monkeypatch.setattr(RM, "_look", look)
    tool = p.registry.get("night_land_preview")
    with _in_larkspur(p, c, "what would merge?"):
        res = await tool.execute({}, _ctx(p, c.lark))
    assert res.ok, res.error
    said = res.output + json.dumps(res.data or {})
    assert "Kiln" not in said and "Mossgiel" not in said and "l_moss" not in said, said
    assert "Hedge plan" in res.output and res.data["ids"] == ["l_lark"], said
    assert OTHER_CLIENTS in res.output and res.data["left_out"] == 1, res.output


# --------------------------------------------------------------------------- #
# H-38 review 2: night_land and night_land_undo keep the wall too. With nothing
# ready night_land shows no card and its refusal said the preview of EVERY
# client; a card's ids held other clients' landings; the Undo with no id took
# the newest merge of any client.
# --------------------------------------------------------------------------- #

LEFT_MERGE = "1 merge from other clients' work was left out of this client's chat."


def _landings(c, *, ready: bool):
    def landing(lid, folder, title):
        step = ({"ready": True, "title": title, "branch": f"ij/{lid}", "commit_count": 1, "file_count": 1,
                 "added": 2, "removed": 0} if ready else {"ready": False, "title": title,
                                                          "clash_words": "it clashes."})
        land = {"id": lid, "folder": str(folder), "into": f"main in {folder}", "steps": [step],
                "words": "1 ready to merge." if ready else "1 waits.", "ready": 1 if ready else 0}
        if not ready:
            land["blocked"] = "Its folder has changes not saved in git."
        return land

    return {"night": "", "landings": [landing("l_moss", c.moss, "Kiln glaze trials"),
                                      landing("l_lark", c.lark, "Hedge plan")]}


def _looking(monkeypatch, out):
    from iron_jarvis.settings import records_merge as RM

    async def look(platform, args, *, put_back=False):
        return json.loads(json.dumps(out)), ""

    monkeypatch.setattr(RM, "_look", look)


@pytest.mark.asyncio
async def test_a_merge_with_nothing_ready_never_names_another_clients_landing(tmp_path, monkeypatch):
    """The reviewer's probe: no card (nothing ready), so the refusal is the
    preview itself, and it said Mossgiel's folder and its step's title."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    _looking(monkeypatch, _landings(c, ready=False))
    tool = p.registry.get("night_land")
    with _in_larkspur(p, c, "merge last night's work"):
        ctx = _ctx(p, c.lark)
        check = await tool.spend_check({}, ctx)
        assert check is not None and check.ask is False, check
        res = await tool.execute({}, ctx)
    said = _said(res)
    assert res.ok is False, said
    assert "Kiln" not in said and "Mossgiel" not in said, said
    assert "Hedge plan" in said and LEFT_MERGE in said, said


@pytest.mark.asyncio
async def test_the_merge_card_holds_only_this_clients_landing_and_a_yes_merges_it_alone(tmp_path, monkeypatch):
    from iron_jarvis.daemon.routes import merge_any as MA
    from iron_jarvis.settings import records_merge as RM
    from starlette.responses import JSONResponse
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    _looking(monkeypatch, _landings(c, ready=True))
    started: list[str] = []

    async def start(d, cards, night, pid, *, leave_fixes=True):
        started.append(pid)
        return JSONResponse(status_code=202, content={"merge": {"id": f"land_{pid}"}})

    async def wait(platform, ids):
        return [{"id": i, "state": "merged", "merged": 1, "base": "main", "words": "Merged 1 into main.",
                 "steps": [{"local_only": False}]} for i in ids]

    monkeypatch.setattr(MA, "start", start)
    monkeypatch.setattr(RM, "_wait", wait)
    tool = p.registry.get("night_land")
    with _in_larkspur(p, c, "merge last night's work"):
        ctx = _ctx(p, c.lark)
        check = await tool.spend_check({}, ctx)
        assert check is not None and check.ask is True, check
        card = check.words + json.dumps(check.card or {})
        assert "Kiln" not in card and "Mossgiel" not in card and "l_moss" not in card, card
        assert "Hedge plan" in check.words and LEFT_MERGE in check.words, check.words
        assert [x["id"] for x in check.card["landings"]] == ["l_lark"], check.card
        res = await tool.execute({}, ctx)
    assert res.ok, res.error
    assert started == ["l_lark"], started
    assert "Kiln" not in _said(res) and "Mossgiel" not in _said(res), _said(res)


def _merge_rows(p, c) -> "tuple[str, str]":
    from datetime import timedelta

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.harness import landing as L

    now = utcnow()
    lark = L.LandRecord(folder=str(c.lark), base="main", state=L.MERGED, created_at=now - timedelta(hours=2),
                        steps_json=json.dumps([{"title": "Hedge plan", "state": L.STEP_MERGED}]))
    # Mossgiel's merge is the NEWER one.
    moss = L.LandRecord(folder=str(c.moss), base="main", state=L.MERGED, created_at=now - timedelta(hours=1),
                        steps_json=json.dumps([{"title": "Kiln glaze trials", "state": L.STEP_MERGED}]))
    with session_scope(p.engine) as db:
        db.add(lark)
        db.add(moss)
        db.commit()
        return str(lark.id), str(moss.id)


def _no_git_view(monkeypatch):
    """A merge's record as ``_read_record`` reads it, without git."""
    from iron_jarvis.harness import landing as L
    from iron_jarvis.settings import records_merge as RM

    def view(engine, rid):
        rec = L.get_record(engine, rid)
        if rec is None:
            return None
        return {"id": rec.id, "folder": rec.folder, "into": f"main in {rec.folder}", "base": "main",
                "merged": 1, "night": "", "steps": [{"local_only": False}],
                "undo": {"how": "put_back", "words": "Put main back where it was."}}

    monkeypatch.setattr(RM, "_read_record", view)


@pytest.mark.asyncio
async def test_undo_a_merge_with_no_id_is_this_clients_newest_and_another_clients_id_is_counted(
        tmp_path, monkeypatch):
    from iron_jarvis.settings import records_merge as RM
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    w_lark, w_moss = _merge_rows(p, c)
    _no_git_view(monkeypatch)
    tool = p.registry.get("night_land_undo")
    with _in_larkspur(p, c, "undo the merge"):
        ctx = _ctx(p, c.lark)
        check = await tool.spend_check({}, ctx)
        assert check is not None and check.ask is True, check
        assert "Larkspur" in check.words and "Mossgiel" not in check.words, check.words
        assert [v[0] for v in RM._UNDO_CARDS.values()] == [w_lark], RM._UNDO_CARDS
        RM._UNDO_CARDS.clear()
        check = await tool.spend_check({"merge_id": w_moss}, ctx)
        assert check is not None and check.ask is False, check
        res = await tool.execute({"merge_id": w_moss}, ctx)
    said = _said(res)
    assert res.ok is False and res.error == LEFT_MERGE + " Nothing was undone.", said
    assert "Mossgiel" not in said and "Kiln" not in said, said
    # On the owner's own screen the newest is Mossgiel's, as before.
    RM._UNDO_CARDS.clear()
    with wall.owner_screen():
        check = await tool.spend_check({}, _ctx(p, c.lark))
    assert "Mossgiel" in check.words, check.words
    RM._UNDO_CARDS.clear()


@pytest.mark.asyncio
async def test_undo_a_merge_with_no_id_when_only_another_client_merged_names_nobody(tmp_path, monkeypatch):
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.harness import landing as L
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    w_lark, _w_moss = _merge_rows(p, c)
    with session_scope(p.engine) as db:
        db.delete(db.get(L.LandRecord, w_lark))
        db.commit()
    _no_git_view(monkeypatch)
    tool = p.registry.get("night_land_undo")
    with _in_larkspur(p, c, "undo the merge"):
        ctx = _ctx(p, c.lark)
        check = await tool.spend_check({}, ctx)
        assert check is not None and check.ask is False, check
        res = await tool.execute({}, ctx)
    said = _said(res)
    assert res.ok is False and res.error == LEFT_MERGE + " Nothing was undone.", said
    assert "Mossgiel" not in said and "Kiln" not in said, said


# --------------------------------------------------------------------------- #
# change_undo by its ids, by one id, and "the last change"
# --------------------------------------------------------------------------- #

LEFT_CHANGE = "1 change from other clients' work was left out of this client's chat."


async def _two_changes(tmp_path):
    from tests.test_h34_day_wall import _seed
    from tests.test_leap40a_day_changes import _run, _stamp, _write

    s = await _seed(tmp_path, kinds=())
    mend = _run(s.p, "Mend the pug mill", at=s.at(14, 5), ws=s.moss)
    w_moss = await _write(s.p, s.moss, mend, "pug-mill.txt", "new belt\n")
    trim = _run(s.p, "Trim the hedge", at=s.at(14, 40), ws=s.lark)
    w_lark = await _write(s.p, s.lark, trim, "hedge.txt", "trimmed\n")
    # Mossgiel's change is the NEWER one.
    _stamp(s.p, [w_lark, w_moss], s.at(14, 45))
    return s, w_moss, w_lark


def _held(undo) -> list:
    return [t for v in undo._held.values() for _exp, t in v]


@pytest.mark.asyncio
async def test_undo_by_ids_in_one_clients_chat_names_and_undoes_only_its_own_changes(tmp_path):
    from tests.test_h34_day_wall import _larkspur_turn

    s, w_moss, w_lark = await _two_changes(tmp_path)
    ctx = _ctx(s.p, s.lark)
    undo = s.p.registry.get("change_undo")
    with wall.turn_scope(_larkspur_turn(s)):
        check = await undo.spend_check({"action_ids": [w_moss, w_lark]}, ctx)
    assert check is not None and check.ask is True, check
    held = _held(undo)[0]
    assert [r["id"] for r in held["can"]] == [w_lark], held["can"]
    card = check.words + json.dumps(held, default=str)
    assert "hedge.txt" in check.words, check.words
    for name in ("pug-mill", w_moss, "Mend the pug mill"):
        assert name not in card, (name, card)
    assert held.get("held") == 1 and held.get("held_words") == LEFT_CHANGE, held


@pytest.mark.asyncio
async def test_undo_of_another_clients_change_by_its_id_says_the_count_only(tmp_path):
    from tests.test_h34_day_wall import _larkspur_turn

    s, w_moss, _w_lark = await _two_changes(tmp_path)
    ctx = _ctx(s.p, s.lark)
    undo = s.p.registry.get("change_undo")
    for args in ({"action_ids": [w_moss]}, {"action_id": w_moss}):
        undo._held.clear()
        with wall.turn_scope(_larkspur_turn(s)):
            check = await undo.spend_check(dict(args), ctx)
            assert check is not None and check.ask is False, (args, check)
            res = await undo.execute(dict(args), ctx)
        assert res.ok is False, (args, res.output)
        assert res.error == LEFT_CHANGE + " Nothing was undone.", (args, res.error)
        told = res.error + json.dumps(res.data or {}) + json.dumps(_held(undo), default=str)
        assert "pug-mill" not in told and "Mend the pug mill" not in told, (args, told)
    # Mossgiel's file is as it was: nothing was put back.
    assert (s.moss / "pug-mill.txt").read_text() == "new belt\n"


@pytest.mark.asyncio
async def test_undo_the_last_change_in_one_clients_chat_is_its_own_newest(tmp_path):
    """No id: the newest change THIS chat may be told (Larkspur's), never
    Mossgiel's newer one."""
    from tests.test_h34_day_wall import _larkspur_turn

    s, w_moss, w_lark = await _two_changes(tmp_path)
    ctx = _ctx(s.p, s.lark)
    undo = s.p.registry.get("change_undo")
    with wall.turn_scope(_larkspur_turn(s)):
        check = await undo.spend_check({}, ctx)
    assert check is not None and check.ask is True, check
    assert "hedge.txt" in check.words and "pug-mill" not in check.words, check.words
    assert _held(undo)[0]["id"] == w_lark
    # On the owner's own screen the newest is Mossgiel's, as before.
    undo._held.clear()
    with wall.owner_screen():
        check = await undo.spend_check({}, ctx)
    assert "pug-mill" in check.words, check.words


# --------------------------------------------------------------------------- #
# H-38 review: the night WRITERS (cancel, move, answer) find and name only the
# tasks the wall allows. They are reversible and run unasked under Don't ask,
# so the list they say when nothing matches reached the walled chat.
# --------------------------------------------------------------------------- #


def _said(res) -> str:
    return (res.output or "") + (res.error or "") + json.dumps(res.data or {})


@pytest.mark.asyncio
async def test_a_night_writer_never_names_nor_acts_on_another_clients_task(tmp_path):
    """The review's probe (``night_task_cancel {'task': 'zzz'}`` in
    Larkspur's chat said Mossgiel's task), and the same task named by its
    words or its id: never found, never cancelled, counted naming nobody."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    moss = N.add_task(p.engine, folder=str(c.moss), words="Glaze the kiln shelf notes")
    N.add_task(p.engine, folder=str(c.lark), words="Trim the hedge plan")
    tool = p.registry.get("night_task_cancel")
    with _in_larkspur(p, c, "cancel tonight's task"):
        miss = await tool.execute({"task": "zzz"}, _ctx(p, c.lark))
        by_words = await tool.execute({"task": "kiln shelf"}, _ctx(p, c.lark))
        by_id = await tool.execute({"task": moss["id"]}, _ctx(p, c.lark))
    for res in (miss, by_words, by_id):
        said = _said(res)
        assert not res.ok and "Glaze" not in said and "Mossgiel" not in said, said
        assert OTHER_CLIENTS in said, said
    assert "Trim the hedge plan" in miss.error, miss.error
    assert N.get_task(p.engine, moss["id"])["state"] == N.QUEUED
    # The owner's own screen still finds it.
    with wall.owner_screen():
        miss = await tool.execute({"task": "zzz"}, _ctx(p, c.lark))
    assert "Glaze the kiln shelf notes" in miss.error, miss.error


@pytest.mark.asyncio
async def test_words_two_clients_tasks_share_pick_this_clients_task_alone(tmp_path):
    """"the notes" matches a task of each client: in Larkspur's chat only
    Larkspur's is a match, so the move acts on it and names nothing else."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    N.add_task(p.engine, folder=str(c.moss), words="Glaze the kiln shelf notes")
    lark = N.add_task(p.engine, folder=str(c.lark), words="Trim the hedge notes")
    tid, problem = None, None
    with _in_larkspur(p, c, "move the notes task to the top"):
        tid, problem = RB.resolve_night_task(p, "notes",
                                         states=(N.QUEUED,))
    assert (tid, problem) == (lark["id"], ""), problem


@pytest.mark.asyncio
async def test_an_answer_to_a_held_task_never_names_another_clients_held_task(tmp_path):
    from iron_jarvis.providers import forecast as F
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    held = {"held": True, "words": "Account A has 2% left.", "account": "acct-a"}
    moss = N.add_task(p.engine, folder=str(c.moss), words="Glaze the kiln shelf notes")
    lark = N.add_task(p.engine, folder=str(c.lark), words="Trim the hedge notes")
    for t in (moss, lark):
        N.set_forecast(p.engine, t["id"], dict(held))
    with _in_larkspur(p, c, "start the notes task anyway"):
        kind, tid, problem = RB.resolve_answer_task(p, "notes")
        miss = RB.resolve_answer_task(p, "zzz")
    assert (kind, tid, problem) == (RB.NIGHT, lark["id"], ""), problem
    assert "Glaze" not in miss[2] and OTHER_CLIENTS in miss[2], miss
    assert F.CHOICE_ANYWAY  # the answer itself is pinned by the 46-b tests


# --------------------------------------------------------------------------- #
# H-38 review: pane_list / pane_read / pane_wait / pane_send (Build terminals)
# --------------------------------------------------------------------------- #


class _Pane:
    def __init__(self, pid: str, name: str, cwd, said: str) -> None:
        self.id, self.pane_name, self.cwd, self.said, self.alive = pid, name, str(cwd), said, True
        self.typed: list[str] = []

    def info(self) -> dict:
        return {"id": self.id, "name": self.pane_name, "cwd": self.cwd, "agent_cli": "codex", "state": "idle",
                "state_line": self.said, "alive": True}

    def output_tail(self) -> str:
        return self.said

    def activity(self):
        return SimpleNamespace(state=SimpleNamespace(value="idle"), line=self.said, cli="codex")

    def write(self, data) -> None:
        self.typed.append(str(data))


class _Panes:
    def __init__(self, panes) -> None:
        self.panes = {p.id: p for p in panes}

    def list(self) -> list[dict]:
        return [p.info() for p in self.panes.values()]

    def get(self, pid: str):
        return self.panes.get(pid)


def _two_panes(c):
    return _Panes([_Pane("pane_moss", "kiln-pane", c.moss, "Glazing the kiln shelf"),
                   _Pane("pane_lark", "hedge-pane", c.lark, "Trimming the hedge")])


@pytest.mark.asyncio
async def test_the_build_terminal_list_leaves_out_another_clients_terminal_and_counts_it(tmp_path):
    from iron_jarvis.tools.pane_tools import PaneListTool
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    tool = PaneListTool(_two_panes(c))
    with _in_larkspur(p, c, "what are my terminals doing?"):
        res = await tool.execute({}, _ctx(p, c.lark))
    said = _said(res)
    assert res.ok and "hedge-pane" in res.output and str(c.lark) in res.output, said
    assert "kiln" not in said.lower() and str(c.moss) not in said and "Mossgiel" not in said, said
    assert OTHER_CLIENTS in res.output and [x["id"] for x in res.data["panes"]] == ["pane_lark"], said
    with wall.owner_screen():
        res = await tool.execute({}, _ctx(p, c.lark))
    assert "kiln-pane" in res.output and "hedge-pane" in res.output, res.output


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name, args", [
    ("PaneReadTool", {"pane": "kiln-pane"}),
    ("PaneReadTool", {"pane": "pane_moss"}),
    ("PaneWaitTool", {"pane": "kiln-pane", "timeout_seconds": 1}),
    ("PaneSendTool", {"pane": "kiln-pane", "text": "hello"}),
])
async def test_another_clients_build_terminal_is_never_read_waited_on_or_typed_into(tmp_path, tool_name, args):
    from iron_jarvis.tools import pane_tools
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    panes = _two_panes(c)
    tool = getattr(pane_tools, tool_name)(panes)
    with _in_larkspur(p, c, "what does the kiln terminal say?"):
        res = await tool.execute(dict(args), _ctx(p, c.lark))
    said = _said(res)
    assert not res.ok and "Glazing" not in said and str(c.moss) not in said and "Mossgiel" not in said, said
    assert OTHER_CLIENTS in said, said
    assert panes.panes["pane_moss"].typed == []
    # Larkspur's own terminal is read as before.
    if tool_name == "PaneReadTool":
        with _in_larkspur(p, c, "what does the hedge terminal say?"):
            res = await tool.execute({"pane": "hedge-pane"}, _ctx(p, c.lark))
        assert res.ok and "Trimming the hedge" in res.output, _said(res)


# --------------------------------------------------------------------------- #
# H-38 review: the session WRITERS (pr_comments_quiet, coding_session_sealed)
# find a Chat › Code session only among those the wall allows
# --------------------------------------------------------------------------- #


def _code_session(p, folder, title: str, pr: bool = True) -> str:
    from iron_jarvis.harness import sessions as S

    row = S.create(p.engine, str(folder), title, {"provider": "anthropic", "model": "claude-sonnet-4-5"})
    if pr:
        facts = {"worktree": str(folder), "repo": str(folder), "branch": "ij/fix",
                 "pr_url": "https://github.com/example/shop/pull/7"}
        S.update(p.engine, row.id, setup={"git": facts, "workspace_dir": str(folder)})
    return row.id


@pytest.mark.asyncio
async def test_quieting_a_pull_request_never_picks_nor_names_another_clients_session(tmp_path):
    """No session named, in Larkspur's chat (not a coding session): the
    newest session with a pull request is Mossgiel's. It is never quieted
    nor named; the miss is counted, naming nobody."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    moss = _code_session(p, c.moss, "Kiln glaze trials")
    tool = p.registry.get("pr_comments_quiet")
    with _in_larkspur(p, c, "stop telling me about review comments"):
        res = await tool.execute({"quiet": True}, SimpleNamespace(thread_id=""))
    said = _said(res)
    assert not res.ok and "Kiln" not in said and "Mossgiel" not in said, said
    assert OTHER_CLIENTS in said, said
    assert not RB.snap_pr_quiet(p, moss), "Mossgiel's pull request was quieted"


@pytest.mark.asyncio
async def test_a_coding_session_named_by_words_is_found_only_among_this_clients(tmp_path):
    """"trials" names a session of each client: in Larkspur's chat only
    Larkspur's matches (no "more than one" list naming Mossgiel's), and
    Mossgiel's alone is never found, by words or by its id."""
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    moss = _code_session(p, c.moss, "Kiln glaze trials", pr=False)
    lark = _code_session(p, c.lark, "Hedge trials", pr=False)
    ctx = SimpleNamespace(thread_id="")
    with _in_larkspur(p, c, "turn the sealed room on for the trials session"):
        both = RB.coding_session(p, ctx, "trials")
        only_moss = RB.coding_session_told(p, ctx, "Kiln")
        by_id = RB.coding_session_told(p, ctx, moss)
    assert both is not None and both.id == lark
    for row, left in (only_moss, by_id):
        assert row is None and OTHER_CLIENTS in left and "Kiln" not in left, left
