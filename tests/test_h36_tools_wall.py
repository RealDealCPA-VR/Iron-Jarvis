"""H-36 part F: the chat tools that read past work keep the TURN's client wall.

H-34 walled ``changes_list`` (Your day) as ``work_history`` is walled (13-a),
and its rules entry listed, OPEN, the other tools a chat turn can call that
read past work without asking the wall: ``code_list`` and ``code_carry_on``
(the phone's own coding work), ``coding_reply_check`` and ``pr_comments_list``
(one coding session named by its id), ``goal_list`` (the goals and what each
has done). Each now passes ``settings/records_day_wall.DayWall`` the same
way: what it refuses is left out and COUNTED in one sentence that names
nobody (``left_out_words``), and what the wall allows is told as before.

Two made-up clients, Larkspur and Mossgiel, each with its folder, through the
REAL wall (``wall.turn_wall``, as the chat lanes build it from the owner's own
words). No test reaches a real coding tool, GitHub or a model.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.comm.prompts import PendingPromptStore
from iron_jarvis.harness import phone_code as PC
from iron_jarvis.providers.failure_words import phone_surface
from iron_jarvis.settings import records_build as RB
from iron_jarvis.settings.records_build import CodeCarryOnTool, CodeListTool
from iron_jarvis.workmap.clients import store as client_store
from iron_jarvis.workmap.clients import wall
from tests._fakes.phone_code import ME
from tests.test_chat_history_tools_v14350 import _ctx
from tests.test_leap12b_status_stop import _phone_task, desk  # noqa: F401 — the desk fixture

pytestmark = pytest.mark.usefixtures("no_network")

ASK = "How is it going?"
OTHER_CLIENTS = "from other clients' work"


def _clients(p, tmp_path: Path) -> SimpleNamespace:
    work = tmp_path / "Work"
    lark, moss, plain = work / "Larkspur", work / "Mossgiel", work / "Odd jobs"
    for f in (lark, moss, plain):
        f.mkdir(parents=True, exist_ok=True)
    client_store.create(p, folder=str(lark), name="Larkspur")
    client_store.create(p, folder=str(moss), name="Mossgiel")
    return SimpleNamespace(lark=lark, moss=moss, plain=plain)


def _in_larkspur(p, c, words: str = ASK):
    """The wall as the chat lanes build it for a chat in Larkspur's folder."""
    return wall.turn_scope(wall.turn_wall(p.engine, str(c.lark), words))


# --------------------------------------------------------------------------- #
# coding_reply_check and pr_comments_list: one coding session, named by its id
# --------------------------------------------------------------------------- #


def _session(folder: Path, title: str, sid: str = "s1"):
    return SimpleNamespace(id=sid, title=title, folder=str(folder), harness="codex", setup_json="{}")


@pytest.mark.asyncio
async def test_a_coding_sessions_check_of_another_clients_folder_is_left_out_and_counted(tmp_path, monkeypatch):
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    rec = {"line": "3 tests passed.", "at": "2:05 PM", "for_turn": "t1", "tests": "passed"}
    tool = p.registry.get("coding_reply_check")

    def newest(platform, ref, folder=c.moss, title="Kiln glaze trials"):
        return _session(folder, title), rec, {"newest_turn": "t1"}

    monkeypatch.setattr(RB, "newest_check", newest)
    with _in_larkspur(p, c):
        res = await tool.execute({"session": "s1"}, _ctx(p, c.lark))
    assert res.ok, res.error
    assert "Kiln glaze trials" not in res.output and "3 tests passed" not in res.output and "Mossgiel" not in res.output
    assert OTHER_CLIENTS in res.output and (res.data or {}).get("left_out") == 1, res.output
    # Larkspur's own session is told as before.
    monkeypatch.setattr(RB, "newest_check", lambda platform, ref: newest(platform, ref, c.lark, "Hedge plan"))
    with _in_larkspur(p, c):
        res = await tool.execute({"session": "s1"}, _ctx(p, c.lark))
    assert res.ok and "Hedge plan" in res.output and "3 tests passed." in res.output, res.output


@pytest.mark.asyncio
async def test_a_pull_requests_comments_of_another_clients_session_are_left_out_and_counted(tmp_path, monkeypatch):
    from iron_jarvis.harness import ci_fix as CI
    from iron_jarvis.harness import pr_comments as PRC
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    tool = p.registry.get("pr_comments_list")
    url = "https://github.com/example/shop/pull/7"
    monkeypatch.setattr(PRC, "listing", lambda engine, sid, pr: [])
    monkeypatch.setattr(CI, "get", lambda engine, sid: None)
    monkeypatch.setattr(RB, "pr_session", lambda platform, ctx, ref: (_session(c.moss, "Kiln glaze trials"),
                                                                       {"pr_url": url}))
    with _in_larkspur(p, c):
        res = await tool.execute({"session": "s1"}, _ctx(p, c.lark))
    assert res.ok, res.error
    assert "Kiln glaze trials" not in res.output and url not in res.output, res.output
    assert OTHER_CLIENTS in res.output and (res.data or {}).get("left_out") == 1, res.output
    monkeypatch.setattr(RB, "pr_session", lambda platform, ctx, ref: (_session(c.lark, "Hedge plan"),
                                                                       {"pr_url": url}))
    with _in_larkspur(p, c):
        res = await tool.execute({"session": "s1"}, _ctx(p, c.lark))
    assert res.ok and "Hedge plan" in res.output and url in res.output, res.output


@pytest.mark.asyncio
async def test_a_build_terminals_check_in_another_clients_folder_is_left_out_and_counted(tmp_path, monkeypatch):
    """H-36 review: ``coding_reply_check`` by TERMINAL passes the same wall:
    "any" never picks (nor names) a terminal in another client's folder."""
    from iron_jarvis.terminals import folder_check as FC
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    rows = [{"id": "term_moss1", "name": "kiln shell", "cwd": str(c.moss)}]
    views = {"term_moss1": {"state": "done", "line": "4 tests passed.", "at": "2:10 PM"},
             "term_lark1": {"state": "done", "line": "2 tests passed.", "at": "1:00 PM"}}
    monkeypatch.setattr(p, "terminals", SimpleNamespace(list=lambda: list(rows)), raising=False)
    monkeypatch.setattr(FC, "state_of", lambda tid: views.get(tid))
    monkeypatch.setattr(FC, "for_chat", lambda tid: views.get(tid))
    tool = p.registry.get("coding_reply_check")
    with _in_larkspur(p, c):
        res = await tool.execute({"terminal": "any"}, _ctx(p, c.lark))
    assert res.ok, res.error
    said = res.output or ""
    assert "kiln shell" not in said and "4 tests passed" not in said and str(c.moss) not in said, said
    assert OTHER_CLIENTS in said and (res.data or {}).get("left_out") == 1, said
    assert "terminal" not in (res.data or {}), res.data  # no door to the other client's terminal
    # With Larkspur's own terminal open too, "any" tells Larkspur's (the newer
    # Mossgiel check is never picked) and counts the other.
    rows.append({"id": "term_lark1", "name": "hedge shell", "cwd": str(c.lark)})
    with _in_larkspur(p, c):
        res = await tool.execute({"terminal": "any"}, _ctx(p, c.lark))
    assert res.ok and "hedge shell" in res.output and "2 tests passed." in res.output, res.output
    assert "kiln shell" not in res.output and "4 tests passed" not in res.output, res.output
    assert res.data["terminal"] == "term_lark1" and res.data["left_out"] == 1, res.data


# --------------------------------------------------------------------------- #
# goal_list: the standing goals and the goals from chat
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_goals_of_another_client_are_left_out_and_counted(tmp_path):
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.settings.records_history import contract_store
    from tests.test_h34_day_wall import _app

    _a, p = _app(tmp_path)
    c = _clients(p, tmp_path)
    p.intent.add_goal("Water the office plants every Monday")
    p.intent.add_goal("Keep the Mossgiel kiln log tidy")  # names the other client
    p.intent.add_goal("Keep the Larkspur hedge plan current")
    store = contract_store(p)
    assert store is not None
    with session_scope(p.engine) as db:
        db.add(ChatThreadRecord(id="chat_moss", title="Glaze orders",
                                setup_json=json.dumps({"workspace_dir": str(c.moss)})))
        db.add(ChatThreadRecord(id="chat_lark", title="Hedges",
                                setup_json=json.dumps({"workspace_dir": str(c.lark)})))
        db.commit()
    moss_contract = store.create(name="Order glaze weekly", contract_text="Order the glaze each week.",
                                 chat_thread_id="chat_moss", budget={"unlimited": True})
    told_contract = store.create(name="Trim plan", contract_text="Keep the trim plan.",
                                 chat_thread_id="chat_lark", budget={"unlimited": True})
    tool = p.registry.get("goal_list")
    with _in_larkspur(p, c):
        res = await tool.execute({}, _ctx(p, c.lark))
    assert res.ok, res.error
    assert "Water the office plants" in res.output and "Larkspur hedge plan" in res.output, res.output
    assert "Mossgiel" not in res.output and "kiln" not in res.output.lower(), res.output
    assert "Trim plan" in res.output and "Order glaze weekly" not in res.output, res.output
    ids = [x["id"] for x in (res.data or {}).get("contracts", [])]
    assert told_contract.id in ids and moss_contract.id not in ids
    assert OTHER_CLIENTS in res.output and (res.data or {}).get("left_out") == 2, res.output
    # The owner's own words naming Mossgiel in an ordinary chat tell it.
    with wall.turn_scope(wall.turn_wall(p.engine, "", "What goals do I have for Mossgiel?")):
        res = await tool.execute({}, _ctx(p, tmp_path))
    assert "Mossgiel kiln log" in res.output, res.output


# --------------------------------------------------------------------------- #
# code_list and code_carry_on: the phone's own coding work (13-a's phone rule)
# --------------------------------------------------------------------------- #


def _on_phone(platform, words: str, coro_of):
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(platform.engine))

    async def go():
        token = PC.set_asking(who)
        try:
            with phone_surface(), wall.turn_scope(wall.turn_wall(platform.engine, "", words)):
                return await coro_of()
        finally:
            PC.reset_asking(token)

    return asyncio.run(go()), who


def test_the_phones_list_tells_only_the_clients_its_message_named_and_counts_the_rest(desk, tmp_path):  # noqa: F811 — the desk fixture
    app, _poll, _fake = desk
    p = app.state.platform
    c = _clients(p, tmp_path)
    _phone_task(p.engine, str(c.moss), "sort the kiln photos")
    _phone_task(p.engine, str(c.lark), "trim the hedge plan")
    _phone_task(p.engine, str(c.plain), "tidy the shop list")
    tool = CodeListTool(p)
    out, who = _on_phone(p, "how is my coding work going for Larkspur?", lambda: tool.execute({}, None))
    assert out.ok, out.error
    assert "Mossgiel" not in out.output and "kiln" not in out.output, out.output
    assert "Larkspur" in out.output and "Odd jobs" in out.output, out.output
    assert "for clients was left out of this answer to the phone" in out.output, out.output
    assert out.data["count"] == 2 and out.data["left_out"] == 1
    # "stop 1" / "carry on 1" mean the rows it showed: two numbers, Mossgiel's not among them.
    assert len(PC.listed(who)) == 2


def test_a_list_that_shows_no_row_forgets_the_numbers_of_the_list_before_it(desk, tmp_path):  # noqa: F811 — the desk fixture
    """H-36 review: when the wall refuses every row, the sender's earlier
    list is not left live: a "stop 1" after it means nothing it showed."""
    app, _poll, _fake = desk
    p = app.state.platform
    c = _clients(p, tmp_path)
    _phone_task(p.engine, str(c.lark), "trim the hedge plan")
    tool = CodeListTool(p)
    first, who = _on_phone(p, "how is my coding work going for Larkspur?", lambda: tool.execute({}, None))
    assert first.ok and "Larkspur" in first.output and len(PC.listed(who)) == 1, first.output
    out, who = _on_phone(p, "how is my coding work going?", lambda: tool.execute({}, None))
    assert out.ok and "Larkspur" not in out.output and out.data["left_out"] == 1, out.output
    assert PC.listed(who) == [], PC.listed(who)


def test_carry_on_never_reaches_work_of_a_client_the_message_did_not_name(desk, tmp_path):  # noqa: F811 — the desk fixture
    app, _poll, _fake = desk
    p = app.state.platform
    c = _clients(p, tmp_path)
    _phone_task(p.engine, str(c.moss), "sort the kiln photos", state="done", branch="ij/kiln")
    tool = CodeCarryOnTool(p)
    # No number: the work touched last today (the only work today) is
    # Mossgiel's, which this message did not name: it is never named, and
    # nothing is asked about it.
    out, _who = _on_phone(p, "also add a test for it", lambda: tool.execute({"words": "add a test"}, None))
    assert "kiln" not in (out.output or "") + (out.error or ""), out
    assert "Mossgiel" not in (out.output or "") + (out.error or ""), out
    assert not out.ok and "left out of this answer to the phone" in out.error, out
