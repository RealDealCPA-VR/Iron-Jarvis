"""Next leaps 41-c: ``send_to_computer``, "send this chat to my desk" in chat.

The same hand-over as the chat's "Send to <computer>" press
(``agents/hand_over.send_chat``), asked for in words. It sends this chat's
words and files to another computer, so it asks EVERY time ("Allow once" and
Deny only, ``SpendCheck.once_only``; ``tools/destinations.py`` lists it),
naming what goes. Under each approval level (H-17, made true word for word):

* the stream lane shows the card every time, at every level but Don't ask;
  under Don't ask (``dont_ask_skips``) no card is shown and the Send goes;
* an attended agent run (asked in a chat) pauses on the card every time
  (Don't ask never reaches a run: ``runtime.inherited_approval_mode``);
* the POST lane (the phone, a script) shows no card: a Send its caller did
  not arm never runs; armed by the caller, it is refused in words
  (``chat_turn.ONCE_NOT_ASKED_TAIL``) at every level but Don't ask, and under
  Don't ask it goes;
* an unattended run (a schedule, a goal, a rule) is refused in words
  (``attended_only``).

Wherever it goes, what goes is what the session held when the Send was asked
for (the call's own spend check keeps that mark); a session that changed
since is refused (``CHANGED_SINCE``). It is kept away from a task another
computer sent (not on ``core/trust.REMOTE_RUN_KEEP``) and from a low-trust
run (``core/trust.LOW_TRUST_DENY``).
"""

from __future__ import annotations

import functools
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
    """The words of a coding session's card. They name no file (H-11): they
    go wherever a card's words go (the model's refusal, the ledger, the
    phone's copy of a card), so they count the uncommitted changes and say
    the card names them on this PC (:func:`card_detail`)."""
    from ..agents.hand_over import _mb
    from ..agents.hand_over_code import names_on_pc_words, submodule_count_words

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
    notes = [str(code.get(key) or "").strip() for key in ("repo_note", "filter_note", "tool_note")]
    if changes:
        notes.insert(0, names_on_pc_words())
    notes.append(submodule_count_words(int(code.get("submodules") or 0)))
    for note in notes:
        if note:
            words = f"{words}. {note.rstrip('.')}"
    return words


def card_detail(view: dict[str, Any]) -> "dict[str, Any] | None":
    """H-11: what a coding session's chat card shows on THIS PC's own screen
    only (``SpendCheck.pc_detail``): the files of the patch by name, how many
    more, and the submodules by name. None for a chat that is not a coding
    session, or one with neither."""
    code = view.get("code")
    if not isinstance(code, dict):
        return None
    files = [f for f in (code.get("files") or []) if isinstance(f, dict)]
    note = str(code.get("submodule_note") or "")
    if not files and not note:
        return None
    return {"files": files, "more": int(code.get("more") or 0), "submodule_note": note}


#: H-11: the card's mark (``view["code"]["seen"]``), from the card to its
#: Send; the newest few. H-16: kept for each CALL (:class:`_Card`).
SEEN_KEPT = 64


class _Card:
    """H-16: one call's card, from its spend check to its run.

    Kept by the call's own arguments (the dict the model's call carries):
    every lane hands the SAME object to the spend check and to the run
    (``tools/base.spend_checks_for`` takes ``tc.arguments``, and the stream
    lane, the POST lane and the agent runtime invoke with it; the registry
    passes it on as it is), so two calls of one round, to the same chat and
    computer, each have a card of their own and each run checks the mark
    ITS card was shown with. ``args`` holds that dict, so its ``id`` is never
    another's while the card is kept. A run that finds no card of its own
    (none made, pushed out by newer cards, its names no longer kept on this
    PC, or already taken by its one Send) is refused with ``NOT_NAMED``:
    never sent unchecked."""

    __slots__ = ("args", "thread_id", "computer", "mark")

    def __init__(self, args: Any, thread_id: str, computer: str, mark: str) -> None:
        self.args = args
        self.thread_id = thread_id
        self.computer = computer
        self.mark = mark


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
        #: H-11: what each card named (its mark), so Send sends only that.
        #: H-16: by the call (``id`` of its arguments), never by chat and
        #: computer: two cards of one round each keep their own.
        self._cards: dict[int, _Card] = {}

    def _drop(self, key: int, card: _Card) -> None:
        """H-16: forget ``card`` (its names are no longer kept on this PC,
        ``tools/base.hold_pc_detail``), so its Send is refused."""
        if self._cards.get(key) is card:
            del self._cards[key]

    def _take(self, args: Any, thread_id: str, computer: str) -> str:
        """The mark of THIS call's own card, taken (its one Send), or
        ``UNNAMED`` when it has none: never ""."""
        from ..agents.hand_over_code import UNNAMED

        card = self._cards.get(id(args))
        if card is None or card.args is not args:
            return UNNAMED
        del self._cards[id(args)]
        if card.thread_id != thread_id or card.computer != computer.lower():
            return UNNAMED
        return card.mark or UNNAMED

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> SpendCheck | None:
        """Every call asks ("Allow once" only), naming what goes, and keeps
        the mark of what the session holds now for ITS call's run. Under
        Don't ask the lanes drop the ask (``dont_ask_skips``) and the Send
        goes; the POST lane, which shows no card, refuses it in words at
        every other level; an unattended run refuses it (``attended_only``)."""
        from ..agents.hand_over import preview
        from ..agents.hand_over_code import UNNAMED
        from ..webhooks.tools import ADDRESS_REASON

        name = " ".join(str(args.get("computer") or "").split())[:80]
        tid = str(getattr(ctx, "thread_id", "") or "")
        words = f"Send this chat to {name or 'another computer'}"
        detail = None
        dropped = None
        key = id(args)
        self._cards.pop(key, None)
        if name and tid:
            # H-11 review round 4: a card that says nothing of what goes (its
            # look refused or unreadable) keeps UNNAMED, so its Send never
            # takes a coding session no card named (``NOT_NAMED``).
            seen = UNNAMED
            try:
                # own_turn: in a coding session, THIS reply is the one running.
                view = await preview(self.platform, tid, name, own_turn=True)
                if not view.get("refusal"):
                    words = card_words(str(view.get("peer") or name), view)
                    detail = card_detail(view)
                    seen = str((view.get("code") or {}).get("seen") or "") or UNNAMED
            except Exception:  # noqa: BLE001 — the plain words then
                pass
            card = _Card(args, tid, name.lower(), seen)
            self._cards[key] = card
            while len(self._cards) > SEEN_KEPT:
                self._cards.pop(next(iter(self._cards)))
            if detail is not None:
                dropped = functools.partial(self._drop, key, card)
        return SpendCheck(
            ask=True, words=words, once_only=True, reason=ADDRESS_REASON,
            dont_ask_skips=True, attended_only=True, pc_detail=detail, pc_dropped=dropped,
        )

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from ..agents.hand_over import send_chat
        from ..agents.hand_over_code import words_off_pc

        name = " ".join(str(args.get("computer") or "").split())[:80]
        if not name:
            return ToolResult(ok=False, error=NO_NAME)
        tid = str(getattr(ctx, "thread_id", "") or "")
        if not tid:
            return ToolResult(ok=False, error=NO_CHAT)
        # H-11: only what the card named goes (its mark); a session that
        # changed since is refused in words (``CHANGED_SINCE``). H-16: the
        # mark of THIS call's own card; with none, ``UNNAMED`` (refused
        # ``NOT_NAMED`` for a coding session), never "" (unchecked).
        seen = self._take(args, tid, name)
        out = await send_chat(self.platform, tid, name, own_turn=True, seen=seen)
        if not out.get("ok"):
            # H-11 review round 4: this answer leaves this PC's screen (the
            # model reads it, the ledger keeps it, a frame of the turn shows
            # it, and a paired phone can follow the turn), so a refusal that
            # names files counts them here and says where they are named.
            return ToolResult(ok=False, error=words_off_pc(out.get("words")))
        return ToolResult(ok=True, output=str(out.get("words") or ""), data={"id": out.get("id")})


__all__ = ["SendToComputerTool", "TOOL_NAME", "card_detail", "card_words", "code_card_words"]
