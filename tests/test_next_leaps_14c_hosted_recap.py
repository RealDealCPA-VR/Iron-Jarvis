"""Next leaps 14-c (master plan R4.24): your own coding tools leave a recap
(``docs/next-leaps/04-a-memory-that-compounds.md``, idea 14, "Every worker
starts with the full story"; settled choice D-14.1).

Chats, Chat › Code sessions (v1.492.0) and agent runs (14-b) leave a checked
recap; a Build › Code session (Claude Code, Codex) left only its title. Now,
under their OWN switch (``work_recaps_coding_tools``, off until the owner
turns it on; part of Work recaps and its limit of 30 a day):

* a quiet session gets ONE call on its own model (the newest ``session``
  event's) through the coding tool's own sign-in (``claude-cli`` /
  ``codex-cli``), on the account its row names (pinned: that account or a
  wait, never the next one), shown the session's events log;
* never a model that bills per use; a coding tool Iron Jarvis cannot ask by
  itself, and a session on this PC's own sign-in while Several accounts is
  on (an unpinned call could land on any account), write none;
* the same check keeps only what the record supports: a reply that did not
  finish keeps only Done lines naming a file a step wrote;
* the recap is told to a later chat only in the session's own folder;
* only sessions that change after the switch is turned on are recapped.

Made-up names and folders only; the model is a script.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import library
from iron_jarvis.hosted import store as hosted_store
from iron_jarvis.hosted.events import EventLog, make
from iron_jarvis.hosted.models import HostedSessionRecord
from iron_jarvis.iron_proxy import choice
from iron_jarvis.iron_proxy import pin as pin_mod
from iron_jarvis.providers import background_call, egress
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, RECAP_NONE, WorkRecap

#: The real refusal, read before a fixture stubs it.
REAL_ACCOUNT_REFUSAL = library.account_refusal

ASK = "Fix the CSV export so the dates come out as day, month, year."
SAID = "The dates now come out as day, month, year. The empty rows still print a blank line."
GOOD = (
    "DONE: Changed the date format in export.py\n"
    "OPEN: The empty rows still print a blank line"
)
CLAIM = "DONE: Fixed the CSV export everywhere"


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_turn, "GROUNDING_SOFT_S", 60.0)
    app = create_app(str(tmp_path / "home"))
    folder = tmp_path / "Shop site"
    folder.mkdir()
    other = tmp_path / "Somewhere else"
    other.mkdir()
    s = SimpleNamespace()
    s.app, s.client, s.platform = app, TestClient(app), app.state.platform
    s.engine, s.folder, s.other, s.tmp = s.platform.engine, folder, other, tmp_path
    s.home = s.platform.config.home
    s.wm = work_map(s.engine, s.home)
    s.calls, s.billed, s.answer = [], [], GOOD

    async def fake_complete(**kw):
        s.calls.append({**kw, "scope": egress.current_scope(), "background": background_call.what(),
                        "pinned": pin_mod.current()})
        provider, model = kw.get("provider"), kw.get("model") or ""
        return RouteResult(LLMResponse(text=s.answer), provider, model)

    s.platform.router.complete = fake_complete
    monkeypatch.setattr(s.platform.providers, "available", lambda name: True, raising=False)
    monkeypatch.setattr(library, "_bill", lambda platform, route, thread_id: s.billed.append(thread_id))
    monkeypatch.setattr(library, "account_refusal", lambda platform, setup: "")
    # Several accounts (Iron-Proxy) is off on this install.
    monkeypatch.setattr(s.platform, "iron_proxy", SimpleNamespace(enabled=False), raising=False)
    R.reset_calls()
    # Recaps were switched on two days ago; the coding tools' switch an hour ago.
    (s.home / R.MARKER).write_text(json.dumps({
        "since": (utcnow() - timedelta(days=2)).replace(tzinfo=None).isoformat(),
        "tools_since": (utcnow() - timedelta(hours=1)).replace(tzinfo=None).isoformat(),
    }))
    s.platform.config.work_recaps_coding_tools = True
    return s


def _events(model="sonnet", stop="completed", *, write_ok=True):
    """A Build › Code session's log as the service writes it."""
    return [
        make("session", model=model),
        make("user", text=ASK),
        make("tool", item="t1", kind="read", name="Read", title="Read export.py", status="running", partial=True),
        make("tool", item="t1", kind="read", name="Read", title="Read export.py", status="done",
             output="def export(rows): writes dates as month/day/year"),
        make("tool", item="t2", kind="edit", name="Edit", title="Edit export.py", status="done" if write_ok else "failed",
             path="export.py", output="changed the date format"),
        make("tool", item="t3", kind="shell", name="Bash", title="Run the export", status="done",
             output="3 rows written; row 2 is empty and printed a blank line"),
        make("text_done", text=SAID),
        make("done", stop=stop),
    ]


def _session(scene, *, harness="claude-code", account="", model="", folder=None, minutes_ago=20.0,
             events=None, title="CSV export dates") -> str:
    row = hosted_store.create(scene.engine, harness=harness, folder=str(scene.folder if folder is None else folder),
                              title=title, harness_session_id="tool-session-1", account=account, model=model)
    log = EventLog(scene.home, row.id)
    for ev in (_events() if events is None else events):
        log.append(ev)
    log.flush()
    hosted_store.update(scene.engine, row.id,
                        updated_at=(utcnow() - timedelta(minutes=minutes_ago)).replace(tzinfo=None))
    return row.id


def _pass(scene):
    scene.wm.refresh(force=True)
    return asyncio.run(R.pass_once(scene.platform))


def _recap(scene, sid):
    with session_scope(scene.engine) as db:
        row = db.get(WorkRecap, f"tool_code:{sid}")
        if row is not None:
            db.expunge(row)
        return row


def _block(scene, folder=None):
    scene.wm.refresh(force=True)
    return B.work_block(scene.platform, folder=str(scene.folder if folder is None else folder))


# --------------------------------------------------------------------------- #
# 1. its own switch, off until the owner turns it on
# --------------------------------------------------------------------------- #
def test_the_switch_is_off_until_the_owner_turns_it_on(scene):
    from iron_jarvis.core.config import Config

    assert Config.model_fields["work_recaps_coding_tools"].default is False
    scene.platform.config.work_recaps_coding_tools = False
    sid = _session(scene)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None


def test_work_recaps_off_covers_coding_tools_too(scene):
    _session(scene)
    scene.platform.config.work_recaps = False
    assert _pass(scene) is None and not scene.calls


def test_turning_it_off_drops_the_start_so_a_later_on_starts_from_then(scene):
    scene.platform.config.work_recaps_coding_tools = False
    _pass(scene)
    assert "tools_since" not in json.loads((scene.home / R.MARKER).read_text())


def test_only_sessions_that_change_after_the_switch_are_recapped(scene):
    old = _session(scene, minutes_ago=180.0)
    marker = json.loads((scene.home / R.MARKER).read_text())
    marker.pop("tools_since")
    (scene.home / R.MARKER).write_text(json.dumps(marker))
    _pass(scene)
    assert not scene.calls and _recap(scene, old) is None
    assert json.loads((scene.home / R.MARKER).read_text()).get("tools_since")


def test_the_setting_is_a_schema_row_chat_can_change_with_undo(scene):
    from iron_jarvis.settings.schema import SETTINGS

    row = {s.key: s for s in SETTINGS}["work_recaps_coding_tools"]
    assert row.type == "bool" and row.group == "memory" and row.label == "Work recaps: coding tools"
    assert "Off until you turn it on" in row.help and "per use" in row.help
    scene.platform.config.work_recaps_coding_tools = False
    got = scene.client.put("/settings/values", json={"values": {"work_recaps_coding_tools": True}})
    assert got.status_code == 200, got.text
    assert scene.platform.config.work_recaps_coding_tools is True
    action_id = got.json()["action_id"]
    undo = scene.client.post(f"/undo/{action_id}")
    assert undo.status_code == 200, undo.text
    assert scene.platform.config.work_recaps_coding_tools is False


# --------------------------------------------------------------------------- #
# 2. one call on the session's own model, through its own sign-in
# --------------------------------------------------------------------------- #
def test_a_quiet_session_gets_one_checked_call_on_its_own_model(scene):
    sid = _session(scene, model="opus")  # the row's model is older; the log's is newest
    stats = _pass(scene)
    assert stats["wrote"]["state"] == RECAP_KEPT, stats
    [call] = scene.calls
    assert (call["provider"], call["model"]) == ("claude-cli", "sonnet")
    assert call["pin"] is True and call["tools"] == [] and call["system"] == R.RECAP_SYSTEM
    assert call["background"] and call["pinned"] is None
    said = call["messages"][0].content
    assert "Fix the CSV export so the dates" in said and "row 2 is empty" in said
    assert "How this coding session ended, from Iron Jarvis's own record: its newest reply finished." in said
    assert "What Read answered (tool output, not the assistant)" in said
    row = _recap(scene, sid)
    assert row.state == RECAP_KEPT and row.kind == "tool_code" and row.provider == "claude-cli"
    assert row.text.split("\n") == [
        "Done: Changed the date format in export.py",
        "Open: The empty rows still print a blank line",
    ]
    assert scene.billed == [""], "billed to no chat"
    # Asked once: the next pass leaves it be.
    _pass(scene)
    assert len(scene.calls) == 1


def test_codex_goes_through_its_own_sign_in(scene):
    _session(scene, harness="codex", events=_events(model="gpt-5.5-codex"))
    _pass(scene)
    [call] = scene.calls
    assert (call["provider"], call["model"]) == ("codex-cli", "gpt-5.5-codex")


def test_the_rows_model_is_used_when_the_log_names_none(scene):
    events = [e for e in _events() if e["type"] != "session"]
    _session(scene, model="haiku", events=events)
    _pass(scene)
    assert scene.calls[0]["model"] == "haiku"


def test_no_model_on_record_writes_none(scene):
    sid = _session(scene, events=[e for e in _events() if e["type"] != "session"])
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_NO_MODEL


def test_a_coding_tool_iron_jarvis_cannot_ask_writes_none(scene):
    sid = _session(scene, harness="opencode")
    _pass(scene)
    assert not scene.calls
    row = _recap(scene, sid)
    assert row.state == RECAP_NONE and row.reason == R.WHY_TOOL


def test_a_model_that_bills_per_use_writes_none(scene, monkeypatch):
    sid = _session(scene)
    monkeypatch.setattr(R, "_bills_per_use", lambda platform, provider, model: True)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_PAY


def test_this_pcs_own_sign_in_while_several_accounts_is_on_writes_none(scene, monkeypatch):
    sid = _session(scene)
    monkeypatch.setattr(scene.platform, "iron_proxy", SimpleNamespace(enabled=True), raising=False)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_OWN_LOGIN


def test_the_sessions_named_account_is_pinned(scene, monkeypatch):
    seen = []
    the_pin = pin_mod.AccountPin(profile_id="acct_work", ij_provider="claude-cli", title="work")

    def pin_for(platform, account, provider, model="", *, who="chat"):
        seen.append((account, provider, model, who))
        return the_pin, ""

    monkeypatch.setattr(choice, "pin_for", pin_for)
    # Several accounts on: a NAMED account is still recapped, on that account.
    monkeypatch.setattr(scene.platform, "iron_proxy", SimpleNamespace(enabled=True), raising=False)
    _session(scene, account="work")
    _pass(scene)
    [call] = scene.calls
    assert call["pinned"] == the_pin
    assert seen == [("work", "claude-cli", "sonnet", "coding session")]


def test_an_account_that_cannot_be_used_waits(scene, monkeypatch):
    monkeypatch.setattr(choice, "pin_for", lambda *a, **k: (None, "at its limit"))
    sid = _session(scene, account="work")
    stats = _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None
    assert stats["wrote"]["reason"] == R.WAIT_ACCOUNT


def _limit_card(scene, sid, *, reset=None, since_minutes=10.0):
    """The session shows its account's limit card (``hosted/service``)."""
    from iron_jarvis.hosted import service as HS

    since = (utcnow() - timedelta(minutes=since_minutes)).isoformat()
    HS.service_for(scene.platform).live[sid] = SimpleNamespace(
        turn=None, log=None, limit=object(), limit_reset=reset, limit_since=since)


@pytest.mark.parametrize("card,waits", [
    ({}, True),  # reset not known, the card is ten minutes old
    ({"reset": utcnow() + timedelta(hours=1)}, True),
    ({"reset": utcnow() - timedelta(minutes=1)}, False),  # the limit has reset
    ({"since_minutes": R.LIMIT_UNKNOWN_S / 60 + 5}, False),  # an old card with no reset time
])
def test_a_session_on_its_own_sign_in_showing_its_limit_card_waits(scene, monkeypatch, card, waits):
    """14-c review: Iron-Proxy's cached word never covers this PC's own
    sign-in; the session's own limit card does (G7)."""
    monkeypatch.setattr(library, "account_refusal", REAL_ACCOUNT_REFUSAL)
    sid = _session(scene)
    _limit_card(scene, sid, **card)
    stats = _pass(scene)
    if waits:
        assert not scene.calls and R.WAIT_ACCOUNT in stats["waiting"] and _recap(scene, sid) is None
    else:
        assert len(scene.calls) == 1 and _recap(scene, sid).state == RECAP_KEPT


def test_a_limit_card_after_the_pick_sends_nothing(scene):
    sid = _session(scene)
    scene.wm.refresh(force=True)
    job, _stats = R.next_job(scene.platform)
    assert job is not None and job.ref == sid
    _limit_card(scene, sid)
    got = asyncio.run(R.write_one(scene.platform, job))
    assert got == {"state": "", "reason": R.WAIT_ACCOUNT} and not scene.calls and _recap(scene, sid) is None


# --------------------------------------------------------------------------- #
# 3. when it waits, and the checks right before anything is sent
# --------------------------------------------------------------------------- #
def test_a_running_session_waits(scene):
    from iron_jarvis.hosted import service as HS

    sid = _session(scene)
    HS.service_for(scene.platform).live[sid] = SimpleNamespace(turn=object(), log=None)
    stats = _pass(scene)
    assert not scene.calls and R.WAIT_RUNNING in stats["waiting"] and _recap(scene, sid) is None


def test_a_session_that_just_changed_waits(scene):
    sid = _session(scene, minutes_ago=2.0)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None


def test_an_archived_session_is_not_recapped(scene):
    sid = _session(scene)
    hosted_store.update(scene.engine, sid, archived_at=utcnow().replace(tzinfo=None),
                        updated_at=(utcnow() - timedelta(minutes=20)).replace(tzinfo=None))
    _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None


def test_a_session_archived_since_the_record_was_read_is_not_picked(scene):
    sid = _session(scene)
    scene.wm.refresh(force=True)
    # Archived after the work record last read it: the row itself decides.
    hosted_store.update(scene.engine, sid, archived_at=utcnow().replace(tzinfo=None),
                        updated_at=(utcnow() - timedelta(minutes=20)).replace(tzinfo=None))
    job, _stats = R.next_job(scene.platform)
    assert job is None


def test_a_change_after_the_pick_sends_nothing(scene):
    sid = _session(scene)
    scene.wm.refresh(force=True)
    job, _stats = R.next_job(scene.platform)
    assert job is not None and job.kind == "tool_code" and job.ref == sid
    hosted_store.update(scene.engine, sid)  # a new turn ended meanwhile
    got = asyncio.run(R.write_one(scene.platform, job))
    assert got["state"] == "" and not scene.calls and _recap(scene, sid) is None


def test_a_reply_started_after_the_pick_sends_nothing(scene):
    """14-c review: a Build › Code row's ``updated_at`` moves when a turn
    ENDS, so a reply the owner starts between the pick and the send leaves
    the stamp as it was; only the running check right before sending stops
    it (``_tool_still_ready``)."""
    from iron_jarvis.hosted import service as HS

    sid = _session(scene)
    scene.wm.refresh(force=True)
    job, _stats = R.next_job(scene.platform)
    assert job is not None and job.kind == "tool_code" and job.ref == sid
    HS.service_for(scene.platform).live[sid] = SimpleNamespace(turn=object(), log=None)
    got = asyncio.run(R.write_one(scene.platform, job))
    assert got == {"state": "", "reason": R.WAIT_RUNNING} and not scene.calls and _recap(scene, sid) is None


@pytest.mark.parametrize("change", [{"account": "work"}, {"harness": "codex"}])
def test_a_tool_or_account_changed_after_the_pick_sends_nothing(scene, change):
    """14-c review: the tool and the account are compared right before
    sending, even when the row's stamp did not move."""
    sid = _session(scene)
    scene.wm.refresh(force=True)
    job, _stats = R.next_job(scene.platform)
    assert job is not None and job.ref == sid
    with session_scope(scene.engine) as db:
        stamp = db.get(HostedSessionRecord, sid).updated_at
    hosted_store.update(scene.engine, sid, updated_at=stamp, **change)
    got = asyncio.run(R.write_one(scene.platform, job))
    assert got == {"state": "", "reason": R.WAIT_CHANGED} and not scene.calls and _recap(scene, sid) is None


def test_several_accounts_turned_on_after_the_pick_sends_nothing(scene, monkeypatch):
    """Found by the validator of v1.673.0, shipped with 14-d: a session on
    this PC's own sign-in is picked while Several accounts is off, and
    Several accounts is turned on before the recap is sent. A call that
    names no account would then land on whichever account is free, so the
    check right before sending (``_tool_still_ready``) stops it: nothing
    goes out, and the next pass says why in words (``WHY_OWN_LOGIN``)."""
    sid = _session(scene)
    scene.wm.refresh(force=True)
    job, _stats = R.next_job(scene.platform)
    assert job is not None and job.ref == sid and job.setup["account"] == ""
    monkeypatch.setattr(scene.platform, "iron_proxy", SimpleNamespace(enabled=True), raising=False)
    got = asyncio.run(R.write_one(scene.platform, job))
    assert got == {"state": "", "reason": R.WAIT_CHANGED} and not scene.calls and _recap(scene, sid) is None
    _pass(scene)
    assert not scene.calls, "nothing goes out on another account"
    row = _recap(scene, sid)
    assert row.state == RECAP_NONE and row.reason == R.WHY_OWN_LOGIN


def test_the_switch_turned_off_after_the_pick_sends_nothing(scene, monkeypatch):
    sid = _session(scene)
    found = R.next_job

    def find_then_off(platform, **kw):
        got = found(platform, **kw)
        scene.platform.config.work_recaps_coding_tools = False
        return got

    monkeypatch.setattr(R, "next_job", find_then_off)
    stats = _pass(scene)
    assert "wrote" not in stats and not scene.calls and _recap(scene, sid) is None


# --------------------------------------------------------------------------- #
# 4. the record decides what is kept, and where it is told
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("stop,words", [
    ("interrupted", "its newest reply was stopped before it finished"),
    ("failed", "its newest reply failed before it finished"),
])
def test_a_reply_that_did_not_finish_keeps_only_done_lines_for_files_it_wrote(scene, stop, words):
    sid = _session(scene, events=_events(stop=stop))
    scene.answer = GOOD + "\n" + CLAIM
    _pass(scene)
    said = scene.calls[0]["messages"][0].content
    assert f"How this coding session ended, from Iron Jarvis's own record: {words}." in said
    row = _recap(scene, sid)
    assert row.state == RECAP_KEPT and row.dropped == 1
    assert row.text.split("\n") == [
        "Done: Changed the date format in export.py",
        "Open: The empty rows still print a blank line",
    ]


def test_a_failed_write_is_not_a_file_on_record(scene):
    sid = _session(scene, events=_events(stop="interrupted", write_ok=False))
    _pass(scene)
    assert _recap(scene, sid).text == "Open: The empty rows still print a blank line"


def test_the_recap_is_told_only_in_the_sessions_own_folder_and_shown_on_the_memory_page(scene):
    sid = _session(scene)
    plain = _block(scene)
    assert "CSV export dates" in plain and "  Done:" not in plain
    _pass(scene)
    told = _block(scene)
    assert "  Done: Changed the date format in export.py" in told
    assert "  Open: The empty rows still print a blank line" in told
    assert "Changed the date format" not in _block(scene, scene.other)
    # The Memory page shows it under the session, current.
    entries = scene.client.get("/work-record/entries", params={"folder": str(scene.folder)}).json()["entries"]
    [entry] = [e for e in entries if e["ref"] == sid]
    assert entry["recap"]["current"] is True
    assert entry["recap"]["lines"][0] == "Done: Changed the date format in export.py"


def test_the_words_are_the_owners_the_tools_and_each_steps_last_answer():
    lines, model, written, ended, finished = R.tool_code_lines(
        [make("user", text="a carried note", carry=True), make("steer", text="unread", state="queued")]
        + _events() + [make("tool", item="h1", name="Read", title="helper step", status="done", parent="x")]
    )
    said = [ln["content"] for ln in lines]
    assert said[0] == ASK and SAID in said
    assert "a carried note" not in said and "unread" not in said
    assert not any("helper step" in s for s in said)
    assert sum(1 for s in said if s.startswith("Read export.py")) == 1, "a step's last word only"
    assert (model, written, ended, finished) == ("sonnet", {"export.py"}, R.TOOL_ENDINGS["completed"], True)
