"""Records changed from chat, each with a ledger row and an Undo (calm UI
redesign S5, AUDIT §6.3).

Settings are keys in the one schema; RECORDS are the user's own things —
schedules, saved workflows, notification channels, connected apps. Chat could
create a schedule or a workflow but not change or remove one, and it could not
touch a channel or an app at all. These tools close that gap the same way the
settings tools do (settings.tools):

* every tool is REVERSIBLE: ``capture_undo`` snapshots the record as it was
  into a ``record_restore`` journal row the registry writes for this very
  call, and ``POST /undo/{id}`` puts it back (``restore``) — a created record
  is removed, a changed one restored, a removed one recreated;
* the result carries a ``record_change`` the chat lanes turn into the reply's
  "Changed … [Undo]" card (``chat_turn.config_cards_from_result``), with a
  ``change_id`` minted at capture so the card can find its Undo
  (``GET /config/changes/{change_id}``);
* a credential is NEVER a tool argument: ``channel_connect`` and
  ``app_connect`` write the record with a reference to a vault name and hand
  back ``secret_requests`` the page renders as secure cards (the same door as
  ``config_secret``).

Every change that can widen what reaches the machine or start work unattended
is ASK tier (the ordinary approval card): updating or removing a schedule or a
workflow, scheduling a workflow, turning a channel's two-way listening on or
off, connecting a channel or an app. ``schedule_create`` and
``workflow_create`` keep their own (allow) tiers and only gain the Undo.

The rest of AUDIT §6.3, same shape: webhooks, sentinels, goals and reflex
rules (update / delete, ``reflex_create``) are ask tier; ``grant_revoke`` is
allow tier — taking back an "always allow" only narrows what runs unasked —
and its Undo puts the grant back. ``webhook_add`` / ``sentinel_add`` /
``goal_add`` keep their tiers and gain the Undo through
:func:`capture_create_undo`. v1.434.0 (chat-first plan, Wave 2 group E,
B1.3): asked for in chat ("make a schedule that runs every weekday at 8am",
"add a sentinel that watches irs.gov"), the four create tools are offered by
the STREAM lane and ASK FIRST there (:data:`ASK_FIRST_CREATE_TOOLS`, an
"ask" override), and "run the triage workflow now" offers ``workflow_run``.
A record whose id is minted BY the store
(a goal, a reflex rule) is captured "pending" and named after the write
(:func:`bind_created`) — the registry journals the descriptor only after a
successful execute, the same post-execute fill ``finalize_post_hash`` does.

``config_undo`` is "undo that" from chat: it reverses the newest change the
Settings ledger lists (or the one named) through THE code ``POST
/undo/{id}`` runs (``routes.undo.perform_undo``).

Snapshots and restores are BLOCKING (SQLite, config.toml, MCP spawns); the
tools run them through ``asyncio.to_thread``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
from contextvars import ContextVar
from functools import lru_cache
from typing import Any

from ..core.ids import new_id
from ..tools.base import Reversibility, SpendCheck, Tool, ToolContext, ToolResult
from . import setup_words as _SETUP_WORDS

log = logging.getLogger("ironjarvis.settings")

RECORD_RESTORE = "record_restore"

#: The record tools added here, with their default permission. Kept in one
#: table so the permission defaults, the low-trust deny set and the roster
#: pins can all read the same names.
RECORD_TOOL_TIERS: dict[str, str] = {
    "schedule_update": "ask",
    "schedule_delete": "ask",
    "workflow_update": "ask",
    "workflow_delete": "ask",
    "workflow_schedule": "ask",
    # The intelligence plan, release 11: a workflow's earlier versions, read
    # (allow) and put back (asks on the card, with an Undo).
    "workflow_versions": "allow",
    "workflow_put_back": "ask",
    "channel_toggle": "ask",
    "channel_connect": "ask",
    "app_connect": "ask",
    # AUDIT §6.3, the rest: each starts or reshapes unattended work (a
    # trigger, a watcher, a goal the autonomy loop reads, a signal→action
    # rule) — ask on the card, with an Undo.
    "webhook_update": "ask",
    "webhook_delete": "ask",
    "sentinel_update": "ask",
    "sentinel_delete": "ask",
    "goal_update": "ask",
    "goal_delete": "ask",
    "reflex_create": "ask",
    "reflex_update": "ask",
    "reflex_delete": "ask",
    # Taking back an "always allow" only narrows what runs without a card.
    "grant_revoke": "allow",
    # v1.435.0 (chat-first plan Wave 3 group G): projects and the user's own
    # agents (settings.records_projects) — each asks, each has an Undo.
    "project_create": "ask",
    "project_update": "ask",
    "project_archive": "ask",
    "project_focus": "ask",
    "agent_create": "ask",
    "agent_update": "ask",
    "agent_pause": "ask",
    "agent_delete": "ask",
    # v1.435.0 (chat-first plan Wave 3 group H, settings/records_apps): an
    # app's switch, disconnect and import; a destination's removal and
    # alerts. Each asks on the card, with an Undo.
    "app_switch": "ask",
    "app_disconnect": "ask",
    "app_import": "ask",
    "channel_remove": "ask",
    "channel_alerts": "ask",
    # v1.435.0 (Wave 3 group I, D3): Local only for THIS chat. Turning it on
    # only narrows (allow); turning it OFF asks every time through the tool's
    # own once-only check (settings.records_history.ChatLocalOnlyTool).
    "chat_local_only": "allow",
    # v1.438.0 (chat-first plan Wave 4 group C, settings/records_self): the
    # user's own preferences, lessons and personas — each asks on the card
    # (quoting the words) and has an Undo.
    "preference_edit": "ask",
    "preference_forget": "ask",
    "lesson_add": "ask",
    "persona_create": "ask",
    "persona_update": "ask",
    "persona_delete": "ask",
    # v1.438.0 (Wave 4 group A, settings/records_build): the night shift and a
    # folder's coding-session defaults and team. Writers ask, readers allow.
    "night_task_add": "ask",
    "night_task_list": "allow",
    "night_task_cancel": "ask",
    "night_task_move": "ask",
    "build_folder_show": "allow",
    "build_defaults_set": "ask",
    "build_defaults_clear": "ask",
    "build_team_set": "ask",
    "build_team_clear": "ask",
    # 22-a (R1.9): the check after each Build › Code reply (on or off for a
    # folder, with an Undo) and the newest check of a session (read only).
    "build_checks_set": "ask",
    "coding_reply_check": "allow",
    # 29-a (R3.9): a folder's sealed room for night tasks (the Tonight card's
    # answer: yes, no or forget; with an Undo).
    "night_room_set": "ask",
    # 29-b (R4.33): a coding session's own "Sealed room" switch (off asks on
    # its card in every posture; with an Undo).
    "coding_session_sealed": "ask",
    # 26-c (R3.11): a folder's "Queue issues labelled jarvis" switch (with an Undo).
    "night_issues_set": "ask",
    # Next leaps 46-b (R3.31): Start anyway / Wait for the reset on a night
    # task held for its account (with an Undo).
    "night_task_answer": "ask",
    # Next leaps 12-a (R2.5): coding work started from the phone. Allow: it
    # writes no task; it asks the sender on ONE card and only their Start
    # queues the work (``harness/phone_code``). Armed only in the phone's
    # own chat turn.
    "code_start": "allow",
    # Next leaps 12-b (R4.5): what the sender started from the phone today
    # (reads), and carrying one on in the same session (asks on ONE card;
    # only their Carry on queues it).
    "code_list": "allow",
    "code_carry_on": "allow",
    # Next leaps 23-c (R4.13): the council asked in chat. Ask: its card is the
    # start card, asked every time in every level (``records_build``).
    "council_start": "ask",
    # 26-a (R2.16): a pull request's review comments (read only) and "Stop
    # telling me about comments here" (with an Undo).
    "pr_comments_list": "allow",
    "pr_comments_quiet": "ask",
    # 24-a (R3.6): the board's Coding view in words (read only).
    "coding_board": "allow",
    # 29-e (R5.22): what a Build › Code session's tool reports about its own
    # protection (read only).
    "coding_tool_protection": "allow",
    # 25-c (R5.17, settings/records_merge): merge from chat. The preview reads;
    # the merge's card IS the preview, asked every time in every level, and
    # its Undo asks the same way (D-25.1).
    "night_land_preview": "allow",
    "night_land": "ask",
    "night_land_undo": "ask",
    # v1.438.0 (chat-first plan Wave 4 group B, settings/records_connections):
    # model servers, Iron-Proxy accounts and memory bases — each asks, each
    # has an Undo.
    "model_server_add": "ask",
    "model_server_default": "ask",
    "model_server_remove": "ask",
    "account_add": "ask",
    "memory_base_add": "ask",
    # v1.448.0 (Wave A item 4, settings/records_tools): a tool server (an MCP
    # server) and a web service (a REST hookup) from chat — each asks on the
    # card (the server's card once-only, showing what starts) and has an Undo.
    "mcp_server_add": "ask",
    "web_service_add": "ask",
    # v1.499.0 (vision plan leap 3 Phase 3, settings/records_clients): the
    # owner's clients from chat. Each writer asks on a card that names the
    # client and has an Undo; the reader (client_list) is allow and walled.
    "client_answer": "ask",
    "client_update": "ask",
    "client_preference_add": "ask",
    "client_preference_change": "ask",
    "client_preference_forget": "ask",
    # Next leaps 41-a (settings/records_peers): a switch of a paired computer
    # turned OFF from chat. Allow: it only narrows what another computer may
    # do here (like grant_revoke); its Undo is the user's press only (D-41.2).
    "peer_allow_off": "allow",
    # Next leaps 44-a (settings/records_app_tasks): "Stop requests from <app>"
    # from chat. Allow: it only narrows what another app may do here; its Undo
    # is the user's press only (D-44.2).
    "app_tasks_off": "allow",
    # Next leaps 35-a (settings/records_desktop): a program switched OFF from
    # chat. Allow: it only narrows what Jarvis reads; its Undo is a press.
    "desktop_program_off": "allow",
    # Next leaps 11-a (settings/records_phone): a paired phone switched OFF
    # from chat. Allow: it only narrows who may reach this PC (like
    # peer_allow_off); its Undo is a person's press on this PC only.
    "phone_switch_off": "allow",
    # 10-c (R4.35, comm/phone_send): a file sent to the phone. Allow so the
    # phone's own turn (which shows no card) can offer it there; on the PC
    # its own check cards EVERY call in every level, naming the file, its
    # size and the destination, and on the phone only the sender's Send sends.
    "phone_send": "allow",
    # Next leaps 15-b (settings/records_memory): That's wrong from chat — one
    # item the last reply was given from memory, fixed where it is kept. It
    # asks on the card (quoting the item and the owner's words) and has an Undo.
    "memory_fix": "ask",
}
#: The create tools that gained an Undo (their own tiers are unchanged).
#: Leap 08-a: ``goal_start`` (goals/tools.py, ask tier) makes a goal one of
#: the user's agents keeps at until it is done; its Undo removes the goal.
RECORD_CREATE_TOOLS = frozenset(
    {"schedule_create", "workflow_create", "webhook_add", "sentinel_add", "goal_add", "goal_start"}
)
#: Tools whose successful result carries a ``record_change`` (the record
#: tools plus the create tools that gained an Undo).
RECORD_CARD_TOOLS = frozenset({*RECORD_TOOL_TIERS, *RECORD_CREATE_TOOLS})

#: "undo that" from chat (:class:`ConfigUndoTool`): ask — an undo is a change.
#: Kept OUT of ``RECORD_TOOL_TIERS``: it carries no card and is not itself on
#: the configuration ledger.
CONFIG_UNDO_TIERS: dict[str, str] = {"config_undo": "ask"}

_CHANGE_ID: ContextVar[str] = ContextVar("ij_record_change_id", default="")
#: A create captured before its store minted the id (see :func:`bind_created`).
_PENDING: ContextVar[dict[str, Any] | None] = ContextVar("ij_record_pending", default=None)
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9 _.-]{0,79}$")
_CHANNEL_NAME = re.compile(r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")

#: v1.434.0 (chat-first plan, Wave 2 group E, B1.3): the RECURRING time
#: shapes people use for a schedule — "every weekday", "each morning",
#: "every 2 hours", "on Mondays" — beside the ones it always had.
_DAY_NAMES = r"monday|tuesday|wednesday|thursday|friday|saturday|sunday"
_RECURRING = (
    r"(?:every|each)\s+(?:other\s+)?(?:day|morning|afternoon|evening|night|week|weekday|weekend"
    r"|work\s*day|business\s+day|month|quarter|year|hour|minute|" + _DAY_NAMES + r")s?"
    r"|every\s+(?:\d+|two|three|four|five|six|ten|twelve|fifteen|thirty|few|couple\s+of)\s+"
    r"(?:minutes?|hours?|days?|weeks?|months?)"
    r"|on\s+(?:weekdays|weekends|" + r"|".join(f"{d}s" for d in _DAY_NAMES.split("|")) + r")"
    r"|nightly|weekly|daily"
)
#: "schedule a call with the client" is a meeting on a calendar, never one of
#: Iron Jarvis's schedules.
#: LINEAR on purpose (review): the determiner carries its OWN trailing space.
#: The first cut wrote ``\s+(?:a|…)?\s*``, two whitespace runs side by side,
#: and "schedule" followed by a pasted run of blank lines was QUADRATIC —
#: 5 s at 12,000 characters, on the event loop.
_NOT_OUR_SCHEDULE = (
    r"(?!\s+(?:(?:a|an|the|my|our|your|some)\s+)?(?:call|meeting|appointment|zoom|interview|visit"
    r"|demo|lunch|dinner|coffee|chat\s+with|session\s+with|review\s+with"
    # v1.455.0 (readiness Wave G, item 21): "Schedule time to review the
    # Smith return", "schedule an hour for the audit" — time on the person's
    # own calendar, never one of Iron Jarvis's schedules.
    r"|time|slots?|blocks?|hours?|half\s+an\s+hour|minutes|focus\s+time|\d{1,3}\s*(?:mins?|minutes?|hours?|hrs?))\b)"
)
_SCHEDULE_NOUN = re.compile(
    r"\b(?:schedules?" + _NOT_OUR_SCHEDULE + r"|scheduled|cron)\b", re.IGNORECASE
)
#: The word right before a match (read on a short slice: linear).
_WORD_BEFORE = re.compile(r"([\w'’-]+)\W*$")
#: v1.455.0 (readiness Wave G, item 21): the PERSON'S own schedule — "my
#: schedule is packed this week", "our schedule looks tight", "my schedule
#: for tomorrow", "fit it into my schedule". Read on short slices around the
#: word (linear). "Pause my schedule" / "delete my nightly schedule" stay
#: the app's: a verb acts on it, and nothing here reads a verb before it.
_PERSONS_ADJ = r"(?:(?:busy|packed|hectic|crazy|full|tight|own|whole|personal)\s+)?"
_PERSONS_BEFORE = re.compile(
    r"\b(?:my|our|his|her|their|your)\s+" + _PERSONS_ADJ + r"$",
    re.IGNORECASE,
)
_PERSONS_PREP_BEFORE = re.compile(
    r"\b(?:on|around|into|in|with|from|about|fit\w*|clear|check|look\s+at|see)\s+"
    r"(?:my|our|his|her|their|your)\s+" + _PERSONS_ADJ + r"$",
    re.IGNORECASE,
)
_PERSONS_AFTER = re.compile(
    r"^(?:['’]s\b|\s+(?:is|was|looks|seems|feels|gets|got|has\s+been|this\s+week|next\s+week|today|tomorrow"
    r"|tonight|for\s+(?:today|tomorrow|tonight|the\s+week|this|next|monday|tuesday|wednesday|thursday"
    r"|friday|saturday|sunday)))\b",
    re.IGNORECASE,
)
_BUSY_BEFORE = frozenset({"busy", "packed", "hectic", "crazy", "full", "tight", "overloaded", "jammed"})
#: Review (v1.455.0): a verb that only ACTS ON one of Iron Jarvis's schedules
#: right before "my … schedule" — "Pause my schedule today", "Turn off my
#: schedule this week", "Delete my schedule for tomorrow": the app's, whatever
#: day word follows (before the review those armed no schedule writer). A
#: calendar is cleared or checked, never paused or turned off.
_APP_VERB_BEFORE = re.compile(
    r"\b(?:pause|un-?pause|resume|turn\s+(?:off|on)|switch\s+(?:off|on)|disable|enable|stop|run|re-?run"
    r"|trigger|rename|edit|delete|remove)\s+(?:my|our|your|the)\s+" + _PERSONS_ADJ + r"(?:[\w'’-]+\s+){0,2}$",
    re.IGNORECASE,
)


def _persons_schedule(t: str, start: int, end: int) -> bool:
    """Is the "schedule" at ``t[start:end]`` the person's own calendar?"""
    before = t[max(0, start - 48):start]
    after = t[end:end + 40]
    if _APP_VERB_BEFORE.search(before):
        return False
    word = _WORD_BEFORE.search(t[max(0, start - 40):start])
    if word is not None and word.group(1).lower() in _BUSY_BEFORE:
        return True
    if _PERSONS_BEFORE.search(before) and _PERSONS_AFTER.search(after):
        return True
    return _PERSONS_PREP_BEFORE.search(before) is not None


def _schedule_noun_hit(t: str) -> bool:
    """A schedule NOUN that is Iron Jarvis's (v1.448.0, Wave A, A1). A
    "schedule" whose word before names someone else's — a CPA's ("depreciation
    schedules", "the payment schedule"), a person's ("my work schedule") — is
    not one (``setup_words.NOT_OUR_SCHEDULE_BEFORE``, the words
    ``daemon.change_claims`` reads for the same judgement); "scheduled" and
    "cron" count as before. "Remind me how depreciation schedules work for a
    vehicle" armed the schedule writers at v1.447.0."""
    for m in _SCHEDULE_NOUN.finditer(t):
        word = m.group(0).lower()
        if word.startswith("schedule") and not word.startswith("scheduled"):
            before = _WORD_BEFORE.search(t[max(0, m.start() - 40):m.start()])
            if before is not None and before.group(1).lower() in _SETUP_WORDS.NOT_OUR_SCHEDULE_BEFORE:
                continue
            if _persons_schedule(t, m.start(), m.end()):
                continue
        return True
    return False


_RECURRING_WORDS = re.compile(r"\b(?:" + _RECURRING + r")\b", re.IGNORECASE)
_WORKFLOW_WORDS = re.compile(r"\bworkflows?\b", re.IGNORECASE)
#: Release 11: a workflow as it was before ("put … back the way it was",
#: "back to its earlier version", "what did it look like before", "undo my
#: change to …" is the Undo's, never this).
_EARLIER_WORDS = re.compile(
    r"\bput\b[^.?!\n]{0,60}\bback\b"
    r"|\b(?:earlier|previous|older|last)\s+versions?\b"
    r"|\bthe\s+way\s+it\s+was\b"
    r"|\blook(?:ed|s)?\s+like\s+before\b"
    r"|\bwhat\s+(?:did|was)\b[^.?!\n]{0,60}\bbefore\b",
    re.IGNORECASE,
)
#: A notification channel — never the UPDATE channel ("switch updates to the
#: stable channel" armed the channel tools, v1.434.0 B1.1), a TV channel or
#: "cut me some slack".
_CHANNEL_WORDS = re.compile(
    r"\b(?:notification channels?|two.?way|telegram|discord"
    r"|(?:e-?mail|alert|notification|text|sms)\s+destinations?"
    r"|(?<!\bsome\s)slack(?!\s+(?:time|off|space|in\s+the\s+schedule)\b)"
    r"|(?<!\bupdate\s)(?<!\bupdates\s)(?<!\bstable\s)(?<!\bfresh\s)(?<!\brelease\s)(?<!\btv\s)"
    r"(?<!\bnews\s)(?<!\bsports\s)(?<!\bcable\s)(?<!\byoutube\s)channels?(?!\s*\d))\b",
    re.IGNORECASE,
)
# v1.353.0 integrate (G41): the three drives join the list, so "find my tax
# files in Google Drive" arms app_connect -- and a Drive that is not set up
# answers with the "Connect Google Drive in Settings" button (daemon/doors.
# failure_door_for), not silence. A question ("is my Google Drive
# connected?") still drops app_connect (is_question).
_APP_WORDS = re.compile(
    r"\b(?:connect (?:my|to|the)|notion|github|sentry|stripe|brave search|google maps"
    r"|google drive|onedrive|dropbox|connectors?)\b",
    re.IGNORECASE,
)
#: v1.434.0 review: the code a coding chat WRITES is never one of the app's
#: records — "create a webhook handler in my Express app", "set up a watcher
#: in my React code", "add a goal section to my business plan", "make a
#: goal-setting worksheet". Each record noun is read with these guards.
_CODE_THING = (
    r"(?!\s+(?:handler|route|listener|receiver|function|controller|class|test|signature|parser"
    r"|payload|middleware|callback)s?\b)"
)
_CODE_PLACE = (
    r"(?!\s+(?:in|for|on|inside|into)\s+(?:(?:my|the|this|our|a|an|your)\s+)?(?:[\w'.-]+\s+)?"
    r"(?:code|codebase|components?|repo|repository|scripts?|functions?|class(?:es)?|programs?"
    r"|modules?|frontend|backend|react|vue|angular|svelte|express|django|flask)\b)"
)
_NOT_A_GOAL_RECORD = (
    r"(?!-)(?!\s+(?:section|setting|sheet|worksheet|template|tracker|page|slide|list|column|row"
    r"|statement|chart|table|field|box|card|board|line|keeper|kick|post|area|difference)s?\b)"
)
_WEBHOOK_WORDS = re.compile(r"\bweb ?hooks?\b" + _CODE_THING + _CODE_PLACE, re.IGNORECASE)
_SENTINEL_WORDS = re.compile(
    r"\b(?:sentinels?|watchers?)\b" + _CODE_THING + _CODE_PLACE + r"|\bstop\s+watching\b",
    re.IGNORECASE,
)
_GOAL_WORDS = re.compile(r"\bgoals?\b" + _NOT_A_GOAL_RECORD, re.IGNORECASE)
#: v1.435.0 (Wave 3 group I): a goal WRITER (``goal_update`` /
#: ``goal_delete``) only when something is DONE to a goal — "stop the
#: bookkeeping goal", "pause my inbox goal", "set the goal to paused". "My
#: goal this year is to…" names a goal of the user's life, not one of the
#: app's: the reader ``goal_list`` only. Linear: every repeat is bounded and
#: a word in the middle may not be a preposition ("stop working on my goal").
_GOAL_ACT = re.compile(
    r"\b(?:pause|resume|unpause|stop|halt|cancel|delete|remove|drop|abandon|restart|reopen|change"
    r"|edit|update|rename|disable|enable|kill|end|archive|re-?prioriti[sz]e|turn\s+(?:on|off)"
    r"|switch\s+(?:on|off)|put)\s+(?:(?:the|my|our|that|this|your|those|these|all)\s+)?"
    r"(?:(?!(?:on|of|for|about|toward|towards|with|into|in|at|by|from|to)\b)[\w'-]+\s+){0,3}?"
    r"goals?\b" + _NOT_A_GOAL_RECORD
    + r"|\bgoals?\b[^.?!\n]{0,40}?\b(?:to|as|on)\s+(?:paused|hold|stopped|done|active|inactive)\b",
    re.IGNORECASE,
)
#: v1.434.0 (B1.4): "whenever a new email comes in, start an intake session",
#: "every time a client email arrives, …" — a signal that ARRIVES is a reflex
#: rule's trigger. The thing that arrives must be something Iron Jarvis can
#: hear about (an email, a file, a webhook…), so "when the package arrives"
#: arms nothing.
_ARRIVING_THING = (
    r"(?:e-?mails?|mail|messages?|texts?|sms|files?|documents?|pdfs?|invoices?|receipts?"
    r"|uploads?|attachments?|webhooks?|payments?|orders?|tickets?|issues?|pull\s+requests?"
    r"|alerts?|forms?|submissions?|leads?|events?|requests?)"
)
_REFLEX_TRIGGER = (
    r"\b(?:when|whenever|every\s+time|each\s+time|any\s*time|as\s+soon\s+as)\b[^.?!\n]{0,60}?\b"
    + _ARRIVING_THING
    + r"\b[^.?!\n]{0,40}?\b(?:arrives?|arriving|comes?\s+in|gets?\s+(?:received|added|uploaded|sent)"
    r"|is\s+(?:received|added|uploaded|created|sent|saved|dropped)|lands?|shows?\s+up|appears?"
    r"|fires?|happens|is\s+posted|gets?\s+posted|hits?)\b"
)
_REFLEX_WORDS = re.compile(
    # v1.434.0 (B1.4): "rule" is the app's rule only when something is DONE
    # to it ("turn off the nightly rule", "make a rule:") — never "use the
    # Daylight Savings rules for the dates", "the rules of the game".
    r"\breflex(?:es)?\b"
    r"|\b(?:turn\s+(?:on|off)|switch\s+(?:on|off)|delete|remove|pause|resume|make|create|add|set\s*up"
    r"|disable|enable|edit|change|update|stop|rename|drop|cancel)\b[^.?!\n]{0,40}?\brules?\b(?!\s+of\b)"
    r"|\brules?\s*:"
    r"|\bwhen\b[^.?!\n]{1,80}\bhappens\b|" + _REFLEX_TRIGGER,
    re.IGNORECASE,
)
_GRANT_WORDS = re.compile(r"\b(?:grants?|always[ -]allow(?:s|ed|ing)?)\b", re.IGNORECASE)
#: Leap 06-a: "rehearse it", "a dry run of the intake rule", "what would my
#: morning schedule do?" — the ``rehearse`` tool (it changes nothing).
_REHEARSE_WORDS = re.compile(
    r"\brehears(?:e|es|ed|ing|al|als)\b"
    r"|\bdry[\s-]?runs?\b"
    r"|\bwhat\s+would\b[^.?!\n]{0,60}\b(?:rules?|schedules?)\b[^.?!\n]{0,30}\bdo\b"
    r"|\b(?:test|try)\b[^.?!\n]{0,40}\b(?:rules?|schedules?)\b[^.?!\n]{0,40}\bwithout\b[^.?!\n]{0,30}"
    r"\b(?:changing|doing|touching|running)\b",
    re.IGNORECASE,
)
#: "undo that" (the brief's must-work example) and its close variants.
_UNDO_WORDS = re.compile(
    r"\bundo (?:that|it|this|the last (?:change|setting)|my last change)\b", re.IGNORECASE
)

# ---------------------------------------------------- creating and running
#: v1.434.0 (chat-first plan, Wave 2 group E, B1.3): asking to CREATE one of
#: these offered only its edit and delete tools — creating needed a hand-off
#: to an agent, and a watcher could not be made at all. The create tool is
#: now offered too, in the STREAM lane only and ASKING FIRST: its own tier is
#: allow (an agent may make one unasked), so the lane writes an "ask"
#: override for it (``ASK_FIRST_CREATE_TOOLS``, the folder-rule mechanism)
#: and the user sees the ordinary card. The POST lane offers none of them.
ASK_FIRST_CREATE_TOOLS = frozenset({"schedule_create", "goal_add", "webhook_add", "sentinel_add"})
_CREATE_VERB = (
    r"\b(?:make|create|add|set\s*up|setup|start|build|put\s+(?:in|together)|register|set|give\s+me"
    r"|i\s+(?:want|need|would\s+like|'d\s+like))"
    r"\s+(?:me\s+|us\s+)?(?:a|an|new|another|one|one\s+more|some)\s+(?:new\s+)?"
    r"(?:[\w'-]+\s+){0,2}?"
)
_CREATE_SCHEDULE = re.compile(_CREATE_VERB + r"(?:schedules?|scheduled\s+(?:task|job|run)s?|cron(?:\s+job)?)\b", re.IGNORECASE)
_CREATE_WEBHOOK = re.compile(
    _CREATE_VERB + r"web\s?hooks?\b" + _CODE_THING + _CODE_PLACE, re.IGNORECASE
)
_CREATE_SENTINEL = re.compile(
    _CREATE_VERB + r"(?:sentinels?|watchers?|folder\s+watchers?)\b" + _CODE_THING + _CODE_PLACE
    # v1.442.0 (chat-first plan Wave 7, group A): the watched folder is ONE
    # definition (settings.setup_words.WATCH_FOLDER), which never reads "watch
    # the Downloads movie" or "monitor my desktop usage" as a folder.
    + r"|" + _SETUP_WORDS.WATCH_FOLDER.pattern,
    re.IGNORECASE,
)
_CREATE_GOAL = re.compile(_CREATE_VERB + r"goals?\b" + _NOT_A_GOAL_RECORD, re.IGNORECASE)
#: Leap 08-a: Add budget to a goal ("add more budget", "raise its budget to
#: $10", "give it more budget"). Read only beside a goal word.
#: Leap 08-c: when a goal tells you ("tell me less about the quotes goal",
#: "only tell me when it changes something").
_GOAL_TELL = re.compile(
    r"\btell\s+me\s+less\b|\b(?:only|just)\s+tell\s+me\s+when\b|\bstop\s+telling\s+me\s+(?:about\s+)?every\b",
    re.IGNORECASE,
)
_GOAL_BUDGET = re.compile(
    r"\b(?:add|give|raise|increase|top\s+up|bump|extend)\b[^.?!\n]{0,40}?\bbudget\b|\bmore\s+budget\b",
    re.IGNORECASE,
)
#: Leap 08-a (review): the owner says a goal only they can finish is done
#: ("mark my quotes goal done", "the quotes goal is done") — goal_update's
#: ``status: done`` (it asks on its card; a goal Jarvis checks is refused
#: there in words). Read only beside a goal word. Linear: bounded gaps.
_GOAL_DONE = re.compile(
    r"\bmark\b[^.?!\n]{0,40}?\bgoals?\b[^.?!\n]{0,12}?\b(?:as\s+)?(?:done|finished|complete[d]?)\b"
    r"|\bgoals?\s+(?:is|are|has\s+been|have\s+been)\s+(?:now\s+)?(?:done|finished|complete[d]?)\b",
    re.IGNORECASE,
)
#: Leap 08-a: work the user wants KEPT AT until it is done ("keep chasing the
#: suppliers until every quote is in", "keep working on the migration until
#: the tests pass", "don't stop after one go") — ``goal_start``'s job. Linear:
#: every gap is bounded and stops at a sentence end.
_KEEP_AT_IT = re.compile(
    r"\bkeep\s+(?:at\s+(?:it|this|that)|working\s+(?:on|at)|chasing|trying|pushing|going\s+(?:at|on))\b"
    r"[^.?!\n]{0,80}?\buntil\b"
    r"|\bdon'?t\s+stop\s+(?:after\s+(?:one|a|the\s+first)\s+(?:go|try|pass|attempt)|until\s+(?:it|this|that|every|all)\b)",
    re.IGNORECASE,
)
#: "Schedule a weekly backup of my settings" — the verb, at the head of a
#: request.
_SCHEDULE_VERB = re.compile(
    r"(?:\A\s*|[.!?;:]\s*|\b(?:please|can\s+you|could\s+you|and|then|also)\s+)schedule\s+"
    r"(?:a|an|my|the|some|it|this|that|daily|weekly|nightly|monthly)\b" + _NOT_OUR_SCHEDULE,
    re.IGNORECASE,
)
#: A recurring TIME ("every weekday", "each morning at 7", "every 2 hours",
#: "on Mondays") — not the adjectives ("the nightly brief"), which name an
#: existing schedule as often as they ask for a new one.
_EVERY_WORDS = re.compile(
    r"\b(?:(?:every|each)\s+(?:other\s+)?(?:day|morning|afternoon|evening|night|week|weekday"
    r"|weekend|work\s*day|business\s+day|month|quarter|year|hour|minute|" + _DAY_NAMES + r")s?"
    r"|every\s+(?:\d+|two|three|four|five|six|ten|twelve|fifteen|thirty|few|couple\s+of)\s+"
    r"(?:minutes?|hours?|days?|weeks?|months?)"
    r"|on\s+(?:weekdays|weekends|" + r"|".join(f"{d}s" for d in _DAY_NAMES.split("|")) + r"))\b",
    re.IGNORECASE,
)
#: A request that CHANGES an existing schedule ("pause the nightly brief",
#: "move it to 7am") is never a new one.
_EDIT_LEAD = re.compile(
    r"\A\s*(?:please\s+)?(?:pause|stop|delete|remove|cancel|disable|turn\s+off|move|rename"
    r"|change|edit|update|resume|unpause|reschedule)\b",
    re.IGNORECASE,
)
#: A sentence about oneself ("I go to the gym every morning", "my standup is
#: every Monday") is not a request for a schedule, unless it says it wants
#: one.
_SELF_STATEMENT = re.compile(
    r"\A\s*(?:(?:ok(?:ay)?|so|but|hey|also|well)\b[,\s]+)?"
    r"(?:i|i'm|we|we're|my|our|the|it|it's|this|that|there|he|she|they|his|her|their)\b"
    # v1.434.0 review: "every morning I check the bank feeds" — the time
    # first, then the person.
    r"|\A\s*(?:" + _RECURRING + r")\b[^.?!\n]{0,24}?\b(?:i|we)\b",
    re.IGNORECASE,
)
_WANTS = re.compile(
    # Review: "I need TO pay rent every month" is the person's own chore —
    # "I need a digest every morning" / "I need you to…" still ask.
    r"\b(?:please|remind\s+me|can\s+you|could\s+you|would\s+you"
    r"|i\s+(?:want|need(?!\s+to\b)|would\s+like|'d\s+like)"
    r"|should|(?<!\bi\s)(?<!\bwe\s)needs?\s+to|make\s+sure|let'?s)\b",
    re.IGNORECASE,
)
#: v1.434.0 review: a calendar EVENT booked on a recurring time ("set up a
#: meeting every Tuesday", "book a dentist appointment every six months",
#: "set my alarm every weekday at 6") is the user's calendar, never one of
#: Iron Jarvis's schedules — unless they ask to be reminded.
_BOOKS_AN_EVENT = re.compile(
    r"\b(?:set\s+up|book|arrange|plan|have|hold|host|organi[sz]e|set|make|add|put|attend)\s+"
    r"(?:(?:a|an|the|my|our|your|some)\s+)?(?:[\w'-]+\s+)?"
    r"(?:meeting|appointment|call|zoom|interview|alarm|lunch|dinner|coffee|class|lesson|standup"
    r"|stand-up|haircut|check-?up|reservation)s?\b",
    re.IGNORECASE,
)
_REMIND = re.compile(r"\bremind(?:er)?s?\b", re.IGNORECASE)
#: B1.4: "run the triage workflow now" — a run verb on a workflow (or on a
#: SAVED workflow's own name, read by the stream lane off the loop).
_RUN_VERB = r"(?:run|start|kick\s+off|trigger|launch|execute|fire\s+off|re-?run)"
_RUN_WORKFLOW = re.compile(
    # Linear (review): the determiner takes its own space — see
    # _NOT_OUR_SCHEDULE.
    r"\b" + _RUN_VERB + r"\s+(?:(?:the|my|our|that|this)\s+)?(?:[\w'-]+\s+){0,3}?workflows?\b",
    re.IGNORECASE,
)
_RUN_VERB_RX = re.compile(r"\b" + _RUN_VERB + r"\b", re.IGNORECASE)


def wants_workflow_names(text: str) -> bool:
    """Is it worth reading the saved workflows' names for *text*? A run verb
    and no question: the stream lane then reads them OFF THE LOOP (one SQLite
    read) and hands them to :func:`record_tools_for`."""
    t = text or ""
    return bool(_RUN_VERB_RX.search(t)) and not is_question(t)


def saved_workflow_names(platform: Any) -> list[str]:
    """The saved workflows' names (BLOCKING — call through a thread). Never
    raises: an unreadable store names nothing."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..workflows.models import WorkflowRecord

        with session_scope(platform.engine) as db:
            return [str(n or "") for n in db.exec(select(WorkflowRecord.name).limit(500))]
    except Exception:  # noqa: BLE001
        return []


_RUN_AT = re.compile(r"\b" + _RUN_VERB + r"\s+", re.IGNORECASE)
_RUN_DET_AT = re.compile(r"(?:the|my|our)\s+", re.IGNORECASE)
_NAME_GOES_ON = re.compile(r"[\w-]")


@lru_cache(maxsize=8)
def _workflow_name_table(names: "tuple[str, ...]") -> "tuple[frozenset[str], tuple[tuple[int, frozenset[str]], ...]]":
    """The saved names (3+ characters), lowercased, grouped by length, and
    their first characters."""
    by_len: dict[int, set[str]] = {}
    for n in names:
        s = (n or "").strip().lower()
        if len(s) >= 3:
            by_len.setdefault(len(s), set()).add(s)
    firsts = frozenset(s[0] for group in by_len.values() for s in group)
    return firsts, tuple(sorted((k, frozenset(v)) for k, v in by_len.items()))


def _runs_a_named_workflow(t: str, names: "list[str] | tuple[str, ...]") -> bool:
    """A run verb, then (after "the" / "my" / "our") a saved workflow's
    whole name. v1.434.0 review: the first cut compiled and ran one regex PER
    NAME over the whole message — 1.9 s for 500 workflows and a 100 KB pasted
    text, and one alternation of every name still held the interpreter lock
    for a third of a second in ONE call. Now each run verb is found once and
    the words after it are LOOKED UP by length: the same answer as the
    per-name patterns (pinned), at a cost that grows with the run verbs."""
    firsts, table = _workflow_name_table(tuple(str(n or "") for n in names or ()))
    if not table:
        return False
    low = (t or "").lower()
    for m in _RUN_AT.finditer(low):
        starts = [m.end()]
        det = _RUN_DET_AT.match(low, m.end())
        if det is not None:
            starts.append(det.end())
        for s in starts:
            if low[s:s + 1] not in firsts:
                continue
            for length, group in table:
                end = s + length
                if low[s:end] in group and _NAME_GOES_ON.match(low, end) is None:
                    return True
    return False


#: A QUESTION IS NOT CONSENT TO A WRITER (v1.344.0, "Jarvis looks after
#: itself"). Every rule below keys on a NOUN, so "what went wrong with my
#: schedule?" and "why did the nightly run fail" armed ``schedule_update`` /
#: ``schedule_delete`` / ``workflow_schedule`` — three writers shown to the
#: model off a sentence that asked for a reader (measured; the defect this
#: guard closes). The shape is read off the message the way
#: ``tools/autoselect._imperative`` reads it, inverted: a message whose HEAD
#: is a question word or an inverted auxiliary over a non-"you" subject ("is
#: my", "did the", "should I"), or whose last clause ENDS in "?" with no
#: polite request in it ("can you …?", "could you …?", "please …?"), is a
#: question. ``when`` is deliberately NOT a head word — "when a client email
#: happens, start an intake session" is the reflex-rule shape, an instruction
#: — and "can you" / "could you" / "would you" / "will you" are requests, not
#: questions, which is why the auxiliary branch requires a subject other than
#: ``you``. Discourse openers ("ok,", "so", "hey") are consumed first so a
#: real question behind one is still seen.
#:
#: Under a question only the READERS survive (:data:`_RECORD_READERS`);
#: ``grant_revoke`` (allow tier — it would RUN with no card) and
#: ``config_undo`` go with the writers. HONEST COST: "move my schedule to
#: 7am?" — an imperative typed with a question mark — arms nothing; the user
#: drops the mark or says "can you".
_QUESTION_HEAD = re.compile(
    r"\A\s*(?:(?:ok(?:ay)?|so|but|hey|hi|hello|alright|right|now|actually|well|also)"
    r"\b[,\s]+){0,2}"
    r"(?:(?:what|why|how|where|which|who|whose|whom|whether)\b"
    r"|(?:is|are|was|were|do|does|did|has|have|had|can|could|should|would|"
    r"will|might|may|shall)\s+"
    r"(?:i|we|it|this|that|these|those|there|my|our|the|a|an|any|anyone|"
    r"someone|something|he|she|they|everything|jarvis)\b)",
    re.IGNORECASE,
)
_POLITE_REQUEST = re.compile(
    r"\b(?:can|could|would|will)\s+you\b|\bplease\b|\bkindly\b|\bgo\s+ahead\b",
    re.IGNORECASE,
)
#: The record tools a question may still arm: they only READ (leap 06-a: a
#: rehearsal changes nothing — "what would my morning schedule do?").
_RECORD_READERS = frozenset({"goal_list", "schedule_list", "rehearse", "start_list", "workflow_versions"})


#: v1.448.0 (Wave A, A1 review): "Have my coding sessions run with a
#: reviewer", "Have the nightly schedule skip weekends", "have the Johnson
#: project archived" — an ORDER whose head is "have <thing>", which
#: :data:`_QUESTION_HEAD` reads as the question "have my … ?". With no "?"
#: and no perfect-tense word after the head ("have my files BEEN backed up",
#: "have we GOT the letter YET", "have the tests RUN"), it is the order.
#: "have you …" never matched the head and is unchanged.
_HAVE_ORDER_HEAD = re.compile(
    r"\A\s*have\s+(?:my|the|all|every|each|new|our|this|that|these|those)\b", re.IGNORECASE
)
_HAVE_QUESTION_WORDS = re.compile(
    r"\b(?:been|ever|already|yet|got|gotten|seen|heard|done|finished|completed|arrived|landed|happened|changed"
    r"|failed|stopped|ended|started|worked|passed|read|sent|saved|backed|updated|checked|answered|replied"
    r"|loaded|synced|cleared|moved)\b",
    re.IGNORECASE,
)


def is_question(text: str) -> bool:
    """Is this message asking rather than telling? See :data:`_QUESTION_HEAD`."""
    t = (text or "").strip()
    if not t:
        return False
    if _QUESTION_HEAD.search(t):
        if (
            _HAVE_ORDER_HEAD.search(t)
            and not t.endswith("?")
            and _HAVE_QUESTION_WORDS.search(t) is None
        ):
            return False
        return True
    if t.endswith("?"):
        last = re.split(r"[.!?\n]", t[:-1])[-1]
        return _POLITE_REQUEST.search(last) is None
    return False


def record_tools_for(
    text: str,
    *,
    workflow_names: "list[str] | tuple[str, ...]" = (),
    client_names: Any = (),
    in_client: Any = "",
) -> list[str]:
    """The record tools a chat message plausibly asks for, by the record it
    names (chat-only arming, like ``settings.tools.wants_settings``). The
    stream lane arms them VISIBLE, never granted: an ask-tier one renders
    the card, ``grant_revoke`` (allow) and ``goal_list`` (read) run; a create
    tool (:data:`ASK_FIRST_CREATE_TOOLS`) gets an "ask" override from the
    lane, so it cards too.

    ``workflow_names`` (v1.434.0, B1.4) — the saved workflows' names, read by
    the stream lane only when :func:`wants_workflow_names` says a run verb is
    there: "run triage now" names no workflow word.

    ``client_names`` / ``in_client`` (v1.499.0, leap 3 Phase 3): the live
    confirmed and waiting clients (``records_clients.live_names``, read off
    the loop by the lane) and the turn's own confirmed client's name ("" in
    no client's folder), for :func:`records_clients.clients_tools_for`.

    A QUESTION-shaped message ("what went wrong with my schedule?") keeps only
    the readers — see :data:`_QUESTION_HEAD`."""
    t = text or ""
    out = _record_tools_named(t, workflow_names=workflow_names)
    out += _rp().projects_tools_for(t)  # v1.435.0 (Wave 3 group G): projects and agents
    # v1.435.0 (Wave 3 group H): an app's switch / disconnect / import, a
    # destination's removal / alerts (settings/records_apps).
    from .records_apps import apps_tools_for

    out += [n for n in apps_tools_for(t) if n not in out]
    if is_question(t):
        out = [n for n in out if n in _RECORD_READERS]
    # v1.435.0 (Wave 3 group I): Local only for this chat and the change
    # history (settings.records_history) — it keeps its own question guard.
    # v1.438.0 (Wave 4 groups A and C): the night shift and a folder's coding
    # defaults and team (settings.records_build); preferences, lessons and
    # personas (settings.records_self). Each keeps its own question guard.
    out = list(dict.fromkeys(
        out + _hist().history_tools_for(t) + _rb().build_tools_for(t) + _self().self_tools_for(t)
    ))
    # Next leaps 28-a: "which model does best in this folder?" reads the
    # folder's coding record (a reader: a question keeps it).
    from .records_scoreboard import scoreboard_tools_for

    out += [n for n in scoreboard_tools_for(t) if n not in out]
    # Plug-in plan P1a–P1c: "what have I plugged in?" (reader), read-only
    # target inspection (reader), and per-project scope toggling (writer).
    from .records_plugins import plugin_manage_tools_for, plugin_tools_for

    out += [n for n in plugin_tools_for(t) if n not in out]
    out += [n for n in plugin_manage_tools_for(t, is_question=is_question(t)) if n not in out]
    # Next leaps 15-b: "what did you use for that?" (memory_used, a reader)
    # and "that's wrong, it is …" (memory_fix, a writer: a question drops it;
    # settings/records_memory keeps its own question guard).
    from .records_memory import memory_tools_for

    out += [n for n in memory_tools_for(t) if n not in out]
    # v1.438.0 (Wave 4 group B): model servers, accounts, memory bases
    # (settings/records_connections) — writers only, so a question drops them.
    from .records_connections import connections_tools_for, without_addresses

    # The question test reads the words, never an address's dots ("…at
    # http://10.0.0.5:8000/v1?" cut the last sentence at the IP's dots).
    if not is_question(without_addresses(t)):
        out += [n for n in connections_tools_for(t) if n not in out]
    # v1.455.0 (readiness Wave G, item 23): "LM Studio is running on port
    # 1234, connect to it" is a MODEL SERVER — the bare "connect to" that
    # armed app_connect beside it names no app.
    if "model_server_add" in out and "app_connect" in out and not _names_a_real_app(t):
        out = [n for n in out if n != "app_connect"]
    # v1.448.0 (Wave A item 4): a tool server, a web service
    # (settings/records_tools) — writers only; it keeps its own question guard.
    from .records_tools import tools_tools_for

    out += [n for n in tools_tools_for(t) if n not in out]
    # v1.499.0 (leap 3 Phase 3): the owner's clients (settings/records_clients)
    # — it keeps its own question guard (a question keeps only client_list).
    out += [
        n for n in _rc().clients_tools_for(t, client_names=client_names, in_client=in_client) if n not in out
    ]
    # v1.506.0 (north-star plan 6.2): the Improvements page's suggestions
    # (inbox/tools) — a question keeps only the readers (the list, and 18-a's
    # results of accepted changes: "did that change help?").
    from ..inbox.tools import READERS as _SUGGESTION_READERS
    from ..inbox.tools import suggestion_tools_for

    asked = suggestion_tools_for(t)
    if asked and is_question(t):
        asked = [n for n in asked if n in _SUGGESTION_READERS]
    out += [n for n in asked if n not in out]
    # v1.506.0 (north-star plan 6.3): "back up Iron Jarvis now" — never a
    # question about the daily backup, never the user's own files.
    if _SETUP_WORDS.backup_now_asked(t) and not is_question(t) and "backup_now" not in out:
        out.append("backup_now")
    return out


def _schedule_named(t: str) -> bool:
    """A schedule by its noun, or a RECURRING time in a request ("every
    weekday at 8am send me a digest") — never a sentence about oneself ("I
    go to the gym every morning")."""
    if _schedule_noun_hit(t):
        return True
    if not _RECURRING_WORDS.search(t):
        return False
    if _BOOKS_AN_EVENT.search(t) and not _REMIND.search(t):
        return False
    return not _SELF_STATEMENT.search(t) or bool(_WANTS.search(t))


def _record_tools_named(t: str, *, workflow_names: "list[str] | tuple[str, ...]" = ()) -> list[str]:
    W = _SETUP_WORDS
    out: list[str] = []
    # v1.442.0 (chat-first plan Wave 7, group A): a sentence about Iron
    # Jarvis's OWN backup ("schedule a weekly backup of my settings to my
    # OneDrive folder") is never one of its schedules — a schedule runs a
    # task, it does not back the app up (backups run by themselves once a
    # day; daemon.page_doors says so) — so the schedule words are read
    # without it. Its folder is the "Backup copy folder" setting
    # (settings.trigger), and the drive named as that folder is the synced
    # folder on this PC, never the app (connectors.app_names).
    schedule = _schedule_named(W.without_backup_sentences(t) if W.jarvis_backup(t) else t)
    if schedule:
        # v1.486.0: the reader first, so "move the daily 8 o'clock reminder
        # to 9" can find the schedule's name instead of asking for it.
        out += ["schedule_list", "schedule_update", "schedule_delete", "workflow_schedule"]
        # B1.3: a NEW schedule — "make a schedule that…", or a recurring time
        # in a request ("remind me every morning at 7…", "every weekday at
        # 8am send me a digest").
        if (
            _CREATE_SCHEDULE.search(t)
            or _SCHEDULE_VERB.search(t)
            or (_EVERY_WORDS.search(t) and not _schedule_noun_hit(t) and not _EDIT_LEAD.search(t))
        ):
            out.append("schedule_create")
    if _WORKFLOW_WORDS.search(t):
        out += ["workflow_update", "workflow_delete", "workflow_schedule"]
        # Release 11: "put my … workflow back the way it was", "what did it
        # look like before?": its earlier versions (a question keeps the reader).
        if _EARLIER_WORDS.search(t):
            out += ["workflow_versions", "workflow_put_back"]
    # B1.4: running a saved workflow — never inside a rule ("when a webhook
    # fires, run the triage workflow" is the rule's action).
    if (_RUN_WORKFLOW.search(t) or _runs_a_named_workflow(t, workflow_names)) and not re.search(
        _REFLEX_TRIGGER + r"|\b(?:when|whenever|every\s+time|each\s+time)\b[^.?!\n]{1,80}\b(?:fires?|happens)\b",
        t,
        re.IGNORECASE,
    ):
        out.append("workflow_run")
    # v1.442.0 (Wave 7): "…and send it to my phone" — the phone is reached
    # through a notification destination (Telegram, Slack, email), so the
    # destination tools are offered; and a rule that hears new EMAIL hears it
    # only through an email destination with two-way listening on.
    # Review (v1.442.0): "set up email so you can message me" names the
    # destination TYPE as where Jarvis messages the user.
    if (
        _CHANNEL_WORDS.search(t) or W.TO_MY_PHONE.search(t) or W.SET_UP_TO_MESSAGE_ME.search(t)
        or W.every_new_email(t)
    ):
        out += ["channel_toggle", "channel_connect"]
    if (_APP_WORDS.search(_blank_not_the_app(t)) or _names_an_app(t)) and not (
        _UI_CLICK_IN_APP.search(t) and not _wants_app_connect(t)
    ):
        out += ["app_connect"]
    # v1.442.0 (Wave 7): a web service on the internet asked to reach INTO
    # Iron Jarvis ("…so Zapier can start a task") cannot: an incoming webhook
    # is reached only from this PC (or the user's own network) and needs the
    # private access token. No webhook tool is offered as that way in (the
    # model is told so, daemon.page_doors); sending Iron Jarvis's events OUT
    # to such a service is a webhook it has, and stays offered.
    calls_in = W.internet_calls_in(t) and not W.asks_outbound(t)
    if _WEBHOOK_WORDS.search(t) and not calls_in:
        out += ["webhook_update", "webhook_delete"]
        if _CREATE_WEBHOOK.search(t):
            out.append("webhook_add")
    # v1.455.0 (readiness Wave G, item 20), leap 05-a: files arriving in a
    # FOLDER ("Whenever a new PDF shows up in my Downloads folder, rename
    # it"), a folder watched with something done to what lands ("Watch my
    # Downloads folder and file new PDFs…") or a DOWNLOAD finishing ("When a
    # download finishes from irs.gov, file it…") starts work through ONE rule
    # (reflex_create with source file / download: the rule makes its own
    # watcher of the folder). A plain watcher only SUGGESTS: sentinel_add is
    # offered when a watcher is named or a folder is to be watched, and the
    # watcher_suggests line (daemon/page_doors) says which does what.
    file_rule = W.files_arrive_in_folder(t) or W.watch_and_act(t) or W.download_finishes(t)
    sentinel_new = bool(_CREATE_SENTINEL.search(t))
    if _SENTINEL_WORDS.search(t) or sentinel_new:
        out += ["sentinel_update", "sentinel_delete"]
        if sentinel_new:
            out.append("sentinel_add")
    if _GOAL_WORDS.search(t):
        out.append("goal_list")
        if _GOAL_ACT.search(t):
            out += ["goal_update", "goal_delete"]
        elif _GOAL_BUDGET.search(t) or _GOAL_DONE.search(t):
            # Leap 08-a: Add budget ("add more budget to my quotes goal",
            # "give the goal $10") is goal_update's ``budget``; (review) "the
            # quotes goal is done" is its ``status: done`` (Mark done).
            out.append("goal_update")
        if _CREATE_GOAL.search(t):
            out.append("goal_add")
            # Leap 08-a: a goal that WORKS (an agent keeps at it until its
            # check passes) beside the intent the autonomy loop reads; each
            # tool's description says which is which. Asks on its card.
            out.append("goal_start")
    if _KEEP_AT_IT.search(t):
        # Leap 08-a: "keep at it until it is done" is a goal that works.
        out += ["goal_list", "goal_start"]
    if W.page_changes(t):
        # Leap 08-c: "watch this page and tell me when it changes" is a goal
        # that wakes on a watcher on a web page.
        out += ["goal_list", "goal_start"]
    if _GOAL_WORDS.search(t) and _GOAL_TELL.search(t):
        # Leap 08-c: "tell me less about the quotes goal" (goal_update tell).
        out += ["goal_list", "goal_update"]
    # v1.442.0 (Wave 7): "a workflow that drafts a reply to EVERY NEW EMAIL
    # from a client" — a standing request about every new arrival is a rule's
    # trigger (a workflow alone never starts by itself).
    # A rule on mail FROM someone with an order after it ("When I get an email
    # from the IRS, forward it to my phone", item 23) is a rule too, and so
    # (leap 05-a) is a file landing in a folder or a download finishing.
    # Leap 05-b: another task failing ("if the nightly report fails, tell me
    # why and try once more") is a rule's start too; its readers find the
    # task's name (start_list lists schedules and rules, schedule_list the
    # schedules).
    task_fails = W.another_task_fails(t)
    if _REFLEX_WORDS.search(t) or W.every_new_arrival(t) or W.mail_from_rule(t) or file_rule or task_fails:
        out += ["reflex_create", "reflex_update", "reflex_delete"]
    if task_fails or W.runs_on_its_own(t):
        out += ["start_list"]
    if _GRANT_WORDS.search(t):
        out += ["grant_revoke"]
    if _UNDO_WORDS.search(t):
        out += ["config_undo"]
    if _REHEARSE_WORDS.search(t):
        # Leap 06-a: a rehearsal of a rule or a schedule (changes nothing).
        out += ["rehearse"]
    return list(dict.fromkeys(out))


def _blank_not_the_app(t: str) -> str:
    """*t* with an app's name blanked where it is not the app (v1.442.0,
    ``connectors.app_names.blank_not_the_app``): "…to my OneDrive folder"."""
    try:
        from ..connectors.app_names import blank_not_the_app

        return blank_not_the_app(t)
    except Exception:  # noqa: BLE001 - a matcher fault keeps the words
        return t


#: ``_APP_WORDS`` without its bare connect verb: an app NAMED.
_APP_NAME_WORDS = re.compile(
    r"\b(?:notion|github|sentry|stripe|brave search|google maps|google drive|onedrive|dropbox|connectors?)\b",
    re.IGNORECASE,
)


def _names_a_real_app(t: str) -> bool:
    """Does *t* name an app (not only "connect to it")? Never raises."""
    return bool(_APP_NAME_WORDS.search(_blank_not_the_app(t))) or _names_an_app(t)


#: UI-click / in-app button actions ("Click Submit in QuickBooks Online to file
#: the 941.", "Press Save in Xero"): asking to click a control inside an open
#: web app or window is never asking to connect that app unless a connect/set-up
#: intent is also stated. Linear: bounded gap.
_UI_CLICK_IN_APP = re.compile(
    r"\b(?:(?:double[\s-]?|right[\s-]?)?click|press|tap)\b[^.!?\n]{1,60}?\b(?:in|on)\s+",
    re.IGNORECASE,
)


def _wants_app_connect(t: str) -> bool:
    try:
        from ..connectors.app_names import wants_connect

        return bool(wants_connect(t))
    except Exception:  # noqa: BLE001
        return False


def _names_an_app(t: str) -> bool:
    """v1.354.0 (G39): does the message name a catalog app by the words a
    person uses for it ("check my Gmail", "open my inbox", "my Dropbox")?
    The ONE matcher (``connectors.app_names``, built from the catalog's own
    names), not a second word list: ``_APP_WORDS`` keeps the connect verbs
    and the names it always had. Never raises."""
    try:
        from ..connectors.app_names import apps_named

        return bool(apps_named(t))
    except Exception:  # noqa: BLE001 - a matcher fault arms nothing new
        return False


class RecordError(ValueError):
    pass


class RecordRefused(RecordError):
    """Next leaps 40-b: a record's Undo refused, with ``reason``: the plain
    words Undo all's "Not put back" line says for it, carried as they are
    (never read back out of the sentence, which holds the record's name)."""

    def __init__(self, words: str, reason: str) -> None:
        super().__init__(words)
        self.reason = reason


class Already(str):
    """Next leaps 40-b: what :func:`restore` answers when the record already
    held what its Undo would write back, so nothing was written. Told apart
    by its type, never by reading the words (they hold the record's name)."""


# ------------------------------------------------------------- schedules


def _iso(v: Any) -> Any:
    return v.isoformat() if hasattr(v, "isoformat") else v


def snap_schedule(platform: Any, name: str) -> dict[str, Any] | None:
    rec = platform.scheduler.get(name)
    if rec is None:
        return None
    return {
        "name": rec.name,
        "trigger_type": rec.trigger_type,
        "cron": rec.cron or "",
        "run_at": _iso(rec.run_at),
        "interval_seconds": rec.interval_seconds,
        "kind": rec.kind,
        "payload": rec.decoded_payload(),
        "enabled": bool(rec.enabled),
        # Idea 39 (39-a): where it reports, so an Undo puts it back.
        "id": rec.id,
        "chat_thread_id": str(getattr(rec, "chat_thread_id", "") or ""),
        # Next leaps 38-a: a pause's "until", so an Undo restores both fields.
        "resume_at": _iso(getattr(rec, "resume_at", None)),
        # Idea 39 (39-c): when it reports, so an Undo puts it back.
        "report_when": _report_when_of(rec),
    }


def _report_when_of(rec: Any) -> str:
    from ..agents.report_shape import clean_report_when

    return clean_report_when(getattr(rec, "report_when", None))


def _restore_report_when(platform: Any, record_id: str, prior: dict[str, Any]) -> None:
    """Idea 39 (39-c): an Undo puts back when the schedule reported (a
    snapshot from before 39-c has none: left as it is). Never raises."""
    if "report_when" not in prior or not record_id:
        return
    try:
        from ..agents.report_shape import set_report_when

        set_report_when(platform.engine, "schedule", record_id, prior.get("report_when") or "always")
    except Exception:  # noqa: BLE001 — the rest of the Undo stands
        pass


#: Idea 39 (39-a, review): the snapshots a ``report_here`` change marks
#: (the goal from chat marks its own, ``GoalUpdateTool.capture_undo``).
_REPORT_MARKED = frozenset({"schedule", "sentinel"})


def _restore_report_target(
    platform: Any, kind: str, record_id: str, prior: dict[str, Any], *, always: bool = False
) -> None:
    """Idea 39 (39-a): an Undo puts back the chat a record reported to (a chat
    that is gone since stays unset: nothing can report to it): the Undo of a
    delete (``always``) and of a ``report_here`` change (its snapshot carries
    ``REPORT_CHANGE_MARK``), never the Undo of a pause or a timing change
    (review: that would re-point reports the user stopped since). Never
    raises."""
    if "chat_thread_id" not in prior or not record_id:
        return
    if not always and not prior.get(_hist().REPORT_CHANGE_MARK):
        return
    try:
        from ..agents.chat_delivery import set_report_target

        set_report_target(platform.engine, kind, record_id, str(prior.get("chat_thread_id") or ""))
    except Exception:  # noqa: BLE001 — the rest of the Undo stands
        pass


def _trigger_kwargs(prior: dict[str, Any]) -> dict[str, Any]:
    t = prior.get("trigger_type") or "cron"
    if t == "date":
        return {"run_at": prior.get("run_at")}
    if t == "interval":
        return {"interval_seconds": int(prior.get("interval_seconds") or 0)}
    return {"cron": prior.get("cron") or ""}


def restore_schedule(platform: Any, name: str, prior: dict[str, Any] | None) -> str:
    sch = platform.scheduler
    if prior is None:
        sch.remove(name)
        return f"undo: removed the schedule '{name}'"
    trig = _trigger_kwargs(prior)
    if sch.get(name) is None:
        sch.add_task(
            name,
            trig.get("cron"),
            run_at=trig.get("run_at"),
            interval_seconds=trig.get("interval_seconds"),
            kind=prior.get("kind") or "workflow",
            payload=prior.get("payload") or {},
            enabled=bool(prior.get("enabled", True)),
        )
        if not prior.get("enabled", True) and prior.get("resume_at"):
            sch.update_task(name, resume_at=prior["resume_at"])  # 38-a: its "until" too
        made = sch.get(name)
        _restore_report_target(platform, "schedule", getattr(made, "id", ""), prior, always=True)
        _restore_report_when(platform, getattr(made, "id", ""), prior)
        return f"undo: recreated the schedule '{name}'"
    enabled = bool(prior.get("enabled", True))
    rec = sch.update_task(
        name,
        **trig,
        kind=prior.get("kind") or "workflow",
        payload=prior.get("payload") or {},
        enabled=enabled,
        # Next leaps 38-a: BOTH fields come back (a snapshot from before the
        # "until" existed has none: the schedule is restored with no date).
        resume_at=None if enabled else (prior.get("resume_at") or None),
    )
    _restore_report_target(platform, "schedule", getattr(rec, "id", ""), prior)
    _restore_report_when(platform, getattr(rec, "id", ""), prior)
    prior_payload = prior.get("payload") if isinstance(prior.get("payload"), dict) else {}
    from ..tools.rehearse_first import MODE_CHANGE_MARK, set_mode

    if prior.get(MODE_CHANGE_MARK) and getattr(rec, "id", ""):
        # Leap 06-c: an edit never writes how it waits (``update_task``
        # keeps it), so the Undo of Keep it without rehearsing puts it back
        # through the mode's one writer.
        set_mode(platform.engine, "schedule", rec.id, str(prior_payload.get("mode") or ""))
    return f"undo: restored the schedule '{name}'"


async def _no_schedule_words(platform: Any, name: str) -> str:
    """v1.486.0: an unknown schedule name says which ones there are."""
    try:
        names = [r.name for r in await asyncio.to_thread(platform.scheduler.list)]
    except Exception:  # noqa: BLE001 — the refusal never fails
        names = []
    if not names:
        return f"There is no schedule called {name!r}; there are no scheduled tasks."
    shown = ", ".join(repr(n) for n in names[:20])
    return (
        f"There is no schedule called {name!r}. The schedules are: {shown}"
        + (" (and more)" if len(names) > 20 else "") + ". schedule_list says what each does."
    )


def _describe_schedule(s: dict[str, Any] | None) -> str | None:
    if s is None:
        return None
    t = s.get("trigger_type")
    when = (
        f"once at {s.get('run_at')}"
        if t == "date"
        else f"every {s.get('interval_seconds')} s"
        if t == "interval"
        else f"cron {s.get('cron')}"
    )
    return f"{when}{'' if s.get('enabled', True) else _paused_words(s)}{_reports_words(s)}{_when_words(s)}"


def _when_words(s: dict[str, Any]) -> str:
    """Idea 39 (39-c): a card's line names when it reports, unless every time."""
    from ..agents.report_shape import REPORT_WHEN_ALWAYS, clean_report_when, report_when_words

    when = clean_report_when(s.get("report_when"))
    return "" if when == REPORT_WHEN_ALWAYS else f", reports: {report_when_words(when).lower()}"


_MONTHS = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


def until_words(when: Any) -> str:
    """Next leaps 38-a: a pause's "until" as the card and the row say it,
    "1 January 2027" (the day only; the month in words, never the PC's
    locale). "" for a value that is not a date."""
    try:
        from datetime import datetime as _dt

        d = when if isinstance(when, _dt) else _dt.fromisoformat(str(when))
        return f"{d.day} {_MONTHS[d.month - 1]} {d.year}"
    except Exception:  # noqa: BLE001
        return ""


def _paused_words(s: dict[str, Any]) -> str:
    until = until_words(s.get("resume_at")) if s.get("resume_at") else ""
    return f" (paused until {until})" if until else " (paused)"


def _reports_words(s: dict[str, Any]) -> str:
    """Idea 39 (39-a): a card's line names whether the record reports to a chat."""
    return ", reports to a chat" if s.get("chat_thread_id") else ""


#: Idea 39 (39-a): why "report to this chat" cannot be done from here.
CANNOT_TAKE_REPORTS = "Reports go to a saved chat on the Chat page; this one cannot take them."


async def _report_chat_for(platform: Any, ctx: ToolContext, on: bool) -> tuple[str, str]:
    """Idea 39 (39-a): ``(chat, why)`` for ``report_here`` = ``on``: the chat
    it would report to ("" = Stop reporting), or the sentence that says why
    this chat cannot take reports. Changes nothing (review: a tool checks this
    FIRST and changes the record only after the rest of the call is valid)."""
    if not on:
        return "", ""
    from ..agents.chat_delivery import report_chat_for

    # Review: a NEW chat's first turn reads its chat through the turn.
    chat = await asyncio.to_thread(report_chat_for, platform, ctx)
    return (chat, "") if chat else ("", CANNOT_TAKE_REPORTS)


async def _apply_report_here(platform: Any, kind: str, record_id: str, chat: str) -> str:
    """Point the record at ``chat`` ("" = Stop reporting). "" when done, else
    the sentence that says why not."""
    from ..agents.chat_delivery import set_report_target

    out = await asyncio.to_thread(set_report_target, platform.engine, kind, record_id, chat)
    return "" if out.get("ok") else str(out.get("why") or "That could not be changed.")


# ------------------------------------------------------------- workflows


def _wf_store(platform: Any) -> Any:
    from ..workflows.store import WorkflowStore

    return WorkflowStore(platform.engine)


def snap_workflow(platform: Any, name: str) -> dict[str, Any] | None:
    store = _wf_store(platform)
    rec = store.get(name)
    if rec is None:
        return None
    try:
        steps = json.loads(rec.steps_json or "[]")
    except ValueError:
        steps = []
    return {
        "name": rec.name,
        "description": rec.description or "",
        "steps": steps,
        "project_id": store.get_project_id(rec.name) or "",
        # H-1 review 2: an Undo of its removal brings it back Local only.
        **({"local_only": True} if getattr(rec, "local_only", False) is True else {}),
    }


def restore_workflow(platform: Any, name: str, prior: dict[str, Any] | None, now: str = "") -> str:
    store = _wf_store(platform)
    now = now or name
    if prior is None:
        store.remove(now)
        return f"undo: removed the workflow '{now}'"
    if now != name and store.get(name) is not None:
        # 40-b review 7: a rename's Undo moves the workflow back to its old
        # name, and a workflow saved under that name since is never written
        # over (``save`` upserts by name). Refused here too, for a row that
        # kept no ``left`` (before 40-b, or a fill that failed).
        raise RecordRefused(renamed_taken_words(name), renamed_taken_reason(name))
    if now != name and store.get(now) is not None:
        store.patch(now, new_name=name)
    # H-1 review 2: Local only comes back with it (only ever on: ``save``
    # never turns it off).
    store.save(name, prior.get("steps") or [], prior.get("description") or "", project_id=prior.get("project_id") or "",
               local_only=prior.get("local_only") is True)
    return f"undo: restored the workflow '{name}'"


def renamed_taken_words(old: str) -> str:
    """40-b review 7: the refusal of a rename's Undo while a workflow holds
    the old name again. One sentence; it claims nothing Iron Jarvis cannot
    know (never who saved it, never whether it is the same one). Pure."""
    return (
        f"A workflow named “{old}” is there now, so putting this one back under that name would write "
        "over it: it is left as it is."
    )


def renamed_taken_reason(old: str) -> str:
    """The same refusal, as Undo all's "Not put back" line says it. Pure."""
    return f"a workflow named “{old}” is there now, and putting this one back would write over it"


def _describe_workflow(w: dict[str, Any] | None) -> str | None:
    if w is None:
        return None
    from ..workflows.validate import count_steps, steps_words

    return steps_words(count_steps(w.get("steps") or [])) + (f" — {w['description']}" if w.get("description") else "")


def _describe_workflow_change(
    before: dict[str, Any] | None, after: dict[str, Any] | None
) -> tuple[str | None, str | None]:
    """A change card's old and new words. With the count of every step (the
    steps inside a box too, 09-b), a step moved into or out of a box leaves
    the count as it was: the card then says the steps changed, never the
    same words on both sides over a real change (09-b review)."""
    old, new = _describe_workflow(before), _describe_workflow(after)
    if (
        old is not None
        and old == new
        and (before or {}).get("steps") != (after or {}).get("steps")
    ):
        new = f"{new} (steps changed)"
    return old, new


# -------------------------------------------------------------- channels


def _d(platform: Any) -> Any:
    w = getattr(platform, "config_writer", None)
    return getattr(w, "d", None)


def snap_channel(platform: Any, name: str) -> dict[str, Any] | None:
    cfg = ((platform.config.comm or {}).get("channels") or {}).get(name)
    return copy.deepcopy(cfg) if isinstance(cfg, dict) else None


def apply_channel(platform: Any, name: str, cfg: dict[str, Any] | None) -> None:
    """Write one channel's stored config (``None`` removes it) to config.toml
    and to the live notifier. Vault secrets are NOT touched: an undo that
    brings a channel back finds its token where it left it."""
    from ..core.config import persist_config_values

    comm = dict(platform.config.comm or {})
    channels = dict(comm.get("channels") or {})
    old = channels.get(name)
    if cfg is None:
        channels.pop(name, None)
    else:
        channels[name] = cfg
    comm["channels"] = channels
    platform.config.comm = comm
    persist_config_values(platform.config.home, {"comm": comm})
    notifier = platform.notifier
    notifier.remove_channel(name)
    if cfg is not None:
        from ..comm import CHANNEL_TYPES, httpx_get, httpx_get_bytes, httpx_post, httpx_post_file

        ctype = cfg.get("type")
        if ctype in CHANNEL_TYPES:
            notifier.add_channel(
                name,
                CHANNEL_TYPES[ctype](cfg, http_post=httpx_post, http_get=httpx_get, secret_resolver=platform.secrets.get,
                                     http_get_bytes=httpx_get_bytes, http_post_file=httpx_post_file),
            )
    if "slack" in ((old or {}).get("type"), (cfg or {}).get("type")):
        d = _d(platform)
        rearm = getattr(d, "_live_rearm", None) or {}
        loop, fn = rearm.get("loop"), rearm.get("slack")
        if loop is not None and fn is not None:
            try:
                loop.call_soon_threadsafe(fn)
            except Exception:  # noqa: BLE001 — a re-arm hiccup never fails the write
                pass


def restore_channel(platform: Any, name: str, prior: dict[str, Any] | None) -> str:
    apply_channel(platform, name, copy.deepcopy(prior) if prior is not None else None)
    return f"undo: {'removed' if prior is None else 'restored'} the channel '{name}'"


#: v1.435.0 review (Wave 3 group H, item 7): ``channel_toggle`` snapshotted
#: the WHOLE destination (``snap_channel``) — a Discord or Slack destination's
#: webhook address, its credential, landed in the undo journal in plain text —
#: and its Undo put the whole destination back, re-adding one the user had
#: removed since. The switch changes two flags, so its record keeps only
#: those (no credential, nothing to encrypt) and its Undo puts only those
#: back, on the destination as it is then. Older journal rows keep the
#: ``channel`` kind and restore as before.
CHANNEL_MODE_KEYS = ("inbound_enabled", "chat_enabled")


def _mode_flags(mode: str) -> dict[str, bool]:
    return {"inbound_enabled": mode in ("two_way", "chat"), "chat_enabled": mode == "chat"}


def snap_channel_mode(platform: Any, name: str) -> dict[str, Any] | None:
    cfg = snap_channel(platform, name)
    if cfg is None:
        return None
    return {k: cfg[k] for k in CHANNEL_MODE_KEYS if k in cfg}


def restore_channel_mode(platform: Any, name: str, prior: dict[str, Any] | None, now: str = "") -> str:
    if not isinstance(prior, dict):
        raise RecordError("this change kept nothing to bring back")
    cfg = snap_channel(platform, name)
    if cfg is None:
        raise RecordError(f"The channel {name!r} was removed since, so its two-way setting can't be put back.")
    if now in ("two_way", "chat", "off") and any(
        bool(cfg.get(k)) != v for k, v in _mode_flags(now).items()
    ):
        raise RecordError(
            f"The channel {name!r}'s two-way setting was changed since, so this Undo would undo that too: "
            "change it on the Notifications page."
        )
    for k in CHANNEL_MODE_KEYS:
        if k in prior:
            cfg[k] = prior[k]
        else:
            cfg.pop(k, None)
    apply_channel(platform, name, cfg)
    return f"undo: restored the channel '{name}'"


def _describe_channel(c: dict[str, Any] | None) -> str | None:
    if c is None:
        return None
    bits = [str(c.get("type") or "channel")]
    if c.get("chat_enabled"):
        bits.append("two-way chat on")
    elif c.get("inbound_enabled"):
        bits.append("two-way on")
    else:
        bits.append("send only")
    return ", ".join(bits)


# ------------------------------------------------------------------ apps


def snap_app(platform: Any, connector_id: str) -> dict[str, Any] | None:
    for s in list(getattr(platform.config, "mcp_servers", None) or []):
        if isinstance(s, dict) and s.get("name") == connector_id:
            return copy.deepcopy(s)
    return None


def load_app(platform: Any, cfg: dict[str, Any]) -> int:
    """(Re)load one MCP pack's tools live. Returns how many registered.

    v1.355.0 (G44): through the one door's loader (mcp/pack_door.load_config):
    unregister AND close the old client (v1.342.0, lane D — a bare unregister
    left the pack's stdio child running until restart), then the loader boot
    uses, its failure kept on the load record."""
    from ..mcp.pack_door import load_config

    return load_config(platform, cfg)


def apply_app(platform: Any, connector_id: str, cfg: dict[str, Any] | None, *, load: bool = True) -> int:
    """Put an app's pack row in place (``cfg``) or take it away (``None``) —
    ``app_connect`` and its Undo. v1.355.0 (G44): through THE ONE DOOR
    (mcp/pack_door): a removal is ``remove_pack`` — the row, every vault row,
    the manifest (a later connect is a first load), the live tools AND their
    client, the live client and the load record — exactly what the Tools
    page's Delete and the Directory's Disconnect do. A row is put in place
    with ``install_config`` (it already names its vault rows: the secure card
    stores the token after this, and an Undo restores a prior row whose rows
    must stay), then loaded by :func:`load_app` unless ``load`` is False
    ("save only": the live tools are left as they are)."""
    from ..mcp.pack_door import PackDoorError, forget_legacy_refs, install_config, remove_pack

    if cfg is None:
        removed = snap_app(platform, connector_id)
        try:
            remove_pack(platform, connector_id)
        except PackDoorError:
            from ..mcp.tools import unload_pack_tools

            # Nothing saved under that name: still close anything live (v1.342.0).
            unload_pack_tools(platform.registry, connector_id)
        forget_legacy_refs(platform, connector_id, removed)
        return 0
    install_config(platform, cfg, load=False)
    return load_app(platform, cfg) if load else 0


#: v1.358.0: the card's state for an app whose pack loaded no tools — it did
#: not start, and the next start will not change that by itself.
NOT_STARTED_STATE = "saved, did not start"
#: How much of a load failure's own words reach the model.
_WHY_MAX = 240


def _why_not_started(connector_id: str, *, has_needs: bool = False) -> str:
    """": <the pack's own reason>." for an app whose pack loaded no tools —
    the load record's plain words (``mcp.tools.load_status``, masked when
    recorded), with where to see it. Never a secret, an env var or a vault
    name. "." plus where to look when nothing was recorded. Never raises."""
    from ..connectors.app_names import APPS_PLACE

    where = f" Its card in {APPS_PLACE} shows why."
    try:
        from ..mcp.tools import STATE_OK, load_status

        rec = dict(load_status(connector_id) or {})
    except Exception:  # noqa: BLE001
        rec = {}
    if rec.get("state") == STATE_OK:
        return ": it started but offered no tools." + where
    reason = " ".join(str(rec.get("reason") or "").split()).rstrip(". ")
    if not reason:
        # A setup the app needs is said right after (`_needs`); else where.
        return "." if has_needs else "." + where
    if len(reason) > _WHY_MAX:
        reason = reason[: _WHY_MAX - 1].rstrip() + "…"
    fix = " ".join(str(rec.get("fix") or "").split()).rstrip(". ")
    # A fix that points at the Tools page's own row ("its last output below")
    # means nothing in chat; the card says where instead.
    tail = f" To fix it: {fix}." if fix and "below" not in fix.lower() else where
    return f": {reason}." + tail


def restore_app(platform: Any, connector_id: str, prior: dict[str, Any] | None) -> str:
    apply_app(platform, connector_id, copy.deepcopy(prior) if prior is not None else None)
    return f"undo: {'disconnected' if prior is None else 'restored'} the app '{connector_id}'"


def app_waiting_for(platform: Any, connector_id: str) -> list[str]:
    """The LABELS of the app's required secrets the vault still has no value
    for (v1.351.0, G15) — Box takes two; the first card's save must not try
    the pack (it cannot start yet) nor call it broken. ``[]`` when nothing is
    missing, the app is unknown, or the vault cannot be read (the load is
    tried, as before). Never raises."""
    try:
        from ..connectors.catalog import get_connector
        from ..connectors.service import _secret_name

        conn = get_connector(connector_id)
        if conn is None:
            return []
        saved = snap_app(platform, connector_id) or {}
        missing: list[str] = []
        for f in conn.fields:
            if f.kind != "secret" or f.optional:
                continue
            # v1.355.0 (G44): the row the card writes (`_secret_name`) OR the
            # row a pack saved before v1.355.0 still names (`conn_<id>_<field>`).
            names = [_secret_name(conn.id, f.name), _field_ref(saved, conn, f.name)]
            if not any(n and platform.secrets.get(n) for n in names):
                missing.append(f.label)
        # v1.433.0 (Wave 1, A4): an argument the card collects is missing
        # while the saved row names its vault row and the vault holds nothing.
        arg_refs = dict(saved.get("arg_secrets") or {})
        for f in card_arg_fields(conn):
            if f.optional:
                continue
            ref = str(arg_refs.get(str(card_arg_index(conn, f))) or "")
            if ref and not platform.secrets.get(ref):
                missing.append(f.label)
        return missing
    except Exception:  # noqa: BLE001 — unknown = try the load
        return []


def _field_ref(cfg: dict[str, Any], conn: Any, field_name: str) -> str:
    """The vault NAME a saved app row reads ``field_name`` from: its
    ``env_secrets`` entry, or — for a remote card's token — ``auth.secret``.
    ``""`` when the row does not name one."""
    auth = cfg.get("auth") if isinstance(cfg.get("auth"), dict) else None
    if auth is not None and getattr(conn, "auth_field", "") == field_name and auth.get("secret"):
        return str(auth["secret"])
    return str(dict(cfg.get("env_secrets") or {}).get(field_name) or "")


def card_arg_fields(conn: Any) -> list[Any]:
    """The ARGUMENT fields the secure card collects instead of chat (v1.433.0,
    Wave 1 A4): an ``arg`` field whose name says it carries a credential
    (``mcp.secrets.is_secret_key`` — Postgres's ``connection``) and whose
    template argument is exactly its placeholder, so the vault can hold the
    whole argument (``arg_secrets``, put back at launch by
    ``mcp.secrets.resolve_args``). Never raises."""
    try:
        from ..mcp.secrets import is_secret_key

        args = list(getattr(conn, "args", None) or [])
        return [
            f for f in list(getattr(conn, "fields", None) or [])
            if f.kind == "arg" and is_secret_key(f.name) and f"<{f.name}>" in args
        ]
    except Exception:  # noqa: BLE001
        return []


def card_arg_index(conn: Any, f: Any) -> int:
    """The index of ``f``'s placeholder in ``conn``'s argument template."""
    return list(conn.args).index(f"<{f.name}>")


def card_fields(conn: Any) -> list[Any]:
    """Every field a secure card collects for ``conn``: its secret fields,
    then its credential-carrying argument fields, in catalog order — the one
    list ``app_connect`` names its cards from and ``credentials._resolve_app``
    resolves ``app.<id>[__FIELD]`` against."""
    cards = {id(f) for f in card_arg_fields(conn)}
    return [f for f in list(getattr(conn, "fields", None) or []) if f.kind == "secret" or id(f) in cards]


#: v1.433.0 (Wave 1, A4): a credential-carrying argument (a Postgres
#: connection string WITH its password) handed to app_connect.
CONNECTION_NOT_IN_CHAT = (
    "{label} for {name} holds a password, so it never goes through chat. Call app_connect for "
    "{id} again without `{field}` in values: a secure card asks the user for it."
)


def _card_arg_with_password(conn: Any, values: Any) -> Any:
    """The first card argument field whose value in ``values`` carries a
    credential (``mcp.secrets.split_args`` would hide it), or None."""
    if not isinstance(values, dict):
        return None
    from ..mcp.secrets import split_args

    for f in card_arg_fields(conn):
        val = str(values.get(f.name, "") or "").strip()
        if val and split_args([val])[1]:
            return f
    return None


def adopt_card_secrets(platform: Any, connector_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """A pack saved before v1.355.0 names its token ``conn_<id>_<field>``; the
    secure card (``app.<id>``) now writes the row the one door uses
    (``connectors.service._secret_name``). When the card's row HAS a value and
    the saved row still points elsewhere, point the row at the card's — so the
    token the user just pasted is the token the pack launches with (it was a
    silent no-op otherwise). Persisted, not loaded. Returns the row in force;
    never raises."""
    try:
        from ..connectors.catalog import get_connector
        from ..connectors.service import _secret_name

        conn = get_connector(connector_id)
        if conn is None:
            return cfg
        new = copy.deepcopy(cfg)
        changed = False
        for f in conn.fields:
            if f.kind != "secret":
                continue
            canonical = _secret_name(conn.id, f.name)
            current = _field_ref(new, conn, f.name)
            if not current or current == canonical or not platform.secrets.get(canonical):
                continue
            auth = new.get("auth") if isinstance(new.get("auth"), dict) else None
            if auth is not None and auth.get("secret") == current:
                auth["secret"] = canonical
            else:
                env_secrets = dict(new.get("env_secrets") or {})
                env_secrets[f.name] = canonical
                new["env_secrets"] = env_secrets
            changed = True
        # v1.433.0 (Wave 1, A4): an argument the card just stored (a Postgres
        # connection string) — a row connected from the Directory names its
        # own vault row (``mcp.<id>.arg.<i>``) or holds a plain argument; point
        # it at the card's row so the pack launches with what was pasted.
        from ..detections.redact import MASK

        for f in card_arg_fields(conn):
            canonical = _secret_name(conn.id, f.name)
            if not platform.secrets.get(canonical):
                continue
            idx = card_arg_index(conn, f)
            arg_refs = dict(new.get("arg_secrets") or {})
            args = list(new.get("args") or [])
            if arg_refs.get(str(idx)) == canonical or idx >= len(args):
                continue
            args[idx] = MASK
            arg_refs[str(idx)] = canonical
            new["args"] = args
            new["arg_secrets"] = arg_refs
            changed = True
        if not changed:
            return cfg
        from ..mcp.pack_door import install_config

        install_config(platform, new, load=False)
        return new
    except Exception:  # noqa: BLE001 — the row as it was still loads
        log.warning("app %s: could not adopt the card's token row", connector_id, exc_info=True)
        return cfg


def reload_app_after_secret(platform: Any, connector_id: str) -> dict[str, Any] | None:
    """A credential card saved an app's token: load the pack now if its config
    is waiting for it (best-effort; never raises).

    v1.351.0 (G15): answers what happened, so the card can say it —
    ``{"tools_loaded": N}`` and, when N is 0, ``"reason"`` (the load record's
    plain words, else what is known). ``None`` when the app has no saved pack
    to load (a key saved before ``app_connect`` ran)."""
    try:
        cfg = snap_app(platform, connector_id)
        if cfg is None:
            return None
        # v1.355.0 (G44): an older row is pointed at the row the card wrote.
        cfg = adopt_card_secrets(platform, connector_id, cfg)
        loaded = int(load_app(platform, cfg) or 0)
    except Exception:  # noqa: BLE001
        log.warning("app %s: reload after its credential failed", connector_id, exc_info=True)
        return {"tools_loaded": 0, "reason": "its tools could not be loaded"}
    out: dict[str, Any] = {"tools_loaded": loaded}
    if not loaded:
        reason = ""
        try:
            from ..detections.redact import mask
            from ..mcp.tools import load_status

            status = load_status(connector_id) or {}
            reason = mask(str(status.get("reason") or status.get("last_error") or ""))[:300]
        except Exception:  # noqa: BLE001
            reason = ""
        out["reason"] = reason or "it started but listed no tools"
    return out


def _dt(v: Any) -> Any:
    """An ISO string from a snapshot back to a datetime (None stays None)."""
    from datetime import datetime

    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v))
    except ValueError:
        return None


# -------------------------------------------------------------- webhooks


def _wh_row(db: Any, slug: str) -> Any:
    from sqlmodel import select

    from ..webhooks.models import WebhookRecord

    return db.exec(select(WebhookRecord).where(WebhookRecord.slug == slug)).first()


def snap_webhook(platform: Any, slug: str) -> dict[str, Any] | None:
    from ..core.db import session_scope

    with session_scope(platform.engine) as db:
        rec = _wh_row(db, slug)
        if rec is None:
            return None
        try:
            types = json.loads(rec.event_types_json or "[]")
        except ValueError:
            types = []
        return {
            "id": rec.id,
            "slug": rec.slug,
            "direction": rec.direction or "inbound",
            "target_url": rec.target_url or "",
            "secret_name": rec.secret_name or "",
            "event_types": types if isinstance(types, list) else [],
            "enabled": bool(rec.enabled),
            "created_at": _iso(rec.created_at),
        }


def _inbound_handler(platform: Any, slug: str) -> Any:
    """The live handler an inbound webhook answers with — the same body the
    ``webhook_add`` tool and ``POST /webhooks`` install: publish
    ``webhook.received`` and fire any bound reflex rule."""

    async def handler(body: Any, _slug: str = slug) -> dict[str, Any]:
        await platform.event_bus.publish("webhook.received", {"slug": _slug, "body": body})
        fired: list[Any] = []
        router = getattr(platform, "reflex_router", None)
        if router is not None:
            # Leap 05-a (review): through the start hub, the ONE entry every
            # start goes through (its waiters see it), the same call as before.
            from ..triggers.starts import hub_for

            try:
                fired = await hub_for(router).signal("webhook", fields={"slug": _slug, "body": body})
            except Exception:  # noqa: BLE001 — never break the ack
                pass
        from ..reflex.router import summarize_fires

        return {"ok": True, **summarize_fires(fired)}

    return handler


def _sync_inbound(platform: Any, slug: str, enabled: bool, secret_name: str) -> None:
    """Make the live inbound handler match the row. The store has no "pause"
    verb (``unregister`` deletes the row), and dispatch answers from the live
    handler — so a paused inbound webhook is a row with ``enabled=False`` and
    no handler, exactly what a restart's ``rehydrate`` leaves for it."""
    inb = platform.inbound_webhooks
    if enabled:
        secret = platform.secrets.get(secret_name) if secret_name else None
        inb.register(slug, _inbound_handler(platform, slug), secret=secret, secret_name=secret_name or None)
    else:
        getattr(inb, "_handlers", {}).pop(slug, None)


def _write_webhook(platform: Any, s: dict[str, Any]) -> None:
    """Write one webhook row exactly as ``s`` describes it (id and creation
    time kept when the row is recreated)."""
    from ..core.db import session_scope
    from ..webhooks.models import WebhookRecord

    with session_scope(platform.engine) as db:
        row = _wh_row(db, s["slug"])
        if row is None:
            row = WebhookRecord(id=s.get("id") or new_id("whk"), slug=s["slug"])
            created = _dt(s.get("created_at"))
            if created is not None:
                row.created_at = created
        row.direction = s.get("direction") or "inbound"
        row.target_url = s.get("target_url") or ""
        row.secret_name = s.get("secret_name") or ""
        row.event_types_json = json.dumps(list(s.get("event_types") or []))
        row.enabled = bool(s.get("enabled", True))
        db.add(row)
        db.commit()


def remove_webhook(platform: Any, slug: str, direction: str) -> None:
    """``DELETE /webhooks/{slug}``'s removal: the store of its direction drops
    the row and the live handler / secret cache; the vault is left alone."""
    if direction == "outbound":
        platform.outbound_webhooks.unregister(slug)
    else:
        platform.inbound_webhooks.unregister(slug)


def apply_webhook_update(
    platform: Any, before: dict[str, Any], *, url: str | None, types: list[str] | None, enabled: bool | None
) -> None:
    """Change an outbound target / event types through the store's own
    ``register`` (the SSRF check and the empty-types refusal ``POST
    /webhooks`` runs), then the enabled flag on the row + the live handler."""
    slug = before["slug"]
    if url is not None or types is not None:
        sn = before.get("secret_name") or ""
        secret = platform.secrets.get(sn) if sn else None
        platform.outbound_webhooks.register(
            slug,
            url if url is not None else before.get("target_url") or "",
            list(types) if types is not None else list(before.get("event_types") or []),
            secret=secret,
            secret_name=sn or None,
        )
    if enabled is not None:
        now = snap_webhook(platform, slug) or before
        _write_webhook(platform, {**now, "enabled": enabled})
        if now.get("direction") != "outbound":
            _sync_inbound(platform, slug, enabled, now.get("secret_name") or "")


def restore_webhook(platform: Any, slug: str, prior: dict[str, Any] | None) -> str:
    cur = snap_webhook(platform, slug)
    if prior is None:
        if cur is not None:
            remove_webhook(platform, slug, cur["direction"])
        else:
            getattr(platform.inbound_webhooks, "_handlers", {}).pop(slug, None)
        return f"undo: removed the webhook '{slug}'"
    _write_webhook(platform, prior)
    if prior.get("direction") == "outbound":
        # A direction flipped by a re-register leaves no inbound handler behind.
        getattr(platform.inbound_webhooks, "_handlers", {}).pop(slug, None)
    else:
        _sync_inbound(platform, slug, bool(prior.get("enabled", True)), prior.get("secret_name") or "")
    return f"undo: {'recreated' if cur is None else 'restored'} the webhook '{slug}'"


def _webhook_host_only(url: Any) -> str:
    """A webhook address as the card, the ledger and the model see it: its
    host only (fourth fix plan PG1, D6 — the path can be its own secret)."""
    from urllib.parse import urlsplit

    text = str(url or "").strip()
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
    except ValueError:
        return "another address"
    if not host:
        return "another address" if text else ""
    return f"{parts.scheme}://{host}/…" if parts.scheme else host


def _describe_webhook(w: dict[str, Any] | None) -> str | None:
    if w is None:
        return None
    if w.get("direction") == "outbound":
        types = ", ".join(str(t) for t in w.get("event_types") or []) or "no events"
        # Fourth fix plan PG1 (D6): the host only, never the full address.
        try:
            from urllib.parse import urlsplit

            host = urlsplit(str(w.get("target_url") or "")).hostname or "another address"
        except ValueError:
            host = "another address"
        text = f"sends {types} to {host}"
    else:
        text = "receives calls"
    return text + ("" if w.get("enabled", True) else " (paused)")


# ------------------------------------------------------------- sentinels


def _rule_owns(platform: Any, name: str) -> str:
    """Leap 05-a (review): the refusal when watcher ``name`` is a file rule's
    own (``triggers/starts.rule_owns_words``), else "". BLOCKING."""
    from ..triggers.starts import rule_owns_words

    return rule_owns_words(platform, platform.sentinels.get(name))


def snap_sentinel(platform: Any, name: str) -> dict[str, Any] | None:
    rec = platform.sentinels.get(name)
    if rec is None:
        return None
    return {
        "id": rec.id,
        "name": rec.name,
        "kind": rec.kind,
        "config": rec.decoded_config(),
        "task": rec.task or "",
        "agent_type": rec.agent_type or "builder",
        "risk": rec.risk or "low",
        "enabled": bool(rec.enabled),
        "created_at": _iso(rec.created_at),
        "last_checked_at": _iso(rec.last_checked_at),
        "last_state": rec.decoded_state(),
        "last_error": rec.last_error,
        # Idea 39 (39-a): where it reports, so an Undo puts it back.
        "chat_thread_id": str(getattr(rec, "chat_thread_id", "") or ""),
        # Leap 05-a (review): a rule's own watcher comes back as the rule's.
        "mode": str(getattr(rec, "mode", "") or "suggest"),
        "rule_id": str(getattr(rec, "rule_id", "") or ""),
        # H-1 review 2: an Undo of its removal brings it back Local only.
        **({"local_only": True} if getattr(rec, "local_only", False) is True else {}),
    }


def restore_sentinel(platform: Any, name: str, prior: dict[str, Any] | None) -> str:
    """A created sentinel is removed; a changed one gets its settings back
    (its watch memory is left as it is — what it has seen since is real); a
    removed one is recreated WITH its memory, so it does not re-fire for
    changes it had already reported."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..sentinels.models import SentinelRecord

    svc = platform.sentinels
    if prior is None:
        svc.remove(name)
        return f"undo: removed the sentinel '{name}'"
    with session_scope(svc.engine) as db:
        row = db.exec(select(SentinelRecord).where(SentinelRecord.name == name)).first()
        recreated = row is None
        if row is None:
            row = SentinelRecord(id=prior.get("id") or new_id("sentinel"), name=name)
            created = _dt(prior.get("created_at"))
            if created is not None:
                row.created_at = created
            row.last_checked_at = _dt(prior.get("last_checked_at"))
            row.last_state_json = json.dumps(prior.get("last_state") or {}, default=str)
            row.last_error = prior.get("last_error")
        row.kind = prior.get("kind") or "file"
        row.config_json = json.dumps(prior.get("config") or {}, default=str)
        row.task = prior.get("task") or ""
        row.agent_type = prior.get("agent_type") or "builder"
        row.risk = prior.get("risk") or "low"
        row.enabled = bool(prior.get("enabled", True))
        if prior.get("local_only") is True:
            row.local_only = True  # H-1 review 2: only ever on
        if "mode" in prior:
            # Leap 05-a (review): a rule's own watcher stays the rule's.
            row.mode = str(prior.get("mode") or "suggest")
            row.rule_id = str(prior.get("rule_id") or "")
        db.add(row)
        db.commit()
        row_id = row.id
    _restore_report_target(platform, "watcher", row_id, prior, always=recreated)
    return f"undo: {'recreated' if recreated else 'restored'} the sentinel '{name}'"


def _describe_sentinel(s: dict[str, Any] | None) -> str | None:
    if s is None:
        return None
    where = (s.get("config") or {}).get("path") or s.get("kind")
    return f"watches {where}" + ("" if s.get("enabled", True) else " (paused)") + _reports_words(s)


# ----------------------------------------------------------------- goals

#: The goal fields a change (and its Undo) touches; the budget COUNTERS are
#: the autonomy loop's running totals and are only put back on a recreate.
_GOAL_FIELDS = ("text", "source", "category", "priority", "autonomy_level", "status", "action_budget", "spend_budget")
GOAL_STATUSES = ("active", "paused", "done", "abandoned")


def snap_goal(platform: Any, goal_id: str) -> dict[str, Any] | None:
    rec = platform.intent.get_goal(goal_id)
    if rec is None:
        return None
    out = {f: getattr(rec, f) for f in _GOAL_FIELDS}
    out.update(
        id=rec.id,
        actions_taken=int(rec.actions_taken or 0),
        tokens_spent=int(rec.tokens_spent or 0),
        last_acted_at=_iso(rec.last_acted_at),
        created_at=_iso(rec.created_at),
    )
    if getattr(rec, "local_only", False) is True:
        out["local_only"] = True  # H-1 review 2: an Undo brings it back Local only
    return out


def resolve_goal(platform: Any, ref: str) -> str:
    """A goal's id from its id or its exact text (case-insensitive, unique).
    Blocking. "" when nothing (or more than one goal) matches."""
    ref = (ref or "").strip()
    if not ref:
        return ""
    if platform.intent.get_goal(ref) is not None:
        return ref
    hits = [g.id for g in platform.intent.list_goals() if (g.text or "").strip().casefold() == ref.casefold()]
    return hits[0] if len(hits) == 1 else ""


def restore_goal(platform: Any, goal_id: str, prior: dict[str, Any] | None) -> str:
    """A created goal is removed — the goal engine has no delete, so the row
    goes directly; if the autonomy loop already proposed work for it, the
    goal is ABANDONED instead (its proposals keep their goal). A changed goal
    gets its fields back."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..motivation.models import GoalRecord, ProposalRecord

    with session_scope(platform.engine) as db:
        row = db.get(GoalRecord, goal_id)
        if prior is None:
            if row is None:
                return "undo: the goal was already gone"
            text = row.text
            if db.exec(select(ProposalRecord).where(ProposalRecord.goal_id == goal_id)).first() is not None:
                row.status = "abandoned"
                db.add(row)
                db.commit()
                return f"undo: abandoned the goal '{text}' (it already had suggestions)"
            db.delete(row)
            db.commit()
            return f"undo: removed the goal '{text}'"
        recreated = row is None
        if row is None:
            row = GoalRecord(id=goal_id)
            row.actions_taken = int(prior.get("actions_taken") or 0)
            row.tokens_spent = int(prior.get("tokens_spent") or 0)
            row.last_acted_at = _dt(prior.get("last_acted_at"))
            created = _dt(prior.get("created_at"))
            if created is not None:
                row.created_at = created
        for f in _GOAL_FIELDS:
            if f in prior:
                setattr(row, f, prior[f])
        if prior.get("local_only") is True:
            row.local_only = True  # H-1 review 2: only ever on
        db.add(row)
        db.commit()
        return f"undo: {'recreated' if recreated else 'restored'} the goal '{prior.get('text')}'"


def _describe_goal(g: dict[str, Any] | None) -> str | None:
    if g is None:
        return None
    return f"{g.get('status')}, {g.get('autonomy_level')}, priority {g.get('priority')}"


# ----------------------------------------------------------- reflex rules

#: The fields a rule change (and its Undo) touches; the fire bookkeeping is
#: only put back on a recreate.
_REFLEX_FIELDS = (
    "name", "source", "match", "action", "target", "task_template", "project_id", "enabled",
    # Leap 05-a: a file rule's folder or a download rule's site, who does the
    # work, where, the chat it reports to, and its hourly limit.
    "start_json", "agent_name", "workspace_root", "chat_thread_id", "max_fires_per_hour",
    # 10-c: "Send its files to my phone" (an Undo puts it back as it was).
    "send_files",
)


def validate_reflex(source: str, match: str, action: str, target: str) -> str:
    """``POST /reflex/rules``'s checks, word for word (routes/reflex.py
    ``add_reflex_rule``) — "" when the rule is acceptable."""
    from ..reflex.models import REFLEX_ACTIONS, REFLEX_SOURCES

    if source not in REFLEX_SOURCES:
        return f"source must be one of {REFLEX_SOURCES}"
    if action not in REFLEX_ACTIONS:
        return f"action must be one of {REFLEX_ACTIONS}"
    if source == "webhook" and not match.strip():
        return "a webhook rule needs a webhook slug in `match`"
    if action in ("workflow", "remote_agent") and not target.strip():
        return f"a '{action}' action needs a `target` (the workflow/agent name)"
    return ""


#: Leap 05-a: a file rule with no folder, in words.
FILE_RULE_NEEDS_FOLDER = "A rule that starts when a file lands needs the folder to watch (`path`)."


def sync_rule_watcher(platform: Any, rule_id: str) -> str:
    """Leap 05-a: a FILE rule has exactly one watcher of its folder (made,
    or brought in line with the rule's folder and pattern); any other rule
    has none. "" when done, else the refusal in words. BLOCKING."""
    from ..triggers import starts as _starts

    rule = platform.reflex.get(rule_id)
    if rule is None or rule.source != "file":
        _starts.remove_file_watcher(platform, rule_id)
        return ""
    have = _starts.watcher_for_rule(platform, rule_id)
    start = rule.decoded_start()
    path = str(start.get("path") or "").strip()
    glob = str(start.get("glob") or "").strip()
    try:
        if have is None:
            _starts.ensure_file_watcher(platform, rule)
        else:
            cfg = have.decoded_config()
            if str(cfg.get("path") or "") != path or str(cfg.get("glob") or "") != glob:
                # A new folder or pattern starts a new baseline, taken NOW
                # (review: a file dropped right after the change starts it).
                _starts.take_baseline(platform, platform.sentinels.update(have.name, path=path, glob=glob))
    except ValueError as exc:
        return str(exc)
    return ""


def rearm_folder_watching(platform: Any) -> None:
    """Leap 05-a: the watch loop runs for a file rule even while suggestion
    watchers are off: re-arm it now (on the daemon's loop) after a file
    rule is made, changed or removed. Never raises."""
    try:
        d = _d(platform)
        rearm = getattr(d, "_live_rearm", None) or {}
        loop, fn = rearm.get("loop"), rearm.get("sentinels")
        if loop is not None and fn is not None:
            loop.call_soon_threadsafe(fn)
    except Exception:  # noqa: BLE001 — the next start re-arms it
        pass


def snap_reflex(platform: Any, rule_id: str) -> dict[str, Any] | None:
    r = platform.reflex.get(rule_id)
    if r is None:
        return None
    out = {f: getattr(r, f, None) for f in _REFLEX_FIELDS}
    out.update(
        id=r.id,
        created_at=_iso(r.created_at),
        last_fired_at=_iso(r.last_fired_at),
        fire_count=int(r.fire_count or 0),
        last_error=r.last_error,
        last_result=r.last_result,
        # Leap 05-a (review): a rule that paused itself. The card's words
        # read it, and an Undo puts it back (the Undo of a resume, of a
        # remove); an Undo never lifts a pause (only Resume does).
        paused_at=_iso(getattr(r, "paused_at", None)),
        paused_reason=getattr(r, "paused_reason", None) if getattr(r, "paused_at", None) else None,
        # Leap 06-c: how it waits to be kept (put back by a recreate, and by
        # the Undo of Keep it without rehearsing).
        mode=_mode_norm(getattr(r, "mode", None)),
    )
    if getattr(r, "local_only", False) is True:
        out["local_only"] = True  # H-1 review 2: an Undo brings it back Local only
    return out


def _mode_norm(value: Any) -> str:
    from ..tools.rehearse_first import norm

    return norm(value)


def resolve_reflex(platform: Any, ref: str) -> str:
    """A rule's id from its id or its exact name (unique). Blocking."""
    ref = (ref or "").strip()
    if not ref:
        return ""
    if platform.reflex.get(ref) is not None:
        return ref
    hits = [r.id for r in platform.reflex.list() if (r.name or "").strip().casefold() == ref.casefold()]
    return hits[0] if len(hits) == 1 else ""


def restore_reflex(platform: Any, rule_id: str, prior: dict[str, Any] | None) -> str:
    from ..core.db import session_scope
    from ..reflex.models import ReflexRule

    store = platform.reflex
    if prior is None:
        # Leap 05-a: removing the rule removes its watcher (the store's hook).
        store.remove(rule_id)
        rearm_folder_watching(platform)
        return f"undo: removed the rule '{rule_id}'"
    with session_scope(store.engine) as db:
        row = db.get(ReflexRule, rule_id)
        recreated = row is None
        if row is None:
            row = ReflexRule(id=rule_id)
            created = _dt(prior.get("created_at"))
            if created is not None:
                row.created_at = created
            row.last_fired_at = _dt(prior.get("last_fired_at"))
            row.fire_count = int(prior.get("fire_count") or 0)
            row.last_error = prior.get("last_error")
            row.last_result = prior.get("last_result")
            # Leap 06-c: a rule brought back waits as it did (a snapshot from
            # before 06-c ran for real).
            row.mode = _mode_norm(prior.get("mode"))
        for f in _REFLEX_FIELDS:
            if f == "chat_thread_id" and not recreated:
                # Idea 39's rule: an Undo of a change never re-points reports
                # the user stopped since (only a recreate puts the chat back).
                continue
            if f in prior:
                setattr(row, f, prior[f])
        if prior.get("local_only") is True:
            row.local_only = True  # H-1 review 2: only ever on
        # Leap 05-a (review): a rule that had paused itself is paused again,
        # as it was (the Undo of "resume it", of its removal). A snapshot
        # with no pause leaves the rule's pause as it is now: an Undo never
        # lifts a pause that came later (only Resume does).
        paused_again = False
        paused_at = _dt(prior.get("paused_at"))
        if paused_at is not None and row.paused_at is None:
            from ..reflex.store import pause_words

            row.paused_at = paused_at
            row.paused_reason = prior.get("paused_reason") or pause_words(row.max_fires_per_hour)
            paused_again = bool(row.enabled)
        db.add(row)
        db.commit()
    from ..tools.rehearse_first import MODE_CHANGE_MARK, set_mode

    if not recreated and prior.get(MODE_CHANGE_MARK):
        # Leap 06-c: the Undo of Keep it without rehearsing, through the
        # mode's one writer.
        set_mode(store.engine, "rule", rule_id, str(prior.get("mode") or ""))
    # Leap 05-a: a file rule brought back has its watcher back (a fresh
    # baseline: files that landed meanwhile are left alone).
    problem = sync_rule_watcher(platform, rule_id)
    rearm_folder_watching(platform)
    tail = " (it is paused again, as it was: Resume starts it)" if paused_again else ""
    tail += f" (its folder could not be watched: {problem})" if problem else ""
    return f"undo: {'recreated' if recreated else 'restored'} the rule '{prior.get('name') or rule_id}'{tail}"


def _describe_reflex(r: dict[str, Any] | None) -> str | None:
    if r is None:
        return None
    if r.get("enabled", True) and r.get("paused_reason"):
        # Leap 05-a (review): a rule that paused itself says so on the card.
        base = _describe_reflex({**r, "paused_reason": None}) or ""
        return f"{base} (paused itself)"
    from ..reflex.models import sends_files

    if sends_files(r):
        # 10-c: the card says where its files go (review 2: only a rule that
        # runs an agent sends them).
        return f"{_describe_reflex({**r, 'send_files': False}) or ''} · sends its files to your phone"
    if r.get("source") in ("file", "download", "run_ended"):
        # Leap 05-a: the card's own first line (its When, in words); 05-b
        # too: "When the schedule “Nightly report” fails".
        from ..reflex.models import ReflexRule
        from ..triggers.starts import describe

        try:
            probe = ReflexRule(**{k: r.get(k) for k in ("source", "match", "start_json") if r.get(k) is not None})
            when = describe(probe)["when_words"].split(". ")[0].rstrip(".")
        except Exception:  # noqa: BLE001
            when = f"on a {r.get('source')}"
        act = "an agent does the task" if r.get("action") == "session" else f"{r.get('action')} {r.get('target')}".strip()
        return f"{when} → {act}" + ("" if r.get("enabled", True) else " (off)")
    on = f"{r.get('source')} '{r.get('match')}'" if r.get("match") else f"any {r.get('source')} signal"
    act = f"{r.get('action')} {r.get('target')}".strip()
    return f"on {on} → {act}" + ("" if r.get("enabled", True) else " (off)")


# -------------------------------------------------------- standing grants


def snap_grant(platform: Any, grant_id: str) -> dict[str, Any] | None:
    rec = platform.grants.get(grant_id)
    if rec is None:
        return None
    return {
        "id": rec.id,
        "scope_kind": rec.scope_kind,
        "scope_id": rec.scope_id,
        "tool": rec.tool,
        "args_hash": rec.args_hash,
        "label": rec.label,
        "created_by": rec.created_by,
        "created_at": _iso(rec.created_at),
        "expires_at": _iso(rec.expires_at),
        "revoked_at": _iso(rec.revoked_at),
        "uses": int(rec.uses or 0),
        "last_used_at": _iso(rec.last_used_at),
    }


def resolve_grant(platform: Any, ref: str) -> tuple[str, str]:
    """``(grant_id, problem)`` from a grant id or a tool name. A tool with
    several live grants is a problem that lists them, so the next call can
    name one. Blocking."""
    ref = (ref or "").strip()
    if not ref:
        return "", "Say which always-allow to take back: its id or its tool."
    store = platform.grants
    if store.get(ref) is not None:
        return ref, ""
    live = [g for g in store.list() if g.tool == ref]
    if not live:
        # v1.505.0 (north-star 5.2, D10): "take back the always-allow on the
        # rent-list schedule" — a schedule's or a workflow's own grants, by
        # the name its row shows.
        live = [
            g for g in store.list()
            if g.scope_kind in ("schedule", "workflow") and g.scope_id == ref
        ]
    if not live:
        # Leap 05-a: a rule's own grants, by the rule's id or its name (a
        # rule's grants are kept on its id: two rules may share a name).
        rule_ids = {ref} | {
            r.id for r in platform.reflex.list() if (r.name or "").strip().casefold() == ref.casefold()
        }
        live = [g for g in store.list() if g.scope_kind == "rule" and g.scope_id in rule_ids]
    if len(live) == 1:
        return live[0].id, ""
    if not live:
        return "", f"There is no always-allow for {ref!r}."
    rows = "; ".join(f"{g.id} — {g.label} ({g.scope_kind})" for g in live[:10])
    return "", f"{len(live)} always-allows match {ref!r}; name one by id: {rows}"


def restore_grant(platform: Any, grant_id: str, prior: dict[str, Any] | None) -> str:
    """Put a revoked grant back as it was (un-revoke): the row's
    ``revoked_at`` returns to its prior value and the store's in-memory live
    view is re-read, so the next identical call is covered again."""
    from ..core.db import session_scope
    from ..core.grants import StandingGrantRecord

    store = platform.grants
    if prior is None:
        store.revoke(grant_id)
        return f"undo: took back the always-allow '{grant_id}'"
    with session_scope(store.engine) as db:
        row = db.get(StandingGrantRecord, grant_id)
        if row is None:
            row = StandingGrantRecord(id=grant_id)
            for f in ("scope_kind", "scope_id", "tool", "args_hash", "label", "created_by"):
                setattr(row, f, prior.get(f) or "")
            row.created_at = _dt(prior.get("created_at")) or row.created_at
            row.expires_at = _dt(prior.get("expires_at"))
            row.uses = int(prior.get("uses") or 0)
            row.last_used_at = _dt(prior.get("last_used_at"))
        row.revoked_at = _dt(prior.get("revoked_at"))
        db.add(row)
        db.commit()
    store.refresh()
    return f"undo: restored the always-allow '{prior.get('label') or grant_id}'"


# ---------------------------------------------------------------- dispatch


def _hist() -> Any:
    """``settings.records_history`` (v1.435.0) — imported when used: it
    imports this module."""
    from . import records_history

    return records_history


_SNAP = {
    "schedule": snap_schedule,
    "workflow": snap_workflow,
    "channel": snap_channel,
    "channel_mode": snap_channel_mode,
    "app": snap_app,
    "webhook": snap_webhook,
    "sentinel": snap_sentinel,
    "goal": snap_goal,
    "reflex": snap_reflex,
    "grant": snap_grant,
    "project": lambda p, n: _rp().snap_project(p, n),
    "agent": lambda p, n: _rp().snap_agent(p, n),
    # v1.435.0 (Wave 3 group I): goals from chat and Local only for a chat.
    "goal_contract": lambda p, n: _hist().snap_goal_contract(p, n),
    "chat_local_only": lambda p, n: _hist().snap_chat_local_only(p, n),
    # v1.438.0 (Wave 4 group C): a kept preference or lesson, and a persona.
    "preference": lambda p, n: _self().snap_preference(p, n),
    "persona": lambda p, n: _self().snap_persona(p, n),
    # v1.499.0 (leap 3 Phase 3): one of the owner's clients.
    "client": lambda p, n: _rc().snap_client(p, n),
}


def _rc() -> Any:
    """``settings.records_clients`` (v1.499.0) — imported when used: it
    builds on this module."""
    from . import records_clients

    return records_clients


def _self() -> Any:
    """``settings.records_self`` (v1.438.0) — imported when used: it builds
    on this module."""
    from . import records_self

    return records_self


def _rp() -> Any:
    """v1.435.0 (Wave 3 group G): projects and the user's own agents live in
    ``settings.records_projects`` (imported late — it builds on this module)."""
    from . import records_projects

    return records_projects
def _apps_snap(kind: str) -> Any:
    def _snap(platform: Any, name: str) -> dict[str, Any] | None:
        from .records_apps import SNAP

        return SNAP[kind](platform, name)

    return _snap


#: v1.435.0 (Wave 3 group H): a removed app, a removed destination, a
#: destination's alerts (settings/records_apps).
_APPS_KINDS = ("app_removed", "destination_removed", "destination_alerts", "app_switched")
_SNAP.update({k: _apps_snap(k) for k in _APPS_KINDS})


def _rb() -> Any:
    """v1.438.0 (Wave 4 group A): night tasks and a folder's coding settings
    live in ``settings.records_build`` (imported late — it builds on this
    module)."""
    from . import records_build

    return records_build


#: v1.438.0 (Wave 4 group A): a night task, tonight's order, a folder's
#: coding defaults and its coding team (settings/records_build).
_BUILD_KINDS = ("night_task", "night_order", "build_defaults", "build_team", "build_checks", "pr_comments_quiet",
                "night_room", "night_issues", "night_answer", "session_sealed")
_SNAP.update({k: (lambda kind: lambda p, n: _rb().SNAP[kind](p, n))(k) for k in _BUILD_KINDS})
def _conn_snap(kind: str) -> Any:
    def _snap(platform: Any, name: str) -> Any:
        from .records_connections import SNAP

        return SNAP[kind](platform, name)

    return _snap


#: v1.438.0 (Wave 4 group B): a model server, the default model, a removed
#: server, an Iron-Proxy account, a memory base (settings/records_connections).
_CONN_KINDS = ("model_server", "model_default", "model_server_removed", "account", "memory_base")
_SNAP.update({k: _conn_snap(k) for k in _CONN_KINDS})


def _tools_snap(kind: str) -> Any:
    def _snap(platform: Any, name: str) -> Any:
        from .records_tools import SNAP

        return SNAP[kind](platform, name)

    return _snap


#: v1.448.0 (Wave A item 4): a tool server and a web service
#: (settings/records_tools) — both creates (nothing to snapshot before).
_TOOLS_KINDS = ("tool_server", "web_service")
_SNAP.update({k: _tools_snap(k) for k in _TOOLS_KINDS})


def _page_snap_custom_tool(platform: Any, name: str) -> Any:
    from .page_records import snap_custom_tool

    return snap_custom_tool(platform, name)


#: v1.504.0 (north-star plan 4.8): a custom tool removed on its page
#: (settings/page_records).
_SNAP["custom_tool"] = _page_snap_custom_tool


def _peers_snap(platform: Any, name: str) -> Any:
    from .records_peers import snap

    return snap(platform, name)


#: Next leaps 41-a: what a paired computer may do here (settings/records_peers).
_SNAP["peer_allows"] = _peers_snap


def _app_tasks_snap(platform: Any, name: str) -> Any:
    from .records_app_tasks import snap

    return snap(platform, name)


#: Next leaps 44-a: whether another app may hand Jarvis tasks
#: (settings/records_app_tasks).
_SNAP["app_tasks"] = _app_tasks_snap


def _desktop_program_snap(platform: Any, name: str) -> Any:
    from .records_desktop import snap

    return snap(platform, name)


def _phone_snap(platform: Any, name: str) -> Any:
    from .records_phone import snap

    return snap(platform, name)


#: Next leaps 35-a: what Jarvis may read in a program (settings/records_desktop).
_SNAP["desktop_program"] = _desktop_program_snap

#: Next leaps 11-a: which paired phones may open Iron Jarvis
#: (settings/records_phone).
_SNAP["phone"] = _phone_snap


def _memory_fix_snap(platform: Any, name: str) -> Any:
    from .records_memory import snap

    return snap(platform, name)


#: Next leaps 15-b: That's wrong (settings/records_memory, memory/fix).
_SNAP["memory_fix"] = _memory_fix_snap


# ---------------------------------------------------------------------------
# NEXT LEAPS 40-b REVIEW 3: a record's Undo never writes over a change made
# since. The kinds below have an Undo that writes the record back as the
# snapshot had it, and a page that edits them with no journal row of its own
# (Schedules, Workflows, Watchers, Rules…), so only what the record holds can
# tell a change made since. Once the call WORKED, the registry's ledger job
# adds ``left`` to its row (:func:`settle_left`): a fingerprint (sha256) of
# the fields that Undo writes back, as the change left them; never a value.
# :func:`restore` refuses by the record's name when they hold something else
# now. A row without ``left`` (written before, or by a call that failed) is
# put back as before. The other record kinds check a change made since in
# their own restore (channel_mode, the destination's alerts, an app's switch,
# projects, agents, preferences, personas, clients, the build, connections and
# tools records, a paired computer, another app's tasks).
# ---------------------------------------------------------------------------

#: The fields each kind's Undo writes back over the record as it is (a create's
#: Undo removes the whole record; a removal's recreates it). Running
#: bookkeeping — ids, dates, a watcher's last check, a rule's fire count, a
#: goal's counters, an always-allow's uses — is never compared: an Undo of a
#: change never writes it over a later value.
_LEFT_FIELDS: dict[str, tuple[str, ...]] = {
    "schedule": ("trigger_type", "cron", "run_at", "interval_seconds", "kind", "payload", "enabled", "resume_at"),
    "workflow": ("description", "steps", "project_id", "local_only"),
    "webhook": ("direction", "target_url", "secret_name", "event_types", "enabled"),
    "sentinel": ("kind", "config", "task", "agent_type", "risk", "enabled", "local_only", "mode", "rule_id"),
    "goal": (*_GOAL_FIELDS, "local_only"),
    # Idea 39's rule: a rule's Undo never writes its reports back.
    "reflex": (*(f for f in _REFLEX_FIELDS if f != "chat_thread_id"), "local_only"),
    "grant": ("revoked_at",),
    # A goal from chat's Undo puts back its state and budget (never its books);
    # a change to what wakes it or when it tells: those two (``_left_view``).
    "goal_contract": ("state", "budget_json"),
}

#: The kinds whose Undo writes the WHOLE stored row back, less these keys:
#: an app's sign-in (found when it is turned on, never an edit), a
#: destination's address (a key: its own card's change, with its own Undo)
#: and its last Send test's result (``POST /comm/channels/{name}/test``
#: writes it on the row: bookkeeping, never the person's change; the
#: Notifications page's ``_NOT_CARRIED`` treats it the same way).
_LEFT_WHOLE: dict[str, tuple[str, ...]] = {
    "app": ("auth",),
    "channel": ("webhook_url", "webhook_url_secret", "last_test_ok", "last_test_at"),
}

#: The kinds whose Undo of a ``report_here`` change (its snapshot is marked)
#: puts back the chat they report to; any other change's Undo leaves it.
_LEFT_REPORTS = frozenset({"schedule", "sentinel", "goal_contract"})

#: The row's key for the fingerprint.
LEFT_KEY = "left"
#: The row's key for the NAME of a record the change made (a rule or a goal
#: is keyed by its id), so a refusal names it even once it is gone. A name,
#: never a value.
LEFT_NAME_KEY = "left_name"
#: What an Undo answers when the record already holds what it would write
#: back: nothing is written and nothing can be lost; never said as "put back".
ALREADY_WORDS = "was already as it was before this change"
#: Next leaps 40-b, RULE 2: the ONE sentence for a record that is no longer as
#: the change left it, whoever or whatever moved it (VOCABULARY.md). It claims
#: nothing Iron Jarvis cannot know: never who moved it, never a newer change.
MOVED_WORDS = "is no longer as this change left it, so it is left as it is"
#: The same sentence, as Undo all's "Not put back" line says it.
MOVED_REASON = f"it {MOVED_WORDS}"
#: Next leaps 40-b, RULE 1: a newer recorded change to the same record still
#: stands, so this one waits for it (newest first, as settings do).
NEWER_REASON = "undo the newer change to it first: changes to one record go back newest first"

_LEFT_NOUNS = {
    "schedule": "schedule", "workflow": "workflow", "webhook": "webhook", "sentinel": "watcher",
    "goal": "goal", "reflex": "rule", "grant": "always-allow", "goal_contract": "goal",
    "app": "app", "channel": "destination",
}


def _left_kept(record: str) -> bool:
    """Whether a *record* change keeps what it left (``left``)."""
    return record in _LEFT_FIELDS or record in _LEFT_WHOLE


def _left_key(meta: dict[str, Any]) -> str:
    """The record's key as the change left it: a renamed workflow's new name."""
    name = str(meta.get("name") or "")
    if _rename_moves_key(str(meta.get("record") or "")):
        return str(meta.get("now") or "") or name
    return name


def _rename_moves_key(record: str) -> bool:
    """Whether a rename of *record* moves its key. A workflow only: it is
    keyed by its name (``workflow_update`` ``new_name``). Every other kind a
    reply can rename is keyed by an id and keeps it: a project
    (``project_update`` ``new_name``), a client (``client_update``
    ``rename``), a goal (``goal_update`` ``text``) and a persona
    (``persona_update`` ``title``). Pinned by
    ``tests/test_leap40b_renames.py``. Pure."""
    return record == "workflow"


def _left_view(record: str, snap: Any, prior: Any) -> Any:
    """What *record*'s Undo would write back, as *snap* holds it. Pure."""
    if not isinstance(snap, dict):
        return snap  # no such record (None), or a plain value
    if record in _LEFT_WHOLE:
        drop = _LEFT_WHOLE[record]
        return {k: v for k, v in snap.items() if k not in drop}
    fields = _LEFT_FIELDS[record]
    if record == "goal_contract" and isinstance(prior, dict) and prior.get(_hist().WAKE_CHANGE_MARK):
        # Leap 08-c (review): a change to what wakes a goal or when it tells
        # you is judged by BOTH (a later change to either, recorded or not,
        # refuses its Undo), and, made on its own, by nothing else: its Undo
        # writes back only what it touched, never the state.
        wake = _hist().WAKE_FIELDS
        fields = wake if _hist().wake_change_only(prior) else (*fields, *wake)
    if prior is None or (
        record in _LEFT_REPORTS and isinstance(prior, dict) and prior.get(_hist().REPORT_CHANGE_MARK)
    ):
        fields = (*fields, "chat_thread_id")  # removed with it, or written back
    view = {f: snap.get(f) for f in fields}
    if record == "schedule" and isinstance(snap, dict) and snap.get("report_when") not in (None, "", "always"):
        # Idea 39 (39-c): when it reports is part of what a change left, said
        # only when it is not "every time", so a change recorded before 39-c
        # (its fingerprint never held it) is still as it left it.
        view["report_when"] = snap.get("report_when")
    return view


def _sha(value: Any) -> str:
    import hashlib

    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _left_sha(record: str, snap: Any, prior: Any) -> str:
    return _sha(_left_view(record, snap, prior))


def settle_left(platform: Any, desc: dict[str, Any]) -> None:
    """Add ``left`` to a ``record_restore`` descriptor *desc* (in place: the
    registry writes the row from this very dict), read once the call worked.
    Called by the registry's ledger job (``registry._record_fill``), off the
    loop. BLOCKING; never raises: with no fingerprint the Undo is as before."""
    try:
        meta = json.loads(desc.get("pre_inline") or "{}")
        if not isinstance(meta, dict) or LEFT_KEY in meta:
            return
        record = str(meta.get("record") or "")
        if not _left_kept(record) or not meta.get("name"):
            return
        key = _left_key(meta)
        snap = _SNAP[record](platform, key)
        meta[LEFT_KEY] = _left_sha(record, snap, meta.get("prior"))
        if meta.get("prior") is None and isinstance(snap, dict):
            made = _left_label(record, key, snap)
            if made != key:
                meta[LEFT_NAME_KEY] = made
        desc["pre_inline"] = json.dumps(meta, default=str)
    except Exception:  # noqa: BLE001
        log.debug("what a record change left could not be kept", exc_info=True)


def _left_label(record: str, key: str, *snaps: Any) -> str:
    for s in snaps:
        if isinstance(s, dict):
            for f in ("name", "text", "label", "contract_text", "tool"):
                v = s.get(f)
                if isinstance(v, str) and v.strip():
                    return " ".join(v.split())[:80]
    return key


#: The row's key for the chat its reply was linked to, set by the Undo route
#: from the call's own row (``ToolInvocation.thread_id``) and only there
#: (any value the journal holds is replaced), like ``pressed``.
TURN_CHAT_KEY = "turn_chat"


def _only_the_link(record: str, now: Any, prior: Any, left: str, chat: str) -> bool:
    """Whether a record the change MADE differs from what it left only by the
    chat it reports to, and that chat is the one its reply was linked to
    (*chat*): a new chat's first reply makes the record before the page names
    the chat, and the link points it there later however late it lands
    (``chat_delivery.stamp_linked_reports``). That is the app's own step,
    never a change made since. Pure."""
    if prior is not None or not chat or not isinstance(now, dict) or now.get("chat_thread_id") != chat:
        return False
    return any(
        _left_sha(record, {**now, "chat_thread_id": before}, prior) == left for before in ("", None)
    )


def _json_dict(value: Any) -> dict[str, Any]:
    try:
        out = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def _row_label(record: str, key: str, *snaps: Any, made: Any = "") -> str:
    """A record's name for a refusal: the name a create kept (``left_name``:
    a rule or a goal is keyed by its id), else the first name a snapshot
    holds, else its key. Pure."""
    return str(made or "").strip() or _left_label(record, key, *snaps)


def refuse_newer(engine: Any, action_id: str, at: Any, desc: dict[str, Any]) -> None:
    """Next leaps 40-b, RULE 1: NEWEST FIRST, BY THE JOURNAL. A change to a
    record of the kinds that keep ``left`` is undone only when no LATER
    recorded change to the same record still stands: a ``record_restore``
    row made after it (by a reply, a run, or a page that journals, such as
    the Schedules page's removal) that worked, is not itself undone and
    changed something its Undo writes back. Exactly as settings keep it
    (``routes/undo._later_setting_changes``). Raises :class:`RecordRefused`
    naming the record ("undo the newer change to the schedule … first").
    "The same record": the same kind, and the later row's key is the key this
    change left it under (a renamed workflow's new name). Names only.
    BLOCKING (one read of the later record rows)."""
    record = str(desc.get("record") or "")
    key = _left_key(desc)
    if not _left_kept(record) or not key or at is None:
        return
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import ToolInvocation, UndoJournal

    with session_scope(engine) as db:
        rows = db.exec(
            select(UndoJournal.pre_inline)
            .where(UndoJournal.action_id == ToolInvocation.id)
            .where(UndoJournal.kind == RECORD_RESTORE)
            .where(ToolInvocation.id != str(action_id or ""))
            .where(ToolInvocation.created_at > at)
            .where(ToolInvocation.ok == True)  # noqa: E712
            .where(ToolInvocation.undone_at == None)  # noqa: E711
            .where(ToolInvocation.undo_of == None)  # noqa: E711
        ).all()
    for inline in rows:
        meta = _json_dict(inline)
        if str(meta.get("record") or "") != record or str(meta.get("name") or "") != key:
            continue
        later_left = meta.get(LEFT_KEY)
        if isinstance(later_left, str) and later_left == _left_sha(record, meta.get("prior"), meta.get("prior")):
            continue  # that call left the record as it found it
        label = _row_label(record, key, desc.get("prior"), meta.get("prior"), made=desc.get(LEFT_NAME_KEY))
        noun = _LEFT_NOUNS.get(record, "record")
        raise RecordRefused(
            f"Undo the newer change to the {noun} “{label}” first: changes to one record go back newest first.",
            NEWER_REASON,
        )


def _refuse_changed_since(platform: Any, desc: dict[str, Any]) -> str:
    """Next leaps 40-b, RULE 2. Once RULE 1 has passed (no newer recorded
    change to the same record still stands: :func:`refuse_newer`, which the
    Undo route runs first), the Undo of a record change that kept ``left``
    has EXACTLY THREE outcomes, and no fourth:

    1. PUT BACK. The record is exactly as this change left it (``left``),
       allowing only the late link of a new chat's first reply
       (:func:`_only_the_link`). Answers "" and :func:`restore` writes it
       back. Nothing is lost: every field the Undo writes holds this
       change's own value, so the Undo writes over nothing else, whoever
       set it there last.
    2. ALREADY AS IT WAS BEFORE. The record is there and holds exactly what
       it held before this change, which is what the Undo would write back.
       Nothing is written; answers :class:`Already` ("Already as it was
       before", never "put back").
    3. REFUSED. Anything else. Nothing is written; :class:`RecordRefused`,
       by the record's name, in ONE sentence (:data:`MOVED_WORDS`) whoever
       or whatever moved it, never a guess at who. Where the record is not
       there by its key at all the same refusal says that instead (removed
       since; a workflow: no longer there by that name), and where it could
       not be read now, that it could not be read: never a guess either.

    There is NO partial put-back. A record some of whose fields hold this
    change's values and others what they held before is outcome 3: a field
    can leave a value and come back to it (the app's own step, a person on
    the record's page), and the Undo cannot tell that from a field never
    touched, so writing it back could write over a change made since.

    A row with no ``left`` (written before 40-b, or by a call that failed)
    is outside these rules and is put back as before. BLOCKING."""
    left = desc.get(LEFT_KEY)
    record = str(desc.get("record") or "")
    if not isinstance(left, str) or not _left_kept(record):
        return ""
    key = _left_key(desc)
    prior = desc.get("prior")
    noun = _LEFT_NOUNS.get(record, "record")
    # 40-b review 7: a RENAME is the only change that moves a record's key
    # (a workflow is keyed by its name; every other kind a reply can rename
    # is keyed by an id: see _rename_moves_key). Its Undo writes the OLD
    # name, so the record is judged under BOTH names: the new one (as this
    # change left it) and the old one (what the Undo would write to).
    old = str(desc.get("name") or "") if _rename_moves_key(record) else ""
    renamed = bool(old) and old != key
    try:
        now = _SNAP[record](platform, key)
        then = _SNAP[record](platform, old) if renamed else None
    except Exception:  # noqa: BLE001 — outcome 3: unknown now, so nothing is written
        log.debug("a record could not be read for its Undo", exc_info=True)
        label = _row_label(record, key, prior, made=desc.get(LEFT_NAME_KEY))
        raise RecordRefused(
            f"The {noun} “{label}” could not be read now, so it is left as it is.",
            "it could not be read now, so it is left as it is",
        ) from None
    if renamed and then is not None:
        # Something holds the old name now. Outcome 2 only when the new name
        # is gone and the old one holds exactly what it held before this
        # change (renamed back, as it was); anything else is outcome 3:
        # the Undo would write over what is under the old name.
        if now is None and _left_sha(record, then, prior) == _left_sha(record, prior, prior):
            label = _row_label(record, old, then, prior)
            return Already(f"undo: the {noun} “{label}” {ALREADY_WORDS}, so nothing was written")
        raise RecordRefused(renamed_taken_words(old), renamed_taken_reason(old))
    # Outcome 1: exactly as this change left it (the late link allowed).
    if _left_sha(record, now, prior) == left:
        return ""
    if _only_the_link(record, now, prior, left, str(desc.get(TURN_CHAT_KEY) or "")):
        return ""
    label = _row_label(record, key, now, prior)
    # Outcome 2: there, and exactly as it was before this change; for a
    # rename that is under the OLD name only (above): a record still under
    # the reply's new name is never as it was before.
    if not renamed and isinstance(prior, dict) and isinstance(now, dict) and (
        _left_sha(record, now, prior) == _left_sha(record, prior, prior)
    ):
        return Already(f"undo: the {noun} “{label}” {ALREADY_WORDS}, so nothing was written")
    # Outcome 3: anything else is refused, and nothing is written.
    if now is None and prior is None:
        # The change MADE it and it is not there by its key now: this Undo only
        # removes, so it never brings it back. Refused at the press, never
        # marked for good: a removal with its own Undo can bring it back.
        label = _row_label(record, key, prior, made=desc.get(LEFT_NAME_KEY))
        if record == "workflow":
            # Review 5: a workflow is found by its name, and the Workflows
            # page renames one: gone by that name is not gone.
            raise RecordRefused(
                f"The workflow “{label}” is no longer there by that name (renamed or removed since): "
                "there is nothing to take away under that name.",
                "it is no longer there by that name (renamed or removed since), so there was nothing to take away",
            )
        raise RecordRefused(
            f"The {noun} “{label}” was removed since: there is nothing to take away.",
            "it was removed since, so there was nothing to take away",
        )
    if now is None:
        if record == "workflow":
            # Review 5: putting it back would make a second copy of one renamed.
            raise RecordRefused(
                f"The workflow “{label}” is no longer there by that name (renamed or removed since), "
                "so this Undo would make it again: it is left as it is.",
                "it is no longer there by that name (renamed or removed since), and this Undo would make it again",
            )
        raise RecordRefused(
            f"The {noun} “{label}” was removed since, so this Undo would bring it back: it is left as it is.",
            "it was removed since, and this Undo would bring it back",
        )
    raise RecordRefused(f"The {noun} “{label}” {MOVED_WORDS}.", MOVED_REASON)


def restore(platform: Any, desc: dict[str, Any]) -> str:
    """``POST /undo/{id}`` for a ``record_restore`` row. Blocking.

    Next leaps 40-b: never over a record that is no longer as the change
    left it (:func:`_refuse_changed_since`, RULE 2; RULE 1, newest first, is
    :func:`refuse_newer`, which the Undo route runs first). A record that
    already holds what this Undo would write back is written nothing, and
    says so (:class:`Already`)."""
    record = str(desc.get("record") or "")
    name = str(desc.get("name") or "")
    prior = desc.get("prior")
    if not name:
        raise RecordError("this change has no record name")
    already = _refuse_changed_since(platform, desc)
    if already:
        return already
    if record == "schedule":
        return restore_schedule(platform, name, prior)
    if record == "workflow":
        return restore_workflow(platform, name, prior, str(desc.get("now") or ""))
    if record == "channel":
        return restore_channel(platform, name, prior)
    if record == "channel_mode":
        return restore_channel_mode(platform, name, prior, str(desc.get("now") or ""))
    if record == "app":
        return restore_app(platform, name, prior)
    if record == "webhook":
        return restore_webhook(platform, name, prior)
    if record == "sentinel":
        return restore_sentinel(platform, name, prior)
    if record == "goal":
        return restore_goal(platform, name, prior)
    if record == "reflex":
        return restore_reflex(platform, name, prior)
    if record == "grant":
        return restore_grant(platform, name, prior)
    if record in ("project", "agent"):
        return getattr(_rp(), f"restore_{record}")(platform, name, prior, desc)
    if record in _APPS_KINDS:
        from .records_apps import restore_kind

        return restore_kind(platform, record, name, prior, str(desc.get("now") or ""))
    if record == "goal_contract":
        return _hist().restore_goal_contract(platform, name, prior)
    if record == "chat_local_only":
        return _hist().restore_chat_local_only(platform, name, prior)
    if record in ("preference", "persona"):
        return _self().restore_kind(platform, record, name, prior, desc)
    if record == "client":
        return _rc().restore_kind(platform, record, name, prior, desc)
    if record in _BUILD_KINDS:
        return _rb().restore_kind(platform, record, name, prior, desc)
    if record in _CONN_KINDS:
        from .records_connections import restore_kind as _conn_restore

        return _conn_restore(platform, record, name, prior, desc)
    if record in _TOOLS_KINDS:
        from .records_tools import restore_kind as _tools_restore

        return _tools_restore(platform, record, name, prior, desc)
    if record == "custom_tool":
        from .page_records import restore_custom_tool

        return restore_custom_tool(platform, name, prior)
    if record == "peer_allows":
        from .records_peers import restore_kind as _peers_restore

        return _peers_restore(platform, name, prior, desc)
    if record == "app_tasks":
        # Next leaps 44-a: back ON only on a person's Undo press (D-44.2).
        from .records_app_tasks import restore_kind as _app_tasks_restore

        return _app_tasks_restore(platform, name, prior, desc)
    if record == "desktop_program":
        # Next leaps 35-a: back on only on a person's Undo press.
        from .records_desktop import restore_kind as _desktop_restore

        return _desktop_restore(platform, name, prior, desc)
    if record == "phone":
        # Next leaps 11-a: a switched-off phone back in only on a person's
        # Undo press on this PC (settings/records_phone).
        from .records_phone import restore_kind as _phone_restore

        return _phone_restore(platform, name, prior, desc)
    if record == "asked_example":
        # Intent-first release 6 (review 1): a way of asking forgotten in
        # Improvements or from chat, back only on a person's Undo press.
        from ..capability_search import learned as _learned

        try:
            back = _learned.restore(platform.engine, prior)
        except ValueError as exc:
            raise RecordError(str(exc)) from None
        if not back:
            return "undo: those ways of asking are already kept again"
        return f"undo: {back} way{'s' if back != 1 else ''} of asking kept again"
    if record == "memory_fix":
        # Next leaps 15-b: a That's wrong from the box, chat or the Memory
        # page's Use again (memory/fix: its steps, undone in reverse).
        from ..memory.fix import restore as _fix_restore

        return _fix_restore(platform, name, prior, desc)
    raise RecordError(f"unknown record kind {record!r}")


# ------------------------------------------------------------------- tools


class _RecordTool(Tool):
    """A REVERSIBLE tool over one record: snapshot before, restore on Undo."""

    RECORD = ""
    reversibility = Reversibility.REVERSIBLE

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("name") or "").strip()

    def _now(self, args: dict[str, Any]) -> str:
        return ""

    def _resolve(self, args: dict[str, Any]) -> str:
        """The record's KEY for the snapshot. BLOCKING — a tool whose
        argument may name the record by its words (a goal's text, a rule's
        name) reads the store here; run through ``asyncio.to_thread``."""
        return self._target(args)

    def _which(self, args: dict[str, Any]) -> tuple[str, str]:
        """``(record kind, key)`` for the snapshot — the tool's own kind
        unless it serves two (v1.435.0: a goal tool's goal may be a standing
        goal or a goal from chat). BLOCKING, like :meth:`_resolve`."""
        return self.RECORD, self._resolve(args)

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        _CHANGE_ID.set("")  # never a previous call's id on this card
        _PENDING.set(None)
        try:
            record, name = await asyncio.to_thread(self._which, args)
        except Exception:  # noqa: BLE001 — no key, no undo row
            return None
        if not name:
            return None
        try:
            prior = await asyncio.to_thread(_SNAP[record], self.platform, name)
        except Exception:  # noqa: BLE001 — no snapshot, no undo row
            return None
        change_id = new_id("rec")
        _CHANGE_ID.set(change_id)
        if record in _REPORT_MARKED and isinstance(prior, dict) and isinstance(args.get("report_here"), bool):
            # Idea 39 (39-a, review): only the Undo of a report_here change
            # puts back where the record reported (an Undo of a pause or a
            # cron change never re-points reports the user stopped since).
            prior[_hist().REPORT_CHANGE_MARK] = True
        if isinstance(prior, dict) and args.get("keep_without_rehearsing") is True:
            # Leap 06-c: only the Undo of Keep it without rehearsing puts back
            # how the record waited (an Undo of an edit never touches it).
            from ..tools.rehearse_first import MODE_CHANGE_MARK

            prior[MODE_CHANGE_MARK] = True
        desc = {"record": record, "name": name, "prior": prior, "change_id": change_id}
        now = self._now(args)
        if now:
            desc["now"] = now
        return {"kind": RECORD_RESTORE, "pre_inline": json.dumps(desc, default=str)}

    def _card(self, title: str, label: str, old: Any, new: Any, key: str) -> dict[str, Any]:
        return {"title": title, "key": key, "label": label, "old": old, "new": new, "change_id": _CHANGE_ID.get()}


#: Leap 06-c: the arguments of an update tool that are not a change.
_NOT_A_CHANGE = frozenset({"name", "rule", "goal", "keep_without_rehearsing"})
#: Leap 06-c: Keep it without rehearsing, said once in each update tool's description.
KEEP_WITHOUT_ARG_WORDS = (
    "`keep_without_rehearsing`: true, ON ITS OWN, only when the user says to keep it without "
    "rehearsing: one Jarvis made that waits to be kept (Ready to rehearse) runs for real from "
    "now on, with no rehearsal (a goal's first try starts then)."
)


async def keep_live_check(args: dict[str, Any]) -> SpendCheck | None:
    """Leap 06-c (review): an update tool's ``keep_without_rehearsing`` asks
    the person on its OWN card in every lane (``rehearse_first.
    keep_live_check``: no Auto judge, refused where nobody can answer), so
    the model's argument alone never makes a record run for real. ``None``
    for every other call (the tool's ordinary card)."""
    if not isinstance(args, dict) or args.get("keep_without_rehearsing") is not True:
        return None
    from ..tools import rehearse_first as RF

    return RF.keep_live_check(RF.KEEP_LIVE_NOW_WORDS)


async def keep_without_rehearsing(
    tool: Any, kind: str, subject_id: str, label: str, key: str, args: dict[str, Any]
) -> ToolResult:
    """Leap 06-c: Keep it without rehearsing, from chat (``*_update`` with
    ``keep_without_rehearsing: true``): the same door as the card's and the
    page's text button (``rehearse_first.go_live``). On its own; its Undo
    puts back how it waited (the snapshot's ``MODE_CHANGE_MARK``)."""
    from ..tools import rehearse_first as RF

    others = [k for k, v in args.items() if k not in _NOT_A_CHANGE and v is not None]
    if others:
        return ToolResult(ok=False, error="Keep it without rehearsing on its own; change the rest in another step.")
    got = await RF.go_live(tool.platform, kind, subject_id)
    if not got.get("ok"):
        return ToolResult(ok=False, error=str(got.get("words") or "It is no longer there."))
    if got.get("previous") == RF.LIVE:
        return ToolResult(ok=False, error=f"{label}: {RF.ALREADY_LIVE_WORDS}")
    extra = f" {got['words']}" if got.get("words") else ""
    title = {"rule": "Rule changed", "schedule": "Schedule changed"}.get(kind, "Goal changed")
    return ToolResult(
        ok=True,
        output=f"{label} runs for real from now on, without a rehearsal.{extra}",
        data={"record_change": tool._card(title, label, RF.READY_WORDS, RF.RUNS_FOR_REAL_WORDS, key)},
    )


# --- schedules


class ScheduleUpdateTool(_RecordTool):
    name = "schedule_update"
    RECORD = "schedule"
    description = (
        "Change an existing scheduled task: its timing (exactly one of `cron`, `run_at`, "
        "`interval_seconds`), its `payload`, or pause/resume it with `enabled`. "
        "`resume_at` (an ISO date, YYYY-MM-DD, ahead of today): pause it UNTIL that day, "
        "when it turns back on by itself (\"pause the Monday one until January\" = "
        "resume_at the 1st of the next January; leave `enabled` out or false). "
        "`report_here`: true makes it report each result in THIS chat, false stops its "
        "reports (Stop reporting). `report_when`: \"changed\" reports only when something changed "
        "since its last report (\"only tell me when something changed\"), \"changed_brief\" leaves one "
        "short line when nothing did, \"always\" reports every time. "
        + KEEP_WITHOUT_ARG_WORDS + " The user approves on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "keep_without_rehearsing": {"type": "boolean"},
            "report_when": {"type": "string", "enum": ["always", "changed", "changed_brief"]},
            "cron": {"type": "string"},
            "run_at": {"type": "string"},
            "interval_seconds": {"type": "integer", "minimum": 1},
            "payload": {"type": "object"},
            "enabled": {"type": "boolean"},
            "resume_at": {
                "type": "string",
                "description": "Pause until this day (YYYY-MM-DD); it turns back on by itself then.",
            },
            "report_here": {"type": "boolean"},
        },
        "required": ["name"],
    }

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        # Leap 06-c (review): Keep it without rehearsing is the person's yes.
        keep = await keep_live_check(args)
        if keep is not None:
            return keep
        # 10-c review: so is a payload that turns "Send its files to my
        # phone" on (``scheduling/tools.phone_files_check``). Fail-closed: the
        # card unless the schedule is read and already sends them, or is not
        # a task schedule (whose knob check refuses it).
        payload = args.get("payload") if isinstance(args, dict) else None
        if not (isinstance(payload, dict) and payload.get("send_files") is True):
            return None
        from ..scheduling.knobs import silent_files_problem

        if silent_files_problem(payload):
            return None  # review 3: beside "Don't notify", refused by the knob check in words
        name = self._target(args)
        try:
            before = await asyncio.to_thread(snap_schedule, self.platform, name)
        except Exception:  # noqa: BLE001 — a doubt asks
            before = None
        if before is not None and (
            before.get("kind") != "task" or (before.get("payload") or {}).get("send_files") is True
        ):
            return None  # nothing turns on (a workflow's is refused by its knob check)
        from ..scheduling.tools import phone_files_check

        return phone_files_check(name)

    def _until(self, args: dict[str, Any]) -> tuple[Any, str]:
        """Next leaps 38-a: ``(resume_at, why)``: the day a pause ends, as the
        scheduler takes it (None = not asked), or the sentence that refuses
        it. Checked BEFORE anything changes."""
        raw = args.get("resume_at")
        if raw is None:
            return None, ""
        from datetime import datetime as _dt

        try:
            when = _dt.fromisoformat(str(raw).strip())
        except ValueError:
            return None, "Give the day it turns back on as a date, YYYY-MM-DD (for example 2027-01-01)."
        if args.get("enabled") is True:
            return None, (
                "A schedule can't be turned on and wait for a day at once: leave out `enabled` "
                "(or set it to false) to pause it until that day."
            )
        tz = getattr(getattr(getattr(self.platform, "scheduler", None), "scheduler", None), "timezone", None)
        now = _dt.now(tz).replace(tzinfo=None) if tz is not None else _dt.now()
        wall = when.astimezone(tz).replace(tzinfo=None) if (when.tzinfo and tz is not None) else when.replace(tzinfo=None)
        if wall <= now:
            return None, f"{until_words(wall)} has already passed: pick a day ahead to turn it back on."
        return wall.isoformat(), ""

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..scheduling import knobs as _knobs

        name = self._target(args)
        before = await asyncio.to_thread(snap_schedule, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=await _no_schedule_words(self.platform, name))
        if args.get("keep_without_rehearsing") is True:
            return await keep_without_rehearsing(
                self, "schedule", str(before.get("id") or ""), f"Schedule “{name}”", f"schedule.{name}", args,
            )
        resume_at, why_not = self._until(args)
        if why_not:
            return ToolResult(ok=False, error=why_not)
        payload = args.get("payload")
        if isinstance(payload, dict) and payload.get("script") not in (None, {}):
            return ToolResult(ok=False, error=_knobs.SCRIPT_FROM_AGENT_REFUSAL)
        # Idea 39 (39-a): "report here" / "stop reporting here" is CHECKED
        # first (a chat that cannot take reports changes nothing at all) and
        # APPLIED last (review: a bad cron or payload must not have moved the
        # reports while the answer says the call failed).
        report_here = args.get("report_here")
        report_chat = ""
        if isinstance(report_here, bool):
            report_chat, why = await _report_chat_for(self.platform, ctx, report_here)
            if why:
                return ToolResult(ok=False, error=why)
        # Idea 39 (39-c): when it reports is CHECKED first and APPLIED last,
        # like report_here.
        from ..agents import report_shape as _shape

        report_when = args.get("report_when")
        if report_when is not None:
            if not isinstance(report_when, str) or report_when.strip().lower() not in _shape.REPORT_WHEN_VALUES:
                return ToolResult(ok=False, error=_shape.UNKNOWN_WHEN_WORDS)
            report_when = report_when.strip().lower()
            if report_when != _shape.REPORT_WHEN_ALWAYS and (args.get("kind") or before.get("kind")) != "task":
                return ToolResult(ok=False, error=_shape.NOT_A_TASK_WORDS)
        try:
            if isinstance(payload, dict):
                # The add-time rules every schedule door applies
                # (``scheduling/checks``; next leaps 19-b review).
                from ..providers.egress import local_only_now
                from ..scheduling.checks import ScheduleRefused, check_payload, local_only_problem
                from ..scheduling.tools import stamp_local_only

                # H-1: a new payload written INSIDE Local only work holds that
                # work's words, so the schedule runs Local only from now on
                # (the knob ``schedule_create`` stamps). A change of timing,
                # a pause or "report here" writes no words and stamps nothing.
                # Stamped BEFORE the check (H-1 review): one whose runs would
                # leave this network is refused here, in words.
                stamped = local_only_now()
                payload = stamp_local_only(payload)

                def _check() -> str:
                    problem = (local_only_problem(self.platform, before["kind"], payload,
                                                  nothing="Nothing was changed.") if stamped else "")
                    if not problem:
                        check_payload(self.platform, name, before["kind"], payload, from_user=False)
                    return problem

                try:
                    problem = await asyncio.to_thread(_check)
                except ScheduleRefused as exc:
                    return ToolResult(ok=False, error=exc.detail)
                if problem:
                    return ToolResult(ok=False, error=problem)
            # 38-a: the "until" rides only when asked (left out, the
            # scheduler keeps or ends it by its own rule).
            until_kw = {"resume_at": resume_at} if resume_at is not None else {}
            await asyncio.to_thread(
                lambda: self.platform.scheduler.update_task(
                    name,
                    cron=args.get("cron"),
                    run_at=args.get("run_at"),
                    interval_seconds=args.get("interval_seconds"),
                    payload=payload if isinstance(payload, dict) else None,
                    enabled=args.get("enabled") if isinstance(args.get("enabled"), bool) else None,
                    **until_kw,
                )
            )
        except _knobs.KnobError as exc:
            return ToolResult(ok=False, error=exc.detail)
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        if report_when is not None:
            # 39-c: before report_here, so either failing puts back both
            # (the snapshot carries when it reported; ``restore_schedule``).
            set_when = await asyncio.to_thread(
                _shape.set_report_when, self.platform.engine, "schedule", before.get("id") or "", report_when,
            )
            if not set_when.get("ok"):
                # The rest of the change is put back: the answer says it failed.
                await asyncio.to_thread(restore_schedule, self.platform, name, before)
                return ToolResult(ok=False, error=str(set_when.get("why") or "That could not be changed."))
        if isinstance(report_here, bool):
            why = await _apply_report_here(self.platform, "schedule", before.get("id") or "", report_chat)
            if why:
                # The rest of the change is put back: the answer says it failed.
                await asyncio.to_thread(restore_schedule, self.platform, name, before)
                return ToolResult(ok=False, error=why)
        after = await asyncio.to_thread(snap_schedule, self.platform, name)
        old, new = _describe_schedule(before), _describe_schedule(after)
        # 38-a: a pause until a day says so in the card's own words.
        until = until_words((after or {}).get("resume_at")) if resume_at is not None and after else ""
        title = f"Paused until {until}" if until else "Schedule changed"
        return ToolResult(
            ok=True,
            output=f"Changed the schedule '{name}': {old} → {new}.",
            data={"record_change": self._card(title, f"Schedule “{name}”", old, new, f"schedule.{name}")},
        )


class ScheduleDeleteTool(_RecordTool):
    name = "schedule_delete"
    RECORD = "schedule"
    description = "Remove a scheduled task. The user approves on a card; Undo brings it back as it was."
    input_schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self._target(args)
        before = await asyncio.to_thread(snap_schedule, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=await _no_schedule_words(self.platform, name))
        await asyncio.to_thread(self.platform.scheduler.remove, name)
        return ToolResult(
            ok=True,
            output=f"Removed the schedule '{name}'.",
            data={"record_change": self._card("Schedule removed", f"Schedule “{name}”", _describe_schedule(before), None, f"schedule.{name}")},
        )


# --- workflows


class WorkflowUpdateTool(_RecordTool):
    name = "workflow_update"
    RECORD = "workflow"
    description = (
        "Change a saved workflow: rename it (`new_name`), re-describe it, or replace its "
        "`steps` (the step objects workflow_create takes, an If or a For each block "
        "included). The user approves on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "new_name": {"type": "string"},
            "description": {"type": "string"},
            "steps": {"type": "array", "items": {"type": "object"}},
        },
        "required": ["name"],
    }

    def _now(self, args: dict[str, Any]) -> str:
        return str(args.get("new_name") or "").strip()

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self._target(args)
        new_name = self._now(args)
        before = await asyncio.to_thread(snap_workflow, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=f"There is no workflow called {name!r}.")
        if new_name and not _NAME.match(new_name):
            return ToolResult(ok=False, error="A workflow name starts with a letter and is at most 80 characters.")
        # The SAME check the Workflows page and `workflow_create` make before
        # they save, refused in the same words (the intelligence plan,
        # release 3), and made BEFORE anything changes: a rename is not done
        # either when the new steps cannot work.
        if isinstance(args.get("steps"), list):
            from ..workflows.checks import step_problem

            problem = await asyncio.to_thread(step_problem, args["steps"], self.platform)
            if problem:
                return ToolResult(ok=False, error=problem, data={"refused": "step_check", "saved": False})
        store = _wf_store(self.platform)
        try:
            if new_name and new_name != name:
                await asyncio.to_thread(store.patch, name, new_name=new_name)
            target = new_name or name
            if isinstance(args.get("steps"), list) or isinstance(args.get("description"), str):
                cur = await asyncio.to_thread(snap_workflow, self.platform, target)
                steps = args["steps"] if isinstance(args.get("steps"), list) else (cur or {}).get("steps") or []
                desc = args["description"] if isinstance(args.get("description"), str) else (cur or {}).get("description") or ""
                # H-1: new steps written inside Local only work are that
                # work's words, so every run of it is Local only from now on.
                # A rename or a new description alone writes no step and keeps
                # its mark as it is.
                from ..providers.egress import local_only_now

                local = isinstance(args.get("steps"), list) and local_only_now()
                await asyncio.to_thread(lambda: store.save(target, steps, desc, local_only=local))
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        after = await asyncio.to_thread(snap_workflow, self.platform, new_name or name)
        old, new = _describe_workflow_change(before, after)
        label = f"Workflow “{name}”" + (f" → “{new_name}”" if new_name and new_name != name else "")
        return ToolResult(
            ok=True,
            output=f"Changed the workflow '{name}'" + (f" (now '{new_name}')" if new_name and new_name != name else "") + ".",
            data={"record_change": self._card("Workflow changed", label, old, new, f"workflow.{new_name or name}")},
        )


class WorkflowDeleteTool(_RecordTool):
    name = "workflow_delete"
    RECORD = "workflow"
    description = "Remove a saved workflow. The user approves on a card; Undo brings it back with its steps."
    input_schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self._target(args)
        before = await asyncio.to_thread(snap_workflow, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=f"There is no workflow called {name!r}.")
        await asyncio.to_thread(_wf_store(self.platform).remove, name)
        return ToolResult(
            ok=True,
            output=f"Removed the workflow '{name}'.",
            data={"record_change": self._card("Workflow removed", f"Workflow “{name}”", _describe_workflow(before), None, f"workflow.{name}")},
        )


class WorkflowVersionsTool(Tool):
    """The intelligence plan, release 11: a saved workflow's EARLIER VERSIONS
    (each kept when a save changed it), newest first, in plain words. It only
    reads; ``workflow_put_back`` puts one back."""

    name = "workflow_versions"
    description = (
        "List the earlier versions of one of the user's saved workflows (each one kept when the "
        "workflow was changed), newest first: when it was replaced and what it held. Use it when "
        "the user asks what a workflow looked like before, or before putting one back with "
        "workflow_put_back. It only reads."
    )
    permission_key = "workflow_versions"
    reversibility = Reversibility.READONLY
    input_schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = str(args.get("name") or "").strip()
        got = await asyncio.to_thread(_wf_store(self.platform).versions, name)
        if got is None:
            return ToolResult(ok=False, error=f"There is no workflow called {name!r}.")
        if not got:
            return ToolResult(ok=True, output=f"The workflow “{name}” has no earlier version.",
                              data={"workflow": name, "versions": []})
        from ..workflows.store import version_words

        lines = [f"{n}. {version_when(v.replaced_at)}: {version_words(v.steps_json)} (id {v.id})"
                 for n, v in enumerate(got, 1)]
        head = f"The workflow “{name}” has {len(got)} earlier version{'s' if len(got) != 1 else ''}, newest first:"
        return ToolResult(ok=True, output="\n".join([head, *lines]),
                          data={"workflow": name, "versions": [v.id for v in got]})


def version_when(at: Any) -> str:
    """When a version was replaced, in local words ("27 November 2026,
    14:05"). "" when it cannot be read."""
    from ..scheduling.fixed_steps import _epoch, _when_words

    epoch = _epoch(at)
    return _when_words(epoch) if epoch is not None else ""


class WorkflowPutBackTool(_RecordTool):
    """Release 11: put an earlier version of a saved workflow back: the
    newest one, or the one ``version`` names. Through the one save check
    (``workflows/checks.step_problem``, refused in its words); what it
    replaces is kept as an earlier version, and the card has an Undo."""

    name = "workflow_put_back"
    RECORD = "workflow"
    description = (
        "Put an earlier version of a saved workflow back (its steps as they were before a change). "
        "Without `version` it puts back the newest earlier version; `version` is an id "
        "workflow_versions lists. What it replaces is kept as an earlier version. The user approves "
        "on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "version": {"type": "string"}},
        "required": ["name"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self._target(args)
        store = _wf_store(self.platform)
        before = await asyncio.to_thread(snap_workflow, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=f"There is no workflow called {name!r}.")
        got = await asyncio.to_thread(store.versions, name) or []
        wanted = str(args.get("version") or "").strip()
        pick = next((v for v in got if v.id == wanted), None) if wanted else (got[0] if got else None)
        if pick is None:
            if wanted:
                return ToolResult(ok=False, error=f"The workflow “{name}” has no earlier version {wanted!r}. "
                                                  "workflow_versions lists the ones it has.")
            return ToolResult(ok=False, error=f"The workflow “{name}” has no earlier version to put back.")
        try:
            steps = json.loads(pick.steps_json or "[]")
        except ValueError:
            steps = None
        if not isinstance(steps, list):
            return ToolResult(ok=False, error="That version's steps could not be read.")
        # The SAME check every door that saves a workflow makes, in its words.
        from ..workflows.checks import step_problem

        problem = await asyncio.to_thread(step_problem, steps, self.platform)
        if problem:
            return ToolResult(ok=False, error=problem, data={"refused": "step_check", "saved": False})
        if await asyncio.to_thread(store.is_current, name, pick.id):
            # Final check: nothing would change; no card, no new version.
            return ToolResult(ok=True, output="That version is the same as the workflow now, so nothing changed.",
                              data={"workflow": name, "unchanged": True})
        await asyncio.to_thread(store.restore, name, pick.id)
        after = await asyncio.to_thread(snap_workflow, self.platform, name)
        when = version_when(pick.replaced_at)
        return ToolResult(
            ok=True,
            output=(f"Put back the version of the workflow '{name}' from {when}. What it replaced is kept "
                    "as an earlier version, so it can be put back too."),
            data={"record_change": self._card("Workflow put back", f"Workflow “{name}”",
                                              *_describe_workflow_change(before, after), f"workflow.{name}")},
        )


class WorkflowScheduleTool(_RecordTool):
    name = "workflow_schedule"
    RECORD = "schedule"
    description = (
        "Run a saved workflow on a schedule: give the workflow's name and exactly one of "
        "`cron` (5-field crontab), `run_at` (ISO date-time, once) or `interval_seconds`. "
        "The user approves on a card; Undo removes the schedule."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "workflow": {"type": "string"},
            "schedule_name": {"type": "string", "description": "Optional; defaults to the workflow's name."},
            "cron": {"type": "string"},
            "run_at": {"type": "string"},
            "interval_seconds": {"type": "integer", "minimum": 1},
        },
        "required": ["workflow"],
    }

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("schedule_name") or args.get("workflow") or "").strip()

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        wf = str(args.get("workflow") or "").strip()
        name = self._target(args)
        if await asyncio.to_thread(snap_workflow, self.platform, wf) is None:
            return ToolResult(ok=False, error=f"There is no workflow called {wf!r}.")
        # H-1: made inside Local only work, the schedule's runs are Local only
        # (the knob ``schedule_create`` stamps; the fire reads it). H-1
        # review: one whose steps would leave this network is never made.
        from ..scheduling.checks import local_only_problem
        from ..scheduling.tools import stamp_local_only

        payload = stamp_local_only({"workflow": wf})
        problem = await asyncio.to_thread(local_only_problem, self.platform, "workflow", payload)
        if problem:
            return ToolResult(ok=False, error=problem)
        try:
            await asyncio.to_thread(
                self.platform.scheduler.add_task,
                name,
                args.get("cron"),
                run_at=args.get("run_at"),
                interval_seconds=args.get("interval_seconds"),
                kind="workflow",
                payload=payload,
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        after = await asyncio.to_thread(snap_schedule, self.platform, name)
        return ToolResult(
            ok=True,
            output=f"Scheduled the workflow '{wf}' ({_describe_schedule(after)}).",
            data={"record_change": self._card("Workflow scheduled", f"Schedule “{name}”", None, _describe_schedule(after), f"schedule.{name}")},
        )


# --- channels


class ChannelToggleTool(_RecordTool):
    name = "channel_toggle"
    RECORD = "channel_mode"
    description = (
        "Turn a notification channel's two-way listening on or off: `mode` 'two_way' (people "
        "on the allowlist can message Iron Jarvis), 'chat' (they can chat with it), or 'off' "
        "(send only). The user approves on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "mode": {"type": "string", "enum": ["two_way", "chat", "off"]}},
        "required": ["name", "mode"],
    }

    def _now(self, args: dict[str, Any]) -> str:
        """The mode this change sets, so its Undo can tell a change since."""
        return str(args.get("mode") or "")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self._target(args)
        mode = str(args.get("mode") or "")
        before = await asyncio.to_thread(snap_channel, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=f"There is no channel called {name!r}.")
        if mode not in ("two_way", "chat", "off"):
            return ToolResult(ok=False, error="mode must be two_way, chat or off")
        cfg = copy.deepcopy(before)
        cfg["inbound_enabled"] = mode in ("two_way", "chat")
        cfg["chat_enabled"] = mode == "chat"
        if cfg["inbound_enabled"] and not cfg.get("allowed_senders"):
            return ToolResult(
                ok=False,
                error=f"The channel {name!r} has no allowlist yet — add who may message it on the Notifications page first.",
            )
        if (
            cfg["inbound_enabled"] and cfg.get("type") == "email"
            and not (cfg.get("imap_host") and cfg.get("password_secret"))
        ):
            return ToolResult(ok=False, error=EMAIL_TWO_WAY_NEEDS_IMAP.format(name=name))
        await asyncio.to_thread(apply_channel, self.platform, name, cfg)
        return ToolResult(
            ok=True,
            output=f"Channel '{name}' is now {_describe_channel(cfg)}.",
            data={"record_change": self._card("Channel changed", f"Channel “{name}”", _describe_channel(before), _describe_channel(cfg), f"channel.{name}")},
        )


#: The non-secret fields each channel type takes from chat; the token comes
#: through the secure card (vault name ``channel_<name>_token``).
#: v1.433.0 (Wave 1, A4): Discord takes NOTHING from chat. Its webhook URL IS
#: its credential (anyone holding it can post as the destination; the
#: Notifications page never hands it back, routes/comm.HIDDEN_VALUES), and it
#: was a plain tool argument, so it reached the model and the tool log. It now
#: comes through the same secure card as a Telegram or Slack token; the card
#: writes it where the Notifications page keeps it (``webhook_url`` in the
#: destination's own settings — settings/credentials.CredentialStore), so the
#: destination works the same whichever door saved it.
_CHANNEL_FIELDS = {
    "telegram": ("chat_id",),
    "slack": ("channel",),
    "discord": (),
    # v1.435.0 (Wave 3 group H): email — the mail server for sending, From
    # and Send-to from chat; the password through the secure card. ``port``
    # (587) and ``username`` (the From address) may be left out.
    "email": ("host", "from_addr", "to_addr"),
}

#: Review (v1.442.0): an email destination's mail servers are NAMES ("smtp.gmail.com"):
#: letters, digits, dots and dashes, starting with a letter or digit — never a
#: ``user:password@``, a path or a URL (the port goes in its own field).
_MAIL_SERVER = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}")
MAIL_SERVER_NAME = (
    "`{field}` must be a mail server name such as smtp.gmail.com or imap.gmail.com: letters, digits, "
    "dots and dashes only, with the port in its own field. A password never goes in it: the secure card "
    "asks for that."
)
#: Review (v1.442.0): two-way email READS a mailbox, so it needs its mail
#: server for reading - the Notifications page refuses it the same way
#: (daemon.routes.comm._channel_config_problem).
EMAIL_TWO_WAY_NEEDS_IMAP = (
    "The email destination {name!r} has no mail server for reading (IMAP host) yet, so it cannot listen. "
    "Add its IMAP host, such as imap.gmail.com, on that destination in Settings › Connections › "
    "Notifications first."
)

#: v1.435.0: a password (or any secret-named value) handed to channel_connect.
PASSWORD_NOT_IN_CHAT = (
    "A password never goes through chat. Call channel_connect again without `{field}`: "
    "a secure card asks the user for it."
)
_EMAIL_ADDRESS = re.compile(r"^[^@\s]{1,64}@[^@\s.]{1,63}(?:\.[^@\s.]{1,63}){1,8}$")

#: v1.433.0 (Wave 1, A4): the refusal a call carrying a webhook URL gets —
#: before any card, and its log row keeps no URL (``redact_args``).
WEBHOOK_NOT_IN_CHAT = (
    "A webhook URL works like a password, so it never goes through chat. Call channel_connect "
    "again without `webhook_url`: a secure card asks the user for it."
)

#: A Discord or Slack incoming-webhook address anywhere in a value: masked
#: whole in a log row (the path IS the key). Discord's API takes an optional
#: version in the path (``/api/v10/webhooks/…``, the form its own docs show) —
#: matched too (v1.433.0 review).
_WEBHOOK_URL_RX = re.compile(
    r"(?i)https?://[^\s\"'<>]*(?:discord(?:app)?\.com/api(?:/v\d+)?/webhooks|hooks\.slack\.com)/[^\s\"'<>]*"
)


def masked_args(value: Any, *, full: Any = None) -> Any:
    """``value`` (a tool call's arguments) safe for the tool log, the approval
    card and the stream (v1.433.0, Wave 1 A4): every string through
    ``detections.redact.mask`` (``postgresql://me:***@host``,
    ``password=***``, ``Bearer ***``…) and any incoming-webhook address
    replaced whole; a dict key ``full(key)`` answers True for is replaced
    whole (a token field). Never raises; non-strings pass through."""
    from ..detections.redact import MASK, mask

    try:
        if isinstance(value, str):
            return _WEBHOOK_URL_RX.sub(MASK, mask(value))
        if isinstance(value, dict):
            out: dict[Any, Any] = {}
            for k, v in value.items():
                if full is not None and v not in (None, "") and full(str(k)):
                    out[k] = MASK
                else:
                    out[k] = masked_args(v, full=full)
            return out
        if isinstance(value, list):
            return [masked_args(v, full=full) for v in value]
    except Exception:  # noqa: BLE001 — a log row never carries what could not be read
        return MASK
    return value


class ChannelConnectTool(_RecordTool):
    name = "channel_connect"
    RECORD = "channel"
    description = (
        "Add a notification channel so Iron Jarvis can message the user: `type` telegram "
        "(needs `chat_id`), slack (needs `channel`, e.g. #general), discord (needs nothing "
        "else) or email (needs `host`, the mail server for sending such as smtp.gmail.com, "
        "`from_addr` and `to_addr`; `port` and `username` are optional, and `imap_host` (the mail server "
        "for READING, such as imap.gmail.com) is needed only for two-way listening, so a rule can act on new "
        "mail). Never ask for a token, "
        "a password or a webhook URL in chat — the user pastes it into the secure card this "
        "shows. The user approves on a card; Undo removes the channel."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "type": {"type": "string", "enum": sorted(_CHANNEL_FIELDS)},
            "chat_id": {"type": "string"},
            "channel": {"type": "string"},
            "host": {"type": "string"},
            "port": {"type": "integer"},
            "username": {"type": "string"},
            "from_addr": {"type": "string"},
            "to_addr": {"type": "string"},
            "imap_host": {"type": "string"},
            "imap_port": {"type": "integer"},
        },
        "required": ["name", "type"],
    }
    # v1.489.0: what only the user knows about a destination (never a token,
    # a password or a webhook address: those go on the secure card) is asked
    # for on a card when the model leaves it out (tools/details).
    user_details = {
        "chat_id": {"title": "Your Telegram chat id", "what": "the Telegram chat id",
                    "description": "The number Telegram gives your chat with the bot, for example 123456789"},
        "channel": {"title": "The Slack channel", "what": "the Slack channel",
                    "description": "For example #general"},
        "host": {"title": "Your mail server for sending", "what": "the mail server for sending",
                 "description": "For example smtp.gmail.com"},
        "from_addr": {"title": "The address the mail is sent from", "what": "the From address",
                      "description": "For example you@example.com"},
        "to_addr": {"title": "The address the mail is sent to", "what": "the address to send to",
                    "description": "For example you@example.com"},
    }
    user_details_lead = "To set up this destination, Iron Jarvis needs a little more."

    def missing_details(self, args: dict[str, Any], ctx: Any = None) -> dict[str, dict[str, Any]]:
        """Only the fields the chosen `type` needs (``_CHANNEL_FIELDS``)."""
        given = args if isinstance(args, dict) else {}
        ctype = str(given.get("type") or "").strip().lower()
        return {
            f: self.user_details[f]
            for f in _CHANNEL_FIELDS.get(ctype, ())
            if f in self.user_details and not str(given.get(f) or "").strip()
        }

    @staticmethod
    def _secret_arg(args: dict[str, Any]) -> str:
        """v1.435.0: the first secret-named argument a call carries (an email
        ``password``), or "" — refused before any card, like a webhook URL."""
        from ..mcp.secrets import is_secret_key

        return next(
            (str(k) for k, v in dict(args or {}).items()
             if k != "name" and is_secret_key(str(k)) and str(v or "").strip()),
            "",
        )

    @staticmethod
    def _bad_server(args: dict[str, Any]) -> str:
        """Review (v1.442.0): the first mail-server field that is not a server
        NAME (a ``user:password@`` in it, a path, a URL), or "". An email
        destination's servers are names; anything else is refused before any
        card, and is never shown or logged as written."""
        for f in ("host", "imap_host"):
            v = str((args or {}).get(f) or "").strip()
            if v and not _MAIL_SERVER.fullmatch(v):
                return f
        return ""

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """v1.433.0 (Wave 1, A4): never a webhook URL or a token in the log,
        the approval card or the stream — even one a model passed anyway.
        Review (v1.442.0): nor a mail server that is not a server name (it can
        carry a ``user:password@``, which ``mask`` does not read without a
        scheme)."""
        from ..mcp.secrets import is_secret_key

        out = masked_args(dict(args or {}), full=is_secret_key)
        if isinstance(out, dict):
            from ..detections.redact import MASK

            for f in ("host", "imap_host"):
                v = str(out.get(f) or "").strip()
                if v and not _MAIL_SERVER.fullmatch(v):
                    out[f] = MASK
        return out

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """A call carrying a webhook URL is refused by ``execute`` and changes
        nothing, so it is no approval card either (the v1.227.0 rule "an
        Allow that cannot run is a lie"). Everything else keeps the card."""
        if str((args or {}).get("webhook_url") or "").strip() or self._secret_arg(args) or self._bad_server(args):
            return SpendCheck(ask=False, cost_note="changes nothing by itself")
        return None

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        if str(args.get("webhook_url") or "").strip():
            return ToolResult(ok=False, error=WEBHOOK_NOT_IN_CHAT)
        _secret = self._secret_arg(args)
        if _secret:
            return ToolResult(ok=False, error=PASSWORD_NOT_IN_CHAT.format(field=_secret))
        _bad = self._bad_server(args)
        if _bad:
            # Never echoes the value (it may carry a password).
            return ToolResult(ok=False, error=MAIL_SERVER_NAME.format(field=_bad))
        name = self._target(args)
        ctype = str(args.get("type") or "").strip().lower()
        if not _CHANNEL_NAME.match(name):
            return ToolResult(ok=False, error="A channel name starts with a letter: letters, digits, - and _ only.")
        if ctype not in _CHANNEL_FIELDS:
            return ToolResult(ok=False, error=f"type must be one of {', '.join(sorted(_CHANNEL_FIELDS))}")
        if await asyncio.to_thread(snap_channel, self.platform, name) is not None:
            return ToolResult(ok=False, error=f"A channel called {name!r} already exists.")
        cfg: dict[str, Any] = {"type": ctype}
        for f in _CHANNEL_FIELDS[ctype]:
            v = str(args.get(f) or "").strip()
            if not v:
                return ToolResult(ok=False, error=f"{ctype} needs `{f}`.")
            cfg[f] = v
        if ctype == "email":
            # v1.435.0 (Wave 3 group H): the page's own fields
            # (comm.channels.EmailChannel reads them), checked here.
            for f in ("from_addr", "to_addr"):
                if not _EMAIL_ADDRESS.match(cfg[f]):
                    return ToolResult(ok=False, error=f"`{f}` must be an email address.")
            if args.get("port") not in (None, ""):
                try:
                    port = int(args["port"])
                except (TypeError, ValueError):
                    port = 0
                if not 0 < port < 65536:
                    return ToolResult(ok=False, error="`port` must be a number such as 587.")
                cfg["port"] = port
            cfg["username"] = str(args.get("username") or "").strip() or cfg["from_addr"]
            # v1.442.0 (chat-first plan Wave 7, group A): the mail server for
            # READING (comm.channels.EmailChannel.poll; supports_inbound needs
            # it) — so a rule on new mail can hear it once two-way is on.
            imap = str(args.get("imap_host") or "").strip()
            if imap:
                cfg["imap_host"] = imap  # a server name (checked above, _bad_server)
                if args.get("imap_port") not in (None, ""):
                    try:
                        iport = int(args["imap_port"])
                    except (TypeError, ValueError):
                        iport = 0
                    if not 0 < iport < 65536:
                        return ToolResult(ok=False, error="`imap_port` must be a number such as 993.")
                    cfg["imap_port"] = iport
        requests: list[dict[str, Any]] = []
        if ctype in ("telegram", "slack"):
            cfg["token_secret"] = f"channel_{name}_token"
            requests.append(
                {
                    "name": f"channel.{name}",
                    "label": f"{ctype.title()} token for “{name}”",
                    "help": "Telegram: from @BotFather. Slack: the bot token (xoxb-…).",
                    "why": f"to finish connecting {ctype.title()}",
                    "request_id": new_id("seq"),
                }
            )
        elif ctype == "discord":
            # The card writes the URL into this destination's settings, where
            # the Notifications page keeps it (settings/credentials).
            requests.append(
                {
                    "name": f"channel.{name}",
                    "label": f"Discord webhook URL for “{name}”",
                    "help": "In Discord: the channel's settings, then Integrations, then Webhooks, then Copy Webhook URL.",
                    "why": "to finish connecting Discord",
                    "request_id": new_id("seq"),
                }
            )
        elif ctype == "email":
            # v1.435.0: the card writes the password to the vault row the
            # destination reads (`password_secret`; credentials.resolve_secret
            # answers `channel_<name>_token` for `channel.<name>`).
            cfg["password_secret"] = f"channel_{name}_token"
            requests.append(
                {
                    "name": f"channel.{name}",
                    "label": f"Email password for “{name}” ({cfg['username']})",
                    "help": "For Gmail or Outlook, use an app password from your account's security page, not your sign-in password.",
                    "why": "to finish connecting email",
                    "request_id": new_id("seq"),
                }
            )
        await asyncio.to_thread(apply_channel, self.platform, name, cfg)
        what = {"discord": "webhook URL", "email": "password"}.get(ctype, "token")
        waiting = f" — paste its {what} into the secure card to finish" if requests else ""
        return ToolResult(
            ok=True,
            output=f"Added the {ctype} channel '{name}'{waiting}. Never ask for the {what} in chat.",
            data={
                "record_change": self._card("Channel added", f"Channel “{name}”", None, _describe_channel(cfg), f"channel.{name}"),
                "secret_requests": requests,
            },
        )


# --- apps


def _oauth_client_ready(platform: Any, provider: str) -> bool:
    """Could a sign-in for this OAuth app START right now (an OAuth client is
    registered)? The connections registry's own row, the one the Directory
    card reads (v1.353.0, G45). BLOCKING: callers hop off the loop. Unsure is
    True, so nothing extra is said on a guess. Never raises (v1.354.0, G39)."""
    try:
        rows = platform.connections.status()
        for r in rows or []:
            if r.get("provider") == provider:
                return bool(r.get("oauth_client_configured"))
        return True
    except Exception:  # noqa: BLE001 - unsure = say nothing extra
        return True


def _oauth_signed_in(platform: Any, provider: str) -> bool:
    """Is this OAuth app's account signed in? The connections registry's own
    row (the Directory card reads the same ``status()``). BLOCKING (database
    reads): callers hop off the loop. Unsure (no registry, a fault) is False,
    so the call answers as before. Never raises (v1.353.0 re-review)."""
    try:
        rows = platform.connections.status()
        return any(
            r.get("provider") == provider and bool(r.get("connected")) for r in rows or []
        )
    except Exception:  # noqa: BLE001 — unsure = not signed in
        return False


def signin_hint(conn: Any) -> str:
    """The sentence an app that SIGNS IN on this PC (Microsoft 365) adds to
    a chat connect, or ``""`` for every other app (v1.356.0 re-review, G60).

    The Directory card says "It works once you sign in…" beside its press;
    the chat's door said only "Connected", so the model reported the app
    ready and the next calendar question failed on a pack nobody had signed
    in to. The words are the card's own press ("Sign in to Microsoft") and
    where it is — never a command line."""
    if not getattr(conn, "signin_args", None):
        return ""
    from ..connectors.app_names import APPS_PLACE

    who = getattr(conn, "signin_name", "") or getattr(conn, "name", "")
    return (
        f' It works once the user signs in: "Sign in to {who}" on its card in'
        f" {APPS_PLACE} opens a pane with a web address and a code; tell the"
        " user to press it."
    )


#: v1.490.5: what ``app_connect`` says when it shows the calendar link's
#: secure card. True of an .ics link: it is read, never written to.
CALENDAR_CARD_WORDS = (
    "A secure card for the calendar link is shown to the user. Iron Jarvis reads a calendar "
    "(Google, Outlook, iCloud) through its private calendar link: it can read the "
    "appointments, it cannot add or change them. Wait for the user to save the link; never "
    "ask for it in chat. The setting Calendar reminders (calendar_trigger_enabled) makes "
    "Iron Jarvis act on what it reads."
)
CALENDAR_SAVED_WORDS = " A calendar link is already saved; saving a new one replaces it."


class AppConnectTool(_RecordTool):
    name = "app_connect"
    RECORD = "app"
    description = (
        "Connect an app from the Directory (\"connect my Notion\") so its tools are available: "
        "`app` is the connector id (notion, github, sentry, slack, stripe, brave_search, "
        "google_maps, postgres, filesystem, fetch, memory, …). Non-secret settings go in "
        "`values`; a token is pasted into the secure card this shows — never ask for it in "
        "chat. The user approves on a card; Undo disconnects it. To add the extension Notion, "
        "Linear or Sentry hosts itself (\"add Notion\"; signed in to on its own page, no token), use "
        "mcp_server_add with `address` instead. Apps that sign in through "
        "the browser (google_drive, onedrive, dropbox) and the browser itself are set up on "
        "their own pages: the call says whether one is connected, and where to connect it "
        "when it is not. A calendar (Google, Outlook, iCloud) is connected here too: `app` "
        "\"calendar\" shows the secure card for its private calendar link."
    )
    input_schema = {
        "type": "object",
        "properties": {"app": {"type": "string"}, "values": {"type": "object"}},
        "required": ["app"],
    }

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("app") or "").strip().lower()

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """v1.433.0 (Wave 1, A4): the log, the approval card and the stream
        never carry a credential a model put in ``values`` — a token field
        (the app's own secret fields, or an unknown key named like one) is
        replaced whole, and every other value goes through the mask
        (``postgresql://me:***@host/db`` keeps the host the user approves)."""
        from ..connectors.catalog import get_connector
        from ..mcp.secrets import is_secret_key

        try:
            conn = get_connector(self._target(args))
        except Exception:  # noqa: BLE001
            conn = None
        fields = {f.name: f.kind for f in (getattr(conn, "fields", None) or [])}

        def full(key: str) -> bool:
            kind = fields.get(key)
            return kind == "secret" if kind is not None else is_secret_key(key)

        from ..detections.redact import MASK

        out: dict[str, Any] = {}
        for k, v in dict(args or {}).items():
            if k == "values" and isinstance(v, dict):
                out[k] = masked_args(v, full=full)
            elif k != "app" and v not in (None, "") and is_secret_key(str(k)):
                out[k] = MASK
            else:
                out[k] = masked_args(v)
        return out

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """No "connect an app" approval card for a call that CHANGES NOTHING
        (v1.353.0 integrate; the v1.227.0 rule "an Allow that cannot run is a
        lie"). Two shapes:

        * an app that cannot be connected from chat -- one that signs in
          through the browser (Google Drive, OneDrive, Dropbox, Gmail), the
          browser itself, or no app at all: the call answers with where it IS
          connected and leaves the fix button (``doors.failure_door_for``);
        * an app whose one secret is an API key (Pixio): the call only shows
          the SECURE key card, which is its own consent -- nothing is saved
          until the user pastes a key there.

        Everything else (an MCP app that is connected the moment the call
        runs) keeps the card: ``None`` = the ordinary permission verdict. A
        DENY rule still refuses all of it (the lanes read ``ask`` only when
        the mode is not DENY)."""
        from ..connectors.catalog import get_connector

        conn = get_connector(self._target(args))
        if conn is None or conn.connect_via in ("oauth", "api_key") or getattr(conn, "locked", ""):
            # v1.428.0: a LOCKED app is set up only from its card — this call
            # answers where, and changes nothing.
            return SpendCheck(ask=False, cost_note="changes nothing by itself")
        if _card_arg_with_password(conn, (args or {}).get("values")) is not None:
            # v1.433.0 (Wave 1, A4): refused by ``execute`` (the secure card
            # collects a connection string with a password) — no card.
            return SpendCheck(ask=False, cost_note="changes nothing by itself")
        # v1.356.0 integrate (G78): a saved app the user switched off — the
        # call only says so (``execute``), so it is no card either.
        platform = getattr(self, "platform", None)
        if platform is not None:
            from ..connectors.service import pack_on

            try:
                saved = await asyncio.to_thread(snap_app, platform, conn.id)
            except Exception:  # noqa: BLE001 — a verdict read never breaks the turn
                saved = None
            if saved is not None and not pack_on(saved):
                return SpendCheck(ask=False, cost_note="changes nothing by itself")
        return None

    async def _calendar_card(self) -> ToolResult:
        """The secure card for the private calendar link (v1.490.5). Nothing
        is saved by this call: the card is the consent, as for an API-key app
        (``spend_check`` answers "changes nothing" for an id that is no
        catalog app). The words say what the link can and cannot do: seen
        live, a model told the user appointments could be ADDED through it."""
        from .credentials import resolve_secret
        from .records_apps import CALENDAR_SECRET

        sdef, _arg, _vault = resolve_secret(CALENDAR_SECRET)
        try:
            saved = bool(await asyncio.to_thread(self.platform.secrets.exists, CALENDAR_SECRET))
        except Exception:  # noqa: BLE001 — not knowing is not a reason to fail the card
            saved = False
        req = {
            "name": CALENDAR_SECRET,
            "label": sdef.label,
            "help": sdef.help,
            "why": "to connect your calendar",
            "request_id": new_id("seq"),
        }
        return ToolResult(
            ok=True,
            output=CALENDAR_CARD_WORDS + (CALENDAR_SAVED_WORDS if saved else ""),
            data={"secret_requests": [req], "calendar": True, "already_saved": saved},
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..connectors.catalog import CATALOG, get_connector
        from ..connectors.service import _secret_name

        cid = self._target(args)
        conn = get_connector(cid)
        if conn is None:
            from ..connectors.catalog import get_link_card

            # v1.353.0 integrate: the browser is set up on its own page (the
            # Directory's "Your browser" card points there) -- say where,
            # instead of "there is no app called 'puppeteer'". The failed
            # call leaves the "Pair your browser" button (doors.failure_door_for).
            if get_link_card(cid) is not None:
                # v1.353.0 re-review: worded so it is true whether or not a
                # browser is already paired (this call cannot tell).
                return ToolResult(
                    ok=False,
                    error=(
                        "The browser isn't connected from chat: it is set up in "
                        "Settings › Connections › Browser (pair the Iron Jarvis browser "
                        "add-on there, and turn on browser access)."
                    ),
                )
            # v1.490.5: a calendar is CONNECTED from here. Iron Jarvis reads
            # one by its private calendar link, and `app_disconnect` already
            # takes that link off (v1.489.0), so "hook up my Google calendar"
            # is this tool's job too: it shows the link's secure card, the
            # same one `config_secret` shows. (v1.484.0 answered with a
            # refusal that named config_secret: one more step for nothing.)
            from .records_apps import names_calendar

            if names_calendar(cid):
                return await self._calendar_card()
            known = ", ".join(c.id for c in CATALOG)
            return ToolResult(ok=False, error=f"There is no app called {cid!r}. Known: {known}.")
        if conn.connect_via == "oauth":
            # v1.353.0 re-review: an app the user ALREADY signed in to is not
            # sent to connect it again. "find my tax files in Google Drive"
            # arms this tool (the drive words, v1.353.0 integrate), and a
            # failed call leaves "Connect Google Drive in Settings"
            # (doors.failure_door_for) — on a signed-in Drive that button and
            # "connect it from the Connections page" were both untrue. The
            # Directory's own answer (connections.status, off the loop).
            # The account name stays out of the answer (it would reach the model).
            if await asyncio.to_thread(_oauth_signed_in, self.platform, conn.provider):
                return ToolResult(
                    ok=True,
                    output=(
                        f"{conn.name} is already connected. Its files reach chat through a "
                        "memory base: if none points at one of its folders yet, the user can add "
                        "one on the Memory page."
                    ),
                    data={"app": conn.id, "already_connected": True},
                )
            # v1.354.0 (G39, with G45's words): the one-time setup an app
            # needs OUTSIDE Iron Jarvis is said BEFORE the user goes to
            # connect it, while no OAuth client is registered.
            from ..connectors.app_names import _needs_words

            needs = ""
            if conn.needs and not await asyncio.to_thread(
                _oauth_client_ready, self.platform, conn.provider
            ):
                needs = _needs_words(conn.needs)
            return ToolResult(
                ok=False,
                error=(
                    f"{conn.name} signs in through the browser — connect it from the"
                    f" Connections page.{needs}"
                ),
            )
        if conn.connect_via == "api_key":
            req = {
                "name": f"connection.{conn.provider}",
                "label": f"{conn.name} API key",
                "help": "",
                "why": f"to connect {conn.name}",
                "request_id": new_id("seq"),
            }
            return ToolResult(
                ok=True,
                output=f"A secure card for the {conn.name} key is shown. Never ask for it in chat.",
                data={"secret_requests": [req]},
            )
        values = args.get("values") if isinstance(args.get("values"), dict) else {}
        # v1.433.0 (Wave 1, A4): a connection string WITH its password is
        # never taken from chat — the secure card collects it (below), as it
        # does a token. Refused before anything is saved; the log row keeps
        # only the masked text (``redact_args``).
        _pw = _card_arg_with_password(conn, values)
        if _pw is not None:
            return ToolResult(
                ok=False,
                error=CONNECTION_NOT_IN_CHAT.format(label=_pw.label, name=conn.name, id=conn.id, field=_pw.name),
            )
        # v1.356.0 integrate (G78): an app the user SWITCHED OFF is still
        # saved, with its key — "connect my Slack" must not walk into the
        # connect flow and ask for the token again on the secure card. Say it
        # is off and where it is turned back on (the switch keeps the key).
        _saved = await asyncio.to_thread(snap_app, self.platform, conn.id)
        if _saved is not None:
            from ..connectors.app_names import APPS_PLACE
            from ..connectors.service import pack_on

            if not pack_on(_saved):
                # Not ok: nothing was connected, so the page must not turn the
                # app on for this chat (lib/appConnect.appConnectIds reads ok).
                return ToolResult(
                    ok=False,
                    error=(
                        f"{conn.name} is already added but switched off by the user, so its "
                        "tools are not loaded. It keeps its key: the user turns it back on with "
                        f"its switch in Settings › Tools or on its card in {APPS_PLACE}. "
                        "Never ask for its token again."
                    ),
                    data={"app": conn.id, "switched_off": True},
                )
        # v1.351.0 (G15): an app that is ALREADY connected and working is not
        # connected again — no card asking for a token it has, no record
        # change, no "waiting for its token". The page turns the app on for
        # this chat when it sees this call succeed (chat/page.tsx,
        # lib/appConnect.appConnectIds), which is what the sentence promises.
        if not values:
            have = await asyncio.to_thread(snap_app, self.platform, conn.id)
            live = len(self.platform.registry.mcp_names(conn.id)) if have is not None else 0
            if have is not None and live:
                # v1.351.0 integrate: an app with a token says how to replace
                # an expired one (`app.<id>` resolves to its first token field,
                # credentials._resolve_app); an app with none says nothing.
                from ..mcp.sign_in import is_sign_in_row

                _renew = (
                    # Next leaps 45-c: the extension its company hosts,
                    # added from chat under this card's id, signs in on its
                    # own page: it has no token to replace.
                    ""
                    if is_sign_in_row(have)
                    else f" If its token stopped working, config_secret with name app.{conn.id} "
                    "shows a secure card to replace it."
                    if any(f.kind == "secret" for f in conn.fields)
                    # v1.433.0 (Wave 1, A4): a connection string comes the same way.
                    else f" If its {card_arg_fields(conn)[0].label.lower()} changed, config_secret with "
                    f"name app.{conn.id} shows a secure card to replace it."
                    if card_arg_fields(conn)
                    else ""
                )
                return ToolResult(
                    ok=True,
                    output=(
                        f"{conn.name} is already connected ({live} {'tool' if live == 1 else 'tools'}). "
                        "It is on for this chat now; its tools can be used from the next message."
                        + _renew
                        + signin_hint(conn)
                    ),
                    data={"app": conn.id, "already_connected": True, "tools_loaded": live},
                )
        if getattr(conn, "locked", ""):
            # v1.428.0: Microsoft 365 is LOCKED DOWN for client data (read and
            # draft only, one account, its own lock, the user's own models) —
            # set up from its card, where the person types the account and the
            # firm's app, never from a model's arguments.
            from ..connectors.app_names import APPS_PLACE
            from ..connectors.service import LOCKED_ELSEWHERE

            return ToolResult(
                ok=False,
                error=LOCKED_ELSEWHERE.format(name=conn.name).replace(
                    "Settings › Connections", APPS_PLACE
                ),
                data={"app": conn.id, "locked": True},
            )
        cfg_args = list(conn.args)
        # v1.356.0 integrate (G60, lane 6D's review): the settings the pack
        # ALWAYS starts with (Microsoft 365's tool filter) — the Directory's
        # Connect writes them (service.pack_body), so must this door, or the
        # pack loads every tool its server has and its card offers no Sign in.
        env: dict[str, str] = dict(getattr(conn, "env", None) or {})
        env_secrets: dict[str, str] = {}
        requests: list[dict[str, Any]] = []
        # v1.433.0 (Wave 1, A4): one list of what a secure card collects —
        # secret fields AND credential-carrying arguments — so the card's name
        # here (`app.<id>[__FIELD]`) is the one credentials._resolve_app reads.
        _cards = card_fields(conn)
        multi = len(_cards) > 1
        _card_args = {id(g) for g in card_arg_fields(conn)}
        arg_card: dict[str, str] = {}
        for f in conn.fields:
            if f.kind == "secret":
                env_secrets[f.name] = _secret_name(conn.id, f.name)
                if not f.optional:
                    requests.append(
                        {
                            "name": f"app.{conn.id}" + (f"__{f.name}" if multi else ""),
                            "label": f.label,
                            "help": getattr(f, "help", "") or "",
                            "why": f"to connect {conn.name}",
                            "request_id": new_id("seq"),
                        }
                    )
                continue
            val = str(values.get(f.name, "")).strip()
            if not val and id(f) in _card_args and not f.optional:
                # The secure card collects it: the vault holds the whole
                # argument (``arg_secrets``) and the row a placeholder.
                from ..detections.redact import MASK

                idx = card_arg_index(conn, f)
                cfg_args[idx] = MASK
                arg_card[str(idx)] = _secret_name(conn.id, f.name)
                requests.append(
                    {
                        "name": f"app.{conn.id}" + (f"__{f.name}" if multi else ""),
                        "label": f.label,
                        "help": getattr(f, "help", "") or "",
                        "why": f"to connect {conn.name}",
                        "request_id": new_id("seq"),
                    }
                )
                continue
            if not val:
                if not f.optional:
                    return ToolResult(ok=False, error=f"{conn.name} needs `{f.name}` ({f.label}) in values.")
                continue
            if getattr(f, "options", None):
                # v1.356.0 integrate (G60): a choice is answered from its list,
                # never typed free — the Directory's door refuses the same
                # (service.choice_refusal). "work" is not a Microsoft authority.
                from ..connectors.catalog import option_for

                if option_for(f, val) is None:
                    allowed = ", ".join(f"`{o.value}` ({o.label})" for o in f.options)
                    return ToolResult(
                        ok=False,
                        error=f"{conn.name} needs `{f.name}` to be one of {allowed}.",
                    )
            if f.kind == "arg":
                cfg_args = [a.replace(f"<{f.name}>", val) for a in cfg_args]
            else:
                env[f.name] = val
        # v1.351.0 (G12): a value typed into an ARGUMENT (Postgres's
        # `postgresql://me:password@host/db`) is kept in the vault like any
        # pack's argument secret: config.toml holds the masked text, the vault
        # the real one, and the pack launches with the real one. A reconnect
        # with a DIFFERENT value never overwrites the row the prior config
        # names (`keep_others`): Undo restores that config, and must launch
        # the value it shows (v1.351.0 review).
        from ..mcp.secrets import split_args, store_arg_secrets

        cfg_args, arg_values = split_args(cfg_args)
        arg_secrets: dict[str, str] = {}
        if arg_values:
            try:
                arg_secrets = await asyncio.to_thread(
                    store_arg_secrets, self.platform.secrets, conn.id, arg_values, keep_others=True
                )
            except Exception as exc:  # noqa: BLE001 — names only, never the value
                return ToolResult(
                    ok=False,
                    error=f"The vault could not keep {conn.name}'s private setting ({type(exc).__name__}); nothing was connected.",
                )
        if arg_card:
            arg_secrets = {**arg_secrets, **arg_card}
        from ..connectors.catalog import is_remote

        if is_remote(conn):
            # v1.355.0 (G44): a server reached over the network (GitHub's own)
            # — the row the one add door stores for it: the token the secure
            # card saves is sent as "Authorization: Bearer <token>", its vault
            # row named by `_secret_name` (`mcp.<id>.auth.value`).
            from ..connectors.service import REMOTE_AUTH_FORMAT, REMOTE_AUTH_HEADER

            cfg: dict[str, Any] = {"name": conn.id, "transport": conn.transport, "url": conn.url}
            if conn.auth_field:
                cfg["auth"] = {
                    "header": REMOTE_AUTH_HEADER,
                    "format": REMOTE_AUTH_FORMAT,
                    "secret": _secret_name(conn.id, conn.auth_field),
                }
            if env:
                cfg["headers"] = env
        else:
            cfg = {"name": conn.id, "command": conn.command, "args": cfg_args}
            if arg_secrets:
                cfg["arg_secrets"] = arg_secrets
            if env:
                cfg["env"] = env
            if env_secrets:
                cfg["env_secrets"] = env_secrets
        before = await asyncio.to_thread(snap_app, self.platform, conn.id)
        # A pack waiting for its token is saved now and loaded when the card
        # stores it (credentials.CredentialStore); one with no token loads now.
        loaded = await asyncio.to_thread(apply_app, self.platform, conn.id, cfg, load=not requests)
        # v1.358.0: a pack that loaded NO tools did not start — the next start
        # runs the same loader and will not make it start either. It is never
        # "saved — loads at the next start": say it did not start and why.
        not_started = not requests and not loaded
        state = (
            "waiting for its token" if requests
            else (f"{loaded} tools" if loaded else NOT_STARTED_STATE)
        )
        # v1.354.0 (G39, G45's words): an app that needs a one-time setup
        # outside Iron Jarvis (Gmail's Google OAuth client) says so with the
        # connect, so the model can tell the user why it may not start yet.
        _needs = ""
        if conn.needs and not loaded:
            from ..connectors.app_names import APPS_PLACE, _needs_words

            _needs = (
                _needs_words(conn.needs).rstrip(".")
                + f"; its card in {APPS_PLACE} shows how."
            )
        if not_started:
            output = (
                f"Saved {conn.name}, but it did not start, so its tools are not in this chat"
                f"{_why_not_started(conn.id, has_needs=bool(_needs))} Never ask for a token in"
                f" chat.{_needs}"
            )
        else:
            # v1.356.0 re-review (G60): an app that signs in on this PC says
            # what is still to do, and where (only when nothing is waiting for
            # a token — the secure card comes first then).
            output = (
                f"Connected {conn.name} ({state}). Never ask for a token in chat.{_needs}"
                + ("" if requests else signin_hint(conn))
            )
        return ToolResult(
            ok=True,
            output=output,
            data={
                "record_change": self._card(
                    "App saved" if not_started else "App connected",
                    conn.name, "connected" if before else None, state, f"app.{conn.id}",
                ),
                "secret_requests": requests,
                # v1.442.0 (chat-first plan Wave 7, group A): a saved app that
                # did not start leaves the button to its card
                # (daemon.doors.door_for), where its setup is — Gmail's
                # one-time Google developer setup.
                **({"app": conn.id, "not_started": True, "needs_setup": bool(_needs)} if not_started else {}),
            },
        )


# --- webhooks


class WebhookUpdateTool(_RecordTool):
    name = "webhook_update"
    RECORD = "webhook"
    description = (
        "Change a webhook (by its `slug`): pause or resume it with `enabled`; for an outbound "
        "webhook also where it sends (`target_url`) or which `event_types` it sends. The user "
        "approves on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "slug": {"type": "string"},
            "enabled": {"type": "boolean"},
            "target_url": {"type": "string"},
            "event_types": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["slug"],
    }

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("slug") or "").strip()

    def redact_args(self, args: dict[str, Any]) -> dict[str, Any]:
        """Fourth fix plan PG1 (D6): the card, the ledger and the chat history
        carry the new address's HOST only — a webhook address can be its own
        secret."""
        out = dict(args or {})
        url = out.get("target_url")
        if isinstance(url, str) and url.strip():
            out["target_url"] = _webhook_host_only(url)
        return out

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """Fourth fix plan PG1: pointing an outbound webhook at a NEW address
        sends Iron Jarvis's events there from now on, so it asks every time,
        whatever grant or level the tool has (``webhook_add``'s own check,
        ``webhooks.tools.outbound_address_check``). No new address (a pause, a
        resume, other event types), an incoming webhook, no such webhook (each
        refused or unchanged by ``execute``) or the same address: no opinion,
        the tool's own level decides as before."""
        url = (args or {}).get("target_url")
        if not isinstance(url, str) or not url.strip():
            return None
        try:
            before = await asyncio.to_thread(snap_webhook, self.platform, self._target(args))
        except Exception:  # noqa: BLE001 — unsure: the ordinary card
            return None
        if before is None or before.get("direction") != "outbound":
            return None
        old = str(before.get("target_url") or "").strip()
        if url.strip() == old:
            return None
        from ..webhooks.tools import outbound_address_check

        return outbound_address_check(url, old_url=old, note=f"webhook “{before.get('slug')}”")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        slug = self._target(args)
        before = await asyncio.to_thread(snap_webhook, self.platform, slug)
        if before is None:
            return ToolResult(ok=False, error=f"There is no webhook called {slug!r}.")
        url = args.get("target_url")
        url = url.strip() if isinstance(url, str) and url.strip() else None
        types = args.get("event_types") if isinstance(args.get("event_types"), list) else None
        enabled = args.get("enabled") if isinstance(args.get("enabled"), bool) else None
        if url is None and types is None and enabled is None:
            return ToolResult(ok=False, error="Say what to change: enabled, target_url or event_types.")
        if before["direction"] != "outbound" and (url is not None or types is not None):
            return ToolResult(
                ok=False, error=f"{slug!r} receives calls; it has no target or event types — only `enabled` can change."
            )
        try:
            await asyncio.to_thread(
                apply_webhook_update, self.platform, before, url=url, types=types, enabled=enabled
            )
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        after = await asyncio.to_thread(snap_webhook, self.platform, slug)
        old, new = _describe_webhook(before), _describe_webhook(after)
        return ToolResult(
            ok=True,
            output=f"Changed the webhook '{slug}': {old} → {new}.",
            data={"record_change": self._card("Webhook changed", f"Webhook “{slug}”", old, new, f"webhook.{slug}")},
        )


class WebhookDeleteTool(_RecordTool):
    name = "webhook_delete"
    RECORD = "webhook"
    description = "Remove a webhook (by its `slug`). The user approves on a card; Undo brings it back as it was."
    input_schema = {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]}

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("slug") or "").strip()

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        slug = self._target(args)
        before = await asyncio.to_thread(snap_webhook, self.platform, slug)
        if before is None:
            return ToolResult(ok=False, error=f"There is no webhook called {slug!r}.")
        await asyncio.to_thread(remove_webhook, self.platform, slug, before["direction"])
        return ToolResult(
            ok=True,
            output=f"Removed the webhook '{slug}'.",
            data={"record_change": self._card("Webhook removed", f"Webhook “{slug}”", _describe_webhook(before), None, f"webhook.{slug}")},
        )


# --- sentinels


class SentinelUpdateTool(_RecordTool):
    name = "sentinel_update"
    RECORD = "sentinel"
    description = (
        "Pause or resume a sentinel (an always-on watcher, by its `name`) with `enabled`. "
        "`report_here`: true makes it report what it notices in THIS chat, false stops its "
        "reports (Stop reporting). The user approves on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "enabled": {"type": "boolean"},
            "report_here": {"type": "boolean"},
        },
        "required": ["name"],
    }

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self._target(args)
        before = await asyncio.to_thread(snap_sentinel, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=f"There is no sentinel called {name!r}.")
        owned = await asyncio.to_thread(_rule_owns, self.platform, name)
        if owned:
            return ToolResult(ok=False, error=owned + " Use reflex_update or reflex_delete on that rule.")
        report_here = args.get("report_here")
        if not isinstance(args.get("enabled"), bool) and not isinstance(report_here, bool):
            return ToolResult(ok=False, error="Say `enabled`: true to resume it, false to pause it.")
        # Idea 39 (39-a): "report here" / "stop reporting here" from chat:
        # checked first, applied after the pause / resume (review).
        report_chat = ""
        if isinstance(report_here, bool):
            report_chat, why = await _report_chat_for(self.platform, ctx, report_here)
            if why:
                return ToolResult(ok=False, error=why)
        if isinstance(args.get("enabled"), bool):
            await asyncio.to_thread(self.platform.sentinels.set_enabled, name, bool(args["enabled"]))
        if isinstance(report_here, bool):
            why = await _apply_report_here(self.platform, "watcher", before.get("id") or "", report_chat)
            if why:
                if isinstance(args.get("enabled"), bool):
                    await asyncio.to_thread(self.platform.sentinels.set_enabled, name, bool(before.get("enabled")))
                return ToolResult(ok=False, error=why)
        after = await asyncio.to_thread(snap_sentinel, self.platform, name)
        old, new = _describe_sentinel(before), _describe_sentinel(after)
        return ToolResult(
            ok=True,
            output=f"Watcher '{name}': {old} → {new}.",
            data={"record_change": self._card("Watcher changed", f"Watcher “{name}”", old, new, f"sentinel.{name}")},
        )


class SentinelDeleteTool(_RecordTool):
    name = "sentinel_delete"
    RECORD = "sentinel"
    description = "Remove a sentinel (by its `name`). The user approves on a card; Undo brings it back with what it had already seen."
    input_schema = {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        name = self._target(args)
        before = await asyncio.to_thread(snap_sentinel, self.platform, name)
        if before is None:
            return ToolResult(ok=False, error=f"There is no sentinel called {name!r}.")
        owned = await asyncio.to_thread(_rule_owns, self.platform, name)
        if owned:
            return ToolResult(ok=False, error=owned + " Use reflex_delete on that rule.")
        await asyncio.to_thread(self.platform.sentinels.remove, name)
        return ToolResult(
            ok=True,
            output=f"Removed the sentinel '{name}'.",
            data={"record_change": self._card("Watcher removed", f"Watcher “{name}”", _describe_sentinel(before), None, f"sentinel.{name}")},
        )


# --- goals


class _GoalTool(_RecordTool):
    RECORD = "goal"

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("goal") or "").strip()

    def _resolve(self, args: dict[str, Any]) -> str:
        return resolve_goal(self.platform, self._target(args))

    def _which(self, args: dict[str, Any]) -> tuple[str, str]:
        # v1.435.0 (Wave 3 group I): a standing goal, or a goal from chat.
        kind, gid, _problem = _hist().resolve_goal_kind(self.platform, self._target(args))
        return (kind or self.RECORD), gid

    def _missing(self, args: dict[str, Any]) -> ToolResult:
        return ToolResult(
            ok=False, error=f"There is no goal {self._target(args)!r} — goal_list shows each goal's id."
        )


class GoalUpdateTool(_GoalTool):
    name = "goal_update"
    description = (
        "Change a standing goal (`goal` = its id or its exact words): `status` (active, paused, "
        "done, abandoned), `text`, `category`, `priority` 1-5, its autonomy dial "
        "`autonomy_level` (suggest, act_low, act_all) or its budgets (`action_budget`, "
        "`spend_budget` tokens). A GOAL FROM CHAT (goal_list marks it) can only be paused "
        "(`status` paused), resumed (active), stopped (stopped) or marked done (done) when only "
        "the user can finish it (goal_list says so), `report_here`: true "
        "makes each try report in THIS chat, false stops its reports (Stop reporting), and "
        "`budget`: Add budget, its budget in dollars, checked before each try (more than it has "
        "used; a goal that paused at its budget carries on). A goal from chat can also change what "
        "WAKES it for one try (`watch_page`: a public web page; `wake_on`: [] for nothing, or "
        "starts such as an email) and `tell` (less = Tell me less: only when it finishes or needs "
        "you; on_change = when a try changes something). " + KEEP_WITHOUT_ARG_WORDS
        + " The user approves on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "goal": {"type": "string"},
            "status": {"type": "string", "enum": [*GOAL_STATUSES, "stopped"]},
            "text": {"type": "string"},
            "category": {"type": "string"},
            "priority": {"type": "integer", "minimum": 1, "maximum": 5},
            "autonomy_level": {"type": "string", "enum": ["suggest", "act_low", "act_all"]},
            "action_budget": {"type": "integer", "minimum": 0},
            "spend_budget": {"type": "integer", "minimum": 0},
            "report_here": {"type": "boolean"},
            # Leap 08-a: Add budget, for a goal from chat (dollars in all).
            "budget": {"type": "number", "exclusiveMinimum": 0},
            # Leap 06-c: Keep it without rehearsing (a goal from chat).
            "keep_without_rehearsing": {"type": "boolean"},
            # Leap 08-c: what wakes a goal from chat, and when it tells you.
            "watch_page": {"type": "string"},
            "wake_on": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {
                            "type": "string",
                            "enum": ["email", "file", "download", "calendar", "webhook", "run_ended"],
                        },
                        "match": {"type": "string"},
                    },
                    "required": ["kind"],
                },
            },
            "tell": {"type": "string", "enum": ["on_change", "less"]},
        },
        "required": ["goal"],
    }

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        # Leap 06-c (review): Keep it without rehearsing is the person's yes.
        return await keep_live_check(args)

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        """Idea 39 (39-a): a ``report_here`` change marks its snapshot, so its
        Undo puts back the chat the goal reported to (and only then). Leap
        08-a: a ``budget`` change marks it too, so its Undo puts the budget
        back (and a goal that paused at its budget pauses again)."""
        out = await super().capture_undo(args, ctx)
        marks = []
        if isinstance(args.get("report_here"), bool):
            marks.append(_hist().REPORT_CHANGE_MARK)
        if args.get("budget") is not None:
            marks.append(_hist().BUDGET_CHANGE_MARK)
        touched = [f for f, keys in (("wake_json", ("watch_page", "wake_on")), ("tell", ("tell",)))
                   if any(args.get(k) is not None for k in keys)]
        if touched:
            # Leap 08-c: its Undo puts back what it touched of what wakes it
            # and when it tells (review: only that, ``wake_fields_touched``).
            marks.append(_hist().WAKE_CHANGE_MARK)
        if out is None or not marks:
            return out
        try:
            desc = json.loads(out["pre_inline"])
            if desc.get("record") == "goal_contract" and isinstance(desc.get("prior"), dict):
                for mark in marks:
                    desc["prior"][mark] = touched if mark == _hist().WAKE_CHANGE_MARK else True
                out["pre_inline"] = json.dumps(desc, default=str)
        except Exception:  # noqa: BLE001 — the Undo still puts the state back
            pass
        return out

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..motivation.models import AUTONOMY_LEVELS

        kind, gid, problem = await asyncio.to_thread(_hist().resolve_goal_kind, self.platform, self._target(args))
        if problem:
            return ToolResult(ok=False, error=problem)
        if kind == "goal_contract":
            return await _hist().update_goal_contract(self, gid, args, ctx)
        if args.get("keep_without_rehearsing") is True:
            return ToolResult(ok=False, error=(
                "Only a goal from chat waits to be kept; this goal is only kept in mind and never acts by itself."
            ))
        if args.get("budget") is not None:
            return ToolResult(
                ok=False,
                error="budget (dollars) is for a goal from chat; a standing goal's budget is spend_budget (tokens).",
            )
        if any(args.get(k) is not None for k in ("tell", "watch_page", "wake_on")):
            return ToolResult(
                ok=False,
                error="Only a goal from chat wakes when something happens; this goal is only kept in mind.",
            )
        if isinstance(args.get("report_here"), bool):
            return ToolResult(
                ok=False,
                error="Only a goal from chat reports to a chat; a standing goal's work shows on the Autonomy page.",
            )
        before = await asyncio.to_thread(snap_goal, self.platform, gid) if gid else None
        if before is None:
            return self._missing(args)
        keys = ("status", "text", "category", "priority", "autonomy_level", "action_budget", "spend_budget")
        fields = {k: args[k] for k in keys if args.get(k) is not None}
        if fields.get("status") == "stopped":
            fields["status"] = "abandoned"  # a standing goal's word for "no more work on it"
        if not fields:
            return ToolResult(ok=False, error=f"Say what to change: {', '.join(keys)}.")
        if "status" in fields and fields["status"] not in GOAL_STATUSES:
            return ToolResult(ok=False, error=f"status must be one of {', '.join(GOAL_STATUSES)}")
        if "autonomy_level" in fields and fields["autonomy_level"] not in AUTONOMY_LEVELS:
            return ToolResult(ok=False, error=f"autonomy_level must be one of {', '.join(AUTONOMY_LEVELS)}")
        if "text" in fields and not str(fields["text"]).strip():
            return ToolResult(ok=False, error="A goal needs its words.")
        try:
            for k in ("priority", "action_budget", "spend_budget"):
                if k in fields:
                    fields[k] = int(fields[k])
        except (TypeError, ValueError):
            return ToolResult(ok=False, error="priority and the budgets are whole numbers.")
        # H-1: new words written inside Local only work are that work's, so
        # the goal is Local only from now on (``GoalRecord.local_only``). A
        # status, a dial or a budget writes no words and stamps nothing.
        from ..providers.egress import local_only_now

        if "text" in fields and local_only_now():
            fields["local_only"] = True
        await asyncio.to_thread(self.platform.intent.update_goal, gid, **fields)
        after = await asyncio.to_thread(snap_goal, self.platform, gid)
        if after and after["text"] != before["text"]:
            old, new = f"“{before['text']}”", f"“{after['text']}”"
        else:
            old, new = _describe_goal(before), _describe_goal(after)
        return ToolResult(
            ok=True,
            output=f"Changed the goal '{before['text']}': {old} → {new}.",
            data={"record_change": self._card("Goal changed", f"Goal “{before['text']}”", old, new, f"goal.{gid}")},
        )


class GoalDeleteTool(_GoalTool):
    name = "goal_delete"
    description = (
        "Drop a standing goal (`goal` = its id or its exact words). The goal store keeps no "
        "delete, so the goal is marked ABANDONED: it stays listed and the autonomy loop never "
        "works on it again. A GOAL FROM CHAT (goal_list marks it) is DELETED: its schedule goes "
        "and its always-allows are taken back. The user approves on a card; Undo gives it back."
    )
    input_schema = {"type": "object", "properties": {"goal": {"type": "string"}}, "required": ["goal"]}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        kind, gid, problem = await asyncio.to_thread(_hist().resolve_goal_kind, self.platform, self._target(args))
        if problem:
            return ToolResult(ok=False, error=problem)
        if kind == "goal_contract":
            return await _hist().delete_goal_contract(self, gid)
        before = await asyncio.to_thread(snap_goal, self.platform, gid) if gid else None
        if before is None:
            return self._missing(args)
        if before["status"] == "abandoned":
            return ToolResult(ok=False, error=f"The goal '{before['text']}' is already abandoned.")
        await asyncio.to_thread(self.platform.intent.update_goal, gid, status="abandoned")
        after = await asyncio.to_thread(snap_goal, self.platform, gid)
        return ToolResult(
            ok=True,
            output=f"Dropped the goal '{before['text']}' (marked abandoned).",
            data={
                "record_change": self._card(
                    "Goal dropped", f"Goal “{before['text']}”", _describe_goal(before), _describe_goal(after), f"goal.{gid}"
                )
            },
        )


# --- reflex rules


class _ReflexTool(_RecordTool):
    RECORD = "reflex"

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("rule") or "").strip()

    def _resolve(self, args: dict[str, Any]) -> str:
        return resolve_reflex(self.platform, self._target(args))

    def _missing(self, args: dict[str, Any]) -> ToolResult:
        return ToolResult(ok=False, error=f"There is no rule {self._target(args)!r} (give its id or its exact name).")


class ReflexCreateTool(_ReflexTool):
    name = "reflex_create"
    description = (
        "Make ONE rule that starts work when something happens (\"when this happens, do that\"): "
        "a signal from `source` starts `action` (workflow, remote_agent or session) on `target` (the "
        "workflow or agent name), with an optional `task_template` (what to do, in plain words; "
        "{body}, {text}, {slug}, and for a file or a download {file}, {path}, {folder}, {site} are "
        "filled in, as data). Sources: `file` (a new file lands in a folder: `path` is the folder's "
        "full location, `glob` an optional pattern such as *.pdf; ONE call makes the rule and the "
        "watcher of that folder, and the work runs in that folder unless `folder` says another), "
        "`download` (a download finishes in the user's browser: `match_site` an optional site such "
        "as irs.gov, `match` an optional word in the file's name), webhook (`match` is its slug), "
        "comm (a phone message), email, calendar, slack (`match` a keyword in the message; empty = "
        "every message). An `email` rule hears only mail that reaches an email destination with "
        "two-way listening on (channel_connect with `imap_host`, then channel_toggle), from a sender "
        "on that destination's Allowed senders list. For an everyday request (\"when a PDF lands in "
        "Intake, read it and file it by sender\"): `source` file, `path` the Intake folder, `glob` "
        "*.pdf, `action` session, `task_template` what to do with each file. (\"when an email from "
        "the tax office arrives, file it in the Tax folder\"): `source` email, `match` a word that "
        "marks those messages, `action` session. `run_ended` (another task ended short: `what` "
        "schedule, workflow, rule, agent or any; `what_name` its name, as start_list or "
        "schedule_list shows it, empty = any of that kind; `outcome` failed (the default), "
        "part_failed, needs_you, or any = any way it fell short). (\"if the nightly report fails, "
        "tell me why and try once more\"): `source` run_ended, `what` schedule, `what_name` the "
        "schedule's name, `action` session, `task_template` what to do ({what}, {outcome}, {reason} "
        "and, as data, {detail}, what the run said, are filled in), `again` true (\"try once "
        "more\": that schedule or workflow runs once more; if it fails again, nothing more "
        "starts). An email, calendar, Slack or "
        "phone rule is refused, with the page that sets it up, while nothing listens there yet. "
        "Optional: `agent` (a custom agent that does the "
        "work), `folder` (where the work runs), `max_fires_per_hour` (1-120, default 12: then the "
        "rule pauses and says so), `send_files` true (\"send its files to my phone\": after a run "
        "finishes, the files it made go to the phone; `action` session only). Made in a chat, each run reports in that chat. The user approves "
        "on a card that says When, Do, Where it works and Limits; Undo removes the rule and its "
        "watcher. A rule that starts a session or an agent is rehearsed on its NEXT real signal "
        "(nothing changes; the report comes to this chat) and runs for real only once the user "
        "keeps it, unless the user said to make it live now (rehearse_first false)."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "source": {"type": "string", "enum": [
                "webhook", "comm", "email", "calendar", "slack", "file", "download", "run_ended",
            ]},
            "match": {"type": "string"},
            "action": {"type": "string", "enum": ["workflow", "remote_agent", "session"]},
            "target": {"type": "string"},
            "task_template": {"type": "string"},
            "enabled": {"type": "boolean"},
            "project_id": {"type": "string"},
            "path": {"type": "string"},
            "glob": {"type": "string"},
            "per_file": {"type": "boolean"},
            "match_site": {"type": "string"},
            "what": {"type": "string", "enum": ["schedule", "workflow", "rule", "agent", "any"]},
            "what_name": {"type": "string"},
            "outcome": {"type": "string", "enum": ["failed", "part_failed", "needs_you", "any"]},
            "again": {"type": "boolean"},
            "agent": {"type": "string"},
            "folder": {"type": "string"},
            "max_fires_per_hour": {"type": "integer", "minimum": 1, "maximum": 120},
            "send_files": {"type": "boolean"},
            "rehearse_first": {
                "type": "boolean",
                "description": (
                    "Default true: its next real signal runs as a rehearsal (nothing changes) and it "
                    "runs for real only once the user keeps it. false ONLY when the user said to make "
                    "it live now without a rehearsal."
                ),
            },
            "browser": {
                "type": "string",
                "enum": ["jarvis"],
                "description": (
                    "\"jarvis\" when the work uses the Jarvis browser (Iron Jarvis's own browser, with "
                    "the user's sign-ins): its runs read and act there with nobody there, only on "
                    "sites the user allowed. Never the user's own browser."
                ),
            },
        },
        "required": ["source", "action"],
    }
    # Leap 05-a: WHICH folder a file rule watches is a detail only the user
    # has (the watcher tool's own rule, v1.489.0): left out, or given as a
    # bare name, the user is asked for the full location on a card first.
    user_details = {
        "path": {
            "title": "The folder's full location",
            "what": "the full location of the folder to watch",
            "description": "Starting with its drive, for example C:\\Users\\you\\Documents\\Intake",
        },
    }
    user_details_lead = "Iron Jarvis needs to know which folder the rule watches."

    def missing_details(self, args: dict[str, Any], ctx: ToolContext | None = None) -> dict[str, dict[str, Any]]:
        given = args if isinstance(args, dict) else {}
        if str(given.get("source") or "") != "file":
            return {}
        text = str(given.get("path") or "").strip().strip("\"'")
        if text:
            try:
                from .records_build import _absolute, _network

                if _network(text) or _absolute(text):
                    return {}
            except Exception:  # noqa: BLE001 — a fault asks nothing
                return {}
        return dict(self.user_details)

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """Leap 06-c (review): a rule the model asks to make live at once
        (``rehearse_first: false``) asks on its OWN card in every lane
        (``rehearse_first.keep_live_check``: no Auto judge, refused where
        nobody can answer). ``None`` otherwise (the ordinary card).
        10-c review: so does a rule made with "Send its files to my phone"
        (``scheduling/tools.phone_files_check``: every level, Allow once)."""
        from types import SimpleNamespace

        from ..tools import rehearse_first as RF

        from ..reflex.models import phone_switch_problem

        row = SimpleNamespace(action=str(args.get("action") or "workflow"))
        skips = RF.asks_to_skip("rule", row, args)
        # 10-c review 2: a rule that does not run an agent is refused in words
        # by ``execute`` (it sends no files), so it gets no phone card.
        if args.get("send_files") is True and not phone_switch_problem(row.action, True):
            from ..scheduling.tools import phone_files_check

            return phone_files_check(str(args.get("name") or ""), what="rule",
                                    also=RF.keep_live_check().words if skips else "")
        return RF.keep_live_check() if skips else None

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        # The store mints the rule's id, so the capture is named after the write.
        return await capture_create_undo(self.platform, "reflex", "", pending=True)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        # Defaults and checks are POST /reflex/rules' (ReflexRuleBody + add_reflex_rule).
        source = str(args.get("source") or "webhook")
        action = str(args.get("action") or "workflow")
        match = str(args.get("match") or "")
        target = str(args.get("target") or "")
        problem = validate_reflex(source, match, action, target)
        if problem:
            return ToolResult(ok=False, error=problem)
        # Leap 05-b: a rule whose signal cannot reach it yet (no mailbox that
        # listens, no calendar link) is refused in words, with the page that
        # sets it up (``daemon/doors.failure_door_for``). Nothing is made.
        from ..triggers.readiness import not_ready

        words, door = await asyncio.to_thread(not_ready, self.platform, source)
        if words:
            return ToolResult(ok=False, error=words, data={"door": door} if door else None)
        start, root, problem = await asyncio.to_thread(rule_start_from_args, self.platform, source, args)
        if problem:
            return ToolResult(ok=False, error=problem)
        agent = str(args.get("agent") or "").strip()
        if agent:
            problem = await asyncio.to_thread(rule_agent_problem, self.platform, agent)
            if problem:
                return ToolResult(ok=False, error=problem)
        enabled = args.get("enabled") if isinstance(args.get("enabled"), bool) else True
        # Next leaps 07-c: a rule whose runs use the Jarvis browser.
        from ..browser import unattended as _unattended

        try:
            browser = _unattended.check_value(args.get("browser"))
        except ValueError as exc:
            return ToolResult(ok=False, error=str(exc))
        if browser and action != "session":
            from ..reflex.store import ONLY_A_SESSION

            return ToolResult(ok=False, error=ONLY_A_SESSION)
        if browser:
            # 07-c review: never from a paired phone, never while it is off.
            off = _unattended.turn_on_refusal(self.platform)
            if off:
                return ToolResult(ok=False, error=off)
        from ..agents.chat_delivery import report_chat_for, stamp_when_linked

        # Idea 39: made in a chat, each run reports there.
        report_chat = await asyncio.to_thread(report_chat_for, self.platform, ctx)
        # H-1: made inside Local only work, every run it starts is Local only
        # whatever becomes of its chat (``ReflexRule.local_only``).
        from ..providers.egress import local_only_now

        local_only = local_only_now()
        # Leap 06-c (D-06.1): rehearse first unless the user said not to.
        from types import SimpleNamespace

        from ..tools import rehearse_first as RF

        mode = RF.create_mode("rule", SimpleNamespace(action=action), args.get("rehearse_first"))
        from ..reflex.models import SendFilesRefused

        try:
            rule = await asyncio.to_thread(lambda: self.platform.reflex.add(
                local_only=local_only,
                mode=mode,
                name=str(args.get("name") or ""),
                source=source,
                match=match,
                action=action,
                target=target,
                task_template=str(args.get("task_template") or ""),
                enabled=enabled,
                project_id=args.get("project_id") or None,
                start=start or None,
                agent_name=agent,
                workspace_root=root,
                chat_thread_id=report_chat,
                max_fires_per_hour=args.get("max_fires_per_hour"),
                # 10-c: "Send its files to my phone" (only when asked for).
                send_files=args.get("send_files") is True,
                browser=browser,
            ))
        except SendFilesRefused as exc:
            # 10-c review 2: only a rule that runs an agent sends its files
            # (the store's refusal; nothing was made).
            return ToolResult(ok=False, error=str(exc))
        bind_created(rule.id)
        if source == "file":
            # ONE call makes the rule and the watcher of its folder.
            problem = await asyncio.to_thread(sync_rule_watcher, self.platform, rule.id)
            if problem:
                await asyncio.to_thread(self.platform.reflex.remove, rule.id)
                return ToolResult(ok=False, error=problem)
            await asyncio.to_thread(rearm_folder_watching, self.platform)
        reports = bool(report_chat)
        if not reports:
            reports = await stamp_when_linked(self.platform, ctx, "rule", rule.id)
        after = await asyncio.to_thread(snap_reflex, self.platform, rule.id)
        fresh = await asyncio.to_thread(self.platform.reflex.get, rule.id)
        from ..triggers.starts import describe_for

        words = describe_for(self.platform, fresh) if fresh is not None else {}
        data: dict[str, Any] = {"id": rule.id, "name": rule.name, "reports_here": reports, **words}
        card = create_card("reflex", rule.id, _describe_reflex(after), label=f"Rule “{rule.name}”")
        if card:
            if reports:
                from ..scheduling.tools import REPORTS_HERE_CARD

                card["new"] = f"{card.get('new') or ''} \u00b7 {REPORTS_HERE_CARD}".strip(" \u00b7")
            # Leap 05-a: the card's four lines, composed by code.
            card["rule"] = {
                "when": words.get("when_words", ""),
                "does": words.get("does_words", ""),
                "where": words.get("where_words", ""),
                "limits": words.get("limits_words", ""),
            }
            if mode != RF.LIVE:
                card["rehearse"] = RF.card_view("rule", rule.id, rule.name, mode)
            data["record_change"] = card
        data["mode"] = mode
        said = " ".join(w for w in (words.get("when_words"), words.get("does_words"),
                                    words.get("where_words"), words.get("limits_words")) if w)
        output = f"Made the rule '{rule.name}'. {said}".strip()
        if mode != RF.LIVE:
            output += f" {RF.READY_WORDS}: {RF.waiting_words('rule', mode)}"
        if reports:
            output += " Each run reports in this chat (Stop reporting is on its row and on each report)."
        return ToolResult(ok=True, output=output, data=data)


def rule_start_from_args(platform: Any, source: str, args: dict[str, Any]) -> tuple[dict, str, str]:
    """Leap 05-a: ``(start, workspace_root, problem)`` for a rule made from
    ``args``: a FILE rule's folder and pattern (checked by the watcher
    service's own rules: no network location, nothing protected, a pattern
    that parses) and the folder its work runs in (``folder``, else the
    watched folder when this app may write there); a DOWNLOAD rule's site.
    BLOCKING (folder probes)."""
    from ..core.fs_policy import usable_workspace_root

    start: dict[str, Any] = {}
    root = str(args.get("folder") or "").strip().strip("\"'")
    if root and not usable_workspace_root(root):
        from ..scheduling.knobs import WORKSPACE_ROOT_DETAIL

        return {}, "", WORKSPACE_ROOT_DETAIL.format(root=root).replace("workspace_root", "The folder it works in")
    if source == "file":
        path = str(args.get("path") or "").strip().strip("\"'")
        if not path:
            return {}, "", FILE_RULE_NEEDS_FOLDER
        glob = str(args.get("glob") or "").strip()
        try:
            platform.sentinels.check_watch(path, glob or None)
        except ValueError as exc:
            return {}, "", str(exc)
        start = {"path": path}
        if glob:
            start["glob"] = glob
        if args.get("per_file") is False:
            start["per_file"] = False
        if not root:
            try:
                root = path if usable_workspace_root(path) else ""
            except Exception:  # noqa: BLE001 — no folder: the run's own
                root = ""
    elif source == "download":
        site = str(args.get("match_site") or "").strip()
        if site:
            start = {"match_site": site[:200]}
    elif source == "run_ended":
        start, problem = run_ended_start(platform, args)
        if problem:
            return {}, "", problem
    return start, root, ""


def run_ended_start(platform: Any, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Leap 05-b: ``(start, problem)`` of a "when another task fails" rule:
    ``{what, name, outcome}``. A named schedule, workflow or rule must exist
    (said in words, never guessed); an agent's name is the custom agent's,
    as its runs carry it. BLOCKING (store reads)."""
    from ..reflex.models import RUN_ENDED_DEFAULT_OUTCOME, RUN_ENDED_OUTCOMES, RUN_ENDED_WHATS

    what = str(args.get("what") or "any").strip().lower()
    if what not in RUN_ENDED_WHATS:
        return {}, f"`what` must be one of {', '.join(RUN_ENDED_WHATS)}."
    outcome = str(args.get("outcome") or RUN_ENDED_DEFAULT_OUTCOME).strip().lower()
    if outcome not in RUN_ENDED_OUTCOMES:
        return {}, f"`outcome` must be one of {', '.join(RUN_ENDED_OUTCOMES)}."
    name = " ".join(str(args.get("what_name") or "").split())[:120]
    if name.lower().startswith("custom:"):
        name = name.split(":", 1)[1].strip()
    if name and what == "schedule" and getattr(platform, "scheduler", None) is not None:
        if platform.scheduler.get(name) is None:
            names = [r.name for r in platform.scheduler.list()][:8]
            return {}, (f"There is no schedule called “{name}”."
                        + (f" Your schedules: {', '.join(names)}." if names else " You have no schedules yet."))
    if name and what == "workflow":
        from ..workflows.store import WorkflowStore

        if WorkflowStore(platform.engine).get(name) is None:
            return {}, f"There is no saved workflow called “{name}”."
    if name and what == "rule" and not resolve_reflex(platform, name):
        return {}, f"There is no rule called “{name}”."
    start: dict[str, Any] = {"what": what, "name": name, "outcome": outcome}
    # Review: "try once more" runs that schedule or workflow again, once (the
    # router's ``_once_more``). A rule's run or an agent run has no record to
    # start again from, so it is refused in words, never pretended.
    again = args.get("again")
    if again is True or (isinstance(again, str) and again.strip().lower() == "true"):
        from ..triggers.starts import ONCE_MORE_WHATS

        if what not in ONCE_MORE_WHATS:
            return {}, ("Only a schedule or a workflow can be run once more. A rule's run, an agent "
                        "run or any other task cannot, so pick the schedule or the workflow.")
        start["again"] = True
    return start, ""


def rule_agent_problem(platform: Any, agent: str) -> str:
    """Leap 05-a: "" when ``agent`` can do a rule's work, else why not (the
    fire-time resolution's own words). BLOCKING."""
    from ..agents.resolve import UnattendedRefusal, resolve_for_unattended
    from ..core.models import AgentType

    try:
        resolve_for_unattended(platform, agent, who="rule", default=AgentType.SUPERVISOR)
    except UnattendedRefusal as exc:
        return str(exc)
    return ""


class ReflexUpdateTool(_ReflexTool):
    name = "reflex_update"
    description = (
        "Change a rule (`rule` = its id or exact name): turn it on or off with `enabled` (on also "
        "resumes a rule that paused itself), ground it in a project with `project_id` (\"\" clears "
        "it), or change what it does (`task_template`, `agent`, `folder` where the work runs), how "
        "often it may start (`max_fires_per_hour`, 1-120), a file rule's folder (`path`, `glob`), "
        "a download rule's site (`match_site`), or which task a \"when another task fails\" rule "
        "listens for (`what`, `what_name`, `outcome`) and whether it runs that task once more "
        "(`again`), or whether the files its runs make go to the user's phone (`send_files`). "
        + KEEP_WITHOUT_ARG_WORDS + " The user approves on a card; the change has an Undo."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "rule": {"type": "string"},
            "keep_without_rehearsing": {"type": "boolean"},
            "enabled": {"type": "boolean"},
            "project_id": {"type": "string"},
            "task_template": {"type": "string"},
            "agent": {"type": "string"},
            "folder": {"type": "string"},
            "max_fires_per_hour": {"type": "integer", "minimum": 1, "maximum": 120},
            "path": {"type": "string"},
            "glob": {"type": "string"},
            "match_site": {"type": "string"},
            "what": {"type": "string", "enum": ["schedule", "workflow", "rule", "agent", "any"]},
            "what_name": {"type": "string"},
            "outcome": {"type": "string", "enum": ["failed", "part_failed", "needs_you", "any"]},
            "again": {"type": "boolean"},
            "send_files": {"type": "boolean"},
        },
        "required": ["rule"],
    }

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        # Leap 06-c (review): Keep it without rehearsing is the person's yes.
        keep = await keep_live_check(args)
        if keep is not None:
            return keep
        # 10-c review: so is "Send its files to my phone" turned on
        # (``scheduling/tools.phone_files_check``). Fail-closed: the card
        # unless the rule is read and already sends them. Off asks nothing.
        if not isinstance(args, dict) or args.get("send_files") is not True:
            return None
        try:
            rid = await asyncio.to_thread(self._resolve, args)
            before = await asyncio.to_thread(snap_reflex, self.platform, rid) if rid else None
        except Exception:  # noqa: BLE001 — a doubt asks
            before = None
        if before is not None and before.get("send_files") is True:
            return None
        from ..reflex.models import phone_switch_problem

        if before is not None and phone_switch_problem(before.get("action"), True):
            return None  # 10-c review 2: refused in words by ``execute``; nothing turns on
        from ..scheduling.tools import phone_files_check

        return phone_files_check(str((before or {}).get("name") or self._target(args)), what="rule")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        rid = await asyncio.to_thread(self._resolve, args)
        before = await asyncio.to_thread(snap_reflex, self.platform, rid) if rid else None
        if before is None:
            return self._missing(args)
        if args.get("keep_without_rehearsing") is True:
            return await keep_without_rehearsing(
                self, "rule", rid, f"Rule “{before['name']}”", f"reflex.{rid}", args,
            )
        enabled = args.get("enabled") if isinstance(args.get("enabled"), bool) else None
        project = args.get("project_id") if isinstance(args.get("project_id"), str) else None
        edits, problem = await asyncio.to_thread(rule_edits_from_args, self.platform, before, args)
        if problem:
            return ToolResult(ok=False, error=problem)
        send_files = args.get("send_files") if isinstance(args.get("send_files"), bool) else None
        if enabled is None and project is None and send_files is None and not edits:
            return ToolResult(
                ok=False,
                error="Say what to change: enabled, project_id, task_template, agent, folder, "
                "max_fires_per_hour, path, glob, match_site, what, what_name, outcome, again or send_files.",
            )
        if send_files is True:
            # 10-c review 2: only a rule that runs an agent sends its files.
            # Written FIRST: the store refuses it in the transaction that
            # writes it, so a refusal leaves every other part of this call
            # unwritten.
            from ..reflex.models import SendFilesRefused

            try:
                await asyncio.to_thread(self.platform.reflex.set_send_files, rid, True)
            except SendFilesRefused as exc:
                return ToolResult(ok=False, error=str(exc))
        # PATCH /reflex/rules/{id}'s three intents: omitted = unchanged,
        # "" = clear the grounding, a value = re-ground.
        if edits:
            await asyncio.to_thread(lambda: self.platform.reflex.update(rid, **edits))
            if "start_json" in edits:
                problem = await asyncio.to_thread(sync_rule_watcher, self.platform, rid)
                if problem:
                    await asyncio.to_thread(restore_reflex, self.platform, rid, before)
                    return ToolResult(ok=False, error=problem)
            # H-1: task words written INSIDE Local only work are that work's,
            # so every run of the rule is Local only from now on. A switch,
            # a project, a folder or a limit writes no words and stamps nothing.
            from ..providers.egress import local_only_now

            if "task_template" in edits and local_only_now():
                await asyncio.to_thread(self.platform.reflex.keep_local_only, rid)
        if enabled is True:
            # Leap 05-a: on is on — a rule that paused itself resumes too.
            await asyncio.to_thread(self.platform.reflex.resume, rid)
        elif enabled is False:
            await asyncio.to_thread(self.platform.reflex.set_enabled, rid, enabled)
        if project is not None:
            await asyncio.to_thread(self.platform.reflex.set_project, rid, project)
        if send_files is False:
            # 10-c: "Send its files to my phone" off (on was written first,
            # above: its card is the yes). Undo puts it back.
            await asyncio.to_thread(self.platform.reflex.set_send_files, rid, False)
        if before.get("source") == "file":
            await asyncio.to_thread(rearm_folder_watching, self.platform)
        after = await asyncio.to_thread(snap_reflex, self.platform, rid)
        label = f"Rule “{before['name']}”"
        old, new = _describe_reflex(before), _describe_reflex(after)
        if old == new:
            changed = [k for k in _REFLEX_FIELDS if (before or {}).get(k) != (after or {}).get(k)]
            if changed and changed != ["project_id"]:
                old = "; ".join(f"{k}: {before.get(k)!s}"[:120] for k in changed)
                new = "; ".join(f"{k}: {(after or {}).get(k)!s}"[:120] for k in changed)
            else:
                old, new = before.get("project_id") or "no project", (after or {}).get("project_id") or "no project"
        return ToolResult(
            ok=True,
            output=f"Changed the rule '{before['name']}': {old} → {new}.",
            data={"record_change": self._card("Rule changed", label, old, new, f"reflex.{rid}")},
        )


def rule_edits_from_args(platform: Any, before: dict[str, Any], args: dict[str, Any]) -> tuple[dict, str]:
    """Leap 05-a: ``(edits for ReflexStore.update, problem)`` from a
    ``reflex_update`` call, checked by the same rules a new rule meets.
    BLOCKING (folder probes)."""
    edits: dict[str, Any] = {}
    if isinstance(args.get("task_template"), str):
        edits["task_template"] = args["task_template"]
    if isinstance(args.get("agent"), str):
        agent = args["agent"].strip()
        if agent:
            problem = rule_agent_problem(platform, agent)
            if problem:
                return {}, problem
        edits["agent_name"] = agent
    if args.get("max_fires_per_hour") is not None:
        edits["max_fires_per_hour"] = args.get("max_fires_per_hour")
    source = str(before.get("source") or "")
    if isinstance(args.get("folder"), str):
        root = args["folder"].strip().strip("\"'")
        if root:
            from ..core.fs_policy import usable_workspace_root

            if not usable_workspace_root(root):
                from ..scheduling.knobs import WORKSPACE_ROOT_DETAIL

                return {}, WORKSPACE_ROOT_DETAIL.format(root=root).replace("workspace_root", "The folder it works in")
        edits["workspace_root"] = root
    if source == "file" and (isinstance(args.get("path"), str) or isinstance(args.get("glob"), str)):
        from ..reflex.models import ReflexRule

        current = ReflexRule(start_json=str(before.get("start_json") or "")).decoded_start()
        path = str(args["path"]).strip() if isinstance(args.get("path"), str) else str(current.get("path") or "")
        glob = str(args["glob"]).strip() if isinstance(args.get("glob"), str) else str(current.get("glob") or "")
        merged = dict(args, path=path, glob=glob, folder="")
        start, _root, problem = rule_start_from_args(platform, "file", merged)
        if problem:
            return {}, problem
        if current.get("per_file") is False:
            start["per_file"] = False
        edits["start_json"] = start
    if source == "download" and isinstance(args.get("match_site"), str):
        site = args["match_site"].strip()
        edits["start_json"] = {"match_site": site[:200]} if site else {}
    if source == "run_ended" and (
        any(isinstance(args.get(k), str) for k in ("what", "what_name", "outcome"))
        or isinstance(args.get("again"), bool)
    ):
        # Leap 05-b: which task it listens for, how it must have ended, and
        # (review) whether it runs that task once more.
        from ..reflex.models import ReflexRule

        current = ReflexRule(start_json=str(before.get("start_json") or "")).decoded_start()
        merged = {
            "what": args["what"] if isinstance(args.get("what"), str) else current.get("what", ""),
            "what_name": args["what_name"] if isinstance(args.get("what_name"), str) else current.get("name", ""),
            "outcome": args["outcome"] if isinstance(args.get("outcome"), str) else current.get("outcome", ""),
            "again": args["again"] if isinstance(args.get("again"), bool) else current.get("again") is True,
        }
        start, problem = run_ended_start(platform, merged)
        if problem:
            return {}, problem
        edits["start_json"] = start
    return edits, ""


class ReflexDeleteTool(_ReflexTool):
    name = "reflex_delete"
    description = (
        "Remove a rule (`rule` = its id or exact name). The user approves on a card; Undo brings it back "
        "as it was (paused, if it had paused itself), except its \"Always for this rule\" answers: "
        "those are taken back with it, so its steps ask again."
    )
    input_schema = {"type": "object", "properties": {"rule": {"type": "string"}}, "required": ["rule"]}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        rid = await asyncio.to_thread(self._resolve, args)
        before = await asyncio.to_thread(snap_reflex, self.platform, rid) if rid else None
        if before is None:
            return self._missing(args)
        # Leap 05-a: its watcher and its standing OKs go with it (the store's
        # hook); Undo brings the rule and its watcher back.
        await asyncio.to_thread(self.platform.reflex.remove, rid)
        if before.get("source") == "file":
            await asyncio.to_thread(rearm_folder_watching, self.platform)
        return ToolResult(
            ok=True,
            output=f"Removed the rule '{before['name']}'.",
            data={"record_change": self._card("Rule removed", f"Rule “{before['name']}”", _describe_reflex(before), None, f"reflex.{rid}")},
        )


# --- standing grants


class GrantRevokeTool(_RecordTool):
    name = "grant_revoke"
    RECORD = "grant"
    description = (
        "Take back an \"always allow\" (a standing grant): `grant` is its id, or the tool's "
        "name when only one always-allow covers that tool, or a schedule's or workflow's name "
        "when it holds only one. From then on that call asks again. "
        "Undo puts the always-allow back."
    )
    input_schema = {"type": "object", "properties": {"grant": {"type": "string"}}, "required": ["grant"]}

    def _target(self, args: dict[str, Any]) -> str:
        return str(args.get("grant") or "").strip()

    def _resolve(self, args: dict[str, Any]) -> str:
        return resolve_grant(self.platform, self._target(args))[0]

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        gid, problem = await asyncio.to_thread(resolve_grant, self.platform, self._target(args))
        if problem:
            return ToolResult(ok=False, error=problem)
        before = await asyncio.to_thread(snap_grant, self.platform, gid)
        if before is None:
            return ToolResult(ok=False, error=f"There is no always-allow {gid!r}.")
        if before.get("revoked_at"):
            return ToolResult(ok=False, error="That always-allow was already taken back.")
        await asyncio.to_thread(self.platform.grants.revoke, gid)
        label = before.get("label") or before.get("tool") or gid
        where = f"{before.get('scope_kind')} {before.get('scope_id')}".strip()
        return ToolResult(
            ok=True,
            output=f"Took back the always-allow: {label}. It asks again from now on.",
            data={
                "record_change": self._card(
                    "Always-allow taken back", label, f"runs without asking ({where})", "asks first", f"grant.{gid}"
                )
            },
        )


# --- "undo that"


def ledger_tools() -> frozenset[str]:
    """The tools the configuration ledger lists — the SAME set as ``GET
    /config/ledger`` (routes/settings.py ``config_ledger``)."""
    from .page_records import PAGE_ONLY_TOOLS  # v1.504.0: a page-made removal

    return frozenset(
        {"update_settings", "set_secret", "config_set", "config_change", "config_change_protected",
         *RECORD_CARD_TOOLS, *PAGE_ONLY_TOOLS}
    )


def find_undo_target(engine: Any, action_id: str = "") -> dict[str, Any] | None:
    """The configuration change ``config_undo`` reverses. Blocking.

    With an id: that ledger row (whatever state it is in — ``perform_undo``
    gives the exact refusal for one already undone or without an inverse),
    or None when it is not a configuration change. Without: the NEWEST row
    the ledger would offer an Undo for — ok, not itself an undo, not undone,
    with a reversible inverse, from a tool that did not declare itself
    irreversible."""
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import ToolInvocation, UndoJournal

    tools = ledger_tools()
    with session_scope(engine) as db:
        if action_id:
            inv = db.get(ToolInvocation, action_id)
            if inv is None or inv.tool not in tools or inv.undo_of is not None or not inv.ok:
                return None
            return {"action_id": inv.id, "tool": inv.tool, "summary": (inv.output or "")[:200]}
        rows = db.exec(
            select(ToolInvocation, UndoJournal)
            .where(UndoJournal.action_id == ToolInvocation.id)
            .where(ToolInvocation.tool.in_(tools))  # type: ignore[attr-defined]
            .where(ToolInvocation.ok == True)  # noqa: E712
            .where(ToolInvocation.undo_of == None)  # noqa: E711
            .where(ToolInvocation.undone_at == None)  # noqa: E711
            .where(UndoJournal.reversible == True)  # noqa: E712
            .order_by(ToolInvocation.created_at.desc())  # type: ignore[attr-defined]
            .limit(50)
        ).all()
        for inv, _j in rows:
            if (inv.reversibility or "").lower() == Reversibility.IRREVERSIBLE.value:
                continue
            return {"action_id": inv.id, "tool": inv.tool, "summary": (inv.output or "")[:200]}
    return None


def protected_restores(engine: Any, action_id: str) -> list[str]:
    """The settings an undo of *action_id* would put back at a value that is
    ASK-FLOOR from chat (``schema.SettingDef.tier_for`` — "Start new chats
    local only" off, Don't ask, …): their labels, [] when none or when the
    action is not a settings change. Blocking; never raises (unreadable = [],
    and ``perform_undo`` still refuses what it cannot do).

    v1.435.0 review: ``config_undo`` is ask tier, so "Don't ask" (or an "allow
    for this chat") runs it with no card — and undoing a NARROWING (turning
    "Start new chats local only" on) widens the setting again without the
    card its own tool must show. ``change_undo`` cards every time."""
    try:
        from ..core.db import session_scope
        from ..core.models import UndoJournal
        from . import schema as _schema

        with session_scope(engine) as db:
            j = db.get(UndoJournal, str(action_id or ""))
            if j is None or j.kind != "setting_restore":
                return []
            pre = json.loads(j.pre_inline or "{}")
        prior = pre.get("prior") if isinstance(pre, dict) else None
        out: list[str] = []
        for key, value in (prior or {}).items() if isinstance(prior, dict) else ():
            try:
                d = _schema.get(str(key))
            except KeyError:
                continue
            if d.tier_for(value) == "ask-floor":
                out.append(d.label)
        return out
    except Exception:  # noqa: BLE001
        return []


class ConfigUndoTool(Tool):
    """"undo that" from chat: reverse a configuration change through THE code
    ``POST /undo/{id}`` runs (``routes.undo.perform_undo``), so chat and the
    Undo button cannot disagree about what an undo does. Not itself undoable
    (the undo row is IRREVERSIBLE, exactly as the route writes it), so it
    carries no card — the reply says what was undone."""

    name = "config_undo"
    description = (
        "Undo a configuration change — \"undo that\". With no `action_id` it undoes the "
        "newest change that can still be undone (a setting, a credential, a schedule, "
        "workflow, channel, app, webhook, sentinel, goal, rule or always-allow — changed in "
        "chat or on a page). The user approves on a card. Tell the user what was undone. "
        "For a FILE edit, or to show the user exactly which change will be undone, use "
        "change_undo instead."
    )
    input_schema = {"type": "object", "properties": {"action_id": {"type": "string"}}}

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from fastapi import HTTPException

        from ..daemon.routes.undo import perform_undo

        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error="Undo from chat needs the running app.")
        aid = str(args.get("action_id") or "").strip()
        target = await asyncio.to_thread(find_undo_target, self.platform.engine, aid)
        if target is None:
            return ToolResult(
                ok=False,
                error=(
                    f"There is no configuration change {aid!r} to undo."
                    if aid
                    else "There is no recent change that can still be undone."
                ),
            )
        if target["tool"] == "chat_local_only":
            # v1.435.0 (D3): undoing a Local only change can let a chat's
            # messages leave this network, and turning it off always shows a
            # card — which this ask-tier tool does not promise (Don't ask, an
            # "allow for this chat"). change_undo cards every time.
            return ToolResult(
                ok=False,
                error="That change is Local only for a chat: undoing it needs the user's OK on a card. Call change_undo for it.",
            )
        protected = await asyncio.to_thread(protected_restores, self.platform.engine, target["action_id"])
        if protected:
            return ToolResult(
                ok=False,
                error=(
                    f"Undoing that puts back {', '.join(protected)} the way it was, which always needs "
                    "the user's OK on a card. Call change_undo for it."
                ),
            )
        try:
            out = await perform_undo(d, target["action_id"])
        except HTTPException as exc:
            return ToolResult(ok=False, error=str(exc.detail))
        summary = target["summary"] or target["tool"]
        return ToolResult(
            ok=True,
            # Next leaps 40-b review 5: nothing was written when it already was.
            output=(f"Already as it was before, so nothing needed writing: {summary}" if out.get("already")
                    else f"Undone: {summary}"),
            data={
                "undone": target["action_id"],
                "tool": target["tool"],
                "summary": summary,
                "undo_invocation_id": out.get("undo_invocation_id"),
            },
        )


def record_tools(platform: Any) -> list[Tool]:
    return [
        ScheduleUpdateTool(platform),
        ScheduleDeleteTool(platform),
        WorkflowUpdateTool(platform),
        WorkflowVersionsTool(platform),
        WorkflowPutBackTool(platform),
        WorkflowDeleteTool(platform),
        WorkflowScheduleTool(platform),
        ChannelToggleTool(platform),
        ChannelConnectTool(platform),
        AppConnectTool(platform),
        WebhookUpdateTool(platform),
        WebhookDeleteTool(platform),
        SentinelUpdateTool(platform),
        SentinelDeleteTool(platform),
        GoalUpdateTool(platform),
        GoalDeleteTool(platform),
        ReflexCreateTool(platform),
        ReflexUpdateTool(platform),
        ReflexDeleteTool(platform),
        GrantRevokeTool(platform),
        ConfigUndoTool(platform),
        *_rp().project_agent_tools(platform),
        *_apps_record_tools(platform),
        # v1.435.0 (Wave 3 group I): chat_local_only, changes_list, change_undo.
        *_hist().history_tools(platform),
        # v1.438.0 (Wave 4 group C): preferences, lessons and personas.
        *_self().self_tools(platform),
        # v1.438.0 (Wave 4 group A): the night shift, a folder's coding settings.
        *_rb().build_record_tools(platform),
        # v1.438.0 (Wave 4 group B): model servers, accounts, memory bases.
        *_conn_record_tools(platform),
        # v1.448.0 (Wave A item 4): a tool server and a web service.
        *_tools_record_tools(platform),
        # v1.499.0 (leap 3 Phase 3): the owner's clients.
        *_rc().client_tools(platform),
        # v1.506.0 (north-star plan 6.3): a backup of Iron Jarvis made now.
        *_upkeep_tools(platform),
        # Next leaps 41-a: what a paired computer may do here (show; off).
        *_peer_tools(platform),
        # Next leaps 44-a: which other apps may hand Jarvis tasks (show; off).
        *_app_task_tools(platform),
        # Next leaps 35-a: a program Jarvis may read, switched off from chat.
        *_desktop_record_tools(platform),
        *_phone_tools(platform),
        # 10-c: a file sent to the phone (comm/phone_send; its card on the PC).
        *_phone_send_tools(platform),
        # Next leaps 43-a: the model library (what fits; download one).
        *_library_tools(platform),
        # The intelligence plan, release 9: what your own model is good at;
        # measure it.
        *_model_tools(platform),
        # Next leaps 46-a: what everything cost (reads, through the wall).
        *_usage_tools(platform),
        # Next leaps 28-a: the folder's coding record (reads, through the wall).
        *_scoreboard_tools(platform),
        # Plug-in plan P1a: what the user plugged in (reads the page's read).
        *_plugin_tools(platform),
        # Next leaps 15-b: what memory gave the last reply, and That's wrong.
        *_memory_tools(platform),
    ]


def _model_tools(platform: Any) -> list[Tool]:
    from .records_models import model_tools

    return model_tools(platform)


def _library_tools(platform: Any) -> list[Tool]:
    from .records_library import library_tools

    return library_tools(platform)


def _usage_tools(platform: Any) -> list[Tool]:
    from .records_usage import usage_tools

    return usage_tools(platform)


def _memory_tools(platform: Any) -> list[Tool]:
    from .records_memory import memory_tools

    return memory_tools(platform)


def _plugin_tools(platform: Any) -> list[Tool]:
    from .records_plugins import plugin_tools

    return plugin_tools(platform)


def _scoreboard_tools(platform: Any) -> list[Tool]:
    from .records_scoreboard import scoreboard_tools

    return scoreboard_tools(platform)


def _peer_tools(platform: Any) -> list[Tool]:
    from .records_peers import peer_tools

    return peer_tools(platform)


def _phone_tools(platform: Any) -> list[Tool]:
    from .records_phone import phone_tools

    return phone_tools(platform)


def _phone_send_tools(platform: Any) -> list[Tool]:
    from ..comm.phone_send import phone_send_tools

    return phone_send_tools(platform)


def _app_task_tools(platform: Any) -> list[Tool]:
    from .records_app_tasks import app_task_tools

    return app_task_tools(platform)


def _desktop_record_tools(platform: Any) -> list[Tool]:
    from .records_desktop import desktop_record_tools

    return desktop_record_tools(platform)


def _upkeep_tools(platform: Any) -> list[Tool]:
    from .records_upkeep import upkeep_tools

    return upkeep_tools(platform)


def _conn_record_tools(platform: Any) -> list[Tool]:
    from .records_connections import connections_record_tools

    return connections_record_tools(platform)


def _tools_record_tools(platform: Any) -> list[Tool]:
    from .records_tools import tools_record_tools

    return tools_record_tools(platform)


def _apps_record_tools(platform: Any) -> list[Tool]:
    from .records_apps import apps_record_tools

    return apps_record_tools(platform)


# ----------------------------------------------- undo for the create tools


async def capture_create_undo(
    platform: Any, record: str, name: str, *, pending: bool = False
) -> dict[str, Any] | None:
    """A create tool gains an Undo: the same snapshot (None for a brand-new
    record, so Undo removes it; the prior version for one re-saved in place —
    a workflow saved again, a webhook slug registered again).

    ``pending=True`` is for a record whose id the STORE mints (a goal, a
    reflex rule): nothing exists to snapshot yet, so the descriptor is
    captured with no name and the tool names it after the write with
    :func:`bind_created`. The registry journals the descriptor only after a
    SUCCESSFUL execute (the same post-execute fill as ``finalize_post_hash``),
    so a failed create leaves no row."""
    _CHANGE_ID.set("")
    _PENDING.set(None)
    if pending:
        change_id = new_id("rec")
        _CHANGE_ID.set(change_id)
        desc = {
            "kind": RECORD_RESTORE,
            "pre_inline": json.dumps({"record": record, "name": "", "prior": None, "change_id": change_id}),
        }
        _PENDING.set(desc)
        return desc
    if not name:
        return None
    try:
        prior = await asyncio.to_thread(_SNAP[record], platform, name)
    except Exception:  # noqa: BLE001
        return None
    change_id = new_id("rec")
    _CHANGE_ID.set(change_id)
    return {
        "kind": RECORD_RESTORE,
        "pre_inline": json.dumps({"record": record, "name": name, "prior": prior, "change_id": change_id}, default=str),
    }


def bind_created(name: str) -> None:
    """Name the record a ``pending`` capture is about, once the store minted
    it. A no-op when this call captured nothing (a direct ``execute``)."""
    desc = _PENDING.get()
    if not desc or not name:
        return
    try:
        meta = json.loads(desc.get("pre_inline") or "{}")
    except (TypeError, ValueError):
        return
    meta["name"] = str(name)
    desc["pre_inline"] = json.dumps(meta, default=str)
    _PENDING.set(None)


_CREATE_WORDS = {
    "schedule": "Schedule",
    "workflow": "Workflow",
    "webhook": "Webhook",
    "sentinel": "Watcher",
    "goal": "Goal",
    "reflex": "Rule",
    # Leap 08-a: a goal from chat (goal_start).
    "goal_contract": "Goal",
}


def create_card(
    record: str, name: str, new: str | None, *, existed: bool = False, label: str = ""
) -> dict[str, Any] | None:
    """The reply's card for a create — only when this call captured an Undo
    (no ledger row, no card: a direct ``execute`` keeps its old result)."""
    if not _CHANGE_ID.get():
        return None
    word = _CREATE_WORDS.get(record, record.title())
    return {
        "title": f"{word} {'updated' if existed else 'created'}",
        "key": f"{record}.{name}",
        "label": label or f"{word} “{name}”",
        "old": None,
        "new": new,
        "change_id": _CHANGE_ID.get(),
    }
