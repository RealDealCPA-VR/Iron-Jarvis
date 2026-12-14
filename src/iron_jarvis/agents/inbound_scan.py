"""OUTSIDE ANSWERS THAT COME HOME LATER ARE SCANNED (H-34 part B, H-31's open
item).

An answer another computer sends while Iron Jarvis waits on the call that
handed it the work is a tool's result, and the chat lanes and the agent
runtime scan it (``computeruse.safety.fence_outside_words``). Two kinds of
outside words arrived by another way and were set apart (attributed, or
fenced) but never SCANNED:

* an answer another computer sends home LATER, through the inbound door
  (``routes/agents.remote_inbound``: the room, the chat it was asked from,
  the phone; a chat sent with Send to desk comes back the same way);
* what a helper wrote, when a coding tool reads ``code_handoff_check``
  through Iron Jarvis's own MCP server (``mcpserver/server._call_tool``).

Both are now scanned as a tool's result is: words that read like an order
are HELD BACK (the fence's own withheld words, :func:`withheld`), trust is
lowered where there is a trust to lower, and ``trust.lowered`` is published.
Pure but for :func:`publish_lowered`; never raises.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger("ironjarvis.agents")


def withheld(inj: dict[str, Any]) -> str:
    """The words a held-back answer is replaced with: the same words a
    flagged tool result is (``computeruse.safety``)."""
    from ..computeruse.safety import _withheld

    return _withheld(inj)


def scan_answer(message: Any, ending: Any = None) -> tuple[str, Any, dict[str, Any]]:
    """``(message, ending, verdict)`` for an answer another computer sent
    home: its message and its own sentence for how its run ended
    (``ending["outcome_words"]``, which opens the line) scanned together by
    ``detect_injection``. Flagged: the message is :func:`withheld` and that
    sentence dropped (the line then opens with Iron Jarvis's own words for
    the outcome). Otherwise both exactly as they came. Never raises (a scan
    that fails holds the words back)."""
    text = str(message or "")
    words = ""
    if isinstance(ending, dict):
        words = str(ending.get("outcome_words") or "")
    try:
        from ..computeruse.safety import detect_injection

        inj = detect_injection("\n".join(b for b in (words, text) if b))
    except Exception:  # noqa: BLE001 — unsure: held back
        log.warning("an answer from another computer could not be scanned; it is held back", exc_info=True)
        inj = {"flagged": True, "category": "unscanned", "reason": "the answer could not be checked"}
    if not inj.get("flagged"):
        return text, ending, inj
    if isinstance(ending, dict) and words:
        ending = {**ending, "outcome_words": ""}
    return withheld(inj), ending, inj


async def publish_lowered(bus: Any, *, session_id: str, tool: str, inj: dict[str, Any],
                          **extra: Any) -> None:
    """Publish ``trust.lowered`` once for outside words that were held back:
    ``session_id`` the record it is filed under ("chat" for a chat, as both
    chat lanes file theirs), ``tool`` where the words came from, and the
    one-sentence reason (``core.trust.taint_reason``). Never raises."""
    if bus is None:
        return
    try:
        from ..core.events import EventType
        from ..core.trust import taint_reason

        category = str(inj.get("category") or "")
        await bus.publish(
            EventType.TRUST_LOWERED,
            {"session_id": session_id, "tool": tool, "category": category,
             "reason": taint_reason(tool, category), **{k: v for k, v in extra.items() if v}},
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001 — an event never fails the answer
        log.debug("trust.lowered could not be published", exc_info=True)


__all__ = ["publish_lowered", "scan_answer", "withheld"]
