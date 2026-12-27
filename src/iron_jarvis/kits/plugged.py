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


def _popular_entries(platform: Any) -> list[dict[str, Any]]:
    """Curated Popular & Practice discovery entries for the two-column grid
    below the installed list on /plugins (plug-in plan P1a.5).

    Reads only static catalog entries plus whether each id is already
    configured on this platform — never secrets or user file paths.
    """
    from ..connectors.catalog import (
        CATALOG,
        HOSTED,
        POPULAR_IDS,
        PRACTICE_IDS,
        connector_dict,
        connector_maker,
        verified_info,
    )

    by_id = {c.id: c for c in CATALOG}
    hosted_by_id = {c.id: c for c in HOSTED}

    mcp_names: set[str] = set()
    try:
        for srv in getattr(platform.config, "mcp_servers", None) or []:
            n = str(srv.get("name") or "").strip()
            if n:
                mcp_names.add(n)
    except Exception:  # noqa: BLE001
        pass

    connected_providers: set[str] = set()
    oauth_configured: set[str] = set()
    try:
        conns = getattr(platform, "connections", None)
        if conns is not None:
            reader = getattr(conns, "status", None) or getattr(conns, "list_all", None)
            rows_conn = reader() if callable(reader) else []
            for item in rows_conn or []:
                if not isinstance(item, dict):
                    continue
                pid = str(item.get("provider") or "")
                if not pid:
                    continue
                if item.get("connected"):
                    connected_providers.add(pid)
                if item.get("oauth_client_configured"):
                    oauth_configured.add(pid)
    except Exception:  # noqa: BLE001
        pass

    # Local synced cloud folders (zero OAuth, 100% local PC access): attach
    # discovered OneDrive / Google Drive / Dropbox paths to matching Popular cards.
    synced_by_connector: dict[str, list[dict[str, str]]] = {}
    try:
        from ..connections.specs import discover_synced_cloud_folders

        _provider_to_cid = {
            "google_drive": "google_drive",
            "onedrive": "microsoft_365",
            "dropbox": "dropbox",
        }
        for folder in discover_synced_cloud_folders():
            target_cid = _provider_to_cid.get(folder.provider)
            if target_cid:
                synced_by_connector.setdefault(target_cid, []).append({
                    "label": folder.label,
                    "path": str(folder.path),
                })
    except Exception:  # noqa: BLE001
        pass

    def _entry(cid: str, group: str) -> dict[str, Any] | None:
        hosted = hosted_by_id.get(cid)
        cat = by_id.get(cid)
        # Prefer HOSTED sign-in entry when available (Notion, Linear, Sentry)
        # so one click starts OAuth sign-in instead of asking for a pasted token.
        src = hosted if hosted is not None else cat
        if src is None:
            return None
        d = connector_dict(src)
        is_hosted = hosted is not None
        if src.connect_via == "mcp":
            is_connected = cid in mcp_names or (bool(src.tools_id) and src.tools_id in mcp_names)
        else:
            is_connected = bool(src.provider and src.provider in connected_providers)
        if is_hosted:
            kind_label = "Hosted extension"
        elif src.connect_via == "mcp":
            kind_label = "Extension"
        elif src.connect_via in ("oauth", "api_key"):
            kind_label = "Connection"
        else:
            kind_label = "Built in"
        verified, verified_note = verified_info(src)
        needs = src.needs
        if src.connect_via == "oauth" and src.provider in oauth_configured:
            needs = ""
        return {
            "id": src.id,
            "name": src.name,
            "category": src.category,
            "group": group,
            "glyph": src.glyph,
            "blurb": src.blurb,
            "unlocks": src.unlocks,
            "maker": connector_maker(src),
            "kind_label": kind_label,
            "verified": verified,
            "verified_note": verified_note,
            "connect_via": src.connect_via,
            "hosted": is_hosted,
            "hosted_url": src.url if is_hosted else "",
            "connected": is_connected,
            "fields": d["fields"],
            "needs": needs,
            "scopes": d["scopes"],
            "provider": src.provider,
            "docs_url": src.docs_url,
            "locked": bool(src.locked),
            "has_signin": bool(src.signin_args) or is_hosted,
            "synced_folders": synced_by_connector.get(src.id, []),
        }

    out: list[dict[str, Any]] = []
    for cid in POPULAR_IDS:
        row = _entry(cid, "popular")
        if row is not None:
            out.append(row)
    for cid in PRACTICE_IDS:
        row = _entry(cid, "practice")
        if row is not None:
            out.append(row)
    return out


def _projects_list(platform: Any) -> list[dict[str, str]]:
    """Available projects for the per-project scope selector on /plugins."""
    out: list[dict[str, str]] = []
    engine = getattr(platform, "engine", None)
    if engine is not None:
        try:
            from sqlmodel import select

            from ..core.db import session_scope
            from ..core.models import Project

            with session_scope(engine) as db:
                rows = list(db.exec(select(Project.id, Project.name).order_by(Project.name)))
            for pid, pname in rows:
                s_id = str(pid or "").strip()
                s_name = str(pname or "").strip()
                if s_id and s_name:
                    out.append({"id": s_id, "name": s_name})
            return out
        except Exception:  # noqa: BLE001
            pass
    try:
        store = getattr(platform, "projects", None)
        if store is not None and hasattr(store, "list_all"):
            for p in store.list_all():
                pid = str(p.get("id") or "") if isinstance(p, dict) else str(getattr(p, "id", "") or "")
                pname = str(p.get("name") or "") if isinstance(p, dict) else str(getattr(p, "name", "") or "")
                if pid and pname:
                    out.append({"id": pid, "name": pname})
    except Exception:  # noqa: BLE001
        pass
    return out


def plugged_in(platform: Any, *, project: str | None = None) -> dict[str, Any]:
    """The rows, the count of skills from outside Iron Jarvis, and the stores
    that could not be read. Never raises."""
    from .housekeeping import list_notices
    from .lifecycle import list_installed_kits
    from .reach import get_reach
    from .scope import get_override
    from .screens import list_screens
    from .suggestions import list_suggestions
    from .versions import list_previous_versions

    home = getattr(getattr(platform, "config", None), "home", None)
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
    from ..mcp import sign_in as _mcp_sign_in
    from ..mcp.tools import STATE_OFF as _MCP_STATE_OFF, load_statuses as _mcp_load_statuses

    mcp_statuses = _mcp_load_statuses()
    mcp_cfgs = {
        str(s.get("name") or ""): s
        for s in (getattr(getattr(platform, "config", None), "mcp_servers", None) or [])
        if isinstance(s, dict) and s.get("name")
    }
    vault = getattr(platform, "secrets", None)

    rows: list[dict[str, Any]] = []
    for kind in LISTED_KINDS:
        if kind not in read:
            continue
        for unit in inv["units"]:
            if unit["kind"] != kind or not _added(unit, set_up):
                continue
            global_on = bool(unit["on"])
            answer = None
            name = unit["name"]
            if kind == "program":
                name = program_name(unit["name"], unit["id"])
                answer = access.get(unit["id"], "off")
                global_on = answer != "off"
            scoped_override = (
                get_override(home, kind, unit["id"], project_id=project, workspace=project)
                if (home and project)
                else None
            )
            effective_on = scoped_override if scoped_override is not None else global_on
            reach_rec = get_reach(home, kind, unit["id"]) if home else None
            row: dict[str, Any] = {
                "kind": kind,
                "id": unit["id"],
                "name": name,
                "origin": unit["origin"],
                "on": effective_on,
                "global_on": global_on,
                "scoped": scoped_override is not None,
                "access": answer,
                "switch": kind in SWITCH_KINDS,
                "place": PLACE[kind],
                "reach": reach_rec["level"] if reach_rec else None,
                "reach_hosts": list(reach_rec.get("hosts") or []) if reach_rec else [],
            }
            if kind == "extension":
                # C2-30: attach cached MCP load status fields (zero live network I/O).
                uid = str(unit["id"] or "")
                st = mcp_statuses.get(uid) or {}
                cfg = mcp_cfgs.get(uid)
                row_state = _MCP_STATE_OFF if not global_on else (st.get("state") if st else None)
                row_reason = st.get("reason") if (st and global_on) else None
                row_last_error = st.get("last_error") if (st and global_on) else None
                needs_sign_in = False
                if global_on:
                    err_words = str(row_last_error or "")
                    if cfg is not None and _mcp_sign_in.is_sign_in_row(cfg):
                        have_tok = _mcp_sign_in.signed_in(vault, uid)
                        needs_sign_in = bool(
                            (not have_tok)
                            or (
                                _mcp_sign_in.SIGN_IN_FIRST in err_words
                                and str(row_state or "") in ("failed", "failing")
                            )
                        )
                    elif _mcp_sign_in.SIGN_IN_FIRST in err_words and str(row_state or "") in ("failed", "failing"):
                        needs_sign_in = True
                row["state"] = row_state
                row["reason"] = row_reason
                row["last_error"] = row_last_error
                row["needs_sign_in"] = needs_sign_in
            rows.append(row)
    skills_elsewhere = sum(
        1 for u in inv["units"] if u["kind"] == "skill" and u["origin"] == "elsewhere"
    )
    installed_kits: list[dict[str, Any]] = []
    screens: list[dict[str, Any]] = []
    notices: list[dict[str, Any]] = []
    suggestions: list[dict[str, Any]] = []
    custom_tools: list[dict[str, Any]] = []
    if home:
        try:
            from .script_tools import list_custom_script_tools

            for k in list_installed_kits(home):
                kid = k["id"]
                reach_rec = get_reach(home, "kit", kid)
                installed_kits.append({
                    "id": kid,
                    "name": k["name"],
                    "version": k["version"],
                    "description": k["description"],
                    "enabled": bool(k["enabled"]),
                    "units": k["units"],
                    "reach": reach_rec["level"] if reach_rec else "sealed",
                    "reach_hosts": list(reach_rec.get("hosts") or []) if reach_rec else [],
                    "has_previous_version": bool(list_previous_versions(home, kid)),
                    "can_check_updates": bool(k.get("source_path")),
                })
            screens = list_screens(home)
            notices = list_notices(home)
            suggestions = list_suggestions(home, status="pending")
            custom_tools = list((list_custom_script_tools(home) or {}).get("tools") or [])
        except Exception:  # noqa: BLE001
            pass

    wanted = (*LISTED_KINDS, "skill")
    return {
        "plugins": rows,
        "kinds": [
            {"kind": k, "more": bool(read[k]["more"])} for k in wanted if k in read
        ],
        "skills_elsewhere": skills_elsewhere,
        "skills_place": PLACE["skill"],
        "unreadable": [u for u in unreadable if u["kind"] in wanted],
        "popular": _popular_entries(platform),
        "projects": _projects_list(platform),
        "project": project or "",
        "kits": installed_kits,
        "screens": screens,
        "notices": notices,
        "suggestions": suggestions,
        "custom_tools": custom_tools,
    }


__all__ = ["LISTED_KINDS", "PLACE", "SWITCH_KINDS", "plugged_in", "program_name"]
