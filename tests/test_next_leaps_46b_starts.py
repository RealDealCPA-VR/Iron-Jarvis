"""Next leaps 46-b (R3.31): where the look ahead is asked, and where it is said.

* Tonight (``harness/night_forecast.decide`` and the night pass): a task with
  no account of its own starts on another account of its group when its own
  would run out, and its row says so; a task the user gave an account is
  HELD, its row saying why, until the owner presses Start anyway or Wait for
  the reset; the tasks after a held one go on; nothing known says nothing.
* A coding session's FIRST reply (``routes/build.first_reply_forecast``): on
  the Default nobody picked it starts on another account of the group, and
  its question (the session's first line) says so; an account the user
  picked is never moved.

The end-to-end tests run on the account manager stand-in (``tests/fixtures/
fake_iron_proxy_v1301``) with the subscription-CLI doubles: every account is
seeded, nothing reads or changes a real account.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import build as build_routes
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_forecast as NF
from iron_jarvis.harness import sessions as S
from iron_jarvis.providers import forecast as F
from tests.test_build_account_turns_v1368 import _finish, _only_pinned, _session, _turn
from tests.test_build_accounts_v1368 import Behaviour, enable, iso, isolate, make_fake, wire_doubles
from tests.test_build_git_v1375 import make_repo
from tests.test_build_sessions_v1367 import asgi, messages_of, setup_of
from tests.test_next_leaps_46b_forecast import (  # noqa: F401 — the engine fixture
    FOLDER,
    NOW,
    Svc,
    at,
    engine,
    platform,
    seed_night_tasks,
    seed_rate,
    two_accounts,
    window,
)
from tests.test_night_shift_review_v1398 import _ended, _queue, _task

pytestmark = pytest.mark.usefixtures("no_network")


def night_platform(engine, svc, groups=None):
    p = platform(engine, svc, groups)
    p.config.default_provider = "claude-cli"
    p.config.default_model = "claude-sonnet-4-5"
    return p


def task(**extra):
    return {"id": "t-1", "folder": FOLDER, "words": "tidy the site", "account": "", **extra}


@pytest.fixture()
def seeded(engine):
    # The idea's first example: the task needs 40% of a 5-hour window;
    # Account A has 25% left, Account B 80%.
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    return engine


# --------------------------------------------------------------------------- #
# Tonight: what the night pass does with one queued task
# --------------------------------------------------------------------------- #


def test_a_task_with_no_account_of_its_own_starts_on_another_account_of_its_group(seeded):
    p = night_platform(seeded, Svc(*two_accounts()), {"Work": ["acct-a", "acct-b"]})
    plan = NF.decide(p, task(), NOW)
    assert plan.kind == NF.MOVE and plan.account == "acct-b"
    assert plan.keep["moved"] is True and plan.keep["to"] == "acct-b" and plan.keep["to_name"] == "Account B"
    assert plan.keep["words"].endswith("Account A has 25% left (measured 3 minutes ago). Starting on Account B.")
    assert plan.line["toName"] == "Account B" and plan.line["group"] == "Work"


def test_a_task_the_user_gave_an_account_is_held_and_never_moved(seeded):
    p = night_platform(seeded, Svc(*two_accounts()), {"Work": ["acct-a", "acct-b"]})
    plan = NF.decide(p, task(account="acct-a"), NOW)
    assert plan.kind == NF.HOLD and plan.account == ""
    assert plan.keep["held"] is True and plan.keep["resets_at"] == at(160)
    assert plan.keep["words"].endswith("so it will likely run out about halfway. It resets at 3:40 PM.")
    assert "Account B" not in plan.keep["words"]


def test_another_groups_account_is_never_a_place_to_start(seeded):
    # Account B has room, but it is in another group: held, never moved.
    p = night_platform(seeded, Svc(*two_accounts()), {"Work": ["acct-a"], "Other": ["acct-b"]})
    plan = NF.decide(p, task(), NOW)
    assert plan.kind == NF.HOLD and plan.account == ""


def test_a_held_task_waits_quietly_and_starts_once_it_fits(seeded):
    svc = Svc(*two_accounts())
    p = night_platform(seeded, svc, {"Work": ["acct-a"]})
    first = NF.decide(p, task(), NOW)
    assert first.kind == NF.HOLD
    # Still short on the next pass: skipped, its words not written again.
    again = NF.decide(p, task(forecast=first.keep), NOW + timedelta(minutes=1))
    assert again.kind == NF.SKIP and again.keep is None
    # The window moved (a new read): it fits now, it starts and its words go.
    svc.states["acct-a"] = {"status": "ready", "windows": [window(10.0)]}
    fits = NF.decide(p, task(forecast=first.keep), NOW + timedelta(minutes=2))
    assert fits.kind == NF.START and fits.keep == {}


def test_start_anyway_and_wait_for_the_reset_are_the_owners_presses(seeded):
    p = night_platform(seeded, Svc(*two_accounts()), {"Work": ["acct-a"]})
    held = NF.decide(p, task(account="acct-a"), NOW).keep
    anyway = NF.decide(p, task(account="acct-a", forecast={**held, "choice": N.CHOICE_ANYWAY}), NOW)
    assert anyway.kind == NF.START and anyway.account == "" and anyway.keep == {}
    waiting = {**held, "choice": N.CHOICE_WAIT}
    before = NF.decide(p, task(account="acct-a", forecast=waiting), NOW + timedelta(minutes=159))
    assert before.kind == NF.SKIP
    after = NF.decide(p, task(account="acct-a", forecast=waiting), NOW + timedelta(minutes=161))
    assert after.kind == NF.START and after.keep == {}


def test_local_only_and_tried_on_several_models_are_never_looked_at(seeded):
    p = night_platform(seeded, Svc(*two_accounts()), {"Work": ["acct-a", "acct-b"]})
    for t in (task(local_only=True), task(try_on=[{"provider": "claude-cli", "model": "m"}])):
        plan = NF.decide(p, t, NOW)
        assert plan.kind == NF.START and plan.keep is None and plan.line is None


def test_fewer_than_three_finished_tasks_says_nothing(engine):
    seed_night_tasks(engine, [20_000, 20_000])
    seed_rate(engine, "acct-a", 2.0)
    p = night_platform(engine, Svc(*two_accounts()), {"Work": ["acct-a", "acct-b"]})
    plan = NF.decide(p, task(), NOW)
    assert plan.kind == NF.START and plan.keep is None and plan.line is None


# --------------------------------------------------------------------------- #
# Tonight: the night pass, the row and the two presses
# --------------------------------------------------------------------------- #


@pytest.fixture()
def tonight(tmp_path, monkeypatch):
    """An app whose night window is open at the injected clock, with a stand-in
    account manager and a night pass whose starts are recorded (no session is
    made)."""
    monkeypatch.setattr(N, "CLOCK", lambda: NOW)
    app = create_app(str(tmp_path / "home"))
    cfg = app.state.platform.config
    cfg.night_window_start, cfg.night_window_end = "12:00", "18:00"
    cfg.default_provider, cfg.default_model = "claude-cli", "claude-sonnet-4-5"
    cfg.account_groups = {"Work": ["acct-a"], "Other": ["acct-b"]}
    app.state.platform.iron_proxy = Svc(*two_accounts())
    started: list[tuple[str, str]] = []

    async def fake_start(d, t, plan=None):
        started.append((t["id"], getattr(plan, "kind", "")))
        await asyncio.to_thread(N.cancel_queued, d.platform.engine, t["id"])
        night_routes._release(d, t["id"])
        return True

    monkeypatch.setattr(night_routes, "start_task", fake_start)
    return SimpleNamespace(app=app, started=started, tmp=tmp_path)


async def test_a_held_task_says_why_on_its_row_and_the_tasks_after_it_go_on(tonight, monkeypatch):
    app = tonight.app
    engine = app.state.platform.engine
    short = await _queue(app, make_repo(tonight.tmp / "site"), "HELD: tidy the site")
    other = await _queue(app, make_repo(tonight.tmp / "notes"), "NEXT: sort the notes")
    seed_night_tasks(engine, [20_000] * 6, folder=short["folder"])
    seed_rate(engine, "acct-a", 2.0)
    with session_scope(engine) as db:
        row = db.get(N.NightTaskRecord, short["id"])
        row.account = "acct-a"  # the user's own pick for this task
        db.add(row)
        db.commit()
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [other["id"]], out
    held = _task(app, short["id"])
    assert held["state"] == N.QUEUED
    assert held["forecast"]["held"] is True and "choice" not in held["forecast"]
    assert held["forecast"]["words"].endswith("so it will likely run out about halfway. It resets at 3:40 PM.")
    status, listed = await asgi(app, "GET", "/build/night")
    assert status == 200
    assert next(t for t in listed["tasks"] if t["id"] == short["id"])["forecast"] == held["forecast"]
    # The next pass leaves it waiting for the owner, and says nothing new.
    await night_routes.night_pass(app.state.d)
    assert tonight.started == [(other["id"], NF.START)]

    # Start anyway: it starts on the next pass, on its own account.
    status, body = await asgi(app, "POST", f"/build/night/{short['id']}/forecast", {"choice": "anyway"})
    assert status == 200, body
    assert body["forecast"]["choice"] == "anyway"
    # A pass with every slot busy starts nothing, and the press is kept.
    real_hold = night_routes._hold
    monkeypatch.setattr(night_routes, "_hold", lambda d, task_id: False)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == []
    assert _task(app, short["id"])["forecast"]["choice"] == "anyway"
    monkeypatch.setattr(night_routes, "_hold", real_hold)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [short["id"]]
    assert tonight.started[-1] == (short["id"], NF.START)


async def test_wait_for_the_reset_starts_it_by_itself_after_the_reset(tonight, monkeypatch):
    app = tonight.app
    engine = app.state.platform.engine
    short = await _queue(app, make_repo(tonight.tmp / "site"), "HELD: tidy the site")
    seed_night_tasks(engine, [20_000] * 6, folder=short["folder"])
    seed_rate(engine, "acct-a", 2.0)
    await night_routes.night_pass(app.state.d)
    assert _task(app, short["id"])["forecast"]["held"] is True
    status, body = await asgi(app, "POST", f"/build/night/{short['id']}/forecast", {"choice": "wait"})
    assert status == 200 and body["forecast"]["choice"] == "wait", body
    await night_routes.night_pass(app.state.d)
    assert tonight.started == []
    monkeypatch.setattr(N, "CLOCK", lambda: NOW + timedelta(minutes=161))
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [short["id"]]


async def test_the_presses_are_refused_in_words_where_they_do_not_apply(tonight):
    app = tonight.app
    plain = await _queue(app, make_repo(tonight.tmp / "site"), "PLAIN: nothing known")
    status, body = await asgi(app, "POST", f"/build/night/{plain['id']}/forecast", {"choice": "anyway"})
    assert status == 409 and body["detail"] == N.FORECAST_NOT_HELD
    status, body = await asgi(app, "POST", f"/build/night/{plain['id']}/forecast", {"choice": "now"})
    assert status == 400 and body["detail"] == "Choose Start anyway or Wait for the reset."
    status, body = await asgi(app, "POST", "/build/night/no-such-task/forecast", {"choice": "wait"})
    assert status == 404


async def test_editing_a_held_task_clears_what_was_said(tonight):
    app = tonight.app
    engine = app.state.platform.engine
    short = await _queue(app, make_repo(tonight.tmp / "site"), "HELD: tidy the site")
    seed_night_tasks(engine, [20_000] * 6, folder=short["folder"])
    seed_rate(engine, "acct-a", 2.0)
    await night_routes.night_pass(app.state.d)
    assert _task(app, short["id"])["forecast"]["held"] is True
    status, body = await asgi(app, "PATCH", f"/build/night/{short['id']}", {"words": "HELD: tidy it all"})
    assert status == 200, body
    assert body["forecast"] == {}


# --------------------------------------------------------------------------- #
# end to end on the account manager stand-in
# --------------------------------------------------------------------------- #


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    yield from isolate(tmp_path, monkeypatch)


@pytest.fixture()
def manager(tmp_path, fake):
    f = make_fake(tmp_path)
    yield f
    f.stop()


def _windows(manager, *, work_used: float, spare_used: float) -> None:
    """Fresh reads (with their read times, as the account manager keeps
    them): Work Max and Spare, both Claude Code accounts."""
    manager.states["c-work"]["windows"] = [
        {"kind": "5h", "usedPercent": work_used, "windowMins": 300, "resetsAt": iso(9600),
         "source": "headers", "at": iso(-180)},
    ]
    manager.states["c-spare"]["status"] = "ready"
    manager.states["c-spare"]["windows"] = [
        {"kind": "5h", "usedPercent": spare_used, "windowMins": 300, "resetsAt": iso(9600),
         "source": "headers", "at": iso(-600)},
    ]


def _earlier_replies(engine, folder: str, tokens: int = 20_000, n: int = 3) -> None:
    """``n`` earlier coding replies in ``folder``, each ``tokens`` long."""
    with session_scope(engine) as db:
        for i in range(n):
            tid = S.create(engine, folder, f"earlier {i}").id
            db.add(AgentRun(session_id="chat", thread_id=tid, provider="claude-cli", model="m",
                            input_tokens=tokens, output_tokens=0,
                            created_at=datetime.now(timezone.utc) - timedelta(hours=i + 1)))
        db.commit()


async def _ready(app, manager, work, *, groups) -> None:
    await enable(app)
    status, body = await asgi(app, "PUT", "/settings/values", {"values": {"account_groups": groups}})
    assert status == 200, body
    _windows(manager, work_used=75.0, spare_used=20.0)
    await asyncio.to_thread(app.state.platform.iron_proxy.refresh_accounts)
    engine = app.state.platform.engine
    _earlier_replies(engine, str(work))
    for account in ("c-work", "c-spare"):
        for _ in range(4):
            F.fold(engine, account, "5h", 300, 2.0, now=datetime.now(timezone.utc))


@pytest.fixture()
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "app.py").write_text("x = 1\n", encoding="utf-8")
    return folder


async def test_a_new_sessions_first_reply_starts_on_another_account_of_its_group(tmp_path, manager, work,
                                                                                monkeypatch):
    app = create_app(str(tmp_path / "home"))
    wire_doubles(app, monkeypatch, Behaviour())
    await _ready(app, manager, work, groups={"Work": ["c-work", "c-spare"]})
    sid = await _session(app, work)
    assert setup_of(app, sid)["account"] == "c-work"
    assert setup_of(app, sid)[build_routes.ACCOUNT_BY] == build_routes.ACCOUNT_BY_DEFAULT
    await _turn(app, sid, "write the report", "fc-1")
    await _finish(app, "fc-1")
    setup = setup_of(app, sid)
    assert setup["account"] == "c-spare" and build_routes.ACCOUNT_BY not in setup
    _only_pinned(manager, "c-spare")
    first = messages_of(app, sid)[0]
    assert first["role"] == "user"
    assert first["forecast"]["to"] == "c-spare" and first["forecast"]["group"] == "Work"
    assert first["forecast"]["words"].startswith(
        "This task needs about 40% of a 5-hour window (estimated from the last 3 replies in this folder).")
    assert first["forecast"]["words"].endswith("Work Max has 25% left (measured 3 minutes ago). Starting on Spare.")
    # Only the first reply: the next one says nothing more — even with Spare
    # now short too (review note M14: on room the next reply had nothing to
    # say anyway, so the rule went unpinned here).
    _windows(manager, work_used=75.0, spare_used=75.0)
    await asyncio.to_thread(app.state.platform.iron_proxy.refresh_accounts)
    await _turn(app, sid, "and the summary", "fc-2")
    await _finish(app, "fc-2")
    assert "forecast" not in messages_of(app, sid)[2]
    assert setup_of(app, sid)["account"] == "c-spare"


async def test_an_account_the_user_picked_is_never_moved(tmp_path, manager, work, monkeypatch):
    app = create_app(str(tmp_path / "home"))
    wire_doubles(app, monkeypatch, Behaviour())
    await _ready(app, manager, work, groups={"Work": ["c-work", "c-spare"]})
    sid = await _session(app, work, account="c-work")
    assert build_routes.ACCOUNT_BY not in setup_of(app, sid)
    await _turn(app, sid, "write the report", "fp-1")
    await _finish(app, "fp-1")
    assert setup_of(app, sid)["account"] == "c-work"
    _only_pinned(manager, "c-work")
    words = messages_of(app, sid)[0]["forecast"]["words"]
    assert "Work Max has 25% left (measured 3 minutes ago), so it will likely run out about halfway." in words
    assert "Spare" not in words
    # Only the session's first reply: the next one says nothing more.
    await _turn(app, sid, "and the summary", "fp-2")
    await _finish(app, "fp-2")
    assert "forecast" not in messages_of(app, sid)[2]


async def test_a_session_that_would_move_out_of_its_group_stays_where_it_is(tmp_path, manager, work,
                                                                             monkeypatch):
    app = create_app(str(tmp_path / "home"))
    wire_doubles(app, monkeypatch, Behaviour())
    await _ready(app, manager, work, groups={"Work": ["c-work"], "Other": ["c-spare"]})
    sid = await _session(app, work)
    await _turn(app, sid, "write the report", "fg-1")
    await _finish(app, "fg-1")
    assert setup_of(app, sid)["account"] == "c-work"
    _only_pinned(manager, "c-work")
    assert "Spare" not in messages_of(app, sid)[0]["forecast"]["words"]


async def test_a_night_task_starts_on_another_account_of_its_group_and_its_row_says_so(tmp_path, manager,
                                                                                      monkeypatch):
    app = create_app(str(tmp_path / "home"))
    wire_doubles(app, monkeypatch, Behaviour())
    repo = make_repo(tmp_path / "site")
    await _ready(app, manager, repo, groups={"Work": ["c-work", "c-spare"]})
    now = datetime.now().astimezone()
    cfg = app.state.platform.config
    cfg.night_window_start = (now - timedelta(hours=1)).strftime("%H:%M")
    cfg.night_window_end = (now + timedelta(hours=1)).strftime("%H:%M")
    engine = app.state.platform.engine
    # The app's default model runs on Claude Code (the task names no model).
    cfg.default_provider, cfg.default_model = "claude-cli", "claude-sonnet-4-5"
    queued = await _queue(app, repo, "NIGHT: tidy the site")
    # The night's need: three finished night tasks in this folder.
    with session_scope(engine) as db:
        for i in range(3):
            began = datetime.now(timezone.utc) - timedelta(days=i + 1)
            db.add(N.NightTaskRecord(folder=queued["folder"], words=f"t{i}", state=N.DONE, thread_id=f"n-{i}",
                                     started_at=began, ended_at=began + timedelta(hours=1)))
            db.add(AgentRun(session_id="chat", thread_id=f"n-{i}", provider="claude-cli", model="m",
                            input_tokens=20_000, output_tokens=0, created_at=began + timedelta(minutes=5)))
        db.commit()
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [queued["id"]], out
    ended = await _ended(app, queued["id"], 60)
    assert ended["forecast"]["moved"] is True and ended["forecast"]["to"] == "c-spare"
    assert ended["forecast"]["words"].endswith("Starting on Spare.")
    # Review 4: the row (it stays on Tonight) says the read as a clock time;
    # the session's first line, a message, keeps the age it was said with.
    assert "Work Max has 25% left (measured at " in ended["forecast"]["words"], ended["forecast"]
    sid = ended["thread_id"]
    assert setup_of(app, sid)["account"] == "c-spare"
    _only_pinned(manager, "c-spare")
    assert messages_of(app, sid)[0]["forecast"]["to"] == "c-spare"
    assert messages_of(app, sid)[0]["forecast"]["words"].endswith(" ago). Starting on Spare.")


# --------------------------------------------------------------------------- #
# the first reply's look ahead, called directly
# --------------------------------------------------------------------------- #


def _direct(engine, setup):
    from iron_jarvis.harness import build_accounts as BA  # noqa: F401 — the snapshot reader

    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    _earlier_replies(engine, FOLDER)
    row = S.create(engine, FOLDER, "new", setup=setup)
    p = night_platform(engine, Svc(*two_accounts()), {"Work": ["acct-a", "acct-b"]})
    return p, row


def test_local_only_never_looks_ahead(engine):
    setup = {"account": "acct-a", "account_name": "Account A", "provider": "claude-cli",
             "account_by": "default", "local_only": True}
    p, row = _direct(engine, setup)
    assert build_routes.first_reply_forecast(p, row, row.id, S._setup(row), now=NOW) == (None, None)


def test_the_default_flag_survives_the_setup_whitelist_and_moves_once(engine):
    setup = {"account": "acct-a", "account_name": "Account A", "provider": "claude-cli",
             "account_by": "default"}
    p, row = _direct(engine, setup)
    kept = S._setup(row)
    assert kept["account_by"] == "default"
    moved, line = build_routes.first_reply_forecast(p, row, row.id, kept, now=NOW)
    assert moved["account"] == "acct-b" and "account_by" not in moved
    assert line["to"] == "acct-b" and line["words"].endswith("Starting on Account B.")
    stored = S._setup(S.get_row(engine, row.id))
    assert stored["account"] == "acct-b" and "account_by" not in stored
