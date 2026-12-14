"""Comm threads: server-owned chat threads for the messaging surfaces.

The dashboard's chat threads are BROWSER-owned (the client assembles
``messages_json`` and autosaves via PUT). A phone conversation can't work that
way — the poller thread and the daemon's reply both need to land in the same
thread durably, with nobody's browser open. :class:`CommThreadStore` is the
single writer for those DAEMON-owned threads:

* ``resolve`` maps a remote identity ``(channel, sender_id)`` to its thread —
  one thread per identity ("Telegram · Val"), created on first contact,
  re-minted if the thread row was deleted from the dashboard.
* ``append`` is the atomic read-modify-write on ``messages_json`` (one
  ``session_scope`` under one ``threading.Lock``) — the poller thread and a
  route handler can race, and SQLite's WAL serializes writers but NOT the
  read→append→commit across two transactions.
* ``retire`` implements ``/new``: the identity row is deleted so the next
  message mints a fresh thread; the old thread stays in the desktop list.

Every append publishes :data:`EventType.CHAT_THREAD_UPDATED` best-effort so an
open dashboard thread live-refreshes. Publishing must work from BOTH worlds —
the async daemon loop and a sync foreign thread — mirroring
``daemon/app.py``'s ``_publish_skill_proposal``: running-loop ``create_task``,
else ``run_coroutine_threadsafe`` onto the loop handed to :meth:`set_loop`,
else drop silently (bare store in unit tests).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from sqlalchemy import Engine
from sqlmodel import select

from ..context import older_messages as _older
from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
from ..core.events import EventType
from ..core.ids import utcnow
from ..core.logging import get_logger
from ..core.models import ChatThreadRecord
from .models import CommIdentityRecord

log = get_logger("comm.threads")

#: Same LIVE window as PUT /chat/threads/{id} — a comm thread must not
#: diverge from what a desktop save would keep. 48-b: what leaves it MOVES to
#: the thread's older messages (``context.older_messages.keep_older``), never
#: deleted; until then message 201 was simply cut.
_MAX_MESSAGES = 200

#: Same per-message content cap as the chat turn's input handling (chat.py
#: truncates each message to 12000 chars before the provider sees it).
_MAX_CONTENT = 12000

#: The ONLY extra fields an append may carry (v1.285.0) — the dashboard's
#: chat-message vocabulary for an attributed line; anything else is dropped.
#: 10-a: ``attachmentNames`` / ``attachmentPaths`` on the user's line, the
#: desk chat's own fields, so the phone chat on the PC shows the files from
#: the phone as chips (and carries them to a later turn).
#: Next leaps 41-b: ``peerQuestion``, a paired computer's question (its own
#: shape only, ``peers/ask_back.clean``; the desktop draws its card).
_EXTRA_KEYS = ("panelWho", "panelKind", "documents", "attachmentNames", "attachmentPaths", "peerQuestion")

#: The ``setup_json`` key the phone lane keeps its sticky addressee under
#: (v1.285.0): "remote:hermes" while the conversation is with hermes, "" or
#: absent while it is with Iron Jarvis.
ADDRESSEE_KEY = "addressee"


def agent_line_label(name: str) -> str:
    """The one sentence that marks another agent's words in a model's history
    (v1.285.0) — the SAME words ``dashboard/app/chat/page.tsx::toRequestMessages``
    uses, so both lanes tell the model the same thing."""
    return f"[Reply from the agent {name}, on the agent panel — not Iron Jarvis]"


def _report_label(source: Any) -> str:
    """Idea 39 (39-c): the label a report wears for a model, the page's words
    (``agents/report_shape.report_request_label``). Never raises."""
    try:
        from ..agents.report_shape import report_request_label

        return report_request_label(source)
    except Exception:  # noqa: BLE001
        return "[Report from your task, written when it ran. Not your words.]"


class CommThreadStore:
    """Find-or-create + atomic append for daemon-owned chat threads."""

    def __init__(self, engine: Engine, *, event_bus: Any = None) -> None:
        self.engine = engine
        self.event_bus = event_bus
        # Serializes find-or-create (uniqueness of (channel, sender_id) has no
        # DB constraint — see CommIdentityRecord) AND the messages_json
        # read-modify-write (poller thread vs. route thread).
        #
        # v1.142.0: this is now the SHARED conversation lock, not a per-store
        # one. Since ``append`` also rewrites this thread's history-search docs,
        # a private lock here plus a private lock in the chat route plus a
        # private lock in ``agents/threads.py`` deadlock against SQLite's single
        # writer via ``SearchIndex``' own lock — measured 66s and two lost
        # writes. ``core.db.CONVERSATION_WRITE_LOCK`` carries the analysis; note
        # it is process-wide, so it also (harmlessly) serializes find-or-create
        # across stores.
        self._lock = CONVERSATION_WRITE_LOCK
        self._loop: asyncio.AbstractEventLoop | None = None
        # Last-seen project binding per identity (v1.141.0), refreshed on
        # every resolve. When the dashboard deletes a project-tagged comm
        # thread, the healed re-mint would otherwise silently drop the
        # project — this cache lets the fresh thread keep it. BEST-EFFORT by
        # design: in-memory only (a restart between the delete and the next
        # message loses it — the old thread row is gone, there is nowhere
        # durable to read it back from), and deliberately NOT a schema change.
        self._last_project: dict[tuple[str, str], str | None] = {}

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Hand over the daemon loop so sync-thread appends can still publish."""
        self._loop = loop

    # -- identity → thread ---------------------------------------------------
    def resolve(
        self, channel: str, sender_id: str, display: str = ""
    ) -> ChatThreadRecord:
        """The thread for ``(channel, sender_id)`` — created on first contact.

        Reuses the bound thread when it exists; if the thread row was deleted
        from the dashboard, a fresh one is minted and the identity re-bound
        (the phone must never lose its line to Iron Jarvis over a tidy-up).
        The heal KEEPS the project binding when recoverable (v1.141.0): every
        resolve caches the bound thread's ``project_id`` per identity, and a
        re-mint copies the last-seen value onto the fresh thread — so deleting
        a project-tagged phone thread doesn't silently drop the project from
        the conversation. Best-effort (in-memory; see ``_last_project``).
        """
        sender_id = str(sender_id)
        key = (channel, sender_id)
        with self._lock, session_scope(self.engine) as db:
            identity = db.exec(
                select(CommIdentityRecord).where(
                    CommIdentityRecord.channel == channel,
                    CommIdentityRecord.sender_id == sender_id,
                )
            ).first()
            if identity is not None:
                thread = db.get(ChatThreadRecord, identity.thread_id)
                if display and identity.display_name != display:
                    identity.display_name = display
                    db.add(identity)
                if thread is None:
                    # Dashboard deleted the thread row — mint fresh, re-bind.
                    # Prefer the display name the identity already knows over
                    # the bare sender id when this call didn't carry one.
                    label = display or identity.display_name or sender_id
                    thread = self._new_thread(channel, label)
                    # Heal keeps the project: the deleted row's own project_id
                    # is unrecoverable (the row is gone), so the fresh thread
                    # carries the last binding this identity was seen with.
                    thread.project_id = self._last_project.get(key)
                    identity.thread_id = thread.id
                    db.add(thread)
                    db.add(identity)
                db.commit()
                db.refresh(thread)
                # Refresh the cache with the CURRENT truth (also when the user
                # just un-tagged the thread — never re-apply a stale project).
                self._last_project[key] = thread.project_id
                return thread
            thread = self._new_thread(channel, display or sender_id)
            identity = CommIdentityRecord(
                channel=channel,
                sender_id=sender_id,
                thread_id=thread.id,
                display_name=display,
            )
            db.add(thread)
            db.add(identity)
            db.commit()
            db.refresh(thread)
            self._last_project[key] = thread.project_id
            return thread

    @staticmethod
    def _new_thread(channel: str, label: str) -> ChatThreadRecord:
        return ChatThreadRecord(
            title=f"{channel.strip().title()} · {label}",
            owner="daemon",
            comm_channel=channel,
            comm_display=label,
        )

    def retire(self, channel: str, sender_id: str) -> bool:
        """``/new``: unbind the identity so the next message mints a fresh
        thread. The old thread SURVIVES (still listed on the desktop) — only
        the binding is deleted. Returns True when a binding existed. The
        cached project binding is dropped too: "/new" is a DELIBERATE fresh
        start, so a later heal must not resurrect the retired thread's
        project (only a dashboard delete of a live thread heals-with-project).
        """
        sender_id = str(sender_id)
        self._last_project.pop((channel, str(sender_id)), None)
        with self._lock, session_scope(self.engine) as db:
            identity = db.exec(
                select(CommIdentityRecord).where(
                    CommIdentityRecord.channel == channel,
                    CommIdentityRecord.sender_id == sender_id,
                )
            ).first()
            if identity is None:
                return False
            db.delete(identity)
            db.commit()
            return True

    # -- the atomic append ---------------------------------------------------
    def append(
        self, thread_id: str, role: str, content: str, *, extra: dict[str, Any] | None = None
    ) -> int:
        """Append one message atomically; returns the new message count.

        ``extra`` (v1.285.0): a few WHITELISTED fields the dashboard's chat
        message shape already knows — ``panelWho`` (the agent a line came
        from, e.g. ``remote:hermes``), ``panelKind`` (``progress`` / ``question``
        / ``done``) and ``documents`` (absolute paths) — so a remote agent's
        line on a phone thread renders attributed on the desktop too.

        Read-modify-write of ``messages_json`` in ONE session under the store
        lock; the same 200 messages PUT keeps stay live and (48-b) the ones
        that leave MOVE to the thread's older messages in this same write
        (kept live when they cannot be kept: nothing is ever dropped); content
        capped at the turn's 12000-char input cap; bumps ``updated_at``. Raises
        ``ValueError`` on a vanished thread (callers ``resolve`` first, so
        this is a bug/race worth hearing about — silently dropping a phone
        message would be worse). Publishes CHAT_THREAD_UPDATED best-effort.

        v1.142.0: every entry carries an ``at`` (ISO, server clock — the daemon
        IS the writer here, so there is no client time to defer to), and the
        thread is re-indexed for history search inside this same session, under
        this same lock, BEFORE the commit — so a phone conversation is as
        searchable as a desktop one, and the transcript can never commit
        without its docs.

        v1.327.0: a ``user`` line on an archived daemon-owned chat un-archives
        it in this same session (:meth:`_revive_if_archived`).
        """
        entry: dict[str, Any] = {
            "role": role,
            "content": str(content or "")[:_MAX_CONTENT],
            "at": utcnow().isoformat(),
        }
        for key in _EXTRA_KEYS:
            if extra and extra.get(key):
                entry[key] = extra[key]
        if "peerQuestion" in entry:
            from ..peers.ask_back import clean as _clean_peer_question

            peer_question = _clean_peer_question(entry.pop("peerQuestion"))
            if peer_question is not None:
                entry["peerQuestion"] = peer_question
        # 48-b: BEFORE the transaction: a CREATE inside it would wait on the
        # write's own slot.
        older_ok = _older.ensure_older_table(self.engine)
        with self._lock, session_scope(self.engine) as db:
            r = db.get(ChatThreadRecord, thread_id)
            if r is None:
                raise ValueError(f"no such chat thread: {thread_id}")
            try:
                msgs = json.loads(r.messages_json or "[]")
                if not isinstance(msgs, list):
                    msgs = []
            except Exception:  # noqa: BLE001 — a corrupt blob must not wedge comm
                msgs = []
            msgs.append(entry)
            if len(msgs) > _MAX_MESSAGES and older_ok:
                try:
                    _older.keep_older(db, r, msgs[:-_MAX_MESSAGES], engine=self.engine, kind="comm")
                    msgs = msgs[-_MAX_MESSAGES:]
                except Exception:  # noqa: BLE001 — logged there; they stay live
                    pass
            r.messages_json = json.dumps(msgs)
            r.updated_at = utcnow()
            self._revive_if_archived(r, role)
            db.add(r)
            self._index_thread(db, r, msgs)
            db.commit()
            count = len(msgs)
        self._publish_updated(thread_id, count)
        return count

    # -- 39-c: a REPORT into a phone conversation ------------------------------
    def append_report(self, thread_id: str, line: dict[str, Any]) -> dict[str, Any]:
        """Idea 39 (39-c): write ONE report line (``agents/chat_delivery.
        report_line``'s shape) into this daemon-owned chat, the way
        ``daemon/chat_append.append_to_chat_thread`` writes one into a chat on
        the Chat page, under this store's lock in one transaction: the line's
        keys whitelisted and server-stamped, a repeat (its ``reportKey``, its
        run, a key a day-fold replaced) skipped, the day's line of the same
        record REPLACED in place (one line a day per record), older messages
        kept, history search re-indexed. A report never un-archives the chat
        (only the person's own line does). Returns ``{ok, why, appended,
        folded, skipped, archived?, title?}``; ``why`` "no such chat" when the
        chat is gone. BLOCKING; never raises."""
        from ..daemon import chat_append as _ca

        out: dict[str, Any] = {"ok": False, "why": "", "appended": 0, "folded": 0, "skipped": 0,
                               "updated_at": None}
        stamp = utcnow().isoformat()
        clean = _ca._clean_line(line, stamp)
        if clean is None:
            out["why"] = "not a report"
            return out
        older_ok = _older.ensure_older_table(self.engine)
        try:
            with self._lock, session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                if r is None:
                    out["why"] = "no such chat"
                    return out
                try:
                    msgs = json.loads(r.messages_json or "[]")
                    if not isinstance(msgs, list):
                        msgs = []
                except Exception:  # noqa: BLE001
                    msgs = []
                known: set[str] = set()
                for m in msgs:
                    if isinstance(m, dict):
                        known |= _ca._line_keys(m)
                if _ca._line_keys(clean) & known:
                    out["ok"] = True
                    out["skipped"] = 1
                    return out
                at = _ca._fold_index(msgs, clean)
                if at is not None:
                    msgs[at] = _ca._folded(msgs[at], clean)
                    out["folded"] = 1
                else:
                    msgs.append(clean)
                    out["appended"] = 1
                if len(msgs) > _MAX_MESSAGES and older_ok:
                    try:
                        _older.keep_older(db, r, msgs[:-_MAX_MESSAGES], engine=self.engine, kind="comm")
                        msgs = msgs[-_MAX_MESSAGES:]
                    except Exception:  # noqa: BLE001 — logged there; they stay live
                        pass
                r.messages_json = json.dumps(msgs)
                r.updated_at = utcnow()
                if getattr(r, "archived_at", None) is not None:
                    out["archived"] = True
                    out["title"] = str(r.title or "")
                db.add(r)
                self._index_thread(db, r, msgs)
                db.commit()
                out["ok"] = True
                out["updated_at"] = r.updated_at.isoformat() if r.updated_at else None
                count = len(msgs)
        except Exception as exc:  # noqa: BLE001 — never raises; the caller reads ``why``
            log.warning("report append failed for comm thread %s", thread_id, exc_info=True)
            return {**out, "ok": False, "why": f"could not append: {type(exc).__name__}", "appended": 0,
                    "folded": 0}
        # 40-c review: said as a report, as the Chat page's writer says it
        # (``chat_delivery`` passes ``who=REPORT_WHO`` to ``chat_append``).
        from ..agents.chat_delivery import REPORT_WHO

        self._publish_updated(thread_id, count, who=REPORT_WHO)
        return out

    #: 39-c: the ``setup_json`` key that holds each record's answer to "Send
    #: this schedule's reports to Telegram?" (``{"<kind>:<id>": "asked" |
    #: "yes" | "no"}``), at most :data:`REPORT_OUT_MAX` of them.
    REPORT_OUT_KEY = "report_out"
    REPORT_OUT_MAX = 200

    def report_out(self, thread_id: str, key: str) -> str:
        """This chat's answer for the record ``key`` ("" = never asked).
        Never raises ("" on a read that fails: nothing is sent)."""
        try:
            with session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                setup = json.loads((r.setup_json or "") or "{}") if r is not None else {}
            got = setup.get(self.REPORT_OUT_KEY) if isinstance(setup, dict) else None
            val = got.get(key) if isinstance(got, dict) else None
            return str(val) if isinstance(val, str) else ""
        except Exception:  # noqa: BLE001
            return ""

    def set_report_out(self, thread_id: str, key: str, value: str, *, only_from: "tuple[str, ...] | None" = None) -> "tuple[bool, str]":
        """Compare-and-set this chat's answer for the record ``key``, under
        this store's lock in one transaction: written only while the stored
        answer is one of ``only_from`` (None = any); ``value`` "" forgets it.
        Returns ``(written, previous)``. Never raises (``(False, "")``)."""
        try:
            with self._lock, session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                if r is None:
                    return False, ""
                # H-18: a saved setup that cannot be read is kept Local only
                # (never written back as an ordinary chat's).
                from ..providers.egress import setup_or_local_only

                setup = setup_or_local_only(r.setup_json)
                answers = setup.get(self.REPORT_OUT_KEY)
                answers = dict(answers) if isinstance(answers, dict) else {}
                prev = answers.get(key)
                prev = prev if isinstance(prev, str) else ""
                if only_from is not None and prev not in only_from:
                    return False, prev
                if value:
                    answers.pop(key, None)
                    answers[key] = value
                    while len(answers) > self.REPORT_OUT_MAX:
                        answers.pop(next(iter(answers)))
                else:
                    answers.pop(key, None)
                if answers:
                    setup[self.REPORT_OUT_KEY] = answers
                else:
                    setup.pop(self.REPORT_OUT_KEY, None)
                r.setup_json = json.dumps(setup) if setup else ""
                db.add(r)
                db.commit()
                return True, prev
        except Exception:  # noqa: BLE001
            log.warning("could not keep a report answer on %s", thread_id, exc_info=True)
            return False, ""

    def newest_report(self, thread_id: str, kind: str, record_id: str) -> "dict[str, Any] | None":
        """The newest report line of the record in this chat (None for
        none). Never raises."""
        try:
            with session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                msgs = json.loads(r.messages_json or "[]") if r is not None else []
            for m in reversed(msgs if isinstance(msgs, list) else []):
                src = m.get("reportFrom") if isinstance(m, dict) else None
                if isinstance(src, dict) and src.get("kind") == kind and str(src.get("id") or "") == record_id:
                    return dict(m)
            return None
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _revive_if_archived(record: ChatThreadRecord, role: str) -> None:
        """A message FROM the person (role ``user``) on an ARCHIVED
        daemon-owned chat clears ``archived_at`` (v1.327.0), so the chat comes
        back into the desktop list and a phone message is not missed. It rides
        the caller's session, so it commits with the append or not at all.

        Only the person's own line revives: Jarvis's reply, a job summary or a
        remote agent's line arriving after the user archived the chat leaves it
        archived (they reach the phone anyway, and an in-flight reply must not
        undo an archive the user just made). Never raises: an append must never
        fail over the list.
        """
        try:
            if (
                role == "user"
                and (record.owner or "user") == "daemon"
                and getattr(record, "archived_at", None) is not None
            ):
                record.archived_at = None
        except Exception:  # noqa: BLE001 — the message matters more than the list
            log.warning("could not un-archive comm thread %s",
                        getattr(record, "id", "?"), exc_info=True)

    def _index_thread(self, db: Any, record: ChatThreadRecord, msgs: list) -> None:
        """Re-index this comm thread for history search, in the CALLER's
        session (``db=``) so the docs commit with the transcript.

        Delete-all-then-insert, so an append is just "the thread is now this" —
        no incremental bookkeeping to get wrong, and the same 200-message
        horizon the row itself keeps. Never raises: a broken index must never
        cost the user an inbound phone message.
        """
        try:
            from ..core.db import search_index  # lazy: keeps the import graph flat

            index = search_index(self.engine)
            if index is None:
                return
            index.sync_thread(
                record.id,
                "comm",
                record.title or "",
                record.project_id or "",
                msgs,
                db=db,
            )
        except Exception:  # noqa: BLE001 — an append must never fail on search
            log.warning("history-search sync failed for comm thread %s",
                        getattr(record, "id", "?"), exc_info=True)

    def _publish_updated(self, thread_id: str, messages: int, *, who: str = "") -> None:
        """Best-effort CHAT_THREAD_UPDATED — never raises, works from the
        daemon loop (create_task), a foreign thread (run_coroutine_threadsafe
        onto ``set_loop``'s loop), or nowhere (silently dropped). ``who``
        (next leaps 40-c review): the writer, said only for a report
        (``chat_delivery.REPORT_WHO``, as the Chat page's own writer says
        it), so the day as it happened lists a phone conversation's report."""
        if self.event_bus is None:
            return
        try:
            coro = self.event_bus.publish(
                EventType.CHAT_THREAD_UPDATED,
                {"thread_id": thread_id, "messages": messages, **({"who": who} if who else {})},
            )
            try:
                asyncio.get_running_loop().create_task(coro)
            except RuntimeError:
                loop = self._loop
                if loop is not None and loop.is_running():
                    asyncio.run_coroutine_threadsafe(coro, loop)
                else:
                    coro.close()  # no loop to publish on — best-effort by design
        except Exception:  # noqa: BLE001 — an event must never break an append
            log.warning("chat.thread_updated publish failed", exc_info=True)

    # -- reads (never raise) -------------------------------------------------
    def history_body(self, thread_id: str) -> list[dict[str, str]]:
        """The WHOLE stored thread as ChatBody-shaped ``[{role, content}]``,
        roles coerced to user/assistant (a provider round rejects anything
        else). ``[]`` on any failure.

        v1.506.0 (north-star 6.8): no ``limit`` any more. Both phone lanes
        asked for the last 30 messages, a fixed slice taken BEFORE the chat
        turn's planner (``context.budget.plan_history``) could fit the
        conversation to the answering model's window — the forbidden
        ``messages[-N:]``. The thread is already bounded by its own live
        window (``_MAX_MESSAGES``, the 200 that ``append`` keeps live; 48-b:
        the older ones are kept beside it and never sent), and the planner
        decides what fits and says what it left out."""
        try:
            with session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                if r is None:
                    return []
                msgs = json.loads(r.messages_json or "[]")
            if not isinstance(msgs, list):
                return []
            out: list[dict[str, str]] = []
            for m in msgs:
                if not isinstance(m, dict):
                    continue
                role = "user" if m.get("role") == "user" else "assistant"
                content = str(m.get("content") or "")
                who = str(m.get("panelWho") or "") if role == "assistant" else ""
                if who:
                    # ANOTHER AGENT'S LINE (v1.285.0) — labelled the way the
                    # desktop lane labels it (``toRequestMessages``), so the
                    # model reads "what hermes said", never its OWN prior turn.
                    # A remote's words must not become Iron Jarvis's memory of
                    # what Iron Jarvis committed to.
                    name = who.split(":", 1)[1] if ":" in who else who
                    content = f"{agent_line_label(name)}\n{content}"
                elif role == "assistant" and isinstance(m.get("reportFrom"), dict):
                    # Idea 39 (39-c): a REPORT in a phone conversation wears
                    # the page's report label, so the lane fences it as
                    # outside data (``chat_refs.fence_agent_lines``) and the
                    # person's answer to it is read as one.
                    content = f"{_report_label(m['reportFrom'])}\n{content}"
                out.append({"role": role, "content": content})
            return out
        except Exception:  # noqa: BLE001 — a read helper must never take out a turn
            log.warning("history_body failed for %s", thread_id, exc_info=True)
            return []

    def history_rows(self, thread_id: str, limit: int = 60) -> list[dict[str, str]]:
        """The thread tail as the panel route reads a chat (v1.285.0):
        ``[{who, content}]`` with ``who`` = ``user`` / ``jarvis`` / the agent key
        an attributed line carries — so a remote addressed from the phone is
        shown the same conversation a desktop @-mention would be. ``[]`` on
        any failure."""
        return self._window(thread_id, limit, older=False)[0]

    def history_window(
        self, thread_id: str, limit: int = 60
    ) -> tuple[list[dict[str, str]], dict[str, int]]:
        """:meth:`history_rows`, and the rows with words OLDER than that tail,
        counted by who said them (build-out R0.1 review): a remote seat's
        transport is told how many it did not get, so another Iron Jarvis
        never states fewer left out than were. 48-b: the thread's older
        messages (kept beyond its live 200) are never passed either, so they
        are counted too. BLOCKING (callers on the loop use a thread).
        ``([], {})`` on any failure."""
        return self._window(thread_id, limit, older=True)

    @staticmethod
    def _window_row(m: Any) -> dict[str, str] | None:
        """One stored message as a remote is shown it, or None (no words)."""
        if not isinstance(m, dict):
            return None
        content = str(m.get("content") or "")
        if not content.strip():
            return None
        if m.get("role") == "user":
            who = "user"
        else:
            who = str(m.get("panelWho") or "jarvis")
            if who == "jarvis" and isinstance(m.get("reportFrom"), dict):
                # 39-c: said as a report, never Iron Jarvis's own words
                # (``agents/threads._speaker_line`` reads the label).
                content = f"{_report_label(m['reportFrom'])}\n{content}"
        return {"who": who, "content": content}

    def _window(
        self, thread_id: str, limit: int, *, older: bool
    ) -> tuple[list[dict[str, str]], dict[str, int]]:
        try:
            if int(limit) <= 0:
                return [], {}
            earlier: dict[str, int] = {}
            if older:
                # The older messages FIRST, then the live window: an append
                # between the two reads moves lines from the live window to
                # the older ones, so this order can miss one (count fewer),
                # never count one twice (``routes/agents._saved_chat_earlier``'s
                # order).
                earlier = _older.older_by_who(
                    self.engine, thread_id, lambda m: (self._window_row(m) or {}).get("who"),
                )
            with session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                if r is None:
                    return [], {}
                msgs = json.loads(r.messages_json or "[]")
            if not isinstance(msgs, list):
                return [], {}
            out = [row for row in map(self._window_row, msgs[-int(limit):]) if row is not None]
            for row in map(self._window_row, msgs[: max(0, len(msgs) - int(limit))]):
                if row is not None:
                    earlier[row["who"]] = earlier.get(row["who"], 0) + 1
            return out, earlier
        except Exception:  # noqa: BLE001 — a read helper must never take out a turn
            log.warning("history_rows failed for %s", thread_id, exc_info=True)
            return [], {}

    def attached_paths(self, thread_id: str) -> list[str]:
        """Every file the phone sent into this chat (10-a): the
        ``attachmentPaths`` of its user lines, oldest first, each once. The
        phone lane hands them to the next turn as ``thread_files`` (named,
        not re-read), so "now turn that into a memo" finds the earlier file.
        ``[]`` on any failure."""
        try:
            with session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                msgs = json.loads(r.messages_json or "[]") if r is not None else []
            out: list[str] = []
            for m in msgs if isinstance(msgs, list) else []:
                if not isinstance(m, dict) or m.get("role") != "user":
                    continue
                for p in m.get("attachmentPaths") or []:
                    if isinstance(p, str) and p and p not in out:
                        out.append(p)
            return out
        except Exception:  # noqa: BLE001 — a read helper must never take out a turn
            log.warning("attached_paths failed for %s", thread_id, exc_info=True)
            return []

    def get_setup_value(self, thread_id: str, key: str) -> str:
        """One string out of the thread's ``setup_json`` ("" when absent).
        Never raises."""
        try:
            with session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                raw = (r.setup_json or "") if r is not None else ""
            setup = json.loads(raw) if raw else {}
            val = setup.get(key) if isinstance(setup, dict) else None
            return str(val) if isinstance(val, str) else ""
        except Exception:  # noqa: BLE001
            return ""

    def set_setup_value(self, thread_id: str, key: str, value: str) -> bool:
        """Merge one string into the thread's ``setup_json`` (an empty value
        removes the key). Daemon-owned threads only get written here; the
        dashboard never PUTs them. Never raises; False when it did not land."""
        try:
            with self._lock, session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                if r is None:
                    return False
                # H-18: a saved setup that cannot be read is kept Local only
                # (never written back as an ordinary chat's).
                from ..providers.egress import setup_or_local_only

                setup = setup_or_local_only(r.setup_json)
                if value:
                    setup[key] = value
                else:
                    setup.pop(key, None)
                r.setup_json = json.dumps(setup) if setup else ""
                db.add(r)
                db.commit()
                return True
        except Exception:  # noqa: BLE001
            log.warning("set_setup_value failed for %s", thread_id, exc_info=True)
            return False

    def is_daemon_owned(self, thread_id: str) -> bool:
        """True iff the daemon writes this thread. Pre-reconciler rows read
        ``owner`` as NULL — that's "user" (zero behavior change). Never raises."""
        try:
            with session_scope(self.engine) as db:
                r = db.get(ChatThreadRecord, thread_id)
                return bool(r is not None and (r.owner or "user") == "daemon")
        except Exception:  # noqa: BLE001
            return False

    def thread_channel(self, thread_id: str) -> tuple[str, str] | None:
        """``(channel, sender_id)`` bound to a thread, for reply fan-out —
        ``None`` when unbound (retired via ``/new``, or not a comm thread).
        Never raises."""
        try:
            with session_scope(self.engine) as db:
                identity = db.exec(
                    select(CommIdentityRecord).where(
                        CommIdentityRecord.thread_id == thread_id
                    )
                ).first()
                if identity is None:
                    return None
                return (identity.channel, identity.sender_id)
        except Exception:  # noqa: BLE001
            return None
