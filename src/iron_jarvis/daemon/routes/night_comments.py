"""REVIEW COMMENTS ANSWERED WHILE YOU SLEEP: THE PASS AND THE ROUTE (next
leaps 26-d, master plan R4.34; the record is ``harness/pr_comments_night``,
the answering is 26-b's ``routes/ci_watch.answer_each``).

* :func:`answers_pass` — run by the night loop (``routes/night._night_pass``)
  after the queued tasks start, serialized with it. ONLY inside the night
  window, never under Emergency stop, and only while some folder's switch
  ("Answer review comments overnight") is on: for each Chat › Code session in
  a switched-on folder whose open pull request has comments ready
  (``pr_comments_night.ready``: new, from someone with write access, never
  tried overnight), ONE run over them — 26-b's Answer these, started by
  Iron Jarvis (``night.BY_COMMENTS``): every turn under the night's guarded
  posture for that turn only, on Emergency stop's list, and holding a "Runs
  at once" slot (the night's tasks count against the same number). Each
  answer is one commit on the session's branch; NOTHING is pushed or posted
  (the Push and reply card waits for the user's one press, D-26.1). Never in
  a session whose reply still waits to be carried on (review round 4,
  ``routes/build.reply_waits``).
* ``POST /build/night/comments {folder, on}`` — the folder's switch (off
  until the user turns it on; on is refused in words for a folder night tasks
  cannot use or one with no GitHub remote).

The Tonight list's own read carries the switch (``issues.folders[].comments``,
``github_issues.watch_view``); Last night carries each run
(``routes/night.summaries_view``: ``answers``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ...harness import night as N
from ...harness import pr_comments as PC
from ...harness import pr_comments_night as PN

log = logging.getLogger(__name__)

#: The overnight runs alive in this process (their record ids): what is not
#: here and still "running" was cut off by a restart (:func:`settle_answer_orphans`).
_LIVE: set[str] = set()


def live_runs() -> int:
    """26-d review: the overnight answer runs going now — each one reply
    under "Night tasks at once", counted by BOTH the night's tasks
    (``routes/night._start_queued``) and this pass."""
    return len(_LIVE)


class CommentsSwitch(BaseModel):
    folder: str = Field(min_length=1, max_length=2000)
    on: bool


def _emergency(d: Any) -> bool:
    from ...agents.orchestrator import emergency_stop_on

    return emergency_stop_on(getattr(d.platform, "config", None))


def _slot_key(rid: str) -> str:
    return f"comments:{rid}"


def _hold(d: Any, rid: str) -> bool:
    from .night import _orchestrator

    hold = getattr(_orchestrator(d), "try_hold_slot", None)
    if not callable(hold):
        return True
    try:
        return bool(hold(_slot_key(rid)))
    except Exception:  # noqa: BLE001 — an unreadable governor never stops the night
        return True


def _release(d: Any, rid: str) -> None:
    from .night import _orchestrator

    release = getattr(_orchestrator(d), "release_slot", None)
    if callable(release):
        with contextlib.suppress(Exception):
            release(_slot_key(rid))


async def settle_answer_orphans(d: Any) -> list[str]:
    """A run "running" in the record but not alive here (Iron Jarvis
    restarted while it ran) is stopped, in words. Never raises."""
    try:
        return await asyncio.to_thread(PN.settle_orphans, d.platform.engine, set(_LIVE))
    except Exception:  # noqa: BLE001
        log.warning("settling overnight answer runs failed", exc_info=True)
        return []


def _ender(d: Any, rid: str) -> Any:
    """The run's ``on_end``: its record, its slot, the night loop woken."""

    async def on_end(result: dict[str, Any]) -> None:
        try:
            await asyncio.to_thread(
                PN.finish, d.platform.engine, rid, done=int(result.get("done") or 0),
                commits=int(result.get("commits") or 0), rest=int(result.get("rest") or 0),
                stop=str(result.get("stop") or ""),
            )
        except Exception:  # noqa: BLE001 — a restart's settle names it
            log.warning("recording the overnight answer run %s failed", rid, exc_info=True)
        finally:
            _LIVE.discard(rid)
            _release(d, rid)
            from .night import wake_night_loop

            wake_night_loop()

    return on_end


def _tending(thread_id: str, engine: Any) -> bool:
    """The checks watch is fixing or reviewing this session's pull request
    (its own turn, its review, its push): no answer rides in it."""
    from ...harness import ci_fix as CI
    from .ci_watch import _REVIEWS, _lock_for

    review = _REVIEWS.get(thread_id)
    if review is not None and not review.done():
        return True
    if _lock_for(thread_id).locked():
        return True
    rec = CI.get(engine, thread_id)
    return bool(rec and rec.get("state") in (CI.FIX_DUE, CI.FIXING, CI.REVIEWING))


async def answers_pass(d: Any) -> list[str]:
    """ONE pass (see the module docstring). Returns the sessions whose run
    started. Never starts anything outside the window or under Emergency stop."""
    from ...harness import branches as B
    from ...harness import ci_fix as CI
    from ...harness import night_morning as M
    from ...harness.sessions import MODE_PLAN
    from .build import REPLY_WAITS, UNATTENDED_REFUSAL, SessionBusy, reply_waits
    from .ci_watch import ANSWER_EMERGENCY_WORDS, _busy, _candidates, start_answers

    platform = d.platform
    engine = platform.engine
    config = platform.config
    out: list[str] = []
    if _emergency(d) or not N.window_open(config):
        return out
    folders = await asyncio.to_thread(PN.switched_on, engine)
    if not folders:
        return out
    running = await asyncio.to_thread(N.rows_in, engine, N.RUNNING)
    room = N.max_at_once(config) - sum(N.task_weight(t, config) for t in running) - live_runs()
    if room <= 0:
        return out
    start, end = N.window_of(config)
    night = M.night_key(N.now_local(), start, end)
    for thread_id, title, setup in await asyncio.to_thread(_candidates, engine):
        if room <= 0 or _emergency(d) or not N.window_open(config):
            break
        facts = B.facts_of(setup) or {}
        pr_url = str(facts.get("pr_url") or "")
        if PN.folder_key_of(setup) not in folders or _busy(d, thread_id):
            continue
        # 26-d review: ONE rule with ``PN.waiting`` — no pull request, merged
        # (from Iron Jarvis, or merged or closed on GitHub: the checks watch's
        # record), comments no longer read, the folder thrown away, or a
        # council's host: passed over in silence.
        if PN.left_out(setup, await asyncio.to_thread(CI.get, engine, thread_id)):
            continue
        # 26-d review round 4: a reply of the session still to be carried on
        # (its account's wait or limit card — ``PN.waiting``'s rule too — or a
        # reply a restart cut off before the boot's resume pass has run) is
        # never started over: passed over, nothing read from GitHub, no
        # comment tried. The start refuses it too, inside its hold.
        if await asyncio.to_thread(reply_waits, d, thread_id):
            continue
        # 26-d review: at most what is left of the session's night (all its
        # runs together, ``PN.MAX_PER_NIGHT``; ``PN.begin`` checks it again
        # in its own transaction), and a member's or collaborator's comment
        # only when GitHub says its author can write (D-26.3, ``PN.can_write``).
        left = await asyncio.to_thread(PN.left_tonight, engine, night, thread_id)
        if left <= 0:
            continue
        listing = await asyncio.to_thread(PC.listing, engine, thread_id, pr_url)
        picked = await asyncio.to_thread(
            functools.partial(PN.pick, listing, pr_url, limit=left,
                              can_write=functools.partial(PN.can_write, facts, pr_url)))
        if not picked:
            continue
        if await asyncio.to_thread(_tending, thread_id, engine):
            continue
        if await asyncio.to_thread(N.running_task_for, engine, thread_id) is not None:
            continue  # its own night task runs: the comments wait for it
        rid = await asyncio.to_thread(
            PN.begin, engine, night=night, thread_id=thread_id,
            folder=str(facts.get("checkout") or setup.get("workspace_dir") or ""),
            branch=str(facts.get("branch") or ""), title=title, local_only=setup.get("local_only") is True,
            n=len(picked),
        )
        if not rid:
            continue  # a run of it ended tonight without finishing, or its night is full: it waits
        if setup.get("mode") == MODE_PLAN:
            await asyncio.to_thread(PN.skip, engine, rid, PN.PLAN_FIRST_WORDS)
            continue
        if not _hold(d, rid):
            await asyncio.to_thread(PN.drop, engine, rid)
            break  # every "Runs at once" slot is busy: the next pass
        _LIVE.add(rid)
        why = ""
        again = False
        try:
            await start_answers(d, thread_id, facts, picked, by=N.BY_COMMENTS, on_end=_ender(d, rid))
        except SessionBusy:
            again = True  # the user's own reply won the race: a later pass
        except HTTPException as exc:
            detail = str(exc.detail)
            if detail in (PC.STILL_ANSWERING, PC.ALREADY_ANSWERING, PC.NOT_NEW, REPLY_WAITS):
                again = True  # round 4: REPLY_WAITS — a reply to carry on came up meanwhile
            elif detail == PC.NOT_CLEAN:
                why = PN.NOT_CLEAN_WORDS
            elif detail == UNATTENDED_REFUSAL:
                why = ANSWER_EMERGENCY_WORDS
            elif detail == PN.PAY_WORDS:
                why = PN.PAY_WORDS  # 26-d review: no room under the pay-per-use limit
            else:
                why = f"The review comments could not be answered: {detail}"
        except B.GitRefused as exc:
            why = f"The review comments could not be answered: {exc}"
        except Exception:  # noqa: BLE001 — one session never stops the night
            log.warning("starting the overnight answers of %s failed", thread_id, exc_info=True)
            why = "Something went wrong as the review comments were about to be answered, so none was."
        else:
            room -= 1
            out.append(thread_id)
            continue
        _LIVE.discard(rid)
        _release(d, rid)
        if again:
            await asyncio.to_thread(PN.drop, engine, rid)
        else:
            await asyncio.to_thread(PN.skip, engine, rid, why)
    return out


async def set_switch(d: Any, folder: str, on: bool) -> dict[str, Any]:
    """Turn a folder's "Answer review comments overnight" on (checked: a
    folder night tasks can use, a GitHub remote) or off. Returns the folder's
    switch. ``IssueRefused`` or ``NightRefused`` in words."""
    from ...harness import github_issues as GI
    from ...harness import sessions as S
    from .night import _check_folder, wake_night_loop

    engine = d.platform.engine
    if not on:
        return await asyncio.to_thread(PN.set_switch, engine, S.resolved_folder(folder), False)
    checked = await _check_folder(folder)
    if await asyncio.to_thread(GI.folder_repo, checked) is None:
        raise GI.IssueRefused(PN.NO_GITHUB_REMOTE)
    view = await asyncio.to_thread(PN.set_switch, engine, checked, True)
    wake_night_loop()
    return view


def register(app: FastAPI, d: Any) -> None:
    from ...harness import github_issues as GI
    from .night_issues import list_part

    @app.post("/build/night/comments")
    async def night_comments_switch(body: CommentsSwitch) -> dict[str, Any]:
        """A folder's "Answer review comments overnight" switch (off until the
        user turns it on)."""
        try:
            view = await set_switch(d, body.folder.strip(), body.on)
        except (GI.IssueRefused, N.NightRefused) as exc:
            raise HTTPException(status_code=int(getattr(exc, "status", 409) or 409), detail=str(exc)) from None
        return {"folder": view, **(await asyncio.to_thread(list_part, d))}


__all__ = ["CommentsSwitch", "answers_pass", "register", "set_switch", "settle_answer_orphans"]
