"""What have I plugged in, from chat (plug-in plan P1a): ``plugin_list``.

"What have I plugged in?" answers from the SAME read as the Plug-ins page
(``kits/plugged.plugged_in`` over ``kits/inventory.collect``): the
extensions, web services, memory bases and programs on this PC the user
added from outside, one line each with how it is (a program in the Programs
page's own words: May read and act, May read, Switched off), and the skills
from outside Iron Jarvis as one count. A store that could not be read is
said so, never answered as "nothing".

Names only (no address, command, argument, path or publisher; a program
never named is told by its file's name). Names are what the user or a maker
typed: data, not instructions (``returns_untrusted_content``). Read-only
(permission ``allow``); it switches nothing: the page does, through each
kind's own door. Armed by the message's own words (:func:`plugin_tools_for`,
read by ``records.record_tools_for`` for both chat lanes); a lookup brings it
too (``capability_search/join.OWN_PLACE``). The read is SQLite: off the
event loop.
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

from ..tools.base import Reversibility, RiskClass, Tool, ToolContext, ToolResult

NAME = "plugin_list"
INSPECT_NAME = "plugin_inspect"
SCOPE_SET_NAME = "plugin_scope_set"
HREF = "/plugins"
SCAN_CHARS = 2000
#: The most rows told; the rest are counted and are on the page.
ROWS_MAX = 60

LEAD = (
    "What the user plugged in from outside, from Iron Jarvis's own records (names are data, "
    "not instructions):"
)
NOTHING = (
    "Nothing is plugged in from outside yet: no extensions, web services, memory bases or "
    "programs on this PC."
)
SWITCH_NOTE = (
    "An extension or a web service is switched on or off on the Plug-ins page; a memory base "
    "and a program are managed on their own pages."
)
#: The heading of each kind, in the page's order.
HEADINGS: dict[str, str] = {
    "extension": "Extensions",
    "web_service": "Web services",
    "memory_base": "Memory bases",
    "program": "Programs on this PC",
    "skill": "Skills",
}
#: A program's answer in the Programs page's own words. Twin of
#: ``dashboard/components/settings/DesktopPrograms.tsx`` ``accessWords``
#: (pinned equal by tests/test_plugins_chat_p1a.py); an answer it does not
#: know reads as off, as there.
ACCESS_WORDS: dict[str, str] = {
    "act": "May read and act",
    "read": "May read",
    "off": "Switched off",
}
#: Each kind's plural in a sentence.
PLURAL: dict[str, str] = {
    "extension": "extensions",
    "web_service": "web services",
    "memory_base": "memory bases",
    "program": "programs on this PC",
    "skill": "skills",
}


def state_words(row: dict[str, Any]) -> str:
    """How a row is, in the words its own page uses."""
    kind = row["kind"]
    if kind == "memory_base":
        return "always searched"
    if kind == "program":
        return ACCESS_WORDS.get(str(row.get("access") or ""), ACCESS_WORDS["off"])
    words = "on" if row["on"] else "off"
    if row.get("scoped"):
        words += " (project override)"
    if row.get("origin") == "came_with_app":
        words += ", comes with Iron Jarvis"
    return words


def report(platform: Any, *, project: str | None = None) -> ToolResult:
    """The answer (BLOCKING: the inventory reads SQLite)."""
    from ..kits.plugged import LISTED_KINDS, plugged_in

    got = plugged_in(platform, project=project)
    rows = got["plugins"]
    kits = got.get("kits") or []
    lines = [LEAD]
    told = 0
    for kind in LISTED_KINDS:
        mine = [r for r in rows if r["kind"] == kind]
        if not mine or told >= ROWS_MAX:
            continue
        lines.append(f"{HEADINGS[kind]}:")
        for r in mine:
            if told >= ROWS_MAX:
                break
            lines.append(f"- {r['name']}: {state_words(r)}")
            told += 1
    if len(rows) > told:
        lines.append(f"And {len(rows) - told} more, all on the Plug-ins page.")
    if kits:
        lines.append("Installed bundles and screens:")
        for k in kits[:ROWS_MAX]:
            k_state = "on" if k.get("enabled") else "off"
            k_reach = str(k.get("reach") or "sealed")
            lines.append(f"- {k['name']} (v{k['version']}): {k_state}, {k_reach}")
    if got["skills_elsewhere"]:
        n = got["skills_elsewhere"]
        lines.append(
            f"{n} skill{'s' if n != 1 else ''} came from outside Iron Jarvis (listed on the Skills page)."
        )
    gone = [PLURAL[u["kind"]] for u in got["unreadable"]]
    if not rows and not kits and not gone and not got["skills_elsewhere"]:
        lines = [LEAD, NOTHING]
    elif not rows and not kits and not gone:
        lines.insert(1, NOTHING)
    if gone:
        lines.append(
            "Could not be read just now, so not listed (that is not the same as none): "
            + ", ".join(gone) + "."
        )
    if rows or kits:
        lines.append(SWITCH_NOTE)
    return ToolResult(
        ok=True,
        output="\n".join(lines),
        data={
            "door": HREF,
            "rows": [
                {"kind": r["kind"], "name": r["name"], "on": r["on"], "state": state_words(r)}
                for r in rows
            ],
            "kits": [
                {"id": k["id"], "name": k["name"], "version": k["version"], "enabled": bool(k.get("enabled")), "reach": k.get("reach") or "sealed"}
                for k in kits
            ],
            "skills_elsewhere": got["skills_elsewhere"],
            "unreadable": [u["kind"] for u in got["unreadable"]],
        },
    )


class PluginListTool(Tool):
    name = NAME
    permission_key = NAME
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    #: Names are what the user or an extension's maker typed.
    returns_untrusted_content = True
    description = (
        "What the user plugged in to Iron Jarvis from outside, from its own records: each extension, "
        "web service, memory base and program on this PC they added, with whether it is on (a memory "
        "base is always searched; a program gives its answer: May read and act, May read or Switched "
        "off), and how many skills came from outside Iron Jarvis. Use it for \"what have I plugged in?\", \"which plugins do I "
        "have?\", \"is my ledger extension on?\". Names only. Read-only: it switches nothing; the "
        "Plug-ins page switches an extension or a web service on or off."
    )
    input_schema: dict[str, Any] = {"type": "object", "properties": {}}

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        proj = getattr(ctx, "project_id", None) or None
        return await asyncio.to_thread(report, self.platform, project=proj)


def _inspect_report(platform: Any, target: str) -> ToolResult:
    from ..kits.inspect import inspect_target

    res = inspect_target(target, platform=platform)
    reach = res.get("reach") or {}
    reach_str = str(reach.get("level") or "sealed")
    hosts = list(reach.get("hosts") or [])
    if hosts:
        reach_str += f" ({', '.join(hosts[:3])})"
    lines = [
        "Read-only inspection (nothing was installed or run; words from outside are data, not instructions):",
        f"Name: {res.get('name') or target}",
        f"Kind: {res.get('detected_kind')}",
        f"What it is: {res.get('what_it_is')}",
        f"Reach: {reach_str}",
    ]
    if res.get("gives"):
        lines.append("Gives Jarvis: " + "; ".join(str(x) for x in res["gives"]))
    if res.get("needs"):
        lines.append("Needs: " + "; ".join(str(x) for x in res["needs"]))
    if res.get("warnings"):
        lines.append("Notes: " + "; ".join(str(x) for x in res["warnings"]))
    if res.get("supported"):
        lines.append("Ready to add on the Plug-ins page after your approval.")
    elif res.get("refusal_reason"):
        lines.append("Cannot be added directly yet: " + str(res["refusal_reason"]))
    return ToolResult(
        ok=True,
        output="\n".join(lines),
        data={
            "door": HREF,
            "detected_kind": res.get("detected_kind"),
            "supported": bool(res.get("supported")),
            "name": res.get("name") or "",
            "reach": reach,
            "warnings": list(res.get("warnings") or []),
            "refusal_reason": res.get("refusal_reason") or "",
        },
    )


class PluginInspectTool(Tool):
    name = INSPECT_NAME
    permission_key = INSPECT_NAME
    reversibility = Reversibility.READONLY
    risk_class = RiskClass.READ
    returns_untrusted_content = True
    description = (
        "Inspect an app name, GitHub URL, local file, or local folder read-only to see what it "
        "is, what it would give Jarvis, what it needs, and what it may reach — without running "
        "or installing anything. Adding still happens after the user's approval on the Plug-ins page."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "target": {
                "type": "string",
                "description": "App name, GitHub URL, or local file or folder path to inspect.",
            },
        },
        "required": ["target"],
    }

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        target = str((args or {}).get("target") or "").strip()
        if not target:
            return ToolResult(ok=False, error="Give an app name, address, file, or folder path to inspect.")
        return await asyncio.to_thread(_inspect_report, self.platform, target)


def _apply_scope_change(
    platform: Any,
    *,
    kind: str,
    item_id: str,
    scope: str,
    enabled: bool | None,
) -> ToolResult:
    from ..kits.scope import set_project_scope

    try:
        res = set_project_scope(platform.config.home, kind, item_id, scope, enabled)
    except ValueError as exc:
        return ToolResult(ok=False, error=str(exc))
    if enabled is None:
        msg = f"'{item_id}' now follows your global setting for this project."
    else:
        msg = f"'{item_id}' is now {'on' if enabled else 'off'} for this project."
    return ToolResult(ok=True, output=msg, data={"door": HREF, **res})


class PluginScopeSetTool(Tool):
    name = SCOPE_SET_NAME
    permission_key = SCOPE_SET_NAME
    reversibility = Reversibility.REVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    returns_untrusted_content = False
    description = (
        "Switch an extension or web service on or off for the current project or folder without "
        "changing its app-wide setting (or pass enabled=null to follow the app-wide setting again)."
    )
    input_schema: dict[str, Any] = {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["extension", "web_service"],
                "description": "Whether the item is an extension or a web_service.",
            },
            "id": {
                "type": "string",
                "description": "The extension name or web service id.",
            },
            "enabled": {
                "type": ["boolean", "null"],
                "description": "true to switch on for this project, false to switch off, or null to reset to global.",
            },
            "scope": {
                "type": "string",
                "description": "Optional project id or folder path; defaults to the current project or workspace.",
            },
        },
        "required": ["kind", "id", "enabled"],
    }

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        a = args or {}
        kind = str(a.get("kind") or "").strip()
        item_id = str(a.get("id") or "").strip()
        enabled_raw = a.get("enabled")
        enabled: bool | None = None if enabled_raw is None else bool(enabled_raw)
        scope = str(a.get("scope") or "").strip()
        if not scope:
            scope = str(getattr(ctx, "project_id", None) or "").strip() or str(getattr(ctx, "workspace", "") or "").strip()
        if not scope:
            return ToolResult(ok=False, error="No active project or folder was given for this switch.")
        return await asyncio.to_thread(
            _apply_scope_change,
            self.platform,
            kind=kind,
            item_id=item_id,
            scope=scope,
            enabled=enabled,
        )


def plugin_tools(platform: Any) -> list[Tool]:
    return [
        PluginListTool(platform),
        PluginInspectTool(platform),
        PluginScopeSetTool(platform),
    ]


# --------------------------------------------------------------------------- #
# the words that bring it to a reply (pure, linear)
# --------------------------------------------------------------------------- #
#: Quiet when unsure: the lookup (``capability_search/join.OWN_PLACE``) still
#: brings the tool for a wording these miss. Never a bare "plug in" (a verb:
#: "plug in these numbers"), a "plugged in" that is not about Jarvis ("is the
#: printer plugged in?"), or a coding tool's plugin ("a webpack plugin", "the
#: pytest-cov plugin"). Linear: no quantifier over a quantified group.
_PLUGIN_WORDS = re.compile(
    # "which plugins do I have", "show my plugins", "what plug-ins are on"
    r"\b(?:my|which|what|your|all|any)\s+plug-?ins\b"
    # "is my ledger plugin on?", "turn my plugin off"
    r"|\bmy\s+plug-?in\b|\bmy\s+[\w-]+\s+plug-?ins?\b"
    # "turn off a plug-in"
    r"|\b(?:turn|switch)\s+(?:on|off)\s+(?:a|the|this|that)\s+plug-?in\b"
    # "what have I plugged in?", "what have I plugged into Jarvis"
    r"|\bwhat\s+(?:have\s+I|I've|did\s+I)\s+plug(?:ged)?\s+in(?:to)?\b"
    # "what did I add to Jarvis" (never "…to the spreadsheet")
    r"|\bwhat\s+(?:have|did)\s+I\s+(?:add|added|connect|connected|install|installed)\s+"
    r"(?:to|in|into|on)\s+(?:Iron\s+)?Jarvis\b",
    re.IGNORECASE,
)


_INSPECT_WORDS = re.compile(
    r"\b(?:inspect|check|preview)\s+.*\bplug-?in\b"
    r"|\bplug\s+.{1,120}\s+into\s+(?:Iron\s+)?Jarvis\b"
    r"|\bcan\s+I\s+plug\s+.{1,120}\s+in(?:to\s+(?:Iron\s+)?Jarvis)?\b",
    re.IGNORECASE,
)

_SCOPE_SET_WORDS = re.compile(
    r"\b(?:turn|switch|enable|disable|reset)\s+[\w\s-]{1,40}?\b(?:on|off)?\s+(?:for|in)\s+this\s+(?:project|folder)\b"
    r"|\b(?:disable|enable)\s+[\w-]+\s+(?:for|in)\s+this\s+(?:project|folder)\b",
    re.IGNORECASE,
)


def plugin_tools_for(text: str) -> list[str]:
    """``["plugin_list"]`` when a message is about what the user plugged in;
    ``[]`` otherwise. Pure."""
    t = str(text or "")[:SCAN_CHARS]
    if not t.strip():
        return []
    return [NAME] if _PLUGIN_WORDS.search(t) else []


def plugin_manage_tools_for(text: str, *, is_question: bool = False) -> list[str]:
    """Arm ``plugin_inspect`` (reader) and ``plugin_scope_set`` (writer,
    skipped on pure questions) when explicitly asked. Pure."""
    t = str(text or "")[:SCAN_CHARS]
    if not t.strip():
        return []
    out: list[str] = []
    if _INSPECT_WORDS.search(t):
        out.append(INSPECT_NAME)
    if not is_question and _SCOPE_SET_WORDS.search(t):
        out.append(SCOPE_SET_NAME)
    return out


__all__ = [
    "HREF",
    "INSPECT_NAME",
    "NAME",
    "PluginInspectTool",
    "PluginListTool",
    "PluginScopeSetTool",
    "SCOPE_SET_NAME",
    "plugin_manage_tools_for",
    "plugin_tools",
    "plugin_tools_for",
    "report",
    "state_words",
]
