"""H-38 part B: adding an extension its company hosts (Notion, Linear, Sentry)
asks first in EVERY approval setting, "Don't ask" included.

45-c's card said "Nothing is added until you press Allow once", but its
verdict was marked ``dont_ask_skips``: under "Don't ask" the lanes dropped
it (``tools/base.spend_checks_for``), so the extension was added and its
sign-in registration with the company's own sign-in server started with no
card. That registration cannot be put back from here, and the owner's rule
is that what cannot be put back still asks: a hosted add's card is kept in
every posture now. Any other address keeps 45-c's verdict (dropped under
"Don't ask", as before; its sign-in opens only on the user's press).

Proved through the helper both chat lanes and the agent runtime call
(``spend_checks_for``) and through the real stream lane (``/chat/stream``)
under "Don't ask". Everything reaches 45-a's FAKE sign-in server in the test
process; nothing reaches a real company.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from iron_jarvis.connectors import catalog
from iron_jarvis.core.events import EventBus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.settings import records_tools as RT
from iron_jarvis.tools.base import spend_checks_for
from tests.test_fourth_review_card_reason_v1533 import _app, _body, _cards_for
from tests.test_next_leaps_45a_sign_in import _ctx, _fresh, client, fake  # noqa: F401 — fixtures by name
from tests.test_next_leaps_45c_chat_add import NOTION_CARD, notion  # noqa: F401 — fixture by name

#: Every posture a turn may carry (``chat_turn.APPROVAL_MODES``) and none.
POSTURES = ("", "always_ask", "approve_for_me", "accept_edits", "auto", "yolo")


def _checks(client, args: dict, mode: str) -> dict:
    reg = client.app.state.platform.registry
    call = SimpleNamespace(name="mcp_server_add", arguments=dict(args), id="c1")
    return asyncio.run(spend_checks_for(reg, [call], _ctx(EventBus()), approval_mode=mode))


@pytest.mark.parametrize("mode", POSTURES)
def test_adding_a_hosted_extension_keeps_its_card_in_every_posture(client, fake, notion, mode):  # noqa: F811
    got = _checks(client, {"address": "notion"}, mode)
    assert len(got) == 1, (mode, got)
    card = next(iter(got.values()))
    assert card.ask is True and card.once_only is True, (mode, card)
    assert card.dont_ask_skips is False and card.auto_skips is not True, (mode, card)
    assert NOTION_CARD in card.words, card.words
    # Nothing was added and nothing reached the sign-in server before Allow.
    assert not client.app.state.platform.config.mcp_servers
    assert fake.registrations == [], fake.registrations


def test_an_ordinary_address_still_follows_dont_ask(client, fake):  # noqa: F811
    """Anti-overreach: an address that is no hosted entry keeps 45-c's
    verdict: a card in every posture but "Don't ask" (its sign-in, if any,
    starts only when the user presses it)."""
    args = {"address": f"{fake.base}/mcp", "name": "lookup"}
    assert _checks(client, args, "approve_for_me"), "the ordinary card"
    assert _checks(client, args, "yolo") == {}, "Don't ask drops it, as before"


@pytest.mark.asyncio
async def test_dont_ask_in_the_real_stream_lane_shows_the_hosted_adds_card_and_deny_adds_nothing(
        tmp_path, fake, notion):  # noqa: F811
    app = _app(tmp_path, [("mcp_server_add", {"address": "notion"})])
    cards = await _cards_for(app, _body("add Notion", ["mcp_server_add"], mode="yolo"))
    assert [c.get("tool") or c.get("name") for c in cards] == ["mcp_server_add"], cards
    assert NOTION_CARD in str(cards[0]), cards[0]
    assert not app.state.platform.config.mcp_servers
    assert fake.registrations == [] and fake.authorize_seen == [], (fake.registrations, fake.authorize_seen)


@pytest.mark.parametrize("address", [
    "https://mcp.notion.com.evil.example/mcp",
    "https://evil.example/mcp.notion.com",
    "https://evil.example/mcp.notion.com/mcp",
    "https://mcp.notion.com@evil.example/mcp",
])
def test_a_lookalike_of_a_hosted_address_is_not_the_hosted_entry(address):
    """The 45-c validator's pin (``catalog.hosted_entry``): only the exact
    address, an id or a name is the hosted entry; a host that merely starts
    with, or a path that holds, the company's address is not."""
    assert catalog.hosted_entry(address) is None, address
    assert catalog.hosted_entry("https://mcp.notion.com/mcp") is not None


def test_a_lookalike_address_is_never_carded_as_the_company(tmp_path):
    """Through the tool's own plan: the lookalike is an ordinary address (its
    card never says it is hosted by Notion)."""
    app = create_app(str(tmp_path))
    plan = RT.Plan(app.state.platform, {"address": "https://mcp.notion.com.evil.example/mcp", "name": "x"})
    assert getattr(plan, "hosted", None) is None, plan.hosted
    assert "hosted by Notion" not in (plan.preview() if not plan.problem else plan.problem)
