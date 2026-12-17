"""Next leaps 28-c (R5.19): the nightly test's LIMITS.

Pinned:
* OFF by default (D-28.3): no folder in ``nightly_test_folders``, so a night
  look does nothing and writes nothing; the switch is a settings row that asks
  from chat, journaled with its Undo, and the panel's press goes through it
  (through the REAL app: on, then Undo puts it back);
* spending (D-28.2): a model off the network is refused for Local only work,
  a model that bills per use is refused, the night review's own rule
  (``budget.may_spend``) is asked before every run;
* nothing past the cap: the count and the claim are ONE transaction under
  the coding record's lock, so two claims at the cap's edge never both win;
* nothing under Emergency stop, outside the night window or while Iron
  Jarvis is busy; a run under way stops when Emergency stop is turned on.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.config import Config
from iron_jarvis.core.db import session_scope
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness_bench import replay as R
from iron_jarvis.harness_bench import replay_folders as RF
from tests.test_scoreboard_replay_task import (  # noqa: F401 — the fixtures
    CALC, CALC_MUL, REQUEST, RUNNER, TEST_CALC, TEST_MUL, commit, engine, fresh_reads, git, kept_piece, make_repo,
    replay_schema_db,
    only_task, two_reply_session,
)

NIGHT = datetime(2026, 12, 10, 23, 30)
NIGHT_KEY = "2026-12-10"


@pytest.fixture(autouse=True)
def _no_sweep(monkeypatch):
    """A look never sweeps the system's shared temporary folder here (the
    sweep's own test points it at a scratch folder)."""
    monkeypatch.setattr(R, "_SWEPT", True)


def _replay_rows(engine) -> list:
    with session_scope(engine) as db:
        return list(db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.source == SB.SOURCE_REPLAY)).all())


def _task(folder: str, ref: str = "s:t", local_only: bool = False) -> R.ReplayTask:
    return R.ReplayTask(ref=ref, folder=folder, key=SB.folder_key(folder), top=folder, offset="", commit="b",
                        parent="a", tests=("t",), added=(), request="r", command="c", local_only=local_only)


def _d(engine, tmp_path, folders=()):
    config = Config(home=tmp_path / "home", project_root=tmp_path)
    config.nightly_test_folders = list(folders)
    return SimpleNamespace(platform=SimpleNamespace(engine=engine, config=config))


# --------------------------------------------------------------------------- #
# off by default
# --------------------------------------------------------------------------- #


def test_the_nightly_test_is_off_by_default_and_a_night_does_nothing(tmp_path, engine, monkeypatch):
    from iron_jarvis.improve import night_review as NR
    from iron_jarvis.settings import schema

    assert Config(home=tmp_path / "h", project_root=tmp_path).nightly_test_folders == []
    row = schema.get("nightly_test_folders")
    assert row.type == "list" and row.tier == "ask" and row.label == R.SWITCH_LABEL
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    got = asyncio.run(R.night_pass(_d(engine, tmp_path), now=NIGHT))
    assert got == {"skipped": R.SKIP_OFF} and _replay_rows(engine) == []


def test_the_setting_keeps_each_folder_once_and_only_full_locations(tmp_path):
    a = str(tmp_path / "Shop")
    assert RF.clean([a, a + "/", "", a]) == [a]
    assert RF.with_folder([a], str(tmp_path / "other"), True) == [a, str(tmp_path / "other")]
    assert RF.with_folder([a], a, False) == []
    with pytest.raises(ValueError):
        RF.clean(["shop"])


def test_the_panels_switch_turns_it_on_and_undo_puts_it_back(tmp_path):
    from iron_jarvis.daemon.app import create_app
    from tests.test_build_sessions_v1367 import asgi

    app = create_app(str(tmp_path / "home"))
    folder = str(tmp_path / "shop")
    undone: list[str] = []

    async def go():
        on = await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": folder, "on": True})
        again = await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": folder, "on": True})
        undo = await asgi(app, "POST", f"/undo/{on[1]['action_id']}", {})
        undone.extend(app.state.platform.config.nightly_test_folders)
        bad = await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": "shop", "on": True})
        for i in range(RF.MAX_FOLDERS):
            await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": str(tmp_path / f"f{i}"), "on": True})
        full = await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": str(tmp_path / "one-more"), "on": True})
        return on, again, undo, bad, full

    on, again, undo, bad, full = asyncio.run(go())
    assert on[0] == 200 and on[1]["on"] is True and on[1]["action_id"], on
    # Already on: nothing changed, nothing to undo.
    assert again[0] == 200 and again[1]["on"] is True and again[1]["action_id"] == "", again
    assert undo[0] == 200, undo
    assert undone == []
    assert bad[0] == 400
    # One folder past the most: refused in a plain sentence, nothing changed.
    assert full[0] == 400, full
    assert full[1]["detail"] == f"The nightly test can be on for at most {RF.MAX_FOLDERS} folders.", full
    assert len(app.state.platform.config.nightly_test_folders) == RF.MAX_FOLDERS


# --------------------------------------------------------------------------- #
# spending
# --------------------------------------------------------------------------- #


def test_local_only_work_is_never_sent_off_the_network_and_pay_per_use_never(tmp_path, monkeypatch):
    from iron_jarvis.improve import budget
    from iron_jarvis.platform import build_platform

    platform = build_platform(str(tmp_path / "root"))
    said = budget.may_spend(platform, provider="anthropic", model="claude-x", local_only=True, night="n")
    assert said.startswith("this work was Local only")
    monkeypatch.setattr(budget, "_pays", lambda *a: True)
    said = budget.may_spend(platform, provider="ollama", model="qwen3", night="n")
    assert said.endswith("bills per use, and the night review never spends money")


def test_a_refused_model_runs_nothing_and_writes_nothing(tmp_path, engine, monkeypatch):
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo, provider="anthropic", model="claude-x", local_only=True)
    asked = []

    def may_spend(platform, *, provider, model, account="", local_only=False, night="", tally=True):
        asked.append((provider, model, local_only, tally))
        return "this work was Local only, and Anthropic runs off this network, so nothing was sent"

    monkeypatch.setattr(budget, "may_spend", may_spend)
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    R._TASKS.clear()  # noqa: SLF001
    got = asyncio.run(R.night_pass(_d(engine, tmp_path, [str(repo)]), now=NIGHT))
    # The night review's request tally is not the nightly test's (its own cap).
    assert asked == [("anthropic", "claude-x", True, False)]
    assert got["ran"] == 0 and got["held"] and _replay_rows(engine) == []


# --------------------------------------------------------------------------- #
# the cap
# --------------------------------------------------------------------------- #


def test_nothing_past_the_cap(tmp_path, engine):
    folder = str(tmp_path / "shop")
    for i in range(2):
        assert R.claim(engine, _task(folder, f"s:{i}"), "ollama", "qwen3", version="1", night="n", cap=2)[0]
    ref, why = R.claim(engine, _task(folder, "s:9"), "ollama", "qwen3", version="1", night="n", cap=2)
    assert ref == "" and why == "tonight's 2 tests are done"
    # Another night has its own count.
    assert R.claim(engine, _task(folder, "s:9"), "ollama", "qwen3", version="1", night="m", cap=2)[0]
    assert R.runs_tonight(engine, "n") == 2


def test_two_claims_at_the_caps_edge_never_both_win(tmp_path, engine, monkeypatch):
    """Both claims count before either writes, every time: each count waits
    (up to a second) for the other. Under the lock the second count waits for
    the first write instead, so only one wins."""
    folder = str(tmp_path / "shop")
    assert R.claim(engine, _task(folder, "s:0"), "ollama", "qwen3", version="1", night="n", cap=2)[0]
    start = threading.Barrier(2)
    meet = threading.Barrier(2, timeout=1.0)
    real = R._count  # noqa: SLF001

    def counted(db, night):
        n = real(db, night)
        try:
            meet.wait()
        except threading.BrokenBarrierError:
            pass
        return n

    monkeypatch.setattr(R, "_count", counted)
    won = []

    def go(i: int) -> None:
        start.wait()
        won.append(R.claim(engine, _task(folder, f"s:{i}"), "ollama", "qwen3", version="1", night="n", cap=2)[0])

    threads = [threading.Thread(target=go, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(bool(w) for w in won) == [False, True], won
    assert R.runs_tonight(engine, "n") == 2


# --------------------------------------------------------------------------- #
# Emergency stop, the window, idle
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("why", ["stopped", "window", "busy"])
def test_nothing_runs_under_emergency_stop_outside_the_window_or_while_busy(tmp_path, engine, monkeypatch, why):
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    d = _d(engine, tmp_path, [str(repo)])
    at = NIGHT
    if why == "stopped":
        d.platform.config.autonomy_kill_switch = True
    elif why == "window":
        at = datetime(2026, 12, 10, 14, 0)
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "something is working" if why == "busy" else "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    got = asyncio.run(R.night_pass(d, now=at))
    want = {"stopped": R.SKIP_STOPPED, "window": R.SKIP_WINDOW, "busy": "something is working"}[why]
    assert got == {"skipped": want} and _replay_rows(engine) == []


def test_a_run_under_way_stops_when_emergency_stop_is_turned_on(tmp_path, engine):
    config = Config(home=tmp_path / "home", project_root=tmp_path)
    stop = R._account_watch(SimpleNamespace(config=config), "ollama", "qwen3", False, "n")  # noqa: SLF001
    assert stop() == ""
    config.autonomy_kill_switch = True
    assert stop() == R.WHY_STOPPED


def test_a_run_left_running_by_a_stop_is_not_run_and_never_counted(tmp_path, engine):
    folder = str(tmp_path / "shop")
    ref, _ = R.claim(engine, _task(folder), "ollama", "qwen3", version="1", night="n")
    assert R.settle_orphans(engine) == 1
    (row,) = _replay_rows(engine)
    assert row.ref == ref and row.how == R.HOW_NOT_RUN and row.checked == ""
    assert json.loads(row.usage_json)["why"] == R.WHY_RESTARTED
    assert R.nightly(engine, SB.folder_key(folder)) == {}


def test_the_nightly_test_runs_inside_the_night_reviews_loop_after_its_look(monkeypatch):
    """No loop of its own: each look of the night review's loop runs the
    review first, then the nightly test; the nightly test's failure is
    never the review's health row."""
    from iron_jarvis.improve import night_review as NR

    order = []

    async def review_pass(d, **kw):
        order.append("review")
        return {"skipped": "x"}

    async def nightly(d, **kw):
        order.append("nightly")
        if len(order) >= 4:
            raise asyncio.CancelledError
        raise RuntimeError("a nightly failure")

    monkeypatch.setattr(NR, "review_pass", review_pass)
    monkeypatch.setattr(R, "night_pass", nightly)
    ticks = []

    async def bounded():
        # Bounded: a loop that never runs the nightly test ends here as a
        # timeout, never as the nightly test's own stop.
        await asyncio.wait_for(
            NR.review_loop(SimpleNamespace(), lambda ok, exc: ticks.append(ok), first=0, interval=0.01), 10)

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(bounded())
    assert order == ["review", "nightly", "review", "nightly"]
    assert ticks == [True, True]


def test_chat_finds_the_switch_by_its_words(tmp_path):
    """"Test models on this folder's past changes at night" is found by chat's
    settings search, and the row changes through config_change (asks)."""
    from iron_jarvis.settings import schema
    from iron_jarvis.settings.tools import ConfigListTool
    from iron_jarvis.tools.base import ToolContext

    tool = ConfigListTool(SimpleNamespace(config_writer=None))
    ctx = ToolContext(session_id="s", agent_run_id="r", workspace=tmp_path, config=None, event_bus=None,
                      engine=None)
    got = asyncio.run(tool.execute({"query": "nightly test"}, ctx))
    first = got.data["settings"][0]
    assert got.ok and first["key"] == "nightly_test_folders", got.data
    assert first["tool"] == "config_change" and first["label"] == R.SWITCH_LABEL
    assert schema.get("nightly_test_folders").tier == "ask"


def test_at_most_four_tests_a_night_one_at_a_time(tmp_path, engine, monkeypatch):
    from iron_jarvis.improve import night_review as NR

    assert R.RUNS_A_NIGHT == 4
    folder = str(tmp_path / "shop")
    for i in range(4):
        assert R.claim(engine, _task(folder, f"s:{i}"), "ollama", "qwen3", version="1", night="n")[0]
    assert R.claim(engine, _task(folder, "s:9"), "ollama", "qwen3", version="1", night="n")[1] == (
        "tonight's 4 tests are done")
    # One at a time: a look while a test runs does nothing.
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(R, "_RUNNING", True)
    got = asyncio.run(R.night_pass(_d(engine, tmp_path, [folder]), now=NIGHT))
    assert got == {"skipped": R.SKIP_RUNNING}


def test_the_account_is_read_again_during_a_test(monkeypatch):
    from iron_jarvis.improve import budget

    config = Config(home=Path("."), project_root=Path("."))
    monkeypatch.setattr(R, "ACCOUNT_LOOK_S", 0.01)
    monkeypatch.setattr(budget, "_account_refusal", lambda platform, provider, account: "your account was at 80%")
    stop = R._account_watch(SimpleNamespace(config=config), "anthropic", "claude-x", False, "n")  # noqa: SLF001

    async def go():
        assert stop() == ""
        await asyncio.wait_for(stop.watch(), 5)
        return stop()

    assert asyncio.run(go()) == R.WHY_ACCOUNT


def test_every_card_a_test_raises_is_answered_no(tmp_path, monkeypatch):
    """Nobody is there at night: the run's own answer to a card is no."""
    from iron_jarvis.core import approvals as A
    from iron_jarvis.daemon import chat_stream

    answered = []
    monkeypatch.setattr(A, "resolve_as", lambda reg, aid, decision, actor: answered.append((aid, decision)))

    async def fake_turn(platform, personas, body, **kw):
        async def frames():
            yield 'event: approval\ndata: {"id": "ap1", "tool": "write_file"}\n\n'
            yield 'event: done\ndata: {"usage": {"input_tokens": 1}}\n\n'
        return frames()

    monkeypatch.setattr(chat_stream, "stream_chat_turn", fake_turn)
    from iron_jarvis.platform import build_platform

    platform = build_platform(str(tmp_path / "root"))
    folder = tmp_path / "work"
    folder.mkdir()
    got = asyncio.run(R.run_model(SimpleNamespace(platform=platform), _task(str(folder)), "ollama", "qwen3",
                                  folder, folder, stop=lambda: ""))
    assert answered == [("ap1", "deny")] and got["done"] is not None


def test_only_chat_code_models_are_tested(engine):
    folder = "C:/code/shop"
    for i in range(3):
        # A Build › Code tool on a model of its own: more pieces than any
        # Chat › Code model, still never started at night.
        SB.note(engine, session_id=f"a{i}", ref=f"a{i}:t", folder=folder, surface=SB.SURFACE_TOOL,
                tool="claude-code", provider="anthropic", model="opus", verdict=SB.KEPT, how=SB.HOW_COMMITTED)
    for i in range(2):
        SB.note(engine, session_id=f"j{i}", ref=f"j{i}:t", folder=folder, surface=SB.SURFACE_CODE,
                tool=SB.TOOL_JARVIS, provider="ollama", model="qwen3")
    SB.note(engine, session_id="m", ref="m:t", folder=folder, surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS,
            provider="auto", model="x")
    SB.note(engine, session_id="z", ref="z:t", folder=folder, surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS,
            provider="mock", model="demo")
    assert R.models_of(engine, SB.folder_key(folder)) == [("ollama", "qwen3")]


def test_only_the_models_of_this_folders_own_record_are_tested(engine):
    # H-36 (28-c validator): the Handbook and the switch's note promise "the
    # models of this folder's record": a model only another folder ever used,
    # however often, is never given this folder's change.
    here, there = "C:/code/shop", "C:/code/other"
    for i in range(4):
        SB.note(engine, session_id=f"o{i}", ref=f"o{i}:t", folder=there, surface=SB.SURFACE_CODE,
                tool=SB.TOOL_JARVIS, provider="claude-cli", model="claude-opus-4-1")
    SB.note(engine, session_id="h0", ref="h0:t", folder=here, surface=SB.SURFACE_CODE, tool=SB.TOOL_JARVIS,
            provider="ollama", model="qwen3")
    assert R.models_of(engine, SB.folder_key(here)) == [("ollama", "qwen3")]
    assert R.models_of(engine, SB.folder_key(there)) == [("claude-cli", "claude-opus-4-1")]
    assert R.models_of(engine, SB.folder_key("C:/code/never")) == []


# --------------------------------------------------------------------------- #
# review round: every step is gated, a Local only change holds only itself,
# nothing is left behind, its own cap, and a night with no test says why
# --------------------------------------------------------------------------- #
def _repo_with(tmp_path, engine, n: int, *, provider="ollama", model="qwen3", local_only=()) -> Path:
    """A folder with ``n`` kept changes, oldest first (``s0`` ...), each
    adding one test; ``local_only`` names the ones kept Local only."""
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T08:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER})
    code = CALC
    for i in range(n):
        code += f"\n\ndef f{i}(x):\n    return x + {i + 1}\n"
        test = (f"from calc import f{i}\n\n\ndef test_f{i}_adds_its_own_number_to_what_it_is_given():\n"
                f"    assert f{i}(10) == {11 + i}, \"the function number {i} should add {i + 1} to ten\"\n")
        commit(repo, f"2026-12-0{i + 2}T11:00:00Z", {"calc.py": code, f"tests/test_f{i}.py": test})
        kept_piece(engine, repo, sid=f"s{i}", files=("calc.py", f"tests/test_f{i}.py"),
                   ended=f"2026-12-0{i + 2}T10:30:00", request=f"Add f{i} to calc.py.", provider=provider,
                   model=model, local_only=i in local_only)
    return repo


def _tasks(engine, repo) -> list:
    R._TASKS.clear()  # noqa: SLF001
    return [t for t in (R.task_of(p) for p in reversed(R.pieces(engine, SB.folder_key(str(repo))))) if t]


def _fake_runs(monkeypatch, engine, runs: list, after=None):
    async def fake_run(d, task, provider, model, ref, *, stop):
        runs.append((task.ref, provider, model))
        R.finish(engine, ref, passed=True, why="")
        if after is not None:
            after()
        return True, "the check passed"

    monkeypatch.setattr(R, "run_task", fake_run)


def test_idle_is_read_again_before_each_test(tmp_path, engine, monkeypatch):
    """Three models could each take a test in one look; the user is back
    after the first, so the look ends there."""
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _repo_with(tmp_path, engine, 1)
    for i, model in enumerate(("llama4", "mistral")):
        for j in range(2):
            SB.note(engine, session_id=f"m{i}{j}", ref=f"m{i}{j}:t", folder=str(repo), surface=SB.SURFACE_CODE,
                    tool=SB.TOOL_JARVIS, provider="ollama", model=model)
    for t in _tasks(engine, repo):
        R._VALID[(t.ref, t.commit)] = ""  # noqa: SLF001
    state = {"why": "", "reads": 0}

    def busy_reason(d, at, asked=None):
        state["reads"] += 1
        return state["why"]

    monkeypatch.setattr(NR, "busy_reason", busy_reason)
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    runs: list = []
    _fake_runs(monkeypatch, engine, runs, after=lambda: state.update(why="Iron Jarvis is working"))
    got = asyncio.run(R.night_pass(_d(engine, tmp_path, [str(repo)]), now=NIGHT))
    assert len(runs) == 1 and got["ran"] == 1, runs
    assert got["held"][-1] == "Iron Jarvis is working"
    assert state["reads"] >= 3  # the look, the first test, the next one


def test_idle_is_read_again_after_a_change_is_checked(tmp_path, engine, monkeypatch):
    """Checking a change runs the folder's own check twice; a chat used
    meanwhile holds the test that would follow."""
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _repo_with(tmp_path, engine, 1)
    R._TASKS.clear()  # noqa: SLF001
    R._VALID.clear()  # noqa: SLF001
    state = {"why": ""}
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: state["why"])

    def validate(task, root, stopped=None):
        state["why"] = "a chat was used in the last 30 minutes"
        return ""

    monkeypatch.setattr(R, "validate", validate)
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    runs: list = []
    _fake_runs(monkeypatch, engine, runs)
    got = asyncio.run(R.night_pass(_d(engine, tmp_path, [str(repo)]), now=NIGHT))
    assert runs == [] and got["held"][-1] == "a chat was used in the last 30 minutes"


def test_at_the_cap_no_check_command_is_started(tmp_path, engine, monkeypatch):
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _repo_with(tmp_path, engine, 1)
    for i in range(R.RUNS_A_NIGHT):
        assert R.claim(engine, _task(str(tmp_path / "other"), f"o:{i}"), "ollama", "qwen3", version="1",
                       night=NIGHT_KEY)[0]
    R._VALID.clear()  # noqa: SLF001
    checked: list = []
    monkeypatch.setattr(R, "validate", lambda task, root, stopped=None: checked.append(task.ref) or "")
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    got = asyncio.run(R.night_pass(_d(engine, tmp_path, [str(repo)]), now=NIGHT))
    assert checked == [] and got["ran"] == 0
    assert got["held"][-1] == f"tonight's {R.RUNS_A_NIGHT} tests are done"


def test_one_new_change_is_checked_a_look(tmp_path, engine, monkeypatch):
    """Each check runs the folder's own check command twice: a look checks
    one new change, the next look the next one."""
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _repo_with(tmp_path, engine, 3)
    R._TASKS.clear()  # noqa: SLF001
    R._VALID.clear()  # noqa: SLF001
    checked: list = []

    def validate(task, root, stopped=None):
        checked.append(task.ref)
        return "the check does not pass on the kept change (the check ended with exit code 1)"

    monkeypatch.setattr(R, "validate", validate)
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    asyncio.run(R.night_pass(_d(engine, tmp_path, [str(repo)]), now=NIGHT))
    assert checked == ["s0:t1"]


def test_an_older_local_only_change_never_holds_the_models_others(tmp_path, engine, monkeypatch):
    """The oldest change was kept Local only and the model runs off the
    network: that change is skipped, the model's next one runs."""
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _repo_with(tmp_path, engine, 2, provider="anthropic", model="claude-x", local_only=(0,))
    for t in _tasks(engine, repo):
        R._VALID[(t.ref, t.commit)] = ""  # noqa: SLF001
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "_pays", lambda *a: False)
    monkeypatch.setattr(budget, "_account_refusal", lambda *a: "")
    runs: list = []
    _fake_runs(monkeypatch, engine, runs)
    got = asyncio.run(R.night_pass(_d(engine, tmp_path, [str(repo)]), now=NIGHT))
    assert [r[0] for r in runs] == ["s1:t1"], got
    assert got["held"] and got["held"][0].startswith("this work was Local only")


def test_copies_a_stopped_test_left_behind_are_swept_by_the_first_look(tmp_path, engine, monkeypatch):
    from iron_jarvis.harness_bench import bench

    monkeypatch.setattr(bench, "AGENT_RUNS_PARENT", tmp_path / "temp")
    monkeypatch.setattr(R, "_SWEPT", False)
    root = bench.agent_runs_root()
    left = root / "0123456789abcdef"
    (left / "work").mkdir(parents=True)
    (left / "work" / "calc.py").write_text(CALC, encoding="utf-8")
    # Its owner is gone: the marker names this process with another start time.
    (left / bench.OWNER_NAME).write_text(json.dumps({"pid": __import__("os").getpid(), "started": 1.0}),
                                         encoding="utf-8")
    live = bench.make_agent_root()  # a live process's own: never touched
    got = asyncio.run(R.night_pass(_d(engine, tmp_path), now=NIGHT))
    assert got == {"skipped": R.SKIP_OFF}
    assert not left.exists() and live.exists()


def test_the_nightly_test_keeps_its_own_cap_apart_from_the_reviews(tmp_path, monkeypatch):
    from iron_jarvis.improve import budget

    config = Config(home=tmp_path / "home", project_root=tmp_path)
    (tmp_path / "home").mkdir()
    platform = SimpleNamespace(config=config, providers=None)
    monkeypatch.setattr(budget, "_pays", lambda *a: False)
    monkeypatch.setattr(budget, "_account_refusal", lambda *a: "")
    budget.reset()
    try:
        for _ in range(budget.cap_of(config)):
            budget.count(config.home, "n-28c")
        assert budget.may_spend(platform, provider="ollama", model="qwen3", night="n-28c").startswith(
            "tonight's limit of")
        assert budget.may_spend(platform, provider="ollama", model="qwen3", night="n-28c", tally=False) == ""
    finally:
        budget.reset()


def test_the_switch_is_offered_only_where_a_model_can_be_tested(tmp_path, engine, monkeypatch):
    from iron_jarvis.harness import scoreboard_panel as SP
    from iron_jarvis.improve import budget

    monkeypatch.setattr(budget, "_pays", lambda platform, p, m: p == "anthropic")
    platform = SimpleNamespace(engine=engine, config=Config(home=tmp_path / "home", project_root=tmp_path),
                               providers=None)
    R._TASKS.clear()  # noqa: SLF001
    # Build › Code's tools only.
    tools_only = str(tmp_path / "tools-only")
    SB.note(engine, session_id="a", ref="a:t", folder=tools_only, surface=SB.SURFACE_TOOL, tool="claude-code",
            provider="anthropic", model="opus", verdict=SB.KEPT, how=SB.HOW_COMMITTED)
    got = SP.panel(engine, tools_only, platform=platform)["nightly"]
    assert (got["offered"], got["why"], got["note"]) == (False, R.CANNOT_NO_MODEL, "")
    # A Chat › Code model that bills per use.
    (tmp_path / "pay").mkdir()
    pay, _ = make_repo(tmp_path / "pay")
    kept_piece(engine, pay, sid="p1", provider="anthropic", model="claude-x")
    got = SP.panel(engine, str(pay), platform=platform)["nightly"]
    assert (got["offered"], got["why"], got["note"]) == (False, R.CANNOT_PAY, "")
    # A model that may be tested, but no kept change makes a task.
    (tmp_path / "none").mkdir()
    none, _ = make_repo(tmp_path / "none")
    kept_piece(engine, none, sid="n1", ended="2026-12-01T12:00:00")
    got = SP.panel(engine, str(none), platform=platform)["nightly"]
    assert (got["offered"], got["why"]) == (False, R.CANNOT_NO_TASK)
    # A usable change: offered, the note names the model and what a night may use.
    (tmp_path / "ok").mkdir()
    ok, _ = make_repo(tmp_path / "ok")
    kept_piece(engine, ok, sid="k1")
    got = SP.panel(engine, str(ok), platform=platform)["nightly"]
    assert (got["offered"], got["why"], got["on"]) == (True, "", False)


#: The review's probe_panel folder: before the kept change, work on app.py
#: committed alone (the change's parent), then a Chat › Code reply asked to
#: add mul whose kept change (calc.py and its test) passed its check.
TEST_CALC2 = TEST_CALC + TEST_MUL.replace("from calc import mul\n\n\n", "\nfrom calc import mul\n\n\n")


@pytest.mark.parametrize("case", ["kept", "mixed", "unread"])
def test_a_folder_whose_kept_changes_were_set_aside_says_the_real_reason(tmp_path, engine, monkeypatch, case):
    """``kept``: the review's probe, a Build › Code reply the day before kept
    before the change's parent was made: the switch is offered. ``mixed``:
    the same reply not decided, its files not on record, so the change may
    hold it: the panel, chat's record answer and the night each say so, never
    that no such change exists. ``unread``: more work before the change than
    one read takes: each says that work could not all be read yet."""
    from iron_jarvis.harness import scoreboard_panel as SP
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR
    from iron_jarvis.settings import records_scoreboard as RS

    monkeypatch.setattr(budget, "_pays", lambda platform, p, m: False)
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-11-20T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER,
                                          "app.py": "x = 1\n"})
    if case in ("kept", "mixed"):
        with session_scope(engine) as db:
            db.add(SB.CodingOutcome(
                folder_key=SB.folder_key(str(repo)), folder=str(repo), session_id="b1", ref="b1:u1",
                surface=SB.SURFACE_TOOL, unit=SB.UNIT_REPLY, tool="claude-code", provider="anthropic", model="claude",
                verdict=SB.KEPT if case == "kept" else "", how=SB.HOW_COMMITTED if case == "kept" else "",
                created_at=datetime(2026, 11, 30, 12, 0, 0)))
            db.commit()
    commit(repo, "2026-11-30T12:30:00Z", {"app.py": "x = 2\n"})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_calc.py": TEST_CALC2})
    two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_calc.py"), "2026-12-01T10:00:00")],
                      sid="s1")
    if case == "unread":
        two_reply_session(engine, repo, [("t1", "Write a README.", ("README.md",), "2026-12-01T10:20:00"),
                                         ("t2", "Make the README longer.", ("README.md",), "2026-12-01T10:40:00")],
                          sid="s3")
        monkeypatch.setattr(R, "OTHERS_READ", 2)
    config = Config(home=tmp_path / "home", project_root=tmp_path)
    config.nightly_test_folders = [str(repo)]
    platform = SimpleNamespace(engine=engine, config=config, providers=None)
    got = SP.panel(engine, str(repo), platform=platform)["nightly"]
    if case == "kept":
        assert (got["offered"], got["why"]) == (True, "")
        return
    cannot, why = (R.CANNOT_MIXED, R.WHY_MIXED) if case == "mixed" else (R.CANNOT_UNREAD, R.WHY_UNREAD)
    assert (got["offered"], got["why"]) == (False, cannot)
    told = RS.report(platform, None, str(repo), "", phone=False, withhold=False, settle=False)
    assert cannot in [ln.strip() for ln in told.output.splitlines()], told.output
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    assert asyncio.run(R.night_pass(SimpleNamespace(platform=platform), now=NIGHT)) == {
        "ran": 0, "passed": 0, "held": []}
    assert SP.panel(engine, str(repo), platform=platform)["nightly"]["last"] == (
        f"No test ran here on the night of {NIGHT_KEY}: {why}.")
    assert "given again to ollama/qwen3," in got["note"]
    assert f"At most {R.RUNS_A_NIGHT} tests a night, each at most {R.REQUESTS_A_TEST} requests" in got["note"]
    assert "not in a sealed room" in got["note"]


def test_a_night_with_no_test_says_why_under_the_switch_and_in_chat(tmp_path, engine, monkeypatch):
    from iron_jarvis.harness import scoreboard_panel as SP
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR
    from iron_jarvis.settings import records_scoreboard as RS

    repo, _ = make_repo(tmp_path)
    kept_piece(engine, repo)
    R._TASKS.clear()  # noqa: SLF001
    d = _d(engine, tmp_path, [str(repo)])
    platform = SimpleNamespace(engine=engine, config=d.platform.config, providers=None)

    def last() -> str:
        return SP.panel(engine, str(repo), platform=platform)["nightly"]["last"]

    # A look the PC was busy for says so.
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "Iron Jarvis is working")
    assert asyncio.run(R.night_pass(d, now=NIGHT)) == {"skipped": "Iron Jarvis is working"}
    assert last() == f"No test ran here on the night of {NIGHT_KEY}: Iron Jarvis is working."
    # A model that bills per use: the newest reason, naming the model.
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "Ollama bills per use, and the night review never spends money")
    asyncio.run(R.night_pass(d, now=NIGHT))
    want = (f"No test ran here on the night of {NIGHT_KEY}: Ollama bills per use, and the nightly test never "
            "spends money (ollama/qwen3).")
    assert last() == want
    told = RS.report(platform, None, str(repo), "", phone=False, withhold=False, settle=False)
    assert want in [ln.strip() for ln in told.output.splitlines()], told.output
    # A test graded later that night: nothing more to say.
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    for t in _tasks(engine, repo):
        R._VALID[(t.ref, t.commit)] = ""  # noqa: SLF001
    _fake_runs(monkeypatch, engine, [])
    assert asyncio.run(R.night_pass(d, now=NIGHT))["ran"] == 1
    assert last() == ""
    # Off: chat says nothing about it.
    d.platform.config.nightly_test_folders = []
    told = RS.report(platform, None, str(repo), "", phone=False, withhold=False, settle=False)
    assert "No test ran here" not in told.output


def test_the_settings_row_states_what_a_night_may_use():
    from iron_jarvis.settings.schema import BY_KEY

    row = BY_KEY["nightly_test_folders"]
    assert f"At most {R.RUNS_A_NIGHT} tests a night, each at most {R.REQUESTS_A_TEST} requests" in row.help
    assert "own, apart from the night review's" in row.help


def test_a_model_a_paired_computer_stopped_sharing_is_named_not_called_pay_per_use(tmp_path, engine, monkeypatch):
    """Next leaps 42-a: the only model here was one a paired computer shared
    and no longer does; the cost readers call it billed per use, which is
    untrue. The switch's line says what really happened."""
    from iron_jarvis.harness import scoreboard_panel as SP
    from iron_jarvis.providers import egress

    monkeypatch.setattr(egress, "peer_gone_name", lambda p, manager=None: "desk" if p == "fleet-desk" else "")
    platform = SimpleNamespace(engine=engine, config=Config(home=tmp_path / "home", project_root=tmp_path),
                               providers=None)
    R._TASKS.clear()  # noqa: SLF001
    repo, _ = make_repo(tmp_path)
    kept_piece(engine, repo, provider="fleet-desk", model="qwen3")
    got = SP.panel(engine, str(repo), platform=platform)["nightly"]
    assert (got["offered"], got["why"]) == (
        False, "Nothing here can be tested at night: desk no longer shares its models with this computer.")


# --------------------------------------------------------------------------- #
# review round 3: the stops during a test reach it from the night look; a
# step that raises is said and the look moves on; one change is drawn once
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("why", ["account", "stopped"])
def test_a_stop_during_a_test_reaches_it_from_the_night_look(tmp_path, engine, monkeypatch, why):
    """The night look starts the account watch beside the test and hands the
    test its ``stop()``: an account that comes near its limit, or Emergency
    stop turned on, during the test is what the test reads."""
    import asyncio as _asyncio

    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _repo_with(tmp_path, engine, 1)
    for t in _tasks(engine, repo):
        R._VALID[(t.ref, t.commit)] = ""  # noqa: SLF001
    d = _d(engine, tmp_path, [str(repo)])
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    monkeypatch.setattr(R, "ACCOUNT_LOOK_S", 0.01)
    monkeypatch.setattr(budget, "_account_refusal",
                        lambda *a: "your account was at 80%" if why == "account" else "")
    seen: list = []

    async def fake_run(d_, task, provider, model, ref, *, stop):
        if why == "stopped":
            d.platform.config.autonomy_kill_switch = True
        said = ""
        for _ in range(500):  # bounded: about 5 seconds at most
            said = stop()
            if said:
                break
            await _asyncio.sleep(0.01)
        seen.append(said)
        R.finish(engine, ref, passed=None, why=said or "never stopped")
        return None, said or "never stopped"

    monkeypatch.setattr(R, "run_task", fake_run)
    got = asyncio.run(R.night_pass(d, now=NIGHT))
    want = {"account": R.WHY_ACCOUNT, "stopped": R.WHY_STOPPED}[why]
    assert seen == [want] and got["ran"] == 1, (seen, got)
    assert R.last_line(d.platform.config, str(repo)) == (
        f"No test ran here on the night of {NIGHT_KEY}: a test ran but was not counted ({want}).")


def test_emergency_stop_during_a_changes_first_check_ends_the_look_at_once(tmp_path, engine, monkeypatch):
    """Checking a new change runs the folder's own check: Emergency stop
    turned on while it runs kills it, the look ends, and the change is not
    marked unusable."""
    import sys
    import time

    import psutil

    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    pid_file = tmp_path / "pid.txt"
    sleeper = (f'"{sys.executable}" -c "import os, pathlib, time; '
               f"pathlib.Path(r'{pid_file}').write_text(str(os.getpid())); time.sleep(8)\"")
    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo, command=sleeper)
    R._TASKS.clear()  # noqa: SLF001
    R._VALID.clear()  # noqa: SLF001
    d = _d(engine, tmp_path, [str(repo)])
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    runs: list = []
    _fake_runs(monkeypatch, engine, runs)

    def press() -> None:
        for _ in range(3000):  # bounded: about 30 seconds at most
            if pid_file.exists():
                d.platform.config.autonomy_kill_switch = True
                return
            time.sleep(0.01)

    presser = threading.Thread(target=press, daemon=True)
    presser.start()
    got = asyncio.run(R.night_pass(d, now=NIGHT))
    presser.join(10)
    assert runs == [] and got["held"][-1] == R.SKIP_STOPPED, got
    (task,) = _tasks(engine, repo)
    assert (task.ref, task.commit) not in R._VALID  # noqa: SLF001 — a stop is never the task's reason
    try:
        psutil.Process(int(pid_file.read_text())).wait(timeout=10)  # its tree was killed
    except psutil.NoSuchProcess:
        pass


def _add(repo: Path, when: str, files: dict) -> None:
    """A commit of exactly ``files`` (nothing else in the index moves)."""
    from tests.test_scoreboard_replay_task import write

    for rel, text in files.items():
        write(repo, rel, text)
    git(repo, "add", "--", *files)
    git(repo, "commit", "-q", "-m", "change", when=when)


def test_a_change_whose_folder_cannot_be_copied_is_said_and_the_look_moves_on(tmp_path, engine, monkeypatch):
    """The older change's folder holds a link that points outside it (as a
    repository made elsewhere can): its copy is refused, the reason is kept
    as that change's and said under the switch, and the next look tests the
    next change."""
    import subprocess

    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-12-01T08:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER})
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input="../../shared/settings.txt",
                          capture_output=True, text=True, check=True).stdout.strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},docs/shared-settings.txt")
    git(repo, "commit", "-q", "-m", "link", when="2026-12-01T08:30:00Z")
    code = CALC
    for i, (day, link) in enumerate((("02", True), ("03", False))):
        if not link:
            git(repo, "rm", "-q", "--cached", "docs/shared-settings.txt")
            git(repo, "commit", "-q", "-m", "no link", when=f"2026-12-{day}T09:00:00Z")
        code += f"\n\ndef f{i}(x):\n    return x + {i + 1}\n"
        test = (f"from calc import f{i}\n\n\ndef test_f{i}_adds_its_own_number_to_what_it_is_given():\n"
                f"    assert f{i}(10) == {11 + i}, \"the function number {i} should add {i + 1} to ten\"\n")
        _add(repo, f"2026-12-{day}T11:00:00Z", {"calc.py": code, f"tests/test_f{i}.py": test})
        kept_piece(engine, repo, sid=f"s{i}", files=("calc.py", f"tests/test_f{i}.py"),
                   ended=f"2026-12-{day}T10:30:00", request=f"Add f{i} to calc.py.")
    R._TASKS.clear()  # noqa: SLF001
    R._VALID.clear()  # noqa: SLF001
    d = _d(engine, tmp_path, [str(repo)])
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    runs: list = []
    _fake_runs(monkeypatch, engine, runs)
    first = asyncio.run(R.night_pass(d, now=NIGHT))
    assert first["ran"] == 0 and runs == [], first
    said = R.last_line(d.platform.config, str(repo))
    assert said == (f"No test ran here on the night of {NIGHT_KEY}: the changes kept here could not be used "
                    "(the folder's files could not be copied for a test: docs/shared-settings.txt is a link "
                    "that points outside the folder)."), said
    second = asyncio.run(R.night_pass(d, now=NIGHT))
    assert [r[0] for r in runs] == ["s1:t1"] and second["ran"] == 1, second


def test_a_check_that_cannot_be_run_is_kept_as_the_tasks_reason(tmp_path, engine, monkeypatch):
    """Something the check needs raises: the change is unusable, said in
    plain words and kept, never raised into the look."""
    from iron_jarvis.harness import main_env

    repo, _shas = make_repo(tmp_path)
    kept_piece(engine, repo)
    task = only_task(engine, repo)
    R._VALID.clear()  # noqa: SLF001

    def broken(*a, **k):
        raise KeyError("a broken record of the folder's own setup")

    monkeypatch.setattr(main_env, "find", broken)
    assert R.validate(task, tmp_path / "v") == R.WHY_CHECK_BROKE
    assert R._VALID[(task.ref, task.commit)] == R.WHY_CHECK_BROKE  # noqa: SLF001


def test_a_folder_whose_look_fails_is_said_and_the_next_folder_is_still_looked_at(tmp_path, engine, monkeypatch):
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    bad = str(tmp_path / "broken-folder")
    repo = _repo_with(tmp_path, engine, 1)
    for t in _tasks(engine, repo):
        R._VALID[(t.ref, t.commit)] = ""  # noqa: SLF001
    real = R.models_of

    def models_of(engine_, key):
        if key == SB.folder_key(bad):
            raise RuntimeError("a read that failed")
        return real(engine_, key)

    monkeypatch.setattr(R, "models_of", models_of)
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    runs: list = []
    _fake_runs(monkeypatch, engine, runs)
    d = _d(engine, tmp_path, [bad, str(repo)])
    got = asyncio.run(R.night_pass(d, now=NIGHT))
    assert got["ran"] == 1 and [r[0] for r in runs] == ["s0:t1"], got
    assert R.last_line(d.platform.config, bad) == f"No test ran here on the night of {NIGHT_KEY}: {R.WHY_LOOK_BROKE}."


def test_a_change_drawn_through_one_piece_is_never_drawn_again_through_another(tmp_path, engine, monkeypatch):
    """One kept change is one task: drawn once for a model and version, it is
    never drawn again through another reply's piece."""
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR

    repo = _repo_with(tmp_path, engine, 1)
    (task,) = _tasks(engine, repo)
    R._VALID[(task.ref, task.commit)] = ""  # noqa: SLF001
    other = R.ReplayTask(**{**task.__dict__, "ref": "s9:t1"})
    assert R.claim(engine, other, "ollama", "qwen3", version=SB._version(), night="2026-12-09")[0]  # noqa: SLF001
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    monkeypatch.setattr(budget, "may_spend", lambda *a, **k: "")
    runs: list = []
    _fake_runs(monkeypatch, engine, runs)
    d = _d(engine, tmp_path, [str(repo)])
    got = asyncio.run(R.night_pass(d, now=NIGHT))
    assert runs == [] and got["ran"] == 0, got
    assert R.last_line(d.platform.config, str(repo)) == f"No test ran here on the night of {NIGHT_KEY}: {R.WHY_ALL_DRAWN}."


#: Review round 7: a git read that fails while the kept change is looked for
#: (``{case: (which read fails, its answer, the words)}``): the read of the
#: commits after the reply, the same read for the session's first kept
#: reply, the folder's own top. A folder git says is no repository has no
#: such change.
_TIMED_OUT = SimpleNamespace(code=-1, out="", err="", timed_out=True, stdout=b"")
_LOCKED = SimpleNamespace(code=128, out="", err="fatal: Unable to create 'index.lock': File exists.", timed_out=False,
                          stdout=b"")
_NOT_A_REPO = SimpleNamespace(code=128, out="", err="fatal: not a git repository (or any of the parent "
                              "directories): .git", timed_out=False, stdout=b"")
_DUBIOUS = SimpleNamespace(code=128, out="", err="fatal: detected dubious ownership in repository at 'shop'",
                           timed_out=False, stdout=b"")
GIT_FAILS = {
    "log_of_the_change": (lambda a: "--reverse" in a, _LOCKED, "unread"),
    "log_of_the_first_reply": (lambda a: "--reverse" in a and a[-1] == ":(literal)calc.py", _TIMED_OUT, "unread"),
    "top_of_the_folder": (lambda a: "--show-toplevel" in a, _TIMED_OUT, "unread"),
    "not_a_repository": (lambda a: "--show-toplevel" in a, _NOT_A_REPO, "none"),
    # the last review: git refused the folder for ANOTHER reason (code 128 too)
    "top_refused_for_another_reason": (lambda a: "--show-toplevel" in a, _DUBIOUS, "unread"),
}


@pytest.mark.parametrize("case", sorted(GIT_FAILS))
def test_a_git_read_that_failed_is_said_as_not_all_read_never_as_no_such_change(tmp_path, engine, monkeypatch,
                                                                              case):
    """A folder whose kept change makes a task (offered while git answers);
    one git read fails (timed out, a lock held): the panel, chat's record
    answer and the night say it could not all be read and is looked at
    again, never that no such change exists. ``not_a_repository``: git
    says the folder is none, so no such change exists here."""
    from iron_jarvis.harness import scoreboard_panel as SP
    from iron_jarvis.improve import budget
    from iron_jarvis.improve import night_review as NR
    from iron_jarvis.settings import records_scoreboard as RS
    from tests.test_scoreboard_replay_task import CARRY_ON

    monkeypatch.setattr(budget, "_pays", lambda platform, p, m: False)
    repo = tmp_path / "shop"
    repo.mkdir()
    git(repo, "init", "-q")
    commit(repo, "2026-11-20T09:00:00Z", {"calc.py": CALC, "tests/test_calc.py": TEST_CALC, "run_tests.py": RUNNER})
    commit(repo, "2026-12-01T11:00:00Z", {"calc.py": CALC_MUL, "tests/test_calc.py": TEST_CALC2})
    if case == "log_of_the_first_reply":
        # The session's first kept reply (calc.py) failed its check; the one
        # after the daemon's carry-on (its test) passed: one commit kept both.
        two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py",), "2026-12-01T10:00:00"),
                                         ("t2", CARRY_ON, ("tests/test_calc.py",), "2026-12-01T10:20:00")],
                          sid="s1")
        with session_scope(engine) as db:
            row = db.exec(select(SB.CodingOutcome).where(SB.CodingOutcome.ref == "s1:t1")).one()
            row.checked = SB.CHECK_FAILED
            db.add(row)
            db.commit()
    else:
        two_reply_session(engine, repo, [("t1", REQUEST, ("calc.py", "tests/test_calc.py"), "2026-12-01T10:00:00")],
                          sid="s1")
    config = Config(home=tmp_path / "home", project_root=tmp_path)
    config.nightly_test_folders = [str(repo)]
    platform = SimpleNamespace(engine=engine, config=config, providers=None)
    assert SP.panel(engine, str(repo), platform=platform)["nightly"]["offered"] is True  # git answering
    R._TASKS.clear()  # noqa: SLF001
    R._COMMITS.clear()  # noqa: SLF001
    fails, answer, reason = GIT_FAILS[case]
    real = R._git  # noqa: SLF001
    monkeypatch.setattr(R, "_git", lambda args, cwd, **kw: answer if fails(args) else real(args, cwd, **kw))
    cannot, why = (R.CANNOT_UNREAD, R.WHY_UNREAD) if reason == "unread" else (R.CANNOT_NO_TASK, R.WHY_NO_TASK)
    got = SP.panel(engine, str(repo), platform=platform)["nightly"]
    assert (got["offered"], got["why"]) == (False, cannot)
    assert R._TASKS and all(v[1] != R._FOREVER for v in R._TASKS.values())  # noqa: SLF001 — read again later
    told = RS.report(platform, None, str(repo), "", phone=False, withhold=False, settle=False)
    assert cannot in [ln.strip() for ln in told.output.splitlines()], told.output
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    assert asyncio.run(R.night_pass(SimpleNamespace(platform=platform), now=NIGHT)) == {
        "ran": 0, "passed": 0, "held": []}
    assert SP.panel(engine, str(repo), platform=platform)["nightly"]["last"] == (
        f"No test ran here on the night of {NIGHT_KEY}: {why}.")
