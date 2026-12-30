"""Falsifiable evals for 256k–1M context budgeting (H4), Local-Trio ``auto``
pre-flight resolution (H5), and compaction tool-call/image honesty (M1).

Offline, deterministic, zero network calls and zero live-service touches.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.context import compaction as C
from iron_jarvis.context.budget import (
    MAX_MESSAGE_CHARS,
    MAX_MESSAGES,
    MAX_MESSAGES_SMALL,
    effective_max_messages,
    message_tokens,
    plan_history,
)
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.chat_engine import prep as prep_engine
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.harness import compactor as HC
from iron_jarvis.harness import local_tuning as LT
from iron_jarvis.harness import prefix_cache
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import egress
from iron_jarvis.providers.adapters.base import LLMMessage, ToolCall


# =============================================================================
# H4: 256k–1M context budget scaling + honest clipping
# =============================================================================


def test_h4_large_window_preserves_28k_csv_without_silent_12k_truncation():
    csv_text = "client,ein,q1,q2\n" + "\n".join(
        f"Client{i},82-{1000000 + i},{i * 100}.00,{i * 110}.00" for i in range(900)
    )
    assert len(csv_text) > 25_000
    plan = plan_history(
        [{"role": "user", "content": csv_text}],
        window=262_144,
        system_text="You are a careful assistant.",
    )
    sent = plan.messages[-1]["content"]
    assert len(sent) == len(csv_text)
    assert sent == csv_text
    assert plan.clipped_last is False
    assert plan.suggest_larger is False
    assert plan.note() == ""


def test_h4_large_window_clips_oversized_paste_honestly_with_marker():
    giant = "row_data " * 40_000  # 360,000 chars > 240k cap on 262k window
    plan = plan_history(
        [{"role": "user", "content": giant}],
        window=262_144,
        system_text="sys",
    )
    sent = plan.messages[-1]["content"]
    assert len(sent) < len(giant)
    assert plan.clipped_last is True
    assert plan.suggest_larger is True
    assert "chars truncated]" in sent
    assert "clipped" in plan.note()


def test_h4_1m_window_keeps_75_short_messages_and_avoids_false_suggest_larger():
    msgs75 = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i}: brief note"}
        for i in range(75)
    ]
    plan75 = plan_history(msgs75, window=1_000_000, system_text="sys")
    assert len(plan75.messages) == 75
    assert plan75.dropped == 0
    assert plan75.suggest_larger is False
    assert plan75.note() == ""

    # Pathological 400-turn replay still respects MAX_MESSAGES (200) without
    # falsely claiming 1M is too small when raw demand is < 1% of the window.
    msgs400 = [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"m{i} ok"}
        for i in range(400)
    ]
    plan400 = plan_history(msgs400, window=1_000_000, system_text="sys")
    assert len(plan400.messages) == MAX_MESSAGES == 200
    assert plan400.dropped == 200
    assert plan400.suggest_larger is False


def test_h4_small_window_keeps_legacy_safety_caps():
    assert effective_max_messages(32_000) == MAX_MESSAGES_SMALL == 60
    assert effective_max_messages(131_072) == 120
    assert effective_max_messages(262_144) == MAX_MESSAGES == 200

    msgs = [{"role": "user", "content": "a" * 30_000}]
    plan = plan_history(msgs, window=16_000, system_text="sys")
    assert len(plan.messages[-1]["content"]) <= MAX_MESSAGE_CHARS


def test_h4_attachment_budgets_scale_cleanly_on_256k_and_1m(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    try:
        d = SimpleNamespace(platform=platform)
        # Unknown -> conservative defaults
        assert chat_turn._attachment_budgets(d, "custom", "unknown-m") == (6000, 2400, 6)
        # 128k stays backward-compatible (60k / 20k / 10)
        platform.config.model_context_windows = {"custom::m128": 131_072}
        assert chat_turn._attachment_budgets(d, "custom", "m128") == (60_000, 20_000, 10)
        # 256k scales >= 180k inline, 48k RAG, k=18
        platform.config.model_context_windows["custom::m256"] = 262_144
        inline256, rag256, k256 = chat_turn._attachment_budgets(d, "custom", "m256")
        assert inline256 >= 180_000 and rag256 == 48_000 and k256 == 18
        # 1M scales further without runaway memory use
        platform.config.model_context_windows["custom::m1m"] = 1_000_000
        inline1m, rag1m, k1m = chat_turn._attachment_budgets(d, "custom", "m1m")
        assert inline1m > inline256 and rag1m == 48_000 and k1m == 20
        # Lockstep: routes/chat imports the same helper
        assert chat_routes._attachment_budgets is chat_turn._attachment_budgets
    finally:
        platform.engine.dispose()


# =============================================================================
# H5: Local-Trio provider="auto" resolution across tuning, prep, and both lanes
# =============================================================================


def _trio_platform(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    platform.config.default_provider = "auto"
    platform.config.default_model = ""
    platform.config.local_primary_policy = "refuse"
    platform.config.model_roles = {
        "fast": "fleet-spark:qwen4-35b-a3b",
        "vision": "fleet-spark:glm-5.3-flash",
        "code": "fleet-spark:deepseek-v4.1-flash",
    }
    platform.config.model_context_windows = {
        "fleet-spark::qwen4-35b-a3b": 262_144,
        "fleet-spark::glm-5.3-flash": 200_000,
        "fleet-spark::deepseek-v4.1-flash": 262_144,
    }
    platform.providers.register(
        "fleet-spark",
        lambda model=None: SimpleNamespace(
            provider="fleet-spark",
            model=model or "deepseek-v4.1-flash",
            _endpoint="http://127.0.0.1:8000/v1/chat/completions",
            reply_budget=None,
        ),
    )
    platform.providers.available = lambda name: name == "fleet-spark"
    return platform


def test_h5_auto_resolves_local_trio_roles_window_budgets_and_tuning(tmp_path: Path):
    platform = _trio_platform(tmp_path)
    try:
        d = SimpleNamespace(platform=platform)

        # Role-specific pre-flight resolution
        assert LT.resolve_effective_provider_model(platform, "auto", "") == (
            "fleet-spark",
            "qwen4-35b-a3b",
        )
        assert LT.resolve_effective_provider_model(
            platform, "auto", "", has_images=True
        ) == ("fleet-spark", "glm-5.3-flash")
        assert LT.resolve_effective_provider_model(
            platform, "auto", "", coding=True
        ) == ("fleet-spark", "deepseek-v4.1-flash")

        # Empty provider (default_provider="auto") resolves identically
        assert LT.is_verified_local_coding_target(platform, "", "") == (
            True,
            "fleet-spark",
            "deepseek-v4.1-flash",
        )
        assert LT.is_verified_local_coding_target(platform, "auto", "") == (
            True,
            "fleet-spark",
            "deepseek-v4.1-flash",
        )

        # Context window + attachment budgets no longer fall back to None / (6000, 2400, 6)
        assert chat_turn._context_window(d, "auto", "") == 262_144
        assert chat_turn._context_window(d, "", "") == 262_144
        inline, rag, k = chat_turn._attachment_budgets(d, "auto", "")
        assert inline >= 180_000 and rag == 48_000 and k == 18

        # Harness model family resolves "auto" -> code role
        assert chat_turn._harness_model(platform, "auto", "") == (
            "fleet-spark",
            "deepseek-v4.1-flash",
        )

        # select_local_step_tuning activates when given provider="auto" + platform
        tuning = LT.select_local_step_tuning(
            provider="auto",
            model="",
            round_index=0,
            harness_active=True,
            plan_mode=True,
            platform=platform,
        )
        assert tuning.active is True
        assert tuning.thinking_enabled is True
        assert tuning.reasoning_effort == "high"

        # _resolve_auto_budget_pair respects coding vs image vs plain turns
        plain_body = SimpleNamespace(messages=[{"role": "user", "content": "hi"}], attachments=[])
        img_body = SimpleNamespace(
            messages=[{"role": "user", "content": "look"}],
            attachments=[{"name": "screen.png", "media_type": "image/png"}],
        )
        assert chat_turn._resolve_auto_budget_pair(
            platform, plain_body, "auto", "", coding=True
        ) == ("fleet-spark", "deepseek-v4.1-flash")
        assert chat_turn._resolve_auto_budget_pair(
            platform, img_body, "auto", "", coding=False
        ) == ("fleet-spark", "glm-5.3-flash")
        assert chat_turn._resolve_auto_budget_pair(
            platform, plain_body, "auto", "", coding=False
        ) == ("fleet-spark", "qwen4-35b-a3b")
    finally:
        platform.engine.dispose()


def test_h5_auto_cloud_role_never_falsely_marks_local_and_honors_local_only_scope(tmp_path: Path):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    try:
        platform.config.default_provider = "auto"
        platform.config.model_roles = {
            "fast": "anthropic:claude-haiku-4-5",
            "code": "anthropic:claude-sonnet-4-5",
        }
        platform.providers.available = lambda name: name == "anthropic"

        ok, prov, mod = LT.is_verified_local_coding_target(platform, "auto", "", coding=True)
        assert ok is False
        assert (prov, mod) == ("anthropic", "claude-sonnet-4-5")

        # Under Local-only scope, auto MUST NOT resolve to a cloud model role.
        with egress.local_only_scope(True):
            eff_p, eff_m = LT.resolve_effective_provider_model(platform, "auto", "", coding=True)
            assert eff_p == "auto" and eff_m == ""
    finally:
        platform.engine.dispose()


def test_h5_partial_model_roles_falls_back_to_fast_when_vision_or_code_unmapped(tmp_path: Path):
    platform = _trio_platform(tmp_path)
    try:
        # Remove "vision" key: has_images=True should fall back to "fast" cleanly
        platform.config.model_roles = {
            "fast": "fleet-spark:qwen4-35b-a3b",
            "code": "fleet-spark:deepseek-v4.1-flash",
        }
        assert LT.resolve_effective_provider_model(
            platform, "auto", "", has_images=True
        ) == ("fleet-spark", "qwen4-35b-a3b")

        # Remove "code" key too: coding=True falls back to "fast"
        platform.config.model_roles = {"fast": "fleet-spark:qwen4-35b-a3b"}
        assert LT.resolve_effective_provider_model(
            platform, "auto", "", coding=True
        ) == ("fleet-spark", "qwen4-35b-a3b")

        # Distinct from mapped-but-unavailable under refuse policy: MUST NOT silently
        # substitute cloud "fast" when local "vision" IS mapped and down!
        platform.config.local_primary_policy = "refuse"
        platform.config.model_roles = {
            "vision": "fleet-spark:glm-5.3-flash",
            "fast": "anthropic:claude-haiku-4-5",
        }
        platform.providers.available = lambda name: name == "anthropic"
        assert LT.resolve_effective_provider_model(
            platform, "auto", "", has_images=True
        ) == ("fleet-spark", "glm-5.3-flash")
    finally:
        platform.engine.dispose()


def test_h5_finalize_context_placement_enables_kv_prefix_and_256k_compactor_on_auto(tmp_path: Path):
    prefix_cache.clear_session_maps()
    platform = _trio_platform(tmp_path)
    try:
        ws = tmp_path / "repo"
        ws.mkdir()
        d = SimpleNamespace(platform=platform)
        captured_place: dict = {}

        class _FakeStable:
            async def place(self, d, body, **kw):
                captured_place["provider"] = kw["provider"]
                captured_place["model"] = kw["model"]
                return kw["system"], kw["msgs"], kw["plan"]

        harness = SimpleNamespace(
            is_local=True,
            layer=SimpleNamespace(root=ws),
            today="2026-12-30",
            team_section="",
            project_map=None,
            plan=SimpleNamespace(gate=frozenset()),
        )
        prompt = SimpleNamespace(
            system="You are Iron Jarvis.\n\nToday's date is 2026-12-30.\n\n# Tail\nquery",
            tail="# Tail\nquery",
            outside=False,
        )
        body = SimpleNamespace(
            thread_id="t_auto_kv",
            messages=[{"role": "user", "content": "check app.py"}],
        )
        state = asyncio.run(
            prep_engine.finalize_context_placement(
                d,
                body,
                prompt=prompt,
                stable=_FakeStable(),
                plan=SimpleNamespace(),
                msgs=[LLMMessage(role="user", content="check app.py")],
                images=[],
                tool_specs=[],
                provider_choice="auto",
                model_choice="",
                ctx_messages=[],
                harness=harness,
                tool_session="build:auto1",
                ctx=SimpleNamespace(workspace=ws),
                loop_guard_cls=lambda **kw: SimpleNamespace(**kw),
            )
        )
        assert captured_place == {"provider": "fleet-spark", "model": "deepseek-v4.1-flash"}
        assert state.active_provider == "fleet-spark"
        assert state.window_tokens == 262_144
        assert state.local_prefix_active is True
        assert isinstance(state.compactor, HC.CheckpointCompactor)
        assert state.compactor.window_tokens == 262_144
        assert state.compactor.soft_ceiling_tokens == HC.SOFT_CEILING_DEFAULT_LARGE
    finally:
        platform.engine.dispose()


# =============================================================================
# M1: agent_coverage tool_calls visibility + CheckpointCompactor image pricing
# =============================================================================


def test_m1_agent_coverage_includes_tool_calls_and_verify_preserves_paths():
    msgs = [LLMMessage(role="user", content="Audit and fix tax_calc")]
    for i in range(6):
        tool_name = "read_file" if i % 2 == 0 else "edit_file"
        msgs.append(
            LLMMessage(
                role="assistant",
                content="",  # typical silent tool-call assistant turn
                tool_calls=[
                    ToolCall(
                        id=f"c{i}",
                        name=tool_name,
                        arguments={"path": "src/tax_calc.py"},
                    )
                ],
            )
        )
        msgs.append(
            LLMMessage(
                role="tool",
                tool_call_id=f"c{i}",
                name=tool_name,
                content="CAP = 10000" if tool_name == "read_file" else "edited ok",
            )
        )

    pairs, covered = C.agent_coverage(msgs, covered=0)
    assert covered > 0
    _sys, user_prompt = C.build_prompt(pairs)
    assert "src/tax_calc.py" in user_prompt
    assert "read_file" in user_prompt
    assert "edit_file" in user_prompt

    transcript_text = "\n".join(text for _, text in pairs)
    draft = "DONE:\n- Read and edited src/tax_calc.py using edit_file"
    clean, stripped = C.verify(draft, transcript_text=transcript_text)
    assert "src/tax_calc.py" in clean
    assert stripped == []


def test_m1_checkpoint_compactor_accounts_for_images_in_msg_tokens():
    four_imgs = [{"media_type": "image/png", "data_b64": "AAAA"} for _ in range(4)]
    img_msg = LLMMessage(
        role="tool",
        tool_call_id="c1",
        name="screenshot",
        content="captured",
        images=four_imgs,
    )
    comp_toks = HC._msg_tokens(img_msg)
    budget_toks = message_tokens(img_msg)
    assert comp_toks >= 8_192
    assert abs(comp_toks - budget_toks) <= 8

    # Falsifiable compaction trigger: 4 screenshots + tool rounds MUST cross the
    # high-water mark of a 12,000-token budget instead of being mispriced at ~11 tokens.
    compactor = HC.CheckpointCompactor(window_tokens=16_000)
    msgs = [
        LLMMessage(role="user", content="inspect page"),
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c1", name="screenshot", arguments={})],
        ),
        img_msg,
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c2", name="read_file", arguments={"path": "app.py"})],
        ),
        LLMMessage(role="tool", tool_call_id="c2", name="read_file", content="x = 1"),
    ]
    out, did_compact = compactor.fit(msgs, "sys", head=1, budget_tokens=10_000)
    assert did_compact is True
    assert compactor.compactions == 1
    assert not any(getattr(m, "images", None) for m in out)
    assert sum(HC._msg_tokens(m) for m in out) < 500
