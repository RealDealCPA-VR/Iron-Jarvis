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


def _asks_nothing(card) -> bool:
    """H-19: a take-back's verdict asks nothing (``ask`` False), never None."""
    return card is not None and card.ask is False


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
            assert _asks_nothing(_on_phone(lambda a=args: tool.spend_check(dict(a), _ctx(platform))))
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


# --------------------------------------------------------------------------- #
# review 5: a chat started on the PC whose card is answered on the phone
# --------------------------------------------------------------------------- #
#
# The turn is the PC's (driven OUTSIDE the phone's mark); only the press on
# its card is made inside ``as_phone`` (a fresh sign-in, which may answer a
# card that always asks). Both cards that give a site a yes carry the kind
# ``KIND``: the phone's Allow is refused at the card route
# (and at ``ChatApprovals.resolve``) in ``A.CARD_PC_ONLY``, its Deny still
# answers. If that refusal is ever lost, the call its card let through runs
# marked as answered away (``phone/context.answered_away``) and writes no
# yes (the second group of tests, with ``card_waits`` stood down).


async def _post(app, path: str, payload: dict) -> tuple[int, dict]:
    import json

    from .test_approvals_office_v1247 import _scope

    body = json.dumps(payload).encode()
    sent = {"done": False}

    async def receive():
        if not sent["done"]:
            sent["done"] = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    got = {"status": 0, "body": b""}

    async def send(msg):
        if msg["type"] == "http.response.start":
            got["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            got["body"] += msg.get("body", b"")

    await app(_scope(path, body), receive, send)
    try:
        return got["status"], json.loads(got["body"] or b"{}")
    except ValueError:
        return got["status"], {}


def _kind_of(platform, approval_id: str) -> str:
    import iron_jarvis.daemon.routes.chat as chat_routes

    return chat_routes._approvals(type("D", (), {"platform": platform})()).once_kind(approval_id)


def _phone_presses(app, platform, cards: list, presses: list):
    """A card answered on the phone: Allow once first (its answer kept in
    ``presses``), then Deny when the Allow was refused, so the turn ends."""

    async def decide(data):
        cards.append({**dict(data), "_kind": _kind_of(platform, data["id"])})
        with as_phone("ph1", "Pocket", True):
            status, body = await _post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
            presses.append((status, body.get("detail")))
            if status != 200:
                status, _ = await _post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"})
                assert status == 200, "Deny is the phone's to press"

    return decide


def _pc_presses(app, platform, cards: list):
    async def decide(data):
        cards.append({**dict(data), "_kind": _kind_of(platform, data["id"])})
        status, _ = await _post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    return decide


SITE_YES = {"site": "mail.example", "may": "act", "nobody_there": True}
#: The kind of both cards (``phone/allowed.JARVIS_SITE_CARD``), written out
#: so these tests read the same against the code before the fix.
KIND = "jarvis_site"


def test_the_kind_is_the_phones_pc_only_kind():
    assert A.JARVIS_SITE_CARD == KIND and KIND in A.PC_ONLY_CARD_KINDS


@pytest.mark.asyncio
async def test_a_pc_chats_site_yes_card_pressed_on_the_phone_writes_nothing(tmp_path):
    """The reviewer's case for ``jarvis_browser_site``: a chat started on the
    PC, its card answered Allow on the phone. Refused in ``CARD_PC_ONLY``,
    no row. MUTATION (red): drop "jarvis_site" from
    ``phone/allowed.PC_ONLY_CARD_KINDS`` -> the Allow is taken (200)."""
    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("jarvis_browser_site", dict(SITE_YES))], seen)
    cards: list[dict] = []
    presses: list = []
    try:
        await asyncio.wait_for(
            _drive_stream(app, _body("t-07c-r5-site", ["jarvis_browser_site"]),
                          _phone_presses(app, platform, cards, presses)), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert platform.jarvis_browser.sites.get("mail.example") is None, "the phone's Allow wrote the yes"
    assert presses == [(403, A.CARD_PC_ONLY)], presses
    assert len(cards) == 1, cards
    assert cards[0]["once_reason"] == KIND and cards[0]["_kind"] == KIND, cards[0]


@pytest.mark.asyncio
async def test_a_pc_chats_new_site_card_pressed_on_the_phone_writes_nothing(tmp_path):
    """The reviewer's case for "Let the Jarvis browser open new.example?": a
    chat started on the PC, its card answered Allow on the phone. Refused in
    ``CARD_PC_ONLY``, no row, nothing opened. MUTATION (red): drop the
    ``once_reason = _JARVIS_SITE_CARD`` line in the stream lane -> the card
    is a plain "once" card and the phone's Allow writes the row."""
    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_navigate", {"url": NEW, "browser": "jarvis"})], seen)
    cards: list[dict] = []
    presses: list = []
    try:
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        await asyncio.wait_for(
            _drive_stream(app, _body("t-07c-r5-new", ["browser_navigate"]),
                          _phone_presses(app, platform, cards, presses)), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert platform.jarvis_browser.sites.access_of("new.example") is None, "the phone's Allow wrote the row"
    assert ("goto", NEW) not in host.calls
    assert presses == [(403, A.CARD_PC_ONLY)], presses
    assert len(cards) == 1, [c.get("why") for c in cards]
    assert cards[0]["why"] == "Let the Jarvis browser open new.example?", cards[0]["why"]
    assert cards[0]["once_reason"] == KIND and cards[0]["_kind"] == KIND, cards[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["site", "new"])
async def test_the_same_cards_pressed_on_the_pc_still_write(tmp_path, which):
    """The control: the same two cards, Allow pressed on the PC, write the
    row (and the page opens)."""
    app, platform, host = _app(tmp_path)
    seen: list = []
    call = (("jarvis_browser_site", dict(SITE_YES)) if which == "site"
            else ("browser_navigate", {"url": NEW, "browser": "jarvis"}))
    platform.router.stream = _stream([call], seen)
    cards: list[dict] = []
    try:
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        await asyncio.wait_for(
            _drive_stream(app, _body(f"t-07c-r5-pc-{which}", [call[0]]), _pc_presses(app, platform, cards)), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert len(cards) == 1, cards
    sites = platform.jarvis_browser.sites
    if which == "site":
        assert sites.get("mail.example")["unattended"] is True, _tool_text(seen)
    else:
        assert sites.access_of("new.example") == "act"
        assert ("goto", NEW) in host.calls


# --- the writes judge who answered, if the card's refusal is ever lost ---- #


@pytest.fixture
def card_waits_stood_down(monkeypatch):
    """The phone's refusal of a site's yes stood down (``card_waits``
    answers "" everywhere it is asked, and the registry's own look for a
    site's yes from away answers no), to reach the writes behind it."""
    from iron_jarvis.core.approvals import ChatApprovals

    monkeypatch.setattr(A, "card_waits", lambda kind, decision="once": "")
    monkeypatch.setattr(ChatApprovals, "_site_yes_away", lambda self, approval_id, actor: False, raising=False)


@pytest.mark.asyncio
async def test_a_site_yes_answered_on_the_phone_is_refused_by_the_write(tmp_path, card_waits_stood_down):
    """The phone's Allow reaches the turn; the call runs marked as answered
    away and ``jarvis_browser_site`` refuses in ``YES_ON_PC``, writing
    nothing. MUTATION (red): drop ``or card_answered_away()`` from
    ``jarvis_tools._from_phone`` -> the row is written."""
    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("jarvis_browser_site", dict(SITE_YES))], seen)
    cards: list[dict] = []
    presses: list = []
    try:
        await asyncio.wait_for(
            _drive_stream(app, _body("t-07c-r5-site-w", ["jarvis_browser_site"]),
                          _phone_presses(app, platform, cards, presses)), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert platform.jarvis_browser.sites.get("mail.example") is None, "the phone's Allow wrote the yes"
    assert presses == [(200, None)], presses
    assert JT.YES_ON_PC in _tool_text(seen), _tool_text(seen)


@pytest.mark.asyncio
async def test_a_new_site_answered_on_the_phone_is_refused_by_the_write(tmp_path, card_waits_stood_down):
    """The phone's Allow reaches the turn; ``allow_jarvis_site`` writes no
    row, the call is refused in ``JARVIS_SITE_FROM_PHONE`` and nothing is
    opened. MUTATION (red): drop ``or card_answered_away()`` from
    ``browser/tools._from_a_phone`` -> the row is written and the page
    opens."""
    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_navigate", {"url": NEW, "browser": "jarvis"})], seen)
    cards: list[dict] = []
    presses: list = []
    try:
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        await asyncio.wait_for(
            _drive_stream(app, _body("t-07c-r5-new-w", ["browser_navigate"]),
                          _phone_presses(app, platform, cards, presses)), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert platform.jarvis_browser.sites.access_of("new.example") is None, "the phone's Allow wrote the row"
    assert ("goto", NEW) not in host.calls
    assert presses == [(200, None)], presses
    assert T.JARVIS_SITE_FROM_PHONE.format(host="new.example") in _tool_text(seen), _tool_text(seen)


@pytest.mark.asyncio
async def test_the_doors_own_site_question_answered_on_the_phone_writes_nothing(tmp_path, card_waits_stood_down):
    """The third door: the tool's own risk door asks "Let the Jarvis browser
    open portal.example?" when the site's row went away after the lane's
    look (here: removed while the call's own card waited, then that card is
    allowed on the PC). That second card carries ``JARVIS_SITE_CARD``; its
    Allow from the phone opens and writes nothing. MUTATION (red): drop the
    ``_raway and _rwhy == _JARVIS_SITE_CARD`` branch in the lane's
    ``_risk_ask`` -> the row is written."""
    app, platform, host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    seen: list = []
    platform.router.stream = _stream([("browser_navigate", {"url": SITE, "browser": "jarvis"})], seen)
    cards: list[dict] = []
    presses: list = []

    async def decide(data):
        cards.append({**dict(data), "_kind": _kind_of(platform, data["id"])})
        if len(cards) == 1:
            sites.delete("portal.example")
            status, _ = await _post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
            assert status == 200
            return
        with as_phone("ph1", "Pocket", True):
            status, body = await _post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        presses.append((status, body.get("detail")))

    try:
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": NEW})
        await asyncio.wait_for(
            _drive_stream(app, _body("t-07c-r5-door", ["browser_navigate"]), decide), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert sites.access_of("portal.example") is None, "the phone's Allow wrote the row"
    assert ("goto", SITE) not in host.calls
    assert [c["_kind"] for c in cards] == ["once", KIND], cards
    assert presses == [(200, None)], presses


def test_a_destinations_allow_on_a_site_yes_is_refused_and_its_deny_answers():
    """Slack, Telegram or email (``actor="phone"``) is away from this PC
    too: the registry refuses its Allow on a site's yes, takes its Deny, and
    takes the PC's Allow. MUTATION (red): make ``_site_yes_away`` answer
    False -> the destination's Allow is delivered."""
    from iron_jarvis.core.approvals import ChatApprovals

    async def go():
        reg = ChatApprovals()
        a, fa = reg.request("jarvis_browser_site", {}, once_only=True, once_reason=KIND)
        refused = reg.resolve(a, "once", actor="phone")
        denied = reg.resolve(a, "deny", actor="phone")
        b, fb = reg.request("jarvis_browser_site", {}, once_only=True, once_reason=KIND)
        on_pc = reg.resolve(b, "once")
        away_b = reg.answered_away(b)
        return refused, denied, await fa, on_pc, await fb, away_b, reg.answered_away(a)

    refused, denied, got_a, on_pc, got_b, away_b, away_a = asyncio.run(go())
    assert refused is False and denied is True and got_a == "deny"
    assert on_pc is True and got_b == "once" and away_b is False
    assert away_a is True, "a Deny from away is still recorded as answered away"


def test_the_door_marks_a_site_question_with_its_kind(tmp_path):
    """The tool's own door files "Let the Jarvis browser open <site>?" with
    ``risk_door.JARVIS_SITE_REASON`` (the kind the lane's resolver gives the
    card); a door question that is not a site's yes keeps "page". MUTATION
    (red): pass the queue's request as it is (no ``_SiteYesAsk``) -> "page"."""
    from iron_jarvis.core import risk_door

    app, platform, host = _app(tmp_path)
    kinds: list[str] = []

    def resolver(req):
        kinds.append(risk_door.reason_of(req))
        return True

    platform.jarvis_browser.approval_resolver = resolver
    open_chat_turn(resolver)
    ctx = _direct_ctx(platform, tmp_path, CHAT_TURN)

    async def go():
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        return await platform.registry.invoke(
            "browser_navigate", {"url": NEW, "browser": "jarvis"}, ctx, platform.permissions,
            session_allow=["browser_navigate"])

    try:
        res = asyncio.run(go())
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert res.ok, res.output
    assert kinds == [KIND], kinds
    assert platform.jarvis_browser.sites.access_of("new.example") == "act"
