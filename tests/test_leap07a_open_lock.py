"""Next leaps 07-a: while the user has the Jarvis browser's window open, Jarvis
does nothing in it.

The sign-in window is a normal Edge window on the kept profile, for the USER.
While it is open every agent action in the Jarvis browser is refused with
"You have the Jarvis browser open." and the refusal is recorded (the ledger
row), through the real registry and the shipped tools.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlmodel import select

from iron_jarvis.browser.managed_backend import WINDOW_OPEN
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.tools.base import ToolContext

from ._fakes.jarvis_page_host import FakePageHost, button, install

SITE = "https://portal.example/account"


@pytest.fixture
def jarvis(platform):
    runtime = platform.jarvis_browser
    host = FakePageHost({SITE: ("Account", "Hello.", [button("e1", "Save")])})
    windows = install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    runtime.approval_resolver = lambda req: True
    yield platform, host, windows
    runtime.backend.shutdown()


def _ctx(platform, tmp_path, session_id: str = "s-lock") -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=ws, session_id=session_id, agent_run_id="r-lock",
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
    platform, host, windows = jarvis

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


def test_after_the_window_closes_jarvis_may_carry_on(jarvis, tmp_path):
    platform, host, windows = jarvis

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
    platform, host, windows = jarvis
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
    platform, host, windows = jarvis

    async def go():
        return await _invoke(platform, tmp_path, "jarvis_browser_open", {}, session_id="mcp:pane-9")

    res = asyncio.run(go())
    assert res.ok is False and windows == []
