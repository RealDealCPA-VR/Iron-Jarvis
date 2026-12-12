"""What the model was HANDED for a reply (20-c review 5): the texts a lookup's
words are checked against before they are kept.

THE KIND THIS CLOSES. A lookup's words are written by the model, and the
model may write in them any text it was handed: a password the owner wrote
with its label ("password: X") in a message, a note typed while the reply
ran, a note typed on a run's card, an answer typed on a question card. The
mask hides X where the label stands; the lookup may write X bare.
``misses.keep`` hides in the lookup's words every value the mask hid in what
it is told the model read. Rounds 4 and 5 of the review each found one more
place the owner's typing reached the model that a list of sources did not
name (an earlier message, then a steer note, then a run's note). So the
texts are no longer gathered from the request: each lane hands this record
EVERY message list it hands the model (``note``), and the lookup
marks how far the record went when it ran (``mark``, in
``capability_search/tool``). What ``keep`` reads (``texts``) is then every
user and tool text the model had read when it wrote the lookup, whatever
way it got there, a way added later included, with no list to remember.

* The chat lanes note at EVERY call that offers the model tools: the round's
  call (``chat_turn._complete_refitting`` and ``routes/chat._router_frames``,
  ``handed_key=``), the shrunk retry of a too-long request too, and the
  look-first check (``chat_turn.look_first_call``, review 6: a second call of
  the reply whose answer is kept when it is a lookup); the browser sidebar
  runs the stream lane. An agent run notes at its step's ONE call
  (``AgentRuntime._route_stream``). A call that offers no tools cannot write
  a lookup. ``tests/test_next_leaps_20c_note.py`` reads the four files and
  goes red on a call that offers tools and records nothing.
* Roles ``user`` and ``tool``: the owner's messages and notes, the app's own
  notes beside them (an attached file's text, what was remembered for the
  question), and what a tool brought back. Never the instructions (the system
  prompt: memory, project instructions) and never the model's own replies.
* FAIL CLOSED. ``texts`` is None, and ``keep`` stores the ask UNCHECKED (its
  ways never reach the note or a night task), when the record holds nothing for
  the key, no lookup marked it, a note could not be read whole, or the record
  went while the reply still ran (below).

Bounded: :data:`MAX_KEYS` replies at once (as ``join.FOUND``; the oldest goes
first), and a record stops growing once it holds more than
``misses.HIDDEN_SCAN_CHARS`` characters (``keep`` then keeps no ask at all).
A record that WENT while its reply still ran is never made again as if it
were whole (review 6): its key is remembered (the last :data:`MAX_GONE` that
went), and the next note for it makes a SPOILED record, so its lookup is
kept unchecked. The texts are references to the lane's own strings, dropped
when the reply ends: ``keep_lookup_miss`` at the end seam, and the turn's
release in both chat lanes and a run's ``finally`` whichever way it ends
(Stop, an error); that end (``forget``, ``forget_turn``) also forgets that
the key's record went, so a new turn of the same id starts afresh. Every
read and write is under one lock. Never raises.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any

log = logging.getLogger("iron_jarvis.capability_search.handed")

#: Replies (chat turns and agent runs) recorded at once, at most (as
#: ``join.MAX_KEYS``).
MAX_KEYS = 256
#: Keys whose record went while their reply ran, remembered at most.
MAX_GONE = 4096
#: The roles whose texts are read: what the conversation handed the model.
ROLES = ("user", "tool")


def run_key(session_id: Any) -> str:
    """The record's key for an agent run (its session)."""
    sid = str(session_id or "").strip()
    return f"run\x1f{sid}" if sid else ""


def key_of(ctx: Any) -> str:
    """The record's key for the reply a tool call runs in: a chat turn's
    (``join.turn_key``, the key its lane notes under), else an agent run's
    (its session); "" when it has neither."""
    from .join import turn_key

    key = turn_key(ctx)
    if key:
        return key
    sid = str(getattr(ctx, "session_id", "") or "").strip()
    return run_key(sid) if sid and sid != "chat" else ""


def _text_of(message: Any) -> "str | None":
    """The text of one message of a role in :data:`ROLES`, "" for another
    role or no text. RAISES on a shape it cannot read (the caller spoils the
    record: a text it could not read is never left out quietly)."""
    if isinstance(message, dict):
        role, content = message.get("role"), message.get("content")
    else:
        role, content = getattr(message, "role", None), getattr(message, "content", None)
    if str(role or "") not in ROLES or content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text", block.get("content", ""))
                if isinstance(text, str):
                    parts.append(text)
                elif text:
                    raise TypeError("a block whose text is not text")
        return "\n".join(p for p in parts if p)
    raise TypeError(f"a message whose content is a {type(content).__name__}")


class _Handed:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
        #: Keys whose record went (the oldest of more than MAX_KEYS) before
        #: their reply ended: a record made again for one is spoiled.
        self._gone: "OrderedDict[str, None]" = OrderedDict()

    def _entry(self, key: str) -> dict[str, Any]:
        """The record of *key*, made when there is none. Called under the
        lock."""
        entry = self._by.get(key)
        if entry is None:
            while len(self._by) >= MAX_KEYS:
                went, _ = self._by.popitem(last=False)
                self._gone[went] = None
                self._gone.move_to_end(went)
                while len(self._gone) > MAX_GONE:
                    self._gone.popitem(last=False)
            # A record made again after it went would hold only what is
            # handed from now on and vouch for less than the model read.
            entry = self._by[key] = {"texts": [], "seen": set(), "chars": 0, "full": False,
                                     "spoiled": key in self._gone, "upto": None}
        else:
            self._by.move_to_end(key)
        return entry

    def note(self, key: str, messages: Any) -> None:
        """Add every text of a role in :data:`ROLES` of *messages* (one list
        a lane hands the model) not noted yet for *key*. A list it cannot read
        whole SPOILS the record (``texts`` is None from then on)."""
        if not key:
            return
        from .misses import HIDDEN_SCAN_CHARS

        try:
            texts = [t for t in (_text_of(m) for m in list(messages or ())) if t]
            spoiled = False
        except Exception:  # noqa: BLE001 — unread is never "checked"
            log.warning("what the model was handed could not be read whole, so its lookup is kept unchecked")
            texts, spoiled = [], True
        with self._lock:
            entry = self._entry(key)
            if spoiled:
                entry["spoiled"] = True
                return
            for text in texts:
                if entry["full"]:
                    break
                if text in entry["seen"]:
                    continue
                entry["seen"].add(text)
                entry["texts"].append(text)
                entry["chars"] += len(text)
                # Past the cap the record stops growing: what it holds is
                # already longer than ``keep`` reads, so no ask is kept.
                entry["full"] = entry["chars"] > HIDDEN_SCAN_CHARS

    def mark(self, key: str) -> None:
        """A lookup ran in the reply of *key*: what the model had been handed
        until now is what its words are checked against. Nothing when the
        record holds nothing for *key* (``texts`` then stays None)."""
        if not key:
            return
        with self._lock:
            entry = self._by.get(key)
            if entry is not None:
                entry["upto"] = len(entry["texts"])

    def texts(self, key: str) -> "list[str] | None":
        """Every text the model had been handed when the reply's LAST lookup
        ran, or None (fail closed): nothing recorded, no lookup marked, or a
        list that could not be read whole."""
        if not key:
            return None
        with self._lock:
            entry = self._by.get(key)
            if entry is None or entry["spoiled"] or entry["upto"] is None:
                return None
            return list(entry["texts"][:entry["upto"]])

    def forget(self, key: str) -> None:
        """The reply of *key* ended: its record goes, and so does the mark
        that it went (a later reply of the same key starts afresh)."""
        if not key:
            return
        with self._lock:
            self._by.pop(key, None)
            self._gone.pop(key, None)

    def forget_turn(self, turn_id: Any) -> None:
        """Whatever a chat turn of this id left, and the mark that its record
        went: dropped before a turn records anything (as
        ``join.FOUND.forget_turn``) and when the turn is released, however
        it ended (both lanes, review 6)."""
        turn = str(turn_id or "").strip()
        if not turn:
            return
        tail = "\x1f" + turn
        with self._lock:
            for book in (self._by, self._gone):
                for key in [k for k in book if k.endswith(tail) and not k.startswith("run\x1f")]:
                    del book[key]

    def clear(self) -> None:
        with self._lock:
            self._by.clear()
            self._gone.clear()


HANDED = _Handed()


__all__ = ["HANDED", "MAX_GONE", "MAX_KEYS", "ROLES", "key_of", "run_key"]
