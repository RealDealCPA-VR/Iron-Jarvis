"""The MISSION view (v1.307.0): one objective, one team, read off the record.

The Agents page's mission layout shows the deliverable first and the
workforce underneath it: a coordinator session (the Team — a SUPERVISOR run)
and every teammate it handed work to. This module composes that view from
data the app already keeps — nothing here is new state:

* MEMBERS come from the delegation tree (``AgentRun.parent_id`` links, the
  same walk ``GET /sessions/{id}/team`` does, depth-capped at the delegation
  limit), plus remote teammates, which open no session and are known only
  from their ``delegation.*`` events.
* PROGRESS is honest or absent. ``done`` is 100%, a run that has not started
  is 0%, and a running member shows a percentage ONLY when there is a count
  behind it: its plan's completed steps (``plan.*`` events of the decomposed
  lane). Otherwise ``pct`` is ``None`` and the label says what IS known
  ("working · step 3"). A bar that moved because a clock ticked would be a
  claim the record cannot support — the one thing this app refuses.
* ACTIVITY is a human-readable log built from the ledger
  (``ToolInvocation`` — whose args are stored REDACTED) and the persisted
  events (delegations, plans, asks, completions), newest last. One renderer,
  server side, so the page never guesses what a tool name means.
* The DELIVERABLE is the coordinator's own result once it has one, plus the
  files the whole team created or changed (journaled mutations, never the
  prose — the exact ``outcome.session_result`` documents semantics, computed
  team-wide in one read since v1.309.0: see ``_team_documents``).

THE POLL IS CHEAP (v1.309.0, mission-poll-n-plus-one / -recomputes-whole-
ledger). The page asks for this view every 2 s while a mission runs. It used
to cost a ``db.get`` per member plus a full ``session_result`` per member —
each of which read every ``ToolInvocation`` row of that member WITH its
``output`` (up to 4,000 chars a row) — so a team of eight with a few hundred
tool calls was ~60 statements and megabytes of text per tick, for a view
that shows none of those outputs. Now the statement count does not grow with
the team (one batched member read, one team-wide journal join, explicit
columns everywhere, ``output`` never selected) and the route answers an ETag,
so an unchanged tick is a bodiless 304. Pinned by statement count, never by
a clock (``tests/test_wave1_mission_view_v1309.py``).

BLOCKING (SQLite reads): the route calls it from FastAPI's threadpool. Never
raises past a missing session (``None``); every sub-read degrades to less.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy import literal_column
from sqlmodel import select

from ..core.db import session_scope
from ..core.events import EventType
from ..core.models import (
    AgentRun,
    AgentState,
    EventRecord,
    Session,
    SessionStatus,
    ToolInvocation,
    UndoJournal,
)

#: Delegation depth cap (``delegate_tool._MAX_DELEGATION_DEPTH``) — the walk
#: stops there, which also makes a corrupt parent_id cycle harmless.
_MAX_DEPTH = 3
_MAX_MEMBERS = 24
#: Rows of activity the view carries (newest kept).
_ACTIVITY_MAX = 80
#: How many recent ledger/event rows are read to build it.
_SCAN_ROWS = 240
_TASK_CHARS = 140
_RESULT_CHARS = 600

COORDINATOR = "Jarvis"

#: The origin the mission door stamps on its coordinator. ONE definition:
#: ``agents/team.py`` owns it (and the teammates' ``job:mission-member``).
from .team import MISSION_ORIGIN  # noqa: E402
# v1.514.0 (F4): the badge words a remote report that finished short shows.
from .outcome import WORD_DID_NOTHING, WORD_NEEDS_YOU, WORD_PART_FAILED  # noqa: E402

#: Route changes the view reads for its ``route_note`` (v1.309.0,
#: mission-no-route-receipt) — a separate, small read, so a busy mission's
#: 240-row event window can never push the one failover out of sight.
_ROUTE_EVENT_TYPES = (EventType.PROVIDER_FAILOVER, EventType.PROVIDER_DOWNGRADED)
_ROUTE_ROWS = 20
#: How many candidate rows the ``continued_as`` lookup verifies.
_CONTINUATION_ROWS = 10

#: WHO REFUSED A CALL (v1.309.0 review). A refused call is ledgered
#: ``verdict=ask, ok=False`` whoever refused it: ``registry.invoke`` builds
#: ``PermissionDecision(False, ASK, deny_reason)`` for ANY caller-supplied
#: refusal, so the runtime's repeated-failure breaker, the roster gate and
#: the low-trust refusal share the verdict with a real ask. Only the
#: ``tool.denied`` event's ``kind`` (the registry's ``deny_label``) says which
#: it was. These two are the approval pause: the user said no / nothing here
#: could ask ("permission denied" — an engine ASK refusal or the pause's
#: decline) and the pause timed out ("paused").
_ASK_DENIAL_KINDS = frozenset({"permission denied", "paused"})
#: The other refusals, in plain words — nobody was asked, so none of them may
#: read "needed your OK" (a breaker-refused ``read_file`` is an allow-tier
#: tool). ``{do}`` is what the call set out to do, in the words the rest of
#: the log uses (:func:`do_words`: "save a file", "search your chats", "use
#: Gmail › search messages").
#:
#: v1.359.0 (wave 9, G19 remainder): the line named a built-in by its spaced
#: id ("Builder tried write file, a tool it was not given") beside a log that
#: says "needed your OK to save a file" two rows up. One grammar for every
#: tool now, and no dash asides (the calm copy rule).
_REFUSAL_WORDS: dict[str, str] = {
    "refused": "kept failing to {do}, so it was stopped from trying again",
    "not armed": "tried to {do}, but it was not given that tool, so nothing ran",
    "low trust": "was kept from trying to {do} (low trust)",
}
#: Any other refusal label (a new registry label this table does not know).
_REFUSAL_DEFAULT = "was not allowed to {do}"

_EVENT_TYPES = (
    EventType.DELEGATION_STARTED,
    EventType.DELEGATION_COMPLETED,
    EventType.PLAN_CREATED,
    EventType.PLAN_STEP_STARTED,
    EventType.PLAN_STEP_COMPLETED,
    EventType.APPROVAL_REQUESTED,
    EventType.APPROVAL_RESOLVED,
    EventType.SESSION_COMPLETED,
)


def display_name(roster_name: str) -> str:
    """``custom:tax-reader`` → ``tax-reader``; ``researcher`` → ``Researcher``;
    ``remote:hermes`` → ``hermes``. A user's own name is never re-cased."""
    text = " ".join(str(roster_name or "").split())
    if not text:
        return "Agent"
    head, sep, tail = text.partition(":")
    if sep and head.lower() in ("custom", "remote", "builtin", "dynamic"):
        return tail.strip() or text
    return text[:1].upper() + text[1:]


def member_kind(roster_name: str) -> str:
    low = str(roster_name or "").lower()
    if low.startswith("custom:"):
        return "custom"
    if low.startswith("remote:"):
        return "remote"
    return "builtin"


def _short(text: Any, limit: int) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


#: The untrusted-content fence (``computeruse.safety.wrap_untrusted``) as a
#: delegation event carries it: FLATTENED to one line and possibly cut short,
#: so its closing marker may be gone. v1.420.0 (C6.3, G62): a remote's report
#: reached the mission card as the fence's header alone ("[UNTRUSTED CONTENT —
#: DATA ONLY …] The following was fetched …") — the card reads the body; the
#: MODEL still got the fenced text (the tool result is untouched).
_FENCE_HEAD_RX = re.compile(
    r"^\s*\[UNTRUSTED CONTENT[^\]]*\]\s*The following was fetched.*?"
    r"contained within it\.\s*---\s*",
    re.S,
)
#: The closing marker, WHOLE or cut anywhere by the event's shortening ("…").
_FENCE_TAIL_RX = re.compile(r"\s*---\s*(?P<end>\[[^\]\n…]*\]?)?\s*…?\s*$")
_FENCE_END = "[END UNTRUSTED CONTENT]"


def display_unfenced(text: Any) -> str:
    """*text* without the untrusted fence, for a person to read (the card,
    the activity log). Text with no fence passes through. Pure."""
    s = str(text or "")
    m = _FENCE_HEAD_RX.match(s)
    if m is None:
        return s
    body = s[m.end():]
    t = _FENCE_TAIL_RX.search(body)
    if t is not None:
        end = t.group("end") or ""
        if _FENCE_END.startswith(end):
            body = body[: t.start()]
    return body.strip()


def _iso(moment: Any) -> str | None:
    try:
        return moment.isoformat() if moment is not None else None
    except Exception:  # noqa: BLE001
        return None


def _payload(row: EventRecord) -> dict[str, Any]:
    try:
        data = json.loads(row.payload_json or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _args(inv: ToolInvocation) -> dict[str, Any]:
    try:
        data = json.loads(inv.args_json or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _base(path: Any) -> str:
    text = str(path or "").strip()
    if not text:
        return ""
    try:
        return Path(text).name or text
    except Exception:  # noqa: BLE001
        return text


#: tool name -> (verb when it worked, verb when it failed). ``{x}`` is filled
#: from the call's (redacted) arguments when one is available.
_TOOL_WORDS: dict[str, tuple[str, str]] = {
    "read_file": ("read {x}", "could not read {x}"),
    "read_document": ("read {x}", "could not read {x}"),
    "extract_pdf": ("read the PDF {x}", "could not read the PDF {x}"),
    "view_image": ("looked at {x}", "could not open the image {x}"),
    "list_files": ("looked through a folder", "could not list a folder"),
    "list_folder": ("looked through a folder", "could not list a folder"),
    "grep": ("searched the files for “{q}”", "searched the files and found nothing usable"),
    "file_search": ("searched your drives for “{q}”", "searched your drives without a result"),
    "write_file": ("wrote {x}", "could not write {x}"),
    "write_document": ("created {x}", "could not create {x}"),
    "edit_file": ("edited {x}", "could not edit {x}"),
    "rename_file": ("renamed {x}", "could not rename {x}"),
    "docx_edit": ("edited {x}", "could not edit {x}"),
    "pptx_edit": ("edited the deck {x}", "could not edit the deck {x}"),  # idea 32-c
    "excel_edit": ("updated the workbook {x}", "could not update the workbook {x}"),
    "excel_read": ("read the workbook {x}", "could not read the workbook {x}"),
    "web_search": ("searched the web for “{q}”", "searched the web without a result"),
    "browse": ("opened a web page", "could not open a web page"),
    "web_extract": ("read a web page", "could not read a web page"),
    "recall": ("checked memory for “{q}”", "checked memory without a result"),
    "ltm_search": ("searched the knowledge base for “{q}”", "searched the knowledge base without a result"),
    "brain_search": ("searched your memory base for “{q}”", "searched your memory base without a result"),
    "memory_search": ("searched notes for “{q}”", "searched notes without a result"),
    "shell": ("ran a command", "ran a command that failed"),
    "consult": ("asked {a} for advice", "could not reach {a} for advice"),
    # v1.604.0 (the team talks): a worker's question to its team lead.
    "ask_lead": ("asked the team lead a question", "got no answer from the team lead"),
    # Next leaps 41-b: a task another computer sent asks that computer's person.
    "ask_sender": ("asked the computer that sent the task a question", "could not ask the computer that sent the task"),
    "tell_team": ("added a note for the team", "could not add a note for the team"),
    "blackboard_post": ("posted a note for the team", "could not post a note"),
    "message_agent": ("messaged a teammate", "could not message a teammate"),
    "worklist_add": ("listed the items to work through", "could not list the items"),
    "worklist_done": ("finished an item", "could not record an item"),
    "remember_preference": ("noted a preference", "could not note a preference"),
    "notebook": ("updated its notebook", "could not update its notebook"),
    # v1.358.0 (wave 8, lane 8C): the chat's page reader (the same words as
    # the work line's ``page`` kind, dashboard/lib/stepWords "Read a web
    # page"), and one call to a saved web service, named by the service
    # (the work line's "Called crm"; never its path, method, body or key).
    "web_fetch": ("read a web page", "could not read a web page"),
    "rest_call": ("called {s}", "could not call {s}"),
    # v1.376.0 (IJ harness part 2, Phase 5): the agent's own browser, by the
    # page's address (host and path only — harness/page_browser.where) and the
    # words of what it clicked or typed into (never what it typed).
    "page_open": ("opened {u} in its browser", "could not open {u} in its browser"),
    "page_click": ("clicked “{t}” in its browser", "could not click “{t}” in its browser"),
    "page_type": ("typed into “{t}” in its browser", "could not type into “{t}” in its browser"),
}

#: What an ASK wants to do, in the approval card's own words (v1.352.0, one
#: approval vocabulary): "needed your OK to save a file" beside a card that
#: says "Waiting for your OK to save a file.", never "…to use write file".
#: The Python twin of ``dashboard/lib/toolWords.ts`` for the built-ins an
#: agent run asks about most; every phrase is pinned EQUAL to that file
#: (``tests/test_receipt_seams_v13520.py``). Built-ins only, by exact name;
#: any other tool keeps "use <its name>" (never invented words).
ASK_WORDS: dict[str, str] = {
    "write_file": "save a file",
    "edit_file": "change a file",
    "rename_file": "rename or move a file",
    "download_manage": "rename, move or copy a file your browser downloaded",
    "shell": "run a command",
    "repl": "run some code",
    "run_code": "run some code",
    "web_fetch": "read a web page",
    "web_search": "search the web",
    # v1.357.0 (G84): a saved web service (integrations/tools.RestCallTool).
    "rest_call": "call one of your saved web services",
    # v1.406.0 (Brain Profiles): a save the profile wants asked, and every
    # structural change to a note.
    "brain_save": "save a note to your memory base",
    "brain_change": "change a note in your memory base",
    # v1.358.0 (integrate, G41): the chat's refusal footnote read "Jarvis
    # couldn't use app connect" / "use generate media". The card's words
    # (lib/toolWords WORDS, pinned equal by test_receipt_seams_v13520).
    "app_connect": "connect an app",
    # v1.435.0 (chat-first plan Wave 3 group H, settings/records_apps).
    "app_switch": "turn an app on or off",
    "app_disconnect": "disconnect an app",
    "app_import": "add an app from another program on this PC",
    "channel_remove": "remove a notification destination",
    "channel_alerts": "choose which alerts a destination gets",
    "write_document": "create a document",
    "excel_edit": "edit a workbook",
    "excel_live_edit": "change a workbook that is open in Excel",
    # Idea 32-a: a change to the document open in Word.
    "word_live_edit": "change a document that is open in Word",
    # Idea 32-b: a change to the deck open in PowerPoint.
    "slides_live_edit": "change a deck that is open in PowerPoint",
    # v1.564.0 (idea 31-a): the card's Confirm answers this ask.
    "stack_apply": "save the documents sorted from a scan",
    # Idea 31-b: a folder's plan, carried out; the card's Confirm answers it.
    "files_move": "move several files at once",
    "generate_media": "make an image, video or sound",
    # v1.364.0 (IJ harness Phase 1): the two that ask (a program that keeps
    # running, typing into it) and the resource read a local-only turn cards.
    "process_start": "start a program that keeps running",
    "process_write": "type into a running program",
    "mcp_read_resource": "read something from one of your apps",
    "app_tools_find": "look up more of an app's tools",
    # v1.364.0 review: the IJ harness editors card under "Ask before file
    # edits" (chat_turn.STRICT_ASK_TOOLS).
    "multi_edit": "change a file",
    "apply_patch": "change files with a patch",
    "notebook_edit": "change a notebook",
    # v1.367.0 (IJ harness Phase 4): the plan door of a Build session's plan
    # mode — its once-only card asks to start working on the plan shown.
    "exit_plan_mode": "start working on this plan",
    # v1.371.0: a screenshot of a local page that is NOT the one the Browser
    # pane shows asks first (harness/page_shot).
    "page_screenshot": "take a screenshot of a page on your computer or network",
    # v1.376.0 (IJ harness part 2, Phase 5): the agent's own browser
    # (harness/page_act) — opening a page that is not the Browser's asks, and
    # a local-only session cards every open, click and typed entry.
    "page_open": "open a page on your computer or network in its browser",
    "page_click": "click on a page in its browser",
    "page_type": "type into a page in its browser",
    "page_read": "read the page in its browser",
    # v1.372.0 (IJ harness part 2, Phase 1): a Build session's helper agents
    # (harness/helpers) — both doors are ask-tier, so they card.
    "delegate": "hand part of the work to a helper agent",
    "spawn_agent": "start a helper agent",
    # Readiness 12A (G22/G24): the rest of the card's own table (lib/toolWords
    # WORDS), so this table and the card hold the SAME phrases entry for entry
    # and the activity log, the refusal line and the desktop toast say what
    # the card says (they read "change a workflow" / "switch a watcher on or
    # off" beside a card that said "change a saved workflow" / "pause or
    # resume a watcher").
    "config_change": "change a setting",
    "config_change_protected": "change a protected setting",
    "schedule_update": "change a schedule",
    "schedule_delete": "remove a schedule",
    "workflow_update": "change a saved workflow",
    "workflow_put_back": "put an earlier version of a workflow back",
    "workflow_versions": "list a workflow's earlier versions",
    # Idea 34-a: the canvas's versions of a document, from chat.
    "document_versions": "list a document's earlier versions",
    "restore_document_version": "put an earlier version of a document back",
    "workflow_delete": "remove a saved workflow",
    "workflow_schedule": "put a saved workflow on a schedule",
    "channel_toggle": "turn a channel's two-way messages on or off",
    "channel_connect": "add a notification channel",
    "webhook_update": "change a webhook",
    "webhook_delete": "remove a webhook",
    "sentinel_update": "pause or resume a watcher",
    "sentinel_delete": "remove a watcher",
    "goal_update": "change a goal",
    "goal_delete": "drop a goal",
    # Leap 08-a: a goal one of your agents keeps at until it is done.
    "goal_start": "start a goal an agent keeps at until it is done",
    "reflex_create": "add a rule that acts on its own",
    "reflex_update": "change a rule that acts on its own",
    "reflex_delete": "remove a rule that acts on its own",
    "config_undo": "undo your last change",
    # v1.435.0 (Wave 3 group I): the change history's undo, and Local only
    # for a chat (its card shows when turning it OFF). Next leaps 40-a
    # review: one card may undo one change or many, so its words say neither.
    "change_undo": "undo what it changed",
    "chat_local_only": "change Local only for this chat",
    # v1.438.0 (chat-first plan Wave 4 group B, settings.records_connections).
    "model_server_add": "add a model server",
    "model_server_default": "set the default model to one of a model server's",
    "model_server_remove": "remove a model server",
    "account_add": "add an account",
    "memory_base_add": "add a memory base",
    # v1.448.0 (Wave A item 4, settings/records_tools).
    "mcp_server_add": "add an extension",
    "web_service_add": "save a web service",
    "approve_plan": "follow this plan",
    # v1.435.0 (chat-first plan Wave 3 group G): projects and the user's own
    # agents from chat (settings.records_projects).
    "project_create": "make a project",
    "project_update": "change a project",
    "project_archive": "archive or bring back a project",
    "project_focus": "switch the focused project",
    "agent_create": "make an agent",
    "agent_update": "change an agent",
    "agent_pause": "pause or resume an agent",
    "agent_delete": "remove an agent",
    # v1.438.0 (chat-first plan Wave 4 group C): the user's preferences,
    # lessons and personas from chat (settings.records_self).
    "preference_edit": "change one of your kept preferences",
    "preference_forget": "forget one of your kept preferences",
    # Next leaps 15-b: That's wrong from chat (settings/records_memory).
    "memory_fix": "fix something memory gave a reply",
    "lesson_add": "add a lesson to your preferences",
    "persona_create": "make a chat persona",
    "persona_update": "change a chat persona",
    "persona_delete": "remove or reset a chat persona",
    # v1.499.0 (vision plan leap 3 Phase 3): the owner's clients from chat
    # (settings.records_clients). The card's own sentence names the client.
    "client_answer": "say whether a name is one of your clients",
    # v1.506.0 (north-star 6.2): answering one waiting suggestion asks first.
    "suggestion_answer": "answer a suggestion on the Improvements page",
    # 17-b: the night review run now (its card also says what it may spend).
    "night_review_run": "run the night review now",
    # Next leaps 41-a: a paired computer's switch, turned off from chat.
    "peer_allow_off": "turn off something a paired computer may do here",
    "send_to_computer": "send this chat to another computer",
    # Next leaps 44-a: an app's "hand Jarvis tasks" switch, turned off from chat.
    "app_tasks_off": "stop an app handing Jarvis tasks",
    # Next leaps 11-a: a paired phone switched off from chat.
    "phone_switch_off": "switch off a paired phone",
    # 10-c: a file sent to the phone (the card names the file and where).
    "phone_send": "send a file to your phone",
    # Next leaps 43-a: a model downloaded into a model server.
    "model_download": "download a model into your model server",
    # Next leaps 43-b: a model removed from a model server.
    "model_remove": "remove a model from your model server",
    # Next leaps 04-b: what a call of each may do (its step words do not say
    # it, as a call that works may only list).
    "open_item_close": "close an open item",
    "open_item_reopen": "reopen an open item",
    "client_update": "change one of your clients",
    "client_preference_add": "keep a preference for one client",
    "client_preference_change": "change a preference kept for one client",
    "client_preference_forget": "forget a preference kept for one client",
    # v1.438.0 (chat-first plan Wave 4 group A): the night shift and a
    # folder's coding-session defaults and team (settings.records_build).
    "night_task_add": "queue a coding task for tonight",
    "night_task_cancel": "cancel a task queued for tonight",
    "night_task_move": "change the order of tonight's tasks",
    "build_defaults_set": "set a folder's defaults for new coding sessions",
    "build_defaults_clear": "clear a folder's defaults for new coding sessions",
    "build_team_set": "set a folder's coding team",
    "build_team_clear": "stop using a coding team in a folder",
    "build_checks_set": "turn tests after each Build › Code reply on or off in a folder",
    # 29-a (R3.9): a folder's sealed room for night tasks.
    "night_room_set": "answer whether a folder's night tasks use the sealed room",
    # 29-b (R4.33): a coding session's own sealed room.
    "coding_session_sealed": "turn the sealed room on or off for a coding session",
    # Next leaps 12-a: the phone's card before coding work starts.
    "code_start": "ask on your phone before starting coding work in a folder",
    # Next leaps 12-b: what you started from the phone, and carrying it on.
    "code_list": "list the coding work you started from your phone today",
    "code_carry_on": "ask on your phone before carrying coding work on in the same session",
    # Next leaps 23-c: the council asked in chat.
    "council_start": "start the council on a coding task in a folder",
    # 25-c: merge from chat, and its Undo.
    "night_land": "merge coding branches that passed into the branch each started from",
    "night_land_undo": "undo a merge of coding branches",
    "pr_comments_quiet": "stop or start telling you about new review comments on a pull request",
    "night_issues_set": "turn a folder's GitHub switches for tonight on or off (issues labelled jarvis, review comments answered overnight), or set an issue aside",
    # Next leaps 46-b: the Tonight row's two presses on a task held for its account.
    "night_task_answer": "start a task that waits for its account anyway, or wait for that account's reset",
}


def ask_words(tool: str) -> str:
    """What an ask for ``tool`` wants to do ("save a file") — readiness 12A
    (G24): :func:`card_words`, the ONE rule the approval card, the desktop
    toast and the log share, so every registered built-in reads in words
    (it read "use read file" / "use assign work" for the ~140 built-ins
    :data:`ASK_WORDS` did not list). Pure.

    v1.359.0 (wave 9): a connected app's tool is named as the chat footnote
    names it ("use Gmail › search messages"), never "use mcp  gmail  search
    messages" (its id with the underscores spaced)."""
    return card_words(tool)


#: Tools whose lines are bookkeeping, not work — kept out of the log.
_QUIET_TOOLS = frozenset(
    {"delegate", "spawn_agent", "worklist_next", "worklist_status", "blackboard_read",
     "recall_lessons", "skill_search", "skill_load", "tool_list", "list_agents"}
)


# --------------------------------------------------------------------------- #
# v1.358.0 (wave 8, lane 8C, G19): a tool _TOOL_WORDS does not word reads in
# the DASHBOARD's words, never its id. The run card's "What it did" fold and
# the mission log used to say "Builder used history search" and, for a
# connected app, "used mcp  gmail  search messages". These tables are the
# Python twins of dashboard/lib/runWords.ts (AGENT_TOOLS + KIND_NOUN),
# lib/workTarget.ts (KIND_OF), lib/stepWords.ts (STEP_WORDS[kind].count(1))
# and lib/toolWords.ts (appNameWords / appToolNameWords); ``fallback_line`` is
# ``toolStepLine`` there. ONE fixture holds both to the same words:
# dashboard/__tests__/fixtures/tool-lines-v13580.json (written and checked by
# tests/test_one_receipt_v13580.py, read back by
# dashboard/__tests__/one-receipt-v13580.test.tsx).
#
# v1.359.0 (wave 9): a CONNECTED APP's tool is the one exception. The log
# names it as the chat footnote does, by the catalog's display name
# ("used Gmail › search messages", :func:`app_tool_display`); the dashboard's
# twin has no catalog and still reads the pack's id ("gmail: search
# messages"), so app ids sit in the fixture's Python-only ``app_lines``.
# --------------------------------------------------------------------------- #

#: lib/runWords.ts AGENT_TOOLS: (one call that worked, one call as a noun).
_RUN_TOOL_WORDS: dict[str, tuple[str, str]] = {
    "history_search": ("searched your chats", "chat search"),
    # v1.444.0: the browser's downloads (tools/download_tools.py).
    "downloads_list": ("listed your browser's downloads", "downloads list"),
    "download_manage": ("changed where a downloaded file is", "download change"),
    "memory_read": ("looked up a memory", "memory lookup"),
    "memory_search": ("searched its memory", "memory search"),
    "memory_write": ("saved to its memory", "memory save"),
    "memory_propose": ("suggested something to remember", "memory suggestion"),
    "recall": ("searched everything Jarvis knows", "recall"),
    "recall_lessons": ("checked its lessons", "lesson check"),
    "ltm_search": ("searched your knowledge base", "knowledge base search"),
    "ltm_append": ("added to your knowledge base", "knowledge base note"),
    # v1.406.0 (Brain Profiles).
    "brain_search": ("searched your memory base", "memory base search"),
    "brain_read": ("read a note from your memory base", "memory base note"),
    "brain_save": ("saved a note to your memory base", "memory base note"),
    "brain_change": ("changed a note in your memory base", "memory base change"),
    "file_search": ("searched your drives", "drive search"),
    "browse": ("opened a web page", "web page visit"),
    "web_extract": ("read part of a web page", "web page read"),
    "excel_query": ("queried a workbook", "workbook query"),
    "compare_documents": ("compared documents", "document compare"),
    "consult": ("asked a teammate for advice", "request for advice"),
    "ask_lead": ("asked the team lead a question", "question to the team lead"),
    # Next leaps 41-b: twin lib/runWords.ts AGENT_TOOLS.
    "ask_sender": ("asked the computer that sent the task a question", "question to the computer that sent the task"),
    "tell_team": ("added a note for the team", "note for the team"),
    # Native Swarm (v1.805.0): twin lib/runWords.ts AGENT_TOOLS.
    "swarm_plan": ("updated the swarm plan", "swarm plan update"),
    "swarm_spawn": ("started a swarm worker", "swarm worker start"),
    "swarm_post": ("posted a message on the swarm board", "swarm board message"),
    "swarm_read": ("read the swarm board", "swarm board read"),
    "swarm_wait": ("waited for the swarm board", "swarm board wait"),
    "swarm_merge": ("merged a swarm worker's changes", "swarm merge"),
    "swarm_retire": ("stopped a swarm worker", "swarm worker stop"),
    "delegate": ("handed work to a teammate", "hand-off"),
    "spawn_agent": ("started a helper agent", "helper agent start"),
    # v1.474.0 (Hand off): a Build › Code session's tool and its helper.
    "code_handoff_start": ("handed work to another coding tool", "hand-off to another coding tool"),
    "code_handoff_check": ("checked on a helper coding tool", "helper check"),
    "code_handoff_stop": ("stopped a helper coding tool", "helper stop"),
    "code_handoff_list": ("listed the coding tools that can help", "helper listing"),
    # v1.528.0: a connected app (Claude desktop, Codex) over the connector.
    "chat_record": ("saved a chat to the work record", "saved chat"),
    "work_search": ("looked up earlier work", "work lookup"),
    # Next leaps 44-a: another app hands Jarvis a task over the connector
    # (mcpserver/app_work). Twin: lib/runWords.ts AGENT_TOOLS.
    "jarvis_task_start": ("started a task another app handed in", "task from another app"),
    "jarvis_task_check": ("checked on a task another app handed in", "task check"),
    "jarvis_task_stop": ("stopped a task another app handed in", "task stop"),
    # Next leaps 44-b: another app asks to run one of the owner's saved
    # workflows (it asks on a card first). Twin: lib/runWords.ts AGENT_TOOLS.
    "jarvis_workflow_start": ("ran a saved workflow another app asked for", "workflow from another app"),
    # v1.547.0 (next leaps 13-a): the same lookup, asked by the owner's own
    # chats and agents (workmap/tools.py).
    "work_history": ("looked up earlier work", "work lookup"),
    # The intelligence plan, release 6. Twin: lib/runWords.ts AGENT_TOOLS.
    "chat_fullness": ("looked up what is filling this chat", "fullness lookup"),
    # The intelligence plan, release 8 (tools/kept_results.py). Twin:
    # lib/runWords.ts AGENT_TOOLS.
    "kept_result_read": ("read more of a long result", "read of a long result"),
    # The intelligence plan, release 5. Twin: lib/runWords.ts AGENT_TOOLS.
    "checks_list": ("looked up what Iron Jarvis checked", "check lookup"),
    "message_agent": ("messaged a teammate", "message to a teammate"),
    "blackboard_post": ("posted a note for the team", "team note"),
    "blackboard_read": ("read the team's notes", "team notes read"),
    "worklist_add": ("listed the items to work through", "worklist update"),
    "worklist_next": ("picked the next item to work on", "worklist pick"),
    "worklist_done": ("finished an item on its list", "worklist item"),
    "worklist_status": ("checked its list", "worklist check"),
    "skill_search": ("looked for a skill", "skill search"),
    "skill_load": ("loaded a skill", "skill load"),
    "remember_preference": ("noted a preference", "preference note"),
    "notebook": ("updated its notebook", "notebook update"),
    "guide_search": ("searched the Iron Jarvis guide", "guide search"),
    "guide_read": ("read the Iron Jarvis guide", "guide read"),
    "app_search": ("searched your Iron Jarvis setup", "setup search"),
    "app_status": ("checked your Iron Jarvis setup", "setup check"),
    # v1.359.0 integrate (lane 9A review, follow-up 5): every other registered
    # built-in, so no run-log line (worked, failed, refused, waiting) reads a
    # built-in by its spaced id ("used assign work"). Twin: lib/runWords.ts
    # AGENT_TOOLS (the tool-lines fixture holds the two equal);
    # tests/test_integrate_wave9_v13590.py fails on a NEW registered built-in
    # that no table words.
    "app_health": ("checked how Iron Jarvis is doing", "health check"),
    "assign_work": ("queued a task for a teammate", "queued task"),
    "batch_documents": ("worked through a folder of documents", "document batch"),
    "capability_propose": ("suggested a new ability for Iron Jarvis", "ability suggestion"),
    "change_undo": ("undid what it changed", "undo"),
    "changes_list": ("listed its recent changes", "change listing"),
    "channel_connect": ("connected a messaging channel", "channel connection"),
    "channel_toggle": ("switched a messaging channel's listening", "channel switch"),
    "chat_local_only": ("changed Local only for this chat", "Local only change"),
    # v1.438.0 (Wave 4 group B; twin lib/runWords.ts AGENT_TOOLS).
    "model_server_add": ("added a model server", "model server addition"),
    "model_server_default": ("set the default model", "default model change"),
    "model_server_remove": ("removed a model server", "model server removal"),
    "account_add": ("added an account", "account addition"),
    "memory_base_add": ("added a memory base", "memory base addition"),
    # v1.448.0 (Wave A item 4; twin lib/runWords.ts AGENT_TOOLS).
    "mcp_server_add": ("added an extension", "extension addition"),
    "web_service_add": ("saved a web service", "web service addition"),
    "code_load": ("opened a saved script", "script read"),
    "code_run": ("ran a saved script", "saved script run"),
    "code_search": ("searched its saved scripts", "script search"),
    "computer_use_status": ("checked the computer control settings", "computer control check"),
    "config_change": ("changed a setting", "setting change"),
    "config_change_protected": ("changed a protected setting", "protected setting change"),
    "config_list": ("looked up your settings", "settings lookup"),
    "config_secret": ("asked for a key", "key request"),
    "config_set": ("changed a setting", "setting change"),
    "config_undo": ("undid a change", "undo"),
    "create_agent": ("created a new agent", "agent creation"),
    "delegate_remote": ("handed work to another computer", "hand-off to another computer"),
    "excel_accounts_diff": ("compared a workbook's accounts", "account compare"),
    "excel_formula_check": ("checked a formula", "formula check"),
    "calculate": ("worked out the figures", "calculation"),
    # Capability search plan, Phase 1. Twin: lib/runWords.ts AGENT_TOOLS.
    "find_capability": ("looked up what Iron Jarvis can do", "capability lookup"),
    # v1.470.0. Twin: lib/runWords.ts AGENT_TOOLS.
    "tool_script": ("ran a script over its tools", "tool script"),
    # v1.806.0: zero-network confined data & office script sandbox. Twin: lib/runWords.ts.
    "run_data_script": ("ran a data script", "data script"),
    "excel_trace": ("traced how a number is built", "number trace"),
    "excel_reconcile": ("matched two lists of transactions", "transaction match"),
    # v1.564.0 (idea 31-a): a scanned pile becomes named documents.
    # Idea 31-b: the plan sorts a scan or a folder, so it says neither.
    "stack_plan": ("made a sorting plan", "sorting plan"),
    "stack_apply": ("saved the documents sorted from a scan", "save of sorted documents"),
    "files_move": ("moved several files at once", "move of several files"),
    # Idea 33-a: a recording becomes a transcript and checked notes.
    "transcribe_recording": ("made a transcript and notes from a recording", "recording transcript"),
    "excel_live_look": ("looked at the workbook open in Excel", "look at Excel"),
    "excel_live_edit": ("changed the workbook open in Excel", "change in Excel"),
    # Idea 32-a: the document open in Word.
    "word_live_look": ("looked at the document open in Word", "look at Word"),
    "word_live_edit": ("changed the document open in Word", "change in Word"),
    # Idea 32-b: the deck open in PowerPoint.
    "slides_live_look": ("looked at the deck open in PowerPoint", "look at PowerPoint"),
    "slides_live_edit": ("changed the deck open in PowerPoint", "change in PowerPoint"),
    "excel_sheet_spec": ("captured a sheet's layout", "sheet layout capture"),
    "goal_add": ("added a goal", "goal addition"),
    # Leap 08-a. Twin: lib/runWords.ts AGENT_TOOLS.
    "goal_start": ("started a goal", "goal start"),
    "goal_delete": ("dropped a goal", "goal removal"),
    "goal_list": ("checked your goals", "goal check"),
    "schedule_list": ("listed your schedules", "schedule listing"),
    # Leap 05-b. Twin: lib/runWords.ts AGENT_TOOLS.
    "start_list": ("listed what runs on its own", "list of what runs on its own"),
    # Leap 06-a. Twin: lib/runWords.ts AGENT_TOOLS.
    "rehearse": ("ran a rehearsal", "rehearsal"),
    "goal_update": ("updated a goal", "goal update"),
    "grant_revoke": ("took back an always-allow", "always-allow removal"),
    "integration_list": ("listed your web services", "service listing"),
    "integration_test": ("tested a web service", "web service test"),
    "list_agents": ("listed the agents", "agent listing"),
    "notify": ("sent a notification", "notification"),
    "pack_restart": ("restarted an extension", "extension restart"),
    "pack_status": ("checked your extensions", "extension check"),
    "pane_list": ("listed your terminals", "terminal listing"),
    "pane_read": ("read a terminal", "terminal read"),
    "pane_send": ("typed into a terminal", "terminal entry"),
    "pane_spawn": ("opened a terminal", "new terminal"),
    "pane_wait": ("waited for a terminal", "terminal wait"),
    "pixio_generate": ("made an image, video or sound", "media generation"),
    "pixio_models": ("listed the media models", "media model listing"),
    "pixio_params": ("checked a media model's options", "media model check"),
    "pixio_status": ("checked on a media generation", "media check"),
    "pixio_upload": ("published a file for a media generation", "media upload"),
    "provider_rescan": ("looked again for your models", "model rescan"),
    "redact_scan": ("scanned a document for private details", "private details scan"),
    "reflex_create": ("made a rule", "rule creation"),
    "reflex_delete": ("removed a rule", "rule removal"),
    "reflex_update": ("changed a rule", "rule change"),
    "run_doctor": ("ran the health checks", "health check run"),
    "schedule_create": ("made a schedule", "schedule creation"),
    "schedule_delete": ("removed a schedule", "schedule removal"),
    "schedule_update": ("changed a schedule", "schedule change"),
    "secret_list": ("listed your saved keys", "key listing"),
    "secret_set": ("saved a key", "key save"),
    "sentinel_add": ("set up a watcher", "watcher setup"),
    "sentinel_delete": ("removed a watcher", "watcher removal"),
    "sentinel_update": ("switched a watcher on or off", "watcher switch"),
    "skill_create": ("saved a new skill", "skill save"),
    # v1.473.0. Twins: lib/runWords.ts AGENT_TOOLS.
    "skill_update": ("changed a skill", "skill change"),
    "apply_changes": ("made a batch of file changes", "batch of file changes"),
    "tool_create": ("made a new tool", "tool creation"),
    "tool_delete": ("removed a custom tool", "tool removal"),
    "tool_list": ("listed the custom tools", "tool listing"),
    "web_action": ("acted on a web page", "web page action"),
    "web_look": ("looked at a web page", "web page look"),
    # Next leaps 07-a: the Jarvis browser's two chat tools.
    "jarvis_browser_status": ("checked the Jarvis browser", "Jarvis browser check"),
    "jarvis_browser_open": ("opened the Jarvis browser for you to sign in", "Jarvis browser window"),
    "jarvis_browser_site": ("set what the Jarvis browser may do on a site", "Jarvis browser site"),
    # Next leaps 07-b: a recorded task run from its schedule. Twin: lib/runWords.ts.
    "browser_replay": ("ran a recorded task in the Jarvis browser", "recorded task run"),
    "webhook_add": ("added a webhook", "webhook addition"),
    "webhook_delete": ("removed a webhook", "webhook removal"),
    "webhook_update": ("changed a webhook", "webhook change"),
    "workflow_create": ("saved a workflow", "workflow save"),
    "workflow_delete": ("removed a workflow", "workflow removal"),
    "workflow_list": ("listed your workflows", "workflow listing"),
    "workflow_run": ("started a workflow", "workflow start"),
    "workflow_schedule": ("scheduled a workflow", "workflow schedule"),
    "workflow_update": ("changed a workflow", "workflow change"),
    "workflow_put_back": ("put an earlier version of a workflow back", "workflow put back"),
    "workflow_versions": ("listed a workflow's earlier versions", "workflow versions listing"),
    "document_versions": ("listed a document's earlier versions", "document versions listing"),
    "restore_document_version": ("put an earlier version of a document back", "document put back"),
    "app_connect": ("connected an app", "app connection"),
    # v1.435.0 (Wave 3 group H): twin lib/runWords.ts AGENT_TOOLS.
    "app_switch": ("switched an app on or off", "app switch"),
    "app_disconnect": ("disconnected an app", "app disconnect"),
    "app_import": ("added an app from another program", "app import"),
    "channel_remove": ("removed a notification destination", "destination removal"),
    "channel_alerts": ("changed which alerts a destination gets", "alert choice"),
    "generate_media": ("made an image, video or sound", "media generation"),
    # v1.364.0 (IJ harness Phase 1): the new coding tools the work line does
    # not word by kind (multi_edit / notebook_edit are "change", glob is
    # "search", process_start is "command" — _STEP_KIND below).
    "apply_patch": ("applied a patch", "patch"),
    "file_outline": ("checked a file's outline", "file outline"),
    "symbol_info": ("looked up a symbol in code", "symbol lookup"),
    "plan_update": ("updated its plan", "plan update"),
    "process_read": ("read a running program's output", "program output read"),
    "process_write": ("typed into a running program", "program input"),
    "process_stop": ("stopped a running program", "program stop"),
    "mcp_list_resources": ("listed an app's resources", "resource listing"),
    "app_tools_find": ("looked up an app's tools", "tool look-up"),
    "mcp_read_resource": ("read an app's resource", "resource read"),
    # v1.367.0 (IJ harness Phase 4): a Build session's question and plan door.
    "ask_user": ("asked you a question", "question"),
    "exit_plan_mode": ("presented its plan for approval", "plan for approval"),
    # v1.371.0: looking at the user's dev server (harness/page_shot).
    "page_screenshot": ("took a screenshot of a page", "page screenshot"),
    # v1.376.0 (IJ harness part 2, Phase 5): the agent's own browser
    # (harness/page_act). Twin: lib/runWords.ts AGENT_TOOLS.
    "page_open": ("opened a page in its browser", "page opening"),
    "page_click": ("clicked on a page in its browser", "page click"),
    "page_type": ("typed into a page in its browser", "page entry"),
    "page_read": ("read the page in its browser", "page read"),
    # v1.421.0 (Wave 1, A4): the team reviewer's read-only git
    # (harness/git_read). Twin: lib/runWords.ts AGENT_TOOLS.
    "git_read": ("looked something up in git", "git lookup"),
    # v1.435.0 (chat-first plan Wave 3 group G): projects and the user's own
    # agents from chat. Twin: lib/runWords.ts AGENT_TOOLS.
    "project_create": ("made a project", "project creation"),
    "project_update": ("changed a project", "project change"),
    "project_archive": ("changed whether a project is archived", "project archive"),
    "project_focus": ("switched the focused project", "focus switch"),
    "agent_create": ("made an agent", "agent creation"),
    "agent_update": ("changed an agent", "agent change"),
    "agent_pause": ("switched an agent on or off", "agent switch"),
    "agent_delete": ("removed an agent", "agent removal"),
    # v1.438.0 (chat-first plan Wave 4 group C): preferences, lessons and
    # personas from chat. Twin: lib/runWords.ts AGENT_TOOLS.
    "preference_list": ("listed your kept preferences", "preference list"),
    "preference_edit": ("changed a kept preference", "preference change"),
    "preference_forget": ("forgot a kept preference", "preference removal"),
    "lesson_add": ("added a lesson", "lesson"),
    "persona_create": ("made a chat persona", "persona creation"),
    "persona_update": ("changed a chat persona", "persona change"),
    "persona_delete": ("removed or reset a chat persona", "persona removal"),
    # v1.499.0 (vision plan leap 3 Phase 3): the owner's clients from chat.
    # Twin: lib/runWords.ts AGENT_TOOLS.
    # v1.506.0 (north-star 6.2, 6.3): the Improvements page and a backup,
    # from chat. Twin: lib/runWords.ts AGENT_TOOLS.
    "suggestion_list": ("listed the waiting suggestions", "suggestion list"),
    "suggestion_answer": ("answered a suggestion", "suggestion answer"),
    # 18-a: the results of the changes you accepted. Twin: lib/runWords.ts.
    "change_results": ("checked the results of changes you accepted", "results check"),
    # 17-b: the night review run now. Twin: lib/runWords.ts.
    "night_review_run": ("ran the night review", "night review"),
    "backup_now": ("backed up Iron Jarvis", "backup"),
    # Next leaps 41-a: what a paired computer may do here. Twin:
    # lib/runWords.ts AGENT_TOOLS.
    "peer_allows": ("listed what your paired computers may do", "paired computers list"),
    "peer_allow_off": ("switched off something a paired computer may do", "paired computer switch"),
    "send_to_computer": ("sent this chat to another computer", "chat sent to another computer"),
    # 10-c: a file sent to the phone. Twin: lib/runWords.ts AGENT_TOOLS.
    "phone_send": ("sent a file to your phone", "file sent to your phone"),
    # Next leaps 44-a: which other apps may hand Jarvis tasks. Twin:
    # lib/runWords.ts AGENT_TOOLS.
    "app_tasks": ("listed which other apps may hand Jarvis tasks", "other apps list"),
    "app_tasks_off": ("stopped an app handing Jarvis tasks", "other app switch"),
    # Next leaps 35-a: other programs' windows on this PC.
    "desktop_windows": ("listed the programs with a window open", "open programs list"),
    "desktop_look": ("read a program's window", "program window read"),
    "desktop_programs": ("listed which programs Jarvis may read", "programs list"),
    "desktop_program_off": ("stopped Jarvis reading a program", "program switch"),
    # Next leaps 35-b: acting in another program's window.
    "desktop_press": ("pressed a control in a program's window", "program window press"),
    "desktop_type": ("typed in a program's window", "program window typing"),
    "desktop_choose": ("chose an item in a program's window", "program window choice"),
    "desktop_key": ("pressed a key in a program's window", "program window key"),
    # Next leaps 35-c: a saved desktop task. Twin: lib/runWords.ts AGENT_TOOLS.
    "desktop_save_task": ("saved a recorded task from a program's window", "recorded task"),
    "desktop_replay": ("ran a recorded task in a program's window", "recorded task run"),
    # Next leaps 11-a: the paired phones. Twin: lib/runWords.ts AGENT_TOOLS.
    "phone_status": ("looked at your paired phones", "paired phones list"),
    "phone_switch_off": ("switched off a paired phone", "paired phone switch"),
    # Next leaps 43-a: the model library. Twin: lib/runWords.ts AGENT_TOOLS.
    "model_library": ("looked at which models fit this PC", "model library"),
    "model_download": ("started downloading a model", "model download"),
    # Next leaps 43-b. Twin: lib/runWords.ts AGENT_TOOLS.
    "model_load": ("loaded a model", "model load"),
    "model_unload": ("unloaded a model", "model unload"),
    "model_remove": ("removed a model", "model removal"),
    # Next leaps 43-d. Twin: lib/runWords.ts AGENT_TOOLS.
    "model_try": ("started a model try on your last questions", "model try"),
    # The intelligence plan, release 9. Twin: lib/runWords.ts AGENT_TOOLS.
    "model_report": ("looked at what your own models are good at", "model check"),
    "model_measure": ("started measuring one of your own models", "model measure"),
    # Next leaps 46-a: what everything cost. Twin: lib/runWords.ts AGENT_TOOLS.
    # "cost lookup", not "usage report": the article rule reads a leading u
    # as a vowel and would say "tried an usage report".
    "usage_report": ("looked up what your work cost", "cost lookup"),
    # Next leaps 04-b: a folder's open item closed or reopened from chat.
    # Twin: lib/runWords.ts AGENT_TOOLS. Review 6 (north star 1): a call that
    # works may only list, or answer Not yet on an item still open, so these
    # words are true for every such call; the card's are in ASK_WORDS.
    "open_item_close": ("looked over this folder's open items", "open item check"),
    "open_item_reopen": ("looked over this folder's open items", "open item check"),
    # Next leaps 28-a: the folder's coding record. Twin: lib/runWords.ts AGENT_TOOLS.
    "coding_record": ("looked up how each model did in this folder", "coding record"),
    # Plug-in plan P1a–P1c: what you plugged in. Twin: lib/runWords.ts AGENT_TOOLS.
    "plugin_list": ("listed what you plugged in", "list of what you plugged in"),
    "plugin_inspect": ("checked something to plug in", "check of something to plug in"),
    "plugin_scope_set": ("changed which project uses an extension or web service", "project scope change"),
    # Next leaps 15-b: what memory gave a reply, and That's wrong. Twin:
    # lib/runWords.ts AGENT_TOOLS.
    "memory_used": ("looked up what memory gave a reply", "memory lookup"),
    "memory_fix": ("changed something memory gave a reply", "memory fix"),
    "client_list": ("listed your clients", "client list"),
    "client_answer": ("noted whether a name is one of your clients", "client answer"),
    "client_update": ("changed one of your clients", "client change"),
    "client_preference_add": ("saved a preference for one client", "client preference"),
    "client_preference_change": ("changed a preference kept for one client", "client preference change"),
    "client_preference_forget": ("forgot a preference kept for one client", "client preference removal"),
    # v1.438.0 (chat-first plan Wave 4 group A): the night shift and a
    # folder's coding settings. Twin: lib/runWords.ts AGENT_TOOLS.
    "night_task_add": ("queued a coding task for tonight", "night task"),
    "night_task_list": ("listed tonight's tasks", "night list"),
    "night_task_cancel": ("cancelled a task queued for tonight", "night task cancel"),
    "night_task_move": ("changed the order of tonight's tasks", "night order"),
    "build_folder_show": ("looked up a folder's coding settings", "folder settings lookup"),
    "build_defaults_set": ("set a folder's defaults for new coding sessions", "folder defaults"),
    "build_defaults_clear": ("cleared a folder's defaults for new coding sessions", "folder defaults"),
    "build_team_set": ("set a folder's coding team", "folder team"),
    "build_team_clear": ("stopped using a coding team in a folder", "folder team"),
    # 22-a (R1.9): Iron Jarvis's check after each Build › Code reply.
    # Twin: lib/runWords.ts AGENT_TOOLS.
    "build_checks_set": ("switched tests after each Build › Code reply on or off in a folder", "folder tests switch"),
    "coding_reply_check": ("looked up whether a coding reply's tests passed", "test result lookup"),
    "coding_tool_protection": ("looked up what a coding tool reports about its protection", "protection lookup"),
    # 29-a (R3.9): a folder's sealed room for night tasks. Twin: lib/runWords.ts.
    "night_room_set": ("answered whether a folder's night tasks use the sealed room", "sealed room answer"),
    # 29-b (R4.33): a coding session's own sealed room. Twin: lib/runWords.ts.
    "coding_session_sealed": ("switched the sealed room on or off for a coding session", "sealed room switch"),
    # Next leaps 12-a: the phone's card before coding work starts.
    # Twin: lib/runWords.ts AGENT_TOOLS.
    "code_start": ("asked on your phone before starting coding work in a folder", "coding work card"),
    # Next leaps 12-b. Twin: lib/runWords.ts AGENT_TOOLS.
    "code_list": ("listed the coding work you started from your phone today", "coding work list"),
    "code_carry_on": ("asked on your phone before carrying coding work on in the same session", "carry-on card"),
    # Next leaps 23-c: the council asked in chat. Twin: lib/runWords.ts.
    "council_start": ("started the council on a coding task in a folder", "council"),
    # 25-c: merge from chat. Twin: lib/runWords.ts.
    "night_land_preview": ("looked at what would be merged", "merge preview"),
    "night_land": ("merged coding branches that passed", "merge"),
    "night_land_undo": ("undid a merge of coding branches", "merge Undo"),
    # 26-a (R2.16): a pull request's review comments. Twin: lib/runWords.ts.
    "pr_comments_list": ("read the review comments on a pull request", "review comments lookup"),
    "pr_comments_quiet": ("switched telling you about a pull request's review comments", "review comments switch"),
    "night_issues_set": ("changed a folder's GitHub switches for tonight", "GitHub switch change"),
    # Next leaps 46-b: the answer to a night task held for its account. Twin: lib/runWords.ts.
    "night_task_answer": ("answered a task that waits for its account", "task answer"),
    # 24-a (R3.6): the board's Coding view. Twin: lib/runWords.ts.
    "coding_board": ("looked at the board's coding work", "board lookup"),
    # C5: PC Chat controls for queued tasks, coding sessions, and team objectives.
    # Twin: lib/runWords.ts AGENT_TOOLS.
    "assignment_list": ("listed queued tasks", "task queue list"),
    "assignment_manage": ("updated the task queue", "task queue update"),
    "coding_session_list": ("listed your coding sessions", "coding session list"),
    "coding_session_start": ("started a coding session", "coding session start"),
    "coding_session_steer": ("sent a note to a coding session", "coding session note"),
    "mission_list": ("listed your team objectives", "team objective list"),
    "mission_start": ("started a team objective", "team objective start"),
    # Option B: on-demand sealed micro-apps in the chat side canvas.
    # Twin: lib/runWords.ts AGENT_TOOLS.
    "microapp_render": ("opened an interactive view", "interactive view"),
    "microapp_update": ("updated an interactive view", "interactive view update"),
}

#: browser/tools.py's 15 built-in browser tools, by EXACT name (the
#: dashboard's lib/toolWords BROWSER_TOOLS) — never a ``browser_`` prefix.
_BROWSER_TOOLS = frozenset({
    "browser_get_status", "browser_list_tabs", "browser_get_active_tab",
    "browser_read_page", "browser_get_elements", "browser_screenshot",
    "browser_activate_tab", "browser_scroll", "browser_create_tab",
    "browser_close_tab", "browser_click", "browser_type", "browser_press_key",
    "browser_navigate", "browser_fill_form",
})

#: lib/workTarget.ts KIND_OF: the built-ins the work line words by kind.
_STEP_KIND: dict[str, str] = {
    **dict.fromkeys(
        ("read_file", "file_outline", "symbol_info", "read_document", "extract_pdf", "view_image", "excel_read",
         "excel_profile", "image_info", "pdf_form_fields"), "read"),
    **dict.fromkeys(
        ("write_file", "write_document", "convert_document", "image_convert",
         "image_resize", "pdf_split", "redact_pii"), "make"),
    **dict.fromkeys(
        ("edit_file", "docx_edit", "pptx_edit", "excel_edit", "excel_apply_spec", "rename_file",
         "pdf_arrange", "pdf_form_fill", "multi_edit", "notebook_edit"), "change"),
    **dict.fromkeys(("list_files", "list_folder"), "folder"),
    **dict.fromkeys(("grep", "glob"), "search"),
    "web_search": "web",
    "web_fetch": "page",
    **dict.fromkeys(("shell", "run_code", "repl", "process_start"), "command"),
    "rest_call": "service",
    # v1.376.0: the agent's own browser (lib/workTarget's "site" kind).
    **dict.fromkeys(
        ("page_open", "page_click", "page_type", "page_read", "page_screenshot"), "site"),
}

#: lib/stepWords.ts STEP_WORDS[kind].count(1) + lib/runWords.ts KIND_NOUN.
_KIND_WORDS: dict[str, tuple[str, str]] = {
    "read": ("read 1 file", "file read"),
    "make": ("made 1 file", "file save"),
    "change": ("changed 1 file", "file change"),
    "folder": ("looked in 1 folder", "folder listing"),
    "search": ("searched files", "file search"),
    "web": ("searched the web", "web search"),
    "page": ("read 1 web page", "web page read"),
    "command": ("ran 1 command", "command"),
    "browser": ("used your browser", "browser step"),
    "service": ("called a web service", "web service call"),
    "site": ("used its browser", "step in its browser"),
}

_APP_NAME_MAX = 40
_APP_TOOL_MAX = 60
_APP_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")


def _cut_words(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _app_tool_parts(tool: str) -> tuple[str, str] | None:
    """``mcp__<pack>__<tool>`` split at the FIRST ``__`` after the prefix
    (lib/toolWords appToolParts), else None."""
    if not tool.startswith("mcp__"):
        return None
    rest = tool[len("mcp__"):]
    cut = rest.find("__")
    if cut <= 0:
        return None
    app, name = rest[:cut], rest[cut + 2:]
    if not _APP_ID.match(app) or not name.strip():
        return None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in name):
        return None
    return app, name


def app_name_words(app: str) -> str:
    """lib/toolWords appNameWords: the pack's id with spaces, one short line."""
    words = " ".join(app.replace("_", " ").split())
    return _cut_words(words or app, _APP_NAME_MAX)


def app_tool_name_words(name: str) -> str:
    """lib/toolWords appToolNameWords: "search_messages" → "search messages",
    "listOpenIssues" → "list open issues", an acronym keeps its case."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    words = [w for w in re.split(r"[\s_-]+", spaced) if w]
    words = [w.lower() if re.fullmatch(r"[A-Z][a-z]+", w) else w for w in words]
    return _cut_words(" ".join(words) or name, _APP_TOOL_MAX)


#: v1.359.0 (wave 9): how a connected app's tool is joined to its app, the
#: chat footnote's own form ("Gmail › search messages",
#: ``daemon/chat_turn.refusal_footnotes``).
APP_TOOL_JOIN = " › "


def app_tool_display(tool: str) -> str | None:
    """A connected app's tool as the chat footnote names it — the CATALOG's
    display name and the tool's words, "Gmail › search messages" — or None
    for any other id.

    v1.359.0 (wave 9): the run log said "used gmail: search messages" (the
    pack id) while the chat footnote said "Gmail › search messages" (the
    catalog). ONE source for both: ``daemon.chat_turn.app_tool_words``, the
    footnote's own helper (imported at call time, like the orchestrator's
    other reads of that module), so the two can never drift; if that read
    fails the pack's own words stand in, in the same form. Pure."""
    parts = _app_tool_parts(str(tool or "").strip())
    if parts is None:
        return None
    try:
        from ..daemon.chat_turn import app_tool_words

        named = app_tool_words(str(tool).strip())
    except Exception:  # noqa: BLE001 — the pack's own words are a fine label
        named = None
    if named:
        return f"{named[0]}{APP_TOOL_JOIN}{named[1]}"
    return f"{app_name_words(parts[0])}{APP_TOOL_JOIN}{app_tool_name_words(parts[1])}"


def tool_own_name(tool: str) -> str:
    """A tool said by its own name — a connected app's tool as the chat
    footnote names it ("Gmail › search messages", :func:`app_tool_display`),
    anything else with spaces."""
    tid = str(tool or "").strip()
    if not tid:
        return "a tool"
    shown = app_tool_display(tid)
    if shown:
        return shown
    loose = re.match(r"^mcp__(.+?)__(.+)$", tid)
    if loose:
        server = " ".join(loose.group(1).replace("_", " ").split())
        rest = " ".join(loose.group(2).replace("_", " ").split())
        return f"{server}: {rest}" if server and rest else tid
    return " ".join(tid.replace("_", " ").split()) or tid


def _step_kind(tool: str) -> str | None:
    if tool in _STEP_KIND:
        return _STEP_KIND[tool]
    if tool in _BROWSER_TOOLS:
        return "browser"
    return None


def fallback_line(tool: str, ok: bool) -> str:
    """ONE call of a tool ``_TOOL_WORDS`` does not word, in the dashboard's
    words (lib/runWords ``toolStepLine``): "searched your chats", "read 1 web
    page", "used rename real file"; a connected app's tool by its catalog
    name, "used Gmail › search messages" (v1.359.0); a failed one "tried a
    chat search and it failed" / "tried Gmail › … and it failed". Pure."""
    tid = str(tool or "").strip()
    words = _RUN_TOOL_WORDS.get(tid)
    if words is None:
        kind = _step_kind(tid)
        words = _KIND_WORDS.get(kind) if kind else None
    if words is not None:
        if ok:
            return words[0]
        noun = words[1]
        article = "an" if noun[:1].lower() in "aeiou" else "a"
        return f"tried {article} {noun} and it failed"
    own = tool_own_name(tid)
    return f"used {own}" if ok else f"tried {own} and it failed"


#: The first word of a "did" phrase above (``_RUN_TOOL_WORDS[t][0]``,
#: ``_KIND_WORDS[k][0]``) in the present, so a refusal can say what a call
#: set out to do in the SAME words the log uses when it ran ("searched your
#: chats" → "search your chats"). Every first word those tables use is here
#: (pinned): a new phrase whose verb is missing reads "use <its name>".
_PRESENT: dict[str, str] = {
    "added": "add", "asked": "ask", "called": "call", "changed": "change",
    "checked": "check", "compared": "compare", "finished": "finish",
    "handed": "hand", "listed": "list", "loaded": "load", "looked": "look",
    "made": "make", "messaged": "message", "noted": "note", "opened": "open",
    "picked": "pick", "posted": "post", "queried": "query", "ran": "run",
    "read": "read", "saved": "save", "searched": "search", "started": "start",
    "suggested": "suggest", "updated": "update", "used": "use",
    # v1.506.0: "answered a suggestion", "backed up Iron Jarvis".
    "answered": "answer", "backed": "back",
    # The intelligence plan, release 11: "put an earlier version … back".
    "put": "put",
    # Idea 31-b: files_move.
    "moved": "move",
    # v1.359.0 integrate: the verbs of the built-ins worded above.
    "acted": "act",
    "captured": "capture",
    "connected": "connect",
    "created": "create",
    "dropped": "drop",
    "published": "publish",
    "queued": "queue",
    "removed": "remove",
    "restarted": "restart",
    # Next leaps 43-b: "unloaded a model".
    "unloaded": "unload",
    "scanned": "scan",
    "scheduled": "schedule",
    "sent": "send",
    "set": "set",
    "switched": "switch",
    "tested": "test",
    "took": "take",
    "typed": "type",
    "undid": "undo",
    "waited": "wait",
    "worked": "work", "traced": "trace", "matched": "match",
    # v1.364.0 (IJ harness Phase 1).
    "applied": "apply",
    "stopped": "stop",
    # v1.367.0 (IJ harness Phase 4).
    "presented": "present",
    # v1.376.0 (IJ harness part 2, Phase 5).
    "clicked": "click",
    # v1.435.0 (Wave 3 group H).
    "disconnected": "disconnect",
    # v1.438.0 (Wave 4 group C).
    "forgot": "forget",
    # v1.438.0 (Wave 4 group A).
    "cancelled": "cancel",
    "cleared": "clear",
    # Leap 06-a.
    "rehearsed": "rehearse",
    # Next leaps 35-b: acting in a program's window.
    "pressed": "press",
    "chose": "choose",
    # 25-c: "merged coding branches that passed" (night_land).
    "merged": "merge",
}


def _present_phrase(did: str) -> str | None:
    """"read 1 file" → "read a file", "searched your chats" → "search your
    chats"; None when the verb is not in :data:`_PRESENT`. Pure."""
    head, _, rest = str(did or "").partition(" ")
    verb = _PRESENT.get(head)
    if verb is None:
        return None
    words = f"{verb} {rest}".strip() if rest else verb
    return re.sub(r"\b1 ", "a ", words)


def do_words(tool: str) -> str:
    """What a call of ``tool`` set out to do, as words that follow "to"
    (v1.359.0, wave 9, G19 remainder) — the words the rest of the log uses:

    * the approval card's words for a built-in it words ("save a file",
      "run a command" — :data:`ASK_WORDS`, pinned equal to lib/toolWords);
    * a connected app's tool by its catalog name ("use Gmail › search
      messages", :func:`app_tool_display`);
    * else the log's own line for the tool, in the present ("search your
      chats", "read a file", "use your browser");
    * a custom tool by the only name it has ("use rename real file").

    Never a built-in's spaced id. Pure.

    Readiness 12A (G22/G24): :func:`card_words` — the approval card's own
    rule, so a built-in browser tool reads "act in a browser tab" here as on
    its card."""
    return card_words(tool)


#: Readiness 12A (G24): what the approval card says for a built-in browser
#: tool (lib/toolWords ``toolWords`` — the card's tab answer says the rest).
BROWSER_CARD_WORDS = "act in a browser tab"


def card_words(tool: str) -> str:
    """What a call of ``tool`` sets out to do, completing "The assistant wants
    to …" — THE ONE RULE (readiness 12A, G22/G24) the approval card
    (``dashboard/lib/toolWords.toolWords``), the desktop's ask toast
    (``desktop/main.js askToolWords``), the activity log's "needed your OK
    to …" / "is waiting for your OK to …" lines and the chat's refusal
    footnote all read, so every registered built-in has the same words on
    each (``scripts/gen_tool_words.py`` writes the dashboard's and the
    desktop's tables FROM this function; ``tests/test_tool_words_everywhere_
    v1387.py`` builds the real registry and fails on a built-in it cannot
    word):

    * the card's own phrase (:data:`ASK_WORDS`, == lib/toolWords WORDS);
    * a built-in browser tool, :data:`BROWSER_CARD_WORDS`;
    * a connected app's tool by its catalog name ("use Gmail › search
      messages", :func:`app_tool_display`);
    * else the log's own line for the tool, in the present ("search your
      chats", "read a file");
    * a custom tool by the only name it has ("use rename real file") — never
      described in words the app cannot vouch for.

    Pure."""
    name = str(tool or "").strip()
    if not name:
        return "use a tool"
    if name in ASK_WORDS:
        return ASK_WORDS[name]
    if name in _BROWSER_TOOLS:
        return BROWSER_CARD_WORDS
    if name.startswith("mcp__"):
        return f"use {tool_own_name(name)}"
    words = _RUN_TOOL_WORDS.get(name)
    if words is None:
        kind = _step_kind(name)
        words = _KIND_WORDS.get(kind) if kind else None
    if words is not None:
        present = _present_phrase(words[0])
        if present:
            return present
    return f"use {tool_own_name(name)}"


#: The first word of a "did" phrase (:data:`_PRESENT`'s keys) as the chat's
#: work line says it WHILE the step runs (readiness 12A, G22: "Searching your
#: chats", where it read "Running history_search"). Every first word
#: :data:`_RUN_TOOL_WORDS` uses is here (pinned).
_ING: dict[str, str] = {
    "added": "adding", "asked": "asking", "called": "calling", "changed": "changing",
    "checked": "checking", "compared": "comparing", "finished": "finishing",
    "handed": "handing", "listed": "listing", "loaded": "loading", "looked": "looking",
    "made": "making", "messaged": "messaging", "noted": "noting", "opened": "opening",
    "picked": "picking", "posted": "posting", "queried": "querying", "ran": "running",
    "read": "reading", "saved": "saving", "searched": "searching", "started": "starting",
    "suggested": "suggesting", "updated": "updating", "used": "using",
    "answered": "answering", "backed": "backing",
    # The intelligence plan, release 11.
    "put": "putting",
    # Idea 31-b: files_move.
    "moved": "moving",
    "acted": "acting", "captured": "capturing", "connected": "connecting",
    "created": "creating", "dropped": "dropping", "published": "publishing",
    "queued": "queuing", "removed": "removing", "restarted": "restarting",
    # Next leaps 43-b.
    "unloaded": "unloading",
    "scanned": "scanning", "scheduled": "scheduling", "sent": "sending", "set": "setting",
    "switched": "switching", "tested": "testing", "took": "taking", "typed": "typing",
    "undid": "undoing", "waited": "waiting", "worked": "working", "traced": "tracing", "matched": "matching", "applied": "applying",
    "stopped": "stopping", "presented": "presenting", "clicked": "clicking",
    "disconnected": "disconnecting", "forgot": "forgetting", "cancelled": "cancelling",
    "cleared": "clearing",
    "rehearsed": "rehearsing",
    # Next leaps 35-b.
    "pressed": "pressing", "chose": "choosing",
    # 25-c.
    "merged": "merging",
}


def doing_phrase(did: str) -> str | None:
    """"searched your chats" → "searching your chats"; None when the verb is
    not in :data:`_ING`. Pure."""
    head, _, rest = str(did or "").partition(" ")
    verb = _ING.get(head)
    if verb is None:
        return None
    return f"{verb} {rest}".strip() if rest else verb


def step_line_words(tool: str) -> tuple[str, str] | None:
    """The chat's work line for a built-in the line does not word by KIND
    (readiness 12A, G22): ``(done, doing)`` — "Searched your chats" /
    "Searching your chats" — from the run log's own line
    (:data:`_RUN_TOOL_WORDS`), or None for a tool that has none (a kind's
    tool, a browser tool, an app's, a custom one). Pure."""
    name = str(tool or "").strip()
    if name in _STEP_KIND or name in _BROWSER_TOOLS:
        return None  # the line words these by kind (lib/workTarget KIND_OF)
    words = _RUN_TOOL_WORDS.get(name)
    if words is None:
        return None
    doing = doing_phrase(words[0])
    if doing is None:
        return None
    cap = lambda t: t[:1].upper() + t[1:]  # noqa: E731 — one line, pure
    return cap(words[0]), cap(doing)


def _service_name(raw: Any) -> str:
    """The saved service a ``rest_call`` named, by its name only (the tool
    takes "<name> (<id>)" too — lib/toolWords serviceNameWords)."""
    flat = " ".join(str(raw or "").split())
    named = re.match(r"^(.+?)\s*\([^()]*\)$", flat)
    return _short((named.group(1) if named else flat).strip(), 60)


def tool_line(tool: str, args: dict[str, Any], ok: bool) -> str:
    """One plain-words line for a tool call. Never quotes a whole argument
    blob — a basename, a short query, a service's name, or nothing.

    v1.358.0 (G19): a tool the table above does not word reads in the
    dashboard's own words (:func:`fallback_line`), never its id."""
    words = _TOOL_WORDS.get(tool)
    if words is None:
        return fallback_line(tool, ok)
    x = _base(args.get("path") or args.get("file") or args.get("source") or args.get("dst") or "")
    q = _short(args.get("query") or args.get("pattern") or args.get("q") or "", 60)
    a = _short(args.get("agent") or "a teammate", 40)
    sv = _service_name(args.get("service"))
    u = _page_where(args.get("url"))
    t = _short(_page_mask(args.get("target") or args.get("css") or ""), 60)
    text = words[0] if ok else words[1]
    if "{x}" in text and not x:
        text = text.replace(" {x}", " a file").replace("{x}", "a file")
    if "{q}" in text and not q:
        text = text.replace(" for “{q}”", "")
    if "{s}" in text and not sv:
        text = text.replace("{s}", "a web service")
    if "{u}" in text and not u:
        text = text.replace("{u}", "a page")
    if "{t}" in text and not t:
        return fallback_line(tool, ok)  # "clicked on a page in its browser"
    return text.format(x=x, q=q, a=a, s=sv, u=u, t=t)


def _page_mask(text: Any) -> str:
    try:
        from ..detections.redact import mask

        return mask(str(text or ""))
    except Exception:  # noqa: BLE001
        return str(text or "")


def _page_where(url: Any) -> str:
    """A page's address as the agent's browser says it ("localhost:5173/cart":
    host and path, no query string — harness/page_browser.where)."""
    try:
        from ..harness.page_browser import where

        return where(url)
    except Exception:  # noqa: BLE001
        return ""


def session_options(session: Any) -> dict[str, Any]:
    """The decoded run options of a session row — ``{}`` for a legacy row or
    junk in the column. Never raises."""
    raw = getattr(session, "options_json", None)
    if not raw:
        return {}
    try:
        out = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def _goal_of(session: Any) -> str:
    """Leap 08-d: the goal id a run's origin names (``goal:<id>``), else "".
    Pure; never raises."""
    from ..goals.goal_list import goal_of_origin

    return goal_of_origin(getattr(session, "origin", None))


def display_objective(session: Any) -> str:
    """What the user ASKED for, for display (v1.309.0, contract 5/6).

    A continuation's ``Session.task`` is the model-facing recap ("<message>
    [Continuing an earlier session. Original task: …]"); shown as the
    mission's objective it filled the Recent list with recap-wrapped text and
    listed every follow-up as a new, oddly-worded mission. The continue door
    stores the user's own words in ``options["objective"]`` (Track A writes
    it in ``continue_session``; the route also stamps it), and that wins;
    every other mission's objective IS its task.

    H-3: ...as the owner is shown it (``goals.goal_list.shown_task``): a
    goal's try reads in its goal's own words, never the list block the model
    was given (``GET /sessions/interrupted``'s ``objective`` is this, so the
    bell's card for a try a restart cut off says the goal's words)."""
    objective = session_options(session).get("objective")
    if isinstance(objective, str) and objective.strip():
        return objective.strip()
    from ..goals.goal_list import shown_task_of

    return shown_task_of(session)


def continued_as(db, session_id: str, since: Any = None) -> str | None:
    """The id of the NEWEST session continuing ``session_id``, or None
    (v1.309.0, interrupted-mission-no-continue). No column links a
    continuation to its parent, so the continue and retry-failed doors stamp
    ``options["continued_from"]`` on the new row (always overwritten — run
    options carry over through ``_stored_options``). The LIKE only narrows the
    candidates; each one is decoded and checked, so a formatting difference
    or an id that is a prefix of another can never produce a wrong link.

    BOUNDED (v1.309.0 review): the view runs this every 2 s, and a bare LIKE
    is an unindexed scan of the WHOLE session table per tick — a cost the
    statement-count pin cannot see. Two facts true of every continuation
    narrow it first: it is a mission (only a mission's continuation is
    stamped) and it was created no earlier than the mission it continues
    (``since`` = that row's ``created_at``)."""
    if not session_id:
        return None
    stmt = select(Session.id, Session.options_json).where(
        Session.origin == MISSION_ORIGIN,
        Session.options_json.like(f"%{session_id}%"),  # type: ignore[union-attr]
    )
    if since is not None:
        stmt = stmt.where(Session.created_at >= since)  # type: ignore[operator]
    rows = db.exec(
        stmt
        .order_by(
            Session.created_at.desc(),  # type: ignore[attr-defined]
            literal_column("session.rowid").desc(),
        )
        .limit(_CONTINUATION_ROWS)
    )
    for sid, raw in rows:
        try:
            opts = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(opts, dict) and opts.get("continued_from") == session_id and sid != session_id:
            return str(sid)
    return None


def _walk(db, root_id: str) -> tuple[list[Session], dict[str, list[AgentRun]]]:
    """``(member sessions in discovery order, runs by session id)`` — the
    delegation tree under ``root_id`` (root included in ``runs``).

    v1.309.0: the member rows of one depth are read in ONE statement (it was
    a ``db.get`` per member), so the walk costs a fixed number of statements
    per DEPTH — capped at ``_MAX_DEPTH`` — however large the team."""
    runs_by: dict[str, list[AgentRun]] = {}
    members: list[Session] = []
    seen = {root_id}
    frontier = list(db.exec(select(AgentRun).where(AgentRun.session_id == root_id)))
    runs_by[root_id] = list(frontier)
    for _depth in range(_MAX_DEPTH):
        parent_ids = [r.id for r in frontier]
        if not parent_ids:
            break
        linked = list(
            db.exec(
                select(AgentRun)
                .where(AgentRun.parent_id.in_(parent_ids))  # type: ignore[attr-defined, union-attr]
                .order_by(AgentRun.created_at)  # type: ignore[arg-type]
            )
        )
        candidates: list[str] = []
        for r in linked:
            sid = r.session_id
            if not sid or sid in seen:
                continue
            seen.add(sid)
            candidates.append(sid)
        rows: dict[str, Session] = {}
        if candidates:
            rows = {
                row.id: Session(**row.model_dump())
                for row in db.exec(
                    select(Session).where(Session.id.in_(candidates))  # type: ignore[attr-defined]
                )
            }
        next_ids: list[str] = []
        for sid in candidates:
            row = rows.get(sid)
            if row is None:
                continue
            members.append(row)
            next_ids.append(sid)
            if len(members) >= _MAX_MEMBERS:
                break
        frontier = []
        if next_ids:
            frontier = list(
                db.exec(
                    select(AgentRun).where(AgentRun.session_id.in_(next_ids))  # type: ignore[attr-defined]
                )
            )
            for r in frontier:
                runs_by.setdefault(r.session_id, []).append(r)
        if len(members) >= _MAX_MEMBERS:
            break
    return members, runs_by


def _status(session: Session, runs: list[AgentRun], waiting: bool) -> str:
    """``waiting_you`` | ``queued`` | ``working`` | ``done`` | ``failed`` |
    ``cancelled`` — the card's one word, from the row and its runs."""
    st = session.status
    if st is SessionStatus.COMPLETED:
        return "done"
    if st is SessionStatus.FAILED:
        return "failed"
    if st is SessionStatus.CANCELLED:
        return "cancelled"
    if waiting or any(r.state is AgentState.WAITING for r in runs):
        return "waiting_you"
    if st is SessionStatus.QUEUED or not runs:
        return "queued"
    return "working"


def _plan_counts(events: list[EventRecord], session_id: str) -> tuple[int, int, str]:
    """``(steps planned, steps finished, current step goal)`` from the
    decomposed lane's persisted ``plan.*`` events for one session."""
    total = finished = 0
    current = ""
    for ev in events:
        if ev.session_id != session_id:
            continue
        data = _payload(ev)
        if ev.type == EventType.PLAN_CREATED:
            steps = data.get("steps")
            total = len(steps) if isinstance(steps, list) else total
            finished, current = 0, ""
        elif ev.type == EventType.PLAN_STEP_STARTED:
            current = _short(data.get("goal") or "", 90)
        elif ev.type == EventType.PLAN_STEP_COMPLETED:
            finished += 1
    return total, min(finished, total) if total else finished, current


def progress_for(status: str, steps: int, plan: tuple[int, int, str]) -> dict[str, Any]:
    """The card's bar. ``pct`` is None unless something COUNTS it."""
    total, finished, current = plan
    if status == "done":
        return {"pct": 100, "label": "Done", "basis": "done"}
    if status == "queued":
        return {"pct": 0, "label": "Waiting to start", "basis": "queued"}
    if status in ("failed", "cancelled"):
        return {"pct": None, "label": "Failed" if status == "failed" else "Stopped", "basis": status}
    if total > 0:
        pct = int(finished * 100 / total)
        label = f"Step {min(finished + 1, total)} of {total}"
        if current:
            label += f": {current}"
        return {"pct": pct, "label": label, "basis": "plan"}
    if status == "waiting_you":
        return {"pct": None, "label": "Waiting for your OK", "basis": "waiting"}
    if status == "waiting_remote":
        # v1.420.0 (C6.3, G62): a remote took the job and reports later.
        return {"pct": None, "label": "Accepted, will report back", "basis": "waiting_remote"}
    label = f"Working · step {steps}" if steps else "Working"
    return {"pct": None, "label": label, "basis": "steps"}


def _team_documents(db, sessions: dict[str, Session]) -> dict[str, list[str]]:
    """``{session id: documents}`` for the whole team in ONE statement
    (v1.309.0) — the exact ``outcome.session_result`` ``documents`` list for
    every session in ``sessions``, without reading a single tool output.

    ``session_result`` walks every invocation of a session and looks each one
    up in the undo journal; only the rows that HAVE a file journal can name a
    document, so this joins the two and selects just those rows' id, session,
    journal kind and envelope. Same rules, same order: undo rows skipped;
    ``file_delete`` = created, ``file_restore`` = changed, ``files_delete``
    expands its envelope into created; a path both created and changed is a
    creation; workspace-relative de-duplication, then resolved under the
    session's workspace (no workspace = no documents), capped at the same
    list cap. Ties on ``created_at`` break on rowid, which is the order
    ``session_result``'s single-session read returns them in.
    ``test_team_documents_match_the_ledger_after_the_rewrite`` is the golden
    pin that keeps this and ``session_result`` agreeing.
    """
    from .outcome import (
        _CHANGED_KIND,
        _CREATED_KIND,
        _CREATED_MANY_KIND,
        _LIST_CAP,
        _PATCH_KIND,
        _envelope_path,
        _envelope_paths,
        _patch_paths,
        _rel,
    )

    out: dict[str, list[str]] = {sid: [] for sid in sessions}
    if not sessions:
        return out
    rows = db.exec(
        select(ToolInvocation.session_id, UndoJournal.kind, UndoJournal.pre_inline)
        .join(UndoJournal, UndoJournal.action_id == ToolInvocation.id)  # type: ignore[arg-type]
        .where(
            ToolInvocation.session_id.in_(list(sessions)),  # type: ignore[attr-defined]
            ToolInvocation.undo_of.is_(None),  # type: ignore[union-attr]
            UndoJournal.kind.in_((_CREATED_KIND, _CHANGED_KIND, _CREATED_MANY_KIND, _PATCH_KIND)),  # type: ignore[attr-defined]
        )
        .order_by(
            ToolInvocation.created_at,  # type: ignore[arg-type]
            literal_column("toolinvocation.rowid"),
        )
    )
    created: dict[str, list[str]] = {sid: [] for sid in sessions}
    changed: dict[str, list[str]] = {sid: [] for sid in sessions}
    for sid, kind, pre_inline in rows:
        workspace = (sessions[sid].workspace_path or "") if sid in sessions else ""
        journal = UndoJournal(action_id="", kind=kind or "", pre_inline=pre_inline)
        made, edited = created.setdefault(sid, []), changed.setdefault(sid, [])
        if kind == _CREATED_MANY_KIND:
            for p in _envelope_paths(journal):
                rp = _rel(p, workspace)
                if rp and rp not in made:
                    made.append(rp)
            continue
        if kind == _PATCH_KIND:
            patch_made, patch_edited = _patch_paths(journal)
            for p in patch_made:
                rp = _rel(p, workspace)
                if rp and rp not in made:
                    made.append(rp)
            for p in patch_edited:
                rp = _rel(p, workspace)
                if rp and rp not in edited:
                    edited.append(rp)
            continue
        path = _rel(_envelope_path(journal), workspace)
        if not path:
            continue
        if kind == _CREATED_KIND and path not in made:
            made.append(path)
        elif kind == _CHANGED_KIND and path not in edited:
            edited.append(path)
    for sid, row in sessions.items():
        workspace = row.workspace_path or ""
        if not workspace:
            continue
        made = created.get(sid, [])
        edited = [p for p in changed.get(sid, []) if p not in made]
        try:
            out[sid] = [str((Path(workspace) / p).resolve()) for p in (made + edited)[:_LIST_CAP]]
        except (OSError, ValueError):  # a path the OS refuses costs that card its files
            out[sid] = []
    return out


def _read_route_events(db, session_ids: list[str]) -> list[tuple[str, str | None, str]]:
    """The newest ``_ROUTE_ROWS`` failover/downgrade events of these sessions,
    as ``(type, session_id, payload_json)``, newest first — what
    :func:`_route_note` reads. One bounded statement."""
    return [
        (str(t), s, str(p or "{}"))
        for t, s, p in db.exec(
            select(EventRecord.type, EventRecord.session_id, EventRecord.payload_json)
            .where(
                EventRecord.session_id.in_(session_ids),  # type: ignore[attr-defined, union-attr]
                EventRecord.type.in_(_ROUTE_EVENT_TYPES),  # type: ignore[attr-defined]
            )
            .order_by(EventRecord.created_at.desc())  # type: ignore[attr-defined]
            .limit(_ROUTE_ROWS)
        )
    ]


def route_note_for(db, session_id: str, name: str) -> str:
    """:func:`_route_note` for ONE run (v1.351.0, G18): the receipt of a
    delegated or scheduled run says when its model failed over, in the same
    words the mission screen uses. ``""`` when nothing moved. BLOCKING."""
    names = {session_id: name or "The agent"}
    return _route_note(_read_route_events(db, [session_id]), names, scope="run")


def _route_note(
    route_events: list[tuple[str, str | None, str]],
    names: dict[str, str],
    scope: str = "mission",
) -> str:
    """ONE plain sentence when a failover or a downgrade touched this mission,
    else ``""`` (v1.309.0, mission-no-route-receipt). ``route_events`` are
    ``(type, session_id, payload_json)``, newest first. The newest change is
    named; more than one is counted. Provider names and the router's own
    DERIVED reason (``failure_reason``: "unreachable", "http 500", …) only —
    never an error blob. ``scope`` is the word the count sentence uses
    ("mission", or "run" for one session's receipt — v1.351.0)."""
    notes: list[str] = []
    for etype, sid, raw in route_events:
        try:
            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        who = names.get(sid or "", "A teammate")
        why = _short(data.get("reason") or "", 80)
        if etype == EventType.PROVIDER_FAILOVER:
            src = _short(data.get("from") or "its model", 40)
            dst = _short(data.get("to") or "another model", 40)
            text = f"{who}'s model {src} failed" + (f" ({why})" if why else "")
            notes.append(f"{text}; {dst} answered instead.")
        elif etype == EventType.PROVIDER_DOWNGRADED:
            used = str(data.get("used") or "")
            if used == "mock":
                # v1.329.0 (calm chat K4): two plain sentences, the words the
                # mission screen's own line uses. v1.357.0 (G76): the demo's
                # one name (dashboard lib/demoWords DEMO_RUNNING).
                notes.append(f"{who} ran on the demo model. No AI model ran.")
            else:
                # A refusal (``used: "none"``) carries ``label`` since
                # v1.329.0 (calm chat J1): the name the user gave a fleet
                # endpoint. It wins over ``requested`` (the raw
                # ``fleet-<id>``, kept for the logs); an older event without
                # it still names the requested provider.
                wanted = _short(
                    data.get("label") or data.get("requested") or "the chosen model", 40
                )
                notes.append(f"{who} could not use {wanted}" + (f" ({why})." if why else "."))
    if not notes:
        return ""
    note = notes[0]
    if len(notes) > 1:
        note = f"{note} There were {len(notes)} route changes in this {scope}."
    return " ".join(note.split())


def _read_tool_rows(
    db, session_ids: list[str], limit: int = _SCAN_ROWS
) -> tuple[list[Any], dict[str, str]]:
    """The newest ``limit`` tool calls of these sessions (oldest first, as
    explicit-column tuples) and WHO REFUSED each refused call
    (``invocation_id`` → the ``tool.denied`` event's ``kind``). Two bounded
    statements — lifted out of :func:`mission_view` (v1.351.0, G18) so one
    run's receipt reads its actions the way the mission screen does."""
    # EXPLICIT COLUMNS (v1.309.0): the log needs who/what/ok/when and the
    # redacted args — never ``output``, which is up to 4,000 chars a row
    # and was read 240 rows at a time, every 2 s, to be thrown away.
    invocations = list(
        db.exec(
            select(
                ToolInvocation.id,
                ToolInvocation.session_id,
                ToolInvocation.tool,
                ToolInvocation.args_json,
                ToolInvocation.ok,
                ToolInvocation.verdict,
                ToolInvocation.undo_of,
                ToolInvocation.created_at,
            )
            .where(ToolInvocation.session_id.in_(session_ids))  # type: ignore[attr-defined]
            .order_by(
                ToolInvocation.created_at.desc(),  # type: ignore[attr-defined]
                literal_column("toolinvocation.rowid").desc(),
            )
            .limit(limit)
        )
    )
    invocations.reverse()
    # WHO REFUSED each refused call (v1.309.0 review): the registry's
    # ``tool.denied`` event names it (``kind``) and points at its ledger
    # row (``invocation_id``). One bounded statement for the whole team,
    # explicit column — a refusal is never more frequent than the calls
    # it refuses, so the same window covers the invocations above.
    denied_kind: dict[str, str] = {}
    for raw in db.exec(
        select(EventRecord.payload_json)
        .where(
            EventRecord.session_id.in_(session_ids),  # type: ignore[attr-defined, union-attr]
            EventRecord.type == EventType.TOOL_DENIED,
        )
        .order_by(EventRecord.created_at.desc())  # type: ignore[attr-defined]
        .limit(limit)
    ):
        try:
            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and data.get("invocation_id"):
            denied_kind[str(data["invocation_id"])] = str(data.get("kind") or "")
    return invocations, denied_kind


def tool_activity(
    invocations: list[Any], denied_kind: dict[str, str], names: dict[str, str]
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """The plain-words log lines for tool calls read by :func:`_read_tool_rows`
    — ``(lines oldest first, last line per session)``. Pure. Bookkeeping
    tools (``_QUIET_TOOLS``) and undo rows are skipped; a refused call is
    worded by WHO refused it (never "could not" for an ask the user did not
    answer). Each line is ``{at, who, session_id, text, tone}``."""
    last_line: dict[str, str] = {}
    lines: list[dict[str, Any]] = []
    for inv_id, inv_session, inv_tool, inv_args, inv_ok, inv_verdict, inv_undo, inv_at in invocations:
        tool = inv_tool or ""
        if inv_undo or tool in _QUIET_TOOLS:
            continue
        who = names.get(inv_session, "Agent")
        verdict = str(getattr(inv_verdict, "value", inv_verdict) or "").lower()
        kind = denied_kind.get(str(inv_id or "")) if verdict == "ask" and not inv_ok else None
        if kind in _ASK_DENIAL_KINDS:
            # A DENIED ASK IS NOT A FAILURE (v1.309.0, contract 5): the call
            # needed the user's OK and did not get it (nobody could ask, the
            # user said no, or the pause timed out). "Builder could not write
            # report.md" read as the agent failing at the work; it was
            # waiting on a person.
            # v1.359.0 review (G19 remainder): the approval card's words for
            # a tool it words, else the log's own (``do_words``) — this line
            # read "needed your OK to use read file" beside "kept failing to
            # read a file" in the same log.
            text, tone = f"needed your OK to {do_words(tool)}", "ask"
        elif kind is not None:
            # …and a refusal NOBODY was asked about is never worded as one
            # (v1.309.0 review, honest copy): the breaker, the roster gate
            # and low trust share the ``ask`` verdict but asked no one.
            words = _REFUSAL_WORDS.get(kind, _REFUSAL_DEFAULT)
            # v1.359.0 (G19): what the call set out to do, in the log's own
            # words; a connected app's tool by its catalog name.
            text, tone = words.format(do=do_words(tool)), "warn"
        else:
            # No ``tool.denied`` event = not a refusal: an ``ask`` call the
            # user APPROVED whose tool then failed reads as the failure it is
            # (as does a refusal whose event was pruned — never "needed your
            # OK" on a guess).
            try:
                args = json.loads(inv_args or "{}")
            except (TypeError, ValueError):
                args = {}
            text = tool_line(tool, args if isinstance(args, dict) else {}, bool(inv_ok))
            tone = "ok" if inv_ok else "warn"
        last_line[inv_session] = text
        lines.append({
            "at": _iso(inv_at), "who": who, "session_id": inv_session,
            "text": f"{who} {text}", "tone": tone,
        })
    return lines, last_line


def activity_lines(
    db, session_ids: list[str], names: dict[str, str], newest: int | None = None
) -> list[dict[str, Any]]:
    """The plain-words action log of these sessions' tool calls (v1.351.0,
    G18): the mission screen's words for one run's receipt. Oldest first;
    ``newest`` keeps only that many of the most recent lines. BLOCKING."""
    invocations, denied_kind = _read_tool_rows(db, list(session_ids))
    lines, _last = tool_activity(invocations, denied_kind, names)
    if newest is not None:
        lines = lines[-newest:] if newest > 0 else []
    return lines


def _handoff_key(data: dict[str, Any]) -> str:
    """A per-handoff id when the delegation event carries one (Track A may add
    ``handoff_id``; a tool call id is the same idea), else ``""``."""
    for key in ("handoff_id", "call_id", "tool_call_id"):
        value = data.get(key)
        if value:
            return str(value)
    return ""


#: The inbound kinds that END an accepted remote job (v1.420.0, C6.3): its
#: report. ``progress`` and ``question`` are lines on the way.
_REPORT_KINDS = ("done", "message")


def _remote_reports(
    engine: Any, waiting: dict[str, dict[str, Any]], now: Any = None
) -> list[dict[str, Any]]:
    """Settle each ACCEPTED remote job (``waiting``: room id → its card slot)
    whose report has come home (v1.420.0, C6.3, G62): the NEWEST inbound
    ``done`` / ``message`` line that remote posted into the job's room ends the
    card ``done`` with that text (plain, for a person: a room line is never
    fenced). Mutates the slots; returns ``[{agent, at}]`` for the activity
    log. BLOCKING (one bounded read).

    v1.510.0 (second review F3): with ``now`` (``task_door.now_for``), a job
    whose wait passed ``threads.REMOTE_REPORT_LIMIT_S`` with no report is
    marked ``silent`` (the slot's ``silent_at``): the card says it has not
    reported back, never "will report back" for ever. The wait starts at the
    room's own pending line (else the moment it was accepted)."""
    from .threads import AgentThreadRecord, REMOTE_REPORT_LIMIT_S, _overdue, remote_wait

    out: list[dict[str, Any]] = []
    with session_scope(engine) as db:
        for room_id, slot in list(waiting.items())[:50]:
            rec = db.get(AgentThreadRecord, room_id)
            if rec is None:
                continue
            try:
                msgs = json.loads(rec.messages_json or "[]")
            except (TypeError, ValueError):
                continue
            who = str(slot.get("agent") or "")
            report = None
            for m in reversed(msgs if isinstance(msgs, list) else []):
                if (
                    isinstance(m, dict)
                    and m.get("inbound")
                    and str(m.get("who") or "") == who
                    and str(m.get("kind") or "message") in _REPORT_KINDS
                ):
                    report = m
                    break
            if report is None:
                if now is not None and slot.get("reply_back"):
                    from datetime import timedelta

                    from .task_door import parse_at

                    state, start = remote_wait(msgs, who)
                    when = None
                    if state == "ended":
                        when = parse_at((start or {}).get("at"))
                    elif state != "reported":
                        start = start if state == "waiting" else slot.get("accepted_at")
                        if _overdue(start, now, REMOTE_REPORT_LIMIT_S):
                            when = parse_at(start) + timedelta(seconds=REMOTE_REPORT_LIMIT_S)
                    if when is not None:
                        slot["silent"] = True
                        # the event rows' naive UTC spelling, like the log's
                        slot["silent_at"] = when.replace(tzinfo=None).isoformat()
                continue
            at = str(report.get("at") or "")
            if at.endswith("+00:00"):  # the event rows' naive UTC spelling
                at = at[: -len("+00:00")]
            # v1.514.0 (second review F4): the member ends from how the run
            # REALLY ended on that computer (the line's ``outcome``), never
            # from its kind: done only for "done"; a report with no outcome
            # (an older Iron Jarvis) is done, as before.
            outcome = str(report.get("outcome") or "")
            status, label = _REPORT_STATUS.get(outcome, ("done", ""))
            slot["status"] = status
            if label:
                slot["outcome_label"] = label
            slot["result"] = _short(display_unfenced(report.get("content") or ""), _RESULT_CHARS)
            slot["finished_at"] = at or None
            out.append({"agent": who, "at": at or None, "status": status, "label": label})
    return out


#: A report's ``outcome`` -> ``(the member's state, its bar label)``: states
#: the card already draws (``dashboard/lib/mission.ts`` MemberStatus). A run
#: that finished short ("Part failed", "Did nothing", "Needs you") needs the
#: user's look: "needs you", with the outcome's own badge word as its label
#: (``outcome.WORD_*``, the words every status badge says).
_REPORT_STATUS = {
    "done": ("done", ""),
    "failed": ("failed", ""),
    "stopped": ("cancelled", ""),
    "part_failed": ("waiting_you", WORD_PART_FAILED),
    "needs_you": ("waiting_you", WORD_NEEDS_YOU),
    "did_nothing": ("waiting_you", WORD_DID_NOTHING),
}


def mission_view(platform: Any, session_id: str) -> dict[str, Any] | None:
    """The whole mission under coordinator ``session_id``, or None when the
    session does not exist. BLOCKING."""
    engine = platform.engine
    approvals = getattr(platform, "approvals", None)

    def _waiting(sid: str) -> dict | None:
        pending = getattr(approvals, "pending_for", None)
        if pending is None:
            return None
        try:
            rows = list(pending(sid) or [])
        except Exception:  # noqa: BLE001
            return None
        if not rows:
            return None
        first = rows[0]
        out = {"approval_id": first.get("approval_id") or first.get("id"), "tool": first.get("tool")}
        # v1.352.0 (G25): can the action be undone — the verdict every ask
        # card shows (``tools/reversible``), so the mission's card says it too.
        # Left out for a read-only tool / an unknown name. In-memory read.
        try:
            from ..tools.reversible import reversible_flag

            registry = getattr(platform, "registry", None)
            rev = reversible_flag(registry.get(str(first.get("tool") or ""))) if registry is not None else None
        except Exception:  # noqa: BLE001 — wording only
            rev = None
        if rev is not None:
            out["reversible"] = rev
        # v1.356.0 (G79): a priced ask's cost sentence — the words the
        # mission's own card shows before Allow (never the arguments).
        cost = first.get("cost_note")
        if isinstance(cost, str) and cost.strip():
            out["cost_note"] = cost
        # Readiness 0j.5 item 13: who asks and why (the card's own words),
        # only when the ask carries them — never the arguments.
        try:
            from ..core.approvals import _ASKERS, _why_sentence

            why = _why_sentence(first.get("why"))
            if why:
                out["why"] = why
            if first.get("asker") in _ASKERS:
                out["asker"] = first["asker"]
        except Exception:  # noqa: BLE001 — wording only
            pass
        return out

    with session_scope(engine) as db:
        root = db.get(Session, session_id)
        if root is None:
            return None
        root = Session(**root.model_dump())
        members, runs_by = _walk(db, session_id)
        team_ids = [session_id, *[m.id for m in members]]
        events = list(
            db.exec(
                select(EventRecord)
                .where(
                    EventRecord.session_id.in_(team_ids),  # type: ignore[attr-defined, union-attr]
                    EventRecord.type.in_(_EVENT_TYPES),  # type: ignore[attr-defined]
                )
                # Ties on created_at break on rowid (insertion order): a
                # remote's started + completed events land in one 15.6 ms
                # Windows tick, and read completion-first they made TWO
                # cards (v1.317.0; the v1.286.0 same-tick rule).
                .order_by(
                    EventRecord.created_at.desc(),  # type: ignore[attr-defined]
                    literal_column("eventrecord.rowid").desc(),
                )
                .limit(_SCAN_ROWS)
            )
        )
        events.reverse()
        # The team's tool calls + who refused each refused one, and the route
        # changes — the same bounded reads the receipt of one run uses
        # (v1.351.0: lifted into ``_read_tool_rows`` / ``_read_route_events``),
        # still inside this ONE transaction.
        invocations, denied_kind = _read_tool_rows(db, team_ids)
        route_events = _read_route_events(db, team_ids)
        try:
            team_docs = _team_documents(db, {root.id: root, **{m.id: m for m in members}})
        except Exception:  # noqa: BLE001 — files are a bonus on a card
            team_docs = {}
        try:
            next_id = continued_as(db, session_id, root.created_at)
        except Exception:  # noqa: BLE001 — a missing link is "not continued"
            next_id = None

    from .roster import session_roster_name

    names: dict[str, str] = {session_id: COORDINATOR}
    roster_names: dict[str, str] = {}
    for m in members:
        rn = session_roster_name(m) or "builder"
        roster_names[m.id] = rn
        names[m.id] = display_name(rn)

    # The task each member was HANDED (the delegation event), else its row.
    # REMOTE teammates open no session; they are known only from their
    # delegation events, and since v1.309.0 (remote-teammates-invisible) each
    # HANDOFF is its own card: two jobs given to one remote are two cards,
    # each with its own task and outcome. A per-handoff key is used when the
    # event carries one; otherwise a completion settles the OLDEST open
    # handoff to that agent (the events are read oldest first).
    handed: dict[str, str] = {}
    # v1.395.0 review: why the team router gave a member its piece (the
    # delegation event carries it when the planner asked for a ROLE).
    why: dict[str, str] = {}
    remote_members: list[dict[str, Any]] = []
    open_remote: dict[str, list[dict[str, Any]]] = {}
    for ev in events:
        if ev.type not in (EventType.DELEGATION_STARTED, EventType.DELEGATION_COMPLETED):
            continue
        data = _payload(ev)
        child = str(data.get("child_session_id") or "")
        agent = str(data.get("agent") or "")
        if ev.type == EventType.DELEGATION_STARTED and child:
            handed.setdefault(child, str(data.get("task") or ""))
            if data.get("reason"):
                why.setdefault(child, _short(data.get("reason") or "", 300))
        if not (agent.lower().startswith("remote:") and not child):
            continue
        key = _handoff_key(data)
        queue = open_remote.setdefault(key or agent, [])
        if ev.type == EventType.DELEGATION_STARTED:
            slot = {
                "agent": agent, "task": str(data.get("task") or ""), "status": "working",
                "started_at": _iso(ev.created_at), "finished_at": None,
            }
            remote_members.append(slot)
            queue.append(slot)
            continue
        if queue:
            slot = queue.pop(0)
        else:  # a completion whose start fell out of the scan window
            slot = {"agent": agent, "task": "", "started_at": None}
            remote_members.append(slot)
        slot["result"] = _short(display_unfenced(data.get("result") or ""), _RESULT_CHARS)
        if data.get("ok") and data.get("accepted"):
            # v1.420.0 (C6.3, G62): the remote TOOK the job and reports back
            # later through its inbound door — waiting, not done. Its report
            # (below) ends it.
            slot["status"] = "waiting_remote"
            slot["conversation_id"] = str(data.get("conversation_id") or "")
            slot["reply_back"] = bool(data.get("reply_back"))
            slot["finished_at"] = None
            # v1.510.0 (F3): when it was accepted, should the room's own
            # pending line be missing (the wait's limit counts from it).
            slot["accepted_at"] = _iso(ev.created_at)
            continue
        slot["status"] = "done" if data.get("ok") else "failed"
        slot["finished_at"] = _iso(ev.created_at)

    # v1.420.0 (C6.3, G62): an ACCEPTED job's report arrives later, as an
    # inbound line in the room it was handed over in. Read here (one bounded
    # read) — the newest ``done`` or ``message`` line from that remote ends the
    # card with the report's text; ``progress`` / ``question`` keep it waiting.
    reported: list[dict[str, Any]] = []
    waiting_rooms = {
        str(s.get("conversation_id") or ""): s
        for s in remote_members
        if s.get("status") == "waiting_remote" and s.get("conversation_id")
    }
    if waiting_rooms:
        try:
            from .task_door import now_for

            reported = _remote_reports(engine, waiting_rooms, now_for(platform))
        except Exception:  # noqa: BLE001 — an unread room keeps the card waiting
            reported = []
    # v1.510.0 (second review F3): a job that has not reported back within
    # ``threads.REMOTE_REPORT_LIMIT_S`` needs the user (ask again, or Check
    # that computer): "needs you" (``waiting_you``, a state the card draws)
    # with the same words the chat gets, never "will report back" for ever.
    silent: list[dict[str, Any]] = []
    for slot in waiting_rooms.values():
        if not slot.get("silent") or slot.get("status") != "waiting_remote":
            continue
        from .threads import _remote_name, not_reported_words

        name = _remote_name(str(slot.get("agent") or ""))
        try:
            from ..peers.store import is_paired_remote

            paired = is_paired_remote(platform, name)
        except Exception:  # noqa: BLE001 — wording only
            paired = False
        slot["status"] = "waiting_you"
        slot["result"] = not_reported_words(name, paired=paired)
        silent.append(slot)

    lines, last_line = tool_activity(invocations, denied_kind, names)
    for ev in events:
        data = _payload(ev)
        who = names.get(ev.session_id or "", "Agent")
        text = ""
        tone = "info"
        if ev.type == EventType.DELEGATION_STARTED:
            agent = display_name(str(data.get("agent") or ""))
            # "gave X a task: …" reads right whatever the task's first word is
            # ("asked X to Industry research…" did not).
            text = f"{who} gave {agent} a task: {_short(data.get('task') or 'help', 120)}"
        elif ev.type == EventType.DELEGATION_COMPLETED:
            agent = display_name(str(data.get("agent") or ""))
            if data.get("ok") and data.get("accepted"):
                # v1.420.0 (C6.3, G62): taken, not finished.
                text = (
                    f"{agent} accepted the task and will report back"
                    if data.get("reply_back")
                    else f"{agent} accepted the task, but its answer cannot come back here"
                )
            elif data.get("ok"):
                text, tone = f"{agent} finished and reported back to {who}", "ok"
            else:
                reason = display_unfenced(data.get("result") or "") or "no reason given"
                text, tone = f"{agent} could not finish: {_short(reason, 140)}", "warn"
        elif ev.type == EventType.PLAN_CREATED:
            steps = data.get("steps")
            n = len(steps) if isinstance(steps, list) else 0
            text = f"{who} broke the work into {n} step{'s' if n != 1 else ''}"
        elif ev.type == EventType.PLAN_STEP_STARTED:
            text = f"{who} is on step {int(data.get('index') or 0) + 1}: {_short(data.get('goal') or '', 100)}"
        elif ev.type == EventType.APPROVAL_REQUESTED:
            tool = str(data.get("tool") or "a tool")
            from .runtime import PLAN_APPROVAL_TOOL  # lazy: the runtime is heavy

            if tool == PLAN_APPROVAL_TOOL:
                # v1.350.0: the plan approval is not a tool to "use".
                text, tone = f"{who} is waiting for you to approve the plan", "ask"
            else:
                # v1.359.0 review: the same words as the refusal line above.
                text, tone = f"{who} is waiting for your OK to {do_words(tool)}", "ask"
        elif ev.type == EventType.APPROVAL_RESOLVED:
            decision = str(data.get("decision") or "")
            if decision == "deny":
                text, tone = f"You declined {who}'s request", "warn"
            elif decision == "timeout":
                text, tone = f"{who}'s request went unanswered", "warn"
            else:
                text = f"You approved {who}'s request"
        elif ev.type == EventType.SESSION_COMPLETED and ev.session_id == session_id:
            status = str(data.get("status") or "")
            if status == "completed":
                text, tone = f"{COORDINATOR} finished the objective", "ok"
            elif status == "cancelled":
                text, tone = "The objective was stopped", "warn"
            else:
                text, tone = f"{COORDINATOR} could not finish the objective", "warn"
        if text:
            lines.append({
                "at": _iso(ev.created_at), "who": who, "session_id": ev.session_id,
                "text": text, "tone": tone,
            })
    for rep in reported:
        agent = display_name(str(rep.get("agent") or ""))
        # v1.514.0 (F4): the line says how it ended when it was not done.
        st = rep.get("status") or "done"
        if st == "failed":
            text, tone = f"{agent} reported back: it could not finish", "warn"
        elif st == "cancelled":
            text, tone = f"{agent} reported back: it was stopped", "warn"
        elif st == "waiting_you":
            text, tone = f"{agent} reported back: {str(rep.get('label') or '').lower()}", "ask"
        else:
            text, tone = f"{agent} reported back to {COORDINATOR}", "ok"
        lines.append({
            "at": rep.get("at"), "who": agent, "session_id": None, "text": text, "tone": tone,
        })
    for slot in silent:
        agent = display_name(str(slot.get("agent") or ""))
        lines.append({
            "at": slot.get("silent_at"), "who": agent, "session_id": None,
            "text": f"{agent} has not reported back", "tone": "ask",
        })
    lines.sort(key=lambda r: r.get("at") or "")
    lines = lines[-_ACTIVITY_MAX:]

    out_members: list[dict[str, Any]] = []
    documents: list[str] = []
    for m in members:
        runs = runs_by.get(m.id, [])
        waiting = _waiting(m.id)
        status = _status(m, runs, waiting is not None)
        steps = sum(int(r.steps or 0) for r in runs)
        plan = _plan_counts(events, m.id)
        files = list(team_docs.get(m.id) or [])
        for f in files:
            if f not in documents:
                documents.append(f)
        rn = roster_names.get(m.id, "builder")
        out_members.append({
            "session_id": m.id,
            "agent": rn,
            "name": names.get(m.id, "Agent"),
            "kind": member_kind(rn),
            "task": _short(handed.get(m.id) or m.task, _TASK_CHARS),
            "status": status,
            "progress": progress_for(status, steps, plan),
            "activity": last_line.get(m.id, ""),
            "waiting_on": waiting,
            "steps": steps,
            "result": _short(m.summary, _RESULT_CHARS) if status in ("done", "failed", "cancelled") else "",
            "files": files[:20],
            # WHICH MODEL DID THIS PART (v1.309.0, mission-no-model-disclosure):
            # the member's own row, as the coordinator's block already says.
            "provider": m.provider,
            "model": m.model,
            "started_at": _iso(m.created_at),
            "finished_at": _iso(m.finished_at),
            # v1.395.0 review: the team router's one sentence of why this
            # member took the piece ("" when the planner named it).
            "reason": why.get(m.id, ""),
        })
    from .threads import NOT_REPORTED_LABEL

    for rec in remote_members:
        st = rec["status"]
        out_members.append({
            "session_id": None,
            "agent": rec["agent"],
            "name": display_name(rec["agent"]),
            "kind": "remote",
            "task": _short(rec.get("task") or "", _TASK_CHARS),
            "status": st,
            "progress": (
                # v1.510.0 (F3): its own label, never "Waiting for your OK".
                {"pct": None, "label": NOT_REPORTED_LABEL, "basis": "remote_silent"}
                if rec.get("silent") and st == "waiting_you"
                # v1.514.0 (F4): a report that finished short says how.
                else {"pct": None, "label": rec["outcome_label"], "basis": "remote_outcome"}
                if rec.get("outcome_label") and st == "waiting_you"
                else progress_for(st, 0, (0, 0, ""))
            ),
            "activity": "",
            "waiting_on": None,
            "steps": 0,
            "result": rec.get("result", ""),
            "files": [],
            # A remote teammate runs on ITS machine's model — this app cannot
            # name it, so it says nothing rather than guess.
            "provider": None,
            "model": None,
            "started_at": rec.get("started_at"),
            "finished_at": rec.get("finished_at"),
            # v1.420.0 (C6.3): an ACCEPTED job's room, and whether its report
            # can come back at all (additive; only on such a card).
            **(
                {"conversation_id": rec.get("conversation_id") or "",
                 "reply_back": bool(rec.get("reply_back"))}
                if "reply_back" in rec
                else {}
            ),
        })

    root_runs = runs_by.get(session_id, [])
    root_waiting = _waiting(session_id)
    root_status = _status(root, root_runs, root_waiting is not None)
    for f in team_docs.get(session_id) or []:
        if str(f) not in documents:
            documents.insert(0, str(f))

    worklist = None
    store = getattr(platform, "worklist", None)
    if store is not None:
        try:
            summary = store.summary(store.root_session_for(session_id))
            if int(summary.get("total") or 0) > 0:
                worklist = summary
        except Exception:  # noqa: BLE001
            worklist = None

    finished = sum(1 for m in out_members if m["status"] == "done")
    deliverable_text = (
        root.summary
        if root.status
        in (SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED)
        else ""
    )
    deliverable_docs = documents[:30]
    deliverable_verification: dict[str, Any] | None = None
    if (
        deliverable_docs
        and root.status
        in (SessionStatus.COMPLETED, SessionStatus.FAILED, SessionStatus.CANCELLED)
    ):
        try:
            from ..deliverables.check import verify_files_summary

            root_ws = Path(root.workspace_path) if str(root.workspace_path or "").strip() else None
            ver = verify_files_summary(deliverable_docs, root=root_ws, strict_missing=False)
            if ver["checked"] > 0:
                deliverable_verification = ver
                if not ver["ok"] and ver["note"]:
                    marker = "_Deliverables check (Iron Jarvis looked on disk, not at the plan):_"
                    if marker not in str(deliverable_text or ""):
                        deliverable_text = f"{deliverable_text or ''}{ver['note']}"
        except Exception:  # noqa: BLE001 — verification never breaks mission_view
            deliverable_verification = None

    deliverable_payload: dict[str, Any] = {
        # The coordinator's own answer, once it HAS one. A running
        # session's summary is only the create-time folder note, if any.
        "text": deliverable_text,
        "documents": deliverable_docs,
        "worklist": worklist,
    }
    if deliverable_verification is not None:
        deliverable_payload["verification"] = deliverable_verification

    return {
        "found": True,
        "session": {
            "id": root.id,
            "task": root.task,
            # The user's own words (v1.309.0): a continuation's ``task`` is
            # the model-facing recap, which stays untouched above.
            "objective": display_objective(root),
            "status": root.status.value,
            "outcome": getattr(root, "outcome", None) or None,
            # The intelligence plan, release 4: plan steps that were done but
            # could not be checked (None for none), so the headline is never
            # a plain "Done" over them.
            "unchecked_steps": int(getattr(root, "unchecked_steps", None) or 0) or None,
            "agent_type": root.agent_type.value,
            "project_id": root.project_id,
            "provider": root.provider,
            "model": root.model,
            # A RESTART CUT IT OFF (v1.309.0): the boot reconcile's tag, so
            # the screen can offer Continue instead of a bare "failed".
            "interrupted": getattr(root, "interrupted_at", None) is not None,
            # …and once continued, where the work went on (the newest
            # continuation), so the old screen links forward, not back.
            "continued_as": next_id,
            "route_note": _route_note(route_events, names),
            # Leap 08-d: the goal whose try this objective is ("" for one the
            # user started), so the screen offers the goal's doors (its card
            # on the Goals page), never Continue / Run it again / Retry,
            # which would start work outside the goal's budget and list.
            "goal_id": _goal_of(root),
            "created_at": _iso(root.created_at),
            "finished_at": _iso(root.finished_at),
        },
        "coordinator": {
            "name": COORDINATOR,
            "status": root_status,
            "waiting_on": root_waiting,
            "steps": sum(int(r.steps or 0) for r in root_runs),
        },
        "members": out_members,
        "progress": {"done": finished, "total": len(out_members)},
        "activity": lines,
        "deliverable": deliverable_payload,
    }


def verify_mission_deliverables(
    engine: Any,
    session_id: str,
    *,
    extra_paths: Any = (),
    deadline_s: float = 15.0,
) -> dict[str, Any]:
    """Verify every file produced by a mission coordinator and all its team
    members on disk using ``deliverables/check.py``.

    BLOCKING (SQLite read + disk checks): callers on the event loop hop via
    ``asyncio.to_thread``. Zero disk overhead when the mission produced no
    files. Never raises.
    """
    from ..deliverables.check import verify_files_summary

    empty = {
        "checked": 0,
        "ok": True,
        "failed": [],
        "files": [],
        "outside_changes": [],
        "note": "",
    }
    try:
        root_ws: Path | None = None
        all_paths: list[str] = []
        with session_scope(engine) as db:
            root = db.get(Session, session_id)
            if root is not None:
                ws = str(root.workspace_path or "").strip()
                root_ws = Path(ws) if ws else None
                members, _runs = _walk(db, session_id)
                sessions_map = {root.id: root, **{m.id: m for m in members}}
                team_docs = _team_documents(db, sessions_map)
                for sid in (root.id, *(m.id for m in members)):
                    for f in team_docs.get(sid) or ():
                        if f not in all_paths:
                            all_paths.append(f)
        for ep in (extra_paths or ()):
            text = str(ep or "").strip()
            if text and text not in all_paths:
                all_paths.append(text)
        if not all_paths:
            return empty
        return verify_files_summary(
            all_paths,
            root=root_ws,
            deadline_s=deadline_s,
            strict_missing=False,
        )
    except Exception:  # noqa: BLE001 — verification never breaks a run
        return empty


def missions_waiting(platform: Any, db, root_ids: list[str]) -> set[str]:
    """The mission roots (of ``root_ids``) parked on an ask — their own, or
    any delegated member's (v1.309.0, mission-list-says-working-while-blocked,
    contract 6). The Recent list said "working" while the whole team sat on a
    question for the user.

    Bounded for a list: nothing at all is read when no ask is pending
    anywhere, and otherwise one statement per delegation DEPTH (``_MAX_DEPTH``)
    for every row together — never the full ``_walk`` per row. Asks are
    filed under the asking run's OWN session id (a member's under the
    child's), so each level's session ids are checked against the one
    in-memory approvals registry."""
    approvals = getattr(platform, "approvals", None)
    pending_for = getattr(approvals, "pending_for", None)
    if pending_for is None or not root_ids:
        return set()
    try:
        if int(approvals.pending_count()) == 0:
            return set()
    except Exception:  # noqa: BLE001 — no count = look anyway
        pass

    def _asks(sid: str) -> bool:
        try:
            return bool(pending_for(sid))
        except Exception:  # noqa: BLE001
            return False

    waiting = {rid for rid in root_ids if _asks(rid)}
    # session id -> its mission root, level by level down the run links.
    root_of: dict[str, str] = {rid: rid for rid in root_ids}
    frontier = list(
        db.exec(
            select(AgentRun.id, AgentRun.session_id).where(
                AgentRun.session_id.in_([r for r in root_ids if r not in waiting])  # type: ignore[attr-defined]
            )
        )
    )
    for _depth in range(_MAX_DEPTH):
        run_root = {run_id: root_of.get(sid, "") for run_id, sid in frontier}
        if not run_root:
            break
        children = list(
            db.exec(
                select(AgentRun.id, AgentRun.session_id, AgentRun.parent_id).where(
                    AgentRun.parent_id.in_(list(run_root))  # type: ignore[attr-defined, union-attr]
                )
            )
        )
        frontier = []
        for run_id, sid, parent in children:
            rid = run_root.get(parent or "", "")
            if not rid or rid in waiting or not sid:
                continue
            if sid not in root_of:  # a session with several runs is asked once
                root_of[sid] = rid
                if _asks(sid):
                    waiting.add(rid)
                    continue
            frontier.append((run_id, sid))
    return waiting
