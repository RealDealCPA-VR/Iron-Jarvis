"""ONE read over everything that has been added to this Iron Jarvis (P0 of
``docs/PACKS-PLAN-2026-12-19.md``).

Skills, custom tools, custom agents, workflows, web services, memory bases,
programs on this PC that Jarvis may use, and extensions each live in their
own store, with their own list. This module reads them all into one shape (``contracts/kit/v1/unit.schema.json``): what it is, where it
came from, whether it is switched on, whether it can be removed.

THE RULES, each pinned in ``tests/test_kits_inventory_p0.py`` (they are the
Improvements inbox's rules, ``inbox/collect.py``, for the same reason):

* NOTHING IS DECIDED AND NOTHING IS WRITTEN HERE. It only reads.
* A STORE THAT CANNOT BE READ IS NAMED (``unreadable``), never shown as
  "nothing added". One kind failing never hides the others. The database
  kinds are read with this module's own query, which RAISES when it fails
  (several stores' own ``list`` answer from memory, or swallow a failure).
* WHERE A THING CAME FROM IS READ FROM ITS RECORD, never guessed. Custom
  agents and workflows keep no author, so they say ``not_recorded``.
* NAMES ONLY. No address, command line, instruction text, argument or key is
  read into the answer: the vault is never opened, and ``reason`` for a
  store that failed is the error's type, never its message.
* BOUNDED, AND IT SAYS SO: at most :data:`PER_KIND` of a kind are listed; the
  kind's ``count`` is the real count and ``more`` is set when it was cut.

BLOCKING (SQLite, and a walk of the skill registry): call it off the event
loop. Since P1a the Plug-ins page and chat read it through
``kits/plugged.plugged_in`` (in a worker thread); nothing else calls it.
"""

from __future__ import annotations

from typing import Any, Callable

from sqlmodel import select

from ..agents.dynamic_models import DynamicAgentRecord
from ..core.db import session_scope
from ..core.models import DynamicToolRecord
from ..desktop.programs import ACCESS_OFF, DesktopApp
from ..integrations.hookups import EXAMPLE_IDS, HOOKUP_KIND
from ..integrations.models import IntegrationRecord
from ..ltm.sources import LTMSourceRecord
from ..mcp.tools import pack_enabled
from ..workflows.models import WorkflowRecord
from .contract import CONTRACT, KINDS

#: The most of one kind that is listed.
PER_KIND = 2000

#: ``created_by`` of a skill Iron Jarvis wrote (``skills/loader``).
_JARVIS_MADE = frozenset({"agent", "proposal", "recording"})


def _unit(
    kind: str, ident: str, name: str, origin: str, *, on: bool = True, removable: bool = True
) -> dict[str, Any]:
    return {
        "kind": kind,
        "id": ident,
        "name": name or ident,
        "origin": origin,
        "on": bool(on),
        "removable": bool(removable),
        # No plug-in has put anything anywhere before P1's record exists.
        "plugin": "",
    }


def skill_origin(source: str, created_by: str) -> str:
    """Where a skill came from, from the two things its record keeps: the
    root it was found under (``source``) and who wrote the file."""
    if source == "builtin":
        return "came_with_app"
    if source != "user":
        return "elsewhere"  # another tool's folder, or a path the user added
    if created_by == "user":
        return "yours"
    if created_by == "starter":
        return "came_with_app"
    if created_by in _JARVIS_MADE:
        return "jarvis"
    if created_by == "github":
        return "elsewhere"
    if created_by == "plugin":
        return "plugin"
    return "not_recorded"


def _skills(platform: Any) -> list[dict[str, Any]]:
    out = []
    for skill in platform.skills.list():
        source = str(getattr(skill, "source", "") or "")
        out.append(
            _unit(
                "skill",
                str(skill.name),
                str(skill.name),
                skill_origin(source, str(getattr(skill, "created_by", "") or "")),
                on=not getattr(skill, "archived_at", ""),
                # Only a skill in the user's own folder is Iron Jarvis's to
                # move; another tool's skill belongs to that tool.
                removable=source == "user",
            )
        )
    return out


def _tools(platform: Any) -> list[dict[str, Any]]:
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(DynamicToolRecord.name, DynamicToolRecord.created_by)))
    return [
        _unit("tool", str(name), str(name), "jarvis" if created_by else "yours")
        for name, created_by in rows
    ]


def _agents(platform: Any) -> list[dict[str, Any]]:
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(DynamicAgentRecord.name, DynamicAgentRecord.paused_reason)))
    return [
        _unit("agent", str(name), str(name), "not_recorded", on=not paused)
        for name, paused in rows
    ]


def _workflows(platform: Any) -> list[dict[str, Any]]:
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(WorkflowRecord.name)))
    return [_unit("workflow", str(name), str(name), "not_recorded") for name in rows]


def _web_services(platform: Any) -> list[dict[str, Any]]:
    specs = [s for s in platform.integrations.specs() if str(getattr(s, "kind", "")) == HOOKUP_KIND]
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(IntegrationRecord.integration_id, IntegrationRecord.enabled)))
    switched = {str(ident): bool(enabled) for ident, enabled in rows}
    out = []
    for spec in specs:
        ident = str(spec.id)
        example = ident in EXAMPLE_IDS
        out.append(
            _unit(
                "web_service",
                ident,
                str(getattr(spec, "display_name", "") or ident),
                "came_with_app" if example else "yours",
                on=bool(switched.get(ident, False)),
                removable=not example,
            )
        )
    return out


def _memory_bases(platform: Any) -> list[dict[str, Any]]:
    """The memory bases the user ADDED (a notes folder, a Notion, their own
    search service, a memory program). The ones Iron Jarvis keeps itself are
    not rows and are not listed: nothing added them."""
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(LTMSourceRecord.name)))
    return [_unit("memory_base", str(name), str(name), "yours") for name in rows]


def _programs(platform: Any) -> list[dict[str, Any]]:
    """The programs on this PC the user ANSWERED about (``desktop/programs``).
    One the user said No to is listed, switched off: it was added and can be
    removed. The id is the program file's path, which is what the row is
    keyed by; the publisher and what Jarvis may do there are not read."""
    with session_scope(platform.engine) as db:
        rows = list(db.exec(select(DesktopApp.program_path, DesktopApp.name, DesktopApp.access)))
    return [
        _unit("program", str(path), str(name or ""), "yours", on=access != ACCESS_OFF)
        for path, name, access in rows
    ]


def _screens(platform: Any) -> list[dict[str, Any]]:
    """Saved pages installed via plug-in kits (names/ids only — never paths or URLs)."""
    home = getattr(getattr(platform, "config", None), "home", None)
    if not home:
        return []
    out: list[dict[str, Any]] = []
    for kit in list_installed_kits(home):
        kid = str(kit.get("id") or "")
        on = bool(kit.get("enabled", True))
        for unit in kit.get("units") or []:
            if unit.get("kind") != "screen":
                continue
            uname = str(unit.get("name") or kit.get("name") or kid)
            rec = _unit("screen", f"{kid}:{uname}", uname, "plugin", on=on, removable=True)
            rec["plugin"] = kid
            out.append(rec)
    return out


def _extensions(platform: Any) -> list[dict[str, Any]]:
    out = []
    # The settings object only holds a list of tables here; anything else
    # raises below and the kind is named unreadable.
    for cfg in platform.config.mcp_servers:
        name = str(cfg.get("name") or "")
        if not name:
            raise ValueError("an extension's saved row has no name")
        locked = bool(cfg.get("locked"))
        out.append(
            _unit(
                "extension",
                name,
                name,
                # A locked extension is one Iron Jarvis ships and pins.
                "came_with_app" if locked else "yours",
                on=pack_enabled(cfg),
                removable=not locked,
            )
        )
    return out


#: One reader per kind, in the contract's order. A new kind in the contract
#: with no reader here fails ``test_every_kind_has_a_reader``.
READERS: dict[str, Callable[[Any], list[dict[str, Any]]]] = {
    "skill": _skills,
    "workflow": _workflows,
    "agent": _agents,
    "tool": _tools,
    "web_service": _web_services,
    "memory_base": _memory_bases,
    "program": _programs,
    "extension": _extensions,
    "screen": _screens,
}


def collect(platform: Any) -> dict[str, Any]:
    """Everything added to this Iron Jarvis, in one shape. Never raises: a
    kind that could not be read is in ``unreadable`` by name."""
    units: list[dict[str, Any]] = []
    kinds: list[dict[str, Any]] = []
    unreadable: list[dict[str, str]] = []
    for kind in KINDS:
        try:
            found = READERS[kind](platform)
        except Exception as exc:  # noqa: BLE001 — a failed store is NAMED, see the rules
            unreadable.append({"kind": kind, "reason": type(exc).__name__})
            continue
        found.sort(key=lambda u: (u["id"].lower(), u["id"]))
        kinds.append({"kind": kind, "count": len(found), "more": len(found) > PER_KIND})
        units.extend(found[:PER_KIND])
    return {"contract": CONTRACT, "units": units, "kinds": kinds, "unreadable": unreadable}


# P1b manifest-backed kit lifecycle (re-exported here alongside the read-only
# ``collect`` so callers importing from ``kits.inventory`` reach both cleanly).
from .lifecycle import (  # noqa: E402
    KitLifecycleError,
    disable_kit,
    enable_kit,
    get_installed_kit,
    install_kit,
    list_installed_kits,
    remove_kit,
)

__all__ = [
    "PER_KIND",
    "READERS",
    "KitLifecycleError",
    "collect",
    "disable_kit",
    "enable_kit",
    "get_installed_kit",
    "install_kit",
    "list_installed_kits",
    "remove_kit",
    "skill_origin",
]
