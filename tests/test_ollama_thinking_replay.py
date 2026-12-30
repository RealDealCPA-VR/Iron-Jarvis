"""Falsifiable evals for H6: native Ollama `/api/chat` interleaved thinking
replay (complete + stream lock-step, rollover stripping, 400 fallback, SSRF
preservation) and OpenAIAdapter `_replays_reasoning_content` for Gemma 4 &
gpt-oss.

Offline, deterministic, zero network calls.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError, ToolCall
from iron_jarvis.providers.adapters.ollama import (
    _NO_REPLAY_THINKING_MODELS,
    _NO_THINK_MODELS,
    OllamaAdapter,
    _rejects_message_thinking,
    _rejects_think,
)
from iron_jarvis.providers.adapters.openai import (
    _NO_REPLAY_REASONING_MODELS,
    OpenAIAdapter,
    _replays_reasoning_content,
)


class _FakeResp:
    def __init__(self, status: int, payload: Any = None, lines: list[str] | None = None):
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

    async def aiter_bytes(self):
        yield self.text.encode("utf-8")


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


def test_h6_ollama_complete_replays_interleaved_thinking_and_strips_on_user_rollover():
    _NO_REPLAY_THINKING_MODELS.clear()
    round1_resp = _FakeResp(
        200,
        {
            "message": {
                "role": "assistant",
                "content": "",
                "thinking": "Step 1: inspect tax_calc.py before editing.",
                "tool_calls": [
                    {"function": {"name": "read_file", "arguments": {"path": "tax_calc.py"}}}
                ],
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 40,
            "eval_count": 20,
        },
    )
    round2_resp = _FakeResp(
        200,
        {
            "message": {
                "role": "assistant",
                "content": "Verified CAP = 10000.",
                "thinking": "Step 2: value matches the statutory cap.",
            },
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 60,
            "eval_count": 12,
        },
    )
    turn2_resp = _FakeResp(
        200,
        {
            "message": {"role": "assistant", "content": "Next task done."},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 50,
            "eval_count": 5,
        },
    )
    http = _ScriptedHttp([round1_resp, round2_resp, turn2_resp])
    ad = OllamaAdapter(
        model="qwen4-35b-a3b",
        base_url="http://127.0.0.1:11434",
        http=http,
    )
    tools = [{"name": "read_file", "description": "read", "input_schema": {"type": "object"}}]

    # Round 1: thinking + tool_call -> preserved in raw_blocks
    r1 = asyncio.run(
        ad.complete(
            system="sys",
            messages=[LLMMessage(role="user", content="check tax_calc.py")],
            tools=tools,
        )
    )
    assert r1.thinking == "Step 1: inspect tax_calc.py before editing."
    assert len(r1.raw_blocks) == 1
    assert r1.raw_blocks[0]["thinking"] == r1.thinking

    # Round 2 (same user turn): wire assistant message MUST carry `thinking`
    msgs_r2 = [
        LLMMessage(role="user", content="check tax_calc.py"),
        LLMMessage(
            role="assistant",
            content=r1.text,
            tool_calls=r1.tool_calls,
            raw_blocks=list(r1.raw_blocks),
        ),
        LLMMessage(role="tool", tool_call_id="c1", name="read_file", content="CAP = 10000"),
    ]
    r2 = asyncio.run(ad.complete(system="sys", messages=msgs_r2, tools=tools))
    sent_asst = next(m for m in http.bodies[1]["messages"] if m["role"] == "assistant")
    assert sent_asst["thinking"] == "Step 1: inspect tax_calc.py before editing."
    assert r2.text == "Verified CAP = 10000."
    assert r2.raw_blocks == []  # terminal answer carries no replayable raw_blocks

    # Turn 2 rollover (new user message appended even if old raw_blocks lingered):
    # prior turn's assistant thinking MUST be stripped to save KV budget.
    msgs_turn2 = [
        *msgs_r2,
        LLMMessage(role="assistant", content=r2.text),
        LLMMessage(role="user", content="Now summarize next steps"),
    ]
    asyncio.run(ad.complete(system="sys", messages=msgs_turn2, tools=tools))
    for msg in http.bodies[2]["messages"]:
        assert "thinking" not in msg


def test_h6_ollama_stream_lockstep_preserves_and_replays_thinking():
    _NO_REPLAY_THINKING_MODELS.clear()
    stream_r1_lines = [
        json.dumps({"message": {"role": "assistant", "thinking": "Step 1: "}, "done": False}),
        json.dumps(
            {
                "message": {
                    "role": "assistant",
                    "thinking": "inspect tax_calc.py",
                    "tool_calls": [
                        {"function": {"name": "read_file", "arguments": {"path": "tax_calc.py"}}}
                    ],
                },
                "done": False,
            }
        ),
        json.dumps({"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": "stop"}),
    ]
    stream_r2_lines = [
        json.dumps({"message": {"role": "assistant", "content": "Done."}, "done": True, "done_reason": "stop"}),
    ]
    http = _ScriptedHttp([
        _FakeResp(200, lines=stream_r1_lines),
        _FakeResp(200, lines=stream_r2_lines),
    ])
    ad = OllamaAdapter(model="deepseek-v4.1-flash", base_url="http://127.0.0.1:11434", http=http)

    async def _run():
        frames1 = []
        async for f in ad.stream(
            system="sys",
            messages=[LLMMessage(role="user", content="check")],
            tools=[{"name": "read_file", "description": "read", "input_schema": {"type": "object"}}],
        ):
            frames1.append(f)
        final1 = next(f["response"] for f in frames1 if f["type"] == "final")
        assert final1.thinking == "Step 1: inspect tax_calc.py"
        assert final1.raw_blocks and final1.raw_blocks[0]["thinking"] == "Step 1: inspect tax_calc.py"

        msgs2 = [
            LLMMessage(role="user", content="check"),
            LLMMessage(
                role="assistant",
                content=final1.text,
                tool_calls=final1.tool_calls,
                raw_blocks=list(final1.raw_blocks),
            ),
            LLMMessage(role="tool", tool_call_id="c1", name="read_file", content="CAP = 10000"),
        ]
        frames2 = []
        async for f in ad.stream(system="sys", messages=msgs2, tools=[]):
            frames2.append(f)
        return frames2

    frames2 = asyncio.run(_run())
    assert any(f["type"] == "final" and f["response"].text == "Done." for f in frames2)
    sent_asst = next(m for m in http.bodies[1]["messages"] if m["role"] == "assistant")
    assert sent_asst["thinking"] == "Step 1: inspect tax_calc.py"


def test_h6_ollama_400_rejecting_message_thinking_retries_cleanly_both_lanes(monkeypatch):
    _NO_REPLAY_THINKING_MODELS.clear()
    _NO_THINK_MODELS.clear()
    try:
        # _rejects_think matches top-level "think" AND upstream Ollama's
        # model-capability error ('"llama3.1" does not support thinking'), while
        # NOT misclassifying per-message "thinking" field rejections.
        assert _rejects_think('"llama3.1" does not support thinking') is True
        assert _rejects_message_thinking('"llama3.1" does not support thinking') is False
        assert _rejects_think("think value false is not supported for this model") is True
        assert _rejects_think("unknown field 'think'") is True
        assert _rejects_think("invalid field thinking in messages") is False
        assert _rejects_message_thinking("invalid field thinking in messages") is True
        assert _rejects_think("unknown field 'thinking' in messages[1]") is False
        assert _rejects_message_thinking("unknown field 'thinking' in messages[1]") is True

        msgs = [
            LLMMessage(role="user", content="go"),
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.py"})],
                raw_blocks=[{"type": "ollama_thinking", "thinking": "trace"}],
            ),
            LLMMessage(role="tool", tool_call_id="c1", name="read_file", content="ok"),
        ]

        # 1. complete(..., think=True): strips ONLY message["thinking"], keeps top-level
        #    think=True, records _NO_REPLAY_THINKING_MODELS, leaves _NO_THINK_MODELS empty!
        reject_c = _FakeResp(400, {"error": "invalid field thinking in messages"})
        ok_c = _FakeResp(
            200,
            {"message": {"role": "assistant", "content": "Recovered."}, "done": True, "done_reason": "stop"},
        )
        http_c = _ScriptedHttp([reject_c, ok_c])
        ad_c = OllamaAdapter(model="qwen4-35b-a3b", base_url="http://127.0.0.1:11435", http=http_c)
        monkeypatch.setattr(ad_c, "_should_memo_compat", lambda: True)
        res = asyncio.run(ad_c.complete(system="s", messages=msgs, tools=[], think=True))
        assert res.text == "Recovered."
        assert len(http_c.bodies) == 2
        assert http_c.bodies[0].get("think") is True
        assert "thinking" in http_c.bodies[0]["messages"][2]
        assert http_c.bodies[1].get("think") is True
        assert "thinking" not in http_c.bodies[1]["messages"][2]
        assert _NO_THINK_MODELS == set()
        assert (ad_c._native_endpoint, "qwen4-35b-a3b") in _NO_REPLAY_THINKING_MODELS

        # 2. stream(..., think=True): lockstep behavior on streaming path!
        _NO_REPLAY_THINKING_MODELS.clear()
        _NO_THINK_MODELS.clear()
        reject_s = _FakeResp(400, {"error": "unknown field 'thinking' in messages[1]"})
        ok_s = _FakeResp(
            200,
            lines=[
                json.dumps({"message": {"role": "assistant", "content": "Stream OK."}, "done": True, "done_reason": "stop"})
            ],
        )
        http_s = _ScriptedHttp([reject_s, ok_s])
        ad_s = OllamaAdapter(model="qwen4-35b-a3b", base_url="http://127.0.0.1:11436", http=http_s)
        monkeypatch.setattr(ad_s, "_should_memo_compat", lambda: True)

        async def _run_stream():
            out = []
            async for frame in ad_s.stream(system="s", messages=msgs, tools=[], think=True):
                out.append(frame)
            return out

        frames = asyncio.run(_run_stream())
        assert any(f["type"] == "final" and f["response"].text == "Stream OK." for f in frames)
        assert len(http_s.bodies) == 2
        assert http_s.bodies[0].get("think") is True
        assert "thinking" in http_s.bodies[0]["messages"][2]
        assert http_s.bodies[1].get("think") is True
        assert "thinking" not in http_s.bodies[1]["messages"][2]
        assert _NO_THINK_MODELS == set()
        assert (ad_s._native_endpoint, "qwen4-35b-a3b") in _NO_REPLAY_THINKING_MODELS

        # 3. Non-thinking model (e.g. llama3.1) returning upstream Ollama's
        #    '"llama3.1" does not support thinking' on complete(..., think=False)
        #    strips top-level "think", memoizes _NO_THINK_MODELS, and succeeds!
        _NO_REPLAY_THINKING_MODELS.clear()
        _NO_THINK_MODELS.clear()
        reject_nt = _FakeResp(400, {"error": '"llama3.1" does not support thinking'})
        ok_nt = _FakeResp(
            200,
            {"message": {"role": "assistant", "content": "Non-thinking OK."}, "done": True, "done_reason": "stop"},
        )
        http_nt = _ScriptedHttp([reject_nt, ok_nt])
        ad_nt = OllamaAdapter(model="llama3.1", base_url="http://127.0.0.1:11437", http=http_nt)
        monkeypatch.setattr(ad_nt, "_should_memo_compat", lambda: True)
        res_nt = asyncio.run(
            ad_nt.complete(
                system="s",
                messages=[LLMMessage(role="user", content="hello")],
                tools=[],
                think=False,
            )
        )
        assert res_nt.text == "Non-thinking OK."
        assert len(http_nt.bodies) == 2
        assert http_nt.bodies[0].get("think") is False
        assert "think" not in http_nt.bodies[1]
        assert (ad_nt._native_endpoint, "llama3.1") in _NO_THINK_MODELS
        assert _NO_REPLAY_THINKING_MODELS == set()
    finally:
        _NO_REPLAY_THINKING_MODELS.clear()
        _NO_THINK_MODELS.clear()


@pytest.mark.parametrize(
    "model,expected",
    [
        ("gemma4-27b", True),
        ("gemma-4-27b-it", True),
        ("gpt-oss-120b", True),
        ("gpt-oss:20b", True),
        ("deepseek-v4.1-flash", True),
        ("qwen4-35b-a3b", True),
        ("glm-5.3-flash", True),
        ("gpt-4o", False),
        ("llama-3.3-70b", False),
    ],
)
def test_h6_openai_replays_reasoning_content_includes_gemma4_and_gpt_oss(
    model: str, expected: bool
):
    assert _replays_reasoning_content(model) is expected


@pytest.mark.parametrize("model", ["gemma4-27b", "gpt-oss-120b"])
def test_h6_openai_adapter_end_to_end_replays_reasoning_for_gemma4_and_gpt_oss(model: str):
    _NO_REPLAY_REASONING_MODELS.clear()
    step1 = _FakeResp(
        200,
        {
            "choices": [
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": f"reason trace for {model}",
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
        },
    )
    step2 = _FakeResp(
        200,
        {
            "choices": [{"message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 4},
        },
    )
    http = _ScriptedHttp([step1, step2])
    ad = OpenAIAdapter(
        model=model,
        api_key="",
        base_url="http://127.0.0.1:8000/v1/chat/completions",
        provider_name="custom",
        http=http,
    )
    r1 = asyncio.run(
        ad.complete(
            system="sys",
            messages=[LLMMessage(role="user", content="check a.py")],
            tools=[{"name": "read_file", "description": "read", "input_schema": {"type": "object"}}],
        )
    )
    assert r1.raw_blocks and r1.raw_blocks[0]["reasoning_content"] == f"reason trace for {model}"

    msgs2 = [
        LLMMessage(role="user", content="check a.py"),
        LLMMessage(
            role="assistant",
            content=r1.text,
            tool_calls=r1.tool_calls,
            raw_blocks=list(r1.raw_blocks),
        ),
        LLMMessage(role="tool", tool_call_id="call_1", name="read_file", content="x = 1"),
    ]
    asyncio.run(ad.complete(system="sys", messages=msgs2, tools=[]))
    asst = next(m for m in http.bodies[1]["messages"] if m["role"] == "assistant")
    assert asst["reasoning_content"] == f"reason trace for {model}"


def test_h6_ollama_ssrf_imds_preflight_still_blocks_metadata_endpoint():
    ad = OllamaAdapter(model="qwen4-35b-a3b", base_url="http://169.254.169.254/latest")
    with pytest.raises(ProviderError):
        asyncio.run(
            ad.complete(
                system="sys",
                messages=[LLMMessage(role="user", content="hi")],
                tools=[],
            )
        )
