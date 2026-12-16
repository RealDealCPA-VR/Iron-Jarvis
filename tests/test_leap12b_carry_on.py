"""12-b (build-out plan R4.5): carry coding work started from the phone on, in
the same session.

THE PROOF ("done when"): a scripted phone conversation starts one task
(``/code projA: …``, "1"), lists it (``/code``), stops it ("stop 1"), then
says "also add a test for it": the phone chat's ``code_carry_on`` asks "Carry
on in the same session?", "1" queues ONE task that carries the session on
(``continue_thread``), the night shift's own pass starts it, and it runs on
THE SAME branch: the branch holds both turns' commits, the user's main
checkout untouched. Its turn is the phone's (``N.BY_PHONE``), under the
night posture FOR THAT TURN ONLY (the session keeps its own "Always ask"),
its question waits are a night task's (``NightTurn``), and a card that
always asks (the agent's own ``git commit``) is never sent to the phone.

Every check its start would run runs BEFORE the card (``REFUSALS``: too long,
still going, never started, archived, deleted, work on the session from
another door, the session busy on the PC, no branch, its folder gone,
Emergency stop, Local only of the session, the work or the chat with a cloud
model, a sealed folder, the pay-per-use limit): no card, nothing kept. Not
now starts nothing; Carry on checks again, and the record lock refuses work
that lands between. The card reads the account the session is pinned to. A
carry-on that changes nothing never claims the earlier task's commit as its
own.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path

import pytest

from iron_jarvis.agents.orchestrator import EMERGENCY_STOP_REFUSAL
from iron_jarvis.comm import prompts as P
from iron_jarvis.comm.models import PendingPromptRecord
from iron_jarvis.comm.prompts import PendingPromptStore, button_data
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.daemon import chat_turn as CT
from iron_jarvis.daemon.routes import build as build_routes
from iron_jarvis.daemon.routes import chat as chat_routes
from iron_jarvis.daemon.routes import night as night_routes
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.harness import branches as B
from iron_jarvis.harness import night as N
from iron_jarvis.harness import night_morning as M
from iron_jarvis.harness import night_room as NRoom
from iron_jarvis.harness import phone_code as PC
from iron_jarvis.harness import sessions as S
from iron_jarvis.harness import stall
from iron_jarvis.harness.night import NightTaskRecord
from iron_jarvis.providers.adapters.base import ToolCall
from iron_jarvis.providers.failure_words import phone_surface
from iron_jarvis.settings.records_build import CodeCarryOnTool
from iron_jarvis.tools.base import ToolContext
from tests._fakes.phone_back import FakeTelegramBack, press, telegram_back
from tests._fakes.phone_code import ME, prompts, report_json_of, tasks, text
from tests._fakes.phone_files import poller, run
from tests.test_build_git_v1375 import git, make_repo, no_real_gh, snapshot
from tests.test_build_sessions_v1367 import Script, setup_of, wire
from tests.test_leap12b_status_stop import _phone_task, desk  # noqa: F401 — the fixture
from tests.test_script_power_lanes_v1473 import Model, _body, _call

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(600)]

_IDS = itertools.count(700)
PASSING = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_hi(self):\n        self.assertTrue(True)\n"
ENDINGS = ("Iron Jarvis: Done", "Iron Jarvis: Needs you", "Iron Jarvis: Failed", "Iron Jarvis: Checks failed",
           "Iron Jarvis: Stopped")


@pytest.fixture(autouse=True)
def _no_gh(monkeypatch):
    no_real_gh(monkeypatch)


class LastAsk(Script):
    """One scripted model: each turn's moves, picked by the token in the
    LATEST user message that carries one (a carry-on's session holds the
    earlier task's words too)."""

    def __init__(self, plans: dict[str, list]) -> None:
        super().__init__([])
        self.plans = {k: list(v) for k, v in plans.items()}

    async def _next(self, system, messages, tools):
        said = [str(getattr(m, "content", "")) for m in messages if getattr(m, "role", "") == "user"]
        key = next((k for s in reversed(said) for k in self.plans if k in s), "")
        self.calls.append({"tools": [t["name"] for t in tools or []], "task": key})
        moves = self.plans.get(key) or []
        move = moves.pop(0) if (moves and tools) else "Done."
        if callable(move):
            move = await move(self)
        return move


class Gate:
    """A model call held until ``gate`` is set."""

    def __init__(self) -> None:
        self.gate = asyncio.Event()
        self.reached = asyncio.Event()

    async def __call__(self, script):
        self.reached.set()
        await self.gate.wait()
        return "Never said."


async def _ended(app, task_id: str, seconds: float = 240.0) -> dict:
    d = app.state.d
    end = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < end:
        await night_routes.settle_running(d)
        task = N.get_task(app.state.platform.engine, task_id)
        if task["state"] in N.ENDED:
            return task
        await asyncio.sleep(0.1)
    raise AssertionError(f"the task did not end: {N.get_task(app.state.platform.engine, task_id)}")


async def _say(poll, fake, words: str) -> dict:
    fake.updates = [text(next(_IDS), words)]
    res = await poll.poll_once()
    await poll.drain()
    return res[0]


def _branch_files(repo: Path, branch: str) -> list[str]:
    base = git("merge-base", "main", branch, cwd=repo)
    return sorted(ln for ln in git("diff", "--name-only", f"{base}..{branch}", cwd=repo).splitlines() if ln.strip())


def _branch_commits(repo: Path, branch: str) -> list[str]:
    return [ln.strip()[:12] for ln in git("log", "--format=%H", f"main..{branch}", cwd=repo).splitlines() if ln.strip()]


def _ctx(platform, ws: Path) -> ToolContext:
    return ToolContext(workspace=ws, session_id="chat", agent_run_id="chat", config=platform.config,
                       event_bus=platform.event_bus, engine=platform.engine)


# --------------------------------------------------------------------------- #
# the proof: start, stop, carry on, one branch, both commits
# --------------------------------------------------------------------------- #


async def test_a_scripted_conversation_starts_stops_and_carries_on_one_task_and_the_branch_holds_both_commits(
        tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "projA")
    before = snapshot(repo)
    from datetime import datetime

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    engine = platform.engine
    S.create(engine, str(repo), "Earlier work", {})  # a folder the user has used
    today = datetime.now().astimezone().replace(hour=15, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(N, "CLOCK", lambda: today)  # the night window is closed
    monkeypatch.setattr(PC, "_LISTS", {})
    monkeypatch.setattr(N, "card_wait_seconds", lambda config: 0.6)
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    asked: list[tuple[dict, bool]] = []
    real_may_ask = stall.phone_may_ask

    def spy(**kw):
        out = real_may_ask(**kw)
        asked.append((kw, out))
        return out

    monkeypatch.setattr(stall, "phone_may_ask", spy)

    hold = Gate()
    seen: dict = {}

    async def look(script):
        # Inside the carry-on's own turn: which night task it waits as, and
        # who started it (Emergency stop's list).
        turn = N.current()
        seen["night_task"] = turn.task_id if turn is not None else ""
        seen["by"] = sorted({by for th, by in N.unattended_turns().values() if th == seen.get("thread")})
        # The agent's own commit: a card that always asks.
        return [ToolCall(id="c1", name="Bash", arguments={"command": "git commit -am wip"})]

    wire(app, LastAsk({
        "PHONE-TASK": [
            [ToolCall(id="p1", name="Write", arguments={"file_path": "hello.py", "content": "print('hi')\n"})],
            hold,
        ],
        "PHONE-MORE": [
            look,
            [ToolCall(id="c2", name="Write", arguments={"file_path": "test_hello.py", "content": PASSING})],
            "Done PHONE-MORE: the test is there.",
        ],
    }))

    async def chat(platform_, personas, body, **kw):
        # The phone chat's code_carry_on, called as the model calls it.
        out = await CodeCarryOnTool(platform_).execute({"words": "PHONE-MORE also add a test for it"},
                                                       _ctx(platform_, tmp_path))
        assert out.ok, out.error
        return {"reply": "It waits for your answer.", "provider": "mock", "model": "m",
                "tools_used": ["code_carry_on"], "escalate": False, "escalate_reason": "", "documents": []}

    fake = FakeTelegramBack([])
    ch = telegram_back(fake, chat_id=ME)
    platform.notifier.add_channel("tg", ch)  # where the daemon's own handler tells the phone
    poll = poller(platform, ch, turn=chat)
    poll.thread_store.resolve("tg", str(ME), "Val")

    # 1. Start it.
    assert (await _say(poll, fake, "/code projA: PHONE-TASK add hello.py"))["status"] == "code_card"
    assert (await _say(poll, fake, "1"))["status"] == "code_started"
    [first] = N.list_tasks(engine)
    assert (await night_routes.night_pass(app.state.d))["started"] == [first["id"]]
    try:
        await asyncio.wait_for(hold.reached.wait(), 120)
        running = N.get_task(engine, first["id"])
        branch, thread = running["branch"], running["thread_id"]
        seen["thread"] = thread
        assert branch.startswith("ij/") and thread

        # 2. Follow it: /code lists it, numbered.
        res = await _say(poll, fake, "/code")
        assert res["status"] == "code_list", res
        assert f"\n1. Running in projA (branch {branch}): PHONE-TASK add hello.py." in fake.texts[-1], fake.texts[-1]

        # 3. Stop it.
        res = await _say(poll, fake, "stop 1")
        assert res["status"] == "code_stopped", res
        assert fake.texts[-1] == "Iron Jarvis: " + PC.STOPPING.format(name="projA")
        stopped = await _ended(app, first["id"])
    finally:
        hold.gate.set()
    assert stopped["state"] == N.STOPPED, stopped
    assert stopped["commit_sha"], stopped  # its work so far is committed on its branch
    assert _branch_files(repo, branch) == ["hello.py"]
    # The session keeps the user's own posture: make it "Always ask", so the
    # carry-on can only edit unasked under the posture of ITS OWN turn.
    S.update(engine, thread, setup={"approval_mode": "always_ask"})
    kept = {k: setup_of(app, thread).get(k) for k in ("approval_mode", "granted_tools", "cap", "local_only")}
    assert kept["approval_mode"] == "always_ask"

    # 4. "also add a test for it": the card, then Carry on.
    res = await _say(poll, fake, "PHONE-MORE also add a test for it")
    assert res["status"] == "chat" and res["cards"] == 1, res
    card = fake.sent[-1]
    assert card["text"].startswith("Iron Jarvis: Carry on in the same session? It carries on the coding work in "
                                   f"projA ({PC.where_words(str(repo))}) on its branch {branch}"), card["text"]
    assert "What it will do: PHONE-MORE also add a test for it" in card["text"]
    assert [b["text"] for b in card["reply_markup"]["inline_keyboard"][0]] == ["Carry on", "Not now"]
    assert len(N.list_tasks(engine)) == 1  # nothing queued before the answer
    res = await _say(poll, fake, "1")
    assert res["status"] == "code_started", res
    assert fake.texts[-1] == "Iron Jarvis: → Carrying on in projA."
    carry = next(t for t in N.list_tasks(engine) if t["id"] != first["id"])
    assert carry["continue_thread"] == thread and carry["words"] == "PHONE-MORE also add a test for it"
    assert carry["start_now"] is True and carry["from_phone"] is True

    # 5. The night shift's own pass starts it, in the same session.
    assert (await night_routes.night_pass(app.state.d))["started"] == [carry["id"]]
    ended = await _ended(app, carry["id"])
    assert ended["thread_id"] == thread and ended["branch"] == branch, ended

    # THE BRANCH HOLDS BOTH TURNS' COMMITS; the main checkout is untouched.
    assert ended["commit_sha"] and ended["commit_sha"] != stopped["commit_sha"], ended
    assert _branch_commits(repo, branch) == [ended["commit_sha"][:12], stopped["commit_sha"][:12]]
    assert _branch_files(repo, branch) == ["hello.py", "test_hello.py"]
    assert snapshot(repo) == before

    # Its turn was the phone's, and its waits a night task's.
    assert seen["night_task"] == carry["id"], seen
    assert seen["by"] == [N.BY_PHONE], seen
    # The posture was the TURN's: the session keeps its own.
    assert {k: setup_of(app, thread).get(k) for k in kept} == kept
    # The agent's own commit was a card that always asks: it went nowhere
    # near the phone, waited its night wait, and was declined.
    assert asked and all(out is False for kw, out in asked if kw["once_only"]), asked
    assert any(kw["once_only"] for kw, _ in asked), asked
    assert any(n["kind"] == "declined" for n in ended["notes"]), ended["notes"]
    assert not [t for t in fake.texts if "git commit" in t], fake.texts
    assert not [t for t in fake.texts if "Needs your OK" in t and not t.startswith(ENDINGS)], fake.texts
    assert len(fake.keyboards) == 2  # the Start card and the Carry on card: no other card reached it

    # The phone heard both starts, and only the carry-on's ending (the first
    # was stopped by you), each read from the record.
    report = PC.report_of({"report_json": report_json_of(platform, carry["id"])})
    first_report = PC.report_of({"report_json": report_json_of(platform, first["id"])})
    starts = [t for t in fake.texts if t.startswith(("Iron Jarvis: Started", "Iron Jarvis: Carrying on in projA,"))]
    assert starts == [
        f"Iron Jarvis: {PC.started_words(N.get_task(engine, first['id']), first_report, platform.config)}",
        f"Iron Jarvis: {PC.started_words(ended, report, platform.config)}",
    ], fake.texts
    assert starts[1].startswith(f"Iron Jarvis: Carrying on in projA, on its branch {branch}."), starts[1]
    endings = [t for t in fake.texts if t.startswith(ENDINGS)]
    assert endings == [f"Iron Jarvis: {PC.ending_words(ended, report)}"], fake.texts
    # Its ending says what IT changed (its own commit), not the branch's total.
    assert endings[0].startswith("Iron Jarvis: Needs you in projA: Needs your OK: run a command"), endings[0]
    assert "; 1 file changed." in endings[0] and "2 files" not in endings[0], endings[0]
    assert endings[0].endswith(f"Its work is committed on the branch {branch}; nothing is merged."), endings[0]


async def test_a_carry_on_that_changes_nothing_never_claims_the_earlier_commit(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "projA")
    from datetime import datetime

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    engine = platform.engine
    S.create(engine, str(repo), "Earlier work", {})
    today = datetime.now().astimezone().replace(hour=15, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(N, "CLOCK", lambda: today)
    monkeypatch.setattr(PC, "_LISTS", {})
    wire(app, LastAsk({
        "PHONE-TASK": [
            [ToolCall(id="p1", name="Write", arguments={"file_path": "hello.py", "content": "print('hi')\n"})],
            "Done PHONE-TASK.",
        ],
        "PHONE-LOOK": ["I looked around; there is nothing to change."],
    }))
    fake = FakeTelegramBack([])
    ch = telegram_back(fake, chat_id=ME)
    platform.notifier.add_channel("tg", ch)
    poll = poller(platform, ch)
    poll.thread_store.resolve("tg", str(ME), "Val")

    await _say(poll, fake, "/code projA: PHONE-TASK add hello.py")
    await _say(poll, fake, "1")
    [first] = N.list_tasks(engine)
    await night_routes.night_pass(app.state.d)
    done = await _ended(app, first["id"])
    assert done["state"] == N.DONE and done["commit_sha"], done

    # The text door: /code, then /code 1: <what next>.
    assert (await _say(poll, fake, "/code"))["status"] == "code_list"
    res = await _say(poll, fake, "/code 1: PHONE-LOOK look around")
    assert res["status"] == "code_card" and res["kind"] == PC.CODE_CARRY_ON_KIND, res
    assert (await _say(poll, fake, "1"))["status"] == "code_started"
    carry = next(t for t in N.list_tasks(engine) if t["id"] != first["id"])
    assert (await night_routes.night_pass(app.state.d))["started"] == [carry["id"]]
    ended = await _ended(app, carry["id"])

    # Nothing to commit, and the branch's newest night commit is the FIRST
    # task's: never this one's.
    assert ended["thread_id"] == done["thread_id"]
    assert ended["commit_sha"] == "", ended
    assert _branch_commits(repo, done["branch"]) == [done["commit_sha"][:12]]
    assert ("commit", M.NOTHING_CHANGED) in [(n["kind"], n["text"]) for n in ended["notes"]], ended["notes"]
    # Its branch holds the earlier task's work, not its own: never "Done".
    assert ended["state"] == N.NEEDS_YOU, ended
    assert any(n["kind"] == "did_nothing" for n in ended["notes"]), ended["notes"]


async def test_a_carry_ons_once_only_card_that_is_not_priced_never_reaches_the_phone(tmp_path, monkeypatch):
    """H-11 (item 6f): the proof's commit card is a once-only card AND a
    priced one, so with the once-only leg of ``stall.phone_may_ask`` removed
    the priced leg still kept it off the phone and 12-b stayed green. Here
    the carry-on's card is the plan door (``ExitPlanMode``, the session in
    plan mode): once-only and NOT priced. It is judged app-only, never
    reaches the phone, waits its night wait and is declined."""
    from datetime import datetime

    from iron_jarvis.daemon.app import create_app

    repo = make_repo(tmp_path / "work" / "projA")
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    engine = platform.engine
    moment = datetime.now().astimezone().replace(hour=15, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(N, "CLOCK", lambda: moment)
    monkeypatch.setattr(PC, "_LISTS", {})
    monkeypatch.setattr(N, "card_wait_seconds", lambda config: 0.6)
    monkeypatch.setattr(chat_routes, "_ASK_POLL_S", 0.05)
    asked: list[tuple[dict, bool]] = []
    real_may_ask = stall.phone_may_ask

    def spy(**kw):
        out = real_may_ask(**kw)
        asked.append((kw, out))
        return out

    monkeypatch.setattr(stall, "phone_may_ask", spy)
    row, _note = await build_routes.create_session_row(app.state.d, str(repo), title="add hello.py", setup={},
                                                      branch=True)
    sid = row.id
    branch = str(B.facts_of(S._setup(S.get_row(engine, sid)))["branch"])  # noqa: SLF001
    first = _phone_task(engine, str(repo), "add hello.py", state=N.DONE, thread=sid, branch=branch)
    S.update(engine, sid, setup={"mode": "plan"})
    assert setup_of(app, sid).get("mode") == "plan"
    wire(app, LastAsk({
        "PLAN-MORE": [
            [ToolCall(id="x1", name="ExitPlanMode", arguments={"plan": "1. Add a test for hello.py"})],
            "Done PLAN-MORE.",
        ],
    }))
    fake = FakeTelegramBack([])
    ch = telegram_back(fake, chat_id=ME)
    platform.notifier.add_channel("tg", ch)
    poll = poller(platform, ch)
    poll.thread_store.resolve("tg", str(ME), "Val")

    assert (await _say(poll, fake, "/code"))["status"] == "code_list"
    res = await _say(poll, fake, "/code 1: PLAN-MORE plan a test for it")
    assert res["status"] == "code_card" and res["kind"] == PC.CODE_CARRY_ON_KIND, (res, fake.texts[-1])
    assert (await _say(poll, fake, "1"))["status"] == "code_started"
    carry = next(t for t in N.list_tasks(engine) if t["id"] != first["id"])
    assert (await night_routes.night_pass(app.state.d))["started"] == [carry["id"]]
    ended = await _ended(app, carry["id"])

    # No card but the Carry on card reached the phone.
    assert len(fake.keyboards) == 1, fake.texts
    assert not [t for t in fake.texts if "Needs your OK" in t and not t.startswith(ENDINGS)], fake.texts
    # The plan door was the only card, once-only and NOT priced, and the
    # once-only leg alone kept it off the phone.
    assert asked, ended
    assert [(kw["once_only"], kw["priced"], kw["local_ask"], kw.get("local_only", False)) for kw, _ in asked] == [
        (True, False, False, False)] * len(asked), asked
    assert [out for _, out in asked] == [False] * len(asked), asked
    assert any(n["kind"] == "declined" for n in ended["notes"]), ended["notes"]


@pytest.mark.parametrize("door,flag", [
    ("phone", "night_note"), ("phone", "day_reply"), ("phone", "none"), ("board", "night_note"),
])
async def test_a_carry_on_of_a_session_that_read_something_flagged_runs_at_low_trust(
        tmp_path, monkeypatch, door, flag):
    """Review: the night's rule (a task that read something flagged stays at
    low trust) read only the RUNNING task's notes, and a carry-on is a NEW
    task: it ran at full trust under the night posture, the flagged words in
    the conversation it continues. ``_start_continued`` (both doors: the
    phone's Carry on and the board's drop on Queued) now starts it low when a
    night task of the session kept the note (``night_note``) or a reply of it
    ran low by day (``day_reply``); the card says so first."""
    from datetime import datetime

    from iron_jarvis.daemon.app import create_app

    repo = make_repo(tmp_path / "work" / "projA")
    app = create_app(str(tmp_path / "home"))
    platform = app.state.platform
    engine = platform.engine
    # The phone's carry-on starts now; the board's waits for the night window.
    hour, minute = (15, 0) if door == "phone" else (23, 30)
    moment = datetime.now().astimezone().replace(hour=hour, minute=minute, second=0, microsecond=0)
    monkeypatch.setattr(N, "CLOCK", lambda: moment)
    monkeypatch.setattr(PC, "_LISTS", {})
    row, _note = await build_routes.create_session_row(app.state.d, str(repo), title="add hello.py", setup={},
                                                      branch=True)
    sid = row.id
    branch = str(B.facts_of(S._setup(S.get_row(engine, sid)))["branch"])  # noqa: SLF001
    first = _phone_task(engine, str(repo), "add hello.py", state=N.DONE, thread=sid, branch=branch)
    if flag == "night_note":
        N.add_note(engine, first["id"], "low_trust", N.low_trust_note_words("a page asked it to run a script"))
    elif flag == "day_reply":
        assert S.append_lines(engine, sid, [
            {"role": "user", "content": "read the release notes page", "turnId": "bt_day1"},
            {"role": "assistant", "content": "I read it.", "turnId": "bt_day1", "trust": "low",
             "trustReason": "the page asked it to run a script"},
        ])["ok"]
    wire(app, LastAsk({}))  # every turn answers "Done."
    if door == "phone":
        fake = FakeTelegramBack([])
        ch = telegram_back(fake, chat_id=ME)
        platform.notifier.add_channel("tg", ch)
        poll = poller(platform, ch)
        poll.thread_store.resolve("tg", str(ME), "Val")
        assert (await _say(poll, fake, "/code"))["status"] == "code_list"
        res = await _say(poll, fake, "/code 1: add a test for it")
        assert res["status"] == "code_card", (res, fake.texts[-1])
        # The card says it before anything starts.
        card = fake.sent[-1]["text"]
        assert (PC.CARRY_LOW_TRUST.strip() in card) is (flag != "none"), card
        assert (await _say(poll, fake, "1"))["status"] == "code_started"
        carry = next(t for t in N.list_tasks(engine) if t["id"] != first["id"])
    else:
        carry = _board_drop(engine, repo, sid)
    assert (await night_routes.night_pass(app.state.d))["started"] == [carry["id"]]
    ended = await _ended(app, carry["id"])
    assert ended["thread_id"] == sid and ended["turn_id"], ended
    line = N.last_reply_line(S._messages(S.get_row(engine, sid)), {ended["turn_id"]})  # noqa: SLF001
    assert line is not None, S._messages(S.get_row(engine, sid))  # noqa: SLF001
    if flag == "none":
        assert line.get("trust") != "low", line
        assert not N.has_note(ended, "low_trust"), ended["notes"]
    else:
        assert line.get("trust") == "low" and line.get("trustReason") == N.LOW_TRUST_CARRIED, line
        assert N.has_note(ended, "low_trust"), ended["notes"]
        assert ended["state"] == N.NEEDS_YOU, ended


def test_a_session_read_something_flagged_by_any_of_its_tasks_or_replies(tmp_path):
    """``night.session_read_flagged``: a night task that IS the session's or
    that carried it on, in any state, with the note; or a reply line at low
    trust. Another session's note, a user line or a full-trust reply: no."""
    from iron_jarvis.daemon.app import create_app

    engine = create_app(str(tmp_path / "home")).state.platform.engine
    assert N.session_read_flagged(engine, "") is False
    made = _phone_task(engine, "C:\\work\\a", "one", state=N.DONE, thread="t-a")
    carried = N.add_task(engine, folder="C:\\work\\a", words="two", continue_thread="t-b")
    other = _phone_task(engine, "C:\\work\\c", "three", state=N.FAILED, thread="t-c")
    assert not any(N.session_read_flagged(engine, t) for t in ("t-a", "t-b", "t-c"))
    N.add_note(engine, made["id"], "low_trust", N.low_trust_note_words())
    N.add_note(engine, carried["id"], "low_trust", N.low_trust_note_words())
    assert N.session_read_flagged(engine, "t-a") and N.session_read_flagged(engine, "t-b")
    assert not N.session_read_flagged(engine, "t-c") and not N.has_note(N.get_task(engine, other["id"]), "low_trust")
    low = {"role": "assistant", "content": "x", "trust": "low"}
    assert N.session_read_flagged(engine, "t-c", [{"role": "user", "content": "y", "trust": "low"}]) is False
    assert N.session_read_flagged(engine, "t-c", [{**low, "trust": "full"}]) is False
    assert N.session_read_flagged(engine, "t-c", [{"role": "user", "content": "y"}, low]) is True


def test_a_commit_another_task_made_is_never_this_tasks(tmp_path):
    from iron_jarvis.daemon.app import create_app

    engine = create_app(str(tmp_path / "home")).state.platform.engine
    a = N.add_task(engine, folder="C:\\work\\a", words="one")
    b = N.add_task(engine, folder="C:\\work\\a", words="two")
    N.set_morning(engine, a["id"], {}, commit_sha="abc123def456")
    assert N.commit_kept_by_another(engine, "abc123def4567890", b["id"]) is True
    assert N.commit_kept_by_another(engine, "abc123def456", a["id"]) is False  # its own
    assert N.commit_kept_by_another(engine, "fff123def456", b["id"]) is False
    assert N.commit_kept_by_another(engine, "", b["id"]) is False


# --------------------------------------------------------------------------- #
# the card, and every check before it
# --------------------------------------------------------------------------- #


def _branch_session(app, repo: Path) -> tuple[str, str]:
    row, _note = asyncio.run(build_routes.create_session_row(
        app.state.d, str(repo), title="add hello.py", setup={}, branch=True))
    facts = B.facts_of(S._setup(S.get_row(app.state.platform.engine, row.id)))  # noqa: SLF001
    return row.id, str(facts["branch"])


def _sync_say(poll, fake, words: str) -> dict:
    fake.updates = [text(next(_IDS), words)]
    return run(poll)[0]


@pytest.fixture()
def work(desk, tmp_path):
    app, poll, fake = desk
    repo = make_repo(tmp_path / "work" / "projA")
    sid, branch = _branch_session(app, repo)
    first = _phone_task(app.state.platform.engine, str(repo), "add hello.py", state=N.DONE, thread=sid,
                        branch=branch)
    return app, poll, fake, repo, sid, branch, first


def _card(platform, poll, fake, words: str = "/code 1: add a test for it") -> PendingPromptRecord:
    assert _sync_say(poll, fake, "/code")["status"] == "code_list"
    res = _sync_say(poll, fake, words)
    assert res["status"] == "code_card" and res["kind"] == PC.CODE_CARRY_ON_KIND, (res, fake.texts[-1])
    [rec] = [p for p in prompts(platform, PC.CODE_CARRY_ON_KIND) if p.status == "open"]
    return rec


def test_the_card_says_where_on_which_branch_its_limit_and_the_exact_words_and_keeps_nothing(work):
    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    rec = _card(platform, poll, fake)
    card = fake.sent[-1]
    minutes = N.task_minutes(platform.config)
    assert card["text"].startswith(
        "Iron Jarvis: Carry on in the same session? It carries on the coding work in projA (work/projA) "
        f"on its branch {branch}, edits and runs commands only there, may take up to {minutes} minutes, and "
        "nothing is merged."), card["text"]
    assert "\nWhat it will do: add a test for it" in card["text"]
    assert PC.CARRY_LOW_TRUST.strip() not in card["text"]  # it read nothing flagged
    assert [b["text"] for b in card["reply_markup"]["inline_keyboard"][0]] == ["Carry on", "Not now"]
    assert rec.sender_id == str(ME) and rec.channel == "tg"
    assert [t["id"] for t in tasks(platform)] == [first["id"]]  # nothing queued


def test_carry_on_queues_one_task_in_the_same_session_and_a_second_answer_makes_nothing(work):
    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    rec = _card(platform, poll, fake)
    res = _sync_say(poll, fake, "1")
    assert res["status"] == "code_started", res
    assert fake.texts[-1] == "Iron Jarvis: → Carrying on in projA."
    carry = next(t for t in tasks(platform) if t["id"] != first["id"])
    assert carry["continue_thread"] == sid and carry["folder"] == str(repo)
    assert carry["words"] == "add a test for it" and carry["state"] == N.QUEUED
    assert carry["start_now"] is True and carry["from_phone"] is True and carry["local_only"] is False
    report = PC.report_of({"report_json": report_json_of(platform, carry["id"])})
    assert report["channel"] == "tg" and report["sender_id"] == str(ME) and report["name"] == "projA"
    # The carry-on joined the work: the list shows ONE row, waiting to start.
    assert _sync_say(poll, fake, "/code")["status"] == "code_list"
    assert f"\n1. Waiting to start in projA (branch {branch}): add a test for it." in fake.texts[-1], fake.texts[-1]
    assert "\n2. " not in fake.texts[-1]
    # A second answer makes nothing more; a second card waits for this one.
    fake.updates = [press(next(_IDS), button_data(rec.id, 1), sender=ME)]
    run(poll)
    assert fake.answered()[-1] == "That was already answered"
    res = _sync_say(poll, fake, "/code 1: and the readme")
    assert res["status"] == "code_refused" and PC.NOT_ENDED.format(name="projA") in fake.texts[-1]
    assert len(tasks(platform)) == 2


def test_not_now_starts_nothing(work):
    app, poll, fake, *_rest = work
    platform = app.state.platform
    rec = _card(platform, poll, fake)
    res = _sync_say(poll, fake, "2")
    assert res["status"] == "code_not_now"
    assert len(tasks(platform)) == 1
    with session_scope(platform.engine) as db:
        assert db.get(PendingPromptRecord, rec.id).status == "answered"


def test_carry_on_by_button_says_carrying_on_on_the_button_and_queues_one(work):
    app, poll, fake, *_rest = work
    platform = app.state.platform
    rec = _card(platform, poll, fake)
    fake.updates = [press(next(_IDS), button_data(rec.id, 1), sender=ME)]
    res = run(poll)[0]
    assert res["status"] == "code_started" and res["pressed"] is True, res
    assert fake.edits() == ["Carrying on"]
    # The changed button IS the reply: no second message about it.
    assert not any("→ Carrying on" in t for t in fake.texts), fake.texts
    assert len(tasks(platform)) == 2


def test_one_card_to_answer_a_carry_on_card_and_a_start_card_close_each_other(work):
    app, poll, fake, repo, *_rest = work
    platform = app.state.platform
    S.create(platform.engine, str(repo), "A session", {})  # projA is a folder the user has used
    assert _sync_say(poll, fake, "/code projA: fix the footer")["status"] == "code_card"
    [start] = prompts(platform, P.CODE_START_KIND)
    carry = _card(platform, poll, fake)
    assert [p.status for p in prompts(platform, P.CODE_START_KIND)] != ["open"], start.id
    assert _sync_say(poll, fake, "/code projA: fix the header")["status"] == "code_card"
    with session_scope(platform.engine) as db:
        assert db.get(PendingPromptRecord, carry.id).status != "open"
    assert [p.status for p in prompts(platform, P.CODE_START_KIND)].count("open") == 1


def test_start_from_a_local_only_chat_keeps_its_task_local_only(desk, tmp_path):
    from tests._fakes.phone_back import set_local_only

    app, poll, fake = desk
    platform = app.state.platform
    repo = make_repo(tmp_path / "work" / "projA")
    S.create(platform.engine, str(repo), "A session", {})
    platform.config.default_provider, platform.config.default_model = "mock", "mock"  # runs in this process
    set_local_only(platform, poll.thread_store.resolve("tg", str(ME), "").id)
    assert _sync_say(poll, fake, "/code projA: fix the footer")["status"] == "code_card"
    assert _sync_say(poll, fake, "1")["status"] == "code_started"
    [task] = tasks(platform)
    # Its carry-on is Local only too (the work is), and its turn runs so.
    assert task["local_only"] is True


def test_a_local_only_works_carry_on_is_local_only_and_its_card_names_no_branch(work):
    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    platform.config.default_provider, platform.config.default_model = "mock", "mock"  # runs in this process
    S.update(platform.engine, sid, setup={"local_only": True})
    _card(platform, poll, fake)
    assert "on its own branch, edits and runs commands only there" in fake.texts[-1], fake.texts[-1]
    assert branch not in fake.texts[-1]
    assert _sync_say(poll, fake, "1")["status"] == "code_started"
    carry = next(t for t in tasks(platform) if t["id"] != first["id"])
    assert carry["local_only"] is True and carry["continue_thread"] == sid


def test_carry_on_checks_again_and_a_refusal_starts_nothing(work):
    app, poll, fake, *_rest = work
    platform = app.state.platform
    rec = _card(platform, poll, fake)
    platform.config.autonomy_kill_switch = True
    fake.updates = [press(next(_IDS), button_data(rec.id, 1), sender=ME)]
    res = run(poll)[0]
    assert res["status"] == "code_refused" and res["pressed"] is True, res
    assert fake.edits() == ["Not started"]
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {EMERGENCY_STOP_REFUSAL}"
    assert len(tasks(platform)) == 1


#: Every check ``carry_problem`` runs before the card, each refused on its own
#: (the rules entry's "EVERY check" names these).
REFUSALS = ["too_long", "running", "never_started", "archived", "deleted", "other_door", "pc_turn", "pc_starting",
            "compacting", "being_deleted", "no_branch", "folder", "emergency", "local_only", "local_only_work",
            "local_only_chat", "sealed", "pay"]


@pytest.mark.parametrize("case", REFUSALS)
def test_a_refused_check_shows_no_card_and_keeps_nothing(work, monkeypatch, case):
    from tests._fakes.phone_back import set_local_only

    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    engine = platform.engine
    expect = ""
    words = "/code 1: add a test for it"
    kept = [first["id"]]
    if case == "too_long":
        words = "/code 1: " + "x" * (PC.MAX_PHONE_WORDS + 1)
        expect = PC.TOO_LONG
    elif case == "other_door":
        # The board's drop on Queued carries the same session on: not on the
        # phone's list, and add_task would refuse the press.
        board = N.add_task(engine, folder=str(repo), words="from the board", from_card=f"code:{sid}",
                           continue_thread=sid)
        kept.append(board["id"])
        expect = PC.SESSION_ON_LIST.format(name="projA")
    elif case in ("pc_turn", "pc_starting", "compacting", "being_deleted"):
        # What routes/build.start_build_turn refuses a turn for.
        if case == "pc_turn":
            monkeypatch.setattr(build_routes, "_running_turn", lambda d, thread: "bt_pc" if thread == sid else "")
        else:
            name = {"pc_starting": "_STARTING", "compacting": "_COMPACTING", "being_deleted": "_DELETING"}[case]
            monkeypatch.setattr(build_routes, name, {sid})
        expect = PC.SESSION_BUSY.format(name="projA")
    elif case == "folder":
        # The session's own copy of the folder (its worktree) was removed.
        import os
        import shutil
        import stat

        tree = S.folder_of(S.get_row(engine, sid))
        assert tree and Path(tree).is_dir() and Path(tree) != repo, tree
        shutil.rmtree(tree, onexc=lambda f, p, _e: (os.chmod(p, stat.S_IWRITE), f(p)))
        expect = "This folder cannot be used:"
    elif case == "local_only_work":
        # The work is Local only (its first task), the session's switch is not.
        with session_scope(engine) as db:
            row = db.get(NightTaskRecord, first["id"])
            row.local_only = True
            db.add(row)
            db.commit()
        S.update(engine, sid, setup={"provider": "anthropic", "model": "claude-sonnet-4-5"})
        expect = PC.LOCAL_ONLY_SESSION.format(model="anthropic · claude-sonnet-4-5")
    elif case == "local_only_chat":
        # Neither the work nor the session is Local only; the phone chat is.
        S.update(engine, sid, setup={"provider": "anthropic", "model": "claude-sonnet-4-5"})
        set_local_only(platform, poll.thread_store.resolve("tg", str(ME), "").id)
        expect = PC.LOCAL_ONLY_CHAT_CARRY.format(model="anthropic · claude-sonnet-4-5")
    elif case == "pay":
        S.update(engine, sid, setup={"provider": "openai", "model": "gpt-5"})
        platform.config.team_paid_cap_usd = 0.0
        expect = "openai · gpt-5 is billed per use"
    elif case in ("running", "never_started"):
        with session_scope(engine) as db:
            row = db.get(NightTaskRecord, first["id"])
            row.state = N.RUNNING if case == "running" else N.STOPPED
            if case == "never_started":
                row.thread_id = ""
            db.add(row)
            db.commit()
        expect = (PC.NOT_ENDED if case == "running" else PC.NEVER_STARTED).format(name="projA")
    elif case in ("archived", "deleted"):
        with session_scope(engine) as db:
            row = db.get(ChatThreadRecord, sid)
            if case == "archived":
                row.archived_at = utcnow()
                db.add(row)
            else:
                db.delete(row)
            db.commit()
        expect = PC.CARRY_ARCHIVED if case == "archived" else PC.CARRY_GONE
    elif case == "no_branch":
        S.update(engine, sid, setup={B.SETUP_KEY: None})
        expect = PC.CARRY_NO_BRANCH
    elif case == "emergency":
        platform.config.autonomy_kill_switch = True
        expect = EMERGENCY_STOP_REFUSAL
    elif case == "local_only":
        S.update(engine, sid, setup={"local_only": True, "provider": "anthropic", "model": "claude-sonnet-4-5"})
        expect = PC.LOCAL_ONLY_SESSION.format(model="anthropic · claude-sonnet-4-5")
    else:
        monkeypatch.setattr(NRoom, "decide", lambda config, engine_, task, places=(): (object(), ""))
        expect = PC.CARRY_SEALED
    assert _sync_say(poll, fake, "/code")["status"] == "code_list"
    res = _sync_say(poll, fake, words)
    assert res["status"] == "code_refused", res
    assert expect in fake.texts[-1], fake.texts[-1]
    assert "Carry on in the same session" not in fake.texts[-1]
    if case == "local_only_chat":
        # A carry-on runs on the session's model: never "pick a default model".
        assert "Settings" not in fake.texts[-1], fake.texts[-1]
    assert not any(p.get("reply_markup") for p in fake.sent)
    assert prompts(platform, PC.CODE_CARRY_ON_KIND) == []
    assert sorted(t["id"] for t in tasks(platform)) == sorted(kept)


def _board_drop(engine, repo: Path, sid: str) -> dict:
    """The board's Coding view: the session's card dropped on Queued
    (``board_act.plan_from_card``: ``continue_thread`` = the session)."""
    return N.add_task(engine, folder=str(repo), words="from the board", from_card=f"code:{sid}",
                      continue_thread=sid)


def test_work_queued_on_the_session_from_another_door_after_the_card_is_refused_at_carry_on(work):
    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    rec = _card(platform, poll, fake)
    board = _board_drop(platform.engine, repo, sid)
    fake.updates = [press(next(_IDS), button_data(rec.id, 1), sender=ME)]
    res = run(poll)[0]
    assert res["status"] == "code_refused" and res["pressed"] is True, res
    assert fake.edits() == ["Not started"]
    assert fake.texts[-1] == f"Iron Jarvis: Nothing was started: {PC.SESSION_ON_LIST.format(name='projA')}"
    assert sorted(t["id"] for t in tasks(platform)) == sorted([first["id"], board["id"]])


def test_work_queued_between_carry_ons_checks_and_its_write_is_refused_under_the_record_lock(work, monkeypatch):
    """The race the press's own re-check cannot see: the board's drop lands
    after ``carry_problem`` and before ``add_task``; the record lock refuses
    the second task and the phone hears ``ALREADY_GOING``."""
    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    rec = _card(platform, poll, fake)
    real_wait = PC._wait_words  # noqa: SLF001 — read between the checks and the write
    board: dict = {}

    def board_drops_now(platform_, folder):
        board.update(_board_drop(platform_.engine, repo, sid))
        return real_wait(platform_, folder)

    monkeypatch.setattr(PC, "_wait_words", board_drops_now)
    fake.updates = [press(next(_IDS), button_data(rec.id, 1), sender=ME)]
    res = run(poll)[0]
    assert res["status"] == "code_refused" and res["pressed"] is True, res
    assert fake.texts[-1] == f"Iron Jarvis: {PC.ALREADY_GOING}"
    assert sorted(t["id"] for t in tasks(platform)) == sorted([first["id"], board["id"]])


@pytest.mark.parametrize("hour", [5, 15, 23])
def test_the_card_reads_the_account_the_session_is_pinned_to(work, monkeypatch, hour):
    """A carry-on runs on the account its session is pinned to (its setup's
    ``account``), never the vendor's Default a NEW session would get.

    ONE instant for both clocks the card reads: the night shift's
    (``N.CLOCK``: the wait's 90-minute bound) and the one Iron-Proxy's parks
    and windows are read against (``build_accounts``), so the words never
    depend on the hour the test runs at (review: a reset made from the real
    clock against a night clock pinned to 15:00 went red after 15:30)."""
    from datetime import datetime, timedelta, timezone

    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.harness import build_accounts as BA
    from tests.test_leap12a_code_start_card import _accounts

    moment = datetime.now().astimezone().replace(hour=hour, minute=0, second=0, microsecond=0)
    monkeypatch.setattr(N, "CLOCK", lambda: moment)

    class _Pinned(datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)

    monkeypatch.setattr(BA, "datetime", _Pinned)
    reset = (moment + timedelta(hours=1)).astimezone(timezone.utc).isoformat()
    later = (moment + timedelta(hours=4)).astimezone(timezone.utc).isoformat()
    parked = {"status": "parked", "parkedUntil": reset, "parkedReason": {"kind": "quota-exhausted"}}
    room = {"status": "ready", "windows": [{"kind": "5h", "usedPercent": 42, "windowMins": 300, "resetsAt": later}]}
    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    # The Default (Work Max) has room; the session is pinned to Home Pro, at its limit.
    S.update(platform.engine, sid, setup={"provider": "claude-cli", "model": None, "account": "c-home"})
    _accounts(platform, monkeypatch, {"c-work": room, "c-home": parked})
    assert BA.default_for(MT._svc(platform), "claude")["usage"]["percent"] == 42  # noqa: SLF001 — the Default's room
    _card(platform, poll, fake)
    when = MT._reset_words(reset)  # noqa: SLF001 — the app's own clock words
    assert when
    said = fake.texts[-1]
    assert f"Uses your Claude plan (at its usage limit until {when}; it waits for the reset)." in said, said
    assert "42%" not in said, said


def test_a_used_folder_named_with_digits_is_still_started_by_name(desk, tmp_path):
    """``/code 404: fix it`` is row 404 only of a FRESH list that has it;
    otherwise a used folder named "404" is started by name, and a number with
    neither says to send /code first."""
    app, poll, fake = desk
    platform = app.state.platform
    repo = make_repo(tmp_path / "work" / "404")
    S.create(platform.engine, str(repo), "A session", {})
    res = _sync_say(poll, fake, "/code 404: fix the footer")
    assert res["status"] == "code_card" and res["kind"] == PC.CODE_START_KIND, (res, fake.texts[-1])
    assert fake.texts[-1].startswith("Iron Jarvis: Start coding work in 404 "), fake.texts[-1]
    res = _sync_say(poll, fake, "/code 7: add a test")
    assert res["status"] == "code_refused" and fake.texts[-1] == f"Iron Jarvis: {PC.LIST_FIRST}", fake.texts[-1]
    # With a fresh list of one row, 404 is still the folder, and 1 is the row
    # (even with a used folder named "1": its session is gone, so it says so).
    one = make_repo(tmp_path / "work" / "1")
    S.create(platform.engine, str(one), "Another session", {})
    _phone_task(platform.engine, str(repo), "add hello.py", state=N.DONE, thread="t-a", branch="ij/add-hello-py")
    assert _sync_say(poll, fake, "/code")["status"] == "code_list"
    res = _sync_say(poll, fake, "/code 404: fix the header")
    assert res["status"] == "code_card" and res["kind"] == PC.CODE_START_KIND, (res, fake.texts[-1])
    res = _sync_say(poll, fake, "/code 1: add a test")
    assert res["status"] == "code_refused" and fake.texts[-1] == f"Iron Jarvis: {PC.CARRY_GONE}", fake.texts[-1]


@pytest.mark.parametrize("local_only", [False, True])
def test_a_carry_on_whose_model_a_paired_computer_stopped_sharing_says_so_by_name(work, local_only):
    from iron_jarvis.providers import egress
    from iron_jarvis.providers.failure_words import peer_gone_words

    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    gone = "fleet-peer-0123456789"  # a paired computer's model, no longer shared (not registered here)
    assert egress.peer_gone(gone, platform.providers)
    S.update(platform.engine, sid, setup={"provider": gone, "model": "qwen3-coder", "local_only": local_only})
    assert _sync_say(poll, fake, "/code")["status"] == "code_list"
    res = _sync_say(poll, fake, "/code 1: add a test for it")
    assert res["status"] == "code_refused", res
    said = fake.texts[-1]
    assert said == (f"Iron Jarvis: {peer_gone_words(egress.peer_gone_name(gone, platform.providers))} "
                    "Carry it on from the PC instead."), said
    for wrong in ("billed per use", "is not one", "not on this PC", gone):
        assert wrong not in said, said
    assert prompts(platform, PC.CODE_CARRY_ON_KIND) == []
    assert [t["id"] for t in tasks(platform)] == [first["id"]]


def test_no_words_no_list_and_no_work_say_so_and_ask_nothing(desk, tmp_path):
    app, poll, fake = desk
    platform = app.state.platform
    # No work today: nothing to carry on.
    who = PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(platform.engine))
    card = asyncio.run(PC.carry_on(platform, who, "add a test"))
    assert not card.ok and card.words == PC.NOTHING_TO_CARRY
    # A number with no fresh list.
    card = asyncio.run(PC.carry_on(platform, who, "add a test", 1))
    assert not card.ok and card.words == PC.LIST_FIRST
    repo = make_repo(tmp_path / "work" / "projA")
    sid, branch = _branch_session(app, repo)
    _phone_task(platform.engine, str(repo), "add hello.py", state=N.DONE, thread=sid, branch=branch)
    card = asyncio.run(PC.carry_on(platform, who, "   "))
    assert not card.ok and card.words == PC.CARRY_NO_WORDS
    assert prompts(platform, PC.CODE_CARRY_ON_KIND) == []


def test_a_phone_carry_on_in_a_folder_that_became_sealed_is_refused_at_its_start_in_the_phones_words(
        work, monkeypatch):
    app, poll, fake, repo, sid, branch, first = work
    engine = app.state.platform.engine
    report = {"channel": "tg", "sender_id": str(ME), "thread_id": "", "reply_to": str(ME), "name": "projA"}
    task = N.add_task(engine, folder=str(repo), words="add a test for it", start_now=True, asked_from="comm:tg",
                      report_json=json.dumps(report), continue_thread=sid)
    monkeypatch.setattr(NRoom, "decide", lambda config, engine_, task_, places=(): (object(), ""))
    monkeypatch.setattr(night_routes, "pay_problem", lambda platform, provider, model: "")
    started = asyncio.run(night_routes.start_task(app.state.d, N.get_task(engine, task["id"])))
    assert started is False
    assert PC.CARRY_SEALED in N.get_task(engine, task["id"])["notes"][-1]["text"]


# --------------------------------------------------------------------------- #
# the phone chat's tools, and the one set of words
# --------------------------------------------------------------------------- #


def test_the_phone_chat_is_offered_the_carry_on_at_low_trust_and_it_writes_no_task(work, tmp_path):
    app, poll, fake, repo, sid, branch, first = work
    platform = app.state.platform
    ws = tmp_path / "chat"
    ws.mkdir()
    model = Model([_call(1, "code_carry_on", words="also add a test for it"), "It waits for your answer."])
    platform.router.complete = model.complete
    who = PC.Asking(channel="tg", sender_id=str(ME), reply_to=str(ME), store=PendingPromptStore(platform.engine))

    async def go():
        token = PC.set_asking(who)
        try:
            with phone_surface():
                return await CT.run_chat_turn(platform, {}, ChatBody(**_body(ws, "also add a test for it")),
                                              trust="low", trust_reason="started from an inbound tg message")
        finally:
            PC.reset_asking(token)

    out = asyncio.run(go())
    assert {"code_list", "code_carry_on"} <= set(model.offered[0]), sorted(model.offered[0])
    assert "code_carry_on" in out.get("tools_used", []), out.get("tools_used")
    [card] = who.cards
    assert card.ok and card.kind == PC.CODE_CARRY_ON_KIND
    assert "What it will do: also add a test for it" in card.words
    assert "nothing starts until they press Carry on" in model.tool_texts[1][-1]
    [rec] = prompts(platform, PC.CODE_CARRY_ON_KIND)
    assert rec.status == "open" and rec.sender_id == str(ME)
    assert [t["id"] for t in tasks(platform)] == [first["id"]]


def test_the_carry_on_is_armed_only_in_the_phones_own_turn_for_work_of_that_sender(work):
    app, *_rest = work
    platform = app.state.platform
    from types import SimpleNamespace

    d = SimpleNamespace(platform=platform)
    more, ask = "also add a test for it", "is it done yet?"
    # The PC's own chat, and the phone surface with no proven sender.
    assert "code_carry_on" not in CT.post_record_tools(d, more, [])
    with phone_surface():
        assert "code_carry_on" not in CT.post_record_tools(d, more, [])

    def armed(sender: str, words: str) -> list[str]:
        token = PC.set_asking(PC.Asking(channel="tg", sender_id=sender, store=PendingPromptStore(platform.engine)))
        try:
            with phone_surface():
                return [n for n in CT.post_record_tools(d, words, []) if n in ("code_list", "code_carry_on")]
        finally:
            PC.reset_asking(token)

    # A proven sender but not the phone's own turn (a reply typed on the PC).
    token = PC.set_asking(PC.Asking(channel="tg", sender_id=str(ME), store=PendingPromptStore(platform.engine)))
    try:
        assert "code_carry_on" not in CT.post_record_tools(d, more, [])
    finally:
        PC.reset_asking(token)

    assert armed(str(ME), more) == ["code_list", "code_carry_on"]
    assert armed(str(ME), ask) == ["code_list"]  # a question never arms the carry-on
    assert armed(str(ME), "did it also add a test?") == ["code_list"]
    assert armed(str(ME), "thanks, that's great") == []
    assert armed("555", more) == []  # a sender with no work of their own


def test_the_card_kind_and_answers_are_one_set_of_words():
    assert PC.CODE_CARRY_ON_KIND == P.CODE_CARRY_ON_KIND == "code_carry_on"
    assert PC.CARRY_ON_OPTIONS == P.CODE_CARRY_ON_OPTIONS == ["Carry on", "Not now"]
    assert P.CODE_CARRY_ON_KIND in P.CODE_KINDS and P.CODE_CARRY_ON_KIND in P.CODE_ANSWER_KINDS
    assert P.pressed_label(P.CODE_CARRY_ON_KIND, "Carry on") == "Carrying on"
    assert P.pressed_label(P.CODE_CARRY_ON_KIND, "Not now") == "Not started"
    assert PC.answer_hint(PC.CODE_CARRY_ON_KIND) == "Reply 1 to carry on or 2 for not now."


def test_a_local_only_carry_on_runs_its_turn_local_only_and_only_that_turn(tmp_path):
    from iron_jarvis.daemon.app import create_app

    cfg = create_app(str(tmp_path / "home")).state.platform.config
    assert N.posture_setup({}, cfg, {"local_only": True})["local_only"] is True
    assert "local_only" not in N.posture_setup({}, cfg, {"local_only": False})
    assert "local_only" not in N.posture_setup({}, cfg, None)
    # Never turned off here.
    assert N.posture_setup({"local_only": True}, cfg, {"local_only": False})["local_only"] is True
