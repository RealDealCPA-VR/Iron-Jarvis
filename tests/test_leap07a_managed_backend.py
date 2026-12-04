"""Next leaps 07-a: the Jarvis browser's transport and its one acting path.

* Each of the 14 wire methods against a page host that stands in for Edge
  (``tests/_fakes/jarvis_page_host.py``); ``ManagedBackend`` is the shipped one.
* Every acting call in the Jarvis browser goes through the REAL
  ``_ActingTool.execute`` and the REAL registry, and consults the risk door
  exactly once (``browser_risk_decision`` spied, never replaced).
* The ``browser`` argument is part of an approval's signature: an OK given in
  one browser is never spent in the other.
* The idle close and the live view through an injected clock, never a sleep:
  the view never starts Edge, and Edge is closed after the idle minutes.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from iron_jarvis.browser import protocol as P
from iron_jarvis.browser import tools as T
from iron_jarvis.browser.errors import BrowserError
from iron_jarvis.browser.managed_backend import IDLE_CLOSE_S, ManagedBackend
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import DENY_FLOOR_TOOLS

from ._fakes.jarvis_page_host import FakePageHost, button, install, textbox

SITE = "https://portal.example/account"
SITES = {SITE: ("Account", "Manage your account.", [button("e1", "Save"), textbox("e2", "Name")])}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _backend(tmp_path, clock=None) -> tuple[ManagedBackend, FakePageHost]:
    host = FakePageHost(SITES)
    backend = ManagedBackend(home=tmp_path, clock=clock or Clock())
    install(backend, host)
    return backend, host


def _ctx(platform, tmp_path, *, session_id: str = "s-jarvis", run_id: str = "r-jarvis") -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=ws, session_id=session_id, agent_run_id=run_id,
        config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
    )


# --------------------------------------------------------------------------- #
# the 14 wire methods, against the shipped ManagedBackend
# --------------------------------------------------------------------------- #


def test_each_of_the_fourteen_methods_answers_in_the_add_ons_shape(tmp_path):
    backend, host = _backend(tmp_path)

    async def go() -> dict:
        out: dict = {}
        try:
            out["status"] = await backend.command(P.METHOD_STATUS)
            assert host.started == 0, "status must never start Edge"
            out["create_tab"] = await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
            tab = out["create_tab"]["tab_id"]
            out["list_tabs"] = await backend.command(P.METHOD_LIST_TABS)
            out["active_tab"] = await backend.command(P.METHOD_ACTIVE_TAB)
            out["read_page"] = await backend.command(P.METHOD_READ_PAGE, {"tab_id": tab})
            out["get_elements"] = await backend.command(P.METHOD_GET_ELEMENTS, {"tab_id": tab})
            out["screenshot"] = await backend.command(P.METHOD_SCREENSHOT, {"tab_id": tab})
            out["scroll"] = await backend.command(P.METHOD_SCROLL, {"tab_id": tab, "direction": "down"})
            out["click"] = await backend.command(P.METHOD_CLICK, {"tab_id": tab, "target": {"element_id": "e1"}})
            out["type_text"] = await backend.command(
                P.METHOD_TYPE_TEXT, {"tab_id": tab, "target": {"element_id": "e2"}, "text": "Ada"}
            )
            out["press_key"] = await backend.command(P.METHOD_PRESS_KEY, {"tab_id": tab, "key": "Tab"})
            out["navigate"] = await backend.command(P.METHOD_NAVIGATE, {"tab_id": tab, "url": SITE + "?2"})
            out["activate_tab"] = await backend.command(P.METHOD_ACTIVATE_TAB, {"tab_id": tab})
            out["close_tab"] = await backend.command(P.METHOD_CLOSE_TAB, {"tab_id": tab})
            return out
        finally:
            backend.shutdown()

    out = asyncio.run(go())
    assert set(out) == {
        "status", "create_tab", "list_tabs", "active_tab", "read_page", "get_elements",
        "screenshot", "scroll", "click", "type_text", "press_key", "navigate",
        "activate_tab", "close_tab",
    }
    assert len(out) == 14
    assert out["status"]["connected"] is False and out["status"]["browser_name"] == "Jarvis browser"
    assert out["create_tab"]["url"] == SITE and out["create_tab"]["title"] == "Account"
    tab = out["create_tab"]["tab_id"]
    assert [r["id"] for r in out["list_tabs"]["tabs"]] == [1, tab]
    assert out["active_tab"]["id"] == tab and out["active_tab"]["url"] == SITE
    assert out["read_page"]["snapshot_id"].startswith("snap_") and out["read_page"]["url"] == SITE
    assert [e["id"] for e in out["get_elements"]["elements"]] == ["e1", "e2"]
    assert out["screenshot"]["media_type"] == "image/png" and out["screenshot"]["data_b64"]
    assert out["scroll"]["scrolled_to"] == "down"
    assert out["click"]["clicked"]["element_id"] == "e1"
    assert out["type_text"]["typed_into"]["element_id"] == "e2"
    assert out["press_key"]["key"] == "Tab"
    assert out["navigate"]["url"] == SITE + "?2"
    assert out["activate_tab"]["activated"] is True
    assert out["close_tab"]["closed"] is True
    # The page reader got exactly the six page operations, each with the tab's
    # own id (as the add-on's background sends it), and every answer carries it.
    ops = [c[0] for c in host.calls if c[0] in ("read_page", "get_elements", "click", "type_text", "press_key", "scroll")]
    assert ops == ["read_page", "get_elements", "scroll", "click", "type_text", "press_key"]
    assert all(c[1].get("tab_id") == tab for c in host.calls if c[0] in ops)
    assert out["read_page"]["tab_id"] == tab and out["click"]["tab_id"] == tab
    assert host.started == 1


def test_a_page_reader_failure_comes_back_as_its_own_code(tmp_path):
    backend, host = _backend(tmp_path)

    async def go():
        try:
            await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
            await backend.command("unknown_method", {})
        finally:
            backend.shutdown()

    with pytest.raises(BrowserError) as err:
        asyncio.run(go())
    assert err.value.code == "EXTENSION_ERROR"


# --------------------------------------------------------------------------- #
# the idle close and the live view, by an injected clock
# --------------------------------------------------------------------------- #


def test_edge_closes_after_the_idle_minutes_and_not_before(tmp_path):
    clock = Clock()
    backend, host = _backend(tmp_path, clock)

    async def go():
        try:
            await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
            assert backend.connected is True
            clock.now += IDLE_CLOSE_S - 1
            early = await backend.idle_check()
            still = backend.connected
            clock.now += 2
            late = await backend.idle_check()
            return early, still, late, backend.connected
        finally:
            backend.shutdown()

    early, still, late, after = asyncio.run(go())
    assert (early, still) == (False, True), "closed before the idle minutes were up"
    assert (late, after) == (True, False), "not closed after the idle minutes"
    assert host.closed == 1


def test_the_live_view_never_starts_edge_and_never_counts_as_use(tmp_path):
    clock = Clock()
    backend, host = _backend(tmp_path, clock)

    async def go():
        try:
            off = await backend.view()
            started_by_view = host.started
            await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
            used = backend.last_used()
            clock.now += 100
            on = await backend.view()
            return off, started_by_view, on, used, backend.last_used()
        finally:
            backend.shutdown()

    off, started_by_view, on, used, after = asyncio.run(go())
    assert started_by_view == 0 and off["running"] is False and off["picture"] == ""
    assert on["running"] is True and on["picture"].startswith("data:image/jpeg;base64,")
    assert on["site"] == "https://portal.example", "the view names the site, never the path"
    assert after == used, "a view counted as use and would keep Edge open"


# --------------------------------------------------------------------------- #
# the one acting path, through the real registry
# --------------------------------------------------------------------------- #


@pytest.fixture
def jarvis(platform, tmp_path, monkeypatch):
    runtime = platform.jarvis_browser
    assert runtime is not None and runtime.name == "jarvis"
    host = FakePageHost(SITES)
    install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    asked: list = []

    def resolver(req):
        asked.append(req)
        return True

    runtime.approval_resolver = resolver
    door: list = []
    real = T.browser_risk_decision

    def spy(*a, **kw):
        door.append(a[0] if a else kw.get("tool_name"))
        return real(*a, **kw)

    monkeypatch.setattr(T, "browser_risk_decision", spy)
    yield platform, host, door, asked
    runtime.backend.shutdown()


async def _invoke(platform, tmp_path, name, args, allow=()):
    return await platform.registry.invoke(
        name, args, _ctx(platform, tmp_path), platform.permissions, session_allow=list(allow) or [name]
    )


def test_every_acting_call_in_the_jarvis_browser_consults_the_door_once(jarvis, tmp_path):
    platform, host, door, asked = jarvis

    async def go():
        out = []
        out.append(await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"}))
        out.append(await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"}))
        out.append(await _invoke(platform, tmp_path, "browser_click", {"target": {"element_id": "e1"}, "browser": "jarvis"}))
        out.append(await _invoke(platform, tmp_path, "browser_scroll", {"direction": "down", "browser": "jarvis"}))
        return out

    nav, read, click, scroll = asyncio.run(go())
    assert nav.ok, nav.error
    assert read.ok, read.error
    assert click.ok, click.error
    assert scroll.ok, scroll.error
    # One door call per ACTING call (navigate, click, scroll), none for the read.
    assert door == ["browser_navigate", "browser_click", "browser_scroll"]
    # The site was asked about once, by name, on the navigation's card.
    assert len(asked) == 1 and "portal.example" in asked[0].reason
    assert ("goto", SITE) in host.calls


def test_the_browser_is_part_of_the_approvals_signature(jarvis, tmp_path):
    """An OK for a click in Your browser is never spent in the Jarvis browser."""
    platform, host, door, asked = jarvis
    yours = T._SitedAction(kind="click", tab_id=1, site="https://portal.example", browser=T.YOURS)
    mine = T._SitedAction(kind="click", tab_id=1, site="https://portal.example", browser=T.JARVIS)
    assert json.dumps(yours.to_dict()) != json.dumps(mine.to_dict())
    assert mine.to_dict()["browser"] == "jarvis"

    queue = platform.jarvis_browser.approvals
    row = queue.create_request("r-jarvis", yours, "test")
    queue.approve(row.id)
    assert queue.approved_unconsumed("r-jarvis", mine) is None
    assert queue.approved_unconsumed("r-jarvis", yours) is not None


def test_the_signature_the_tool_writes_names_the_jarvis_browser(jarvis, tmp_path):
    platform, host, door, asked = jarvis

    async def go():
        await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})

    asyncio.run(go())
    stored = json.loads(asked[0].action_json)
    assert stored["browser"] == "jarvis" and stored["kind"] == "navigate"


def test_a_tab_grant_in_your_browser_never_covers_the_jarvis_browser(platform):
    yours = platform.browser
    yours.tab_grants.grant_all(True)
    try:
        assert yours.tab_grant_covers("browser_click", {"tab_id": 3}) is True
        assert yours.tab_grant_covers("browser_click", {"tab_id": 3, "browser": "jarvis"}) is False
        assert yours.grant_tab_for("browser_click", {"tab_id": 3, "browser": "jarvis"}) == ""
    finally:
        yours.tab_grants.grant_all(False)


def test_the_deny_floor_stands_in_the_jarvis_browser(jarvis, tmp_path):
    """The four page-acting tools stay on the deny floor: without the run's
    allow the registry refuses before the tool, in either browser."""
    platform, host, door, asked = jarvis
    assert {"browser_click", "browser_type", "browser_press_key", "browser_navigate"} <= set(DENY_FLOOR_TOOLS)
    platform.config.permissions["browser_navigate"] = "deny"

    async def go():
        return await platform.registry.invoke(
            "browser_navigate", {"url": SITE, "browser": "jarvis"}, _ctx(platform, tmp_path), platform.permissions
        )

    res = asyncio.run(go())
    assert res.ok is False
    assert door == [] and ("goto", SITE) not in host.calls


def test_the_jarvis_browser_is_off_until_it_is_turned_on(jarvis, tmp_path):
    platform, host, door, asked = jarvis
    platform.config.jarvis_browser_access = "off"
    platform.config.browser_access = "interactive"

    async def go():
        return await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})

    res = asyncio.run(go())
    assert res.ok is False and "BROWSER_ACCESS_OFF" in (res.error or "")
    assert host.started == 0 and door == []


def test_an_unknown_browser_is_refused_in_words(jarvis, tmp_path):
    platform, host, door, asked = jarvis

    async def go():
        return await _invoke(platform, tmp_path, "browser_read_page", {"browser": "firefox"})

    res = asyncio.run(go())
    assert res.ok is False and "There is no browser called" in (res.error or "")


def test_a_coding_tool_over_the_outward_connection_cannot_use_it(jarvis, tmp_path):
    platform, host, door, asked = jarvis

    async def go():
        return await platform.registry.invoke(
            "browser_read_page", {"browser": "jarvis"},
            _ctx(platform, tmp_path, session_id="mcp:pane-1"), platform.permissions,
            session_allow=["browser_read_page"],
        )

    res = asyncio.run(go())
    assert res.ok is False and "only from a chat in Iron Jarvis" in (res.error or "")
    assert host.started == 0


def test_a_lost_answer_is_an_unknown_outcome_never_a_retry(jarvis, tmp_path):
    platform, host, door, asked = jarvis

    async def go():
        first = await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        assert first.ok, first.error
        read = await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"})
        assert read.ok, read.error

        async def dies(page, op, params):
            host._alive = False
            raise RuntimeError("Target closed")

        host.page_call = dies
        return await _invoke(platform, tmp_path, "browser_click", {"target": {"element_id": "e1"}, "browser": "jarvis"})

    res = asyncio.run(go())
    assert res.ok is False
    assert isinstance(res.data, dict) and res.data.get("outcome") == "unknown"
    assert T.UNKNOWN_OUTCOME_MESSAGE in (res.output or "")
