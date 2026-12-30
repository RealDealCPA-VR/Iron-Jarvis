"""Offline tests for byte-stable prompt prefixes, frontier local window floors,
strict opt-in role routing (zero silent cloud failover under local_primary_policy
= 'refuse'), and Auto local-first ranking for DeepSeek-V4.1-Flash, GLM-5.3-Flash,
and Qwen4-35B-A3B.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core.config import Config
from iron_jarvis.daemon import chat_turn
from iron_jarvis.harness import prefix_cache
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import roles as roles_mod
from iron_jarvis.providers import routing as routing_mod
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse
from iron_jarvis.tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from iron_jarvis.tools.builtins import default_registry


class _DynamicTool(Tool):
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ

    def __init__(self, name: str, props: dict[str, Any]):
        self.name = name
        self.description = f"dynamic {name}"
        self.input_schema = {"type": "object", "properties": props, "required": list(props)}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=True, output="ok")


def test_tool_registry_specs_are_byte_stable_across_dynamic_registration_orders():
    reg_a = default_registry()
    reg_b = default_registry()

    # Register identical custom & MCP tools in opposite orders with shuffled schema keys.
    reg_a.register(_DynamicTool("mcp__alpha__search", {"z_query": {"type": "string"}, "a_limit": {"type": "integer"}}), mcp=True)
    reg_a.register(_DynamicTool("mcp__beta__fetch", {"url": {"type": "string"}, "headers": {"type": "object"}}), mcp=True)
    reg_a.register(_DynamicTool("custom_zeta", {"b": {"type": "string"}, "a": {"type": "string"}}), custom=True)

    reg_b.register(_DynamicTool("mcp__beta__fetch", {"headers": {"type": "object"}, "url": {"type": "string"}}), mcp=True)
    reg_b.register(_DynamicTool("custom_zeta", {"a": {"type": "string"}, "b": {"type": "string"}}), custom=True)
    reg_b.register(_DynamicTool("mcp__alpha__search", {"a_limit": {"type": "integer"}, "z_query": {"type": "string"}}), mcp=True)

    allowed = ["read_file", "write_file", "custom:*", "mcp:*"]
    specs_a = reg_a.specs(allowed)
    specs_b = reg_b.specs(allowed)

    bytes_a = json.dumps(specs_a, separators=(",", ":"))
    bytes_b = json.dumps(specs_b, separators=(",", ":"))
    assert bytes_a == bytes_b
    # Built-ins stay first, then sorted custom, then sorted MCP.
    names = [s["name"] for s in specs_a]
    assert names == ["read_file", "write_file", "custom_zeta", "mcp__alpha__search", "mcp__beta__fetch"]


def test_prefix_cache_keeps_system_byte_identical_when_team_usage_and_map_tick(tmp_path: Path):
    prefix_cache.clear_session_maps()
    ws = tmp_path / "repo"
    ws.mkdir()

    team_t1 = "# Model team\n- reviewer (glm-5.3-flash, free): 12% of 5-hour window"
    team_t2 = "# Model team\n- reviewer (glm-5.3-flash, free): 48% of 5-hour window"
    map_t1 = "## Project map\n- app.py — main()"
    map_t2 = "## Project map\n- app.py — main()\n- util.py — helper()"

    base_static = "You are Iron Jarvis.\n\n# Rules\nStay safe."
    h1 = SimpleNamespace(
        layer=SimpleNamespace(root=ws),
        today="2026-12-29",
        team_section=team_t1,
        project_map=SimpleNamespace(text=map_t1),
        plan=SimpleNamespace(gate=frozenset()),
    )
    sys_t1_raw = f"{base_static}\n\nToday's date is 2026-12-29.\n\n{team_t1}\n\n{map_t1}\n\n# Query tail\nrecall 1"
    sys_1, msgs_1, active_1 = prefix_cache.stabilize_local_coding_prompt(
        system=sys_t1_raw,
        messages=[LLMMessage(role="user", content="Edit app.py")],
        harness=h1,
        provider="custom",
        session_key="build:kv1",
        query_tail="# Query tail\nrecall 1",
    )
    assert active_1 is True

    # Turn 2: date ticked past midnight, team usage % ticked up, project_map grew, query_tail changed.
    h2 = SimpleNamespace(
        layer=SimpleNamespace(root=ws),
        today="2026-12-30",
        team_section=team_t2,
        project_map=SimpleNamespace(text=map_t2),
        plan=SimpleNamespace(gate=frozenset()),
    )
    sys_t2_raw = f"{base_static}\n\nToday's date is 2026-12-30.\n\n{team_t2}\n\n{map_t2}\n\n# Query tail\nrecall 2"
    sys_2, msgs_2, active_2 = prefix_cache.stabilize_local_coding_prompt(
        system=sys_t2_raw,
        messages=[
            LLMMessage(role="user", content="Edit app.py"),
            LLMMessage(role="assistant", content="Done."),
            LLMMessage(role="user", content="Now add tests"),
        ],
        harness=h2,
        provider="custom",
        session_key="build:kv1",
        query_tail="# Query tail\nrecall 2",
    )
    assert active_2 is True
    tools = [{"name": "read_file", "input_schema": {"type": "object"}}]
    # Static prefix (system + tools) is 100% byte-identical across turns!
    assert sys_1 == sys_2
    assert prefix_cache.static_prefix_digest(sys_1, tools) == prefix_cache.static_prefix_digest(sys_2, tools)
    # Volatile updates landed at the tail of the newest user message.
    tail_msg = msgs_2[-1].content
    assert prefix_cache.TURN_CONTEXT_HEADER in tail_msg
    assert "48% of 5-hour window" in tail_msg
    assert "+ - util.py — helper()" in tail_msg
    assert "recall 2" in tail_msg


def test_server_reported_local_windows_unlock_large_context_without_guessing_unprobed_nodes(
    tmp_path: Path,
):
    from iron_jarvis.providers import discovery

    discovery.clear()
    try:
        platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
        platform.providers.register(
            "custom",
            lambda model=None: SimpleNamespace(
                _endpoint="http://127.0.0.1:8000/v1/chat/completions",
                reply_budget=None,
            ),
        )
        d = SimpleNamespace(platform=platform)

        # Unprobed local node stays honestly unknown ((None, "default")) — never guessed.
        assert chat_turn._ladder_window_source(d, "custom", "deepseek-v4.1-flash") == (None, "default")
        assert chat_turn._ladder_window_source(d, "custom", "glm-5.3-flash") == (None, "default")

        # Server-reported vLLM/SGLang/llama.cpp `/v1/models` metadata unlocks full 200K/262K windows.
        discovery._record_window_hints(
            "http://127.0.0.1:8000/v1",
            [
                {"id": "deepseek-v4.1-flash", "max_model_len": 262_144},
                {"id": "glm-5.3-flash", "context_window": 200_000},
                {"id": "qwen4-35b-a3b", "meta": {"n_ctx_train": 262_144}},
            ],
            provider="custom",
        )
        assert chat_turn._ladder_window_source(d, "custom", "deepseek-v4.1-flash") == (
            262_144,
            "endpoint",
        )
        assert chat_turn._ladder_window_source(d, "custom", "glm-5.3-flash") == (
            200_000,
            "endpoint",
        )
        assert chat_turn._ladder_window_source(d, "custom", "qwen4-35b-a3b") == (
            262_144,
            "endpoint",
        )

        # Explicit user pin always overrides the server hint.
        platform.config.model_context_windows = {"custom::deepseek-v4.1-flash": 131_072}
        assert chat_turn._ladder_window_source(d, "custom", "deepseek-v4.1-flash") == (131_072, "pin")
    finally:
        discovery.clear()


def test_local_first_tier_ranking_orders_qwen4_glm53_deepseek_v41():
    connected = [
        {"provider": "custom", "model": "glm-5.3-flash", "local": True},
        {"provider": "custom", "model": "deepseek-v4.1-flash", "local": True},
        {"provider": "custom", "model": "qwen4-35b-a3b", "local": True},
    ]
    assert routing_mod.model_rank("custom", "deepseek-v4.1-flash") == 3
    assert routing_mod.model_rank("custom", "glm-5.3-flash") == 2
    assert routing_mod.model_rank("custom", "qwen4-35b-a3b") == 2

    tiers = routing_mod.derive_tiers(connected, local_first=True)
    assert tiers["light"] == ("custom", "qwen4-35b-a3b")
    assert tiers["standard"] == ("custom", "glm-5.3-flash")
    assert tiers["heavy"] == ("custom", "deepseek-v4.1-flash")


class _CloudTrapAdapter(LLMAdapter):
    provider = "anthropic"
    model = "claude-opus-4-8"

    def __init__(self):
        self.called = 0

    def capabilities(self):
        return {"tool_use": True, "vision": True}

    async def complete(self, *, system, messages, tools, **kw):
        self.called += 1
        return LLMResponse(text="CLOUD LEAK", usage={"input_tokens": 1, "output_tokens": 1})


class _LocalRoleAdapter(LLMAdapter):
    def __init__(self, provider: str, model: str):
        self.provider = provider
        self.model = model

    def capabilities(self):
        return {"tool_use": True, "vision": True}

    async def complete(self, *, system, messages, tools, **kw):
        return LLMResponse(text=f"served by {self.provider}:{self.model}", usage={"input_tokens": 3, "output_tokens": 2})


@pytest.mark.asyncio
async def test_explicit_role_routing_maps_trio_and_refuses_dead_local_without_cloud_failover(
    tmp_path: Path, monkeypatch
):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    cloud_trap = _CloudTrapAdapter()
    platform.providers.register("anthropic", lambda model=None: cloud_trap)
    platform.providers.register("fleet-spark", lambda model=None: _LocalRoleAdapter("fleet-spark", model or "default"))

    avail = {"anthropic": True, "fleet-spark": True}
    monkeypatch.setattr(platform.providers, "available", lambda name: avail.get(name, False))

    platform.config.local_primary_policy = "refuse"
    platform.config.model_roles = {
        "fast": "fleet-spark:qwen4-35b-a3b",
        "vision": "fleet-spark:glm-5.3-flash",
        "code": "fleet-spark:deepseek-v4.1-flash",
    }

    # 1. Fast/triage turn -> qwen4-35b-a3b
    r_fast = await platform.router.complete(
        provider="auto",
        system="s",
        messages=[LLMMessage(role="user", content="hi")],
        tools=[],
    )
    assert (r_fast.provider, r_fast.model) == ("fleet-spark", "qwen4-35b-a3b")

    # 2. Multimodal/screenshot turn -> glm-5.3-flash
    r_vis = await platform.router.complete(
        provider="auto",
        system="s",
        messages=[
            LLMMessage(
                role="user",
                content="verify this UI screenshot",
                images=[{"media_type": "image/png", "data_b64": "AAAA"}],
            )
        ],
        tools=[],
    )
    assert (r_vis.provider, r_vis.model) == ("fleet-spark", "glm-5.3-flash")

    # 3. Complex coding / tool turn -> deepseek-v4.1-flash
    r_code = await platform.router.complete(
        provider="auto",
        system="s",
        messages=[LLMMessage(role="user", content="refactor router and run tests")],
        tools=[{"name": "edit_file", "input_schema": {"type": "object"}}],
        task_class="builder",
    )
    assert (r_code.provider, r_code.model) == ("fleet-spark", "deepseek-v4.1-flash")
    assert cloud_trap.called == 0

    # 4. Local server goes DOWN while cloud (anthropic) is UP under local_primary_policy="refuse":
    #    MUST refuse fleet-spark by name and NEVER silently fail over to cloud_trap!
    avail["fleet-spark"] = False
    res_down = roles_mod.resolve_role(
        platform.config,
        platform.providers,
        "vision",
        fallback_provider="anthropic",
        fallback_model="claude-opus-4-8",
    )
    assert (res_down.provider, res_down.model) == ("fleet-spark", "glm-5.3-flash")
    assert res_down.applied is True and "role_refused" in res_down.note

    with pytest.raises(RuntimeError, match="fleet-spark"):
        await platform.router.complete(
            provider=res_down.provider,
            model=res_down.model,
            system="s",
            messages=[LLMMessage(role="user", content="check screenshot")],
            tools=[],
        )
    assert cloud_trap.called == 0, "silent cloud failover occurred when local role provider was down!"
