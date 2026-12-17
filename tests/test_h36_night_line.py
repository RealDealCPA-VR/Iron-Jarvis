"""H-36 (46-c fix): tonight's plan never puts work on an account at the 95% line.

``harness/build_accounts.TAKEOVER_MAX_PERCENT`` (decision 8 of the long-jobs
plan): no new work starts on an account at 95% used. The validator found
``plan_night`` placing a 1,000-token task on an account already at 97%, and
moving another onto a 92% account that the plan itself took to 99%, with
nothing at the start refusing either. Now:

* the plan never places or moves a task onto an account at or over the line,
  nor onto one its own estimate (what the tasks before it hold, plus the task)
  would take over it;
* right before a task starts, the night pass reads the account again; at or
  over the line it refuses: the task moves to another account of its group
  (only when the user did not pick the account) or waits for the reset, and
  its record says which and why in plain words (a note of kind "account").

The 95% line is about the account's own usage, not a step or round budget.
Every account is a seeded stand-in (a fake account manager that only hands
out its cached snapshot, a scratch database); no start reaches a real coding
tool or model: the night pass's starts are recorded.
"""

from __future__ import annotations

import asyncio

import pytest

from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_forecast as NF
from iron_jarvis.providers import forecast as F
from tests.test_next_leaps_46b_forecast import (  # noqa: F401 — the engine fixture
    NOW,
    Svc,
    engine,
    profile,
    ready,
    seed_night_tasks,
    seed_rate,
    window,
)
from tests.test_next_leaps_46c_night_plan import (  # noqa: F401 — the tonight fixture
    LOCAL,
    RESET,
    _add,
    night_platform,
    queued_task,
    tonight,
    where,
)

pytestmark = pytest.mark.usefixtures("no_network")

LINE = "no night task starts on an account at 95% used or more, or takes one past it"


def acct(aid: str, name: str, left: float, rate: "float | None" = 2.0, peak: "float | None" = None) -> N.PlanAccount:
    return N.PlanAccount(id=aid, name=name, windows=(N.PlanWindow("5h", left, rate, RESET),), peak=peak)


def ends_under_the_line(placements, accounts, tasks) -> None:
    """Every task placed on an account leaves it at or under 95% used, by
    the plan's own estimate (each window's measured room less what every
    task placed there holds)."""
    by_id = {a.id: a for a in accounts}
    need = {t.id: t.tokens for t in tasks}
    used: dict[tuple[str, str], float] = {}
    for p in placements:
        if p.place != N.PLACE_ACCOUNT:
            continue
        for w in by_id[p.account].windows:
            used[(p.account, w.kind)] = used.get((p.account, w.kind), 0.0) + need[p.task_id] / 1000.0 * w.rate
            assert w.left - used[(p.account, w.kind)] >= 5.0, (p, w, used)


# --------------------------------------------------------------------------- #
# plan_night (pure): never on an account at the line, never past it
# --------------------------------------------------------------------------- #


def test_the_validators_night_places_nothing_at_97_and_nothing_that_takes_92_to_99():
    # Account A is 97% used (3 points left); Account B 92% (8 left). t1
    # needs 2 points, t2 needs 7.
    accounts = [acct("a", "Account A", 3.0), acct("b", "Account B", 8.0)]
    tasks = [N.PlanTask(id="t1", tokens=1_000.0, home="a", group=("b",)),
             N.PlanTask(id="t2", tokens=3_500.0, home="a", group=("b",))]
    placed = N.plan_night(tasks, accounts, [])
    # t1 fits B and leaves it at 94%; t2 would take B to 101% (8 - 2 - 7):
    # it waits for A's reset, and it says the line is why.
    assert where(placed) == [("t1", N.PLACE_ACCOUNT, "b"), ("t2", N.PLACE_WAIT, "a")]
    assert placed[0].moved is True
    assert placed[1].line is True
    ends_under_the_line(placed, accounts, tasks)


def test_a_task_that_would_take_its_own_account_past_95_is_not_placed_there():
    # 92% used, the task needs 4 points: 96% after it. No group: it waits.
    placed = N.plan_night([N.PlanTask(id="t", tokens=2_000.0, home="a")], [acct("a", "Account A", 8.0)], [])
    assert where(placed) == [("t", N.PLACE_WAIT, "a")]
    assert placed[0].line is True and placed[0].known is True
    # 3 points: 95% after it, at the line and not past it: it starts there.
    placed = N.plan_night([N.PlanTask(id="t", tokens=1_500.0, home="a")], [acct("a", "Account A", 8.0)], [])
    assert where(placed) == [("t", N.PLACE_ACCOUNT, "a")] and placed[0].line is False


def test_what_the_tasks_before_it_hold_counts_toward_the_line():
    # 20 points left on A; three tasks of 6 points: 6, 12, then 18 would
    # leave 2: the third moves to B.
    accounts = [acct("a", "Account A", 20.0), acct("b", "Account B", 50.0)]
    tasks = [N.PlanTask(id=f"t{i}", tokens=3_000.0, home="a", group=("b",)) for i in (1, 2, 3)]
    placed = N.plan_night(tasks, accounts, [])
    assert where(placed) == [("t1", N.PLACE_ACCOUNT, "a"), ("t2", N.PLACE_ACCOUNT, "a"),
                             ("t3", N.PLACE_ACCOUNT, "b")]
    ends_under_the_line(placed, accounts, tasks)


def test_an_account_at_the_line_gets_no_task_even_when_nothing_else_is_known():
    # No rate learned: the plan cannot size the task, but 97% used is
    # measured: nothing starts there. A task marked "any model" goes to the
    # user's own local model; any other waits for the reset.
    accounts = [acct("a", "Account A", 3.0, rate=None)]
    tasks = [N.PlanTask(id="plain", tokens=None, home="a"),
             N.PlanTask(id="any", tokens=8_000.0, home="a", any_model=True)]
    placed = N.plan_night(tasks, accounts, [LOCAL])
    assert where(placed) == [("plain", N.PLACE_WAIT, "a"), ("any", N.PLACE_LOCAL, "qwen3-coder:30b")]
    assert placed[0].line is True and placed[0].known is False
    # A window the plan has no room for (no read time) still counts through
    # the account's measured peak.
    placed = N.plan_night([N.PlanTask(id="t", tokens=1_000.0, home="a")],
                          [N.PlanAccount(id="a", name="Account A", windows=(), peak=96.0)], [])
    assert where(placed) == [("t", N.PLACE_WAIT, "a")] and placed[0].line is True


def test_no_task_moves_onto_a_group_account_at_the_line():
    accounts = [acct("a", "Account A", 2.0), acct("b", "Account B", 4.0, rate=None),
                acct("c", "Account C", 60.0, peak=95.0)]
    placed = N.plan_night([N.PlanTask(id="t", tokens=1_000.0, home="a", group=("b", "c"))], accounts, [])
    assert where(placed) == [("t", N.PLACE_WAIT, "a")]


def test_start_anyway_and_a_picked_account_never_start_on_an_account_measured_at_the_line():
    # Start anyway overrides the estimate (the user saw it would run out),
    # never the measured line.
    over = [acct("a", "Account A", 4.0), acct("b", "Account B", 50.0)]
    placed = N.plan_night([N.PlanTask(id="go", tokens=8_000.0, home="a", group=("b",), forced=True)], over, [])
    assert where(placed) == [("go", N.PLACE_ACCOUNT, "b")]
    room = [acct("a", "Account A", 10.0)]
    placed = N.plan_night([N.PlanTask(id="go", tokens=8_000.0, home="a", forced=True)], room, [])
    assert where(placed) == [("go", N.PLACE_ACCOUNT, "a")], "the press still starts it below the line"
    placed = N.plan_night([N.PlanTask(id="mine", tokens=1_000.0, home="a", picked=True)], over, [])
    assert where(placed) == [("mine", N.PLACE_WAIT, "a")]


# --------------------------------------------------------------------------- #
# plan_tonight / decide: from the cached snapshot, said in plain words
# --------------------------------------------------------------------------- #


def snapshot(a_used: float, b_used: float, *, b_status: str = "ready"):
    b = ready(window(b_used, read_ago=10))
    b["status"] = b_status
    return ([profile("acct-a", "Account A", 0), profile("acct-b", "Account B", 1)],
            {"acct-a": ready(window(a_used)), "acct-b": b})


def test_tonight_from_the_snapshot_moves_one_and_holds_the_other_with_the_line_in_its_words(engine, tmp_path):
    t1 = queued_task(tmp_path, 1)
    t2 = queued_task(tmp_path, 2)
    seed_night_tasks(engine, [1_000] * 3, folder=t1["folder"])
    seed_night_tasks(engine, [3_500] * 3, folder=t2["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    p = night_platform(engine, Svc(*snapshot(97.0, 92.0)), {"Work": ["acct-a", "acct-b"]})
    plan = NF.plan_tonight(p, [t1, t2], (), NOW)
    assert plan is not None
    assert plan.placements["q1"].account == "acct-b" and plan.placements["q1"].moved
    assert plan.placements["q2"].place == N.PLACE_WAIT
    first, second = NF.decide(p, t1, NOW, plan), NF.decide(p, t2, NOW, plan)
    assert (first.kind, first.account) == (NF.MOVE, "acct-b")
    assert second.kind == NF.HOLD
    assert second.keep["words"] == (
        "This task needs about 7% of a 5-hour window (estimated from the last 3 night tasks in this folder). "
        f"Account A has 3% left (measured 3 minutes ago), and {LINE}. It resets at 3:40 PM.")
    assert second.keep["resets_at"]


def test_a_group_account_signed_out_or_parked_is_never_a_place_to_move_to(engine, tmp_path):
    # night_forecast.group_for's usable_now: an account of the group that
    # is not ready (here: must sign in again) gets no task, room or not.
    t = queued_task(tmp_path, 1)
    seed_night_tasks(engine, [1_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    p = night_platform(engine, Svc(*snapshot(97.0, 10.0, b_status="unauthenticated")), {"Work": ["acct-a", "acct-b"]})
    plan = NF.plan_tonight(p, [t], (), NOW)
    assert plan.placements["q1"].place == N.PLACE_WAIT
    # Ready again: it moves there.
    p = night_platform(engine, Svc(*snapshot(97.0, 10.0)), {"Work": ["acct-a", "acct-b"]})
    assert NF.plan_tonight(p, [t], (), NOW).placements["q1"].account == "acct-b"


def test_a_window_with_no_read_time_still_puts_its_account_at_the_line(engine, tmp_path):
    # The plan has no room figure for a window with no read time (every
    # number said must say how old it is), but the account's measured peak
    # counts: the task waits, and its words say only what was measured.
    t = queued_task(tmp_path, 1)
    seed_night_tasks(engine, [1_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    unread = window(97.0)
    del unread["at"]
    profiles = [profile("acct-a", "Account A", 0)]
    p = night_platform(engine, Svc(profiles, {"acct-a": ready(unread)}))
    plan = NF.plan_tonight(p, [t], (), NOW)
    assert plan.placements["q1"].place == N.PLACE_WAIT and plan.placements["q1"].line
    found = NF.decide(p, t, NOW, plan)
    assert found.kind == NF.HOLD and found.keep["words"] == f"Account A is 97% used, and {LINE}."


def test_with_no_plan_the_single_task_check_holds_at_the_line_too(engine, tmp_path):
    # 46-b's single-task check (no plan made): 92% used and a 7-point task
    # fits the window's room but would take it to 99%: held, not started.
    t = queued_task(tmp_path, 1)
    seed_night_tasks(engine, [3_500] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    p = night_platform(engine, Svc(*snapshot(92.0, 100.0)))
    found = NF.decide(p, t, NOW, None)
    assert found.kind == NF.HOLD and LINE in found.keep["words"]
    # The daytime look ahead (a coding session's first reply, an agent's
    # queue) is unchanged: it fits.
    assert F.assess(p, F.need(engine, F.KIND_NIGHT, t["folder"]), "acct-a", may_move=False, now=NOW)[0] == F.FITS


# --------------------------------------------------------------------------- #
# the start reads the account again and refuses
# --------------------------------------------------------------------------- #


def _changes_after_the_plan(monkeypatch, svc, account: str, used: float) -> None:
    """The night pass plans from one read; the account's next read (before
    the start) finds it at ``used`` — the window between the plan and the
    start."""
    real = NF.decide

    def decide(platform, task, now=None, plan=None):
        out = real(platform, task, now, plan)
        svc.states[account] = ready(window(used, read_ago=1))
        return out

    monkeypatch.setattr(NF, "decide", decide)


def _seed(app, tmp, **fields) -> dict:
    t = _add(app, tmp / "site", "tidy the readme", **fields)
    seed_night_tasks(app.state.platform.engine, [2_000] * 3, folder=t["folder"])
    seed_rate(app.state.platform.engine, "acct-a", 2.0)
    seed_rate(app.state.platform.engine, "acct-b", 2.0)
    return t


async def test_the_start_reads_the_account_again_and_moves_the_task_to_its_group(tonight, monkeypatch):
    app = tonight.app
    t = _seed(app, tonight.tmp)
    _changes_after_the_plan(monkeypatch, tonight.svc, "acct-a", 97.0)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [t["id"]]
    assert tonight.started == [(t["id"], NF.MOVE, "acct-b")]
    row = N.get_task(app.state.platform.engine, t["id"])
    note = [n["text"] for n in row["notes"] if n["kind"] == "account"]
    assert len(note) == 1 and note[0] == (
        f"Account A has 3% left (measured at 12:59 PM), and {LINE}. Starting on Account B."), note


@pytest.mark.parametrize("b_state", ["at the line", "signed out"])
async def test_the_start_reads_the_account_again_and_the_task_waits_for_its_reset(tonight, monkeypatch, b_state):
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp)
    if b_state == "at the line":
        tonight.svc.states["acct-b"] = ready(window(96.0, read_ago=1))
    else:  # room enough, but it must sign in again: never a place to move to
        tonight.svc.states["acct-b"] = {"status": "unauthenticated", "windows": [window(10.0, read_ago=1)]}
    _changes_after_the_plan(monkeypatch, tonight.svc, "acct-a", 97.0)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [] and tonight.started == []
    row = N.get_task(engine, t["id"])
    assert row["state"] == N.QUEUED
    assert row["forecast"]["held"] is True and row["forecast"]["account"] == "acct-a"
    assert LINE in row["forecast"]["words"] and row["forecast"]["resets_at"]
    note = [n["text"] for n in row["notes"] if n["kind"] == "account"]
    assert note == [f"It did not start: Account A has 3% left (measured at 12:59 PM), and {LINE}. "
                    "It resets at 3:40 PM."], note
    # The next pass finds it still held: it starts nothing and writes no
    # second note.
    await night_routes.night_pass(app.state.d)
    assert tonight.started == []
    assert len([n for n in N.get_task(engine, t["id"])["notes"] if n["kind"] == "account"]) == 1


async def test_an_account_the_user_picked_at_the_line_waits_and_never_moves(tonight, monkeypatch):
    app = tonight.app
    t = _seed(app, tonight.tmp, account="acct-a")
    _changes_after_the_plan(monkeypatch, tonight.svc, "acct-a", 99.0)
    await night_routes.night_pass(app.state.d)
    assert tonight.started == []
    row = N.get_task(app.state.platform.engine, t["id"])
    assert row["state"] == N.QUEUED and row["forecast"]["held"] is True


async def test_start_anyway_on_an_account_at_the_line_waits_and_its_press_is_spent(tonight, monkeypatch):
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp, account="acct-a")
    tonight.svc.states["acct-a"] = ready(window(96.0, read_ago=1))
    await night_routes.night_pass(app.state.d)  # held at the line
    assert N.get_task(engine, t["id"])["forecast"]["held"] is True
    N.choose_forecast(engine, t["id"], F.CHOICE_ANYWAY)
    await night_routes.night_pass(app.state.d)
    assert tonight.started == []
    kept = N.get_task(engine, t["id"])["forecast"]
    assert kept["held"] is True and "choice" not in kept and LINE in kept["words"]
    # Below the line again (a new read after a reset): it starts.
    tonight.svc.states["acct-a"] = ready(window(10.0, read_ago=1))
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]]


async def test_nothing_changes_below_the_line(tonight, monkeypatch):
    app = tonight.app
    t = _seed(app, tonight.tmp)
    _changes_after_the_plan(monkeypatch, tonight.svc, "acct-a", 94.0)
    await night_routes.night_pass(app.state.d)
    assert tonight.started == [(t["id"], NF.START, "")]
    assert not [n for n in N.get_task(app.state.platform.engine, t["id"])["notes"] if n["kind"] == "account"]


def test_the_line_is_build_accounts_own_95_percent():
    from iron_jarvis.harness import build_accounts as BA

    assert N.LINE_PERCENT == BA.TAKEOVER_MAX_PERCENT == 95.0
    assert asyncio.iscoroutinefunction(night_routes._start_queued)
