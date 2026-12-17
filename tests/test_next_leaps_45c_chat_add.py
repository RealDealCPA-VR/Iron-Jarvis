"""Next leaps 45-c (idea 45, master plan R5.38): "add Notion" from chat.

In chat, "add Notion" gives a card "Add Notion's extension (hosted by
Notion). You will sign in on Notion's own page." Allow adds it by its address
(``mcp_server_add`` with ``address``, never a token); the tool then starts
45-a's sign-in, and its result carries the company's page for the chat's card
to open (never for the model: the tool's ``output`` holds no address). Once
the user pressed Allow there, the sign-in's answer names the tools that are
ready, which the chat's card shows.

Every test runs against 45-a's FAKE sign-in server in the test process (one
``ThreadingHTTPServer`` on 127.0.0.1: the extension, its sign-in description,
its sign-in server, its token address). The catalog's hosted Notion is
pointed at it for the test (``catalog.HOSTED``); nothing here reaches a real
company's page, the owner's accounts, extensions or browser, and no value is
shaped like a real credential.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from iron_jarvis.connectors import catalog
from iron_jarvis.core.events import EventBus
from iron_jarvis.daemon.chat_turn import config_cards_from_result, sign_in_card
from iron_jarvis.mcp import sign_in
from iron_jarvis.settings import records_tools as RT
from iron_jarvis.tools.base import ToolResult

# 45-a's fake sign-in server, its stand-in browser and its sweep: one fake for
# the whole idea. ``_fresh`` (autouse there) is used here by name.
from tests.test_next_leaps_45a_sign_in import (  # noqa: F401 — fixtures by name
    ACCESS,
    CLIENT_ID,
    PORT,
    REFRESH,
    SENTINELS,
    _browser,
    _call,
    _ctx,
    _entry,
    _fresh,
    _sweep,
    client,
    fake,
    logs,
)

NOTION_CARD = "Add Notion's extension (hosted by Notion). You will sign in on Notion's own page."


@pytest.fixture
def notion(fake, monkeypatch):
    """The catalog's hosted Notion, pointed at the fake (its name, words and
    sign-in mark are the real entry's; only the address is the fake's)."""
    real = catalog.hosted_entry("notion")
    assert real is not None and real.sign_in and real.url == "https://mcp.notion.com/mcp"
    local = replace(real, url=f"{fake.base}/mcp")
    monkeypatch.setattr(catalog, "HOSTED", [local if c.id == "notion" else c for c in catalog.HOSTED])
    return local


def _tool(client):
    return client.app.state.platform.registry.get("mcp_server_add")


def _spend(client, args: dict):
    return asyncio.run(_tool(client).spend_check(args, _ctx(EventBus())))


def _execute(client, args: dict) -> ToolResult:
    return asyncio.run(_tool(client).execute(args, _ctx(EventBus())))


def _said(result: ToolResult) -> str:
    return json.dumps(
        {"ok": result.ok, "output": result.output, "error": result.error, "data": result.data}, default=str
    )


# --------------------------------------------------------------------------- #
# Done: the idea's example works against the fake sign-in server.
# --------------------------------------------------------------------------- #
def test_done_add_notion_from_chat_card_sign_in_and_the_chat_lists_its_tools(client, fake, notion, logs, tmp_path):
    p = client.app.state.platform
    answers: list[str] = []
    args = {"address": "notion"}

    # The card: the plan's sentence, then where it connects; once only.
    check = _spend(client, args)
    assert check is not None and check.ask and check.once_only, check
    assert check.words == f"{NOTION_CARD} It connects to {fake.base}/mcp.", check.words
    # Nothing is added before the card is answered.
    assert not [s for s in p.config.mcp_servers if s.get("name") == "notion"]

    # Allow: added by its address, its sign-in started; the page to open is
    # in the result's data alone.
    result = _execute(client, args)
    answers.append(_said(result))
    assert result.ok, result.error
    started = result.data["sign_in"]
    assert started["name"] == "notion" and started["company"] == "this PC"
    address = started["address"]
    assert address.startswith(f"{fake.base}/authorize?"), address
    q = {k: v[0] for k, v in parse_qs(urlparse(address).query).items()}
    assert q["redirect_uri"] == f"http://127.0.0.1:{PORT}/oauth/mcp-notion/callback"
    assert q["code_challenge_method"] == "S256" and q["resource"] == f"{fake.base}/mcp"
    # The model reads only `output`: no address, no client id, no state.
    assert "own sign-in page in the user's browser by itself" in result.output, result.output
    assert "authorize" not in result.output and CLIENT_ID not in result.output and q["state"] not in result.output
    row = _entry(client, "notion")
    assert row["url"] == f"{fake.base}/mcp" and row["auth"] == {"oauth": "mcp.notion.oauth", "company": "this PC"}

    # Both chat lanes turn the result into the page's sign-in card through
    # their one helper.
    cards = [c for c in config_cards_from_result("mcp_server_add", result) if c["kind"] == "sign_in"]
    assert cards == [{"kind": "sign_in", "name": "notion", "company": "this PC", "address": address}], cards
    answers.append(json.dumps(cards))

    # The user presses Allow on the company's page and comes back.
    page = _browser(fake, address, client, answers)
    assert "Signed in to this PC" in page
    where = client.get("/mcp/servers/notion/sign-in")
    answers.append(where.text)
    assert where.status_code == 200, where.text
    body = where.json()
    assert body["state"] == "signed_in", body
    # The chat's card says which tools are ready.
    assert body["tool_names"] == ["echo"] and body["tools_ready"] == 1, body

    # Its tools answer.
    out = _call(client, "hi", name="notion")
    assert out.ok and out.output == "echo: hi", out.error
    # The token lives only in the vault: never in a tool argument, result,
    # card, answer, log line, event, the settings file or the database.
    assert p.secrets.get_oauth("mcp.notion.oauth")["access_token"].startswith(ACCESS)
    for text in (json.dumps(args), json.dumps(_tool(client).redact_args(args)), _said(result)):
        assert ACCESS not in text and REFRESH not in text
    _sweep(client, logs, answers, tmp_path, started_address=address)


# --------------------------------------------------------------------------- #
# The card and the address.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("given", ["notion", "Notion", "Notion's extension", "the Notion extension"])
def test_a_hosted_extension_is_named_by_its_name_or_its_address(client, notion, given):
    plan = RT.Plan(client.app.state.platform, {"address": given})
    assert not plan.problem, plan.problem
    assert plan.name == "notion" and plan.hosted is notion
    assert plan.preview().startswith(NOTION_CARD)
    by_address = RT.Plan(client.app.state.platform, {"address": f"{notion.url}/"})
    assert by_address.hosted is notion and by_address.name == "notion"


def test_the_real_hosted_entries_are_https_addresses_their_companies_document():
    assert {c.id for c in catalog.HOSTED} == {"notion", "linear", "sentry"}
    for c in catalog.HOSTED:
        assert c.sign_in and c.connect_via == "mcp" and c.transport == "http"
        assert c.url.startswith("https://") and c.docs_url.startswith("https://")
        assert not c.fields and not c.auth_field, "a hosted entry never asks for a key"
        assert c not in catalog.CATALOG, "kept out of the Directory's own cards"
        # Its card names the company by the catalog's name, never the server's.
        plan_words = RT.HOSTED_CARD.format(name=c.name, url=c.url)
        assert f"hosted by {c.name}" in plan_words and f"{c.name}'s own page" in plan_words


@pytest.mark.parametrize(
    "args,words",
    [
        ({"address": "npx -y @notionhq/notion-mcp-server"}, "`address` takes an extension's web address"),
        ({"address": '{"mcpServers": {}}'}, "`address` takes an extension's web address"),
        ({"address": "notion", "config": "npx -y something"}, "not both"),
        ({"address": "https://mcp.example.test/mcp?api_key=ij45c-plain-word"}, "never passed in the chat"),
        ({"address": "https://me:pw-ij45c@mcp.example.test/mcp"}, "never passed in the chat"),
    ],
)
def test_an_address_that_is_not_one_or_carries_a_key_is_refused_before_any_card(client, args, words):
    check = _spend(client, args)
    assert check is not None and check.ask is False, check
    result = _execute(client, args)
    assert not result.ok and words in (result.error or ""), result.error
    assert not client.app.state.platform.config.mcp_servers


def test_a_call_with_the_address_is_not_asked_for_its_config(client, notion):
    tool = _tool(client)
    assert tool.missing_details({"address": "notion"}) == {}
    assert set(tool.missing_details({})) == {"config"}
    assert "required" not in tool.input_schema, "either config or address"


def test_a_sign_in_that_cannot_start_still_adds_it_and_the_card_offers_the_press(client, fake, notion, monkeypatch):
    def refuse(*_a, **_k):
        raise sign_in.SignInError("Notion could not be reached to sign in (it took too long). Check the connection and press Sign in again.")

    monkeypatch.setattr(sign_in, "begin", refuse)
    result = _execute(client, {"address": "notion"})
    assert result.ok, result.error
    assert result.data["sign_in"] == {"name": "notion", "company": "this PC", "address": ""}
    assert 'presses "Sign in with this PC" on its row in Tools' in result.output
    assert "could not be reached to sign in" in result.output
    cards = [c for c in config_cards_from_result("mcp_server_add", result) if c["kind"] == "sign_in"]
    assert cards == [{"kind": "sign_in", "name": "notion", "company": "this PC", "address": ""}]


def test_an_extension_that_needs_no_sign_in_has_no_sign_in_card(client):
    result = ToolResult(ok=True, output="Added", data={"tool_server": "x", "tools_loaded": 3})
    assert not [c for c in config_cards_from_result("mcp_server_add", result) if c["kind"] == "sign_in"]
    # Another tool's data never makes one.
    other = ToolResult(ok=True, output="", data={"sign_in": {"name": "x", "address": "https://a.example/authorize"}})
    assert not [c for c in config_cards_from_result("app_connect", other) if c["kind"] == "sign_in"]


@pytest.mark.parametrize(
    "address,kept",
    [
        ("https://auth.example.test/authorize?client_id=a&state=b", True),
        ("http://127.0.0.1:5555/authorize?x=1", True),
        ("http://auth.example.test/authorize", False),
        ("https://me:pw@auth.example.test/authorize", False),
        ("javascript:alert(1)", False),
        ("https://auth.example.test/a b", False),
        ("", False),
    ],
)
def test_the_card_keeps_only_an_https_page_with_no_name_or_password(address, kept):
    card = sign_in_card({"name": "notion", "company": "Notion", "address": address})
    assert card["address"] == (address if kept else ""), card


# --------------------------------------------------------------------------- #
# The return address names the port this Iron Jarvis serves.
# --------------------------------------------------------------------------- #
def test_a_sign_in_started_from_chat_returns_to_the_port_the_chat_came_in_on(client, fake, notion):
    sign_in.note_served_port(("127.0.0.1", 18777))
    sign_in.note_served_port(("203.0.113.9", 80))  # not this PC: ignored
    sign_in.note_served_port(("testserver", 80))  # not this PC: ignored
    assert sign_in.served_port() == 18777
    result = _execute(client, {"address": "notion"})
    q = {k: v[0] for k, v in parse_qs(urlparse(result.data["sign_in"]["address"]).query).items()}
    assert q["redirect_uri"] == "http://127.0.0.1:18777/oauth/mcp-notion/callback"


def test_with_no_request_seen_the_port_is_the_desktop_apps(monkeypatch):
    monkeypatch.setenv("IJ_DAEMON_PORT", "18998")
    assert sign_in.served_port() == 18998
    monkeypatch.delenv("IJ_DAEMON_PORT")
    assert sign_in.served_port() == 8787


def test_both_chat_lanes_note_the_port_their_request_came_in_on():
    src = Path(__file__).resolve().parent.parent / "src" / "iron_jarvis" / "daemon" / "routes" / "chat.py"
    text = src.read_text(encoding="utf-8").replace("\r\n", "\n")
    for route in ('@app.post("/chat")\n', '@app.post("/chat/stream")\n'):
        start = text.index(route)
        body = text[start:text.index("\n    @app.", start + len(route))]
        assert "_note_served_port(request)" in body, route


# --------------------------------------------------------------------------- #
# Chat reaches it.
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "text,arms",
    [
        ("add Notion", True),
        ("Add Notion.", True),
        ("connect the Linear extension", True),
        ("set up Sentry for Jarvis", True),
        ("please add notion's mcp server", True),
        ("add this note to Notion", False),
        ("add a page in my Notion", False),
        ("add linear regression to the model", False),
        ("add Notion tasks to my list", False),
        ("remove Notion", False),
        # The Directory card's own words stay app_connect's alone.
        ("connect my Notion", False),
        ("link our Sentry", False),
    ],
)
def test_add_a_hosted_extensions_name_arms_the_add(text, arms):
    RT.tools_tools_for.cache_clear()
    assert ("mcp_server_add" in RT.tools_tools_for(text)) is arms, text


def test_the_tool_tells_the_model_to_add_a_hosted_one_by_its_address(client):
    tool = _tool(client)
    assert "`address`" in tool.description and "add Notion" in tool.description
    assert "address" in tool.input_schema["properties"]
    connect = client.app.state.platform.registry.get("app_connect")
    assert "mcp_server_add with `address`" in connect.description


def test_the_lookups_directory_line_for_notion_names_the_hosted_one():
    from iron_jarvis.capability_search.extensions import directory_line

    entry = SimpleNamespace(id="directory:notion", title="Notion", href="/marketplace?connect=notion",
                            line="Search and edit your Notion.", app="notion")
    line, _row = directory_line(entry)
    assert 'mcp_server_add with `address` "notion"' in line and "Notion's own page" in line
    other = SimpleNamespace(id="directory:slack", title="Slack", href="/marketplace?connect=slack",
                            line="Team chat.", app="slack")
    assert "mcp_server_add" not in directory_line(other)[0]


def test_connect_my_notion_when_the_hosted_one_is_added_asks_for_no_token(client, fake, notion):
    """The hosted Notion is saved under the Directory card's id: app_connect
    finds it connected and never offers a token card to replace."""
    from iron_jarvis.settings.records import AppConnectTool

    p = client.app.state.platform
    answers: list[str] = []
    result = _execute(client, {"address": "notion"})
    _browser(fake, result.data["sign_in"]["address"], client, answers)
    said = asyncio.run(AppConnectTool(p).execute({"app": "notion"}, _ctx(EventBus())))
    assert said.ok, said.error
    assert "already connected" in said.output and "config_secret" not in said.output, said.output
    assert not re.search(r"token", said.output, re.IGNORECASE), said.output
