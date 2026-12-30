"""Offline tests for the 2026 local trio reasoning & thinking-replay upgrades:
  - DeepSeek-V4.1-Flash (1214), GLM-5.3-Flash, Qwen4-35B-A3B recognition in
    ``providers/reasoning.py``, ``providers/adapters/ollama.py``, and
    ``providers/local.py``;
  - Intra-turn ``reasoning_content`` preservation across multi-step tool calls
    in ``OpenAIAdapter`` (complete + stream), 400 fallback stripping, and
    cross-turn thinking stripping;
  - Dynamic per-phase ``reasoning_effort`` scaling in ``harness/local_tuning.py``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from iron_jarvis.harness import local_tuning
from iron_jarvis.providers import reasoning as R
from iron_jarvis.providers.adapters.base import LLMMessage, ToolCall
from iron_jarvis.providers.adapters.ollama import _map_think_value
from iron_jarvis.providers.adapters.openai import (
    _NO_REPLAY_REASONING_MODELS,
    OpenAIAdapter,
)
from iron_jarvis.providers.local import coding_sampling_defaults


class _FakeResp:
    def __init__(self, status: int, payload: Any, lines: list[str] | None = None):
        self.status_code = status
        self._payload = payload
        self.text = json.dumps(payload) if payload is not None else ""
        self.headers: dict[str, str] = {}
        self._lines = lines or []

    def json(self):
        return self._payload

    async def aiter_lines(self):
        for ln in self._lines:
            yield ln


class _StreamCtx:
    def __init__(self, resp: _FakeResp):
        self._resp = resp

    async def __aenter__(self):
        return self._resp

    async def __aexit__(self, exc_type, exc, tb):
        return False


class _ScriptedHttp:
    def __init__(self, responses: list[_FakeResp]):
        self.responses = list(responses)
        self.bodies: list[dict[str, Any]] = []

    async def post(self, url, headers=None, json=None, **kw):
        self.bodies.append(dict(json or {}))
        return self.responses.pop(0)

    def stream(self, method, url, headers=None, json=None, **kw):
        self.bodies.append(dict(json or {}))
        return _StreamCtx(self.responses.pop(0))


@pytest.mark.parametrize(
    "provider,model",
    [
        ("custom", "deepseek-v4.1-flash"),
        ("custom", "deepseek-v4.1-flash-1214"),
        ("ollama", "qwen4-35b-a3b"),
        ("openrouter", "deepseek/deepseek-v4.1-flash"),
        ("openrouter", "qwen/qwen4-35b-a3b"),
    ],
)
def test_local_trio_models_offer_canonical_reasoning_levels(provider: str, model: str):
    assert R.reasoning_levels(provider, model) == R.LEVELS
    for lvl in ("low", "medium", "high"):
        assert R.supports(provider, model, lvl)
    # GLM-5.3-Flash toggles thinking via boolean enable_thinking rather than discrete reasoning_effort.
    assert R.reasoning_levels("custom", "glm-5.3-flash") == ()
    # Vocabulary invariant: non-canonical "max" never leaks onto the wire raw.
    assert R.normalize_level("max") == ""


@pytest.mark.parametrize(
    "model,expected_temp",
    [
        ("deepseek-v4.1-flash-1214", 0.60),
        ("qwen4-35b-a3b", 0.60),
        ("glm-5.3-flash", 0.30),
    ],
)
def test_local_trio_thinking_sampling_and_ollama_think_mapping(model: str, expected_temp: float):
    warm = coding_sampling_defaults(model, thinking=True)
    cold = coding_sampling_defaults(model, thinking=False)
    assert warm["temperature"] == pytest.approx(expected_temp)
    assert cold["temperature"] == pytest.approx(0.15)
    assert _map_think_value(model, reasoning="high") is True
    assert _map_think_value(model, think=False, reasoning="high") is False


@pytest.mark.parametrize(
    "model",
    ["deepseek-v4.1-flash", "glm-5.3-flash", "qwen4-35b-a3b"],
)
def test_openai_adapter_preserves_reasoning_content_intra_turn_and_strips_cross_turn(model: str):
    _NO_REPLAY_REASONING_MODELS.clear()
    step1_payload = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "",
                    "reasoning_content": f"plan step 1 for {model}",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "read_file", "arguments": '{"path":"a.py"}'},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 8},
    }
    step2_payload = {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "Fixed it.",
                    "reasoning_content": "final verification thought",
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 20, "completion_tokens": 6},
    }
    step3_payload = {
        "choices": [
            {
                "message": {"role": "assistant", "content": "Follow-up answer."},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 15, "completion_tokens": 4},
    }

    http = _ScriptedHttp([
        _FakeResp(200, step1_payload),
        _FakeResp(200, step2_payload),
        _FakeResp(200, step3_payload),
    ])
    adapter = OpenAIAdapter(
        model=model,
        api_key="",
        base_url="http://127.0.0.1:8000/v1/chat/completions",
        provider_name="custom",
        http=http,
    )

    # Round 1: model emits thinking + tool_call.
    r1 = asyncio.run(
        adapter.complete(
            system="sys",
            messages=[LLMMessage(role="user", content="check a.py")],
            tools=[{"name": "read_file", "description": "read", "input_schema": {"type": "object"}}],
        )
    )
    assert r1.thinking == f"plan step 1 for {model}"
    assert r1.raw_blocks and r1.raw_blocks[0]["reasoning_content"] == f"plan step 1 for {model}"

    # Round 2 (same turn, feeding tool result back): reasoning_content MUST be replayed verbatim.
    in_turn_msgs = [
        LLMMessage(role="user", content="check a.py"),
        LLMMessage(
            role="assistant",
            content=r1.text,
            tool_calls=r1.tool_calls,
            raw_blocks=list(r1.raw_blocks),
        ),
        LLMMessage(role="tool", tool_call_id="call_1", name="read_file", content="x = 1"),
    ]
    r2 = asyncio.run(adapter.complete(system="sys", messages=in_turn_msgs, tools=[]))
    sent_assistant = next(m for m in http.bodies[1]["messages"] if m["role"] == "assistant")
    assert sent_assistant["reasoning_content"] == f"plan step 1 for {model}"
    assert r2.text == "Fixed it."
    assert r2.raw_blocks == []  # terminal non-tool reply carries no raw_blocks

    # Next user turn (chat history persists text only, never raw_blocks/thinking):
    # stale intermediate thinking from turn 1 is completely absent from turn 2's prompt.
    next_turn_history = [
        LLMMessage(role="user", content="check a.py"),
        LLMMessage(role="assistant", content=r2.text),
        LLMMessage(role="user", content="thanks, what next?"),
    ]
    asyncio.run(adapter.complete(system="sys", messages=next_turn_history, tools=[]))
    for msg in http.bodies[2]["messages"]:
        assert "reasoning_content" not in msg
        assert "plan step 1" not in str(msg.get("content") or "")


def test_openai_adapter_strips_reasoning_content_on_strict_400_gateway():
    _NO_REPLAY_REASONING_MODELS.clear()
    reject = _FakeResp(
        400,
        {"error": {"message": "Extra inputs are not permitted: reasoning_content is unsupported"}},
    )
    ok = _FakeResp(
        200,
        {
            "choices": [{"message": {"role": "assistant", "content": "Done."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 2},
        },
    )
    http = _ScriptedHttp([reject, ok])
    adapter = OpenAIAdapter(
        model="glm-5.3-flash",
        api_key="",
        base_url="http://127.0.0.1:8001/v1/chat/completions",
        provider_name="custom",
        http=http,
    )
    msgs = [
        LLMMessage(role="user", content="go"),
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})],
            raw_blocks=[{"type": "openai_reasoning_content", "reasoning_content": "thought"}],
        ),
        LLMMessage(role="tool", tool_call_id="c1", name="read_file", content="ok"),
    ]
    res = asyncio.run(adapter.complete(system="s", messages=msgs, tools=[]))
    assert res.text == "Done."
    assert len(http.bodies) == 2
    assert "reasoning_content" in http.bodies[0]["messages"][2]
    assert "reasoning_content" not in http.bodies[1]["messages"][2]


def test_dynamic_reasoning_effort_per_turn_phase_and_explicit_override():
    clean_edit = local_tuning.summarize_tool_round([
        ("edit_file", True, "edited a.py\nCheck: the file parses.", {"path": "a.py"}, None)
    ])
    failed_test = local_tuning.summarize_tool_round([
        ("shell", False, "FAILED test_a.py", {"command": "pytest -q"}, None)
    ])

    # 1. Plan mode -> high reasoning_effort on OpenAI-compatible local server
    t_plan = local_tuning.select_local_step_tuning(
        provider="custom",
        model="deepseek-v4.1-flash",
        round_index=0,
        harness_active=True,
        plan_mode=True,
    )
    assert t_plan.thinking_enabled is True
    assert local_tuning.effective_reasoning_kw({}, t_plan) == {"reasoning": "high"}

    # 2. Routine mechanical follow-up after clean edit -> low reasoning_effort
    t_routine = local_tuning.select_local_step_tuning(
        provider="custom",
        model="deepseek-v4.1-flash",
        round_index=1,
        harness_active=True,
        prev_rounds=(clean_edit,),
    )
    assert t_routine.thinking_enabled is False
    assert local_tuning.effective_reasoning_kw({}, t_routine) == {"reasoning": "low"}

    # 3. Failure recovery -> escalates back to high reasoning_effort
    t_rec = local_tuning.select_local_step_tuning(
        provider="custom",
        model="deepseek-v4.1-flash",
        round_index=2,
        harness_active=True,
        prev_rounds=(clean_edit, failed_test),
    )
    assert t_rec.thinking_enabled is True and t_rec.reason == "error_recovery"
    assert local_tuning.effective_reasoning_kw({}, t_rec) == {"reasoning": "high"}

    # 4. Configurable effort_config ("max" normalized cleanly to canonical "high" on Qwen4/DeepSeek;
    #    GLM-5.3-Flash adapts boolean think=False without sending unsupported wire reasoning_effort)
    t_cfg = local_tuning.select_local_step_tuning(
        provider="fleet-spark",
        model="qwen4-35b-a3b",
        round_index=0,
        harness_active=True,
        effort_config={"planning": "max", "routine": "low", "recovery": "max"},
    )
    assert local_tuning.effective_reasoning_kw({}, t_cfg) == {"reasoning": "high"}
    t_glm_routine = local_tuning.select_local_step_tuning(
        provider="custom",
        model="glm-5.3-flash",
        round_index=1,
        harness_active=True,
        prev_rounds=(clean_edit,),
    )
    assert t_glm_routine.think is False and t_glm_routine.thinking_enabled is False
    assert local_tuning.effective_reasoning_kw({}, t_glm_routine) == {}

    # 5. Explicit user composer pick ("medium") is never overridden on thinking steps
    assert local_tuning.effective_reasoning_kw({"reasoning": "medium"}, t_rec) == {
        "reasoning": "medium"
    }
    # And explicit think=False disables reasoning_effort completely
    t_off = local_tuning.select_local_step_tuning(
        provider="custom",
        model="qwen4-35b-a3b",
        round_index=0,
        harness_active=True,
        plan_mode=True,
        explicit_think=False,
    )
    assert local_tuning.effective_reasoning_kw({"reasoning": "high"}, t_off) == {}
