"""Phase 5 (v1.795.0) — First-Class OpenAI-Compatible Local Engine Support
(``oMLX``, ``vLLM``, ``TensorFold``, and ``Strata``).

Falsifiable offline tests covering all 4 tracks:
1. ``OpenAIAdapter`` ``think=False`` -> ``chat_template_kwargs: {"enable_thinking": false}``
   gated strictly to local budgeted adapters, preserving caller keys, with
   HTTP 400 auto-retry + memoization in both ``complete()`` and ``stream()``,
   plus utility callers wiring ``think_kw_for(..., False)`` safely against both
   ``think``-aware and legacy fake routers.
2. First-class detection (``KIND_RULES == 2``, ``RECHECK_TO``, zero extra
   detection round-trips), honest probes (``_probe_omlx``, ``_probe_tensorfold``,
   ``_probe_strata``), ``_NOT_OLLAMA_KINDS`` / fail-closed ``_SELF_ANSWERING_KINDS``,
   and ``GET /models`` surfacing ``loaded`` + ``context_window`` before
   ``reasoning_default``.
3. ``LOCAL_OFFLOAD_COMPLETE_READ_S`` (180 s) applied strictly to ``strata``
   ``FleetAdapter.complete()`` while keeping other local/hosted adapters at
   60.0 s, plus engine ``timings`` / ``stats`` capture into
   ``response.extra["timings"]``.
4. Gemma 4 thinking tags (``<|thought|>``, ``<|channel>thought\n``,
   ``<|channel>thought``) with 1-char streaming parity between
   ``ThinkSplitter`` and ``split_think_text``, plus ``dialects.family_for``
   routing for all 7 modern local model families with span edits enabled.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from iron_jarvis.core.config import Config
from iron_jarvis.core.events import EventBus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.fleet import library as fleet_library
from iron_jarvis.fleet import probes
from iron_jarvis.fleet.adapter import FleetAdapter, adapter_for
from iron_jarvis.fleet.models import (
    KIND_RULES,
    FleetNode,
    ModelEntry,
    NodeMetrics,
    NodeRates,
    NodeSnapshot,
)
from iron_jarvis.fleet.registry import FleetRegistry
from iron_jarvis.fleet.sampler import FleetSampler
from iron_jarvis.harness import dialects
from iron_jarvis.providers.adapters.base import LLMMessage, LLMResponse, ToolCall
from iron_jarvis.providers.adapters.ollama import (
    _NO_NATIVE_CHAT_ENDPOINTS,
    OllamaAdapter,
)
from iron_jarvis.providers.adapters.openai import (
    _NO_CHAT_TEMPLATE_KWARGS_MODELS,
    _NO_STREAM_OPTIONS_ENDPOINTS,
    OpenAIAdapter,
    _extract_engine_timings,
    _rejects_chat_template_kwargs,
)
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.reply_budget import LOCAL_OFFLOAD_COMPLETE_READ_S, ReplyBudget
from iron_jarvis.providers.router import (
    ModelRouter,
    RouteResult,
    ThinkSplitter,
    split_think_text,
    think_kw_for,
    think_kw_for_router,
)
from tests.test_build_sessions_v1367 import asgi

_MSG = [LLMMessage(role="user", content="ping")]
_OK_BODY = {
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 12, "completion_tokens": 4},
}
_OK_SSE = (
    'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
    'data: {"choices":[],"usage":{"prompt_tokens":12,"completion_tokens":4}}\n\n'
    "data: [DONE]\n\n"
)


class _FakeResp:
    def __init__(self, status_code: int = 200, *, json_body: Any = None, text: str = ""):
        self.status_code = status_code
        self._json = json_body
        self.text = text if text else (json.dumps(json_body) if json_body is not None else "")

    def json(self) -> Any:
        if self._json is None:
            raise ValueError("not json")
        return self._json


@pytest.fixture(autouse=True)
def _clean_openai_memos():
    _NO_CHAT_TEMPLATE_KWARGS_MODELS.clear()
    _NO_STREAM_OPTIONS_ENDPOINTS.clear()
    _NO_NATIVE_CHAT_ENDPOINTS.clear()
    yield
    _NO_CHAT_TEMPLATE_KWARGS_MODELS.clear()
    _NO_STREAM_OPTIONS_ENDPOINTS.clear()
    _NO_NATIVE_CHAT_ENDPOINTS.clear()


# --------------------------------------------------------------------------- #
# 1. Track 1 — OpenAIAdapter think=False -> chat_template_kwargs + retry/memo
# --------------------------------------------------------------------------- #


class TestOpenAIAdapterThinkKwargs:
    @pytest.mark.asyncio
    async def test_local_budgeted_only_never_hosted_never_when_think_none(self):
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((str(request.url), json.loads(request.content.decode("utf-8"))))
            if json.loads(request.content).get("stream"):
                return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=_OK_BODY)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            local = OpenAIAdapter(
                model="Qwen3-Coder-30B-A3B",
                base_url="http://127.0.0.1:18001/v1/chat/completions",
                provider_name="fleet-omlx",
                reply_budget=ReplyBudget("fleet-omlx", "http://127.0.0.1:18001/v1"),
                http=client,
            )
            hosted_openai = OpenAIAdapter(model="gpt-4o-mini", api_key="test-key", http=client)
            hosted_openrouter = OpenAIAdapter(
                model="qwen/qwen3-coder",
                api_key="test-key",
                base_url="https://openrouter.ai/api/v1/chat/completions",
                provider_name="openrouter",
                reply_budget=None,
                http=client,
            )

            # 1) Local + think=False -> injects chat_template_kwargs
            await local.complete(system="s", messages=_MSG, tools=[], think=False)
            # 2) Local + think=None -> adds NOTHING
            await local.complete(system="s", messages=_MSG, tools=[], think=None)
            # 3) Local stream + think=False -> injects chat_template_kwargs
            async for _ in local.stream(system="s", messages=_MSG, tools=[], think=False):
                pass
            # 4) Hosted OpenAI + think=False -> adds NOTHING (byte-identical)
            await hosted_openai.complete(system="s", messages=_MSG, tools=[], think=False)
            async for _ in hosted_openai.stream(system="s", messages=_MSG, tools=[], think=False):
                pass
            # 5) Hosted non-OpenAI (no reply_budget) + think=False -> adds NOTHING
            await hosted_openrouter.complete(system="s", messages=_MSG, tools=[], think=False)

        assert seen[0][1]["chat_template_kwargs"] == {"enable_thinking": False}
        assert "chat_template_kwargs" not in seen[1][1]
        assert seen[2][1]["chat_template_kwargs"] == {"enable_thinking": False}
        assert "chat_template_kwargs" not in seen[3][1]
        assert "chat_template_kwargs" not in seen[4][1]
        assert "chat_template_kwargs" not in seen[5][1]

    @pytest.mark.asyncio
    async def test_preserves_caller_chat_template_kwargs_and_explicit_enable_thinking(self):
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json=_OK_BODY)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            local = OpenAIAdapter(
                model="Qwen3-32B",
                base_url="http://127.0.0.1:18002/v1/chat/completions",
                provider_name="fleet-vllm",
                reply_budget=ReplyBudget("fleet-vllm", "http://127.0.0.1:18002/v1"),
                http=client,
            )
            # Caller passes other keys -> merged cleanly
            await local.complete(
                system="",
                messages=_MSG,
                tools=[],
                extra_body={"chat_template_kwargs": {"add_generation_prompt": True}},
                think=False,
            )
            # Caller explicitly sets enable_thinking=True -> NOT overwritten
            await local.complete(
                system="",
                messages=_MSG,
                tools=[],
                extra_body={"chat_template_kwargs": {"enable_thinking": True, "foo": 1}},
                think=False,
            )

        assert seen[0]["chat_template_kwargs"] == {
            "add_generation_prompt": True,
            "enable_thinking": False,
        }
        assert seen[1]["chat_template_kwargs"] == {"enable_thinking": True, "foo": 1}

    @pytest.mark.asyncio
    async def test_complete_400_retry_memoize_and_preserve_caller_keys(self, monkeypatch):
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append(body)
            ctk = body.get("chat_template_kwargs")
            if isinstance(ctk, dict) and "enable_thinking" in ctk:
                return httpx.Response(
                    400,
                    json={"error": {"message": "Extra inputs are not permitted: chat_template_kwargs"}},
                )
            return httpx.Response(200, json=_OK_BODY)

        endpoint = "http://127.0.0.1:18003/v1/chat/completions"
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            local = OpenAIAdapter(
                model="strict-server-model",
                base_url=endpoint,
                provider_name="fleet-local",
                reply_budget=ReplyBudget("fleet-local", endpoint),
                http=client,
            )
            monkeypatch.setattr(local, "_should_memo_compat", lambda: True)

            # First call with extra caller key: 400 strips ONLY enable_thinking and retries
            r1 = await local.complete(
                system="",
                messages=_MSG,
                tools=[],
                extra_body={"chat_template_kwargs": {"keep_me": True}},
                think=False,
            )
            assert r1.text == "ok"
            assert (endpoint, "strict-server-model") in _NO_CHAT_TEMPLATE_KWARGS_MODELS
            assert seen[0]["chat_template_kwargs"] == {"keep_me": True, "enable_thinking": False}
            assert seen[1]["chat_template_kwargs"] == {"keep_me": True}

            # Second call (memoized): skips chat_template_kwargs on first attempt (only 1 request)
            r2 = await local.complete(system="", messages=_MSG, tools=[], think=False)
            assert r2.text == "ok"
            assert len(seen) == 3
            assert "chat_template_kwargs" not in seen[2]

    @pytest.mark.asyncio
    async def test_stream_400_retry_and_memoize_keeps_stream_options(self, monkeypatch):
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append(body)
            if "chat_template_kwargs" in body:
                return httpx.Response(
                    400,
                    json={"error": {"message": "Unknown parameter: 'enable_thinking'"}},
                )
            return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})

        endpoint = "http://127.0.0.1:18004/v1/chat/completions"
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            local = OpenAIAdapter(
                model="stream-strict",
                base_url=endpoint,
                provider_name="fleet-local",
                reply_budget=ReplyBudget("fleet-local", endpoint),
                http=client,
            )
            monkeypatch.setattr(local, "_should_memo_compat", lambda: True)

            frames1 = [f async for f in local.stream(system="", messages=_MSG, tools=[], think=False)]
            assert frames1[-1]["type"] == "final"
            assert frames1[-1]["response"].text == "ok"
            assert (endpoint, "stream-strict") in _NO_CHAT_TEMPLATE_KWARGS_MODELS
            assert endpoint not in _NO_STREAM_OPTIONS_ENDPOINTS
            # Retry dropped chat_template_kwargs while preserving stream_options!
            assert seen[0]["chat_template_kwargs"] == {"enable_thinking": False}
            assert "stream_options" in seen[0]
            assert "chat_template_kwargs" not in seen[1]
            assert "stream_options" in seen[1]

            # Second call (memoized): single request, no chat_template_kwargs
            frames2 = [f async for f in local.stream(system="", messages=_MSG, tools=[], think=False)]
            assert frames2[-1]["response"].text == "ok"
            assert len(seen) == 3
            assert "chat_template_kwargs" not in seen[2]

    def test_rejects_chat_template_kwargs_matcher_and_ollama_subclass_parity(self):
        assert _rejects_chat_template_kwargs("Extra inputs are not permitted: chat_template_kwargs")
        assert _rejects_chat_template_kwargs("Unsupported key 'enable_thinking'")
        assert _rejects_chat_template_kwargs("Unknown parameter chat_template_options")
        assert not _rejects_chat_template_kwargs("context length exceeded")

        import inspect

        oa_c = inspect.signature(OpenAIAdapter.complete)
        ol_c = inspect.signature(OllamaAdapter.complete)
        oa_s = inspect.signature(OpenAIAdapter.stream)
        ol_s = inspect.signature(OllamaAdapter.stream)
        assert "think" in oa_c.parameters and "think" in ol_c.parameters
        assert "think" in oa_s.parameters and "think" in ol_s.parameters

    @pytest.mark.asyncio
    async def test_skips_chat_template_kwargs_for_cloud_alias_behind_local_proxy_and_ollama_404_fallback(self):
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append((str(request.url), body))
            if str(request.url).endswith("/api/chat"):
                return httpx.Response(404, text="not found")
            if body.get("stream"):
                return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=_OK_BODY)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            # MUST-FIX #5: cloud alias routed through a LiteLLM / custom proxy must NOT get chat_template_kwargs.
            cloud_budget = ReplyBudget(
                "fleet-litellm",
                "http://127.0.0.1:4000/v1",
                facts=lambda _p, _m: {"cloud": True},
            )
            cloud_proxy = OpenAIAdapter(
                model="claude-sonnet-4-6",
                base_url="http://127.0.0.1:4000/v1/chat/completions",
                provider_name="fleet-litellm",
                reply_budget=cloud_budget,
                http=client,
            )
            await cloud_proxy.complete(system="", messages=_MSG, tools=[], think=False)
            async for _ in cloud_proxy.stream(system="", messages=_MSG, tools=[], think=False):
                pass

            # NIT #1: OllamaAdapter 404 fallback forwards think=False to super() in complete() and stream().
            ollama_proxy = OllamaAdapter(
                model="Qwen3-32B",
                base_url="http://127.0.0.1:18009/v1/chat/completions",
                provider_name="ollama",
                reply_budget=ReplyBudget("ollama", "http://127.0.0.1:18009/v1"),
                http=client,
            )
            r_comp = await ollama_proxy.complete(system="", messages=_MSG, tools=[], think=False)
            assert r_comp.text == "ok"
            frames = [f async for f in ollama_proxy.stream(system="", messages=_MSG, tools=[], think=False)]
            assert frames[-1]["response"].text == "ok"

        # First two calls were cloud-proxy complete + stream -> NO chat_template_kwargs
        assert "chat_template_kwargs" not in seen[0][1]
        assert "chat_template_kwargs" not in seen[1][1]
        # Fallback calls hit /v1/chat/completions with chat_template_kwargs={"enable_thinking": False}
        compat_bodies = [b for u, b in seen if u.endswith("/v1/chat/completions") and "18009" in u]
        assert len(compat_bodies) == 2
        assert compat_bodies[0]["chat_template_kwargs"] == {"enable_thinking": False}
        assert compat_bodies[1]["chat_template_kwargs"] == {"enable_thinking": False}


# --------------------------------------------------------------------------- #
# 1b. Track 1 — Router think_kw_for + Utility Callers
# --------------------------------------------------------------------------- #


class TestUtilityCallersThinkFalse:
    def test_think_kw_for_handles_real_and_legacy_callables(self):
        def legacy(provider=None, model=None, system="", messages=None, tools=None):
            return None

        def accepts_think(provider=None, think=None):
            return None

        def accepts_kwargs(**kwargs):
            return None

        assert think_kw_for(legacy, False) == {}
        assert think_kw_for(accepts_think, False) == {"think": False}
        assert think_kw_for(accepts_think, None) == {}
        assert think_kw_for(accepts_kwargs, False) == {"think": False}
        assert think_kw_for(ModelRouter.complete, False) == {"think": False}
        assert think_kw_for(ModelRouter.stream, False) == {"think": False}
        assert think_kw_for_router(SimpleNamespace(stream=accepts_think), False) == {"think": False}
        assert think_kw_for_router(SimpleNamespace(stream=None, complete=accepts_think), False) == {"think": False}
        assert think_kw_for_router(SimpleNamespace(stream=legacy, complete=accepts_think), False) == {}
        assert think_kw_for_router(SimpleNamespace(stream=accepts_think), None) == {}

    @pytest.mark.asyncio
    async def test_router_forwards_think_to_openai_adapter_complete_and_stream(self):
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append(body)
            if body.get("stream"):
                return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=_OK_BODY)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mgr = ProviderManager()
            mgr.register(
                "fleet-omlx",
                lambda model=None: OpenAIAdapter(
                    model=model or "Qwen3-32B",
                    base_url="http://127.0.0.1:18005/v1/chat/completions",
                    provider_name="fleet-omlx",
                    reply_budget=ReplyBudget("fleet-omlx", "http://127.0.0.1:18005/v1"),
                    http=client,
                ),
            )
            router = ModelRouter(mgr, default_provider="fleet-omlx", event_bus=EventBus())
            res = await router.complete(
                provider="fleet-omlx",
                model="Qwen3-32B",
                system="s",
                messages=_MSG,
                tools=[],
                think=False,
            )
            assert res.response.text == "ok"
            frames = [
                f
                async for f in router.stream(
                    provider="fleet-omlx",
                    model="Qwen3-32B",
                    system="s",
                    messages=_MSG,
                    tools=[],
                    think=False,
                )
            ]
            assert frames[-1]["response"].text == "ok"

        assert seen[0]["chat_template_kwargs"] == {"enable_thinking": False}
        assert seen[1]["chat_template_kwargs"] == {"enable_thinking": False}

    @pytest.mark.asyncio
    async def test_utility_callers_pass_think_false_and_survive_legacy_fake_routers(
        self, tmp_path: Path, monkeypatch
    ):
        from iron_jarvis.core.auto_approve import AutoJudge
        from iron_jarvis.daemon import chat_turn
        from iron_jarvis.harness.reply_summary import ReplySummary

        # -- 1) chat_turn._enforce_language and _final_answer_after_tools --
        captured: list[dict[str, Any]] = []
        monkeypatch.setattr(chat_turn, "_language_leak", lambda _p, _t, _u: "fr")

        class _ThinkRouter:
            async def complete(self, **kwargs):
                captured.append(kwargs)
                return RouteResult(
                    LLMResponse(text="Bonjour le monde.", usage={"input_tokens": 5, "output_tokens": 3}),
                    "fleet-omlx",
                    "Qwen3-32B",
                )

        class _LegacyRouter:
            async def complete(self, *, provider=None, model=None, system="", messages=None, tools=None, task_class=None):
                return RouteResult(
                    LLMResponse(text="Bonjour le monde.", usage={"input_tokens": 5, "output_tokens": 3}),
                    "fleet-omlx",
                    "Qwen3-32B",
                )

        for router_obj, expect_think in ((_ThinkRouter(), True), (_LegacyRouter(), False)):
            cfg = SimpleNamespace(reply_language="fr")
            plat = SimpleNamespace(router=router_obj, config=cfg)
            out_text, _note, *_ = await chat_turn._enforce_language(
                plat,
                provider="fleet-omlx",
                model="Qwen3-32B",
                system="sys",
                messages=_MSG,
                text="This is clearly an English sentence that should be rewritten into French now.",
                user_text="Bonjour, peux-tu m'aider s'il te plait?",
            )
            assert out_text
            nudge_text, *_ = await chat_turn._final_answer_after_tools(
                plat,
                provider="fleet-omlx",
                model="Qwen3-32B",
                system="sys",
                messages=_MSG,
            )
            assert nudge_text == "Bonjour le monde."
            if expect_think:
                assert len(captured) == 2
                assert all(c.get("think") is False for c in captured)

        # -- 2) ReplySummary --
        summary_calls: list[dict[str, Any]] = []

        class _SummaryRouter:
            async def complete(
                self, *, provider=None, model=None, system="", messages=None,
                tools=None, session_id=None, pin=False, think=None,
            ):
                summary_calls.append({"provider": provider, "think": think})
                return RouteResult(LLMResponse(text="Short summary.", usage={}), "fleet-omlx", "Qwen3-32B")

        class _LegacySummaryRouter:
            async def complete(
                self, *, provider=None, model=None, system="", messages=None,
                tools=None, session_id=None, pin=False,
            ):
                return RouteResult(LLMResponse(text="Short summary.", usage={}), "fleet-omlx", "Qwen3-32B")

        rs1 = ReplySummary(SimpleNamespace(router=_SummaryRouter()), "thread-1")
        fn1 = rs1._complete("fleet-omlx", "Qwen3-32B", [], None)
        text1, _, _ = await fn1("sys", "user")
        assert text1 == "Short summary."
        assert summary_calls[-1]["think"] is False

        rs2 = ReplySummary(SimpleNamespace(router=_LegacySummaryRouter()), "thread-2")
        fn2 = rs2._complete("fleet-omlx", "Qwen3-32B", [], None)
        text2, _, _ = await fn2("sys", "user")
        assert text2 == "Short summary."

        # -- 3) AutoJudge with local sidecar --
        judge_calls: list[dict[str, Any]] = []

        class _JudgeRouter:
            async def complete(
                self, *, provider=None, model=None, system="", messages=None,
                tools=None, session_id=None, pin=False, think=None,
            ):
                judge_calls.append({"provider": provider, "think": think})
                return RouteResult(
                    LLMResponse(text="allow", usage={}),
                    provider or "",
                    model or "",
                )

        judge = AutoJudge(
            _JudgeRouter(),
            provider="fleet-primary",
            model="Qwen3-32B",
            request="run check",
            folder=str(tmp_path),
            sidecar_provider="fleet-sidecar",
            sidecar_model="Qwen3-4B",
        )
        decision = await judge.judge("read_file", {"path": "a.py"}, "h1")
        assert decision == "allow"
        assert judge_calls[-1] == {"provider": "fleet-sidecar", "think": False}

    @pytest.mark.asyncio
    async def test_followups_compact_and_build_git_source_and_route_wire_think_kw_for(self):
        # Verify the utility routes & harness helpers wire think_kw_for(..., False) cleanly
        # and execute followups route end-to-end against both think-aware and legacy routers.
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from iron_jarvis.daemon.routes import followups as followups_route

        repo_root = Path(__file__).resolve().parents[1]
        for fname, marker in (
            ("src/iron_jarvis/harness/compact.py", "think_kw_for("),
            ("src/iron_jarvis/daemon/routes/build_git.py", "think_kw_for("),
            ("src/iron_jarvis/daemon/routes/followups.py", "think_kw_for("),
            ("src/iron_jarvis/harness/followups.py", "think_kw_for("),
            ("src/iron_jarvis/daemon/chat_turn.py", "think_kw_for("),
            ("src/iron_jarvis/daemon/routes/chat.py", "think_kw_for_router("),
        ):
            src = (repo_root / fname).read_text(encoding="utf-8").replace("\r\n", "\n")
            assert marker in src, f"missing {marker} in {fname}"

        seen_think: list[Any] = []

        class _ThinkFollowupRouter:
            async def complete(self, *, provider=None, model=None, system="", messages=None,
                               tools=None, task_class=None, pin=False, think=None):
                seen_think.append(think)
                return RouteResult(
                    LLMResponse(text='["Check tests", "Review diff"]', usage={}),
                    "fleet-omlx",
                    "Qwen3-32B",
                )

        class _LegacyFollowupRouter:
            async def complete(self, *, provider=None, model=None, system="", messages=None,
                               tools=None, task_class=None, pin=False):
                return RouteResult(
                    LLMResponse(text='["Check tests", "Review diff"]', usage={}),
                    "fleet-omlx",
                    "Qwen3-32B",
                )

        for rtr in (_ThinkFollowupRouter(), _LegacyFollowupRouter()):
            app = FastAPI()
            d = SimpleNamespace(
                platform=SimpleNamespace(
                    router=rtr,
                    config=SimpleNamespace(default_provider="fleet-omlx", chat_followups=True),
                    providers=SimpleNamespace(
                        available=lambda _p=None: True,
                        default_model=lambda _p=None: "Qwen3-32B",
                    ),
                ),
                fleet=None,
                engine=None,
            )
            followups_route.register(app, d)
            client = TestClient(app)
            resp = client.post(
                "/chat/followups",
                json={
                    "provider": "fleet-omlx",
                    "model": "Qwen3-32B",
                    "messages": [
                        {"role": "user", "content": "Help me refactor auth.py"},
                        {"role": "assistant", "content": "Done refactoring auth.py."},
                    ],
                },
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["suggestions"] == ["Check tests", "Review diff"]

        assert seen_think == [False]

    def test_chat_stream_lane_nudge_and_rewrite_pass_think_false_and_survive_legacy_router(
        self, tmp_path: Path, monkeypatch
    ):
        from fastapi.testclient import TestClient

        from iron_jarvis.daemon.routes import chat as chat_route
        from iron_jarvis.tools.base import ToolResult

        async def _ok_invoke(name, args, ctx, permissions, overrides=None, *, session_allow=None, **kw):
            return ToolResult(ok=True, output="done")

        # 1) Router whose stream accepts **kwargs (including think)
        client = TestClient(create_app(str(tmp_path / "h1")))
        platform = client.app.state.platform
        monkeypatch.setattr(platform.registry, "invoke", _ok_invoke)
        monkeypatch.setattr(chat_route, "_language_leak", lambda _p, text, _u: "fr" if "English" in text else "")
        stream_calls: list[dict[str, Any]] = []

        async def think_stream(*, system, messages, tools, **kw):
            stream_calls.append({"tools": list(tools), "think": kw.get("think", "ABSENT")})
            idx = len(stream_calls)
            if idx == 1:
                call = ToolCall(id="c1", name="image_info", arguments={"path": "p.png"})
                yield {"type": "final", "response": LLMResponse(text="", tool_calls=[call], usage={}), "provider": "mock", "model": "mock"}
            elif idx == 2:
                # Empty answer after tools -> triggers streamed final-answer nudge!
                yield {"type": "final", "response": LLMResponse(text="", usage={}), "provider": "mock", "model": "mock"}
            elif idx == 3:
                # Final-answer nudge returns English -> triggers streamed language rewrite!
                yield {"type": "text", "text": "This is English prose."}
                yield {"type": "final", "response": LLMResponse(text="This is English prose.", usage={}), "provider": "mock", "model": "mock"}
            else:
                yield {"type": "text", "text": "Ceci est du francais."}
                yield {"type": "final", "response": LLMResponse(text="Ceci est du francais.", usage={}), "provider": "mock", "model": "mock"}

        monkeypatch.setattr(platform.router, "stream", think_stream)
        r = client.post(
            "/chat/stream",
            json={"messages": [{"role": "user", "content": "Bonjour"}], "tools": ["image_info"]},
        )
        assert r.status_code == 200, r.text
        assert len(stream_calls) == 4
        assert stream_calls[0]["think"] == "ABSENT"
        assert stream_calls[1]["think"] == "ABSENT"
        assert stream_calls[2]["think"] is False  # final-answer nudge
        assert stream_calls[3]["think"] is False  # language rewrite

        # 2) Legacy router whose stream signature has NO think and NO **kwargs
        client2 = TestClient(create_app(str(tmp_path / "h2")))
        platform2 = client2.app.state.platform
        monkeypatch.setattr(platform2.registry, "invoke", _ok_invoke)
        legacy_count = 0

        async def legacy_stream(
            *,
            provider=None,
            model=None,
            system="",
            messages=None,
            tools=None,
            task_class=None,
            reasoning="",
            session_id=None,
            pin=False,
        ):
            nonlocal legacy_count
            legacy_count += 1
            if legacy_count == 1:
                call = ToolCall(id="c1", name="image_info", arguments={"path": "p.png"})
                yield {"type": "final", "response": LLMResponse(text="", tool_calls=[call], usage={}), "provider": "mock", "model": "mock"}
            elif legacy_count == 2:
                yield {"type": "final", "response": LLMResponse(text="", usage={}), "provider": "mock", "model": "mock"}
            elif legacy_count == 3:
                yield {"type": "text", "text": "This is English prose."}
                yield {"type": "final", "response": LLMResponse(text="This is English prose.", usage={}), "provider": "mock", "model": "mock"}
            else:
                yield {"type": "text", "text": "Ceci est du francais."}
                yield {"type": "final", "response": LLMResponse(text="Ceci est du francais.", usage={}), "provider": "mock", "model": "mock"}

        monkeypatch.setattr(platform2.router, "stream", legacy_stream)
        r2 = client2.post(
            "/chat/stream",
            json={"messages": [{"role": "user", "content": "Bonjour"}], "tools": ["image_info"]},
        )
        assert r2.status_code == 200, r2.text
        assert legacy_count == 4


# --------------------------------------------------------------------------- #
# 2. Track 2 — Detection, Recheck, Probes, Registry & GET /models
# --------------------------------------------------------------------------- #


class TestFirstClassEngineDetectionAndProbes:
    def test_registry_not_ollama_and_self_answering_invariants(self, tmp_path: Path):
        assert KIND_RULES == 2
        assert {"omlx", "tensorfold", "strata"} <= probes.RECHECK_TO
        assert {"omlx", "tensorfold", "strata"} <= FleetRegistry._NOT_OLLAMA_KINDS
        # Proxy-safety invariant stays fail-closed!
        assert FleetRegistry._SELF_ANSWERING_KINDS == frozenset({"ollama", "vllm"})

        cfg = Config(home=tmp_path, project_root=tmp_path)
        reg = FleetRegistry(cfg, persist=lambda *a, **k: None)
        for kind, port in (("omlx", 8800), ("tensorfold", 8801), ("strata", 8802)):
            reg.add(FleetNode(id=f"n-{kind}", label=kind, base_url=f"http://127.0.0.1:{port}", kind=kind))
            assert reg.ollama_style_ok(f"http://127.0.0.1:{port}") is False
            # MUST-FIX #2: library abilities & plain-word reasons defined for all 3 kinds.
            assert kind in fleet_library.ABILITIES
            assert kind in fleet_library.NO_DOWNLOAD_WORDS
            assert kind in fleet_library.NO_ACTION_WORDS
            tv = fleet_library.target_view(
                fleet_library.Target(f"n-{kind}", kind, kind, f"http://127.0.0.1:{port}", True)
            )
            assert tv["downloads"] is False
            assert tv["download_why"] == fleet_library.NO_DOWNLOAD_WORDS[kind]
            assert tv["actions"]["load"] is False
            assert tv["actions"]["unload"] is False
            assert tv["actions"]["remove"] is False
            assert tv["actions"]["why"] == fleet_library.NO_ACTION_WORDS[kind]

    def test_detect_kind_omlx_tensorfold_strata_and_zero_extra_roundtrips(self):
        def make_getter(routes: dict[str, _FakeResp]):
            calls: list[str] = []

            def _get(url: str, headers: dict[str, str] | None = None):
                path = "/" + url.split("://", 1)[1].split("/", 1)[1]
                calls.append(path)
                return routes.get(path, _FakeResp(404))

            return _get, calls

        # oMLX via /v1/models owned_by
        g, calls = make_getter({
            "/v1/models": _FakeResp(200, json_body={"data": [{"id": "Qwen3-Coder:coding", "owned_by": "oMLX"}]}),
        })
        assert probes.detect_kind("http://127.0.0.1:8000", get=g) == ("omlx", "")
        assert calls == ["/model/info", "/api/version", "/metrics", "/api/v1/models", "/models", "/v1/models"]

        # TensorFold via /metrics tensorfold_ (early return at step 3!)
        g, calls = make_getter({
            "/metrics": _FakeResp(200, text="# TYPE tensorfold_requests_running gauge\ntensorfold_requests_running 1\n"),
        })
        assert probes.detect_kind("http://127.0.0.1:8001", get=g) == ("tensorfold", "")
        assert calls == ["/model/info", "/api/version", "/metrics"]

        # TensorFold via /v1/models owned_by when /metrics is 404
        g, calls = make_getter({
            "/v1/models": _FakeResp(200, json_body={"data": [{"id": "TensorFold/GLM-4.7-Flash", "owned_by": "TensorFold"}]}),
        })
        assert probes.detect_kind("http://127.0.0.1:8002", get=g) == ("tensorfold", "")

        # Strata via /v1/models owned_by
        g, calls = make_getter({
            "/v1/models": _FakeResp(200, json_body={"data": [{"id": "Qwen3-235B-MoE", "owned_by": "strata"}]}),
        })
        assert probes.detect_kind("http://127.0.0.1:8003", get=g) == ("strata", "")

        # Generic openai-compat unchanged (still exactly 6 paths, no extra round-trips)
        g, calls = make_getter({
            "/v1/models": _FakeResp(200, json_body={"data": [{"id": "custom-model", "owned_by": "organization-owner"}]}),
        })
        assert probes.detect_kind("http://127.0.0.1:8004", get=g) == ("openai-compat", "")
        assert len(calls) == 6

    def test_recheck_kinds_upgrades_saved_openai_compat_under_kind_rules_1(self, tmp_path: Path):
        cfg = Config(home=tmp_path, project_root=tmp_path)
        reg = FleetRegistry(cfg, persist=lambda *a, **k: None)
        for nid, port, kr in (
            ("box-omlx", 8100, 1),
            ("box-tf", 8101, 0),
            ("box-strata", 8102, 1),
        ):
            reg.add(FleetNode(
                id=nid, label=nid, base_url=f"http://127.0.0.1:{port}",
                kind="openai-compat", kind_rules=kr,
            ))

        def fake_detect(url: str, **_kw):
            if ":8100" in url:
                return "omlx", ""
            if ":8101" in url:
                return "tensorfold", ""
            return "strata", ""

        changed = probes.recheck_kinds(reg, detect=fake_detect, now=lambda: 1_900_000_000.0)
        assert sorted(changed) == ["box-omlx", "box-strata", "box-tf"]
        assert {n.id: (n.kind, n.kind_rules) for n in reg.nodes()} == {
            "box-omlx": ("omlx", KIND_RULES),
            "box-tf": ("tensorfold", KIND_RULES),
            "box-strata": ("strata", KIND_RULES),
        }
        assert probes.recheck_candidates(reg) == []

    def test_probe_omlx_status_admin_fallback_and_401_graceful(self):
        node = FleetNode(id="omlx", label="oMLX", base_url="http://127.0.0.1:8000", kind="omlx")
        seen_auth: list[tuple[str, str | None]] = []

        # Case 1: /v1/models/status succeeds and inherits Bearer key
        def get_status(url: str, headers: dict[str, str] | None = None):
            seen_auth.append((url, (headers or {}).get("Authorization")))
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={
                    "data": [
                        {"id": "Qwen3-Coder:coding", "root": "mlx-community/Qwen3-Coder"},
                        {"id": "Gemma-4-26B", "context_length": 32768},
                    ]
                })
            if url.endswith("/v1/models/status"):
                return _FakeResp(200, json_body={
                    "models": [
                        {
                            "id": "Qwen3-Coder:coding",
                            "loaded": True,
                            "size_bytes": 18_000_000_000,
                            "settings": {"max_context_window": 65536},
                        },
                        {"id": "Gemma-4-26B", "state": "unloaded", "size_bytes": 14_000_000_000},
                    ]
                })
            return _FakeResp(404)

        snap, _ = probes.probe_node(node, get=get_status, headers={"Authorization": "Bearer secret-omlx"})
        assert snap.status == "online"
        assert snap.metrics is None and snap.metrics_supported is False
        by_id = {m.id: m for m in snap.models}
        assert by_id["Qwen3-Coder:coding"].loaded is True
        assert by_id["Qwen3-Coder:coding"].max_model_len == 65536
        assert by_id["Qwen3-Coder:coding"].size_bytes == 18_000_000_000
        assert by_id["Qwen3-Coder:coding"].hf_id == "mlx-community/Qwen3-Coder"
        assert by_id["Gemma-4-26B"].loaded is False
        assert by_id["Gemma-4-26B"].context_length == 32768
        assert all(auth == "Bearer secret-omlx" for _u, auth in seen_auth)

        # Case 2: /v1/models/status 404 -> falls back to /admin/api/models
        def get_admin(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "m1"}]})
            if url.endswith("/admin/api/models"):
                return _FakeResp(200, json_body=[{"id": "m1", "state": "loaded", "max_model_len": 131072}])
            return _FakeResp(404)

        snap2, _ = probes.probe_node(node, get=get_admin)
        assert snap2.status == "online"
        assert snap2.models[0].loaded is True
        assert snap2.models[0].max_model_len == 131072

        # Case 3: both status and admin return 401 -> /v1/models still succeeds cleanly!
        def get_locked(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "m1", "max_model_len": 32768}]})
            return _FakeResp(401)

        snap3, _ = probes.probe_node(node, get=get_locked)
        assert snap3.status == "online"
        assert len(snap3.models) == 1
        assert snap3.models[0].loaded is None
        assert snap3.models[0].max_model_len == 32768

        # Case 4 (MUST-FIX #3 + NIT #5): profile alias merge (<model>:<profile>),
        # strict bool ("false" never coerced to True), size_bytes=0 -> None, and
        # non-JSON 200 on /v1/models/status falling back cleanly to /admin/api/models.
        def get_edge(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={
                    "data": [
                        {"id": "Qwen3-Coder:coding"},
                        {"id": "Qwen3-Coder:chat"},
                        {"id": "StringBoolModel"},
                    ]
                })
            if url.endswith("/v1/models/status"):
                return _FakeResp(200, text="<html>not json</html>")
            if url.endswith("/admin/api/models"):
                return _FakeResp(200, json_body={
                    "models": [
                        {
                            "id": "Qwen3-Coder",
                            "loaded": True,
                            "size_bytes": 0,
                            "settings": {"max_context_window": 65536},
                        },
                        {
                            "id": "StringBoolModel",
                            "loaded": "false",
                            "size_bytes": 0,
                        },
                    ]
                })
            return _FakeResp(404)

        snap4, _ = probes.probe_node(node, get=get_edge)
        assert snap4.status == "online"
        by4 = {m.id: m for m in snap4.models}
        assert set(by4) == {"Qwen3-Coder:coding", "Qwen3-Coder:chat", "StringBoolModel"}
        assert by4["Qwen3-Coder:coding"].loaded is True
        assert by4["Qwen3-Coder:coding"].max_model_len == 65536
        assert by4["Qwen3-Coder:coding"].size_bytes is None  # 0 -> None, never 0
        assert by4["Qwen3-Coder:chat"].loaded is True
        assert by4["Qwen3-Coder:chat"].max_model_len == 65536
        assert by4["StringBoolModel"].loaded is None  # string "false" NOT bool("false")==True
        assert by4["StringBoolModel"].size_bytes is None

    def test_probe_tensorfold_rich_health_minimalist_health_and_prometheus(self):
        node = FleetNode(id="tf", label="TensorFold", base_url="http://127.0.0.1:8010", kind="tensorfold")

        # Case 1: Rich /health telemetry (unreadable fields stay None!)
        def get_rich(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={
                    "data": [{"id": "TensorFold/GLM-4.7-Flash", "context_length": 65536, "root": "zai/GLM-4.7-Flash"}]
                })
            if url.endswith("/health"):
                return _FakeResp(200, json_body={
                    "status": "ok",
                    "live": {"connections": 2, "waiting": 1},
                    "decode_tokens_per_second": 74.5,
                    "prefill_tokens_per_second": 910.0,
                })
            return _FakeResp(404)

        snap, _ = probes.probe_node(node, get=get_rich)
        assert snap.status == "online"
        assert snap.models[0].loaded is True
        assert snap.models[0].context_length == 65536
        assert snap.models[0].hf_id == "zai/GLM-4.7-Flash"
        assert snap.metrics_supported is True
        assert snap.metrics is not None
        assert snap.metrics.requests_running == 2.0
        assert snap.metrics.requests_waiting == 1.0
        assert snap.metrics.kv_cache_usage is None
        assert snap.metrics.generation_tokens_total is None
        assert snap.rates is not None
        assert snap.rates.generation_tps == 74.5
        assert snap.rates.prompt_tps == 910.0

        # Case 2: Minimalist {"status": "ok"} -> NO fabricated zeros!
        def get_minimal(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "TensorFold/GLM-4.7-Flash"}]})
            if url.endswith("/health"):
                return _FakeResp(200, json_body={"status": "ok"})
            return _FakeResp(404)

        snap_min, _ = probes.probe_node(node, get=get_minimal)
        assert snap_min.status == "online"
        assert snap_min.models[0].loaded is True
        assert snap_min.metrics_supported is False
        assert snap_min.metrics is None
        assert snap_min.rates is None

        # Case 3: Open /v1/metrics with tensorfold_* Prometheus counters
        def get_prom(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "m1"}]})
            if url.endswith("/health"):
                return _FakeResp(200, json_body={"status": "ok"})
            if url.endswith("/v1/metrics"):
                return _FakeResp(
                    200,
                    text=(
                        "tensorfold_requests_running 3\n"
                        "tensorfold_requests_waiting 0\n"
                        "tensorfold_generation_tokens_total 12345\n"
                    ),
                )
            return _FakeResp(404)

        snap_prom, _ = probes.probe_node(node, get=get_prom)
        assert snap_prom.metrics_supported is True
        assert snap_prom.metrics is not None
        assert snap_prom.metrics.requests_running == 3.0
        assert snap_prom.metrics.requests_waiting == 0.0
        assert snap_prom.metrics.generation_tokens_total == 12345.0
        assert snap_prom.metrics.prompt_tokens_total is None

        # Case 4 (NIT #2): negative sentinels like -1 on /health become None
        def get_negative(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "m1"}]})
            if url.endswith("/health"):
                return _FakeResp(200, json_body={
                    "status": "ok",
                    "live": {"connections": -1, "waiting": -2},
                    "decode_tokens_per_second": -5.0,
                    "prefill_tokens_per_second": -1.0,
                })
            return _FakeResp(404)

        snap_neg, _ = probes.probe_node(node, get=get_negative)
        assert snap_neg.metrics is None
        assert snap_neg.rates is None
        assert snap_neg.metrics_supported is False

    def test_fleet_sampler_preserves_tensorfold_health_rates_across_cycles_and_honors_counter_reset(
        self, tmp_path: Path
    ):
        # MUST-FIX #1: FleetSampler._record_result preserves instantaneous /health
        # rates across 2+ cycles while keeping counter_reset=True honest.
        cfg = Config(home=tmp_path, project_root=tmp_path)
        reg = FleetRegistry(cfg, persist=lambda *a, **k: None)
        tf_node = FleetNode(id="tf", label="TensorFold", base_url="http://127.0.0.1:8010", kind="tensorfold")
        reg.add(tf_node)

        t = [100.0]
        cycle = [0]

        def fake_probe(node: FleetNode, **_kw):
            cycle[0] += 1
            if cycle[0] <= 2:
                return (
                    NodeSnapshot(
                        node=node,
                        status="online",
                        evidence="direct",
                        metrics_supported=True,
                        metrics=NodeMetrics(requests_running=float(cycle[0]), requests_waiting=0.0),
                        rates=NodeRates(generation_tps=50.0 + cycle[0], prompt_tps=800.0),
                        models=[ModelEntry(id="TensorFold/GLM-4.7-Flash", loaded=True)],
                    ),
                    [],
                )
            # Cycle 3: simulate counter going backwards (reset) -> probe_rates MUST NOT overwrite reset!
            return (
                NodeSnapshot(
                    node=node,
                    status="online",
                    evidence="direct",
                    metrics_supported=True,
                    metrics=NodeMetrics(requests_running=1.0, generation_tokens_total=5.0),
                    rates=NodeRates(generation_tps=99.0),
                ),
                [],
            )

        sampler = FleetSampler(reg, clock=lambda: t[0], probe=fake_probe)
        sampler.sample_once(force=True)
        s1 = sampler.latest("tf")
        assert s1 is not None and s1.rates is not None
        assert s1.rates.generation_tps == 51.0
        assert s1.rates.prompt_tps == 800.0

        t[0] = 105.0
        sampler.sample_once(force=True)
        s2 = sampler.latest("tf")
        assert s2 is not None and s2.rates is not None
        assert s2.rates.window_seconds == 5.0
        assert s2.rates.generation_tps == 52.0
        assert s2.rates.prompt_tps == 800.0
        assert s2.rates.counter_reset is False

        # Seed a counter sample, then force a backwards counter reset -> rates must stay None
        sampler._record_result(
            tf_node,
            NodeSnapshot(
                node=tf_node,
                status="online",
                metrics_supported=True,
                metrics=NodeMetrics(generation_tokens_total=100.0),
            ),
            [],
        )
        t[0] = 110.0
        sampler.sample_once(force=True)
        s_reset = sampler.latest("tf")
        assert s_reset is not None and s_reset.rates is not None
        assert s_reset.rates.counter_reset is True
        assert s_reset.rates.generation_tps is None

    def test_probe_strata_health_loaded_and_props_context_fallback(self):
        node = FleetNode(id="st", label="Strata", base_url="http://127.0.0.1:8020", kind="strata")

        # Case 1: /health names active model + /props supplies n_ctx
        def get_strata(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={
                    "data": [
                        {"id": "Qwen3-235B-MoE", "root": "Qwen/Qwen3-235B-A22B"},
                        {"id": "cold-model"},
                    ]
                })
            if url.endswith("/health"):
                return _FakeResp(200, json_body={"status": "ok", "loaded": True, "model": "Qwen3-235B-MoE"})
            if url.endswith("/props"):
                return _FakeResp(200, json_body={"default_generation_settings": {"n_ctx": 65536}})
            return _FakeResp(404)

        snap, _ = probes.probe_node(node, get=get_strata)
        assert snap.status == "online"
        by_id = {m.id: m for m in snap.models}
        assert by_id["Qwen3-235B-MoE"].loaded is True
        assert by_id["Qwen3-235B-MoE"].context_length == 65536
        # MUST-FIX #4: never stamp the loaded model's /props n_ctx onto a cold model!
        assert by_id["cold-model"].loaded is False
        assert by_id["cold-model"].context_length is None

        # Case 2: single listed model with /health loaded=True and model omitted -> loaded=True + /props
        def get_strata_solo(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "solo-moe"}]})
            if url.endswith("/health"):
                return _FakeResp(200, json_body={"status": "ok", "loaded": True})
            if url.endswith("/props"):
                return _FakeResp(200, json_body={"context_length": 49152})
            return _FakeResp(404)

        snap2, _ = probes.probe_node(node, get=get_strata_solo)
        assert snap2.models[0].loaded is True
        assert snap2.models[0].context_length == 49152

        # Case 3 (MUST-FIX #4): multiple listed models + /health loaded=True with model omitted -> honest None
        def get_strata_multi_unnamed(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "m1"}, {"id": "m2"}]})
            if url.endswith("/health"):
                return _FakeResp(200, json_body={"status": "ok", "loaded": True})
            return _FakeResp(404)

        snap3, _ = probes.probe_node(node, get=get_strata_multi_unnamed)
        assert [m.loaded for m in snap3.models] == [None, None]

        # Case 4 (MUST-FIX #4): /health loaded=False skips /props completely and marks models loaded=False
        props_hits: list[str] = []

        def get_strata_unloaded(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "m1"}]})
            if url.endswith("/health"):
                return _FakeResp(200, json_body={"status": "ok", "loaded": False})
            if url.endswith("/props"):
                props_hits.append(url)
                return _FakeResp(200, json_body={"n_ctx": 32768})
            return _FakeResp(404)

        snap4, _ = probes.probe_node(node, get=get_strata_unloaded)
        assert snap4.models[0].loaded is False
        assert snap4.models[0].context_length is None
        assert props_hits == []

        # Case 5 (MUST-FIX #4): /health loaded=True with mismatched model -> listed models marked False, /props skipped
        def get_strata_mismatch(url: str, headers: dict[str, str] | None = None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "m1"}]})
            if url.endswith("/health"):
                return _FakeResp(200, json_body={"status": "ok", "loaded": True, "model": "other-model"})
            if url.endswith("/props"):
                props_hits.append(url)
                return _FakeResp(200, json_body={"n_ctx": 32768})
            return _FakeResp(404)

        snap5, _ = probes.probe_node(node, get=get_strata_mismatch)
        assert snap5.models[0].loaded is False
        assert snap5.models[0].context_length is None
        assert props_hits == []

    @pytest.mark.asyncio
    async def test_get_models_exposes_loaded_and_context_window_before_reasoning_default(
        self, tmp_path: Path, monkeypatch
    ):
        # MUST-FIX #6: forbid any real TCP/HTTP sockets and exercise the real
        # `source="endpoint"` fleet discovery path via discover_models!
        def _forbid_network(*args, **kwargs):
            raise AssertionError("GET /models test must never open live TCP sockets")

        monkeypatch.setattr(httpx, "get", _forbid_network)
        monkeypatch.setattr(httpx.Client, "get", _forbid_network)
        monkeypatch.setattr(httpx.AsyncClient, "get", _forbid_network)

        app = create_app(str(tmp_path / "home"))
        d = app.state.d
        nodes = {
            "omlx": FleetNode(id="omlx", label="oMLX", base_url="http://127.0.0.1:8800", kind="omlx", routable=True),
            "tf": FleetNode(id="tf", label="TensorFold", base_url="http://127.0.0.1:8801", kind="tensorfold", routable=True),
            "strata": FleetNode(id="strata", label="Strata", base_url="http://127.0.0.1:8802", kind="strata", routable=True),
        }
        snaps = {
            "omlx": NodeSnapshot(
                node=nodes["omlx"],
                status="online",
                models=[ModelEntry(id="Qwen3-Coder:coding", loaded=True, max_model_len=65536)],
            ),
            "tf": NodeSnapshot(
                node=nodes["tf"],
                status="online",
                models=[ModelEntry(id="TensorFold/GLM-4.7-Flash", loaded=True, context_length=131072)],
            ),
            "strata": NodeSnapshot(
                node=nodes["strata"],
                status="online",
                models=[ModelEntry(id="Qwen3-235B-MoE", loaded=True, context_length=49152)],
            ),
        }
        fake_fleet = SimpleNamespace(
            routable_nodes=lambda: list(nodes.values()),
            get=lambda nid: nodes.get(nid),
            children_of=lambda _nid: [],
            model_capability=lambda _p, _m: {},
            model_caps=lambda _p, _m: {},
            key_for=lambda _n: "",
            ollama_style_ok=lambda _u: False,
        )
        fake_sampler = SimpleNamespace(latest=lambda nid: snaps.get(nid))
        monkeypatch.setattr(d, "fleet", fake_fleet, raising=False)
        monkeypatch.setattr(d, "fleet_sampler", fake_sampler, raising=False)
        discovered_map = {
            "fleet-omlx": ["Qwen3-Coder:coding"],
            "fleet-tf": ["TensorFold/GLM-4.7-Flash"],
            "fleet-strata": ["Qwen3-235B-MoE"],
        }
        monkeypatch.setattr(
            "iron_jarvis.providers.discovery.discover_models",
            lambda prov, _cred=None, **_kw: list(discovered_map.get(prov, [])),
        )
        monkeypatch.setattr(
            "iron_jarvis.providers.cli_detect.detect_cli_providers",
            lambda configured=None: [],
        )

        status, body = await asgi(app, "GET", "/models")
        assert status == 200, body
        by_pair = {(r["provider"], r["model"]): r for r in body.get("models") or []}
        for pair, expected_ctx in (
            (("fleet-omlx", "Qwen3-Coder:coding"), 65536),
            (("fleet-tf", "TensorFold/GLM-4.7-Flash"), 131072),
            (("fleet-strata", "Qwen3-235B-MoE"), 49152),
        ):
            row = by_pair[pair]
            keys = list(row)
            assert row.get("source") == "endpoint"
            assert keys[-1] == "reasoning_default"
            assert row.get("loaded") is True
            assert row.get("context_window") == expected_ctx
            assert keys.index("loaded") < keys.index("reasoning_default")
            assert keys.index("context_window") < keys.index("reasoning_default")


# --------------------------------------------------------------------------- #
# 3. Track 3 — Strata Non-Stream Read Timeout (180s) + Engine Timings Capture
# --------------------------------------------------------------------------- #


class TestStrataTimeoutAndEngineTimings:
    @pytest.mark.asyncio
    async def test_strata_complete_timeout_180s_and_other_kinds_keep_60s(self):
        assert LOCAL_OFFLOAD_COMPLETE_READ_S == 180.0
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append((str(request.url), dict(request.extensions.get("timeout") or {})))
            return httpx.Response(200, json=_OK_BODY)

        def make_client() -> httpx.AsyncClient:
            return httpx.AsyncClient(timeout=60.0, transport=httpx.MockTransport(handler))

        strata_node = FleetNode(id="st", label="Strata", base_url="http://127.0.0.1:8030", kind="strata", default_model="moe")
        vllm_node = FleetNode(id="vl", label="vLLM", base_url="http://127.0.0.1:8031", kind="vllm", default_model="qwen")
        omlx_node = FleetNode(id="ox", label="oMLX", base_url="http://127.0.0.1:8032", kind="omlx", default_model="qwen")

        strata_adapter = adapter_for(strata_node)
        vllm_adapter = adapter_for(vllm_node)
        omlx_adapter = adapter_for(omlx_node)
        hosted_adapter = OpenAIAdapter(model="gpt-4o-mini", api_key="k")
        assert isinstance(strata_adapter, FleetAdapter)
        assert strata_adapter._complete_timeout_s == LOCAL_OFFLOAD_COMPLETE_READ_S
        assert vllm_adapter._complete_timeout_s == LOCAL_OFFLOAD_COMPLETE_READ_S
        assert omlx_adapter._complete_timeout_s == LOCAL_OFFLOAD_COMPLETE_READ_S
        assert hosted_adapter._complete_timeout_s is None
        assert hosted_adapter._complete_kw() == {}

        async with make_client() as c1, make_client() as c2, make_client() as c3, make_client() as c4:
            strata_adapter._http = c1
            vllm_adapter._http = c2
            omlx_adapter._http = c3
            hosted_adapter._http = c4
            await strata_adapter.complete(system="", messages=_MSG, tools=[])
            await vllm_adapter.complete(system="", messages=_MSG, tools=[])
            await omlx_adapter.complete(system="", messages=_MSG, tools=[])
            await hosted_adapter.complete(system="", messages=_MSG, tools=[])

        assert seen[0][1] == {"connect": 60.0, "read": 180.0, "write": 60.0, "pool": 60.0}
        assert seen[1][1] == {"connect": 60.0, "read": 180.0, "write": 60.0, "pool": 60.0}
        assert seen[2][1] == {"connect": 60.0, "read": 180.0, "write": 60.0, "pool": 60.0}
        assert seen[3][1] == {"connect": 60.0, "read": 60.0, "write": 60.0, "pool": 60.0}

        # NIT #3: non-finite complete_timeout_s (inf / nan) rejected to None
        assert OpenAIAdapter(model="m", complete_timeout_s=float("inf"))._complete_timeout_s is None
        assert OpenAIAdapter(model="m", complete_timeout_s=float("nan"))._complete_timeout_s is None
        assert OpenAIAdapter(model="m", complete_timeout_s=-5.0)._complete_timeout_s is None

    @pytest.mark.asyncio
    async def test_captures_llamacpp_timings_and_lmstudio_stats_without_altering_usage(self):
        # 1) Non-streaming llama.cpp timings
        resp_llama = OpenAIAdapter._parse({
            **_OK_BODY,
            "timings": {"prompt_per_second": 812.5, "predicted_per_second": 46.2, "cache_n": 1024},
        })
        assert resp_llama.usage == {"input_tokens": 12, "output_tokens": 4}
        assert resp_llama.extra["timings"] == {
            "prompt_per_second": 812.5,
            "predicted_per_second": 46.2,
            "cache_n": 1024,
        }

        # 2) Non-streaming LM Studio stats
        resp_lms = OpenAIAdapter._parse({
            **_OK_BODY,
            "stats": {"tokens_per_second": 63.4, "time_to_first_token": 0.42},
        })
        assert resp_lms.usage == {"input_tokens": 12, "output_tokens": 4}
        assert resp_lms.extra["timings"] == {
            "tokens_per_second": 63.4,
            "time_to_first_token": 0.42,
        }

        # 3) Golden response with no timings/stats keeps extra empty;
        # NaN/Inf/bool values are rejected and never set empty extra["timings"]={}.
        resp_plain = OpenAIAdapter._parse(_OK_BODY)
        assert resp_plain.extra == {}
        assert _extract_engine_timings({
            "timings": {"prompt_per_second": float("nan"), "predicted_per_second": float("inf"), "cache_n": True},
            "stats": {"tokens_per_second": False, "time_to_first_token": float("-inf")},
        }) is None
        resp_bad_timings = OpenAIAdapter._parse({
            **_OK_BODY,
            "timings": {"prompt_per_second": float("nan"), "cache_n": True},
        })
        assert resp_bad_timings.extra == {}

        # 4) Streaming captures stats into final.extra["timings"]
        sse_stats = (
            'data: {"choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":2},'
            '"stats":{"tokens_per_second":55.0,"time_to_first_token":0.25}}\n\n'
            "data: [DONE]\n\n"
        )

        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=sse_stats, headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            adapter = OpenAIAdapter(
                model="local-lms",
                base_url="http://127.0.0.1:1234/v1/chat/completions",
                http=client,
            )
            frames = [f async for f in adapter.stream(system="", messages=_MSG, tools=[])]
        final = frames[-1]["response"]
        assert final.usage == {"input_tokens": 10, "output_tokens": 2}
        assert final.extra["timings"] == {"tokens_per_second": 55.0, "time_to_first_token": 0.25}


# --------------------------------------------------------------------------- #
# 4. Track 4 — Gemma 4 Thinking Tags + 7-Family Dialect & Span-Edit Parity
# --------------------------------------------------------------------------- #


class TestGemma4ThinkingAndModelDialects:
    @pytest.mark.parametrize(
        ("sample", "expected"),
        [
            ("<|thought|>step 1\nstep 2<|/thought|>Final answer.", ("step 1\nstep 2", "Final answer.")),
            ("  <|thought|>inner<|/thought|>  Done", ("inner", "Done")),
            ("<|channel>thought\nreasoning line 1\nline 2<channel|>answer", ("reasoning line 1\nline 2", "answer")),
            ("<|channel>thought reasoning<channel|>answer", (" reasoning", "answer")),
            ("<|channel>thought<channel|>answer", ("", "answer")),
            ("<|channel>thought", ("", "")),
            ("  <|channel>thought", ("", "")),
            ("<|channel>thought\n", ("", "")),
            ("<|channel>thought\nstill thinking", ("still thinking", "")),
            ("<|thought|>unclosed thought", ("unclosed thought", "")),
            ("<|channel>other", None),
            ("<|channel>thoug", None),
            ("plain answer with <|thought|> later", None),
            (
                "<|channel|>analysis<|message|>plan<|end|><|channel|>final<|message|>done",
                ("plan", "done"),
            ),
        ],
    )
    def test_gemma4_think_splitter_1char_parity_with_split_think_text(
        self, sample: str, expected: tuple[str, str] | None
    ):
        assert split_think_text(sample) == expected

        # Feed 1 character at a time AND in 3-char chunks to prove exact streaming parity.
        for step in (1, 3, len(sample) or 1):
            splitter = ThinkSplitter()
            thinking_parts: list[str] = []
            text_parts: list[str] = []
            for i in range(0, len(sample), step):
                for kind, piece in splitter.feed(sample[i : i + step]):
                    if kind == "thinking":
                        thinking_parts.append(piece)
                    else:
                        text_parts.append(piece)
            for kind, piece in splitter.flush():
                if kind == "thinking":
                    thinking_parts.append(piece)
                else:
                    text_parts.append(piece)

            streamed_think = "".join(thinking_parts)
            streamed_text = "".join(text_parts)
            if expected is None:
                assert streamed_think == ""
                assert streamed_text == sample
            else:
                assert (streamed_think, streamed_text) == expected

    @pytest.mark.parametrize(
        ("provider", "model", "expected_family", "expected_dialect_id"),
        [
            ("fleet-vllm", "Qwen3.8-Flash-Next", "qwen", "qwen"),
            ("fleet-omlx", "Qwen3-Coder-30B-A3B:coding", "qwen", "qwen"),
            ("fleet-tf", "TensorFold/GLM-4.7-Flash", "glm", "generic"),
            ("fleet-vllm", "nvidia/Llama-3.3-Nemotron-Super-49B", "generic", "generic"),
            ("fleet-omlx", "mlx-community/gemma-4-26b-a4b", "generic", "generic"),
            ("fleet-omlx", "LiquidAI/LFM2.5-1.2B-Instruct", "generic", "generic"),
            ("fleet-strata", "openai/gpt-oss-120b", "generic", "generic"),
        ],
    )
    def test_modern_local_model_families_and_span_edits(
        self, provider: str, model: str, expected_family: str, expected_dialect_id: str
    ):
        family, dialect = dialects.resolve("auto", provider, model)
        assert family == expected_family
        assert dialect.id == expected_dialect_id

        # Every one of these 7 families must support span edits (`start`/`end`):
        # QWEN exposes them on its `edit` tool schema; GENERIC exposes Jarvis's
        # own `edit_file` (not hidden by `dialect.hides`, unlike GPT's Codex dialect).
        if dialect.id == "qwen":
            edit_tool = dialect.lookup("edit")
            assert edit_tool is not None
            props = edit_tool.input_schema.get("properties") or {}
            assert "start" in props and "end" in props
        else:
            assert dialect.id == "generic"
            assert "edit_file" not in dialect.hides
            hints = dialects.dialect_hints(dialect, ["read_file", "edit_file"], ["read_file", "edit_file"])
            assert "start" in hints and "end" in hints
