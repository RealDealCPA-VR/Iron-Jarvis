"""v1.636.0: a local model's reply is no longer capped at 4,096 tokens once
its conversation is long, and a call the output limit swallowed is recovered.

Read off two real-model trials (2026-11-30 and 2026-12-01: a local model, 284
coding jobs). The model runs behind a proxy that states no context window; it
has a million tokens. The reply budget fits the ask to the window, and an
unknown window was assumed to be ``DEFAULT_WINDOW`` (32,000). So once a job's
context passed about 28,000 tokens, every reply was given 4,096 tokens (the
floor). A file write of any size ran out mid-call; the server's parser never
handed the half call back; the round came back with one sentence of text and
finish "length"; the lane read that as a long TEXT answer and the reply ended
on "Now I'll write the answer." In the benchmark's own ledger the last call of
each such job used exactly 4,096 output tokens: 29 jobs.

Two changes, both in ``providers/reply_budget.py``:

* THE ASK. An unknown window that the prompt has OUTGROWN shrinks nothing:
  the request asks the cap (``ask_for``).
* THE RECOVERY. A reply stopped at the limit that shows far fewer words than
  the tokens it used spent them on a call nobody was handed
  (``spent_unseen``): it is a cut CALL, answered with the cut-off note, and
  the turn goes on (``cut_off_round``).
"""

from __future__ import annotations

import pytest

from iron_jarvis.context.budget import DEFAULT_WINDOW
from iron_jarvis.providers import reply_budget as RB
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall

from tests.test_cut_off_recovery_v1387 import NOTE_HEAD, _body, _lane, _write, env  # noqa: F401 - a fixture

PROMISE = "I've read every module. Now writing `answer.json` with the 120 write sites I identified:"


def _swallowed(text: str = PROMISE, out: int = 4096, **kw) -> LLMResponse:
    """What the proxy sends when the limit stops the model inside a call it
    never hands back: a sentence of text, finish "length", the whole budget
    counted."""
    return LLMResponse(text=text, finish_reason="max_tokens",
                       usage={"input_tokens": 30000, "output_tokens": out}, **kw)


@pytest.fixture(autouse=True)
def _forget_learned():
    RB.forget_learned()
    yield
    RB.forget_learned()


# --------------------------------------------------------------------------- #
# the ask
# --------------------------------------------------------------------------- #


def test_an_unknown_window_the_prompt_has_outgrown_asks_the_cap():
    cap = RB.DEFAULT_REPLY_TOKENS
    # The job that failed: 30,000 tokens of context, window not stated.
    assert RB.ask_for(cap, None, 30_000) == cap
    assert RB.ask_for(cap, None, 250_000) == cap          # far past what was assumed
    assert RB.ask_for(8_192, None, 60_000) == 8_192       # a smaller stated cap is the ask


def test_an_unknown_window_with_room_is_fitted_as_before():
    cap = RB.DEFAULT_REPLY_TOKENS
    assert RB.ask_for(cap, None, 1_000) == DEFAULT_WINDOW - 1_000 - RB.prompt_slack(1_000)
    assert RB.ask_for(cap, None, 20_000) == DEFAULT_WINDOW - 20_000 - RB.prompt_slack(20_000)
    # The last prompt that still leaves the floor's worth of room, and the first that does not.
    edge = max(p for p in range(20_000, 32_000)
               if DEFAULT_WINDOW - p - RB.prompt_slack(p) >= RB.REPLY_FLOOR)
    assert RB.ask_for(cap, None, edge) == DEFAULT_WINDOW - edge - RB.prompt_slack(edge) >= RB.REPLY_FLOOR
    assert RB.ask_for(cap, None, edge + 1) == cap


def test_a_known_window_is_still_honoured_to_the_token():
    cap = RB.DEFAULT_REPLY_TOKENS
    assert RB.ask_for(cap, 32_000, 29_000) == 1_024          # the planner's floor, as before
    assert RB.ask_for(cap, 32_000, 30_000) == 1_024
    assert RB.ask_for(cap, 1_000_000, 30_000) == cap
    assert RB.ask_for(cap, 40_000, 30_000) == 40_000 - 30_000 - RB.prompt_slack(30_000)


def test_a_server_that_says_its_window_is_small_is_believed_and_the_ask_shrinks():
    """The safety net for a model whose window really is small: its refusal
    names the window, ``retry_ask`` learns it and gives a budget that fits."""
    budget = RB.ReplyBudget(provider="custom", endpoint="http://127.0.0.1:1/v1", facts=lambda p, m: {})
    asked, raw = budget.plan("m", system="s" * 4, wire=[{"role": "user", "content": "x" * 120_000}], tools=None)
    assert asked == RB.DEFAULT_REPLY_TOKENS
    detail = ("This model's maximum context length is 32768 tokens. However, you requested 62768 "
              "tokens (30000 in the messages, 32768 in the completion).")
    again = budget.retry_ask("m", detail, asked, raw)
    assert again == 32768 - 30000 - RB.SERVER_FIT_MARGIN
    assert budget.window("m") == 32768
    # The next request fits the window it was told about.
    assert budget.plan("m", system="", wire=[{"role": "user", "content": "x" * 4_000}], tools=None)[0] < 32768


# --------------------------------------------------------------------------- #
# the recovery
# --------------------------------------------------------------------------- #


def test_a_reply_that_spent_its_tokens_where_nobody_can_see_is_a_cut_call():
    names = ["write_file", "read_file"]
    assert RB.spent_unseen(_swallowed(), PROMISE)
    assert RB.cut_off_round(_swallowed(), has_tools=True, tool_names=names) == [""]
    # Its words are kept; nothing of a call is.
    assert RB.cut_off_text(_swallowed(), names) == PROMISE


@pytest.mark.parametrize("resp, why", [
    (LLMResponse(text="word " * 2000, finish_reason="max_tokens",
                 usage={"input_tokens": 9, "output_tokens": 4096}), "a long answer shows its tokens"),
    (LLMResponse(text=PROMISE, finish_reason="max_tokens",
                 usage={"input_tokens": 9, "output_tokens": 300}), "too few tokens to judge"),
    (LLMResponse(text=PROMISE, finish_reason="max_tokens"), "the server counted nothing"),
    (LLMResponse(text=PROMISE, finish_reason="stop",
                 usage={"input_tokens": 9, "output_tokens": 4096}), "it was not stopped at the limit"),
    (LLMResponse(text=PROMISE, finish_reason="max_tokens", thinking="t" * 5000,
                 usage={"input_tokens": 9, "output_tokens": 4096}), "its thinking shows where they went"),
])
def test_what_is_not_read_as_a_swallowed_call(resp, why):
    assert RB.cut_off_round(resp, has_tools=True, tool_names=["write_file"]) is None, why


def test_a_turn_with_no_tools_is_never_a_cut_call():
    assert RB.cut_off_round(_swallowed(), has_tools=False, tool_names=[]) is None


@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_a_swallowed_call_gets_the_note_and_the_reply_goes_on_to_write_the_file(env, lane):
    platform, ws, wire = env
    model = wire([
        _swallowed(),
        LLMResponse(tool_calls=_write("answer.json", "{}\n")),
        LLMResponse(text="Wrote answer.json."),
    ])
    done = await _lane(lane, platform, _body(ws, "list the audit events into answer.json"))
    notes = [str(u) for u in model.users() if str(u).startswith(NOTE_HEAD)]
    assert len(notes) == 1
    assert "before its tool call was complete" in notes[0] and "Write a large file in parts" in notes[0]
    assert (ws / "answer.json").read_text(encoding="utf-8") == "{}\n"
    assert done["truncated"] is False
    assert done["route"]["cut_off"] == {"times": 1, "recovered": True}
    assert "write_file" in done["tools_used"]


@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_without_the_reading_the_same_reply_ends_with_nothing_written(env, lane, monkeypatch):
    """The fault, shown: read as a long text answer, the reply ends on the
    model's opening words and the file is never made."""
    monkeypatch.setattr(RB, "spent_unseen", lambda response, text: False)
    platform, ws, wire = env
    wire([_swallowed(), LLMResponse(tool_calls=_write("answer.json", "{}\n")), LLMResponse(text="Wrote it.")])
    done = await _lane(lane, platform, _body(ws, "list the audit events into answer.json"))
    assert not (ws / "answer.json").exists()
    assert done["reply"].startswith(PROMISE) and done["truncated"] is True


def test_the_agent_runtime_reads_it_the_same_way():
    """Workers and agent runs ask the one rule (``cut_off_round``)."""
    import inspect

    from iron_jarvis.agents import runtime

    assert "cut_off_round" in inspect.getsource(runtime)
    assert ToolCall  # (the import the lane tests' scripts use)
