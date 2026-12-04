"""Next leaps 07-a: the Jarvis browser's transport and its one acting path.

* Each of the 14 wire methods against a page host that stands in for Edge
  (``tests/_fakes/jarvis_page_host.py``); ``ManagedBackend`` is the shipped one.
* Every acting call in the Jarvis browser goes through the REAL
  ``_ActingTool.execute`` and the REAL registry, and consults the risk door
  exactly once (``browser_risk_decision`` spied, never replaced).
* The ``browser`` argument is part of an approval's signature: an OK given in
  one browser is never spent in the other.
* The idle close and the live view through an injected clock, never a sleep:
  the view never starts Edge, and Edge is closed after the idle minutes. The
  idle WATCHER itself (07-a review B3) runs with an injected waiter the test
  releases: it closes Edge by itself, with no ``idle_check`` call.
* The page reader's own refusal to type into a password or payment field
  (``content/managed.ts``, 07-a review B1) reaches the model as the password
  words; the Jarvis browser's refusals use its own remedy words (review S6).
"""

from __future__ import annotations

import asyncio
import json
import threading

import pytest

from iron_jarvis.browser import protocol as P
from iron_jarvis.browser import tools as T
from iron_jarvis.browser.errors import BrowserError
from iron_jarvis.browser.managed_backend import (
    IDLE_CHECK_S, IDLE_CLOSE_S, NO_PASSWORDS, SENSITIVE_FIELD_MARK, ManagedBackend,
)
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.permissions import DENY_FLOOR_TOOLS

from ._fakes.jarvis_page_host import (
    CHAT_TURN, FakePageHost, button, close_chat_turn, install, open_chat_turn, textbox,
)

SITE = "https://portal.example/account"
SITES = {SITE: ("Account", "Manage your account.", [button("e1", "Save"), textbox("e2", "Name")])}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _backend(tmp_path, clock=None, **kw) -> tuple[ManagedBackend, FakePageHost]:
    host = FakePageHost(SITES)
    backend = ManagedBackend(home=tmp_path, clock=clock or Clock(), **kw)
    install(backend, host)
    return backend, host


def _ctx(
    platform, tmp_path, *, session_id: str = "s-jarvis", run_id: str = "r-jarvis", turn_id: str = CHAT_TURN,
    cannot_ask: bool = False,
) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    return ToolContext(
        workspace=ws, session_id=session_id, agent_run_id=run_id, turn_id=turn_id, cannot_ask=cannot_ask,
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


class Waiter:
    """What the idle watcher awaits between two looks (``idle_wait``): each
    wait is counted and holds until the test releases it, so the REAL watcher
    runs with no real time passing."""

    def __init__(self) -> None:
        self.asked: list[float] = []
        self.entered = threading.Semaphore(0)
        self.gate = threading.Semaphore(0)

    async def __call__(self, seconds: float) -> None:
        self.asked.append(seconds)
        self.entered.release()
        await asyncio.to_thread(self.gate.acquire)

    def look(self) -> bool:
        """The watcher is waiting again (it finished its last look)."""
        return self.entered.acquire(timeout=10)


def test_the_idle_watcher_closes_edge_by_itself_after_the_idle_minutes(tmp_path):
    """07-a review B3: the watcher the backend starts with Edge, not a test's
    ``idle_check`` call, closes it; a look before the idle minutes leaves it."""
    clock = Clock()
    wait = Waiter()
    backend, host = _backend(tmp_path, clock, idle_wait=wait)

    async def _until_done(task):
        await asyncio.wait_for(asyncio.shield(task), 10)

    async def go():
        try:
            await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
            assert wait.look(), "Edge started and no idle watcher waited"
            clock.now += IDLE_CLOSE_S - 1
            wait.gate.release()
            assert wait.look(), "the watcher stopped looking before the idle minutes were up"
            early = (backend.connected, host.closed)
            clock.now += 2
            wait.gate.release()
            await backend._thread.run(_until_done(backend._watcher))
            return early, backend.connected, host.closed
        finally:
            for _ in range(4):
                wait.gate.release()
            backend.shutdown()

    early, connected, closed = asyncio.run(go())
    assert early == (True, 0), "the watcher closed Edge before the idle minutes"
    assert (connected, closed) == (False, 1), "the watcher did not close Edge after the idle minutes"
    assert wait.asked[0] == min(IDLE_CHECK_S, max(1.0, IDLE_CLOSE_S / 4))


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
    open_chat_turn(resolver)
    door: list = []
    real = T.browser_risk_decision

    def spy(*a, **kw):
        door.append(a[0] if a else kw.get("tool_name"))
        return real(*a, **kw)

    monkeypatch.setattr(T, "browser_risk_decision", spy)
    yield platform, host, door, asked
    close_chat_turn()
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


# --------------------------------------------------------------------------- #
# 07-a review: only from a chat-page turn; the Jarvis browser's own words
# --------------------------------------------------------------------------- #


def test_a_call_with_no_chat_turn_is_refused_before_anything_runs(jarvis, tmp_path):
    """The Jarvis browser is used only from a chat-page turn, where its cards
    can be answered: not from an agent run (its own resolver is no chat
    turn), not from a turn nobody registered, not from the POST lane."""
    from iron_jarvis.core import risk_door

    platform, host, door, asked = jarvis

    async def run_resolver(req, ctx, *, name, args):
        return True

    async def go():
        out = {}
        out["no turn"] = await platform.registry.invoke(
            "browser_read_page", {"browser": "jarvis"}, _ctx(platform, tmp_path, turn_id=""),
            platform.permissions, session_allow=["browser_read_page"],
        )
        previous = risk_door.register_session("s-agent", run_resolver)
        try:
            out["agent run"] = await platform.registry.invoke(
                "browser_navigate", {"url": SITE, "browser": "jarvis"},
                _ctx(platform, tmp_path, session_id="s-agent", turn_id=""),
                platform.permissions, session_allow=["browser_navigate"],
            )
        finally:
            risk_door.unregister_session("s-agent", run_resolver, restore=previous)
        out["post lane"] = await platform.registry.invoke(
            "browser_navigate", {"url": SITE, "browser": "jarvis"},
            _ctx(platform, tmp_path, cannot_ask=True), platform.permissions, session_allow=["browser_navigate"],
        )
        return out

    out = asyncio.run(go())
    for where, res in out.items():
        assert res.ok is False and res.output == T.JARVIS_NOT_HERE, (where, res.output)
    assert host.started == 0 and door == [] and asked == []


def test_the_page_readers_own_password_refusal_reaches_the_model_in_words(jarvis, tmp_path):
    """07-a review B1: the page reader refuses to type into a password or
    payment field it resolved itself (``content/managed.ts`` marks the
    failure); the model reads the password words, never a bare code."""
    platform, host, door, asked = jarvis
    real = host.page_call

    async def page_refuses(page, op, params):
        if op == "type_text":
            host.calls.append((op, dict(params)))
            return {"ok": False, "failure": {"code": "PERMISSION_DENIED", "fmt": {SENSITIVE_FIELD_MARK: True}}}
        return await real(page, op, params)

    host.page_call = page_refuses

    async def go():
        await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"})
        return await _invoke(
            platform, tmp_path, "browser_type", {"target": {"element_id": "e2"}, "text": "Ada", "browser": "jarvis"}
        )

    res = asyncio.run(go())
    assert res.ok is False
    assert NO_PASSWORDS in (res.output or ""), res.output


@pytest.mark.parametrize(
    "setting, call, code, words",
    [
        ("off", ("browser_navigate", {"url": SITE}), "BROWSER_ACCESS_OFF", "The Jarvis browser is off."),
        ("read_only", ("browser_click", {"target": {"element_id": "e1"}}), "READ_ONLY_MODE",
         "The Jarvis browser is set to Read pages only"),
    ],
)
def test_a_refusal_in_the_jarvis_browser_names_its_own_card(jarvis, tmp_path, setting, call, code, words):
    """07-a review S6: never Your browser's add-on or its Browser access."""
    platform, host, door, asked = jarvis
    platform.config.jarvis_browser_access = setting
    name, args = call

    async def go():
        return await _invoke(platform, tmp_path, name, {**args, "browser": "jarvis"})

    res = asyncio.run(go())
    assert res.ok is False and (res.error or "").startswith(f"{code}: {words}"), res.error
    for theirs in ("add-on", "Browser access", "chrome://extensions", "Interactive"):
        assert theirs not in (res.error or ""), (theirs, res.error)


def test_a_page_reader_error_in_the_jarvis_browser_names_its_own_status(jarvis, tmp_path):
    platform, host, door, asked = jarvis

    async def broken(page, op, params):
        return {"ok": False, "failure": {"code": "EXTENSION_ERROR", "fmt": {"detail": "reader gone"}}}

    async def go():
        await _invoke(platform, tmp_path, "browser_navigate", {"url": SITE, "browser": "jarvis"})
        host.page_call = broken
        return await _invoke(platform, tmp_path, "browser_read_page", {"browser": "jarvis"})

    res = asyncio.run(go())
    assert res.ok is False
    assert "The Jarvis browser reported an error: reader gone" in (res.error or ""), res.error
    assert "jarvis_browser_status" in (res.error or "")
    assert "chrome://extensions" not in (res.error or "") and "add-on" not in (res.error or "")


# --------------------------------------------------------------------------- #
# the real EdgePageHost's kept page worlds (07-a, the reviewer's round-5 note)
# --------------------------------------------------------------------------- #


class _WorldSession:
    """One CDP session of one page; it raises once its page is closed."""

    def __init__(self, page) -> None:
        self.page = page

    async def send(self, method, params=None):
        if self.page.closed:
            raise RuntimeError(f"Target page, context or browser has been closed ({self.page.name})")
        if method == "Page.getFrameTree":
            return {"frameTree": {"frame": {"id": "F", "loaderId": "L"}}}
        if method == "Page.createIsolatedWorld":
            return {"executionContextId": 7}
        if method == "Runtime.evaluate" and (params or {}).get("returnByValue"):
            return {"result": {"value": {"ok": True, "result": {"from": self.page.name}}}}
        return {}


class _WorldPage:
    def __init__(self, name: str) -> None:
        self.name = name
        self.closed = False


class _WorldContext:
    def __init__(self) -> None:
        self.pages: list[_WorldPage] = []
        self.sessions = 0

    async def new_cdp_session(self, page):
        self.sessions += 1
        return _WorldSession(page)


def _edge_host(tmp_path):
    from iron_jarvis.browser.managed_backend import EdgePageHost

    host = EdgePageHost(edge="", profile=tmp_path / "profile", reader="0")
    host._ctx = _WorldContext()
    return host


def test_a_page_that_closed_itself_leaves_no_kept_world(tmp_path):
    """A pop-up or a page that closed itself never passes through close_page:
    its kept world is dropped at the next read, so the next page never reuses
    its dead session."""
    host = _edge_host(tmp_path)
    popup, tab = _WorldPage("popup"), _WorldPage("tab")
    host._ctx.pages[:] = [popup, tab]

    async def go():
        first = await host.page_call(popup, "read_page", {})
        popup.closed = True
        host._ctx.pages.remove(popup)  # it closed itself: close_page never ran
        second = await host.page_call(tab, "read_page", {})
        return first, second

    first, second = asyncio.run(go())
    assert first["result"] == {"from": "popup"} and second["result"] == {"from": "tab"}
    assert [entry[0] for entry in host._worlds.values()] == [tab]


def test_a_kept_world_is_matched_by_its_page_never_by_its_id_alone(tmp_path):
    """The id of a closed page can be handed to a new page object: a kept
    world filed under that id but made for another page is never used."""
    host = _edge_host(tmp_path)
    gone, fresh = _WorldPage("gone"), _WorldPage("fresh")
    gone.closed = True
    host._ctx.pages[:] = [fresh]
    # the state an id reuse leaves behind: the dead page's world under the new page's id
    host._worlds[id(fresh)] = (gone, _WorldSession(gone), "F", "L", 7)

    async def go():
        return await host.page_call(fresh, "read_page", {})

    reply = asyncio.run(go())
    assert reply["result"] == {"from": "fresh"}
    assert host._worlds[id(fresh)][0] is fresh and host._ctx.sessions == 1


def test_an_open_page_keeps_its_world_between_reads(tmp_path):
    host = _edge_host(tmp_path)
    tab = _WorldPage("tab")
    host._ctx.pages[:] = [tab]

    async def go():
        await host.page_call(tab, "read_page", {})
        await host.page_call(tab, "read_page", {})

    asyncio.run(go())
    assert host._ctx.sessions == 1 and len(host._worlds) == 1
