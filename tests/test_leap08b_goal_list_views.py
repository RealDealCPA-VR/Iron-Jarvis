"""Leap 08-b: where a goal's lasting list is seen, asked for and taken back.

Through the real daemon (``create_app``): ``GET /goals`` and ``GET
/goals/{id}``, ``DELETE /goals/{id}`` and ``POST /undo/{id}``, and the real
``goal_list`` tool chat answers with. No model is called. Pinned:

* every serialized goal carries its list's counts (``worklist.summary`` and
  the words "1 done, 1 doing, 1 still to do"); the detail adds the items by
  kind (doing, still to do, failed, the newest done), bounded;
* deleting a goal CLEARS its list by MOVING it aside (never deleting it),
  and the delete's Undo brings it back as it was and says so; when the list
  cannot be brought back the Undo says so plainly, never claims it;
* a goal deleted while a try ran: what the try added after the delete is set
  aside too, so the deleted goal's list stays clear; a Continue of a deleted
  goal's try works the set-aside list, never the goal's own;
* chat's ``goal_list`` says a goal's list and its next items, and a Local
  only goal's item names stay out of a chat that is not Local only.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.core.models import SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.models import GoalContractRecord
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.worklist.models import DONE, FAILED, PENDING
from iron_jarvis.worklist.store import removed_goal_board

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

CARD = {"name": "quotes", "contract_text": "Chase every supplier quote.", "budget": {"max_dollars": 5}}


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    yield app, p
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _made(client) -> dict:
    r = client.post("/goals", json=CARD)
    assert r.status_code == 200, r.text
    return r.json()["goal"]


def _seed(p, goal_id: str) -> str:
    """A list as two tries left it: one done, one being worked on, one
    still to do, one that could not be done."""
    store = p.worklist
    board = store.board_for_goal(goal_id)
    store.add(board, [("supplier A", "Acme"), ("supplier B", ""), ("supplier C", ""), ("supplier D", "")])
    store.finish(board, "supplier A", status=DONE, note="quote in")
    store.finish(board, "supplier D", status=FAILED, note="no reply")
    store.claim(board, "run_x", 1)  # supplier B
    return board


def test_every_goal_carries_its_lists_counts_and_the_detail_its_items(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    # A goal with nothing on its list yet says nothing of one.
    assert goal["worklist"]["summary"]["total"] == 0 and goal["worklist"]["words"] == ""
    _seed(p, goal["id"])

    (listed,) = client.get("/goals").json()["goals"]
    wl = listed["worklist"]
    assert wl["words"] == "1 done, 1 doing, 1 still to do, 1 failed"
    assert (wl["summary"]["done"], wl["summary"]["doing"], wl["summary"]["pending"]) == (1, 1, 1)
    assert "items" not in wl  # the list route carries the counts only

    detail = client.get(f"/goals/{goal['id']}").json()["goal"]["worklist"]
    items = detail["items"]
    assert [i["key"] for i in items["doing"]] == ["supplier B"]
    assert [i["key"] for i in items["pending"]] == ["supplier C"]
    assert [(i["key"], i["note"]) for i in items["failed"]] == [("supplier D", "no reply")]
    assert [(i["key"], i["label"]) for i in items["done"]] == [("supplier A", "Acme")]


def test_deleting_a_goal_clears_its_list_and_undo_brings_it_back(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    board = _seed(p, goal["id"])

    gone = client.delete(f"/goals/{goal['id']}")
    assert gone.status_code == 200, gone.text
    # The page is told the list went with the goal (its count, never items).
    assert gone.json()["list_items"] == 4
    # The list is cleared: MOVED aside for the Undo, never deleted.
    assert p.worklist.summary(board)["total"] == 0
    assert p.worklist.summary(removed_goal_board(goal["id"]))["total"] == 4

    undo = client.post(f"/undo/{gone.json()['action_id']}")
    assert undo.status_code == 200, undo.text
    assert "and its list (4 items)" in undo.json()["output"], undo.json()
    back = {r.key: r.status for r in p.worklist.items(board)}
    # As it was, but the item a stopped try held is back among those to do.
    assert back == {"supplier A": DONE, "supplier B": PENDING, "supplier C": PENDING, "supplier D": FAILED}
    assert p.worklist.summary(removed_goal_board(goal["id"]))["total"] == 0
    assert client.get(f"/goals/{goal['id']}").json()["goal"]["worklist"]["summary"]["total"] == 4


def test_chat_says_the_list_goes_with_a_deleted_goal(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    _seed(p, goal["id"])
    res = asyncio.run(p.registry.get("goal_delete").execute({"goal": goal["id"]}, None))
    assert res.ok, res.error
    assert "with its list (4 items)" in res.output and "Undo brings it back" in res.output, res.output
    assert p.worklist.summary(removed_goal_board(goal["id"]))["total"] == 4
    # A goal with nothing on its list says nothing of one.
    other = _made(client)
    res = asyncio.run(p.registry.get("goal_delete").execute({"goal": other["id"]}, None))
    assert res.ok and "its list" not in res.output, res.output
    assert "list_items" not in client.delete(f"/goals/{_made(client)['id']}").json()


def test_an_undo_that_cannot_bring_the_list_back_says_so(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    _seed(p, goal["id"])
    gone = client.delete(f"/goals/{goal['id']}")
    # The set-aside list is lost meanwhile (a restored backup, a hand edit).
    p.worklist.clear(removed_goal_board(goal["id"]))

    undo = client.post(f"/undo/{gone.json()['action_id']}")
    assert undo.status_code == 200, undo.text
    out = undo.json()["output"]
    assert "its list could not be brought back" in out, out
    assert "and its list (" not in out


def test_a_goal_deleted_while_its_try_ran_keeps_its_list_clear(desk, monkeypatch):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    eng = p.goal_engine
    board = p.worklist.board_for_goal(goal["id"])

    async def try_that_outlives_the_delete(session):
        # The goal is deleted while this try runs; the try still adds what
        # it found, through the real tool, and one more row lands on the
        # goal's board itself (a call that resolved its board just before
        # the delete).
        p.worklist.add(board, [("found before the delete", "")])
        await asyncio.to_thread(eng.delete_goal, goal["id"])
        ctx = ToolContext(
            workspace=Path(session.workspace_path or "."), session_id=session.id,
            agent_run_id="run_late", config=p.config, event_bus=p.event_bus, engine=p.engine,
        )
        res = await p.registry.get("worklist_add").execute({"items": ["found after the delete"]}, ctx)
        assert res.ok, res.error
        p.worklist.add(board, [("resolved just before the delete", "")])
        session.status = SessionStatus.COMPLETED
        return session

    monkeypatch.setattr(eng, "_run_session", try_that_outlives_the_delete)
    asyncio.run(eng.run_iteration(goal["id"]))
    # The deleted goal's list stays clear...
    assert p.worklist.summary(board)["total"] == 0
    # ...and everything the try did waits, set aside, for the delete's Undo.
    aside = {r.key for r in p.worklist.items(removed_goal_board(goal["id"]))}
    assert aside == {"found before the delete", "found after the delete", "resolved just before the delete"}


def test_a_continue_of_a_deleted_goals_try_never_refills_its_list(desk):
    """A run with a deleted goal's origin (a follow-up made from one of its
    tries before H-3: since H-3 the doors refuse a Continue or a Run again of
    a goal's try, tests/test_h3_goal_try_doors, so this row is inserted by
    hand) sends its work to the set-aside list the delete's Undo brings back,
    never to the deleted goal's own list."""
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    board = p.worklist.board_for_goal(goal["id"])
    assert client.delete(f"/goals/{goal['id']}").status_code == 200
    with session_scope(p.engine) as db:
        cont = SessionRow(task="Continue the quotes.", origin=f"goal:{goal['id']}")
        db.add(cont)
        db.commit()
        cont_id = cont.id
    ctx = ToolContext(
        workspace=Path("."), session_id=cont_id, agent_run_id="run_cont",
        config=p.config, event_bus=p.event_bus, engine=p.engine,
    )
    res = asyncio.run(p.registry.get("worklist_add").execute({"items": ["supplier Z"]}, ctx))
    assert res.ok, res.error
    assert p.worklist.summary(board)["total"] == 0
    assert p.worklist.get(removed_goal_board(goal["id"]), "supplier Z") is not None


def _goal_list(p) -> str:
    res = asyncio.run(p.registry.get("goal_list").execute({}, None))
    assert res.ok, res.error
    return res.output


def test_goal_list_in_chat_says_the_list_and_its_next_items(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    _seed(p, goal["id"])
    (line,) = [ln for ln in _goal_list(p).splitlines() if goal["id"] in ln]
    # Chat can say which items failed, and why (the note a try left), the
    # same items the goal's card lists under Failed.
    assert (
        "its list: 1 done, 1 doing, 1 still to do, 1 failed "
        "(doing: “supplier B”, next: “supplier C”, failed: “supplier D” (no reply))"
    ) in line, line
    assert "supplier A" not in line  # a done item is neither


def test_goal_list_in_chat_names_at_most_three_failed_items_each_clipped(desk, monkeypatch):
    from datetime import datetime, timedelta, timezone

    from iron_jarvis.goals import goal_list
    from iron_jarvis.worklist import store as store_mod

    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    store = p.worklist
    board = store.board_for_goal(goal["id"])
    # The items failed one after another, in the order P, Q, R, S (a clock
    # that steps a second at each stamp, never a sleep).
    ticks = iter(range(1000))
    start = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(store_mod, "utcnow", lambda: start + timedelta(seconds=next(ticks)))
    store.add(board, [(f"supplier {c}", "") for c in "PQRS"])
    long_note = "no reply " + "z" * 400
    for c in "PQRS":
        store.finish(board, f"supplier {c}", status=FAILED, note=long_note if c == "S" else "")
    row = goal_list.list_row(store, goal["id"], names=True)
    # The newest failures first: the items the goal's card lists first under
    # Failed (GET /goals/{id}), never the oldest three.
    assert [f["name"] for f in row["list_failed"]] == ["supplier S", "supplier R", "supplier Q"]
    card = client.get(f"/goals/{goal['id']}").json()["goal"]["worklist"]["items"]["failed"]
    assert [f["name"] for f in row["list_failed"]] == [i["key"] for i in card[: goal_list.NEXT_ITEMS]]
    note = row["list_failed"][0]["note"]
    assert note.startswith("no reply") and len(note) <= goal_list.NEXT_NOTE_CHARS
    # A Local only goal read from a chat that is not: no names, no notes.
    assert goal_list.list_row(store, goal["id"], names=False)["list_failed"] == []
    (line,) = [ln for ln in _goal_list(p).splitlines() if goal["id"] in ln]
    assert "failed: “supplier S” (no reply" in line and "“supplier Q”" in line, line
    assert "supplier P" not in line  # counted, not named


def test_a_local_only_goals_items_stay_out_of_a_chat_that_is_not_local_only(desk):
    app, p = desk
    client = TestClient(app)
    goal = _made(client)
    with session_scope(p.engine) as db:
        row = db.get(GoalContractRecord, goal["id"])
        row.local_only = True
        db.add(row)
        db.commit()
    _seed(p, goal["id"])
    (line,) = [ln for ln in _goal_list(p).splitlines() if goal["id"] in ln]
    # The counts say how far it is; the items' names (and notes) stay home.
    assert "its list: 1 done, 1 doing, 1 still to do, 1 failed" in line, line
    assert "supplier" not in line and "no reply" not in line
