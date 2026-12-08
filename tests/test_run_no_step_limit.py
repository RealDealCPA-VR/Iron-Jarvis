"""An agent run on a local model, or on a model the user's plan covers, has NO
fixed number of steps. The step settings are for pay-per-use models only.

The owner's decision, after a chat reply on a local model ended "This turn ran
out of tool budget": "there should be no budget for local models ... no budget
if running on a sub. The budget should be constrained to APIs only." Chat
replies were changed first (``tests/test_chat_no_round_limit.py``); asked
whether agent runs should follow, the owner said "Yes, lift it".

``agents/runtime``:

* ``run_has_no_step_limit(platform, session)`` asks the ONE reading the chat
  lanes ask (``providers/billing.no_fixed_budget``) about the model stamped on
  the session. True: the flat loop gets ``RUN_SAFETY_STEPS`` and never carries
  on into a second allotment; watched or not, the run works until the model
  ends it.
* A budget SET on the run (a job card, a custom agent's own, ``max_steps`` on
  the request) is the caller's number whatever the model.
* A pay-per-use model, the demo model and a reading that fails keep
  ``resolve_max_steps`` exactly as it was (``tests/test_attended_steps_v1402``
  pins those numbers on a model that reads pay per use).

Driven through the REAL ``AgentRuntime`` / ``Orchestrator``; only the model is
scripted.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from iron_jarvis.agents import runtime as R
from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.agents.runtime import AgentRuntime
from iron_jarvis.agents.types import AgentDefinition
from iron_jarvis.core.models import AgentState, AgentType
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.adapters.mock import MockLLMAdapter
from tests.test_attended_steps_v1402 import ATTENDED, UNATTENDED, _completions, _CountTool, _nudges

# --------------------------------------------------------------------------- #
# who has no limit (the real billing rule, a stub manager)
# --------------------------------------------------------------------------- #


def _platform(*, default_provider="mock", default_model="m", served=None,
              ollama_url="http://127.0.0.1:11434"):
    config = SimpleNamespace(
        default_provider=default_provider, default_model=default_model,
        ollama_base_url=ollama_url, custom_base_url="",
        max_agent_steps=12, attended_run_steps=60,
    )

    def get(_name):
        raise KeyError(_name)

    manager = SimpleNamespace(inherited_from=lambda p: (served or {}).get(p), get=get)
    return SimpleNamespace(config=config, providers=manager)


def _session(provider="ollama", model="llama3", *, origin="chat", max_steps=None):
    return SimpleNamespace(provider=provider, model=model, origin=origin, max_steps=max_steps)


@pytest.fixture
def no_usage_credits(monkeypatch):
    monkeypatch.setattr("iron_jarvis.eval.pricing.draws_usage_credits", lambda model: False)


@pytest.mark.parametrize("origin", ATTENDED + UNATTENDED)
def test_a_run_on_a_local_model_has_no_limit_watched_or_not(origin, no_usage_credits):
    p = _platform()
    s = _session(origin=origin)
    assert R.run_has_no_step_limit(p, s) is True
    assert R.run_step_budget(p, s) == R.RUN_SAFETY_STEPS == 1000


def test_the_safety_stop_is_the_one_number_every_surface_has():
    from iron_jarvis.daemon import chat_turn
    from iron_jarvis.harness import mode

    assert R.RUN_SAFETY_STEPS == chat_turn.MAX_TURN_ROUNDS == mode.BUILD_SAFETY_ROUNDS == 1000


def test_a_run_on_the_users_plan_has_no_limit(no_usage_credits):
    assert R.run_has_no_step_limit(_platform(), _session("claude-cli", "sonnet")) is True
    assert R.run_has_no_step_limit(_platform(), _session("codex-cli", "")) is True
    served = _platform(served={"anthropic": "claude-cli"})
    assert R.run_has_no_step_limit(served, _session("anthropic", "sonnet")) is True


def test_a_run_with_no_model_stamped_reads_the_configured_default(no_usage_credits):
    local = _platform(default_provider="ollama", default_model="llama3")
    assert R.run_has_no_step_limit(local, _session("", "")) is True
    assert R.run_has_no_step_limit(_platform(default_provider="openrouter"), _session("", "")) is False


@pytest.mark.parametrize("origin,want", [("chat", 60), ("schedule:nightly", 12)])
def test_a_pay_per_use_run_keeps_the_settings(origin, want, no_usage_credits, monkeypatch):
    p = _platform()
    for s in (_session("openrouter", "some/model", origin=origin),
              _session("anthropic", "sonnet", origin=origin),          # a keyed API
              _session("ollama", "big-model:cloud", origin=origin)):   # runs on Ollama's servers
        assert R.run_has_no_step_limit(p, s) is False
        assert R.run_step_budget(p, s) == want == R.resolve_max_steps(s, p.config)
    # A local server whose address is not on this network is not local.
    away = _platform(ollama_url="https://models.example.com")
    assert R.run_has_no_step_limit(away, _session(origin=origin)) is False
    # A Claude model that draws pay-as-you-go credits is pay per use.
    monkeypatch.setattr("iron_jarvis.eval.pricing.draws_usage_credits", lambda model: True)
    assert R.run_has_no_step_limit(p, _session("claude-cli", "sonnet", origin=origin)) is False


def test_the_demo_model_and_a_failed_reading_keep_the_limit(no_usage_credits, monkeypatch):
    assert R.run_has_no_step_limit(_platform(), _session("mock", "")) is False
    assert R.run_has_no_step_limit(_platform(), _session("", "")) is False  # the default is the demo model
    assert R.run_has_no_step_limit(SimpleNamespace(), _session()) is False

    def boom(*a, **kw):
        raise RuntimeError("no reading")

    monkeypatch.setattr("iron_jarvis.providers.billing.is_pay_per_use", boom)
    p = _platform()
    assert R.run_has_no_step_limit(p, _session()) is False
    assert R.run_step_budget(p, _session()) == 60


@pytest.mark.parametrize("origin", ("chat", "schedule:nightly"))
def test_a_budget_set_on_the_run_is_the_callers_whatever_the_model(origin, no_usage_credits):
    p = _platform()
    s = _session(origin=origin, max_steps=5)
    assert R.run_has_no_step_limit(p, s) is False
    assert R.run_step_budget(p, s) == 5


def test_the_planned_steps_lane_keeps_its_own_figures(no_usage_credits):
    """Its per-step figure shapes a plan for a model that holds little; it is
    not a spend limit, and it reads ``resolve_max_steps`` as before."""
    from iron_jarvis.agents import decompose as D

    p = _platform()
    s = _session()
    assert R.run_has_no_step_limit(p, s) is True
    assert D.session_step_budget(p.config, s) == 60 == R.resolve_max_steps(s, p.config)


def test_the_two_settings_say_who_they_are_for():
    from iron_jarvis.settings.schema import SETTINGS

    for key in ("max_agent_steps", "attended_run_steps"):
        words = next(d for d in SETTINGS if d.key == key).help
        assert "pay-per-use model" in words, key
        assert "On a model of your own or on your plan a run has no fixed number of steps." in words, key


# --------------------------------------------------------------------------- #
# the real runtime
# --------------------------------------------------------------------------- #


class _Worker(MockLLMAdapter):
    """A model that does one new step per call and finishes by itself after
    ``finish_after`` steps (``None``: it never stops)."""

    provider = "ownfake"
    model = "ownfake-1"

    def __init__(self, finish_after: "int | None") -> None:
        super().__init__([])
        self.finish_after = finish_after
        self.seen: list[list] = []

    async def complete(self, *, system, messages, tools):  # type: ignore[override]
        self.seen.append(list(messages))
        n = len(self.seen)
        if self.finish_after is not None and n > self.finish_after:
            return LLMResponse(text="All done: every step finished.", finish_reason="stop")
        return LLMResponse(
            tool_calls=[ToolCall(f"c{n}", "count_step", {"n": n})], finish_reason="tool_use",
        )


async def _run(platform, monkeypatch, *, origin, finish_after, max_steps=None, pays=False):
    """A real run on a registered model that reads as local / on the plan
    (``pays=False``) or as pay per use, through the one reading
    (``providers/billing.is_pay_per_use``). The settings are small, so a run
    that obeyed them would stop long before its model finished."""
    monkeypatch.setattr(
        "iron_jarvis.providers.billing.is_pay_per_use",
        lambda provider, manager=None, config=None, model="", *, unsure=True: pays,
    )
    platform.config.attended_run_steps = 12
    platform.config.max_agent_steps = 3
    tool = _CountTool()
    platform.registry.register(tool)
    model = _Worker(finish_after)
    platform.providers.register("ownfake", lambda: model)
    session = await Orchestrator(platform).create_session(
        "do the long job", AgentType.BUILDER, provider="ownfake",
        allow_tools=[tool.perm_key()], origin=origin, max_steps=max_steps,
    )
    run = await AgentRuntime(platform).run(
        session, AgentDefinition(type=AgentType.BUILDER, system_prompt="x", tools=[tool.name]),
    )
    return run, model, tool


async def test_a_watched_run_on_a_local_model_works_past_both_old_allotments(platform, monkeypatch):
    nudges = _nudges(platform)
    done = _completions(platform)
    # 12 + 12 was the most a watched run got; this job needs 40.
    run, model, tool = await _run(platform, monkeypatch, origin="chat", finish_after=40)
    assert run.state is AgentState.COMPLETED
    assert run.result == "All done: every step finished."
    assert tool.calls == list(range(1, 41))
    # It was never told its budget ran out, and nothing was "carried on".
    assert not any(
        "You used your step budget" in str(m.content or "") for m in model.seen[-1] if m.role == "user"
    )
    assert nudges == []
    assert len(done) == 1 and done[0]["ok"] is True


async def test_a_background_run_on_a_local_model_is_not_stopped_at_the_old_ceiling(platform, monkeypatch):
    # "Max steps per run" is 3 here; the job needs 10.
    run, _model, tool = await _run(platform, monkeypatch, origin="schedule:nightly", finish_after=10)
    assert run.state is AgentState.COMPLETED
    assert tool.calls == list(range(1, 11))


async def test_the_same_runs_on_a_pay_per_use_model_stop_where_they_did(platform, monkeypatch):
    nudges = _nudges(platform)
    run, _model, tool = await _run(platform, monkeypatch, origin="chat", finish_after=40, pays=True)
    assert run.state is AgentState.FAILED and run.result == R.STEP_LIMIT_RESULT
    assert tool.calls == list(range(1, 25))  # 12, carried on once, 12 more
    assert len(nudges) == 1


async def test_a_background_run_on_a_pay_per_use_model_stops_at_the_setting(platform, monkeypatch):
    run, _model, tool = await _run(
        platform, monkeypatch, origin="schedule:nightly", finish_after=10, pays=True)
    assert run.state is AgentState.FAILED and run.result == R.STEP_LIMIT_RESULT
    assert tool.calls == [1, 2, 3]


async def test_a_typed_budget_stops_a_local_run_at_that_number(platform, monkeypatch):
    nudges = _nudges(platform)
    run, _model, tool = await _run(platform, monkeypatch, origin="chat", finish_after=40, max_steps=5)
    assert run.state is AgentState.FAILED and run.result == R.STEP_LIMIT_RESULT
    assert tool.calls == [1, 2, 3, 4, 5]
    assert nudges == []


async def test_at_the_safety_stop_a_run_stops_once_with_no_second_allotment(platform, monkeypatch):
    monkeypatch.setattr(R, "RUN_SAFETY_STEPS", 7)
    nudges = _nudges(platform)
    done = _completions(platform)
    run, _model, tool = await _run(platform, monkeypatch, origin="chat", finish_after=None)
    assert run.state is AgentState.FAILED and run.result == R.STEP_LIMIT_RESULT
    assert R.stopped_at_step_limit(run.result)  # the chat offers Keep going
    assert tool.calls == list(range(1, 8))
    assert nudges == []
    assert len(done) == 1 and done[0]["ok"] is False


def test_the_coach_reads_the_runs_real_budget(platform, monkeypatch):
    """A 60-step job on a local model did not "use its whole step budget"."""
    from iron_jarvis.coach.signals import run_signals
    from iron_jarvis.core.models import Session

    monkeypatch.setattr(
        "iron_jarvis.providers.billing.is_pay_per_use",
        lambda provider, manager=None, config=None, model="", *, unsure=True: False,
    )
    own = Session(id="session_own", task="t", agent_type=AgentType.BUILDER, provider="ownfake",
                  model="ownfake-1", origin="chat")
    assert run_signals(platform, own)["max_steps"] == R.RUN_SAFETY_STEPS
    typed = Session(id="session_typed", task="t", agent_type=AgentType.BUILDER, provider="ownfake",
                    model="ownfake-1", origin="chat", max_steps=30)
    assert run_signals(platform, typed)["max_steps"] == 30
