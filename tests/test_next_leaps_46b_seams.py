"""Next leaps 46-b (R3.31), the two seams the first review found missing:

* THE TEAM ROUTER'S ACCOUNT PICK (``model_team.named_account``, beside
  ``floor_refusal``): a member named directly whose piece would run the
  account the rules chose out starts on another account of the SAME group
  with room, and the hand-off's start says so; an account the user picked
  (the member's own) and the calling work's own account are never moved —
  their sentence is said, the account stays.
* THE DISPATCHER START (``assignments/dispatcher._hold_reason``): a custom
  agent's queued task that would run its account out starts on another
  account of its group (said on the row), or — with no room in the group, or
  on the agent's own account — is HELD with the sentence as its held reason,
  never struck, until the owner presses Start anyway or Wait for the reset
  (``POST /assignments/{id}/forecast``); a hold is let go when a read shows
  room, the reset time passes, or the owner presses, and not because a read
  went missing. The agent's later tasks wait behind a held one, and their
  rows say so (review). Local only work is not looked at (review). A held
  row's figure follows a newer read and its read is said as a clock time
  (review 3); a moved row's read too, and a press made while the dispatcher
  decides is never written over (review 4).

Every account is a seeded stand-in (``tests/_fakes/team_world_v1395``: the
account manager's CACHED snapshot only, recording model doubles): nothing
reads or changes a real account.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from iron_jarvis.agents import model_team as T
from iron_jarvis.assignments.store import forecast_of
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import Session, SessionStatus
from iron_jarvis.iron_proxy.pin import AccountPin
from iron_jarvis.providers import forecast as F
from tests._fakes.team_world_v1395 import iso, make_world, member

NEED_HEAD = ("This task needs about 40% of a 5-hour window (estimated from this agent's last 3 runs). "
             "Work Max has 25% left (measured 3 minutes ago)")


@pytest.fixture(autouse=True)
def _still_clock(monkeypatch):
    monkeypatch.setattr(T, "CLOCK", lambda: 10_000.0)
    F.reset()
    yield
    F.reset()


@pytest.fixture
def w(tmp_path, monkeypatch):
    return make_world(tmp_path, monkeypatch)


def _read(used: float, *, read_ago: float) -> list[dict]:
    return [{"kind": "5h", "usedPercent": used, "windowMins": 300, "resetsAt": iso(9600),
             "at": iso(-read_ago), "source": "headers"}]


def seed(w, *, groups: dict | None = None, work: float = 75.0, spare: float = 20.0,
         agent: str = "custom:claude-code", runs: int = 3) -> None:
    """The idea's first example on the team's accounts: the agent's last runs
    took 20,000 tokens each; both accounts take 2 points of the 5-hour window
    per 1,000 tokens (40% for this task); Work Max has 25% left (read 3
    minutes ago), Spare 80% (read 10 minutes ago)."""
    if groups is not None:
        w.p.config.account_groups = groups
    w.svc.states["c-work"]["windows"] = _read(work, read_ago=180)
    w.svc.states["c-spare"]["windows"] = _read(spare, read_ago=600)
    now = datetime.now(timezone.utc)
    for account in ("c-work", "c-spare"):
        for _ in range(4):
            F.fold(w.p.engine, account, "5h", 300, 2.0, now=now)
    with session_scope(w.p.engine) as db:
        for i in range(runs):
            db.add(Session(task=f"earlier {i}", agent_name=agent, provider="claude-cli", model="subscription",
                           status=SessionStatus.COMPLETED, input_tokens=19_000, output_tokens=1_000,
                           created_at=now - timedelta(days=i + 1)))
        db.commit()


WORK = {"work": ["c-work", "c-spare"]}


# --------------------------------------------------------------------------- #
# the team router's account pick
# --------------------------------------------------------------------------- #


def test_a_named_member_starts_on_another_account_of_its_group_and_says_so(w):
    rec = member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",))
    seed(w, groups=WORK)
    pick = T.named_account(w.p, rec, None, scope="s-1", coding=False)
    assert pick.refusal == ""
    assert pick.pin is not None and pick.pin.profile_id == "c-spare"
    assert pick.note == f"{NEED_HEAD}. Starting on Spare."


def test_the_named_pick_never_leaves_the_group(w):
    rec = member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",))
    seed(w, groups={"work": ["c-work"], "personal": ["c-spare"]})
    pick = T.named_account(w.p, rec, None, scope="s-1", coding=False)
    # A hand-off is not held: it starts, and the sentence says how far it gets.
    assert pick.refusal == ""
    assert pick.pin is not None and pick.pin.profile_id == "c-work"
    assert pick.note.startswith(f"{NEED_HEAD}, so it will likely run out about halfway. It resets at ")
    assert "Spare" not in pick.note


def test_a_members_own_account_and_the_callers_own_account_are_never_moved(w):
    own = member(w.p, "scout", "claude-cli", "subscription", roles=("code",), account="c-work")
    seed(w, groups=WORK, agent="custom:scout")
    pick = T.named_account(w.p, own, None, scope="s-1", coding=False)
    assert pick.refusal == ""
    assert pick.pin is not None and pick.pin.profile_id == "c-work"
    assert "so it will likely run out about halfway" in pick.note and "Spare" not in pick.note
    rec = member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",))
    seed(w, groups=WORK)
    caller = AccountPin(profile_id="c-work", ij_provider="claude-cli", title="Work Max")
    pick = T.named_account(w.p, rec, caller, scope="s-2", coding=True)
    assert pick.pin is caller
    assert "Spare" not in pick.note


def test_with_nothing_known_the_pick_is_as_before_and_nothing_is_said(w):
    rec = member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",))
    seed(w, groups=WORK, runs=2)  # fewer than 3 runs: no need known
    pick = T.named_account(w.p, rec, None, scope="s-1", coding=False)
    assert pick.pin is not None and pick.pin.profile_id == "c-work" and pick.note == ""


@pytest.mark.parametrize("door", ["delegate", "spawn_agent"])
async def test_the_hand_off_start_carries_the_sentence(w, tmp_path, monkeypatch, door):
    """The sentence rides the hand-off's started event (where the router's
    reason is said), and the piece runs on the account it names."""
    from iron_jarvis.agents import delegate_tool as DT
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.core.models import AgentType
    from iron_jarvis.tools.base import ToolContext

    seen: list[dict] = []
    real = DT.publish_delegation_started

    async def spy(platform, **kw):
        seen.append(kw)
        return await real(platform, **kw)

    monkeypatch.setattr(DT, "publish_delegation_started", spy)
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",))
    seed(w, groups=WORK)
    parent = await Orchestrator(w.p).create_session(
        "the parent's task", AgentType.SUPERVISOR, provider="google", model="gemini-3.8-flash")
    ctx = ToolContext(workspace=tmp_path, session_id=parent.id, agent_run_id="parent-run",
                      config=w.p.config, event_bus=w.p.event_bus, engine=w.p.engine)
    args = ({"agent_type": "custom:claude-code", "task": "Write it."} if door == "delegate"
            else {"agent": "claude-code", "task": "Write it."})
    res = await w.p.registry.get(door).execute(args, ctx)
    assert res.ok, res.error
    assert seen and seen[-1]["reason"] == f"{NEED_HEAD}. Starting on Spare."
    calls = [c for c in w.log if c["provider"] == "claude-cli"]
    assert calls and all(c["pin"] is not None and c["pin"].profile_id == "c-spare" for c in calls)


# --------------------------------------------------------------------------- #
# the dispatcher start
# --------------------------------------------------------------------------- #


def _dispatcher(w):
    from iron_jarvis.agents.orchestrator import Orchestrator
    from iron_jarvis.assignments.dispatcher import AssignmentDispatcher

    w.p.orchestrator = Orchestrator(w.p)
    return AssignmentDispatcher(w.p, interval_s=0.05)


def _row(w, rid: str) -> dict:
    return w.p.assignments.as_dict(w.p.assignments.get(rid))


def _head(w, rid: str) -> str:
    """:data:`NEED_HEAD` as a held row says it (review 3: its read as the
    clock time it was made, ``forecast.shown``)."""
    said = F.shown({**forecast_of(w.p.assignments.get(rid)), "words": NEED_HEAD})["words"]
    assert said != NEED_HEAD and "(measured at " in said, said
    return said


async def test_a_queued_task_starts_on_another_account_of_its_group_and_its_row_says_so(w):
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",))
    seed(w, groups=WORK)
    d = _dispatcher(w)
    rec, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    out = await d.tick()
    await d.drain()
    assert out["started"] == [rec.id], (out, w.p.assignments.get(rec.id).held_reason)
    calls = [c for c in w.log if c["task"].startswith("Write it")]
    assert calls and all(c["pin"] is not None and c["pin"].profile_id == "c-spare" for c in calls)
    kept = _row(w, rec.id)["forecast"]
    assert kept["moved"] is True and kept["to"] == "c-spare" and kept["to_name"] == "Spare"
    assert forecast_of(w.p.assignments.get(rec.id))["words"] == f"{NEED_HEAD}. Starting on Spare."
    # Review 4: the inbox row stays after the start, so it says the read as
    # a clock time, never the age written at the start.
    assert kept["words"] == f"{_head(w, rec.id)}. Starting on Spare."


async def test_a_queued_task_on_its_own_account_is_held_in_words_until_start_anyway(w):
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",), account="c-work")
    seed(w, groups=WORK)
    d = _dispatcher(w)
    rec, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    out = await d.tick()
    assert out["held"] == 1 and not out["started"], out
    row = w.p.assignments.get(rec.id)
    assert row.status == "queued" and int(row.failure_count or 0) == 0
    assert row.held_reason.startswith(f"{_head(w, rec.id)}, so it will likely run out about halfway. It resets at ")
    # Review: the row says what happens if nobody answers (it is not a wait
    # for a press: the reset passing lets it go too).
    assert row.held_reason.endswith(" unless a read then still finds it short."), row.held_reason
    assert " It starts by itself when a read shows room, or after Work Max's reset at " in row.held_reason
    kept = _row(w, rec.id)["forecast"]
    assert kept["held"] is True and kept["account"] == "c-work" and kept["resets_at"]
    # The next pass leaves it waiting, in the same words; nothing ran.
    out = await d.tick()
    assert out["held"] == 1 and w.p.assignments.get(rec.id).held_reason == row.held_reason
    assert not [c for c in w.log if c["task"].startswith("Write it")]
    # The owner's press: it starts on its own account.
    w.p.assignments.choose_forecast(rec.id, F.CHOICE_ANYWAY)
    out = await d.tick()
    await d.drain()
    assert out["started"] == [rec.id], out
    calls = [c for c in w.log if c["task"].startswith("Write it")]
    assert calls and all(c["pin"].profile_id == "c-work" for c in calls)


async def test_a_held_task_stays_held_when_its_read_goes_missing_and_wait_starts_after_the_reset(
        w, monkeypatch):
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",), account="c-work")
    seed(w, groups=WORK)
    d = _dispatcher(w)
    rec, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    await d.tick()
    held = w.p.assignments.get(rec.id).held_reason
    assert held
    # The window read is gone: nothing is known — it waits on, never starts.
    w.svc.states["c-work"]["windows"] = []
    out = await d.tick()
    assert out["held"] == 1 and not out["started"] and w.p.assignments.get(rec.id).held_reason == held
    # Wait for the reset: held until the reset time passes, then it starts.
    row = w.p.assignments.choose_forecast(rec.id, F.CHOICE_WAIT)
    reset = datetime.fromisoformat(forecast_of(row)["resets_at"].replace("Z", "+00:00"))
    out = await d.tick()
    assert out["held"] == 1, out
    waits = w.p.assignments.get(rec.id).held_reason
    assert waits.endswith(", or sooner when a read shows room."), waits
    assert " You chose Wait for the reset: it starts by itself after Work Max's reset at " in waits
    monkeypatch.setattr(F, "CLOCK", lambda: (reset + timedelta(minutes=1)).astimezone())
    out = await d.tick()
    await d.drain()
    assert out["started"] == [rec.id], (out, w.p.assignments.get(rec.id).held_reason)


async def test_a_held_task_with_no_answer_starts_by_itself_after_its_reset(w, monkeypatch):
    """Review: the row's words say it starts by itself after the reset with
    nobody's press, and it does."""
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",), account="c-work")
    seed(w, groups=WORK)
    d = _dispatcher(w)
    rec, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    out = await d.tick()
    assert out["held"] == 1 and not out["started"], out
    reset = datetime.fromisoformat(forecast_of(w.p.assignments.get(rec.id))["resets_at"].replace("Z", "+00:00"))
    monkeypatch.setattr(F, "CLOCK", lambda: (reset + timedelta(minutes=1)).astimezone())
    out = await d.tick()
    await d.drain()
    assert out["started"] == [rec.id], (out, w.p.assignments.get(rec.id).held_reason)


async def test_a_held_rows_figure_follows_a_newer_read_and_never_says_a_stale_age(w):
    """Review 3: a hold can last hours. A NEWER read that still finds the
    account short rewrites the row's figure (once per read), the user's
    answer and the hold's start kept; the held reason and the inbox row say
    the read as a clock time, never the age written when it was held."""
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",), account="c-work")
    seed(w, groups=WORK)
    d = _dispatcher(w)
    rec, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    await d.tick()
    first = forecast_of(w.p.assignments.get(rec.id))
    assert "minutes ago" not in w.p.assignments.get(rec.id).held_reason
    w.p.assignments.choose_forecast(rec.id, F.CHOICE_WAIT)
    w.svc.states["c-work"]["windows"] = _read(90.0, read_ago=60)
    out = await d.tick()
    assert out["held"] == 1 and not out["started"], out
    kept = forecast_of(w.p.assignments.get(rec.id))
    assert kept["read_at"] != first["read_at"] and kept["held_at"] == first["held_at"] and kept["choice"] == "wait"
    reason = w.p.assignments.get(rec.id).held_reason
    when = F.clock_words(datetime.fromisoformat(kept["read_at"].replace("Z", "+00:00")), F.now_local())
    said = f"Work Max has 10% left (measured at {when}), so it will likely run out about a third of the way in."
    assert said in reason, reason
    assert "25%" not in reason and " ago" not in reason, reason
    assert f"Work Max has 10% left (measured at {when})" in _row(w, rec.id)["forecast"]["words"]
    # The same read on the next pass writes nothing again.
    await d.tick()
    assert forecast_of(w.p.assignments.get(rec.id)) == kept
    assert not [c for c in w.log if c["task"].startswith("Write it")]


async def test_a_press_made_while_the_dispatcher_decides_is_never_written_over(w, monkeypatch):
    """Review 4: the dispatcher read the queue, then a NEWER read made it write
    the held words again from that copy. Start anyway, pressed in between, is
    kept: the row says it starts at the next chance, nothing runs on this
    pass, and the next pass starts it on its own account."""
    from iron_jarvis.assignments import dispatcher as D

    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",), account="c-work")
    seed(w, groups=WORK)
    d = _dispatcher(w)
    rec, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    await d.tick()
    first = forecast_of(w.p.assignments.get(rec.id))
    assert first["held"] is True and "choice" not in first
    w.svc.states["c-work"]["windows"] = _read(90.0, read_ago=60)
    real = D._forecast_plan  # noqa: SLF001

    def plan_after_a_press(platform, row, record, local_only):
        # The press lands after the pass read ``row``, before it writes.
        w.p.assignments.choose_forecast(row.id, F.CHOICE_ANYWAY)
        return real(platform, row, record, local_only)

    monkeypatch.setattr(D, "_forecast_plan", plan_after_a_press)
    out = await d.tick()
    assert out["held"] == 1 and not out["started"], out
    kept = forecast_of(w.p.assignments.get(rec.id))
    assert kept["choice"] == "anyway" and kept["held_at"] == first["held_at"], kept
    assert w.p.assignments.get(rec.id).held_reason.endswith(
        "Starts on its account at the next chance (you chose Start anyway).")
    assert not [c for c in w.log if c["task"].startswith("Write it")]
    monkeypatch.setattr(D, "_forecast_plan", real)
    out = await d.tick()
    await d.drain()
    assert out["started"] == [rec.id], out
    calls = [c for c in w.log if c["task"].startswith("Write it")]
    assert calls and all(c["pin"].profile_id == "c-work" for c in calls)


async def test_an_agents_later_tasks_wait_behind_a_held_one_and_say_so(w):
    """Review: an agent takes its queued tasks one at a time, so the task after
    a held one waits too: its row says behind which, never a silent
    "Queued"; once the held one starts, those words go."""
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",), account="c-work")
    seed(w, groups=WORK)
    d = _dispatcher(w)
    first, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    second, _ = w.p.assignments.create("custom:claude-code", "Second thing.")
    for _ in range(2):
        out = await d.tick()
        assert out["held"] == 1 and not out["started"], out
        assert w.p.assignments.get(second.id).held_reason == "Waits behind “Write it.”, which waits for its account."
    assert not [c for c in w.log if c["task"].startswith(("Write it", "Second thing"))]
    w.p.assignments.choose_forecast(first.id, F.CHOICE_ANYWAY)
    out = await d.tick()
    await d.drain()
    assert out["started"] == [first.id], out
    assert "Waits behind" not in (w.p.assignments.get(second.id).held_reason or "")


async def test_local_only_work_is_not_looked_at_and_starts_as_before(w):
    """Review: Local only work runs on no subscription account, so its look
    ahead is never asked; an agent off the team with an account of its own
    reaches the look ahead with no Local only check before it, so this is
    the guard (the control below, the same task without the mark, is held)."""
    member(w.p, "scout", "claude-cli", "subscription", roles=(), account="c-work")
    seed(w, groups=WORK, agent="custom:scout")
    d = _dispatcher(w)
    control, _ = w.p.assignments.create("custom:scout", "Plain task.")
    out = await d.tick()
    assert out["held"] == 1 and w.p.assignments.get(control.id).held_reason.startswith(_head(w, control.id)), out
    w.p.assignments.cancel(control.id)
    rec, _ = w.p.assignments.create("custom:scout", "Local task.", payload={"local_only": True})
    await d.tick()
    await d.drain()
    row = w.p.assignments.get(rec.id)
    assert _row(w, rec.id)["forecast"] == {}
    assert "This task needs about" not in (row.held_reason or "") and "Waits for" not in (row.held_reason or "")


async def test_nothing_known_starts_as_before_and_says_nothing(w):
    member(w.p, "claude-code", "claude-cli", "subscription", roles=("code",))
    seed(w, groups=WORK, runs=2)
    d = _dispatcher(w)
    rec, _ = w.p.assignments.create("custom:claude-code", "Write it.")
    out = await d.tick()
    await d.drain()
    assert out["started"] == [rec.id]
    assert _row(w, rec.id)["forecast"] == {}
    assert [c["pin"].profile_id for c in w.log if c["task"].startswith("Write it")][:1] == ["c-work"]


def test_the_presses_on_a_queued_task_through_the_route(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app
    from tests._fakes.team_world_v1395 import wire_platform

    client = TestClient(create_app(str(tmp_path)))
    world = wire_platform(client.app.state.platform, monkeypatch)
    store = world.p.assignments
    plain, _ = store.create("builder", "Nothing known.")
    r = client.post(f"/assignments/{plain.id}/forecast", json={"choice": "anyway"})
    assert r.status_code == 409 and r.json()["detail"] == "This task is not waiting for an answer about its account."
    held, _ = store.create("builder", "Held, no reset known.")
    store.set_forecast(held.id, {"words": "Work Max will likely run out.", "held": True, "account": "c-work",
                                 "account_name": "Work Max"})
    r = client.post(f"/assignments/{held.id}/forecast", json={"choice": "wait"})
    assert r.status_code == 409 and r.json()["detail"].startswith(
        "Its account's reset time is not known, so there is no reset to wait for.")
    r = client.post(f"/assignments/{held.id}/forecast", json={"choice": "later"})
    assert r.status_code == 409 and r.json()["detail"] == "Choose Start anyway or Wait for the reset."
    r = client.post(f"/assignments/{held.id}/forecast", json={"choice": "anyway"})
    assert r.status_code == 200, r.text
    assert r.json()["assignment"]["forecast"]["choice"] == "anyway"
    assert client.post("/assignments/no-such/forecast", json={"choice": "anyway"}).status_code == 404
