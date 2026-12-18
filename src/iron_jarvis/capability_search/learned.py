"""IT LEARNS FROM WHAT IT MISSED (intent-first release 6, the owner's choice 6
of 2026-12-04: keep "asked like this, that tool did the job" on this PC,
shown in Improvements, the user's to clear).

TWO THINGS ARE KEPT, both on this PC only (``learned_models``), both from the
user's OWN words (``misses.clean_words``: masked, at most 300 characters):

1. **Requests that went wrong** (:func:`keep_went_wrong`), from three places,
   ONE grouped suggestion per kind of miss (the same source, feature and
   reason: :func:`group_key`), with a count:

   * ``cant``: a plain chat reply ended saying it could not do the job though
     Iron Jarvis has a feature for it (release 3's check found one), and no
     call of what it brought then ran (the reply's own ledger:
     :func:`cant_misses`);
   * ``no_place``: a feature the understanding step named got no place in the
     reply (release 2's record), for a reason the user could change or that
     says the app fell short (:data:`NO_PLACE_MISSES`; a Never run the user
     set, a question that asked for nothing, Local only and low trust are not
     misses);
   * ``report``: the user pressed the bug icon under a reply (Copy as a fix
     request: ``daemon/routes/fix_request``). The same reply is one miss
     however often it is copied.

   Listed in the Improvements inbox (``inbox/collect.went_wrong_item``) like
   20-a's misses: paced the same way (:data:`misses.LIST_AT` or more in
   :data:`misses.LIST_DAYS` days) and capped the same way (the inbox's
   ``PER_KIND``, :data:`LIST_MAX`), each with the user's words and what would
   fix it (:func:`fix_words`). Two answers, each one press that saves the
   answer and nothing else: Keep as a note, Not needed (never listed again;
   a later miss of that kind joins it quietly).

2. **What worked** (:func:`keep_example`): when a reply's tool calls ALL ran
   (outcomes from the reply's ledger, never from the model's closing words)
   the user's words and the tools that did it are kept, at most
   :data:`EXAMPLES_MAX` (the oldest go). The understanding step is shown the
   closest :data:`EXAMPLES_SHOWN` (:func:`closest`, word overlap, no model)
   as examples. Listed in Improvements under their own heading, never counted
   as waiting; each can be forgotten, or all at once, there or from chat
   (``suggestion_answer``: the item's own route). Forgetting is recorded
   with a copy of what went (the route journals it, ``settings/page_records.
   journal_removal``), so Activity's Undo puts it back (:func:`restore`).

NEVER KEPT: anything from a Local only chat (nothing of it is written here at
all), a low-trust turn (the words may be an injected request), a reply handed
to an agent, a turn without the user's own words, text read from a file, a
page or a tool (only the user's own message is read). Nothing here is sent
anywhere and no model is called. The step still grants nothing: an example
only says what did a job before (``route.step_message``).

WHO SEES AN EXAMPLE'S WORDS (:func:`closest`): only a step whose call is
HELD to one named provider (``route.held_provider``: no failover), and only
examples whose words already went to that same provider; a model of it that
leaves this network never sees one marked as staying here. Never one from a
chat switched to Local only since (``egress.local_only_thread_ids``, fail
closed), and never one the client wall holds back from the turn in flight
(``workmap/clients/wall.tell_passages``, fail closed).

BLOCKING (SQLite): every caller is off the event loop. One write at a time
in this process (:data:`_LOCK`).
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import timedelta
from fractions import Fraction
from typing import Any, Iterable

from . import index as _index
from . import misses as _misses
from .learned_models import (
    DECLINED,
    NOTED,
    OPEN,
    SOURCE_CANT,
    SOURCE_NO_PLACE,
    SOURCE_REPORT,
    SOURCES,
    AskedExample,
    WentWrong,
    WentWrongGroup,
)

log = logging.getLogger(__name__)

#: Paced and capped exactly like 20-a's misses (the inbox's own bound).
LIST_AT = _misses.LIST_AT
LIST_DAYS = _misses.LIST_DAYS
LIST_MAX = _misses.LIST_MAX
KEEP_DAYS = _misses.KEEP_DAYS
ASKS_SHOWN = _misses.ASKS_SHOWN
#: Misses of one reply kept at most (a reply with many picks that got no place).
PER_REPLY = 3
#: A feature's plain words kept on a group, at most.
TITLE_CHARS = 120
#: Examples kept at most (the oldest go), shown to the step at most, and
#: listed on Improvements at most (the inbox's bound).
EXAMPLES_MAX = 200
EXAMPLES_SHOWN = 3
EXAMPLES_LISTED = LIST_MAX
#: Tools kept on one example.
TOOLS_KEPT = 6
#: An example is close enough to show when it shares this many search words
#: with the message AND this share of all their words.
CLOSE_WORDS = 2
CLOSE_SHARE = Fraction(1, 5)

#: Never "the tool that did it": the lookup itself, and the suggestion tools
#: (answering a suggestion is not the user's job).
NOT_THE_JOB = frozenset({"find_capability", "suggestion_list", "suggestion_answer", "change_results"})

#: Release 2's "no place" reasons that are a miss: the app fell short (a full
#: list, a lookup's places or lookups used up, the reply ended first, a
#: failed join) or nobody could be asked where the user asked. NOT a miss:
#: the user's own Never run, Local only, low trust, a message that asked for
#: nothing, a tool already there, a step this PC no longer needs, Auto tools
#: or Feature lookup the user turned off.
NO_PLACE_MISSES = frozenset({
    "budget", "places", "lookups_used", "not_reached", "cannot_ask", "ask_rule", "never", "shared",
    "failed", "no_lookup", "surface",
})
# Review 1: "unknown" (the step named a feature this PC does not have) is no
# miss: "Iron Jarvis has this" would be untrue for it.
#: Release 3's check states that are a miss: it brought a feature, or the job
#: lives on a page (the reply first said it could not).
CANT_MISSES = frozenset({"added", "page"})

_LOCK = threading.Lock()
_SAFE = re.compile(r"[^A-Za-z0-9_.:/\-]")


def _id(value: Any, cap: int = 120) -> str:
    return _SAFE.sub("", str(value or ""))[:cap]


def group_key(source: str, feature: Any, why: Any) -> str:
    """The same kind of miss: the same source, feature and reason."""
    return f"{source}|{_id(feature)}|{_id(why, 40)}"


# --------------------------------------------------------------------------- #
# what would fix it (plain words: no engine words on screen)
# --------------------------------------------------------------------------- #
_NO_PLACE_FIX = {
    "budget": "The model answering could take on only a few things at once, so this was left out. What would "
              "fix it: a larger model for this chat, or asking for one part at a time.",
    "places": "Other things took the few places a reply has. What would fix it: asking for this part on its own.",
    "lookups_used": "Other things took the few places a reply has. What would fix it: asking for this part on "
                    "its own.",
    "not_reached": "The reply finished before it could use this. What would fix it: asking again.",
    "cannot_ask": "This needs your yes, and nobody could be asked where it was asked. What would fix it: asking "
                  "for it on the chat page.",
    "ask_rule": "This is set to ask first, and nobody could be asked where it was asked. What would fix it: "
                "asking for it on the chat page.",
    "surface": "This place cannot use it. What would fix it: asking for it on the chat page.",
}
_NO_PLACE_DEFAULT = ("Iron Jarvis has this, but the reply could not use it. What would fix it: asking for it in "
                     "other words, or on the chat page.")
CANT_FIX = ("The reply said it couldn't, though Iron Jarvis can do this. What would fix it: nothing for you to do. "
            "Iron Jarvis now checks before it says it can't, and this shows how often it still happens.")
CANT_PAGE_FIX = ("The reply said it couldn't; this is done on a page of Iron Jarvis. What would fix it: opening "
                 "that page, which the reply now offers.")
REPORT_FIX = ("You flagged a reply as wrong with the bug icon. What would fix it: pasting the copied report to "
              "whoever fixes Iron Jarvis.")


def fix_words(source: str, why: str) -> str:
    """What went wrong and what would fix it, in plain words."""
    if source == SOURCE_REPORT:
        return REPORT_FIX
    if source == SOURCE_CANT:
        return CANT_PAGE_FIX if why == "page" else CANT_FIX
    return _NO_PLACE_FIX.get(why, _NO_PLACE_DEFAULT)


# --------------------------------------------------------------------------- #
# keeping a miss
# --------------------------------------------------------------------------- #
def keep_went_wrong(engine: Any, *, source: str, feature: Any = "", why: Any = "", title: Any = "",
                    words: Any, reply_key: str = "", now: Any = None) -> str:
    """Keep ONE miss and group it with the misses of its kind; returns the
    group's id ("" when nothing was kept: no words, or this reply was
    already kept for this kind). BLOCKING; RAISES when the write fails."""
    from sqlmodel import select

    from ..core.db import session_scope

    if source not in SOURCES:
        raise ValueError(f"not a source of a miss: {source!r}")
    kept_words = _misses.clean_words(words)
    if not kept_words:
        return ""
    at = _misses._now(now)
    key = group_key(source, feature, why)
    reply = str(reply_key or "")[:240]
    with _LOCK:
        with session_scope(engine) as db:
            group = db.exec(select(WentWrongGroup).where(WentWrongGroup.key == key).limit(1)).first()
            if reply and group is not None:
                again = db.exec(select(WentWrong.id).where(WentWrong.group_id == group.id,
                                                           WentWrong.reply_key == reply).limit(1)).first()
                if again is not None:
                    return ""
            if group is None:
                group = WentWrongGroup(key=key, source=source, feature=_id(feature), why=_id(why, 40),
                                       first_at=at, last_at=at, count=0)
                db.add(group)
                db.flush()
            db.add(WentWrong(group_id=group.id, source=source, feature=_id(feature), why=_id(why, 40),
                             words=kept_words, reply_key=reply, created_at=at))
            group.count = int(group.count or 0) + 1
            group.last_at = max(_misses.naive(group.last_at) or at, at)
            plain = " ".join(str(title or "").split())[:TITLE_CHARS]
            if plain:
                group.title = plain
            gid = group.id
            db.commit()
    try:
        prune(engine, now=at)
    except Exception:  # noqa: BLE001 — a prune is retried on the next keep
        log.debug("old misses could not be removed", exc_info=True)
    return gid


def prune(engine: Any, *, now: Any = None) -> int:
    """Remove misses older than :data:`KEEP_DAYS` (their groups and counts
    stay). BLOCKING; RAISES."""
    from sqlalchemy import delete

    from ..core.db import session_scope

    cutoff = _misses._now(now) - timedelta(days=KEEP_DAYS)
    with session_scope(engine) as db:
        got = db.exec(delete(WentWrong).where(WentWrong.created_at < cutoff))  # type: ignore[call-overload]
        db.commit()
        return int(getattr(got, "rowcount", 0) or 0)


def no_place_misses(record: Any) -> list[tuple[str, str, str]]:
    """``[(source, feature id, why)]`` for the picks of release 2's record
    that got no place for a reason that is a miss (:data:`NO_PLACE_MISSES`),
    at most :data:`PER_REPLY`. Pure; never raises."""
    out: list[tuple[str, str, str]] = []
    try:
        if not isinstance(record, dict) or record.get("state") != "answered":
            return []
        for pick in record.get("picks") or ():
            if not isinstance(pick, dict) or pick.get("got") != "none":
                continue
            why = str(pick.get("why") or "")
            if why in NO_PLACE_MISSES and pick.get("id"):
                out.append((SOURCE_NO_PLACE, str(pick["id"]), why))
            if len(out) >= PER_REPLY:
                break
    except Exception:  # noqa: BLE001
        return out
    return out


def cant_misses(record: Any, ran: Iterable[str]) -> list[tuple[str, str, str]]:
    """``[(source, feature id, why)]`` when release 3's check fired for the
    reply (:data:`CANT_MISSES`) and none of what it brought then RAN (*ran*:
    the reply's own ledger of calls that ran). Pure; never raises."""
    try:
        cant = record.get("cant") if isinstance(record, dict) else None
        if not isinstance(cant, dict):
            return []
        state = str(cant.get("state") or "")
        if state not in CANT_MISSES:
            return []
        done = {str(n) for n in ran or ()}
        picks = [p for p in cant.get("picks") or () if isinstance(p, dict) and p.get("id")]
        if any(str(p.get("tool") or p.get("id")) in done for p in picks):
            return []  # the second try did it
        feature = str(cant.get("page") or "") if state == "page" else ""
        if not feature and picks:
            feature = str(picks[0]["id"])
        if not feature:
            return []
        return [(SOURCE_CANT, feature, state)]
    except Exception:  # noqa: BLE001
        return []


def feature_title(platform: Any, feature: Any) -> str:
    """The feature's own plain words from Iron Jarvis's list ("" when it is
    not on it). BLOCKING (the list may be built). Never raises."""
    try:
        from .route import catalog

        _text, by_id = catalog(platform)
        entry = by_id.get(str(feature or ""))
        return " ".join(str(getattr(entry, "title", "") or "").split())[:TITLE_CHARS] if entry else ""
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------- #
# keeping what worked
# --------------------------------------------------------------------------- #
def tools_that_did_it(ran: Iterable[str], failed: Iterable[str] = (), refused: Iterable[Any] = ()) -> list[str]:
    """The tools that did the reply's job, from its ledger: every call that
    ran (*ran*), when NO call failed (*failed*) or was refused (*refused*);
    ``[]`` otherwise. The lookup and the suggestion tools are never the job.
    Pure."""
    if any(True for _ in failed or ()) or any(True for _ in refused or ()):
        return []
    out: list[str] = []
    for name in ran or ():
        n = _id(name, 80)
        if n and n not in NOT_THE_JOB and n not in out:
            out.append(n)
    return out[:TOOLS_KEPT]


def _folder(folder: Any) -> "str | None":
    """The turn's folder as the client wall reads it (``keys.home_folder``);
    "" for none, None for not known."""
    if folder is None:
        return None
    from ..workmap import keys

    raw = str(folder).strip()
    return keys.home_folder(raw)[:1000] if raw else ""


def keep_example(engine: Any, *, words: Any, tools: Iterable[str], provider: Any = "",
                 stays_here: bool = False, thread_id: Any = "", folder: Any = None, now: Any = None) -> str:
    """Keep ONE example: the user's own *words* and the *tools* that did the
    job, with the turn's *folder* (:func:`_folder`) and chat. The same words
    and tools again refresh the one kept. At most
    :data:`EXAMPLES_MAX` are kept (the oldest go). Returns its id ("" when
    nothing was kept). BLOCKING; RAISES when the write fails."""
    from sqlalchemy import delete, func, text
    from sqlmodel import select

    from ..core.db import session_scope

    names = [_id(t, 80) for t in tools or () if _id(t, 80)][:TOOLS_KEPT]
    kept_words = _misses.clean_words(words)
    if not names or not kept_words or not _index.has_search_words(kept_words):
        return ""
    at = _misses._now(now)
    tools_json = json.dumps(names, separators=(",", ":"))
    with _LOCK:
        with session_scope(engine) as db:
            same = db.exec(select(AskedExample).where(AskedExample.words == kept_words,
                                                      AskedExample.tools_json == tools_json).limit(1)).first()
            if same is not None:
                same.created_at = at
                same.provider = _id(provider, 80)
                same.stays_here = bool(stays_here)
                same.thread_id = str(thread_id or "")[:200]
                same.folder = _folder(folder)
                eid = same.id
            else:
                row = AskedExample(words=kept_words, tools_json=tools_json, provider=_id(provider, 80),
                                   stays_here=bool(stays_here), thread_id=str(thread_id or "")[:200],
                                   folder=_folder(folder), created_at=at)
                db.add(row)
                db.flush()
                eid = row.id
            db.commit()
            total = int(db.exec(select(func.count()).select_from(AskedExample)).one() or 0)
            if total > EXAMPLES_MAX:
                old = [r for r in db.exec(select(AskedExample.id).order_by(
                    AskedExample.created_at, text("rowid")).limit(total - EXAMPLES_MAX))]
                db.exec(delete(AskedExample).where(AskedExample.id.in_(old)))  # type: ignore[attr-defined, call-overload]
                db.commit()
    return eid


def _tools_of(raw: Any) -> list[str]:
    try:
        got = json.loads(str(raw or "[]"))
    except (TypeError, ValueError):
        return []
    return [_id(t, 80) for t in got if _id(t, 80)] if isinstance(got, list) else []


def _told(engine: Any, rows: list[Any]) -> list[Any]:
    """The *rows* the turn in flight may be shown: never one kept from a chat
    switched to Local only since (``egress.local_only_thread_ids``), and only
    what the client wall lets this turn be told (the turn's own wall,
    ``wall.current()``): a row's chat through ``wall.tell_passages`` AND its
    kept folder through ``wall.may_tell``. A row with neither a folder nor
    a chat is never shown (review 2), and any read failing = none (fail
    closed). BLOCKING."""
    if not rows:
        return []
    from ..providers.egress import local_only_thread_ids
    from ..workmap.clients import wall

    local = local_only_thread_ids(engine)
    if local is None:
        return []
    rows = [r for r in rows if not str(r.thread_id or "") or str(r.thread_id) not in local]
    if not rows:
        return []
    from ..workmap.clients import store

    turn = wall.current()
    if not getattr(turn, "ok", False):
        return []
    cmap = store.load_wall_map(engine)
    if not isinstance(cmap, store.ClientMap):
        return []
    chats = [r for r in rows if str(r.thread_id or "")]
    verdicts = wall.tell_passages(engine, turn, [(wall.PASSAGE_CHAT, str(r.thread_id), "", str(r.words or ""))
                                                 for r in chats]) if chats else []
    if verdicts is None:
        return []
    chat_ok = {id(r) for r, ok in zip(chats, verdicts) if ok}
    out = []
    for r in rows:
        folder = getattr(r, "folder", None)
        has_chat = bool(str(r.thread_id or ""))
        if not has_chat and folder is None:
            continue  # nothing the wall can judge it by
        if has_chat and id(r) not in chat_ok:
            continue
        if folder is not None and not wall.may_tell(turn, cmap, folder=folder, snippet=str(r.words or "")):
            continue
        out.append(r)
    return out


def closest(engine: Any, message: Any, *, provider: Any = "", stays_here: bool = False,
            limit: int = EXAMPLES_SHOWN) -> list[tuple[str, list[str]]]:
    """The kept examples closest to *message*: ``[(words, tools)]``, at most
    *limit* (never more than :data:`EXAMPLES_SHOWN`), closest first. Only
    examples kept from that same *provider* (none without one); a model that
    leaves this network (not *stays_here*) never sees one marked as staying
    here. Then :func:`_told`: chats switched to Local only since and what
    the client wall holds back are left out. BLOCKING; never raises (no
    examples on any fault)."""
    try:
        from sqlalchemy import text
        from sqlmodel import select

        from ..core.db import session_scope

        mine = set(_index.tokens(message))
        if not mine:
            return []
        with session_scope(engine) as db:
            rows = list(db.exec(select(AskedExample).order_by(AskedExample.created_at.desc(), text("rowid DESC"))
                                .limit(EXAMPLES_MAX)))
        asked = _id(provider, 80)
        if not asked:
            return []
        scored: list[tuple[Fraction, int, Any, list[str]]] = []
        for n, row in enumerate(rows):
            if row.provider != asked or (not stays_here and row.stays_here):
                continue
            theirs = set(_index.tokens(row.words))
            shared = mine & theirs
            share = Fraction(len(shared), len(mine | theirs)) if theirs else Fraction(0)
            if len(shared) < CLOSE_WORDS or share < CLOSE_SHARE:
                continue
            tools = _tools_of(row.tools_json)
            if tools:
                scored.append((share, -n, row, tools))
        scored.sort(key=lambda s: (s[0], s[1]), reverse=True)
        cap = max(0, min(int(limit), EXAMPLES_SHOWN))
        if not cap or not scored:
            return []
        told = {id(r) for r in _told(engine, [r for _s, _n, r, _t in scored])}
        return [(r.words, t) for _s, _n, r, t in scored if id(r) in told][:cap]
    except Exception:  # noqa: BLE001 — the step runs without examples
        log.debug("kept examples could not be read", exc_info=True)
        return []


# --------------------------------------------------------------------------- #
# reading and answering (Improvements)
# --------------------------------------------------------------------------- #
def waiting(engine: Any, *, now: Any = None) -> tuple[list[dict[str, Any]], int]:
    """The groups to list (open, :data:`LIST_AT` or more misses in the last
    :data:`LIST_DAYS` days), newest first, at most :data:`LIST_MAX`, each with
    its kept asks; and how many there are in all. BLOCKING; RAISES when the
    tables cannot be read."""
    from sqlalchemy import func, text
    from sqlmodel import select

    from ..core.db import session_scope

    at = _misses._now(now)
    recent = at - timedelta(days=LIST_DAYS)
    kept = at - timedelta(days=KEEP_DAYS)
    with session_scope(engine) as db:
        often = (
            select(WentWrong.group_id).where(WentWrong.created_at >= recent)
            .group_by(WentWrong.group_id).having(func.count() >= LIST_AT)
        )
        listed = (WentWrongGroup.status == OPEN, WentWrongGroup.id.in_(often))  # type: ignore[attr-defined]
        total = int(db.exec(select(func.count()).select_from(WentWrongGroup).where(*listed)).one() or 0)
        shown = list(db.exec(select(WentWrongGroup).where(*listed)
                             .order_by(WentWrongGroup.last_at.desc(), text("rowid DESC")).limit(LIST_MAX)))
        asks: dict[str, list[WentWrong]] = {}
        if shown:
            for row in db.exec(select(WentWrong).where(
                    WentWrong.group_id.in_([g.id for g in shown]),  # type: ignore[attr-defined]
                    WentWrong.created_at >= kept).order_by(WentWrong.created_at, text("rowid"))):
                asks.setdefault(row.group_id, []).append(row)
    out = []
    for g in shown:
        mine = asks.get(g.id, [])
        out.append({
            "id": g.id, "source": g.source, "feature": g.feature, "why": g.why, "title": g.title,
            "count": int(g.count or 0), "first_at": _misses.naive(g.first_at), "last_at": _misses.naive(g.last_at),
            "asks": [{"at": _misses.naive(m.created_at), "words": m.words} for m in mine],
            "fix": fix_words(g.source, g.why),
        })
    return out, total


def examples(engine: Any) -> tuple[list[dict[str, Any]], int]:
    """The kept examples, newest first, at most :data:`EXAMPLES_LISTED`, and
    how many are kept. BLOCKING; RAISES when the table cannot be read."""
    from sqlalchemy import func, text
    from sqlmodel import select

    from ..core.db import session_scope

    with session_scope(engine) as db:
        total = int(db.exec(select(func.count()).select_from(AskedExample)).one() or 0)
        rows = list(db.exec(select(AskedExample).order_by(AskedExample.created_at.desc(), text("rowid DESC"))
                            .limit(EXAMPLES_LISTED)))
    return [{"id": r.id, "words": r.words, "tools": _tools_of(r.tools_json),
             "at": _misses.naive(r.created_at)} for r in rows], total


class NotFound(LookupError):
    """No such group or example."""


class AlreadyAnswered(ValueError):
    """The group was answered already."""


def answer(engine: Any, group_id: str, status: str, *, now: Any = None) -> dict[str, Any]:
    """Save the user's answer to a waiting group (:data:`NOTED` or
    :data:`DECLINED`). BLOCKING; raises :class:`NotFound` /
    :class:`AlreadyAnswered`."""
    from ..core.db import session_scope

    if status not in (NOTED, DECLINED):
        raise ValueError(f"not an answer: {status!r}")
    with _LOCK:
        with session_scope(engine) as db:
            group = db.get(WentWrongGroup, str(group_id or ""))
            if group is None:
                raise NotFound(group_id)
            if group.status != OPEN:
                raise AlreadyAnswered(group_id)
            group.status = status
            group.decided_at = _misses._now(now)
            db.commit()
            return {"id": group.id, "status": status}


#: The journal's record kind for forgotten examples (``settings/records.
#: restore`` sends its Undo to :func:`restore`).
RECORD = "asked_example"


def _copy(row: Any) -> dict[str, Any]:
    at = getattr(row, "created_at", None)
    return {"id": str(row.id), "words": str(row.words or ""), "tools_json": str(row.tools_json or "[]"),
            "provider": str(row.provider or ""), "stays_here": bool(row.stays_here),
            "thread_id": str(row.thread_id or ""), "folder": getattr(row, "folder", None),
            "created_at": at.isoformat() if at is not None else ""}


def forget(engine: Any, example_id: str) -> list[dict[str, Any]]:
    """Delete ONE kept example; returns a copy of it for the journal (the
    route records it, so Activity's Undo can put it back: :func:`restore`).
    BLOCKING; raises :class:`NotFound`."""
    from ..core.db import session_scope

    with _LOCK:
        with session_scope(engine) as db:
            row = db.get(AskedExample, str(example_id or ""))
            if row is None:
                raise NotFound(example_id)
            gone = [_copy(row)]
            db.delete(row)
            db.commit()
    return gone


def forget_all(engine: Any) -> list[dict[str, Any]]:
    """Delete EVERY kept example; returns a copy of each for the journal (ONE
    entry, so one Undo puts them all back). BLOCKING."""
    from sqlalchemy import delete
    from sqlmodel import select

    from ..core.db import session_scope

    with _LOCK:
        with session_scope(engine) as db:
            gone = [_copy(r) for r in db.exec(select(AskedExample))]
            if gone:
                db.exec(delete(AskedExample).where(  # type: ignore[call-overload]
                    AskedExample.id.in_([g["id"] for g in gone])))  # type: ignore[attr-defined]
                db.commit()
            return gone


def restore(engine: Any, prior: Any) -> int:
    """Activity's Undo of a Forget: put back the examples in *prior* (the
    copies :func:`forget` / :func:`forget_all` returned) that are not kept
    again since (the same id, or the same words and tools: kept again by a
    later reply). At most :data:`EXAMPLES_MAX` stay (the oldest go). Returns
    how many came back. BLOCKING; RAISES ``ValueError`` for no copy."""
    from datetime import datetime

    from sqlalchemy import delete, func, text
    from sqlmodel import select

    from ..core.db import session_scope

    copies = [c for c in (prior if isinstance(prior, list) else []) if isinstance(c, dict) and c.get("id")]
    if not copies:
        raise ValueError("nothing was kept to put back")
    back = 0
    with _LOCK:
        with session_scope(engine) as db:
            for c in copies:
                if db.get(AskedExample, str(c["id"])) is not None:
                    continue
                again = db.exec(select(AskedExample.id).where(
                    AskedExample.words == str(c.get("words") or ""),
                    AskedExample.tools_json == str(c.get("tools_json") or "[]")).limit(1)).first()
                if again is not None:
                    continue
                try:
                    at = _misses._now(datetime.fromisoformat(str(c.get("created_at") or "")))
                except ValueError:
                    at = _misses._now(None)
                db.add(AskedExample(id=str(c["id"]), words=str(c.get("words") or ""),
                                    tools_json=str(c.get("tools_json") or "[]"),
                                    provider=str(c.get("provider") or ""), stays_here=bool(c.get("stays_here")),
                                    thread_id=str(c.get("thread_id") or ""),
                                    folder=c.get("folder") if isinstance(c.get("folder"), str) else None,
                                    created_at=at))
                back += 1
            db.commit()
            total = int(db.exec(select(func.count()).select_from(AskedExample)).one() or 0)
            if total > EXAMPLES_MAX:
                old = [r for r in db.exec(select(AskedExample.id).order_by(
                    AskedExample.created_at, text("rowid")).limit(total - EXAMPLES_MAX))]
                db.exec(delete(AskedExample).where(AskedExample.id.in_(old)))  # type: ignore[attr-defined, call-overload]
                db.commit()
    return back


__all__ = [
    "CANT_FIX", "CLOSE_SHARE", "CLOSE_WORDS", "EXAMPLES_MAX", "EXAMPLES_SHOWN", "LIST_AT", "LIST_MAX",
    "NO_PLACE_MISSES", "NotFound", "AlreadyAnswered", "REPORT_FIX", "answer", "cant_misses", "closest",
    "examples", "feature_title", "fix_words", "forget", "forget_all", "group_key", "keep_example",
    "keep_went_wrong", "no_place_misses", "prune", "RECORD", "restore", "tools_that_did_it", "waiting",
]
