"""A coding reply that ENDS ON A PROMISE is sent back to keep it (v1.624.0).

A trial on real models (2026-11-30: a local model doing 144 coding jobs) lost
three jobs the same way. The model read the folder, wrote "All files read.
Now I'll write the answer." and ENDED its reply there. No tool was called
after those words, no file was written, and nothing sent it back: the finish
check only runs on a reply that changed a file, the closing offer only reads
a question ("Want me to ...?"), and the give-up nudge only reads "I couldn't".
The user got a reply that said the work was about to happen.

Now, at most :data:`MAX_FIRES` times a reply, Iron Jarvis answers such an
ending with :data:`PROMISE_NUDGE`: do it now, with your tools, in this reply;
if it is already done say so and name the file; if something outside your
reach stops you, end on a "Blocked:" line.

WHAT COUNTS (deterministic, English, never a model call; :func:`ends_on_promise`).
Only the LAST sentence of the reply's last paragraph of prose is read (never a
code block or a quote), and it must say the model is ABOUT TO do work:

* first person, future, a work verb: "Now I'll write the answer.", "I will now
  apply the fix.", "Let me run the tests.", "I'm going to update cli.py next.";
* work in progress, announced: "Now writing `answer.json`:", "Rewriting it
  with a lazy lexer.", "Good catches - rewriting the parser now.";
* "Say the word and I'll do these steps." (the same first-person future: it
  waits for a word the user already gave by asking).

NOT A PROMISE: a question (the closing offer's business); work put off or
made to depend on the user ("If you want, I'll add tests", "I'll look at that
later", "Once you confirm, I'll push"); "let me know"; a sentence about what
the model will NOT touch ("I'll leave the tests as they are"); a reply that
already ends on a "Blocked:" line.

A wrong reading costs one extra round, never a wrong answer or lost words:
the nudge authorises nothing new, the reply it fired on is KEPT as the head
of the reply the user reads (:meth:`Promise.combine`), and a model that had
in fact finished says so in one line.

Coding sessions hold one (``harness/mode.HarnessTurn.promise``); both chat
lanes ask it through the closing offer's seam
(``chat_turn.closing_offer_wanted``), after the offer and the give-up, so the
lanes stay in lock-step and carry no code of their own for it.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from .closing_offer import MIN_ROUNDS_LEFT, join, last_sentence

#: What the model is told, as a user message.
PROMISE_NUDGE = (
    "You ended your reply by saying what you are about to do, but you did not do it: no tool "
    "was called after those words, and a reply that stops there leaves the work undone. Do it "
    "now with your tools, in this reply, and go on until the work is finished. If it is in fact "
    "already done, say so in one line and name the file. If something outside your reach stops "
    "you, end with a line that starts \"Blocked:\" and says exactly what stops you."
)
#: Times one reply is sent back for this (a small model may promise twice).
MAX_FIRES = 2
#: How much of a reply's tail is read.
TAIL_CHARS = 1200

_APOS = r"(?:'|’)"
#: Work a coding reply does with a tool.
_WORK = (
    r"(?:write|rewrite|create|add|apply|make|fix|implement|run|re-?run|update|edit|change|build|"
    r"save|generate|produce|finish|complete|do|start|proceed|continue|patch|refactor|port|migrate|"
    r"test|verify|check|move|rename|remove|install|put|replace|convert|wire|hook)"
)
_GERUND = (
    r"(?:writing|rewriting|creating|adding|applying|making|fixing|implementing|running|re-?running|"
    r"updating|editing|changing|building|saving|generating|producing|finishing|proceeding|"
    r"continuing|patching|refactoring|porting|migrating|testing|verifying|moving|renaming|"
    r"replacing|converting|wiring)"
)
_FILL = r"(?:(?:now|then|next|first|just|also|go\s+ahead\s+and|start\s+by|begin\s+by)\s+){0,3}"
#: "I'll (now) write ...", "I will apply ...", "I'm going to run ...",
#: "Let me fix ...", "Let's update ...".
_FUTURE_RX = re.compile(
    r"\b(?:I" + _APOS + r"ll|I\s+will|I" + _APOS + r"m\s+going\s+to|I\s+am\s+going\s+to|"
    r"let\s+me|let" + _APOS + r"s)\s+" + _FILL + r"(?:" + _WORK + r"|" + _GERUND + r")\b",
    re.IGNORECASE,
)
#: "Now writing answer.json:", "Rewriting it with ...", "... - rewriting the
#: parser now", "I'm now applying the fix".
_DOING_RX = re.compile(
    r"(?:^\s*(?:(?:now|next|then|ok(?:ay)?|right|so)[,:]?\s+){0,2}"
    r"|[—–]\s*|\s-\s+"
    r"|\bI" + _APOS + r"m\s+(?:now\s+)?|\bI\s+am\s+(?:now\s+)?|\bnow\s+)"
    + _GERUND + r"\b",
    re.IGNORECASE,
)
#: Work put off, or made to depend on the user: not a promise to act now.
_PUT_OFF_RX = re.compile(
    r"\b(?:if|once|when|after|unless|before|until|as\s+soon\s+as)\s+you\b"
    r"|\blet\s+me\s+know\b|\bwould\s+you\b|\bdo\s+you\s+want\b|\bshould\s+I\b|\bshall\s+I\b"
    r"|\b(?:later|next\s+time|another\s+time|tomorrow|in\s+(?:a|the)\s+follow[- ]?up|in\s+the\s+future|"
    r"in\s+a\s+(?:separate|later|future)\s+\w+)\b",
    re.IGNORECASE,
)
from ..core.claim_languages import BLOCKED_WORDS as _BLOCKED_WORDS  # noqa: E402

_BLOCKED_LINE_RX = re.compile(
    r"^[^\S\n]*(?:[-*]\s*)?(?:\*\*\s*)?" + _BLOCKED_WORDS + r"\s*(?:\*\*\s*)?:",
    re.IGNORECASE | re.MULTILINE,
)


def ends_on_promise(text: str) -> bool:
    """Does this reply END by saying the model is about to do work (see the
    module docstring)? Deterministic; never raises."""
    try:
        body = str(text or "")
        if not body.strip():
            return False
        tail = body[-TAIL_CHARS:]
        if _BLOCKED_LINE_RX.search(tail):
            return False
        sentence = last_sentence(body).strip()
        if not sentence or sentence.endswith("?"):
            return False
        if _PUT_OFF_RX.search(sentence):
            return False
        return bool(_FUTURE_RX.search(sentence) or _DOING_RX.search(sentence))
    except Exception:  # noqa: BLE001 - a reading never breaks a turn
        return False


class Promise:
    """One reply's promise nudge: how often it fired and the answers it fired
    on (kept as the head of the reply the user reads). A coding session's turn
    holds one (``harness/mode.HarnessTurn.promise``)."""

    def __init__(self) -> None:
        self.fires = 0
        #: Set by :meth:`wants`, read by the lanes' shared seam: the nudge
        #: owed now is this one.
        self.pending = False
        #: Set by :meth:`take` until the seam has published its event.
        self.just_fired = False
        self.heads: list[str] = []

    @property
    def fired(self) -> bool:
        return self.fires > 0

    def wants(
        self,
        reply: str,
        *,
        has_calls: bool,
        round_index: int,
        rounds: int,
        armed: bool,
        truncated: bool = False,
        low_trust: bool = False,
        plan_mode: bool = False,
        after_finish: bool = False,
        already: int = 0,
    ) -> bool:
        """Should this ending get the nudge? At most :data:`MAX_FIRES` times a
        reply (``already``: nudges a resumed reply's transcript carries);
        never with a tool call in the round, with nothing armed, cut for
        length, in low trust, in plan mode (a plan SHOULD end on what it will
        do), after the finish check has run, or without
        ``closing_offer.MIN_ROUNDS_LEFT`` rounds left after this one."""
        self.pending = False
        if max(self.fires, int(already)) >= MAX_FIRES:
            return False
        if has_calls or not armed or truncated or low_trust or plan_mode or after_finish:
            return False
        if int(rounds) - 1 - int(round_index) < MIN_ROUNDS_LEFT:
            return False
        self.pending = ends_on_promise(reply)
        return self.pending

    def take(self, reply: str) -> str:
        """It fires: keep the answer it fired on and give the nudge's words."""
        self.fires += 1
        self.pending = False
        self.just_fired = True
        self.heads.append(str(reply or ""))
        return PROMISE_NUDGE

    def combine(self, final: str) -> str:
        """The reply the user keeps: each answer that ended on a promise, in
        order, then what came after (``closing_offer.join``: no text twice)."""
        out = ""
        for head in self.heads:
            out = join(out, head) if out else str(head or "")
        return join(out, final) if self.heads else final


def nudge_count(messages: Iterable[Any]) -> int:
    """How many promise nudges a turn's ``messages`` already carry (a reply
    resumed after a restart carries its earlier rounds)."""
    return sum(
        1 for m in (messages or ())
        if getattr(m, "role", "") == "user" and str(getattr(m, "content", "") or "") == PROMISE_NUDGE
    )


__all__ = ["MAX_FIRES", "PROMISE_NUDGE", "Promise", "ends_on_promise", "nudge_count"]
