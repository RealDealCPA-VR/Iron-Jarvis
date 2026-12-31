"""Outlook & Microsoft 365 recognition, setup page door, and @guide panel doors.

Covers:
1. ``connectors.app_names``:
   - lowercase ``outlook`` after connect/setup verbs (without ``my``) names
     ``microsoft_365`` while preserving 100% of view-idiom exclusions;
   - how/where-to-connect/add/set-up/configure/integrate questions include the
     named catalog app in ``own_data_apps`` and ``connect_offers``, while
     general/encyclopedic/modifier/product questions still return ``[]``.
2. ``daemon.page_doors``:
   - ``PageStep("microsoft_365_setup", ...)`` placed after ``vendor_approval``
     and ``signin_microsoft``, opening the Handbook setup steps beside the
     Connect door without colliding on ``href``;
   - phone/mail-client/internal-setting near-misses excluded.
3. Linear-time regex safety on 60,000-char pathological inputs in a subprocess.
4. ``daemon.routes.agents_panel`` + ``daemon.chat_append``:
   - ``POST /chat/panel`` strips ``@mentions``, computes ``with_connect_door``
     (with blocking ``app_states`` off the event loop) + ``with_page_door``,
     attaches ``doors`` onto non-error, non-``sat_out`` ``builtin:guide``
     entries, and persists ``doors`` onto both the chat thread and panel room.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import iron_jarvis.connectors.app_names as AN
import iron_jarvis.daemon.routes.chat as chat_routes
from iron_jarvis.connectors.app_names import apps_named, connect_offers, own_data_apps
from iron_jarvis.core.turns import TURNS
from iron_jarvis.daemon import doors as D
from iron_jarvis.daemon import page_doors as P
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_append import LINE_KEYS, append_to_chat_thread
from iron_jarvis.daemon.chat_turn import run_chat_turn
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from tests.test_connect_door_v13590 import _done, _stream

ROOT = Path(__file__).resolve().parents[1]
M365_NAME = "Microsoft 365 (Outlook, Calendar, OneDrive)"
M365_CONNECT_DOOR = {
    "href": "/settings?section=connections-apps",
    "label": f"Connect {M365_NAME} in Settings",
}
M365_HANDBOOK_DOOR = {
    "href": f"/help?guide=handbook&section={P.M365_ADMIN_SECTION}",
    "label": "Read the Microsoft 365 setup steps",
}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ("PIXIO_API_KEY", "OPENAI_API_KEY", "IRONJARVIS_MEDIA_FAKE"):
        monkeypatch.delenv(var, raising=False)
    for tid in TURNS.running_ids():
        TURNS.release(tid)
    yield
    for tid in TURNS.running_ids():
        TURNS.release(tid)


@pytest.fixture()
def app(tmp_path, monkeypatch):
    application = create_app(str(tmp_path))
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    return application


# --------------------------------------------------------------------------- #
# 1. app_names: lowercase outlook + connect/add questions vs view idioms
# --------------------------------------------------------------------------- #

OUTLOOK_CONNECT_PHRASINGS = [
    "how do I connect outlook",
    "connect outlook",
    "connect outlook for me",
    "how do I connect outlook on this PC",
    "how to add my outlook",
    "how to add outlook",
    "add outlook",
    "how do I connect my outlook",
    "where do I add Microsoft 365",
    "set up outlook",
    "setup outlook",
    "link outlook",
    "hook up outlook",
    "configure outlook",
    "enable outlook",
    "integrate outlook",
    "reconnect outlook",
    "turn on outlook",
    "how to add my work outlook",
    "connect my personal outlook",
    "how do I configure Microsoft 365",
    "how do I integrate Outlook with Iron Jarvis",
    "how to add an Outlook account",
]


@pytest.mark.parametrize("text", OUTLOOK_CONNECT_PHRASINGS)
def test_outlook_and_m365_connect_questions_name_and_offer_microsoft_365(text: str):
    assert apps_named(text) == ["microsoft_365"], text
    assert own_data_apps(text) == ["microsoft_365"], text
    not_connected_rows = [
        {"id": "microsoft_365", "name": M365_NAME, "state": "not_connected"}
    ]
    assert connect_offers(text, not_connected_rows) == [
        {"id": "microsoft_365", "name": M365_NAME}
    ], text
    for other_state in ("connected", "off", "signin", "not_working"):
        assert (
            connect_offers(
                text, [{"id": "microsoft_365", "name": M365_NAME, "state": other_state}]
            )
            == []
        )


@pytest.mark.parametrize(
    "text, expected",
    [
        ("how to connect slack", ["slack"]),
        ("where do I add Notion", ["notion"]),
        ("how do I add my Gmail account", ["gmail"]),
        ("how do I configure GitHub", ["github"]),
        ("where to set up Dropbox", ["dropbox"]),
    ],
)
def test_connect_and_add_questions_offer_other_catalog_apps(
    text: str, expected: list[str]
):
    assert own_data_apps(text) == expected, text


OUTLOOK_VIEW_IDIOMS = [
    "my outlook on life",
    "the outlook for 2027",
    "In my outlook, the market will recover",
    "From my outlook as an investor this is risky",
    "My outlook on the Q3 numbers is grim, help me write the memo",
    "give me your outlook on the market",
    "what's the outlook for the market in 2027",
    "in our outlook, the plan is sound",
    "my personal outlook on life is bright",
    "add outlook for 2027 to the deck",
    "add outlook on the market",
]


@pytest.mark.parametrize("text", OUTLOOK_VIEW_IDIOMS)
def test_outlook_view_idioms_name_and_offer_nothing(text: str):
    assert apps_named(text) == [], text
    assert own_data_apps(text) == [], text


GENERAL_NO_OFFER_CASES = [
    "explain how postgres indexes work",
    "Write a LinkedIn post about our GitHub launch",
    "a post about our GitHub launch",
    "stripe the table rows",
    "what is Notion?",
    "add the Stripe button to the checkout page",
    "add the Stripe and PayPal buttons to checkout",
    "how to add a Gmail filter for the newsletters",
    "integrate our checkout with Stripe",
    "how do I archive a channel in slack",
    "look up how to share a folder in my google drive",
]


@pytest.mark.parametrize("text", GENERAL_NO_OFFER_CASES)
def test_general_and_modifier_phrases_offer_no_connect_door(text: str):
    assert own_data_apps(text) == [], text
    rows = [
        {"id": cid, "name": cid, "state": "not_connected"} for cid in apps_named(text)
    ]
    assert connect_offers(text, rows) == [], text


# --------------------------------------------------------------------------- #
# 2. page_doors: microsoft_365_setup step, priority, near-misses, both doors
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "text",
    [
        "how to add my outlook",
        "how do I connect outlook",
        "how do I connect my outlook",
        "where do I add Microsoft 365",
        "set up Microsoft 365 for me",
        "hook up Office 365",
        "link my M365",
        "configure my Outlook",
        "connect my work Outlook",
        "how do I connect outlook on this PC",
    ],
)
def test_microsoft_365_setup_page_step_matches_connect_requests(text: str):
    step = P.page_step(text)
    assert step is not None and step.id == "microsoft_365_setup", (text, step)
    assert step.door() == M365_HANDBOOK_DOOR


def test_microsoft_365_setup_priority_and_line_invariants():
    ids = [s.id for s in P.STEPS]
    assert ids.index("vendor_approval") < ids.index("microsoft_365_setup")
    assert ids.index("signin_microsoft") < ids.index("microsoft_365_setup")

    # Specific admin-approval and sign-in messages keep their dedicated steps.
    assert (
        P.page_step("my IT admin needs to grant admin consent for Microsoft 365").id
        == "vendor_approval"
    )
    assert P.page_step("sign in to Microsoft 365").id == "signin_microsoft"
    assert (
        P.page_step("can you sign in to my Outlook so you can read my mail").id
        == "signin_microsoft"
    )

    step = next(s for s in P.STEPS if s.id == "microsoft_365_setup")
    assert P.DIRECTORY_PLACE in step.line
    assert "Personal account" in step.line
    assert "Work or school account" in step.line
    assert "Application (client) ID" in step.line
    assert "Sign in to Microsoft" in step.line
    assert "draft" in step.line and "never sends" in step.line
    assert "Local only" in step.line and "own models" in step.line
    assert "app_connect cannot connect" in step.line


@pytest.mark.parametrize(
    "text",
    [
        "connect my Gmail to Outlook on my phone",
        "connect my Outlook on my phone",
        "set up Outlook on my iPhone",
        "set up Microsoft 365 on my new laptop",
        "add my Outlook to Apple Mail",
        "connect Outlook with Thunderbird",
        "how do I make a rule in Outlook to sort my mail?",
        "set Outlook as the default mail app",
        "turn on Outlook's out-of-office",
        "In my outlook, the market will recover",
        "My outlook on the Q3 numbers is grim, help me write the memo",
    ],
)
def test_microsoft_365_setup_excludes_device_mail_client_and_setting_near_misses(
    text: str,
):
    assert P.page_step(text) is None, (text, P.page_step(text))


def test_with_connect_door_and_with_page_door_produce_both_m365_doors_in_order():
    offers = [{"id": "microsoft_365", "name": M365_NAME}]
    combined = D.collect_doors(
        P.with_page_door(D.with_connect_door([], offers), "how to add my outlook")
    )
    assert combined == [M365_CONNECT_DOOR, M365_HANDBOOK_DOOR]


@pytest.mark.parametrize("lane", ["stream", "post"])
@pytest.mark.parametrize("text", ["how to add my outlook", "how do I connect outlook"])
def test_both_main_chat_lanes_return_connect_and_handbook_doors(
    app, lane: str, text: str
):
    body = {
        "messages": [{"role": "user", "content": text}],
        "tools": [],
        "approval_mode": "approve_for_me",
        "auto_tools": True,
    }
    if lane == "stream":

        async def _fake_stream(*_a: Any, **_kw: Any):
            yield {"type": "text", "text": "Open Settings or the Handbook below."}
            yield {
                "type": "final",
                "response": LLMResponse(
                    text="Open Settings or the Handbook below.", usage={}
                ),
                "provider": "mock",
                "model": "mock",
            }

        app.state.platform.router.stream = _fake_stream
        out = _done(_stream(app, body))
    else:

        class _PostRouter:
            default_provider = "mock"

            async def complete(self, **_kw: Any) -> RouteResult:
                return RouteResult(
                    LLMResponse(text="Open Settings or the Handbook below.", usage={}),
                    "mock",
                    "mock",
                )

        app.state.platform.router = _PostRouter()
        out = asyncio.run(run_chat_turn(app.state.platform, {}, ChatBody(**body)))

    assert out["doors"] == [M365_CONNECT_DOOR, M365_HANDBOOK_DOOR]


# --------------------------------------------------------------------------- #
# 3. Linear-time regex safety on pathological inputs
# --------------------------------------------------------------------------- #

_LINEAR_PROBE = r"""
import sys, time
from iron_jarvis.connectors.app_names import apps_named, own_data_apps, _compiled
from iron_jarvis.daemon import page_doors as P

n = int(sys.argv[1])
pieces = [
    "connect outlook ",
    "how to add my work outlook ",
    "in my outlook as an investor ",
    "set up microsoft 365 on my ",
    "connect my outlook to ",
    "where do I add Microsoft 365 ",
]
t0 = time.perf_counter()
for piece in pieces:
    big = (piece * (n // len(piece) + 1))[:n]
    for _cid, rx in _compiled():
        rx.search(big)
    apps_named(big)
    own_data_apps(big)
    P._M365_CONNECT.search(big)
    P.page_steps(big)
print(time.perf_counter() - t0)
"""


def test_outlook_and_m365_patterns_are_linear_on_pathological_input():
    run = subprocess.run(
        [sys.executable, "-c", _LINEAR_PROBE, "60000"],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=str(ROOT),
        env={
            **os.environ,
            "PYTHONPATH": str(ROOT / "src")
            + os.pathsep
            + os.environ.get("PYTHONPATH", ""),
        },
    )
    assert run.returncode == 0, run.stderr[-2000:]
    assert float(run.stdout.strip()) < 20.0, run.stdout


# --------------------------------------------------------------------------- #
# 4. POST /chat/panel: @guide doors contract, off-loop status check & persistence
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "prompt",
    [
        "@guide how to add my outlook",
        "@guide how do I connect outlook",
        "@guide, where do I add Microsoft 365?",
    ],
)
def test_chat_panel_guide_reply_attaches_and_persists_both_m365_doors(
    app, monkeypatch, prompt: str
):
    status_threads: list[str] = []
    real_app_states = AN.app_states

    def _spy_app_states(*args: Any, **kwargs: Any):
        status_threads.append(threading.current_thread().name)
        return real_app_states(*args, **kwargs)

    monkeypatch.setattr(AN, "app_states", _spy_app_states)

    client = TestClient(app)
    saved = client.put(
        "/chat/threads/new",
        json={"messages": [{"role": "user", "content": prompt}]},
    )
    assert saved.status_code == 200, saved.text
    tid = saved.json()["id"]

    res = client.post(
        "/chat/panel",
        json={
            "message": prompt,
            "chat_thread_id": tid,
            "thread_id": tid,
            "history": [{"who": "user", "content": prompt}],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["mode"] == "panel"
    assert body["spoke"] == ["builtin:guide"]

    guide_entries = [e for e in body["entries"] if e.get("who") == "builtin:guide"]
    assert len(guide_entries) == 1
    expected_doors = [M365_CONNECT_DOOR, M365_HANDBOOK_DOOR]
    assert guide_entries[0]["doors"] == expected_doors

    # Blocking app_states ran on a worker thread via asyncio.to_thread.
    assert status_threads, "app_states was called"
    assert all(name != threading.main_thread().name for name in status_threads), status_threads

    # Persisted on the saved chat thread via panel_reply_lines -> chat_append.
    assert "doors" in LINE_KEYS
    assert body["appended"] is True
    chat_msgs = client.get(f"/chat/threads/{tid}").json()["messages"]
    assert chat_msgs[-1]["panelWho"] == "builtin:guide"
    assert chat_msgs[-1]["doors"] == expected_doors

    # Persisted on the panel room record as well.
    room_msgs = client.get(f"/agents/threads/{body['thread_id']}").json()["messages"]
    room_guide = [m for m in room_msgs if m.get("who") == "builtin:guide"]
    assert room_guide and room_guide[-1]["doors"] == expected_doors


def test_chat_panel_sticky_followup_without_at_attaches_guide_doors(app):
    client = TestClient(app)
    res = client.post(
        "/chat/panel",
        json={
            "message": "how to add my outlook",
            "mentions": ["guide"],
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    guide_entry = next(e for e in body["entries"] if e.get("who") == "builtin:guide")
    assert guide_entry["doors"] == [M365_CONNECT_DOOR, M365_HANDBOOK_DOOR]


def test_chat_panel_omits_doors_for_non_guide_view_idiom_error_and_sat_out(
    app, monkeypatch
):
    client = TestClient(app)

    # 1. Non-guide seat (@builder) does not carry Guide setup doors.
    r_builder = client.post(
        "/chat/panel",
        json={"message": "@builder how to add my outlook"},
    )
    assert r_builder.status_code == 200
    builder_entry = next(
        e for e in r_builder.json()["entries"] if e.get("who") == "builtin:builder"
    )
    assert "doors" not in builder_entry

    # 2. View idiom on @guide produces no doors.
    r_idiom = client.post(
        "/chat/panel",
        json={
            "message": "@guide My outlook on the Q3 numbers is grim, help me write the memo"
        },
    )
    assert r_idiom.status_code == 200
    idiom_entry = next(
        e for e in r_idiom.json()["entries"] if e.get("who") == "builtin:guide"
    )
    assert "doors" not in idiom_entry

    # 3. Local-only sat_out entry receives no doors.
    from iron_jarvis.agents.threads import AgentThreads

    monkeypatch.setattr(
        AgentThreads,
        "_local_only_sat_out",
        lambda self, p, seat, d, remote_record: "Sitting this round out for Local only.",
    )
    r_sat_out = client.post(
        "/chat/panel",
        json={"message": "@guide how to add my outlook", "local_only": True},
    )
    assert r_sat_out.status_code == 200
    sat_entry = next(
        e for e in r_sat_out.json()["entries"] if e.get("who") == "builtin:guide"
    )
    assert sat_entry.get("sat_out") == "local_only"
    assert "doors" not in sat_entry

    # 4. Error entry receives no doors.
    monkeypatch.setattr(
        AgentThreads,
        "_local_only_sat_out",
        lambda self, p, seat, d, remote_record: "",
    )

    async def _boom(self, *args: Any, **kwargs: Any) -> str:
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(AgentThreads, "_speak_local", _boom)
    r_err = client.post(
        "/chat/panel",
        json={"message": "@guide how to add my outlook"},
    )
    assert r_err.status_code == 200
    err_entry = next(
        e for e in r_err.json()["entries"] if e.get("who") == "builtin:guide"
    )
    assert err_entry.get("error")
    assert "doors" not in err_entry


def test_chat_append_sanitizes_line_doors(app):
    engine = app.state.platform.engine
    client = TestClient(app)
    tid = client.put(
        "/chat/threads/new",
        json={"messages": [{"role": "user", "content": "hi"}]},
    ).json()["id"]
    out = append_to_chat_thread(
        engine,
        tid,
        [
            {
                "role": "assistant",
                "content": "Here are the links.",
                "panelWho": "builtin:guide",
                "panelThreadId": "athr_1",
                "doors": [
                    M365_CONNECT_DOOR,
                    M365_HANDBOOK_DOOR,
                    {"href": "https://evil.example/phish", "label": "dropped"},
                    {"href": "/connections", "label": "Sign in", "press": "evil-cli"},
                    {"href": "/connections", "label": "Sign in to Codex", "press": "codex-cli"},
                ],
            }
        ],
    )
    assert out["ok"] is True and out["appended"] == 1
    stored = client.get(f"/chat/threads/{tid}").json()["messages"][-1]
    assert stored["doors"] == [
        M365_CONNECT_DOOR,
        M365_HANDBOOK_DOOR,
        {"href": "/connections", "label": "Sign in"},
    ]
