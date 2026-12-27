"""Goals from Chat, Local only and the change history, from chat (v1.435.0,
chat-first plan Wave 3 group I; the owner's decisions D3 and D4).

Three gaps the plan's B2 table measured, each closed the way the other
record tools are (``settings.records``):

* GOALS FROM CHAT. The goal contracts chat makes (``goals/``, the "Goals from
  Chat" list on the Autonomy page) were invisible to chat: ``goal_list``
  showed only the simple standing goals and ``goal_update`` / ``goal_delete``
  acted only on those. Now ``goal_list`` lists the contracts too (marked as
  such), and the two writers pause, resume, stop and delete one — through the
  engine's OWN doors (``GoalEngine.resume_goal`` / ``stop_goal`` /
  ``delete_goal`` and the store's guarded transition, the very code the
  ``/goals`` routes run). Each change has an Undo (:func:`restore_goal_contract`
  puts the whole row back, its schedule and the always-allows a delete took
  back); a STOP that ended a run in progress cannot start that run again, and
  the result says so.

* LOCAL ONLY FOR THIS CHAT (D3). ``chat_local_only`` turns it on (no card)
  or off (a card EVERY time, in every posture, past every grant — a
  once-only spend check, the plan door's rule). A chat an app holds Local
  only (Microsoft 365, ``egress.HOLDS_KEY``) is never turned off. The
  reply being written keeps the scope it started with (``egress.LOCAL_ONLY``
  is fixed when a turn starts), so the result says the change applies from
  the NEXT message — never that this reply is now local. A new chat's first
  turn has no saved id: its choice waits by turn id (``egress.
  note_pending_local_only``) and the link route applies it. The result
  carries a card keyed :data:`LOCAL_ONLY_CARD_KEY`: the chat page reads it to
  set its own switch, which every later save of the chat carries (without it
  the page's next save would put the old value back).

  The default for NEW chats is a setting row (``chat_new_local_only``,
  "Start new chats local only"): changed through the settings tools (off is
  ask-floor), read by the chat page when it starts a new chat.

* UNDO AND HISTORY (D4). ``changes_list`` reads the undo journal — what Iron
  Jarvis changed recently: settings, records, files, memory notes — names and
  plain words only, never a value or a file's contents. ``change_undo``
  reverses one through THE code ``POST /undo/{id}`` runs
  (``routes.undo.perform_undo``, the one ``config_undo`` already shares);
  it ALWAYS shows a card naming exactly the change it will undo, and undoes
  that one even if a newer change lands while the card waits. What the
  journal cannot reverse (no inverse kept, a message sent, money spent, a
  change already undone) is refused in plain words before anything runs.

REVIEW (v1.435.0), each pinned in tests/test_chat_history_review_v14350.py:

* ``chat_local_only`` and ``change_undo`` act only in a chat on the Chat page
  (session "chat", the chat's failure surface — :func:`_chat_page_problem`):
  an agent run's card is a phone alert anyone can answer "approve" to, the
  browser sidebar has no saved chat, the phone and a coding session neither.
  Elsewhere there is no card (``SpendCheck(ask=False)``) and execute refuses.
* Both cards are SAFETY cards (``once_reason`` :data:`LOCAL_ONLY_REASON` /
  :data:`UNDO_REASON`, in ``harness/stall.SAFETY_REASONS`` and
  ``dashboard/lib/onceReason.ts``): Enter never allows them.
* Turning Local only ON in a reply that is not Local only HOLDS that reply's
  steer notes (``core/turns.TurnHandle.hold_steers``): a note typed after it
  stays in the box and goes with the next, Local only, message.
* An undo of a pause / resume / stop of a goal from chat puts back its STATE
  only, never its books (spend, checkpoint); only an undo of a DELETE gives
  its always-allows back.
* The history never tells a turn that may not recall Local only chats the
  NAME of a change made in Local only work (:func:`local_only_rows`).
* ``config_undo`` (records.py) refuses an undo that would put a setting back
  at a value that always asks (``records.protected_restores``).

Every snapshot, restore and read is BLOCKING (SQLite) and runs through
``asyncio.to_thread``. Every pattern here is linear (each repeat bounded, no
two adjacent unbounded runs).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

from ..core.ids import new_id
from ..tools.base import Reversibility, SpendCheck, Tool, ToolContext, ToolResult
from . import records as R

log = logging.getLogger("ironjarvis.settings")

#: The two history tools and their default permission. Kept OUT of
#: ``records.RECORD_TOOL_TIERS`` (as ``config_undo`` is): neither carries a
#: card, and neither is itself a configuration change on the ledger.
HISTORY_TOOL_TIERS: dict[str, str] = {"changes_list": "allow", "change_undo": "ask"}
LOCAL_ONLY_TOOL = "chat_local_only"
#: The card key the chat page reads to set its Local only switch
#: (dashboard/lib/localOnlyChat.ts, pinned equal).
LOCAL_ONLY_CARD_KEY = "chat.local_only"
#: Review (v1.435.0): the once-only cards these tools put up are SAFETY cards
#: (``harness/stall.SAFETY_REASONS``, ``dashboard/lib/onceReason.ts``): Enter
#: never allows them and they never go to the phone. Turning Local only off is
#: a privacy decision; an undo cannot itself be undone.
LOCAL_ONLY_REASON = "privacy"
UNDO_REASON = "undo"
#: Review: both tools act for the person looking at a chat on the Chat page —
#: never from an agent run (its ask can be answered from the phone), the
#: browser sidebar (it has no saved chat: "now on" would be a lie), the phone
#: or a coding session.
CHAT_PAGE_ONLY = "{what} can be changed only from a chat on the Chat page, by the person looking at it."


def _chat_page_problem(ctx: Any, what: str) -> str:
    """"" when this call is a chat turn on the Chat page (session "chat", the
    chat's own failure surface — ``mcp.tools.chat_only_refusal``'s rule),
    else the refusal. Never raises (unknown = refused)."""
    try:
        from ..providers.failure_words import SURFACE_CHAT, current_surface

        if str(getattr(ctx, "session_id", "") or "") == "chat" and current_surface() == SURFACE_CHAT:
            return ""
    except Exception:  # noqa: BLE001 — unknown: refused
        pass
    return CHAT_PAGE_ONLY.format(what=what)

# --------------------------------------------------------------------------
# arming
# --------------------------------------------------------------------------

#: THIS chat — never "every chat", "new chats".
_THIS_CHAT = r"(?:this|the|our|my)\s+(?:chat|conversation|thread)"
_ON_MY_PC = (
    r"(?:on|to|in)\s+(?:my|this|the|our)\s+(?:own\s+)?"
    r"(?:pc|computer|machine|laptop|desktop|device|network)\b"
)
_LOCAL = r"local(?:[\s-]+only)?\b"
_LOCAL_ONLY_RX = re.compile(
    # "keep this chat on my PC", "make this conversation local only"
    r"\b(?:keep|make|set|switch|turn|put|mark|move)\s+" + _THIS_CHAT
    + r"\s+(?:to\s+|as\s+|back\s+to\s+)?(?:(?:just|only|strictly|completely|entirely|purely)\s+)?"
    r"(?:" + _LOCAL + r"|" + _ON_MY_PC + r"|off\s+the\s+cloud\b|private\b|offline\b)"
    # "turn on local only", "turn local only off", "disable local only"
    r"|\b(?:turn|switch|toggle|set)\s+(?:on|off|back\s+on)\s+(?:the\s+)?local[\s-]+only\b"
    r"|\b(?:turn|switch|toggle|set)\s+(?:the\s+)?local[\s-]+only\s+(?:on|off|back\s+on)\b"
    r"|\b(?:enable|disable|activate|deactivate)\s+(?:the\s+)?local[\s-]+only\b"
    r"|\blocal[\s-]+only\s+(?:for|in|on)\s+" + _THIS_CHAT
    # "don't send this chat to the cloud"
    + r"|\b(?:don'?t|do\s+not|never)\s+send\s+(?:" + _THIS_CHAT + r"|anything\s+(?:here|in\s+" + _THIS_CHAT
    + r"))\s+to\s+(?:the\s+)?cloud\b"
    # "this chat should stay on my PC" / "this chat can use the cloud again"
    r"|\b" + _THIS_CHAT + r"\s+(?:should|must|needs?\s+to|has\s+to)\s+(?:stay|be\s+kept|remain)\s+(?:"
    + _LOCAL + r"|" + _ON_MY_PC + r"|off\s+the\s+cloud\b)"
    r"|\b(?:let|allow)\s+" + _THIS_CHAT + r"\s+(?:to\s+)?use\s+(?:the\s+)?cloud\b"
    r"|\b(?:stop|quit)\s+keeping\s+" + _THIS_CHAT + r"\s+(?:local\b|" + _ON_MY_PC + r")"
    r"|\btake\s+" + _THIS_CHAT + r"\s+off\s+local[\s-]+only\b",
    re.IGNORECASE,
)
#: The NEW-chat default is a setting (the settings tools), not this chat.
_OTHER_CHATS_RX = re.compile(
    r"\b(?:new|future|every|all|other|later)\s+(?:chats|conversations)\b|\bby\s+default\b", re.IGNORECASE
)
_THIS_CHAT_RX = re.compile(r"\b" + _THIS_CHAT + r"\b", re.IGNORECASE)

_ACTOR = r"(?:you|jarvis|iron\s+jarvis)"
#: Next leaps 40-a: the words that put many changes back at once.
_UNDO_VERB = r"(?:undo|revert|reverse|roll\s*back|put\s+back|take\s+back)"
_MANY = (
    r"(?:everything|every\s+change|all(?:\s+of)?(?:\s+(?:the|my|your|these|those|them))?"
    r"(?:\s+(?:changes|edits|files))?)"
)
_CHANGES_LIST_RX = re.compile(
    # "what did you change today?", "what have you edited?"
    r"\bwhat\s+(?:did|have|has)\s+" + _ACTOR + r"\s+(?:just\s+|already\s+)?"
    r"(?:change|changed|edit|edited|modify|modified|touch|touched|undo|undone)\b"
    # "what changes did you make", "which files did you change"
    r"|\b(?:what|which)\s+(?:changes|edits|files|settings)\s+(?:did|have|has)\s+" + _ACTOR + r"\b"
    # "show me the changes you made", "list your recent changes"
    r"|\b(?:show|list|give|tell)\s+(?:me\s+)?(?:about\s+)?(?:(?:the|your|all|recent|latest|last)\s+){0,3}"
    r"(?:changes|edits)\s+(?:you|jarvis|iron\s+jarvis)\b"
    r"|\b(?:show|list|give)\s+(?:me\s+)?(?:(?:your|all|recent|latest|last)\s+){1,3}(?:changes|edits)\b"
    r"|\b(?:show|list|tell)\s+(?:me\s+)?what\s+" + _ACTOR + r"\s+(?:changed|edited|did)\b"
    r"|\bchanges\s+(?:you(?:'ve|\s+have)?\s+made|you\s+did|(?:iron\s+)?jarvis\s+made)\b"
    r"|\b(?:change|undo)\s+history\b"
    r"|\bhistory\s+of\s+(?:your|the|my)\s+changes\b"
    # Next leaps 40-a: "what did the 3 pm run change?"
    r"|\bwhat\s+(?:did|has)\s+(?:the|my|this|that|today'?s|yesterday'?s)\s+[^.!?\n]{0,30}?\b(?:run|schedule)\s+"
    r"(?:change|changed|edit|edited|touch|touched|do|did)\b"
    # Next leaps 40-c: the day as it happened. "what did you do today?",
    # "what have you been up to this morning?", "walk me through my day".
    r"|\bwhat\s+(?:did|have|has)\s+" + _ACTOR + r"\s+(?:been\s+)?"
    r"(?:do|done|doing|get\s+done|got\s+done|up\s+to|work\s+on|worked\s+on|working\s+on)\s+(?:all\s+)?"
    r"(?:today|yesterday|this\s+(?:morning|afternoon|evening)|so\s+far(?:\s+today)?)\b"
    r"|\bwalk\s+me\s+through\s+(?:my|the|your|today'?s|yesterday'?s)\s+day\b"
    r"|\b(?:my|the|your)\s+day\s+(?:as\s+it\s+happened|in\s+order)\b",
    re.IGNORECASE,
)
_CHANGE_UNDO_RX = re.compile(
    # "undo the last file edit", "revert your last change", "roll back my recent change"
    r"\b(?:undo|revert|reverse|roll\s*back)\s+(?:(?:the|my|your|that|this)\s+)?"
    r"(?:(?:last|latest|previous|recent|most\s+recent)\s+)"
    r"(?:file\s+|setting\s+)?(?:edit|edits|change|changes|write|save|setting)\b"
    # "undo that file edit", "undo the file change"
    r"|\b(?:undo|revert|reverse|roll\s*back)\s+(?:(?:the|my|your|that|this)\s+)?file\s+"
    r"(?:edit|edits|change|changes|write|save)\b"
    # "undo the change you made to notes.txt", "revert what you did"
    r"|\b(?:undo|revert|reverse|roll\s*back)\s+(?:(?:the|that|this)\s+)?(?:change|changes|edit|edits)\s+"
    + _ACTOR + r"\b"
    r"|\b(?:undo|revert|reverse|roll\s*back|put\s+back|take\s+back)\s+what\s+" + _ACTOR
    + r"\s+(?:just\s+)?(?:did|changed|edited|wrote)\b"
    # v1.487.0: "put it back the way it was", "put my spreadsheet back how it was".
    r"|\bput\s+(?:it|that|this|things|everything|(?:my|the)\s+\w+)\s+back\s+(?:the\s+way|how|as)\s+"
    r"(?:it|they)\s+(?:was|were)\b"
    # "undo that" — config_undo's own phrases (records._UNDO_WORDS): the
    # newest change of ANY kind, named on the card.
    r"|\bundo\s+(?:that|it|this|my\s+last\s+change)\b"
    # Next leaps 40-a: many at once. "undo everything from the 3 pm run",
    # "revert all the changes from the 3pm task", "roll back everything the
    # 15:00 schedule did" — a run, task or schedule is named (never "undo
    # everything in this paragraph").
    + r"|\b" + _UNDO_VERB + r"\s+" + _MANY
    + r"\s+(?:from|in|by|during|of|that|the|made\s+(?:by|in|during))\s+[^.!?\n]{0,40}?\b(?:run|task|schedule)s?\b"
    # "put back everything you changed today"
    + r"|\b" + _UNDO_VERB + r"\s+(?:everything|all)\s+" + _ACTOR
    + r"\s+(?:just\s+)?(?:did|changed|made|wrote|edited)\b"
    # "undo all of these changes", "undo these two changes" (after a list)
    + r"|\b" + _UNDO_VERB + r"\s+(?:all\s+(?:of\s+)?)?(?:these|those)(?:\s+(?:\d{1,3}|two|three|four|five|six|"
    r"seven|eight|nine|ten|eleven|twelve))?\s+(?:changes|edits)\b"
    # "undo everything from today", "undo all the changes made this morning"
    + r"|\b" + _UNDO_VERB + r"\s+" + _MANY + r"\s+(?:from|made)\s+(?:today|yesterday|this\s+(?:morning|afternoon|evening))\b",
    re.IGNORECASE,
)


def history_tools_for(text: str) -> list[str]:
    """The tools of this module a chat message plausibly asks for (called
    ONCE by ``records.record_tools_for``). A QUESTION keeps only the reader
    ``changes_list`` (``records.is_question``): "how do I keep this chat on
    my PC?" never arms the switch. Never raises."""
    try:
        t = text or ""
        out: list[str] = []
        question = R.is_question(t)
        if _CHANGES_LIST_RX.search(t):
            out.append("changes_list")
        if question:
            return out
        if _CHANGE_UNDO_RX.search(t):
            out.append("change_undo")
        if _LOCAL_ONLY_RX.search(t) and not (_OTHER_CHATS_RX.search(t) and not _THIS_CHAT_RX.search(t)):
            out.append(LOCAL_ONLY_TOOL)
        return out
    except Exception:  # noqa: BLE001 — a matcher fault arms nothing new
        return []


# --------------------------------------------------------------------------
# goals from chat (goal contracts)
# --------------------------------------------------------------------------

#: A contract's state in words (the Autonomy page's own vocabulary).
CONTRACT_STATE_WORDS = {
    "active": "running",
    "paused": "paused",
    "satisfied": "done",
    "failed": "failed",
    "stopped": "stopped",
    "tripped": "stopped after failures",
}
#: goal_list's ``status`` filter, read for a contract.
_STATUS_TO_STATES = {
    "active": ("active",),
    "paused": ("paused",),
    "done": ("satisfied",),
    "abandoned": ("stopped", "failed", "tripped"),
    "stopped": ("stopped", "failed", "tripped"),
}
_CONTRACT_DATES = ("created_at", "updated_at", "last_run_at")
CONTRACT_FIELDS_REFUSAL = (
    "A goal from chat can be paused, resumed, stopped, given more budget (budget, in dollars), "
    "marked done when only you can finish it, or deleted from here. Its contract and schedule "
    "are not changed from chat."
)

def _goal_engine(platform: Any) -> Any:
    try:
        return getattr(platform, "goal_engine", None)
    except Exception:  # noqa: BLE001 — a bare platform has none
        return None


def contract_store(platform: Any) -> Any:
    eng = _goal_engine(platform)
    return getattr(eng, "store", None) if eng is not None else None


def contract_rows(platform: Any, status: Any = None) -> list[dict[str, Any]]:
    """The goal contracts for ``goal_list``, newest first. Blocking. ``[]``
    when there is no goal engine or it cannot be read (the store's own reads
    never raise)."""
    store = contract_store(platform)
    if store is None:
        return []
    states = _STATUS_TO_STATES.get(str(status or ""), None)
    out: list[dict[str, Any]] = []
    try:
        records = store.list()
    except Exception:  # noqa: BLE001
        return []
    from ..goals.store import goal_view
    from ..providers.egress import may_recall_local_only_chats

    # H-1's rule for listers (schedule_list, start_list): only a turn that
    # itself stays on this network sees a Local only record's words; a
    # message sent with the one-message OK does not (review, 08-a round 3).
    here_local = may_recall_local_only_chats()
    for rec in records:
        if states is not None and rec.state not in states:
            continue
        contract = " ".join(str(rec.contract_text or "").split())
        try:
            view = goal_view(rec)
        except Exception:  # noqa: BLE001 — the row still lists, with less
            view = {}
        # H-1 / leap 08-a (review): a goal Local only work made keeps its
        # words home: in a chat that is not Local only it is listed by its id
        # and state only, never its name, contract or "Done when".
        home = bool(getattr(rec, "local_only", False)) and not here_local
        checker = str(view.get("checker_words") or "")
        if home and checker:
            # Review: the checker's sentence names the checks derived from
            # "Done when" (a client's file name, a quoted phrase); a Local
            # only goal says only THAT Jarvis checks it, never what.
            try:
                from ..goals.checker import verifier_words

                v = rec.decoded_verifier()
                if str(v.get("kind") or "manual") != "manual":
                    checker = verifier_words(v, name_checks=False)
            except Exception:  # noqa: BLE001 — unsure: say nothing of it
                checker = ""
        out.append(
            {
                "id": rec.id,
                "name": "A Local only goal" if home else rec.name,
                "state": rec.state,
                "state_words": CONTRACT_STATE_WORDS.get(rec.state, rec.state),
                "schedule": rec.schedule or "",
                "contract": "" if home else (contract if len(contract) <= 160 else contract[:159].rstrip() + "…"),
                "kind": "goal_from_chat",
                # Leap 08-a (review, G9): what this release adds to a goal,
                # so chat answers "who works on it / why did it stop / what
                # has it cost" from the record, never a guess.
                "agent": " ".join(str(getattr(rec, "agent_name", "") or "").split()),
                "done_when": "" if home else str(view.get("done_when") or ""),
                "used": str(view.get("used_words") or ""),
                "paused_reason": str(view.get("paused_reason") or ""),
                "checker": checker,
                "checker_cost": _checker_cost_words(rec.decoded_spent()),
                "can_mark_done": bool(view.get("can_mark_done")),
                # Leap 08-b (G9): its list, kept from one try to the next:
                # the counts, and (its words staying home for a Local only
                # goal) the next items still to do.
                **_list_row(platform, rec.id, names=not home),
            }
        )
    return out


def _list_row(platform: Any, goal_id: str, *, names: bool) -> dict[str, Any]:
    """``goal_list``'s part for a goal's list (``goals/goal_list.list_row``):
    ``{"list": "3 done, 1 doing, 4 still to do", "list_next": [...],
    "list_failed": [{"name", "note"}, ...]}``. Blocking; never raises."""
    eng = _goal_engine(platform)
    try:
        from ..goals.goal_list import list_row

        return list_row(eng.list_store() if eng is not None else None, goal_id, names=names)
    except Exception:  # noqa: BLE001 — the goal still lists, without its list
        return {"list": "", "list_doing": [], "list_next": [], "list_failed": []}


def _checker_cost_words(spent: dict[str, Any]) -> str:
    """The checker's part of a goal's spend ("the checker used $0.03 of the
    $0.41 in 4 checks"), the Autonomy card's ``checkerCost`` in chat's
    words; "" when it made none. Pure."""
    try:
        calls = int(spent.get("checker_calls") or 0)
        if calls <= 0:
            return ""
        n = f"{calls} check{'s' if calls != 1 else ''}"
        dollars = float(spent.get("checker_dollars") or 0)
        if dollars > 0:
            return f"the checker used ${dollars:.2f} of the ${float(spent.get('dollars') or 0):.2f} in {n}"
        tokens = int(spent.get("checker_tokens") or 0)
        return f"the checker used {tokens:,} of the {int(spent.get('tokens') or 0):,} tokens in {n}"
    except (TypeError, ValueError):
        return ""


def contract_lines(rows: list[dict[str, Any]]) -> list[str]:
    """``goal_list``'s lines for the contracts (empty for none). Leap 08-a
    (review, G9): each line says who works on it, "Done when", what it has
    used of its budget, why it paused at its budget (Add budget) and who
    decides it is done, with the checker's part of the spend."""
    if not rows:
        return []
    from ..goals.models import names_the_team
    from ..goals.tools import TEAM_WORKER_WORDS

    lines = [
        "Goals from chat (each runs as agent work; pause, resume, stop or delete one by its id; "
        "add budget to one that paused at its budget; mark done one only you can finish):"
    ]
    for r in rows:
        tail = f", on schedule {r['schedule']}" if r["schedule"] else ""
        line = f"- [goal from chat, {r['state_words']}] {r['name']} (id {r['id']}){tail}"
        who = r.get("agent") or "Iron Jarvis"
        if names_the_team(who):
            who = TEAM_WORKER_WORDS  # leap 08-d: one way to name the team
        extra = [f"who works on it: {who}"]
        if r.get("done_when"):
            extra.append(f"done when: {r['done_when']}")
        if r.get("used"):
            extra.append(f"used {r['used']}")
        if r.get("paused_reason"):
            extra.append(f"paused: {r['paused_reason']}")
        if r.get("checker"):
            extra.append(str(r["checker"]).rstrip("."))
        if r.get("checker_cost"):
            extra.append(str(r["checker_cost"]))
        if r.get("list"):
            # Leap 08-b: its list, kept from one try to the next.
            named = [
                f"{label}: " + "; ".join(f"“{k}”" for k in keys)
                for label, keys in (("doing", r.get("list_doing") or []), ("next", r.get("list_next") or []))
                if keys
            ]
            # The items that could not be done, each with why (the note a
            # try left on it): chat can say which failed, and why.
            failed = [
                f"“{f.get('name')}”" + (f" ({f['note']})" if f.get("note") else "")
                for f in (r.get("list_failed") or [])
                if isinstance(f, dict) and f.get("name")
            ]
            if failed:
                named.append("failed: " + "; ".join(failed))
            extra.append(f"its list: {r['list']}" + (f" ({', '.join(named)})" if named else ""))
        lines.append(line + ". " + "; ".join(extra) + ".")
    return lines


def resolve_goal_kind(platform: Any, ref: str) -> tuple[str, str, str]:
    """``(record, id, problem)`` for a goal named by its id or its exact words
    — a standing goal (``records.resolve_goal``'s rule, record ``"goal"``) or a
    goal from chat (its name or its contract, record ``"goal_contract"``).
    Blocking. ``("", "", "")`` when nothing matches; ``problem`` when more
    than one goal does."""
    ref = (ref or "").strip()
    if not ref:
        return "", "", ""
    intent = getattr(platform, "intent", None)
    store = contract_store(platform)
    if intent is not None and intent.get_goal(ref) is not None:
        return "goal", ref, ""
    if store is not None and store.get(ref) is not None:
        return "goal_contract", ref, ""
    folded = ref.casefold()
    hits: list[tuple[str, str, str]] = []
    if intent is not None:
        hits += [("goal", g.id, g.text) for g in intent.list_goals() if (g.text or "").strip().casefold() == folded]
    if store is not None:
        hits += [
            ("goal_contract", c.id, c.name)
            for c in store.list()
            if folded in ((c.name or "").strip().casefold(), (c.contract_text or "").strip().casefold())
        ]
    if len(hits) == 1:
        return hits[0][0], hits[0][1], ""
    if not hits:
        return "", "", ""
    rows = "; ".join(f"{gid} — {words}" for _k, gid, words in hits[:10])
    return "", "", f"{len(hits)} goals match {ref!r}; name one by its id: {rows}"


def snap_goal_contract(platform: Any, goal_id: str) -> dict[str, Any] | None:
    """Every column of one goal contract (dates as ISO text) plus the ids of
    the always-allows it holds — what a delete takes back. Blocking."""
    store = contract_store(platform)
    if store is None:
        return None
    rec = store.get(goal_id)
    if rec is None:
        return None
    out = {k: (R._iso(v) if k in _CONTRACT_DATES else v) for k, v in rec.model_dump().items()}
    grants: list[str] = []
    store_g = getattr(platform, "grants", None)
    if store_g is not None:
        try:
            grants = [g.id for g in store_g.list("goal", goal_id)]
        except Exception:  # noqa: BLE001 — no grants known
            grants = []
    out["grants"] = grants
    # Leap 08-b: how many items its list holds, so the Undo of a delete can
    # say whether it brought the whole list back (a count, never the items:
    # a delete MOVES them aside, ``GoalEngine.set_aside_list``).
    out["list_items"] = _list_total(platform, goal_id)
    return out


def _list_total(platform: Any, goal_id: str) -> int:
    """How many items a goal from chat's list holds (0 when it has none or
    it cannot be read). Blocking; never raises."""
    eng = _goal_engine(platform)
    try:
        view = eng.list_view(goal_id) if eng is not None else None
        return int(((view or {}).get("summary") or {}).get("total") or 0)
    except Exception:  # noqa: BLE001
        return 0


def _put_back_list_words(platform: Any, goal_id: str, prior: dict[str, Any]) -> str:
    """The Undo of a goal's delete puts its list back (``GoalEngine.
    put_back_list``) and says so: ", and its list (8 items)", or, plainly,
    what it could not bring back. "" for a goal that had no list. Blocking;
    never raises."""
    try:
        expected = max(0, int(prior.get("list_items") or 0))
    except (TypeError, ValueError):
        expected = 0
    eng = _goal_engine(platform)
    try:
        if eng is None:
            raise RuntimeError("no goal engine")
        back = eng.put_back_list(goal_id)
        there = int(back.get("moved") or 0) + int(back.get("dropped") or 0)
    except Exception:  # noqa: BLE001 — say it, never claim it
        log.warning("goal %s: its list was not put back on undo", goal_id, exc_info=True)
        return " (its list could not be brought back)" if expected else ""
    if expected and there == 0:
        return " (its list could not be brought back)"
    if expected and there < expected:
        return f", and {there} of the {expected} items on its list (the rest could not be brought back)"
    if there:
        return f", and its list ({there} item{'s' if there != 1 else ''})"
    return ""


def restore_goal_contract(platform: Any, goal_id: str, prior: dict[str, Any] | None) -> str:
    """Put a goal from chat back as the snapshot had it: every column (a
    deleted one is recreated with its own id), its schedule row kept in step
    with its state (the store's own rule), and the always-allows a delete
    took back given back. Blocking."""
    from ..core.db import session_scope
    from ..goals.models import GoalContractRecord

    eng = _goal_engine(platform)
    store = contract_store(platform)
    if store is None:
        raise R.RecordError("the goal engine is not available on this build")
    if prior is None:
        if eng is None or eng.delete_goal(goal_id) is None:
            return "undo: the goal from chat was already gone"
        return f"undo: removed the goal from chat '{goal_id}'"
    if wake_change_only(prior):
        # Leap 08-c (review): a change to what wakes a goal, or to when it
        # tells you, is always made on its own and changes nothing else, so
        # its Undo puts back THE FIELD(S) IT TOUCHED and nothing else: never
        # the state the snapshot had (Tell me less, then Stop, then Undo
        # must leave the goal stopped), never its breaker or its schedule,
        # and Tell me less's Undo never what wakes it. A later change to
        # either (recorded or not) refuses this Undo before it gets here
        # (``records._left_view`` judges both).
        touched = wake_fields_touched(prior)
        back = store.put_wake_back(goal_id, **{f: str(prior.get(f) or "") for f in touched})
        name = prior.get("name") or goal_id
        if back is None:
            return f"undo: the goal from chat '{name}' was already gone"
        if touched == ("tell",):
            return f"undo: put back when the goal from chat '{name}' tells you"
        if touched == ("wake_json",):
            return f"undo: put back what wakes the goal from chat '{name}'"
        return f"undo: put back what wakes the goal from chat '{name}' and when it tells you"
    fields = set(GoalContractRecord.model_fields)
    with session_scope(platform.engine) as db:
        row = db.get(GoalContractRecord, goal_id)
        recreated = row is None
        if row is None:
            row = GoalContractRecord(id=goal_id)
        state_now = row.state if not recreated else ""
        if recreated:
            # Undo of a DELETE: the whole row back, with its own id.
            for f, v in prior.items():
                if f in ("id", "grants") or f not in fields:
                    continue
                setattr(row, f, R._dt(v) if f in _CONTRACT_DATES else v)
        else:
            # Review (v1.435.0): undo of a pause / resume / stop puts back the
            # STATE the change moved — never the goal's books. Its spend, its
            # checkpoint and its breaker are the engine's (single writer): a
            # stop's cancelled run settled its spend AFTER the snapshot, and
            # writing the snapshot back erased that spend (the budget gate then
            # allowed more) and put back a `running_session_id` for a run that
            # had ended (the next boot read it as interrupted: a false breaker
            # strike). A tripped goal gets its breaker back with its state, so
            # it says why it stopped.
            row.state = str(prior.get("state") or row.state)
            if row.state == "tripped" and prior.get("breaker_json"):
                row.breaker_json = str(prior.get("breaker_json"))
            if prior.get(BUDGET_CHANGE_MARK) and prior.get("budget_json"):
                # Leap 08-a: the Undo of Add budget puts the budget back.
                row.budget_json = str(prior.get("budget_json"))
            if prior.get(WAKE_CHANGE_MARK):
                # Leap 08-c: the Undo of a change to what wakes it, or of Tell
                # me less, puts back what it touched (never its wake's books).
                for f in wake_fields_touched(prior):
                    setattr(row, f, str(prior.get(f) or ""))
            if row.state != "tripped":
                # Leap 08-a: a goal put back PAUSED AT ITS BUDGET is marked so
                # again (merged into today's breaker: its failures are the
                # engine's); any other state carries no budget mark.
                try:
                    was = json.loads(prior.get("breaker_json") or "{}")
                except (TypeError, ValueError):
                    was = {}
                breaker = row.decoded_breaker()
                had = (breaker.get("paused_by"), breaker.get("last_reason"))
                if row.state == "paused" and isinstance(was, dict) and was.get("paused_by"):
                    breaker["paused_by"] = was.get("paused_by")
                    breaker["last_reason"] = was.get("last_reason") or breaker.get("last_reason")
                else:
                    breaker.pop("paused_by", None)
                if (breaker.get("paused_by"), breaker.get("last_reason")) != had:
                    row.breaker_json = json.dumps(breaker)
            from ..core.ids import utcnow

            row.updated_at = utcnow()
        db.add(row)
        db.commit()
    if not recreated and prior.get(REPORT_CHANGE_MARK):
        # Idea 39 (39-a): the Undo of a report_here change puts back the chat
        # it reported to (a chat that is gone since stays unset).
        R._restore_report_target(platform, "goal", goal_id, prior)
    from ..tools.rehearse_first import MODE_CHANGE_MARK, set_mode

    if not recreated and prior.get(MODE_CHANGE_MARK):
        # Leap 06-c: the Undo of Keep it without rehearsing: it waits again
        # (a first try it started is not undone; its Undo answer says so).
        set_mode(platform.engine, "goal", goal_id, str(prior.get("mode") or ""))
        note_mode = " (it waits to be kept again; a try it already started is not undone)"
    else:
        note_mode = ""
    try:
        # The store's schedule rule (enabled IFF active) — the same call every
        # state door ends in.
        store._sync_schedule(goal_id, str(prior.get("schedule") or ""), str(prior.get("state") or ""))
    except Exception:  # noqa: BLE001 — the row is back; the schedule re-syncs on the next state change
        log.warning("goal %s: schedule not re-synced after undo", goal_id, exc_info=True)
    # Only an undo of a DELETE gives always-allows back (the delete took
    # them). An undo of a pause or a stop must never give back one the user
    # revoked on the Autonomy page since (review: that widened what runs
    # without a card).
    given_back = _unrevoke_grants(platform, list(prior.get("grants") or [])) if recreated else 0
    # Leap 08-b: only the Undo of a DELETE brings the goal's list back (the
    # delete moved it aside); it says plainly what it could not.
    listed = _put_back_list_words(platform, goal_id, prior) if recreated else ""
    name = prior.get("name") or goal_id
    note = ""
    try:
        running = json.loads(prior.get("checkpoint_json") or "{}").get("running_session_id")
    except (TypeError, ValueError, AttributeError):
        running = ""
    if running and state_now == "stopped":
        note = " (a run that was stopped is not started again)"
    extra = f", and gave back {given_back} always-allow{'s' if given_back != 1 else ''}" if given_back else ""
    return f"undo: {'recreated' if recreated else 'restored'} the goal from chat '{name}'{listed}{extra}{note}{note_mode}"


def _unrevoke_grants(platform: Any, grant_ids: list[str]) -> int:
    """Give back the always-allows a goal delete took back (those revoked
    since the snapshot). Blocking; never raises."""
    store = getattr(platform, "grants", None)
    if store is None or not grant_ids:
        return 0
    try:
        from ..core.db import session_scope
        from ..core.grants import StandingGrantRecord

        n = 0
        with session_scope(store.engine) as db:
            for gid in grant_ids:
                row = db.get(StandingGrantRecord, str(gid))
                if row is not None and row.revoked_at is not None:
                    row.revoked_at = None
                    db.add(row)
                    n += 1
            db.commit()
        store.refresh()
        return n
    except Exception:  # noqa: BLE001 — the goal is back; its grants can be given again
        log.warning("goal grants not given back after undo", exc_info=True)
        return 0


def _describe_contract(c: dict[str, Any] | None) -> str | None:
    if c is None:
        return None
    words = CONTRACT_STATE_WORDS.get(str(c.get("state") or ""), str(c.get("state") or ""))
    return words + (f", on schedule {c['schedule']}" if c.get("schedule") else "") + R._reports_words(c)


#: Idea 39 (39-a, review): the snapshot marker of a ``goal_update`` that
#: changes where a goal from chat reports, so its Undo puts the chat back
#: (an Undo of a pause alone never re-points reports the user stopped since).
REPORT_CHANGE_MARK = "_report_change"
#: Leap 08-a: the snapshot marker of a ``goal_update`` that ADDS BUDGET, so
#: its Undo puts the budget back (and the budget pause with it); an Undo of a
#: pause alone never touches the budget.
BUDGET_CHANGE_MARK = "_budget_change"
#: Leap 08-c: the snapshot marker of a change to what wakes a goal, or to
#: when it tells you (Tell me less), so its Undo puts them back; an Undo of a
#: pause alone never touches them. Its value names the field(s) the change
#: touched (``["tell"]``, ``["wake_json"]`` or both, :func:`wake_fields_touched`);
#: ``True`` (no list) reads as both.
WAKE_CHANGE_MARK = "_wake_change"
#: Leap 08-c (review): what a wake change's Undo is judged by (``records.
#: _left_view``: a later change to EITHER is a change made since, recorded or
#: not) and, of these, what it writes back: only the field(s) it touched.
WAKE_FIELDS = ("wake_json", "tell")


def wake_change_only(prior: Any) -> bool:
    """Whether the snapshot *prior* is of a change to what wakes a goal or
    when it tells you, made on its own (its Undo writes back only
    :data:`WAKE_FIELDS`, never the state). Pure."""
    from ..tools.rehearse_first import MODE_CHANGE_MARK as _MODE_MARK

    return (
        isinstance(prior, dict) and bool(prior.get(WAKE_CHANGE_MARK))
        and not any(prior.get(m) for m in (REPORT_CHANGE_MARK, BUDGET_CHANGE_MARK, _MODE_MARK))
    )


def wake_fields_touched(prior: Any) -> tuple[str, ...]:
    """The field(s) of :data:`WAKE_FIELDS` the change marked in *prior*
    touched: what its Undo writes back (review: Tell me less's Undo never
    writes what wakes the goal, a wake change's never when it tells). Both
    when the mark names none. Pure."""
    mark = prior.get(WAKE_CHANGE_MARK) if isinstance(prior, dict) else None
    if isinstance(mark, (list, tuple)):
        named = tuple(f for f in WAKE_FIELDS if f in mark)
        if named:
            return named
    return WAKE_FIELDS


def _contract_name(before: dict[str, Any], goal_id: str) -> str:
    """What a chat answer calls a goal from chat. H-1 (review, 08-a round
    3): a goal Local only work made is never named to a turn that may not
    recall Local only chats (``goal_list``'s rule,
    ``egress.may_recall_local_only_chats``): it is "A Local only goal" and
    its id. Never raises; unsure keeps the name home."""
    name = before.get("name") or goal_id
    if not before.get("local_only"):
        return name
    try:
        from ..providers.egress import may_recall_local_only_chats

        if may_recall_local_only_chats():
            return name
    except Exception:  # noqa: BLE001 — unsure: the name stays home
        pass
    return f"A Local only goal ({goal_id})"


async def update_goal_contract(
    tool: Any, goal_id: str, args: dict[str, Any], ctx: "ToolContext | None" = None
) -> ToolResult:
    """``goal_update`` on a goal from chat: pause (``status: paused``),
    resume (``active``), stop (``stopped``, or ``abandoned`` — the standing
    goals' word for it). Through the engine's own doors. Idea 39 (39-a):
    ``report_here`` true makes each try report in THIS chat, false is Stop
    reporting; it is checked before anything changes and applied after the
    state change (which is put back if the report change then fails)."""
    platform = tool.platform
    eng = _goal_engine(platform)
    if eng is None:
        return ToolResult(ok=False, error="Goals from chat are not available right now.")
    before = await asyncio.to_thread(snap_goal_contract, platform, goal_id)
    if before is None:
        return ToolResult(ok=False, error=f"There is no goal {goal_id!r} — goal_list shows each goal's id.")
    if args.get("keep_without_rehearsing") is True:
        # Leap 06-c: a goal from chat that waits to be kept runs for real
        # from now on (its first try starts); the Undo puts it back waiting.
        return await R.keep_without_rehearsing(
            tool, "goal", goal_id, f"Goal from chat “{_contract_name(before, goal_id)}”", f"goal.{goal_id}",
            {k: v for k, v in args.items() if k != "goal"},
        )
    others = [
        k for k in ("text", "category", "priority", "autonomy_level", "action_budget", "spend_budget")
        if args.get(k) is not None
    ]
    status = str(args.get("status") or "").strip().lower()
    report_here = args.get("report_here")
    raw_budget = args.get("budget")
    if others:
        return ToolResult(ok=False, error=CONTRACT_FIELDS_REFUSAL)
    if any(args.get(k) is not None for k in ("tell", "watch_page", "wake_on")):
        # Leap 08-c: what wakes it, and when it tells you: their own call.
        if status or isinstance(report_here, bool) or raw_budget is not None:
            return ToolResult(
                ok=False, error="Change what wakes it, or when it tells you, on its own; change the rest in another step."
            )
        return await _change_contract_wake(tool, eng, goal_id, before, args)
    if raw_budget is not None:
        # Leap 08-a: Add budget — its own call (it may resume the goal), the
        # same door as the Autonomy page's Add budget (``GoalEngine.add_budget``).
        if status or isinstance(report_here, bool):
            return ToolResult(ok=False, error="Add budget on its own; change the rest in another step.")
        return await _add_contract_budget(tool, eng, goal_id, before, raw_budget)
    if not status and not isinstance(report_here, bool):
        return ToolResult(
            ok=False,
            error="Say what to do with it: status paused, active (resume) or stopped, "
            "report_here (true: report each try in this chat; false: Stop reporting), "
            "or budget (Add budget, in dollars).",
        )
    if status == "done":
        if isinstance(report_here, bool):
            return ToolResult(ok=False, error="Mark it done on its own; change the rest in another step.")
        # Leap 08-a (review): a goal ONLY ITS OWNER can finish is marked done
        # here, through the door the Autonomy page's Mark done runs
        # (``GoalEngine.mark_done``); its Undo puts it back as it was. The
        # store's ONE rule refuses a goal Jarvis checks, in its own words
        # (``goals/store.DONE_BY_ITS_CHECK``).
        name = _contract_name(before, goal_id)
        try:
            await eng.mark_done(goal_id)
        except ValueError as exc:
            return ToolResult(ok=False, error=f"The goal from chat '{name}' was not marked done: {exc}.")
        after = await asyncio.to_thread(snap_goal_contract, platform, goal_id)
        return ToolResult(
            ok=True,
            output=f"Marked the goal from chat '{name}' done. Its schedule stopped; Undo puts it back as it was.",
            data={
                "record_change": tool._card(
                    "Goal changed", f"Goal from chat “{name}”", _describe_contract(before),
                    _describe_contract(after), f"goal.{goal_id}",
                )
            },
        )
    from ..agents.chat_delivery import report_chat_for, set_report_target

    report_chat = ""
    if report_here is True and ctx is not None:
        # Review: a NEW chat's first turn reads its chat through the turn.
        report_chat = await asyncio.to_thread(report_chat_for, platform, ctx)
    if report_here is True and not report_chat:
        return ToolResult(ok=False, error="Reports go to a saved chat on the Chat page; this one cannot take them.")
    name = _contract_name(before, goal_id)
    state = str(before.get("state") or "")
    running = ""
    did = ""
    try:
        if not status:
            pass
        elif status == "paused":
            if state == "paused":
                return ToolResult(ok=False, error=f"The goal from chat '{name}' is already paused.")
            await asyncio.to_thread(eng.store.transition, goal_id, "paused")
            did = "Paused"
        elif status == "active":
            if state == "active":
                return ToolResult(ok=False, error=f"The goal from chat '{name}' is already running.")
            if state in ("paused", "tripped"):
                await asyncio.to_thread(eng.resume_goal, goal_id)
                did = "Resumed"
            else:
                # The /reopen door: a stopped, done or failed goal starts again
                # with its failure count cleared.
                await asyncio.to_thread(eng.store.reopen, goal_id)
                did = "Reopened"
        elif status in ("stopped", "abandoned"):
            if state == "stopped":
                return ToolResult(ok=False, error=f"The goal from chat '{name}' is already stopped.")
            try:
                running = str(json.loads(before.get("checkpoint_json") or "{}").get("running_session_id") or "")
            except (TypeError, ValueError, AttributeError):
                running = ""
            await eng.stop_goal(goal_id)
            did = "Stopped"
        else:
            return ToolResult(ok=False, error="status is paused, active or stopped for a goal from chat.")
    except ValueError as exc:
        # The transition guard's own sentence ("a satisfied goal cannot become paused").
        return ToolResult(ok=False, error=f"The goal from chat '{name}' could not change: {exc}.")
    reports = ""
    if isinstance(report_here, bool):
        moved = await asyncio.to_thread(set_report_target, platform.engine, "goal", goal_id, report_chat)
        if not moved.get("ok"):
            if did:
                # The state change is put back: the answer says it failed, so
                # nothing may have changed.
                await asyncio.to_thread(restore_goal_contract, platform, goal_id, before)
            return ToolResult(ok=False, error=str(moved.get("why") or "That could not be changed."))
        reports = " It reports each try in this chat." if report_chat else " It stopped reporting."
    after = await asyncio.to_thread(snap_goal_contract, platform, goal_id)
    note = (
        " Its run in progress was stopped too; Undo puts the goal back but does not start that run again."
        if running
        else ""
    )
    label = f"Goal from chat “{name}”"
    lead = f"{did} the goal from chat '{name}'." if did else f"Goal from chat '{name}':"
    return ToolResult(
        ok=True,
        output=f"{lead}{reports}{note}",
        data={
            "record_change": tool._card(
                "Goal changed", label, _describe_contract(before), _describe_contract(after), f"goal.{goal_id}"
            )
        },
    )


async def _change_contract_wake(
    tool: Any, eng: Any, goal_id: str, before: dict[str, Any], args: dict[str, Any]
) -> ToolResult:
    """Leap 08-c: change what wakes a goal from chat (``watch_page`` /
    ``wake_on``; ``wake_on: []`` with no page = nothing wakes it) and when
    it tells you (``tell``: ``less`` = Tell me less, ``on_change`` = Tell
    me when something changes). Checked first (a public page, none for Local
    only work, a start this computer hears); Undo puts both back."""
    from ..goals import wake as W
    from ..goals.tools import wakes_of

    platform = tool.platform
    name = _contract_name(before, goal_id)
    said: list[str] = []
    try:
        if args.get("watch_page") is not None or args.get("wake_on") is not None:
            wakes = wakes_of(args)
            # Review 3: this turn's own Local only counts too (a page set from
            # Local only work would be read off this computer); the goal's own
            # flag and its chat's Local only now (``W.kept_home``) are checked
            # by ``set_wake`` under its lock, for every door.
            from ..providers.egress import local_only_now

            here = local_only_now()
            problem = await asyncio.to_thread(
                lambda: W.wakes_problem(wakes, platform=platform, local_only=here or bool(before.get("local_only")))
            )
            if problem:
                return ToolResult(ok=False, error=f"The goal from chat '{name}' was not changed: {problem.rstrip('.')}.")
            record, _was = await asyncio.to_thread(eng.store.set_wake, goal_id, wakes)
            said.append(W.wake_words(record.decoded_wake()) or "Nothing wakes it now.")
        if args.get("tell") is not None:
            record, _was = await asyncio.to_thread(eng.store.set_tell, goal_id, str(args.get("tell") or ""))
            said.append(W.TELL_WORDS[W.norm_tell(record.tell)])
    except ValueError as exc:
        return ToolResult(ok=False, error=f"The goal from chat '{name}' was not changed: {exc}.")
    after = await asyncio.to_thread(snap_goal_contract, platform, goal_id)

    def _words(snap: "dict[str, Any] | None") -> str:
        if not snap:
            return ""
        try:
            wake = json.loads(snap.get("wake_json") or "{}")
        except (TypeError, ValueError):
            wake = {}
        woke = W.wake_words(wake if isinstance(wake, dict) else {}) or "Nothing wakes it."
        return f"{woke} {W.TELL_WORDS[W.norm_tell(snap.get('tell'))]}"

    return ToolResult(
        ok=True,
        output=f"Changed the goal from chat '{name}': {' '.join(said)} Undo puts it back as it was.",
        data={
            "record_change": tool._card(
                "Goal changed", f"Goal from chat “{name}”", _words(before), _words(after), f"goal.{goal_id}"
            )
        },
    )


async def _add_contract_budget(
    tool: Any, eng: Any, goal_id: str, before: dict[str, Any], raw: Any
) -> ToolResult:
    """Leap 08-a: Add budget from chat — the dollars a goal from chat may use
    in all, through ``GoalEngine.add_budget`` (more than it has used; a goal
    that paused at its budget carries on, its schedule firing again). The
    goal's other bounds are kept. Undo puts the budget (and the pause) back."""
    try:
        dollars = float(raw)
    except (TypeError, ValueError):
        dollars = 0.0
    if not dollars > 0:
        return ToolResult(
            ok=False, error="budget is the goal's budget in dollars, checked before each try, as a number above 0."
        )
    name = _contract_name(before, goal_id)
    try:
        prior = json.loads(before.get("budget_json") or "{}")
    except (TypeError, ValueError):
        prior = {}
    budget = {k: v for k, v in (prior if isinstance(prior, dict) else {}).items() if k != "unlimited"}
    budget["max_dollars"] = round(dollars, 2)
    try:
        record = await asyncio.to_thread(eng.add_budget, goal_id, budget)
    except ValueError as exc:
        return ToolResult(ok=False, error=f"The goal from chat '{name}' kept its budget: {exc}.")
    after = await asyncio.to_thread(snap_goal_contract, tool.platform, goal_id)
    resumed = str(before.get("state") or "") == "paused" and record.state == "active"
    from ..goals.models import used_words

    used = used_words(record.decoded_budget(), record.decoded_spent())
    return ToolResult(
        ok=True,
        output=(
            f"Added budget to the goal from chat '{name}': ${dollars:.2f} in all"
            + (f" ({used} used)" if used else "")
            + (". It carries on; its next try runs when it is next due." if resumed else ".")
        ),
        data={
            "record_change": tool._card(
                "Goal changed", f"Goal from chat “{name}”",
                _budget_words(before), _budget_words(after), f"goal.{goal_id}",
            )
        },
    )


def _budget_words(c: dict[str, Any] | None) -> str | None:
    """A goal from chat's state and dollar budget, for its change card."""
    if c is None:
        return None
    try:
        budget = json.loads(c.get("budget_json") or "{}")
    except (TypeError, ValueError):
        budget = {}
    dollars = budget.get("max_dollars") if isinstance(budget, dict) else None
    words = CONTRACT_STATE_WORDS.get(str(c.get("state") or ""), str(c.get("state") or ""))
    return words + (f", budget ${float(dollars):.2f}" if dollars is not None else "")


async def delete_goal_contract(tool: Any, goal_id: str) -> ToolResult:
    """``goal_delete`` on a goal from chat: ``DELETE /goals/{id}``'s door
    (the row, its schedule, its always-allows). Undo brings all three back."""
    platform = tool.platform
    eng = _goal_engine(platform)
    if eng is None:
        return ToolResult(ok=False, error="Goals from chat are not available right now.")
    before = await asyncio.to_thread(snap_goal_contract, platform, goal_id)
    if before is None:
        return ToolResult(ok=False, error=f"There is no goal {goal_id!r} — goal_list shows each goal's id.")
    revoked = await asyncio.to_thread(eng.delete_goal, goal_id)
    if revoked is None:
        return ToolResult(ok=False, error=f"There is no goal {goal_id!r} — goal_list shows each goal's id.")
    name = _contract_name(before, goal_id)
    took = f" and took back its {len(revoked)} always-allow{'s' if len(revoked) != 1 else ''}" if revoked else ""
    # Leap 08-b: its list goes with it (set aside for the Undo), and says so.
    try:
        n_list = max(0, int(before.get("list_items") or 0))
    except (TypeError, ValueError):
        n_list = 0
    listed = f" with its list ({n_list} item{'s' if n_list != 1 else ''})" if n_list else ""
    return ToolResult(
        ok=True,
        output=f"Deleted the goal from chat '{name}'{listed}{took}. Undo brings it back.",
        data={
            "record_change": tool._card(
                "Goal removed", f"Goal from chat “{name}”", _describe_contract(before), None, f"goal.{goal_id}"
            )
        },
    )


# --------------------------------------------------------------------------
# Local only for this chat (D3)
# --------------------------------------------------------------------------

LOCAL_ONLY_HELD = (
    "This chat stays Local only: it used {apps}, whose data stays on your own models, so it "
    "cannot be turned off here."
)
LOCAL_ONLY_OFF_CARD = (
    "Turn Local only off for this chat: from your next message, what you write here may go to a "
    "model off this PC and your own network."
)
_HELD_APP_WORDS = {"microsoft_365": "Microsoft 365"}
#: Owner decision 2 (after the third fix plan): a coding session's Local only
#: is its own switch, in the session's ⋯ menu (dashboard
#: ``components/harness/HarnessSession.tsx``, row ``harness-local-only``; the
#: PATCH ``/build/sessions/{id}`` writes it). Named where it really is.
LOCAL_ONLY_IN_CODE = (
    "This is a coding session: turn Local only on or off from the ⋯ menu at the top of the "
    "session in Chat › Code. Nothing changed."
)


def _chat_state(platform: Any, thread_id: str, turn_id: str) -> dict[str, Any]:
    """What is stored for this chat: ``{"saved", "local_only", "holds",
    "build"}``. A new chat's turn (no saved id) reads the chat the page linked
    the turn to, else its pending holds. Blocking; never raises."""
    from ..providers import egress

    tid = thread_id or egress.linked_thread(turn_id)
    out: dict[str, Any] = {"thread": tid, "saved": False, "local_only": False, "holds": [], "build": False}
    if tid:
        try:
            from ..core.db import session_scope
            from ..core.models import ChatThreadRecord as T, is_build_thread

            with session_scope(platform.engine) as db:
                row = db.get(T, tid)
                if row is not None:
                    out["saved"] = True
                    out["build"] = bool(is_build_thread(row))
                    # H-18 review: a setup that cannot be read (not JSON, or
                    # not an object) is Local only, as on every other door,
                    # so the tool never says "not Local only" over it and an
                    # Undo of a turn-on never writes it off.
                    out["local_only"] = egress.setup_unread(row.setup_json)
                    setup = json.loads(row.setup_json or "{}")
                    if isinstance(setup, dict):
                        out["local_only"] = egress.setup_says_local_only(row.setup_json)
                        out["holds"] = egress.clean_holds(setup.get(egress.HOLDS_KEY))
        except Exception:  # noqa: BLE001 — unread: the scope decides
            pass
    if turn_id:
        out["holds"] = sorted({*out["holds"], *egress.pending_holds_of(turn_id)})
    return out


def _held_words(holds: list[str]) -> str:
    return " and ".join(_HELD_APP_WORDS.get(h, h) for h in holds) or "an app"


def _chat_key(ctx: Any) -> str:
    tid = str(getattr(ctx, "thread_id", "") or "").strip()[:80]
    if tid:
        return tid
    turn = str(getattr(ctx, "turn_id", "") or "").strip()[:80]
    return f"turn:{turn}" if turn else ""


def _key_thread(key: str) -> str:
    """A snapshot key back to the saved chat it names ("" = not saved)."""
    from ..providers import egress

    if key.startswith("turn:"):
        return egress.linked_thread(key[len("turn:"):])
    return key


def snap_chat_local_only(platform: Any, key: str) -> dict[str, Any] | None:
    """``{"local_only": bool}`` for the chat *key* names (a saved id, or
    ``turn:<id>`` for a new chat's first turn). Blocking."""
    tid = _key_thread(key)
    if not tid:
        return None
    st = _chat_state(platform, tid, "")
    return {"local_only": bool(st["local_only"])} if st["saved"] else None


def restore_chat_local_only(platform: Any, key: str, prior: dict[str, Any] | None) -> str:
    """Undo: the chat's Local only back to what it was. A chat an app holds
    stays on. Blocking."""
    from ..providers import egress

    tid = _key_thread(key)
    if not tid:
        raise R.RecordError("this chat was never saved, so there is nothing to put back")
    want = bool((prior or {}).get("local_only"))
    now = egress.set_thread_local_only(platform.engine, tid, want)
    if now is None:
        # C5-B4 / H-18: set_thread_local_only fails closed (None) without
        # overwriting corrupt setup_json; distinguish a deleted chat from an
        # unreadable setup that already stays Local only fail-closed.
        st = _chat_state(platform, tid, "")
        if not st["saved"]:
            raise R.RecordError("this chat is gone")
        if want and st["local_only"]:
            return "undo: Local only is on for this chat again"
        if st["local_only"]:
            return "undo: this chat stays Local only (its saved setup could not be read)"
        raise R.RecordError("this chat's saved setup could not be read")
    if now and not want:
        return "undo: this chat stays Local only (an app it used keeps it on your own models)"
    return f"undo: Local only is {'on' if now else 'off'} for this chat again"


class ChatLocalOnlyTool(R._RecordTool):
    """Local only for THIS chat (D3) — see the module docstring."""

    name = LOCAL_ONLY_TOOL
    RECORD = "chat_local_only"
    description = (
        "Turn Local only on or off for THIS chat (`on`: true or false). While it is on, nothing in "
        "this chat goes to a model off this PC or the user's own network without asking first. "
        "Turning it on needs no approval; turning it off always asks the user on a card. It "
        "applies from the user's NEXT message: the reply being written now keeps the setting it "
        "started with — say so. A chat that used an app kept on the user's own models "
        "(Microsoft 365) stays Local only. For NEW chats the setting is \"Start new chats local "
        "only\" (config_set chat_new_local_only), not this tool. Never tell the user Local only is "
        "on unless this tool said it is."
    )
    input_schema = {
        "type": "object",
        "properties": {"on": {"type": "boolean"}},
        "required": ["on"],
    }
    #: How long an OFF call's card stays the one that lets it run.
    _ASKED_S = 3600.0

    def __init__(self, platform: Any) -> None:
        super().__init__(platform)
        #: OFF calls whose spend check showed the card, by call key — execute
        #: turns Local only off ONLY for one of these (the card is the rule,
        #: not a race: a chat that became Local only after a check that said
        #: "nothing to change" is never turned off uncarded).
        self._asked: dict[str, float] = {}

    @staticmethod
    def _call_key(ctx: ToolContext) -> str:
        return json.dumps(
            [
                str(getattr(ctx, "session_id", "") or ""),
                str(getattr(ctx, "turn_id", "") or ""),
                str(getattr(ctx, "thread_id", "") or ""),
            ]
        )

    def _note_asked(self, ctx: ToolContext) -> None:
        now = time.monotonic()
        for k in [k for k, exp in self._asked.items() if exp < now]:
            self._asked.pop(k, None)
        if len(self._asked) > 200:
            self._asked.pop(next(iter(self._asked)))
        self._asked[self._call_key(ctx)] = now + self._ASKED_S

    def _was_asked(self, ctx: ToolContext) -> bool:
        exp = self._asked.pop(self._call_key(ctx), None)
        return exp is not None and exp >= time.monotonic()

    async def _state(self, ctx: ToolContext) -> tuple[dict[str, Any], bool]:
        """``(stored state, effective on now)`` — on now when this turn runs
        Local only OR the saved chat says so."""
        from ..providers import egress

        st = await asyncio.to_thread(
            _chat_state,
            self.platform,
            str(getattr(ctx, "thread_id", "") or "").strip()[:80],
            str(getattr(ctx, "turn_id", "") or "").strip()[:80],
        )
        return st, bool(egress.current_scope().on or st["local_only"] or st["holds"])

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """Turning it OFF asks every time (once only, every posture, past every
        grant); turning it on — or a call that will change nothing — has no
        opinion (the tool's own allow tier). Outside a chat on the Chat page
        there is no card at all (review): "nothing to ask" (``ask=False`` —
        the verdict a call that will change nothing gets) and execute refuses
        in words, so an agent run never parks this ask where the phone could
        answer it, whatever tier the user gave the tool."""
        if _chat_page_problem(ctx, "Local only"):
            self._asked.pop(self._call_key(ctx), None)
            return SpendCheck(ask=False)
        if args.get("on") is not False:
            return None
        try:
            st, on_now = await self._state(ctx)
        except Exception:  # noqa: BLE001 — unknown: ask
            st, on_now = {"holds": [], "build": False}, True
        if st["holds"] or not on_now or st["build"]:
            self._asked.pop(self._call_key(ctx), None)  # no card: nothing may turn it off
            return None  # execute refuses in words; nothing changes
        self._note_asked(ctx)
        return SpendCheck(
            ask=True, words=LOCAL_ONLY_OFF_CARD, once_only=True, attended_only=True, reason=LOCAL_ONLY_REASON
        )

    async def capture_undo(self, args: dict[str, Any], ctx: ToolContext) -> dict[str, Any] | None:
        R._CHANGE_ID.set("")  # never a previous call's id on this card
        R._PENDING.set(None)
        key = _chat_key(ctx)
        if not key or not isinstance(args.get("on"), bool):
            return None
        try:
            _st, on_now = await self._state(ctx)
        except Exception:  # noqa: BLE001 — no snapshot, no undo row
            return None
        change_id = new_id("rec")
        R._CHANGE_ID.set(change_id)
        desc = {"record": self.RECORD, "name": key, "prior": {"local_only": on_now}, "change_id": change_id}
        return {"kind": R.RECORD_RESTORE, "pre_inline": json.dumps(desc)}

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..providers import egress

        on = args.get("on")
        if not isinstance(on, bool):
            return ToolResult(ok=False, error="Say on: true or on: false.")
        problem = _chat_page_problem(ctx, "Local only")
        if problem:
            self._asked.pop(self._call_key(ctx), None)
            return ToolResult(ok=False, error=problem + " Nothing changed.")
        thread_id = str(getattr(ctx, "thread_id", "") or "").strip()[:80]
        turn_id = str(getattr(ctx, "turn_id", "") or "").strip()[:80]
        if not thread_id and not turn_id:
            return ToolResult(ok=False, error="Local only can be changed from the chat page only.")
        st, on_now = await self._state(ctx)
        if st["build"]:
            return ToolResult(ok=False, error=LOCAL_ONLY_IN_CODE)
        if not on and st["holds"]:
            return ToolResult(ok=False, error=LOCAL_ONLY_HELD.format(apps=_held_words(st["holds"])))
        if on and on_now:
            return ToolResult(ok=False, error="This chat is already Local only.")
        if not on and not on_now:
            return ToolResult(ok=False, error="This chat is not Local only.")
        if not on and not self._was_asked(ctx):
            # Off is never uncarded: only a call whose own check showed the
            # card (and the user allowed it) gets here.
            return ToolResult(
                ok=False,
                error="Turning Local only off needs the user's OK on a card. Nothing changed; ask again.",
            )
        scope_on = bool(egress.current_scope().on)
        target = st["thread"] if st["saved"] else ""
        if not target and turn_id:
            target = egress.note_pending_local_only(turn_id, on)
        if target:
            stored = await asyncio.to_thread(egress.set_thread_local_only, self.platform.engine, target, on)
            if stored is None:
                return ToolResult(ok=False, error="Local only could not be saved for this chat. Nothing changed.")
            if stored is not on:
                return ToolResult(ok=False, error=LOCAL_ONLY_HELD.format(apps=_held_words(st["holds"])))
        if on:
            held = ""
            if not scope_on and turn_id:
                # Review (v1.435.0): "from your next message" must hold for a
                # NOTE typed while this (not local) reply runs too — a steer
                # note joins THIS reply. From now on this turn takes none: a
                # note stays in the box (the steer route answers 404) and a
                # note already queued comes back with the reply (unread), so
                # each goes with the next, Local only, message.
                from ..core.turns import TURNS

                if TURNS.hold_steers(turn_id):
                    held = (
                        " Anything you type before this reply ends stays in the box and goes with your "
                        "next message."
                    )
            output = (
                "Local only is now on for this chat. It applies from your next message: this reply was "
                "already being written when you asked, so it finishes the way it started." + held
            )
        else:
            output = (
                "Local only is now off for this chat. It applies from your next message"
                + (": this reply stays Local only until it ends." if scope_on else ".")
            )
        card = self._card(
            "Local only changed", "This chat: Local only", "on" if on_now else "off", "on" if on else "off",
            LOCAL_ONLY_CARD_KEY,
        )
        return ToolResult(ok=True, output=output, data={"local_only": on, "record_change": card})


# --------------------------------------------------------------------------
# the change history (D4)
# --------------------------------------------------------------------------

CHANGE_KINDS = ("any", "setting", "record", "file", "memory", "other")
_RECORD_WORDS = {
    "schedule": "the schedule",
    "workflow": "the saved workflow",
    "channel": "the notification destination",
    "app": "the app",
    "webhook": "the webhook",
    "sentinel": "the watcher",
    "goal": "the goal",
    "goal_contract": "the goal from chat",
    "reflex": "the rule",
    "grant": "the always-allow",
    "chat_local_only": "Local only for a chat",
}
_SCAN_ROWS = 400


def kind_of(journal_kind: str) -> str:
    k = str(journal_kind or "")
    if k in ("setting_restore", "secret_restore"):
        return "setting"
    if k == "record_restore":
        return "record"
    if k.startswith("memory"):
        return "memory"
    if k.startswith("file") or k.startswith("pdf") or k == "files_patch":
        return "file"
    return "other"


def _masked(text: Any, limit: int) -> str:
    from ..detections.redact import mask

    flat = " ".join(str(text or "").split())
    flat = mask(flat)
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _target_words(journal_kind: str, pre_inline: Any) -> str:
    """What the change was made to, by NAME only — never a value, never a
    file's bytes (the envelope's ``data`` is never read)."""
    try:
        meta = json.loads(pre_inline or "{}")
    except (TypeError, ValueError, RecursionError):  # H-6: a record nested past reading is unreadable
        meta = {}
    if not isinstance(meta, dict):
        return ""
    k = str(journal_kind or "")
    if k == "record_restore":
        record = str(meta.get("record") or "")
        name = str(meta.get("name") or "")
        if record == "chat_local_only":
            return ""  # change_row says it whole ("turned Local only on for a chat")
        if record == "asked_example":
            # Intent-first release 6: never the example's id or its words.
            return "every way you asked for things" if name == "all" else "a way you asked for something"
        words = _RECORD_WORDS.get(record, record or "a record")
        return f"{words} “{name}”" if name else words
    if k == "setting_restore":
        prior = meta.get("prior")
        keys = sorted(str(x) for x in prior) if isinstance(prior, dict) else []
        return ("settings " if len(keys) > 1 else "the setting ") + ", ".join(keys[:6]) if keys else "a setting"
    if k == "secret_restore":
        name = str(meta.get("secret") or "")
        return f"the key {name}" if name else "a key"
    if k == "skill_restore":
        # The intelligence plan, release 10: an improved skill, by its name.
        name = str(meta.get("name") or "")
        return f"the skill “{name}”" if name else "a skill"
    path = meta.get("path")
    if isinstance(path, str) and path:
        from pathlib import PurePath

        p = PurePath(path)
        return p.name if p.is_absolute() else path
    paths = meta.get("paths")
    if isinstance(paths, list) and paths:
        return f"{len(paths)} file{'s' if len(paths) != 1 else ''}"
    return ""


def _where(session_id: str) -> str:
    s = str(session_id or "")
    if s == "chat":
        return "in chat"
    if s == "settings":
        return "on a settings page"
    if s == "improvements":
        return "in Improvements"
    if s.startswith("build:"):
        return "in a coding session"
    return "in a task" if s else ""


def _ago(at: datetime | None, now: datetime) -> str:
    if at is None:
        return ""
    when = at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)
    secs = max(0, int((now - when).total_seconds()))
    if secs < 90:
        return "just now"
    if secs < 3600:
        return f"{secs // 60} min ago"
    if secs < 48 * 3600:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} days ago"


#: Review (v1.435.0): what a change made in LOCAL ONLY work says to a turn
#: that may not recall Local only chats (``egress.may_recall_local_only_
#: chats``) — what was done, never what it was done to.
LOCAL_WORK_WORDS = "in a Local only chat (its name stays out of a chat that is not Local only)"
_LOCAL_SLACK_S = 2.0


def _naive(at: Any) -> Any:
    """*at* as naive UTC (SQLite hands back naive datetimes; a caller's may be
    aware)."""
    if isinstance(at, datetime) and at.tzinfo is not None:
        return at.astimezone(timezone.utc).replace(tzinfo=None)
    return at


def local_only_rows(db: Any, engine: Any, invs: list[Any]) -> set[str]:
    """The ids of the ledger rows in *invs* made by LOCAL ONLY work (review,
    v1.435.0): a chat turn of a chat switched Local only (its ``AgentRun``
    window, or its durable turn's while it runs), a coding session whose chat
    is, an agent run started Local only (or from such a chat). Settings-page
    rows are never. When the Local only chats cannot be read, every chat /
    session row counts (fail closed). A row no window covers (a turn that
    has not saved its window yet) is not counted. Blocking."""
    from datetime import timedelta

    from sqlmodel import select

    from ..core.models import AgentRun, ChatTurnRecord
    from ..providers import egress

    rows = [i for i in invs if str(getattr(i, "session_id", "") or "") not in ("settings", "")]
    if not rows:
        return set()
    local = egress.local_only_thread_ids(engine)
    if local is None:
        return {i.id for i in rows}
    out: set[str] = set()
    local_sessions = local_only_sessions(db, engine, {i.session_id for i in rows}, local=local)
    windows: list[tuple[datetime, datetime]] = []
    chat_rows = [i for i in rows if i.session_id == "chat" and i.created_at is not None]
    if local and chat_rows:
        slack = timedelta(seconds=_LOCAL_SLACK_S)
        lo = min(_naive(i.created_at) for i in chat_rows) - slack
        hi = max(_naive(i.created_at) for i in chat_rows) + slack
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for start, end in db.exec(
            select(AgentRun.created_at, AgentRun.finished_at)
            .where(AgentRun.session_id == "chat")
            .where(AgentRun.thread_id.in_(local))  # type: ignore[union-attr]
            .where(AgentRun.created_at <= hi)
        ):
            start, end = _naive(start), _naive(end)
            if start is not None and (end is None or end >= lo):
                windows.append((start - slack, (end or now) + slack))
        for start, end, status in db.exec(
            select(ChatTurnRecord.started_at, ChatTurnRecord.updated_at, ChatTurnRecord.status)
            .where(ChatTurnRecord.thread_id.in_(local))  # type: ignore[attr-defined]
            .where(ChatTurnRecord.started_at <= hi)
        ):
            start, last = _naive(start), (now if status == "running" else _naive(end))
            if start is not None and last is not None and last >= lo:
                windows.append((start - slack, last + slack))
    for i in rows:
        sid = str(i.session_id)
        if sid.startswith("build:"):
            if sid[len("build:"):] in local:
                out.add(i.id)
        elif sid == "chat":
            at = _naive(i.created_at)
            if at is not None and any(a <= at <= b for a, b in windows):
                out.add(i.id)
        elif sid in local_sessions:
            out.add(i.id)
    return out


_UNREAD: Any = object()


def local_only_sessions(db: Any, engine: Any, session_ids: Any, *, local: Any = _UNREAD) -> set[str]:
    """Which of *session_ids* are LOCAL ONLY sources (next leaps 40-a
    review): an agent run or a schedule's run started Local only, or from a
    Local only chat (its ``Session.options_json``), a coding session
    (``build:<thread>``) whose chat is Local only. The test
    :func:`local_only_rows` uses for a row; here for a source that may have
    no rows at all ("the 1 pm run" with no change, a day's runs named when
    no run started near the time asked). "chat" and "settings" are never a
    Local only SOURCE (a chat row is judged by its own window above). When
    the Local only chats cannot be read, every run and coding session counts
    (fail closed). Blocking."""
    from sqlmodel import select

    from ..core.models import Session
    from ..providers import egress

    ids = {str(s or "") for s in (session_ids or [])} - {"", "chat", "settings"}
    if not ids:
        return set()
    if local is _UNREAD:
        local = egress.local_only_thread_ids(engine)
    if local is None:
        return set(ids)
    out = {s for s in ids if s.startswith("build:") and s[len("build:"):] in local}
    plain = sorted(s for s in ids if not s.startswith("build:"))
    if plain:
        for sid, opts in db.exec(select(Session.id, Session.options_json).where(Session.id.in_(plain))):  # type: ignore[attr-defined]
            try:
                o = json.loads(opts or "{}")
            except (TypeError, ValueError):
                o = {}
            if isinstance(o, dict) and (
                o.get("local_only") is True or str(o.get("chat_thread_id") or "") in local
            ):
                out.add(str(sid))
    return out


#: Next leaps 40-a: why a change whose before-copy is gone cannot be undone
#: (a cleanup cleared the undo history, or the day is older than it keeps).
NO_COPY_KEPT = "no copy of how it was is kept any more"


def copy_kept(journal: Any, home: Any) -> bool:
    """Next leaps 40-a: whether *journal*'s before-copy is still on this PC —
    False only for a row that refers to a blob under ``<home>/undo/`` that is
    gone. An inline copy, or a kind with no copy, is kept. BLOCKING (one
    stat); never raises (unknown = kept: the Undo itself still refuses)."""
    ref = getattr(journal, "pre_ref", None) if journal is not None else None
    if not ref or home is None:
        return True
    try:
        from pathlib import Path

        return (Path(home) / "undo" / str(ref)).is_file()
    except (OSError, TypeError, ValueError):
        return True


def change_row(
    inv: Any, journal: Any, now: datetime | None = None, *, local_work: bool = False, home: Any = None
) -> dict[str, Any]:
    """One change in plain words: ``{id, at, ago, where, kind, what, state,
    why}`` — ``state`` is ``can`` (can be undone), ``undone`` or ``cannot``.
    ``local_work`` (review): made in Local only work — ``what`` keeps its
    name for the person's card, ``what_safe`` is what a turn that may not
    recall Local only chats is told. ``target`` (next leaps 40-a) is the
    name alone ("notes.txt", "the schedule “nightly”"), "" when none;
    ``home`` (40-a): a row whose before-copy is gone from ``<home>/undo/``
    reads ``cannot`` (:data:`NO_COPY_KEPT`), never an Undo that would fail."""
    from ..agents.mission import fallback_line

    now = now or datetime.now(timezone.utc)
    jkind = getattr(journal, "kind", "") if journal is not None else ""
    target = _target_words(jkind, getattr(journal, "pre_inline", None) if journal is not None else None)
    # 40-a review: a call that failed part-way but kept its Undo (it changed
    # the file) is said as the failure it was ("tried a file save and it
    # failed: b.txt"), never as a save that worked.
    did = fallback_line(str(inv.tool or ""), bool(inv.ok))
    target = _masked(target, 120) if target else ""
    what = f"{did}: {target}" if target else did
    if target and jkind in ("setting_restore", "secret_restore") and did.startswith("used "):
        # Next leaps 40-a: the settings page's and the key card's own rows
        # read "changed the setting …", never "used update settings: …".
        what = f"changed {target}"
    if inv.tool == LOCAL_ONLY_TOOL:
        try:
            was_on = bool((json.loads(getattr(journal, "pre_inline", None) or "{}").get("prior") or {}).get("local_only"))
        except (TypeError, ValueError, AttributeError):
            was_on = None
        if was_on is not None:
            what = f"turned Local only {'off' if was_on else 'on'} for a chat"
    rev = (inv.reversibility or "").lower()
    if inv.undone_at is not None:
        state, why = "undone", "already undone"
    elif journal is None:
        state, why = "cannot", "Iron Jarvis kept no way back for it"
    elif rev == Reversibility.IRREVERSIBLE.value:
        state, why = "cannot", "it left this PC (a message sent or money spent)"
    elif not bool(getattr(journal, "reversible", False)):
        state, why = "cannot", "Iron Jarvis kept no safe way back for it"
    elif not copy_kept(journal, home):
        state, why = "cannot", NO_COPY_KEPT
    else:
        state, why = "can", ""
    at = inv.created_at
    if at is not None and at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    return {
        "id": inv.id,
        "tool": inv.tool,
        "at": at.isoformat() if at is not None else None,
        "ago": _ago(at, now),
        "where": _where(inv.session_id),
        "session_id": str(inv.session_id or ""),
        "kind": kind_of(jkind),
        "target": target,
        "what": what,
        "what_safe": f"{did} {LOCAL_WORK_WORDS}" if local_work else what,
        "local_work": bool(local_work),
        "summary": "" if local_work else _masked(inv.output, 160),
        "state": state,
        "why": why,
    }


def _for_model(row: dict[str, Any], recall_local: bool) -> dict[str, Any]:
    """*row* as a turn is told it: a Local only change's name withheld from a
    turn that may not recall Local only chats."""
    if recall_local or not row.get("local_work"):
        return row
    # Where it came from is told through ``_safe_source`` (a row a turn is
    # given carries no source of its own).
    return {**row, "what": row["what_safe"], "target": ""}


#: Next leaps 40-a: where a Local only change came from, as a turn that may
#: not recall Local only chats is told it.
LOCAL_SOURCE_WORDS = "Local only work"


def list_changes(
    engine: Any,
    *,
    hours: int = 24,
    kind: str = "any",
    limit: int = 20,
    day: Any = None,
    session_ids: Any = None,
    home: Any = None,
    scan: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """The journaled changes of the last *hours*, newest first: ``(rows,
    total in the window)``. Next leaps 40-a: ``day`` (a ``date``) reads that
    LOCAL day instead (``records_day.day_bounds``), ``session_ids`` narrows
    to those sources (a run and its helpers), ``home`` marks a row whose
    before-copy is gone as ``cannot``. A change that left this PC is not
    here: ``records_day.cannot_rows`` lists those. 40-a review: a call that
    failed but kept its Undo row is here too — v1.504.0 keeps that row only
    when the failure CHANGED the target (``undo.settle_unfinished``), and
    the run's own Revert puts it back. ``scan`` (H-34 review 2): given, it
    gets ``capped`` — the read stopped at ``_SCAN_ROWS``, so the time may
    hold more than was read. Blocking; bounded (``_SCAN_ROWS``)."""
    from datetime import timedelta

    from sqlalchemy import literal_column
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import ToolInvocation, UndoJournal

    now = datetime.now(timezone.utc)
    if day is not None:
        from .records_day import day_bounds

        since, until = day_bounds(day)
    else:
        since, until = (now - timedelta(hours=hours)).replace(tzinfo=None), None
    out: list[dict[str, Any]] = []
    total = 0
    with session_scope(engine) as db:
        stmt = (
            select(ToolInvocation, UndoJournal)
            .where(UndoJournal.action_id == ToolInvocation.id)
            .where(ToolInvocation.undo_of == None)  # noqa: E711
            .where(ToolInvocation.created_at >= since)
        )
        if until is not None:
            stmt = stmt.where(ToolInvocation.created_at < until)
        if session_ids is not None:
            stmt = stmt.where(ToolInvocation.session_id.in_(sorted(set(session_ids))))  # type: ignore[attr-defined]
        rows = db.exec(
            stmt.order_by(
                ToolInvocation.created_at.desc(),  # type: ignore[attr-defined]
                literal_column("toolinvocation.rowid").desc(),
            ).limit(_SCAN_ROWS)
        ).all()
        if scan is not None:
            scan["capped"] = len(rows) >= _SCAN_ROWS
        picked = [
            (inv, j)
            for inv, j in rows
            if (kind == "any" or kind_of(j.kind) == kind)
            and (inv.reversibility or "").lower() != Reversibility.IRREVERSIBLE.value
        ]
        total = len(picked)
        picked = picked[:limit]
        local = local_only_rows(db, engine, [inv for inv, _j in picked])
        out = [change_row(inv, j, now, local_work=inv.id in local, home=home) for inv, j in picked]
    return out, total


def find_change(engine: Any, action_id: str = "", kind: str = "any", *, home: Any = None,
                told: Any = None, passed: "list[int] | None" = None) -> dict[str, Any] | None:
    """The change ``change_undo`` reverses. With an id: that ledger row
    whatever its state (None when there is no such action, or it is itself
    an undo). Without: the NEWEST change that can still be undone, of *kind*
    (next leaps 40-a: with ``home``, one whose before-copy is gone is passed
    over, as it cannot be undone). H-38 part A: ``told`` (a row -> bool, the
    turn's client wall) passes over, without an id, a change the wall
    refuses, and counts it in ``passed[0]``. Blocking."""
    from sqlalchemy import literal_column
    from sqlmodel import select

    from ..core.db import session_scope
    from ..core.models import ToolInvocation, UndoJournal

    with session_scope(engine) as db:
        if action_id:
            inv = db.get(ToolInvocation, action_id)
            if inv is None or inv.undo_of is not None:
                return None
            return change_row(
                inv, db.get(UndoJournal, action_id), local_work=inv.id in local_only_rows(db, engine, [inv]),
                home=home,
            )
        rows = db.exec(
            select(ToolInvocation, UndoJournal)
            .where(UndoJournal.action_id == ToolInvocation.id)
            .where(ToolInvocation.ok == True)  # noqa: E712
            .where(ToolInvocation.undo_of == None)  # noqa: E711
            .where(ToolInvocation.undone_at == None)  # noqa: E711
            .where(UndoJournal.reversible == True)  # noqa: E712
            .order_by(
                ToolInvocation.created_at.desc(),  # type: ignore[attr-defined]
                literal_column("toolinvocation.rowid").desc(),
            )
            .limit(_SCAN_ROWS)
        ).all()
        for inv, j in rows:
            if (inv.reversibility or "").lower() == Reversibility.IRREVERSIBLE.value:
                continue
            if kind != "any" and kind_of(j.kind) != kind:
                continue
            if not copy_kept(j, home):
                continue
            row = change_row(inv, j, local_work=inv.id in local_only_rows(db, engine, [inv]), home=home)
            if told is not None and not told(row):
                if passed is not None:
                    passed[0] = passed[0] + 1
                continue
            return row
    return None


#: H-38 part A: what ``change_undo``'s target is when the turn's client wall
#: refuses the change it names (or every change "the last change" could be).
WALLED = "walled"


def find_change_told(engine: Any, action_id: str = "", kind: str = "any", *, home: Any = None,
                     wall: Any = None) -> dict[str, Any] | None:
    """:func:`find_change` THROUGH the turn's client wall (``wall``: a
    ``records_day_wall.DayWall``; none, or the owner's own screen: as
    :func:`find_change`). A change named by its id that the wall refuses, or
    no change left when "the last change" passed over refused ones, is
    ``{"state": WALLED, "id": "", "held": n, "held_words": <the count,
    naming nobody>}``. Blocking; never raises past :func:`find_change`."""
    from . import records_day as RD

    if wall is None or getattr(wall, "open", False):
        return find_change(engine, action_id, kind, home=home)

    def held(n: int) -> dict[str, Any]:
        return {"state": WALLED, "id": "", "held": n, "held_words": wall.left(n, "change")}

    if action_id:
        row = find_change(engine, action_id, kind, home=home)
        if row is None:
            return None
        kept, n = RD.changes_told(engine, wall, [row])
        return kept[0] if kept else held(n)
    passed = [0]
    row = find_change(engine, "", kind, home=home, told=lambda r: bool(RD.changes_told(engine, wall, [r])[0]),
                      passed=passed)
    if row is None and passed[0]:
        return held(passed[0])
    return row


def _kind_arg(args: dict[str, Any]) -> str:
    k = str(args.get("kind") or "any").strip().lower()
    return k if k in CHANGE_KINDS else "any"


#: Next leaps 40-a: what the history says of what has no Undo. They are
#: listed now (``records_day.cannot_rows``), so the note says where.
CANNOT_NOTE = "Commands Iron Jarvis ran and messages it sent have no Undo: they are listed under Can't be undone."
#: 40-a review: true of every row under it (a command, a message, and what
#: Iron Jarvis keeps no way back for); each row says its own reason.
CANNOT_HEAD = "Can't be undone (each says why):"
NONE_CANNOT_NOTE = "Commands Iron Jarvis ran and messages it sent have no Undo; there were none in this time."
#: 40-a review: narrowed to one kind, the list leaves out what cannot be
#: undone, so it says how many there are instead of "there were none".
KIND_CANNOT_NOTE = (
    "This list holds {kind} changes only. {n} action{s} {span} can't be undone (commands run, "
    "messages sent); list without a kind to see them."
)
_STATE_WORDS = {"can": "can be undone", "undone": "already undone", "cannot": "cannot be undone"}
#: H-34 review 2: a walled answer with nothing it may tell, when the time
#: held more than one list reads (the wall could not look at the rest).
WALLED_MORE = (
    "None of the {noun}s {span} that were read can be listed here, and there were more than one list "
    "reads: list one kind (kind) or one run (run) to reach the rest."
)


def _cannot_note(kind: str, cannot: list[dict[str, Any]], listed: dict[str, Any], span: str) -> str:
    """The line on what cannot be undone, true of this list: when it is
    narrowed to a kind (which leaves those out) it counts them; when part
    of the time is older than the history keeps (``listed["cleared"]``) it
    never says there were none (40-a review). H-34 review: when the turn's
    client wall kept some of them back (``listed["cannot_held"]``), never
    "there were none" either, and the count is of what the turn may be told
    (``cannot_count`` is walled); past the rows read (``cannot_more``) the
    wall could not look, so it says "At least"."""
    cleared = bool(listed.get("cleared"))
    held = bool(listed.get("cannot_held"))
    if kind == "any":
        if cannot:
            return CANNOT_NOTE
        return "" if cleared or held else NONE_CANNOT_NOTE
    n = int(listed.get("cannot_count") or 0)
    if n:
        more = bool(listed.get("cannot_more"))
        walled = bool(listed.get("walled"))
        many = (f"At least {n}" if walled else f"More than {n}") if more else str(n)
        return KIND_CANNOT_NOTE.format(
            kind=kind, n=many, s="" if n == 1 and (walled or not more) else "s", span=span,
        )
    if cleared or held:
        return f"This list holds {kind} changes only."
    return f"This list holds {kind} changes only. {NONE_CANNOT_NOTE}"


def _group_head(source: dict[str, Any] | None) -> str:
    from .records_day import source_words

    src = source or {}
    if src.get("kind") == "chat":
        return "In chat:"
    if src.get("kind") == "settings":
        return "On a settings page:"
    words = source_words(src) or str(src.get("name") or "") or "Elsewhere"
    return f"From {words}:"


def _safe_source(source: dict[str, Any] | None, rows: list[dict[str, Any]], recall_local: bool) -> dict[str, Any]:
    """*source* as a turn is told it: named no more than its changes are.
    40-a review: decided by the source itself too (``sources_for`` marks a
    Local only run or coding session ``local_only``), so a Local only run
    with no change of its own is not named either."""
    src = dict(source or {})
    if recall_local or not (src.get("local_only") or any(r.get("local_work") for r in rows)):
        return src
    return {**src, "kind": "other", "name": LOCAL_SOURCE_WORDS, "started": None}


class ChangesListTool(Tool):
    """What Iron Jarvis changed recently — read-only (D4); one day, or one
    run, with what cannot be undone (next leaps 40-a)."""

    name = "changes_list"
    description = (
        "List what Iron Jarvis changed — settings, keys (by name), records (schedules, "
        "workflows, goals, rules…), files and memory notes — newest first, each with its id, when, "
        "where it came from (chat, a settings page, a run, a schedule, a coding session) and whether "
        "it can still be undone, and what cannot be undone (messages sent, commands run). "
        "`hours` (default 24) is how far back; `date` (YYYY-MM-DD, today, yesterday) lists that whole "
        "day instead, grouped by where each change came from; `run` lists what one run changed (its "
        "id, or the time it started: \"the 3 pm run\", on `date`, default today); `kind` narrows it "
        "(setting, record, file, memory). `story`: true lists the whole day (`date`, default today) "
        "in time order instead: what was asked in chat, what ran and how it ended, what each "
        "schedule and workflow did, the reports that came in, and the changes between — the answer "
        "to \"what did you do today?\". Names and plain words only, never a value or a file's "
        "contents. To undo one, call change_undo with its id; several, with action_ids; everything "
        "one run changed, with run."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "hours": {"type": "integer", "minimum": 1, "maximum": 720},
            "date": {"type": "string"},
            "run": {"type": "string"},
            "kind": {"type": "string", "enum": list(CHANGE_KINDS)},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            "story": {"type": "boolean"},
        },
    }
    reversibility = Reversibility.READONLY

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import records_day as RD

        try:
            hours = max(1, min(int(args.get("hours") or 24), 720))
            limit = max(1, min(int(args.get("limit") or 20), 50))
        except (TypeError, ValueError):
            return ToolResult(ok=False, error="hours and limit are whole numbers.")
        kind = _kind_arg(args)
        day = None
        if str(args.get("date") or "").strip():
            day = RD.parse_day(args.get("date"))
            if day is None:
                return ToolResult(ok=False, error=f"date is {RD.DAY_RULE}.")
        from ..providers import egress
        from ..providers.failure_words import answers_the_phone
        from ..workmap.clients import wall as _wall
        from . import records_day_wall as DW

        # H-34: THE TURN's client wall (both chat lanes and the agent
        # runtime set it from the owner's own words), read here, in the
        # turn's own context; on the phone and for another app's task no
        # Local only name is told either (13-a's rule).
        turn = _wall.current()
        phone = answers_the_phone()
        recall_local = egress.may_recall_local_only_chats() and not phone and not turn.outside
        engine = self.platform.engine
        if args.get("story") is True or str(args.get("story") or "").strip().lower() in ("true", "1", "yes"):
            return await self._story(args, day, recall_local, turn, phone)
        source = None
        session_ids = None
        runs_held = 0
        runs_held_words = ""
        run_ref = str(args.get("run") or "").strip()
        if run_ref:
            def _resolve() -> tuple[Any, Any, str, int, str]:
                # H-34: the run is chosen THROUGH the turn's wall
                # (``resolve_run_told``): one named by its id that the wall
                # refuses is counted, never named; one named by its time is
                # the nearest the wall lets through (H-34 review 3), and the
                # nearer runs it refused are counted.
                walled = DW.DayWall.of(engine, turn, phone=phone)
                src, ids, why, n = RD.resolve_run_told(engine, run_ref, day, recall_local=recall_local,
                                                       wall=walled)
                return src, ids, why, n, walled.left(n, "run")

            source, session_ids, problem, runs_held, runs_held_words = await asyncio.to_thread(_resolve)
            if problem:
                return ToolResult(ok=False, error=problem)
            if runs_held and not session_ids:
                return ToolResult(ok=True, output=runs_held_words,
                                  data={"changes": [], "count": 0, "cannot": [], "left_out": runs_held})
        cfg = self.platform.config

        def _read() -> tuple[dict[str, Any], int, str]:
            # H-34: every change and every row of what cannot be undone
            # passes the turn's wall, as work_history's rows do (13-a): what
            # it refuses is left out and counted, naming nobody. H-34 review
            # 2: walled, EVERY change read for the time (``_SCAN_ROWS``) is
            # walled BEFORE the list is cut to ``limit``: cut first, another
            # client's later changes filled the list and this client's own
            # were said to be none.
            walled = DW.DayWall.of(engine, turn, phone=phone)
            got = RD.listing(
                engine, hours=hours, kind=kind, limit=limit if walled.open else _SCAN_ROWS, day=day,
                session_ids=session_ids, home=cfg.home, everything=bool(run_ref),
                keep_days=getattr(cfg, "event_retention_days", 0), started=(source or {}).get("started"),
            )
            if walled.open:
                return got, 0, ""
            rows_all = list(got["rows"])
            cannot_all = list(got.get("cannot_all") or got["cannot"])
            verdicts = walled.told(DW.change_places(engine, rows_all + cannot_all, got["sources"]))
            kept = [r for r, ok in zip(rows_all, verdicts[:len(rows_all)]) if ok]
            kept_cannot = [c for c, ok in zip(cannot_all, verdicts[len(rows_all):]) if ok]
            held_cannot = len(cannot_all) - len(kept_cannot)
            # H-34 review: narrowed to a kind, what cannot be undone is not
            # listed, so only its count (of what this turn may be told) is said.
            n = (len(rows_all) - len(kept)) + (held_cannot if kind == "any" else 0)
            more = bool(got.get("cannot_more") or len(kept_cannot) > 20 or len(kept) > limit
                        or got.get("scan_capped"))
            got = {**got, "rows": kept[:limit], "cannot": kept_cannot[:20], "cannot_all": kept_cannot,
                   "cannot_count": sum(int(c.get("count") or 1) for c in kept_cannot),
                   "cannot_held": held_cannot, "walled": True, "total": len(kept), "more": more}
            return got, n, walled.left(n)

        listed, left_n, left_words = await asyncio.to_thread(_read)
        rows = [_for_model(r, recall_local) for r in listed["rows"]]
        cannot = [_for_model(r, recall_local) for r in listed["cannot"]] if kind == "any" else []
        total = listed["total"]
        if run_ref:
            src_safe = _safe_source(source, listed["rows"] + listed["cannot"], recall_local)
            span = RD.source_words(src_safe) or "that run"
        elif day is not None:
            span = f"on {RD.day_words(day)}"
        else:
            span = f"in the last {hours} hour{'s' if hours != 1 else ''}"
        noun = "change" if kind == "any" else f"{kind} change"
        note = _cannot_note(kind, cannot, listed, f"from {span}" if run_ref else span)
        # 40-a review: part or all of this time is older than the history
        # keeps, so its changes are GONE (the cleanup removed them), never
        # "none": said in so many words.
        cleared = listed.get("cleared")
        gone = str(cleared["words"]) if cleared else ""
        data = {
            "changes": rows, "count": len(rows), "total": total, "hours": hours,
            # H-34 review 3: the runs nearer the time than the one told,
            # which the wall refused, are counted with what it left out.
            "cannot": cannot, "more": listed["more"], "cleared": cleared, "left_out": left_n + runs_held,
            **({"date": day.isoformat()} if day is not None else {}),
            **({"source": _safe_source(source, listed["rows"] + listed["cannot"], recall_local)} if run_ref else {}),
        }
        if not rows and not cannot:
            if left_words and listed["more"]:
                # H-34 review 2: past the rows read the wall could not look,
                # so never "none can be listed": more is said, and how to reach it.
                head = WALLED_MORE.format(noun=noun, span=f"from {span}" if run_ref else span)
            elif left_words:
                # H-34: what this turn may not be told is never "no changes".
                head = f"No {noun}s {'from ' if run_ref else ''}{span} can be listed here."
            elif gone:
                head = f"No {noun}s are listed {'from ' if run_ref else ''}{span}."
            else:
                head = f"No {noun}s {'from ' if run_ref else ''}{span}."
            return ToolResult(ok=True, output=" ".join(
                b for b in (head, runs_held_words, left_words, gone, note) if b), data=data)
        # H-34 review 2: past the rows one list reads, the total is a floor.
        of = f"at least {total}" if listed.get("scan_capped") else str(total)
        lines = [
            f"{noun.capitalize()}s {'from ' if run_ref else ''}{span}, newest first ({len(rows)} of {of}):"
        ]
        if day is None and not run_ref:
            for r in rows:
                head = " · ".join(b for b in (r["id"], r["ago"], r["where"]) if b)
                why = f" ({r['why']})" if r["state"] == "cannot" and r["why"] else ""
                lines.append(f"- {head} — {r['what']} — {_STATE_WORDS[r['state']]}{why}")
        else:
            groups: dict[tuple[str, bool], list[dict[str, Any]]] = {}
            for r in rows:
                # 40-a review: every chat reply is one source ("chat") until
                # 40-b stamps the turn, so a Local only chat's changes are a
                # group of their own; only they read "Local only work".
                own = r["session_id"] == "chat" and not recall_local and bool(r.get("local_work"))
                groups.setdefault((r["session_id"], own), []).append(r)
            for (sid, _own), members in groups.items():
                if not run_ref:
                    src = _safe_source(listed["sources"].get(sid), members, recall_local)
                    lines.append(_group_head(src))
                for r in members:
                    head = " · ".join(b for b in (r["id"], r.get("clock") or r["ago"]) if b)
                    why = f" ({r['why']})" if r["state"] == "cannot" and r["why"] else ""
                    lines.append(f"- {head} — {r['what']} — {_STATE_WORDS[r['state']]}{why}")
        if cannot:
            lines.append(CANNOT_HEAD)
            for c in cannot:
                src = _safe_source(listed["sources"].get(c["session_id"]), [c], recall_local)
                where = "" if run_ref else RD.source_words(src)
                head = " · ".join(b for b in (c.get("clock") or "", where) if b)
                lines.append(f"- {head} — {c['what']} ({c['why']})")
        if runs_held_words:
            lines.append(runs_held_words)
        if left_words:
            lines.append(left_words)
        if gone:
            lines.append(gone)
        if note:
            lines.append(note)
        lines.append(
            "To undo one, call change_undo with its id; several, with action_ids (at most "
            f"{RD.CHAT_IDS_MAX}); everything one run changed, with run."
        )
        return ToolResult(ok=True, output="\n".join(lines), data=data)

    async def _story(self, args: dict[str, Any], day: Any, recall_local: bool, turn: Any = None,
                     phone: bool = False) -> ToolResult:
        """Next leaps 40-c: the whole day in time order (``records_story``),
        the same list the Activity page's "Your day" shows in order, told as
        names only (a Local only chat's or run's name withheld unless this
        turn may recall Local only work). A whole day only: one run or one
        kind is refused in words, never quietly widened. H-34: every entry
        passes the TURN's client wall (``records_day_wall``): what it
        refuses is left out and counted, naming nobody; the page keeps
        every name."""
        from . import records_day as RD
        from . import records_day_wall as DW
        from . import records_story as RS

        for key, what in (("run", "run"), ("kind", "kind")):
            value = str(args.get(key) or "").strip().lower()
            if value and value != "any":
                return ToolResult(ok=False, error=RS.WHOLE_DAY.format(what=what))
        day = day or RD.today_local()
        cfg = self.platform.config
        engine = self.platform.engine

        def _read() -> tuple[dict[str, Any], int, str]:
            walled = DW.DayWall.of(engine, turn, phone=phone)
            keep = getattr(cfg, "event_retention_days", 0)
            if walled.open:
                return RS.day_story(engine, day, home=cfg.home, keep_days=keep), 0, ""
            # H-34 review 2: the wall reads every entry the day gave BEFORE
            # the newest STORY_MAX are kept (``day_story``'s ``pick``).
            got = RS.day_story(engine, day, home=cfg.home, keep_days=keep,
                               pick=lambda story: DW.walled_story(engine, walled, story))
            n = int(got.get("story_held") or 0)
            return got, n, walled.left(n)

        listed, left_n, left_words = await asyncio.to_thread(_read)
        output, told = RS.told_story(listed, day, recall_local, left_out=left_words)
        data = {"story": told, "count": len(told), "date": day.isoformat(),
                "more": bool(listed.get("story_more")) or len(told) < len(listed.get("story") or []),
                "unread": bool(listed.get("story_unread")), "cleared": listed.get("cleared"),
                "left_out": left_n}
        return ToolResult(ok=True, output=output, data=data)


class ChangeUndoTool(Tool):
    """Undo one change Iron Jarvis made (D4), or many at once (next leaps
    40-a): ALWAYS a card naming each, then THE code ``POST /undo/{id}`` runs
    (``routes.undo.perform_undo``; many go newest first through
    ``routes.undo.undo_many``, the run revert's order) — the Undo the
    receipts, the Settings ledger and ``config_undo`` share."""

    name = "change_undo"
    description = (
        "Undo ONE change Iron Jarvis made — a file edit, a setting, a key, a schedule, workflow, "
        "goal, rule or other record — through the same Undo as the receipts. `action_id` names "
        "it (changes_list shows ids); with none it undoes the NEWEST change that can still be "
        "undone, of `kind` if given (file, setting, record, memory). Or SEVERAL at once: "
        "`action_ids` (at most 50 ids from changes_list), or `run`: everything one run changed, "
        "named by its id or by the time it started (\"the 3 pm run\", on `date`, default today). "
        "The user always approves on ONE card that names every change; what cannot be undone is "
        "said first. Commands, sent messages and money spent cannot be undone. Tell the user what "
        "was put back and what was not, with why."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action_id": {"type": "string"},
            "action_ids": {"type": "array", "items": {"type": "string"}},
            "run": {"type": "string"},
            "date": {"type": "string"},
            "kind": {"type": "string", "enum": list(CHANGE_KINDS)},
        },
    }
    reversibility = Reversibility.IRREVERSIBLE
    #: How long the change a card named stays the one this call undoes.
    _HOLD_S = 600.0

    def __init__(self, platform: Any) -> None:
        self.platform = platform
        #: Per call key, the targets the cards named, oldest first (review:
        #: two undo calls in one round each get their own card, both naming
        #: the newest change; a single slot let the second card's Allow undo
        #: a DIFFERENT, older change than the one it named). A DENIED card's
        #: target stays here unread — :meth:`_pick_held` takes the NEWEST, so
        #: it is never lent to a later card.
        self._held: dict[str, list[tuple[float, dict[str, Any] | None]]] = {}

    @staticmethod
    def _many(args: dict[str, Any]) -> bool:
        """Next leaps 40-a: several at once (``action_ids`` or ``run``)."""
        return args.get("action_ids") not in (None, []) or bool(str(args.get("run") or "").strip())

    @staticmethod
    def _key(args: dict[str, Any], ctx: ToolContext) -> str:
        key = [
            str(getattr(ctx, "session_id", "") or ""),
            str(getattr(ctx, "turn_id", "") or ""),
            str(args.get("action_id") or "").strip(),
            _kind_arg(args),
        ]
        if ChangeUndoTool._many(args):
            ids = args.get("action_ids")
            key += [
                sorted(str(x) for x in ids) if isinstance(ids, list) else str(ids),
                " ".join(str(args.get("run") or "").split()),
                str(args.get("date") or "").strip(),
            ]
        return json.dumps(key)

    async def _target(self, args: dict[str, Any]) -> dict[str, Any] | None:
        from ..providers.failure_words import answers_the_phone
        from ..workmap.clients import wall as _wall
        from . import records_day_wall as DW

        # H-38 part A: one change (by its id, or "the last change") passes
        # THE TURN's client wall too, read here in the turn's own context
        # (as ``_many_targets`` reads it); the wall is built off the loop.
        turn = _wall.current()
        phone = answers_the_phone()
        engine = self.platform.engine

        def _read() -> dict[str, Any] | None:
            return find_change_told(
                engine, str(args.get("action_id") or "").strip(), _kind_arg(args),
                home=self.platform.config.home, wall=DW.DayWall.of(engine, turn, phone=phone),
            )

        return await asyncio.to_thread(_read)

    @staticmethod
    def _many_problem(args: dict[str, Any]) -> str:
        """What is wrong with a many-at-once call's arguments ("" = none)."""
        from . import records_day as RD

        ids = args.get("action_ids")
        run = str(args.get("run") or "").strip()
        if ids not in (None, []) and (not isinstance(ids, list) or not all(isinstance(x, str) and x.strip() for x in ids)):
            return "action_ids is a list of change ids (changes_list shows them)."
        if isinstance(ids, list) and len(ids) > RD.CHAT_IDS_MAX:
            return (
                f"At most {RD.CHAT_IDS_MAX} changes can be undone at once by id; this asked for {len(ids)}. "
                "Ask for them in parts, or undo them on Activity › Your day."
            )
        if ids not in (None, []) and run:
            return "Give action_ids or run, not both."
        if str(args.get("date") or "").strip() and RD.parse_day(args.get("date")) is None:
            return f"date is {RD.DAY_RULE}."
        return ""

    async def _many_targets(self, args: dict[str, Any]) -> dict[str, Any]:
        from ..providers import egress as _egress
        from ..providers.failure_words import answers_the_phone
        from ..workmap.clients import wall as _wall
        from . import records_day as RD
        from . import records_day_wall as DW

        # H-35 (part C): THE TURN's client wall, read here in the turn's own
        # context (as ``changes_list`` reads it), so "the 2 pm run" is the
        # run that listing named: the nearest this turn may be told, never
        # another client's. The wall itself is built off the loop.
        turn = _wall.current()
        phone = answers_the_phone()
        recall_local = _egress.may_recall_local_only_chats() and not phone and not turn.outside
        engine = self.platform.engine
        ids = args.get("action_ids") if isinstance(args.get("action_ids"), list) else None

        def _read() -> dict[str, Any]:
            return RD.many_targets(
                engine, home=self.platform.config.home,
                action_ids=ids, run=str(args.get("run") or "").strip(), day=RD.parse_day(args.get("date")),
                recall_local=recall_local, wall=DW.DayWall.of(engine, turn, phone=phone),
            )

        return await asyncio.to_thread(_read)

    def _hold(self, key: str, target: dict[str, Any] | None) -> None:
        now = time.monotonic()
        for k in list(self._held):
            kept = [(exp, t) for exp, t in self._held[k] if exp >= now]
            if kept:
                self._held[k] = kept
            else:
                self._held.pop(k, None)
        if len(self._held) > 200:
            self._held.pop(next(iter(self._held)))
        slots = self._held.setdefault(key, [])
        slots.append((now + self._HOLD_S, target))
        del slots[:-20]

    def _pick_held(self, key: str) -> tuple[bool, dict[str, Any] | None]:
        """``(found, target)`` — the change the card being answered named:
        the NEWEST held target of these arguments. A round's spend checks all
        run just before its cards (so one round's entries of one key all name
        the same change), and each later round's come after the earlier
        round's answers — so the newest entry is the card being answered.
        Never an older card's (a denied card's target is never undone by a
        later card's Allow; the target is re-read by its own id after)."""
        now = time.monotonic()
        slots = [(exp, t) for exp, t in (self._held.get(key) or []) if exp >= now]
        if not slots:
            self._held.pop(key, None)
            return False, None
        _exp, target = slots.pop()
        if slots:
            self._held[key] = slots
        else:
            self._held.pop(key, None)
        return True, target

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """A card EVERY time, naming the change (once only: a wider answer
        never covers the next undo). A call that will undo nothing (no such
        change, or one that cannot be undone) has no card: it is refused.
        Outside a chat on the Chat page there is no card either (review):
        execute refuses in words, so an agent run never parks an undo where
        the phone could answer it. Next leaps 40-a: MANY at once is ONE card
        that names every change (D-40.1), what cannot be undone first."""
        if _chat_page_problem(ctx, "An undo"):
            return SpendCheck(ask=False)  # no card: execute refuses in words
        if self._many(args):
            return await self._many_check(args, ctx)
        try:
            target = await self._target(args)
        except Exception:  # noqa: BLE001 — unknown: no card, execute reads again and refuses honestly
            return None
        self._hold(self._key(args, ctx), target)
        if target is None or target["state"] != "can":
            return SpendCheck(ask=False)
        when = ", ".join(b for b in (target["ago"], target["where"]) if b)
        words = f"Undo this change: {target['what']}" + (f" ({when})" if when else "") + "."
        return SpendCheck(ask=True, words=words[:400], once_only=True, attended_only=True, reason=UNDO_REASON)

    async def _many_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck:
        from . import records_day as RD

        key = self._key(args, ctx)
        problem = self._many_problem(args)
        if problem:
            self._hold(key, {"many": True, "asked": False, "problem": problem})
            return SpendCheck(ask=False)
        try:
            targets = await self._many_targets(args)
        except Exception:  # noqa: BLE001 — unknown: no card; execute refuses in words
            log.warning("change_undo: the changes to undo could not be read", exc_info=True)
            self._hold(key, {"many": True, "asked": False, "problem": "The changes could not be read just now."})
            return SpendCheck(ask=False)
        asked = not targets.get("problem") and bool(targets.get("can"))
        words = ""
        if asked:
            words = RD.card_words(
                targets["can"], targets["cannot"], source=targets.get("source"),
                undone=int(targets.get("undone") or 0), other=targets.get("other"),
            )
            # 40-a review: the card is never cut. One that cannot name every
            # change it would undo is not shown at all (D-40.1); the call is
            # refused in words and nothing is undone.
            if len(words) > RD.CARD_CHARS:
                asked = False
                targets = {**targets, "problem": RD.too_many_to_name(len(targets["can"]))}
        self._hold(key, {"many": True, "asked": asked, **targets})
        if not asked:
            return SpendCheck(ask=False)
        return SpendCheck(ask=True, words=words, once_only=True, attended_only=True, reason=UNDO_REASON)

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from fastapi import HTTPException

        from ..daemon.routes.undo import perform_undo

        problem = _chat_page_problem(ctx, "An undo")
        if problem:
            return ToolResult(ok=False, error=problem + " Nothing was undone.")
        if self._many(args):
            return await self._execute_many(args, ctx)
        d = R._d(self.platform)
        if d is None:
            return ToolResult(ok=False, error="Undo from chat needs the running app.")
        key = self._key(args, ctx)
        found, target = self._pick_held(key)
        if not found:
            target = await self._target(args)
        elif target is not None and target.get("state") != WALLED:
            # Exactly the change the card named, as it stands NOW (undone on
            # a page while the card waited → refused in words below).
            now_row = await asyncio.to_thread(
                find_change, self.platform.engine, target["id"], home=self.platform.config.home
            )
            target = now_row if now_row is not None else target
        aid = str(args.get("action_id") or "").strip()
        if target is None:
            return ToolResult(
                ok=False,
                error=(
                    f"There is no change {aid!r} to undo (changes_list shows the ids)."
                    if aid
                    else "There is no recent change that can still be undone."
                ),
            )
        if target.get("state") == WALLED:
            # H-38 part A: the count alone, naming nobody.
            return ToolResult(ok=False, error=f"{target.get('held_words')} Nothing was undone.")
        from ..providers import egress as _egress

        said = _for_model(target, _egress.may_recall_local_only_chats())["what"]
        if target["state"] == "undone":
            return ToolResult(ok=False, error=f"That change was already undone: {said}.")
        if target["state"] == "cannot":
            return ToolResult(
                ok=False, error=f"That change cannot be undone ({target['why']}): {said}."
            )
        try:
            out = await perform_undo(d, target["id"])
        except HTTPException as exc:
            return ToolResult(ok=False, error=f"It could not be undone: {exc.detail}")
        return ToolResult(
            ok=True,
            # Next leaps 40-b review 5: nothing was written when it already was.
            output=(f"Already as it was before, so nothing needed writing: {said}." if out.get("already")
                    else f"Undone: {said}."),
            data={
                "undone": target["id"],
                "tool": target["tool"],
                "what": said,
                "undo_invocation_id": out.get("undo_invocation_id"),
            },
        )

    async def _execute_many(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        """Next leaps 40-a: exactly the changes the ONE card named, newest
        first, through the one Undo (``routes.undo.undo_many``). With no card
        held for these arguments nothing is undone (fail closed)."""
        from ..daemon.routes.undo import undo_many
        from ..providers import egress as _egress
        from . import records_day as RD

        problem = self._many_problem(args)
        if problem:
            return ToolResult(ok=False, error=problem + " Nothing was undone.")
        d = R._d(self.platform)
        if d is None:
            return ToolResult(ok=False, error="Undo from chat needs the running app.")
        found, held = self._pick_held(self._key(args, ctx))
        if not found or not isinstance(held, dict) or not held.get("many"):
            return ToolResult(ok=False, error="Nothing was undone: no card named these changes. Ask again.")
        recall_local = _egress.may_recall_local_only_chats()
        # 40-a review: the card's "Not undone" rows (a before-copy gone, no
        # such change) and how many were already undone are answered in the
        # result too, so every change the card named is accounted for.
        others = [{**r, "reason": r.get("why") or "it could not be undone"} for r in held.get("other") or []]
        undone_before = int(held.get("undone") or 0)
        already = (
            f" {undone_before} {'was' if undone_before == 1 else 'were'} already undone." if undone_before else ""
        )
        if not held.get("asked"):
            why = str(held.get("problem") or "")
            if not why:
                gone = held.get("cannot") or []
                why = "Nothing there can still be undone" + (
                    ": " + "; ".join(f"{_for_model(c, recall_local)['what']} ({c.get('why')})" for c in gone[:10])
                    if gone else "."
                )
                why = why if why.endswith(".") else why + "."
                tails = RD.not_put_back_words(others, safe=not recall_local)
                why += (f" {tails}" if tails else "") + already
            if held.get("held_words") and str(held["held_words"]) not in why:
                why += f" {held['held_words']}"
            return ToolResult(ok=False, error=why)
        can = list(held.get("can") or [])
        by_id = {r["id"]: r for r in can}
        out = await undo_many(d, [r["id"] for r in can], pressed=False)
        reverted = [{**by_id.get(x["id"], {}), **x} for x in out["reverted"]]
        skipped = [{**by_id.get(x["id"], {}), **x} for x in out["skipped"]]
        words = RD.put_back_words(reverted, skipped + others, safe=not recall_local) + already
        if held.get("held_words"):
            # H-38 part A: what the client wall kept off the card, counted.
            words += f" {held['held_words']}"
        gone = held.get("cannot") or []
        if gone:
            words += " Left as they are (they can't be undone): " + "; ".join(
                _for_model(c, recall_local)["what"] for c in gone[:20]
            ) + "."
        data = {
            "undone": [x["id"] for x in reverted],
            "skipped": [
                {"id": x["id"], "what": _for_model(x, recall_local).get("target") or _for_model(x, recall_local).get("what"),
                 "reason": x.get("reason")}
                for x in skipped + others
            ],
            "already_undone": undone_before,
            "put_back": len(reverted),
        }
        if not reverted:
            return ToolResult(ok=False, error=words, data=data)
        return ToolResult(ok=True, output=words, data=data)


def history_tools(platform: Any) -> list[Tool]:
    """This module's tools, for ``records.record_tools``."""
    return [ChatLocalOnlyTool(platform), ChangesListTool(platform), ChangeUndoTool(platform)]


__all__ = [
    "CHANGE_KINDS",
    "HISTORY_TOOL_TIERS",
    "LOCAL_ONLY_CARD_KEY",
    "LOCAL_ONLY_TOOL",
    "ChangeUndoTool",
    "ChangesListTool",
    "ChatLocalOnlyTool",
    "change_row",
    "contract_lines",
    "contract_rows",
    "delete_goal_contract",
    "find_change",
    "history_tools",
    "history_tools_for",
    "kind_of",
    "list_changes",
    "resolve_goal_kind",
    "restore_chat_local_only",
    "restore_goal_contract",
    "snap_chat_local_only",
    "snap_goal_contract",
    "update_goal_contract",
]
