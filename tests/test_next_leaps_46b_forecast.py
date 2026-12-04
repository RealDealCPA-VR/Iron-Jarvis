"""Next leaps 46-b (R3.31): before a long task, which account will run out.

The phase's own test (``docs/next-leaps/10-your-computers-and-models-as-
one.md``, 46-b): the idea's first example from seeded runs and windows; fewer
than 3 runs says nothing; a move never leaves the group; a Local only task
never moves; times through an injected clock. Plus the brief's guardrails: the
rate is learned only from window reads that already rode a finished call (no
new read, no call of any kind on the account manager), a pay-per-use account
is never a place to move to, two accounts that are one Claude login are one
account's room, and every number says measured or estimated and how old the
read is.

Every account here is a seeded stand-in: a fake account manager that only
hands out its cached snapshot, a scratch database. Nothing reads or changes a
real account.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.core.db import open_db, session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.harness import build_accounts as BA
from iron_jarvis.harness import night as N
from iron_jarvis.providers import forecast as F

#: The injected clock: 1:00 PM on a fixed day, five hours west of UTC.
TZ = timezone(timedelta(hours=-5))
NOW = datetime(2026, 12, 3, 13, 0, tzinfo=TZ)
FOLDER = "C:/work/site"


def at(minutes: float) -> str:
    return (NOW + timedelta(minutes=minutes)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class Svc:
    """The account manager as the look ahead may use it: ``enabled`` and the
    CACHED snapshot, nothing else. Any other attribute read is recorded, so
    a test can prove nothing was asked of it."""

    def __init__(self, profiles: list[dict[str, Any]], states: dict[str, Any]) -> None:
        self.__dict__["profiles"] = profiles
        self.__dict__["states"] = states
        self.__dict__["asked"] = []
        self.__dict__["enabled"] = True

    def cached_accounts(self):
        return self.profiles, self.states

    def __getattr__(self, name: str) -> Any:
        self.__dict__["asked"].append(name)
        raise AttributeError(name)


def profile(pid: str, title: str, order: int, *, provider: str = "anthropic", lane: str = "cli",
            home: str = "") -> dict[str, Any]:
    out = {"id": pid, "title": title, "provider": provider, "lane": lane, "order": order, "enabled": True}
    if home:
        out["cli"] = {"home": home}
    return out


def window(used: float, *, kind: str = "5h", mins: int = 300, resets_in: float = 160.0,
           read_ago: float = 3.0) -> dict[str, Any]:
    return {"kind": kind, "usedPercent": used, "windowMins": mins, "resetsAt": at(resets_in),
            "at": at(-read_ago), "source": "headers"}


def ready(*windows: dict[str, Any]) -> dict[str, Any]:
    return {"status": "ready", "windows": list(windows)}


@pytest.fixture()
def engine(tmp_path):
    eng = open_db(tmp_path / "forecast.db")
    F.reset()
    yield eng
    F.reset()
    F.bind(None)
    eng.dispose()


def seed_night_tasks(engine, tokens: list[int], folder: str = FOLDER) -> None:
    """One ENDED night task per figure, newest first, each with one usage row
    of that many tokens on its own coding session."""
    with session_scope(engine) as db:
        for i, total in enumerate(tokens):
            started = (NOW - timedelta(days=i + 1)).astimezone(timezone.utc)
            ended = started + timedelta(hours=1)
            tid = f"thread-{folder[-4:]}-{i}"
            db.add(N.NightTaskRecord(folder=folder, words=f"task {i}", state=N.DONE, thread_id=tid,
                                     started_at=started, ended_at=ended))
            db.add(AgentRun(session_id="chat", thread_id=tid, provider="claude-cli", model="m",
                            input_tokens=total - 1000, output_tokens=1000,
                            created_at=started + timedelta(minutes=30)))
        db.commit()


def seed_rate(engine, account: str, rate: float, window_kind: str = "5h", samples: int = 4) -> None:
    for _ in range(samples):
        F.fold(engine, account, window_kind, 300, rate, now=NOW)


def platform(engine, svc, groups=None) -> SimpleNamespace:
    return SimpleNamespace(engine=engine, iron_proxy=svc,
                           config=SimpleNamespace(account_groups=groups or {}))


def two_accounts(a_used: float = 75.0, b_used: float = 20.0, **extra_states):
    profiles = [profile("acct-a", "Account A", 0), profile("acct-b", "Account B", 1)]
    states = {"acct-a": ready(window(a_used)), "acct-b": ready(window(b_used, read_ago=10))}
    states.update(extra_states)
    return profiles, states


# --------------------------------------------------------------------------- #
# the idea's first example
# --------------------------------------------------------------------------- #


def test_the_ideas_first_example_from_seeded_runs_and_windows(engine):
    # Six night tasks in the folder; their median is 20,000 tokens. Both
    # accounts take 2 points of the 5-hour window per 1,000 tokens: the task
    # needs 40%. Account A has 25% left; Account B, in the same group, 80%.
    seed_night_tasks(engine, [18_000, 20_000, 20_000, 22_000, 19_000, 21_000])
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    svc = Svc(*two_accounts())
    p = platform(engine, svc, {"Work": ["acct-a", "acct-b"]})

    need = F.need(engine, F.KIND_NIGHT, FOLDER)
    assert need == F.Need(tokens=20_000, runs_seen=6, kind=F.KIND_NIGHT)
    look = F.look_ahead(p, need, "acct-a", may_move=True, now=NOW)

    assert look is not None and look.moved
    assert look.move_to["id"] == "acct-b"
    assert look.sentence == (
        "This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in "
        "this folder). Account A has 25% left (measured 3 minutes ago). Starting on Account B."
    )
    assert look.line() == {"words": look.sentence, "from": "acct-a", "fromName": "Account A",
                           "to": "acct-b", "toName": "Account B", "group": "Work"}
    # Nothing but the cached snapshot was asked of the account manager.
    assert svc.asked == []


def test_no_other_account_says_how_far_it_gets_and_when_it_resets(engine):
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    svc = Svc(*two_accounts())
    look = F.look_ahead(platform(engine, svc), F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a",
                        may_move=True, now=NOW)
    assert look is not None and not look.moved
    assert look.sentence == (
        "This task needs about 40% of a 5-hour window (estimated from the last 6 night tasks in "
        "this folder). Account A has 25% left (measured 3 minutes ago), so it will likely run out "
        "about halfway. It resets at 3:40 PM."
    )
    assert look.line()["resetsAt"] == at(160)


def test_the_users_own_pick_is_never_moved(engine):
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    svc = Svc(*two_accounts())
    look = F.look_ahead(platform(engine, svc, {"Work": ["acct-a", "acct-b"]}),
                        F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a", may_move=False, now=NOW)
    assert look is not None and not look.moved
    assert "Starting on" not in look.sentence


# --------------------------------------------------------------------------- #
# nothing known: nothing said
# --------------------------------------------------------------------------- #


def test_fewer_than_three_runs_says_nothing(engine):
    seed_night_tasks(engine, [20_000, 20_000])
    seed_rate(engine, "acct-a", 2.0)
    svc = Svc(*two_accounts())
    need = F.need(engine, F.KIND_NIGHT, FOLDER)
    assert need is None
    assert F.look_ahead(platform(engine, svc), need, "acct-a", may_move=True, now=NOW) is None


def test_runs_of_another_folder_are_not_this_tasks_runs(engine):
    seed_night_tasks(engine, [20_000] * 6, folder="C:/work/other")
    assert F.need(engine, F.KIND_NIGHT, FOLDER) is None


def test_no_rate_learned_or_no_window_read_says_nothing(engine):
    seed_night_tasks(engine, [20_000] * 6)
    need = F.need(engine, F.KIND_NIGHT, FOLDER)
    svc = Svc(*two_accounts())
    # No rate for the account yet: not known.
    assert F.look_ahead(platform(engine, svc), need, "acct-a", may_move=True, now=NOW) is None
    seed_rate(engine, "acct-a", 2.0)
    # No window read for it: not known (never "0% used").
    profiles, states = two_accounts()
    states["acct-a"] = {"status": "ready"}
    assert F.look_ahead(platform(engine, Svc(profiles, states)), need, "acct-a", may_move=True,
                        now=NOW) is None
    # A window whose reset has passed is over: not known either.
    states["acct-a"] = ready(window(75, resets_in=-1))
    assert F.look_ahead(platform(engine, Svc(profiles, states)), need, "acct-a", may_move=True,
                        now=NOW) is None
    # A window with no read time: how old it is cannot be said, so nothing is.
    undated = window(75)
    del undated["at"]
    states["acct-a"] = ready(undated)
    assert F.look_ahead(platform(engine, Svc(profiles, states)), need, "acct-a", may_move=True,
                        now=NOW) is None


def test_a_task_that_fits_says_nothing(engine):
    seed_night_tasks(engine, [5_000] * 6)  # 10 points: fits in 25 left
    seed_rate(engine, "acct-a", 2.0)
    svc = Svc(*two_accounts())
    assert F.look_ahead(platform(engine, svc), F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a",
                        may_move=True, now=NOW) is None


# --------------------------------------------------------------------------- #
# where a move may go
# --------------------------------------------------------------------------- #


def test_a_move_never_leaves_the_group(engine):
    # Account C has the most room of all, but it is in ANOTHER group.
    seed_night_tasks(engine, [20_000] * 6)
    for acct in ("acct-a", "acct-b", "acct-c"):
        seed_rate(engine, acct, 2.0)
    profiles, states = two_accounts(b_used=50.0)
    profiles.append(profile("acct-c", "Account C", 2))
    states["acct-c"] = ready(window(0.0))
    groups = {"Work": ["acct-a", "acct-b"], "Home": ["acct-c"]}
    need = F.need(engine, F.KIND_NIGHT, FOLDER)
    look = F.look_ahead(platform(engine, Svc(profiles, states), groups), need, "acct-a",
                        may_move=True, now=NOW)
    assert look is not None and look.move_to["id"] == "acct-b"
    # With B out of the group, nothing in the group has room: no move at all
    # (never to C).
    look = F.look_ahead(platform(engine, Svc(profiles, states), {"Work": ["acct-a"], "Home": ["acct-c"]}),
                        need, "acct-a", may_move=True, now=NOW)
    assert look is not None and not look.moved
    # An account in no group never moves.
    look = F.look_ahead(platform(engine, Svc(profiles, states), {}), need, "acct-a", may_move=True,
                        now=NOW)
    assert look is not None and not look.moved


def test_a_move_never_goes_to_another_vendor_or_a_pay_per_use_account(engine):
    seed_night_tasks(engine, [20_000] * 6)
    for acct in ("acct-a", "codex-1", "api-1"):
        seed_rate(engine, acct, 2.0)
    profiles, states = two_accounts()
    profiles = [p for p in profiles if p["id"] != "acct-b"]
    profiles += [profile("codex-1", "Codex one", 1, provider="openai"),
                 profile("api-1", "Anthropic key", 2, lane="api")]
    states["codex-1"] = ready(window(0.0))
    states["api-1"] = ready(window(0.0))
    groups = {"Work": ["acct-a", "codex-1", "api-1"]}
    look = F.look_ahead(platform(engine, Svc(profiles, states), groups),
                        F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a", may_move=True, now=NOW)
    assert look is not None and not look.moved


def test_an_account_whose_room_is_not_known_or_too_small_is_not_moved_to(engine):
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    need = F.need(engine, F.KIND_NIGHT, FOLDER)
    groups = {"Work": ["acct-a", "acct-b"]}
    # B's rate never learned: its room is not known.
    look = F.look_ahead(platform(engine, Svc(*two_accounts()), groups), need, "acct-a", may_move=True,
                        now=NOW)
    assert look is not None and not look.moved
    # B known, but 30% left is less than the 40% the task needs.
    seed_rate(engine, "acct-b", 2.0)
    look = F.look_ahead(platform(engine, Svc(*two_accounts(b_used=70.0)), groups), need, "acct-a",
                        may_move=True, now=NOW)
    assert look is not None and not look.moved
    # B at the floor (95%) is not usable now, whatever its rate says.
    look = F.look_ahead(platform(engine, Svc(*two_accounts(b_used=96.0)), groups), need, "acct-a",
                        may_move=True, now=NOW)
    assert look is not None and not look.moved
    # B with room on its last read but signed out since: not usable now.
    profiles, states = two_accounts()
    states["acct-b"] = {"status": "unauthenticated", "windows": [window(20.0, read_ago=10)]}
    look = F.look_ahead(platform(engine, Svc(profiles, states), groups), need, "acct-a",
                        may_move=True, now=NOW)
    assert look is not None and not look.moved


def test_two_accounts_on_one_claude_login_are_one_accounts_room(engine, monkeypatch):
    from iron_jarvis.iron_proxy import claude_identity

    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    profiles = [profile("acct-a", "Account A", 0, home="C:/homes/a"),
                profile("acct-b", "Account B", 1, home="C:/homes/b")]
    _p, states = two_accounts()
    monkeypatch.setattr(claude_identity, "same_login",
                        lambda a, b: {a, b} == {"C:/homes/a", "C:/homes/b"})
    look = F.look_ahead(platform(engine, Svc(profiles, states), {"Work": ["acct-a", "acct-b"]}),
                        F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a", may_move=True, now=NOW)
    assert look is not None and not look.moved
    assert "Account B" not in look.sentence


def test_local_only_work_never_moves_and_says_nothing(engine):
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    look = F.look_ahead(platform(engine, Svc(*two_accounts()), {"Work": ["acct-a", "acct-b"]}),
                        F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a", may_move=True,
                        local_only=True, now=NOW)
    assert look is None


def test_the_most_room_in_the_group_wins(engine):
    seed_night_tasks(engine, [20_000] * 6)
    for acct in ("acct-a", "acct-b", "acct-c"):
        seed_rate(engine, acct, 2.0)
    profiles, states = two_accounts(b_used=50.0)
    profiles.append(profile("acct-c", "Account C", 2))
    states["acct-c"] = ready(window(10.0))
    look = F.look_ahead(platform(engine, Svc(profiles, states), {"Work": ["acct-a", "acct-b", "acct-c"]}),
                        F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a", may_move=True, now=NOW)
    assert look is not None and look.move_to["id"] == "acct-c"


# --------------------------------------------------------------------------- #
# learning, from reads that already happened
# --------------------------------------------------------------------------- #


def claude_headers(utilization: float, reset_unix: int) -> dict[str, str]:
    return {"anthropic-ratelimit-unified-5h-utilization": f"{utilization:.4f}",
            "anthropic-ratelimit-unified-5h-reset": str(reset_unix)}


def test_the_rate_is_learned_from_pairs_of_reads_around_finished_calls(engine):
    F.bind(engine)
    reset = int((NOW + timedelta(hours=3)).timestamp())
    # The first read only anchors.
    assert F.observe_call("acct-a", {"input_tokens": 5_000, "output_tokens": 0},
                          claude_headers(0.300, reset), now=NOW) == []
    # 1,000 tokens later the window moved 0.5 points: too small to count yet.
    assert F.observe_call("acct-a", {"input_tokens": 900, "output_tokens": 100},
                          claude_headers(0.305, reset), now=NOW) == []
    # 1,000 more and it is 2 points on from the anchor: one sample, 1 point
    # per 1,000 tokens.
    taken = F.observe_call("acct-a", {"input_tokens": 800, "output_tokens": 200},
                           claude_headers(0.320, reset), now=NOW)
    assert taken == [pytest.approx(1.0)]
    learned = F.rate(engine, "acct-a", "5h")
    assert learned is not None and learned.samples == 1 and learned.rate == pytest.approx(1.0)


def test_a_new_window_a_drop_or_a_call_with_no_tokens_starts_again(engine):
    F.bind(engine)
    reset = int((NOW + timedelta(hours=3)).timestamp())
    F.observe_call("acct-a", {"input_tokens": 1}, claude_headers(0.10, reset), now=NOW)
    # A call that did not say its tokens: the pair would be wrong; start again.
    assert F.observe_call("acct-a", None, claude_headers(0.20, reset), now=NOW) == []
    assert F.observe_call("acct-a", {"input_tokens": 5_000}, claude_headers(0.25, reset), now=NOW) \
        == [pytest.approx(1.0)]
    # Another window (a later reset): start again, never a sample across it.
    later = reset + 5 * 3600
    assert F.observe_call("acct-a", {"input_tokens": 5_000}, claude_headers(0.01, later), now=NOW) == []
    assert F.observe_call("acct-a", {"input_tokens": 5_000}, claude_headers(0.06, later), now=NOW) \
        == [pytest.approx(1.0)]
    assert F.rate(engine, "acct-a", "5h").samples == 2
    # A later window that reads HIGHER is still another window: start again.
    latest = later + 5 * 3600
    assert F.observe_call("acct-a", {"input_tokens": 5_000}, claude_headers(0.40, latest), now=NOW) == []
    assert F.observe_call("acct-a", {"input_tokens": 5_000}, claude_headers(0.45, latest), now=NOW) \
        == [pytest.approx(1.0)]
    # The same window read LOWER: start again from the lower read, never a
    # pair across it.
    assert F.observe_call("acct-a", {"input_tokens": 5_000}, claude_headers(0.30, latest), now=NOW) == []
    assert F.observe_call("acct-a", {"input_tokens": 5_000}, claude_headers(0.35, latest), now=NOW) \
        == [pytest.approx(1.0)]
    assert F.rate(engine, "acct-a", "5h").samples == 4


def test_codex_rate_limit_snapshots_teach_the_same_way(engine):
    F.bind(engine)
    snap = {"primary": {"usedPercent": 10.0, "windowDurationMins": 300,
                        "resetsAt": int((NOW + timedelta(hours=2)).timestamp())}}
    F.observe_call("codex-1", {"input_tokens": 100}, rate_limits=snap, now=NOW)
    snap2 = {"primary": {**snap["primary"], "usedPercent": 13.0}}
    assert F.observe_call("codex-1", {"input_tokens": 2_000, "output_tokens": 1_000},
                          rate_limits=snap2, now=NOW) == [pytest.approx(1.0)]


def test_learning_rides_report_success_and_makes_no_call(engine, monkeypatch):
    """The reads come with the finished call ``report_success`` is already
    handed: nothing new is read (no usage read, no account manager call)."""
    from iron_jarvis.iron_proxy import accounts, usage_read

    F.bind(engine)
    calls: list[str] = []
    monkeypatch.setattr(usage_read, "read_usage", lambda *a, **k: calls.append("read_usage"))
    monkeypatch.setattr(accounts, "_client", lambda **k: None)  # the account manager is off
    lease = SimpleNamespace(profile_id="acct-a")
    reset = int((NOW + timedelta(hours=3)).timestamp())
    accounts.report_success(lease, {"input_tokens": 10}, 5, "m", headers=claude_headers(0.40, reset))
    accounts.report_success(lease, {"input_tokens": 1_500, "output_tokens": 500}, 5, "m",
                            headers=claude_headers(0.42, reset))
    assert calls == []
    assert F.rate(engine, "acct-a", "5h") is not None


def test_the_look_ahead_reads_only_the_cached_snapshot(engine, monkeypatch):
    from iron_jarvis.iron_proxy import usage_read

    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    seed_rate(engine, "acct-b", 2.0)
    monkeypatch.setattr(usage_read, "read_usage", lambda *a, **k: pytest.fail("a new usage read"))
    svc = Svc(*two_accounts())
    look = F.look_ahead(platform(engine, svc, {"Work": ["acct-a", "acct-b"]}),
                        F.need(engine, F.KIND_NIGHT, FOLDER), "acct-a", may_move=True, now=NOW)
    assert look is not None and look.moved
    assert svc.asked == []


# --------------------------------------------------------------------------- #
# words, through the injected clock
# --------------------------------------------------------------------------- #


def test_words_through_the_injected_clock():
    assert F.age_words(NOW - timedelta(seconds=20), NOW) == "just now"
    assert F.age_words(NOW - timedelta(minutes=1), NOW) == "1 minute ago"
    assert F.age_words(NOW - timedelta(hours=2, minutes=5), NOW) == "2 hours ago"
    assert F.age_words(NOW - timedelta(days=1, hours=1), NOW) == "yesterday"
    assert F.age_words(None, NOW) == ""
    assert F.clock_words(NOW + timedelta(hours=2, minutes=40), NOW) == "3:40 PM"
    assert F.clock_words(NOW + timedelta(days=1), NOW) == "Fri 1:00 PM"


def test_an_old_read_says_how_old_it_is(engine):
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 2.0)
    profiles, states = two_accounts()
    states["acct-a"] = ready(window(75.0, read_ago=125))
    look = F.look_ahead(platform(engine, Svc(profiles, states)), F.need(engine, F.KIND_NIGHT, FOLDER),
                        "acct-a", may_move=True, now=NOW)
    assert "Account A has 25% left (measured 2 hours ago)" in look.sentence


def test_the_tightest_window_decides(engine):
    # The 5-hour window has room; the 7-day one does not.
    seed_night_tasks(engine, [20_000] * 6)
    seed_rate(engine, "acct-a", 1.0, "5h")
    seed_rate(engine, "acct-a", 0.5, "7d")
    profiles, states = two_accounts()
    states["acct-a"] = ready(window(10.0), window(95.0, kind="7d", mins=10080, resets_in=3000))
    look = F.look_ahead(platform(engine, Svc(profiles, states)), F.need(engine, F.KIND_NIGHT, FOLDER),
                        "acct-a", may_move=True, now=NOW)
    assert look is not None
    assert look.sentence.startswith("This task needs about 10% of a 7-day window")
    assert "Account A has 5% left" in look.sentence


def test_folder_replies_are_the_need_of_a_coding_session(engine):
    from iron_jarvis.harness import sessions as S

    rows = [S.create(engine, FOLDER, "one").id, S.create(engine, FOLDER, "two").id]
    other = S.create(engine, "C:/work/other", "three").id
    with session_scope(engine) as db:
        for i, total in enumerate([10_000, 12_000, 14_000]):
            db.add(AgentRun(session_id="chat", thread_id=rows[i % 2], provider="claude-cli", model="m",
                            input_tokens=total, output_tokens=0,
                            created_at=(NOW - timedelta(hours=i)).astimezone(timezone.utc)))
        db.add(AgentRun(session_id="chat", thread_id=other, provider="claude-cli", model="m",
                        input_tokens=90_000, output_tokens=0, created_at=NOW.astimezone(timezone.utc)))
        db.add(AgentRun(session_id="chat", thread_id=rows[0], provider="mock", model="demo",
                        input_tokens=90_000, output_tokens=0, created_at=NOW.astimezone(timezone.utc)))
        db.commit()
    assert F.need(engine, F.KIND_FOLDER, FOLDER) == F.Need(tokens=12_000, runs_seen=3, kind=F.KIND_FOLDER)
    assert F.need(engine, F.KIND_FOLDER, "C:/work/nowhere") is None


def test_build_accounts_floor_is_unchanged():
    # The look ahead reads the floor; it never moves it.
    assert BA.TAKEOVER_MAX_PERCENT == 95.0
