"""Leap 06-c (R4.19, D-06.1): what Jarvis makes in chat is rehearsed first.

Done when: a rule made in chat cannot act on a real signal until it is kept,
and its row says so. This file pins the FIRST half, through the real daemon
(``create_app``), the registry (ledger and Undo journal) and the real stores:

* ``reflex_create``, ``schedule_create`` and ``goal_start`` make a record
  that waits (``rehearse_next`` for a rule or a schedule, ``rehearse_first``
  for a goal) unless the user said not to (``rehearse_first: false``);
* the card carries "Ready to rehearse" (Rehearse, Keep it without
  rehearsing, Undo), and the list rows say what each one waits for;
* a model cannot make one live by writing ``mode`` into a payload;
* a goal that waits starts no try, and its schedule's door cannot run it
  (only the person's own Run now, a rehearsal or Keep it can);
* Keep it without rehearsing (chat, with Undo, and the page's route) makes
  it live; its Undo puts it back waiting;
* editing a rule's task clears ``rehearsed_at`` and its row says
  "Changed since rehearsal".
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session, SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_turn import config_cards_from_result
from iron_jarvis.tools import rehearse_first as RF
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

RULE = {
    "name": "Release notes",
    "source": "webhook",
    "match": "release-done",
    "action": "session",
    "task_template": "Write the release notes from {body}",
}
GOAL = "keep chasing the suppliers until every quote is in"


def _ctx(p, ws) -> ToolContext:
    return ToolContext(
        workspace=ws, session_id="session_l06c", agent_run_id="run_l06c", config=p.config,
        event_bus=p.event_bus, engine=p.engine, turn_id="turn-l06c", thread_id="",
    )


async def _invoke(p, ws, name: str, args: dict):
    """As a chat turn runs it once the user approved its card."""
    return await p.registry.invoke(name, args, _ctx(p, ws), p.permissions, session_allow=[name])


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    ws = tmp_path / "work"
    ws.mkdir()
    yield app, p, ws
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _completing_run(p):
    async def run_session(session_id, **kw):
        with session_scope(p.engine) as db:
            row = db.get(Session, session_id)
            row.status = SessionStatus.COMPLETED
            row.summary = "Chased two suppliers."
            db.add(row)
            db.commit()
            db.refresh(row)
            db.expunge(row)
        return row

    return run_session


def _first_tries(p, monkeypatch) -> list:
    tasks: list = []
    real = p.orchestrator.spawn_managed

    def spy(key, coro):
        task = real(key, coro)
        if str(key).startswith("goal-start:") and task is not None:
            tasks.append(task)
        return task

    monkeypatch.setattr(p.orchestrator, "spawn_managed", spy)
    return tasks


def _goal_sessions(p, goal_id):
    with session_scope(p.engine) as db:
        return list(db.exec(select(Session).where(Session.origin == f"goal:{goal_id}")))


# --------------------------------------------------------------------------- #
# A rule
# --------------------------------------------------------------------------- #


async def test_a_rule_made_in_chat_waits_and_its_card_and_row_say_ready_to_rehearse(desk):
    app, p, ws = desk
    res = await _invoke(p, ws, "reflex_create", dict(RULE))
    assert res.ok, res.error
    rule = p.reflex.get(res.data["id"])
    assert rule.mode == RF.NEXT
    assert res.data["mode"] == RF.NEXT
    assert "Ready to rehearse" in res.output
    cards = config_cards_from_result("reflex_create", res)
    change = [c for c in cards if c.get("kind") == "change"][0]
    assert change["rehearse"] == {
        "kind": "rule", "id": rule.id, "name": "Release notes", "mode": RF.NEXT,
        "title": "Ready to rehearse", "words": RF.NEXT_WORDS,
    }
    with TestClient(app) as c:
        row = [r for r in c.get("/reflex/rules").json()["rules"] if r["id"] == rule.id][0]
    assert row["rehearse"] == {"mode": RF.NEXT, "words": RF.NEXT_WORDS, "changed": False}


async def test_a_rule_the_user_said_to_make_live_is_live_and_its_card_has_no_rehearse(desk):
    app, p, ws = desk
    res = await _invoke(p, ws, "reflex_create", {**RULE, "rehearse_first": False})
    assert res.ok, res.error
    assert p.reflex.get(res.data["id"]).mode == RF.LIVE
    change = [c for c in config_cards_from_result("reflex_create", res) if c.get("kind") == "change"][0]
    assert "rehearse" not in change
    assert "Ready to rehearse" not in res.output


async def test_a_rule_that_starts_a_workflow_cannot_be_rehearsed_so_it_never_waits_for_one(desk):
    app, p, ws = desk
    from iron_jarvis.workflows.store import WorkflowStore

    WorkflowStore(p.engine).save("Tidy", [{"kind": "notify", "message": "done"}])
    res = await _invoke(p, ws, "reflex_create", {**RULE, "action": "workflow", "target": "Tidy",
                                                  "task_template": ""})
    assert res.ok, res.error
    assert p.reflex.get(res.data["id"]).mode == RF.LIVE


async def test_keep_it_without_rehearsing_from_chat_makes_it_live_and_undo_puts_it_back(desk):
    app, p, ws = desk
    made = await _invoke(p, ws, "reflex_create", dict(RULE))
    rid = made.data["id"]
    kept = await _invoke(p, ws, "reflex_update", {"rule": rid, "keep_without_rehearsing": True})
    assert kept.ok, kept.error
    assert p.reflex.get(rid).mode == RF.LIVE
    card = [c for c in config_cards_from_result("reflex_update", kept) if c.get("kind") == "change"][0]
    assert card["old"] == "Ready to rehearse" and card["new"] == "Runs for real"
    # A second press says it already runs for real; nothing changes.
    again = await _invoke(p, ws, "reflex_update", {"rule": rid, "keep_without_rehearsing": True})
    assert not again.ok and "already runs for real" in again.error
    # Undo: it waits again.
    with TestClient(app) as c:
        action = c.get(f"/config/changes/{card['change_id']}").json()["action_id"]
        r = c.post(f"/undo/{action}")
        assert r.status_code == 200, r.text
    assert p.reflex.get(rid).mode == RF.NEXT


async def test_keep_without_rehearsing_takes_no_other_change(desk):
    app, p, ws = desk
    made = await _invoke(p, ws, "reflex_create", dict(RULE))
    res = await _invoke(p, ws, "reflex_update", {"rule": made.data["id"], "keep_without_rehearsing": True,
                                                 "task_template": "Something else"})
    assert not res.ok
    assert p.reflex.get(made.data["id"]).mode == RF.NEXT


async def test_editing_a_kept_rules_task_clears_rehearsed_at_and_its_row_says_changed(desk):
    app, p, ws = desk
    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.tools.rehearsal_store import RehearsalRecord

    made = await _invoke(p, ws, "reflex_create", {**RULE, "rehearse_first": False})
    rid = made.data["id"]
    from iron_jarvis.reflex.models import ReflexRule

    # As Keep it on its rehearsal leaves it: a kept rehearsal and the stamp.
    with session_scope(p.engine) as db:
        db.add(RehearsalRecord(subject_kind="rule", subject_id=rid, subject_name="Release notes",
                               status="ready", kept_at=utcnow()))
        r = db.get(ReflexRule, rid)
        r.rehearsed_at = utcnow()
        db.add(r)
        db.commit()
    with TestClient(app) as c:
        row = [r for r in c.get("/reflex/rules").json()["rules"] if r["id"] == rid][0]
        assert row["rehearse"]["changed"] is False
        # The name is not what it does: no change.
        p.reflex.update(rid, name="Release notes (team)")
        row = [r for r in c.get("/reflex/rules").json()["rules"] if r["id"] == rid][0]
        assert row["rehearse"]["changed"] is False
        p.reflex.update(rid, task_template="Write shorter release notes from {body}")
        row = [r for r in c.get("/reflex/rules").json()["rules"] if r["id"] == rid][0]
    assert row["rehearse"]["changed"] is True
    assert p.reflex.get(rid).rehearsed_at is None


# --------------------------------------------------------------------------- #
# A schedule
# --------------------------------------------------------------------------- #


async def test_a_schedule_made_in_chat_waits_and_a_model_cannot_write_its_mode(desk):
    app, p, ws = desk
    res = await _invoke(p, ws, "schedule_create", {
        "name": "Morning list", "cron": "0 8 * * *", "task": "Pull together the list of open orders",
        "payload": {"mode": "live"},
    })
    assert res.ok, res.error
    rec = p.scheduler.get("Morning list")
    assert json.loads(rec.payload_json)["mode"] == RF.NEXT
    change = [c for c in config_cards_from_result("schedule_create", res) if c.get("kind") == "change"][0]
    assert change["rehearse"]["title"] == "Ready to rehearse" and change["rehearse"]["kind"] == "schedule"
    # An edit's payload cannot make it live either (the stored mode is kept).
    upd = await _invoke(p, ws, "schedule_update", {"name": "Morning list",
                                                    "payload": {"task": "Pull the open orders", "mode": "live"}})
    assert upd.ok, upd.error
    assert json.loads(p.scheduler.get("Morning list").payload_json)["mode"] == RF.NEXT
    with TestClient(app) as c:
        row = [r for r in c.get("/schedules").json()["schedules"] if r["name"] == "Morning list"][0]
    assert row["rehearse"]["mode"] == RF.NEXT and row["rehearse"]["words"] == RF.NEXT_WORDS


async def test_a_schedule_the_user_said_to_make_live_has_no_mode(desk):
    app, p, ws = desk
    res = await _invoke(p, ws, "schedule_create", {
        "name": "Evening list", "cron": "0 18 * * *", "task": "List the open orders",
        "rehearse_first": False, "payload": {"mode": "rehearse_first"},
    })
    assert res.ok, res.error
    assert "mode" not in json.loads(p.scheduler.get("Evening list").payload_json)
    # An edit's payload cannot change how it runs either way.
    upd = await _invoke(p, ws, "schedule_update", {"name": "Evening list",
                                                    "payload": {"task": "List the open orders", "mode": "rehearse_next"}})
    assert upd.ok, upd.error
    assert "mode" not in json.loads(p.scheduler.get("Evening list").payload_json)


async def test_the_page_route_keeps_it_without_rehearsing(desk):
    app, p, ws = desk
    res = await _invoke(p, ws, "schedule_create", {
        "name": "Weekly list", "cron": "0 8 * * 1", "task": "List the open orders"})
    sid = p.scheduler.get("Weekly list").id
    with TestClient(app) as c:
        r = c.post("/rehearsals/live", json={"kind": "schedule", "id": sid})
        assert r.status_code == 200, r.text
        assert r.json()["mode"] == "live"
        again = c.post("/rehearsals/live", json={"kind": "schedule", "id": sid})
        assert again.status_code == 409
        bad = c.post("/rehearsals/live", json={"kind": "workflow", "id": sid})
        assert bad.status_code == 400
    assert RF.mode_of("schedule", p.scheduler.get("Weekly list")) == RF.LIVE


# --------------------------------------------------------------------------- #
# A goal
# --------------------------------------------------------------------------- #


async def test_a_goal_made_in_chat_waits_starts_no_try_and_its_schedule_cannot_run_it(desk, monkeypatch):
    app, p, ws = desk
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    res = await _invoke(p, ws, "goal_start", {"text": GOAL})
    assert res.ok, res.error
    goal = p.goal_engine.store.get(res.data["goal_id"])
    assert goal.mode == RF.FIRST
    assert tries == [] and _goal_sessions(p, goal.id) == []
    assert "Ready to rehearse" in res.output and "first try was asked to start" not in res.output
    change = [c for c in config_cards_from_result("goal_start", res) if c.get("kind") == "change"][0]
    assert change["rehearse"]["kind"] == "goal" and change["rehearse"]["words"] == RF.GOAL_FIRST_WORDS
    # Its schedule's door (and any other unattended one) is refused quietly.
    refused = await p.goal_engine.run_iteration(goal.id)
    assert refused["ok"] is False and refused["quiet"] is True and refused["waiting"] is True
    assert _goal_sessions(p, goal.id) == []
    with TestClient(app) as c:
        row = [g for g in c.get("/goals").json()["goals"] if g["id"] == goal.id][0]
    assert row["rehearse"]["mode"] == RF.FIRST and row["mode"] == RF.FIRST
    # The person's own Run now still runs it.
    ran = await p.goal_engine.run_iteration(goal.id, by_person=True)
    assert ran.get("session_id"), ran
    assert len(_goal_sessions(p, goal.id)) == 1


async def test_keeping_a_waiting_goal_starts_its_first_try_and_undo_puts_it_back(desk, monkeypatch):
    app, p, ws = desk
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    res = await _invoke(p, ws, "goal_start", {"text": GOAL})
    gid = res.data["goal_id"]
    kept = await _invoke(p, ws, "goal_update", {"goal": gid, "keep_without_rehearsing": True})
    assert kept.ok, kept.error
    assert p.goal_engine.store.get(gid).mode == RF.LIVE
    assert len(tries) == 1
    await asyncio.wait_for(tries[0], 30)
    assert len(_goal_sessions(p, gid)) == 1
    # From now on its schedule's door runs it.
    second = await p.goal_engine.run_iteration(gid)
    assert second.get("session_id"), second
    card = [c for c in config_cards_from_result("goal_update", kept) if c.get("kind") == "change"][0]
    with TestClient(app) as c:
        action = c.get(f"/config/changes/{card['change_id']}").json()["action_id"]
        r = c.post(f"/undo/{action}")
        assert r.status_code == 200, r.text
    assert p.goal_engine.store.get(gid).mode == RF.FIRST


async def test_a_goal_the_user_said_to_start_now_starts_its_first_try(desk, monkeypatch):
    app, p, ws = desk
    tries = _first_tries(p, monkeypatch)
    monkeypatch.setattr(p.orchestrator, "run_session", _completing_run(p))
    res = await _invoke(p, ws, "goal_start", {"text": GOAL, "rehearse_first": False})
    assert res.ok, res.error
    assert p.goal_engine.store.get(res.data["goal_id"]).mode == RF.LIVE
    assert len(tries) == 1
    await asyncio.wait_for(tries[0], 30)


def test_a_mode_nobody_knows_waits_and_every_older_row_is_live():
    assert RF.norm(None) == RF.LIVE and RF.norm("") == RF.LIVE and RF.norm("live") == RF.LIVE
    assert RF.norm("rehearse_next") == RF.NEXT
    assert RF.norm("junk") == RF.FIRST and RF.norm("rehearse_first") == RF.FIRST


def test_a_rule_or_schedule_made_on_its_own_page_is_the_persons_and_runs_for_real(desk):
    app, p, ws = desk
    with TestClient(app) as c:
        r = c.post("/reflex/rules", json={"name": "Page rule", "source": "webhook", "match": "page-made",
                                          "action": "session", "task_template": "Say hello"})
        assert r.status_code == 200, r.text
        s = c.post("/schedules", json={"name": "Page schedule", "cron": "0 9 * * *", "kind": "task",
                                       "payload": {"task": "Say hello"}})
        assert s.status_code in (200, 201), s.text
    rule = [x for x in p.reflex.list() if x.name == "Page rule"][0]
    assert RF.mode_of("rule", rule) == RF.LIVE
    assert RF.mode_of("schedule", p.scheduler.get("Page schedule")) == RF.LIVE
