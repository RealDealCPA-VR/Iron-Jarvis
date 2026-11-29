"""A model server of the user's own says how much of the prompt it read from
its saved copy (``usage.prompt_tokens_details.cached_tokens``: vLLM, LiteLLM
and OpenAI report it there). The adapter used to drop it, so every reply on
such a server recorded "reused: not reported".

Pinned here:

* a model that costs nothing here (no price row, or a row that charges
  nothing: a server of the user's own, Ollama included) records the count,
  a reported 0 included, on the plain lane and on the streamed lane;
* a count the server did not send is never written (never a made-up 0);
* a PRICED model's usage is left exactly as it was, so no cost figure moves;
* the count is a part of the prompt, never more than it.
"""

from __future__ import annotations

import json

import pytest

from iron_jarvis.eval import pricing
from iron_jarvis.providers.adapters.base import LLMMessage
from iron_jarvis.providers.adapters.openai import OpenAIAdapter

OWN = {"provider_name": "custom", "model": "made-up-model", "base_url": "http://127.0.0.1:9/v1"}


class _Reply:
    status_code = 200

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    def json(self) -> dict:
        return self._payload


class _Server:
    """Answers every POST with one canned body."""

    def __init__(self, payload: dict) -> None:
        self._payload = payload

    async def post(self, url, *, headers=None, json=None):  # noqa: A002 - the adapter's keyword
        return _Reply(self._payload)


def _body(usage: dict | None) -> dict:
    body: dict = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}
    if usage is not None:
        body["usage"] = usage
    return body


async def _ask(usage: dict | None, *, key: str = "", **adapter) -> dict:
    made = OpenAIAdapter(api_key=key, http=_Server(_body(usage)), **adapter)
    reply = await made.complete(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
    return reply.usage


async def test_an_own_server_s_reuse_count_is_recorded():
    usage = await _ask(
        {"prompt_tokens": 5624, "completion_tokens": 8, "prompt_tokens_details": {"cached_tokens": 5623}}, **OWN
    )
    assert usage == {"input_tokens": 5624, "output_tokens": 8, "cache_read_input_tokens": 5623}


async def test_a_reported_nothing_reused_is_recorded_as_nothing_not_as_unknown():
    usage = await _ask(
        {"prompt_tokens": 400, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 0}}, **OWN
    )
    assert usage["cache_read_input_tokens"] == 0


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 400, "completion_tokens": 3},
        {"prompt_tokens": 400, "completion_tokens": 3, "prompt_tokens_details": None},
        {"prompt_tokens": 400, "completion_tokens": 3, "prompt_tokens_details": {}},
        {"prompt_tokens": 400, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": None}},
        {"prompt_tokens": 400, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": "12"}},
        {"prompt_tokens": 400, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": True}},
        {"prompt_tokens": 400, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": -4}},
        None,
    ],
    ids=["no details", "details null", "details empty", "count null", "count text", "count true", "count negative",
         "no usage at all"],
)
async def test_a_count_the_server_did_not_send_is_never_written(usage):
    assert "cache_read_input_tokens" not in await _ask(usage, **OWN)


async def test_the_count_is_never_more_than_the_prompt():
    usage = await _ask(
        {"prompt_tokens": 100, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 900}}, **OWN
    )
    assert usage["cache_read_input_tokens"] == 100


async def test_a_priced_model_s_usage_is_left_as_it_was():
    priced = next(model for (provider, model) in pricing.PRICES if provider == "openai")
    usage = await _ask(
        {"prompt_tokens": 5624, "completion_tokens": 8, "prompt_tokens_details": {"cached_tokens": 5623}},
        model=priced, key="placeholder",
    )
    assert usage == {"input_tokens": 5624, "output_tokens": 8}


async def test_a_local_model_whose_price_row_charges_nothing_records_the_count():
    assert pricing._match("ollama", "made-up-model") == {"input": 0.0, "output": 0.0}
    usage = await _ask(
        {"prompt_tokens": 800, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 640}},
        provider_name="ollama", model="made-up-model", base_url="http://127.0.0.1:9/v1",
    )
    assert usage == {"input_tokens": 800, "output_tokens": 5, "cache_read_input_tokens": 640}
    assert pricing.cost_for_usage("ollama", "made-up-model", usage) == 0.0


@pytest.mark.parametrize("provider, model", sorted(pricing.PRICES))
async def test_no_model_in_the_price_table_changes_cost_with_the_count(provider, model):
    """For EVERY row: the count is recorded only where it cannot move the cost."""
    reported = {"prompt_tokens": 5624, "completion_tokens": 8, "prompt_tokens_details": {"cached_tokens": 5623}}
    usage = await _ask(reported, provider_name=provider, model=model or "made-up-model", key="placeholder",
                       base_url="http://127.0.0.1:9/v1")
    plain = {"input_tokens": 5624, "output_tokens": 8}
    assert pricing.cost_for_usage(provider, model or "made-up-model", usage) ==         pricing.cost_for_usage(provider, model or "made-up-model", plain)
    if pricing.cost_for_usage(provider, model or "made-up-model", plain) > 0:
        assert usage == plain


def test_a_model_with_no_price_row_costs_the_same_with_and_without_the_count():
    plain = {"input_tokens": 5624, "output_tokens": 8}
    assert pricing._match("custom", "made-up-model") is None
    assert pricing.cost_for_usage("custom", "made-up-model", {**plain, "cache_read_input_tokens": 5623}) == \
        pricing.cost_for_usage("custom", "made-up-model", plain) == 0.0


class _Stream:
    """A streamed answer: the frames a server sends with ``include_usage``."""

    status_code = 200

    def __init__(self, frames: list[dict]) -> None:
        self._lines = [f"data: {json.dumps(frame)}" for frame in frames] + ["data: [DONE]"]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def aiter_lines(self):
        for line in self._lines:
            yield line

    async def aread(self) -> bytes:
        return b""


class _StreamServer:
    def __init__(self, frames: list[dict]) -> None:
        self._frames = frames

    def stream(self, method, url, *, headers=None, json=None):  # noqa: A002
        return _Stream(self._frames)


async def test_the_streamed_lane_records_the_count_too():
    frames = [
        {"choices": [{"delta": {"content": "hi"}, "finish_reason": None}]},
        {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        {"choices": [], "usage": {"prompt_tokens": 5624, "completion_tokens": 8,
                                  "prompt_tokens_details": {"cached_tokens": 5194}}},
    ]
    made = OpenAIAdapter(api_key="", http=_StreamServer(frames), **OWN)
    final = None
    async for piece in made.stream(system="", messages=[LLMMessage(role="user", content="hi")], tools=[]):
        if piece.get("type") == "final":
            final = piece["response"]
    assert final is not None
    assert final.usage == {"input_tokens": 5624, "output_tokens": 8, "cache_read_input_tokens": 5194}


class _OnePiece(_Stream):
    """A server that answers a streamed request with one plain body."""

    def __init__(self, body: dict) -> None:  # noqa: D107
        self._lines = json.dumps(body, indent=1).splitlines()


class _OnePieceServer:
    def __init__(self, body: dict) -> None:
        self._body = body

    def stream(self, method, url, *, headers=None, json=None):  # noqa: A002
        return _OnePiece(self._body)


async def test_a_streamed_request_answered_in_one_piece_records_the_count_too():
    body = _body({"prompt_tokens": 900, "completion_tokens": 4, "prompt_tokens_details": {"cached_tokens": 640}})
    made = OpenAIAdapter(api_key="", http=_OnePieceServer(body), **OWN)
    final = None
    async for piece in made.stream(system="", messages=[LLMMessage(role="user", content="hi")], tools=[]):
        if piece.get("type") == "final":
            final = piece["response"]
    assert final is not None
    assert final.usage == {"input_tokens": 900, "output_tokens": 4, "cache_read_input_tokens": 640}
