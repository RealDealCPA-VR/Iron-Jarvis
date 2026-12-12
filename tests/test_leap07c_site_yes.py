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


def _asks_nothing(card) -> bool:
    """H-19: a take-back's verdict asks nothing (``ask`` False). None is "no
    opinion", which let the tool's ask tier show an ordinary card in a chat
    (tests/test_h19_jarvis_words.py drives that through the lane)."""
    return card is not None and card.ask is False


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
    assert _asks_nothing(asyncio.run(tool.spend_check({"site": "news.example", "may": "off"}, _ctx(platform))))
    assert platform.permissions.mode_for("jarvis_browser_site").value == "ask"


def test_from_a_chat_page_it_writes_the_row(site_tool):
    """The yes is written after its own card (the spend check, which every
    lane runs before the call)."""
    platform, tool = site_tool
    open_chat_turn(lambda req: True)
    try:
        yes = {"site": "mail.example", "may": "act", "nobody_there": True}
        assert asyncio.run(tool.spend_check(yes, _ctx(platform))) is not None
        res = asyncio.run(tool.execute(yes, _ctx(platform)))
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


# --------------------------------------------------------------------------- #
# 07-c review: taking something back is not a yes
# --------------------------------------------------------------------------- #


def test_a_take_back_asks_nothing_and_works_from_other_work(site_tool):
    """"stop letting the Jarvis browser run on mail.example with nobody there",
    said on the phone (no chat-page turn): no card, and it is written.
    MUTATION (red): treat every 'act' as a yes in ``JarvisSites.widens`` (or
    refuse anything but a chat page in ``execute``) -> a card, then
    NOT_A_RUN."""
    platform, tool = site_tool
    sites = platform.jarvis_browser.sites
    sites.set_unattended("mail.example", True)
    ctx = _ctx(platform)  # no chat-page turn is open
    back = {"site": "mail.example", "may": "act", "nobody_there": False}
    assert _asks_nothing(asyncio.run(tool.spend_check(back, ctx)))
    res = asyncio.run(tool.execute(back, ctx))
    assert res.ok, res.output
    assert sites.get("mail.example") == {**sites.get("mail.example"), "access": "act", "unattended": False}
    # Narrower still: read only, then off. No card, written.
    for may in ("read", "off"):
        args = {"site": "mail.example", "may": may}
        assert _asks_nothing(asyncio.run(tool.spend_check(args, ctx)))
        assert asyncio.run(tool.execute(args, ctx)).ok
        assert sites.get("mail.example")["access"] == may


def test_the_card_says_what_the_row_will_be(site_tool):
    """'act' on a site that may already run with nobody there changes
    nothing and asks nothing; 'act' on a read-only site asks "(each action
    asks)"; nobody_there true asks with those words. MUTATION (red): build
    the card from the arguments alone (drop the row's look) -> 'act' on the
    row at act + nobody there shows a card."""
    platform, tool = site_tool
    sites = platform.jarvis_browser.sites
    ctx = _ctx(platform)
    sites.set_unattended("a.example", True)
    assert _asks_nothing(asyncio.run(tool.spend_check({"site": "a.example", "may": "act"}, ctx)))
    open_chat_turn(lambda req: True)
    try:
        res = asyncio.run(tool.execute({"site": "a.example", "may": "act"}, _ctx(platform)))
    finally:
        close_chat_turn()
    assert res.ok and sites.get("a.example")["unattended"] is True
    assert "with nobody there" in res.output and "each action asks" not in res.output
    sites.set_access("b.example", "read")
    card = asyncio.run(tool.spend_check({"site": "b.example", "may": "act"}, ctx))
    assert card is not None and card.words.endswith("(each action asks)"), card
    sites.set_access("c.example", "act")
    card = asyncio.run(tool.spend_check({"site": "c.example", "may": "act", "nobody_there": True}, ctx))
    assert card is not None and "with nobody there" in card.words


def test_a_take_back_that_became_a_yes_is_judged_at_the_write(site_tool):
    """The look and the write are one step (``JarvisSites.change``): 'read'
    judged with no card on a site that could act; its row is forgotten
    before the write; from other work the write is now a yes and is refused,
    nothing written. MUTATION (red): pass ``may_widen=True`` -> the row is
    made."""
    platform, tool = site_tool
    sites = platform.jarvis_browser.sites
    sites.set_access("mail.example", "act")
    ctx = _ctx(platform)
    args = {"site": "mail.example", "may": "read"}
    assert _asks_nothing(asyncio.run(tool.spend_check(args, ctx)))
    sites.delete("mail.example")
    res = asyncio.run(tool.execute(args, ctx))
    assert not res.ok and res.output == JT.NOT_A_RUN
    assert sites.get("mail.example") is None


def test_a_take_back_that_became_a_yes_in_a_chat_is_still_refused(site_tool):
    """The reviewer's case: in a chat, "only let it read mail.example" on a
    site at act shows no card; the row is forgotten before the write, so
    'read' is now a yes. The chat page alone never writes it: only a call
    whose own card named that row does. MUTATION (red): pass ``card=after``
    whatever the spend check saw (or drop ``card is None`` in
    ``JarvisSites.change``) -> a read row is written with no card."""
    platform, tool = site_tool
    sites = platform.jarvis_browser.sites
    sites.set_access("mail.example", "act")
    args = {"site": "mail.example", "may": "read"}
    open_chat_turn(lambda req: True)
    try:
        assert _asks_nothing(asyncio.run(tool.spend_check(args, _ctx(platform))))
        sites.delete("mail.example")
        res = asyncio.run(tool.execute(args, _ctx(platform)))
    finally:
        close_chat_turn()
    # Review 3: said in this chat, so it says the row changed (not where a
    # yes is given). MUTATION (red): map every PermissionError to NOT_A_RUN.
    assert not res.ok and res.output == JT.SITE_CHANGED.format(host="mail.example"), res.output
    assert sites.get("mail.example") is None


def test_a_yes_with_no_card_of_its_own_is_refused(site_tool):
    """A chat-page call whose own spend check never ran writes no yes, and a
    card shown in another chat does not cover it. MUTATION (red): drop
    ``card is None`` in ``JarvisSites.change`` -> the first call writes."""
    platform, tool = site_tool
    sites = platform.jarvis_browser.sites
    yes = {"site": "x.example", "may": "act", "nobody_there": True}
    open_chat_turn(lambda req: True)
    try:
        no_card = asyncio.run(tool.execute(yes, _ctx(platform)))
        assert not no_card.ok and no_card.output == JT.NOT_A_RUN
        assert asyncio.run(tool.spend_check(yes, _ctx(platform, thread_id="another-chat"))) is not None
        other = asyncio.run(tool.execute(yes, _ctx(platform, thread_id="this-chat")))
        assert not other.ok and other.output == JT.NOT_A_RUN
    finally:
        close_chat_turn()
    assert sites.get("x.example") is None
