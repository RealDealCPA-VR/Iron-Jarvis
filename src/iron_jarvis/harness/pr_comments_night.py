"""REVIEW COMMENTS ANSWERED WHILE YOU SLEEP: THE RECORD (next leaps 26-d,
master plan R4.34; the pass is ``daemon/routes/night_comments``, the answering
itself is 26-b's ``routes/ci_watch.answer_each``).

* THE SWITCH — "Answer review comments overnight", one per folder, OFF until
  the user turns it on (``GithubWatchRecord.answer_comments``, beside 26-c's
  "Queue issues labelled jarvis"; :func:`set_switch`, :func:`switched_on`).
* WHICH COMMENTS — a coding session in a switched-on folder whose pull request
  has comments that are NEW, ticked by default, and never tried overnight
  before (:func:`ready`, ``PrCommentRecord.night_tried_at``): a comment whose
  overnight answer stopped is never tried again by itself, it waits for the
  user's press. 26-d review: only from someone with write access (D-26.3) —
  the repository's owner, or a member or collaborator whose role GitHub says
  is admin, maintain or write (:func:`can_write`, read once per author with
  the user's own ``gh``); everyone else waits for the user's own tick.
* ONE RUN PER SESSION PER NIGHT — :class:`NightAnswerRecord`, begun in ONE
  transaction (:func:`begin`): a session that already had a run tonight that
  did not finish (stopped, skipped, still running) gets no second one that
  night. A run that finished leaves room for comments that came later, up to
  :data:`MAX_PER_NIGHT` comments a session a night, all its runs together.
* THE MORNING — each run is one entry of that night's Last night summary
  ("4 review comments answered on <branch>, not pushed"), read off these
  records (:func:`entries_by_night`, :func:`entry_words`); a Local only
  session is named only as one in anything that may leave the PC
  (:func:`shared_entry`). NOTHING is pushed or posted overnight: the Push and
  reply card waits for the user's one press (D-26.1). Nothing is ever written
  on an issue (D-26.4).
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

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
#: 26-d review: the comments one session's runs may take in one night, all
#: its runs together (the chat card says "at most 20 a night per session").
MAX_PER_NIGHT = 20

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
#: 26-d review: a turn on a model billed per use with no room left under the
#: user's pay-per-use limit (a night task's own rule, ``night.PAY_USED_UP``).
PAY_WORDS = ("The session's model is billed per use, and your pay-per-use limit has no room left (Settings › "
             "Models › Model team), so Iron Jarvis did not answer its review comments by itself.")

#: 26-d review: how long a folder's "has changes" reading is kept for
#: :func:`waiting` (the desktop asks every 15 seconds; git is asked at most
#: this often per folder).
CLEAN_SEEN_S = 900.0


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

#: ``{worktree: (monotonic time read, clean)}`` — :func:`_clean_seen`.
_CLEAN: dict[str, tuple[float, bool]] = {}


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


class SwitchChanged(Exception):
    """The folder's switch is no longer what the caller read
    (:func:`set_switch`'s ``expect``): nothing was written."""


def set_switch(engine: Any, folder: str, on: bool, *, expect: "bool | None" = None) -> dict[str, Any]:
    """Turn the folder's switch on or off (its issues switch is left as it
    is). Returns the folder's ``watch_view``. 26-d review: ``expect`` — write
    only while the switch is still that (read and written under one lock, in
    one transaction), else :class:`SwitchChanged`. BLOCKING."""
    from . import github_issues as GI

    key = GI._folder_key(folder)  # noqa: SLF001 — the one folder key
    if not key:
        raise GI.IssueRefused("Say which folder.", 400)
    with GI._LOCK, session_scope(engine) as db:  # noqa: SLF001 — the record's own lock
        row = db.get(GI.GithubWatchRecord, key)
        if expect is not None and bool(row is not None and row.answer_comments) != bool(expect):
            raise SwitchChanged(folder)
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


def pick(listing: list[dict[str, Any]], pr_url: str, *, limit: int = MAX_PER_NIGHT,
         can_write: "Callable[[str], bool] | None" = None) -> list[dict[str, Any]]:
    """The comments of THIS pull request a run takes, oldest first, at most
    ``pr_comments.MAX_ANSWER`` and ``limit`` (26-d review: what is left of
    the session's night, :func:`left_tonight`). 26-d review: with
    ``can_write`` (:func:`can_write`), a member's or a collaborator's
    comment only when GitHub says its author can write to the repository —
    GitHub's "member" is any member of the owning organisation and a
    "collaborator" may only read; the owner's always. Pure, apart from what
    ``can_write`` reads."""
    from . import pr_comments as PC

    rows = [r for r in listing if str(r.get("pr_url") or "") == str(pr_url or "") and ready(r)]
    if can_write is not None:
        rows = [r for r in rows if str(r.get("author_kind") or "") == "owner"
                or can_write(str(r.get("author") or ""))]
    return rows[: max(0, min(PC.MAX_ANSWER, int(limit)))]


# --------------------------------------------------------------------------- #
# who can write (D-26.3), read from GitHub
# --------------------------------------------------------------------------- #

#: 26-d review: the roles that can write to a repository (``gh api
#: repos/<o>/<r>/collaborators/<login>/permission``'s ``role_name``).
WRITE_ROLES = frozenset({"admin", "maintain", "write"})
#: An author's role is read once in this long; one that could not be read
#: is asked again after :data:`ROLE_RETRY_S` (it is never taken meanwhile).
ROLE_KEPT_S = 6 * 3600.0
ROLE_RETRY_S = 600.0
#: A GitHub login, as GitHub allows it (anything else is never sent to ``gh``).
_LOGIN_OK = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_ROLE_LOCK = threading.Lock()
#: ``{(repository, login): (monotonic time it is kept until, can write)}``.
_ROLES: dict[tuple[str, str], tuple[float, bool]] = {}


def _role_key(pr_url: str, login: str) -> "tuple[str, str] | None":
    from . import pr_comments as PC

    ref = PC.pr_ref(pr_url)
    if ref is None or not _LOGIN_OK.match(str(login or "")):
        return None
    return f"{ref.host}/{ref.owner}/{ref.repo}".lower(), str(login).lower()


def role_known(pr_url: str, login: str, now: "float | None" = None) -> "bool | None":
    """What was last read of ``login``'s write access (None = not read, or
    no longer kept). Reads nothing. Never raises."""
    key = _role_key(pr_url, login)
    if key is None:
        return False
    at = time.monotonic() if now is None else now
    with _ROLE_LOCK:
        seen = _ROLES.get(key)
    return seen[1] if seen is not None and at < seen[0] else None


def can_write(facts: dict[str, Any], pr_url: str, login: str, now: "float | None" = None) -> bool:
    """Can ``login`` write to the repository of the session's OWN pull
    request (D-26.3)? Read with the user's own ``gh`` (one bounded read, kept
    :data:`ROLE_KEPT_S`): admin, maintain or write. False when it cannot be
    read (the comment waits for the user's tick). BLOCKING; never raises."""
    from . import branches as B
    from . import pr_comments as PC

    key = _role_key(pr_url, login)
    if key is None:
        return False
    at = time.monotonic() if now is None else now
    known = role_known(pr_url, login, at)
    if known is not None:
        return known
    ok, kept = False, ROLE_RETRY_S
    try:
        ref = PC.pr_ref(pr_url)
        out = PC._api(ref, f"repos/{ref.owner}/{ref.repo}/collaborators/{login}/permission",  # noqa: SLF001
                      B._live(facts))  # noqa: SLF001
        data = json.loads(out or "{}")
        if isinstance(data, dict):
            role = str(data.get("role_name") or data.get("permission") or "").strip().lower()
            ok, kept = role in WRITE_ROLES, ROLE_KEPT_S
    except Exception:  # noqa: BLE001 — not read: not taken, asked again later
        log.debug("reading a reviewer's role failed", exc_info=True)
    with _ROLE_LOCK:
        _ROLES[key] = (at + kept, ok)
    return ok


def left_out(setup: dict[str, Any], ci_rec: "dict[str, Any] | None") -> bool:
    """26-d review: a session whose comments are NEVER answered overnight,
    passed over in silence — the ONE rule the pass (``answers_pass``) and
    :func:`waiting` both read: no pull request; merged from Iron Jarvis, or
    merged or closed on GitHub (the checks watch's ``comments_done``), or
    its comments no longer read after the quiet days; its folder thrown
    away; or a council's hidden host. Pure."""
    from . import pr_comments as PC
    from .branches import facts_of
    from .council_hosts import host_of

    facts = facts_of(setup) or {}
    if not facts.get("pr_url") or facts.get("merged_at") or facts.get("removed_at"):
        return True
    if host_of(setup) is not None:
        return True
    done = str((ci_rec or {}).get("comments_done") or "")
    return done in (PC.DONE_MERGED, PC.DONE_CLOSED, PC.DONE_QUIET)


def _clean_seen(facts: dict[str, Any], now: "float | None" = None) -> bool:
    """Is the session's folder free of changes not committed yet (a run
    there would be skipped in words)? Read with git at most once per
    :data:`CLEAN_SEEN_S` per folder. True when git cannot say (the pass then
    says why, once). BLOCKING; never raises."""
    import time

    from .branches import _g

    wt = str(facts.get("worktree") or "")
    if not wt:
        return True
    at = time.monotonic() if now is None else now
    seen = _CLEAN.get(wt)
    if seen is not None and at - seen[0] < CLEAN_SEEN_S:
        return seen[1]
    try:
        got = _g(["status", "--porcelain", "--untracked-files=normal"], wt, reads=True)
        clean = (not (got.out or "").strip()) if got.ok else True
    except Exception:  # noqa: BLE001
        clean = True
    _CLEAN[wt] = (at, clean)
    return clean


def waiting(engine: Any, config: Any = None, now: "datetime | None" = None) -> bool:
    """Is any comment an overnight run would take waiting in a switched-on
    folder (``night.awake_needed``)? 26-d review: by the pass's own rules —
    the comment is this pull request's and ready (:func:`ready`), the session
    is not :func:`left_out`, not set to plan first, may begin a run tonight
    (:func:`may_begin`, with ``config``) and its folder has no changes. A
    session busy for a moment (a reply, a check fix, its own night task, the
    boot's resume pass) still counts: the pass takes it later. Review round 4:
    a session whose reply waits on its account (``night.reply_waits_on_account``,
    the pass's own rule) does not — the PC is not held awake for it.
    BLOCKING; never raises."""
    try:
        folders = switched_on(engine)
        if not folders:
            return False
        from ..core.models import ChatThreadRecord
        from . import ci_fix as CI
        from . import night as N
        from . import pr_comments as PC
        from .branches import facts_of
        from .sessions import MODE_PLAN, _messages, _setup

        found: list[tuple[str, dict[str, Any], set[str]]] = []
        with session_scope(engine) as db:
            rows = db.exec(
                select(PC.PrCommentRecord.thread_id, PC.PrCommentRecord.pr_url, PC.PrCommentRecord.author,
                       PC.PrCommentRecord.author_kind).where(
                    PC.PrCommentRecord.state == PC.NEW,
                    PC.PrCommentRecord.author_kind.in_(list(PC.TICKED)),  # type: ignore[attr-defined]
                    PC.PrCommentRecord.night_tried_at.is_(None),  # type: ignore[union-attr]
                ).distinct().limit(200)
            ).all()
            urls: dict[str, set[str]] = {}
            for tid, url, author, kind in rows:
                # 26-d review: an author the pass found cannot write is never
                # taken (what is not read yet still counts: the pass reads it).
                if str(kind or "") != "owner" and role_known(str(url or ""), str(author or "")) is False:
                    continue
                urls.setdefault(str(tid), set()).add(str(url or ""))
            for tid, pr_urls in urls.items():
                thread = db.get(ChatThreadRecord, tid)
                if thread is None or getattr(thread, "archived_at", None):
                    continue
                setup = _setup(thread)
                if folder_key_of(setup) not in folders:
                    continue
                messages = _messages(thread) if setup.get("account_limit") and not setup.get("account_wait") else []
                if N.reply_waits_on_account(setup, messages):
                    continue  # round 4: the pass passes it over until the reply is carried on
                found.append((tid, setup, pr_urls))
        night = tonight(config, now) if config is not None else ""
        for tid, setup, pr_urls in found:
            facts = facts_of(setup) or {}
            if str(facts.get("pr_url") or "") not in pr_urls or setup.get("mode") == MODE_PLAN:
                continue
            if left_out(setup, CI.get(engine, tid)):
                continue
            if night and not may_begin(engine, night, tid):
                continue
            if not _clean_seen(facts):
                continue
            return True
        return False
    except Exception:  # noqa: BLE001 — unreadable: nothing to keep awake for
        return False


def tonight(config: Any, now: "datetime | None" = None) -> str:
    """The night the next overnight run would belong to: the open window's,
    else the one that opens next (``night_morning.night_key``). Never
    raises ("" when the window cannot be read)."""
    try:
        from .night import now_local, window_of
        from .night_morning import night_key
        from .night_window import next_start

        at = now or now_local()
        start, end = window_of(config)
        return night_key(next_start(at, start, end) or at, start, end)
    except Exception:  # noqa: BLE001
        return ""


# --------------------------------------------------------------------------- #
# the runs
# --------------------------------------------------------------------------- #


def _left(db: Any, night: str, thread_id: str) -> int:
    """How many comments this session's run may still take on night
    ``night``: 0 when it had a run that night that did not finish, or
    :data:`MAX_RUNS_PER_NIGHT` runs; else :data:`MAX_PER_NIGHT` less the
    comments its runs that night already took."""
    had = db.exec(
        select(NightAnswerRecord.state, NightAnswerRecord.n).where(
            NightAnswerRecord.night == str(night), NightAnswerRecord.thread_id == str(thread_id),
        )
    ).all()
    if any(str(s) != DONE for s, _n in had) or len(had) >= MAX_RUNS_PER_NIGHT:
        return 0
    return max(0, MAX_PER_NIGHT - sum(int(n or 0) for _s, n in had))


def _may_begin(db: Any, night: str, thread_id: str) -> bool:
    return _left(db, night, thread_id) > 0


def may_begin(engine: Any, night: str, thread_id: str) -> bool:
    """Would :func:`begin` give this session a run on night ``night`` (the
    same rule, read only)? BLOCKING."""
    with session_scope(engine) as db:
        return _may_begin(db, night, thread_id)


def left_tonight(engine: Any, night: str, thread_id: str) -> int:
    """26-d review: how many comments a run of this session may take on night
    ``night`` (the rule :func:`begin` checks again, read only). BLOCKING."""
    with session_scope(engine) as db:
        return _left(db, night, thread_id)


def begin(engine: Any, *, night: str, thread_id: str, folder: str, branch: str, title: str, local_only: bool,
          n: int, at: "datetime | None" = None) -> str:
    """Begin a session's overnight run, read and written in ONE transaction
    under one lock: "" (no run) when this session already had a run tonight
    that did not finish, or :data:`MAX_RUNS_PER_NIGHT` runs, or (26-d review)
    its ``n`` comments would pass :data:`MAX_PER_NIGHT` for the night.
    Returns its id. BLOCKING."""
    with _LOCK, session_scope(engine) as db:
        if int(n) < 1 or int(n) > _left(db, night, thread_id):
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
    <branch>, not pushed." 26-d review: "pushed since" once the branch was
    pushed after the run ended (``pushed_since``, read live by
    ``routes/night.summaries_view``; the notice is made before any push).
    Pure."""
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
    pushed = "pushed since" if e.get("pushed_since") else "not pushed"
    if state == STOPPED or done < n:
        head = f"{done} of {_comments(n)} answered on {branch} ({c}), {pushed}"
        return f"{head}. {stop}".strip() if stop else f"{head}."
    return f"{_comments(done)} answered on {branch} ({c}), {pushed}."


def replies_waiting(engine: Any, run_ids: "list[str]") -> dict[str, int]:
    """26-d review: for each run, how many of the comments IT answered still
    have a reply not posted (the Push and reply card waits for them): the
    session's comments whose overnight turn started inside the run's own
    time, answered (with a change or none), with a drafted reply and no
    ``reply_posted_at``. Read from the records, never from "pushed".
    BLOCKING; never raises."""
    from . import pr_comments as PC

    out: dict[str, int] = {}
    try:
        with session_scope(engine) as db:
            for rid in dict.fromkeys(str(r) for r in run_ids if r):
                rec = db.get(NightAnswerRecord, rid)
                if rec is None:
                    continue
                lo = _naive(rec.started_at)
                hi = _naive(rec.ended_at) if rec.ended_at is not None else None
                rows = db.exec(select(PC.PrCommentRecord).where(
                    PC.PrCommentRecord.thread_id == rec.thread_id,
                    PC.PrCommentRecord.night_tried_at.is_not(None),  # type: ignore[union-attr]
                )).all()
                n = 0
                for r in rows:
                    tried = _naive(r.night_tried_at)  # type: ignore[arg-type]
                    if tried < lo or (hi is not None and tried > hi):
                        continue
                    if r.state in (PC.ANSWERED, PC.UNCHANGED) and r.reply_draft and r.reply_posted_at is None:
                        n += 1
                out[rid] = n
    except Exception:  # noqa: BLE001 — the list stands without it
        log.warning("the replies waiting from overnight runs could not be read", exc_info=True)
    return out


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
    "CLEAN_SEEN_S", "DONE", "KEEP_DAYS", "LOCAL_ONLY_LINE", "LOCAL_ONLY_TITLE", "MAX_PER_NIGHT", "MAX_RUNS_PER_NIGHT",
    "NOT_CLEAN_WORDS", "NO_GITHUB_REMOTE", "NightAnswerRecord", "PAY_WORDS", "PLAN_FIRST_WORDS", "RESTARTED_WORDS",
    "ROLE_KEPT_S", "ROLE_RETRY_S", "RUNNING", "SKIPPED", "STATES", "STOPPED", "SWITCH_WORDS", "SwitchChanged",
    "WRITE_ROLES", "answered_count", "begin", "can_write", "count_words", "drop", "entries_by_night", "entries_for",
    "entry_words", "finish", "folder_key_of", "forget", "get", "get_switch", "left_out", "left_tonight",
    "may_begin", "phone_line", "pick", "prune", "ready", "replies_waiting", "role_known", "running_ids",
    "set_switch", "settle_orphans", "shared_entry", "skip", "switched_on", "tonight", "waiting",
]
