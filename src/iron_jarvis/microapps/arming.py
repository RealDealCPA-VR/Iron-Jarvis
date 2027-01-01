"""Chat arming matcher and prompt guidance for On-Demand Sealed Micro-Apps.

Pure, linear regex matching (zero imports from legacy chat/agent monoliths).
Wired into ``tools/autoselect.py``, ``daemon/chat_turn.py`` (shared by both
POST and stream chat lanes), and ``daemon/chat_prompt.py``.
"""

from __future__ import annotations

import re
from typing import Any

MICROAPP_TOOLS: tuple[str, ...] = ("microapp_render", "microapp_update")

#: Crisp prompt guidance injected into ``# Tools`` (before ``plan_history``)
#: whenever ``microapp_render`` or ``microapp_update`` is armed. Zero retired
#: vocabulary words and zero spaced em/en dashes.
MICROAPP_TOOL_NOTE = (
    "INTERACTIVE VIEWS: when the user asks for an interactive view, table, "
    "chart, dashboard, slider, reconciler, checklist, or live UI, call "
    "`microapp_render` (or `microapp_update` to revise an existing one) so it "
    "opens directly inside Iron Jarvis's side canvas instead of writing a "
    "standalone .html file."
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
    r"planner|matrix|sheet|viewer|filter|summary|report|workbench|screen|html)"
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
    """Append ``microapp_render`` and ``microapp_update`` to *auto* when
    ``wants_microapp`` fires on a PC chat turn with ``auto_tools`` enabled.

    Returns the tool names appended. Respects weak-model envelope ceilings and
    never arms on paired phones (whose ``/microapps/*`` routes are PC-only).
    """
    if not getattr(body, "auto_tools", False):
        return []
    if str(getattr(body, "surface", "") or "").strip().lower() == "build":
        return []
    try:
        from ..phone.context import from_phone

        if from_phone():
            return []
    except Exception:  # noqa: BLE001
        pass

    tid = str(getattr(body, "thread_id", "") or "").strip()
    has_existing = thread_has_microapps(getattr(d.platform, "engine", None), tid) if tid else False
    if not wants_microapp(last_user, has_existing=has_existing):
        return []

    added: list[str] = []
    registry = d.platform.registry
    for tool_name in MICROAPP_TOOLS:
        if tool_name in explicit or tool_name in auto:
            continue
        if registry.get(tool_name) is None:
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
    "thread_has_microapps",
    "wants_microapp",
]
