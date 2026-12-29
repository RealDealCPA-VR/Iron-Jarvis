"""Every destination gate reads a web address the way the browser will.

Python's ``urlsplit`` does not end a site's name at ``\\``; a browser (the
WHATWG URL rules) does, for http, https, ws, wss, ftp and file. So
``https://evil.example\\@allowed.example/`` OPENS evil.example while a check
built on ``urlsplit`` read allowed.example: the site question, the computer-use
domain allowlist and the "a page on this computer asks" / "Iron Jarvis's own
pages are refused" checks were all judged on another site than the one that
opened. These tests pin the one shared reading (``browser/url_host``) at every
gate, and that the address handed to the browser is the address judged.
"""

from __future__ import annotations

import pytest

from iron_jarvis.browser import protocol as P
from iron_jarvis.browser.errors import BrowserError, BrowserErrorCode
from iron_jarvis.browser.jarvis_sites import host_of
from iron_jarvis.browser.risk import own_app_refusal
from iron_jarvis.computeruse.base import Action
from iron_jarvis.computeruse.policy import ComputerUsePolicy

OWN_PORTS = (8787, 8788)

# --------------------------------------------------------------------------- #
# The gates: each reads the host the browser goes to
# --------------------------------------------------------------------------- #

#: (address as the model wrote it, the host a browser opens)
BROWSER_READS = [
    ("https://evil.example\\@allowed.example/x", "evil.example"),
    ("https:\\\\evil.example", "evil.example"),
    ("https:\\\\evil.example\\path", "evil.example"),
    ("https:/evil.example/", "evil.example"),
    ("https:evil.example/", "evil.example"),
    ("https://evil.exa\tmple/", "evil.example"),
    ("https://evil.exa\nmple/", "evil.example"),
    ("https://evil.exa\r\nmple/", "evil.example"),
    ("\x00 https://evil.example/ \x1f", "evil.example"),
    ("HTTPS://EVIL.example/", "evil.example"),
]


@pytest.mark.parametrize(("url", "host"), BROWSER_READS)
def test_the_site_table_reads_the_host_the_browser_opens(url: str, host: str) -> None:
    assert host_of(url) == host


@pytest.mark.parametrize(("url", "host"), BROWSER_READS)
def test_the_computer_use_allowlist_reads_the_host_the_browser_opens(url: str, host: str) -> None:
    allowed_only = ComputerUsePolicy(enabled=True, domain_allowlist=["allowed.example"])
    evil_only = ComputerUsePolicy(enabled=True, domain_allowlist=["evil.example"])
    assert ComputerUsePolicy._host(url) == host
    assert allowed_only.domain_allowed(url) is False
    assert evil_only.domain_allowed(url) is True


def test_a_backslash_cannot_smuggle_a_navigation_past_the_allowlist() -> None:
    policy = ComputerUsePolicy(
        enabled=True, domain_allowlist=["allowed.example"], action_allowlist=["navigate"]
    )
    decision = policy.check(Action(kind="navigate", value="https://evil.example\\@allowed.example/"), None)
    assert decision.allowed is False
    ok = policy.check(Action(kind="navigate", value="https://allowed.example/page"), None)
    assert ok.allowed is True


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8787\\@example.com/",
        "http://localhost:8788\\@example.com/approvals",
        "http:\\\\127.0.0.1:8787",
        "http:\\\\localhost:8788\\approvals",
        "http:/127.0.0.1:8787/",
        "http://127.0.0.1:87\t87/",
        "http://local\nhost:8788/",
        "http://%6c%6fcalhost:8788/",
        "http://127.1:8787/",
    ],
)
def test_iron_jarvis_own_pages_are_known_however_the_address_is_spelled(url: str) -> None:
    assert P.own_app_page(url, OWN_PORTS) is True
    assert P.local_page_kind(url) == "loopback"
    refusal = own_app_refusal(url)
    assert refusal is not None
    assert refusal.code == BrowserErrorCode.UNSUPPORTED_PAGE.value
    # The card names this computer, never the decoy after the backslash.
    assert "example.com" not in refusal.message


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1:3000\\@example.com/", "http:\\\\localhost:3000", "http://[::1]:5000\\@example.com/"],
)
def test_a_page_on_this_computer_still_asks_whatever_follows_a_backslash(url: str) -> None:
    assert P.local_page_kind(url) == "loopback"
    assert P.own_app_page(url, OWN_PORTS) is False


def test_page_origin_names_the_site_the_browser_opens() -> None:
    assert P.page_origin("https://evil.example\\@allowed.example/") == "https://evil.example"
    assert P.page_origin("http:\\\\127.0.0.1:8787\\x") == "http://127.0.0.1:8787"
    assert P.page_site_words("http://127.0.0.1:8787\\@example.com/") == "127.0.0.1:8787"


# --------------------------------------------------------------------------- #
# The way in: the address sent is the address judged
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("url", "sent"),
    [
        ("https://evil.example\\@allowed.example/x", "https://evil.example/@allowed.example/x"),
        ("https:\\\\evil.example", "https://evil.example"),
        ("https://evil.exa\tmple/", "https://evil.example/"),
        ("  https://evil.example/a\nb  ", "https://evil.example/ab"),
    ],
)
def test_navigate_and_new_tab_send_the_address_the_gates_judged(url: str, sent: str) -> None:
    nav = P.navigate_params(url, 7)
    tab = P.create_tab_params(url)
    assert nav["url"] == sent
    assert tab["url"] == sent
    # Python's own reading of what is SENT now agrees with every gate.
    from urllib.parse import urlsplit

    assert urlsplit(nav["url"]).hostname == host_of(url) == host_of(nav["url"])


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret-word@allowed.example/",
        "https://allowed.example@evil.example/",
        "http://%6c%6fcalhost:8788/",
        "https://allowed.example:99999/",
        "https://:443/",
        "https://",
    ],
)
def test_an_address_that_reads_two_ways_is_refused_in_plain_words(url: str) -> None:
    for build in (lambda: P.navigate_params(url), lambda: P.create_tab_params(url)):
        with pytest.raises(BrowserError) as caught:
            build()
        assert caught.value.code == BrowserErrorCode.NAVIGATION_FAILED.value
        assert "Nothing was opened" in caught.value.message
        # A password typed into an address is never repeated in the refusal.
        assert "secret-word" not in caught.value.message
        assert "@" not in caught.value.message


def test_any_number_of_slashes_after_a_web_scheme_still_names_the_site() -> None:
    # A browser skips every slash after https:, so this IS nothing-here.example:
    # sent as written, and judged as that site by every gate.
    url = "https:///nothing-here.example/x"
    assert P.navigate_params(url)["url"] == url
    assert host_of(url) == "nothing-here.example"
    assert ComputerUsePolicy._host(url) == "nothing-here.example"


def test_a_closed_scheme_hidden_by_a_line_break_is_still_refused() -> None:
    with pytest.raises(BrowserError) as caught:
        P.navigate_params("chro\nme://settings")
    assert caught.value.code == BrowserErrorCode.UNSUPPORTED_PAGE.value


# --------------------------------------------------------------------------- #
# Ordinary addresses are untouched
# --------------------------------------------------------------------------- #

ORDINARY = [
    "https://www.google.com/search?q=buy+a+b%20c&x=1#frag",
    "https://example.com:8443/path/to?q=a\\b#frag\\x",
    "http://localhost:3000/app",
    "http://[::1]:8000/",
    "http://[2001:db8::1]/x",
    "https://xn--exmple-4nf.com/",
    "https://sub.example.co.uk/a/b/c.html",
]


@pytest.mark.parametrize("url", ORDINARY)
def test_ordinary_addresses_pass_unchanged(url: str) -> None:
    assert P.navigate_params(url)["url"] == url
    assert P.create_tab_params(url)["url"] == url


def test_file_url_is_cleaned_but_refused_for_navigation() -> None:
    # C21-C5 / C17-A10: sent_address cleans file: without crashing, while
    # navigate_params/create_tab_params enforce the http(s) allowlist.
    url = "file:///C:/Users/someone/page.html"
    assert P.sent_address(url) == url
    for build in (lambda: P.navigate_params(url), lambda: P.create_tab_params(url)):
        with pytest.raises(BrowserError) as caught:
            build()
        assert caught.value.code == BrowserErrorCode.UNSUPPORTED_PAGE.value


def test_ordinary_hosts_and_origins_read_as_before() -> None:
    assert host_of("https://Example.COM:8443/a?b=c") == "example.com"
    assert host_of("https://www.google.com/search?q=a@b") == "www.google.com"
    assert host_of("about:blank") == ""
    assert host_of("data:text/html,hi") == ""
    assert P.page_origin("https://Bank.Example:443/a?b=c#d") == "https://bank.example"
    assert P.page_origin("http://localhost:3000/x") == "http://localhost:3000"
    assert P.page_origin("http://[::1]:8000/") == "http://[::1]:8000"
    assert P.page_origin("file:///C:/x.html") == "file://"
    assert P.own_app_page("http://localhost:8787/", OWN_PORTS) is True
    assert P.own_app_page("http://localhost:3000/", OWN_PORTS) is False
    assert P.own_app_page("https://example.com:8787/", OWN_PORTS) is False
    assert P.local_page_kind("localhost:3000") == "loopback"
    assert P.local_page_kind("file:///C:/x.html") == "file"
    assert P.local_page_kind("https://example.com/") == ""
    assert ComputerUsePolicy._host("example.com/path") == "example.com"
    assert ComputerUsePolicy._host("http://[::1]:8000/") == "::1"
    assert P.create_tab_params(None) == {"active": True}


# --------------------------------------------------------------------------- #
# The real tools: the risk door reads the address the browser opens
# --------------------------------------------------------------------------- #


def _door_runtime():
    from tests.test_browser_actions_v1237 import (
        ActRuntime,
        FakeApprovals,
        FakeTab,
        ScriptedBrowser,
        _peer,
    )

    page = ScriptedBrowser([FakeTab(id=7, title="Bank", url="https://bank.test/", text="Bank.", active=True)])
    approvals = FakeApprovals()
    return ActRuntime(_peer(page), policy=ComputerUsePolicy(), approvals=approvals), approvals


@pytest.mark.parametrize(
    "url",
    [
        "https://bank.test/transfer",
        # A browser drops tabs and line breaks: each of these OPENS /transfer,
        # so the door's word scan must read "transfer" in it too.
        "https://bank.test/trans\tfer",
        "https://bank.test/trans\nfer",
        "https://bank.test/tra\r\nnsfer",
    ],
)
@pytest.mark.parametrize("tool_name", ["navigate", "create_tab"])
def test_the_real_tools_ask_before_opening_a_transfer_page_however_it_is_spelled(
    tmp_path, url: str, tool_name: str
) -> None:
    from iron_jarvis.browser.tools import BrowserCreateTabTool, BrowserNavigateTool
    from tests.test_browser_actions_v1237 import _ctx, _run, _sent

    runtime, approvals = _door_runtime()
    tool = BrowserNavigateTool(runtime) if tool_name == "navigate" else BrowserCreateTabTool(runtime)
    method = P.METHOD_NAVIGATE if tool_name == "navigate" else P.METHOD_CREATE_TAB
    result = _run(tool, _ctx(tmp_path), {"url": url})

    assert not result.ok, (tool_name, url)
    assert "approval required" in (result.error or ""), result.error
    assert "transfer" in (result.error or "").lower(), result.error
    assert _sent(runtime, method) == [], "the page opened before the user said yes"
    assert len(approvals.rows) == 1


@pytest.mark.parametrize("tool_name", ["navigate", "create_tab"])
def test_the_real_tools_open_an_ordinary_page_without_asking(tmp_path, tool_name: str) -> None:
    from iron_jarvis.browser.tools import BrowserCreateTabTool, BrowserNavigateTool
    from tests.test_browser_actions_v1237 import _ctx, _run, _sent

    runtime, approvals = _door_runtime()
    tool = BrowserNavigateTool(runtime) if tool_name == "navigate" else BrowserCreateTabTool(runtime)
    method = P.METHOD_NAVIGATE if tool_name == "navigate" else P.METHOD_CREATE_TAB
    result = _run(tool, _ctx(tmp_path), {"url": "https://bank.test/acc\tounts?q=1"})

    assert result.ok, result.error
    assert approvals.rows == []
    sent = _sent(runtime, method)
    assert len(sent) == 1 and sent[0]["url"] == "https://bank.test/accounts?q=1"


def test_the_new_tab_look_judges_the_cleaned_address() -> None:
    from iron_jarvis.browser.tools import BrowserCreateTabTool

    runtime, _approvals = _door_runtime()
    tool = BrowserCreateTabTool(runtime)
    assert tool.jarvis_destination({"url": "https:\\\\evil.exa\tmple\\x"}) == "https://evil.example/x"
    with pytest.raises(BrowserError) as caught:
        tool.jarvis_destination({"url": "https://user:pw@allowed.example/"})
    assert caught.value.code == BrowserErrorCode.NAVIGATION_FAILED.value
    with pytest.raises(BrowserError) as own:
        tool.jarvis_destination({"url": "http://127.0.0.1:8787\\@example.com/"})
    assert own.value.code == BrowserErrorCode.UNSUPPORTED_PAGE.value
