"""SETTLE IT — the routes and the run (25-b, R4.11 of
``docs/BUILD-OUT-PLAN-2026-11-20.md``; idea 25 of
``docs/next-leaps/06-coding-proof-council-board-landing.md``). The git and the
words live in ``harness/landing`` (``settle_*``). Registered by
``routes/night.register``.

A Last night row whose branch would clash with the base ("Merging would clash
in a.py.") gets **Settle it**. One press:

1. The press names the row's ``settle_id`` (the preview's consent: the task,
   its head, the base and its commit, the command run after). The preview is
   read again; a press whose id differs is refused ("changed since you
   looked") with nothing changed, and so is one while Emergency stop is on,
   while the session is busy, or while another settle of it runs (one
   transaction: ``landing.claim_settle``). Answers 202 with the record.
   26-d review round 5: and one while a reply of the session waits to be
   carried on (``build.reply_waits``, :data:`REPLY_WAITS_WORDS`), before the
   hold, the claim or any git; the run looks again under the hold before its
   merge begins (nothing begun, no line), and the start stays the authority
   (:data:`REPLY_WAITS_AT_START`).
2. In the TASK'S OWN COPY, under the session's git lock: the head kept under
   ``refs/ironjarvis/settle/<task>/before``, then ``git merge --no-commit
   --no-ff <base commit>`` (``landing.settle_begin``).
3. A HIDDEN TURN of the task's session (``start_build_turn(started_by=
   night.BY_SETTLE)``: the guarded posture of a check fix, listed for
   Emergency stop) with a note naming the clashing files and the base's
   commit subjects, all FENCED as outside data (a flagged piece starts the
   turn at low trust, and a low-trust turn is never committed).
4. After the turn, with the session HELD: the turn must have ended cleanly, at
   full trust, with no step declined and nothing the user wrote meanwhile, its
   own finish check not saying "not done"; the merge still the one started,
   nothing unmerged and no clash mark left (``landing.settle_check``).
5. The TESTS: the folder's command, run by Iron Jarvis itself in the copy
   (the main folder's environment), killed at once by Emergency stop or
   closing; with no command, the turn's own finish check must say its tests
   passed.
6. The REVIEW: the team's Review member when the finish check ran one, else
   ``ci_watch.REVIEWER`` with ``ci_fix.pick_reviewer`` (never under Local
   only); it reads what the tests ran on (``ci_fix.change_fingerprint``).
7. Approved and passing: Iron Jarvis commits the merge on the task's own
   branch (``landing.settle_commit``: the screened commit, "Merge <base> into
   <branch>", only while the copy is exactly what was tested and read).
   Anything else: the branch goes back to its recorded head byte for byte
   (``landing.settle_put_back``; every file changed in the copy is kept in
   the trash first) and the row says why. When the user wrote to the session
   meanwhile, the merge is LEFT for them, untouched.

Nothing touches the base. Nothing is pushed. Iron Jarvis closing, or Emergency
stop, puts the branch back; a settle a closed Iron Jarvis left running is put
back on the next read of the preview (:func:`settle_stale`) ONLY while a
merge of the same base commit is still under way on the same head (or no merge
in a clean copy) and the user wrote nothing since, every changed file kept in
the trash first (files changed by hand inside that merge are reset, never
lost); a commit, a merge taken back and the copy changed, a merge of a newer
base or another branch, or the user's words leave it as it is, and the row
says so. A merge of the SAME base commit the user started again by hand cannot
be told from Iron Jarvis's: it is put back too, its files kept in the trash.

* ``POST /build/night/summaries/{night}/settle {task_id, settle_id}``
* ``GET /build/night/settle/{id}`` — one settle's record.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core.ids import new_id, utcnow
from ...harness import branches as B
from ...harness import landing as L
from ...harness import sessions as S

log = logging.getLogger(__name__)

NO_SUCH_SETTLE = "There is no such settle."
NOT_A_CLASH = "That task does not clash with {base} now, so there is nothing to settle."
NOT_IN_PREVIEW = "That task is not on this night's list now, so nothing was settled. Look again."
ALREADY = "Iron Jarvis is already settling this task's clash."
SESSION_BUSY = (
    "{title} is still answering (or busy with another git action), so nothing was settled. Wait for it, or stop "
    "it, then press Settle it again."
)
#: 26-d review round 5: a press while a reply of the session waits to be
#: carried on (``build.reply_waits``: a wait armed for its account's reset, a
#: card only the person's press carries on, a reply a restart cut off).
#: Refused before the hold, the claim or any git; the settle's own run looks
#: again, under the hold, before its merge begins, and ends in these words.
REPLY_WAITS_WORDS = (
    "{title} has a reply waiting to be carried on, so nothing was settled. Once it has been carried on, or once "
    "you send a message there, press Settle it again."
)
#: ...and should the start itself refuse (inside its own hold, the authority):
#: the merge is put back in these words (never "until then": the settle is
#: not tried again by itself).
REPLY_WAITS_AT_START = "A reply in this session is waiting to be carried on, so the settling reply did not start."

#: The run's endings, in words ({why} is one sentence; the tail says where
#: the branch is).
PUT_BACK = "Not settled: {why} Its branch is back as it was."
EMERGENCY_WORDS = "Emergency stop was turned on, so Iron Jarvis stopped settling the clash."
CLOSING_WORDS = "Iron Jarvis closed while it settled the clash."
STALE_WORDS = "Iron Jarvis closed while it settled the clash."
#: A settle a closed Iron Jarvis left, whose copy moved on since (or the user
#: wrote to the session since): the copy is LEFT as it is ({why} is a clause).
STALE_LEFT_WORDS = (
    "Not settled: Iron Jarvis closed while it settled the clash, and {why}, so Iron Jarvis left the task's copy "
    "as it is. Look at it before you go on."
)
WROTE_SINCE = "you wrote to the session since"
#: Said after a put-back that kept files (every changed file is copied there first).
TRASH_WORDS = " The files changed in its copy are kept in the trash: {trash}"
STOPPED_TURN_WORDS = "The settling reply stopped before it finished."
LOW_TRUST_WORDS = "The settling reply read something flagged and went to low trust."
NOT_DONE_WORDS = "The settling reply's own check says it is not finished."
LOCAL_ONLY_WORDS = "This session is Local only, so no reviewer in the cloud may read the result."
NO_TESTS_WORDS = "No tests ran after settling it, so Iron Jarvis cannot tell that it works."
LEFT_WORDS = (
    "You wrote to the session while Iron Jarvis settled its clash, so Iron Jarvis stopped and did not commit "
    "the merge: it is in the task's copy for you to finish, or to take back with git merge --abort."
)

#: How often a running settle's test looks at Emergency stop.
LOOK_S = L.LOOK_S
#: The longest a settle waits to read its session on the cancelled path.
READ_S = 10.0


@dataclass
class SettleRun:
    """One running settle in THIS process."""

    record_id: str
    thread_id: str
    #: The base's commit the merge brings in (a file equal to it is git's, not a change to keep).
    base_sha: str = ""
    stop: threading.Event = field(default_factory=threading.Event)
    review: "asyncio.Task[Any] | None" = None
    loop: "asyncio.AbstractEventLoop | None" = None


#: The settles running in this process, by record id.
_ACTIVE: dict[str, SettleRun] = {}
_GUARD = threading.Lock()
#: Strong references to the background runs.
_TASKS: set["asyncio.Task[Any]"] = set()


class SettleBody(BaseModel):
    task_id: str = Field(default="", max_length=120)
    settle_id: str = Field(default="", max_length=80)


def stop_all() -> list[str]:
    """Emergency stop, or Iron Jarvis closing: every running settle stops (its
    test is killed, a review in flight is cancelled) and puts its branch back.
    Thread-safe; never raises. Returns ``settle:<id>`` for each."""
    with _GUARD:
        runs = list(_ACTIVE.values())
    out: list[str] = []
    for run in runs:
        run.stop.set()
        task = run.review
        try:
            if task is not None and not task.done() and run.loop is not None:
                run.loop.call_soon_threadsafe(task.cancel)
        except Exception:  # noqa: BLE001 — its stop switch is set
            log.debug("a settle's review could not be cancelled", exc_info=True)
        out.append(f"settle:{run.record_id}")
    return out


def _active_threads() -> set[str]:
    with _GUARD:
        return {r.thread_id for r in _ACTIVE.values()}


def _emergency(d: Any) -> bool:
    from ...agents.orchestrator import emergency_stop_on

    try:
        return bool(emergency_stop_on(getattr(d.platform, "config", None)))
    except Exception:  # noqa: BLE001 — unreadable: carry on as off
        return False


def _busy(d: Any, thread_id: str) -> bool:
    from .build import _COMPACTING, _STARTING, _running_turn
    from .build_git import _GIT_ACTING

    return bool(thread_id in _STARTING or thread_id in _COMPACTING or thread_id in _GIT_ACTING
                or _running_turn(d, thread_id))


async def _reply_waits(d: Any, thread_id: str) -> bool:
    """26-d review round 5: does a reply of the session wait to be carried on
    (``build.reply_waits``, the start gate's own rule)? Off the loop."""
    from .build import reply_waits

    return bool(await asyncio.to_thread(reply_waits, d, thread_id))


def _hold(thread_id: str) -> None:
    from .build import _STARTING
    from .build_git import _GIT_ACTING

    _STARTING.add(thread_id)
    _GIT_ACTING.add(thread_id)


def _release(thread_id: str) -> None:
    from .build import _STARTING
    from .build_git import _GIT_ACTING

    _GIT_ACTING.discard(thread_id)
    _STARTING.discard(thread_id)


def _locked(thread_id: str, fn: Any) -> Any:
    from .build_git import _locked as locked

    return locked(thread_id, fn)


async def _say(d: Any, thread_id: str, kind: str, words: str) -> None:
    """Iron Jarvis's own line on the session (``settle: {kind}``). No bell:
    the row says how it ended. Never raises."""
    line = {"role": "assistant", "content": words, "settle": {"kind": kind}}
    try:
        await asyncio.to_thread(S.append_lines, d.platform.engine, thread_id, [line], title_from_first=False)
    except Exception:  # noqa: BLE001 — the record stands without its line
        log.warning("writing a settle line on %s failed", thread_id, exc_info=True)


# --------------------------------------------------------------------------- #
# the press
# --------------------------------------------------------------------------- #


def _find(fresh: dict[str, Any], task_id: str) -> "tuple[dict[str, Any] | None, dict[str, Any] | None]":
    for land in fresh.get("landings") or []:
        for step in land.get("steps") or []:
            if str(step.get("task_id") or "") == task_id:
                return land, step
    return None, None


async def settle(d: Any, night: str, task_id: str, sid: str) -> Any:
    """POST …/settle: see the module's words. On the loop: the claims; off
    it: every read and write."""
    from . import night_land as NL

    engine = d.platform.engine
    if _emergency(d):
        return JSONResponse(status_code=409, content={"detail": L.SETTLE_EMERGENCY_ON})
    await settle_stale(d, night)
    newest = L.newest_settles(await asyncio.to_thread(L.settles_for_night, engine, night)).get(task_id)
    if newest is not None and newest.state == L.SETTLE_RUNNING:
        return JSONResponse(status_code=409, content={"detail": ALREADY})
    fresh = await asyncio.to_thread(NL.preview_view, engine, night)
    if fresh is None:
        return JSONResponse(status_code=404, content={"detail": NL.NO_SUMMARY})
    land, step = _find(fresh, task_id)
    if land is None or step is None:
        return JSONResponse(status_code=409, content={"detail": NOT_IN_PREVIEW, "preview": fresh})
    base = str(land.get("base") or "your branch")
    if not step.get("clash"):
        return JSONResponse(status_code=409, content={"detail": NOT_A_CLASH.format(base=base), "preview": fresh})
    if not sid or step.get("settle_id") != sid:
        return JSONResponse(status_code=409, content={"detail": L.SETTLE_CHANGED.format(base=base),
                                                      "preview": fresh})
    thread_id = str(step.get("thread_id") or "")
    title = L._quote(str(step.get("title") or "The task"))

    def taken() -> "JSONResponse | None":
        if thread_id in _active_threads():
            return JSONResponse(status_code=409, content={"detail": ALREADY})
        if _busy(d, thread_id):
            return JSONResponse(status_code=409, content={"detail": SESSION_BUSY.format(title=title)})
        return None

    no = taken()
    if no is not None:
        return no
    # 26-d review round 5: a reply of the session still to be carried on
    # comes first — refused before the hold, the claim or anything is written
    # (H-17: the preview's read-only `git merge-tree` has run above; the run
    # looks again under the hold before its merge; the start refuses it too).
    if await _reply_waits(d, thread_id):
        return JSONResponse(status_code=409, content={"detail": REPLY_WAITS_WORDS.format(title=title)})
    # That read took a moment: look again. Held from here (no await between
    # the busy check and the hold).
    no = taken()
    if no is not None:
        return no
    _hold(thread_id)
    rid = new_id("settle")
    run = SettleRun(record_id=rid, thread_id=thread_id, base_sha=str(land.get("base_sha") or ""),
                    loop=asyncio.get_running_loop())
    with _GUARD:
        _ACTIVE[rid] = run
    try:
        rec = await asyncio.to_thread(_claim, engine, rid, night, task_id, thread_id, land, step)
    except Exception:
        with _GUARD:
            _ACTIVE.pop(rid, None)
        _release(thread_id)
        raise
    if rec is None:
        with _GUARD:
            _ACTIVE.pop(rid, None)
        _release(thread_id)
        return JSONResponse(status_code=409, content={"detail": ALREADY})
    task = asyncio.create_task(_run(d, run, dict(land), dict(step)), name=f"ij-settle-{rid}")
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    return JSONResponse(status_code=202, content={"settle": rec})


def _claim(engine: Any, rid: str, night: str, task_id: str, thread_id: str, land: dict[str, Any],
           step: dict[str, Any]) -> "dict[str, Any] | None":
    base = str(land.get("base") or "")
    files = [str(f) for f in step.get("clash") or []]
    return L.claim_settle(
        engine, id=rid, night=night, task_id=task_id, thread_id=thread_id,
        title=str(step.get("title") or "Night task"), folder=str(land.get("checkout") or land.get("folder") or ""),
        repo=str(land.get("repo") or ""), base=base, base_sha=str(land.get("base_sha") or ""),
        branch=str(step.get("branch") or ""), head_before=str(step.get("head") or ""),
        files_json=json.dumps(files), command=str(land.get("command") or ""), words=L.settling_words(base, files),
    )


# --------------------------------------------------------------------------- #
# the run
# --------------------------------------------------------------------------- #


def _run_tests(work: str, command: str, key: str, timeout_s: float, checkout: str, stop: threading.Event,
               emergency: Any) -> dict[str, Any]:
    """The folder's tests, run by Iron Jarvis itself in the task's copy (22-a's
    ``run_checks`` with the main folder's environment). Emergency stop or
    closing (``stop``) kills the running test's TREE at once (a watcher holds
    the child). Answers 22-a's record (``tests``, ``failed``, ``line``) or
    ``{tests: "stopped"}``. BLOCKING."""
    from ...core import procs
    from ...hosted import proof as P

    child: dict[str, Any] = {"proc": None, "killed": None}
    lock = threading.Lock()
    done = threading.Event()

    def hold(proc: Any) -> None:
        with lock:
            child["proc"] = proc

    def watch() -> None:
        while not done.wait(LOOK_S):
            try:
                if emergency():
                    stop.set()
            except Exception:  # noqa: BLE001 — read again
                pass
            if stop.is_set():
                with lock:
                    proc = child["proc"]
                    if proc is None or child["killed"] is proc:
                        continue
                    child["killed"] = proc
                with contextlib.suppress(Exception):
                    procs.kill_tree(proc)

    watcher = threading.Thread(target=watch, name="ij-settle-watch", daemon=True)
    watcher.start()
    try:
        res = P.run_checks(work, command, key, timeout_s, checkout=checkout, stop=stop, on_proc=hold,
                           busy_wait_s=L.CHECK_BUSY_WAIT_S)
    finally:
        done.set()
    if res.stopped or stop.is_set():
        return {"tests": "stopped"}
    proof = P.from_run("", command, res, timeout_s=timeout_s)
    return {k: proof.record.get(k) for k in ("tests", "why", "ran", "passed", "failed", "line", "exit")}


def _tests_why(rec: dict[str, Any]) -> str:
    failed = rec.get("failed")
    if rec.get("tests") == "failed":
        if isinstance(failed, int) and failed > 0:
            return f"{L._plural(failed, 'test')} failed after settling it."
        return "Its tests ended with an error after settling it."
    line = str(rec.get("line") or "").strip()
    return "Its tests did not run after settling it" + (f" ({line.rstrip('.')})." if line else ".")


async def _put_back(d: Any, run: SettleRun, facts: dict[str, str], before: str, task_id: str, why: str, *,
                    stale: bool = False) -> None:
    """The branch back at ``before`` (under its git lock; every changed file
    kept in the trash first), the record ended ``put_back`` with ``why``, and
    the session's line. ``stale`` (a settle a closed Iron Jarvis left): the
    copy is put back ONLY while ``landing.settle_touched`` finds nothing
    moved (same head, the merge Iron Jarvis started still under way or none
    in a clean copy; edits inside that merge do not count, they go to the
    trash) — the check and the reset are one call under the git lock — else
    the record ends ``left`` and the copy is not touched. Never raises."""
    engine = d.platform.engine
    trash = ""
    try:
        got = await asyncio.shield(asyncio.to_thread(
            _locked, run.thread_id,
            lambda: L.settle_put_back(d.platform.config.home, facts, before=before, task_id=task_id,
                                      base_sha=run.base_sha, untouched_only=stale)))
        if got.get("left"):
            await _end(d, run, L.SETTLE_LEFT, STALE_LEFT_WORDS.format(why=got["left"]), "left")
            return
        trash = str(got.get("trash") or "")
        words = PUT_BACK.format(why=why.rstrip())
        if trash:
            words += TRASH_WORDS.format(trash=trash)
    except B.GitRefused as exc:
        words = (f"Not settled: {why.rstrip()} Iron Jarvis could not put its branch back ({exc}). Look at the "
                 "task's copy before you go on.")
    except Exception as exc:  # noqa: BLE001 — said, never silent
        log.warning("a settle could not put its branch back", exc_info=True)
        words = (f"Not settled: {why.rstrip()} Iron Jarvis could not put its branch back "
                 f"({type(exc).__name__}). Look at the task's copy before you go on.")
    with contextlib.suppress(BaseException):
        await asyncio.shield(asyncio.to_thread(L.update_settle, engine, run.record_id, state=L.SETTLE_PUT_BACK,
                                               words=words, trash=trash, ended_at=utcnow()))
    with contextlib.suppress(BaseException):
        await asyncio.shield(_say(d, run.thread_id, "put_back", words))


async def _wrote_during(d: Any, thread_id: str, turn_id: str) -> bool:
    """Did the user write to the session during the settle turn
    (``ci_watch._user_wrote``)? Read off the loop, shielded, bounded: on the
    cancelled path too. A session that cannot be read counts as written to
    (never put back over words that may be theirs). Never raises."""
    from . import ci_watch as W

    def read() -> list[Any]:
        row = S.get_row(d.platform.engine, thread_id)
        return S._messages(row) if row is not None else []

    try:
        messages = await asyncio.shield(asyncio.wait_for(asyncio.to_thread(read), READ_S))
    except BaseException:  # noqa: BLE001 — unreadable: theirs
        log.warning("a settle could not read its session", exc_info=True)
        return True
    return bool(W._user_wrote(messages, turn_id))


async def _end(d: Any, run: SettleRun, state: str, words: str, kind: str, *, say: bool = True,
               **changes: Any) -> None:
    """The record ended ``state`` with ``words``, and (``say``) the session's
    line. Never raises."""
    with contextlib.suppress(BaseException):
        await asyncio.shield(asyncio.to_thread(L.update_settle, d.platform.engine, run.record_id, state=state,
                                               words=words, ended_at=utcnow(), **changes))
    if not say:
        return
    with contextlib.suppress(BaseException):
        await asyncio.shield(_say(d, run.thread_id, kind, words))


async def _run(d: Any, run: SettleRun, land: dict[str, Any], step: dict[str, Any]) -> None:
    """The background settle (the session is HELD when it starts)."""
    from ...harness import ci_fix as CI
    from ...harness import night as N
    from . import ci_watch as W
    from . import night_land as NL
    from .build import REPLY_WAITS, UNATTENDED_REFUSAL, SessionBusy, start_build_turn

    engine = d.platform.engine
    platform = d.platform
    tid, task_id = run.thread_id, str(step.get("task_id") or "")
    base, base_sha = str(land.get("base") or ""), str(land.get("base_sha") or "")
    head, branch = str(step.get("head") or ""), str(step.get("branch") or "")
    holding = True
    began = False
    turn_id = ""
    facts: dict[str, str] = {}
    stopped_why = lambda: EMERGENCY_WORDS if _emergency(d) else CLOSING_WORDS  # noqa: E731

    def halted() -> bool:
        return run.stop.is_set() or _emergency(d)

    try:
        if await _reply_waits(d, tid):
            # 26-d review round 5: a reply came to wait between the press's
            # look and this run (the session is HELD now, so none comes up
            # after this look): nothing begun, no git, no line in the session
            # — the record ends in the press's own words.
            await _end(d, run, L.SETTLE_NOTHING, REPLY_WAITS_WORDS.format(
                title=L._quote(str(step.get("title") or "The task"))), "put_back", say=False)
            return
        facts = (await asyncio.to_thread(NL.facts_by_thread, engine, [tid])).get(tid) or {}
        if not facts:
            await _end(d, run, L.SETTLE_NOTHING, "Nothing was settled: its session or its branch is gone.", "put_back")
            return
        try:
            got = await asyncio.to_thread(_locked, tid, lambda: L.settle_begin(
                facts, task_id=task_id, base=base, base_sha=base_sha, head=head))
        except B.GitRefused as exc:
            await _end(d, run, L.SETTLE_NOTHING, f"Nothing was settled: {exc}", "put_back")
            return
        files = list(got["files"])
        if not files:
            await _end(d, run, L.SETTLE_NOTHING, L.SETTLE_NO_LONGER.format(base=base), "put_back")
            return
        began = True
        started_words = L.settling_words(base, files)
        await asyncio.to_thread(L.update_settle, engine, run.record_id, files=files, words=started_words)
        await _say(d, tid, "started", started_words)
        if halted():
            await _put_back(d, run, facts, head, task_id, stopped_why())
            return
        flagged: list[str] = []
        note = await asyncio.to_thread(
            L.settle_note, base, branch, files, list(got["subjects"]), flagged=flagged,
            event_bus=getattr(platform, "event_bus", None), session_id=S.session_id_for(tid))
        turn_id = "bt_" + secrets.token_hex(8)
        await asyncio.to_thread(L.update_settle, engine, run.record_id, turn_id=turn_id)
        # The hold ends as the turn starts: ``start_build_turn`` takes the
        # session back before its first await (no gap for another message).
        _release(tid)
        holding = False
        try:
            lg = await start_build_turn(d, tid, L.SETTLE_TEXT.format(base=base), turn_id, continuation=True,
                                        started_by=N.BY_SETTLE, model_note=note,
                                        low_trust=flagged[0] if flagged else "",
                                        on_night_note=W._note_for(turn_id))
        except SessionBusy:
            await _end(d, run, L.SETTLE_LEFT, LEFT_WORDS, "left")
            return
        except HTTPException as exc:
            if exc.detail == UNATTENDED_REFUSAL:
                why = EMERGENCY_WORDS
            elif exc.detail == REPLY_WAITS:
                why = REPLY_WAITS_AT_START  # review round 5: true for every kind of waiting reply
            else:
                why = f"The settling reply could not start: {exc.detail}"
            if not _busy(d, tid):
                _hold(tid)
                holding = True
                await _put_back(d, run, facts, head, task_id, why)
            else:
                await _end(d, run, L.SETTLE_LEFT, LEFT_WORDS, "left")
            return
        await W._wait_turn(d, lg)
        # The session is HELD from the turn's end to the commit (no await
        # between the busy check and the hold): a reply of the user's must not
        # ride in this merge.
        if _busy(d, tid):
            await _end(d, run, L.SETTLE_LEFT, LEFT_WORDS, "left")
            return
        _hold(tid)
        holding = True
        # The user's own words first: a merge they wrote into is never put back
        # (not even by Emergency stop), only left for them.
        row = await asyncio.to_thread(S.get_row, engine, tid)
        messages = await asyncio.to_thread(S._messages, row) if row is not None else []
        if W._user_wrote(messages, turn_id):
            await _end(d, run, L.SETTLE_LEFT, LEFT_WORDS, "left")
            return
        if halted():
            await _put_back(d, run, facts, head, task_id, stopped_why())
            return
        line = N.last_reply_line(messages, {turn_id})
        declined = W._DECLINED.pop(turn_id, [])
        if line is None or line.get("interrupted") or line.get("error"):
            await _put_back(d, run, facts, head, task_id, STOPPED_TURN_WORDS)
            return
        if str(line.get("trust") or "full").lower() == "low":
            await _put_back(d, run, facts, head, task_id, LOW_TRUST_WORDS)
            return
        denied = [str(t) for t in (line.get("deniedTools") or []) if str(t).strip()]
        if declined or denied:
            steps = "; ".join(dict.fromkeys(declined)) or ", ".join(dict.fromkeys(denied))
            await _put_back(d, run, facts, head, task_id,
                            f"A step the settling reply asked for was not done ({steps[:300]}).")
            return
        fin = line.get("finish")
        if N.finish_needs_you(fin):
            await _put_back(d, run, facts, head, task_id, NOT_DONE_WORDS if N.finish_tests(fin) != "failed"
                            else "Its tests failed in the settling reply's own check.")
            return
        try:
            why = await asyncio.to_thread(_locked, tid, lambda: L.settle_check(
                facts, before=head, base_sha=base_sha, files=files, base=base))
        except B.GitRefused as exc:
            why = str(exc)
        if why:
            await _put_back(d, run, facts, head, task_id, why if why.endswith(".") else why + ".")
            return
        # The tests, run by Iron Jarvis itself.
        command = str(land.get("command") or "")
        if command:
            rec = await asyncio.to_thread(
                _run_tests, str(facts.get("folder") or facts.get("worktree") or ""), command,
                f"settle-{run.record_id}", float(land.get("timeout_s") or 300),
                str(land.get("checkout") or land.get("folder") or ""), run.stop, lambda: _emergency(d))
            if rec.get("tests") == "stopped" or halted():
                await _put_back(d, run, facts, head, task_id, stopped_why())
                return
            from ...hosted import proof as P

            if rec.get("tests") not in (P.TESTS_PASSED, P.TESTS_NONE):
                await _put_back(d, run, facts, head, task_id, _tests_why(rec))
                return
        elif N.finish_tests(fin) != "passed":
            await _put_back(d, run, facts, head, task_id, NO_TESTS_WORDS)
            return
        # What the tests ran on is what the reviewer reads and what is committed.
        wt = Path(str(facts.get("worktree") or ""))

        def read_change() -> tuple[str, str, str]:
            return (CI.change_for_review(wt, head), CI.change_fingerprint(wt, head), CI.ref_sha(wt, "HEAD"))

        change, fingerprint, now_head = await asyncio.to_thread(_locked, tid, read_change)
        if halted():
            await _put_back(d, run, facts, head, task_id, stopped_why())
            return
        # The review.
        setup = S._setup(row) if row is not None else {}
        review = fin.get("review") if isinstance(fin, dict) else None
        label = ""
        if isinstance(review, dict) and review.get("state") == "done" and review.get("verdict") in (
                "approved", "changes_needed"):
            approved = review.get("verdict") == "approved"
            label = str(review.get("member") or "The team's reviewer")
        else:
            if setup.get("local_only") is True:
                await _put_back(d, run, facts, head, task_id, LOCAL_ONLY_WORDS)
                return
            reviewer, why = CI.pick_reviewer(platform, getattr(platform.config, "ci_reviewer", "auto"),
                                             str(setup.get("provider") or ""))
            if not reviewer:
                await _put_back(d, run, facts, head, task_id, "No reviewer could read it: Claude Code and Codex "
                                "are not connected.")
                return
            label = CI.reviewer_label(reviewer)
            await asyncio.to_thread(L.update_settle, engine, run.record_id, reviewer=reviewer)
            request = (f"Settle the clash of merging {base} into {branch} in "
                       f"{L._paths_words(files)}: keep what both sides meant, leave no clash mark, and keep the "
                       "tests passing (they ran and passed).")
            task = CI.review_task(request, str(line.get("content") or ""), change,
                                  event_bus=getattr(platform, "event_bus", None), session_id=S.session_id_for(tid))
            job = W.ReviewJob(thread_id=tid, folder=str(wt), provider=reviewer, task=task, base_sha=head,
                              fingerprint=fingerprint, head=now_head)
            run.review = asyncio.ensure_future(W.REVIEWER(d, job))
            await asyncio.wait({run.review})
            if run.review.cancelled() or halted():
                await _put_back(d, run, facts, head, task_id, stopped_why())
                return
            try:
                result = run.review.result()
            except Exception as exc:  # noqa: BLE001 — a failed review is a result
                result = W.ReviewResult("", why=f"it failed ({type(exc).__name__})")
            if result.verdict not in ("good", "bad"):
                await _put_back(d, run, facts, head, task_id,
                                f"{label}'s review could not finish ({result.why or 'no verdict'}).")
                return
            approved = result.verdict == "good"
        if not approved:
            await _put_back(d, run, facts, head, task_id, f"{label} read it and asked for changes.")
            return

        def commit() -> str:
            if halted():
                raise B.GitRefused(stopped_why(), 409)
            return L.settle_commit(facts, before=head, base_sha=base_sha, base=base, reviewed=fingerprint,
                                   reviewed_head=now_head)

        try:
            merged = await asyncio.to_thread(_locked, tid, commit)
        except B.GitRefused as exc:
            await _put_back(d, run, facts, head, task_id, str(exc))
            return
        words = (f"Settled the clash with {base}: the tests passed, {label} approved it, and the merge is "
                 f"committed on {branch}. Nothing was merged into {base} and nothing was pushed: Merge all can "
                 "merge it now.")
        await _end(d, run, L.SETTLED, words, "settled", head_after=merged)
    except asyncio.CancelledError:
        if began:
            if not holding and not _busy(d, tid):
                _hold(tid)
                holding = True
            if holding:
                # The user's own words first, here too: a merge they wrote
                # into while the turn ran is left for them, never put back.
                if turn_id and await _wrote_during(d, tid, turn_id):
                    await _end(d, run, L.SETTLE_LEFT, LEFT_WORDS, "left")
                else:
                    await _put_back(d, run, facts, head, task_id, stopped_why())
        else:
            await _end(d, run, L.SETTLE_NOTHING, "Nothing was settled: Iron Jarvis closed first.", "put_back")
        raise
    except Exception as exc:  # noqa: BLE001 — said, never a silent stop
        log.warning("settling a clash on %s failed", tid, exc_info=True)
        from ...core.failures import plain_failure

        why = plain_failure("Something went wrong while settling the clash.", exc)
        if began and (holding or not _busy(d, tid)):
            if not holding:
                _hold(tid)
                holding = True
            await _put_back(d, run, facts, head, task_id, why)
        else:
            await _end(d, run, L.SETTLE_NOTHING if not began else L.SETTLE_LEFT, why, "put_back")
    finally:
        if holding:
            _release(tid)
        with _GUARD:
            _ACTIVE.pop(run.record_id, None)


# --------------------------------------------------------------------------- #
# a settle a closed Iron Jarvis left running
# --------------------------------------------------------------------------- #


def _at(value: Any) -> "datetime | None":
    """A stamp as an aware UTC datetime (a naive one is UTC). None when unreadable."""
    try:
        moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)


def _wrote_since(messages: list[Any], turn_id: str, since: Any) -> bool:
    """The user's own words reached the session after a settle began
    (``since``): a steer note, or any question that is not the settle turn's
    own hidden one nor Iron Jarvis's own carry-on. A line with no readable
    stamp counts as theirs (never put back over words that may be new)."""
    start = _at(since)
    for m in messages:
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        if not m.get("steer") and (m.get("continuation") or (turn_id and m.get("turnId") == turn_id)):
            continue
        at = _at(m.get("at"))
        if at is None or start is None or at >= start:
            return True
    return False


async def settle_stale(d: Any, night: str) -> list[str]:
    """Every settle of ``night`` the records say is running and no run of
    this process holds: the branch goes back to its recorded head (its
    session held, under its git lock; every changed file kept in the trash
    first) ONLY while ``landing.settle_touched`` finds nothing moved (same
    head, a merge of the same base commit still under way, or none in a clean
    copy) and the user wrote nothing to the session since; otherwise the
    record ends ``left`` and the copy is not touched (a commit, a merge taken
    back and the copy changed, a merge of a newer base or another branch, a
    reply of the user's: their work). A merge of the SAME base commit the user
    started again by hand is put back like Iron Jarvis's (its files kept in
    the trash). Said on the row. A session busy now (a reply carried
    on after the restart) is left for a later read. Never raises. Returns the
    record ids ended."""
    from . import night_land as NL

    engine = d.platform.engine
    out: list[str] = []
    try:
        recs = await asyncio.to_thread(L.settles_for_night, engine, night)
    except Exception:  # noqa: BLE001
        log.warning("the night's settles could not be read", exc_info=True)
        return out
    with _GUARD:
        active = set(_ACTIVE)
    for rec in recs:
        if rec.state != L.SETTLE_RUNNING or rec.id in active:
            continue
        tid = str(rec.thread_id or "")
        if not tid or _busy(d, tid):
            continue
        _hold(tid)
        try:
            facts = (await asyncio.to_thread(NL.facts_by_thread, engine, [tid])).get(tid) or {}
            run = SettleRun(record_id=rec.id, thread_id=tid, base_sha=str(rec.base_sha or ""))
            row = await asyncio.to_thread(S.get_row, engine, tid)
            messages = await asyncio.to_thread(S._messages, row) if row is not None else []
            if _wrote_since(messages, str(rec.turn_id or ""), rec.created_at):
                # The user's own words since: whatever they led to is theirs.
                await _end(d, run, L.SETTLE_LEFT, STALE_LEFT_WORDS.format(why=WROTE_SINCE), "left")
            elif facts and rec.head_before:
                # Put back ONLY while the head and the merge are as Iron Jarvis left them.
                await _put_back(d, run, facts, rec.head_before, rec.task_id, STALE_WORDS, stale=True)
            else:
                await _end(d, run, L.SETTLE_PUT_BACK, f"Not settled: {STALE_WORDS} Its session or branch is gone.",
                           "put_back")
            out.append(rec.id)
        except Exception:  # noqa: BLE001 — read again next time
            log.warning("a settle left by a closed Iron Jarvis could not be put back", exc_info=True)
        finally:
            _release(tid)
    return out


def register(app: FastAPI, d: Any) -> None:
    engine_of = lambda: d.platform.engine  # noqa: E731 — read live (tests swap the platform)

    @app.post("/build/night/summaries/{night}/settle")
    async def night_settle_start(night: str, body: SettleBody) -> Any:
        """25-b: Settle it — exactly the row the preview showed."""
        return await settle(d, night, body.task_id.strip(), body.settle_id.strip())

    @app.get("/build/night/settle/{record_id}")
    async def night_settle_record(record_id: str) -> Any:
        """25-b: one settle's record."""
        rec = await asyncio.to_thread(L.get_settle, engine_of(), record_id)
        if rec is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_SETTLE)
        return L.settle_view(rec)


__all__ = ["register", "settle", "settle_stale", "stop_all"]
