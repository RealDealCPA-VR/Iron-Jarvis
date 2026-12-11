"""Next leaps 07-c review: the Handbook's own lead example, a schedule asked
for in chat, reaches the Jarvis browser.

``schedule_create`` is driven through the REAL registry and permission engine
(as a chat reply calls it), with ``browser: "jarvis"`` and no replay; its
schedule is kept, then fired through the real scheduler, and its agent holds
the browser tools bound to the Jarvis browser and reads a site it may read.
Its words tell the model about it.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.browser import unattended as U
from iron_jarvis.scheduling.knobs import session_options
from iron_jarvis.tools import rehearse_first as RF
from iron_jarvis.tools.base import ToolContext

from .test_leap07c_free_browsing import INBOX, _call, jarvis, ledger, run  # noqa: F401

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]


def _invoke(platform, args):
    ctx = ToolContext(workspace=".", session_id="s-chat", agent_run_id="r", config=platform.config,
                      event_bus=platform.event_bus, engine=platform.engine)
    return asyncio.run(platform.registry.invoke("schedule_create", dict(args), ctx, platform.permissions))


def test_its_words_tell_the_model_about_the_jarvis_browser(jarvis):
    platform, _host = jarvis
    tool = platform.registry.get("schedule_create")
    assert "`browser` \"jarvis\" (no replay)" in tool.description
    assert tool.input_schema["properties"]["browser"]["enum"] == ["jarvis"]


def test_a_schedule_made_in_chat_uses_the_jarvis_browser(jarvis):
    """MUTATION (red): drop the ``payload["browser"] = ...`` line in
    ``schedule_create`` -> the run holds no page tool and is not a Jarvis
    browser run."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_access("mail.example", "read")
    res = _invoke(platform, {"name": "morning-mail", "cron": "0 7 * * *",
                             "task": "Look at my inbox on mail.example and tell me what is new",
                             "browser": "jarvis"})
    assert res.ok, res.error
    rec = platform.scheduler.get("morning-mail")
    assert rec is not None and rec.decoded_payload().get("browser") == "jarvis", rec.payload_json
    went = asyncio.run(RF.go_live(platform, "schedule", str(rec.id)))
    assert went.get("ok"), went
    turns: list = []
    row = run(platform, "morning-mail", [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
    ], turns)
    assert session_options(row).get(U.RUN_OPTION) is True
    assert "browser_navigate" in turns[0]
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [("browser_navigate", True), ("browser_read_page", True)], [
        (r.tool, r.ok, r.output[:160]) for r in rows
    ]
    assert "Signed in as Sam" in rows[1].output
    assert row.outcome == "completed", row.outcome


def test_the_word_is_refused_while_the_jarvis_browser_is_off_and_off_a_task(jarvis):
    platform, _host = jarvis
    platform.config.jarvis_browser_access = "off"
    res = _invoke(platform, {"name": "x", "cron": "0 7 * * *", "task": "t", "browser": "jarvis"})
    assert not res.ok and U.OFF_REFUSAL in str(res.error), res.error
    platform.config.jarvis_browser_access = "interactive"
    res = _invoke(platform, {"name": "y", "cron": "0 7 * * *", "kind": "event",
                             "payload": {"type": "x"}, "browser": "jarvis"})
    assert not res.ok
    assert platform.scheduler.get("x") is None and platform.scheduler.get("y") is None
