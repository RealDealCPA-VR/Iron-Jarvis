"""Chat arming matcher and prompt guidance for On-Demand Sealed Micro-Apps.

Pure, linear regex matching (zero imports from legacy chat/agent monoliths).
Wired into ``tools/autoselect.py``, ``daemon/chat_turn.py`` (shared by both
POST and stream chat lanes plus ``Chat > Code`` harness turns),
``daemon/chat_prompt.py``, and ``harness/mode.py``.
"""

from __future__ import annotations

import re
from typing import Any

MICROAPP_TOOLS: tuple[str, ...] = ("microapp_render", "microapp_update")

#: Crisp prompt guidance injected into ``# Tools`` (before ``plan_history``)
#: whenever ``microapp_render`` or ``microapp_update`` is armed. Zero retired
#: vocabulary words and zero spaced em/en dashes.
MICROAPP_TOOL_NOTE = (
    "INTERACTIVE VIEWS: `microapp_render` and `microapp_update` are already "
    "available right now; do not call `find_capability` to look them up. "
    "When the user asks for an interactive view, table, chart, dashboard, "
    "slider, reconciler, checklist, or live UI, call `microapp_render` "
    "(or `microapp_update` to revise an existing one) in one pass with "
    "concise self-contained HTML using the bundled `--ij-*` theme CSS "
    "variables so it opens directly inside Iron Jarvis's side canvas "
    "instead of writing a standalone .html file."
)

#: Negated or purely definitional questions about interactive views.
_NEGATED_RX = re.compile(
    r"(?i)\b(?:don'?t|do\s+not|never|avoid|without)\s+"
    r"(?:open|build|create|make|render|show|use)\b[^.!?\n]{0,60}"
    r"\b(?:interactive|micro[\s-]?app|mini[\s-]?app|dashboard|side\s+(?:panel|canvas)|slider|reconciler)\b"
)
_DEFINITIONAL_RX = re.compile(
    r"(?i)^\s*(?:what\s+(?:is|are)|define|explain\s+(?:what|how))\s+"
    r"(?:an?\s+)?(?:interactive\s+(?:view|table|dashboard|chart)|micro[\s-]?app|mini[\s-]?app|reconciler)\b"
)

#: Strong, unambiguous signals that the user wants an interactive view in the side canvas.
_STRONG_SIGNAL_RX = re.compile(
    r"(?i)\b(?:"
    r"micro[\s-]?apps?"
    r"|mini[\s-]?apps?"
    r"|interactive\s+(?:view|views|table|tables|chart|charts|dashboard|dashboards|"
    r"board|checklist|tracker|reconciler|widget|explorer|comparison|tool|ui|"
    r"planner|matrix|sheet|viewer|filter|summary|report|workbench|screen|html|visualizer)"
    r"|side\s+(?:panel|canvas)"
    r"|threshold\s+slider"
    r"|filterable\s+(?:table|view|list|board|dashboard)"
    r"|sortable\s+(?:table|view|list|board)"
    r"|clickable\s+(?:checklist|table|board|view|dashboard)"
    r"|live\s+ui"
    r")\b"
)

#: Action verbs paired with interactive UI nouns/controls.
_ACTION_VERB_RX = re.compile(
    r"(?i)\b(?:open|build|create|make|show|render|display|put|turn|give\s+me|spin\s+up|launch|draw|design)\b"
)
_UI_CONTROL_RX = re.compile(
    r"(?i)\b(?:"
    r"sliders?"
    r"|reconcilers?"
    r"|dashboards?"
    r"|visualizers?"
    r"|visual\s+boards?"
    r"|comparison\s+tables?"
    r"|review\s+views?"
    r"|with\s+(?:a\s+)?(?:sliders?|filters?|toggles?|checkboxes|tabs|sorting|filtering)"
    r"|interactive\b"
    r")\b"
)

#: Follow-up revision phrasings when the current thread already has a micro-app.
_FOLLOWUP_VERB_RX = re.compile(
    r"(?i)\b(?:update|edit|change|modify|revise|tweak|adjust|rename|refresh|refine|"
    r"add\s+(?:a\s+)?(?:column|filter|slider|button|tab|row|chart|toggle|section|search|sort)|"
    r"remove\s+(?:the\s+)?(?:column|filter|slider|button|tab|row|chart|toggle|section))\b"
)
_FOLLOWUP_TARGET_RX = re.compile(
    r"(?i)\b(?:the\s+view|this\s+view|interactive\s+view|the\s+table|the\s+dashboard|"
    r"the\s+slider|the\s+panel|the\s+canvas|the\s+chart|the\s+checklist|the\s+board|"
    r"the\s+reconciler|the\s+widget|the\s+micro[\s-]?app)\b"
)

#: Companion everyday-tool signals when a micro-app turn also needs calculations,
#: local files, or public web data on Round 1 (avoids wasted capability lookups).
_CALC_COMPANION_RX = re.compile(
    r"(?i)\b(?:compar(?:e|ing|ison)|year[\s-]+over[\s-]+year|yoy|percent(?:age)?|growth|"
    r"ratio|threshold|variance|margin|total|sum|average|budget|tax|gdp|cpi|inflation|"
    r"deflator|interest\s+rate|reconcil(?:e|er|iation)|calculat(?:e|ing)|numbers?|metrics?)\b"
)
_FILE_COMPANION_RX = re.compile(
    r"(?i)\b(?:files?|folders?|documents?|pdfs?|excel|xlsx|csv|spreadsheets?|workbooks?|"
    r"invoices?|statements?|receipts?|reports?|attached|workspace|my\s+data)\b"
)
_WEB_COMPANION_RX = re.compile(
    r"(?i)\b(?:"
    r"gdp|cpi|inflation|interest\s+rates?|unemployment|stock|stocks|market|s&p|treasury|"
    r"macroeconomic|economic|population|benchmarks?|public\s+data|statistics|"
    r"look\s+up|search\s+(?:the\s+)?web|from\s+the\s+web|online|latest|current\s+rates?|"
    r"u\.?s\.?\s+(?:gdp|cpi|inflation|economy|rates?|data)|"
    r"in\s+the\s+u\.?s\.?\b|"
    r"world\s+bank|fred|bea|bls|census|"
    r"(?:19|20)\d{2}\s*(?:to|-|through)\s*(?:19|20)\d{2}"
    r")\b"
)


def wants_microapp(message: str, *, has_existing: bool = False) -> bool:
    """Return True when *message* asks to open or revise an in-app interactive view.

    Stays False on plain Q&A, normal prose summaries, and normal file edits.
    Pure and linear in message length.
    """
    text = (message or "")[:4000].strip()
    if not text:
        return False
    if _NEGATED_RX.search(text) or _DEFINITIONAL_RX.search(text):
        return False
    if _STRONG_SIGNAL_RX.search(text):
        return True
    if _ACTION_VERB_RX.search(text) and _UI_CONTROL_RX.search(text):
        return True
    if has_existing and _FOLLOWUP_VERB_RX.search(text) and _FOLLOWUP_TARGET_RX.search(text):
        return True
    return False


def thread_has_microapps(engine: Any, thread_id: str) -> bool:
    """Fast indexed check of whether *thread_id* already has any micro-app row.

    BLOCKING (one indexed LIMIT 1 query): called off the event loop inside
    ``_resolve_armed_tools``. Fail-safe False; never raises.
    """
    tid = str(thread_id or "").strip()
    if not tid or engine is None:
        return False
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from .models import MicroAppRecord

        with session_scope(engine) as db:
            found = db.exec(
                select(MicroAppRecord.id)
                .where(MicroAppRecord.thread_id == tid)
                .limit(1)
            ).first()
            return found is not None
    except Exception:  # noqa: BLE001 — never fail chat arming on lookup error
        return False


def _on_paired_phone() -> bool:
    try:
        from ..phone.context import from_phone

        return bool(from_phone())
    except Exception:  # noqa: BLE001
        return False


def _tool_permitted(platform: Any, tool_name: str) -> bool:
    registry = getattr(platform, "registry", None)
    if registry is None:
        return False
    tool = registry.get(tool_name)
    if tool is None:
        return False
    perms = getattr(platform, "permissions", None)
    if perms is None:
        return True
    try:
        key_fn = getattr(tool, "perm_key", None)
        key = key_fn() if callable(key_fn) else tool_name
        return getattr(perms.mode_for(key), "value", "deny") != "deny"
    except Exception:  # noqa: BLE001 — fail closed if permissions cannot answer
        return False


def _is_local_only_turn(platform: Any, body: Any, thread_id: str) -> bool:
    """Fail-closed check of whether this turn or its saved chat is Local only."""
    if bool(getattr(body, "local_only", False)):
        return True
    try:
        from ..providers import egress

        if egress.local_only_now():
            return True
        engine = getattr(platform, "engine", None)
        if thread_id and engine is not None:
            return bool(egress.thread_local_only_or_unread(engine, thread_id))
    except Exception:  # noqa: BLE001 — fail closed
        return True
    return False


def _companion_tools_for_microapp(
    platform: Any,
    body: Any,
    last_user: str,
    thread_id: str,
) -> list[str]:
    """Return everyday companion tools needed on Round 1 alongside a micro-app
    (calculations, local file readers, and web tools ONLY when web is permitted
    and the turn is NOT Local only)."""
    text = (last_user or "")[:4000]
    companions: list[str] = []
    if _CALC_COMPANION_RX.search(text):
        companions.append("calculate")
    has_files = bool(getattr(body, "attachments", None)) or bool(_FILE_COMPANION_RX.search(text))
    if has_files:
        companions.extend(("read_document", "list_folder"))
    if _WEB_COMPANION_RX.search(text) and not _is_local_only_turn(platform, body, thread_id):
        companions.extend(("web_search", "web_fetch"))
    return companions


def harness_microapp_tools_for(message: str) -> tuple[str, ...]:
    """Return ``("microapp_render", "microapp_update")`` for a ``Chat > Code``
    coding turn ONLY when the user explicitly asks for an interactive view or
    visualizer (never on paired phones; normal coding prompts return ``()`` so
    their tool specs and system prompt stay 100% byte-identical)."""
    if _on_paired_phone():
        return ()
    if wants_microapp(message, has_existing=False):
        return MICROAPP_TOOLS
    return ()


def arm_microapp_tools(
    d: Any,
    body: Any,
    last_user: str,
    explicit: list[str],
    auto: list[str],
    *,
    ceiling: int,
    max_armed: int,
) -> list[str]:
    """Append ``microapp_render``, ``microapp_update``, and needed everyday
    companion tools to *auto* when ``wants_microapp`` fires on a PC chat turn
    with ``auto_tools`` enabled.

    Returns the tool names appended. Respects weak-model envelope ceilings,
    permission denials, Local-Only egress locks, and never arms on paired
    phones (whose ``/microapps/*`` routes are PC-only).
    """
    if not getattr(body, "auto_tools", False):
        return []
    if str(getattr(body, "surface", "") or "").strip().lower() == "build":
        return []
    if _on_paired_phone():
        return []

    tid = str(getattr(body, "thread_id", "") or "").strip()
    has_existing = thread_has_microapps(getattr(d.platform, "engine", None), tid) if tid else False
    if not wants_microapp(last_user, has_existing=has_existing):
        return []

    candidates = [
        *MICROAPP_TOOLS,
        *_companion_tools_for_microapp(d.platform, body, last_user, tid),
    ]
    added: list[str] = []
    for tool_name in candidates:
        if tool_name in explicit or tool_name in auto:
            continue
        if not _tool_permitted(d.platform, tool_name):
            continue
        if ceiling < max_armed and len(explicit) + len(auto) >= ceiling:
            break
        auto.append(tool_name)
        added.append(tool_name)
    return added


__all__ = [
    "MICROAPP_TOOLS",
    "MICROAPP_TOOL_NOTE",
    "arm_microapp_tools",
    "harness_microapp_tools_for",
    "thread_has_microapps",
    "wants_microapp",
]
