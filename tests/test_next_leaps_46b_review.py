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

Every account is a seeded stand-in; nothing reads or changes a real account.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_forecast as NF
from iron_jarvis.providers import forecast as F
from tests.test_build_account_turns_v1368 import _finish, _session, _turn
from tests.test_build_accounts_v1368 import Behaviour, wire_doubles
from tests.test_build_sessions_v1367 import messages_of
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
