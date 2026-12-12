"""TRY ONE TASK ON SEVERAL MODELS — the routes (v1.397.0, ``harness/attempts``).

* ``POST /build/sessions/{id}/turn`` (``routes/build``) asks
  :func:`maybe_start` first: a message that says "try this with A, B and C"
  (or the box's "Try on…" control, ``try_on``) starts the ATTEMPTS turn — a
  daemon-owned turn like any other (it is followed, rejoined, stopped by its
  name and its reply line written by ``routes/build.recorded_turn``), whose
  frames are the attempts' rows and whose ``done`` carries the card. A
  message whose names are none of the user's models is an ordinary message
  (None), and the ordinary turn starts exactly as before. Every refusal —
  too many, an unknown or ambiguous name, a cloud model under Local only, an
  account past its floor, a pay-per-use model past the limit, a folder that
  is not in a git repository, changes not committed — is ONE sentence before
  anything started (no worktree, no question line, no model call).
* ``POST /build/sessions/{id}/attempts/keep {turn_id, attempt}`` — KEEP one:
  a person's press, off the loop under the session's git lock, refused while
  the session runs (the attempts are part of its running turn).
* Next leaps 23-a (THE COUNCIL, ``harness/council``):
  ``POST /build/sessions/{id}/council/plan {task, seats}`` reads only and
  answers the START CARD (each seat's place, cost and usage window, the one
  check, "About three times the usage of one reply") or one refusal in
  words; ``POST /build/sessions/{id}/council/start {plan_id, turn_id}``
  starts ONLY what that card showed (the plan id proves it was seen; a seat
  whose cost, account or check changed since is refused) as an attempts
  turn whose tool seats are Build › Code sessions in their own copies.
  Keep and Discard all archive a council's tool sessions before their copies
  go to the trash.
"""

from __future__ import annotations

import asyncio
import contextlib
from functools import partial as _partial
import logging
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from ...core.failures import plain_failure
from ...harness import attempts as A
from ...harness import sessions as S

log = logging.getLogger(__name__)

#: Attempts take the words of the message only (the files and the "/" skill
#: of a message are not given to every attempt yet).
WORDS_ONLY = (
    "Trying on several models takes the message's words only. Send the files, the skill, the "
    "command or the comments in a message of their own first, then ask to try it; nothing started."
)


class KeepBody(BaseModel):
    turn_id: str = Field(min_length=1, max_length=80)
    attempt: str = Field(min_length=1, max_length=20)


class DiscardBody(BaseModel):
    turn_id: str = Field(min_length=1, max_length=80)


class CouncilPlanBody(BaseModel):
    """Next leaps 23-a: the start card's request — the task (the words in
    the box; "" = the session's last question) and up to three seats:
    ``{"tool": "claude-code"}``, ``{"provider", "model"}`` or ``{"name"}``."""

    task: str = Field(default="", max_length=20_000)
    seats: list[dict[str, str]] = Field(default_factory=list, max_length=10)


class CouncilStartBody(BaseModel):
    plan_id: str = Field(min_length=1, max_length=80)
    turn_id: str = Field(default="", max_length=80)
    device_id: str = Field(default="", max_length=200)
    ids: bool = False


def menu_rows(d: Any) -> list[dict[str, Any]]:
    """The model menu's rows (``GET /models``'s own catalog). BLOCKING."""
    from .connections import selectable_models

    return selectable_models(d)


def request_of(body: Any, text: str) -> "A.Request | None":
    """What the message asks for: the "Try on…" control's picks, else the
    words (:func:`harness.attempts.parse_request`), else None."""
    picks = list(getattr(body, "try_on", None) or [])
    if picks:
        # Review (v1.397.0): picks AND the words "try this with A and B: …"
        # — the work is the words' own task, never "try this with A and B"
        # handed to every attempt as part of it.
        said = A.parse_request(text)
        return A.Request(
            picks=[(str(p.provider or "").strip(), str(p.model or "").strip()) for p in picks],
            task=said.task if said is not None else text,
        )
    return A.parse_request(text)


def _last_question(row: Any) -> str:
    """The session's last question (its words as the model read them), for a
    request that names no work of its own ("try it on two models")."""
    for m in reversed(S.history(row)):
        if m.get("role") == "user" and str(m.get("content") or "").strip():
            return str(m["content"]).strip()
    return ""


def _undo(made: list[dict[str, Any]], sha: str) -> None:
    from ...harness import branches as B
    from ...harness import folder_copies as FC
    from pathlib import Path

    for got in made:
        with contextlib.suppress(Exception):
            plain = FC.clean(got.get("plain"))
            if plain is not None:
                # Next leaps 23-d: a plain copy made a moment ago from files
                # still in the folder: taken back.
                FC._remove_quietly(Path(plain["copy"]), Path(plain["manifest"]))  # noqa: SLF001
                continue
            B._undo_start(got.get("repo", ""), Path(got.get("worktree", "")),  # noqa: SLF001
                          got.get("branch", ""), sha)


async def maybe_start(d: Any, thread_id: str, text: str, turn_id: str, body: Any, *,
                      started_by: str = "person", council: Any = None, hosted: bool = False,
                      copy_lock: Any = None) -> Any:
    """Start the attempts turn and return its ``TurnLog`` — or None when the
    message asks for no attempts. Raises ``routes/build.SessionBusy`` (a
    turn runs), ``HTTPException`` in words (every refusal, before anything
    started).

    v1.398.0 (night shift N1): ``started_by`` — ``"night"`` when a night task
    asks to try its work on several models: refused while Emergency stop is
    on, run under the night posture and the night wait (``harness/night``,
    the attempts' tasks copy it), and listed so Emergency stop stops it.

    Next leaps 23-a: ``council`` — a start card's plan
    (``harness/council.Prepared``, checked against a fresh reading by the
    caller): its seats are the attempts (a tool seat is a Build › Code
    session in its own copy), and every attempt is judged by its ONE check.
    By day only (a night council is 23-e).

    Next leaps 23-c (review 1): ``hosted`` — ONLY the Build › Code session's
    own start route (``routes/build_app_council``, which holds that session)
    passes it. Every other start on a council HOST (a typed "try this with …",
    Chat › Code's own council routes) is refused in words before anything is
    written (``council_hosts.ASK_FROM_ITS_SESSION``).

    Next leaps 23-c (review 5): ``copy_lock`` — a BLOCKING ``copy_lock(make)``
    the start point and the copies are made through (``make()`` returns
    both); the hosted start passes ``council_hosts.copy_locked`` (the
    folder's lock, its busy rule read again inside it)."""
    from ...agents import model_team as MT
    from ...harness import night as _night

    if started_by != _night.BY_PERSON:
        from ...agents.orchestrator import emergency_stop_on
        from .build import UNATTENDED_REFUSAL

        if emergency_stop_on(getattr(d.platform, "config", None)):
            raise HTTPException(status_code=409, detail=UNATTENDED_REFUSAL)
    from ...projects.locate import project_for_path
    from ..schemas import ChatMessageBody
    from .build import (
        _COMPACTING,
        _STARTING,
        ARCHIVED_SENTENCE,
        COMPACTING_SENTENCE,
        LevelWatch,
        SessionBusy,
        _command_rule,
        _running_turn,
        _setup_of,
        _turn_pair,
        build_step_limit,
        recorded_turn,
    )
    from .chat import _turn_logs

    req = request_of(body, text) if council is None else A.Request(task=council.task)
    if req is None:
        return None
    platform = d.platform
    if thread_id in _COMPACTING:
        raise HTTPException(status_code=409, detail=COMPACTING_SENTENCE)
    if thread_id in _STARTING or _running_turn(d, thread_id):
        raise SessionBusy(thread_id)
    _STARTING.add(thread_id)
    made: list[dict[str, Any]] = []
    start: "A.StartPoint | None" = None
    started = False
    try:
        row = await asyncio.to_thread(S.get_row, platform.engine, thread_id)
        if row is None:
            raise HTTPException(status_code=404, detail="no such coding session")
        if getattr(row, "archived_at", None) is not None:
            raise HTTPException(status_code=409, detail=ARCHIVED_SENTENCE)
        from ...harness.council_hosts import ASK_FROM_ITS_SESSION, is_hidden

        if is_hidden(row) and not (hosted and council is not None):
            # Next leaps 23-c (review 1): a council HOST runs only the council
            # its Build › Code session's own route starts.
            raise HTTPException(status_code=409, detail=ASK_FROM_ITS_SESSION)
        setup = _setup_of(row)
        # Fourth review CS4 (decision D4 A, G14): ONE level watch from the
        # session's STORED level (never the night's posture below), armed in
        # every attempt's context (``attempts._arm``): a stricter level or
        # Plan set while they run reaches each from its next step. Plan is
        # off here (a session in Plan is refused below).
        level_watch = LevelWatch(
            engine=platform.engine, thread_id=thread_id,
            level=str(setup.get("approval_mode") or ""), plan=False,
        )
        night_task = None
        if started_by != _night.BY_PERSON:
            night_task = await asyncio.to_thread(_night.running_task_for, platform.engine, thread_id)
        if night_task is not None:
            # v1.398.0: the night posture for every attempt (their bodies and
            # the shared cap read the plan's setup).
            setup = _night.posture_setup(setup, platform.config, night_task)
        local_only = setup.get("local_only") is True
        project = await asyncio.to_thread(project_for_path, platform.engine, S.checkout_of(row))
        session_pair = _turn_pair(platform, SimpleNamespace(
            provider=str(setup.get("provider") or ""), model=str(setup.get("model") or ""),
        ), project)
        try:
            rows = await asyncio.to_thread(menu_rows, d)
        except Exception as exc:  # noqa: BLE001 — said, never an empty menu
            raise HTTPException(
                status_code=503, detail=plain_failure("The model menu could not be read, so nothing started.", exc),
            ) from None
        members = await asyncio.to_thread(MT.team_members, platform)
        menu = A.Menu(rows=rows, members=members, session_provider=session_pair[0],
                      session_model=session_pair[1])
        try:
            targets = (list(council.targets) if council is not None else
                       await asyncio.to_thread(A.resolve, platform, req, menu, local_only=local_only))
        except A.AttemptsRefused as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        if targets is None:
            return None  # an ordinary message after all
        # From here on the message IS a request for attempts: every refusal is
        # said, and nothing starts.
        if (list(getattr(body, "attachments", None) or []) or list(getattr(body, "files", None) or [])
                or str(getattr(body, "skill", "") or "").strip() or str(getattr(body, "folder_skill", "") or "").strip()
                or str(getattr(body, "command", "") or "").strip()
                # v1.544.0 (review): comments on changed code too — the
                # attempts started without them and the chips were gone.
                or list(getattr(body, "comments", None) or [])):
            raise HTTPException(status_code=400, detail=WORDS_ONLY)
        if S.mode_of(row) == S.MODE_PLAN:
            raise HTTPException(status_code=409, detail=A.PLAN_MODE)
        task = req.task.strip() or await asyncio.to_thread(_last_question, row)
        if not task:
            raise HTTPException(status_code=400, detail=A.NO_TASK)
        from ...harness.council import caller_of
        from ...harness.council_hosts import HostRefused

        try:
            # Next leaps 23-c (review 2): on a council HOST the attempts'
            # accounts follow its Build › Code session's own account
            # (``council.caller_of``), never the host's.
            caller_pin = (await asyncio.to_thread(caller_of, platform, thread_id, setup))[0]
        except HostRefused as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from None
        except HTTPException:
            caller_pin = None
        from ...agents import model_team as _mt

        night = night_task is not None
        pins: list[Any] = []
        #: Third plan NA3/NA4: at night a pick that may not run is said on
        #: its own row and the others still run (nobody is there to name
        #: another model); by day every refusal is one sentence before
        #: anything starts, as before.
        refused: dict[int, str] = {}
        try:
            for n, t in enumerate(targets):
                if t.kind == "tool":
                    # Next leaps 23-a: a tool seat's rules were read for the
                    # start card a moment ago (``council.prepare``, the
                    # caller compared them): it runs on its tool's own
                    # account, never an Iron Jarvis pin.
                    pins.append(None)
                    said = (getattr(council, "night_refused", None) or {}).get(n) if council is not None else None
                    if said:
                        # Next leaps 23-e: a tool the night may not run
                        # (``council_night.prepare_night``) is its own "Did
                        # not start" row; the others run.
                        refused[n] = str(said)
                    continue
                try:
                    pins.append(await asyncio.to_thread(
                        A.check_target, platform, t, local_only=local_only, session_pair=session_pair,
                        caller_pin=caller_pin, scope=f"build:{thread_id}:{turn_id}",
                        # Decision G11: at night the pay-per-use limit applies
                        # to every pick, the default model included.
                        every_pick=night,
                    ))
                except A.AttemptsRefused as exc:
                    if not night:
                        raise
                    pins.append(None)
                    refused[n] = str(exc)
            if night and len(refused) == len(targets):
                # None may run: the night task ends "Failed" with each reason.
                each = " ".join(A.pick_refusal_words(refused[n]) for n in range(len(targets)))
                if council is not None and any(t.kind == "tool" for t in targets):
                    # Next leaps 23-e: a council's attempts are tools and models.
                    from ...harness.council_night import NONE_STARTED

                    raise A.AttemptsRefused(NONE_STARTED.format(each=each), 409)
                raise A.AttemptsRefused("None of the models to try it on could start: " + each, 409)
            if refused and not night:
                # A night refusal list only (never by day: every refusal there
                # is one sentence before anything starts).
                raise A.AttemptsRefused(next(iter(refused.values())), 409)
            room = None
            if night:
                # Decision G11: the attempts billed per use share what is
                # LEFT of the pay-per-use limit — read once, here. 26-d review
                # round 3: and they are ONE entry of the room every turn Iron
                # Jarvis runs by itself shares (``harness/night_pay``, listed
                # under this turn's id): their spend and the others' are seen
                # by each side live (``attempts.SharedCap``), and the entry
                # ends with the attempts (``attempts.run_attempts``).
                import functools

                from .night import pay_room as _pay_room

                for n, t in enumerate(targets):
                    if n not in refused:
                        got_room = await asyncio.to_thread(
                            functools.partial(_pay_room, platform, t.provider, t.model, turn_id=turn_id))
                        if got_room is not None:
                            room = got_room
                            break
            made_for = [t for n, t in enumerate(targets) if n not in refused]
            # Next leaps 23-d: a COUNCIL in a folder that is not a repository
            # works on plain copies (``harness/folder_copies``); "Try on
            # several models" by words is refused there as before.
            plain_ok = council is not None
            home = getattr(getattr(platform, "config", None), "home", None)
            if copy_lock is None:
                start = await asyncio.to_thread(_partial(A.start_point, row, plain_ok=plain_ok))
                made = await asyncio.to_thread(_partial(A.make_worktrees, start, made_for, home=home))
            else:
                def make() -> "tuple[A.StartPoint, list[dict[str, Any]]]":
                    at = A.start_point(row, plain_ok=plain_ok)
                    return at, A.make_worktrees(at, made_for, home=home)

                start, made = await asyncio.to_thread(copy_lock, make)
        except A.AttemptsRefused as exc:
            said = str(exc)
            if said in (A.NEEDS_GIT_PLAIN, A.NEEDS_GIT_NO_GIT) and (night or getattr(req, "picks", None)):
                # The plain-folder sentence is about TYPED words (it points to
                # the council's chip). A night task's picks and picks a screen
                # sent are not typed: they get the git-folder sentence (on a
                # PC without Git, that Git is not installed: review 2).
                said = A.NEEDS_GIT if said == A.NEEDS_GIT_PLAIN else A.NO_GIT_HERE
            raise HTTPException(status_code=exc.status, detail=said) from None

        attempts: list[A.Attempt] = []
        made_iter = iter(made)
        for n, (target, pin) in enumerate(zip(targets, pins), start=1):
            aid = f"{A.ID_PREFIX}{n}"
            if (n - 1) in refused:
                # Next leaps 42-a review round 7: asked FIRST: a model a
                # paired computer no longer shares reads "pay per use", which
                # is untrue; its card says no cost (its refusal says why).
                from ...providers.egress import peer_gone_name

                gone = peer_gone_name(target.provider, getattr(platform, "providers", None))
                attempts.append(A.not_started(
                    aid, target, refused[n - 1], thread_id=thread_id, turn_id=turn_id,
                    # 23-e: a tool that did not start says no cost of its own.
                    cost="" if gone or target.kind == "tool" else _mt.cost_type(platform, target.provider,
                                                                                target.model),
                ))
                continue
            got = next(made_iter)
            # Next leaps 23-d: an attempt on a plain copy has no git facts
            # (its turn runs in the copy as in a folder of its own).
            plain_copy = dict(got["plain"]) if isinstance(got.get("plain"), dict) else {}
            if target.kind == "tool":
                facts = {} if plain_copy else {k: v for k, v in got.items() if k != "folder"}
                seat = council.seats[n - 1] if council is not None else None
                attempts.append(A.Attempt(
                    id=aid, target=target, pin=None, git=facts, folder=got.get("folder") or facts["worktree"],
                    sid=A.attempt_sid(thread_id, aid), turn_id=f"{turn_id}.{aid}",
                    cost=(seat.cost if seat is not None and seat.cost in ("free", "plan", "pay") else ""),
                    copy=plain_copy,
                ))
                continue
            provider = str(getattr(pin, "ij_provider", "") or "") if pin is not None else ""
            if provider and provider != target.provider:
                # The account's vendor CLI serves it (a keyless API name).
                target.provider = provider
            facts = {} if plain_copy else {k: v for k, v in got.items() if k != "folder"}
            attempts.append(A.Attempt(
                id=aid, target=target, pin=pin, git=facts, folder=got.get("folder") or facts["worktree"],
                sid=A.attempt_sid(thread_id, aid), turn_id=f"{turn_id}.{aid}",
                cost=_mt.cost_type(platform, target.provider, target.model),
                copy=plain_copy,
            ))
        from ...harness import compact as _compact

        history_raw, summary = await asyncio.to_thread(_compact.history_for_turn, row)
        command_rule = await asyncio.to_thread(_command_rule, row, setup, None, False)
        rounds, no_limit = build_step_limit(platform.config)
        plan = A.Plan(
            thread_id=thread_id, turn_id=turn_id, task=task,
            history=[ChatMessageBody(**m) for m in history_raw], summary=summary,
            setup=setup, project_id=project.id if project is not None else "",
            start=start, attempts=attempts, command_rule=command_rule,
            ceiling=A.ceiling_for(platform), rounds=rounds, local_only=local_only,
            # v1.434.0 (Wave 2, F): which screen asked (a night task has none).
            device_id=str(getattr(body, "device_id", "") or ""),
            pay_room=room,
            # Third plan NA7 (decision G12): at night at most "Night tasks at
            # once" attempts run at a time; the rest wait their turn inside
            # the task. By day every attempt starts at once, as before.
            max_running=_night.max_at_once(platform.config) if night else None,
            level_watch=level_watch,
        )
        if council is not None:
            # Next leaps 23-a: the council's own facts — its ONE check, the
            # written hand-off for its tool seats, each tool seat's mode and
            # account as the start card showed them.
            from ...harness import council as _C

            handoff = ""
            if any(t.kind == "tool" for t in targets):
                # Next leaps 23-c: a council asked from Build › Code hands the
                # tools a summary of THAT session (its caller wrote it).
                given = getattr(council, "handoff", None)
                handoff = given if isinstance(given, str) else await asyncio.to_thread(
                    _C.handoff_text, row, event_bus=getattr(platform, "event_bus", None))
            plan.council = _C.Run(
                check=dict(council.check), handoff=handoff,
                seats={a.id: council.seats[i] for i, a in enumerate(attempts)},
                # Next leaps 23-b: the reviewer the start card showed.
                reviewer=getattr(council, "reviewer", None),
                # Next leaps 23-e: a night council (its own check rule and
                # its tools' cards declined after the night's wait).
                night=bool(getattr(council, "night", False)),
            )
        question: dict[str, Any] = {"role": "user", "content": text or task, "turnId": turn_id}
        from ...providers import egress as _egress

        # R0.2: said on the question and the reply line, as for every
        # coding-session turn (``build.start_build_turn``; an app holding the
        # session local counts too).
        ran_local_only = local_only or bool(_egress.clean_holds(setup.get(_egress.HOLDS_KEY)))
        if ran_local_only:
            question["localOnly"] = True
        saved = await asyncio.to_thread(S.append_lines, platform.engine, thread_id, [question])
        if not saved.get("ok"):
            raise HTTPException(status_code=404, detail="no such coding session")
        logs = _turn_logs(d)
        # v1.398.0: a night task's attempts run under the night wait — armed
        # while the driver task is created (each attempt's context copies it).
        night_token = (
            _night.set_turn(_night.NightTurn(
                task_id=str(night_task["id"]), card_wait_s=_night.card_wait_seconds(platform.config),
                engine=platform.engine,
            ))
            if night_task is not None else None
        )
        try:
            lg = logs.start(turn_id, thread_id, recorded_turn(
                platform.engine, thread_id, turn_id,
                A.run_attempts(platform, getattr(d, "_PERSONAS", {}), plan),
                platform=platform, no_limit=no_limit, local_only=ran_local_only,
            ))
        finally:
            if night_token is not None:
                _night.reset_turn(night_token)
        lg.surface = "build"
        with contextlib.suppress(Exception):
            # 26-d review round 3: the attempts' entry of the shared room ends
            # in their own driver; a turn torn down before it ever ran leaves
            # none behind (after that end, nothing is left to take off).
            from ...harness import night_pay as _night_pay

            lg.task.add_done_callback(lambda _t, _tid=turn_id: _night_pay.forget(_tid))
        if started_by != _night.BY_PERSON:
            _night.note_unattended_turn(turn_id, thread_id, started_by)
            with contextlib.suppress(Exception):
                lg.task.add_done_callback(lambda _t, _tid=turn_id: _night.forget_unattended_turn(_tid))
                if night_task is not None:
                    # v1.398.0 review: the attempts' time counts against the
                    # TASK's limit too.
                    lg.task.add_done_callback(
                        lambda _t, _lg=lg, _ntid=str(night_task["id"]): _night.ran_later(
                            platform.engine, _ntid, getattr(_lg, "started_at", None),
                        )
                    )
                from .night import wake_night_loop

                lg.task.add_done_callback(lambda _t: wake_night_loop())
        started = True
        return lg
    finally:
        _STARTING.discard(thread_id)
        if not started:
            # 26-d review round 3: listed in the shared pay-per-use room, but
            # no attempt started: off the list, nothing spent.
            from ...harness import night_pay as _night_pay

            _night_pay.forget(turn_id)
        if made and not started and start is not None:
            # Refused after the worktrees were made (the question could not be
            # written): they hold nothing of the user's — undone.
            await asyncio.to_thread(_undo, made, start.sha)


def _archiver(d: Any) -> Any:
    """Next leaps 23-a: Keep and Discard all archive a council's tool
    sessions (``council.archiver``) — on this loop, from the git thread."""
    from ...harness import council as _C

    return _C.archiver(d.platform, asyncio.get_running_loop())


async def _hosted_refusal(d: Any, thread_id: str) -> "JSONResponse | None":
    """Next leaps 23-c: a council HOST (the hidden Chat › Code session a
    Build › Code session's council runs on, ``harness/council_hosts``) is
    asked the council only from that Build › Code session's own routes
    (``routes/build_app_council``), which hold it while it starts."""
    from ...harness.council_hosts import ASK_FROM_ITS_SESSION, is_hidden

    row = await asyncio.to_thread(S.get_row, d.platform.engine, thread_id)
    if row is not None and is_hidden(row):
        return JSONResponse(status_code=409, content={"detail": ASK_FROM_ITS_SESSION})
    return None


def _folder_lock(folder: str, fn: Any) -> Any:
    """Next leaps 23-d: Keep and Undo Keep of plain copies write the user's
    folder under its own lock (``hosted/checkpoints.folder_locked``, the
    lock a Build › Code session's files are written under). BLOCKING."""
    from ...hosted import checkpoints as CK

    return CK.folder_locked(folder, fn)


def register(app: FastAPI, d: Any) -> None:
    from .build import _COMPACTING, _STARTING, COMPACTING_SENTENCE, _running_turn
    from .build_git import _GIT_ACTING, GIT_BUSY, GIT_RUNNING, _locked

    @app.post("/build/sessions/{thread_id}/council/plan")
    async def council_plan(thread_id: str, body: CouncilPlanBody) -> Any:
        """Next leaps 23-a: THE START CARD — reads only, starts nothing. Each
        seat's place and cost, its account's usage window as last read, the
        one check, and "About three times the usage of one reply"; or ONE
        refusal in words (a tool not installed or not signed in, a cloud
        tool under Local only, a pay-per-use seat past its limit, …)."""
        from ...harness import council as _C

        hosted = await _hosted_refusal(d, thread_id)
        if hosted is not None:
            return hosted
        try:
            prep = await _C.prepare(d, thread_id, body.task, list(body.seats or []))
        except _C.CouncilRefused as exc:
            return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
        _C.keep_plan(prep)
        return prep.card()

    @app.post("/build/sessions/{thread_id}/council/start")
    async def council_start(thread_id: str, body: CouncilStartBody) -> Any:
        """Next leaps 23-a: START what the start card showed (SSE: the same
        frames as the session's turn route). The plan id proves the card was
        seen; the seats are read again and a change since (a seat that would
        be pay per use now, another account, another check) is refused in
        words — nothing starts that the card did not show."""
        import secrets

        from ...harness import council as _C
        from .build import RUNNING_SENTENCE, SessionBusy, _TURN_ID_RX
        from .chat import _follow_response, _turn_logs

        turn_id = (body.turn_id or "").strip()
        if turn_id and not _TURN_ID_RX.match(turn_id):
            raise HTTPException(status_code=400, detail="turn_id may hold letters, digits, '-', '_' and '.' only")
        if turn_id:
            existing = _turn_logs(d).get(turn_id)
            if existing is not None:
                if existing.thread_id != thread_id:
                    raise HTTPException(status_code=409, detail="That turn belongs to another conversation.")
                return _follow_response(existing.follow(with_ids=body.ids))
        else:
            turn_id = "bt_" + secrets.token_hex(8)
        hosted = await _hosted_refusal(d, thread_id)
        if hosted is not None:
            return hosted
        try:
            shown = _C.take_plan(body.plan_id, thread_id)
            now = await _C.prepare(d, thread_id, shown.task, shown.seats_in)
        except _C.CouncilRefused as exc:
            return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
        what = _C.changed(shown, now)
        if what:
            return JSONResponse(status_code=409, content={"detail": _C.PLAN_CHANGED.format(what=what)})
        start_body = SimpleNamespace(device_id=body.device_id or "")
        try:
            lg = await maybe_start(d, thread_id, shown.task, turn_id, start_body, council=now)
        except SessionBusy:
            _C.put_back(shown)
            return JSONResponse(
                status_code=409,
                content={"detail": RUNNING_SENTENCE, "turn_id": _running_turn(d, thread_id)},
            )
        if lg is None:  # never for a council (its request is never None)
            raise HTTPException(status_code=500, detail="The council could not start.")
        return _follow_response(lg.follow(with_ids=body.ids))

    @app.post("/build/sessions/{thread_id}/attempts/keep")
    async def keep_attempt(thread_id: str, body: KeepBody) -> Any:
        """KEEP ONE ATTEMPT (``harness/attempts.keep``): its work is committed
        on its branch and merged into the session's branch (or, for a session
        that worked in its folder directly, the session moves onto it); the
        attempts' folders go to the trash, their branches kept. Refused in
        words while any attempt still runs, on a merge conflict (nothing
        moved), and when the session's own branch is not clean."""
        if thread_id in _GIT_ACTING:
            return JSONResponse(status_code=409, content={"detail": GIT_BUSY})
        if thread_id in _COMPACTING:
            return JSONResponse(status_code=409, content={"detail": COMPACTING_SENTENCE})
        running = _running_turn(d, thread_id)
        if thread_id in _STARTING or running:
            words = A.KEEP_RUNNING if running and running in A.running_for(thread_id) else GIT_RUNNING
            return JSONResponse(status_code=409, content={"detail": words})
        _STARTING.add(thread_id)
        _GIT_ACTING.add(thread_id)
        platform = d.platform
        try:
            archive = _archiver(d)
            return await asyncio.to_thread(
                _locked, thread_id,
                lambda: A.keep(platform, thread_id, body.turn_id, body.attempt, before_trash=archive,
                               # Next leaps 23-d: plain copies land under the folder's lock.
                               folder_lock=_folder_lock),
            )
        except A.AttemptsRefused as exc:
            return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001 — GitRefused from the lock wait
            status = getattr(exc, "status", None)
            if isinstance(status, int):
                content: dict[str, Any] = {"detail": plain_failure("That could not be done right now. Try again in a moment.", exc)}
                if getattr(exc, "details", ""):
                    content["details"] = exc.details  # type: ignore[attr-defined]
                return JSONResponse(status_code=status, content=content)
            raise
        finally:
            _GIT_ACTING.discard(thread_id)
            _STARTING.discard(thread_id)

    @app.post("/build/sessions/{thread_id}/attempts/undo-keep")
    async def undo_keep_attempt(thread_id: str, body: DiscardBody) -> Any:
        """Next leaps 23-d: UNDO KEEP of a council on plain copies
        (``harness/attempts.undo_keep``): every file Keep wrote or removed in
        the folder goes back from the copies Keep put in the trash — only
        while each is still exactly as Keep left it. Refused in words while
        the session runs, and for a council asked from a Build › Code
        session (its own route undoes it). H-21: its busy words name no
        branch and no git action (a plain folder has neither): the council's
        own message still running is ``A.UNDO_RUNNING``, another reply
        ``A.UNDO_ANSWERING``, another change of the session ``A.UNDO_BUSY``."""
        if thread_id in _GIT_ACTING:
            return JSONResponse(status_code=409, content={"detail": A.UNDO_BUSY})
        if thread_id in _COMPACTING:
            return JSONResponse(status_code=409, content={"detail": COMPACTING_SENTENCE})
        running = _running_turn(d, thread_id)
        if thread_id in _STARTING or running:
            words = A.UNDO_RUNNING if running and running in A.running_for(thread_id) else A.UNDO_ANSWERING
            return JSONResponse(status_code=409, content={"detail": words})
        _STARTING.add(thread_id)
        _GIT_ACTING.add(thread_id)
        platform = d.platform
        try:
            return await asyncio.to_thread(
                _locked, thread_id,
                lambda: A.undo_keep(platform, thread_id, body.turn_id, folder_lock=_folder_lock),
            )
        except A.AttemptsRefused as exc:
            return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001 — GitRefused from a lock wait
            status = getattr(exc, "status", None)
            if isinstance(status, int):
                # H-21 review 2: the session's lock held past the wait ends in
                # the git lock's own words ("branch", "git action"), untrue in
                # a plain folder: said as another change of the session.
                if str(exc) == GIT_BUSY:
                    return JSONResponse(status_code=409, content={"detail": A.UNDO_BUSY})
                return JSONResponse(status_code=status, content={"detail": plain_failure("That could not be done right now. Try again in a moment.", exc)})
            raise
        finally:
            _GIT_ACTING.discard(thread_id)
            _STARTING.discard(thread_id)

    @app.post("/build/sessions/{thread_id}/attempts/discard")
    async def discard_attempts(thread_id: str, body: DiscardBody) -> Any:
        """DISCARD ALL (review, v1.397.0): every attempt's folder of that
        message goes to the trash, every branch stays (``harness/attempts.
        discard``). Refused in words while the session runs, for a card a
        branched session copied, and when nothing is left to discard."""
        if thread_id in _GIT_ACTING:
            return JSONResponse(status_code=409, content={"detail": GIT_BUSY})
        if thread_id in _COMPACTING:
            return JSONResponse(status_code=409, content={"detail": COMPACTING_SENTENCE})
        running = _running_turn(d, thread_id)
        if thread_id in _STARTING or running:
            words = A.KEEP_RUNNING if running and running in A.running_for(thread_id) else GIT_RUNNING
            return JSONResponse(status_code=409, content={"detail": words})
        _STARTING.add(thread_id)
        _GIT_ACTING.add(thread_id)
        platform = d.platform
        try:
            archive = _archiver(d)
            return await asyncio.to_thread(
                _locked, thread_id, lambda: A.discard(platform, thread_id, body.turn_id, before_trash=archive),
            )
        except A.AttemptsRefused as exc:
            return JSONResponse(status_code=exc.status, content={"detail": str(exc)})
        except Exception as exc:  # noqa: BLE001 — GitRefused from the lock wait
            status = getattr(exc, "status", None)
            if isinstance(status, int):
                return JSONResponse(status_code=status, content={"detail": plain_failure("That could not be done right now. Try again in a moment.", exc)})
            raise
        finally:
            _GIT_ACTING.discard(thread_id)
            _STARTING.discard(thread_id)


__all__ = ["CouncilPlanBody", "CouncilStartBody", "DiscardBody", "KeepBody", "WORDS_ONLY", "maybe_start",
           "menu_rows", "register", "request_of"]
