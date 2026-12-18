"""A suggestion about your work on your two-way destination (next leaps 03-b;
build-out plan R3.35, idea 03; decision D-03.2).

When the owner turns on ``notice_to_destination`` ("Send suggestions to
Slack": the setting names the service, never a phone), a NEW suggestion from
the owner's own record (``motivation/notices``) is also sent, ONCE, to each
two-way destination the owner already talks to Iron Jarvis from, and is
answered there with a number:

* ``1`` Yes, ``2`` No, ``3`` Stop suggesting this kind, for a suggestion
  whose Yes starts the work in its folder (a watcher's new files, ``how``
  "run");
* ``2`` No and ``3`` Stop suggesting this kind only, for one whose Yes opens
  a chat in its folder on the PC (``how`` "chat"): that Yes is given on the
  PC, and a ``1`` hears so (the numbers keep one meaning everywhere).

THE RULES (D-03.2 and the plan's guardrails), all in :func:`send_one`:

* OFF until the owner turns it on (the setting's default; from chat it asks
  every time, ``floor_when``). Only suggestions made while it is on: the
  ``autonomy.proposed`` event of a NEW row is what sends (a suggestion folded
  into one already waiting publishes nothing).
* NEVER for a Local only row (the row's own mark, and the bus's stamp on the
  event), never for a client's folder (``wall.owners_of``: a folder a client
  or a waiting name owns, or a title that names a client; a map that cannot
  be read counts as owned), never under Emergency stop, never for a kind
  that is switched off.
* A suggestion that is no longer true is WITHDRAWN before it is sent
  (``notices.still_true``).
* ONCE per suggestion: ``phoned_at`` is claimed first (a compare-and-set),
  so two processes or a repeated event never send it twice. At most one
  message per new suggestion, so at most ``notice_max_per_day`` (3 by
  default) a day; "Stop suggesting this kind" (3) and the setting are its
  stop answers.
* Only the suggestion's TITLE leaves the PC (masked and scanned when it was
  made), never its facts, file names or a model's words.
* A numbered answer goes through the SAME approve and reject routes the
  page presses (``POST /proposals/{id}/approve`` and ``/reject``, through
  ``routes/improvements.answer_through_route``): Emergency stop refuses a
  Yes there exactly as on the page, and Stop turns the kind off through the
  one settings writer, with Undo.

Every destination in a test is a stand-in: no test reaches a real phone
channel. Everything here is BLOCKING (it reads rows and sends) and runs on
the event bus's worker thread or the phone door's ``asyncio.to_thread``;
nothing raises into a caller.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from sqlmodel import select

from ..core.db import session_scope
from .models import ProposalRecord

log = logging.getLogger(__name__)

#: The setting (``settings/schema``): off until the owner turns it on.
SETTING = "notice_to_destination"
#: The prompt ``kind`` on the phone (the SAME value as ``comm/prompts``'
#: ``SUGGESTION_KIND``; pinned equal by ``tests/test_work_notice_phone.py``).
#: Not imported from there: ``motivation`` stays out of ``comm``'s imports.
PROMPT_KIND = "suggestion"
#: The answers, in order: the number IS the place (1 Yes, 2 No, 3 Stop).
OPTIONS = ["Yes", "No", "Stop suggesting this kind"]
YES, NO, STOP = OPTIONS
#: How long the phone's question stays answerable by a bare number (then a
#: "2" is ordinary chat again; the suggestion still waits on Improvements).
PROMPT_TTL = timedelta(hours=24)

#: The label's two forms: the base (no two-way destination to name yet, and
#: chat's settings card), and the one that names the service(s).
LABEL_BASE = "Send suggestions to my two-way destination"
LABEL_NAMED = "Send suggestions to {where}"
HEAD = "Iron Jarvis noticed something in your work:"
RUN_ASK = "Reply with a number."
CHAT_ASK = ("Reply 2 or 3. To pick it up, answer Yes on Improvements in Iron Jarvis on your PC: "
            "it opens a chat in that folder.")
#: A "1" to a suggestion whose Yes opens a chat on the PC.
YES_ON_PC = ("This one is picked up on your PC: answer Yes on Improvements in Iron Jarvis and a chat "
             "opens in that folder. Reply 2 for No or 3 to stop suggesting this kind.")
NO_ROUTE = "Iron Jarvis can't answer this from here right now. Answer it on Improvements in Iron Jarvis."
NOT_WAITING = "That suggestion was already answered or is no longer true, so nothing changed."
#: A "1" refused because Emergency stop is on (the question is closed by
#: then, so it says where the Yes is given once it is off).
STOPPED_ON = ("Not done: Emergency stop is on, so nothing starts. Once it is off, answer Yes on "
              "Improvements in Iron Jarvis.")
SAID_NO = "→ No. Iron Jarvis won't suggest that again."
STARTED = "→ Yes. It has started in that folder; the result waits in Iron Jarvis."
_QUESTION_CAP = 500


def _cfg(platform: Any) -> Any:
    return getattr(platform, "config", None)


def setting_on(platform: Any) -> bool:
    """``notice_to_destination`` is ON only when it is exactly True (not set,
    or anything else, reads off: D-03.2)."""
    return getattr(_cfg(platform), SETTING, False) is True


def _naive(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------- #
# where it goes
# --------------------------------------------------------------------------- #
def _two_way(ch: Any) -> bool:
    try:
        return bool(ch is not None and ch.chat_enabled() and ch.has_credentials())
    except Exception:  # noqa: BLE001 — a config quirk is not two-way
        return False


def service_words(ch: Any, name: str) -> str:
    """The destination as a sentence names it: "Slack", "Telegram",
    "email", else its own name."""
    return str(getattr(ch, "display_name", "") or "") or str(name)


def destinations(notifier: Any) -> list[tuple[str, Any]]:
    """``[(name, channel)]``: every two-way destination (chat on, its
    credentials there), in the notifier's order. Never raises."""
    out: list[tuple[str, Any]] = []
    if notifier is None:
        return out
    try:
        for name in notifier.channels():
            ch = notifier.get(name)
            if _two_way(ch):
                out.append((str(name), ch))
    except Exception:  # noqa: BLE001
        log.debug("work notices: the two-way destinations could not be read", exc_info=True)
    return out


def setting_label(platform: Any) -> str:
    """The setting as the Settings page names it: "Send suggestions to
    Slack" (the service, never a phone); two services read "Slack and
    Telegram" (in A to Z order); none yet reads :data:`LABEL_BASE`. Never
    raises."""
    seen: list[str] = []
    for name, ch in destinations(getattr(platform, "notifier", None)):
        word = service_words(ch, name)
        if word and word not in seen:
            seen.append(word)
    if not seen:
        return LABEL_BASE
    seen.sort(key=str.casefold)
    where = seen[0] if len(seen) == 1 else ", ".join(seen[:-1]) + " and " + seen[-1]
    return LABEL_NAMED.format(where=where)


# --------------------------------------------------------------------------- #
# the message
# --------------------------------------------------------------------------- #
def how_of(p: ProposalRecord) -> str:
    from .notices import HOW_CHAT, HOW_RUN

    how = str(p.decoded_action().get("how") or HOW_CHAT)
    return how if how in (HOW_CHAT, HOW_RUN) else HOW_CHAT


def message_words(title: str, how: str) -> str:
    """The message (and the line on the phone chat on the PC): the title
    only, then the numbered answers this suggestion takes."""
    from .notices import HOW_RUN

    head = f"{HEAD} {' '.join(str(title or '').split())[:_QUESTION_CAP]}"
    if how == HOW_RUN:
        listing = "\n".join(f"{i}. {o}" for i, o in enumerate(OPTIONS, 1))
        return f"{head}\n{listing}\n{RUN_ASK}"
    return f"{head}\n2. {NO}\n3. {STOP}\n{CHAT_ASK}"


def answer_hint(how: str) -> str:
    from .notices import HOW_RUN

    return "Reply 1 for Yes, 2 for No or 3 to stop suggesting this kind." if how == HOW_RUN else \
        "Reply 2 for No or 3 to stop suggesting this kind."


# --------------------------------------------------------------------------- #
# the rules
# --------------------------------------------------------------------------- #
def client_folder(platform: Any, p: ProposalRecord) -> bool:
    """Is ``p`` about a client's work (its folder owned by a client or a
    waiting name, or its title naming a client)? Unsure: yes (fail closed)."""
    try:
        from ..workmap.clients import store as _clients
        from ..workmap.clients import wall as _wall

        owners = _wall.owners_of(_clients.load_wall_map(platform.engine), folder=p.folder or "", title=p.title or "",
                                 waiting=True)
    except Exception:  # noqa: BLE001 — the map could not be read: a client's, for all we know
        return True
    return owners is None or bool(owners)


def _claim(engine: Any, proposal_id: str, when: datetime) -> bool:
    """``phoned_at`` set while it was empty and the row still waits: True
    iff THIS call set it (once per suggestion, ever)."""
    from sqlalchemy import update

    with session_scope(engine) as db:
        res = db.exec(
            update(ProposalRecord)  # type: ignore[call-overload]
            .where(ProposalRecord.id == proposal_id, ProposalRecord.status == "pending",
                   ProposalRecord.phoned_at.is_(None))  # type: ignore[union-attr]
            .values(phoned_at=when)
        )
        db.commit()
        return bool(getattr(res, "rowcount", 0))


def _identities(engine: Any, channel: str) -> list[Any]:
    from ..comm.models import CommIdentityRecord

    with session_scope(engine) as db:
        return list(db.exec(select(CommIdentityRecord).where(CommIdentityRecord.channel == channel)))


def send_one(platform: Any, proposal_id: str, *, store: Any, notifier: Any, thread_store: Any = None,
             now: "datetime | None" = None) -> list[dict[str, Any]]:
    """Send waiting suggestion ``proposal_id`` to every two-way destination
    once, when every rule in the module docstring allows; one answerable
    prompt per allowed sender (``store.register``), the line onto that
    phone chat on the PC, then the message. Returns what was sent
    (``[{channel, sender, prompt_id, sent}]``). BLOCKING; never raises."""
    from . import notices as N

    out: list[dict[str, Any]] = []
    try:
        if not setting_on(platform) or N.stopped(platform) or not N.master_on(platform):
            return out
        engine = platform.engine
        with session_scope(engine) as db:
            p = db.get(ProposalRecord, str(proposal_id or ""))
            if p is not None:
                db.expunge(p)
        if p is None or p.source != N.SOURCE or p.status != "pending" or p.phoned_at is not None:
            return out
        if p.local_only is not False or not N.kind_on(platform, p.kind):  # H-5: unreadable = Local only
            return out
        if client_folder(platform, p):
            return out
        targets = destinations(notifier)
        if not targets:
            return out
        if not N.still_true(platform, p.id):
            return out  # withdrawn before it was ever sent
        when = _naive(now) or _now()
        if not _claim(engine, p.id, when):
            return out
        from ..comm.prompts import _send_chunked_sync

        words = message_words(p.title, how_of(p))
        question = " ".join(str(p.title or "").split())[:_QUESTION_CAP]
        for name, ch in targets:
            for identity in _identities(engine, name):
                try:
                    if not ch.is_authorized(identity.sender_id):
                        continue  # fail closed: a shrunk allowlist hears nothing
                    thread_id = str(identity.thread_id or "")
                    if thread_store is not None:
                        try:
                            thread_id = thread_store.resolve(name, identity.sender_id, identity.display_name).id
                        except Exception:  # noqa: BLE001 — the prompt still registers
                            log.debug("work notices: the phone chat could not be found", exc_info=True)
                    prompt = store.register(PROMPT_KIND, p.id, question, list(OPTIONS), name,
                                            identity.sender_id, thread_id)
                    if prompt is None:
                        continue
                    if thread_store is not None and thread_id:
                        try:
                            thread_store.append(thread_id, "assistant", words)
                        except Exception:  # noqa: BLE001 — sent anyway
                            log.debug("work notices: the line could not land on the phone chat", exc_info=True)
                    sent = _send_chunked_sync(ch, words, chat_id=identity.sender_id)
                    out.append({"channel": name, "sender": identity.sender_id, "prompt_id": prompt.id,
                                "sent": bool(sent)})
                except Exception:  # noqa: BLE001 — one sender never skips the rest
                    log.warning("work notices: a suggestion could not be sent to %s", name, exc_info=True)
        return out
    except Exception:  # noqa: BLE001 — a suggestion never breaks its caller
        log.warning("work notices: a suggestion could not be sent", exc_info=True)
        return out


def deliver(event: Any, *, platform: Any, store: Any, notifier: Any, thread_store: Any = None) -> list[dict]:
    """The ``autonomy.proposed`` bus handler (``daemon/app`` registers it): a
    NEW suggestion from the record (``source`` "notice") goes out through
    :func:`send_one`. An event stamped Local only by the bus sends nothing.
    BLOCKING (the bus's worker thread); never raises."""
    try:
        from ..core.events import LOCAL_ONLY_KEY, EventType

        etype = event.get("type") if isinstance(event, dict) else getattr(event, "type", "")
        if etype != EventType.AUTONOMY_PROPOSED:
            return []
        payload = (event.get("payload") if isinstance(event, dict) else getattr(event, "payload", None)) or {}
        from .notices import SOURCE

        if payload.get("source") != SOURCE or payload.get(LOCAL_ONLY_KEY) is True:
            return []
        if not setting_on(platform):
            return []
        return send_one(platform, str(payload.get("proposal_id") or ""), store=store, notifier=notifier,
                        thread_store=thread_store)
    except Exception:  # noqa: BLE001 — the event bus must survive any handler
        log.warning("work notices: the phone handler failed", exc_info=True)
        return []


# --------------------------------------------------------------------------- #
# the answer (the phone door, ``comm/inbound``)
# --------------------------------------------------------------------------- #
def prompt_fresh(engine: Any, prompt: Any, now: "datetime | None" = None) -> bool:
    """Is the phone's question still answerable: its suggestion still waits
    and it was asked under :data:`PROMPT_TTL` ago? BLOCKING; never raises
    (unsure: not fresh, so a bare number is never misread)."""
    try:
        made = _naive(getattr(prompt, "created_at", None))
        if made is None or (_naive(now) or _now()) - made > PROMPT_TTL:
            return False
        with session_scope(engine) as db:
            p = db.get(ProposalRecord, str(getattr(prompt, "ref_id", "") or ""))
            return p is not None and p.status == "pending"
    except Exception:  # noqa: BLE001
        return False


def how_for(engine: Any, proposal_id: str) -> "tuple[str, str]":
    """``(how, kind)`` of ``proposal_id``: what a Yes does ("chat" or "run")
    and its kind; ``("", "")`` when it is gone. BLOCKING; never raises."""
    try:
        with session_scope(engine) as db:
            p = db.get(ProposalRecord, str(proposal_id or ""))
            return (how_of(p), str(p.kind or "")) if p is not None else ("", "")
    except Exception:  # noqa: BLE001
        return "", ""


def route_deps(platform: Any) -> Any:
    """The daemon's deps (``d``) whose app the routes are pressed through,
    or None outside a running daemon."""
    w = getattr(platform, "config_writer", None)
    d = getattr(w, "d", None)
    return d if d is not None and getattr(d, "suggestion_app", None) is not None else None


def route_for(proposal_id: str, answer: str) -> "tuple[str, dict[str, Any]]":
    """``(path, body)`` of the route an answer presses: the page's own."""
    pid = quote(str(proposal_id or ""), safe="")
    if answer == YES:
        return f"/proposals/{pid}/approve", {}
    return f"/proposals/{pid}/reject", ({"stop_kind": True} if answer == STOP else {})


async def answer(d: Any, proposal_id: str, said: str) -> "tuple[int, str]":
    """Press the route ``said`` names (:func:`route_for`) in this process:
    ``(status, detail)`` (``detail`` is the route's refusal, "" on success).
    Never raises."""
    from ..daemon.routes.improvements import answer_through_route

    path, body = route_for(proposal_id, said)
    return await answer_through_route(d, "POST", path, body)


async def answer_full(d: Any, proposal_id: str, said: str) -> "tuple[int, str, str]":
    """:func:`answer`, plus the kind a No's "Stop suggesting this kind?" is
    about (next leaps 03-d: the route's ``ask_stop``, the third No in a row;
    "" for none). Never raises."""
    from ..daemon.routes.improvements import answer_through_route_full

    path, body = route_for(proposal_id, said)
    status, detail, got = await answer_through_route_full(d, "POST", path, body)
    ask = got.get("ask_stop") if isinstance(got.get("ask_stop"), dict) else {}
    return status, detail, str(ask.get("kind") or "") if said == NO else ""


#: 03-d: after the third No in a row, the destination hears the question and
#: where it is answered (the numbered question is closed by then).
#: It names the kind: the next suggestion to reach the phone may be another
#: kind, and its 3 would stop THAT kind.
ASK_AFTER_NO = "{ask} Answer 3 on the next suggestion about {words}, or turn them off in Settings › Automation."


def answered_words(said: str, status: int, detail: str, kind: str = "", ask: str = "") -> str:
    """What the phone hears after its answer went through the route (the
    route's own refusal when it refused; Stop in the words the route's note
    uses). Emergency stop's refusal is said in the phone's own sentence
    (:data:`STOPPED_ON`: the question is closed, so the Yes is given on
    Improvements once it is off)."""
    from .engine import EMERGENCY_STOP_YES
    from .notices import kind_words

    if status == 404 or status == 409:
        return NOT_WAITING
    words = " ".join(str(detail or "").split())
    if status == 403 and words == EMERGENCY_STOP_YES:
        return STOPPED_ON
    if not 200 <= status < 300:
        return f"Not done: {words}" if words else "Not done: Iron Jarvis refused it."
    if said == STOP:
        return (f"→ Iron Jarvis won't suggest {kind_words(kind)} again. "
                "Turn them back on in Settings › Automation.")
    if said == NO:
        if ask:
            from .notice_learning import ask_words

            return f"{SAID_NO} {ASK_AFTER_NO.format(ask=ask_words(ask), words=kind_words(ask))}"
        return SAID_NO
    return STARTED


__all__ = [
    "ASK_AFTER_NO", "CHAT_ASK", "HEAD", "LABEL_BASE", "LABEL_NAMED", "NO", "NO_ROUTE", "NOT_WAITING", "OPTIONS", "PROMPT_KIND",
    "PROMPT_TTL", "RUN_ASK", "SAID_NO", "SETTING", "STARTED", "STOP", "STOPPED_ON", "YES", "YES_ON_PC", "answer", "answer_full",
    "answer_hint",
    "answered_words", "client_folder", "deliver", "destinations", "how_for", "how_of", "message_words",
    "prompt_fresh", "route_deps", "route_for", "send_one", "service_words", "setting_label", "setting_on",
]
