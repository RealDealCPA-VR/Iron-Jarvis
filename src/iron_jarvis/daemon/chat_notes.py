"""The once-only blocks a chat keeps IN PLACE for one kind of model server
(v1.630.0): the stated exception to release 7's "nothing of a message is
kept" (``context/prefix``).

WHY. Release 7 sends what changes with a message in a once-only block beside
the newest message and takes it away on the next reply. A model server that
keeps only its most recent request reuses a request only when the request
before it is repeated WHOLE with more added at the end. Taking the block away
makes reply N+1 something other than reply N plus more, so such a server
reads the whole chat again on every reply. For that kind of server, found by
its own reuse counts (``envelope/outcomes``, per provider and model), an
earlier message is sent again with the EXACT block it was first sent with.

WHAT A HELD BLOCK IS. While a model's blocks are kept in place, the block
beside a message is SLIM (``prefix.once_block(standing=False)``): its two
marker lines and their one sentence, the date, the app's own lines that
follow that one message's words (the apps it names, the skills it fits, what
was looked up for it, its write directive, a note about a file attached to
it that has no text), and what the memory recall found for it. Everything
else the app says (what it can remember, who can take the work, the Tools
section, a tool's brief, the conversation's files by name) is sent once a
request, in the instructions.

WHAT IS HELD, AND WHERE. In this process's memory only: never on disk, in the
database, in an event or in a log. For one chat and the ONE model server its
last reply went to (provider, model AND the address the provider talks to):

* for each user message that was sent with a block: its place in the chat, a
  digest of the chat up to and including that message's own words (so an
  edited, regenerated or deleted message is seen), and the block's text;
* the STANDING TEXT the chat's last request carried in its instructions
  (what Iron Jarvis can remember, who can take the work, the Tools section,
  a tool's brief, the conversation's files by name), the names of the tools
  that request held, and the place of its newest message. While the chat is
  continued it is sent that same standing text again, so its instructions do
  not change from one reply to the next; the live figures in it (counts, an
  agent's state, recent note titles) are worked out afresh at the next
  break: the first kept reply, a changed tool list or setting, a changed or
  dropped message, another answerer.

The messages themselves are not stored here (they come from the page with
every reply). That does NOT mean the person's words are never in what is
held: see the next paragraph.

WHAT A HELD BLOCK CAN HOLD OF THE PERSON'S DATA. What this PC's own memory
recalled for that message: notes, lessons, lines of the memory graph, and
SHORT SNIPPETS (about 200 characters each) of files this PC has indexed, of
other chats and earlier sessions, and of THIS chat once it is saved (memory
recalls past conversations, this one included, so a snippet can quote the
person's own words or an answer). That is this PC's own memory, and it is
held; nothing here claims a file's, a chat's or the person's text is never
held.

WHAT IS NEVER HELD (``ChatPrompt.outside``, true by construction: each part
that can bring such material says so when it is built). A block is held only
when what was found for its message is that recall, asked ONLY of this PC's
own memory, and nothing else. Never one that carried: the text of a file
ATTACHED to the message, a picture, the page, a pointed-to chat, an app's
resources, project knowledge (documents' text), the project's recent
activity, earlier work on record, a connected memory's notes, a memory
profile's block, the description of a skill the message fits, or a recall
that asked a memory base that is not on this PC. Never one longer than
:data:`MAX_BLOCK_CHARS`, and never one whose message was cut to fit. A
message whose block was not held goes as the person's own words later.

BOUNDS. At most :data:`MAX_CHATS` chats (the one used longest ago goes
first) and :data:`MAX_CHAT_CHARS` characters a chat (blocks and standing
text; a standing text longer than :data:`MAX_BLOCK_CHARS` is not held). A
chat that would pass that ceiling is CLOSED: everything held for it goes,
nothing more is held for it, and its replies go in the usual form from then
on (dropping its oldest block instead would change an earlier message on
every reply, so every reply would miss). Everything a chat holds goes when
it is deleted (``routes/chat.delete_thread``), when a reply of it is
answered by anything but the server it is held for (another model, another
provider, a cloud model, the same provider at another address), when a reply
of it is not sent as planned (cut to fit after a "too long" refusal), when a
coding reply that runs through the two chat lanes answers in it (a coding
session's own reply; a hosted session and a panel's round do not pass
there and change nothing), when the model's blocks are no longer kept in
place, and when the app stops. A reply with no chat id keeps nothing.

One store per database engine (:func:`store_for`), so two apps in one process
(the tests) never share one. Pure memory and arithmetic: nothing here blocks
or raises into a reply.
"""

from __future__ import annotations

import hashlib
import threading
import weakref
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Iterable

from ..context import prefix as P

#: Chats whose blocks are held at once.
MAX_CHATS = 64
#: The longest block that is held (characters).
MAX_BLOCK_CHARS = 12_000
#: The most characters of blocks held for one chat.
MAX_CHAT_CHARS = 240_000


@dataclass
class ChatNotes:
    """What one chat holds for the model server its last reply went to."""

    #: (provider, model, the address the provider talks to).
    server: "tuple[str, str, str]" = ("", "", "")
    #: place of a user message in the chat -> (digest of the chat up to and
    #: including that message's own words, the block it was sent with).
    blocks: "dict[int, tuple[str, str]]" = field(default_factory=dict)
    #: The standing text of the chat's last request, in its two parts
    #: (``prefix.standing_parts``: live, last). ("", "") = none held.
    standing: "tuple[str, str]" = ("", "")
    #: The names of the tools that request held, in order.
    tools: "tuple[str, ...]" = ()
    #: The place of that request's newest user message (-1 = unknown).
    tip: int = -1
    #: The chat passed :data:`MAX_CHAT_CHARS`: nothing is held for it and
    #: nothing more will be; its replies go in the usual form from here on.
    full: bool = False

    def is_for(self, server: Any) -> bool:
        try:
            return bool(server) and bool(server[0]) and tuple(self.server) == tuple(server)
        except Exception:  # noqa: BLE001 — cannot tell: not for it
            return False


class NotesStore:
    """The chats' held blocks: an in-memory LRU, nothing else."""

    def __init__(self) -> None:
        self._chats: "OrderedDict[str, ChatNotes]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, thread: str) -> "ChatNotes | None":
        """The chat's blocks (a copy), or None. Counts as a use."""
        with self._lock:
            notes = self._chats.get(thread)
            if notes is None:
                return None
            self._chats.move_to_end(thread)
            return ChatNotes(tuple(notes.server), dict(notes.blocks), tuple(notes.standing),
                             tuple(notes.tools), int(notes.tip), bool(notes.full))

    def put(self, thread: str, server: Any, blocks: "dict[int, tuple[str, str]]", *,
            standing: Any = ("", ""), tools: Any = (), tip: int = -1) -> None:
        """Replace what the chat holds with what its newest request was sent:
        the blocks beside its messages, and the standing text of its
        instructions with the tool names and the newest message's place."""
        try:
            server = (str(server[0]), str(server[1]), str(server[2]))
        except Exception:  # noqa: BLE001 — no server: nothing is held
            return
        if not thread or not server[0]:
            return
        kept = {int(k): (str(d), str(b)) for k, (d, b) in (blocks or {}).items()
                if b and len(b) <= MAX_BLOCK_CHARS}
        try:
            text = (str(standing[0] or ""), str(standing[1] or ""))
        except Exception:  # noqa: BLE001 — no standing text is held
            text = ("", "")
        if len(text[0]) + len(text[1]) > MAX_BLOCK_CHARS:
            text = ("", "")  # too long to hold: worked out afresh every reply
        total = sum(len(b) for _d, b in kept.values()) + len(text[0]) + len(text[1])
        names = tuple(str(n) for n in (tools or ()))
        notes = ChatNotes(server, kept, text, names, int(tip))
        if total > MAX_CHAT_CHARS:
            # PAST THE CEILING: the chat is closed. Dropping its oldest block
            # instead would change an earlier message on every reply, so no
            # request would be the one before plus more again, each a miss.
            # Everything held for it goes, nothing more is held, and its
            # replies go in the usual form from here on (:meth:`is_full`).
            notes = ChatNotes(server, {}, ("", ""), (), -1, True)
        with self._lock:
            self._chats[thread] = notes
            self._chats.move_to_end(thread)
            while len(self._chats) > MAX_CHATS:
                self._chats.popitem(last=False)

    def forget(self, thread: str, *, closed_too: bool = True) -> None:
        """Drop what the chat holds. ``closed_too=False`` (a reply's own
        bookkeeping) leaves a chat that passed the ceiling closed; a deleted
        chat is forgotten whole."""
        with self._lock:
            notes = self._chats.get(thread)
            if notes is not None and (closed_too or not notes.full):
                self._chats.pop(thread, None)

    def is_full(self, thread: str) -> bool:
        """Did this chat pass the ceiling (nothing is held for it any more)?"""
        with self._lock:
            notes = self._chats.get(thread)
            return bool(notes is not None and notes.full)

    def clear(self) -> None:
        with self._lock:
            self._chats.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._chats)

    def chars(self, thread: str) -> int:
        with self._lock:
            notes = self._chats.get(thread)
            if notes is None:
                return 0
            return sum(len(b) for _d, b in notes.blocks.values()) + len(notes.standing[0]) + len(notes.standing[1])


_STORES: "weakref.WeakKeyDictionary[Any, NotesStore]" = weakref.WeakKeyDictionary()
_STORES_LOCK = threading.Lock()


def store_for(engine: Any) -> "NotesStore | None":
    """The store of one app (keyed by its database engine; it goes with the
    engine). None when there is no engine: nothing is held. Never raises."""
    if engine is None:
        return None
    try:
        with _STORES_LOCK:
            store = _STORES.get(engine)
            if store is None:
                store = _STORES[engine] = NotesStore()
            return store
    except Exception:  # noqa: BLE001 — cannot hold anything: nothing is held
        return None


def forget(engine: Any, thread_id: Any) -> None:
    """A chat was deleted: its blocks go. Never raises."""
    try:
        with _STORES_LOCK:
            store = _STORES.get(engine) if engine is not None else None
        if store is not None:
            store.forget(str(thread_id or ""))
    except Exception:  # noqa: BLE001
        pass


def forget_all(engine: Any) -> None:
    """The app is stopping: every chat's blocks go. Never raises."""
    try:
        with _STORES_LOCK:
            store = _STORES.get(engine) if engine is not None else None
        if store is not None:
            store.clear()
    except Exception:  # noqa: BLE001
        pass


# --------------------------------------------------------------------------- #
# digests of the chat so far
# --------------------------------------------------------------------------- #
def _text(value: Any) -> bytes:
    return str(value if value is not None else "").encode("utf-8", "surrogatepass")


def chain(messages: Iterable[Any]) -> "list[str]":
    """For each message of a chat, a digest of the chat UP TO AND INCLUDING
    it (each message's role and its own words, neutralised as they are sent).
    Two chats share a digest at a place only when every message up to there
    is the same, so a block is sent again only beside the very message, in
    the very chat so far, it was first sent with."""
    running = hashlib.sha256()
    out: list[str] = []
    for m in messages or ():
        role = getattr(m, "role", None) or (m.get("role") if isinstance(m, dict) else "")
        content = getattr(m, "content", None)
        if content is None and isinstance(m, dict):
            content = m.get("content")
        running.update(_text(role))
        running.update(b"\x1f")
        running.update(_text(P.neutral(content if isinstance(content, str) else str(content or ""))))
        running.update(b"\x1e")
        out.append(running.hexdigest())
    return out


__all__ = [
    "MAX_BLOCK_CHARS", "MAX_CHATS", "MAX_CHAT_CHARS", "ChatNotes", "NotesStore",
    "chain", "forget", "forget_all", "store_for",
]
