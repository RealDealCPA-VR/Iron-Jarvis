"""Next leaps 07-a: the Jarvis browser asks once per site, by name.

* Default OFF: someone who does nothing gets one new card and nothing runs.
* A site with no row is asked about once, by name; a yes writes the row, a
  no writes nothing (the next try asks again).
* A site switched off is refused in words, with no card.
* A password or payment field is refused in words; nothing is typed and the
  typed text is in no row and no event. Typing needs a field the read saw: a
  css target, or a role and name that matched nothing, is refused in words
  (07-a review B1).
* A page reached without a yes (a redirect, the sign-in window) is not read.
* Iron Jarvis's own pages are refused; in a Local only chat nothing is opened.
* The card's routes: running with nobody there is refused; Forget forgets the
  row and clears the site's cookies and saved data (07-a review S5: the site,
  its sub-domains and its parent domains).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.browser import tools as T
from iron_jarvis.browser.jarvis_sites import JarvisSites
from iron_jarvis.browser.managed_backend import LOCAL_ONLY_OPEN_FIRST, cookie_domain_pattern, site_domains, site_origins
from iron_jarvis.core.config import Config
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import CHAT_TURN, FakePageHost, button, close_chat_turn, install, open_chat_turn, textbox

SITE = "https://portal.example/account"
OTHER = "https://login.other.example/signin"
TYPED = "typed-text-07a-never-kept"


@pytest.fixture
def jarvis(platform):
    runtime = platform.jarvis_browser
    host = FakePageHost({
        SITE: ("Account", "Hello.", [button("e1", "Save"),
                                    {**textbox("e2", "Password", field_type="password"), "css": "#pw"},
                                    textbox("e3", "Card", autocomplete="cc-number"), textbox("e4", "Name")]),
        OTHER: ("Sign in", "Sign in.", [button("e9", "Next")]),
    })
    install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    answers: list[bool] = []
    asked: list = []

    def resolver(req):
        asked.append(req)
        return answers.pop(0) if answers else True

    runtime.approval_resolver = resolver
    open_chat_turn(resolver)
    yield platform, host, asked, answers
    close_chat_turn()
    runtime.backend.shutdown()


def _ctx(platform, tmp_path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=ws, session_id="s-site", agent_run_id="r-site", turn_id=CHAT_TURN,
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )


async def _invoke(platform, tmp_path, name, args):
    return await platform.registry.invoke(
        name, args, _ctx(platform, tmp_path), platform.permissions, session_allow=[name]
    )


def _sites(platform) -> JarvisSites:
    return platform.jarvis_browser.sites


def test_off_by_default_and_nothing_runs():
    assert Config.model_fields["jarvis_browser_access"].default == "off"


def test_someone_who_does_nothing_starts_nothing(tmp_path):
    app = create_app(str(tmp_path))
    with TestClient(app) as c:
        state = c.get("/browser/jarvis").json()
        view = c.get("/browser/jarvis/view").json()
        backend = app.state.platform.jarvis_browser.backend
        running = backend.connected
    assert state["available"] is True and state["access"] == "off"
    assert state["sites"] == [] and state["running"] is False and state["window_open"] is False
    assert view["running"] is False and view["picture"] == ""
    assert running is False


def test_a_new_site_is_asked_about_once_by_name(jarvis, tmp_path):
    platform, host, asked, answers = jarvis

    async def go():
        a = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        b = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE + "?2", "browser": "jarvis"})
        return a, b

    a, b = asyncio.run(go())
    assert a.ok and b.ok, (a.error, b.error)
    assert len(asked) == 1, "the same site was asked about twice"
    assert asked[0].reason.startswith("Let the Jarvis browser open portal.example?")
    assert _sites(platform).access_of("portal.example") == "act"


def test_a_no_writes_nothing_and_the_next_try_asks_again(jarvis, tmp_path):
    platform, host, asked, answers = jarvis
    answers.extend([False, True])

    async def go():
        a = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        row = _sites(platform).access_of("portal.example")
        b = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        return a, row, b

    a, row, b = asyncio.run(go())
    assert a.ok is False and row is None
    assert ("goto", SITE) in host.calls and len(asked) == 2 and b.ok
    assert sum(1 for c in host.calls if c == ("goto", SITE)) == 1, "the refused navigation still went"


def test_a_site_switched_off_is_refused_in_words_with_no_card(jarvis, tmp_path):
    platform, host, asked, answers = jarvis
    _sites(platform).set_access("portal.example", "off")

    async def go():
        return await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})

    res = asyncio.run(go())
    assert res.ok is False and "switched off" in (res.output or "")
    assert asked == [] and ("goto", SITE) not in host.calls


def test_a_password_or_payment_field_is_refused_and_nothing_is_typed(jarvis, tmp_path):
    platform, host, asked, answers = jarvis

    async def go():
        await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"})
        pw = await _invoke(platform, tmp_path, "browser_type",
                           {"target": {"element_id": "e2"}, "text": TYPED, "browser": "jarvis"})
        card = await _invoke(platform, tmp_path, "browser_type",
                             {"target": {"element_id": "e3"}, "text": TYPED, "browser": "jarvis"})
        name = await _invoke(platform, tmp_path, "browser_type",
                             {"target": {"element_id": "e4"}, "text": "Ada", "browser": "jarvis"})
        return pw, card, name

    pw, card, name = asyncio.run(go())
    for res in (pw, card):
        assert res.ok is False and "never types into one" in (res.output or ""), res.output
    assert name.ok, name.error
    typed = [c for c in host.calls if c[0] == "type_text"]
    assert len(typed) == 1 and typed[0][1]["target"]["element_id"] == "e4"
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(ToolInvocation)))
    assert TYPED not in json.dumps([[r.args_json, r.output] for r in rows])
    assert TYPED not in json.dumps([e.payload for e in platform.event_bus.history], default=str)


def test_typing_into_a_field_the_read_did_not_see_is_refused(jarvis, tmp_path):
    """07-a review B1: a css target names no row the read saw, so nothing can
    tell a password field from a name field: refused in words, nothing typed.
    The same for a role and name that matched nothing; a role and name that
    matched the password field is the password refusal."""
    platform, host, asked, answers = jarvis

    async def go():
        await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"})
        out = {}
        for key, target in (
            ("css", {"css": "#pw"}),
            ("unmatched", {"role": "textbox", "name": "Nothing by this name"}),
            ("named password", {"role": "textbox", "name": "Password"}),
        ):
            out[key] = await _invoke(platform, tmp_path, "browser_type",
                                     {"target": target, "text": TYPED, "browser": "jarvis"})
        return out

    out = asyncio.run(go())
    assert out["css"].ok is False and out["css"].output == T.JARVIS_TYPE_UNREAD, out["css"].output
    assert out["unmatched"].ok is False and out["unmatched"].output == T.JARVIS_TYPE_UNREAD
    assert out["named password"].ok is False and "never types into one" in (out["named password"].output or "")
    assert [c for c in host.calls if c[0] == "type_text"] == [], "something was typed"
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(ToolInvocation)))
    assert TYPED not in json.dumps([[r.args_json, r.output] for r in rows])


def test_a_page_reached_without_a_yes_is_not_read(jarvis, tmp_path):
    platform, host, asked, answers = jarvis

    async def go():
        await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        page = host.pages()[-1]
        await host.goto(page, OTHER, 5)  # a redirect the site made, with no yes
        read = await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"})
        click = await _invoke(platform, tmp_path, "browser_click", {"target": {"element_id": "e9"}, "browser": "jarvis"})
        return read, click

    read, click = asyncio.run(go())
    assert read.ok is False and "has not been allowed to use login.other.example" in (read.output or "")
    assert click.ok is False
    assert not [c for c in host.calls if c[0] in ("read_page", "click") and "e9" in json.dumps(c[1])]


def test_iron_jarvis_own_pages_are_refused(jarvis, tmp_path):
    platform, host, asked, answers = jarvis

    async def go():
        return await _invoke(platform, tmp_path, "browser_navigate",
                             {"url": "http://127.0.0.1:8788/settings", "browser": "jarvis"})

    res = asyncio.run(go())
    assert res.ok is False
    assert not [c for c in host.calls if c[0] == "goto"]


def test_a_local_only_chat_opens_nothing_in_the_jarvis_browser(jarvis, tmp_path):
    from iron_jarvis.providers import egress

    platform, host, asked, answers = jarvis
    _sites(platform).set_access("portal.example", "act")

    async def go():
        token = egress.LOCAL_ONLY.set(egress.LocalOnlyScope(on=True))
        try:
            return await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"})
        finally:
            egress.LOCAL_ONLY.reset(token)

    res = asyncio.run(go())
    # 07-c: Local only work reads only a page from this PC or the network,
    # in an Edge behind the refusing proxy; none is open, so nothing starts.
    assert res.ok is False and res.output == LOCAL_ONLY_OPEN_FIRST, res.output
    assert host.started == 0


def test_the_card_never_turns_on_running_with_nobody_there(tmp_path):
    app = create_app(str(tmp_path))
    with TestClient(app) as c:
        refused = c.patch("/browser/jarvis/sites/portal.example", json={"access": "act", "unattended": True})
        made = c.patch("/browser/jarvis/sites/portal.example", json={"access": "act"})
        rows = c.get("/browser/jarvis").json()["sites"]
    assert refused.status_code == 400 and "nobody there" in refused.json()["detail"]
    assert made.status_code == 200 and made.json()["unattended"] is False
    assert [(r["host"], r["access"], r["unattended"]) for r in rows] == [("portal.example", "act", False)]


def test_forget_reaches_the_parent_domains_and_no_sibling():
    """07-a review S5: a sign-in cookie is often set on the parent domain
    (``.example.com`` for ``www.example.com``); Forget clears it, and the
    site's own sub-domains, and leaves a sibling site's own cookies."""
    assert site_domains("www.portal.example") == ["www.portal.example", "portal.example"]
    assert site_domains("127.0.0.1") == ["127.0.0.1"] and site_domains("intranet") == ["intranet"]
    pattern = cookie_domain_pattern("www.portal.example")
    for cleared in ("www.portal.example", ".www.portal.example", "a.www.portal.example",
                    "portal.example", ".portal.example"):
        assert pattern.match(cleared), cleared
    for kept in ("other.portal.example", "example", ".example", "evilportal.example",
                 "www.portal.example.evil", "xwww.portal.example"):
        assert not pattern.match(kept), kept
    assert set(site_origins("www.portal.example")) == {
        "https://www.portal.example", "http://www.portal.example", "https://portal.example", "http://portal.example",
    }


def test_remove_forgets_the_row_and_clears_the_site(tmp_path):
    app = create_app(str(tmp_path))
    with TestClient(app) as c:
        runtime = app.state.platform.jarvis_browser
        host = FakePageHost()
        install(runtime.backend, host)
        try:
            c.patch("/browser/jarvis/sites/portal.example", json={"access": "act"})
            gone = c.delete("/browser/jarvis/sites/portal.example")
            rows = c.get("/browser/jarvis").json()["sites"]
        finally:
            runtime.backend.shutdown()
    assert gone.status_code == 200 and gone.json() == {"host": "portal.example", "removed": True, "cleared": True}
    assert host.cleared == ["portal.example"] and rows == []
