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
    """What the card asks: where, how much, and whether it is Local only.
    Next leaps 41-d: a coding session's card names its branch, its commits
    and its uncommitted changes (never its two files as "files"), and where
    an outside coding tool's session carries on."""
    from ..agents.hand_over import _mb

    code = view.get("code")
    if isinstance(code, dict):
        return code_card_words(name, view, code)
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


def code_card_words(name: str, view: dict[str, Any], code: dict[str, Any]) -> str:
    from ..agents.hand_over import _mb

    branch = str(code.get("branch") or "")
    commits = int(code.get("commits") or 0)
    changes = int(code.get("changes") or 0)
    what = (f"the branch {branch}" if branch else "its branch") + (
        f" with {commits} commit{'s' if commits != 1 else ''}")
    what += (f" and {changes} uncommitted change{'s' if changes != 1 else ''}" if changes
             else " and no uncommitted changes")
    words = f"Send this coding session to {name}: {what} ({_mb(int(view.get('total_bytes') or 0))})"
    if code.get("handoff"):
        words += ", with a note of what was done so far"
    if view.get("local_only"):
        words += ". It is Local only"
    words += ". It carries on there by itself on a branch of its own, and the result comes back here"
    for key in ("repo_note", "filter_note", "tool_note"):
        note = str(code.get(key) or "").strip()
        if note:
            words = f"{words}. {note.rstrip('.')}"
    return words


class SendToComputerTool(Tool):
    name = TOOL_NAME
    description = (
        "Send THIS whole chat to one of the user's paired computers (for example \"send this chat "
        "to my desk\"): its history and the files it used go there, the chat carries on there by "
        "itself, and the result comes back into this chat. In a coding session (Chat › Code) it "
        "sends the session instead: its branch with its commits, the uncommitted changes in its "
        "folder and a note of what was done; it carries on there on a branch of its own. Only when "
        "the user asks to send or hand over the chat or session. The user is asked every time. A "
        "computer that does not allow it, or a Local only chat to a computer off the user's "
        "network, is refused in words."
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
                # own_turn: in a coding session, THIS reply is the one running.
                view = await preview(self.platform, tid, name, own_turn=True)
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
        out = await send_chat(self.platform, tid, name, own_turn=True)
        if not out.get("ok"):
            return ToolResult(ok=False, error=str(out.get("words") or ""))
        return ToolResult(ok=True, output=str(out.get("words") or ""), data={"id": out.get("id")})


__all__ = ["SendToComputerTool", "TOOL_NAME", "card_words", "code_card_words"]
