"""Leap 06-c review: skipping the rehearsal is the PERSON's yes, on a card.

A create tool takes ``rehearse_first: false`` and an update tool takes
``keep_without_rehearsing: true``. Either one makes a record run for real
with no rehearsal, so the model's argument alone must never do it:
``schedule_create`` runs unasked (allow), and Auto's judge (a model) could
let the ask-tier ones through. Each tool's OWN check (``spend_check`` →
``rehearse_first.keep_live_check``) asks the person on a card that says so.

Driven through the REAL stream lane (``stream_chat_turn``), the real
registry, permission engine, approvals and stores; only the model, the
judge's model call (which would say "allow") and a goal's first-try
launcher are doubles:

* the model passes the flag, Auto is on and its judge would allow, and the
  person says no: nothing runs for real; the model's next call (no flag)
  makes the new record waiting (``rehearse_next`` / ``rehearse_first``),
  and the record that waited still waits;
* under Ask first the card says "Keep it without rehearsing", and the
  person's yes makes it run for real.
"""

from __future__ import annotations

import pytest

from iron_jarvis.core.approvals import flush_interrupt_notes
from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.goals import tools as goal_tools
from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.tools import rehearse_first as RF
from iron_jarvis.tools.base import ToolContext
from tests.test_auto_approve_lanes_v14060 import (  # noqa: F401 — `env` is a fixture
    _ask_arm,
    _frames,
    _plain,
    env,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

GOAL = "keep chasing the suppliers until every quote is in"


# --------------------------------------------------------------------------- #
# The six tools: what each call is, what "runs for real" reads, and a record
# that waits for the update tools.
# --------------------------------------------------------------------------- #


def _schedule(p, name):
    return p.scheduler.get(name)


def _rule(p, name):
    hits = [r for r in p.reflex.list() if r.name == name]
    return hits[0] if hits else None


def _goal(p, words):
    hits = [g for g in p.goal_engine.store.list() if (g.contract_text or "") == words]
    return hits[0] if hits else None


def _mode(kind, row):
    return None if row is None else RF.mode_of(kind, row)


CREATE = {
    "schedule_create": (
        "schedule",
        {"name": "Morning list", "cron": "0 8 * * *", "task": "Write the list of open orders",
         "payload": {"notify": False}},
        lambda p: _mode("schedule", _schedule(p, "Morning list")),
        RF.NEXT,
    ),
    "reflex_create": (
        "rule",
        {"name": "Release notes", "source": "webhook", "match": "release-done", "action": "session",
         "task_template": "Write the release notes from {body}"},
        lambda p: _mode("rule", _rule(p, "Release notes")),
        RF.NEXT,
    ),
    "goal_start": (
        "goal",
        {"text": GOAL, "budget": 3},
        lambda p: _mode("goal", _goal(p, GOAL)),
        RF.FIRST,
    ),
}


def _ctx(p, ws) -> ToolContext:
    return ToolContext(workspace=ws, session_id="session_keep", agent_run_id="run_keep", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, turn_id="turn-keep", thread_id="")


async def _waiting(p, ws, tool: str) -> tuple[dict, callable]:
    """A record Jarvis made that waits to be kept, and the update call that
    keeps it without rehearsing. Returns ``(args, mode_now)``."""
    if tool == "schedule_update":
        p.scheduler.add_task("Nightly", "0 2 * * *", kind="task",
                             payload={"task": "List the open orders", "mode": RF.NEXT, "notify": False})
        return {"name": "Nightly", "keep_without_rehearsing": True}, (
            lambda: _mode("schedule", _schedule(p, "Nightly")))
    if tool == "reflex_update":
        rule = p.reflex.add(name="Waits", source="webhook", match="waits", action="session",
                            task_template="Write the notes", enabled=True, mode=RF.NEXT)
        return {"rule": rule.id, "keep_without_rehearsing": True}, (lambda: _mode("rule", p.reflex.get(rule.id)))
    made = await p.registry.invoke("goal_start", {"text": GOAL, "budget": 3}, _ctx(p, ws), p.permissions,
                                   session_allow=["goal_start"])
    assert made.ok, made.error
    gid = made.data["goal_id"]
    assert _mode("goal", p.goal_engine.store.get(gid)) == RF.FIRST
    return {"goal": gid, "keep_without_rehearsing": True}, (lambda: _mode("goal", p.goal_engine.store.get(gid)))


def _no_first_try(monkeypatch) -> list:
    started: list = []
    monkeypatch.setattr(goal_tools, "_launch_first_try", lambda platform, engine, gid: started.append(gid) or True)
    return started


async def _drive(p, body, decide) -> dict:
    """The stream lane, each approval card answered by ``decide(card)``."""
    approvals = chat_routes._approvals(type("D", (), {"platform": p})())
    gen = await stream_chat_turn(p, BUILTIN_PERSONAS, body)
    frames = []
    async for chunk in gen:
        for event, data in _frames([chunk]):
            frames.append((event, data))
            if event == "approval":
                assert approvals.resolve(str(data["id"]), decide(data))
    await flush_interrupt_notes()
    assert [d for e, d in frames if e == "done"], frames[-4:]
    return {"cards": [d for e, d in frames if e == "approval"]}


def _keeps_live(card) -> bool:
    return "Keep it without rehearsing" in str(card.get("cost_note") or "")


def _no_to_keeping_live(card) -> str:
    """The person says no to skipping the rehearsal, yes to anything else."""
    return "deny" if _keeps_live(card) else "once"


# --------------------------------------------------------------------------- #
# Create tools
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool", sorted(CREATE))
async def test_a_create_call_that_skips_the_rehearsal_asks_first_and_a_no_makes_it_rehearsed(
    env, monkeypatch, tool,
):
    kind, args, mode_now, waits = CREATE[tool]
    p = env.platform
    _no_first_try(monkeypatch)
    _ask_arm(monkeypatch, tool)
    _, judge = env.wire([
        [ToolCall(id="c1", name=tool, arguments={**args, "rehearse_first": False})],
        # Told no, the model makes it as the person can keep it: rehearsed.
        [ToolCall(id="c2", name=tool, arguments=dict(args))],
    ])
    out = await _drive(p, _plain(env, "auto", []), _no_to_keeping_live)
    asked = [c for c in out["cards"] if _keeps_live(c)]
    # Auto's judge would allow it, and still the person was asked, on a card
    # that says what the yes does.
    assert [c["tool"] for c in asked] == [tool], out["cards"]
    assert RF.KEEP_LIVE_NEW_WORDS in asked[0]["cost_note"], asked[0]
    # The no: it does not run for real; what was made waits to be kept.
    assert mode_now(p) == waits, mode_now(p)


@pytest.mark.parametrize("tool", sorted(CREATE))
async def test_a_create_call_that_skips_the_rehearsal_runs_for_real_on_the_persons_yes(env, monkeypatch, tool):
    kind, args, mode_now, waits = CREATE[tool]
    p = env.platform
    _no_first_try(monkeypatch)
    _ask_arm(monkeypatch, tool)
    env.wire([[ToolCall(id="c1", name=tool, arguments={**args, "rehearse_first": False})]])
    out = await _drive(p, _plain(env, "approve_for_me", []), lambda card: "once")
    assert [c["tool"] for c in out["cards"]] == [tool], out["cards"]
    assert RF.KEEP_LIVE_NEW_WORDS in out["cards"][0]["cost_note"], out["cards"][0]
    assert mode_now(p) == RF.LIVE


async def test_a_schedule_made_to_be_rehearsed_asks_only_its_ordinary_card(env, monkeypatch):
    """Control: only skipping the rehearsal adds the line. The ordinary call
    (no flag) has no check of its own; the stream lane's ask-armed create
    card (v1.434.0) is unchanged, and the schedule waits for its next time."""
    kind, args, mode_now, waits = CREATE["schedule_create"]
    p = env.platform
    assert await p.registry.get("schedule_create").spend_check(dict(args), None) is None
    _ask_arm(monkeypatch, "schedule_create")
    env.wire([[ToolCall(id="c1", name="schedule_create", arguments=dict(args))]])
    out = await _drive(p, _plain(env, "approve_for_me", []), lambda card: "once")
    assert [c["tool"] for c in out["cards"]] == ["schedule_create"]
    assert not _keeps_live(out["cards"][0]), out["cards"][0]
    assert mode_now(p) == RF.NEXT


async def test_a_run_nobody_watches_cannot_make_a_schedule_live(tmp_path):
    """The agent runtime, unattended: a schedule's own run (``schedule_create``
    is one of every agent's own tools, allowed with no card) asks for a new
    schedule with no rehearsal. Nobody is there to say yes, so it is refused
    in words and nothing is made live."""
    import asyncio

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    p.notifier.notify = lambda *a, **k: None  # type: ignore[method-assign]
    inner = {"name": "Inner", "cron": "0 9 * * *", "task": "Write the list of open orders",
             "payload": {"notify": False}, "rehearse_first": False}
    state = {"n": 0}

    async def fake_stream(*, system=None, messages=None, tools=None, **kw):
        state["n"] += 1
        if state["n"] == 1:
            from iron_jarvis.providers.adapters.base import LLMResponse

            resp = LLMResponse(text="", tool_calls=[ToolCall(id="s1", name="schedule_create", arguments=inner)])
        else:
            from iron_jarvis.providers.adapters.base import LLMResponse

            resp = LLMResponse(text="Done.")
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    p.router.stream = fake_stream
    try:
        p.scheduler.add_task("Outer", "0 8 * * *", kind="task",
                             payload={"task": "Set up a morning list for me", "notify": False})
        await asyncio.to_thread(p.scheduler._fire, "Outer")
        assert state["n"] >= 1, "the run's model was asked"
        made = p.scheduler.get("Inner")
        assert made is None or RF.mode_of("schedule", made) != RF.LIVE, made
        from sqlmodel import select

        from iron_jarvis.core.db import session_scope
        from iron_jarvis.core.models import ToolInvocation

        with session_scope(p.engine) as db:
            rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.tool == "schedule_create")))
        assert rows and all(not r.ok for r in rows), [(r.ok, r.output) for r in rows]
        assert "nobody is watching this run" in rows[-1].output, rows[-1].output
    finally:
        try:
            p.scheduler.shutdown()
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# Update tools: Keep it without rehearsing
# --------------------------------------------------------------------------- #

UPDATE = ("goal_update", "reflex_update", "schedule_update")


@pytest.mark.parametrize("tool", UPDATE)
async def test_keep_without_rehearsing_from_chat_asks_first_and_a_no_keeps_it_waiting(env, monkeypatch, tool):
    p = env.platform
    started = _no_first_try(monkeypatch)
    args, mode_now = await _waiting(p, env.ws, tool)
    before = mode_now()
    assert before != RF.LIVE
    _ask_arm(monkeypatch, tool)
    env.wire([[ToolCall(id="c1", name=tool, arguments=args)]])
    out = await _drive(p, _plain(env, "auto", []), _no_to_keeping_live)
    asked = [c for c in out["cards"] if _keeps_live(c)]
    assert [c["tool"] for c in asked] == [tool], out["cards"]
    assert RF.KEEP_LIVE_NOW_WORDS in asked[0]["cost_note"], asked[0]
    assert mode_now() == before
    assert started == []


@pytest.mark.parametrize("tool", UPDATE)
async def test_keep_without_rehearsing_from_chat_runs_for_real_on_the_persons_yes(env, monkeypatch, tool):
    p = env.platform
    _no_first_try(monkeypatch)
    args, mode_now = await _waiting(p, env.ws, tool)
    _ask_arm(monkeypatch, tool)
    env.wire([[ToolCall(id="c1", name=tool, arguments=args)]])
    out = await _drive(p, _plain(env, "approve_for_me", []), lambda card: "once")
    assert [c["tool"] for c in out["cards"]] == [tool], out["cards"]
    assert RF.KEEP_LIVE_NOW_WORDS in out["cards"][0]["cost_note"], out["cards"][0]
    assert mode_now() == RF.LIVE
