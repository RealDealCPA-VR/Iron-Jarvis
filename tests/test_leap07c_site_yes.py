"""Next leaps 07-c: one site's yes is the person's, said in a chat.

``jarvis_browser_site`` sets what the Jarvis browser may do on one site. A yes
asks on its own card EVERY time, by the site's name, Allow once only, and only
where the person is in front of it; the tool itself refuses an agent run (a
Jarvis browser run above all), a phone message, a coding tool and another
computer. Taking a yes back asks nothing.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.browser import jarvis_tools as JT
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn

pytestmark = [pytest.mark.usefixtures("no_network")]


@pytest.fixture
def site_tool(platform):
    tool = platform.registry.get("jarvis_browser_site")
    assert tool is not None
    yield platform, tool
    platform.jarvis_browser.backend.shutdown()


def _ctx(platform, **kw) -> ToolContext:
    return ToolContext(
        workspace=".", session_id=kw.pop("session_id", "s-site-yes"), agent_run_id="r", turn_id=CHAT_TURN,
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine, **kw,
    )


def test_a_yes_asks_every_time_by_name_and_only_where_someone_is_there(site_tool):
    """MUTATION (red): drop ``attended_only`` (or ``once_only``) from the
    card -> a schedule's run could park on it, or an earlier yes lift it."""
    platform, tool = site_tool
    card = asyncio.run(tool.spend_check({"site": "https://mail.example/inbox", "may": "act", "nobody_there": True},
                                        _ctx(platform)))
    assert card is not None and card.ask and card.once_only and card.attended_only
    assert "mail.example" in card.words and "nobody there" in card.words
    read = asyncio.run(tool.spend_check({"site": "news.example", "may": "read"}, _ctx(platform)))
    assert read is not None and read.ask and "news.example" in read.words
    # Taking it back asks nothing.
    assert asyncio.run(tool.spend_check({"site": "news.example", "may": "off"}, _ctx(platform))) is None
    assert platform.permissions.mode_for("jarvis_browser_site").value == "ask"


def test_from_a_chat_page_it_writes_the_row(site_tool):
    platform, tool = site_tool
    open_chat_turn(lambda req: True)
    try:
        res = asyncio.run(tool.execute({"site": "mail.example", "may": "act", "nobody_there": True}, _ctx(platform)))
        assert res.ok, res.error
        row = platform.jarvis_browser.sites.get("mail.example")
        assert row["access"] == "act" and row["unattended"] is True
        back = asyncio.run(tool.execute({"site": "mail.example", "may": "act", "nobody_there": False}, _ctx(platform)))
        assert back.ok and platform.jarvis_browser.sites.get("mail.example")["unattended"] is False
        off = asyncio.run(tool.execute({"site": "mail.example", "may": "off"}, _ctx(platform)))
        assert off.ok and platform.jarvis_browser.sites.get("mail.example")["access"] == "off"
    finally:
        close_chat_turn()


def test_no_run_gives_itself_a_yes(site_tool):
    """An agent run (no chat-page turn), a Jarvis browser run, a coding tool
    over the outward connection: refused, nothing written. MUTATION (red):
    drop ``_from_a_chat_page`` from the tool's gate -> the run writes it."""
    platform, tool = site_tool
    args = {"site": "mail.example", "may": "act", "nobody_there": True}
    for ctx in (_ctx(platform), _ctx(platform, jarvis_run=True), _ctx(platform, session_id="mcp:claude-code")):
        res = asyncio.run(tool.execute(args, ctx))
        assert not res.ok and res.output == JT.NOT_A_RUN, res.output
    open_chat_turn(lambda req: True)
    try:
        res = asyncio.run(tool.execute(args, _ctx(platform, jarvis_run=True)))
        assert not res.ok and res.output == JT.NOT_A_RUN
    finally:
        close_chat_turn()
    assert platform.jarvis_browser.sites.get("mail.example") is None
