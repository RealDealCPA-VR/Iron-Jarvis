"""Falsifiable tests for v1.834.1 on-demand micro-app chat arming & prompt hints.

Proves across BOTH real chat lanes (POST ``daemon/chat_turn.py`` and stream
``daemon/routes/chat.py`` / ``daemon/chat_stream.py``):
* ``wants_microapp`` triggers on interactive view/table/slider/dashboard/
  reconciler/side-panel phrasings (and follow-ups when a thread already has a
  micro-app), and stays False on plain Q&A, summaries, normal file edits, and
  negated/definitional questions.
* Both chat lanes arm ``microapp_render`` and ``microapp_update`` on Round 1
  and include ``MICROAPP_TOOL_NOTE`` in the prompt when armed.
* Neither lane arms them or includes ``MICROAPP_TOOL_NOTE`` for ``"What is 2+2?"``.
* Calling ``microapp_render`` inside either chat lane persists ``MicroAppRecord``
  and publishes ``microapp.opened`` with the real ``thread_id`` (including
  ``core.turn_ref.CURRENT`` fallback for a brand-new linked chat).
* Paired phones do NOT auto-arm PC-only micro-app tools.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.core import turn_ref
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.chat_turn import run_chat_turn
from iron_jarvis.microapps import arming
from iron_jarvis.microapps.arming import MICROAPP_TOOL_NOTE, wants_microapp
from iron_jarvis.microapps.store import create_microapp, list_microapps_for_thread
from iron_jarvis.microapps.tools import MicroAppRenderTool
from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
from iron_jarvis.phone.context import as_phone
from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.tools.autoselect import wants_microapp as autoselect_wants_microapp
from iron_jarvis.tools.base import ToolContext
from tests._fakes.harness_lane import body, wire

LANES = ("post", "stream")


def _prompt_text(call: dict) -> str:
    """Combine system prompt + user/beside message text seen by the model."""
    parts = [str(call.get("system") or "")]
    for msg in call.get("messages") or ():
        parts.append(str(getattr(msg, "content", "") or ""))
    return "\n".join(parts)


async def _run_plain_chat(platform, b, lane: str) -> None:
    if lane == "stream":
        gen = await stream_chat_turn(platform, BUILTIN_PERSONAS, b)
        async for _chunk in gen:
            pass
    else:
        await run_chat_turn(platform, BUILTIN_PERSONAS, b)


# --------------------------------------------------------------------------- #
# 1. Pure matcher unit tests (wants_microapp + autoselect re-export)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "msg",
    [
        "Open an interactive table comparing these numbers with a threshold slider",
        "Build an interactive dashboard for Q4 expenses",
        "Show a clickable checklist in the side panel",
        "Turn this summary into a filterable table",
        "Create a reconciler with a threshold slider",
        "Spin up a micro-app to compare vendor quotes",
        "Open a side canvas view for these items",
        "Render a live UI widget showing variances",
    ],
)
def test_wants_microapp_positive_phrasings(msg: str) -> None:
    assert wants_microapp(msg) is True
    assert autoselect_wants_microapp(msg) is True


@pytest.mark.parametrize(
    "msg",
    [
        "",
        "What is 2+2?",
        "Explain how MACRS depreciation works.",
        "Summarize this PDF in three bullet points.",
        "Draft an email to Alice about the Q3 filing.",
        "Fix the typo in README.md and save it.",
        "Rename invoice.pdf to 2026-invoice.pdf.",
        "Don't open an interactive dashboard, just answer in text.",
        "What is an interactive dashboard?",
    ],
)
def test_wants_microapp_negative_phrasings(msg: str) -> None:
    assert wants_microapp(msg, has_existing=False) is False
    assert autoselect_wants_microapp(msg, has_existing=False) is False


def test_wants_microapp_followup_requires_existing_view() -> None:
    followup = "Add a filter column to the table"
    assert wants_microapp(followup, has_existing=False) is False
    assert wants_microapp(followup, has_existing=True) is True


# --------------------------------------------------------------------------- #
# 2. Both real chat lanes: Round-1 arming, prompt hint, persistence & event
# --------------------------------------------------------------------------- #
@pytest.mark.asyncio
@pytest.mark.parametrize("lane", LANES)
async def test_both_chat_lanes_arm_render_and_emit_microapp_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    platform = build_platform(str(tmp_path / f"home_{lane}"))
    ws = tmp_path / f"ws_{lane}"
    ws.mkdir()
    published = []
    platform.event_bus.add_handler(lambda ev: published.append(ev))
    try:
        thread_id = f"thread_micro_{lane}_42"
        model = wire(
            platform,
            monkeypatch,
            [
                [
                    ToolCall(
                        id=f"tc_{lane}_1",
                        name="microapp_render",
                        arguments={
                            "title": "Threshold Comparison",
                            "html": "<div id='app'>Threshold table</div>",
                            "initial_state": {"threshold": 50},
                        },
                    )
                ],
                "Opened the interactive threshold table in the side canvas.",
            ],
        )
        req = body(
            ws,
            "Open an interactive table comparing these numbers with a threshold slider",
            auto_tools=True,
            thread_id=thread_id,
        )
        await _run_plain_chat(platform, req, lane)

        assert len(model.calls) >= 1, f"{lane}: model was never called"
        first_call = model.calls[0]
        assert "microapp_render" in first_call["tools"], (lane, first_call["tools"])
        assert "microapp_update" in first_call["tools"], (lane, first_call["tools"])
        assert MICROAPP_TOOL_NOTE in _prompt_text(first_call), f"{lane}: missing MICROAPP_TOOL_NOTE"

        # Persisted under the real thread_id.
        rows = list_microapps_for_thread(platform.engine, thread_id)
        assert len(rows) == 1
        rec = rows[0]
        assert rec.title == "Threshold Comparison"
        assert rec.thread_id == thread_id
        assert rec.version == 1

        # Emitted microapp.opened with matching thread_id and canvas_path.
        opened = [e for e in published if e.type == "microapp.opened"]
        assert len(opened) == 1
        assert opened[0].payload["microapp_id"] == rec.id
        assert opened[0].payload["thread_id"] == thread_id
        assert opened[0].payload["canvas_path"] == f"microapp://{rec.id}"
    finally:
        platform.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", LANES)
async def test_both_chat_lanes_do_not_arm_microapp_for_plain_qa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    platform = build_platform(str(tmp_path / f"home_qa_{lane}"))
    ws = tmp_path / f"ws_qa_{lane}"
    ws.mkdir()
    try:
        model = wire(platform, monkeypatch, ["4"])
        req = body(ws, "What is 2+2?", auto_tools=True, thread_id=f"thread_qa_{lane}")
        await _run_plain_chat(platform, req, lane)

        assert len(model.calls) >= 1
        first_call = model.calls[0]
        assert "microapp_render" not in first_call["tools"]
        assert "microapp_update" not in first_call["tools"]
        assert MICROAPP_TOOL_NOTE not in _prompt_text(first_call)
    finally:
        platform.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", LANES)
async def test_both_chat_lanes_arm_on_followup_when_thread_has_microapp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    platform = build_platform(str(tmp_path / f"home_fu_{lane}"))
    ws = tmp_path / f"ws_fu_{lane}"
    ws.mkdir()
    try:
        thread_id = f"thread_existing_{lane}"
        create_microapp(
            platform.engine,
            thread_id=thread_id,
            title="Expense Table",
            html="<table></table>",
            workspace=str(ws),
        )
        model = wire(platform, monkeypatch, ["Updated."])
        req = body(
            ws,
            "Add a filter column to the table",
            auto_tools=True,
            thread_id=thread_id,
        )
        await _run_plain_chat(platform, req, lane)

        assert len(model.calls) >= 1
        assert "microapp_render" in model.calls[0]["tools"]
        assert "microapp_update" in model.calls[0]["tools"]
    finally:
        platform.engine.dispose()


# --------------------------------------------------------------------------- #
# 3. Phone suppression, live turn_ref fallback, and clean module boundary
# --------------------------------------------------------------------------- #
def test_paired_phone_does_not_auto_arm_microapp_tools(tmp_path: Path) -> None:
    platform = build_platform(str(tmp_path / "home_phone"))
    ws = tmp_path / "ws_phone"
    ws.mkdir()
    try:
        d = SimpleNamespace(platform=platform)
        req = body(
            ws,
            "Open an interactive table comparing these numbers with a threshold slider",
            auto_tools=True,
            thread_id="thread_phone_1",
        )
        with as_phone("phone_1", "Pocket", True):
            armed, auto = CT._resolve_armed_tools(d, req)
        assert "microapp_render" not in armed
        assert "microapp_update" not in armed
        assert "microapp_render" not in auto
    finally:
        platform.engine.dispose()


@pytest.mark.asyncio
async def test_microapp_render_uses_live_turn_ref_thread_id_when_ctx_thread_empty(
    tmp_path: Path,
) -> None:
    platform = build_platform(str(tmp_path / "home_turnref"))
    ws = tmp_path / "ws_turnref"
    ws.mkdir()
    published = []
    platform.event_bus.add_handler(lambda ev: published.append(ev))
    try:
        ctx = ToolContext(
            workspace=ws,
            session_id="chat",
            agent_run_id="chat",
            turn_id="turn_new_chat_1",
            thread_id="",  # unsaved when turn began, linked mid-turn via turn_ref
            config=platform.config,
            event_bus=platform.event_bus,
            engine=platform.engine,
        )
        ref = turn_ref.TurnRef(
            turn_id="turn_new_chat_1",
            thread_id=lambda: "thread_linked_99",
            looked_at=lambda: True,
        )
        with turn_ref.scope(ref):
            res = await MicroAppRenderTool().execute(
                {"title": "Linked View", "html": "<p>Live</p>"}, ctx
            )
        assert res.ok is True
        rows = list_microapps_for_thread(platform.engine, "thread_linked_99")
        assert len(rows) == 1
        opened = [e for e in published if e.type == "microapp.opened"]
        assert len(opened) == 1
        assert opened[0].payload["thread_id"] == "thread_linked_99"
    finally:
        platform.engine.dispose()


def test_arming_module_has_no_forbidden_monolith_imports() -> None:
    src = Path(arming.__file__).read_bytes().decode("utf-8").replace("\r\n", "\n")
    tree = ast.parse(src, filename="arming.py")
    forbidden = (
        "iron_jarvis.daemon.chat_turn",
        "iron_jarvis.daemon.routes",
        "iron_jarvis.agents.runtime",
        "iron_jarvis.hosted.service",
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden), alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith(forbidden), mod
            assert not (
                node.level >= 2
                and mod.startswith(("daemon.chat_turn", "daemon.routes", "agents.runtime", "hosted.service"))
            ), mod
