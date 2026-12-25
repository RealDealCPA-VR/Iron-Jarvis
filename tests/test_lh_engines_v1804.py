"""Proof tests for Window-Aware Local Frontier Engine upgrades (v1.804.0).

Offline, falsifiable tests with zero live sockets, zero bare sleeps, and zero
secret-shaped values covering all 4 deliverables:
1. Multi-engine window discovery (Ollama /api/ps+/api/show, llama.cpp /props,
   LM Studio /api/v0/models, vLLM/oMLX/TensorFold/Strata /v1/models, discovery
   window hints), VRAM-spill detection (`vram_spilled`, `vram_ratio`), and
   cold 256K-1M `OllamaAdapter.requested_num_ctx()` scaling without CPU spill.
2. Model-family coding sampling defaults (`coding_sampling_defaults`) +
   `sampling` plumbing in `OllamaAdapter` and `OpenAIAdapter` with memoized
   HTTP 400 `min_p` stripping (complete & stream) and byte-identical defaults.
3. KV-cache slot pinning (`slot_id` -> `id_slot` + `cache_prompt` strictly
   gated to llama.cpp-compatible local servers with 400 memoization), bounded
   single-flight idempotent `prewarm_prefix()` (respecting `egress.LOCAL_ONLY`
   and `own_work`), and `own_work` interactive-priority helpers.
4. Grammar/JSON-constrained local tool repair (`PromptedToolsAdapter` repair
   rounds, `repair_args_schema_format()`, `OllamaAdapter` `format` kwarg +
   400 downgrade/fallback, local `OpenAIAdapter` `response_format` fallback).
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from iron_jarvis.core.events import EventBus
from iron_jarvis.fleet import probes
from iron_jarvis.fleet import windows as fleet_windows
from iron_jarvis.fleet.adapter import adapter_for
from iron_jarvis.fleet.models import FleetNode, ModelEntry, NodeSnapshot
from iron_jarvis.providers import discovery, egress, own_work, reply_budget
from iron_jarvis.providers.adapters import ollama as ollama_mod
from iron_jarvis.providers.adapters import openai as openai_mod
from iron_jarvis.providers.adapters.base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
)
from iron_jarvis.providers.adapters.ollama import (
    AUTO_LARGE_OLLAMA_NUM_CTX,
    AUTO_MEDIUM_OLLAMA_NUM_CTX,
    DEFAULT_OLLAMA_NUM_CTX,
    OLLAMA_MIN_NUM_CTX,
    OllamaAdapter,
    auto_ollama_num_ctx,
)
from iron_jarvis.providers.adapters.openai import (
    PREWARM_COOLDOWN_S,
    OpenAIAdapter,
    reset_prewarm_for_tests,
)
from iron_jarvis.providers.adapters.prompted_tools import (
    PromptedToolsAdapter,
    repair_args_schema_format,
)
from iron_jarvis.providers.local import coding_sampling_defaults
from iron_jarvis.providers.manager import ProviderManager
from iron_jarvis.providers.reply_budget import ReplyBudget
from iron_jarvis.providers.router import ModelRouter, sampling_kw_for, slot_kw_for

_MSG = [LLMMessage(role="user", content="inspect app.py")]
_OK_OPENAI = {
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "ok"},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 20, "completion_tokens": 5},
}
_OK_SSE = (
    'data: {"choices":[{"index":0,"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\n'
    'data: {"choices":[],"usage":{"prompt_tokens":20,"completion_tokens":5}}\n\n'
    "data: [DONE]\n\n"
)
_OK_OLLAMA = {
    "model": "qwen3:32b",
    "message": {"role": "assistant", "content": "ok"},
    "done": True,
    "done_reason": "stop",
    "prompt_eval_count": 20,
    "eval_count": 5,
}
_OK_OLLAMA_NDJSON = (
    json.dumps({"message": {"role": "assistant", "content": "ok"}, "done": False})
    + "\n"
    + json.dumps(
        {
            "message": {"role": "assistant", "content": ""},
            "done": True,
            "done_reason": "stop",
            "prompt_eval_count": 20,
            "eval_count": 5,
        }
    )
    + "\n"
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
def _clean_state(monkeypatch):
    openai_mod._NO_MIN_P_MODELS.clear()
    openai_mod._NO_SLOT_MODELS.clear()
    openai_mod._NO_RESPONSE_FORMAT_MODELS.clear()
    openai_mod._NO_CHAT_TEMPLATE_KWARGS_MODELS.clear()
    openai_mod._NO_STREAM_OPTIONS_ENDPOINTS.clear()
    ollama_mod._NO_NATIVE_CHAT_ENDPOINTS.clear()
    ollama_mod._NO_THINK_MODELS.clear()
    ollama_mod._NO_FORMAT_MODELS.clear()
    reset_prewarm_for_tests()
    reply_budget.forget_learned()
    discovery.clear()
    own_work.reset_for_tests()
    yield
    openai_mod._NO_MIN_P_MODELS.clear()
    openai_mod._NO_SLOT_MODELS.clear()
    openai_mod._NO_RESPONSE_FORMAT_MODELS.clear()
    openai_mod._NO_CHAT_TEMPLATE_KWARGS_MODELS.clear()
    openai_mod._NO_STREAM_OPTIONS_ENDPOINTS.clear()
    ollama_mod._NO_NATIVE_CHAT_ENDPOINTS.clear()
    ollama_mod._NO_THINK_MODELS.clear()
    ollama_mod._NO_FORMAT_MODELS.clear()
    reset_prewarm_for_tests()
    reply_budget.forget_learned()
    discovery.clear()
    own_work.reset_for_tests()


# =========================================================================
# 1. Multi-Engine Window Discovery, VRAM-Spill Detection & Cold num_ctx
# =========================================================================


class TestWindowDiscoveryAndVramSpill:
    def test_ollama_probe_vram_spill_and_loaded_show_max_and_windows(self):
        node = FleetNode(
            id="ollama",
            label="Ollama",
            kind="ollama",
            base_url="http://127.0.0.1:11434",
            default_model="qwen3:32b",
        )

        def fake_get(url: str, headers=None):
            if url.endswith("/api/ps"):
                return _FakeResp(
                    200,
                    json_body={
                        "models": [
                            {
                                "name": "qwen3:32b",
                                "size": 20_000_000_000,
                                "size_vram": 20_000_000_000,
                                "context_length": 32_768,
                            },
                            {
                                "name": "spilled:70b",
                                "size": 40_000_000_000,
                                "size_vram": 24_000_000_000,
                                "context_length": 4_096,
                            },
                            {
                                "name": "no-vram-field:8b",
                                "context_length": 8_192,
                            },
                        ]
                    },
                )
            if url.endswith("/api/tags"):
                return _FakeResp(
                    200,
                    json_body={
                        "models": [
                            {"name": "qwen3:32b"},
                            {"name": "spilled:70b"},
                            {"name": "cold-256k:latest"},
                            {"name": "cold-1m:latest"},
                        ]
                    },
                )
            return _FakeResp(404)

        def fake_post(url: str, payload: dict[str, Any], headers=None):
            assert url.endswith("/api/show")
            name = payload.get("name")
            if name == "qwen3:32b":
                return _FakeResp(200, json_body={"model_info": {"qwen3.context_length": 262_144}})
            if name == "spilled:70b":
                return _FakeResp(200, json_body={"max_model_len": 262_144})
            if name == "cold-256k:latest":
                return _FakeResp(200, json_body={"model_info": {"llama.context_length": 262_144}})
            if name == "cold-1m:latest":
                return _FakeResp(200, json_body={"max_model_len": 1_048_576})
            return _FakeResp(404)

        snap = probes._probe_ollama(
            node, "http://127.0.0.1:11434", fake_get, post=fake_post, cache_show=False
        )
        by_id = {m.id: m for m in snap.models}

        # Loaded + 100% VRAM -> not spilled, ratio 1.0, max_model_len from /api/show
        assert by_id["qwen3:32b"].vram_spilled is False
        assert by_id["qwen3:32b"].vram_ratio == 1.0
        assert by_id["qwen3:32b"].context_length == 32_768
        assert by_id["qwen3:32b"].max_model_len == 262_144

        # Loaded + partial CPU spill (24GB / 40GB = 0.6) -> vram_spilled=True!
        assert by_id["spilled:70b"].vram_spilled is True
        assert by_id["spilled:70b"].vram_ratio == pytest.approx(0.6, rel=1e-4)
        assert by_id["spilled:70b"].max_model_len == 262_144

        # Missing size_vram -> honest None (never fabricated 0.0!)
        assert by_id["no-vram-field:8b"].vram_spilled is False
        assert by_id["no-vram-field:8b"].vram_ratio is None

        # Cold 256K & 1M models capture /api/show max_model_len
        assert by_id["cold-256k:latest"].max_model_len == 262_144
        assert by_id["cold-1m:latest"].max_model_len == 1_048_576

        # fleet/windows.py honors active loaded context_length over larger max_model_len
        fake_reg = SimpleNamespace(get=lambda nid: node if nid == "ollama" else None, children_of=lambda _nid: [])
        fake_sampler = SimpleNamespace(latest=lambda nid: snap if nid == "ollama" else None)
        assert fleet_windows.probed_window(fake_reg, fake_sampler, "ollama", "qwen3:32b") == 32_768
        assert fleet_windows.probed_window(fake_reg, fake_sampler, "ollama", "cold-1m") == 1_048_576

        # probed_entry_details exposes full VRAM telemetry truthfully
        spilled_details = fleet_windows.probed_entry_details(fake_reg, fake_sampler, "ollama", "spilled:70b")
        assert spilled_details["loaded_ctx"] == 4_096
        assert spilled_details["max_model_len"] == 262_144
        assert spilled_details["vram_spilled"] is True
        assert spilled_details["vram_ratio"] == pytest.approx(0.6, rel=1e-4)
        assert spilled_details["size_bytes"] == 40_000_000_000
        assert spilled_details["vram_bytes"] == 24_000_000_000

        # Manually constructed ModelEntry without precomputed vram_ratio derives it live
        raw_snap = NodeSnapshot(
            node=node,
            status="online",
            models=[ModelEntry(id="manual:70b", loaded=True, size_bytes=10_000, vram_bytes=0, context_length=8_192)],
        )
        raw_sampler = SimpleNamespace(latest=lambda nid: raw_snap if nid == "ollama" else None)
        raw_details = fleet_windows.probed_entry_details(fake_reg, raw_sampler, "ollama", "manual:70b")
        assert raw_details["vram_spilled"] is True
        assert raw_details["vram_ratio"] == 0.0

    def test_multi_engine_probes_lmstudio_v0_llamacpp_props_and_v1_models_keys(self):
        # 1. LM Studio /api/v1/models 404 -> falls back cleanly to /api/v0/models
        lms_node = FleetNode(id="lms", label="LM Studio", kind="lmstudio", base_url="http://127.0.0.1:1234")

        def lms_v0_get(url: str, headers=None):
            if url.endswith("/api/v0/models"):
                return _FakeResp(
                    200,
                    json_body={
                        "data": [
                            {
                                "id": "qwen3-coder-30b",
                                "state": "loaded",
                                "loaded_context_length": 65_536,
                                "max_context_length": 262_144,
                                "quantization": "Q4_K_M",
                            },
                            {
                                "id": "cold-gemma",
                                "state": "not-loaded",
                                "max_context_length": 131_072,
                            },
                        ]
                    },
                )
            return _FakeResp(404)

        snap_lms, _ = probes.probe_node(lms_node, get=lms_v0_get)
        assert snap_lms.status == "online"
        by_lms = {m.id: m for m in snap_lms.models}
        assert by_lms["qwen3-coder-30b"].loaded is True
        assert by_lms["qwen3-coder-30b"].context_length == 65_536
        assert by_lms["qwen3-coder-30b"].max_model_len == 65_536
        assert by_lms["cold-gemma"].loaded is False
        assert by_lms["cold-gemma"].max_model_len == 131_072

        # 2. Generic openai-compat (gateways / custom) NEVER calls Ollama-style /api/* routes
        # (even when /v1/models omits window info and /props 404s); /v1/models context_length is parsed cleanly.
        oai_node = FleetNode(id="oai-gw", label="Gateway", kind="openai-compat", base_url="http://127.0.0.1:1234")
        oai_seen_urls: list[str] = []

        def oai_gw_get(url: str, headers=None):
            oai_seen_urls.append(url)
            if url.endswith("/v1/models"):
                return _FakeResp(
                    200,
                    json_body={"data": [{"id": "qwen3-coder-30b", "context_length": 131_072}]},
                )
            raise AssertionError(f"openai-compat must not probe {url} when /v1/models has context")

        snap_oai_gw, _ = probes.probe_node(oai_node, get=oai_gw_get)
        assert oai_seen_urls == ["http://127.0.0.1:1234/v1/models"]
        assert snap_oai_gw.models[0].context_length == 131_072

        bare_seen: list[str] = []

        def bare_gw_get(url: str, headers=None):
            bare_seen.append(url)
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "gw-model"}]})
            return _FakeResp(404)

        snap_bare_gw, _ = probes.probe_node(oai_node, get=bare_gw_get)
        assert snap_bare_gw.status == "online"
        assert not any("/api/" in u for u in bare_seen), f"unexpected /api/* request: {bare_seen}"

        # 3. llama.cpp fallback from /models 404 -> /v1/models + /props (including slots[0].n_ctx)
        llama_node = FleetNode(id="lc", label="llama.cpp", kind="llamacpp", base_url="http://127.0.0.1:8080")

        def llama_single_get(url: str, headers=None):
            if url.endswith("/v1/models"):
                return _FakeResp(200, json_body={"data": [{"id": "qwen3-32b.gguf"}]})
            if url.endswith("/props"):
                return _FakeResp(200, json_body={"slots": [{"id": 0, "n_ctx": 98_304}]})
            return _FakeResp(404)

        snap_lc, _ = probes.probe_node(llama_node, get=llama_single_get)
        assert snap_lc.status == "online"
        assert snap_lc.models[0].context_length == 98_304

        # 4. vLLM, oMLX, TensorFold, Strata all read max_context_length & context_length from /v1/models
        for kind, extra_routes in (
            ("vllm", {"/metrics": _FakeResp(200, text="vllm:num_requests_running 0\n")}),
            ("omlx", {}),
            ("tensorfold", {}),
            ("strata", {}),
        ):
            n = FleetNode(id=f"n-{kind}", label=kind, kind=kind, base_url="http://127.0.0.1:8888")

            def _mk_get(er):
                def _g(url: str, headers=None):
                    for suffix, r in er.items():
                        if url.endswith(suffix):
                            return r
                    if url.endswith("/v1/models"):
                        return _FakeResp(
                            200,
                            json_body={
                                "data": [
                                    {"id": "m-max-ctx", "max_context_length": 262_144},
                                    {"id": "m-ctx", "context_length": 131_072},
                                ]
                            },
                        )
                    return _FakeResp(404)

                return _g

            snap, _ = probes.probe_node(n, get=_mk_get(extra_routes))
            by_m = {m.id: m for m in snap.models}
            assert by_m["m-max-ctx"].max_model_len == 262_144
            assert by_m["m-ctx"].context_length == 131_072

    def test_discovery_harvests_v1_models_window_hints_and_clears(self, monkeypatch):
        def fake_get_json(url: str, headers: dict[str, str]):
            assert url == "http://127.0.0.1:18080/v1/models"
            return {
                "data": [
                    {"id": "qwen3-256k", "max_model_len": 262_144},
                    {"id": "lms-128k", "max_context_length": 131_072},
                    {"id": "tf-64k", "context_length": 65_536},
                ]
            }

        monkeypatch.setattr(discovery, "_get_json", fake_get_json)
        ids = discovery._openai_compatible_models("http://127.0.0.1:18080/v1/chat/completions")
        assert ids == ["qwen3-256k", "lms-128k", "tf-64k"]
        assert discovery.discovered_window("http://127.0.0.1:18080", "qwen3-256k") == 262_144
        assert discovery.discovered_window("http://127.0.0.1:18080/v1", "lms-128k") == 131_072
        assert discovery.discovered_window("http://127.0.0.1:18080", "tf-64k") == 65_536
        assert discovery.discovered_window("http://127.0.0.1:18080", "missing") is None

        discovery.clear()
        assert discovery.discovered_window("http://127.0.0.1:18080", "qwen3-256k") is None

    def test_reply_budget_facts_vram_telemetry_and_empty_dict_contract(self):
        # Empty facts & no telemetry MUST stay {} (falsy for context.py guard!)
        bare = ReplyBudget("ollama", "http://127.0.0.1:11434/v1/chat/completions")
        assert bare.facts("qwen3:32b") == {}

        # Recorded VRAM telemetry surfaces in facts() with :latest alias matching
        reply_budget.record_vram_telemetry(
            "http://127.0.0.1:11434", "qwen3:latest", 20_000_000_000, 10_000_000_000
        )
        got = bare.facts("qwen3")
        assert got["vram_spilled"] is True
        assert got["vram_ratio"] == 0.5

        # Explicit size_bytes/vram_bytes inside facts dict derives spill directly
        rb_inline = ReplyBudget(
            "ollama",
            "http://127.0.0.1:11435/v1/chat/completions",
            facts=lambda _p, _m: {"window": 262_144, "size_bytes": 16_000, "vram_bytes": 16_000},
        )
        f_inline = rb_inline.facts("qwen3:32b")
        assert f_inline["vram_spilled"] is False
        assert f_inline["vram_ratio"] == 1.0

        # Non-empty facts with no VRAM info stay honest: vram_spilled=False, vram_ratio=None
        rb_unknown = ReplyBudget(
            "ollama",
            "http://127.0.0.1:11436/v1/chat/completions",
            facts=lambda _p, _m: {"window": 32_768},
        )
        f_unk = rb_unknown.facts("qwen3:32b")
        assert f_unk["vram_spilled"] is False
        assert f_unk["vram_ratio"] is None

    def test_ollama_requested_num_ctx_scales_256k_1m_and_guards_vram_spill(self):
        # Cold 256K -> 131_072; Cold 1M -> 131_072; Cold 128K -> 65_536; Cold 64K/unknown -> 32_768
        assert auto_ollama_num_ctx(show_max=1_048_576) == AUTO_LARGE_OLLAMA_NUM_CTX == 131_072
        assert auto_ollama_num_ctx(show_max=262_144) == AUTO_LARGE_OLLAMA_NUM_CTX == 131_072
        assert auto_ollama_num_ctx(show_max=131_072) == AUTO_MEDIUM_OLLAMA_NUM_CTX == 65_536
        assert auto_ollama_num_ctx(show_max=65_536) == DEFAULT_OLLAMA_NUM_CTX == 32_768
        assert auto_ollama_num_ctx(show_max=16_384) == 16_384
        assert auto_ollama_num_ctx() == DEFAULT_OLLAMA_NUM_CTX == 32_768

        # Stuck at Ollama's silent 4,096 default on a 256K model (NO spill) -> scales to 131_072!
        assert (
            auto_ollama_num_ctx(
                show_max=262_144, window=4_096, loaded_ctx=4_096, window_source="endpoint"
            )
            == 131_072
        )

        # Unloaded endpoint-reported 256K window (no show_max) -> scales to 131_072 (not 32K!)
        assert (
            auto_ollama_num_ctx(window=262_144, loaded_ctx=None, window_source="endpoint")
            == 131_072
        )

        # VRAM spill guard: NEVER asks for more than loaded_ctx (even at 4096) or DEFAULT when unloaded!
        assert (
            auto_ollama_num_ctx(
                show_max=262_144, loaded_ctx=4_096, vram_spilled=True
            )
            == 4_096
        )
        assert (
            auto_ollama_num_ctx(
                show_max=262_144, loaded_ctx=16_384, vram_spilled=True
            )
            == 16_384
        )
        assert (
            auto_ollama_num_ctx(
                show_max=262_144, loaded_ctx=None, vram_spilled=True
            )
            == DEFAULT_OLLAMA_NUM_CTX
        )

        # vram_safe_ctx & learned_ctx narrow cleanly; floor at OLLAMA_MIN_NUM_CTX
        assert auto_ollama_num_ctx(show_max=262_144, vram_safe_ctx=98_304) == 98_304
        assert auto_ollama_num_ctx(show_max=262_144, learned_ctx=49_152) == 49_152
        assert auto_ollama_num_ctx(show_max=2_048) == OLLAMA_MIN_NUM_CTX

        # Priority preserved via OllamaAdapter.requested_num_ctx()
        ad_explicit = OllamaAdapter(
            "qwen3:32b", base_url="http://127.0.0.1:11434/v1", num_ctx=196_608
        )
        assert ad_explicit.requested_num_ctx(facts={"window": 8_192, "window_source": "pin"}) == 196_608

        ad_spill = OllamaAdapter(
            "qwen3:70b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=ReplyBudget(
                "ollama",
                "http://127.0.0.1:11434/v1",
                facts=lambda _p, _m: {
                    "window": 4_096,
                    "window_source": "endpoint",
                    "loaded_ctx": 4_096,
                    "max_model_len": 262_144,
                    "size_bytes": 40_000_000_000,
                    "vram_bytes": 24_000_000_000,
                },
            ),
        )
        assert ad_spill.requested_num_ctx() == 4_096

        # Active loaded room > 4096 without spill is preserved verbatim (no VRAM reload)
        ad_warm = OllamaAdapter(
            "qwen3:32b",
            base_url="http://127.0.0.1:11434/v1",
            reply_budget=ReplyBudget(
                "ollama",
                "http://127.0.0.1:11434/v1",
                facts=lambda _p, _m: {
                    "window": 65_536,
                    "window_source": "endpoint",
                    "loaded_ctx": 65_536,
                    "max_model_len": 262_144,
                    "size_bytes": 20_000_000_000,
                    "vram_bytes": 20_000_000_000,
                },
            ),
        )
        assert ad_warm.requested_num_ctx() == 65_536


# =========================================================================
# 2. Model-Family-Tuned Coding Sampling Defaults + 400 min_p Retry/Memo
# =========================================================================


class TestCodingSamplingDefaultsAndPlumbing:
    def test_coding_sampling_defaults_families_and_fresh_dict(self):
        # Non-thinking coding/tool steps
        for model in ("qwen3:32b", "deepseek-r1:70b", "gpt-oss:120b", "gemma-4-26b", ""):
            s = coding_sampling_defaults(model, thinking=False)
            assert s == {"temperature": 0.15, "top_p": 0.90, "min_p": 0.05}

        # Thinking phase — warm thinking family (Qwen3 / QwQ / DeepSeek-R1)
        for model in (
            "qwen3:32b",
            "Qwen/Qwen3-Coder-30B-A3B",
            "qwq:32b",
            "deepseek-r1:70b",
            "deepseek/r1-distill-qwen-32b",
        ):
            assert coding_sampling_defaults(model, thinking=True) == {
                "temperature": 0.60,
                "top_p": 0.95,
                "min_p": 0.05,
            }

        # Thinking phase — general family (gpt-oss, llama, gemma, glm, unknown)
        for model in ("gpt-oss:120b", "llama-3.3-70b", "gemma-4-26b", "glm-4.7-flash", "custom"):
            assert coding_sampling_defaults(model, thinking=True) == {
                "temperature": 0.30,
                "top_p": 0.95,
                "min_p": 0.05,
            }

        # Fresh dict returned every time (caller mutation safe)
        d1 = coding_sampling_defaults("qwen3:32b", thinking=False)
        d1["temperature"] = 9.9
        assert coding_sampling_defaults("qwen3:32b", thinking=False)["temperature"] == 0.15

    @pytest.mark.asyncio
    async def test_sampling_plumbing_default_none_is_byte_identical(self):
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append((str(request.url), body))
            if str(request.url).endswith("/api/chat"):
                return httpx.Response(200, json=_OK_OLLAMA)
            return httpx.Response(200, json=_OK_OPENAI)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ol = OllamaAdapter("qwen3:32b", base_url="http://127.0.0.1:19101/v1", http=client)
            oa = OpenAIAdapter(
                "qwen3-32b",
                base_url="http://127.0.0.1:19102/v1/chat/completions",
                provider_name="fleet-vllm",
                reply_budget=ReplyBudget("fleet-vllm", "http://127.0.0.1:19102/v1"),
                http=client,
            )
            hosted = OpenAIAdapter("gpt-4o-mini", api_key="demo-key-placeholder", http=client)

            # Default sampling=None -> ZERO sampling keys injected anywhere
            await ol.complete(system="s", messages=_MSG, tools=[])
            await oa.complete(system="s", messages=_MSG, tools=[])

            # With coding sampling defaults -> injected cleanly
            samp = coding_sampling_defaults("qwen3:32b", thinking=False)
            await ol.complete(system="s", messages=_MSG, tools=[], sampling=samp)
            await oa.complete(system="s", messages=_MSG, tools=[], sampling=samp)
            # Hosted OpenAI skips min_p automatically, keeping temperature & top_p
            await hosted.complete(system="s", messages=_MSG, tools=[], sampling=samp)

        for key in ("temperature", "top_p", "min_p"):
            assert key not in seen[0][1]["options"]
            assert key not in seen[1][1]

        assert seen[2][1]["options"]["temperature"] == 0.15
        assert seen[2][1]["options"]["top_p"] == 0.90
        assert seen[2][1]["options"]["min_p"] == 0.05

        assert seen[3][1]["temperature"] == 0.15
        assert seen[3][1]["top_p"] == 0.90
        assert seen[3][1]["min_p"] == 0.05

        assert seen[4][1]["temperature"] == 0.15
        assert seen[4][1]["top_p"] == 0.90
        assert "min_p" not in seen[4][1]

    @pytest.mark.asyncio
    async def test_openai_min_p_400_retry_and_memoize_complete_and_stream(self, monkeypatch):
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append(body)
            if "min_p" in body:
                return httpx.Response(
                    400,
                    json={"error": {"message": "Extra inputs are not permitted: min_p"}},
                )
            if body.get("stream"):
                return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=_OK_OPENAI)

        ep_complete = "http://127.0.0.1:19103/v1/chat/completions"
        ep_stream = "http://127.0.0.1:19104/v1/chat/completions"
        samp = coding_sampling_defaults("qwen3:32b", thinking=False)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ad_c = OpenAIAdapter(
                "strict-gw",
                base_url=ep_complete,
                provider_name="fleet-gw",
                reply_budget=ReplyBudget("fleet-gw", ep_complete),
                http=client,
            )
            monkeypatch.setattr(ad_c, "_should_memo_compat", lambda: True)
            r1 = await ad_c.complete(system="s", messages=_MSG, tools=[], sampling=samp)
            assert r1.text == "ok"
            assert (ep_complete, "strict-gw") in openai_mod._NO_MIN_P_MODELS
            assert seen[0]["min_p"] == 0.05
            assert "min_p" not in seen[1]
            assert seen[1]["temperature"] == 0.15 and seen[1]["top_p"] == 0.90

            # Second call memoized -> single request with no min_p
            r2 = await ad_c.complete(system="s", messages=_MSG, tools=[], sampling=samp)
            assert r2.text == "ok"
            assert len(seen) == 3
            assert "min_p" not in seen[2]

            # Stream path strips min_p while preserving stream_options, temperature, top_p
            ad_s = OpenAIAdapter(
                "strict-stream-gw",
                base_url=ep_stream,
                provider_name="fleet-gw",
                reply_budget=ReplyBudget("fleet-gw", ep_stream),
                http=client,
            )
            monkeypatch.setattr(ad_s, "_should_memo_compat", lambda: True)
            frames = [f async for f in ad_s.stream(system="s", messages=_MSG, tools=[], sampling=samp)]
            assert frames[-1]["response"].text == "ok"
            assert (ep_stream, "strict-stream-gw") in openai_mod._NO_MIN_P_MODELS
            assert seen[3]["min_p"] == 0.05 and "stream_options" in seen[3]
            assert "min_p" not in seen[4] and "stream_options" in seen[4]
            assert seen[4]["temperature"] == 0.15


# =========================================================================
# 3. KV-Cache Slot Pinning, Pre-Warm Primitives & own_work Interactive Priority
# =========================================================================


class TestSlotPinningPrewarmAndInteractivePriority:
    @pytest.mark.asyncio
    async def test_slot_id_gated_to_llamacpp_and_memoizes_400_rejections(self, monkeypatch):
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append((str(request.url), body))
            if "19205" in str(request.url) and ("id_slot" in body or "cache_prompt" in body):
                return httpx.Response(
                    400, json={"error": {"message": "Unknown parameter: 'id_slot'"}}
                )
            if body.get("stream"):
                return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=_OK_OPENAI)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            # 1. llama.cpp FleetAdapter sends id_slot + cache_prompt
            llama_ad = adapter_for(
                FleetNode(id="lc", label="llama", kind="llamacpp", base_url="http://127.0.0.1:19201", default_model="m")
            )
            llama_ad._http = client
            await llama_ad.complete(system="s", messages=_MSG, tools=[], slot_id=2)

            # 2. vLLM / oMLX / Strata / LM Studio / Ollama / Hosted NEVER send id_slot or cache_prompt
            for kind, port in (("vllm", 19202), ("omlx", 19203), ("strata", 19204)):
                ad = adapter_for(
                    FleetNode(id=f"n-{kind}", label=kind, kind=kind, base_url=f"http://127.0.0.1:{port}", default_model="m")
                )
                ad._http = client
                await ad.complete(system="s", messages=_MSG, tools=[], slot_id=0)

            hosted = OpenAIAdapter("gpt-4o-mini", api_key="demo-key-placeholder", http=client)
            await hosted.complete(system="s", messages=_MSG, tools=[], slot_id=0)

            # 3. Generic openai-compat server that 400s on id_slot strips BOTH & memoizes (complete + stream)
            ep_reject = "http://127.0.0.1:19205/v1/chat/completions"
            oai_compat = OpenAIAdapter(
                "non-llama-server",
                base_url=ep_reject,
                provider_name="custom",
                reply_budget=ReplyBudget("custom", ep_reject),
                http=client,
            )
            monkeypatch.setattr(oai_compat, "_should_memo_compat", lambda: True)
            r = await oai_compat.complete(system="s", messages=_MSG, tools=[], slot_id=1)
            assert r.text == "ok"
            assert (ep_reject, "non-llama-server") in openai_mod._NO_SLOT_MODELS

            # Second call (stream) uses memo -> single request, neither id_slot nor cache_prompt!
            frames = [f async for f in oai_compat.stream(system="s", messages=_MSG, tools=[], slot_id=1)]
            assert frames[-1]["response"].text == "ok"

        assert seen[0][1]["id_slot"] == 2 and seen[0][1]["cache_prompt"] is True
        for idx in (1, 2, 3, 4):
            assert "id_slot" not in seen[idx][1]
            assert "cache_prompt" not in seen[idx][1]
        # 19205 attempt 1 had slot, attempt 2 stripped both, stream attempt 3 had neither
        reject_bodies = [b for u, b in seen if "19205" in u]
        assert len(reject_bodies) == 3
        assert reject_bodies[0]["id_slot"] == 1 and reject_bodies[0]["cache_prompt"] is True
        assert "id_slot" not in reject_bodies[1] and "cache_prompt" not in reject_bodies[1]
        assert "id_slot" not in reject_bodies[2] and "cache_prompt" not in reject_bodies[2]

    @pytest.mark.asyncio
    async def test_prewarm_prefix_guards_cloud_own_work_cooldown_and_single_flight(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(openai_mod, "_PREWARM_CLOCK", lambda: now[0])

        hits: list[tuple[str, dict[str, Any]]] = []
        gate_entered = asyncio.Event()
        gate_release = asyncio.Event()

        class _AsyncTransport(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                body = json.loads(request.content.decode("utf-8"))
                hits.append((str(request.url), body))
                if "19303" in str(request.url):
                    gate_entered.set()
                    await gate_release.wait()
                if str(request.url).endswith("/api/chat"):
                    return httpx.Response(200, json=_OK_OLLAMA)
                return httpx.Response(200, json=_OK_OPENAI)

        async with httpx.AsyncClient(transport=_AsyncTransport()) as client:
            # 1. Cloud / mock / public URL / Ollama :cloud / cloud-proxy -> strictly False, ZERO HTTP calls!
            hosted = OpenAIAdapter("gpt-4o-mini", api_key="demo-key-placeholder", http=client)
            openrouter = OpenAIAdapter(
                "qwen/qwen3",
                api_key="demo-key-placeholder",
                base_url="https://openrouter.ai/api/v1/chat/completions",
                provider_name="openrouter",
                http=client,
            )
            public_custom = OpenAIAdapter(
                "remote-model",
                base_url="https://example.com/v1/chat/completions",
                provider_name="custom",
                http=client,
            )
            ollama_cloud = OllamaAdapter(
                "gpt-oss:120b-cloud",
                base_url="http://127.0.0.1:19301/v1",
                http=client,
            )
            cloud_proxy = OpenAIAdapter(
                "claude-sonnet",
                base_url="http://127.0.0.1:19302/v1/chat/completions",
                provider_name="fleet-litellm",
                reply_budget=ReplyBudget(
                    "fleet-litellm",
                    "http://127.0.0.1:19302/v1",
                    facts=lambda _p, _m: {"cloud": True},
                ),
                http=client,
            )
            with egress.local_only_scope(True):
                assert await hosted.prewarm_prefix(system="sys") is False
                assert await openrouter.prewarm_prefix(system="sys") is False
                assert await public_custom.prewarm_prefix(system="sys") is False
                assert await ollama_cloud.prewarm_prefix(system="sys") is False
                assert await cloud_proxy.prewarm_prefix(system="sys") is False
            assert hits == []

            # 2. Active own_work / interactive turn blocks prewarm with ZERO HTTP calls!
            local_ol = OllamaAdapter("qwen3:32b", base_url="http://127.0.0.1:19301/v1", http=client)
            with own_work.own_call("http://127.0.0.1:19301/api/chat"):
                assert await local_ol.prewarm_prefix(system="sys", prefix_hash="h1") is False
            with own_work.interactive_local_turn("http://127.0.0.1:19301"):
                assert await local_ol.prewarm_prefix(system="sys", prefix_hash="h1") is False
            assert hits == []

            # 3. Idle local Ollama prewarm succeeds, obeys 60s cooldown, then warms again after cooldown
            assert await local_ol.prewarm_prefix(system="static sys", prefix_hash="h1") is True
            assert len(hits) == 1
            assert hits[0][0] == "http://127.0.0.1:19301/api/chat"
            assert hits[0][1]["options"]["num_predict"] == 1
            assert hits[0][1]["think"] is False

            # Within cooldown -> idempotent False, zero extra requests
            now[0] += PREWARM_COOLDOWN_S - 1.0
            assert await local_ol.prewarm_prefix(system="static sys", prefix_hash="h1") is False
            assert len(hits) == 1

            # Past cooldown -> warms again
            now[0] += 2.0
            assert await local_ol.prewarm_prefix(system="static sys", prefix_hash="h1") is True
            assert len(hits) == 2

            # 4. Local llama.cpp OpenAIAdapter prewarm sends id_slot + cache_prompt and is single-flight!
            llama_ad = OpenAIAdapter(
                "qwen3-coder.gguf",
                base_url="http://127.0.0.1:19303/v1/chat/completions",
                provider_name="fleet-llama",
                reply_budget=ReplyBudget("fleet-llama", "http://127.0.0.1:19303/v1"),
                http=client,
            )
            t1 = asyncio.create_task(
                llama_ad.prewarm_prefix(system="static sys", prefix_hash="h-sf", slot_id=0)
            )
            await asyncio.wait_for(gate_entered.wait(), timeout=2.0)
            # Second concurrent caller for the SAME prefix returns False immediately (single-flight!)
            r_concurrent = await llama_ad.prewarm_prefix(
                system="static sys", prefix_hash="h-sf", slot_id=0
            )
            assert r_concurrent is False
            gate_release.set()
            assert await t1 is True
            llama_hits = [b for u, b in hits if "19303" in u]
            assert len(llama_hits) == 1
            assert llama_hits[0]["max_tokens"] == 1
            assert llama_hits[0]["id_slot"] == 0
            assert llama_hits[0]["cache_prompt"] is True

    @pytest.mark.asyncio
    async def test_router_prewarm_prefix_local_vs_cloud_and_mock(self):
        hits: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            hits.append(str(request.url))
            return httpx.Response(200, json=_OK_OLLAMA)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mgr = ProviderManager()
            mgr.configure_local(ollama_base_url="http://127.0.0.1:19309", ollama_model="qwen3:32b")
            mgr.register(
                "ollama",
                lambda model=None: OllamaAdapter(
                    model or "qwen3:32b",
                    base_url="http://127.0.0.1:19309/v1",
                    http=client,
                ),
            )
            router = ModelRouter(mgr, default_provider="ollama", event_bus=EventBus())

            assert await router.prewarm_prefix(provider="mock", system="sys") is False
            assert await router.prewarm_prefix(provider="openai", system="sys") is False
            assert (
                await router.prewarm_prefix(
                    provider="ollama", model="qwen3:32b", system="static sys", prefix_hash="rh1"
                )
                is True
            )
            assert hits == ["http://127.0.0.1:19309/api/chat"]

    @pytest.mark.asyncio
    async def test_own_work_interactive_priority_helpers(self):
        url_a = "http://127.0.0.1:11434/v1/chat/completions"
        url_b = "http://127.0.0.1:8080/v1/chat/completions"

        assert own_work.interactive_local_busy(url_a) is False
        assert await own_work.yield_to_interactive(url_a, timeout_s=1.0) is True

        # Scoped to url_a does not mark url_b busy
        with own_work.interactive_local_turn(url_a):
            assert own_work.interactive_local_busy(url_a) is True
            assert own_work.interactive_local_busy() is True
            assert own_work.interactive_local_busy(url_b) is False
            # Immediate timeout_s=0 returns False while busy
            assert await own_work.yield_to_interactive(url_a, timeout_s=0.0) is False
            assert await own_work.yield_to_interactive(url_b, timeout_s=0.0) is True

        # Event-driven wakeup when interactive turn releases on another task (zero sleep!)
        entered = asyncio.Event()
        release = asyncio.Event()

        async def _holder():
            with own_work.interactive_local_turn(url_a):
                entered.set()
                await release.wait()

        holder_task = asyncio.create_task(_holder())
        await asyncio.wait_for(entered.wait(), timeout=2.0)
        waiter_task = asyncio.create_task(own_work.yield_to_interactive(url_a, timeout_s=5.0))
        await asyncio.sleep(0)
        assert not waiter_task.done()
        release.set()
        assert await asyncio.wait_for(waiter_task, timeout=2.0) is True
        await holder_task


# =========================================================================
# 4. Grammar / JSON-Constrained Local Tool Repair & Ollama format Support
# =========================================================================


class TestJsonConstrainedLocalToolRepair:
    def test_repair_args_schema_format_helper(self):
        assert repair_args_schema_format() == {"type": "json_object"}

        raw_schema = {"properties": {"path": {"type": "string"}}, "required": ["path"]}
        rf = repair_args_schema_format("edit.file", raw_schema)
        assert rf["type"] == "json_schema"
        assert rf["json_schema"]["name"] == "edit_file"
        assert rf["json_schema"]["schema"]["type"] == "object"
        assert rf["json_schema"]["schema"]["properties"] == {"path": {"type": "string"}}
        # Caller schema never mutated
        assert "type" not in raw_schema

    @pytest.mark.asyncio
    async def test_ollama_format_kwarg_and_400_downgrade_and_fallback(self, monkeypatch):
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append((str(request.url), body))
            if "19401" in str(request.url) and "format" in body:
                # Reject schema dict AND reject "json" -> should downgrade schema -> "json" -> stripped!
                return httpx.Response(400, json={"error": "invalid format schema"})
            if "19402" in str(request.url) and str(request.url).endswith("/api/chat"):
                return httpx.Response(404, text="not found")
            if str(request.url).endswith("/api/chat"):
                if body.get("stream"):
                    return httpx.Response(200, content=_OK_OLLAMA_NDJSON.encode("utf-8"))
                return httpx.Response(200, json=_OK_OLLAMA)
            return httpx.Response(200, json=_OK_OPENAI)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            # 1. Explicit format schema dict downgrades -> "json" -> stripped + memoized
            ol = OllamaAdapter("old-ollama", base_url="http://127.0.0.1:19401/v1", http=client)
            monkeypatch.setattr(ol, "_should_memo_compat", lambda: True)
            schema = {"type": "object", "properties": {"path": {"type": "string"}}}
            r1 = await ol.complete(system="s", messages=_MSG, tools=[], format=schema)
            assert r1.text == "ok"
            assert ("http://127.0.0.1:19401/api/chat", "old-ollama") in ollama_mod._NO_FORMAT_MODELS

            # Second call (stream) skips format immediately via memo (1 request)
            frames = [f async for f in ol.stream(system="s", messages=_MSG, tools=[], format="json")]
            assert frames[-1]["response"].text == "ok"

            # 2. 404 fallback translates format="json" -> response_format={"type": "json_object"}
            ol_proxy = OllamaAdapter(
                "proxy-model",
                base_url="http://127.0.0.1:19402/v1/chat/completions",
                http=client,
            )
            r2 = await ol_proxy.complete(system="s", messages=_MSG, tools=[], format="json")
            assert r2.text == "ok"

        b19401 = [b for u, b in seen if "19401" in u]
        assert len(b19401) == 4
        assert isinstance(b19401[0]["format"], dict)
        assert b19401[1]["format"] == "json"
        assert "format" not in b19401[2]
        assert "format" not in b19401[3]

        b19402_compat = [b for u, b in seen if "19402" in u and u.endswith("/v1/chat/completions")]
        assert len(b19402_compat) == 1
        assert b19402_compat[0]["response_format"] == {"type": "json_object"}

    @pytest.mark.asyncio
    async def test_prompted_tools_local_repair_uses_json_constraint_and_falls_back_on_400(self):
        tools = [
            {
                "name": "read_file",
                "description": "Read a file.",
                "input_schema": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}},
                    "required": ["path"],
                },
            }
        ]

        # 1. Local OpenAIAdapter: malformed fence on round 0 -> round 1 sends response_format={"type": "json_object"}
        oa_seen: list[dict[str, Any]] = []

        def oa_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            oa_seen.append(body)
            if len(oa_seen) == 1:
                content = '```tool_call\n{"name": "read_file", "arguments": {broken\n```'
            else:
                content = '{"name": "read_file", "arguments": {"path": "main.py"}}'
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )

        # 2. Local OllamaAdapter: leaked broken <tool_call> -> round 1 sends format="json" on /api/chat
        ol_seen: list[dict[str, Any]] = []

        def ol_handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            ol_seen.append(body)
            if len(ol_seen) == 1:
                content = '<tool_call>{"name": "read_file", "arguments": {"path": '
            else:
                content = '{"name": "read_file", "arguments": {"path": "lib.py"}}'
            return httpx.Response(
                200,
                json={
                    "model": "qwen3:8b",
                    "message": {"role": "assistant", "content": content},
                    "done": True,
                    "done_reason": "stop",
                    "prompt_eval_count": 10,
                    "eval_count": 5,
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(oa_handler)) as c_oa, httpx.AsyncClient(
            transport=httpx.MockTransport(ol_handler)
        ) as c_ol:
            oa_inner = OpenAIAdapter(
                "local-model",
                base_url="http://127.0.0.1:19410/v1/chat/completions",
                provider_name="fleet-local",
                reply_budget=ReplyBudget("fleet-local", "http://127.0.0.1:19410/v1"),
                http=c_oa,
            )
            res_oa = await PromptedToolsAdapter(oa_inner).complete(
                system="Help.", messages=_MSG, tools=tools
            )
            assert res_oa.finish_reason == "tool_use"
            assert res_oa.form_repaired is True
            assert res_oa.tool_calls[0].arguments == {"path": "main.py"}
            assert "response_format" not in oa_seen[0]
            assert oa_seen[1]["response_format"] == {"type": "json_object"}

            ol_inner = OllamaAdapter(
                "qwen3:8b", base_url="http://127.0.0.1:19411/v1", http=c_ol
            )
            res_ol = await PromptedToolsAdapter(ol_inner).complete(
                system="Help.", messages=_MSG, tools=tools
            )
            assert res_ol.finish_reason == "tool_use"
            assert res_ol.form_repaired is True
            assert res_ol.tool_calls[0].arguments == {"path": "lib.py"}
            assert "format" not in ol_seen[0]
            assert ol_seen[1]["format"] == "json"

        # 3. Direct 400 fallback inside PromptedToolsAdapter when an inner local adapter rejects response_format
        class _RejectsJsonRepair(LLMAdapter):
            provider = "fleet-custom"
            model = "tiny-local"

            def __init__(self):
                self.rf_seen: list[Any] = []

            async def complete(self, *, system, messages, tools, response_format=None, **kw):
                self.rf_seen.append(response_format)
                if response_format is not None:
                    raise ProviderError("unsupported response_format", status_code=400)
                if len(self.rf_seen) == 1:
                    return LLMResponse(text='```tool_call\n{"name": "read_file", bad}\n```')
                return LLMResponse(text='```tool_call\n{"name": "read_file", "arguments": {"path": "ok.py"}}\n```')

        fake_local = _RejectsJsonRepair()
        res_fb = await PromptedToolsAdapter(fake_local).complete(
            system="Help.", messages=_MSG, tools=tools
        )
        assert res_fb.tool_calls[0].arguments == {"path": "ok.py"}
        assert res_fb.form_repaired is True
        assert fake_local.rf_seen == [None, {"type": "json_object"}, None]

        # 4. Cloud inner adapter NEVER receives json_object on repair; quoted <tool_call> in code fence stays plain text
        class _CloudFake(LLMAdapter):
            provider = "openai"
            model = "gpt-4o"

            def __init__(self, replies: list[str]):
                self._replies = list(replies)
                self.rf_seen: list[Any] = []

            async def complete(self, *, system, messages, tools, response_format=None, **kw):
                self.rf_seen.append(response_format)
                return LLMResponse(text=self._replies.pop(0))

        cloud = _CloudFake([
            '```tool_call\n{"name": "read_file", bad}\n```',
            '```tool_call\n{"name": "read_file", "arguments": {"path": "c.py"}}\n```',
        ])
        res_cloud = await PromptedToolsAdapter(cloud).complete(
            system="Help.", messages=_MSG, tools=tools
        )
        assert res_cloud.tool_calls[0].arguments == {"path": "c.py"}
        assert cloud.rf_seen == [None, None]

        # Quoted <tool_call> inside markdown fence is plain text (zero repair rounds!)
        doc_only = _CloudFake(["Example:\n```xml\n<tool_call>{broken\n```"])
        res_doc = await PromptedToolsAdapter(doc_only).complete(
            system="Help.", messages=_MSG, tools=tools
        )
        assert res_doc.tool_calls == []
        assert len(doc_only.rf_seen) == 1

    @pytest.mark.asyncio
    async def test_router_forwards_sampling_and_slot_id_and_survives_legacy_adapters(self):
        seen: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append(body)
            if body.get("stream"):
                return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})
            return httpx.Response(200, json=_OK_OPENAI)

        samp = coding_sampling_defaults("qwen3:32b", thinking=False)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            mgr = ProviderManager()
            mgr.register(
                "fleet-lc",
                lambda model=None: OpenAIAdapter(
                    model=model or "qwen3.gguf",
                    base_url="http://127.0.0.1:19420/v1/chat/completions",
                    provider_name="fleet-lc",
                    reply_budget=ReplyBudget("fleet-lc", "http://127.0.0.1:19420/v1"),
                    http=client,
                ),
            )

            class _LegacyAdapter(LLMAdapter):
                provider = "fleet-legacy"
                model = "legacy"

                async def complete(self, *, system, messages, tools):
                    return LLMResponse(text="legacy-ok")

            mgr.register("fleet-legacy", lambda model=None: _LegacyAdapter())
            router = ModelRouter(mgr, default_provider="fleet-lc", event_bus=EventBus())

            r1 = await router.complete(
                provider="fleet-lc",
                model="qwen3.gguf",
                system="s",
                messages=_MSG,
                tools=[],
                sampling=samp,
                slot_id=3,
            )
            assert r1.response.text == "ok"
            frames = [
                f
                async for f in router.stream(
                    provider="fleet-lc",
                    model="qwen3.gguf",
                    system="s",
                    messages=_MSG,
                    tools=[],
                    sampling=samp,
                    slot_id=3,
                )
            ]
            assert frames[-1]["response"].text == "ok"

            # Legacy adapter without sampling/slot_id in signature works cleanly without TypeError
            r_leg = await router.complete(
                provider="fleet-legacy",
                model="legacy",
                system="s",
                messages=_MSG,
                tools=[],
                sampling=samp,
                slot_id=3,
            )
            assert r_leg.response.text == "legacy-ok"

        assert seen[0]["temperature"] == 0.15 and seen[0]["min_p"] == 0.05
        assert seen[0]["id_slot"] == 3 and seen[0]["cache_prompt"] is True
        assert seen[1]["temperature"] == 0.15 and seen[1]["id_slot"] == 3

        # Helper unit assertions
        def legacy_fn(system="", messages=None, tools=None):
            return None

        assert sampling_kw_for(legacy_fn, samp) == {}
        assert slot_kw_for(legacy_fn, 0) == {}
        assert slot_kw_for(OpenAIAdapter.complete, True) == {}
        assert slot_kw_for(OpenAIAdapter.complete, -1) == {}
        assert slot_kw_for(OpenAIAdapter.complete, 0) == {"slot_id": 0}


# =========================================================================
# 5. Adversarial Review Regression Proofs (R1 Findings 1-8)
# =========================================================================


class TestAdversarialReviewRegressions:
    def test_vram_telemetry_cleared_when_spilled_ollama_model_unloads(self):
        node = FleetNode(
            id="ollama",
            label="Ollama",
            kind="ollama",
            base_url="http://127.0.0.1:19501",
            default_model="qwen3:70b",
        )
        loaded_state = {"spilled": True}

        def fake_get(url: str, headers=None):
            if url.endswith("/api/ps"):
                if loaded_state["spilled"]:
                    return _FakeResp(
                        200,
                        json_body={
                            "models": [
                                {
                                    "name": "qwen3:70b",
                                    "size": 40_000_000_000,
                                    "size_vram": 20_000_000_000,
                                    "context_length": 4_096,
                                }
                            ]
                        },
                    )
                return _FakeResp(200, json_body={"models": []})
            if url.endswith("/api/tags"):
                return _FakeResp(200, json_body={"models": [{"name": "qwen3:70b"}]})
            return _FakeResp(404)

        probes._probe_ollama(node, "http://127.0.0.1:19501", fake_get, cache_show=True)
        assert reply_budget.vram_telemetry("http://127.0.0.1:19501", "qwen3:70b") == (True, 0.5)

        rb = ReplyBudget(
            "ollama",
            "http://127.0.0.1:19501/v1/chat/completions",
            facts=lambda _p, _m: {"window": 262_144, "window_source": "endpoint", "max_model_len": 262_144},
        )
        ad = OllamaAdapter("qwen3:70b", base_url="http://127.0.0.1:19501/v1", reply_budget=rb)
        # While spilled telemetry is live, cold request stays capped at DEFAULT_OLLAMA_NUM_CTX
        assert ad.requested_num_ctx() == DEFAULT_OLLAMA_NUM_CTX

        # Model unloads from /api/ps -> stale telemetry MUST be cleared!
        loaded_state["spilled"] = False
        probes._probe_ollama(node, "http://127.0.0.1:19501", fake_get, cache_show=True)
        assert reply_budget.vram_telemetry("http://127.0.0.1:19501", "qwen3:70b") is None
        assert rb.facts("qwen3:70b")["vram_spilled"] is False
        assert rb.facts("qwen3:70b")["vram_ratio"] is None
        assert ad.requested_num_ctx() == AUTO_LARGE_OLLAMA_NUM_CTX

    def test_ollama_requested_num_ctx_preserves_loaded_256k_1m_and_edge_cases(self):
        # Already-loaded /api/ps 256K and 1M rooms MUST be preserved verbatim (never shrunk to 131K!)
        ad = OllamaAdapter("qwen3:32b", base_url="http://127.0.0.1:19502/v1")
        assert (
            ad.requested_num_ctx(
                facts={
                    "window": 262_144,
                    "window_source": "endpoint",
                    "loaded_ctx": 262_144,
                    "max_model_len": 262_144,
                }
            )
            == 262_144
        )
        assert (
            ad.requested_num_ctx(
                facts={
                    "window": 1_048_576,
                    "window_source": "endpoint",
                    "loaded_ctx": 1_048_576,
                    "max_model_len": 1_048_576,
                }
            )
            == 1_048_576
        )

        # Unloaded spill with smaller known window clamps to window (never raises to 32K)
        assert auto_ollama_num_ctx(window=16_384, vram_spilled=True) == 16_384
        # window_source="learned" acts as an upper bound just like learned_ctx
        assert (
            auto_ollama_num_ctx(show_max=262_144, window=49_152, window_source="learned")
            == 49_152
        )

    @pytest.mark.asyncio
    async def test_slot_id_exclusions_per_call_override_and_out_of_order_400_retries(
        self, monkeypatch
    ):
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            body = json.loads(request.content.decode("utf-8"))
            seen.append((url, body))
            # Out-of-order OpenAI complete: reject id_slot FIRST, then min_p SECOND
            if "19510" in url:
                if "id_slot" in body or "cache_prompt" in body:
                    return httpx.Response(400, json={"error": {"message": "Unknown field: id_slot"}})
                if "min_p" in body:
                    return httpx.Response(400, json={"error": {"message": "Extra inputs are not permitted: min_p"}})
            # Out-of-order OpenAI prewarm: reject id_slot FIRST, then chat_template_kwargs SECOND
            if "19511" in url:
                if "id_slot" in body or "cache_prompt" in body:
                    return httpx.Response(400, json={"error": {"message": "Unknown field: id_slot"}})
                if "chat_template_kwargs" in body:
                    return httpx.Response(400, json={"error": {"message": "Extra inputs are not permitted: chat_template_kwargs"}})
            # Out-of-order Ollama complete: reject format FIRST (schema + json), then think SECOND
            if "19512" in url and url.endswith("/api/chat"):
                if "format" in body:
                    return httpx.Response(400, json={"error": "unsupported format schema"})
                if "think" in body:
                    return httpx.Response(400, json={"error": "unknown field: think"})
                return httpx.Response(200, json=_OK_OLLAMA)
            if url.endswith("/api/chat"):
                return httpx.Response(200, json=_OK_OLLAMA)
            return httpx.Response(200, json=_OK_OPENAI)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            # 1. Exclusions: tensorfold, lmstudio, litellm, plain OpenAI(provider="ollama"),
            #    native OllamaAdapter, fleet-peer-*, peer-source node, public custom+budget,
            #    Ollama :cloud+budget MUST NEVER send id_slot or cache_prompt!
            excluded_adapters = [
                adapter_for(FleetNode(id="tf", label="TF", kind="tensorfold", base_url="http://127.0.0.1:19520", default_model="m")),
                adapter_for(FleetNode(id="lms", label="LMS", kind="lmstudio", base_url="http://127.0.0.1:19521", default_model="m")),
                adapter_for(FleetNode(id="lproxy", label="LiteLLM", kind="litellm", base_url="http://127.0.0.1:19522", default_model="m")),
                adapter_for(FleetNode(id="p1", label="Peer", kind="llamacpp", source="peer", base_url="http://192.168.1.50:8080", default_model="m")),
                OpenAIAdapter(
                    "qwen3:32b",
                    base_url="http://127.0.0.1:19523/v1/chat/completions",
                    provider_name="ollama",
                    reply_budget=ReplyBudget("ollama", "http://127.0.0.1:19523/v1"),
                    http=client,
                ),
                OpenAIAdapter(
                    "m",
                    base_url="http://192.168.1.50:8080/v1/chat/completions",
                    provider_name="fleet-peer-0123456789",
                    reply_budget=ReplyBudget("fleet-peer-0123456789", "http://192.168.1.50:8080/v1"),
                    http=client,
                ),
                OpenAIAdapter(
                    "m",
                    base_url="https://api.together.xyz/v1/chat/completions",
                    provider_name="custom",
                    reply_budget=ReplyBudget("custom", "https://api.together.xyz/v1"),
                    http=client,
                ),
                OpenAIAdapter(
                    "gpt-oss:120b-cloud",
                    base_url="http://127.0.0.1:19524/v1/chat/completions",
                    provider_name="custom",
                    reply_budget=ReplyBudget("custom", "http://127.0.0.1:19524/v1"),
                    http=client,
                ),
                OllamaAdapter("qwen3:32b", base_url="http://127.0.0.1:19525/v1", http=client),
            ]
            for ad in excluded_adapters:
                ad._http = client
                await ad.complete(system="s", messages=_MSG, tools=[], slot_id=0)

            for idx, (_u, body) in enumerate(seen):
                assert "id_slot" not in body, f"adapter {idx} leaked id_slot"
                assert "cache_prompt" not in body, f"adapter {idx} leaked cache_prompt"

            # 2. Per-call slot_id overrides constructor id_slot on FleetAdapter(kind="llamacpp"),
            #    while explicit extra_body["id_slot"] wins over per-call slot_id.
            seen.clear()
            lc_ad = adapter_for(
                FleetNode(id="lc", label="LC", kind="llamacpp", base_url="http://127.0.0.1:19526", default_model="m"),
                id_slot=1,
            )
            lc_ad._http = client
            await lc_ad.complete(system="s", messages=_MSG, tools=[], slot_id=2)
            await lc_ad.complete(system="s", messages=_MSG, tools=[], slot_id=2, extra_body={"id_slot": 5})
            await lc_ad.complete(system="s", messages=_MSG, tools=[])
            assert seen[0][1]["id_slot"] == 2 and seen[0][1]["cache_prompt"] is True
            assert seen[1][1]["id_slot"] == 5 and seen[1][1]["cache_prompt"] is True
            assert seen[2][1]["id_slot"] == 1 and seen[2][1]["cache_prompt"] is True

            # 3. Out-of-order 400 retries: complete(slot -> min_p), prewarm(slot -> ctk), ollama(format -> think)
            seen.clear()
            ad_oo = OpenAIAdapter(
                "strict-oo",
                base_url="http://127.0.0.1:19510/v1/chat/completions",
                provider_name="custom",
                reply_budget=ReplyBudget("custom", "http://127.0.0.1:19510/v1"),
                http=client,
            )
            monkeypatch.setattr(ad_oo, "_should_memo_compat", lambda: True)
            r_oo = await ad_oo.complete(
                system="s",
                messages=_MSG,
                tools=[],
                sampling={"temperature": 0.15, "min_p": 0.05},
                slot_id=0,
            )
            assert r_oo.text == "ok"
            assert ("http://127.0.0.1:19510/v1/chat/completions", "strict-oo") in openai_mod._NO_SLOT_MODELS
            assert ("http://127.0.0.1:19510/v1/chat/completions", "strict-oo") in openai_mod._NO_MIN_P_MODELS

            ad_pw = OpenAIAdapter(
                "strict-pw",
                base_url="http://127.0.0.1:19511/v1/chat/completions",
                provider_name="custom",
                reply_budget=ReplyBudget("custom", "http://127.0.0.1:19511/v1"),
                http=client,
            )
            monkeypatch.setattr(ad_pw, "_should_memo_compat", lambda: True)
            assert await ad_pw.prewarm_prefix(system="sys", prefix_hash="oo-pw", slot_id=0) is True
            assert ("http://127.0.0.1:19511/v1/chat/completions", "strict-pw") in openai_mod._NO_SLOT_MODELS
            assert ("http://127.0.0.1:19511/v1/chat/completions", "strict-pw") in openai_mod._NO_CHAT_TEMPLATE_KWARGS_MODELS

            ol_oo = OllamaAdapter("qwen3:32b", base_url="http://127.0.0.1:19512/v1", http=client)
            monkeypatch.setattr(ol_oo, "_should_memo_compat", lambda: True)
            r_ol_oo = await ol_oo.complete(
                system="s",
                messages=_MSG,
                tools=[],
                think=False,
                format={"type": "object", "properties": {"a": {"type": "string"}}},
            )
            assert r_ol_oo.text == "ok"
            assert ("http://127.0.0.1:19512/api/chat", "qwen3:32b") in ollama_mod._NO_FORMAT_MODELS
            assert ("http://127.0.0.1:19512/api/chat", "qwen3:32b") in ollama_mod._NO_THINK_MODELS

    @pytest.mark.asyncio
    async def test_prewarm_blocks_peer_and_unverified_litellm_and_recovers_after_exception(self):
        hits: list[str] = []
        fail_first = {"boom": True}

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            hits.append(url)
            if "19530" in url and fail_first["boom"]:
                fail_first["boom"] = False
                raise httpx.ReadTimeout("simulated timeout")
            return httpx.Response(200, json=_OK_OPENAI)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            peer_prov = OpenAIAdapter(
                "m",
                base_url="http://192.168.1.50:8080/v1/chat/completions",
                provider_name="fleet-peer-0123456789",
                reply_budget=ReplyBudget("fleet-peer-0123456789", "http://192.168.1.50:8080/v1"),
                http=client,
            )
            peer_node = adapter_for(
                FleetNode(id="pnode", label="Desk", kind="llamacpp", source="peer", base_url="http://192.168.1.50:8080", default_model="m")
            )
            peer_node._http = client
            litellm_unverified = adapter_for(
                FleetNode(id="proxy", label="LiteLLM", kind="litellm", base_url="http://127.0.0.1:4000", default_model="gpt-4o")
            )
            litellm_unverified._http = client
            litellm_cloud = adapter_for(
                FleetNode(id="proxy2", label="LiteLLM", kind="litellm", base_url="http://127.0.0.1:4000", default_model="gpt-4o"),
                reply_facts=lambda _p, _m: {"cloud": True},
            )
            litellm_cloud._http = client

            assert await peer_prov.prewarm_prefix(system="sys", prefix_hash="p1") is False
            assert await peer_node.prewarm_prefix(system="sys", prefix_hash="p2") is False
            assert await litellm_unverified.prewarm_prefix(system="sys", prefix_hash="p3") is False
            assert await litellm_cloud.prewarm_prefix(system="sys", prefix_hash="p4") is False
            assert hits == []

            # Exception/timeout cleanup releases _PREWARM_INFLIGHT so immediate retry succeeds!
            local_ad = OpenAIAdapter(
                "local-m",
                base_url="http://127.0.0.1:19530/v1/chat/completions",
                provider_name="custom",
                reply_budget=ReplyBudget("custom", "http://127.0.0.1:19530/v1"),
                http=client,
            )
            assert await local_ad.prewarm_prefix(system="sys", prefix_hash="retry-key") is False
            assert not openai_mod._PREWARM_INFLIGHT
            assert await local_ad.prewarm_prefix(system="sys", prefix_hash="retry-key") is True
            assert len(hits) == 2

    @pytest.mark.asyncio
    async def test_own_work_interactive_nested_refcount_and_exception_cleanup(self):
        url = "http://127.0.0.1:11434/v1/chat/completions"

        # Nested turns stay busy until outermost exits
        with own_work.interactive_local_turn(url):
            assert own_work.interactive_local_busy(url) is True
            with own_work.interactive_local_turn(url):
                assert own_work.interactive_local_busy(url) is True
            # Inner exited, outer still active -> MUST stay busy!
            assert own_work.interactive_local_busy(url) is True
            assert await own_work.yield_to_interactive(url, timeout_s=0.0) is False
        assert own_work.interactive_local_busy(url) is False

        # Exception inside interactive_local_turn cleans up refcount cleanly
        with pytest.raises(RuntimeError, match="boom"):
            with own_work.interactive_local_turn(url):
                assert own_work.interactive_local_busy(url) is True
                raise RuntimeError("boom")
        assert own_work.interactive_local_busy(url) is False
        assert await own_work.yield_to_interactive(url, timeout_s=0.0) is True

    @pytest.mark.asyncio
    async def test_local_vs_hosted_response_format_400_and_ollama_stream_format_downgrade(
        self, monkeypatch
    ):
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            body = json.loads(request.content.decode("utf-8"))
            seen.append((url, body))
            if "19540" in url or "19541" in url or "api.openai.com" in url or "api.together.xyz" in url:
                if "response_format" in body:
                    return httpx.Response(400, json={"error": {"message": "unsupported response_format json_schema"}})
                if body.get("stream"):
                    return httpx.Response(200, text=_OK_SSE, headers={"content-type": "text/event-stream"})
                return httpx.Response(200, json=_OK_OPENAI)
            if "19542" in url and url.endswith("/api/chat"):
                if "format" in body:
                    return httpx.Response(400, json={"error": "invalid format schema"})
                return httpx.Response(200, content=_OK_OLLAMA_NDJSON.encode("utf-8"))
            return httpx.Response(200, json=_OK_OPENAI)

        schema_rf = repair_args_schema_format("read_file", {"type": "object", "properties": {"path": {"type": "string"}}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            # 1. Local OpenAI complete: json_schema -> json_object -> stripped + memoized
            ad_c = OpenAIAdapter(
                "local-rf-c",
                base_url="http://127.0.0.1:19540/v1/chat/completions",
                provider_name="fleet-local",
                reply_budget=ReplyBudget("fleet-local", "http://127.0.0.1:19540/v1"),
                http=client,
            )
            monkeypatch.setattr(ad_c, "_should_memo_compat", lambda: True)
            rc = await ad_c.complete(system="s", messages=_MSG, tools=[], response_format=schema_rf)
            assert rc.text == "ok"
            assert ("http://127.0.0.1:19540/v1/chat/completions", "local-rf-c") in openai_mod._NO_RESPONSE_FORMAT_MODELS

            # 2. Local OpenAI stream: json_schema -> json_object -> stripped + memoized
            ad_s = OpenAIAdapter(
                "local-rf-s",
                base_url="http://127.0.0.1:19541/v1/chat/completions",
                provider_name="fleet-local",
                reply_budget=ReplyBudget("fleet-local", "http://127.0.0.1:19541/v1"),
                http=client,
            )
            monkeypatch.setattr(ad_s, "_should_memo_compat", lambda: True)
            frames = [f async for f in ad_s.stream(system="s", messages=_MSG, tools=[], response_format=schema_rf)]
            assert frames[-1]["response"].text == "ok"
            assert ("http://127.0.0.1:19541/v1/chat/completions", "local-rf-s") in openai_mod._NO_RESPONSE_FORMAT_MODELS

            # 3. Hosted OpenAI AND public-URL custom+budget MUST still raise 400 honestly!
            hosted = OpenAIAdapter("gpt-4o-mini", api_key="demo-key-placeholder", http=client)
            with pytest.raises(ProviderError) as exc_h:
                await hosted.complete(system="s", messages=_MSG, tools=[], response_format=schema_rf)
            assert exc_h.value.status_code == 400

            public_custom = OpenAIAdapter(
                "remote-m",
                base_url="https://api.together.xyz/v1/chat/completions",
                provider_name="custom",
                reply_budget=ReplyBudget("custom", "https://api.together.xyz/v1"),
                http=client,
            )
            with pytest.raises(ProviderError) as exc_p:
                await public_custom.complete(system="s", messages=_MSG, tools=[], response_format=schema_rf)
            assert exc_p.value.status_code == 400

            # 4. OllamaAdapter.stream() 400 format downgrade: schema -> "json" -> stripped + memoized
            ol_s = OllamaAdapter("old-ollama-s", base_url="http://127.0.0.1:19542/v1", http=client)
            monkeypatch.setattr(ol_s, "_should_memo_compat", lambda: True)
            ol_frames = [
                f
                async for f in ol_s.stream(
                    system="s",
                    messages=_MSG,
                    tools=[],
                    format={"type": "object", "properties": {"path": {"type": "string"}}},
                )
            ]
            assert ol_frames[-1]["response"].text == "ok"
            assert ("http://127.0.0.1:19542/api/chat", "old-ollama-s") in ollama_mod._NO_FORMAT_MODELS

        b_c = [b for u, b in seen if "19540" in u]
        assert [b.get("response_format", {}).get("type") if "response_format" in b else None for b in b_c] == [
            "json_schema",
            "json_object",
            None,
        ]
        b_s = [b for u, b in seen if "19541" in u]
        assert [b.get("response_format", {}).get("type") if "response_format" in b else None for b in b_s] == [
            "json_schema",
            "json_object",
            None,
        ]
        b_ol = [b for u, b in seen if "19542" in u]
        assert len(b_ol) == 3
        assert isinstance(b_ol[0]["format"], dict)
        assert b_ol[1]["format"] == "json"
        assert "format" not in b_ol[2]

    @pytest.mark.asyncio
    async def test_prompted_tools_never_treats_public_custom_or_ollama_cloud_as_local(self):
        tools = [
            {
                "name": "read_file",
                "description": "Read a file.",
                "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
            }
        ]
        seen: list[tuple[str, dict[str, Any]]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append((str(request.url), body))
            is_first = sum(1 for u, _ in seen if u == str(request.url)) == 1
            content = (
                '```tool_call\n{"name": "read_file", bad}\n```'
                if is_first
                else '```tool_call\n{"name": "read_file", "arguments": {"path": "x.py"}}\n```'
            )
            if str(request.url).endswith("/api/chat"):
                return httpx.Response(
                    200,
                    json={"model": "gpt-oss:120b-cloud", "message": {"role": "assistant", "content": content}, "done": True},
                )
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            pub_custom = OpenAIAdapter(
                "remote-m",
                base_url="https://api.together.xyz/v1/chat/completions",
                provider_name="custom",
                http=client,
            )
            ol_cloud = OllamaAdapter(
                "gpt-oss:120b-cloud",
                base_url="http://127.0.0.1:19545/v1",
                http=client,
            )
            r1 = await PromptedToolsAdapter(pub_custom).complete(system="s", messages=_MSG, tools=tools)
            r2 = await PromptedToolsAdapter(ol_cloud).complete(system="s", messages=_MSG, tools=tools)
            assert r1.tool_calls[0].arguments == {"path": "x.py"}
            assert r2.tool_calls[0].arguments == {"path": "x.py"}

        # Neither public custom nor Ollama :cloud received response_format/format on repair round!
        for _u, body in seen:
            assert "response_format" not in body
            assert "format" not in body

