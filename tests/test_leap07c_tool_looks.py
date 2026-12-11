"""Next leaps 07-c review: the browser tools' OWN consent looks, reached
without the registry.

The registry's look (``unattended.judge``) comes first in a run; these are
the looks behind it that make "a lift is never the only check" true:

* the SECOND look, ``unattended.consent_words`` inside ``_bound_execute``,
  before the tool starts anything (a read of a page has no other);
* the THIRD look, ``_run_site_stop``, read off the page the acting tool's plan
  resolved (it catches a page that moved after the earlier looks);
* the password or payment field: never typed into in a run with nobody there.

Each test calls the tool's ``execute`` directly with
``ToolContext(jarvis_run=True)``, as a run's call reaches it once the
registry let it through. Only Edge (``FakePageHost``) is a double.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.browser import unattended as U
from iron_jarvis.daemon.app import create_app
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import FakePageHost, button, install, textbox

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(120)]

INBOX = "https://mail.example/inbox"
SHOP = "https://shop.example/cart"
SIGN_UP = "https://forms.example/join"

SITES = {
    INBOX: ("Inbox", "Signed in as Sam.", [button("e1", "Archive")]),
    SHOP: ("Cart", "Your cart.", [button("e8", "Next page")]),
    SIGN_UP: ("Join", "Join us.", [textbox("t1", "Name"), textbox("p1", "Choose a password", field_type="password")]),
}


@pytest.fixture
def jb(tmp_path):
    platform = create_app(str(tmp_path / "home")).state.platform
    runtime = platform.jarvis_browser
    host = FakePageHost(SITES)
    install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    yield platform, host
    runtime.backend.shutdown()


def _ctx(platform) -> ToolContext:
    return ToolContext(workspace=".", session_id="s-looks", agent_run_id="r", config=platform.config,
                       event_bus=platform.event_bus, engine=platform.engine, jarvis_run=True)


def _exec(platform, name, args):
    tool = platform.registry.get(name)
    return asyncio.run(tool.execute(dict(args), _ctx(platform)))


def _open(platform, url, host_name):
    """Open ``url`` in the run (its site at act + nobody there), then leave
    the site's row as the test sets it."""
    platform.jarvis_browser.sites.set_unattended(host_name, True)
    res = _exec(platform, "browser_navigate", {"url": url})
    assert res.ok, res.error


def _ops(host):
    return [c[0] for c in host.calls]


# --------------------------------------------------------------------------- #
# the second look (``_bound_execute``)
# --------------------------------------------------------------------------- #


def test_a_page_read_on_a_site_whose_yes_was_taken_back_is_stopped_by_the_tool(jb):
    """MUTATION (red): drop the ``consent_words`` look in ``_bound_execute``
    -> the page is read."""
    platform, host = jb
    _open(platform, INBOX, "mail.example")
    platform.jarvis_browser.sites.set_access("mail.example", "off")
    before = _ops(host).count("read_page")
    res = _exec(platform, "browser_read_page", {})
    assert not res.ok and U.is_stop(res), (res.ok, res.error)
    assert res.error == U.SITE_OFF.format(host="mail.example"), res.error
    assert _ops(host).count("read_page") == before


def test_an_open_of_a_site_with_no_yes_is_stopped_by_the_tool(jb):
    platform, host = jb
    res = _exec(platform, "browser_navigate", {"url": SHOP})
    assert not res.ok and res.error == U.NO_YES.format(host="shop.example"), res.error
    assert host.started == 0 and "goto" not in _ops(host)


@pytest.mark.parametrize("access,unattended,words", [
    ("read", False, U.READ_ONLY_SITE),
    ("act", False, U.NOT_NOBODY_THERE),
])
def test_an_act_outside_the_sites_yes_is_stopped_by_the_tool(jb, access, unattended, words):
    platform, host = jb
    _open(platform, INBOX, "mail.example")
    platform.jarvis_browser.sites.set_access("mail.example", access)
    platform.jarvis_browser.sites.set_unattended("mail.example", unattended)
    if access == "read":
        platform.jarvis_browser.sites.set_access("mail.example", "read")
    row = platform.jarvis_browser.sites.get("mail.example")
    assert (row["access"], bool(row["unattended"])) == (access, unattended), row
    res = _exec(platform, "browser_click", {"target": {"element_id": "e1"}})
    assert not res.ok and U.is_stop(res), (res.ok, res.error)
    assert res.error == words.format(host="mail.example"), res.error
    assert "click" not in _ops(host)


# --------------------------------------------------------------------------- #
# the third look (``_run_site_stop``): the page moved after the earlier looks
# --------------------------------------------------------------------------- #


def test_an_act_on_a_page_that_moved_after_the_look_is_stopped_off_the_plan(jb, monkeypatch):
    """The earlier looks saw the inbox (a site that may run with nobody
    there); by the time the click's plan resolved its page, a script had
    moved the tab to shop.example, which may only be read. MUTATION (red):
    ``_run_site_stop`` returns None -> the click lands on shop.example."""
    platform, host = jb
    platform.jarvis_browser.sites.set_access("shop.example", "read")
    _open(platform, INBOX, "mail.example")
    # The page moves: the real page is now the cart (which it may read)...
    page = host.pages()[0]
    page.url, page.title, page.text = SHOP, "Cart", "Your cart."
    page.elements = [dict(e) for e in SITES[SHOP][2]]
    page.version += 1
    read = _exec(platform, "browser_read_page", {})
    assert read.ok, read.error
    # ...while the look before the tool starts still sees the inbox.
    backend = platform.jarvis_browser.backend
    real_peek = backend.peek_tab

    async def stale_peek(tab_id=None):
        tab, _url = await real_peek(tab_id)
        return tab, INBOX

    monkeypatch.setattr(backend, "peek_tab", stale_peek)
    res = _exec(platform, "browser_click", {"target": {"element_id": "e8"}})
    assert not res.ok and U.is_stop(res), (res.ok, res.error)
    assert res.error == U.READ_ONLY_SITE.format(host="shop.example"), res.error
    assert "click" not in _ops(host)


# --------------------------------------------------------------------------- #
# a password or payment field
# --------------------------------------------------------------------------- #


def test_a_password_field_is_never_typed_into_with_nobody_there(jb):
    """On a site at act that may run with nobody there, typing into a
    password field the read saw stops the run (the tool's look refuses it;
    in a run that refusal is a stop). MUTATION (red): drop the password
    branch in ``unattended.after_call`` -> a plain refusal the model may work
    around, not a stop."""
    platform, host = jb
    _open(platform, SIGN_UP, "forms.example")
    # The page was read by other work (a run's own read of a page with a
    # password field ends the run as signed out, ``test_leap07c_signed_out``):
    # the snapshot is the browser's, so the run may name its fields.
    asyncio.run(platform.jarvis_browser.read_page_snapshot(None, None))
    typed = _exec(platform, "browser_type", {"target": {"element_id": "p1"}, "text": "not-a-secret"})
    assert not typed.ok and U.is_stop(typed), (typed.ok, typed.error)
    assert typed.error == U.risky(U.PASSWORD_FIELD), typed.error
    assert "type_text" not in _ops(host)
    # The control: the name field on the same page is typed into.
    ok = _exec(platform, "browser_type", {"target": {"element_id": "t1"}, "text": "Sam"})
    assert ok.ok, ok.error
    assert _ops(host).count("type_text") == 1


def test_a_field_the_page_reader_refuses_as_a_password_field_stops_the_run(jb, monkeypatch):
    """The read saw a plain box; by the time of typing the page had made it a
    password field, and the page reader's own look refused it
    (``content/managed.ts``). In a run that refusal is a stop too. MUTATION
    (red): drop the password branch in ``unattended.after_call`` -> a plain
    refusal."""
    platform, host = jb
    _open(platform, SIGN_UP, "forms.example")
    asyncio.run(platform.jarvis_browser.read_page_snapshot(None, None))
    real = host.page_call

    async def refusing(page, op, params):
        if op == "type_text":
            host.calls.append(("refused_type_text", dict(params)))
            return {"ok": False, "failure": {"code": "PERMISSION_DENIED", "fmt": {"sensitive_field": True}}}
        return await real(page, op, params)

    monkeypatch.setattr(host, "page_call", refusing)
    typed = _exec(platform, "browser_type", {"target": {"element_id": "t1"}, "text": "Sam"})
    assert not typed.ok and U.is_stop(typed), (typed.ok, typed.error)
    assert typed.error == U.risky(U.PASSWORD_FIELD), typed.error
    assert "type_text" not in _ops(host) and "refused_type_text" in _ops(host)
