"""22-c (R4.10 of ``docs/BUILD-OUT-PLAN-2026-11-20.md``): a failed check on a
Build › Code session's pull request is FIXED BY THE SAME TOOL.

The pull-request watch of Chat › Code (``daemon/routes/ci_watch``, v1.406.0)
now also reads every Build › Code session that opened a pull request
(``HostedSessionRecord.git_json`` with a ``pr_url``, 22-b). Its record, its
clock, its rounds, the cloud review and every refusal before a push are the
SAME code; only the session's side differs, and lives here (:class:`AppSeat`,
which ``ci_watch`` asks through ``_SEATS``):

* THE FIX is ONE hidden message to the session's own coding tool, the way
  check-again sends one (``start_turn(carry={"why": "ci", …})``: the page
  draws Iron Jarvis's quiet line, never the user's bubble). The failed runs'
  logs go with it MASKED, SCANNED and FENCED (``ci_fix.fix_note``); a log the
  scan flagged still goes (the flagged piece replaced) but its fix is never
  pushed by itself (``low_trust`` on the carry, read back from the record).
* BEFORE THE REVIEW the folder's own CONFIRMED 22-a command runs on the fix
  message (:func:`prove`, ``proof.check``): a fix whose tests still fail is
  never reviewed or pushed by itself (the reviewer cannot run tests; Chat ›
  Code's finish-record rule, v1.513.0 D4).
* WHO IS FIXED BY ITSELF: only a session on its OWN ``ij/`` branch
  (``session_git.facts_of``), only while ``ci_autofix`` is on AND the user
  said yes to ``ci_autofix_build_code`` (D-22.1; the master plan's calm note:
  it asks ONCE before automatic check fixing covers Build › Code). NEVER
  over the user's own work: a session whose copy of the folder has changes
  not committed yet, or commits since the failing head that Iron Jarvis did
  not make (``ci_watch.folder_ready``), is not fixed by itself (it waits
  :data:`HELD`, said once, and is fixed once the copy is clean and on the
  failing head; the user's own push starts a new streak). Every other
  session (one in the folder directly, or before the yes, or after a no) gets
  the failed checks said on its line with **Fix it**, an ordinary message the
  user sends (:data:`HELD` waits for it; nothing more is read from GitHub).
* BUSY: nothing is read or started while a reply runs, a card or a question
  waits, a message waits in the queue, the tool works on alone, Iron Jarvis
  checks the reply's tests or sends it back, or a press holds the session
  (:meth:`AppSeat.busy`). The push step HOLDS the session
  (``service._claim``: no message starts meanwhile) under the session's git
  lock and its folder's lock (the Commit press's own two).
* EMERGENCY STOP: nothing is read or started; a fix message running is
  stopped by ``carry_on.stop_unattended_turns`` (a carry nobody pressed); a
  review in flight by ``ci_watch.stop_all``.
* THE LINES are ``notice`` events with a ``ci`` mark (``{kind, round,
  offer?, ask?}``) in the session's own log (never streamed into a running
  reply), and the bell rows are ``build.ci_step`` / ``build.ci_done`` with
  ``surface: "build_app"``.

Never: a push from a session in the folder directly, a push to the base
branch, a force push, a merge of the pull request.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from ..harness import branches as B
from ..harness import ci_fix as CI
from . import session_git as SG
from . import store

log = logging.getLogger(__name__)

#: The carry mark's ``why`` (``lib/buildCodeCarry`` knows it).
WHY = "ci"
#: The claim the push step holds on the session ("This session is <what> —
#: try again in a moment.").
CLAIM = "saving the reviewed check fix"
#: The setting that asks once (``core/config.Config.ci_autofix_build_code``).
SETTING = "ci_autofix_build_code"
#: How many sessions one pass reads, at most.
MAX_ROWS = 200

#: What the tool is told first (it is not the user's message).
HEAD = "FROM IRON JARVIS, NOT FROM THE USER."
#: Why a held session is not fixed by itself (said on its line).
FOLDER_WORDS = "This session works in your folder directly, so Iron Jarvis does not fix them by itself."
OFF_WORDS = (
    "Fixing failed checks in Build › Code was turned off while the fix was reviewed, so nothing was "
    "pushed. The fix is in the session's copy of the folder."
)
#: v1.406.0's words, for a fix the user's own message joined.
USER_STEER_WORDS = (
    "You sent a note while the fix was being made, so Iron Jarvis did not have the fix reviewed or push "
    "it. The fix is in the session's copy of the folder: look at it, then commit and push it yourself."
)
LIMIT_WORDS = "The fix stopped at its account's limit, so nothing was reviewed or pushed."
NO_START_WORDS = "The fix could not start: {why}"
#: 22-c review: the session's copy of the folder has changes not committed
#: yet, so the fix is not started by itself (the push step commits the whole
#: copy: the user's work would be reviewed and pushed as the fix).
NOT_CLEAN_WORDS = (
    "This session has changes that are not committed yet, so Iron Jarvis did not fix them by itself: your "
    "changes would have gone out with the fix. Commit and push them first, or press Fix it."
)
#: 22-c review 3: …or commits that are not pushed yet (the user's own, since
#: the failing head): the reviewer would read them as the fix, and the push
#: step could never push it (``ci_fix.foreign_commits``).
NOT_PUSHED_WORDS = (
    "This session has commits that are not pushed yet, so Iron Jarvis did not fix them by itself: your "
    "commits would have been reviewed as part of the fix. Push them first, or press Fix it."
)
#: …or the session is not on the failing commit; or git could not say.
NOT_THERE_WORDS = ("This session is not on the commit whose checks failed, so Iron Jarvis did not fix them by "
                   "itself. Press Fix it to have them fixed.")
NOT_KNOWN_WORDS = ("Iron Jarvis could not tell whether this session holds work of yours that is not pushed yet, "
                   "so it did not fix them by itself. Press Fix it to have them fixed.")
#: The HELD line's ending for each answer of ``ci_watch.folder_ready``.
HELD_WORDS = {"changes": NOT_CLEAN_WORDS, "commits": NOT_PUSHED_WORDS, "elsewhere": NOT_THERE_WORDS,
              "unknown": NOT_KNOWN_WORDS}
#: The folder's confirmed tests were due on the fix and could not be made.
CHECK_NOT_MADE_WORDS = (
    "Iron Jarvis could not run this folder's tests on the fix, so it did not have the fix reviewed or push it. "
    "The fix is in the session's copy of the folder: look at it, then commit and push it yourself."
)

#: The tools whose vendor is one of the two reviewers (``ci_fix.pick_reviewer``
#: picks the OTHER one first).
PROVIDER_OF = {"claude-code": "claude-cli", "codex": "codex-cli"}

#: Sessions whose watch is in a state the page should read again for (its
#: next line can come by itself): in memory, written by each pass.
ACTIVE: set[str] = set()
_ACTIVE_STATES = (CI.WATCHING, CI.FIX_DUE, CI.FIXING, CI.REVIEWING)


@dataclass
class Watched:
    """One Build › Code session whose pull request is watched."""

    sid: str
    title: str
    harness: str
    #: What ``ci_fix`` reads and pushes with (``read_pr``, ``push_fix``): a
    #: branch session's own facts, or a folder session's folder and its pull
    #: request.
    facts: dict[str, str] = field(default_factory=dict)
    #: On its OWN ``ij/`` branch: the only kind that is fixed by itself.
    branch: bool = False


_PR_URL = re.compile(r"^https://[^\s/]+/\S+/pull/\d+$")


def candidates(engine: Any) -> list[Watched]:
    """Every Build › Code session that opened a pull request and is not
    archived, not merged, not discarded, not a helper, not a council's
    attempt. ONE session per pull request (two sessions in one copy of the
    folder carry the same facts: the oldest, the one that opened it, is the
    watch's; the other is never fixed too). BLOCKING; bounded."""
    from sqlalchemy import literal_column, not_, or_
    from sqlmodel import col, select

    from ..core.db import session_scope
    from .models import HostedSessionRecord

    R = HostedSessionRecord
    store.ensure_table(engine)
    with session_scope(engine) as db:
        # 22-c review: what is never watched (merged, discarded, a helper, a
        # council's attempt) is left out IN THE QUERY, before the bound, and
        # the NEWEST are read first: sessions merged in Iron Jarvis keep
        # their pull request, and after MAX_ROWS of them every newer pull
        # request went unwatched with no word.
        rows = db.exec(
            select(R)
            .where(col(R.archived_at).is_(None))
            .where(col(R.git_json).contains('"pr_url"'))
            .where(not_(col(R.git_json).contains('"merged_at"')))
            .where(not_(col(R.git_json).contains('"removed_at"')))
            .where(or_(col(R.handed_from).is_(None), col(R.handed_from) == ""))
            .where(or_(col(R.council_of).is_(None), col(R.council_of) == ""))
            .order_by(col(R.created_at).desc(), literal_column("hostedsessionrecord.rowid").desc())
            .limit(MAX_ROWS)
        ).all()
        for r in rows:
            db.expunge(r)
    rows = list(reversed(rows))  # the oldest of what was read first: the one that opened it
    out: list[Watched] = []
    seen: set[str] = set()
    for row in rows:
        rec = SG.record_of(row)
        url = str(rec.get("pr_url") or "")
        if not _PR_URL.match(url) or url in seen:
            continue
        seen.add(url)
        facts = SG.facts_of(row)
        if facts is not None:
            if facts.get("merged_at") or facts.get("removed_at"):
                continue
            out.append(Watched(str(row.id), str(row.title or ""), str(row.harness or ""), dict(facts), True))
            continue
        pr = SG.direct_pr(row)
        folder = str(row.folder or "")
        if not pr or not folder or not pr.get("branch"):
            continue
        out.append(Watched(str(row.id), str(row.title or ""), str(row.harness or ""), {
            "worktree": folder, "branch": str(pr["branch"]), "pr_url": url,
            "pr_number": str(pr.get("number") or ""), "pushed_at": str(rec.get("pushed_at") or ""),
        }, False))
    return out


def asks_once(config: Any) -> bool:
    """The yes to fixing Build › Code's checks by itself was never given or
    refused (the line's card asks it)."""
    return getattr(config, SETTING, None) is None


def may_fix(config: Any, w: Watched) -> bool:
    """Is THIS session's failed check fixed by itself? Its own ``ij/``
    branch, ``ci_autofix`` on, and the user's yes."""
    from ..daemon.routes.ci_watch import autofix_on

    return bool(w.branch and autofix_on(config) and getattr(config, SETTING, None) is True)


def fix_it_text(w: Watched, names: list[str]) -> str:
    """Fix it's message: the user's own words, sent as an ordinary message."""
    return f"Fix the failing checks on this session's pull request {w.facts.get('pr_url', '')}: " \
           f"{CI.names_words(names)}."


def _label(harness: str) -> str:
    from .words import label

    return label(harness)


def _svc(d: Any) -> Any:
    from .service import service_for

    return service_for(d.platform)


def _number(w: Watched) -> str:
    return f" (#{w.facts['pr_number']})" if w.facts.get("pr_number") else ""


class AppSeat:
    """The session's side of the watch (``ci_watch._seat``). Every method
    that writes runs on the daemon's loop unless it says BLOCKING."""

    kind = "app"

    def __init__(self, d: Any, w: Watched) -> None:
        self.d = d
        self.w = w
        self.sid = w.sid
        self._held: Any = None

    # -- the session --------------------------------------------------------
    @property
    def svc(self) -> Any:
        return _svc(self.d)

    def _row_ns(self) -> Any:
        return SimpleNamespace(id=self.sid, harness=self.w.harness)

    def busy(self) -> bool:
        """A reply, a card, a question, a waiting message, the tool working on
        alone, Iron Jarvis's own check of the reply (or its follow-up), a
        start in flight or a press holding the session. Never raises (cannot
        tell = busy)."""
        try:
            from . import check_again as CA
            from . import proof as PROOF

            svc = self.svc
            if PROOF.checking(svc, self.sid) or CA.chains(svc).get(self.sid) is not None:
                return True
            live = svc.live.get(self.sid)
            if live is None:
                return False
            if live.claim or live.starting or live.opening:
                return True
            if live.turn is not None and live.turn.running:
                return True
            return bool(live.asks or CA._queue_waiting(live) or CA._busy_alone(live, svc.clock()))
        except Exception:  # noqa: BLE001
            log.debug("could not tell whether a Code-view session is busy", exc_info=True)
            return True

    def hold(self) -> bool:
        """Hold the session (no message starts) for the push step. False when
        it could not be held (something else holds it or runs)."""
        from .service import Refused

        svc = self.svc
        live = svc._live(self._row_ns())  # noqa: SLF001
        try:
            svc._claim(live, CLAIM)  # noqa: SLF001
        except Refused:
            return False
        self._held = live
        return True

    def release(self) -> None:
        """Let the session go (only this watch's own hold: :data:`CLAIM`)."""
        self._held = None
        live = self.svc.live.get(self.sid)
        if live is not None and live.claim == CLAIM:
            live.claim = ""

    def git_locked(self, fn: Any) -> Any:
        """BLOCKING: ``fn()`` under the session's git lock and its folder's
        lock (the Commit press's own two, ``routes/build_app_git``)."""
        from ..daemon.routes.build_git import _locked
        from . import checkpoints as CK

        folder = str(self.w.facts.get("worktree") or "")
        if not folder:
            return _locked(f"app:{self.sid}", fn)
        return _locked(f"app:{self.sid}", lambda: CK.folder_locked(folder, fn))

    def row_refusal(self, config: Any) -> str:
        """BLOCKING, inside the push step's locks: why nothing may be pushed
        now ("" = it may). The session gone or archived, the setting off, or
        it no longer works on its own branch."""
        from ..daemon.routes.ci_watch import GONE_WORDS, autofix_on

        row = store.get(self.d.platform.engine, self.sid)
        if row is None or getattr(row, "archived_at", None) is not None:
            return GONE_WORDS
        if not autofix_on(config) or getattr(config, SETTING, None) is not True:
            return OFF_WORDS
        facts = SG.facts_of(row)
        if not facts or facts.get("removed_at") or facts.get("merged_at") or facts.get("branch") != self.w.facts.get(
                "branch"):
            return GONE_WORDS
        return ""

    def record_pushed(self, remote: str, pushed_at: str) -> None:
        """BLOCKING: the row's own facts say Iron Jarvis pushed (one
        transaction, onto the facts as stored now)."""
        store.merge_git(self.d.platform.engine, self.sid, {"remote": remote or None, "pushed_at": pushed_at})

    def review_session_id(self) -> str:
        from . import news as NEWS

        return NEWS.session_id_for(self.sid)

    def provider(self) -> str:
        return PROVIDER_OF.get(self.w.harness, "")

    # -- the lines ------------------------------------------------------------
    async def say(self, kind: str, words: str, *, round_: int = 0, reviewer: str = "", verdict: str = "",
                  extra: "dict[str, Any] | None" = None) -> None:
        """ONE step said: a line in the session's own log (a ``notice`` with
        ``ci``; never streamed into a running reply) and a bell row. Never
        raises; nothing is written for a session that is gone."""
        from ..core.events import EventType
        from ..daemon.routes.ci_watch import _headline
        from . import news as NEWS
        from .events import make

        svc = self.svc
        try:
            row = await asyncio.to_thread(store.get, svc.engine, self.sid)
            live = svc.live.get(self.sid)
            if row is not None and row.archived_at is None and not (
                    live is not None and live.claim == "being deleted"):
                live = svc._live(row)  # noqa: SLF001
                mark: dict[str, Any] = {"kind": kind, "round": int(round_)}
                mark.update(extra or {})
                live.log.append(make("notice", text=words, ci=mark))
        except Exception:  # noqa: BLE001 — a line never stops the watch
            log.warning("writing a pull-request line on Code-view session %s failed", self.sid, exc_info=True)
        news = kind in CI.NEWS_KINDS
        session_title = " ".join(str(self.w.title or "").split())[:120]
        payload = {
            "thread_id": self.sid, "surface": NEWS.SURFACE, "kind": kind,
            "title": _headline(kind, reviewer=reviewer, verdict=verdict),
            "body": " · ".join(b for b in (session_title, words) if b), "round": int(round_),
            "session_title": session_title,
        }
        try:
            bus = getattr(self.d.platform, "event_bus", None)
            if bus is not None:
                await bus.publish(EventType.BUILD_CI_DONE if news else EventType.BUILD_CI_STEP, payload,
                                  session_id=NEWS.session_id_for(self.sid))
        except Exception:  # noqa: BLE001 — the record stands without its row
            log.warning("announcing a pull-request step on %s failed", self.sid, exc_info=True)


# --------------------------------------------------------------------------- #
# the pass
# --------------------------------------------------------------------------- #


def _emergency(d: Any) -> bool:
    from ..daemon.routes.ci_watch import _emergency as E

    return E(d)


async def tend(d: Any, w: Watched, out: dict[str, list[str]], *, fixing: bool = True) -> None:
    """Move ONE Build › Code session's watch one step (``ci_watch.ci_pass``
    calls it under the session's own lock)."""
    from ..daemon.routes import ci_watch as W

    engine = d.platform.engine
    seat = AppSeat(d, w)
    W._SEATS[w.sid] = seat
    rec = await asyncio.to_thread(CI.ensure, engine, w.sid, w.facts)
    if not fixing:
        # ``ci_autofix`` is off: nothing is watched (the streak begins when it
        # is turned on again).
        ACTIVE.discard(w.sid)
        if rec["state"] == CI.WATCHING and rec.get("watch_since"):
            await asyncio.to_thread(CI.save, engine, w.sid, watch_since=None)
        return
    try:
        await _tend(d, w, seat, rec, out)
    finally:
        cur = await asyncio.to_thread(CI.get, engine, w.sid) or {}
        if cur.get("state") in _ACTIVE_STATES:
            ACTIVE.add(w.sid)
        else:
            ACTIVE.discard(w.sid)


async def _tend(d: Any, w: Watched, seat: AppSeat, rec: dict[str, Any], out: dict[str, list[str]]) -> None:
    from ..daemon.routes import ci_watch as W

    engine = d.platform.engine
    config = getattr(d.platform, "config", None)
    if rec["state"] == CI.WATCHING and not rec.get("watch_since"):
        await asyncio.to_thread(CI.save, engine, w.sid, watch_since=CI.later(0))
        rec = await asyncio.to_thread(CI.get, engine, w.sid) or rec
    # A push the USER made (the row's Push, a pull request opened again, or a
    # push from the session's copy while the watch rests): a new head, a new
    # streak.
    rec = await W.new_streak_if_pushed(d, w.sid, w.facts, rec)
    state = rec["state"]
    if state == CI.WATCHING:
        if seat.busy():
            return  # nothing is read from GitHub while the session works
        await W._check(d, w.sid, w.title, w.facts, rec, out, local_only=False)
        rec = await asyncio.to_thread(CI.get, engine, w.sid) or rec
        if rec["state"] == CI.FIX_DUE:
            await _due(d, w, seat, rec, out)
    elif state == CI.FIX_DUE:
        await _due(d, w, seat, rec, out)
    elif state == CI.HELD:
        # The yes came (the card, Settings or chat): the failure the line
        # named is fixed now — its pull request is read again first.
        if may_fix(config, w) and rec.get("base_sha") and not _emergency(d) and not seat.busy():
            # 22-c review: the copy of the folder must hold none of the
            # user's own work first (read locally, nothing from GitHub);
            # until it does not, the failure waits with that said once.
            why = await asyncio.to_thread(W.folder_ready, w.sid, w.facts, str(rec.get("base_sha") or ""),
                                          [str(x) for x in rec.get("own_commits") or []])
            if _emergency(d):
                return  # H-5 review: pressed while the folder was read: no HELD line, no bell row, still HELD
            if why:
                if not W.said_before(rec, not_ready_words(w, [str(x) for x in rec.get("failed") or []], why)):
                    await _hold_not_ready(w, seat, rec, why, expect=CI.HELD, rounds=int(rec.get("rounds") or 0))
                return
            if await asyncio.to_thread(CI.save, engine, w.sid, expect_state=CI.HELD, state=CI.FIX_DUE):
                rec = await asyncio.to_thread(CI.get, engine, w.sid) or rec
                await _start_fix(d, w, seat, rec, out)
    elif state in (CI.FIXING, CI.REVIEWING):
        await _after_fix(d, w, seat, rec, out)


async def _due(d: Any, w: Watched, seat: AppSeat, rec: dict[str, Any], out: dict[str, list[str]]) -> None:
    """A fix is due: started by itself (:func:`may_fix`), or HELD for the
    user's press with the failed checks said."""
    from ..daemon.routes import ci_watch as W

    engine = d.platform.engine
    config = getattr(d.platform, "config", None)
    if _emergency(d):
        return  # H-5: under Emergency stop the failure waits, unsaid, until the stop is off
    if may_fix(config, w):
        await _start_fix(d, w, seat, rec, out)
        return
    if rec.get("due_note"):
        # A round the reviewer asked for, after fixing by itself was turned
        # off: the work waits on its side branch for the user.
        await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING,
                     f"Fixing failed checks by itself was turned off, so the next round was not started. The "
                     f"fix is on the side branch {rec.get('side_branch') or 'of this session'}; nothing was pushed.")
        return
    names = [str(x) for x in rec.get("failed") or []]
    words = f"Checks failed on this session's pull request{_number(w)}: {CI.names_words(names)}."
    if not w.branch:
        words += " " + FOLDER_WORDS
    base_sha = str(rec.get("base_sha") or "")
    if not await asyncio.to_thread(CI.save, engine, w.sid, expect_state=CI.FIX_DUE, state=CI.HELD, words=words,
                                   turn_id="", due_text="", due_note="", due_low_trust="", said_sha=base_sha):
        return
    if W.said_before(rec, words):
        return  # 22-c review 5: this failure of this head was said already
    extra: dict[str, Any] = {"offer": fix_it_text(w, names)}
    if w.branch and asks_once(config):
        extra["ask"] = True
    await seat.say(CI.KIND_FAILED, words, round_=int(rec.get("rounds") or 0), extra=extra)


def not_ready_words(w: Watched, names: list[str], why: str) -> str:
    """The HELD line of a failure not fixed by itself because the session's
    copy of the folder holds the user's own work (``why``:
    ``ci_watch.folder_ready``'s answer)."""
    return (f"Checks failed on this session's pull request{_number(w)}: {CI.names_words(names)}. "
            f"{HELD_WORDS.get(why, NOT_KNOWN_WORDS)}")


async def _hold_not_ready(w: Watched, seat: AppSeat, rec: dict[str, Any], why: str, *, expect: str,
                          rounds: int) -> None:
    """The failure waits HELD for the user (Fix it, a commit, a push: the
    HELD step fixes it once the copy holds none of the user's work), said
    ONCE: a pass that finds the same reason again for the same failing head
    says nothing again (``ci_watch.said_before``)."""
    from ..daemon.routes import ci_watch as W

    engine = seat.d.platform.engine
    names = [str(x) for x in rec.get("failed") or []]
    words = not_ready_words(w, names, why)
    if not await asyncio.to_thread(CI.save, engine, w.sid, expect_state=expect, state=CI.HELD, words=words,
                                   turn_id="", rounds=rounds, due_text="", due_note="", due_low_trust="",
                                   said_sha=str(rec.get("base_sha") or "")):
        return
    if not W.said_before(rec, words):
        await seat.say(CI.KIND_FAILED, words, round_=rounds, extra={"offer": fix_it_text(w, names)})


async def _start_fix(d: Any, w: Watched, seat: AppSeat, rec: dict[str, Any], out: dict[str, list[str]]) -> None:
    from ..daemon.routes import ci_watch as W
    from . import carry_on as CO
    from .service import Refused
    from .words import BUSY, PI_STILL_WORKING, RUNNING

    engine = d.platform.engine
    platform = d.platform
    if _emergency(d) or seat.busy():
        return  # a running reply ALWAYS blocks a fix, and nothing is read meanwhile
    round_ = int(rec.get("rounds") or 0) + 1
    if round_ > CI.MAX_ROUNDS:
        await W._end(d, w.sid, w.title, CI.GAVE_UP, CI.KIND_GAVE_UP,
                     f"Iron Jarvis stopped after {CI.MAX_ROUNDS} rounds of fixes; nothing more was pushed.")
        return
    label = _label(w.harness)
    bus = getattr(platform, "event_bus", None)
    session_id = seat.review_session_id()
    revising = bool(rec.get("due_note"))
    base_sha = str(rec.get("base_sha") or "")
    own = [str(x) for x in rec.get("own_commits") or []]

    async def not_ready(why: str, expect: str) -> None:
        if revising:
            words = (f"{W.REASON_WORDS.get(why, W.NOT_KNOWN_WORDS)} The fix so far is on the side branch "
                     f"{rec.get('side_branch') or 'of this session'}; nothing was pushed.")
            if W.said_before(rec, words):  # 22-c review 5: said once for one failing head
                await asyncio.to_thread(CI.save, engine, w.sid, state=CI.ASKING, words=words, turn_id="",
                                        due_text="", due_note="", rounds=round_ - 1, said_sha=base_sha)
                return
            await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING, words, rounds=round_ - 1, said_sha=base_sha)
            return
        await _hold_not_ready(w, seat, rec, why, expect=expect, rounds=round_ - 1)

    # 22-c review: never over the user's own work (not committed, or
    # committed and not pushed: the push step commits the WHOLE copy, ``git
    # add -A``, and the reviewer reads everything since the failing head).
    # Read FIRST (locally: nothing is read from GitHub for a fix that cannot
    # start), and again after the claim.
    why = await asyncio.to_thread(W.folder_ready, w.sid, w.facts, base_sha, own)
    if _emergency(d):
        return  # H-5: pressed while the folder was read: nothing read from GitHub, nothing said
    if why:
        await not_ready(why, CI.FIX_DUE)
        return
    if revising:
        note = str(rec["due_note"])
        low = str(rec.get("due_low_trust") or "")
        text = f"{HEAD} {CI.revise_text()}\n\n{note}"
        kind = CI.KIND_FIXING
        words = (f"{label} is working on what the review found (round {round_} of {CI.MAX_ROUNDS}). The fix "
                 f"stays on the side branch {rec.get('side_branch') or ''} until a review approves it."
                 ).replace("  ", " ")
        carry_note = f"Iron Jarvis sent {label} what the review found (round {round_} of {CI.MAX_ROUNDS})."
    else:
        try:
            pr = await asyncio.to_thread(W._git_locked, w.sid, lambda: CI.read_pr(w.facts))
        except B.GitRefused:
            await asyncio.to_thread(CI.save, engine, w.sid, state=CI.WATCHING,
                                    next_check_at=CI.later(CI.POLL_FIRST_S))
            return
        if _emergency(d):
            return  # H-5: pressed while the pull request was read: its logs are not read
        if pr.state != "open" or pr.head_sha != rec.get("base_sha") or not pr.failed or not pr.settled:
            # The pull request moved on (a new push, its checks re-run): watch it.
            await asyncio.to_thread(CI.save, engine, w.sid, state=CI.WATCHING, next_check_at=None)
            return
        logs = await asyncio.to_thread(W._git_locked, w.sid, lambda: CI.failed_logs(w.facts, pr))
        names = CI.failed_names(pr)
        flagged: list[str] = []
        note = CI.fix_note(logs, event_bus=bus, session_id=session_id, flagged=flagged)
        low = flagged[0] if flagged else ""
        text = f"{HEAD} {CI.fix_text(names)}\n\n{note}"
        kind = CI.KIND_FAILED
        words = (f"Checks failed on this session's pull request{_number(w)}: {CI.names_words(names)}. {label} is "
                 f"fixing them (round {round_} of {CI.MAX_ROUNDS}); a reviewer checks the fix before anything "
                 "is pushed.")
        carry_note = f"Iron Jarvis sent {label} the failed checks to fix (round {round_} of {CI.MAX_ROUNDS})."
    if _emergency(d):
        return  # H-5: pressed while the logs were read: nothing claimed, no git, nothing said
    turn_id = "turn-ci-" + secrets.token_hex(6)
    claimed = await asyncio.to_thread(CI.save, engine, w.sid, expect_state=CI.FIX_DUE, state=CI.FIXING,
                                      turn_id=turn_id, rounds=round_, due_text="", due_note="", due_low_trust="",
                                      words=words)
    if not claimed:
        return
    carry: dict[str, Any] = {"why": WHY, "round": round_, "note": carry_note}
    if low:
        carry["low_trust"] = low[:300]

    def back_to_due() -> None:
        CI.save(engine, w.sid, state=CI.FIX_DUE, turn_id="", rounds=round_ - 1,
                due_text=CI.revise_text() if revising else "", due_note=note if revising else "",
                due_low_trust=low if revising else "")

    # 22-c review: …and AFTER the claim, right before the start (which
    # refuses a session that got busy meanwhile).
    why = await asyncio.to_thread(W.folder_ready, w.sid, w.facts, base_sha, own)
    # Read again right before the start (the user may turn it on meanwhile):
    # every start Iron Jarvis makes by itself reads it (``carry_on._start``).
    # H-5: before the not-ready line too, so nothing is said under the stop.
    if CO._emergency_stop(platform):  # noqa: SLF001
        await asyncio.to_thread(back_to_due)
        return
    if why:
        await not_ready(why, CI.FIXING)
        return
    svc = seat.svc
    if seat.busy():
        await asyncio.to_thread(back_to_due)
        return
    await seat.say(kind, words, round_=round_)
    try:
        turn = await svc.start_turn(w.sid, text, turn_id, carry=carry)
    except Refused as r:
        if r.sentence in (BUSY, RUNNING, PI_STILL_WORKING) or r.sentence.startswith("This session is "):
            await asyncio.to_thread(back_to_due)  # the user's own message won the race
            return
        await W._end(d, w.sid, w.title, CI.STOPPED, CI.KIND_STOPPED, NO_START_WORDS.format(why=r.sentence))
        return
    out["fixing"].append(w.sid)

    async def wake_when_done() -> None:
        with contextlib.suppress(Exception):
            await turn.finished.wait()
        W.wake_ci_loop()

    from ..harness.stall import keep

    with contextlib.suppress(RuntimeError):
        keep(asyncio.ensure_future(wake_when_done()))


# --------------------------------------------------------------------------- #
# after the fix message
# --------------------------------------------------------------------------- #


def read_fix(svc: Any, sid: str, turn_id: str) -> dict[str, Any]:
    """BLOCKING: what the fix message did, from the session's OWN log (the
    live one when this Iron Jarvis has it: its queue is written first): its
    events, its ``done``, whether the user wrote after it (or a note into
    it), the steps the user said no to, and the carry's low-trust reason."""
    from .events import EventLog

    live = svc.live.get(sid)
    own = live is None
    log_ = EventLog(svc.home, sid) if own else live.log
    try:
        # The WHOLE log (``read(0)``: the file is read whole either way). A
        # reply the user sent after the fix can write thousands of events; a
        # window of the newest ones lost the fix turn, and the user's own
        # work was then reviewed and pushed by itself (22-c review).
        every, _t, _d = log_.read(0)
    finally:
        if own:
            with contextlib.suppress(Exception):
                log_.close()
    every = [e for e in every if isinstance(e, dict)]
    turn_events = [e for e in every if e.get("turn") == turn_id]
    done = next((e for e in reversed(turn_events) if e.get("type") == "done"), None)
    user = next((e for e in turn_events if e.get("type") == "user"), None)
    carry = user.get("carry") if isinstance(user, dict) else None
    at = max((i for i, e in enumerate(every) if e.get("turn") == turn_id), default=-1)
    # FAILS CLOSED: the fix turn not found in the log (trimmed, unreadable)
    # reads as "the user wrote after it": nothing is pushed by itself.
    wrote_after = at < 0 or any(
        e.get("type") == "user" and (not isinstance(e.get("carry"), dict) or e["carry"].get("pressed"))
        for e in every[at + 1:])
    steered = any(isinstance(e, dict) and e.get("type") == "steer" for e in turn_events)
    denied = [str(e.get("about") or e.get("question") or "a step") for e in turn_events
              if isinstance(e, dict) and e.get("type") == "resolved"
              and str(e.get("decision") or "").startswith("deny")]
    limit = any(isinstance(e, dict) and e.get("type") == "error" and e.get("fix_kind") == "account_limit"
                for e in turn_events)
    return {
        "events": turn_events, "done": done, "ours": isinstance(carry, dict) and carry.get("why") == WHY,
        "low_trust": str(carry.get("low_trust") or "") if isinstance(carry, dict) else "",
        "wrote_after": wrote_after, "steered": steered, "denied": denied, "limit": limit,
    }


async def _after_fix(d: Any, w: Watched, seat: AppSeat, rec: dict[str, Any], out: dict[str, list[str]]) -> None:
    from ..daemon.routes import ci_watch as W

    engine = d.platform.engine
    platform = d.platform
    if seat.busy():
        return  # its fix message (or a reply the user started after it) still runs
    if _emergency(d):
        await W._end(d, w.sid, w.title, CI.STOPPED, CI.KIND_STOPPED, W.EMERGENCY_WORDS)
        return
    turn_id = str(rec.get("turn_id") or "")
    got = await asyncio.to_thread(read_fix, seat.svc, w.sid, turn_id) if turn_id else None
    done = (got or {}).get("done")
    if not got or not got["ours"] or done is None or str(done.get("stop") or "") != "completed" or got["limit"]:
        why = W.STOPPED_FIX_WORDS
        if got and got["limit"]:
            why = LIMIT_WORDS
        elif isinstance(done, dict) and str(done.get("stop") or "") == "failed":
            why = "The fix failed before it finished, so nothing was reviewed or pushed."
        await W._end(d, w.sid, w.title, CI.STOPPED, CI.KIND_STOPPED, why)
        return
    if got["wrote_after"]:
        await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING, W.USER_REPLY_WORDS)
        return
    if got["steered"]:
        await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING, USER_STEER_WORDS)
        return
    if got["denied"]:
        steps = "; ".join(dict.fromkeys(got["denied"]))
        await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING, W.DECLINED_WORDS.format(steps=steps[:400]))
        return
    if got["low_trust"]:
        await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING,
                     "The failed check's log held something that looked like an instruction, so Iron Jarvis did "
                     "not have the fix reviewed or push it by itself. The fix is in the session's copy of the "
                     "folder: look at it, then commit and push it yourself.")
        return
    reviewer, why = CI.pick_reviewer(platform, getattr(platform.config, "ci_reviewer", "auto"), seat.provider())
    if not reviewer:
        await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING,
                     why + " The fix is in the session's copy of the folder: look at it, then commit and push it "
                     "yourself.")
        return
    if not await asyncio.to_thread(CI.save, engine, w.sid, expect_state=rec["state"], state=CI.REVIEWING,
                                   reviewer=reviewer):
        return
    out["reviewing"].append(w.sid)
    # The folder's own tests, the review and the push run as ONE task (a
    # check can take minutes: the watch's other sessions go on meanwhile;
    # Emergency stop's ``ci_watch.stop_all`` cancels it wherever it is).
    W._REVIEWS[w.sid] = asyncio.create_task(_check_and_review(d, w, seat, rec, turn_id, got["events"], reviewer))


async def prove(d: Any, w: Watched, seat: AppSeat, turn_id: str, turn_events: list[dict[str, Any]]) -> str:
    """The folder's OWN tests on the fix message, the way 22-a checks every
    reply the user started (``proof.check``; a carry is never checked there):
    only a command the user said yes to for the folder runs (a folder that
    has none, or whose check is off or not yet confirmed, runs nothing and
    is asked nothing here). Returns why the fix waits for the user ("" = it
    may go on): its tests failed (the reviewer cannot run tests, the
    v1.513.0 D4 rule Chat › Code keeps with the finish record), or a check
    that was due could not be made. A check that could not RUN (no such
    program on this PC, the time limit) is "not checked", never "failed",
    and goes on, as everywhere else."""
    from ..daemon.routes import ci_watch as W
    from ..harness import night as N
    from . import proof as PROOF

    svc = seat.svc
    row = await asyncio.to_thread(store.get, svc.engine, w.sid)
    if row is None:
        return W.GONE_WORDS
    folder = str(getattr(row, "folder", "") or "")
    plan = await asyncio.to_thread(PROOF.decide, svc.engine, folder, key=SG.checkout_of(row))
    if plan.get("state") != "run":
        return ""
    svc._live(row)  # noqa: SLF001 — after a restart the session is not in memory yet
    got = await PROOF.check(svc, w.sid, turn_id, turn_events, row=row, force=True)
    record = got.record if got is not None else None
    if not isinstance(record, dict) or record.get("state") != PROOF.STATE_DONE:
        return CHECK_NOT_MADE_WORDS
    if N.finish_needs_you(record):
        return W._not_done_words(record)  # noqa: SLF001
    return ""


def _done_here(W: Any) -> None:
    """The ``_REVIEWS`` task ended before the review: out of the table, and
    the watch looks again (``_review_and_land`` does both for itself)."""
    task = asyncio.current_task()
    for sid, t in list(W._REVIEWS.items()):
        if t is task:
            W._REVIEWS.pop(sid, None)
    W.wake_ci_loop()


async def _check_and_review(d: Any, w: Watched, seat: AppSeat, rec: dict[str, Any], turn_id: str,
                            turn_events: list[dict[str, Any]], reviewer: str) -> None:
    """The fix message's tests (:func:`prove`), then the change read ONCE
    (after the tests: what they leave in the folder is part of what the
    reviewer reads and the push compares), then ``ci_watch``'s own review and
    push. Runs as the session's ``_REVIEWS`` task."""
    from ..daemon.routes import ci_watch as W
    from .check_again import final_text

    engine = d.platform.engine
    platform = d.platform
    going_on = False
    # Under the session's watch lock, as every other step of the watch (let go
    # before ``_review_and_land`` takes it again).
    async with W._lock_for(w.sid):  # noqa: SLF001
        try:
            why = await prove(d, w, seat, turn_id, turn_events)
            if _emergency(d):
                await W._end(d, w.sid, w.title, CI.STOPPED, CI.KIND_STOPPED, W.EMERGENCY_WORDS)
                return
            if why:
                await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING, why)
                return
            if seat.busy():
                # The user started a message while the tests ran: their work is
                # in the folder too, and is never pushed by itself.
                await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING, W.USER_REPLY_WORDS)
                return
            base_sha = str(rec.get("base_sha") or "")
            try:
                wt = B._live(w.facts)

                def read_change() -> "tuple[str, str, str, list[str] | None]":
                    return (CI.change_for_review(wt, base_sha), CI.change_fingerprint(wt, base_sha),
                            CI.ref_sha(wt, "HEAD"), CI.binary_changes(wt, base_sha))

                change, fingerprint, head, binaries = await asyncio.to_thread(W._git_locked, w.sid, read_change)
            except B.GitRefused as exc:
                await W._end(d, w.sid, w.title, CI.STOPPED, CI.KIND_STOPPED,
                             f"Iron Jarvis stopped fixing this pull request's checks, and nothing was pushed: {exc}")
                return
            if not change.strip():
                await W._end(d, w.sid, w.title, CI.GAVE_UP, CI.KIND_GAVE_UP, W.NO_CHANGE_WORDS)
                return
            if binaries is None or binaries:
                files = ", ".join(binaries[:5]) if binaries else "git could not tell which files are text"
                await W._end(d, w.sid, w.title, CI.ASKING, CI.KIND_ASKING, CI.BINARY_WORDS.format(files=files))
                return
            going_on = True
        except asyncio.CancelledError:
            # Emergency stop (or a delete) while the tests ran or the change was
            # read: the watch rests stopped under Emergency stop; nothing was
            # reviewed or pushed.
            if _emergency(d):
                with contextlib.suppress(BaseException):
                    cur = await asyncio.shield(asyncio.to_thread(CI.get, engine, w.sid)) or {}
                    if cur.get("state") == CI.REVIEWING:
                        await asyncio.shield(W._end(d, w.sid, w.title, CI.STOPPED, CI.KIND_STOPPED,
                                                    W.EMERGENCY_WORDS))
            raise
        except Exception as exc:  # noqa: BLE001 — the watch rests, said once
            log.warning("checking the check fix on %s failed", w.sid, exc_info=True)
            from ..core.failures import plain_failure

            with contextlib.suppress(Exception):
                await W._end(d, w.sid, w.title, CI.GAVE_UP, CI.KIND_GAVE_UP, plain_failure(
                    "Something went wrong while the fix was checked, so nothing was reviewed or pushed.", exc))
            return
        finally:
            if not going_on:
                _done_here(W)
    request = (CI.fix_text(rec.get("failed") or []) + " The checks ran on GitHub; the fix must make them "
               "pass without breaking anything else.")
    task = CI.review_task(request, final_text(turn_events), change,
                          event_bus=getattr(platform, "event_bus", None), session_id=seat.review_session_id())
    job = W.ReviewJob(thread_id=w.sid, folder=str(wt), provider=reviewer, task=task, base_sha=base_sha,
                      fingerprint=fingerprint, head=head)
    # ``_review_and_land`` takes the session's watch lock, says the verdict,
    # pushes, and takes itself out of ``_REVIEWS`` (it is this same task).
    await W._review_and_land(d, w.sid, w.title, w.facts, job)


# --------------------------------------------------------------------------- #
# the page and the row
# --------------------------------------------------------------------------- #


def view_facts(platform: Any, sid: str) -> dict[str, Any]:
    """The session view's two facts (in memory, no read): ``ci_watching`` (the
    page reads the session again while it holds: the watch's next line can
    come by itself) and ``ci_unset`` (the yes to fixing by itself was never
    given: the newest failed-checks line asks it)."""
    from ..daemon.routes.ci_watch import autofix_on

    config = getattr(platform, "config", None)
    return {"ci_watching": sid in ACTIVE, "ci_unset": bool(autofix_on(config) and asks_once(config))}


def forget(engine: Any, sid: str) -> None:
    """BLOCKING: a deleted session's watch goes with it."""
    from ..daemon.routes import ci_watch as W

    ACTIVE.discard(sid)
    W._SEATS.pop(sid, None)
    # A review in flight goes too (it would use the user's plan for nothing:
    # the push step refuses a session that is gone). Thread-safe.
    task = W._REVIEWS.get(sid)
    if task is not None and not task.done():
        with contextlib.suppress(Exception):
            task.get_loop().call_soon_threadsafe(task.cancel)
    with contextlib.suppress(Exception):
        CI.forget(engine, sid)


__all__ = [
    "ACTIVE", "AppSeat", "CLAIM", "HELD_WORDS", "NOT_CLEAN_WORDS", "NOT_PUSHED_WORDS", "SETTING", "WHY", "Watched",
    "asks_once", "candidates", "fix_it_text", "forget", "may_fix", "not_ready_words", "read_fix", "tend",
    "view_facts",
]
