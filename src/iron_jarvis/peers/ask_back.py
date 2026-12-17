"""Next leaps 41-b, the asking side's half: a question from a paired computer
about a task this one sent it, and the person's answer.

The desk's run asks (``agents/remote_ask``); the question arrives at this
computer's message-back door for that remote (``POST
/agents/remote/{name}/inbound``, ``kind: "question"``). There:

* :func:`question_of` reads it: only from a PAIRED computer whose switch
  "Ask me questions about tasks I send it" is on HERE (read fresh at the door,
  every question; off is a 403 in words, and the desk's run decides by
  itself), with its ids and up to four choices, and only when the task was
  sent from a chat (a question needs a chat to wait in: anything else is a 409
  in words, and nothing is written);
* the line lands in that chat (the one writer, ``daemon/chat_append``) with
  ``peerQuestion`` beside it, which the chat page draws as a question card
  with a box to answer (``components/chat/PeerQuestion``);
* the person's answer, from the card (``POST /peers/{name}/answer``; answering
  in words through Jarvis is not built yet, see the rules entry's "Left
  open"), goes through :func:`answer`: the line is CLAIMED under the
  conversation lock first (open -> sending: two presses, from two windows,
  never send two answers), the answer is sent to the desk with this
  computer's token for it (``link.answer``), and the line is SETTLED under the
  same lock (answered, gone when the desk says the question is no longer
  waiting, or back to open when the desk could not be reached), only by the
  claim that took it. A reopened chat shows the answer, never the box again.

The question is the other computer's words: it stays an agent's line, fenced
when it reaches a model here (``chat_refs.fence_agent_lines``).
"""

from __future__ import annotations

import asyncio
import json
import secrets as _secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from ..core.db import CONVERSATION_WRITE_LOCK, session_scope
from ..core.events import EventType
from ..core.ids import utcnow
from ..core.logging import get_logger

log = get_logger(__name__)

#: The key on a chat line (``daemon/chat_append.LINE_KEYS``,
#: ``comm/threads._EXTRA_KEYS``; the page's ``ChatMessage.peerQuestion``).
LINE_KEY = "peerQuestion"

#: Where a question stands.
OPEN = "open"
SENDING = "sending"
ANSWERED = "answered"
GONE = "gone"
STATES = (OPEN, SENDING, ANSWERED, GONE)

#: A claim older than this is a press whose computer stopped (a restart in
#: the middle of sending): the question is open again.
SENDING_STALE_S = 60.0

#: The longest answer kept on the line (the desk takes up to the same).
ANSWER_CHARS = 2000
WORDS_CHARS = 300

# --------------------------------------------------------------------------- #
# the words
# --------------------------------------------------------------------------- #

NO_CHAT = (
    "This task was not sent from a chat on this computer, so there is nowhere to ask its "
    "question. Decide by yourself."
)
BAD_QUESTION = "A question from another Iron Jarvis needs its question and task ids."
NO_SUCH_QUESTION = "That question is not in this chat."
ALREADY = "That question already has an answer."
BEING_SENT = "That answer is being sent already."
EMPTY = "Write an answer first."
TOO_LONG = f"An answer can be up to {ANSWER_CHARS} characters."
NO_SUCH_PEER = "No paired computer has that name."
NO_TOKEN = "This computer lost its token for that one. Remove it and pair again."
# NONE_OPEN, newest_open() and read_lines() have no caller yet: they wait for
# the "answer in words" chat tool named under the rules entry's "Left open".
NONE_OPEN = "No question from another computer is waiting in this chat."


def gone_words(name: str) -> str:
    return f"{name} no longer waits for this answer: its task ended, the wait ran out, or it was answered."


def sent_words(name: str) -> str:
    return f"Sent to {name}. Its task carries on with your answer."


def not_sent_words(name: str, why: str) -> str:
    why = " ".join(str(why or "").split()).rstrip(".")
    return f"The answer did not reach {name}" + (f": {why}" if why else "") + ". Try again."


def phone_words(name: str) -> str:
    """Under a question that reached a phone chat: where to answer it."""
    return (
        f"{name} waits up to 30 minutes for an answer, then decides by itself. Answer it in "
        "Iron Jarvis on this computer: open this chat there."
    )


# --------------------------------------------------------------------------- #
# the line
# --------------------------------------------------------------------------- #


def _id(raw: Any) -> str:
    from ..agents.remote_ask import valid_id

    return raw if valid_id(raw) else ""


def _iso(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        when = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).isoformat()


def clean(raw: Any) -> dict[str, Any] | None:
    """``peerQuestion`` in its own shape only, sizes capped, or None. Pure."""
    from ..agents.remote_ask import clean_choices

    if not isinstance(raw, dict):
        return None
    peer = " ".join(str(raw.get("peer") or "").split())[:60]
    qid, sid = _id(raw.get("id")), _id(raw.get("session"))
    if not peer or not qid or not sid:
        return None
    state = raw.get("state") if raw.get("state") in STATES else OPEN
    out: dict[str, Any] = {"peer": peer, "id": qid, "session": sid, "state": state,
                           "choices": clean_choices(raw.get("choices"))}
    until = _iso(raw.get("until"))
    if until:
        out["until"] = until
    for key, cap in (("answer", ANSWER_CHARS), ("words", WORDS_CHARS)):
        if isinstance(raw.get(key), str) and raw[key].strip():
            out[key] = raw[key].strip()[:cap]
    if state == SENDING:
        for key in ("claim", "sendingAt"):
            if isinstance(raw.get(key), str):
                out[key] = raw[key][:80]
    return out


def question_of(body: dict[str, Any], name: str, now: datetime | None = None) -> dict[str, Any] | None:
    """The ``peerQuestion`` for a question's body from paired computer
    ``name`` (its ids, its choices masked, how long it waits, capped at the
    asking side's own limit), or None when its ids are missing. Pure."""
    from ..agents.remote_ask import ASK_WAIT_S, clean_choices
    from ..detections.redact import mask

    qid, sid = _id(body.get("question_id")), _id(body.get("session_id"))
    if not qid or not sid:
        return None
    choices = [str(mask(c) or "").strip() for c in clean_choices(body.get("choices"))]
    out: dict[str, Any] = {"peer": name, "id": qid, "session": sid, "state": OPEN,
                           "choices": [c for c in choices if c]}
    until = _iso(body.get("until"))
    now = now or utcnow()
    latest = now + timedelta(seconds=ASK_WAIT_S + 300)
    if until and now <= datetime.fromisoformat(until) <= latest:
        out["until"] = until
    return out


#: H-35 (part I): what the question's line (the card and the phone) says of
#: the other computer's choices that were held back.
CHOICES_HELD = "{n} choice{s} from {name} {was} held back because {it} looked like {kind}."
#: ... and when a choice could not be checked at all.
CHOICES_UNCHECKED = "The choices from {name} were held back because they could not be checked."


def hold_back_choices(q: dict[str, Any], name: Any,
                      question_held: bool = False) -> tuple[dict[str, Any], str, dict[str, Any] | None]:
    """``(q, words, verdict)`` (H-35 part I): every choice of a question from
    paired computer ``name`` scanned as the question's own words are
    (``detect_injection``), each on its own. A choice that reads like an
    order is held back: ``q`` keeps only the others, ``words`` says how
    many were held back and why (the line, so the card and the phone say
    it), and ``verdict`` is the first flagged scan (for the one
    ``context.blocked``). A question whose own words were held back
    (``question_held``) keeps no choice: they answer a question nobody sees.
    Never raises: a scan that fails holds every choice back."""
    from ..agents.inbound_scan import KIND_WORDS, OTHER_KIND

    choices = [str(c) for c in (q.get("choices") or [])]
    who = " ".join(str(name or "").split()) or "the other computer"
    if not choices:
        return q, "", None
    if question_held:
        return {**q, "choices": []}, "", None
    kept: list[str] = []
    held: list[dict[str, Any]] = []
    try:
        from ..computeruse.safety import detect_injection

        for choice in choices:
            verdict = detect_injection(choice)
            if verdict.get("flagged"):
                held.append(verdict)
            else:
                kept.append(choice)
    except Exception:  # noqa: BLE001 — unsure: every choice is held back
        log.warning("a question's choices could not be scanned; they are held back", exc_info=True)
        return ({**q, "choices": []}, CHOICES_UNCHECKED.format(name=who),
                {"flagged": True, "category": "unscanned", "reason": "the choices could not be checked"})
    if not held:
        return q, "", None
    n = len(held)
    kind = KIND_WORDS.get(str(held[0].get("category") or ""), OTHER_KIND)
    words = CHOICES_HELD.format(n=n, s="" if n == 1 else "s", name=who, was="was" if n == 1 else "were",
                                it="it" if n == 1 else "they", kind=kind)
    return {**q, "choices": kept}, words, held[0]


def phone_text(question: str, q: dict[str, Any]) -> str:
    """The question as a phone shows it: the words, the choices, where to answer."""
    text = str(question or "").strip()
    if q.get("choices"):
        text += "\n\n" + "\n".join(f"{i}. {c}" for i, c in enumerate(q["choices"], 1))
    return text + "\n\n" + phone_words(q.get("peer") or "The other computer")


# --------------------------------------------------------------------------- #
# claim and settle, under the conversation lock
# --------------------------------------------------------------------------- #


def _publish(event_bus: Any, thread_id: str) -> None:
    if event_bus is None:
        return
    try:
        coro = event_bus.publish(
            EventType.CHAT_THREAD_UPDATED, {"thread_id": thread_id, "who": "peer_answer", "entries": 0}
        )
        try:
            asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            asyncio.run(coro)
    except Exception:  # noqa: BLE001 — an event never breaks the write
        log.warning("chat.thread_updated publish failed", exc_info=True)


def _find(msgs: list, peer: str, question_id: str) -> int | None:
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        q = m.get(LINE_KEY) if isinstance(m, dict) else None
        if isinstance(q, dict) and q.get("id") == question_id and q.get("peer") == peer:
            return i
    return None


def newest_open(msgs: Any, peer: str = "") -> dict[str, Any] | None:
    """The newest question still open in ``msgs`` (from ``peer`` when named,
    any case). Pure."""
    want = " ".join(str(peer or "").split()).casefold()
    for m in reversed(msgs if isinstance(msgs, list) else []):
        q = clean(m.get(LINE_KEY)) if isinstance(m, dict) else None
        if q and q["state"] in (OPEN, SENDING) and (not want or q["peer"].casefold() == want):
            return q
    return None


def _write(engine: Any, thread_id: str, change: Any) -> tuple[bool, Any]:
    """Run ``change(msgs) -> (write?, result)`` on the saved chat's lines
    under the conversation lock, in one transaction; the stamp moves only
    when something was written. BLOCKING."""
    from ..core.models import ChatThreadRecord
    from ..daemon.chat_append import _next_stamp

    with CONVERSATION_WRITE_LOCK, session_scope(engine) as db:
        r = db.get(ChatThreadRecord, thread_id)
        if r is None:
            return False, None
        try:
            msgs = json.loads(r.messages_json or "[]")
        except Exception:  # noqa: BLE001
            msgs = []
        if not isinstance(msgs, list):
            msgs = []
        write, result = change(msgs)
        if write:
            r.messages_json = json.dumps(msgs)
            r.updated_at = _next_stamp(r.updated_at)
            db.add(r)
            db.commit()
        return write, result


def read_lines(engine: Any, thread_id: str) -> list:
    """The saved chat's live lines (BLOCKING; [] when there is none)."""
    from ..core.models import ChatThreadRecord

    with session_scope(engine) as db:
        r = db.get(ChatThreadRecord, thread_id)
        try:
            msgs = json.loads(r.messages_json or "[]") if r is not None else []
        except Exception:  # noqa: BLE001
            msgs = []
    return msgs if isinstance(msgs, list) else []


def claim(engine: Any, thread_id: str, peer: str, question_id: str,
          now: datetime | None = None) -> tuple[str, dict[str, Any] | None]:
    """Take the question for one answer: open (or a stale claim) becomes
    sending, with a claim id. ``("", question)`` when taken, else the reason
    in words. Checked and written under ONE lock. BLOCKING."""
    now = now or utcnow()

    def change(msgs: list) -> tuple[bool, Any]:
        at = _find(msgs, peer, question_id)
        q = clean(msgs[at].get(LINE_KEY)) if at is not None else None
        if q is None:
            return False, (NO_SUCH_QUESTION, None)
        if q["state"] in (ANSWERED, GONE):
            return False, (ALREADY if q["state"] == ANSWERED else gone_words(peer), None)
        if q["state"] == SENDING:
            since = _iso(q.get("sendingAt"))
            if since and (now - datetime.fromisoformat(since)).total_seconds() < SENDING_STALE_S:
                return False, (BEING_SENT, None)
        q.update(state=SENDING, claim=_secrets.token_hex(8), sendingAt=now.isoformat())
        msgs[at] = {**msgs[at], LINE_KEY: q}
        return True, ("", q)

    _w, result = _write(engine, thread_id, change)
    return result if result is not None else (NO_SUCH_QUESTION, None)


def settle(engine: Any, thread_id: str, peer: str, question_id: str, claim_id: str, state: str,
           *, answer: str = "", words: str = "", event_bus: Any = None) -> bool:
    """End the claim ``claim_id``: answered (with the answer), gone, or open
    again. Only the claim that took the question settles it. Checked and
    written under ONE lock. BLOCKING; True when written."""

    def change(msgs: list) -> tuple[bool, Any]:
        at = _find(msgs, peer, question_id)
        q = clean(msgs[at].get(LINE_KEY)) if at is not None else None
        if q is None or q["state"] != SENDING or q.get("claim") != claim_id:
            return False, False
        q.pop("claim", None)
        q.pop("sendingAt", None)
        q["state"] = state
        if answer:
            q["answer"] = answer[:ANSWER_CHARS]
        if words:
            q["words"] = words[:WORDS_CHARS]
        else:
            q.pop("words", None)
        msgs[at] = {**msgs[at], LINE_KEY: q}
        return True, True

    written, _ = _write(engine, thread_id, change)
    if written:
        _publish(event_bus, thread_id)
    return written


# --------------------------------------------------------------------------- #
# the answer
# --------------------------------------------------------------------------- #


async def answer(platform: Any, peer_name: str, thread_id: str, question_id: str,
                 text: str) -> dict[str, Any]:
    """Send the person's ``text`` as the answer to ``question_id`` in chat
    ``thread_id``, asked by paired computer ``peer_name``. Returns ``{ok,
    state, said}`` (``said`` in plain words). Never raises."""
    from . import link as L
    from .store import store_for

    text = str(text or "").strip()
    if not text:
        return {"ok": False, "state": "", "said": EMPTY}
    if len(text) > ANSWER_CHARS:
        return {"ok": False, "state": "", "said": TOO_LONG}
    try:
        store = await asyncio.to_thread(store_for, platform)
        peer = await asyncio.to_thread(store.get, peer_name)
    except Exception:  # noqa: BLE001
        peer = None
    if peer is None:
        return {"ok": False, "state": "", "said": NO_SUCH_PEER}
    name = str(peer.name)
    why, q = await asyncio.to_thread(claim, platform.engine, thread_id, name, question_id)
    if q is None:
        # The line's own state, so the card can tell "gone for good" from
        # "answered already" and "being sent already" (those two never end
        # the question on the card: the line says how it stands).
        state = {ALREADY: ANSWERED, BEING_SENT: SENDING, NO_SUCH_QUESTION: ""}.get(why, GONE)
        return {"ok": False, "state": state, "said": why}
    claim_id = str(q.get("claim") or "")
    bus = getattr(platform, "event_bus", None)
    token = await asyncio.to_thread(store.out_token, peer)
    state, words, ok = OPEN, "", False
    if not token:
        words = NO_TOKEN
    else:
        try:
            status, said = await L.answer(peer.address, token, q["session"], question_id, text)
        except L.LinkFailed as exc:
            status, said = 0, exc.words
        except Exception:  # noqa: BLE001 — in words, never the exception's text
            log.warning("paired computer: an answer could not be sent", exc_info=True)
            status, said = 0, ""
        if status // 100 == 2:
            state, ok = ANSWERED, True
        elif status == 404:
            state, words = GONE, gone_words(name)
        else:
            words = not_sent_words(name, said)
    await asyncio.to_thread(
        settle, platform.engine, thread_id, name, question_id, claim_id, state,
        answer=text if ok else "", words=words if state == GONE else "", event_bus=bus,
    )
    if ok:
        return {"ok": True, "state": ANSWERED, "said": sent_words(name)}
    return {"ok": False, "state": state, "said": words or not_sent_words(name, "")}
