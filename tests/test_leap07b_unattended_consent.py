"""Next leaps 07-b: running with nobody there needs BOTH yeses, every run.

* No yes at all: the run asks (Needs you) and nothing is opened.
* Every site has its "nobody there" yes but the schedule holds no standing OK:
  the REAL registry refuses (its ask has nobody to answer it).
* The standing OK but one site without its yes: refused, the site named.
* An edited ``steps.json`` (a new hash): the old OK covers nothing, it asks.
* The yes names every site, once per site, by name: a list that is not the
  recording's sites changes nothing.
* The card can turn a site's "nobody there" yes off, never on.
* A recording that asks for values, or has no check, cannot be scheduled.
* Asked for in chat (``schedule_create``), the schedule goes through the same
  checks, Your browser is refused, and its first run still asks for Allow.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.browser import recording as R
from iron_jarvis.browser import replay as RP
from iron_jarvis.core.grants import args_hash
from iron_jarvis.scheduling.checks import ScheduleRefused, check_payload

from ._fakes.jarvis_replay import NAME, SCHEDULE, default_steps, fire, setup


@pytest.fixture
def jarvis(platform):
    yield platform
    platform.jarvis_browser.backend.shutdown()


def _grants(platform):
    return [g for g in platform.grants.list("schedule") if g.scope_id == SCHEDULE]


def test_with_no_yes_it_asks_and_opens_nothing(jarvis):
    host = setup(jarvis, allow=False)
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU
    assert "with nobody there" in words
    assert host.started == 0 and host.calls == []


def test_the_sites_yes_alone_is_not_enough_the_registry_refuses(jarvis):
    host = setup(jarvis, allow=False)
    rec = R.load_recording(jarvis, NAME)
    for h in rec.hosts:
        jarvis.jarvis_browser.sites.set_unattended(h, True)
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU and words == RP.CONSENT_NEEDED.format(name=SCHEDULE)
    assert host.calls == []


def test_the_standing_ok_without_a_sites_yes_is_refused_by_site(jarvis):
    host = setup(jarvis)
    jarvis.jarvis_browser.sites.set_unattended("reports.example", False)
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU
    assert "reports.example" in words and "nobody there" in words
    assert host.calls == []


def test_an_edited_recording_asks_again(jarvis):
    host = setup(jarvis)
    rec = R.load_recording(jarvis, NAME)
    doc = json.loads(rec.path.read_text(encoding="utf-8"))
    doc["steps"][3]["fixed"] = "monthly"
    rec.path.write_text(json.dumps(doc), encoding="utf-8")
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU and words == RP.CONSENT_NEEDED.format(name=SCHEDULE)
    assert host.calls == []
    # Allowed again, it runs: the OK names the new hash.
    RP.allow_schedule(jarvis, SCHEDULE, rec.hosts)
    status, words, _row = fire(jarvis)
    assert status == RP.DONE, words


def test_the_standing_ok_is_for_the_exact_name_and_hash(jarvis):
    setup(jarvis)
    rec = R.load_recording(jarvis, NAME)
    held = _grants(jarvis)
    assert len(held) == 1 and held[0].tool == RP.REPLAY_TOOL
    # Its row lists it in plain words, never the tool's name and arguments.
    assert held[0].label == f"Run the recorded task “{NAME}” in the Jarvis browser with nobody there"
    assert held[0].args_hash == args_hash(RP.REPLAY_TOOL, {"skill": NAME, "steps": rec.sha})
    # It lasts 30 days (the Handbook says so); then the row asks again.
    assert held[0].expires_at is not None
    assert round((held[0].expires_at - held[0].created_at).total_seconds() / 86400) == 30


def test_the_yes_must_name_every_site(jarvis):
    setup(jarvis, allow=False)
    with pytest.raises(RP.ReplayRefused):
        RP.allow_schedule(jarvis, SCHEDULE, ["other.example"])
    with pytest.raises(RP.ReplayRefused):
        RP.allow_schedule(jarvis, SCHEDULE, [])
    assert _grants(jarvis) == []
    assert jarvis.jarvis_browser.sites.get("reports.example") is None
    state = RP.consent_state(jarvis, SCHEDULE)
    assert state["allowed"] is False and state["sites"] == [{"host": "reports.example", "allowed": False}]


def test_the_card_turns_nobody_there_off_never_on(tmp_path, monkeypatch):
    from iron_jarvis.daemon.app import create_app

    monkeypatch.setenv("IRONJARVIS_TOKEN", "test-bearer-07b")
    app = create_app(str(tmp_path / "home"))
    h = {"Authorization": "Bearer test-bearer-07b"}
    with TestClient(app) as c:
        sites = app.state.platform.jarvis_browser.sites
        sites.set_unattended("reports.example", True)
        on = c.patch("/browser/jarvis/sites/reports.example", json={"access": "act", "unattended": True}, headers=h)
        assert on.status_code == 400
        off = c.patch("/browser/jarvis/sites/reports.example", json={"access": "act", "unattended": False}, headers=h)
        assert off.status_code == 200 and off.json()["unattended"] is False
        # Switched off and on again, the old yes does not come back by itself.
        sites.set_unattended("reports.example", True)
        assert c.patch("/browser/jarvis/sites/reports.example", json={"access": "off"}, headers=h).json()["unattended"] is False
        again = c.patch("/browser/jarvis/sites/reports.example", json={"access": "act"}, headers=h)
        assert again.status_code == 200 and again.json()["unattended"] is False
        app.state.platform.jarvis_browser.backend.shutdown()


def test_a_recording_that_asks_for_values_or_has_no_check_cannot_be_scheduled(jarvis):
    setup(jarvis, allow=False)
    steps = default_steps()
    steps[3] = {**steps[3], "fixed": None}
    R.save_recording(jarvis, {"name": "Asks each time", "steps": steps, "proof": [{"kind": "text_present", "value": "Saved"}]})
    R.save_recording(jarvis, {"name": "Checks nothing", "steps": default_steps(), "proof": []})
    for skill, words in (("Asks each time", "asks for values"), ("Checks nothing", "no check")):
        with pytest.raises(ScheduleRefused) as err:
            check_payload(jarvis, "s2", "task", {"task": "x", "browser": "jarvis", "replay": skill})
        assert words in err.value.detail


def test_a_schedule_with_the_jarvis_browser_off_is_refused(jarvis):
    setup(jarvis, allow=False)
    jarvis.config.jarvis_browser_access = "off"
    with pytest.raises(ScheduleRefused) as err:
        check_payload(jarvis, "s3", "task", {"task": "x", "browser": "jarvis", "replay": NAME})
    assert "Jarvis browser is off" in err.value.detail


def test_a_schedule_asked_for_in_chat_takes_the_same_checks_and_still_asks(jarvis, tmp_path):
    import asyncio

    from iron_jarvis.tools.base import ToolContext

    host = setup(jarvis, allow=False, schedule="unused")
    ctx = ToolContext(
        workspace=tmp_path, session_id="chat-1", agent_run_id="r",
        config=jarvis.config, event_bus=jarvis.event_bus, engine=jarvis.engine,
    )

    def make(name: str, browser: str):
        args = {"name": name, "cron": "0 7 * * 1", "task": "Export my weekly report",
                "payload": {"browser": browser, "replay": NAME}}
        return asyncio.run(jarvis.registry.invoke(
            "schedule_create", args, ctx, jarvis.permissions, session_allow=["schedule_create"],
        ))

    yours = make("from-chat-yours", "yours")
    assert not yours.ok and "never in Your browser" in (yours.error or "")
    assert jarvis.scheduler.get("from-chat-yours") is None
    made = make("from-chat", "jarvis")
    assert made.ok, made.error
    status, words, _row = fire(jarvis, "from-chat")
    assert status == RP.NEEDS_YOU and words == RP.CONSENT_NEEDED.format(name="from-chat")
    assert host.calls == []


def test_the_tool_itself_refuses_a_hash_that_is_not_the_recordings(jarvis, tmp_path):
    """Even with the step lifted for this one call, the replay runs only the
    exact recording the OK names: an old hash asks again, nothing opened."""
    import asyncio

    from iron_jarvis.tools.base import ToolContext

    host = setup(jarvis)
    ctx = ToolContext(
        workspace=tmp_path, session_id=RP.SESSION_PREFIX + "t", agent_run_id="r", cannot_ask=True,
        config=jarvis.config, event_bus=jarvis.event_bus, engine=jarvis.engine,
    )
    out = asyncio.run(jarvis.registry.invoke(
        RP.REPLAY_TOOL, RP.replay_args(NAME, "0" * 64), ctx, jarvis.permissions, session_allow=[RP.REPLAY_TOOL],
    ))
    assert not out.ok and "changed since it was allowed" in (out.error or "") and NAME in (out.error or "")
    assert (out.data or {}).get("status") == RP.NEEDS_YOU
    assert host.calls == [] and host.started == 0


def test_a_deny_on_the_recorded_task_itself_is_never_lifted(jarvis):
    """Settings › Permissions at Deny for browser_replay refuses every run,
    the schedule's standing OK and each site's yes notwithstanding; the
    refusal is the REAL registry's (its ledger row), and nothing is opened."""
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation

    host = setup(jarvis)
    jarvis.config.permissions[RP.REPLAY_TOOL] = "deny"
    jarvis.permissions._base[RP.REPLAY_TOOL] = "deny"  # as settings/writer sets it
    status, words, row = fire(jarvis)
    assert status == RP.FAILED and words == RP.DENIED.format(name=NAME)
    assert host.started == 0 and host.calls == []
    with session_scope(jarvis.engine) as db:
        rows = db.exec(select(ToolInvocation).where(ToolInvocation.tool == RP.REPLAY_TOOL)).all()
        assert len(rows) == 1 and rows[0].ok is False
    # An Allow there is lowered to ask: only the standing OK lifts it.
    jarvis.permissions._base[RP.REPLAY_TOOL] = "allow"
    for g in _grants(jarvis):
        jarvis.grants.revoke(g.id)
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU and words == RP.CONSENT_NEEDED.format(name=SCHEDULE)
    assert host.calls == []


def test_a_local_only_schedule_never_runs_a_recorded_task(jarvis):
    import asyncio

    host = setup(jarvis)
    payload = {**jarvis.scheduler.get(SCHEDULE).decoded_payload(), "local_only": True}
    with pytest.raises(ScheduleRefused) as err:
        check_payload(jarvis, "local", "task", payload)
    assert err.value.detail == RP.LOCAL_ONLY_REFUSAL
    status, words, _row = asyncio.run(RP.fire(jarvis, SCHEDULE, payload))
    assert status == RP.FAILED and words == RP.LOCAL_ONLY_REFUSAL
    assert host.started == 0 and host.calls == []


def test_a_local_only_run_is_refused_by_the_jarvis_browser_too(jarvis, monkeypatch):
    """The second wall: with the schedule's check out of the way, the run's
    Local only scope still reaches 07-a's own refusal; nothing is opened."""
    import asyncio

    from iron_jarvis.browser.managed_backend import LOCAL_ONLY

    host = setup(jarvis)
    monkeypatch.setattr(RP, "check_schedule_knob", lambda platform, payload: None)
    payload = {**jarvis.scheduler.get(SCHEDULE).decoded_payload(), "local_only": True}
    status, words, _row = asyncio.run(RP.fire(jarvis, SCHEDULE, payload))
    # 07-c: Local only work opens only this PC and the network; the first
    # step's public address is refused in those words before Edge starts.
    # The recorded task's blank first tab may start Edge, behind the refusing
    # proxy only; no page is opened.
    assert status == RP.FAILED and LOCAL_ONLY in words, words
    assert not [c for c in host.calls if c[0] == "goto"], host.calls
    assert host.started == 0 or getattr(host, "local_only", None) is True


def test_allowing_an_edited_recording_takes_the_old_ok_back(jarvis):
    setup(jarvis)
    rec = R.load_recording(jarvis, NAME)
    doc = json.loads(rec.path.read_text(encoding="utf-8"))
    doc["steps"][3]["fixed"] = "monthly"
    rec.path.write_text(json.dumps(doc), encoding="utf-8")
    RP.allow_schedule(jarvis, SCHEDULE, rec.hosts)
    held = _grants(jarvis)
    new = R.load_recording(jarvis, NAME)
    assert [g.args_hash for g in held] == [args_hash(RP.REPLAY_TOOL, RP.replay_args(NAME, new.sha))]


def test_a_stopped_run_still_writes_its_result(jarvis, monkeypatch):
    import asyncio

    setup(jarvis)

    async def stopped(*_a, **_kw):
        raise asyncio.CancelledError

    monkeypatch.setattr(jarvis.registry, "invoke", stopped)
    with pytest.raises(asyncio.CancelledError):
        fire(jarvis)
    run = RP.last_runs(jarvis.engine, [SCHEDULE])[SCHEDULE]
    assert run["status"] == RP.FAILED and run["words"] == RP.STOPPED


def test_a_site_switched_off_and_on_again_asks_again(jarvis):
    host = setup(jarvis)
    sites = jarvis.jarvis_browser.sites
    assert sites.unattended_ok("reports.example")
    sites.set_access("reports.example", "off")
    sites.set_access("reports.example", "act")
    assert sites.get("reports.example")["unattended"] is False
    status, words, _row = fire(jarvis)
    assert status == RP.NEEDS_YOU
    assert "reports.example" in words and "nobody there" in words
    assert host.calls == []
