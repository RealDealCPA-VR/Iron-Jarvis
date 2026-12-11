"""Next leaps 07-c: agents may browse in the Jarvis browser on their own,
inside a site's consent.

A schedule that says it uses the Jarvis browser (``browser: "jarvis"``) runs
its agent with the browser tools, bound to the Jarvis browser, with nobody
there. Driven through the REAL scheduler, orchestrator, agent runtime,
registry, permission engine, browser tools, risk door and ``ManagedBackend``;
only the model (a scripted stream) and Edge (``FakePageHost``) are doubles.

* It reads a signed-in page on a site it may read, and the FIRST action
  outside the site's consent stops the run, "Needs you", the site named, and
  nothing is clicked (the done line).
* It clicks on a site at "Read and act" that may run with nobody there.
* A site with no yes is never opened; a site switched off neither.
* Every flag of the risk door stops it (a "Delete" button), never parks it.
* The computer-use step budget (``policy.max_steps``) stops it.
* Your browser is never used; a Deny on a browser tool still denies.
* A schedule without the word holds no browser tool at all.
* The word is refused while the Jarvis browser is off, and anything but
  "jarvis" is refused.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from sqlmodel import select

from iron_jarvis.browser import unattended as U
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import EventRecord, ToolInvocation
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.scheduling.checks import ScheduleRefused, check_payload
from iron_jarvis.scheduling.knobs import session_options

from ._fakes.jarvis_page_host import FakePageHost, button, install

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(240)]

INBOX = "https://mail.example/inbox"
SHOP = "https://shop.example/cart"
OTHER = "https://news.example/today"

SITES = {
    INBOX: ("Inbox", "Signed in as Sam. You have 3 new messages.", [button("e1", "Archive")]),
    SHOP: ("Cart", "Your cart.", [button("e7", "Delete account"), button("e8", "Next page")]),
    OTHER: ("Today", "The news.", [button("e9", "More")]),
}


def _scripted(steps, calls: list | None = None):
    state = {"n": 0}

    async def fake_stream(*, system=None, messages=None, tools=None, **kw):
        i = state["n"]
        state["n"] += 1
        if calls is not None:
            calls.append(sorted(t.get("name") for t in (tools or []) if isinstance(t, dict)))
        if i < len(steps):
            resp = LLMResponse(text="", tool_calls=list(steps[i]))
        else:
            resp = LLMResponse(text="Done.")
            yield {"type": "text", "text": "Done."}
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    return fake_stream


def _call(cid: str, name: str, **args) -> ToolCall:
    return ToolCall(id=cid, name=name, arguments=args)


@pytest.fixture
def jarvis(tmp_path):
    # The real daemon's platform (its orchestrator runs the schedule's agent).
    platform = create_app(str(tmp_path / "home")).state.platform
    runtime = platform.jarvis_browser
    host = FakePageHost(SITES)
    install(runtime.backend, host)
    platform.config.jarvis_browser_access = "interactive"
    yield platform, host
    runtime.backend.shutdown()


def _schedule(platform, name="morning-mail", *, browser: "str | None" = "jarvis"):
    payload = {"task": "Look at my inbox in the Jarvis browser"}
    if browser is not None:
        payload["browser"] = browser
    platform.scheduler.add_task(name, "0 7 * * *", kind="task", payload=payload)
    return name


async def _fire(platform, name: str) -> SessionRow:
    await platform.scheduler.run_now(name)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        with session_scope(platform.engine) as db:
            rows = list(db.exec(select(SessionRow).where(SessionRow.origin == f"schedule:{name}")))
            for row in rows:
                if row.finished_at is not None and row.outcome is not None:
                    db.expunge(row)
                    return row
        await asyncio.sleep(0.05)
    raise AssertionError(f"the run of {name} did not finish")


def run(platform, name: str, steps, calls: list | None = None) -> SessionRow:
    platform.router.stream = _scripted(steps, calls)
    return asyncio.run(_fire(platform, name))


def ledger(platform, sid: str) -> list[ToolInvocation]:
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(ToolInvocation).where(ToolInvocation.session_id == sid)))
        for r in rows:
            db.expunge(r)
    return sorted(rows, key=lambda r: r.created_at)


def asks(platform, sid: str) -> int:
    with session_scope(platform.engine) as db:
        return len(list(db.exec(select(EventRecord).where(
            EventRecord.type == EventType.APPROVAL_REQUESTED, EventRecord.session_id == sid,
        ))))


def ops(host) -> list[str]:
    return [c[0] for c in host.calls]


# --------------------------------------------------------------------------- #
# the done line
# --------------------------------------------------------------------------- #


def test_a_scheduled_run_reads_a_signed_in_page_and_stops_at_the_first_act_outside_consent(jarvis):
    """DONE LINE. MUTATION (red): lift every call in ``unattended.judge``
    (return ``_LIFT`` before the consent look) -> the click is made; drop
    ``_jarvis_stop_of`` in the runtime -> the model gets a fourth turn; drop
    ``jarvis_stopped`` in ``agents/outcome`` -> the run reads Done."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_access("mail.example", "read")
    name = _schedule(platform)
    turns: list = []
    row = run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
        [_call("c1", "browser_click", target={"element_id": "e1"})],
        [_call("r2", "browser_read_page")],
    ], turns)
    assert session_options(row).get(U.RUN_OPTION) is True
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [
        ("browser_navigate", True), ("browser_read_page", True), ("browser_click", False),
    ], [(r.tool, r.ok, r.output[:160]) for r in rows]
    # It READ the signed-in page (its words reached the model's ledger row).
    assert "Signed in as Sam" in rows[1].output
    # The click was stopped with a reason that names the site.
    stop = rows[2].output
    assert stop.startswith(U.STOP_LEAD) and "mail.example" in stop and "may only read" in stop, stop
    assert "click" not in ops(host), host.calls
    # Stopped AT it: the model had no further turn to work around it.
    assert len(turns) == 3, turns
    assert row.outcome == "needs_you", row.outcome
    assert U.STOP_LEAD in str(row.summary or ""), row.summary
    # Nobody was asked: a run with nobody there never parks on a card.
    assert asks(platform, row.id) == 0


def test_it_acts_on_a_site_that_may_run_with_nobody_there(jarvis):
    """MUTATION (red): drop the lift (``session_allow`` in the registry's
    07-c block) -> the click waits for a card nobody answers; drop the run
    tools' arming in the runtime -> the roster refuses them."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_unattended("mail.example", True)
    name = _schedule(platform)
    turns: list = []
    row = run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
        [_call("c1", "browser_click", target={"element_id": "e1"})],
    ], turns)
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [
        ("browser_navigate", True), ("browser_read_page", True), ("browser_click", True),
    ], [(r.tool, r.ok, r.output[:160]) for r in rows]
    assert "click" in ops(host)
    assert row.outcome == "completed", row.outcome
    assert asks(platform, row.id) == 0
    # The run held the browser tools, told they are the Jarvis browser's.
    assert "browser_click" in turns[0] and "browser_replay" not in turns[0]


def test_act_without_the_nobody_there_yes_stops(jarvis):
    platform, host = jarvis
    platform.jarvis_browser.sites.set_access("mail.example", "act")
    name = _schedule(platform)
    row = run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
        [_call("c1", "browser_click", target={"element_id": "e1"})],
    ])
    stop = ledger(platform, row.id)[-1]
    assert stop.tool == "browser_click" and not stop.ok
    assert stop.output == U.NOT_NOBODY_THERE.format(host="mail.example"), stop.output
    assert "click" not in ops(host)
    assert row.outcome == "needs_you"


def test_a_site_with_no_yes_is_never_opened(jarvis):
    """MUTATION (red): treat a missing row as read in ``read_words`` -> Edge
    starts and the page is opened."""
    platform, host = jarvis
    name = _schedule(platform)
    row = run(platform, name, [[_call("n1", "browser_navigate", url=OTHER)]])
    (stop,) = ledger(platform, row.id)
    assert stop.output == U.NO_YES.format(host="news.example"), stop.output
    assert host.started == 0 and host.calls == []
    assert row.outcome == "needs_you"
    # And no row was written for it: the yes is the person's, by name.
    assert platform.jarvis_browser.sites.get("news.example") is None


def test_a_site_switched_off_is_never_opened(jarvis):
    platform, host = jarvis
    platform.jarvis_browser.sites.set_access("news.example", "off")
    name = _schedule(platform)
    row = run(platform, name, [[_call("n1", "browser_create_tab", url=OTHER)]])
    (stop,) = ledger(platform, row.id)
    assert stop.output == U.SITE_OFF.format(host="news.example"), stop.output
    assert host.calls == []


def test_every_risk_door_flag_stops_the_run(jarvis):
    """Paying, deleting, a password: the door's flag stops the run; nothing
    is clicked and no card waits. MUTATION (red): drop the run's branch
    before ``_require_approval`` in ``_ActingTool.execute`` -> the run parks
    on an approval nobody answers."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_unattended("shop.example", True)
    name = _schedule(platform)
    row = run(platform, name, [
        [_call("n1", "browser_navigate", url=SHOP)],
        [_call("r1", "browser_read_page")],
        [_call("c1", "browser_click", target={"element_id": "e7"})],
    ])
    stop = ledger(platform, row.id)[-1]
    assert stop.tool == "browser_click" and not stop.ok
    assert stop.output.startswith(U.STOP_LEAD) and "nobody was there" in stop.output, stop.output
    assert "click" not in ops(host)
    assert row.outcome == "needs_you"
    assert asks(platform, row.id) == 0


def test_the_step_budget_stops_the_run(jarvis):
    """MUTATION (red): skip ``take_steps`` in ``judge`` -> the third step
    runs."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_unattended("shop.example", True)
    platform.jarvis_browser.policy.max_steps = 2
    name = _schedule(platform)
    row = run(platform, name, [
        [_call("n1", "browser_navigate", url=SHOP)],
        [_call("s1", "browser_scroll", direction="down")],
        [_call("s2", "browser_scroll", direction="down")],
    ])
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [
        ("browser_navigate", True), ("browser_scroll", True), ("browser_scroll", False),
    ], [(r.tool, r.ok, r.output[:160]) for r in rows]
    assert rows[-1].output == U.OUT_OF_STEPS.format(n=2)
    assert ops(host).count("scroll") == 1
    assert row.outcome == "needs_you"


def test_your_browser_is_never_used(jarvis):
    platform, host = jarvis
    platform.jarvis_browser.sites.set_unattended("mail.example", True)
    name = _schedule(platform)
    row = run(platform, name, [[_call("n1", "browser_navigate", url=INBOX, browser="yours")]])
    (stop,) = ledger(platform, row.id)
    assert stop.output == U.NEVER_YOURS, stop.output
    assert host.calls == []
    assert row.outcome == "needs_you"


def test_a_deny_still_denies(jarvis):
    """The deny floor stands: no site's yes lifts a Deny. MUTATION (red):
    put the 07-c lift after ``authorize`` as an allow -> the click runs."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_unattended("mail.example", True)
    platform.config.permissions["browser_click"] = "deny"
    platform.permissions._base["browser_click"] = "deny"
    name = _schedule(platform)
    row = run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
        [_call("c1", "browser_click", target={"element_id": "e1"})],
    ])
    click = ledger(platform, row.id)[-1]
    assert click.tool == "browser_click" and not click.ok
    assert "click" not in ops(host)


def test_a_schedule_without_the_word_holds_no_browser_tool(jarvis):
    """MUTATION (red): arm the run tools for every run -> the model is
    offered them."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_unattended("mail.example", True)
    name = _schedule(platform, "plain", browser=None)
    turns: list = []
    row = run(platform, name, [[_call("n1", "browser_navigate", url=INBOX)]], turns)
    # (A builder's roster has always held the three status reads, which name
    # no page; never a page read, an open or an act.)
    held = {n for n in turns[0] if n.startswith("browser_")}
    assert held <= set(U.NO_SITE_READS), held
    assert U.RUN_OPTION not in session_options(row)
    assert host.calls == []


@pytest.mark.parametrize(("why", "stop"), [
    ("off", U.OFF_STOP), ("window", U.WINDOW_STOP), ("recording", U.RECORDING_STOP),
])
def test_a_jarvis_browser_it_cannot_use_now_stops_the_run_at_once(jarvis, monkeypatch, why, stop):
    """07-c review (the reviewer's note): fired while the Jarvis browser is
    off, its sign-in window is open or a task is being recorded in it, the
    run stops at the first refusal, "Needs you", in words that say what to
    do; the model gets no second turn. MUTATION (red): drop the
    ``held_stop`` look in ``unattended.after_call`` (off) or in
    ``browser/tools`` before the refusal (window, recording) -> the run goes
    on and reads Done."""
    platform, host = jarvis
    platform.jarvis_browser.sites.set_unattended("mail.example", True)
    name = _schedule(platform)
    backend = platform.jarvis_browser.backend
    if why == "off":
        platform.config.jarvis_browser_access = "off"
    elif why == "window":
        monkeypatch.setattr(backend, "window_open", lambda: True)
    else:
        monkeypatch.setattr(backend, "recording", lambda: True)
    turns: list = []
    row = run(platform, name, [
        [_call("n1", "browser_navigate", url=INBOX)],
        [_call("r1", "browser_read_page")],
    ], turns)
    rows = ledger(platform, row.id)
    assert [(r.tool, r.ok) for r in rows] == [("browser_navigate", False)], [
        (r.tool, r.ok, r.output[:160]) for r in rows]
    assert rows[0].output == stop, rows[0].output
    assert len(turns) == 1, turns
    assert row.outcome == "needs_you", row.outcome
    assert host.calls == []
    assert asks(platform, row.id) == 0


def test_the_word_is_refused_while_the_jarvis_browser_is_off(jarvis):
    platform, _host = jarvis
    platform.config.jarvis_browser_access = "off"
    with pytest.raises(ScheduleRefused) as err:
        check_payload(platform, "x", "task", {"task": "t", "browser": "jarvis"})
    assert err.value.detail == U.OFF_REFUSAL
    platform.config.jarvis_browser_access = "read_only"
    check_payload(platform, "x", "task", {"task": "t", "browser": "jarvis"})
    with pytest.raises(ScheduleRefused):
        check_payload(platform, "x", "task", {"task": "t", "browser": "yours"})


def test_the_mark_is_the_runs_own_option_never_a_call_argument(jarvis):
    """A chat or any run without the option never binds a call to the
    Jarvis browser this way: ``ToolContext.jarvis_run`` is False by default,
    and ``judge`` lifts nothing outside such a run."""
    from iron_jarvis.tools.base import ToolContext

    platform, _host = jarvis
    ctx = ToolContext(workspace=".", session_id="s", agent_run_id="r", config=platform.config,
                      event_bus=platform.event_bus, engine=platform.engine)
    assert ctx.jarvis_run is False
    tool = platform.registry.get("browser_click")
    verdict = asyncio.run(U.judge(tool, "browser_click", {"jarvis_run": True}, ctx))
    assert verdict == U.Verdict()
