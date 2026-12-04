"""Next leaps 07-a, review round 3: one card per page opened, no Allow that
could not run, and the ``browser`` argument only where it can run.

* A page opened in the Jarvis browser on a site with no row is ONE card that
  names the site ("Let the Jarvis browser open new.example?"); its "Allow
  once" writes the row and the tool asks nothing more. Before: the lane's
  once-only card, then the door's site question, back to back.
* A Jarvis browser call the tool would refuse whatever the answer (the
  Jarvis browser off, a site switched off, a page action on a site with no
  yes, typing into a field the read did not see or a password field) shows
  no card: it is refused in the tool's own words and recorded.
* The ``browser`` argument (yours / jarvis) is in what the model is shown
  only in a chat-page turn and only while the Jarvis browser is not off: not
  in the browser sidebar, not in the POST lane, not for someone who never
  turned it on.
* Only a chat-page turn is marked as one (``jarvis_here``): not a coding
  session's reply, a goal's try, the sidebar or a turn with no name.
* A tab on a site the user has not said yes to is listed by its site only.
* ``jarvis_browser_open`` opens nothing outside a chat-page turn.
* Round 4: no card either for a page action with no page open (Edge not
  running), typing with no read of the tab made before the call (by role and
  name too), a password field named with its snapshot, an id nobody read, a
  tab that is not there, or a look that failed; and the tool takes the same
  look before it starts Edge or reads a page itself.
* Round 5: every acting tool's answer and ledger row (switching to or
  closing a tab, a page opened that lands elsewhere, a click that takes the
  tab elsewhere, a refused or unanswered call) names a page on a site with
  no yes by its site only, as the tab list does.

Driven through ``/chat/stream`` and ``POST /chat`` (the real lanes, the real
registry, the real tools and door); only the model and the two browsers' far
ends (``FakeBackend``, ``FakePageHost``) are stand-ins.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.browser import protocol as P
from iron_jarvis.browser import tools as T
from iron_jarvis.browser.errors import BrowserErrorCode
from iron_jarvis.browser.jarvis_tools import NOT_HERE
from iron_jarvis.core import risk_door
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import ToolInvocation
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall

from ._fakes.jarvis_page_host import FakePageHost, button, install, textbox
from .test_approvals_office_v1247 import _asgi_post, _drive_stream
from .test_browser_actions_v1237 import _form_page, _peer
from .test_browser_tools_v1235 import FakeBackend

SITE = "https://portal.example/account"
NEW = "https://new.example/start"
OFF = "https://off.example/home"
PASSWORD_TEXT = "hunter-07a-review3"


def _app(tmp_path, *, jarvis: str = "interactive", yours: str = "interactive"):
    app = create_app(str(tmp_path))
    platform = app.state.platform
    platform.browser.backend = FakeBackend(_peer(_form_page()))
    platform.config.browser_access = yours
    runtime = platform.jarvis_browser
    host = FakePageHost({
        SITE: ("Account", "Manage your account.", [
            button("e1", "Save"), textbox("e2", "Name"), textbox("e3", "Password", field_type="password"),
        ]),
        NEW: ("New", "A new site.", [button("e9", "Next")]),
    })
    install(runtime.backend, host)
    platform.config.jarvis_browser_access = jarvis
    runtime.sites.set_access("portal.example", "act")
    return app, platform, host


def _stream(calls: list[tuple[str, dict]], seen: list, tools_seen: list | None = None):
    """A router.stream stub: one tool call per round, in order, then an
    answer. ``seen`` collects what the last round was shown; ``tools_seen``
    the tool definitions of every round."""
    rounds = {"n": 0}

    async def fake_stream(*, provider=None, model=None, system, messages, tools,
                          session_id=None, task_class=None, **kw):
        if tools_seen is not None:
            tools_seen.append(list(tools or []))
        i = rounds["n"]
        rounds["n"] += 1
        if i < len(calls):
            name, args = calls[i]
            resp = LLMResponse(text="", tool_calls=[ToolCall(id=f"c{i}", name=name, arguments=dict(args))])
        else:
            seen.extend(list(messages))
            resp = LLMResponse(text="Done.")
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    return fake_stream


def _body(turn_id: str, tools: list[str], *, mode: str = "approve_for_me", **extra) -> dict:
    return {
        "messages": [{"role": "user", "content": "do it in the Jarvis browser"}],
        "tools": tools, "turn_id": turn_id, "approval_mode": mode, **extra,
    }


def _tool_text(seen: list) -> str:
    return "\n".join(str(getattr(m, "content", "") or "") for m in seen if getattr(m, "role", "") == "tool")


def _rows(platform, tool: str) -> list[ToolInvocation]:
    with session_scope(platform.engine) as db:
        return [r for r in db.exec(select(ToolInvocation)) if r.tool == tool]


def _props(specs: list, name: str) -> dict:
    for spec in specs:
        if isinstance(spec, dict) and spec.get("name") == name:
            schema = spec.get("input_schema") or spec.get("parameters") or {}
            return dict(schema.get("properties") or {})
    raise AssertionError(f"{name} was not offered: {[s.get('name') for s in specs if isinstance(s, dict)]}")


# --------------------------------------------------------------------------- #
# one card per page opened, naming the site
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["once", "deny"])
async def test_a_page_opened_on_a_new_site_is_one_card_that_names_it(tmp_path, answer):
    app, platform, host = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_navigate", {"url": NEW, "browser": "jarvis"})], seen)
    cards: list[dict] = []

    async def decide(data):
        cards.append(dict(data))
        assert await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": answer}) == 200

    try:
        # The tab it navigates in: Edge is running, on a site the user allowed.
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        await asyncio.wait_for(_drive_stream(app, _body(f"t-07a-r3-new-{answer}", ["browser_navigate"]), decide), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert len(cards) == 1, [c.get("why") for c in cards]
    card = cards[0]
    assert card["why"] == "Let the Jarvis browser open new.example?", card["why"]
    assert card["once_only"] is True and card["can_always"] is False, card
    assert "portal.example" not in card["why"], "the card named the page it leaves"
    gotos = [c for c in host.calls if c == ("goto", NEW)]
    if answer == "once":
        assert platform.jarvis_browser.sites.access_of("new.example") == "act"
        assert gotos, "Allow once did not open the page"
    else:
        assert platform.jarvis_browser.sites.access_of("new.example") is None
        assert gotos == []
    assert risk_door.registered_turns() == []


# --------------------------------------------------------------------------- #
# no Allow that could not run
# --------------------------------------------------------------------------- #


CASES = {
    # The Jarvis browser is off (the default) while Your browser acts.
    "jarvis off": (
        {"jarvis": "off"}, [("browser_navigate", {"url": NEW, "browser": "jarvis"})],
        T.JARVIS_REMEDIES[BrowserErrorCode.BROWSER_ACCESS_OFF.value],
    ),
    # Read pages only, and a call that acts.
    "jarvis read only": (
        {"jarvis": "read_only"}, [("browser_navigate", {"url": NEW, "browser": "jarvis"})],
        T.JARVIS_REMEDIES[BrowserErrorCode.READ_ONLY_MODE.value],
    ),
    # Round 4 (the Handbook: Read pages only cannot open a page there).
    "jarvis read only, a new tab": (
        {"jarvis": "read_only"}, [("browser_create_tab", {"url": NEW, "browser": "jarvis"})],
        T.JARVIS_REMEDIES[BrowserErrorCode.READ_ONLY_MODE.value],
    ),
    "site switched off": (
        {}, [("browser_navigate", {"url": OFF, "browser": "jarvis"})],
        T.JARVIS_SITE_OFF.format(host="off.example"),
    ),
    "not a web page": (
        {}, [("browser_create_tab", {"url": "ftp://files.example/x", "browser": "jarvis"})],
        T.JARVIS_WEB_ONLY,
    ),
    "typing by css": (
        {}, [("browser_type", {"target": {"css": "#name"}, "text": "Ada", "browser": "jarvis"})],
        T.JARVIS_TYPE_UNREAD,
    ),
    "a role and name the read did not see": (
        {}, [
            ("browser_read_page", {"browser": "jarvis"}),
            ("browser_type", {"target": {"role": "textbox", "name": "Nickname"}, "text": "Ada", "browser": "jarvis"}),
        ],
        T.JARVIS_TYPE_UNREAD,
    ),
    "a password field": (
        {}, [
            ("browser_read_page", {"browser": "jarvis"}),
            ("browser_type", {"target": {"element_id": "e3"}, "text": PASSWORD_TEXT, "browser": "jarvis"}),
        ],
        T.JARVIS_NO_PASSWORDS,
    ),
    "a page action on a site with no yes": (
        {"forget": "portal.example"}, [("browser_click", {"target": {"role": "button", "name": "Save"}, "browser": "jarvis"})],
        T.JARVIS_SITE_UNKNOWN.format(host="portal.example"),
    ),
    "a page action on a site switched off": (
        {"switch_off": "portal.example"}, [("browser_press_key", {"key": "Enter", "browser": "jarvis"})],
        T.JARVIS_SITE_OFF.format(host="portal.example"),
    ),
    # Round 4 (the reviewer's two cases): Edge not running (never started,
    # or closed after its idle minutes), and a password field named by role
    # and name with no read of the tab.
    "a page action with no page open": (
        {"no_tab": True}, [("browser_click", {"target": {"role": "button", "name": "Save"}, "browser": "jarvis"})],
        T.JARVIS_NO_PAGE,
    ),
    "a password field by role and name with no read": (
        {}, [("browser_type", {"target": {"role": "textbox", "name": "Password"}, "text": PASSWORD_TEXT,
                               "browser": "jarvis"})],
        T.JARVIS_TYPE_UNREAD,
    ),
    "typing by element id with no read": (
        {}, [("browser_type", {"target": {"element_id": "e2"}, "text": "Ada", "browser": "jarvis"})],
        T.JARVIS_TYPE_UNREAD,
    ),
    "a form typing with no read": (
        {}, [("browser_fill_form", {"steps": [
            {"action": "type", "target": {"role": "textbox", "name": "Name"}, "text": "Ada"},
        ], "browser": "jarvis"})],
        T.JARVIS_TYPE_UNREAD,
    ),
    "a password field named with its snapshot": (
        {"read": True}, [("browser_type", {"target": {"element_id": "e3"}, "snapshot_id": "<snap>",
                                           "text": PASSWORD_TEXT, "browser": "jarvis"})],
        T.JARVIS_NO_PASSWORDS,
    ),
    "a click by an id nobody read": (
        {}, [("browser_click", {"target": {"element_id": "e1"}, "browser": "jarvis"})],
        BrowserErrorCode.STALE_SNAPSHOT.value,
    ),
    "a tab that is not there": (
        {}, [("browser_click", {"tab_id": 99, "target": {"role": "button", "name": "Save"}, "browser": "jarvis"})],
        BrowserErrorCode.TAB_NOT_FOUND.value,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(CASES))
async def test_a_jarvis_call_the_tool_would_refuse_shows_no_card(tmp_path, case):
    setup, calls, words = CASES[case]
    calls = [(name, dict(args)) for name, args in calls]
    app, platform, host = _app(tmp_path, jarvis=setup.get("jarvis", "interactive"))
    platform.jarvis_browser.sites.set_access("off.example", "off")
    seen: list = []
    cards: list[dict] = []

    async def allow(data):
        cards.append(dict(data))
        assert await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"}) == 200

    names = sorted({name for name, _a in calls})
    try:
        if setup.get("jarvis", "interactive") != "off" and not setup.get("no_tab"):
            await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        if setup.get("read"):
            snap = await platform.jarvis_browser.read_page_snapshot(None)
            calls = [
                (name, {**args, "snapshot_id": snap.snapshot_id} if args.get("snapshot_id") == "<snap>" else args)
                for name, args in calls
            ]
        if setup.get("forget"):
            platform.jarvis_browser.sites.delete(setup["forget"])
        if setup.get("switch_off"):
            platform.jarvis_browser.sites.set_access(setup["switch_off"], "off")
        platform.router.stream = _stream(calls, seen)
        before = list(host.calls)
        await asyncio.wait_for(_drive_stream(app, _body(f"t-07a-r3-{case[:12]}", names), allow), 60)
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert cards == [], f"{case}: a card for a call that could not run: {[c.get('why') for c in cards]}"
    assert words in _tool_text(seen), _tool_text(seen)
    acted = [c for c in host.calls[len(before):] if c[0] in ("goto", "click", "type_text", "press_key")]
    assert acted == [], acted
    if setup.get("no_tab"):
        assert host.started == 0, "Edge was started for a call that was refused"
    last = calls[-1][0]
    rows = _rows(platform, last)
    assert rows and words in (rows[-1].output or ""), [r.output for r in rows]
    assert PASSWORD_TEXT not in " ".join(str(r.args_json) + str(r.output) for r in rows)


# --------------------------------------------------------------------------- #
# the `browser` argument only where it can run
# --------------------------------------------------------------------------- #


def test_the_browser_argument_is_offered_only_in_a_chat_page_turn_with_the_jarvis_browser_on(tmp_path):
    app = create_app(str(tmp_path))
    platform = app.state.platform
    tool = platform.registry.get("browser_read_page")
    assert T.BROWSER_ARG not in tool.input_schema["properties"], "the class's own schema changed"

    def offered() -> bool:
        return T.BROWSER_ARG in (tool.spec()["input_schema"].get("properties") or {})

    for setting in ("off", "read_only", "interactive"):
        platform.config.jarvis_browser_access = setting
        assert not offered(), f"offered outside a chat-page turn ({setting})"
        token = T.set_jarvis_here(True)
        try:
            assert offered() is (setting != "off"), setting
        finally:
            T.reset_jarvis_here(token)


@pytest.mark.asyncio
async def test_the_chat_page_offers_it_and_the_sidebar_does_not(tmp_path):
    import iron_jarvis.daemon.routes.chat as chat_routes

    app, platform, host = _app(tmp_path)
    page_tools: list = []
    platform.router.stream = _stream([], [], page_tools)

    async def never(data):
        raise AssertionError(f"no card expected: {data}")

    await asyncio.wait_for(_drive_stream(app, _body("t-07a-r3-offer", ["browser_read_page"]), never), 60)
    assert T.BROWSER_ARG in _props(page_tools[0], "browser_read_page")

    # Someone who never turned the Jarvis browser on: the chat page's tool
    # definitions are what they were before 07-a.
    platform.config.jarvis_browser_access = "off"
    off_tools: list = []
    platform.router.stream = _stream([], [], off_tools)
    await asyncio.wait_for(_drive_stream(app, _body("t-07a-r3-offer-off", ["browser_read_page"]), never), 60)
    assert T.BROWSER_ARG not in _props(off_tools[0], "browser_read_page")
    platform.config.jarvis_browser_access = "interactive"

    side_tools: list = []
    platform.router.stream = _stream([], [], side_tools)
    body = chat_routes.ChatBody(messages=[{"role": "user", "content": "summarize this tab"}], turn_id="t-07a-r3-side")
    gen = await chat_routes.stream_chat_turn(
        platform, app.state.d._PERSONAS, body, arm_family=frozenset({"browser_read_page", "browser_click"}),
    )
    async for _chunk in gen:
        pass
    assert side_tools, "the sidebar's model was never called"
    assert T.BROWSER_ARG not in _props(side_tools[0], "browser_read_page")
    assert T.jarvis_here() is False


def test_the_post_lane_does_not_offer_it(tmp_path):
    app, platform, host = _app(tmp_path)
    tools_seen: list = []

    async def fake_complete(*, provider=None, model=None, system, messages, tools=None, **kw):
        from iron_jarvis.providers.router import RouteResult

        tools_seen.append(list(tools or []))
        return RouteResult(LLMResponse(text="Done."), "mock", "mock")

    platform.router.complete = fake_complete
    with TestClient(app) as client:
        r = client.post("/chat", json=_body("t-07a-r3-post", ["browser_read_page"]))
    assert r.status_code == 200, r.text
    assert tools_seen and T.BROWSER_ARG not in _props(tools_seen[0], "browser_read_page")


# --------------------------------------------------------------------------- #
# only a chat-page turn is marked as one
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind, kw, want",
    [
        ("chat page", {}, True),
        ("no name", {"turn_id": ""}, False),
        ("sidebar", {"arm_family": frozenset({"browser_read_page"})}, False),
        ("a pane cut to a few tools", {"tool_ceiling": frozenset({"browser_read_page"})}, False),
        ("a coding session's reply", {"reply_record": object()}, False),
        ("a goal's try", {"harness": "auto"}, False),
    ],
)
async def test_only_a_chat_page_turn_is_marked_as_one(tmp_path, monkeypatch, kind, kw, want):
    """``stream_chat_turn`` marks the turn around the whole stream (the turn
    and every task it starts read it) and clears it when the stream ends."""
    import iron_jarvis.daemon.routes.chat as chat_routes

    app = create_app(str(tmp_path))
    platform = app.state.platform
    marks: list[bool] = []

    async def read_in_a_task() -> bool:
        return T.jarvis_here()

    async def fake_chat_stream(*a, **k):
        marks.append(T.jarvis_here())
        # A task the turn starts (a tool round, the model pump) reads the same.
        marks.append(await asyncio.create_task(read_in_a_task()))
        yield "event: done\ndata: {}\n\n"

    monkeypatch.setattr(chat_routes, "chat_stream", fake_chat_stream)
    turn_id = kw.pop("turn_id", f"t-07a-r3-mark-{kind[:6]}")
    body = chat_routes.ChatBody(messages=[{"role": "user", "content": "hello"}], turn_id=turn_id)
    gen = await chat_routes.stream_chat_turn(platform, app.state.d._PERSONAS, body, **kw)
    async for _chunk in gen:
        pass
    assert marks == [want, want], (kind, marks)
    assert T.jarvis_here() is False, "the mark outlived the stream"


# --------------------------------------------------------------------------- #
# a tab on a site with no yes: its site only
# --------------------------------------------------------------------------- #


def test_a_tab_on_a_site_with_no_yes_is_listed_by_its_site_only(tmp_path):
    from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn
    from iron_jarvis.tools.base import ToolContext

    app, platform, host = _app(tmp_path)
    open_chat_turn(lambda req: True)
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = ToolContext(workspace=ws, session_id="s-r3", agent_run_id="r-r3", turn_id=CHAT_TURN,
                      config=platform.config, event_bus=platform.event_bus, engine=platform.engine)
    popup = "https://popup.example/offer?id=secret-07a"

    async def go():
        backend = platform.jarvis_browser.backend
        await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        await backend.command(P.METHOD_CREATE_TAB, {"url": popup})  # a page opened it, nobody said yes
        listed = await platform.registry.invoke(
            "browser_list_tabs", {"browser": "jarvis"}, ctx, platform.permissions, session_allow=["browser_list_tabs"])
        front = await platform.registry.invoke(
            "browser_get_active_tab", {"browser": "jarvis"}, ctx, platform.permissions,
            session_allow=["browser_get_active_tab"])
        return listed, front

    try:
        listed, front = asyncio.run(go())
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert listed.ok and front.ok, (listed.error, front.error)
    rows = {r["url"]: r for r in listed.data["tabs"]}
    assert rows["https://portal.example/account"]["title"] == "Account", "an allowed site lost its title"
    assert "https://popup.example" in rows and rows["https://popup.example"]["title"] is None, rows
    for text in (listed.output, front.output):
        assert "secret-07a" not in text and "/offer" not in text, text
        assert "Page at" not in text, "the title of a page nobody said yes to was shown"
    assert T.JARVIS_SITE_ONLY.format(n=1) in listed.output
    assert front.data["url"] == "https://popup.example"


# --------------------------------------------------------------------------- #
# the sign-in window opens only from a chat-page turn
# --------------------------------------------------------------------------- #


def test_the_open_tool_opens_nothing_outside_a_chat_page_turn(tmp_path):
    """A phone message (POST /chat) asking for the window: refused in words,
    and no window opens on the PC."""
    app, platform, host = _app(tmp_path)
    windows = []
    platform.jarvis_browser.backend._window_starter = lambda edge, profile: windows.append(1)
    seen: list = []
    stream = _stream([("jarvis_browser_open", {})], seen)

    async def fake_complete(*, provider=None, model=None, system, messages, tools=None, **kw):
        from iron_jarvis.providers.router import RouteResult

        final = None
        async for frame in stream(provider=provider, model=model, system=system, messages=messages,
                                  tools=tools, **kw):
            if frame.get("type") == "final":
                final = frame
        return RouteResult(final["response"], "mock", "mock")

    platform.router.complete = fake_complete
    with TestClient(app) as client:
        r = client.post("/chat", json=_body("t-07a-r3-open", ["jarvis_browser_open"]))
    assert r.status_code == 200, r.text
    assert windows == [], "a window opened on the PC from a message nobody there sent"
    assert NOT_HERE in _tool_text(seen), _tool_text(seen)


def test_the_post_lane_offers_no_browser_tool_for_the_jarvis_browser_alone(tmp_path):
    """Your browser off, the Jarvis browser on: the POST lane, where the
    Jarvis browser is never used, offers no browser tool at all (as before
    07-a); the chat page offers them (the test above)."""
    app, platform, host = _app(tmp_path, yours="off")
    tools_seen: list = []

    async def fake_complete(*, provider=None, model=None, system, messages, tools=None, **kw):
        from iron_jarvis.providers.router import RouteResult

        tools_seen.append(list(tools or []))
        return RouteResult(LLMResponse(text="Done."), "mock", "mock")

    platform.router.complete = fake_complete
    with TestClient(app) as client:
        r = client.post("/chat", json=_body("t-07a-r3-post-off", ["browser_read_page"]))
    assert r.status_code == 200, r.text
    names = {str(s.get("name")) for s in tools_seen[0] if isinstance(s, dict)}
    assert "browser_read_page" not in names, names


def _direct_ctx(platform, tmp_path, turn_id: str):
    from iron_jarvis.tools.base import ToolContext

    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    return ToolContext(workspace=ws, session_id="s-r3", agent_run_id="r-r3", turn_id=turn_id,
                       config=platform.config, event_bus=platform.event_bus, engine=platform.engine)


def test_a_turn_with_a_resolver_that_is_not_the_chat_pages_is_refused(tmp_path):
    """A coding session's reply or a goal's try registers a resolver for its
    turn too; without the chat page's mark the Jarvis browser refuses it in
    words, and nothing starts."""
    app, platform, host = _app(tmp_path)
    risk_door.register_turn("t-07a-r3-build", lambda req: True)
    ctx = _direct_ctx(platform, tmp_path, "t-07a-r3-build")

    async def go():
        return await platform.registry.invoke(
            "browser_read_page", {"browser": "jarvis"}, ctx, platform.permissions,
            session_allow=["browser_read_page"])

    try:
        res = asyncio.run(go())
    finally:
        risk_door.unregister_turn("t-07a-r3-build")
        platform.jarvis_browser.backend.shutdown()
    assert res.ok is False and res.output == T.JARVIS_NOT_HERE, res.output
    assert host.started == 0


def test_the_doors_site_question_names_the_destination_only(tmp_path):
    """When the door itself asks (a call no lane card asked about), its
    question names the site being opened, never the page being left."""
    from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn

    app, platform, host = _app(tmp_path)
    reasons: list[str] = []

    def resolver(req):
        reasons.append(str(req.reason))
        return True

    platform.jarvis_browser.approval_resolver = resolver
    open_chat_turn(resolver)
    ctx = _direct_ctx(platform, tmp_path, CHAT_TURN)

    async def go():
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        return await platform.registry.invoke(
            "browser_navigate", {"url": NEW, "browser": "jarvis"}, ctx, platform.permissions,
            session_allow=["browser_navigate"])

    try:
        res = asyncio.run(go())
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert res.ok, res.error
    assert reasons == ["Let the Jarvis browser open new.example?"], reasons


# --------------------------------------------------------------------------- #
# round 4: one look, read by the lane before a card and by the tool before
# it starts anything
# --------------------------------------------------------------------------- #


def test_the_tool_takes_the_same_look_before_it_starts_anything(tmp_path):
    """07-a review, round 4: called through the registry with a yes for
    everything (no lane in front of it), the tool refuses what the lane
    refuses, before it starts Edge or reads a page itself: a page action or
    a form with no page open, typing with no read of the tab (by role and
    name too, which the tool would otherwise read the page to find), and a
    tab that is not there."""
    from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn

    app, platform, host = _app(tmp_path)
    asked: list[str] = []

    def resolver(req):
        asked.append(str(req.reason))
        return True

    platform.jarvis_browser.approval_resolver = resolver
    open_chat_turn(resolver)
    ctx = _direct_ctx(platform, tmp_path, CHAT_TURN)
    form = {"steps": [{"action": "type", "target": {"role": "textbox", "name": "Name"}, "text": "Ada"}]}

    async def call(name, args):
        return await platform.registry.invoke(
            name, {**args, "browser": "jarvis"}, ctx, platform.permissions, session_allow=[name])

    async def go():
        out = {}
        out["click, no page"] = await call("browser_click", {"target": {"role": "button", "name": "Save"}})
        out["form, no page"] = await call("browser_fill_form", form)
        started = host.started
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        out["type by name, no read"] = await call(
            "browser_type", {"target": {"role": "textbox", "name": "Password"}, "text": PASSWORD_TEXT})
        out["form, no read"] = await call("browser_fill_form", form)
        out["no such tab"] = await call("browser_click", {"tab_id": 99, "target": {"role": "button", "name": "Save"}})
        return out, started

    try:
        out, started = asyncio.run(go())
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert started == 0, "Edge was started for a page action with no page open"
    assert out["click, no page"].output == T.JARVIS_NO_PAGE, out["click, no page"].output
    assert out["form, no page"].output == T.JARVIS_NO_PAGE, out["form, no page"].output
    assert out["type by name, no read"].output == T.JARVIS_TYPE_UNREAD, out["type by name, no read"].output
    assert out["form, no read"].output == T.JARVIS_TYPE_UNREAD, out["form, no read"].output
    assert BrowserErrorCode.TAB_NOT_FOUND.value in (out["no such tab"].output or "")
    assert not any(r.ok for r in out.values())
    assert [c for c in host.calls if c[0] in ("read_page", "click", "type_text")] == [], host.calls
    assert asked == [], "the door asked about a call the tool refuses"


def test_typing_where_the_plan_read_the_page_itself_is_refused(tmp_path):
    """Round 4: the tool's gate after its plan follows the same rule
    (``_jarvis_site_gate``): a field found by a read the plan made itself is
    not a field read before the call. ``prepare_action`` says when it read."""
    from iron_jarvis.tools.base import ToolResult

    app, platform, host = _app(tmp_path)
    runtime = platform.jarvis_browser
    tool = platform.registry.get("browser_type")._jarvis_bound()
    name = {"role": "textbox", "name": "Name"}

    async def go():
        await runtime.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        first = await runtime.prepare_action(None, target=name)
        second = await runtime.prepare_action(None, target=name)
        return first, second, await T._jarvis_site_gate(tool, {}, first, {}), await T._jarvis_site_gate(tool, {}, second, {})

    try:
        first, second, after_own_read, after_read = asyncio.run(go())
    finally:
        runtime.backend.shutdown()
    assert first.read_first is True and second.read_first is False
    assert isinstance(after_own_read, ToolResult) and after_own_read.output == T.JARVIS_TYPE_UNREAD
    assert after_read == "", after_read


@pytest.mark.asyncio
async def test_a_look_that_fails_refuses_the_call(tmp_path, monkeypatch):
    """Round 4: a look the lane could not finish refuses the call in words
    (never a card for a call nobody could judge)."""
    app, platform, host = _app(tmp_path)

    async def broken(self, args):
        raise RuntimeError("the look failed")

    monkeypatch.setattr(T._ActingTool, "_jarvis_look", broken)
    got = await T.jarvis_precheck(
        platform.registry.get("browser_click"), "browser_click",
        {"target": {"role": "button", "name": "Save"}, "browser": "jarvis"}, chat_page=True,
    )
    assert got.refusal == T.JARVIS_CHECK_FAILED and got.ask_site == "", got


def test_a_look_at_the_tabs_that_gets_no_answer_is_refused(tmp_path, monkeypatch):
    """Round 4: the Jarvis browser's thread did not answer the look at its
    tabs (``ManagedBackend.peek_tab``): refused in words, never carded."""
    from iron_jarvis.browser.managed_backend import NO_ANSWER

    app, platform, host = _app(tmp_path)
    backend = platform.jarvis_browser.backend

    async def no_answer(tab_id):
        raise RuntimeError("no answer")

    async def go():
        await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        monkeypatch.setattr(backend, "_peek", no_answer)
        return await T.jarvis_precheck(
            platform.registry.get("browser_click"), "browser_click",
            {"target": {"role": "button", "name": "Save"}, "browser": "jarvis"}, chat_page=True,
        )

    try:
        got = asyncio.run(go())
    finally:
        backend.shutdown()
    assert NO_ANSWER in got.refusal, got


# --------------------------------------------------------------------------- #
# round 5: a page on a site with no yes is named by its site only in every
# acting tool's answer and ledger row, not only in the tab list
# --------------------------------------------------------------------------- #

POPUP = "https://popup.example/private/path?code=r5-code-07a"
POPUP_TITLE = "Popup Title r5"


def _leaks(text: str) -> list[str]:
    return [bit for bit in (POPUP_TITLE, "/private", "r5-code-07a") if bit in text]


def _stored(platform, tool: str) -> str:
    """Every field of every ledger row for ``tool``, as one string."""
    rows = _rows(platform, tool)
    assert rows, f"no ledger row for {tool}"
    return "\n".join(" ".join(str(v) for v in r.model_dump().values()) for r in rows)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["switch", "close", "navigate", "open", "click", "allowed", "no site"])
async def test_an_acting_tool_names_a_page_with_no_yes_by_its_site_only(tmp_path, case):
    """07-a review, round 5: switching to or closing a tab on a site with no
    yes (a pop-up), a page gone to or opened in a new tab on an allowed site
    that lands on another one, and a click that takes the tab there: the answer the model reads
    and the ledger row keep that page's site only, with no title, and say
    so. A page with no site (``data:``) is named by its kind, never by the
    address the model asked for. A page on an allowed site keeps its title
    and address."""
    app, platform, host = _app(tmp_path)
    host.sites[POPUP] = (POPUP_TITLE, "popup text", [])
    backend = platform.jarvis_browser.backend
    real_goto, real_call = host.goto, host.page_call

    async def redirecting_goto(page, url, timeout_s):
        landing = {SITE + "/go": POPUP, SITE + "/data": "data:text/html,r5-code-07a"}
        await real_goto(page, landing.get(url, url), timeout_s)

    async def navigating_click(page, op, params):
        reply = await real_call(page, op, params)
        if op == "click":
            await real_goto(page, POPUP, 5)
            reply["result"].update({"url": POPUP, "navigated": True})
        return reply

    host.goto, host.page_call = redirecting_goto, navigating_click
    allowed = "https://portal.example/other"
    seen: list = []
    try:
        await backend.command(P.METHOD_CREATE_TAB, {"url": SITE})
        popup_tab = None
        if case in ("switch", "close"):
            popup_tab = (await backend.command(P.METHOD_CREATE_TAB, {"url": POPUP}))["tab_id"]
        name, args = {
            "switch": ("browser_activate_tab", {"tab_id": popup_tab}),
            "close": ("browser_close_tab", {"tab_id": popup_tab}),
            "navigate": ("browser_navigate", {"url": SITE + "/go"}),
            "open": ("browser_create_tab", {"url": SITE + "/go"}),
            "click": ("browser_click", {"target": {"role": "button", "name": "Save"}}),
            "allowed": ("browser_navigate", {"url": allowed}),
            "no site": ("browser_navigate", {"url": SITE + "/data"}),
        }[case]
        platform.router.stream = _stream([(name, {**args, "browser": "jarvis"})], seen)

        async def allow(data):
            assert await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"}) == 200

        await asyncio.wait_for(_drive_stream(app, _body(f"t-07a-r5-{case.replace(' ', '-')}", [name]), allow), 60)
    finally:
        backend.shutdown()
    text = _tool_text(seen)
    stored = _stored(platform, name)
    assert [r.ok for r in _rows(platform, name)] == [True], text
    if case == "allowed":
        assert f"Page at {allowed}" in text and allowed in stored, text
        assert T.JARVIS_PAGE_SITE_ONLY not in text, text
        return
    assert _leaks(text) == [], text
    assert _leaks(stored) == [], stored
    if case == "no site":
        assert "is now at data: " in text and SITE + "/data" not in text, text
    else:
        assert "https://popup.example" in text, text
    assert T.JARVIS_PAGE_SITE_ONLY in text and T.JARVIS_PAGE_SITE_ONLY in stored, text
    assert "Account" not in text.split("Page:")[-1], "the page left was named beside the page reached"


def test_a_refused_or_unanswered_call_from_a_tab_with_no_yes_names_it_by_its_site_only(tmp_path):
    """Round 5: a page opened from a tab on a site with no yes that the user
    refuses, and one whose answer was lost, name the tab's page (the page
    they would leave) by its site only, in the answer, its data and the
    ledger row."""
    from ._fakes.jarvis_page_host import CHAT_TURN, close_chat_turn, open_chat_turn

    app, platform, host = _app(tmp_path)
    host.sites[POPUP] = (POPUP_TITLE, "popup text", [])

    def resolver(req):
        return "new.example" not in str(req.reason)

    platform.jarvis_browser.approval_resolver = resolver
    open_chat_turn(resolver)
    ctx = _direct_ctx(platform, tmp_path, CHAT_TURN)
    real_goto = host.goto

    async def unanswered_goto(page, url, timeout_s):
        if url == SITE:
            raise TimeoutError("Timeout 30000ms exceeded")  # Playwright's, by name
        await real_goto(page, url, timeout_s)

    host.goto = unanswered_goto

    async def go():
        await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": POPUP})
        out = {}
        for key, url in (("refused", NEW), ("lost", SITE)):
            out[key] = await platform.registry.invoke(
                "browser_navigate", {"url": url, "browser": "jarvis"}, ctx, platform.permissions,
                session_allow=["browser_navigate"])
        return out

    try:
        out = asyncio.run(go())
    finally:
        close_chat_turn()
        platform.jarvis_browser.backend.shutdown()
    assert out["refused"].ok is False and out["refused"].data["status"] == "denied", out["refused"].output
    assert out["lost"].ok is False and out["lost"].data.get("outcome") == "unknown", out["lost"].output
    for key, res in out.items():
        assert _leaks(res.output or "") == [], (key, res.output)
        assert "(https://popup.example)" in res.output and T.JARVIS_PAGE_SITE_ONLY in res.output, (key, res.output)
        assert res.data.get("url") == "https://popup.example", (key, res.data)
        assert _leaks(str(res.data)) == [], (key, res.data)
    assert _leaks(_stored(platform, "browser_navigate")) == []
