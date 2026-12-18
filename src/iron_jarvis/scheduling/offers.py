"""IT OFFERS TO RUN BY ITSELF (next leaps 19-b, build-out plan R4.37, idea 19).

When the three times a task was asked for in chat (19-a's repeat, a skill
draft written from those chats) fell on a RHYTHM (``learning/repeats.
rhythm``: the same weekday in consecutive weeks, or the same day of the
month), the night review makes ONE offer beside the skill draft:
"Run this by itself each Monday at 9am?". It waits in Improvements under
"Tasks Iron Jarvis could run on a schedule".

THE RULES (each pinned in ``tests/test_next_leaps_19b_offer.py``):

* NOTHING IS MADE OR RUN UNASKED (the plan's calm rule for R4.37): the night
  review only writes this row (no model, no schedule, no rehearsal). The
  schedule is made only when the owner presses Accept (two presses: it
  starts work by itself), and a rehearsal runs only when they press
  Rehearse (06-a's own rehearsal, ``tools/rehearsal_runs`` kind ``offer``;
  never a second one).
* THE SCHEDULE'S WORDS ARE THE OWNER'S: ``words`` is the owner's own request
  from the newest of the tasks, read from its chat (masked), never a model's
  words: a schedule's words are read as the owner's on every run. The skill
  draft rides the schedule's ``skills`` knob (only once it is a skill), never
  its words.
* THE RUN USES WHAT THE CHATS USED: the newest task's provider, model AND
  account (19-a's evidence), never a vendor's Default or another account. An
  offer is never made without a model. An account gone or turned off is
  refused at Accept and at Rehearse (``scheduling/checks``, the same rule as
  every door that saves a schedule) and again at each fire (the platform's
  ``pin_for``): the run does not happen and says why.
* LOCAL ONLY STAYS LOCAL ONLY: when any of the tasks was in a Local only
  chat or answered by a model on the owner's PC or network (19-a's
  ``_home_if_here``; unsure = home), the schedule's payload carries
  ``local_only`` and EVERY fire, and the rehearsal, runs Local only
  (``platform._dispatch_scheduled``), whatever becomes of the chat it
  reports to (the newest of the chats, ``chat_thread_id``, idea 39). It is
  read again from the chats at Accept and at Rehearse (:func:`runs_home`),
  and no edit can take it off (``Scheduler.update_task``). Local only work
  whose newest model leaves this network is never offered, made or
  rehearsed (:data:`LOCAL_ONLY_OFF_NETWORK`): it could never run.
* A DELETED CHAT takes its offer with it (``drop_thread``), and an offer is
  made only from tasks still in their chats, read again (``repeats.reread``):
  19-a's draft keeps none of the owner's words.
* DECLINE IS FINAL for that task: the row is ``declined``, and no offer is
  made again for its skill draft or for a request like it.
* ONE ADD-TIME RULE: Accept saves through ``scheduling/checks.check_payload``,
  the rules ``POST /schedules`` applies.

``kind`` is ``task`` (a schedule that asks a model to do the task again each
time) or, the intelligence plan's release 11, ``steps``: when the record
shows the times were done in the SAME STEPS (``scheduling/fixed_steps``),
the offer is to save those steps as a workflow of FIXED STEPS (no model)
with the one value that changed each time as a named input, and run it on
the rhythm. Its rules, on top of the ones above:

* ONE OFFER PER JOB: a ``steps`` offer REPLACES the ``task`` offer for that
  draft (never both); Decline is final for both kinds, and a job whose offer
  was accepted is not offered again.
* ONE YES, AFTER THE REHEARSAL: Accept is refused until 06-b's rehearsal of
  these very steps (Rehearse, ``tools/rehearsal_runs.start_offer``) has
  finished with nothing refused, nothing that would ask and no question it
  stopped at (:func:`rehearsal_problem`). Accept is then ONE press.
* NO MODEL, NO ACCOUNT: the saved steps ask no model, so the schedule names
  no model and no account, and Local only has nothing to keep home.
* THE SAVE CHECKS: Accept saves the workflow through the one check every
  door that saves a workflow applies (``workflows/checks.step_problem``) and
  the leak rule again (``fixed_steps.leak_problem``), and the schedule
  through ``scheduling/checks.check_payload`` (its inputs rule too).
* A DECLINED offer keeps none of the steps (they hold file names).

Every function here is BLOCKING (SQLite): async callers hop it off the loop.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from sqlmodel import Field, SQLModel, select

from ..core.db import session_scope
from ..core.ids import new_id, utcnow

log = logging.getLogger(__name__)

WAITING = "waiting"
ACCEPTED = "accepted"
DECLINED = "declined"
STATUSES = (WAITING, ACCEPTED, DECLINED)
#: 19-b: a schedule that asks a model to do the task each time.
KIND_TASK = "task"
#: Release 11: fixed steps (a workflow of tool steps, no model) on a schedule.
KIND_STEPS = "steps"

#: Chat skill drafts looked at in one pass, and offers made at most.
LOOK = 20
OFFERS_MAX = 2
#: 19-b re-check: a Rehearse claim older than this was left by a press
#: that failed (or a daemon that stopped): it is free again.
CLAIM_STALE_S = 300.0


def _now() -> float:
    import time

    return time.time()


#: The clock claims are stamped and judged by (tests set it; never a sleep).
CLOCK = _now

#: A schedule's name, at most (the Schedules page's own bound is wider).
NAME_MAX = 60


class ScheduleOfferRecord(SQLModel, table=True):
    """One offer to run a repeated task by itself on its rhythm."""

    __tablename__ = "scheduleoffer"

    id: str = Field(default_factory=lambda: new_id("offer"), primary_key=True)
    #: The name the schedule gets (the skill draft's name).
    title: str = ""
    #: The owner's own request, as 19-a kept it (masked): the schedule's task.
    words: str = ""
    #: The schedule's crontab (this PC's zone), and the rhythm it came from
    #: (``{"kind", "hour", "weekday", "day"}``, ``learning/repeats.Rhythm``).
    cadence: str = ""
    rhythm_json: str = "{}"
    #: The folder the chats worked in ("" = none, or not one folder).
    folder: str = ""
    skill_name: str = ""
    #: The skill draft this offer sits beside (one offer per draft).
    proposal_id: str = Field(default="", index=True)
    #: The draft's evidence (19-a's ``evidence_of``), carried whole.
    evidence_json: str = "{}"
    provider: str = ""
    model: str = ""
    account: str = ""
    #: True when any of the chats was Local only.
    local_only: bool = False
    #: The newest of the chats: the schedule reports there (idea 39).
    chat_thread_id: str = ""
    kind: str = KIND_TASK
    #: 19-b review: a DECLINED offer keeps no words, only the request's
    #: word tokens (sorted, space-joined) to match a like request (Decline
    #: is final for that task, also after one of its chats is deleted).
    match_tokens: str = ""
    #: The newest rehearsal of this offer ("" = never rehearsed; "claim:..."
    #: while one press is starting one).
    rehearsal_id: str = ""
    #: The schedule Accept made.
    schedule_name: str = ""
    #: Release 11 (``kind`` ``steps``): the fixed steps (``fixed_steps.Plan``,
    #: ``step_to_dict`` shape, paths relative to ``folder``), the inputs'
    #: rules, whether they work offline, and the workflow Accept saved.
    #: Additive; "" / False on every 19-b offer.
    steps_json: str = ""
    inputs_json: str = ""
    offline: bool = False
    workflow_name: str = ""
    status: str = Field(default=WAITING, index=True)
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None


class OfferRefused(Exception):
    """An answer that cannot be done, in words for a person; ``status`` is
    the HTTP code the route answers with."""

    def __init__(self, words: str, status: int = 409) -> None:
        super().__init__(words)
        self.words = words
        self.status = status


# --------------------------------------------------------------------------- #
# reading one
# --------------------------------------------------------------------------- #
def get(engine: Any, offer_id: str) -> "ScheduleOfferRecord | None":
    with session_scope(engine) as db:
        row = db.get(ScheduleOfferRecord, str(offer_id or ""))
        if row is not None:
            db.expunge(row)
        return row


def rhythm_of(row: Any) -> Any:
    """The offer's :class:`learning.repeats.Rhythm`, or None when its record
    cannot be read."""
    from ..learning.repeats import Rhythm

    try:
        got = json.loads(getattr(row, "rhythm_json", "") or "{}")
        if not isinstance(got, dict):
            return None
        return Rhythm(kind=str(got["kind"]), hour=int(got["hour"]), weekday=int(got.get("weekday", -1)),
                      day=int(got.get("day", 0)))
    except (KeyError, TypeError, ValueError):
        return None


def evidence(row: Any) -> dict[str, Any]:
    from ..learning.repeats import load_evidence

    return load_evidence(getattr(row, "evidence_json", ""))


def newest_day(row: Any) -> str:
    """"17 November": the day of the newest chat (whose model, account and
    chat the schedule uses). "" when the evidence holds none."""
    from ..learning.repeats import day_of, days_words

    units = [u for u in evidence(row).get("units") or [] if isinstance(u, dict)]
    if not units:
        return ""
    try:
        return days_words([day_of(float(units[0].get("start") or 0.0)).isoformat()])
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


# --------------------------------------------------------------------------- #
# making offers (the night review's ``schedule_offer`` row; no model)
# --------------------------------------------------------------------------- #
def _chat_folders(engine: Any, thread_ids: list[str]) -> dict[str, str]:
    from ..core.models import ChatThreadRecord as T
    from ..harness.sessions import folder_of

    if not thread_ids:
        return {}
    with session_scope(engine) as db:
        rows = list(db.exec(select(T.id, T.setup_json).where(T.id.in_(thread_ids))))  # type: ignore[attr-defined]
    return {str(tid): folder_of(SimpleNamespace(setup_json=setup or "")) for tid, setup in rows}


def _scheduled_already(engine: Any, words: str) -> bool:
    """A schedule's task already says this (19-a's ``ALREADY_SAVED``)."""
    from ..templates import ALREADY_SAVED, similarity, task_tokens
    from .models import ScheduledTaskRecord

    mine = task_tokens(words)
    with session_scope(engine) as db:
        payloads = [str(p or "") for p in db.exec(select(ScheduledTaskRecord.payload_json))]
    for raw in payloads:
        try:
            payload = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        task = payload.get("task") if isinstance(payload, dict) else None
        if isinstance(task, str) and similarity(mine, task_tokens(task)) >= ALREADY_SAVED:
            return True
    return False


def _declined_like(engine: Any, words: str) -> bool:
    """The owner declined an offer for a request like this one (Decline is
    final for that task)."""
    from ..templates import SAME_TASK, similarity, task_tokens

    mine = task_tokens(words)
    with session_scope(engine) as db:
        said = [str(w or "") for w in db.exec(
            select(ScheduleOfferRecord.match_tokens).where(ScheduleOfferRecord.status == DECLINED)
        )]
    return any(similarity(mine, frozenset(w.split())) >= SAME_TASK for w in said if w)


def _accepted_like(engine: Any, words: str) -> bool:
    """The owner already said yes to running a request like this one by
    itself (release 11: a fixed-steps schedule's payload holds no words, so
    the offer's own record answers)."""
    from ..templates import SAME_TASK, similarity, task_tokens

    mine = task_tokens(words)
    with session_scope(engine) as db:
        said = [str(w or "") for w in db.exec(
            select(ScheduleOfferRecord.words).where(ScheduleOfferRecord.status == ACCEPTED)
        )]
    return any(similarity(mine, task_tokens(w)) >= SAME_TASK for w in said if w)


def _fixed_plan(platform: Any, found: list) -> "tuple[Any, str]":
    """Release 11: the fixed steps these tasks make (``fixed_steps.plan``),
    or ``(None, why not)``. Each task's owner is read through the client
    wall (``workmap/clients/wall``: the folder, the words and the files of
    its own rows); a map or a folder that cannot be read makes none (fail
    closed). BLOCKING; never raises."""
    from ..learning import repeats as R
    from . import fixed_steps as F

    try:
        from ..workmap.clients import store as client_store
        from ..workmap.clients.wall import thread_owners

        engine = platform.engine
        cmap = client_store.load_wall_map(engine)
        ids = list(dict.fromkeys(u.ref for u, _lines, _rows in found))
        folders = thread_owners(engine, cmap, ids)
        if folders is None:
            return None, "the chats' folders could not be read"
        seen = {str(folders.get(u.ref, "") or "") for u, _lines, _rows in found}
        if len(seen) != 1:
            return None, "the chats did not all work in one folder"
        folder = seen.pop()
        owners = [R._owner_key(cmap, folder, u.words, R._tools_of(rows)[3]) for u, _lines, rows in found]
        plan = F.plan(platform, [(u.start, rows) for u, _lines, rows in found], folder, owners=owners)
        return plan, ""
    except F.NotFixed as exc:
        return None, str(exc)
    except Exception:  # noqa: BLE001 - unsure: no fixed steps, 19-b's offer
        log.debug("schedule offers: the steps could not be read", exc_info=True)
        return None, "the steps could not be read"


def offer_for(platform: Any, prop: Any, *, tz: Any = None) -> "tuple[ScheduleOfferRecord | None, str]":
    """The offer a chat skill draft ``prop`` would get, and why not when it
    gets none (no row is written here). The draft keeps none of the owner's
    words (19-a), so its tasks are READ AGAIN from their chats
    (``repeats.reread``): a deleted chat's task is not counted, a task whose
    reply now reads low trust ends it, and the words are the newest task's
    own line from its chat. RAISES when a table cannot be read."""
    from ..learning import repeats as R

    engine = platform.engine
    got = R.load_evidence(getattr(prop, "evidence_json", ""))
    if not [u for u in got.get("units") or [] if isinstance(u, dict)]:
        return None, "its record holds no tasks"
    found = R.reread_with_rows(engine, got)
    if found is None:
        raise RuntimeError("the chats of a skill draft could not be read")
    # A deleted chat's task is not read back; fewer than three days left
    # fall on no rhythm below (``rhythm`` needs three different days).
    units = sorted((u for u, _lines, _rows in found), key=lambda u: -u.start)
    if any(u.low_trust or u.remote for u in units):
        return None, "one of its tasks read something from outside"
    rh = R.rhythm([u.start for u in units], tz=tz)
    if rh is None:
        return None, "the times it was asked for fell on no rhythm"
    newest = units[0]
    words = R._masked(" ".join(newest.words.split()))[:2000]
    if not words:
        return None, "the request's words were not kept"
    provider, model = newest.provider.strip(), newest.model.strip()
    # A task in a Local only chat, or one a model on the owner's own PC or
    # network answered, keeps the schedule's runs home (19-a's rule).
    local_only = any(R._home_if_here(platform, u).local_only for u in units)
    if _scheduled_already(engine, words):
        return None, "a schedule already does this"
    if _declined_like(engine, words):
        return None, "you declined to run this by itself before"
    if _accepted_like(engine, words):
        return None, "you already said yes to running this by itself"
    name = str(getattr(prop, "skill_name", "") or "").strip()
    # Release 11: the same steps each time make FIXED steps (no model, no
    # account); anything else is 19-b's offer, as before.
    fixed, why_not = _fixed_plan(platform, found)
    if fixed is not None:
        return ScheduleOfferRecord(
            title=name[:NAME_MAX] or "repeated-task", words=words, cadence=rh.cron,
            rhythm_json=json.dumps({"kind": rh.kind, "hour": rh.hour, "weekday": rh.weekday, "day": rh.day}),
            folder=fixed.folder, skill_name=name, proposal_id=str(prop.id),
            evidence_json=json.dumps(R.evidence_of(R.group_of(units), words=False)),
            provider=provider, model=model, local_only=local_only, chat_thread_id=newest.ref,
            kind=KIND_STEPS, steps_json=json.dumps(fixed.steps), inputs_json=json.dumps(fixed.inputs),
            offline=bool(fixed.offline),
        ), ""
    log.debug("schedule offers: no fixed steps for %s: %s", getattr(prop, "id", ""), why_not)
    if not provider or not model:
        # Never the vendor's Default in place of the model the chats used.
        return None, "the model the chats used is not on record"
    if local_only and not _model_stays_home(platform, provider, model):
        return None, LOCAL_ONLY_OFF_NETWORK
    folders = _chat_folders(engine, list(dict.fromkeys(u.ref for u in units)))
    seen = {folders.get(u.ref, "") for u in units}
    folder = seen.pop() if len(seen) == 1 else ""
    return ScheduleOfferRecord(
        title=name[:NAME_MAX] or "repeated-task", words=words, cadence=rh.cron,
        rhythm_json=json.dumps({"kind": rh.kind, "hour": rh.hour, "weekday": rh.weekday, "day": rh.day}),
        folder=folder, skill_name=name, proposal_id=str(prop.id),
        # The tasks just read, with none of the owner's words (19-a's draft rule).
        evidence_json=json.dumps(R.evidence_of(R.group_of(units), words=False)),
        provider=provider, model=model, account=newest.account, local_only=local_only,
        chat_thread_id=newest.ref, kind=KIND_TASK,
    ), ""


def make_offers(platform: Any, *, tz: Any = None) -> list[ScheduleOfferRecord]:
    """The night review's step (no model, no schedule, no rehearsal): one
    offer for each chat skill draft (waiting or approved) that has none yet
    and whose tasks fell on a rhythm, at most :data:`OFFERS_MAX`. Returns
    the offers made. BLOCKING; RAISES when a table cannot be read."""
    from ..skills.learning_models import SOURCE_CHAT, SkillProposalRecord as P

    engine = platform.engine
    with session_scope(engine) as db:
        offered = select(ScheduleOfferRecord.proposal_id)
        props = list(db.exec(
            select(P).where(P.source == SOURCE_CHAT, P.status.in_(["pending", "approved"]),  # type: ignore[attr-defined]
                            P.id.not_in(offered))  # type: ignore[attr-defined]
            .order_by(P.created_at.desc()).limit(LOOK)  # type: ignore[attr-defined]
        ))
        for p in props:
            db.expunge(p)
    made: list[ScheduleOfferRecord] = []
    for prop in props:
        if len(made) >= OFFERS_MAX:
            break
        offer, why = offer_for(platform, prop, tz=tz)
        if offer is None:
            log.debug("schedule offers: none for %s: %s", prop.id, why)
            continue
        with session_scope(engine) as db:
            db.add(offer)
            db.commit()
            db.refresh(offer)
            db.expunge(offer)
        made.append(offer)
    return made


def drop_thread(db: Any, thread_id: str) -> int:
    """A chat was DELETED (``routes/chat.delete_thread``, inside its own
    transaction, beside 19-a's ``repeats.drop_thread``): an offer still
    waiting that was made from it goes, its words with it. A declined one
    already keeps no words, only the tokens that keep Decline final, and
    stays. A schedule already made is the owner's and stays. How many offers
    changed. RAISES."""
    from ..learning.repeats import load_evidence

    tid = str(thread_id or "")
    changed = 0
    for row in list(db.exec(select(ScheduleOfferRecord).where(ScheduleOfferRecord.status == WAITING))):
        threads = {str(u.get("thread") or "") for u in load_evidence(row.evidence_json).get("units") or []
                   if isinstance(u, dict)}
        if tid not in threads and row.chat_thread_id != tid:
            continue
        db.delete(row)
        changed += 1
    return changed


# --------------------------------------------------------------------------- #
# what Accept and Rehearse run
# --------------------------------------------------------------------------- #
#: 19-b review: Local only work whose newest chat ran on a model that leaves
#: this network: such a schedule could never run (every fire would be
#: refused), so it is not offered, nor made, nor rehearsed.
LOCAL_ONLY_OFF_NETWORK = (
    "Some of this work was Local only, and the model your newest chat used is not on this PC or your "
    "network, so a schedule of it could never run. Nothing was made."
)


def _model_stays_home(platform: Any, provider: str, model: str) -> bool:
    try:
        from ..providers.egress import stays_on_this_network

        return bool(stays_on_this_network(provider, getattr(platform, "providers", None),
                                          getattr(platform, "config", None), model))
    except Exception:  # noqa: BLE001 - unsure: it does not stay home
        return False


def runs_home(platform: Any, row: ScheduleOfferRecord) -> bool:
    """Must this offer's schedule run Local only NOW? Its record said so, or
    one of its tasks, read AGAIN from its chat, is in a Local only chat or
    was answered on the owner's PC or network (19-a's ``_home_if_here``).
    Chats that cannot be read count as Local only (fail closed)."""
    if row.local_only:
        return True
    from ..learning import repeats as R

    found = R.reread(platform.engine, evidence(row))
    if found is None:
        return True
    return any(R._home_if_here(platform, u).local_only for u, _lines in found)

def _skill_kept(platform: Any, name: str) -> bool:
    skills = getattr(platform, "skills", None)
    if skills is None or not name:
        return False
    try:
        return skills.get(name) is not None
    except Exception:  # noqa: BLE001 — unreadable: the schedule goes without it
        return False


def payload_of(platform: Any, row: ScheduleOfferRecord) -> dict[str, Any]:
    """The schedule's payload: the owner's words, the chats' provider, model
    and account, the skill once it is one, the chats' folder, and Local only
    as the chats say NOW (:func:`runs_home`)."""
    payload: dict[str, Any] = {"task": row.words, "provider": row.provider, "model": row.model}
    if row.account:
        payload["account"] = row.account
    if _skill_kept(platform, row.skill_name):
        payload["skills"] = [row.skill_name]
    if row.folder:
        payload["workspace_root"] = row.folder
    if runs_home(platform, row):
        # Every fire runs Local only (``platform._dispatch_scheduled``),
        # whatever becomes of the chat it reports to.
        payload["local_only"] = True
    return payload


def schedule_name(platform: Any, row: ScheduleOfferRecord) -> str:
    """A name no schedule has: the offer's title, then "-2", "-3", …"""
    import re

    base = re.sub(r"[^A-Za-z0-9 _.-]+", "", str(row.title or "")).strip()[:NAME_MAX] or "repeated-task"
    sched = getattr(platform, "scheduler", None)
    if sched is None or sched.get(base) is None:
        return base
    for n in range(2, 100):
        tail = f"-{n}"
        name = base[: NAME_MAX - len(tail)] + tail
        if sched.get(name) is None:
            return name
    return f"{base[: NAME_MAX - 13]}-{new_id('s')[-12:]}"


def task_of(platform: Any, row: ScheduleOfferRecord) -> Any:
    """The schedule Accept would save, NOT saved: what Rehearse runs through
    the schedule's own door (``platform.rehearse_scheduled``)."""
    from .models import ScheduledTaskRecord

    return ScheduledTaskRecord(
        id=row.id, name=schedule_name(platform, row), cron=row.cadence, trigger_type="cron", kind="task",
        payload_json=json.dumps(payload_of(platform, row)), enabled=False,
        chat_thread_id=row.chat_thread_id if chat_exists(platform.engine, row.chat_thread_id) else "",
    )


def check(platform: Any, row: ScheduleOfferRecord, name: str, payload: dict[str, Any]) -> None:
    """The add-time rules every door that saves a schedule applies, and a
    Local only schedule's model must stay on this network. RAISES
    :class:`OfferRefused` in words."""
    from .checks import ScheduleRefused, check_payload

    provider = str(payload.get("provider") or "")
    if payload.get("local_only") is True:
        from ..providers import egress

        manager = getattr(platform, "providers", None)
        if egress.peer_gone(provider, manager):
            # Next leaps 42-a review round 6: a paired computer that stopped
            # sharing is not "off your network" and could share again; what
            # really happened is said, by its name. Still refused.
            from ..providers.failure_words import peer_gone_words

            raise OfferRefused(f"{peer_gone_words(egress.friendly_name(provider, manager))} Nothing was made.", 409)
        if not _model_stays_home(platform, provider, str(payload.get("model") or "")):
            raise OfferRefused(LOCAL_ONLY_OFF_NETWORK, 409)
    try:
        check_payload(platform, name, "task", payload)
    except ScheduleRefused as exc:
        raise OfferRefused(exc.detail, exc.status_code) from None


def _claim(engine: Any, offer_id: str, status: str) -> bool:
    """Answer the offer once: ``waiting`` -> ``status``. False when it was
    already answered (or is gone)."""
    from sqlalchemy import update

    with session_scope(engine) as db:
        res = db.exec(
            update(ScheduleOfferRecord)  # type: ignore[call-overload]
            .where(ScheduleOfferRecord.id == offer_id, ScheduleOfferRecord.status == WAITING)
            .values(status=status, decided_at=utcnow())
        )
        db.commit()
        return bool(getattr(res, "rowcount", 0))


def _waiting(engine: Any, offer_id: str) -> ScheduleOfferRecord:
    row = get(engine, offer_id)
    if row is None:
        raise OfferRefused("There is no such offer.", 404)
    if row.status != WAITING:
        raise OfferRefused(
            "This offer was already accepted." if row.status == ACCEPTED else "This offer was already declined.",
            409,
        )
    return row


def accept(platform: Any, offer_id: str) -> dict[str, Any]:
    """Accept: the schedule is made, switched on, from this offer. RAISES
    :class:`OfferRefused` (the offer stays waiting) when it cannot be."""
    engine = platform.engine
    row = _waiting(engine, offer_id)
    rh = rhythm_of(row)
    if rh is None or not row.cadence:
        raise OfferRefused("This offer's timing could not be read, so nothing was made.", 409)
    sched = getattr(platform, "scheduler", None)
    if sched is None:
        raise OfferRefused("Schedules are not running in this copy of Iron Jarvis.", 409)
    if row.kind == KIND_STEPS:
        return accept_steps(platform, row, rh)
    name = schedule_name(platform, row)
    payload = payload_of(platform, row)
    check(platform, row, name, payload)
    if not _claim(engine, row.id, ACCEPTED):
        raise OfferRefused("This offer was already answered.", 409)
    try:
        # It reports to the newest chat while that chat is there (idea 39).
        chat = row.chat_thread_id if chat_exists(engine, row.chat_thread_id) else ""
        rec = sched.add_task(name, row.cadence, kind="task", payload=payload, enabled=True,
                             chat_thread_id=chat)
    except Exception as exc:  # noqa: BLE001 — the offer waits again, and says why
        _reopen(engine, row.id)
        from ..core.failures import plain_failure

        raise OfferRefused(plain_failure("That schedule could not be saved.", exc), 400) from None
    with session_scope(engine) as db:
        got = db.get(ScheduleOfferRecord, row.id)
        if got is not None:
            got.schedule_name = rec.name
            db.add(got)
            db.commit()
    return {"ok": True, "schedule": rec.name, "note": accepted_note(rec.name, rh.words, "skills" in payload,
                                                                    row.skill_name)}


# --------------------------------------------------------------------------- #
# release 11: fixed steps
# --------------------------------------------------------------------------- #
NOT_REHEARSED_STEPS = "Rehearse it first, so you see what it does before it runs by itself."


def steps_of(row: Any) -> list[dict[str, Any]]:
    try:
        got = json.loads(getattr(row, "steps_json", "") or "[]")
    except (TypeError, ValueError):
        return []
    return [s for s in got if isinstance(s, dict)] if isinstance(got, list) else []


def inputs_of(row: Any) -> dict[str, Any]:
    try:
        got = json.loads(getattr(row, "inputs_json", "") or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def workflow_def(row: Any) -> Any:
    """The workflow Accept would save, NOT saved: what Rehearse runs through
    the workflow engine's own door."""
    from ..workflows.engine import load_workflow

    return load_workflow({"name": str(row.title or "repeated-task"), "steps": steps_of(row),
                          "folder": str(row.folder or "")})


#: Why Accept waits, in words that match what the rehearsal found.
REFUSED_STEP = ("Its rehearsal found a step that would be refused, so it cannot run by itself. "
                "Nothing was made.")
ASKS_STEP = ("Its rehearsal found a step that would ask you first, so it cannot run by itself. "
             "Nothing was made.")
#: Release 11 review: 06-b's rehearsal stops (never guesses) where a step
#: reads what an earlier one would have written. That is no ask and no
#: refusal: Accept is allowed, and the card says it before the yes.
STOPPED_AT_READ = ("Its rehearsal stopped where a step reads what an earlier step writes, so the steps from "
                   "there were not tried.")
_ASKS_WHERE = "would ask you"


def _rehearsal_view(platform: Any, row: Any) -> "dict[str, Any] | None":
    rid = str(getattr(row, "rehearsal_id", "") or "")
    if not rid or rid.startswith("claim:"):
        return None
    try:
        from ..tools.rehearsal_runs import report

        return report(platform, rid)
    except Exception:  # noqa: BLE001 - unreadable: not yet
        return None


def stopped_at_read(view: "dict[str, Any] | None") -> bool:
    """Did a finished rehearsal stop where a step reads what an earlier one
    would have written (06-b's ``workflow_held`` stop, never a question)?"""
    stop = view.get("stopped_at") if isinstance(view, dict) else None
    return bool(stop) and view.get("status") == "ready" and str(stop.get("where") or "") != _ASKS_WHERE


def rehearsal_problem(platform: Any, row: Any, view: "dict[str, Any] | None" = None) -> str:
    """Why Accept may not save these steps yet, or "": their newest
    rehearsal (06-b, of these very steps) must have finished, with nothing
    refused, nothing that would ask and no question it stopped at. A stop
    where a step reads what an earlier one writes is NOT a problem
    (:data:`STOPPED_AT_READ` is said instead). BLOCKING."""
    view = view if view is not None else _rehearsal_view(platform, row)
    if view is None:
        return NOT_REHEARSED_STEPS
    if view.get("status") == "running":
        return "Its rehearsal is still running. Accept is ready when it has finished."
    if view.get("refused"):
        return REFUSED_STEP  # (a refused step also ends the rehearsal failed)
    if view.get("status") != "ready":
        return "Its rehearsal did not finish, so it cannot run by itself yet. Rehearse it again."
    stop = view.get("stopped_at") if isinstance(view.get("stopped_at"), dict) else None
    if (stop and str(stop.get("where") or "") == _ASKS_WHERE) or any(
        str(w.get("would") or "run") != "run" for w in view.get("would") or []
    ):
        return ASKS_STEP
    return ""


def _workflow_name(platform: Any, row: Any) -> str:
    """A name no saved workflow has: the offer's title, then "-2", "-3", ..."""
    import re

    from ..workflows.store import WorkflowStore

    store = WorkflowStore(platform.engine)
    base = re.sub(r"[^A-Za-z0-9 _.-]+", "", str(row.title or "")).strip()[:NAME_MAX] or "repeated-task"
    if store.get(base) is None:
        return base
    for n in range(2, 100):
        tail = f"-{n}"
        name = base[: NAME_MAX - len(tail)] + tail
        if store.get(name) is None:
            return name
    return f"{base[: NAME_MAX - 13]}-{new_id('w')[-12:]}"


def accept_steps(platform: Any, row: ScheduleOfferRecord, rh: Any) -> dict[str, Any]:
    """Accept a fixed-steps offer (release 11): ONE press, after a clean
    rehearsal. The steps are saved as a workflow (the one save check, the
    leak rule again, its folder), and a schedule runs it on the rhythm with
    its inputs filled by code at each fire. RAISES :class:`OfferRefused`
    (the offer stays waiting, nothing kept) when it cannot be. BLOCKING."""
    import os

    from ..workflows.checks import step_problem
    from ..workflows.store import WorkflowStore
    from . import fixed_steps as F
    from .checks import ScheduleRefused, check_payload

    engine = platform.engine
    sched = platform.scheduler
    why = rehearsal_problem(platform, row)
    if why:
        raise OfferRefused(why, 409)
    steps = steps_of(row)
    inputs = inputs_of(row)
    if not steps or not row.folder or not os.path.isdir(row.folder):
        raise OfferRefused("The folder these steps work in is not there any more, so nothing was made.", 409)
    problem = (step_problem(steps, platform) or F.leak_problem(engine, steps, inputs) or F.asks_first(platform, steps)
               or F.check_inputs(inputs, steps))
    if problem:
        raise OfferRefused(f"These steps cannot be saved: {problem}. Nothing was made.", 409)
    wf_name = _workflow_name(platform, row)
    name = schedule_name(platform, row)
    payload: dict[str, Any] = {"workflow": wf_name}
    if inputs:
        payload["inputs"] = inputs
    try:
        check_payload(platform, name, "workflow", payload)
    except ScheduleRefused as exc:
        raise OfferRefused(exc.detail, exc.status_code) from None
    if not _claim(engine, row.id, ACCEPTED):
        raise OfferRefused("This offer was already answered.", 409)
    store = WorkflowStore(engine)
    saved = False
    try:
        store.save(wf_name, steps, description=STEPS_DESCRIPTION, folder=row.folder)
        saved = True
        chat = row.chat_thread_id if chat_exists(engine, row.chat_thread_id) else ""
        rec = sched.add_task(name, row.cadence, kind="workflow", payload=payload, enabled=True,
                             chat_thread_id=chat)
    except Exception as exc:  # noqa: BLE001 - the offer waits again, and says why
        if saved:
            try:
                store.remove(wf_name)
            except Exception:  # noqa: BLE001
                log.warning("schedule offers: the workflow %r could not be taken back", wf_name, exc_info=True)
        _reopen(engine, row.id)
        from ..core.failures import plain_failure

        raise OfferRefused(plain_failure("That schedule could not be saved.", exc), 400) from None
    with session_scope(engine) as db:
        got = db.get(ScheduleOfferRecord, row.id)
        if got is not None:
            got.schedule_name = rec.name
            got.workflow_name = wf_name
            db.add(got)
            db.commit()
    return {"ok": True, "schedule": rec.name, "workflow": wf_name,
            "note": steps_note(wf_name, rec.name, rh.words)}


#: What a workflow saved from a job done by hand says on the Workflows page.
#: Never "uses no model": that is worked out from its steps each time it is
#: shown (``fixed_steps.uses_no_model``), so it goes the moment an edit
#: makes it untrue (release 11 review).
STEPS_DESCRIPTION = "Saved from a job you did the same way each time."


def steps_note(workflow: str, schedule: str, when: str) -> str:
    """What the page says after Accept on a fixed-steps offer."""
    return (f"Saved the steps as the workflow “{workflow}”, and made the schedule “{schedule}”: it runs "
            f"by itself {when}, the same way each time, with no model. Workflows can change the steps "
            "or put an earlier version back, and Schedules can pause or remove it.")


def accepted_note(name: str, when: str, with_skill: bool, skill: str) -> str:
    """What the page says after Accept: the schedule as it was saved."""
    tail = f" It uses the skill “{skill}”." if with_skill and skill else ""
    return f"Made the schedule “{name}”: it runs by itself {when}.{tail} Schedules can pause or remove it."


def _reopen(engine: Any, offer_id: str) -> None:
    with session_scope(engine) as db:
        got = db.get(ScheduleOfferRecord, offer_id)
        if got is not None and got.status == ACCEPTED and not got.schedule_name:
            got.status, got.decided_at = WAITING, None
            db.add(got)
            db.commit()


def decline(engine: Any, offer_id: str) -> dict[str, Any]:
    """Decline: final for this task (no offer for it again). The offer keeps
    no words from now on, only their tokens to match a like request."""
    from sqlalchemy import update

    from ..templates import task_tokens

    row = _waiting(engine, offer_id)
    with session_scope(engine) as db:
        res = db.exec(
            update(ScheduleOfferRecord)  # type: ignore[call-overload]
            .where(ScheduleOfferRecord.id == offer_id, ScheduleOfferRecord.status == WAITING)
            .values(status=DECLINED, decided_at=utcnow(), words="",
                    match_tokens=" ".join(sorted(task_tokens(row.words))),
                    # Release 11: the steps hold file names; none is kept.
                    steps_json="", inputs_json="")
        )
        db.commit()
    if not getattr(res, "rowcount", 0):
        raise OfferRefused("This offer was already answered.", 409)
    return {"ok": True, "note": DECLINED_NOTE}


DECLINED_NOTE = "Iron Jarvis won't offer to run this by itself again."


def chat_exists(engine: Any, thread_id: str) -> bool:
    from ..core.models import ChatThreadRecord as T

    tid = str(thread_id or "").strip()
    if not tid:
        return False
    with session_scope(engine) as db:
        return db.exec(select(T.id).where(T.id == tid)).first() is not None


def offer_view(platform: Any, row: ScheduleOfferRecord) -> dict[str, Any]:
    """What Improvements shows of one offer (``inbox/collect.offer_item``),
    every line read from the record now. BLOCKING."""
    rh = rhythm_of(row)
    units = [u for u in evidence(row).get("units") or [] if isinstance(u, dict)]
    return {
        "id": row.id, "title": row.title, "words": row.words, "skill_name": row.skill_name,
        "skill_kept": _skill_kept(platform, row.skill_name),
        "draft_waiting": _draft_waiting(platform.engine, row.proposal_id),
        "when": rh.words if rh is not None else "",
        "why": (f"The {len(units)} times you asked for this in chat were each {rh.on_days_words}."
                if rh is not None and units else ""),
        "evidence": evidence(row), "newest_day": newest_day(row), "account": row.account,
        "reports_to_chat": chat_exists(platform.engine, row.chat_thread_id),
        "rehearsal_id": "" if row.rehearsal_id.startswith("claim:") else row.rehearsal_id, "created_at": row.created_at, "local_only": row.local_only,
        # Release 11: fixed steps.
        "kind": row.kind or KIND_TASK,
        **(_steps_view(platform, row, rh) if row.kind == KIND_STEPS else {}),
    }


def _steps_view(platform: Any, row: ScheduleOfferRecord, rh: Any) -> dict[str, Any]:
    """Release 11: what Improvements shows of a fixed-steps offer, read from
    the record now. BLOCKING."""
    from . import fixed_steps as F

    steps = steps_of(row)
    inputs = inputs_of(row)
    view = _rehearsal_view(platform, row)
    return {
        "often": rh.often_words if rh is not None else "",
        "offline": bool(row.offline),
        "question": F.input_words(inputs),
        "steps": F.step_lines(steps, inputs),
        "rehearsal_problem": rehearsal_problem(platform, row, view),
        "rehearsal_note": STOPPED_AT_READ if stopped_at_read(view) else "",
        "no_model": F.uses_no_model(steps, [inputs]),
    }


def _draft_waiting(engine: Any, proposal_id: str) -> bool:
    """Is the skill draft this offer sits beside still waiting for an answer?"""
    from ..skills.learning_models import SkillProposalRecord as P

    if not proposal_id:
        return False
    with session_scope(engine) as db:
        got = db.get(P, proposal_id)
        return got is not None and got.status == "pending"


def claim_rehearsal(engine: Any, offer_id: str, seen: str) -> str:
    """One press of Rehearse at a time: ``rehearsal_id`` goes from ``seen``
    to a claim, only when no other press changed it first. The claim, or ""
    when another press won."""
    from sqlalchemy import update

    claim = f"claim:{int(CLOCK())}:{new_id('c')}"
    with session_scope(engine) as db:
        res = db.exec(
            update(ScheduleOfferRecord)  # type: ignore[call-overload]
            .where(ScheduleOfferRecord.id == offer_id, ScheduleOfferRecord.rehearsal_id == seen)
            .values(rehearsal_id=claim)
        )
        db.commit()
    return claim if getattr(res, "rowcount", 0) else ""


def claim_is_live(rehearsal_id: str) -> bool:
    """Is ``rehearsal_id`` a Rehearse claim younger than
    :data:`CLAIM_STALE_S`? A claim with no readable time is stale."""
    rid = str(rehearsal_id or "")
    if not rid.startswith("claim:"):
        return False
    try:
        at = float(rid.split(":", 2)[1])
    except (IndexError, ValueError):
        return False
    return CLOCK() - at < CLAIM_STALE_S


def clear_claims(engine: Any) -> int:
    """At start-up: every Rehearse claim is a press the stopped daemon never
    finished, so each is cleared. How many. BLOCKING."""
    from sqlalchemy import update

    with session_scope(engine) as db:
        res = db.exec(
            update(ScheduleOfferRecord)  # type: ignore[call-overload]
            .where(ScheduleOfferRecord.rehearsal_id.like("claim:%"))  # type: ignore[attr-defined]
            .values(rehearsal_id="")
        )
        db.commit()
    return int(getattr(res, "rowcount", 0) or 0)


def set_rehearsal(engine: Any, offer_id: str, rehearsal_id: str) -> None:
    with session_scope(engine) as db:
        got = db.get(ScheduleOfferRecord, offer_id)
        if got is not None:
            got.rehearsal_id = str(rehearsal_id or "")
            db.add(got)
            db.commit()


__all__ = [
    "ACCEPTED", "DECLINED", "DECLINED_NOTE", "KIND_STEPS", "KIND_TASK", "NOT_REHEARSED_STEPS", "OFFERS_MAX",
    "ASKS_STEP", "REFUSED_STEP", "STEPS_DESCRIPTION", "STOPPED_AT_READ", "accept_steps", "stopped_at_read", "inputs_of", "rehearsal_problem", "steps_note", "steps_of",
    "workflow_def", "OfferRefused", "ScheduleOfferRecord",
    "WAITING", "accept", "accepted_note", "check", "decline", "drop_thread", "evidence", "get",
    "CLAIM_STALE_S", "LOCAL_ONLY_OFF_NETWORK", "claim_is_live", "claim_rehearsal", "clear_claims", "make_offers", "newest_day", "offer_for", "payload_of",
    "rhythm_of", "runs_home", "schedule_name", "set_rehearsal",
    "task_of",
]
