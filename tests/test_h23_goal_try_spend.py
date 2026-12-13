"""H-23, items 1 to 3: what a goal's try spent is on the goal however the try
ended, a member cut by a time limit fails the try, and three promises of 08-d
that no test reached.

Through the REAL goal engine, the REAL orchestrator (``create_session``,
``run_session``, ``reconcile_interrupted_sessions``), the REAL supervisor
runtime and the REAL ``delegate`` door, as ``tests/test_leap08d_goal_team.py``;
the only stand-in is the model, a scripted adapter that reports its own usage
and cost on every call.

1. A TRY INTERRUPTED BY A RESTART COSTS THE GOAL WHAT IT SPENT. Before H-23
   ``GoalEngine.rehydrate`` billed only a try whose session had COMPLETED, so
   a try the daemon died under (its session left ACTIVE, then marked FAILED
   "interrupted" by the session layer at the next start) cost the goal
   nothing, every member's run included (the 08-d validator's probe: spent
   0.750, the goal showed 0.0). And a run's dollars reach its SESSION row only
   when the run is finalized: what survives the crash is the run's own record
   (``AgentRun``, saved after every step). Now every ending, the restart
   included, bills each session of the try from the larger of its row and its
   runs' rows, once (``spent_json.last_session_id``), and the budget check
   before the next try reads it.
2. A MEMBER THE TIME LIMIT CUT FAILS THE TRY, in its own recorded words; a
   member the USER stopped still does not.
3. 08-d's promises, each red with its line broken: a member priced by its
   own model when its row has no recorded cost (D2); the Autonomy digest keeps
   each member's model (D3); with two members, the second one's failure is
   read (D4).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, AgentState, Session, SessionStatus
from iron_jarvis.eval import pricing
from iron_jarvis.goals.models import GOAL_STATES, GoalContractRecord
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall

from tests.test_leap08d_goal_team import (  # noqa: F401 — the fixtures
    BUDGET,
    LEAD_USAGE,
    MEMBER_USAGE,
    REPORT,
    _members,
    _Team,
    _tries,
    engine,
    platform,
)

pytestmark = pytest.mark.usefixtures("no_network")

#: One team try: two coordinator calls and two member calls.
TEAM_DOLLARS = 2 * LEAD_USAGE["cost_usd"] + 2 * MEMBER_USAGE["cost_usd"]
TEAM_TOKENS = 2 * 1100 + 2 * 440
#: One try of ONE agent (the Builder): its two calls.
SOLO_DOLLARS = 2 * MEMBER_USAGE["cost_usd"]
SOLO_TOKENS = 2 * 440


def _crash_mid_try(platform, goal_id: str, root_id: str) -> None:
    """Put the books where a daemon that died mid-try leaves them: the try's
    spend never reached the goal, the running marker is still up, and every
    session of the try is still ACTIVE with no usage on its ROW (a run's
    tokens and dollars reach its session row only when the run is finalized),
    while each run's own record (saved after every step) holds what it spent
    and still reads RUNNING."""
    ids = [root_id, *[m.id for m in _members(platform, root_id)]]
    with session_scope(platform.engine) as db:
        g = db.get(GoalContractRecord, goal_id)
        g.spent_json = json.dumps({"tokens": 0, "dollars": 0.0, "wallclock_s": 0.0, "iterations": 0})
        # The try never ended, so nothing after it happened either (a pause
        # at the budget, a breaker reset).
        g.state, g.breaker_json = "active", json.dumps({})
        db.add(g)
        for sid in ids:
            row = db.get(Session, sid)
            row.status, row.summary, row.finished_at = SessionStatus.ACTIVE, "", None
            row.input_tokens = row.output_tokens = 0
            row.cost_usd = 0.0
            db.add(row)
            for run in db.exec(select(AgentRun).where(AgentRun.session_id == sid)):
                run.state = AgentState.RUNNING
                db.add(run)
        db.commit()


def _restart(engine, orchestrator, goal_id: str, root_id: str) -> None:
    """The next start, in the lifespan's order: the session layer marks what
    a dead daemon left ACTIVE as FAILED ("interrupted"), then the goals
    rehydrate."""
    engine.store.set_checkpoint(goal_id, {"running_session_id": root_id})
    orchestrator.reconcile_interrupted_sessions()
    engine.rehydrate()


@pytest.mark.parametrize("who", ["team", "one agent"])
async def test_a_try_interrupted_by_a_restart_costs_the_goal_what_it_spent_once(engine, platform, orchestrator, who):
    """MUTATIONS (each red here): bill only a COMPLETED try in ``rehydrate``
    (the code before H-23: 0.0); bill the session ROWS only (0.0: what a
    crash leaves on them); drop the ``last_accounted_session`` guard (the
    second restart bills it twice)."""
    kw = {"agent_name": "team"} if who == "team" else {}
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, **kw)
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    assert bool(_members(platform, root.id)) is (who == "team")
    _crash_mid_try(platform, goal.id, root.id)

    _restart(engine, orchestrator, goal.id, root.id)
    with session_scope(platform.engine) as db:
        assert db.get(Session, root.id).status is SessionStatus.FAILED, "the session layer marked it interrupted"
    after = engine.store.get(goal.id)
    spent = after.decoded_spent()
    want_dollars, want_tokens = (TEAM_DOLLARS, TEAM_TOKENS) if who == "team" else (SOLO_DOLLARS, SOLO_TOKENS)
    assert spent["dollars"] == pytest.approx(want_dollars), spent
    assert spent["tokens"] == want_tokens, spent
    assert spent["iterations"] == 1, spent
    assert int(after.decoded_breaker().get("consecutive") or 0) == 1, "the interrupted try is one failure"
    assert "running_session_id" not in after.decoded_checkpoint()

    # A second restart that finds the marker up again (the crash landed after
    # the spend, before the marker came down) bills nothing more.
    _restart(engine, orchestrator, goal.id, root.id)
    again = engine.store.get(goal.id).decoded_spent()
    assert again["dollars"] == pytest.approx(want_dollars), again
    assert again["tokens"] == want_tokens and again["iterations"] == 1, again


async def test_the_budget_check_before_the_next_try_reads_an_interrupted_tries_spend(engine, platform, orchestrator):
    """A pay-per-use budget of $0.50 and a team try that spent $0.75 before
    the daemon died: the next try is not started, the goal pauses at its
    budget. Before H-23 the goal read $0.00 and ran again."""
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget={"max_dollars": 0.5}, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    _crash_mid_try(platform, goal.id, root.id)
    _restart(engine, orchestrator, goal.id, root.id)

    result = await engine.run_iteration(goal.id)
    assert result["ok"] is False and result.get("budget_reached") is True, result
    assert len(_tries(platform, goal.id)) == 1, "no second try was started"
    assert engine.store.get(goal.id).paused_for_budget()


def _set_state(platform, goal_id: str, state: str) -> None:
    """The goal's state written as the store keeps it, whichever door moved it
    there while its try ran (a pause, a stop, Mark done, a check)."""
    with session_scope(platform.engine) as db:
        g = db.get(GoalContractRecord, goal_id)
        g.state = state
        db.add(g)
        db.commit()


@pytest.mark.parametrize("state", GOAL_STATES)
async def test_a_restart_counts_an_interrupted_try_whatever_state_the_goal_is_in(engine, platform, orchestrator, state):
    """Review 5: ``rehydrate`` skipped every goal not active or tripped BEFORE
    it reached the billing, so a goal paused (or stopped, or marked done)
    while its try ran, then a restart, never had that try counted, and the
    next try overwrote the marker: the spend was lost for good. Every state
    the store allows (``GOAL_STATES``) is billed once, its marker comes down,
    and a second restart counts nothing more. Only a goal still meant to run
    (active, tripped) takes the breaker strike. MUTATION (red): the state
    filter back in front of the billing."""
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    _crash_mid_try(platform, goal.id, root.id)
    _set_state(platform, goal.id, state)

    _restart(engine, orchestrator, goal.id, root.id)
    after = engine.store.get(goal.id)
    spent = after.decoded_spent()
    assert spent["dollars"] == pytest.approx(TEAM_DOLLARS), (state, spent)
    assert spent["tokens"] == TEAM_TOKENS and spent["iterations"] == 1, (state, spent)
    assert "running_session_id" not in after.decoded_checkpoint(), state
    assert after.state == state, "billing moves no state"
    strikes = int(after.decoded_breaker().get("consecutive") or 0)
    assert strikes == (1 if state in ("active", "tripped") else 0), (state, after.decoded_breaker())

    _restart(engine, orchestrator, goal.id, root.id)
    again = engine.store.get(goal.id).decoded_spent()
    assert again["dollars"] == pytest.approx(TEAM_DOLLARS), (state, again)
    assert again["tokens"] == TEAM_TOKENS and again["iterations"] == 1, (state, again)


async def test_a_goal_put_back_by_undo_with_its_marker_up_counts_that_try_before_the_next(
    engine, platform, orchestrator, monkeypatch
):
    """Review 5, the same kind once more: a goal DELETED while its try ran
    has nowhere to put that try's spend (its row is gone), and the delete's
    Undo puts the row back as the snapshot had it: the books from before the
    try, the running marker up. The next try then overwrote the marker and
    the spend was lost; the budget check read too little. Now the gate before
    a try counts a marker no try of this daemon holds, once, BEFORE the
    budget check. MUTATION (red): that count cut (a second try starts)."""
    from iron_jarvis.settings import records_history as H

    monkeypatch.setattr(platform, "goal_engine", engine)
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget={"max_dollars": 0.5}, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    _crash_mid_try(platform, goal.id, root.id)
    engine.store.set_checkpoint(goal.id, {"running_session_id": root.id})
    # The delete cancels the try: every run of it ends CANCELLED.
    with session_scope(platform.engine) as db:
        for sid in [root.id, *[m.id for m in _members(platform, root.id)]]:
            row = db.get(Session, sid)
            row.status = SessionStatus.CANCELLED
            db.add(row)
        db.commit()
    snap = H.snap_goal_contract(platform, goal.id)
    assert engine.delete_goal(goal.id) is not None
    H.restore_goal_contract(platform, goal.id, snap)
    assert engine.store.get(goal.id).decoded_checkpoint().get("running_session_id") == root.id

    result = await engine.run_iteration(goal.id)
    assert result["ok"] is False and result.get("budget_reached") is True, result
    assert len(_tries(platform, goal.id)) == 1, "no second try was started"
    after = engine.store.get(goal.id)
    assert after.decoded_spent()["dollars"] == pytest.approx(TEAM_DOLLARS), after.decoded_spent()
    assert after.decoded_spent()["iterations"] == 1
    assert "running_session_id" not in after.decoded_checkpoint()
    assert int(after.decoded_breaker().get("consecutive") or 0) == 0, "a count, never a strike"

    # Asked again, nothing more is counted.
    await engine.run_iteration(goal.id)
    assert engine.store.get(goal.id).decoded_spent()["dollars"] == pytest.approx(TEAM_DOLLARS)


async def test_a_left_marker_already_counted_is_never_counted_again_at_the_gate(engine, platform):
    """The gate's count reads the same once-guard as ``rehydrate``: a try
    whose spend landed but whose marker stayed up (the checkpoint write after
    it failed) is cleared, never billed twice, and the next try runs.
    MUTATION (red): the gate's ``last_accounted_session`` guard dropped."""
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    first = await engine.run_iteration(goal.id)
    assert engine.store.get(goal.id).decoded_spent()["dollars"] == pytest.approx(TEAM_DOLLARS)
    checkpoint = engine.store.get(goal.id).decoded_checkpoint()
    engine.store.set_checkpoint(goal.id, {**checkpoint, "running_session_id": first["session_id"]})

    await engine.run_iteration(goal.id)
    assert len(_tries(platform, goal.id)) == 2, "the next try ran"
    spent = engine.store.get(goal.id).decoded_spent()
    assert spent["dollars"] == pytest.approx(2 * TEAM_DOLLARS) and spent["iterations"] == 2, spent


async def test_a_second_start_while_a_try_runs_with_its_marker_up_is_refused_and_keeps_the_claim(
    engine, platform, monkeypatch
):
    """Review 6: the gate counts a left marker only when NO try of this daemon
    holds the goal (``goal.id not in self._iterating``). A try's marker is up
    the whole time it runs, so without that condition a second start ran the
    gate, the gate's ``finally`` released the RUNNING try's claim, and a
    second try started against the same budget row (the double try 08-a round
    3 closed). Here the first try is held inside ``run_session`` after its
    marker is up: the second start is refused as already running, starts no
    session, and the first try's claim and marker stay as they were. No sleep:
    each wait ends on an event (the 60 s is a hang bound only). MUTATION
    (red): that condition dropped (a second session starts)."""
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET)
    real = engine.orch.run_session
    first_in, second_in, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    held: list[str] = []

    async def held_run(session_id, **kw):
        if not release.is_set():
            held.append(session_id)
            (second_in if first_in.is_set() else first_in).set()
            await release.wait()
        return await real(session_id, **kw)

    monkeypatch.setattr(engine.orch, "run_session", held_run)
    first = asyncio.ensure_future(engine.run_iteration(goal.id))
    tasks = [first]
    try:
        await asyncio.wait_for(first_in.wait(), 60)
        marker = engine.store.get(goal.id).decoded_checkpoint().get("running_session_id")
        assert marker and marker == held[0], "the first try's marker is up while it runs"

        second = asyncio.ensure_future(engine.run_iteration(goal.id))
        second_started = asyncio.ensure_future(second_in.wait())
        tasks += [second, second_started]
        await asyncio.wait({second, second_started}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
        assert not second_in.is_set(), f"a second try started while the first ran: sessions {held}"
        assert second.done(), "the second start answered while the first try ran"
        refused = second.result()
        assert refused.get("refused") is True, refused
        assert refused["reason"] == "an iteration is already running for this goal", refused
        assert goal.id in engine._iterating, "the running try's claim was released by the second start"
        assert len(_tries(platform, goal.id)) == 1
        assert engine.store.get(goal.id).decoded_checkpoint().get("running_session_id") == marker, (
            "the running try's marker is left as it is"
        )
    finally:
        release.set()
        for task in tasks[2:]:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert first.result().get("ok") is True, first.result()
    assert held == [marker] and len(_tries(platform, goal.id)) == 1


@pytest.mark.parametrize("who", ["team", "one agent"])
async def test_last_24h_counts_an_interrupted_try_as_the_goals_budget_does(engine, platform, orchestrator, who):
    """Review 1: Autonomy's Last 24h priced each session from its ROW only,
    so the try the daemon died under showed $0.00 there while the goal's
    budget counted every run of it. Now both read one rule
    (``objective.session_spend``: the larger of the row and its runs' own
    records). MUTATION (red): ``compose_digest`` pricing the rows alone."""
    from iron_jarvis.goals.digest import compose_digest

    kw = {"agent_name": "team"} if who == "team" else {}
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, **kw)
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    _crash_mid_try(platform, goal.id, root.id)
    _restart(engine, orchestrator, goal.id, root.id)

    want_dollars, want_tokens = (TEAM_DOLLARS, TEAM_TOKENS) if who == "team" else (SOLO_DOLLARS, SOLO_TOKENS)
    books = engine.store.get(goal.id).decoded_spent()
    (row,) = [g for g in compose_digest(platform, 24)["goals"] if g["id"] == goal.id]
    assert row["spent"]["dollars"] == pytest.approx(want_dollars) and books["dollars"] == pytest.approx(want_dollars), \
        (row["spent"], books)
    assert row["spent"]["tokens"] == want_tokens == books["tokens"], (row["spent"], books)
    assert row["spent"]["words"] == f"${want_dollars:.2f} spent", row["spent"]


async def test_every_ending_bills_the_runs_record_when_the_row_holds_less(engine, platform):
    """The other endings read the same rule: a try whose rows hold less than
    its runs' records (a cancelled member's row carries no tokens: they are
    copied onto it only on success) is billed every run's tokens."""
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    (member,) = _members(platform, root.id)
    with session_scope(platform.engine) as db:
        g = db.get(GoalContractRecord, goal.id)
        g.spent_json = json.dumps({"tokens": 0, "dollars": 0.0, "wallclock_s": 0.0, "iterations": 0})
        db.add(g)
        row = db.get(Session, member.id)
        row.status = SessionStatus.CANCELLED
        row.input_tokens = row.output_tokens = 0
        db.add(row)
        db.commit()
    with session_scope(platform.engine) as db:
        root_row = Session(**db.get(Session, root.id).model_dump())
    engine._settle_spend(engine.store.get(goal.id), root_row, 0.0)
    spent = engine.store.get(goal.id).decoded_spent()
    assert spent["tokens"] == TEAM_TOKENS and spent["dollars"] == pytest.approx(TEAM_DOLLARS), spent


# --------------------------------------------------------------------------- #
# 2. a member the time limit cut
# --------------------------------------------------------------------------- #


async def test_a_member_cut_by_the_time_limit_fails_the_try_in_its_words(engine, platform, monkeypatch):
    """``delegate`` settles a member its time limit stopped CANCELLED with
    ``TIME_LIMIT_REASON`` ("... (not by the user)"): the ledger says who
    stopped it. The try fails in that member's words and strikes the breaker.
    MUTATION (red): skip every CANCELLED member in ``_failed_member`` (the
    code before H-23)."""
    from iron_jarvis.agents.delegate_tool import TIME_LIMIT_REASON

    real_settle = engine._settle_spend

    def cut_then_settle(goal, session, elapsed):
        # The try has ended; its member's row says the limit cut it (what
        # ``_finalize_cancelled(reason=TIME_LIMIT_REASON)`` writes).
        for m in _members(platform, session.id):
            with session_scope(platform.engine) as db:
                row = db.get(Session, m.id)
                row.status, row.summary = SessionStatus.CANCELLED, TIME_LIMIT_REASON
                db.add(row)
                db.commit()
        return real_settle(goal, session, elapsed)

    monkeypatch.setattr(engine, "_settle_spend", cut_then_settle)
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    result = await engine.run_iteration(goal.id)
    assert result["ok"] is False and result["status"] == "failed", result
    assert result["reason"] == f"Builder failed: {TIME_LIMIT_REASON}", result["reason"]
    assert int(engine.store.get(goal.id).decoded_breaker().get("consecutive") or 0) == 1


async def test_who_stopped_a_member_is_read_from_its_record(engine, platform):
    """The two stops side by side on one real try's tree: the user's stop is
    not a failure, the time limit's is (and a folder note under the words
    changes nothing)."""
    from iron_jarvis.agents.delegate_tool import TIME_LIMIT_REASON

    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    (member,) = _members(platform, root.id)

    def _set(summary):
        with session_scope(platform.engine) as db:
            row = db.get(Session, member.id)
            row.status, row.summary = SessionStatus.CANCELLED, summary
            db.add(row)
            db.commit()

    _set("Stopped by you.")
    assert engine._failed_member(root.id, team=True) == ""
    _set(f"{TIME_LIMIT_REASON}\n\nThe folder was skipped.")
    assert engine._failed_member(root.id, team=True) == f"Builder failed: {TIME_LIMIT_REASON}"


# --------------------------------------------------------------------------- #
# 3. 08-d's promises no test reached
# --------------------------------------------------------------------------- #

#: A priced model the scripted runs never use: a member row "of" it with no
#: recorded cost is priced by the table, so the coordinator's model (the
#: scripted one, priced by its own reported cost) cannot stand in for it.
MEMBER_PROVIDER, MEMBER_MODEL = "openai", "gpt-4o"


def _member_of_its_own_model(platform, member_id: str) -> int:
    """Make the member a run of ``MEMBER_MODEL`` with no recorded cost (an
    older row): its row AND its run's record. Returns its tokens."""
    with session_scope(platform.engine) as db:
        row = db.get(Session, member_id)
        row.provider, row.model, row.cost_usd = MEMBER_PROVIDER, MEMBER_MODEL, 0.0
        db.add(row)
        for run in db.exec(select(AgentRun).where(AgentRun.session_id == member_id)):
            run.provider, run.model, run.cost_usd = MEMBER_PROVIDER, MEMBER_MODEL, 0.0
            db.add(run)
        db.commit()
        return int(row.input_tokens or 0) + int(row.output_tokens or 0)


async def test_d2_a_member_with_no_recorded_cost_is_priced_by_its_own_model(engine, platform):
    """MUTATION (red): price every row and run by the try's own provider and
    model (the scripted model: $0 by the table); since review 1 that rule is
    ``agents/objective._usage``, which ``_settle_spend`` reads through
    ``session_spend``."""
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    (member,) = _members(platform, root.id)
    tokens = _member_of_its_own_model(platform, member.id)
    assert tokens == 2 * 440
    own = pricing.cost_for(MEMBER_PROVIDER, MEMBER_MODEL, 2 * 400, 2 * 40)
    assert own > 0 and pricing.cost_for(root.provider or "", root.model or "", 2 * 400, 2 * 40) == 0
    with session_scope(platform.engine) as db:
        g = db.get(GoalContractRecord, goal.id)
        g.spent_json = json.dumps({"tokens": 0, "dollars": 0.0, "wallclock_s": 0.0, "iterations": 0})
        db.add(g)
        db.commit()
        root_row = Session(**db.get(Session, root.id).model_dump())
    engine._settle_spend(engine.store.get(goal.id), root_row, 0.0)
    spent = engine.store.get(goal.id).decoded_spent()
    assert spent["dollars"] == pytest.approx(2 * LEAD_USAGE["cost_usd"] + own), spent


async def test_d3_the_autonomy_digest_keeps_each_members_model(engine, platform):
    """MUTATION (red): ``goals/digest._cost_row`` dropping the member's
    provider and model (it is then priced as nothing). Since review 1 the
    digest also reads the member's runs (``session_spend``), so here only its
    ROW holds its usage, as a member of an older row would: the break of
    ``_cost_row`` cannot hide behind the runs."""
    from iron_jarvis.goals.digest import compose_digest

    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    (member,) = _members(platform, root.id)
    _member_of_its_own_model(platform, member.id)
    with session_scope(platform.engine) as db:
        for run in db.exec(select(AgentRun).where(AgentRun.session_id == member.id)):
            run.input_tokens = run.output_tokens = 0
            db.add(run)
        db.commit()
    own = pricing.cost_for(MEMBER_PROVIDER, MEMBER_MODEL, 2 * 400, 2 * 40)
    (row,) = [g for g in compose_digest(platform, 24)["goals"] if g["id"] == goal.id]
    assert row["spent"]["dollars"] == pytest.approx(2 * LEAD_USAGE["cost_usd"] + own), row["spent"]


class _TwoParts(_Team):
    """The coordinator hands TWO parts to the Builder, one after the other,
    then writes the report. The Builder finishes the first part and its
    model fails on the second."""

    async def complete(self, *, system, messages, tools, **kw):
        tool_msgs = [m for m in messages if m.role == "tool"]
        if "As the Supervisor" in system:
            if len(tool_msgs) >= 2:
                return LLMResponse(text=REPORT, finish_reason="stop", usage=dict(LEAD_USAGE))
            task = "check supplier a's price" if not tool_msgs else "check supplier b's price"
            return LLMResponse(
                tool_calls=[ToolCall(id=f"d{len(tool_msgs)}", name="delegate",
                                     arguments={"agent_type": "builder", "task": task})],
                finish_reason="tool_use", usage=dict(LEAD_USAGE),
            )
        asked = " ".join(str(getattr(m, "content", "")) for m in messages if m.role == "user")
        if "supplier b" in asked:
            raise RuntimeError("the builder's model stopped answering")
        return LLMResponse(text="noted supplier a", finish_reason="stop", usage=dict(MEMBER_USAGE))


async def test_d4_with_two_members_the_second_ones_failure_fails_the_try(engine, platform):
    """MUTATION (red): read only the first member in ``_failed_member``."""
    platform.providers.register("mock", lambda model=None: _TwoParts())
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    result = await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    members = _members(platform, root.id)
    assert [m.status for m in members] == [SessionStatus.COMPLETED, SessionStatus.FAILED], members
    assert result["ok"] is False and result["reason"].startswith("Builder failed"), result


# --------------------------------------------------------------------------- #
# H-29 (the H-23 reviewer's note): a try whose SESSION ROW is gone when its
# marker is read (deleted while the goal was gone and put back by Undo, or a
# row removed by hand) had its marker cleared and its spend never counted,
# silently. Now what the run records still hold is counted, once; when they
# hold nothing (deleting a session deletes its runs, and its members can no
# longer be found from it), the goal records plainly that the try's spend
# could not be counted, and still counts the try.
# --------------------------------------------------------------------------- #


def _drop_row_only(platform, sid: str) -> None:
    """The try's session ROW removed, its run records left where they are."""
    with session_scope(platform.engine) as db:
        db.delete(db.get(Session, sid))
        db.commit()


@pytest.mark.parametrize("door", ["restart", "the gate before the next try"])
async def test_a_try_whose_session_row_is_gone_is_counted_from_the_run_records_it_left(
    engine, platform, orchestrator, door
):
    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    assert _members(platform, root.id)
    _crash_mid_try(platform, goal.id, root.id)
    if door == "restart":
        orchestrator.reconcile_interrupted_sessions()
    _drop_row_only(platform, root.id)
    engine.store.set_checkpoint(goal.id, {"running_session_id": root.id})
    if door == "restart":
        engine.rehydrate()
    else:
        engine._count_a_left_marker(engine.store.get(goal.id))  # noqa: SLF001 — the gate's own count
    after = engine.store.get(goal.id)
    spent = after.decoded_spent()
    assert spent["dollars"] == pytest.approx(TEAM_DOLLARS), spent
    assert spent["tokens"] == TEAM_TOKENS and spent["iterations"] == 1, spent
    checkpoint = after.decoded_checkpoint()
    assert "running_session_id" not in checkpoint and "spend_not_counted" not in checkpoint, checkpoint

    # Found again (a second restart before the marker came down): nothing more.
    engine.store.set_checkpoint(goal.id, {"running_session_id": root.id})
    engine.rehydrate()
    again = engine.store.get(goal.id).decoded_spent()
    assert again["dollars"] == pytest.approx(TEAM_DOLLARS) and again["iterations"] == 1, again


async def test_a_try_deleted_with_its_runs_is_recorded_as_not_counted_never_silently(
    engine, platform, orchestrator, caplog
):
    import logging

    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    member_ids = [m.id for m in _members(platform, root.id)]
    assert member_ids
    _crash_mid_try(platform, goal.id, root.id)
    orchestrator.reconcile_interrupted_sessions()
    orchestrator.delete_session(root.id)
    with session_scope(platform.engine) as db:
        assert db.exec(select(AgentRun).where(AgentRun.session_id == root.id)).first() is None
        # H-29 review 4: the agents it handed work to keep their own rows and
        # runs (what they spent is still on record), but nothing links them
        # to the deleted try any more, so the words must not say that every
        # record of it was gone.
        kept_runs = db.exec(select(AgentRun).where(AgentRun.session_id.in_(member_ids))).all()  # type: ignore[attr-defined]
        assert kept_runs and sum(float(r.cost_usd or 0.0) for r in kept_runs) > 0, kept_runs
    engine.store.set_checkpoint(goal.id, {"running_session_id": root.id})
    with caplog.at_level(logging.WARNING):
        engine.rehydrate()
    after = engine.store.get(goal.id)
    spent = after.decoded_spent()
    assert spent["dollars"] == 0.0 and spent["tokens"] == 0, "nothing is invented"
    assert spent["iterations"] == 1, "the try still counts as a try"
    checkpoint = after.decoded_checkpoint()
    assert "running_session_id" not in checkpoint, checkpoint
    from iron_jarvis.goals.engine import SPEND_NOT_COUNTED_WORDS

    assert checkpoint.get("spend_not_counted") == SPEND_NOT_COUNTED_WORDS, checkpoint
    assert "could not be counted" in SPEND_NOT_COUNTED_WORDS
    assert "its records were gone" not in SPEND_NOT_COUNTED_WORDS, "a helper's records are still there"
    assert "handed to other agents can no longer be traced" in SPEND_NOT_COUNTED_WORDS, SPEND_NOT_COUNTED_WORDS
    assert any("could not be counted" in r.getMessage() and root.id in r.getMessage() for r in caplog.records)

    # The budget stays short by that try, so the words stay too: the next
    # try that finishes writes a new checkpoint and keeps them.
    await engine.run_iteration(goal.id)
    later = engine.store.get(goal.id)
    assert later.decoded_spent()["iterations"] == 2, later.decoded_spent()
    kept = later.decoded_checkpoint()
    assert kept.get("last_session_id") not in ("", None, root.id), kept
    assert kept.get("spend_not_counted") == SPEND_NOT_COUNTED_WORDS, kept


async def test_a_session_row_the_gate_cannot_read_is_counted_before_the_next_try_overwrites_its_marker(
    engine, platform, orchestrator, monkeypatch
):
    """H-29 review (a note, not taken): the gate's read of the try's row
    fails just then. Leaving the marker up for "a later read" would lose the
    try: the next try writes its own marker right after the gate
    (``run_iteration``), so no later read ever sees this one. The gate counts
    it from its run records instead (they are read apart from the row), once,
    and the next try runs and is counted too: two tries, both spends."""
    from iron_jarvis.goals import engine as E

    goal = await engine.create_goal(name="prices", contract_text="Keep the supplier price list current.",
                                    budget=BUDGET, agent_name="team")
    await engine.run_iteration(goal.id)
    (root,) = _tries(platform, goal.id)
    _crash_mid_try(platform, goal.id, root.id)
    orchestrator.reconcile_interrupted_sessions()
    engine.store.set_checkpoint(goal.id, {"running_session_id": root.id})

    def unreadable(_engine):  # noqa: ANN001 — the database could not be read just then
        raise RuntimeError("database is locked")

    real_gate = engine._count_a_left_marker  # noqa: SLF001
    gated: list[str] = []

    def gate_with_a_failed_row_read(goal):  # noqa: ANN001
        gated.append(goal.id)
        with monkeypatch.context() as m:
            m.setattr(E, "session_scope", unreadable)
            return real_gate(goal)

    monkeypatch.setattr(engine, "_count_a_left_marker", gate_with_a_failed_row_read)
    await engine.run_iteration(goal.id)
    assert gated == [goal.id], gated
    assert len(_tries(platform, goal.id)) == 2, "the next try ran"
    after = engine.store.get(goal.id)
    spent = after.decoded_spent()
    assert spent["dollars"] == pytest.approx(2 * TEAM_DOLLARS) and spent["tokens"] == 2 * TEAM_TOKENS, spent
    assert spent["iterations"] == 2, spent
    assert "spend_not_counted" not in after.decoded_checkpoint(), after.decoded_checkpoint()
