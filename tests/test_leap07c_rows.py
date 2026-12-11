"""Next leaps 07-c review: a rule's and a goal's use of the Jarvis browser,
turned off from its row (and back on: the row's Undo).

``POST /reflex/rules/{id}/browser`` and ``POST /goals/{id}/browser``:
``""`` turns it off, ``"jarvis"`` back on (refused while the Jarvis browser is
off, and for a rule that does not start a session). The rule's next run and
the goal's next try read it. The rows carry ``browser`` so the page can say
"Uses the Jarvis browser with nobody there".
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.browser import unattended as U
from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon.app import create_app
from iron_jarvis.tools.base import ToolContext

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]


@pytest.fixture()
def desk(tmp_path):
    c = TestClient(create_app(str(tmp_path / "home")))
    p = c.app.state.platform
    p.config.jarvis_browser_access = "interactive"
    yield c, p
    try:
        p.jarvis_browser.backend.shutdown()
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def test_a_rule_turned_off_and_back_on_from_its_row(desk):
    """MUTATION (red): make ``ReflexStore.set_browser`` write nothing -> the
    rule still uses it."""
    c, p = desk
    rule = p.reflex.add(name="Look", source="webhook", match="look", action="session",
                        task_template="Look at my inbox", browser="jarvis")
    listed = c.get("/reflex/rules").json()["rules"]
    assert [r["browser"] for r in listed if r["id"] == rule.id] == ["jarvis"]
    off = c.post(f"/reflex/rules/{rule.id}/browser", json={"browser": ""})
    assert off.status_code == 200, off.text
    assert off.json()["browser"] == "" and p.reflex.get(rule.id).browser == ""
    back = c.post(f"/reflex/rules/{rule.id}/browser", json={"browser": "jarvis"})
    assert back.status_code == 200 and p.reflex.get(rule.id).browser == "jarvis"
    # Back on is refused while the Jarvis browser is off; off still works.
    c.post(f"/reflex/rules/{rule.id}/browser", json={"browser": ""})
    p.config.jarvis_browser_access = "off"
    refused = c.post(f"/reflex/rules/{rule.id}/browser", json={"browser": "jarvis"})
    assert refused.status_code == 400 and refused.json()["detail"] == U.OFF_REFUSAL
    assert p.reflex.get(rule.id).browser == ""
    assert c.post(f"/reflex/rules/{rule.id}/browser", json={"browser": "yours"}).status_code == 400
    assert c.post("/reflex/rules/nope/browser", json={"browser": ""}).status_code == 404


def test_only_a_rule_that_starts_a_session_can_use_it(desk):
    c, p = desk
    rule = p.reflex.add(name="Note", source="webhook", match="note", action="notify", target="x")
    res = c.post(f"/reflex/rules/{rule.id}/browser", json={"browser": "jarvis"})
    assert res.status_code == 400, res.text
    # The store's own fixed sentence (07-c review: never a caught
    # exception's text, ``test_north_star_plain_failures_v1506``).
    from iron_jarvis.reflex.store import ONLY_A_SESSION

    assert res.json()["detail"] == ONLY_A_SESSION
    assert p.reflex.get(rule.id).browser == ""


def test_a_goal_turned_off_and_back_on_from_its_row(desk):
    """MUTATION (red): drop ``browser`` from ``goal_view`` -> the row cannot
    tell; make ``GoalStore.set_browser`` write nothing -> the next try still
    uses it."""
    c, p = desk
    ctx = ToolContext(workspace=".", session_id="s-rows", agent_run_id="r", config=p.config,
                      event_bus=p.event_bus, engine=p.engine)
    res = asyncio.run(p.registry.get("goal_start").execute(
        {"text": "Keep my inbox at zero", "budget": 1, "browser": "jarvis", "rehearse_first": False}, ctx))
    assert res.ok, res.error
    from iron_jarvis.goals.models import GoalContractRecord

    with session_scope(p.engine) as db:
        (goal,) = list(db.exec(select(GoalContractRecord)))
        gid = goal.id
    listed = c.get("/goals").json()["goals"]
    assert [g["browser"] for g in listed if g["id"] == gid] == ["jarvis"]
    off = c.post(f"/goals/{gid}/browser", json={"browser": ""})
    assert off.status_code == 200, off.text
    assert off.json()["goal"]["browser"] == ""
    record = p.goal_engine.store.get(gid)
    assert U.RUN_OPTION not in (p.goal_engine._try_options(record).get("options") or {})
    back = c.post(f"/goals/{gid}/browser", json={"browser": "jarvis"})
    assert back.status_code == 200 and back.json()["goal"]["browser"] == "jarvis"
    assert p.goal_engine._try_options(p.goal_engine.store.get(gid))["options"][U.RUN_OPTION] is True
    p.config.jarvis_browser_access = "off"
    c.post(f"/goals/{gid}/browser", json={"browser": ""})
    refused = c.post(f"/goals/{gid}/browser", json={"browser": "jarvis"})
    assert refused.status_code == 400 and refused.json()["detail"] == U.OFF_REFUSAL
