"""Cross-cutting end-to-end integration tests for @guide Outlook & Microsoft 365 UX.

Verifies the full real stack across all four seams on an isolated temporary root
(zero live ports, zero external network or real credentials):
1. ``guide/corpus.py``: ``@guide`` / ``user:`` query cleaning, live
   ``Where to connect an app: Microsoft 365 (Outlook, Calendar, OneDrive)``
   catalog entry, and active ``Microsoft 365, locked down for client data``
   Handbook chapter weighting.
2. ``agents/threads.py`` + ``agents/types.py``: clean ``user_message`` grounding
   amidst unrelated chat history, short follow-up context retention, and
   ``PANEL_GUIDE_RULES`` forbidding ``"ask me in the main chat"`` deflection and
   engine-word leaks (``"for this round"``, ``"handed"``).
3. ``connectors/app_names.py`` + ``daemon/page_doors.py`` + ``daemon/doors.py``
   + ``daemon/routes/agents_panel.py`` + ``daemon/chat_append.py``: main-chat
   and ``POST /chat/panel`` attachment + persistence of BOTH the Settings
   Connect door and the Handbook setup steps door, with zero false positives on
   English ``"outlook"`` view idioms.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.agents.threads import PANEL_GUIDE_RULES, PANEL_NO_TOOLS
from iron_jarvis.connectors.app_names import (
    app_states,
    apps_named,
    connect_offers,
    kind_candidates,
    live_tools,
    own_data_apps,
    resolve_kinds,
)
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_turn import _page_door_checks
from iron_jarvis.daemon.doors import collect_doors, with_connect_door
from iron_jarvis.daemon.page_doors import with_page_door
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse

M365_CONNECT_DOOR = {
    "href": "/settings?section=connections-apps",
    "label": "Connect Microsoft 365 (Outlook, Calendar, OneDrive) in Settings",
}
M365_HANDBOOK_DOOR = {
    "href": "/help?guide=handbook&section=microsoft-365-locked-down-for-client-data",
    "label": "Read the Microsoft 365 setup steps",
}


class _RecordingAdapter(LLMAdapter):
    """Deterministic fake provider adapter recording every system/messages call."""

    provider = "mock"
    model = "fake-guide-model"

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def complete(
        self,
        messages: list[LLMMessage],
        system: str = "",
        tools: list[dict[str, Any]] | None = None,
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        self.calls.append(
            {
                "system": system,
                "user": "\n".join(str(getattr(m, "content", "") or "") for m in messages),
                "tools": list(tools or []),
            }
        )
        return LLMResponse(
            text=(
                "Open the Directory in Settings › Connections and use the "
                "Microsoft 365 (Outlook, Calendar, OneDrive) card."
            ),
            tool_calls=[],
            finish_reason="stop",
            usage={"input_tokens": 64, "output_tokens": 24},
        )


@pytest.fixture()
def app_and_recorder(tmp_path):
    app = create_app(str(tmp_path))
    recorder = _RecordingAdapter()
    app.state.platform.providers.get = lambda p, m=None: recorder
    return app, recorder


def _main_chat_doors_for(platform: Any, message: str) -> list[dict[str, str]]:
    """Run the exact main-chat Connect-door + Page-door pipeline on *message*."""
    offers: list[dict[str, Any]] = []
    named = apps_named(message)
    if named:
        live = live_tools(platform, kind_candidates(message, named))
        resolved, choices = resolve_kinds(message, named, live)
        apps_live = {c: v for c, v in live.items() if c in resolved}
        rows = app_states(platform, resolved, apps_live, None, choices)
        offers = connect_offers(message, rows)
    raw = with_connect_door([], offers)
    ready, installed = _page_door_checks(platform)
    raw = with_page_door(raw, message, ready=ready, installed=installed)
    return collect_doors(raw)


@pytest.mark.parametrize(
    "panel_prompt",
    [
        "@guide how to add my outlook",
        "@guide how do I connect outlook",
    ],
)
def test_guide_panel_outlook_prompts_deliver_live_app_and_handbook_and_both_doors(
    app_and_recorder,
    panel_prompt: str,
):
    app, recorder = app_and_recorder
    client = TestClient(app)

    # Seed a saved chat thread with unrelated prior turns containing vocabulary,
    # route, and Q3 finance words that used to pollute raw transcript[-600:] BM25.
    prior_messages = [
        {
            "role": "user",
            "content": "Can we review the Q3 numbers and vocabulary terms for chat routes?",
        },
        {
            "role": "assistant",
            "content": "Revenue was 1.2M, up 8% on Q2, and the chat route table is settled.",
        },
        {
            "role": "user",
            "content": "Great, keep those three margin notes for the board memo.",
        },
        {
            "role": "assistant",
            "content": "Saved those three Q3 margin notes for the memo.",
        },
    ]
    save_res = client.put(
        "/chat/threads/new",
        json={"title": "Q3 board notes", "messages": prior_messages},
    )
    assert save_res.status_code == 200, save_res.text
    thread_id = save_res.json()["id"]

    panel_history = [
        {
            "who": "user" if m["role"] == "user" else "jarvis",
            "content": m["content"],
        }
        for m in prior_messages
    ]
    res = client.post(
        "/chat/panel",
        json={
            "message": panel_prompt,
            "thread_id": thread_id,
            "chat_thread_id": thread_id,
            "history": panel_history,
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["mode"] == "panel"
    assert body["spoke"] == ["builtin:guide"]
    assert body["appended"] is True
    assert len(recorder.calls) == 1

    system = recorder.calls[0]["system"]
    ref_marker = "# Iron Jarvis reference\n"
    assert ref_marker in system, system
    instructions_part, ref_part = system.split(ref_marker, 1)

    # 1. Guide seat instructions forbid "ask me in the main chat" deflection
    #    and internal engine words ("for this round", "handed"), in proper order.
    assert PANEL_NO_TOOLS in instructions_part
    assert PANEL_GUIDE_RULES in instructions_part
    assert instructions_part.index(PANEL_NO_TOOLS) < instructions_part.index(PANEL_GUIDE_RULES)
    assert "ask me in the main chat" in instructions_part
    assert "in a normal session I would search" in instructions_part
    assert '"for this round"' in instructions_part
    assert '"handed"' in instructions_part

    # 2. Grounded reference contains BOTH the live Microsoft 365 connectable-app
    #    catalog card AND the Handbook "Microsoft 365, locked down for client data"
    #    section, and is NOT dominated by VOCABULARY.md or /chat API routes.
    live_m365_header = (
        "## [Live: this install › Where to connect an app: "
        "Microsoft 365 (Outlook, Calendar, OneDrive)]"
    )
    handbook_m365_title = "Microsoft 365, locked down for client data"
    assert live_m365_header in ref_part, ref_part
    assert handbook_m365_title in ref_part, ref_part

    # Verify required user-facing Microsoft 365 setup details in the grounded block.
    assert "Settings › Connections" in ref_part
    assert "Personal account" in ref_part
    assert "Work or school account" in ref_part
    assert "Application (client) ID" in ref_part
    assert "Sign in to Microsoft" in ref_part
    assert "Read email and save drafts" in ref_part
    assert "Local only" in ref_part

    # Live Microsoft 365 card leads #1, and neither VOCABULARY.md nor /chat API
    # routes outranks the Outlook / Microsoft 365 sections.
    section_headers = [
        line for line in ref_part.splitlines() if line.startswith("## [") and line.endswith("]")
    ]
    assert section_headers, ref_part
    assert section_headers[0] == live_m365_header, section_headers
    m365_handbook_idx = next(
        i for i, h in enumerate(section_headers) if handbook_m365_title in h
    )
    for idx, header in enumerate(section_headers):
        if "Vocabulary (one name per concept)" in header or "API routes: /chat" in header:
            assert idx > m365_handbook_idx, (
                f"Noise header {header!r} outranked Microsoft 365 Handbook section: "
                f"{section_headers}"
            )

    # 3. Returned builtin:guide panel entry carries BOTH doors.
    guide_entries = [
        e for e in body["entries"] if e.get("who") == "builtin:guide"
    ]
    assert len(guide_entries) == 1
    assert guide_entries[0].get("doors") == [M365_CONNECT_DOOR, M365_HANDBOOK_DOOR]

    # 4. Persisted on BOTH the saved chat thread (GET /chat/threads/{id}) and
    #    the panel room record (GET /agents/threads/{panel_id}).
    saved_chat = client.get(f"/chat/threads/{thread_id}")
    assert saved_chat.status_code == 200, saved_chat.text
    chat_msgs = saved_chat.json()["messages"]
    guide_chat_lines = [
        m for m in chat_msgs if m.get("panelWho") == "builtin:guide"
    ]
    assert len(guide_chat_lines) == 1
    assert guide_chat_lines[0].get("doors") == [M365_CONNECT_DOOR, M365_HANDBOOK_DOOR]

    panel_room = client.get(f"/agents/threads/{body['thread_id']}")
    assert panel_room.status_code == 200, panel_room.text
    room_msgs = [
        m for m in panel_room.json()["messages"] if m.get("who") == "builtin:guide"
    ]
    assert len(room_msgs) == 1
    assert room_msgs[0].get("doors") == [M365_CONNECT_DOOR, M365_HANDBOOK_DOOR]


def test_guide_panel_short_followup_retains_outlook_grounding(app_and_recorder):
    app, recorder = app_and_recorder
    client = TestClient(app)

    r1 = client.post(
        "/chat/panel",
        json={
            "message": "@guide how to add my outlook",
            "chat_thread_id": "c-followup",
            "history": [],
        },
    )
    assert r1.status_code == 200, r1.text
    panel_id = r1.json()["thread_id"]
    first_reply = next(
        e["content"] for e in r1.json()["entries"] if e.get("who") == "builtin:guide"
    )

    r2 = client.post(
        "/chat/panel",
        json={
            "message": "@guide what about for a work account?",
            "chat_thread_id": "c-followup",
            "panel_thread_id": panel_id,
            "history": [
                {"who": "user", "content": "@guide how to add my outlook"},
                {"who": "builtin:guide", "content": first_reply},
            ],
        },
    )
    assert r2.status_code == 200, r2.text
    assert len(recorder.calls) == 2
    followup_system = recorder.calls[1]["system"]
    assert "Where to connect an app: Microsoft 365 (Outlook, Calendar, OneDrive)" in followup_system
    assert "Work or school account" in followup_system
    assert "Application (client) ID" in followup_system
    assert "Microsoft 365, locked down for client data" in followup_system


def test_guide_panel_reflects_connected_microsoft_365_state(app_and_recorder):
    app, recorder = app_and_recorder
    app.state.platform.config.mcp_servers = [
        {
            "name": "microsoft_365",
            "command": "npx",
            "args": ["-y", "@softeria/ms-365-mcp-server"],
            "enabled": True,
        }
    ]
    client = TestClient(app)
    res = client.post(
        "/chat/panel",
        json={
            "message": "@guide how do I connect outlook",
            "chat_thread_id": "c-connected",
            "history": [],
        },
    )
    assert res.status_code == 200, res.text
    system = recorder.calls[-1]["system"]
    assert "Status on this install: Connected" in system

    # Already connected -> Connect offer is omitted, Handbook setup door remains.
    guide_entry = next(
        e for e in res.json()["entries"] if e.get("who") == "builtin:guide"
    )
    assert guide_entry.get("doors") == [M365_HANDBOOK_DOOR]


def test_main_chat_and_panel_doors_outlook_connect_vs_view_idioms(app_and_recorder):
    app, _recorder = app_and_recorder
    platform = app.state.platform
    client = TestClient(app)

    # Positive connect questions in main chat (helper pipeline + real POST /chat).
    for ask in ("how to add my outlook", "how do I connect outlook"):
        assert apps_named(ask) == ["microsoft_365"], ask
        assert own_data_apps(ask) == ["microsoft_365"], ask
        assert _main_chat_doors_for(platform, ask) == [
            M365_CONNECT_DOOR,
            M365_HANDBOOK_DOOR,
        ], ask

        chat_res = client.post(
            "/chat",
            json={"messages": [{"role": "user", "content": ask}]},
        )
        assert chat_res.status_code == 200, chat_res.text
        assert chat_res.json().get("doors") == [
            M365_CONNECT_DOOR,
            M365_HANDBOOK_DOOR,
        ], ask

    # Negative English view idioms: NO Microsoft 365 match and NO door in main
    # chat or on @guide panel turns.
    for idiom in (
        "In my outlook, the market will recover",
        "My outlook on the Q3 numbers is grim",
    ):
        assert apps_named(idiom) == [], idiom
        assert own_data_apps(idiom) == [], idiom
        assert _main_chat_doors_for(platform, idiom) == [], idiom

        chat_res = client.post(
            "/chat",
            json={"messages": [{"role": "user", "content": idiom}]},
        )
        assert chat_res.status_code == 200, chat_res.text
        chat_doors = chat_res.json().get("doors") or []
        assert all("microsoft" not in str(d).lower() for d in chat_doors), (
            idiom,
            chat_doors,
        )

        panel_res = client.post(
            "/chat/panel",
            json={
                "message": f"@guide {idiom}",
                "chat_thread_id": "c-idiom",
                "history": [],
            },
        )
        assert panel_res.status_code == 200, panel_res.text
        guide_entry = next(
            e for e in panel_res.json()["entries"] if e.get("who") == "builtin:guide"
        )
        panel_doors = guide_entry.get("doors") or []
        assert panel_doors == [], (idiom, panel_doors)
