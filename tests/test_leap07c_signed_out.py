"""Next leaps 07-c review: D-07.4 on the path where a run browses with nobody
there. When a site has signed the Jarvis browser out, the run stops and tells
the person to sign in ("Needs you: sign in to <site>", the site the run was
SENT to), never hands the model a login form as if it were the page (a false
Done), and never asks for a yes for the sign-in site.

Driven through the REAL scheduler, orchestrator, agent runtime, registry,
browser tools and ``ManagedBackend``; only the model and Edge are doubles.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.browser import unattended as U

from ._fakes.jarvis_page_host import FakePageHost, button, install, textbox
from .test_leap07c_free_browsing import _call, _fire, _schedule, asks, ledger, ops

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

INBOX = "https://mail.example/inbox"
SAME_HOST_LOGIN = "https://mail.example/login"
WELCOME = "https://mail.example/welcome"
PROVIDER = "https://id.example/signin"

SITES = {
    INBOX: ("Inbox", "Signed in as Sam. You have 3 new messages.", [button("e1", "Archive")]),
    SAME_HOST_LOGIN: ("Sign in", "Sign in to Mail.", [textbox("p1", "Password", field_type="password")]),
    # No sign-in word in the address: only its password field shows it.
    WELCOME: ("Welcome", "Welcome back.", [textbox("p2", "Password", field_type="password")]),
    PROVIDER: ("Sign in", "Sign in with your account.", [textbox("p3", "Password", field_type="password")]),
}


class RedirectingHost(FakePageHost):
    """A page host whose addresses can send the browser elsewhere (a site
    that signed the browser out sends it to its sign-in page)."""

    def __init__(self, sites, redirects: dict[str, str]) -> None:
        super().__init__(sites)
        self.redirects = dict(redirects)

    async def goto(self, page, url, timeout_s):
        await super().goto(page, self.redirects.get(url, url), timeout_s)


@pytest.fixture
def make(tmp_path):
    made = []

    def _make(redirects: dict[str, str]):
        from iron_jarvis.daemon.app import create_app

        platform = create_app(str(tmp_path / f"home{len(made)}")).state.platform
        host = RedirectingHost(SITES, redirects)
        install(platform.jarvis_browser.backend, host)
        platform.config.jarvis_browser_access = "interactive"
        platform.jarvis_browser.sites.set_access("mail.example", "read")
        made.append(platform)
        return platform, host

    yield _make
    for platform in made:
        platform.jarvis_browser.backend.shutdown()


def _run(platform, name, steps, *, between=None):
    """The scripted model; ``between(i)`` runs before turn ``i`` (a page
    script moving the page between two calls)."""
    from iron_jarvis.providers.adapters.base import LLMResponse

    state = {"n": 0}

    async def fake_stream(*, system=None, messages=None, tools=None, **kw):
        i = state["n"]
        state["n"] += 1
        if between is not None:
            between(i)
        if i < len(steps):
            resp = LLMResponse(text="", tool_calls=list(steps[i]))
        else:
            resp = LLMResponse(text="Done.")
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    platform.router.stream = fake_stream
    return asyncio.run(_fire(platform, name))


def test_a_sign_in_page_on_the_same_site_stops_the_run(make):
    """MUTATION (red): drop the ``after_call`` look in ``_bound_execute`` ->
    the open succeeds, the model reads the login form and the run ends Done."""
    platform, host = make({INBOX: SAME_HOST_LOGIN})
    name = _schedule(platform)
    row = _run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
    ])
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [("browser_navigate", False)], [
        (r.tool, r.ok, r.output[:160]) for r in rows
    ]
    assert rows[0].output == U.SIGNED_OUT.format(host="mail.example"), rows[0].output
    assert row.outcome == "needs_you", row.outcome
    assert "Needs you: sign in to mail.example" in str(row.summary or ""), row.summary
    assert asks(platform, row.id) == 0
    assert "read_page" not in ops(host)


def test_a_password_field_on_a_page_read_stops_the_run(make):
    """The address names no sign-in, the page read shows a password field.
    MUTATION (red): pass no elements to the look (``elements = ()``) -> the
    read succeeds and the run ends Done."""
    platform, _host = make({INBOX: WELCOME})
    name = _schedule(platform)
    row = _run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
    ])
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [("browser_navigate", True), ("browser_read_page", False)], [
        (r.tool, r.ok, r.output[:160]) for r in rows
    ]
    assert rows[1].output == U.SIGNED_OUT.format(host="mail.example"), rows[1].output
    assert row.outcome == "needs_you"


def test_a_sign_in_page_on_another_site_names_the_site_the_run_was_sent_to(make):
    """The site sends the browser to an identity provider: the words say sign
    in to mail.example, never "let the Jarvis browser read id.example".
    MUTATION (red): name the page's own site in ``signed_out`` -> the words
    name id.example."""
    platform, _host = make({INBOX: PROVIDER})
    name = _schedule(platform)
    row = _run(platform, name, [[_call("n1", "browser_navigate", url=INBOX)]])
    (stop,) = ledger(platform, row.id)
    assert stop.output == U.SIGNED_OUT.format(host="mail.example"), stop.output
    assert "id.example" not in stop.output
    assert row.outcome == "needs_you"
    assert platform.jarvis_browser.sites.get("id.example") is None


def test_a_page_moved_to_a_sign_in_site_after_the_open_is_told_as_sign_in(make):
    """A page script moves the open page to the provider between two calls;
    the next read is judged on the provider's page, which has no yes: the run
    is told to sign in to mail.example, not to give id.example a yes.
    MUTATION (red): drop the sign-in branch in ``consent_words`` -> the words
    are ``NO_YES`` for id.example."""
    platform, host = make({})

    def between(i):
        if i == 1:
            host._pages[0].url = PROVIDER

    name = _schedule(platform)
    row = _run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
    ], between=between)
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [("browser_navigate", True), ("browser_read_page", False)], [
        (r.tool, r.ok, r.output[:160]) for r in rows
    ]
    assert rows[1].output == U.SIGNED_OUT.format(host="mail.example"), rows[1].output
    assert row.outcome == "needs_you"


def test_a_signed_in_page_is_not_a_sign_in_page(make):
    """The control: the inbox itself reads, and the run ends Done."""
    platform, _host = make({})
    name = _schedule(platform)
    row = _run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
    ])
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [("browser_navigate", True), ("browser_read_page", True)]
    assert row.outcome == "completed", row.outcome
