"""Next leaps 07-c, review 4: a site's yes for the Jarvis browser is never
given from a paired phone.

A chat opened on the phone's page is the stream lane, so it is a chat-page
turn (``browser/tools._from_a_chat_page``) like a chat on the PC. Two doors
there could write a site's row, and a row lets work that runs with nobody
there use that site (07-c: read on a site at read or act; act on a site at
act with "may run with nobody there" on):

* ``jarvis_browser_site`` (a read, act or nobody-there yes): from the phone
  it shows no card (its spend check asks nothing) and refuses in
  ``YES_ON_PC``; nothing is written. Taking something back still works there.
* a page opened in the Jarvis browser on a site with no row ("Let the Jarvis
  browser open new.example?", whose Allow once writes the row): from the
  phone the look before the card refuses it in ``JARVIS_SITE_FROM_PHONE``,
  so no card is shown and no row written; the tool's own gate says the same
  and ``allow_jarvis_site`` writes nothing there.

The site route (``PATCH /browser/jarvis/sites/{host}``) and the replay's
allow route are refused at the phone's door already (``phone/allowed
.REFUSED`` "cards", pinned below).

The stream tests drive the REAL ``/chat/stream`` lane inside the phone's
mark (``phone/context.as_phone``), as the phone's door sets it around its
call into the app; only the model and the two browsers' far ends are
stand-ins.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.browser import jarvis_tools as JT
from iron_jarvis.browser import protocol as P
from iron_jarvis.browser import tools as T
from iron_jarvis.phone import allowed as A
from iron_jarvis.phone.context import as_phone
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn
from .test_approvals_office_v1247 import _asgi_post, _drive_stream
from .test_leap07a_review3 import NEW, SITE, _app, _body, _direct_ctx, _stream, _tool_text

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


@pytest.fixture
def site_tool(platform):
    tool = platform.registry.get("jarvis_browser_site")
    assert tool is not None
    yield platform, tool
    platform.jarvis_browser.backend.shutdown()


def _ctx(platform, **kw) -> ToolContext:
    return ToolContext(
        workspace=".", session_id=kw.pop("session_id", "s-site-phone"), agent_run_id="r", turn_id=CHAT_TURN,
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine, **kw,
    )


def _on_phone(coro_fn, fresh: bool = True):
    async def go():
        with as_phone("ph1", "Pocket", fresh):
            return await coro_fn()

    return asyncio.run(go())


# --------------------------------------------------------------------------- #
# jarvis_browser_site
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("args", [
    {"site": "mail.example", "may": "act", "nobody_there": True},
    {"site": "mail.example", "may": "act"},
    {"site": "mail.example", "may": "read"},
])
def test_a_yes_from_a_chat_on_the_phone_shows_no_card_and_writes_nothing(site_tool, args):
    """The reviewer's case: a chat-page turn inside the phone's mark (a
    fresh sign-in, which could press Allow once on a "page" card). No card
    asks, the call is refused in ``YES_ON_PC`` and no row is written.
    MUTATION (red): drop the ``_from_phone()`` branch in ``spend_check``
    -> a card asks (the write's own look is pinned by the next test but
    one)."""
    platform, tool = site_tool
    open_chat_turn(lambda req: True)
    try:
        card = _on_phone(lambda: tool.spend_check(dict(args), _ctx(platform)))
        res = _on_phone(lambda: tool.execute(dict(args), _ctx(platform)))
    finally:
        close_chat_turn()
    assert card is not None and card.ask is False, card
    assert not res.ok and res.output == JT.YES_ON_PC, res.output
    assert platform.jarvis_browser.sites.get("mail.example") is None


def test_a_yes_from_the_phone_on_a_site_that_may_read_is_refused_too(site_tool):
    """A widening of a row that exists (read -> act with nobody there) is a
    yes as well. MUTATION (red): drop the ``_from_phone()`` branch in
    ``spend_check`` -> a card asks."""
    platform, tool = site_tool
    sites = platform.jarvis_browser.sites
    sites.set_access("mail.example", "read")
    args = {"site": "mail.example", "may": "act", "nobody_there": True}
    open_chat_turn(lambda req: True)
    try:
        assert _on_phone(lambda: tool.spend_check(dict(args), _ctx(platform))).ask is False
        res = _on_phone(lambda: tool.execute(dict(args), _ctx(platform)))
    finally:
        close_chat_turn()
    assert not res.ok and res.output == JT.YES_ON_PC
    assert sites.get("mail.example")["access"] == "read" and sites.get("mail.example")["unattended"] is False


def test_the_write_refuses_the_phone_even_with_a_card_noted_for_the_call(site_tool):
    """The write judges the phone itself (one look, under the write's lock),
    not only through the card the spend check noted: a card noted for this
    call's key outside the phone's mark does not let the phone's call write.
    MUTATION (red): drop ``and not phone`` from ``may_widen`` in
    ``JarvisBrowserSiteTool.execute`` -> the row is written."""
    platform, tool = site_tool
    args = {"site": "mail.example", "may": "act", "nobody_there": True}
    open_chat_turn(lambda req: True)
    try:
        card = asyncio.run(tool.spend_check(dict(args), _ctx(platform)))
        assert card is not None and card.ask
        res = _on_phone(lambda: tool.execute(dict(args), _ctx(platform)))
    finally:
        close_chat_turn()
    assert not res.ok and res.output == JT.YES_ON_PC, res.output
    assert platform.jarvis_browser.sites.get("mail.example") is None


def test_a_take_back_from_the_phone_still_works(site_tool):
    """Taking something back asks nothing and is written from the phone's
    chat page too. MUTATION (red): refuse every call from the phone in
    ``execute`` -> YES_ON_PC."""
    platform, tool = site_tool
    sites = platform.jarvis_browser.sites
    sites.set_unattended("mail.example", True)
    open_chat_turn(lambda req: True)
    try:
        for args, want in (
            ({"site": "mail.example", "may": "act", "nobody_there": False}, ("act", False)),
            ({"site": "mail.example", "may": "read"}, ("read", False)),
            ({"site": "mail.example", "may": "off"}, ("off", False)),
        ):
            assert _on_phone(lambda a=args: tool.spend_check(dict(a), _ctx(platform))) is None
            res = _on_phone(lambda a=args: tool.execute(dict(a), _ctx(platform)))
            assert res.ok, res.output
            row = sites.get("mail.example")
            assert (row["access"], row["unattended"]) == want, row
    finally:
        close_chat_turn()


def test_the_same_yes_on_the_pc_still_writes(site_tool):
    """Not a phone: the yes asks on its card and is written (the control for
    the cases above)."""
    platform, tool = site_tool
    args = {"site": "mail.example", "may": "act", "nobody_there": True}
    open_chat_turn(lambda req: True)
    try:
        card = asyncio.run(tool.spend_check(dict(args), _ctx(platform)))
        assert card is not None and card.ask and card.once_only and card.attended_only
        res = asyncio.run(tool.execute(dict(args), _ctx(platform)))
    finally:
        close_chat_turn()
    assert res.ok, res.output
    assert platform.jarvis_browser.sites.get("mail.example")["unattended"] is True


def test_the_site_routes_are_refused_at_the_phones_door():
    """The routes for the same switch: refused from the phone (the class the
    tool now matches)."""
    for method, path in (
        ("PATCH", "/browser/jarvis/sites/{host}"),
        ("DELETE", "/browser/jarvis/sites/{host}"),
        ("POST", "/browser/jarvis/replays/{schedule}/allow"),
    ):
        got = A.refusal_for(method, path)
        assert got is not None and got.key == "cards", (method, path, got)


# --------------------------------------------------------------------------- #
# a page opened on a site with no row
# --------------------------------------------------------------------------- #


def test_the_look_before_the_card_refuses_a_new_site_from_the_phone(tmp_path):
    """MUTATION (red): drop the ``_from_a_phone()`` branch in
    ``_jarvis_open_verdict`` -> ``ask_site`` is new.example (a card would
    ask, and its Allow write the row)."""
    app, platform, host = _app(tmp_path)
    tool = platform.registry.get("browser_navigate")
    args = {"url": NEW, "browser": "jarvis"}

    async def look():
        return await T.jarvis_precheck(tool, "browser_navigate", dict(args), chat_page=True)

    try:
        on_phone = _on_phone(look)
        on_pc = asyncio.run(look())
        allowed = _on_phone(lambda: T.jarvis_precheck(
            tool, "browser_navigate", {"url": SITE, "browser": "jarvis"}, chat_page=True))
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert on_phone.ask_site == "" and on_phone.refusal == T.JARVIS_SITE_FROM_PHONE.format(host="new.example")
    assert on_pc.ask_site == "new.example" and on_pc.refusal == "", on_pc
    # A site the PC already said yes to still opens from the phone.
    assert allowed.ask_site == "" and allowed.refusal == "", allowed


def test_the_tool_refuses_a_new_site_from_the_phone_and_writes_no_row(tmp_path):
    """Through the registry with a yes for everything (no lane in front):
    the tool's own gate refuses, nothing is opened and no row written.
    MUTATION (red): as above -> the door asks, the resolver says yes and
    the row is written."""
    app, platform, host = _app(tmp_path)
    asked: list[str] = []

    def resolver(req):
        asked.append(str(req.reason))
        return True

    platform.jarvis_browser.approval_resolver = resolver
    open_chat_turn(resolver)
    ctx = _direct_ctx(platform, tmp_path, CHAT_TURN)

    async def go():
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        with as_phone("ph1", "Pocket", True):
            return await platform.registry.invoke(
                "browser_navigate", {"url": NEW, "browser": "jarvis"}, ctx, platform.permissions,
                session_allow=["browser_navigate"])

    try:
        res = asyncio.run(go())
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert not res.ok and T.JARVIS_SITE_FROM_PHONE.format(host="new.example") in str(res.output or res.error)
    assert asked == []
    assert ("goto", NEW) not in host.calls
    assert platform.jarvis_browser.sites.access_of("new.example") is None


def test_allow_jarvis_site_writes_nothing_from_the_phone(tmp_path):
    """The write behind a page card's Allow once: never from the phone, from
    the PC as before. MUTATION (red): drop the ``_from_a_phone()`` branch in
    ``_allow_jarvis_site`` -> the phone's call writes the row."""
    app, platform, host = _app(tmp_path)
    runtime = platform.jarvis_browser
    try:
        _on_phone(lambda: T.allow_jarvis_site(runtime, "phone.example"))
        asyncio.run(T.allow_jarvis_site(runtime, "pc.example"))
    finally:
        runtime.backend.shutdown()
    assert runtime.sites.access_of("phone.example") is None
    assert runtime.sites.access_of("pc.example") == "act"


# --------------------------------------------------------------------------- #
# the real stream lane, inside the phone's mark
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_chat_on_the_phones_page_shows_no_card_for_a_sites_yes(tmp_path):
    """``jarvis_browser_site`` with nobody_there, in a chat on the phone's
    page: no card at all, the model is told YES_ON_PC, nothing is written.
    MUTATION (red): drop the ``_from_phone()`` branch in ``spend_check`` ->
    a card is shown (and pressed here)."""
    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream(
        [("jarvis_browser_site", {"site": "mail.example", "may": "act", "nobody_there": True})], seen)
    cards: list[dict] = []

    async def decide(data):
        cards.append(dict(data))
        await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})

    try:
        with as_phone("ph1", "Pocket", True):
            await asyncio.wait_for(
                _drive_stream(app, _body("t-07c-r4-site", ["jarvis_browser_site"]), decide), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert cards == [], [c.get("why") for c in cards]
    assert JT.YES_ON_PC in _tool_text(seen), _tool_text(seen)
    assert platform.jarvis_browser.sites.get("mail.example") is None


@pytest.mark.asyncio
async def test_a_chat_on_the_phones_page_shows_no_card_for_a_new_site(tmp_path):
    """A page opened on a site with no row, in a chat on the phone's page: no
    "Let the Jarvis browser open new.example?" card, refused in words, no
    row, nothing opened. MUTATION (red): drop the ``_from_a_phone()`` branch
    in ``_jarvis_open_verdict`` -> the card is shown and its Allow once
    writes the row."""
    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_navigate", {"url": NEW, "browser": "jarvis"})], seen)
    cards: list[dict] = []

    async def decide(data):
        cards.append(dict(data))
        await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})

    try:
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        with as_phone("ph1", "Pocket", True):
            await asyncio.wait_for(
                _drive_stream(app, _body("t-07c-r4-new", ["browser_navigate"]), decide), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert cards == [], [c.get("why") for c in cards]
    assert T.JARVIS_SITE_FROM_PHONE.format(host="new.example") in _tool_text(seen), _tool_text(seen)
    assert platform.jarvis_browser.sites.access_of("new.example") is None
    assert ("goto", NEW) not in host.calls
