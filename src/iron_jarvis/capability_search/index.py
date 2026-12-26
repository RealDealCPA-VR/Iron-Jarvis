"""THE CAPABILITY INDEX (capability search plan, Phase 1).

Which tools a chat reply gets is decided before the model answers, by
matching the user's words against hand-written patterns. Measured on wording
nobody wrote a pattern for (``tests/test_capability_reach_v1478.py``), those
patterns reach the right tool on 50 of 164 requests. This module is the other
way in: ONE index of everything Iron Jarvis can do, which the model searches
in its own words (``capability_search/tool.py``).

An entry is built ONLY from text the product already has:

* a built-in tool: its name, the approval card's words for it
  (``agents/mission.card_words``) and its own description;
* a setting: the schema row's label, other names, help and choices
  (``settings/schema``);
* a step that needs a page, and a thing Iron Jarvis does not offer: the
  sentence ``daemon/page_doors`` already holds for it;
* a page of the dashboard (v1.506.0, north-star plan 6.1): its name, address
  and sentence from the ONE page table, ``daemon/pages.py``. Such an entry is
  a "page" with ``place`` set; a lookup that returns it near the top leaves
  its door for the reply (``join.FOUND.note_pages``).

No hand-written synonym list lives here, on purpose: the index must not
become a second set of word tables. A gap is closed by improving the text
the entry is built from (a tool's description, a setting's help).

EVERYDAY PHRASINGS (v1.482.0, ``phrasings.py``): people do not use the
product's own words ("a helper" for an agent, "stop asking me" for the
approvals setting). Each entry also carries eight short ways a non-technical
person might ask for it, written by a model from THAT ENTRY'S OWN TEXT and
nothing else (``scripts/gen_capability_phrasings.py``; never from a request
set, never edited by hand because a request misses: regenerate the entry).
They are search words only: no answer line ever shows them. Measured on a
development set written for it (612 requests): the right entry among the
first five 70.8% -> 86.3%, and 94.1% with the lookup's "two other ways to
name it" (``tool.py``).

NEVER in the index, because their words are someone else's:

* a user's own command tools. Those are registered under their PLAIN name
  (``custom:<name>`` is only their permission key), so they are left out by
  asking the registry which names are custom (``registry.custom_names()``),
  never by the shape of a name.

EXTENSIONS (next leaps 20-b, ``extensions.py``): a connected extension's
tools (``mcp__…``) are entries of their own kind, ``extension_tool``, found by
their name and by their description AFTER the scan a skill's description
gets (a flagged one leaves the entry its name only); their words are searched,
never quoted. The Directory's extensions that are not connected are entries of
kind ``directory``: a door to that extension's own Connect step, never a tool.
A word only a Directory entry knows is still a word nothing in Iron Jarvis
knows (:meth:`CapabilityIndex.unknown_words`): the Directory is what could be
added, not what Iron Jarvis does.

Search is word-ranked (BM25), deterministic and needs no model. Everything
here is pure and bounded. (The package is ``capability_search``; the
unrelated ``capability`` package holds skill and tool proposals.)
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from typing import Any

#: Tools a chat lookup never lists: they only mean something inside an agent
#: run or a coding session, or chat deliberately swaps them for another tool
#: (``secret_set``: a key never rides a tool argument in chat, so chat offers
#: ``config_secret``'s secure card in its place).
NOT_FOR_CHAT = frozenset({
    "find_capability", "app_tools_find", "ask_user", "exit_plan_mode", "plan_update", "notebook", "file_outline", "symbol_info",
    # Next leaps 41-b: only a task another computer sent asks it a question
    # (armed by the runtime for that run alone, ``agents/remote_ask``).
    "ask_sender",
    "worklist_add", "worklist_done", "worklist_next", "worklist_status",
    "blackboard_post", "blackboard_read", "message_agent", "consult", "ask_lead", "tell_team",
    # v1.805.0 (Native Swarm): armed ONLY inside Chat > Code turns with
    # team.mode == "swarm"; refuse outside an active Swarm session.
    "swarm_plan", "swarm_spawn", "swarm_post", "swarm_read", "swarm_wait", "swarm_merge", "swarm_retire",
    "capability_propose", "memory_propose", "secret_set",
    # Next leaps 12-a: coding work from the phone — armed only in the phone's
    # own chat turn by its door (``harness/phone_code.door_open``); anywhere
    # else it refuses, so a lookup never offers it.
    "code_start",
    # 12-b: the same door arms its list and its carry-on.
    "code_list", "code_carry_on",
    # The intelligence plan, release 8: it reads a long result kept for the
    # chat by a handle only that turn was given (``tools/kept_results``). A
    # lane arms it when a result is kept; nobody asks for it in words.
    "kept_result_read",
    # Next leaps 07-b: a recorded task runs only from its schedule's run
    # (``browser/replay.fire``); a chat asks for a schedule instead.
    "browser_replay",
    # Next leaps 35-c: the same for a task saved from a program's window
    # (``desktop/replay.fire``).
    "desktop_replay",
})

#: Tools that read and change nothing although they do not declare themselves
#: read-only (read from each one's own description).
READS_ONLY = frozenset({
    "app_search", "app_status", "browse", "computer_use_status", "file_search",
    "goal_list", "guide_read", "guide_search", "image_info", "integration_list",
    "list_agents", "memory_read", "memory_search", "recall", "recall_lessons",
    "schedule_list", "secret_list", "tool_list", "view_image", "web_extract", "web_fetch",
    "web_search",
})

#: The settings tool that changes a row of each tier (pinned equal to
#: ``settings/tools.TOOL_FOR_TIER``).
SETTING_TOOL = {
    "allow": "config_set",
    "ask": "config_change",
    "ask-floor": "config_change_protected",
}

#: A query is the model's own short description of a request.
QUERY_CHARS = 300
MAX_RESULTS = 8

#: v1.807.0 (P0-4): drop-in custom script tools (`<home>/custom-tools/`,
#: permission key `custom_script:*`), discovered safely with promptguard
#: scanning and ask-tier defaults unless pure read+readonly.
KIND_CUSTOM_SCRIPT = "custom_script"
#: Next leaps 20-b: a connected extension's tool, and a Directory extension
#: that is not connected. Last on a tie: Iron Jarvis's own entries first.
KIND_EXTENSION_TOOL = "extension_tool"
KIND_DIRECTORY = "directory"
KINDS = ("tool", "setting", "secret", "page", "not_offered", KIND_CUSTOM_SCRIPT, KIND_EXTENSION_TOOL, KIND_DIRECTORY)

_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset(
    "a an and are as at be by can do does for from has have how i if in into is it its "
    "me my of on or so that the their them then there this to up use used uses using "
    "was what when which who will with you your iron jarvis user users tool tools call "
    "calls called one only not no any all also each every more most must may never "
    "always than them these those own".split()
)


@dataclass(frozen=True)
class Capability:
    """One thing Iron Jarvis can do, or truly cannot."""

    kind: str
    id: str
    #: Plain words: "make an agent", "Text size".
    title: str
    #: The tool that does it ("" for a page step or a thing not offered).
    tool: str = ""
    #: Whether doing it changes something.
    changes: bool = False
    #: Where the user can do it by hand, when there is one place.
    href: str = ""
    #: The sentence to say, for a page step or a thing not offered.
    line: str = ""
    #: What the entry is found by.
    text: str = ""
    #: A setting some of whose values only the protected tool may set.
    protected: bool = False
    #: A setting's place on the Settings page, in the page's own words
    #: ("Settings › Appearance"; v1.490.4).
    where: str = ""
    #: v1.506.0 (north-star 6.1): a row of the page table (``daemon/pages``),
    #: kind "page"; its door is the table's, never built from the entry.
    place: bool = False
    #: Next leaps 20-b: the extension an ``extension_tool`` belongs to (its
    #: saved name), or a ``directory`` entry's catalog id.
    app: str = ""


def _stem(word: str) -> str:
    """One stem for a word and its everyday forms, so "setting" and
    "settings", "file" and "files", "change", "changes", "changed" and
    "changing" are the same search word. Every rule keeps at least three
    letters. Crude on purpose: it only has to be the SAME for both sides."""
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            word = word[: -len(suffix)]
            break
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


_STOP_STEMS = frozenset(_stem(w) for w in _STOP)


def tokens(text: Any) -> list[str]:
    """Search words of *text*: lower-cased, lightly stemmed, stop words
    dropped in every form ("call", "calls", "calling"). Linear in the text."""
    out = []
    for raw in _WORD.findall(str(text or "").lower()):
        if raw in _STOP:
            continue
        word = _stem(raw)
        if word not in _STOP_STEMS:
            out.append(word)
    return out


def has_search_words(query: Any) -> bool:
    """Is there anything in *query* to search with?"""
    return bool(tokens(str(query or "")[:QUERY_CHARS]))


_PARTS = re.compile(r"\s*/\s*")


def first_part(query: Any) -> str:
    """The request as the lookup named it first: *query* up to its first
    " / " (the tool asks for the request, then two other ways to name it)."""
    text = " ".join(str(query or "")[:QUERY_CHARS].split())
    return _PARTS.split(text, maxsplit=1)[0].strip()


#: The ways one query names its request that are read, at most (20-a).
PARTS_MAX = 6


def parts(query: Any) -> list[str]:
    """Every way *query* names its request (split at " / "), the empty ones
    left out, at most :data:`PARTS_MAX` (next leaps 20-a)."""
    text = " ".join(str(query or "")[:QUERY_CHARS].split())
    return [p.strip() for p in _PARTS.split(text) if p.strip()][:PARTS_MAX]


def _one_line(text: Any, cap: int) -> str:
    return " ".join(str(text or "").split())[:cap]


def _tool_entries(platform: Any) -> list[Capability]:
    from ..agents.mission import card_words
    from ..tools.base import Reversibility

    registry = platform.registry
    names = sorted(registry.names())
    # A user's own command tools, by the registry's own list of them.
    custom = set(registry.custom_names())
    out: list[Capability] = []
    for name in names:
        if name in NOT_FOR_CHAT or name in custom or name.startswith("mcp__") or ":" in name:
            continue
        tool = registry.get(name)
        if tool is None:
            continue
        title = card_words(name)
        rev = getattr(tool, "reversibility", Reversibility.IRREVERSIBLE)
        reads = name in READS_ONLY or rev in (Reversibility.READONLY, Reversibility.READONLY.value)
        description = _one_line(getattr(tool, "description", ""), 700)
        out.append(Capability(
            kind="tool", id=name, title=title, tool=name, changes=not reads,
            text=f"{name.replace('_', ' ')} {title} {description}",
        ))
    return out


def setting_place(row: Any) -> str:
    """Where *row* is on the Settings page, in the page's own words (v1.490.4):
    "Settings › Appearance", or "Settings › Connections, under Calendar" for a
    row in one of a section's own sub-headings. "" when the row's group is not
    one the page draws. The schema draws the page, so these are its names.

    Seen live: asked "where do I find the button to change the font", Jarvis
    read the lookup's line (a link and a key, `device.text_size`) and told the
    user to open "Settings → Device", a section that does not exist."""
    from ..settings import schema

    try:
        label = {g[0]: g[1] for g in schema.GROUPS}.get(getattr(row, "group", ""), "")
        if not label:
            return ""
        place = f"Settings › {label}"
        section = str(getattr(row, "section", "") or "").strip()
        if section:
            place += f", under {section}"
        if getattr(row, "advanced", False):
            place += " (in More options)"
        return place
    except Exception:  # noqa: BLE001 — a place that cannot be told is not said
        return ""


def _setting_entries(_platform: Any = None) -> list[Capability]:
    from ..settings import schema

    out: list[Capability] = []
    for row in schema.SETTINGS:
        if getattr(row, "pattern", False):
            continue  # a family of keys ("permissions.{tool}"), not one setting
        choices = " ".join(str(label) for _value, label in (row.options or ()))
        others = " ".join(row.aliases or ())
        out.append(Capability(
            kind="setting", id=row.key, title=row.label,
            tool=SETTING_TOOL[row.tier], changes=True,
            href=f"/settings?focus={row.key}",
            protected=bool(row.floor_when) and row.tier != "ask-floor",
            where=setting_place(row),
            text=f"{row.label} {others} {row.key.replace('_', ' ').replace('.', ' ')} "
                 f"{_one_line(row.help, 500)} {choices} setting",
        ))
    return out


#: v1.485.1: where a private value is REMOVED by hand (``config_secret`` only
#: saves one, and its card refuses an empty value). Seen live: asked to "take
#: the calendar link off", Jarvis opened the card and said "clear the field and
#: save it", which the card refuses.
SECRET_REMOVED_AT = {
    "calendar_ics_url": ("the Rules page", "/reflex"),
}
#: v1.489.0: a private value chat CAN take off, the tool that does it and how
#: to call it. The calendar link: ``app_disconnect`` with app "calendar" (an
#: approval card, and an Undo that puts the link back). The lookup's line says
#: so and the tool joins with the secure card's (``join._wanted``).
SECRET_REMOVER = {
    "calendar_ics_url": ("app_disconnect", 'with `app` "calendar"'),
}


#: v1.490.5: a private value that is CONNECTED like an app, the tool that
#: does it and how to call it. The calendar link: ``app_connect`` with app
#: "calendar" shows the same secure card ``config_secret`` shows. The lookup's
#: line names it for a reply that already holds the tool (the user's own
#: words bring it); the lookup itself never brings it, so a looked-up
#: calendar request is still one secure card and no approval card.
SECRET_CONNECTOR = {
    "calendar_ics_url": ("app_connect", 'with `app` "calendar"'),
}


def _secret_entries(_platform: Any = None) -> list[Capability]:
    """v1.484.0: the settings that hold a private value (the calendar link, the
    speech-to-text key). They are not in ``schema.SETTINGS`` (a value never
    rides a tool argument in chat), so before this nothing could find them: "connect
    my calendar on the internet" never reached the calendar link. Each is set
    only through ``config_secret``'s secure card. A family of secrets (one per
    provider, channel or app) is left out: each has its own tool."""
    from ..settings import schema

    out: list[Capability] = []
    for secret in schema.SECRETS:
        if secret.pattern:
            continue
        others = " ".join(secret.aliases or ())
        out.append(Capability(
            kind="secret", id=secret.name, title=secret.label, tool="config_secret",
            changes=True, href=SECRET_REMOVED_AT.get(secret.name, ("", ""))[1],
            text=f"{secret.label} {others} {secret.name.replace('_', ' ')} "
                 f"{_one_line(secret.help, 500)} setting",
        ))
    return out


def _page_entries(_platform: Any = None) -> list[Capability]:
    from ..daemon import page_doors

    out: list[Capability] = []
    for step in page_doors.STEPS:
        line = page_doors.line_without_reply_press(step)
        out.append(Capability(
            kind="page", id=step.id, title=step.label, href=step.href, line=line,
            text=f"{step.id.replace('_', ' ')} {step.label} {line}",
        ))
    for item in page_doors.NOT_OFFERED:
        out.append(Capability(
            kind="not_offered", id=item.id, title=item.id.replace("_", " "), line=item.line,
            text=f"{item.id.replace('_', ' ')} {item.line}",
        ))
    return out


def _place_entries(_platform: Any = None) -> list[Capability]:
    """v1.506.0 (north-star plan 6.1): one entry per row of the page table
    (``daemon/pages.PAGES``): every dashboard page and the Settings sections
    that are places of their own, by the name they have on screen."""
    from ..daemon import pages

    out: list[Capability] = []
    for page in pages.PAGES:
        where = "Settings page section" if page.in_settings else "page"
        out.append(Capability(
            kind="page", id=page.id, title=page.name, href=page.href, line=page.what, place=True,
            text=f"{page.name} {where} {page.what}",
        ))
    return out


_CUSTOM_SCRIPT_SPLIT = re.compile(r"[_\-\s.:/]+")


def is_custom_script_tool(tool: Any) -> bool:
    """True for a drop-in custom script tool (``custom_script:*`` permission key).

    Deliberately excludes legacy agent-authored ``custom:<name>`` CommandTools.
    """
    return str(getattr(tool, "permission_key", "") or "").startswith("custom_script:")


def custom_script_is_readonly(tool: Any) -> bool:
    """True ONLY when a custom script tool is strictly pure read+readonly with
    no declared network hosts (``reach_hosts``)."""
    from ..tools.base import Reversibility, RiskClass

    rc = getattr(tool, "risk_class", None)
    rev = getattr(tool, "reversibility", None)
    hosts = getattr(tool, "reach_hosts", ()) or ()
    return (
        rc in (RiskClass.READ, RiskClass.READ.value)
        and rev in (Reversibility.READONLY, Reversibility.READONLY.value)
        and not hosts
    )


def _custom_script_flagged(text: str, source: str) -> bool:
    """Scan untrusted custom script text with strict promptguard (fail closed)."""
    if not str(text or "").strip():
        return False
    try:
        from ..core.promptguard import scan_context

        return bool(scan_context(str(text)[:50_000], source=source, cap=None, strict=True).blocked)
    except Exception:  # noqa: BLE001
        return True


def _custom_script_entries(platform: Any) -> list[Capability]:
    """v1.807.0 (P0-4): index drop-in ``custom_script:*`` tools cleanly.

    Names and descriptions are scanned with strict promptguard (a flagged name
    drops the entry; a flagged description leaves the entry its safe name
    words only, never quoted). Legacy ``custom:*`` CommandTools remain excluded.
    """
    registry = platform.registry
    out: list[Capability] = []
    for name in sorted(registry.custom_names()):
        tool = registry.get(name)
        if tool is None or not is_custom_script_tool(tool):
            continue
        pkey = str(getattr(tool, "permission_key", "") or "")
        tool_id = pkey.split(":", 1)[1] if ":" in pkey else name
        title = " ".join(p for p in _CUSTOM_SCRIPT_SPLIT.split(str(name or "")) if p)[:120] or name
        if _custom_script_flagged(f"{name} {tool_id}", "a custom script tool name") or _custom_script_flagged(
            title, "a custom script tool name"
        ):
            continue
        desc = _one_line(getattr(tool, "description", ""), 700)
        if desc and _custom_script_flagged(desc, "a custom script tool description"):
            desc = ""
        id_words = " ".join(p for p in _CUSTOM_SCRIPT_SPLIT.split(tool_id) if p)[:120]
        reads_only = custom_script_is_readonly(tool)
        out.append(
            Capability(
                kind=KIND_CUSTOM_SCRIPT,
                id=pkey,
                title=title,
                tool=name,
                changes=not reads_only,
                text=f"{title} {id_words} custom script tool {desc}".strip(),
            )
        )
    return out


def _custom_script_signature(registry: Any) -> str:
    """Digest of registered ``custom_script:*`` metadata for cache invalidation."""
    digest = hashlib.sha256()
    for name in sorted(registry.custom_names()):
        tool = registry.get(name)
        if tool is None or not is_custom_script_tool(tool):
            continue
        digest.update(str(name).encode("utf-8", "replace"))
        digest.update(b"\x1f")
        digest.update(str(getattr(tool, "permission_key", "") or "").encode("utf-8", "replace"))
        digest.update(b"\x1f")
        digest.update(str(getattr(tool, "description", "") or "").encode("utf-8", "replace"))
        digest.update(b"\x1f")
        digest.update(b"1" if custom_script_is_readonly(tool) else b"0")
        digest.update(b"\x1f")
        digest.update(",".join(sorted(str(h) for h in (getattr(tool, "reach_hosts", ()) or ()))).encode("utf-8", "replace"))
        digest.update(b"\x1e")
    return digest.hexdigest()


def _extension_entries(platform: Any = None) -> list[Capability]:
    """Next leaps 20-b: the connected extensions' tools (``extensions.py``)."""
    from .extensions import extension_entries

    return extension_entries(platform)


def _directory_entries(platform: Any = None) -> list[Capability]:
    """Next leaps 20-b: the Directory's extensions not connected here."""
    from .extensions import directory_entries

    return directory_entries(platform)


#: The parts of the index, by the name a reader is told when one could not
#: be read.
PARTS = (
    ("tools", _tool_entries),
    ("settings", _setting_entries),
    ("secrets", _secret_entries),
    ("pages", _page_entries),
    ("places", _place_entries),
    ("custom scripts", _custom_script_entries),
    ("extensions", _extension_entries),
    ("Directory", _directory_entries),
)


class CapabilityIndex:
    """The entries plus what a word search needs. Immutable once built."""

    def __init__(self, entries: list[Capability], unreadable: tuple[str, ...] = ()) -> None:
        self.entries = entries
        #: The parts that could not be read when this index was built.
        self.unreadable = tuple(unreadable)
        self._docs: list[dict[str, int]] = []
        self._lengths: list[int] = []
        df: dict[str, int] = {}
        #: Next leaps 20-b: the words of every entry but the Directory's: what
        #: Iron Jarvis (with the extensions connected here) is about.
        self._own: set[str] = set()
        for entry in entries:
            # The title and the id count three times: a request is usually
            # named by what the card calls it, and a description only
            # explains it.
            head = tokens(entry.title) + tokens(entry.id.replace("_", " "))
            words = head * 2 + tokens(entry.text)
            counts: dict[str, int] = {}
            for word in words:
                counts[word] = counts.get(word, 0) + 1
            self._docs.append(counts)
            self._lengths.append(len(words))
            for word in counts:
                df[word] = df.get(word, 0) + 1
            if entry.kind != KIND_DIRECTORY:
                self._own.update(counts)
        n = max(1, len(entries))
        self._avg = (sum(self._lengths) / n) or 1.0
        self._idf = {w: math.log(1.0 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}

    def known_words(self, query: Any) -> tuple[int, int]:
        """``(search words of *query* that appear anywhere in the list, all its
        search words)``. The list is in English, so a query in another
        language knows few of its own words."""
        words = list(dict.fromkeys(tokens(str(query or "")[:QUERY_CHARS])))
        return sum(1 for w in words if w in self._idf), len(words)

    def foreign(self, query: Any) -> bool:
        """Fewer than half of *query*'s search words (two or more) are in the
        list: likely another language (the answer then says so)."""
        known, total = self.known_words(query)
        return total >= 2 and known * 2 < total

    def unknown_words(self, text: Any) -> list[str]:
        """The search words of *text* that appear in NO entry of the list, in
        their order (next leaps 20-a: "fax" in "send a fax"). A request named
        by such a word is about something nothing in Iron Jarvis is about,
        whatever lines its other words matched.

        Next leaps 20-b: a word only a Directory entry knows is still unknown
        (an extension that is not connected does nothing here yet); a word a
        connected extension's tool knows is not (the request can be done)."""
        words = dict.fromkeys(tokens(str(text or "")[:QUERY_CHARS]))
        return [w for w in words if w not in self._own]

    def words_of(self, entry: Capability) -> frozenset[str]:
        """The search words *entry* (one of this list's) is found by (20-b:
        whether a Directory entry holds a word of a request)."""
        for at, own in enumerate(self.entries):
            if own is entry:
                return frozenset(self._docs[at])
        return frozenset()

    def search(self, query: Any, limit: int = 5) -> list[tuple[float, Capability]]:
        """The best matches for *query*, best first; ``[]`` for a query with
        no search words. Ties keep a fixed order (kind, then id), so a search
        is repeatable."""
        words = list(dict.fromkeys(tokens(str(query or "")[:QUERY_CHARS])))
        if not words:
            return []
        k1, b = 1.5, 0.75
        scored: list[tuple[float, int]] = []
        for at, counts in enumerate(self._docs):
            score = 0.0
            for word in words:
                tf = counts.get(word, 0)
                if not tf:
                    continue
                norm = tf + k1 * (1 - b + b * self._lengths[at] / self._avg)
                score += self._idf.get(word, 0.0) * tf * (k1 + 1) / norm
            if score > 0:
                scored.append((score, at))
        scored.sort(key=lambda s: (-s[0], KINDS.index(self.entries[s[1]].kind), self.entries[s[1]].id))
        return [(score, self.entries[at]) for score, at in scored[:clamp(limit)]]


def clamp(limit: Any) -> int:
    """A result count between 1 and :data:`MAX_RESULTS` for any input."""
    try:
        n = int(limit)
    except (TypeError, ValueError, OverflowError):
        n = 5
    return max(1, min(n or 5, MAX_RESULTS))


def with_phrasings(entries: list[Capability]) -> list[Capability]:
    """*entries* with each one's everyday phrasings (``phrasings.py``) added to
    the words it is found by. An entry with none keeps its own text."""
    from dataclasses import replace

    from .phrasings import PHRASINGS

    out = []
    for entry in entries:
        extra = PHRASINGS.get(entry.id)
        out.append(replace(entry, text=f"{entry.text} {' '.join(extra)}") if extra else entry)
    return out


def build(platform: Any, *, phrasings: bool = True) -> CapabilityIndex:
    """The index for this install. A part that cannot be read contributes no
    entries and is NAMED on the index (``unreadable``); the rest is built.
    ``phrasings=False`` builds from the product's own text alone (what the
    phrasings are written from)."""
    entries: list[Capability] = []
    unreadable: list[str] = []
    for name, part in PARTS:
        try:
            entries.extend(part(platform))
        except Exception:  # noqa: BLE001 — one unreadable part never empties the index
            unreadable.append(name)
    if phrasings:
        try:
            entries = with_phrasings(entries)
        except Exception:  # noqa: BLE001 — the product's own words still find everything they did
            unreadable.append("phrasings")
    return CapabilityIndex(entries, tuple(unreadable))


def _signature(platform: Any) -> tuple:
    registry = getattr(platform, "registry", None)
    try:
        # Exclude NOT_FOR_CHAT (never indexed) and mcp__* tools (tracked
        # directly by extensions.signature below) so MCP reconnects or
        # internal-only registrations do not spuriously rebuild the catalog.
        builtin_names = tuple(
            sorted(
                n for n in registry.names()
                if n not in NOT_FOR_CHAT and not str(n).startswith("mcp__")
            )
        )
        base = (
            builtin_names,
            tuple(sorted(registry.custom_names())),
            _custom_script_signature(registry),
        )
    except Exception:  # noqa: BLE001
        return ()
    # Next leaps 20-b: an extension reloaded with other words for its tools,
    # and a Directory extension connected or removed, rebuild it too.
    from .extensions import signature

    extra = signature(platform)
    return (*base, extra) if extra else ()


def index_for(platform: Any) -> CapabilityIndex:
    """The index, rebuilt only when the set of registered tools changed (a
    tool pack loading, a new command tool) or, next leaps 20-b, an extension
    was added, removed or reloaded, or a Directory extension was connected.
    Kept on the platform object. An
    index with an unreadable part is never kept: the next lookup tries again.
    Two lookups building at once each build their own; the last one is kept."""
    signature = _signature(platform)
    kept = getattr(platform, "_capability_index", None)
    if kept is not None and signature and kept[0] == signature:
        return kept[1]
    built = build(platform)
    if signature and not built.unreadable:
        try:
            platform._capability_index = (signature, built)
        except Exception:  # noqa: BLE001 — a platform that takes no attribute is rebuilt each time
            pass
    return built


def search(platform: Any, query: Any, limit: int = 5) -> list[Capability]:
    """What matches *query*, best first. Never raises: a fault is ``[]``.
    (The tool does not use this: it must tell a fault from "nothing
    matches", so it reads the index itself.)"""
    try:
        return [entry for _score, entry in index_for(platform).search(query, limit)]
    except Exception:  # noqa: BLE001
        return []
