"""REVIEW COMMENTS ANSWERED WHILE YOU SLEEP: THE RECORD (next leaps 26-d,
master plan R4.34; the pass is ``daemon/routes/night_comments``, the answering
itself is 26-b's ``routes/ci_watch.answer_each``).

* THE SWITCH — "Answer review comments overnight", one per folder, OFF until
  the user turns it on (``GithubWatchRecord.answer_comments``, beside 26-c's
  "Queue issues labelled jarvis"; :func:`set_switch`, :func:`switched_on`).
* WHICH COMMENTS — a coding session in a switched-on folder whose pull request
  has comments that are NEW, ticked by default (written by someone with write
  access: owner, member, collaborator — D-26.3; everyone else waits for the
  user's own tick), and never tried overnight before (:func:`ready`,
  ``PrCommentRecord.night_tried_at``): a comment whose overnight answer
  stopped is never tried again by itself, it waits for the user's press.
* ONE RUN PER SESSION PER NIGHT — :class:`NightAnswerRecord`, begun in ONE
  transaction (:func:`begin`): a session that already had a run tonight that
  did not finish (stopped, skipped, still running) gets no second one that
  night. A run that finished leaves room for comments that came later.
* THE MORNING — each run is one entry of that night's Last night summary
  ("4 review comments answered on <branch>, not pushed"), read off these
  records (:func:`entries_by_night`, :func:`entry_words`); a Local only
  session is named only as one in anything that may leave the PC
  (:func:`shared_entry`). NOTHING is pushed or posted overnight: the Push and
  reply card waits for the user's one press (D-26.1). Nothing is ever written
  on an issue (D-26.4).
"""

from __future__ import annotations

import logging
import secrets
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlmodel import Field, SQLModel, select

from ..core.db import session_scope
from ..core.ids import utcnow

log = logging.getLogger(__name__)

#: The words of the switch, on the Tonight list and in chat.
SWITCH_WORDS = "Answer review comments overnight"

RUNNING = "running"
DONE = "done"
STOPPED = "stopped"
SKIPPED = "skipped"
STATES = (RUNNING, DONE, STOPPED, SKIPPED)

#: The runs one session may begin in one night: a run that FINISHED leaves
#: room for comments that came later; anything else ends the session's night.
MAX_RUNS_PER_NIGHT = 3

#: How long a night's entries are kept (as the summaries are).
KEEP_DAYS = 15

TITLE_CHARS = 120
STOP_CHARS = 400

#: Iron Jarvis's own words for a run that could not start or was cut off.
RESTARTED_WORDS = "Iron Jarvis restarted while it answered review comments, so it stopped."
NOT_CLEAN_WORDS = ("The session's folder has changes that are not committed, so Iron Jarvis did not answer its "
                   "review comments by itself (each answer is a commit of its own).")
PLAN_FIRST_WORDS = ("The session is set to plan first, so Iron Jarvis did not answer its review comments by "
                    "itself.")
LOCAL_ONLY_TITLE = "A Local only coding session"
LOCAL_ONLY_LINE = "open Iron Jarvis on this PC to see it"
NO_GITHUB_REMOTE = ("This folder's repository has no remote on GitHub, so there are no review comments to answer "
                    "from it.")


class NightAnswerRecord(SQLModel, table=True):
    """ONE overnight run of a session's review comments (26-d)."""

    __tablename__ = "nightanswerrecord"

    id: str = Field(primary_key=True)
    #: The night (``night_morning.night_key``) it ran in.
    night: str = Field(index=True)
    thread_id: str = Field(index=True)
    #: The folder the user picked (its switch), the branch, the session's
    #: title (masked, cut) — a snapshot, as a night task's row is.
    folder: str = ""
    branch: str = ""
    title: str = ""
    #: The session was Local only when the run began (the notice never
    #: carries its words; it is read again when the notice is sent).
    local_only: bool = False
    state: str = RUNNING
    #: The comments it took, the ones answered, the commits made, and the
    #: ones new again on the card when it ended.
    n: int = 0
    done: int = 0
    commits: int = 0
    rest: int = 0
    #: Why it stopped (or was skipped), in Iron Jarvis's own words; "" = it
    #: went through every comment.
    stop: str = ""
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None


_LOCK = threading.Lock()


def _naive(moment: datetime) -> datetime:
    """UTC with no zone (SQLite gives back what it was given, zone dropped)."""
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def _masked(text: str, cap: int) -> str:
    from .night_morning import masked

    out = masked(str(text or "")).strip()
    return out if len(out) <= cap else out[: cap - 1] + "…"


# --------------------------------------------------------------------------- #
# the switch (``GithubWatchRecord.answer_comments``)
# --------------------------------------------------------------------------- #


def get_switch(engine: Any, folder: str) -> bool:
    """The folder's "Answer review comments overnight" (False = never turned
    on). BLOCKING."""
    from . import github_issues as GI

    view = GI.get_watch(engine, folder)
    return bool(view and view.get("comments"))


def set_switch(engine: Any, folder: str, on: bool) -> dict[str, Any]:
    """Turn the folder's switch on or off (its issues switch is left as it
    is). Returns the folder's ``watch_view``. BLOCKING."""
    from . import github_issues as GI

    key = GI._folder_key(folder)  # noqa: SLF001 — the one folder key
    if not key:
        raise GI.IssueRefused("Say which folder.", 400)
    with GI._LOCK, session_scope(engine) as db:  # noqa: SLF001 — the record's own lock
        row = db.get(GI.GithubWatchRecord, key)
        if row is None:
            row = GI.GithubWatchRecord(folder_key=key, folder=str(folder))
        row.folder = str(folder)
        row.answer_comments = bool(on)
        row.updated_at = GI.now()
        db.add(row)
        db.commit()
        db.refresh(row)
        return GI.watch_view(row)


def switched_on(engine: Any) -> dict[str, str]:
    """``{folder key: folder}`` of every folder whose switch is on. BLOCKING."""
    from . import github_issues as GI

    with session_scope(engine) as db:
        rows = db.exec(
            select(GI.GithubWatchRecord).where(GI.GithubWatchRecord.answer_comments == True)  # noqa: E712
        ).all()
        return {str(r.folder_key): str(r.folder) for r in rows}


def folder_key_of(setup: dict[str, Any]) -> str:
    """The key of the folder a session belongs to (the one the user picked:
    a session on its own branch works in a worktree outside it)."""
    from .branches import facts_of
    from .sessions import folder_key

    facts = facts_of(setup) or {}
    return folder_key(str(facts.get("checkout") or setup.get("workspace_dir") or ""))


# --------------------------------------------------------------------------- #
# which comments
# --------------------------------------------------------------------------- #


def ready(row: dict[str, Any]) -> bool:
    """A comment an overnight run may take: NEW, ticked by default (D-26.3)
    and never tried overnight before. Pure."""
    from . import pr_comments as PC

    return (str(row.get("state") or "") == PC.NEW and str(row.get("author_kind") or "") in PC.TICKED
            and not row.get("night_tried_at"))


def pick(listing: list[dict[str, Any]], pr_url: str) -> list[dict[str, Any]]:
    """The comments of THIS pull request a run takes, oldest first, at most
    ``pr_comments.MAX_ANSWER``. Pure."""
    from . import pr_comments as PC

    rows = [r for r in listing if str(r.get("pr_url") or "") == str(pr_url or "") and ready(r)]
    return rows[: PC.MAX_ANSWER]


def waiting(engine: Any) -> bool:
    """Is any comment an overnight run would take waiting in a switched-on
    folder (``night.awake_needed``)? BLOCKING; never raises."""
    try:
        folders = switched_on(engine)
        if not folders:
            return False
        from ..core.models import ChatThreadRecord
        from . import pr_comments as PC
        from .sessions import _setup

        with session_scope(engine) as db:
            rows = db.exec(
                select(PC.PrCommentRecord.thread_id).where(
                    PC.PrCommentRecord.state == PC.NEW,
                    PC.PrCommentRecord.author_kind.in_(list(PC.TICKED)),  # type: ignore[attr-defined]
                    PC.PrCommentRecord.night_tried_at.is_(None),  # type: ignore[union-attr]
                ).distinct().limit(200)
            ).all()
            for tid in rows:
                thread = db.get(ChatThreadRecord, str(tid))
                if thread is None or getattr(thread, "archived_at", None):
                    continue
                if folder_key_of(_setup(thread)) in folders:
                    return True
        return False
    except Exception:  # noqa: BLE001 — unreadable: nothing to keep awake for
        return False


# --------------------------------------------------------------------------- #
# the runs
# --------------------------------------------------------------------------- #


def begin(engine: Any, *, night: str, thread_id: str, folder: str, branch: str, title: str, local_only: bool,
          n: int, at: "datetime | None" = None) -> str:
    """Begin a session's overnight run, read and written in ONE transaction
    under one lock: "" (no run) when this session already had a run tonight
    that did not finish, or :data:`MAX_RUNS_PER_NIGHT` runs. Returns its id.
    BLOCKING."""
    with _LOCK, session_scope(engine) as db:
        had = db.exec(
            select(NightAnswerRecord).where(
                NightAnswerRecord.night == str(night), NightAnswerRecord.thread_id == str(thread_id),
            )
        ).all()
        if any(r.state != DONE for r in had) or len(had) >= MAX_RUNS_PER_NIGHT:
            return ""
        rid = "na_" + secrets.token_hex(8)
        db.add(NightAnswerRecord(
            id=rid, night=str(night), thread_id=str(thread_id), folder=str(folder or ""),
            branch=str(branch or "")[:200], title=_masked(title, TITLE_CHARS), local_only=bool(local_only),
            state=RUNNING, n=int(n), started_at=at or utcnow(),
        ))
        db.commit()
        return rid


def finish(engine: Any, rid: str, *, done: int, commits: int, rest: int, stop: str,
           at: "datetime | None" = None) -> bool:
    """The run ended: DONE when it went through every comment, else STOPPED
    with its words. Only a RUNNING record moves. BLOCKING."""
    with _LOCK, session_scope(engine) as db:
        rec = db.get(NightAnswerRecord, str(rid))
        if rec is None or rec.state != RUNNING:
            return False
        rec.state = STOPPED if stop else DONE
        rec.done, rec.commits, rec.rest = int(done), int(commits), int(rest)
        rec.stop = _masked(stop, STOP_CHARS)
        rec.ended_at = at or utcnow()
        db.add(rec)
        db.commit()
        return True


def skip(engine: Any, rid: str, words: str, at: "datetime | None" = None) -> bool:
    """The run could not start, for a reason that holds all night (its
    folder has changes, Emergency stop, plan first): SKIPPED, with the words
    the morning shows. BLOCKING."""
    with _LOCK, session_scope(engine) as db:
        rec = db.get(NightAnswerRecord, str(rid))
        if rec is None or rec.state != RUNNING:
            return False
        rec.state = SKIPPED
        rec.stop = _masked(words, STOP_CHARS)
        rec.ended_at = at or utcnow()
        db.add(rec)
        db.commit()
        return True


def drop(engine: Any, rid: str) -> None:
    """The run did not start for a moment's reason (the user's own reply won
    the race): no record, a later pass tries again. BLOCKING; never raises."""
    try:
        with _LOCK, session_scope(engine) as db:
            rec = db.get(NightAnswerRecord, str(rid))
            if rec is not None and rec.state == RUNNING:
                db.delete(rec)
                db.commit()
    except Exception:  # noqa: BLE001
        log.warning("an overnight answers record could not be dropped", exc_info=True)


def settle_orphans(engine: Any, alive: "set[str]", at: "datetime | None" = None) -> list[str]:
    """A RUNNING record whose run is not alive (Iron Jarvis restarted while it
    ran) is STOPPED, in words. ``alive``: the record ids of the runs in
    flight. Returns the ids settled. BLOCKING; never raises."""
    out: list[str] = []
    try:
        with _LOCK, session_scope(engine) as db:
            recs = db.exec(select(NightAnswerRecord).where(NightAnswerRecord.state == RUNNING)).all()
            for rec in recs:
                if rec.id in alive:
                    continue
                rec.state = STOPPED
                rec.stop = RESTARTED_WORDS
                rec.ended_at = at or utcnow()
                db.add(rec)
                out.append(rec.id)
            if out:
                db.commit()
    except Exception:  # noqa: BLE001
        log.warning("overnight answer runs cut off by a restart could not be settled", exc_info=True)
    return out


def running_ids(engine: Any) -> list[str]:
    """The records of runs still running. BLOCKING; never raises."""
    try:
        with session_scope(engine) as db:
            return [str(r) for r in db.exec(
                select(NightAnswerRecord.id).where(NightAnswerRecord.state == RUNNING)
            ).all()]
    except Exception:  # noqa: BLE001
        return []


def _view(rec: NightAnswerRecord) -> dict[str, Any]:
    from .night_morning import _iso

    return {
        "id": rec.id, "night": rec.night, "thread_id": rec.thread_id, "folder": rec.folder, "branch": rec.branch,
        "title": rec.title, "local_only": bool(rec.local_only), "state": rec.state, "n": int(rec.n or 0),
        "done": int(rec.done or 0), "commits": int(rec.commits or 0), "rest": int(rec.rest or 0),
        "stop": rec.stop or "", "started_at": _iso(rec.started_at), "ended_at": _iso(rec.ended_at),
    }


def get(engine: Any, rid: str) -> "dict[str, Any] | None":
    with session_scope(engine) as db:
        rec = db.get(NightAnswerRecord, str(rid))
        return _view(rec) if rec is not None else None


def entries_by_night(engine: Any) -> dict[str, list[dict[str, Any]]]:
    """Every kept run, by night, each night's in the order they began.
    BLOCKING; never raises."""
    out: dict[str, list[dict[str, Any]]] = {}
    try:
        with session_scope(engine) as db:
            recs = db.exec(
                select(NightAnswerRecord).order_by(NightAnswerRecord.started_at)  # type: ignore[arg-type]
            ).all()
            for rec in recs:
                out.setdefault(rec.night, []).append(_view(rec))
    except Exception:  # noqa: BLE001
        log.warning("the overnight answer runs could not be read", exc_info=True)
    return out


def entries_for(engine: Any, night: str) -> list[dict[str, Any]]:
    return entries_by_night(engine).get(str(night), [])


def forget(engine: Any, thread_id: str) -> int:
    """The session was deleted: its runs go too. BLOCKING."""
    with _LOCK, session_scope(engine) as db:
        recs = db.exec(select(NightAnswerRecord).where(NightAnswerRecord.thread_id == str(thread_id))).all()
        for rec in recs:
            db.delete(rec)
        db.commit()
        return len(recs)


def prune(engine: Any, keep_days: int = KEEP_DAYS, at: "datetime | None" = None) -> int:
    """Runs that ended over ``keep_days`` ago go. BLOCKING; never raises."""
    cut = _naive(at or utcnow()) - timedelta(days=keep_days)
    try:
        with _LOCK, session_scope(engine) as db:
            recs = db.exec(select(NightAnswerRecord).where(NightAnswerRecord.state != RUNNING)).all()
            gone = [r for r in recs if r.ended_at is not None and _naive(r.ended_at) < cut]
            for rec in gone:
                db.delete(rec)
            db.commit()
            return len(gone)
    except Exception:  # noqa: BLE001
        log.warning("old overnight answer runs could not be pruned", exc_info=True)
        return 0


# --------------------------------------------------------------------------- #
# the morning's words
# --------------------------------------------------------------------------- #


def _comments(n: int) -> str:
    return f"{n} review comment{'s' if n != 1 else ''}"


def entry_words(e: dict[str, Any]) -> str:
    """One run's line, from its record: "4 review comments answered on
    <branch>, not pushed." Pure."""
    state = str(e.get("state") or "")
    n, done, commits = int(e.get("n") or 0), int(e.get("done") or 0), int(e.get("commits") or 0)
    branch = str(e.get("branch") or "") or "the session's branch"
    stop = str(e.get("stop") or "").strip()
    if state == RUNNING:
        return f"Answering {_comments(n)} on {branch}."
    if state == SKIPPED:
        return stop or f"{_comments(n)} on {branch} were not answered."
    if not done:
        head = f"No review comment was answered on {branch}"
        return f"{head}. {stop}".strip() if stop else f"{head}."
    c = f"{commits} commit{'s' if commits != 1 else ''}"
    if state == STOPPED or done < n:
        head = f"{done} of {_comments(n)} answered on {branch} ({c}), not pushed"
        return f"{head}. {stop}".strip() if stop else f"{head}."
    return f"{_comments(done)} answered on {branch} ({c}), not pushed."


def answered_count(entries: list[dict[str, Any]]) -> int:
    return sum(int(e.get("done") or 0) for e in entries)


def count_words(entries: list[dict[str, Any]]) -> str:
    """The notice title's part: "4 review comments answered" ("" = no run)."""
    if not entries:
        return ""
    done = answered_count(entries)
    return f"{_comments(done)} answered" if done else "no review comment answered"


def shared_entry(e: dict[str, Any]) -> dict[str, Any]:
    """An entry as the NOTICE may carry it (it reaches the phone and every
    webhook): its words masked; a Local only session's title, branch and
    words left out entirely. Pure."""
    out = dict(e)
    out["title"] = _masked(str(e.get("title") or ""), TITLE_CHARS) or "Coding session"
    out["stop"] = _masked(str(e.get("stop") or ""), STOP_CHARS)
    out["branch"] = _masked(str(e.get("branch") or ""), 200)
    if e.get("local_only"):
        out.update(title=LOCAL_ONLY_TITLE, branch="", stop="", folder="")
    return out


def phone_line(e: dict[str, Any]) -> str:
    """One run's short line in the phone message. Pure."""
    if e.get("local_only"):
        return f"• Review comments in {LOCAL_ONLY_TITLE.lower()}: {LOCAL_ONLY_LINE}."
    return f"• {entry_words(e)}"


__all__ = [
    "DONE", "KEEP_DAYS", "LOCAL_ONLY_LINE", "LOCAL_ONLY_TITLE", "MAX_RUNS_PER_NIGHT", "NOT_CLEAN_WORDS",
    "NO_GITHUB_REMOTE", "NightAnswerRecord", "PLAN_FIRST_WORDS", "RESTARTED_WORDS", "RUNNING", "SKIPPED", "STATES",
    "STOPPED", "SWITCH_WORDS", "answered_count", "begin", "count_words", "drop", "entries_by_night", "entries_for",
    "entry_words", "finish", "folder_key_of", "forget", "get", "get_switch", "phone_line", "pick", "prune", "ready",
    "running_ids", "set_switch", "settle_orphans", "shared_entry", "skip", "switched_on", "waiting",
]
