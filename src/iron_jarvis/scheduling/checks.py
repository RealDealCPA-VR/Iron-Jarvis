"""The add-time rules of a schedule, ONE function for every door that saves
one: ``POST /schedules`` and ``PATCH /schedules/{name}`` (``daemon/routes/
system``), Accept on a schedule Iron Jarvis offers (next leaps 19-b,
``daemon/routes/schedule_offers``), and chat's ``schedule_create`` and
``schedule_update`` (``from_user=False``: an agent-made payload may carry no
pre-run script). Moved here word for word from the routes' closure so a new
door cannot keep a weaker copy.

:func:`check_payload` RAISES :class:`ScheduleRefused` with the HTTP status
and the sentence the route answers with. BLOCKING when ``workspace_root`` is
set (the folder probe writes a file): callers hop it off the loop.
"""

from __future__ import annotations

from typing import Any

from . import knobs


class ScheduleRefused(Exception):
    """A schedule the add-time rules refuse: ``status_code`` and ``detail``
    are what the route answers with."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = int(status_code)
        self.detail = str(detail)


def _workflow_steps(platform: Any, payload: dict) -> Any:
    """The steps of the saved workflow a workflow schedule names (or its
    inline steps), so its inputs are checked against what reads them
    (release 11). None when it names none or it cannot be read. BLOCKING."""
    steps = payload.get("steps")
    if isinstance(steps, list):
        return steps
    ref = payload.get("workflow") or payload.get("name")
    if not isinstance(ref, str) or not ref.strip():
        return None
    try:
        import json

        from ..workflows.store import WorkflowStore

        rec = WorkflowStore(platform.engine).get(ref.strip())
        return json.loads(rec.steps_json or "[]") if rec is not None else None
    except Exception:  # noqa: BLE001 - unreadable: the other rules still apply
        return None


def _fire_model(platform: Any, payload: dict) -> "tuple[str, str]":
    """H-1: ``(provider, model)`` a task fire of ``payload`` would run on, as
    the fire's own door judges it (``orchestrator.create_session``): the
    payload's pair, else (H-1 review) the custom agent's own pair when it
    names one (``agents/resolve.resolve_for_unattended``: the payload's
    provider, else the agent's; the payload's model, else the agent's), else
    the app's default provider with its default model. A schedule a Local
    only run made names no model, so its edit is judged by the model it would
    really use, never refused for naming none. BLOCKING (one agent read);
    never raises."""
    provider = str(payload.get("provider") or "").strip()
    model = str(payload.get("model") or "").strip()
    agent = payload.get("agent_type")
    if isinstance(agent, str) and agent.strip():
        try:
            rec = platform.agents_registry.get(agent.strip())
        except Exception:  # noqa: BLE001 - a builtin, or none: the default
            rec = None
        if rec is not None:
            provider = provider or str(getattr(rec, "provider", "") or "").strip()
            model = model or str(getattr(rec, "model", "") or "").strip()
    if provider:
        return provider, model
    cfg = getattr(platform, "config", None)
    default = str(getattr(cfg, "default_provider", "") or "")
    return default, model or str(getattr(cfg, "default_model", "") or "")


#: H-1 review: what a schedule set up INSIDE Local only work answers when its
#: runs would leave this network (every one would be refused by name): a
#: schedule that could never run is never made (19-b's rule), at the door,
#: in words that fit the door. ``{model}`` is the model a run would use.
LOCAL_ONLY_SCHEDULE = (
    "This work is Local only, so a schedule it sets up may run only on a model on this PC or your own "
    "network, and {model} is not one, so every run would be refused. {nothing}"
)
#: H-1 review: the way out, for a task schedule and for a workflow's.
LOCAL_ONLY_SCHEDULE_FIX_TASK = (
    " Name a model on this PC or your network for it, or set it up from a chat that is not Local only."
)
LOCAL_ONLY_SCHEDULE_FIX_WORKFLOW = (
    " Its steps run on the default model: make a model on this PC or your network the default, or set it "
    "up from a chat that is not Local only."
)
#: H-1 review 2: what an EDIT of a schedule that already runs Local only
#: answers when its new words or model would leave this network (the page's
#: form, chat's ``schedule_update`` from a chat that is not Local only): the
#: Accept sentence (``offers.LOCAL_ONLY_OFF_NETWORK``) is about an offer and
#: "your newest chat", untrue here. Removing the schedule is the way out of
#: Local only, so the way out here is a model that stays home.
LOCAL_ONLY_SCHEDULE_EDIT = (
    "This schedule is Local only, so it may run only on a model on this PC or your own network, and "
    "{model} is not one, so every run would be refused. Nothing was changed. Name a model on this PC or "
    "your network for it."
)
#: H-1 review: what a fire's model and words are read from. An edit that
#: changes none of them (a pause, a new time) lands nothing new to judge.
_FIRE_KEYS = ("task", "provider", "model", "agent_type")
#: C15-B15: what a workflow schedule's run reads from.
_WORKFLOW_FIRE_KEYS = ("workflow", "name", "steps", "inputs")


def local_only_problem(platform: Any, kind: str, payload: Any, *, nothing: str = "Nothing was made.") -> str:
    """H-1 review: the refusal of a Local only ``payload`` (one a door just
    stamped, ``scheduling/tools.stamp_local_only``) whose runs would leave
    this network, "" when it is not Local only or its runs stay home. A task
    schedule is judged by the model its fire would use (``_fire_model``); a
    workflow schedule by the default model, its agent steps' (none when its
    steps ask no model, ``fixed_steps.uses_no_model``); an event schedule
    runs no model. BLOCKING (a saved workflow's steps are read); never
    raises."""
    if not isinstance(payload, dict) or payload.get("local_only") is not True:
        return ""
    try:
        if kind == "task":
            provider, model = _fire_model(platform, payload)
            fix = LOCAL_ONLY_SCHEDULE_FIX_TASK
        elif kind == "workflow":
            from .fixed_steps import uses_no_model

            inputs = payload.get("inputs")
            if uses_no_model(_workflow_steps(platform, payload), [inputs] if isinstance(inputs, dict) else None):
                return ""
            provider, model = _fire_model(platform, {})
            fix = LOCAL_ONLY_SCHEDULE_FIX_WORKFLOW
        else:
            return ""
        from ..providers import egress
        from .offers import _model_stays_home

        gone = egress.peer_gone_name(provider, getattr(platform, "providers", None))
        if gone:
            # Next leaps 42-a review round 7: a model a paired computer no
            # longer shares is not off this network, and no chat can make it
            # run: what really happened, by the computer's name. Still
            # nothing is made.
            return gone_schedule_words(gone, kind, nothing)
        if _model_stays_home(platform, provider, model):
            return ""
        shown = _shown_model(platform, provider, model)
    except Exception:  # noqa: BLE001 - unsure: it does not stay home
        shown, fix = "the model it would use", ""
    return LOCAL_ONLY_SCHEDULE.format(model=shown, nothing=nothing) + fix


#: 42-a review round 7: the way on when a schedule's runs would use a model a
#: paired computer no longer shares (a task's own model wins over its agent's
#: and the default's, ``_fire_model``; a workflow's steps use the default).
GONE_SCHEDULE_FIX_TASK = " Name another model for it."
GONE_SCHEDULE_FIX_WORKFLOW = " Its steps run on the default model: pick another default model in Settings."


def gone_schedule_words(computer: str, kind: str, nothing: str) -> str:
    """The refusal of a schedule whose runs would use a model *computer* no
    longer shares: "desk no longer shares its models with this computer.",
    *nothing* ("Nothing was made."), and the one way on. Never raises."""
    from ..providers.failure_words import peer_gone_words

    fix = GONE_SCHEDULE_FIX_WORKFLOW if kind == "workflow" else GONE_SCHEDULE_FIX_TASK
    return f"{peer_gone_words(computer)} {nothing}{fix}"


def _shown_model(platform: Any, provider: str, model: str) -> str:
    """The model a refusal names: "OpenAI (gpt-5)", or "the default model"
    when no provider is known. Never raises."""
    try:
        from ..providers.egress import friendly_name

        name = friendly_name(provider, getattr(platform, "providers", None)) if provider else "the default model"
    except Exception:  # noqa: BLE001
        name = provider or "the default model"
    return f"{name} ({model})" if model else name


def _browsed_with_nobody_there(platform: Any, name: str) -> bool:
    """07-c review: whether the stored schedule ``name`` already uses the
    Jarvis browser with nobody there (``browser`` "jarvis", no recording to
    replay). False for a new name, and when it cannot be read (the phone's
    refusal then holds: fails closed). BLOCKING (one SQLite read)."""
    from ..browser.unattended import wanted

    sched = getattr(platform, "scheduler", None)
    try:
        row = sched.get(name) if sched is not None and name else None
        stored = row.decoded_payload() if row is not None else {}
    except Exception:  # noqa: BLE001 — unreadable: not already on
        return False
    return isinstance(stored, dict) and wanted(stored.get("browser")) and not stored.get("replay")


def check_payload(platform: Any, name: str, kind: str, payload: dict, *, from_user: bool = True) -> None:
    """The add-time rules, shared by POST and PATCH (v1.299.0) so an edit
    can never land a payload the add would have refused. Fail NOW, not at
    3am fire time: a task schedule needs its prompt, a typo'd destination
    would silently deliver to nobody, an unknown agent would silently run
    as builder, and a knob the fire cannot honour is refused by name.
    BLOCKING when ``workspace_root`` is set (the folder probe writes a
    file) — the callers hop it off the loop."""
    if kind == "task" and not str(payload.get("task") or "").strip():
        raise ScheduleRefused(
            status_code=400, detail="a task schedule needs 'task' text in payload"
        )
    # v1.171.0 (contract 3): a task schedule may name WHO does the work —
    # validated NOW, not at 3am fire time. The name must be a builtin
    # agent type or an existing dynamic agent's exact name (the same keys
    # the fire resolves against). A non-string is refused, never coerced.
    raw_agent = payload.get("agent_type") if kind == "task" else None
    if raw_agent not in (None, ""):
        from ..core.models import AgentType

        agent = raw_agent.strip() if isinstance(raw_agent, str) else ""
        builtin = {t.value for t in AgentType}
        try:
            dynamic = {r.name for r in platform.agents_registry.list()}
        except Exception:  # noqa: BLE001 — a broken registry refuses, never guesses
            dynamic = set()
        if not agent or (agent not in builtin and agent not in dynamic):
            raise ScheduleRefused(
                status_code=422,
                detail=(
                    f"unknown agent_type {raw_agent!r} — use a builtin agent "
                    "type or an existing custom agent's name (Agents page)"
                ),
            )
    # v1.424.0 (D6): a task schedule may name the Iron-Proxy ACCOUNT its
    # runs use (``payload.account``) — checked NOW by the one rule
    # (``iron_proxy.choice``): one Iron-Proxy lists, turned on, of the
    # vendor the run's model is on (the payload's model, else the
    # schedule's custom agent's, else the default). The fire checks it
    # again and pins every lease to it.
    raw_account = payload.get("account") if kind == "task" else None
    if raw_account not in (None, ""):
        if not isinstance(raw_account, str):
            raise ScheduleRefused(status_code=422, detail="account must be an account's id (text)")
        from ..iron_proxy import choice as _choice

        provider = str(payload.get("provider") or "")
        model = str(payload.get("model") or "")
        if not provider and isinstance(raw_agent, str) and raw_agent.strip():
            try:
                rec = platform.agents_registry.get(raw_agent.strip())
            except Exception:  # noqa: BLE001 — a builtin, or none: the default
                rec = None
            if rec is not None and str(getattr(rec, "provider", "") or "").strip():
                provider = str(rec.provider)
                model = model or str(getattr(rec, "model", "") or "")
        _row, why = _choice.check(platform, raw_account, provider, model, who="schedule")
        if not why and isinstance(raw_agent, str) and raw_agent.strip():
            # v1.424.0 (review): a custom agent with an account of ITS
            # OWN runs on it (its scope's pin is armed inside the
            # schedule's) — another account named here is refused in
            # words, never quietly lost at the fire.
            try:
                _rec = platform.agents_registry.get(raw_agent.strip())
            except Exception:  # noqa: BLE001 — a builtin: no account of its own
                _rec = None
            why = _choice.agent_conflict(platform, raw_account, _rec, who="schedule")
        if why:
            raise ScheduleRefused(status_code=409, detail=why)
    # The intelligence plan, release 11: a workflow schedule's inputs, each
    # a plain value or a rule code fills at the fire (the newest file of a
    # kind in the workflow's folder). Refused NOW in words, never at 3am.
    if "inputs" in payload:
        from .fixed_steps import check_inputs

        problem = check_inputs(payload.get("inputs"), _workflow_steps(platform, payload)) if kind == "workflow" else (
            "inputs apply to workflow schedules only"
        )
        if problem:
            raise ScheduleRefused(status_code=422, detail=problem)
    wanted = payload.get("notify_channels")
    if wanted is not None:
        # C15-B15: reject non-list or non-string notify_channels before iteration
        # so bare strings ("telegram") are not split into letters and ints do not 500.
        if not isinstance(wanted, list) or not all(
            isinstance(c, str) and c.strip() for c in wanted
        ):
            raise ScheduleRefused(
                status_code=400,
                detail="notify_channels must be a list of destination names",
            )
        if wanted:
            known = set(platform.notifier.channels())
            unknown = [c for c in wanted if c not in known]
            if unknown:
                raise ScheduleRefused(
                    status_code=400,
                    detail=f"unknown destination(s): {', '.join(unknown)} — "
                    f"add them on the Notifications page first",
                )
    # Next leaps 19-b re-check + C15-B15: a Local only schedule (task OR
    # workflow; this payload says so, or the stored one does: no edit takes it
    # off, ``update_task``) must run on a model that stays on this network (or
    # use no model at all), or every fire is refused.
    if kind in ("task", "workflow"):
        stored: dict = {}
        sched = getattr(platform, "scheduler", None)
        try:
            row = sched.get(name) if sched is not None and name else None
            stored = row.decoded_payload() if row is not None else {}
        except Exception:  # noqa: BLE001 - unreadable: this payload decides
            stored = {}
        was_home = isinstance(stored, dict) and stored.get("local_only") is True
        if payload.get("local_only") is True or was_home:
            if kind == "task":
                from .offers import LOCAL_ONLY_OFF_NETWORK, _model_stays_home

                # H-1 review: an edit of a schedule that already runs Local only
                # and changes neither its words nor its model (a pause, a new
                # time, "report here") lands nothing new, so it is never refused
                # here: a pause always works. Its fire still refuses by name.
                same = was_home and all(payload.get(k) == stored.get(k) for k in _FIRE_KEYS)
                pair = _fire_model(platform, payload)
                from ..providers import egress

                gone = "" if same else egress.peer_gone_name(pair[0], getattr(platform, "providers", None))
                if gone:
                    # Next leaps 42-a review round 7: a model a paired computer no
                    # longer shares, asked FIRST: what really happened, by the
                    # computer's name, never "could never run" or "not on your
                    # network". Still refused: nothing is made or changed.
                    raise ScheduleRefused(status_code=409, detail=gone_schedule_words(
                        gone, kind, "Nothing was changed." if was_home else "Nothing was made."))
                if not same and not _model_stays_home(platform, *pair):
                    # H-1 review 2: an edit says its own sentence; Accept and
                    # Rehearse (no row yet) keep the offer's.
                    detail = (LOCAL_ONLY_SCHEDULE_EDIT.format(model=_shown_model(platform, *pair)) if was_home
                              else LOCAL_ONLY_OFF_NETWORK)
                    raise ScheduleRefused(status_code=409, detail=detail)
            else:
                same = was_home and all(payload.get(k) == stored.get(k) for k in _WORKFLOW_FIRE_KEYS)
                if not same:
                    check_body = dict(payload)
                    check_body["local_only"] = True
                    problem = local_only_problem(
                        platform,
                        "workflow",
                        check_body,
                        nothing="Nothing was changed." if was_home else "Nothing was made.",
                    )
                    if problem:
                        raise ScheduleRefused(status_code=409, detail=problem)
    # v1.299.0: the knobs, ONE rule set (scheduling/knobs.validate_knobs)
    # for POST, PATCH and the agent-made tool. A route is the user.
    try:
        knobs.validate_knobs(
            payload,
            name=name,
            kind=kind,
            scheduler=platform.scheduler,
            skills=getattr(platform, "skills", None),
            from_user=from_user,
        )
    except knobs.KnobError as exc:
        raise ScheduleRefused(status_code=exc.status, detail=exc.detail) from None
    if isinstance(payload, dict) and "desktop" in payload:
        # 35-c: a saved desktop task, on Windows, its steps and checks read
        # and checked again (``desktop/replay.check_schedule_knob``).
        from ..desktop.replay import check_schedule_knob as _desktop_knob

        try:
            _desktop_knob(platform, payload)
        except knobs.KnobError as exc:
            raise ScheduleRefused(status_code=exc.status, detail=exc.detail) from None
    if isinstance(payload, dict) and ("browser" in payload or "replay" in payload):
        # 07-b: the Jarvis browser on, a recording with a check, no value
        # asked each time (``browser/replay.check_schedule_knob``).
        from ..browser.replay import check_schedule_knob

        if "replay" in payload:
            try:
                check_schedule_knob(platform, payload)
            except knobs.KnobError as exc:
                raise ScheduleRefused(status_code=exc.status, detail=exc.detail) from None
        else:
            # Next leaps 07-c: an agent that uses the Jarvis browser with
            # nobody there needs it on (Read pages only or Read and act).
            # 07-c review: and it is given that on the PC, never from a
            # paired phone: refused there only when this payload turns it on
            # (the stored schedule did not already browse with nobody
            # there), so a pause or a new time still works from the phone.
            # 07-c review 3: and never from other work no person at this PC
            # started once a phone has been paired (``away_refusal``).
            from ..browser.unattended import OFF_REFUSAL, away_refusal, off_refusal

            words = off_refusal(platform)
            if not words and not _browsed_with_nobody_there(platform, name):
                words = away_refusal(platform)
            if words:
                raise ScheduleRefused(status_code=422 if words == OFF_REFUSAL else 403, detail=words)
