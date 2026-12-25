"""Build's IJ harness sessions (v1.367.0, plan Phase 4) — the session backend.

An IJ harness session IS a chat thread with ``surface = "build"``
(``harness/sessions``), so it inherits durable named turns
(``daemon/durable_turns``: rejoin with ``GET /chat/turns/{id}/stream``, Stop
with ``POST /chat/turns/{id}/stop``, steer with ``POST /chat/turns/{id}/steer``),
the queue (``PUT /chat/threads/{id}/queue``), per-thread usage
(``GET /chat/threads/{id}/usage``), the archive rules and the approval cards.
What these routes add:

* ``GET /build/sessions`` — every session grouped by its folder
  (``{folders: [{path, name, is_project, project_id, sessions: [...]}]}``,
  newest first; ``?archived=1`` includes archived ones);
* ``POST /build/sessions {folder, title?}`` — a new session in a folder that
  passes ``fs_policy.root_problem`` (refused in words otherwise);
* ``GET`` / ``PATCH`` / ``DELETE /build/sessions/{id}``, archive / unarchive;
* ``POST /build/folders/rename {path, name}`` — a DISPLAY name (a project
  root's name IS the project's name; the folder on disk is never renamed);
* ``POST /build/sessions/{id}/turn {text, turn_id?}`` — ONE build turn: the
  stream lane in HARNESS mode (the model family's dialect), the session's
  folder as its workspace, ``build_round_budget`` rounds (v1.384.0: no limit
  by default — the 1,000-step safety stop; a number the user set otherwise),
  never stopped for being unwatched, never handed
  to an agent run (it ends in the conversation), every tool call under the
  session's OWN ``build:<id>`` (never "chat"), the session's mode (plan:
  read-only tools + ``exit_plan_mode``) and ``ask_user`` (the screen draws
  the question). The turn is NAMED and DAEMON-OWNED (``TurnLogs``): leaving
  Build, a reload or a closed window does not stop it; Stop does. The daemon
  writes the question when the turn starts and the reply when it ends — the
  screen never saves a session's transcript. v1.373.0: the box's "/" and "@"
  ride it as ``skill`` / ``folder_skill`` (a playbook for this message) and
  ``files`` (files picked in the session's folder, checked to be inside it);
* ``GET /build/sessions/{id}/skills`` (v1.373.0) — the folder's own harness
  skills, for the "/" menu;
* ``GET /build/sessions/{id}/commands`` (v1.379.0) — Claude Code's own custom
  "/" commands for the session (``harness/claude_commands``: personal,
  project and enabled plugins' command files, and a plugin's skills under
  Claude Code's ``<plugin>:<skill>`` names) — names, descriptions and
  argument hints, never a command's text. A turn's ``command`` runs one: its
  text is expanded the way Claude Code does it and sent as the message,
  without running anything it names;
* v1.379.0: a session may start with NO folder (``POST /build/sessions``
  without ``folder``): it works in its OWN folder under the chat files folder
  (``config.chat_files_dir``), made when its first turn starts and removed
  when it is archived or deleted while still empty;
* ``POST /build/sessions/{id}/answer {ask_id, answer | skip}`` — the user's
  answer to an ``ask_user`` question of THIS session's running turn.

Every database touch is off the event loop (sync ``def`` routes run in the
threadpool; async ones hop with ``asyncio.to_thread``).
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import functools
import json
import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core.failures import plain_failure
from .. import durable_turns as _durable
from ..chat_stream import stream_chat_turn
from ..schemas import ChatArchiveBody, ChatBody, ChatMessageBody
from ...core import auto_approve as _auto_approve
from ...core.ids import utcnow
from ...core.turns import STOP_BY_YOU, TURNS
from ...harness import night as _night_rules
from ...harness import session_grants as _session_grants
from ...harness import sessions as S

log = logging.getLogger(__name__)

#: A caller-chosen turn id: letters, digits, "-" / "_" / ".", at most 80.
_TURN_ID_RX = re.compile(r"^[A-Za-z0-9_.\-]{1,80}$")
#: A session's message, at most (a prompt is not a document upload).
MAX_TURN_CHARS = 200_000
#: An answer to ``ask_user``, at most (as JSON).
MAX_ANSWER_CHARS = 20_000
#: The thinking a reply line keeps (the chat page's THINKING_CAP).
THINKING_CAP = 20_000
#: Steps a reply line records WITH their detail, at most.
MAX_STEPS = 60
#: v1.384.0 review: steps a reply line COUNTS, at most. A reply with no step
#: limit (the default) often takes more than ``MAX_STEPS``, and a line that
#: kept only the first 60 made its work line under-report ("read 54 files"
#: for 70). Past ``MAX_STEPS`` a step is kept COMPACT — its name, outcome,
#: time and target, never its detail (a few dozen bytes) — up to this many:
#: two calls a round at the safety stop (``harness.mode.BUILD_SAFETY_ROUNDS``).
MAX_COUNTED_STEPS = 2000

RUNNING_SENTENCE = (
    "This session is still answering. Steer it, queue your message, or stop it first."
)
ARCHIVED_SENTENCE = "This session is archived. Bring it back before you continue it."
#: v1.398.0 (night shift N1): a coding turn Iron Jarvis would start BY ITSELF
#: (a night task, Resume when ready, a reply carried on after a restart)
#: while Emergency stop is on.
UNATTENDED_REFUSAL = (
    "Emergency stop is on, so coding work that starts on its own (night tasks, Resume when ready, "
    "a reply carried on after a restart, a fix of a pull request's failing checks, settling a clash) cannot "
    "start. "
    "Turn it off on the Autonomy page to let it run again."
)
#: v1.381.0 review: a project's or a plugin's command whose shell lines could
#: not be kept on the session is not started — its carry-on (and every later
#: turn's match) reads ONLY that record, so a turn that ran without it would
#: hand the carry-on every command with no card.
COMMAND_RECORD_SENTENCE = (
    "Iron Jarvis could not keep this command's shell lines on the session, so it did not start "
    "/{name}. Nothing ran. Try again."
)

#: Sessions whose turn is being started right now (between the "nothing is
#: running" check and ``TurnLogs.start``) — on the loop thread only, so two
#: messages sent at once cannot both start a turn.
_STARTING: set[str] = set()
#: v1.374.0 (part 2, Phase 3): sessions whose older turns are being
#: summarized right now (Compact). They are in ``_STARTING`` too (no turn,
#: rewind or resumed wait starts meanwhile); this set only lets a refusal say
#: so in its own words. On the loop thread only.
_COMPACTING: set[str] = set()
#: Third plan G19 (RB8, NA8): sessions being DELETED right now. They are in
#: ``_STARTING`` too for the whole delete (no reply, carry-on, night task,
#: rewind or attempts starts meanwhile); this set only lets a refusal say so
#: in its own words. On the loop thread only.
_DELETING: set[str] = set()

DELETING_SENTENCE = "This session is being deleted, so nothing new starts in it."

COMPACTING_SENTENCE = (
    "This session is summarizing its earlier turns. Send your message when that finishes."
)
#: Harness gaps review: the press is "Summarize" (fix 4); this refusal was
#: still worded for the old "Compact".
COMPACT_RUNNING = "This session is still answering. Wait for the reply, or stop it, before you summarize it."

#: v1.374.0: a turn that ran longer than this, and ended, is said by the bell
#: (and by the desktop app from the tray) — ``build.turn_finished``.
FINISH_NOTICE_AFTER_S = 60.0

#: AN APPROVED PLAN RUNS (v1.402.0, "approve once, then off to the races").
#: Allow on a Build session's plan door used to switch the session to act
#: mode and then WAIT for the user's next message — the user approved the
#: plan and had to type "go". Now, when the plan turn ends cleanly, the daemon
#: itself starts the act turn (:func:`run_approved_plan`) with this hidden
#: question (saved ``continuation: true``, like the account-limit resume — the
#: screen hides it; the model reads it as the user's).
PLAN_RUN_TEXT = (
    "Your plan above is approved. Carry it out now, step by step: make the changes, "
    "check them as you go, and end with a short summary of what you changed and how "
    "you checked it."
)
#: v1.402.0 review: the act turn of a plan whose turn went to LOW TRUST (it
#: read something flagged — a page or file that tried to give it orders)
#: starts at low trust too, with this reason. The flagged words reached the
#: plan the model wrote and its last lines, which the act turn reads as the
#: conversation; started at full trust by Iron Jarvis itself it had its
#: commands back with nobody reading in between (the night shift's rule,
#: ``harness/night.LOW_TRUST_CARRIED``: a turn Iron Jarvis starts after a
#: lowered one stays low). The user's own next message runs as before.
PLAN_RUN_LOW_TRUST = (
    "the planning reply read something flagged earlier, so the plan is carried out at low trust"
)
#: v1.422.0 review (B1): why "Continue from where it stopped" carries on at
#: LOW trust — the failed reply it continues had gone low, and its kept rounds
#: (which the continue sends again) hold what lowered it.
CONTINUE_LOW_TRUST = (
    "the reply it continues read something flagged before it stopped, so it carries on at low trust"
)
#: v1.422.0 review: why the restart's carry-on (v1.391.0) runs at LOW trust —
#: the reply a restart cut off had gone low, and its kept rounds hold what
#: lowered it.
RESTART_LOW_TRUST = (
    "the reply it carries on read something flagged before Iron Jarvis restarted,"
    " so it carries on at low trust"
)
#: thread id -> {"from": the plan turn's id, "taken": bool, "low_trust": the
#: reason when the plan turn ended at low trust, else ""} — an approved plan
#: whose act turn is due (set when the plan turn's clean ``done`` goes out,
#: BEFORE the screen sees it, so the screen's re-read knows to wait for it),
#: then TAKEN by the one :func:`run_approved_plan` that starts it (exactly
#: once per approval) and removed once that start returned. On the loop
#: thread only; holds no client and no live service (the v1.367.0 test-
#: isolation rule). A daemon restart forgets it: the session is in act mode
#: with its plan kept, and the user's next message carries it out.
_PLAN_RUNS: dict[str, dict[str, Any]] = {}
#: The plan-run tasks in flight (a reference keeps a task from being
#: collected while it runs).
_PLAN_TASKS: set[Any] = set()


class BuildSessionCreate(BaseModel):
    #: v1.379.0: "" (or omitted) = a session with NO folder — it works in its
    #: own folder under the chat files folder, made with its first turn.
    folder: str = Field(default="", max_length=1000)
    title: str = Field(default="", max_length=400)
    provider: str = ""
    model: str = ""
    reasoning: str = ""
    approval_mode: str = ""
    mode: str = ""
    #: v1.368.0: the Iron-Proxy account to run on; "" = the vendor's Default.
    account: str = Field(default="", max_length=200)
    #: v1.375.0 (part 2, Phase 4): work on a NEW BRANCH in its own worktree
    #: beside the repository (``harness/branches``). True = a branch, or a
    #: refusal in words when the folder cannot have one; False = work in the
    #: folder directly (exactly the old behaviour); None (omitted, an older
    #: screen or an API caller) = a branch when the folder can have one, else
    #: the folder directly.
    branch: bool | None = None
    #: v1.403.0 (the coding-session team, ``harness/team``): ``{workers:
    #: [1..2 member names], reviewer: name | ""}``; null or no workers = a
    #: solo session. OMITTED = the folder's saved team
    #: (``BuildFolderRecord.team_json``), when it has one.
    team: dict[str, Any] | None = None
    #: v1.412.0 review: carried AT CREATE when Chat › Code's "Choose…" moves
    #: an empty session to a folder — Local only (true = on; false/omitted =
    #: off) and the reply cap (checked exactly as the PATCH checks it). A
    #: separate PATCH after the create could fail silently and drop Local
    #: only; now a carry that cannot be kept refuses the whole create.
    local_only: bool | None = None
    cap: dict[str, Any] | None = None
    #: 29-b (R4.33): the start box's "Sealed room" switch — the session starts
    #: on its OWN copy of the folder (a branch) with its sealed room on
    #: (``harness/sealed_session``). Refused in words, nothing made, when the
    #: room is not available here or the folder's room is not set up.
    sealed: bool | None = None
    #: Idea 39 (39-b): "Start a coding session here" in a chat — the chat it
    #: was pressed in (kept in the session's setup as ``chat_thread_id``; its
    #: live card is written there and the first reply comes home there), the
    #: user's own request as the session's first message (the turn starts
    #: with it at once), and the chat turn whose request it is (one session
    #: per request).
    chat_thread_id: str = Field(default="", max_length=200)
    first_message: str = Field(default="", max_length=200_000)
    request_turn: str = Field(default="", max_length=200)


#: v1.412.0 review: ``DELETE /build/sessions/{id}?only_if_empty=1`` refused —
#: the session holds a message, a waiting message, or a reply (the move of an
#: empty session to a folder never deletes one the user already used).
NOT_EMPTY_SENTENCE = (
    "This session already has a message in it, so it was kept."
)
#: v1.510.0 (second review S8): a delete stops the session's programs (dev
#: server, background programs, its browser) BEFORE the step that can refuse —
#: the folder must be free to move — so a refusal says they were stopped.
PROGRAMS_STOPPED = "Any programs it had running were stopped."


class BuildFolderTeam(BaseModel):
    """``PUT /build/folders/team`` (v1.403.0): the team a NEW session in
    ``folder`` starts with; null clears it."""

    folder: str = Field(min_length=1, max_length=1000)
    team: dict[str, Any] | None = None


class BuildSessionPatch(BaseModel):
    """PARTIAL: an omitted field keeps its value; ``""`` clears a model pick.
    ``account`` (v1.368.0): another account ("" or null = none: this PC's own
    login, exactly Phase 4); it may move the session to that account's vendor
    and model, and it cancels a "Resume when ready" wait."""

    title: str | None = Field(default=None, max_length=400)
    provider: str | None = None
    model: str | None = None
    reasoning: str | None = None
    approval_mode: str | None = None
    mode: str | None = None
    local_only: bool | None = None
    account: str | None = Field(default=None, max_length=200)
    #: v1.392.0 (the long-jobs plan's Phase 3, decision 8): the session's
    #: OPTIONAL cap on a reply — ``{"minutes": n}`` and/or ``{"usd": x}``;
    #: ``null`` removes it (no cap: the default). Checked by
    #: ``harness/reply_cap.clean`` (a cap with nothing valid is a 400).
    cap: dict[str, Any] | None = None
    #: v1.403.0 (the coding-session team): ``{workers, reviewer}``; null (or
    #: no workers) = solo. Checked by ``harness/team.validate`` (a 400 in one
    #: sentence). Partial like every field: omitted = keep. It applies from
    #: the NEXT reply (a running one keeps its own).
    team: dict[str, Any] | None = None


#: v1.392.0: a cap the PATCH could not keep, in words.
CAP_REFUSED = (
    "A limit is a whole number of minutes (1 to 10,080) and/or an amount in dollars (0.01 to 10,000)."
)


class BuildAccountChoice(BaseModel):
    """``POST /build/sessions/{id}/account`` (v1.368.0, "Choose account")."""

    model_config = {"populate_by_name": True}

    account: str = Field(min_length=1, max_length=200)
    #: Continue the cut-off work at once, as a new build turn.
    continue_: bool = Field(default=False, alias="continue")
    #: A model of that account's vendor ("" = keep / the vendor's default).
    model: str = Field(default="", max_length=200)
    #: v1.427.4: with ``continue``, an account Iron-Proxy marked as at its
    #: limit is tried anyway — its mark is cleared first (the user knows it has
    #: usage left; the mark can be Iron Jarvis's own guess). Never one that
    #: must sign in again, is turned off, or is the session's own account.
    force: bool = False
    #: v1.434.0 (Wave 2, F review): with ``continue``, the app window's
    #: device id — the person's press on the limit card starts the carried-on
    #: turn, so a per-device setting it changes lands on THAT screen (the same
    #: field as ``BuildTurnBody.device_id``). Absent: none, as before.
    device_id: str | None = None


class BuildFolderRename(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    name: str = Field(max_length=400)


class TryOnPick(BaseModel):
    """v1.397.0: one model the box's "Try on…" control picked (a row of the
    model menu, by its exact provider and model)."""

    provider: str = Field(min_length=1, max_length=120)
    model: str = Field(default="", max_length=300)


class BuildTurnBody(BaseModel):
    text: str = ""
    turn_id: str = ""
    attachments: list[str] = Field(default_factory=list, max_length=20)
    #: v1.371.0: the address the session's Browser pane shows. Only a page on
    #: this PC or the user's network is kept (harness/preview); the agent may
    #: look at that dev server without asking (page_screenshot).
    #: Not length-checked here: an address too long to be a page is simply
    #: dropped by ``harness.preview.local_address`` (a 422 would have failed
    #: the whole message over the pane's address).
    preview_url: str = ""
    #: v1.373.0 (part 2, Phase 2): a skill picked with "/" in the box, loaded
    #: for this turn as the chat's "/skill" playbook (``ChatBody.skill``). An
    #: unknown one is refused (404, the chat's words) before any model call.
    skill: str = Field(default="", max_length=200)
    #: v1.373.0: files picked with "@" from the SESSION's folder. Each must be
    #: a file inside that folder (``harness/sessions.folder_files``: links and
    #: ".." resolved first), and with the uploads no more than one turn reads
    #: (``chat_turn._MAX_ATTACHMENTS``), or the message is refused in words;
    #: the turn reads them the way it reads an attachment.
    files: list[str] = Field(default_factory=list, max_length=20)
    #: v1.373.0: a skill of the session FOLDER's own harness layer
    #: (``.ironjarvis/harness/skills/<name>``), picked with "/" — read through
    #: the layer's validator and scanned (``harness/picked_skill``). One skill
    #: per message: ``skill`` or this, not both.
    folder_skill: str = Field(default="", max_length=64)
    #: v1.379.0: one of Claude Code's own custom commands, typed
    #: ``/<command> <words>`` (``harness/claude_commands``). ``text`` holds
    #: the words after the name — its ARGUMENTS. Not with a skill.
    command: str = Field(default="", max_length=200)
    #: v1.384.0: tag every frame of the answer with its RESUME POSITION
    #: (``durable_turns``: ``id: <i>:<c>``, ``resume`` / ``caught_up``), so
    #: the page can come back to this reply with
    #: ``GET /chat/turns/{id}/stream?after=<i>:<c>`` and be sent only what it
    #: missed. False (an API caller): the frames exactly as before.
    ids: bool = False
    #: v1.397.0 (``harness/attempts``): the box's "Try on…" control — try
    #: this message's work on these models, each on its own branch (at most
    #: three; more is refused in words, not a 422). Empty: the words decide
    #: ("try this with A, B and C"), and an ordinary message is unchanged.
    try_on: list[TryOnPick] = Field(default_factory=list, max_length=10)
    #: v1.422.0 (Wave 2 "Never lose work", B1): "Continue from where it
    #: stopped" — the turn id of the session's reply that ENDED ON AN ERROR
    #: and kept its rounds (its line says ``canContinue``). The turn carries
    #: that reply on from them (``text`` and what rides it are not read: the
    #: daemon writes the hidden continue question). 409 in words when its
    #: rounds are no longer kept.
    continue_turn: str = Field(default="", max_length=80)
    #: v1.434.0 (Wave 2, F): the app window's device id (``lib/device``,
    #: localStorage ``ij_device_id``) — the same field, typed the same way, as
    #: ``ChatBody.device_id`` — so a per-device setting changed from a coding
    #: session (read aloud, the theme, approvals in chat) lands on the screen
    #: that asked. It rides the turn's ``ChatBody`` (:func:`start_build_turn`),
    #: which is where both chat lanes read it into the tool context. Absent
    #: (an older dashboard, an API caller): exactly as before — the settings
    #: tool says the setting is per device.
    device_id: str | None = None
    #: v1.449.0 (Wave B, G-N item 8): "Send to <model> once" on a Local only
    #: coding session's refusal — the ONE cloud provider the user said yes to
    #: for THIS message (``ChatBody.allow_cloud_once``, the chat page's field:
    #: honoured only when it names the turn's chosen provider, never
    #: remembered). "" = nothing allowed, exactly as before.
    allow_cloud_once: str = Field(default="", max_length=80)
    #: v1.544.0: comments on changed code that ride this message
    #: (``harness/code_comments``): ``[{path, side, start, end, quote, words}]``.
    #: (More than twenty is refused in words by ``code_comments.clean``, not by
    #: the request model: a bare 422 says nothing a person can act on.)
    comments: list[dict[str, Any]] = Field(default_factory=list, max_length=200)


#: v1.422.0 (B1): the 409 when "Continue from where it stopped" finds nothing
#: left to continue from.
CONTINUE_GONE = (
    "This reply can no longer be continued from where it stopped: its saved progress is gone "
    "(something newer was sent, or it is more than a week old). Press Retry to ask again."
)

#: Third plan G19 (RB1, decision G9): why the start-up pass does not carry a
#: reply on — the user pressed Stop on it (``durable_turns.stop_asked``).
STOPPED_REFUSAL = "you stopped it"
#: Fourth plan G27 (CS6/DT4): that reason by WHO stopped it (the record's
#: ``stop_author``, ``durable_turns.stop_fact``; "" = not recorded). Whoever
#: stopped it, it is never carried on by itself (decision G9).
STOPPED_REFUSALS: dict[str, str] = {
    "you": STOPPED_REFUSAL,
    "time_limit": "Iron Jarvis stopped it at its time limit",
    "emergency": "Emergency stop stopped it",
    "": "it was stopped before it finished",
}
#: ...the model's note at the end of such a reply's kept conversation when the
#: user pressed "Continue from where it stopped" (never "an error", never "a
#: restart": the user stopped it and now asks for it to go on).
_STOPPED_RESUME_REST = (
    " Your work so far is"
    " above, exactly as it was. A tool call that was cut off says so in its result: a call that only"
    " reads is safe to run again; for anything else, check whether it took effect before doing it"
    " again. Carry on with the reply from where you stopped, and do not repeat work that is already"
    " done.]"
)
STOPPED_RESUME_NOTE = (
    "[The user stopped your reply here, and has now asked you to continue it." + _STOPPED_RESUME_REST
)
#: Fourth plan G27 (CS6/DT4): that note by who stopped the reply — the
#: user's own Stop keeps :data:`STOPPED_RESUME_NOTE` byte for byte.
STOPPED_RESUME_NOTES: dict[str, str] = {
    "you": STOPPED_RESUME_NOTE,
    "time_limit": (
        "[Iron Jarvis stopped your reply here because it reached its time limit, and the user has"
        " now asked you to continue it." + _STOPPED_RESUME_REST
    ),
    "emergency": (
        "[Your reply was stopped here by Emergency stop, and the user has now asked you to continue"
        " it." + _STOPPED_RESUME_REST
    ),
    "": (
        "[Your reply was stopped here before it finished, and the user has now asked you to"
        " continue it." + _STOPPED_RESUME_REST
    ),
}
#: ...and that continue turn's hidden question line (the user's own Stop),
STOPPED_RESUME_QUESTION = "Continue the reply I stopped, from where it stopped."
#: ...or a stop the user did not make (fourth plan G27: never "I stopped").
STOPPED_RESUME_QUESTION_OTHER = "Continue the stopped reply, from where it stopped."


class BuildStopStepBody(BaseModel):
    """``POST /build/sessions/{id}/stop-step`` (v1.392.0): the running tool
    call to stop (its call id, from the ``stall`` notice) and, optionally,
    the reply it belongs to ("" = the session's running reply)."""

    step_id: str = Field(min_length=1, max_length=200)
    turn_id: str = Field(default="", max_length=80)
    #: Also stop the REPLY (the stall line's "Stop" while a step hangs): the
    #: reply is stopped first, then the step, so the reply ends at once
    #: instead of waiting out a step that makes no progress.
    reply: bool = False


#: v1.392.0: the stop-step route's 404, in words.
STEP_GONE = "That step is no longer running."


class BuildCompactBody(BaseModel):
    """``POST /build/sessions/{id}/compact`` (v1.379.0 review): Claude Code's
    ``/compact [instructions]`` — what the summary should keep in view, in
    the user's own words ("" = none, exactly the v1.374.0 summary)."""

    focus: str = Field(default="", max_length=2000)


class BuildRewindBody(BaseModel):
    """``POST /build/sessions/{id}/rewind`` (v1.370.0): rewind TO before the
    turn ``to`` (that turn and every later one)."""

    to: str = Field(min_length=1, max_length=80)


class BuildBranchBody(BaseModel):
    """``POST /build/sessions/{id}/branch`` (v1.377.0, part 2 Phase 6):
    start a NEW session from one of this session's messages — ``at`` =
    ``"reply"``: the conversation up to and including turn ``turn_id``'s
    reply; ``"question"``: the conversation before that turn's question
    (whose words and files go into the new session's box)."""

    turn_id: str = Field(min_length=1, max_length=80)
    at: str = Field(default="reply", max_length=20)


def skill_source(question: Any) -> str:
    """v1.377.0 review: where a saved question's "/" skill came from —
    ``folder`` (the folder's own harness skills) or ``yours`` — or "" (none,
    or an older line that did not say; the screen then restores nothing)."""
    src = question.get("skillSource") if isinstance(question, dict) else None
    return src if src in ("folder", "yours") else ""


class BuildAnswerBody(BaseModel):
    ask_id: str = Field(min_length=1, max_length=80)
    answer: Any = None
    skip: bool = False


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _setup_of(row: Any) -> dict[str, Any]:
    """The session's saved setup, FAIL CLOSED (H-18): the one reader
    ``harness/sessions._setup`` (a setup that cannot be read is Local only)."""
    return S._setup(row)  # noqa: SLF001


def _running_turn(d: Any, thread_id: str) -> str:
    """The id of this session's running daemon-owned turn, or "" (a turn the
    registry says is running without a log — a caller of the lane that is not
    this route — answers "running")."""
    from .chat import _turn_logs

    for lg in _turn_logs(d).running():
        if lg.thread_id == thread_id:
            return lg.turn_id
    state = TURNS.thread_states().get(thread_id) or {}
    return "running" if state.get("running") else ""


# --------------------------------------------------------------------------- #
# Third plan G20 (RB3, decision G14): a level changed while a reply runs
# --------------------------------------------------------------------------- #
#: The permission levels from the loosest to the strictest (``VOCABULARY.md``:
#: Don't ask, Auto, Accept edits, Ask before commands — the default, "" —,
#: Ask before every action). Plan is stricter than all of them for changes.
LEVEL_ORDER: tuple[str, ...] = ("yolo", "auto", "accept_edits", "approve_for_me", "always_ask")
#: ``PATCH``'s ``applies`` while a reply runs: the change reaches that reply
#: from its next step, or only the user's next message.
APPLIES_NOW = "now"
APPLIES_NEXT_REPLY = "next_reply"
#: What a running reply's call is answered when Plan was switched on after it
#: started (the registry's refusal reason: the model reads it, the ledger keeps
#: it). Reading goes on; nothing changes until the user approves a plan.
PLAN_NOW_REFUSAL = (
    "The user switched this session to Plan while you were working, so nothing may change now and this "
    "call was not run. You can still read; finish by setting out your plan in words, and the changes "
    "wait until the user approves it."
)


def plan_now_allows(name: Any) -> bool:
    """May a reply that had Plan switched on while it ran still make this
    (real) tool call? Only what a reply started in Plan is given
    (``harness/mode.PLAN_MODE_TOOLS``: tools that change nothing on this PC)
    and the question tool. Pure."""
    from ...harness.mode import ASK_USER_TOOL, PLAN_MODE_TOOLS

    return str(name or "") in PLAN_MODE_TOOLS or name == ASK_USER_TOOL


def level_rank(mode: Any) -> int:
    """How strict a stored level is (:data:`LEVEL_ORDER`); an unknown or blank
    level is the default, Ask before commands. Pure."""
    from ..chat_turn import normalize_approval_mode

    return LEVEL_ORDER.index(normalize_approval_mode(mode))


def level_applies(before: "dict[str, Any]", after: "dict[str, Any]") -> str:
    """Third plan G20 (RB3, decision G14): when a change of a session's level
    or Plan reaches a reply that is RUNNING — :data:`APPLIES_NOW` (stricter:
    from its next step), :data:`APPLIES_NEXT_REPLY` (looser: from the user's
    next message), or "" (neither changed). Plan switched on is the strictest
    change there is; leaving Plan lets a reply change things, so it is looser
    whatever level it goes to. Pure (two setups)."""
    plan_before = before.get("mode") == S.MODE_PLAN
    plan_after = after.get("mode") == S.MODE_PLAN
    if plan_after and not plan_before:
        return APPLIES_NOW
    if plan_before and not plan_after:
        return APPLIES_NEXT_REPLY
    old, new = level_rank(before.get("approval_mode")), level_rank(after.get("approval_mode"))
    if new > old:
        return APPLIES_NOW
    if new < old:
        return APPLIES_NEXT_REPLY
    return ""


@dataclass
class LevelWatch:
    """Third plan G20 (RB3): what a coding session's reply needs to see a
    level or Plan the user set WHILE it runs — the session, and its stored
    level and Plan as they were when the reply started (a level the reply
    runs with for its own reasons, the night's or an unattended start's, is
    never "changed" by the user). Armed for the reply's driver task like the
    pin (:func:`start_build_turn`); read by the stream lane before each round
    of tool calls."""

    engine: Any
    thread_id: str
    level: str
    plan: bool

    def read(self) -> "tuple[str, bool] | None":
        """The session's stored ``(level, plan)`` now; None when unreadable.
        BLOCKING (one row read): call it off the loop. Never raises."""
        try:
            row = S.get_row(self.engine, self.thread_id)
        except Exception:  # noqa: BLE001 — unread: the reply keeps its level
            log.warning("reading the level of session %s failed", self.thread_id, exc_info=True)
            return None
        if row is None:
            return None
        setup = _setup_of(row)
        from ...harness.council_hosts import HOST_KEY, level_now

        if setup.get(HOST_KEY):
            # Next leaps 23-c (review 2): a council HOST's level is its Build ›
            # Code session's mode NOW (nothing changes the host's own).
            return level_now(self.engine, setup)
        return str(setup.get("approval_mode") or ""), setup.get("mode") == S.MODE_PLAN

    def tighten(self, running: str, plan: bool, now: "tuple[str, bool] | None") -> "tuple[str, bool]":
        """The level and Plan the running reply takes for its next step: a
        level the user set since it started that is STRICTER than the one it
        runs with, and Plan once switched on — never anything looser (decision
        G14: that waits for the next message). Pure."""
        if now is None:
            return running, plan
        level, plan_now = now
        from ..chat_turn import normalize_approval_mode

        if normalize_approval_mode(level) != normalize_approval_mode(self.level) \
                and level_rank(level) > level_rank(running):
            running = normalize_approval_mode(level)
        if plan_now and not self.plan:
            plan = True
        return running, plan


_LEVEL_WATCH: "contextvars.ContextVar[LevelWatch | None]" = contextvars.ContextVar(
    "ij_build_level_watch", default=None,
)


def arm_level_watch(watch: "LevelWatch | None") -> "contextvars.Token[LevelWatch | None]":
    """Arm ``watch`` for the reply driven in this context (the ONE setter:
    :func:`start_build_turn` for a reply, ``harness/attempts._arm`` for each
    attempt — fourth review CS4). Returns the token to reset it with."""
    return _LEVEL_WATCH.set(watch)


def current_level_watch(thread_id: Any) -> "LevelWatch | None":
    """The armed :class:`LevelWatch` of the coding-session reply for
    ``thread_id`` running in this context, else None (every other turn)."""
    watch = _LEVEL_WATCH.get()
    if watch is None or not thread_id or watch.thread_id != str(thread_id):
        return None
    return watch


def _turn_record(engine: Any, turn_id: str, *, with_ids: bool = False) -> "tuple[str, str] | None":
    """``(thread_id, sse_text)`` of a turn's RECORD (``ChatTurnRecord``), or
    None when it was never recorded. BLOCKING: call it off the loop.
    ``with_ids`` (v1.384.0): the tagged whole turn (``durable_turns.
    tagged_replay`` — a record is never resumed part-way)."""
    from ...core.db import session_scope
    from ...core.models import ChatTurnRecord

    with session_scope(engine) as db:
        row = db.get(ChatTurnRecord, turn_id)
        if row is None:
            return None
        try:
            frames = json.loads(row.frames_json or "[]")
        except ValueError:
            frames = []
        frames = [f for f in frames if isinstance(f, list) and len(f) == 2]
        if with_ids:
            return str(row.thread_id or ""), _durable.tagged_replay(frames)
        text = "".join(_durable.sse(f[0], f[1]) for f in frames)
        return str(row.thread_id or ""), text


async def _replay_once(text: str):
    if text:
        yield text


def build_step_limit(config: Any) -> tuple[int, bool]:
    """``(rounds, no_limit)`` — the ``build_round_budget`` setting as a turn
    can use it (v1.384.0).

    0 (the default) is NO LIMIT: the turn gets the safety stop,
    ``harness.mode.BUILD_SAFETY_ROUNDS`` (1,000), and ``no_limit`` is True — a
    reply that ever meets it says it reached the SAFETY stop, not "your
    limit". A number the user set (1..1000) is honoured. The settings writer
    checks the range, but a hand-edited ``config.toml`` does not — an
    out-of-range value is CLAMPED, never a 400 on every turn of every session
    (Phase 4 review): above the ceiling is the ceiling, below 1 (other than
    0) is 1, and anything unreadable is no limit."""
    from ...harness.mode import BUILD_SAFETY_ROUNDS
    from ..chat_turn import MAX_TURN_ROUNDS

    ceiling = min(BUILD_SAFETY_ROUNDS, MAX_TURN_ROUNDS)
    try:
        value = int(getattr(config, "build_round_budget", 0) or 0)
    except (TypeError, ValueError):
        value = 0
    if value == 0:
        return ceiling, True
    return max(1, min(ceiling, value)), False


def build_round_budget(config: Any) -> int:
    """The turn's round budget (see :func:`build_step_limit`)."""
    return build_step_limit(config)[0]


def retries_failed_question(row: Any, text: str) -> bool:
    """v1.414.0 review: is ``text`` a RETRY — the session's newest line is a
    reply that failed or was cut off, and the question it answered said the
    same words (whitespace and case aside)? Retry sends that question again as
    a new turn, so it is not a second saying of a correction. BLOCKING (parses
    the transcript): call it off the loop. Never raises."""
    try:
        msgs = S._messages(row)
        if not msgs or msgs[-1].get("role") != "assistant":
            return False
        last = msgs[-1]
        if not (str(last.get("error") or "").strip() or last.get("interrupted") is True):
            return False
        for m in reversed(msgs[:-1]):
            if m.get("role") == "user" and not m.get("steer"):
                said = " ".join(str(m.get("content") or "").split()).casefold()
                return bool(said) and said == " ".join(str(text or "").split()).casefold()
        return False
    except Exception:  # noqa: BLE001 — unsure: not a retry (the chat's own rule)
        return False


def _never_orphaned() -> bool:
    """A BUILD turn's ``should_stop`` (v1.384.0): never. A chat turn nobody
    has watched for ``durable_turns.ORPHAN_STOP_S`` (an hour) is stopped — it
    would otherwise hold an unanswered question forever. A Build reply is a
    long task the user starts and then works elsewhere: it ends only by the
    model, Stop (the turn registry's handle, which the lane checks first),
    archive or delete, a shutdown, the account limit card, or its step
    limit. Leaving it unwatched is what the user is meant to do."""
    return False


def _clean_answer(answer: Any) -> Any:
    """A string, a list of strings, or ``{key: str | [str]}`` — 422 for
    anything else or anything too large."""
    def ok_leaf(v: Any) -> bool:
        return isinstance(v, str) or (isinstance(v, list) and all(isinstance(x, str) for x in v))

    if answer is None:
        raise HTTPException(status_code=422, detail="Give an answer, or skip the question.")
    good = ok_leaf(answer) or (
        isinstance(answer, dict) and all(isinstance(k, str) and ok_leaf(v) for k, v in answer.items())
    )
    if not good:
        raise HTTPException(
            status_code=422,
            detail="An answer is text, a list of choices, or one of those per question.",
        )
    if len(json.dumps(answer)) > MAX_ANSWER_CHARS:
        raise HTTPException(status_code=422, detail="That answer is too long.")
    return answer


# --------------------------------------------------------------------------- #
# the session's account (v1.368.0, IJ harness Phase 5)
# --------------------------------------------------------------------------- #

#: The question a continuation turn asks ("Resume when ready", "Choose
#: account"). The transcript marks it ``continuation`` (the screen hides it,
#: like the chat's hidden Continue turn); the model reads it as the user's.
CONTINUE_TEXT = (
    "Carry on with the task above from where it stopped. Do not repeat work that is "
    "already done; check the files first if you are not sure what was finished."
)
ACCOUNT_OFF = "Several accounts is off; turn it on in Settings › Connections first."
ACCOUNT_UNKNOWN = (
    # v1.424.0 (D6): Grok's accounts are a session's choices too.
    "There is no Claude Code, Codex or Grok account like that in your accounts — choose one from "
    "the account list."
)
ACCOUNT_TURNED_OFF = (
    "That account is turned off on the Several accounts card — turn it on in Settings › Connections first."
)
NOTHING_TO_WAIT_FOR = (
    "This session's account is not waiting on a limit — send your message, or choose "
    "another account."
)
NO_ACCOUNT = "This session does not run on one of your accounts."


def _svc_of(platform: Any) -> Any:
    return getattr(platform, "iron_proxy", None)


def account_patch(platform: Any, setup: dict[str, Any], account_id: "str | None",
                  model: "str | None" = None) -> dict[str, Any]:
    """The setup changes that put a session on ``account_id`` — validated
    against the CACHED snapshot (never a call). ``""`` / None clears the
    account: with Iron-Proxy off that is this PC's own login (exactly Phase
    4); with Iron-Proxy on, the next turn stores the vendor's Default again
    (:func:`turn_account` — a session never runs "first free, rotating"). To
    use this PC's own login under Iron-Proxy, pick the account Iron-Proxy
    adopted for it. The account decides the vendor: a
    Claude Code account serves ``claude-cli``, a Codex account ``codex-cli``;
    another account of the SAME vendor keeps the model, a different vendor's
    gets ``model`` or that vendor's default. Any change cancels a "Resume when
    ready" wait and clears the old limit card. ``HTTPException`` in words.

    v1.393.0 review: and it starts the count of moves within an account
    group again (``account_moves``) — the user's own pick is not an automatic
    move (:func:`_move_within_group` sets its own count over this)."""
    from ...harness import build_accounts as BA

    if not account_id:
        return {"account": None, "account_name": None, "account_wait": None, "account_limit": None,
                "account_moves": None, ACCOUNT_BY: None}
    svc = _svc_of(platform)
    if svc is None or not getattr(svc, "enabled", False):
        raise HTTPException(status_code=409, detail=ACCOUNT_OFF)
    if BA.snapshot(svc) is None:
        raise HTTPException(status_code=409, detail=BA.NOT_READ_NOTE)
    row = BA.find(svc, account_id)
    if row is None:
        raise HTTPException(status_code=400, detail=ACCOUNT_UNKNOWN)
    if row.get("status") == BA.OFF:
        raise HTTPException(status_code=409, detail=ACCOUNT_TURNED_OFF)
    patch: dict[str, Any] = {
        "account": row["id"], "account_name": row["name"], "provider": row["provider"],
        "account_wait": None, "account_limit": None, "account_moves": None,
        # Next leaps 46-b: a pick is the user's (or a move's), not the Default.
        ACCOUNT_BY: None,
    }
    if model:
        patch["model"] = model
    elif BA.vendor_of(platform, str(setup.get("provider") or "")) != row["vendor"]:
        patch["model"] = None  # that vendor's own default model
    return patch


def continue_problem(platform: Any, setup: dict[str, Any], account_id: str,
                     force: bool = False) -> "dict[str, str] | None":
    """v1.427.4 (a USER BUG): why "Choose account" may NOT carry the cut-off
    work on with ``account_id`` — ``{detail, code}`` — or None.

    * ``same_login``: it is signed in to the same Claude account as the
      session's own (``build_accounts.shares_login``), so it shares the limit
      the work just met; the words say how to give it a login of its own.
    * with ``force``: an account Iron-Proxy marked as at its limit has that
      mark cleared first (``unpark``) — never one that must sign in again, is
      turned off, or is the session's own account. A refused unpark is said.

    BLOCKING (file reads, one Iron-Proxy call with ``force``). Never raises."""
    from ...harness import build_accounts as BA
    from ...iron_proxy import claude_identity as _ci

    current = str(setup.get("account") or "")
    target = str(account_id or "").strip()
    if not current or not target or target == current:
        return None
    svc = _svc_of(platform)
    snap = BA.snapshot(svc)
    if snap is None:
        return None  # account_patch says why
    if BA.shares_login(snap, current, target):
        mine = BA.find(svc, current) or {}
        theirs = BA.find(svc, target) or {}
        title = str(theirs.get("name") or target)
        own = str(mine.get("name") or setup.get("account_name") or current)
        return {
            "detail": _ci.SAME_LOGIN.format(title=title, current=own) + ". " + _ci.SAME_LOGIN_FIX,
            "code": "same_login",
        }
    if not force:
        return None
    row = BA.find(svc, target)
    if row is None or row.get("status") != BA.LIMIT:
        return None  # not marked at a limit: nothing to clear
    title = str(row.get("name") or target)
    from ...terminals import pane_accounts as PA

    try:
        client = svc.lease_client(timeout_s=PA.LEASE_TIMEOUT_S)
        if client is None:
            return {"detail": ACCOUNT_OFF, "code": ""}
        client.unpark(target)
    except Exception as exc:  # noqa: BLE001 — said in words
        return {"detail": f'The account manager would not let "{title}" be tried again: '
                          f"{PA._unavailable_sentence(exc)}", "code": ""}
    with contextlib.suppress(Exception):
        svc.refresh_accounts()  # the list shows it ready again
    return None


def _with_initial_account(platform: Any, setup: dict[str, Any], account_id: str) -> dict[str, Any]:
    """A NEW session's setup with its account: ``account_id`` when asked for
    (validated; the model asked for is kept when it is that account's
    vendor's, another vendor's account gets its own default model), else the
    Default of the vendor its model uses. BLOCKING-safe (cached reads)."""
    from ...harness import build_accounts as BA

    out = dict(setup)
    if account_id:
        patch = account_patch(platform, out, account_id, None)
        out.update({k: v for k, v in patch.items() if v is not None})
        if "model" in patch and patch["model"] is None:
            out.pop("model", None)
        return out
    vendor = BA.vendor_of(platform, str(out.get("provider") or ""))
    row = BA.default_for(_svc_of(platform), vendor) if vendor else None
    if row is not None:
        # Next leaps 46-b: marked as the Default (nobody picked it), so the
        # first reply's look ahead may start it on another account of its
        # group (``first_reply_forecast``).
        out.update({"account": row["id"], "account_name": row["name"], "provider": row["provider"],
                    ACCOUNT_BY: ACCOUNT_BY_DEFAULT})
    return out


#: Next leaps 46-b: the setup key saying how a session's account was chosen
#: (``ACCOUNT_BY_DEFAULT``: the vendor's Default, nobody picked it). Absent
#: for an account the user picked, a session made before 46-b, and after any
#: change of account (``account_patch`` clears it).
ACCOUNT_BY = "account_by"
ACCOUNT_BY_DEFAULT = "default"


def first_reply_forecast(platform: Any, row: Any, thread_id: str, setup: dict[str, Any], *,
                         now: Any = None) -> "tuple[dict[str, Any] | None, dict[str, Any] | None]":
    """Next leaps 46-b: before a session's FIRST reply, will it run its
    account out (``providers/forecast.look_ahead``, the need from the last
    replies in the session's folder)? ``(setup to run with, or None to keep
    it; the question line's ``forecast``, or None)``. Only on the Default
    nobody picked (``setup.account_by``, or no account yet: the Default
    :func:`turn_account` would store) may it start on another account of the
    same group and vendor (D-46.1): that move is written to the session first
    (through ``account_patch``, the one validation), and a move the account
    checks refuse now says nothing. An account the user picked is never
    moved: the line says how far it gets. Local only, a session that already
    has a reply, nothing known, or it fits: (None, None). BLOCKING (SQLite,
    the cached snapshot); never raises."""
    try:
        from ...harness import build_accounts as BA
        from ...providers import forecast as F

        from ...providers import egress as _egress

        if setup.get("local_only") is True or _egress.clean_holds(setup.get(_egress.HOLDS_KEY)):
            return None, None  # Local only (the toggle, or an app holding it): no account
        account = str(setup.get("account") or "")
        # The user's own pick is never moved (D-46.1).
        picked = bool(account) and setup.get(ACCOUNT_BY) != ACCOUNT_BY_DEFAULT
        if not account:
            vendor = BA.vendor_of(platform, str(setup.get("provider") or ""))
            default = BA.default_for(_svc_of(platform), vendor) if vendor else None
            account = str((default or {}).get("id") or "")
        if not account or any(m.get("role") == "assistant" for m in S._messages(row)):
            return None, None
        need = F.need(platform.engine, F.KIND_FOLDER, S.checkout_of(row))
        look = F.look_ahead(platform, need, account, may_move=not picked, local_only=False, now=now)
        if look is None:
            return None, None
        if not look.moved:
            return None, look.line()
        try:
            patch = account_patch(platform, setup, str((look.move_to or {}).get("id") or ""), None)
        except HTTPException:
            return None, None
        S.update(platform.engine, thread_id, setup=patch)
        moved = dict(setup)
        for key, value in patch.items():
            if value is None:
                moved.pop(key, None)
            else:
                moved[key] = value
        return moved, look.line()
    except Exception:  # noqa: BLE001 — a look ahead never stops a reply
        log.debug("the first reply's look ahead failed", exc_info=True)
        return None, None


def turn_account(platform: Any, thread_id: str, setup: dict[str, Any]) -> "tuple[Any, str]":
    """``(AccountPin | None, provider)`` for one build turn. BLOCKING (it may
    re-read Iron-Proxy's accounts once and store the session's account).

    * Iron-Proxy off and no account: ``(None, "")`` — exactly Phase 4.
    * no account yet, Iron-Proxy on: the vendor's Default (the badged one)
      is STORED on the session and pinned — a session never runs
      "first free, rotating" (that would land on an account nobody picked);
      no account for the vendor (or a local model / an API key): Phase 4.
      Second review S10: the accounts list still not read after one try is
      a 409 in words (``NOT_READ_NOTE``), never an unpinned start.
    * an account: pinned; the provider is that account's vendor's CLI.
      Iron-Proxy off: a 409 in words (the session's account cannot be
      reached; nothing runs on another login).
    * next leaps 23-c (review 2): a council HOST (the hidden session of a
      council asked from Build › Code) has no account of its own and is
      NEVER given one: its model's account is chosen from its Build › Code
      session's own account (:func:`_host_account`)."""
    from ...harness import build_accounts as BA
    from ...harness.council_hosts import HOST_KEY, clean_host
    from ...iron_proxy.pin import AccountPin

    if clean_host(setup.get(HOST_KEY)) is not None:
        return _host_account(platform, setup)
    svc = _svc_of(platform)
    enabled = bool(svc is not None and getattr(svc, "enabled", False))
    account = str(setup.get("account") or "")
    name = str(setup.get("account_name") or "")
    if not account:
        if not enabled:
            return None, ""
        vendor = BA.vendor_of(platform, str(setup.get("provider") or ""))
        if not vendor:
            return None, ""
        if BA.snapshot(svc) is None:
            # Not read yet (a turn right after boot, before the watch loop's
            # first cycle): locate Iron-Proxy and read its accounts once, so
            # the session gets its Default instead of an unpinned "first free".
            with contextlib.suppress(Exception):
                if svc.check():
                    svc.refresh_accounts()
            if BA.snapshot(svc) is None:
                # Second review S10: still not read (the account manager did
                # not answer). Starting now would run "first free, rotating"
                # on an account nobody chose: refused in words instead.
                raise HTTPException(status_code=409, detail=BA.NOT_READ_NOTE)
        row = BA.default_for(svc, vendor)
        if row is None:
            return None, ""
        S.update(platform.engine, thread_id, setup={
            "account": row["id"], "account_name": row["name"], "provider": row["provider"],
        })
        return AccountPin(profile_id=row["id"], ij_provider=row["provider"], title=row["name"]), row["provider"]
    if not enabled:
        who = f' "{name}"' if name else ""
        raise HTTPException(
            status_code=409,
            detail=f"This session runs on the account{who}, and Several accounts is off — turn it on "
                   "in Settings › Connections to continue.",
        )
    row = BA.find(svc, account)
    if row is not None:
        provider, name = row["provider"], row["name"] or name
    else:
        vendor = BA.vendor_of(platform, str(setup.get("provider") or ""))
        provider = BA.VENDORS[vendor]["provider"] if vendor else ""
        if not provider:
            raise HTTPException(status_code=409, detail="Choose this session's account again.")
    return AccountPin(profile_id=account, ij_provider=provider, title=name), provider


def _host_account(platform: Any, setup: dict[str, Any]) -> "tuple[Any, str]":
    """:func:`turn_account` of a council HOST (next leaps 23-c, review 2):
    the account its own model runs on, chosen from its Build › Code
    session's account (``council.caller_of``) by the model team's rule
    (``model_team.member_account``): the same vendor runs on THAT account,
    another vendor on an account of that account's group, none in the group
    is a 409 in words. Nothing is ever stored on the host (an ordinary
    session's vendor Default would be an account nobody chose for this
    work). BLOCKING (cached reads, one row read)."""
    from types import SimpleNamespace

    from ...agents import model_team as MT
    from ...harness import build_accounts as BA
    from ...harness.attempts import _MEMBER_ACCOUNT_TAIL
    from ...harness.council import caller_of
    from ...harness.council_hosts import HostRefused

    svc = _svc_of(platform)
    if not (svc is not None and getattr(svc, "enabled", False)):
        return None, ""
    vendor = BA.vendor_of(platform, str(setup.get("provider") or ""))
    if not vendor:
        return None, ""
    try:
        caller, _parent = caller_of(platform, "", setup)
    except HostRefused as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from None
    record = SimpleNamespace(name="Jarvis", provider=BA.VENDORS[vendor]["provider"],
                             model=str(setup.get("model") or ""), account="")
    pin, why = MT.member_account(platform, record, caller, coding=True)
    if why:
        raise HTTPException(status_code=409, detail=why.replace(_MEMBER_ACCOUNT_TAIL, ""))
    if pin is None:
        return None, ""
    return pin, str(getattr(pin, "ij_provider", "") or "")


def _turn_pair(platform: Any, body: Any, project: Any) -> "tuple[str, str]":
    """The provider + model a Build turn REALLY runs on (v1.372.0 review):
    the session's own pick, else its project folder's default, else the
    configured default — the stream lane's own order (``provider_choice``).
    A session made from the dashboard names no provider, and a hold on ""
    binds nothing, so the hold is armed with the resolved pair. "auto" stays
    "auto" (the user delegated the choice). Never raises."""
    prov = str(getattr(body, "provider", "") or "").strip()
    mdl = str(getattr(body, "model", "") or "").strip()
    if not prov and project is not None:
        prov = str(getattr(project, "default_provider", "") or "").strip()
        mdl = mdl or str(getattr(project, "default_model", "") or "").strip()
    if not prov:
        cfg = getattr(platform, "config", None)
        prov = str(getattr(cfg, "default_provider", "") or "").strip()
        mdl = mdl or str(getattr(cfg, "default_model", "") or "").strip()
    return prov, mdl


def check_account(platform: Any, setup: dict[str, Any]) -> "dict[str, Any] | None":
    """Can the session's account serve RIGHT NOW? A pinned pick through
    Iron-Proxy (the authority: it clears a park whose reset has passed).
    None = usable; else the limit card (``kind``, ``resets_at``) — or
    ``{"kind": "unknown"}`` when Iron-Proxy could not say. BLOCKING."""
    from ...iron_proxy import accounts as _acc
    from ...iron_proxy.pin import reset_pin, set_pin

    if not setup.get("account"):
        return {"kind": "unknown"}
    try:
        pin_account, provider = turn_account(platform, "", setup)
    except HTTPException:
        return {"kind": "unknown"}
    if pin_account is None:
        return None
    token = set_pin(pin_account)
    try:
        _acc.lease(provider)
        return None
    except Exception:  # noqa: BLE001 — the refusal's facts are on the pin
        return pin_account.limit or {"kind": "unknown"}
    finally:
        reset_pin(token)


# --------------------------------------------------------------------------- #
# the reply line, written by the daemon when the turn ends
# --------------------------------------------------------------------------- #


#: Harness gaps (fix 2): how much of a failure's own words (the error frame's
#: ``technical``) a reply line keeps for the Details fold — the frame's are
#: already masked and cut at this length (``failure_words.technical_text``).
FAILURE_DETAIL_CHARS = 2000


def failure_detail(raw: Any) -> str:
    """A failure's technical text as a reply line keeps it: masked again
    (``failure_words.mask_failure_text`` — the shared mask plus the secret
    shapes it does not know, harness gaps review; idempotent) and bounded. ""
    for nothing. Never raises."""
    text = raw.strip() if isinstance(raw, str) else ""
    if not text:
        return ""
    try:
        from ...providers.failure_words import mask_failure_text

        text = mask_failure_text(text)
    except Exception:  # noqa: BLE001 — wording never fails a turn
        pass
    return text[:FAILURE_DETAIL_CHARS]


class _ReplyWatch:
    """Reads a build turn's frames as they pass and keeps what its reply line
    needs (and the two things that change the SESSION mid-turn: an approved
    plan and an "allow for this conversation" answer).

    v1.390.0 (the Timeline): it also keeps WHEN — each step's start, each
    model call (``calls``), each helper step's start and length — through the
    reply's own clock (``harness/timeline.ReplyClock``), and :meth:`see`
    answers the frame's data with those offsets added for the frames it
    stamps, so the page draws the running reply from the same numbers the
    line keeps (``recorded_turn`` sends the stamped frame on)."""

    def __init__(self) -> None:
        self.text: list[str] = []
        self.thinking: list[str] = []
        self.thinking_chars = 0
        self.steers: list[str] = []
        self.steps: list[dict[str, Any]] = []
        self._started: dict[str, tuple[str, float, Any]] = {}
        self.done: dict[str, Any] | None = None
        self.error: dict[str, Any] | None = None
        #: v1.391.0: the WALL clock this watch reads (``time.time``) — a
        #: replay of a stored turn (:func:`replayed_reply_line`) points it at
        #: the turn's own times instead of the boot's.
        self.wall = time.time
        self.started_at = self.wall()
        #: v1.390.0: the reply's clock (offsets from ``started_at``).
        from ...harness.timeline import ReplyClock

        self.clock = ReplyClock(self.started_at)
        self.first_token_at: float | None = None
        #: (plan text) of an exit_plan_mode call that ran (the user allowed it).
        self.approved_plans: list[str] = []
        #: v1.402.0: the user approved a plan in THIS turn (exit_plan_mode ran);
        #: unlike ``approved_plans`` it is never cleared by the session write.
        self.plan_approved = False
        #: v1.402.0: the user wrote a steer note AFTER that approval — then
        #: the act turn is not started by itself (the user said something).
        self.steered_after_plan = False
        #: The last plan the user approved this turn — kept on the reply line
        #: (see :meth:`lines`).
        self.approved_text = ""
        #: tools allowed "for this conversation".
        self.granted: list[str] = []
        #: The step list of the last plan_update call that ran this turn —
        #: an approved plan written as prose keeps THESE as its steps
        #: (v1.367.0 ship: the review saw a prose plan keep none).
        self.plan_update_steps: list[dict[str, str]] = []
        #: v1.368.0: the account-limit card this turn ended on (the
        #: ``account_limit`` frame's payload), kept on the reply line.
        self.account_limit: dict[str, Any] | None = None
        #: v1.372.0: the helper agents this turn started (``helper`` frames),
        #: by call id, in the order they started — kept on the reply line.
        self.helpers: dict[str, dict[str, Any]] = {}
        #: v1.390.0: (helper id, step id) -> what a helper's step that has
        #: not finished was done to (its saved ``target``).
        self._helper_targets: dict[tuple[str, str], str] = {}
        #: v1.374.0: the turn's task list as its last ``plan_update`` left it
        #: (``[{step, status}]``, the plan tool's own vocabulary) — the
        #: checklist the reply line keeps (:func:`saved_plan`).
        self.last_plan: list[dict[str, str]] = []
        #: v1.384.0: the turn ran with NO step limit (the default), so a
        #: ``step_limit`` it met is the SAFETY stop (the reply line says so).
        self.no_limit = False
        #: v1.391.0: the turn this one CARRIES ON after a restart cut it off
        #: ("" for every other turn) — kept on the reply line as
        #: ``resumedFrom``, the one plain line the screen says it by.
        self.resumed_from = ""
        #: v1.422.0 (Wave 2, B1): how this turn carries the earlier one on —
        #: "restart" (the boot's pass: ``resumedFrom``) or "failed" (the
        #: user's "Continue from where it stopped" after an error: the line
        #: says ``continuedFrom`` instead, so the screen never tells a
        #: continue the user pressed as a restart's carry-on).
        self.resume_kind = "restart"
        #: v1.422.0 (B1): this turn FAILED and its kept conversation was
        #: kept (``ReplyRecord.keep_failed``) — the line says ``canContinue``
        #: and the screen offers "Continue from where it stopped".
        self.can_continue = False
        #: v1.392.0: the newest summary the reply wrote of its own older
        #: rounds (the ``summarized`` frame, ``harness/reply_summary``) —
        #: kept on the line as ``summarized`` ({steps, times}).
        self.summarized: dict[str, Any] | None = None
        #: v1.393.0 (the long-jobs plan's Phase 4): this turn carries the
        #: reply on with ANOTHER account of the same group ({from, fromName,
        #: to, toName, group}) — kept on the line as ``accountMove``.
        self.account_move: dict[str, Any] | None = None
        #: v1.397.0 (try one task on several models, ``harness/attempts``):
        #: each attempt's row as its ``attempt`` frames last said it, by id —
        #: the card a turn that never reached its ``done`` keeps (a Stop
        #: before the card, a crash).
        self.attempts: dict[str, dict[str, Any]] = {}
        #: v1.423.0 (Wave 3 lane D, item 5): the reply's LIVE trust ("" =
        #: full, else why it is low) — ``ReplyRecord.trust_now``, set by
        #: :func:`recorded_turn`. A reply that ended on a Stop (or a
        #: shutdown) has no ``done`` / ``error`` frame to say its trust, so
        #: :meth:`lines` reads it from here. None: not known (a replay).
        self.trust_now: Any = None  # () -> str, or None
        #: v1.510.0 (S2): the reply line could not be written to the session
        #: (``_record_turn_end``): its kept conversation stays, the last frame
        #: says so, and the next start writes the line.
        self.reply_unsaved = False
        #: Third plan RB11: the session's record could not be written while
        #: the reply ran (an approved plan or a conversation grant pending):
        #: how many writes failed, when the next may be tried (``_session_clock``
        #: time — never once per frame), and when the last line was logged.
        self.session_write_fails = 0
        self.session_write_next = 0.0
        self.session_write_logged = 0.0
        #: Third plan RB11: an "Allow for this session" answer that could not be
        #: saved by the reply's end — kept in memory for the session's next
        #: reply (:data:`_UNSAVED_GRANTS`) and said on the last frame.
        self.grant_unsaved = False
        #: R0.2 (build-out plan): the turn ran under Local only — its reply
        #: line says so (``localOnly``) whatever its end, so "Copy as a fix
        #: request" still knows after the session is switched off. A reply
        #: that failed or was stopped keeps no route (``route.local_only``).
        self.local_only = False

    def stopped_trust(self) -> str:
        """Why a reply that ended WITHOUT its done / error frame ran at LOW
        trust ("" = full or not known). Never raises."""
        if self.trust_now is None:
            return ""
        try:
            return str(self.trust_now() or "").strip()
        except Exception:  # noqa: BLE001 — a record never breaks a reply
            return ""

    def see(self, event: str, raw: str) -> "dict[str, Any] | None":
        """Fold one frame. Answers the frame's data with its Timeline offsets
        added (v1.390.0) for a frame the clock stamps — ``round``,
        ``tool_call``, ``model_call``, ``helper`` — and None for every other
        frame (sent on unchanged)."""
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        stamped: "dict[str, Any] | None" = None
        if event == "token":
            if self.first_token_at is None:
                self.first_token_at = self.wall()
            self.text.append(str(data.get("text") or ""))
        elif event == "reset":
            # The lane discarded what was streamed (a nudge, a rewrite).
            # v1.422.0 (B1): a round tried again after a passing provider
            # failure takes back only ITS OWN words (`drop` characters); the
            # earlier rounds' words stay.
            drop = data.get("drop")
            if isinstance(drop, int) and not isinstance(drop, bool) and drop > 0:
                kept = "".join(self.text)
                self.text = [kept[: max(0, len(kept) - drop)]] if len(kept) > drop else []
            else:
                self.text = []
        elif event == "thinking":
            chunk = str(data.get("text") or "")
            room = THINKING_CAP - self.thinking_chars
            if room > 0:
                self.thinking.append(chunk[:room])
                self.thinking_chars += len(chunk[:room])
        elif event == "round":
            if data.get("steer"):
                self.steers.append(str(data["steer"]))
                if self.plan_approved:
                    self.steered_after_plan = True
            # v1.390.0: the tool loop is about to ask the model (a call in
            # flight until its `model_call` frame) — the frame says from when.
            stamped = {**data, "start": self.clock.round_started()}
        elif event == "meta":
            self.clock.meta(data.get("provider"), data.get("model"))
        elif event == "model_call":
            # v1.390.0: one billed model call (the lane's frame): kept on the
            # line's `calls`, its start added to the frame.
            stamped = self.clock.call_seen(data)
        elif event == "tool_call":
            cid = str(data.get("id") or "")
            name = str(data.get("name") or "")
            # v1.390.0 review: a step Iron Jarvis ran itself (the finish
            # check's test run, a project check) says so — on its frames and
            # its saved step — so the Timeline never draws it as the model's.
            from ...harness.timeline import check_kind

            check = check_kind(cid)
            marked = {"check": check} if check else {}
            if data.get("status") == "started":
                self._started[cid] = (name, self.wall(), data.get("args"))
                stamped = {**data, "start": self.clock.step_started(cid), **marked}
            elif data.get("status") == "finished":
                began = self._started.pop(cid, None)
                ok = data.get("ok")
                # v1.390.0: WHEN it ran — its start (the reply's clock) and
                # its length (the lane's own measure of a call that ran
                # beside others, else the time between its two frames).
                start, ms = self.clock.step_finished(cid, data.get("ms"))
                stamped = {**data, "start": start, "ms": ms, **marked}
                if len(self.steps) < MAX_COUNTED_STEPS:
                    step: dict[str, Any] = {
                        "name": name,
                        "ok": bool(ok) if ok is not None else None,
                        "ms": ms if began else None,
                        "start": start,
                        **marked,
                    }
                    if cid and cid in self.helpers:
                        # v1.390.0: this call STARTED a helper — the helper's
                        # own row stands in for it on the Timeline.
                        step["helper"] = True
                    # v1.378.0 review: what the step was done to ("cart.py",
                    # "python"), from the frame's own arguments — the words
                    # the live row shows (lib/workTarget's twin), saved
                    # before the detail as the chat page saves them.
                    from ...harness.step_target import step_target

                    target = step_target(name, began[2] if began else None)
                    if target:
                        step["target"] = target
                    # v1.384.0 review: only the first MAX_STEPS keep their
                    # detail; the rest are counted, compact.
                    if isinstance(data.get("detail"), dict) and len(self.steps) < MAX_STEPS:
                        step["detail"] = data["detail"]
                    self.steps.append(step)
                if name == "plan_update" and ok is True:
                    from ...harness.tools import parse_plan

                    args = began[2] if began else None
                    try:
                        steps, _ = parse_plan(args if isinstance(args, dict) else {})
                    except ValueError:
                        steps = []
                    if steps:
                        self.plan_update_steps = [
                            {"step": st["step"], "status": "pending"} for st in steps
                        ]
                        self.last_plan = [dict(st) for st in steps]
                if name == "exit_plan_mode" and ok is True:
                    # The plan the user approved: the call's own `plan`, else
                    # what the reply had said so far (Claude Code's
                    # ExitPlanMode takes no argument — the plan is the reply
                    # the user read above the card).
                    args = began[2] if began else None
                    plan = args.get("plan") if isinstance(args, dict) else None
                    approved = str(plan or "").strip() or "".join(self.text).strip()
                    self.approved_plans.append(approved)
                    self.approved_text = approved
                    self.plan_approved = True
        elif event == "helper":
            # v1.390.0: the helper's row and its step on the reply's clock.
            stamped = self.clock.helper(data)
            self.see_helper(stamped)
        elif event == "summarized":
            # v1.392.0: the reply summarized its own older rounds to fit the
            # model (the newest summary covers from the beginning).
            steps = data.get("steps")
            if isinstance(steps, int) and not isinstance(steps, bool) and steps >= 0:
                times = data.get("times")
                self.summarized = {
                    "steps": steps,
                    "times": times if isinstance(times, int) and not isinstance(times, bool) and times > 0 else 1,
                }
        elif event == "approval_resolved" and data.get("decision") == "conversation":
            tool = str(data.get("tool") or "")
            if tool and tool not in self.granted:
                self.granted.append(tool)
        elif event == "attempt":
            # v1.397.0: an attempt's row (``harness/attempts``).
            aid = str(data.get("id") or "")
            if aid and (aid in self.attempts or len(self.attempts) < 3):
                self.attempts[aid] = {**self.attempts.get(aid, {}), **data}
        elif event == "done":
            self.done = data
        elif event == "error":
            self.error = data
        return stamped

    def see_helper(self, data: dict[str, Any]) -> None:
        """Fold one ``helper`` frame (v1.372.0) into what the reply keeps of
        that helper: who, what it was asked, how it ended, its report and
        its finished steps (each step's name, outcome and masked detail —
        never its raw arguments or output)."""
        from ...harness.helpers import MAX_SAVED_HELPERS, MAX_SAVED_STEPS, STATES

        hid = str(data.get("id") or "")
        if not hid:
            return
        h = self.helpers.get(hid)
        if h is None:
            if len(self.helpers) >= MAX_SAVED_HELPERS:
                return
            h = {"id": hid, "work": [], "steps": 0}
            self.helpers[hid] = h
        for key, dest in (("agent", "agent"), ("task", "task"), ("session", "session"),
                          ("result", "result")):
            val = data.get(key)
            if isinstance(val, str) and val:
                h[dest] = val
        # v1.395.0 (the long-jobs plan's Phase 6): the ROLE the planner asked
        # for and the team router's one sentence of why this member took it —
        # kept on the line, so the Timeline still says it after a reload.
        from ...harness.helpers import REASON_CHARS

        for key, cap in (("role", 20), ("reason", REASON_CHARS)):
            val = data.get(key)
            if isinstance(val, str) and val:
                h[key] = val[:cap]
        state = data.get("state")
        if state in STATES:
            h["state"] = state
        if isinstance(data.get("steps"), int):
            h["steps"] = max(int(h.get("steps") or 0), int(data["steps"]))
        if isinstance(data.get("since"), int) and "startedAt" not in h:
            h["startedAt"] = data["since"]
        if isinstance(data.get("ended"), int):
            h["endedAt"] = data["ended"]
        # v1.390.0 (the Timeline): its row on the reply's clock (stamped by
        # `ReplyClock.helper`): when its first frame came, and its end.
        if isinstance(data.get("start"), int) and "start" not in h:
            h["start"] = data["start"]
        if isinstance(data.get("end"), int):
            h["end"] = data["end"]
        # v1.390.0 (the Timeline): the model the helper ran on (its run's own
        # `meta`) and, once it ended, what it used (its session's row) — the
        # helper's cost is its OWN, never part of the reply's receipt.
        for key in ("provider", "model"):
            val = data.get(key)
            if isinstance(val, str) and val:
                h[key] = val[:200]
        if isinstance(data.get("usage"), dict):
            h["usage"] = data["usage"]
        # v1.374.0: the helper's plan as its row last showed it (the turn's
        # end reads it once more, settled — _with_helper_plans).
        if isinstance(data.get("plan"), dict) and isinstance(data["plan"].get("steps"), list):
            h["plan"] = {"steps": list(data["plan"]["steps"])[:50], "total": data["plan"].get("total")}
        step = data.get("step")
        sid = str(step.get("id") or "") if isinstance(step, dict) else ""
        if isinstance(step, dict) and step.get("status") != "finished" and sid:
            # v1.390.0: what the helper's step was done to ("util.py"), from
            # its started frame's (redacted) arguments — the run log's words
            # the Timeline names it by, the same rule as the reply's own.
            from ...harness.step_target import step_target

            target = step_target(str(step.get("name") or ""), step.get("args"))
            if target:
                self._helper_targets[(hid, sid)] = target
        if isinstance(step, dict) and step.get("status") == "finished":
            target = self._helper_targets.pop((hid, sid), None)
            if len(h["work"]) < MAX_SAVED_STEPS:
                item: dict[str, Any] = {
                    "name": str(step.get("name") or ""),
                    "ok": bool(step.get("ok")) if step.get("ok") is not None else None,
                    # v1.390.0: its length and start on the reply's clock
                    # (stamped by `ReplyClock.helper`; None from an older frame).
                    "ms": step.get("ms") if isinstance(step.get("ms"), int) else None,
                }
                if isinstance(step.get("start"), int):
                    item["start"] = step["start"]
                if target:
                    item["target"] = target
                if isinstance(step.get("detail"), dict):
                    item["detail"] = step["detail"]
                h["work"].append(item)

    def helper_lines(self, status: str) -> list[dict[str, Any]]:
        """The helpers as the reply keeps them. A helper the turn left
        unfinished (stopped, cut off) reads as stopped, never as running."""
        out = []
        for h in self.helpers.values():
            row = {k: v for k, v in h.items() if v not in (None, "")}
            if row.get("state") not in ("done", "failed", "stopped"):
                row["state"] = "stopped"
                row.setdefault("endedAt", int(self.wall() * 1000))
                # v1.390.0: its bar ends where the reply did.
                if "start" in row:
                    row.setdefault("end", self.clock.offset())
            out.append(row)
        return out

    def lines(self, turn_id: str, status: str, *, keep_empty: bool = False) -> list[dict[str, Any]]:
        """The steer notes (as the user's) and the reply line.

        ``keep_empty`` (v1.391.0): a reply that a crash cut off is written
        even with no words yet (the boot's rebuild, :func:`replayed_reply_
        line`) — its line says it was cut off and keeps what ran."""
        out: list[dict[str, Any]] = [
            {"role": "user", "content": note, "steer": True, "turnId": turn_id} for note in self.steers
        ]
        partial = "".join(self.text)
        line: dict[str, Any] = {"role": "assistant", "turnId": turn_id}
        if self.done is not None:
            done = self.done
            content = str(done.get("reply") or "")
            # THE PLAN IS PART OF THE CONVERSATION: the lane's reply is the
            # last round's words ("Plan approved — ready"), while the plan the
            # user approved was written in an earlier round. Kept on the line
            # so the transcript shows what was approved and the NEXT turn's
            # model (now in act mode) reads it in its history.
            plan = self.approved_text.strip()
            if plan and plan not in content:
                content = (plan + "\n\n" + content).strip()
            line.update({
                "content": content,
                "route": done.get("route"),
                "toolsUsed": done.get("tools_used") or [],
                "documents": done.get("documents") or [],
                "deniedTools": done.get("denied_tools") or [],
                "usage": done.get("usage"),
                "truncated": bool(done.get("truncated")),
                "folderRules": done.get("folder_rules") or [],
                "approved": done.get("approved") or [],
                "refit": done.get("refit"),
                "doors": done.get("doors") or [],
            })
            # Harness gaps (fix 3): every receipt fact the chat page keeps on
            # a reply, so the Build receipt says what the chat's says — the
            # envelope's adaptation, a kept preference and the earlier chats
            # read, each only when the turn had one (absent = nothing to say).
            if isinstance(done.get("adapted"), dict) and done["adapted"]:
                line["adapted"] = done["adapted"]
            remembered = [str(x) for x in (done.get("remembered") or []) if isinstance(x, str) and x.strip()]
            if remembered:
                line["remembered"] = remembered
            refs = [r for r in (done.get("thread_refs") or []) if isinstance(r, dict)]
            if refs:
                line["threadRefs"] = refs
            # Next leaps 15-c: what the reply was given from memory (the
            # lane's done frame, ``chat_turn.memory_used_receipt``), the
            # chat's ``durable_turns.reply_line`` rule: only a non-empty
            # list, and ``usedMore`` only above 0 beside it.
            line.update(_durable.used_fields(done))
            # v1.414.0: a repeated correction, asked about under the reply
            # (learning/preferences). The line keeps the question; the
            # session's view reads its CURRENT answer from the row
            # (``fold_suggestion_states``) — nothing but the daemon writes
            # a coding session's lines.
            if isinstance(done.get("suggestion"), dict) and done["suggestion"].get("id"):
                line["suggestion"] = done["suggestion"]
            # v1.499.0: the client question under the reply ("Is Hartleys a
            # client?"), kept like the suggestion; its CURRENT answer is
            # read from the record on read (store.fold_question_states), so a
            # reopened session never asks again. The id was already checked
            # against CLIENT_ID_RE by the lane.
            cq = done.get("client_question")
            if isinstance(cq, dict) and cq.get("id"):
                line["clientQuestion"] = {k: cq.get(k) for k in ("id", "name", "folders", "work")}
            # v1.374.0: how full the conversation was for the model this turn
            # — the planner's own numbers, never a guess on the screen.
            ctx = context_receipt(done.get("context"))
            if ctx is not None:
                line["context"] = ctx
            # v1.384.0: the reply met its STEP LIMIT (the lane's `step_limit`)
            # — the line keeps how many steps and whether that was the safety
            # stop of a reply with no limit; the screen says so under the
            # reply and offers "Keep going" (a new turn, never automatic).
            sl = done.get("step_limit")
            if isinstance(sl, dict) and isinstance(sl.get("limit"), int) and not isinstance(sl.get("limit"), bool):
                line["stepLimit"] = {"limit": int(sl["limit"]), "safety": bool(self.no_limit)}
            # v1.392.0 (decision 8): the session's cap the reply met — which
            # cap and its limit; the screen says so and offers "Keep going",
            # exactly as for the step limit.
            from ...harness.reply_cap import receipt as _cap_receipt

            cap = _cap_receipt(done.get("cap"))
            if cap is not None:
                line["capMet"] = cap
            # Part 3, Phase 2: what the reply's FINISH CHECK did (present only
            # when it ran) — the work line's "Checked: tests passed, …".
            from ...harness.finish import saved_record

            fin = saved_record(done.get("finish"))
            if fin is not None:
                line["finish"] = fin
            # R2.15 (27-a): the reply's before and after pictures, or the mark
            # that it changed a screen (Show me) — present only then.
            from ...harness.evidence import saved_record as _saved_evidence

            ev = _saved_evidence(done.get("evidence"))
            if ev is not None:
                line["evidence"] = ev
            # v1.397.0: the ATTEMPTS card of a "try this on several models"
            # turn (``harness/attempts.saved_card`` — each attempt's model,
            # tests, files, time and usage, why it stopped, and its branch for
            # Keep).
            from ...harness.attempts import LINE_KEY as _ATTEMPTS_KEY, saved_card

            card = saved_card(done.get(_ATTEMPTS_KEY))
            if card is not None:
                line[_ATTEMPTS_KEY] = card
            if done.get("stopped") is True:
                # Fourth plan G27 (CS6): an attempts turn that was STOPPED
                # ends on its done frame (fourth review CS3), which says who
                # stopped it — kept on the line as every stopped reply's is.
                from ...core.turns import stop_author as _stop_author

                line["stoppedBy"] = _stop_author(done.get("stoppedBy"))
            # v1.403.0 (the coding-session team): who led, who worked, who
            # reviewed, how many pieces went out, and every time the lead did
            # a piece itself (``harness/team.saved_record``) — only on a team
            # turn's reply.
            from ...harness.team import saved_record as _saved_team

            team_rec = _saved_team(done.get("team"))
            if team_rec is not None:
                line["team"] = team_rec
            if done.get("trust") and done.get("trust") != "full":
                line["trust"] = done.get("trust")
                line["trustReason"] = done.get("trust_reason") or ""
                line["trustNote"] = done.get("trust_note") or ""
        elif self.error is not None:
            err = self.error
            # `title. fix` — the join the chat's failure line makes
            # (lib/failureLine.failureSentence; v1.378.0: it was joined with a
            # bare space, "…declined to answer this conversation Its safety…").
            headline = title = str(err.get("title") or "").strip()
            fix = str(err.get("fix") or "").strip()
            if title and fix and title[-1] not in ".!?":
                title += "."
            words = " ".join(p for p in (title, fix) if p) or str(err.get("detail") or "The reply failed.")
            line.update({"content": partial, "error": words, "interrupted": bool(partial)})
            # v1.378.0: a SAFETY REFUSAL is marked on the line, so the
            # session offers Rewind (never Retry: the same conversation is
            # declined again) — also after it is opened again.
            kind = str(err.get("fix_kind") or "")
            if kind == "refusal":
                line["errorKind"] = "refusal"
            elif str(err.get("code") or "") == "local_only":
                # v1.449.0 (Wave B, G-N item 8): a LOCAL ONLY refusal (the
                # lane's `LocalOnlyRefused.payload()`: code + provider +
                # model) — the session offers the chat page's two ways out,
                # "Choose a local model" and "Send to <model> once" (unless an
                # app holds the session local), never a bare Retry.
                line["errorKind"] = "local_only"
                provider = str(err.get("provider") or "").strip()[:80]
                if provider:
                    line["errorProvider"] = provider
            elif kind in ("sign_in", "key"):
                # Harness gaps (fix 2): the ONE press that fixes it (the chat's
                # `fix_action`) is kept too — a signed-out Claude Code / Codex
                # offers Sign in, a refused key the link to its place — and
                # the provider it is about (an id, never a secret).
                line["errorKind"] = kind
                provider = str(err.get("fix_provider") or "").strip()[:80]
                if provider:
                    line["errorProvider"] = provider
            # Harness gaps (fix 2): the headline alone (the line reads just it
            # when a press stands beside it, the chat's rule) and the
            # server's own words, folded under Details on the screen — kept
            # on the line so they are there after a reload too. Masked again
            # (the frame's are already) and bounded.
            if headline:
                line["errorTitle"] = headline
            technical = failure_detail(err.get("technical"))
            if technical and technical != words:
                line["errorDetail"] = technical
            # v1.422.0 review: a failed reply that ran at LOW trust says so
            # (its continue starts low: `_resume_inputs`).
            if str(err.get("trust") or "") == "low":
                line["trust"] = "low"
                line["trustReason"] = str(err.get("trust_reason") or "")
        else:
            # v1.423.0 (Wave 3 lane D, item 5): a reply that ended on a STOP
            # (or a shutdown) has no done / error frame to say its trust: read
            # live (``ReplyRecord.trust_now``) and written in the same keys
            # the error branch writes — "Copy as a fix request" reads nothing
            # from a reply at low trust, and finds that reply by this line.
            low_reason = self.stopped_trust()
            # v1.423.0 review: ...but only when a CALL is on the record (a
            # finished step, or one still running when the Stop landed) — the
            # calls are what the report must leave out. A reply that STARTED
            # low (a carry-on of a low reply, a flagged CI fix, a night task)
            # and was stopped before it ran anything has nothing in its
            # window, and its line would read "Answered in 0.4 s · cut off"
            # over nothing — so it keeps no line, as at full trust.
            ran_calls = bool(self.steps or self._started)
            if not partial.strip() and not self.helpers and not self.attempts and not keep_empty \
                    and not ran_calls:
                return out  # stopped before a word or a call: nothing to keep
            # (v1.372.0: a turn stopped while its helpers worked keeps a line
            # for them — what they did is part of the session. v1.423.0: so
            # does one that went to LOW trust after it ran a call, even with
            # no words — its line is the window the fix request leaves out.
            # v1.425.0: and so does ANY reply stopped after it ran a step,
            # whatever its trust — the edits and commands it made happened,
            # and no line read as if nothing had.)
            line.update({"content": partial, "interrupted": True})
            if status == "interrupted":
                line["error"] = _durable.INTERRUPTED_DETAIL
            if low_reason:
                line["trust"] = "low"
                line["trustReason"] = low_reason
        if self.local_only:
            # R0.2: done, failed or stopped (``self.local_only``) — beside
            # its question's mark, the record of a reply that ran no call.
            line["localOnly"] = True
        if self.resumed_from:
            # v1.391.0: this reply carried on a reply a restart cut off.
            # v1.422.0 (B1): ...or one that FAILED, at the user's press.
            key = "continuedFrom" if self.resume_kind == "failed" else "resumedFrom"
            line[key] = self.resumed_from
        if self.can_continue and self.error is not None:
            # v1.422.0 (B1): its rounds were kept — "Continue from where it
            # stopped" is the line's first press.
            line["canContinue"] = True
        if self.account_move:
            # v1.393.0: this reply carried on with another account of the
            # group ("<A> reached its limit; carried on with <B>").
            line["accountMove"] = dict(self.account_move)
        if self.summarized:
            # v1.392.0: "Summarized N earlier steps to fit the model".
            line["summarized"] = dict(self.summarized)
        if self.thinking:
            line["thinking"] = "".join(self.thinking)
        if self.account_limit:
            line["accountLimit"] = self.account_limit
        if self.steps:
            line["steps"] = self.steps
        # v1.390.0 (the Timeline): every billed model call of the reply, and
        # the one in flight when it ended (stopped, cut off, or failed).
        calls = list(self.clock.calls)
        if self.done is None:
            open_call = self.clock.open_call("failed" if self.error is not None else "stopped")
            if open_call is not None:
                calls.append(open_call)
        if calls:
            line["calls"] = calls
        if self.helpers:
            # v1.372.0: the helper agents this turn started.
            line["helpers"] = self.helper_lines(status)
        if self.attempts and "attempts" not in line:
            # v1.397.0: attempts a turn left without its card (stopped before
            # it, or a crash): what each row last said, never "running".
            from ...harness.attempts import card_from_frames

            card = card_from_frames(self.attempts, cut_off=status == "interrupted")
            if card is not None:
                line["attempts"] = card
        if self.attempts and status == "interrupted" and line.get("error"):
            # v1.397.0 review: an attempts turn a restart or a crash cut off
            # says so in its own words — never "press Retry" (nothing
            # restarts on its own; a finished attempt can still be kept).
            from ...harness.attempts import CUT_OFF_LINE

            line["error"] = CUT_OFF_LINE
            line.pop("errorTitle", None)
        if self.last_plan:
            # v1.374.0: the turn's task list as it last stood (the reply folds it).
            line["plan"] = saved_plan(self.last_plan)
        # `timing` is an EPOCH window on the WALL clock (v1.390.0 review): the
        # reply's own Changes row asks the journal for the rows between
        # `startedAt` and `endedAt` (paneTurnWindow → POST /chat/changes), and
        # those rows are stamped by the wall clock — a window measured on any
        # other clock loses the changes made after the wall clock stepped
        # forward mid-reply (a time sync after the PC wakes). The reply's
        # PRECISE length — the Timeline's axis, the clock every bar's offset
        # is on — rides beside it as `ms`, and marks a line written since the
        # Timeline.
        line["timing"] = {
            "startedAt": int(self.started_at * 1000),
            "firstTokenAt": int(self.first_token_at * 1000) if self.first_token_at else None,
            "endedAt": int(self.wall() * 1000),
            "ms": self.clock.offset(),
        }
        out.append(line)
        return out


def _offset(value: Any) -> "int | None":
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def frame_offset(event: str, data: Any) -> "int | None":
    """When a STORED frame passed, in ms from its reply's start — the offsets
    :class:`~iron_jarvis.harness.timeline.ReplyClock` stamped on it while the
    reply ran (v1.390.0). None for a frame that carries none (words, meta) or
    one stored before the Timeline. Pure."""
    if not isinstance(data, dict):
        return None
    if event == "round":
        return _offset(data.get("start"))
    if event == "tool_call":
        start = _offset(data.get("start"))
        if start is None:
            return None
        return start + (_offset(data.get("ms")) or 0) if data.get("status") == "finished" else start
    if event == "model_call":
        start = _offset(data.get("start"))
        return None if start is None else start + (_offset(data.get("ms")) or 0)
    if event == "helper":
        end = _offset(data.get("end"))
        if end is not None:
            return end
        step = data.get("step")
        if isinstance(step, dict):
            start = _offset(step.get("start"))
            if start is not None:
                return start + (_offset(step.get("ms")) or 0) if step.get("status") == "finished" else start
        return _offset(data.get("start"))
    return None


def replayed_reply_line(turn_id: str, frames: Any, *, started_at: float,
                        status: str = "interrupted") -> "list[dict[str, Any]] | None":
    """The lines a reply a CRASH cut off is given at boot (v1.391.0, the
    Timeline's open item): its STORED frames (``ChatTurnRecord.frames_json``)
    folded by the same :class:`_ReplyWatch` the live reply writer uses, on a
    clock that reads each frame's own stamped offset — so the line keeps the
    steps (with their starts and lengths), the model calls, the helpers, the
    plan, the steer notes and ``timing`` exactly as the running reply drew
    them, and the Timeline draws what ran instead of "times were not kept".

    ``started_at`` — the turn's start (epoch seconds, the record's). The
    line is interrupted (``error`` = ``durable_turns.INTERRUPTED_DETAIL``);
    the call that was in flight is kept as stopped. None when the frames
    carry no offsets at all (a reply stored before the Timeline): the caller
    then writes the line it always wrote. Never raises (None).

    ``status`` (v1.510.0, S2): a turn that FINISHED ("done" | "error" |
    "stopped") but whose line could not be written. Its own end frame is
    folded too, and the lines are exactly what the live writer would have
    written (no line for a turn stopped before a word or a step; an empty
    list then). Untimed frames still give the lines (a finished turn has no
    older line to fall back on)."""
    from ...harness.timeline import ReplyClock

    cut_off = status == "interrupted"
    try:
        now_ms = [0]
        watch = _ReplyWatch()
        watch.started_at = float(started_at)
        watch.wall = lambda: watch.started_at + now_ms[0] / 1000.0
        watch.clock = ReplyClock(watch.started_at, now=lambda: now_ms[0] / 1000.0)
        timed = False
        for frame in frames if isinstance(frames, list) else []:
            if not (isinstance(frame, list) and len(frame) == 2):
                continue
            event, raw = str(frame[0] or ""), frame[1]
            if event in _TERMINAL_EVENTS and cut_off:
                # The cut-off turn's own end (the boot reconcile's, or the
                # shutdown's): it is said by the line's `error`, never folded.
                continue
            try:
                data = json.loads(raw) if isinstance(raw, str) else raw
            except ValueError:
                continue
            off = frame_offset(event, data)
            if off is not None:
                now_ms[0] = max(now_ms[0], off)
                timed = True
            watch.see(event, raw if isinstance(raw, str) else json.dumps(raw))
        if not cut_off:
            return watch.lines(turn_id, status)
        if not timed and not watch.attempts:
            # v1.397.0: an attempts turn's frames carry no offsets, but its
            # rows are what the line must keep (the card, cut off).
            return None
        return watch.lines(turn_id, "interrupted", keep_empty=True)
    except Exception:  # noqa: BLE001 — the boot's rebuild never fails the boot
        log.warning("rebuilding the cut-off reply %s failed", turn_id, exc_info=True)
        return None


#: The plan tool's statuses as the checklist's states (lib/planChecklist).
_PLAN_STATE = {"pending": "waiting", "in_progress": "running", "completed": "done"}


def saved_plan(steps: list[dict[str, str]]) -> dict[str, Any]:
    """A ``plan_update`` step list in the checklist's saved form (the chat's
    ``agentRun.plan``: ``{steps: [{goal, state}], total}``). States are kept
    as the model last reported them; the screen settles a step left waiting
    or working once the turn is over (``lib/planChecklist.settlePlan``)."""
    kept = [
        {"goal": str(st.get("step") or "")[:500], "state": _PLAN_STATE.get(str(st.get("status")), "waiting")}
        for st in steps if str(st.get("step") or "").strip()
    ]
    return {"steps": kept, "total": len(kept)}


def context_receipt(ctx: Any) -> "dict[str, Any] | None":
    """The done frame's ``context`` as the reply line keeps it (v1.374.0): the
    planner's own numbers for this turn — ``window`` (what the model can read
    at once, ``_context_window``), ``used`` (what the planned transcript sent)
    and, from the compaction report, ``tokens`` (what the whole conversation
    needs with nothing left out), ``percent`` (that against the window — the
    figure the Compact offer keys off, ``compaction.SUGGEST_AT``) and
    ``level`` / ``suggest_at``. None when there is no window to measure by."""
    if not isinstance(ctx, dict):
        return None
    out: dict[str, Any] = {}
    for key in ("window", "used", "tokens", "percent", "suggest_at", "auto_at"):
        v = ctx.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            out[key] = int(v)
    if not out.get("window"):
        return None
    if ctx.get("level") in ("ok", "suggest", "auto"):
        out["level"] = ctx["level"]
    if ctx.get("compacted") is True:
        out["compacted"] = True
    # Review (v1.374.0): the planner's window was the app's own safe size (no
    # pin, measurement, catalog or probe knows this model's) — the meter says
    # so instead of calling it the model's limit; and compaction turned OFF
    # in Settings (the remedy off, the reading still true) — no Compact offer,
    # the chat's own rule.
    if ctx.get("window_known") is False:
        out["window_known"] = False
    if ctx.get("disabled") is True:
        out["disabled"] = True
    # v1.415.0: what fills the conversation, part by part (the Session tab's
    # Context drop-down) — kept only in its own shape (``breakdown.clean``).
    from ...context.breakdown import clean as _clean_breakdown

    parts = _clean_breakdown(ctx.get("breakdown"))
    if parts is not None:
        out["breakdown"] = parts
    return out


def _with_helper_plans(engine: Any, lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """v1.374.0: each helper the reply keeps gains its run's PLAN when the run
    planned its work (the decomposed lane): the daemon's own checklist read
    once more now the run is over (``harness/helpers.helper_plan`` — settled),
    in place of the last one its row was sent. BLOCKING (two reads per
    helper, at most ``MAX_SAVED_HELPERS``); a plan that cannot be read keeps
    what the row last showed. Never raises."""
    from ...harness.helpers import helper_plan

    for line in lines:
        for h in line.get("helpers") or []:
            sid = str(h.get("session") or "") if isinstance(h, dict) else ""
            if not sid:
                continue
            plan = helper_plan(engine, sid)
            if plan:
                h["plan"] = plan
    return lines


#: Third plan RB11: while a session's record cannot be written, a reply tries
#: again at most this often (never once per frame: each try can wait on a
#: locked database) — and always once more at its end.
SESSION_WRITE_RETRY_S = 10.0
#: ...and says it in the log at most this often after the first (full) report.
SESSION_WRITE_LOG_S = 60.0
#: The clock of both — a test injects its own.
_session_clock = time.monotonic
#: Third plan RB11: "Allow for this session" answers a reply could not save
#: on its session (build thread id -> tool names), kept for this Iron Jarvis's
#: life: the session's next reply runs with them and writes them
#: (:func:`_restore_unsaved_grants`). On the loop thread only.
_UNSAVED_GRANTS: dict[str, set[str]] = {}
#: Third plan RB11: the words on a reply's last frame when its "Allow for
#: this session" answer could not be saved (beside ``REPLY_NOT_SAVED`` /
#: ``PLAN_NOT_SAVED``). Only what the code then does.
GRANT_NOT_SAVED = (
    "Your “Allow for this session” answer could not be saved to the session. Iron Jarvis keeps it"
    " and saves it with your next message; if Iron Jarvis restarts first, you will be asked again."
)


def _session_write_failed(watch: "_ReplyWatch", thread_id: str, what: str) -> None:
    """Third plan RB11: one failed write of the session's record during a
    reply — the FIRST is logged with its error (the caller's ``exc_info``),
    later ones at most one line per :data:`SESSION_WRITE_LOG_S` with the
    count; the next try waits :data:`SESSION_WRITE_RETRY_S`. Must be called
    from inside the ``except`` (the first report reads the error)."""
    now = _session_clock()
    watch.session_write_fails += 1
    watch.session_write_next = now + SESSION_WRITE_RETRY_S
    if watch.session_write_fails == 1:
        log.warning("%s on build session %s failed; trying again every %.0f s", what, thread_id,
                    SESSION_WRITE_RETRY_S, exc_info=True)
        watch.session_write_logged = now
    elif now - watch.session_write_logged >= SESSION_WRITE_LOG_S:
        log.warning("%s on build session %s still fails (%d tries)", what, thread_id,
                    watch.session_write_fails)
        watch.session_write_logged = now


def _session_write_due(watch: "_ReplyWatch") -> bool:
    """Third plan RB11: may the reply try its session write now — never
    sooner than :data:`SESSION_WRITE_RETRY_S` after one failed (the reply's
    frames go on meanwhile; its end tries anyway)."""
    return not watch.session_write_fails or _session_clock() >= watch.session_write_next


async def _apply_session_changes(engine: Any, thread_id: str, watch: _ReplyWatch) -> None:
    """An approved plan switches the session to act mode and keeps the plan
    (v1.402.0: the act turn then starts BY ITSELF when this turn ends cleanly,
    :func:`run_approved_plan`); an "allow for this conversation" answer is
    kept for the next turns. Off the loop; never raises.

    v1.510.0 (second review S2): an approved plan is cleared from the watch
    only once the session write SUCCEEDED (the grant's rule below): a failed
    write keeps it for the next frame's try, and while it is pending the act
    turn never starts (:func:`plan_run_due`) and the last frame says why.

    Third plan RB11: the reply calls it again only when
    :func:`_session_write_due` (and at its end), and the log says a failure
    once in full, then a line a minute (:func:`_session_write_failed`) —
    never a traceback per frame."""
    failed = False
    setup: dict[str, Any] = {}
    plans_taken = 0
    if watch.approved_plans:
        from ...harness.session_tools import plan_steps

        plans_taken = len(watch.approved_plans)
        text = watch.approved_plans[-1]
        setup["mode"] = None  # act is stored as nothing
        setup["plan"] = {
            "text": text, "steps": plan_steps(text) or list(watch.plan_update_steps),
            "approved_at": utcnow().isoformat(),
        }
    if watch.granted:
        # v1.404.1 review: read and written under ONE lock
        # (S.add_granted_tools) — a helper's grant saved between a separate
        # read and write used to be overwritten.
        try:
            await asyncio.to_thread(S.add_granted_tools, engine, thread_id, list(watch.granted))
        except Exception:  # noqa: BLE001 — "never raises" (Phase 4 review): a
            # busy database here used to escape into recorded_turn and end
            # the live turn mid-stream. The grant stays pending (a later
            # frame tries again); an approved plan above is still written.
            _session_write_failed(watch, thread_id, "saving a grant")
            failed = True
        else:
            watch.granted = []
    if setup:
        try:
            await asyncio.to_thread(S.update, engine, thread_id, setup=setup)
        except Exception:  # noqa: BLE001 — the turn never fails on its session record
            # The approved plan stays pending (a later frame tries again).
            if not failed:
                _session_write_failed(watch, thread_id, "updating the session")
            failed = True
        else:
            # Written (or the session is gone: nothing left to write it to).
            del watch.approved_plans[:plans_taken]
    if not failed and watch.session_write_fails:
        log.info("build session %s written again after %d failed tries", thread_id, watch.session_write_fails)
        watch.session_write_fails = 0


def _keep_unsaved_grants(thread_id: str, watch: "_ReplyWatch") -> None:
    """Third plan RB11: at a reply's END, an "Allow for this session" answer
    still not saved is KEPT in memory for the session's next reply
    (:data:`_UNSAVED_GRANTS`) and said once on the last frame
    (:data:`GRANT_NOT_SAVED`) — never dropped without a word."""
    if not watch.granted:
        return
    _UNSAVED_GRANTS.setdefault(thread_id, set()).update(str(n) for n in watch.granted)
    watch.granted = []
    watch.grant_unsaved = True
    log.warning("a grant of build session %s could not be saved; it is kept for the next reply", thread_id)


async def _restore_unsaved_grants(engine: Any, thread_id: str) -> set[str]:
    """Third plan RB11: the grants a reply of this session could not save
    (:func:`_keep_unsaved_grants`) — written now, at the next reply's start
    (forgotten once written), and returned so that reply runs with them
    either way. Off the loop; never raises."""
    pending = set(_UNSAVED_GRANTS.get(thread_id) or ())
    if not pending:
        return set()
    try:
        await asyncio.to_thread(S.add_granted_tools, engine, thread_id, sorted(pending))
    except Exception:  # noqa: BLE001 — kept for the next try; this reply still has them
        log.warning("saving the kept grants of build session %s failed again", thread_id)
    else:
        left = _UNSAVED_GRANTS.get(thread_id, set()) - pending
        if left:
            _UNSAVED_GRANTS[thread_id] = left
        else:
            _UNSAVED_GRANTS.pop(thread_id, None)
    return pending


#: Frames that END a turn: the account-limit card goes out right BEFORE one.
_TERMINAL_EVENTS = ("done", "error")

#: The receipt's words when a call was sent again without another account's
#: thinking (v1.368.0).
THINKING_DROPPED_NOTE = (
    "This account would not accept the thinking from earlier replies, so the "
    "request was sent again without it."
)


def account_receipt(pin: Any) -> dict[str, Any]:
    """``route.account`` of a build turn that ran on an account: its id and
    NAME (the Iron-Proxy title — never an e-mail), and the note when the call
    was sent again without earlier thinking (v1.368.0)."""
    out: dict[str, Any] = {"id": pin.profile_id, "name": pin.title or ""}
    if getattr(pin, "thinking_dropped", False):
        out["note"] = THINKING_DROPPED_NOTE
    return out


def _with_account(chunk: str, pin: Any) -> str:
    """The ``done`` frame with ``route.account`` added (the receipt names the
    account). Any other chunk, or one that does not parse, passes unchanged."""
    frames = _durable.parse_chunk(chunk)
    if len(frames) != 1 or frames[0][0] != "done":
        return chunk
    try:
        data = json.loads(frames[0][1] or "{}")
    except ValueError:
        return chunk
    if not isinstance(data, dict):
        return chunk
    route = data.get("route") if isinstance(data.get("route"), dict) else {}
    data["route"] = {**route, "account": account_receipt(pin)}
    return _durable.sse("done", data)


#: The second half of a limit's words (the plan's card: nothing is lost).
LIMIT_KEPT = "Your conversation and the work so far are kept."


def limit_words(limit: "dict[str, Any] | None") -> str:
    """The account's own sentence for a limit card: why it cannot serve and
    what to do (wait for the reset, sign it in, or choose another account) —
    the SAME words the pinned lease refused with (``accounts.pinned_words``).
    "" when the card names no provider Iron Jarvis knows."""
    from ...iron_proxy import accounts as _acc

    if not isinstance(limit, dict):
        return ""
    spec = _acc.PROVIDERS.get(str(limit.get("provider") or ""))
    if spec is None:
        return ""
    return _acc.pinned_words(
        spec, str(limit.get("account_name") or "the session's account"),
        str(limit.get("kind") or "other"), limit.get("resets_at"),
    )


def _with_limit_words(chunk: str, limit: "dict[str, Any]") -> str:
    """An ``error`` frame for an account that could not serve, worded by
    Iron Jarvis: ``title`` = :func:`limit_words`, ``fix`` = nothing is lost.
    The generic "pick another model" fix — and Iron-Proxy's "pick without a
    profile id" — would be the wrong advice inside a session the user pinned.
    ``detail`` (the technical text) is unchanged. Any other chunk passes."""
    frames = _durable.parse_chunk(chunk)
    if len(frames) != 1 or frames[0][0] != "error":
        return chunk
    try:
        data = json.loads(frames[0][1] or "{}")
    except ValueError:
        return chunk
    said = limit_words(limit)
    if not isinstance(data, dict) or not said:
        return chunk
    data["title"] = said
    data["fix"] = LIMIT_KEPT
    return _durable.sse("error", data)


#: v1.393.0 (the long-jobs plan's Phase 4): at most this many moves within
#: an account group in a row (since the last turn an account SERVED). A move
#: is made from the cached snapshot, which can be a little behind: an account
#: that turns out to be at its limit too ends the chain on a wait instead of
#: handing the conversation round the group forever.
MAX_GROUP_MOVES = 4


def auto_wait(platform: Any, setup: dict[str, Any], limit: "dict[str, Any] | None") -> "dict[str, Any] | None":
    """The wait a limit card ARMS BY ITSELF (v1.393.0, the long-jobs plan's
    Phase 4, decision 4), or None (the card waits for the user's press, as
    before v1.393.0). The same record "Resume when ready" writes
    (:func:`wait_record`), plus:

    * ``auto`` — armed with no press;
    * ``group`` — the account shares a group with another account of its own
      vendor and the limit is one a takeover answers (``MOVE_KINDS``): the
      wait loop looks AT ONCE for another account of the group to carry on
      with (``next_check_at`` = now), and every pass after that.

    Never when the user turned "Carry on by itself after an account's limit"
    off (``build_auto_resume``) — v1.393.0 review: OFF means NOTHING carries
    on by itself, and a move within a group is a reply carrying on by itself
    (on another account); the card waits for the press, and the wait the
    press arms may then move within the group (the press is the consent).
    Never for an account that cannot come back (``resumable`` False), a
    Local only session, or a card about an account the session no longer
    runs on. Cached reads only; never raises."""
    try:
        from ...harness import build_accounts as BA

        if platform is None or not isinstance(limit, dict) or not limit:
            return None
        if limit.get("resumable") is False or setup.get("local_only") is True:
            return None
        account = str(limit.get("account") or "")
        if not account or account != str(setup.get("account") or ""):
            return None
        cfg = getattr(platform, "config", None)
        if not bool(getattr(cfg, "build_auto_resume", True)):
            return None
        group = ""
        if _may_move(setup, limit):
            group = BA.group_partners(_svc_of(platform), getattr(cfg, "account_groups", None), account)
        wait = wait_record(setup, limit.get("resets_at"))
        wait["auto"] = True
        if group:
            wait["group"] = group
            wait["next_check_at"] = wait["armed_at"]  # the loop looks at once
        return wait
    except Exception:  # noqa: BLE001 — no self-armed wait is the safe answer (the press)
        log.warning("arming a build session's wait by itself failed", exc_info=True)
        return None


def _may_move(setup: dict[str, Any], limit: "dict[str, Any] | None" = None) -> bool:
    """May the session move to another account of its group (v1.393.0)?
    Not under Local only, only for a limit a takeover answers
    (``build_accounts.MOVE_KINDS``), and only while :data:`MAX_GROUP_MOVES`
    is not used up. Whether a group exists is the caller's (it reads the LIVE
    groups)."""
    from ...harness import build_accounts as BA

    if setup.get("local_only") is True:
        return False
    card = limit if isinstance(limit, dict) else setup.get("account_limit")
    kind = str(card.get("kind") or "unknown") if isinstance(card, dict) else "unknown"
    if kind not in BA.MOVE_KINDS:
        return False
    moves = setup.get("account_moves")
    return not (isinstance(moves, int) and moves >= MAX_GROUP_MOVES)


def may_move_in_group(platform: Any, setup: dict[str, Any]) -> bool:
    """Does the wait loop look, on every pass, for another account of the
    session's group to carry its reply on with (:func:`resume_due`'s own
    test)? Its account is in one of the user's groups (read live) and a move
    is allowed (:func:`_may_move`). Next leaps 12-a review 5: one rule, read
    by ``routes/night.settle_running`` too — a phone task's wait the group
    may still end is never stopped for a reset days away. Pure."""
    from ...harness import build_accounts as BA

    account = str(setup.get("account") or "")
    groups = getattr(getattr(platform, "config", None), "account_groups", None) or {}
    return bool(account) and _may_move(setup) and BA.group_of(groups, account) is not None


async def _keep_account_limit(engine: Any, thread_id: str, turn_id: str,
                              limit: "dict[str, Any] | None", *, done: bool,
                              platform: Any = None, served_calls: bool = False) -> None:
    """The RECORD half of a turn's account outcome: keep the session's limit
    card across a reload (``setup.account_limit``) — or clear it (and a
    "Resume when ready" wait) when a turn on the account was served. Written
    BEFORE the turn's terminal frame reaches anyone (v1.369.0 review), so a
    client that reads the session the moment the turn ends sees the card.

    v1.393.0 (the long-jobs plan's Phase 4): with ``platform``, a card the
    account can come back from ARMS ITS WAIT BY ITSELF in the same write
    (:func:`auto_wait`) — the screen's one re-read shows the waiting card.

    v1.393.0 review: ``served_calls`` — the account answered at least one
    model call of this turn before its limit. The moves within a group in a
    row (:data:`MAX_GROUP_MOVES`) count only accounts that failed at once (a
    snapshot a little behind); an account that did work SERVED, so the chain
    starts again — a long job through a group of accounts keeps moving.
    Off the loop; never raises."""
    try:
        if limit:
            record = {
                **{k: v for k, v in limit.items() if v is not None},
                "at": utcnow().isoformat(), "turn_id": turn_id,
            }
            changes: dict[str, Any] = {"account_limit": record}
            if served_calls:
                changes["account_moves"] = None
            if platform is not None:
                row = await asyncio.to_thread(S.get_row, engine, thread_id)
                if row is not None and getattr(row, "archived_at", None) is None:
                    setup = _setup_of(row)
                    if served_calls:
                        setup.pop("account_moves", None)
                    wait = auto_wait(platform, setup, limit)
                    if wait is not None and guarded_turn(await asyncio.to_thread(S._messages, row), turn_id):
                        # 26-d review round 3: a turn started under the
                        # guarded posture (a check fix, a settle, an overnight
                        # answer) never arms the wait that would carry it on
                        # by itself — the card waits for the user.
                        wait = None
                    # Third plan G19 (contract point 3): a reply the user
                    # stopped never arms the wait that would carry it on by
                    # itself — the card waits for the user's own press.
                    if wait is not None and not await asyncio.to_thread(stop_was_asked, engine, turn_id):
                        changes["account_wait"] = wait
            await asyncio.to_thread(S.update, engine, thread_id, setup=changes)
        elif done:
            # The account served the turn (it finished, or the user's own turn
            # ran on it and then failed for another reason or was stopped):
            # the card goes, and so does a "Resume when ready" wait (the user
            # carried on themselves — a later continuation would answer a
            # question nobody asked). v1.393.0: and the count of moves within
            # its group (an account served: the next limit may move again).
            row = await asyncio.to_thread(S.get_row, engine, thread_id)
            setup = _setup_of(row) if row is not None else {}
            if setup.get("account_limit") or setup.get("account_wait") or setup.get("account_moves"):
                await asyncio.to_thread(S.update, engine, thread_id, setup={
                    "account_limit": None, "account_wait": None, "account_moves": None,
                })
    except Exception:  # noqa: BLE001 — the turn never fails on its session record
        log.warning("recording build session %s's account limit failed", thread_id, exc_info=True)


async def _publish_account_limit(platform: Any, thread_id: str, title: str,
                                 limit: "dict[str, Any]", *, waiting: bool) -> None:
    """``build.account_limit`` for the bell. v1.393.0: ``waiting`` — the
    reply waits for the reset and carries on BY ITSELF (a self-armed wait):
    news, not a question (there is nothing to press)."""
    bus = getattr(platform, "event_bus", None)
    if bus is None:
        return
    from ...core.events import EventType
    from ...harness.council_hosts import notice_fields

    # Next leaps 23-c (review 1): a council host's notice opens the Build ›
    # Code session it serves (``council_hosts.notice_fields``).
    where, session_id = await asyncio.to_thread(notice_fields, platform.engine, thread_id, title)
    await bus.publish(EventType.BUILD_ACCOUNT_LIMIT, {
        **where,
        "account_name": limit.get("account_name") or "",
        "vendor": limit.get("vendor") or "",
        "kind": limit.get("kind") or "",
        "resets_at": limit.get("resets_at"),
        "waiting": bool(waiting),
    }, session_id=session_id)


async def _announce_account_limit(platform: Any, thread_id: str, limit: "dict[str, Any]") -> None:
    """The NEWS half of a limit: refresh the cached account snapshot (so the
    chip and the list say "Limit reached" at once instead of at the next watch
    cycle) and tell the bell. Runs AFTER the terminal frame — Iron-Proxy is
    never waited on before the user sees the turn end. Off the loop; never
    raises.

    v1.393.0 (ONE notice per outcome): a limit whose wait looks for another
    account of the GROUP is said by the wait loop instead — "carried on with
    <B>" when it moves (``build.resumed``), or this same limit when nothing in
    the group can serve — never both."""
    engine = platform.engine
    try:
        svc = _svc_of(platform)
        if svc is not None and hasattr(svc, "refresh_accounts"):
            await asyncio.to_thread(svc.refresh_accounts)
        row = await asyncio.to_thread(S.get_row, engine, thread_id)
        setup = _setup_of(row) if row is not None else {}
        wait = setup.get("account_wait") if isinstance(setup.get("account_wait"), dict) else None
        if wait is not None and wait.get("account") != limit.get("account"):
            wait = None
        if wait is not None and wait.get("group") and not wait.get("told"):
            # The group's move is still to be looked for: the loop speaks.
            return
        await _publish_account_limit(
            platform, thread_id, getattr(row, "title", "") or "", limit,
            waiting=bool(wait is not None and wait.get("auto")),
        )
    except Exception:  # noqa: BLE001 — the turn never fails on its session record
        log.warning("announcing build session %s's account limit failed", thread_id, exc_info=True)


def finished_notice_outcome(status: str, done: Any = None, fin: Any = None) -> str:
    """How the bell, the tray and the phone say a long reply ENDED: "done" |
    "limit" | "needs_you" | "choose" | "failed" (the ``outcome`` of ``build.turn_finished``, the
    one field ``comm/notifier.build_finished_title``, the desktop app and the
    dashboard's bell read). Pure; junk reads as no.

    Third plan RB10: a reply cut short was announced "Your coding session
    finished". Now:

    * cut off — at the model's length limit (``truncated``), or a model call
      cut off mid-answer and not recovered (``route.cut_off``) — is
      "failed": "Your coding session could not finish";
    * stopped at its step limit or at the session's reply limit (minutes or
      dollars, ``cap``) — the work is not done and waits for the user's Keep
      going — is "limit": "Your coding session stopped at its limit and
      needs you";
    * a reply whose own finish check found failing tests or open points
      (``harness/night.finish_needs_you``) did finish: "needs_you";
    * every other reply that ended on its ``done`` frame is "done".

    The same marks the reply line keeps (``truncated``, ``stepLimit``,
    ``capMet``) and that :func:`plan_run_due` reads as "not clean". The cut
    is read through the ONE reading (``harness/reply_end.cut_short``, fourth
    review CS1).

    Fourth review CS3: an ATTEMPTS turn ends on its card, never on its done
    frame's own marks — the same reading the night uses
    (``attempts.card_reading``): "choose" when one or more attempts
    finished (C-CS-3: "Your attempts are ready: choose the one to keep"; the
    user picks one), "failed" when none did."""
    if status != "done":
        return "failed"
    d = done if isinstance(done, dict) else {}
    from ...harness import attempts as _attempts

    if _attempts.LINE_KEY in d:
        reading = _attempts.card_reading(d.get(_attempts.LINE_KEY))
        return "choose" if reading is not None and reading["state"] == _attempts.READ_NEEDS_YOU else "failed"
    from ...harness.reply_end import cut_short

    if cut_short(d):
        return "failed"
    if isinstance(d.get("step_limit"), dict) or isinstance(d.get("cap"), dict):
        return "limit"
    from ...harness.night import finish_needs_you

    return "needs_you" if finish_needs_you(fin) else "done"


async def _announce_turn_finished(platform: Any, thread_id: str, turn_id: str, status: str,
                                  seconds: float, *, fin: "dict[str, Any] | None" = None,
                                  done: "dict[str, Any] | None" = None) -> None:
    """``build.turn_finished`` (v1.374.0) for a long turn that ended: the
    session's title, how long it took and how it ended ("done" | "failed" |
    "needs_you"). The bell says it (unless the user is looking at that
    session); "This PC" stays quiet for it (``comm/notifier.bell_pings``).
    Never raises.

    ``fin`` (v1.503.0, north-star 3.6): the reply's saved finish record. A
    reply that ended but whose own check found failing tests or points of
    the request still open is ``needs_you`` — the night shift's reading
    (``harness/night.finish_needs_you``), never "finished" over it.

    ``done`` (third plan RB10): the reply's ``done`` frame — a reply cut at
    its length, its step limit or its reply limit is never "finished"
    (:func:`finished_notice_outcome`)."""
    try:
        bus = getattr(platform, "event_bus", None)
        if bus is None:
            return
        from ...core.events import EventType

        from ...harness.council_hosts import notice_fields

        outcome = finished_notice_outcome(status, done, fin)
        row =await asyncio.to_thread(S.get_row, platform.engine, thread_id)
        # Next leaps 23-c (review 1): a council host's notice opens the Build ›
        # Code session it serves, by that session's title.
        where, session_id = await asyncio.to_thread(
            notice_fields, platform.engine, thread_id,
            (getattr(row, "title", "") or "") if row is not None else "",
        )
        await bus.publish(EventType.BUILD_TURN_FINISHED, {
            **where,
            "turn_id": turn_id,
            "seconds": int(seconds),
            "outcome": outcome,
        }, session_id=session_id)
    except Exception:  # noqa: BLE001 — the turn never fails on its notice
        log.warning("announcing build session %s's finished turn failed", thread_id, exc_info=True)


async def _announce_turn_stalled(platform: Any, thread_id: str, turn_id: str,
                                 notice: dict[str, Any]) -> None:
    """``build.turn_stalled`` (v1.392.0): ONE per stall episode of a Build
    reply (``harness/stall``) — the session's title, the live line's own
    sentence and the step "Stop the step" would stop. The bell says it
    unless the user is looking at that session; "This PC" stays quiet for it
    (``comm/notifier.bell_pings``). Never raises."""
    try:
        bus = getattr(platform, "event_bus", None)
        if bus is None:
            return
        from ...core.events import EventType
        from ...harness.council_hosts import notice_fields

        row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
        # Next leaps 23-c (review 1): a council host's notice opens the Build ›
        # Code session it serves.
        where, session_id = await asyncio.to_thread(
            notice_fields, platform.engine, thread_id,
            (getattr(row, "title", "") or "") if row is not None else "",
        )
        payload: dict[str, Any] = {
            **where,
            "turn_id": turn_id,
            "words": str(notice.get("words") or ""),
            "minutes": notice.get("minutes"),
        }
        if isinstance(notice.get("step"), dict):
            payload["step"] = notice["step"]
        await bus.publish(EventType.BUILD_TURN_STALLED, payload, session_id=session_id)
    except Exception:  # noqa: BLE001 — the turn never fails on its notice
        log.warning("announcing build session %s's stall failed", thread_id, exc_info=True)


async def _note_account_limit(platform: Any, thread_id: str, turn_id: str,
                              limit: "dict[str, Any] | None", *, done: bool) -> None:
    """Both halves at once (:func:`_keep_account_limit` then
    :func:`_announce_account_limit`). Off the loop; never raises."""
    await _keep_account_limit(platform.engine, thread_id, turn_id, limit, done=done, platform=platform)
    if limit:
        await _announce_account_limit(platform, thread_id, limit)


def _turn_served(pin: Any, status: str) -> bool:
    """Did the session's account SERVE this turn (a pinned lease succeeded)?
    Then the card and any "Resume when ready" wait are over — whether the turn
    finished, failed for another reason, or the user stopped it. A turn cut
    off by a shutdown ("interrupted") keeps the wait (v1.368.0 review)."""
    return status == "done" or (
        pin is not None and status in ("error", "stopped") and bool(getattr(pin, "leased", None))
    )


#: v1.510.0 (second review S2): the words on a turn's last frame when its
#: reply line could not be written to the session (twice). Only what the code
#: then does: the reply's kept conversation is not deleted, and the boot step
#: ``sessions.reconcile_unsaved_replies`` writes the line from the turn's
#: stored frames.
REPLY_NOT_SAVED = (
    "This reply could not be saved to the session. It will be put back when Iron Jarvis next starts."
)
#: v1.510.0 (S2): the words on a turn's last frame when the plan the user
#: approved could not be saved to the session (the session stays in Plan and
#: the act turn is not started, :func:`plan_run_due`).
PLAN_NOT_SAVED = (
    "The plan you approved could not be saved to the session, so the work did not start and the"
    " session is still on Plan. Ask again to carry it out."
)
#: v1.510.0 (S2): how long the reply-line write waits before its one retry
#: (in its worker thread, never on the event loop).
REPLY_SAVE_RETRY_S = 1.0
#: The wait itself — a test injects its own (no real wait in a test).
_pause_before_retry = time.sleep


def _append_reply_lines(engine: Any, thread_id: str, turn_id: str, lines: list[dict[str, Any]]) -> bool:
    """Write a turn's end lines, trying ONCE more after
    :data:`REPLY_SAVE_RETRY_S` (v1.510.0, S2). True when they are on the
    session — or there is no session to keep them (deleted meanwhile).
    BLOCKING (the pause runs in the caller's worker thread); never raises."""

    def _settled() -> bool:
        # A write that committed but answered "not ok" is never written
        # twice; a session that is gone has nothing to put back.
        try:
            row = S.get_row(engine, thread_id)
        except Exception:  # noqa: BLE001 — cannot tell: not settled
            return False
        return row is None or S.has_turn_reply(row, turn_id)

    for attempt in range(2):
        if attempt:
            if _settled():
                return True
            _pause_before_retry(REPLY_SAVE_RETRY_S)
        try:
            if S.append_lines(engine, thread_id, lines).get("ok"):
                return True
        except Exception:  # noqa: BLE001 — told below, never raised
            log.warning("writing the reply of build session %s failed", thread_id, exc_info=True)
    return _settled()


def _with_save_notes(chunk: str, watch: "_ReplyWatch") -> str:
    """The terminal ``done`` / ``error`` frame with ``not_saved`` — the plain
    sentence(s) of what could not be kept on the session (v1.510.0, S2): the
    reply line (:data:`REPLY_NOT_SAVED`) and/or an approved plan
    (:data:`PLAN_NOT_SAVED`). Any other chunk, or nothing to say, passes."""
    said = [s for s, on in ((REPLY_NOT_SAVED, watch.reply_unsaved), (PLAN_NOT_SAVED, bool(watch.approved_plans)),
                            (GRANT_NOT_SAVED, watch.grant_unsaved))
            if on]
    if not said:
        return chunk
    frames = _durable.parse_chunk(chunk)
    out: list[str] = []
    changed = False
    for event, raw in frames:
        if event in _TERMINAL_EVENTS:
            try:
                data = json.loads(raw or "{}")
            except ValueError:
                data = None
            if isinstance(data, dict):
                data["not_saved"] = " ".join(said)
                out.append(_durable.sse(event, data))
                changed = True
                continue
        out.append(_durable.sse(event, raw))
    return "".join(out) if changed else chunk


def _metered(data: str) -> float:
    """One ``model_call`` frame's METERED dollars: its usage's ``cost_usd``,
    never a subscription's list-price equivalent (0.0 when unknown). Pure."""
    try:
        frame = json.loads(data or "{}")
    except ValueError:
        return 0.0
    usage = frame.get("usage") if isinstance(frame, dict) else None
    if not isinstance(usage, dict) or usage.get("list_price_equivalent") is True:
        return 0.0
    cost = usage.get("cost_usd")
    if isinstance(cost, bool) or not isinstance(cost, (int, float)):
        return 0.0
    return max(0.0, float(cost))


async def _pay_watched(frames: Any, engine: Any, thread_id: str, turn_id: str, by: str, provider: str,
                       model: str, base: float = 0.0):
    """26-d review: a turn Iron Jarvis runs by itself on a model billed per
    use, listed in ``harness/night_pay``. Its frames pass through unchanged;
    each billed call's metered cost is noted as it comes; when the turn ends,
    what it spent is written where the month's pay-per-use figure reads it
    (``attempt_spend``, ``attempt`` = who started it) and the turn leaves the
    list — BEFORE its task ends, so the next turn of a run is given what is
    left after it. ``base``: what the reply's part cut off by a restart had
    spent (never written: that part never ended)."""
    from ...harness import attempt_spend as _spend
    from ...harness import night_pay as NP

    spent = max(0.0, float(base or 0.0))
    if spent:
        NP.note(turn_id, spent)

    def keep(dollars: float) -> None:
        _spend.record(engine, thread_id=thread_id, turn_id=turn_id, attempt=str(by or "")[:20],
                      provider=provider, model=model, cost_usd=dollars)

    try:
        async with contextlib.aclosing(frames) as inner:
            async for chunk in inner:
                if "model_call" in chunk:
                    for event, data in _durable.parse_chunk(chunk):
                        if event == "model_call":
                            spent += _metered(data)
                    NP.note(turn_id, spent)
                yield chunk
    finally:
        with contextlib.suppress(BaseException):
            await asyncio.shield(asyncio.to_thread(NP.end, turn_id, keep))


async def _record_turn_end(engine: Any, thread_id: str, turn_id: str, watch: "_ReplyWatch",
                           status: str, pin: Any, platform: Any) -> None:
    """What a turn's END writes on the session: the reply line (plus any steer
    notes), then the account outcome's record. Never raises.

    v1.510.0 (S2): the write's answer is READ. It is tried once more after a
    short pause; still failing, ``watch.reply_unsaved`` is set — the turn's
    last frame says so (:func:`_with_save_notes`) and its kept conversation is
    not deleted. A helper plan that cannot be read never skips the write: the
    lines go without it.

    Third plan RB11: a conversation grant still not saved is tried once more
    (unless a try just failed) and then KEPT for the session's next reply and
    said on the last frame (:func:`_keep_unsaved_grants`)."""
    if (watch.granted or watch.approved_plans) and _session_write_due(watch):
        await _apply_session_changes(engine, thread_id, watch)
    _keep_unsaved_grants(thread_id, watch)
    lines = watch.lines(turn_id, status)
    if lines:
        if watch.helpers:
            try:
                lines = await asyncio.to_thread(_with_helper_plans, engine, lines)
            except Exception:  # noqa: BLE001 — the reply is written without them
                log.warning("reading the helper plans of build session %s failed", thread_id, exc_info=True)
        try:
            saved = await asyncio.to_thread(_append_reply_lines, engine, thread_id, turn_id, lines)
        except Exception:  # noqa: BLE001 — "never raises"
            log.warning("writing the reply of build session %s failed", thread_id, exc_info=True)
            saved = False
        if not saved:
            watch.reply_unsaved = True
            log.warning("the reply %s of build session %s could not be saved; it is put back at the next start",
                        turn_id, thread_id)
        else:
            # Next leaps 28-a: a reply that changed files is one piece of the
            # folder's coding record (its finish check's verdict as
            # ``checked``). Off the loop; a record never fails the reply.
            mine = next((ln for ln in lines if isinstance(ln, dict) and ln.get("role") == "assistant"
                         and ln.get("turnId") == turn_id), None)
            if mine is not None:
                from ...harness import scoreboard as _SB

                if _SB.reply_changed(mine):
                    with contextlib.suppress(Exception):
                        await asyncio.to_thread(_SB.note_chat_reply, engine, thread_id, turn_id, mine,
                                                manager=getattr(platform, "providers", None))
    served = _turn_served(pin, status)
    if pin is not None and platform is not None and (watch.account_limit or served):
        # v1.393.0 review: a billed model call (or streamed words) this turn
        # means the account served it before any limit it met.
        served_calls = bool(watch.clock.calls) or watch.first_token_at is not None
        await _keep_account_limit(engine, thread_id, turn_id, watch.account_limit, done=served,
                                  platform=platform, served_calls=served_calls)


#: v1.391.0: the frames that PARK a reply on the user (an approval card — a
#: plan approval is one —, its own question, an app's question or model
#: request), and the frames that answer them. A reply parked on the user when
#: the app stops is never resumed by itself.
_ASK_EVENTS = ("approval", "ask_user", "mcp_elicitation", "mcp_sampling")
_ANSWER_EVENTS = ("approval_resolved", "mcp_resolved")
#: v1.391.0 review: a HELPER's own question is drawn on its row of the reply
#: (``harness/helpers.HelperCall``: a ``helper`` frame whose ``ask`` names the
#: card, ``ask: null`` once it is answered, ``ended`` when the helper is
#: over). The reply waits on the user through it exactly as through its own
#: card, so it parks the reply too.
_HELPER_EVENT = "helper"
_HELPER_OVER = ("done", "failed", "stopped")
#: v1.397.0: an ATTEMPT's approval card is drawn on its row of the card
#: (``harness/attempts``: an ``attempt`` frame whose ``ask`` names it, ``ask:
#: null`` once answered, a final state when the attempt is over) — it parks
#: the reply on the user exactly as a helper's does.
_ATTEMPT_EVENT = "attempt"
_ATTEMPT_OVER = ("done", "failed", "stopped", "limit")


def _asks_after(open_asks: set[str], parsed: "list[tuple[str, str]]") -> bool:
    """Fold a chunk's ask / answer frames into ``open_asks`` (ids) and say
    whether the reply is parked on the user now. Pure apart from the set."""
    for event, data in parsed:
        if (event not in _ASK_EVENTS and event not in _ANSWER_EVENTS and event != _HELPER_EVENT
                and event != _ATTEMPT_EVENT):
            continue
        try:
            frame = json.loads(data or "{}")
        except ValueError:
            continue
        aid = str(frame.get("id") or "") if isinstance(frame, dict) else ""
        if not aid:
            continue
        if event in (_HELPER_EVENT, _ATTEMPT_EVENT):
            key = f"{event}:{aid}"
            if "ask" in frame:
                ask = frame.get("ask")
                if isinstance(ask, dict) and ask.get("id"):
                    open_asks.add(key)
                else:
                    open_asks.discard(key)
            over = _HELPER_OVER if event == _HELPER_EVENT else _ATTEMPT_OVER
            if frame.get("ended") or frame.get("state") in over:
                open_asks.discard(key)
        elif event in _ASK_EVENTS:
            open_asks.add(aid)
        else:
            open_asks.discard(aid)
    return bool(open_asks)


def _parks_or_answers(parsed: "list[tuple[str, str]]") -> bool:
    """Does this chunk hold a frame that can park the reply on the user or
    end such a wait (:func:`_asks_after` reads only these)?"""
    return any(ev in _ASK_EVENTS or ev in _ANSWER_EVENTS or ev in (_HELPER_EVENT, _ATTEMPT_EVENT)
               for ev, _ in parsed)


def plan_run_due(watch: "_ReplyWatch") -> bool:
    """Did this turn approve a plan AND end cleanly, so its act turn starts
    by itself (v1.402.0)? Clean = a ``done`` frame (never an error, a Stop or
    a cut-off), not cut at its length, its step limit or its cap, no account
    limit, and nothing the user wrote after the approval (a steer note, or
    one the model never read). Pure.

    v1.510.0 (S2): never while the approval is still pending — its session
    write failed, so the session is still in Plan (``watch.approved_plans``
    is cleared only once it is written)."""
    if not watch.plan_approved or watch.steered_after_plan or watch.approved_plans:
        return False
    done = watch.done
    if done is None or watch.error is not None or watch.account_limit:
        return False
    from ...harness.reply_end import cut_short

    if cut_short(done) or done.get("step_limit") or done.get("cap"):
        return False
    if done.get("unread_steers"):
        return False
    return True


def plan_run_low_trust(watch: "_ReplyWatch") -> str:
    """The trust reason an approved plan's act turn starts with: ""
    (full trust) unless the plan turn itself ended at LOW trust (its ``done``
    frame says so), then :data:`PLAN_RUN_LOW_TRUST` (v1.402.0 review). Pure."""
    done = watch.done or {}
    trust = str(done.get("trust") or "full").strip().lower()
    return PLAN_RUN_LOW_TRUST if trust != "full" else ""


def keeps_failed_record(watch: "_ReplyWatch") -> bool:
    """v1.422.0 (Wave 2, B1): does a reply that ENDED ON AN ERROR keep its
    rounds for "Continue from where it stopped"? Yes, except: a safety
    refusal (the same conversation is declined again — Rewind is its way
    out), a reply that ended on an account's limit card (Resume when ready /
    Choose account are its way out), and a "try this on several models"
    turn (its card keeps each attempt). Pure."""
    err = watch.error
    if err is None or watch.done is not None:
        return False
    if str(err.get("fix_kind") or "") == "refusal":
        return False
    if watch.account_limit or watch.attempts:
        return False
    return True


async def recorded_turn(engine: Any, thread_id: str, turn_id: str, frames: Any, *,
                        pin: Any = None, platform: Any = None, no_limit: bool = False,
                        record: Any = None, account_move: "dict[str, Any] | None" = None,
                        local_only: bool = False):
    """``frames`` (the lane's SSE iterator), passed through unchanged, with
    the session kept up to date: an approved plan and a conversation grant
    land as they happen, and the reply line (plus any steer notes) is written
    when the turn ends — done, failed, stopped, or cut off by a shutdown.

    v1.368.0: ``pin`` — the turn's ONE account (``iron_proxy.pin``). When it
    could not serve (parked, needs sign-in), a typed ``account_limit`` frame
    goes out right BEFORE the turn's last frame and the card is kept on the
    session; the ``done`` frame's ``route.account`` names the account.

    v1.384.0: ``no_limit`` — the turn ran with no step limit, so a step limit
    it meets is the safety stop (kept on the reply line's ``stepLimit``).

    v1.391.0: ``record`` — the turn's kept conversation
    (``harness.reply_record.ReplyRecord``, the lane saves it): marked
    ``waiting`` while a card or a question parks the reply on the user, and
    DELETED when the turn ends — done, failed or stopped. A turn cut off by a
    shutdown keeps it, for the next boot to carry the reply on; a resumed
    turn's line says so (``resumedFrom``).

    v1.422.0 (Wave 2 "Never lose work", B1): a turn that FAILED keeps it too —
    moved to the failed key the boot never reads (:func:`keeps_failed_record`
    says which failures) BEFORE the reply line is written, so the line can say
    ``canContinue`` and the screen offers "Continue from where it stopped".

    R0.2: ``local_only`` — the turn ran under Local only; its reply line says
    so (``localOnly``), whatever its end."""
    watch = _ReplyWatch()
    watch.no_limit = bool(no_limit)
    watch.local_only = local_only is True
    watch.resumed_from = str(getattr(record, "resumed_from", "") or "")
    watch.resume_kind = str(getattr(record, "resume_kind", "") or "restart")
    # v1.423.0 (Wave 3 lane D, item 5): the reply's LIVE trust — a reply the
    # user stops after it went to low trust says so on its line.
    watch.trust_now = getattr(record, "trust_now", None)
    # v1.393.0: a turn that carries the reply on with another account of the
    # group names both accounts on its line.
    watch.account_move = dict(account_move) if isinstance(account_move, dict) and account_move else None
    open_asks: set[str] = set()
    # v1.392.0 (never stalls silently, the long-jobs plan's Phase 3): ten
    # minutes with no frame and no tool output is said on the live line and
    # in the bell, once per episode — never while the reply waits on the user
    # (the card is the notice). `harness/stall`.
    from ...harness import stall as _stall
    from ...providers.hold import current_hold

    # v1.392.0 review: a silent model is NAMED — the turn's held model (the
    # driver task runs inside `start_build_turn`'s hold) until a model call
    # says who answered.
    _held = current_hold()

    def _step_deadline(name: str) -> "float | None":
        # v1.392.0 review: the deadline the registry puts on this step (the
        # lane passes `chat_tool_deadline` to every call; a tool that waits on
        # a person or runs a whole helper is exempt). Read live, like the lane.
        if platform is None:
            return None
        from ..chat_turn import chat_tool_deadline

        deadline = chat_tool_deadline(platform)
        if deadline is None:
            return None
        registry = getattr(platform, "registry", None)
        tool = registry.get(name) if registry is not None else None
        if tool is not None and getattr(tool, "deadline_exempt", False):
            return None
        return deadline

    stall_watch = _stall.StallWatch(
        parked=lambda: bool(open_asks),
        provider=_held.provider if _held is not None else "",
        manager=getattr(platform, "providers", None) if platform is not None else None,
        step_deadline=_step_deadline,
    )

    async def _announce_stall(notice: dict[str, Any]) -> None:
        if platform is not None:
            await _announce_turn_stalled(platform, thread_id, turn_id, notice)

    status = "stopped"
    limit_sent = False
    # THE END IS WRITTEN BEFORE IT IS SAID (v1.369.0 review). The reply line
    # and the account's limit card land on the session BEFORE the terminal
    # frame is passed on: the screen re-reads the session the moment it sees
    # `done` / `error`, and a write that ran after that frame (it used to sit
    # in the finally) was a race the screen lost — the card the stream had
    # just shown vanished on the re-read. ONE write per turn: the finally
    # awaits the same task when the frame was seen (a cancel during the
    # shielded write keeps it running), and starts it otherwise.
    ending: "asyncio.Future[None] | None" = None

    def end(st: str) -> "asyncio.Future[None]":
        nonlocal ending
        if ending is None:
            ending = asyncio.ensure_future(
                _record_turn_end(engine, thread_id, turn_id, watch, st, pin, platform),
            )
        return ending

    try:
        async with contextlib.aclosing(_stall.watched(frames, stall_watch, announce=_announce_stall)) as _frames:
            async for chunk in _frames:
                parsed = _durable.parse_chunk(chunk)
                terminal = any(ev in _TERMINAL_EVENTS for ev, _ in parsed)
                if pin is not None and terminal:
                    # Third plan G19 (RB2): the pin is shared with every side
                    # call of the reply (a helper, the finish check, a
                    # summary), and a limit one of them met is left on it. It
                    # is the REPLY's limit only when the reply did not finish:
                    # a reply that ended normally never gets a limit card, nor
                    # the wait that would later carry finished work on.
                    limit = pin.limit if not any(ev == "done" for ev, _ in parsed) else None
                    if limit and not limit_sent:
                        limit_sent = True
                        card = {**limit, "turn_id": turn_id}
                        watch.account_limit = card
                        yield _durable.sse("account_limit", card)
                    if limit:
                        chunk = _with_limit_words(chunk, limit)
                    chunk = _with_account(chunk, pin)
                    parsed = _durable.parse_chunk(chunk)
                # v1.390.0 (the Timeline): a frame the reply's clock stamps
                # (a step, a model call, a helper) goes on WITH its offsets —
                # the page draws the running reply from the numbers the line
                # will keep. Every other frame passes byte for byte.
                stamped_frames: "list[str] | None" = None
                for k, (event, data) in enumerate(parsed):
                    stamped = watch.see(event, data)
                    if stamped is not None and stamped_frames is None:
                        stamped_frames = [_durable.sse(e, d) for e, d in parsed[:k]]
                    if stamped_frames is not None:
                        stamped_frames.append(_durable.sse(event, stamped if stamped is not None else data))
                if stamped_frames is not None:
                    chunk = "".join(stamped_frames)
                if _parks_or_answers(parsed):
                    # v1.391.0: parked on the user (or answered) — on the
                    # record BEFORE the card reaches anyone, so a crash while
                    # it waits never resumes the reply by itself. v1.392.0:
                    # kept for every turn — the stall watch reads it too.
                    parked_now = _asks_after(open_asks, parsed)
                    if record is not None:
                        await record.set_waiting(parked_now)
                if (watch.approved_plans or watch.granted) and (terminal or _session_write_due(watch)):
                    # Third plan RB11: spaced after a failure; the end tries anyway.
                    await _apply_session_changes(engine, thread_id, watch)
                if terminal and watch.done is not None and plan_run_due(watch):
                    # v1.402.0: AN APPROVED PLAN RUNS — marked due BEFORE the
                    # terminal frame goes out, so the screen's re-read after
                    # `done` knows the act turn is coming and follows it. A
                    # NIGHT task's turn never starts one (its own loop settles
                    # the task when the turn ends).
                    from ...harness import night as _night_plan

                    if _night_plan.current() is None:
                        _PLAN_RUNS[thread_id] = {
                            "from": turn_id, "taken": False,
                            "low_trust": plan_run_low_trust(watch),
                        }
                if terminal and watch.done is None and watch.error is not None and record is not None \
                        and keeps_failed_record(watch):
                    # v1.422.0 (B1): A FAILED REPLY KEEPS ITS ROUNDS — moved
                    # off the key the boot's resume pass reads (it is never
                    # carried on by itself), BEFORE the line is written.
                    watch.can_continue = bool(await asyncio.shield(record.keep_failed()))
                if terminal and (watch.done is not None or watch.error is not None):
                    await asyncio.shield(end("done" if watch.done is not None else "error"))
                    # v1.510.0 (S2): what could not be kept on the session
                    # (the reply line, an approved plan) is said on this frame.
                    chunk = _with_save_notes(chunk, watch)
                yield chunk
        status = "done" if watch.done is not None else "error" if watch.error is not None else "stopped"
    except asyncio.CancelledError:
        # Third plan G19 (RB5): a reply whose END was seen (its done / error
        # frame, already written to the session) is that end whatever cancels
        # it after — a shutdown in the moment after the save never leaves a
        # kept copy the next start would carry on again.
        status = "done" if watch.done is not None else "error" if watch.error is not None else "interrupted"
        raise
    except Exception as exc:  # noqa: BLE001 — re-raised; TurnLogs._drive logs it
        # The lane broke OUTSIDE its own error handling (it yields its own
        # errors as frames). The log gets an error frame from the driver;
        # the transcript must say so too, never end on the question with no
        # reply at all (Phase 4 review — "a turn never ends empty").
        if watch.done is None and watch.error is None:
            watch.error = {"detail": plain_failure("The reply stopped on an internal error.", exc)}
        status = "error"
        raise
    finally:
        # The reply line and the account outcome's record: already written
        # when the terminal frame went out; else (stopped, cut off, broken)
        # written now. A turn the account SERVED (a pinned lease succeeded)
        # clears the card and any "Resume when ready" wait; a turn the
        # account parked keeps its own card; a turn cut off by a shutdown
        # ("interrupted") keeps the wait (v1.368.0 review, `_turn_served`).
        with contextlib.suppress(BaseException):
            await asyncio.shield(end(status))
        if status == "done" and isinstance(watch.done, dict) and watch.done.get("stopped") is True:
            # Fourth review CS3 (R14): an ATTEMPTS turn that was stopped still
            # ends on its done frame (its card says how each attempt ended,
            # and its line is already written); the frame says it was
            # stopped. From here on it is a stopped turn: no "finished"
            # notice, never noted as finished work, and the Stop closes the
            # session's agent browser as for any reply.
            status = "stopped"
        # v1.391.0: a turn that ENDED (done, failed, stopped) is never resumed:
        # its kept conversation goes. A turn a shutdown cut off keeps it.
        # v1.422.0 (B1): a FAILED turn whose rounds were kept for "Continue
        # from where it stopped" keeps them (under the failed key).
        # v1.510.0 (S2): a reply whose line could not be written keeps its
        # record too — the next start writes the line from the turn's stored
        # frames (`sessions.reconcile_unsaved_replies`), and the boot's resume
        # pass then drops the record (the turn was not cut off).
        if record is not None and status != "interrupted" and not watch.can_continue \
                and not watch.reply_unsaved:
            with contextlib.suppress(BaseException):
                await asyncio.shield(record.forget())
        # v1.376.0 (part 2, Phase 5) DECISION: a Stop CLOSES the session's
        # agent browser (harness/page_browser) — a Stop never leaves an action
        # running or a browser process behind, also when it lands while the
        # model is thinking (an action under way was already closed by the
        # tool itself). The next turn opens a fresh one; the pane keeps the
        # last view. Off the loop; a no-op when no browser is open.
        if status == "stopped":
            from ...harness import page_browser as _page_browser

            if _page_browser.BROWSERS.is_open(S.session_id_for(thread_id)):
                with contextlib.suppress(BaseException):
                    await asyncio.shield(asyncio.to_thread(
                        _page_browser.close_for_stop, S.session_id_for(thread_id),
                    ))
        # The news (snapshot refresh + the bell) after the frame: Iron-Proxy
        # is never waited on before the user sees the turn end.
        if pin is not None and platform is not None and watch.account_limit:
            with contextlib.suppress(BaseException):
                await asyncio.shield(_announce_account_limit(platform, thread_id, watch.account_limit))
        # v1.374.0 (part 2, Phase 3): a turn that ran longer than a minute and
        # ENDED (done or failed) is told to the bell — ONCE, after its reply
        # line is written (the notice opens a session that already shows it).
        # Never for a turn the user stopped or a shutdown cut off, and never
        # beside an account's limit card (that card is the same news).
        # v1.399.0 (night shift N2): never for a NIGHT task's turn — the
        # night's ONE Last night summary says how each task ended (one notice
        # per night, never one per task; the tray would otherwise toast each).
        from ...harness import night as _night_shift

        elapsed = time.time() - watch.started_at
        if (
            platform is not None and status in ("done", "error") and not watch.account_limit
            and elapsed > FINISH_NOTICE_AFTER_S and _night_shift.current() is None
        ):
            # v1.503.0 (north-star 3.6): the reply's own finish record rides
            # along, so a "done" reply whose check failed says "needs you".
            from ...harness.finish import saved_record as _saved_finish

            _fin = _saved_finish(watch.done.get("finish")) if isinstance(watch.done, dict) else None
            with contextlib.suppress(BaseException):
                await asyncio.shield(
                    _announce_turn_finished(platform, thread_id, turn_id, status, elapsed, fin=_fin,
                                            done=watch.done)
                )
        # v1.370.0 (Phase 7): the EXPERIENCE LIBRARY notes a turn that
        # FINISHED; the session is reflected on ONCE it has been idle (one
        # model call per idle period over every noted turn — never one per
        # turn: on a Claude Code or Codex plan it spends the user's limits).
        # It never delays or fails the turn.
        if status == "done" and platform is not None:
            from ...harness import library as _library

            with contextlib.suppress(Exception):
                _library.note_turn_finished(platform, thread_id, turn_id)


# --------------------------------------------------------------------------- #
# starting a build turn (the route, "Choose account", "Resume when ready")
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# an approved plan runs (v1.402.0)
# --------------------------------------------------------------------------- #


def plan_run_pending(thread_id: str) -> bool:
    """Is an approved plan's act turn due or starting for this session? (The
    session view says so, so the screen waits for it and follows it.)"""
    return thread_id in _PLAN_RUNS


def plan_run_refusal(engine: Any, thread_id: str, from_turn: str) -> str:
    """Why the approved plan of turn ``from_turn`` is NOT carried out by
    itself, in plain words, or "" when it is (v1.402.0). BLOCKING.

    Never when the session is gone or archived, back in plan mode (the user
    switched it), waiting on its account, or when the user sent a message
    after the plan turn's question; and only while the plan turn's reply is
    on the session and is not a failure."""
    row = S.get_row(engine, thread_id)
    if row is None:
        return "its session is gone"
    if getattr(row, "archived_at", None) is not None:
        return "its session is archived"
    if S.mode_of(row) == S.MODE_PLAN:
        return "the session is in plan mode"
    setup = _setup_of(row)
    if setup.get("account_wait") or setup.get("account_limit"):
        return "it waits on its account"
    messages = S._messages(row)
    idx = _question_index(messages, from_turn)
    if idx is None:
        return "its plan is no longer in the session"
    if _newer_message(messages, idx):
        return "a newer message was sent"
    try:
        queued = json.loads(getattr(row, "queued_json", "") or "[]")
    except (TypeError, ValueError):
        queued = []
    if isinstance(queued, list) and any(isinstance(q, dict) for q in queued):
        # The user wrote while the plan turn ran (Ctrl+Enter): their message
        # goes out after it instead (the screen sends the queue).
        return "a message is waiting to be sent"
    reply = next((
        m for m in messages[idx + 1:]
        if m.get("role") == "assistant" and m.get("turnId") == from_turn
    ), None)
    if reply is None or reply.get("error"):
        return "the plan turn did not finish"
    return ""


async def run_approved_plan(d: Any, thread_id: str, from_turn: str) -> Any:
    """START the act turn of the plan the user approved in turn ``from_turn``
    (v1.402.0) — EXACTLY ONCE per approval: the pending entry is TAKEN in one
    step on the loop (a second call finds it taken and starts nothing), then
    :func:`plan_run_refusal` checks again, then :func:`start_build_turn` runs
    it as a daemon carry-on (``continuation``: the hidden :data:`PLAN_RUN_TEXT`
    question) with everything a turn of this session gets — its account pin,
    model hold, branch, Local only. A turn already running (the user's own
    message got there first) means nothing starts here. Publishes ONE
    ``autonomy.nudged`` (``plan_run``). Returns the new turn's log, or None.

    ``started_by`` is a PERSON: the user's Allow, seconds ago, is the press
    (like a launch button) — so Emergency stop, which holds back work that
    starts on its own, does not hold it, and it is not listed as unattended."""
    entry = _PLAN_RUNS.get(thread_id)
    if not entry or entry.get("from") != from_turn or entry.get("taken"):
        return None
    entry["taken"] = True
    platform = d.platform
    try:
        why = await asyncio.to_thread(plan_run_refusal, platform.engine, thread_id, from_turn)
        if why:
            log.info("not carrying out the approved plan of session %s: %s", thread_id, why)
            return None
        new_turn = "bt_" + secrets.token_hex(8)
        # v1.402.0 review: a plan turn that went to low trust hands its act
        # turn low trust (passed only when set: the turn is otherwise started
        # exactly as before).
        low = str(entry.get("low_trust") or "")
        # v1.434.0 (Wave 2, F review): the screen the plan was asked from
        # (stamped by `_after_turn_task`) — the act turn carries out that
        # person's message, so a per-device setting it changes lands there.
        device = str(entry.get("device_id") or "")
        try:
            lg = await start_build_turn(
                d, thread_id, PLAN_RUN_TEXT, new_turn, continuation=True,
                # v1.417.0 (C1.6): the user's Allow is the press — Accept
                # edits / Auto stay as they chose them.
                pressed=True,
                **({"low_trust": low} if low else {}),
                **({"device_id": device} if device else {}),
            )
        except SessionBusy:
            return None  # the user's own message is starting or running
        except HTTPException as exc:
            log.info("the approved plan of session %s did not start: %s", thread_id, exc.detail)
            return None
        except Exception:  # noqa: BLE001 — a failed start leaves the session as it was
            log.warning("starting the approved plan of session %s failed", thread_id, exc_info=True)
            return None
        from ...core.nudges import PLAN_RUN, note_nudge

        await note_nudge(
            getattr(platform, "event_bus", None), PLAN_RUN,
            thread_id=thread_id, turn_id=new_turn, from_turn=from_turn,
        )
        return lg
    finally:
        if _PLAN_RUNS.get(thread_id) is entry:
            _PLAN_RUNS.pop(thread_id, None)


def _after_turn_task(d: Any, thread_id: str, turn_id: str, task: Any, *, device_id: str = "") -> None:
    """A Build turn's task ENDED (its log is no longer running): start the
    act turn of a plan it approved (:data:`_PLAN_RUNS`), or forget a due plan
    whose turn did not end cleanly after all. Runs on the loop, in the
    context of whoever started the turn (never the turn's own pin / hold).
    Never raises.

    v1.434.0 (Wave 2, F review): ``device_id`` — the screen the plan turn was
    asked from; stamped on the due plan so its act turn carries it."""
    try:
        entry = _PLAN_RUNS.get(thread_id)
        if not entry or entry.get("from") != turn_id or entry.get("taken"):
            return
        from .chat import _turn_logs

        lg = _turn_logs(d).get(turn_id)
        if task.cancelled() or lg is None or lg.status != "done":
            _PLAN_RUNS.pop(thread_id, None)
            return
        if device_id:
            entry["device_id"] = device_id
        t = asyncio.ensure_future(run_approved_plan(d, thread_id, turn_id))
        _PLAN_TASKS.add(t)
        t.add_done_callback(_PLAN_TASKS.discard)
    except Exception:  # noqa: BLE001 — a turn's end never fails on this
        log.warning("starting an approved plan of session %s failed", thread_id, exc_info=True)
        _PLAN_RUNS.pop(thread_id, None)


# --------------------------------------------------------------------------- #
# a session with no folder (v1.379.0)
# --------------------------------------------------------------------------- #

NO_FOLDER_NO_BRANCH = (
    "A session with no folder is not in a repository, so it cannot work on a branch of its own."
)
#: The title a folderless session's own folder takes when its first message
#: has no words to name it (a picture alone, a skill alone).
WORK_FOLDER_TITLE = "Coding session"


def _work_folder_title(text: str) -> str:
    """The first words of the first message — the folder's name after its
    date, like the chat's own work folder (``documents/workfolder``)."""
    words = " ".join(str(text or "").split())
    if words.startswith("/"):
        # "/review app.py" names a folder "review app.py", not "/review…".
        words = words.lstrip("/")
    return words[:60] or WORK_FOLDER_TITLE


def make_work_folder(platform: Any, thread_id: str, text: str) -> tuple[str, bool]:
    """The OWN folder of a session started with no folder: made now under the
    chat files folder (``<chat files>/<YYYY-MM-DD> <first words>``, the
    v1.244.0 rule — where the user finds what the agent made) and kept on the
    session (first wins: a folder another turn made meanwhile is used, and
    this one removed). Answers ``(folder, made_now)``. Raises ``OSError`` when
    it cannot be made. BLOCKING."""
    from ...documents.workfolder import make_chat_workfolder

    root = platform.config.chat_files_dir
    made = make_chat_workfolder(root, _work_folder_title(text), [], platform.config.home / "uploads")
    path = str(made["path"])
    kept = S.set_work_folder(platform.engine, thread_id, path)
    if kept != path:
        _remove_if_empty(path)
        return kept, False
    return path, True


def _has_content(row: Any) -> bool:
    """v1.412.0 review: the session holds something the user made — a
    message, or a message waiting to be sent."""
    import json as _json

    if S._messages(row):
        return True
    try:
        queued = _json.loads(getattr(row, "queued_json", "") or "[]")
    except ValueError:
        return True  # unreadable: never assume it is empty
    return bool(queued)


def _remove_if_empty(path: str) -> bool:
    """Remove ``path`` when it is an EMPTY folder (never anything inside it).
    True when it was removed. Never raises."""
    import os

    try:
        p = S.resolved_folder(path)
        if p and os.path.isdir(p) and not os.listdir(p):
            os.rmdir(p)
            return True
    except OSError:
        pass
    return False


def _make_again(path: str) -> bool:
    """Make a session's OWN folder again at ``path`` when the user removed it
    — only while the folder above it is still there (an unplugged drive or a
    moved chat files folder is NOT a removed folder: nothing is made, and the
    turn is refused in words). True when it was made now. BLOCKING."""
    import os

    try:
        p = S.resolved_folder(path)
        if not p or os.path.isdir(p) or os.path.lexists(p):
            return False
        if not os.path.isdir(os.path.dirname(p)):
            return False
        os.mkdir(p)
        return True
    except OSError:
        return False


def drop_empty_work_folder(platform: Any, thread_id: str) -> bool:
    """A session with no folder that is archived or deleted takes its OWN
    folder with it when that folder is still EMPTY (nothing was made there);
    one holding files is kept — the user's files are never touched. Only a
    folder inside the chat files folder, and only when no other session works
    in it (a branched session shares its origin's). The session forgets it,
    so a later turn makes a new one. BLOCKING; never raises."""
    try:
        row = S.get_row(platform.engine, thread_id)
        if row is None or not S.is_folderless(row):
            return False
        folder = S.folder_of(row)
        if not folder:
            return False
        from ...core.fs_policy import _canonical, _within

        try:
            root = _canonical(str(platform.config.chat_files_dir))
            inside = _within(_canonical(folder), root)
        except Exception:  # noqa: BLE001 — an unreadable path is not ours to remove
            return False
        if not inside or S.folder_users(platform.engine, folder, besides=thread_id):
            return False
        if _remove_if_empty(folder):
            S.set_work_folder(platform.engine, thread_id, None)
            return True
    except Exception:  # noqa: BLE001 — archive and delete never fail on this
        log.warning("removing build session %s's empty folder failed", thread_id, exc_info=True)
    return False


def folder_skill_rows(platform: Any, layer_folder: Any, folder: Any) -> tuple[list[dict[str, Any]], str]:
    """The "/" menu's FOLDER skills (BLOCKING: stats and small reads): the
    harness layer's skills of ``layer_folder`` (only a VALID layer's; an
    invalid one offers none and the note says why), then (v1.417.0, skill
    parity, ``skills/native``) the skills ``folder`` brings for the
    harnesses — ``.claude/skills``, ``.agents/skills``, ``.grok/skills``,
    ``.opencode/skills``, ``.pi/skills`` from it up to the repository root —
    marked ``kind: "project"`` (the box sends them as ``skill``; the lane
    finds them in the folder). One a skill of the library or the harness
    layer shares a name with is not offered (Claude Code: personal before
    project); ``user-invocable: false`` is never offered. One list for a
    session's box and for the new-session box."""
    from ...harness.picked_skill import folder_skills
    from ...skills.native import project_skills

    try:
        known = set(platform.registry.names())
    except Exception:  # noqa: BLE001 — the validator then skips tool names
        known = None
    skills, note = folder_skills(layer_folder, known_tools=known)
    reg = getattr(platform, "skills", None)
    taken = {str(s.get("name", "")).lower() for s in skills}
    for sk in project_skills(folder):
        if sk.name.lower() in taken or not sk.user_invocable:
            continue
        if reg is not None and reg.get(sk.name) is not None:
            continue
        taken.add(sk.name.lower())
        skills.append({
            "name": sk.name, "description": sk.description, "kind": "project",
            "argument_hint": sk.argument_hint,
        })
    return skills, note


def command_rows(platform: Any, folders: list[str]) -> tuple[list[dict[str, Any]], str]:
    """Claude Code's own custom "/" commands for ``folders`` (BLOCKING,
    cached): the personal ones, each folder's ``.claude/commands``, every
    enabled plugin's, and a plugin's skills under ``<plugin>:<skill>``.
    Names, descriptions and hints only (``harness/claude_commands``)."""
    from ...harness import claude_commands as CC

    found = CC.discover(folders, registry=getattr(platform, "skills", None))
    return [c.row() for c in found.commands] + [s.row() for s in found.skills], found.note


def command_folders(row: Any) -> list[str]:
    """The folders whose ``.claude/commands`` a session's "/" offers: its
    working folder, and (v1.375.0) the folder the user picked when it works
    in a worktree. A folderless session's own folder counts once made."""
    return list(dict.fromkeys(f for f in (S.folder_of(row), S.checkout_of(row)) if f))


class SessionBusy(Exception):
    """The session already has a turn running (or starting)."""


class WaitEnded(Exception):
    """A "Resume when ready" continuation found its wait gone when it was
    about to start: the user cancelled it, chose another account, or another
    pass took it. Nothing was started."""


class ResumeGone(Exception):
    """v1.391.0: a reply a restart cut off could not be carried on — its kept
    conversation is gone (another resume took it, it was never kept, it went
    over its cap) or its question is no longer in the transcript. Nothing was
    started; the reply keeps its Retry."""


#: Third plan RB7: a reply's question that could not be WRITTEN to the
#: session (the session is there; the database refused the write). Nothing
#: started and nothing was removed: a "Resume when ready" wait and its card
#: stay, and the page puts the words back in the box.
QUESTION_NOT_SAVED = (
    "Your message could not be saved to the session, so nothing was started. Try sending it again."
)


async def _not_started(gen: Any, engine: Any, resume: Any, resume_turn: str, turn_id: str,
                       resume_failed: bool) -> None:
    """Third plan RB7: a reply whose question was not saved does not start —
    its lane is closed, and a cut-off or failed reply's kept rounds this
    start had already TAKEN (``reply_record.claim`` moved them to this turn's
    key) go back where they were, so the next start or the user's "Continue
    from where it stopped" still finds them. Never raises."""
    with contextlib.suppress(Exception):
        await gen.aclose()
    if resume is None or not resume_turn:
        return
    from ...harness import reply_record as RR

    back = RR.failed_run_id_for(resume_turn) if resume_failed else RR.run_id_for(resume_turn)
    with contextlib.suppress(Exception):
        await asyncio.to_thread(RR._move_failed, engine, RR.run_id_for(turn_id), back)  # noqa: SLF001


def _listed(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _question_index(messages: "list[dict[str, Any]]", turn_id: str) -> "int | None":
    """Where turn ``turn_id``'s question line is (never a steer note)."""
    return next((
        i for i, m in enumerate(messages)
        if m.get("role") == "user" and m.get("turnId") == turn_id and not m.get("steer")
    ), None)


def _newer_message(messages: "list[dict[str, Any]]", idx: int) -> bool:
    """Did the user send a message after the question at ``idx`` (one of
    theirs: never a steer note, never the daemon's own carry-on)?"""
    return any(
        m.get("role") == "user" and not m.get("steer") and not m.get("continuation")
        for m in messages[idx + 1:]
    )


#: 26-d review round 3: the question line's key naming who started a turn
#: under the guarded posture (``night.GUARDED_STARTERS``; written only then).
GUARDED_KEY = _night_rules.GUARDED_KEY
#: ...and why a carry-on by itself of such a turn does not start (a restart's
#: pass logs it; an account's wait ends with it on the session's limit card).
GUARDED_CARRY_ON = (
    "Iron Jarvis started this reply by itself, to fix failing checks, settle a clash with the main branch or answer "
    "review comments, so it is never carried on by itself. Send a message to carry on."
)
#: 26-d review round 4: ...and when the reply a carry-on is for is not such a
#: turn, but Iron Jarvis started one AFTER it (carrying on would run that
#: turn's outside words under the session's own posture). The start gate
#: below keeps such a turn from starting while a reply waits; this is the
#: true sentence should one have started anyway.
GUARDED_AFTER = (
    "Iron Jarvis started a reply of its own after this one, to fix failing checks, settle a clash with the main "
    "branch or answer review comments, so this one is no longer carried on by itself. Send a message to carry on."
)
#: 26-d review round 4: why a turn Iron Jarvis starts by itself under the
#: guarded posture (``night.GUARDED_STARTERS``) does not start now — a reply of
#: the session still waits to be carried on (:func:`reply_waits`). Review
#: round 5: true for every kind of waiting reply (a wait armed for the
#: account's reset, a card only the person's press carries on, a reply a
#: restart cut off) and promising no later start: each door looks BEFORE it
#: does anything and says this in its own words (``night_settle.
#: REPLY_WAITS_WORDS``, ``ci_watch.ANSWER_REPLY_WAITS_WORDS``); the checks
#: watch and the overnight pass say nothing and look again later.
REPLY_WAITS = (
    "A reply in this session is waiting to be carried on, so Iron Jarvis did not start a reply of its own in it."
)


def guarded_turn(messages: "list[dict[str, Any]]", turn_id: str = "") -> str:
    """26-d review round 3: who started, under the guarded posture, the turn
    a carry-on would carry on — turn ``turn_id``'s question line (a restart's
    resume, the reply an account's wait was armed for: :func:`wait_turn_of`),
    or with no id the session's NEWEST question — read from its
    :data:`GUARDED_KEY`; "" when a person, the night or a carry-on started it
    (``night.guarded_by``). Pure."""
    return _night_rules.guarded_by(messages, turn_id)


def wait_turn_of(setup: dict[str, Any]) -> str:
    """26-d review round 4: the reply an account's wait carries on — the turn
    of the session's limit card (``account_limit.turn_id``) while the card is
    of the session's account; "" when that is not known (then the newest
    question is read). Pure."""
    card = setup.get("account_limit")
    if isinstance(card, dict) and card.get("account") == setup.get("account"):
        return str(card.get("turn_id") or "")
    return ""


def guarded_refusal(messages: "list[dict[str, Any]]", turn_id: str) -> str:
    """26-d review round 4: why a carry-on of turn ``turn_id`` (a restart's
    resume, the reply a wait was armed for; "" = the newest question) is not
    started by itself, or "": :data:`GUARDED_CARRY_ON` when a guarded starter
    began THAT turn, :data:`GUARDED_AFTER` when one began a newer turn. A
    person's wait is never ended in words about another reply. Pure."""
    if guarded_turn(messages, turn_id):
        return GUARDED_CARRY_ON
    if turn_id and guarded_turn(messages):
        return GUARDED_AFTER
    return ""


def reply_waits(d: Any, thread_id: str, row: Any = None) -> bool:
    """26-d review round 4: does a reply of this session still WAIT TO BE
    CARRIED ON, so that no turn Iron Jarvis starts by itself under the guarded
    posture may start over it? Either

    * it waits on its account (``night.reply_waits_on_account``: a "Resume
      when ready" wait, or the limit card of a reply that may still be carried
      on) — the rule :func:`resume_refusal` and :func:`plan_run_refusal` read;
    * or the boot's resume pass has not run yet (``build_resume_done``) and a
      reply of the session a restart cut off is kept for it (``reply_record``,
      not one this process runs; one parked on the user is never carried on) —
      the rule the night's own tasks wait on (``routes/night.settle_running``).

    BLOCKING. Unreadable records count as waiting (the starter looks again
    later); never raises."""
    from ...harness import reply_record as RR

    try:
        if row is None:
            row = S.get_row(d.platform.engine, thread_id)
            if row is None:
                return False
        setup = _setup_of(row)
        messages = S._messages(row) if setup.get("account_limit") and not setup.get("account_wait") else []
        if _night_rules.reply_waits_on_account(setup, messages):
            return True
        if getattr(d.platform, "build_resume_done", False):
            return False
        from .chat import _turn_logs

        logs = _turn_logs(d)
        return any(
            str(r.get("thread_id") or "") == thread_id and not r.get("waiting")
            and logs.get(str(r.get("turn_id") or "")) is None
            for r in RR.kept(d.platform.engine)
        )
    except Exception:  # noqa: BLE001 — unknown: the starter waits and looks again
        log.warning("reading whether a reply of build session %s waits failed", thread_id, exc_info=True)
        return True


def _person_question(row: Any) -> str:
    """BLOCKING (the transcript's JSON): the newest question the PERSON wrote
    in the session — never a steer note, never Iron Jarvis's own hidden
    carry-on — i.e. what a carry-on they pressed carries out (R2.15: read for
    "show me it works"). "" when there is none."""
    for m in reversed(S._messages(row)):
        if m.get("role") == "user" and not m.get("steer") and not m.get("continuation"):
            return str(m.get("content") or "")
    return ""


def _resume_root(messages: "list[dict[str, Any]]", idx: int) -> int:
    """The ORIGINAL question of a chain of restart carry-ons (v1.391.0
    review): from the question line at ``idx``, follow ``resumedFrom`` back
    to the first reply's own question — each line is looked for only ABOVE
    the one that names it, so a chain always ends. ``idx`` when the line is
    not a carry-on."""
    seen: set[str] = set()
    while 0 <= idx < len(messages):
        # v1.422.0 (B1): a continue the user pressed after an error
        # (``continuedFrom``) chains back the same way.
        prev = str(messages[idx].get("resumedFrom") or messages[idx].get("continuedFrom") or "")
        if not prev or prev in seen:
            break
        seen.add(prev)
        j = _question_index(messages[:idx], prev)
        if j is None:
            break
        idx = j
    return idx


def _resume_inputs(platform: Any, row: Any, turn_id: str, *,
                   failed: bool = False) -> "dict[str, Any] | None":
    """What carrying on turn ``turn_id`` needs (v1.391.0), or None when it
    cannot be: the session's history BEFORE that turn's question (the
    standing summary's rule — a summary that covers the question leaves
    nothing to rebuild), the turn's own kept conversation (its question
    first; every call with no result answered — ``harness.reply_record.
    load``), and what rode the question (files that still exist, the skill
    when it is still there). BLOCKING (transcript + ledger reads)."""
    import os

    from ...harness import compact as _compact
    from ...harness import reply_record as RR
    from ..chat_turn import _MAX_ATTACHMENTS

    messages = S._messages(row)
    idx = _question_index(messages, turn_id)
    if idx is None or _newer_message(messages, idx):
        # v1.391.0 review: the boot pass checked for a newer message
        # (:func:`resume_refusal`) a moment ago, in another step; the user's
        # own message can land in between — read it again HERE, on the row
        # this turn is built from.
        return None
    # v1.391.0 review: a reply cut off AGAIN while it carried on — its question
    # line is the boot's hidden "carry on" (``resumedFrom``), and its kept
    # conversation already starts with the ORIGINAL question and that reply's
    # rounds. The history ends before the original question (else the model
    # read the question twice, with the first cut reply's words between as a
    # reply of their own), and the files and the skill that rode it come from
    # the original question's line (the carry-on line has none).
    idx = _resume_root(messages, idx)
    standing = _compact.standing(S._setup(row))
    start = _compact.boundary(messages, standing) if standing is not None else 0
    if start > idx:
        return None
    # v1.422.0 (B1): ``failed`` — the list a reply that ENDED ON AN ERROR
    # kept for "Continue from where it stopped" (its own key).
    # v1.422.0 review: a failed reply's list only for the session that kept
    # it (a branch copies the failed line, turn id and all).
    loaded = RR.load(platform.engine, turn_id, getattr(platform, "registry", None),
                     since=RR.started_at(platform.engine, turn_id), failed=failed,
                     session_id=S.session_id_for(row.id) if failed else "")
    if not loaded:
        return None
    question = messages[idx]
    files = [
        p for p in _listed(question.get("attachmentPaths")) + _listed(question.get("filePaths"))
        if isinstance(p, str) and p.strip() and os.path.isfile(p)
    ]
    skill = str(question.get("skill") or "").strip()
    source = str(question.get("skillSource") or "")
    skills = getattr(platform, "skills", None)
    # v1.417.0: "yours" includes a skill of the session folder's own
    # (``.claude/skills``, ``.agents/skills`` … — ``skills/native.find``).
    from ...skills.native import find as _find_skill

    yours = skill if (skill and source != "folder"
                      and _find_skill(skills, skill, S.folder_of(row)) is not None) else ""
    playbook = ""
    folder_skill = skill if skill and source == "folder" else ""
    if folder_skill:
        from ...harness.picked_skill import read_playbook

        try:
            known = set(platform.registry.names())
        except Exception:  # noqa: BLE001
            known = None
        try:
            playbook = read_playbook(S.layer_folder_of(row), folder_skill, known_tools=known) or ""
        except Exception:  # noqa: BLE001 — a skill that went is left out, never a refusal
            playbook = ""
        if not playbook.strip():
            folder_skill, playbook = "", ""
    # v1.422.0 review: a FAILED reply that ran at low trust is continued at
    # low trust (its kept rounds hold what lowered it).
    low = ""
    if failed:
        line = next((
            m for m in messages
            if m.get("role") == "assistant" and m.get("turnId") == turn_id
        ), None)
        if isinstance(line, dict) and str(line.get("trust") or "") == "low":
            low = CONTINUE_LOW_TRUST
    # ...and the kept record says so too (written with the rounds): a reply a
    # RESTART cut off has no error line, only its record.
    if not low and RR.low_trust_of(platform.engine, turn_id, failed=failed):
        low = CONTINUE_LOW_TRUST if failed else RESTART_LOW_TRUST
    return {
        "low_trust": low,
        "history": S.history_of(messages[start:idx], last_work=True),
        "summary": _compact.render(standing["summary"]) if standing is not None else "",
        "question": loaded[0],
        "tail": loaded[1:],
        "attachments": files[:_MAX_ATTACHMENTS],
        "skill": yours,
        "folder_skill": folder_skill,
        "playbook": playbook,
        # v1.392.0 (decision 8): the reply carried on counts from its ORIGINAL
        # question — when it was asked, and what its cut-off part(s) cost.
        "origin_at": question.get("at"),
        "spent_usd": spent_since(messages, idx),
        # v1.392.0 review: and how long those part(s) RAN — the time cap
        # counts the reply's own running time, never the hours Iron Jarvis
        # was off between the cut-off and this boot.
        "ran_s": ran_since(messages, idx),
    }


def ran_since(messages: "list[dict[str, Any]]", idx: int) -> float:
    """How long the replies after the question at ``idx`` RAN, in seconds —
    the cut-off part(s) of a reply carried on after a restart (v1.392.0
    review): each line's own running length (``timing.ms``, the Timeline's —
    a crash's line is rebuilt with it at boot), else its ``endedAt -
    startedAt``; a line with neither counts nothing. Never raises."""
    total = 0.0

    def _num(v: Any) -> "float | None":
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None

    for m in messages[idx + 1:]:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        timing = m.get("timing")
        if not isinstance(timing, dict):
            continue
        ms = _num(timing.get("ms"))
        if ms is None:
            a, b = _num(timing.get("startedAt")), _num(timing.get("endedAt"))
            ms = (b - a) if a is not None and b is not None and b >= a else None
        if ms is not None:
            total += ms / 1000.0
    return max(0.0, total)


def spent_since(messages: "list[dict[str, Any]]", idx: int) -> float:
    """What the replies after the question at ``idx`` already cost — the
    cut-off part(s) of a reply carried on after a restart (v1.392.0): each
    line's billed model calls (``calls[].usage.cost_usd``, the Timeline's —
    list-price equivalent included, the receipt's figure), else its usage.
    Never raises."""
    total = 0.0
    for m in messages[idx + 1:]:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        calls = m.get("calls") if isinstance(m.get("calls"), list) else []
        priced = [
            c["usage"]["cost_usd"] for c in calls
            if isinstance(c, dict) and isinstance(c.get("usage"), dict)
            and isinstance(c["usage"].get("cost_usd"), (int, float))
            and not isinstance(c["usage"].get("cost_usd"), bool)
        ]
        if priced:
            total += float(sum(priced))
            continue
        usage = m.get("usage")
        if isinstance(usage, dict) and isinstance(usage.get("cost_usd"), (int, float)) \
                and not isinstance(usage.get("cost_usd"), bool):
            total += float(usage["cost_usd"])
    return max(0.0, total)


def _command_rule(row: Any, setup: "dict[str, Any]", started: Any, continuation: bool) -> Any:
    """v1.381.0: this turn's :class:`~iron_jarvis.harness.command_shell.
    TurnRule` (None = nothing to ask about). BLOCKING (parses the transcript
    for a continuation): called through ``asyncio.to_thread``. A transcript
    that cannot be read is no continuation of anything — the recorded lines
    still apply."""
    from ...harness import command_shell as _cmd_shell

    messages: list[Any] = []
    if continuation and started is None:
        try:
            messages = S._messages(row)
        except Exception:  # noqa: BLE001
            messages = []
    return _cmd_shell.rule_for_turn(setup, messages, started=started, continuation=continuation)


async def start_build_turn(d: Any, thread_id: str, text: str, turn_id: str, *,
                           attachments: "list[str] | None" = None,
                           preview_url: str = "",
                           skill: str = "",
                           files: "list[str] | None" = None,
                           folder_skill: str = "",
                           command: str = "",
                           continuation: bool = False,
                           resume_of: "dict[str, Any] | None" = None,
                           resume_turn: str = "",
                           resume_failed: bool = False,
                           account_move: "dict[str, Any] | None" = None,
                           started_by: str = "person",
                           pressed: bool = False,
                           model_note: str = "",
                           low_trust: str = "",
                           on_night_note: Any = None,
                           device_id: str = "",
                           allow_cloud_once: str = "",
                           comments: "list[dict[str, Any]] | None" = None,
                           forecast_line: "dict[str, Any] | None" = None) -> Any:
    """Start ONE named, daemon-owned build turn and return its ``TurnLog``
    (follow it with ``lg.follow()``; nobody has to). The question is written
    when the turn starts, the reply when it ends (:func:`recorded_turn`).
    ``continuation``: the daemon's own "carry on" question (the transcript
    marks it). Raises :class:`SessionBusy`, or ``HTTPException`` in words
    (404 no session, 409 archived / folder / account unreachable, 400 a lane
    refusal).

    v1.368.0: the turn runs on the session's ONE account (:func:`turn_account`)
    — an :class:`~iron_jarvis.iron_proxy.pin.AccountPin` is armed while the
    turn's driver task is created (the task copies the context), so every
    lease in the turn is a pinned pick of that account and the router holds
    the turn on its provider.

    ``resume_of`` (the wait loop only): the "Resume when ready" wait this
    continuation answers. It is TAKEN — checked and removed with the old
    limit card in one locked write — right before the question is written,
    so a Cancel or a Choose account that landed while the account was being
    re-checked starts nothing (:class:`WaitEnded`), and the continuation's
    own limit card can never be wiped by a clear that ran after it.

    v1.373.0 (part 2, Phase 2): ``skill`` — a skill picked with "/" rides the
    turn as ``ChatBody.skill`` (the lane's eager check refuses an unknown one
    with a 404 before anything is written or asked of a model); ``files`` —
    files picked with "@", checked to be inside the session's folder
    (``harness/sessions.folder_files``; 400 in words otherwise), then read
    like attachments; ``folder_skill`` — a skill of the folder's own harness
    layer (``harness/picked_skill``; 404 in words when the folder's valid
    layer has none by that name). The question line records them
    (``skill``, ``filePaths``).

    v1.379.0: ``command`` — one of Claude Code's own custom commands
    (``harness/claude_commands``), typed ``/<command> <text>``: ``text`` is
    its arguments; the command's file is expanded Claude Code's way and sent
    as the message (its ``@`` files ride as "@" files when they pass the
    folder's checks; its shell lines are NEVER run by the app — the model is
    told to run them with its own shell tool). The question line shows what
    was typed and keeps the expansion for later turns (``commandText``). A
    skill alone is a message too (its words: ``sessions.SKILL_ALONE``). A
    session with no folder makes its own folder now, at its first turn
    (:func:`make_work_folder`); a turn that then does not start leaves no
    empty folder behind.

    v1.391.0: ``resume_turn`` (the boot's resume pass only) — carry on the
    reply of turn ``resume_turn`` that a restart cut off, from its kept
    conversation (:func:`_resume_inputs`): the history before its question
    is planned like any turn's, its question and its own rounds (each call
    that was running answered) follow, then ONE note saying it was resumed.
    Everything a turn of this session gets — the account pin, the model
    hold, the branch's folder, Local only, the command rule (a continuation)
    — it gets HERE, never on a second path. The kept conversation is TAKEN
    (``reply_record.claim``) right before the question line is written: of
    two resumes of one turn exactly one starts (:class:`ResumeGone`). The
    question line is a hidden continuation with ``resumedFrom``.

    v1.393.0 (the long-jobs plan's Phase 4): ``account_move`` (the wait loop
    only, with ``resume_of``) — ``{"patch": <account_patch's own changes>,
    "line": {from, fromName, to, toName, group}}``: carry the reply on with
    ANOTHER account of the same group. The turn runs on that account (its
    pin, its provider — the same vendor, so the same model); the patch lands
    in the SAME locked write that takes the wait (``take_wait(then=)``), so a
    Cancel, a Choose account or the user's own message that landed meanwhile
    moves nothing and starts nothing. The question line and the reply line
    keep ``accountMove``.

    v1.398.0 (night shift N1): ``started_by`` — who started this turn: a
    person (``"person"``, every route), or Iron Jarvis by itself (``"night"``
    a night task, ``"wait"`` Resume when ready / a move within a group,
    ``"restart"`` a reply carried on after a restart). A turn Iron Jarvis
    starts by itself is refused while Emergency stop is on
    (:data:`UNATTENDED_REFUSAL`), and is listed while it runs so Emergency
    stop stops it (``harness/night.note_unattended_turn``). A turn of a
    session whose NIGHT TASK is running (and not started by a person) runs
    under the night posture (``night.posture_setup``) and the night wait
    (``night.NightTurn``, armed like the pin). ``model_note`` — words the
    MODEL is sent after the question (the question line shows ``text``
    alone): a night task's "use your team".

    v1.402.0 review: ``low_trust`` — a reason, and the turn starts at LOW
    trust with it (an approved plan whose planning turn went to low trust:
    :data:`PLAN_RUN_LOW_TRUST`). "" = as before.

    v1.422.0 (Wave 2 "Never lose work", B1): ``resume_failed`` (with
    ``resume_turn``; the user's "Continue from where it stopped" only) —
    carry on a reply that ENDED ON AN ERROR from the rounds it kept
    (``reply_record.keep_failed``), exactly the restart resume's way: the
    same history, question, files and skill (``_resume_root``), its rounds,
    then :data:`~iron_jarvis.harness.reply_record.FAILED_RESUME_NOTE`. The
    question line says ``continuedFrom``. And EVERY turn that starts forgets
    the session's other failed replies' lists (``reply_record.drop_failed``):
    once anything else was said, continuing an older failure is moot.

    v1.434.0 (Wave 2, F): ``device_id`` — the app window's device id, from
    the person's own message (``BuildTurnBody.device_id``); it rides the
    turn's ``ChatBody`` so a per-device setting changed in this turn lands on
    that screen. "" (every turn Iron Jarvis starts by itself, an older
    dashboard): the ``ChatBody`` carries none, exactly as before. The review
    added the two other presses that start a turn: "Choose account" with
    ``continue`` (``BuildAccountChoice.device_id``) and Allow on the plan door
    (the plan turn's id, stamped on the due plan by :func:`_after_turn_task`
    and handed to its act turn by :func:`run_approved_plan`).

    26-d review round 3: a turn started under the guarded posture
    (``night.GUARDED_STARTERS`` with no night task) says so on its question
    (:data:`GUARDED_KEY`), and a carry-on by itself (``"wait"``,
    ``"restart"``) of such a turn is refused (:data:`GUARDED_CARRY_ON`,
    :func:`guarded_turn`). Review round 4: a wait reads the reply it was armed
    for (:func:`wait_turn_of`), and a guarded start never starts over a reply
    still to be carried on (:func:`reply_waits`, :data:`REPLY_WAITS`)."""
    from .chat import _turn_logs
    from ...harness import night as _night
    from ...harness import reply_record as RR
    from ...iron_proxy.pin import reset_pin, set_pin

    # v1.402.0: the context of whoever STARTS this turn, before any of the
    # turn's own scope (pin, hold, branch, command rule, night) is armed —
    # the turn's end callback runs in it, so an approved plan's act turn is
    # started the way any turn is, never inside this one's scope.
    caller_ctx = contextvars.copy_context()
    platform = d.platform
    logs = _turn_logs(d)
    if started_by != _night.BY_PERSON:
        from ...agents.orchestrator import emergency_stop_on

        if emergency_stop_on(getattr(platform, "config", None)):
            raise HTTPException(status_code=409, detail=UNATTENDED_REFUSAL)
    # v1.373.0 review: a blank entry is no upload (it was counted, saved on
    # the question and silently skipped by the lane).
    attachments = [str(a) for a in (attachments or []) if str(a or "").strip()]
    if thread_id in _COMPACTING:
        # v1.374.0: Compact holds the session; say so, not "still answering".
        raise HTTPException(status_code=409, detail=COMPACTING_SENTENCE)
    if thread_id in _DELETING:
        # Third plan G19 (RB8): Delete holds the session; say so.
        raise HTTPException(status_code=409, detail=DELETING_SENTENCE)
    if thread_id in _STARTING or _running_turn(d, thread_id):
        raise SessionBusy(thread_id)
    _STARTING.add(thread_id)
    if started_by == _night.BY_PERSON and not continuation:
        # v1.402.0: the user's own message wins over an approved plan whose
        # act turn was due but not yet started (it is not started after it).
        due = _PLAN_RUNS.get(thread_id)
        if due is not None and not due.get("taken"):
            _PLAN_RUNS.pop(thread_id, None)
    # v1.370.0 review: the session is not idle — its library reflection waits
    # (this turn's end starts the idle wait again).
    from ...harness import library as _library

    _library.note_turn_started(thread_id)
    # v1.379.0: a folder THIS call made for a session with no folder — taken
    # back (when still empty) if no turn starts after all.
    made_folder = ""
    started = False
    #: 26-d review: the (provider, model) of a turn listed in the one
    #: pay-per-use room (``harness/night_pay``); None = not listed.
    pay_listed: "tuple[str, str] | None" = None
    #: ...and handed to its turn's frames (``_pay_watched`` takes it off).
    pay_handed = False
    try:
        row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        if getattr(row, "archived_at", None) is not None:
            raise HTTPException(status_code=409, detail=ARCHIVED_SENTENCE)
        from ...harness.council_hosts import MESSAGE_ON_HOST, is_hidden

        if is_hidden(row):
            # Next leaps 23-c (review 1): a council HOST (the hidden session a
            # Build › Code session's council runs on) never runs a turn of its
            # own — typed, queued, carried on, a night task's or a restart's:
            # its level is the Build › Code session's, never one the user
            # picked here, and its messages belong in that session.
            raise HTTPException(status_code=409, detail=MESSAGE_ON_HOST)
        if started_by in (_night.BY_WAIT, _night.BY_RESTART):
            # 26-d review round 3: a carry-on by itself (a restart's pass, an
            # account's wait or a move within its group) never carries on a
            # turn started under the guarded posture (a check fix, a settle,
            # an overnight answer): it would run the outside words that turn
            # read under the session's OWN posture, and the work that owned
            # the turn has already said it stopped. Checked inside the
            # session's start hold, so no such turn starts in between.
            # Review round 4: an account's wait reads the reply it was armed
            # for (its card's turn), never just the newest question — and a
            # newer guarded turn is said as one (:func:`guarded_refusal`).
            carried = resume_turn if started_by == _night.BY_RESTART else wait_turn_of(_setup_of(row))
            why = guarded_refusal(await asyncio.to_thread(S._messages, row), carried)
            if why:
                raise HTTPException(status_code=409, detail=why)
        if started_by in _night.GUARDED_STARTERS and await asyncio.to_thread(reply_waits, d, thread_id, row):
            # 26-d review round 4: a turn Iron Jarvis starts by itself under
            # the guarded posture (a check fix, a settle, an overnight answer)
            # NEVER starts over a reply of the session still to be carried on
            # — an account's wait or limit card, or a reply a restart cut off
            # that the boot's resume pass has not carried on yet. It would end
            # that wait (or take over the card) and the reply would never be
            # carried on. Checked inside the session's start hold, on the row
            # read in it; the starters wait and look again (REPLY_WAITS).
            # Review round 5: this stays the authority, and every door of
            # that kind looks first too, before it does or says anything (the
            # settle's press and its run, the checks watch's fix before its
            # line, the overnight run's start and each next comment).
            raise HTTPException(status_code=409, detail=REPLY_WAITS)
        folder = S.folder_of(row)
        if folder and S.is_folderless(row) and await asyncio.to_thread(_make_again, folder):
            # v1.379.0 review: the user removed this session's own folder
            # between turns — it is made again at the same place (every later
            # message was refused "folder does not exist" for good). Taken
            # back, like a first one, if no turn starts after all.
            made_folder = folder
        if not folder and S.is_folderless(row):
            # v1.379.0: a session started with no folder gets its OWN folder
            # now, at its first turn (an abandoned empty session made none).
            # Review: a command names it "<command> <words>", not by its words
            # alone ("/review app.py" made "<date> app").
            command_name = str(command or "").strip().lstrip("/")
            named = f"{command_name} {text}".strip() if command_name else text
            try:
                folder, fresh = await asyncio.to_thread(
                    make_work_folder, platform, thread_id,
                    named or str(skill or "").strip() or str(folder_skill or "").strip(),
                )
            except OSError as exc:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        plain_failure(f"This session's own folder could not be made in {platform.config.chat_files_dir}.", exc)
                    ),
                ) from None
            if fresh:
                made_folder = folder
            row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
            if row is None:
                raise HTTPException(status_code=404, detail="no such coding session")
        problem = await asyncio.to_thread(S.folder_problem, folder)
        if problem:
            raise HTTPException(
                status_code=409, detail=f"This session's folder cannot be used now: {problem}",
            )
        # v1.373.0: the "@" files — inside this session's folder, or nothing
        # is started (and nothing outside it is read).
        picked: list[str] = []
        if files:
            try:
                picked = await asyncio.to_thread(S.folder_files, folder, list(files))
            except S.FolderFileRefused as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from None
        # v1.544.0: comments on changed code — each path inside this session's
        # folder, or nothing is started (``harness/code_comments``). A command
        # takes none, as in Build › Code.
        noted: list[dict[str, Any]] = []
        if comments:
            from ...harness import code_comments as CC

            try:
                noted = CC.clean(str(folder or ""), list(comments))
            except CC.CommentRefused as exc:
                raise HTTPException(status_code=exc.status, detail=exc.sentence) from None
            if noted and (command or "").strip():
                raise HTTPException(status_code=400, detail=CC.NOT_WITH_COMMAND)
        # The lane reads this many attachments per turn and drops the rest
        # without a word (``chat_turn._MAX_ATTACHMENTS``). A file sent must be
        # READ, or the saved question would claim it was sent: a message that
        # would lose some is refused in words instead. v1.373.0 review: the
        # uploads ALONE count too — five pictures and no "@" file used to
        # pass, four were read and the question said five were sent.
        from ..chat_turn import _MAX_ATTACHMENTS

        total = len(attachments) + len(picked)
        if total > _MAX_ATTACHMENTS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"One message reads at most {_MAX_ATTACHMENTS} files, and this one has {total}. "
                    "Remove some, or send them over two messages."
                ),
            )
        # v1.373.0: a skill of the folder's own harness layer — its playbook,
        # read and scanned now, rides the harness block (``picked_skill``).
        folder_skill = str(folder_skill or "").strip()
        command = str(command or "").strip().lstrip("/")
        if command and (folder_skill or str(skill or "").strip()):
            raise HTTPException(status_code=400, detail="Send one command or one skill per message.")
        # What the MODEL is sent as this message, and what the question line
        # shows (v1.379.0: they differ for a command and for a skill alone).
        model_text = text
        content = text
        line_extra: dict[str, Any] = {}
        # v1.381.0: a PROJECT's or a PLUGIN's command with shell lines — every
        # command this turn runs asks first, in every posture
        # (harness/command_shell); None for anything else.
        from ...harness import command_shell as _cmd_shell

        command_entry: "_cmd_shell.CommandLines | None" = None
        if command:
            from ...harness import claude_commands as CC

            cmd = await asyncio.to_thread(CC.find, command_folders(row), command)
            if cmd is None:
                raise HTTPException(status_code=404, detail=f"There is no command /{command} for this session.")
            try:
                expanded = await asyncio.to_thread(
                    CC.expand, cmd, text, folder=folder, read_room=_MAX_ATTACHMENTS - total,
                    event_bus=getattr(platform, "event_bus", None), session_id=S.session_id_for(thread_id),
                )
            except CC.CommandRefused as exc:
                raise HTTPException(status_code=exc.status, detail=str(exc)) from None
            model_text = expanded.text
            picked += [f for f in expanded.files if f not in picked]
            content = f"/{cmd.name}" + (f" {text}" if text else "")
            line_extra = {"command": cmd.name, "commandText": expanded.text[:S.MAX_COMMAND_TEXT]}
            command_entry = _cmd_shell.from_expansion(expanded, turn_id)
        elif not text and not attachments and not picked and (folder_skill or str(skill or "").strip()):
            # v1.379.0: a skill picked with "/" and nothing else is a message.
            model_text = S.SKILL_ALONE.format(name=folder_skill or str(skill).strip())
        playbook = ""
        if folder_skill:
            if str(skill or "").strip():
                raise HTTPException(status_code=400, detail="Pick one skill per message.")
            from ...harness.picked_skill import read_playbook

            try:
                known = set(platform.registry.names())
            except Exception:  # noqa: BLE001 — the validator then skips tool names
                known = None
            # v1.375.0: the layer of a session on its own branch is its
            # worktree's, else the main checkout's (S.layer_folder_of).
            layer_folder = await asyncio.to_thread(S.layer_folder_of, row)
            got = await asyncio.to_thread(
                read_playbook, layer_folder, folder_skill, known_tools=known,
                event_bus=getattr(platform, "event_bus", None), session_id=S.session_id_for(thread_id),
            )
            if got is None:
                raise HTTPException(status_code=404, detail=f"no such skill in this folder: {folder_skill}")
            if not got.strip():
                # v1.373.0 review: listed by "/" (its header is the trigger
                # line) but nothing to follow — not "no such skill".
                raise HTTPException(
                    status_code=400,
                    detail=f"The skill {folder_skill} has nothing to follow: its SKILL.md holds only a header.",
                )
            playbook = got
        setup = _setup_of(row)
        # v1.398.0 (night shift N1, decision 4): a turn Iron Jarvis started
        # by itself in a session whose night task is running runs under the
        # night posture — "Approve for me" with the command tools granted, the
        # night's allow-list, and what is left of the TASK's time limit as the
        # reply's cap — for THIS turn only (nothing is stored: the user's own
        # messages in the morning run as before).
        night_task = None
        if started_by != _night.BY_PERSON:
            night_task = await asyncio.to_thread(_night.running_task_for, platform.engine, thread_id)
        if night_task is not None and started_by not in _night.TASK_STARTERS:
            # v1.398.0 review: a night task's CARRY-ON (Resume when ready, a
            # move within a group, a reply cut off by a restart) starts only
            # inside the night window and only with time left on the TASK's
            # limit — never at 9 AM under the night's posture, never a fresh
            # 90 minutes per turn. Next leaps 12-a: a task the phone started
            # runs now (its first turn is ``BY_PHONE``), so its carry-on may
            # too (``may_run_now``), still inside its time limit.
            if not _night.may_run_now(night_task, platform.config):
                raise HTTPException(status_code=409, detail=_night.WINDOW_CLOSED)
            if _night.minutes_left(night_task, platform.config) < 1.0:
                raise HTTPException(status_code=409, detail=_night.TIME_USED_UP)
        if night_task is not None:
            setup = _night.posture_setup(setup, platform.config, night_task)
        # v1.406.0 part 3 follow-ups: a FIX of a pull request's failing checks
        # (``routes/ci_watch``) is Iron Jarvis starting work by itself while
        # reading a log an attacker may influence — it runs under the NIGHT's
        # guarded posture whatever the session's own (yolo and Auto included):
        # the night allow-list runs unasked, everything else is carded and,
        # with nobody there, declined after the night's card wait
        # (``NightTurn`` below; ``on_night_note`` hears each decline, and the
        # watch then waits for the user). A session set to "Ask before
        # everything" keeps that stricter posture (more cards, each declined
        # the same way) and no command grant.
        # 25-b: settling a clash reads the base's commit messages (anyone's
        # words) — the same guarded posture as a check fix.
        # 26-d: a review comment answered overnight (a reviewer's words) too.
        ci_guard = started_by in _night.GUARDED_STARTERS and night_task is None
        if ci_guard:
            own_mode = str(setup.get("approval_mode") or "")
            own_granted = list(setup.get("granted_tools") or [])
            setup = _night.posture_setup(setup, platform.config, None)
            if own_mode == "always_ask":
                setup["approval_mode"] = "always_ask"
                setup["granted_tools"] = own_granted
        # v1.391.0: a reply a restart cut off, carried on (the boot's pass).
        resume: "dict[str, Any] | None" = None
        if resume_turn:
            resume = await asyncio.to_thread(
                _resume_inputs, platform, row, resume_turn, failed=resume_failed,
            )
            if resume is None:
                raise ResumeGone(thread_id)
            if resume["folder_skill"]:
                folder_skill, playbook = resume["folder_skill"], resume["playbook"]
            # v1.422.0 review: a failed reply that went to LOW trust is
            # continued at low trust (its kept rounds hold what lowered it —
            # the night task's and the plan run's own rule).
            if resume.get("low_trust") and not str(low_trust or "").strip():
                low_trust = resume["low_trust"]
        # v1.377.0 (part 2, Phase 6): the Browser pane's address is KEPT on the
        # session with every message the screen sends (a local page only, or
        # nothing), so a CONTINUATION the daemon starts itself — "Resume when
        # ready", "Continue on another account", with nobody's screen behind
        # it — still knows the dev server the user was looking at.
        from ...harness.preview import local_address

        shown = local_address(preview_url)
        kept = local_address(str(setup.get("preview_url") or ""))
        if continuation and not shown:
            preview_url = kept
        elif not continuation and shown != kept:
            await asyncio.to_thread(S.update, platform.engine, thread_id,
                                    setup={"preview_url": shown or None})
        move_patch: "dict[str, Any] | None" = None
        move_line: "dict[str, Any] | None" = None
        if account_move is not None and resume_of is not None:
            # v1.393.0: the turn is built on the account it moves to (the
            # session itself moves only at the take, below).
            move_patch = dict(account_move.get("patch") or {})
            move_line = dict(account_move.get("line") or {}) or None
            setup = dict(setup)
            for key, value in move_patch.items():
                if value is None:
                    setup.pop(key, None)
                else:
                    setup[key] = value
        if (forecast_line is None and resume is None and not continuation and account_move is None
                and started_by == "person"):
            # Next leaps 46-b: the session's FIRST reply would run its account
            # out — on the Default the user did not pick it starts on another
            # account of its group with room (D-46.1) — said on its question:
            # the session's first line (or how far it gets).
            moved_setup, forecast_line = await asyncio.to_thread(
                first_reply_forecast, platform, row, thread_id, setup,
            )
            if moved_setup is not None:
                setup = moved_setup
        pin, account_provider = await asyncio.to_thread(turn_account, platform, thread_id, setup)
        from ...projects.locate import project_for_path

        # v1.375.0 (part 2, Phase 4) DECISION: a session on its own branch
        # belongs to the project of the folder the user PICKED — its worktree
        # sits beside the repository, outside every project's root
        # (S.checkout_of; the session's folder otherwise, as before).
        project = await asyncio.to_thread(project_for_path, platform.engine, S.checkout_of(row))
        # The transcript is up to 200 lines of JSON (replies with steps
        # and thinking): parsed OFF the loop, like every other read here.
        # Role + content only: no native carrier (no thinking, no signature)
        # ever crosses into a turn — so a session MOVES between accounts and
        # vendors with nothing another account would refuse (v1.368.0).
        # v1.374.0 (part 2, Phase 3): a standing summary (Compact) stands in
        # for the older turns — they are left out of the history, and the
        # summary rides the harness block (armed below with the turn).
        from ...harness import compact as _compact

        if resume is not None:
            # v1.391.0: the history BEFORE the cut-off question (the turn's own
            # question and rounds come from its kept conversation).
            _history, _summary = resume["history"], resume["summary"]
        else:
            _history, _summary = await asyncio.to_thread(_compact.history_for_turn, row)
        history = [ChatMessageBody(**m) for m in _history]
        # v1.414.0 review: Retry sends a failed (or cut-off) question again as
        # a NEW turn, so its words sit in the history once already — read as an
        # earlier saying, ONE correction would offer itself as a preference.
        asks_preference = started_by == "person" and not continuation
        if asks_preference and resume is None:
            asks_preference = not await asyncio.to_thread(retries_failed_question, row, text)
        # v1.381.0: what this turn's command-running calls must ask about
        # (harness/command_shell) — every command when a project's or a
        # plugin's command with shell lines starts it (or it CONTINUES such a
        # turn), else a later command that runs one of the session's recorded
        # lines; None when the session has none (every turn exactly as
        # before). Armed below with the pin and the hold: the driver task
        # copies it, and so does every helper the turn starts.
        command_rule = await asyncio.to_thread(
            _command_rule, row, setup, command_entry, continuation,
        )
        if command_entry is not None:
            # Kept on the session, so a LATER turn's command that runs one of
            # these lines asks too (the expansion stays in the history the
            # model reads). The session's own write — never a client's (a
            # PATCH has no field for it). Written BEFORE anything starts (no
            # generator is open yet); a turn refused after this leaves a record
            # that only ever asks more. v1.381.0 review: a write that FAILS
            # stops the command here — its turn would ask for every command
            # anyway, but a carry-on of that turn reads only the record and
            # would ask for none (``COMMAND_RECORD_SENTENCE``).
            try:
                await asyncio.to_thread(
                    S.update, platform.engine, thread_id,
                    setup={_cmd_shell.SETUP_KEY: _cmd_shell.recorded_with(setup, command_entry)},
                )
            except Exception:  # noqa: BLE001
                log.warning("recording the shell lines of /%s failed", command_entry.name, exc_info=True)
                raise HTTPException(
                    status_code=503, detail=COMMAND_RECORD_SENTENCE.format(name=command_entry.name),
                ) from None
        if resume is not None:
            # The question exactly as the model was sent it (its kept form).
            model_text = str(getattr(resume["question"], "content", "") or "")
        elif model_note.strip():
            # v1.398.0: words for the MODEL only (a night task's "use your
            # team"); the question line keeps what was asked.
            model_text = (model_text + "\n\n" + model_note.strip()).strip()
        if resume is None and isinstance(setup, dict) and setup.get("sealed") is True:
            # 29-b: a session the USER sealed — where its commands run, for the
            # model only (the question line keeps what was asked); 29-c: by
            # its room's kind.
            from ...harness.sealed_session import model_note as _sealed_note

            model_text = (model_text + "\n\n" + _sealed_note(thread_id, setup)).strip()
        if noted and resume is None:
            # v1.544.0: what the MODEL reads for the comments — the user's
            # words outside the fence, the path and the quoted code masked,
            # scanned and inside it. This message only: the question line
            # keeps the words as typed and the comments beside them.
            from ...harness import code_comments as CC

            model_text = await asyncio.to_thread(
                CC.with_block, model_text, noted,
                event_bus=getattr(platform, "event_bus", None), session_id=S.session_id_for(thread_id))
        # Third plan RB11: an "Allow for this session" answer an earlier reply
        # could not save is written now, and this reply runs with it.
        kept_grants = await _restore_unsaved_grants(platform.engine, thread_id)
        chat_body = ChatBody(
            messages=[*history, ChatMessageBody(role="user", content=model_text)],
            provider=account_provider or str(setup.get("provider") or ""),
            model=str(setup.get("model") or ""),
            reasoning=str(setup.get("reasoning") or ""),
            # v1.406.0 part 2 follow-ups: a turn Iron Jarvis carries on BY
            # ITSELF (restart resume, Resume when ready, an account move, an
            # approved plan's act turn, the night) runs Accept edits / Auto as
            # Ask first — nobody is watching it start (core/auto_approve).
            # v1.417.0 (C1.6, decision D2): a PERSON's press keeps the
            # posture they chose — the plan they just allowed (`pressed`) and
            # the "Resume when ready" they pressed (a wait not armed by
            # itself). The night, CI and a restart resume still fall back.
            approval_mode=_auto_approve.unwatched_mode(
                str(setup.get("approval_mode") or ""),
                started_by=started_by, continuation=continuation,
                pressed=pressed or (isinstance(resume_of, dict) and not resume_of.get("auto")),
            ),
            # v1.404.1: what any card of the session granted — its helpers'
            # too — and running a command as one approval (session_grants).
            granted_tools=sorted(_session_grants.widen(
                {*(setup.get("granted_tools") or []), *_session_grants.granted(thread_id), *kept_grants}
            )),
            workspace_dir=folder,
            project_id=project.id if project is not None else "",
            thread_id=thread_id,
            turn_id=turn_id,
            # The Build screen draws the question cards: an app's question
            # and the model's own (ask_user).
            mcp_cards=True,
            attachments=list(resume["attachments"]) if resume is not None else [*attachments, *picked],
            local_only=setup.get("local_only") is True,
            skill=resume["skill"] if resume is not None else str(skill or "").strip(),
            # v1.417.0 (skill parity): the words typed after "/name" are the
            # skill's ARGUMENTS ($ARGUMENTS, $0 …) — "" for a skill picked
            # alone, never "Follow the X skill.". A resumed turn's are its
            # question's (the lane reads the last user message).
            skill_args=(
                None if resume is not None or not str(skill or "").strip() else text
            ),
            # v1.434.0 (Wave 2, F): which screen asked — both lanes read it
            # into the tool context, so a per-device setting changed here
            # lands on that screen. None when there is none (as before).
            device_id=str(device_id or "") or None,
            # v1.449.0: "Send to <model> once" on a Local only session's refusal
            # (the chat page's field; the lane honours it for this turn only).
            allow_cloud_once=str(allow_cloud_once or "").strip()[:80],
        )
        # v1.391.0: every coding-session turn keeps its own conversation (the
        # lane saves it; `recorded_turn` drops it when the turn ends), so a
        # restart can carry it on. A resumed turn brings the cut-off rounds.
        if resume is not None:
            from ...providers.adapters.base import LLMMessage

            note = RR.FAILED_RESUME_NOTE if resume_failed else RR.RESUME_NOTE
            stopped_by = (
                await asyncio.to_thread(stop_author_of, platform.engine, resume_turn)
                if resume_failed else None
            )
            if stopped_by is not None:
                # Third plan G19 (RB1, decision G9): that reply was stopped —
                # the note says so, never "an error"; fourth plan G27 (CS6):
                # and says who stopped it.
                note = STOPPED_RESUME_NOTES.get(stopped_by, STOPPED_RESUME_NOTES[""])
            record = RR.ReplyRecord(
                platform.engine, thread_id, turn_id,
                resume_tail=[*resume["tail"], LLMMessage(
                    role="user",
                    # v1.422.0 (B1): a failed reply's continue says what
                    # stopped it (an error), never "Iron Jarvis restarted".
                    content=note,
                )],
                resumed_from=resume_turn,
            )
            record.resume_kind = "failed" if resume_failed else "restart"
        else:
            record = RR.ReplyRecord(platform.engine, thread_id, turn_id)
        # v1.392.0 (the long-jobs plan's Phase 3): when the reply BEGAN — its
        # question now, or the ORIGINAL question of a reply carried on after a
        # restart — for the summary's ledger window and the session's cap;
        # and the cap itself (None = no cap: the default, byte-identical).
        from ...harness import reply_cap as RC
        from ...harness.rewind import _naive_utc

        origin = _naive_utc(resume.get("origin_at")) if resume is not None else None
        record.origin_at = origin
        #: Fourth review CS5: the reply's dollar cap is what was LEFT of the
        #: month's pay-per-use limit (it lowered the session's own, or there
        #: was none) — said as that limit, never "this session's cost limit".
        cap_of = ""
        # 26-d review: a review comment answered overnight by itself is held
        # to the same limit as a night task's turn (it has no night task).
        night_pay = night_task is not None or started_by == _night.BY_COMMENTS
        if night_pay:
            # v1.398.0 review: on a model billed per use, a night turn may
            # spend only what is left of the user's pay-per-use limit (its
            # reply's dollar cap) — the pair the turn really holds (its pick,
            # the project's default, the app's); none left = it does not run.
            # 26-d review: ONE room for every such turn (``harness/night_pay``):
            # this turn is listed, its spend is shared live and kept when it
            # ends (``_pay_watched``), so the room shrinks by what it spent.
            from .night import pay_room

            _pair = tuple(_turn_pair(platform, chat_body, project))
            room = await asyncio.to_thread(functools.partial(pay_room, platform, *_pair, turn_id=turn_id))
            if room is not None:
                if room < 0.01:
                    if night_task is None:
                        from ...harness.pr_comments_night import PAY_WORDS

                        raise HTTPException(status_code=409, detail=PAY_WORDS)
                    raise HTTPException(status_code=409, detail=_night.PAY_USED_UP)
                pay_listed = _pair
                _cap = dict(setup.get(RC.SETUP_KEY) or {})
                if not _cap.get("usd") or float(_cap["usd"]) > room:
                    _cap["usd"] = round(room, 2)
                    cap_of = RC.PAY_LEFT
                setup = {**setup, RC.SETUP_KEY: _cap}
        # v1.392.0 review: the cap's clock counts the time the reply RAN —
        # its cut-off part(s), then this one from now — never the time Iron
        # Jarvis was off in between (a reply cut off ten minutes in by a crash
        # the night before used to be capped the moment it carried on).
        reply_cap = RC.from_setup(
            setup,
            started_at=RC.WALL() - (float(resume.get("ran_s") or 0.0) if resume is not None else 0.0),
            spent_usd=float(resume.get("spent_usd") or 0.0) if resume is not None else 0.0,
            of=cap_of,
        )
        if pay_listed is not None:
            # 26-d review: met too once the OTHER listed turns' spend since
            # this one began leaves it no room (turns going at once share it).
            from ...harness import night_pay as _night_pay

            reply_cap = _night_pay.shared(reply_cap, turn_id)
        # v1.511.0 (second review T2): the git guard's reading of the folder
        # (is it in a repository?) — found ONCE, off the loop, armed below.
        from ...harness import git_guard as _git_guard

        guard_folder = await asyncio.to_thread(_git_guard.folder_facts, folder)
        token = set_pin(pin) if pin is not None else None
        # v1.371.0: the Browser pane's address for this turn — armed while the
        # lane is built and the driver task created (the task copies the
        # context, like the pin): the harness prompt names it and
        # page_screenshot looks at it without asking.
        from ...harness.preview import reset_preview, set_preview

        preview_token = set_preview(preview_url)
        # R2.15 (27-a, decision D-27.1): this reply's before and after
        # pictures — taken by themselves only when the person's message asks
        # ("show me it works") or the setting is on, with a page open; any
        # other reply that changes a screen file is only marked for Show me.
        from ...harness import evidence as _evidence
        from ...harness.preview import current_preview as _current_preview

        _shown_page = _current_preview()
        # R2.15 review: a carry-on a PERSON pressed (Allow on the plan,
        # Continue from where it stopped, Continue with another account) is
        # their reply — its own words are Iron Jarvis's hidden ones, so the
        # words read for "show me it works" are the person's newest question.
        # Only a turn Iron Jarvis started (the night, CI, Resume when ready,
        # a restart) is its own.
        _by_person = started_by == _night.BY_PERSON
        _asked = text
        if _by_person and continuation:
            _asked = await asyncio.to_thread(_person_question, row)
        # The reason a reply takes none, said under Show me as it really is
        # ("" = it takes them): a turn Iron Jarvis started, a message that did
        # not ask, or no page open.
        _no_before = _evidence.no_before_words(
            getattr(platform.config, "reply_pictures", None), _asked, _shown_page,
            by_person=_by_person,
            # Resume when ready, a move within the group, a restart: a reply
            # carried on (usually the person's), never "not a message of yours".
            carried=started_by in (_night.BY_WAIT, _night.BY_RESTART),
            # Review 5: a night task's words are the person's own, queued for
            # tonight; only a fix of failing checks (CI) is in Iron Jarvis's.
            # Next leaps 12-a: and a phone's Start (its card's words).
            night=started_by in _night.TASK_STARTERS,
        )
        evidence_token = _evidence.arm(
            platform.config.home, thread_id, turn_id, _shown_page,
            take=not _no_before, why=_no_before,
        )
        # R2.15 review: a reply that takes pictures starts its before picture
        # as it begins (below, once the turn has started), under the turn's
        # Local only scope (the lane sets the turn's own only later). Not in
        # plan mode: a plan turn changes no file.
        _early_before = not _no_before and S.mode_of(row) != S.MODE_PLAN
        _early_local = True
        if _early_before:
            from ...providers import egress as _egress_lo

            _early_local = await _egress_lo.effective_local_only(
                platform.engine, chat_body.local_only, thread_id,
            )
        # v1.372.0: the session's MODEL is held for the turn and every helper
        # it starts, pinned account or not (``providers.hold``): nothing moves
        # the turn to another provider on its own.
        from ...providers.hold import reset_hold, set_hold

        hold_token = set_hold(*_turn_pair(platform, chat_body, project))
        # v1.373.0: the folder skill picked with "/", for the harness block.
        from ...harness.picked_skill import reset_picked, set_picked

        picked_token = set_picked(folder_skill, playbook)
        summary_token = _compact.set_summary(_summary)
        # v1.375.0 (part 2, Phase 4): the session's own git branch, for the
        # turn and its helpers (the driver task copies it, like the pin): the
        # prompt names it, the main checkout stays the user's, and a commit
        # or push the agent runs asks first (harness/git_guard). None for a
        # session that works in its folder directly.
        from ...harness import branches as _branches

        branch_token = _branches.set_turn_branch(_branches.facts_of(setup), folder)
        # v1.511.0 (T2): and its folder — in the user's own repository a push
        # or anything that throws work away asks every time.
        guard_token = _git_guard.set_turn_folder(guard_folder)
        # v1.378.0: a failure in this turn is worded for a Build session
        # (`failure_words`: a safety refusal's way out is Rewind here, not a
        # new chat). The driver task copies the context, like the pin.
        from ...providers import failure_words as _failure_words

        surface_token = _failure_words.set_build_surface()
        # v1.403.0 (the coding-session team, ``harness/team``): the session's
        # TEAM for this turn — its model runs as the team LEAD (no tool that
        # changes a file or runs something), its workers do the code. Armed
        # like the pin (the driver task copies it); None for a solo session —
        # nothing is set that any turn reads then.
        from ...harness import team as _team

        team_token = _team.set_team(_team.from_setup(setup))
        # v1.381.0: the command rule (read above), armed last and reset first.
        command_token = _cmd_shell.set_turn_rule(command_rule)
        # Third plan G20 (RB3, decision G14): the session's level and Plan as
        # STORED when the reply starts (never the night's or an unattended
        # start's own), so the lane sees one the user sets while it runs.
        _stored = _setup_of(row)
        level_token = arm_level_watch(LevelWatch(
            engine=platform.engine, thread_id=thread_id,
            level=str(_stored.get("approval_mode") or ""), plan=_stored.get("mode") == S.MODE_PLAN,
        ))
        # v1.398.0 (night shift N1, decision 1): a night task's turn — its
        # questions wait the night's card wait, then that step is declined.
        # Armed only for one (every other turn: nothing set at all).
        night_token = (
            _night.set_turn(_night.NightTurn(
                task_id=str(night_task["id"]), card_wait_s=_night.card_wait_seconds(platform.config),
                engine=platform.engine,
            ))
            if night_task is not None else
            # v1.406.0 part 3 follow-ups: a check fix waits the night's card
            # wait too, then declines (no night task: ``on_note`` hears it).
            _night.set_turn(_night.NightTurn(
                task_id="", card_wait_s=_night.card_wait_seconds(platform.config), engine=None,
                on_note=on_night_note,
            ))
            if ci_guard else None
        )
        # v1.384.0: the reply's step limit — none by default (the safety
        # stop), else the user's number.
        rounds, no_limit = build_step_limit(platform.config)
        try:
            try:
                gen = await stream_chat_turn(
                    platform,
                    getattr(d, "_PERSONAS", {}),
                    chat_body,
                    # v1.384.0: NEVER the orphan guard — a Build reply keeps
                    # working while nobody watches (see `_never_orphaned`).
                    should_stop=_never_orphaned,
                    # v1.414.0: a correction the USER typed in a coding
                    # session ("stop explaining every step" … again) becomes
                    # the one-press Keep line under the reply, as in chat —
                    # never for a turn Iron Jarvis started by itself (a
                    # carry-on, the night, a check fix, a restart).
                    # (v1.414.0 review: nor a Retry of a failed question —
                    # `retries_failed_question`.)
                    suggest_preferences=asks_preference,
                    harness="auto",
                    round_budget=rounds,
                    stay_in_chat=True,
                    session_id=S.session_id_for(thread_id),
                    plan_mode=S.mode_of(row) == S.MODE_PLAN,
                    reply_record=record,
                    # v1.398.0 review (night shift N1): a NIGHT task that went
                    # to low trust earlier (its record keeps it) carries on at
                    # low trust — the flagged words ride the conversation this
                    # turn continues, so its commands never come back.
                    **(
                        {"trust": "low", "trust_reason": _night.LOW_TRUST_CARRIED}
                        if night_task is not None and _night.has_note(night_task, "low_trust")
                        # v1.402.0 review: an approved plan's act turn after
                        # a planning turn that went to low trust.
                        else {"trust": "low", "trust_reason": str(low_trust)}
                        if str(low_trust or "").strip() else {}
                    ),
                    # v1.392.0 (decision 8): only when the session has a cap.
                    **({"reply_cap": reply_cap} if reply_cap is not None else {}),
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=plain_failure("That message could not be sent to the coding session.", exc)) from None
            if resume is not None:
                # v1.391.0: TAKE the cut-off turn's kept conversation — one
                # statement, so a second resume of it starts nothing. Review:
                # MOVED to this turn's key, so a stop before this turn's own
                # first save still leaves the reply resumable.
                if not await asyncio.to_thread(
                    RR.claim, platform.engine, resume_turn, turn_id, failed=resume_failed,
                    session_id=S.session_id_for(thread_id) if resume_failed else "",
                ):
                    with contextlib.suppress(Exception):
                        await gen.aclose()
                    raise ResumeGone(thread_id)
            question: dict[str, Any] = {"role": "user", "content": content, "turnId": turn_id, **line_extra}
            if attachments:
                question["attachmentPaths"] = list(attachments)
            if picked:
                question["filePaths"] = list(picked)
            if noted:
                from ...harness import code_comments as CC

                question["comments"] = CC.for_event(noted)  # v1.544.0 (masked)
            if resume is not None:
                # v1.422.0 (B1): a continue after an error says so in its own
                # key (the screen never reads it as a restart's carry-on).
                question["continuedFrom" if resume_failed else "resumedFrom"] = resume_turn
            elif chat_body.skill or folder_skill:
                question["skill"] = chat_body.skill or folder_skill
                # v1.377.0 review: WHERE it came from, so a rewind or a
                # branch can put the chip back in the box exactly.
                question["skillSource"] = "yours" if chat_body.skill else "folder"
            if continuation:
                question["continuation"] = True
            if ci_guard:
                # 26-d review round 3: who started it under the guarded
                # posture, on its question — the line a restart's pass and an
                # account's wait read (:func:`guarded_turn`): never carried on
                # by itself.
                question[GUARDED_KEY] = started_by
            if move_line:
                question["accountMove"] = move_line
            if forecast_line:
                # Next leaps 46-b: which account this turn starts on and why
                # ("… so it starts on B (same group)" / "… it will likely run
                # out about halfway") — on the QUESTION, written before the
                # turn starts, so it is seen at once and kept whatever the end.
                question["forecast"] = dict(forecast_line)
            # R0.2: the turn runs under Local only (the toggle, or an app
            # holding the session local: the lane's own reading) — said on
            # its question, written BEFORE it starts, so every end keeps a
            # record of it: one cut off by a crash and rebuilt at the next
            # start too ("Copy as a fix request" reads it).
            from ...providers import egress as _egress

            ran_local_only = chat_body.local_only is True or setup.get("local_only") is True or bool(
                _egress.clean_holds(setup.get(_egress.HOLDS_KEY)))
            if ran_local_only:
                question["localOnly"] = True
            # Third plan RB7: NOTHING IS REMOVED BEFORE THE QUESTION IS SAVED.
            # A "Resume when ready" wait is TAKEN in the same write that saves
            # the question (one locked write, right before it starts: a Cancel
            # or Choose account that landed meanwhile still starts nothing),
            # so a write that fails leaves the wait and its card exactly as
            # they were. A write that fails is said in plain words (the page
            # puts the words back in the box), never "no such coding session"
            # — that stays for a session that is really gone.
            if resume_of is not None:
                try:
                    took = await asyncio.to_thread(
                        S.take_wait, platform.engine, thread_id,
                        str(resume_of.get("armed_at") or ""), str(resume_of.get("account") or ""),
                        then=move_patch, lines=[question],
                    )
                except Exception as exc:  # noqa: BLE001 — said below; nothing changed
                    log.warning("saving the carry-on question of build session %s failed", thread_id,
                                exc_info=True)
                    await _not_started(gen, platform.engine, resume, resume_turn, turn_id, resume_failed)
                    raise HTTPException(
                        status_code=503, detail=plain_failure(QUESTION_NOT_SAVED, exc),
                    ) from None
                if not took:
                    await _not_started(gen, platform.engine, resume, resume_turn, turn_id, resume_failed)
                    raise WaitEnded(thread_id)
            else:
                saved = await asyncio.to_thread(S.append_lines, platform.engine, thread_id, [question])
                if not saved.get("ok"):
                    await _not_started(gen, platform.engine, resume, resume_turn, turn_id, resume_failed)
                    if saved.get("failed"):
                        raise HTTPException(status_code=503, detail=QUESTION_NOT_SAVED)
                    raise HTTPException(status_code=404, detail="no such coding session")
            # v1.422.0 (B1): a turn starts — every OTHER failed reply's kept
            # rounds of this session are moot now (the one this turn carries
            # on, if any, has just moved to this turn's own key). Third plan
            # RB7: only once its question is saved (a message that could not
            # be saved leaves "Continue from where it stopped" as it was).
            await asyncio.to_thread(RR.drop_failed, platform.engine, S.session_id_for(thread_id))
            # Third plan RB6: a reply starts — why an earlier wait ended is moot
            # (v1.529.0: taken off the stored card; a write only when it is there).
            try:
                await asyncio.to_thread(S.forget_wait_ended, platform.engine, thread_id)
            except Exception:  # noqa: BLE001 — the reply still starts; its end replaces the card
                log.warning("clearing why the wait of build session %s ended failed", thread_id,
                            exc_info=True)
            turn_frames = recorded_turn(
                platform.engine, thread_id, turn_id, gen, pin=pin, platform=platform,
                no_limit=no_limit, record=record, account_move=move_line, local_only=ran_local_only,
            )
            if pay_listed is not None:
                # 26-d review: its spend noted live and kept as it ends.
                turn_frames = _pay_watched(
                    turn_frames, platform.engine, thread_id, turn_id, started_by, *pay_listed,
                    base=float(resume.get("spent_usd") or 0.0) if resume is not None else 0.0,
                )
            lg = logs.start(turn_id, thread_id, turn_frames)
            pay_handed = True
            # R2.15 review: the before picture starts NOW, as the reply begins
            # (a real Edge picture can take longer than the 8 s the first
            # screen write is held); the turn's end ends one no write took.
            if _early_before and _evidence.start_before(local_only=_early_local):
                _pictures = _evidence.TURN.get()
                with contextlib.suppress(Exception):
                    lg.task.add_done_callback(lambda _t, _st=_pictures: _evidence.stop_before(_st))
            # v1.393.0: the wait loop looks again the moment a turn ENDS — a
            # limit it ended on armed its wait by itself, and a move within
            # the account's group should not wait for the loop's next minute.
            # The task is done once the log is no longer running (the loop
            # skips a running session).
            with contextlib.suppress(Exception):
                lg.task.add_done_callback(lambda _t: wake_wait_loop())
            # v1.402.0: when this turn's task ends, an approved plan's act
            # turn starts (or a plan due from a turn that did not end cleanly
            # is forgotten) — in the CALLER's context, not this turn's scope.
            # v1.434.0 (Wave 2, F review): with the screen the plan was asked
            # from, so the act turn carries it too.
            with contextlib.suppress(Exception):
                lg.task.add_done_callback(
                    lambda _t, _tid=turn_id, _dev=str(chat_body.device_id or ""): _after_turn_task(
                        d, thread_id, _tid, _t, device_id=_dev,
                    ),
                    context=caller_ctx,
                )
            # v1.398.0: a turn Iron Jarvis started by itself is listed while
            # it runs (Emergency stop reaches it), and the night loop looks
            # again the moment it ends.
            if started_by != _night.BY_PERSON:
                _night.note_unattended_turn(turn_id, thread_id, started_by)
                with contextlib.suppress(Exception):
                    lg.task.add_done_callback(lambda _t, _tid=turn_id: _night.forget_unattended_turn(_tid))
                    if night_task is not None:
                        # v1.398.0 review: the turn's running time counts
                        # against the TASK's limit (kept BEFORE the loop is
                        # woken: the done callbacks run in order).
                        lg.task.add_done_callback(
                            lambda _t, _lg=lg, _ntid=str(night_task["id"]): _night.ran_later(
                                platform.engine, _ntid, getattr(_lg, "started_at", None),
                            )
                        )
                    from .night import wake_night_loop

                    lg.task.add_done_callback(lambda _t: wake_night_loop())
            started = True
        finally:
            if night_token is not None:
                _night.reset_turn(night_token)
            _LEVEL_WATCH.reset(level_token)
            _cmd_shell.reset_turn_rule(command_token)
            _team.reset_team(team_token)
            _failure_words.reset_surface(surface_token)
            _git_guard.reset_turn_folder(guard_token)
            _branches.reset_turn_branch(branch_token)
            _compact.reset_summary(summary_token)
            reset_picked(picked_token)
            reset_hold(hold_token)
            _evidence.reset(evidence_token)
            reset_preview(preview_token)
            if token is not None:
                reset_pin(token)
        lg.surface = "build"  # the waiting row says it is not a chat
    finally:
        _STARTING.discard(thread_id)
        if pay_listed is not None and not pay_handed:
            # 26-d review: listed in the one pay-per-use room, but no turn
            # started: off the list, nothing spent.
            from ...harness import night_pay as _night_pay

            _night_pay.forget(turn_id)
        if made_folder and not started:
            # v1.379.0: no turn started after all — the folder made for it
            # goes again (only while it is empty), so a refused first message
            # leaves nothing behind; the next one makes a new folder.
            with contextlib.suppress(Exception):
                if await asyncio.to_thread(_remove_if_empty, made_folder):
                    await asyncio.to_thread(S.set_work_folder, platform.engine, thread_id, None)
    return lg


# --------------------------------------------------------------------------- #
# "Resume when ready": the durable wait and its loop (v1.368.0)
# --------------------------------------------------------------------------- #

#: The wait loop's own pace (it also wakes when a wait is armed).
WAIT_TICK_S = 60.0
#: After the reset, an account that is still not usable is re-checked this
#: often ("and every few minutes after"), and a wait with no reset time too.
WAIT_RECHECK_S = 300.0

#: v1.703.0 (a USER BUG): a wait for a SIGN-IN is looked at this often for its
#: first :data:`WAIT_SIGN_IN_FAST_FOR_S` — the user is signing in right now
#: (the card's Sign in press, or their own terminal), and "it carries on by
#: itself" five minutes later reads as "it did not pick it up". Each look is
#: a pick on this PC and a file's date; the account is asked again only when
#: its sign-in file changed (``accounts.signed_in_elsewhere``).
WAIT_SIGN_IN_RECHECK_S = 15.0
WAIT_SIGN_IN_FAST_FOR_S = 900.0
#: The loop never passes more often than this, whatever is due.
WAIT_MIN_TICK_S = 2.0

#: Seconds until the soonest wait is due, noted by each pass of
#: :func:`resume_due` (``{"in_s": float}``; empty = nothing sooner than a tick).
_NEXT_DUE: dict[str, float] = {}


def recheck_after(limit: "dict[str, Any]", wait: "dict[str, Any]", when: Any) -> float:
    """How long until a still-waiting account is looked at again."""
    if limit.get("kind") == "signin":
        armed = _parse_iso(wait.get("armed_at"))
        if armed is not None and 0 <= (when - armed).total_seconds() < WAIT_SIGN_IN_FAST_FOR_S:
            return WAIT_SIGN_IN_RECHECK_S
    return WAIT_RECHECK_S


def _note_due(seconds: float) -> None:
    cur = _NEXT_DUE.get("in_s")
    if cur is None or seconds < cur:
        _NEXT_DUE["in_s"] = seconds


def next_pass_in() -> float:
    """The wait loop's sleep: a tick, or sooner when a wait is due sooner."""
    soon = _NEXT_DUE.get("in_s")
    if soon is None:
        return WAIT_TICK_S
    return max(WAIT_MIN_TICK_S, min(WAIT_TICK_S, soon))


#: (loop, Event) the wait loop sleeps on — set by :func:`wake_wait_loop`.
#: Holds no client and no live service (the v1.367.0 test-isolation rule).
_WAKE: dict[str, Any] = {}


def wake_wait_loop() -> None:
    """Make the wait loop look now (a wait was armed). Thread-safe; a no-op
    when no loop runs."""
    loop, event = _WAKE.get("loop"), _WAKE.get("event")
    if loop is None or event is None:
        return
    try:
        if loop.is_running():
            loop.call_soon_threadsafe(event.set)
    except RuntimeError:  # the loop closed between the check and the call
        pass


def _parse_iso(value: Any):
    from datetime import datetime, timezone

    try:
        when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def wait_record(setup: dict[str, Any], resets_at: Any = None) -> dict[str, Any]:
    """The durable wait stored on the session (``setup.account_wait``): the
    account, the reset to wait for, when it was armed and when to look next
    (the reset, or now when none is known)."""
    now = utcnow()
    reset = _parse_iso(resets_at) if resets_at else None
    nxt = reset if reset is not None and reset > now else now
    return {
        "account": str(setup.get("account") or ""),
        "account_name": str(setup.get("account_name") or ""),
        "resets_at": reset.isoformat() if reset is not None else "",
        "armed_at": now.isoformat(),
        "next_check_at": nxt.isoformat(),
    }


async def _move_within_group(d: Any, thread_id: str, setup: dict[str, Any],
                             wait: dict[str, Any], target: dict[str, Any]) -> str:
    """Carry the reply on with ``target`` — another account of the SAME group
    and vendor (``build_accounts.takeover``) — through the Choose account path:
    ``account_patch`` (the same validation; the same vendor keeps the model)
    and ``start_build_turn(continuation=True)``. The patch lands in the SAME
    locked write that takes the wait (``account_move``), so a Cancel, a Choose
    account or the user's own message that landed meanwhile moves nothing.
    The bell hears ONE thing: it carried on with the other account
    (``build.resumed`` with ``moved_from``). Answers ``moved`` | ``raced``
    (someone else acted first: nothing happened) | ``failed`` (the start was
    refused: the wait goes on)."""
    from ...core.events import EventType

    platform = d.platform
    to = str(target.get("id") or "")
    try:
        patch = await asyncio.to_thread(account_patch, platform, setup, to, None)
    except HTTPException as exc:
        log.info("moving build session %s within its group was refused: %s", thread_id, exc.detail)
        return "failed"
    patch.pop("account_wait", None)
    patch.pop("account_limit", None)
    moves = setup.get("account_moves")
    patch["account_moves"] = (moves if isinstance(moves, int) and not isinstance(moves, bool) else 0) + 1
    line = {
        "from": str(setup.get("account") or ""),
        "fromName": str(setup.get("account_name") or wait.get("account_name") or ""),
        "to": to,
        "toName": str(target.get("name") or to),
        "group": str(target.get("group") or ""),
    }
    turn_id = "bt_" + secrets.token_hex(8)
    try:
        lg = await start_build_turn(
            d, thread_id, CONTINUE_TEXT, turn_id, continuation=True, resume_of=wait,
            account_move={"patch": patch, "line": line}, started_by="wait",
        )
    except (SessionBusy, WaitEnded):
        return "raced"
    except HTTPException as exc:
        log.info("moving build session %s within its group did not start: %s", thread_id, exc.detail)
        return "failed"
    row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
    bus = getattr(platform, "event_bus", None)
    if bus is not None:
        await bus.publish(EventType.BUILD_RESUMED, {
            "thread_id": thread_id,
            "title": getattr(row, "title", "") or "",
            "account": line["to"],
            "account_name": line["toName"],
            "turn_id": lg.turn_id,
            "moved_from": line["from"],
            "moved_from_name": line["fromName"],
            "group": line["group"],
        }, session_id=S.session_id_for(thread_id))
    return "moved"


#: Third plan RB6: a carry-on refused for a PASSING reason (below) is tried
#: again at each pass — but never longer than this after its first refusal;
#: then the wait ends and says so, like a lasting refusal.
WAIT_GIVE_UP_S = 24 * 3600.0
#: Third plan RB6, kept since v1.529.0 (owner decision 7): when a wait's
#: carry-on was FIRST refused for a passing reason is the wait's own
#: ``refused_at`` (a restart never gives it a new day), and why a wait ENDED
#: without carrying the reply on is its limit card's ``wait_ended`` (shown
#: until the user presses Resume when ready again or a reply starts) — both
#: stored with the session (``routes/chat._ACCOUNT_WAIT_KEYS`` /
#: ``_ACCOUNT_LIMIT_KEYS``), never in this process's memory alone.
#: Third plan RB6: the card's words when the wait ended on a LASTING refusal
#: (``{why}``: the start's own sentence).
WAIT_ENDED_WORDS = (
    "Iron Jarvis stopped waiting to carry this reply on, because it cannot start: {why}"
    " Once that is fixed, press Resume when ready, or send a message."
)
#: 26-d review round 4: ...and when nothing can fix it (a reply Iron Jarvis
#: started under the guarded posture, or one it started after this reply:
#: Resume when ready refuses it too) — never "press Resume when ready".
WAIT_ENDED_FOR_GOOD_WORDS = "Iron Jarvis stopped waiting to carry this reply on: {why}"
#: ...and when a PASSING refusal went on for :data:`WAIT_GIVE_UP_S`.
WAIT_GAVE_UP_WORDS = (
    "Iron Jarvis stopped waiting to carry this reply on: for a whole day it could not start. The last"
    " reason: {why} Press Resume when ready to wait again, or send a message."
)


def wait_refusal_passes(exc: HTTPException) -> bool:
    """Third plan RB6: is a carry-on's refusal one that goes away by itself —
    the session busy with Compact or a delete, Emergency stop on, the accounts
    not listed yet, a write that failed (5xx), a rate limit? Everything else
    (the folder gone or unusable, the session archived or gone, no account
    to run on, a night task's window or time used up, a model the start
    refused) waits on the user: the wait ends and says so. Pure."""
    from ...harness import build_accounts as BA

    status = int(getattr(exc, "status_code", 0) or 0)
    if status >= 500 or status == 429:
        return True
    return str(getattr(exc, "detail", "") or "") in (
        COMPACTING_SENTENCE, DELETING_SENTENCE, UNATTENDED_REFUSAL, BA.NOT_READ_NOTE,
    )


def _sentence(text: Any) -> str:
    """``text`` as one sentence (a closing full stop added when missing)."""
    words = " ".join(str(text or "").split())
    return words if not words or words[-1] in ".!?" else words + "."


async def _wait_refused(platform: Any, thread_id: str, setup: dict[str, Any], wait: dict[str, Any],
                        exc: HTTPException, when: Any) -> None:
    """Third plan RB6: a "Resume when ready" carry-on was REFUSED. A passing
    refusal (:func:`wait_refusal_passes`) keeps the wait — until
    :data:`WAIT_GIVE_UP_S` after its first refusal; a lasting one, or one
    that lasted that long, ENDS the wait (only while it is still the one
    refused: ``S.amend_wait``) and says why on the session's limit card
    (``account_limit.wait_ended``, written in the same write) — never
    tried every minute for ever without a word. v1.529.0 (owner decision 7):
    both are STORED — the first passing refusal on the wait
    (``refused_at``), the words on the card — so a restart neither forgets
    why nor gives the wait a new day. Never raises."""
    engine = platform.engine
    account = str(setup.get("account") or "")
    armed_at = str(wait.get("armed_at") or "")
    why = _sentence(getattr(exc, "detail", "") or "")
    if wait_refusal_passes(exc):
        first = _parse_iso(wait.get("refused_at")) if wait.get("refused_at") else None
        if first is None:
            first = when
            try:
                await asyncio.to_thread(
                    S.amend_wait, engine, thread_id, armed_at, account, {"refused_at": when.isoformat()},
                )
            except Exception:  # noqa: BLE001 — the next pass writes it
                log.warning("noting the refused carry-on of build session %s failed", thread_id,
                            exc_info=True)
        if (when - first).total_seconds() < WAIT_GIVE_UP_S:
            return
        words = WAIT_GAVE_UP_WORDS.format(why=why)
    elif str(getattr(exc, "detail", "") or "") in (GUARDED_CARRY_ON, GUARDED_AFTER):
        words = WAIT_ENDED_FOR_GOOD_WORDS.format(why=why)
    else:
        words = WAIT_ENDED_WORDS.format(why=why)
    try:
        # The wait ends and the words go on the card of its account (one is
        # made when the session has none) in ONE conditional write.
        if not await asyncio.to_thread(S.amend_wait, engine, thread_id, armed_at, account, None,
                                       ended=words, at=when.isoformat()):
            return  # cancelled, chosen or carried on meanwhile: nothing to say
    except Exception:  # noqa: BLE001 — the next pass looks again
        log.warning("ending the wait of build session %s failed", thread_id, exc_info=True)
        return
    log.warning("the Resume when ready wait of build session %s ended: %s", thread_id, why)


def wait_ended_words(setup: dict[str, Any]) -> str:
    """Third plan RB6: why the session's "Resume when ready" wait ended
    without carrying the reply on (:func:`_wait_refused`; the stored card's
    ``wait_ended`` since v1.529.0), while that card is of the session's
    account and no wait is armed; else ""."""
    card = setup.get("account_limit")
    if setup.get("account_wait") or not isinstance(card, dict) \
            or card.get("account") != setup.get("account"):
        return ""
    return str(card.get("wait_ended") or "")


async def resume_due(d: Any, *, now: Any = None) -> list[str]:
    """ONE pass of the wait loop: every session whose "Resume when ready" wait
    is due (its reset passed, or the next re-check) has its account checked
    (a pinned pick); a usable account CONTINUES the same conversation as a new
    named build turn, clears the wait and tells the bell (``build.resumed``);
    a still-parked one moves the next check to its new reset (or a few
    minutes on). A session that is running, archived, or moved to another
    account is skipped / its wait cleared. Returns the thread ids resumed.
    Survives a restart: the waits live on the sessions.

    v1.393.0 (the long-jobs plan's Phase 4, decision 4): a session whose
    account is in one of the user's ACCOUNT GROUPS (``Config.account_groups``,
    read live) is looked at on EVERY pass, due or not: when another account of
    the same group and vendor is usable now (``build_accounts.takeover`` — the
    cached snapshot, never a vendor call) the reply carries on with it
    (:func:`_move_within_group`). Its own account is checked first when its
    wait is due (the user's pick wins). A grouped wait's limit is said on the
    bell HERE, once (``told``), when nothing in the group could take over.
    Every write of a wait after a check is conditional (``S.amend_wait``): a
    Cancel or a Choose account that landed meanwhile is never undone."""
    from datetime import timedelta

    from ...core.events import EventType
    from ...harness import build_accounts as BA

    platform = d.platform
    svc = _svc_of(platform)
    if svc is None or not getattr(svc, "enabled", False):
        return []
    from ...agents.orchestrator import emergency_stop_on

    if emergency_stop_on(getattr(platform, "config", None)):
        # v1.398.0 (night shift N1): nothing carries on by itself while
        # Emergency stop is on — the waits stay (they survive like any wait)
        # and are looked at again once it is turned off.
        return []
    engine = platform.engine
    waits = await asyncio.to_thread(S.waiting_sessions, engine)
    when = now or utcnow()
    groups = getattr(getattr(platform, "config", None), "account_groups", None) or {}
    resumed: list[str] = []
    _NEXT_DUE.clear()
    for thread_id, setup in waits:
        wait = setup.get("account_wait") or {}
        account = str(setup.get("account") or "")
        due_at = _parse_iso(wait.get("next_check_at")) or _parse_iso(wait.get("resets_at")) or when
        due = due_at <= when
        if not due:
            _note_due((due_at - when).total_seconds())
        grouped = may_move_in_group(platform, setup)
        # A grouped wait's limit not yet said on the bell (the group may have
        # been changed since it was armed) is looked at now, due or not.
        untold = bool(wait.get("group")) and not wait.get("told")
        if not due and not grouped and not untold:
            continue
        if thread_id in _STARTING or _running_turn(d, thread_id):
            continue
        if not account or wait.get("account") != account:
            # The session moved to another account: this wait is not its.
            await asyncio.to_thread(S.update, engine, thread_id, setup={"account_wait": None})
            continue
        armed_at = str(wait.get("armed_at") or "")
        limit: "dict[str, Any] | None" = None
        if due:
            limit = await asyncio.to_thread(check_account, platform, setup)
            if limit is None:
                turn_id = "bt_" + secrets.token_hex(8)
                try:
                    # The wait is TAKEN inside the start (one locked write,
                    # right before the question): the check above can take
                    # seconds, and a Cancel / Choose account that landed
                    # meanwhile must start nothing — and no clear may run
                    # after the continuation began (it would wipe the card
                    # that turn's own limit wrote).
                    lg = await start_build_turn(d, thread_id, CONTINUE_TEXT, turn_id, continuation=True,
                                                resume_of=wait, started_by="wait")
                except (SessionBusy, WaitEnded):
                    continue
                except HTTPException as exc:
                    log.info("resuming build session %s did not start: %s", thread_id, exc.detail)
                    # Third plan RB6: a lasting refusal ends the wait and is
                    # said; a passing one is tried again, for a day at most.
                    await _wait_refused(platform, thread_id, setup, wait, exc, when)
                    continue
                row = await asyncio.to_thread(S.get_row, engine, thread_id)
                bus = getattr(platform, "event_bus", None)
                if bus is not None:
                    await bus.publish(EventType.BUILD_RESUMED, {
                        "thread_id": thread_id,
                        "title": getattr(row, "title", "") or "",
                        "account": account,
                        "account_name": str(setup.get("account_name") or ""),
                        "turn_id": lg.turn_id,
                    }, session_id=S.session_id_for(thread_id))
                resumed.append(thread_id)
                continue
        if grouped:
            target = await asyncio.to_thread(BA.takeover, svc, groups, account)
            if target is not None:
                outcome = await _move_within_group(d, thread_id, setup, wait, target)
                if outcome == "moved":
                    resumed.append(thread_id)
                    continue
                if outcome == "raced":
                    continue
                # "failed": the start was refused — the wait goes on below.
        if untold:
            # Nothing in the group took over: the limit is said on the bell
            # now (`_announce_account_limit` left it to this pass), ONCE.
            card = setup.get("account_limit")
            if not isinstance(card, dict) or card.get("account") != account:
                card = {"account": account, "account_name": str(setup.get("account_name") or "")}
            row = await asyncio.to_thread(S.get_row, engine, thread_id)
            changed = await asyncio.to_thread(
                S.amend_wait, engine, thread_id, armed_at, account, {"told": True},
            )
            if not changed:
                continue  # cancelled, chosen or carried on meanwhile: nothing to say
            await _publish_account_limit(
                platform, thread_id, getattr(row, "title", "") or "", card, waiting=True,
            )
            wait = {**wait, "told": True}
        if limit is None:
            continue  # not due: its own account is looked at at its reset
        if limit.get("resumable") is False:
            # The account is gone: no reset will bring it back. The card
            # says so (choose another account); the wait ends.
            if await asyncio.to_thread(S.amend_wait, engine, thread_id, armed_at, account, None):
                await asyncio.to_thread(S.update, engine, thread_id, setup={
                    "account_limit": {**{k: v for k, v in limit.items() if v is not None},
                                      "at": when.isoformat()},
                })
            continue
        reset = _parse_iso(limit.get("resets_at"))
        again = recheck_after(limit, wait, when)
        nxt = reset if reset is not None and reset > when else when + timedelta(seconds=again)
        _note_due((nxt - when).total_seconds())
        changes = {"next_check_at": nxt.isoformat()}
        if reset is not None:
            changes["resets_at"] = reset.isoformat()
        await asyncio.to_thread(S.amend_wait, engine, thread_id, armed_at, account, changes)
    return resumed


async def account_wait_loop(d: Any, on_tick: Any) -> None:
    """The lifespan loop behind "Resume when ready": a pass every
    :data:`WAIT_TICK_S` (and at once when a wait is armed), each pass
    reporting ITS OWN outcome on ``loop_health["build_accounts"]`` (armed is
    not healthy). Iron-Proxy off: the waits stay, nothing is checked."""
    loop = asyncio.get_running_loop()
    event = asyncio.Event()
    _WAKE.update(loop=loop, event=event)
    try:
        while True:
            # v1.393.0 review: cleared BEFORE the pass, never after it — a
            # wake that lands WHILE the pass runs (a turn that ended on a
            # limit, a press) must make the next pass come at once; clearing
            # after the pass lost it and the loop slept the whole tick.
            event.clear()
            try:
                await resume_due(d)
                on_tick(True, None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — a failed pass is a row, not a crash
                on_tick(False, exc)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(event.wait(), timeout=next_pass_in())
    finally:
        if _WAKE.get("event") is event:
            _WAKE.clear()


# --------------------------------------------------------------------------- #
# a reply a restart cut off, carried on by itself (v1.391.0, long-jobs Phase 2)
# --------------------------------------------------------------------------- #

#: How long the boot's resume pass waits for the app's packs to load (the
#: tools a resumed reply had). It runs as its own task: boot never waits.
RESUME_PACKS_WAIT_S = 120.0
#: ...and, when Iron-Proxy is on, for it to answer — or to say why it cannot
#: (a resumed reply on an account then fails in those words, never silently).
RESUME_ACCOUNTS_WAIT_S = 60.0


def resume_refusal(engine: Any, thread_id: str, turn_id: str, waiting: bool) -> str:
    """Why the cut-off reply of ``turn_id`` is NOT carried on by itself, in
    plain words, or "" when it is (v1.391.0, decision 2). BLOCKING.

    Carried on only when it was WORKING when the app stopped: never when it
    was parked on the user (a card, its own question, a plan approval — the
    record says ``waiting``), never beside an account's limit card or a
    "Resume when ready" wait (that wait carries it on), never once the
    session is archived or gone, never after the user sent a newer message
    (a newer question that is not a continuation), and only for a turn whose
    record the boot marked cut off ("interrupted").

    Third plan G19: never a reply the user STOPPED (RB1, decision G9:
    :data:`STOPPED_REFUSAL`, read first — whatever else its record says; the
    caller then offers "Continue from where it stopped" as the user's own
    press), and never one whose end the session already holds (RB5: it
    finished and was saved, and only the removal of its kept copy was cut
    off)."""
    from ...core.db import session_scope
    from ...core.models import ChatTurnRecord

    stopped_by = stop_author_of(engine, turn_id)
    if stopped_by is not None:
        # Fourth plan G27 (CS6): whoever stopped it (one of STOPPED_REFUSALS).
        return STOPPED_REFUSALS.get(stopped_by, STOPPED_REFUSALS[""])
    if waiting:
        return "it was waiting on you when Iron Jarvis stopped"
    with session_scope(engine) as db:
        rec = db.get(ChatTurnRecord, turn_id)
        status = str(rec.status) if rec is not None else ""
    if status != "interrupted":
        return "it was not cut off by the stop"
    row = S.get_row(engine, thread_id)
    if row is None:
        return "its session is gone"
    if getattr(row, "archived_at", None) is not None:
        return "its session is archived"
    setup = _setup_of(row)
    if setup.get("account_wait") or setup.get("account_limit"):
        return "it waits on its account"
    messages = S._messages(row)
    idx = _question_index(messages, turn_id)
    if idx is None:
        return "its question is no longer in the session"
    if _newer_message(messages, idx):
        return "a newer message was sent"
    if reply_ended(messages, turn_id):
        return "it had already ended"
    return ""


def stop_was_asked(engine: Any, turn_id: str) -> bool:
    """Third plan G19 (contract point 3): did the user press Stop on reply
    ``turn_id``? The mark written on the reply's record at the press
    (``durable_turns.stop_asked``). False when unknown or unreadable — and
    while that reader is not in this build. BLOCKING; never raises."""
    reader = getattr(_durable, "stop_asked", None)
    if reader is None or not turn_id:
        return False
    try:
        return bool(reader(engine, str(turn_id)))
    except Exception:  # noqa: BLE001 — unknown is "not asked", as the reader's own rule
        log.warning("reading whether reply %s was stopped failed", turn_id, exc_info=True)
        return False


def stop_author_of(engine: Any, turn_id: str) -> "str | None":
    """Fourth plan G27 (CS6/DT4): WHO stopped reply ``turn_id`` — "you",
    "time_limit", "emergency" or "" (not recorded) — read from its record
    (``durable_turns.stop_fact``), or None when it was never stopped (or
    that is unknown or unreadable, as :func:`stop_was_asked`). BLOCKING;
    never raises."""
    reader = getattr(_durable, "stop_fact", None)
    if reader is None or not turn_id:
        return None
    try:
        fact = reader(engine, str(turn_id))
    except Exception:  # noqa: BLE001 — unknown is "not asked", as the reader's own rule
        log.warning("reading who stopped reply %s failed", turn_id, exc_info=True)
        return None
    if fact is None:
        return None
    from ...core.turns import stop_author

    return stop_author(fact[1])


def reply_ended(messages: "list[dict[str, Any]]", turn_id: str) -> bool:
    """Third plan G19 (RB5): does the session already hold reply
    ``turn_id``'s line as a reply that ENDED (finished, failed or stopped)?
    Only a line a restart or a crash wrote for a cut-off reply (its error is
    ``durable_turns.INTERRUPTED_DETAIL``, or the attempts' cut-off words) is
    not one. Pure."""
    from ...harness.attempts import CUT_OFF_LINE

    cut_off = (_durable.INTERRUPTED_DETAIL, CUT_OFF_LINE)
    for m in messages:
        if m.get("role") != "assistant" or m.get("turnId") != turn_id:
            continue
        if m.get("interrupted") is True and str(m.get("error") or "") in cut_off:
            continue
        return True
    return False


def keep_stopped_reply(engine: Any, thread_id: str, turn_id: str) -> bool:
    """Third plan G19 (RB1, decision G9): a reply the user STOPPED whose wind-
    down Iron Jarvis closing cut off is never carried on by itself. Its kept
    rounds MOVE to the key only the user's press reads
    (``reply_record.failed_run_id_for``: "Continue from where it stopped",
    :func:`start_build_turn` with ``resume_failed``), when they hold a round
    past the question; else they go. Its line says it was stopped
    (``sessions.STOPPED_LINE``), with ``canContinue`` when its rounds were
    kept — written when the session holds its question but no line yet.
    Fourth plan G27 (CS6/DT4): the line says WHO stopped it
    (``sessions.stopped_line``, from the record: :func:`stop_author_of`) and
    carries the author as ``stoppedBy``.
    Returns whether the rounds were kept. BLOCKING; never raises."""
    from ...harness import reply_record as RR

    by = stop_author_of(engine, turn_id) or ""
    kept = False
    try:
        loaded = RR.load(engine, turn_id)
        if loaded is not None and len(loaded) >= 2:
            kept = RR._move_failed(engine, RR.run_id_for(turn_id), RR.failed_run_id_for(turn_id))  # noqa: SLF001
    except Exception:  # noqa: BLE001 — nothing kept: Retry stays
        log.warning("keeping the stopped reply %s for Continue failed", turn_id, exc_info=True)
        kept = False
    if not kept:
        RR.drop(engine, turn_id)
    changes: dict[str, Any] = {
        "interrupted": True, "error": S.stopped_line(by), "errorTitle": None, "errorDetail": None,
        "canContinue": True if kept else None, "stoppedBy": by,
    }
    try:
        if not S.amend_reply(engine, thread_id, turn_id, changes):
            row = S.get_row(engine, thread_id)
            if row is not None and not S.has_turn_reply(row, turn_id) \
                    and _question_index(S._messages(row), turn_id) is not None:
                line = {"role": "assistant", "content": "", "turnId": turn_id,
                        **{k: v for k, v in changes.items() if v is not None}}
                S.append_lines(engine, thread_id, [line], title_from_first=False)
    except Exception:  # noqa: BLE001 — the boot pass never fails on one session
        log.warning("writing the stopped reply %s's line failed", turn_id, exc_info=True)
    return kept


async def _ready_for_resume(platform: Any) -> None:
    """Wait (bounded) until a resumed reply would find what it had: the app's
    packs loaded, and Iron-Proxy answering or saying why not. Never raises."""
    ev = getattr(platform, "mcp_ready", None)
    if ev is not None and hasattr(ev, "is_set") and not ev.is_set():
        with contextlib.suppress(asyncio.TimeoutError, Exception):
            await asyncio.wait_for(ev.wait(), timeout=RESUME_PACKS_WAIT_S)
    svc = _svc_of(platform)
    if svc is None or not getattr(svc, "enabled", False):
        return
    loop = asyncio.get_running_loop()
    end = loop.time() + RESUME_ACCOUNTS_WAIT_S
    while loop.time() < end:
        try:
            st = svc.status()  # cheap: no network, no disk
        except Exception:  # noqa: BLE001
            return
        if st.get("running") or st.get("error"):
            return
        await asyncio.sleep(1.0)


async def resume_after_restart(d: Any) -> list[str]:
    """:func:`_resume_after_restart`, then — however it ended — the platform
    says the pass is over (``build_resume_done``, v1.398.0 review): the night
    loop holds a night task whose cut-off reply is kept only until then."""
    try:
        return await _resume_after_restart(d)
    finally:
        with contextlib.suppress(Exception):
            d.platform.build_resume_done = True
            from .night import wake_night_loop

            wake_night_loop()


async def _resume_after_restart(d: Any) -> list[str]:
    """THE BOOT'S ONE PASS (v1.391.0): every coding-session reply a restart
    or a crash cut off WHILE IT WORKED is carried on by itself, from its last
    finished step — a new named turn of the same session
    (:func:`start_build_turn` with ``resume_turn``: the same account pin,
    model hold, folder or branch, Local only), and the bell says so
    (``build.resumed`` with ``reason: "restart"``). A reply that cannot be
    (:func:`resume_refusal`, or no kept conversation) keeps v1.389.0's Retry,
    and its kept conversation is dropped. Waits for :func:`_ready_for_resume`
    first; runs after the boot reconciles, as its own task. Returns the
    thread ids carried on."""
    from ...core.events import EventType
    from ...harness import night as _night
    from ...harness import reply_record as RR
    from .chat import _turn_logs

    platform = d.platform
    engine = platform.engine
    await asyncio.to_thread(RR.prune, engine)
    found = await asyncio.to_thread(RR.kept, engine)
    if not found:
        return []
    await _ready_for_resume(platform)
    from ...agents.orchestrator import emergency_stop_on

    if emergency_stop_on(getattr(platform, "config", None)):
        # v1.398.0 (night shift N1): Emergency stop is on — nothing carries
        # on by itself. The kept conversations stay (Retry is still on the
        # page; the next boot with the stop off may carry them on).
        log.info("not carrying on %d cut-off coding repl(ies): Emergency stop is on", len(found))
        return []
    logs = _turn_logs(d)
    resumed: list[str] = []
    for rec in found:
        turn_id, thread_id = rec["turn_id"], rec["thread_id"]
        if not thread_id or logs.get(turn_id) is not None:
            continue  # not a session's, or this process runs it
        why = await asyncio.to_thread(resume_refusal, engine, thread_id, turn_id, rec["waiting"])
        if why in STOPPED_REFUSALS.values():
            # Third plan G19 (RB1, decision G9): shown as stopped, and
            # "Continue from where it stopped" is the user's own press.
            log.info("not carrying on the reply %s of session %s: %s", turn_id, thread_id, why)
            await asyncio.to_thread(keep_stopped_reply, engine, thread_id, turn_id)
            continue
        if why:
            log.info("not carrying on the cut-off reply %s of session %s: %s", turn_id, thread_id, why)
            await asyncio.to_thread(RR.drop, engine, turn_id)
            continue
        new_turn = "bt_" + secrets.token_hex(8)
        try:
            lg = await start_build_turn(d, thread_id, RR.RESUME_QUESTION, new_turn,
                                        continuation=True, resume_turn=turn_id, started_by="restart")
        except ResumeGone:
            # Another resume took it (then this drop finds nothing), or what
            # was kept cannot be used (its question is under a summary now):
            # not resumable — Retry stays.
            await asyncio.to_thread(RR.drop, engine, turn_id)
            continue
        except SessionBusy:
            # A turn of the session is starting or running: the user's own
            # message (their newer question refuses this resume at the next
            # boot, which drops the list), or another pass carrying this very
            # reply on (which takes it). Never dropped HERE: a drop racing
            # that other pass's take would leave the reply carried on by nobody.
            continue
        except HTTPException as exc:
            log.info("carrying on the cut-off reply %s of session %s did not start: %s",
                     turn_id, thread_id, exc.detail)
            if exc.detail in (UNATTENDED_REFUSAL, DELETING_SENTENCE):
                # v1.398.0: Emergency stop turned on during the pass — the
                # kept conversation stays (as when it was on before the pass).
                # Third plan G19 (RB8): ...and so it does while the session
                # is being deleted (a delete that is refused leaves it whole).
                continue
            if exc.detail in (_night.WINDOW_CLOSED, _night.TIME_USED_UP):
                # v1.398.0 review: a NIGHT task's reply cut off by a restart
                # is carried on only inside the window and within its time;
                # its record says why it was not.
                task = await asyncio.to_thread(_night.running_task_for, engine, thread_id)
                if task is not None:
                    await asyncio.to_thread(
                        _night.add_note, engine, task["id"], "restart",
                        "Cut off when Iron Jarvis restarted. "
                        + ("The night window had closed" if exc.detail == _night.WINDOW_CLOSED
                           else "Its time limit was used up")
                        + ", so it was not carried on by itself.",
                    )
            await asyncio.to_thread(RR.drop, engine, turn_id)
            continue
        except Exception:  # noqa: BLE001 — one session never stops the pass
            log.warning("carrying on the cut-off reply %s failed", turn_id, exc_info=True)
            continue
        bus = getattr(platform, "event_bus", None)
        if bus is not None:
            with contextlib.suppress(Exception):
                row = await asyncio.to_thread(S.get_row, engine, thread_id)
                await bus.publish(EventType.BUILD_RESUMED, {
                    "thread_id": thread_id,
                    "title": getattr(row, "title", "") or "",
                    "turn_id": lg.turn_id,
                    "resumed_from": turn_id,
                    "reason": "restart",
                }, session_id=S.session_id_for(thread_id))
        resumed.append(thread_id)
    return resumed


# --------------------------------------------------------------------------- #
# rewind (v1.370.0, IJ harness Phase 7)
# --------------------------------------------------------------------------- #

REWIND_RUNNING = "This session is still answering. Stop it before you rewind it."


def rewind_commit_facts(row: Any, cut_at: Any) -> dict[str, Any]:
    """v1.377.0 (part 2, Phase 6): a rewind to before a message whose work was
    COMMITTED on the session's own branch says so — the files go back as
    changes not committed yet, the commits stay on the branch
    (``branches.commits_since`` / ``commits_note``). ``{}`` for a session with
    no branch or nothing committed since. BLOCKING (git); never raises."""
    from ...harness import branches as B

    try:
        facts = B.facts_of(_setup_of(row))
        commits = B.commits_since(facts, cut_at) if facts else []
    except Exception:  # noqa: BLE001
        return {}
    if not commits or not facts:
        return {}
    branch = facts.get("branch", "")
    return {
        "committed": {"branch": branch, "count": len(commits), "commits": commits[:5]},
        "commits_note": B.commits_note(commits, branch),
    }


async def rewind_session(d: Any, thread_id: str, to: str) -> Any:
    """Rewind the session TO before turn ``to`` (``harness/rewind``): every
    file its turns changed from there on is put back through the undo journal
    — newest first, each through ``POST /undo``'s own code — and the
    conversation is cut back to before that turn's question. ALL OR NOTHING:
    a file that cannot be put back (changed since, no saved copy) is named
    and NOTHING is touched (409 ``problems``). Refused while a turn runs or
    starts (the session is held for the rewind, so none can start during it).
    Returns the answer dict, or a ``JSONResponse`` for a refusal that carries
    more than a sentence."""
    from ...core.events import EventType
    from ...harness import rewind as R
    from .undo import perform_undo

    platform = d.platform
    if thread_id in _COMPACTING:
        return JSONResponse(status_code=409, content={"detail": COMPACTING_SENTENCE})
    if thread_id in _STARTING or _running_turn(d, thread_id):
        return JSONResponse(status_code=409, content={"detail": REWIND_RUNNING})
    _STARTING.add(thread_id)
    try:
        row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        if getattr(row, "archived_at", None) is not None:
            raise HTTPException(status_code=409, detail=ARCHIVED_SENTENCE)
        try:
            plan = await asyncio.to_thread(
                R.plan, platform.engine, platform.config.home, platform.registry, thread_id, to,
                getattr(platform, "permissions", None),
            )
        except R.RewindError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        if plan.problems:
            return JSONResponse(status_code=409, content={
                "detail": R.problems_sentence(plan.problems), "rewound": False, **plan.view(),
            })
        # v1.377.0: read before anything moves (the commits stay either way).
        committed = await asyncio.to_thread(rewind_commit_facts, row, plan.cut_at)
        restored: list[str] = []
        for action_id in plan.actions:
            try:
                await perform_undo(d, action_id)
            except HTTPException as exc:
                # The disk moved between the plan and this revert (a window
                # of milliseconds). Stop HERE and say what already went back;
                # the conversation is left as it was.
                files = ", ".join(plan.action_files.get(action_id) or []) or "a change"
                done = sorted({f for a in restored for f in plan.action_files.get(a) or []})
                return JSONResponse(status_code=409, content={
                    "detail": (
                        f"Rewinding stopped part way: {files} could not be put back ({exc.detail}). "
                        + (f"Already put back: {', '.join(done)}. " if done else "Nothing was put back. ")
                        + "The conversation was not changed."
                    ),
                    "rewound": False, "partial": bool(restored),
                    "restored": done, "not_restored": plan.action_files.get(action_id) or [],
                    **{k: v for k, v in plan.view().items() if k not in ("files",)},
                })
            restored.append(action_id)
        cut = await asyncio.to_thread(
            S.cut_transcript, platform.engine, thread_id, to, plan.keep, plan.cut_at,
        )
        if not cut.get("ok"):
            return JSONResponse(status_code=409, content={
                "detail": (
                    "The files were put back, but the conversation could not be cut back: "
                    f"{cut.get('reason') or 'it could not be saved'}."
                ),
                "rewound": False, "partial": True,
                "restored": [f["rel"] for f in plan.files], **plan.view(),
            })
        # The experience library's half: a reflection still running on a
        # rewound turn stops, and the PROPOSALS made from rewound turns go —
        # they describe work that is no longer there (an accepted lesson was
        # the user's decision and stays).
        from ...harness import library as _library

        _library.cancel_reflections(thread_id, plan.turns)
        dropped = await asyncio.to_thread(_library.forget_turns, platform.engine, thread_id, plan.turns)
        # Next leaps 28-a: the rewound replies' work was thrown away (their
        # files are back as they were): off the loop, never fails the rewind.
        from ...harness import scoreboard as _SB

        with contextlib.suppress(Exception):
            await asyncio.to_thread(_SB.rewound, platform.engine, thread_id, list(plan.turns))
        bus = getattr(platform, "event_bus", None)
        if bus is not None:
            with contextlib.suppress(Exception):
                await bus.publish(EventType.BUILD_REWOUND, {
                    "thread_id": thread_id, "to": to, "turns": len(plan.turns),
                    "files": len(plan.files),
                }, session_id=S.session_id_for(thread_id))
        return {
            "rewound": True, **plan.view(), **committed,
            # v1.397.0 review: a kept attempt stays in the session (said).
            "note": " ".join(p for p in (R.commands_note(plan.commands), plan.attempts_note) if p),
            "messages": cut.get("count", 0),
            "mode": cut.get("mode", S.MODE_ACT),
            "library_dropped": dropped,
            "updated_at": cut.get("updated_at"),
        }
    finally:
        _STARTING.discard(thread_id)


# --------------------------------------------------------------------------- #
# a new session on its own git branch (v1.375.0, part 2 Phase 4)
# --------------------------------------------------------------------------- #


class CreateRefused(Exception):
    """A new session was refused in words (:func:`create_session_row`):
    ``status`` (the route's answer) and, from git, its own ``details``."""

    def __init__(self, message: str, status: int = 400, details: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.details = details


async def create_session_row(d: Any, folder: str, *, title: str, setup: dict[str, Any],
                             branch: "bool | None", start_point: str = "",
                             base: "str | None" = None) -> "tuple[Any, str]":
    """THE ONE CREATE PATH for a session in ``folder`` (v1.398.0, lifted out
    of the route so the night loop makes its sessions exactly as New session
    does): on its own branch ``ij/<name>`` in a worktree beside the
    repository (``harness/branches.start`` — the user's decisions 1 and 2)
    when ``branch`` allows it. A folder that is not in a repository (or git
    not installed) is a session in the folder, exactly as before. ``branch``
    True: a folder that cannot have a branch is refused in words
    (:class:`CreateRefused`); None: it works in the folder and the second
    value says why ("" otherwise); False: the folder directly, no git call.
    Every git call is off the loop. Answers ``(row, branch_note)``.

    Next leaps 24-b: ``start_point`` / ``base`` (a night task queued from a
    Build › Code session's card): the new branch starts from that commit and
    names that base (``branches.start``'s own two, as a branched session's)."""
    from ...harness import branches as B

    engine = d.platform.engine
    if branch is False:
        row = await asyncio.to_thread(S.create, engine, folder, title, setup)
        return row, ""
    info = await asyncio.to_thread(B.inspect_folder, folder)
    if not info["repo"]:
        if branch is True:
            raise CreateRefused(info["note"] or B.NOT_A_REPO, 400)
        row = await asyncio.to_thread(S.create, engine, folder, title, setup)
        return row, ""
    if not info["can_branch"]:
        if branch is True:
            raise CreateRefused(info["note"], 400)
        row = await asyncio.to_thread(S.create, engine, folder, title, setup)
        return row, str(info["note"] or "")
    try:
        if start_point:
            started = await asyncio.to_thread(
                functools.partial(B.start, folder, title=title, start_point=start_point, base=base))
        else:
            started = await asyncio.to_thread(B.start, folder, title=title)
    except B.GitRefused as exc:
        raise CreateRefused(str(exc), exc.status, exc.details or "") from None
    work = started.pop("folder")
    problem = await asyncio.to_thread(S.folder_problem, work)
    if problem:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(B.remove_worktree, d.platform.config.home, started)
        raise CreateRefused(f"The session's worktree cannot be used: {problem}", 400)
    try:
        row = await asyncio.to_thread(
            S.create, engine, work, title, {**setup, B.SETUP_KEY: started},
        )
    except Exception:
        # The session could not be saved: its worktree goes to the trash (the
        # branch stays), never left behind with no session that knows it.
        with contextlib.suppress(Exception):
            await asyncio.to_thread(B.remove_worktree, d.platform.config.home, started)
        raise
    return row, ""


async def _create_on_branch(d: Any, folder: str, body: Any, setup: dict[str, Any],
                            engine_of: Any, full_view: Any) -> Any:
    """``POST /build/sessions``'s branch path (v1.375.0) over
    :func:`create_session_row`: the same answers as before — a refusal from
    git keeps its own status and ``details``; any other refusal is a 400;
    a folder that cannot have a branch (``branch`` None) says why in
    ``branch_note``."""
    try:
        row, note = await create_session_row(d, folder, title=body.title, setup=setup, branch=body.branch)
    except CreateRefused as exc:
        if exc.details or exc.status != 400:
            content: dict[str, Any] = {"detail": str(exc)}
            if exc.details:
                content["details"] = exc.details
            return JSONResponse(status_code=exc.status, content=content)
        raise HTTPException(status_code=400, detail=str(exc)) from None
    view = await asyncio.to_thread(full_view, row)
    if note:
        view["branch_note"] = note
    return view


# --------------------------------------------------------------------------- #
# routes
# --------------------------------------------------------------------------- #


#: Active background VRAM/KV-prefix pre-warm tasks keyed by ``thread_id``
#: (v1.804.0). Tracked so single-flight per session holds and lifespan shutdown
#: cancels & drains every task with zero leaked tasks in tests.
_PREWARM_TASKS: dict[str, asyncio.Task[Any]] = {}


async def shutdown_prewarm_tasks(timeout_s: float = 1.0) -> None:
    """Cancel and await all pending build-session prewarm background tasks."""
    tasks = [t for t in list(_PREWARM_TASKS.values()) if not t.done()]
    _PREWARM_TASKS.clear()
    if not tasks:
        return
    for t in tasks:
        t.cancel()
    try:
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=max(0.1, float(timeout_s)))
    except Exception:  # noqa: BLE001 — shutdown never raises
        pass


def _resolve_prewarm_target(platform: Any, row: Any) -> "tuple[str, str] | None":
    """Return ``(provider, model)`` iff this Build session targets an idle,
    genuine local model server safe to prewarm; else ``None`` (0-call no-op).
    BLOCKING (DB project lookup + cached adapter checks); never makes network
    calls; never raises."""
    try:
        from pathlib import Path
        from types import SimpleNamespace as _NS

        from ...fleet.library import is_cloud_name
        from ...fleet.registry import may_pick_by_itself
        from ...harness.local_tuning import local_server_url, resolve_effective_pair
        from ...projects.locate import project_for_path
        from ...providers import egress as _egress
        from ...providers import own_work as _own_work
        from ...providers.local import is_local_provider
        from ..chat_turn import _harness_model

        setup = S._setup(row)
        folder = S.folder_of(row)
        if not folder or not Path(folder).is_dir():
            return None
        home_folder = S.checkout_of(row) or folder
        engine = getattr(platform, "engine", None)
        project = project_for_path(engine, home_folder) if (home_folder and engine is not None) else None
        prov, mod = _turn_pair(
            platform,
            _NS(provider=str(setup.get("provider") or ""), model=str(setup.get("model") or "")),
            project,
        )
        prov, mod = _harness_model(platform, prov, mod)
        prov, mod = resolve_effective_pair(platform, prov, mod)
        p_low = str(prov or "").strip().lower()
        if (
            not p_low
            or p_low in ("auto", "mock")
            or not is_local_provider(p_low)
            or not may_pick_by_itself(p_low)
        ):
            return None
        fnode = None
        fleet_reg = getattr(platform, "fleet", None)
        if fleet_reg is not None and p_low.startswith("fleet-"):
            fnode = fleet_reg.get(p_low[len("fleet-"):])
            if fnode is not None and (
                getattr(fnode, "source", "") == "peer"
                or bool(getattr(fnode, "peer_id", ""))
            ):
                return None
        providers = getattr(platform, "providers", None)
        if providers is None:
            return None
        try:
            if not providers.available(prov):
                return None
        except Exception:  # noqa: BLE001
            return None
        adapter = providers.get(prov, mod or None)
        inner = _egress._innermost(adapter)
        inner_node = getattr(inner, "node", None)
        if inner_node is not None and (
            getattr(inner_node, "source", "") == "peer"
            or bool(getattr(inner_node, "peer_id", ""))
        ):
            return None
        resolved_model = str(mod or getattr(inner, "model", "") or "").strip()
        if (
            not resolved_model
            or is_cloud_name(resolved_model)
            or is_cloud_name(str(getattr(inner, "model", "") or ""))
        ):
            return None
        if _egress.proxy_routes_to_cloud(prov, resolved_model, providers):
            return None
        # Fail closed on unverified LiteLLM proxies: never rely solely on
        # adapter._can_prewarm when upstream routing is unknown/non-local.
        node_kind = str(
            getattr(fnode, "kind", "")
            or getattr(inner_node, "kind", "")
            or getattr(inner, "kind", "")
            or ""
        ).strip().lower()
        if node_kind == "litellm":
            up_fn = getattr(providers, "upstream_place", None)
            if not callable(up_fn) or up_fn(prov, resolved_model) != "local":
                return None
        if not callable(getattr(inner, "prewarm_prefix", None)):
            return None
        target_url = (
            str(getattr(inner, "_native_endpoint", "") or "").strip()
            or str(getattr(inner, "_endpoint", "") or "").strip()
            or str(getattr(inner, "base_url", "") or "").strip()
            or local_server_url(platform, prov, resolved_model)
        )
        if not target_url or not _egress.private_host(target_url):
            return None
        if _own_work.interactive_local_busy(target_url) or _own_work.own_calls(target_url) > 0:
            return None
        can_fn = getattr(inner, "_can_prewarm", None)
        if callable(can_fn) and not can_fn(target_url):
            return None
        return prov, resolved_model
    except Exception:  # noqa: BLE001 — fail closed
        return None


async def _build_static_prewarm_prefix(
    d: Any, row: Any, prov: str, mod: str
) -> "tuple[str, list[dict[str, Any]], str]":
    """Build the EXACT static ``(system, tools, prefix_hash)`` for a local Build
    session using the identical prompt/harness assembly path as
    ``start_build_turn -> stream_chat_turn`` (0 LLM calls, 0 DB writes, 0
    side-effects), so speculative VRAM/KV pre-warm hits Turn 1's KV prefix
    byte-for-byte."""
    from ...harness import branches as _branches
    from ...harness import compact as _compact
    from ...harness import prefix_cache as _prefix_cache
    from ...harness import team as _team
    from ...harness.preview import local_address, reset_preview, set_preview
    from ...personas import PersonaStore
    from ...projects.locate import project_for_path
    from ...providers import egress as _egress
    from .. import chat_turn as _chat_turn
    from ..chat_prefix import begin as _stable_begin
    from ..chat_prompt import ChatPrompt as _ChatPrompt
    from ..chat_prompt import holds_little as _holds_little
    from ..chat_turn import (
        _gather_grounding,
        _load_project,
        _profile_section,
        _resolve_persona,
        _resolve_tool_workspace,
        _workspace_grounding_block,
        normalize_approval_mode,
    )
    from ..schemas import ChatBody, ChatMessageBody

    platform = d.platform
    setup = _setup_of(row)
    thread_id = str(getattr(row, "id", "") or "")
    folder = S.folder_of(row)
    plan_mode = S.mode_of(row) == S.MODE_PLAN
    project = await asyncio.to_thread(project_for_path, platform.engine, S.checkout_of(row))
    pid = project.id if project is not None else ""
    _history, _summary = await asyncio.to_thread(_compact.history_for_turn, row)
    effective_local = await _egress.effective_local_only(
        platform.engine, setup.get("local_only") is True, thread_id
    )
    preview_url = local_address(str(setup.get("preview_url") or ""))
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content="")],
        provider=prov,
        model=mod,
        reasoning=str(setup.get("reasoning") or ""),
        approval_mode=str(setup.get("approval_mode") or ""),
        workspace_dir=folder,
        project_id=pid,
        thread_id=thread_id,
        mcp_cards=True,
        local_only=setup.get("local_only") is True,
    )
    personas = getattr(d, "_PERSONAS", {})
    preview_token = set_preview(preview_url)
    summary_token = _compact.set_summary(_summary)
    branch_token = _branches.set_turn_branch(_branches.facts_of(setup), folder)
    team_token = _team.set_team(_team.from_setup(setup))
    try:
        with _egress.local_only_scope(effective_local):
            persona_coro = asyncio.to_thread(
                lambda: _resolve_persona(
                    PersonaStore(platform.engine),
                    personas,
                    "",
                    getattr(platform.config, "default_persona", ""),
                )
            )
            profile_coro = asyncio.to_thread(_profile_section, platform)
            if pid:
                persona, profile_text, resolved_proj = await asyncio.gather(
                    persona_coro,
                    profile_coro,
                    asyncio.to_thread(_load_project, platform, pid),
                )
            else:
                persona, profile_text = await asyncio.gather(persona_coro, profile_coro)
                resolved_proj = None

            where_line = _chat_turn.model_where_line(platform, prov, mod)
            prompt = _ChatPrompt(
                short=await asyncio.to_thread(_holds_little, platform, prov, mod),
            )
            prompt.head(
                persona=persona,
                where_line=where_line,
                profile=profile_text,
                coding=True,
                browser="",
            )
            ws_task = (
                _chat_turn._none_on_error(asyncio.to_thread(
                    _resolve_tool_workspace,
                    platform.config.home / "uploads",
                    folder,
                    (resolved_proj.root or "") if resolved_proj is not None else "",
                ))
                if folder
                else None
            )
            grounding, brain = await asyncio.gather(
                _gather_grounding(d, body, pid=pid or None, resolved_proj=resolved_proj, recall_query=""),
                _chat_turn.brain_turn(d, pid or None, "", writers=True),
            )
            grounding.live_beside = False
            prompt.grounding(grounding, brain, body, platform)
            harness, harness_rules = await _chat_turn._build_harness(
                d,
                body,
                "auto",
                provider=prov,
                model=mod,
                resolved_proj=resolved_proj,
                grounding=grounding,
                stream=True,
                low_trust=False,
                approval_mode=normalize_approval_mode(getattr(body, "approval_mode", "")),
                text_only=False,
                plan_mode=plan_mode,
                ask_user=True,
                session_id=S.session_id_for(thread_id),
            )
            prompt.coding_exits(harness)
            grounding.harness = True
            prompt.brain_without_tools(brain)
            prompt.roster(grounding)
            if ws_task is not None:
                ws_resolved = await ws_task
                prompt.folder(_workspace_grounding_block(folder, ws_resolved))
            prompt.coding(harness_rules, harness)
            armed = list(harness.plan.armed)
            ask_armed = list(harness.plan.ask)
            tools = harness.specs(platform.registry)
            stable = await _stable_begin(d, body, harness="auto", low_trust=False)
            prompt.briefs(stable, {*armed, *ask_armed}, platform, "")
            if armed or ask_armed:
                prompt.app_notes(
                    await asyncio.to_thread(_chat_turn.app_instructions, [*armed, *ask_armed])
                )
            stable_sys, _msgs, _active = _prefix_cache.stabilize_local_coding_prompt(
                system=prompt.system + prompt.tail,
                messages=[],
                harness=harness,
                provider=prov,
                session_key=thread_id,
                query_tail=prompt.tail,
            )
            digest = _prefix_cache.static_prefix_digest(stable_sys, tools)
            return stable_sys, tools, digest
    finally:
        _team.reset_team(team_token)
        _branches.reset_turn_branch(branch_token)
        _compact.reset_summary(summary_token)
        reset_preview(preview_token)


def register(app: FastAPI, d: Any) -> None:
    engine_of = lambda: d.platform.engine  # noqa: E731 — read live (tests swap the platform)

    def _session_or_404(thread_id: str) -> Any:
        row = S.get_row(engine_of(), thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        return row

    def _with_older(row: Any) -> "tuple[Any, int | None]":
        """48-b: the session's row as it is NOW and how many of its lines
        moved to its older lines (where its live ``messages[0]`` sits), read
        as ONE under the conversation lock — a turn that moved lines between
        two reads would show one twice or miss one at the join (the chat's
        48-a rule). The row is read again here: the copy a caller holds may
        be older than the count. BLOCKING (every caller is off the loop)."""
        from ...core.db import CONVERSATION_WRITE_LOCK
        from .. import chat_append as _older

        with CONVERSATION_WRITE_LOCK:
            fresh = S.get_row(engine_of(), row.id)
            if fresh is None:
                return row, None
            return fresh, _older.older_count(engine_of(), fresh.id)

    def _full_view(row: Any) -> dict[str, Any]:
        row, older = _with_older(row)
        # v1.375.0: a session on its own branch is named by the folder the
        # user picked (S.checkout_of — the session's folder otherwise).
        folder = S.checkout_of(row)
        names = S.folder_names(engine_of(), [folder]) if folder else {}
        view = S.session_view(row, states=TURNS.thread_states(), names=names, full=True)
        # v1.544.0: this daemon takes comments on changed code with a message.
        view["takes_comments"] = True
        # 48-b: how many lines this session keeps beyond its live ones (the
        # Code view scrolls back to them; ``GET /chat/threads/{id}/older``
        # reads them). Absent when the session went while it was read.
        if older is not None:
            view["older"] = older
        try:
            queued = json.loads(getattr(row, "queued_json", "") or "[]")
        except (TypeError, ValueError):
            queued = []
        view["queued"] = [q for q in queued if isinstance(q, dict)] if isinstance(queued, list) else []
        # v1.414.0: each reply's preference question with its CURRENT answer
        # (kept / declined / gone), read from the row — one indexed read.
        from ...learning.preferences import fold_suggestion_states

        view["messages"] = fold_suggestion_states(engine_of(), view.get("messages"))
        # v1.499.0: each reply's client question with its CURRENT answer
        # (yes / no / gone), read from the client record — one indexed read.
        from ...workmap.clients.store import fold_question_states

        view["messages"] = fold_question_states(engine_of(), view.get("messages"))
        view["turn_id"] = _running_turn(d, row.id) if view["running"] else ""
        # v1.377.0 (part 2, Phase 6): Compact is writing this session's summary
        # right now — a screen that comes back to it mid-Compact says
        # "Summarizing earlier turns…" (a send would be refused meanwhile).
        view["compacting"] = row.id in _COMPACTING
        # v1.402.0: an approved plan's act turn is due or starting — the
        # screen keeps reading until it runs, then follows it.
        view["plan_run"] = plan_run_pending(row.id)
        # v1.368.0: the session's account (with its live status, from the
        # CACHED snapshot) and which vendor its model belongs to ("" = a
        # local model or an API key: no account; the header names the place).
        from ...harness import build_accounts as BA

        setup = _setup_of(row)
        svc = _svc_of(d.platform)
        view["account"] = BA.session_account(
            svc, str(setup.get("account") or ""), str(setup.get("account_name") or ""),
        )
        view["account_vendor"] = (
            (view["account"] or {}).get("vendor")
            or BA.vendor_of(d.platform, str(setup.get("provider") or ""))
        )
        # v1.393.0 review: the waiting card's words name the group the LOOP
        # would move the reply within NOW (the live groups — `resume_due`'s own
        # rule), never the group stored when the wait was armed: a wait the
        # press armed, or one armed before the group was made, moves too, and
        # an account taken out of its group no longer does. The stored record
        # (who says the limit on the bell) is unchanged.
        # Third plan RB6: why the "Resume when ready" wait ended without
        # carrying the reply on — said on its card (``wait_ended``, stored
        # with it since v1.529.0), only while no wait is armed.
        ended = wait_ended_words(setup)
        if isinstance(view.get("account_limit"), dict):
            card = {k: v for k, v in view["account_limit"].items() if k != "wait_ended"}
            view["account_limit"] = {**card, "wait_ended": ended} if ended else card
        wait = view.get("account_wait")
        if isinstance(wait, dict):
            wait = {k: v for k, v in wait.items() if k != "group"}
            account = str(setup.get("account") or "")
            if account and wait.get("account") == account and _may_move(setup):
                group = BA.group_partners(
                    svc, getattr(getattr(d.platform, "config", None), "account_groups", None), account,
                )
                if group:
                    wait["group"] = group
            view["account_wait"] = wait
        if view.get("no_folder"):
            # v1.379.0: where a session with no folder makes its own folder
            # (the header says it before the first turn makes it).
            view["work_root"] = str(d.platform.config.chat_files_dir)
        # v1.403.0 (the coding-session team): ONLY when a team is set — the
        # lead's model and each member's, with its state from CACHED reads
        # (never a vendor call, never a sign-in check started from here).
        from ...harness.team import session_view as _team_view

        team_view = _team_view(d.platform, setup)
        if team_view is not None:
            view["team"] = team_view
        # Next leaps 23-c (review 1): a council HOST names the Build › Code
        # session it serves — a link that reaches it anyway opens THAT one.
        from ...harness.council_hosts import host_of as _council_host_of

        _host = _council_host_of(row)
        if _host is not None:
            view["council_of"] = _host["of"]
        # v1.805.0 (Native Swarm): additive flag telling Chat › Code whether
        # this session has a live or recorded Swarm turn (off-loop check).
        from ...harness.swarm_runtime import has_swarm_for_thread as _has_swarm

        view["has_swarm"] = _has_swarm(d.platform.config.home, row.id)
        return view

    def _vendor_switch(setup: dict[str, Any], provider: "str | None") -> dict[str, Any]:
        """A model pick on ANOTHER vendor moves the session to that vendor's
        Default account (or, with none / a local model / an API key, to no
        account); the same vendor keeps the account. Cached reads only."""
        from ...harness import build_accounts as BA

        platform = d.platform
        new_vendor = BA.vendor_of(platform, str(provider or ""))
        if not setup.get("account"):
            return {}
        held = BA.find(_svc_of(platform), str(setup.get("account")))
        old_vendor = (held or {}).get("vendor") or BA.vendor_of(platform, str(setup.get("provider") or ""))
        if new_vendor == old_vendor:
            return {}
        row = BA.default_for(_svc_of(platform), new_vendor) if new_vendor else None
        if row is None:
            return {"account": None, "account_name": None, "account_wait": None, "account_limit": None,
                    "account_moves": None}
        return {"account": row["id"], "account_name": row["name"], "account_wait": None,
                "account_limit": None, "account_moves": None}

    @app.get("/build/accounts")
    def build_accounts() -> dict[str, Any]:
        """The account list behind a session's account chip (v1.368.0):
        ``{claude: [...], codex: [...], iron_proxy: {enabled, running,
        needs_update, note}}`` — each account ``{id, name, vendor,
        vendor_label, provider, default, plan, plan_label, status}`` with
        ``status`` ``ready`` | ``limit`` (+ ``resets_at``, ``limit_kind``) |
        ``needs_sign_in`` | ``usage`` (+ ``usage: {percent, window,
        window_mins, resets_at}``). From the CACHED snapshot — the chip never
        makes Iron-Proxy run every CLI's status command (v1.302.0); a Claude
        account whose plan Iron-Proxy does not know yet has it read in the
        background (at most every 10 minutes)."""
        from ...harness import build_accounts as BA

        svc = _svc_of(d.platform)
        view = BA.accounts_view(svc)
        BA.kick_plan_reads(svc, view["claude"])
        return view

    @app.post("/build/accounts/{account_id}/default")
    async def make_default_account(account_id: str) -> dict[str, Any]:
        """"Make default": this account goes FIRST in its vendor's order —
        Iron-Proxy's own order, changed through the same reorder the
        Connections card uses. Answers the account list."""
        from ...harness import build_accounts as BA
        from ...iron_proxy.client import IronProxyError

        svc = _svc_of(d.platform)
        if svc is None or not getattr(svc, "enabled", False):
            raise HTTPException(status_code=409, detail=ACCOUNT_OFF)
        snap = BA.snapshot(svc)
        if snap is None:
            raise HTTPException(status_code=409, detail=BA.NOT_READ_NOTE)
        row = BA.find(svc, account_id)
        if row is None:
            raise HTTPException(status_code=404, detail=ACCOUNT_UNKNOWN)
        proxy = BA.VENDORS[row["vendor"]]["proxy"]
        profiles, _states = snap
        ids = [str(p.get("id")) for p in sorted(
            (p for p in profiles if p.get("provider") == proxy), key=lambda p: p.get("order") or 0,
        )]
        ordered = [account_id] + [i for i in ids if i != account_id]
        client = await asyncio.to_thread(svc.client)
        if client is None:
            raise HTTPException(status_code=409, detail=svc.status().get("error") or BA.NOT_READ_NOTE)
        try:
            await asyncio.to_thread(client.reorder, proxy, ordered)
        except IronProxyError as exc:
            from .iron_proxy import _said

            raise HTTPException(status_code=409 if exc.status in (None, 401) else 502,
                                detail=_said(exc)) from None
        await asyncio.to_thread(svc.refresh_accounts)
        return BA.accounts_view(svc)

    @app.get("/build/sessions")
    def build_sessions(archived: str = "") -> dict[str, Any]:
        """Every IJ harness session grouped by its folder (newest first).
        ``archived=1`` includes the archived ones (each row says so)."""
        include = str(archived or "").strip().lower() in ("1", "true", "yes", "all")
        out = S.list_grouped(engine_of(), include_archived=include, states=TURNS.thread_states())
        # v1.379.0: where a session started with no folder keeps its files
        # (New session says so in one line).
        out["work_root"] = str(d.platform.config.chat_files_dir)
        return out

    @app.post("/build/sessions", status_code=201)
    async def create_build_session(body: BuildSessionCreate) -> dict[str, Any]:
        """A new coding session (:func:`_make_build_session`).

        Idea 39 (39-b), "Start a coding session here" in a chat: with
        ``first_message`` the session's first turn starts AT ONCE with those
        words (the user's own request, sent by the press; never the model's),
        and the answer names it (``started_turn``). With ``chat_thread_id``
        too, the session keeps that chat in its setup, its live card's line
        is written into the chat, and when the first reply ends it comes home
        there as one report (``daemon/start_here``). A Local only chat's
        session is Local only. A chat that is gone (or a phone or coding
        conversation) starts nothing; a turn that cannot start leaves no empty
        session behind. One session per request: a second press for the same
        ``request_turn`` (two windows) gets the first session back."""
        from ...agents.chat_delivery import stampable_chat
        from ...agents.hand_off_guard import clean_turn, held
        from ...providers.egress import LOCAL_ONLY_UNREAD_START_WORDS, thread_local_only_read
        from .. import start_here as _start

        first = (body.first_message or "").strip()
        if len(first) > MAX_TURN_CHARS:
            raise HTTPException(status_code=413, detail="That message is too long.")
        chat = ""
        engine = engine_of()
        if (body.chat_thread_id or "").strip():
            chat = await asyncio.to_thread(stampable_chat, engine, body.chat_thread_id)
            if not chat:
                raise HTTPException(status_code=404, detail=_start.NO_CHAT_WORDS)
            if not first:
                raise HTTPException(status_code=400, detail="Write a message first.")
            # H-14: read fail closed: a switch that cannot be read starts
            # nothing (it used to start an ordinary session).
            _lo = await asyncio.to_thread(thread_local_only_read, engine, chat)
            if _lo is None:
                raise HTTPException(status_code=503, detail=LOCAL_ONLY_UNREAD_START_WORDS)
            if _lo:
                body.local_only = True
        body.chat_thread_id = chat
        if body.sealed:
            # 29-b: a sealed session works on its own copy (never the folder
            # itself) and needs the folder's room set up first: checked
            # BEFORE anything is made.
            from ...harness import sealed_session as _SS
            from .build_sealed import refusal as _sealed_refusal

            if not (body.folder or "").strip():
                return _sealed_refusal(_SS.SealRefused(_SS.NO_FOLDER, status=400, code=_SS.CODE_NEEDS_COPY))
            if body.branch is False:
                return _sealed_refusal(_SS.SealRefused(_SS.NEEDS_COPY, status=400, code=_SS.CODE_NEEDS_COPY))
            body.branch = True
            try:
                # Review of 29-e (round 4): with its repository, as the switch
                # checks it (``check_on``): a sign-in there is refused now.
                await asyncio.to_thread(_SS.new_session_ready, d.platform, S.resolved_folder(body.folder))
            except _SS.SealRefused as exc:
                return _sealed_refusal(exc)
        turn = clean_turn(body.request_turn) if chat else ""
        guard = f"code:{turn}" if turn else ""
        async with held(engine, guard):
            if guard:
                earlier = await asyncio.to_thread(_start.card_from_turn, engine, chat, _start.START_CODING, turn)
                if earlier is not None:
                    try:
                        row = await asyncio.to_thread(_session_or_404, earlier["id"])
                    except HTTPException:
                        row = None  # deleted since: this press starts a new one
                    if row is not None:
                        view = await asyncio.to_thread(_full_view, row)
                        view["started_turn"] = earlier.get("turn", "")
                        return view
            view = await _make_build_session(body)
            if body.sealed:
                # 29-b: its switch on and its room's setup started; a refusal
                # now leaves no session behind.
                from ...harness import sealed_session as _SS
                from .build_sealed import refusal as _sealed_refusal
                from .build_sealed import start_setup as _sealed_setup

                made = str(view.get("id") or "")
                try:
                    plan = await asyncio.to_thread(_SS.turn_on, d.platform, made)
                except _SS.SealRefused as exc:
                    with contextlib.suppress(Exception):
                        await delete_build_session(made, only_if_empty="1")
                    return _sealed_refusal(exc)
                _sealed_setup(d, made, plan)
                view = await asyncio.to_thread(_full_view, await asyncio.to_thread(_session_or_404, made))
            if not first:
                return view
            sid = str(view.get("id") or "")
            turn_id = "bt_" + secrets.token_hex(8)
            try:
                lg = await start_build_turn(d, sid, first, turn_id)
            except (SessionBusy, HTTPException) as exc:
                # Nothing was asked in it: the empty session is not kept.
                with contextlib.suppress(Exception):
                    await delete_build_session(sid, only_if_empty="1")
                if isinstance(exc, HTTPException):
                    raise
                raise HTTPException(status_code=409, detail=RUNNING_SENTENCE) from None
            if chat:
                line = _start.card_line(_start.START_CODING, sid, turn=turn_id, from_turn=turn)
                if line is not None:
                    await asyncio.to_thread(_start.write_card, d.platform, chat, line)
                name = str(view.get("folder_name") or view.get("title") or "")
                hook = _start.coding_reply_hook(d.platform, chat, sid, name, turn_id, lg,
                                                local_only=body.local_only is True)
                # Off the loop: a turn that already ended calls it at once.
                await asyncio.to_thread(lg.on_end, hook)
        view = await asyncio.to_thread(_full_view, await asyncio.to_thread(_session_or_404, sid))
        view["started_turn"] = turn_id
        return view

    async def _make_build_session(body: BuildSessionCreate) -> dict[str, Any]:
        """A new session working in ``folder``. The folder must be usable
        (``fs_policy.root_problem``: absolute, on this PC, allowed, and
        writable) — refused with the reason otherwise. v1.379.0: no folder
        at all is a session that works in its OWN folder under the chat files
        folder, made with its first turn (no git, no branch)."""
        folderless = not (body.folder or "").strip()
        if folderless and body.branch is True:
            raise HTTPException(status_code=400, detail=NO_FOLDER_NO_BRANCH)
        folder = "" if folderless else S.resolved_folder(body.folder)
        if not folderless:
            problem = await asyncio.to_thread(S.folder_problem, folder)
            if problem:
                raise HTTPException(status_code=400, detail=f"This folder cannot be used: {problem}")
        mode = (body.mode or "").strip().lower()
        if mode and mode not in S.MODES:
            raise HTTPException(status_code=400, detail="mode must be 'act' or 'plan'")
        setup = {
            k: v for k, v in {
                "provider": body.provider, "model": body.model, "reasoning": body.reasoning,
                "approval_mode": body.approval_mode, "mode": mode,
            }.items() if v
        }
        # v1.368.0: the session's ONE account — the one asked for, else the
        # Default of the vendor its model uses (the account the list badges
        # Default, whatever its status). Iron-Proxy off / no account for that vendor / a local model
        # or an API key: none (exactly Phase 4). Off the loop: the vendor of a
        # keyless API provider is read through provider availability.
        setup = await asyncio.to_thread(_with_initial_account, d.platform, setup, body.account.strip())
        # v1.403.0 (the coding-session team): the team asked for, else the
        # folder's saved team; checked against the model team as it is NOW
        # (off the loop: registry reads). A 400 in one sentence.
        from ...harness import team as _team

        if "team" in body.model_fields_set:
            try:
                team = await asyncio.to_thread(_team.validate, d.platform, body.team)
            except _team.TeamRefused as exc:
                raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        else:
            team = await asyncio.to_thread(_team.folder_team, engine_of(), folder) if folder else None
            if team is not None:
                try:
                    team = await asyncio.to_thread(_team.validate, d.platform, team)
                except _team.TeamRefused:
                    # A saved default whose member is gone since: the session
                    # starts solo rather than not at all (the folder's view
                    # still shows what was saved).
                    team = None
        if team is not None:
            setup[_team.SETUP_KEY] = team
        if body.local_only:
            setup["local_only"] = True
        if body.cap is not None:
            # v1.412.0 review: the cap is kept EXACTLY as sent or the create is
            # refused (the PATCH's rule, v1.392.0 review) — never half-kept.
            from ...harness.reply_cap import SETUP_KEY as _CAP_KEY
            from ...harness.reply_cap import strict as _strict_cap

            cleaned = _strict_cap(body.cap)
            if cleaned is None:
                raise HTTPException(status_code=400, detail=CAP_REFUSED)
            setup[_CAP_KEY] = cleaned
        if (body.chat_thread_id or "").strip():
            # Idea 39 (39-b): the chat that started it (checked by the route).
            setup["chat_thread_id"] = body.chat_thread_id.strip()
        if folderless:
            row = await asyncio.to_thread(
                S.create, engine_of(), "", body.title, {**setup, S.NO_FOLDER_KEY: True},
            )
            return await asyncio.to_thread(_full_view, row)
        if body.branch is False:
            # v1.375.0: "work in the folder directly" — exactly the old path,
            # no git call at all.
            row = await asyncio.to_thread(S.create, engine_of(), folder, body.title, setup)
            return await asyncio.to_thread(_full_view, row)
        return await _create_on_branch(d, folder, body, setup, engine_of, _full_view)

    @app.get("/build/sessions/{thread_id}")
    def get_build_session(thread_id: str) -> dict[str, Any]:
        """One session: its folder (and the folder's name), mode, plan,
        setup, transcript, queue, and the running turn's id (to rejoin with
        ``GET /chat/turns/{id}/stream``)."""
        return _full_view(_session_or_404(thread_id))

    @app.get("/build/sessions/{thread_id}/browser")
    def build_agent_browser(thread_id: str) -> dict[str, Any]:
        """v1.376.0 (part 2, Phase 5): what the session's AGENT'S BROWSER
        last saw, for the Browser pane — ``{view: null}`` when it has not
        opened a page, else ``{view: {open, where, blank, title, at, shot,
        shot_at, note, closed_reason?}}`` (``where``: host and path, never
        the raw address — a query string can carry a token; ``blank``: a
        blank page; ``shot``: whether ``…/browser/shot`` has a
        picture). In memory, never a browser call: the pane reads it on
        open, when a page tool of the session finishes and when a turn ends."""
        from ...harness.page_browser import BROWSERS

        _session_or_404(thread_id)
        return {"view": BROWSERS.view(S.session_id_for(thread_id))}

    @app.get("/build/sessions/{thread_id}/browser/shot")
    def build_agent_browser_shot(thread_id: str) -> Any:
        """The picture behind ``…/browser`` (a JPEG of what the agent's
        browser showed after its last action); 404 when there is none."""
        from fastapi.responses import Response

        from ...harness.page_browser import BROWSERS

        _session_or_404(thread_id)
        data = BROWSERS.shot(S.session_id_for(thread_id))
        if not data:
            raise HTTPException(status_code=404, detail="The agent's browser has no picture yet.")
        return Response(content=data, media_type="image/jpeg")

    @app.get("/build/sessions/{thread_id}/programs")
    def build_session_programs(thread_id: str) -> dict[str, Any]:
        """v1.404.0 (the Session tab): the programs this session started in
        the background (``process_start``), newest first, each ``{id,
        command, running, left_running, stopped, exit_code, ran_s,
        started_s}`` — the command masked and cut to one line, never its
        output or a pid — and ``others``: how many of its commands left a
        program running with no handle to it (``npm run dev &``; they end
        with the session). A helper's own programs run under the helper's run
        and are not here. In memory (a ``poll`` and a Job query per program),
        except for a SEALED session whose room runs with a page door: then
        ``room`` is read too, which starts one bounded engine ``exec`` (the
        room's ``/proc/net/tcp``, 30 s at most) per read; the page polls only
        while the tab is shown and something runs. Sync: the threadpool runs
        it."""
        from ...core import procs
        from ...harness.process import program_rows
        from ...harness.sealed_session import room_view

        row = _session_or_404(thread_id)
        session = S.session_id_for(thread_id)
        out: dict[str, Any] = {"programs": program_rows(session), "others": procs.kept_running(session)}
        # 29-b: what the session's sealed room holds (None when not sealed).
        out["room"] = room_view(d.platform, thread_id, _setup_of(row))
        return out

    @app.post("/build/sessions/{thread_id}/programs/{program_id}/stop")
    def stop_build_session_program(thread_id: str, program_id: str) -> dict[str, Any]:
        """v1.404.0: the user's Stop on the Session tab — that program and
        everything it started (the ``process_stop`` tool's own stop). It stays
        listed, as stopped, so the session's next read of it says so. 404 for
        an unknown session or program. Sync (a tree kill blocks): the
        threadpool runs it."""
        from ...harness.process import CouldNotStop, stop_program

        _session_or_404(thread_id)
        try:
            row = stop_program(S.session_id_for(thread_id), program_id)
        except CouldNotStop as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        if row is None:
            raise HTTPException(status_code=404, detail="That program is no longer listed for this session.")
        return {"program": row}

    @app.patch("/build/sessions/{thread_id}")
    async def patch_build_session(thread_id: str, body: BuildSessionPatch) -> dict[str, Any]:
        """PARTIAL: title, model / provider / reasoning, approval mode, mode
        ("act" | "plan"), local only. The folder never changes.

        Third plan G20 (RB3, decision G14): while a reply RUNS, a change of the
        level or Plan answers ``applies`` — ``"now"`` when it is stricter (Plan
        switched on, or a stricter level: the running reply takes it from its
        next step, ``LevelWatch``), ``"next_reply"`` when it is looser (Plan
        switched off, or a looser level: from the user's next message; the
        running reply keeps its own). No ``applies`` while no reply runs.
        Local only switched on or off while a reply runs answers
        ``applies_local_only: "next_reply"`` (its own key: one PATCH may change
        both): the running reply keeps the model it started with. Everything
        else here (model, account, effort, the reply limit, the team) applies
        from the next reply, as before."""
        from ...phone.context import from_phone

        if from_phone() and "local_only" in body.model_fields_set and body.local_only is False:
            # Next leaps 11-a: Local only is turned off on the PC, never from
            # a paired phone (turning it on is allowed).
            raise HTTPException(
                status_code=403,
                detail="Local only is turned off on your PC, not from your phone. Open this on your PC: Chat › Code.",
            )
        running = thread_id in _STARTING or bool(_running_turn(d, thread_id))
        before, view = await asyncio.to_thread(_patch_session_now, thread_id, body)
        if running and ({"approval_mode", "mode"} & body.model_fields_set):
            applies = level_applies(before, view.get("setup", {}) | {"mode": view.get("mode")})
            if applies:
                view["applies"] = applies
        if running and "local_only" in body.model_fields_set:
            # Third plan G20 (the lead's follow-up to RB3): Local only is read
            # ONCE when a reply starts (the lane's scope and route), so a
            # change now — on or off — reaches the user's next message only;
            # the running reply keeps the model it started with. Its own key,
            # so a PATCH that changes the level too keeps both answers.
            was_on = before.get("local_only") is True
            now_on = view.get("setup", {}).get("local_only") is True
            if was_on != now_on:
                view["applies_local_only"] = APPLIES_NEXT_REPLY
        return view

    def _patch_session_now(thread_id: str, body: BuildSessionPatch) -> "tuple[dict[str, Any], dict[str, Any]]":
        """The PATCH's own work: ``(setup before, the session's view after)``.
        BLOCKING (row reads and the write)."""
        current = _setup_of(_session_or_404(thread_id))
        setup: dict[str, Any] = {}
        fields = body.model_fields_set
        for key in ("provider", "model", "reasoning", "approval_mode"):
            if key in fields:
                value = getattr(body, key)
                setup[key] = value if value else None
        # v1.368.0: the account decides the vendor. An explicit account wins
        # (validated against the cached snapshot); a model pick on another
        # vendor moves the session to that vendor's Default account.
        if "account" in fields:
            patch = account_patch(
                d.platform, current, (body.account or "").strip(),
                (body.model or None) if "model" in fields else None,
            )
            if "model" in fields and patch.get("account"):
                patch.pop("model", None)  # the user's own pick (set above) wins
            setup.update(patch)
        elif "provider" in fields:
            setup.update(_vendor_switch(current, body.provider))
        if "mode" in fields and body.mode is not None:
            mode = body.mode.strip().lower()
            if mode not in S.MODES:
                raise HTTPException(status_code=400, detail="mode must be 'act' or 'plan'")
            setup["mode"] = "plan" if mode == S.MODE_PLAN else None
        if "local_only" in fields and body.local_only is not None:
            setup["local_only"] = True if body.local_only else None
        if "cap" in fields:
            # v1.392.0 (decision 8): set, change or remove the session's cap.
            # It applies from the NEXT reply (a running one keeps its own).
            from ...harness.reply_cap import SETUP_KEY as _CAP_KEY
            from ...harness.reply_cap import strict as _strict_cap

            if body.cap is None:
                setup[_CAP_KEY] = None
            else:
                # v1.392.0 review: kept EXACTLY as sent or refused — never
                # half-kept (a wrong dollar figure beside good minutes used to
                # be dropped in silence, 200).
                cleaned = _strict_cap(body.cap)
                if cleaned is None:
                    raise HTTPException(status_code=400, detail=CAP_REFUSED)
                setup[_CAP_KEY] = cleaned
        if "team" in fields:
            # v1.403.0 (the coding-session team): set, change or remove the
            # session's team — checked against the model team as it is now
            # (a 400 in one sentence); null or no workers = solo. From the
            # NEXT reply (a running one keeps its own).
            from ...harness import team as _team

            try:
                team = _team.validate(d.platform, body.team)
            except _team.TeamRefused as exc:
                raise HTTPException(status_code=exc.status, detail=str(exc)) from None
            setup[_team.SETUP_KEY] = team
        title = body.title if "title" in fields else None
        row = S.update(engine_of(), thread_id, title=title, setup=setup)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        return current, _full_view(row)

    @app.post("/build/sessions/{thread_id}/archive")
    async def archive_build_session(thread_id: str, body: ChatArchiveBody | None = None) -> Any:
        """Archive a session: the chat archive's rules (a session running
        something answers 409 and lists it, unless ``stop``), and the
        programs it started are stopped (``procs.end_session``)."""
        from .chat import archive_thread

        await asyncio.to_thread(_session_or_404, thread_id)
        out = await archive_thread(
            engine_of(), thread_id, bool(body is not None and body.stop), noun="session",
        )
        if isinstance(out, dict):
            # v1.368.0 review: an archived session's "Resume when ready" wait
            # ENDS — the wait loop skips archived sessions, so a wait left on
            # the row came due the moment the session was unarchived, and
            # the daemon carried on with work the user had put away.
            await asyncio.to_thread(S.update, engine_of(), thread_id, setup={"account_wait": None})
            # v1.370.0 review: an archived session is left — its library
            # reflection runs now over the turns noted since the last one
            # (still only when its account has room; never raises).
            from ...harness import library as _library

            _library.flush(d.platform, thread_id)
            # v1.379.0: a session with no folder takes its own folder with it
            # when nothing was made there (one with files is kept).
            await asyncio.to_thread(drop_empty_work_folder, d.platform, thread_id)
        return out

    @app.post("/build/sessions/{thread_id}/unarchive")
    def unarchive_build_session(thread_id: str) -> dict[str, Any]:
        from .chat import set_thread_archived

        _session_or_404(thread_id)
        out = set_thread_archived(engine_of(), thread_id, False)
        if out is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        return out

    @app.delete("/build/sessions/{thread_id}")
    async def delete_build_session(thread_id: str, only_if_empty: str = "") -> Any:
        """Delete a session (its transcript; its programs are stopped). A
        session still answering is refused: stop it first. v1.412.0 review:
        ``only_if_empty=1`` deletes only a session nobody used yet — no
        message, no waiting message, no reply running or starting — and
        answers 409 ``{detail, code: "not_empty"}`` otherwise (the move of an
        empty session to a folder, and the clean-up of an abandoned New
        session, never delete a session the user wrote in).

        Third plan G19 (RB8): the session is HELD for the whole delete
        (``_STARTING``, the guard every start reads, and ``_DELETING`` for the
        words), taken and released on the loop: nothing Iron Jarvis starts by
        itself (a carry-on, a wait, a night task) begins in a session whose
        folders are being moved, and a delete that is refused or fails leaves
        the session usable. (NA8) "Answering" includes a reply whose LOG still
        runs — an attempts turn writes its card, which names the attempts'
        folders, after its last attempt ended — so those folders always go
        with the session."""
        row = await asyncio.to_thread(_session_or_404, thread_id)
        from .build_git import _GIT_ACTING, GIT_BUSY

        if thread_id in _GIT_ACTING:
            return JSONResponse(status_code=409, content={"detail": GIT_BUSY})
        busy = thread_id in _STARTING or bool(_running_turn(d, thread_id))
        if only_if_empty in ("1", "true", "yes") and (busy or _has_content(row)):
            return JSONResponse(status_code=409, content={"detail": NOT_EMPTY_SENTENCE, "code": "not_empty"})
        if busy:
            return JSONResponse(status_code=409, content={"detail": RUNNING_SENTENCE})
        _STARTING.add(thread_id)
        _DELETING.add(thread_id)
        try:
            return await asyncio.to_thread(_delete_session_now, thread_id, row)
        finally:
            _DELETING.discard(thread_id)
            _STARTING.discard(thread_id)

    def _delete_session_now(thread_id: str, row: Any) -> Any:
        """The delete's own work, the session HELD by the caller
        (:func:`delete_build_session`). BLOCKING (git, folder moves)."""
        from .chat import delete_thread

        # v1.375.0 (part 2, Phase 4) DECISION: deleting a session on its own
        # branch never silently destroys work that is not merged — its
        # worktree MOVES to the trash first (the Discard path) and the BRANCH
        # STAYS (its commits are kept until the user deletes the branch). A
        # worktree that cannot be moved (a program or a terminal open in it)
        # refuses the delete in words, with nothing deleted.
        from ...harness import branches as B

        facts = B.facts_of(_setup_of(row))
        moved: dict[str, Any] | None = None
        # v1.397.0 review: the folders of attempts on several models this
        # session started go to the trash with it (their branches stay), never
        # left beside the repository with no session that knows them. One
        # that cannot move refuses the delete in words, nothing deleted.
        from ...harness.attempts import discard_for_delete
        from .build_git import _locked as _git_locked

        # v1.510.0 (S8): stopped FIRST (the folders must be free to move), so
        # every refusal below says so (PROGRAMS_STOPPED).
        S.end_session_programs(thread_id)
        try:
            left = _git_locked(thread_id, lambda: discard_for_delete(d.platform, row))
        except B.GitRefused as exc:
            return JSONResponse(status_code=exc.status, content={
                "detail": f"{exc} The session was not deleted. {PROGRAMS_STOPPED}",
            })
        if left:
            return JSONResponse(status_code=409, content={
                "detail": f"{left} The session was not deleted. {PROGRAMS_STOPPED}",
            })
        if facts and not facts.get("removed_at"):
            from .build_git import _locked

            S.end_session_programs(thread_id)
            try:
                # Under the session's git lock: a Branch view read in flight
                # (a git call whose working folder is the worktree) finishes
                # before the folder is moved.
                moved = _locked(thread_id, lambda: B.remove_worktree(d.platform.config.home, facts))
            except B.GitRefused as exc:
                content: dict[str, Any] = {
                    "detail": f"{exc} The session was not deleted. {PROGRAMS_STOPPED}",
                }
                if exc.details:
                    content["details"] = exc.details
                return JSONResponse(status_code=exc.status, content=content)
            # Next leaps 28-a: the Discard path, so what the session had not
            # merged (or committed) is thrown away in the folder's coding
            # record, before the session goes. Never fails the delete.
            from ...harness import scoreboard as _SB

            _SB.settle_session(engine_of(), thread_id, _SB.THROWN, _SB.HOW_DISCARDED)
        # v1.379.0: a session with no folder takes its own folder with it when
        # nothing was made there (one with files is kept, and said so below).
        kept_folder = ""
        if S.is_folderless(row):
            S.end_session_programs(thread_id)
            if not drop_empty_work_folder(d.platform, thread_id):
                kept_folder = S.folder_of(row)
        if not delete_thread(engine_of(), thread_id):
            raise HTTPException(status_code=404, detail="no such coding session")
        # v1.422.0 review: a failed reply's kept rounds (a copy of the whole
        # conversation, tool outputs included) go with the session — nothing
        # else would remove them for a week.
        from ...harness import reply_record as _RR

        _RR.drop_failed(engine_of(), S.session_id_for(thread_id))
        # Second review S9: the session's page screenshots (they can show
        # another program's data) go to the app's trash with it — moved,
        # never deleted. Pictures kept before v1.515.0 in the shared folder
        # stay where they are.
        from ...harness.page_shot import trash_session_shots

        trash_session_shots(d.platform.config.home, thread_id)
        # R2.15 (27-a, decision D-27.2): and its replies' before and after
        # pictures, beside them — moved, never deleted.
        from ...harness.evidence import trash_session_evidence

        trash_session_evidence(d.platform.config.home, thread_id)
        out: dict[str, Any] = {"deleted": thread_id}
        if moved is not None:
            out["worktree"] = {**moved, "branch": facts.get("branch", "")}
        if kept_folder:
            out["kept_folder"] = kept_folder
        return out

    @app.post("/build/folders/rename")
    def rename_build_folder(body: BuildFolderRename) -> dict[str, Any]:
        """The folder's DISPLAY name in Build. A Jarvis project's root shows
        the project's name, so renaming it renames the project. The folder
        on disk is never renamed."""
        try:
            return S.rename_folder(engine_of(), S.resolved_folder(body.path), body.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=plain_failure("That folder could not be renamed.", exc)) from None

    @app.get("/build/folders/team")
    def get_folder_team(folder: str = "") -> dict[str, Any]:
        """v1.403.0 (the coding-session team): the team a NEW session in
        ``folder`` (the folder the user PICKED — a branch session's
        ``git.checkout``, never its worktree) starts with — ``{folder, team |
        null}``. Every folder answers 200, an empty one too (a session with no
        folder has no saved team): the screen reads a 404 as an older daemon."""
        from ...harness import team as _team

        path = S.resolved_folder(folder) if str(folder or "").strip() else ""
        if not path:
            return {"folder": "", "team": None}
        return {"folder": path, "team": _team.folder_team(engine_of(), path)}

    @app.put("/build/folders/team")
    def put_folder_team(body: BuildFolderTeam) -> dict[str, Any]:
        """v1.403.0: save (or with ``team: null`` clear) ``folder``'s default
        team, checked like a session's (a 400 in one sentence). A session
        already made keeps its own team."""
        from ...harness import team as _team

        path = S.resolved_folder(body.folder)
        try:
            team = _team.validate(d.platform, body.team)
            saved = _team.set_folder_team(engine_of(), path, team)
        except _team.TeamRefused as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        return {"folder": path, "team": saved}

    @app.get("/build/sessions/{thread_id}/rewind")
    async def build_rewind_points(thread_id: str, to: str = "") -> dict[str, Any]:
        """v1.370.0: without ``to``, every turn of the session as a point it
        can be rewound to (``{checkpoints: [{turn_id, question, at,
        continuation, files, commands}]}``, oldest first); with ``to``, what
        rewinding there would do (files, problems, commands) — nothing is
        touched."""
        from ...harness import rewind as R

        platform = d.platform
        try:
            if to:
                plan = await asyncio.to_thread(
                    R.plan, platform.engine, platform.config.home, platform.registry, thread_id, to,
                    getattr(platform, "permissions", None),
                )
                # v1.377.0: committed work since that message is said BEFORE
                # the second press (the files go back; the commits stay).
                row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
                committed = (
                    await asyncio.to_thread(rewind_commit_facts, row, plan.cut_at)
                    if row is not None else {}
                )
                note = " ".join(p for p in (R.commands_note(plan.commands), plan.attempts_note) if p)
                return {**plan.view(), **committed, "note": note,
                        "detail": R.problems_sentence(plan.problems) if plan.problems else ""}
            points = await asyncio.to_thread(R.checkpoints, platform.engine, thread_id)
        except R.RewindError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        return {"checkpoints": points}

    @app.get("/build/sessions/{thread_id}/skills")
    def build_folder_skills(thread_id: str) -> dict[str, Any]:
        """v1.373.0 (part 2, Phase 2): the session FOLDER's own harness skills
        for the box's "/" menu (``{skills: [{name, description, rel}], note}``)
        — only a VALID layer's (the turn would not read the others); an
        invalid layer offers none and its ``note`` says why. The user's own
        skills are ``GET /skills``, as in Chat. Sync: the threadpool runs it."""
        row = S.get_row(d.platform.engine, thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        # v1.375.0: a branch's layer is its worktree's, else the main
        # checkout's (S.layer_folder_of — the session's folder otherwise).
        skills, note = folder_skill_rows(d.platform, S.layer_folder_of(row), S.folder_of(row))
        return {"skills": skills, "note": note}

    @app.get("/build/sessions/{thread_id}/commands")
    def build_session_commands(thread_id: str) -> dict[str, Any]:
        """v1.379.0: Claude Code's own custom "/" commands for this session,
        for the box's "/" menu — ``{commands: [{name, description,
        argument_hint, source: personal|project|plugin, plugin, kind:
        command|skill, skill?}], note}``: the user's personal commands, the
        session folder's (and, on a branch, the picked folder's)
        ``.claude/commands``, and every ENABLED plugin's commands — plus a
        plugin's skills under Claude Code's ``<plugin>:<skill>`` names (kind
        "skill", run as the app's own skill of that name). A catalog plugin
        that was never installed is not offered. Names, descriptions and
        argument hints only — never a command's text. Sync: the threadpool
        runs it (stats and small reads, cached)."""
        row = S.get_row(d.platform.engine, thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        commands, note = command_rows(d.platform, command_folders(row))
        return {"commands": commands, "note": note}

    @app.get("/build/start/slash")
    def build_start_slash(folder: str = "") -> dict[str, Any]:
        """The "/" menu of Chat › Code's NEW-SESSION box, before any session
        exists: the chosen folder's own skills (``skills``, ``note``) and
        Claude Code's custom commands for it (``commands``,
        ``commands_note``), the same rows the two session routes above list
        for a session in that folder. No folder, or one a session could not
        be started in, lists only what needs no folder (the personal and
        plugin commands). Never makes a session or a folder; names,
        descriptions and argument hints only. Sync: the threadpool runs it."""
        from ...core.fs_policy import root_problem

        where = str(folder or "").strip()
        if where and root_problem(where, for_reading=True):
            where = ""
        skills, note = folder_skill_rows(d.platform, where, where) if where else ([], "")
        commands, commands_note = command_rows(d.platform, [where] if where else [])
        return {"skills": skills, "note": note, "commands": commands, "commands_note": commands_note}

    @app.post("/build/sessions/{thread_id}/rewind")
    async def build_rewind(thread_id: str, body: BuildRewindBody) -> Any:
        """Rewind the session to before turn ``to`` — files and conversation
        (:func:`rewind_session`)."""
        return await rewind_session(d, thread_id, body.to.strip())

    @app.post("/build/sessions/{thread_id}/followups")
    async def build_followups(thread_id: str) -> dict[str, Any]:
        """NEXT STEP (v1.377.0, part 2 Phase 6): up to two questions the user
        might ask next, after the session's newest reply — the chat's
        follow-ups (``chat_followups``, off by default: no model call when
        off) on the SESSION's own model and account, pinned, in its Local only
        scope, billed to the session (``harness/followups``). Never a 500 for
        a model failure: ``{suggestions: [], reason}``."""
        from ...harness import followups as _followups

        await asyncio.to_thread(_session_or_404, thread_id)
        running = thread_id in _STARTING or bool(_running_turn(d, thread_id))
        return await _followups.suggest(d.platform, thread_id, running=running)

    @app.post("/build/sessions/{thread_id}/branch", status_code=201)
    async def branch_build_session(thread_id: str, body: BuildBranchBody) -> Any:
        """BRANCH FROM A MESSAGE (v1.377.0, part 2 Phase 6): a NEW session
        holding this session's conversation up to one of its messages, in the
        same folder, on the same model and account — NOTHING of this session
        changes. DECISIONS: a session on its own git branch gets the new
        session its OWN new branch and worktree, never the same worktree
        (two sessions would write the same files), started where the
        conversation was at that message — the original branch's newest
        commit at or before it, else where the original session started
        (``branches.branch_point``, the v1.377.0 review; work not committed
        is not carried and ``branched_from.code`` says so); the new
        session starts in act mode with no approved plan and no conversation
        grants (it asks again), and the account, model, reasoning, approval
        setting, Local only, the reply limit (third plan G20, RB14) and the
        Browser pane's address go with it. (RB4: no coding session holds an
        app's Local only hold — the one writer, ``mcp/tools._hold_chat_local``,
        runs only after such an app's call, which refuses outside Chat; Local
        only itself is copied.) A
        question branch answers ``draft`` (the question's words and files)
        for the new session's box."""
        from ...harness import branches as B

        at = (body.at or "reply").strip().lower()
        if at not in ("reply", "question"):
            raise HTTPException(status_code=400, detail="at must be 'reply' or 'question'")
        engine = engine_of()
        row = await asyncio.to_thread(_session_or_404, thread_id)
        setup = _setup_of(row)
        messages = await asyncio.to_thread(S._messages, row)
        turn_id = body.turn_id.strip()
        try:
            lines, question = S.branch_lines(messages, turn_id, at)
        except S.BranchRefused as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        # v1.397.0 review: an attempts card in the copied conversation belongs
        # to THIS session's folders — the copy names where it came from and
        # can never keep, discard or delete them.
        from ...harness.attempts import copied_lines

        lines = copied_lines(lines, thread_id)
        # v1.422.0 review: a failed reply's kept rounds belong to THIS session
        # (worked in its folder) — the copy offers no "Continue from where it
        # stopped" (the daemon refuses one anyway: `reply_record.load`).
        lines = [{k: v for k, v in m.items() if k != "canContinue"} for m in lines]
        # R2.15 (27-a): a copied reply's before and after pictures stay in
        # THIS session's folder; the copy keeps Show me and says so.
        from ...harness.evidence import copied_lines as _evidence_copied

        lines = _evidence_copied(lines)
        title = S.BRANCH_TITLE.format(title=(row.title or S.NEW_SESSION_TITLE))
        new_setup: dict[str, Any] = {
            k: setup[k] for k in (
                "provider", "model", "reasoning", "approval_mode", "local_only", "account",
                "account_name", "preview_url",
                # v1.381.0: the branch's history holds the same commands'
                # expansions, so their shell lines still ask there
                # (harness/command_shell).
                "command_shell",
                # v1.403.0: the session's team goes with it.
                "team",
                # Third plan G20 (RB14, decision G22): and its reply limit
                # (``harness/reply_cap.SETUP_KEY``), as the parent has it.
                "cap",
            ) if setup.get(k) not in (None, "", [], {})
        }
        branched = {"thread_id": thread_id, "title": row.title or "", "turn_id": turn_id, "at": at}
        facts = B.facts_of(setup)
        if facts:
            # Its OWN branch, in its own worktree beside the repository, from
            # where the conversation was at that message (off the loop: git).
            cut_at = lines[-1].get("at") if lines else None
            point = await asyncio.to_thread(B.branch_point, facts, cut_at, bool(lines))
            start_point = str(point.get("commit") or "")
            if point:
                branched["code"] = {
                    **{k: point[k] for k in ("short", "subject", "from", "uncommitted")},
                    "branch": facts.get("branch", ""),
                }
            checkout = facts.get("checkout") or facts.get("repo", "")
            problem = await asyncio.to_thread(S.folder_problem, checkout)
            if problem:
                raise HTTPException(status_code=409, detail=f"This session's folder cannot be used now: {problem}")
            try:
                started = await asyncio.to_thread(
                    lambda: B.start(checkout, title=title, start_point=start_point,
                                    base=facts.get("base", "")),
                )
            except B.GitRefused as exc:
                content: dict[str, Any] = {"detail": str(exc)}
                if exc.details:
                    content["details"] = exc.details
                return JSONResponse(status_code=exc.status, content=content)
            work = started.pop("folder")
            branched["branch"] = started.get("branch", "")
            try:
                new_row = await asyncio.to_thread(
                    S.create_with_lines, engine, work, title,
                    {**new_setup, B.SETUP_KEY: started, "branched_from": branched}, lines,
                )
            except Exception:
                with contextlib.suppress(Exception):
                    await asyncio.to_thread(B.remove_worktree, d.platform.config.home, started)
                raise
        elif S.is_folderless(row):
            # v1.379.0: a branch of a session with no folder has no folder
            # either, and works in its origin's OWN folder when one was made
            # (like a branch of a folder session, which shares its folder);
            # before the first turn it makes its own.
            folder = S.folder_of(row)
            if folder:
                problem = await asyncio.to_thread(S.folder_problem, folder)
                if problem:
                    raise HTTPException(status_code=409, detail=f"This session's folder cannot be used now: {problem}")
            new_row = await asyncio.to_thread(
                S.create_with_lines, engine, folder, title,
                {**new_setup, S.NO_FOLDER_KEY: True, "branched_from": branched}, lines,
            )
        else:
            folder = S.folder_of(row)
            problem = await asyncio.to_thread(S.folder_problem, folder)
            if problem:
                raise HTTPException(status_code=409, detail=f"This session's folder cannot be used now: {problem}")
            new_row = await asyncio.to_thread(
                S.create_with_lines, engine, folder, title, {**new_setup, "branched_from": branched}, lines,
            )
        view = await asyncio.to_thread(_full_view, new_row)
        if question is not None:
            from ...harness.rewind import _paths

            view["draft"] = {
                "text": str(question.get("content") or ""),
                "attachments": _paths(question.get("attachmentPaths")),
                "picked_files": _paths(question.get("filePaths")),
                "skill": str(question.get("skill") or "") if isinstance(question.get("skill"), str) else "",
                "skill_source": skill_source(question),
            }
        return view

    @app.post("/build/sessions/{thread_id}/prewarm")
    async def build_prewarm(thread_id: str) -> dict[str, Any]:
        """Speculatively warm VRAM + KV-cache prefix for an idle local Build
        session (v1.804.0).

        Idempotent, fail-closed, 0-call no-op returning ``{"ok": True,
        "warmed": False}`` for cloud/mock/public/peer/Ollama-``:cloud`` models,
        archived/running sessions, or when an interactive local turn holds the
        GPU. Genuine idle local sessions schedule ``router.prewarm_prefix(...,
        prefix_hash=digest, slot_id=0)`` on a tracked background task cleaned up
        on shutdown."""
        row = await asyncio.to_thread(S.get_row, d.platform.engine, thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        if (
            getattr(row, "archived_at", None) is not None
            or thread_id in _STARTING
            or thread_id in _COMPACTING
            or thread_id in _DELETING
            or _running_turn(d, thread_id)
        ):
            return {"ok": True, "warmed": False}
        existing = _PREWARM_TASKS.get(thread_id)
        if existing is not None and not existing.done():
            return {"ok": True, "warmed": False}
        target = await asyncio.to_thread(_resolve_prewarm_target, d.platform, row)
        if target is None:
            return {"ok": True, "warmed": False}
        prov, mod = target
        router = getattr(d.platform, "router", None)
        if router is None or not callable(getattr(router, "prewarm_prefix", None)):
            return {"ok": True, "warmed": False}

        async def _run_prewarm() -> bool:
            try:
                system_text, tools_specs, digest = await _build_static_prewarm_prefix(
                    d, row, prov, mod
                )
                if not system_text and not tools_specs:
                    return False
                return bool(
                    await router.prewarm_prefix(
                        provider=prov,
                        model=mod,
                        system=system_text,
                        tools=tools_specs,
                        prefix_hash=digest,
                        slot_id=0,
                    )
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — speculative warm-up never raises
                log.debug("build session prewarm failed for %s", thread_id, exc_info=True)
                return False

        task = asyncio.create_task(_run_prewarm(), name=f"build-prewarm:{thread_id}")
        _PREWARM_TASKS[thread_id] = task

        def _cleanup(done_task: asyncio.Task[Any]) -> None:
            if _PREWARM_TASKS.get(thread_id) is done_task:
                _PREWARM_TASKS.pop(thread_id, None)
            if not done_task.cancelled():
                done_task.exception()

        task.add_done_callback(_cleanup)
        return {"ok": True, "warmed": True}

    @app.post("/build/sessions/{thread_id}/compact")
    async def build_compact(thread_id: str, body: BuildCompactBody | None = None) -> dict[str, Any]:
        """COMPACT (v1.374.0, part 2 Phase 3): summarize the session's older
        turns with its OWN model and account, check the summary against the
        conversation and the session's ledger, and keep it on the session —
        later turns read it in place of those turns; the transcript is never
        cut (``harness/compact``). Refused while a turn runs or starts; the
        session is held while the model writes (no turn, rewind or resumed
        wait starts meanwhile). Answers the stored summary (what the card
        shows) plus ``window``; a refusal in words (400 nothing to summarize /
        no real model, 409 running / changed, 409 the local-only shape, 502
        nothing could be checked / no summary / the model failed). v1.379.0
        review: ``focus`` — "/compact keep the API decisions" — is what the
        summary should keep in view (Claude Code's own words after
        ``/compact``; they were dropped)."""
        from ...harness import compact as _compact

        if thread_id in _COMPACTING:
            raise HTTPException(status_code=409, detail=COMPACTING_SENTENCE)
        if thread_id in _STARTING or _running_turn(d, thread_id):
            raise HTTPException(status_code=409, detail=COMPACT_RUNNING)
        _STARTING.add(thread_id)
        _COMPACTING.add(thread_id)
        try:
            focus = (body.focus if body is not None else "").strip()
            if focus:
                return await _compact.compact(d.platform, thread_id, focus=focus)
            return await _compact.compact(d.platform, thread_id)
        except _compact.CompactRefused as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        finally:
            _COMPACTING.discard(thread_id)
            _STARTING.discard(thread_id)

    @app.post("/build/sessions/{thread_id}/turn")
    async def build_turn(thread_id: str, body: BuildTurnBody):
        """ONE build turn (SSE — the same frames as ``POST /chat/stream``).
        See the module docstring. A ``turn_id`` already running for this
        session is FOLLOWED, never started twice."""
        from .chat import _follow_response, _turn_logs

        platform = d.platform
        text = (body.text or "").strip()
        # v1.422.0 (B1): "Continue from where it stopped" — the daemon writes
        # the (hidden) question; nothing typed is read.
        continue_turn = (body.continue_turn or "").strip()
        if continue_turn:
            if not _TURN_ID_RX.match(continue_turn):
                raise HTTPException(status_code=400, detail="continue_turn may hold letters, digits, '-', '_' and '.' only")
            from ...harness import reply_record as _RR

            text = _RR.FAILED_RESUME_QUESTION
            # Third plan G19 (RB1, decision G9): a reply the user stopped is
            # continued in those words, never "stopped on an error" — fourth
            # plan G27 (CS6): "I stopped" only when the user did.
            stopped_by = await asyncio.to_thread(stop_author_of, platform.engine, continue_turn)
            if stopped_by is not None:
                text = STOPPED_RESUME_QUESTION if stopped_by == "you" else STOPPED_RESUME_QUESTION_OTHER
        # v1.373.0 review: a blank entry is no file — `{"files": ["  "]}` used
        # to pass this check and start a turn that sent the model nothing.
        has_files = any(str(p or "").strip() for p in [*(body.attachments or []), *(body.files or [])])
        picks = bool((body.skill or "").strip() or (body.folder_skill or "").strip() or (body.command or "").strip()
                     # v1.397.0: "Try on…" with an empty box tries the last question.
                     or body.try_on)
        if not text and not has_files and not picks and not body.comments:
            # v1.371.0: a picture alone is a message (the chat page's rule,
            # v1.275.0) — v1.373.0: so is a file picked with "@"; v1.379.0:
            # so is a skill or a command typed with "/" (Claude Code runs
            # "/name" alone); nothing at all is not.
            raise HTTPException(status_code=400, detail="Write a message first.")
        if len(text) > MAX_TURN_CHARS:
            raise HTTPException(status_code=413, detail="That message is too long.")
        turn_id = (body.turn_id or "").strip()
        if turn_id and not _TURN_ID_RX.match(turn_id):
            raise HTTPException(status_code=400, detail="turn_id may hold letters, digits, '-', '_' and '.' only")
        logs = _turn_logs(d)
        if turn_id:
            existing = logs.get(turn_id)
            if existing is None:
                # NEVER RUN TWICE (Phase 4 review): this process forgets a
                # finished turn after FINISHED_KEEP_S, and a restart forgets
                # every one — but the RECORD stays (7 days). A turn id that is
                # on disk was already run: its frames are replayed (the
                # rejoin route's answer), never a second run that would apply
                # the same edits and commands again and append the question
                # twice. Off the loop.
                recorded = await asyncio.to_thread(_turn_record, platform.engine, turn_id,
                                                   with_ids=body.ids)
                # A twin request may have started it during that read.
                existing = logs.get(turn_id)
                if existing is None and recorded is not None:
                    rec_thread, text = recorded
                    if rec_thread != thread_id:
                        raise HTTPException(status_code=409, detail="That turn belongs to another conversation.")
                    return _follow_response(_replay_once(text))
            if existing is not None:
                if existing.thread_id != thread_id:
                    raise HTTPException(status_code=409, detail="That turn belongs to another conversation.")
                return _follow_response(existing.follow(with_ids=body.ids))
        else:
            turn_id = "bt_" + secrets.token_hex(8)
        if continue_turn:
            # v1.422.0 (B1): carry the failed reply on from its kept rounds
            # (the restart resume's own path) — never attempts, never a new
            # question. The user pressed it: their posture is kept.
            try:
                lg = await start_build_turn(
                    d, thread_id, text, turn_id, preview_url=body.preview_url,
                    continuation=True, resume_turn=continue_turn, resume_failed=True,
                    pressed=True, device_id=body.device_id or "",
                )
            except SessionBusy:
                return JSONResponse(
                    status_code=409,
                    content={"detail": RUNNING_SENTENCE, "turn_id": _running_turn(d, thread_id)},
                )
            except ResumeGone:
                raise HTTPException(status_code=409, detail=CONTINUE_GONE) from None
            return _follow_response(lg.follow(with_ids=body.ids))
        # v1.397.0 (harness/attempts): "try this with A, B and C" — or the
        # box's "Try on…" control — starts ATTEMPTS, each on its own branch
        # and its own model. A message whose names are none of the user's
        # models is an ordinary message (None), unchanged.
        from . import build_attempts as _attempts

        try:
            attempts_log = await _attempts.maybe_start(d, thread_id, text, turn_id, body)
        except SessionBusy:
            return JSONResponse(
                status_code=409,
                content={"detail": RUNNING_SENTENCE, "turn_id": _running_turn(d, thread_id)},
            )
        if attempts_log is not None:
            return _follow_response(attempts_log.follow(with_ids=body.ids))
        try:
            lg = await start_build_turn(d, thread_id, text, turn_id,
                                        attachments=list(body.attachments or []),
                                        preview_url=body.preview_url,
                                        skill=body.skill,
                                        files=list(body.files or []),
                                        folder_skill=body.folder_skill,
                                        command=body.command,
                                        device_id=body.device_id or "",
                                        allow_cloud_once=body.allow_cloud_once or "",
                                        comments=list(body.comments or []))
        except SessionBusy:
            return JSONResponse(
                status_code=409,
                content={"detail": RUNNING_SENTENCE, "turn_id": _running_turn(d, thread_id)},
            )
        # v1.384.0: `ids` — every frame tagged with its resume position, so a
        # page that leaves mid-reply comes back with only what it missed.
        return _follow_response(lg.follow(with_ids=body.ids))

    @app.get("/build/sessions/{thread_id}/swarm")
    async def build_session_swarm(
        thread_id: str,
        turn_id: str = "",
        after: int = 0,
    ) -> dict[str, Any]:
        """v1.805.0 (Native Swarm): live or persisted Swarm snapshot for a
        Chat › Code session. Enforces the same session-access check as sibling
        ``/build/sessions/{thread_id}/*`` routes, returns live state (enriched
        with live ``StreamScheduler`` stats) when a Swarm turn is running,
        persisted history from ``<home>/build-swarms/<thread_id>/`` when
        settled, or an inactive empty snapshot (HTTP 200) when no Swarm ran."""
        from ...harness.swarm_board import read_persisted_swarm
        from ...harness.swarm_runtime import get_active_swarm
        from ...providers.stream_scheduler import get_stream_scheduler

        await asyncio.to_thread(_session_or_404, thread_id)
        after_seq = max(0, int(after or 0))
        req_turn = str(turn_id or "").strip()

        active = get_active_swarm(thread_id)
        if active is not None and not active.is_closed and (not req_turn or active.turn_id == req_turn):
            active._refresh_streams()
            snap = active.board.read_snapshot(after=after_seq)
            if not snap.get("streams"):
                live_streams = get_stream_scheduler().snapshot()
                if live_streams:
                    snap["streams"] = live_streams
            snap["turn_id"] = active.turn_id
            return snap

        return await asyncio.to_thread(
            read_persisted_swarm,
            d.platform.config.home,
            thread_id,
            turn_id=req_turn,
            after=after_seq,
        )

    @app.post("/build/sessions/{thread_id}/stop-step")
    async def stop_build_step(thread_id: str, body: BuildStopStepBody) -> dict[str, Any]:
        """STOP THE STEP (v1.392.0, never stalls silently): cancel EXACTLY one
        running tool call of this session's running reply — a command's
        process tree is killed, its row says "stopped by you" — and the reply
        carries on, told in plain words that the user stopped it. 404 when no
        reply runs here, or that step is not running (it finished meanwhile,
        or it is not this reply's)."""
        running = _running_turn(d, thread_id)
        turn = (body.turn_id or "").strip() or running
        if not running or turn != running:
            raise HTTPException(status_code=404, detail=STEP_GONE)
        from ...harness import stall as _stall

        if body.reply:
            # The reply first: once the step is stopped, the next thing the
            # reply does is look for a Stop — and finds it. Fourth plan G27
            # (CS6): both are the user's own press.
            TURNS.stop(turn, by=STOP_BY_YOU)
        if not _stall.stop_step(turn, body.step_id, by=STOP_BY_YOU):
            if body.reply:
                return {"ok": True, "turn_id": turn, "step_id": body.step_id, "step": False}
            raise HTTPException(status_code=404, detail=STEP_GONE)
        return {"ok": True, "turn_id": turn, "step_id": body.step_id, "step": True}

    @app.post("/build/sessions/{thread_id}/answer")
    def answer_build_question(thread_id: str, body: BuildAnswerBody) -> dict[str, Any]:
        """The user's answer to a question (``ask_user``) this session's
        running turn is waiting on — or ``skip``. 404 for a question that is
        not waiting (answered, stopped, or another session's)."""
        from .. import mcp_turn

        ask = mcp_turn.find(body.ask_id)
        if (
            ask is None or ask.kind != "ask_user" or ask.answered
            or getattr(ask.turn, "owner", "") != thread_id
        ):
            raise HTTPException(status_code=404, detail="no such question waiting")
        if body.skip:
            settled = ask.resolve("skipped", None)
        else:
            settled = ask.resolve("answered", _clean_answer(body.answer))
        if not settled:
            raise HTTPException(status_code=404, detail="no such question waiting")
        return {"ok": True, "skipped": bool(body.skip)}

    # ------------------------------------------------------------------ #
    # the session's account (v1.368.0, IJ harness Phase 5)
    # ------------------------------------------------------------------ #

    @app.post("/build/sessions/{thread_id}/account")
    async def choose_build_account(thread_id: str, body: BuildAccountChoice) -> Any:
        """"Choose account": put the session on ``account`` (validated
        against the cached snapshot; another vendor's account moves the model
        to that vendor's — ``model``, else its default), cancel a "Resume
        when ready" wait, and with ``continue: true`` carry on with the
        cut-off work at once as a new build turn on that account (follow it
        with ``GET /chat/turns/{turn_id}/stream``). The conversation is the
        session's own record (role + content), so it moves between accounts
        and vendors as it is — no thinking and no native blocks cross.
        Answers ``{session, turn_id}`` (``turn_id`` "" without continue)."""
        platform = d.platform
        if thread_id in _STARTING or _running_turn(d, thread_id):
            return JSONResponse(
                status_code=409,
                content={"detail": RUNNING_SENTENCE, "turn_id": _running_turn(d, thread_id)},
            )
        row = await asyncio.to_thread(_session_or_404, thread_id)
        if body.continue_:
            # v1.427.4: never onto the same Claude login (the same limit), and
            # a "try it anyway" clears Iron-Proxy's mark first.
            problem = await asyncio.to_thread(
                continue_problem, platform, _setup_of(row), body.account.strip(), body.force,
            )
            if problem is not None:
                content: dict[str, Any] = {"detail": problem["detail"]}
                if problem.get("code"):
                    content["code"] = problem["code"]
                return JSONResponse(status_code=409, content=content)
        old_setup = _setup_of(row)
        patch = await asyncio.to_thread(
            account_patch, platform, old_setup, body.account.strip(), body.model.strip() or None,
        )
        row = await asyncio.to_thread(S.update, platform.engine, thread_id, setup=patch)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        turn_id = ""
        if body.continue_:
            turn_id = "bt_" + secrets.token_hex(8)
            try:
                await start_build_turn(d, thread_id, CONTINUE_TEXT, turn_id, continuation=True,
                                       device_id=body.device_id or "")
            except SessionBusy:
                # Another turn of the session got there first and may already
                # run on the account just chosen: it is left on it.
                return JSONResponse(
                    status_code=409,
                    content={"detail": RUNNING_SENTENCE, "turn_id": _running_turn(d, thread_id)},
                )
            except Exception:
                # v1.510.0 (second review S8): the continue was REFUSED, so
                # the session is put back on its old account, with its limit
                # card and any wait, exactly as before the press (a key it did
                # not have is removed again).
                try:
                    await asyncio.to_thread(
                        S.update, platform.engine, thread_id, setup={k: old_setup.get(k) for k in patch},
                    )
                except Exception:  # noqa: BLE001 — the refusal is still answered
                    log.warning("putting build session %s back on its account failed", thread_id,
                                exc_info=True)
                raise
            row = await asyncio.to_thread(_session_or_404, thread_id)
        return {"session": await asyncio.to_thread(_full_view, row), "turn_id": turn_id}

    @app.post("/build/sessions/{thread_id}/resume-when-ready")
    async def arm_resume_when_ready(thread_id: str) -> dict[str, Any]:
        """"Resume when ready": a DURABLE wait on the session
        (``setup.account_wait``). The daemon re-checks the account at its
        reset (and every few minutes after), continues the same conversation
        when it is usable, and the bell says it resumed (``build.resumed``).
        It survives a restart. 409 when the session's account is not waiting
        on anything, or a turn is running. Answers the session."""
        from ...harness import build_accounts as BA

        platform = d.platform
        if thread_id in _STARTING or _running_turn(d, thread_id):
            raise HTTPException(status_code=409, detail=RUNNING_SENTENCE)
        row = await asyncio.to_thread(_session_or_404, thread_id)
        setup = _setup_of(row)
        if not setup.get("account"):
            raise HTTPException(status_code=409, detail=NO_ACCOUNT)
        why = guarded_refusal(await asyncio.to_thread(S._messages, row), wait_turn_of(setup))
        if why:
            # 26-d review round 3: the wait would carry on a turn started
            # under the guarded posture by itself, later, with nobody there
            # (the wait loop's start refuses it too): said now, in words.
            # Round 4: the reply the card is for, by the wait loop's own rule.
            raise HTTPException(status_code=409, detail=why)
        limit = setup.get("account_limit") if isinstance(setup.get("account_limit"), dict) else None
        if limit is not None and limit.get("account") != setup.get("account"):
            limit = None
        live = BA.find(_svc_of(platform), str(setup["account"]))
        if limit is None and live is not None and live.get("status") in (BA.LIMIT, BA.NEEDS_SIGN_IN):
            limit = {"resets_at": live.get("resets_at")}
        if limit is None:
            raise HTTPException(status_code=409, detail=NOTHING_TO_WAIT_FOR)
        if limit.get("resumable") is False:
            raise HTTPException(
                status_code=409,
                detail="This account is no longer in your accounts — choose another account.",
            )
        wait = wait_record(setup, limit.get("resets_at"))
        row = await asyncio.to_thread(S.update, platform.engine, thread_id, setup={"account_wait": wait})
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        # Third plan RB6: waiting again — why the last wait ended is moot
        # (v1.529.0: taken off the stored card, so a Cancel never brings it back).
        try:
            if await asyncio.to_thread(S.forget_wait_ended, platform.engine, thread_id):
                row = await asyncio.to_thread(_session_or_404, thread_id)
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001 — the wait is armed; its card hides the words meanwhile
            log.warning("clearing why the wait of build session %s ended failed", thread_id, exc_info=True)
        wake_wait_loop()
        return await asyncio.to_thread(_full_view, row)

    @app.delete("/build/sessions/{thread_id}/resume-when-ready")
    async def cancel_resume_when_ready(thread_id: str) -> dict[str, Any]:
        """Cancel a "Resume when ready" wait (nothing waits any more; the
        limit card stays). Answers the session."""
        await asyncio.to_thread(_session_or_404, thread_id)
        row = await asyncio.to_thread(
            S.update, d.platform.engine, thread_id, setup={"account_wait": None},
        )
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        return await asyncio.to_thread(_full_view, row)
