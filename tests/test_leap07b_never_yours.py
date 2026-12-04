"""Next leaps 07-b: a recorded task run with nobody there can never reach Your
browser.

* The schedule's knob takes "jarvis" only: "yours" is refused at add time.
* A planted schedule naming Your browser is refused at its run, before
  anything is opened, and Your browser's transport is never called.
* ``browser_replay`` refuses a call that names Your browser, and any call
  that does not come from a schedule's run (a chat, an agent run).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from iron_jarvis.browser import replay as RP
from iron_jarvis.scheduling.checks import ScheduleRefused, check_payload
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_replay import NAME, SCHEDULE, setup


@pytest.fixture
def jarvis(platform, monkeypatch):
    calls: list = []

    async def yours(*a, **kw):
        calls.append(a)
        raise AssertionError("Your browser was reached")

    monkeypatch.setattr(platform.browser.backend, "command", yours)
    yield platform, calls
    platform.jarvis_browser.backend.shutdown()


def test_the_knob_takes_the_jarvis_browser_only(jarvis):
    platform, calls = jarvis
    setup(platform, allow=False)
    with pytest.raises(ScheduleRefused) as err:
        check_payload(platform, "s", "task", {"task": "x", "browser": "yours", "replay": NAME})
    assert "never in Your browser" in err.value.detail


def test_a_planted_schedule_naming_your_browser_is_refused_at_its_run(jarvis):
    platform, calls = jarvis
    host = setup(platform)
    task = platform.scheduler.get(SCHEDULE)
    payload = {**task.decoded_payload(), "browser": "yours"}
    status, words, _row = asyncio.run(RP.fire(platform, SCHEDULE, payload))
    assert status == RP.FAILED and words == RP.NEVER_YOURS
    assert calls == [] and host.calls == []


def test_the_tool_refuses_your_browser_and_any_door_but_a_schedules(jarvis, tmp_path):
    platform, calls = jarvis
    host = setup(platform)
    from iron_jarvis.browser import recording as R

    rec = R.load_recording(platform, NAME)
    args = RP.replay_args(rec.name, rec.sha)

    def ctx(session: str, cannot_ask: bool) -> ToolContext:
        return ToolContext(
            workspace=tmp_path, session_id=session, agent_run_id="r", cannot_ask=cannot_ask,
            config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
        )

    async def go(a, c):
        return await platform.registry.invoke(
            RP.REPLAY_TOOL, a, c, platform.permissions, session_allow=[RP.REPLAY_TOOL],
        )

    yours = asyncio.run(go({**args, "browser": "yours"}, ctx(RP.SESSION_PREFIX + "x", True)))
    assert not yours.ok and RP.NEVER_YOURS in (yours.error or "")
    chat = asyncio.run(go(args, ctx("chat", False)))
    assert not chat.ok and RP.NOT_FROM_HERE in (chat.error or "")
    agent = asyncio.run(go(args, ctx("session_abc", True)))
    assert not agent.ok and RP.NOT_FROM_HERE in (agent.error or "")
    assert calls == [] and host.calls == []
    # Nothing it kept names a value: its ledger row holds the name and hash only.
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation

    with session_scope(platform.engine) as db:
        rows = db.exec(select(ToolInvocation).where(ToolInvocation.tool == RP.REPLAY_TOOL)).all()
        assert rows and all(set(json.loads(r.args_json)) <= {"skill", "steps", "browser"} for r in rows)
