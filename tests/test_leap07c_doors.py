"""Next leaps 07-c: a rule and a goal can use the Jarvis browser too.

The schedule's door is pinned in ``test_leap07c_free_browsing.py``; here the
other two. Only the one word ("jarvis") is kept; it is refused while the
Jarvis browser is off, and a rule's run (or a goal's try) then carries the
run's own option, so its agent holds the browser tools bound to the Jarvis
browser. A record without the word changes nothing.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from sqlmodel import select

from iron_jarvis.browser import unattended as U
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.scheduling.knobs import session_options
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.triggers import starts

from .test_leap07c_free_browsing import _scripted

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]


@pytest.fixture
def app_platform(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.jarvis_browser_access = "interactive"
    yield app, p
    p.jarvis_browser.backend.shutdown()


def _ctx(p) -> ToolContext:
    return ToolContext(workspace=".", session_id="s-doors", agent_run_id="r", config=p.config,
                       event_bus=p.event_bus, engine=p.engine)


def test_a_rule_keeps_the_word_and_refuses_it_while_the_browser_is_off(app_platform):
    """MUTATION (red): drop ``browser=browser`` from ``reflex_create``'s
    ``reflex.add`` -> the rule forgets it."""
    _app, p = app_platform
    tool = p.registry.get("reflex_create")
    args = {"name": "Inbox look", "source": "webhook", "match": "inbox-look", "action": "session",
            "task_template": "Look at my inbox", "browser": "jarvis", "rehearse_first": False}
    res = asyncio.run(tool.execute(dict(args), _ctx(p)))
    assert res.ok, res.error
    (rule,) = [r for r in p.reflex.list() if r.name == "Inbox look"]
    assert rule.browser == "jarvis"
    bad = asyncio.run(tool.execute({**args, "name": "x", "browser": "yours"}, _ctx(p)))
    assert not bad.ok and bad.error == U.NOT_A_BROWSER
    p.config.jarvis_browser_access = "off"
    off = asyncio.run(tool.execute({**args, "name": "y"}, _ctx(p)))
    assert not off.ok and off.error == U.OFF_REFUSAL
    assert [r.name for r in p.reflex.list()] == ["Inbox look"]


def _fire(app, p, slug: str) -> SessionRow:
    async def go():
        out = await starts.hub_for(app.state.reflex_router).signal("webhook", fields={"slug": slug, "body": "x"})
        assert out and out[0]["ok"], out
        sid = out[0]["session_id"]
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            with session_scope(p.engine) as db:
                row = db.get(SessionRow, sid)
                if row is not None and row.finished_at is not None:
                    db.expunge(row)
                    return row
            await asyncio.sleep(0.05)
        raise AssertionError("the rule's run did not finish")

    return asyncio.run(go())


def test_a_rules_run_holds_the_jarvis_browser_tools(app_platform):
    """MUTATION (red): drop the 07-c block in ``reflex/router._run_session``
    -> the run carries no option and holds no page tool."""
    app, p = app_platform
    p.reflex.add(name="Look", source="webhook", match="look", action="session",
                 task_template="Look at my inbox", agent_name="builder", browser="jarvis")
    p.reflex.add(name="Plain", source="webhook", match="plain", action="session",
                 task_template="Say hello", agent_name="builder")
    turns: list = []
    p.router.stream = _scripted([], turns)
    with_word = _fire(app, p, "look")
    without = _fire(app, p, "plain")
    assert session_options(with_word).get(U.RUN_OPTION) is True
    assert U.RUN_OPTION not in session_options(without)
    assert "browser_click" in turns[0] and "browser_read_page" in turns[0]
    assert "browser_click" not in turns[1]


def test_a_goal_keeps_the_word_and_each_try_carries_it(app_platform):
    """MUTATION (red): drop the 07-c block in ``GoalEngine._try_options``
    -> a try carries no option."""
    _app, p = app_platform
    tool = p.registry.get("goal_start")
    args = {"text": "Keep my inbox at zero", "budget": 1, "browser": "jarvis", "rehearse_first": False}
    res = asyncio.run(tool.execute(dict(args), _ctx(p)))
    assert res.ok, res.error
    from iron_jarvis.goals.models import GoalContractRecord

    with session_scope(p.engine) as db:
        (goal,) = list(db.exec(select(GoalContractRecord)))
        db.expunge(goal)
    assert goal.browser == "jarvis"
    opts = p.goal_engine._try_options(goal)
    assert opts["options"][U.RUN_OPTION] is True
    plain = goal.model_copy(update={"browser": ""})
    assert U.RUN_OPTION not in (p.goal_engine._try_options(plain).get("options") or {})
    p.config.jarvis_browser_access = "off"
    off = asyncio.run(tool.execute({**args, "text": "Another"}, _ctx(p)))
    assert not off.ok and off.error == U.OFF_REFUSAL
