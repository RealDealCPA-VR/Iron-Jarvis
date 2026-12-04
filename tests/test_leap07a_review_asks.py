"""Next leaps 07-a (review B2, S4): a change in the Jarvis browser asks every
time, through the REAL chat lanes.

* No earlier answer covers a click, typing, a key, a form or a page opened in
  the Jarvis browser, where the user is signed in: not "for this conversation"
  given on a Your-browser card in the same reply, not a kept grant
  (``granted_tools``), not **Don't ask**, **Auto** or **Accept edits**. Each
  call shows its own once-only card whose reason is
  ``ASK_RULES["jarvis_browser"]``, and "Allow once" lets exactly that call go.
* The POST lane cannot show a card: it refuses such a call in words.
* While the Jarvis browser's window is open, or in a Local only chat, the
  stream lane shows no card for a Jarvis browser call (no question while the
  user signs in) and the call is refused in those words and recorded.

Driven through ``/chat/stream`` consumed as it streams (the real lane, the
real registry, the real tools and risk door); only the model and the two
browsers' far ends (``FakeBackend``, ``FakePageHost``) are stand-ins.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.browser import protocol as P
from iron_jarvis.browser import tools as T
from iron_jarvis.browser.managed_backend import LOCAL_ONLY, WINDOW_OPEN
from iron_jarvis.core import auto_approve as A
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
JARVIS_CLICK = {"target": {"role": "button", "name": "Save"}, "browser": "jarvis"}
JARVIS_WHY = A.ASK_RULES["jarvis_browser"]


def _app(tmp_path):
    app = create_app(str(tmp_path))
    platform = app.state.platform
    platform.browser.backend = FakeBackend(_peer(_form_page()))
    platform.config.browser_access = "interactive"
    runtime = platform.jarvis_browser
    host = FakePageHost({SITE: ("Account", "Manage your account.", [button("e1", "Save"), textbox("e2", "Name")])})
    windows = install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    runtime.sites.set_access("portal.example", "act")
    return app, platform, host, windows


def _stream(calls: list[tuple[str, dict]], seen: list):
    """A router.stream stub: one tool call per round, in order, then an
    answer. ``seen`` collects what the last round was shown."""
    rounds = {"n": 0}

    async def fake_stream(*, provider=None, model=None, system, messages, tools,
                          session_id=None, task_class=None, **kw):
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


def _body(turn_id: str, tools: list[str], *, mode: str = "approve_for_me",
          text: str = "do it in the Jarvis browser", **extra) -> dict:
    return {
        "messages": [{"role": "user", "content": text}],
        "tools": tools, "turn_id": turn_id, "approval_mode": mode, **extra,
    }


def _in_jarvis(card: dict) -> bool:
    return str((card.get("args") or {}).get("browser") or "") == "jarvis"


def _jarvis_clicks(host: FakePageHost) -> list:
    return [c for c in host.calls if c[0] == "click"]


def _tool_text(seen: list) -> str:
    return "\n".join(str(getattr(m, "content", "") or "") for m in seen if getattr(m, "role", "") == "tool")


async def _open_jarvis_tab(platform) -> None:
    await platform.jarvis_browser.backend.command(P.METHOD_CREATE_TAB, {"url": SITE})


def test_each_change_in_the_jarvis_browser_is_one_that_asks_every_time():
    """The one predicate both lanes read: a click, typing, a key press, a
    form fill and a page opened, in the Jarvis browser; never the same call
    in Your browser, never a read."""
    changes = [
        ("browser_navigate", {"url": SITE}), ("browser_click", {"target": {"element_id": "e1"}}),
        ("browser_type", {"target": {"element_id": "e2"}, "text": "Ada"}), ("browser_press_key", {"key": "Enter"}),
        ("browser_fill_form", {"steps": []}), ("browser_create_tab", {"url": SITE}),
    ]
    for name, args in changes:
        assert T.jarvis_asks_every_time(name, {**args, "browser": "jarvis"}), name
        assert not T.jarvis_asks_every_time(name, {**args, "browser": "yours"}), name
        assert not T.jarvis_asks_every_time(name, args), name
    for name in ("browser_read_page", "browser_list_tabs", "browser_screenshot", "browser_get_status"):
        assert not T.jarvis_asks_every_time(name, {"browser": "jarvis"}), name
    assert not T.jarvis_asks_every_time("browser_create_tab", {"browser": "jarvis"}), "an empty tab opens no site"


@pytest.mark.asyncio
async def test_a_conversation_answer_in_your_browser_does_not_cover_the_jarvis_browser(tmp_path):
    """The reviewer's case: "for this conversation" on a Your-browser click,
    then two clicks in the Jarvis browser in the same reply: each one asks.
    (Before the fix the conversation's answer ran both with no card.)"""
    app, platform, host, _w = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([
        ("browser_read_page", {}),
        ("browser_click", {"target": {"element_id": "e4"}}),
        ("browser_click", JARVIS_CLICK),
        ("browser_click", JARVIS_CLICK),
    ], seen)
    cards: list[dict] = []

    async def decide(data):
        cards.append(dict(data))
        answer = "once" if _in_jarvis(data) else "conversation"
        assert await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": answer}) == 200

    try:
        await _open_jarvis_tab(platform)
        frames = await asyncio.wait_for(
            # As a chat arms them from the sentence (`select_ask_tools`): the
            # reader granted, the click visible and asking.
            _drive_stream(app, _body("t-07a-conv", [], text="click the Expand details button on the page",
                                     auto_tools=True), decide),
            timeout=60,
        )
    finally:
        platform.jarvis_browser.backend.shutdown()
    yours = [c for c in cards if not _in_jarvis(c)]
    mine = [c for c in cards if _in_jarvis(c)]
    assert len(yours) == 1, cards
    assert len(mine) == 2, "a click in the Jarvis browser ran on the conversation's answer"
    for card in mine:
        assert card["once_only"] is True and card["can_always"] is False, card
        assert card["once_reason"] == "once" and card["why"] == JARVIS_WHY, card
    assert len(_jarvis_clicks(host)) == 2, "Allow once did not let the click go"
    assert _tool_text(seen).count('Clicked button "Save"') == 2, _tool_text(seen)
    assert frames[-1][0] == "done"
    assert risk_door.registered_turns() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, extra",
    [
        ("yolo", {}),
        ("auto", {}),
        ("accept_edits", {}),
        ("approve_for_me", {"granted_tools": ["browser_click"]}),
        ("always_ask", {"granted_tools": ["browser_click"]}),
    ],
)
async def test_no_approval_setting_or_kept_grant_lets_a_jarvis_click_through(tmp_path, mode, extra):
    app, platform, host, _w = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_click", JARVIS_CLICK)], seen)
    cards: list[dict] = []

    async def deny(data):
        cards.append(dict(data))
        assert await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"}) == 200

    try:
        await _open_jarvis_tab(platform)
        await asyncio.wait_for(
            _drive_stream(app, _body(f"t-07a-{mode}", ["browser_click"], mode=mode, **extra), deny), timeout=60
        )
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert [c["tool"] for c in cards] == ["browser_click"], cards
    assert cards[0]["once_only"] is True and cards[0]["why"] == JARVIS_WHY, cards[0]
    assert _jarvis_clicks(host) == [], "a declined click reached the page"


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["window", "local only"])
async def test_a_jarvis_call_that_cannot_run_shows_no_card(tmp_path, why):
    """S4: no card and no site question while the user signs in, or in a
    Local only chat; refused in those words and recorded."""
    app, platform, host, windows = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_navigate", {"url": NEW, "browser": "jarvis"})], seen)
    cards: list[dict] = []
    words = WINDOW_OPEN if why == "window" else LOCAL_ONLY

    async def deny(data):
        cards.append(dict(data))
        assert await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"}) == 200

    extra = {"local_only": True} if why == "local only" else {}
    try:
        if why == "window":
            await platform.jarvis_browser.backend.open_window()
        await asyncio.wait_for(
            _drive_stream(app, _body(f"t-07a-{why}", ["browser_navigate"], mode="yolo", **extra), deny),
            timeout=60,
        )
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert cards == [], cards
    assert platform.jarvis_browser.sites.access_of("new.example") is None
    assert not [c for c in host.calls if c[0] == "goto"]
    assert words in _tool_text(seen), _tool_text(seen)
    with session_scope(platform.engine) as db:
        rows = [r for r in db.exec(select(ToolInvocation)) if r.tool == "browser_navigate"]
    assert rows and words in (rows[-1].output or ""), [r.output for r in rows]


@pytest.mark.asyncio
async def test_the_browser_sidebar_shows_no_card_for_the_jarvis_browser(tmp_path):
    """The sidebar's turns register no chat-page turn, so the tool refuses a
    Jarvis browser call there; the lane must not ask first (an Allow that
    could not run would be a lie): refused in words, no card."""
    import iron_jarvis.daemon.routes.chat as chat_routes
    from iron_jarvis.browser.tools import JARVIS_NOT_HERE

    app, platform, host, _w = _app(tmp_path)
    seen: list = []
    platform.router.stream = _stream([("browser_click", JARVIS_CLICK)], seen)
    body = chat_routes.ChatBody(messages=[{"role": "user", "content": "click Save"}], turn_id="t-07a-sidebar")
    chunks: list[str] = []
    try:
        await _open_jarvis_tab(platform)
        gen = await chat_routes.stream_chat_turn(
            platform, app.state.d._PERSONAS, body, arm_family=frozenset({"browser_read_page", "browser_click"}),
        )
        async for chunk in gen:
            chunks.append(chunk if isinstance(chunk, str) else str(chunk))
            if "event: approval" in chunks[-1]:
                break  # a card nobody here can answer: fail now, not at the timeout
        await gen.aclose()
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert not any("event: approval" in c for c in chunks), "the sidebar asked about a call it cannot run"
    assert JARVIS_NOT_HERE in _tool_text(seen), _tool_text(seen)
    assert _jarvis_clicks(host) == []


def test_the_post_lane_refuses_a_jarvis_click_in_words(tmp_path):
    """It cannot show the card, so it refuses, whatever ``granted_tools``
    says (MIRROR NOTE: the stream lane cards it)."""
    app, platform, host, _w = _app(tmp_path)
    seen: list = []
    stream = _stream([("browser_click", JARVIS_CLICK)], seen)

    async def fake_complete(*, provider=None, model=None, system, messages, tools=None, **kw):
        from iron_jarvis.providers.router import RouteResult

        final = None
        async for frame in stream(provider=provider, model=model, system=system, messages=messages,
                                  tools=tools, **kw):
            if frame.get("type") == "final":
                final = frame
        return RouteResult(final["response"], "mock", "mock")

    platform.router.complete = fake_complete
    try:
        with TestClient(app) as client:
            r = client.post("/chat", json=_body("t-07a-post", ["browser_click"], granted_tools=["browser_click"]))
    finally:
        platform.jarvis_browser.backend.shutdown()
    assert r.status_code == 200, r.text
    words = _tool_text(seen)
    assert A.post_lane_refusal(A.Verdict(A.ASK, "jarvis_browser")) in words, words
    assert host.started == 0 and _jarvis_clicks(host) == []
