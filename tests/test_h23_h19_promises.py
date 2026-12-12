"""H-23, item 5: H-19's promises that no test reached, each red with its line
broken, and a look-alike site name never shown as the site it looks like.

1. A site's yes asked for from a paired phone (refused there, no card) never
   joins the card of another call in the same round (``_no_card_here`` in
   ``_would_card``, the round's grouping and the Auto pre-pass, ``routes
   /chat.py``): the take-back's card answers one call, not two.
2. A parent domain's row is never a yes for a sub-domain
   (``JarvisSites.get`` reads the exact name).
3. One Allow writes exactly ONE row, compared against the WHOLE site table
   (never a second ``www.`` row).
4. A doubt about whether work is Local only counts as Local only on the
   phone (``records_memory._kept_home``).
5. A Telegram, Slack or email answer (``core/approvals.resolve_as(...,
   actor="phone")``, the comm layer's own call) on a goal's, a schedule's
   and a rule's card that would give the Jarvis browser makes nothing.
6. A site name with letters from another alphabet (a Cyrillic "а" in
   "exаmple.com") is kept and shown in plain letters (``xn--...``) with a
   plain note, on the card and in the row: never as "example.com".

Through the REAL ``/chat/stream`` lane, the real registry, cards and tools;
only the model and the browsers' far ends are stand-ins.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.browser import jarvis_sites as JS
from iron_jarvis.browser import jarvis_tools as JT
from iron_jarvis.browser import unattended as U
from iron_jarvis.phone.context import as_phone
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall

from .test_approvals_office_v1247 import _asgi_post, _drive_stream
from .test_h19_away_answer_gives_no_browser import WORDS, _calls, _made, _words_body
from .test_h19_jarvis_words import _default_body, _kind_of, _say
from .test_leap07a_review3 import _app, _body, _stream, _tool_text

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

#: "exаmple.com" with a Cyrillic "а" (U+0430): it reads as example.com.
LOOK_ALIKE = "exаmple.com"
LOOK_ALIKE_PLAIN = "xn--exmple-4nf.com"


def _rounds(rounds: list, seen: list):
    """A router.stream stub: each round makes ALL its calls at once, then an
    answer. ``seen`` collects what the last round was shown."""
    n = {"i": 0}

    async def fake_stream(*, provider=None, model=None, system, messages, tools, session_id=None,
                          task_class=None, **kw):
        i = n["i"]
        n["i"] += 1
        if i < len(rounds):
            calls = [ToolCall(id=f"r{i}c{k}", name=name, arguments=dict(args)) for k, (name, args) in enumerate(rounds[i])]
            resp = LLMResponse(text="", tool_calls=calls)
        else:
            seen.extend(list(messages))
            resp = LLMResponse(text="Done.")
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    return fake_stream


# --------------------------------------------------------------------------- #
# 1. a refused yes never joins another call's card
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_on_a_paired_phone_a_refused_yes_never_joins_the_card_of_another_call(tmp_path):
    """In a paired phone's chat the lookup brings the site tool, and ONE round
    asks for a yes on example.com (refused there with no card) and a
    take-back on portal.example (its forced card). The take-back's card
    answers that one call; the yes is refused in 07-c's words. MUTATION
    (red): drop ``and not _no_card_here(_c)`` from ``_would_card`` -> the
    refused yes joins the take-back's group and its card says it answers 2
    calls."""
    from iron_jarvis.capability_search import join as J
    from iron_jarvis.capability_search import tool as CT_TOOL

    app, platform, _host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    sites.set_unattended("portal.example", True)
    platform.config.capability_search = True
    J.FOUND.clear()
    seen: list = []
    cards: list[dict] = []

    async def decide(data):
        cards.append({**dict(data), "_kind": _kind_of(platform, data["id"])})
        await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})

    platform.router.stream = _rounds([
        [(CT_TOOL.NAME, {"query": "give the Jarvis browser a yes for this site"})],
        [("jarvis_browser_site", {"site": "example.com", "may": "read"}),
         ("jarvis_browser_site", {"site": "portal.example", "may": "act", "nobody_there": False})],
    ], seen)
    try:
        with as_phone("ph1", "Pocket", True):
            await asyncio.wait_for(_drive_stream(
                app, _default_body("the Jarvis browser should wait for me on portal.example", "t-h23-group"), decide), 90)
        rows = {h: sites.get(h) for h in ("example.com", "portal.example")}
    finally:
        J.FOUND.clear()
        platform.jarvis_browser.backend.shutdown()
    text = _tool_text(seen)
    assert [(c["tool"], c["_kind"]) for c in cards] == [("jarvis_browser_site", "looked_up")], (cards, text)
    assert "portal.example" in str(cards[0].get("args")), cards[0]
    assert cards[0].get("count") in (None, 1), f"the card says it answers {cards[0].get('count')} calls"
    assert JT.YES_ON_PC in text, text
    assert rows["example.com"] is None
    assert (rows["portal.example"]["access"], rows["portal.example"]["unattended"]) == ("act", False)


# --------------------------------------------------------------------------- #
# 2. and 3. the site table
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_parent_domains_row_is_never_a_yes_for_a_sub_domain(tmp_path):
    """example.com may act, with nobody there: mail.example.com has NO row,
    so the Jarvis browser asks there (and a run with nobody there stops).
    MUTATION (red): ``JarvisSites.get`` falling back to the parent domain's
    row."""
    from iron_jarvis.browser.tools import site_access_of

    app, platform, _host = _app(tmp_path)
    runtime = platform.jarvis_browser
    try:
        runtime.sites.set_unattended("example.com", True)
        assert runtime.sites.access_of("example.com") == "act"
        assert runtime.sites.get("mail.example.com") is None
        assert runtime.sites.access_of("mail.example.com") is None
        assert runtime.sites.unattended_ok("mail.example.com") is False
        assert await site_access_of(runtime, "mail.example.com") is None, "the gate a page is opened through"
    finally:
        runtime.backend.shutdown()


@pytest.mark.asyncio
async def test_one_allow_writes_one_row_in_the_whole_table(tmp_path):
    """A yes given for an address (a port, a path, capitals) writes ONE row,
    example.com, and nothing else anywhere in the table. MUTATION (red): a
    ``www.`` row written beside it in ``JarvisSites.change``."""
    app, platform, _host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    try:
        before = {r["host"]: (r["access"], r["unattended"]) for r in sites.all()}
        _offered, cards, _text = await _say(
            app, platform, "Let the Jarvis browser read example.com",
            [("jarvis_browser_site", {"site": "https://Example.COM:8443/inbox", "may": "read"})],
            turn_id="t-h23-one-row",
        )
        after = {r["host"]: (r["access"], r["unattended"]) for r in sites.all()}
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert len(cards) == 1, cards
    assert {h: v for h, v in after.items() if before.get(h) != v} == {"example.com": ("read", False)}
    assert set(after) == set(before) | {"example.com"}


# --------------------------------------------------------------------------- #
# 4. a doubt counts as Local only
# --------------------------------------------------------------------------- #


def test_a_doubt_about_local_only_counts_as_local_only(tmp_path, monkeypatch):
    """When whether the chat is Local only cannot be read, the phone is told
    counts only (the answer that names less). MUTATION (red): ``_kept_home``
    answering False in its ``except``."""
    from iron_jarvis.comm import files_back
    from iron_jarvis.settings import records_memory as RM

    app, platform, _host = _app(tmp_path)
    try:
        assert RM._kept_home(platform, "thread-h23", "") is False, "the control: an ordinary chat"

        def unreadable(*a, **kw):
            raise RuntimeError("the database is locked")

        monkeypatch.setattr(files_back, "work_is_local_only", unreadable)
        assert RM._kept_home(platform, "thread-h23", "") is True
    finally:
        platform.jarvis_browser.backend.shutdown()


# --------------------------------------------------------------------------- #
# 5. a messaging service's answer on a goal, a schedule and a rule card
# --------------------------------------------------------------------------- #


def _registry(platform):
    import iron_jarvis.daemon.routes.chat as chat_routes

    return chat_routes._approvals(type("D", (), {"platform": platform})())


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["goal_start", "schedule_create", "reflex_create"])
async def test_a_messaging_services_yes_on_the_card_makes_no_record_with_the_jarvis_browser(tmp_path, name):
    """A chat started on the PC; its card for a goal, a schedule or a rule
    that would use the Jarvis browser is answered Allow by a Telegram, Slack
    or email reply: the comm layer's own call (``comm/inbound``:
    ``resolve_as(..., actor="phone")``). The answer is taken, the write
    refuses it in true words, nothing is made. MUTATION (red): drop
    ``_clean_actor(actor) == "phone"`` from ``core/approvals``'s look at who
    answered -> the record is made with the Jarvis browser."""
    from iron_jarvis.core.approvals import resolve_as

    app, platform, _host = _app(tmp_path)
    cards: list = []
    taken: list = []

    async def decide(data):
        cards.append(dict(data))
        taken.append(bool(resolve_as(_registry(platform), data["id"], "once", actor="phone")))

    seen: list = []
    try:
        platform.router.stream = _stream([(name, dict(_calls("dest")[name]))], seen)
        body = _words_body(WORDS[name], f"t-h23-dest-{name}") if name in WORDS else _body(f"t-h23-dest-{name}", [name])
        await asyncio.wait_for(_drive_stream(app, body, decide), 90)
        text = _tool_text(seen)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert [c.get("tool") for c in cards] == [name], cards
    assert taken == [True], "the messaging service's answer was taken"
    assert U.ANSWERED_AWAY_REFUSAL in text, text
    assert not _made(platform, name, "dest")


# --------------------------------------------------------------------------- #
# 6. a look-alike site name
# --------------------------------------------------------------------------- #


def test_a_look_alike_name_is_kept_in_plain_letters():
    """MUTATION (red): ``clean_host`` / ``host_of`` keeping the name as typed."""
    assert JS.clean_host(LOOK_ALIKE) == LOOK_ALIKE_PLAIN
    assert JS.clean_host(f"https://{LOOK_ALIKE.upper()}/inbox") == LOOK_ALIKE_PLAIN
    assert JS.host_of(f"https://{LOOK_ALIKE}:8443/x") == LOOK_ALIKE_PLAIN
    assert JS.clean_host("Example.COM") == "example.com" and not JS.spelled_out("example.com")
    assert JS.clean_host("a" * 70 + "é.com") == "", "a name with no plain-letter form is no name"
    assert JS.shown_host(LOOK_ALIKE_PLAIN) == LOOK_ALIKE_PLAIN + JS.SPELLED_OUT_NOTE


@pytest.mark.asyncio
async def test_a_yes_for_a_look_alike_name_is_shown_and_kept_in_plain_letters(tmp_path):
    """The model asks for a yes on "exаmple.com" (a page told it to, say):
    the card names xn--exmple-4nf.com and says plainly why it is written so;
    Allow writes THAT row, and example.com gets none. MUTATION (red): the
    card's words without the note (``shown_host``)."""
    app, platform, _host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    try:
        _offered, cards, text = await _say(
            app, platform, "Let the Jarvis browser read example.com",
            [("jarvis_browser_site", {"site": LOOK_ALIKE, "may": "read"})], turn_id="t-h23-look-alike",
        )
        rows = {h: sites.get(h) for h in ("example.com", LOOK_ALIKE_PLAIN)}
        kept = [r["host"] for r in sites.all()]
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert len(cards) == 1, cards
    why = str(cards[0].get("why") or "")
    assert f"{LOOK_ALIKE_PLAIN}{JS.SPELLED_OUT_NOTE}" in why and LOOK_ALIKE not in why, why
    assert JS.SPELLED_OUT_NOTE in text and LOOK_ALIKE not in text, text
    assert rows["example.com"] is None and rows[LOOK_ALIKE_PLAIN]["access"] == "read"
    assert LOOK_ALIKE not in kept


#: The page the Jarvis browser opens on the look-alike name (Cyrillic "а").
LOOK_ALIKE_PAGE = f"https://{LOOK_ALIKE}/start"
#: What the card says of it: the plain-letter form, then why it is written so.
LOOK_ALIKE_ASK = f"Let the Jarvis browser open {LOOK_ALIKE_PLAIN}{JS.SPELLED_OUT_NOTE}?"


@pytest.mark.asyncio
async def test_a_page_opened_on_a_look_alike_name_is_asked_about_in_plain_letters(tmp_path):
    """H-23 review 4: the model opens a page on "exаmple.com" in the Jarvis
    browser, a site with no row: the stream lane's own card (the site
    question, ``_JARVIS_ASK_SITE`` in ``routes/chat.py``) names
    xn--exmple-4nf.com and says plainly why, never the look-alike name; a no
    writes no row and opens nothing. MUTATION (red): the frame's words
    without ``_shown_host`` (the bare plain-letter name, no note)."""
    from iron_jarvis.browser import protocol as P

    from .test_leap07a_review3 import SITE

    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_navigate", {"url": LOOK_ALIKE_PAGE, "browser": "jarvis"})], seen)
    cards: list[dict] = []

    async def decide(data):
        cards.append(dict(data))
        assert await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"}) == 200

    try:
        # The tab it navigates in: Edge is running, on a site the user allowed.
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        await asyncio.wait_for(_drive_stream(app, _body("t-h23-look-alike-open", ["browser_navigate"]), decide), 90)
        kept = [r["host"] for r in platform.jarvis_browser.sites.all()]
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert [c.get("why") for c in cards] == [LOOK_ALIKE_ASK], [c.get("why") for c in cards]
    assert LOOK_ALIKE not in cards[0]["why"], "the card named the site by its look-alike name"
    assert LOOK_ALIKE_PLAIN not in kept and LOOK_ALIKE not in kept, kept
    assert not [c for c in host.calls if c and c[0] == "goto" and "start" in str(c[-1])], host.calls


def test_the_doors_own_site_question_names_a_look_alike_in_plain_letters(tmp_path):
    """H-23 review 4: called with no lane card in front of it (the tool's own
    door, ``_with_site_question`` in ``browser/tools.py``), the question for
    a page on "exаmple.com" names xn--exmple-4nf.com with the plain note; a
    no writes no row. MUTATION (red): ``_with_site_question`` formatting the
    bare host (no ``shown_host``)."""
    from iron_jarvis.browser import protocol as P

    from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn
    from .test_leap07a_review3 import SITE, _direct_ctx

    app, platform, _host = _app(tmp_path)
    reasons: list[str] = []

    def resolver(req):
        reasons.append(str(req.reason))
        return False

    platform.jarvis_browser.approval_resolver = resolver
    open_chat_turn(resolver)
    ctx = _direct_ctx(platform, tmp_path, CHAT_TURN)

    async def go():
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        return await platform.registry.invoke(
            "browser_navigate", {"url": LOOK_ALIKE_PAGE, "browser": "jarvis"}, ctx, platform.permissions,
            session_allow=["browser_navigate"])

    try:
        res = asyncio.run(go())
        kept = [r["host"] for r in platform.jarvis_browser.sites.all()]
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert reasons == [LOOK_ALIKE_ASK], reasons
    assert res.ok is False, res.output
    assert LOOK_ALIKE_PLAIN not in kept and LOOK_ALIKE not in kept, kept


#: H-23 review 4: names with one of the four letters the old rules (Python's
#: own ``idna`` codec, IDNA 2003) turn into other letters while a browser
#: keeps them: "faß.de" became "fass.de" (another registered site), while a
#: browser goes to xn--fa-hia.de. Final sigma, and the two invisible joiners.
READ_TWO_WAYS = ("faß.de", "σοφος.gr", "ab‍c.com", "ab‌c.com")


def test_a_name_the_old_rules_would_make_into_another_sites_name_is_no_name():
    """No row, card or open is ever made for the other site's name: such a
    name gives no plain name at all, and says why. MUTATION (red): the
    refusal cut from ``ascii_host``."""
    for name in READ_TWO_WAYS:
        assert JS.clean_host(name) == "", name
        assert JS.host_of(f"https://{name}/x") == "", name
        assert JS.unclear_name(name) and JS.unclear_name(f"https://{name}/x"), name
    # The controls: the plain names, a look-alike written in plain letters,
    # and what is no address at all.
    assert JS.clean_host("fass.de") == "fass.de" and not JS.unclear_name("fass.de")
    assert JS.clean_host(LOOK_ALIKE) == LOOK_ALIKE_PLAIN and not JS.unclear_name(LOOK_ALIKE)
    assert not JS.unclear_name("") and not JS.unclear_name("about:blank")
    assert not JS.unclear_name("ftp://faß.de/x"), "not a web address: the web-only words"


@pytest.mark.asyncio
async def test_a_yes_for_a_name_read_two_ways_shows_no_card_and_writes_no_row(tmp_path):
    """The model asks a yes for "faß.de": no card, the honest words, and no
    row for fass.de (nor any other). MUTATION (red): the refusal cut from
    ``ascii_host`` -> a card for fass.de."""
    app, platform, _host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    seen: list = []
    cards: list[dict] = []

    async def decide(data):
        cards.append(dict(data))
        await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})

    try:
        before = sorted(r["host"] for r in sites.all())
        platform.router.stream = _stream([("jarvis_browser_site", {"site": "faß.de", "may": "read"})], seen)
        await asyncio.wait_for(_drive_stream(app, _body("t-h23-two-ways-yes", ["jarvis_browser_site"]), decide), 90)
        text = _tool_text(seen)
        after = sorted(r["host"] for r in sites.all())
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "not armed" not in text, text
    assert cards == [], ([c.get("why") for c in cards], text)
    assert JS.NAME_UNCLEAR in text, text
    assert after == before, after


def test_a_page_on_a_name_read_two_ways_is_never_opened(tmp_path):
    """The Jarvis browser asked to open https://faß.de/: no card, nothing
    opened, the honest words (never "web pages only"), and a run with nobody
    there stops in the same words. MUTATION (red): the refusal cut from
    ``ascii_host`` -> the site question for fass.de."""
    from iron_jarvis.browser import protocol as P
    from iron_jarvis.browser import unattended as UN

    from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn
    from .test_leap07a_review3 import SITE, _direct_ctx

    app, platform, host = _app(tmp_path)
    reasons: list[str] = []

    def resolver(req):
        reasons.append(str(req.reason))
        return True

    platform.jarvis_browser.approval_resolver = resolver
    open_chat_turn(resolver)
    ctx = _direct_ctx(platform, tmp_path, CHAT_TURN)
    page = "https://faß.de/start"

    async def go():
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        res = await platform.registry.invoke(
            "browser_navigate", {"url": page, "browser": "jarvis"}, ctx, platform.permissions,
            session_allow=["browser_navigate"])
        run_words = await UN.consent_words("browser_navigate", platform.jarvis_browser, {"url": page})
        return res, run_words

    try:
        res, run_words = asyncio.run(go())
        kept = sorted(r["host"] for r in platform.jarvis_browser.sites.all())
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert reasons == [], reasons
    assert res.ok is False and JS.NAME_UNCLEAR in str(res.error or res.output), (res.error, res.output)
    assert run_words.startswith(UN.STOP_LEAD) and JS.NAME_UNCLEAR in run_words, run_words
    assert "fass.de" not in kept, kept
    assert not [c for c in host.calls if c and c[0] == "goto" and "start" in str(c[-1])], host.calls


def test_a_row_kept_under_its_look_alike_name_before_can_still_be_taken_away(tmp_path):
    """A row written before H-23 under the name as typed is taken away by
    the name the Browser page shows for it."""
    from sqlmodel import Session

    app, platform, _host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    try:
        with Session(platform.engine) as db:
            db.add(JS.JarvisBrowserSite(host=LOOK_ALIKE, access="read"))
            db.commit()
        assert LOOK_ALIKE in [r["host"] for r in sites.all()]
        assert sites.delete(LOOK_ALIKE) is True
        assert LOOK_ALIKE not in [r["host"] for r in sites.all()]
    finally:
        platform.jarvis_browser.backend.shutdown()
