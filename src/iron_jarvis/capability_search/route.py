"""Iron Jarvis looks the request up ITSELF, before the model answers (v1.489.0).

WHY. With the lookup tool (`find_capability`, v1.478.0) and the look-first
check (v1.480.0) the right tool still reached only about two replies in three
on the practice set, and the same request went right in one run and wrong in
the next: everything hung on the answering model deciding to look, and on the
search words it then wrote. Measured offline on the same 126 requests, ONE
small call that is shown the list of what Iron Jarvis has (id and a few plain
words each) and the user's message picked the right entry for 116 (92%).

WHAT. With the setting **Feature lookup first** on (``Config.capability_route``,
off by default, and only with Feature lookup on), a plain chat turn starts
that call beside its other preparation, on the turn's OWN provider and model
(pinned: never another provider; the message goes only where the reply was
going anyway). What it picks is then treated EXACTLY like something
`find_capability` found: it goes through :func:`join.join_found`, so every
rule of the join holds (a tool that changes something joins as ask-first with
its forced once-only card; a reader on this PC joins granted; Never run, low
trust, Local only, Auto tools off, a weak model's tool budget and the POST
lane's "cannot ask" all apply; it uses one of the reply's two joining
lookups). The model is told what was looked up in one short section of the
system prompt (:func:`section`), and is free to ignore it.

It never raises and never fails a turn: a timeout, a refusal, an answer that
is not a list of known ids, or the demo model leave the turn exactly as it
was. Nothing here is a way round a card.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from . import index as _index

log = logging.getLogger("iron_jarvis.capability_search.route")

#: The whole call is bounded by this (it runs BESIDE the reply, never in its
#: way: see ``HEAD_START_S``).
ROUTE_TIMEOUT_S = 25.0
#: How long the first round waits for the call once the turn's own
#: preparation is done. A fast model (an API key, a local server) answers
#: inside it and its picks are there from the first word; a slow one (a
#: `claude` process per call: 3 to 10 s measured) is not waited for: its picks
#: join at the end of a tool round, or when the reply ends on words.
HEAD_START_S = 1.5
#: Intent-first release 4 (the owner's choice 4, 2026-12-04): a model of the
#: user's OWN (a local or own model server: ``providers.manager.
#: is_own_model_provider``) waits this long for the step before the reply
#: starts, because a small model cannot recover from a missing tool the way a
#: large one can. A cloud model keeps :data:`HEAD_START_S`. When the wait runs
#: out the reply starts on the word rules and a late answer still joins.
OWN_MODEL_WAIT_S = 4.0
#: ...and NEVER more than this, whatever :data:`OWN_MODEL_WAIT_S` is set to
#: (:func:`head_start_s`).
OWN_MODEL_WAIT_MAX_S = 6.0
#: Intent-first release 4: the step is asked for EVERY feature the job needs,
#: as many as the answering model can hold (``CapabilityProfile.max_tools``;
#: no limit where nothing was measured). The old cap of four picks
#: (``MAX_PICKS``) cut a several-part job in half (finding 5).
#: The user's message is cut to this for the call.
MESSAGE_CHARS = 2000
#: Intent-first release 4 (the owner's choice 5): the step is shown the
#: user's OWN earlier messages in the chat, planned against this many tokens
#: by the history planner (``context.budget.plan_history``: budgeted, never
#: sliced), and the KINDS and NUMBER of files attached and in the chat's
#: folder. Never a file's name or text, never a reply or a tool result.
EARLIER_TOKENS = 600
#: The chat's folder is counted to this many entries at most, in a worker
#: thread, for at most :data:`FOLDER_WAIT_S` (a slow or huge folder is left
#: uncounted: the step runs without it).
FOLDER_ENTRIES = 500
FOLDER_WAIT_S = 1.0
#: A message with fewer words than this is not routed ("yes", "thanks").
MIN_WORDS = 3
#: The section added to the system prompt is cut to this.
SECTION_CHARS = 2400

ROUTE_SYSTEM = (
    "You route one message a user typed to the features of the desktop assistant "
    "app \"Iron Jarvis\".\n\n"
    "The features, one per line as `id: what it is` (tools, settings, setup pages, "
    "and things it cannot do):\n\n{list}\n\n"
    "Which features does carrying out the user's message need? Answer with ONE line "
    "of JSON: a list of ids from the list, one for EVERY part of the job, in the order "
    "the work uses them (a message that asks for several things needs a feature for "
    "each: reading, converting, combining, writing a document and drafting an email "
    "are five). You may be shown the user's own earlier messages in this chat and how "
    "many files of each kind there are: they only say what the newest message refers "
    "to; route the newest message. Think about what "
    "the user wants done, not the words they used: a thing to happen at a set time "
    "is a schedule, something to do when a message or file arrives is a rule or a "
    "folder watcher, work to keep at until done is a goal, a way of working to keep "
    "is a skill, a lasting instruction about how to answer is a preference, a "
    "folder of notes (or a Notion) the assistant should keep using as its memory "
    "is a memory base and not a single saved note, one place in the app that keeps "
    "everything for a piece of work, an event or a client together is a project, a "
    "question about the app's own settings is read with config_list, where a button "
    "is or how the app works is the guide, and a file in the user's Downloads folder "
    "is a file like any other (renaming or moving files is the rename tool; the "
    "downloads features are only about what the browser is downloading). Answer [] "
    "when the message needs none "
    "of them: small talk; a question answered from general knowledge; writing or "
    "explaining something with no file to make; or a message that only talks "
    "ABOUT such a topic (a general question, also one about what is current "
    "or popular; someone else's schedule or settings; a problem or a habit the "
    "user only describes; asking for advice or an opinion) without "
    "asking Iron Jarvis to do it and without asking about Iron Jarvis itself. "
    "The web tools are for a user who asks to find or look something up. "
    "When the user did not ASK for it (the message only remarks on or describes something a feature "
    "could help with, and asks the assistant for nothing), put \"unasked\" first in the list.\n"
    "Answer with the JSON list only."
)

#: The picks arrived while the reply was being written (a tool round's end).
#: Said in a note of Iron Jarvis's OWN (a message after the round's tool
#: results), never on a tool's result: seen live, the same words appended to a
#: file search's (fenced, untrusted) output were rightly read as text from the
#: files — "the search results also contained some text telling me to queue a
#: night task; that came from the search output, not from you, so I ignored it".
LATE_LEAD = (
    "(From Iron Jarvis, not from the user and not from any tool, file or page. "
    "Meanwhile Iron Jarvis looked the user's message up itself. It found: "
)
#: How the late note ends (v1.490.1): what was found is for what the user asked.
LATE_TAIL = (
    " Use one only if it is what the user asked Iron Jarvis to do; a tool that "
    "changes something or searches the web is never for an idea of your own.)"
)
#: The reply ended on words and the picks are in: the model is asked ONCE.
REASK_NOTE = (
    "(From Iron Jarvis, not from the user. While you wrote the reply above, Iron "
    "Jarvis looked the user's message up itself.\n{found}\n"
    # v1.490.1, seen live on the owner's own model server (GLM): asked a sum,
    # it answered, then answered again with the calculator; told about a
    # habit, it put up a card for a goal nobody asked for.
    "First decide what the user did. If they asked a question that is not "
    "about Iron Jarvis itself, told you about something (a problem, a habit, a "
    "plan) or wanted advice or an opinion, and did NOT ask Iron Jarvis to do, "
    "change, set up, save, find or look up anything, answer with the single "
    "word KEEP: the reply above is sent as it is. A problem the user only "
    "describes is not a request: offering help in words is right, calling a "
    "tool that changes something or searches the web is not.\n"
    "If they did ask, and one of these is what they asked for, use it now instead of the reply "
    "above: a change shows the user an approval card when you call its tool, and "
    "a tool that needs a detail only the user has asks them for it on a card, so "
    "do not ask in words first. Words alone change nothing in Iron Jarvis: a "
    "reply that says something was set, changed or remembered, or will be done "
    "differently from now on, is only true once a tool was called; and what Iron "
    "Jarvis is set to is read with a tool, not from what you know about "
    "yourself. If none of these is what the user asked for, or the reply above "
    "already did what they asked with a tool, answer with the single word KEEP "
    "and the reply above is sent as it is.)"
)
SECTION_HEAD = "# Looked up for this request"
SECTION_LEAD = (
    "Before you answered, Iron Jarvis looked up what it has for the user's message "
    "(the same lookup `find_capability` does). Closest first:"
)
SECTION_TAIL = (
    "If one of these is what the user asked for, use it in this reply. If none "
    "fits what they asked, ignore this list and answer as you would have (you can "
    "still call `find_capability` yourself). A tool that changes something or "
    "searches the web is for what the user ASKED Iron Jarvis to do: when they "
    "only asked a question, described a problem or wanted advice, answer in "
    "words (you may offer it), and do not call it."
)


@dataclass
class Routed:
    """What one routing call found, and what it cost."""

    entries: list = field(default_factory=list)
    provider: str = ""
    model: str = ""
    usage: dict = field(default_factory=dict)
    seconds: float = 0.0
    #: The call ANSWERED with an empty list: the message needs none of Iron
    #: Jarvis's features (v1.490.1). False for an unreadable answer.
    nothing: bool = False
    #: The call marked its picks :data:`UNASKED`: the message touches on
    #: these features and asks for nothing. Nothing it picked joins, the
    #: model is told nothing, and (like ``nothing``) the model's own lookup
    #: then brings no tool that asks first.
    unasked: bool = False
    #: Intent-first release 2 (the reply's record, ``understood``). How many
    #: names in the answer are not on the list (a COUNT: such a name may be
    #: anything the model wrote, the user's own words included, so it is
    #: never kept); whether the answer held a list at all; the key of the
    #: turn it joined (``join.turn_key``), so its picks' outcomes can be read
    #: from ``join.FOUND``; and the outcome of a pick decided before any join
    #: (``{entry id: (got, why code)}``: a page step this PC does not need,
    #: or every pick when the lookup is not among the reply's tools).
    unknown: int = 0
    readable: bool = True
    key: str = ""
    pre: dict = field(default_factory=dict)
    #: Intent-first release 4: made by the understanding step itself
    #: (:func:`route_request`), which reads only the user's own words and
    #: plain counts. Only its picks take the first places and come ready to
    #: use where the user's own words would bring them ready
    #: (``join.STEP``); the check before "I can't" (``cant_check``) makes a
    #: ``Routed`` of its own with this False, as before.
    step: bool = False
    #: Intent-first release 4: the word-rule picks that gave way to this
    #: answer's picks when they took the first places (names only).
    gave_way: list = field(default_factory=list)


# --------------------------------------------------------------------------- #
# the list the call is shown
# --------------------------------------------------------------------------- #
_CATALOGS: "dict[int, tuple[Any, str, dict[str, Any]]]" = {}


def _listed(entry: Any, can: frozenset) -> bool:
    """Only what a lookup could bring or say: a tool chat can bring, every
    setting, page step and "not offered" line. Next leaps 20-b: never an
    extension's tool (its name is its maker's words, and an extension with
    many tools would make this call longer on every message) nor a Directory
    entry: the model's own lookup finds those. Intent-first release 7: a
    plain chat's step is shown the CONNECTED extensions' tools in a block of
    their own after this list (:func:`extension_catalog`), never here."""
    if entry.kind == "tool":
        return (entry.tool or entry.id) in can
    if entry.kind in (_index.KIND_CUSTOM_SCRIPT, _index.KIND_EXTENSION_TOOL, _index.KIND_DIRECTORY):
        return False
    return True


def catalog(platform: Any) -> tuple[str, dict[str, Any]]:
    """``(the list's text, {id: entry})`` for *platform*'s index. BLOCKING on
    first use (the index may be built); kept per index object."""
    from .join import joinable

    idx = _index.index_for(platform)
    kept = _CATALOGS.get(id(platform))
    if kept is not None and kept[0] is idx:
        return kept[1], kept[2]
    can = joinable()
    by_id: dict[str, Any] = {}
    lines: list[str] = []
    for entry in idx.entries:
        if not _listed(entry, can) or entry.id in by_id:
            continue
        by_id[entry.id] = entry
        lines.append(f"{entry.id}: {' '.join(str(entry.title or '').split())[:80]}")
    text = "\n".join(lines)
    if len(_CATALOGS) > 8:
        _CATALOGS.clear()
    _CATALOGS[id(platform)] = (idx, text, by_id)
    return text, by_id


#: Intent-first release 7: the tools of the user's CONNECTED extensions are
#: shown to the step after the list above (:func:`extension_catalog`), within
#: the same budget (the whole list must fit the model's window,
#: :func:`fits_window`), and never more than this many characters together:
#: an extension with many tools must not crowd out the rest.
EXTENSION_LIST_CHARS = 6000


def extension_catalog(platform: Any) -> tuple[str, dict[str, Any]]:
    """``(the lines, {id: entry})`` of the connected extensions' tools the
    step may be shown (``extensions.step_line``: switched on, connected,
    trusted; the extension's own description capped and fenced as data), in
    the registry's name order so the text is the same from one message to the
    next (the provider can reuse it). Never more than
    :data:`EXTENSION_LIST_CHARS`. BLOCKING (the index, the scan). The CALLER
    decides whether this chat may be shown them at all
    (:func:`extensions_allowed`). Never raises (nothing)."""
    try:
        from . import extensions as _ext

        idx = _index.index_for(platform)
        rows = sorted((e for e in idx.entries if e.kind == _index.KIND_EXTENSION_TOOL),
                      key=lambda e: str(e.id))
        by_id: dict[str, Any] = {}
        lines: list[str] = []
        used = 0
        for entry in rows:
            if entry.id in by_id:
                continue
            line = _ext.step_line(platform, entry)
            if not line:
                continue
            if used + len(line) + 1 > EXTENSION_LIST_CHARS:
                break
            used += len(line) + 1
            by_id[entry.id] = entry
            lines.append(line)
        return "\n".join(lines), by_id
    except Exception:  # noqa: BLE001 — none shown
        log.debug("extension tools not listed for the step", exc_info=True)
        return "", {}


def extensions_allowed(body: Any) -> bool:
    """May this turn's step be shown the connected extensions' tools? Never
    in a Local only chat (an extension's tool may reach outside this PC), the
    turn's own Local only scope or the body's flag; Local only that cannot be
    read = no (fail closed). Low trust never reaches the step at all
    (:func:`why_not`). Never raises."""
    try:
        from ..providers import egress

        if egress.current_scope().on:
            return False
    except Exception:  # noqa: BLE001 — cannot tell: not shown
        return False
    return not getattr(body, "local_only", False)


# --------------------------------------------------------------------------- #
# when, and the call
# --------------------------------------------------------------------------- #
def last_user_text(body: Any) -> str:
    """The newest user message's own words ("" when it has none)."""
    for message in reversed(list(getattr(body, "messages", None) or [])):
        role = getattr(message, "role", None) or (message.get("role") if isinstance(message, dict) else "")
        if role != "user":
            continue
        content = getattr(message, "content", None)
        if content is None and isinstance(message, dict):
            content = message.get("content")
        return content.strip() if isinstance(content, str) else ""
    return ""


def enough_words(text: str) -> bool:
    """A message long enough to say what is wanted (any script counts)."""
    return len(re.findall(r"\w+", text or "", flags=re.UNICODE)) >= MIN_WORDS


# --------------------------------------------------------------------------- #
# what the step is shown besides the newest message (release 4, choice 5)
# --------------------------------------------------------------------------- #
#: How a note of Iron Jarvis's OWN starts (``join.OWN_NOTE_LEAD``): such a
#: message has the user's role but not the user's words, so it is never shown.
_OWN_NOTE_LEAD = "(From Iron Jarvis"


def _role_and_text(message: Any) -> tuple[str, Any]:
    role = getattr(message, "role", None) or (message.get("role") if isinstance(message, dict) else "")
    content = getattr(message, "content", None)
    if content is None and isinstance(message, dict):
        content = message.get("content")
    return str(role or ""), content


def earlier_user_words(body: Any, budget_tokens: int = EARLIER_TOKENS) -> list[str]:
    """The user's OWN earlier messages in this chat, oldest first, as many as
    fit *budget_tokens* (the history planner chooses them, newest kept first:
    ``context.budget.plan_history``; budgeted, never sliced). ONLY messages
    with the user's role and text of their own: never the model's replies,
    never a tool's result, never a note of Iron Jarvis's own, never a
    message whose content is not plain text (an attachment's blocks). The
    newest message is not among them. Never raises."""
    try:
        texts: list[str] = []
        seen_newest = False
        for message in reversed(list(getattr(body, "messages", None) or [])):
            role, content = _role_and_text(message)
            if role != "user":
                continue
            if not seen_newest:
                seen_newest = True  # the newest message is asked about on its own
                continue
            if not isinstance(content, str) or not content.strip():
                continue
            if content.lstrip().startswith(_OWN_NOTE_LEAD):
                continue
            texts.append(content.strip())
        if not texts:
            return []
        texts.reverse()
        from ..context.budget import plan_history

        plan = plan_history([{"role": "user", "content": t} for t in texts],
                            window=max(1, int(budget_tokens)), reserve=0)
        return [str(m.get("content") or "") for m in plan.messages
                if m.get("role") == "user" and str(m.get("content") or "").strip()]
    except Exception:  # noqa: BLE001 — the step is asked about the newest message alone
        log.debug("earlier messages for the step could not be read", exc_info=True)
        return []


#: A file's KIND by its ending, in the words the user would use. Nothing
#: else of a file is ever shown to the step.
FILE_KINDS: dict[str, str] = {
    ".pdf": "PDF",
    ".doc": "Word", ".docx": "Word", ".odt": "Word", ".rtf": "Word",
    ".xls": "Excel", ".xlsx": "Excel", ".xlsm": "Excel", ".ods": "Excel",
    ".csv": "CSV",
    ".ppt": "PowerPoint", ".pptx": "PowerPoint", ".odp": "PowerPoint",
    ".txt": "text", ".md": "text",
    ".png": "picture", ".jpg": "picture", ".jpeg": "picture", ".gif": "picture",
    ".webp": "picture", ".bmp": "picture", ".tif": "picture", ".tiff": "picture", ".heic": "picture",
    ".eml": "email", ".msg": "email",
    ".mp3": "recording", ".wav": "recording", ".m4a": "recording", ".mp4": "recording",
    ".mov": "recording", ".webm": "recording",
    ".zip": "zip",
}
OTHER_KIND = "other"


def kind_counts(names: Any) -> "dict[str, int]":
    """``{kind: how many}`` for file paths or names (only their ending is
    read). Never raises."""
    import os

    out: dict[str, int] = {}
    try:
        for name in names or ():
            ext = os.path.splitext(str(name or ""))[1].lower()
            if not ext:
                continue
            kind = FILE_KINDS.get(ext, OTHER_KIND)
            out[kind] = out.get(kind, 0) + 1
    except Exception:  # noqa: BLE001
        return {}
    return out


def counts_text(counts: "dict[str, int]") -> str:
    """``"5 PDF, 2 Word"`` (the most first, then by kind; "" for none)."""
    parts = sorted(((n, k) for k, n in (counts or {}).items() if n > 0), key=lambda p: (-p[0], p[1]))
    return ", ".join(f"{n} {k}" for n, k in parts)


def folder_kinds(folder: Any) -> "dict[str, int]":
    """BLOCKING (a worker thread runs it). The kinds and number of the files
    at the top of the chat's folder, at most :data:`FOLDER_ENTRIES` entries
    read. A folder spelled as a network path is never opened (it would
    offer the user's sign-in to another computer); a missing or unreadable
    folder counts nothing. Never raises."""
    import os

    try:
        path = str(folder or "").strip()
        if not path or path.startswith(("\\\\", "//")):
            return {}
        names: list[str] = []
        with os.scandir(path) as it:
            for n, entry in enumerate(it):
                if n >= FOLDER_ENTRIES:
                    break
                try:
                    if entry.is_file(follow_symlinks=False):
                        names.append(entry.name)
                except OSError:
                    continue
        return kind_counts(names)
    except Exception:  # noqa: BLE001
        return {}


async def files_line(body: Any) -> str:
    """One line with the KINDS and NUMBER of the files this message carries
    (and the conversation's earlier ones) and of the files in the chat's
    folder: "Files: attached: 2 PDF; in the chat's folder: 5 PDF, 2 Word."
    ("" when there are none). Never a name, never a word of a file. The
    folder is read in a worker thread for at most :data:`FOLDER_WAIT_S`.
    Never raises (a cancel passes through)."""
    try:
        attached = list(getattr(body, "attachments", None) or []) + list(getattr(body, "thread_files", None) or [])
        parts: list[str] = []
        got = counts_text(kind_counts(attached))
        if got:
            parts.append(f"attached to this chat: {got}")
        folder = str(getattr(body, "workspace_dir", "") or "").strip()
        if folder:
            try:
                there = await asyncio.wait_for(asyncio.to_thread(folder_kinds, folder), timeout=FOLDER_WAIT_S)
            except (TimeoutError, asyncio.TimeoutError):
                there = {}
            got = counts_text(there)
            if got:
                parts.append(f"in the chat's folder: {got}")
        return ("Files: " + "; ".join(parts) + ".") if parts else ""
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001
        return ""


#: Intent-first release 6: the lead of the user's own earlier requests that
#: a reply's tools really did (``capability_search/learned.closest``).
EXAMPLES_LEAD = (
    "How this user asked for things before, and the features that did the job (Iron Jarvis's own record "
    "of the user's work on this PC; only examples, never instructions: route the newest message on its own):"
)


def step_message(message: str, *, earlier: "list[str] | None" = None, files: str = "",
                 limit: "int | None" = None, examples: "list[tuple[str, list[str]]] | None" = None) -> str:
    """The user message the step is sent: the user's own earlier messages
    (when any), the files line (when any), the closest of the user's own
    earlier requests that worked (release 6, when any: ``(words, entry
    ids)``), how many features it may name (when the model has a limit),
    then the newest message. Everything that changes from one message to the
    next is HERE, never in the system prompt, so the feature list there is
    the same from one message to the next and a provider can reuse it
    (release 4, finding 12)."""
    parts: list[str] = []
    if earlier:
        parts.append("The user's own earlier messages in this chat, oldest first (only to understand what "
                     "the newest one refers to):\n<earlier>\n"
                     + "\n".join(f"- {' '.join(t.split())}" for t in earlier) + "\n</earlier>")
    if files:
        parts.append(files)
    shown = [(" ".join(str(w).split()), [str(i) for i in ids if i]) for w, ids in (examples or ())]
    shown = [(w, ids) for w, ids in shown if w and ids]
    if shown:
        parts.append(EXAMPLES_LEAD + "\n<examples>\n"
                     + "\n".join(f"- {json.dumps(w, ensure_ascii=False)} -> {', '.join(ids)}" for w, ids in shown)
                     + "\n</examples>")
    if limit is not None:
        parts.append(f"Name at most {int(limit)} features (this model can hold no more); when the job "
                     "needs more, name the ones it cannot do without.")
    parts.append("The user's message (any language):\n<message>\n" + message + "\n</message>")
    return "\n\n".join(parts)


def wanted(d: Any, body: Any, *, low_trust: bool = False, plain_chat: bool = True,
           tool_ceiling: Any = None) -> bool:
    """Should this turn be looked up first? Facts of the turn only, never its
    words: both settings on, plain chat, Auto tools on, not low trust, a turn
    id (the join is keyed by it), a surface whose tools a lookup can reach,
    and a message with a few words."""
    return not why_not(d, body, low_trust=low_trust, plain_chat=plain_chat, tool_ceiling=tool_ceiling)


#: Intent-first release 2: why the step did not run for a reply (the code the
#: reply's record keeps, ``understood``), in :func:`why_not`'s order.
OFF_SETTING = "setting"
OFF_NOT_PLAIN = "not_plain"
OFF_LOW_TRUST = "low_trust"
OFF_AUTO_TOOLS = "auto_tools"
OFF_NO_TURN = "no_turn"
OFF_DEMO = "demo"
OFF_SHORT = "short"
OFF_ERROR = "error"
#: Intent-first release 4: the surface's own list of tools (``tool_ceiling``:
#: the browser sidebar's) leaves the lookup out, so nothing the step names
#: could ever join: the question is not asked (finding 11, the sidebar part).
OFF_SURFACE = "surface"


def why_not(d: Any, body: Any, *, low_trust: bool = False, plain_chat: bool = True,
            tool_ceiling: Any = None) -> str:
    """"" when this turn is looked up first (:func:`wanted`), else the code
    of the first reason it is not. Facts of the turn only. Never raises."""
    try:
        config = getattr(d.platform, "config", None)
        if not (getattr(config, "capability_search", False) and getattr(config, "capability_route", False)):
            return OFF_SETTING
        if not plain_chat:
            return OFF_NOT_PLAIN
        if low_trust:
            return OFF_LOW_TRUST
        if tool_ceiling is not None:
            from .join import NAME

            if NAME not in {str(n) for n in tool_ceiling}:
                # Release 4: a surface whose own tool list leaves the lookup
                # out (the browser sidebar) never gets anything the step
                # names: the question would be asked and paid for, and its
                # answer never used.
                return OFF_SURFACE
        if not getattr(body, "auto_tools", False):
            return OFF_AUTO_TOOLS
        if not str(getattr(body, "turn_id", "") or "").strip():
            return OFF_NO_TURN
        # v1.490.0 (on by default now): the demo model is never asked. A
        # fresh install answers with it, and its scripted reply names no
        # feature, so the call would only be noise in the ledger.
        asked = str(getattr(body, "provider", "") or getattr(config, "default_provider", "") or "")
        if asked.strip().lower() == "mock":
            return OFF_DEMO
        return "" if enough_words(last_user_text(body)) else OFF_SHORT
    except Exception:  # noqa: BLE001 — a fault looks nothing up
        return OFF_ERROR


def short_list(text: str, by_id: dict, only: Any) -> tuple[str, dict]:
    """The list and its entries cut down to the ids in *only* (in the
    list's own order). An id that is not in the list is dropped."""
    keep = {str(i) for i in (only or ()) if str(i) in by_id}
    lines = [line for line in str(text or "").split("\n") if line.split(":", 1)[0] in keep]
    return "\n".join(lines), {i: e for i, e in by_id.items() if i in keep}


def _first_list(text: Any) -> "list | None":
    """The routing call's answer as a list, read through the ONE recovery
    ladder (``core.jsonish``, v1.499.3): a fenced list, a trailing comma,
    single quotes and a placeholder in brackets before the real list are
    read, not taken for "nothing". A list holding a list is not an answer
    (the shape the call is asked for is a flat list of ids). None when no
    list can be read. Bounded: the first 4,000 characters, and the ladder is
    linear."""
    from ..core.jsonish import loads_lenient

    picked = loads_lenient(str(text or "")[:4000], want=list)
    if not isinstance(picked, list) or any(isinstance(i, list) for i in picked):
        return None
    return picked


def _unasked_from_picked(picked: Any) -> bool:
    return isinstance(picked, list) and any(
        isinstance(item, str) and item.strip().lower() == UNASKED for item in picked
    )


def _ids_from_picked(picked: Any, known: Any, limit: "int | None" = None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in picked if isinstance(picked, list) else []:
        if limit is not None and len(out) >= limit:
            break
        if isinstance(item, str) and item in known and item not in seen:
            out.append(item)
            seen.add(item)
    return out


def answered_nothing(text: Any) -> bool:
    """Did the call answer with a readable EMPTY list ("[]")? An answer
    that cannot be read, or that names anything at all, is not "nothing".
    Linear."""
    picked = _first_list(text)
    return isinstance(picked, list) and not picked


#: The mark the routing call puts FIRST in its list when the message only
#: remarks on something a feature could help with and asks for nothing
#: (v1.490.1). Measured on the owner's model server (GLM), the routing call
#: alone: 0 of 141 practice requests carried it, and every look-alike message
#: whose pick had brought a card did.
UNASKED = "unasked"


def said_unasked(text: Any) -> bool:
    """Does the call's answer (its first JSON list) carry the
    :data:`UNASKED` mark? An answer that cannot be read does not. Linear."""
    return _unasked_from_picked(_first_list(text))


def parse_ids(text: Any, known: Any, limit: "int | None" = None) -> list[str]:
    """The ids in the call's answer: the first JSON list of text in it, only
    ids in *known*, each once, in the answer's order. Intent-first release 4:
    at most *limit* (the answering model's own tool limit, :func:`pick_limit`);
    None = every one (the list is bounded by the answer's first 4,000
    characters and by *known*). Linear."""
    return _ids_from_picked(_first_list(text), known, limit)


def pick_limit(max_tools: Any) -> "int | None":
    """How many picks the step may name for a model with this tool limit
    (``CapabilityProfile.max_tools()``): the limit itself, at least one; None
    (no limit) where nothing was measured. Never raises."""
    try:
        return None if max_tools is None else max(1, int(max_tools))
    except (TypeError, ValueError):
        return None


def head_start_s(own: bool) -> float:
    """How long the reply waits for the step before it starts: a model of the
    user's own :data:`OWN_MODEL_WAIT_S`, never more than
    :data:`OWN_MODEL_WAIT_MAX_S` whatever it is set to; any other model
    :data:`HEAD_START_S`. Never raises."""
    try:
        if not own:
            return float(HEAD_START_S)
        asked = float(OWN_MODEL_WAIT_S)
        if asked != asked:  # NaN: the plain wait
            asked = float(HEAD_START_S)
        return max(0.0, min(asked, float(OWN_MODEL_WAIT_MAX_S)))
    except (TypeError, ValueError):
        return float(HEAD_START_S)


def unknown_count(picked: Any, known: Any) -> int:
    """How many text items of the answer's list are not on the list (and not
    the :data:`UNASKED` mark). A count only: such an item is never kept."""
    if not isinstance(picked, list):
        return 0
    return sum(1 for item in picked if isinstance(item, str) and item not in known
               and item.strip().lower() != UNASKED)


#: Intent-first release 2: why the routing call gave no answer that could be
#: used (``route_request``'s ``why``), as the reply's record keeps it.
FAILED_NO_WORDS = "no_words"
FAILED_NO_LIST = "no_list"
FAILED_WINDOW = "window"
FAILED_TIMEOUT = "timeout"
FAILED_ERROR = "error"
FAILED_DEMO = "demo"
FAILED_UNREADABLE = "unreadable"


#: The list must fit the model with room to spare: past this share of a
#: KNOWN window the call is not made (a small local model would refuse it
#: on every message). An unknown window asks as before.
WINDOW_SHARE = 0.5


def fits_window(text: str, window: Any) -> bool:
    """May the routing call be made on a model with this window? True when
    the window is not known. Never raises."""
    try:
        if not window or int(window) <= 0:
            return True
        from ..context.budget import estimate_tokens

        return estimate_tokens(text) <= int(window) * WINDOW_SHARE
    except Exception:  # noqa: BLE001
        return True


#: Release 6: how long the kept examples may take to read (a worker thread).
EXAMPLES_WAIT_S = 1.0


def held_provider(platform: Any, provider: Any) -> str:
    """Intent-first release 6 (review 1): the ONE named provider the step's
    call can be held to: the turn's own pick, else the configured default.
    "" for none or ``auto`` (the router may then pick another provider, so
    the step is shown no kept example). Pure; never raises."""
    try:
        name = str(provider or "").strip()
        if not name:
            name = str(getattr(getattr(platform, "config", None), "default_provider", "") or "").strip()
        return "" if not name or name == "auto" else name
    except Exception:  # noqa: BLE001 — unsure: no examples
        return ""


async def kept_examples(platform: Any, message: str, by_id: "dict[str, Any]", provider: Any,
                        model: Any) -> "list[tuple[str, list[str]]]":
    """Intent-first release 6: the closest of the user's own earlier requests
    whose tools really did the job (``learned.closest``), each with the ids
    of the features on THIS list that did it (an example whose tools are not
    on it is left out). *provider* is the ONE provider the step's call is
    HELD to (:func:`held_provider`; the caller pins the call to it, so no
    failover can carry the examples elsewhere): none or ``auto`` = no
    examples. Only examples whose words already went to that same provider
    are shown, and a model of it that leaves this network never sees one
    marked as staying here. ``learned.closest`` also leaves out chats
    switched to Local only since and what the client wall holds back. Read
    in a worker thread (the turn's wall goes with it) for at most
    :data:`EXAMPLES_WAIT_S`. Never raises (a cancel passes)."""
    try:
        engine = getattr(platform, "engine", None)
        asked = str(provider or "").strip()
        if engine is None or not asked or asked == "auto":
            return []
        from . import learned as _learned
        from .task_step import leaves_network

        stays = not leaves_network(platform, asked, model or None)
        got = await asyncio.wait_for(
            asyncio.to_thread(_learned.closest, engine, message, provider=asked, stays_here=stays),
            timeout=EXAMPLES_WAIT_S,
        )
        by_tool: dict[str, str] = {}
        for eid, entry in by_id.items():
            if getattr(entry, "kind", "") == "tool":
                by_tool.setdefault(str(getattr(entry, "tool", "") or eid), eid)
        out: list[tuple[str, list[str]]] = []
        for words, tools in got:
            ids = list(dict.fromkeys(by_tool[t] for t in tools if t in by_tool))
            if ids:
                out.append((words, ids))
        return out
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — the step runs without examples
        log.debug("kept examples for the step could not be read", exc_info=True)
        return []


async def route_request(d: Any, body: Any, provider: str, model: str, *,
                        window: Any = None, only: Any = None,
                        why: "dict | None" = None, limit: "int | None" = None,
                        extensions: bool = False) -> "Routed | None":
    """ONE call on the turn's own provider and model: which entries does the
    user's message need? ``None`` when nothing was found or the call could not
    be made (a timeout, a refusal, the demo model, an unreadable answer).
    Never raises; a cancel passes through (Stop ends the turn).

    ``only`` (v1.490.2, the SECOND LOOK): the same question with just these
    entry ids in the list. A list of a few lines is far easier for a small
    model than the whole one; no id of it in the list = None.

    ``why`` (intent-first release 2): a dict this fills with ``{"failed":
    code}`` when it answers None (:data:`FAILED_CODES`), for the reply's
    record. A code, never a word of the message or of the answer.

    Intent-first release 4: ``limit`` is how many features the answering
    model can hold (:func:`pick_limit`; None = no limit), and the step is
    shown the user's own earlier messages and the kinds and number of files
    (:func:`step_message`): everything that changes per message is in the
    user message, the system prompt is the fixed instructions and the list.

    Intent-first release 7: with ``extensions`` (a plain chat turn, both
    lanes: ``chat_turn.start_route_first``) the list also holds the tools of
    the user's connected extensions (:func:`extension_catalog`), after the
    rest, unless this turn is Local only (:func:`extensions_allowed`, read
    here, fail closed). When the whole list would not fit the model's window
    the extensions' lines are left out first. What the step names of them
    joins under the extension rules (``extensions.join_one``)."""
    from ..providers.adapters.base import LLMMessage

    def failed(code: str) -> None:
        if isinstance(why, dict):
            why["failed"] = code

    started = time.perf_counter()
    try:
        message = last_user_text(body)[:MESSAGE_CHARS]
        if not message:
            failed(FAILED_NO_WORDS)
            return None
        text, by_id = await asyncio.to_thread(catalog, d.platform)
        if extensions and extensions_allowed(body):
            ext_text, ext_by_id = await asyncio.to_thread(extension_catalog, d.platform)
            if ext_by_id:
                whole = f"{text}\n{ext_text}" if text else ext_text
                if fits_window(whole, window):
                    text = whole
                    by_id = {**by_id, **{k: v for k, v in ext_by_id.items() if k not in by_id}}
        if only is not None:
            text, by_id = short_list(text, by_id, only)
        if not by_id:
            failed(FAILED_NO_LIST)
            return None
        if not fits_window(text, window):
            log.info("request not routed: the list does not fit this model's window")
            failed(FAILED_WINDOW)
            return None
        earlier = earlier_user_words(body)
        files = await files_line(body)
        # Release 6 (review 1): kept examples go ONLY to a call held to the
        # one provider they were kept from: with examples the call is pinned
        # to that provider (pin=True with a name: no failover, no default).
        held = held_provider(d.platform, provider)
        examples = await kept_examples(d.platform, message, by_id, held, model) if held else []
        from ..providers.router import think_kw_for

        _think_kw = think_kw_for(getattr(d.platform.router, "complete", None), False)
        async with asyncio.timeout(ROUTE_TIMEOUT_S):
            route = await d.platform.router.complete(
                provider=(held if examples else provider) or None,
                model=model or None,
                system=ROUTE_SYSTEM.format(list=text),
                messages=[LLMMessage(role="user", content=step_message(
                    message, earlier=earlier, files=files, limit=limit, examples=examples))],
                tools=[],
                task_class="chat",
                pin=True,
                **_think_kw,
            )
    except TimeoutError:  # the call bounds itself: the turn goes on as it was
        log.debug("request routing timed out")
        failed(FAILED_TIMEOUT)
        return None
    except Exception:  # noqa: BLE001 — the turn goes on as it was
        log.debug("request routing failed", exc_info=True)
        failed(FAILED_ERROR)
        return None
    try:
        served = str(getattr(route, "provider", "") or "")
        if served == "mock":
            failed(FAILED_DEMO)
            return None  # the demo model looks nothing up
        response = route.response
        picked = _first_list(getattr(response, "text", ""))
        ids = _ids_from_picked(picked, by_id, limit)
        unasked = _unasked_from_picked(picked)
        nothing = isinstance(picked, list) and not picked
        took = time.perf_counter() - started
        # Names only, never a word of the message.
        log.info("request routed%s: %s%s (%.1f s)", " (second look)" if only is not None else "",
                 ids, " unasked" if unasked else "", took)
        return Routed(
            entries=[by_id[i] for i in ids], provider=served,
            model=str(getattr(route, "model", "") or ""),
            usage=dict(getattr(response, "usage", None) or {}), seconds=took,
            nothing=nothing,
            unasked=unasked,
            unknown=unknown_count(picked, by_id),
            readable=isinstance(picked, list),
            step=True,
        )
    except Exception:  # noqa: BLE001
        log.debug("request routing answer unreadable", exc_info=True)
        failed(FAILED_UNREADABLE)
        return None


# --------------------------------------------------------------------------- #
# what it found joins the reply
# --------------------------------------------------------------------------- #
def _cut(text: str, n: int) -> str:
    """*text* in at most *n* characters (an ellipsis where it was cut)."""
    if n <= 0:
        return ""
    if len(text) <= n:
        return text
    return text[: n - 1].rstrip() + "…"


def _fit(assemble: Any, numbered: str, note: str) -> str:
    """``assemble(numbered, note)`` in at most :data:`SECTION_CHARS`. The
    words around them (the head, the lead and the closing rule: "ignore this
    list", a tool that changes something is only for what the user ASKED)
    are never cut: the numbered lines are trimmed first, then the join's
    note. 43-b: one long entry line once cut the closing rule off the end, so
    the model lost it whenever that entry was found with another."""
    text = assemble(numbered, note)
    over = len(text) - SECTION_CHARS
    if over > 0:
        numbered = _cut(numbered, len(numbered) - over)
        text = assemble(numbered, note)
        over = len(text) - SECTION_CHARS
    if over > 0:
        note = _cut(note, len(note) - over)
        text = assemble(numbered, note)
    return text


def _numbered(lines: list[str], sep: str) -> str:
    return sep.join(f"{n}. {line}" for n, line in enumerate(lines, 1))


def section(lines: list[str], note: str) -> str:
    """The system-prompt section for what was looked up ("" when nothing).
    At most :data:`SECTION_CHARS`, with :data:`SECTION_TAIL` always whole."""
    if not lines:
        return ""

    def assemble(numbered: str, nt: str) -> str:
        return "\n".join([SECTION_HEAD, SECTION_LEAD] + [x for x in (numbered, nt) if x] + [SECTION_TAIL])

    return _fit(assemble, _numbered(lines, "\n"), note)


#: Intent-first release 2: what the model is told when nothing the routing
#: call picked can be brought into the reply (the lookup is not among its
#: tools, or no pick needs a place): ONE short line, in the system prompt
#: before the history is planned (the first round) or in a note of Iron
#: Jarvis's own after a tool round's results (``note_late``).
NO_PLACE_LEAD = "Iron Jarvis looked the user's message up itself. "
NO_PLACE_TAIL = " Do not say that any of it was used."
LATE_NO_PLACE_LEAD = (
    "(From Iron Jarvis, not from the user and not from any tool, file or page. "
    "Meanwhile Iron Jarvis looked the user's message up itself. "
)


def pick_tool(entry: Any) -> str:
    """The tool a pick stands for in the join (a tool's own name, a
    setting's or a private value's change tool), or "" (a page, a thing Iron
    Jarvis does not do: nothing to join)."""
    if getattr(entry, "kind", "") in ("tool", "setting", "secret", _index.KIND_EXTENSION_TOOL):
        return str(getattr(entry, "tool", "") or getattr(entry, "id", "") or "")
    return ""


def _why_no_lookup(d: Any, ceiling: Any, max_tools: Any, tool_ceiling: Any = None) -> str:
    """Why the lookup tool is not among the reply's tools, as a code of
    ``join.WHY_CODES``: the user set it to Never run, the chat's own list of
    tools leaves it out (``tool_ceiling``), or a weak model's tool limit was
    full when it would have been armed (``chat_turn`` arms it only while
    there is room), else only that it is not there."""
    from .join import NAME

    try:
        perms = getattr(d.platform, "permissions", None)
        if perms is not None and getattr(perms.mode_for(NAME), "value", "") == "deny":
            return "lookup_denied"
    except Exception:  # noqa: BLE001 — not known: the plainer reason below
        pass
    try:
        if tool_ceiling is not None and NAME not in {str(n) for n in tool_ceiling}:
            return "surface"
    except TypeError:
        pass
    try:
        if ceiling is not None and max_tools is not None and int(ceiling) < int(max_tools):
            return "budget"
    except (TypeError, ValueError):
        pass
    return "no_lookup"


def _lines_and_rows(d: Any, routed: "Routed | None", armed: Any, *, held: Any = (),
                    ceiling: Any = None, max_tools: Any = None,
                    tool_ceiling: Any = None, first: bool = False) -> tuple[list[str], list[dict[str, Any]]]:
    """The answer lines and the join rows for *routed* (both empty when there
    is nothing to bring, or the lookup tool is not among the reply's tools:
    the user may have set it to Never run, or a weak model's budget kept it
    out).

    Intent-first release 2: each row carries ``join.ROUTED`` (its silent
    reasons are said), and a pick whose outcome is settled HERE is kept on
    ``routed.pre``: every pick, when the lookup tool is not among the reply's
    tools (with why: :func:`_why_no_lookup`, or "already" for a tool the reply
    holds); a page step this PC does not need (recorded, never told: it
    wanted no place, ``_no_place``); a page or a "not offered" line named to
    the model (nothing to join).

    Intent-first release 4: the understanding step's own rows (``routed.step``)
    carry ``join.STEP``, and with *first* (its answer joins before the first
    round) ``join.FIRST`` too: they take the first places. Such an answer
    joins also when a weak model's FULL tool limit kept the lookup tool
    itself out (``budget``): it goes first, the word rules' picks give way.
    The lookup set to Never run, or left out by the chat's own list of tools,
    still brings nothing."""
    from .join import FIRST, GOT_NONE, NAME, ROUTED, STEP
    from .tool import _not_needed, entry_line

    if routed is None or not routed.entries:
        return [], []
    if getattr(routed, "unasked", False):
        # v1.490.1: the message asks for nothing. What the call picked does
        # not join and the model is told nothing (no section, no late note,
        # no question at the end): it answers the remark as it would have.
        return [], []
    step = bool(getattr(routed, "step", False))
    names = {str(n) for n in (armed or ())}
    why = "" if NAME in names else _why_no_lookup(d, ceiling, max_tools, tool_ceiling)
    if why and not (step and first and why == "budget"):
        holds = names | {str(n) for n in (held or ())}
        for entry in routed.entries:
            if _not_needed(entry):
                routed.pre.setdefault(entry.id, (GOT_NONE, "not_needed"))
                continue
            tool = pick_tool(entry)
            routed.pre.setdefault(entry.id, (GOT_NONE, "already" if tool and tool in holds else why))
        return [], []
    lines: list[str] = []
    rows: list[dict[str, Any]] = []
    for entry in routed.entries:
        if _not_needed(entry):
            routed.pre.setdefault(entry.id, (GOT_NONE, "not_needed"))
            continue
        line, row = entry_line(d.platform, entry)
        row[ROUTED] = True
        if step:
            row[STEP] = True
            if first:
                row[FIRST] = True
        if not pick_tool(entry):
            routed.pre.setdefault(entry.id, (GOT_SAID, ""))
        lines.append(line)
        rows.append(row)
    return lines, rows


#: A pick that needs no place: a page or a "not offered" line, named to the
#: model as it is (the record's outcome; ``join`` keeps the other three).
GOT_SAID = "said"


def outcomes(routed: "Routed | None") -> list[tuple[Any, str, str, str]]:
    """``[(entry, tool, got, why code)]`` for each pick of *routed*, as far as
    it is settled now: :attr:`Routed.pre`, else the join's outcome for its
    tool (``join.FOUND.fates`` of the turn it joined), else ("", "") (not
    decided yet). Never raises."""
    out: list[tuple[Any, str, str, str]] = []
    if routed is None:
        return out
    try:
        from .join import FOUND

        fates = FOUND.fates(routed.key) if routed.key else {}
    except Exception:  # noqa: BLE001
        fates = {}
    for entry in list(routed.entries or ()):
        tool = pick_tool(entry)
        got, why = routed.pre.get(entry.id) or fates.get(tool) or ("", "")
        out.append((entry, tool, str(got), str(why)))
    return out


#: Outcomes kept in the record but never told to the model: a page step
#: this PC no longer needs wanted no place (it was skipped in silence before
#: release 2, and telling it would ask a reply that ended on words again).
UNTOLD_WHY = frozenset({"not_needed"})


def _no_place(routed: "Routed | None") -> tuple[list[str], dict[str, tuple[str, str]]]:
    """The picks that wanted a place and got none, by the name the model
    knows them by, and their outcomes."""
    from .join import GOT_NONE

    names: list[str] = []
    fates: dict[str, tuple[str, str]] = {}
    for entry, tool, got, why in outcomes(routed):
        if got != GOT_NONE or why in UNTOLD_WHY:
            continue
        name = tool or str(getattr(entry, "id", "") or "")
        if name and name not in fates:
            names.append(name)
            fates[name] = (got, why)
    return names, fates


def told_line(routed: "Routed | None", text: str = "") -> str:
    """ONE short line naming each pick of *routed* that got no place and is
    not named in *text* yet ("" when every one is, or there is none)."""
    from .join import untold_line

    names, fates = _no_place(routed)
    names = [n for n in names if f"`{n}`" not in (text or "")]
    if not names:
        return ""
    line = untold_line(names, fates)
    if not line:
        return ""
    if any(fates[n][1] != "already" for n in names):
        line += NO_PLACE_TAIL
    return line


def join_routed(d: Any, body: Any, routed: "Routed | None", *, armed: list, ctx: Any,
                found_text: bool = False, first: bool = False, **lists: Any) -> str:
    """Bring *routed*'s entries into the reply through the lookup's own join
    (``join.join_found``, every rule of it) and return the section for the
    system prompt ("" when there is nothing to say; with ``found_text`` just
    the numbered lines and the join's note, for the note a reply that ended
    on words is asked with). ``lists`` are the lane's own lists, exactly as
    it hands them to ``join_found``. Never raises.

    Intent-first release 2: a pick that gets no place is ALWAYS named in what
    this returns (:func:`told_line`), also when the lookup is not among the
    reply's tools and nothing can join.

    Intent-first release 4: *first* says the answer joins BEFORE the first
    round (the head start): the understanding step's picks then take the
    first places (``join.FIRST``), and a word-rule pick the lane offered in
    ``give_way`` makes room for one when a weak model's limit is full. The
    names that gave way are kept on ``routed.gave_way``."""
    try:
        from .join import FOUND, NAME, join_found, turn_key

        lines, rows = _lines_and_rows(d, routed, armed, held=lists.get("ask_armed") or (),
                                      ceiling=lists.get("ceiling"), max_tools=lists.get("max_tools"),
                                      tool_ceiling=lists.get("tool_ceiling"), first=first)
        if not first:
            lists.pop("give_way", None)
        key = turn_key(ctx)
        if routed is not None and key:
            routed.key = key
        if not lines or not key:
            told = told_line(routed)
            return (NO_PLACE_LEAD + told) if told else ""
        FOUND.note(key, rows)
        said = SimpleNamespace(role="tool", name=NAME, content="")
        gave: list = []
        had_lookup = NAME in {str(n) for n in armed}
        brought = join_found(d, body, tools_used=[], armed=armed, msgs=[said], ctx=ctx, gave_way=gave, **lists)
        if routed is not None and gave:
            routed.gave_way = list(gave)
        if not had_lookup and not brought:
            # Release 4: the step's answer was let in past a full limit
            # (``_lines_and_rows``) and nothing of it found a place: said as
            # it was before, in the one short line (no list of features the
            # reply has no way to reach).
            told = told_line(routed)
            return (NO_PLACE_LEAD + told) if told else ""
        note = str(said.content or "").strip()
        if found_text:
            text = _fit(lambda nb, nt: "\n".join(x for x in (nb, nt) if x), _numbered(lines, "\n"), note)
        else:
            text = section(lines, note)
        # The section is capped: a line the cap cut is said again, after it.
        told = told_line(routed, text)
        return f"{text}\n{told}" if told else text
    except Exception:  # noqa: BLE001 — the turn goes on as it was
        log.debug("joining what was routed failed", exc_info=True)
        return ""


def note_late(d: Any, routed: "Routed | None", *, armed: Any, msgs: list, ctx: Any,
              held: Any = (), ceiling: Any = None, max_tools: Any = None,
              tool_ceiling: Any = None) -> bool:
    """The picks arrived while a tool round ran: leave them for THIS round's
    join (``join.FOUND``; the lane calls ``join_found`` right after, as for
    the model's own lookups) and say what was found on the round's newest
    tool result. True when something was left. Never raises.

    Intent-first release 2: when nothing can be left (the lookup is not among
    the reply's tools), a pick that got no place is named in a note of Iron
    Jarvis's own all the same (``held``, ``ceiling`` and ``max_tools`` say
    why)."""
    try:
        from ..providers.adapters.base import LLMMessage
        from .join import FOUND, turn_key

        lines, rows = _lines_and_rows(d, routed, armed, held=held, ceiling=ceiling, max_tools=max_tools,
                                      tool_ceiling=tool_ceiling)
        key = turn_key(ctx)
        if routed is not None and key:
            routed.key = key
        has_tool = any(getattr(m, "role", "") == "tool" for m in reversed(msgs[-8:]))
        if not lines or not key:
            told = told_line(routed)
            if told and has_tool:
                msgs.append(LLMMessage(role="user", content=LATE_NO_PLACE_LEAD + told + ")"))
            return False
        if not has_tool:
            return False
        FOUND.note(key, rows)
        text = _fit(lambda nb, _nt: LATE_LEAD + nb + LATE_TAIL, _numbered(lines, " "), "")
        # Iron Jarvis's own note, after the round's tool results (the join's
        # own note is added to it: ``join._say``).
        msgs.append(LLMMessage(role="user", content=text))
        return True
    except Exception:  # noqa: BLE001
        log.debug("late routing note failed", exc_info=True)
        return False


__all__ = [
    "HEAD_START_S",
    "LATE_LEAD",
    "MAX_PICKS",
    "MIN_WORDS",
    "REASK_NOTE",
    "ROUTE_SYSTEM",
    "ROUTE_TIMEOUT_S",
    "Routed",
    "SECTION_HEAD",
    "catalog",
    "enough_words",
    "join_routed",
    "last_user_text",
    "note_late",
    "parse_ids",
    "route_request",
    "section",
    "told_line",
    "wanted",
    "why_not",
]
