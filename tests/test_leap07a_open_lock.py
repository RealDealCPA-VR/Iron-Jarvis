"""Next leaps 07-a: while the user has the Jarvis browser's window open, Jarvis
does nothing in it.

The sign-in window is a normal Edge window on the kept profile, for the USER.
While it is open every agent action in the Jarvis browser is refused with
"You have the Jarvis browser open." and the refusal is recorded (the ledger
row), through the real registry and the shipped tools. It is refused BEFORE
anything else: no site question is asked and no site row is written for a
call that cannot run (07-a review S4), and the same for a Local only chat.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlmodel import select

from iron_jarvis.browser.managed_backend import LOCAL_ONLY, WINDOW_OPEN
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import CHAT_TURN, FakePageHost, button, close_chat_turn, install, open_chat_turn

SITE = "https://portal.example/account"
NEW = "https://new.example/start"


@pytest.fixture
def jarvis(platform):
    runtime = platform.jarvis_browser
    host = FakePageHost({SITE: ("Account", "Hello.", [button("e1", "Save")])})
    windows = install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    asked: list = []

    def resolver(req):
        asked.append(req)
        return True

    runtime.approval_resolver = resolver
    open_chat_turn(resolver)
    yield platform, host, windows, asked
    close_chat_turn()
    runtime.backend.shutdown()


def _ctx(platform, tmp_path, session_id: str = "s-lock") -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=ws, session_id=session_id, agent_run_id="r-lock", turn_id=CHAT_TURN,
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )


async def _invoke(platform, tmp_path, name, args, **kw):
    return await platform.registry.invoke(
        name, args, _ctx(platform, tmp_path, **kw), platform.permissions, session_allow=[name]
    )


def _rows(platform, tool: str) -> list[ToolInvocation]:
    with session_scope(platform.engine) as db:
        return [r for r in db.exec(select(ToolInvocation)) if r.tool == tool]


def test_every_action_is_refused_and_recorded_while_the_window_is_open(jarvis, tmp_path):
    platform, host, windows, _asked = jarvis

    async def go():
        first = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        assert first.ok, first.error
        opened = await _invoke(platform, tmp_path, "jarvis_browser_open", {})
        assert opened.ok, opened.error
        calls_before = len(host.calls)
        out = {}
        for name, args in (
            ("browser_navigate", {"url": SITE + "?again", "browser": "jarvis"}),
            ("browser_read_page", {"browser": "jarvis"}),
            ("browser_list_tabs", {"browser": "jarvis"}),
            ("browser_screenshot", {"browser": "jarvis"}),
        ):
            out[name] = await _invoke(platform, tmp_path, name, args)
        status = await _invoke(platform, tmp_path, "jarvis_browser_status", {})
        return out, calls_before, status

    out, calls_before, status = asyncio.run(go())
    assert len(windows) == 1 and not windows[0].ended
    for name, res in out.items():
        assert res.ok is False, name
        assert "You have the Jarvis browser open." in (res.output or ""), (name, res.output)
        rows = _rows(platform, name)
        assert rows and "You have the Jarvis browser open." in rows[-1].output, name
    assert len(host.calls) == calls_before, "something reached the page while the window was open"
    assert host.alive() is False, "the automated Edge must be closed while the window holds the profile"
    assert "sign-in window is open" in (status.output or "")
    assert WINDOW_OPEN.startswith("You have the Jarvis browser open.")


@pytest.mark.parametrize("why", ["window", "local only"])
def test_a_call_that_cannot_run_asks_nothing_and_writes_no_site(jarvis, tmp_path, why):
    """07-a review S4: a page opened in a new tab, or a navigation, to a site
    with no row, while the window is open or the chat is Local only: refused
    in those words, with no site question and no row."""
    from iron_jarvis.providers import egress

    platform, host, windows, asked = jarvis
    words = WINDOW_OPEN if why == "window" else LOCAL_ONLY

    async def go():
        token = None
        if why == "window":
            await platform.jarvis_browser.backend.open_window()
        else:
            token = egress.LOCAL_ONLY.set(egress.LocalOnlyScope(on=True))
        try:
            return [
                await _invoke(platform, tmp_path, name, {"url": NEW, "browser": "jarvis"})
                for name in ("browser_create_tab", "browser_navigate")
            ]
        finally:
            if token is not None:
                egress.LOCAL_ONLY.reset(token)

    for res in asyncio.run(go()):
        assert res.ok is False and res.output == words, res.output
    assert asked == [], "a site question was asked for a call that could not run"
    assert platform.jarvis_browser.sites.access_of("new.example") is None
    assert not [c for c in host.calls if c[0] == "goto"]
    for name in ("browser_create_tab", "browser_navigate"):
        rows = _rows(platform, name)
        assert rows and words in (rows[-1].output or ""), name


def test_after_the_window_closes_jarvis_may_carry_on(jarvis, tmp_path):
    platform, host, windows, _asked = jarvis

    async def go():
        await platform.jarvis_browser.backend.open_window()
        refused = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        closed = await platform.jarvis_browser.backend.close_window()
        again = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        return refused, closed, again

    refused, closed, again = asyncio.run(go())
    assert refused.ok is False and closed is True
    assert windows[0].ended
    assert again.ok, again.error


def test_your_browser_is_untouched_by_the_jarvis_browser(jarvis, tmp_path):
    """Opening, using and closing the Jarvis browser never touches Your
    browser's runtime: its backend, its pairing and its access stay as they
    were."""
    platform, host, windows, _asked = jarvis
    yours = platform.browser
    before = (yours.backend, yours.pairing, yours.access(), yours.connected)

    async def go():
        await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        await platform.jarvis_browser.backend.open_window()
        await platform.jarvis_browser.backend.close_window()

    asyncio.run(go())
    assert (yours.backend, yours.pairing, yours.access(), yours.connected) == before
    assert yours.backend is not platform.jarvis_browser.backend
    assert yours.access() == "off", "the Jarvis browser's setting reached Your browser's"


def test_the_open_tool_is_refused_over_the_outward_connection(jarvis, tmp_path):
    platform, host, windows, _asked = jarvis

    async def go():
        return await _invoke(platform, tmp_path, "jarvis_browser_open", {}, session_id="mcp:pane-9")

    res = asyncio.run(go())
    assert res.ok is False and windows == []
