"""Next leaps 46-b (R3.31): what the first review found, each pinned.

* A coding session's first line says its account's reset time in the
  user's OWN time zone (the look ahead's clock is the PC's local clock,
  ``providers/forecast.CLOCK``), never in UTC.
* A window whose length the vendor did not send is "a usage window" — no
  length is made up, no gap is left.
* A task HELD for its account is let go only when a read shows room, its
  reset time passes, or the owner presses — never because a read went
  missing (the snapshot, the account or its window read gone).
* Wait for the reset is offered, and kept, only when the reset time is
  known; with none, only Start anyway (and a new read with room) starts it.
* Second review: a held row's words say what the rule does with no answer
  (it starts by itself after the reset unless a read then still finds it
  short) and what Wait for the reset changes (it starts after the reset
  whatever a read says, or sooner on room).
* Fourth review: a moved row says its read as a clock time too, the next
  day as on the day; a Start anyway or an Undo made while the night pass
  runs (after it read the queue, before it decides the task) is never
  written over, and the pass neither starts nor moves the task on what it
  read: the next pass decides with the press.

Every account is a seeded stand-in; nothing reads or changes a real account.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from iron_jarvis.core.db import session_scope
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_forecast as NF
from iron_jarvis.providers import forecast as F
from tests.test_build_account_turns_v1368 import _finish, _session, _turn
from tests.test_build_accounts_v1368 import Behaviour, wire_doubles
from tests.test_build_git_v1375 import make_repo
from tests.test_build_sessions_v1367 import messages_of
from tests.test_night_shift_review_v1398 import _queue, _task
from tests.test_next_leaps_46b_forecast import (  # noqa: F401 — the engine fixture
    FOLDER,
    NOW,
    Svc,
    at,
    engine,
    platform,
    profile,
    seed_night_tasks,
    seed_rate,
    two_accounts,
)
from tests.test_next_leaps_46b_starts import (  # noqa: F401 — the fixtures
    _ready,
    fake,
    manager,
    night_platform,
    seeded,
    task,
    tonight,
    work,
)

pytestmark = pytest.mark.usefixtures("no_network")

HELD_HEAD = ("This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in this folder). "
             "Account A has 25% left (measured 3 minutes ago), so it will likely run out about halfway.")


# --------------------------------------------------------------------------- #
# the reset time, in the user's own time
# --------------------------------------------------------------------------- #


async def test_a_coding_sessions_first_line_says_the_reset_in_the_users_own_time(tmp_path, manager, work,
                                                                                 monkeypatch):
    app = create_app(str(tmp_path / "home"))
    wire_doubles(app, monkeypatch, Behaviour())
    await _ready(app, manager, work, groups={"Work": ["c-work", "c-spare"]})
    # The PC's clock, half an hour off any whole-hour zone: a reset said in
    # UTC (or any other zone) cannot read the same.
    zone = timezone(timedelta(hours=9, minutes=30))
    now = datetime.now(zone)
    monkeypatch.setattr(F, "CLOCK", lambda: now)
    sid = await _session(app, work, account="c-work")
    await _turn(app, sid, "write the report", "fz-1")
    await _finish(app, "fz-1")
    words = messages_of(app, sid)[0]["forecast"]["words"]
    resets = datetime.fromisoformat(
        manager.states["c-work"]["windows"][0]["resetsAt"].replace("Z", "+00:00")).astimezone(zone)
    clock = resets.strftime("%I:%M %p").lstrip("0")
    if resets.date() != now.date():
        clock = resets.strftime("%a ") + clock
    assert words.endswith(f"so it will likely run out about halfway. It resets at {clock}."), words


def test_the_clock_is_the_pcs_own_time_zone():
    assert F.CLOCK is F._local_now  # noqa: SLF001
    assert F.now_local().utcoffset() == datetime.now().astimezone().utcoffset()


# --------------------------------------------------------------------------- #
# a window with no length
# --------------------------------------------------------------------------- #


def test_a_window_whose_length_is_not_known_is_a_usage_window(engine):
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0, window_kind="primary")
    win = {"kind": "primary", "usedPercent": 75.0, "resetsAt": at(160), "at": at(-3), "source": "rate_limits"}
    svc = Svc([profile("acct-a", "Account A", 0)], {"acct-a": {"status": "ready", "windows": [win]}})
    need = F.need(engine, F.KIND_NIGHT, FOLDER)
    look = F.look_ahead(platform(engine, svc), need, "acct-a", may_move=False, now=NOW)
    assert look is not None
    assert look.sentence == (
        "This task needs about 40% of a usage window (estimated from the last 6 night tasks in this folder). "
        "Account A has 25% left (measured 3 minutes ago), so it will likely run out about halfway. "
        "It resets at 3:40 PM.")


# --------------------------------------------------------------------------- #
# a held task is let go only on room, its reset, or a press
# --------------------------------------------------------------------------- #


def _held(seeded):
    svc = Svc(*two_accounts())
    p = night_platform(seeded, svc, {"Work": ["acct-a"]})
    first = NF.decide(p, task(account="acct-a"), NOW)
    assert first.kind == NF.HOLD and first.keep["words"].startswith(HELD_HEAD)
    return p, svc, first.keep


@pytest.mark.parametrize("gone", ["snapshot", "account", "window"])
def test_a_held_task_waits_on_when_its_read_goes_missing(seeded, gone):
    p, svc, held = _held(seeded)
    if gone == "snapshot":
        p.iron_proxy = None
    elif gone == "account":
        svc.profiles[:] = [r for r in svc.profiles if r["id"] != "acct-a"]
    else:
        svc.states["acct-a"] = {"status": "ready", "windows": []}
    later = NF.decide(p, task(account="acct-a", forecast=held), NOW + timedelta(minutes=5))
    assert later.kind == NF.SKIP and later.keep is None
    # Its reset time has passed with still nothing known: it starts, and
    # what was said goes.
    after = NF.decide(p, task(account="acct-a", forecast=held), NOW + timedelta(minutes=161))
    assert after.kind == NF.START and after.keep == {}


def test_a_held_task_found_short_again_after_its_reset_is_held_with_the_new_words(seeded):
    p, svc, held = _held(seeded)
    svc.states["acct-a"] = {"status": "ready", "windows": [
        {"kind": "5h", "usedPercent": 80.0, "windowMins": 300, "resetsAt": at(400), "at": at(160),
         "source": "headers"}]}
    again = NF.decide(p, task(account="acct-a", forecast=held), NOW + timedelta(minutes=161))
    assert again.kind == NF.HOLD and again.keep["resets_at"] == at(400)
    assert "Account A has 20% left" in again.keep["words"]


def test_wait_for_the_reset_starts_after_it_even_when_still_short_and_sooner_on_room(seeded):
    """Second review: what Wait for the reset changes, so its words are true.
    With no answer a task found short again after its reset is held again
    (above); after Wait for the reset it starts. And a read with room lets
    it go before the reset."""
    p, svc, held = _held(seeded)
    waiting = {**held, "choice": F.CHOICE_WAIT}
    svc.states["acct-a"] = {"status": "ready", "windows": [
        {"kind": "5h", "usedPercent": 80.0, "windowMins": 300, "resetsAt": at(400), "at": at(160),
         "source": "headers"}]}
    after = NF.decide(p, task(account="acct-a", forecast=waiting), NOW + timedelta(minutes=161))
    assert after.kind == NF.START and after.keep == {}
    p, svc, held = _held(seeded)
    svc.states["acct-a"] = {"status": "ready", "windows": [
        {"kind": "5h", "usedPercent": 10.0, "windowMins": 300, "resetsAt": at(160), "at": at(1),
         "source": "headers"}]}
    for kept in (held, {**held, "choice": F.CHOICE_WAIT}):
        sooner = NF.decide(p, task(account="acct-a", forecast=kept), NOW + timedelta(minutes=2))
        assert sooner.kind == NF.START and sooner.keep == {}


def test_a_held_rows_words_say_what_the_rule_does(seeded, monkeypatch):
    """Second review: the row never says it waits for a press it does not
    wait for. Each answer's words, through the injected clock."""
    monkeypatch.setattr(F, "CLOCK", lambda: NOW)
    p, _svc, held = _held(seeded)
    when = F.clock_words(datetime.fromisoformat(held["resets_at"].replace("Z", "+00:00")), NOW)
    assert F.held_words(held) == (
        f"It starts by itself when a read shows room, or after Account A's reset at {when} unless a read "
        "then still finds it short.")
    assert F.held_words({**held, "choice": F.CHOICE_WAIT}) == (
        f"You chose Wait for the reset: it starts by itself after Account A's reset at {when}, or sooner "
        "when a read shows room.")
    assert F.held_words({**held, "choice": F.CHOICE_ANYWAY}) == (
        "Starts on its account at the next chance (you chose Start anyway).")
    assert F.held_words({**held, "held": False}) == ""
    assert "Waits for your Start anyway or Wait for the reset" not in F.held_words(held)


def test_wait_for_the_reset_is_offered_only_when_the_reset_is_known(seeded):
    profiles, states = two_accounts()
    del states["acct-a"]["windows"][0]["resetsAt"]
    p = night_platform(seeded, Svc(profiles, states), {"Work": ["acct-a"]})
    held = NF.decide(p, task(account="acct-a"), NOW)
    assert held.kind == NF.HOLD and "resets_at" not in held.keep
    assert held.keep["words"] == HELD_HEAD
    assert F.held_words(held.keep) == "Waits for your Start anyway, or for a new read that shows room."
    # A Wait kept with no reset known (an older version's) never starts by
    # itself: only a read with room, or Start anyway.
    waiting = {**held.keep, "choice": F.CHOICE_WAIT}
    for minutes in (1, 600, 6000):
        plan = NF.decide(p, task(account="acct-a", forecast=waiting), NOW + timedelta(minutes=minutes))
        assert plan.kind == NF.SKIP, minutes


def test_the_night_store_refuses_wait_when_no_reset_is_known(seeded):
    t = N.add_task(seeded, folder=FOLDER, words="tidy the site")
    assert N.set_forecast(seeded, t["id"], {"words": HELD_HEAD, "held": True, "account": "acct-a",
                                            "account_name": "Account A"})
    with pytest.raises(N.NightRefused) as refused:
        N.choose_forecast(seeded, t["id"], N.CHOICE_WAIT)
    assert str(refused.value) == N.FORECAST_NO_RESET and refused.value.status == 409
    assert N.get_task(seeded, t["id"])["forecast"].get("choice") is None
    assert N.choose_forecast(seeded, t["id"], N.CHOICE_ANYWAY)["forecast"]["choice"] == "anyway"


# --------------------------------------------------------------------------- #
# review 3: a held row never says a stale figure or a stale age
# --------------------------------------------------------------------------- #


def test_a_held_rows_figure_follows_a_newer_read_and_says_when_it_was_read(seeded):
    """A hold can last hours. Two hours on, a NEWER read (1 minute old) finds
    Account A at 90% used: the kept words say that figure, the user's answer
    and the hold's start stay, and a row says the read as a clock time — not
    the 25% and "3 minutes ago" written when it was held. The same read again
    writes nothing (once per read, never every pass)."""
    p, svc, held = _held(seeded)
    assert held["read_at"] == at(-3) and held["held_at"] == at(0)
    waiting = {**held, "choice": F.CHOICE_WAIT}
    same = NF.decide(p, task(account="acct-a", forecast=waiting), NOW + timedelta(minutes=120))
    assert same.kind == NF.SKIP and same.keep is None
    svc.states["acct-a"] = {"status": "ready", "windows": [
        {"kind": "5h", "usedPercent": 90.0, "windowMins": 300, "resetsAt": at(160), "at": at(119),
         "source": "headers"}]}
    later = NOW + timedelta(minutes=120)
    newer = NF.decide(p, task(account="acct-a", forecast=waiting), later)
    assert newer.kind == NF.SKIP, newer
    kept = newer.keep
    assert ("Account A has 10% left (measured 1 minute ago), so it will likely run out about a third of "
            "the way in.") in kept["words"]
    assert "25%" not in kept["words"]
    assert (kept["read_at"], kept["held_at"], kept["choice"], kept["resets_at"]) == (at(119), at(0), "wait", at(160))
    assert kept["held"] is True and kept["account"] == "acct-a"
    # A row says the read as the clock time it was made, never a stale age.
    shown = F.shown(kept, later + timedelta(hours=3))["words"]
    assert ("Account A has 10% left (measured at 2:59 PM), so it will likely run out about a third of "
            "the way in.") in shown
    assert "ago" not in shown
    assert "(measured at Thu 2:59 PM)" in F.shown(kept, later + timedelta(days=1))["words"]
    # The same newer read on the next pass: nothing is written again.
    again = NF.decide(p, task(account="acct-a", forecast=kept), later + timedelta(minutes=1))
    assert again.kind == NF.SKIP and again.keep is None


def test_the_tonight_row_says_a_held_reads_clock_time(seeded, monkeypatch):
    """The night store's view (the Tonight row, the night list in chat) shows
    a held task's read as a clock time, however long it has waited."""
    _p, _svc, held = _held(seeded)
    t = N.add_task(seeded, folder=FOLDER, words="tidy the site")
    assert N.set_forecast(seeded, t["id"], held)
    monkeypatch.setattr(F, "CLOCK", lambda: NOW + timedelta(hours=5))
    words = N.get_task(seeded, t["id"])["forecast"]["words"]
    assert "Account A has 25% left (measured at 12:57 PM), so it will likely run out about halfway." in words
    assert "3 minutes ago" not in words


# --------------------------------------------------------------------------- #
# review 4: a moved row's read is a clock time too; a press made mid-pass stays
# --------------------------------------------------------------------------- #


def test_a_moved_rows_read_is_said_as_a_clock_time_the_next_day(seeded, monkeypatch):
    """A task that started on another account stays on Tonight (3 days once
    ended) and in an agent's inbox: the next morning its row says when
    Account A was read, never the "3 minutes ago" written at the start. The
    session's own first line (a message, read against its own time) keeps the
    age it was said with."""
    p = night_platform(seeded, Svc(*two_accounts()), {"Work": ["acct-a", "acct-b"]})
    plan = NF.decide(p, task(), NOW)
    assert plan.kind == NF.MOVE and plan.keep["read_at"] == at(-3)
    assert plan.keep["words"].endswith("Account A has 25% left (measured 3 minutes ago). Starting on Account B.")
    assert plan.line["words"] == plan.keep["words"]
    next_day = NOW + timedelta(hours=20)
    said = F.shown(plan.keep, next_day)["words"]
    assert said.endswith("Account A has 25% left (measured at Thu 12:57 PM). Starting on Account B."), said
    assert " ago" not in said
    # The Tonight row, through the night store's own view.
    t = N.add_task(seeded, folder=FOLDER, words="tidy the site")
    assert N.set_forecast(seeded, t["id"], plan.keep)
    monkeypatch.setattr(F, "CLOCK", lambda: next_day)
    row = N.get_task(seeded, t["id"])["forecast"]
    assert row["moved"] is True and row["words"] == said


@pytest.fixture()
def pressing(tonight, monkeypatch):
    """The ``tonight`` app with ``night_max_at_once`` 4 and a start that, for
    the task named in ``on_start``, runs one action first: a press (or an
    Undo) landing while the pass starts an earlier task, after the pass read
    the queue and before it decides the later one."""
    app = tonight.app
    app.state.platform.config.night_max_at_once = 4
    tonight.on_start = {}

    async def start(d, t, plan=None):
        action = tonight.on_start.pop(t["id"], None)
        if action is not None:
            await asyncio.to_thread(action)
        tonight.started.append((t["id"], getattr(plan, "kind", "")))
        await asyncio.to_thread(N.cancel_queued, d.platform.engine, t["id"])
        night_routes._release(d, t["id"])  # noqa: SLF001
        return True

    monkeypatch.setattr(night_routes, "start_task", start)
    return tonight


async def _held_then_first(pressing, *, own: bool = True, groups=None):
    """HELD (on Account A, its own pick when ``own``) is held on a first
    pass; then FIRST is queued and moved before it, so the next pass starts
    FIRST before it decides HELD."""
    app = pressing.app
    engine = app.state.platform.engine
    if groups is not None:
        app.state.platform.config.account_groups = groups
    held = await _queue(app, make_repo(pressing.tmp / "site"), "HELD: tidy the site")
    seed_night_tasks(engine, [20_000] * 6, folder=held["folder"])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    if own:
        with session_scope(engine) as db:
            row = db.get(N.NightTaskRecord, held["id"])
            row.account = "acct-a"
            db.add(row)
            db.commit()
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [] and _task(app, held["id"])["forecast"]["held"] is True, out
    first = await _queue(app, make_repo(pressing.tmp / "notes"), "FIRST: sort the notes")
    N.move_task(engine, first["id"], "up")
    assert [t["id"] for t in N.rows_in(engine, N.QUEUED)] == [first["id"], held["id"]]
    return engine, held, first


async def test_a_press_made_while_the_night_pass_runs_is_never_written_over(pressing, monkeypatch):
    """The reviewer's case: a NEWER read still finds Account A short, so the
    pass would write HELD's words again, from the copy it read before FIRST
    started. Start anyway, pressed while FIRST started, is kept; HELD starts
    on its own account on the next pass."""
    app = pressing.app
    engine, held, first = await _held_then_first(pressing)
    before = _task(app, held["id"])["forecast"]
    svc = app.state.platform.iron_proxy
    svc.states["acct-a"] = {"status": "ready", "windows": [
        {"kind": "5h", "usedPercent": 90.0, "windowMins": 300, "resetsAt": at(160), "at": at(119),
         "source": "headers"}]}
    monkeypatch.setattr(N, "CLOCK", lambda: NOW + timedelta(minutes=120))
    pressing.on_start[first["id"]] = lambda: N.choose_forecast(engine, held["id"], N.CHOICE_ANYWAY)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [first["id"]], out
    kept = N.forecast_of(_raw(engine, held["id"]))
    assert kept["choice"] == "anyway" and kept["held_at"] == before["held_at"], kept
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [held["id"]] and pressing.started[-1] == (held["id"], NF.START), out


async def test_an_undo_made_while_the_night_pass_runs_keeps_the_task_waiting(pressing):
    """Start anyway was pressed; the pass read it; an Undo lands while FIRST
    starts. The pass's start of HELD (and its clearing of the words) is not
    made on what it read: HELD waits for an answer again, as the Undo said."""
    app = pressing.app
    engine, held, first = await _held_then_first(pressing)
    asked = N.forecast_of(_raw(engine, held["id"]))
    N.choose_forecast(engine, held["id"], N.CHOICE_ANYWAY)
    pressing.on_start[first["id"]] = lambda: N.set_forecast(engine, held["id"], asked)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [first["id"]], out
    row = _task(app, held["id"])
    assert row["state"] == N.QUEUED and row["forecast"]["held"] is True and "choice" not in row["forecast"]
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [], out


async def test_a_press_made_while_the_night_pass_runs_is_not_turned_into_a_move(pressing, monkeypatch):
    """HELD has no account of its own; nothing in its group had room. A newer
    read gives Account B room, so the pass would move it there; Start anyway,
    pressed while FIRST started, is what happens: it starts on its own
    account on the next pass, not on Account B."""
    app = pressing.app
    svc = app.state.platform.iron_proxy
    svc.states["acct-b"] = {"status": "ready", "windows": [
        {"kind": "5h", "usedPercent": 90.0, "windowMins": 300, "resetsAt": at(160), "at": at(-10),
         "source": "headers"}]}
    engine, held, first = await _held_then_first(pressing, own=False, groups={"Work": ["acct-a", "acct-b"]})
    svc.states["acct-b"] = {"status": "ready", "windows": [
        {"kind": "5h", "usedPercent": 20.0, "windowMins": 300, "resetsAt": at(400), "at": at(1),
         "source": "headers"}]}
    monkeypatch.setattr(N, "CLOCK", lambda: NOW + timedelta(minutes=2))
    plan = NF.decide(app.state.platform, N.get_task(engine, held["id"]), NOW + timedelta(minutes=2))
    assert plan.kind == NF.MOVE, plan  # what the pass would do without the press
    pressing.on_start[first["id"]] = lambda: N.choose_forecast(engine, held["id"], N.CHOICE_ANYWAY)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [first["id"]], out
    assert N.forecast_of(_raw(engine, held["id"]))["choice"] == "anyway"
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [held["id"]] and pressing.started[-1] == (held["id"], NF.START), out


async def test_an_edit_made_while_the_night_pass_decides_never_keeps_the_old_accounts_words(pressing, monkeypatch):
    """Review 5: a task that kept nothing is read on Account A and found
    short; its account is edited to Account B before the pass writes the
    hold. ``expect`` alone sees {} both times (the edit clears an empty look
    ahead), so A's words would be kept on a task that now runs on B. The
    write is refused: nothing is said about A, and the next pass decides on
    B."""
    app = pressing.app
    engine = app.state.platform.engine
    task = await _queue(app, make_repo(pressing.tmp / "site"), "EDITED: tidy the site")
    seed_night_tasks(engine, [20_000] * 6, folder=task["folder"])
    seed_rate(engine, "acct-a", 2.0)
    with session_scope(engine) as db:
        row = db.get(N.NightTaskRecord, task["id"])
        row.account = "acct-a"
        db.add(row)
        db.commit()
    orig = NF.decide
    plans: list = []

    def decide_then_edit(platform, t, now=None, tonight=None):  # 46-c: the pass hands tonight's plan
        plan = orig(platform, t, now, tonight)
        plans.append(plan)
        if t["id"] == task["id"] and len(plans) == 1:
            N.edit_task(engine, t["id"], {"account": "acct-b"})  # the user's edit lands now
        return plan

    monkeypatch.setattr(NF, "decide", decide_then_edit)
    out = await night_routes.night_pass(app.state.d)
    assert plans[0].kind == NF.HOLD and "Account A" in plans[0].keep["words"], plans[0]
    assert out["started"] == [], out
    row = _task(app, task["id"])
    assert row["account"] == "acct-b" and row["forecast"] == {}, row


def test_an_edit_never_lands_between_the_passes_check_and_its_write(engine, monkeypatch):
    """Review 5: ``edit_task`` takes the night store's lock, so an edit made
    while the pass writes a hold waits until the write is done and then
    clears it (an edit is looked at again). Without the lock the edit landed
    between the check and the write, and A's words stayed on a task on B.
    The edit runs in its own thread; the test waits only until it is at the
    lock or done (a bounded wait, no sleep)."""
    import threading

    t = N.add_task(engine, folder=FOLDER, words="tidy the site")
    N.edit_task(engine, t["id"], {"account": "acct-a"})
    read = N.get_task(engine, t["id"])  # what the pass read: Account A, nothing kept
    real = N._RECORD_LOCK  # noqa: SLF001
    reached = threading.Event()
    editor: list[threading.Thread] = []

    class Lock:
        def __enter__(self):
            if threading.current_thread() in editor:
                reached.set()  # the edit is at the lock: it waits there while the pass holds it
            real.acquire()
            return True

        def __exit__(self, *exc):
            real.release()
            return False

    def edit() -> None:
        N.edit_task(engine, t["id"], {"account": "acct-b"})
        reached.set()

    runs_as = N._runs_as  # noqa: SLF001

    def check_then_edit(x):
        if not editor and isinstance(x, dict):  # the pass's check, inside set_forecast
            editor.append(threading.Thread(target=edit))
            editor[0].start()
            assert reached.wait(60), "the edit neither landed nor reached the lock"
        return runs_as(x)

    monkeypatch.setattr(N, "_RECORD_LOCK", Lock())
    monkeypatch.setattr(N, "_runs_as", check_then_edit)
    hold = {"words": "Account A has 25% left.", "held": True, "account": "acct-a", "account_name": "Account A",
            "held_at": "2030-01-01T18:00:00Z"}
    N.set_forecast(engine, t["id"], hold, expect={}, task=read)
    editor[0].join(60)
    assert not editor[0].is_alive()
    row = N.get_task(engine, t["id"])
    assert row["account"] == "acct-b" and row["forecast"] == {}, row


def _raw(engine, task_id: str):
    with session_scope(engine) as db:
        row = db.get(N.NightTaskRecord, task_id)
        db.expunge(row)
        return row
