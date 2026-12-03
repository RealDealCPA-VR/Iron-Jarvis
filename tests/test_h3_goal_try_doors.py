"""H-3 (fix 2): a goal's list is worked only by the goal's own tries.

A goal's list is shared by all its tries, and only a try the GOAL starts
(``GoalEngine.run_iteration``) checks the goal's budget before it starts,
reads the list AS IT IS NOW, runs one at a time and counts what it spends on
the goal. Three doors on a try's run page worked that list outside it, each
keeping the try's origin ``goal:<id>``: Continue (``POST /sessions/{id}/
continue``, the restart Continue too), Run again (``/rerun``, a clone of the
old task with its OLD list block) and "Re-run the N failed items" (``/worklist
/reset-failed``, then a Continue). None passed the budget check and none was
counted: a goal paused at its budget could still be worked, uncounted.

The rule, one for every door that STARTS a run: they are NOT offered for a
goal's try, and a client that asks anyway is refused with
``GOAL_TRY_DOORS_WORDS`` (409), before anything is written: no session, no
spend, nothing on the list changed, no event (nothing new reaches the bell).
The goal's next try takes the list up.

H-3 review 3: a goal's FAILED items are still opened again from a try's page,
but that press starts nothing: on a goal's own list (the goal active, paused
or tripped) ``/worklist/reset-failed`` only puts them back among still to do
(``GoalEngine.open_failed_again``, no Continue after it), so the goal's next
try, inside its budget check, is told them in its list read NOW. A
rehearsal's copy, a deleted goal's set-aside list and a finished goal's list
are refused. Before this, a goal's failed item stayed failed for good: each
try is told only how many failed, and ``worklist_next`` hands out items still
to do only.

Pinned through the REAL routes and the REAL refusing layer
(``Orchestrator.rerun_session`` / ``continue_session``, the reset route, the
goal's own budget check), with a goal paused at its budget by the real goal
check, an active goal, a stopped one and a deleted one; every other run keeps
its doors. No real model is called (a stand-in that records what it is told).
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.goal_list import (
    GOAL_TRY_DOORS_WORDS,
    LIST_TITLE,
    GoalTryDoorClosed,
    failed_items_door,
)
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.adapters.mock import MockLLMAdapter
from iron_jarvis.worklist.models import DONE, FAILED, PENDING
from iron_jarvis.worklist.store import own_goal_of_board, rehearsal_goal_board, removed_goal_board

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


class _Told(MockLLMAdapter):
    provider = "mock"
    model = "mock-1"

    def __init__(self) -> None:
        super().__init__([])
        self.calls = 0

    async def complete(self, *, system, messages, tools, **_kw):  # type: ignore[override]
        self.calls += 1
        return LLMResponse(text="Asked the suppliers.", finish_reason="stop",
                           usage={"input_tokens": 900, "output_tokens": 60})


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    told = _Told()
    p.providers.register("mock", lambda model=None: told)
    seen: list[str] = []
    publish = p.event_bus.publish

    async def spy(type_, payload=None, *a, **kw):
        seen.append(str(type_))
        return await publish(type_, payload, *a, **kw)

    p.event_bus.publish = spy  # type: ignore[method-assign]
    yield app, p, told, seen
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _goal_with_a_try(app, p, *, dollars: float = 1.0) -> tuple[dict, str]:
    client = TestClient(app)
    r = client.post("/goals", json={
        "name": "quotes", "contract_text": "Chase every supplier quote.", "budget": {"max_dollars": dollars},
    })
    assert r.status_code == 200, r.text
    goal = r.json()["goal"]
    board = p.worklist.board_for_goal(goal["id"])
    p.worklist.add(board, [("supplier A", ""), ("supplier B", ""), ("supplier C", "")])
    p.worklist.finish(board, "supplier B", status=FAILED, note="no reply")
    p.worklist.finish(board, "supplier C", status=DONE)
    result = asyncio.run(p.goal_engine.run_iteration(goal["id"]))
    assert result.get("session_id"), result
    return goal, result["session_id"]


def _told_to_do(p, sid: str) -> str:
    """The items a try's task names as still to do (its list block, as the
    model is told it)."""
    with session_scope(p.engine) as db:
        task = db.get(SessionRow, sid).task
    at = task.find(LIST_TITLE)
    assert at >= 0, task
    return task[at:]


def _finished(p, sid: str) -> None:
    from iron_jarvis.core.models import SessionStatus

    with session_scope(p.engine) as db:
        row = db.get(SessionRow, sid)
        row.status = SessionStatus.COMPLETED
        db.add(row)
        db.commit()


def _sessions(p) -> list[str]:
    with session_scope(p.engine) as db:
        return [s.id for s in db.exec(select(SessionRow))]


def _knock_on_the_run_doors(client, sid: str) -> list:
    """Every door that STARTS a run from a try's page."""
    return [
        client.post(f"/sessions/{sid}/rerun?wait=false"),
        client.post(f"/sessions/{sid}/continue", json={"message": "Keep going.", "wait": False}),
        # The restart Continue (the bell's, the Overview's, the run page's).
        client.post(f"/sessions/{sid}/continue", json={
            "message": "Continue where you left off.", "wait": False, "resume": True,
        }),
    ]


def _knock_on_every_door(client, sid: str) -> list:
    return [*_knock_on_the_run_doors(client, sid), client.post(f"/sessions/{sid}/worklist/reset-failed", json={})]


def _list(p, goal_id: str) -> dict:
    return {r.key: r.status for r in p.worklist.items(p.worklist.board_for_goal(goal_id))}


def _all_refused_and_nothing_changed(p, goal_id: str, answers, before: dict) -> None:
    for r in answers:
        assert r.status_code == 409, (r.request.url, r.status_code, r.text)
        assert r.json()["detail"] == GOAL_TRY_DOORS_WORDS, r.text
    # Nothing was written: no new run, the list as it was, the spend as it was.
    assert _sessions(p) == before["sessions"]
    rows = {r.key: r.status for r in p.worklist.items(p.worklist.board_for_goal(goal_id))}
    assert rows == before["list"], rows
    live = p.goal_engine.store.get(goal_id)
    if live is not None:
        assert live.decoded_spent() == before["spent"]
        assert live.state == before["state"]


def _before(p, goal_id: str) -> dict:
    live = p.goal_engine.store.get(goal_id)
    return {
        "sessions": _sessions(p),
        "list": {r.key: r.status for r in p.worklist.items(p.worklist.board_for_goal(goal_id))},
        "spent": live.decoded_spent() if live is not None else None,
        "state": live.state if live is not None else None,
    }


def test_a_goal_paused_at_its_budget_is_never_worked_through_a_tries_doors(desk):
    app, p, told, seen = desk
    client = TestClient(app)
    goal, sid = _goal_with_a_try(app, p, dollars=1.0)
    # The goal reaches its budget, and the REAL goal check pauses it there.
    p.goal_engine.store.add_spend(goal["id"], dollars=1.0, iterations=0, session_id="")
    ran = client.post(f"/goals/{goal['id']}/run").json()
    assert ran.get("budget_reached") is True and ran["reason"].startswith("Budget reached:"), ran
    paused = p.goal_engine.store.get(goal["id"])
    assert paused.state == "paused" and paused.paused_for_budget()
    rang = seen.count("goal.budget_reached")
    assert rang == 1
    calls = told.calls
    before = _before(p, goal["id"])
    del seen[:]

    answers = _knock_on_the_run_doors(client, sid)

    _all_refused_and_nothing_changed(p, goal["id"], answers, before)
    # Nothing reached the model, and no event at all (nothing new in the bell).
    assert told.calls == calls
    assert seen == [], seen
    assert before["list"]["supplier B"] == FAILED

    # H-3 review 3: its failed item is OPENED again, and nothing starts.
    board = p.worklist.board_for_goal(goal["id"])
    assert client.get(f"/worklist/{sid}").json()["failed_door"] == "open_again"
    r = client.post(f"/sessions/{sid}/worklist/reset-failed", json={})
    assert r.status_code == 200 and r.json() == {"reset": 1, "board_id": board}, r.text
    assert _list(p, goal["id"]) == {**before["list"], "supplier B": PENDING}
    assert p.worklist.get(board, "supplier B").note == "no reply"  # why it failed, kept
    assert _sessions(p) == before["sessions"]
    still = p.goal_engine.store.get(goal["id"])
    assert still.decoded_spent() == before["spent"] and still.paused_for_budget()
    assert told.calls == calls and seen == [], seen

    # The goal's own check still holds its next try at the budget: no run.
    held = client.post(f"/goals/{goal['id']}/run").json()
    assert held.get("budget_reached") is True and not held.get("session_id"), held
    assert _sessions(p) == before["sessions"] and told.calls == calls

    # Add budget: the goal's next try is told the item, its list read NOW,
    # and what it spends is counted on the goal.
    assert client.patch(f"/goals/{goal['id']}", json={"budget": {"max_dollars": 5}}).status_code == 200
    nxt = client.post(f"/goals/{goal['id']}/run").json()
    assert nxt.get("session_id") and nxt["session_id"] not in before["sessions"], nxt
    block = _told_to_do(p, nxt["session_id"])
    assert "supplier B" in block and "supplier A" in block and "supplier C" not in block, block
    assert "could not be done" not in block, block  # none failed now
    after = p.goal_engine.store.get(goal["id"]).decoded_spent()
    assert after["iterations"] == before["spent"]["iterations"] + 1, after


def test_an_active_goals_try_is_refused_the_same_way(desk):
    """One rule, whatever the goal's state: an active goal's try is worked
    only by the goal's next try too (Run now, or its schedule)."""
    app, p, told, seen = desk
    client = TestClient(app)
    goal, sid = _goal_with_a_try(app, p, dollars=5.0)
    assert p.goal_engine.store.get(goal["id"]).state == "active"
    before = _before(p, goal["id"])
    del seen[:]
    _all_refused_and_nothing_changed(p, goal["id"], _knock_on_the_run_doors(client, sid), before)
    assert seen == []
    # Its failed item opened again: no run, no event; the list as it is now.
    r = client.post(f"/sessions/{sid}/worklist/reset-failed", json={})
    assert r.status_code == 200 and r.json()["reset"] == 1, r.text
    assert _sessions(p) == before["sessions"] and seen == []
    assert p.goal_engine.store.get(goal["id"]).decoded_spent() == before["spent"]
    # The goal's own door takes it up: a NEW try, told the item it reopened.
    nxt = client.post(f"/goals/{goal['id']}/run").json()
    assert nxt.get("session_id") and nxt["session_id"] != sid, nxt
    assert "supplier B" in _told_to_do(p, nxt["session_id"])


def test_a_goal_whose_failed_item_is_not_opened_again_never_names_it(desk):
    """The reviewer's probe, kept as the control: without the press, a goal's
    failed item is only COUNTED to its later tries, never named, and stays
    failed (``worklist_next`` hands out items still to do only)."""
    app, p, told, seen = desk
    client = TestClient(app)
    goal, sid = _goal_with_a_try(app, p, dollars=5.0)
    nxt = client.post(f"/goals/{goal['id']}/run").json()
    block = _told_to_do(p, nxt["session_id"])
    assert "supplier B" not in block and "1 could not be done" in block, block
    assert _list(p, goal["id"])["supplier B"] == FAILED


def test_a_helper_under_a_try_opens_the_goals_list_again_and_starts_nothing(desk):
    app, p, told, seen = desk
    client = TestClient(app)
    goal, sid = _goal_with_a_try(app, p, dollars=5.0)
    # A helper's run under the try: its board is the GOAL's list.
    with session_scope(p.engine) as db:
        parent_run = db.exec(select(AgentRun).where(AgentRun.session_id == sid)).first()
        helper = SessionRow(task="Ask supplier B again.", origin="job:mission-member")
        db.add(helper)
        db.flush()
        db.add(AgentRun(session_id=helper.id, parent_id=parent_run.id))
        db.commit()
        helper_id = helper.id
    before = _before(p, goal["id"])
    assert client.get(f"/worklist/{helper_id}").json()["failed_door"] == "open_again"
    r = client.post(f"/sessions/{helper_id}/worklist/reset-failed", json={})
    assert r.status_code == 200 and r.json()["reset"] == 1, r.text
    assert _list(p, goal["id"]) == {**before["list"], "supplier B": PENDING}
    assert _sessions(p) == before["sessions"]


def test_a_finished_goals_list_is_not_opened_again(desk):
    """A stopped goal has no try to come until it is reopened on Autonomy:
    no press on its try's page, and the door is refused, nothing changed."""
    app, p, told, seen = desk
    client = TestClient(app)
    goal, sid = _goal_with_a_try(app, p, dollars=5.0)
    assert client.post(f"/goals/{goal['id']}/stop").status_code == 200
    assert p.goal_engine.store.get(goal["id"]).state == "stopped"
    before = _before(p, goal["id"])
    del seen[:]
    assert client.get(f"/worklist/{sid}").json()["failed_door"] == ""
    _all_refused_and_nothing_changed(p, goal["id"], _knock_on_every_door(client, sid), before)
    assert seen == []


def test_a_deleted_goals_try_is_refused_every_door(desk):
    app, p, told, seen = desk
    client = TestClient(app)
    goal, sid = _goal_with_a_try(app, p, dollars=5.0)
    assert client.delete(f"/goals/{goal['id']}").status_code == 200
    before = {**_before(p, goal["id"]), "spent": None, "state": None}
    set_aside = {r.key: r.status for r in p.worklist.items(removed_goal_board(goal["id"]))}
    assert set_aside["supplier B"] == FAILED
    assert client.get(f"/worklist/{sid}").json()["failed_door"] == ""
    _all_refused_and_nothing_changed(p, goal["id"], _knock_on_every_door(client, sid), before)
    # Its set-aside list (what the delete's Undo brings back) is untouched.
    assert {r.key: r.status for r in p.worklist.items(removed_goal_board(goal["id"]))} == set_aside


def test_a_rehearsals_copy_of_the_list_is_not_opened_again(desk):
    import json

    app, p, told, seen = desk
    client = TestClient(app)
    goal, sid = _goal_with_a_try(app, p, dollars=5.0)
    copy = rehearsal_goal_board(goal["id"], "reh_1")
    p.worklist.copy_board(p.worklist.board_for_goal(goal["id"]), copy)
    with session_scope(p.engine) as db:
        rehearsal = SessionRow(task="Chase every supplier quote.", origin=f"goal:{goal['id']}",
                               options_json=json.dumps({"rehearsal_id": "reh_1"}))
        db.add(rehearsal)
        db.commit()
        rid = rehearsal.id
    _finished(p, rid)
    assert client.get(f"/worklist/{rid}").json()["board_id"] == copy
    assert client.get(f"/worklist/{rid}").json()["failed_door"] == ""
    r = client.post(f"/sessions/{rid}/worklist/reset-failed", json={})
    assert r.status_code == 409 and r.json()["detail"] == GOAL_TRY_DOORS_WORDS, r.text
    assert p.worklist.get(copy, "supplier B").status == FAILED
    assert _list(p, goal["id"])["supplier B"] == FAILED


def test_which_press_a_lists_failed_items_get():
    assert failed_items_door("job:abc") == "rerun"
    assert failed_items_door("session_1@c:/work") == "rerun"
    for state in ("active", "paused", "tripped"):
        assert failed_items_door("goal:goal_1", state) == "open_again"
    for state in ("satisfied", "failed", "stopped", None, ""):
        assert failed_items_door("goal:goal_1", state) == ""
    for board in (removed_goal_board("goal_1"), rehearsal_goal_board("goal_1", "r1"), "goal:"):
        assert own_goal_of_board(board) == ""
        assert failed_items_door(board, "active") == ""
    assert own_goal_of_board("goal:goal_1") == "goal_1"


def test_every_other_run_keeps_its_doors(desk):
    """The rule is a goal's try's alone: any other run is run again and
    continued exactly as before (the refusing layer, called directly)."""
    app, p, told, seen = desk
    orch = p.goal_engine.orch
    for origin in (None, "chat", "project:p1", "schedule:nightly"):
        made = asyncio.run(orch.create_session("Rename the scans", origin=origin))
        _finished(p, made.id)
        again = asyncio.run(orch.rerun_session(made.id))
        more = asyncio.run(orch.continue_session(made.id, "and the receipts"))
        assert again.id != made.id and again.task == "Rename the scans" and again.origin == origin
        assert more.task.startswith("and the receipts") and more.origin == origin
    goal_try = asyncio.run(orch.create_session("x", origin="goal:goal_x"))
    _finished(p, goal_try.id)
    for door in (lambda: orch.rerun_session(goal_try.id), lambda: orch.continue_session(goal_try.id, "y")):
        with pytest.raises(GoalTryDoorClosed) as caught:
            asyncio.run(door())
        assert str(caught.value) == GOAL_TRY_DOORS_WORDS
    # A run whose list is not a goal's keeps "Re-run the failed items".
    client = TestClient(app)
    plain = asyncio.run(orch.create_session("Rename the scans", origin="user"))
    board = p.worklist.board_for_root(plain.id)
    p.worklist.add(board, [("scan-1.pdf", "")])
    p.worklist.finish(board, "scan-1.pdf", status=FAILED, note="locked")
    r = client.post(f"/sessions/{plain.id}/worklist/reset-failed", json={})
    assert r.status_code == 200 and r.json()["reset"] == 1, r.text
    assert p.worklist.get(board, "scan-1.pdf").status == PENDING
