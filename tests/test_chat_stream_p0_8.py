"""P0-8 regression tests for the stream chat lane (``daemon/routes/chat.py``):

1. ``settle_usage_writes`` is awaited BEFORE yielding the final SSE ``done``
   event (with a fallback in ``finally`` for errors/disconnects), so clients
   reading usage immediately on ``done`` always see the latest turn's numbers.
2. Stream language rewrite buffers rewrite tokens until ``_rewrite_verdict``
   approves them, so a rejected or failed rewrite never flashes on screen or
   leaves rejected text behind.
"""

from __future__ import annotations

import json

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, AgentState
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody
from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.base import LLMResponse

pytestmark = pytest.mark.usefixtures("no_network")

CHINESE = "这是一个测试句子，用来检查语言泄漏的检测器是否有效。"
CHINESE_REWRITE = "这是另一个仍然包含大量中文字符的失败重写句子，不应该出现在屏幕上。"


def _parse_frame(raw: str) -> tuple[str, dict]:
    ev, data = "", ""
    for line in raw.splitlines():
        if line.startswith("event:"):
            ev = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data = line.split(":", 1)[1].strip()
    return ev, (json.loads(data) if data else {})


def _chat_runs(platform) -> list[AgentRun]:
    with session_scope(platform.engine) as db:
        return [r for r in db.exec(select(AgentRun)) if r.session_id == "chat"]


def _enable_english_guard(platform) -> None:
    from iron_jarvis.profile.store import ProfileStore

    ProfileStore(platform.engine).save({"language": "en", "enforce_language": True})


@pytest.mark.asyncio
async def test_stream_settles_usage_writes_before_yielding_done(tmp_path, monkeypatch):
    """P0-8b: the turn's usage row is settled BEFORE `event: done` is yielded,
    so a caller reading usage the instant `done` arrives sees the row."""
    platform = build_platform(str(tmp_path))

    async def fake_stream(*, system, messages, tools, **kw):
        yield {"type": "text", "text": "All counted."}
        yield {
            "type": "final",
            "provider": "mock",
            "model": "mock",
            "response": LLMResponse(
                text="All counted.",
                tool_calls=[],
                usage={"input_tokens": 17, "output_tokens": 9},
            ),
        }

    monkeypatch.setattr(platform.router, "stream", fake_stream)

    timeline: list[str] = []
    real_settle = chat_turn.settle_usage_writes

    async def spy_settle(pending, *, turn_id=""):
        had_pending = bool(pending)
        await real_settle(pending, turn_id=turn_id)
        if had_pending:
            timeline.append("usage_settled")

    monkeypatch.setattr(chat_turn, "settle_usage_writes", spy_settle)

    body = ChatBody(messages=[ChatMessageBody(role="user", content="hello")])
    stream = await stream_chat_turn(platform, BUILTIN_PERSONAS, body)
    done_seen = False
    runs_at_done: list[AgentRun] = []
    async for chunk in stream:
        ev, _payload = _parse_frame(chunk)
        if ev == "done":
            done_seen = True
            timeline.append("done_yielded")
            # Read the DB AT THE EXACT INSTANT `done` is yielded, BEFORE
            # advancing the generator into its `finally` block.
            runs_at_done = _chat_runs(platform)
            break
    await stream.aclose()

    assert done_seen, "stream never yielded done"
    assert timeline == ["usage_settled", "done_yielded"], timeline
    assert len(runs_at_done) == 1
    assert runs_at_done[0].state == AgentState.COMPLETED
    assert runs_at_done[0].input_tokens == 17
    assert runs_at_done[0].output_tokens == 9


@pytest.mark.asyncio
async def test_stream_finally_still_settles_usage_on_error(tmp_path, monkeypatch):
    """P0-8b fallback: if the stream fails before `done`, `finally` still
    settles pending usage writes."""
    platform = build_platform(str(tmp_path))

    async def failing_stream(*, system, messages, tools, **kw):
        raise RuntimeError("boom")
        yield  # pragma: no cover

    monkeypatch.setattr(platform.router, "stream", failing_stream)

    settled_calls = 0
    real_settle = chat_turn.settle_usage_writes

    async def spy_settle(pending, *, turn_id=""):
        nonlocal settled_calls
        settled_calls += 1
        await real_settle(pending, turn_id=turn_id)

    monkeypatch.setattr(chat_turn, "settle_usage_writes", spy_settle)

    body = ChatBody(messages=[ChatMessageBody(role="user", content="hello")])
    stream = await stream_chat_turn(platform, BUILTIN_PERSONAS, body)
    frames = [_parse_frame(chunk) async for chunk in stream]
    assert any(ev == "error" for ev, _ in frames), frames
    assert settled_calls >= 1


@pytest.mark.asyncio
async def test_stream_rejected_language_rewrite_never_flashes_or_replaces_tokens(tmp_path, monkeypatch):
    """P0-8c: when `_rewrite_verdict` rejects a language rewrite (still leaks),
    NO `reset` frame and NO rejected rewrite text are emitted to the stream,
    and `done.reply` keeps the original reply with the rewrite-failed note."""
    from iron_jarvis.profile.language import rewrite_instruction

    platform = build_platform(str(tmp_path))
    _enable_english_guard(platform)

    original = f"Sure. {CHINESE}"
    rewrite_calls = 0

    async def fake_stream(*, system, messages, tools, **kw):
        nonlocal rewrite_calls
        last = messages[-1] if messages else None
        if (not tools) and getattr(last, "content", "") == rewrite_instruction("en"):
            rewrite_calls += 1
            yield {"type": "text", "text": "Bad "}
            yield {"type": "text", "text": CHINESE_REWRITE}
            yield {
                "type": "final",
                "provider": "mock",
                "model": "mock",
                "response": LLMResponse(
                    text=f"Bad {CHINESE_REWRITE}",
                    tool_calls=[],
                    usage={"input_tokens": 5, "output_tokens": 4},
                ),
            }
            return
        yield {"type": "text", "text": original}
        yield {
            "type": "final",
            "provider": "mock",
            "model": "mock",
            "response": LLMResponse(
                text=original,
                tool_calls=[],
                usage={"input_tokens": 5, "output_tokens": 4},
            ),
        }

    monkeypatch.setattr(platform.router, "stream", fake_stream)

    body = ChatBody(messages=[ChatMessageBody(role="user", content="hi there")])
    stream = await stream_chat_turn(platform, BUILTIN_PERSONAS, body)
    frames = [_parse_frame(chunk) async for chunk in stream]

    assert rewrite_calls == 1, "rewrite did not run"
    resets = [payload for ev, payload in frames if ev == "reset"]
    assert resets == [], f"rejected rewrite must not emit reset: {resets}"
    tokens = "".join(payload.get("text", "") for ev, payload in frames if ev == "token")
    assert tokens == original
    assert CHINESE_REWRITE not in tokens
    done = next(payload for ev, payload in frames if ev == "done")
    assert done["reply"].startswith(original)
    assert CHINESE_REWRITE not in done["reply"]
    assert chat_turn._rewrite_failed_note("en") in done["reply"]


@pytest.mark.asyncio
async def test_stream_failed_mid_rewrite_never_flashes_partial_tokens(tmp_path, monkeypatch):
    """P0-8c: if a language rewrite emits partial tokens and then raises an
    error mid-stream, no `reset` or partial rewrite tokens reach the client."""
    from iron_jarvis.profile.language import rewrite_instruction

    platform = build_platform(str(tmp_path))
    _enable_english_guard(platform)

    original = f"Sure. {CHINESE}"
    rewrite_calls = 0

    async def fake_stream(*, system, messages, tools, **kw):
        nonlocal rewrite_calls
        last = messages[-1] if messages else None
        if (not tools) and getattr(last, "content", "") == rewrite_instruction("en"):
            rewrite_calls += 1
            yield {"type": "text", "text": "PARTIAL_BROKEN_REWRITE"}
            raise RuntimeError("rewrite stream dropped")
        yield {"type": "text", "text": original}
        yield {
            "type": "final",
            "provider": "mock",
            "model": "mock",
            "response": LLMResponse(
                text=original,
                tool_calls=[],
                usage={"input_tokens": 5, "output_tokens": 4},
            ),
        }

    monkeypatch.setattr(platform.router, "stream", fake_stream)

    body = ChatBody(messages=[ChatMessageBody(role="user", content="hi there")])
    stream = await stream_chat_turn(platform, BUILTIN_PERSONAS, body)
    frames = [_parse_frame(chunk) async for chunk in stream]

    assert rewrite_calls == 1, "rewrite did not run"
    assert [ev for ev, _ in frames if ev == "reset"] == []
    tokens = "".join(payload.get("text", "") for ev, payload in frames if ev == "token")
    assert tokens == original
    assert "PARTIAL_BROKEN_REWRITE" not in tokens
    done = next(payload for ev, payload in frames if ev == "done")
    assert done["reply"].startswith(original)
    assert chat_turn._rewrite_failed_note("en") in done["reply"]
