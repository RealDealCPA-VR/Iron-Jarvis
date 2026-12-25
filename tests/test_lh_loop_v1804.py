"""Falsifiable Stage 2 integration tests for Window-Aware Local Frontier Native Harness (v1.804.0).

Covers all 8 runtime integrations end-to-end across both chat lanes
(``daemon/chat_turn.py`` and ``daemon/routes/chat.py``), ``agents/runtime.py``,
``platform._reply_facts``, ``/diagnostics``, ``daemon/chat_engine/``,
``harness/local_tuning.py``, ``harness/mode.py``, ``tools/builtins.py``,
``sandbox/shell_tool.py``, background local utilities, and
``POST /build/sessions/{thread_id}/prewarm``.

Every test is falsifiable: reverting any single wiring item breaks its test.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from iron_jarvis.core.models import AgentType, Session
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.chat_engine import context as chat_ctx
from iron_jarvis.daemon.chat_engine import prep as chat_prep
from iron_jarvis.daemon.routes import build as build_routes
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.daemon.routes.settings import diagnostics_snapshot
from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody
from iron_jarvis.fleet.models import FleetNode, ModelEntry, NodeSnapshot
from iron_jarvis.harness import compactor as compactor_mod
from iron_jarvis.harness import hydrate as hydrate_mod
from iron_jarvis.harness import local_tuning
from iron_jarvis.harness import mode as harness_mode
from iron_jarvis.harness import prefix_cache
from iron_jarvis.harness import sessions as harness_sessions
from iron_jarvis.harness.reply_summary import ReplySummary
from iron_jarvis.personas import BUILTIN_PERSONAS
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import own_work
from iron_jarvis.providers.adapters.base import LLMMessage, LLMResponse, ToolCall
from iron_jarvis.providers.local import coding_sampling_defaults
from iron_jarvis.providers.reply_budget import (
    ReplyBudget,
    forget_learned,
    record_vram_telemetry,
)
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.sandbox.base import SandboxResult
from iron_jarvis.sandbox.native import NativeSandbox
from iron_jarvis.sandbox.shell_tool import SandboxedShellTool
from iron_jarvis.tools.base import ToolContext
from iron_jarvis.tools.builtins import ReadFileTool


@pytest.fixture(autouse=True)
def _clean_process_state():
    own_work.reset_for_tests()
    forget_learned()
    prefix_cache.clear_session_maps()
    yield
    own_work.reset_for_tests()
    forget_learned()
    prefix_cache.clear_session_maps()


def _make_platform(tmp_path: Path, *, default_provider: str = "ollama", default_model: str = "qwen3:32b"):
    plat = build_platform(str(tmp_path), defer_mcp=True)
    plat.config.default_provider = default_provider
    plat.config.default_model = default_model
    plat.config.capability_search = False
    plat.config.capability_route = False
    plat.config.capability_look_first = False
    plat.config.chat_folder_rules = False
    return plat


def _body(ws: Path, text: str, *, provider: str = "ollama", model: str = "qwen3:32b", **extra: Any) -> ChatBody:
    return ChatBody(
        messages=[ChatMessageBody(role="user", content=text)],
        provider=provider,
        model=model,
        workspace_dir=str(ws),
        auto_tools=True,
        turn_id=extra.pop("turn_id", "t_lh_1"),
        thread_id=extra.pop("thread_id", "th_lh_1"),
        **extra,
    )


async def _collect_stream(platform: Any, body: ChatBody, **kwargs: Any) -> dict[str, Any]:
    from iron_jarvis.daemon.chat_stream import stream_chat_turn

    events: list[tuple[str, Any]] = []
    done_payload: dict[str, Any] = {}
    gen = await stream_chat_turn(platform, BUILTIN_PERSONAS, body, **kwargs)
    async for raw in gen:
        lines = [ln for ln in raw.splitlines() if ln.strip()]
        ev_name = ""
        ev_data = ""
        for ln in lines:
            if ln.startswith("event:"):
                ev_name = ln.split(":", 1)[1].strip()
            elif ln.startswith("data:"):
                ev_data = ln.split(":", 1)[1].strip()
        if ev_name:
            import json as _json

            try:
                parsed = _json.loads(ev_data) if ev_data else {}
            except Exception:
                parsed = ev_data
            events.append((ev_name, parsed))
            if ev_name == "done" and isinstance(parsed, dict):
                done_payload = parsed
    return {"events": events, "done": done_payload}


class _RecordingRouter:
    """Async router double that records every call's full kwargs & active GPU priority."""

    def __init__(
        self,
        responses: list[LLMResponse],
        *,
        provider: str = "ollama",
        model: str = "qwen3:32b",
        check_url: str = "",
    ) -> None:
        self._responses = list(responses)
        self._provider = provider
        self._model = model
        self._check_url = check_url
        self.calls: list[dict[str, Any]] = []
        self.busy_at_call: list[bool] = []
        self.prewarm_calls: list[dict[str, Any]] = []

    def _next(self) -> LLMResponse:
        if len(self._responses) > 1:
            return self._responses.pop(0)
        return self._responses[0]

    async def complete(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        system: str = "",
        messages: list[LLMMessage] | None = None,
        tools: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
        task_class: str | None = None,
        reasoning: str = "",
        pin: bool = False,
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ) -> RouteResult:
        self.calls.append({
            "kind": "complete",
            "provider": provider,
            "model": model,
            "system": system,
            "messages": list(messages or []),
            "tools": list(tools or []),
            "reasoning": reasoning,
            "think": think,
            "sampling": sampling,
            "slot_id": slot_id,
        })
        self.busy_at_call.append(own_work.interactive_local_busy(self._check_url))
        return RouteResult(
            self._next(),
            provider or self._provider,
            model or self._model,
            requested=provider or "",
            reason="explicit" if provider else "default",
        )

    async def stream(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        system: str = "",
        messages: list[LLMMessage] | None = None,
        tools: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
        task_class: str | None = None,
        reasoning: str = "",
        pin: bool = False,
        think: bool | str | None = None,
        sampling: dict[str, Any] | None = None,
        slot_id: int | None = None,
    ):
        self.calls.append({
            "kind": "stream",
            "provider": provider,
            "model": model,
            "system": system,
            "messages": list(messages or []),
            "tools": list(tools or []),
            "reasoning": reasoning,
            "think": think,
            "sampling": sampling,
            "slot_id": slot_id,
        })
        self.busy_at_call.append(own_work.interactive_local_busy(self._check_url))
        resp = self._next()
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {
            "type": "final",
            "response": resp,
            "provider": provider or self._provider,
            "model": model or self._model,
            "requested": provider or "",
            "reason": "explicit" if provider else "default",
        }

    async def prewarm_prefix(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        system: str,
        tools: list[dict[str, Any]] | None = None,
        prefix_hash: str = "",
        slot_id: int | None = None,
    ) -> bool:
        self.prewarm_calls.append({
            "provider": provider,
            "model": model,
            "system": system,
            "tools": list(tools or []),
            "prefix_hash": prefix_hash,
            "slot_id": slot_id,
        })
        return True


# ============================================================================
# 1. VRAM spill forwarding (`platform._reply_facts` + `/diagnostics`)
# ============================================================================


def test_1_vram_spill_forwarding_reply_facts_and_diagnostics(tmp_path: Path):
    platform = _make_platform(tmp_path)
    node = FleetNode(
        id="local-ollama",
        label="Local Ollama",
        kind="ollama",
        base_url="http://127.0.0.1:11434",
        default_model="qwen3:32b",
        enabled=True,
        routable=True,
    )
    platform.fleet.add(node)
    platform.fleet.register_providers(platform.providers, secret_resolver=platform.secrets.get)
    prov = "fleet-local-ollama"

    # Case A: When fleet_sampler reports NO VRAM bytes yet, _reply_facts omits
    # vram_spilled / vram_ratio so ReplyBudget.facts() can fall back to live
    # Ollama /api/ps telemetry recorded via record_vram_telemetry().
    clean_snap = NodeSnapshot(
        node=node,
        reachable=True,
        models=[ModelEntry(id="qwen3:32b", loaded=True, context_length=32768)],
    )
    platform.fleet_sampler = SimpleNamespace(latest=lambda nid: clean_snap if nid == node.id else None)
    facts_clean = platform.providers.reply_facts(prov, "qwen3:32b")
    assert "vram_spilled" not in facts_clean
    assert "vram_ratio" not in facts_clean

    # Live /api/ps probe fallback works because _reply_facts didn't shadow it!
    record_vram_telemetry("http://127.0.0.1:11434/api/chat", "qwen3:32b", 10_000, 6_000)
    rb = ReplyBudget(prov, "http://127.0.0.1:11434/api/chat", facts=platform.providers.reply_facts)
    live_facts = rb.facts("qwen3:32b")
    assert live_facts["vram_spilled"] is True
    assert live_facts["vram_ratio"] == pytest.approx(0.6)

    # Diagnostics also reports live /api/ps spill truthfully while preserving keys.
    forget_learned()
    spill_snap = NodeSnapshot(
        node=node,
        reachable=True,
        models=[
            ModelEntry(
                id="qwen3:32b",
                loaded=True,
                context_length=32768,
                size_bytes=20_000,
                vram_bytes=12_000,
                vram_spilled=True,
                vram_ratio=0.6,
            )
        ],
    )
    platform.fleet_sampler = SimpleNamespace(latest=lambda nid: spill_snap if nid == node.id else None)

    # Case B: Sampler-injected spill forwards directly through _reply_facts.
    facts_spilled = platform.providers.reply_facts(prov, "qwen3:32b")
    assert facts_spilled["vram_spilled"] is True
    assert facts_spilled["vram_ratio"] == pytest.approx(0.6)

    # Case C: /diagnostics snapshot surfaces vram_spilled & vram_ratio on the
    # matching local provider row while leaving non-local/clean rows untouched.
    snap = diagnostics_snapshot(platform)
    row = next(r for r in snap["providers"] if r["provider"] == prov)
    assert row["vram_spilled"] is True
    assert row["vram_ratio"] == pytest.approx(0.6)
    mock_row = next(r for r in snap["providers"] if r["provider"] == "mock")
    assert "vram_spilled" not in mock_row
    assert "vram_ratio" not in mock_row


# ============================================================================
# 2. Skip redundant capability_search.route_request in local coding harness
# ============================================================================


@pytest.mark.asyncio
async def test_2_skip_route_request_on_local_coding_harness_both_lanes(tmp_path: Path, monkeypatch):
    from iron_jarvis.capability_search import route as cap_route

    ws = tmp_path / "repo"
    ws.mkdir()
    platform = _make_platform(tmp_path)
    platform.config.ollama_base_url = "http://127.0.0.1:11434"
    platform.config.capability_search = True
    platform.config.capability_route = True

    route_calls: list[dict[str, Any]] = []

    async def _spy_route_request(d, body, provider, model, **kw):
        route_calls.append({"provider": provider, "model": model, "kw": kw})
        return None

    monkeypatch.setattr(cap_route, "route_request", _spy_route_request)

    router = _RecordingRouter([LLMResponse(text="Done.", usage={"input_tokens": 10, "output_tokens": 5})])
    platform.router = router
    d = SimpleNamespace(platform=platform)
    body = _body(ws, "Please inspect and refactor the authentication handler in this project")

    # POST lane: local coding harness -> 0 route_request calls
    await chat_turn.run_chat_turn(platform, BUILTIN_PERSONAS, body, harness=True)
    assert route_calls == []

    # Stream lane: local coding harness -> 0 route_request calls
    await _collect_stream(platform, body, harness=True)
    assert route_calls == []

    # Direct defense-in-depth check on start_route_first even if plain_chat=True
    prep = chat_turn._PrepGroup()
    res = chat_turn.start_route_first(
        prep,
        d,
        body,
        "ollama",
        "qwen3:32b",
        low_trust=False,
        plain_chat=True,
        harness=SimpleNamespace(is_local=True),
    )
    assert res is None
    assert route_calls == []

    # Plain non-coding chat (harness=None) STILL triggers route_request cleanly!
    plain_router = _RecordingRouter([LLMResponse(text="Sure.", usage={"input_tokens": 10, "output_tokens": 5})])
    platform.router = plain_router
    plain_body = _body(ws, "Can you check my recent calendar meetings for tomorrow morning?")
    await chat_turn.run_chat_turn(platform, BUILTIN_PERSONAS, plain_body, harness=None)
    assert len(route_calls) == 1


# ============================================================================
# 3. Deterministic Turn-1 Pre-Turn Context Hydration (both lanes, KV safe)
# ============================================================================


@pytest.mark.asyncio
async def test_3_pre_turn_hydration_both_lanes_kv_prefix_byte_identical(tmp_path: Path):
    ws = tmp_path / "repo"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "calc.py").write_text(
        "def compute_tax(amount: float) -> float:\n    return amount * 0.25\n",
        encoding="utf-8",
    )
    (ws / "src" / "other.py").write_text(
        "def format_total(val: float) -> str:\n    return f'${val:.2f}'\n",
        encoding="utf-8",
    )

    platform = _make_platform(tmp_path)
    d = SimpleNamespace(platform=platform)

    # POST lane: Turn 1 names src/calc.py:2, Turn 2 names src/other.py:2
    post_router = _RecordingRouter([
        LLMResponse(text="Fixed tax.", usage={"input_tokens": 20, "output_tokens": 8}),
        LLMResponse(text="Fixed format.", usage={"input_tokens": 20, "output_tokens": 8}),
    ])
    platform.router = post_router
    await chat_turn.run_chat_turn(platform, BUILTIN_PERSONAS, _body(ws, "Fix bug in src/calc.py:2"), harness=True)
    await chat_turn.run_chat_turn(platform, BUILTIN_PERSONAS, _body(ws, "Check src/other.py:2"), harness=True)

    assert len(post_router.calls) == 2
    sys1, msgs1 = post_router.calls[0]["system"], post_router.calls[0]["messages"]
    sys2, msgs2 = post_router.calls[1]["system"], post_router.calls[1]["messages"]
    # Hydrated code sits ONLY in trailing user message TURN_CONTEXT_HEADER, NEVER in system!
    assert hydrate_mod.HYDRATE_HEADING not in sys1
    assert "compute_tax" not in sys1
    assert sys1 == sys2  # 100% byte-identical KV prefix across turns!
    user1 = next(m for m in reversed(msgs1) if m.role == "user")
    assert prefix_cache.TURN_CONTEXT_HEADER in user1.content
    assert hydrate_mod.HYDRATE_HEADING in user1.content
    assert "def compute_tax" in user1.content

    # Stream lane: exact lock-step parity
    stream_router = _RecordingRouter([LLMResponse(text="Done.", usage={"input_tokens": 20, "output_tokens": 8})])
    platform.router = stream_router
    await _collect_stream(platform, _body(ws, "Inspect src/calc.py:2"), harness=True)
    assert len(stream_router.calls) == 1
    s_sys, s_msgs = stream_router.calls[0]["system"], stream_router.calls[0]["messages"]
    assert hydrate_mod.HYDRATE_HEADING not in s_sys
    s_user = next(m for m in reversed(s_msgs) if m.role == "user")
    assert prefix_cache.TURN_CONTEXT_HEADER in s_user.content
    assert "def compute_tax" in s_user.content

    # Cloud provider and plain non-coding chat: strictly NO hydration!
    cloud_router = _RecordingRouter(
        [LLMResponse(text="Cloud ok.", usage={"input_tokens": 10, "output_tokens": 5})],
        provider="anthropic",
        model="claude-sonnet-4-5",
    )
    platform.router = cloud_router
    await chat_turn.run_chat_turn(
        platform, BUILTIN_PERSONAS,
        _body(ws, "Fix src/calc.py:2", provider="anthropic", model="claude-sonnet-4-5"),
        harness=True,
    )
    cloud_user = next(m for m in reversed(cloud_router.calls[0]["messages"]) if m.role == "user")
    assert hydrate_mod.HYDRATE_HEADING not in cloud_user.content

    plain_router = _RecordingRouter([LLMResponse(text="Plain ok.", usage={"input_tokens": 10, "output_tokens": 5})])
    platform.router = plain_router
    await chat_turn.run_chat_turn(platform, BUILTIN_PERSONAS, _body(ws, "Fix src/calc.py:2"), harness=None)
    plain_user = next(m for m in reversed(plain_router.calls[0]["messages"]) if m.role == "user")
    assert hydrate_mod.HYDRATE_HEADING not in plain_user.content


# ============================================================================
# 4. Family Coding Sampling + KV id_slot Pinning + own_work Interactive Priority
# ============================================================================


@pytest.mark.asyncio
async def test_4_sampling_slot_pinning_and_interactive_priority_and_background_yield(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    platform = _make_platform(tmp_path)
    platform.config.ollama_base_url = "http://127.0.0.1:11434"
    d = SimpleNamespace(platform=platform)

    # Local coding harness turn: POST + stream both pass sampling + slot_id=0 and hold interactive_local_turn
    for lane in ("post", "stream"):
        router = _RecordingRouter([LLMResponse(text="Ok.", usage={"input_tokens": 10, "output_tokens": 4})])
        platform.router = router
        assert own_work.interactive_local_busy() is False
        if lane == "post":
            await chat_turn.run_chat_turn(platform, BUILTIN_PERSONAS, _body(ws, "Say hi"), harness=True)
        else:
            await _collect_stream(platform, _body(ws, "Say hi"), harness=True)
        assert router.busy_at_call == [True]
        assert own_work.interactive_local_busy() is False  # cleanly released!
        call = router.calls[0]
        assert call["slot_id"] == 0
        assert call["sampling"] == coding_sampling_defaults("qwen3:32b", thinking=True)

    # Plain non-coding chat & cloud keep sampling=None, slot_id=None, interactive_local_busy=False
    for prov, mod, h in (("ollama", "qwen3:32b", None), ("anthropic", "claude-sonnet-4-5", True)):
        router = _RecordingRouter(
            [LLMResponse(text="Ok.", usage={"input_tokens": 10, "output_tokens": 4})],
            provider=prov,
            model=mod,
        )
        platform.router = router
        await chat_turn.run_chat_turn(
            platform, BUILTIN_PERSONAS, _body(ws, "Hello", provider=prov, model=mod), harness=h,
        )
        assert router.busy_at_call == [False]
        assert router.calls[0]["sampling"] is None
        assert router.calls[0]["slot_id"] is None

    # Background utility (ReplySummary) yields to active interactive local turn & pins slot_id=1
    bg_events: list[str] = []
    bg_calls: list[dict[str, Any]] = []

    class _BgRouter:
        async def complete(
            self,
            *,
            provider=None,
            model=None,
            system="",
            messages=None,
            tools=None,
            session_id=None,
            pin=False,
            think=None,
            slot_id=None,
        ):
            bg_events.append("bg_called")
            bg_calls.append({"provider": provider, "think": think, "slot_id": slot_id})
            return RouteResult(LLMResponse(text="Summary.", usage={}), "ollama", "qwen3:32b")

    bg_platform = SimpleNamespace(router=_BgRouter(), fleet=None, providers=None)
    rs = ReplySummary(bg_platform, "th-bg")
    call_fn = rs._complete("ollama", "qwen3:32b", [], None)

    with own_work.interactive_local_turn(""):
        bg_task = asyncio.create_task(call_fn("sys", "user"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert bg_events == []  # Still waiting while interactive turn holds GPU!
        bg_events.append("interactive_released")
    # Released interactive_local_turn -> wakes background waiter immediately!
    text, _, _ = await asyncio.wait_for(bg_task, timeout=1.0)
    assert text == "Summary."
    assert bg_events == ["interactive_released", "bg_called"]
    assert bg_calls[-1]["slot_id"] == 1
    assert bg_calls[-1]["think"] is False


# ============================================================================
# 5. Adaptive Per-Step Thinking Effort (pure + both chat lanes + AgentRuntime)
# ============================================================================


def test_5a_adaptive_thinking_pure_rules():
    # Cloud / mock / non-harness / Ollama :cloud -> strictly inactive
    for prov, mod, active in (
        ("anthropic", "claude-sonnet-4-5", True),
        ("openai", "gpt-5", True),
        ("mock", "mock-1", True),
        ("ollama", "deepseek-v3:cloud", True),
        ("ollama", "qwen3:32b", False),
    ):
        t = local_tuning.select_local_step_tuning(
            provider=prov, model=mod, round_index=0, harness_active=active,
        )
        assert t.active is False
        assert t.think is None and t.sampling is None and t.slot_id is None

    # Explicit think=False NEVER overridden (even on Step 1, Plan mode, or error)
    err_round = local_tuning.StepRoundSummary(tool_names=("shell",), had_error=True)
    for r_idx, pmode, prevs in ((0, False, ()), (1, True, ()), (2, False, (err_round,))):
        t = local_tuning.select_local_step_tuning(
            provider="ollama",
            model="qwen3:32b",
            round_index=r_idx,
            harness_active=True,
            plan_mode=pmode,
            explicit_think=False,
            prev_rounds=prevs,
        )
        assert t.thinking_enabled is False
        assert t.think is False
        assert t.sampling == coding_sampling_defaults("qwen3:32b", thinking=False)

    # Non-thinking local model keeps think=None + precision sampling
    t_nt = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen2.5-coder:14b", round_index=0, harness_active=True,
    )
    assert t_nt.active is True
    assert t_nt.think is None
    assert t_nt.sampling == coding_sampling_defaults("qwen2.5-coder:14b", thinking=False)

    # Thinking-capable local model lifecycle:
    # Step 1 -> full thinking
    t0 = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen3:32b", round_index=0, harness_active=True,
    )
    assert t0.thinking_enabled is True and t0.think is None
    assert t0.sampling["temperature"] == pytest.approx(0.60)

    # After read_file (inspect-to-edit) -> keeps full thinking
    read_r = local_tuning.summarize_tool_round([("read_file", True, "1: def f(): pass", {"path": "a.py"}, None)])
    t_read = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen3:32b", round_index=1, harness_active=True, prev_rounds=(read_r,),
    )
    assert t_read.thinking_enabled is True and t_read.reason == "inspect_to_edit"

    # Plan mode -> keeps full thinking even after clean steps
    clean_edit = local_tuning.summarize_tool_round([("edit_file", True, "edited a.py\nCheck: the file parses.", {"path": "a.py"}, None)])
    t_plan = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen3:32b", round_index=2, harness_active=True,
        plan_mode=True, prev_rounds=(read_r, clean_edit),
    )
    assert t_plan.thinking_enabled is True and t_plan.reason == "plan_mode"

    # Clean edit + 0 lint errors -> dials thinking DOWN
    t_clean = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen3:32b", round_index=2, harness_active=True,
        prev_rounds=(read_r, clean_edit),
    )
    assert t_clean.thinking_enabled is False and t_clean.think is False
    assert t_clean.sampling["temperature"] == pytest.approx(0.15)

    # gpt-oss dials down with "low" (its adapter's supported knob!)
    t_oss = local_tuning.select_local_step_tuning(
        provider="ollama", model="gpt-oss:20b", round_index=2, harness_active=True,
        prev_rounds=(read_r, clean_edit),
    )
    assert t_oss.thinking_enabled is False and t_oss.think == "low"
    assert t_oss.sampling["temperature"] == pytest.approx(0.15)

    # Clean verification pass wrap-up -> dials thinking DOWN
    clean_test = local_tuning.summarize_tool_round([
        ("shell", True, "3 passed in 0.2s", {"command": "pytest -q"}, SimpleNamespace(data={"returncode": 0}))
    ])
    t_verify = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen3:32b", round_index=3, harness_active=True,
        prev_rounds=(read_r, clean_edit, clean_test),
    )
    assert t_verify.thinking_enabled is False and t_verify.think is False

    # Post-error recovery (syntax/lint Check failure OR non-zero shell exit) -> FULL thinking restored!
    lint_err = local_tuning.summarize_tool_round([
        ("edit_file", True, "edited a.py\nCheck: SyntaxError at line 3", {"path": "a.py"}, None)
    ])
    t_err1 = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen3:32b", round_index=3, harness_active=True,
        prev_rounds=(read_r, lint_err),
    )
    assert t_err1.thinking_enabled is True and t_err1.reason == "error_recovery"
    assert t_err1.sampling["temperature"] == pytest.approx(0.60)

    shell_err = local_tuning.summarize_tool_round([
        ("shell", False, "FAILED tests/test_a.py", {"command": "pytest"}, SimpleNamespace(data={"returncode": 1}))
    ])
    t_err2 = local_tuning.select_local_step_tuning(
        provider="ollama", model="qwen3:32b", round_index=4, harness_active=True,
        prev_rounds=(read_r, clean_edit, shell_err),
    )
    assert t_err2.thinking_enabled is True and t_err2.reason == "error_recovery"


@pytest.mark.asyncio
async def test_5b_adaptive_thinking_live_multistep_chat_lanes_and_agent_runtime(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

    # 1) Live multi-step loop in BOTH chat lanes (POST + stream)
    for lane in ("post", "stream"):
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        platform = _make_platform(tmp_path / lane)
        # Round 0: read_file -> Round 1: edit_file (clean!) -> Round 2: final answer
        # (Use Qwen dialect names: read_file / edit)
        router = _RecordingRouter([
            LLMResponse(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "app.py"})],
                usage={"input_tokens": 20, "output_tokens": 10},
            ),
            LLMResponse(
                text="",
                tool_calls=[ToolCall(id="c2", name="edit", arguments={"path": "app.py", "old_string": "x = 1", "new_string": "x = 2"})],
                usage={"input_tokens": 25, "output_tokens": 12},
            ),
            LLMResponse(text="Updated app.py.", usage={"input_tokens": 25, "output_tokens": 8}),
        ])
        platform.router = router
        d = SimpleNamespace(platform=platform)
        body = _body(ws, "Change x to 2 in app.py")
        if lane == "post":
            await chat_turn.run_chat_turn(platform, BUILTIN_PERSONAS, body, harness=True)
        else:
            await _collect_stream(platform, body, harness=True)

        assert len(router.calls) == 3, f"expected 3 rounds in {lane}, got {len(router.calls)}"
        # Round 0 (Step 1): full thinking + warm sampling
        assert router.calls[0]["think"] is None
        assert router.calls[0]["sampling"]["temperature"] == pytest.approx(0.60)
        # Round 1 (after read_file): inspect_to_edit -> still full thinking!
        assert router.calls[1]["think"] is None
        assert router.calls[1]["sampling"]["temperature"] == pytest.approx(0.60)
        # Round 2 (after clean edit): dialed DOWN!
        assert router.calls[2]["think"] is False
        assert router.calls[2]["sampling"]["temperature"] == pytest.approx(0.15)
        assert all(c["slot_id"] == 0 for c in router.calls)

    # 2) Live multi-step loop in AgentRuntime (local builder vs cloud builder)
    from iron_jarvis.agents.runtime import AgentRuntime
    from iron_jarvis.agents.types import get_agent_definition

    rt_ws = tmp_path / "rt_ws"
    rt_ws.mkdir()
    (rt_ws / "mod.py").write_text("a = 10\n", encoding="utf-8")

    rt_platform = _make_platform(tmp_path / "rt_local")
    rt_router = _RecordingRouter([
        LLMResponse(
            text="",
            tool_calls=[ToolCall(id="r1", name="read_file", arguments={"path": "mod.py"})],
            usage={"input_tokens": 15, "output_tokens": 6},
        ),
        LLMResponse(
            text="",
            tool_calls=[ToolCall(id="r2", name="edit_file", arguments={"path": "mod.py", "old": "a = 10", "new": "a = 20"})],
            usage={"input_tokens": 15, "output_tokens": 6},
        ),
        LLMResponse(text="Done editing mod.py.", usage={"input_tokens": 15, "output_tokens": 6}),
    ])
    rt_platform.router = rt_router
    sess_local = Session(
        id="sess_lh_local",
        task="Update a to 20 in mod.py",
        agent_type=AgentType.BUILDER,
        workspace_path=str(rt_ws),
        provider="ollama",
        model="qwen3:32b",
    )
    agent_def = get_agent_definition(AgentType.BUILDER)
    await AgentRuntime(rt_platform).run(sess_local, agent_def)
    assert len(rt_router.calls) == 3
    assert rt_router.calls[0]["think"] is None
    assert rt_router.calls[0]["sampling"]["temperature"] == pytest.approx(0.60)
    assert rt_router.calls[1]["think"] is None
    assert rt_router.calls[2]["think"] is False
    assert rt_router.calls[2]["sampling"]["temperature"] == pytest.approx(0.15)

    # Cloud builder session: ZERO think / sampling / slot_id mutation
    cloud_platform = _make_platform(tmp_path / "rt_cloud", default_provider="anthropic", default_model="claude-sonnet-4-5")
    cloud_router = _RecordingRouter(
        [LLMResponse(text="Cloud done.", usage={"input_tokens": 10, "output_tokens": 5})],
        provider="anthropic",
        model="claude-sonnet-4-5",
    )
    cloud_platform.router = cloud_router
    sess_cloud = Session(
        id="sess_lh_cloud",
        task="Summarize mod.py",
        agent_type=AgentType.BUILDER,
        workspace_path=str(rt_ws),
        provider="anthropic",
        model="claude-sonnet-4-5",
    )
    await AgentRuntime(cloud_platform).run(sess_cloud, agent_def)
    assert len(cloud_router.calls) == 1
    assert cloud_router.calls[0]["think"] is None
    assert cloud_router.calls[0]["sampling"] is None
    assert cloud_router.calls[0]["slot_id"] is None


# ============================================================================
# 6. Window-Scaled CheckpointCompactor + soft_ceiling_tokens Wiring
# ============================================================================


@pytest.mark.asyncio
async def test_6_window_scaled_compactor_and_soft_ceiling_wiring(tmp_path: Path, monkeypatch):
    ws = tmp_path / "repo"
    ws.mkdir()
    platform = _make_platform(tmp_path)
    platform.config.ollama_base_url = "http://127.0.0.1:11434"
    d = SimpleNamespace(platform=platform)

    class _FakeStable:
        async def place(self, _d, _body, *, system, tail, plan, msgs, **_kw):
            return system, list(msgs), plan

    prompt = SimpleNamespace(system="SYS", tail="", outside=False)
    harness = SimpleNamespace(is_local=True, layer=SimpleNamespace(root=ws), today="", project_map=None)
    ctx = ToolContext(
        workspace=ws,
        session_id="build:s1",
        agent_run_id="build:s1",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    body = _body(ws, "Inspect code")
    msgs = [LLMMessage(role="user", content="Inspect code")]

    # >= 200K window -> window_tokens=262_144 AND soft_ceiling_tokens=160_000
    prep_large = await chat_prep.finalize_context_placement(
        d, body, prompt=prompt, stable=_FakeStable(), plan=None, msgs=msgs, images=[],
        tool_specs=[], provider_choice="ollama", model_choice="qwen3:32b",
        ctx_messages=[], harness=harness, tool_session="build:s1", ctx=ctx,
        loop_guard_cls=chat_turn.TurnLoopGuard, window_tokens=262_144,
    )
    assert isinstance(prep_large.compactor, compactor_mod.CheckpointCompactor)
    assert prep_large.compactor.window_tokens == 262_144
    assert prep_large.compactor.soft_ceiling_tokens == compactor_mod.SOFT_CEILING_DEFAULT_LARGE

    # <= 64K window -> window_tokens=65_536 AND soft_ceiling_tokens=None
    prep_small = await chat_prep.finalize_context_placement(
        d, body, prompt=prompt, stable=_FakeStable(), plan=None, msgs=msgs, images=[],
        tool_specs=[], provider_choice="ollama", model_choice="qwen3:32b",
        ctx_messages=[], harness=harness, tool_session="build:s1", ctx=ctx,
        loop_guard_cls=chat_turn.TurnLoopGuard, window_tokens=65_536,
    )
    assert prep_small.compactor.window_tokens == 65_536
    assert prep_small.compactor.soft_ceiling_tokens is None

    # _fit_turn_transcript passes resolved window_tokens & soft_ceiling_tokens into compactor.fit()
    seen_fit: list[dict[str, Any]] = []

    class _SpyCompactor(compactor_mod.CheckpointCompactor):
        def fit(self, msgs, system, *, head, budget_tokens, fixed_tokens=0, ratio=None, window_tokens=None, soft_ceiling_tokens=None):
            seen_fit.append({
                "window_tokens": window_tokens,
                "soft_ceiling_tokens": soft_ceiling_tokens,
                "budget_tokens": budget_tokens,
            })
            return super().fit(
                msgs, system, head=head, budget_tokens=budget_tokens,
                fixed_tokens=fixed_tokens, ratio=ratio,
                window_tokens=window_tokens, soft_ceiling_tokens=soft_ceiling_tokens,
            )

    monkeypatch.setattr(chat_turn, "_context_window", lambda _d, _p, _m: 262_144)
    spy = _SpyCompactor(window_tokens=262_144, soft_ceiling_tokens=compactor_mod.SOFT_CEILING_DEFAULT_LARGE)
    big_msgs = [
        LLMMessage(role="user", content="Do task"),
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="t1", name="read_file", arguments={"path": "src/a.py"})],
        ),
        LLMMessage(role="tool", tool_call_id="t1", name="read_file", content="1: def alpha():\n2:     pass\n" + ("x" * 200_000)),
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="t2", name="read_file", arguments={"path": "src/b.py"})],
        ),
        LLMMessage(role="tool", tool_call_id="t2", name="read_file", content="1: def beta():\n2:     pass\n" + ("y" * 220_000)),
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="t3", name="read_file", arguments={"path": "src/c.py"})],
        ),
        LLMMessage(role="tool", tool_call_id="t3", name="read_file", content="1: def gamma():\n2:     pass\n" + ("z" * 160_000)),
    ]
    out_msgs, out_sys = chat_ctx._fit_turn_transcript(
        d, big_msgs, "SYS", "ollama", "qwen3:32b", head=1, tools=[], compactor=spy,
    )
    assert seen_fit[-1]["window_tokens"] == 262_144
    assert seen_fit[-1]["soft_ceiling_tokens"] == compactor_mod.SOFT_CEILING_DEFAULT_LARGE
    assert spy.compactions == 1
    assert "### Read Symbols & Files" in spy.checkpoint_text
    assert "def alpha()" in spy.checkpoint_text
    assert out_sys == "SYS"  # system never mutated!
    assert len(out_msgs) < len(big_msgs)


# ============================================================================
# 7. Opt-In hashline, related_files_hint, and Structured shell Distillation
# ============================================================================


@pytest.mark.asyncio
async def test_7_hashline_related_files_hint_and_shell_distillation(tmp_path: Path, monkeypatch):
    ws = tmp_path / "repo"
    (ws / "src").mkdir(parents=True)
    (ws / "tests").mkdir(parents=True)
    (ws / "src" / "cart.py").write_text("def total(items):\n    return sum(items)\n", encoding="utf-8")
    (ws / "tests" / "test_cart.py").write_text("def test_total():\n    assert True\n", encoding="utf-8")

    platform = _make_platform(tmp_path)

    # 7a: HarnessTurn.specs enables include_hashline=True ONLY for local non-cloud coding turns
    local_turn = harness_mode.build(
        registry=platform.registry,
        permissions=platform.permissions,
        requested="auto",
        provider="ollama",
        model="qwen3:32b",
        stream=True,
    )
    local_specs = {s["name"]: s for s in local_turn.specs(platform.registry)}
    assert "hashed" in local_specs["read_file"]["input_schema"]["properties"]
    assert "start_ref" in local_specs["edit"]["input_schema"]["properties"]

    for prov, mod in (("anthropic", "claude-sonnet-4-5"), ("mock", "mock-1"), ("ollama", "deepseek-v3:cloud")):
        other_turn = harness_mode.build(
            registry=platform.registry,
            permissions=platform.permissions,
            requested="auto",
            provider=prov,
            model=mod,
            stream=True,
        )
        other_specs = other_turn.specs(platform.registry)
        for sp in other_specs:
            props = (sp.get("input_schema") or {}).get("properties") or {}
            assert "hashed" not in props, f"{prov}/{mod} unexpectedly exposed hashed on {sp['name']}"
            assert "start_ref" not in props, f"{prov}/{mod} unexpectedly exposed start_ref on {sp['name']}"

    # 7b: related_files_hint enabled via local coding ToolContext (HarnessTurn.ctx_for),
    # while plain ReadFileTool unit tests keep related=False by default!
    base_ctx = ToolContext(
        workspace=ws,
        session_id="build:s1",
        agent_run_id="build:s1",
        config=platform.config,
        event_bus=platform.event_bus,
        engine=platform.engine,
    )
    reader = ReadFileTool()
    plain_res = await reader.execute({"path": "src/cart.py"}, base_ctx)
    assert plain_res.ok
    assert "Related:" not in plain_res.output

    local_ctx = local_turn.ctx_for(base_ctx, ToolCall(id="rc1", name="read_file", arguments={"path": "src/cart.py"}))
    assert local_ctx.local_coding is True
    local_res = await reader.execute({"path": "src/cart.py"}, local_ctx)
    assert local_res.ok
    assert "Related:" in local_res.output
    assert "tests/test_cart.py" in local_res.output

    # Explicit related=False is always honored
    opt_out_res = await reader.execute({"path": "src/cart.py", "related": False}, local_ctx)
    assert opt_out_res.ok
    assert "Related:" not in opt_out_res.output

    # 7c: Verbose shell output during local coding turn persists raw log FIRST, then distills
    noisy_pytest = (
        "collected 120 items\n"
        + "\n".join(f"tests/test_ok_{i}.py::test_pass_{i} PASSED" for i in range(110))
        + "\n=================================== FAILURES ===================================\n"
        + "______________________________ test_cart_discount ______________________________\n"
        + "src/cart.py:12: in total\n"
        + "    assert apply_discount(100) == 90\n"
        + "E   AssertionError: assert 100 == 90\n"
        + "=========================== short test summary info ============================\n"
        + "FAILED tests/test_cart.py::test_cart_discount - AssertionError: assert 100 == 90\n"
        + "========================= 1 failed, 119 passed in 1.42s ========================\n"
    )
    assert len(noisy_pytest) > 4_000

    def _fake_native_run(self, command, *, cwd, timeout=None, **kw):
        return SandboxResult(stdout=noisy_pytest, stderr="", returncode=1, timed_out=False, duration_s=0.4)

    monkeypatch.setattr(NativeSandbox, "run", _fake_native_run)
    shell_tool = SandboxedShellTool()

    # Plain shell call (local_coding=False): untouched!
    plain_shell = await shell_tool.execute({"command": "pytest -v"}, base_ctx)
    assert plain_shell.ok is False
    assert "[distilled " not in plain_shell.output
    assert "raw_path" not in (plain_shell.data or {})

    # Local coding shell call (local_coding=True): raw file persisted + distilled output + honest raw_path!
    local_shell = await shell_tool.execute({"command": "pytest -v"}, local_ctx)
    assert local_shell.ok is False
    assert local_shell.error == "exit 1"
    assert local_shell.data["distilled"] is True
    raw_path = Path(local_shell.data["raw_path"])
    assert raw_path.is_file()
    assert raw_path.read_text(encoding="utf-8") == noisy_pytest
    assert "[distilled pytest output:" in local_shell.output
    assert str(raw_path) in local_shell.output
    assert "exit=1" in local_shell.output
    assert "test_cart_discount" in local_shell.output
    assert len(local_shell.output) < len(noisy_pytest)


# ============================================================================
# 8. Invisible VRAM + KV-Prefix Pre-Warm (`POST /build/sessions/{id}/prewarm`)
# ============================================================================


@pytest.mark.asyncio
async def test_8_build_session_prewarm_endpoint_gates_and_clean_shutdown(tmp_path: Path):
    ws = tmp_path / "repo"
    ws.mkdir()
    platform = _make_platform(tmp_path)
    platform.config.ollama_base_url = "http://127.0.0.1:11434"

    # Register a genuine local adapter with prewarm_prefix + _can_prewarm
    class _FakeLocalAdapter:
        provider = "ollama"
        _endpoint = "http://127.0.0.1:11434/v1/chat/completions"
        _native_endpoint = "http://127.0.0.1:11434/api/chat"

        def __init__(self, model: str | None = None) -> None:
            self.model = model or "qwen3:32b"

        def _can_prewarm(self, url: str) -> bool:
            return not own_work.interactive_local_busy(url)

        async def prewarm_prefix(self, **kw) -> bool:
            return True

    class _FakePublicAdapter:
        provider = "custom"
        model = "qwen3:32b"
        _endpoint = "https://api.example.com/v1/chat/completions"

        async def prewarm_prefix(self, **kw) -> bool:
            return True

    class _FakePeerAdapter:
        provider = "fleet-peer-box"
        model = "qwen3:32b"
        _endpoint = "http://192.168.1.44:11434/v1/chat/completions"
        node = SimpleNamespace(source="peer", peer_id="peer-1", kind="ollama")

        async def prewarm_prefix(self, **kw) -> bool:
            return True

    class _FakeLiteLLMAdapter:
        provider = "fleet-litellm"
        model = "qwen3:32b"
        _endpoint = "http://127.0.0.1:4000/v1/chat/completions"
        node = SimpleNamespace(source="user", peer_id="", kind="litellm")

        async def prewarm_prefix(self, **kw) -> bool:
            return True

    class _FakeNoUrlAdapter:
        provider = "fleet-nourl"
        model = "qwen3:32b"
        _endpoint = ""
        _native_endpoint = ""
        base_url = ""

        async def prewarm_prefix(self, **kw) -> bool:
            return True

    router = _RecordingRouter([LLMResponse(text="ok")])
    platform.router = router
    platform.providers._ollama_base_url = "http://127.0.0.1:11434"
    platform.providers._custom_base_url = "https://api.example.com/v1"
    platform.providers._dynamic_available = None
    platform.providers.register("ollama", lambda m=None: _FakeLocalAdapter(m))
    platform.providers.register("custom", lambda _m=None: _FakePublicAdapter())
    platform.providers.register("fleet-peer-box", lambda _m=None: _FakePeerAdapter())
    platform.providers.register("fleet-litellm", lambda _m=None: _FakeLiteLLMAdapter())
    platform.providers.register("fleet-nourl", lambda _m=None: _FakeNoUrlAdapter())
    assert platform.providers.available("ollama") is True
    assert platform.providers.available("custom") is True
    assert platform.providers.available("fleet-peer-box") is True
    assert platform.providers.available("fleet-litellm") is True
    assert platform.providers.available("fleet-nourl") is True

    app = FastAPI()
    d = SimpleNamespace(platform=platform, turn_logs=None, _PERSONAS=BUILTIN_PERSONAS)
    build_routes.register(app, d)

    # Create sessions for different providers & fail-closed cases
    s_local = harness_sessions.create(
        platform.engine, folder=str(ws), title="Local", setup={"provider": "ollama", "model": "qwen3:32b"},
    )
    s_cloud = harness_sessions.create(
        platform.engine, folder=str(ws), title="Cloud", setup={"provider": "anthropic", "model": "claude-sonnet-4-5"},
    )
    s_mock = harness_sessions.create(
        platform.engine, folder=str(ws), title="Mock", setup={"provider": "mock", "model": "mock-1"},
    )
    s_ollama_cloud = harness_sessions.create(
        platform.engine, folder=str(ws), title="OllamaCloud", setup={"provider": "ollama", "model": "deepseek-v3:cloud"},
    )
    s_public = harness_sessions.create(
        platform.engine, folder=str(ws), title="Public", setup={"provider": "custom", "model": "qwen3:32b"},
    )
    s_peer = harness_sessions.create(
        platform.engine, folder=str(ws), title="Peer", setup={"provider": "fleet-peer-box", "model": "qwen3:32b"},
    )
    s_litellm = harness_sessions.create(
        platform.engine, folder=str(ws), title="UnverifiedLiteLLM", setup={"provider": "fleet-litellm", "model": "qwen3:32b"},
    )
    s_nourl = harness_sessions.create(
        platform.engine, folder=str(ws), title="EmptyUrl", setup={"provider": "fleet-nourl", "model": "qwen3:32b"},
    )
    s_nofolder = harness_sessions.create(
        platform.engine,
        folder="",
        title="NoFolder",
        setup={harness_sessions.NO_FOLDER_KEY: True, "provider": "ollama", "model": "qwen3:32b"},
    )
    deleted_ws = tmp_path / "gone_repo"
    deleted_ws.mkdir()
    s_deleted_ws = harness_sessions.create(
        platform.engine, folder=str(deleted_ws), title="DeletedWorkspace", setup={"provider": "ollama", "model": "qwen3:32b"},
    )
    deleted_ws.rmdir()
    s_archived = harness_sessions.create(
        platform.engine, folder=str(ws), title="Archived", setup={"provider": "ollama", "model": "qwen3:32b"},
    )
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.core.models import ChatThreadRecord

    with session_scope(platform.engine) as db:
        arow = db.get(ChatThreadRecord, s_archived.id)
        assert arow is not None
        arow.archived_at = utcnow()
        db.add(arow)
        db.commit()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Unknown session -> 404
        assert (await client.post("/build/sessions/does-not-exist/prewarm")).status_code == 404

        # Strict 0-call no-op for cloud, mock, Ollama :cloud, public URL, peer,
        # unverified LiteLLM, empty URL, missing/deleted workspace, archived
        for sess in (
            s_cloud, s_mock, s_ollama_cloud, s_public, s_peer,
            s_litellm, s_nourl, s_nofolder, s_deleted_ws, s_archived,
        ):
            r = await client.post(f"/build/sessions/{sess.id}/prewarm")
            assert r.status_code == 200
            assert r.json() == {"ok": True, "warmed": False}, f"expected warmed=False for {sess.title}"
        assert router.prewarm_calls == []
        assert build_routes._PREWARM_TASKS == {}

        # _DELETING guard -> 0-call no-op
        build_routes._DELETING.add(s_local.id)
        try:
            r_del = await client.post(f"/build/sessions/{s_local.id}/prewarm")
            assert r_del.status_code == 200
            assert r_del.json() == {"ok": True, "warmed": False}
        finally:
            build_routes._DELETING.discard(s_local.id)
        assert router.prewarm_calls == []

        # Busy interactive local turn -> 0-call no-op
        with own_work.interactive_local_turn("http://127.0.0.1:11434/api/chat"):
            r_busy = await client.post(f"/build/sessions/{s_local.id}/prewarm")
            assert r_busy.status_code == 200
            assert r_busy.json() == {"ok": True, "warmed": False}
        assert router.prewarm_calls == []

        # Genuine idle local Build session -> warmed=True, schedules exact static prefix + hash + slot_id=0
        r_ok = await client.post(f"/build/sessions/{s_local.id}/prewarm")
        assert r_ok.status_code == 200
        assert r_ok.json() == {"ok": True, "warmed": True}

        # Wait cleanly for the scheduled task on the same event loop
        pending = list(build_routes._PREWARM_TASKS.values())
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), timeout=2.0)

    await build_routes.shutdown_prewarm_tasks(timeout_s=2.0)
    assert build_routes._PREWARM_TASKS == {}
    assert len(router.prewarm_calls) == 1
    pw = router.prewarm_calls[0]
    assert pw["provider"] == "ollama"
    assert pw["model"] == "qwen3:32b"
    assert pw["slot_id"] == 0
    assert pw["prefix_hash"] == prefix_cache.static_prefix_digest(pw["system"], pw["tools"])
    assert "Today is" not in pw["system"]
    # Local hashline specs are included in the prewarmed tools so hash matches Turn 1!
    tool_map = {t["name"]: t for t in pw["tools"]}
    assert "hashed" in tool_map["read_file"]["input_schema"]["properties"]


@pytest.mark.asyncio
async def test_8b_prewarm_exact_kv_prefix_parity_with_start_build_turn(tmp_path: Path):
    """Falsifiable KV-prefix parity proof: the (system, tools, prefix_hash)
    warmed by POST /build/sessions/{id}/prewarm MUST be 100% byte-for-byte
    identical to what start_build_turn -> stream_chat_turn sends on Turn 1."""
    from iron_jarvis.daemon.app import create_app

    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "AGENTS.md").write_text("# Project rules\nAlways use strict typing.\n", encoding="utf-8")
    (ws / "app.py").write_text("def greet(name: str) -> str:\n    return f'hello {name}'\n", encoding="utf-8")

    app = create_app(str(tmp_path))
    platform = app.state.platform
    platform.config.default_provider = "ollama"
    platform.config.default_model = "qwen3:32b"
    platform.config.capability_search = False
    platform.config.capability_route = False
    platform.config.capability_look_first = False
    platform.config.chat_folder_rules = True

    class _FakeLocalAdapter:
        provider = "ollama"
        _endpoint = "http://127.0.0.1:11434/v1/chat/completions"
        _native_endpoint = "http://127.0.0.1:11434/api/chat"

        def __init__(self, model: str | None = None) -> None:
            self.model = model or "qwen3:32b"

        def _can_prewarm(self, url: str) -> bool:
            return not own_work.interactive_local_busy(url)

        async def prewarm_prefix(self, **kw) -> bool:
            return True

    router = _RecordingRouter([LLMResponse(text="Looks good.", usage={"input_tokens": 20, "output_tokens": 6})])
    platform.router = router
    platform.providers._ollama_base_url = "http://127.0.0.1:11434"
    platform.providers._dynamic_available = None
    platform.providers.register("ollama", lambda m=None: _FakeLocalAdapter(m))

    sess = harness_sessions.create(
        platform.engine,
        folder=str(ws),
        title="Parity",
        setup={"provider": "ollama", "model": "qwen3:32b"},
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as client:
        r_ok = await client.post(f"/build/sessions/{sess.id}/prewarm")
        assert r_ok.status_code == 200
        assert r_ok.json() == {"ok": True, "warmed": True}
        pending = list(build_routes._PREWARM_TASKS.values())
        if pending:
            await asyncio.wait_for(asyncio.gather(*pending), timeout=5.0)

    assert len(router.prewarm_calls) == 1
    pw = router.prewarm_calls[0]

    # Now run actual Build Turn 1 via start_build_turn -> stream_chat_turn
    lg = await build_routes.start_build_turn(app.state.d, sess.id, "Review app.py", "bt_parity_1")
    async for _ in lg.follow():
        pass

    assert len(router.calls) >= 1
    t1 = router.calls[0]
    t1_hash = prefix_cache.static_prefix_digest(t1["system"], t1["tools"])
    assert "Always use strict typing." in pw["system"]
    assert "app.py" in pw["system"]
    assert pw["system"] == t1["system"], "prewarm system prompt diverged from Build Turn 1"
    assert pw["tools"] == t1["tools"], "prewarm tool specs diverged from Build Turn 1"
    assert pw["prefix_hash"] == t1_hash


@pytest.mark.asyncio
async def test_9_model_resolution_cloud_proxy_and_checker_error_recovery(tmp_path: Path, monkeypatch):
    """Covers review Finding 4:
    - explicit local provider with empty model resolves via config.<prov>_model /
      providers.default_model(prov), NEVER borrowing config.default_model;
    - Ollama :cloud and cloud-proxied endpoints NEVER get CheckpointCompactor,
      stabilize_local_coding_prompt, slot_id, sampling, or interactive priority;
    - background utilities resolve empty provider via config.default_provider
      and never leak slot_id=1 onto :cloud or cloud-proxied models;
    - failed post-edit project checkers (_harness.checkers) trigger
      error_recovery (full thinking) in BOTH chat lanes instead of dialing down.
    """
    ws = tmp_path / "repo"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")

    # 9a: config.default_provider='anthropic', default_model='claude-opus-4-8',
    # ollama_model='deepseek-v3:cloud' -> provider='ollama', model='' is NOT local coding!
    plat_cloud_alias = _make_platform(tmp_path / "oc", default_provider="anthropic", default_model="claude-opus-4-8")
    plat_cloud_alias.config.ollama_model = "deepseek-v3:cloud"
    ok_oc, prov_oc, mod_oc = local_tuning.is_verified_local_coding_target(plat_cloud_alias, "ollama", "")
    assert ok_oc is False
    assert (prov_oc, mod_oc) == ("ollama", "deepseek-v3:cloud")

    # Background slot_id=1 MUST NOT leak onto Ollama :cloud with model=""
    async def _stub_complete(*, slot_id=None):
        return slot_id

    assert local_tuning.background_slot_kw(_stub_complete, "ollama", "", platform=plat_cloud_alias) == {}

    # prep.finalize_context_placement leaves Ollama :cloud untouched (no compactor, no prefix stabilization)
    d_oc = SimpleNamespace(platform=plat_cloud_alias)

    class _FakeStable:
        async def place(self, _d, _body, *, system, tail, plan, msgs, **_kw):
            return system, list(msgs), plan

    ctx_oc = ToolContext(
        workspace=ws, session_id="build:oc", agent_run_id="build:oc",
        config=plat_cloud_alias.config, event_bus=plat_cloud_alias.event_bus, engine=plat_cloud_alias.engine,
    )
    prep_oc = await chat_prep.finalize_context_placement(
        d_oc, _body(ws, "Inspect app.py", provider="ollama", model=""),
        prompt=SimpleNamespace(system="SYS", tail="", outside=False),
        stable=_FakeStable(), plan=None, msgs=[LLMMessage(role="user", content="Inspect app.py")],
        images=[], tool_specs=[], provider_choice="ollama", model_choice="",
        ctx_messages=[], harness=SimpleNamespace(is_local=False, layer=SimpleNamespace(root=ws), today="", project_map=None),
        tool_session="build:oc", ctx=ctx_oc, loop_guard_cls=chat_turn.TurnLoopGuard,
    )
    assert prep_oc.compactor is None
    assert prep_oc.local_prefix_active is False

    # 9b: config.default_model='claude-opus-4-8', ollama_model='qwen3:32b' ->
    # provider='ollama', model='' resolves to ('ollama', 'qwen3:32b') so Qwen tuning activates!
    plat_qwen = _make_platform(tmp_path / "qw", default_provider="anthropic", default_model="claude-opus-4-8")
    plat_qwen.config.ollama_model = "qwen3:32b"
    ok_qw, prov_qw, mod_qw = local_tuning.is_verified_local_coding_target(plat_qwen, "ollama", "")
    assert ok_qw is True
    assert (prov_qw, mod_qw) == ("ollama", "qwen3:32b")
    assert local_tuning.is_thinking_capable_local_model(prov_qw, mod_qw) is True

    # Background utility with provider="" and local default_provider='ollama' DOES pin slot_id=1!
    plat_bg = _make_platform(tmp_path / "bg", default_provider="ollama", default_model="qwen3:32b")
    assert local_tuning.background_slot_kw(_stub_complete, "", "", platform=plat_bg) == {"slot_id": 1}

    # Cloud-proxied local provider (upstream_place == 'cloud') -> NOT local coding!
    plat_proxy = _make_platform(tmp_path / "px", default_provider="ollama", default_model="qwen3:32b")
    plat_proxy.providers._upstream_place = lambda _p, _m: "cloud"
    assert local_tuning.is_verified_local_coding_target(plat_proxy, "ollama", "qwen3:32b")[0] is False
    assert local_tuning.background_slot_kw(_stub_complete, "ollama", "qwen3:32b", platform=plat_proxy) == {}

    # 9c: Failed post-edit project checker (REAL ProjectCheckers in finish round)
    # triggers error_recovery (full thinking) in BOTH chat lanes!
    from iron_jarvis.harness import checkers as checkers_mod

    for lane in ("post", "stream"):
        (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
        plat_ck = _make_platform(tmp_path / f"ck_{lane}")
        plat_ck.permissions._base["shell"] = "allow"
        plat_ck.config.permissions["shell"] = "allow"
        router_ck = _RecordingRouter([
            LLMResponse(
                text="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "app.py"})],
                usage={"input_tokens": 15, "output_tokens": 6},
            ),
            LLMResponse(
                text="",
                tool_calls=[ToolCall(id="c2", name="edit", arguments={"path": "app.py", "old_string": "x = 1", "new_string": "x = 2"})],
                usage={"input_tokens": 15, "output_tokens": 6},
            ),
            LLMResponse(text="Updated app.py.", usage={"input_tokens": 15, "output_tokens": 6}),
            LLMResponse(text="Fixed lint error.", usage={"input_tokens": 15, "output_tokens": 6}),
        ])
        plat_ck.router = router_ck
        created_checkers: list[Any] = []

        async def _fake_for_turn(folder, *, harness_turn=None, **_kw: Any):
            ck = checkers_mod.ProjectCheckers(
                Path(folder),
                [checkers_mod.Checker(
                    name="ruff",
                    program="ruff",
                    where="path",
                    config="pyproject.toml",
                    suffixes=checkers_mod.PY_SUFFIXES,
                )],
                "shell",
                harness_turn=harness_turn,
            )
            created_checkers.append(ck)
            return ck

        monkeypatch.setattr(checkers_mod, "for_turn", _fake_for_turn)
        monkeypatch.setattr(
            NativeSandbox, "run",
            lambda self, cmd, *, cwd, timeout=None, **kw: SandboxResult(
                stdout="app.py:1:1: F821 Undefined name `bad`\n", stderr="", returncode=1, timed_out=False, duration_s=0.1,
            ),
        )
        body_ck = _body(ws, "Edit app.py", approval_mode="yolo", granted_tools=["shell"])
        if lane == "post":
            await chat_turn.run_chat_turn(plat_ck, BUILTIN_PERSONAS, body_ck, harness=True, session_id="build:ck1")
        else:
            await _collect_stream(plat_ck, body_ck, harness=True, session_id="build:ck1")

        # Confirm the finish-round ProjectCheckers ACTUALLY ran and returned problems!
        assert created_checkers and created_checkers[-1].runs
        assert created_checkers[-1].runs[-1]["verdict"] == "problems"
        # Round 0: read_file -> Round 1: clean edit (`x = 2`, 0 inline lint issues)
        # -> Round 2: "Updated app.py." (dialed down: think=False)
        # -> finish round runs ProjectCheckers -> FAILS (verdict="findings")
        # -> Round 3 MUST enter error_recovery with full thinking + warm sampling!
        assert len(router_ck.calls) == 4, f"expected 4 rounds in {lane}, got {len(router_ck.calls)}"
        assert router_ck.calls[2]["think"] is False
        assert router_ck.calls[3]["think"] is None, f"{lane} dialed thinking down despite failed project checker!"
        assert router_ck.calls[3]["sampling"]["temperature"] == pytest.approx(0.60)
