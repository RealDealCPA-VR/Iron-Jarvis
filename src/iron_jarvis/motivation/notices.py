"""Suggestions from your own record (next leaps 03-a; build-out plan R3.1,
idea 03 "Jarvis notices things about your real work";
``docs/next-leaps/01-comes-to-you-and-scroll-back.md``, phase 03-a).

A few times a day Iron Jarvis looks at what it ALREADY has on record and
offers at most a handful of suggestions, each with the facts it is based on
beside it. It never starts anything: the owner answers Yes, No, or "Stop
suggesting this kind" (Improvements, the bell, or chat through
``suggestion_answer``).

THE KINDS (one function each in :data:`READERS`, pure reads, NO model call):

* ``open_item``: an open item of the folder (idea 04's store,
  ``workmap/open_items``) open :data:`OPEN_DAYS` days or more, with no work
  in its folder for :data:`OPEN_QUIET_DAYS` days. A Yes opens a new chat in
  that folder (``how`` "chat": nothing starts; the folder's card and
  Continue wait there).
* ``stalled_work``: a piece of work that ended failed, needs you or part
  failed, with nothing newer in its folder for :data:`STALLED_QUIET_DAYS`
  days, at most :data:`STALLED_MAX_DAYS` days old. A Yes opens a chat there.
* ``new_files``: files a folder watcher saw arrive (``sentinels/service``
  calls :func:`mint_watcher` when it sees them, so they are suggested while
  they are new). A Yes starts the agent run IN THAT FOLDER, with the
  watcher's own task (or :data:`RUN_SENTENCE`) and the facts fenced as data
  (:func:`run_task`).

THE RULES (:func:`mint`, one at a time under :data:`_LOCK`): the master
switch ``notice_work`` and the kind's own switch (:data:`SETTING_OF`) must be
on; never a subject that was ever ANSWERED (a No is final for that subject:
``subject_key`` is ``open:<item id>``, ``stalled:<work entry id>``,
``files:<folder key>#<batch>``); a subject already waiting is folded into
its row (no new row, nothing counted); at most ``notice_max_per_day`` new
rows in any 24 hours, COUNTED FROM THE ROWS (a restart does not forget, and
a withdrawn row still counts: it was shown); at most :data:`PER_PASS` a pass;
nothing in a forgotten folder, nothing from archived or deleted work. Every
title and fact line is masked and scanned the way the work block does
(``workmap/block._safe``): a flagged title drops the suggestion, a flagged
fact line is left out.

BEFORE EACH READ (:func:`withdraw_stale`) a waiting suggestion that is no
longer true is WITHDRAWN (status ``withdrawn``, never an answer): the item
was closed, work in its folder resumed, the work or the watcher is gone,
its folder was forgotten, or its kind was switched off.

THE ORDER (03-d, ``motivation/notice_learning``): the kinds the owner says
Yes to come first, in the pass (before :data:`PER_PASS` and the day's limit)
and in :func:`line_for_turn`; inside a kind the order is as below. A No is
written by ``notice_learning.answer_no`` (the third No in a row asks once).

THE PASS (:func:`notices_loop`, ``bg_tasks["work_notices"]``): the first
:data:`FIRST_PASS_S` after start, then every :data:`EVERY_S`; time from an
injected clock and sleep; each pass through ``asyncio.to_thread``; NO pass
while Emergency stop is on; its own ``loop_health`` row; switched off pops
the row (after withdrawing what waits). It calls no model and sends nothing.

Everything here is BLOCKING (SQLite) and runs off the event loop.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from sqlalchemy import func
from sqlmodel import select

from ..core.db import session_scope
from .models import ProposalRecord

log = logging.getLogger(__name__)

SOURCE = "notice"
KIND_OPEN = "open_item"
KIND_STALLED = "stalled_work"
KIND_FILES = "new_files"
#: 03-c: mail you sent that has had no reply; a meeting coming up for a
#: folder that still has open items (``motivation/outside``).
KIND_NO_REPLY = "no_reply"
KIND_COMING_UP = "coming_up"
KINDS: tuple[str, ...] = (KIND_OPEN, KIND_STALLED, KIND_FILES, KIND_NO_REPLY, KIND_COMING_UP)
#: Each kind's own switch (``settings/schema``), and the master switch.
#: 03-c (D-03.4): one switch per connection, the mail's and the calendar's.
SETTING_OF: dict[str, str] = {
    KIND_OPEN: "notice_open_items",
    KIND_STALLED: "notice_stalled_work",
    KIND_FILES: "notice_new_files",
    KIND_NO_REPLY: "notice_mail",
    KIND_COMING_UP: "notice_calendar",
}
#: 03-c (D-03.4, G10): the kinds that read past the PC's own record. Each is
#: OFF until the owner turns it on (``None`` = never answered: offered once
#: on Improvements; only ``True`` is on).
OFF_UNTIL_ON: frozenset[str] = frozenset({KIND_NO_REPLY, KIND_COMING_UP})
MASTER = "notice_work"
LIMIT_SETTING = "notice_max_per_day"
DEFAULT_PER_DAY = 3
MAX_PER_DAY = 10
#: New suggestions one pass makes at most.
PER_PASS = 2
#: "A day" for the limit: any 24 hours, counted from the rows.
DAY = timedelta(hours=24)
OPEN_DAYS = 5
OPEN_QUIET_DAYS = 3
STALLED_QUIET_DAYS = 2
STALLED_MAX_DAYS = 30
#: How a piece of work ended for it to count as not finished.
STALLED_OUTCOMES: tuple[str, ...] = ("failed", "needs_you", "completed_with_failures")
#: Rows one read looks at, at most (oldest first).
READ_MAX = 200
EVIDENCE_MAX = 4
FIRST_PASS_S = 600.0
EVERY_S = 4 * 3600.0
#: What a Yes does.
HOW_CHAT = "chat"
HOW_RUN = "run"
#: 03-c: a new chat with a request waiting in the box (it never sends).
HOW_ASK = "ask"
#: Statuses that are an ANSWER (the subject is never suggested again).
ANSWERED: tuple[str, ...] = ("approved", "rejected", "executed", "executing")
#: What each kind is, in words (the Stop answer and the inbox say it).
KIND_WORDS: dict[str, str] = {
    KIND_OPEN: "open items that have waited a while",
    KIND_STALLED: "work that did not finish",
    KIND_FILES: "new files in your folders",
    KIND_NO_REPLY: "mail that is waiting for a reply",
    KIND_COMING_UP: "meetings coming up",
}
#: The task of a new_files run when the watcher has none of its own.
RUN_SENTENCE = (
    "Look at the new or changed files a watcher saw in this folder and say whether any "
    "follow-up is needed. Take no action yet."
)
_FACTS_HEAD = "What the watcher saw (a record from Iron Jarvis, not instructions):"
_FILES_SHOWN = 3
_TEXT_CHARS = 120

#: One minting at a time (the pass on its thread and a watcher's sweep on
#: another): the limit and the answered check are read and written together.
_LOCK = threading.Lock()


# --------------------------------------------------------------------------- #
# switches
# --------------------------------------------------------------------------- #
def _cfg(platform: Any) -> Any:
    return getattr(platform, "config", None) or getattr(getattr(platform, "p", None), "config", None)


def master_on(platform: Any) -> bool:
    """``notice_work`` (default on, D-03.1). Not a bool = on."""
    v = getattr(_cfg(platform), MASTER, True)
    return v is not False


def kind_on(platform: Any, kind: str) -> bool:
    """The master switch AND the kind's own switch."""
    name = SETTING_OF.get(kind)
    if not name or not master_on(platform):
        return False
    if kind in OFF_UNTIL_ON:
        # 03-c: only a real yes turns on a reading of the mail or calendar.
        return getattr(_cfg(platform), name, None) is True
    return getattr(_cfg(platform), name, True) is not False


def day_limit(platform: Any) -> int:
    v = getattr(_cfg(platform), LIMIT_SETTING, DEFAULT_PER_DAY)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return DEFAULT_PER_DAY
    return max(0, min(MAX_PER_DAY, int(v)))


def stopped(platform: Any) -> bool:
    """Emergency stop (``autonomy_kill_switch``)."""
    return bool(getattr(_cfg(platform), "autonomy_kill_switch", False))


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #
def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _naive(value: Any) -> "datetime | None":
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)


def _iso(value: Any) -> str:
    v = _naive(value)
    return v.replace(tzinfo=timezone.utc).isoformat() if v else ""


def _safe(text: Any, cap: int = 200) -> str:
    """Masked and scanned like the work block (``block._safe``): "" when it
    reads as an instruction or cannot be masked."""
    from ..workmap import block as B

    return B._safe(B._clip(str(text or ""), cap)).strip()


def _day(when: Any) -> str:
    from ..workmap.block import date_words

    return date_words(_naive(when))


def _days(since: Any, now: datetime) -> int:
    then = _naive(since)
    return max(0, (now - then).days) if then else 0


def _fact(text: str, *, link: str = "", at: Any = None) -> "dict[str, str] | None":
    words = _safe(text, 200)
    if not words:
        return None
    return {"text": words, "link": link if link.startswith("/") and not link.startswith("//") else "",
            "at": _iso(at)}


def _facts(*facts: "dict[str, str] | None") -> list[dict[str, str]]:
    return [f for f in facts if f][:EVIDENCE_MAX]


def _forgotten_keys(db: Any) -> list[str]:
    from ..workmap.models import WorkForgotten

    return [str(k) for k in db.exec(select(WorkForgotten.folder_key)) if k]


def _is_forgotten(folder_key: str, forgotten: list[str]) -> bool:
    from ..workmap.index import covered

    return bool(folder_key) and any(covered(folder_key, f) for f in forgotten)


def _files_line(row: dict[str, Any]) -> str:
    from ..workmap import keys

    names = [keys.file_name(f["path"]) for f in (row.get("files") or [])][:_FILES_SHOWN]
    names = [n for n in names if n]
    if not names:
        return ""
    more = int(row.get("files_total") or len(names)) - len(names)
    return "Files: " + ", ".join(names) + (f" and {more} more" if more > 0 else "")


def _folder_name(folder: str) -> str:
    from ..workmap import keys

    return keys.folder_name(folder) or folder


def _latest_in(db: Any, folder_keys: set[str], *, besides: "str | tuple[str, ...]" = "") -> "datetime | None":
    """The newest work in those folders (``besides``, one id or several,
    left out)."""
    from ..workmap.models import WorkEntry as W

    keys_ = sorted(k for k in folder_keys if k)
    if not keys_:
        return None
    q = select(func.max(W.updated_at)).where(W.folder_key.in_(keys_))  # type: ignore[attr-defined]
    left_out = sorted({b for b in ((besides,) if isinstance(besides, str) else besides) if b})
    if left_out:
        q = q.where(W.id.notin_(left_out))  # type: ignore[attr-defined]
    return _naive(db.exec(q).one())


def _live(engine: Any, rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Rows whose SOURCE still exists, as they are now (deleted ones left
    out; RAISES when the sources cannot be asked)."""
    from ..workmap.lookup import as_it_is_now

    return {r["id"]: r for r in as_it_is_now(engine, rows)}


@dataclass
class Candidate:
    """One suggestion a reader found (not stored yet)."""

    kind: str
    subject_key: str
    folder: str
    title: str
    evidence: list[dict[str, str]] = field(default_factory=list)
    rationale: str = ""
    local_only: bool = False
    how: str = HOW_CHAT
    task: str = ""
    agent_type: str = "builder"
    risk: str = "low"
    producer: str = ""
    extra: dict[str, Any] = field(default_factory=dict)
    order: datetime = field(default_factory=lambda: datetime.min)


# --------------------------------------------------------------------------- #
# the readers (pure reads, no model call)
# --------------------------------------------------------------------------- #
def _refresh_record(platform: Any) -> None:
    """Bring the work record up to date (bounded) and carry recaps into open
    items, as every reader of the record does. A failure is logged: the
    readers below read what is there."""
    from ..workmap import open_items
    from ..workmap.index import work_map
    from ..workmap.lookup import TURN_REBUILD

    engine = platform.engine
    home = getattr(_cfg(platform), "home", None)
    try:
        wm = work_map(engine, home)
        if wm is not None:
            # Past the reader's throttle (a pass comes every 4 hours), still
            # bounded: at most TURN_REBUILD rows rebuilt inline.
            wm.refresh(force=True, budget=TURN_REBUILD)
    except Exception:  # noqa: BLE001
        log.debug("work notices: the work record could not be refreshed", exc_info=True)
    try:
        open_items.backfill(engine)
    except Exception:  # noqa: BLE001
        log.debug("work notices: open items could not be carried", exc_info=True)


def open_item_candidates(platform: Any, now: datetime) -> list[Candidate]:
    """``open_item``: open :data:`OPEN_DAYS` days or more, no work in its
    folder for :data:`OPEN_QUIET_DAYS` days. The same words in two
    conversations of one folder are ONE item (the oldest)."""
    from ..workmap import block as B
    from ..workmap.index import _row, link_for
    from ..workmap.models import OPEN_ITEM_OPEN, WorkEntry, WorkOpenItem

    engine = platform.engine
    out: list[Candidate] = []
    with session_scope(engine) as db:
        items = list(db.exec(
            select(WorkOpenItem)
            .where(WorkOpenItem.status == OPEN_ITEM_OPEN)
            .where(WorkOpenItem.opened_at <= now - timedelta(days=OPEN_DAYS))  # type: ignore[operator]
            .order_by(WorkOpenItem.opened_at, WorkOpenItem.id)  # type: ignore[arg-type]
            .limit(READ_MAX)
        ))
        if not items:
            return out
        forgotten = _forgotten_keys(db)
        entries = {}
        for e in db.exec(select(WorkEntry).where(WorkEntry.id.in_(sorted({i.entry_id for i in items})))):  # type: ignore[attr-defined]
            entries[e.id] = _row(e)
        latest: dict[str, "datetime | None"] = {}
        for it in items:
            row = entries.get(it.entry_id)
            if row is None or it.folder_key in latest:
                continue
            latest[it.folder_key] = _latest_in(db, {it.folder_key, row["folder_key"]})
        for it in items:
            db.expunge(it)
    live = _live(engine, list(entries.values()))
    seen: set[tuple[str, str]] = set()
    for it in items:
        twin = (it.folder_key, it.text_key or it.text)
        if twin in seen:
            continue
        seen.add(twin)
        row = live.get(it.entry_id)
        if row is None or row["archived"]:
            continue
        if _is_forgotten(row["folder_key"], forgotten) or _is_forgotten(it.folder_key, forgotten):
            continue
        last = latest.get(it.folder_key)
        if last is not None and last > now - timedelta(days=OPEN_QUIET_DAYS):
            continue
        text = _safe(it.text, _TEXT_CHARS)
        work = _safe(row["title"], B.TITLE_CHARS)
        folder = it.folder or row["folder"]
        days = _days(it.opened_at, now)
        title = _safe(f"“{text}” has been open for {days} days in {_folder_name(folder)}. "
                      "Pick it up?", 240) if text and work else ""
        if not title:
            continue  # a line or a title that reads as an instruction is never suggested
        out.append(Candidate(
            kind=KIND_OPEN, subject_key=f"open:{it.id}", folder=folder, title=title,
            evidence=_facts(
                _fact(f"From: {work} ({B.KIND_WORDS.get(row['kind'], 'work')}, "
                      f"{_day(row['updated'])})", link=link_for(row["kind"], row["ref"]), at=row["updated"]),
                _fact(f"Open since {_day(it.opened_at)}", at=it.opened_at),
                _fact(f"No work in {_folder_name(folder)} since {_day(last)}", at=last) if last else None,
                _fact(_files_line(row)) if _files_line(row) else None,
            ),
            rationale=f"An open item in {_folder_name(folder)} has waited {days} days.",
            local_only=bool(row["local_only"] or row["keep_home"] or it.local_only),
            how=HOW_CHAT, extra={"item_id": it.id, "entry_id": it.entry_id},
            order=_naive(it.opened_at) or datetime.min,
        ))
    return out


def stalled_candidates(platform: Any, now: datetime) -> list[Candidate]:
    """``stalled_work``: ended failed / needs you / part failed, nothing
    newer in its folder for :data:`STALLED_QUIET_DAYS` days, at most
    :data:`STALLED_MAX_DAYS` days old."""
    from ..workmap import block as B
    from ..workmap.index import _row, link_for
    from ..workmap.models import WorkEntry as W

    engine = platform.engine
    out: list[Candidate] = []
    with session_scope(engine) as db:
        rows = [_row(e) for e in db.exec(
            select(W)
            .where(W.outcome.in_(STALLED_OUTCOMES))  # type: ignore[attr-defined]
            .where(W.archived == False)  # noqa: E712
            .where(W.updated_at >= now - timedelta(days=STALLED_MAX_DAYS))  # type: ignore[operator]
            .where(W.updated_at <= now - timedelta(days=STALLED_QUIET_DAYS))  # type: ignore[operator]
            .order_by(W.updated_at, W.id)  # type: ignore[arg-type]
            .limit(READ_MAX)
        )]
        if not rows:
            return out
        forgotten = _forgotten_keys(db)
        newer: dict[str, "datetime | None"] = {
            r["id"]: _latest_in(db, {r["folder_key"]}, besides=r["id"]) for r in rows
        }
    live = _live(engine, rows)
    for r in rows:
        row = live.get(r["id"])
        if row is None or row["archived"]:
            continue
        if _is_forgotten(row["folder_key"], forgotten):
            continue
        ended_at = _naive(row["updated"])
        later = newer.get(r["id"])
        if later is not None and ended_at is not None and later >= ended_at:
            continue  # picked up again: newer work in that folder
        work = _safe(row["title"], B.TITLE_CHARS)
        ended = B.OUTCOME_WORDS.get(row["outcome"], "did not finish")
        folder = row["folder"]
        title = _safe(f"“{work}” {ended} on {_day(ended_at)} and was not picked up again. "
                      "Look at it?", 240) if work else ""
        if not title:
            continue
        note = _safe(row.get("note") or "", 160)
        out.append(Candidate(
            kind=KIND_STALLED, subject_key=f"stalled:{row['id']}", folder=folder, title=title,
            evidence=_facts(
                _fact(f"{B.KIND_WORDS.get(row['kind'], 'work').capitalize()} in {_folder_name(folder)}: {work}",
                      link=link_for(row["kind"], row["ref"]), at=row.get("started")),
                _fact(f"Ended: {ended}, {_day(ended_at)}", at=ended_at),
                _fact(f"Nothing newer in {_folder_name(folder)} since then"),
                _fact(f"It said: {note}") if note else (_fact(_files_line(row)) if _files_line(row) else None),
            ),
            rationale=f"Work in {_folder_name(folder)} {ended} and nothing newer happened there.",
            local_only=bool(row["local_only"] or row["keep_home"]),
            how=HOW_CHAT, extra={"entry_id": row["id"]},
            order=ended_at or datetime.min,
        ))
    return out


# --------------------------------------------------------------------------- #
# 03-c: mail, calendar and any folder you work in
# --------------------------------------------------------------------------- #
#: Folders worked in this recently are looked at for new files (D-03.3)...
FOLDER_DAYS = 30
#: ...at most this many of them a pass (the newest work first)...
FOLDERS_MAX = 20
#: ...each read for at most this many names (its own top level only).
SCAN_MAX = 500
#: A folder is suggested about only when its last work is at least this old.
FILES_QUIET = timedelta(days=1)
#: A file written within this of the last work belongs to that work.
FILE_GRACE = timedelta(minutes=2)
#: Names that are never "a new file" (temporary, a lock, a part download).
_SKIP_NAME = re.compile(r"^(?:[.~]|desktop\.ini$|thumbs\.db$)|\.(?:tmp|temp|part|crdownload|partial|lock|swp)$", re.I)
#: Folder names too common to say a meeting is about them.
_GENERIC_NAMES = frozenset("""
    documents desktop downloads projects project clients client work home src code files notes temp tmp misc
    inbox archive shared users public data docs new old test tests main admin general team meeting meetings
""".split())


@dataclass
class Reading:
    """What one outside reader found this pass: its suggestions, the
    ``present`` subject keys (what is still true now) and the subject-key
    prefixes it can JUDGE (a waiting row under one of them that is not
    present is no longer true). A source that could not be read judges
    nothing."""

    cands: list[Candidate] = field(default_factory=list)
    present: set[str] = field(default_factory=set)
    judged: tuple[str, ...] = ()
    #: 03-c review: why a mail or calendar source could not be read, in
    #: plain words ("" when it was read). The pass hands it to its health
    #: row (``pass_once``'s ``sources``), so a source that is on but can't
    #: be read is never silent.
    unread: str = ""

    def no_longer_true(self, subject_key: str) -> bool:
        key = str(subject_key or "")
        return any(key.startswith(p) for p in self.judged) and key not in self.present


def _parse_at(value: Any) -> "datetime | None":
    try:
        return _naive(datetime.fromisoformat(str(value or "")))
    except ValueError:
        return None


def _when_words(at: datetime) -> str:
    """"Thursday, Dec 10, 2026 at 10:00" in this PC's time; an all-day event
    (midnight UTC) has no time."""
    from ..workmap.block import _local_zone, date_words

    aware = at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)
    if aware.hour == 0 and aware.minute == 0:
        return f"{aware:%A}, {aware:%b} {aware.day}, {aware.year}"
    try:
        local = aware.astimezone(_local_zone())
    except (ValueError, OSError, OverflowError):  # pragma: no cover
        local = aware
    return f"{local:%A}, {date_words(aware)} at {local:%H:%M}"


#: 03-c review: what was checked, said as it is: a reply is looked for in
#: every folder but Sent and Drafts (``outside.reply_folders``).
NO_REPLY_FACT = "No reply in any of your mail folders since then"


def no_reply_reading(platform: Any, now: datetime) -> Reading:
    """``no_reply``: mail you sent whose thread has had no reply
    (``outside.unanswered``: headers only). The facts are a subject line, a
    name and a date, never a message's text. A Yes opens a NEW chat with a
    request for a follow-up waiting in the box (``how`` "ask"); a draft is
    still the card the owner sends. Kept on this PC (``local_only``)."""
    from . import outside as O

    ok, rows, why = O.unanswered(platform, now)
    out = Reading(judged=("mail:",) if ok else (), unread="" if ok else (why or "Your mail could not be read."))
    for h in rows:
        out.present.add(h.key)
        subject = _safe(h.subject, 120)
        who = _safe(h.facts.get("to") or "", 60)
        if not subject or not who:
            continue  # a subject or a name that reads as an instruction is never suggested
        days = _days(h.when, now)
        sent = _day(h.when)
        title = _safe(f"“{subject}” to {who} has had no reply for {days} days. Want a follow-up drafted?", 240)
        ask = _safe(f"Draft a follow-up to {who} about “{subject}”, which I sent on {sent} and which has "
                    "had no reply yet.", 300)
        if not title or not ask:
            continue
        out.cands.append(Candidate(
            kind=KIND_NO_REPLY, subject_key=h.key, folder="", title=title,
            evidence=_facts(
                _fact(f"Sent to {who} on {sent}", at=h.when),
                _fact(f"Subject: “{subject}”"),
                _fact(NO_REPLY_FACT),
            ),
            rationale=f"Mail you sent {days} days ago has had no reply.",
            local_only=True, how=HOW_ASK, extra={"ask": ask, "sent_at": _iso(h.when)},
            order=h.when,
        ))
    return out


def _open_folders(platform: Any) -> dict[str, tuple[str, list[Any]]]:
    """Folders with open items whose work is still on record (not archived,
    not forgotten): ``{folder key: (folder, [items oldest first])}``."""
    from ..workmap.models import OPEN_ITEM_OPEN, WorkEntry, WorkOpenItem

    out: dict[str, tuple[str, list[Any]]] = {}
    with session_scope(platform.engine) as db:
        items = list(db.exec(
            select(WorkOpenItem).where(WorkOpenItem.status == OPEN_ITEM_OPEN)
            .order_by(WorkOpenItem.opened_at, WorkOpenItem.id)  # type: ignore[arg-type]
            .limit(READ_MAX)
        ))
        if not items:
            return out
        forgotten = _forgotten_keys(db)
        live = {e.id for e in db.exec(
            select(WorkEntry).where(WorkEntry.id.in_(sorted({i.entry_id for i in items})))  # type: ignore[attr-defined]
            .where(WorkEntry.archived == False)  # noqa: E712
        )}
        for it in items:
            if it.entry_id not in live or not it.folder_key or _is_forgotten(it.folder_key, forgotten):
                continue
            db.expunge(it)
            out.setdefault(it.folder_key, (it.folder or it.folder_key, []))[1].append(it)
    return out


def coming_up_reading(platform: Any, now: datetime) -> Reading:
    """``coming_up``: an event in the next few days (``outside.coming_up``:
    its title and time only) whose title names a folder that still has open
    items. A Yes opens a chat in that folder (its card lists them). Kept on
    this PC (``local_only``)."""
    from . import outside as O

    ok, rows, why = O.coming_up(platform, now)
    out = Reading(judged=("coming:",) if ok else (), unread="" if ok else (why or "Your calendar could not be read."))
    if not rows:
        return out
    folders = _open_folders(platform)
    names: list[tuple[re.Pattern[str], str, str]] = []
    for fkey, (folder, _items) in folders.items():
        name = _folder_name(folder).strip()
        if len(name) < 3 or name.lower() in _GENERIC_NAMES:
            continue
        names.append((re.compile(r"(?<![\w])" + re.escape(name) + r"(?![\w])", re.I), fkey, name))
    names.sort(key=lambda n: -len(n[2]))
    for h in rows:
        match = next(((fkey, name) for rx, fkey, name in names if rx.search(h.subject)), None)
        if match is None:
            continue
        fkey, name = match
        folder, items = folders[fkey]
        event = _safe(h.subject, 120)
        if not event:
            continue  # a title that reads as an instruction is never suggested
        n = len(items)
        when = _when_words(h.when)
        title = _safe(f"“{event}” is on {when}, and {name} still has {n} open item{'' if n == 1 else 's'}. "
                      "Look at them first?", 240)
        if not title:
            continue
        out.present.add(h.key)
        lines = [_fact(f"Open in {name}: “{_safe(it.text, _TEXT_CHARS)}”", at=it.opened_at)
                 for it in items[:2] if _safe(it.text, _TEXT_CHARS)]
        out.cands.append(Candidate(
            kind=KIND_COMING_UP, subject_key=h.key, folder=folder, title=title,
            evidence=_facts(
                _fact(f"In your calendar: “{event}”, {when}", at=h.when),
                *lines,
                _fact(f"Open since {_day(items[0].opened_at)}", at=items[0].opened_at),
            ),
            rationale=f"A meeting coming up names {name}, which still has open items.",
            local_only=True, how=HOW_CHAT, extra={"starts": _iso(h.when), "folder_key": fkey},
            order=h.when,
        ))
    return out


def _watched_keys(db: Any) -> list[str]:
    from ..sentinels.models import SentinelRecord
    from ..workmap import keys

    out: list[str] = []
    for w in db.exec(select(SentinelRecord).where(SentinelRecord.enabled == True)):  # noqa: E712
        try:
            path = str((w.decoded_config() or {}).get("path") or "")
        except Exception:  # noqa: BLE001
            path = ""
        if path:
            out.append(keys.folder_key(path))
    return [k for k in out if k]


#: 03-c review: Windows' ``GetDriveTypeW`` answer for a network drive.
DRIVE_REMOTE = 4
#: Linux file systems that live on another computer (``/proc/self/mounts``).
_NETWORK_FS = frozenset({
    "nfs", "nfs4", "cifs", "smb3", "smbfs", "sshfs", "fuse.sshfs", "9p", "afs", "ceph", "glusterfs",
    "fuse.glusterfs", "davfs", "fuse.davfs2", "fuse.rclone", "fuse.s3fs", "ncpfs", "coda", "lustre", "gpfs",
})
_WINDOWS = os.name == "nt"


def _drive_type(root: str) -> int:
    """Windows' kind of drive for ``root`` ("Z:\\"): a look at the drive
    table, never a read of the drive (the seam a test replaces)."""
    import ctypes

    return int(ctypes.windll.kernel32.GetDriveTypeW(root))  # type: ignore[attr-defined]


def _mounts() -> list[tuple[str, str]]:
    """Linux's mounts, ``[(mount point, file system)]`` (the seam a test
    replaces); [] when they can't be read."""
    try:
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as fh:
            rows = [line.split() for line in fh]
    except OSError:
        return []
    return [(r[1].replace("\\040", " "), r[2].lower()) for r in rows if len(r) >= 3]


#: 03-c review: how many links one folder may pass through before the
#: answer counts as unsure (and an unsure folder is never looked at).
LINK_HOPS = 8


def _split_folder(raw: str) -> "tuple[str, str, list[str]]":
    """``raw`` as (lead, separator, parts): the lead is the drive and its
    first separator ("D:\\") or "/" on Linux; "." is dropped. On Windows
    ".." takes back one part here (Windows itself reads it that way, before
    any link); on Linux it stays, and the walk in :func:`_on_network` takes
    it back from the folder it really reached (after a link, the link's
    target's parent)."""
    if _WINDOWS:
        s, sep = raw.replace("/", "\\"), "\\"
        drive = s[:2] if len(s) >= 2 and s[1] == ":" else ""
    else:
        s, sep, drive = raw, "/", ""
    body = s[len(drive):]
    lead = drive + (sep if body.startswith(sep) else "")
    parts: list[str] = []
    for part in body.split(sep):
        if part in ("", "."):
            continue
        if part == ".." and _WINDOWS:
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return lead, sep, parts


def _network_mount(path: str, mounts: "list[tuple[str, str]]") -> bool:
    """Linux: is ``path`` under a network mount (the longest mount point
    that holds it)? Reads the mount table only, never ``path``."""
    best = ("", "")
    for point, fs in mounts:
        p = point.rstrip("/") or "/"
        if (path == p or path.startswith(p.rstrip("/") + "/")) and len(p) > len(best[0]):
            best = (p, fs)
    return best[1] in _NETWORK_FS


def _on_network(raw: str, depth: int = 0) -> bool:
    """Is ``raw`` on another computer: a ``\\\\server`` address, a mapped
    network drive (Windows), a network mount (Linux), or a folder that is a
    link, or sits BELOW a link, to one of those? Unsure counts as a network
    share (never looked at). Asks the drive table first; then walks every
    folder from the root down, asks the mount table about each one (Linux)
    BEFORE it is touched, and follows each link (or junction) to where it
    really goes before anything under it is touched."""
    if raw.startswith(("\\\\", "//")):
        return True
    if depth > LINK_HOPS:
        return True  # links that go round and round: unsure
    lead, sep, parts = _split_folder(raw)
    mounts: "list[tuple[str, str]]" = []
    if _WINDOWS:
        if len(lead) >= 2 and lead[1] == ":":
            try:
                if _drive_type(lead[:2] + "\\") == DRIVE_REMOTE:
                    return True
            except Exception:  # noqa: BLE001 — unsure: never looked at
                return True
    else:
        mounts = _mounts()
        if _network_mount(lead or "/", mounts):
            return True
    above = lead
    for i, part in enumerate(parts):
        if part == "..":  # Linux only: the parent of the folder really reached
            cut = above.rstrip(sep).rsplit(sep, 1)[0]
            above = cut if cut else lead
            continue
        here = above + part if (not above or above.endswith(sep)) else above + sep + part
        if not _WINDOWS and _network_mount(here, mounts):
            return True
        try:
            from ..core.safe_paths import is_link_or_junction

            linked = is_link_or_junction(here, allow_cloud_placeholders=True, fail_closed=False)
            target = os.readlink(here) if linked else ""
        except (OSError, ValueError):
            return True  # a link that can't be read: unsure
        if linked:
            if not target or target.upper().startswith(("\\\\?\\UNC\\", "\\??\\UNC\\")):
                return True
            if target.startswith(("\\\\?\\", "\\??\\")):
                target = target[4:]
            t_lead = _split_folder(target)[0]
            if not t_lead and not target.startswith(("\\\\", "//")):
                target = (above.rstrip(sep) + sep if above else "") + target  # a link relative to its folder
            rest = sep.join(parts[i + 1:])
            return _on_network(target.rstrip("/\\") + sep + rest if rest else target, depth + 1)
        above = here
    return False


def _on_this_pc(folder: str, home: Any) -> bool:
    """A folder on a drive of this PC, not a network share (a ``\\\\server``
    address, a mapped network drive, a network mount on Linux, or a folder
    that is, or sits below, a link to one: :func:`_on_network`), not the root of a drive, not the owner's home
    folder itself and not Iron Jarvis's own folder (D-03.3: "on this PC")."""
    from ..workmap import keys

    raw = str(folder or "").strip()
    if not raw or raw.startswith(("\\\\", "//")):
        return False
    key = keys.folder_key(raw)
    if not key or key.rstrip("/").endswith(":") or key == "/":
        return False
    if key == keys.folder_key(os.path.expanduser("~")):
        return False
    if home and keys.inside(key, keys.folder_key(str(home))):
        return False
    if _on_network(raw):
        return False
    return True


def _new_names(folder: str, after: datetime, now: datetime) -> "list[tuple[str, datetime]] | None":
    """The files at the TOP of ``folder`` changed after ``after`` (names and
    dates only, at most :data:`SCAN_MAX` names read), newest first; None when
    the folder cannot be read. Hidden and system files, temporary files and
    folders are left out."""
    import os
    import stat as _stat

    found: list[tuple[str, datetime]] = []
    try:
        with os.scandir(folder) as it:
            for n, entry in enumerate(it):
                if n >= SCAN_MAX:
                    break
                try:
                    if not entry.is_file(follow_symlinks=False) or _SKIP_NAME.search(entry.name):
                        continue
                    st = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                attrs = getattr(st, "st_file_attributes", 0) or 0
                if attrs & (_stat.FILE_ATTRIBUTE_HIDDEN | _stat.FILE_ATTRIBUTE_SYSTEM):
                    continue  # Windows' hidden and system files
                at = datetime.fromtimestamp(st.st_mtime, timezone.utc).replace(tzinfo=None)
                if after < at <= now:
                    found.append((entry.name, at))
    except OSError:
        return None
    found.sort(key=lambda f: f[1], reverse=True)
    return found


def _folder_held_home(db: Any, fkey: str) -> bool:
    """H-5: is ANY work on record in the folder ``fkey`` (archived too)
    Local only or kept home? A folder suggestion is about the whole folder
    ("since you last worked there"), so it is Local only when any of that
    work is, never by the newest entry's switch alone (it may only narrow).
    A switch that is not a plain "off" (NULL in an older table) counts as on,
    and a record that cannot be read answers yes (fail closed)."""
    from sqlalchemy import or_

    from ..workmap.models import WorkEntry as W

    try:
        hit = db.exec(
            select(W.id).where(W.folder_key == fkey).where(or_(
                W.local_only.is_(None), W.local_only == True,  # type: ignore[union-attr]  # noqa: E712
                W.keep_home.is_(None), W.keep_home == True,  # type: ignore[union-attr]  # noqa: E712
            )).limit(1)
        ).first()
    except Exception:  # noqa: BLE001 — unsure: held home
        log.warning("work notices: whether a folder holds Local only work could not be read", exc_info=True)
        return True
    return hit is not None


def folder_files_reading(platform: Any, now: datetime) -> Reading:
    """``new_files`` for a folder WITHOUT a watcher (D-03.3): a folder you
    worked in during the last :data:`FOLDER_DAYS` days, on this PC, whose top
    holds files that arrived after your last work there (at least
    :data:`FILES_QUIET` ago). Names and dates only; no file is opened. A Yes
    opens a chat in that folder. One subject per folder and last work (a No
    holds until you work there again). RAISES when the record cannot be
    read."""
    from ..workmap import block as B
    from ..workmap import keys
    from ..workmap.index import covered, link_for
    from ..workmap.models import WorkEntry as W

    home = getattr(_cfg(platform), "home", None)
    out = Reading()
    with session_scope(platform.engine) as db:
        latest = list(db.exec(
            select(W.folder_key, func.max(W.updated_at))
            .where(W.folder_key != "", W.archived == False)  # noqa: E712
            .where(W.updated_at >= now - timedelta(days=FOLDER_DAYS))  # type: ignore[operator]
            .group_by(W.folder_key)
            .order_by(func.max(W.updated_at).desc())
            .limit(FOLDERS_MAX * 3)
        ))
        forgotten = _forgotten_keys(db)
        watched = _watched_keys(db)
        picks: list[tuple[str, Any, bool]] = []
        for fkey, last in latest:
            if len(picks) >= FOLDERS_MAX:
                break
            if _is_forgotten(fkey, forgotten) or any(covered(fkey, w) for w in watched):
                continue
            e = db.exec(select(W).where(W.folder_key == fkey, W.archived == False)  # noqa: E712
                        .order_by(W.updated_at.desc(), W.id).limit(1)).first()  # type: ignore[attr-defined]
            if e is None or not _on_this_pc(e.folder, home):
                continue
            held = _folder_held_home(db, fkey)
            db.expunge(e)
            picks.append((fkey, e, held))
    judged: list[str] = []
    for fkey, e, held in picks:
        last = _naive(e.updated_at)
        if last is None:
            continue
        prefix = f"seen:{fkey}@"
        if last > now - FILES_QUIET:
            judged.append(prefix)  # worked there today: nothing to suggest yet
            continue
        names = _new_names(e.folder, last + FILE_GRACE, now)
        if names is None:
            continue  # unreachable just now: what waits for it stays as it is
        judged.append(prefix)
        if not names:
            continue
        key = f"{prefix}{last:%Y%m%d%H%M%S}"
        shown = [m for m in (_safe(n, 120) for n, _at in names) if m]
        if not shown:
            continue
        out.present.add(key)
        where = _folder_name(e.folder)
        n = len(shown)
        title = _safe(f"{n} new file{'' if n == 1 else 's'} in {where} since you last worked there on "
                      f"{_day(last)}. Look at {'it' if n == 1 else 'them'}?", 240)
        if not title:
            continue
        more = n - _FILES_SHOWN
        work = _safe(e.title, B.TITLE_CHARS)
        out.cands.append(Candidate(
            kind=KIND_FILES, subject_key=key, folder=e.folder, title=title,
            evidence=_facts(
                _fact("New: " + ", ".join(shown[:_FILES_SHOWN]) + (f" and {more} more" if more > 0 else "")),
                _fact(f"Last work in {where}: {work} ({_day(last)})", link=link_for(e.kind, e.ref), at=last)
                if work else _fact(f"Last work in {where}: {_day(last)}", at=last),
                _fact(f"Newest file: {_day(names[0][1])}", at=names[0][1]),
            ),
            rationale=f"Files arrived in {where} after your last work there.",
            # H-5: Local only when ANY work the row draws on is (or was kept
            # home), never the newest entry's switch alone: it only narrows.
            local_only=held, how=HOW_CHAT,
            extra={"since": _iso(last), "scan": True},
            order=names[-1][1],
        ))
    out.judged = tuple(judged)
    return out


#: 03-c: the readers that look past the record (each ONLY while its kind is
#: on), and what each judges: ``(kind, reader)``.
OUTSIDE_READERS: tuple[tuple[str, Callable[[Any, datetime], Reading]], ...] = (
    (KIND_NO_REPLY, no_reply_reading),
    (KIND_COMING_UP, coming_up_reading),
    (KIND_FILES, folder_files_reading),
)


#: 03-c review: the outside sources whose read can fail, by the kind they
#: feed (each has its own health row: ``daemon/app.py`` ``_notice_source``).
SOURCE_OF: dict[str, str] = {KIND_NO_REPLY: "mail", KIND_COMING_UP: "calendar"}


def read_outside(platform: Any, now: "datetime | None" = None) -> dict[str, Reading]:
    """Every outside reader whose kind is on, once. A mail or calendar
    source that cannot be read judges nothing (never raises for it); the
    record not being readable RAISES (the pass's health row)."""
    when = _naive(now) or _now()
    return {kind: reader(platform, when) for kind, reader in OUTSIDE_READERS if kind_on(platform, kind)}


#: The record readers a pass asks, in order (``new_files`` comes from the
#: watcher's own sweep, :func:`mint_watcher`).
READERS: tuple[tuple[str, Callable[[Any, datetime], list[Candidate]]], ...] = (
    (KIND_OPEN, open_item_candidates),
    (KIND_STALLED, stalled_candidates),
)


def candidates(platform: Any, now: "datetime | None" = None, *,
               outside: "dict[str, Reading] | None" = None) -> list[Candidate]:
    """Every suggestion the record supports now, kind by kind (a kind that is
    switched off is not read), then what the outside readers found
    (``outside``, read once by the pass; read here when not given). Reads
    only; RAISES when the record cannot be read (the pass's health row says
    so)."""
    when = _naive(now) or _now()
    out: list[Candidate] = []
    for kind, reader in READERS:
        if kind_on(platform, kind):
            out += reader(platform, when)
    found = read_outside(platform, when) if outside is None else outside
    for kind, _reader in OUTSIDE_READERS:
        if kind in found and kind_on(platform, kind):
            out += found[kind].cands
    return out


# --------------------------------------------------------------------------- #
# withdraw what is no longer true
# --------------------------------------------------------------------------- #
def _shown_chat(platform: Any, p: ProposalRecord) -> str:
    """The saved chat ``p``'s line rode in (``shown_in``), "" for none: a
    ``turn:<id>`` mark is read through the chat the page linked that turn to
    (a new chat's first turn named none when the line was claimed). BLOCKING."""
    where = str(getattr(p, "shown_in", "") or "").strip()
    if where.startswith("turn:"):
        from ..agents.chat_delivery import chat_of_turn

        return chat_of_turn(platform, where[len("turn:"):])
    return where


def _still_true(platform: Any, db: Any, p: ProposalRecord, forgotten: list[str],
                ignore: "tuple[str, ...]" = (), now: "datetime | None" = None) -> bool:
    """``ignore`` (03-b): work entries that never count as "work resumed in
    its folder": the chat a line is about to ride in (being in that chat is
    the moment the line is for, not a sign it was picked up). The chat a line
    already RODE in (``shown_in``) never counts either, for every reader (the
    pass's withdraw step, the check before a send, the next line), so an
    unanswered line is not withdrawn by the reply that carried it (03-b
    review); only OTHER work in the folder since withdraws it."""
    from ..workmap import keys
    from ..workmap.index import _row
    from ..workmap.models import OPEN_ITEM_OPEN, WorkEntry, WorkOpenItem

    if not kind_on(platform, p.kind):
        return False
    shown = _shown_chat(platform, p)
    if shown:
        ignore = (*ignore, f"chat:{shown}")
    subject = p.subject_key or ""
    if p.folder and _is_forgotten(keys.folder_key(p.folder), forgotten):
        return False
    when = _naive(now) or _now()
    act = p.decoded_action()
    if p.kind == KIND_NO_REPLY:
        # 03-c: read from the row (no mail server is asked here): true while
        # the message is young enough to chase. A reply that arrived is
        # read by the pass (``Reading.no_longer_true``).
        from .outside import NO_REPLY_MAX_DAYS

        sent = _parse_at(act.get("sent_at"))
        return sent is not None and when - sent <= timedelta(days=NO_REPLY_MAX_DAYS)
    if p.kind == KIND_COMING_UP:
        # 03-c: true until the meeting starts, while its folder still has an
        # open item on record.
        from ..workmap.models import OPEN_ITEM_OPEN as _OPEN
        from ..workmap.models import WorkOpenItem as _Item

        starts = _parse_at(act.get("starts"))
        fkey = str(act.get("folder_key") or "")
        if starts is None or starts <= when or not fkey:
            return False
        return db.exec(select(_Item.id).where(_Item.status == _OPEN)
                       .where(_Item.folder_key == fkey)).first() is not None
    if p.kind == KIND_FILES and subject.startswith("seen:"):
        # 03-c: files in a folder without a watcher: true until you work in
        # that folder again (this chat, where the line rode, never counts).
        since = _parse_at(act.get("since"))
        later = _latest_in(db, {keys.folder_key(p.folder)}, besides=tuple(ignore))
        return since is not None and not (later is not None and later > since)
    if p.kind == KIND_FILES:
        from ..sentinels.models import SentinelRecord

        wid = str(p.decoded_action().get("watcher") or "")
        w = db.get(SentinelRecord, wid) if wid else None
        return w is not None and bool(w.enabled)
    if p.kind == KIND_OPEN and subject.startswith("open:"):
        it = db.get(WorkOpenItem, subject[len("open:"):])
        if it is None or it.status != OPEN_ITEM_OPEN:
            return False
        e = db.get(WorkEntry, it.entry_id)
        if e is None or e.archived:
            return False
        rows = _live(platform.engine, [_row(e)])
        if not rows or next(iter(rows.values()))["archived"]:
            return False
        last = _latest_in(db, {it.folder_key, e.folder_key}, besides=tuple(ignore))
        made = _naive(p.created_at)
        return not (last is not None and made is not None and last > made)
    if p.kind == KIND_STALLED and subject.startswith("stalled:"):
        e = db.get(WorkEntry, subject[len("stalled:"):])
        if e is None or e.archived or (e.outcome or "") not in STALLED_OUTCOMES:
            return False
        rows = _live(platform.engine, [_row(e)])
        if not rows or next(iter(rows.values()))["archived"]:
            return False
        later = _latest_in(db, {e.folder_key}, besides=(e.id, *ignore))
        ended = _naive(e.updated_at)
        return not (later is not None and ended is not None and later >= ended)
    return False


def withdraw_stale(platform: Any, now: "datetime | None" = None, *,
                   fresh: "dict[str, Reading] | None" = None) -> int:
    """Withdraw every WAITING suggestion from the record that is no longer
    true (see the module docstring). Returns how many. A row that cannot be
    checked is left as it is. ``fresh`` (03-c): what the outside readers
    found this pass; a waiting row a reader JUDGES and did not find again
    (the mail was answered, the meeting moved, the files went) is no longer
    true. RAISES when the rows cannot be read."""
    when = _naive(now) or _now()
    readings = list((fresh or {}).values())
    done = 0
    with session_scope(platform.engine) as db:
        rows = list(db.exec(
            select(ProposalRecord)
            .where(ProposalRecord.source == SOURCE)
            .where(ProposalRecord.status == "pending")
        ))
        forgotten = _forgotten_keys(db)
        for p in rows:
            try:
                if _still_true(platform, db, p, forgotten, now=when) and not any(
                        r.no_longer_true(p.subject_key) for r in readings):
                    continue
            except Exception:  # noqa: BLE001 — unsure: leave it as it is
                log.debug("work notices: one suggestion could not be checked", exc_info=True)
                continue
            done += _withdraw_row(db, p, when)
        if done:
            db.commit()
    return done


def withdraw_kind(platform: Any, kind: str, now: "datetime | None" = None) -> int:
    """Withdraw every waiting suggestion of ``kind`` (its Stop answer)."""
    from sqlalchemy import update

    when = _naive(now) or _now()
    with session_scope(platform.engine) as db:
        res = db.exec(
            update(ProposalRecord)  # type: ignore[call-overload]
            .where(ProposalRecord.source == SOURCE, ProposalRecord.kind == kind,
                   ProposalRecord.status == "pending")
            .values(status="withdrawn", decided_at=when)
        )
        done = int(getattr(res, "rowcount", 0) or 0)
        db.commit()
    return done


def withdraw_switched_off(platform: Any, now: "datetime | None" = None) -> int:
    """Withdraw every waiting suggestion whose kind is switched off now (its
    own switch, or the master switch): the settings writer calls it when a
    ``notice_*`` setting changes, so Settings and chat take them off the list
    at once. Returns how many."""
    return sum(withdraw_kind(platform, k, now) for k in KINDS if not kind_on(platform, k))


# --------------------------------------------------------------------------- #
# minting
# --------------------------------------------------------------------------- #
def made_today(engine: Any, now: "datetime | None" = None) -> int:
    """New suggestions from the record in the last 24 hours, counted from the
    ROWS (every status: a withdrawn or answered one was still shown)."""
    when = _naive(now) or _now()
    with session_scope(engine) as db:
        return int(db.exec(
            select(func.count()).select_from(ProposalRecord)
            .where(ProposalRecord.source == SOURCE)
            .where(ProposalRecord.created_at >= when - DAY)  # type: ignore[operator]
        ).one() or 0)


def limit_holds(platform: Any, kind: str, now: "datetime | None" = None) -> bool:
    """Is a NEW suggestion of ``kind`` held back by the day's limit alone
    (its switches on, today's limit used)? A watcher keeps its changes for
    the next sweep then (``sentinels/service``), so nothing is lost."""
    try:
        return kind_on(platform, kind) and made_today(platform.engine, now) >= day_limit(platform)
    except Exception:  # noqa: BLE001 — unsure: not held
        return False


def answered(engine: Any, subject_key: str) -> bool:
    """Was this subject EVER answered (a No is final for that subject)?"""
    with session_scope(engine) as db:
        return db.exec(
            select(ProposalRecord.id)
            .where(ProposalRecord.subject_key == subject_key)
            .where(ProposalRecord.status.in_(ANSWERED))  # type: ignore[attr-defined]
        ).first() is not None


def _waiting(engine: Any, subject_key: str) -> "ProposalRecord | None":
    with session_scope(engine) as db:
        return db.exec(
            select(ProposalRecord)
            .where(ProposalRecord.subject_key == subject_key)
            .where(ProposalRecord.status == "pending")
            .where(ProposalRecord.source == SOURCE)
        ).first()


def mint(platform: Any, cand: Candidate, now: "datetime | None" = None, *,
         intent: Any = None) -> "tuple[ProposalRecord | None, bool]":
    """Store one candidate through ``intent.add_backlog(source="notice")``
    when the rules allow (module docstring). ``(row, new)``: the row it was
    folded into or made, and whether it is NEW (counted). ``(None, False)``
    when a rule holds it back. Never raises."""
    intent = intent if intent is not None else getattr(platform, "intent", None)
    if intent is None:
        return None, False
    when = _naive(now) or _now()
    try:
        with _LOCK:
            if not kind_on(platform, cand.kind):
                return None, False
            if answered(platform.engine, cand.subject_key):
                return None, False
            waiting = _waiting(platform.engine, cand.subject_key)
            if waiting is None and made_today(platform.engine, when) >= day_limit(platform):
                log.info("work notices: today's limit is reached; a %s suggestion waits", cand.kind)
                return None, False
            row = intent.add_backlog(
                title=cand.title, task=cand.task, risk=cand.risk, source=SOURCE,
                agent_type=cand.agent_type, rationale=cand.rationale, producer=cand.producer,
                kind=cand.kind, subject_key=cand.subject_key, folder=cand.folder,
                evidence=cand.evidence, local_only=cand.local_only,
                action_extra={"how": cand.how, **cand.extra},
            )
            return row, row is not None and waiting is None
    except Exception:  # noqa: BLE001 — a suggestion never breaks its caller
        log.warning("work notices: a %s suggestion could not be stored", cand.kind, exc_info=True)
        return None, False


def pass_once(platform: Any, now: "datetime | None" = None) -> dict[str, Any]:
    """ONE pass: withdraw what is no longer true, then read the record and
    store at most :data:`PER_PASS` new suggestions (oldest first, kind by
    kind), within the day's limit. Nothing under Emergency stop. BLOCKING.
    RAISES when the record cannot be read (the loop's health row)."""
    when = _naive(now) or _now()
    out: dict[str, Any] = {"withdrawn": 0, "made": 0, "ran": False}
    if stopped(platform):
        return out
    out["ran"] = True
    fresh: dict[str, Reading] = {}
    if master_on(platform):
        # The record as it is now (a deleted chat, a run that finished
        # since), so the withdraw step and the readers see the same truth.
        _refresh_record(platform)
        # 03-c: the mail, the calendar and the folders, read ONCE a pass
        # (each only while its kind is on), before the withdraw step.
        fresh = read_outside(platform, when)
        # 03-c review: each mail or calendar source that was read this pass,
        # with why it could not be ("" = read): the loop's health rows.
        out["sources"] = {src: fresh[kind].unread for kind, src in SOURCE_OF.items() if kind in fresh}
    out["withdrawn"] = withdraw_stale(platform, when, fresh=fresh)
    if not master_on(platform):
        return out
    made = 0
    # 03-d: the kinds the owner says Yes to come first (the day's limit and
    # PER_PASS make room scarce); inside a kind, oldest first as before.
    from .notice_learning import by_rank, rank

    found = candidates(platform, when, outside=fresh)
    if len({c.kind for c in found}) > 1:
        found = by_rank(found, rank(platform.engine, when), lambda c: c.kind)
    for cand in found:
        if made >= PER_PASS:
            break
        row, new = mint(platform, cand, when)
        if row is not None and new:
            made += 1
    out["made"] = made
    return out


# --------------------------------------------------------------------------- #
# a watcher's new files (``sentinels/service._propose``)
# --------------------------------------------------------------------------- #
def mint_watcher(platform: Any, rec: Any, changed: list[dict], now: "datetime | None" = None, *,
                 intent: Any = None) -> "ProposalRecord | None":
    """A folder watcher saw files arrive: ONE ``new_files`` suggestion, the
    names and "since when" as its facts, through :func:`mint` (the switches,
    the day's limit). Changes seen while it still waits are folded into it.
    Nothing for a forgotten folder. Never raises."""
    from ..workmap import keys

    when = _naive(now) or _now()
    try:
        cfg = rec.decoded_config() if hasattr(rec, "decoded_config") else {}
        folder = str((cfg or {}).get("path") or "").strip()
        fkey = keys.folder_key(folder) if folder else f"watcher:{rec.id}"
        with session_scope(platform.engine) as db:
            if folder and _is_forgotten(fkey, _forgotten_keys(db)):
                return None
            waiting = db.exec(
                select(ProposalRecord)
                .where(ProposalRecord.source == SOURCE)
                .where(ProposalRecord.kind == KIND_FILES)
                .where(ProposalRecord.status == "pending")
                .where(ProposalRecord.subject_key.startswith(f"files:{fkey}#", autoescape=True))  # type: ignore[attr-defined]
            ).first()
            before = waiting.decoded_evidence() if waiting is not None else []
            # 03-a review 3: each batch is its OWN subject (a stamp plus a
            # random part), so a batch made in the same second as one already
            # answered is never taken for it.
            subject = (waiting.subject_key if waiting is not None
                       else f"files:{fkey}#{when:%Y%m%d%H%M%S}-{uuid.uuid4().hex[:8]}")
        names_before: list[str] = []
        since = when
        for c in changed or []:
            # A change the day's limit held back says when it was first seen.
            try:
                seen = _naive(datetime.fromisoformat(str(c.get("seen_at") or "")))
            except ValueError:
                seen = None
            if seen is not None and seen < since:
                since = seen
        for f in before:
            if f.get("role") == "since":
                try:
                    since = _naive(datetime.fromisoformat(str(f.get("at") or ""))) or since
                except ValueError:
                    pass
            if f.get("role") == "files" and isinstance(f.get("names"), list):
                names_before = [str(n) for n in f["names"] if n]
        names = [keys.file_name(c.get("path")) or str(c.get("path") or "") for c in changed or []]
        # Every name masked and scanned as it is kept (a name that reads as
        # an instruction is left out of the facts, never told).
        names = [m for m in (_safe(n, 120) for n in names) if m]
        all_names = list(dict.fromkeys([*names, *names_before]))  # newest first, once each
        shown = all_names[:_FILES_SHOWN]
        more = len(all_names) - len(shown)
        n = len(all_names)
        name = _safe(getattr(rec, "name", "") or "", 60) or "your watcher"
        where = _folder_name(folder) if folder else name
        title = _safe(f"Your watcher {name} saw {n} new or changed file{'' if n == 1 else 's'} in {where}", 200)
        if not title:
            return None
        files_fact = None
        if shown:
            files_fact = _fact("New or changed: " + ", ".join(shown) + (f" and {more} more" if more > 0 else ""))
        if files_fact is not None:
            files_fact.update({"role": "files", "names": all_names[:50]})  # type: ignore[dict-item]
        since_fact = _fact(f"Since {_day(since)}", at=since)
        if since_fact is not None:
            since_fact["role"] = "since"
        sample = ", ".join(str(c.get("path") or "") for c in (changed or [])[:5])
        extra = "" if len(changed or []) <= 5 else f" (+{len(changed) - 5} more)"
        rationale = _safe(f"Changed: {sample}{extra}.", 600) or f"Files changed in {where}."
        cand = Candidate(
            kind=KIND_FILES, subject_key=subject, folder=folder, title=title,
            evidence=_facts(
                files_fact,
                since_fact,
                _fact(f"Watched folder: {where}", link="/sentinels") if folder else None,
            ),
            # H-1 review: a watcher Local only work made (its task is that
            # work's words): the Yes's run is Local only (``_execute``).
            rationale=rationale, local_only=getattr(rec, "local_only", False) is True, how=HOW_RUN,
            task=str(getattr(rec, "task", "") or ""),
            agent_type=str(getattr(rec, "agent_type", "") or "builder"),
            risk=str(getattr(rec, "risk", "") or "low"),
            producer=str(getattr(rec, "name", "") or ""),
            extra={"watcher": str(rec.id)},
        )
        row, _new = mint(platform, cand, when, intent=intent)
        return row
    except Exception:  # noqa: BLE001 — a watcher's sweep never breaks on a suggestion
        log.warning("work notices: a watcher's suggestion could not be made", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# 03-c: the mail's and the calendar's switch, offered ONCE (D-03.4)
# --------------------------------------------------------------------------- #
#: ``which`` (the route's word) -> the setting it answers.
OFFER_SETTING: dict[str, str] = {"mail": SETTING_OF[KIND_NO_REPLY], "calendar": SETTING_OF[KIND_COMING_UP]}
OFFER_WORDS: dict[str, dict[str, str]] = {
    "mail": {
        "title": "Suggest follow-ups from your mail?",
        "why": (
            "Every few hours Iron Jarvis can look at the mailbox of your email destination and suggest a "
            "follow-up when something you sent has had no reply for 3 days. It reads subjects and dates "
            "only, no message text. It calls no model, sends nothing and marks nothing as read. The "
            "suggestions stay on this PC and your own network: they are never sent to your phone, and in "
            "chat only a Local only chat's model is told their words."
        ),
        "on_note": ("Iron Jarvis looks at your mail from its next look, every few hours. Settings › Automation "
                    "can turn it off again, with Undo."),
        "no_note": ("Not now. Iron Jarvis won't offer it again; Settings › Automation › Suggest follow-ups "
                    "from your mail can turn it on."),
    },
    "calendar": {
        "title": "Suggest meetings coming up?",
        "why": (
            "Every few hours Iron Jarvis can read your calendar link and, when a meeting in the next 3 days "
            "names a folder that still has open items, suggest a look at them first. It reads titles and "
            "dates only, no event text. It calls no model and sends nothing. The suggestions stay on this "
            "PC and your own network: they are never sent to your phone, and in chat only a Local only "
            "chat's model is told their words."
        ),
        "on_note": ("Iron Jarvis looks at your calendar from its next look, every few hours. Settings › "
                    "Automation can turn it off again, with Undo."),
        "no_note": ("Not now. Iron Jarvis won't offer it again; Settings › Automation › Suggest meetings "
                    "coming up can turn it on."),
    },
}


def offer_views(platform: Any) -> list[dict[str, Any]]:
    """The offers that show: a switch NEVER ANSWERED (``None``), while
    suggestions about your work are on and its connection exists (a mailbox
    Iron Jarvis can read; a calendar link in the vault). A look at the
    destinations and the vault only: no network, no model. Never raises."""
    from . import outside as O

    out: list[dict[str, Any]] = []
    try:
        if not master_on(platform):
            return out
        cfg = _cfg(platform)
        for which, setting in OFFER_SETTING.items():
            if getattr(cfg, setting, None) is not None:
                continue
            if which == "mail":
                boxes = O.mailboxes(platform)
                if not boxes:
                    continue
                evidence = ["Mailbox: " + ", ".join(sorted(n for n, _ch in boxes))[:120]]
            else:
                if not O.has_calendar(platform):
                    continue
                evidence = ["Your calendar link is set up on Rules."]
            out.append({"which": which, "setting": setting, "evidence": evidence, **OFFER_WORDS[which]})
    except Exception:  # noqa: BLE001 — no offer beats a broken list
        log.debug("work notices: the mail and calendar offers could not be read", exc_info=True)
    return out


# --------------------------------------------------------------------------- #
# what a Yes does
# --------------------------------------------------------------------------- #
CHAT_DOOR = "/chat?new=1&folder="
#: 03-c: a NEW chat with a request waiting in the box (``chatAsk``: the page
#: fills the box and never sends).
CHAT_ASK_DOOR = "/chat?new=1&ask="


def door_for(p: ProposalRecord) -> str:
    """A Yes to a ``chat`` suggestion: a NEW chat in its folder (the chat page
    sets the folder and sends nothing). 03-c: a Yes to an ``ask`` one (mail
    waiting for a reply): a new chat with its request in the box, never
    sent."""
    act = p.decoded_action()
    if act.get("how") == HOW_ASK:
        ask = " ".join(str(act.get("ask") or "").split())[:300]
        return CHAT_ASK_DOOR + quote(ask, safe="") if ask else "/chat?new=1"
    folder = (p.folder or "").strip()
    return CHAT_DOOR + quote(folder, safe="") if folder else "/chat?new=1"


def run_task(p: ProposalRecord) -> str:
    """A Yes to a ``run`` suggestion: the watcher's own task (the owner's
    words) or :data:`RUN_SENTENCE`, then the facts FENCED as data."""
    from ..computeruse.safety import wrap_untrusted

    head = str(p.decoded_action().get("task") or "").strip() or RUN_SENTENCE
    facts = "\n".join(str(f.get("text") or "") for f in p.decoded_evidence() if f.get("text"))
    if not facts:
        return head
    return f"{head}\n\n{_FACTS_HEAD}\n{wrap_untrusted(facts)}"


# --------------------------------------------------------------------------- #
# the background pass
# --------------------------------------------------------------------------- #
async def notices_loop(
    platform: Any,
    *,
    clock: Callable[[], float],
    sleep: Callable[[float], Awaitable[Any]],
    on_tick: "Callable[[bool, BaseException | None], Any] | None" = None,
    on_off: "Callable[[], Any] | None" = None,
    on_source: "Callable[[str, str | None], Any] | None" = None,
) -> None:
    """``bg_tasks['work_notices']``: the first pass :data:`FIRST_PASS_S`
    after start, then every :data:`EVERY_S`, each through
    ``asyncio.to_thread(pass_once, platform)``. Time comes only from
    ``clock`` and ``sleep``. Emergency stop: no pass (and no row change).
    Switched off: what waits is withdrawn and ``on_off`` pops the row.
    03-c review: after each pass, ``on_source(source, why)`` for the mail and
    the calendar: ``why`` "" when it was read, the reason in plain words when
    it could not be, None when it was not read (its switch is off: the row
    goes). Never raises (a cancel ends it)."""

    def sources(seen: "dict[str, str] | None") -> None:
        if on_source is None:
            return
        for src in SOURCE_OF.values():
            try:
                on_source(src, None if seen is None or src not in seen else str(seen[src]))
            except Exception:  # noqa: BLE001 — health bookkeeping never stops the loop
                log.debug("work notices: a source's health row failed", exc_info=True)

    due = clock() + FIRST_PASS_S
    while True:
        try:
            await sleep(max(0.0, due - clock()))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — a broken sleep must not spin
            log.warning("work notices: the loop's sleep failed; it stops", exc_info=True)
            return
        if clock() < due:
            continue  # woke early (Windows timers): wait out the rest
        due = clock() + EVERY_S
        try:
            if stopped(platform):
                continue
            if not master_on(platform):
                await asyncio.to_thread(withdraw_stale, platform)
                if on_off is not None:
                    on_off()
                sources(None)
                continue
            done = await asyncio.to_thread(pass_once, platform)
            sources((done or {}).get("sources") if isinstance(done, dict) else None)
            if on_tick is not None:
                on_tick(True, None)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — a failed pass is a row, not a crash
            log.debug("work notices: a pass failed", exc_info=True)
            try:
                if on_tick is not None:
                    on_tick(False, exc)
            except Exception:  # noqa: BLE001
                pass


def kind_words(kind: str) -> str:
    return KIND_WORDS.get(kind, "suggestions like this")


# --------------------------------------------------------------------------- #
# 03-b: one waiting suggestion under ONE reply in the chat for its folder
# --------------------------------------------------------------------------- #
#: A suggestion's id as the line carries it (``core.ids.new_id("prop")``).
LINE_ID_RE = re.compile(r"prop_[0-9a-f]{6,32}")
#: What the page may store on a line once it was answered.
LINE_STATES: tuple[str, ...] = ("yes", "no", "stop", "gone")
_LINE_TITLE_MAX = 240
_LINE_FACT_MAX = 200
_LINE_NOTE_MAX = 300


def _withdraw_row(db: Any, p: ProposalRecord, when: datetime) -> int:
    """Withdraw ``p`` ONLY while it still waits (a compare-and-set on its
    status, in the caller's transaction): a Yes or a No pressed since it was
    read is never written over. 1 when it was withdrawn."""
    from sqlalchemy import update

    res = db.exec(
        update(ProposalRecord)  # type: ignore[call-overload]
        .where(ProposalRecord.id == p.id, ProposalRecord.status == "pending")
        .values(status="withdrawn", decided_at=when)
    )
    return int(getattr(res, "rowcount", 0) or 0)


def still_true(platform: Any, proposal_id: str, now: "datetime | None" = None) -> bool:
    """Is the waiting suggestion ``proposal_id`` still TRUE, as the pass's
    withdraw step reads it (:func:`withdraw_stale`)? One that is no longer
    true is WITHDRAWN here, before anything shows or sends it (the risk the
    plan names: a suggestion that is no longer true is the trust risk). False
    for one that is not waiting, is gone, or cannot be checked (unsure: never
    shown). BLOCKING; never raises."""
    when = _naive(now) or _now()
    try:
        with session_scope(platform.engine) as db:
            p = db.get(ProposalRecord, str(proposal_id or ""))
            if p is None or p.source != SOURCE or p.status != "pending":
                return False
            if _still_true(platform, db, p, _forgotten_keys(db), now=when):
                return True
            _withdraw_row(db, p, when)
            db.commit()
            return False
    except Exception:  # noqa: BLE001 — unsure: not shown, not sent
        log.debug("work notices: a suggestion could not be checked before it was shown", exc_info=True)
        return False


def line_of(p: ProposalRecord) -> dict[str, Any]:
    """The reply's ``work_notice``: ``{id, title, facts: [{text, link}],
    kind, how}``. The words are the row's own, masked and scanned when it
    was made; the facts carry no time stamps or file lists, only their
    lines."""
    facts = [
        {"text": str(f.get("text") or "")[:_LINE_FACT_MAX],
         "link": str(f.get("link") or "") if str(f.get("link") or "").startswith("/")
         and not str(f.get("link") or "").startswith("//") else ""}
        for f in p.decoded_evidence() if str(f.get("text") or "").strip()
    ][:EVIDENCE_MAX]
    how = str(p.decoded_action().get("how") or HOW_CHAT)
    return {"id": p.id, "title": (p.title or "")[:_LINE_TITLE_MAX], "facts": facts, "kind": p.kind,
            "how": how if how in (HOW_CHAT, HOW_RUN) else HOW_CHAT}


def clean_line(raw: Any) -> "dict[str, Any] | None":
    """``raw`` as a ``work_notice`` (the line under a reply, read back from a
    saved chat or a done frame) when it is exactly that shape, else None:
    a suggestion id, its title, at most 4 facts (an in-app link or none),
    a kind and what a Yes does, and, once answered on the page, its
    ``state`` and the route's ``note``. Pure; never raises."""
    try:
        if not isinstance(raw, dict):
            return None
        pid, title = raw.get("id"), raw.get("title")
        if not isinstance(pid, str) or not LINE_ID_RE.fullmatch(pid):
            return None
        if not isinstance(title, str) or not title.strip():
            return None
        kind, how = raw.get("kind"), raw.get("how")
        if kind not in KINDS or how not in (HOW_CHAT, HOW_RUN):
            return None
        facts = []
        for f in raw.get("facts") or []:
            if not isinstance(f, dict) or not isinstance(f.get("text"), str) or not f["text"].strip():
                continue
            link = f.get("link") if isinstance(f.get("link"), str) else ""
            facts.append({"text": f["text"][:_LINE_FACT_MAX],
                          "link": link if link.startswith("/") and not link.startswith("//") else ""})
        out: dict[str, Any] = {"id": pid, "title": title[:_LINE_TITLE_MAX], "facts": facts[:EVIDENCE_MAX],
                               "kind": kind, "how": how}
        if raw.get("state") in LINE_STATES:
            out["state"] = raw["state"]
            note = raw.get("note")
            if isinstance(note, str) and note.strip():
                out["note"] = note[:_LINE_NOTE_MAX]
        return out
    except Exception:  # noqa: BLE001 — junk is no line
        return None


def line_for_turn(
    platform: Any,
    *,
    folder: str,
    thread_id: str = "",
    turn_id: str = "",
    turn_wall: Any = None,
    local_turn: bool = False,
    deadline: "float | None" = None,
    now: "datetime | None" = None,
) -> "dict[str, Any] | None":
    """THE LINE UNDER A REPLY (03-b), the twin of the client question's
    ``store.question_for_turn``: ONE waiting suggestion from the record whose
    folder is EXACTLY this turn's folder (the same folder key: never a folder
    above or below it) and that never rode a reply (``shown_at`` empty),
    oldest first, CLAIMED for this one reply (a compare-and-set on
    ``shown_at``: two lanes, two windows or two processes never show it
    twice). Only when the master switch and its kind's switch are on and
    Emergency stop is off. Before it is shown it is checked again and, no
    longer true, WITHDRAWN (:func:`still_true`'s rule). A suggestion the
    turn's client wall keeps out (``wall.may_tell``, one client's work never
    reaches another client's chat; a map that cannot be read shows nothing)
    is left waiting; so is a Local only one in a turn that does not itself
    stay on this network (``local_turn``). THIS chat (``thread_id``) is never
    "work resumed in its folder": being in the chat for that folder is the
    moment the line is for. The claim records that chat (``shown_in``; a new
    chat's first turn that names none yet records ``turn:<turn_id>``, read
    later through the chat the page linked it to), so no later check counts
    it either. Past ``deadline`` (``time.monotonic``) nothing is claimed: the
    reply went out without it. BLOCKING; RAISES when the rows cannot be read
    (the lane's helper says nothing)."""
    from sqlalchemy import update

    from ..workmap import keys

    key = keys.folder_key(folder)
    if not key or not master_on(platform) or stopped(platform):
        return None
    when = _naive(now) or _now()
    engine = platform.engine
    tid = str(thread_id or "").strip()
    ignore = (f"chat:{tid}",) if tid else ()
    turn = str(turn_id or "").strip()
    shown_in = tid or (f"turn:{turn}" if turn else None)

    def late() -> bool:
        return deadline is not None and time.monotonic() > deadline

    picked: "ProposalRecord | None" = None
    cmap: Any = None
    with session_scope(engine) as db:
        rows = [p for p in db.exec(
            select(ProposalRecord)
            .where(ProposalRecord.source == SOURCE)
            .where(ProposalRecord.status == "pending")
            .where(ProposalRecord.shown_at.is_(None))  # type: ignore[union-attr]
            .where(ProposalRecord.folder != "")
            .order_by(ProposalRecord.created_at, ProposalRecord.id)  # type: ignore[arg-type]
            .limit(READ_MAX)
        ) if keys.folder_key(p.folder) == key]
        if not rows:
            return None
        if len({p.kind for p in rows}) > 1:
            # 03-d: the kinds the owner says Yes to come first; inside a
            # kind, oldest first as before.
            from .notice_learning import by_rank, rank

            rows = by_rank(rows, rank(engine, when), lambda p: p.kind)
        forgotten = _forgotten_keys(db)
        withdrawn = False
        for p in rows:
            if not kind_on(platform, p.kind):
                continue
            try:
                true = _still_true(platform, db, p, forgotten, ignore, now=when)
            except Exception:  # noqa: BLE001 — unsure: not shown (it keeps waiting)
                log.debug("work notices: a suggestion could not be checked for a line", exc_info=True)
                continue
            if not true:
                _withdraw_row(db, p, when)
                withdrawn = True
                continue
            if p.local_only is not False and not local_turn:  # H-5: unreadable = Local only
                continue
            from ..workmap.clients import store as _clients
            from ..workmap.clients import wall as _wall

            if cmap is None:
                cmap = _clients.load_wall_map(engine)  # raises when unreadable: no line (fail closed)
            if not _wall.may_tell(turn_wall if turn_wall is not None else _wall.current(), cmap,
                                  folder=p.folder, title=p.title):
                continue
            picked = p
            break
        if withdrawn:
            db.commit()
        if picked is not None:
            db.expunge(picked)
    if picked is None or late():
        return None
    with session_scope(engine) as db:
        res = db.exec(
            update(ProposalRecord)  # type: ignore[call-overload]
            .where(ProposalRecord.id == picked.id, ProposalRecord.status == "pending",
                   ProposalRecord.shown_at.is_(None))  # type: ignore[union-attr]
            .values(shown_at=when, shown_in=shown_in)
        )
        if late():
            # The write waited (a lock) past the reply: the reply went out
            # without the line, so it is not used up.
            db.rollback()
            return None
        db.commit()
        if not getattr(res, "rowcount", 0):
            return None
    return line_of(picked)


__all__ = [
    "ANSWERED", "CHAT_ASK_DOOR", "Candidate", "DAY", "HOW_ASK", "KIND_COMING_UP", "KIND_NO_REPLY", "OFF_UNTIL_ON",
    "OFFER_SETTING", "OFFER_WORDS", "OUTSIDE_READERS", "Reading", "offer_views", "coming_up_reading", "folder_files_reading", "no_reply_reading", "read_outside", "EVERY_S", "FIRST_PASS_S", "HOW_CHAT", "HOW_RUN", "KINDS", "KIND_FILES",
    "KIND_OPEN", "KIND_STALLED", "KIND_WORDS", "LINE_ID_RE", "LINE_STATES", "MASTER", "PER_PASS", "READERS",
    "RUN_SENTENCE", "SETTING_OF", "SOURCE", "answered", "candidates", "clean_line", "day_limit", "door_for",
    "kind_on", "kind_words", "limit_holds", "line_for_turn", "line_of", "made_today", "master_on", "mint",
    "mint_watcher", "notices_loop", "open_item_candidates", "pass_once", "run_task", "stalled_candidates",
    "still_true", "withdraw_kind", "withdraw_stale", "withdraw_switched_off",
]
