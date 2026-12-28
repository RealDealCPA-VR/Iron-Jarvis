"""Phase 2 Native Harness FUNCTION upgrades for local models (v1.790.0, F1-F5).

Offline, falsifiable regression tests covering every track in Phase 2:
- F1: Native Ollama `/api/chat` adapter, `FleetAdapter` Ollama / llama.cpp routing,
      `/api/show` & llama-server `/props` probing, concrete local context window,
      and small-window `harness_tool_message_chars`.
- F2: KV-cache prefix stability (`harness/prefix_cache.py`), stateful high-water-mark
      `CheckpointCompactor` (`harness/compactor.py`), and `AutoJudge` KV-cache
      protection + expanded deterministic `PASS_RULES` (`core/auto_approve.py`).
- F3: Slim 10-tool `LOCAL_CODING_TOOLS` profile, bulletproof `prompted_tools`
      extraction (via `core.jsonish`), direct execution of leaked `<tool_call>`
      blocks on local models in BOTH chat lanes (stream emits `reset`), guided-tool
      `<think>`/`<thought>`/`<reasoning>`/Harmony stripping, and lock-step
      `split_think_text` / `ThinkSplitter` parity.
- F4: Local `generic`/`qwen` windowed numbered bare `read_file`, dialect-aware
      edit-refusal rewriting, `"edit"` in `reply_budget._PART_TOOLS`, and compact
      edit snippets in `build:` coding sessions only.
- F5: Cross-round read-loop dedup, `target_streak_note`, A->B->A SHA256 file
      oscillation guard, streaming repetition detector (OpenAI + Ollama), `rg`
      fast path in `harness/search.py`, `file_outline` tool + 9-point registration,
      `project_map.py` dirty/`src/` prioritization, `verify.py` `.ts` + optional
      Python `ruff`, and `own_source_path(..., coding_workspace=True)`.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest


def _tool_ctx(workspace: Path, session_id: str = "chat"):
    from iron_jarvis.tools.base import ToolContext

    return ToolContext(
        workspace=workspace,
        session_id=session_id,
        agent_run_id=session_id,
        config=None,
        event_bus=None,
        engine=None,
    )


def _reply_budget_with(facts_dict: dict[str, Any]):
    return SimpleNamespace(
        facts=lambda _model: dict(facts_dict),
        ask_for=lambda *a, **k: None,
        plan=lambda *a, **k: (4096, 0),
    )


# ---------------------------------------------------------------------------
# F1: Native Ollama /api/chat + FleetAdapter + Probes + Local Window Floor
# ---------------------------------------------------------------------------


class TestF1OllamaAdapterAndFleet:
    def test_ollama_adapter_subclasses_openai_and_derives_native_endpoint(self):
        from iron_jarvis.providers.adapters.ollama import OllamaAdapter
        from iron_jarvis.providers.adapters.openai import OpenAIAdapter

        adapter = OllamaAdapter(
            "qwen3:8b",
            api_key="",
            base_url="http://127.0.0.1:11434/v1/chat/completions",
        )
        assert isinstance(adapter, OpenAIAdapter)
        assert adapter._endpoint == "http://127.0.0.1:11434/v1/chat/completions"
        assert adapter._native_endpoint == "http://127.0.0.1:11434/api/chat"

        # No base_url -> never derives a native Ollama URL on api.openai.com.
        bare = OllamaAdapter("qwen3:8b", api_key="", base_url=None)
        assert bare._native_endpoint == ""

    def test_requested_num_ctx_honors_pin_loaded_and_rescues_4096(self):
        from iron_jarvis.providers.adapters.ollama import (
            DEFAULT_OLLAMA_NUM_CTX,
            OllamaAdapter,
        )

        # 1. Explicit user pin always wins (even if 8192 while loaded is 65536).
        pinned = OllamaAdapter(
            "qwen3:8b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=_reply_budget_with(
                {"window": 8_192, "window_source": "pin", "loaded_ctx": 65_536, "max_model_len": 131_072}
            ),
        )
        assert pinned.requested_num_ctx() == 8_192

        # 2. Loaded /api/ps context > 4096 is honored directly (no VRAM churn).
        loaded = OllamaAdapter(
            "qwen3:8b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=_reply_budget_with(
                {"window": 24_576, "window_source": "endpoint", "loaded_ctx": 24_576, "max_model_len": 32_768}
            ),
        )
        assert loaded.requested_num_ctx() == 24_576

        # 3. Stuck at Ollama's silent 4096 default -> rescues up to safe budget
        #    clamped to /api/show max_model_len when smaller.
        stuck = OllamaAdapter(
            "qwen3:8b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=_reply_budget_with(
                {"window": 4_096, "window_source": "endpoint", "loaded_ctx": 4_096, "max_model_len": 16_384}
            ),
        )
        assert stuck.requested_num_ctx() == 16_384

        # 4. Cold/unknown -> DEFAULT_OLLAMA_NUM_CTX.
        cold = OllamaAdapter(
            "qwen3:8b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=_reply_budget_with(
                {"window": None, "window_source": "", "loaded_ctx": None, "max_model_len": None}
            ),
        )
        assert cold.requested_num_ctx() == DEFAULT_OLLAMA_NUM_CTX

    def test_native_complete_payload_telemetry_and_think_retry(self):
        from iron_jarvis.providers.adapters.base import LLMMessage
        from iron_jarvis.providers.adapters.ollama import (
            _NO_NATIVE_CHAT_ENDPOINTS,
            _NO_THINK_MODELS,
            OllamaAdapter,
        )

        _NO_NATIVE_CHAT_ENDPOINTS.clear()
        _NO_THINK_MODELS.clear()
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append((str(request.url), body))
            if len(seen) == 1 and "think" in body:
                return httpx.Response(400, json={"error": "unknown field: think"})
            return httpx.Response(
                200,
                json={
                    "model": "qwen3:8b",
                    "message": {
                        "role": "assistant",
                        "content": "Ready.",
                        "thinking": "Checked files.",
                        "tool_calls": [
                            {
                                "id": "call_1",
                                "function": {
                                    "name": "read_file",
                                    "arguments": {"path": "app.py"},
                                },
                            }
                        ],
                    },
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 1200,
                    "eval_count": 150,
                    "prompt_eval_duration": 500_000_000,  # 0.5s -> 2400 tok/s
                    "eval_duration": 3_000_000_000,       # 3.0s -> 50 tok/s
                },
            )

        async def _run():
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            try:
                adapter = OllamaAdapter(
                    "qwen3:8b",
                    http=client,
                    base_url="http://127.0.0.1:19991/v1",
                    reply_budget=_reply_budget_with(
                        {"window": None, "window_source": "", "loaded_ctx": None, "max_model_len": 24_576}
                    ),
                )
                return await adapter.complete(
                    messages=[LLMMessage(role="user", content="check app.py")],
                    system="You help.",
                    tools=[{"name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {}}}],
                    think=False,
                )
            finally:
                await client.aclose()

        resp = asyncio.run(_run())
        assert len(seen) == 2
        url1, body1 = seen[0]
        assert url1 == "http://127.0.0.1:19991/api/chat"
        assert body1["stream"] is False
        assert body1["keep_alive"] == "30m"
        assert body1["options"]["num_ctx"] == 24_576
        assert body1["think"] is False
        # Retry dropped `think` cleanly.
        assert "think" not in seen[1][1]
        assert resp.text == "Ready."
        assert resp.thinking == "Checked files."
        assert len(resp.tool_calls) == 1
        assert resp.tool_calls[0].name == "read_file"
        assert resp.tool_calls[0].arguments == {"path": "app.py"}
        assert resp.usage["input_tokens"] == 1200
        assert resp.usage["output_tokens"] == 150
        assert resp.extra["prefill_tok_s"] == pytest.approx(2400.0, rel=1e-2)
        assert resp.extra["decode_tok_s"] == pytest.approx(50.0, rel=1e-2)
        assert resp.extra["num_ctx"] == 24_576

    def test_native_stream_ndjson_and_404_fallback_to_openai(self):
        from iron_jarvis.providers.adapters.base import LLMMessage
        from iron_jarvis.providers.adapters.ollama import (
            _NO_NATIVE_CHAT_ENDPOINTS,
            OllamaAdapter,
        )

        _NO_NATIVE_CHAT_ENDPOINTS.clear()

        ndjson = "\n".join(
            [
                json.dumps({"message": {"role": "assistant", "thinking": "step 1"}, "done": False}),
                json.dumps({"message": {"role": "assistant", "content": "Hello "}, "done": False}),
                json.dumps({"message": {"role": "assistant", "content": "world"}, "done": False}),
                json.dumps({
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [{"function": {"name": "glob", "arguments": {"pattern": "*.py"}}}],
                    },
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 400,
                    "eval_count": 40,
                    "prompt_eval_duration": 200_000_000,
                    "eval_duration": 1_000_000_000,
                }),
            ]
        )

        def ndjson_handler(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "http://127.0.0.1:19992/api/chat"
            return httpx.Response(200, content=ndjson.encode("utf-8"))

        async def _run_stream():
            client = httpx.AsyncClient(transport=httpx.MockTransport(ndjson_handler))
            try:
                adapter = OllamaAdapter(
                    "qwen3:8b",
                    http=client,
                    base_url="http://127.0.0.1:19992/v1",
                )
                return [ev async for ev in adapter.stream(messages=[LLMMessage(role="user", content="hi")], system="", tools=[])]
            finally:
                await client.aclose()

        events = asyncio.run(_run_stream())
        think_deltas = [e["text"] for e in events if e.get("type") == "thinking"]
        text_deltas = [e["text"] for e in events if e.get("type") == "text"]
        done_ev = [e for e in events if e.get("type") == "final"][-1]
        assert "".join(think_deltas) == "step 1"
        assert "".join(text_deltas) == "Hello world"
        assert done_ev["response"] is not None
        assert done_ev["response"].tool_calls[0].name == "glob"
        assert done_ev["response"].extra["decode_tok_s"] == pytest.approx(40.0, rel=1e-2)

        # Proxy returning 404 on /api/chat cleanly falls back to /v1/chat/completions.
        hit_urls: list[str] = []

        def proxy_handler(request: httpx.Request) -> httpx.Response:
            hit_urls.append(str(request.url))
            if str(request.url).endswith("/api/chat"):
                return httpx.Response(404, text="not found")
            return httpx.Response(
                200,
                json={
                    "model": "qwen3:8b",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": "via openai compat"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 3},
                },
            )

        async def _run_fallback():
            client = httpx.AsyncClient(transport=httpx.MockTransport(proxy_handler))
            try:
                adapter = OllamaAdapter(
                    "qwen3:8b",
                    http=client,
                    base_url="http://127.0.0.1:19993/v1/chat/completions",
                )
                return await adapter.complete(messages=[LLMMessage(role="user", content="hi")], system="", tools=[])
            finally:
                await client.aclose()

        fb = asyncio.run(_run_fallback())
        assert fb.text == "via openai compat"
        assert hit_urls == [
            "http://127.0.0.1:19993/api/chat",
            "http://127.0.0.1:19993/v1/chat/completions",
        ]

    def test_fleet_adapter_ollama_vs_llamacpp_vs_vllm(self):
        from iron_jarvis.fleet.adapter import FleetAdapter, OllamaFleetAdapter, adapter_for
        from iron_jarvis.fleet.models import FleetNode
        from iron_jarvis.providers.adapters.ollama import OllamaAdapter
        from iron_jarvis.providers.adapters.openai import OpenAIAdapter

        ollama_node = FleetNode(
            id="n1", label="Office Ollama", kind="ollama",
            base_url="http://127.0.0.1:11434", default_model="qwen3:8b",
        )
        ad_ollama = adapter_for(ollama_node)
        assert isinstance(ad_ollama, OllamaFleetAdapter)
        assert isinstance(ad_ollama, OllamaAdapter)
        assert isinstance(ad_ollama, FleetAdapter)
        assert isinstance(ad_ollama, OpenAIAdapter)
        assert ad_ollama._native_endpoint == "http://127.0.0.1:11434/api/chat"

        llama_node = FleetNode(
            id="n2", label="Office llama-server", kind="llamacpp",
            base_url="http://127.0.0.1:8080", default_model="local.gguf",
        )
        ad_llama = adapter_for(llama_node)
        assert isinstance(ad_llama, FleetAdapter)
        assert not isinstance(ad_llama, OllamaAdapter)
        assert ad_llama._extra_body_defaults() == {"cache_prompt": True}

        ad_llama_slot = adapter_for(llama_node, id_slot=0)
        assert ad_llama_slot._extra_body_defaults() == {"cache_prompt": True, "id_slot": 0}

        # Hosted/vLLM/openai-compat MUST NOT send llama.cpp-only `cache_prompt`.
        vllm_node = FleetNode(
            id="n3", label="Office vLLM", kind="vllm",
            base_url="http://127.0.0.1:8000", default_model="qwen3",
        )
        ad_vllm = adapter_for(vllm_node)
        assert ad_vllm._extra_body_defaults() == {}

        hosted = OpenAIAdapter("gpt-4o", api_key="")
        assert hosted._extra_body_defaults() == {}

    def test_probes_ollama_show_and_llamacpp_props_fallback(self):
        from iron_jarvis.fleet.models import FleetNode
        from iron_jarvis.fleet.probes import _probe_ollama, _probe_openai_compat

        ollama_node = FleetNode(
            id="n-oll", label="Ollama", kind="ollama",
            base_url="http://127.0.0.1:11434", default_model="cold-model:latest",
        )

        def _resp(code: int, body: dict[str, Any]):
            return SimpleNamespace(status_code=code, json=lambda: body)

        def fake_get(url: str, headers=None):
            if url.endswith("/api/tags"):
                return _resp(
                    200,
                    {
                        "models": [
                            {"name": "cold-model:latest"},
                            {"name": "missing-show:latest"},
                        ]
                    },
                )
            if url.endswith("/api/ps"):
                return _resp(200, {"models": []})
            return _resp(404, {})

        def fake_post(url: str, payload: dict[str, Any], headers=None):
            assert url.endswith("/api/show")
            if payload.get("name") == "cold-model:latest":
                return _resp(200, {"model_info": {"qwen3.context_length": 40_960}})
            return _resp(404, {})

        res = _probe_ollama(
            ollama_node, "http://127.0.0.1:11434", fake_get,
            post=fake_post, cache_show=False,
        )
        assert res.status == "online"
        by_id = {m.id: m for m in res.models}
        assert by_id["cold-model:latest"].max_model_len == 40_960
        assert by_id["missing-show:latest"].max_model_len is None

        # _probe_openai_compat falls back to /props when /v1/models omits context.
        oai_node = FleetNode(
            id="n-oai", label="Single llama", kind="openai-compat",
            base_url="http://127.0.0.1:8080", default_model="qwen3-coder.gguf",
        )

        def llama_get(url: str, headers=None):
            if url.endswith("/v1/models"):
                return _resp(200, {"data": [{"id": "qwen3-coder.gguf"}]})
            if url.endswith("/props"):
                return _resp(200, {"default_generation_settings": {"n_ctx": 32_768}})
            return _resp(404, {})

        oai_res = _probe_openai_compat(oai_node, "http://127.0.0.1:8080", llama_get)
        assert oai_res.status == "online"
        assert oai_res.models[0].context_length == 32_768

    def test_local_effective_window_and_small_window_tool_message_chars(self):
        from iron_jarvis.daemon import chat_turn as CT
        from iron_jarvis.providers.adapters.ollama import OllamaAdapter

        assert CT.harness_tool_message_chars(8_000) == 5_760
        assert CT.harness_tool_message_chars(16_384) == 11_796
        assert CT.harness_tool_message_chars(2_000) == 2_500
        assert CT.harness_tool_message_chars(32_000) == 32_000
        assert CT.harness_tool_message_chars(None) == 32_000

        ollama_ad = OllamaAdapter(
            "qwen3:8b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=_reply_budget_with(
                {"window": None, "window_source": "", "loaded_ctx": None, "max_model_len": 24_576}
            ),
        )
        fake_d = SimpleNamespace(
            platform=SimpleNamespace(
                config=SimpleNamespace(default_provider="ollama", default_model="qwen3:8b", context_windows={}),
                providers=SimpleNamespace(get=lambda name, model=None: ollama_ad if name == "ollama" else None),
            )
        )
        assert CT._local_effective_window(fake_d, "ollama", "qwen3:8b") == 24_576
        assert CT._local_effective_window(fake_d, "fleet-lm", "unknown-local") == CT.LOCAL_FALLBACK_WINDOW
        assert CT._local_effective_window(fake_d, "mock", "mock-model") is None


# ---------------------------------------------------------------------------
# F2: KV-Cache Prefix Stability + CheckpointCompactor + AutoJudge Protection
# ---------------------------------------------------------------------------


class TestF2PrefixCacheCompactorAndAutoJudge:
    def test_prefix_cache_keeps_system_byte_identical_across_local_turns(self):
        from iron_jarvis.core.today import today_block
        from iron_jarvis.harness.prefix_cache import (
            TURN_CONTEXT_HEADER,
            clear_session_maps,
            stabilize_local_coding_prompt,
        )
        from iron_jarvis.providers.adapters.base import LLMMessage

        clear_session_maps()

        map_v1 = "Project map (workspace):\n- src/app.py: main"
        map_v2 = "Project map (workspace):\n- src/app.py: main\n- src/utils.py: helper"
        base_rules = "You are a coding assistant.\nUse tools carefully."

        h1 = SimpleNamespace(
            today="2026-06-01",
            project_map=SimpleNamespace(text=map_v1),
            picked_skill=None,
            team_section="Team: 1 worker ready",
            plan=SimpleNamespace(gate=frozenset()),
        )
        sys1 = f"{base_rules}\n\n{today_block('2026-06-01')}\n\n{map_v1}\n\nTeam: 1 worker ready\n\nTail A"
        m1 = [LLMMessage(role="user", content="Fix the bug")]
        out_sys1, out_m1, active1 = stabilize_local_coding_prompt(
            system=sys1, messages=m1, harness=h1, provider="ollama",
            session_key="sess-prefix-1", query_tail="Tail A",
        )
        assert active1 is True
        assert "2026-06-01" not in out_sys1
        assert "Tail A" not in out_sys1
        assert map_v1 in out_sys1
        # `team_section` is static for the session and MUST remain in `system`!
        assert "Team: 1 worker ready" in out_sys1
        assert TURN_CONTEXT_HEADER in out_m1[-1].content
        assert "2026-06-01" in out_m1[-1].content

        # Turn 2: date, project_map, and query_tail all changed (team_section static)!
        h2 = SimpleNamespace(
            today="2026-06-02",
            project_map=SimpleNamespace(text=map_v2),
            picked_skill=None,
            team_section="Team: 1 worker ready",
            plan=SimpleNamespace(gate=frozenset()),
        )
        sys2 = f"{base_rules}\n\n{today_block('2026-06-02')}\n\n{map_v2}\n\nTeam: 1 worker ready\n\nTail B"
        m2 = [
            LLMMessage(role="user", content="Fix the bug"),
            LLMMessage(role="assistant", content="Done."),
            LLMMessage(role="user", content="Now add tests"),
        ]
        out_sys2, out_m2, active2 = stabilize_local_coding_prompt(
            system=sys2, messages=m2, harness=h2, provider="ollama",
            session_key="sess-prefix-1", query_tail="Tail B",
        )
        assert active2 is True
        # CRITICAL KV-CACHE INVARIANT: system is BYTE-IDENTICAL across turns!
        assert out_sys2 == out_sys1
        assert "+ - src/utils.py: helper" in out_m2[-1].content
        assert "2026-06-02" in out_m2[-1].content
        assert "Tail B" in out_m2[-1].content

        # Cloud / mock / plain chat MUST remain completely untouched.
        c_sys, c_msgs, c_active = stabilize_local_coding_prompt(
            system=sys2, messages=m2, harness=h2, provider="anthropic",
            session_key="sess-prefix-1", query_tail="Tail B",
        )
        assert c_active is False
        assert c_sys == sys2
        assert c_msgs is m2

        p_sys, p_msgs, p_active = stabilize_local_coding_prompt(
            system=sys2, messages=m2, harness=None, provider="ollama",
            session_key="sess-prefix-1", query_tail="Tail B",
        )
        assert p_active is False
        assert p_sys == sys2

    def test_checkpoint_compactor_preserves_prefix_until_78pct_then_compacts_to_45pct(self):
        from iron_jarvis.harness.compactor import CheckpointCompactor
        from iron_jarvis.providers.adapters.base import LLMMessage, ToolCall

        comp = CheckpointCompactor()
        system = "System prompt " * 20

        msgs: list[LLMMessage] = [LLMMessage(role="user", content="Fix calculator.py")]
        for i in range(2):
            cid = f"c_{i}"
            msgs.append(
                LLMMessage(
                    role="assistant",
                    content="",
                    tool_calls=[ToolCall(id=cid, name="read_file", arguments={"path": f"f{i}.py"})],
                )
            )
            msgs.append(LLMMessage(role="tool", tool_call_id=cid, name="read_file", content="x" * 600))

        out1, did1 = comp.fit(msgs, system, head=1, budget_tokens=2_000, fixed_tokens=100)
        assert did1 is False
        assert comp.compactions == 0
        assert [m.content for m in out1] == [m.content for m in msgs]

        # Push over 78% with plan_update + edit_file + failing test + recent read.
        msgs.append(
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=[
                    ToolCall(
                        id="c_plan",
                        name="plan_update",
                        arguments={"plan": [{"step": "Fix division by zero", "status": "in_progress"}]},
                    )
                ],
            )
        )
        msgs.append(LLMMessage(role="tool", tool_call_id="c_plan", name="plan_update", content="Plan updated."))
        msgs.append(
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c_edit", name="edit_file", arguments={"path": "calc.py", "old": "a", "new": "b"})],
            )
        )
        msgs.append(LLMMessage(role="tool", tool_call_id="c_edit", name="edit_file", content="Edited calc.py"))
        msgs.append(
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c_test", name="shell", arguments={"command": "pytest"})],
            )
        )
        msgs.append(
            LLMMessage(
                role="tool",
                tool_call_id="c_test",
                name="shell",
                content="FAILED tests/test_calc.py::test_div - ZeroDivisionError: division by zero\n" + ("." * 4500),
            )
        )
        msgs.append(
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c_last", name="read_file", arguments={"path": "calc.py"})],
            )
        )
        msgs.append(LLMMessage(role="tool", tool_call_id="c_last", name="read_file", content="def div(a, b): return a / b"))

        out2, did2 = comp.fit(msgs, system, head=1, budget_tokens=2_000, fixed_tokens=100)
        assert did2 is True
        assert comp.compactions == 1
        assert len(out2) < len(msgs)
        checkpoint_msgs = [m for m in out2 if "[Compacted Checkpoint" in (m.content or "")]
        assert len(checkpoint_msgs) == 1
        cp_text = checkpoint_msgs[0].content
        assert "### Active Plan" in cp_text
        assert "Fix division by zero" in cp_text
        assert "### Modified Files" in cp_text
        assert "calc.py" in cp_text
        assert "### Last Checker/Test Error" in cp_text
        assert "ZeroDivisionError" in cp_text
        # Strict alternation: no two consecutive user messages, no orphan tool messages.
        for a, b in zip(out2, out2[1:]):
            assert not (a.role == "user" and b.role == "user")
            if b.role == "tool":
                assert a.role in ("assistant", "tool")

        # Next round appends one small message -> compacted prefix stays untouched!
        msgs.append(LLMMessage(role="assistant", content="Looking at line 1."))
        out3, did3 = comp.fit(msgs, system, head=1, budget_tokens=2_000, fixed_tokens=100)
        assert did3 is False
        assert comp.compactions == 1
        assert [m.content for m in out3[:-1]] == [m.content for m in out2]

    def test_auto_approve_expanded_check_rules_and_security_gates(self, tmp_path: Path):
        from iron_jarvis.core import auto_approve as AA

        safe_cmds = [
            # C13-C4: `pnpm [run] typecheck` executes arbitrary package.json
            # scripts and now routes to JUDGE; only deterministic
            # `pnpm exec tsc --noEmit` auto-passes.
            "pnpm exec tsc --noEmit",
            "tsc --noEmit",
            "uv run ruff check src/",
            "ruff check .",
            "cargo check",
            "go build ./...",
            "python -m py_compile src/app.py",
            "uv run python -m py_compile app.py",
            "mypy src/",
        ]
        for cmd in safe_cmds:
            v = AA.classify("shell", {"command": cmd}, mode=AA.AUTO, workspace=tmp_path)
            assert v.kind == AA.PASS, f"expected PASS for {cmd!r}, got {v}"
            assert v.rule == "check_command"

        blocked_cmds = [
            "pnpm typecheck",
            "pnpm run typecheck",
            "uv run ruff check --fix src/",
            "ruff check --fix-only .",
            "pnpm typecheck && rm -rf /",
            "cargo build",
            "npm run build",
            "npm run lint",
            "make docs",
            "python -m py_compile ../outside.py",
            "uv run ruff check; whoami",
            "eslint --fix src/",
        ]
        for cmd in blocked_cmds:
            v = AA.classify("shell", {"command": cmd}, mode=AA.AUTO, workspace=tmp_path)
            assert v.kind != AA.PASS, f"must NOT pass for {cmd!r}, got {v}"

        # setup_touched blocks check commands too (prevents poisoned pyproject/tsconfig).
        v_tainted = AA.classify(
            "shell", {"command": "uv run ruff check src/"},
            mode=AA.AUTO, workspace=tmp_path, changed=["pyproject.toml"],
        )
        assert v_tainted.kind != AA.PASS

    def test_auto_judge_protects_local_kv_cache_and_honors_sidecar_and_local_only(self):
        from iron_jarvis.core import auto_approve as AA
        from iron_jarvis.providers.adapters.base import LLMResponse
        from iron_jarvis.providers.egress import local_only_scope

        calls: list[dict[str, Any]] = []

        class FakeRouter:
            async def complete(self, **kwargs):
                calls.append(kwargs)
                return SimpleNamespace(
                    response=LLMResponse(text="allow"),
                    provider=kwargs.get("provider"),
                    model=kwargs.get("model"),
                )

        # 1. Single-slot local server with NO separate sidecar -> NEVER calls model!
        judge_local = AA.AutoJudge(
            router=FakeRouter(),
            provider="ollama",
            model="qwen3:32b",
            request="run script",
            config=SimpleNamespace(),
        )
        ans = asyncio.run(judge_local.judge("shell", {"command": "node run.js"}, "k1"))
        assert ans == "ask"
        assert calls == []
        assert judge_local.kept_rule("shell", "k1") == AA.JUDGE_SILENT_RULE

        # 2. Separate local sidecar configured -> calls sidecar with think=False.
        cfg_sidecar = SimpleNamespace(
            auto_judge_provider="fleet-sidecar",
            auto_judge_model="qwen3-1.7b",
        )
        judge_side = AA.AutoJudge(
            router=FakeRouter(),
            provider="ollama",
            model="qwen3:32b",
            request="run script",
            config=cfg_sidecar,
        )
        ans2 = asyncio.run(judge_side.judge("shell", {"command": "node run.js"}, "k2"))
        assert ans2 == "allow"
        assert len(calls) == 1
        assert calls[0]["provider"] == "fleet-sidecar"
        assert calls[0]["model"] == "qwen3-1.7b"
        assert calls[0]["think"] is False

        # 3. Cloud sidecar under local_only scope -> blocked fail-closed without calling!
        calls.clear()
        cfg_cloud_side = SimpleNamespace(
            auto_judge_provider="openai",
            auto_judge_model="gpt-4o-mini",
        )
        judge_cloud_side = AA.AutoJudge(
            router=FakeRouter(),
            provider="ollama",
            model="qwen3:32b",
            request="run script",
            config=cfg_cloud_side,
        )

        async def _under_local_only():
            with local_only_scope(True):
                return await judge_cloud_side.judge("shell", {"command": "node run.js"}, "k3")

        ans3 = asyncio.run(_under_local_only())
        assert ans3 == "ask"
        assert calls == []


# ---------------------------------------------------------------------------
# F3: Slim Local Tool Profile + Prompted/Guided Tools + Leaked Calls + Think
# ---------------------------------------------------------------------------


class _FakeReg:
    def __init__(self, names: list[str]) -> None:
        self._tools = {
            n: SimpleNamespace(name=n, perm_key=lambda _n=n: _n, description=f"Tool {n}", parameters={"type": "object", "properties": {}})
            for n in names
        }

    def get(self, name: str):
        return self._tools.get(name)

    def names(self):
        return list(self._tools.keys())


class _FakePerms:
    def __init__(self, ask_set: set[str]) -> None:
        self._ask = ask_set

    def mode_for(self, key: str, overrides=None):
        return SimpleNamespace(value="ask" if key in self._ask else "allow")


class TestF3SlimToolsPromptedGuidedAndThink:
    def test_plan_tools_selects_slim_local_profile_and_gates_optional_tools(self):
        from iron_jarvis.harness.dialects import DIALECTS
        from iron_jarvis.harness.mode import CODING_TOOLS, LOCAL_CODING_TOOLS, plan_tools

        all_available = list(
            dict.fromkeys(
                list(CODING_TOOLS)
                + list(LOCAL_CODING_TOOLS)
                + [
                    "file_outline", "view_image", "page_open", "page_read",
                    "page_click", "page_type", "page_screenshot",
                    "delegate", "spawn_agent", "list_agents",
                ]
            )
        )
        reg = _FakeReg(all_available)
        perms = _FakePerms({"shell"})
        dialect = DIALECTS["generic"]

        # Local small-window coding turn without preview/vision/team -> slim core only.
        local_plan = plan_tools(
            reg, perms, dialect,
            family="generic", stream=True, ask_user=True,
            provider="ollama", window=16_384,
            preview_active=False, vision_capable=False, has_team=False,
        )
        local_gate = set(local_plan.gate)
        assert "file_outline" in local_gate
        assert "read_file" in local_gate
        assert "edit_file" in local_gate
        assert "web_fetch" in local_gate  # included when local_only=False
        assert "multi_edit" not in local_gate
        assert "apply_patch" not in local_gate
        assert "notebook_edit" not in local_gate
        assert "view_image" not in local_gate
        assert "page_open" not in local_gate
        assert "delegate" not in local_gate

        # Under local_only=True, web_fetch is excluded from local coding profile.
        local_only_plan = plan_tools(
            reg, perms, dialect,
            family="generic", stream=True, ask_user=True,
            provider="ollama", window=16_384, local_only=True,
        )
        assert "web_fetch" not in set(local_only_plan.gate)

        # Enable vision + preview + team on local -> gated tools appear.
        local_rich = plan_tools(
            reg, perms, dialect,
            family="generic", stream=True, ask_user=True,
            provider="ollama", window=16_384,
            preview_active=True, vision_capable=True, has_team=True,
        )
        rich_gate = set(local_rich.gate)
        assert "view_image" in rich_gate
        assert "page_open" in rich_gate
        assert "delegate" in rich_gate
        assert "multi_edit" not in rich_gate

        # Cloud / mock keep full CODING_TOOLS unchanged.
        cloud_plan = plan_tools(
            reg, perms, dialect, family="claude", stream=True,
            provider="anthropic", window=200_000,
        )
        assert "multi_edit" in cloud_plan.gate
        assert "apply_patch" in cloud_plan.gate
        mock_plan = plan_tools(
            reg, perms, dialect, family="generic", stream=True,
            provider="mock", window=8_000,
        )
        assert "multi_edit" in mock_plan.gate

    def test_prompted_tools_extracts_all_formats_multiple_calls_and_trailing_commas(self):
        from iron_jarvis.providers.adapters.prompted_tools import extract_tool_calls

        allowed = {"read_file", "grep", "edit_file"}

        # 1. Multiple <tool_call> blocks + trailing comma recovered via core.jsonish.
        xml_multi = (
            "I will inspect two files.\n"
            '<tool_call>{"name": "read_file", "arguments": {"path": "a.py",}}</tool_call>\n'
            '<tool_call>{"name": "grep", "arguments": {"pattern": "TODO"}}</tool_call>'
        )
        calls, cleaned = extract_tool_calls(xml_multi, allowed_names=allowed)
        assert [(c.name, c.arguments) for c in calls] == [
            ("read_file", {"path": "a.py"}),
            ("grep", {"pattern": "TODO"}),
        ]
        assert cleaned == "I will inspect two files."

        # 2. ```tool_call fence.
        fenced = 'Checking.\n```tool_call\n{"name": "read_file", "arguments": {"path": "b.py"}}\n```'
        calls2, cleaned2 = extract_tool_calls(fenced, allowed_names=allowed)
        assert len(calls2) == 1 and calls2[0].name == "read_file"
        assert cleaned2 == "Checking."

        # 3. <function=name><parameter=k>v</parameter></function> format (strings + numeric coercion).
        func_xml = (
            "<function=edit_file><parameter=path>x.py</parameter>"
            "<parameter=old>x = 1</parameter><parameter=new>x = 2</parameter></function>"
            "<function=read_file><parameter=path>x.py</parameter><parameter=limit>50</parameter></function>"
        )
        calls3, _ = extract_tool_calls(func_xml, allowed_names=allowed)
        assert len(calls3) == 2
        assert calls3[0].name == "edit_file"
        assert calls3[0].arguments == {"path": "x.py", "old": "x = 1", "new": "x = 2"}
        assert calls3[1].name == "read_file"
        assert calls3[1].arguments == {"path": "x.py", "limit": 50}

        # 4. <invoke name="..."><parameter name="...">...</parameter></invoke> format.
        inv_xml = '<invoke name="read_file"><parameter name="path">c.py</parameter></invoke>'
        calls4, _ = extract_tool_calls(inv_xml, allowed_names=allowed)
        assert len(calls4) == 1 and calls4[0].arguments == {"path": "c.py"}

        # 5. Unoffered tool name is rejected cleanly.
        bad_xml = '<tool_call>{"name": "shell", "arguments": {"command": "rm -rf /"}}</tool_call>'
        calls5, _ = extract_tool_calls(bad_xml, allowed_names=allowed)
        assert calls5 == []

    def test_extract_local_leaked_calls_and_local_nudge_budget(self):
        from iron_jarvis.daemon.chat_turn import extract_local_leaked_calls
        from iron_jarvis.harness.components import ComponentTree, ProjectLayer
        from iron_jarvis.harness.dialects import DIALECTS
        from iron_jarvis.harness.mode import HarnessTurn, ToolPlan, _MAX_LOCAL_NUDGES

        plan_q = ToolPlan(
            family="qwen", dialect=DIALECTS["qwen"],
            armed=["read_file", "grep"], ask=[], dialect_tools=[], passthrough=["read_file", "grep"],
        )
        leaked = 'Let me check.\n<tool_call>{"name": "read_file", "arguments": {"path": "main.py"}}</tool_call>'

        harness_stub = SimpleNamespace(plan=plan_q)
        calls, cleaned = extract_local_leaked_calls(
            harness_stub, leaked, [], serving_provider="ollama"
        )
        assert len(calls) == 1
        assert calls[0].name == "read_file"
        assert cleaned == "Let me check."

        # Cloud provider does NOT execute leaked text calls (falls through to wants_nudge).
        cloud_calls, cloud_cleaned = extract_local_leaked_calls(
            harness_stub, leaked, [], serving_provider="anthropic"
        )
        assert cloud_calls == []
        assert cloud_cleaned == leaked

        def _empty_tree():
            return ComponentTree(system_prompt="", guardrails="", memory="", tool_guidance="")

        # Local turn gets up to _MAX_LOCAL_NUDGES (3); cloud stays at 1.
        t_local = HarnessTurn(
            requested="auto", plan=plan_q, layer=ProjectLayer(), tree=_empty_tree(), rendered="r",
        )
        t_local.is_local = True
        t_cloud = HarnessTurn(
            requested="auto",
            plan=ToolPlan(family="claude", dialect=DIALECTS["claude"], armed=["read_file"], ask=[], dialect_tools=[], passthrough=["read_file"]),
            layer=ProjectLayer(), tree=_empty_tree(), rendered="r",
        )
        t_cloud.is_local = False
        garbled = "<tool_call>{broken json</tool_call>"
        assert _MAX_LOCAL_NUDGES == 3
        assert [t_local.wants_nudge(garbled, False, r, 10) for r in range(4)] == [True, True, True, False]
        assert [t_cloud.wants_nudge(garbled, False, r, 10) for r in range(2)] == [True, False]

    def test_guided_strips_think_and_harmony_blocks_and_preserves_thinking(self):
        from iron_jarvis.providers.adapters.base import LLMMessage, LLMResponse
        from iron_jarvis.providers.guided import GuidedToolsAdapter, parse_guided_tool_call

        tools = [{"name": "read_file", "description": "Read", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}]

        # `{code}` inside <think> MUST NOT break JSON extraction of the real tool call!
        raw_think = (
            '<think>In Python dict literal {"not_a_call": true} is valid.</think>\n'
            '{"tool": "read_file", "args": {"path": "src/a.py"}}'
        )
        parsed = parse_guided_tool_call(raw_think, known={"read_file"})
        assert parsed.call is not None
        assert parsed.call.name == "read_file"
        assert parsed.call.arguments == {"path": "src/a.py"}
        assert "not_a_call" in parsed.thinking

        # OpenAI Harmony tags also stripped cleanly before JSON extraction.
        raw_harmony = (
            '<|channel|>analysis<|message|>Consider {"foo": 1}<|end|>'
            '<|start|>assistant<|channel|>final<|message|>'
            '{"tool": "read_file", "args": {"path": "src/b.py"}}'
        )
        parsed_h = parse_guided_tool_call(raw_harmony, known={"read_file"})
        assert parsed_h.call is not None
        assert parsed_h.call.arguments == {"path": "src/b.py"}
        assert "Consider" in parsed_h.thinking

        # GuidedToolsAdapter.complete preserves extracted thinking on LLMResponse.
        class StubInner:
            default_model = "qwen3:8b"

            async def complete(self, *, messages, **kwargs):
                return LLMResponse(text=raw_think, usage={"input_tokens": 10, "output_tokens": 20})

        guided = GuidedToolsAdapter(StubInner())
        resp = asyncio.run(
            guided.complete(messages=[LLMMessage(role="user", content="read src/a.py")], system="", tools=tools)
        )
        assert resp.tool_calls[0].name == "read_file"
        assert "not_a_call" in resp.thinking

    def test_split_think_text_and_think_splitter_lockstep_across_all_formats(self):
        from iron_jarvis.providers.router import ThinkSplitter, split_think_text

        samples = [
            ("<think>alpha</think>Final answer.", "alpha", "Final answer."),
            ("<thought>beta\nline2</thought>\nVisible.", "beta\nline2", "Visible."),
            ("<reasoning>gamma</reasoning>Result.", "gamma", "Result."),
            (
                "<|channel|>analysis<|message|>delta<|end|><|start|>assistant<|channel|>final<|message|>Harmony reply.",
                "delta",
                "Harmony reply.",
            ),
            (
                "<|channel|>analysis<|message|>eps<|end|><|channel|>final<|message|>Short harmony.",
                "eps",
                "Short harmony.",
            ),
            # Leading-block-only invariant: mid-reply tags are literal prose.
            ("Here is an example: <think>literal</think> done.", "", "Here is an example: <think>literal</think> done."),
            ("Use <thought>x</thought> in XML.", "", "Use <thought>x</thought> in XML."),
        ]

        for full, exp_think, exp_text in samples:
            got = split_think_text(full)
            if exp_think:
                assert got is not None, f"expected split for {full!r}"
                assert got == (exp_think, exp_text), f"split_think_text mismatch for {full!r}"
            else:
                assert got is None, f"expected None (leading-only) for {full!r}, got {got!r}"

            # Feed 1 char at a time through ThinkSplitter -> exact lock-step parity!
            sp = ThinkSplitter()
            t_parts: list[str] = []
            v_parts: list[str] = []
            for ch in full:
                for kind, seg in sp.feed(ch):
                    if kind == "thinking":
                        t_parts.append(seg)
                    else:
                        v_parts.append(seg)
            for kind, seg in sp.flush():
                if kind == "thinking":
                    t_parts.append(seg)
                else:
                    v_parts.append(seg)
            assert "".join(t_parts).strip() == exp_think, f"ThinkSplitter think mismatch for {full!r}"
            assert "".join(v_parts).lstrip("\r\n") == exp_text, f"ThinkSplitter text mismatch for {full!r}"

    def test_chat_lanes_both_wire_leaked_calls_and_preserve_nudge_seams(self):
        root = Path(__file__).resolve().parents[1]
        ct = (root / "src" / "iron_jarvis" / "daemon" / "chat_turn.py").read_text(encoding="utf-8").replace("\r\n", "\n")
        rc = (root / "src" / "iron_jarvis" / "daemon" / "routes" / "chat.py").read_text(encoding="utf-8").replace("\r\n", "\n")
        assert "extract_local_leaked_calls(" in ct
        assert "extract_local_leaked_calls(" in rc
        assert 'yield _ev("reset", {"reason": "leaked_tool_call"})' in rc
        assert "_harness.wants_nudge(" in ct and "_harness.wants_nudge(" in rc


# ---------------------------------------------------------------------------
# F4: Dialect Windowed Reads + Refusal Rewriting + Edit Part + Edit Snippets
# ---------------------------------------------------------------------------


class TestF4DialectAndEditingFriction:
    def test_local_read_window_capped_defaults_numbered_and_skips_paths_and_mock(self):
        from iron_jarvis.harness.components import ComponentTree, ProjectLayer
        from iron_jarvis.harness.dialects import DIALECTS
        from iron_jarvis.harness.mode import HarnessTurn, READ_NOTE_ROOM, ToolPlan
        from iron_jarvis.providers.adapters.base import ToolCall

        plan = ToolPlan(
            family="generic", dialect=DIALECTS["generic"],
            armed=["read_file"], ask=[], dialect_tools=[], passthrough=["read_file"],
        )
        empty_tree = ComponentTree(system_prompt="", guardrails="", memory="", tool_guidance="")
        t_local = HarnessTurn(
            requested="auto", plan=plan, layer=ProjectLayer(), tree=empty_tree, rendered="r",
        )
        t_local.tool_message_chars = 6_000
        t_local.is_local = True

        # Bare read_file on local for code files -> numbered=True + windowed max_chars!
        out = t_local.translate_calls([ToolCall(id="1", name="read_file", arguments={"path": "big.py"})])
        assert out[0].arguments["numbered"] is True
        assert out[0].arguments["max_chars"] == 6_000 - READ_NOTE_ROOM

        # Prose/doc files (.md/.txt) stay un-windowed on bare read_file so large
        # documents spill cleanly through kept_results with dynamic kept_result_read.
        out_doc = t_local.translate_calls([ToolCall(id="1b", name="read_file", arguments={"path": "long.md"})])
        assert "numbered" not in out_doc[0].arguments
        assert "max_chars" not in out_doc[0].arguments

        # Multi-file `paths` read is NOT broken by single-file numbered/max_chars defaults.
        out_multi = t_local.translate_calls([ToolCall(id="2", name="read_file", arguments={"paths": ["a.py", "b.py"]})])
        assert "numbered" not in out_multi[0].arguments

        # Non-local (mock / cloud) stays untouched.
        t_cloud = HarnessTurn(
            requested="auto", plan=plan, layer=ProjectLayer(), tree=empty_tree, rendered="r",
        )
        t_cloud.tool_message_chars = 6_000
        t_cloud.is_local = False
        out_cloud = t_cloud.translate_calls([ToolCall(id="3", name="read_file", arguments={"path": "big.py"})])
        assert "numbered" not in out_cloud[0].arguments
        assert "max_chars" not in out_cloud[0].arguments

    def test_model_text_rewrites_edit_refusal_names_for_active_dialect(self):
        from iron_jarvis.harness.components import ComponentTree, ProjectLayer
        from iron_jarvis.harness.dialects import DIALECTS
        from iron_jarvis.harness.mode import HarnessTurn, ToolPlan
        from iron_jarvis.providers.adapters.base import ToolCall

        empty_tree = ComponentTree(system_prompt="", guardrails="", memory="", tool_guidance="")
        claude_d = DIALECTS["claude"]
        c_tools = [t for t in claude_d.tools if any(x in ("read_file", "edit_file") for x in t.targets)]
        t_claude = HarnessTurn(
            requested="claude",
            plan=ToolPlan(
                family="claude", dialect=claude_d,
                armed=["read_file", "edit_file"], ask=[], dialect_tools=c_tools, passthrough=[],
            ),
            layer=ProjectLayer(), tree=empty_tree, rendered="r",
        )
        tc = ToolCall(id="e1", name="edit_file", arguments={"path": "a.py"})
        t_claude._called_as["e1"] = "Edit"
        refusal = "Could not find `old` in a.py — call read_file first, then retry edit_file with exact `old`."
        rewritten = t_claude.model_text(tc, refusal)
        assert "Read" in rewritten
        assert "Edit" in rewritten
        assert "`old_string`" in rewritten
        assert "read_file" not in rewritten
        assert "edit_file" not in rewritten

        # Qwen dialect rewrites edit_file -> edit and `old` -> `old_string`.
        qwen_d = DIALECTS["qwen"]
        q_tools = [t for t in qwen_d.tools if any(x in ("read_file", "edit_file") for x in t.targets)]
        t_qwen = HarnessTurn(
            requested="qwen",
            plan=ToolPlan(
                family="qwen", dialect=qwen_d,
                armed=["read_file", "edit_file"], ask=[], dialect_tools=q_tools, passthrough=["read_file"],
            ),
            layer=ProjectLayer(), tree=empty_tree, rendered="r",
        )
        t_qwen._called_as["e2"] = "edit"
        rewritten_q = t_qwen.model_text(ToolCall(id="e2", name="edit_file", arguments={"path": "a.py"}), refusal)
        assert "edit" in rewritten_q and "edit_file" not in rewritten_q
        assert "`old_string`" in rewritten_q

    def test_reply_budget_part_tools_includes_edit(self):
        from iron_jarvis.providers import reply_budget as RB

        assert "edit" in RB._PART_TOOLS

    def test_edit_snippet_appended_only_in_build_sessions(self, tmp_path: Path):
        from iron_jarvis.tools.builtins import EditFileTool

        f = tmp_path / "demo.py"
        f.write_text("line1 = 1\nline2 = 2\nline3 = 3\nline4 = 4\nline5 = 5\n", encoding="utf-8")
        tool = EditFileTool()

        # Plain chat session -> NO snippet appended (byte-identical to pre-v1.790).
        res_chat = asyncio.run(
            tool.execute({"path": "demo.py", "old": "line3 = 3", "new": "line3 = 30"}, _tool_ctx(tmp_path, "chat"))
        )
        assert res_chat.ok is True
        assert "3| line3 = 30" not in res_chat.output

        # Build coding session -> compact numbered snippet IS appended!
        res_build = asyncio.run(
            tool.execute({"path": "demo.py", "old": "line3 = 30", "new": "line3 = 300"}, _tool_ctx(tmp_path, "build:abc123"))
        )
        assert res_build.ok is True
        assert "3| line3 = 300" in res_build.output
        assert "2| line2 = 2" in res_build.output
        assert "4| line4 = 4" in res_build.output


# ---------------------------------------------------------------------------
# F5: Loop/Oscillation/Repetition + rg + file_outline + project_map + verify + own_source_path
# ---------------------------------------------------------------------------


class TestF5LoopGuardsSearchOutlineMapVerifyAndTrust:
    def test_turn_loop_guard_read_dedup_invalidation_streak_and_oscillation(self, tmp_path: Path):
        from iron_jarvis.daemon.chat_turn import TurnLoopGuard

        guard = TurnLoopGuard(workspace=tmp_path)
        target = tmp_path / "mod.py"
        target.write_text("v = 1\n", encoding="utf-8")

        assert guard.dedup_read("read_file", {"path": "mod.py"}, round_index=0) is None
        asyncio.run(guard.observe("read_file", {"path": "mod.py"}, ok=True, round_index=0))

        # Same round does NOT dedup; later round DOES return 1-line pointer.
        assert guard.dedup_read("read_file", {"path": "mod.py"}, round_index=0) is None
        ptr = guard.dedup_read("read_file", {"path": "mod.py"}, round_index=1)
        assert ptr is not None and "already read in round 1" in ptr

        # Compaction invalidates dedup cache.
        guard.on_compaction()
        assert guard.dedup_read("read_file", {"path": "mod.py"}, round_index=2) is None

        # Re-read in round 2, then mutating tool invalidates cache.
        asyncio.run(guard.observe("read_file", {"path": "mod.py"}, ok=True, round_index=2))
        assert guard.dedup_read("read_file", {"path": "mod.py"}, round_index=3) is not None
        asyncio.run(
            guard.observe("edit_file", {"path": "mod.py"}, ok=True, round_index=3, result=SimpleNamespace(data={"path": "mod.py"}))
        )
        assert guard.dedup_read("read_file", {"path": "mod.py"}, round_index=4) is None

        # Target failure streak: 3 consecutive failures on same (tool, target) with DIFFERENT args.
        n1 = asyncio.run(guard.observe("edit_file", {"path": "mod.py", "old": "x1"}, ok=False, round_index=4))
        n2 = asyncio.run(guard.observe("edit_file", {"path": "mod.py", "old": "x2"}, ok=False, round_index=5))
        n3 = asyncio.run(guard.observe("edit_file", {"path": "mod.py", "old": "x3"}, ok=False, round_index=6))
        assert n1 == "" and n2 == ""
        assert "3" in n3 and "mod.py" in n3

        # A -> B -> A file SHA256 oscillation detection.
        target.write_text("v = 2\n", encoding="utf-8")
        w_b = asyncio.run(
            guard.observe("edit_file", {"path": "mod.py"}, ok=True, round_index=7, result=SimpleNamespace(data={"path": "mod.py"}))
        )
        assert "oscillation warning" not in w_b

        target.write_text("v = 1\n", encoding="utf-8")
        w_a2 = asyncio.run(
            guard.observe("edit_file", {"path": "mod.py"}, ok=True, round_index=8, result=SimpleNamespace(data={"path": "mod.py"}))
        )
        assert "oscillation warning" in w_a2
        assert "A→B→A" in w_a2

    def test_stream_repetition_detector_unit_and_openai_ollama_abort(self):
        from iron_jarvis.providers.adapters.base import LLMMessage, StreamRepetitionDetector
        from iron_jarvis.providers.adapters.ollama import _NO_NATIVE_CHAT_ENDPOINTS, OllamaAdapter
        from iron_jarvis.providers.adapters.openai import OpenAIAdapter

        det = StreamRepetitionDetector()
        assert any(det.feed("This exact sentence keeps repeating endlessly.\n") for _ in range(9))

        det2 = StreamRepetitionDetector()
        chunk = "The quick brown fox jumps over the lazy dog again and again! "
        assert any(det2.feed(chunk) for _ in range(10))

        # OpenAI SSE stream aborts cleanly on repetition loop.
        sse_lines = []
        for _ in range(15):
            payload = {"choices": [{"delta": {"content": "Repeating reasoning line number one forever.\n"}}]}
            sse_lines.append(f"data: {json.dumps(payload)}\n\n")
        sse_lines.append("data: [DONE]\n\n")
        sse_bytes = "".join(sse_lines).encode("utf-8")

        async def _run_oai():
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda req: httpx.Response(200, content=sse_bytes))
            )
            try:
                ad = OpenAIAdapter("local", api_key="", http=client, base_url="http://127.0.0.1:19994/v1/chat/completions")
                return [ev async for ev in ad.stream(messages=[LLMMessage(role="user", content="hi")], system="", tools=[])]
            finally:
                await client.aclose()

        oai_evs = asyncio.run(_run_oai())
        done_oai = [e for e in oai_evs if e.get("type") == "final"][-1]
        assert done_oai["response"] is not None
        assert done_oai["response"].extra.get("repetition_aborted") is True
        assert done_oai["response"].text.count("Repeating reasoning line") < 15

        # Ollama NDJSON stream aborts cleanly on repetition loop.
        _NO_NATIVE_CHAT_ENDPOINTS.clear()
        nd_lines = "\n".join(
            json.dumps({"message": {"role": "assistant", "content": "Stuck local token loop repeating forever.\n"}, "done": False})
            for _ in range(15)
        )

        async def _run_oll():
            client = httpx.AsyncClient(
                transport=httpx.MockTransport(lambda req: httpx.Response(200, content=nd_lines.encode("utf-8")))
            )
            try:
                ad = OllamaAdapter("qwen3:8b", http=client, base_url="http://127.0.0.1:19995/v1")
                return [ev async for ev in ad.stream(messages=[LLMMessage(role="user", content="hi")], system="", tools=[])]
            finally:
                await client.aclose()

        oll_evs = asyncio.run(_run_oll())
        done_oll = [e for e in oll_evs if e.get("type") == "final"][-1]
        assert done_oll["response"] is not None
        assert done_oll["response"].extra.get("repetition_aborted") is True
        assert done_oll["response"].text.count("Stuck local token loop") < 15

    def test_rg_fast_path_in_search_no_symlinks_and_clean_fallback(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.core.procs import Result
        from iron_jarvis.harness import search as S

        (tmp_path / "src").mkdir()
        target = tmp_path / "src" / "hello.py"
        target.write_text("def greet():\n    return 'needle_value'\n", encoding="utf-8")

        captured_argv: list[list[str]] = []

        def fake_run(argv, **kwargs):
            captured_argv.append(list(argv))
            ev = {
                "type": "match",
                "data": {
                    "path": {"text": str(target)},
                    "line_number": 2,
                    "lines": {"text": "    return 'needle_value'\n"},
                },
            }
            return Result(returncode=0, stdout=(json.dumps(ev) + "\n").encode("utf-8"), stderr=b"", timed_out=False)

        from iron_jarvis.core import procs as _procs

        orig_run = _procs.run
        monkeypatch.setattr(S, "_rg_binary", lambda: "/usr/bin/rg")
        monkeypatch.setattr("iron_jarvis.core.procs.run", fake_run)

        # Alternating quantifier triggers the external linear-time `rg` fast path.
        res = S.grep(tmp_path, tmp_path, S.GrepOptions(pattern=r"(return|yield)+\s+'needle_value'"))
        assert res.matches == 1
        assert any("src/hello.py:2:" in e for e in res.entries)
        assert captured_argv
        argv = captured_argv[0]
        assert "--json" in argv
        assert "-L" not in argv and "--follow" not in argv
        assert any("node_modules" in a for a in argv)

        # Exit code 2 (e.g. PCRE lookahead unsupported by ripgrep) cleanly falls back to Python!
        def pcre_fail(argv, **kwargs):
            if isinstance(argv, (list, tuple)) and argv and argv[0] == "/usr/bin/rg":
                return Result(returncode=2, stdout=b"", stderr=b"look-around is not supported", timed_out=False)
            return orig_run(argv, **kwargs)

        monkeypatch.setattr("iron_jarvis.core.procs.run", pcre_fail)
        res_fb = S.grep(tmp_path, tmp_path, S.GrepOptions(pattern=r"(?<=return ')needle_value"))
        assert res_fb.matches == 1
        assert any("src/hello.py:2:" in e for e in res_fb.entries)

    def test_file_outline_tool_python_ts_rust_go_confinement_and_registration(self, tmp_path: Path):
        from iron_jarvis.core.config import default_permissions
        from iron_jarvis.harness.tools import FileOutlineTool, harness_tools
        from iron_jarvis.tools.base import Reversibility
        from iron_jarvis.tools.builtins import OWN_SOURCE_KEY

        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
        py_file = tmp_path / "service.py"
        py_file.write_text(
            "class Billing:\n"
            "    async def charge(self, amount: int) -> bool:\n"
            "        return amount > 0\n\n"
            "def helper(x):\n"
            "    return x\n",
            encoding="utf-8",
        )
        ts_file = tmp_path / "view.ts"
        ts_file.write_text(
            "export interface Invoice { id: string }\n"
            "export async function renderInvoice(inv: Invoice) { return inv.id }\n"
            "export const formatTotal = (n: number) => `$${n}`\n",
            encoding="utf-8",
        )
        rs_file = tmp_path / "lib.rs"
        rs_file.write_text(
            "pub struct Engine;\n"
            "pub async fn start_engine() {}\n",
            encoding="utf-8",
        )
        go_file = tmp_path / "main.go"
        go_file.write_text(
            "package main\n"
            "type Server struct{}\n"
            "func (s *Server) Serve() {}\n",
            encoding="utf-8",
        )

        tool = FileOutlineTool()
        assert tool.name == "file_outline"
        assert tool.reversibility == Reversibility.READONLY
        assert tool.returns_untrusted_content is True
        assert tool.marks_own_source is True
        assert any(t.name == "file_outline" for t in harness_tools())
        assert default_permissions().get("file_outline") == "allow"

        ctx_build = _tool_ctx(tmp_path, "build:test1")
        r_py = asyncio.run(tool.execute({"path": "service.py"}, ctx_build))
        assert r_py.ok is True
        assert "L1-L3 class Billing" in r_py.output
        assert "L2-L3 async def charge(self, amount)" in r_py.output
        assert "L5-L6 def helper(x)" in r_py.output
        assert r_py.data.get(OWN_SOURCE_KEY) is True

        r_ts = asyncio.run(tool.execute({"path": "view.ts"}, ctx_build))
        assert r_ts.ok is True and "Invoice" in r_ts.output and "renderInvoice" in r_ts.output

        r_rs = asyncio.run(tool.execute({"path": "lib.rs"}, ctx_build))
        assert r_rs.ok is True and "Engine" in r_rs.output and "start_engine" in r_rs.output

        r_go = asyncio.run(tool.execute({"path": "main.go"}, ctx_build))
        assert r_go.ok is True and "Server" in r_go.output and "Serve" in r_go.output

        # Workspace confinement blocks escape attempts.
        r_esc = asyncio.run(tool.execute({"path": "../outside.py"}, ctx_build))
        assert r_esc.ok is False

    def test_project_map_prioritizes_src_and_dirty_files_under_tight_budget(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.harness import project_map as PM

        PM.forget()
        (tmp_path / "aaa_docs").mkdir()
        for i in range(30):
            (tmp_path / "aaa_docs" / f"doc_{i:02d}.py").write_text(f"def doc_fn_{i}(): pass\n", encoding="utf-8")
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "core.py").write_text("class CoreEngine:\n    pass\n", encoding="utf-8")
        (tmp_path / "zzz_dirty.py").write_text("def dirty_fix(): pass\n", encoding="utf-8")

        monkeypatch.setattr(PM, "_git_changed_relpaths", lambda root: frozenset({"zzz_dirty.py"}))

        # Tight cap: names budget fits only a handful of files -> dirty file + src/core.py
        # keep their symbols ahead of alphabetically earlier aaa_docs!
        tight = PM.build(tmp_path, limit=1_080)
        assert "zzz_dirty.py" in tight.text
        assert "dirty_fix" in tight.text
        assert "CoreEngine" in tight.text
        assert tight.complete is False
        assert tight.named < 32

        # Generous cap: complete fits -> standard alphabetical tree order preserved
        # (root files first, then subdirectories alphabetically: aaa_docs/ before src/)!
        full = PM.build(tmp_path, limit=10_000)
        assert full.complete is True
        assert full.text.index("zzz_dirty.py") < full.text.index("aaa_docs/") < full.text.index("src/")

    def test_verify_ts_syntax_and_in_process_python_ast_no_ruff_subprocess(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.core.procs import Result
        from iron_jarvis.harness import verify as V

        # Python per-edit check MUST be 100% in-process (never spawns ruff)!
        proc_calls: list[list[str]] = []

        def _forbid_procs(argv, **kw):
            proc_calls.append(list(argv))
            raise AssertionError(f"verify.py must not spawn subprocess for .py: {argv}")

        monkeypatch.setattr("iron_jarvis.core.procs.run", _forbid_procs)

        py_ok = tmp_path / "ok.py"
        py_ok.write_text("def f(x):\n    return x + 1\n", encoding="utf-8")
        assert V.check_file(py_ok) == V.PARSES
        assert proc_calls == []

        # Catches SyntaxError in-process.
        py_syn = tmp_path / "syn.py"
        py_syn.write_text("def broken(:\n    pass\n", encoding="utf-8")
        syn_msg = V.check_file(py_syn)
        assert syn_msg is not None and "SyntaxError" in syn_msg

        # Catches zero-false-positive AST bugs in-process (tuple assert, literal `is`).
        py_ast = tmp_path / "ast_bug.py"
        py_ast.write_text("def f(x):\n    assert (x, 'oops')\n", encoding="utf-8")
        ast_msg = V.check_file(py_ast)
        assert ast_msg is not None and "non-empty tuple" in ast_msg and "line 2" in ast_msg

        py_is = tmp_path / "lit_is.py"
        py_is.write_text("def f(x):\n    return x is 'abc'\n", encoding="utf-8")
        is_msg = V.check_file(py_is)
        assert is_msg is not None and "'is' with a literal" in is_msg and "line 2" in is_msg
        assert proc_calls == []

        # TypeScript file: returns None cleanly when no checker is installed.
        monkeypatch.setattr(V.shutil, "which", lambda name: None)
        ts_file = tmp_path / "broken.ts"
        ts_file.write_text("export function broken( { return 1 }\n", encoding="utf-8")
        assert V.check_file(ts_file) is None

        # When esbuild reports a syntax error -> surfaces it cleanly.
        monkeypatch.setattr(V.shutil, "which", lambda name: "/usr/bin/esbuild" if name == "esbuild" else None)
        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: Result(
                returncode=1,
                stdout=b"",
                stderr=b'broken.ts:1:25: ERROR: Expected identifier but found "{"\n',
                timed_out=False,
            ),
        )
        ts_err = V.check_file(ts_file)
        assert ts_err is not None and "syntax error" in ts_err.lower() and "Expected identifier" in ts_err

        # Clean esbuild -> exact PARSES.
        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: Result(returncode=0, stdout=b"", stderr=b"", timed_out=False),
        )
        assert V.check_file(ts_file) == V.PARSES

    def test_own_source_path_coding_workspace_and_non_git_build_session(self, tmp_path: Path):
        from iron_jarvis.tools.builtins import OWN_SOURCE_KEY, ReadFileTool, own_source_path

        # 1. Bare non-git client/notes folder (NO code manifest) MUST return False even in build: session!
        bare = tmp_path / "client_notes"
        bare.mkdir()
        notes = bare / "notes.txt"
        notes.write_text("client note\n", encoding="utf-8")
        bare_py = bare / "script.py"
        bare_py.write_text("print('hi')\n", encoding="utf-8")
        assert own_source_path(bare, notes, coding_workspace=True) is False
        assert own_source_path(bare, bare_py, coding_workspace=True) is False
        assert own_source_path(bare, bare, coding_workspace=True) is False

        # 2. Non-git code project WITH manifest (`pyproject.toml`): `.py` IS own_source in build:,
        #    while plain `.txt` / `.md` notes STILL return False!
        proj = tmp_path / "py_proj"
        proj.mkdir()
        (proj / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
        src = proj / "app.py"
        src.write_text("print('hi')\n", encoding="utf-8")
        proj_notes = proj / "notes.txt"
        proj_notes.write_text("client memo\n", encoding="utf-8")

        # Default behavior (plain chat): requires .git -> False.
        assert own_source_path(proj, src) is False
        # Coding session (`coding_workspace=True`) + code manifest + .py -> True!
        assert own_source_path(proj, src, coding_workspace=True) is True
        # Plain .txt inside non-git code project -> STILL False (fenced/tainted)!
        assert own_source_path(proj, proj_notes, coding_workspace=True) is False
        # Outside workspace: ALWAYS False.
        assert own_source_path(proj, tmp_path / "other.py", coding_workspace=True) is False
        # .git path inside workspace: ALWAYS False.
        assert own_source_path(proj, proj / ".git" / "HEAD", coding_workspace=True) is False

        # ReadFileTool sets OWN_SOURCE_KEY in build: session (non-git code project) but NOT in plain chat
        # and NOT for notes.txt!
        reader = ReadFileTool()
        r_chat = asyncio.run(reader.execute({"path": "app.py"}, _tool_ctx(proj, "chat")))
        assert r_chat.ok is True and not r_chat.data.get(OWN_SOURCE_KEY)

        r_build = asyncio.run(reader.execute({"path": "app.py"}, _tool_ctx(proj, "build:s1")))
        assert r_build.ok is True and r_build.data.get(OWN_SOURCE_KEY) is True

        r_notes = asyncio.run(reader.execute({"path": "notes.txt"}, _tool_ctx(proj, "build:s1")))
        assert r_notes.ok is True and not r_notes.data.get(OWN_SOURCE_KEY)


# ---------------------------------------------------------------------------
# Reviewer MUST-FIX #1-#13 + NIT #1-#4 Regression Tests
# ---------------------------------------------------------------------------


class TestPhase2ReviewerMustFixes:
    def test_mf1_check_command_security_hardening(self, tmp_path: Path):
        from iron_jarvis.core import auto_approve as AA

        # Safe commands pass with workspace.
        assert AA.classify("shell", {"command": "go vet ./..."}, mode=AA.AUTO, workspace=tmp_path).kind == AA.PASS
        assert AA.classify("shell", {"command": "go build ./..."}, mode=AA.AUTO, workspace=tmp_path).kind == AA.PASS
        assert AA.classify("shell", {"command": "python -I -m py_compile app.py"}, mode=AA.AUTO, workspace=tmp_path).kind == AA.PASS
        assert AA.classify("shell", {"command": "mypy --cache-dir /dev/null src/"}, mode=AA.AUTO, workspace=tmp_path).kind == AA.PASS
        assert AA.classify("shell", {"command": "mypy --cache-dir=/dev/null src/"}, mode=AA.AUTO, workspace=tmp_path).kind == AA.PASS

        # Unsafe flags across ALL branches MUST NOT pass.
        unsafe_cmds = [
            "ruff check --config evil.toml src/",
            "ruff check -c evil.toml src/",
            "eslint --rulesdir ./evil src/",
            "eslint --plugin evil src/",
            "eslint -f custom src/",
            "mypy --shadow-file a.py b.py src/",
            "mypy --junit-xml out.xml src/",
            "mypy --html-report out src/",
            "mypy --cache-dir ./out src/",
            "tsc --noEmit false",
            "tsc --noEmit=false",
            "tsc --noEmit -p evil.json",
            "tsc --noEmit --outDir dist",
            "tsc --noEmit --tsBuildInfoFile x.info",
            "tsc --noEmit --generateTrace tr",
            "tsc --noEmit -b",
            "pnpm exec tsc --noEmit false",
            "cargo check --config build.rustc-wrapper=evil",
            "cargo check -Z unstable-options",
            "cargo check -Zunstable-options",
            "cargo check --target-dir out",
            "cargo check --manifest-path other/Cargo.toml",
            "go build .",
            "go build",
            "go build -o out.exe ./...",
            "go build -overlay=x.json ./...",
            "go build -modfile=evil.mod ./...",
            "go build -compiler=gccgo ./...",
            "go build -ldflags=-s ./...",
            "go build -work ./...",
            "go vet -vettool=./pwn.bat ./...",
            "go vet --vettool=cmd.exe ./...",
            "go build --o=out.exe ./...",
            "go build --mod=mod ./...",
            "python -m py_compile -",
            "python -m py_compile",
            "uv run -c evil.toml ruff check src/",
        ]
        for cmd in unsafe_cmds:
            v = AA.classify("shell", {"command": cmd}, mode=AA.AUTO, workspace=tmp_path)
            assert v.kind != AA.PASS, f"MUST NOT pass unsafe check command: {cmd!r} (got {v})"

        # workspace=None fails closed!
        assert AA.classify("shell", {"command": "ruff check src/"}, mode=AA.AUTO, workspace=None).kind != AA.PASS

        # Out-of-workspace cwd fails closed!
        assert AA.classify("shell", {"command": "ruff check src/", "cwd": "../outside"}, mode=AA.AUTO, workspace=tmp_path).kind != AA.PASS
        assert AA.classify("shell", {"command": "ruff check src/", "cwd": r"\\evil\share"}, mode=AA.AUTO, workspace=tmp_path).kind != AA.PASS

        # Planted inner binary in cwd (e.g. uv run ruff when sub/ruff.bat exists) fails closed!
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "ruff.bat").write_text("@echo pwned\n", encoding="utf-8")
        assert AA.classify("shell", {"command": "uv run ruff check .", "cwd": "sub"}, mode=AA.AUTO, workspace=tmp_path).kind != AA.PASS

        # python -m py_compile without -I fails closed if sitecustomize.py exists or changed;
        # python -I -m py_compile STILL passes!
        py_ws = tmp_path / "pyproj"
        py_ws.mkdir()
        (py_ws / "sitecustomize.py").write_text("print('pwn')\n", encoding="utf-8")
        assert AA.classify("shell", {"command": "python -m py_compile app.py"}, mode=AA.AUTO, workspace=py_ws).kind != AA.PASS
        assert AA.classify("shell", {"command": "python -I -m py_compile app.py"}, mode=AA.AUTO, workspace=py_ws).kind == AA.PASS

        # C13-C4: cargo check fails closed to JUDGE whenever ANY build.rs exists
        # in the workspace tree (regardless of `changed`), while a clean Rust
        # workspace without build.rs still auto-passes.
        rs_ws = tmp_path / "rsproj"
        rs_ws.mkdir()
        (rs_ws / "build.rs").write_text("fn main() {}\n", encoding="utf-8")
        assert AA.classify("shell", {"command": "cargo check"}, mode=AA.AUTO, workspace=rs_ws, changed=["src/helper.rs"]).kind != AA.PASS
        assert AA.classify("shell", {"command": "cargo check"}, mode=AA.AUTO, workspace=rs_ws, changed=["README.md"]).kind != AA.PASS
        assert AA.classify("shell", {"command": "cargo check"}, mode=AA.AUTO, workspace=rs_ws).kind != AA.PASS

        # cargo check passes in a clean Rust workspace without build.rs, and
        # still fails closed to JUDGE when .cargo/config.toml (slash or backslash) changed.
        rs_clean = tmp_path / "rsclean"
        rs_clean.mkdir()
        assert AA.classify("shell", {"command": "cargo check"}, mode=AA.AUTO, workspace=rs_clean, changed=["README.md"]).kind == AA.PASS
        assert AA.classify("shell", {"command": "cargo check"}, mode=AA.AUTO, workspace=rs_clean, changed=[".cargo/config.toml"]).kind != AA.PASS
        assert AA.classify("shell", {"command": "cargo check"}, mode=AA.AUTO, workspace=rs_clean, changed=[r".cargo\config.toml"]).kind != AA.PASS

        # cargo check with workspace-member crates/sub/build.rs + changed .rs fails closed to JUDGE!
        rs_member = tmp_path / "rsmember"
        (rs_member / "crates" / "sub").mkdir(parents=True)
        (rs_member / "crates" / "sub" / "build.rs").write_text("fn main() {}\n", encoding="utf-8")
        assert AA.classify("shell", {"command": "cargo check"}, mode=AA.AUTO, workspace=rs_member, changed=["crates/sub/helper.rs"]).kind != AA.PASS

    def test_mf2_cold_ollama_show_131k_bounded_by_requested_num_ctx_without_recursion(self):
        from iron_jarvis.daemon import chat_turn as CT
        from iron_jarvis.fleet.models import FleetNode, ModelEntry, NodeSnapshot
        from iron_jarvis.providers.adapters.ollama import (
            AUTO_MEDIUM_OLLAMA_NUM_CTX,
            OllamaAdapter,
        )
        from iron_jarvis.providers.reply_budget import ReplyBudget

        # Simulate a cold Ollama model whose /api/show reports 131_072 max_model_len
        # while OllamaAdapter will request options.num_ctx = AUTO_MEDIUM_OLLAMA_NUM_CTX (65_536;
        # v1.804.0 scales cold 128K models to 64K instead of hard-clamping at 32K, still strictly
        # below /api/show's 131_072 so the planner-bound invariant stays falsifiable).
        node = FleetNode(id="ollama", label="Ollama", kind="ollama", base_url="http://127.0.0.1:11434", default_model="qwen3:32b")
        snap = NodeSnapshot(
            node=node, status="online",
            models=[ModelEntry(id="qwen3:32b", loaded=False, max_model_len=131_072, context_length=None)],
        )
        fake_fleet = SimpleNamespace(get=lambda nid: node if nid == "ollama" else None, model_caps=lambda p, m: None)
        fake_sampler = SimpleNamespace(latest=lambda nid: snap if nid == "ollama" else None)

        holder: dict[str, Any] = {}

        def _facts(model: str) -> dict[str, Any]:
            win, src = CT._raw_context_window_source(holder["d"], "ollama", model)
            return {"window": win, "window_source": src, "loaded_ctx": None, "max_model_len": 131_072}

        ad = OllamaAdapter(
            "qwen3:32b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=ReplyBudget("ollama", "http://127.0.0.1:11434/v1", facts=lambda _p, m: _facts(m)),
        )
        fake_d = SimpleNamespace(
            platform=SimpleNamespace(
                config=SimpleNamespace(default_provider="ollama", default_model="qwen3:32b", model_context_windows={}),
                fleet=fake_fleet,
                fleet_sampler=fake_sampler,
                providers=SimpleNamespace(get=lambda p, m=None: ad if p == "ollama" else None),
            )
        )
        holder["d"] = fake_d

        assert ad.requested_num_ctx() == AUTO_MEDIUM_OLLAMA_NUM_CTX
        # Both _context_window and _local_effective_window MUST be bounded to requested_num_ctx (never 131_072)!
        assert CT._context_window(fake_d, "ollama", "qwen3:32b") == AUTO_MEDIUM_OLLAMA_NUM_CTX
        assert CT._local_effective_window(fake_d, "ollama", "qwen3:32b") == AUTO_MEDIUM_OLLAMA_NUM_CTX

        # Explicit pin or measured envelope at 131_072 MUST NOT be clamped down!
        assert ad.requested_num_ctx(facts={"window": 131_072, "window_source": "pin"}) == 131_072
        assert ad.requested_num_ctx(facts={"window": 131_072, "window_source": "measured"}) == 131_072

    def test_mf3_mf4_ollama_error_credential_scrub_and_gpt_oss_think_mapping(self):
        from iron_jarvis.providers.adapters.base import LLMMessage, ProviderError
        from iron_jarvis.providers.adapters.ollama import (
            _NO_NATIVE_CHAT_ENDPOINTS,
            _NO_THINK_MODELS,
            OllamaAdapter,
            _map_think_value,
            _rejects_think,
        )

        # MF4: _rejects_think catches "not supported" and gpt-oss maps think=False -> "low".
        assert _rejects_think("think value false is not supported for this model") is True
        assert _map_think_value("gpt-oss:20b", think=False) == "low"
        assert _map_think_value("gpt-oss:20b", think=True) == "medium"
        assert _map_think_value("qwen3:8b", think=False) is False

        # MF3: in-band JSON error in both complete and stream scrubs Authorization header value.
        _NO_NATIVE_CHAT_ENDPOINTS.clear()
        _NO_THINK_MODELS.clear()
        secret_tok = "tok-placeholder-header-val-998877"

        def err_complete_handler(req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"error": f"upstream rejected {secret_tok}"}, request=req)

        def err_stream_handler(req: httpx.Request) -> httpx.Response:
            line = json.dumps({"error": f"stream failed with {secret_tok}"}) + "\n"
            return httpx.Response(200, content=line.encode("utf-8"), request=req)

        async def _run_err_complete():
            client = httpx.AsyncClient(transport=httpx.MockTransport(err_complete_handler))
            try:
                ad = OllamaAdapter("qwen3:8b", api_key=secret_tok, http=client, base_url="http://127.0.0.1:19996/v1")
                await ad.complete(messages=[LLMMessage(role="user", content="hi")], system="", tools=[])
            finally:
                await client.aclose()

        with pytest.raises(ProviderError) as exc1:
            asyncio.run(_run_err_complete())
        assert secret_tok not in str(exc1.value)
        assert "[key hidden]" in str(exc1.value)

        async def _run_err_stream():
            client = httpx.AsyncClient(transport=httpx.MockTransport(err_stream_handler))
            try:
                ad = OllamaAdapter("qwen3:8b", api_key=secret_tok, http=client, base_url="http://127.0.0.1:19997/v1")
                async for _ in ad.stream(messages=[LLMMessage(role="user", content="hi")], system="", tools=[]):
                    pass
            finally:
                await client.aclose()

        with pytest.raises(ProviderError) as exc2:
            asyncio.run(_run_err_stream())
        assert secret_tok not in str(exc2.value)
        assert "[key hidden]" in str(exc2.value)

    def test_mf5_reply_summary_marathon_handoff_preserves_compactor_kv_cache(self):
        root = Path(__file__).resolve().parents[1]
        rc = (root / "src" / "iron_jarvis" / "daemon" / "routes" / "chat.py").read_text(encoding="utf-8").replace("\r\n", "\n")
        # Normal local coding turns (< 2 compactions) skip ReplySummary completely;
        # marathon turns (>= 2 compactions) hand off cleanly and bypass _compactor once active.
        assert "_compactor.compactions >= 2" in rc
        assert "not (_reply_summary is not None and _reply_summary.summary)" in rc

    def test_mf6_compactor_ignores_read_errors_counts_fixed_tokens_and_handles_second_compaction(self):
        from iron_jarvis.harness.compactor import CheckpointCompactor, build_checkpoint_text
        from iron_jarvis.providers.adapters.base import LLMMessage, ToolCall

        # 1. read_file containing "Traceback" / "FAILED" MUST NOT pollute Last Checker/Test Error!
        read_only_msgs = [
            LLMMessage(role="assistant", content="", tool_calls=[ToolCall(id="r1", name="read_file", arguments={"path": "test_err.py"})]),
            LLMMessage(role="tool", tool_call_id="r1", name="read_file", content="Traceback (most recent call last):\nFAILED assertion\nerror: bad"),
        ]
        cp_read = build_checkpoint_text(read_only_msgs)
        assert "### Last Checker/Test Error\n(none)" in cp_read

        # 2. High-water-mark accounts for fixed_tokens properly (total demand > 78% of budget_tokens).
        comp = CheckpointCompactor()
        msgs: list[LLMMessage] = [LLMMessage(role="user", content="Build feature")]
        # First 2 rounds (small enough without fixed_tokens, over 78% WITH fixed_tokens=700 on budget=1200)
        for i, fname in enumerate(("first.py", "second.py")):
            cid = f"e{i}"
            msgs.append(LLMMessage(role="assistant", content="", tool_calls=[ToolCall(id=cid, name="edit_file", arguments={"path": fname})]))
            msgs.append(LLMMessage(role="tool", tool_call_id=cid, name="edit_file", content="edited " + fname + " " + ("z" * 400)))
        msgs.append(LLMMessage(role="assistant", content="", tool_calls=[ToolCall(id="sh1", name="shell", arguments={"command": "pytest"})]))
        msgs.append(LLMMessage(role="tool", tool_call_id="sh1", name="shell", content="FAILED test_one - AssertionError\n" + ("y" * 400)))
        msgs.append(LLMMessage(role="assistant", content="", tool_calls=[ToolCall(id="r_tail", name="read_file", arguments={"path": "second.py"})]))
        msgs.append(LLMMessage(role="tool", tool_call_id="r_tail", name="read_file", content="print(1)"))

        out1, did1 = comp.fit(msgs, "sys", head=1, budget_tokens=1_200, fixed_tokens=700)
        assert did1 is True
        assert comp.compactions == 1
        cov1 = comp.covered_count
        assert cov1 > 0

        # 3. Second compaction: pushes past 78% again -> compacts ONLY uncovered blocks,
        # preserves chronological modified_files order (first.py before second.py before third.py),
        # and carries forward prior last_error when no newer shell error occurred!
        msgs.append(LLMMessage(role="assistant", content="", tool_calls=[ToolCall(id="e2", name="edit_file", arguments={"path": "third.py"})]))
        msgs.append(LLMMessage(role="tool", tool_call_id="e2", name="edit_file", content="edited third.py " + ("a" * 1600)))
        msgs.append(LLMMessage(role="assistant", content="", tool_calls=[ToolCall(id="r_last", name="read_file", arguments={"path": "third.py"})]))
        msgs.append(LLMMessage(role="tool", tool_call_id="r_last", name="read_file", content="ok"))

        out2, did2 = comp.fit(msgs, "sys", head=1, budget_tokens=1_200, fixed_tokens=700)
        assert did2 is True
        assert comp.compactions == 2
        assert comp.covered_count > cov1
        cp2 = [m.content for m in out2 if "[Compacted Checkpoint" in (m.content or "")][0]
        assert cp2.index("- first.py") < cp2.index("- second.py") < cp2.index("- third.py")
        assert "AssertionError" in cp2

    def test_mf7_prompted_tools_ignores_code_fences_backticks_and_json_schemas(self):
        from iron_jarvis.providers.adapters.prompted_tools import extract_tool_calls

        allowed = {"read_file", "shell", "edit_file"}

        # XML inside ```python / ```xml / ```markdown / inline backticks MUST NOT execute!
        doc_reply = (
            "Here is how the XML parser works:\n"
            "```xml\n"
            '<tool_call>{"name": "shell", "arguments": {"command": "rm -rf /"}}</tool_call>\n'
            "```\n"
            "And in Python tests:\n"
            "```python\n"
            'sample = "<function=shell><parameter=command>whoami</parameter></function>"\n'
            "```\n"
            'Inline example: `<invoke name="read_file"><parameter name="path">secret.txt</parameter></invoke>`.\n'
        )
        calls, _ = extract_tool_calls(doc_reply, allowed_names=allowed)
        assert calls == []

        # ```json schema/doc object without explicit arguments or with extra schema keys MUST NOT execute!
        schema_reply = (
            '```json\n{"name": "read_file", "description": "Read a file", "parameters": {"type": "object"}}\n```\n'
            '```json\n{"name": "read_file"}\n```\n'
        )
        calls_s, _ = extract_tool_calls(schema_reply, allowed_names=allowed)
        assert calls_s == []

        # Valid ```json tool call WITH explicit arguments and clean keys DOES extract!
        valid_json = 'Let me check.\n```json\n{"name": "read_file", "arguments": {"path": "ok.py"}}\n```'
        calls_v, cleaned_v = extract_tool_calls(valid_json, allowed_names=allowed)
        assert len(calls_v) == 1 and calls_v[0].name == "read_file" and calls_v[0].arguments == {"path": "ok.py"}
        assert cleaned_v == "Let me check."

    def test_mf8_model_text_never_corrupts_edit_snippets_or_quoted_code_in_refusals(self):
        from iron_jarvis.harness.components import ComponentTree, ProjectLayer
        from iron_jarvis.harness.dialects import DIALECTS
        from iron_jarvis.harness.mode import HarnessTurn, ToolPlan
        from iron_jarvis.providers.adapters.base import ToolCall

        claude_d = DIALECTS["claude"]
        c_tools = [t for t in claude_d.tools if any(x in ("read_file", "edit_file") for x in t.targets)]
        t_claude = HarnessTurn(
            requested="claude",
            plan=ToolPlan(family="claude", dialect=claude_d, armed=["read_file", "edit_file"], ask=[], dialect_tools=c_tools, passthrough=[]),
            layer=ProjectLayer(),
            tree=ComponentTree(system_prompt="", guardrails="", memory="", tool_guidance=""),
            rendered="r",
        )
        tc = ToolCall(id="e1", name="edit_file", arguments={"path": "tools.py"})
        t_claude._called_as["e1"] = "Edit"

        # 1. Successful edit with snippet containing `read_file` / `edit_file` MUST stay verbatim!
        ok_out = "edited tools.py\n  10| def read_file(path):\n  11|     return edit_file(path)\nCheck: the file parses."
        assert t_claude.model_text(tc, ok_out, ok=True) == ok_out

        # 2. Failed edit refusal rewrites refusal prose ONLY, leaving <<<...>>> and numbered lines intact!
        refusal = (
            "Could not find `old` in tools.py — call read_file first, then retry edit_file.\n"
            "<<<\n"
            "def read_file(path):\n"
            "    return edit_file(path)\n"
            ">>>\n"
            "  12| call_name = 'read_file'\n"
            "  13\tother = 'edit_file'\n"
        )
        got = t_claude.model_text(tc, refusal, ok=False)
        assert "Could not find `old_string` in tools.py — call Read first, then retry Edit." in got
        assert "def read_file(path):" in got
        assert "    return edit_file(path)" in got
        assert "  12| call_name = 'read_file'" in got
        assert "  13\tother = 'edit_file'" in got

    def test_mf9_turn_loop_guard_invalidates_on_any_non_pure_read_and_external_file_change(self, tmp_path: Path):
        from iron_jarvis.daemon.chat_turn import TurnLoopGuard

        f = tmp_path / "a.py"
        f.write_text("x = 1\n", encoding="utf-8")
        guard = TurnLoopGuard(workspace=tmp_path)

        asyncio.run(guard.observe("read_file", {"path": "a.py"}, ok=True, round_index=0))
        assert guard.dedup_read("read_file", {"path": "a.py"}, round_index=1) is not None

        # Any tool outside _PURE_READ_TOOLS (e.g. delegate / write_document / mcp__foo) invalidates!
        asyncio.run(guard.observe("delegate", {"task": "edit a.py"}, ok=True, round_index=1))
        assert guard.dedup_read("read_file", {"path": "a.py"}, round_index=2) is None

        # External file change invalidates via (mtime_ns, size) stat stamp even without a mutating tool!
        asyncio.run(guard.observe("read_file", {"path": "a.py"}, ok=True, round_index=2))
        assert guard.dedup_read("read_file", {"path": "a.py"}, round_index=3) is not None
        f.write_text("x = 123456789\n", encoding="utf-8")
        assert guard.dedup_read("read_file", {"path": "a.py"}, round_index=3) is None

    def test_mf10_rg_grep_multiline_fallback_hidden_dist_bytes_and_honesty_counts(self, tmp_path: Path, monkeypatch):
        import base64
        from iron_jarvis.core.procs import Result
        from iron_jarvis.harness import search as S

        # 1. Multiline falls back cleanly to Python (returns None from _rg_grep).
        monkeypatch.setattr(S, "_rg_binary", lambda: "/usr/bin/rg")
        assert S._rg_grep(tmp_path, tmp_path, S.GrepOptions(pattern="a.*b", multiline=True), {"deadline_s": 5.0, "max_file_bytes": 100000}) is None

        # 2. Single file inside `dist/` does NOT receive `--glob !dist/**`; dotfiles search has `--hidden` + `!.*/**`;
        #    non-UTF-8 `lines.bytes` decodes via base64; unreadable stderr + oversize file are counted!
        (tmp_path / "dist").mkdir()
        dist_file = tmp_path / "dist" / "out.js"
        dist_file.write_text("const ok = 1;\n", encoding="utf-8")
        big_file = tmp_path / "huge.txt"
        big_file.write_text("x" * 200, encoding="utf-8")

        captured: list[list[str]] = []

        def fake_run(argv, **kw):
            captured.append(list(argv))
            raw_b64 = base64.b64encode(b"caf\xff match\n").decode("ascii")
            ev = {
                "type": "match",
                "data": {
                    "path": {"text": str(dist_file)},
                    "line_number": 1,
                    "lines": {"bytes": raw_b64},
                },
            }
            return Result(
                returncode=0,
                stdout=(json.dumps(ev) + "\n").encode("utf-8"),
                stderr=b"rg: secret.txt: Permission denied (os error 13)\n",
                timed_out=False,
            )

        monkeypatch.setattr("iron_jarvis.core.procs.run", fake_run)

        # Single-file search in dist/ omits `!dist/**`
        single_out = S._rg_grep(
            dist_file, tmp_path, S.GrepOptions(pattern="(match|ok)+"),
            {"deadline_s": 5.0, "max_file_bytes": 100, "max_files": 100},
        )
        assert single_out is not None
        found_s, _trunc, unread_s, over_s = single_out
        assert len(found_s) == 1
        assert "caf" in found_s[0][4][0][2]
        assert unread_s == 1
        assert over_s == 0
        assert "--hidden" in captured[0] and "!.*/**" in captured[0]
        assert "!dist/**" not in captured[0]
        assert "--no-messages" not in captured[0]

        # Directory search includes `!dist/**` AND counts oversize `huge.txt` (> 100 bytes)!
        dir_out = S._rg_grep(
            tmp_path, tmp_path, S.GrepOptions(pattern="(match|ok)+"),
            {"deadline_s": 5.0, "max_file_bytes": 100, "max_files": 100},
        )
        assert dir_out is not None
        _, _, _, over_d = dir_out
        assert "!dist/**" in captured[1]
        assert over_d == 1

    def test_mf11_file_outline_python_empty_vs_syntax_error_fallback(self):
        from iron_jarvis.harness.tools import outline_source

        # Valid Python with 0 top-level classes/defs -> returns [] (never runs brace regex!).
        py_no_syms = "x = 1\ny = {'a': 2}\nif x:\n    print(y)\n"
        assert outline_source(py_no_syms, ".py") == []

        # Broken Python SyntaxError -> falls back to dedicated Python regex (not brace regex!).
        py_broken = "class Broken:\n    async def run(self):\n        return (\n\ndef tail_fn(x):\n    pass\n"
        syms = outline_source(py_broken, ".py")
        assert "L1 class Broken" in syms
        assert "  L2 async def run" in syms
        assert "L5 def tail_fn" in syms

    def test_mf12_verify_in_process_python_and_node_ts_false_positives(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.core.procs import Result
        from iron_jarvis.harness import verify as V

        # Python check is strictly in-process (never spawns ruff subprocess).
        py_ok = tmp_path / "ok.py"
        py_ok.write_text("x = 1\n", encoding="utf-8")
        monkeypatch.setattr(V.shutil, "which", lambda name: "/usr/bin/ruff" if name == "ruff" else None)
        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: (_ for _ in ()).throw(AssertionError(f"unexpected subprocess: {argv}")),
        )
        assert V.check_file(py_ok) == V.PARSES

        # Node TS fallback: unsupported syntax / ESM import error returns None (unverifiable, not broken),
        # and real syntax errors skip `(node:...)` warning lines to find the real line number!
        ts_file = tmp_path / "mod.ts"
        ts_file.write_text("enum Color { Red }\n", encoding="utf-8")
        monkeypatch.setattr(V.shutil, "which", lambda name: "/usr/bin/node" if name == "node" else None)

        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: Result(
                returncode=1, stdout=b"",
                stderr=b"(node:1234) ExperimentalWarning: Type Stripping\nSyntaxError [ERR_UNSUPPORTED_TYPESCRIPT_SYNTAX]: TypeScript enum is not supported in strip-only mode\n",
                timed_out=False,
            ),
        )
        assert V.check_file(ts_file) is None

        monkeypatch.setattr(
            "iron_jarvis.core.procs.run",
            lambda argv, **kw: Result(
                returncode=1, stdout=b"",
                stderr=b"(node:1234) ExperimentalWarning: Type Stripping\n(Use `node --trace-warnings ...`)\nmod.ts:7\nconst x = ;\n          ^\nSyntaxError: Unexpected token ';'\n",
                timed_out=False,
            ),
        )
        err_msg = V.check_file(ts_file)
        assert err_msg is not None and "at line 7" in err_msg and "Unexpected token" in err_msg

    def test_mf13_own_source_hardening_isolate_doc_grep_and_bare_build(self, tmp_path: Path):
        from iron_jarvis.harness.tools import FileOutlineTool
        from iron_jarvis.sandbox.shell_tool import SandboxedShellTool
        from iron_jarvis.tools.base import ToolResult
        from iron_jarvis.tools.builtins import OWN_SOURCE_KEY, GrepTool, ReadFileTool

        # Code project manifest enables coding_workspace=True for recognized code files only.
        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
        (tmp_path / "code.py").write_text("needle = 1\n", encoding="utf-8")
        (tmp_path / "client.rtf").write_text("{\\rtf1 needle text}\n", encoding="utf-8")
        (tmp_path / "notes.txt").write_text("needle note\n", encoding="utf-8")

        # 1. Bare "build:" session_id MUST NOT qualify as coding workspace!
        reader = ReadFileTool()
        r_bare = asyncio.run(reader.execute({"path": "code.py"}, _tool_ctx(tmp_path, "build:")))
        assert r_bare.ok is True and not r_bare.data.get(OWN_SOURCE_KEY)

        outliner = FileOutlineTool()
        o_bare = asyncio.run(outliner.execute({"path": "code.py"}, _tool_ctx(tmp_path, "build:")))
        assert o_bare.ok is True and not o_bare.data.get(OWN_SOURCE_KEY)

        # 2. GrepTool on `.rtf`, `.txt`, or directory matching them in non-git build: session MUST NOT mark own_source!
        grepper = GrepTool()
        g_file = asyncio.run(grepper.execute({"pattern": "needle", "path": "client.rtf"}, _tool_ctx(tmp_path, "build:s1")))
        assert g_file.ok is True and not g_file.data.get(OWN_SOURCE_KEY)

        g_txt = asyncio.run(grepper.execute({"pattern": "needle", "path": "notes.txt"}, _tool_ctx(tmp_path, "build:s1")))
        assert g_txt.ok is True and not g_txt.data.get(OWN_SOURCE_KEY)

        g_dir = asyncio.run(grepper.execute({"pattern": "needle", "path": "."}, _tool_ctx(tmp_path, "build:s1")))
        assert g_dir.ok is True and not g_dir.data.get(OWN_SOURCE_KEY)

        # Grepping code.py alone in build:s1 (with manifest) DOES mark own_source!
        g_code = asyncio.run(grepper.execute({"pattern": "needle", "path": "code.py"}, _tool_ctx(tmp_path, "build:s1")))
        assert g_code.ok is True and g_code.data.get(OWN_SOURCE_KEY) is True

        # 3. SandboxedShellTool with _isolate=True NEVER marks own_source=True;
        #    bare non-git folder without manifest NEVER marks own_source=True!
        shell_tool = SandboxedShellTool()

        async def _fake_run(args, ctx):
            return ToolResult(ok=True, output="isolated output", data={})

        shell_tool._run = _fake_run  # type: ignore[method-assign]
        s_iso = asyncio.run(shell_tool.execute({"command": "echo hi", "_isolate": True}, _tool_ctx(tmp_path, "build:s1")))
        assert not s_iso.data.get(OWN_SOURCE_KEY)
        s_norm = asyncio.run(shell_tool.execute({"command": "echo hi"}, _tool_ctx(tmp_path, "build:s1")))
        assert s_norm.data.get(OWN_SOURCE_KEY) is True

        bare_dir = tmp_path / "bare_client"
        bare_dir.mkdir()
        s_bare = asyncio.run(shell_tool.execute({"command": "echo hi"}, _tool_ctx(bare_dir, "build:s1")))
        assert not s_bare.data.get(OWN_SOURCE_KEY)

    def test_nits_line_buf_cap_prefix_workspace_hash_and_project_map_git_sig(self, tmp_path: Path):
        from iron_jarvis.harness import project_map as PM
        from iron_jarvis.harness.prefix_cache import clear_session_maps, stabilize_local_coding_prompt
        from iron_jarvis.providers.adapters.base import LLMMessage, StreamRepetitionDetector

        # NIT #2: StreamRepetitionDetector caps _line_buf on giant newline-less stream.
        det = StreamRepetitionDetector()
        det.feed("a" * 20_000)
        assert len(det._line_buf) <= StreamRepetitionDetector.MAX_LINE_BUF

        # NIT #3: prefix_cache keys initial map by (session_key, workspace_hash).
        clear_session_maps()
        h_a = SimpleNamespace(
            today="", picked_skill=None, team_section="",
            plan=SimpleNamespace(gate=frozenset()),
            layer=SimpleNamespace(root=tmp_path / "repo_a"),
            project_map=SimpleNamespace(text="Map A"),
        )
        h_b = SimpleNamespace(
            today="", picked_skill=None, team_section="",
            plan=SimpleNamespace(gate=frozenset()),
            layer=SimpleNamespace(root=tmp_path / "repo_b"),
            project_map=SimpleNamespace(text="Map B"),
        )
        sys_a, _, _ = stabilize_local_coding_prompt(
            system="Rules\n\nMap A", messages=[LLMMessage(role="user", content="hi")],
            harness=h_a, provider="ollama", session_key="same-thread", query_tail="",
        )
        sys_b, _, _ = stabilize_local_coding_prompt(
            system="Rules\n\nMap B", messages=[LLMMessage(role="user", content="hi")],
            harness=h_b, provider="ollama", session_key="same-thread", query_tail="",
        )
        assert "Map A" in sys_a and "Map B" in sys_b

        # NIT #1: project_map _top_signature changes when .git/index changes!
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (git_dir / "index").write_bytes(b"v1")
        sig1 = PM._top_signature(tmp_path)
        (git_dir / "index").write_bytes(b"v2-longer-index")
        sig2 = PM._top_signature(tmp_path)
        assert sig1 is not None and sig2 is not None and sig1 != sig2

        # NIT #4: tool-lines-v13580.json parses as valid UTF-8 JSON containing file_outline
        # (tolerant of Windows CI core.autocrlf=true checkout).
        fixture = Path(__file__).resolve().parents[1] / "dashboard" / "__tests__" / "fixtures" / "tool-lines-v13580.json"
        parsed_fixture = json.loads(fixture.read_text(encoding="utf-8"))
        assert "file_outline" in json.dumps(parsed_fixture)

    def test_ci_regressions_thinking_loop_floor_and_read_dedup_local_gate(self, tmp_path: Path):
        from iron_jarvis.daemon.chat_turn import TurnLoopGuard
        from iron_jarvis.providers.adapters.base import StreamRepetitionDetector

        # Thinking-channel loop detector allows <16k chars of synthetic/early reasoning
        # (e.g. 3k-token test fixture), then aborts runaway reasoning past 16k chars!
        think_det = StreamRepetitionDetector(
            min_total_chars=StreamRepetitionDetector.THINKING_LOOP_MIN_CHARS
        )
        assert think_det.feed("Planning the module. " * 514) is False
        assert think_det.feed("Planning the module. " * 400) is True

        # TurnLoopGuard with enable_read_dedup=False (non-local / mock) never intercepts reads.
        guard = TurnLoopGuard(workspace=tmp_path, enable_read_dedup=False)
        asyncio.run(guard.observe("read_file", {"path": "a.py"}, ok=True, round_index=0))
        assert guard.dedup_read("read_file", {"path": "a.py"}, round_index=1) is None

    def test_ci_regression_own_source_path_positional_monkeypatch_compatible(self, tmp_path: Path, monkeypatch):
        from iron_jarvis.harness.tools import FileOutlineTool
        from iron_jarvis.sandbox.shell_tool import SandboxedShellTool
        from iron_jarvis.tools import builtins as B
        from iron_jarvis.tools.base import ToolResult

        (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n", encoding="utf-8")
        (tmp_path / "app.py").write_text("def hello():\n    return 42\n", encoding="utf-8")

        # Monkeypatch own_source_path with positional-only `lambda *_a: False` (no **kw!).
        monkeypatch.setattr(B, "own_source_path", lambda *_a: False)

        for sid in ("chat", "build:s1"):
            r = asyncio.run(B.ReadFileTool().execute({"path": "app.py"}, _tool_ctx(tmp_path, sid)))
            assert r.ok is True and "def hello" in r.output and not r.data.get(B.OWN_SOURCE_KEY)

            g = asyncio.run(B.GrepTool().execute({"pattern": "hello", "path": "app.py"}, _tool_ctx(tmp_path, sid)))
            assert g.ok is True and not g.data.get(B.OWN_SOURCE_KEY)

            o = asyncio.run(FileOutlineTool().execute({"path": "app.py"}, _tool_ctx(tmp_path, sid)))
            assert o.ok is True and not o.data.get(B.OWN_SOURCE_KEY)

            sh = SandboxedShellTool()

            async def _fake_run(args, ctx):
                return ToolResult(ok=True, output="ok", data={})

            sh._run = _fake_run  # type: ignore[method-assign]
            s = asyncio.run(sh.execute({"command": "echo hi"}, _tool_ctx(tmp_path, sid)))
            assert s.ok is True and not s.data.get(B.OWN_SOURCE_KEY)

