"""Cowork-parity Wave 2 regression pins (v1.820.0).

Covers every hardening item that closed the remaining gaps from the owner's
large-folder DeepSeek document run:
  1. Free on-PC Windows OCR reads up to 50 pages (`LOCAL_OCR_MAX_PAGES`) while
     paid vision fallback calls stay strictly capped at `max_pages` (default 10)
     and explicit `max_pages < 10` caps remain respected.
  2. Real `/v1/models` discovered context window hints (including OpenRouter
     `context_length` and `top_provider.context_length`) flow into
     `_ladder_window_source` without guessing unprobed cloud models.
  3. DeepSeek multi-turn `reasoning_content` replay inside tool-calling turns
     on both `complete()` and `stream()`, with 400 fallback stripping +
     memoization, non-DeepSeek isolation, and Anthropic `_FOREIGN_CARRIERS`
     filtering.
  4. Parallel stateless document/folder/spreadsheet/PDF/image readers in both
     `chat_turn.CONCURRENT_READ_TOOLS` and `tool_script.MAP_TOGETHER`.
  5. Plain-chat scratch-variant and compaction thrashing detector + breaker in
     `TurnLoopGuard` wired lock-step into BOTH chat lanes (`run_chat_turn` and
     `stream_chat_turn`), skipped when a coding harness is active.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from PIL import Image

from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_turn import (
    COMPACTION_STOP_COUNT,
    COMPACTION_WARN_COUNT,
    SCRATCH_STOP_VARIANTS,
    SCRATCH_WARN_VARIANTS,
    TurnLoopGuard,
    _ladder_window_source,
    run_chat_turn,
)
from iron_jarvis.daemon.routes.chat import stream_chat_turn
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.documents import local_ocr, ocr as ocr_mod
from iron_jarvis.documents.attachment_rag import ocr_pages_spent
from iron_jarvis.documents.local_ocr import OcrResult
from iron_jarvis.documents.ocr import LOCAL_OCR_MAX_PAGES, ocr_image, ocr_pdf
from iron_jarvis.providers import discovery
from iron_jarvis.providers.adapters import anthropic as anthropic_mod
from iron_jarvis.providers.adapters import openai as openai_mod
from iron_jarvis.providers.adapters.base import LLMMessage, LLMResponse, ToolCall
from iron_jarvis.providers.adapters.openai import OpenAIAdapter
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.tools import tool_script as TS
from iron_jarvis.tools.base import ToolResult
from iron_jarvis.tools.permissions import PermissionEngine


# ---------------------------------------------- 1. Free local OCR 50-page cap --


def _tiny_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


class _CountingVisionRouter:
    def __init__(self) -> None:
        self.calls: int = 0

    def has_vision_model(self) -> bool:
        return True

    async def complete(self, **kwargs: Any) -> RouteResult:
        self.calls += 1
        return RouteResult(
            LLMResponse(text=f"Vision line for call {self.calls}"),
            "openai",
            "gpt-4o",
        )


@pytest.mark.asyncio
async def test_free_local_ocr_reads_beyond_10_page_vision_cap(tmp_path, monkeypatch):
    """A 15-page scanned PDF reads all 15 pages locally for $0 when Windows OCR
    is available, spending 0 vision calls even at default max_pages=10."""
    pdf = tmp_path / "tax_return_15p.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    png = _tiny_png()

    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)
    monkeypatch.setattr(local_ocr, "local_enabled", lambda _cfg: True)
    monkeypatch.setattr(
        ocr_mod,
        "_harvest_pdf_scan_images",
        lambda _p, max_pages=10, pages=None, encode_jpeg=False: (
            [png] * min(15, max_pages),
            15,
            list(range(1, min(15, max_pages) + 1)),
        ),
    )
    monkeypatch.setattr(
        local_ocr,
        "read_pages",
        lambda blobs, numbers, _cfg: {
            n: OcrResult(text=f"Schedule K-1 page {n} ordinary income 12,345", confident=True, number_heavy=False, seconds=0.05)
            for n in numbers
        },
    )

    router = _CountingVisionRouter()
    text, note = await ocr_pdf(pdf, router, max_pages=10)
    assert LOCAL_OCR_MAX_PAGES == 50
    assert router.calls == 0
    for page_num in range(1, 16):
        assert f"[page {page_num}]" in text
    assert "15 of 15 page(s) transcribed" in note
    assert "15 read on this PC by machine OCR" in note
    assert ocr_pages_spent(note, text, 10) == 0


@pytest.mark.asyncio
async def test_vision_fallback_stays_strictly_capped_at_max_pages(tmp_path, monkeypatch):
    """Even when free local OCR harvests >10 pages, pages that fail local OCR
    only send at most `max_pages` (10) to paid vision."""
    pdf = tmp_path / "handwritten_15p.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    png = _tiny_png()

    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)
    monkeypatch.setattr(local_ocr, "local_enabled", lambda _cfg: True)
    monkeypatch.setattr(
        ocr_mod,
        "_harvest_pdf_scan_images",
        lambda _p, max_pages=10, pages=None, encode_jpeg=False: (
            [png] * min(15, max_pages),
            15,
            list(range(1, min(15, max_pages) + 1)),
        ),
    )
    monkeypatch.setattr(local_ocr, "read_pages", lambda blobs, numbers, _cfg: {})

    router = _CountingVisionRouter()
    text, note = await ocr_pdf(pdf, router, max_pages=10)
    assert router.calls == 10
    assert "[page 10]" in text
    assert "[page 11]" not in text
    assert ocr_pages_spent(note, text, 10) == 10


@pytest.mark.asyncio
async def test_explicit_tight_max_pages_below_10_is_respected(tmp_path, monkeypatch):
    """Callers that deliberately cap max_pages below 10 (e.g. a 3-page budget)
    still harvest only that many pages."""
    pdf = tmp_path / "budget_15p.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    png = _tiny_png()
    harvested_caps: list[int] = []

    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)
    monkeypatch.setattr(local_ocr, "local_enabled", lambda _cfg: True)

    def fake_harvest(_p, max_pages=10, pages=None, encode_jpeg=False):
        harvested_caps.append(max_pages)
        return ([png] * min(15, max_pages), 15, list(range(1, min(15, max_pages) + 1)))

    monkeypatch.setattr(ocr_mod, "_harvest_pdf_scan_images", fake_harvest)
    monkeypatch.setattr(
        local_ocr,
        "read_pages",
        lambda blobs, numbers, _cfg: {
            n: OcrResult(text=f"Page {n} text", confident=True, number_heavy=False, seconds=0.05)
            for n in numbers
        },
    )

    router = _CountingVisionRouter()
    text, note = await ocr_pdf(pdf, router, max_pages=3)
    assert harvested_caps == [3]
    assert "[page 3]" in text and "[page 4]" not in text
    assert "3 of 15 page(s) transcribed" in note


@pytest.mark.asyncio
async def test_multipage_tiff_reads_beyond_10_pages_on_free_local_ocr(tmp_path, monkeypatch):
    """A 14-page scanner TIFF reads all 14 pages via free local OCR."""
    tif = tmp_path / "fax_14p.tif"
    frames = [Image.new("RGB", (60, 40), (255, 255, 255)) for _ in range(14)]
    frames[0].save(tif, format="TIFF", save_all=True, append_images=frames[1:])

    monkeypatch.setattr(local_ocr, "_FORCED_OFF", False)
    monkeypatch.setattr(local_ocr, "available", lambda: True)
    monkeypatch.setattr(local_ocr, "local_enabled", lambda _cfg: True)
    monkeypatch.setattr(
        local_ocr,
        "read_pages",
        lambda blobs, numbers, _cfg: {
            n: OcrResult(text=f"Fax page {n} content", confident=True, number_heavy=False, seconds=0.05)
            for n in numbers
        },
    )

    router = _CountingVisionRouter()
    text, note = await ocr_image(tif, router, max_pages=10)
    assert router.calls == 0
    assert "[page 14]" in text
    assert "14 of 14 page(s) transcribed" in note


# ------------------------------- 2. Discovered /v1/models context windows --


def test_openrouter_models_records_context_length_and_top_provider_hints(monkeypatch):
    """OpenRouter `/v1/models` populates discovery window hints from both
    `context_length` and `top_provider.context_length`."""
    saved = dict(discovery._window_hints)
    try:
        discovery._window_hints.clear()
        monkeypatch.setattr(
            discovery,
            "_get_json",
            lambda _url, _headers=None: {
                "data": [
                    {"id": "deepseek/deepseek-v3.2", "context_length": 163_840},
                    {
                        "id": "acme/nested-ctx",
                        "top_provider": {"context_length": 131_072},
                    },
                ]
            },
        )
        ids = discovery._openrouter_models("sk-or-test")
        assert "deepseek/deepseek-v3.2" in ids
        assert discovery.has_window_hints() is True
        assert (
            discovery.discovered_window(
                "https://openrouter.ai/api/v1", "deepseek/deepseek-v3.2"
            )
            == 163_840
        )
        assert (
            discovery.discovered_window(
                "https://openrouter.ai/api/v1/chat/completions",
                "deepseek/deepseek-v3.2",
            )
            == 163_840
        )
        assert (
            discovery.discovered_window(
                "https://openrouter.ai/api/v1", "acme/nested-ctx"
            )
            == 131_072
        )
    finally:
        discovery._window_hints.clear()
        discovery._window_hints.update(saved)


def test_ladder_window_source_uses_discovered_endpoint_window_without_guessing():
    """`_ladder_window_source` uses server-reported `/v1/models` window hints
    for DeepSeek / OpenRouter while still returning (None, '') for unprobed
    models (preserving `test_manager_envelope_v1201.py`)."""
    saved = dict(discovery._window_hints)
    try:
        discovery._window_hints.clear()
        discovery._record_window_hints(
            "https://openrouter.ai/api/v1",
            [{"id": "deepseek/deepseek-v3.2", "context_length": 163_840}],
        )
        discovery._record_window_hints(
            "https://api.deepseek.com/v1",
            [{"id": "deepseek-reasoner", "context_length": 131_072}],
        )

        adapters = {
            "openrouter": SimpleNamespace(
                _endpoint="https://openrouter.ai/api/v1/chat/completions",
                reply_budget=None,
            ),
            "deepseek": SimpleNamespace(
                _endpoint="https://api.deepseek.com/v1/chat/completions",
                reply_budget=None,
            ),
            "anthropic": SimpleNamespace(
                _endpoint="https://api.anthropic.com/v1/messages",
                reply_budget=None,
            ),
        }
        d = SimpleNamespace(
            platform=SimpleNamespace(
                config=SimpleNamespace(model_context_windows={}),
                providers=SimpleNamespace(get=lambda name, _m=None: adapters.get(name)),
            )
        )

        assert _ladder_window_source(d, "openrouter", "deepseek/deepseek-v3.2") == (
            163_840,
            "endpoint",
        )
        assert _ladder_window_source(d, "deepseek", "deepseek-reasoner") == (
            131_072,
            "endpoint",
        )
        assert _ladder_window_source(d, "anthropic", "claude-opus-4-8") == (None, "default")
    finally:
        discovery._window_hints.clear()
        discovery._window_hints.update(saved)


# ------------------------------- 3. DeepSeek reasoning_content tool replay --


def _mock_adapter(
    model: str,
    handler,
    *,
    base_url: str = "https://api.deepseek.com/v1",
) -> OpenAIAdapter:
    adapter = OpenAIAdapter(model=model, api_key="test-key", base_url=base_url)
    adapter._http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return adapter


@pytest.mark.asyncio
async def test_deepseek_complete_captures_and_replays_reasoning_content():
    """DeepSeek tool-call responses store `reasoning_content` in `raw_blocks`
    and replay it on the next round inside the same tool loop."""
    seen_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if len(seen_bodies) == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "reasoning_content": "Check 1099S.pdf before summarizing.",
                                "tool_calls": [
                                    {
                                        "id": "call_ds1",
                                        "type": "function",
                                        "function": {
                                            "name": "read_document",
                                            "arguments": '{"path": "1099S.pdf"}',
                                        },
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                },
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "All done."},
                    }
                ],
                "usage": {"prompt_tokens": 80, "completion_tokens": 10},
            },
        )

    saved = set(openai_mod._NO_REPLAY_REASONING_MODELS)
    try:
        openai_mod._NO_REPLAY_REASONING_MODELS.clear()
        adapter = _mock_adapter("deepseek-reasoner", handler)
        tools = [
            {
                "name": "read_document",
                "description": "Read a file",
                "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}},
            }
        ]
        r1 = await adapter.complete(
            system="You are helpful.",
            messages=[LLMMessage(role="user", content="Read 1099S.pdf")],
            tools=tools,
        )
        assert r1.thinking == "Check 1099S.pdf before summarizing."
        assert r1.raw_blocks == [
            {
                "type": "openai_reasoning_content",
                "reasoning_content": "Check 1099S.pdf before summarizing.",
            }
        ]
        r2 = await adapter.complete(
            system="You are helpful.",
            messages=[
                LLMMessage(role="user", content="Read 1099S.pdf"),
                LLMMessage(
                    role="assistant",
                    content="",
                    tool_calls=r1.tool_calls,
                    raw_blocks=r1.raw_blocks,
                ),
                LLMMessage(
                    role="tool",
                    tool_call_id="call_ds1",
                    name="read_document",
                    content="Proceeds: $425,000",
                ),
            ],
            tools=tools,
        )
        assert r2.text == "All done."
        asst_wire = [m for m in seen_bodies[1]["messages"] if m.get("role") == "assistant"][0]
        assert asst_wire["reasoning_content"] == "Check 1099S.pdf before summarizing."
    finally:
        openai_mod._NO_REPLAY_REASONING_MODELS.clear()
        openai_mod._NO_REPLAY_REASONING_MODELS.update(saved)


@pytest.mark.asyncio
async def test_deepseek_complete_400_strips_reasoning_content_and_memoizes():
    """If an OpenAI-compatible gateway rejects `reasoning_content` with HTTP 400,
    complete() strips it, retries cleanly, and memoizes the rejection."""
    seen_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        asst = [m for m in body["messages"] if m.get("role") == "assistant"][0]
        if "reasoning_content" in asst:
            return httpx.Response(
                400,
                json={"error": {"message": "Unknown field: reasoning_content"}},
            )
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Recovered."},
                    }
                ],
                "usage": {"prompt_tokens": 40, "completion_tokens": 5},
            },
        )

    saved = set(openai_mod._NO_REPLAY_REASONING_MODELS)
    try:
        openai_mod._NO_REPLAY_REASONING_MODELS.clear()
        adapter = _mock_adapter("deepseek/deepseek-r1", handler, base_url="https://proxy.example/v1")
        msgs = [
            LLMMessage(role="user", content="Go"),
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
                raw_blocks=[
                    {"type": "openai_reasoning_content", "reasoning_content": "Step 1"}
                ],
            ),
            LLMMessage(role="tool", tool_call_id="c1", name="read_file", content="hi"),
        ]
        r1 = await adapter.complete(system="sys", messages=msgs, tools=[])
        assert r1.text == "Recovered."
        assert len(seen_bodies) == 2
        assert "reasoning_content" in seen_bodies[0]["messages"][2]
        assert "reasoning_content" not in seen_bodies[1]["messages"][2]
        assert (adapter._endpoint, "deepseek/deepseek-r1") in openai_mod._NO_REPLAY_REASONING_MODELS

        # Second call skips sending reasoning_content upfront (1 request only).
        r2 = await adapter.complete(system="sys", messages=msgs, tools=[])
        assert r2.text == "Recovered."
        assert len(seen_bodies) == 3
        assert "reasoning_content" not in seen_bodies[2]["messages"][2]
    finally:
        openai_mod._NO_REPLAY_REASONING_MODELS.clear()
        openai_mod._NO_REPLAY_REASONING_MODELS.update(saved)


@pytest.mark.asyncio
async def test_deepseek_stream_replays_reasoning_content_and_recovers_from_400():
    """stream() captures DeepSeek `reasoning_content` into `raw_blocks`, replays
    it on the follow-up round, and strips + memoizes cleanly on HTTP 400."""
    seen_bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen_bodies.append(body)
        if len(seen_bodies) == 1:
            sse = (
                'data: {"choices":[{"delta":{"reasoning_content":"Think first.","tool_calls":[{"index":0,"id":"s1","type":"function","function":{"name":"read_file","arguments":"{\\"path\\":\\"a.txt\\"}"}}]}}]}\n\n'
                'data: {"choices":[{"delta":{},"finish_reason":"tool_calls"}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        asst = [m for m in body["messages"] if m.get("role") == "assistant"][0]
        if "reasoning_content" in asst:
            return httpx.Response(
                400,
                json={"error": {"message": "Extra inputs are not permitted: reasoning_content"}},
            )
        sse = (
            'data: {"choices":[{"delta":{"content":"Stream ok."}}]}\n\n'
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})

    saved = set(openai_mod._NO_REPLAY_REASONING_MODELS)
    try:
        openai_mod._NO_REPLAY_REASONING_MODELS.clear()
        adapter = _mock_adapter("deepseek-v3.2", handler)
        final1 = None
        async for frame in adapter.stream(
            system="sys",
            messages=[LLMMessage(role="user", content="read a.txt")],
            tools=[],
        ):
            if frame.get("type") == "final":
                final1 = frame["response"]
        assert final1 is not None
        assert final1.raw_blocks == [
            {"type": "openai_reasoning_content", "reasoning_content": "Think first."}
        ]

        final2 = None
        async for frame in adapter.stream(
            system="sys",
            messages=[
                LLMMessage(role="user", content="read a.txt"),
                LLMMessage(
                    role="assistant",
                    content="",
                    tool_calls=final1.tool_calls,
                    raw_blocks=final1.raw_blocks,
                ),
                LLMMessage(role="tool", tool_call_id="s1", name="read_file", content="ok"),
            ],
            tools=[],
        ):
            if frame.get("type") == "final":
                final2 = frame["response"]
        assert final2 is not None and final2.text == "Stream ok."
        assert len(seen_bodies) == 3
        assert seen_bodies[1]["messages"][2]["reasoning_content"] == "Think first."
        assert "reasoning_content" not in seen_bodies[2]["messages"][2]
        assert (adapter._endpoint, "deepseek-v3.2") in openai_mod._NO_REPLAY_REASONING_MODELS
    finally:
        openai_mod._NO_REPLAY_REASONING_MODELS.clear()
        openai_mod._NO_REPLAY_REASONING_MODELS.update(saved)


def test_non_deepseek_never_replays_and_anthropic_strips_openai_carrier():
    """Non-DeepSeek OpenAI models never emit `reasoning_content`, and Anthropic
    treats `openai_reasoning_content` as a foreign carrier on model switches."""
    adapter = OpenAIAdapter(model="gpt-4o", api_key="k")
    msg = LLMMessage(
        role="assistant",
        content="",
        tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "a.txt"})],
        raw_blocks=[{"type": "openai_reasoning_content", "reasoning_content": "Private thought"}],
    )
    wire = adapter._to_openai_messages("sys", [msg], replay_reasoning=False)
    assert "reasoning_content" not in wire[1]

    parsed = adapter._parse(
        {
            "choices": [
                {
                    "finish_reason": "tool_calls",
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "reasoning_content": "Thought",
                        "tool_calls": [
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": "{}"},
                            }
                        ],
                    },
                }
            ]
        },
        model="gpt-4o",
    )
    assert parsed.raw_blocks == []
    assert "openai_reasoning_content" in anthropic_mod._FOREIGN_CARRIERS
    assert anthropic_mod._own_blocks(msg) == []


# ------------------------------------------- 4. Parallel document readers --


def test_parallel_document_readers_are_concurrent_and_mappable():
    """Document, folder, spreadsheet, PDF, and image read-only tools are allowed
    in parallel rounds and inside `tool_script.tools.map`."""
    expected_both = {
        "list_folder",
        "extract_pdf",
        "excel_read",
        "excel_profile",
        "excel_query",
        "pdf_form_fields",
        "file_outline",
        "image_info",
    }
    assert expected_both <= CT.CONCURRENT_READ_TOOLS
    assert expected_both <= TS.MAP_TOGETHER
    assert {"compare_documents", "redact_scan"} <= CT.CONCURRENT_READ_TOOLS
    assert TS.MAP_TOGETHER <= CT.CONCURRENT_READ_TOOLS | {"web_search", "web_fetch"}


# ------------------------ 5. Scratch & compaction thrashing detector/breaker --


@pytest.mark.asyncio
async def test_scratch_thrashing_warns_at_4_and_stops_at_10():
    """Replays the exact DeepSeek 1099-S rotated-scratch storm: warns once at 4
    variants and triggers the hard stop at 10 variants."""
    guard = TurnLoopGuard()
    variants = [
        ("pdf_arrange", {"output": r"C:\Users\Val\1099S_check.pdf"}),
        ("pdf_arrange", {"output": r"C:\Users\Val\1099S_r000.pdf"}),
        ("pdf_arrange", {"output": r"C:\Users\Val\1099S_r090.pdf"}),
        ("pdf_arrange", {"output": r"C:\Users\Val\1099S_r180.pdf"}),
        ("image_convert", {"output": "1099S_p1.tif"}),
        ("image_convert", {"output": "1099S_p2.tif"}),
        ("shell", {"command": "python rot.py 1099S_p1_r0.jpg 1099S_p1_r90.jpg"}),
        ("run_code", {"code": "save('1099S_p1_r180.jpg'); save('1099S_p1_r270.jpg')"}),
    ]
    warned_at: list[int] = []
    for idx, (tool, args) in enumerate(variants, 1):
        note = await guard.observe(
            tool, args, ok=True, round_index=idx, result=ToolResult(ok=True, output="ok")
        )
        if "thrashing warning" in note:
            warned_at.append(idx)
        if idx < 7:
            assert guard.thrash_stop_reason() == ""

    assert SCRATCH_WARN_VARIANTS == 4
    assert SCRATCH_STOP_VARIANTS == 10
    assert warned_at == [4], f"warning must fire once at 4th variant, got {warned_at}"
    reason = guard.thrash_stop_reason()
    assert "1099s" in reason and "10 variants" in reason


@pytest.mark.asyncio
async def test_scratch_thrashing_ignores_normal_client_files_and_single_pdf_split():
    """Normal multi-document tax folders and a single 15-page `pdf_split` must
    never trigger warnings or stops."""
    guard = TurnLoopGuard()
    normal_files = [
        "W2_2025.pdf",
        "1099_INT_Chase.pdf",
        "1099_DIV_Vanguard.pdf",
        "1098_Mortgage.pdf",
        "K1_Partnership.pdf",
        "Summary_2025.xlsx",
        "Client_Letter.docx",
        "Invoice_001.pdf",
        "Invoice_002.pdf",
        "Invoice_003.pdf",
        "Invoice_004.pdf",
        "Statement_Jan_2026.pdf",
    ]
    for i, fn in enumerate(normal_files):
        note = await guard.observe(
            "write_document",
            {"path": fn},
            ok=True,
            round_index=i,
            result=ToolResult(ok=True, output="saved", data={"path": fn}),
        )
        assert note == ""
    # A single legitimate pdf_split emitting 15 page files counts as 1 operation.
    split_note = await guard.observe(
        "pdf_split",
        {"path": "ClosingPacket.pdf"},
        ok=True,
        round_index=12,
        result=ToolResult(
            ok=True,
            output="split",
            data={"files": [f"ClosingPacket_p{n}.pdf" for n in range(1, 16)]},
        ),
    )
    assert split_note == ""
    assert guard.thrash_stop_reason() == ""


@pytest.mark.asyncio
async def test_compaction_thrashing_warns_at_3_and_stops_at_5():
    """Repeated context compactions warn once at 3 and stop plain chat at 5."""
    guard = TurnLoopGuard()
    assert COMPACTION_WARN_COUNT == 3 and COMPACTION_STOP_COUNT == 5

    guard.on_compaction()
    guard.on_compaction()
    assert (
        await guard.observe("read_document", {"path": "a.pdf"}, ok=True, round_index=1)
        == ""
    )
    assert guard.thrash_stop_reason() == ""

    guard.on_compaction()
    note3 = await guard.observe("read_document", {"path": "b.pdf"}, ok=True, round_index=2)
    assert "context warning" in note3 and "3 times" in note3
    # Warning fires only once.
    note3b = await guard.observe("read_document", {"path": "c.pdf"}, ok=True, round_index=3)
    assert note3b == ""
    assert guard.thrash_stop_reason() == ""

    guard.on_compaction()
    assert guard.thrash_stop_reason() == ""
    guard.on_compaction()
    assert "5 context compactions" in guard.thrash_stop_reason()


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    for block in raw.split("\n\n"):
        ev, data = "message", []
        for line in block.split("\n"):
            if line.startswith("event:"):
                ev = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].lstrip())
        if data:
            try:
                out.append((ev, json.loads("\n".join(data))))
            except ValueError:
                pass
    return out


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["post", "stream"])
async def test_both_chat_lanes_stop_early_on_plain_chat_thrashing(tmp_path, lane):
    """Both `run_chat_turn` and `stream_chat_turn` break out of the plain-chat
    tool loop as soon as `TurnLoopGuard` hits 10 scratch variants, and ask the
    model once with `tools=[]` and `_thrash_stop_instruction`."""
    platform = create_app(str(tmp_path / f"root_{lane}")).state.platform
    platform.permissions = PermissionEngine(
        {**platform.config.permissions, "write_file": "allow"}
    )
    body = ChatBody(
        messages=[{"role": "user", "content": "Read the tax folder"}],
        tools=["write_file"],
        approval_mode="yolo",
    )
    scratch_names = [
        "1099S_check.pdf",
        "1099S_r000.pdf",
        "1099S_r090.pdf",
        "1099S_r180.pdf",
        "1099S_p1.tif",
        "1099S_p2.tif",
        "1099S_p1_r0.jpg",
        "1099S_p1_r90.jpg",
        "1099S_p1_r180.jpg",
        "1099S_p1_r270.jpg",
    ]
    calls_seen: list[dict[str, Any]] = []

    def _next_resp(tools_arg: Any) -> LLMResponse:
        idx = len(calls_seen)
        if idx == 1:
            # Round 0: emit 10 rotated scratch writes in one round -> trips breaker.
            return LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id=f"tc_{i}",
                        name="write_file",
                        arguments={"path": fn, "content": "x"},
                    )
                    for i, fn in enumerate(scratch_names)
                ],
            )
        if not tools_arg:
            return LLMResponse(text="Summary: 1099-S was unreadable; all other files done.")
        # If the breaker failed to fire, the loop would run another tool round!
        return LLMResponse(
            text="",
            tool_calls=[
                ToolCall(
                    id="tc_should_never_run",
                    name="write_file",
                    arguments={"path": "1099S_p2_r0.jpg", "content": "x"},
                )
            ],
        )

    if lane == "stream":
        async def fake_stream(
            *, provider=None, model=None, system, messages, tools, session_id=None, task_class=None, **kw
        ):
            calls_seen.append({"messages": list(messages), "tools": list(tools or [])})
            resp = _next_resp(tools)
            if resp.text:
                yield {"type": "text", "text": resp.text}
            yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

        platform.router.stream = fake_stream
        gen = await stream_chat_turn(platform, {}, body)
        frames = _parse_sse("".join([chunk async for chunk in gen]))
        done = [d for ev, d in frames if ev == "done"]
        assert len(done) == 1
        reply_text = done[0]["reply"]
    else:
        async def fake_complete(
            *, provider=None, model=None, system, messages, tools, task_class=None, **kw
        ):
            calls_seen.append({"messages": list(messages), "tools": list(tools or [])})
            return RouteResult(_next_resp(tools), "mock", "mock")

        platform.router.complete = fake_complete
        res = await run_chat_turn(platform, {}, body)
        reply_text = res["reply"]

    # Exactly 2 LLM calls: round 0 (with tools) + final-answer nudge (tools=[]).
    assert len(calls_seen) == 2, f"{lane} lane did not break early: {len(calls_seen)} calls"
    assert calls_seen[1]["tools"] == []
    nudge_msg = str(calls_seen[1]["messages"][-1].content)
    assert "Iron Jarvis paused tool execution early" in nudge_msg
    assert "1099s" in nudge_msg
    assert "Summary: 1099-S was unreadable" in reply_text
