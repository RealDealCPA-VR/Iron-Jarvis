"""Behavioral tests for the Guide's Outlook / connectable-apps corpus and query cleaning.

Verifies:
1. ``@guide`` / ``@<mention>`` tokens and transcript speaker prefixes (``user:``,
   ``assistant:``) are stripped from ``GuideIndex.search()`` / ``ground()``
   queries without harming email addresses (``alice@outlook.com``) or genuine
   questions about the Guide (``"what does the Guide know"``, ``"how does Ask
   the Guide work"``).
2. ``app_places()`` indexes every ``Connector`` in ``connectors.catalog.CATALOG``
   under ``APP_PLACE_HEAD`` in plain ``VOCABULARY.md`` words (no retired words,
   no raw regexes, no env-var names), both with ``platform=None`` and on a real
   daemon ``create_app`` install, without touching ``BUNDLED_DOCS``, ``_DOC_PRIOR``
   or ``GuideIndex.docs``.
3. ``mark_release_history()`` keeps ``"Microsoft 365, locked down for client
   data"`` at ``prior == 1.0``, and app-connect / app-named queries expand and
   boost matching ``APP_PLACE_HEAD`` cards so ``ground()`` on ``@guide how to
   add my outlook`` and ``how do I connect outlook`` delivers BOTH the live
   Microsoft 365 app card and the Handbook setup chapter above ``VOCABULARY.md``
   and ``/chat`` API routes.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.connectors.catalog import CATALOG
from iron_jarvis.daemon.app import create_app
from iron_jarvis.guide import corpus as G
from iron_jarvis.guide.corpus import (
    APP_PLACE_HEAD,
    BUNDLED_DOCS,
    OLD_RELEASE_PRIOR,
    GuideIndex,
    app_places,
    clean_query,
    ground,
    is_app_connect_question,
    is_definition_question,
    is_where_question,
    live_sections,
    mark_release_history,
    matched_apps,
    split_markdown,
)
from iron_jarvis.tools.base import Tool, ToolContext, ToolResult

REPO_ROOT = Path(__file__).resolve().parents[1]
RETIRED_TS = REPO_ROOT / "dashboard" / "__tests__" / "helpers" / "retiredWords.ts"
M365_HEADING = f"{APP_PLACE_HEAD}: Microsoft 365 (Outlook, Calendar, OneDrive)"


@pytest.fixture(scope="module")
def static_index() -> GuideIndex:
    return GuideIndex()


# --------------------------------------------------------- 1. query cleaning


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("@guide how to add my outlook", "how to add my outlook"),
        ("user: @guide how to add my outlook", "how to add my outlook"),
        ("User: @Guide, how do I connect my Outlook?", "how do I connect my Outlook?"),
        ('user: @"guide" — how do I connect outlook', "how do I connect outlook"),
        ("assistant: sure\nuser: @guide how to add my outlook", "sure how to add my outlook"),
        ("what does the Guide know", "what does the Guide know"),
        ("how does Ask the Guide work", "how does Ask the Guide work"),
        ("sign in with alice@outlook.com", "sign in with alice@outlook.com"),
        ("@guide", ""),
        ("user: @guide", ""),
    ],
)
def test_clean_query_strips_mentions_and_speaker_prefixes_only(raw: str, expected: str):
    assert clean_query(raw) == expected


def test_mention_and_speaker_prefix_never_pollute_bm25_results(static_index: GuideIndex):
    clean_hits = static_index.search("how to add my outlook", k=6)
    mention_hits = static_index.search("@guide how to add my outlook", k=6)
    prefixed_hits = static_index.search("user: @guide how to add my outlook", k=6)

    assert clean_hits
    assert [(round(sc, 4), s.label) for sc, s in mention_hits] == [
        (round(sc, 4), s.label) for sc, s in clean_hits
    ]
    assert [(round(sc, 4), s.label) for sc, s in prefixed_hits] == [
        (round(sc, 4), s.label) for sc, s in clean_hits
    ]
    assert clean_hits[0][1].heading == M365_HEADING
    assert any(
        s.doc == "handbook" and "Microsoft 365, locked down for client data" in s.heading
        for _, s in clean_hits[:4]
    )


@pytest.mark.parametrize(
    "question",
    [
        "what does the Guide know",
        "how does Ask the Guide work",
    ],
)
def test_genuine_questions_about_the_guide_still_find_ask_the_guide(
    static_index: GuideIndex, question: str
):
    hits = static_index.search(question, k=5)
    assert hits
    assert any("Ask the Guide" in s.heading for _, s in hits[:2]), [s.label for _, s in hits]


def test_definition_and_where_questions_work_behind_guide_mention():
    assert is_definition_question("user: @guide what is a memory base")
    assert is_where_question("user: @guide where do I find the button to change the font")


def test_bare_guide_mention_returns_empty_search_and_overview_ground(static_index: GuideIndex):
    assert static_index.search("@guide") == []
    assert static_index.search("user: @guide") == []
    block = static_index.ground("user: @guide")
    assert "# Iron Jarvis reference" in block
    assert "The Handbook" in block


# ------------------------------------------- 2. connectable-apps live catalog


def test_every_catalog_connector_has_an_app_place_without_touching_bundled_docs(
    static_index: GuideIndex,
):
    places = dict(app_places(None))
    assert len(places) == len(CATALOG)
    for conn in CATALOG:
        heading = f"{APP_PLACE_HEAD}: {conn.name}"
        assert heading in places
        joined = "\n".join(places[heading])
        assert "the Directory in Settings › Connections" in joined
        assert conn.blurb in joined

    # BUNDLED_DOCS, _DOC_PRIOR, and GuideIndex.docs stay 100% bundled-docs-only.
    slugs = {slug for slug, _rel, _title in BUNDLED_DOCS}
    assert set(G._DOC_PRIOR) == slugs
    assert all(not s.live and s.doc in slugs for s in static_index.docs)
    live_heads = {s.heading for s in static_index.live()}
    assert M365_HEADING in live_heads


def test_microsoft_365_app_place_covers_accounts_app_id_signin_scopes_and_local_only():
    places = dict(app_places(None))
    m365 = "\n".join(places[M365_HEADING])

    for alias in (
        "Outlook",
        "Outlook email",
        "Outlook.com",
        "Hotmail",
        "Live",
        "Office 365",
        "M365",
        "Calendar",
        "OneDrive",
    ):
        assert alias in m365, alias

    assert "the Directory in Settings › Connections" in m365
    assert "Personal account" in m365
    assert "no app ID needed" in m365
    assert "Work or school account" in m365
    assert "Application (client) ID" in m365
    assert "Help › The Handbook › Microsoft 365, locked down for client data" in m365
    assert "Connect" in m365
    assert "Sign in to Microsoft" in m365
    assert "Sign in to finish" in m365
    assert "app_connect" in m365
    assert "Read email and save drafts" in m365
    assert "never sends mail on its own" in m365
    assert "Read calendar events" in m365
    assert "Read contacts" in m365
    assert "Read OneDrive files" in m365
    assert "Local only" in m365
    assert "your own models" in m365


def test_app_places_use_vocabulary_compliant_words_and_no_raw_regex_or_env_keys():
    retired_src = RETIRED_TS.read_text(encoding="utf-8").replace("\r\n", "\n")
    retired_rows = [
        (word, re.compile(rx, re.IGNORECASE))
        for word, rx in re.findall(r'\{ word: "([^"]+)", re: /(.+?)/i, use:', retired_src)
    ]
    assert retired_rows, "expected retired words parsed from retiredWords.ts"

    env_key_rx = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b")
    raw_regex_tokens = ("(?-i:", r"\b", r"\s*", r"\s+", "[a-z")

    fake_platform = SimpleNamespace(
        config=SimpleNamespace(
            mcp_servers=[
                {"name": "microsoft_365", "enabled": True},
                {"name": "slack", "enabled": False},
            ]
        )
    )
    for heading, lines in app_places(fake_platform):
        text = "\n".join([heading, *lines])
        for word, rx in retired_rows:
            assert not rx.search(text), f"retired word {word!r} appeared in {heading}: {text}"
        assert not env_key_rx.search(text), f"raw env key leaked in {heading}: {env_key_rx.findall(text)}"
        for tok in raw_regex_tokens:
            assert tok not in text, f"raw regex token {tok!r} leaked in {heading}"


class _FakeM365Tool(Tool):
    name = "mcp__microsoft_365__list-mail-messages"
    description = "List Outlook messages."
    input_schema = {"type": "object", "properties": {}}

    async def execute(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=True, output="[]")


def test_live_install_status_reflects_disconnected_connected_and_switched_off(tmp_path):
    app = create_app(str(tmp_path))
    platform = app.state.platform

    # 1. Fresh install: Microsoft 365 is not connected yet.
    disconnected = dict(app_places(platform))[M365_HEADING]
    assert any("Not connected yet" in line for line in disconnected), disconnected

    # 2. Configured in mcp_servers, 0 tools loaded yet (awaiting Sign in to Microsoft).
    platform.config.mcp_servers = [{"name": "microsoft_365", "command": "node", "enabled": True}]
    saved_only = dict(app_places(platform))[M365_HEADING]
    assert any(
        "Connected" in line and "Sign in to Microsoft" in line for line in saved_only
    ), saved_only

    # 3. Tool loaded in registry: reports Connected with tool count.
    platform.registry.register(_FakeM365Tool())
    with_tool = dict(app_places(platform))[M365_HEADING]
    assert any("Connected (1 tool ready)" in line for line in with_tool), with_tool

    # 4. Switched off on its card: reports Switched off.
    platform.config.mcp_servers = [{"name": "microsoft_365", "command": "node", "enabled": False}]
    switched_off = dict(app_places(platform))[M365_HEADING]
    assert any("Switched off" in line for line in switched_off), switched_off

    # 5. Fault tolerance: broken config or registry never raises.
    class _BrokenConfig:
        @property
        def mcp_servers(self):
            raise RuntimeError("config unreadable")

    broken = SimpleNamespace(config=_BrokenConfig())
    safe_places = dict(app_places(broken))
    assert M365_HEADING in safe_places


# ---------------------- 3. retrieval boost, full daemon routes & setup prior


def test_mark_release_history_keeps_microsoft_365_locked_down_chapter_at_full_prior(monkeypatch):
    md = "\n".join(
        [
            "# The Handbook",
            "## Troubleshooting in one minute",
            "Overview tail.",
            "## Brand new feature (v9.9.0)",
            "Newest release.",
            "## Microsoft 365, locked down for client data (v1.428.0)",
            "Set up your firm's app in Entra ID.",
            "### Sign in",
            "Press Sign in to Microsoft.",
            "## Old unrelated release (v1.200.0)",
            "Retired details.",
        ]
    )
    secs = split_markdown("handbook", "The Handbook", md)
    monkeypatch.setattr(G, "CURRENT_RELEASES", 1)
    marked = mark_release_history(secs)
    assert marked == 1
    by_heading = {s.heading: s.prior for s in secs}
    assert by_heading["The Handbook › Microsoft 365, locked down for client data (v1.428.0)"] == 1.0
    assert (
        by_heading["The Handbook › Microsoft 365, locked down for client data (v1.428.0) › Sign in"]
        == 1.0
    )
    assert by_heading["The Handbook › Old unrelated release (v1.200.0)"] == OLD_RELEASE_PRIOR


def test_real_handbook_keeps_microsoft_365_chapter_at_full_prior(static_index: GuideIndex):
    m365_secs = [
        s
        for s in static_index.docs
        if s.doc == "handbook" and "Microsoft 365, locked down for client data" in s.heading
    ]
    assert m365_secs
    assert all(s.prior == 1.0 for s in m365_secs)


@pytest.mark.parametrize(
    "query",
    [
        "how to add my outlook",
        "@guide how to add my outlook",
        "user: @guide how to add my outlook",
        "how do I connect outlook",
        "connect outlook",
        "how do I connect my Hotmail",
        "Microsoft 365 work account app ID",
    ],
)
def test_outlook_and_m365_queries_match_microsoft_365_and_ground_both_card_and_handbook(
    static_index: GuideIndex, query: str
):
    assert "microsoft_365" in matched_apps(query)
    block = static_index.ground(query)
    assert M365_HEADING in block
    assert "Microsoft 365, locked down for client data" in block
    assert "Personal account" in block
    assert "Application (client) ID" in block


@pytest.mark.parametrize(
    "non_app_query",
    [
        "my outlook on life is optimistic",
        "the outlook for 2027 looks strong",
        "In my outlook, the market will recover",
        "From my outlook as an investor this is risky",
        "In my outlook, how do I add a skill?",
    ],
)
def test_outlook_view_idioms_never_match_microsoft_365(non_app_query: str):
    assert matched_apps(non_app_query) == []


def test_full_daemon_ground_with_live_routes_puts_outlook_above_vocabulary_and_api_routes(tmp_path):
    app = create_app(str(tmp_path))
    with TestClient(app) as client:
        for query in (
            "@guide how to add my outlook",
            "user: @guide how to add my outlook",
            "how do I connect outlook",
            "Microsoft 365 work account app ID",
        ):
            res = client.get("/guide/search", params={"q": query, "k": 6})
            assert res.status_code == 200
            hits = res.json()["hits"]
            assert hits[0]["label"].endswith(M365_HEADING), (query, hits)
            assert any(
                "Microsoft 365, locked down for client data" in h["label"] for h in hits[:4]
            ), (query, hits)
            # Top 3 must NOT be hijacked by VOCABULARY.md or API route listings.
            for top_hit in hits[:3]:
                assert top_hit["doc"] != "vocabulary", (query, top_hit)
                assert "API routes:" not in top_hit["label"], (query, top_hit)

            block = ground(app.state.platform, query, app=app)
            assert M365_HEADING in block
            assert "Microsoft 365, locked down for client data" in block
            assert "Not connected yet" in block

        # base_knowledge folds APP_PLACE_HEAD into a single line, just like SETTINGS_PLACE_HEAD.
        know = G.base_knowledge(app.state.platform, app=app, char_budget=200000)
        tail = know.split("Live catalogs guide_search can reach: ")[1]
        assert tail.count(APP_PLACE_HEAD) == 1
        assert len(live_sections(app.state.platform, app)) >= len(CATALOG)


def test_query_cleaners_and_app_matchers_run_in_linear_time_on_hostile_input():
    hostile_inputs = (
        "@guide " * 20000 + "how to add my outlook",
        "user: " * 20000 + "connect outlook",
        "how " * 30000 + "add outlook",
        "in my outlook " * 10000,
    )
    for sample in hostile_inputs:
        t0 = time.perf_counter()
        _ = clean_query(sample)
        _ = is_app_connect_question(sample)
        _ = matched_apps(sample)
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.0, f"took {elapsed:.2f}s on {len(sample)}-char input"
