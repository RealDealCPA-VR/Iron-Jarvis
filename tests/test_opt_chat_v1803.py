"""Falsifiable proof tests for the Chat/Context/Providers optimization suite (v1.803.0).

Covers every verified finding in CC-P0-1..8, CC-P1-1..6, and CC-P2-1..4 with
deterministic, offline, behavioral assertions (zero live services, zero real
keys, zero wall-clock sleeps).
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

import iron_jarvis.capability_search.index as cap_index
import iron_jarvis.capability_search.route as cap_route
import iron_jarvis.context.agent_window as agent_window
import iron_jarvis.context.budget as budget_mod
import iron_jarvis.context.compaction as compaction_mod
import iron_jarvis.context.prefix as prefix_mod
import iron_jarvis.context.store as store_mod
import iron_jarvis.core.jsonish as jsonish
import iron_jarvis.daemon.chat_engine.context as engine_ctx
import iron_jarvis.daemon.chat_prefix as chat_prefix
import iron_jarvis.daemon.chat_turn as chat_turn
import iron_jarvis.daemon.routes.chat as chat_routes
import iron_jarvis.eval.pricing as pricing_mod
import iron_jarvis.guide.corpus as guide_corpus
import iron_jarvis.providers.adapters.anthropic as anthropic_mod
import iron_jarvis.providers.adapters.google as google_mod
import iron_jarvis.providers.adapters.grok_cli as grok_mod
import iron_jarvis.providers.adapters.openai as openai_mod
import iron_jarvis.providers.reply_budget as reply_budget
import iron_jarvis.providers.router as router_mod
from iron_jarvis.context.store import CompactionRecord
from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.core.turns import TURNS
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import (
    LLMAdapter,
    LLMMessage,
    LLMResponse,
    ProviderError,
    ToolCall,
)
from iron_jarvis.providers.router import ModelRouter, is_transient_error
from tests.test_wave3_chat_lanes_v1311 import _parse_sse, _post_turn


@pytest.fixture(autouse=True)
def _clean_turns():
    for tid in TURNS.running_ids():
        TURNS.release(tid)
    yield
    for tid in TURNS.running_ids():
        TURNS.release(tid)


def _fresh_app(tmp_path: Path):
    app = create_app(str(tmp_path))
    return app, app.state.platform


# =========================================================================
# CC-P0-1: stream lane appends _dv_step ONLY to _tool_content, never user SSE
# =========================================================================


def test_cc_p0_1_dv_step_model_only_not_user_visible(tmp_path: Path, monkeypatch):
    """In chat_stream, deliverables_step_note must be delivered to the model
    in the role='tool' message and NEVER leak into the user-visible tool_call
    SSE frame."""
    app, platform = _fresh_app(tmp_path)
    seen_round_messages: list[list[LLMMessage]] = []
    dv_marker = "\n[DV_INTERNAL_STEP_NOTE: exit code looked ok but printed error]"

    async def fake_stream(
        *, provider=None, model=None, messages=None, system="", tools=None, **kw
    ):
        seen_round_messages.append(list(messages or []))
        if len(seen_round_messages) == 1:
            tc = ToolCall(id="tc-dv-1", name="read_file", arguments={"path": "demo.txt"})
            yield {
                "type": "final",
                "provider": "mock",
                "model": "mock-v1",
                "response": LLMResponse(
                    text="",
                    tool_calls=[tc],
                    usage={"input_tokens": 10, "output_tokens": 5},
                ),
            }
        else:
            yield {"type": "text", "text": "Done."}
            yield {
                "type": "final",
                "provider": "mock",
                "model": "mock-v1",
                "response": LLMResponse(
                    text="Done.",
                    usage={"input_tokens": 20, "output_tokens": 5},
                ),
            }

    async def fake_invoke(name, arguments, ctx=None, **kw):
        return SimpleNamespace(
            ok=True,
            output="user-visible tool output",
            error="",
            data={},
            metadata={},
        )

    monkeypatch.setattr(platform.router, "stream", fake_stream)
    monkeypatch.setattr(platform.registry, "invoke", fake_invoke)
    monkeypatch.setattr(
        chat_turn,
        "deliverables_step_note",
        lambda name, result: dv_marker if name == "read_file" else "",
    )

    with TestClient(app) as client:
        resp = client.post(
            "/chat/stream",
            json={
                "messages": [{"role": "user", "content": "read demo.txt"}],
                "tools": ["read_file"],
                "provider": "mock",
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse(resp.text)

    tool_frames = [data for ev, data in frames if ev == "tool_call"]
    assert tool_frames, f"expected tool_call SSE frame; got {[ev for ev, _ in frames]}"
    for tf in tool_frames:
        assert dv_marker not in json.dumps(tf), "user-visible SSE leaked _dv_step"

    assert len(seen_round_messages) >= 2
    tool_msgs = [m for m in seen_round_messages[1] if getattr(m, "role", "") == "tool"]
    assert tool_msgs, "expected role=tool message on round 2"
    assert dv_marker in str(tool_msgs[-1].content)


# =========================================================================
# CC-P0-2: overlap grounding-independent prep, single pre_skill, zero-call Stop
# =========================================================================


def test_cc_p0_2_prep_group_canonical_order_cancels_early_refs():
    """Even when `refs` is started BEFORE `resources` (grounding overlap),
    a failure in `resources` must still cancel `refs` immediately because
    `refs` is canonically after `resources`."""

    async def _run():
        group = chat_turn._PrepGroup()
        refs_cancelled = asyncio.Event()

        async def slow_refs():
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                refs_cancelled.set()
                raise

        async def failing_resources():
            await asyncio.sleep(0)
            raise RuntimeError("resource exploded")

        group.start("refs", slow_refs())
        group.start("resources", failing_resources())
        try:
            with pytest.raises(RuntimeError, match="resource exploded"):
                await group.take("resources")
            await asyncio.wait_for(refs_cancelled.wait(), timeout=2.0)
        finally:
            await group.close()

    asyncio.run(_run())


@pytest.mark.parametrize("lane", ["post", "stream"])
def test_cc_p0_2_grounding_overlaps_independent_prep_both_lanes(
    tmp_path: Path, monkeypatch, lane: str
):
    """In BOTH POST and stream lanes, grounding-independent prep (`page`)
    must start concurrently with `_gather_grounding` — proved via a rendezvous
    barrier that deadlocks if serial."""
    app, platform = _fresh_app(tmp_path)
    ground_entered = threading.Event()
    page_entered = threading.Event()
    overlap_confirmed = {"both": False}

    orig_gather = chat_turn._gather_grounding

    async def barrier_grounding(*args, **kwargs):
        ground_entered.set()
        if await asyncio.to_thread(page_entered.wait, 5.0):
            overlap_confirmed["both"] = True
        return await orig_gather(*args, **kwargs)

    async def barrier_page(d, body):
        page_entered.set()
        await asyncio.to_thread(ground_entered.wait, 5.0)
        return "\n\n[PAGE-BARRIER]"

    monkeypatch.setattr(chat_turn, "_gather_grounding", barrier_grounding)
    monkeypatch.setattr(chat_routes, "_gather_grounding", barrier_grounding)
    monkeypatch.setattr(chat_turn, "_page_context_section", barrier_page)
    monkeypatch.setattr(chat_routes, "_page_context_section", barrier_page)

    with TestClient(app) as client:
        body = {
            "messages": [{"role": "user", "content": "hi"}],
            "page_context": {"title": "T", "path": "/t", "text": "hello page"},
            "provider": "mock",
        }
        if lane == "post":
            r = client.post("/chat", json=body)
            assert r.status_code == 200
        else:
            r = client.post("/chat/stream", json=body)
            assert r.status_code == 200
            _parse_sse(r.text)

    assert overlap_confirmed["both"], f"{lane} lane did not overlap page prep with _ground()"


def test_cc_p0_2_stream_passes_pre_skill_once(tmp_path: Path, monkeypatch):
    """stream_chat_turn must pass the pre-resolved folder skill to chat_stream
    so `turn_skill_async` runs ONCE per turn, not twice."""
    app, _platform = _fresh_app(tmp_path)
    fake_skill = SimpleNamespace(name="folder-sk", instructions="Do folder skill.")
    calls = 0

    async def counting_turn_skill(platform, body):
        nonlocal calls
        calls += 1
        return fake_skill

    monkeypatch.setattr(chat_turn, "turn_skill_async", counting_turn_skill)
    monkeypatch.setattr(
        chat_turn, "skill_playbook", lambda *args, **kwargs: "PLAYBOOK-TEXT"
    )

    with TestClient(app) as client:
        r = client.post(
            "/chat/stream",
            json={
                "messages": [{"role": "user", "content": "run skill"}],
                "skill": "folder-sk",
                "workspace_dir": str(tmp_path),
                "provider": "mock",
            },
        )
        assert r.status_code == 200
        _parse_sse(r.text)

    assert calls == 1, f"expected 1 turn_skill_async call, got {calls}"


def test_cc_p0_2_stop_during_recalling_zero_llm_calls(tmp_path: Path, monkeypatch):
    """Pressing Stop during `recalling` (even with a PDF attachment present)
    must produce ZERO LLM calls — neither PDF OCR nor route_request nor the
    main completion may fire."""
    app, platform = _fresh_app(tmp_path)
    pdf_path = tmp_path / "scan.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")

    llm_calls = 0
    attach_calls = 0
    route_calls = 0
    entered_ground = asyncio.Event()
    release_ground = asyncio.Event()

    async def spy_complete(*args, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        raise AssertionError("router.complete must not be called when stopped during recalling")

    async def spy_stream(*args, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        raise AssertionError("router.stream must not be called when stopped during recalling")
        yield  # pragma: no cover

    async def spy_attachments(*args, **kwargs):
        nonlocal attach_calls
        attach_calls += 1
        return [], ""

    def spy_start_route(*args, **kwargs):
        nonlocal route_calls
        route_calls += 1
        return None

    async def blocking_grounding(*args, **kwargs):
        entered_ground.set()
        await release_ground.wait()
        return chat_turn._Grounding()

    monkeypatch.setattr(platform.router, "complete", spy_complete)
    monkeypatch.setattr(platform.router, "stream", spy_stream)
    monkeypatch.setattr(chat_routes, "_prepare_attachments", spy_attachments)
    monkeypatch.setattr(chat_routes, "_gather_grounding", blocking_grounding)
    monkeypatch.setattr(chat_turn, "start_route_first", spy_start_route)

    async def _run():
        from iron_jarvis.daemon.schemas import ChatBody

        body = ChatBody(
            messages=[{"role": "user", "content": "summarize scan"}],
            attachments=[str(pdf_path)],
            provider="mock",
            turn_id="stop-during-recalling-1",
        )
        handle = TURNS.register("stop-during-recalling-1")

        async def _stop_when_recalling():
            await asyncio.wait_for(entered_ground.wait(), timeout=5.0)
            TURNS.stop("stop-during-recalling-1")
            release_ground.set()

        stopper = asyncio.create_task(_stop_when_recalling())
        frames = []
        try:
            async for chunk in chat_routes.chat_stream(platform, {}, body, handle=handle):
                frames.append(chunk)
        finally:
            await stopper
            TURNS.release("stop-during-recalling-1")
        return frames

    asyncio.run(_run())
    assert llm_calls == 0
    assert attach_calls == 0
    assert route_calls == 0


def test_cc_p0_2_direct_chat_stream_closes_prep_on_early_stop_and_defers_txt_attach(
    tmp_path: Path, monkeypatch
):
    """Direct `chat_stream(..., prep=None)` must:
    (a) NOT start `_prepare_attachments` during `recalling` for non-PDF `.txt`
        attachments (no RAG embedder / publish_blocked before `await _stop()`);
    (b) close its owned `_PrepGroup` on EVERY early return (both during
        `recalling` AND later during `attachments` / `resources` prep)."""
    app, platform = _fresh_app(tmp_path)
    txt_path = tmp_path / "big.txt"
    txt_path.write_text("hello " * 5000, encoding="utf-8")

    # Part A: Stop during `recalling` with a `.txt` attachment + slow `page`
    attach_calls = 0
    entered_ground = asyncio.Event()
    release_ground = asyncio.Event()
    page_started = asyncio.Event()
    page_cancelled = asyncio.Event()

    async def spy_attachments(*args, **kwargs):
        nonlocal attach_calls
        attach_calls += 1
        return [], ""

    async def slow_page(*args, **kwargs):
        page_started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            page_cancelled.set()
            raise

    async def blocking_grounding(*args, **kwargs):
        entered_ground.set()
        await release_ground.wait()
        return chat_turn._Grounding()

    monkeypatch.setattr(chat_routes, "_prepare_attachments", spy_attachments)
    monkeypatch.setattr(chat_routes, "_page_context_section", slow_page)
    monkeypatch.setattr(chat_routes, "_gather_grounding", blocking_grounding)

    async def _run_recalling_stop():
        from iron_jarvis.daemon.schemas import ChatBody

        body = ChatBody(
            messages=[{"role": "user", "content": "read big.txt"}],
            attachments=[str(txt_path)],
            page_context={"title": "P", "path": "/p", "text": "body"},
            provider="mock",
            turn_id="direct-stop-recalling",
        )
        handle = TURNS.register("direct-stop-recalling")

        async def _stopper():
            await asyncio.wait_for(entered_ground.wait(), timeout=5.0)
            await asyncio.wait_for(page_started.wait(), timeout=5.0)
            TURNS.stop("direct-stop-recalling")
            release_ground.set()

        t = asyncio.create_task(_stopper())
        try:
            async for _ in chat_routes.chat_stream(platform, {}, body, handle=handle):
                pass
        finally:
            await t
            TURNS.release("direct-stop-recalling")

    asyncio.run(_run_recalling_stop())
    assert attach_calls == 0, "non-PDF attachment must not start during recalling"
    assert page_cancelled.is_set(), "owned _PrepGroup did not cancel page on recalling Stop"

    # Part B: Early Stop AFTER `_ground()`, while waiting on `attachments` (L5358):
    # owned `_PrepGroup` must cancel in-flight `resources` step too.
    res_started = asyncio.Event()
    res_cancelled = asyncio.Event()
    att_started = asyncio.Event()

    async def fast_grounding(*args, **kwargs):
        return chat_turn._Grounding()

    async def slow_attachments(*args, **kwargs):
        att_started.set()
        await asyncio.sleep(30)
        return [], ""

    async def slow_resources(*args, **kwargs):
        res_started.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            res_cancelled.set()
            raise

    monkeypatch.setattr(chat_routes, "_gather_grounding", fast_grounding)
    monkeypatch.setattr(chat_routes, "_prepare_attachments", slow_attachments)
    monkeypatch.setattr(chat_routes, "read_turn_resources", slow_resources)

    async def _run_attach_stop():
        from iron_jarvis.daemon.schemas import ChatBody

        body = ChatBody(
            messages=[{"role": "user", "content": "read big.txt"}],
            attachments=[str(txt_path)],
            resources=[{"pack": "files", "uri": "file://a.txt"}],
            provider="mock",
            turn_id="direct-stop-attach",
        )
        handle = TURNS.register("direct-stop-attach")

        async def _stopper():
            await asyncio.wait_for(att_started.wait(), timeout=5.0)
            await asyncio.wait_for(res_started.wait(), timeout=5.0)
            TURNS.stop("direct-stop-attach")

        t = asyncio.create_task(_stopper())
        try:
            async for _ in chat_routes.chat_stream(platform, {}, body, handle=handle):
                pass
        finally:
            await t
            TURNS.release("direct-stop-attach")

    asyncio.run(_run_attach_stop())
    assert res_cancelled.is_set(), "owned _PrepGroup leaked resources task on post-ground Stop"


# =========================================================================
# CC-P0-3: route_request disables thinking (safe on legacy doubles) & parses 1x
# =========================================================================


def test_cc_p0_3_route_request_think_kw_legacy_double_and_single_parse(monkeypatch):
    """route_request passes think=False to routers accepting `think`, omits it
    for legacy test doubles without `think`, never sets tiny max_tokens, and
    calls `_first_list` once per response."""
    item = SimpleNamespace(id="web_search", kind="tool", name="web_search", title="Web search")

    async def fake_files_line(body):
        return ""

    monkeypatch.setattr(cap_route, "catalog", lambda platform: ("web_search — Web search", {"web_search": item}))
    monkeypatch.setattr(cap_route, "files_line", fake_files_line)
    monkeypatch.setattr(cap_route, "held_provider", lambda platform, p: "")

    def _make_d(router_obj):
        cfg = SimpleNamespace(default_provider="ollama", default_model="qwen3:8b")
        providers = SimpleNamespace(
            capability_profile=lambda p, m: SimpleNamespace(max_tools=lambda: 8)
        )
        platform = SimpleNamespace(config=cfg, providers=providers, router=router_obj)
        return SimpleNamespace(platform=platform)

    body = SimpleNamespace(
        messages=[SimpleNamespace(role="user", content="search the web for weather")],
        tools=[],
        auto_tools=True,
    )

    # 1) Router that accepts `think`
    modern_calls: list[dict[str, Any]] = []

    class ModernRouter:
        async def complete(
            self,
            *,
            provider=None,
            model=None,
            messages=None,
            system="",
            tools=None,
            task_class="",
            pin=False,
            think=None,
            **kw,
        ):
            modern_calls.append({"think": think, "kw": kw})
            return SimpleNamespace(
                provider="ollama",
                model="qwen3:8b",
                response=LLMResponse(text='["web_search"]'),
            )

    parse_count = 0
    real_first_list = cap_route._first_list

    def spy_first_list(text):
        nonlocal parse_count
        parse_count += 1
        return real_first_list(text)

    monkeypatch.setattr(cap_route, "_first_list", spy_first_list)

    out1 = asyncio.run(cap_route.route_request(_make_d(ModernRouter()), body, "ollama", "qwen3:8b"))
    assert out1 is not None and [e.id for e in out1.entries] == ["web_search"]
    assert modern_calls and modern_calls[0]["think"] is False
    assert "max_tokens" not in modern_calls[0]["kw"]
    assert parse_count == 1, f"expected 1 _first_list call, got {parse_count}"

    # 2) Legacy router double WITHOUT `think` parameter (strict signature)
    legacy_calls = 0

    class LegacyRouter:
        async def complete(
            self,
            *,
            provider=None,
            model=None,
            messages=None,
            system="",
            tools=None,
            task_class="",
            pin=False,
        ):
            nonlocal legacy_calls
            legacy_calls += 1
            return SimpleNamespace(
                provider="ollama",
                model="qwen3:8b",
                response=LLMResponse(text='["unasked"]'),
            )

    parse_count = 0
    out2 = asyncio.run(cap_route.route_request(_make_d(LegacyRouter()), body, "ollama", "qwen3:8b"))
    assert out2 is not None and out2.unasked is True
    assert legacy_calls == 1
    assert parse_count == 1, f"expected 1 _first_list call on unasked, got {parse_count}"


# =========================================================================
# CC-P0-4: CachedSystem 2-block split for coding sessions on Anthropic
# =========================================================================


def test_cc_p0_4_cached_system_splits_coding_prompt_for_anthropic():
    """Inactive StableTurn (coding session) returns a CachedSystem str whose
    Anthropic `_system_param` splits stable head (ephemeral) from dynamic tail
    (uncached), keeping total Anthropic cache_control marks <= 4."""
    turn = chat_prefix.StableTurn(active=False)
    head = "You are Iron Jarvis (stable coding instructions)."
    tail = "\n\n# Retrieved memory for this turn\nNote 123"
    msgs = [LLMMessage(role="user", content="fix bug")]

    sys_text, out_msgs, _plan = asyncio.run(
        turn.place(
            None,
            None,
            system=head,
            tail=tail,
            plan=None,
            msgs=msgs,
            images=[],
            tool_specs=[],
            provider="anthropic",
            model="claude-sonnet-4-5",
            ctx_messages=[],
        )
    )
    assert isinstance(sys_text, str)
    assert isinstance(sys_text, prefix_mod.CachedSystem)
    assert sys_text == head + tail
    assert sys_text.stable_chars == len(head)
    assert out_msgs == msgs

    blocks = anthropic_mod._system_param(sys_text)
    assert isinstance(blocks, list) and len(blocks) == 2
    assert blocks[0] == {"type": "text", "text": head, "cache_control": {"type": "ephemeral"}}
    assert blocks[1] == {"type": "text", "text": tail}
    assert "cache_control" not in blocks[1]

    # Plain string system (plain chat) remains single ephemeral block.
    plain_blocks = anthropic_mod._system_param("Plain system")
    assert plain_blocks == [
        {"type": "text", "text": "Plain system", "cache_control": {"type": "ephemeral"}}
    ]

    # Verify complete() and stream() both emit 2 blocks and <= 4 marks total.
    captured: list[dict[str, Any]] = []

    class FakeMessages:
        async def create(self, **kw):
            captured.append(kw)
            return SimpleNamespace(
                content=[SimpleNamespace(type="text", text="ok")],
                stop_reason="end_turn",
                usage=SimpleNamespace(input_tokens=5, output_tokens=2),
            )

        def stream(self, **kw):
            captured.append(kw)

            class _StreamCtx:
                async def __aenter__(self):
                    return self

                async def __aexit__(self, *a):
                    return False

                def __aiter__(self):
                    async def _gen():
                        yield SimpleNamespace(
                            type="content_block_delta",
                            delta=SimpleNamespace(type="text_delta", text="ok"),
                        )

                    return _gen()

                async def get_final_message(self):
                    return SimpleNamespace(
                        content=[SimpleNamespace(type="text", text="ok")],
                        stop_reason="end_turn",
                        usage=SimpleNamespace(input_tokens=5, output_tokens=2),
                    )

            return _StreamCtx()

    fake_sdk = SimpleNamespace(messages=FakeMessages())
    adapter = anthropic_mod.AnthropicAdapter(api_key="placeholder", model="claude-sonnet-4-5")
    adapter._client = lambda: fake_sdk

    tools = [{"name": "read_file", "description": "Read", "input_schema": {"type": "object"}}]
    asyncio.run(adapter.complete(messages=msgs, system=sys_text, tools=tools))

    async def _drain():
        return [f async for f in adapter.stream(messages=msgs, system=sys_text, tools=tools)]

    asyncio.run(_drain())
    assert len(captured) == 2

    def _count_marks(obj: Any) -> int:
        if isinstance(obj, dict):
            return (1 if "cache_control" in obj else 0) + sum(_count_marks(v) for v in obj.values())
        if isinstance(obj, list):
            return sum(_count_marks(v) for v in obj)
        return 0

    for req in captured:
        assert len(req["system"]) == 2
        assert "cache_control" in req["system"][0]
        assert "cache_control" not in req["system"][1]
        assert _count_marks(req) <= 4


# =========================================================================
# CC-P0-5: Prompt-cache usage parsing across Anthropic, Google, OpenAI + pricing
# =========================================================================


def test_cc_p0_5_anthropic_usage_sums_cache_tokens_and_omits_zeros():
    u_hit = anthropic_mod._anthropic_usage(
        SimpleNamespace(
            input_tokens=100,
            output_tokens=50,
            cache_read_input_tokens=800,
            cache_creation_input_tokens=200,
        )
    )
    assert u_hit == {
        "input_tokens": 1100,
        "output_tokens": 50,
        "cache_read_input_tokens": 800,
        "cache_creation_input_tokens": 200,
    }

    u_zero = anthropic_mod._anthropic_usage(
        SimpleNamespace(
            input_tokens=100,
            output_tokens=50,
            cache_read_input_tokens=0,
            cache_creation_input_tokens=0,
        )
    )
    assert u_zero == {"input_tokens": 100, "output_tokens": 50}
    assert "cache_read_input_tokens" not in u_zero
    assert "cache_creation_input_tokens" not in u_zero


def test_cc_p0_5_google_usage_records_cached_without_summing():
    adapter = google_mod.GoogleAdapter(api_key="placeholder", model="gemini-2.5-flash")
    resp = adapter._parse(
        {
            "candidates": [
                {"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {
                "promptTokenCount": 1000,
                "candidatesTokenCount": 40,
                "cachedContentTokenCount": 750,
            },
        }
    )
    assert resp.usage == {
        "input_tokens": 1000,
        "output_tokens": 40,
        "cache_read_input_tokens": 750,
    }

    # Zero cached tokens -> key omitted
    resp_zero = adapter._parse(
        {
            "candidates": [
                {"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}
            ],
            "usageMetadata": {
                "promptTokenCount": 1000,
                "candidatesTokenCount": 40,
                "cachedContentTokenCount": 0,
            },
        }
    )
    assert resp_zero.usage == {"input_tokens": 1000, "output_tokens": 40}


def test_cc_p0_5_openai_responses_usage_and_pricing_rates():
    sse = (
        'data: {"type":"response.completed","response":{"output":['
        '{"type":"message","content":[{"type":"output_text","text":"ok"}]}],'
        '"usage":{"input_tokens":1000,"output_tokens":20,'
        '"input_tokens_details":{"cached_tokens":600}}}}\n\n'
    )
    parsed = openai_mod.OpenAIAdapter._parse_sse(sse)
    assert parsed.usage == {
        "input_tokens": 1000,
        "output_tokens": 20,
        "cache_read_input_tokens": 600,
    }

    # OpenAI explicit cache_read rates (0.50x for gpt-4o/4o-mini, 0.10x for gpt-5)
    c_4o = pricing_mod.cost_for_usage(
        "openai",
        "gpt-4o",
        {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_input_tokens": 1_000_000},
    )
    assert abs(c_4o - 1.25) < 1e-6, f"expected 1.25 (0.50x), got {c_4o}"

    c_mini = pricing_mod.cost_for_usage(
        "openai",
        "gpt-4o-mini",
        {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_input_tokens": 1_000_000},
    )
    assert abs(c_mini - 0.075) < 1e-6, f"expected 0.075 (0.50x), got {c_mini}"

    c_gpt5 = pricing_mod.cost_for_usage(
        "openai",
        "gpt-5",
        {"input_tokens": 1_000_000, "output_tokens": 0, "cache_read_input_tokens": 1_000_000},
    )
    assert abs(c_gpt5 - 0.125) < 1e-6, f"expected 0.125 (0.10x), got {c_gpt5}"


def test_cc_p0_5_zero_input_tokens_omits_cache_read_and_sanitizes():
    """When input_tokens == 0 and cached > 0, clamping to 0 must NOT emit
    `cache_read_input_tokens: 0`; malformed/bool/negative values must sanitize."""
    g_usage = google_mod.GoogleAdapter._usage_from_meta(
        {"promptTokenCount": 0, "candidatesTokenCount": 5, "cachedContentTokenCount": 50}
    )
    assert g_usage == {"input_tokens": 0, "output_tokens": 5}
    assert "cache_read_input_tokens" not in g_usage

    g_bad = google_mod.GoogleAdapter._usage_from_meta(
        {"promptTokenCount": True, "candidatesTokenCount": -3, "cachedContentTokenCount": "bad"}
    )
    assert g_bad == {"input_tokens": 0, "output_tokens": 0}

    sse_zero_in = (
        'data: {"type":"response.completed","response":{"output":['
        '{"type":"message","content":[{"type":"output_text","text":"ok"}]}],'
        '"usage":{"input_tokens":0,"output_tokens":5,'
        '"input_tokens_details":{"cached_tokens":50}}}}\n\n'
    )
    p_zero = openai_mod.OpenAIAdapter._parse_sse(sse_zero_in)
    assert p_zero.usage == {"input_tokens": 0, "output_tokens": 5}
    assert "cache_read_input_tokens" not in p_zero.usage

    sse_bad = (
        'data: {"type":"response.completed","response":{"output":['
        '{"type":"message","content":[{"type":"output_text","text":"ok"}]}],'
        '"usage":{"input_tokens":true,"output_tokens":-7,'
        '"input_tokens_details":{"cached_tokens":true}}}}\n\n'
    )
    p_bad = openai_mod.OpenAIAdapter._parse_sse(sse_bad)
    assert p_bad.usage == {"input_tokens": 0, "output_tokens": 0}


# =========================================================================
# CC-P0-6: tool_calls & images token accounting in budget/agent_window/context
# =========================================================================


def test_cc_p0_6_message_tokens_prices_tool_calls_and_images():
    big_args = {"code": "x" * 4000}
    tc_msg = LLMMessage(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id="c1", name="write_file", arguments=big_args)],
    )
    img_msg = LLMMessage(
        role="user",
        content="describe",
        images=[
            {"media_type": "image/png", "data_b64": "AAAA"},
            {"media_type": "image/png", "data_b64": "BBBB"},
        ],
    )

    tc_toks = budget_mod.message_tokens(tc_msg)
    assert tc_toks > 900, f"expected >900 tokens for 4000-char tool_call args, got {tc_toks}"
    assert agent_window._block_tokens([tc_msg]) == tc_toks
    assert engine_ctx._tokens_of([tc_msg], "", None, "", "") == tc_toks

    img_toks = budget_mod.message_tokens(img_msg)
    assert img_toks >= 2 * budget_mod.IMAGE_TOKENS
    assert agent_window._block_tokens([img_msg]) == img_toks
    assert engine_ctx._tokens_of([img_msg], "", None, "", "") == img_toks


# =========================================================================
# CC-P0-7: loop-scoped pooled httpx.AsyncClient reuse + test seams
# =========================================================================


def test_cc_p0_7_loop_scoped_clients_reused_and_isolated_across_loops():
    adapters = [
        openai_mod.OpenAIAdapter(api_key="placeholder", model="gpt-4o-mini"),
        google_mod.GoogleAdapter(api_key="placeholder", model="gemini-2.5-flash"),
        grok_mod.GrokCliAdapter(model="grok-3"),
    ]
    for ad in adapters:
        # Calling _client() synchronously BEFORE entering any event loop must
        # NOT poison self._http or break subsequent per-loop isolation.
        sync_c = ad._client()
        assert getattr(ad, "_http", None) is None
        assert sync_c.follow_redirects is False

        async def _get_pair():
            c1 = ad._client()
            c2 = ad._client()
            return c1, c2

        c1_a, c2_a = asyncio.run(_get_pair())
        assert c1_a is c2_a, f"{type(ad).__name__} failed to reuse client within loop"
        assert c1_a is not sync_c, f"{type(ad).__name__} leaked sync fallback into loop"
        assert c1_a.follow_redirects is False

        c1_b, c2_b = asyncio.run(_get_pair())
        assert c1_b is c2_b
        assert c1_b is not c1_a, f"{type(ad).__name__} reused client across closed loop"

    # Injected _http seam is strictly preserved.
    sentinel = object()
    ad_injected = openai_mod.OpenAIAdapter(api_key="placeholder", http=sentinel)
    assert ad_injected._client() is sentinel


# =========================================================================
# CC-P0-8: GoogleAdapter.stream() propagates real HTTP/network errors directly
# =========================================================================


def test_cc_p0_8_google_stream_propagates_real_errors_without_double_call(monkeypatch):
    complete_calls = 0

    async def spy_complete(self, *args, **kwargs):
        nonlocal complete_calls
        complete_calls += 1
        return LLMResponse(text="fallback")

    monkeypatch.setattr(google_mod.GoogleAdapter, "complete", spy_complete)
    msgs = [LLMMessage(role="user", content="hello")]

    # Real HTTP 429 / 500 / Timeout must propagate without invoking complete().
    for exc in (
        ProviderError("rate limited", status_code=429, transient=True),
        ProviderError("server error", status_code=500, transient=True),
        ProviderError("bad request", status_code=400, transient=False),
        httpx.ReadTimeout("timed out"),
    ):
        adapter = google_mod.GoogleAdapter(api_key="placeholder", model="gemini-2.5-flash")

        async def _fail_sse(*args, _exc=exc, **kwargs):
            raise _exc
            yield  # pragma: no cover

        monkeypatch.setattr(adapter, "_stream_sse", _fail_sse)
        with pytest.raises(type(exc)):
            asyncio.run(_collect(adapter.stream(messages=msgs, system="", tools=[])))
        assert complete_calls == 0, f"complete() called on {exc!r}"

    # Stub transport without stream() (AttributeError) STILL degrades cleanly.
    adapter_stub = google_mod.GoogleAdapter(api_key="placeholder", model="gemini-2.5-flash")

    async def _attr_err(*args, **kwargs):
        raise AttributeError("fake client has no stream")
        yield  # pragma: no cover

    monkeypatch.setattr(adapter_stub, "_stream_sse", _attr_err)
    frames = asyncio.run(_collect(adapter_stub.stream(messages=msgs, system="", tools=[])))
    assert complete_calls == 1
    assert any(f.get("type") == "final" for f in frames)


async def _collect(agen):
    return [x async for x in agen]


# =========================================================================
# CC-P1-1: Already fixed on v1.802.0 (offloaded usage persistence + shield)
# =========================================================================


def test_cc_p1_1_usage_write_shielded_on_v1802(tmp_path: Path):
    """Behaviorally verify v1.802.0's offloaded `_persist_chat_usage` +
    `settle_usage_writes` persists a CANCELLED row even inside a cancelled
    anyio.CancelScope (reverting the shield would abort the wait early)."""
    import anyio
    from sqlmodel import Session, select
    from iron_jarvis.core.models import AgentRun, AgentState

    engine = make_engine(tmp_path / "usage.db")
    init_db(engine)
    d = SimpleNamespace(platform=SimpleNamespace(engine=engine))

    async def _run():
        pending: list[asyncio.Future[Any]] = []
        with anyio.CancelScope() as outer:
            outer.cancel()
            fut = chat_turn._persist_chat_usage(
                d,
                provider="mock",
                model="mock-v1",
                state=AgentState.CANCELLED,
                completions=1,
                usage_in=42,
                usage_out=7,
                thread_id="t-cancel-shield",
                turn_id="turn-cancel-shield",
                pending=pending,
            )
            assert fut is not None
            await chat_turn.settle_usage_writes(pending, turn_id="turn-cancel-shield")
        assert fut.done()

    asyncio.run(_run())
    with Session(engine) as db:
        rows = db.exec(select(AgentRun).where(AgentRun.thread_id == "t-cancel-shield")).all()
    assert len(rows) == 1
    assert rows[0].state == AgentState.CANCELLED
    assert rows[0].input_tokens == 42


# =========================================================================
# CC-P1-2: CompactionStore 0-query misses, ORM sync, verify() precision, budget
# =========================================================================


def test_cc_p1_2_compaction_store_zero_query_miss_and_orm_sync(tmp_path: Path):
    engine = make_engine(tmp_path / "compaction.db")
    init_db(engine)
    store = store_mod.CompactionStore(engine)

    queries = 0

    @event.listens_for(engine, "before_cursor_execute")
    def _count_sql(*args):
        nonlocal queries
        queries += 1

    missing_msgs = [
        {"role": "user", "content": "never compacted"},
        {"role": "assistant", "content": "nope"},
    ]
    # Prime the in-memory id index once.
    assert store.standing(missing_msgs) is None
    queries = 0
    # Second miss must execute ZERO SQL queries.
    assert store.standing(missing_msgs) is None
    assert queries == 0, f"expected 0 SQL queries on cached miss, got {queries}"

    # Direct ORM insert bypassing store.put() must invalidate via ORM event.
    from sqlmodel import Session

    msgs = [
        {"role": "user", "content": f"u{i}"} if i % 2 == 0 else {"role": "assistant", "content": f"a{i}"}
        for i in range(6)
    ]
    key2 = compaction_mod.prefix_key([f"{m['role']}\x1e{m['content']}" for m in msgs[:2]])
    key4 = compaction_mod.prefix_key([f"{m['role']}\x1e{m['content']}" for m in msgs[:4]])

    with Session(engine) as s:
        s.add(CompactionRecord(id=key2, summary="short summary", covers=2, trigger="auto", model="mock"))
        s.add(CompactionRecord(id=key4, summary="longer summary", covers=4, trigger="auto", model="mock"))
        s.commit()

    queries = 0
    best = store.standing(msgs)
    assert best is not None
    assert best.covers == 4
    assert best.summary == "longer summary"
    # Single refresh of known ids + single longest-prefix fetch (<= 2 SQL queries).
    assert queries <= 2


def test_cc_p1_2_compaction_store_interleaved_put_and_flush_then_commit(tmp_path: Path):
    """Verify both CompactionStore coherency races:
    1. External ORM insert before `store.put()` must NOT be masked by `put()`
       fast-advancing `_known_epoch`;
    2. A concurrent read between `session.flush()` and `session.commit()` must
       still refresh and see the row immediately after `commit()`."""
    from sqlmodel import Session

    engine = make_engine(tmp_path / "compaction_races.db")
    init_db(engine)
    store = store_mod.CompactionStore(engine)

    # Prime empty cache.
    assert store.get("k-ext") is None

    # 1) External ORM insert followed by store.put() for a different key.
    with Session(engine) as s:
        s.add(CompactionRecord(id="k-ext", summary="external row", covers=2, trigger="auto", model="m"))
        s.commit()

    store.put("k-put", summary="put row", covers=3, trigger="auto", model="m")
    got_ext = store.get("k-ext")
    assert got_ext is not None and got_ext.summary == "external row"
    got_put = store.get("k-put")
    assert got_put is not None and got_put.summary == "put row"

    # 2) Flush-then-commit window: read after flush() (uncommitted -> None),
    #    then commit() must bump epoch again so the next read sees the row.
    with Session(engine) as s:
        s.add(CompactionRecord(id="k-flush", summary="flushed row", covers=4, trigger="auto", model="m"))
        s.flush()
        # Uncommitted to other sessions, triggers cache refresh at post-flush epoch.
        assert store.get("k-flush") is None
        s.commit()

    got_flushed = store.get("k-flush")
    assert got_flushed is not None and got_flushed.summary == "flushed row"


def test_cc_p1_2_compaction_verify_path_precision_and_prompt_budget():
    transcript = (
        "USER: Inspect src/data.py for the 2026/11 report.\n"
        "ASSISTANT: Checked src/data.py — clean."
    )
    # Non-paths like and/or, 2026/11, 10/20 must NOT be flagged as hallucinated.
    kept_summary = (
        "Goals:\n- Checked src/data.py for 2026/11 and/or 10/20 totals.\n"
        "Open:\n- None."
    )
    cleaned, stripped = compaction_mod.verify(kept_summary, transcript_text=transcript)
    assert "2026/11" in cleaned
    assert "and/or" in cleaned
    assert "10/20" in cleaned
    assert not stripped

    # Hallucinated `a.py` must NOT falsely match substring inside `data.py`.
    hallucinated = "Files:\n- Edited a.py and src/data.py."
    cleaned2, stripped2 = compaction_mod.verify(hallucinated, transcript_text=transcript)
    assert any("a.py" in claim for claim in stripped2), f"expected a.py stripped; got {stripped2}"
    assert "a.py" not in cleaned2

    # build_prompt budgets oversized covered text while keeping `prior` intact.
    huge_pairs = [
        ("user", f"turn {i}: " + ("Z" * 15_000)) for i in range(12)
    ]
    prior_marker = "PRIOR_SUMMARY_MUST_SURVIVE_INTACT"
    _sys_p, user_p = compaction_mod.build_prompt(huge_pairs, prior=prior_marker)
    assert prior_marker in user_p
    assert len(user_p) < compaction_mod.MAX_COMPACT_INPUT_CHARS + 10_000


def test_cc_p1_2_apply_compaction_wires_ratio_prior_and_stripped_claims(monkeypatch):
    """_apply_compaction must pass measured ratio to estimate_tokens, pass prior
    to compact_messages when standing summary is older than KEEP_RECENT, and
    persist stripped_claims via store.put."""
    captured: dict[str, Any] = {"ratios": []}

    class FakeStore:
        def get(self, key):
            return None

        def standing(self, covered):
            # Older standing summary (covers=2) when len(covered) is much larger (> KEEP_RECENT + 2)
            return SimpleNamespace(covers=2, summary="PRIOR_TEXT")

        def put(self, key, **kw):
            captured["put_kw"] = kw
            return SimpleNamespace(
                id=key,
                covers=kw["covers"],
                summary=kw["summary"],
                stripped=kw.get("stripped", 0),
                trigger=kw.get("trigger", "auto"),
            )

    async def fake_compact(pairs, *, complete, trigger, prior=""):
        captured["prior"] = prior
        return SimpleNamespace(
            ok=True,
            summary="NEW_SUMMARY",
            stripped=1,
            stripped_claims=["fake.py"],
            usage={"input_tokens": 100, "output_tokens": 20},
            model="mock-v1",
            provider="mock",
            error="",
        )

    async def fake_bill(*a, **k):
        return None

    real_est = budget_mod.estimate_tokens

    def spy_est(text, chars_per_token=None):
        if chars_per_token is not None:
            captured["ratios"].append(chars_per_token)
        return real_est(text, chars_per_token)

    monkeypatch.setattr(chat_turn, "_history_ratio", lambda d, p, m: 3.1)
    monkeypatch.setattr(chat_turn, "_compaction_store", lambda platform: FakeStore())
    monkeypatch.setattr(chat_turn, "_compaction_enabled", lambda d: True)
    monkeypatch.setattr(chat_turn, "_context_window", lambda *a, **k: 500)
    monkeypatch.setattr(chat_turn, "bill_summary", fake_bill)
    monkeypatch.setattr(compaction_mod, "compact_messages", fake_compact)
    monkeypatch.setattr(budget_mod, "estimate_tokens", spy_est)

    async def dummy_complete(system, user):
        return LLMResponse(text="NEW_SUMMARY")

    d = SimpleNamespace(
        platform=SimpleNamespace(
            config=SimpleNamespace(compaction_enabled=True, default_provider="mock", default_model="mock"),
            engine=None,
            router=SimpleNamespace(),
            providers=SimpleNamespace(),
            _compaction_complete=lambda p, m: dummy_complete,
        )
    )
    # Need len(covered) - prior.covers > KEEP_RECENT so prior isn't reused verbatim
    n_turns = compaction_mod.KEEP_RECENT * 3 + 4
    body = SimpleNamespace(
        thread_id="t-wire",
        project_id="",
        messages=[
            SimpleNamespace(
                role="user" if i % 2 == 0 else "assistant",
                content=f"msg {i} " + ("word " * 40),
            )
            for i in range(n_turns)
        ],
    )

    asyncio.run(chat_turn._apply_compaction(d, body, "sys", "mock", "mock"))
    assert 3.1 in captured["ratios"], f"expected _history_ratio 3.1 used in _measure, got {captured['ratios']}"
    assert captured.get("prior") == "PRIOR_TEXT"
    assert captured.get("put_kw", {}).get("stripped_claims") == ["fake.py"]


# =========================================================================
# CC-P1-3: Anthropic & Google merge consecutive tool turns + unique Gemini IDs
# =========================================================================


def test_cc_p1_3_anthropic_and_google_merge_consecutive_tool_messages():
    msgs = [
        LLMMessage(role="user", content="read three files"),
        LLMMessage(
            role="assistant",
            content="",
            tool_calls=[
                ToolCall(id="t1", name="read_file", arguments={"path": "a"}),
                ToolCall(id="t2", name="read_file", arguments={"path": "b"}),
                ToolCall(id="t3", name="read_file", arguments={"path": "c"}),
            ],
        ),
        LLMMessage(role="tool", content="A", tool_call_id="t1", name="read_file"),
        LLMMessage(role="tool", content="B", tool_call_id="t2", name="read_file"),
        LLMMessage(role="tool", content="C", tool_call_id="t3", name="read_file"),
    ]

    anth = anthropic_mod.AnthropicAdapter._to_anthropic_messages(msgs)
    assert [m["role"] for m in anth] == ["user", "assistant", "user"]
    assert len(anth[2]["content"]) == 3
    assert [b["tool_use_id"] for b in anth[2]["content"]] == ["t1", "t2", "t3"]

    goog = google_mod.GoogleAdapter._to_contents(msgs)
    assert [c["role"] for c in goog] == ["user", "model", "user"]
    assert len(goog[2]["parts"]) == 3
    assert [p["functionResponse"]["name"] for p in goog[2]["parts"]] == [
        "read_file",
        "read_file",
        "read_file",
    ]


def test_cc_p1_3_google_unique_tool_ids_for_duplicate_names():
    adapter = google_mod.GoogleAdapter(api_key="placeholder", model="gemini-2.5-flash")
    resp = adapter._parse(
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"functionCall": {"name": "read_file", "args": {"path": "a.txt"}}},
                            {"functionCall": {"name": "read_file", "args": {"path": "b.txt"}}},
                        ]
                    },
                    "finishReason": "STOP",
                }
            ]
        }
    )
    assert len(resp.tool_calls) == 2
    assert resp.tool_calls[0].id != resp.tool_calls[1].id
    assert resp.tool_calls[0].name == "read_file"
    assert resp.tool_calls[1].name == "read_file"


# =========================================================================
# CC-P1-4: jsonish fast-path, want-filtered scan, strict=False, NUL rejection
# =========================================================================


def test_cc_p1_4_jsonish_fast_path_want_filter_and_strict_false(monkeypatch):
    scan_calls = 0
    real_scan = jsonish._scan

    def spy_scan(text):
        nonlocal scan_calls
        scan_calls += 1
        return real_scan(text)

    monkeypatch.setattr(jsonish, "_scan", spy_scan)

    # 1) Fast path: clean JSON does NOT invoke _scan at all.
    assert jsonish.loads_lenient('{"ok": true, "n": 42}', want=dict) == {"ok": True, "n": 42}
    assert scan_calls == 0

    # 2) Want=dict skips `[...]` brackets so > MAX_BALANCED brackets cannot starve `{...}`.
    noisy = " ".join(f"[ref-{i}]" for i in range(jsonish.MAX_BALANCED + 10)) + ' {"found": 1}'
    assert jsonish.loads_lenient(noisy, want=dict) == {"found": 1}

    # 3) Raw unescaped newline inside JSON string parses via strict=False.
    assert jsonish.loads_lenient('{"msg": "line1\nline2"}', want=dict) == {
        "msg": "line1\nline2"
    }

    # 4) NUL byte smuggling is strictly rejected.
    assert jsonish.loads_lenient('{"msg": "bad\x00byte"}', want=dict) is None


# =========================================================================
# CC-P1-5: _frames_until_stop Stop-before-get_nowait & maxsize=32
# =========================================================================


def test_cc_p1_5_frames_until_stop_checks_stop_before_queued_frames():
    """Even when multiple frames are queued inside `_frames_until_stop`
    (maxsize=32), calling `handle.stop()` must halt delivery immediately before
    `get_nowait()` drains buffered frames."""

    async def _run():
        handle = TURNS.register("stop-before-drain-1")
        queued_ready = asyncio.Event()

        async def burst_frames():
            for i in range(10):
                yield {"type": "text", "text": f"chunk-{i}"}
                if i == 5:
                    queued_ready.set()
            yield {"type": "final", "response": LLMResponse(text="all")}

        received: list[dict[str, Any]] = []
        try:
            async for frame in chat_routes._frames_until_stop(burst_frames(), handle):
                received.append(frame)
                if len(received) == 1:
                    # Let the pump buffer several frames in the maxsize=32 queue,
                    # then press Stop BEFORE iterating again.
                    await asyncio.wait_for(queued_ready.wait(), timeout=2.0)
                    handle.stop()
        finally:
            TURNS.release("stop-before-drain-1")
        return received

    got = asyncio.run(_run())
    text_frames = [f for f in got if f.get("type") == "text"]
    assert text_frames == [{"type": "text", "text": "chunk-0"}], (
        f"expected Stop to prevent draining buffered frames, got {got}"
    )
    assert got[-1].get("type") == "stopped"


# =========================================================================
# CC-P1-6: lazy _snapshot(), single-flight _local_liveness, ConnectionRefusedError
# =========================================================================


def test_cc_p1_6_lazy_snapshot_liveness_single_flight_and_conn_refused(monkeypatch):
    # 1) Happy path complete() & stream() never call _snapshot().
    class OkAdapter(LLMAdapter):
        provider = "anthropic"
        model = "claude-sonnet-4-5"
        supports_tools = True
        supports_vision = True

        async def complete(self, *, messages, system="", tools=None, **kw):
            return LLMResponse(text="ok")

        async def stream(self, *, messages, system="", tools=None, **kw):
            yield {"type": "text", "text": "ok"}
            yield {"type": "final", "response": LLMResponse(text="ok")}

    snap_calls = 0

    class FakePM:
        def __init__(self, adapters):
            self._adapters = adapters

        def available(self, name: str) -> bool:
            return name in self._adapters

        def all_available(self):
            return list(self._adapters.keys())

        def get(self, name, model=None):
            return self._adapters[name]

    from iron_jarvis.core.events import EventBus

    ok_ad = OkAdapter()
    router = ModelRouter(FakePM({"anthropic": ok_ad}), "anthropic", EventBus())
    real_snap = router._snapshot

    def spy_snap():
        nonlocal snap_calls
        snap_calls += 1
        return real_snap()

    monkeypatch.setattr(router, "_snapshot", spy_snap)
    msgs = [LLMMessage(role="user", content="hi")]

    asyncio.run(router.complete(provider="anthropic", messages=msgs, system="", tools=[]))
    asyncio.run(_collect(router.stream(provider="anthropic", messages=msgs, system="", tools=[])))
    assert snap_calls == 0, f"expected 0 _snapshot() calls on happy path, got {snap_calls}"

    # 2) Single-flight coalescing on _local_liveness for concurrent callers.
    get_calls = 0
    probe_gate = asyncio.Event()

    class SlowProbeClient:
        async def get(self, url, **kw):
            nonlocal get_calls
            get_calls += 1
            await probe_gate.wait()
            return SimpleNamespace(status_code=200)

    local_ad = openai_mod.OpenAIAdapter(
        api_key="ollama",
        model="qwen3:8b",
        base_url="http://127.0.0.1:19991/v1",
        provider_name="ollama",
        http=SlowProbeClient(),
    )
    local_router = ModelRouter(FakePM({"ollama": local_ad}), "ollama", EventBus())

    async def _run_coalesce():
        tasks = [asyncio.create_task(local_router._local_liveness(local_ad)) for _ in range(5)]
        await asyncio.sleep(0)
        probe_gate.set()
        return await asyncio.gather(*tasks)

    results = asyncio.run(_run_coalesce())
    assert results == [None] * 5
    assert get_calls == 1, f"expected 1 coalesced liveness GET, got {get_calls}"

    # 3) ConnectionRefusedError: is_transient_error stays True, 1 attempt (0 retries/sleeps),
    #    AND Auto-mode sideways failover still succeeds.
    assert is_transient_error(ConnectionRefusedError("refused")) is True

    refused_attempts = 0
    sleep_calls = 0

    async def spy_sleep(delay):
        nonlocal sleep_calls
        sleep_calls += 1

    monkeypatch.setattr(router_mod.asyncio, "sleep", spy_sleep)

    class RefusedAdapter(LLMAdapter):
        provider = "openai"
        model = "gpt-4o-mini"
        supports_tools = True
        supports_vision = True

        async def complete(self, *, messages, system="", tools=None, **kw):
            nonlocal refused_attempts
            refused_attempts += 1
            raise ConnectionRefusedError("[Errno 111] Connection refused")

    fail_router = ModelRouter(
        FakePM({"openai": RefusedAdapter(), "anthropic": ok_ad}),
        "openai",
        EventBus(),
    )
    # Pinned: fails fast after 1 attempt, 0 sleeps.
    with pytest.raises(ConnectionRefusedError):
        asyncio.run(fail_router.complete(provider="openai", messages=msgs, system="", tools=[], pin=True))
    assert refused_attempts == 1
    assert sleep_calls == 0

    # Non-pinned sideways failover: fails over to healthy backup after 1 refused attempt.
    refused_attempts = 0
    res = asyncio.run(fail_router.complete(provider=None, messages=msgs, system="", tools=[], pin=False))
    assert refused_attempts == 1
    assert sleep_calls == 0
    assert res.provider == "anthropic"
    assert res.response.text == "ok"

    # 4) Foreign/closed-loop stale future under recycled id(loop) key is pruned
    #    and never awaited cross-loop.
    foreign_loop = asyncio.new_event_loop()
    foreign_fut = foreign_loop.create_future()
    foreign_loop.close()

    probe_calls_2 = 0

    class ProbeClient2:
        async def get(self, url, **kw):
            nonlocal probe_calls_2
            probe_calls_2 += 1
            return SimpleNamespace(status_code=200)

    local_ad_2 = openai_mod.OpenAIAdapter(
        api_key="ollama",
        model="qwen3:8b",
        base_url="http://127.0.0.1:19992/v1",
        provider_name="ollama",
        http=ProbeClient2(),
    )
    local_router_2 = ModelRouter(FakePM({"ollama": local_ad_2}), "ollama", EventBus())

    async def _run_recycled_key():
        cur_loop = asyncio.get_running_loop()
        url = local_router_2._probe_url(local_ad_2)
        local_router_2._liveness_inflight[(id(cur_loop), url)] = foreign_fut
        return await local_router_2._local_liveness(local_ad_2)

    assert asyncio.run(_run_recycled_key()) is None
    assert probe_calls_2 == 1


# =========================================================================
# CC-P2-1: tool-spec token LRU cache + O(N) transcript/window shrinking
# =========================================================================


def test_cc_p2_1_tool_spec_memoization_and_linear_shrink(monkeypatch):
    specs = [
        {"name": "read_file", "description": "Read a file", "input_schema": {"type": "object"}},
        {"name": "write_file", "description": "Write a file", "input_schema": {"type": "object"}},
    ]

    dumps_calls = 0
    real_dumps = engine_ctx._json.dumps

    def spy_dumps(*args, **kwargs):
        nonlocal dumps_calls
        dumps_calls += 1
        return real_dumps(*args, **kwargs)

    monkeypatch.setattr(engine_ctx._json, "dumps", spy_dumps)
    t1 = engine_ctx._tool_spec_tokens(specs)
    t2 = engine_ctx._tool_spec_tokens(specs)
    assert t1 == t2 and t1 > 0
    assert dumps_calls == 1, f"expected 1 json.dumps on repeated identical specs, got {dumps_calls}"

    # Mutating a spec in-place must bust the cache and recompute.
    specs[0]["description"] = "Read a file with lots of extra documentation " * 20
    t3 = engine_ctx._tool_spec_tokens(specs)
    assert t3 > t1
    assert dumps_calls == 2

    # reply_budget._tools_wire_tokens also memoizes and detects mutation.
    rb_dumps = 0
    real_rb_dumps = reply_budget.json.dumps

    def spy_rb_dumps(*args, **kwargs):
        nonlocal rb_dumps
        rb_dumps += 1
        return real_rb_dumps(*args, **kwargs)

    monkeypatch.setattr(reply_budget.json, "dumps", spy_rb_dumps)
    r1 = reply_budget._tools_wire_tokens(specs, 3.6)
    r2 = reply_budget._tools_wire_tokens(specs, 3.6)
    assert r1 == r2 and rb_dumps == 1

    # Linear O(N) suffix sum in _shrink_to_window on 120 messages.
    tok_calls = 0
    real_msg_toks = budget_mod.message_tokens

    def spy_msg_toks(m, ratio=None):
        nonlocal tok_calls
        tok_calls += 1
        return real_msg_toks(m, ratio)

    monkeypatch.setattr(budget_mod, "message_tokens", spy_msg_toks)
    long_msgs = []
    for i in range(60):
        long_msgs.append(LLMMessage(role="user", content=f"user turn {i} " + ("a" * 300)))
        long_msgs.append(LLMMessage(role="assistant", content=f"asst turn {i} " + ("b" * 300)))
    shrunk, _sys2, dropped = engine_ctx._shrink_to_window(
        None, long_msgs, "sys", "", "", head=len(long_msgs), window=1500
    )
    assert dropped > 0 and len(shrunk) < len(long_msgs)
    # O(N) = ~120 calls (plus initial check = <= 250); O(N^2) would be > 3500 calls.
    assert tok_calls <= 300, f"expected O(N) message_tokens calls, got {tok_calls}"


# =========================================================================
# CC-P2-2: OpenAI _NO_REASONING_MODELS in _complete_once + 1-pass Responses SSE
# =========================================================================


def test_cc_p2_2_openai_no_reasoning_memo_and_single_pass_responses_sse(monkeypatch):
    # 1) _complete_once skips reasoning_effort when (endpoint, model) is memoized.
    sent_bodies: list[dict[str, Any]] = []

    class FakeHTTP:
        async def post(self, url, json=None, headers=None, **kw):
            sent_bodies.append(dict(json or {}))
            return SimpleNamespace(
                status_code=200,
                text="{}",
                json=lambda: {
                    "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                },
            )

    ad = openai_mod.OpenAIAdapter(
        api_key="placeholder",
        model="memo-no-reason-model",
        base_url="http://127.0.0.1:18888/v1",
        http=FakeHTTP(),
    )
    key = (ad._endpoint, ad.model)
    openai_mod._NO_REASONING_MODELS.add(key)
    try:
        resp = asyncio.run(
            ad._complete_once(
                system="",
                messages=[LLMMessage(role="user", content="hi")],
                tools=[],
                reasoning="high",
            )
        )
        assert resp.text == "hi"
        assert len(sent_bodies) == 1
        assert openai_mod._REASONING_FIELD not in sent_bodies[0]
    finally:
        openai_mod._NO_REASONING_MODELS.discard(key)

    # 2) _consume_responses_stream does NOT call _parse_sse (single-pass parse).
    def forbid_parse_sse(*args, **kwargs):
        raise AssertionError("_consume_responses_stream must not re-parse via _parse_sse")

    monkeypatch.setattr(openai_mod.OpenAIAdapter, "_parse_sse", staticmethod(forbid_parse_sse))

    sse_lines = [
        'data: {"type":"response.output_text.delta","delta":"Hel"}',
        'data: {"type":"response.output_text.delta","delta":"lo"}',
        'data: {"type":"response.completed","response":{"output":['
        '{"type":"message","content":[{"type":"output_text","text":"Hello"}]}],'
        '"usage":{"input_tokens":50,"output_tokens":5,'
        '"input_tokens_details":{"cached_tokens":20}}}}',
        "data: [DONE]",
    ]

    class FakeResp:
        async def aiter_lines(self):
            for ln in sse_lines:
                yield ln

    frames = asyncio.run(_collect(ad._consume_responses_stream(FakeResp())))
    deltas = [f["text"] for f in frames if f.get("type") == "text"]
    finals = [f["response"] for f in frames if f.get("type") == "final"]
    assert "".join(deltas) == "Hello"
    assert len(finals) == 1
    assert finals[0].text == "Hello"
    assert finals[0].usage == {
        "input_tokens": 50,
        "output_tokens": 5,
        "cache_read_input_tokens": 20,
    }


# =========================================================================
# CC-P2-3: attachment suffix dedup + CapabilityIndex._signature filter
# =========================================================================


def test_cc_p2_3_attachment_suffix_dedup_and_capability_signature_filter(monkeypatch):
    # 1) _fill_attachment_pass deduplicates repeated suffixes (10 PDFs -> 1 call).
    import iron_jarvis.documents.attachment_rag as attach_rag

    read_calls: list[str] = []
    change_calls: list[str] = []

    def spy_live_tool_names(suffix, *, kind="read"):
        read_calls.append(suffix)
        return ["read_document"]

    def spy_change_verbs(suffix, *args, **kwargs):
        change_calls.append(suffix)
        return []

    monkeypatch.setattr(attach_rag, "live_tool_names", spy_live_tool_names)
    monkeypatch.setattr(attach_rag, "change_verbs_wanted", spy_change_verbs)

    fake_d = SimpleNamespace(
        platform=SimpleNamespace(
            registry=SimpleNamespace(
                names=lambda: ["read_document"],
                get=lambda name: object() if name == "read_document" else None,
            ),
            config=SimpleNamespace(),
        )
    )
    body = SimpleNamespace(
        messages=[SimpleNamespace(role="user", content="summarize these")],
        attachments=["doc_0.pdf", "doc_1.pdf", "DOC_UPPER.PDF", "sheet.xlsx"],
        tools=[],
        auto_tools=True,
    )
    chat_turn._resolve_armed_tools(fake_d, body)
    assert len(read_calls) == 2, f"expected 2 unique suffix lookups (.pdf, .xlsx), got {read_calls}"
    assert len(change_calls) == 2

    # 2) CapabilityIndex._signature ignores NOT_FOR_CHAT and mcp__* in base[0].
    names = ["read_file", "web_search"]
    platform = SimpleNamespace(
        registry=SimpleNamespace(names=lambda: list(names), custom_names=lambda: []),
        extensions=SimpleNamespace(signature=lambda: ("ext-v1",)),
        mcp=SimpleNamespace(signature=lambda: ()),
        skills=SimpleNamespace(names=lambda: ()),
        workflows=SimpleNamespace(names=lambda: ()),
        agents=SimpleNamespace(names=lambda: ()),
    )
    sig_before = cap_index._signature(platform)
    not_for_chat_sample = next(iter(cap_index.NOT_FOR_CHAT))
    names.extend([not_for_chat_sample, "mcp__demo__ping"])
    sig_after = cap_index._signature(platform)
    assert sig_before == sig_after


# =========================================================================
# CC-P2-4: GuideIndex precomputed Section.flat + cached corpus stats
# =========================================================================


def test_cc_p2_4_guide_index_precomputed_flat_and_cached_idf(monkeypatch):
    sec = guide_corpus.Section("doc1", "Guide", "H1 › Setup", "Install the daemon locally.")
    assert sec.flat == "h1 setup install the daemon locally"

    idx = guide_corpus.GuideIndex()
    idx.docs = [
        guide_corpus.Section("doc1", "Guide", "Updates", "How automatic updates work."),
        guide_corpus.Section("doc2", "Guide", "Memory", "How memory recall works."),
    ]

    r1 = idx.search("automatic updates")
    cache_after_r1 = idx._stats_cache
    assert r1 and cache_after_r1 is not None

    r2 = idx.search("memory recall")
    cache_after_r2 = idx._stats_cache
    assert r2 and cache_after_r2 is cache_after_r1, "expected cached corpus stats reused across searches"

    # Mutating via docs setter invalidates the cache and rebuilds on next search.
    idx.docs = idx.docs + [
        guide_corpus.Section("doc3", "Guide", "Tools", "How tools run.")
    ]
    assert idx._stats_cache is None
    r3 = idx.search("tools")
    assert r3 and idx._stats_cache is not None and idx._stats_cache is not cache_after_r1
