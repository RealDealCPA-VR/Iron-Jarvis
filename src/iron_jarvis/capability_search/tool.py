"""``find_capability``: the model looks up what Iron Jarvis can do (capability
search plan, Phase 1).

A chat reply's tools are picked from the user's words before the model
answers. When the words fit no pattern the model has no tool for the request,
and it says "I can't do that" about something Iron Jarvis does. This tool is
the model's way to ask: it describes the request in its own words and gets
back what Iron Jarvis has for it: the tool, the setting, the page, or the
true "not offered" sentence.

THE TOOL ONLY ANSWERS. What it found is left for its own turn
(``capability_search/join.FOUND``), and the chat lane decides, at the end of
the round, which of those tools join the reply and how (``join.join_found``:
a reader joins and runs, a changer joins as ask first, the rest is said). So
the answer tells the model to call a listed tool only if it is one of its
tools, and the lane's note under the list says which ones this lookup
brought. Looking things up never brings the script tool
(``chat_turn.offer_script_tool`` does not count a lookup).

It reads the index (``capability_search/index.py``), the permission table and
the remembered answer to "is this program installed". It changes nothing and
reaches nothing outside this PC, and every word it returns is Iron Jarvis's
own (a built-in tool's card words, a setting's label, a page's sentence, a
Directory card's line), which is why its output is not fenced as untrusted.
A tool's DESCRIPTION is searched but never quoted. Next leaps 20-b: a
connected extension's tool is named by its own NAME only (scanned like a
skill's name: a flagged one is not in the list at all), never its words.

Three answers that must never be confused: nothing matched, the request had
no words to search with, and the lookup itself failed. Only the first may be
said as "no feature for it".
"""

from __future__ import annotations

import asyncio
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult
from . import index as _index

NAME = "find_capability"

#: The closing lines of every answer (Phase 1: answers only).
HOW_TO_USE = (
    "How to use this list: these are the closest matches, and a match may not "
    "be what the user asked for, so read each line and use only one that fits. "
    "Call a tool listed above only if it is one of your tools in this reply (a "
    "note under this list names the tools this lookup brought). If "
    "it is not, do not act as if it were: tell the user that Iron Jarvis can do "
    "this, and name the setting or the page when one is listed. Never tell the "
    "user Iron Jarvis cannot do something a fitting line shows it can. If no "
    "line fits, say plainly that you found no feature for it."
)

#: v1.490.5: said under an answer that lists a setting. A "where is it"
#: question is the Guide's (it has a page per setting and the steps); the
#: lookup lists tools. Seen live: the model looked the setting up here and
#: answered from this list, with the Guide among its tools and unused.
WHERE_HINT = (
    "If the user asked WHERE a setting is or HOW to change it by hand (and did not ask you "
    "to change it), call guide_search for it when you hold that tool, and answer from the guide."
)
NOTHING_FOUND = (
    "Nothing in Iron Jarvis matches that. Try once more with other ENGLISH words for "
    "the request (what should change, or what should happen): this list is written "
    "in English, whatever language the user writes in. If nothing matches again, "
    "say plainly that you found no feature for it; do not invent one."
)

#: Added to an answer whose query knew fewer than half of its own words.
NOT_ENGLISH_HINT = (
    "(Fewer than half of your search words appear anywhere in this list, which is "
    "written in English. If your query was in another language, look again in "
    "English before you rely on these matches.)"
)

TOO_GENERAL = (
    "That is too general to look up: it names nothing to search for. This is not "
    "a sign that a feature is missing. Name one thing the user wants done, in a few "
    "plain words (for example \"run a task every Monday morning\"), and look again."
)

LOOKUP_FAILED = (
    "The lookup could not be read just now. This says nothing about what Iron "
    "Jarvis can do: do not tell the user a feature is missing because of it. "
    "Answer from what you know, and say the lookup was not available."
)


def _mode(platform: Any, tool_name: str) -> str:
    """``allow`` | ``ask`` | ``deny`` for *tool_name* today, or "" when the
    permission table cannot say."""
    try:
        tool = platform.registry.get(tool_name)
        if tool is None:
            return ""
        perm_key = getattr(tool, "perm_key", None)
        key = perm_key() if callable(perm_key) else tool_name
        return str(getattr(platform.permissions.mode_for(key), "value", "") or "")
    except Exception:  # noqa: BLE001 — unknown is said as unknown, never guessed
        return ""


#: v1.506.0 (north-star plan 6.1): a page of the dashboard among an answer's
#: first PAGE_DOOR_RANK lines becomes a door under the reply. Only near the
#: top: the lookup has no relevance floor, so its fifth line is often only a
#: neighbour of the request, and a door to it would send the user astray.
PAGE_DOOR_RANK = 3


#: v1.480.0: "It asks the user first" was read by a real model as "ask the
#: user in words first" (see ``join.CARD_WORDS``). The card is the question.
ASKS_LINE = "Calling it shows the user an approval card first."
ASKS_WHEN_FOUND_LINE = "Calling it shows the user an approval card first when a lookup brings it."


def _how_it_runs(mode: str, changes: bool, asks_found: bool = False) -> str:
    if mode == "deny":
        return "The user has set it to Never run."
    if mode == "ask":
        return ASKS_LINE
    if mode == "allow" and asks_found:
        # The same words the join's note uses: a tool that changes something
        # or reaches outside this PC asks when a LOOKUP brings it, whatever
        # its own tier is.
        return ASKS_WHEN_FOUND_LINE
    if mode == "allow":
        return "It runs without asking and changes something." if changes else "It only reads."
    return ""


def _not_needed(entry: _index.Capability) -> bool:
    """A page step this PC no longer needs: an install press for a program
    that is already installed (``page_doors.step_not_needed``, from the
    REMEMBERED answer only, never a scan of the disk). Not known = needed."""
    if entry.kind != "page":
        return False
    try:
        from ..daemon import page_doors
        from ..providers import manager

        step = next((s for s in page_doors.STEPS if s.id == entry.id), None)
        if step is None:
            return False
        return page_doors.step_not_needed(
            step, "", installed=lambda binary: manager.known_cli_presence(binary))
    except Exception:  # noqa: BLE001 — not known: the step stays
        return False


def entry_line(platform: Any, entry: _index.Capability) -> tuple[str, dict[str, Any]]:
    """One answer line for *entry* and its data row."""
    row: dict[str, Any] = {"kind": entry.kind, "id": entry.id, "title": entry.title}
    if entry.kind == "tool":
        mode = _mode(platform, entry.tool)
        row.update(tool=entry.tool, mode=mode, changes=entry.changes)
        asks_found = False
        try:
            from . import join as _join

            asks_found = entry.tool in _join.joinable() and _join.asks_when_found(
                platform.registry, entry.tool, platform)
        except Exception:  # noqa: BLE001 — the table's own word stands
            asks_found = False
        line = f"{entry.title}: tool {entry.tool}. {_how_it_runs(mode, entry.changes, asks_found)}".rstrip()
        if mode == "allow":
            # C-PG-3 (fourth fix plan): "Run without asking" has one
            # exception, said here so chat can answer "why did it ask again?".
            from ..tools import destinations

            if destinations.still_asks(entry.tool):
                line += " " + destinations.STILL_ASKS_LINE
        return line, row
    if entry.kind == "setting":
        mode = _mode(platform, entry.tool)
        row.update(tool=entry.tool, mode=mode, changes=True, href=entry.href, key=entry.id,
                   protected=entry.protected)
        head = f"Setting \"{entry.title}\" (key {entry.id})"
        # v1.490.4: WHERE it is, in the Settings page's own words, so a "where
        # is the button" answer names a section that exists.
        place = getattr(entry, "where", "") or ""
        by_hand = f"in {place} (the link {entry.href} opens it)" if place else f"at {entry.href}"
        if place:
            row.update(where=place)
        if mode == "deny":
            return (
                f"{head}: read with config_list. The user has set tool {entry.tool} to Never "
                f"run, so it is changed only by hand, {by_hand}."
            ), row
        line = (
            f"{head}: changed with tool {entry.tool}"
            f"{' (calling it shows the user an approval card first)' if mode == 'ask' else ''}, "
            "read with config_list, "
            f"or by hand {by_hand}."
        )
        if entry.protected:
            line += (
                " Some of its values are protected: those need tool "
                "config_change_protected, which asks the user every time."
            )
        return line, row
    if entry.kind == "secret":
        mode = _mode(platform, entry.tool)
        row.update(tool=entry.tool, mode=mode, changes=True, key=entry.id)
        head = f"Setting \"{entry.title}\" (key {entry.id}, a private value)"
        if mode == "deny":
            return (f"{head}: the user has set tool {entry.tool} to Never run, so it is "
                    "set only by hand, in Settings."), row
        removed = _index.SECRET_REMOVED_AT.get(entry.id)
        remover = _index.SECRET_REMOVER.get(entry.id)
        if remover and _mode(platform, remover[0]) != "deny":
            # v1.489.0: chat can take this one off (the calendar link).
            where = (
                f" To REMOVE the saved value, call tool {remover[0]} {remover[1]}: the user "
                "approves on a card and an Undo puts it back."
            )
            row.update(remover=remover[0])
        elif removed:
            where = (
                f" It cannot be removed from chat: the user removes it by hand on {removed[0]} "
                f"({removed[1]})."
            )
        else:
            where = " It cannot be removed from chat: the user removes it by hand in Settings."
        if removed:
            row.update(href=removed[1])
        connector = _index.SECRET_CONNECTOR.get(entry.id)
        if connector and _mode(platform, connector[0]) != "deny":
            # v1.490.5: connected like an app (the calendar link).
            row.update(connector=connector[0])
            return (
                f"{head}: when tool {connector[0]} is among your tools, connect it by calling "
                f"{connector[0]} {connector[1]}; otherwise set it with tool {entry.tool}. Either "
                "shows the user a secure card to paste it into. Never ask for the value in "
                "chat." + where
            ), row
        return (
            f"{head}: set with tool {entry.tool}, which shows the user a secure card to "
            "paste it into. Never ask for the value in chat." + where
        ), row
    if entry.kind == "page" and getattr(entry, "place", False):
        # v1.506.0 (north-star plan 6.1): a page of the dashboard, from the
        # page table. Iron Jarvis's own words, so the model can name the page.
        row.update(href=entry.href, place=True)
        return f"The page \"{entry.title}\" ({entry.href}): {entry.line}", row
    if entry.kind == "page":
        row.update(href=entry.href)
        return f"Needs a page ({entry.title}, {entry.href}): {entry.line}", row
    if entry.kind == _index.KIND_CUSTOM_SCRIPT:
        from . import join as _join

        perms = getattr(platform, "permissions", None)
        modes: set[str] = set()
        if perms is not None:
            for key in (entry.tool, entry.id):
                try:
                    m = str(getattr(perms.mode_for(key), "value", "") or "")
                    if m:
                        modes.add(m)
                except Exception:  # noqa: BLE001
                    pass
        explicit_mode = _join.explicit_permission_mode(perms, platform, entry.tool, entry.id)
        if "deny" in modes or explicit_mode == "deny":
            eff_mode = "deny"
            how = "The user has set it to Never run."
        elif not entry.changes and explicit_mode != "ask":
            eff_mode = "allow"
            how = "It only reads on this PC."
        else:
            eff_mode = "ask"
            how = ASKS_LINE
        row.update(tool=entry.tool, mode=eff_mode, changes=entry.changes, permission_key=entry.id)
        return f"Custom script tool \"{entry.title}\" (tool {entry.tool}): {how}", row
    if entry.kind == _index.KIND_EXTENSION_TOOL:
        # Next leaps 20-b: a connected extension's tool. Its description is
        # searched, never quoted: the line is its name and Iron Jarvis's own
        # words about how it runs.
        from .extensions import tool_line

        return tool_line(platform, entry)
    if entry.kind == _index.KIND_DIRECTORY:
        # Next leaps 20-b: a Directory extension not connected here: a door
        # to its own Connect step, never a tool.
        from .extensions import directory_line

        return directory_line(entry)
    return f"Not offered: {entry.line}", row


def answer(platform: Any, query: Any, limit: Any = 5) -> tuple[str, dict[str, Any]]:
    """The whole answer text and its data. Blocking, bounded, never raises."""
    query = " ".join(str(query or "")[: _index.QUERY_CHARS * 4].split())[: _index.QUERY_CHARS]
    data: dict[str, Any] = {"query": query, "matches": []}
    try:
        if not _index.has_search_words(query):
            return TOO_GENERAL, {**data, "reason": "no_search_words"}
        idx = _index.index_for(platform)
        # Next leaps 20-a: the words the request was named by that no entry
        # knows (a miss is kept from them, ``misses.miss_of``). Data only:
        # the answer's text is unchanged.
        data["unknown"] = idx.unknown_words(_index.first_part(query))
        # 20-a review: each way the query named the request, with its words
        # no entry knows (a request is named by such a word only when EVERY
        # way names it so, ``misses.miss_of``).
        data["unknown_parts"] = [idx.unknown_words(part) for part in _index.parts(query)]
        foreign = idx.foreign(query)
        found = [entry for _score, entry in idx.search(query, _index.MAX_RESULTS)]
        found = [entry for entry in found if not _not_needed(entry)]
        # v1.479.0: a tool a lookup can bring before one nothing in chat brings.
        from .join import usable_first

        found = usable_first(found)[: _index.clamp(limit)]
        missing = ""
        if idx.unreadable:
            missing = (
                f"(The list of {' and '.join(idx.unreadable)} could not be read just now, so "
                "this answer may be missing some. Do not conclude a feature is missing.)"
            )
        if not found:
            if missing:
                return f"{LOOKUP_FAILED} {missing}", {**data, "reason": "failed"}
            return NOTHING_FOUND, {**data, "reason": "nothing"}
        lines = [f"What Iron Jarvis has for \"{query}\", closest match first:"]
        rows = []
        for n, entry in enumerate(found, 1):
            line, row = entry_line(platform, entry)
            lines.append(f"{n}. {line}")
            rows.append(row)
        lines.append("")
        if missing:
            lines.append(missing)
        if foreign:
            lines.append(NOT_ENGLISH_HINT)
        if any(row.get("kind") == "setting" for row in rows):
            lines.append(WHERE_HINT)
        lines.append(HOW_TO_USE)
        # 20-a: an answer read from part of the list says nothing about what
        # is missing (``partial``: never a miss).
        return "\n".join(lines), {**data, "matches": rows, **({"partial": True} if missing else {})}
    except Exception:  # noqa: BLE001 — a fault is said as a fault, never as "nothing matches"
        return LOOKUP_FAILED, {**data, "reason": "failed"}


class FindCapabilityTool(Tool):
    name = NAME
    description = (
        "Look up what Iron Jarvis itself can do. Call this BEFORE you tell the "
        "user that something cannot be done here, and whenever the user asks "
        "Iron Jarvis to set up, change, remember, schedule, connect, watch or "
        "create something and none of your other tools fits. It is NOT for a "
        "question about WHERE something is in the app or HOW the user does it by "
        "hand: when you hold guide_search, call that for such a question. "
        "Describe the request "
        "in 3 to 8 plain ENGLISH words, whatever language the user writes in (the "
        "list is in English), then \" / \" and two other short ways to name the "
        "same request (other words the app itself might use for it), for example "
        "\"new helper with its own name / create an agent / custom assistant\" or "
        "\"run a task every Monday morning / repeat on a schedule / weekly task\". "
        "Leave out the user's details (names, times, folders). "
        "It returns the closest matching tools, settings and pages, and says so "
        "when Iron Jarvis does not offer the thing. A fitting tool it finds may "
        "join your tools for the rest of this reply (the result says which, and "
        "which show the user an approval card when you call them). The lookup "
        "itself is read-only: it changes nothing."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "The request in 3 to 8 plain English words, then \" / \" and two other "
                    "short ways to name it (always English)."
                ),
            },
            "limit": {
                "type": "integer",
                "description": f"How many matches to return (1 to {_index.MAX_RESULTS}; default 5).",
            },
        },
        "required": ["query"],
    }
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    replay = True

    def __init__(self, platform: Any) -> None:
        self._platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        query = str(args.get("query") or "").strip()
        if not query:
            return ToolResult(ok=False, output="", error="say what to look up, in a few words")
        text, data = await asyncio.to_thread(answer, self._platform, query, args.get("limit"))
        # Left for THIS turn only: the lane joins what fits at the end of the
        # round (join.join_found). A turn with no id gets the answer alone.
        try:
            from .handed import HANDED, key_of
            from .join import FOUND, turn_key

            # 20-c review 5: FIRST, what the model had been handed when it
            # wrote these words (``misses.keep`` checks them against it). A
            # mark that fails leaves this lookup unnoted below, so the turn's
            # last answer and its mark stay one pair.
            HANDED.mark(key_of(ctx))
            FOUND.note(turn_key(ctx), data.get("matches"))
            # v1.506.0 (north-star plan 6.1): a page near the top of this
            # answer becomes a door under the reply (chat_turn.with_page_door).
            FOUND.note_pages(turn_key(ctx), list(data.get("matches") or [])[:PAGE_DOOR_RANK])
            # Next leaps 20-a: what this lookup answered, for the turn's end
            # (``chat_turn.keep_lookup_miss`` reads the LAST one).
            FOUND.note_answer(turn_key(ctx), answer_record(data))
            # Next leaps 20-b: a Directory extension this lookup answered
            # FIRST gets its Connect door under the reply.
            from .extensions import DOORS

            DOORS.note(turn_key(ctx), list(data.get("matches") or [])[:1])
        except Exception:  # noqa: BLE001 — the answer stands by itself
            pass
        return ToolResult(ok=True, output=text, data=data)


def answer_record(data: Any) -> dict[str, Any]:
    """What one lookup answered, as a turn's end reads it (next leaps 20-a):
    its query, ``reason`` (``nothing``, ``failed``, ``no_search_words`` or
    "" for a list), its FIRST line's kind and id, whether part of the list
    could not be read, and the request's words no entry knows (its first way
    of naming it, and each way)."""
    got = data if isinstance(data, dict) else {}
    matches = [m for m in (got.get("matches") or []) if isinstance(m, dict)]
    first = matches[0] if matches else None
    return {
        "query": str(got.get("query") or ""),
        "reason": str(got.get("reason") or ""),
        "first": {"kind": str(first.get("kind") or ""), "id": str(first.get("id") or "")} if first else None,
        "partial": bool(got.get("partial")),
        "unknown": [str(w) for w in (got.get("unknown") or [])],
        "unknown_parts": [[str(w) for w in part] for part in (got.get("unknown_parts") or [])
                          if isinstance(part, list)],
    }


def capability_tools(platform: Any) -> list[Tool]:
    return [FindCapabilityTool(platform)]
