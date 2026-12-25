"""NIGHT SHIFT — the Tonight list and the night loop (v1.398.0, phase N1 of
``docs/NIGHT-SHIFT-PLAN.md``; the rules live in ``harness/night``).

ROUTES (Coding sessions › Tonight):

* ``GET /build/night`` — ``{tasks, window, limits, emergency_stop}``.
* ``POST /build/night {folder, words, provider?, model?, team?, try_on?}`` —
  queue one task LAST (201). Refused in words before anything is kept: a
  folder that cannot be used (``fs_policy.root_problem``) or that is not in
  a git repository (a night task always works on its own branch), a model
  not in the model menu, "try on" with fewer than 2 or more than 3 models,
  "the team" with no team, a model AND "try on", "the team" AND "try on".
* ``PATCH /build/night/{id}`` — partial edit of a QUEUED task (the same
  checks); ``DELETE /build/night/{id}`` — remove one that is not running;
  ``POST /build/night/{id}/move {direction: up|down}``;
  ``POST /build/night/{id}/cancel`` — a queued task never starts (stopped);
  a running one's turn is stopped (it settles as stopped).
* 25-a, Merge all that passed: ``GET``/``POST /build/night/summaries/{night}/land``,
  ``GET /build/night/land/{id}``, ``POST /build/night/land/{id}/undo``
  (``routes/night_land``).

THE LOOP (:func:`night_loop`, a lifespan task on the DAEMON's loop —
``bg_tasks["night_shift"]``, ``loop_health["night_shift"]``; never a
scheduler thread, so a turn never dies with a closing loop, the v1.231.0
lesson): every :data:`TICK_S` and whenever a night turn ends, ONE pass
(:func:`night_pass`) first SETTLES the running tasks (a turn that ended →
its state from its reply line, ``night.outcome_of``), then — only inside the
night window, only with Emergency stop off — starts queued tasks in their
order, at most ``night_max_at_once`` at once and never two in one folder,
each holding one ``max_concurrent_sessions`` slot (``Orchestrator.
try_hold_slot``) while it runs. Each starts as a NEW coding session on its
own branch through the ONE create path (``routes/build.create_session_row``)
and its first turn through ``start_build_turn(started_by="night")`` (or the
attempts' start for "try on") — the night posture and the night wait come
with that (``harness/night``). The clock is ``harness/night.CLOCK``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from ...harness import github_issues as GI
from ...harness import night as N
from ...harness import sessions as S

log = logging.getLogger(__name__)

#: The loop's own pace (it also wakes when a night turn ends or the list
#: changes).
TICK_S = 30.0
#: A running task whose turn is still going this long past its time limit is
#: stopped by the loop (the reply cap ends it at a step boundary first; this
#: is the backstop for a step that never returns).
OVERRUN_GRACE_S = 15 * 60.0
#: A task marked running whose session was never made (Iron Jarvis stopped
#: in between) is given up after this long.
NO_SESSION_GIVE_UP_S = 5 * 60.0

#: What a night task with "the team" tells its model (the question line
#: shows the user's words alone).
TEAM_NOTE = (
    "Use your model team for this task: hand pieces of the work to its members by role "
    "(read, code, review, test) with your delegate tool where that helps, and check what they hand back."
)

NOT_A_REPO_NIGHT = (
    "A night task works on its own branch, so its folder must be in a git repository with at "
    "least one commit: {why}"
)
MODEL_UNKNOWN = "That model is not in your model menu: {name}."
TRY_ON_COUNT = "Try it on 2 or 3 models (you picked {n})."
#: Next leaps 23-e: "Ask the council" with a coding tool in it.
COUNCIL_COUNT = "Ask the council for 2 or 3 attempts (you picked {n})."
PICK_EMPTY = "Each attempt is a coding tool or a model from the list."
NO_TEAM = "You have no model team yet. Add members in Settings › Models › Model team first."
MODEL_AND_TRY_ON = "Pick one model, or try it on several, not both."
TEAM_AND_TRY_ON = "Use the team, or try it on several models, not both."
MENU_UNREADABLE = "The model menu could not be read, so the model was not checked; try again."

_WAKE: dict[str, Any] = {}
#: Tasks this process is starting right now (their session is being made).
_STARTING_TASKS: set[str] = set()


def wake_night_loop() -> None:
    """Make the night loop look now. Thread-safe; a no-op with no loop."""
    loop, event = _WAKE.get("loop"), _WAKE.get("event")
    if loop is None or event is None:
        return
    try:
        if loop.is_running():
            loop.call_soon_threadsafe(event.set)
    except RuntimeError:
        pass


def _orchestrator(d: Any) -> Any:
    return getattr(d, "orchestrator", None) or getattr(getattr(d, "platform", None), "orchestrator", None)


def _slot_key(task_id: str) -> str:
    return f"night:{task_id}"


def _hold(d: Any, task_id: str) -> bool:
    orch = _orchestrator(d)
    hold = getattr(orch, "try_hold_slot", None)
    if not callable(hold):
        return True
    try:
        return bool(hold(_slot_key(task_id)))
    except Exception:  # noqa: BLE001 — an unreadable governor never stops the night
        return True


def _release(d: Any, task_id: str) -> None:
    orch = _orchestrator(d)
    release = getattr(orch, "release_slot", None)
    if callable(release):
        with contextlib.suppress(Exception):
            release(_slot_key(task_id))


def _keep_held(d: Any, task_id: str) -> None:
    """A task already running keeps its slot (after a restart nothing holds
    it yet): taken whatever the count says."""
    orch = _orchestrator(d)
    governed = getattr(orch, "_governed", None)
    lock = getattr(orch, "_gov_lock", None)
    if governed is None or lock is None:
        return
    with lock:
        governed.add(_slot_key(task_id))


def _emergency(d: Any) -> bool:
    from ...agents.orchestrator import emergency_stop_on

    return emergency_stop_on(getattr(d.platform, "config", None))


def _stop_turn(turn: str, *, by: str) -> bool:
    """Stop a night task's turn AND its running steps (a turn's Stop waits for
    the step in flight, so a hung command ran on for its whole deadline).
    ``by`` names who stops it (fourth plan G27, CS6: the user's Cancel "you",
    Emergency stop "emergency"). True when the turn was running. Thread-safe;
    never raises."""
    from ...core.turns import TURNS
    from ...harness.stall import running_steps, stop_step

    if not turn:
        return False
    stopped = False
    with contextlib.suppress(Exception):
        stopped = bool(TURNS.stop(turn, by=by))
    with contextlib.suppress(Exception):
        for call_id in running_steps(turn):
            stop_step(turn, call_id, by=by)
    return stopped


def _stop_author_of(task: "dict[str, Any] | None", emergency: bool) -> str:
    """Who a night task's stop note names (fourth plan G27, CS6): Emergency
    stop (on now, or its note) "emergency"; else the user's Cancel "you"."""
    from ...core.turns import STOP_BY_EMERGENCY, STOP_BY_YOU

    if emergency or (task is not None and N.has_note(task, "emergency")):
        return STOP_BY_EMERGENCY
    return STOP_BY_YOU


class _StoppedWhileStarting(Exception):
    """Second review T1 (v1.512.0): the user's Cancel landed while the task
    was starting (its worktree, snapshot and turn are made after it is marked
    running): nothing is started."""


async def _has_stop(engine: Any, task_id: str) -> bool:
    """The task as it is NOW carries a stop note (the user's Cancel, or
    Emergency stop's). Never raises (False)."""
    try:
        now = await asyncio.to_thread(N.get_task, engine, task_id)
    except Exception:  # noqa: BLE001 — an unreadable record is read again at settle
        return False
    return bool(now) and N.task_has_stop(now)


def _main_state(git: dict[str, Any], folder: str) -> dict[str, str]:
    """The user's main checkout now (``harness/night_guard.snapshot``), with
    the ``.venv`` this branch borrows. BLOCKING; never raises."""
    from ...harness import night_guard as G
    from ...harness.main_env import find as find_main_env

    borrowed = find_main_env(git.get("checkout", ""), folder, git.get("repo", ""), git.get("worktree", ""))
    return G.snapshot(git.get("main", "") or git.get("repo", ""), borrowed.venv if borrowed else "")


def _keep_main_before(engine: Any, task_id: str, git: dict[str, Any], folder: str) -> None:
    from ...harness import night_guard as G

    N.set_main_before(engine, task_id, G.dumps(_main_state(git, folder)))


def _main_moved(engine: Any, task_id: str, git: dict[str, Any], folder: str) -> "list[str] | None":
    """What moved in the user's main checkout since the task started, or None
    when it cannot be said. BLOCKING; never raises."""
    from ...harness import night_guard as G

    before = G.loads(N.main_before(engine, task_id))
    if before is None:
        return None
    return G.changes(before, _main_state(git, folder))


def _night_pair(platform: Any, task: dict[str, Any]) -> "tuple[str, str]":
    """The model a night task's session runs on: its own pick, else the
    app's default (what the session's first turn holds)."""
    cfg = getattr(platform, "config", None)
    provider = str(task.get("provider") or "") or str(getattr(cfg, "default_provider", "") or "")
    model = str(task.get("model") or "") if task.get("provider") else str(getattr(cfg, "default_model", "") or "")
    return provider, model


def pay_problem(platform: Any, provider: str, model: str) -> str:
    """v1.398.0 review: a night task never SPENDS pay-per-use money beyond
    the user's limit (the plan: "Pay-per-use never goes above your limit
    (default $0)"; decision 4's "spending" floor). A model billed per use —
    an API key, a proxy name that goes to a cloud service, or Auto, which may
    pick one — runs a night task only while the model team's monthly
    pay-per-use limit has room; the sentence when it has none, "" otherwise.
    BLOCKING (this month's spend); never raises (refused when unsure — the
    honest side for money)."""
    from ...agents import model_team as MT

    try:
        from ...providers import egress

        if egress.peer_gone(provider, getattr(platform, "providers", None)):
            # Next leaps 42-a review round 6: a model a paired computer no
            # longer shares reads "billed per use" (it is not on this
            # network any more); what really happened is said instead, by
            # the computer's name, never its id. Still refused.
            from ...providers.failure_words import peer_gone_words

            name = egress.friendly_name(provider, getattr(platform, "providers", None))
            return f"{peer_gone_words(name)} Pick another model for this night task."
        if not provider or MT.cost_type(platform, provider, model) != MT.COST_PAY:
            return ""
        try:
            cap = max(0.0, float(getattr(platform.config, "team_paid_cap_usd", 0.0) or 0.0))
        except (TypeError, ValueError):
            cap = 0.0
        name = f"{provider} · {model}" if model else provider
        if cap <= 0:
            return (f"{name} is billed per use (or may be), and your pay-per-use limit is $0 a month "
                    f"({MT.PAY_PLACE}), so a night task does not run on it. Pick a model on your plan "
                    "or on this PC, or raise the limit there.")
        spend = MT.paid_spend_this_month(platform)
        if spend >= cap:
            return (f"{name} is billed per use, and this month's pay-per-use spend (${spend:.2f}) has "
                    f"reached your ${cap:.2f} limit ({MT.PAY_PLACE}), so a night task does not run on it.")
        return ""
    except Exception:  # noqa: BLE001 — unsure: refused
        log.debug("night pay check failed", exc_info=True)
        return "The cost of this task's model could not be checked, so it did not start."


def pay_room(platform: Any, provider: str, model: str, *, turn_id: str = "") -> "float | None":
    """v1.398.0 review: what is left of the model team's monthly pay-per-use
    limit for a night turn on a model billed per use (its reply's dollar
    cap), or None when the model is not billed per use. 0.0 when there is no
    room (or it cannot be read). BLOCKING; never raises.

    26-d review: ONE room for every turn Iron Jarvis runs by itself
    (``harness/night_pay``): what those going now have spent so far counts
    too (read BEFORE the month, so a turn that ends in between is counted
    twice, never missed). ``turn_id``: such a turn about to start — it is
    listed and given what is left (none left: not listed)."""
    from ...agents import model_team as MT
    from ...harness import night_pay as NP

    try:
        if not provider or MT.cost_type(platform, provider, model) != MT.COST_PAY:
            return None
        cap = max(0.0, float(getattr(platform.config, "team_paid_cap_usd", 0.0) or 0.0))
        if turn_id:
            return NP.begin(turn_id, cap, lambda: MT.paid_spend_this_month(platform))
        going = NP.going()
        return max(0.0, cap - MT.paid_spend_this_month(platform) - going)
    except Exception:  # noqa: BLE001 — unsure: no room
        if turn_id:
            NP.forget(turn_id)
        return 0.0


def title_of(words: str) -> str:
    first = next((line.strip() for line in str(words or "").splitlines() if line.strip()), "")
    return (first[:77] + "…") if len(first) > 80 else (first or "Night task")


# --------------------------------------------------------------------------- #
# settle
# --------------------------------------------------------------------------- #


def _kept_threads(engine: Any) -> set[str]:
    from ...harness import reply_record as RR

    try:
        return {str(r.get("thread_id") or "") for r in RR.kept(engine) if not r.get("waiting")}
    except Exception:  # noqa: BLE001
        return set()


def _naive(moment: Any):
    from datetime import timezone

    if moment is None:
        return None
    if getattr(moment, "tzinfo", None) is not None:
        return moment.astimezone(timezone.utc).replace(tzinfo=None)
    return moment


def _parse(value: Any):
    from datetime import datetime

    try:
        return _naive(datetime.fromisoformat(str(value).replace("Z", "+00:00")))
    except (TypeError, ValueError):
        return None


def _cost_kind(platform: Any) -> Any:
    """``(provider, model) -> "free" | "plan" | "pay"`` — the model team's
    own classification (``agents/model_team.cost_type``); "" when unsure."""
    from ...agents import model_team as MT

    def kind(provider: str, model: str) -> str:
        if not provider:
            return ""
        try:
            from ...providers.egress import peer_gone_name

            if peer_gone_name(provider, getattr(platform, "providers", None)):
                # Next leaps 42-a review round 7: asked FIRST: a model a
                # paired computer no longer shares reads "pay" below, which
                # is untrue; no cost word is said for it.
                return ""
            return str(MT.cost_type(platform, provider, model) or "")
        except Exception:  # noqa: BLE001 — a word, never a crash
            return ""

    return kind


def _branch_numbers(git: "dict[str, str] | None") -> dict[str, Any]:
    """The branch's numbers (``branches.branch_summary``), {} when they
    cannot be read. BLOCKING; never raises."""
    from ...harness import branches as B

    if not git:
        return {}
    try:
        return B.branch_summary(git)
    except Exception:  # noqa: BLE001 — a gone folder, a git that fails: no numbers
        log.debug("night task branch numbers unreadable", exc_info=True)
        return {}


async def _settle_morning(d: Any, task: dict[str, Any], thread: str, git: "dict[str, str] | None",
                          state: str, messages: list[dict[str, Any]], fin: Any, tests_trusted: bool,
                          stopped_by_emergency: bool, notes: "list[tuple[str, str]]", *,
                          local_only: bool = False, picture: "dict[str, Any] | None" = None) -> str:
    """v1.399.0 (N2): one ended night task's COMMIT and its MORNING FACTS.

    * THE COMMIT (decision 2): the task's work is committed to its own branch
      by Iron Jarvis itself (``build_git.commit_for_night`` — the Commit
      button's machinery under the session's git lock; never a push, never a
      merge) with the task's words as the message (``night_morning.
      commit_message``) — whatever it ended as, so a failed or needs-you
      task's work is not lost. Nothing changed: no commit. Emergency stop:
      no commit (it stops what runs by itself; the work stays in its branch
      folder). A commit git refuses is a note in words.
    * THE FACTS the summary reads (``NightTaskRecord.morning_json``): the
      finish check's test verdict (and whether it can be trusted), the
      branch's numbers (``branches.branch_summary``, after the commit), the
      usage per account (each reply line's receipt), the commit.
    * v1.513.0 (second review T7): a task that would end "done" with nothing
      changed (nothing to commit, its branch carries nothing over its base)
      and no check passed ends "needs you" with one plain line
      (``night.ended_doing_nothing``) — never "Last night: 1 done" over a
      task that only read a few files.

    Appends its notes to ``notes``; returns the task's state (``state``, or
    "needs you" for the case above). Never raises."""
    from ...harness import night_morning as M
    from .build_git import commit_for_night

    platform = d.platform
    engine = platform.engine
    tid = task["id"]
    branch = str((git or {}).get("branch") or task.get("branch") or "")
    commit: "dict[str, Any] | None" = None
    commit_note = ""
    from ...harness import night_commit as NC

    left_out: list[dict[str, Any]] = []
    #: Nothing to commit and none of the cases that still had work (T7).
    nothing_changed = False
    try:
        if git:
            if stopped_by_emergency:
                commit_note = M.EMERGENCY_NOT_COMMITTED
            else:
                # 21-b review: a fix to Iron Jarvis itself commits with its
                # title line only (its rules and report stay out of git).
                from ...improve.self_fix import commit_words

                done = await commit_for_night(d, thread, M.commit_message(commit_words(task), state))
                left_out = [x for x in (done.get("left_out") or []) if isinstance(x, dict)]
                if done.get("committed") and done.get("sha"):
                    commit = {"sha": str(done["sha"]), "subject": str(done.get("subject") or ""),
                              "files": int(done.get("files") or 0)}
                    notes.append(("commit", M.commit_note_words(branch, commit["sha"])))
                    if done.get("note"):
                        notes.append(("info", str(done["note"])))
                elif done.get("committed"):
                    # Git made the commit, but reading HEAD right after came
                    # back empty: recover the night commit off the branch
                    # instead of silently dropping its commit_sha.
                    from .build_git import _night_commit_on_branch

                    recovered = await asyncio.to_thread(_night_commit_on_branch, git)
                    if isinstance(recovered, dict) and recovered.get("sha") and not (
                            await asyncio.to_thread(N.commit_kept_by_another, engine,
                                                    str(recovered.get("sha") or ""), tid)):
                        commit = dict(recovered)
                        notes.append(("commit", M.commit_note_words(branch, commit["sha"])))
                        if done.get("note"):
                            notes.append(("info", str(done["note"])))
                    else:
                        commit_note = str(done.get("note") or "")
                elif done.get("nothing") and left_out:
                    # v1.399.0 review: everything it changed was left out (a
                    # secret, a huge file): nothing committed — never "Nothing
                    # changed" beside files that did change.
                    commit_note = "Nothing was committed."
                elif done.get("nothing") and task.get("commit_sha"):
                    # Iron Jarvis stopped after this task's commit and before
                    # the task was marked ended: the settle runs again, finds
                    # nothing new, and the commit it made is still its commit.
                    prior = (task.get("morning") or {}).get("commit")
                    commit = dict(prior) if isinstance(prior, dict) and prior.get("sha") else {
                        "sha": str(task["commit_sha"]), "subject": "", "files": 0}
                elif done.get("nothing") and isinstance(done.get("recovered"), dict) and not (
                        await asyncio.to_thread(N.commit_kept_by_another, engine,
                                                str(done["recovered"].get("sha") or ""), tid)):
                    # v1.399.0 review: the same, when the stop came before even
                    # the RECORD of the commit was written — the branch's own
                    # newest commit carries the night trailer. 12-b: never an
                    # EARLIER task's commit (a carry-on that changed nothing).
                    commit = dict(done["recovered"])
                    notes.append(("commit", M.commit_note_words(branch, commit["sha"])))
                elif done.get("nothing"):
                    commit_note = ((M.TRY_ON_NONE_NOTE if state == N.FAILED else M.TRY_ON_NOTE)
                                   if task.get("try_on") else M.NOTHING_CHANGED)
                    nothing_changed = True
                else:
                    commit_note = str(done.get("note") or "")
            if left_out:
                said = NC.left_out_words(left_out)
                commit_note = f"{commit_note} {said}".strip() if commit_note else said
            if commit_note:
                notes.append(("commit", commit_note))
        numbers = await asyncio.to_thread(_branch_numbers, git)
        # v1.513.0 (second review T7): only on the branch's own word that it
        # holds nothing (unreadable numbers decide nothing).
        empty_branch = bool(numbers) and not int(numbers.get("files") or 0) and not int(numbers.get("ahead") or 0)
        # 12-b: a task that CARRIES ON a session finds the earlier work on its
        # branch; that work is not this task's, so its own "nothing changed"
        # is the whole answer.
        if nothing_changed and (empty_branch or task.get("continue_thread")) and N.ended_doing_nothing(
                state, fin, changed=False, try_on=bool(task.get("try_on"))):
            state = N.NEEDS_YOU
            notes.append(("did_nothing", N.DID_NOTHING_WORDS))
        usage = await asyncio.to_thread(M.usage_by_account, messages, _cost_kind(platform))
        tests = N.finish_tests(fin)  # as LAST seen (v1.513.0, lead review of T5)
        facts: dict[str, Any] = {
            "tests": tests,
            "tests_trusted": bool(tests_trusted),
            "files": int(numbers.get("files") or 0),
            "added": int(numbers.get("added") or 0),
            "removed": int(numbers.get("removed") or 0),
            "ahead": int(numbers.get("ahead") or 0),
            "uncommitted": int(numbers.get("uncommitted") or 0),
            "remote": str(numbers.get("remote") or ""),
            "usage": usage,
            "commit": commit,
            "commit_note": commit_note,
            # v1.399.0 review: what the commit left out (kept in the branch
            # folder, uncommitted), and whether the session was Local only.
            "left_out": left_out[: NC.MAX_LEFT_OUT_KEPT],
            "left_out_count": len(left_out),
            "local_only": bool(local_only),
            # 27-c (R5.18): the after picture its settle step took of the
            # folder's page (``evidence_tools.after_night_task``), or why
            # there is none ("" when its work changed no screen file).
            "picture": (picture or {}).get("picture"),
            "picture_note": str((picture or {}).get("note") or ""),
        }
        await asyncio.to_thread(N.set_morning, engine, tid, facts, commit_sha=(commit or {}).get("sha", ""))
    except Exception:  # noqa: BLE001 — the morning never breaks the settle
        log.warning("night task %s: its morning facts could not be kept", tid, exc_info=True)
    return state


#: v1.399.0: a night whose summary is made this long after it (an upgrade
#: finding older nights) is listed but never announced.
ANNOUNCE_WITHIN_DAYS = 1


def _recent(key: str, now: Any) -> bool:
    """Is night ``key`` (a local date) tonight's or last night's? Only those
    are announced."""
    from datetime import timedelta

    try:
        return key >= (now.date() - timedelta(days=ANNOUNCE_WITHIN_DAYS)).isoformat()
    except Exception:  # noqa: BLE001
        return False


async def _announce_night(platform: Any, key: str, rows: list[dict[str, Any]],
                          answers: "list[dict[str, Any]] | None" = None, passed: int = 0) -> bool:
    """``build.night_summary`` — the night's ONE notice (the bell, the tray,
    the phone's one message). True when it was published. Never raises.
    25-c: ``passed`` — "5 passed: merge them in the app." (it merges
    nothing, D-25.2)."""
    from ...core.events import EventType
    from ...harness import night_morning as M

    try:
        bus = getattr(platform, "event_bus", None)
        if bus is None:
            return False
        await bus.publish(EventType.BUILD_NIGHT_SUMMARY, M.notice_payload(key, rows, answers, passed),
                          session_id=None)
        return True
    except Exception:  # noqa: BLE001 — the night's record stands without its notice
        log.warning("announcing night %s's summary failed", key, exc_info=True)
        return False


def _mark_local_only(engine: Any, rows: list[dict[str, Any]], *, tasks: bool = False) -> list[dict[str, Any]]:
    """v1.399.0 review: a row whose session is Local only NOW (the user may
    turn it on after the task ended) is marked so too — the notice never
    carries its words. ``tasks`` (a night summary's rows): review 9 of 25-c,
    a row whose task holds Local only work by a session it names
    (``board.local_only_rows``: the Local only session whose card it was
    queued from) is marked too. BLOCKING; never raises."""
    from ...providers.egress import thread_local_only_or_unread

    out: list[dict[str, Any]] = []
    for r in rows:
        r = dict(r)
        if not r.get("local_only") and r.get("thread_id"):
            try:
                # H-14: fail closed (``thread_local_only`` swallowed a failure as "no").
                if thread_local_only_or_unread(engine, str(r["thread_id"])):
                    r["local_only"] = True
            except Exception:  # noqa: BLE001 — unreadable: the safer reading
                r["local_only"] = True
        out.append(r)
    if tasks:
        from ...harness.board import local_only_rows

        out = local_only_rows(engine, out)
    return out


def _answers_of(engine: Any, key: str) -> list[dict[str, Any]]:
    """26-d: night ``key``'s overnight review-comment runs, each marked Local
    only when its session is Local only NOW (as a task's row is). BLOCKING;
    never raises."""
    from ...harness import pr_comments_night as PN

    try:
        return _mark_local_only(engine, PN.entries_for(engine, key))
    except Exception:  # noqa: BLE001 — the notice goes without them
        log.warning("night %s's review-comment runs could not be read", key, exc_info=True)
        return []


def _passed_of(engine: Any, key: str, rows: list[dict[str, Any]]) -> int:
    """25-c: how many of night ``key``'s tasks Merge all that passed would
    merge (``night_land.night_land_view``: no git call; a fix to Iron Jarvis
    itself never counts). BLOCKING; never raises (0 when unreadable)."""
    from .night_land import night_land_view

    try:
        return int(night_land_view(engine, key, rows).get("green") or 0)
    except Exception:  # noqa: BLE001 — the notice goes without the count
        log.warning("night %s's passed count could not be read", key, exc_info=True)
        return 0


async def _announce_once(platform: Any, key: str) -> bool:
    """Announce night ``key``'s made summary ONCE, if it was not yet
    (v1.399.0 review). The claim is written FIRST (``claim_notice``: a phone
    never gets the night's message twice, even from two passes), and given
    back when the publish fails, so the next pass tries again — a summary
    made but never announced (Iron Jarvis stopped between the two, a claim
    the database refused) is announced on the next pass, not never. A stop
    between the claim and the publish loses that one notice (the Last night
    view still holds the night): at most once, on purpose."""
    from ...harness import night_morning as M

    engine = platform.engine
    summary = await asyncio.to_thread(M.get_summary, engine, key)
    if summary is None or summary.get("notified"):
        return False
    if not await asyncio.to_thread(M.claim_notice, engine, key):
        return False
    rows = await asyncio.to_thread(_mark_local_only, engine, list(summary.get("rows") or []), tasks=True)
    # 26-d: the night's review comments answered overnight, in the same notice.
    answers = await asyncio.to_thread(_answers_of, engine, key)
    # 25-c (R5.17, D-25.2): how many passed, read with no git call (Merge all
    # that passed's own count): the phone says so and merges nothing.
    passed = await asyncio.to_thread(_passed_of, engine, key, list(summary.get("rows") or []))
    if await _announce_night(platform, key, rows, answers, passed):
        return True
    await asyncio.to_thread(M.release_notice, engine, key)
    return False


async def morning_pass(d: Any, settled: "list[str] | None" = None) -> list[str]:
    """v1.399.0 (N2): make each night's ONE Last night summary when it is
    READY — the night's last task ended (nothing of that night runs, and
    nothing queued can still start in its window: Emergency stop holds every
    queued task), or its window closed — whichever comes first. The rows are
    built from the records (``night_morning.rows_for_night``), never by a
    model. A summary is announced ONCE (``build.night_summary``; only
    tonight's or last night's — older nights an upgrade finds are listed
    quietly), a task of a made night that ends later brings its row up to
    date (no second notice), and the newest ``KEEP_NIGHTS`` are kept.
    Returns the nights made."""
    from ...harness import night_morning as M

    platform = d.platform
    engine = platform.engine
    config = platform.config
    settled_ids = set(settled or [])
    start, end = N.window_of(config)
    now = N.now_local()
    current = M.night_key(now, start, end) if N.window_open(config, now) else ""
    tasks = await asyncio.to_thread(N.list_tasks, engine)
    # Next leaps 12-a: a task the phone started tells its own ending to the
    # phone (``phone_code.deliver``); it is never in a night's summary too —
    # one notice per outcome — and never holds one back.
    # 12-c: so does a task a paired computer started (its ending goes home).
    tasks = [t for t in tasks if not t.get("from_phone") and not t.get("from_peer")]
    queued = any(t["state"] == N.QUEUED for t in tasks)
    emergency = _emergency(d)
    by_night: dict[str, list[dict[str, Any]]] = {}
    for t in tasks:
        if t["state"] == N.QUEUED:
            continue
        key = M.task_night(t, start, end)
        if key:
            by_night.setdefault(key, []).append(t)
    # 26-d: a night whose only work was review comments answered overnight
    # gets its summary too; a night is not ready while one of them runs.
    from ...harness import pr_comments_night as PN

    answers = await asyncio.to_thread(PN.entries_by_night, engine)
    # 26-d review: while any folder's "Answer review comments overnight" is
    # on, tonight's comments may be answered until the window closes, so
    # tonight's ONE notice waits for it (as it waits for a queued task).
    answering = bool(current) and not emergency and bool(await asyncio.to_thread(PN.switched_on, engine))
    # 26-d review: a night older than every kept summary, once KEEP_NIGHTS
    # are kept, would be made and pruned again on every pass: it is left.
    kept = await asyncio.to_thread(M.summary_nights, engine)
    floor = min(kept) if len(kept) >= M.KEEP_NIGHTS else ""
    made: list[str] = []
    for key in sorted(set(by_night) | set(answers)):
        group = by_night.get(key, [])
        if floor and key < floor and key not in kept:
            continue
        rows = M.rows_for_night(group, key, start, end)
        if await asyncio.to_thread(M.has_summary, engine, key):
            # v1.399.0 review: a row is brought up to date when its task ENDED
            # since (or a task of that night is new) — read off the records,
            # not only off this pass's own settle: a stop between a task's
            # end and the pass that would refresh its row left it "still
            # running" in the Last night view for good.
            if any(t["id"] in settled_ids for t in group) or await asyncio.to_thread(
                    M.rows_differ, engine, key, rows):
                await asyncio.to_thread(M.refresh_summary, engine, key, rows)
        else:
            if any(e.get("state") == PN.RUNNING for e in answers.get(key, [])):
                continue  # 26-d: review comments are still being answered
            if key == current:
                if not group or answering:
                    continue  # 26-d: comments may still come tonight; the morning tells them
                if any(t["state"] == N.RUNNING for t in group):
                    continue  # the night's work goes on
                if queued and not emergency:
                    continue  # a queued task still starts in this window
            if await asyncio.to_thread(M.make_summary, engine, key, rows):
                made.append(key)
        # v1.399.0 review: a made summary not yet announced is announced here
        # — the one just made, and one a stop or a refused claim left behind.
        if _recent(key, now):
            try:
                await _announce_once(platform, key)
            except Exception:  # noqa: BLE001 — the next pass tries again
                log.warning("night %s's notice could not be sent yet", key, exc_info=True)
    if made:
        await asyncio.to_thread(M.prune, engine)
        await asyncio.to_thread(PN.prune, engine)
    return made


def _merge_reversed(facts: dict[str, Any]) -> bool:
    from ...harness.landing import merge_reversed

    return merge_reversed(facts)


def _session_facts(engine: Any, thread_ids: list[str],
                   pushed_at: "dict[str, str] | None" = None) -> dict[str, dict[str, Any]]:
    """Each night session's branch as it is NOW (the buttons: pushed, a pull
    request, the folder thrown away), off its stored git facts — no git
    call. ``pushed_at`` (26-d review), when given, gets each session's last
    push from Iron Jarvis (UTC), kept off the screen's keys. BLOCKING."""
    from sqlmodel import select as _select

    from ...core.db import session_scope
    from ...core.models import ChatThreadRecord
    from ...harness import branches as B
    from ...phone.presses import pressed_lines

    out: dict[str, dict[str, Any]] = {}
    ids = [t for t in thread_ids if t]
    if not ids:
        return out
    with session_scope(engine) as db:
        rows = db.exec(_select(ChatThreadRecord).where(ChatThreadRecord.id.in_(ids))).all()  # type: ignore[attr-defined]
        for row in rows:
            facts = B.facts_of(S._setup(row)) or {}
            out[row.id] = {
                "exists": True,
                "archived": bool(getattr(row, "archived_at", None)),
                "has_branch": bool(facts),
                "removed": bool(facts.get("removed_at")),
                "pushed": bool(facts.get("pushed_at")),
                "pr_url": str(facts.get("pr_url") or ""),
                "merged": bool(facts.get("merged_at")),
                # 25-a: where Merge (or Merge all) put it, and whether a
                # Merge all's Undo reversed it since (its commits stay in history).
                "merged_into": str(facts.get("merged_into") or ""),
                "merge_reversed": _merge_reversed(facts),
                # Next leaps 11-b: "Pushed, pressed on Pocket." — a press
                # made on a paired phone, from the record (``phone/presses``).
                "pressed": pressed_lines(facts),
            }
            if pushed_at is not None:
                pushed_at[row.id] = str(facts.get("pushed_at") or "")
    return out


def _pushed_after(pushed_at: Any, ended_at: Any) -> bool:
    """26-d review: the branch was pushed after an overnight run ended (both
    UTC: the git facts' naive ISO, the run's ``…Z``). Never raises."""
    from datetime import datetime, timezone

    def at(v: Any) -> "datetime | None":
        try:
            moment = datetime.fromisoformat(str(v or "").strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)

    pushed, ended = at(pushed_at), at(ended_at)
    return pushed is not None and ended is not None and pushed > ended


def summaries_view(d: Any) -> dict[str, Any]:
    """``GET /build/night/summaries``: the made summaries, newest night first
    (the newest is "Last night"), each row with its session's branch as it is
    now. BLOCKING."""
    from ...harness import night_morning as M

    engine = d.platform.engine
    nights = M.list_summaries(engine)
    gone = {"exists": False, "archived": False, "has_branch": False, "removed": False, "pushed": False,
            "pr_url": "", "merged": False, "merged_into": "", "merge_reversed": False, "pressed": []}
    # 26-d: each night's review comments answered overnight, read off their
    # records, each with its session as it is now (Open, and whether the
    # branch was pushed since). ONE read for the tasks' and the answers' sessions.
    from ...harness import pr_comments_night as PN

    answers = PN.entries_by_night(engine)
    shown = [e for n in nights for e in answers.get(n["night"], [])]
    ids = [str(r.get("thread_id") or "") for n in nights for r in n["rows"]]
    ids += [str(e.get("thread_id") or "") for e in shown]
    when: dict[str, str] = {}
    live = _session_facts(engine, ids, when)
    # 26-d review: whether Push and reply still waits is read from the
    # comments' own record (a reply drafted, not posted), never from
    # "pushed"; "pushed since" is a push after the run ended.
    waits = PN.replies_waiting(engine, [str(e.get("id") or "") for e in shown if int(e.get("done") or 0)])
    for n in nights:
        n["answers"] = []
        for e in answers.get(n["night"], []):
            session = live.get(str(e.get("thread_id") or ""), gone)
            e = {**e, "pushed_since": _pushed_after(when.get(str(e.get("thread_id") or "")), e.get("ended_at")),
                 "waiting": int(waits.get(str(e.get("id") or ""), 0))}
            n["answers"].append({**e, "words": PN.entry_words(e), "session": session})
        if n["answers"]:
            n["words"] = M.notice_words(n["rows"], n["answers"])
        for r in n["rows"]:
            r["session"] = live.get(str(r.get("thread_id") or ""), gone)
            r["usage_words"] = [M.usage_words(u) for u in r.get("usage") or []]
        # 25-a: Merge all that passed — the head line's numbers and the
        # night's merges, read off the records (no git call; the preview reads git).
        try:
            from .night_land import night_land_view

            n["land"] = night_land_view(engine, n["night"], n["rows"])
        except Exception:  # noqa: BLE001 — the summary stands without its merge line
            log.warning("night %s's merge line could not be read", n.get("night"), exc_info=True)
            n["land"] = None
    return {"nights": nights, "keep": M.KEEP_NIGHTS}


async def settle_running(d: Any) -> list[str]:
    """Settle every RUNNING night task whose turn is over: its ended state
    and notes from its reply line (``night.outcome_of``), its slot given
    back. A task whose turn still runs keeps going (stopped by the loop only
    when it runs :data:`OVERRUN_GRACE_S` past its limit); one waiting on its
    account, or on a resume after a restart, keeps waiting (unless Emergency
    stop is on). Returns the ids settled."""
    from ...core.ids import utcnow
    from ...core.turns import TURNS
    from ...harness import branches as B
    from ...harness.main_env import find as find_main_env
    from .build import _STARTING, _running_turn, _setup_of, may_move_in_group

    platform = d.platform
    engine = platform.engine
    running = await asyncio.to_thread(N.rows_in, engine, N.RUNNING)
    if not running:
        return []
    # A turn's notes are written off its loop (``NightTurn.note``): the ones
    # still being written land before any task is judged from its notes.
    await asyncio.to_thread(N.flush_notes, 5.0)
    emergency = _emergency(d)
    kept = await asyncio.to_thread(_kept_threads, engine)
    now = _naive(utcnow())
    settled: list[str] = []
    for task in running:
        tid, thread = task["id"], task["thread_id"]
        if tid in _STARTING_TASKS:
            continue
        if not thread:
            started = _parse(task.get("started_at"))
            if started is not None and now is not None and (now - started).total_seconds() < NO_SESSION_GIVE_UP_S:
                continue
            await asyncio.to_thread(N.add_note, engine, tid, "error",
                                    "Iron Jarvis stopped before this task's session was made.")
            await asyncio.to_thread(N.finish_task, engine, tid, N.FAILED, event_bus=getattr(d.platform, "event_bus", None))
            _release(d, tid)
            settled.append(tid)
            continue
        turn = _running_turn(d, thread)
        if not turn and task.get("turn_id"):
            # TurnLogs._drive sets lg.status = "done" before persist_now and
            # done callbacks (ran_later, forget_unattended_turn) finish; wait
            # until the driver task itself has completed before settling.
            from .chat import _turn_logs

            lg = _turn_logs(d).get(str(task["turn_id"]))
            if lg is not None and lg.task is not None and not lg.task.done():
                turn = lg.turn_id
        if turn or thread in _STARTING:
            _keep_held(d, tid)
            if (turn and (emergency or N.task_has_stop(task))
                    and turn in N.unattended_turns()):
                # Second review T1 (v1.512.0): a task the user stopped (or
                # Emergency stop) whose turn still runs is stopped HERE too —
                # belt and braces for any path that wrote the note before the
                # turn existed. Only a turn Iron Jarvis started by itself
                # (never one the user typed into the session). It settles
                # once the turn is over.
                _stop_turn(turn, by=_stop_author_of(task, emergency))
                continue
            # The backstop counts THIS turn's own time (a reply carried on
            # after a restart starts a new turn; the hours Iron Jarvis was
            # off are never counted — the reply cap's own rule).
            from .chat import _turn_logs

            lg = _turn_logs(d).get(turn) if turn else None
            started = _naive(getattr(lg, "started_at", None)) if lg is not None else None
            # v1.398.0 review: what is LEFT of the task's limit (its earlier
            # turns' time counts), never a fresh limit per turn. Third plan
            # NA7: once per round of a task tried on more models than run at
            # once (each attempt has its own limit from when IT starts; one
            # that waited its turn is never stopped for the wait).
            after_s = N.overrun_after_s(task, platform.config, OVERRUN_GRACE_S)
            if (turn and started is not None and now is not None
                    and (now - started).total_seconds() > after_s):
                # The backstop: the reply cap ends a reply at a step
                # boundary; a step that never returns is stopped here —
                # v1.398.0 review: the STEP itself too (a turn's Stop waits
                # for the step in flight, so a hung command ran on for its
                # whole deadline).
                # Fourth plan G27 (CS6): Iron Jarvis's time limit stopped it —
                # never "stopped by you" on the step's row or the reply.
                from ...core.turns import STOP_BY_TIME_LIMIT
                from ...harness.stall import running_steps, stop_step

                for call_id in running_steps(turn):
                    stop_step(turn, call_id, by=STOP_BY_TIME_LIMIT)
                if TURNS.stop(turn, by=STOP_BY_TIME_LIMIT):
                    await asyncio.to_thread(
                        N.add_note, engine, tid, "limit",
                        f"Stopped: it ran past its {N.task_minutes(platform.config)}-minute limit.",
                    )
            continue
        row = await asyncio.to_thread(S.get_row, engine, thread)
        if row is None:
            await asyncio.to_thread(N.add_note, engine, tid, "stopped", "Its coding session was deleted.")
            await asyncio.to_thread(N.finish_task, engine, tid, N.STOPPED, event_bus=getattr(d.platform, "event_bus", None))
            _release(d, tid)
            settled.append(tid)
            continue
        setup = _setup_of(row)
        task = await asyncio.to_thread(N.get_task, engine, tid) or task
        stopping = emergency or N.task_has_stop(task)
        # v1.398.0 review: the boot's resume pass may still carry a cut-off
        # reply on — only until that pass has run (a reply it did not carry
        # on would otherwise hold the task "running", its slot and the PC's
        # keep-awake, forever).
        resume_pending = thread in kept and not getattr(platform, "build_resume_done", False)
        if not stopping and resume_pending:
            _keep_held(d, tid)
            continue
        waiting = bool(setup.get("account_wait"))
        # Next leaps 12-a: a task the phone started waits on its account by
        # day too (it runs now). Review 4: only within what was left of its
        # time limit when the wait began, and never for a reset that comes
        # after that (``N.wait_over``) — the night window bounds a night
        # task's wait; nothing else would end this one, and it held its slot
        # and the PC awake until the reset, days for a weekly limit. Review
        # 5: while the wait loop may still move it to another account of its
        # group (the card: "…, in the same group, takes over"), only the time
        # limit ends it — whichever loop looks first.
        past = waiting and N.wait_over(task, setup.get("account_wait"), platform.config, now,
                                       movable=may_move_in_group(platform, setup))
        if (not stopping and waiting and not past and N.may_run_now(task, platform.config)
                and N.minutes_left(task, platform.config) >= 1.0):
            # Waiting on its account's reset (Resume when ready carries it
            # on, inside the window): still the night's task.
            _keep_held(d, tid)
            continue
        forced: "list[tuple[str, str]]" = []
        if waiting:
            # Stopped (Emergency stop, the user's Cancel), the window closed,
            # or its time is used up: its wait must not carry it on later —
            # by day, under the night's posture.
            await asyncio.to_thread(S.update, engine, thread, setup={"account_wait": None})
            if not stopping:
                forced.append(("account", N.WAIT_WINDOW_CLOSED if not N.may_run_now(task, platform.config)
                               else N.WAIT_PAST_LIMIT if past else N.WAIT_TIME_USED_UP))
        if thread in kept:
            # v1.398.0 review: a cut-off reply nothing carried on is never
            # carried on later (a later boot would run it under the user's
            # own posture, a day late): Retry is on the session's page.
            from ...harness import reply_record as RR

            for rec in await asyncio.to_thread(RR.kept, engine):
                if str(rec.get("thread_id") or "") == thread:
                    await asyncio.to_thread(RR.drop, engine, str(rec.get("turn_id") or ""))
        # The transcript is up to 200 lines of JSON: parsed off the loop.
        messages = await asyncio.to_thread(S._messages, row)
        line = N.last_reply_line(messages)
        state, notes = N.outcome_of(task, line)
        if forced:
            state = N.STOPPED
            notes = [*forced, *notes]
        if emergency and state != N.STOPPED:
            state = N.STOPPED
            notes.append(("emergency", N.EMERGENCY_NOTE))
        git = B.facts_of(setup)
        borrowed = None
        # 29-a: a SEALED session's commands ran in its room (with the room's
        # own packages), never with the main folder's environment — no
        # sentence about borrowing it.
        from ...sandbox.room import SETUP_KEY as _ROOM_KEY
        from ...sandbox.room import clean_spec as _room_spec

        was_sealed = _room_spec(setup.get(_ROOM_KEY)) is not None
        # 29-c: bubblewrap's room DID borrow the main folder's environment
        # (read-only), so its record says so like an unsealed task's.
        borrowed_in_room = was_sealed and (_room_spec(setup.get(_ROOM_KEY)) or {}).get("kind") == "bwrap"
        if git and (not was_sealed or borrowed_in_room):
            borrowed = await asyncio.to_thread(
                find_main_env, git.get("checkout", ""), S.folder_of(row), git.get("repo", ""),
                git.get("worktree", ""),
            )
            if borrowed:
                notes.append(("env", "Tests and checks in its branch folder used "
                              f"{borrowed.words()}; nothing was installed."))
        fin = (line or {}).get("finish") if isinstance(line, dict) else None
        tests_trusted = True
        # v1.513.0 (lead review of T5): the tests as LAST seen, never the
        # first run alone (``night.finish_tests``).
        last_tests = N.finish_tests(fin)
        if last_tests:
            words, tests_trusted = tests_record_words(last_tests, borrowed if git else None,
                                                      in_room=borrowed_in_room)
            if not tests_trusted and last_tests == "passed" and state == N.DONE:
                state = N.NEEDS_YOU  # a pass nobody can rely on
            notes.append(("tests", words))
        if git:
            # v1.398.0 review: the user's MAIN folder, compared with what it
            # was when the task started — its commands are not confined to
            # its branch, so a change there is the one thing the morning must
            # never miss ("needs you", a note of its own, ``main_changed``).
            from ...harness import night_guard as G

            moved = await asyncio.to_thread(_main_moved, engine, tid, git, S.folder_of(row))
            if moved:
                notes.insert(0, ("outside", G.changed_words(git.get("main", "") or git.get("repo", ""), moved)))
                if state == N.DONE:
                    state = N.NEEDS_YOU
            elif moved is None:
                notes.append(("info", G.UNCHECKED))
            # 29-a (R3.9): "sealed" is read from the LEDGER — the sealed
            # sentence only when every command row of the task (its turn's and
            # its helpers') says it ran in the room; else the old sentence, and
            # why it was not sealed.
            from ...harness import night_room as NR

            sealed_now, room_words = await asyncio.to_thread(NR.record_words, engine, thread, messages, setup)
            # 29-f (R5.23): "fenced" is read from the ledger the same way, and
            # a fenced task's record never holds the word "sealed".
            from ...harness import night_fence as NF

            fenced_now, fence_words = await asyncio.to_thread(NF.record_words, engine, thread, messages, setup)
            not_fenced_why = _NOT_FENCED_WHY.pop(tid, "")
            if sealed_now:
                notes.append((NR.KIND_SEALED, room_words))
            elif fenced_now:
                _NOT_SEALED_WHY.pop(tid, "")
                notes.append((NF.KIND_FENCED, fence_words))
            else:
                notes.append(("info", G.NOT_CONFINED))
                if fence_words:
                    notes.append((NF.KIND_NOT_FENCED, fence_words))
                if not room_words and not was_sealed:
                    # Never sealed: why, as its start found it (D-29.1).
                    why = _NOT_SEALED_WHY.pop(tid, "")
                    room_words = NR.not_sealed_words(why or NR.STARTED_BEFORE)
                if room_words:
                    notes.append((NR.KIND_NOT_SEALED, room_words))
                if not_fenced_why and not fence_words:
                    # 29-f: its folder's own check did not pass fenced.
                    notes.append((NF.KIND_NOT_FENCED, NF.not_fenced_words(not_fenced_why)))
            # The changed files that run by themselves once the work is taken.
            runs = await asyncio.to_thread(NR.self_running, git.get("worktree", ""), git.get("base_commit", ""))
            if runs:
                notes.append((NR.KIND_RUNS_ITSELF, NR.self_running_words(runs)))
        # v1.399.0 review: Local only (the session's switch, or a turn that
        # ran under it) — the morning's notice never carries its words.
        local_only = setup.get("local_only") is True or any(
            isinstance(m, dict) and isinstance(m.get("route"), dict) and m["route"].get("local_only") is True
            for m in messages
        )
        # 27-c (R5.18): a task whose work changed a screen file gets its after
        # picture of the folder's page HERE, BEFORE its programs end (a sealed
        # room goes with them): the page started from its copy of the folder
        # through core/procs (in its room when sealed, pictured only through
        # the page door), pictured by Iron Jarvis and stopped. Nothing starts
        # under Emergency stop or for a task the user stopped.
        from ...harness import evidence_tools as ET

        page_env = None
        if borrowed:
            from ...sandbox.native import build_env

            page_env = await asyncio.to_thread(lambda: borrowed.apply(build_env()))
        by_emergency = emergency or N.has_note(task, "emergency") or any(k == "emergency" for k, _t in notes)
        picture = await ET.after_night_task(
            platform, task=task, thread=thread, line=line, git=git,
            worktree=str((git or {}).get("worktree") or "") or S.folder_of(row),
            sealed_spec=_room_spec(setup.get(_ROOM_KEY)) if was_sealed else None, local_only=local_only,
            env=page_env,
            stopped=ET.EMERGENCY_WORDS if by_emergency else ET.STOPPED_WORDS if N.task_has_stop(task) else "",
        )
        # What the page's own command changed in the task's copy was put back
        # before the commit below (``evidence_tools.put_back``): said on the
        # row, so the commit's file count is the task's own work.
        for said in ET.put_back_words((picture or {}).get("put_back")):
            notes.append(("info", said))
        # v1.398.0 review: a night task that ENDED leaves nothing running —
        # a dev server or a watcher its commands started in the background
        # ran on all night and into the morning (and Emergency stop stopped
        # the turn, not them). Its session's programs end with it; a window
        # the user has open is spared (``procs.end_session``).
        ended_pids = await asyncio.to_thread(S.end_session_programs, thread)
        if ended_pids:
            notes.append(("info", f"It left {len(ended_pids)} program(s) running in the background; "
                          "they were stopped when it ended."))
        # v1.399.0 (N2, decision 2): Iron Jarvis COMMITS the task's work to
        # its own branch (the Commit button's machinery; never a push, never a
        # merge) — a failed or needs-you task's too, so nothing is lost — and
        # keeps what the morning summary reads, off the records.
        stopped_by_emergency = emergency or N.has_note(task, "emergency") or any(
            k == "emergency" for k, _t in notes)
        state = await _settle_morning(d, task, thread, git, state, messages, fin, tests_trusted,
                                      stopped_by_emergency, notes, local_only=local_only, picture=picture)
        if git:
            # v1.399.0 review: the commit ran the repository's own HOOKS (a
            # post-commit hook can write anywhere), so the user's main folder
            # is read AGAIN after it — the night's own commit moves only its
            # ij/ branch, which the guard never counts.
            from ...harness import night_guard as G

            after = await asyncio.to_thread(_main_moved, engine, tid, git, S.folder_of(row))
            if after and after != moved:
                said = G.changed_words(git.get("main", "") or git.get("repo", ""), after)
                notes = [(k, t) for k, t in notes if k != "outside" and t != G.UNCHECKED]
                notes.insert(0, ("outside", said))
                if not moved:
                    notes.append(("info", "Your main folder changed while Iron Jarvis committed this task's "
                                  "work (a git hook of the repository runs then)."))
                if state == N.DONE:
                    state = N.NEEDS_YOU
        for kind, text in notes:
            await asyncio.to_thread(N.add_note, engine, tid, kind, text)
        await asyncio.to_thread(N.finish_task, engine, tid, state, event_bus=getattr(d.platform, "event_bus", None))
        _release(d, tid)
        settled.append(tid)
    return settled


# --------------------------------------------------------------------------- #
# start
# --------------------------------------------------------------------------- #


#: 29-a: what a SEALED night task's model is told about where its commands run
#: (the question line shows the user's words alone).
SEALED_MODEL_NOTE = (
    "Your commands run in a sealed room: a Linux machine (sh, not Windows) that holds only this task's "
    "copy of the folder at /workspace, with no network and none of the PC's other files. The project's "
    "packages were installed there before you started, and nothing can be downloaded now. A program "
    "cannot be kept running in the background there: run each command with your shell tool and wait for it. "
    "git may not be installed there; you do not need it, because Iron Jarvis commits your work afterwards."
)
#: 29-c: the same for a room bubblewrap made (no image: the PC's own
#: programs, read-only; each command is a room of its own).
SEALED_MODEL_NOTE_BWRAP = (
    "Your commands run in a sealed room with no network: this task's copy of the folder at /workspace (the "
    "only place you can change), and, read-only, this Linux PC's system folders (/usr, /etc, /opt) with their "
    "programs. The main folder's .venv and node_modules, and the folder of the Python or Node they use when it "
    "is installed elsewhere, are there read-only when it has them, and nothing can be downloaded or installed "
    "now. "
    "Most programs installed in the user's home folder are NOT there (uv in ~/.local/bin, cargo in ~/.cargo/bin): "
    "run the .venv's own programs instead (python -m pytest, not uv run pytest). Every command starts fresh "
    "and nothing it leaves running outlives it: run each command with your shell tool and wait for it. Iron "
    "Jarvis commits your work afterwards."
)


#: 29-c (review): said on a bubblewrap night task's tests where an unsealed
#: task's would say NOT TRUSTED (an editable install of the main folder's code
#: that could not be pointed at the branch): that code was never in the room.
MAIN_CODE_NOT_IN_ROOM = "Your main folder's own code was not in the sealed room, only its packages."


def tests_record_words(last_tests: str, borrowed: Any, *, in_room: bool) -> "tuple[str, bool]":
    """A night task's tests sentence for its record, and whether the result
    can be relied on. ``borrowed`` is the main folder's environment its
    tests ran with (``harness/main_env.find``; None: none); ``in_room``:
    29-c's bubblewrap room borrowed it read-only. PURE."""
    from ...harness.main_env import tests_line, untrusted_words

    words = "Its tests passed." if last_tests == "passed" else "Its tests failed."
    if not borrowed or not tests_line(borrowed):
        return words, True
    words += " They ran with your main folder's environment."
    if borrowed.untrusted and in_room:
        # 29-c (review): bubblewrap's room holds the main folder's .venv and
        # node_modules only, never the folder itself, so its code never ran.
        return f"{words} {MAIN_CODE_NOT_IN_ROOM}", True
    if borrowed.untrusted:
        # v1.398.0 review: an editable install of the main folder's code that
        # could not be pointed at the branch.
        return f"{words} {untrusted_words(borrowed)}", False
    return words, True


def sealed_model_note(kind: str) -> str:
    """29-c: what a sealed night task's model is told, by its room's kind
    ("" when it is not sealed); 29-f: "fenced", the fence's own note."""
    if not kind:
        return ""
    if kind == "fenced":
        from ...sandbox.fence import MODEL_NOTE as FENCED_MODEL_NOTE

        return FENCED_MODEL_NOTE
    if kind == "wsl":
        # 29-d: Iron Jarvis's own small Linux (its own programs only).
        from ...sandbox.room_wsl import MODEL_NOTE as SEALED_MODEL_NOTE_WSL

        return SEALED_MODEL_NOTE_WSL
    return SEALED_MODEL_NOTE_BWRAP if kind == "bwrap" else SEALED_MODEL_NOTE


#: 29-a: why each task this process started was not sealed, said at its end.
_NOT_SEALED_WHY: dict[str, str] = {}
#: 29-f: why a task's folder was not fenced when its check was tried and did
#: not pass fenced (nothing is said when there was nothing to try).
_NOT_FENCED_WHY: dict[str, str] = {}
#: 29-a: a night task whose sealed room could not be set up or started fails
#: with these words; nothing ran on the PC instead.
ROOM_FAILED = "Its sealed room could not be set up ({why}), so it did not start. Nothing ran on your PC."


async def _seal_or_say(d: Any, task: dict[str, Any], thread_id: str, git: dict[str, Any]) -> str:
    """The room's kind when sealed ("container", 29-c's "bwrap" or 29-d's "wsl"); "" when
    not. 29-a (R3.9, D-29.1): seal the night task's session when a room works on
    this PC and its folder's room is set up — the setup step (the image, then
    the install on the base commit, the ONE step with the network) runs now,
    stoppable by the task's Cancel and by Emergency stop, then the session is
    marked sealed (its setup and in memory) and its room started. Otherwise
    the task's record says "Not sealed: <why>" and it runs as before. A room
    that cannot be set up or started raises ``CreateRefused`` in words (the
    task fails; nothing ran on the PC)."""
    import threading

    from ...harness import night_room as NR
    from ...sandbox import room as R
    from .build import UNATTENDED_REFUSAL, CreateRefused

    platform = d.platform
    engine = platform.engine
    tid = task["id"]
    if _emergency(d):
        # Nothing starts under Emergency stop (the turn's start refuses the
        # same way): no setup step, no note.
        raise CreateRefused(UNATTENDED_REFUSAL)
    # 29-c (review): the task's other folders, now known, for bubblewrap's
    # room (one it cannot hold runs as before, "Not sealed" and why).
    places = (*NR.session_places(git), ("its folder", str(git.get("checkout") or "")),
              ("Iron Jarvis's own folder", str(platform.config.home)))
    recipe, why = await asyncio.to_thread(NR.decide, platform.config, engine, task, places)
    if recipe is None:
        # Said at the task's end, beside what its commands could reach
        # (``settle_running``); remembered here (bounded: a task whose turn
        # never started leaves its entry, and the oldest go first).
        while len(_NOT_SEALED_WHY) >= 1000:
            _NOT_SEALED_WHY.pop(next(iter(_NOT_SEALED_WHY)))
        _NOT_SEALED_WHY[tid] = why
        # 29-f (R5.23): on Windows, the fence, when this PC's trial and the
        # folder's own check fenced both pass ("fenced"), else "".
        return await _fence_or_say(d, task, thread_id, git)
    home = platform.config.home
    box: dict[str, Any] = {"proc": None, "stop": False}
    lock = threading.Lock()

    def on_spawn(proc: Any) -> bool:
        with lock:
            box["proc"] = proc
            return bool(box["stop"])

    def kill() -> None:
        from ...core import procs

        with lock:
            box["stop"] = True
            proc = box["proc"]
        if proc is not None:
            with contextlib.suppress(Exception):
                procs.kill_tree(proc)

    job = asyncio.ensure_future(asyncio.to_thread(
        NR.prepare, recipe, folder=str(task.get("folder") or ""), git=git, home=home, on_spawn=on_spawn,
    ))
    try:
        while True:
            finished, _ = await asyncio.wait({job}, timeout=1.0)
            if finished:
                break
            if not box["stop"] and (_emergency(d) or await _has_stop(engine, tid)):
                await asyncio.to_thread(kill)
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(kill))
        raise
    try:
        spec = job.result()
    except R.RoomRefused as exc:
        if box["stop"]:
            if _emergency(d):
                raise CreateRefused(UNATTENDED_REFUSAL) from None
            raise _StoppedWhileStarting() from None
        raise CreateRefused(ROOM_FAILED.format(why=NR._why(str(exc)))) from None
    except OSError as exc:  # a program the setup needs could not be started
        raise CreateRefused(ROOM_FAILED.format(why=f"a program it needs could not start ({type(exc).__name__})")) \
            from None
    if box["stop"]:
        if _emergency(d):
            raise CreateRefused(UNATTENDED_REFUSAL)
        raise _StoppedWhileStarting()
    try:
        # 29-b: the night HOLDS its task sealed (its record reads every row):
        # the session's "Sealed room" switch cannot be turned off.
        await asyncio.to_thread(S.update, engine, thread_id, setup={R.SETUP_KEY: spec, R.HOLDS_KEY: ["night"]})
        R.seal(thread_id, spec)
        room = await asyncio.to_thread(R.room_for, thread_id, spec, home=home, engine=engine)
        await asyncio.to_thread(room.start)
    except R.RoomRefused as exc:
        raise CreateRefused(ROOM_FAILED.format(why=NR._why(str(exc)))) from None
    except OSError as exc:
        raise CreateRefused(ROOM_FAILED.format(why=f"its engine could not start ({type(exc).__name__})")) from None
    return str(getattr(room, "kind", "") or "container")


async def _fence_or_say(d: Any, task: dict[str, Any], thread_id: str, git: dict[str, Any]) -> str:
    """29-f (R5.23): "fenced" when this night task's commands will run fenced,
    else "". Only a candidate task (``night_fence.candidate``: Windows, the
    setting on, not a council), only when the fence's trial passed on this PC
    (``fence.status``) and the folder has a check the user said yes to; then
    the session's copy and its own temporary folder are labelled for the
    fence and the folder's own check runs FENCED in that copy, at its base,
    before any model wrote a line (``fence.try_folder``; kept per folder and
    command), stoppable by the task's Cancel and by Emergency stop. Passed:
    the copy is marked fenced (Iron Jarvis's own git there is guarded), the
    session's setup and memory say so. Not passed: the copy's label is put
    back, the record will say "Not fenced: …", and the task runs as before."""
    import threading

    from ...harness import night_fence as NF
    from ...sandbox import fence as F
    from .build import UNATTENDED_REFUSAL, CreateRefused

    platform = d.platform
    engine = platform.engine
    tid = task["id"]
    if not NF.candidate(platform.config, task):
        return ""
    st = await asyncio.to_thread(F.status)
    if not st.get("ready"):
        return ""
    folder = str(task.get("folder") or "")
    check = await asyncio.to_thread(NF.check_for, engine, folder, str(git.get("checkout") or folder))
    worktree = str(git.get("worktree") or "")
    if check is None or not worktree:
        return ""
    row = await asyncio.to_thread(S.get_row, engine, thread_id)
    work = (S.folder_of(row) if row is not None else "") or worktree
    home = platform.config.home

    def remember(why: str) -> None:
        while len(_NOT_FENCED_WHY) >= 1000:
            _NOT_FENCED_WHY.pop(next(iter(_NOT_FENCED_WHY)))
        _NOT_FENCED_WHY[tid] = why

    def env_for() -> "dict[str, str]":
        from ...harness.main_env import find
        from ...sandbox.native import build_env

        env = build_env()
        checkout = str(git.get("checkout") or "")
        found = find(checkout, work) if checkout else None
        return found.apply(env) if found else env

    # A check that failed fenced less than a week ago is not tried again
    # (``fence.try_folder`` would hand the kept failure back): said, and the
    # copy is never labelled for nothing.
    kept = await asyncio.to_thread(F.kept_failure, home, folder, check["command"])
    if kept is not None:
        remember(NF.trial_words(kept))
        return ""
    try:
        spec = await asyncio.to_thread(F.prepare_session, home, thread_id, worktree)
    except F.FenceRefused as exc:
        remember(str(exc))
        return ""
    box: dict[str, Any] = {"proc": None, "stop": False}
    lock = threading.Lock()

    def on_spawn(proc: Any) -> bool:
        with lock:
            box["proc"] = proc
            return bool(box["stop"])

    def kill() -> None:
        from ...core import procs

        with lock:
            box["stop"] = True
            proc = box["proc"]
        if proc is not None:
            with contextlib.suppress(Exception):
                procs.kill_tree(proc)

    try:
        env = await asyncio.to_thread(env_for)
    except Exception:  # noqa: BLE001 — no trial without its environment: the task runs as before
        log.warning("the fence's trial could not read the folder's environment", exc_info=True)
        remember("its folder's tools could not be read for the trial")
        await asyncio.to_thread(F.unlabel_quietly, worktree)
        return ""
    job = asyncio.ensure_future(asyncio.to_thread(
        F.try_folder, home, folder, command=check["command"], copy=work, spec=spec, env=env,
        timeout_s=float(check["timeout_s"]), on_spawn=on_spawn,
    ))
    try:
        while True:
            finished, _ = await asyncio.wait({job}, timeout=1.0)
            if finished:
                break
            if not box["stop"] and (_emergency(d) or await _has_stop(engine, tid)):
                await asyncio.to_thread(kill)
    except asyncio.CancelledError:
        await asyncio.shield(asyncio.to_thread(kill))
        raise
    try:
        trial = job.result()
    except F.FenceRefused as exc:
        trial = None
        why = str(exc)
    else:
        why = NF.trial_words(trial)
    if box["stop"]:
        await asyncio.to_thread(F.unlabel_quietly, worktree)
        if _emergency(d):
            raise CreateRefused(UNATTENDED_REFUSAL)
        raise _StoppedWhileStarting()
    if why:
        remember(why)
        await asyncio.to_thread(F.unlabel_quietly, worktree)
        return ""
    try:
        from ...sandbox import room as R

        await asyncio.to_thread(R.mark_fenced, worktree, home)
        await asyncio.to_thread(S.update, engine, thread_id, setup={F.SETUP_KEY: spec})
        F.fence_session(thread_id, spec)
    except (R.RoomRefused, F.FenceRefused) as exc:
        remember(str(exc))
        await asyncio.to_thread(F.unlabel_quietly, worktree)
        return ""
    return "fenced"


def night_setup(task: dict[str, Any]) -> dict[str, Any]:
    """The coding session's first setup for night task ``task``: its model
    when it names one, and (H-1) ``local_only`` when it was queued inside
    Local only work, so every turn of its session is Local only
    (``egress.effective_local_only`` reads the session's own setup): a model
    off this network is refused by name, the internet tools are not armed.
    Pure."""
    setup = {k: v for k, v in {"provider": task.get("provider"), "model": task.get("model")}.items() if v}
    if task.get("local_only") is True:
        setup["local_only"] = True
    return setup


async def start_task(d: Any, task: dict[str, Any], plan: Any = None) -> bool:
    """Start ONE queued task: its session on a NEW branch (the one create
    path), then its first turn (or its attempts), as Iron Jarvis's own
    (``started_by="night"``). True when it started; a refusal ends the task
    FAILED with the reason in words. The caller holds its slot.

    Next leaps 46-b: ``plan`` (``harness/night_forecast.Decision``) — a
    ``move`` starts the session on another account of the task's group (the
    look ahead's ``account``, validated like any account) and the session's
    first line (its question's ``forecast``) and the Tonight row say why.
    Next leaps 46-c: a ``local`` one (tonight's plan, a task marked "any
    model") starts on that local model the same way; and it starts only while
    the task is still as the pass read it (``N.mark_running``'s ``expect``)."""
    from .build import (
        CreateRefused,
        SessionBusy,
        _setup_of,
        _with_initial_account,
        create_session_row,
        start_build_turn,
    )
    from ...harness import branches as B

    platform = d.platform
    engine = platform.engine
    tid = task["id"]
    from ...harness.night_morning import night_key

    # v1.399.0 (N2): the night it runs in (the morning's summary is per night).
    night = night_key(N.now_local(), *N.window_of(platform.config))
    # Next leaps 46-c: only while it is still the task this pass read and
    # planned (an edit since — a new model, account or words — is never
    # started over: the next pass reads it again).
    if not await asyncio.to_thread(functools.partial(N.mark_running, engine, tid, night, expect=task)):
        return False  # someone else took it (cancelled, started, edited)
    _STARTING_TASKS.add(tid)
    try:
        try:
            if str(task.get("continue_thread") or ""):
                # Next leaps 24-b: a task queued from the board that CARRIES ON
                # a Chat › Code session on its own branch: no new session, its
                # turn starts in that session under the night posture.
                turn_id = await _start_continued(d, task)
                await _after_start(d, task, turn_id)
                return True
            from ...improve import self_fix as SF

            if task.get("source") == SF.NIGHT_SOURCE:
                # Next leaps 21-b: a fix to Iron Jarvis itself starts only while
                # its gate still holds and in the source folder named NOW.
                why = await asyncio.to_thread(SF.start_problem, platform.config, engine, task)
                if why:
                    raise CreateRefused(why)
            if task.get("from_peer"):
                # Next leaps 12-c: work a paired computer started starts only
                # while that pairing, its "Start coding work here" switch and
                # this folder on its list all still hold, read NOW.
                from ...harness import peer_code as PCD

                why = await asyncio.to_thread(PCD.start_problem, platform, task)
                if why:
                    raise CreateRefused(why)
            folder = S.resolved_folder(task["folder"])
            problem = await asyncio.to_thread(S.folder_problem, folder)
            if problem:
                raise CreateRefused(f"This folder cannot be used: {problem}")
            from ...harness import night_forecast as NF

            # Next leaps 46-c (D-46.2): tonight's plan put a task marked "any
            # model" (no model, account, team or council of the user's) on one
            # of the user's own local models — read again now (a paired
            # computer's never; still answering; still on this network). Not
            # so any more: it starts as it is set, as before, and says nothing.
            local_pair: "tuple[str, str] | None" = None
            if (plan is not None and getattr(plan, "kind", "") == NF.LOCAL and task.get("any_model") is True
                    and not N._picked_how(task)):
                to = dict(getattr(plan, "move_to", None) or {})
                pair = (str(to.get("provider") or ""), str(to.get("model") or ""))
                if pair[0] and await asyncio.to_thread(NF.still_local, platform, *pair):
                    local_pair = pair
            if not task.get("try_on"):
                # v1.398.0 review: never pay-per-use beyond the user's limit
                # (attempts and the team apply it to their own models).
                why = await asyncio.to_thread(pay_problem, platform, *(local_pair or _night_pair(platform, task)))
                if why:
                    raise CreateRefused(why)
            if task.get("local_only") is not True and task.get("from_card"):
                # Review 9 of 25-c (H-1): a task queued from a Local only
                # session's card before its task carried the mark (its
                # hand-off is that session's) runs Local only all the same.
                from ...harness.board import local_only_tasks

                if str(tid) in await asyncio.to_thread(local_only_tasks, engine, [task]):
                    task = {**task, "local_only": True}
            setup = night_setup(task)
            if local_pair is not None:
                setup.update({"provider": local_pair[0], "model": local_pair[1]})
            # v1.424.0 (D6): the account the user chose for this task — checked
            # again now (removed or turned off since, Iron-Proxy off, another
            # vendor's account): refused in words, the task FAILED with the
            # reason, never started on another account. None chosen: its
            # vendor's Default, exactly as before.
            account = str(task.get("account") or "")
            if account:
                from ...iron_proxy import choice as _choice

                _row, why = await asyncio.to_thread(
                    _choice.check, platform, account, *_night_pair(platform, task), who="night task",
                )
                if why:
                    raise CreateRefused(why)
            # 46-b (D-46.1): another account of the group, never the user's
            # own pick (``decide`` moves only a task with no account). A move
            # the account checks refuse now (turned off since) starts it on
            # its Default, as before, and says nothing.
            moved = (plan is not None and getattr(plan, "kind", "") == NF.MOVE and bool(plan.account)
                     and not account)
            first_setup = setup
            try:
                setup = await asyncio.to_thread(
                    _with_initial_account, platform, first_setup, plan.account if moved else account,
                )
            except HTTPException:
                if not moved:
                    raise
                moved = False
                setup = await asyncio.to_thread(_with_initial_account, platform, first_setup, "")
            # Next leaps 24-b: a task queued from a Build › Code session's card
            # starts from that session's own branch (its commits), named now.
            start_point = await _start_point(task)
            row, _note = await create_session_row(
                d, folder, title=title_of(task["words"]), setup=setup, branch=True,
                start_point=start_point,
                base=(str(task.get("start_base") or "") or None) if start_point else None,
            )
            # 46-c: a task started on a local model keeps its sentence the same way.
            said = moved or local_pair is not None
            if said and plan.keep:
                await asyncio.to_thread(_keep_moved, engine, tid, plan.keep)
            git = B.facts_of(_setup_of(row)) or {}
            await asyncio.to_thread(
                N.set_session, engine, tid, thread_id=row.id, branch=str(git.get("branch") or ""),
            )
            if not git:
                # v1.398.0 review: a night task ALWAYS works on its own
                # branch (the route refused a folder that cannot have one;
                # this is the folder changing in between). Never in the
                # user's folder itself.
                raise CreateRefused("Its folder can no longer have a branch of its own, so it did not start.")
            # v1.398.0 review: the user's MAIN folder as it is now, to compare
            # when the task ends (its commands are not confined to its branch).
            await asyncio.to_thread(_keep_main_before, engine, tid, git, S.folder_of(row))
            turn_id = "bt_" + secrets.token_hex(8)
            # Second review T1 (v1.512.0): the task is read AGAIN right
            # before its turn starts — a Cancel that landed while the worktree,
            # the snapshot or the session were made found no turn to stop and
            # only wrote its note; the task then ran anyway, unasked.
            if await _has_stop(engine, tid):
                raise _StoppedWhileStarting()
            # 29-a (R3.9): the SEALED ROOM — set up and started now, before
            # any model has written a line (its setup step is stopped by a
            # Cancel or Emergency stop); or the reason it is not sealed.
            sealed = await _seal_or_say(d, task, row.id, git)
            picks = task.get("try_on") or []
            if picks:
                # Next leaps 23-e (D-23.1, D-23.3): "Ask the council" at night —
                # its seats, its check and its reviewer read NOW in the new
                # session (``council_night.prepare_night``); a seat the night
                # may not run is its own "Did not start" row.
                from ...harness import council as _council
                from ...harness import council_night as CN
                from . import build_attempts as BA_routes

                try:
                    prep = await CN.prepare_night(d, row.id, task["words"], picks)
                except _council.CouncilRefused as exc:
                    raise CreateRefused(str(exc)) from None
                body = SimpleNamespace(try_on=[], attachments=[], files=[], skill="", folder_skill="", command="")
                lg = await BA_routes.maybe_start(d, row.id, task["words"], turn_id, body, started_by=N.BY_NIGHT,
                                                 council=prep)
                if lg is None:
                    raise CreateRefused("The models to try it on could not be found in your model menu.")
            else:
                # 26-c (R3.11): a task made from a GitHub issue — the issue's
                # title and words reach the model ONLY inside the one fence
                # (``github_issues.model_note``); a flagged body starts the
                # turn at LOW trust, which ends the task "needs you".
                issue_note, issue_flagged = "", False
                board_note = await asyncio.to_thread(N.model_note_of, engine, tid)
                if task.get("source") == GI.SOURCE_ISSUE:
                    raw = await asyncio.to_thread(GI.outside_json_of, engine, tid)
                    issue_note, issue_flagged = await asyncio.to_thread(
                        functools.partial(GI.model_note, raw, event_bus=getattr(platform, "event_bus", None),
                                          session_id=S.session_id_for(row.id)),
                    )
                # Next leaps 12-a: a task the phone started is that door's
                # own first turn (``N.BY_PHONE``: listed for Emergency stop,
                # the night posture and wait, like the night's own).
                await start_build_turn(
                    d, row.id, task["words"], turn_id,
                    started_by=N.BY_PHONE if task.get("from_phone") else N.BY_NIGHT,
                    # 46-b: the session's first line says why it started on
                    # another account of the group (46-c: or on a local model).
                    forecast_line=plan.line if said else None,
                    model_note="\n\n".join(n for n in (
                        TEAM_NOTE if task.get("team") else "",
                        sealed_model_note(sealed),  # 29-a, 29-c: where its commands run
                        issue_note,
                        # 24-b: Release C's hand-off of the board card's session
                        # (fenced as data when it was written).
                        board_note,
                    ) if n),
                    low_trust=GI.FLAGGED_TRUST if issue_flagged else "",
                )
            await _after_start(d, task, turn_id)
            return True
        except _StoppedWhileStarting:
            # Nothing started: the task ends STOPPED with the user's own note
            # (already written by the Cancel); the caller gives its slot back.
            await asyncio.to_thread(N.finish_task, engine, tid, N.STOPPED, event_bus=getattr(d.platform, "event_bus", None))
            return False
        except CreateRefused as exc:
            why = str(exc)
        except HTTPException as exc:
            why = str(exc.detail)
        except SessionBusy:
            why = "Its session was already busy."
        except Exception as exc:  # noqa: BLE001 — one task never stops the night
            # Third plan NA6: plain words on the row (never an exception's
            # name); the log keeps the detail.
            from ...core.failures import plain_failure

            log.warning("night task %s did not start", tid, exc_info=True)
            why = plain_failure("It could not start because of an internal error.", exc)
        from .build import UNATTENDED_REFUSAL

        if why == UNATTENDED_REFUSAL:
            # v1.398.0 review: Emergency stop turned on while it was starting
            # — STOPPED by it (as every running task is), never "failed".
            await asyncio.to_thread(N.add_note, engine, tid, "emergency", N.EMERGENCY_NOTE)
            await asyncio.to_thread(N.finish_task, engine, tid, N.STOPPED, event_bus=getattr(d.platform, "event_bus", None))
            return False
        await asyncio.to_thread(N.add_note, engine, tid, "error", why)
        await asyncio.to_thread(N.finish_task, engine, tid, N.FAILED, event_bus=getattr(d.platform, "event_bus", None))
        return False
    finally:
        _STARTING_TASKS.discard(tid)


async def _after_start(d: Any, task: dict[str, Any], turn_id: str) -> None:
    """Right after a task's turn started (lifted for 24-b's carry-on): the
    task keeps its turn; a Cancel (or Emergency stop) that landed while the
    turn was being made stops it now, the way the Cancel route stops a running
    one (the settle pass ends the task STOPPED once the turn is over); the
    phone that pressed Start hears it started."""
    platform = d.platform
    engine = platform.engine
    tid = task["id"]
    await asyncio.to_thread(N.set_session, engine, tid, turn_id=turn_id)
    if _emergency(d):
        _stop_turn(turn_id, by=_stop_author_of(None, True))
    elif await _has_stop(engine, tid):
        try:
            now_task = await asyncio.to_thread(N.get_task, engine, tid)
        except Exception:  # noqa: BLE001 — the stop matters more than its author
            now_task = None
        _stop_turn(turn_id, by=_stop_author_of(now_task, False))
    elif task.get("from_phone"):
        # Next leaps 12-a: the phone that pressed Start hears it has
        # started, and on which branch (``phone_code.deliver``).
        from ...harness.phone_code import STEP_STARTED, publish_now

        await publish_now(getattr(platform, "event_bus", None), tid, STEP_STARTED)


#: Next leaps 24-b: why a task that carries on a session did not start.
CONTINUE_GONE = "The coding session it carries on was deleted, so it did not start."
CONTINUE_ARCHIVED = "The coding session it carries on was archived, so it did not start. Unarchive it first."
CONTINUE_NO_BRANCH = (
    "The coding session it carries on no longer has a branch of its own, so it did not start: a night task "
    "never works in your folder itself."
)
#: Said on the morning row (``_NOT_SEALED_WHY``): a session the user started runs as it did by day.
CONTINUE_NOT_SEALED = "it carried on a coding session you started, which runs on this PC as it does by day."
START_FROM_GONE = "The branch it starts from, {branch}, is gone, so it did not start."


async def _start_point(task: dict[str, Any]) -> str:
    """24-b: the commit a task queued from a Build › Code session's card
    starts from — its branch's newest commit NOW — or "" (the folder's
    current branch, as every task). A branch that is gone refuses in words
    (``CreateRefused``). Off the loop."""
    from ...harness import branches as B
    from .build import CreateRefused

    branch = str(task.get("start_from") or "")
    if not branch:
        return ""
    folder = S.resolved_folder(str(task.get("folder") or ""))

    def read() -> str:
        info = B.inspect_folder(folder)
        root = str(info.get("root") or "")
        return B._ref_sha(Path(root), f"refs/heads/{branch}") if root else ""  # noqa: SLF001

    sha = await asyncio.to_thread(read)
    if not sha:
        raise CreateRefused(START_FROM_GONE.format(branch=branch))
    return sha


async def _start_continued(d: Any, task: dict[str, Any]) -> str:
    """24-b: start a task that CARRIES ON a Chat › Code session: the session
    must still be there, not archived, on its own branch with its copy of the
    folder; the pay limit is the session's own model's; a folder whose night
    tasks run in a sealed room refuses unless the session itself is sealed
    (29-b: its own room; a night task never runs unsealed there). Then the task keeps the
    session and branch and the main folder's state, and its turn starts in
    that session (``started_by=night``: the night posture, through
    ``night.running_task_for``). Returns the turn's id; raises
    ``CreateRefused`` in words, ``SessionBusy`` or ``_StoppedWhileStarting``."""
    from ...harness import branches as B
    from ...harness import night_room as NR
    from .build import CreateRefused, _setup_of, start_build_turn

    platform = d.platform
    engine = platform.engine
    tid = task["id"]
    thread = str(task.get("continue_thread") or "")
    row = await asyncio.to_thread(S.get_row, engine, thread)
    if row is None:
        raise CreateRefused(CONTINUE_GONE)
    if getattr(row, "archived_at", None) is not None:
        raise CreateRefused(CONTINUE_ARCHIVED)
    setup = _setup_of(row)
    git = B.facts_of(setup)
    if not git or git.get("removed_at"):
        raise CreateRefused(CONTINUE_NO_BRANCH)
    work = S.folder_of(row)
    problem = await asyncio.to_thread(S.folder_problem, work)
    if problem:
        raise CreateRefused(f"This folder cannot be used: {problem}")
    why = await asyncio.to_thread(pay_problem, platform, *_night_pair(
        platform, {"provider": setup.get("provider"), "model": setup.get("model")}))
    if why:
        raise CreateRefused(why)
    from ...sandbox import room as R

    # 29-b: a session the user sealed runs every command in its own room
    # (or refuses it while the room is not ready), whoever started its turn.
    sealed_session = R.spec_of_setup(setup) is not None
    # Review of 29-c: its copy and repository too (``NR.session_places``).
    recipe, _why = await asyncio.to_thread(NR.decide, platform.config, engine, task, NR.session_places(git))
    if recipe is not None and not sealed_session:
        from .board_act import CONTINUE_SEALED

        if task.get("from_phone"):
            # Next leaps 12-b: a carry-on from the phone says it in the phone's words.
            from ...harness.phone_code import CARRY_SEALED

            raise CreateRefused(CARRY_SEALED)
        raise CreateRefused(CONTINUE_SEALED)
    if not sealed_session:
        while len(_NOT_SEALED_WHY) >= 1000:
            _NOT_SEALED_WHY.pop(next(iter(_NOT_SEALED_WHY)))
        _NOT_SEALED_WHY[tid] = CONTINUE_NOT_SEALED
    await asyncio.to_thread(N.set_session, engine, tid, thread_id=thread, branch=str(git.get("branch") or ""))
    await asyncio.to_thread(_keep_main_before, engine, tid, git, work)
    turn_id = "bt_" + secrets.token_hex(8)
    if await _has_stop(engine, tid):
        raise _StoppedWhileStarting()
    # Next leaps 12-b review: a session that read something flagged earlier (a
    # reply of it at low trust, or a night task of it with the note) carries
    # on at LOW trust: the flagged words ride the conversation this turn
    # continues, under the night posture, with nobody reading its commands.
    # The night's own rule (``start_build_turn`` reads only the RUNNING task's
    # notes, and this task is new), for both doors: the phone and the board.
    flagged = await asyncio.to_thread(
        lambda: N.session_read_flagged(engine, thread, S._messages(row)))  # noqa: SLF001 — its live lines
    await start_build_turn(
        # Next leaps 12-b: a carry-on the phone's Carry on queued is that
        # door's own turn (``N.BY_PHONE``), under the night posture and wait
        # for this turn only, like the night's own.
        d, thread, task["words"], turn_id, started_by=N.BY_PHONE if task.get("from_phone") else N.BY_NIGHT,
        model_note="\n\n".join(n for n in (
            TEAM_NOTE if task.get("team") else "",
            await asyncio.to_thread(N.model_note_of, engine, tid),
        ) if n),
        low_trust=N.LOW_TRUST_CARRIED if flagged else "",
    )
    return turn_id


def _keep_moved(engine: Any, task_id: str, keep: dict[str, Any]) -> None:
    """Next leaps 46-b: a task that started on another account of its group
    keeps the sentence on its Tonight row (written while it is running, so not
    through ``N.set_forecast``, which keeps a QUEUED task's). Never raises."""
    import json as _json

    from ...core.db import session_scope

    try:
        with N._RECORD_LOCK, session_scope(engine) as db:
            row = db.get(N.NightTaskRecord, str(task_id or ""))
            if row is None:
                return
            row.forecast_json = _json.dumps(keep)
            db.add(row)
            db.commit()
    except Exception:  # noqa: BLE001 — the session's first line still says it
        log.warning("a night task's account move could not be kept on its row", exc_info=True)


def _note_line(engine: Any, task_id: str, plan: Any) -> None:
    """H-36: the task's record says why it did not start where it was
    going to (the 95% line) and what it does instead, in the words its row
    says, the read said as a clock time (``forecast.shown``: the record is
    read in the morning). The same words are kept once. Never raises."""
    from ...harness import night_forecast as NF
    from ...providers import forecast as F

    try:
        line = getattr(plan, "line", None) or {}
        keep = getattr(plan, "keep", None) or {}
        words = str(line.get("words") or "")
        if not words:
            return
        words = str(F.shown({"words": words, "read_at": keep.get("read_at") or ""},
                            now=N.now_local()).get("words") or words)
        if getattr(plan, "kind", "") != NF.MOVE:
            words = f"It did not start: {words}"
        N.add_note(engine, task_id, "account", words)
    except Exception:  # noqa: BLE001 — the row still says it
        log.warning("a night task's line note could not be kept", exc_info=True)


def _pass_lock(platform: Any) -> asyncio.Lock:
    """ONE pass at a time per platform (v1.398.0 review): two passes that
    overlapped (the loop's and another caller's) each counted the room before
    either started anything, and together started more than "at most N" — and
    two tasks of one folder."""
    lock = getattr(platform, "_night_pass_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        with contextlib.suppress(Exception):
            platform._night_pass_lock = lock
    return lock


async def night_pass(d: Any) -> dict[str, list[str]]:
    """ONE pass of the night loop (see the module docstring). Serialized per
    platform (:func:`_pass_lock`)."""
    async with _pass_lock(d.platform):
        out = await _night_pass(d)
        await _settle_fixes(d)
        # Next leaps 12-c: the endings owed to the computers that started
        # work here go home (each its own tracked try; never waited on).
        from ...harness.peer_code import owed_pass

        await owed_pass(d.platform)
        return out


async def _settle_fixes(d: Any) -> None:
    """Next leaps 21-b: at the END of every pass (whatever it returned
    early for), each fix to Iron Jarvis itself follows its night task's
    RECORD: running, then ready or failed with the facts read off it — a
    task that ended, or was refused at its start, in this very pass
    included. Never raises."""
    try:
        from ...improve import self_fix as SF

        await asyncio.to_thread(SF.settle, d.platform.engine)
    except Exception:  # noqa: BLE001 — a fix never stops the night
        log.warning("self fix settle failed", exc_info=True)
    start_proof(d)


#: Next leaps 21-c: the ONE proof running in the background (per platform),
#: and the switch that stops it when the daemon goes down (:func:`stop_proof`).
_PROOF_ATTR = "_self_fix_proof_task"
_PROOF_STOP_ATTR = "_self_fix_proof_stop"


def stop_proof(platform: Any) -> None:
    """The daemon goes down: a running proof kills its test child and
    records nothing (it runs again after the next start), and none starts
    after this (the switch is made here when no proof made it yet). Never
    raises."""
    import threading

    try:
        event = getattr(platform, _PROOF_STOP_ATTR, None)
        if event is None:
            event = threading.Event()
            setattr(platform, _PROOF_STOP_ATTR, event)
        event.set()
    except Exception:  # noqa: BLE001 — shutdown never raises
        log.warning("the fix proof's stop could not be set", exc_info=True)


def start_proof(d: Any) -> bool:
    """Next leaps 21-c: a ready fix whose test has not been checked against
    the code before it gets its proof (``self_fix.prove``) on a tracked
    background task, ONE at a time, never inside the night pass's lock (a
    proof may take minutes), only while Self-development is on, Emergency
    stop is not engaged, and the night window is open
    (``harness/night.window_open``, the night shift's own clock). Paced like
    the night review (G7, the plan's pacing table: "Night window, idle"):
    once there is a fix to prove, the task runs it only while Iron Jarvis is
    idle (``night_review.busy_reason``: nothing working, no chat used in the
    last 30 minutes, no night task running); otherwise the next pass tries
    again. True when its task started. Never raises."""
    try:
        platform = d.platform
        config = getattr(platform, "config", None)
        if getattr(config, "self_dev_enabled", False) is not True or _emergency(d):
            return False
        at = N.now_local()
        if not N.window_open(config, at):
            return False  # 21-c review: night window only, never in the working day
        running = getattr(platform, _PROOF_ATTR, None)
        if running is not None and not running.done():
            return False
        loop = asyncio.get_running_loop()
        import threading

        from ...improve import night_review as NR
        from ...improve import self_fix as SF

        stop = getattr(platform, _PROOF_STOP_ATTR, None)
        if stop is None:
            stop = threading.Event()
            setattr(platform, _PROOF_STOP_ATTR, stop)
        if stop.is_set():
            return False  # the daemon is going down

        async def _run() -> None:
            try:
                if await asyncio.to_thread(SF.to_prove, platform.engine) is None:
                    return
                busy = await asyncio.to_thread(NR.busy_reason, d, at)
                if busy:
                    log.debug("self fix proof waits: %s", busy)
                    return  # not idle: the next pass tries again
                await asyncio.to_thread(SF.prove, platform.engine, config, stop=stop.is_set)
            except Exception:  # noqa: BLE001 — tried again at the next pass
                log.warning("self fix proof failed", exc_info=True)

        # Held on the platform (never collected while it runs); ONE at a time.
        setattr(platform, _PROOF_ATTR, loop.create_task(_run()))
        return True
    except Exception:  # noqa: BLE001
        log.warning("self fix proof could not start", exc_info=True)
        return False


async def proof_settled(d: Any) -> None:
    """Wait for the background proof, if one runs (a clean stop; the tests)."""
    task = getattr(getattr(d, "platform", None), _PROOF_ATTR, None)
    if task is not None and not task.done():
        await asyncio.wait({task})


async def _night_pass(d: Any) -> dict[str, list[str]]:
    from .night_comments import answers_pass, settle_answer_orphans

    out: dict[str, list[str]] = {"settled": [], "started": [], "summaries": [], "answers": []}
    # 26-d: an overnight answer run a restart cut off is stopped, in words,
    # before the morning reads the night's runs.
    await settle_answer_orphans(d)
    out["settled"] = await settle_running(d)
    # v1.399.0 (N2): a night whose last task just ended, or whose window has
    # closed, gets its ONE summary now — inside the window or not, Emergency
    # stop or not (the passes below may return early).
    try:
        out["summaries"] = await morning_pass(d, out["settled"])
    except Exception:  # noqa: BLE001 — the morning never stops the night
        log.warning("night summary pass failed", exc_info=True)
    if _emergency(d):
        return out
    await _start_queued(d, out)
    # 26-d (R4.34): review comments answered overnight, in the room the
    # night's tasks left ("Runs at once" counts them too).
    try:
        out["answers"] = await answers_pass(d)
    except Exception:  # noqa: BLE001 — the comments never stop the night
        log.warning("the overnight review-comments pass failed", exc_info=True)
    return out


async def _start_queued(d: Any, out: dict[str, list[str]]) -> None:
    """Start the queued tasks the window (or the phone) lets run, in order,
    while there is room. Adds each started task to ``out["started"]``."""
    from ...harness import night_forecast as NF

    platform = d.platform
    config = platform.config
    engine = platform.engine
    queued = await asyncio.to_thread(N.rows_in, engine, N.QUEUED)
    # Next leaps 12-a (D-12.1): a task the phone started with Start runs NOW,
    # inside every other limit below; the rest wait for the night window.
    queued = [t for t in queued if N.may_run_now(t, config)]
    if not queued:
        return
    running = await asyncio.to_thread(N.rows_in, engine, N.RUNNING)
    # Third plan NA7 (decision G12): "Night tasks at once" counts REPLIES — a
    # task tried on several models runs up to that many of its attempts at a
    # time (``night.task_weight``; the rest wait their turn inside it).
    # 26-d review: an overnight review-comments run is one reply too — the
    # same count ``night_comments.answers_pass`` takes its room from.
    from .night_comments import live_runs

    room = N.max_at_once(config) - sum(N.task_weight(t, config) for t in running) - live_runs()
    busy = {S.folder_key(t["folder"]) for t in running}
    if room <= 0:
        return
    # Next leaps 46-c (R5.39): tonight's plan, made again on every pass (so
    # after each task ends, with the new window reads): the tasks in their
    # order across the accounts of each one's group and, for a task marked
    # "any model", the user's own local models. Each task below starts where
    # it places it.
    tonight = await asyncio.to_thread(NF.plan_tonight, platform, queued, running, N.now_local())
    for task in queued:
        weight = N.task_weight(task, config)
        if room <= 0:
            break
        key = S.folder_key(task["folder"])
        if key in busy:
            continue  # one per folder: it waits for the folder's task to end
        if weight > room:
            break  # it waits for room (the tasks after it keep their order)
        # Next leaps 46-b: will it run its account out? Held for the user's
        # press (Start anyway / Wait for the reset) — skipped, the tasks after
        # it go on — or started on another account of its group.
        plan = await asyncio.to_thread(NF.decide, platform, task, N.now_local(), tonight)
        # Review 4: what this pass READ. A press (or an Undo) can land while
        # the tasks before this one start; nothing is written over it, and a
        # task that kept a look ahead is not started on this pass's view of
        # it: the next pass decides with the press.
        read = task.get("forecast") if isinstance(task.get("forecast"), dict) else {}
        if plan.kind in (NF.START, NF.MOVE):
            # H-36: the account it would start on, read AGAIN now (the plan
            # was made from an earlier read; the tasks started before it ran
            # there): at or over the 95% line it does not start there. It
            # moves to another account of its group or waits, and its record
            # says which and why.
            refused = await asyncio.to_thread(NF.line_check, platform, task, plan, N.now_local())
            if refused is not None:
                plan = refused
                await asyncio.to_thread(_note_line, engine, task["id"], plan)
        if plan.kind in (NF.HOLD, NF.SKIP):
            if plan.keep is not None:
                # Review 5: and only while it is still the task it read (an
                # edit before a FRESH hold leaves ``read`` as it was: {}).
                await asyncio.to_thread(functools.partial(
                    N.set_forecast, engine, task["id"], plan.keep or None, expect=read, task=task))
            continue
        if not _hold(d, task["id"]):
            break  # every "Runs at once" slot is busy: nothing more this pass
        # Cleared only once it really starts (a press that met a full pass is
        # kept for the next one), and only if it is still what this pass read
        # (after this, a press is refused: nothing waits for one). A move's
        # own words are kept once its session is made (``_keep_moved``).
        if read and not await asyncio.to_thread(
                functools.partial(N.set_forecast, engine, task["id"], None, expect=read)):
            _release(d, task["id"])
            continue
        started = await start_task(d, task, plan)
        if started:
            busy.add(key)
            room -= weight
            out["started"].append(task["id"])
        else:
            _release(d, task["id"])


async def night_loop(d: Any, on_tick: Any) -> None:
    """The lifespan loop: a pass every :data:`TICK_S` (and at once when a
    night turn ends or the list changes), each reporting ITS OWN outcome."""
    loop = asyncio.get_running_loop()
    event = asyncio.Event()
    _WAKE.update(loop=loop, event=event)
    try:
        while True:
            event.clear()
            try:
                await night_pass(d)
                on_tick(True, None)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — a failed pass is a row, not a crash
                log.warning("night shift pass failed", exc_info=True)
                on_tick(False, exc)
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(event.wait(), timeout=TICK_S)
    finally:
        if _WAKE.get("event") is event:
            _WAKE.clear()


# --------------------------------------------------------------------------- #
# checks (add / edit)
# --------------------------------------------------------------------------- #


class TryOnBody(BaseModel):
    #: A model from the menu — or (next leaps 23-e, "Ask the council") a
    #: coding tool, ``tool`` (``hosted/words.LABELS``); one of the two.
    provider: str = Field(default="", max_length=120)
    model: str = Field(default="", max_length=300)
    tool: str = Field(default="", max_length=40)


class NightTaskBody(BaseModel):
    folder: str = Field(default="", max_length=1000)
    words: str = Field(default="", max_length=N.MAX_WORDS + 1000)
    provider: str = Field(default="", max_length=120)
    model: str = Field(default="", max_length=300)
    team: bool = False
    try_on: list[TryOnBody] = Field(default_factory=list, max_length=10)
    #: v1.424.0 (D6): the Iron-Proxy account its session runs on ("" = its
    #: vendor's Default).
    account: str = Field(default="", max_length=120)
    #: 26-c (R3.11): a GitHub issue of the folder's own repository to work on
    #: (its number; 0 = none). Its words are then Iron Jarvis's own ("Work on
    #: GitHub issue #12."), followed by ``words`` when the user gave some.
    issue: int = Field(default=0, ge=0, le=9_999_999)
    #: Next leaps 24-b (R4.12): a card of the board's Coding view to do
    #: tonight (``{kind, id}``): the daemon works out the folder, the words
    #: and the hand-off from its own records (``routes/board_act.
    #: plan_from_card``); ``folder`` is then ignored.
    from_: "NightFrom | None" = Field(default=None, alias="from")
    #: Next leaps 46-c (D-46.2): "Any model" — no model, account, team or
    #: council of the user's: tonight's plan may start it on another account
    #: of its group or on one of the user's own local models.
    any_model: bool = False

    model_config = {"populate_by_name": True}


class NightFrom(BaseModel):
    """24-b: the board card a task is queued from."""

    kind: str = Field(default="", max_length=20)
    id: str = Field(default="", max_length=300)


NightTaskBody.model_rebuild()


class NightTaskPatch(BaseModel):
    folder: str | None = Field(default=None, max_length=1000)
    words: str | None = Field(default=None, max_length=N.MAX_WORDS + 1000)
    provider: str | None = Field(default=None, max_length=120)
    model: str | None = Field(default=None, max_length=300)
    team: bool | None = None
    try_on: list[TryOnBody] | None = Field(default=None, max_length=10)
    account: str | None = Field(default=None, max_length=120)
    any_model: bool | None = None  # 46-c


class ForecastChoiceBody(BaseModel):
    """Next leaps 46-b: the user's answer to a task held because it would
    run its account out: ``anyway`` (Start anyway) or ``wait`` (Wait for the
    reset)."""

    choice: str = Field(default="", max_length=20)


class MoveBody(BaseModel):
    direction: str = Field(min_length=1, max_length=10)


async def _check_account(d: Any, account: Any, provider: str, model: str,
                         picks: list[dict[str, str]]) -> str:
    """v1.424.0 (D6): the account a night task's session runs on, checked by
    the one rule (``iron_proxy.choice``: listed, turned on, of the vendor the
    task's model runs on — its own pick, else the app's default). "" = none
    (its vendor's Default, as before). "Try on" runs each model on its own
    account (the attempts' rule), so an account there is refused in words.
    Cached reads, off the loop; ``NightRefused`` in words."""
    from ...iron_proxy import choice as _choice

    acct = _choice.clean(account)
    if not acct:
        return ""
    if picks:
        raise N.NightRefused(
            "A task tried on several models runs each one on its own account — remove the "
            "account, or the models to try it on."
        )
    _row, why = await asyncio.to_thread(_choice.check, d.platform, acct, provider, model,
                                        who="night task")
    if why:
        raise N.NightRefused(why, 409)
    return acct


async def _check_folder(folder: str) -> str:
    from ...harness import branches as B

    folder = S.resolved_folder(folder)
    if not folder.strip():
        raise N.NightRefused("Choose the folder this task works in.")
    problem = await asyncio.to_thread(S.folder_problem, folder)
    if problem:
        raise N.NightRefused(f"This folder cannot be used: {problem}")
    info = await asyncio.to_thread(B.inspect_folder, folder)
    if not info.get("repo") or not info.get("can_branch"):
        raise N.NightRefused(NOT_A_REPO_NIGHT.format(why=info.get("note") or B.NOT_A_REPO))
    return folder


def _menu_pairs(d: Any) -> "set[tuple[str, str]] | None":
    try:
        from .build_attempts import menu_rows

        rows = menu_rows(d)
    except Exception:  # noqa: BLE001
        return None
    return {(str(r.get("provider") or ""), str(r.get("model") or "")) for r in rows}


async def _check_models(d: Any, provider: str, model: str, team: bool, picks: list[dict[str, str]],
                        *, local_only: bool = False) -> None:
    from ...harness import council_night as CN

    tools = CN.tool_picks(picks)
    if picks and (provider or model):
        raise N.NightRefused(MODEL_AND_TRY_ON)
    if picks and team:
        raise N.NightRefused(TEAM_AND_TRY_ON)
    if picks and not 2 <= len(picks) <= 3:
        raise N.NightRefused((COUNCIL_COUNT if tools else TRY_ON_COUNT).format(n=len(picks)))
    if tools:
        # Next leaps 23-e (D-23.3): what the night would refuse a coding tool
        # is said NOW, not in the morning: one of the user's tools, installed,
        # signed in, with the night's mode, on a plan or local.
        twice = next((t for n, t in enumerate(tools) if t in tools[:n]), "")
        if twice:
            from ...hosted import words as W

            raise N.NightRefused(f"{W.label(twice)} is picked twice. Pick each tool or model once.")
        why = await asyncio.to_thread(CN.queue_problem, d.platform, picks, local_only=local_only)
        if why:
            raise N.NightRefused(why, 409)
        picks = [p for p in picks if not p.get("tool")]
    if model and not provider:
        raise N.NightRefused("Pick the model from the model menu (its provider is missing).")
    if team:
        from ...agents import model_team as MT

        members = await asyncio.to_thread(MT.team_members, d.platform)
        if not members:
            raise N.NightRefused(NO_TEAM)
    wanted = ([(provider, model)] if provider else []) + [(p["provider"], p.get("model") or "") for p in picks]
    if not wanted:
        return
    pairs = await asyncio.to_thread(_menu_pairs, d)
    if pairs is None:
        raise N.NightRefused(MENU_UNREADABLE, 503)
    providers = {p for p, _m in pairs}
    for prov, mod in wanted:
        if (prov, mod) in pairs or (not mod and prov in providers):
            continue
        raise N.NightRefused(MODEL_UNKNOWN.format(name=f"{prov} · {mod}" if mod else prov))


def _picks(raw: "list[TryOnBody] | None") -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for p in raw or []:
        tool = (p.tool or "").strip()
        if tool:
            # Next leaps 23-e: a coding tool of the council (a model's fields
            # with it would be a second, different pick: refused).
            if (p.provider or "").strip() or (p.model or "").strip():
                raise N.NightRefused(PICK_EMPTY)
            out.append({"tool": tool})
        elif (p.provider or "").strip():
            out.append({"provider": p.provider.strip(), "model": (p.model or "").strip()})
        else:
            raise N.NightRefused(PICK_EMPTY)
    return out


async def add_night_task(d: Any, body: NightTaskBody, *, local_only: bool = False) -> dict[str, Any]:
    """``POST /build/night``'s body, lifted (v1.438.0, chat-first plan Wave 4
    group A) so chat's ``night_task_add`` queues a task through THE same
    checks: the folder (``fs_policy.root_problem`` and a repository that can
    branch), the models, the account. Queues it LAST and wakes the loop.
    H-1: ``local_only`` (chat's tool, inside Local only work) is kept on the
    task, so its session runs Local only. Raises
    :class:`~iron_jarvis.harness.night.NightRefused` in words.

    Next leaps 24-b: ``body.from_`` (a board card) — the folder, the words,
    the session it carries on and the hand-off come from Iron Jarvis's own
    records (``board_act.plan_from_card``); ONE not-ended task per card."""
    if body.from_ is not None:
        if body.any_model:
            raise N.NightRefused(ANY_MODEL_FROM_CARD)
        return await _add_from_card(d, body, local_only=local_only)
    folder = await _check_folder(body.folder)
    picks = _picks(body.try_on)
    if body.issue and picks:
        raise N.NightRefused(ISSUE_AND_TRY_ON)
    # Next leaps 46-c (D-46.2): "Any model" is the absence of a pick.
    if body.any_model and (body.provider.strip() or body.model.strip() or body.account.strip() or body.team
                           or picks):
        raise N.NightRefused(N.ANY_MODEL_AND_PICK)
    # A Local only task runs as it is set (Local only work is never placed).
    any_model = body.any_model is True and local_only is not True
    await _check_models(d, body.provider.strip(), body.model.strip(), body.team, picks,
                        local_only=local_only is True)
    account = await _check_account(d, body.account, body.provider.strip(), body.model.strip(), picks)
    if body.issue:
        # 26-c: the issue is read NOW through the user's own gh (it must be
        # an open issue of the folder's own repository); its words are kept
        # for the fence, never as the task's words.
        task = await asyncio.to_thread(functools.partial(
            queue_issue, d.platform.engine, folder, int(body.issue), body.words,
            provider=body.provider.strip(), model=body.model.strip(), team=body.team, account=account,
            **({"local_only": True} if local_only is True else {}),
            **({"any_model": True} if any_model else {}),
        ))
    else:
        task = await asyncio.to_thread(functools.partial(
            N.add_task, d.platform.engine, folder=folder, words=body.words,
            provider=body.provider.strip(), model=body.model.strip(), team=body.team, try_on=picks,
            account=account, local_only=local_only is True, any_model=any_model,
        ))
    wake_night_loop()
    return task


#: Next leaps 24-b: a task queued from a board card is that card's work, on one model.
FROM_ONE_MODEL = "Work queued from the board runs on one model. Pick one model, or none, not several."
#: Next leaps 46-c: a board card's work runs on its own session's model.
ANY_MODEL_FROM_CARD = "Work queued from the board runs on its own model, so it cannot be marked Any model."


async def _add_from_card(d: Any, body: NightTaskBody, *, local_only: bool = False) -> dict[str, Any]:
    """``POST /build/night {from}`` (24-b): queue a board card's work for
    tonight through the same checks as any task (the folder, the models, the
    account), then ONE ``add_task`` whose duplicate check and write are one
    transaction under the record lock. Raises ``NightRefused`` in words."""
    from .board_act import plan_from_card

    assert body.from_ is not None
    if body.issue or body.try_on:
        raise N.NightRefused(FROM_ONE_MODEL)
    plan = await plan_from_card(d, body.from_.kind, body.from_.id)
    provider = body.provider.strip() or str(plan.get("provider") or "")
    model = body.model.strip() or str(plan.get("model") or "")
    team = bool(body.team or plan.get("team"))
    account = body.account or str(plan.get("account") or "")
    if plan.get("continue_thread"):
        # It runs in its own session, on that session's model and account.
        if body.provider.strip() or body.model.strip() or body.account:
            raise N.NightRefused(N.CONTINUE_MODEL, 409)
    else:
        await _check_models(d, provider, model, team, [])
        account = await _check_account(d, account, provider, model, [])
    words = body.words.strip() or str(plan["words"])
    task = await asyncio.to_thread(functools.partial(
        N.add_task, d.platform.engine, folder=plan["folder"], words=words, provider=provider, model=model,
        team=team, account=account, local_only=local_only is True or plan.get("local_only") is True,
        from_card=plan["from_card"], continue_thread=str(plan.get("continue_thread") or ""),
        model_note=str(plan.get("model_note") or ""), start_from=str(plan.get("start_from") or ""),
        start_base=str(plan.get("start_base") or ""),
    ))
    wake_night_loop()
    return task


ISSUE_AND_TRY_ON = "A task from a GitHub issue runs on one model. Pick one model, or none, not several."
ISSUE_FOLDER = "A task from a GitHub issue stays in the folder of that issue's repository."
#: Next leaps 21-b: a fix to Iron Jarvis itself (``improve/self_fix``, source
#: ``self_fix``) stays in the source folder and runs on one model.
SELF_FIX_FOLDER = "A fix to Iron Jarvis itself stays in the source folder Iron Jarvis checked."
SELF_FIX_ONE_MODEL = "A fix to Iron Jarvis itself runs on one model. Pick one model, or none, not several."
#: 46-c review: Any model on a fix to Iron Jarvis itself, said as what it is.
SELF_FIX_ANY_MODEL = "A fix to Iron Jarvis itself runs on its own model, so it cannot be marked Any model."


def queue_issue(engine: Any, folder: str, number: int, extra: str = "", *, who: str = "",
                **fields: Any) -> dict[str, Any]:
    """Queue issue ``number`` of the folder's GitHub repository as ONE night
    task (chat's ``night_task_add`` with ``issue``, ``POST /build/night``
    with ``issue``, and an offer's Queue it). The issue is read with the
    user's own ``gh``; a closed issue is refused. BLOCKING; refusals are
    :class:`~iron_jarvis.harness.night.NightRefused` in words."""
    repo = GI.folder_repo(folder)
    if repo is None:
        raise N.NightRefused(GI.NO_GITHUB_REMOTE, 409)
    try:
        issue = GI.read_issue(repo, number, Path(folder))
    except GI.IssueRefused as exc:
        raise N.NightRefused(str(exc), exc.status) from None
    if issue.get("state") != "OPEN":
        raise N.NightRefused(GI.ISSUE_CLOSED.format(n=int(number)), 409)
    return GI.queue(engine, folder, repo, issue, who, extra=extra, **fields)


ALREADY_ENDED = "This task has already ended."


def cancel_night_task(d: Any, task_id: str) -> dict[str, Any]:
    """``POST /build/night/{id}/cancel``'s body, lifted (v1.438.0, Wave 4
    group A; chat's ``night_task_cancel`` calls it): a queued task never
    starts (stopped); a running one's turn — and its running step — is
    stopped. Answers ``{task, stopped_turn}``. BLOCKING; raises
    :class:`~iron_jarvis.harness.night.NightRefused` (404 / 409) in words."""
    from ...core.turns import STOP_BY_YOU, TURNS

    engine = d.platform.engine
    task = N.get_task(engine, task_id)
    if task is None:
        raise N.NightRefused(N.NOT_FOUND, 404)
    if task["state"] == N.QUEUED and N.cancel_queued(engine, task_id):
        if task.get("from_peer"):
            # Next leaps 12-c: the computer that asked hears it was stopped
            # (a queued task never reaches ``finish_task``'s report).
            from ...harness.phone_code import STEP_ENDED, publish

            publish(getattr(d.platform, "event_bus", None), task_id, STEP_ENDED)
            wake_night_loop()
        return {"task": N.get_task(engine, task_id), "stopped_turn": ""}
    task = N.get_task(engine, task_id) or task
    if task["state"] != N.RUNNING:
        raise N.NightRefused(ALREADY_ENDED, 409)
    N.add_note(engine, task_id, "stopped", N.CANCELLED_RUNNING)
    from .build import _running_turn

    turn = _running_turn(d, task["thread_id"]) if task["thread_id"] else ""
    if turn:
        # Fourth plan G27 (CS6): the user's own Cancel ("you").
        TURNS.stop(turn, by=STOP_BY_YOU)
        # v1.398.0 review: and its running step (a hung command ran on
        # for its whole deadline after Stop).
        from ...harness.stall import running_steps, stop_step

        for call_id in running_steps(turn):
            stop_step(turn, call_id, by=STOP_BY_YOU)
    wake_night_loop()
    return {"task": N.get_task(engine, task_id), "stopped_turn": turn}


def list_view(d: Any) -> dict[str, Any]:
    """``GET /build/night``. BLOCKING."""
    from .night_room import list_part

    platform = d.platform
    config = platform.config
    tasks = N.list_tasks(platform.engine)
    try:
        room = list_part(d, tasks)  # 29-a: the sealed room's card per folder
    except Exception:  # noqa: BLE001 — the list stands without it
        log.warning("the sealed room's part of the night list could not be read", exc_info=True)
        room = {"on": True, "ready": None, "engine": "", "reason": "", "asks": []}
    try:
        from .night_issues import list_part as issues_part

        issues = issues_part(d)  # 26-c: each folder's switch, and the offers
    except Exception:  # noqa: BLE001 — the list stands without it
        log.warning("the GitHub issues part of the night list could not be read", exc_info=True)
        issues = {"label": "jarvis", "folders": [], "offers": []}
    plan = None
    if not _emergency(d):
        # Next leaps 46-c (R5.39): tonight's plan — where each queued task
        # would start, in order, from the accounts' last reads and the size of
        # earlier tasks (None when nothing about it is known; nothing starts
        # under Emergency stop, so no plan is shown then).
        from ...harness import night_forecast as NF

        queued = [t for t in tasks if t.get("state") == N.QUEUED]
        if queued:
            running = [t for t in tasks if t.get("state") == N.RUNNING]
            plan = NF.plan_view(platform, NF.plan_tonight(platform, queued, running, N.now_local(), shared=True),
                                queued)
    return {
        "tasks": tasks,
        "plan": plan,
        "room": room,
        "issues": issues,
        "window": N.window_view(config),
        "limits": {
            "at_once": N.max_at_once(config),
            "task_minutes": N.task_minutes(config),
            "card_wait_minutes": int(N.card_wait_seconds(config) // 60),
        },
        "emergency_stop": bool(_emergency(d)),
    }


def register(app: FastAPI, d: Any) -> None:
    from . import night_land

    # 25-a: Merge all that passed (the preview, the merge, its record, Undo).
    night_land.register(app, d)
    # 25-b: Settle it (a clashing row's clash, settled in the task's copy).
    from . import night_settle

    night_settle.register(app, d)
    # 25-c: the same preview and merge for any coding branches, with a night's.
    from . import merge_any

    merge_any.register(app, d)
    # 29-a: the sealed room (how it stands; a folder's answer).
    from . import night_room

    night_room.register(app, d)
    # 26-c: a folder's "Queue issues labelled jarvis" switch and the offers.
    from . import night_issues

    night_issues.register(app, d)
    # 26-d: a folder's "Answer review comments overnight" switch.
    from . import night_comments

    night_comments.register(app, d)

    def _refused(exc: N.NightRefused) -> HTTPException:
        return HTTPException(status_code=exc.status, detail=str(exc))

    @app.get("/build/night")
    def night_list() -> dict[str, Any]:
        """The Tonight list: queued tasks in their order, running ones, the
        ended ones of the last days; the window in words; the limits."""
        return list_view(d)

    @app.get("/build/night/council-tools")
    async def night_council_tools() -> dict[str, Any]:
        """23-e: the coding tools Tonight's council lists, each with whether
        the night's rules let it work at night and, if not, why in words."""
        from ...harness import council_night as CN

        try:
            return {"tools": await asyncio.to_thread(CN.night_tools, d.platform)}
        except Exception:  # noqa: BLE001 — said, never a guess
            log.debug("could not read the coding tools for Tonight's council", exc_info=True)
            raise HTTPException(status_code=503, detail=CN.NO_TOOLS_READ_LIST) from None

    @app.get("/build/night/summaries")
    def night_summaries() -> dict[str, Any]:
        """v1.399.0 (N2): the Last night view — each night's summary, newest
        first (the last 14), its tasks failed and needs-you first, each with
        its branch as it is now (pushed, a pull request, thrown away)."""
        return summaries_view(d)

    @app.post("/build/night", status_code=201)
    async def night_add(body: NightTaskBody) -> dict[str, Any]:
        try:
            return await add_night_task(d, body)
        except N.NightRefused as exc:
            raise _refused(exc) from None

    @app.patch("/build/night/{task_id}")
    async def night_edit(task_id: str, body: NightTaskPatch) -> dict[str, Any]:
        engine = d.platform.engine
        current = await asyncio.to_thread(N.get_task, engine, task_id)
        if current is None:
            raise HTTPException(status_code=404, detail=N.NOT_FOUND)
        if current["state"] == N.RUNNING:
            raise HTTPException(status_code=409, detail=N.RUNNING_EDIT)
        if current["state"] != N.QUEUED:
            raise HTTPException(status_code=409, detail=N.ENDED_EDIT)
        fields = body.model_fields_set
        changes: dict[str, Any] = {}
        try:
            if "folder" in fields and body.folder is not None:
                changes["folder"] = await _check_folder(body.folder)
                if current.get("source") and S.folder_key(changes["folder"]) != S.folder_key(current["folder"]):
                    # 26-c: the issue's own repository; 21-b: the source folder.
                    raise N.NightRefused(SELF_FIX_FOLDER if current.get("source") == "self_fix" else ISSUE_FOLDER)
            for key in ("words", "provider", "model", "team"):
                if key in fields and getattr(body, key) is not None:
                    value = getattr(body, key)
                    changes[key] = value.strip() if isinstance(value, str) else value
            if "try_on" in fields:
                changes["try_on"] = _picks(body.try_on)
                if current.get("source") and changes["try_on"]:
                    # 26-c: the edit form's Try on is refused as the add is
                    # (the attempts path never sends the issue's fence).
                    # 21-b: a fix to Iron Jarvis itself runs on one model too.
                    raise N.NightRefused(SELF_FIX_ONE_MODEL if current.get("source") == "self_fix"
                                         else ISSUE_AND_TRY_ON)
            provider = changes.get("provider", current["provider"])
            model = changes.get("model", current["model"])
            team = changes.get("team", current["team"])
            picks = changes.get("try_on", current["try_on"])
            if any(k in changes for k in ("provider", "model", "team", "try_on")):
                await _check_models(d, provider, model, bool(team), list(picks or []),
                                    local_only=current.get("local_only") is True)
            if "account" in fields and body.account is not None:
                changes["account"] = body.account
            elif "any_model" in fields and body.any_model is True:
                # 46-c review: Any model chosen in an edit that names no
                # account (an older form hid the account choice) clears the
                # account the task kept; one sent beside it is refused.
                changes["account"] = ""
            account = changes.get("account", current.get("account", ""))
            if account and any(k in changes for k in ("provider", "model", "try_on", "account")):
                changes["account"] = await _check_account(d, account, provider, model, list(picks or []))
            if "any_model" in fields and body.any_model is not None:
                # Next leaps 46-c (D-46.2): checked against the task as the
                # edit leaves it, under the record lock (``N.edit_task``).
                if body.any_model and current.get("from_card"):
                    raise N.NightRefused(ANY_MODEL_FROM_CARD)
                if body.any_model and current.get("source") == "self_fix":
                    raise N.NightRefused(SELF_FIX_ANY_MODEL)
                # A Local only task runs as it is set (never placed): its
                # Any model is refused in words by ``N.edit_task``, under the
                # record lock.
                changes["any_model"] = body.any_model is True
            task = await asyncio.to_thread(N.edit_task, engine, task_id, changes)
        except N.NightRefused as exc:
            raise _refused(exc) from None
        wake_night_loop()
        return task

    @app.delete("/build/night/{task_id}")
    def night_remove(task_id: str) -> dict[str, Any]:
        try:
            N.remove_task(d.platform.engine, task_id)
        except N.NightRefused as exc:
            raise _refused(exc) from None
        return {"ok": True}

    @app.post("/build/night/{task_id}/move")
    def night_move(task_id: str, body: MoveBody) -> dict[str, Any]:
        try:
            queued = N.move_task(d.platform.engine, task_id, body.direction.strip().lower())
        except N.NightRefused as exc:
            raise _refused(exc) from None
        return {"queued": queued}

    @app.post("/build/night/{task_id}/forecast")
    def night_forecast_choice(task_id: str, body: ForecastChoiceBody) -> dict[str, Any]:
        """Next leaps 46-b: Start anyway / Wait for the reset on a task the
        look ahead held (it would run its account out and no other account of
        its group has room). The night loop is woken: Start anyway starts it on
        the next pass (inside the window), Wait for the reset once its
        account's window has reset."""
        try:
            task = N.choose_forecast(d.platform.engine, task_id, body.choice.strip().lower())
        except N.NightRefused as exc:
            raise _refused(exc) from None
        wake_night_loop()
        return task

    @app.post("/build/night/{task_id}/cancel")
    def night_cancel(task_id: str) -> dict[str, Any]:
        """A queued task never starts; a running one's turn is stopped (it
        settles as stopped, with what it got done)."""
        try:
            return cancel_night_task(d, task_id)
        except N.NightRefused as exc:
            raise _refused(exc) from None


__all__ = [
    "ALREADY_ENDED", "NightTaskBody", "NightTaskPatch", "OVERRUN_GRACE_S", "TEAM_NOTE", "TICK_S",
    "add_night_task", "cancel_night_task", "list_view",
    "morning_pass", "night_loop", "night_pass", "register", "settle_running", "start_task",
    "summaries_view", "title_of", "wake_night_loop",
]
