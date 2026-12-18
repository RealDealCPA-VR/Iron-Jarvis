"""H-38 part C: a night task waits when its account's use cannot be read.

H-36's check right before a night start (``night_forecast.line_check``)
FAILED OPEN: when the cached usage snapshot could not be read, or the
account it would start on had no reading, the task started, so an
unattended night could start work on an account at 99% that nobody had read.
Now, for a night start, it fails CLOSED: the task waits and its record says
so in one plain sentence ("Iron Jarvis could not read Account A's use, so it
waited."), and every later pass reads again. Never for a start the user
pressed (the phone's Start, Start anyway), never for a local model or a
Local only task (the line is the account's own use, not a budget).

The boundary is pinned too: exactly 95.0% used is AT the line (the H-36
validator's ``<`` to ``<=`` cut stayed green).

Every account is a seeded stand-in (the 46-c ``tonight`` fixture: a fake
account manager that only hands out its cached snapshot); no start reaches a
real coding tool or model. Time is the fixture's injected clock.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_forecast as NF
from iron_jarvis.providers import forecast as F
from tests.test_h36_night_line import LINE, _changes_after_the_plan, _seed
from tests.test_next_leaps_46b_forecast import ready, window
from tests.test_next_leaps_46c_night_plan import _add, tonight  # noqa: F401 — the fixture

pytestmark = pytest.mark.usefixtures("no_network")

UNREAD_A = "Iron Jarvis could not read Account A's use, so it waited."
UNREAD_ANY = "Iron Jarvis could not read this account's use, so it waited."


def _unread_after_the_plan(monkeypatch, svc, how: str) -> None:
    """The night pass plans from one read; right before the start the
    account cannot be read (``how``): the manager's list itself, or this
    account's reading."""
    real = NF.decide

    def decide(platform, task, now=None, plan=None):
        out = real(platform, task, now, plan)
        if how == "the list":
            svc.__dict__["cached_accounts"] = lambda: None
        else:
            svc.states["acct-a"] = ready()  # signed in, no number
        return out

    monkeypatch.setattr(NF, "decide", decide)


def _account_notes(engine, tid: str) -> list[str]:
    return [n["text"] for n in N.get_task(engine, tid)["notes"] if n["kind"] == "account"]


@pytest.mark.parametrize("how, fields, words", [
    ("the list", {}, UNREAD_ANY),
    ("the list", {"account": "acct-a"}, UNREAD_ANY),  # the account the user picked
    ("its reading", {}, UNREAD_A),
])
async def test_a_night_task_whose_account_cannot_be_read_waits_and_says_so(tonight, monkeypatch, how, fields,  # noqa: F811
                                                                           words):
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp, **fields)
    _unread_after_the_plan(monkeypatch, tonight.svc, how)
    out = await night_routes.night_pass(app.state.d)
    assert out["started"] == [] and tonight.started == [], tonight.started
    row = N.get_task(engine, t["id"])
    assert row["state"] == N.QUEUED
    assert row["forecast"]["held"] is True and row["forecast"]["words"].startswith(words), row["forecast"]
    assert _account_notes(engine, t["id"]) == [f"It did not start: {row['forecast']['words']}"]
    # The row says what it waits for, exactly as the rule does.
    assert F.held_words(row["forecast"]) == "Waits for your Start anyway, or for a new read that shows room."


async def test_once_the_account_is_read_again_with_room_the_waiting_task_starts(tonight, monkeypatch):  # noqa: F811
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp)
    tonight.svc.states["acct-a"] = ready()  # no reading at all
    await night_routes.night_pass(app.state.d)
    assert tonight.started == [] and N.get_task(engine, t["id"])["forecast"]["held"] is True
    # A second pass, still unread: still waiting, and no second note.
    await night_routes.night_pass(app.state.d)
    assert tonight.started == [] and len(_account_notes(engine, t["id"])) == 1
    # A reading arrives (10% used): the next pass starts it.
    tonight.svc.states["acct-a"] = ready(window(10.0, read_ago=1))
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]], tonight.started


async def test_start_anyway_on_a_task_waiting_for_a_reading_starts_it(tonight, monkeypatch):  # noqa: F811
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp)
    tonight.svc.states["acct-a"] = ready()
    await night_routes.night_pass(app.state.d)
    assert tonight.started == []
    N.choose_forecast(engine, t["id"], F.CHOICE_ANYWAY)
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]], tonight.started


async def test_a_task_the_phone_started_with_start_never_waits_for_a_reading(tonight, monkeypatch):  # noqa: F811
    """A start the user pressed in the day (the phone's Start, ``start_now``)
    is not held for an unread account: the account's own limit stops it."""
    app = tonight.app
    t = _seed(app, tonight.tmp, start_now=True)
    _unread_after_the_plan(monkeypatch, tonight.svc, "its reading")
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]], tonight.started


async def test_a_local_model_or_local_only_task_never_waits_for_an_account_reading(tonight, monkeypatch):  # noqa: F811
    app = tonight.app
    local = _seed(app, tonight.tmp, provider="ollama", model="qwen3-coder:30b")
    tonight.svc.__dict__["cached_accounts"] = lambda: None
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [local["id"]], tonight.started
    # Local only: the check is never asked (the line is no budget).
    plan = NF.Decision(kind=NF.START)
    assert NF.line_check(app.state.platform, {**local, "provider": "", "model": "", "local_only": True}, plan) is None


async def test_with_several_accounts_off_nothing_is_read_and_the_task_starts_as_before(tonight, monkeypatch):  # noqa: F811
    """Anti-overreach: with the account manager off there is no reading to
    wait for (Iron Jarvis reads no account's use): the task runs on the
    coding tool's own sign-in, as before, and its own limit stops it."""
    app = tonight.app
    t = _seed(app, tonight.tmp)
    picked = _seed(app, tonight.tmp / "picked", account="acct-a")
    tonight.svc.__dict__["enabled"] = False
    await night_routes.night_pass(app.state.d)
    assert sorted(s[0] for s in tonight.started) == sorted([t["id"], picked["id"]]), tonight.started


async def test_exactly_95_percent_is_at_the_line_and_94_9_is_not(tonight, monkeypatch):  # noqa: F811
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp, account="acct-a")
    _changes_after_the_plan(monkeypatch, tonight.svc, "acct-a", 95.0)
    await night_routes.night_pass(app.state.d)
    assert tonight.started == [], "95.0% used is AT the line: it does not start there"
    kept = N.get_task(engine, t["id"])["forecast"]
    assert kept["held"] is True and LINE in kept["words"], kept
    N.set_forecast(engine, t["id"], None)
    tonight.svc.states["acct-a"] = ready(window(45.0))  # what the plan reads
    _changes_after_the_plan(monkeypatch, tonight.svc, "acct-a", 94.9)
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]], tonight.started


async def test_a_fault_in_the_check_holds_a_night_start_and_never_a_pressed_one(tonight, monkeypatch):  # noqa: F811
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp)

    def broken(platform, task):
        raise RuntimeError("the account manager's list broke")

    monkeypatch.setattr(NF, "planned_account", broken)
    await night_routes.night_pass(app.state.d)
    assert tonight.started == []
    assert N.get_task(engine, t["id"])["forecast"]["words"].startswith(UNREAD_ANY)
    N.choose_forecast(engine, t["id"], F.CHOICE_ANYWAY)
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]], tonight.started


async def test_an_account_whose_window_has_reset_is_read_as_begun_again_and_starts(tonight, monkeypatch):  # noqa: F811
    """A reading whose every window's reset has passed is not "unread": the
    window began again (46-b's Wait for the reset rests on it)."""
    app = tonight.app
    t = _seed(app, tonight.tmp)
    real = NF.decide

    def decide(platform, task, now=None, plan=None):
        out = real(platform, task, now, plan)
        tonight.svc.states["acct-a"] = ready(window(97.0, resets_in=-5.0, read_ago=200))
        return out

    monkeypatch.setattr(NF, "decide", decide)
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]], tonight.started


async def test_a_task_of_a_new_folder_waiting_for_a_reading_starts_once_it_is_read(tonight, monkeypatch):  # noqa: F811
    """A folder with no earlier night task: its size is never known, so its
    wait must be read again on its own (``decide``), not left to a look
    ahead that knows nothing."""
    app = tonight.app
    engine = app.state.platform.engine
    t = _add(app, tonight.tmp / "new-site", "tidy the readme")
    tonight.svc.states["acct-a"] = ready()
    await night_routes.night_pass(app.state.d)
    kept = N.get_task(engine, t["id"])["forecast"]
    assert tonight.started == [] and kept["held"] is True and kept["unread"] == "account", kept
    tonight.svc.states["acct-a"] = ready(window(10.0, read_ago=1))
    await night_routes.night_pass(app.state.d)
    assert [s[0] for s in tonight.started] == [t["id"]], N.get_task(engine, t["id"])["forecast"]


# --------------------------------------------------------------------------- #
# H-38 review: what "no reading" really means, per vendor and per shape
# --------------------------------------------------------------------------- #

#: The state Iron-Proxy's ``allStates`` hands back for an account whose every
#: window's reset has passed (``delete st.windows``), and for one it never
#: heard a number for: no ``windows`` key at all.
AFTER_RESET = {"status": "ready", "served": 4}
AGAIN = "It reads again on a later pass."


@pytest.fixture()
def reads(tonight, monkeypatch):
    """The usage read (``usage_read.read_usage``: Claude Code's or Codex's own
    answer, 15 s at most) replaced by a stand-in that records each read and
    answers as told; the in-memory record of reads starts empty. The
    account manager can keep a read (``plan-usage``)."""
    from iron_jarvis.iron_proxy import usage_read as UR

    for name in ("_READS", "_READ_MONO", "_OK_AT", "_EMPTY"):
        monkeypatch.setattr(UR, name, {})
    tonight.svc.__dict__["has_feature"] = lambda feature: True
    made: list[str] = []
    answer = {"ok": True, "words": "Usage checked.", "used": 10.0}

    def read_now(svc, account_id):
        made.append(account_id)
        if answer["ok"] and answer["used"] is not None:
            svc.states[account_id] = ready(window(answer["used"], read_ago=0))
        return {**UR._remember(account_id, answer["ok"], answer["words"]), "throttled": False}

    monkeypatch.setattr(NF, "_read_now", read_now, raising=False)
    return SimpleNamespace(made=made, answer=answer)


def _after_the_plan(monkeypatch, svc, account: str, state: dict) -> None:
    real = NF.decide

    def decide(platform, task, now=None, plan=None):
        out = real(platform, task, now, plan)
        svc.states[account] = dict(state)
        return out

    monkeypatch.setattr(NF, "decide", decide)


async def test_an_account_shown_with_no_window_after_its_reset_is_read_now_and_starts(tonight, reads, monkeypatch):  # noqa: F811
    """The review's probe: the shape ``allStates`` really returns after a
    reset (no ``windows`` key). The account is read now; the read shows
    room, so the task starts on this pass."""
    app = tonight.app
    t = _seed(app, tonight.tmp)
    _after_the_plan(monkeypatch, tonight.svc, "acct-a", AFTER_RESET)
    await night_routes.night_pass(app.state.d)
    assert reads.made == ["acct-a"], reads.made
    assert [s[0] for s in tonight.started] == [t["id"]], N.get_task(app.state.platform.engine, t["id"])["forecast"]


async def test_a_read_that_shows_the_line_reached_does_not_start_there(tonight, reads, monkeypatch):  # noqa: F811
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp, account="acct-a")
    reads.answer["used"] = 98.0
    _after_the_plan(monkeypatch, tonight.svc, "acct-a", AFTER_RESET)
    await night_routes.night_pass(app.state.d)
    assert reads.made == ["acct-a"] and tonight.started == [], tonight.started
    kept = N.get_task(engine, t["id"])["forecast"]
    assert kept["held"] is True and LINE in kept["words"], kept


async def test_a_read_that_answers_with_no_window_running_starts_the_task(tonight, reads, monkeypatch):  # noqa: F811
    """The vendor answered and no window is running (nothing used since the
    reset): that IS a reading."""
    app = tonight.app
    t = _seed(app, tonight.tmp)
    reads.answer["used"] = None
    _after_the_plan(monkeypatch, tonight.svc, "acct-a", AFTER_RESET)
    await night_routes.night_pass(app.state.d)
    assert reads.made == ["acct-a"]
    assert [s[0] for s in tonight.started] == [t["id"]], tonight.started


async def test_a_read_that_fails_holds_the_task_says_why_and_is_not_made_again_at_once(tonight, reads, monkeypatch):  # noqa: F811
    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp)
    reads.answer.update(ok=False, words="Claude Code did not answer in 15 seconds.")
    _after_the_plan(monkeypatch, tonight.svc, "acct-a", AFTER_RESET)
    await night_routes.night_pass(app.state.d)
    assert tonight.started == []
    kept = N.get_task(engine, t["id"])["forecast"]
    assert kept["held"] is True and kept["words"] == (
        f"{UNREAD_A} Claude Code did not answer in 15 seconds. {AGAIN}"), kept
    # The next pass (seconds later) makes no second read: one at most every
    # few minutes per account (``usage_read.IN_USE_EVERY_S``).
    await night_routes.night_pass(app.state.d)
    assert reads.made == ["acct-a"] and tonight.started == [], reads.made


@pytest.mark.parametrize("list_read", [True, False])
async def test_a_grok_task_never_waits_for_a_reading_grok_never_reports_one(tonight, reads, monkeypatch, list_read):  # noqa: F811
    """Grok's use is never reported (Iron-Proxy learns windows from Claude's
    headers and Codex's answer only; ``usage_read.SUPPORTED``): a Grok night
    task starts as before, with no read and no wait."""
    from tests.test_next_leaps_46b_forecast import profile

    app = tonight.app
    tonight.svc.profiles.append(profile("grok-1", "Grok A", 2, provider="xai"))
    tonight.svc.states["grok-1"] = dict(AFTER_RESET)
    t = _seed(app, tonight.tmp, provider="grok-cli", model="grok-code", account="grok-1")
    if not list_read:
        _unread_after_the_plan(monkeypatch, tonight.svc, "the list")
    await night_routes.night_pass(app.state.d)
    assert reads.made == []
    assert [s[0] for s in tonight.started] == [t["id"]], N.get_task(app.state.platform.engine, t["id"])["forecast"]


async def test_an_account_that_must_sign_in_again_waits_and_says_so(tonight, reads, monkeypatch):  # noqa: F811
    """A Claude Code account whose sign-in ended cannot be read: no read is
    made, the task waits, and the sentence says what to do."""
    from iron_jarvis.iron_proxy import usage_read as UR

    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp, account="acct-a")
    _after_the_plan(monkeypatch, tonight.svc, "acct-a", {"status": "unauthenticated"})
    await night_routes.night_pass(app.state.d)
    assert reads.made == [] and tonight.started == []
    kept = N.get_task(engine, t["id"])["forecast"]
    assert kept["words"] == f"{UNREAD_A} {UR.SIGN_IN_WORDS} {AGAIN}", kept


async def test_a_read_that_answers_but_whose_list_cannot_be_read_after_it_waits(tonight, reads, monkeypatch):  # noqa: F811
    """H-38 review 2: the read answered, but the account manager's list could
    not be read after it (``refresh_accounts`` failed: its cache is empty).
    The list from BEFORE the read, with no number, is never taken for "no
    window running": the task waits and says so."""
    from iron_jarvis.harness import night_forecast as NF2

    app = tonight.app
    engine = app.state.platform.engine
    t = _seed(app, tonight.tmp)
    real = NF2._read_now

    def read_now(svc, account_id):
        got = real(svc, account_id)
        svc.__dict__["cached_accounts"] = lambda: None
        return got

    monkeypatch.setattr(NF2, "_read_now", read_now)
    _after_the_plan(monkeypatch, tonight.svc, "acct-a", AFTER_RESET)
    await night_routes.night_pass(app.state.d)
    assert reads.made == ["acct-a"] and tonight.started == [], tonight.started
    kept = N.get_task(engine, t["id"])["forecast"]
    assert kept["held"] is True and kept["words"] == f"{UNREAD_A} {NF2.LIST_AFTER_READ} {AGAIN}", kept
