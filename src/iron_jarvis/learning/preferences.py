"""Preferences you approve (v1.305.0; idea from agent-personalizer, MIT).

Every lesson now carries a STATUS (``learning/models.py``): ``confirmed`` (it
reaches prompts), ``proposed`` (noticed, waiting for the user) or ``declined``
(the user said "not this" — final). This module owns the proposed/declined
life cycle:

* :func:`suggest_for_turn` — the ONE helper both chat lanes call after a turn
  (lock-step). When the user's message is a correction of HOW the assistant
  answers (``learning.corrections.is_correction``) and the user made a
  SIMILAR correction in a DIFFERENT turn within the last 30 days (this
  conversation's earlier turns, other chat threads, phone threads), it mints
  ONE ``proposed`` row and returns the ``suggestion`` the done frame / POST
  response carries. Never raises, never slows a turn noticeably: the
  detector runs first (pure regex, on the loop), the DB look-back runs off
  the loop under a time budget, and any failure answers ``None``.
* :func:`scan_sources` — the consent-per-press deeper look: the user's own
  typed messages in their newest Claude Code / Codex sessions (the v1.290.0
  read-only ``history/`` reader; the session's OWN file only — subagent
  transcripts hold the parent agent's prompts, not the user's), the same
  detector, the same caps.
* list / keep / decline / ask-again / edit / forget for the routes.

Rules every path keeps: a proposal whose signature matches ANY existing
confirmed, proposed or declined row is never minted (declined is final until
the user presses "Ask again", which deletes the declined row); at most
:data:`MAX_OPEN` proposed rows exist at once (the oldest are kept; extras are
not minted); evidence quotes are clipped to :data:`QUOTE_CHARS`; no message
text is ever logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlmodel import select

from ..core.db import session_scope
from ..core.ids import utcnow
from .corrections import (
    MAX_CHARS,
    client_correction_text,
    has_client_one_off,
    is_client_scoped_correction,
    is_correction,
    is_substance_correction,
    maybe_client_scoped,
    proposal_text,
    signature,
    similar,
)
from .models import (
    STATUS_CONFIRMED,
    STATUS_DECLINED,
    STATUS_PROPOSED,
    LessonRecord,
    lesson_status,
)

log = logging.getLogger(__name__)

#: At most this many proposed rows wait for the user at once.
MAX_OPEN = 3
#: How far back the chat look-back reads.
LOOKBACK_DAYS = 30
#: Most chat threads the look-back opens (newest first).
MAX_THREADS = 200
#: Evidence entries kept on one row / quotes on one suggestion.
MAX_EVIDENCE = 5
MAX_QUOTES = 2
#: Longest evidence quote.
QUOTE_CHARS = 160
#: Longest kept / edited preference sentence.
MAX_TEXT = 280
#: Rows the Kept list shows.
KEPT_LIMIT = 100
#: The in-turn look-back's time budget (seconds) — a suggestion is never
#: worth a slow reply. Past it the turn answers ``suggestion: null``.
TURN_BUDGET_S = 2.0
#: Newest sessions per source the deeper look reads.
SCAN_SESSIONS = 20

#: v1.414.0: "code" — said in a coding session (Chat › Code).
#: v1.501.0: "run" — NOT the owner's words: what an agent run was asked (a
#: preference the run guessed) or a task note a lesson was condensed from.
WHERE_RUN = "run"
WHERES = ("chat", "phone", "build", "code", "claude-code", "codex", WHERE_RUN)
#: Where a run's evidence opens (the dashboard's own address for a run).
RUN_LINK = "/sessions/"
SCAN_SOURCES = {"claude-code": "Claude Code", "codex": "Codex"}

#: Sources the prompt never reads (task reflections — see learning.engine).
_NOT_PREFERENCES = ("reflection",)

#: v1.507.0 (north-star plan 7.1): a suggestion from what went wrong in a
#: chat — the owner undid a change a reply made, corrected a reply's
#: substance ("no, cash basis, not accrual"), or gave a reply a thumbs-down
#: with a note. Its words are the OWNER's (their correction, their note, their
#: request), its evidence links the chat, and once kept it is told only where
#: the client wall lets that chat be told (:func:`told_lessons`).
SOURCE_WENT_WRONG = "went_wrong"
#: v1.507.0 (plan 7.3): a suggestion "Reflect" made from low-scoring agent
#: runs (a model's words, or the scores' own when no model answered); its
#: evidence links the runs, and it is walled by them the same way.
SOURCE_REFLECTED = "reflected"
#: Client-scoped preference proposed from a chat correction ("for Hartleys,
#: always use cash basis" or "for this client, ..." inside a confirmed client's
#: folder). Waits as ``proposed`` under ``scope = "client:<client_id>"``; on
#: Keep it is promoted into the client store and removed from ``LessonRecord``
#: so it never leaks into global readers.
SOURCE_CLIENT_PREFERENCE = "client_preference"
CLIENT_SCOPE_PREFIX = "client:"
#: The sources whose rows reach a prompt only through the client wall, by
#: the chats and runs their evidence links (:func:`told_lessons`).
WALLED_SOURCES = (SOURCE_WENT_WRONG, SOURCE_REFLECTED)
#: Where a chat's evidence opens (the address ``memory.fabric`` reads back).
CHAT_LINK = "/chat?thread="

#: One minting at a time, so two turns cannot both pass the cap / never-ask check.
_MINT_LOCK = threading.Lock()


class PreferenceConflict(ValueError):
    """The row is not in a state that action applies to (-> 409)."""


class PreferenceInvalid(ValueError):
    """The sentence cannot be kept (-> 400)."""


class PreferenceChanged(PreferenceConflict):
    """18-c: its sentence is no longer the one the caller expected (-> 409)."""


# --------------------------------------------------------------------------- #
# views
# --------------------------------------------------------------------------- #


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    try:
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.isoformat()
    except Exception:  # noqa: BLE001
        pass
    return str(value) or None


def evidence_of(row: Any) -> list[dict[str, Any]]:
    """The row's evidence list, validated (a corrupt blob reads as [])."""
    raw = getattr(row, "evidence_json", None)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return []
    out: list[dict[str, Any]] = []
    if not isinstance(data, list):
        return out
    for item in data[:MAX_EVIDENCE]:
        if not isinstance(item, dict):
            continue
        ev = _evidence(
            str(item.get("quote") or ""),
            at=str(item.get("at") or ""),
            where=str(item.get("where") or ""),
            link=str(item.get("link") or ""),
        )
        if ev is not None:
            out.append(ev)
    return out


def _origin(row: Any) -> str | None:
    raw = getattr(row, "origin", None)
    if raw in ("said", "noticed"):
        return raw
    # An older row: a stated preference was said; anything else has no origin.
    return "said" if getattr(row, "source", "") == "preference" and raw is None else None


def pref_view(row: Any) -> dict[str, Any]:
    """The one wire shape of a preference row (every route returns this)."""
    evidence = evidence_of(row)
    return {
        "id": str(getattr(row, "id", "") or ""),
        "text": str(getattr(row, "text", "") or ""),
        "status": lesson_status(row),
        "origin": _origin(row),
        "source": str(getattr(row, "source", "") or ""),
        "weight": int(getattr(row, "weight", 0) or 0),
        "created_at": _iso(getattr(row, "created_at", None)),
        "decided_at": _iso(getattr(row, "decided_at", None)),
        "count": len(evidence),
        "evidence": evidence,
    }


def _evidence(quote: str, *, at: str = "", where: str = "chat", link: str = "") -> dict[str, Any] | None:
    q = " ".join(str(quote or "").split())
    if not q:
        return None
    if len(q) > QUOTE_CHARS:
        q = q[: QUOTE_CHARS - 1].rstrip() + "…"
    out: dict[str, Any] = {
        "quote": q,
        "at": at or "",
        "where": where if where in WHERES else "chat",
    }
    if link:
        out["link"] = link
    return out


# --------------------------------------------------------------------------- #
# list + decisions
# --------------------------------------------------------------------------- #


def list_preferences(engine) -> dict[str, Any]:
    """``{kept, suggested, never}`` — every list bounded."""
    from .engine import confirmed_clause

    with session_scope(engine) as db:
        kept = list(
            db.exec(
                select(LessonRecord)
                .where(LessonRecord.scope == "user")
                .where(LessonRecord.source.not_in(list(_NOT_PREFERENCES)))
                .where(confirmed_clause())
                .order_by(LessonRecord.weight.desc(), LessonRecord.created_at.desc())
                .limit(KEPT_LIMIT)
            )
        )
        suggested = list(
            db.exec(
                select(LessonRecord)
                .where(LessonRecord.status == STATUS_PROPOSED)
                .order_by(LessonRecord.created_at.asc())
                .limit(KEPT_LIMIT)
            )
        )
        never = list(
            db.exec(
                select(LessonRecord)
                .where(LessonRecord.status == STATUS_DECLINED)
                .order_by(LessonRecord.decided_at.desc(), LessonRecord.created_at.desc())
                .limit(KEPT_LIMIT)
            )
        )
    return {
        "kept": [pref_view(r) for r in kept],
        "suggested": [pref_view(r) for r in suggested],
        "never": [pref_view(r) for r in never],
        "open_limit": MAX_OPEN,
    }


def clean_text(text: Any) -> str:
    """A kept / edited sentence: 1–280 chars, scanned for prompt injection,
    with every secret-looking value masked (``engine.without_secrets``, the
    v1.499.3 rule: a preference is told to every later turn). Every writer
    of a preference's sentence comes through here: an edit on the page or
    from the chat's "From memory" box, a suggestion kept with its sentence
    changed, chat's ``lesson_add`` / ``preference_edit``, and a client's
    preference (``workmap/clients/store._clean_preference``, chat's
    ``client_preference_add`` / ``_change``).

    Raises :class:`PreferenceInvalid` with a plain sentence otherwise."""
    from ..core.promptguard import scan_context
    from .engine import without_secrets

    clean = " ".join(without_secrets(str(text or "")).split())
    if not clean:
        raise PreferenceInvalid("Write the preference as a sentence first — it is empty.")
    if len(clean) > MAX_TEXT:
        raise PreferenceInvalid(
            f"That preference is {len(clean)} characters — keep it to {MAX_TEXT} or fewer."
        )
    result = scan_context(clean, source="preference", cap=None)
    if result.blocked:
        raise PreferenceInvalid(
            "That sentence reads like an instruction planted for the assistant, "
            "so it was not kept — say it in your own words."
        )
    return clean


def _get(db, pref_id: str) -> LessonRecord:
    row = db.get(LessonRecord, pref_id) if pref_id else None
    if row is None:
        raise KeyError(pref_id)
    return row


def _detached(db, row: LessonRecord) -> LessonRecord:
    db.refresh(row)
    db.expunge(row)
    return row


def keep(engine, pref_id: str, text: Any = None) -> LessonRecord:
    """proposed -> confirmed (optionally with the user's edited sentence).
    A client-scoped proposal (``source == SOURCE_CLIENT_PREFERENCE``) is
    promoted into the client store on Keep and removed from ``LessonRecord``
    so it stays strictly behind the Client Wall and never leaks globally."""
    new_text = clean_text(text) if text is not None else None
    client_promote: tuple[str, str, bool, list[dict[str, Any]]] | None = None
    with session_scope(engine) as db:
        row = _get(db, pref_id)
        if lesson_status(row) != STATUS_PROPOSED:
            raise PreferenceConflict("That is not a suggestion waiting for an answer any more.")
        if row.source == SOURCE_CLIENT_PREFERENCE and str(row.scope or "").startswith(CLIENT_SCOPE_PREFIX):
            cid = str(row.scope)[len(CLIENT_SCOPE_PREFIX):]
            final_text = new_text if new_text is not None else clean_text(row.text)
            raw_ev = []
            try:
                parsed = json.loads(row.evidence_json or "[]")
                if isinstance(parsed, list):
                    raw_ev = [e for e in parsed if isinstance(e, dict)]
            except (TypeError, ValueError):
                raw_ev = []
            local_only = any(bool(e.get("local_only")) for e in raw_ev)
            client_promote = (cid, final_text, local_only, raw_ev)
            out = LessonRecord(
                id=row.id,
                text=final_text,
                scope=row.scope,
                source=row.source,
                weight=row.weight,
                status=STATUS_CONFIRMED,
                origin=row.origin,
                evidence_json=row.evidence_json,
                signature=row.signature,
                created_at=row.created_at,
                decided_at=utcnow(),
            )
        else:
            if new_text is not None:
                row.text = new_text
            row.status = STATUS_CONFIRMED
            row.decided_at = utcnow()
            db.add(row)
            db.commit()
            out = _detached(db, row)
    if client_promote is not None:
        from types import SimpleNamespace

        from ..workmap.clients import ClientError
        from ..workmap.clients import store as _cstore
        from ..workmap.models import CLIENT_PREF_SAID

        cid, final_text, local_only, raw_ev = client_promote
        try:
            _cstore.keep_preference(
                SimpleNamespace(engine=engine),
                cid,
                final_text,
                origin=CLIENT_PREF_SAID,
                local_only=local_only,
                evidence=raw_ev,
            )
        except ClientError as exc:
            raise PreferenceConflict(str(exc)) from None
        with session_scope(engine) as db:
            live = db.get(LessonRecord, pref_id)
            if live is not None:
                db.delete(live)
                db.commit()
        return out
    if out.source == SOURCE_DISTILLED:
        settle_condensed(engine)
    _shared_changed()
    return out


def decline(engine, pref_id: str) -> LessonRecord:
    """proposed -> declined (final: never proposed again)."""
    with session_scope(engine) as db:
        row = _get(db, pref_id)
        if lesson_status(row) != STATUS_PROPOSED:
            raise PreferenceConflict("That is not a suggestion waiting for an answer any more.")
        row.status = STATUS_DECLINED
        row.decided_at = utcnow()
        db.add(row)
        db.commit()
        out = _detached(db, row)
    if out.source == SOURCE_DISTILLED:
        settle_condensed(engine)
    return out


# --------------------------------------------------------------------------- #
# condensed lessons (v1.501.0, decision D3)
# --------------------------------------------------------------------------- #

#: The source of a lesson a model condensed from task notes.
SOURCE_DISTILLED = "distilled"
#: The source of a task note (``LearningEngine.reflect``).
SOURCE_REFLECTION = "reflection"
#: Most condensed rows read when working out which notes they name.
_CONDENSED_SCAN = 2000


def note_ids_of(row: Any) -> list[str]:
    """The task-note ids a condensed lesson was made from (its evidence's
    ``lesson_id``; the FULL stored list, not the five the page shows)."""
    try:
        data = json.loads(getattr(row, "evidence_json", None) or "[]")
    except (TypeError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    return [str(e["lesson_id"]) for e in data if isinstance(e, dict) and e.get("lesson_id")]


def named_notes(db) -> dict[str, set[str]]:
    """``{status: {note id, …}}`` — the task notes each status of condensed
    lesson names (inside ``db``). A note named by ANY condensed row is never
    condensed again, and never merged away by dedup."""
    out: dict[str, set[str]] = {}
    rows = db.exec(
        select(LessonRecord).where(LessonRecord.source == SOURCE_DISTILLED).limit(_CONDENSED_SCAN)
    )
    for row in rows:
        ids = note_ids_of(row)
        if ids:
            out.setdefault(lesson_status(row), set()).update(ids)
    return out


def settle_condensed(engine) -> int:
    """After a condensed lesson is answered: the task notes a KEPT condensed
    lesson names go, once no condensed lesson that still WAITS names them. A
    note only declined lessons name stays (the owner said no to the summary,
    not to the notes). Returns the notes removed. Blocking; never raises."""
    try:
        with session_scope(engine) as db:
            named = named_notes(db)
            gone = named.get(STATUS_CONFIRMED, set()) - named.get(STATUS_PROPOSED, set())
            removed = 0
            for note_id in sorted(gone):
                row = db.get(LessonRecord, note_id)
                if row is not None and row.source == SOURCE_REFLECTION:
                    db.delete(row)
                    removed += 1
            if removed:
                db.commit()
            return removed
    except Exception:  # noqa: BLE001 — the answer stands; the notes wait
        log.warning("condensed lessons: the notes could not be settled", exc_info=True)
        return 0


def ask_again(engine, pref_id: str) -> str:
    """Delete a declined row, so the same correction may be suggested again."""
    with session_scope(engine) as db:
        row = _get(db, pref_id)
        if lesson_status(row) != STATUS_DECLINED:
            raise PreferenceConflict("Only a preference you said \"not this\" to can be asked again.")
        db.delete(row)
        db.commit()
    return pref_id


def edit(engine, pref_id: str, text: Any) -> LessonRecord:
    """Change a kept preference's sentence."""
    new_text = clean_text(text)
    with session_scope(engine) as db:
        row = _get(db, pref_id)
        if lesson_status(row) != STATUS_CONFIRMED:
            raise PreferenceConflict("Only a kept preference can be edited — keep it first.")
        row.text = new_text
        db.add(row)
        db.commit()
        out = _detached(db, row)
    _shared_changed()
    return out


def forget(engine, pref_id: str, *, expect_text: "str | None" = None) -> str:
    """Delete a kept preference. 18-c: with ``expect_text``, only while its
    sentence still reads so (checked in the same transaction as the delete;
    :class:`PreferenceChanged` otherwise)."""
    with session_scope(engine) as db:
        row = _get(db, pref_id)
        if lesson_status(row) != STATUS_CONFIRMED:
            raise PreferenceConflict(
                "Only a kept preference can be forgotten here — a suggestion is answered with Not this."
            )
        if expect_text is not None and " ".join(str(row.text or "").split()) != " ".join(expect_text.split()):
            raise PreferenceChanged("The preference was changed since.")
        db.delete(row)
        db.commit()
    _shared_changed()
    return pref_id


def add_lesson(engine, text: Any, scope: str = "user") -> LessonRecord:
    """A lesson the USER wrote ("remember that I prefer…") — THE body of
    ``POST /lessons`` (v1.438.0: lifted so chat's ``lesson_add`` takes the
    same path): weighted as an explicit preference, confirmed and "said".
    Raises :class:`PreferenceInvalid` for an empty text. Blocking.

    Every secret-looking value is masked before it is kept
    (``engine.without_secrets``, the v1.499.3 rule: a lesson is told to every
    later turn, and its words reach the ledger when it is changed later)."""
    from .engine import without_secrets

    clean = without_secrets(str(text or "")).strip()
    if not clean:
        raise PreferenceInvalid("text is required")
    with session_scope(engine) as db:
        row = LessonRecord(
            text=clean[:2000], scope=scope or "user", source="preference", weight=3,
            # v1.305.0: typed by the user = said + kept.
            status=STATUS_CONFIRMED, origin="said",
        )
        db.add(row)
        db.commit()
        out = _detached(db, row)
    _shared_changed()  # v1.306.0: a shared block re-renders (debounced)
    return out


def _shared_changed() -> None:
    """v1.306.0: a confirmed preference changed — a switched-on "share with
    Build" re-renders its block (debounced, off the loop; never raises)."""
    from ..profile.share import notify_changed

    notify_changed()


# --------------------------------------------------------------------------- #
# minting
# --------------------------------------------------------------------------- #


def _blocked(db, sig: str) -> bool:
    """Does any existing row already cover ``sig``? Confirmed (kept or said),
    proposed (already asked) and declined (never ask again) all block."""
    return _covering(db, sig) is not None


def _covering(db, sig: str) -> str | None:
    """The status of the first row whose signature covers ``sig``, or None."""
    rows = db.exec(
        select(LessonRecord.text, LessonRecord.signature, LessonRecord.status, LessonRecord.source)
        .where(LessonRecord.source.not_in(list(_NOT_PREFERENCES)))
        .limit(2000)
    )
    for text, row_sig, status, _source in rows:
        other = row_sig if row_sig else signature(text or "")
        if similar(sig, other):
            return status if status in (STATUS_PROPOSED, STATUS_DECLINED) else STATUS_CONFIRMED
    return None


def _open_count(db) -> int:
    # v1.501.0: the open limit counts preference suggestions only; condensed
    # lessons wait as their own batch (``LearningEngine.distill`` makes no new
    # batch while one waits), so they never take a preference's place.
    return len(
        list(
            db.exec(
                select(LessonRecord.id)
                .where(LessonRecord.status == STATUS_PROPOSED)
                .where(LessonRecord.source != SOURCE_DISTILLED)
                .limit(MAX_OPEN + 1)
            )
        )
    )


#: ``mint_noticed`` outcomes.
NOTICED_SUGGESTED = "suggested"
NOTICED_KEPT = "already_kept"
NOTICED_WAITING = "already_waiting"
NOTICED_DECLINED = "declined_before"
NOTICED_FULL = "full"


def mint_noticed(
    engine, text: str, *, evidence: list[dict[str, Any]], source: str = "preference", weight: int = 5,
) -> tuple[LessonRecord | None, str]:
    """v1.501.0 (decision D2): a preference an agent run GUESSED waits for
    the owner — ONE ``proposed`` row, origin ``noticed``, the run as evidence
    — never a kept one. The same never-ask-twice rule and open limit as a
    repeated correction (:func:`mint`), under the same lock. Returns
    ``(row, NOTICED_SUGGESTED)`` or ``(None, reason)``. Blocking.

    v1.507.0 (north-star plan 7.1, 7.3): ``source`` / ``weight`` — what went
    wrong in a chat (:data:`SOURCE_WENT_WRONG`) and Reflect's suggestions
    (:data:`SOURCE_REFLECTED`) take this same path."""
    sig = signature(text)
    with _MINT_LOCK, session_scope(engine) as db:
        covered = _covering(db, sig) if sig else None
        if covered is not None:
            return None, {
                STATUS_PROPOSED: NOTICED_WAITING,
                STATUS_DECLINED: NOTICED_DECLINED,
            }.get(covered, NOTICED_KEPT)
        if _open_count(db) >= MAX_OPEN:
            return None, NOTICED_FULL
        row = LessonRecord(
            text=text,
            scope="user",
            source=source,
            weight=weight,
            status=STATUS_PROPOSED,
            origin="noticed",
            evidence_json=json.dumps(evidence[:MAX_EVIDENCE]),
            signature=sig or None,
        )
        db.add(row)
        db.commit()
        return _detached(db, row), NOTICED_SUGGESTED


def mint(engine, *, quotes: list[str], sig: str, evidence: list[dict[str, Any]]) -> LessonRecord | None:
    """Mint ONE proposed row, or ``None`` (covered already / cap full / no
    usable sentence). Serialised by a lock so concurrent turns cannot both
    pass the checks."""
    text = proposal_text(quotes)
    if not text or not sig:
        return None
    with _MINT_LOCK, session_scope(engine) as db:
        if _blocked(db, sig):
            return None
        if _open_count(db) >= MAX_OPEN:
            return None
        row = LessonRecord(
            text=text,
            scope="user",
            source="preference",
            weight=5,
            status=STATUS_PROPOSED,
            origin="noticed",
            evidence_json=json.dumps(evidence[:MAX_EVIDENCE]),
            signature=sig,
        )
        db.add(row)
        db.commit()
        return _detached(db, row)


# --------------------------------------------------------------------------- #
# the chat look-back
# --------------------------------------------------------------------------- #


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split())


def _parse_at(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _user_texts(messages: Any) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    if not isinstance(messages, list):
        return out
    for m in messages:
        if isinstance(m, dict) and m.get("role") == "user":
            out.append((_norm(m.get("content")), m.get("at")))
    return out


def _same_conversation(stored: list[str], current: list[str]) -> bool:
    """Is a stored thread THIS conversation (or a fork of it)? Its user
    messages and the turn's agree from the first one on. Those messages are
    already in the turn's body (or ARE the current message), so they must not
    be counted twice."""
    if not stored or not current or stored[0] != current[0]:
        return False
    return all(a == b for a, b in zip(stored, current))


def _matches(text: str, sig: str) -> bool:
    if not text or len(text) > MAX_CHARS:
        return False
    return is_correction(text) and similar(signature(text), sig)


def chat_occurrences(
    engine, body_user: list[str], cur_sig: str, *, now: datetime, where_now: str = "chat"
) -> list[dict[str, Any]]:
    """Earlier similar corrections: this conversation's earlier turns (from the
    body) and other chat / phone threads touched in the last 30 days.
    Newest first; each ``{quote, at, where, link?}``."""
    from ..core.models import ChatThreadRecord, chat_surface_only

    found: list[tuple[str, dict[str, Any]]] = []
    for text in body_user[:-1]:
        if _matches(text, cur_sig):
            ev = _evidence(text, at="", where=where_now)
            if ev is not None:
                found.append(("", ev))
    cutoff = now - timedelta(days=LOOKBACK_DAYS)
    with session_scope(engine) as db:
        rows = list(
            db.exec(
                select(
                    ChatThreadRecord.id,
                    ChatThreadRecord.owner,
                    ChatThreadRecord.messages_json,
                    ChatThreadRecord.updated_at,
                )
                .where(ChatThreadRecord.updated_at >= cutoff)
                # v1.367.0 (Phase 4 review): a Build session is not a chat —
                # its lines are never evidence linked as "/chat?thread=".
                .where(chat_surface_only(ChatThreadRecord.surface))
                .order_by(ChatThreadRecord.updated_at.desc())
                .limit(MAX_THREADS)
            )
        )
    for thread_id, owner, blob, updated in rows:
        try:
            msgs = json.loads(blob or "[]")
        except (TypeError, ValueError):
            continue
        users = _user_texts(msgs)
        if _same_conversation([t for t, _ in users], body_user):
            continue
        where = "phone" if (owner or "user") == "daemon" else "chat"
        fallback = _iso(updated) or ""
        for text, at_raw in users:
            at = _parse_at(at_raw)
            if at is not None and at < cutoff:
                continue
            if not _matches(text, cur_sig):
                continue
            ev = _evidence(
                text,
                at=(at.isoformat() if at is not None else fallback),
                where=where,
                link=f"/chat?thread={thread_id}",
            )
            if ev is not None:
                found.append((ev["at"], ev))
    found.sort(key=lambda pair: pair[0], reverse=True)
    return [ev for _, ev in found]


def _since(evidence: list[dict[str, Any]]) -> str:
    stamps = [e["at"] for e in evidence if e.get("at")]
    return min(stamps) if stamps else ""


def _resolve_folder_for_body(engine: Any, body: Any) -> str:
    ws = str(getattr(body, "workspace_dir", "") or "").strip()
    if ws:
        return ws
    pid = str(getattr(body, "project_id", "") or "").strip()
    if not pid or engine is None:
        return ""
    try:
        from ..core.models import Project

        with session_scope(engine) as db:
            proj = db.get(Project, pid)
            return str(getattr(proj, "root", "") or "").strip() if proj is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def resolve_client_correction(
    engine: Any, text: str, *, folder: str = "",
) -> "tuple[str, str, str] | None":
    """If ``text`` is a client-scoped correction naming ONE confirmed client
    or scoping ``for this/the client`` inside a confirmed client's folder,
    return ``(client_id, client_name, clean_preference_sentence)``.
    Returns ``None`` for waiting/unconfirmed/ambiguous clients or non-matches.
    BLOCKING; never raises."""
    if engine is None or not maybe_client_scoped(text):
        return None
    try:
        from ..workmap.clients import names as _cnames
        from ..workmap.clients import store as _cstore

        cmap = _cstore.load_wall_map(engine)
        named_ids = sorted(
            cid for cid in _cnames.named_in(text, cmap.names or {}, any_case=True)
            if cid in (cmap.names or {})
        )
        if len(named_ids) == 1:
            cid = named_ids[0]
            cname = str((cmap.names.get(cid) or ("",))[0] or "")
            if cname and is_client_scoped_correction(text, client_name=cname, in_client_folder=False):
                sentence = client_correction_text(text, cname)
                if sentence:
                    return cid, cname, sentence
            return None
        if len(named_ids) > 1:
            return None
        if folder and has_client_one_off(text):
            root = cmap.client_of(folder)
            if root is not None and is_client_scoped_correction(text, client_name="", in_client_folder=True):
                sentence = client_correction_text(text)
                if sentence:
                    return str(root.client_id), str(root.name), sentence
    except Exception:  # noqa: BLE001 — fail closed: never guess a client
        log.debug("client correction resolution skipped", exc_info=True)
    return None


def propose_client_preference(
    engine: Any,
    client_id: str,
    client_name: str,
    text: str,
    *,
    evidence: list[dict[str, Any]],
    local_only: bool = False,
) -> tuple[LessonRecord | None, str]:
    """Mint ONE proposed client-scoped preference waiting for the owner's
    Keep / Not this decision. Never silently writes a confirmed client
    preference; checks existing confirmed client preferences and pending /
    declined proposals so the same preference is never asked twice. BLOCKING."""
    try:
        clean = clean_text(text)
    except PreferenceInvalid:
        return None, "invalid"
    base_sig = signature(clean) or " ".join(clean.lower().split())
    client_sig = f"{CLIENT_SCOPE_PREFIX}{client_id}:{base_sig}"
    scope = f"{CLIENT_SCOPE_PREFIX}{client_id}"
    try:
        from ..workmap.clients import store as _cstore

        existing = _cstore.preferences(engine, client_id)
        for pref in existing:
            ptext = str(pref.get("text") or "")
            if ptext.casefold() == clean.casefold() or (base_sig and similar(base_sig, signature(ptext))):
                return None, NOTICED_KEPT
    except Exception:  # noqa: BLE001 — fail closed: do not duplicate if unreadable
        return None, "unreadable"

    stored_ev: list[dict[str, Any]] = []
    for item in (evidence or [])[:MAX_EVIDENCE]:
        if isinstance(item, dict):
            entry = dict(item)
            if local_only:
                entry["local_only"] = True
            entry.setdefault("client_id", client_id)
            entry.setdefault("client_name", client_name)
            stored_ev.append(entry)

    with _MINT_LOCK, session_scope(engine) as db:
        prior = list(
            db.exec(
                select(LessonRecord)
                .where(LessonRecord.scope == scope)
                .where(LessonRecord.source == SOURCE_CLIENT_PREFERENCE)
                .limit(200)
            )
        )
        for row in prior:
            rstat = lesson_status(row)
            other_sig = signature(row.text or "")
            same = (row.signature == client_sig) or (row.text or "").casefold() == clean.casefold() or (
                bool(base_sig) and bool(other_sig) and similar(base_sig, other_sig)
            )
            if same:
                if rstat == STATUS_PROPOSED:
                    return None, NOTICED_WAITING
                if rstat == STATUS_DECLINED:
                    return None, NOTICED_DECLINED
        if _open_count(db) >= MAX_OPEN:
            return None, NOTICED_FULL
        row = LessonRecord(
            text=clean,
            scope=scope,
            source=SOURCE_CLIENT_PREFERENCE,
            weight=5,
            status=STATUS_PROPOSED,
            origin="noticed",
            evidence_json=json.dumps(stored_ev),
            signature=client_sig,
        )
        db.add(row)
        db.commit()
        return _detached(db, row), NOTICED_SUGGESTED


def suggest_client_from_turn(engine: Any, body: Any, *, where: str = "") -> dict[str, Any] | None:
    """Synchronous core for proposing a client-scoped preference from a turn's
    last user message (call OFF the loop). Returns a suggestion payload or None."""
    msgs = list(getattr(body, "messages", None) or [])
    last = ""
    for m in reversed(msgs):
        if getattr(m, "role", "") == "user":
            last = _norm(getattr(m, "content", ""))
            break
    if not last:
        return None
    folder = _resolve_folder_for_body(engine, body)
    resolved = resolve_client_correction(engine, last, folder=folder)
    if resolved is None:
        return None
    cid, cname, sentence = resolved
    now = utcnow()
    where_now = where if where in WHERES else (
        "build" if str(getattr(body, "pane_id", "") or "").strip() else "chat"
    )
    tid = str(getattr(body, "thread_id", "") or "").strip()
    ev = _evidence(last, at=now.isoformat(), where=where_now, link=f"{CHAT_LINK}{tid}" if tid else "")
    if ev is None:
        return None
    if tid:
        ev["thread_id"] = tid
    from ..providers import egress as _egress

    local_only = bool(_egress.current_scope().on)
    row, outcome = propose_client_preference(
        engine, cid, cname, sentence, evidence=[ev], local_only=local_only,
    )
    if row is None or outcome != NOTICED_SUGGESTED:
        return None
    return {
        "id": row.id,
        "text": row.text,
        "count": 1,
        "quotes": [ev],
        "since": ev.get("at") or "",
        "client_id": cid,
        "client_name": cname,
    }


def suggest_from_turn(engine, body: Any, *, where: str = "") -> dict[str, Any] | None:
    """The synchronous core of :func:`suggest_for_turn` (call OFF the loop).
    ``where`` (v1.414.0) names where THIS turn was said ("code" for a coding
    session); "" = read off the body (a Build pane's chat, else chat)."""
    msgs = list(getattr(body, "messages", None) or [])
    body_user = [
        _norm(getattr(m, "content", "")) for m in msgs if getattr(m, "role", "") == "user"
    ]
    if not body_user or not body_user[-1]:
        return None
    current = body_user[-1]
    if not is_correction(current):
        return None
    cur_sig = signature(current)
    if not cur_sig:
        return None
    now = utcnow()
    where_now = where if where in WHERES else (
        "build" if str(getattr(body, "pane_id", "") or "").strip() else "chat"
    )
    earlier = chat_occurrences(engine, body_user, cur_sig, now=now, where_now=where_now)
    if not earlier:
        return None
    first = _evidence(current, at=now.isoformat(), where=where_now)
    if first is None:
        return None
    evidence = [first, *earlier][:MAX_EVIDENCE]
    row = mint(engine, quotes=[e["quote"] for e in evidence], sig=cur_sig, evidence=evidence)
    if row is None:
        return None
    return {
        "id": row.id,
        "text": row.text,
        "count": 1 + len(earlier),
        "quotes": evidence[:MAX_QUOTES],
        "since": _since([first, *earlier]),
    }


#: The session id a coding session's turn runs under (``build:<thread>`` —
#: harness/sessions.session_id_for).
_CODING_SESSION_PREFIX = "build:"


def where_for_session(session_id: Any) -> str:
    """"code" for a coding session's turn (v1.414.0), else ""."""
    return "code" if str(session_id or "").startswith(_CODING_SESSION_PREFIX) else ""


async def suggest_for_turn(platform: Any, body: Any, *, session_id: Any = None) -> dict[str, Any] | None:
    """THE lock-step helper both chat lanes call once per finished turn.

    v1.414.0: ``session_id`` — the turn's session; a coding session's
    (``build:<thread>``) quotes its words as said in a coding session. Its
    look-back is the CHAT one, unchanged: the session's own earlier turns
    count from the body (as a chat's do), and coding sessions are never read
    as "another conversation" (``chat_surface_only``), so one correction can
    never be counted twice — once from the body and once from its own stored
    copy, whose first message a Compact summary may have changed.

    Returns the ``suggestion`` value for the done frame / POST response —
    ``None`` almost always. The detector runs here first (pure, cheap); only a
    correction-shaped message pays the off-loop look-back, under
    :data:`TURN_BUDGET_S`. Never raises. (A look-back that overruns the
    budget keeps running on its worker thread; a row it mints then is not on
    this reply's card but waits on the Memory page.)
    """
    try:
        msgs = list(getattr(body, "messages", None) or [])
        last = ""
        for m in reversed(msgs):
            if getattr(m, "role", "") == "user":
                last = str(getattr(m, "content", "") or "")
                break
        if not last.strip():
            return None
        engine = getattr(platform, "engine", None)
        where = where_for_session(session_id)
        if engine is not None and not where and maybe_client_scoped(last):
            client_sug = await asyncio.wait_for(
                asyncio.to_thread(suggest_client_from_turn, engine, body),
                timeout=TURN_BUDGET_S,
            )
            if client_sug is not None:
                await _publish_suggested(platform, client_sug["id"], client_sug["text"], client_sug["count"], "chat")
                return client_sug
        if not is_correction(last):
            # v1.507.0 (north-star plan 7.1): a correction of SUBSTANCE in
            # the message after a reply leaves one suggestion that waits in
            # Improvements (never this reply's card: it is not a repeat).
            if is_substance_correction(last):
                await _suggest_substance(platform, body, session_id)
            return None
        if engine is None:
            return None
        # ``where`` is passed ONLY when set (a coding session), so a chat turn
        # calls the core exactly as before (test doubles take two arguments).
        suggestion = await asyncio.wait_for(
            asyncio.to_thread(suggest_from_turn, engine, body, **({"where": where} if where else {})),
            timeout=TURN_BUDGET_S,
        )
        if suggestion is not None:
            await _publish_suggested(platform, suggestion["id"], suggestion["text"], suggestion["count"], "chat")
        return suggestion
    except Exception as exc:  # noqa: BLE001 — a suggestion never fails a turn
        # The exception's TYPE only: a database error's text carries the
        # INSERT's parameters — the user's quoted words (reviewer).
        log.warning("preference suggestion skipped (%s)", type(exc).__name__)
        return None


async def _suggest_substance(platform: Any, body: Any, session_id: Any) -> None:
    """v1.507.0 (plan 7.1): the correction of substance's suggestion
    (``went_wrong.suggest_from_correction``), off the loop under the turn's
    budget. A coding session's turn is not read here (its lessons live in its
    own folder's library). Never raises; logs no words."""
    try:
        engine = getattr(platform, "engine", None)
        if engine is None or where_for_session(session_id):
            return
        from .went_wrong import publish_suggested, suggest_from_correction

        row = await asyncio.wait_for(
            asyncio.to_thread(suggest_from_correction, engine, body), timeout=TURN_BUDGET_S
        )
        if row is not None:
            await publish_suggested(getattr(platform, "event_bus", None), row)
    except Exception as exc:  # noqa: BLE001 — a suggestion never fails a turn
        log.warning("correction suggestion skipped (%s)", type(exc).__name__)


def fold_suggestion_states(engine, messages: Any) -> Any:
    """v1.414.0: the CURRENT answer of every suggestion a coding session's
    reply lines carry. A chat page stores the user's answer ON the message
    (it owns the thread and PUTs it); a coding session's lines are written by
    the daemon only, so its view reads the answer from the row itself: kept
    (with the words kept), declined, or gone (the row no longer exists).
    One indexed read for every id; BLOCKING; never raises (unreadable = the
    lines as stored)."""
    if not isinstance(messages, list):
        return messages
    ids = [
        str(m["suggestion"].get("id"))
        for m in messages
        if isinstance(m, dict) and isinstance(m.get("suggestion"), dict) and m["suggestion"].get("id")
    ]
    if not ids:
        return messages
    try:
        with session_scope(engine) as db:
            rows = {
                str(r.id): (lesson_status(r), r.text)
                for r in db.exec(select(LessonRecord).where(LessonRecord.id.in_(ids)))  # type: ignore[attr-defined]
            }
    except Exception:  # noqa: BLE001
        return messages
    out = []
    for m in messages:
        sug = m.get("suggestion") if isinstance(m, dict) else None
        if not isinstance(sug, dict) or not sug.get("id"):
            out.append(m)
            continue
        found = rows.get(str(sug["id"]))
        sug = dict(sug)
        if found is None:
            sug["state"] = "gone"
        elif found[0] == STATUS_CONFIRMED:
            sug.update(state="kept", text=found[1])
        elif found[0] == STATUS_DECLINED:
            sug["state"] = "declined"
        else:
            sug.pop("state", None)
        out.append({**m, "suggestion": sug})
    return out


async def _publish(platform: Any, event: str, payload: dict[str, Any]) -> None:
    bus = getattr(platform, "event_bus", None)
    if bus is None:
        return
    try:
        await bus.publish(event, payload)
    except Exception:  # noqa: BLE001 — a bus hiccup never loses the row
        log.debug("%s publish failed", event, exc_info=True)


async def _publish_suggested(platform: Any, pref_id: str, text: str, count: int, via: str) -> None:
    from ..core.events import EventType

    await _publish(
        platform,
        EventType.PREFERENCE_SUGGESTED,
        {"id": pref_id, "text": text, "count": int(count), "via": via},
    )


async def publish_suggested_noticed(bus: Any, row: Any, *, session_id: Any = None) -> None:
    """``preference.suggested`` (via "run", v1.501.0) for a preference an
    agent run guessed: the Improvements page re-reads on it; the bell shows
    only a scan's (``via == "scan"``). Never raises."""
    from ..core.events import EventType

    if bus is None:
        return
    try:
        await bus.publish(
            EventType.PREFERENCE_SUGGESTED,
            {"id": row.id, "text": row.text, "count": len(evidence_of(row)), "via": WHERE_RUN},
            session_id=session_id,
        )
    except Exception:  # noqa: BLE001 — a bus hiccup never loses the row
        log.debug("preference.suggested publish failed", exc_info=True)


async def publish_kept(platform: Any, row: Any) -> None:
    from ..core.events import EventType

    await _publish(platform, EventType.PREFERENCE_KEPT, {"id": row.id, "text": row.text})


async def publish_declined(platform: Any, row: Any) -> None:
    from ..core.events import EventType

    await _publish(platform, EventType.PREFERENCE_DECLINED, {"id": row.id})


# --------------------------------------------------------------------------- #
# the consent-per-press deeper look
# --------------------------------------------------------------------------- #


def sources_available() -> list[dict[str, Any]]:
    """Which of the user's other coding agents keep history on this PC."""
    from ..history import claude_code, codex

    out = []
    for sid, mod, sub in (("claude-code", claude_code, "projects"), ("codex", codex, "sessions")):
        try:
            available = (Path(mod.root()) / sub).is_dir()
        except Exception:  # noqa: BLE001
            available = False
        out.append({"id": sid, "label": SCAN_SOURCES[sid], "available": available})
    return out


def _typed_messages(harness: str, limit: int = SCAN_SESSIONS) -> tuple[int, list[dict[str, Any]]]:
    """``(sessions read, [{text, at}])`` — the user's OWN typed prompts in the
    newest ``limit`` sessions of ``harness``. The session's own file only:
    subagent transcripts hold the parent agent's prompts, not the user's.
    Read-only (the history reader opens files ``rb``)."""
    from ..history import index as hindex

    mod = hindex.HARNESSES[harness]
    read = 0
    out: list[dict[str, Any]] = []
    for summary in hindex.list_sessions(harness, limit=limit)[:limit]:
        path = Path(summary.get("file") or "")
        if not path.name:
            continue
        cut: list = []
        try:
            events = mod.map_events(hindex._records(path, cut), path, summary.get("id", ""))
        except OSError:
            continue
        read += 1
        for ev in events:
            if ev.get("action") != "prompt.submitted" or ev.get("subagent"):
                continue
            text = _norm(ev.get("text"))
            # A record wrapped in markup is the CLI's own, never typed: Claude
            # Code's `!` bash mode stores the command's OUTPUT as a user record
            # ("<bash-stdout>…</bash-stdout>"), as it does memory input and
            # other wrappers the history reader does not list (reviewer).
            if text.startswith("<"):
                continue
            if text and len(text) <= MAX_CHARS:
                out.append({"text": text, "at": str(ev.get("ts") or "")})
    return read, out


def _recent_chat_corrections(engine, now: datetime) -> list[dict[str, Any]]:
    """Correction-shaped user messages in chat / phone threads (30 days) —
    counted toward a scanned cluster, never minted on their own here."""
    from ..core.models import ChatThreadRecord, chat_surface_only

    cutoff = now - timedelta(days=LOOKBACK_DAYS)
    with session_scope(engine) as db:
        rows = list(
            db.exec(
                select(ChatThreadRecord.id, ChatThreadRecord.owner, ChatThreadRecord.messages_json)
                .where(ChatThreadRecord.updated_at >= cutoff)
                # v1.367.0 (Phase 4 review): never a Build session (see above).
                .where(chat_surface_only(ChatThreadRecord.surface))
                .order_by(ChatThreadRecord.updated_at.desc())
                .limit(MAX_THREADS)
            )
        )
    out: list[dict[str, Any]] = []
    for thread_id, owner, blob in rows:
        try:
            msgs = json.loads(blob or "[]")
        except (TypeError, ValueError):
            continue
        where = "phone" if (owner or "user") == "daemon" else "chat"
        for text, at_raw in _user_texts(msgs):
            if text and len(text) <= MAX_CHARS and is_correction(text):
                at = _parse_at(at_raw)
                out.append({
                    "text": text,
                    "at": at.isoformat() if at is not None else "",
                    "where": where,
                    "link": f"/chat?thread={thread_id}",
                })
    return out


def scan_sources(engine, sources: list[str]) -> dict[str, Any]:
    """Read the chosen sources' typed messages, cluster repeated corrections,
    mint proposed rows (same never-ask rule, same open cap). Blocking — call
    it off the loop. The result never carries message text beyond the
    minted proposal sentences, and nothing here logs message text."""
    by_source: dict[str, int] = {}
    pool: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for src in sources:
        n, msgs = _typed_messages(src)
        by_source[src] = n
        for m in msgs:
            key = (src, m["text"], m["at"])
            if key in seen:  # a resumed session repeats its history in a new file
                continue
            seen.add(key)
            if is_correction(m["text"]):
                pool.append({"text": m["text"], "at": m["at"], "where": src})
    now = utcnow()
    try:
        chat = _recent_chat_corrections(engine, now)
    except Exception:  # noqa: BLE001 — the chat side is a bonus, never a failure
        chat = []

    clusters: list[dict[str, Any]] = []
    for item in [*pool, *chat]:
        sig = signature(item["text"])
        if not sig:
            continue
        for c in clusters:
            if similar(sig, c["sig"]):
                c["items"].append(item)
                break
        else:
            clusters.append({"sig": sig, "items": [item]})

    minted: list[LessonRecord] = []
    skipped_full = False
    ranked = sorted(clusters, key=lambda c: len(c["items"]), reverse=True)
    for c in ranked:
        items = c["items"]
        if len(items) < 2 or not any(i["where"] in SCAN_SOURCES for i in items):
            continue
        items = sorted(items, key=lambda i: i.get("at") or "", reverse=True)
        evidence = [
            e for e in (
                _evidence(i["text"], at=i.get("at") or "", where=i["where"], link=i.get("link") or "")
                for i in items
            ) if e is not None
        ][:MAX_EVIDENCE]
        with _MINT_LOCK, session_scope(engine) as db:
            full = _open_count(db) >= MAX_OPEN
        if full:
            skipped_full = True
            break
        row = mint(engine, quotes=[e["quote"] for e in evidence], sig=c["sig"], evidence=evidence)
        if row is not None:
            minted.append(row)
    return {
        "sessions_read": int(sum(by_source.values())),
        "by_source": by_source,
        "suggestions": len(minted),
        "suggested": [pref_view(r) for r in minted],
        "skipped_full": skipped_full,
        "_minted": minted,
    }


async def publish_scan(platform: Any, minted: list[Any]) -> None:
    """``preference.suggested`` (via "scan") for each row a press minted."""
    for row in minted:
        await _publish_suggested(platform, row.id, row.text, len(evidence_of(row)), "scan")


# --------------------------------------------------------------------------- #
# the client wall for what went wrong (v1.507.0, north-star plan 7.1 / 7.3)
# --------------------------------------------------------------------------- #


def told_lessons(
    engine: Any,
    rows: list[Any],
    *,
    enforce_local_only: bool | None = None,
    ignore_owner_screen: bool = False,
) -> list[Any]:
    """``rows`` filtered by the active Client Wall (``workmap.clients.wall``),
    aligned with post-C5-A6 ``MemoryFabric._walled_lessons`` (C6-A5):

    * The owner's own screens (``wall.on_owner_screen()``) are not walled unless
      ``ignore_owner_screen=True`` (used by cloud CLI profile-share exports).
    * When ``not turn.ok`` or the client map is unreadable, fails closed and
      returns ``[]``.
    * ALL rows whose evidence links a chat or run (``distilled``, ``preference``,
      ``went_wrong``, ``reflected``, etc.) must pass ``wall.tell_passages`` for
      every linked source AND pass chunked ``wall.may_tell`` over ``r.text``.
    * ``WALLED_SOURCES`` rows (``went_wrong``, ``reflected``) with no linked
      evidence still fail closed (not told).
    * Other unsourced rows pass chunked ``wall.may_tell(turn, cmap, snippet=...)``
      whenever the Client Wall is active (``strict`` or non-empty client map).
    BLOCKING (the client map, cached, and the chats' and runs' folders);
    never raises."""
    rows = list(rows or [])
    if not rows:
        return []
    try:
        from ..memory.fabric import (
            _lesson_marked_local_only,
            _lesson_sources,
            _session_is_local_only,
        )
        from ..workmap.clients import store as client_store
        from ..workmap.clients import wall

        if not ignore_owner_screen and wall.on_owner_screen():
            return rows
        turn = wall.current()
    except Exception:  # noqa: BLE001 — fail closed
        log.debug("lessons could not be judged against the client wall; none are told", exc_info=True)
        return []

    strict = bool(
        getattr(turn, "outside", False)
        or getattr(turn, "owner", None) is not None
        or getattr(turn, "spans", False)
        or not getattr(turn, "ok", True)
    )
    cmap: Any = None
    cmap_unreadable = False
    if not getattr(turn, "ok", True):
        cmap_unreadable = True
    else:
        try:
            loaded = client_store.load_wall_map(engine)
            if isinstance(loaded, client_store.ClientMap):
                cmap = loaded
            elif engine is not None or strict:
                cmap_unreadable = True
        except Exception:  # noqa: BLE001 — unreadable: fail closed
            if engine is not None or strict:
                cmap_unreadable = True

    if not getattr(turn, "ok", True) or cmap_unreadable:
        return []

    # C8-A5 (P0) / C10-A1 (P0): Enforce Local-only filtering whenever the active
    # turn is cloud-bound or outside, or when explicitly forced (cloud CLI share).
    if enforce_local_only is not None:
        enforce_lo = bool(enforce_local_only)
    else:
        enforce_lo = True
        try:
            from ..providers import egress as _egress

            enforce_lo = bool(getattr(turn, "outside", False)) or (
                not bool(_egress.may_recall_local_only_chats())
            )
        except Exception:  # noqa: BLE001 — fail closed
            enforce_lo = True

    has_clients = bool(
        cmap is not None
        and (cmap.confirmed or cmap.waiting or cmap.names or cmap.waiting_names)
    )
    check_unsourced = strict or has_clients

    def _text_allowed(text: str) -> bool:
        if not check_unsourced:
            return True
        if cmap is None:
            return False
        full = str(text or "")
        if not wall.may_tell(turn, cmap, folder="", title="", snippet=full[:3500]):
            return False
        if len(full) > 3500:
            pos = 3300
            while pos < len(full):
                if not wall.may_tell(
                    turn, cmap, folder="", title="", snippet=full[pos : pos + 3500]
                ):
                    return False
                pos += 3300
        return True

    try:
        sources = [_lesson_sources(r) for r in rows]
        kept_home: "frozenset[str] | None" = None
        run_local: "dict[str, bool] | None" = None
        if enforce_lo:
            from ..providers import egress as _egress_lo

            kept_home = (
                _egress_lo.local_only_thread_ids(engine) if engine is not None else None
            )
            run_ids = sorted(
                {
                    ref
                    for refs in sources
                    for kind, ref in refs
                    if kind == wall.PASSAGE_RUN and ref
                }
            )
            run_local = {} if engine is not None else None
            if run_ids and engine is not None:
                try:
                    from ..core.models import Session as _Session

                    with session_scope(engine) as db:
                        sess_rows = list(
                            db.exec(select(_Session).where(_Session.id.in_(run_ids)))  # type: ignore[attr-defined]
                        )
                    run_local = {s.id: _session_is_local_only(s) for s in sess_rows}
                except Exception:  # noqa: BLE001 — fail closed on unreadable DB
                    run_local = None

        def _evidence_folders(row: Any) -> tuple[list[str], bool]:
            """Extract direct folder/workspace fields from raw ``evidence_json``
            (and any row-level folder/workspace attributes). Returns
            ``(folders, valid)`` where ``valid=False`` on malformed JSON."""
            folders: list[str] = []
            for attr in ("folder", "workspace", "workspace_path"):
                av = str(getattr(row, attr, "") or "").strip()
                if av:
                    folders.append(av)
            raw_ev = getattr(row, "evidence_json", None)
            if not raw_ev:
                return folders, True
            try:
                parsed = json.loads(raw_ev) if isinstance(raw_ev, str) else raw_ev
            except (TypeError, ValueError):
                return folders, False
            entries = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, dict) else [])
            for item in entries:
                if not isinstance(item, dict):
                    continue
                for key in ("folder", "workspace", "workspace_path"):
                    fv = str(item.get(key) or "").strip()
                    if fv:
                        folders.append(fv)
                extra_f = item.get("folders")
                if isinstance(extra_f, (list, tuple)):
                    for fv in extra_f:
                        fs = str(fv or "").strip()
                        if fs:
                            folders.append(fs)
            return folders, True

        passages = [
            (kind, ref, "", str(getattr(r, "text", "") or ""))
            for r, refs in zip(rows, sources)
            for kind, ref in refs
        ]
        verdicts = wall.tell_passages(engine, turn, passages) if passages else []
        out: list[Any] = []
        at = 0
        for r, refs in zip(rows, sources):
            text = str(getattr(r, "text", "") or "")
            mine = verdicts[at : at + len(refs)] if (refs and verdicts is not None) else None
            if refs:
                at += len(refs)
            if enforce_lo:
                if _lesson_marked_local_only(r):
                    continue
                # C10-A1: Fail closed on missing/deleted Session rows when
                # explicitly forced (e.g. cloud CLI profile share,
                # enforce_local_only=True) or on outside turns, while letting
                # ordinary in-app prompt assembly keep distilled lessons whose
                # evidence references synthetic or pruned session IDs.
                missing_run_is_local = bool(
                    enforce_local_only is True or getattr(turn, "outside", False)
                )
                lo_blocked = False
                for kind, ref in refs:
                    if kind == wall.PASSAGE_CHAT:
                        if kept_home is None or ref in kept_home:
                            lo_blocked = True
                            break
                    elif kind == wall.PASSAGE_RUN:
                        if run_local is None or run_local.get(ref, missing_run_is_local):
                            lo_blocked = True
                            break
                if lo_blocked:
                    continue
            ev_folders, ev_ok = _evidence_folders(r)
            if not ev_ok:
                continue
            if ev_folders and check_unsourced:
                if cmap is None or any(not wall.may_tell(turn, cmap, folder=fv) for fv in ev_folders):
                    continue
            if refs:
                if mine is not None and len(mine) == len(refs) and all(mine) and _text_allowed(text):
                    out.append(r)
            else:
                if str(getattr(r, "source", "") or "") in WALLED_SOURCES:
                    continue
                if _text_allowed(text):
                    out.append(r)
        return out
    except Exception:  # noqa: BLE001 — unsure: none of them is told
        log.debug("lessons could not be judged against the client wall; none are told", exc_info=True)
        return []


def chat_evidence(quote: str, thread_id: str, *, at: str = "") -> dict[str, Any] | None:
    """One evidence entry for a chat turn: the owner's words, when, "chat",
    and the link to the chat (the link the client wall reads the chat's folder
    from). None without a quote or a thread."""
    thread = str(thread_id or "").strip()
    if not thread:
        return None
    return _evidence(quote, at=at or utcnow().isoformat(), where="chat", link=f"{CHAT_LINK}{thread}")


__all__ = [
    "CLIENT_SCOPE_PREFIX",
    "MAX_OPEN",
    "PreferenceChanged",
    "PreferenceConflict",
    "add_lesson",
    "PreferenceInvalid",
    "SCAN_SOURCES",
    "SOURCE_CLIENT_PREFERENCE",
    "SOURCE_REFLECTED",
    "SOURCE_WENT_WRONG",
    "WALLED_SOURCES",
    "ask_again",
    "chat_evidence",
    "chat_occurrences",
    "clean_text",
    "decline",
    "edit",
    "evidence_of",
    "forget",
    "keep",
    "list_preferences",
    "mint",
    "mint_noticed",
    "named_notes",
    "note_ids_of",
    "pref_view",
    "propose_client_preference",
    "publish_suggested_noticed",
    "resolve_client_correction",
    "settle_condensed",
    "publish_declined",
    "publish_kept",
    "publish_scan",
    "scan_sources",
    "sources_available",
    "suggest_client_from_turn",
    "suggest_for_turn",
    "suggest_from_turn",
    "told_lessons",
]
