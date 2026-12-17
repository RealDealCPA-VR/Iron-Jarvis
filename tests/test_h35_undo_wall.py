"""H-35, part C (H-34 review 5): "the 2 pm run" means ONE run in a client's
chat, whether the owner lists it or undoes it.

H-34 review 3 made ``changes_list`` choose the run named by its time THROUGH
the turn's client wall (``records_day.resolve_run_told``): the nearest run
this chat may be told. ``change_undo`` still resolved the same words through
the unwalled ``resolve_run``: the nearest run of anyone's, so in Larkspur's
chat the one Undo card was built from Mossgiel's run (and Allow would have
put Mossgiel's files back). It now builds the turn's ``DayWall`` off the loop
and asks ``resolve_run_told`` with it, exactly as ``changes_list`` does; when
the wall refuses every run near the time, the answer is the count alone.

Two made-up clients, the review's own seed: Mossgiel's "Mend the pug mill"
started at 2:05 pm, Larkspur's "Trim the hedge" at 2:40 pm. The day is pinned
by stamping the rows' times (an injected clock, never a sleep).
"""

from __future__ import annotations

import json

import pytest

from iron_jarvis.workmap.clients import wall
from tests.test_h34_day_wall import _larkspur_turn, _seed
from tests.test_chat_history_tools_v14350 import _ctx
from tests.test_leap40a_day_changes import _run, _stamp, _write

LEFT_ONE = "1 run from other clients' work was left out of this client's chat."


async def _two_runs(tmp_path):
    s = await _seed(tmp_path, kinds=())
    mend = _run(s.p, "Mend the pug mill", at=s.at(14, 5), ws=s.moss)
    w_moss = await _write(s.p, s.moss, mend, "pug-mill.txt", "new belt\n")
    _stamp(s.p, [w_moss], s.at(14, 10))
    trim = _run(s.p, "Trim the hedge", at=s.at(14, 40), ws=s.lark)
    w_lark = await _write(s.p, s.lark, trim, "hedge.txt", "trimmed\n")
    _stamp(s.p, [w_lark], s.at(14, 45))
    return s, mend, w_moss, trim, w_lark


def _held(undo) -> dict:
    """The target the one card was built from (what Allow would undo)."""
    slots = [t for v in undo._held.values() for _exp, t in v]
    assert len(slots) == 1, slots
    return slots[0]


@pytest.mark.asyncio
async def test_listing_and_undoing_the_2_pm_run_in_one_clients_chat_name_the_same_run(tmp_path):
    s, mend, w_moss, trim, w_lark = await _two_runs(tmp_path)
    ctx = _ctx(s.p, s.lark)
    undo = s.p.registry.get("change_undo")
    with wall.turn_scope(_larkspur_turn(s)):
        listed = await s.p.registry.get("changes_list").execute({"run": "the 2 pm run"}, ctx)
        assert listed.ok and "Trim the hedge" in listed.output and "hedge.txt" in listed.output, listed.output
        check = await undo.spend_check({"run": "the 2 pm run"}, ctx)
    assert check is not None and check.ask is True, check
    held = _held(undo)
    assert (held.get("source") or {}).get("id") == trim, held.get("source")
    assert [r["id"] for r in held["can"]] == [w_lark], held["can"]
    card = check.words + json.dumps(held, default=str)
    assert "hedge.txt" in check.words, check.words
    for name in ("Mend the pug mill", "pug-mill", w_moss, mend):
        assert name not in card, (name, check.words)


@pytest.mark.asyncio
async def test_when_every_run_near_the_time_is_another_clients_the_undo_says_the_count_only(tmp_path):
    s, mend, w_moss, _trim, _w_lark = await _two_runs(tmp_path)
    ctx = _ctx(s.p, s.lark)
    undo = s.p.registry.get("change_undo")
    with wall.turn_scope(_larkspur_turn(s)):
        # Larkspur's run is 100 minutes from 1 pm, past RUN_NEAR_MIN: only
        # Mossgiel's started near it.
        check = await undo.spend_check({"run": "the 1 pm run"}, ctx)
        assert check is not None and check.ask is False, check
        res = await undo.execute({"run": "the 1 pm run"}, ctx)
    assert res.ok is False
    assert res.error == LEFT_ONE + " Nothing was undone.", res.error
    told = res.error + json.dumps(res.data or {}) + json.dumps(_held_or_none(undo), default=str)
    for name in ("Mend the pug mill", "pug-mill", w_moss, mend):
        assert name not in told, (name, res.error)


def _held_or_none(undo):
    return [t for v in undo._held.values() for _exp, t in v]


@pytest.mark.asyncio
async def test_an_ordinary_turn_with_no_wall_still_undoes_the_nearest_run(tmp_path):
    """Anti-overreach: on the owner's own screen (no client wall) the nearest
    run of the day is still the one, as before."""
    s, mend, w_moss, _trim, _w_lark = await _two_runs(tmp_path)
    ctx = _ctx(s.p, s.lark)
    undo = s.p.registry.get("change_undo")
    with wall.owner_screen():
        check = await undo.spend_check({"run": "the 2 pm run"}, ctx)
    assert check is not None and check.ask is True
    assert (_held(undo).get("source") or {}).get("id") == mend
