"""What the user plugged in: the Plug-ins page and chat's answer read this
(plug-in plan P1a, ``docs/PACKS-PLAN-2026-12-19.md``).

It is the ONE read (:func:`inventory.collect`) cut to what the user ADDED
FROM OUTSIDE Iron Jarvis: extensions, web services, memory bases and
programs on this PC, one row each, and the skills that came from outside
Iron Jarvis as ONE count. What the user made here (agents, workflows, custom
tools, their own skills) is not listed, and neither is an example Iron
Jarvis ships that the user never set up.

THE RULES (pinned in ``tests/test_plugins_page_p1a.py``):

* NOTHING NEW IS DECIDED OR WRITTEN. Each row says which door its kind
  already has (``switch``): an extension's on/off (``PATCH
  /mcp/servers/{name}``) and a web service's (``POST
  /integrations/{id}/enable``). A memory base and a program have no on/off
  door today (a memory base is always searched, a program has three answers),
  so their rows carry no switch, only the page where they are managed
  (``place``). Never a control that does nothing.
* A PROGRAM SAYS ITS REAL ANSWER. Its row's ``access`` is ``off``, ``read`` or
  ``act``, read from the Programs store the way the Programs page reads it
  (``desktop/programs``: a value it does not know is ``off``), and ``on`` is
  true only for ``read`` and ``act``. Every other row's ``access`` is None.
* THE EXAMPLE WEB SERVICE COUNTS ONCE THE USER SET IT UP. The built-in
  example (``integrations/hookups.EXAMPLE_IDS``) is listed when the
  Connections page would call it set up (``integrations.list_status``'s
  ``configured``: something was saved for it); untouched, it stays hidden.
* A STORE THAT COULD NOT BE READ IS NAMED (``unreadable``, the error's type
  only), never shown as empty or in part: its kind is left out of ``kinds``
  and has no rows.
* The route's ``id`` is what the kind's own door takes (for a program, its
  file's path, which the Programs page receives too). ``name`` never carries
  a folder: a program the user never named is told by its file's name
  (:func:`program_name`). Chat's answer (``settings/records_plugins``) tells
  names only.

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


def _added(unit: dict[str, Any], set_up: frozenset[str]) -> bool:
    if unit["kind"] in _ALWAYS_LISTED:
        return True
    if unit["kind"] == "web_service" and unit["id"] in set_up:
        return True
    return unit["origin"] not in _NOT_ADDED


def _set_up_services(platform: Any) -> frozenset[str]:
    """The web services something was saved for: the Connections page's own
    ``configured`` (``integrations.list_status``). RAISES when it fails."""
    return frozenset(str(s["id"]) for s in platform.integrations.list_status() if s.get("configured"))


def _program_access(platform: Any) -> dict[str, str]:
    """Each program's answer, from the Programs store's own read, the one the
    Programs page shows (``platform.desktop_programs.all()``; an answer it
    does not know reads ``off``). RAISES when it fails."""
    store = platform.desktop_programs
    if store is None:
        raise LookupError("the Programs store is not set up")
    return {str(r["program_path"]): str(r["access"]) for r in store.all()}


def plugged_in(platform: Any) -> dict[str, Any]:
    """The rows, the count of skills from outside Iron Jarvis, and the stores
    that could not be read. Never raises."""
    inv = collect(platform)
    read = {k["kind"]: k for k in inv["kinds"]}
    unreadable = list(inv["unreadable"])
    # The two reads a row needs beyond the inventory. One that fails names
    # its kind, which is then shown nowhere (never in part).
    set_up: frozenset[str] = frozenset()
    access: dict[str, str] = {}
    extra = (("web_service", _set_up_services), ("program", _program_access))
    for kind, reader in extra:
        if kind not in read:
            continue
        try:
            got = reader(platform)
        except Exception as exc:  # noqa: BLE001 — a failed store is NAMED, see the rules
            unreadable.append({"kind": kind, "reason": type(exc).__name__})
            read.pop(kind)
            continue
        if kind == "web_service":
            set_up = got
        else:
            access = got
    rows: list[dict[str, Any]] = []
    for kind in LISTED_KINDS:
        if kind not in read:
            continue
        for unit in inv["units"]:
            if unit["kind"] != kind or not _added(unit, set_up):
                continue
            on = bool(unit["on"])
            answer = None
            name = unit["name"]
            if kind == "program":
                name = program_name(unit["name"], unit["id"])
                answer = access.get(unit["id"], "off")
                on = answer != "off"
            rows.append({
                "kind": kind,
                "id": unit["id"],
                "name": name,
                "origin": unit["origin"],
                "on": on,
                "access": answer,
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
        "unreadable": [u for u in unreadable if u["kind"] in wanted],
    }


__all__ = ["LISTED_KINDS", "PLACE", "SWITCH_KINDS", "plugged_in", "program_name"]
