"""A chat reply on a local model, or on a model the user's plan covers, has NO
fixed number of tool rounds. The number is for pay-per-use models only.

The owner asked a local model to split a PDF and the reply ended: "I did not
create the PDF files. This turn ran out of tool budget before the split could
be executed." The rounds a reply may take (6 for a plain reply, 12 + 12 for
document work, 24 + 24 in the browser) only ever bounded what a reply could
SPEND, and a local model or a subscription is not billed per use. The owner's
decision: "there should be no budget for local models ... no budget if running
on a sub. The budget should be constrained to APIs only."

Both chat lanes (lock-step) ask ``chat_turn.no_round_limit`` once, at the start
of the reply:

* local or on the plan: the reply runs until the model ends it (the safety stop
  is ``MAX_TURN_ROUNDS``), is never told it used every round, and never hands
  off to an agent for want of rounds;
* pay per use, the demo model, a reading that fails, and a turn whose CALLER
  set its budget: the limits exactly as they were.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.events import EventType
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.tools.base import ToolResult
from tests.test_approvals_office_v1247 import _ANSWER, _fake_invoke_ok, _frames, _write_call

DOC = {"write_document"}
PLAIN = {"read_file"}

#: More rounds than document work ever got (12 + 12 once).
PAST_THE_OLD_LIMIT = 30


# --------------------------------------------------------------------------- #
# who has no limit
# --------------------------------------------------------------------------- #


def _d(*, default_provider="mock", default_model="m", served=None, ollama_url="http://127.0.0.1:11434"):
    """The lanes' ``d`` with just what the reading needs: a config and a
    provider manager that says which sign-in serves a keyless API name."""
    config = SimpleNamespace(
        default_provider=default_provider, default_model=default_model,
        ollama_base_url=ollama_url, custom_base_url="",
    )

    def get(_name):
        raise KeyError(_name)

    manager = SimpleNamespace(inherited_from=lambda p: (served or {}).get(p), get=get)
    return SimpleNamespace(platform=SimpleNamespace(config=config, providers=manager))


@pytest.fixture
def no_usage_credits(monkeypatch):
    monkeypatch.setattr("iron_jarvis.eval.pricing.draws_usage_credits", lambda model: False)


def test_a_local_model_has_no_limit(no_usage_credits):
    assert chat_turn.no_round_limit(_d(), "ollama", "llama3") is True


def test_a_model_on_the_users_plan_has_no_limit(no_usage_credits):
    assert chat_turn.no_round_limit(_d(), "claude-cli", "sonnet") is True
    assert chat_turn.no_round_limit(_d(), "codex-cli", "") is True
    # A keyless API name a signed-in CLI serves is the plan too.
    assert chat_turn.no_round_limit(_d(served={"anthropic": "claude-cli"}), "anthropic", "sonnet") is True


def test_the_configured_default_is_read_when_the_reply_names_no_model(no_usage_credits):
    assert chat_turn.no_round_limit(_d(default_provider="ollama", default_model="llama3"), "", "") is True
    assert chat_turn.no_round_limit(_d(default_provider="openrouter"), "", "") is False


def test_a_pay_per_use_model_keeps_its_limit(no_usage_credits, monkeypatch):
    d = _d()
    assert chat_turn.no_round_limit(d, "openrouter", "some/model") is False
    assert chat_turn.no_round_limit(d, "anthropic", "sonnet") is False  # a keyed API
    # A local server whose address is not on this network is not local.
    assert chat_turn.no_round_limit(_d(ollama_url="https://models.example.com"), "ollama", "llama3") is False
    # An Ollama cloud model runs on Ollama's servers.
    assert chat_turn.no_round_limit(d, "ollama", "big-model:cloud") is False
    # A Claude model that draws pay-as-you-go credits is pay per use.
    monkeypatch.setattr("iron_jarvis.eval.pricing.draws_usage_credits", lambda model: True)
    assert chat_turn.no_round_limit(d, "claude-cli", "sonnet") is False


def test_the_demo_model_and_a_failed_reading_keep_the_limit(no_usage_credits, monkeypatch):
    assert chat_turn.no_round_limit(_d(), "mock", "") is False
    assert chat_turn.no_round_limit(_d(default_provider="mock"), "", "") is False
    assert chat_turn.no_round_limit(SimpleNamespace(), "ollama", "llama3") is False

    def boom(*a, **kw):
        raise RuntimeError("no reading")

    monkeypatch.setattr("iron_jarvis.providers.billing.is_pay_per_use", boom)
    assert chat_turn.no_round_limit(_d(), "ollama", "llama3") is False


def test_a_callers_own_budget_is_the_callers_whatever_the_model(no_usage_credits):
    assert chat_turn.no_round_limit(_d(), "ollama", "llama3", round_budget=5) is False
    assert chat_turn._round_budget(DOC, override=5, no_limit=True) == 5


def test_no_limit_is_the_safety_stop_and_never_extended():
    assert chat_turn._round_budget(DOC, no_limit=True) == chat_turn.MAX_TURN_ROUNDS == 1000
    assert chat_turn._round_budget(PLAIN, no_limit=True) == chat_turn.MAX_TURN_ROUNDS
    # The fixed numbers are untouched.
    assert chat_turn._round_budget(DOC) == chat_turn._DOC_TOOL_ROUNDS == 12
    assert chat_turn._round_budget(PLAIN) == chat_turn._MAX_TOOL_ROUNDS == 6
    # Both lanes force the stay-in-chat with no limit, so nothing is added on top.
    assert chat_turn.more_rounds(DOC, force=True) == 0


# --------------------------------------------------------------------------- #
# the two real lanes
# --------------------------------------------------------------------------- #


def _spy_nudges(platform) -> list[dict]:
    got: list[dict] = []
    original = platform.event_bus.publish

    async def spy(type_, payload=None, *a, **kw):
        if type_ == EventType.AUTONOMY_NUDGED:
            got.append(dict(payload or {}))
        return await original(type_, payload, *a, **kw)

    platform.event_bus.publish = spy  # type: ignore[method-assign]
    return got


def _client(tmp_path, monkeypatch, *, no_limit: bool):
    """A real daemon whose reply's model reads as local / on the plan
    (``no_limit``) or as pay per use, through the ONE reading both lanes ask
    (``providers/billing.is_pay_per_use``). The reply itself is sent with the
    provider named, so the demo model's own rule does not answer for it."""
    client = TestClient(create_app(str(tmp_path)))
    asked: list[tuple[str, str]] = []

    def pays(provider, manager=None, config=None, model="", *, unsure=True):
        asked.append((provider, model))
        return not no_limit

    monkeypatch.setattr("iron_jarvis.providers.billing.is_pay_per_use", pays)
    return client, client.app.state.platform, asked


def _post_writes(platform, monkeypatch, *, answer_after: int):
    calls: list[dict] = []

    async def fake_complete(*, provider=None, model=None, system, messages, tools, task_class, **kw):
        calls.append({"tools": tools, "last": messages[-1].content})
        if tools == [] or len([c for c in calls if c["tools"]]) > answer_after:
            return RouteResult(LLMResponse(text=_ANSWER), "ollama", "llama3")
        return RouteResult(LLMResponse(text="", tool_calls=[_write_call(len(calls))]), "ollama", "llama3")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.registry, "invoke", _fake_invoke_ok())
    return calls


def test_document_work_on_a_local_model_runs_past_the_old_limit(tmp_path, monkeypatch):
    client, platform, asked = _client(tmp_path, monkeypatch, no_limit=True)
    nudges = _spy_nudges(platform)
    calls = _post_writes(platform, monkeypatch, answer_after=PAST_THE_OLD_LIMIT)
    body = client.post("/chat", json={
        "messages": [{"role": "user", "content": "split the PDF"}],
        "tools": ["write_document"], "provider": "ollama", "model": "llama3",
    }).json()
    # Every one of the 30 steps ran, and the model ended the reply itself.
    assert len([c for c in calls if c["tools"]]) == PAST_THE_OLD_LIMIT + 1
    assert all(c["last"] != chat_turn.OUT_OF_ROUNDS_INSTRUCTION for c in calls)
    assert body["reply"].startswith(_ANSWER)
    assert "I stopped after" not in body["reply"]
    assert body["escalate"] is False
    # No "one more allotment": there was no limit to extend.
    assert nudges == []
    assert ("ollama", "llama3") in asked


def test_the_same_document_work_on_a_pay_per_use_model_still_stops_at_24(tmp_path, monkeypatch):
    client, platform, _asked = _client(tmp_path, monkeypatch, no_limit=False)
    calls = _post_writes(platform, monkeypatch, answer_after=PAST_THE_OLD_LIMIT)
    body = client.post("/chat", json={
        "messages": [{"role": "user", "content": "split the PDF"}],
        "tools": ["write_document"], "provider": "ollama", "model": "llama3",
    }).json()
    assert len([c for c in calls if c["tools"]]) == 2 * chat_turn._DOC_TOOL_ROUNDS == 24
    assert [c["last"] for c in calls if c["tools"] == []] == [chat_turn.OUT_OF_ROUNDS_INSTRUCTION]
    assert body["escalate"] is False


def _post_reads(platform, monkeypatch, *, answer_after: int):
    rounds = {"n": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools, task_class, **kw):
        if rounds["n"] >= answer_after:
            return RouteResult(LLMResponse(text="Here is what I found."), "ollama", "llama3")
        rounds["n"] += 1
        return RouteResult(LLMResponse(text="", tool_calls=[
            ToolCall(id=f"r{rounds['n']}", name="read_file", arguments={"path": f"f{rounds['n']}.txt"}),
        ]), "ollama", "llama3")

    async def fake_invoke(name, args, ctx, permissions, overrides=None, *, session_allow=None, **kw):
        return ToolResult(ok=True, output="text")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.registry, "invoke", fake_invoke)
    return rounds


def test_a_plain_reply_on_a_local_model_does_not_hand_off_at_six(tmp_path, monkeypatch):
    client, platform, _asked = _client(tmp_path, monkeypatch, no_limit=True)
    rounds = _post_reads(platform, monkeypatch, answer_after=15)
    body = client.post("/chat", json={
        "messages": [{"role": "user", "content": "look around"}],
        "tools": ["read_file"], "provider": "ollama", "model": "llama3",
    }).json()
    assert rounds["n"] == 15
    assert body["escalate"] is False
    assert body["reply"].startswith("Here is what I found.")


def test_a_plain_reply_on_a_pay_per_use_model_still_hands_off_at_six(tmp_path, monkeypatch):
    client, platform, _asked = _client(tmp_path, monkeypatch, no_limit=False)
    rounds = _post_reads(platform, monkeypatch, answer_after=15)
    body = client.post("/chat", json={
        "messages": [{"role": "user", "content": "look around"}],
        "tools": ["read_file"], "provider": "ollama", "model": "llama3",
    }).json()
    assert rounds["n"] == chat_turn._MAX_TOOL_ROUNDS == 6
    assert body["escalate"] is True


def _stream_writes(platform, monkeypatch, *, answer_after: int):
    rounds = {"n": 0}
    asked: list[str] = []

    async def fake_stream(*, provider=None, model=None, system, messages, tools, task_class=None, **kw):
        if not tools or rounds["n"] >= answer_after:
            asked.append(messages[-1].content)
            yield {"type": "final", "response": LLMResponse(text=_ANSWER), "provider": "ollama", "model": "llama3"}
            return
        rounds["n"] += 1
        yield {"type": "final", "response": LLMResponse(text="", tool_calls=[_write_call(rounds["n"])]),
               "provider": "ollama", "model": "llama3"}

    async def fake_complete(**kw):
        raise AssertionError("the stream lane streams")

    monkeypatch.setattr(platform.router, "stream", fake_stream)
    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.registry, "invoke", _fake_invoke_ok())
    return rounds, asked


def test_the_stream_lane_runs_past_the_old_limit_on_a_local_model_too(tmp_path, monkeypatch):
    client, platform, asked_billing = _client(tmp_path, monkeypatch, no_limit=True)
    nudges = _spy_nudges(platform)
    rounds, asked = _stream_writes(platform, monkeypatch, answer_after=PAST_THE_OLD_LIMIT)
    r = client.post("/chat/stream", json={
        "messages": [{"role": "user", "content": "split the PDF"}],
        "tools": ["write_document"], "provider": "ollama", "model": "llama3", "turn_id": "tr-nolimit",
    })
    done = next(d for ev, d in _frames(r.text) if ev == "done")
    assert rounds["n"] == PAST_THE_OLD_LIMIT
    assert chat_turn.OUT_OF_ROUNDS_INSTRUCTION not in asked
    assert done["reply"].startswith(_ANSWER)
    assert "I stopped after" not in done["reply"]
    assert done["escalate"] is False
    assert nudges == []
    assert ("ollama", "llama3") in asked_billing


def test_the_stream_lane_keeps_the_limit_on_a_pay_per_use_model(tmp_path, monkeypatch):
    client, platform, _asked = _client(tmp_path, monkeypatch, no_limit=False)
    rounds, asked = _stream_writes(platform, monkeypatch, answer_after=PAST_THE_OLD_LIMIT)
    r = client.post("/chat/stream", json={
        "messages": [{"role": "user", "content": "split the PDF"}],
        "tools": ["write_document"], "provider": "ollama", "model": "llama3", "turn_id": "tr-limit",
    })
    done = next(d for ev, d in _frames(r.text) if ev == "done")
    assert rounds["n"] == 2 * chat_turn._DOC_TOOL_ROUNDS == 24
    assert asked == [chat_turn.OUT_OF_ROUNDS_INSTRUCTION]
    assert done["escalate"] is False


# --------------------------------------------------------------------------- #
# the safety stop: the reply ends in chat, once, with what it did
# --------------------------------------------------------------------------- #


def test_at_the_safety_stop_a_plain_reply_ends_in_chat_and_never_hands_off(tmp_path, monkeypatch):
    """A model that never stops calling tools meets the safety stop. The work
    stays in the chat (a hand-off to an agent would discard it)."""
    monkeypatch.setattr(chat_turn, "MAX_TURN_ROUNDS", 8)
    client, platform, _asked = _client(tmp_path, monkeypatch, no_limit=True)
    rounds = {"n": 0}
    last: list[str] = []

    async def fake_complete(*, provider=None, model=None, system, messages, tools, task_class, **kw):
        if tools == []:
            last.append(messages[-1].content)
            return RouteResult(LLMResponse(text="I read eight files."), "ollama", "llama3")
        rounds["n"] += 1
        return RouteResult(LLMResponse(text="", tool_calls=[
            ToolCall(id=f"r{rounds['n']}", name="read_file", arguments={"path": f"f{rounds['n']}.txt"}),
        ]), "ollama", "llama3")

    async def fake_invoke(name, args, ctx, permissions, overrides=None, *, session_allow=None, **kw):
        return ToolResult(ok=True, output="text")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.registry, "invoke", fake_invoke)
    body = client.post("/chat", json={
        "messages": [{"role": "user", "content": "look around"}],
        "tools": ["read_file"], "provider": "ollama", "model": "llama3",
    }).json()
    assert rounds["n"] == 8
    assert body["escalate"] is False
    assert last == [chat_turn.OUT_OF_ROUNDS_INSTRUCTION]
    assert body["reply"].startswith("I read eight files.")


def test_at_the_safety_stop_the_stream_lane_adds_no_second_allotment(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_turn, "MAX_TURN_ROUNDS", 8)
    client, platform, _asked = _client(tmp_path, monkeypatch, no_limit=True)
    nudges = _spy_nudges(platform)
    rounds, asked = _stream_writes(platform, monkeypatch, answer_after=10_000)
    r = client.post("/chat/stream", json={
        "messages": [{"role": "user", "content": "split the PDF"}],
        "tools": ["write_document"], "provider": "ollama", "model": "llama3", "turn_id": "tr-stop",
    })
    done = next(d for ev, d in _frames(r.text) if ev == "done")
    assert rounds["n"] == 8
    assert asked == [chat_turn.OUT_OF_ROUNDS_INSTRUCTION]
    assert done["escalate"] is False
    assert nudges == []
