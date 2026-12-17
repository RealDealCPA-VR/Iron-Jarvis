"""Next leaps 46-c (R5.39): the night planned across your accounts and local models.

The phase's own test (``docs/next-leaps/10-your-computers-and-models-as-
one.md``, 46-c): placements from fixed numbers; a picked model is never
changed; the plan is made again after a task ends. Plus the settled choices:
D-46.1 (a task with no account of its own may move to another account of its
group, said on the first line) and D-46.2 (only a task marked "any model" is
placed on a local model, never a task given a model), and the brief's rules:
never a paired computer's model by itself, never a model off this network,
every number measured or estimated, an edit made while the pass starts other
tasks is never started over.

Every account here is a seeded stand-in (a fake account manager that only
hands out its cached snapshot, a scratch database); no start reaches a real
coding tool or model: the night pass's starts are recorded.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_forecast as NF
from iron_jarvis.providers import forecast as F
from tests.test_build_git_v1375 import make_repo
from tests.test_build_sessions_v1367 import asgi
from tests.test_next_leaps_46b_forecast import (  # noqa: F401 — the engine fixture
    NOW,
    Svc,
    at,
    engine,
    platform,
    profile,
    ready,
    seed_night_tasks,
    seed_rate,
    window,
)

pytestmark = pytest.mark.usefixtures("no_network")

RESET = NOW + timedelta(minutes=160)  # 3:40 PM at the injected clock
LOCAL = N.PlanModel(provider="ollama", model="qwen3-coder:30b",
                    name="the local model qwen3-coder:30b on this PC")
EXAMPLE = ("3 tasks on Account A, 2 on Account B, 1 on the local model qwen3-coder:30b on this PC, "
           "1 waits for Account A's reset at 3:40 PM.")


def accounts(a_left: float = 55.0, b_left: float = 40.0, rate: "float | None" = 2.0):
    """Account A and Account B, one 5-hour window each (2 points of it per
    1,000 tokens): a task of 8,000 tokens needs 16 points."""
    return [
        N.PlanAccount(id="acct-a", name="Account A", windows=(N.PlanWindow("5h", a_left, rate, RESET),)),
        N.PlanAccount(id="acct-b", name="Account B", windows=(N.PlanWindow("5h", b_left, rate, RESET),)),
    ]


def plain(tid: str, **extra) -> N.PlanTask:
    fields = {"tokens": 8_000.0, "home": "acct-a", "group": ("acct-b",)}
    fields.update(extra)
    return N.PlanTask(id=tid, **fields)


def seven() -> list[N.PlanTask]:
    return [plain(f"t{i}") for i in range(1, 6)] + [plain("t6", any_model=True), plain("t7")]


def where(placements) -> list[tuple[str, str, str]]:
    return [(p.task_id, p.place, p.account if p.place != N.PLACE_LOCAL else p.model.model) for p in placements]


# --------------------------------------------------------------------------- #
# plan_night: placements from fixed numbers
# --------------------------------------------------------------------------- #


def test_seven_tasks_on_two_accounts_and_one_local_model_are_placed_as_the_example_says():
    placed = N.plan_night(seven(), accounts(), [LOCAL])
    assert where(placed) == [
        ("t1", N.PLACE_ACCOUNT, "acct-a"), ("t2", N.PLACE_ACCOUNT, "acct-a"), ("t3", N.PLACE_ACCOUNT, "acct-a"),
        ("t4", N.PLACE_ACCOUNT, "acct-b"), ("t5", N.PLACE_ACCOUNT, "acct-b"),
        ("t6", N.PLACE_LOCAL, "qwen3-coder:30b"), ("t7", N.PLACE_WAIT, "acct-a"),
    ]
    assert [p.moved for p in placed] == [False, False, False, True, True, False, False]
    # What the tasks before each hold of Account A's window (estimated).
    assert [p.before for p in placed[:3]] == [0.0, 16.0, 32.0]
    wait = placed[-1]
    assert (wait.need_points, wait.left, wait.before, wait.resets) == (16.0, 55.0, 48.0, RESET)
    assert N.plan_words(placed, {"acct-a": "Account A", "acct-b": "Account B"}, NOW) == EXAMPLE


def test_the_plan_keeps_the_lists_order_and_a_smaller_task_after_a_wait_still_fits():
    tasks = [plain("big", tokens=30_000.0), plain("small", tokens=5_000.0)]
    placed = N.plan_night(tasks, accounts(a_left=20.0, b_left=10.0), [])
    assert where(placed) == [("big", N.PLACE_WAIT, "acct-a"), ("small", N.PLACE_ACCOUNT, "acct-a")]
    assert N.plan_words(placed, {"acct-a": "Account A"}, NOW) == (
        "1 task on Account A, 1 waits for Account A's reset at 3:40 PM.")


def test_an_account_the_user_picked_is_never_changed():
    # Short on its own account, room on B and a local model ready: it waits.
    placed = N.plan_night([plain("mine", picked=True, group=(), any_model=True)], accounts(a_left=10.0), [LOCAL])
    assert where(placed) == [("mine", N.PLACE_WAIT, "acct-a")]
    assert placed[0].moved is False and placed[0].model is None


def test_only_a_task_marked_any_model_goes_to_a_local_model_and_only_after_its_group():
    tasks = [plain("given", any_model=False), plain("any-1", any_model=True), plain("any-2", any_model=True)]
    placed = N.plan_night(tasks, accounts(a_left=10.0, b_left=25.0), [LOCAL])
    # "given" (a task given a model) moves to B, never to the local model;
    # the first "any model" task finds no room left on B: the local model.
    assert where(placed) == [("given", N.PLACE_ACCOUNT, "acct-b"), ("any-1", N.PLACE_LOCAL, "qwen3-coder:30b"),
                             ("any-2", N.PLACE_LOCAL, "qwen3-coder:30b")]
    # With room on its own account an "any model" task stays there.
    placed = N.plan_night([plain("any", any_model=True)], accounts(), [LOCAL])
    assert where(placed) == [("any", N.PLACE_ACCOUNT, "acct-a")] and placed[0].moved is False
    # No local model: it waits like any other task.
    placed = N.plan_night([plain("any", any_model=True)], accounts(a_left=10.0, b_left=10.0), [])
    assert where(placed) == [("any", N.PLACE_WAIT, "acct-a")]


def test_nothing_known_moves_nothing_holds_nothing_and_says_nothing():
    # No rate learned on A: the task starts on A and holds nothing of it.
    tasks = [plain("t1"), plain("t2", tokens=None), plain("t3")]
    placed = N.plan_night(tasks, accounts(rate=None), [LOCAL])
    assert where(placed) == [("t1", N.PLACE_ACCOUNT, "acct-a"), ("t2", N.PLACE_ACCOUNT, "acct-a"),
                             ("t3", N.PLACE_ACCOUNT, "acct-a")]
    assert not any(p.known or p.moved for p in placed)
    assert N.plan_words(placed, {"acct-a": "Account A"}, NOW) == ""
    # As it is set: Local only, the council, a model on no account.
    placed = N.plan_night([N.PlanTask(id="x", as_set=True), N.PlanTask(id="y", tokens=8_000.0)], accounts(), [])
    assert [p.place for p in placed] == [N.PLACE_AS_SET, N.PLACE_AS_SET]


def test_start_anyway_starts_on_its_own_account_and_holds_its_room():
    tasks = [plain("anyway", tokens=40_000.0, forced=True), plain("next")]
    placed = N.plan_night(tasks, accounts(a_left=50.0), [])
    assert where(placed) == [("anyway", N.PLACE_ACCOUNT, "acct-a"), ("next", N.PLACE_ACCOUNT, "acct-b")]
    assert placed[1].moved is True


def test_running_tasks_hold_what_is_left_of_their_need_and_the_plan_changes_when_one_ends():
    queued = [plain("t1"), plain("t2"), plain("t3")]
    running = plain("r", running=True)
    with_it = N.plan_night([running, *queued], accounts(), [])
    assert [p.task_id for p in with_it] == ["t1", "t2", "t3"], "a running task is not placed again"
    assert where(with_it)[2] == ("t3", N.PLACE_ACCOUNT, "acct-b")
    after = N.plan_night(queued, accounts(), [])
    assert where(after)[2] == ("t3", N.PLACE_ACCOUNT, "acct-a")


# --------------------------------------------------------------------------- #
# plan_tonight / decide: the plan read from the cached snapshot and the rates
# --------------------------------------------------------------------------- #


def night_platform(engine, svc, groups=None):
    p = platform(engine, svc, groups)
    p.config.default_provider = "claude-cli"
    p.config.default_model = "claude-sonnet-4-5"
    return p


def two(a_used: float = 45.0, b_used: float = 60.0):
    return ([profile("acct-a", "Account A", 0), profile("acct-b", "Account B", 1)],
            {"acct-a": ready(window(a_used)), "acct-b": ready(window(b_used, read_ago=10))})


def queued_task(tmp, i: int, **extra) -> dict:
    return {"id": f"q{i}", "folder": str(tmp / f"site{i}"), "words": f"task {i}", "account": "", "provider": "",
            "model": "", "team": False, "try_on": [], "any_model": False, "forecast": {}, **extra}


def seeded_seven(engine, tmp):
    tasks = [queued_task(tmp, i) for i in range(1, 8)]
    tasks[5]["any_model"] = True
    for t in tasks:
        seed_night_tasks(engine, [8_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    return tasks


def test_tonight_is_planned_from_the_seeded_reads_and_each_task_is_decided_by_it(engine, tmp_path, monkeypatch):
    tasks = seeded_seven(engine, tmp_path)
    monkeypatch.setattr(NF, "_local_places", lambda p: [LOCAL])
    p = night_platform(engine, Svc(*two()), {"Work": ["acct-a", "acct-b"]})
    plan = NF.plan_tonight(p, tasks, (), NOW)
    assert plan is not None and plan.words == EXAMPLE
    kinds = [NF.decide(p, t, NOW, plan) for t in tasks]
    assert [k.kind for k in kinds] == [NF.START, NF.START, NF.START, NF.MOVE, NF.MOVE, NF.LOCAL, NF.HOLD]
    assert [k.account for k in kinds[3:5]] == ["acct-b", "acct-b"]
    local = kinds[5]
    assert local.move_to == {"provider": "ollama", "model": "qwen3-coder:30b", "name": LOCAL.name}
    assert local.keep["moved"] is True and local.keep["to_name"] == LOCAL.name and not local.keep.get("to")
    assert local.line["local"] is True and local.line["toName"] == LOCAL.name
    # Every number says measured or estimated; what is held says estimated.
    assert local.keep["words"] == (
        "This task needs about 16% of a 5-hour window (estimated from the last 3 night tasks in this folder). "
        "Account A has 55% left (measured 3 minutes ago), and tonight's tasks before it need about 48% of it. "
        "Starting on the local model qwen3-coder:30b on this PC, as this task may run on any model.")
    held = kinds[6]
    assert held.keep["held"] is True and held.keep["resets_at"] == at(160)
    assert held.keep["words"].endswith(
        "Account A has 55% left (measured 3 minutes ago), and tonight's tasks before it need about 48% of it, "
        "so there is not enough left for it. It resets at 3:40 PM.")
    moved = kinds[3]
    assert moved.keep["words"].endswith(
        "Account A has 55% left (measured 3 minutes ago), and tonight's tasks before it need about 48% of it. "
        "Starting on Account B.")
    # The list shows the plan's sentence only on a row that says nothing of
    # its own yet (a held row keeps its own words and presses).
    shown = NF.plan_view(p, plan, tasks)
    assert shown["words"] == EXAMPLE and sorted(shown["tasks"]) == ["q4", "q5", "q6", "q7"]
    # Review: a row on Tonight says its read as a clock time, as a held or
    # moved row on the same list does; never as an age that goes stale.
    for tid in ("q4", "q5", "q6", "q7"):
        row = shown["tasks"][tid]["words"]
        assert "Account A has 55% left (measured at 12:57 PM)" in row and "ago" not in row, row
    tasks[6]["forecast"] = held.keep
    assert sorted(NF.plan_view(p, plan, tasks)["tasks"]) == ["q4", "q5", "q6"]


def test_a_running_tasks_tokens_so_far_are_taken_off_what_it_holds(engine, tmp_path):
    tasks = [queued_task(tmp_path, i) for i in (1, 2)]
    run = queued_task(tmp_path, 9, thread_id="thread-run", started_at=(NOW - timedelta(hours=1)).isoformat())
    for t in (*tasks, run):
        seed_night_tasks(engine, [8_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    p = night_platform(engine, Svc(*two(a_used=53.0, b_used=0.0)), {"Work": ["acct-a", "acct-b"]})
    # Nothing used yet: it holds all 16 points; the second task moves.
    plan = NF.plan_tonight(p, tasks, [run], NOW)
    assert [plan.placements[t["id"]].account for t in tasks] == ["acct-a", "acct-b"]
    # Half of it used: it holds 8; both fit on Account A.
    with session_scope(engine) as db:
        db.add(AgentRun(session_id="chat", thread_id="thread-run", provider="claude-cli", model="m",
                        input_tokens=3_000, output_tokens=1_000,
                        created_at=(NOW - timedelta(minutes=30)).astimezone(timezone.utc)))
        db.commit()
    plan = NF.plan_tonight(p, tasks, [run], NOW)
    assert [plan.placements[t["id"]].account for t in tasks] == ["acct-a", "acct-a"]


def test_a_task_given_a_model_or_an_account_is_never_put_on_a_local_model(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(NF, "_local_places", lambda p: [LOCAL])
    t_model = queued_task(tmp_path, 1, provider="claude-cli", model="claude-opus-4-1", any_model=True)
    t_account = queued_task(tmp_path, 2, account="acct-a", any_model=True)
    # A row that names only the model's maker (its default model) is given a
    # model too (an older row, or one written by hand: never stored so now).
    t_maker = queued_task(tmp_path, 3, provider="claude-cli", any_model=True)
    t_team = queued_task(tmp_path, 4, team=True, any_model=True)
    given = (t_model, t_account, t_maker, t_team)
    for t in given:
        seed_night_tasks(engine, [8_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    p = night_platform(engine, Svc(*two(a_used=95.0, b_used=95.0)), {"Work": ["acct-a", "acct-b"]})
    plan = NF.plan_tonight(p, list(given), (), NOW)
    assert [plan.placements[t["id"]].place for t in given] == [N.PLACE_WAIT] * 4
    assert [NF.decide(p, t, NOW, plan).kind for t in given] == [NF.HOLD] * 4
    # The same row with nothing given goes on the local model.
    bare = queued_task(tmp_path, 5, any_model=True)
    seed_night_tasks(engine, [8_000] * 3, folder=bare["folder"])
    assert NF.plan_tonight(p, [bare], (), NOW).placements[bare["id"]].place == N.PLACE_LOCAL


def test_local_only_and_the_council_are_never_planned(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(NF, "_local_places", lambda p: [LOCAL])
    tasks = [queued_task(tmp_path, 1, local_only=True, any_model=True),
             queued_task(tmp_path, 2, try_on=[{"provider": "claude-cli", "model": "m"}])]
    for t in tasks:
        seed_night_tasks(engine, [8_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    p = night_platform(engine, Svc(*two(a_used=95.0)), {"Work": ["acct-a", "acct-b"]})
    plan = NF.plan_tonight(p, tasks, (), NOW)
    assert [plan.placements[t["id"]].place for t in tasks] == [N.PLACE_AS_SET, N.PLACE_AS_SET]
    for t in tasks:
        got = NF.decide(p, t, NOW, plan)
        assert got.kind == NF.START and got.keep is None and got.line is None


def test_the_local_models_are_the_users_own_never_a_paired_computers_or_one_off_the_network(monkeypatch):
    from iron_jarvis.providers import local as L

    ladder = [
        {"provider": "fleet-peer-0123456789", "model": "big-coder:70b", "size_b": 70.0},  # a paired computer's
        {"provider": "custom", "model": "gateway-model", "size_b": None},  # a cloud gateway
        {"provider": "ollama", "model": "qwen3-coder:30b", "size_b": 30.0},
        {"provider": "ollama", "model": "small:7b", "size_b": 7.0},
    ]
    monkeypatch.setattr(L, "local_ladder", lambda manager, config: list(ladder))
    config = SimpleNamespace(ollama_base_url="http://127.0.0.1:11434", custom_base_url="https://api.example.com/v1",
                             routing_local_ladder=[])
    # The paired computer's server is on the user's own network, as a real
    # one is: only 42-a's rule keeps it out, never its address.
    peer = SimpleNamespace(node=SimpleNamespace(base_url="http://192.168.1.20:11434"))
    manager = SimpleNamespace(available=lambda name: True,
                              get=lambda name: peer if name.startswith("fleet-peer-") else None)
    from iron_jarvis.providers import egress

    assert egress.model_place("fleet-peer-0123456789", manager, config, "big-coder:70b") == egress.PLACE_NETWORK
    assert egress.stays_on_this_network("fleet-peer-0123456789", manager, config, "big-coder:70b") is True
    got = NF._local_places(SimpleNamespace(providers=manager, config=config))
    assert [(m.provider, m.model) for m in got] == [("ollama", "qwen3-coder:30b"), ("ollama", "small:7b")]
    assert got[0].name == "the local model qwen3-coder:30b on this PC"
    # A ladder the user set is read from its top rung (it is written smallest
    # first), whatever the sizes.
    users = [ladder[3], ladder[2]]
    monkeypatch.setattr(L, "local_ladder", lambda manager, config: list(users))
    mine = SimpleNamespace(**{**vars(config), "routing_local_ladder": ["ollama:small:7b", "ollama:qwen3-coder:30b"]})
    got = NF._local_places(SimpleNamespace(providers=manager, config=mine))
    assert [m.model for m in got] == ["qwen3-coder:30b", "small:7b"]
    users = [ladder[2], ladder[3]]
    got = NF._local_places(SimpleNamespace(providers=manager, config=mine))
    assert [m.model for m in got] == ["small:7b", "qwen3-coder:30b"]
    # Right before the start it is asked again, by the same rules.
    platform_ = SimpleNamespace(providers=manager, config=config)
    assert NF.still_local(platform_, "ollama", "qwen3-coder:30b") is True
    assert NF.still_local(platform_, "fleet-peer-0123456789", "big-coder:70b") is False
    assert NF.still_local(platform_, "custom", "gateway-model") is False


# --------------------------------------------------------------------------- #
# the night pass follows the plan, in order; GET /build/night carries it
# --------------------------------------------------------------------------- #


@pytest.fixture()
def tonight(tmp_path, monkeypatch):
    """An app whose night window is open at the injected clock, a stand-in
    account manager (Account A 55% left, Account B 40%, one group), one local
    model of the user's, and a night pass whose starts are recorded."""
    monkeypatch.setattr(N, "CLOCK", lambda: NOW)
    app = create_app(str(tmp_path / "home"))
    cfg = app.state.platform.config
    cfg.night_window_start, cfg.night_window_end = "12:00", "18:00"
    cfg.default_provider, cfg.default_model = "claude-cli", "claude-sonnet-4-5"
    cfg.account_groups = {"Work": ["acct-a", "acct-b"]}
    cfg.night_max_at_once = 8
    svc = Svc(*two())
    app.state.platform.iron_proxy = svc
    monkeypatch.setattr(NF, "_local_places", lambda p: [LOCAL])
    started: list[tuple[str, str, str]] = []
    real_start = night_routes.start_task

    async def fake_start(d, t, plan=None):
        kind = getattr(plan, "kind", "")
        to = plan.account if kind == NF.MOVE else (plan.move_to or {}).get("model", "") if kind == NF.LOCAL else ""
        started.append((t["id"], kind, to))
        await asyncio.to_thread(N.cancel_queued, d.platform.engine, t["id"])
        night_routes._release(d, t["id"])
        return True

    monkeypatch.setattr(night_routes, "start_task", fake_start)
    return SimpleNamespace(app=app, started=started, tmp=tmp_path, svc=svc, real_start=real_start)


def _add(app, folder, words: str, **fields) -> dict:
    return N.add_task(app.state.platform.engine, folder=str(folder), words=words, **fields)


def _seed_seven(app, tmp) -> list[dict]:
    engine = app.state.platform.engine
    tasks = [_add(app, tmp / f"site{i}", f"task {i}", any_model=(i == 6)) for i in range(1, 8)]
    for t in tasks:
        seed_night_tasks(engine, [8_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    return tasks


async def test_the_seeded_night_is_shown_before_it_starts_and_runs_where_it_was_placed_in_order(tonight):
    app = tonight.app
    tasks = _seed_seven(app, tonight.tmp)
    ids = [t["id"] for t in tasks]
    status, listed = await asgi(app, "GET", "/build/night")
    assert status == 200, listed
    assert listed["plan"]["words"] == EXAMPLE
    shown = listed["plan"]["tasks"]
    assert sorted(shown) == sorted(ids[3:]), "only the tasks it moves, puts on a local model or holds"
    assert [shown[i]["place"] for i in ids[3:]] == [N.PLACE_ACCOUNT, N.PLACE_ACCOUNT, N.PLACE_LOCAL, N.PLACE_WAIT]
    assert [shown[i]["where"] for i in ids[3:]] == ["Account B", "Account B", LOCAL.name, "Account A"]
    assert shown[ids[6]]["words"].endswith("so there is not enough left for it. It resets at 3:40 PM.")
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == ids[:6], out
    assert tonight.started == [
        (ids[0], NF.START, ""), (ids[1], NF.START, ""), (ids[2], NF.START, ""),
        (ids[3], NF.MOVE, "acct-b"), (ids[4], NF.MOVE, "acct-b"), (ids[5], NF.LOCAL, "qwen3-coder:30b"),
    ]
    held = N.get_task(app.state.platform.engine, ids[6])
    assert held["state"] == N.QUEUED and held["forecast"]["held"] is True
    assert "tonight's tasks before it need about 48% of it" in held["forecast"]["words"]


async def test_the_plan_is_made_again_after_a_task_ends_with_the_new_reads(tonight, monkeypatch):
    app = tonight.app
    engine = app.state.platform.engine
    app.state.platform.config.night_max_at_once = 1
    first = _add(app, tonight.tmp / "one", "first")
    second = _add(app, tonight.tmp / "two", "second")
    for t in (first, second):
        seed_night_tasks(engine, [8_000] * 3, folder=t["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)

    async def start_running(d, t, plan=None):  # it starts (and stays running)
        kind = getattr(plan, "kind", "")
        tonight.started.append((t["id"], kind, getattr(plan, "account", "")))
        assert await asyncio.to_thread(N.mark_running, d.platform.engine, t["id"], "", expect=t)
        night_routes._release(d, t["id"])
        return True

    monkeypatch.setattr(night_routes, "start_task", start_running)
    await night_routes.night_pass(app.state.d)
    assert tonight.started == [(first["id"], NF.START, "")]
    # While it runs, the second waits for room (one at a time) on Account A.
    await night_routes.night_pass(app.state.d)
    assert len(tonight.started) == 1
    status, listed = await asgi(app, "GET", "/build/night")
    assert listed["plan"]["words"] == "1 task on Account A."
    # It ends; the next read finds Account A nearly used up: the second task
    # is placed again, on Account B.
    await asyncio.to_thread(N.finish_task, engine, first["id"], N.DONE)
    tonight.svc.states["acct-a"] = ready(window(92.0, read_ago=1))
    await night_routes.night_pass(app.state.d)
    assert tonight.started[-1] == (second["id"], NF.MOVE, "acct-b")


async def test_under_emergency_stop_no_plan_is_shown(tonight):
    app = tonight.app
    _seed_seven(app, tonight.tmp)
    app.state.platform.config.autonomy_kill_switch = True
    status, listed = await asgi(app, "GET", "/build/night")
    assert status == 200 and listed["plan"] is None


# --------------------------------------------------------------------------- #
# an edit while the pass starts other tasks; "any model" beside a pick
# --------------------------------------------------------------------------- #


async def test_an_edit_made_after_the_pass_read_the_task_is_never_started_over(tonight):
    app = tonight.app
    engine = app.state.platform.engine
    read = _add(app, tonight.tmp / "site", "tidy the site", any_model=True)
    N.edit_task(engine, read["id"], {"words": "tidy the site and the notes"})
    # The pass's view is the old one: the real start refuses it, nothing made.
    assert await tonight.real_start(app.state.d, read) is False
    assert N.get_task(engine, read["id"])["state"] == N.QUEUED
    assert N.mark_running(engine, read["id"], "", expect=read) is False
    fresh = N.get_task(engine, read["id"])
    assert N.mark_running(engine, read["id"], "", expect=fresh) is True


def test_any_model_never_stands_beside_a_pick(tonight):
    engine = tonight.app.state.platform.engine
    task = _add(tonight.app, tonight.tmp / "site", "tidy", any_model=True)
    assert task["any_model"] is True
    with pytest.raises(N.NightRefused) as refused:
        N.edit_task(engine, task["id"], {"any_model": True, "account": "acct-a"})
    assert str(refused.value) == N.ANY_MODEL_AND_PICK
    assert N.get_task(engine, task["id"])["any_model"] is True, "a refused edit changes nothing"
    # A model picked later wins: the mark goes.
    edited = N.edit_task(engine, task["id"], {"provider": "claude-cli", "model": "claude-sonnet-4-5"})
    assert edited["any_model"] is False and edited["model"] == "claude-sonnet-4-5"
    # Never stored beside a pick, whatever the caller sends.
    both = _add(tonight.app, tonight.tmp / "notes", "sort", model="m", provider="p", any_model=True)
    assert both["any_model"] is False


async def test_the_routes_refuse_any_model_beside_a_pick_and_keep_it_alone(tonight):
    app = tonight.app
    repo = make_repo(tonight.tmp / "repo")
    status, body = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "w", "account": "acct-a",
                                                           "any_model": True})
    assert status == 400 and body["detail"] == N.ANY_MODEL_AND_PICK, body
    status, body = await asgi(app, "POST", "/build/night", {"folder": str(repo), "words": "w", "any_model": True})
    assert status == 201 and body["any_model"] is True, body
    status, patched = await asgi(app, "PATCH", f"/build/night/{body['id']}", {"any_model": False})
    assert status == 200 and patched["any_model"] is False, patched
    status, patched = await asgi(app, "PATCH", f"/build/night/{body['id']}", {"any_model": True})
    assert status == 200 and patched["any_model"] is True, patched


async def test_a_task_with_a_model_and_an_account_is_edited_to_any_model_and_keeps_no_account(tonight):
    """46-c review: the Tonight form shows the account only beside a model,
    so an edit to Any model clears it — sent as "" by the form, or left out
    (an older form): never a refusal naming a choice the user cannot see."""
    app = tonight.app
    engine = app.state.platform.engine
    repo = make_repo(tonight.tmp / "repo")
    edit = {"folder": str(repo), "words": "tidy", "provider": "", "model": "", "team": False, "try_on": [],
            "any_model": True}
    for body in ({**edit, "account": ""}, edit):
        task = _add(app, repo, "tidy", provider="claude-cli", model="claude-sonnet-4-5", account="acct-a")
        assert task["account"] == "acct-a" and task["any_model"] is False
        status, patched = await asgi(app, "PATCH", f"/build/night/{task['id']}", body)
        assert status == 200, (body, patched)
        assert patched["any_model"] is True and patched["account"] == "" and patched["model"] == "", patched
        assert N.get_task(engine, task["id"])["account"] == ""
    # An account sent beside Any model is still refused, and nothing changes.
    task = _add(app, repo, "tidy", provider="claude-cli", model="claude-sonnet-4-5", account="acct-a")
    status, body = await asgi(app, "PATCH", f"/build/night/{task['id']}", {**edit, "account": "acct-a"})
    assert status == 400 and body["detail"] == N.ANY_MODEL_AND_PICK, body
    kept = N.get_task(engine, task["id"])
    assert (kept["account"], kept["model"], kept["any_model"]) == ("acct-a", "claude-sonnet-4-5", False)


async def test_chat_queues_an_any_model_task_and_lists_tonights_plan(tonight):
    from iron_jarvis.settings import records_build as RB

    app = tonight.app
    p = app.state.platform
    _seed_seven(app, tonight.tmp)
    repo = make_repo(tonight.tmp / "repo")
    add = next(t for t in RB.build_record_tools(p) if t.name == "night_task_add")
    assert "any_model" in add.input_schema["properties"]
    res = await add.execute({"words": "tidy the repo", "folder": str(repo), "any_model": True}, None)
    assert res.ok, res.error
    assert N.get_task(p.engine, res.data["task_id"])["any_model"] is True
    assert "Any model will do" in res.output
    listing = next(t for t in RB.build_record_tools(p) if t.name == "night_task_list")
    got = await listing.execute({}, None)
    assert got.ok
    # The new task's size is not known yet: it starts on Account A as set.
    assert ("Tonight's plan: 4 tasks on Account A, 2 on Account B, 1 on the local model qwen3-coder:30b on "
            "this PC, 1 waits for Account A's reset at 3:40 PM (from each account's last reads, measured, and the "
            "size of earlier tasks in each folder, estimated)." in got.output), got.output
    assert "measured" in got.output and "estimated" in got.output


# --------------------------------------------------------------------------- #
# the real start of a task the plan put on a local model
# --------------------------------------------------------------------------- #


def _local_plan(keep_words: str = "planned on the local model") -> F.Decision:
    to = {"provider": "ollama", "model": "qwen3-coder:30b", "name": LOCAL.name}
    return F.Decision(kind=NF.LOCAL, move_to=to,
                      line={"words": keep_words, "from": "acct-a", "fromName": "Account A", "toName": LOCAL.name,
                            "local": True},
                      keep={"words": keep_words, "moved": True, "account": "acct-a", "account_name": "Account A",
                            "to_name": LOCAL.name})


@pytest.fixture()
def starting(tmp_path, monkeypatch):
    """The real ``start_task`` up to its first turn: the turn and the pay
    check are recorded, the sealed room is off, no model is called."""
    from iron_jarvis.daemon.routes import build as build_routes

    monkeypatch.setattr(N, "CLOCK", lambda: NOW)
    app = create_app(str(tmp_path / "home"))
    cfg = app.state.platform.config
    cfg.default_provider, cfg.default_model = "claude-cli", "claude-sonnet-4-5"
    cfg.night_sealed = False
    turns: list[dict] = []
    paid: list[tuple[str, str]] = []

    async def fake_turn(d, thread, text, turn_id, *, started_by="", forecast_line=None, **kw):
        turns.append({"thread": thread, "line": forecast_line})

    monkeypatch.setattr(build_routes, "start_build_turn", fake_turn)

    def pay(platform_, provider, model):
        paid.append((provider, model))
        return ""

    monkeypatch.setattr(night_routes, "pay_problem", pay)
    return SimpleNamespace(app=app, turns=turns, paid=paid, repo=make_repo(tmp_path / "repo"))


def _setup(app, thread_id: str) -> dict:
    from tests.test_build_sessions_v1367 import setup_of

    return setup_of(app, thread_id)


async def test_a_task_placed_on_a_local_model_starts_its_session_there_and_says_so(starting, monkeypatch):
    app = starting.app
    engine = app.state.platform.engine
    monkeypatch.setattr(NF, "still_local", lambda platform_, provider, model: True)
    task = _add(app, starting.repo, "tidy the repo", any_model=True)
    plan = _local_plan()
    assert await night_routes.start_task(app.state.d, task, plan) is True
    now = N.get_task(engine, task["id"])
    setup = _setup(app, now["thread_id"])
    assert (setup.get("provider"), setup.get("model")) == ("ollama", "qwen3-coder:30b"), setup
    assert not setup.get("account"), "a local model runs on no account"
    assert starting.paid == [("ollama", "qwen3-coder:30b")], "the pay check reads the model it starts on"
    assert starting.turns == [{"thread": now["thread_id"], "line": plan.line}]
    assert now["forecast"]["to_name"] == LOCAL.name and now["forecast"]["moved"] is True


async def test_a_local_model_that_went_since_the_plan_starts_it_as_it_is_set(starting, monkeypatch):
    app = starting.app
    engine = app.state.platform.engine
    monkeypatch.setattr(NF, "still_local", lambda platform_, provider, model: False)
    task = _add(app, starting.repo, "tidy the repo", any_model=True)
    assert await night_routes.start_task(app.state.d, task, _local_plan()) is True
    now = N.get_task(engine, task["id"])
    assert _setup(app, now["thread_id"]).get("provider") != "ollama"
    assert starting.paid == [("claude-cli", "claude-sonnet-4-5")]
    assert starting.turns[0]["line"] is None and now["forecast"] == {}


async def test_a_task_given_a_model_never_starts_on_a_local_model_whatever_the_plan_says(starting, monkeypatch):
    app = starting.app
    engine = app.state.platform.engine
    monkeypatch.setattr(NF, "still_local", lambda platform_, provider, model: True)
    task = _add(app, starting.repo, "tidy the repo", provider="claude-cli", model="claude-sonnet-4-5")
    assert await night_routes.start_task(app.state.d, task, _local_plan()) is True
    now = N.get_task(engine, task["id"])
    assert _setup(app, now["thread_id"]).get("model") == "claude-sonnet-4-5"
    assert starting.paid == [("claude-cli", "claude-sonnet-4-5")]
    assert starting.turns[0]["line"] is None


async def test_a_row_marked_any_model_beside_a_model_still_starts_on_its_model(starting, monkeypatch):
    """46-c review: the start reads the pick itself, not only the mark. A row
    that holds both (written straight to the table, as an older or hand-made
    row might) starts on the model it names, never on the planned local one."""
    app = starting.app
    engine = app.state.platform.engine
    monkeypatch.setattr(NF, "still_local", lambda platform_, provider, model: True)
    task = _add(app, starting.repo, "tidy the repo", any_model=True)
    with session_scope(engine) as db:
        row = db.get(N.NightTaskRecord, task["id"])
        row.provider, row.model = "claude-cli", "claude-sonnet-4-5"
        db.add(row)
        db.commit()
    both = N.get_task(engine, task["id"])
    assert both["any_model"] is True and both["model"] == "claude-sonnet-4-5"
    assert await night_routes.start_task(app.state.d, both, _local_plan()) is True
    now = N.get_task(engine, task["id"])
    assert _setup(app, now["thread_id"]).get("model") == "claude-sonnet-4-5"
    assert starting.paid == [("claude-cli", "claude-sonnet-4-5")]
    assert starting.turns[0]["line"] is None


async def test_every_door_where_any_model_cannot_stand_refuses_it_or_leaves_it_off(tonight):
    """Close the kind: each door that adds or edits a night task and cannot
    hold "Any model" says so in words, or stores it off — never placed."""
    app = tonight.app
    d = app.state.d
    engine = app.state.platform.engine
    repo = make_repo(tonight.tmp / "repo")
    # A board card's work, added: refused before the card is even read.
    status, body = await asgi(app, "POST", "/build/night", {"from": {"kind": "code", "id": "t-1"}, "words": "w",
                                                           "any_model": True})
    assert status == 400 and body["detail"] == night_routes.ANY_MODEL_FROM_CARD, body
    # A board card's work, edited.
    card = _add(app, repo, "carry on", from_card="code:t-1")
    status, body = await asgi(app, "PATCH", f"/build/night/{card['id']}", {"any_model": True})
    assert status == 400 and body["detail"] == night_routes.ANY_MODEL_FROM_CARD, body
    assert N.get_task(engine, card["id"])["any_model"] is False
    # A task that carries on a session, edited past the route.
    carry = _add(app, repo, "carry on", continue_thread="thread-9")
    with pytest.raises(N.NightRefused) as refused:
        N.edit_task(engine, carry["id"], {"any_model": True})
    assert str(refused.value) == N.CONTINUE_MODEL
    assert N.get_task(engine, carry["id"])["any_model"] is False
    # A fix to Iron Jarvis itself runs on one model.
    fix = _add(app, repo, "fix it", source="self_fix")
    status, body = await asgi(app, "PATCH", f"/build/night/{fix['id']}", {"any_model": True})
    assert status == 400 and body["detail"] == night_routes.SELF_FIX_ANY_MODEL, body
    assert N.get_task(engine, fix["id"])["any_model"] is False
    # Local only work runs as it is set: added from a Local only chat, it is
    # stored off (the chat's reply says so: the test below); edited, it is
    # refused in words, at the route and under the record lock past it.
    added = await night_routes.add_night_task(
        d, night_routes.NightTaskBody(folder=str(repo), words="tidy", any_model=True), local_only=True)
    assert added["local_only"] is True and added["any_model"] is False
    status, body = await asgi(app, "PATCH", f"/build/night/{added['id']}", {"any_model": True})
    assert status == 400 and body["detail"] == N.LOCAL_ONLY_ANY_MODEL, body
    assert N.get_task(engine, added["id"])["any_model"] is False
    with pytest.raises(N.NightRefused) as refused:
        N.edit_task(engine, added["id"], {"any_model": True})
    assert str(refused.value) == N.LOCAL_ONLY_ANY_MODEL
    assert N.get_task(engine, added["id"])["any_model"] is False
    # Its other edits still save (the form sends Any model off beside them).
    status, body = await asgi(app, "PATCH", f"/build/night/{added['id']}", {"words": "tidy it", "any_model": False})
    assert status == 200 and body["words"] == "tidy it" and body["any_model"] is False, body


async def test_chat_says_when_local_only_work_is_not_marked_any_model(tonight, monkeypatch):
    """46-c review: asked from a Local only chat, Any model is not kept, and
    the reply says so instead of dropping it without a word."""
    from iron_jarvis.providers import egress
    from iron_jarvis.settings import records_build as RB

    app = tonight.app
    p = app.state.platform
    repo = make_repo(tonight.tmp / "repo")
    monkeypatch.setattr(RB, "_local_only_night_problem", lambda platform_, args: "")
    add = next(t for t in RB.build_record_tools(p) if t.name == "night_task_add")
    with egress.local_only_scope(True):
        res = await add.execute({"words": "tidy the repo", "folder": str(repo), "any_model": True}, None)
    assert res.ok, res.error
    kept = N.get_task(p.engine, res.data["task_id"])
    assert kept["local_only"] is True and kept["any_model"] is False
    assert "It is Local only work, so it runs on this PC as it is set and is not marked Any model." in res.output
    assert "Any model will do" not in res.output
    # Not asked: not said.
    with egress.local_only_scope(True):
        plain = await add.execute({"words": "tidy the docs", "folder": str(repo)}, None)
    assert plain.ok and "Any model" not in plain.output, plain.output
