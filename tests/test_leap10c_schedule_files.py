"""10-c (build-out plan R4.35): "Send its files to my phone" on a schedule and
on a rule.

* A schedule with the ``send_files`` knob on delivers the spreadsheet its run
  made to a scripted Telegram chat, after the outcome line, through the one
  door (inside the folder it worked in, within the caps). Off is the default:
  an unticked schedule sends no file, nor does a silenced one, nor a run that
  failed.
* A Local only schedule asks on the phone first, naming no file.
* The knob is a true/false, task schedules only; from chat, a schedule made
  with it asks on a card first (it sends files off this PC).
* A recorded browser task's proof picture (07-b) arrives as a picture.
* A rule with the switch sends the files its finished run made; a rehearsal
  sends none.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.comm.threads import CommThreadStore
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun, Session, SessionStatus, ToolInvocation, UndoJournal
from iron_jarvis.scheduling import knobs
from tests._fakes.phone_back import FakeTelegramBack, telegram_back
from tests._fakes.phone_files import ME

pytestmark = pytest.mark.usefixtures("no_network")

ALERT_CHAT = "4242"
SHEET = b"PK-sheet-from-a-run" + b"x" * 1024


class _RunThatWrites:
    """The orchestrator's create + run for one run that writes a spreadsheet
    in its own folder and leaves the ledger rows a real write_file leaves."""

    def __init__(self, platform, ws: Path, name: str = "march.xlsx",
                 status: SessionStatus = SessionStatus.COMPLETED) -> None:
        self.platform, self.ws, self.name, self.status = platform, ws, name, status
        self.n = 0
        self.sid = ""
        self.options: dict = {}

    async def create_session(self, task, agent_type, **kw):
        self.n += 1
        self.sid = f"session_10c_{self.ws.name}_{self.n}"
        self.options = dict(kw.get("options") or {})
        self.ws.mkdir(parents=True, exist_ok=True)
        with session_scope(self.platform.engine) as db:
            db.add(Session(id=self.sid, task=task, status=SessionStatus.ACTIVE, workspace_path=str(self.ws),
                           origin=kw.get("origin"), options_json=json.dumps(self.options)))
            db.commit()
        return SimpleNamespace(id=self.sid, provider="")

    async def run_session(self, sid, **kw):
        path = self.ws / self.name
        path.write_bytes(SHEET)
        with session_scope(self.platform.engine) as db:
            db.add(AgentRun(id=f"run_{sid}", session_id=sid))
            db.add(ToolInvocation(id=f"tool_{sid}", session_id=sid, agent_run_id=f"run_{sid}",
                                  tool="write_file", ok=True, reversibility="reversible"))
            db.add(UndoJournal(action_id=f"tool_{sid}", session_id=sid, agent_run_id=f"run_{sid}",
                               tool="write_file", kind="file_delete",
                               pre_inline=json.dumps({"path": str(path)})))
            row = db.get(Session, sid)
            row.status = self.status
            row.summary = "Made the March spreadsheet."
            db.add(row)
            db.commit()
        return SimpleNamespace(summary="Made the March spreadsheet.", status=self.status)

    def get_session(self, sid):
        with session_scope(self.platform.engine) as db:
            return db.get(Session, sid)


def _telegram(platform, **over) -> FakeTelegramBack:
    fake = FakeTelegramBack([])
    platform.notifier.add_channel("tg", telegram_back(fake, chat_id=ALERT_CHAT, **over))
    return fake


def _schedule(platform, tmp_path, monkeypatch, *, status=SessionStatus.COMPLETED, **payload):
    orch = _RunThatWrites(platform, tmp_path / "run-folder", status=status)
    monkeypatch.setattr(platform, "orchestrator", orch)
    platform.scheduler.add_task("march-sheet", "0 7 * * 1", kind="task",
                                payload={"task": "make the March spreadsheet", **payload})
    return orch


def _fire(platform, name: str = "march-sheet"):
    task = platform.scheduler.get(name)
    asyncio.run(platform.scheduler.run_callback(task))
    return platform.scheduler.get(name)


# --------------------------------------------------------------------------- #
# the knob
# --------------------------------------------------------------------------- #
def test_a_schedule_with_the_knob_on_delivers_its_spreadsheet_after_the_outcome_line(
    platform, tmp_path, monkeypatch
):
    fake = _telegram(platform)
    _schedule(platform, tmp_path, monkeypatch, send_files=True)

    task = _fire(platform)

    assert task.last_status == "ok", task.last_detail
    assert [(u["method"], u["name"], str(u["fields"]["chat_id"])) for u in fake.uploads] == [
        ("sendDocument", "march.xlsx", ALERT_CHAT)]
    assert fake.uploads[0]["data"] == SHEET
    # One notice for the outcome; the file rides after it.
    lines = [t for t in fake.texts if "march-sheet" in t]
    assert len(lines) == 1, fake.texts


def test_off_by_default_no_file_goes(platform, tmp_path, monkeypatch):
    fake = _telegram(platform)
    _schedule(platform, tmp_path, monkeypatch)

    task = _fire(platform)

    assert task.last_status == "ok"
    assert fake.uploads == []
    assert any("march-sheet" in t for t in fake.texts), "the outcome line still goes"


def test_a_silenced_schedule_sends_no_file(platform, tmp_path, monkeypatch):
    """No door makes one (review 3, below); one stored all the same (written
    straight into the scheduler) sends nothing, and its row never says its
    files go to the phone."""
    fake = _telegram(platform)
    _schedule(platform, tmp_path, monkeypatch, send_files=True, notify=False)

    task = _fire(platform)

    assert fake.uploads == []
    assert knobs.decode_knobs(task.decoded_payload())["send_files"] is False


def test_a_run_that_failed_sends_no_file(platform, tmp_path, monkeypatch):
    fake = _telegram(platform)
    _schedule(platform, tmp_path, monkeypatch, status=SessionStatus.FAILED, send_files=True)

    _fire(platform)

    assert fake.uploads == []


def test_a_local_only_schedule_asks_on_the_phone_first_naming_no_file(platform, tmp_path, monkeypatch):
    fake = _telegram(platform)
    CommThreadStore(platform.engine).resolve("tg", str(ME), "Val")
    _schedule(platform, tmp_path, monkeypatch, send_files=True, local_only=True)

    _fire(platform)

    assert fake.uploads == []
    asked = [m for m in fake.sent if m.get("reply_markup")]
    assert len(asked) == 1 and str(asked[0]["chat_id"]) == str(ME)
    assert asked[0]["text"].startswith(
        "Iron Jarvis: This schedule is Local only, so the 1 spreadsheet (1 KB) it made was not sent.")
    assert "march.xlsx" not in "\n".join(fake.texts)


# --------------------------------------------------------------------------- #
# never silent: files that could not reach the phone are said on the row
# --------------------------------------------------------------------------- #
def test_with_no_destination_that_takes_files_the_row_says_its_files_were_not_sent(
    platform, tmp_path, monkeypatch
):
    from iron_jarvis.comm.media import NO_FILE_DESTINATION

    _schedule(platform, tmp_path, monkeypatch, send_files=True)

    task = _fire(platform)

    assert task.last_status == "ok"
    assert task.last_detail.endswith(f"Its files were not sent. {NO_FILE_DESTINATION}"), task.last_detail


def test_a_schedule_whose_result_goes_only_to_this_pc_says_so_on_its_row(platform, tmp_path, monkeypatch):
    from iron_jarvis.comm.channels import DesktopChannel
    from iron_jarvis.comm.media import NO_FILE_HERE

    fake = _telegram(platform)
    platform.notifier.add_channel("this-pc", DesktopChannel({}))
    _schedule(platform, tmp_path, monkeypatch, send_files=True, notify_channels=["this-pc"])

    task = _fire(platform)

    assert fake.uploads == [], "a file went where the schedule does not send its result"
    assert task.last_detail.endswith(f"Its files were not sent. {NO_FILE_HERE}"), task.last_detail
    assert "Telegram, Slack or email under Send the result to" in NO_FILE_HERE


def test_a_local_only_schedule_with_nobody_to_ask_says_so_on_its_row_naming_no_file(
    platform, tmp_path, monkeypatch
):
    fake = _telegram(platform, chat_enabled=False)
    _schedule(platform, tmp_path, monkeypatch, send_files=True, local_only=True)

    task = _fire(platform)

    assert fake.uploads == [] and not [m for m in fake.sent if m.get("reply_markup")]
    assert "stayed on this PC: two-way chat is off" in task.last_detail, task.last_detail
    assert "march.xlsx" not in task.last_detail


def test_a_long_kept_line_never_cuts_the_runs_own_outcome_on_the_row(platform, tmp_path, monkeypatch):
    """Review 6 (the reviewer's note): the files line used to take its room
    out of the row's 300 characters, so a long one (a recorded task's
    picture AND its documents kept, about 280 characters) left the run's own
    outcome 19 of them. The row now keeps the outcome WHOLE, as a schedule
    without the files line records it, and the files line whole after it."""
    from iron_jarvis.comm import media

    _telegram(platform, chat_enabled=False)
    _schedule(platform, tmp_path, monkeypatch, send_files=True, local_only=True)
    platform.scheduler.add_task("march-plain", "0 7 * * 1", kind="task",
                                payload={"task": "make the March spreadsheet"})
    # The reviewer's numbers: a kept line with nobody asked and two other files.
    picture = ("This schedule is Local only, so 1 picture (1 KB) stayed on this PC: "
               f"{media._NOBODY_ASKED['nobody']} 2 other files it made could not be sent to Telegram "
               "and Slack; they are on this PC.")
    real = media.stayed_line
    monkeypatch.setattr(media, "stayed_line", lambda out: f"{picture} {real(out)}".strip())

    outcome = _fire(platform, "march-plain").last_detail
    task = _fire(platform)

    line = (f"{picture} This schedule is Local only, so 1 spreadsheet (1 KB) stayed on this PC: two-way "
            "chat is off, so nobody could be asked on the phone.")
    assert outcome and len(line) > 300
    assert task.last_detail == f"{outcome} {line}", task.last_detail
    assert "march.xlsx" not in task.last_detail


def test_files_that_went_add_nothing_to_the_row(platform, tmp_path, monkeypatch):
    _telegram(platform)
    _schedule(platform, tmp_path, monkeypatch, send_files=True)

    task = _fire(platform)

    assert "not sent" not in task.last_detail and "stayed" not in task.last_detail, task.last_detail


async def test_a_rule_with_no_destination_that_takes_files_says_so_on_its_row(platform, tmp_path):
    from iron_jarvis.comm.media import NO_FILE_DESTINATION

    rule = await _fire_rule(platform, _RunThatWrites(platform, tmp_path / "rule-folder"), send_files=True)

    said = str(platform.reflex.get(rule.id).last_result or "")
    assert said.endswith(f"Its files were not sent. {NO_FILE_DESTINATION}"), said


class _DownTelegram(FakeTelegramBack):
    """Review 2: a destination that is down for files AND for lines."""

    def post(self, url, payload):
        if url.rsplit("/", 1)[-1] == "sendMessage":
            return {"status_code": 502}
        return super().post(url, payload)


#: What a schedule's or a rule's row adds when the destination is down for both.
_DOWN_SAID = ("Its files were not sent. 1 file could not be sent to Telegram; it is on this PC. "
              "The phone could not be told.")


def _down(platform) -> _DownTelegram:
    fake = _DownTelegram([])
    fake.upload_error = RuntimeError("the line dropped")
    platform.notifier.add_channel("tg", telegram_back(fake, chat_id=ALERT_CHAT))
    return fake


def test_a_schedule_whose_destination_is_down_for_files_and_lines_says_so_on_its_row(
    platform, tmp_path, monkeypatch
):
    """Review 2 (never silent): every upload failed and the line saying so
    reached no destination, so the row says it."""
    _down(platform)
    _schedule(platform, tmp_path, monkeypatch, send_files=True)

    task = _fire(platform)

    assert task.last_detail.endswith(_DOWN_SAID), task.last_detail


async def test_a_rule_whose_destination_is_down_for_files_and_lines_says_so_on_its_row(platform, tmp_path):
    _down(platform)

    rule = await _fire_rule(platform, _RunThatWrites(platform, tmp_path / "rule-folder"), send_files=True)

    said = str(platform.reflex.get(rule.id).last_result or "")
    assert said.endswith(_DOWN_SAID), said


def test_the_knob_is_true_or_false_and_task_schedules_only(platform):
    def check(payload, kind="task"):
        knobs.validate_knobs(payload, name="x", kind=kind, scheduler=platform.scheduler, skills=None)

    check({"task": "t", "send_files": True})
    with pytest.raises(knobs.KnobError, match="send_files must be true or false"):
        check({"task": "t", "send_files": "yes"})
    with pytest.raises(knobs.KnobError, match="task schedules only"):
        check({"workflow": "w", "send_files": True}, kind="workflow")
    assert knobs.decode_knobs({"task": "t"})["send_files"] is False
    assert knobs.decode_knobs({"task": "t", "send_files": True})["send_files"] is True
    assert knobs.decode_knobs({"task": "t", "send_files": "yes"})["send_files"] is False


async def test_a_schedule_made_from_chat_with_the_knob_asks_on_a_card(platform):
    from iron_jarvis.scheduling.tools import ScheduleCreateTool

    tool = platform.registry.get("schedule_create")
    assert isinstance(tool, ScheduleCreateTool)
    args = {"name": "Nightly sheet", "cron": "0 7 * * *", "task": "make it", "payload": {"send_files": True}}
    spelled = {"name": "Nightly sheet", "cron": "0 7 * * *", "kind": "task",
               "payload": {"task": "make it", "send_files": True}}
    for a in (args, spelled):
        check = await tool.spend_check(a, None)
        assert check is not None and check.ask is True and check.once_only is True, a
        assert check.dont_ask_skips is False and check.attended_only is True
        assert check.words == "Make “Nightly sheet” send the files it makes to your phone after each run"
    plain = await tool.spend_check({**args, "payload": {}}, None)
    assert plain is None or "phone" not in (plain.words or "")


# --------------------------------------------------------------------------- #
# every chat door that turns the switch on asks on a card, "Don't ask" too
# --------------------------------------------------------------------------- #
def _sends_files(p, door: str) -> bool:
    if door.startswith("schedule"):
        rec = p.scheduler.get("march-sheet")
        return rec is not None and rec.decoded_payload().get("send_files") is True
    rule = next((r for r in p.reflex.list() if r.name == "new-sheet"), None)
    return rule is not None and rule.send_files is True


#: (door, what was there before, the call, the words that ask for it)
_DOORS = [
    ("schedule_create", None,
     {"name": "march-sheet", "cron": "0 7 * * 1", "task": "make the March spreadsheet",
      "payload": {"send_files": True}},
     "make a schedule every Monday at 7 that makes the March spreadsheet and sends it to my phone"),
    ("schedule_update", "schedule",
     {"name": "march-sheet", "payload": {"task": "make the March spreadsheet", "send_files": True}},
     "change my march-sheet schedule so it sends its files to my phone"),
    ("reflex_create", None,
     {"name": "new-sheet", "source": "webhook", "match": "sheet", "action": "session",
      "task_template": "make the sheet", "send_files": True},
     "make a rule: when a webhook says sheet, make the sheet and send its files to my phone"),
    ("reflex_update", "rule",
     {"rule": "new-sheet", "send_files": True},
     "change my new-sheet rule so it sends its files to my phone"),
]


def _before(p, kind: str | None, *, on: bool = False) -> None:
    if kind == "schedule":
        p.scheduler.add_task("march-sheet", "0 7 * * 1", kind="task",
                             payload={"task": "make the March spreadsheet", **({"send_files": True} if on else {})})
    elif kind == "rule":
        p.reflex.add(name="new-sheet", source="webhook", match="sheet", action="session",
                     task_template="make the sheet", send_files=on)


@pytest.mark.parametrize("mode", ["always_ask", "approve_for_me", "accept_edits", "auto", "yolo"])
@pytest.mark.parametrize("door, before, args, text", _DOORS, ids=[d[0] for d in _DOORS])
async def test_every_chat_door_that_turns_it_on_asks_on_a_card_in_dont_ask_too(
    tmp_path, door, before, args, text, mode
):
    """Through the REAL stream lane and the REAL registry, in every approval
    level, "Don't ask" (``yolo``) included: the switch turns on only after
    the card's Allow once."""
    from iron_jarvis.daemon.app import create_app
    from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
    from tests.test_settings_chat_tools_v1321 import _body, _calls_stream

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    _before(p, before)
    stream = _calls_stream([(door, dict(args))])
    p.router.stream = stream
    cards: list[dict] = []

    async def once(data):
        cards.append(dict(data))
        assert not _sends_files(p, door), "the switch turned on before the card was answered"
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    await _drive_stream(app, _body(text, mode), once)

    assert door in stream.tools[0], f"the words did not arm {door}"
    assert [c.get("tool") for c in cards] == [door], f"{door}: {mode} skipped the card"
    assert cards[0].get("once_only") is True
    assert "send the files it makes to your phone" in str(cards[0].get("why") or ""), cards[0]
    assert _sends_files(p, door), f"{door}: Allow once did not turn it on"


@pytest.mark.parametrize("door, before, args, text", _DOORS, ids=[d[0] for d in _DOORS])
async def test_a_denied_card_leaves_the_switch_off(tmp_path, door, before, args, text):
    from iron_jarvis.daemon.app import create_app
    from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
    from tests.test_settings_chat_tools_v1321 import _body, _calls_stream

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    _before(p, before)
    p.router.stream = _calls_stream([(door, dict(args))])

    async def deny(data):
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"})
        assert status == 200

    await _drive_stream(app, _body(text, "yolo"), deny)
    assert not _sends_files(p, door)


async def test_turning_it_off_or_leaving_it_on_asks_nothing(platform):
    """Off, or a call that changes nothing (already on), carries no card of its own."""
    _before(platform, "schedule", on=True)
    _before(platform, "rule", on=True)
    upd = platform.registry.get("schedule_update")
    rupd = platform.registry.get("reflex_update")
    assert await upd.spend_check({"name": "march-sheet", "payload": {"task": "t", "send_files": True}}, None) is None
    assert await upd.spend_check({"name": "march-sheet", "payload": {"task": "t", "send_files": False}}, None) is None
    assert await rupd.spend_check({"rule": "new-sheet", "send_files": True}, None) is None
    assert await rupd.spend_check({"rule": "new-sheet", "send_files": False}, None) is None
    assert await platform.registry.get("reflex_create").spend_check(
        {"name": "x", "source": "webhook", "match": "m", "action": "session", "send_files": False}, None) is None
    # A schedule or rule that cannot be read asks (fail-closed).
    for check in (await upd.spend_check({"name": "gone", "payload": {"task": "t", "send_files": True}}, None),
                  await rupd.spend_check({"rule": "gone", "send_files": True}, None)):
        assert check is not None and check.ask is True and check.once_only is True and check.dont_ask_skips is False


# --------------------------------------------------------------------------- #
# a recorded browser task's proof picture (07-b)
# --------------------------------------------------------------------------- #
@pytest.fixture
def jarvis(platform):
    yield platform
    platform.jarvis_browser.backend.shutdown()


def test_a_recorded_tasks_proof_picture_arrives_as_a_picture(jarvis):
    from tests._fakes.jarvis_replay import SCHEDULE, fire_schedule, setup

    setup(jarvis)
    task = jarvis.scheduler.get(SCHEDULE)
    jarvis.scheduler.update_task(SCHEDULE, payload={**task.decoded_payload(), "send_files": True})
    fake = _telegram(jarvis)

    done = fire_schedule(jarvis)

    assert done.last_status == "ok", done.last_detail
    pictures = [u for u in fake.uploads if u["method"] == "sendPhoto"]
    assert len(pictures) == 1 and str(pictures[0]["fields"]["chat_id"]) == ALERT_CHAT
    assert pictures[0]["data"], "the picture's bytes went"


def test_a_recorded_tasks_proof_picture_arrives_after_a_failed_run_too(jarvis):
    """Review 5 (the Handbook's failed-run sentence): a run that failed sends
    none of the files it made, but a recorded task's proof picture still
    arrives, whatever the outcome."""
    from tests._fakes.jarvis_replay import SCHEDULE, fire_schedule, setup

    setup(jarvis, proof=[{"kind": "text_present", "value": "Report sent"}])
    task = jarvis.scheduler.get(SCHEDULE)
    jarvis.scheduler.update_task(SCHEDULE, payload={**task.decoded_payload(), "send_files": True})
    fake = _telegram(jarvis)

    done = fire_schedule(jarvis)

    assert done.last_status == "error", done.last_detail
    assert [u["method"] for u in fake.uploads] == ["sendPhoto"]
    assert fake.uploads[0]["data"], "the picture's bytes went"


def test_a_schedules_rehearsal_sends_no_file(platform, tmp_path, monkeypatch):
    """Review 5: a rehearsal runs through the schedule's own door, never
    through its fire, so "Send its files to my phone" sends nothing."""
    fake = _telegram(platform)
    orch = _schedule(platform, tmp_path, monkeypatch, send_files=True)

    got = asyncio.run(platform.rehearse_scheduled(platform.scheduler.get("march-sheet"), "reh_10c"))

    assert got.get("ok") is True and orch.sid, got
    assert (orch.ws / "march.xlsx").is_file(), "the rehearsed run made its file"
    assert fake.uploads == []


# --------------------------------------------------------------------------- #
# a rule's result
# --------------------------------------------------------------------------- #
async def _fire_rule(platform, orch, *, send_files: bool, rehearsal: str = ""):
    from iron_jarvis.reflex.router import ReflexRouter

    launched: list = []
    router = ReflexRouter(platform, orch, spawn_bg=lambda sid, coro: launched.append(coro))
    rule = router.store.add(name="new-sheet", source="comm", match="sheet", action="session",
                            task_template="make the sheet: {text}", send_files=send_files)
    if rehearsal:
        res = await router._run_session(rule, {"text": "x", "body": "", "slug": ""}, rehearsal=rehearsal)
    else:
        res = await router.execute(rule, {"text": "march", "body": "", "slug": ""})
    assert res["ok"] is True, res
    for coro in launched:
        await coro
    return rule


async def test_a_rule_with_the_switch_sends_its_finished_runs_files(platform, tmp_path):
    fake = _telegram(platform)
    orch = _RunThatWrites(platform, tmp_path / "rule-folder")

    rule = await _fire_rule(platform, orch, send_files=True)

    assert platform.reflex.get(rule.id).send_files is True
    assert [(u["name"], str(u["fields"]["chat_id"])) for u in fake.uploads] == [("march.xlsx", ALERT_CHAT)]


async def test_a_rule_without_the_switch_or_a_failed_run_or_a_rehearsal_sends_nothing(platform, tmp_path):
    fake = _telegram(platform)
    await _fire_rule(platform, _RunThatWrites(platform, tmp_path / "a"), send_files=False)
    await _fire_rule(platform, _RunThatWrites(platform, tmp_path / "b", status=SessionStatus.FAILED),
                     send_files=True)
    await _fire_rule(platform, _RunThatWrites(platform, tmp_path / "c"), send_files=True, rehearsal="reh_1")
    assert fake.uploads == []


def test_the_rule_switch_rides_the_page_and_its_undo(tmp_path):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.settings import records as R

    app = create_app(str(tmp_path / "root"))
    client = TestClient(app)
    made = client.post("/reflex/rules", json={"name": "n", "source": "comm", "match": "sheet",
                                              "action": "session", "send_files": True})
    assert made.status_code == 200, made.text
    rid = made.json()["id"]
    assert made.json()["send_files"] is True
    off = client.patch(f"/reflex/rules/{rid}", json={"send_files": False})
    assert off.status_code == 200 and off.json()["send_files"] is False
    kept = client.patch(f"/reflex/rules/{rid}", json={"enabled": True})
    assert kept.json()["send_files"] is False, "an edit that does not name it keeps it"
    p = app.state.platform
    before = R.snap_reflex(p, rid)
    p.reflex.set_send_files(rid, True)
    R.restore_reflex(p, rid, before)
    assert p.reflex.get(rid).send_files is False, "Undo puts the switch back"
    assert "sends its files to your phone" in (R._describe_reflex({**before, "send_files": True}) or "")


# --------------------------------------------------------------------------- #
# review 2: only a rule that runs an agent sends its files, at every door
# --------------------------------------------------------------------------- #
def test_the_store_keeps_the_switch_only_on_a_rule_that_runs_an_agent(platform):
    """The one guard, in the transaction that writes the switch: a rule that
    runs a workflow or another computer's agent never has it on (made with
    it, turned on, or changed away from an agent while it is on)."""
    from iron_jarvis.reflex.models import SEND_FILES_AGENT_ONLY, SendFilesRefused

    store = platform.reflex
    for action, target in (("workflow", "weekly-report"), ("remote_agent", "desk")):
        with pytest.raises(SendFilesRefused) as refused:
            store.add(name=f"x-{action}", source="webhook", match="m", action=action, target=target,
                      send_files=True)
        assert str(refused.value) == SEND_FILES_AGENT_ONLY
    assert store.list() == []
    wf = store.add(name="wf-rule", source="webhook", match="order", action="workflow", target="weekly-report")
    with pytest.raises(SendFilesRefused):
        store.set_send_files(wf.id, True)
    with pytest.raises(SendFilesRefused):
        store.update(wf.id, send_files=True, name="renamed")
    assert (store.get(wf.id).send_files, store.get(wf.id).name) == (False, "wf-rule")
    ag = store.add(name="ag", source="webhook", match="sheet", action="session", task_template="t",
                   send_files=True)
    with pytest.raises(SendFilesRefused):
        store.update(ag.id, action="workflow", target="weekly-report")
    assert (store.get(ag.id).action, store.get(ag.id).send_files) == ("session", True)
    store.update(ag.id, action="workflow", target="weekly-report", send_files=False)
    assert (store.get(ag.id).action, store.get(ag.id).send_files) == ("workflow", False)


#: (door, a workflow rule there before, the call, the words that arm it)
_REFUSED = [
    ("reflex_create", False,
     {"name": "wf-files", "source": "webhook", "match": "order", "action": "workflow",
      "target": "weekly-report", "send_files": True},
     "make a rule: when a webhook says order, run the weekly-report workflow and send its files to my phone"),
    ("reflex_create", False,
     {"name": "wf-files", "source": "webhook", "match": "order", "action": "remote_agent",
      "target": "desk", "send_files": True},
     "make a rule: when a webhook says order, hand it to my desk agent and send its files to my phone"),
    ("reflex_update", True,
     {"rule": "wf-files", "send_files": True, "enabled": False},
     "change my wf-files rule so it sends its files to my phone"),
]


@pytest.mark.parametrize("door, before, args, text", _REFUSED, ids=["create-workflow", "create-remote", "update"])
async def test_a_rule_that_does_not_run_an_agent_is_refused_the_switch_in_words_with_no_phone_card(
    tmp_path, door, before, args, text
):
    """The reviewer's case, through the REAL stream lane in "Don't ask": no
    card says its files will go to the phone, the call is refused in words,
    and nothing turns on (nor does anything else the same call asked for)."""
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.reflex.models import SEND_FILES_AGENT_ONLY
    from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
    from tests.test_settings_chat_tools_v1321 import _body, _calls_stream

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    if before:
        p.reflex.add(name="wf-files", source="webhook", match="order", action="workflow", target="weekly-report")
    stream = _calls_stream([(door, dict(args))])
    p.router.stream = stream
    cards: list[dict] = []

    async def once(data):
        cards.append(dict(data))
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    frames = await _drive_stream(app, _body(text, "yolo"), once)

    assert door in stream.tools[0], f"the words did not arm {door}"
    assert not any("phone" in str(c.get("why") or "") for c in cards), cards
    finished = [d for ev, d in frames if ev == "tool_call" and d.get("status") == "finished"]
    assert finished and finished[-1].get("ok") is False, finished
    assert SEND_FILES_AGENT_ONLY in str(finished[-1].get("error") or finished[-1].get("output") or ""), finished
    rules = p.reflex.list()
    if before:
        (rule,) = rules
        assert (rule.send_files, rule.enabled) == (False, True), "the refused call changed something"
    else:
        assert rules == []


def test_the_rule_routes_refuse_the_switch_on_a_rule_that_does_not_run_an_agent(tmp_path):
    """POST and PATCH: refused in words and nothing written; the page's own
    edit (a new action with the switch sent off) goes through; and a switch
    stored on a workflow rule is said nowhere (the row, the card)."""
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.reflex.models import SEND_FILES_AGENT_ONLY, ReflexRule
    from iron_jarvis.settings import records as R

    app = create_app(str(tmp_path / "root"))
    client = TestClient(app)
    p = app.state.platform
    wf_body = {"name": "wf", "source": "webhook", "match": "order", "action": "workflow",
               "target": "weekly-report"}

    made = client.post("/reflex/rules", json={**wf_body, "send_files": True})
    assert (made.status_code, made.json().get("detail")) == (400, SEND_FILES_AGENT_ONLY)
    assert p.reflex.list() == []
    rid = client.post("/reflex/rules", json=wf_body).json()["id"]
    on = client.patch(f"/reflex/rules/{rid}", json={"send_files": True, "enabled": False})
    assert (on.status_code, on.json().get("detail")) == (400, SEND_FILES_AGENT_ONLY)
    assert (p.reflex.get(rid).send_files, p.reflex.get(rid).enabled) == (False, True)

    ag = client.post("/reflex/rules", json={"name": "ag", "source": "comm", "match": "sheet",
                                            "action": "session", "send_files": True}).json()["id"]
    moved = client.patch(f"/reflex/rules/{ag}", json={"action": "workflow", "target": "weekly-report",
                                                      "enabled": False})
    assert (moved.status_code, moved.json().get("detail")) == (400, SEND_FILES_AGENT_ONLY)
    got = p.reflex.get(ag)
    assert (got.action, got.send_files, got.enabled) == ("session", True, True)
    off = client.patch(f"/reflex/rules/{ag}", json={"action": "workflow", "target": "weekly-report",
                                                    "send_files": False})
    assert off.status_code == 200, off.text
    assert (off.json()["action"], off.json()["send_files"]) == ("workflow", False)

    with session_scope(p.engine) as db:  # a switch stored on a workflow rule (never through a door)
        row = db.get(ReflexRule, rid)
        row.send_files = True
        db.add(row)
        db.commit()
    listed = {r["id"]: r for r in client.get("/reflex/rules").json()["rules"]}
    assert listed[rid]["send_files"] is False
    assert "phone" not in (R._describe_reflex(R.snap_reflex(p, rid)) or "")


# --------------------------------------------------------------------------- #
# review 3: a schedule set to "Don't notify" never has the switch on, at every
# door (it tells no one, so its run sends no files either)
# --------------------------------------------------------------------------- #
def test_the_knob_check_refuses_files_beside_dont_notify_and_the_row_never_says_so(platform):
    """The one guard (``knobs.validate_knobs``, which every schedule door runs)
    and what the row reads (``knobs.decode_knobs``)."""
    def check(payload):
        knobs.validate_knobs(payload, name="x", kind="task", scheduler=platform.scheduler, skills=None)

    with pytest.raises(knobs.KnobError) as refused:
        check({"task": "t", "send_files": True, "notify": False})
    assert (refused.value.detail, refused.value.status) == (knobs.SEND_FILES_SILENT, 422)
    assert "Don't notify" in knobs.SEND_FILES_SILENT and "phone" in knobs.SEND_FILES_SILENT
    check({"task": "t", "send_files": False, "notify": False})
    check({"task": "t", "send_files": True, "notify": True})
    check({"task": "t", "send_files": True, "notify_channels": ["tg"]})
    assert knobs.decode_knobs({"task": "t", "send_files": True, "notify": False})["send_files"] is False
    assert knobs.decode_knobs({"task": "t", "send_files": True, "notify": True})["send_files"] is True


def test_the_schedule_routes_refuse_files_beside_dont_notify(tmp_path):
    """POST and PATCH /schedules: refused in those words with nothing written,
    whichever of the two is set first; both changed at once goes through; and
    the row of one stored all the same says nothing about files."""
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    app = create_app(str(tmp_path / "root"))
    client = TestClient(app)
    p = app.state.platform

    def stored(name: str) -> dict:
        return p.scheduler.get(name).decoded_payload()

    made = client.post("/schedules", json={"name": "quiet-sheet", "cron": "0 7 * * 1", "kind": "task",
                                           "payload": {"task": "make the sheet", "notify": False,
                                                       "send_files": True}})
    assert (made.status_code, made.json().get("detail")) == (422, knobs.SEND_FILES_SILENT)
    assert p.scheduler.get("quiet-sheet") is None

    quiet = client.post("/schedules", json={"name": "quiet-sheet", "cron": "0 7 * * 1", "kind": "task",
                                            "payload": {"task": "make the sheet", "notify": False}})
    assert quiet.status_code == 200, quiet.text
    on = client.patch("/schedules/quiet-sheet", json={"payload_set": {"send_files": True}})
    assert (on.status_code, on.json().get("detail")) == (422, knobs.SEND_FILES_SILENT)
    assert "send_files" not in stored("quiet-sheet")

    sends = client.post("/schedules", json={"name": "sends-sheet", "cron": "0 7 * * 1", "kind": "task",
                                            "payload": {"task": "make the sheet", "send_files": True}})
    assert sends.status_code == 200, sends.text
    hushed = client.patch("/schedules/sends-sheet", json={"payload_set": {"notify": False}})
    assert (hushed.status_code, hushed.json().get("detail")) == (422, knobs.SEND_FILES_SILENT)
    assert "notify" not in stored("sends-sheet") and stored("sends-sheet")["send_files"] is True
    both = client.patch("/schedules/sends-sheet", json={"payload_set": {"notify": False},
                                                        "payload_unset": ["send_files"]})
    assert both.status_code == 200, both.text
    assert (both.json()["send_files"], stored("sends-sheet").get("notify")) == (False, False)

    # One stored all the same (never through a door): its row says nothing.
    p.scheduler.add_task("old-sheet", "0 7 * * 1", kind="task",
                         payload={"task": "make the sheet", "notify": False, "send_files": True})
    rows = {r["name"]: r for r in client.get("/schedules").json()["schedules"]}
    assert rows["old-sheet"]["send_files"] is False
    assert rows["quiet-sheet"]["send_files"] is False


#: (door, a schedule there before, the call, the words that arm it)
_SILENT = [
    ("schedule_create", None,
     {"name": "march-sheet", "cron": "0 7 * * 1", "task": "make the March spreadsheet",
      "payload": {"send_files": True, "notify": False}},
     "make a schedule every Monday at 7 that makes the March spreadsheet and sends it to my phone"),
    ("schedule_update", "schedule",
     {"name": "march-sheet", "payload": {"task": "make the March spreadsheet", "send_files": True, "notify": False}},
     "change my march-sheet schedule so it sends its files to my phone"),
]


@pytest.mark.parametrize("door, before, args, text", _SILENT, ids=[d[0] for d in _SILENT])
async def test_a_schedule_set_to_dont_notify_is_refused_the_switch_in_words_with_no_phone_card(
    tmp_path, door, before, args, text
):
    """The reviewer's case from chat, through the REAL stream lane in "Don't
    ask": no card says its files will go to the phone, the call is refused in
    the knob check's words, and nothing is made or changed."""
    from iron_jarvis.daemon.app import create_app
    from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
    from tests.test_settings_chat_tools_v1321 import _body, _calls_stream

    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    _before(p, before)
    stream = _calls_stream([(door, dict(args))])
    p.router.stream = stream
    cards: list[dict] = []

    async def once(data):
        cards.append(dict(data))
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "once"})
        assert status == 200

    frames = await _drive_stream(app, _body(text, "yolo"), once)

    assert door in stream.tools[0], f"the words did not arm {door}"
    assert not any("phone" in str(c.get("why") or "") for c in cards), cards
    finished = [d for ev, d in frames if ev == "tool_call" and d.get("status") == "finished"]
    assert finished and finished[-1].get("ok") is False, finished
    assert knobs.SEND_FILES_SILENT in str(finished[-1].get("error") or finished[-1].get("output") or ""), finished
    rec = p.scheduler.get("march-sheet")
    if before:
        kept = rec.decoded_payload()
        assert "send_files" not in kept and "notify" not in kept, f"the refused call changed it: {kept}"
    else:
        assert rec is None
