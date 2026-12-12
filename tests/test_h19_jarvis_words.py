"""H-19, item 1: every sentence the Jarvis browser tells the person to say in
a chat reaches the thing it names, in a DEFAULT chat.

The default chat body is the one the chat page sends: ``tools: []`` and
``auto_tools: true`` (nothing ticked, the words decide). Before H-19 no
arming set held ``jarvis_browser_site``, so "Let the Jarvis browser read
example.com" (the Handbook's words, and the stop words of a run that needs a
site's yes: ``browser/unattended.NO_YES``) never offered it, and "open
portal.example in the Jarvis browser" offered no page opener.

Each test says the exact words through the REAL ``/chat/stream`` lane (the
real arming, the real registry, cards and tools); only the model and the two
browsers' far ends are stand-ins. The model "calls" what the words should
have offered; a tool the words did not offer is refused as not armed, so the
row (or page, or schedule) is not there and the test is red.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.browser import jarvis_tools as JT
from iron_jarvis.browser import unattended as U
from iron_jarvis.phone.context import as_phone

from .test_approvals_office_v1247 import _asgi_post, _drive_stream
from .test_leap07a_review3 import SITE, _app, _stream, _tool_text

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

KIND = "jarvis_site"


def _default_body(words: str, turn_id: str) -> dict:
    """The chat page's own body: nothing ticked, the words decide."""
    return {
        "messages": [{"role": "user", "content": words}],
        "tools": [], "auto_tools": True, "turn_id": turn_id, "approval_mode": "approve_for_me",
    }


def _kind_of(platform, approval_id: str) -> str:
    import iron_jarvis.daemon.routes.chat as chat_routes

    return chat_routes._approvals(type("D", (), {"platform": platform})()).once_kind(approval_id)


def _offered(tools_seen: list) -> set[str]:
    return {s.get("name") for s in (tools_seen[0] if tools_seen else []) if isinstance(s, dict)}


async def _say(app, platform, words: str, calls: list, *, turn_id: str, decision: str = "once"):
    """Say *words* in a default chat; the model makes *calls*; every card is
    answered *decision* on this PC. Returns (offered, cards, tool text)."""
    seen: list = []
    tools_seen: list = []
    platform.router.stream = _stream(calls, seen, tools_seen)
    cards: list[dict] = []

    async def decide(data):
        cards.append({**dict(data), "_kind": _kind_of(platform, data["id"])})
        await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": decision})

    await asyncio.wait_for(_drive_stream(app, _default_body(words, turn_id), decide), 90)
    return _offered(tools_seen), cards, _tool_text(seen)


#: Where a stopped run sends the person to give a yes: a site's yes is
#: given only in a chat on the PC (a phone's chat is refused with no card,
#: and Telegram, Slack or email never arm the tool).
STOP_PLACE = "say in a chat on your PC:"


def _stop_words(template: str, host: str) -> str:
    """What a stopped run tells the person to say (after "say in a chat
    ...:")."""
    return template.format(host=host).split("say in a chat", 1)[1].split(":", 1)[1].strip()


@pytest.mark.parametrize("template", [U.NO_YES, U.READ_ONLY_SITE, U.NOT_NOBODY_THERE])
def test_a_stopped_run_sends_the_person_to_a_chat_on_the_pc(template):
    """The words lead somewhere only on the PC (the cases below say them
    there; ``test_from_a_chat_on_the_phone_the_same_words_are_refused_with_no_card``
    and ``test_a_message_chat_never_arms_it_so_a_take_back_is_said_on_the_pc``
    show they lead nowhere elsewhere), so the stop says where. MUTATION
    (red): "say in a chat:" back in ``browser/unattended``."""
    assert STOP_PLACE in template.format(host="news.example"), template


def _rows(platform) -> dict:
    sites = platform.jarvis_browser.sites
    return {h: sites.get(h) for h in ("example.com", "mail.example", "news.example", "portal.example")}


# --------------------------------------------------------------------------- #
# a site's yes, given on this PC
# --------------------------------------------------------------------------- #

YES_CASES = [
    # The owner's check (07-c) and the brief's words.
    ("Let the Jarvis browser read example.com", "example.com", {"may": "read"}, ("read", False)),
    ("let the Jarvis browser act on example.com", "example.com", {"may": "act"}, ("act", False)),
    # The Handbook's two sentences (07-c section).
    ("Let the Jarvis browser read mail.example", "mail.example", {"may": "read"}, ("read", False)),
    ("Let the Jarvis browser act on mail.example with nobody there", "mail.example",
     {"may": "act", "nobody_there": True}, ("act", True)),
    # What a stopped run tells the person to say (browser/unattended).
    (_stop_words(U.NO_YES, "news.example"), "news.example", {"may": "read"}, ("read", False)),
    (_stop_words(U.READ_ONLY_SITE, "news.example"), "news.example",
     {"may": "act", "nobody_there": True}, ("act", True)),
    (_stop_words(U.NOT_NOBODY_THERE, "news.example"), "news.example",
     {"may": "act", "nobody_there": True}, ("act", True)),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("words,host,args,want", YES_CASES, ids=[c[0][:48] for c in YES_CASES])
async def test_the_words_reach_the_sites_card_and_allow_writes_that_row_only(tmp_path, words, host, args, want):
    """The words offer ``jarvis_browser_site``; its own card (kind
    "jarvis_site", once only) is shown; Allow on this PC writes THAT site's
    row and no other. MUTATION (red): drop the ``site_tools_for`` line in
    ``chat_turn.settings_ask_tools`` -> not offered, refused as not armed,
    no card, no row."""
    app, platform, _host = _app(tmp_path)
    try:
        before = _rows(platform)
        offered, cards, text = await _say(
            app, platform, words, [("jarvis_browser_site", {"site": host, **args})], turn_id="t-h19-yes",
        )
        after = _rows(platform)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "jarvis_browser_site" in offered, sorted(offered)
    assert [c["tool"] for c in cards] == ["jarvis_browser_site"], [c.get("tool") for c in cards]
    assert cards[0]["_kind"] == KIND and cards[0].get("once_only") is True, cards[0]
    assert host in str(cards[0].get("why") or ""), cards[0].get("why")
    row = after[host]
    assert row is not None and (row["access"], row["unattended"]) == want, (row, text)
    assert {h: r for h, r in after.items() if h != host} == {h: r for h, r in before.items() if h != host}


@pytest.mark.asyncio
async def test_deny_on_the_card_writes_nothing(tmp_path):
    """The control for Allow: the same words, Deny -> no row."""
    app, platform, _host = _app(tmp_path)
    try:
        offered, cards, _text = await _say(
            app, platform, "Let the Jarvis browser read example.com",
            [("jarvis_browser_site", {"site": "example.com", "may": "read"})], turn_id="t-h19-deny", decision="deny",
        )
        row = platform.jarvis_browser.sites.get("example.com")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "jarvis_browser_site" in offered and len(cards) == 1
    assert row is None


@pytest.mark.asyncio
@pytest.mark.parametrize("on_phone", [False, True], ids=["pc", "paired-phone"])
async def test_the_take_back_words_work_and_ask_nothing(tmp_path, on_phone):
    """The Handbook's take-back sentence, in a chat on the PC and in one on
    a paired phone's page: offered, no card, the row loses "with nobody
    there". MUTATION (red): make the take-back's spend check answer None
    again (no opinion) -> the tool's ask tier shows an ordinary card."""
    from contextlib import nullcontext

    app, platform, _host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    sites.set_unattended("mail.example", True)
    try:
        with as_phone("ph1", "Pocket", True) if on_phone else nullcontext():
            offered, cards, text = await _say(
                app, platform, "stop letting the Jarvis browser act on mail.example with nobody there",
                [("jarvis_browser_site", {"site": "mail.example", "may": "act", "nobody_there": False})],
                turn_id="t-h19-back",
            )
        row = sites.get("mail.example")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "jarvis_browser_site" in offered, sorted(offered)
    assert cards == [], [(c.get("tool"), c.get("why")) for c in cards]
    assert (row["access"], row["unattended"]) == ("act", False), (row, text)


@pytest.mark.asyncio
async def test_from_a_chat_on_the_phone_the_same_words_are_refused_with_no_card(tmp_path):
    """A chat on the phone's page (the stream lane inside the phone's mark):
    the words offer the tool, its call shows no card and is refused in
    07-c's words (``YES_ON_PC``), and no row is written."""
    app, platform, _host = _app(tmp_path)
    try:
        with as_phone("ph1", "Pocket", True):
            offered, cards, text = await _say(
                app, platform, "Let the Jarvis browser read example.com",
                [("jarvis_browser_site", {"site": "example.com", "may": "read"})], turn_id="t-h19-phone",
            )
        row = platform.jarvis_browser.sites.get("example.com")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "jarvis_browser_site" in offered, sorted(offered)
    assert cards == [], [(c.get("tool"), c.get("why")) for c in cards]
    assert JT.YES_ON_PC in text, text
    assert row is None


def test_words_about_the_setting_or_with_no_site_do_not_arm_the_site_tool():
    """The matcher wants a site's name after the verb; the setting's own
    words ("let Jarvis act in the Jarvis browser") stay the settings tools'."""
    for words in ("let Jarvis act in the Jarvis browser", "let the Jarvis browser read pages",
                  "what can the Jarvis browser do on mail.example?", "read mail.example in my browser"):
        assert JT.site_tools_for(words) == [], words
    for words, _host, _args, _want in YES_CASES:
        assert JT.site_tools_for(words) == ["jarvis_browser_site"], words
    assert JT.site_tools_for("stop letting the Jarvis browser act on mail.example with nobody there") == [
        "jarvis_browser_site"]
    # Linear on a long run of letters with no dot.
    assert JT.site_tools_for("let the Jarvis browser read " + "a" * 5000) == []


def test_a_message_chat_never_arms_it_so_a_take_back_is_said_on_the_pc(tmp_path):
    """The POST lane (Slack, Telegram, email, API callers) arms only tools
    that run with no card and only read or only narrow; the site's yes and
    its take-back are neither, so the Handbook says a yes is taken back in a
    chat on the PC, on the phone's page or on the Jarvis browser card, not
    from a message. MUTATION (red): let ``post_record_tools`` keep every
    tool the matcher gives (drop its mode and tier checks) -> the take-back
    is armed there."""
    from types import SimpleNamespace

    from iron_jarvis.daemon import chat_turn as CT

    app, platform, _host = _app(tmp_path)
    try:
        d = SimpleNamespace(platform=platform)
        stream = CT.settings_ask_tools(d, "stop letting the Jarvis browser act on mail.example with nobody there",
                                       [], [])
        assert "jarvis_browser_site" in stream, stream
        for words in ("stop letting the Jarvis browser act on mail.example with nobody there",
                      "Let the Jarvis browser read mail.example"):
            assert "jarvis_browser_site" not in CT.post_record_tools(d, words, []), words
    finally:
        platform.jarvis_browser.backend.shutdown()


def test_the_capability_lookup_can_bring_it():
    from iron_jarvis.capability_search import join as J

    assert "jarvis_browser_site" in J.joinable()


@pytest.mark.asyncio
async def test_brought_by_a_lookup_its_card_keeps_the_pc_only_kind(tmp_path):
    """Words the matcher does not know ("give the Jarvis browser a yes for
    this site"): the model looks it up, the lookup brings the tool behind a
    card, and that card is still filed "jarvis_site" (a phone's Allow waits
    for the PC), not "looked_up". MUTATION (red): drop the H-19 kind line in
    ``routes/chat.py`` (after the 07-c review 5 one) -> "looked_up"."""
    from iron_jarvis.capability_search import join as J
    from iron_jarvis.capability_search import tool as CT_TOOL

    app, platform, _host = _app(tmp_path)
    platform.config.capability_search = True
    J.FOUND.clear()
    try:
        offered, cards, text = await _say(
            app, platform, "give the Jarvis browser a yes for example.com",
            [(CT_TOOL.NAME, {"query": "give the Jarvis browser a yes for this site"}),
             ("jarvis_browser_site", {"site": "example.com", "may": "read"})],
            turn_id="t-h19-lookup", decision="deny",
        )
    finally:
        J.FOUND.clear()
        platform.jarvis_browser.backend.shutdown()
    assert "jarvis_browser_site" not in offered, "the control: the words alone did not bring it"
    assert [c["tool"] for c in cards] == ["jarvis_browser_site"], (cards, text)
    assert cards[0]["_kind"] == KIND, cards[0]["_kind"]
    assert platform.jarvis_browser.sites.get("example.com") is None


async def _say_by_lookup(app, platform, words: str, args: dict, *, turn_id: str):
    """*words* the matcher does not know, in a default chat with the lookup
    on: the model looks it up, then calls ``jarvis_browser_site`` with
    *args*. Every card is answered Allow."""
    from iron_jarvis.capability_search import join as J
    from iron_jarvis.capability_search import tool as CT_TOOL

    platform.config.capability_search = True
    J.FOUND.clear()
    try:
        return await _say(
            app, platform, words,
            [(CT_TOOL.NAME, {"query": "give the Jarvis browser a yes for this site"}),
             ("jarvis_browser_site", {"site": "example.com", **args})],
            turn_id=turn_id,
        )
    finally:
        J.FOUND.clear()


@pytest.mark.asyncio
async def test_on_a_paired_phone_a_yes_the_lookup_brought_shows_no_card(tmp_path):
    """H-19 review 2: in a paired phone's chat the lookup may bring the tool,
    but a site's yes shows NO card there (its Allow could never be kept: the
    write refuses a yes from a phone) and is refused in 07-c's words
    (``YES_ON_PC``), as when the words armed it. Before the fix the forced
    card of a tool a lookup brought ("looked_up") was shown on the phone.
    MUTATION (red): drop ``and not _no_card_here(...)`` from ``_night_card``
    in ``routes/chat.py`` -> one "looked_up" card."""
    app, platform, _host = _app(tmp_path)
    try:
        with as_phone("ph1", "Pocket", True):
            offered, cards, text = await _say_by_lookup(
                app, platform, "give the Jarvis browser a yes for example.com", {"may": "read"},
                turn_id="t-h19-phone-lookup",
            )
        row = platform.jarvis_browser.sites.get("example.com")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "jarvis_browser_site" not in offered, "the control: the words alone did not bring it"
    assert cards == [], [(c.get("tool"), c.get("_kind")) for c in cards]
    assert JT.YES_ON_PC in text, text
    assert row is None


@pytest.mark.asyncio
async def test_on_a_paired_phone_a_take_back_the_lookup_brought_keeps_its_card(tmp_path):
    """The control for the case above: only a call that is refused there
    skips the card. A take-back (allowed from a phone) that a lookup brought
    still shows the forced card of a tool the model chose (capability search,
    decision 1), and Allow takes "with nobody there" away."""
    app, platform, _host = _app(tmp_path)
    sites = platform.jarvis_browser.sites
    sites.set_access("example.com", "act")
    sites.set_unattended("example.com", True)
    try:
        with as_phone("ph1", "Pocket", True):
            offered, cards, text = await _say_by_lookup(
                app, platform, "the Jarvis browser should wait for me on example.com",
                {"may": "act", "nobody_there": False}, turn_id="t-h19-phone-lookup-back",
            )
        row = sites.get("example.com")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert [(c["tool"], c["_kind"]) for c in cards] == [("jarvis_browser_site", "looked_up")], (cards, text)
    assert (row["access"], row["unattended"]) == ("act", False), (row, text)


# --------------------------------------------------------------------------- #
# the other sentences of 07-a, 07-b and 07-c's Handbook
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_07a_let_jarvis_act_in_the_jarvis_browser_sets_it_to_read_and_act(tmp_path):
    """07-a: "Read and act ... on the card or in chat ('let Jarvis act in the
    Jarvis browser')": the settings tools are offered, and Allow on the card
    sets the Jarvis browser to Read and act."""
    app, platform, _host = _app(tmp_path, jarvis="off")
    try:
        offered, cards, text = await _say(
            app, platform, "let Jarvis act in the Jarvis browser",
            [("config_change_protected", {"key": "jarvis_browser_access", "value": "interactive"})],
            turn_id="t-h19-07a-act",
        )
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert {"config_change", "config_change_protected"} <= offered, sorted(offered)
    assert [c["tool"] for c in cards] == ["config_change_protected"], [c.get("tool") for c in cards]
    assert platform.config.jarvis_browser_access == "interactive", text


@pytest.mark.asyncio
async def test_07a_open_a_site_in_the_jarvis_browser_opens_it(tmp_path):
    """07-a: "ask in chat for work on those sites 'in the Jarvis browser'",
    for example "open portal.example in the Jarvis browser": the page opener
    is offered and Allow on its card opens the page there. MUTATION (red):
    drop ``(?:jarvis(?:['’]s)?\\s+)?`` from the navigate rule in
    ``tools/autoselect`` -> no page opener is offered."""
    app, platform, host = _app(tmp_path)
    try:
        offered, cards, text = await _say(
            app, platform, "open portal.example in the Jarvis browser",
            [("browser_navigate", {"url": SITE, "browser": "jarvis"})], turn_id="t-h19-07a-open",
        )
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "browser_navigate" in offered, sorted(offered)
    assert [c["tool"] for c in cards] == ["browser_navigate"], [c.get("tool") for c in cards]
    assert ("goto", SITE) in host.calls, (host.calls, text)


@pytest.mark.asyncio
async def test_07c_a_schedule_asked_for_in_chat_uses_the_jarvis_browser(tmp_path):
    """07-c's lead example: the schedule tools are offered, and the schedule
    made is a Jarvis browser one."""
    app, platform, _host = _app(tmp_path)
    try:
        offered, cards, text = await _say(
            app, platform,
            "every morning at 7, look at my inbox on mail.example in the Jarvis browser and tell me what is new",
            [("schedule_create", {"name": "morning-mail", "cron": "0 7 * * *",
                                  "task": "Look at my inbox on mail.example and tell me what is new",
                                  "browser": "jarvis"})],
            turn_id="t-h19-07c-sched",
        )
        rec = platform.scheduler.get("morning-mail")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "schedule_create" in offered, sorted(offered)
    assert rec is not None and rec.decoded_payload().get("browser") == "jarvis", text


@pytest.mark.asyncio
async def test_07b_a_recording_put_on_a_schedule_from_chat(tmp_path):
    """07-b's example (and ``replay.NOT_FROM_HERE``'s "Ask in chat to put it
    on a schedule"): the schedule tools are offered, and the schedule made
    runs that recording in the Jarvis browser."""
    from ._fakes.jarvis_replay import NAME, setup

    app, platform, _host = _app(tmp_path)
    try:
        setup(platform, allow=False, schedule="unused")
        offered, cards, text = await _say(
            app, platform, "every Monday at 7, run my Export my weekly report recording in the Jarvis browser",
            [("schedule_create", {"name": "weekly-from-chat", "cron": "0 7 * * 1", "task": NAME,
                                  "payload": {"browser": "jarvis", "replay": NAME}})],
            turn_id="t-h19-07b-sched",
        )
        rec = platform.scheduler.get("weekly-from-chat")
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert "schedule_create" in offered, sorted(offered)
    assert rec is not None, text
    payload = rec.decoded_payload()
    assert payload.get("browser") == "jarvis" and payload.get("replay") == NAME, payload
