"""Next leaps 41-c: ``send_to_computer``, "send this chat to my desk" in chat.

The same hand-over as the chat's "Send to <computer>" press
(``agents/hand_over.send_chat``), asked for in words. It sends this chat's
words and files to another computer, so it asks EVERY time ("Allow once" and
Deny only, ``SpendCheck.once_only``; ``tools/destinations.py`` lists it),
naming what goes; with nobody there to answer (a schedule, the phone) it is
refused in words. It is kept away from a task another computer sent (not on
``core/trust.REMOTE_RUN_KEEP``) and from a low-trust run
(``core/trust.LOW_TRUST_DENY``).
"""

from __future__ import annotations

from typing import Any

from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

TOOL_NAME = "send_to_computer"

NO_CHAT = "Only a saved chat can be sent to another computer. This one is not saved yet."
NO_NAME = "Name the paired computer to send this chat to (for example: desk)."


def card_words(name: str, view: dict[str, Any]) -> str:
    """What the card asks: where, how much, and whether it is Local only."""
    from ..agents.hand_over import _mb

    files = view.get("files") or []
    what = f"{int(view.get('sent_messages') or 0)} messages"
    if files:
        what += f" and {len(files)} file{'s' if len(files) != 1 else ''} ({_mb(int(view.get('total_bytes') or 0))})"
    folder = str(view.get("folder_name") or "")
    words = f"Send this chat to {name}: {what}"
    if folder:
        words += f", from the folder {folder}"
    if view.get("local_only"):
        words += ". It is Local only"
    return words + ". It carries on there and the result comes back here"


class SendToComputerTool(Tool):
    name = TOOL_NAME
    description = (
        "Send THIS whole chat to one of the user's paired computers (for example \"send this chat "
        "to my desk\"): its history and the files it used go there, the chat carries on there by "
        "itself, and the result comes back into this chat. Only when the user asks to send or hand "
        "over the chat. The user is asked every time. A computer that does not allow it, or a Local "
        "only chat to a computer off the user's network, is refused in words."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "computer": {
                "type": "string",
                "description": "The paired computer's name, as the chat calls it (\"desk\").",
            },
        },
        "required": ["computer"],
    }
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.EXTERNAL_COMMIT

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """Every call asks ("Allow once" only), naming what goes; nobody
        there to answer is refused in words."""
        from ..agents.hand_over import preview
        from ..webhooks.tools import ADDRESS_REASON

        name = " ".join(str(args.get("computer") or "").split())[:80]
        tid = str(getattr(ctx, "thread_id", "") or "")
        words = f"Send this chat to {name or 'another computer'}"
        if name and tid:
            try:
                view = await preview(self.platform, tid, name)
                if not view.get("refusal"):
                    words = card_words(str(view.get("peer") or name), view)
            except Exception:  # noqa: BLE001 — the plain words then
                pass
        return SpendCheck(
            ask=True, words=words, once_only=True, reason=ADDRESS_REASON,
            dont_ask_skips=True, attended_only=True,
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..agents.hand_over import send_chat

        name = " ".join(str(args.get("computer") or "").split())[:80]
        if not name:
            return ToolResult(ok=False, error=NO_NAME)
        tid = str(getattr(ctx, "thread_id", "") or "")
        if not tid:
            return ToolResult(ok=False, error=NO_CHAT)
        out = await send_chat(self.platform, tid, name)
        if not out.get("ok"):
            return ToolResult(ok=False, error=str(out.get("words") or ""))
        return ToolResult(ok=True, output=str(out.get("words") or ""), data={"id": out.get("id")})


__all__ = ["SendToComputerTool", "TOOL_NAME", "card_words"]
