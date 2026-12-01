"""Next leaps 14-b (master plan R3.19): agent runs leave a recap
(``docs/next-leaps/04-a-memory-that-compounds.md``, idea 14, "Every worker
starts with the full story"; settled choice D-14.1).

Chats and Chat › Code sessions have left a checked recap since v1.492.0
(``workmap/recap``); an agent run left only its one result line. Now:

* the owner is ASKED ONCE (one suggestion on Improvements, while the setting
  ``work_recaps_runs`` was never answered and an agent run is on record);
  until the Yes nothing is sent, and after it runs are under the Work recaps
  switch and its limit of 30 a day;
* a finished run in a folder gets ONE call on its OWN served model and its
  own account, shown its kept conversation (``agents/transcript``) and its
  result; the same check keeps only what the record supports;
* the same refusals: low trust (its own, or a run it started), the demo
  model, a model that bills per use, Local only off this network; a task
  from another computer is never recapped;
* a run a schedule REPEATS is asked about only when its outcome or files
  differ from the last recapped run of the same title: thirty identical
  nightly runs make one call;
* the recap is told to a later chat only in the run's OWN folder, and the
  Memory page shows it;
* only runs that finish after the Yes are recapped (never a burst).

Made-up names and folders only.
"""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.agents import transcript as T
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import (
    AgentRun,
    AgentState,
    AgentType,
    RunTranscript,
    Session,
    SessionStatus,
    UndoJournal,
)
from iron_jarvis.daemon import chat_turn
from iron_jarvis.daemon.app import create_app
from iron_jarvis.harness import library
from iron_jarvis.providers import background_call, egress
from iron_jarvis.providers.adapters.base import LLMMessage, LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import recap as R
from iron_jarvis.workmap.index import work_map
from iron_jarvis.workmap.models import RECAP_KEPT, WorkRecap

TASK = "Update the spring price list for Baker Supplies and write the summary."
ANSWER = (
    "Done. I raised 14 prices by 3 percent in prices_spring.xlsx and wrote summary_spring.md. "
    "Two items have no supplier price yet: the oak shelf and the pine desk."
)
GOOD = (
    "DONE: Raised 14 prices by 3 percent in prices_spring.xlsx\n"
    "DONE: Wrote summary_spring.md\n"
    "OPEN: The oak shelf and the pine desk have no supplier price yet"
)


# --------------------------------------------------------------------------- #
# a scratch install, a scripted model, runs written as the runtime writes them
# --------------------------------------------------------------------------- #
@pytest.fixture()
def scene(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_turn, "GROUNDING_SOFT_S", 60.0)
    app = create_app(str(tmp_path / "home"))
    folder = tmp_path / "Baker prices"
    folder.mkdir()
    other = tmp_path / "Somewhere else"
    other.mkdir()
    s = SimpleNamespace()
    s.app, s.client, s.platform = app, TestClient(app), app.state.platform
    s.engine, s.folder, s.other, s.tmp = s.platform.engine, folder, other, tmp_path
    s.home = s.platform.config.home
    s.wm = work_map(s.engine, s.home)
    s.calls, s.billed, s.answer = [], [], GOOD
    s.served = None

    async def fake_complete(**kw):
        s.calls.append({**kw, "scope": egress.current_scope(), "background": background_call.what()})
        if isinstance(s.answer, Exception):
            raise s.answer
        provider, model = s.served or (kw.get("provider"), kw.get("model") or "")
        return RouteResult(LLMResponse(text=s.answer), provider, model)

    s.platform.router.complete = fake_complete
    monkeypatch.setattr(s.platform.providers, "available", lambda name: True, raising=False)
    monkeypatch.setattr(library, "_bill", lambda platform, route, thread_id: s.billed.append(thread_id))
    R.reset_calls()
    # Recaps (chats) were switched on two days ago; the owner said Yes to
    # agent runs an hour ago.
    (s.home / R.MARKER).write_text(json.dumps({
        "since": (utcnow() - timedelta(days=2)).replace(tzinfo=None).isoformat(),
        "runs_since": (utcnow() - timedelta(hours=1)).replace(tzinfo=None).isoformat(),
    }))
    s.platform.config.work_recaps_runs = True
    return s


def _messages(task=TASK, answer=ANSWER):
    """A flat run's kept conversation, encoded exactly as the runtime keeps it."""
    return T._encode([
        LLMMessage(role="user", content=task),
        LLMMessage(role="assistant", content="I will read the price list first.",
                   tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "prices_spring.xlsx"})]),
        LLMMessage(role="tool", content="14 rows priced; oak shelf: no supplier price; pine desk: no supplier price",
                   tool_call_id="c1", name="read_file"),
        LLMMessage(role="assistant", content="Raising the 14 prices by 3 percent now.",
                   tool_calls=[ToolCall(id="c2", name="write_file", arguments={"path": "summary_spring.md"})]),
        LLMMessage(role="tool", content="wrote summary_spring.md", tool_call_id="c2", name="write_file"),
    ])


def _run(scene, *, task=TASK, answer=ANSWER, folder=None, minutes_ago=5.0, provider="claude-cli",
         model="sonnet", origin="user_task", options=None, trust="full", tainted=False,
         status=SessionStatus.COMPLETED, files=("prices_spring.xlsx", "summary_spring.md"),
         transcript=True, outcome="completed") -> str:
    """One finished agent run as the orchestrator leaves it: its row, its
    root run (the SERVED provider and model, its result), its kept
    conversation and the files the undo journal says it wrote."""
    where = scene.folder if folder is None else folder
    finished = (utcnow() - timedelta(minutes=minutes_ago)).replace(tzinfo=None)
    with session_scope(scene.engine) as db:
        sess = Session(task=task, agent_type=AgentType.BUILDER, provider=provider, model=model,
                       status=status, workspace_path=str(where), origin=origin, outcome=outcome,
                       options_json=json.dumps(options or {}), trust=trust,
                       tainted_at=finished if tainted else None, summary=answer[:200],
                       created_at=finished - timedelta(minutes=3),
                       finished_at=finished if status != SessionStatus.ACTIVE else None)
        db.add(sess)
        db.commit()
        sid = sess.id
        run = AgentRun(session_id=sid, provider=provider, model=model, state=AgentState.COMPLETED,
                       steps=3, result=answer, created_at=finished - timedelta(minutes=3),
                       finished_at=finished)
        db.add(run)
        db.commit()
        if transcript:
            db.add(RunTranscript(run_id=run.id, session_id=sid, messages_json=json.dumps(_messages(task, answer))))
        for i, name in enumerate(files):
            db.add(UndoJournal(action_id=f"tool_{sid}_{i}", session_id=sid, tool="write_file", kind="file_delete",
                               reversible=True, pre_inline=json.dumps({"path": str(where / name), "mode": "text"})))
        db.commit()
    return sid


def _pass(scene):
    scene.wm.refresh(force=True)
    return asyncio.run(R.pass_once(scene.platform))


def _recap(scene, sid):
    with session_scope(scene.engine) as db:
        row = db.get(WorkRecap, f"run:{sid}")
        if row is not None:
            db.expunge(row)
        return row


def _block(scene, folder=None):
    scene.wm.refresh(force=True)
    return B.work_block(scene.platform, folder=str(scene.folder if folder is None else folder))


# --------------------------------------------------------------------------- #
# 1. a finished run is recapped on its own model, checked, told in its folder
# --------------------------------------------------------------------------- #
def test_a_finished_run_gets_a_checked_recap_from_its_own_served_model(scene):
    sid = _run(scene, provider="claude-cli", model="sonnet")
    stats = _pass(scene)
    assert stats["wrote"]["state"] == RECAP_KEPT, stats
    [call] = scene.calls
    # The run's OWN served provider and model, pinned, with no tools, as a
    # background call that rings nothing when it fails.
    assert (call["provider"], call["model"]) == ("claude-cli", "sonnet")
    assert call["pin"] is True and call["tools"] == [] and call["system"] == R.RECAP_SYSTEM
    assert call["background"]
    said = call["messages"][0].content
    # Shown the run's kept conversation: the task, what it did, what the
    # tools answered, and its result.
    assert "[BEGIN CONVERSATION" in said and "User: Update the spring price list" in said
    assert "oak shelf: no supplier price" in said and "Two items have no supplier price yet" in said
    row = _recap(scene, sid)
    assert row.state == RECAP_KEPT and row.asked and row.kind == "run" and row.provider == "claude-cli"
    assert row.text.split("\n") == [
        "Done: Raised 14 prices by 3 percent in prices_spring.xlsx",
        "Done: Wrote summary_spring.md",
        "Open: The oak shelf and the pine desk have no supplier price yet",
    ]


def test_the_served_model_is_the_runs_own_not_the_one_it_asked_for(scene):
    sid = _run(scene, provider="claude-cli", model="sonnet")
    with session_scope(scene.engine) as db:
        # The run asked for one model; its root run says another served it.
        sess = db.get(Session, sid)
        sess.provider, sess.model = "codex-cli", "gpt-5"
        db.add(sess)
        db.commit()
    _pass(scene)
    assert (scene.calls[0]["provider"], scene.calls[0]["model"]) == ("claude-cli", "sonnet")


def test_a_line_the_run_does_not_support_is_dropped(scene):
    sid = _run(scene)
    scene.answer = GOOD + "\nDONE: Raised 15 prices in prices_autumn.xlsx"
    _pass(scene)
    row = _recap(scene, sid)
    assert row.state == RECAP_KEPT and row.dropped == 1
    assert "prices_autumn.xlsx" not in row.text and "15" not in row.text


def test_the_recap_is_told_only_in_the_runs_own_folder_and_shown_on_the_memory_page(scene):
    sid = _run(scene)
    plain = _block(scene)
    assert "Update the spring price list" in plain and "  Done:" not in plain
    _pass(scene)
    told = _block(scene)
    assert "  Done: Raised 14 prices by 3 percent in prices_spring.xlsx" in told
    assert "  Open: The oak shelf and the pine desk have no supplier price yet" in told
    assert told.rstrip().endswith(B.RECAP_NOTE)
    # Another folder is never told it.
    elsewhere = _block(scene, scene.other)
    assert "Raised 14 prices" not in elsewhere
    # The Memory page shows it under the run, current.
    entries = scene.client.get("/work-record/entries", params={"folder": str(scene.folder)}).json()["entries"]
    [entry] = [e for e in entries if e["ref"] == sid]
    assert entry["recap"]["current"] is True
    assert entry["recap"]["lines"][0] == "Done: Raised 14 prices by 3 percent in prices_spring.xlsx"


def test_the_run_is_asked_again_right_before_anything_is_sent(scene):
    sid = _run(scene)
    scene.wm.refresh(force=True)
    job, _stats = R.next_job(scene.platform)
    assert job is not None and job.kind == "run" and job.ref == sid
    with session_scope(scene.engine) as db:
        row = db.get(Session, sid)
        row.trust = "low"  # lowered after the pick (a late flag)
        db.add(row)
        db.commit()
    got = asyncio.run(R.write_one(scene.platform, job))
    assert got["state"] == "" and not scene.calls and _recap(scene, sid) is None
    # The next pass writes it down as never.
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_LOW_TRUST


def test_a_run_is_asked_about_once(scene):
    _run(scene)
    _pass(scene)
    _pass(scene)
    assert len(scene.calls) == 1


def test_a_running_run_is_not_recapped(scene):
    sid = _run(scene, status=SessionStatus.ACTIVE)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None


def test_a_run_that_just_finished_waits_a_moment(scene):
    sid = _run(scene, minutes_ago=0.2)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None


def test_the_runs_words_are_its_task_its_steps_and_its_result_never_the_runtimes_notes():
    from iron_jarvis.computeruse.safety import wrap_untrusted

    page = "Supplier page: oak shelf 120.00 " + "filler words " * 200 + "pine desk 99.50"
    rows = T._encode([
        LLMMessage(role="user", content=TASK),
        LLMMessage(role="assistant", content="", tool_calls=[ToolCall(id="c1", name="web_fetch", arguments={})]),
        LLMMessage(role="tool", content=wrap_untrusted(page), tool_call_id="c1", name="web_fetch"),
        LLMMessage(role="user", content="[Iron Jarvis: check again before you say done]"),
        LLMMessage(role="assistant", content="Checked again."),
    ])
    lines = R.run_lines(TASK, rows, ANSWER)
    assert [ln["role"] for ln in lines] == ["user", "assistant", "assistant", "assistant", "assistant"]
    assert lines[0]["content"] == TASK and lines[1]["content"] == "(used: web_fetch)"
    tool = lines[2]
    assert tool["speaker"].startswith("What web_fetch answered") and "not the assistant" in tool["speaker"]
    # The fence's words to the model are gone; the answer is cut at a word.
    assert "UNTRUSTED" not in tool["content"] and tool["content"].startswith("Supplier page: oak shelf 120.00")
    assert len(tool["content"]) <= R.TOOL_CHARS + 2 and tool["content"].endswith("…")
    # The runtime's own nudge is never shown as the user's words.
    assert all("check again before" not in ln["content"] for ln in lines)
    assert lines[-1]["content"] == ANSWER
    shown = R.transcript_text(lines)
    assert "What web_fetch answered (tool output, not the assistant): Supplier page" in shown
    # A result the conversation already ends on is not said twice.
    again = R.run_lines(TASK, rows, "Checked again.")
    assert [ln["content"] for ln in again].count("Checked again.") == 1


def test_a_run_with_no_kept_conversation_is_shown_its_task_and_result(scene):
    # A decomposed run keeps no flat conversation: the task and its result
    # are what is on record (too short to recap, so nothing is asked).
    sid = _run(scene, transcript=False)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_SHORT


# --------------------------------------------------------------------------- #
# 2. the same refusals as work recaps, and a task from another computer
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("how", ["its own", "lowered while it ran"])
def test_a_low_trust_run_writes_none(scene, how):
    sid = _run(scene, trust="low") if how == "its own" else _run(scene, tainted=True)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_LOW_TRUST


def test_a_run_whose_helper_read_flagged_content_writes_none(scene):
    sid = _run(scene)
    child = _run(scene, task="read the supplier page", trust="low", files=())
    with session_scope(scene.engine) as db:
        root = db.exec(select(AgentRun).where(AgentRun.session_id == sid)).first()
        kid = db.exec(select(AgentRun).where(AgentRun.session_id == child)).first()
        kid.parent_id = root.id
        db.add(kid)
        db.commit()
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_LOW_TRUST


def test_the_demo_model_writes_no_recap(scene):
    sid = _run(scene, provider="mock", model="mock")
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_DEMO


def test_a_model_that_bills_per_use_writes_none(scene, monkeypatch):
    sid = _run(scene, provider="anthropic", model="claude-sonnet")
    monkeypatch.setattr(R, "_bills_per_use", lambda platform, provider, model: provider == "anthropic")
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_PAY


def test_local_only_run_is_recapped_only_by_a_model_on_this_network(scene, monkeypatch):
    away = _run(scene, options={"local_only": True}, task="Away job for Baker")
    monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: False)
    _pass(scene)
    assert not scene.calls and _recap(scene, away).reason == R.WHY_LOCAL_ONLY
    monkeypatch.setattr(egress, "stays_on_this_network", lambda *a, **k: True)
    home = _run(scene, options={"local_only": True}, provider="custom", model="glm", task="Home job for Baker")
    _pass(scene)
    [call] = scene.calls
    assert call["scope"].on is True and call["provider"] == "custom"
    assert _recap(scene, home).state == RECAP_KEPT


def test_a_task_from_another_computer_is_never_recapped(scene):
    sid = _run(scene, origin="remote:office-pc")
    _pass(scene)
    assert not scene.calls and _recap(scene, sid).reason == R.WHY_REMOTE


def test_the_runs_account_is_used_and_one_near_its_limit_waits(scene, monkeypatch):
    sid = _run(scene, options={"account": "work"})
    seen = []
    monkeypatch.setattr(library, "account_refusal",
                        lambda platform, setup: seen.append(dict(setup)) or "at its limit")
    stats = _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None and R.WAIT_ACCOUNT in stats["waiting"]
    assert seen and seen[0]["account"] == "work"


def test_emergency_stop_the_switch_and_the_daily_limit_hold(scene, monkeypatch):
    _run(scene)
    scene.platform.config.autonomy_kill_switch = True
    assert _pass(scene) == {"skipped": "emergency stop"}
    scene.platform.config.autonomy_kill_switch = False
    monkeypatch.setattr(R, "calls_today", lambda home=None, now=None: R.RECAPS_PER_DAY)
    assert _pass(scene) == {"skipped": "daily limit"}
    assert not scene.calls


def test_a_no_while_the_recap_is_being_written_ends_the_call(scene):
    """The owner presses Undo on the Yes (or turns "Work recaps: agent runs"
    off) during the call: the call is cancelled and nothing is kept."""
    sid = _run(scene)
    cancelled = []

    async def slow_complete(**kw):
        scene.calls.append(kw)
        scene.platform.config.work_recaps_runs = False
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
        return RouteResult(LLMResponse(text=GOOD), kw.get("provider"), kw.get("model") or "")

    scene.platform.router.complete = slow_complete
    stats = _pass(scene)
    assert len(scene.calls) == 1 and cancelled == [True]
    assert stats["wrote"] == {"state": "", "reason": R.WAIT_STOPPED}
    assert _recap(scene, sid) is None


def test_a_no_after_the_run_is_found_sends_nothing(scene, monkeypatch):
    """The switch is read again between finding the run and sending."""
    sid = _run(scene)
    found = R.next_job

    def find_then_no(platform, **kw):
        got = found(platform, **kw)
        scene.platform.config.work_recaps_runs = False
        return got

    monkeypatch.setattr(R, "next_job", find_then_no)
    stats = _pass(scene)
    assert "wrote" not in stats and not scene.calls and _recap(scene, sid) is None


# --------------------------------------------------------------------------- #
# 3. offered once: nothing is sent for a run before the owner's Yes
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("answer", [None, False])
def test_before_the_yes_or_after_a_no_no_run_is_recapped(scene, answer):
    scene.platform.config.work_recaps_runs = answer
    sid = _run(scene)
    _pass(scene)
    assert not scene.calls and _recap(scene, sid) is None


def test_work_recaps_off_covers_runs_too(scene):
    _run(scene)
    scene.platform.config.work_recaps = False
    assert _pass(scene) is None
    assert not scene.calls


def test_only_runs_that_finish_after_the_yes_are_recapped(scene):
    old = _run(scene, minutes_ago=180.0, task="An old job from before the yes")
    marker = json.loads((scene.home / R.MARKER).read_text())
    marker.pop("runs_since")
    (scene.home / R.MARKER).write_text(json.dumps(marker))
    _pass(scene)
    assert not scene.calls and _recap(scene, old) is None
    # The first pass after the Yes wrote when runs started being recapped.
    assert json.loads((scene.home / R.MARKER).read_text()).get("runs_since")


def test_a_no_drops_the_start_so_a_later_yes_starts_from_then(scene):
    scene.platform.config.work_recaps_runs = False
    _pass(scene)
    assert "runs_since" not in json.loads((scene.home / R.MARKER).read_text())


def test_a_no_drops_the_start_even_while_every_pass_finds_a_chat(scene, monkeypatch):
    # Every pass finds a chat to recap, so no pass reaches the runs.
    monkeypatch.setattr(R, "_next_chat_job", lambda platform, now: (object(), {"examined": 1}))
    scene.platform.config.work_recaps_runs = False
    R.next_job(scene.platform)
    assert "runs_since" not in json.loads((scene.home / R.MARKER).read_text())


def _offer(scene):
    items = scene.client.get("/improvements").json()["items"]
    return [it for it in items if it["kind"] == "run_recaps"]


def test_the_offer_shows_once_an_agent_run_is_on_record_and_never_after_an_answer(scene):
    scene.platform.config.work_recaps_runs = None
    scene.wm.refresh(force=True)
    assert _offer(scene) == []  # no agent run on record yet: nothing to offer
    _run(scene)
    scene.wm.refresh(force=True)
    [offer] = _offer(scene)
    assert offer["accept"]["path"] == "/work-record/run-recaps/on"
    assert offer["decline"]["path"] == "/work-record/run-recaps/decline"
    # What it costs, in plain words, before anything is sent.
    assert "request" in offer["why"] and "per use" in offer["why"]
    assert not scene.calls
    got = scene.client.post(offer["accept"]["path"], json={})
    assert got.status_code == 200 and got.json()["action_id"]
    assert scene.platform.config.work_recaps_runs is True
    assert _offer(scene) == []
    # Undo through the settings ledger puts it back as it was (unanswered).
    undo = scene.client.post(f"/undo/{got.json()['action_id']}")
    assert undo.status_code == 200, undo.text
    assert scene.platform.config.work_recaps_runs is None
    no = scene.client.post("/work-record/run-recaps/decline", json={})
    assert no.status_code == 200 and scene.platform.config.work_recaps_runs is False
    assert _offer(scene) == []


def test_the_offer_waits_while_work_recaps_are_off(scene):
    scene.platform.config.work_recaps_runs = None
    scene.platform.config.work_recaps = False
    _run(scene)
    scene.wm.refresh(force=True)
    assert _offer(scene) == []


def test_the_setting_is_a_schema_row_chat_can_change():
    from iron_jarvis.core.config import Config
    from iron_jarvis.settings.schema import SETTINGS

    row = {s.key: s for s in SETTINGS}["work_recaps_runs"]
    assert row.type == "bool" and row.unset_ok and row.group == "memory"
    assert Config.model_fields["work_recaps_runs"].default is None
    # A hand edit that is not a real true/false reads as "not answered yet".
    assert Config._clean_work_recaps_runs("yes") is None and Config._clean_work_recaps_runs(True) is True


# --------------------------------------------------------------------------- #
# 4. a schedule's repeat makes one call, not one per run
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("origin", ["schedule:nightly prices", "workflow:nightly prices"])
def test_thirty_identical_nightly_runs_make_one_call(scene, origin):
    # A schedule's own run, or a workflow's step on its cron trigger: both
    # repeat by themselves.
    sids = [
        _run(scene, origin=origin, minutes_ago=5.0 + i)
        for i in range(30)
    ]
    for _ in range(35):
        _pass(scene)
    assert len(scene.calls) == 1
    rows = [_recap(scene, sid) for sid in sids]
    assert sum(1 for r in rows if r and r.state == RECAP_KEPT) == 1
    repeats = [r for r in rows if r and r.reason == R.WHY_REPEAT]
    assert len(repeats) == 29 and not any(r.asked for r in repeats)


def test_a_repeat_whose_files_or_outcome_differ_is_asked_about(scene):
    _run(scene, origin="schedule:nightly prices", minutes_ago=30.0)
    _pass(scene)
    _run(scene, origin="schedule:nightly prices", minutes_ago=20.0, files=("prices_spring.xlsx",))
    _pass(scene)
    _run(scene, origin="schedule:nightly prices", minutes_ago=10.0, outcome="completed_with_failures")
    _pass(scene)
    assert len(scene.calls) == 3


@pytest.mark.parametrize("origin", ["autonomy", "reflex:new invoice"])
def test_other_runs_that_repeat_by_themselves_are_asked_about_once(scene, origin):
    for i in range(4):
        _run(scene, origin=origin, minutes_ago=5.0 + i)
    for _ in range(6):
        _pass(scene)
    assert len(scene.calls) == 1


def test_a_run_the_owner_started_twice_is_asked_about_each_time(scene):
    _run(scene, minutes_ago=30.0)
    _pass(scene)
    _run(scene, minutes_ago=10.0)
    _pass(scene)
    assert len(scene.calls) == 2


def test_each_iteration_of_a_goal_is_asked_about(scene):
    # A goal's iterations carry one job on (same task title, often the same
    # file and outcome): a later iteration's Done lines are what mark an
    # earlier one's Open lines "may be done", so none is skipped as a repeat.
    sids = [_run(scene, origin="goal:g1", minutes_ago=5.0 + i) for i in range(3)]
    for _ in range(5):
        _pass(scene)
    assert len(scene.calls) == 3
    assert not any((r := _recap(scene, sid)) and r.reason == R.WHY_REPEAT for sid in sids)


# --------------------------------------------------------------------------- #
# 5. how the run ended comes from Iron Jarvis's own record, never its words
# --------------------------------------------------------------------------- #
CLAIM = "DONE: Updated the price list for Baker Supplies"


def test_a_finished_run_is_told_it_finished_and_keeps_its_done_lines(scene):
    sid = _run(scene)
    scene.answer = GOOD + "\n" + CLAIM
    _pass(scene)
    said = scene.calls[0]["messages"][0].content
    assert "How this run ended, from Iron Jarvis's own record: it finished." in said
    assert "Done: Updated the price list for Baker Supplies" in _recap(scene, sid).text


@pytest.mark.parametrize("status,outcome,words", [
    (SessionStatus.FAILED, None, "it failed before it finished"),
    (SessionStatus.CANCELLED, None, "it was stopped before it finished"),
    (SessionStatus.COMPLETED, "completed_with_failures", "some of its changes did not land"),
    (SessionStatus.COMPLETED, "did_nothing", "without running a single tool"),
])
def test_a_run_that_did_not_finish_keeps_only_done_lines_for_files_on_record(scene, status, outcome, words):
    # The run's own model said "Done"; the record says it did not finish.
    sid = _run(scene, status=status, outcome=outcome)
    scene.answer = GOOD + "\n" + CLAIM
    _pass(scene)
    said = scene.calls[0]["messages"][0].content
    assert "How this run ended, from Iron Jarvis's own record: " in said and words in said
    row = _recap(scene, sid)
    assert row.state == RECAP_KEPT and row.dropped == 1
    assert row.text.split("\n") == [
        "Done: Raised 14 prices by 3 percent in prices_spring.xlsx",
        "Done: Wrote summary_spring.md",
        "Open: The oak shelf and the pine desk have no supplier price yet",
    ]


def test_a_failed_run_with_no_files_on_record_keeps_no_done_line(scene):
    sid = _run(scene, status=SessionStatus.FAILED, outcome=None, files=())
    scene.answer = GOOD + "\n" + CLAIM
    _pass(scene)
    row = _recap(scene, sid)
    assert row.state == RECAP_KEPT
    assert row.text == "Open: The oak shelf and the pine desk have no supplier price yet"


def test_how_a_run_ended_reads_its_status_before_its_outcome():
    # A run that failed or was stopped never reads as finished, whatever
    # its outcome column says.
    assert R.run_ending("failed", "completed") == ("it failed before it finished", False)
    assert R.run_ending("cancelled", "completed") == ("it was stopped before it finished", False)
    assert R.run_ending("completed", "completed") == ("it finished", True)
    assert R.run_ending("completed", "") == ("it finished", True)
    assert R.run_ending("completed", "rehearsed") == ("it was a rehearsal, so nothing was changed", False)
    assert R.run_ending("completed", "needs_you")[1] is False
