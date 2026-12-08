"""H-12 (a fix of 23-c, v1.701.0): the council's promises that no test reached.

* **Only from an attended chat.** ``council_start``'s own check
  (``CouncilStartTool.spend_check``) says ``attended_only``: a run nobody
  watches (a schedule's, a goal's) that calls it is refused IN WORDS by the
  layer that refuses (the agent runtime's ask, ``runtime._ask_human``), never
  parked for an answer, and starts nothing: no Chat › Code session, no hidden
  host, no tool session, no copy. Nothing pinned the flag: flipping it left
  every test green.
* **The usage line on the Build › Code door's card.** The start card the
  Build › Code session's menu shows (``POST /build/app/sessions/{id}/council/
  plan``) says the usage in these words.

Through the REAL app factory, the REAL agent runtime and registry, the REAL
council preparation (``harness/council.prepare``) and REAL git in a scratch
repository. Only the run's own model is scripted (it calls
``council_start``); the coding tools are the 23-a stand-ins: no test here
starts a real council, Claude Code or Codex. The approval is answered the
moment it is filed (an event-bus spy), never after a sleep.
"""

from __future__ import annotations

import asyncio
import shutil

import pytest

from iron_jarvis.core.models import AgentType
from iron_jarvis.harness import council as C
from iron_jarvis.harness import council_hosts as H
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from tests.test_build_attempts_v1397 import World, failing_script, wire_models
from tests.test_build_sessions_v1367 import asgi
from tests.test_council_build_code_v1 import codex_session, host_tools
from tests.test_council_chat_v1 import SEAT_NAMES, TASK, chat_code_sessions
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    SCRIPTS,
    SEATS,
    _isolated,
    app,
    enable,
    fake,
    repo,
    say_yes_to_the_check,
    tools,
    try_branches,
)
from tests.test_trust_posture_v1298 import _definition, _invocations

GIT = shutil.which("git")
pytestmark = [pytest.mark.skipif(GIT is None, reason="git is not installed"), pytest.mark.timeout(300)]

#: The runtime's words for a call only an attended run may ask (the tail).
NOBODY_WATCHING = ("Iron Jarvis asks the user before this every time, and nobody is watching this run to "
                   "answer, so it was not done. Ask the user to do it from chat.")


async def _world(app, monkeypatch, repo):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    return svc


def _ctx(app, session_id: str = "session_h12"):
    from pathlib import Path

    from iron_jarvis.tools.base import ToolContext

    p = app.state.platform
    return ToolContext(workspace=Path(p.config.home), session_id=session_id, agent_run_id="r-h12",
                       config=p.config, event_bus=p.event_bus, engine=p.engine)


async def test_the_councils_own_check_says_only_an_attended_run_may_ask(app, fake, repo, monkeypatch):
    await _world(app, monkeypatch, repo)
    tool = app.state.platform.registry.get("council_start")
    check = await tool.spend_check({"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}, _ctx(app))
    assert check is not None and check.ask is True and check.card, check
    assert check.once_only is True
    assert check.attended_only is True


def _run_model(app, monkeypatch, call: dict) -> dict:
    """The unattended run's own model: while ``council_start`` is armed,
    round one calls it and later rounds say "Done."; every other model call
    goes to the real router."""
    router = app.state.platform.router
    real = router.stream
    seen = {"rounds": 0}

    async def stream(**kw):
        names = [t.get("name") if isinstance(t, dict) else getattr(t, "name", "") for t in kw.get("tools") or []]
        if "council_start" not in names:
            async for frame in real(**kw):
                yield frame
            return
        i = seen["rounds"]
        seen["rounds"] += 1
        resp = (LLMResponse(text="", tool_calls=[ToolCall(id="c1", name="council_start", arguments=dict(call))])
                if i == 0 else LLMResponse(text="Done."))
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    monkeypatch.setattr(router, "stream", stream)
    return seen


def _answer_every_ask(app, decision: str) -> list[dict]:
    """A bus spy that answers each approval the moment it is filed."""
    p = app.state.platform
    asked: list[dict] = []
    real = p.event_bus.publish

    async def spy(etype, payload=None, session_id=None, **kw):
        out = await real(etype, payload, session_id=session_id, **kw)
        if str(etype) == "approval.requested":
            asked.append(dict(payload or {}))
            asyncio.get_running_loop().call_soon(p.approvals.resolve, (payload or {}).get("approval_id"), decision)
        return out

    p.event_bus.publish = spy
    return asked


@pytest.mark.parametrize("origin", ["schedule:nightly", "goal:goal_h12"])
async def test_an_unattended_run_that_asks_the_council_is_refused_in_words_and_starts_nothing(
    app, fake, repo, monkeypatch, origin,
):
    svc = await _world(app, monkeypatch, repo)
    p = app.state.platform
    orch = app.state.orchestrator
    if getattr(p, "orchestrator", None) is None:
        p.orchestrator = orch
    before = {r.id for r in chat_code_sessions(app)}
    call = {"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}
    seen = _run_model(app, monkeypatch, call)
    # Even a yes, were it asked, would not count: nobody is there to give it.
    asked = _answer_every_ask(app, "once")
    session = await orch.create_session("ask the council to fix calc.py", AgentType.BUILDER, origin=origin)
    await orch.run_session(session.id, definition=_definition("council_start"))
    assert seen["rounds"] >= 1, "the run's model never called the council"
    assert asked == [], "an unattended run parked for an answer"
    (row,) = [r for r in _invocations(p.engine, session.id) if r.tool == "council_start"]
    assert row.ok is False and row.output.endswith(NOBODY_WATCHING), row.output
    # In words: the start card's own words lead the refusal.
    assert C.TITLE in row.output or TASK in row.output, row.output
    # Nothing started: no Chat › Code session (and so no hidden host), no
    # tool session, no copy.
    assert {r.id for r in chat_code_sessions(app)} == before
    assert svc.created == []
    assert try_branches(repo) == []


async def test_the_build_code_doors_start_card_says_the_usage_in_these_words(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = host_tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    row = codex_session(app, svc, repo)
    status, card = await asgi(app, "POST", f"/build/app/sessions/{row.id}/council/plan",
                              {"task": TASK, "seats": SEATS})
    assert status == 200, card
    assert card["times"] == 3 and card.get("reviewer"), card
    # Three seats and the reviewer (23-b) the card shows: their usage, in words.
    assert card["usage_line"] == "About three times the usage of one reply, plus the reviewer's read.", \
        card.get("usage_line")
    # (it is the Build › Code door's card: its host is made, nothing started)
    assert len(H._find(app.state.platform.engine, row.id)) == 1 and svc.created == []
