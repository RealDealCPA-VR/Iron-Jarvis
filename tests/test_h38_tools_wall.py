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
