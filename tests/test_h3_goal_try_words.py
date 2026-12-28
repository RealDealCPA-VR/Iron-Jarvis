"""H-3 (fix 1): a goal's try is shown in its goal's own words, everywhere.

A goal's try is TOLD its goal's words followed by the parts code adds for
the model: on every try after the first the checkpoint block
(``goal_list.PROGRESS_TITLE``: the previous try's session id and iteration,
the ledger's files, the previous try's report), then the list block
(``goals/goal_list.list_block``: the list's counts, its next items FENCED as
data, the list tools by their ids) and the standing instruction. Those parts
are the model's. 08-b took them off the run page's
title and Summary, the runs list and the board card; its last review found
six more places, the most visible being the bell's card for a try a restart
cut off ("## The goal's list (kept from one try th…").

The class is closed at ONE place that decides, ``goal_list.shown_task``, and
every place that shows a run's task to the owner reads it (``_session_view``,
so every route that serves a session row; ``mission.display_objective``; the
restart list; the bell's asks; the Activity events; the receipt; the export;
the phone's ``/sessions``; memory, recaps, search, the day's record...).
Pinned here, through the real daemon (``create_app``), the real goal engine,
orchestrator and agent loop, with a stand-in model that records what it is
told (no real model is called):

* the MODEL is still told the whole task, checkpoint, list block and fenced
  item and all (and the row keeps it), on the first try and on a later one;
* every surface the owner reads says the goal's own words and never the
  checkpoint block (H-3 review: the bell's restart card of a later try read
  "## Progress so far (deterministic checkpoint) - previous session: ..."),
  the list block, its fence or the tool names, on the first try and on a
  later one;
* every other run's task is shown exactly as it is;
* THE NEXT ONE: a scan of ``src/iron_jarvis`` fails when a new place reads a
  run's task without ``shown_task`` (each place that may is listed below with
  the reason it never reaches the owner), and when a listed place reads it
  more times than it has reasons for (H-3 review 4: a new event inside the
  agent loop was absorbed by the loop's model-facing reads). It counts a
  read of ``<x>.task`` whatever follows it (``row.task.strip()``,
  ``s.task.splitlines()[0]``, ``s.task.replace(...)``, a slice, an f-string,
  a ``task=`` argument, a column in a query such as
  ``select(Session.task)`` or ``Session.task.contains(...)``; H-3 review 5),
  skipping only ``self.task`` and an asyncio task's own attributes
  (``.task.done()``, ``.task.cancel()``...), and ``getattr(x, "task")``.
  NOT COVERED by the scan: a dict's ``["task"]`` or ``.get("task")`` (a
  session's dict or API row, an event's payload), a row dumped whole
  (``model_dump``), SQL written as text, ``getattr(x, name)`` with the name
  in a variable, a value read earlier and passed on, and the dashboard's own
  reads of a session's ``.task``. A dict or a dashboard row made from a
  ``.task`` read is seen where that read is made (every route's session row
  goes through ``_session_view``, every event of a try is pinned below); one
  made in any of the ways just named is caught by nothing here.
  ``test_the_scan_sees_each_everyday_way_to_read_a_task`` pins both lists.
"""

from __future__ import annotations

import ast
import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from iron_jarvis.computeruse.safety import _FENCE_TOP
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.ids import utcnow
from iron_jarvis.core.models import Session as SessionRow
from iron_jarvis.core.models import SessionStatus
from iron_jarvis.daemon.app import create_app
from iron_jarvis.goals.goal_list import (
    CONTINUE_RECAP_MARK,
    LIST_INSTRUCTION,
    LIST_TITLE,
    PROGRESS_TITLE,
    shown_task,
    shown_task_of,
)
from iron_jarvis.providers.adapters.base import LLMResponse
from iron_jarvis.providers.adapters.mock import MockLLMAdapter

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src" / "iron_jarvis"

CONTRACT = "Chase every supplier quote."
ITEM = "supplier Q-17"
#: What may never reach the owner from a goal's try: the checkpoint block's
#: heading and lines, the list block's heading, its fence, the list tools by
#: id and the standing instruction.
ENGINE_WORDS = (
    PROGRESS_TITLE, "Progress so far", "previous session:", "(iteration", "previous report:",
    "files recorded by the ledger", LIST_TITLE, _FENCE_TOP, "worklist_next", "worklist_add",
    LIST_INSTRUCTION,
)


class _Told(MockLLMAdapter):
    """The model: records every message it is sent, then finishes."""

    provider = "mock"
    model = "mock-1"

    def __init__(self) -> None:
        super().__init__([])
        self.seen: list[list[tuple[str, str]]] = []

    async def complete(self, *, system, messages, tools, **_kw):  # type: ignore[override]
        self.seen.append([(m.role, str(m.content or "")) for m in messages])
        return LLMResponse(
            text="Asked the suppliers.", finish_reason="stop",
            usage={"input_tokens": 1200, "output_tokens": 80},
        )


@pytest.fixture()
def desk(tmp_path):
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    p.config.default_provider, p.config.default_model = "mock", ""
    told = _Told()
    p.providers.register("mock", lambda model=None: told)
    yield app, p, told
    try:
        p.scheduler.shutdown()
    except Exception:  # noqa: BLE001
        pass


def _engine_words(text: str) -> list[str]:
    return [w for w in ENGINE_WORDS if w in text]


def _two_tries(app, p) -> tuple[dict, list[str], list[tuple[str, dict]]]:
    """A goal (through the route, no "Done when") with an item on its list,
    and TWO real tries of it (the real engine, orchestrator and agent loop;
    the stand-in model): the second carries the checkpoint block (H-3
    review). Returns the goal, the tries' session ids (first, later) and
    every event published."""
    client = TestClient(app)
    r = client.post("/goals", json={"name": "quotes", "contract_text": CONTRACT, "budget": {"max_dollars": 5}})
    assert r.status_code == 200, r.text
    goal = r.json()["goal"]
    p.worklist.add(p.worklist.board_for_goal(goal["id"]), [(ITEM, "")])
    seen: list[tuple[str, dict]] = []
    publish = p.event_bus.publish

    async def spy(type_, payload=None, *a, **kw):
        seen.append((str(type_), dict(payload or {})))
        return await publish(type_, payload, *a, **kw)

    p.event_bus.publish = spy  # type: ignore[method-assign]
    sids: list[str] = []
    try:
        for _ in range(2):
            result = asyncio.run(p.goal_engine.run_iteration(goal["id"]))
            assert result.get("ok") and result.get("session_id"), result
            sids.append(result["session_id"])
    finally:
        p.event_bus.publish = publish  # type: ignore[method-assign]
    return goal, sids, seen


def test_the_model_is_told_the_whole_try_and_the_owner_sees_the_goals_words(desk):
    app, p, told = desk
    goal, (first, later), events = _two_tries(app, p)
    client = TestClient(app)

    # THE MODEL is told each try's whole task: the goal's words, the list
    # block with its item fenced as data, the standing instruction; and on
    # the later try the checkpoint block too (the first try's session id,
    # its iteration and its report).
    told_users = [next(text for role, text in call if role == "user") for call in told.seen]
    assert told_users, "the tries never reached the model"
    for part in (CONTRACT, LIST_TITLE, _FENCE_TOP, ITEM, LIST_INSTRUCTION):
        assert part in told_users[0], part
    assert PROGRESS_TITLE not in told_users[0]
    later_told = [t for t in told_users if PROGRESS_TITLE in t]
    assert later_told, "the later try was never told its checkpoint"
    for part in (CONTRACT, f"- previous session: {first} (iteration 1)", "- previous report: Asked the suppliers.",
                 LIST_TITLE, _FENCE_TOP, ITEM, LIST_INSTRUCTION):
        assert part in later_told[0], part
    for sid, checkpoint in ((first, False), (later, True)):
        with session_scope(p.engine) as db:
            kept = db.get(SessionRow, sid).task
        assert LIST_TITLE in kept and ITEM in kept and kept.endswith(LIST_INSTRUCTION)
        assert (PROGRESS_TITLE in kept) is checkpoint and (first in kept) is checkpoint
        shown = shown_task(kept, f"goal:{goal['id']}")
        assert shown == CONTRACT and not _engine_words(shown), shown

    for sid in (first, later):
        # EVERY session row a route serves (``_session_view``): the runs
        # list, the run page, a project's runs, the team tree...
        rows = [s for s in client.get("/sessions").json()["sessions"] if s["id"] == sid]
        assert [s["task"] for s in rows] == [CONTRACT]
        assert client.get(f"/sessions/{sid}").json()["session"]["task"] == CONTRACT
        # The run's receipt and its export.
        assert client.get(f"/sessions/{sid}/result").json()["task"] == CONTRACT
        md = client.get(f"/sessions/{sid}/export?format=md").text
        assert md.startswith(f"# Iron Jarvis session — {CONTRACT}\n"), md[:200]
        assert not _engine_words(md.split("## Tool calls")[0])
        exported = client.get(f"/sessions/{sid}/export?format=json").json()
        assert exported["session"]["task"] == CONTRACT

    # The ACTIVITY lines: no event of the try carries the list block.
    assert any(t == "session.created" for t, _ in events)
    for type_, payload in events:
        said = " ".join(str(v) for v in payload.values())
        assert not _engine_words(said), (type_, payload)
        if "task" in payload:
            assert payload["task"] == CONTRACT, (type_, payload)

    # THE BELL's card (and the Overview's note) for a try a restart cut off:
    # the first try and a later one (H-3 review: the later one's card read
    # "...## Progress so far (deterministic checkpoint) - previous session").
    for sid in (first, later):
        with session_scope(p.engine) as db:
            row = db.get(SessionRow, sid)
            row.status = SessionStatus.FAILED
            row.interrupted_at = utcnow()
            db.add(row)
            db.commit()
    cut = {s["id"]: s for s in client.get("/sessions/interrupted").json()["sessions"]}
    for sid in (first, later):
        assert cut[sid]["task"] == CONTRACT and cut[sid]["objective"] == CONTRACT, cut[sid]

    # THE PHONE's /sessions.
    from iron_jarvis.reflex.commands import CommandInterpreter

    said = asyncio.run(CommandInterpreter(p, p.goal_engine.orch, None).interpret("/sessions"))
    assert CONTRACT in said and not _engine_words(said) and first not in said, said

    # Chat's lookup of past work names it in the goal's words.
    from iron_jarvis.projects.recent_activity import run_line

    for sid in (first, later):
        with session_scope(p.engine) as db:
            line = run_line(db.get(SessionRow, sid))
        assert CONTRACT in line and not _engine_words(line), line


def test_a_later_try_and_an_older_follow_up_read_in_the_owners_words():
    later = "\n\n".join([
        CONTRACT,
        "Done when: every supplier has sent a quote",
        "## Progress so far (deterministic checkpoint)\n- previous session: s_1 (iteration 1)",
        f"{LIST_TITLE}\n\nFrom the list itself: 0 done, 1 still to do (of 1).\n\n{_FENCE_TOP}\n- {ITEM}",
        LIST_INSTRUCTION,
    ])
    words = shown_task(later, "goal:g1")
    # The contract and "Done when" only: never the checkpoint (H-3 review).
    assert words == f"{CONTRACT}\n\nDone when: every supplier has sent a quote", words
    assert "Progress so far" not in words and "(iteration" not in words and "s_1" not in words
    assert not _engine_words(words) and ITEM not in words
    # A follow-up made from a try before H-3: its own words, never the recap
    # (which quotes the old task, list block and all).
    follow = f"Also chase supplier B.{CONTINUE_RECAP_MARK} Original task: {later!r}. Prior result: x]"
    assert shown_task(follow, "goal:g1") == "Also chase supplier B."
    # A try composed with no list store ends with the instruction alone.
    assert shown_task(f"{CONTRACT}\n\n{LIST_INSTRUCTION}", "goal:g1") == CONTRACT


@pytest.mark.parametrize("origin", [None, "", "chat", "job:mission", "schedule:nightly", "project:p1", "user"])
def test_every_other_runs_task_is_shown_exactly_as_it_is(origin):
    for task in (
        f"{CONTRACT}\n\n{LIST_TITLE}\n\n{LIST_INSTRUCTION}",
        f"Do it.{CONTINUE_RECAP_MARK} Original task: 'x'. Prior result: y]",
        "  Rename the scans  \n",
        "",
    ):
        assert shown_task(task, origin) == task
        assert shown_task_of(SessionRow(task=task, origin=origin)) == task


# --------------------------------------------------------------------------- #
# THE NEXT ONE: every read of a run's task goes through shown_task, or is
# listed here with the reason it never reaches the owner.
# --------------------------------------------------------------------------- #

#: Calls whose argument is the owner's words, never the raw task.
_SHOWN = frozenset({"shown_task", "shown_task_of", "_shown_task", "_shown_task_of", "display_objective", "_run_title"})

_MODEL = "what a model is told or reads to do the work"
_MATCH = "compared, keyed or counted; never shown"
_NOT_A_RUN = "the task of something that is not a run (or a request's own words)"
_NO_GOAL = "a goal's try never reaches it"
_SHOWN_BELOW = "the column is read, then shown through shown_task below"

#: (file under src/iron_jarvis, function) -> why EACH of its raw reads of
#: ``.task`` never reaches the owner, one reason per read, in line order.
#: Both the place and the count are pinned (H-3 review 4): a new read inside
#: a listed function (an event, a notice or a phone line added to the agent
#: loop's ``_run_body``) is red until it goes through
#: ``goals.goal_list.shown_task`` or is listed with its own reason.
RAW_READS: dict[tuple[str, str], tuple[str, ...]] = {
    ("agents/decompose.py", "assemble"): (_MODEL,),
    ("agents/decompose.py", "execute_plan"): (_MODEL,),
    ("agents/decompose.py", "plan_task"): (_MODEL,),
    ("agents/decompose.py", "task_words"): (_MODEL,),
    ("agents/mission.py", "mission_view"): (_NO_GOAL + " (a mission's member rows)", _NO_GOAL + " (a mission's own root)"),
    ("agents/orchestrator.py", "_run_session_body"): (_MATCH,),
    ("agents/orchestrator.py", "continue_session"): (_MODEL + " (and a goal's try is refused first)",),
    ("agents/orchestrator.py", "rerun_session"): (_MODEL + " (and a goal's try is refused first)",),
    ("agents/runtime.py", "_person_words"): (_MODEL,),
    ("agents/runtime.py", "_project_context"): (_MODEL,),
    ("agents/runtime.py", "_run_body"): (
        _MODEL + " (the first message)",
        _MODEL + " (the tools armed for it)",
        _MODEL + " (whether to offer the tool script)",
        _MODEL + " (the message after a resume note)",
        _MODEL + " (the brain turn built for it)",
        _MODEL + " (memory recalled for it)",
    ),
    ("agents/runtime.py", "run_story"): (_MODEL,),
    # Next leaps 15-c: the run's From memory list measures ``shaped`` against
    # the REAL task words (an item's words that are not the task's); the task
    # itself is never shown.
    ("agents/runtime.py", "_keep_used"): (_MATCH + " (what memory gave beyond the task)",),
    ("agents/runtime.py", "_settle_used"): (_MATCH + " (what memory gave beyond the task)",),
    ("agents/runtime.py", "run_story_wall"): (_MATCH + " (the client wall)",),
    ("assignments/dispatcher.py", "_start"): (_NOT_A_RUN,),
    # Next leaps 35-c: the NAME of a recorded task in a program's window (a
    # request's own words and a run row's column), never an agent run's task.
    ("daemon/routes/desktop.py", "desktop_precheck"): (_NOT_A_RUN + " (a recorded task's name)",),
    ("desktop/replay.py", "_run_row"): (_NOT_A_RUN + " (a recorded task's name)",),
    # Next leaps 46-b review: an agent's QUEUED task (not a run) named on the
    # row of the task behind it, and in chat's answer to a held task.
    ("assignments/dispatcher.py", "_quoted_title"): (_NOT_A_RUN,),
    ("settings/records_build.py", "_agent_task_label"): (_NOT_A_RUN,),
    ("settings/records_build.py", "resolve_answer_task"): (_NOT_A_RUN + " (matched against the user's words)",),
    ("settings/records_build.py", "_agent_task_place"): (_NOT_A_RUN + " (an agents' queued task's words, for the client wall's named attribution; never shown)",),
    # Next leaps 23-c: the council asked in chat: its card's question (the
    # card's line; the new session's title and the start).
    ("settings/records_build.py", "spend_check"): (_NOT_A_RUN + " (a council card's question)",),
    ("settings/records_build.py", "execute"): (_NOT_A_RUN + " (a council card's question)",) * 2,
    ("assignments/store.py", "as_dict"): (_NOT_A_RUN,),
    # Next leaps 42-b: a queued task's words sent to another computer for
    # its own run there (the model's instructions; shown to no one here).
    ("assignments/pool.py", "task_words"): (_MODEL + " (a queued task sent to another computer)",),
    ("assignments/store.py", "retry"): (_NOT_A_RUN,),
    ("capability/store.py", "proposal_view"): (_NOT_A_RUN + " (the model's own words on its request)",),
    ("capability_search/understood.py", "_record"): (_NOT_A_RUN + " (the routing call's asyncio task)",),
    # Intent-first release 5: the chat step's asyncio task, and a door's
    # request body (the user's own words for the step; never shown).
    ("capability_search/task_step.py", "chat_step_list"): (_NOT_A_RUN + " (the chat step's asyncio task)",),
    ("capability_search/task_step.py", "door_words"): (_NOT_A_RUN + " (a door's request body, kept for the step)",),
    ("checks/second.py", "for_run"): (_MODEL,),
    ("coach/signals.py", "run_signals"): (
        _MATCH + " (finding a follow-up by its recap)",
        _MATCH + " (finding a follow-up by its recap)",
        # H-3 review 5: seen once the scan counts `.task.<method>`.
        _MATCH + " (the SQL match ``Session.task.contains(mark)``)",
    ),
    ("comm/inbound.py", "notify_interrupted"): (_NO_GOAL + " (comm: runs only)",),
    ("daemon/app.py", "_sentinel_view"): (_NOT_A_RUN,),
    ("daemon/chat_turn.py", "settle_route_for_join"): (_NOT_A_RUN,),
    ("daemon/durable_turns.py", "forget_thread"): (_NOT_A_RUN,),
    ("daemon/durable_turns.py", "shutdown"): (_NOT_A_RUN,) * 4,
    ("daemon/routes/agents.py", "run_remote_agent"): (_NOT_A_RUN,),
    ("daemon/routes/agents.py", "spawn_door"): (_NOT_A_RUN,),
    ("daemon/routes/assignments.py", "create_assignment"): (_NOT_A_RUN,),
    ("daemon/routes/autonomy.py", "create_sentinel"): (_NOT_A_RUN,),
    ("daemon/routes/build_attempts.py", "council_plan"): (_NOT_A_RUN,),
    ("daemon/routes/build_attempts.py", "council_start"): (_NOT_A_RUN,) * 2,
    ("daemon/routes/build_attempts.py", "maybe_start"): (
        _NOT_A_RUN + " (a council's task)",
        # H-3 review 5: seen once the scan counts `.task.<method>`.
        _NOT_A_RUN + " (``req.task.strip()``: the request's own words)",
    ),
    ("daemon/routes/build_attempts.py", "request_of"): (_NOT_A_RUN,),
    # Next leaps 23-c: the council asked from a Build › Code session: the
    # request's own words, then the shown card's question (prepared again,
    # started, and written to that session's log as the user asked it).
    ("daemon/routes/build_app_council.py", "code_council_plan"): (_NOT_A_RUN + " (the request's own words)",),
    ("daemon/routes/build_app_council.py", "code_council_start"): (_NOT_A_RUN + " (a council card's question)",) * 3,
    ("daemon/routes/ci_watch.py", "_say_when_free"): (_NOT_A_RUN,),
    ("daemon/routes/ci_watch.py", "_wait_turn"): (_NOT_A_RUN,),
    ("daemon/routes/ci_watch.py", "run_review"): (_NOT_A_RUN,),
    ("daemon/routes/computeruse.py", "computeruse_runs"): (_NOT_A_RUN,),
    ("daemon/routes/night.py", "settle_running"): (_NOT_A_RUN + " (TurnLog.task asyncio.Task)",),
    ("daemon/routes/sessions.py", "_open_session"): (_NOT_A_RUN,),
    ("daemon/routes/workflows.py", "create_template"): (_NOT_A_RUN,) * 2,
    ("daemon/routes/workflows.py", "update_template"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "_stopped"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "_track"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "cancel_all"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "live_ids"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "notes_after_yes"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "reply_stopped"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "running_for"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "stop"): (_NOT_A_RUN,),
    ("documents/recording_jobs.py", "stop_by_user"): (_NOT_A_RUN,),
    ("eval/autonomy.py", "read_metrics"): (_MATCH,),
    ("harness/ask_lead.py", "execute"): (_NOT_A_RUN,),
    ("harness/attempts.py", "_body"): (_NOT_A_RUN,),
    ("harness/attempts.py", "card_head"): (_NOT_A_RUN,),
    ("harness/coach.py", "before_done"): (_NOT_A_RUN,),
    ("harness/council.py", "review"): (_NOT_A_RUN,),
    ("harness/council.py", "run_review"): (_NOT_A_RUN,),
    ("harness/council.py", "run_tool"): (_NOT_A_RUN,) * 2,
    ("harness/team_talk.py", "due"): (_NOT_A_RUN,),
    ("harness_bench/runners.py", "_end_turn_now"): (_NOT_A_RUN,),
    ("harness_bench/runners.py", "_run_product"): (_NOT_A_RUN,) * 3,
    ("harness_bench/runners.py", "_time_limit"): (_NOT_A_RUN,),
    ("harness_bench/runners.py", "_turn_ended"): (_NOT_A_RUN,),
    ("hosted/carry_on.py", "_loop_for"): (_NOT_A_RUN,),
    # v1.800.0: Multi-tool team orchestration reads TeamRun.task (a Build team
    # prompt, not a Goal try's Session.task) across its 4 stage prompts.
    ("hosted/multi_team.py", "_orchestrate"): (_NOT_A_RUN + " (TeamRun.task, a Build multi-tool prompt)",) * 4,
    ("improve/night_review.py", "_skill_jobs"): (_NOT_A_RUN + " (a skill suggestion's own words)",),
    ("improve/results.py", "coach_outcomes"): (_MATCH,),
    ("learning/repeats.py", "_known"): (_NOT_A_RUN,),
    ("learning/repeats.py", "_run_ok"): (_NO_GOAL + " (repeats.asked_for)",),
    ("learning/repeats.py", "_run_unit"): (_NO_GOAL + " (repeats.asked_for)",),
    ("mcpserver/app_work.py", "_held"): (_MATCH + " (a privacy check reads all of it)",),
    ("mcpserver/server.py", "_artifact_allowed_and_text"): (_MATCH + " (client-wall privacy check reads it, never shown)",),
    ("motivation/notices.py", "mint"): (_NOT_A_RUN,),
    ("motivation/notices.py", "mint_watcher"): (_NOT_A_RUN,),
    ("projects/world.py", "_completed"): (_NOT_A_RUN,),
    ("projects/world.py", "_snapshot"): (_NOT_A_RUN,),
    ("sentinels/service.py", "_propose"): (_NOT_A_RUN,),
    ("sentinels/service.py", "report_to_chat"): (_NOT_A_RUN,),
    ("settings/records.py", "snap_sentinel"): (_NOT_A_RUN,),
    ("skills/learning.py", "_session_raw"): (_MATCH + " (a draft's check reads all of it)",),
    ("templates.py", "suggest_from_history"): (_MATCH + " (a follow-up's recap is skipped)",) * 3,
    ("tools/rehearsal_runs.py", "_subject_folders_and_text"): (
        _NOT_A_RUN + " (offer task read internally for Client Wall check, never shown)",
    ),
    ("workflows/checks.py", "_step_texts"): (_NOT_A_RUN,) * 2,
    ("workflows/engine.py", "_exec_step"): (_NOT_A_RUN,),
    ("workflows/engine.py", "_has_runnable_steps"): (_NOT_A_RUN,),
    ("workflows/engine.py", "_run_agent_step"): (_NOT_A_RUN,),
    ("workflows/engine.py", "_run_notify_step"): (_NOT_A_RUN,) * 2,
    ("workflows/engine.py", "_step_texts"): (_NOT_A_RUN,),
    ("workflows/engine.py", "step_to_dict"): (_NOT_A_RUN,),
    ("worklist/store.py", "board_for_root"): (_MATCH,),
    ("workmap/collect.py", "build"): (_SHOWN_BELOW,),
    ("workmap/recap.py", "_read_run"): (_SHOWN_BELOW,),
}


#: H-3 review 5: the attributes of an ``asyncio.Task`` held in a ``.task``
#: field (``self._x.task.done()``, ``job.task.cancel()``): the ONLY ones the
#: scan skips after ``.task``. Every other attribute after it is a read of
#: the task's words: ``row.task.strip()``, ``s.task.splitlines()[0]``,
#: ``s.task.replace(...)``, ``Session.task.contains(...)`` (a ``str`` has
#: none of these names, so nothing is skipped by mistake).
_ASYNCIO_TASK_ATTRS = frozenset({
    "done", "cancel", "cancelled", "result", "exception", "add_done_callback",
    "remove_done_callback", "get_name", "set_name", "get_coro", "cancelling", "uncancel",
})


def _reads_in(source: str) -> list[tuple[str, int]]:
    """Every read of a run's task in ``source`` that is not inside a
    ``shown_task`` call (a name in :data:`_SHOWN`), as (enclosing function,
    line). A read is ``<x>.task`` whatever follows it (a method, a slice, an
    f-string, a ``task=`` argument, a column in a query), except ``self.task``
    and an asyncio task's own attributes (:data:`_ASYNCIO_TASK_ATTRS`), and
    ``getattr(x, "task"[, default])``. NOT seen (written down, pinned by
    :func:`test_the_scan_sees_each_everyday_way_to_read_a_task`): a dict's
    ``["task"]`` or ``.get("task")``, a whole row dumped (``model_dump``), SQL
    written as text, ``getattr(x, name)`` with the name in a variable, and a
    value read earlier and passed on."""
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def _func(node: ast.AST) -> str:
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node.name
        return "<module>"

    def _shown(node: ast.AST) -> bool:
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                if name in _SHOWN:
                    return True
        return False

    out: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        read = False
        if isinstance(node, ast.Attribute) and node.attr == "task" and isinstance(node.ctx, ast.Load):
            if isinstance(node.value, ast.Name) and node.value.id == "self":
                continue
            up = parents.get(node)
            if isinstance(up, ast.Attribute) and up.attr in _ASYNCIO_TASK_ATTRS:
                continue
            read = True
        elif (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
            and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value == "task"
        ):
            read = True
        if read and not _shown(node):
            out.append((_func(node), node.lineno))
    return out


def _raw_task_reads() -> dict[tuple[str, str], list[int]]:
    """:func:`_reads_in` over every file of the package, by (file under
    ``src/iron_jarvis``, enclosing function), with the lines."""
    out: dict[tuple[str, str], list[int]] = {}
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        for fn, line in _reads_in(path.read_text(encoding="utf-8")):
            out.setdefault((rel, fn), []).append(line)
    return out


#: H-3 review 5: the everyday ways to write a display line from a run's
#: task, each ONE read the scan must count (``r.task.strip()[:100]`` is the
#: reviewer's mutant M2 in ``guide/tools.py``).
_SEEN_SHAPES = (
    "def f(r):\n    return r.task",
    "def f(r):\n    return r.task.strip()[:100]",
    "def f(s):\n    return s.task.splitlines()[0]",
    "def f(s):\n    return s.task.replace('\\n', ' ')",
    "def f(s):\n    return s.task.casefold()",
    "def f(r):\n    return (r.task or '').strip()",
    "def f(r):\n    return str(r.task)[:80]",
    "def f(r):\n    return getattr(r, 'task')",
    "def f(r):\n    return getattr(r, 'task', '').strip()",
    "def f(r):\n    return f'{r.task}'",
    "def f(r):\n    return f'Run: {r.task.strip()!r:>10}'",
    "def f(r):\n    return dict(task=r.task)",
    "def f(rows):\n    return [s.task for s in rows]",
    "def f(rows):\n    return {s.id: s.task[:40] for s in rows}",
    "async def f(r):\n    return r.task.strip()",
    "def f(db):\n    return db.exec(select(Session.id, Session.task)).all()",
    "def f(db, m):\n    return db.exec(select(Session).where(Session.task.contains(m))).all()",
    "f = lambda r: r.task.title()",
)
#: Never a run's words, or already the owner's: no read.
_NOT_READS = (
    "def f(self):\n    return self.task",
    "def f(job):\n    job.task.cancel()",
    "def f(job):\n    return job.task.done()",
    "def f(job, cb):\n    job.task.add_done_callback(cb)",
    "def f(job):\n    return job.task.result()",
    "def f(r):\n    return shown_task_of(r)",
    "def f(r):\n    return shown_task(r.task, r.origin)",
    "def f(r):\n    return shown_task(r.task.strip(), r.origin)[:100]",
    "def f(r):\n    return display_objective(r.task, r.origin)",
)
#: NOT COVERED by the scan (the module docstring and the H-3 rules entry say
#: so in these words): a dict's ``["task"]`` / ``.get("task")``, a row
#: dumped whole, SQL as text, a name held in a variable. A dict made from a
#: ``.task`` read is seen where that read is made (``_session_view`` and every
#: event already carry the goal's words); one made in these ways is not.
_NOT_COVERED = (
    "def f(row):\n    return row['task'].strip()",
    "def f(row):\n    return row.get('task') or ''",
    "def f(r):\n    return r.model_dump()",
    "def f(db):\n    return db.exec(text('SELECT task FROM session')).all()",
    "def f(r, name):\n    return getattr(r, name)",
)


def test_the_scan_sees_each_everyday_way_to_read_a_task():
    """H-3 review 5 (mutant M2: ``r.task.strip()[:100]`` left the tripwire
    green): the scan counts a ``.task`` read whatever method follows it,
    except an asyncio task's own; and what it does NOT see is pinned too, so
    the docstring and the rules entry claim exactly what it does."""
    for shape in _SEEN_SHAPES:
        assert len(_reads_in(shape)) == 1, (shape, _reads_in(shape))
    for shape in _NOT_READS + _NOT_COVERED:
        assert _reads_in(shape) == [], (shape, _reads_in(shape))


def test_every_place_that_reads_a_runs_task_shows_it_in_the_owners_words():
    found = _raw_task_reads()
    new = {k: v for k, v in found.items() if k not in RAW_READS}
    assert not new, (
        "A new place reads a run's task without goals.goal_list.shown_task: "
        + "; ".join(f"{f}:{lines} in {fn}()" for (f, fn), lines in sorted(new.items()))
        + ". If it reaches the owner (a page, a card, a hover, the phone, a report, a chat "
        "answer, memory), pass it through shown_task(task, origin) / shown_task_of(row), so a "
        "goal's try reads in its goal's own words. If it never does, add it to RAW_READS with why."
    )
    # H-3 review 4: the COUNT too, so a new read inside a listed function is
    # not absorbed by that function's reasons (runtime._run_body publishes
    # the agent.started event a few lines above its six model-facing reads).
    recount = {
        k: (len(found[k]), len(RAW_READS[k]), sorted(found[k]))
        for k in found
        if k in RAW_READS and len(found[k]) != len(RAW_READS[k])
    }
    assert not recount, (
        "A listed place now reads a run's task raw a different number of times than RAW_READS "
        "gives reasons for, as (found, listed, lines): "
        + "; ".join(f"{f} {fn}(): {v}" for (f, fn), v in sorted(recount.items()))
        + ". A new read is a new place: if it reaches the owner (an event, a notice, the phone, a "
        "page, a report), pass it through shown_task(task, origin) / shown_task_of(row); if it "
        "never does, add its own reason to that entry. A read taken out: take its reason off."
    )
    gone = sorted(k for k in RAW_READS if k not in found)
    assert not gone, f"These no longer read a run's task raw; take them off RAW_READS: {gone}"


def test_the_one_renderer_and_the_restart_list_go_through_shown_task():
    """The places 08-b's review named, by their code: the one session-row
    renderer, the display objective (the bell's restart card), the bell's
    asks and the export read the task through shown_task."""
    found = _raw_task_reads()
    for place in (
        ("daemon/app.py", "_session_view"),
        ("agents/mission.py", "display_objective"),
        ("daemon/routes/sessions.py", "interrupted_sessions"),
        ("daemon/routes/sessions.py", "export_session"),
        ("daemon/routes/chat.py", "_places"),
        ("agents/outcome.py", "session_result"),
        ("agents/orchestrator.py", "spawn_managed"),
        ("agents/orchestrator.py", "_wait_for_slot"),
        ("agents/orchestrator.py", "_post_run_learning"),
        ("reflex/commands.py", "_cmd_sessions"),
        # H-3 round 6: the client wall reads a goal's try by its goal's own
        # words (tests/test_h3_goal_try_client_wall.py is the behaviour).
        ("agents/runtime.py", "_own_client_wall"),
    ):
        assert place not in found, place
