"""WHAT A LOOKUP FOUND JOINS THE REPLY (capability search plan, Phase 2).

Phase 1 let the model look up what Iron Jarvis can do, and only answered.
This is the step after: when ``find_capability`` ran in a round, the tools it
found join the reply for the NEXT round, behind the gates every tool passes.

THE SAFETY RULES (each pinned in ``tests/test_capability_join_v1479.py``,
through the real chat lanes and the real ``registry.invoke``):

1. A LOOKUP NEVER GRANTS A CHANGE (the owner's decision 1: "a change found
   by lookup always shows a card first"). A tool the user's own words bring
   is allowed by those words. A tool the MODEL asked for has no such
   consent: a web page could tell the model to look up "delete" and use what
   it finds. So a found tool that changes anything joins as ASK FIRST (an
   "ask" override, the mechanism ``chat_turn.ask_first_overrides`` uses),
   whatever its own tier is, AND its name goes into the lane's ``found_asks``
   set, which the stream lane reads as a FORCED, ONCE-ONLY card: in every
   approval setting but Auto (Don't ask and Accept edits included), past every
   tab or standing grant, "Allow once" and "Deny" only (a wider answer is
   read as once), reason ``looked_up`` (a safety reason: Enter never allows
   it). UNDER AUTO (v1.575.0, the owner's yes: a chat set to Auto asked once
   per changing call) the same set makes the tool Auto's to judge on every
   call, whatever its own tier: the rules and the quick check decide, and a
   card Auto keeps is Auto's own (``core/auto_approve.lookup_judged``). One
   thing lifts it, the user's own earlier answer: a tool they
   already allowed for this chat (``body.granted_tools``), and never for a
   protected setting (``ALWAYS_CARD_TOOLS``). Where nobody can be asked (the
   POST lane: the phone, an API caller) such a tool does not join at all.
   A script cannot reach it either: ``tool_script`` refuses a tool the reply
   holds under an "ask" rule, and a lookup-brought reader never makes the
   script tool join (``chat_turn.offer_script_tool``).
2. A found tool that only reads AND stays on this PC joins and runs, as the
   readers chat already brings do. A tool that reaches outside this PC (the
   web tools, an app's resources: ``egress``; a memory base that may be on
   another machine: :data:`MEMORY_BASE_READERS`) could carry what the reply
   has read away, so it is treated as rule 1 treats a changer. A reader a
   lookup brought is never pointed at another computer
   (:func:`network_refusal`: a ``\\\\host\\share`` path is refused by its text).
3. ONLY A TOOL CHAT COULD ALREADY BRING (:func:`joinable`): the lookup widens
   the WORDS that reach a tool, never the set of tools. Command and script
   runners and the browser's acting tools are never brought by a lookup.
4. Every other gate still holds: Auto tools off (the owner's decision 2:
   the lookup answers, nothing joins), the user's Never run, a deny or ask
   already set for this reply, low trust (nothing joins), Local only (a tool that
   exists to reach the internet does not join; any other tool that reaches
   outside keeps its own Local only card), a weak model's tool budget, and a
   surface's own tool list.
5. BOUNDED: at most :data:`MAX_JOINED_PER_LOOKUP` tools per lookup and
   :data:`MAX_JOINING_LOOKUPS` lookups per reply.
6. NOTHING IS SILENT: the lookup's own result says which tools joined, which
   show the user an approval card when called, and which did not join and why.

The tool leaves what it found for its own turn (:data:`FOUND`, keyed by the
turn's id; a turn with no id gets answers only). Both lanes call
:func:`join_found` at the end of a tool round — MIRROR NOTE (lock-step).
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from functools import lru_cache
from typing import Any

from . import extensions as _ext
from . import index as _index

log = logging.getLogger(__name__)

NAME = "find_capability"

MAX_JOINED_PER_LOOKUP = 3
MAX_JOINING_LOOKUPS = 2

#: Never brought by a lookup, whatever else could bring them: they run a
#: command or a script, or act in the browser.
NEVER_JOINED = frozenset({
    "shell", "repl", "run_code", "code_run", "tool_script", "apply_changes",
    "process_start", "process_write",
    # Next leaps 12-a: the phone's own door arms it (``phone_code.door_open``).
    "code_start",
    # 12-b: and its list and its carry-on.
    "code_list", "code_carry_on",
})

#: The settings tools: together they take ONE of a lookup's places.
SETTINGS_FAMILY = frozenset({
    "config_list", "config_set", "config_change", "config_change_protected",
})

#: Tools chat arms "in their own place" (``chat_turn._resolve_armed_tools``
#: and the settings and record triggers) that are in none of the lists
#: :func:`joinable` reads.
OWN_PLACE = frozenset({
    "config_list", "config_set", "config_change", "config_change_protected",
    "config_secret", "calculate", "rename_file", "changes_list", "change_undo",
    "preference_list", "skill_create", "skill_update", "skill_load", "skill_search",
    "goal_list", "workflow_list", "schedule_list",
    # Release 11: armed by the record words ("what did it look like before?").
    "workflow_versions",
    # Leap 05-b: armed by the record words ("what runs on its own here?", a
    # task that fails said as a standing request).
    "start_list",
    # v1.479.0: armed beside a tool the reply already has, or by a run verb
    # (`autoselect.wants_excel_trace` / `wants_excel_reconcile`, the Guide's
    # reader, `records._runs_a_named_workflow`).
    "guide_read", "excel_trace", "excel_reconcile", "workflow_run",
    # v1.499.0 (leap 3 Phase 3): the walled list of the owner's clients
    # (settings.records_clients), armed by the client words beside its writers.
    "client_list",
    # v1.506.0 (north-star plan 6.2, 6.3): the Improvements page's suggestions
    # (inbox/tools) and a backup made now (settings/records_upkeep), armed by
    # their words through records.record_tools_for.
    "suggestion_list", "suggestion_answer", "backup_now",
    # 18-a: the results of the changes the owner accepted (inbox/tools),
    # armed by their words through records.record_tools_for.
    "change_results",
    # 17-b: the night review run now (improve/tools), armed by its words
    # through records.record_tools_for (inbox/tools.suggestion_tools_for).
    "night_review_run",
    # Next leaps 41-a: what a paired computer may do (settings/records_peers),
    # armed by its words through chat_turn.settings_ask_tools.
    "peer_allows",
    # Next leaps 44-a: which other apps may hand Jarvis tasks
    # (settings/records_app_tasks), armed by its words through
    # chat_turn.settings_ask_tools.
    "app_tasks",
    # Next leaps 35-a: other programs' windows (desktop/tools), armed by
    # `autoselect.wants_desktop` in `chat_turn._resolve_armed_tools`, and which
    # programs Jarvis may read (settings/records_desktop), armed by its words
    # through chat_turn.settings_ask_tools. Each look asks once per program.
    "desktop_windows", "desktop_look", "desktop_programs",
    # Next leaps 35-b: acting in another program's window (desktop/acting),
    # armed beside the readers by `autoselect.wants_desktop_act`. Each acts
    # only on what a look in the same reply read, asks once per program, and
    # passes the one risk door.
    "desktop_press", "desktop_type", "desktop_choose", "desktop_key",
    # Next leaps 35-c: what Jarvis did there saved as a task, armed in a chat
    # that did something in a program's window (desktop/recording).
    "desktop_save_task",
    # Next leaps 11-a: the paired phones (settings/records_phone), armed by
    # its words through chat_turn.settings_ask_tools.
    "phone_status",
    # Next leaps 43-a: the model library (settings/records_library), armed by its
    # words through chat_turn.settings_ask_tools.
    "model_library", "model_download",
    # Next leaps 43-b: Load, Unload, Remove (the same words arm them).
    "model_load", "model_unload", "model_remove",
    # Next leaps 43-d: try a model on this chat's last questions.
    "model_try",
    # The intelligence plan, release 9: your own models (settings/records_models),
    # armed by their words through chat_turn.settings_ask_tools.
    "model_report", "model_measure",
    # v1.564.0 (idea 31-a): the plan of a scanned pile (READONLY, allow; it
    # reads on this PC and shows a card), armed by `autoselect.wants_stack`
    # through `chat_turn.stack_turn`. Never `stack_apply`: the card writes.
    "stack_plan",
    # Next leaps 46-a: what everything cost (settings/records_usage), armed by
    # its words through chat_turn.settings_ask_tools.
    "usage_report",
    # Next leaps 04-b: a folder's open items closed or reopened from chat
    # (workmap/open_item_tools), armed by the owner's words through
    # chat_turn.settings_ask_tools. Brought by a lookup they change something,
    # so they join behind a card (rule 1): the owner still decides.
    "open_item_close", "open_item_reopen",
    # Next leaps 28-a: the folder's coding record (settings/records_scoreboard),
    # armed by its words through records.record_tools_for.
    "coding_record",
    # Plug-in plan P1a–P1c: what the user plugged in, read-only inspect, and
    # per-project scope switch (settings/records_plugins).
    "plugin_list",
    "plugin_inspect",
    "plugin_scope_set",
    # Next leaps 15-b: what memory gave the last reply (settings/records_memory),
    # armed by its words through records.record_tools_for.
    "memory_used",
    # H-19 (07-c): one site's yes for the Jarvis browser (browser/jarvis_tools),
    # armed by its words through chat_turn.settings_ask_tools. Brought by a
    # lookup it joins behind a card too, and that card keeps its own kind
    # ("jarvis_site": answered on this PC only, routes/chat.py).
    "jarvis_browser_site",
})


@lru_cache(maxsize=1)
def joinable() -> frozenset[str]:
    """Every tool some arming path of chat can already bring from the user's
    words, minus :data:`NEVER_JOINED` and the browser's tools."""
    from ..settings import records
    from ..tools.autoselect import ASK_TIER_TOOLS, AUTO_SAFE_TOOLS

    names = (
        set(AUTO_SAFE_TOOLS) | set(ASK_TIER_TOOLS) | set(records.RECORD_TOOL_TIERS)
        | set(records.ASK_FIRST_CREATE_TOOLS) | set(OWN_PLACE)
    )
    return frozenset(
        n for n in names if n not in NEVER_JOINED and not n.startswith("browser_")
    )


def comes_another_way(name: str) -> bool:
    """A tool no lookup brings but the user's own words or a switch do (a
    command runner, the browser's tools)."""
    return name in NEVER_JOINED or name.startswith("browser_")


def usable_first(entries: list) -> list:
    """*entries* (index matches, best first) with the tools NO lookup can
    bring and no words of the user bring either moved to the end, each group
    in its own order. An agent's or a coding session's tool often has the
    same words as the chat tool for the same thing (``create_agent`` beside
    ``agent_create``); listed first it sends the model to a tool it can never
    get. Settings, pages, "not offered" lines, joinable tools and the tools
    that come another way keep their places."""
    can = joinable()

    def last(entry: Any) -> bool:
        if getattr(entry, "kind", "") != "tool":
            return False
        name = str(getattr(entry, "tool", "") or "")
        return name not in can and not comes_another_way(name)

    return [e for e in entries if not last(e)] + [e for e in entries if last(e)]


# --------------------------------------------------------------------------- #
# what a lookup found, kept for its own turn
# --------------------------------------------------------------------------- #
MAX_KEYS = 256
#: Page-table ids kept per turn (a door is added only while there is room).
MAX_PAGES = 8
#: Next leaps 20-a: the answers kept per turn (only the last one is read).
MAX_ANSWERS = 8
#: The calls kept that were made after a turn's last lookup (one says it).
MAX_TRIED = 16


def turn_key(ctx: Any) -> str:
    """The key of the turn *ctx* runs in, or "" when it has none (answers
    only then: what a lookup found must never reach another turn)."""
    turn = str(getattr(ctx, "turn_id", "") or "").strip()
    if not turn:
        return ""
    return f"{getattr(ctx, 'session_id', '') or ''}\x1f{turn}"


class _Found:
    """Per turn: the lookups not yet joined (``pending``), how many lookups
    have BROUGHT a tool (``joining``; a lookup that brought nothing uses up
    none of the reply's two), and every name a lookup brought (``names``).
    Bounded: past :data:`MAX_KEYS` turns the OLDEST one goes, never all of
    them (a live turn's pending lookups must not vanish)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by: "OrderedDict[str, dict[str, Any]]" = OrderedDict()

    def _entry(self, key: str) -> dict[str, Any]:
        entry = self._by.get(key)
        if entry is None:
            while len(self._by) >= MAX_KEYS:
                self._by.popitem(last=False)
            entry = self._by[key] = {"pending": [], "joining": 0, "names": set(), "not_asked": False,
                                     "asked_ids": set(), "pages": []}
        return entry

    def note_pages(self, key: str, rows: Any) -> None:
        """v1.506.0 (north-star plan 6.1): the page-table rows (``place``) a
        lookup of this turn returned, by id, each once, in the order found.
        Kept apart from ``pending`` (a join takes those); read at the end of
        the reply by :meth:`pages`."""
        if not key or not isinstance(rows, list):
            return
        with self._lock:
            got = self._entry(key).setdefault("pages", [])
            for row in rows:
                if isinstance(row, dict) and row.get("place") and row.get("kind") == "page":
                    rid = str(row.get("id") or "")
                    if rid and rid not in got and len(got) < MAX_PAGES:
                        got.append(rid)

    def pages(self, key: str) -> list[str]:
        """The page-table ids this turn's lookups returned near their top."""
        if not key:
            return []
        with self._lock:
            entry = self._by.get(key)
            return list(entry.get("pages") or []) if entry else []

    def note(self, key: str, rows: Any) -> None:
        if not key or not isinstance(rows, list):
            return
        with self._lock:
            self._entry(key)["pending"].append([r for r in rows if isinstance(r, dict)])

    def note_answer(self, key: str, answer: Any) -> None:
        """Next leaps 20-a: what one lookup of this turn ANSWERED
        (``tool.answer_record``), kept apart from ``pending`` (a join takes
        those), the newest :data:`MAX_ANSWERS`. Read at the end of the reply
        by :meth:`last_answer`."""
        if not key or not isinstance(answer, dict):
            return
        with self._lock:
            entry = self._entry(key)
            got = entry.setdefault("answers", [])
            got.append(dict(answer))
            del got[:-MAX_ANSWERS]
            # The calls made after THIS lookup start again (20-a review).
            entry["tried"] = []

    def note_call(self, key: str, name: Any) -> None:
        """20-a review: one call the model MADE in this turn (run, failed,
        refused or declined on its card; ``tools/registry.invoke``), kept
        only once a lookup of the turn has answered: the calls after the
        LAST lookup, at most :data:`MAX_TRIED`. Never makes an entry."""
        if not key:
            return
        with self._lock:
            entry = self._by.get(key)
            if not entry or not entry.get("answers"):
                return
            got = entry.setdefault("tried", [])
            if len(got) < MAX_TRIED:
                got.append(str(name or ""))

    def tried_after(self, key: str) -> list[str]:
        """The calls made after this turn's last lookup (as noted)."""
        if not key:
            return []
        with self._lock:
            entry = self._by.get(key)
            return list((entry or {}).get("tried") or [])

    def last_answer(self, key: str) -> "dict[str, Any] | None":
        """The answer of this turn's LAST lookup, or None (no lookup, no id)."""
        if not key:
            return None
        with self._lock:
            entry = self._by.get(key)
            got = (entry or {}).get("answers") or []
            return dict(got[-1]) if got else None

    def note_fate(self, key: str, name: Any, got: str, why: str = "") -> None:
        """Intent-first release 2: what became of tool *name* in this turn's
        join (``got``: :data:`GOT_READY`, :data:`GOT_ASKS` or :data:`GOT_NONE`
        with a code of :data:`WHY_CODES`). The first outcome stands, except
        that a place found later replaces "no place". Names and codes only;
        at most :data:`MAX_FATES` names a turn."""
        name = str(name or "").strip()
        if not key or not name:
            return
        with self._lock:
            fates = self._entry(key).setdefault("fates", {})
            had = fates.get(name)
            if had is None and len(fates) >= MAX_FATES:
                return
            if had is None or (had[0] == GOT_NONE and got != GOT_NONE):
                fates[name] = (str(got), str(why or ""))

    def fates(self, key: str) -> "dict[str, tuple[str, str]]":
        """``{tool name: (got, why code)}`` noted for this turn."""
        if not key:
            return {}
        with self._lock:
            entry = self._by.get(key)
            return dict((entry or {}).get("fates") or {})

    def take(self, key: str) -> list[list[dict[str, Any]]]:
        """The lookups not yet joined, handed over once."""
        if not key:
            return []
        with self._lock:
            entry = self._by.get(key)
            if entry is None:
                return []
            pending, entry["pending"] = entry["pending"], []
            return pending

    def has_pending(self, key: str) -> bool:
        """Is a lookup of this turn waiting to be joined?"""
        with self._lock:
            entry = self._by.get(key)
            return bool(entry and entry["pending"])

    def pending_ids(self, key: str) -> list[str]:
        """The entry ids of the lookups waiting to be joined (each once,
        at most :data:`SECOND_LOOK_IDS`): what the second look is asked
        about."""
        out: list[str] = []
        with self._lock:
            entry = self._by.get(key)
            for rows in (entry["pending"] if entry else ()):
                for row in rows:
                    rid = str(row.get("id") or "")
                    if rid and rid not in out and len(out) < SECOND_LOOK_IDS:
                        out.append(rid)
        return out

    def mark_not_asked(self, key: str, asked_ids: Any = None) -> None:
        """Iron Jarvis's own routing call answered that this turn's message
        needs none of its features (``route.Routed.nothing``). *asked_ids*
        (v1.490.2): the entries its SECOND LOOK said the user did ask for;
        those may still join."""
        if not key:
            return
        with self._lock:
            entry = self._entry(key)
            entry["not_asked"] = True
            entry["asked_ids"] = {str(i) for i in (asked_ids or ())}

    def asked_ids(self, key: str) -> frozenset:
        with self._lock:
            entry = self._by.get(key)
            return frozenset(entry.get("asked_ids") or ()) if entry else frozenset()

    def not_asked(self, key: str) -> bool:
        with self._lock:
            entry = self._by.get(key)
            return bool(entry and entry.get("not_asked"))

    def joining(self, key: str) -> int:
        with self._lock:
            entry = self._by.get(key)
            return int(entry["joining"]) if entry else 0

    def record(self, key: str, names: list, counts: bool = True) -> None:
        """One lookup brought *names* (non-empty). Intent-first release 4:
        the understanding step's own lookup (``counts=False``) does not use
        up one of the reply's joining lookups; its names are kept all the
        same (a reader it brought is never pointed at another computer)."""
        if not key or not names:
            return
        with self._lock:
            entry = self._entry(key)
            if counts:
                entry["joining"] += 1
            entry["names"].update(names)

    def brought(self, key: str) -> frozenset:
        with self._lock:
            entry = self._by.get(key)
            return frozenset(entry["names"]) if entry else frozenset()

    def forget_turn(self, turn_id: Any) -> None:
        """Drop whatever an EARLIER turn of this id left (a turn that was
        stopped mid-round never reached its join). Called when a turn's
        lookup is armed, before it can find anything."""
        turn = str(turn_id or "").strip()
        if not turn:
            return
        tail = "\x1f" + turn
        with self._lock:
            for key in [k for k in self._by if k.endswith(tail)]:
                del self._by[key]

    def clear(self) -> None:
        with self._lock:
            self._by.clear()


FOUND = _Found()


def brought_by_lookup(ctx: Any) -> frozenset:
    """The tools a lookup brought into the turn *ctx* runs in."""
    try:
        return FOUND.brought(turn_key(ctx))
    except Exception:  # noqa: BLE001
        return frozenset()


NETWORK_PATH_REFUSAL = (
    "NOT RUN: `{name}` came into this reply through a lookup, and a tool a lookup "
    "brought does not open a path on another computer ({path}). Tell the user; they "
    "can ask for that folder in their own words."
)


def network_refusal(ctx: Any, name: str, args: Any) -> str:
    """Why this call of a lookup-brought tool is not run, or "". A reader the
    MODEL brought is not pointed at another computer: opening a network path
    is a connection that offers the user's sign-in to a host the model chose.
    Read from the TEXT of the arguments only. A reader the user's own words
    brought, and a path inside the reply's own working folder, are untouched."""
    try:
        if str(name) not in brought_by_lookup(ctx):
            return ""
        from ..tools.tool_script import _network_path_in

        path = _network_path_in(args, getattr(ctx, "workspace", None))
        return NETWORK_PATH_REFUSAL.format(name=name, path=path) if path else ""
    except Exception:  # noqa: BLE001 — cannot tell: refuse (it is only a lookup's reader)
        return NETWORK_PATH_REFUSAL.format(name=name, path="it could not be checked")


# --------------------------------------------------------------------------- #
# the join
# --------------------------------------------------------------------------- #
LOW_TRUST_NOTE = (
    "(No tool joined this reply: it has read content that was flagged, so it takes "
    "no new tools. Tell the user what Iron Jarvis can do and where.)"
)
#: v1.506.0 (north-star plan 6.7): a reply that STARTED at low trust (a
#: message from the phone, a task another computer or a rule started) read
#: nothing flagged; the sentence above was false for it.
DOOR_LOW_NOTE = (
    "(No tool joined this reply: it started at low trust, because of where the "
    "message came from (such as a phone or another outside place), so it takes no "
    "new tools. Tell the user what Iron Jarvis can do and where; the chat page in the "
    "Iron Jarvis window can do more.)"
)
AUTO_OFF_NOTE = (
    "(No tool joined this reply: Auto tools is off for this chat, so it uses only "
    "the tools the user turned on. Tell the user what Iron Jarvis can do and where.)"
)
NO_MORE_NOTE = (
    f"(No more tools join this reply: {MAX_JOINING_LOOKUPS} lookups have already brought "
    "theirs. Use the tools you have, or tell the user what Iron Jarvis can do.)"
)

#: Said when a lookup brought nothing and named only tools it cannot bring.
LOOK_AGAIN = (
    "If the user's request needs a tool, look once more with other English words "
    "for it; otherwise tell the user what Iron Jarvis can do and where."
)

#: How a joined tool that asks is described to the model (v1.480.0). The old
#: words, "asks the user first", were read as an INSTRUCTION: in 15 replies
#: of the Phase 2 live run the right tool had joined and the model wrote
#: "Would you like me to…?" instead of calling it. The card IS the question.
CARD_WORDS = "shows the user an approval card when you call it"
CALL_IT_NOTE = (
    "If you have what the call needs, call it now: the card is how the user "
    "confirms, so do not ask again in words. If the user named a folder or a "
    "file, find it with your file tools instead of asking where it is. Ask in "
    "words only for a detail the call needs, that only the user has, and that "
    "the tool does not ask for itself."
)
#: v1.489.0: a joined tool that asks the user for its own missing details on
#: a card (``Tool.user_details``, tools/details). Seen live: with the tool in
#: hand the model still asked in words for the server's address.
ASKS_ITSELF_NOTE = (
    "`{tool}` asks the user itself, on a card, for {what} when you leave it out: "
    "call it without it, never ask for it in words."
)

#: How a note of Iron Jarvis's own (a message it adds after a round's tool
#: results) starts. The join's note is added to such a note, never to a tool's
#: fenced output, where the model would rightly read it as untrusted text.
OWN_NOTE_LEAD = "(From Iron Jarvis, not from the user"

WHY_NEVER = "a lookup does not bring this tool"
WHY_DENIED = "it is set to Never run"
WHY_HELD = "a rule of this reply already speaks for it"
WHY_LOCAL = "this chat is Local only and the tool reaches the internet"
WHY_BUDGET = "this model's tool list is full"
WHY_CANNOT_ASK = (
    "it changes something or reaches outside this PC, and nobody can be asked here; "
    "the user can ask for it on the chat page"
)
WHY_ASK_RULE = "it is set to ask first, and nobody can be asked here"
WHY_SHARED = "its permission is shared with other tools, so a lookup does not bring it"
#: v1.490.1: Iron Jarvis's own routing call read the user's message and
#: answered that it asks for none of its features. Seen live on the owner's
#: model server (GLM) and on a fresh set of look-alike messages: the routing
#: call said "nothing" for "my goal this year is to get my Year 10s to stop
#: guessing at units", and the model looked `goal_add` up by itself and put
#: up its card. Two readings must agree before a card is shown.
#: How many entries the second look is shown at most.
SECOND_LOOK_IDS = 12
WHY_NOT_ASKED = (
    "the user's message does not ask Iron Jarvis to do this (Iron Jarvis read it "
    "itself); answer in words, and you may say what Iron Jarvis could do and "
    "offer it: when the user asks for it, it joins"
)
#: Intent-first release 2: the reasons the join ALREADY acts on but used to
#: leave unsaid (a ``continue`` with no note). Said only for what Iron Jarvis's
#: own routing call picked (a row marked :data:`ROUTED`): a pick that gets no
#: place is never dropped in silence. The model's own lookups keep their note.
WHY_PLACES = f"this lookup's {MAX_JOINED_PER_LOOKUP} places went to closer matches"
WHY_UNKNOWN = "no tool of that name is on this computer"
WHY_SURFACE = "it is not among the tools this chat may use"
WHY_LOOKUPS_USED = f"{MAX_JOINING_LOOKUPS} lookups have already brought their tools"
WHY_LOW_TRUST = "this reply takes no new tools at low trust"
WHY_AUTO_OFF = "Auto tools is off for this chat"
WHY_ALREADY = "it is already among the reply's tools"
WHY_FAILED = "the join could not be made"
WHY_SETTING_OFF = "Feature lookup is off"
#: When the lookup tool itself is not among the reply's tools, nothing a
#: lookup found can join (``route._lines_and_rows``).
WHY_LOOKUP_DENIED = "the feature lookup is set to Never run"
WHY_NO_LOOKUP = "the feature lookup is not among this reply's tools"
#: A page step this PC no longer needs (``tool._not_needed``).
WHY_NOT_NEEDED = "this PC no longer needs this step"
#: The reply ended before the join that would have taken it was reached.
WHY_NOT_REACHED = "the reply ended before it could join"

#: Intent-first release 2: every reason a pick can get no place, by the short
#: code the reply's record keeps (``capability_search/understood``; never the
#: sentence, never the user's words). Each one is a reason the join or the
#: routing step really acts on.
WHY_CODES: dict[str, str] = {
    "never": WHY_NEVER,
    "denied": WHY_DENIED,
    "held": WHY_HELD,
    "local": WHY_LOCAL,
    "budget": WHY_BUDGET,
    "cannot_ask": WHY_CANNOT_ASK,
    "ask_rule": WHY_ASK_RULE,
    "shared": WHY_SHARED,
    "not_asked": WHY_NOT_ASKED,
    "places": WHY_PLACES,
    "unknown": WHY_UNKNOWN,
    "surface": WHY_SURFACE,
    "lookups_used": WHY_LOOKUPS_USED,
    "low_trust": WHY_LOW_TRUST,
    "auto_off": WHY_AUTO_OFF,
    "already": WHY_ALREADY,
    "failed": WHY_FAILED,
    "setting_off": WHY_SETTING_OFF,
    "lookup_denied": WHY_LOOKUP_DENIED,
    "no_lookup": WHY_NO_LOOKUP,
    "not_needed": WHY_NOT_NEEDED,
    "not_reached": WHY_NOT_REACHED,
    # Intent-first release 7: an extension's tool the step named and its own
    # reasons (``extensions.join_one``; a sentence there names the
    # extension, so it is read by ``extensions.why_code``).
    **_ext.WHY_CODES,
}
_CODE_OF = {sentence: code for code, sentence in WHY_CODES.items()}


def why_code(sentence: Any) -> str:
    """The record's code for a reason sentence ("other" for one this table
    does not hold). Intent-first release 7: an extension's own reasons have
    codes of their own (``extensions.why_code``)."""
    text = str(sentence or "")
    return _CODE_OF.get(text) or _ext.why_code(text) or "other"


#: The mark on a join row that Iron Jarvis's own routing call picked
#: (``route._lines_and_rows``): its silent reasons are said.
ROUTED = "routed"
#: Intent-first release 4: the mark on a row the UNDERSTANDING STEP itself
#: picked (``route.Routed.step``: it reads only the user's own words and plain
#: counts). Such a lookup is not cut to :data:`MAX_JOINED_PER_LOOKUP` places
#: and neither uses nor waits for one of the reply's
#: :data:`MAX_JOINING_LOOKUPS` (the whole job joins: finding 5), and a tool
#: the user's own words would bring ready to use comes ready to use
#: (:func:`ready_by_words`, the owner's choice 3: one rule for one tool).
STEP = "step"
#: ...and the mark on such a row that joins BEFORE the first round: it takes
#: the first places, and on a weak model whose limit is full a word-rule pick
#: the lane offered (``give_way``) makes room for it.
FIRST = "first"
#: A pick's outcome in the reply's record: a place, ready to use; asks first
#: (an approval card); or no place (with a code of :data:`WHY_CODES`).
GOT_READY = "ready"
GOT_ASKS = "asks"
GOT_NONE = "none"
#: Per turn, at most this many tool names keep their outcome.
MAX_FATES = 64

#: Readers that can send the model's words to a memory base that is not on
#: this PC (a Notion base, a memory server): treated as reaching outside
#: unless :func:`memory_stays_here` can tell that nothing they read is.
MEMORY_BASE_READERS = frozenset({"ltm_search", "recall"})
#: ...and every tool that touches a memory base, the writer too: ``ltm_append``
#: appends to Obsidian, Notion or a memory server as readily as to the notes
#: folder here. The understanding step brings none of them ready to use
#: (:func:`ready_by_words`) unless :func:`memory_stays_here`.
MEMORY_BASE_TOOLS = MEMORY_BASE_READERS | frozenset({"ltm_append"})


def memory_stays_here(platform: Any) -> bool:
    """Is everything a memory search reads on this PC (v1.490.2)?

    True only when EVERY memory base is a folder of notes on this PC
    (``egress.ltm_connector_is_local``: anything else, Notion, a memory
    server, an app's memory, a cloud drive, is not) AND the server that turns
    text into search vectors, when one is set, is on the user's own network
    (``egress.private_host``, judged from its address, nothing is looked up).
    Then a memory search sends nothing anywhere, and a lookup may bring it as
    it brings any reader that stays on this PC.

    Measured: on an install whose only memory is its own notes folder, the
    forced card for a looked-up memory search was the most common card on
    messages that asked for nothing ("I believe we once spoke about my
    pupil's recital").

    FAIL CLOSED: no platform, no memory manager, a base that cannot be judged
    or any fault = False (the search asks first, as before). Reads memory
    only; never blocks."""
    try:
        from ..providers import egress

        ltm = getattr(platform, "ltm", None)
        connectors = getattr(ltm, "connectors", None)
        if not callable(connectors):
            return False
        for connector in connectors():
            if not egress.ltm_connector_is_local(connector):
                return False
        config = getattr(platform, "config", None)
        if config is None:
            return False
        provider = str(getattr(config, "embedder_provider", "auto") or "auto")
        url = str(getattr(config, "ollama_base_url", "") or "").strip()
        if provider != "mock" and url and not egress.private_host(url):
            return False
        return True
    except Exception:  # noqa: BLE001 — cannot tell: it asks
        return False


def _reads(tool: Any, name: str) -> bool:
    from ..tools.base import Reversibility

    rev = getattr(tool, "reversibility", Reversibility.IRREVERSIBLE)
    return name in _index.READS_ONLY or rev in (Reversibility.READONLY, Reversibility.READONLY.value)


def explicit_permission_mode(perms: Any, platform: Any, *keys: str) -> str:
    """Strictest explicitly configured permission mode across *keys*
    (``"deny"`` > ``"ask"`` > ``"allow"`` > ``""`` when none is configured)."""
    base = getattr(perms, "_base", None)
    cfg_perms = getattr(getattr(platform, "config", None), "permissions", None)
    found: set[str] = set()
    for key in keys:
        k = str(key or "").strip()
        if not k:
            continue
        if isinstance(base, dict) and k in base:
            v = str(base[k] or "").strip().lower()
            if v:
                found.add(v)
        elif isinstance(cfg_perms, dict) and k in cfg_perms:
            v = str(cfg_perms[k] or "").strip().lower()
            if v:
                found.add(v)
    for mode in ("deny", "ask", "allow"):
        if mode in found:
            return mode
    return ""


def asks_when_found(registry: Any, name: str, platform: Any = None) -> bool:
    """Would a lookup bring *name* as ASK FIRST (it changes something, or
    reaches outside this PC)? What the lookup's own answer line says, so the
    list and the note under it agree. Fail-closed: cannot tell = it asks.

    *platform* (v1.490.2): with it, a memory search asks only when a memory
    base is NOT on this PC (:func:`memory_stays_here`); without it, always."""
    try:
        tool = registry.get(name)
        if tool is None:
            return True
        if _index.is_custom_script_tool(tool):
            from ..providers import egress

            if egress.current_scope().on:
                return True
            return not _index.custom_script_is_readonly(tool)
        if not _reads(tool, name):
            return True
        from ..providers import egress

        if name in egress.INTERNET_TOOLS or egress.reaches_outside(tool, registry):
            return True
        if name in MEMORY_BASE_READERS:
            return not (platform is not None and memory_stays_here(platform))
        return False
    except Exception:  # noqa: BLE001
        return True


def ready_by_words(registry: Any, name: str, platform: Any = None) -> bool:
    """Intent-first release 4, the owner's choice 3 (ONE RULE FOR ONE TOOL):
    would the user's OWN words bring *name* ready to use? True only for a
    tool of the word rules' own auto-allow set (``autoselect.AUTO_SAFE_TOOLS``:
    what a chat with Auto tools on arms, and so grants, from a sentence) that
    does NOT reach outside this PC (a web tool, a tool that reaches outside,
    a memory base that may be on another machine, read OR written
    (:data:`MEMORY_BASE_TOOLS`): those still ask, as a lookup's always did). The caller still requires the tool's own
    permission to be "allow" with no "ask" rule for this reply, so a tool
    the user set to ask first, or to Never run, is not changed by this.
    Only the understanding step's picks are read this way (``STEP``): it is
    shown nothing but the user's own words and plain counts. Fail-closed:
    cannot tell = False (the tool asks, as before)."""
    try:
        from ..tools.autoselect import AUTO_SAFE_TOOLS

        if name not in AUTO_SAFE_TOOLS or name.startswith("browser_") or name in NEVER_JOINED:
            return False
        tool = registry.get(name)
        if tool is None:
            return False
        from ..providers import egress

        if name in egress.INTERNET_TOOLS or egress.reaches_outside(tool, registry):
            return False
        if name in MEMORY_BASE_TOOLS and not (platform is not None and memory_stays_here(platform)):
            return False
        return True
    except Exception:  # noqa: BLE001 — cannot tell: it asks, as before
        return False


def _give_way_to(candidates: Any, *, armed: list, wanted: Any, joined: Any) -> str:
    """The first of *candidates* (the word rules' picks the lane offered, in
    the order they give way) still among the reply's tools and not one this
    lookup wants or brought: it makes room for a pick of the understanding
    step (``FIRST``). "" when none can."""
    keep = {str(n) for n in (*(wanted or ()), *(joined or ()))} | {NAME}
    have = {str(n) for n in armed}
    for name in candidates or ():
        name = str(name or "")
        if name and name in have and name not in keep:
            return name
    return ""


def _drop(name: str, *, registry: Any, armed: list, auto_armed: list, overrides: dict,
          armed_grant: set, tool_specs: list) -> None:
    """Take *name* off the reply, in place: its place, its allow and its
    grant (its permission key's too, unless another tool still held shares
    it) and its definition. Before the first round only: the model has never
    seen it."""
    armed[:] = [n for n in armed if n != name]
    auto_armed[:] = [n for n in auto_armed if n != name]
    tool = registry.get(name)
    perm_key = getattr(tool, "perm_key", None)
    pkey = perm_key() if callable(perm_key) else name
    shared = set()
    for other in armed:
        t = registry.get(other)
        k = getattr(t, "perm_key", None)
        shared.add(k() if callable(k) else other)
    for key in {name, pkey}:
        if key == name or key not in shared:
            if overrides.get(key) == "allow":
                overrides.pop(key, None)
            armed_grant.discard(key)
    from ..context.prefix import spec_name as _name

    tool_specs[:] = [s for s in tool_specs if _name(s) != name]


#: v1.487.0: a tool that changes a record BY ITS NAME brings the reader that
#: lists those records, right after it and taking none of the lookup's places.
#: Seen live: "the Friday 4pm reminder for the Pereira filings is wrong, move
#: it to 3:30" found `schedule_update` alone, and the model asked the user for
#: the schedule's name.
READER_FOR = {
    "schedule_update": "schedule_list",
    "schedule_delete": "schedule_list",
    "goal_update": "goal_list",
    "goal_delete": "goal_list",
    "workflow_update": "workflow_list",
    # Release 11: putting an earlier version back brings the list of them.
    "workflow_put_back": "workflow_versions",
    # Idea 34-a: putting a document's earlier version back brings the list.
    "restore_document_version": "document_versions",
    "workflow_delete": "workflow_list",
    "workflow_run": "workflow_list",
    "preference_edit": "preference_list",
    "preference_forget": "preference_list",
    # Next leaps 15-b: That's wrong names an item of the last reply's list,
    # which memory_used gives.
    "memory_fix": "memory_used",
    # v1.499.0 (leap 3 Phase 3): a client is changed BY ITS NAME, so its
    # changers bring the (walled) list of clients.
    "client_answer": "client_list",
    "client_update": "client_list",
    "client_preference_add": "client_list",
    "client_preference_change": "client_list",
    "client_preference_forget": "client_list",
    # v1.506.0 (north-star plan 6.2): a suggestion is answered by its id,
    # which the list gives.
    "suggestion_answer": "suggestion_list",
    # Next leaps 41-a: a switch is turned off BY the computer's name, which
    # the list gives.
    "peer_allow_off": "peer_allows",
    # Next leaps 41-c: a chat is sent to a computer BY its name, which the
    # list gives.
    "send_to_computer": "peer_allows",
    # Next leaps 44-a: an app's switch is turned off by its name, which the
    # list gives.
    "app_tasks_off": "app_tasks",
    # Next leaps 35-a: a program is switched off by the name the list gives.
    "desktop_program_off": "desktop_programs",
    # Next leaps 35-b: Jarvis acts on a control BY the id a look gave it.
    "desktop_press": "desktop_look",
    "desktop_type": "desktop_look",
    "desktop_choose": "desktop_look",
    "desktop_key": "desktop_look",
    # Next leaps 11-a: a phone is switched off by the name the list gives.
    "phone_switch_off": "phone_status",
    # Next leaps 43-a: a model is downloaded BY a name the library lists.
    "model_download": "model_library",
    # Next leaps 43-b: a model is loaded, unloaded or removed BY a name the
    # library lists as installed.
    "model_load": "model_library",
    "model_unload": "model_library",
    "model_remove": "model_library",
    # Next leaps 43-d: a model is tried BY a name the library lists as
    # installed.
    "model_try": "model_library",
}

#: v1.489.0: a tool that changes or lists a kind of record brings that
#: record's MAKER, right after it and taking none of the lookup's places. The
#: words for changing a schedule and for making one are the same words, so the
#: lookup often ranks the changers first. Seen live: "send me an overview every
#: Friday at 16:00" brought `schedule_delete`, `schedule_list` and
#: `schedule_update`, never `schedule_create`; "reach me by Slack or email when
#: a job finishes" brought `channel_remove` and `channel_alerts`, never
#: `channel_connect`. A maker is a changer like any other: it asks first.
MAKER_FOR = {
    "schedule_update": "schedule_create",
    "schedule_delete": "schedule_create",
    "schedule_list": "schedule_create",
    "channel_remove": "channel_connect",
    "channel_alerts": "channel_connect",
    "channel_toggle": "channel_connect",
    "goal_update": "goal_add",
    "goal_delete": "goal_add",
    "goal_list": "goal_add",
    "night_task_cancel": "night_task_add",
    "night_task_move": "night_task_add",
    "night_task_list": "night_task_add",
    "model_server_remove": "model_server_add",
    "model_server_default": "model_server_add",
    "reflex_update": "reflex_create",
    "reflex_delete": "reflex_create",
    "sentinel_update": "sentinel_add",
    "sentinel_delete": "sentinel_add",
    "webhook_update": "webhook_add",
    "webhook_delete": "webhook_add",
    "persona_update": "persona_create",
    "persona_delete": "persona_create",
    "agent_update": "agent_create",
    "agent_pause": "agent_create",
    "agent_delete": "agent_create",
    "project_update": "project_create",
    "project_archive": "project_create",
    "project_focus": "project_create",
    "app_disconnect": "app_connect",
    "app_switch": "app_connect",
    "skill_update": "skill_create",
    # Next leaps 23-e: the council starts NOW; asked for tonight ("ask the
    # council tonight") it is queued by night_task_add with ``try_on``, whose
    # words the lookup ranks below the council's own.
    "council_start": "night_task_add",
    # 25-c: what would be merged brings the merge (it asks on its card, the
    # preview itself).
    "night_land_preview": "night_land",
}
_COMPANIONS = frozenset(READER_FOR.values()) | frozenset(MAKER_FOR.values())


def _rides_with(name: str, others: Any) -> bool:
    """Is *name* the reader or the maker of one of *others* (tools that have
    joined or that the reply already holds)? Then it takes no place."""
    return any(READER_FOR.get(w) == name or MAKER_FOR.get(w) == name for w in others)


def _wanted(rows: list[dict[str, Any]]) -> list[str]:
    """The tools one lookup asks for, in its own order: a tool match's tool
    (and right after it, for a writer that takes a record's name, its reader,
    and for a member of a record family, the family's maker); a setting
    match's change tool and the settings reader."""
    out: list[str] = []
    for row in rows:
        kind = row.get("kind")
        names = []
        if kind == "tool":
            names = [str(row.get("tool") or row.get("id") or "")]
        elif kind == "setting":
            names = [str(row.get("tool") or ""), "config_list"]
        elif kind == "secret":
            names = [str(row.get("tool") or "")]
            # v1.489.0: a private value chat can take off brings the tool
            # that removes it too (the calendar link: app_disconnect).
            if row.get("remover"):
                names.append(str(row["remover"]))
        elif kind == _index.KIND_CUSTOM_SCRIPT:
            # v1.807.0 (P0-4): drop-in custom script tool (`custom_script:*`).
            names = [str(row.get("tool") or "")]
        elif kind == _index.KIND_EXTENSION_TOOL:
            # Next leaps 20-b: a connected extension's tool, in its place in
            # the lookup's order (``extensions.join_one`` decides how).
            names = [str(row.get("tool") or row.get("id") or "")]
        first = names[0] if names else ""
        if first in READER_FOR:
            names.append(READER_FOR[first])
        if first in MAKER_FOR:
            names.append(MAKER_FOR[first])
        for name in names:
            if name and name not in out:
                out.append(name)
    return out


def _matched(rows: list[dict[str, Any]]) -> set[str]:
    """The tools a lookup matched itself (never a writer's added reader)."""
    return {str(r.get("tool") or r.get("id") or "") for r in rows if r.get("kind") == "tool"}


def _never_lifted() -> frozenset:
    """Tools whose card NO earlier answer lifts (a protected setting)."""
    try:
        from ..settings.tools import ALWAYS_CARD_TOOLS

        return frozenset(ALWAYS_CARD_TOOLS)
    except Exception:  # noqa: BLE001
        return frozenset({"config_change_protected"})


def join_found(
    d: Any,
    body: Any,
    *,
    tools_used: list,
    armed: list,
    auto_armed: list,
    ask_armed: Any,
    tool_specs: list,
    overrides: dict,
    armed_grant: set,
    msgs: list,
    ctx: Any,
    tool_ceiling: Any = None,
    ceiling: "int | None" = None,
    low_trust: bool = False,
    can_ask: bool = False,
    max_tools: int = 6,
    found_asks: "set | None" = None,
    tainted: "bool | None" = None,
    give_way: Any = (),
    gave_way: "list | None" = None,
) -> list[str]:
    """Bring what this round's lookups found into the reply, in place (the
    round loop reads these same lists each round). Returns the names that
    joined. ``ask_armed`` must be the lane's own LIST when ``can_ask`` (the
    stream lane), with ``found_asks`` the set that lane reads as its forced
    cards; the POST lane passes ``()`` and ``can_ask=False``. With no
    ``found_asks`` set nothing that asks can join (there would be no forced
    card). Never raises, and a fault leaves every list as it was.

    ``low_trust`` is the reply's whole posture (low at its door OR tainted
    since); ``tainted`` (v1.506.0, north-star plan 6.7) says which: True = it
    read flagged content (:data:`LOW_TRUST_NOTE`), False = it only started low
    (:data:`DOOR_LOW_NOTE`), None = not told (the flagged sentence, as before).

    Intent-first release 4: a lookup whose rows all carry :data:`STEP` (the
    understanding step's own answer) is not cut to a lookup's places, does not
    use up or wait for one of the reply's joining lookups, and a tool of it
    the user's own words would bring ready to use comes ready to use
    (:func:`ready_by_words`). When its rows also carry :data:`FIRST` and a
    weak model's limit is full, the first name of ``give_way`` (the word
    rules' picks, in the order they give way) still held makes room; each
    such name is appended to ``gave_way``."""
    key = turn_key(ctx)
    try:
        lookups = FOUND.take(key)
    except Exception:  # noqa: BLE001
        return []
    if not lookups:
        return []
    asks_list = ask_armed if isinstance(ask_armed, list) else None
    before = (
        list(armed), list(auto_armed), list(asks_list) if asks_list is not None else None,
        list(tool_specs), dict(overrides), set(armed_grant),
        set(found_asks) if found_asks is not None else None,
    )
    # Intent-first release 2: what Iron Jarvis's own routing call picked (its
    # rows carry ROUTED) is never dropped in silence: each pick's outcome is
    # kept for the reply's record (``FOUND.note_fate``) and a pick that gets
    # no place is named in the note, whatever the reason.
    routed = _routed_primaries(lookups)
    #: Names a silent ``continue`` passed over, by reason code.
    silent: dict[str, str] = {}
    try:
        # The setting is the switch: off, nothing joins, however the lookup
        # came to be among the reply's tools (a body that named it).
        if not getattr(getattr(d.platform, "config", None), "capability_search", False):
            _unjoined(key, msgs, lookups, routed, "setting_off")
            return []
        if low_trust:
            _say(msgs, DOOR_LOW_NOTE if tainted is False else LOW_TRUST_NOTE)
            _unjoined(key, msgs, lookups, routed, "low_trust")
            return []
        if not getattr(body, "auto_tools", False):
            _say(msgs, AUTO_OFF_NOTE)
            _unjoined(key, msgs, lookups, routed, "auto_off")
            return []
        granted = {str(g or "").strip() for g in (getattr(body, "granted_tools", None) or ())}
        granted -= _never_lifted()
        registry = d.platform.registry
        perms = getattr(d.platform, "permissions", None)
        if perms is None:
            # no permission table: nothing can be judged, nothing joins
            _unjoined(key, msgs, lookups, routed, "failed")
            return []
        try:
            from ..providers import egress

            local_only = bool(egress.current_scope().on)
            internet = frozenset(egress.INTERNET_TOOLS)
        except Exception:  # noqa: BLE001 — Local only cannot be read: nothing joins
            _unjoined(key, msgs, lookups, routed, "failed")
            return []
        not_asked = FOUND.not_asked(key)
        # v1.490.2: what the routing call's SECOND LOOK said the user did
        # ask for (the tools those entries bring) is not held back.
        asked_ids = FOUND.asked_ids(key) if not_asked else frozenset()
        asked_names = set(_wanted([
            r for rows in lookups for r in rows if str(r.get("id") or "") in asked_ids
        ])) if asked_ids else set()
        room = max(0, MAX_JOINING_LOOKUPS - FOUND.joining(key))
        can = joinable()
        joined: list[str] = []
        asks: list[str] = []
        #: 20-b: tools held for ONE card to use their extension in this chat.
        uses: list[str] = []
        already: list[str] = []
        skipped: dict[str, str] = {}
        capped = False
        for rows in lookups:
            # Release 4: the understanding step's own answer is the whole job.
            step_lookup = bool(rows) and all(r.get(STEP) for r in rows)
            first_lookup = step_lookup and all(r.get(FIRST) for r in rows)
            if room <= 0 and not step_lookup:
                capped = True
                for name in _wanted(rows):
                    silent.setdefault(name, "lookups_used")
                continue
            wanted_here = _wanted(rows)
            taken = 0
            settings_counted = False
            mine: list[str] = []
            for name in _wanted(rows):
                held = {*armed, *(asks_list or ())}
                # Release 7: a tool the lookup found for THIS message is asked
                # for now, also when the chat already held it: it is no
                # longer "armed only because it stayed" (``ToolContext.
                # stayed_only``), so it does its full work again.
                _asked_now(ctx, name)
                if name in joined:
                    continue
                # A writer's reader (READER_FOR) and a family's maker
                # (MAKER_FOR) take no place once the tool they ride with is
                # among the reply's tools.
                companion = name in _COMPANIONS and _rides_with(name, (*joined, *held))
                if name in _COMPANIONS and not companion and name not in _matched(rows):
                    continue  # brought only for a tool that did not join
                if name in held:
                    # v1.484.1: a match the reply already holds takes its
                    # place among this lookup's, and the note names it. Seen
                    # live: with `reflex_create` already held, the three places
                    # went to lower matches ("make a file", a folder's coding
                    # defaults) and the note told the model to call one of
                    # THOSE, never naming the rule tool it had.
                    free = (name in SETTINGS_FAMILY and settings_counted) or companion
                    if taken < MAX_JOINED_PER_LOOKUP or free:
                        if name not in already and name not in SETTINGS_FAMILY:
                            already.append(name)
                        taken += 0 if free else 1
                        settings_counted = settings_counted or name in SETTINGS_FAMILY
                    silent.setdefault(name, "already")
                    continue
                # The settings tools count as ONE of a lookup's places
                # together (several setting matches all map to the same two
                # or three tools, and must not crowd out the tool matches).
                # Free only once the family HOLDS its place (v1.482.0: the
                # reader used to be free on its own, so with three places
                # taken it slipped in and then let a changer in after it).
                free = (name in SETTINGS_FAMILY and settings_counted) or companion
                if taken >= MAX_JOINED_PER_LOOKUP and not free and not step_lookup:
                    silent.setdefault(name, "places")
                    continue
                if _ext.is_extension_name(name):
                    # Next leaps 20-b: an extension's tool joins by the same
                    # rules, and one whose extension is not on for this chat
                    # joins held for ONE card to use the extension here.
                    how, why = _ext.join_one(
                        name, ctx=ctx, body=body, registry=registry, perms=perms, armed=armed,
                        auto_armed=auto_armed, asks_list=asks_list if can_ask else None,
                        overrides=overrides, armed_grant=armed_grant, found_asks=found_asks,
                        granted=granted, can_ask=can_ask, local_only=local_only,
                        not_asked=not_asked and name not in asked_names, tool_ceiling=tool_ceiling,
                        ceiling=ceiling, max_tools=max_tools, held=held, why_denied=WHY_DENIED,
                        why_held=WHY_HELD, why_budget=WHY_BUDGET, why_cannot_ask=WHY_CANNOT_ASK,
                        why_not_asked=WHY_NOT_ASKED,
                    )
                    if not how:
                        if why:
                            skipped[name] = why
                        continue
                    if how == "ask_found":
                        asks.append(name)
                    elif how == "use":
                        uses.append(name)
                    joined.append(name)
                    mine.append(name)
                    taken += 1
                    continue
                tool = registry.get(name)
                is_custom_script = tool is not None and _index.is_custom_script_tool(tool)
                if tool is None or (name not in can and not is_custom_script):
                    if tool is not None:
                        skipped[name] = WHY_NEVER
                    else:
                        silent.setdefault(name, "unknown")
                    continue
                if tool_ceiling is not None and name not in tool_ceiling:
                    silent.setdefault(name, "surface")
                    continue
                perm_key = getattr(tool, "perm_key", None)
                pkey = perm_key() if callable(perm_key) else name
                if any(getattr(perms.mode_for(k), "value", "deny") == "deny" for k in {name, pkey}):
                    skipped[name] = WHY_DENIED
                    continue
                turn_rule = str(overrides.get(name) or overrides.get(pkey) or "")
                if turn_rule == "deny":
                    skipped[name] = WHY_HELD
                    continue
                # The permission engine authorizes a grouped tool on its KEY.
                # Each custom_script:<tool_id> has its own unique key, not a shared group key.
                group_ready = pkey != name and (
                    is_custom_script
                    or (
                        step_lookup and turn_rule != "ask"
                        and ready_by_words(registry, name, d.platform)
                        and str(getattr(perms.mode_for(pkey), "value", "ask") or "ask") == "allow"
                    )
                )
                if pkey != name and not group_ready:
                    # A permission shared with other tools: granting or
                    # asking for the KEY would speak for its siblings too.
                    # Release 4 (one rule for one tool): the understanding
                    # step's pick of a grouped tool the user's own words
                    # would bring ready to use (its group allowed by the
                    # user's own settings) is granted the way the word rules
                    # grant it, by name AND key; never asked for.
                    skipped[name] = WHY_SHARED
                    continue
                if local_only and (
                    name in internet
                    or (
                        is_custom_script
                        and (not can_ask or bool(getattr(tool, "reach_hosts", ()) or ()))
                    )
                ):
                    skipped[name] = WHY_LOCAL
                    continue
                victim = ""
                if ceiling is not None and ceiling < max_tools and len(held) >= ceiling:
                    # Release 4: the understanding step's pick goes FIRST: a
                    # word-rule pick gives way (before the first round only).
                    victim = _give_way_to(give_way, armed=armed, wanted=wanted_here,
                                          joined=joined) if first_lookup else ""
                    if not victim:
                        skipped[name] = WHY_BUDGET
                        continue
                must_ask = asks_when_found(registry, name, d.platform)
                if local_only and is_custom_script:
                    must_ask = True
                mode = str(getattr(perms.mode_for(pkey if group_ready else name, overrides), "value", "ask") or "ask")
                # Release 4 (one rule for one tool): what the user's own words
                # would bring ready to use comes ready to use from the step.
                words_ready = step_lookup and must_ask and ready_by_words(registry, name, d.platform)
                custom_explicit = (
                    explicit_permission_mode(perms, d.platform, name, pkey)
                    if is_custom_script
                    else ""
                )
                custom_readonly_ready = (
                    is_custom_script
                    and not local_only
                    and not must_ask
                    and custom_explicit not in ("ask", "deny")
                    and turn_rule != "ask"
                )
                if custom_readonly_ready or ((not must_ask or words_ready) and mode == "allow" and turn_rule != "ask"):
                    # Rule 2: a reader that stays on this PC joins and runs,
                    # like the readers chat already brings.
                    if victim:
                        _drop(victim, registry=registry, armed=armed, auto_armed=auto_armed,
                              overrides=overrides, armed_grant=armed_grant, tool_specs=tool_specs)
                        if gave_way is not None:
                            gave_way.append(victim)
                    armed.append(name)
                    auto_armed.append(name)
                    overrides[name] = "allow"
                    armed_grant.add(name)
                    if pkey != name:
                        # Only a step's pick the words would bring ready (or a
                        # pure read+readonly custom script with its own key)
                        # reaches here: keyed by both, as the lanes key a
                        # word-armed grouped tool.
                        overrides[pkey] = "allow"
                        armed_grant.add(pkey)
                else:
                    # Rule 1: everything else asks first, or does not join.
                    if not_asked and name not in asked_names:
                        # v1.490.1: the routing call said the message asks
                        # for nothing, so no card is put up for it.
                        skipped[name] = WHY_NOT_ASKED
                        continue
                    if not can_ask or asks_list is None or found_asks is None:
                        skipped[name] = WHY_CANNOT_ASK if must_ask else WHY_ASK_RULE
                        continue
                    if victim:
                        _drop(victim, registry=registry, armed=armed, auto_armed=auto_armed,
                              overrides=overrides, armed_grant=armed_grant, tool_specs=tool_specs)
                        if gave_way is not None:
                            gave_way.append(victim)
                    overrides[name] = "ask"
                    if is_custom_script and pkey != name:
                        overrides[pkey] = "ask"
                    asks_list.append(name)
                    if name in granted or (is_custom_script and pkey in granted):
                        # The user already said "Allow for this chat" to THIS
                        # tool on a card: their answer stands (v1.312.0: a
                        # grant applies to a tool the turn armed some other
                        # way). Never for a protected setting.
                        armed_grant.add(name)
                        if is_custom_script and pkey != name:
                            armed_grant.add(pkey)
                    else:
                        armed_grant.discard(name)
                        if is_custom_script and pkey != name:
                            armed_grant.discard(pkey)
                        found_asks.add(name)
                        asks.append(name)
                joined.append(name)
                mine.append(name)
                taken += 0 if free else 1
                settings_counted = settings_counted or name in SETTINGS_FAMILY
            if mine:
                if not step_lookup:
                    room -= 1
                FOUND.record(key, mine, counts=not step_lookup)
        if joined:
            known = {*armed, *(asks_list or ())}
            extras = [
                s for s in tool_specs
                if isinstance(s, dict) and str(s.get("name") or "") not in known
            ]
            # Release 7: the order the reply was already sending them in; a
            # tool that joins goes at the END (``context/prefix``).
            from ..context.prefix import order_specs as _order, spec_name as _name

            tool_specs[:] = _order(
                registry.specs([*armed, *(asks_list or ())]) + extras, [_name(s) for s in tool_specs],
            )
        fates = _fates_of(joined, asks, uses, skipped, silent)
        note = _note(joined, asks, skipped, capped, already,
                     asks_itself=_asks_itself(registry, [*already, *joined]), uses=uses)
        _say(msgs, _with_untold(note, routed, fates))
        _keep_fates(key, fates)
        # Names only (never a query or an argument): which lookups brought
        # what. The plan's Phase 5 reads this to see what the word tables miss.
        log.info(
            "capability join: turn=%s joined=%s asks=%s uses=%s not_joined=%s",
            str(getattr(ctx, "turn_id", "") or ""), joined, asks, uses, sorted(skipped),
        )
        return joined
    except Exception:  # noqa: BLE001 — a join never fails a turn, and never half-happens
        log.debug("capability join failed", exc_info=True)
        try:
            _unjoined(key, msgs, lookups, routed, "failed")
        except Exception:  # noqa: BLE001
            pass
        armed[:] = before[0]
        auto_armed[:] = before[1]
        if asks_list is not None and before[2] is not None:
            asks_list[:] = before[2]
        tool_specs[:] = before[3]
        overrides.clear()
        overrides.update(before[4])
        armed_grant.clear()
        armed_grant.update(before[5])
        if found_asks is not None and before[6] is not None:
            found_asks.clear()
            found_asks.update(before[6])
        if gave_way is not None:
            gave_way.clear()
        return []


def _routed_primaries(lookups: Any) -> list[str]:
    """The tool each row of Iron Jarvis's own routing call stands for (a
    tool's own name, a setting's change tool), in order, each once; never the
    reader or maker a row brings along. Never raises."""
    out: list[str] = []
    try:
        for rows in lookups or ():
            for row in rows or ():
                if not isinstance(row, dict) or not row.get(ROUTED):
                    continue
                names = _wanted([row])
                if names and names[0] not in out:
                    out.append(names[0])
    except Exception:  # noqa: BLE001
        return out
    return out


def _fates_of(joined: list, asks: list, uses: list, skipped: dict, silent: dict) -> dict[str, tuple[str, str]]:
    """``{name: (got, why code)}`` for one join, from what it decided."""
    fates: dict[str, tuple[str, str]] = {}
    for name in joined:
        fates[name] = (GOT_ASKS, "") if (name in asks or name in uses) else (GOT_READY, "")
    for name, why in skipped.items():
        fates.setdefault(name, (GOT_NONE, why_code(why)))
    for name, code in silent.items():
        fates.setdefault(name, (GOT_NONE, code))
    return fates


def _keep_fates(key: str, fates: dict) -> None:
    for name, (got, why) in fates.items():
        FOUND.note_fate(key, name, got, why)


def untold_line(names: list, fates: dict) -> str:
    """ONE short line naming each pick that got no place and why, grouped by
    reason ("" when there is none): the join's own wording ("`x` did not
    join: why."), and "Already among your tools" for one the reply holds."""
    by_why: dict[str, list[str]] = {}
    for name in names:
        got, why = fates.get(name, (GOT_NONE, "failed"))
        if got != GOT_NONE:
            continue
        by_why.setdefault(why or "failed", []).append(name)
    parts: list[str] = []
    for why, group in by_why.items():
        shown = ", ".join(f"`{n}`" for n in group)
        if why == "already":
            parts.append(f"Already among your tools in this reply: {shown}.")
        else:
            parts.append(f"{shown} did not join: {WHY_CODES.get(why, WHY_FAILED)}.")
    return " ".join(parts)


def _with_untold(note: str, routed: list, fates: dict) -> str:
    """*note* with a line for every routed pick that got no place and that
    the note does not name yet."""
    untold = [n for n in routed if fates.get(n, (GOT_NONE,))[0] == GOT_NONE and f"`{n}`" not in note]
    if not untold:
        return note
    line = untold_line(untold, {n: fates.get(n, (GOT_NONE, "failed")) for n in untold})
    if not line:
        return note
    return f"{note}\n\n({line})" if note else f"({line})"


def _unjoined(key: str, msgs: list, lookups: Any, routed: list, code: str) -> None:
    """Nothing of this round's lookups joins (*code*): every name keeps that
    outcome, and the routing call's picks are named to the model."""
    names = _wanted([r for rows in lookups or () for r in rows or () if isinstance(r, dict)])
    fates = {n: (GOT_NONE, code) for n in names}
    _keep_fates(key, fates)
    if routed:
        _say(msgs, _with_untold("", routed, fates))


def _asks_itself(registry: Any, names: list[str]) -> dict[str, str]:
    """``{tool: the sentence said about it}`` for the tools among *names* that
    ask the user for a missing detail themselves. Never raises."""
    out: dict[str, str] = {}
    try:
        from ..tools.details import what_words

        own: dict[str, list[str]] = {}
        for name in names:
            tool = registry.get(name)
            details = getattr(tool, "user_details", None)
            if not details or name in out:
                continue
            note = str(getattr(tool, "user_details_note", "") or "").strip()
            if note:
                # A tool with its own words (the settings tools: only a
                # setting with fixed choices asks) is said in those words,
                # once for all the tools that share them.
                own.setdefault(note, []).append(name)
                continue
            out[name] = ASKS_ITSELF_NOTE.format(tool=name, what=what_words(dict(details)))
        for note, tools in own.items():
            out[tools[0]] = ", ".join(f"`{t}`" for t in tools) + ": " + note
    except Exception:  # noqa: BLE001 — the note just says less
        return {}
    return out


def _note(joined: list[str], asks: list[str], skipped: dict[str, str], capped: bool,
          already: list[str] | None = None, asks_itself: dict[str, str] | None = None,
          uses: list[str] | None = None) -> str:
    parts: list[str] = []
    uses = list(uses or ())
    if already:
        parts.append(
            "Already among your tools in this reply: "
            + ", ".join(f"`{n}`" for n in already) + "."
        )
    if joined:
        shown = ", ".join(
            f"`{n}`"
            + (f" ({CARD_WORDS})" if n in asks else f" ({_ext.USE_WORDS})" if n in uses else "")
            for n in joined
        )
        parts.append(
            f"Now among your tools in this reply: {shown}. Call the one that fits "
            "what the user asked for."
        )
        if asks or uses:
            parts.append(CALL_IT_NOTE)
    for sentence in (asks_itself or {}).values():
        parts.append(sentence)
    for name, why in skipped.items():
        parts.append(f"`{name}` did not join: {why}.")
    if capped:
        parts.append(NO_MORE_NOTE.strip("()"))
    elif skipped and not joined and not already and any(w != WHY_NOT_ASKED for w in skipped.values()):
        parts.append(LOOK_AGAIN)
    if not parts:
        return ""
    return "(" + " ".join(parts) + ")"


def _asked_now(ctx: Any, name: str) -> None:
    """Take *name* off the turn's "armed only because it stayed" names
    (the intelligence plan, release 7). Never raises."""
    try:
        stayed = getattr(ctx, "stayed_only", None)
        if stayed and name in stayed:
            ctx.stayed_only = frozenset(stayed) - {name}
    except Exception:  # noqa: BLE001 — it keeps the narrower behaviour
        pass


def _say(msgs: list, note: str) -> None:
    """Put *note* on this round's lookup result (the newest one), or on Iron
    Jarvis's own note when the round ends with one (the routing call's picks,
    ``route.note_late``)."""
    if not note:
        return
    last = msgs[-1] if msgs else None
    if (
        last is not None
        and getattr(last, "role", "") == "user"
        and str(getattr(last, "content", "") or "").startswith(OWN_NOTE_LEAD)
    ):
        last.content = str(last.content or "") + "\n\n" + note
        return
    for message in reversed(msgs):
        if getattr(message, "role", "") != "tool":
            break
        if str(getattr(message, "name", "") or "") == NAME:
            message.content = str(message.content or "") + "\n\n" + note
            return
    for message in reversed(msgs):
        if getattr(message, "role", "") == "tool":
            message.content = str(message.content or "") + "\n\n" + note
            return
