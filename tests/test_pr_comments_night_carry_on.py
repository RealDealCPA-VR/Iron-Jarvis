"""26-d review round 3: A TURN STARTED UNDER THE GUARDED POSTURE IS NEVER
CARRIED ON BY ITSELF.

A check fix (``night.BY_CI``), a settle (``BY_SETTLE``) and a review comment
answered overnight (``BY_COMMENTS``) run under the night's guarded posture
because they read someone else's words. Before this, a carry-on by itself ran
such a turn on under the session's OWN posture ("yolo" stayed "yolo"), outside
the shared pay-per-use room, while the work that owned the turn (the checks
watch, the settle, the overnight run) had already said it stopped. Every door
of that kind, each pinned here:

* a RESTART: the boot's resume pass (``build.resume_after_restart``) does not
  carry the cut-off turn on; its kept conversation goes (Retry stays);
* an ACCOUNT'S LIMIT: the turn's end never arms the wait that would carry it
  on by itself (``build._keep_account_limit``); the bell says nothing waits;
* "Resume when ready" pressed on its card is refused in words;
* a wait armed anyway (an older record, the user's press for an earlier
  reply) is never carried on — nor moved within its group — by the wait loop
  (``build.resume_due``): the refusal ends the wait, said on the card.

Each runs the REAL app, the real build turn and the real resume pass / wait
loop; the restart is a second app on the same home. A person's own reply is
the control: it IS carried on (each door's own suite pins that in full).
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from iron_jarvis.agents import model_team as MT
from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.routes import build as build_routes
from iron_jarvis.harness import night as N
from iron_jarvis.harness import reply_record as RR
from iron_jarvis.harness import sessions as S
from tests.test_build_account_turns_v1368 import _events, _finish, _session
from tests.test_build_accounts_v1368 import Behaviour, enable, isolate, make_fake, wire_doubles
from tests.test_build_resume_v1391 import Hold, _reboot, _write
from tests.test_build_sessions_v1367 import Script, asgi, messages_of, new_session, setup_of, until, wire

GUARDED = [N.BY_CI, N.BY_SETTLE, N.BY_COMMENTS]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    # The session's model is on the user's plan (a model billed per use is
    # held to the pay-per-use limit: ``test_pr_comments_night``'s own tests).
    monkeypatch.setattr(MT, "cost_type", lambda *a, **k: MT.COST_PLAN)
    yield from isolate(tmp_path, monkeypatch)


@pytest.fixture()
def home(tmp_path) -> str:
    return str(tmp_path / "home")


@pytest.fixture()
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    (folder / "app.py").write_text("x = 1\n", encoding="utf-8")
    harness = folder / ".ironjarvis" / "harness"
    harness.mkdir(parents=True)
    (harness / "finish.toml").write_text("enabled = false\n", encoding="utf-8")
    return folder


def _question(app, sid: str, turn_id: str) -> dict:
    return next(m for m in messages_of(app, sid) if m.get("role") == "user" and m.get("turnId") == turn_id)


async def _start(app, sid: str, turn_id: str, starter: str):
    """The turn as its owner starts it (a hidden carry-on question), or the
    person's own message (the control)."""
    if starter == N.BY_PERSON:
        return await build_routes.start_build_turn(app.state.d, sid, "make three files", turn_id)
    return await build_routes.start_build_turn(app.state.d, sid, "Answer review comment 1 of 1.", turn_id,
                                               continuation=True, started_by=starter)


# --------------------------------------------------------------------------- #
# a restart
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("starter", [*GUARDED, N.BY_PERSON])
async def test_a_guarded_turn_a_restart_cut_off_is_never_carried_on_by_itself(home, work, starter):
    first = create_app(home)
    sid = new_session(first, work)["id"]
    # The session's own posture is the loosest there is.
    S.update(first.state.platform.engine, sid, setup={"approval_mode": "yolo"})
    hold = Hold()
    wire(first, Script([_write("c1", "one.txt", "1"), hold]))
    await _start(first, sid, "bt-g", starter)
    await asyncio.wait_for(hold.reached.wait(), 60)
    q = _question(first, sid, "bt-g")
    assert q.get(build_routes.GUARDED_KEY) == (starter if starter != N.BY_PERSON else None), q
    await first.state.platform.turn_logs.shutdown()
    hold.gate.set()
    assert (work / "one.txt").read_text() == "1"
    assert RR.has_record(first.state.platform.engine, "bt-g"), "the cut-off turn kept nothing to carry on"

    second = _reboot(home)
    script = wire(second, Script([_write("c2", "two.txt", "2"), "Done."]))
    carried = await build_routes.resume_after_restart(second.state.d)
    engine = second.state.platform.engine
    if starter == N.BY_PERSON:
        # The control: a person's reply IS carried on by the same pass.
        assert carried == [sid]
        logs = second.state.platform.turn_logs
        new = await until(lambda: next((lg for lg in list(logs._logs.values()) if lg.thread_id == sid), None))
        await until(lambda: new.status != "running", 30)
        assert (work / "two.txt").read_text() == "2"
        return
    assert carried == [], f"a {starter} turn was carried on by itself after a restart"
    assert script.calls == [] and not (work / "two.txt").exists(), "the carried-on turn worked"
    # Its kept conversation went: Retry stays, as for any reply not carried on.
    assert not RR.has_record(engine, "bt-g")
    cut = next(m for m in messages_of(second, sid) if m["role"] == "assistant" and m.get("turnId") == "bt-g")
    assert cut["interrupted"] is True, cut
    assert not [m for m in messages_of(second, sid) if m.get("resumedFrom") == "bt-g"]


def test_the_guarded_reading_is_the_carried_turns_own_question_or_the_newest():
    msgs = [
        {"role": "user", "content": "fix it", "turnId": "t1"},
        {"role": "assistant", "content": "ok", "turnId": "t1"},
        {"role": "user", "content": "Answer review comment 1 of 1.", "turnId": "t2", "continuation": True,
         build_routes.GUARDED_KEY: N.BY_COMMENTS},
        {"role": "user", "content": "a note", "turnId": "t2", "steer": True},
        {"role": "assistant", "content": "done", "turnId": "t2"},
    ]
    assert build_routes.guarded_turn(msgs, "t2") == N.BY_COMMENTS
    assert build_routes.guarded_turn(msgs, "t1") == ""
    # No id: the NEWEST question (a steer note is never one).
    assert build_routes.guarded_turn(msgs) == N.BY_COMMENTS
    msgs.append({"role": "user", "content": "now this", "turnId": "t3"})
    assert build_routes.guarded_turn(msgs) == ""
    # Only the guarded starters count (a word written there by anything else does not).
    assert build_routes.guarded_turn([{"role": "user", "turnId": "x", build_routes.GUARDED_KEY: "night"}]) == ""
    assert set(N.GUARDED_STARTERS) == {N.BY_CI, N.BY_SETTLE, N.BY_COMMENTS}


# --------------------------------------------------------------------------- #
# an account's limit
# --------------------------------------------------------------------------- #


@pytest.fixture
def fake(tmp_path):
    f = make_fake(tmp_path)
    f.park_seconds = 600
    yield f
    f.stop()


def _reset(fake, pid: str = "c-work") -> None:
    st = fake.states[pid]
    st["status"] = "ready"
    st.pop("parkedUntil", None)
    st.pop("parkedReason", None)


async def _limited(app, work, monkeypatch, starter: str, turn_id: str = "lim-g", groups=None):
    await enable(app)
    beh = wire_doubles(app, monkeypatch, Behaviour(["LIMIT", "Carried on."]))
    if groups is not None:
        status, body = await asgi(app, "PUT", "/settings/values", {"values": {"account_groups": groups}})
        assert status == 200, body
    sid = await _session(app, work)
    S.update(app.state.platform.engine, sid, setup={"approval_mode": "yolo"})
    await _start(app, sid, turn_id, starter)
    frames = await _finish(app, turn_id)
    assert [e for e, _ in frames][-2:] == ["account_limit", "error"], frames[-3:]
    return beh, sid


@pytest.mark.parametrize("starter", [*GUARDED, N.BY_PERSON])
async def test_a_guarded_turn_at_its_accounts_limit_arms_no_wait_and_its_card_refuses_the_press(
    tmp_path, fake, work, monkeypatch, starter,
):
    app = create_app(str(tmp_path / "home"))
    beh, sid = await _limited(app, work, monkeypatch, starter)
    setup = setup_of(app, sid)
    assert setup["account_limit"]["turn_id"] == "lim-g"
    said = await until(lambda: _events(app, "build.account_limit"))
    if starter == N.BY_PERSON:
        # The control: a person's reply arms its wait by itself.
        assert setup["account_wait"]["auto"] is True and said[-1]["waiting"] is True
        return
    assert "account_wait" not in setup, f"a {starter} turn armed the wait that carries it on by itself"
    assert said[-1]["waiting"] is False, "the bell said it carries on by itself"
    status, body = await asgi(app, "POST", f"/build/sessions/{sid}/resume-when-ready")
    assert status == 409 and body["detail"] == build_routes.GUARDED_CARRY_ON, (status, body)
    assert "account_wait" not in setup_of(app, sid)
    assert len(beh.calls) == 1


@pytest.mark.parametrize("starter", GUARDED)
async def test_a_wait_armed_anyway_never_carries_a_guarded_turn_on(tmp_path, fake, work, monkeypatch, starter):
    """An older record, or the user's press for an earlier reply: the wait
    loop's own start refuses, the wait ends, and its card says why."""
    app = create_app(str(tmp_path / "home"))
    beh, sid = await _limited(app, work, monkeypatch, starter)
    engine = app.state.platform.engine
    wait = {**build_routes.wait_record(setup_of(app, sid), None), "auto": True}
    S.update(engine, sid, setup={"account_wait": wait})
    _reset(fake)
    assert await build_routes.resume_due(app.state.d, now=utcnow() + timedelta(minutes=30)) == []
    assert len(beh.calls) == 1, "the wait carried the guarded turn on"
    setup = setup_of(app, sid)
    assert "account_wait" not in setup
    assert build_routes.GUARDED_CARRY_ON in setup["account_limit"]["wait_ended"], setup["account_limit"]
    assert not [m for m in messages_of(app, sid) if m.get("role") == "user" and m.get("content") == build_routes.CONTINUE_TEXT]


@pytest.mark.parametrize("starter", GUARDED)
async def test_a_wait_never_moves_a_guarded_turn_to_another_account_of_its_group(
    tmp_path, fake, work, monkeypatch, starter,
):
    app = create_app(str(tmp_path / "home"))
    beh, sid = await _limited(app, work, monkeypatch, starter, groups={"Work": ["c-work", "c-spare"]})
    assert "account_wait" not in setup_of(app, sid)
    engine = app.state.platform.engine
    wait = build_routes.wait_record(setup_of(app, sid), None)
    wait.update(auto=True, group="Work", next_check_at=wait["armed_at"])
    S.update(engine, sid, setup={"account_wait": wait})
    for _ in range(2):
        assert await build_routes.resume_due(app.state.d) == []
    assert len(beh.calls) == 1, "the guarded turn was moved to another account and carried on"
    setup = setup_of(app, sid)
    assert setup["account"] == "c-work" and not _events(app, "build.resumed")
    assert not [m for m in messages_of(app, sid) if m.get("accountMove")]
