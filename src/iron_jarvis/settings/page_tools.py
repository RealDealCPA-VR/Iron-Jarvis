"""Chat beside any page (next leaps 38-a, R3.16): the page's own records.

The side chat sends every message with the page the user is standing on
(``ChatBody.page_context``: its title, its path and its readable text, read at
the send). Two things follow from the PATH, and only from it:

* :func:`page_tools_for` — the tools for that page's own records ("pause the
  Monday one until January" on Schedules names no schedule, but the page
  does). The STREAM lane adds them to its ask tier through
  ``chat_turn.settings_ask_tools(page_path=...)``: VISIBLE, never granted, so
  every change still shows its card with an Undo, and the registry gates
  each call (the roster is the contract). A question keeps only the readers.
  The POST lane never takes them (it cannot show a card).
* :func:`page_line` — ONE line telling the model which page it is beside and
  which records are listed there, by name. Both lanes add it to the page
  block (``chat_turn._dashboard_page_section``), so the two lanes read a page
  alike. The names are the user's own records, read from the stores (never
  from the page text), flattened, bounded and scanned like a page title.

A page with no records of its own (``/sessions``, the chat) gets no tools
and no line. BLOCKING (the line reads the stores): call it off the loop.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable

log = logging.getLogger("ironjarvis.settings")

#: Each page's record tools, in the order the model reads them (the reader
#: first, so "the Monday one" can be looked up before it is changed).
PAGE_RECORD_TOOLS: dict[str, tuple[str, ...]] = {
    "/schedules": ("schedule_list", "schedule_update", "schedule_delete", "schedule_create"),
    "/sentinels": ("sentinel_update", "sentinel_delete", "sentinel_add"),
    "/reflex": ("start_list", "reflex_create", "reflex_update", "reflex_delete"),
    "/workflows": (
        "workflow_list",
        "workflow_update",
        "workflow_delete",
        "workflow_schedule",
        "workflow_run",
        "workflow_versions",
        "workflow_put_back",
    ),
    # Not `config_set` (allow tier: it changes without asking first): on the
    # Settings page a change asks on its card. Words that ask for an
    # allow-tier setting ("turn on dark mode") still arm it, as anywhere.
    "/settings": ("config_list", "config_change", "config_change_protected"),
    "/memory": ("preference_list", "preference_edit", "preference_forget", "lesson_add"),
}

#: The page tools that only read: all a question keeps.
PAGE_READERS = frozenset(
    {"schedule_list", "start_list", "workflow_list", "workflow_versions", "config_list", "preference_list"}
)

#: Each page's name as the sidebar and the title bar say it (lib/nav.ts).
PAGE_LABELS: dict[str, str] = {
    "/schedules": "Schedules",
    "/sentinels": "Watchers",
    "/reflex": "Rules",
    "/workflows": "Workflows",
    "/settings": "Settings",
    "/memory": "Memory",
}

#: The bound on the whole line (it rides every side-chat message there).
PAGE_LINE_CHARS = 600
#: The bound on one record's name in it.
PAGE_NAME_CHARS = 60
#: At most this many names; the rest are counted.
PAGE_NAMES_MAX = 20

_SEGMENT = re.compile(r"^/([a-z][a-z0-9-]*)(?:[/?#]|$)")
_CONTROL = re.compile(r"[\x00-\x1f\x7f  ]+")


def page_key(path: Any) -> str:
    """The page an address is on (``/schedules`` for ``/schedules/?focus=add``),
    or "" when it is none of the table's pages. Exact segments only:
    ``/schedulesX`` and ``schedules`` are not Schedules."""
    m = _SEGMENT.match(str(path or "").strip().lower())
    if not m:
        return ""
    key = "/" + m.group(1)
    return key if key in PAGE_RECORD_TOOLS else ""


def page_tools_for(path: Any, text: str) -> list[str]:
    """The tools of the page at ``path`` for a message reading ``text``: all
    of them for a request, the readers only for a question. [] for any other
    page. Pure."""
    key = page_key(path)
    if not key:
        return []
    names = list(PAGE_RECORD_TOOLS[key])
    try:
        from .records import is_question

        if is_question(text or ""):
            names = [n for n in names if n in PAGE_READERS]
    except Exception:  # noqa: BLE001 — a matcher fault keeps the readers only
        names = [n for n in names if n in PAGE_READERS]
    return names


def _names(platform: Any, key: str) -> list[str]:
    """The names of the records listed on page ``key``, oldest first as each
    page lists them ([] for a page that lists none by name). BLOCKING."""
    readers: dict[str, Callable[[], list[Any]]] = {
        "/schedules": lambda: platform.scheduler.list(),
        "/sentinels": lambda: platform.sentinels.list(),
        "/reflex": lambda: platform.reflex.list(),
        "/workflows": lambda: _workflows(platform),
    }
    read = readers.get(key)
    if read is None:
        return []
    try:
        return [str(getattr(r, "name", "") or "") for r in read() if getattr(r, "name", "")]
    except Exception:  # noqa: BLE001 — a store fault names nothing, never costs the turn
        log.debug("page records could not be read for %s", key, exc_info=True)
        return []


def _workflows(platform: Any) -> list[Any]:
    from ..workflows.store import WorkflowStore

    return WorkflowStore(platform.engine).list()


def _flat(name: str) -> str:
    """One name on one line: control characters and line breaks become
    spaces, runs of space collapse, a double quote becomes a single one (the
    line quotes each name), cut to :data:`PAGE_NAME_CHARS`."""
    text = " ".join(_CONTROL.sub(" ", name).split()).replace('"', "'")
    return text if len(text) <= PAGE_NAME_CHARS else text[: PAGE_NAME_CHARS - 1] + "…"


def _shown(name: str) -> str:
    """A name, or a placeholder when it reads as an instruction (the page
    title's own detector): a record name is the user's, but a model may have
    written it."""
    try:
        from ..computeruse.safety import detect_injection

        if detect_injection(name).get("flagged"):
            return "[a name withheld]"
    except Exception:  # noqa: BLE001
        pass
    return f'"{name}"'


_NOUNS = {"/schedules": "schedules", "/sentinels": "watchers", "/reflex": "rules", "/workflows": "workflows"}


def page_line(platform: Any, path: Any) -> str:
    """ONE line: which page the side chat is beside and which records are
    listed there, by name ("" for a page outside the table). Bounded by
    :data:`PAGE_LINE_CHARS`; a list cut short says how many more there are.
    BLOCKING (it reads the stores). Never raises."""
    key = page_key(path)
    if not key:
        return ""
    try:
        head = f"You are beside the {PAGE_LABELS[key]} page of Iron Jarvis"
        noun = _NOUNS.get(key)
        if not noun:
            return head + "."
        names = [n for n in (_flat(x) for x in _names(platform, key)) if n]
        if not names:
            return f"{head}; it lists no {noun} yet."
        lead = f"{head}; its {noun}, by name: "
        shown: list[str] = []
        room = PAGE_LINE_CHARS - len(lead) - len(" and 9999 more.")
        for n in names[:PAGE_NAMES_MAX]:
            piece = _shown(n)
            cost = len(piece) + (2 if shown else 0)
            if cost > room:
                break
            shown.append(piece)
            room -= cost
        rest = len(names) - len(shown)
        tail = f" and {rest} more." if rest else "."
        return lead + ", ".join(shown) + tail
    except Exception:  # noqa: BLE001 — an optional line never costs the turn
        log.debug("page line could not be made for %s", key, exc_info=True)
        return ""
