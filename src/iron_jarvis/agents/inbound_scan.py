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
are HELD BACK (the fence's own withheld words, :func:`withheld`) and ONE
``context.blocked`` is published (:func:`publish_held_back`; H-34 review:
not ``trust.lowered``, since no turn's trust drops). Pure but for
:func:`publish_held_back`; never raises.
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


async def publish_held_back(bus: Any, *, source: str, inj: dict[str, Any], chat_thread_id: str = "",
                            **extra: Any) -> None:
    """Publish ONE ``context.blocked`` for outside words that were held back,
    in the shape the bell already shows ("Blocked 1 suspicious passage from
    <source>", what it looked like, and "It was kept out of what the AI
    read."). H-34 review: never ``trust.lowered`` — no turn's trust dropped
    (the words came home after the call that sent the work, or crossed the
    MCP server to a coding tool), and a "chat" ``trust.lowered`` is read as a
    low-trust reply by whatever chat reply overlaps it (``agents/fix_request``).
    ``chat_thread_id``: the chat the words came home to; the event then
    names it (``thread_id``, as both chat lanes' ``turn_keys`` do) so the
    bell's row opens that chat; with none it is filed under no record and
    the row opens the activity log. Never raises."""
    if bus is None:
        return
    try:
        from ..core.events import EventType

        chat = str(chat_thread_id or "")
        sid = "chat" if chat else None
        await bus.publish(
            EventType.CONTEXT_BLOCKED,
            {"session_id": sid or "", "source": source, "count": 1,
             "categories": [str(inj.get("category") or "")],
             **({"thread_id": chat} if chat else {}), **{k: v for k, v in extra.items() if v}},
            session_id=sid,
        )
    except Exception:  # noqa: BLE001 — an event never fails the answer
        log.debug("context.blocked could not be published", exc_info=True)


__all__ = ["publish_held_back", "scan_answer", "withheld"]
