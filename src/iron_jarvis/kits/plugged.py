"""What the user plugged in: the Plug-ins page and chat's answer read this
(plug-in plan P1a, ``docs/PACKS-PLAN-2026-12-19.md``).

It is the ONE read (:func:`inventory.collect`) cut to what the user ADDED
FROM OUTSIDE Iron Jarvis: extensions, web services, memory bases and
programs on this PC, one row each, and the skills that came from another
tool's folder as ONE count. What the user made here (agents, workflows,
custom tools, their own skills) is not listed, and neither is anything Iron
Jarvis ships as an example.

THE RULES (pinned in ``tests/test_plugins_page_p1a.py``):

* NOTHING NEW IS DECIDED OR WRITTEN. Each row says which door its kind
  already has (``switch``): an extension's on/off (``PATCH
  /mcp/servers/{name}``) and a web service's (``POST
  /integrations/{id}/enable``). A memory base and a program have no on/off
  door today (a memory base is always searched, a program has three answers),
  so their rows carry no switch, only the page where they are managed
  (``place``). Never a control that does nothing.
* A STORE THAT COULD NOT BE READ IS NAMED (``unreadable``, the error's type
  only), never shown as empty: its kind is left out of ``kinds``.
* NAMES ONLY, as the inventory gives them. A program the user never named is
  told by its file's name (:func:`program_name`), never its folder.

BLOCKING (the inventory reads SQLite): call it off the event loop.
"""

from __future__ import annotations

import re
from typing import Any

from .inventory import collect

#: The kinds listed one row each, in the page's order.
LISTED_KINDS: tuple[str, ...] = ("extension", "web_service", "memory_base", "program")
#: The kinds whose own page has an on/off door today: the row's switch
#: presses that door, nothing else.
SWITCH_KINDS: frozenset[str] = frozenset({"extension", "web_service"})
#: Where each kind is managed (the link beside a row).
PLACE: dict[str, str] = {
    "extension": "/tools",
    "web_service": "/connections",
    "memory_base": "/memory",
    "program": "/settings?section=permissions-programs",
    "skill": "/skills",
}
#: Iron Jarvis's own example of a kind was not added from outside.
_NOT_ADDED = frozenset({"came_with_app"})
#: An extension Iron Jarvis ships and pins is still one the user set up and
#: can switch on its own page, so it is listed (and its page decides).
_ALWAYS_LISTED = frozenset({"extension"})


def program_name(name: str, ident: str) -> str:
    """A program's name; one never named is told by its file's name, never
    the folder it sits in."""
    name = str(name or "").strip()
    if name and name != ident:
        return name
    tail = re.split(r"[\\/]", str(ident or ""))[-1]
    return tail or name


def _added(unit: dict[str, Any]) -> bool:
    if unit["kind"] in _ALWAYS_LISTED:
        return True
    return unit["origin"] not in _NOT_ADDED


def plugged_in(platform: Any) -> dict[str, Any]:
    """The rows, the count of skills from elsewhere, and the stores that
    could not be read. Never raises (the inventory never does)."""
    inv = collect(platform)
    read = {k["kind"]: k for k in inv["kinds"]}
    rows: list[dict[str, Any]] = []
    for kind in LISTED_KINDS:
        for unit in inv["units"]:
            if unit["kind"] != kind or not _added(unit):
                continue
            name = program_name(unit["name"], unit["id"]) if kind == "program" else unit["name"]
            rows.append({
                "kind": kind,
                "id": unit["id"],
                "name": name,
                "origin": unit["origin"],
                "on": bool(unit["on"]),
                "switch": kind in SWITCH_KINDS,
                "place": PLACE[kind],
            })
    skills_elsewhere = sum(
        1 for u in inv["units"] if u["kind"] == "skill" and u["origin"] == "elsewhere"
    )
    wanted = (*LISTED_KINDS, "skill")
    return {
        "plugins": rows,
        "kinds": [
            {"kind": k, "more": bool(read[k]["more"])} for k in wanted if k in read
        ],
        "skills_elsewhere": skills_elsewhere,
        "skills_place": PLACE["skill"],
        "unreadable": [u for u in inv["unreadable"] if u["kind"] in wanted],
    }


__all__ = ["LISTED_KINDS", "PLACE", "SWITCH_KINDS", "plugged_in", "program_name"]
