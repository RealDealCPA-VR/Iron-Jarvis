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
are HELD BACK and ONE ``context.blocked`` is published
(:func:`publish_held_back`; H-34 review: not ``trust.lowered``, since no
turn's trust drops). H-34 review 2: the answer that comes home lands on the
user's OWN screens (the room, the chat, the phone), so what it leaves there
is Iron Jarvis's own plain line (:func:`held_back_words`, the kind in the
bell's words), never the fence's "[content withheld — suspected …]", which
quoted the order itself and named the detector's category; a helper's words
read by a coding tool's model keep the fence's words. H-34 review 3: the
names another computer gives the files it sends, and the notes on files not
saved (they quote those names and the addresses it gave), are its words too:
scanned with the answer, and when it is held back its files are still saved,
under plain names of Iron Jarvis's own, and the notes only counted
(:func:`held_back_files`). Pure but for :func:`publish_held_back`; never
raises.
"""

from __future__ import annotations

import logging
import re
from pathlib import PurePosixPath
from typing import Any, Iterable

log = logging.getLogger("ironjarvis.agents")

#: H-34 review 2 (VOCABULARY.md): the line a held-back answer leaves where
#: it lands, with the kind in the bell's own words
#: (``NotificationBell.BLOCKED_KIND_WORDS``) ...
HELD_BACK = "{name}'s answer was held back because it looked like {kind}."
#: ... and when the answer could not be checked at all.
HELD_BACK_UNCHECKED = "{name}'s answer was held back because it could not be checked."
#: The bell's words for each kind of passage the guard keeps out
#: (``computeruse/safety._PATTERNS``); a kind it has no words for reads
#: :data:`OTHER_KIND`, never its engine name.
KIND_WORDS = {
    "instruction_override": "text telling the AI to ignore its instructions",
    "credential_harvest": "a request for passwords, keys or card numbers",
    "phishing_urgency_payment": "an urgent request for a payment or bank details",
    "embedded_imperative": "hidden orders aimed at the AI",
}
OTHER_KIND = "an order to Iron Jarvis"
#: The answer's own words, of another computer's, that are scanned together:
#: the sentence that opens the line and who it says answered (the line ends
#: "Answered by <model> on <computer>.").
_ENDING_WORDS = ("outcome_words", "answered_model", "answered_provider")


def held_back_words(name: Any, inj: dict[str, Any]) -> str:
    """The line an answer held back leaves in the room, the chat and on the
    phone. Pure."""
    who = " ".join(str(name or "").split()) or "Another computer"
    category = str((inj or {}).get("category") or "")
    if category == "unscanned":
        return HELD_BACK_UNCHECKED.format(name=who)
    return HELD_BACK.format(name=who, kind=KIND_WORDS.get(category, OTHER_KIND))


def scan_answer(message: Any, ending: Any = None, name: Any = "",
                also: Iterable[Any] = ()) -> tuple[str, Any, dict[str, Any]]:
    """``(message, ending, verdict)`` for an answer another computer sent
    home: its message and its own words in ``ending`` (the sentence for how
    its run ended, which opens the line, and the model and provider it
    says answered, which end it: H-34 review 2) scanned together by
    ``detect_injection``, with ``also`` (H-34 review 3: the names it gave
    its files and the notes on files not saved, which quote those names and
    the addresses it gave; the caller then holds them back too,
    :func:`held_back_files`). Flagged: the message is :func:`held_back_words`
    for the computer ``name`` and those words are dropped (the line then
    opens with Iron Jarvis's own words for the outcome and says no model).
    Otherwise all exactly as they came. Never raises (a scan that fails
    holds the words back)."""
    text = str(message or "")
    own = [str(ending.get(k) or "") for k in _ENDING_WORDS] if isinstance(ending, dict) else []
    try:
        from ..computeruse.safety import detect_injection

        more = [str(b or "") for b in also or ()]
        inj = detect_injection("\n".join(b for b in (*own, text, *more) if b))
    except Exception:  # noqa: BLE001 — unsure: held back
        log.warning("an answer from another computer could not be scanned; it is held back", exc_info=True)
        inj = {"flagged": True, "category": "unscanned", "reason": "the answer could not be checked"}
    if not inj.get("flagged"):
        return text, ending, inj
    if isinstance(ending, dict):
        ending = {k: v for k, v in ending.items() if k not in _ENDING_WORDS}
    return held_back_words(name, inj), ending, inj


#: H-34 review 3: the name a file of a held-back answer is saved under, in
#: the inbox (``remote_files.unique_path`` numbers a second one).
HELD_FILE_NAME = "file-{n}{ext}"
#: ... and what "Not saved:" says of files of a held-back answer that were
#: not saved: how many, never the names and addresses the notes quote.
HELD_NOT_SAVED = "{n} file{s}"
_EXT = re.compile(r"\.[A-Za-z0-9]{1,8}")


def held_back_files(files: list[tuple[str, bytes]], notes: list[str]) -> tuple[list[tuple[str, bytes]], list[str]]:
    """``(files, notes)`` of an answer :func:`scan_answer` held back (H-34
    review 3): every file is still saved, under :data:`HELD_FILE_NAME`
    (numbered in order; it keeps only a plain extension of its own name, a
    dot and at most eight letters or digits), and the notes, which quote
    that computer's names and addresses, become one count
    (:data:`HELD_NOT_SAVED`). Pure."""
    kept: list[tuple[str, bytes]] = []
    for n, (fname, blob) in enumerate(files or [], 1):
        suffix = PurePosixPath(str(fname or "")).suffix
        ext = suffix if _EXT.fullmatch(suffix) else ""
        kept.append((HELD_FILE_NAME.format(n=n, ext=ext), blob))
    count = len(notes or [])
    held = [HELD_NOT_SAVED.format(n=count, s="" if count == 1 else "s")] if count else []
    return kept, held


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


__all__ = [
    "HELD_BACK", "HELD_BACK_UNCHECKED", "HELD_FILE_NAME", "HELD_NOT_SAVED", "KIND_WORDS", "held_back_files",
    "held_back_words", "publish_held_back", "scan_answer",
]
