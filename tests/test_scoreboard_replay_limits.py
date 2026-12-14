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
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.core.config import Config
from iron_jarvis.core.db import session_scope
from iron_jarvis.harness import scoreboard as SB
from iron_jarvis.harness_bench import replay as R
from iron_jarvis.harness_bench import replay_folders as RF
from tests.test_scoreboard_replay_task import engine, kept_piece, make_repo  # noqa: F401 — the fixture

NIGHT = datetime(2026, 12, 10, 23, 30)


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

    async def go():
        on = await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": folder, "on": True})
        again = await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": folder, "on": True})
        undo = await asgi(app, "POST", f"/undo/{on[1]['action_id']}", {})
        bad = await asgi(app, "POST", "/build/scoreboard/nightly", {"folder": "shop", "on": True})
        return on, again, undo, bad

    on, again, undo, bad = asyncio.run(go())
    assert on[0] == 200 and on[1]["on"] is True and on[1]["action_id"], on
    # Already on: nothing changed, nothing to undo.
    assert again[0] == 200 and again[1]["on"] is True and again[1]["action_id"] == "", again
    assert undo[0] == 200, undo
    assert app.state.platform.config.nightly_test_folders == []
    assert bad[0] == 400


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

    def may_spend(platform, *, provider, model, account="", local_only=False, night=""):
        asked.append((provider, model, local_only))
        return "this work was Local only, and Anthropic runs off this network, so nothing was sent"

    monkeypatch.setattr(budget, "may_spend", may_spend)
    monkeypatch.setattr(NR, "busy_reason", lambda d, at, asked=None: "")
    R._TASKS.clear()  # noqa: SLF001
    got = asyncio.run(R.night_pass(_d(engine, tmp_path, [str(repo)]), now=NIGHT))
    assert asked == [("anthropic", "claude-x", True)]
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


def test_two_claims_at_the_caps_edge_never_both_win(tmp_path, engine):
    folder = str(tmp_path / "shop")
    assert R.claim(engine, _task(folder, "s:0"), "ollama", "qwen3", version="1", night="n", cap=2)[0]
    start = threading.Barrier(2)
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
