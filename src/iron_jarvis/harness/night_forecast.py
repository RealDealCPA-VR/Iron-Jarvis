"""A night task's look ahead: which account will run out (next leaps 46-b).

Before the night pass (``daemon/routes/night._night_pass``) starts a queued
task, :func:`decide` asks ``providers.forecast`` about the account the task's
session would start on (the account the user picked for it, else its vendor's
Default — ``routes/build._with_initial_account``'s rule), through the one rule
for queued work (``providers.forecast.decide_queued``):

* nothing known, or it fits: it starts as before (``start``);
* it would run that account out and another account of the same group and
  vendor has room — only when the user did NOT pick the account for this task
  (``task.account`` empty; D-46.1): it starts there, and the Tonight row and
  the session's first reply line say so (``move``);
* it would run out and nothing in the group has room (or the user picked the
  account): it is HELD, the Tonight row saying why, until the user presses
  Start anyway or Wait for the reset (``hold``). A held task is skipped by the
  pass; the tasks after it go on. A held task with no answer is looked at
  again on every pass: it starts once a read shows it fits (or its reset time
  has passed); while nothing is known (the account manager not read yet after
  a restart, no read time) it waits on. Its row's words are rewritten only
  when its account changed or its reset time passed and a new read finds it
  short again. Start anyway starts it on the next
  pass; Wait for the reset (offered only when the reset time is known) starts
  it by itself once that time has passed.

Local only tasks and tasks tried on several models are never looked at (a
Local only session runs on no subscription account; the attempts each run on
their own model). Time through ``now``. BLOCKING (SQLite, the cached
snapshot): the night pass calls it off the loop. Never raises (``start``).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ..providers.forecast import HOLD, LOCAL, MOVE, SKIP, START, Decision

log = logging.getLogger(__name__)


def planned_account(platform: Any, task: dict[str, Any]) -> "tuple[str, bool]":
    """``(account id, the user picked it)`` the task's session would start on:
    its own account, else the Default of the vendor its model runs on ("" when
    it runs on no account: a local model, an API key, the account manager
    off or not read yet). Cached reads only."""
    picked = str(task.get("account") or "").strip()
    if picked:
        return picked, True
    from ..daemon.routes.night import _night_pair
    from . import build_accounts as BA

    provider, _model = _night_pair(platform, task)
    vendor = BA.vendor_of(platform, provider)
    row = BA.default_for(getattr(platform, "iron_proxy", None), vendor) if vendor else None
    return (str(row.get("id") or ""), False) if row else ("", False)


def _runs_on_an_account(platform: Any, task: dict[str, Any]) -> bool:
    """Does the task's model run on a subscription account at all (its
    vendor is known), whatever the account manager knows right now?"""
    try:
        from ..daemon.routes.night import _night_pair
        from . import build_accounts as BA

        provider, _model = _night_pair(platform, task)
        return bool(BA.vendor_of(platform, provider))
    except Exception:  # noqa: BLE001 — unsure: as if it did (a hold waits on)
        return True


def decide(platform: Any, task: dict[str, Any], now: "datetime | None" = None,
           plan: "NightPlan | None" = None) -> Decision:
    """The night pass's answer for one queued ``task`` (see the module
    docstring). Next leaps 46-c: with tonight's ``plan`` (:func:`plan_tonight`)
    the look ahead is the plan's place for it (what the tasks before it hold
    counted; a task marked "any model" may start on a local model: ``local``).
    Never raises (``start``)."""
    try:
        from ..providers import forecast as F

        when = now or F.now_local()
        if task.get("local_only") is True or task.get("try_on"):
            return Decision()
        kept = task.get("forecast") if isinstance(task.get("forecast"), dict) else {}
        if kept.get(UNREAD_MARK) and kept.get("choice") != F.CHOICE_ANYWAY:
            # H-38 part C: a wait for an account that could not be read is
            # read AGAIN on every pass (``line_check``), never left waiting
            # on a look ahead that knows nothing (a folder with no earlier
            # night task never learns its size).
            kept = {}

        def look() -> "tuple[str, Any]":
            if plan is not None:
                found = planned_look(platform, plan, task)
                if found is not None:
                    return found
            account, picked = planned_account(platform, task)
            if not account:
                # Runs on no account (a local model, an API key): nothing to
                # run out. Its vendor known but no account read yet: not known.
                return (F.UNKNOWN if _runs_on_an_account(platform, task) else F.FITS), None
            need = F.need(getattr(platform, "engine", None), F.KIND_NIGHT, str(task.get("folder") or ""))
            # H-36: the night's own check counts the 95% line.
            return F.assess(platform, need, account, may_move=not picked, local_only=False, now=when, line=True)

        return F.decide_queued(kept, look, when)
    except Exception:  # noqa: BLE001 — a look ahead never stops the night
        log.debug("night look ahead failed", exc_info=True)
        return Decision()

# --------------------------------------------------------------------------- #
# Next leaps 46-c (R5.39): tonight's plan across the accounts and local models
# --------------------------------------------------------------------------- #

#: GET /build/night is read every few seconds while Tonight is open: the
#: sizes of earlier tasks per folder (the costliest read) are kept this long
#: for it. The night pass always reads them fresh.
NEED_CACHE_S = 60.0
_NEED_CACHE_MAX = 256
_NEED_CACHE: "dict[str, tuple[float, Any]]" = {}
_NEED_LOCK = threading.Lock()
#: The most rows a running task's tokens so far are read from.
SPENT_ROWS_MAX = 1000


@dataclass
class NightPlan:
    """Tonight's plan (``harness/night.plan_night``) with what its sentences
    are made from: each placement by task id, the one-line ``words``, and
    the reads behind them (``now``: the clock they were made at)."""

    placements: "dict[str, Any]"
    words: str
    now: datetime
    needs: "dict[str, Any]" = field(default_factory=dict)
    names: "dict[str, str]" = field(default_factory=dict)
    rows: "dict[str, dict[str, Any]]" = field(default_factory=dict)
    rooms: "dict[str, list[Any]]" = field(default_factory=dict)
    groups: "dict[str, str]" = field(default_factory=dict)
    #: H-36: each account's highest percent used (measured), None when not known.
    peaks: "dict[str, float | None]" = field(default_factory=dict)

    @property
    def known(self) -> bool:
        return bool(self.words)


def _need_of(engine: Any, folder: str, cache: "dict[str, Any]", *, shared: bool) -> Any:
    """A folder's night need (``providers.forecast.need``), once per plan;
    with ``shared`` (the list's read) kept :data:`NEED_CACHE_S` across reads."""
    import time

    from ..providers import forecast as F
    from . import sessions as S

    key = S.folder_key(folder)
    if key in cache:
        return cache[key]
    if shared:
        with _NEED_LOCK:
            hit = _NEED_CACHE.get(key)
        if hit is not None and time.monotonic() - hit[0] < NEED_CACHE_S:
            cache[key] = hit[1]
            return hit[1]
    found = F.need(engine, F.KIND_NIGHT, folder) if key else None
    cache[key] = found
    if shared and key:
        with _NEED_LOCK:
            while len(_NEED_CACHE) >= _NEED_CACHE_MAX:
                _NEED_CACHE.pop(next(iter(_NEED_CACHE)))
            _NEED_CACHE[key] = (time.monotonic(), found)
    return found


def _spent(engine: Any, task: "dict[str, Any]") -> int:
    """The tokens a RUNNING task's session used since it started (bounded
    read); 0 when not known."""
    try:
        from sqlmodel import select

        from ..core.db import session_scope
        from ..core.models import AgentRun
        from ..providers import forecast as F

        tid = str(task.get("thread_id") or "")
        began = F._parse(task.get("started_at"))
        if not tid or began is None:
            return 0
        q = (select(AgentRun.input_tokens, AgentRun.output_tokens, AgentRun.provider, AgentRun.created_at)
             .where(AgentRun.thread_id.in_(F._thread_variants([tid])))  # type: ignore[union-attr]
             .limit(SPENT_ROWS_MAX))
        total = 0
        with session_scope(engine) as db:
            for tin, tout, provider, created in db.exec(q):
                if str(provider or "").strip().lower() == "mock":
                    continue
                at = F._aware(created)
                if at is None or at < began - timedelta(seconds=1):
                    continue
                total += max(0, int(tin or 0)) + max(0, int(tout or 0))
        return total
    except Exception:  # noqa: BLE001 — not known: it holds all of its need
        log.debug("a running night task's tokens could not be read", exc_info=True)
        return 0


def _local_places(platform: Any) -> list[Any]:
    """The user's own local models a task marked "any model" may start on
    (D-46.2), best first: the top of the local ladder the user set, else
    the largest model whose size is known. Never a model a paired computer
    shares (``fleet.registry.may_pick_by_itself``: Iron Jarvis never picks
    one by itself, 42-a), never one whose calls leave this network. Each
    named "the local model <id> on this PC" (or "on your network").
    BLOCKING (the manager's cached availability); never raises ([])."""
    try:
        from ..fleet.registry import may_pick_by_itself
        from ..providers import egress
        from ..providers.local import local_ladder
        from . import night as N

        manager = getattr(platform, "providers", None)
        config = getattr(platform, "config", None)
        if manager is None:
            return []
        ladder = local_ladder(manager, config)
        if getattr(config, "routing_local_ladder", None):
            ordered = list(reversed(ladder))
        else:
            ordered = sorted(ladder, key=lambda e: (e.get("size_b") is None, -(e.get("size_b") or 0.0)))
        out: list[Any] = []
        for entry in ordered:
            provider = str(entry.get("provider") or "")
            model = str(entry.get("model") or "")
            if not provider or not may_pick_by_itself(provider):
                continue
            place = egress.model_place(provider, manager, config, model)
            if place == egress.PLACE_THIS_PC:
                where = "on this PC"
            elif place == egress.PLACE_NETWORK:
                where = "on your network"
            else:
                continue  # its calls leave this network: never placed there
            label = model or egress.friendly_name(provider, manager)
            out.append(N.PlanModel(provider=provider, model=model, name=f"the local model {label} {where}"))
        return out
    except Exception:  # noqa: BLE001 — no local model is the safe answer
        log.debug("tonight's plan could not read the local models", exc_info=True)
        return []


def still_local(platform: Any, provider: str, model: str) -> bool:
    """Right before a task the plan put on a local model starts: is that
    model still one Iron Jarvis may pick by itself, answering, and on this
    network? BLOCKING (cached reads); never raises (False)."""
    try:
        from ..fleet.registry import may_pick_by_itself
        from ..providers import egress

        manager = getattr(platform, "providers", None)
        if not provider or manager is None or not may_pick_by_itself(provider):
            return False
        if not manager.available(provider):
            return False
        return egress.stays_on_this_network(provider, manager, getattr(platform, "config", None), model)
    except Exception:  # noqa: BLE001 — unsure: it starts as it is set
        return False


def _forced(kept: "dict[str, Any]", now: datetime) -> bool:
    """Start anyway pressed, or Wait for the reset pressed and the reset
    passed (``providers.forecast.decide_queued``'s first two answers)."""
    from ..providers import forecast as F

    if kept.get("held") is not True:
        return False
    choice = str(kept.get("choice") or "")
    if choice == F.CHOICE_ANYWAY:
        return True
    resets = F._parse(kept.get("resets_at"))
    return choice == F.CHOICE_WAIT and resets is not None and resets <= now


def plan_tonight(platform: Any, queued: "list[dict[str, Any]]", running: "list[dict[str, Any]] | tuple" = (),
                 now: "datetime | None" = None, *, shared: bool = False) -> "NightPlan | None":
    """Tonight's plan for ``queued`` (in their order), with ``running``
    holding what is left of their need: each task's own account (the one
    it would start on, :func:`planned_account`), its group's other usable
    accounts (same vendor, not the same Claude sign-in) and, when a task
    is marked "any model", the user's own local models — read from the
    cached account snapshot, the learned rates and the earlier tasks'
    sizes (``shared``: the list's read, sizes kept a minute). BLOCKING;
    never raises (None)."""
    try:
        from ..providers import forecast as F
        from . import build_accounts as BA
        from . import night as N

        when = now or F.now_local()
        engine = getattr(platform, "engine", None)
        svc = F._svc(platform)
        snap = BA.snapshot(svc)
        groups = getattr(getattr(platform, "config", None), "account_groups", None)
        needs_by_folder: dict[str, Any] = {}
        accounts: dict[str, Any] = {}
        rows: dict[str, dict[str, Any]] = {}
        rooms_of: dict[str, list[Any]] = {}
        peaks: dict[str, "float | None"] = {}

        def account(aid: str) -> bool:
            if aid in accounts:
                return True
            if snap is None or not aid:
                return False
            row = BA.find(svc, aid)
            if row is None:
                return False
            rows[aid] = row
            rooms = F.rooms(snap[1].get(aid), when)
            rooms_of[aid] = rooms
            windows = []
            for r in rooms:
                if not r.kind:
                    continue
                learned = F.rate(engine, aid, r.kind)
                windows.append(N.PlanWindow(kind=r.kind, left=r.left,
                                            rate=learned.rate if learned is not None else None, resets=r.resets))
            # H-36: its highest percent used, measured (a window the plan has
            # no room figure for counts too): at the 95% line it takes nothing.
            peaks[aid] = BA.peak_percent(snap[1].get(aid), when)
            accounts[aid] = N.PlanAccount(id=aid, name=str(row.get("name") or aid), windows=tuple(windows),
                                          peak=peaks[aid])
            return True

        def group_for(home: str) -> "tuple[str, tuple[str, ...]]":
            found = BA.group_of(groups, home)
            own = rows.get(home)
            if found is None or snap is None or own is None:
                return "", ()
            name, ids = found
            out: list[str] = []
            for pid in ids:
                if pid == home or pid in out:
                    continue
                row = BA.find(svc, pid)
                if row is None or row.get("vendor") != own.get("vendor"):
                    continue
                if not BA.usable_now(row, snap[1].get(pid), when):
                    continue
                if BA.shares_login(snap, home, pid):
                    continue  # one Claude sign-in: one account's room
                if account(pid):
                    out.append(pid)
            return name, tuple(out)

        def kept_of(t: "dict[str, Any]") -> "dict[str, Any]":
            return t.get("forecast") if isinstance(t.get("forecast"), dict) else {}

        tasks: list[Any] = []
        needs: dict[str, Any] = {}
        group_names: dict[str, str] = {}
        for t in running:
            if t.get("local_only") is True or t.get("try_on"):
                continue
            kept = kept_of(t)
            if kept.get("moved") is True:
                home = str(kept.get("to") or "")  # "" — started on a local model: it holds no account
            else:
                home, _picked = planned_account(platform, t)
            if not home or not account(home):
                continue
            need_ = _need_of(engine, str(t.get("folder") or ""), needs_by_folder, shared=shared)
            if need_ is None:
                continue
            left = max(0, int(need_.tokens) - _spent(engine, t))
            tasks.append(N.PlanTask(id=str(t["id"]), tokens=float(left), home=home, running=True))
        for t in queued:
            tid = str(t["id"])
            if t.get("local_only") is True or t.get("try_on"):
                tasks.append(N.PlanTask(id=tid, as_set=True))
                continue
            home, picked = planned_account(platform, t)
            if not home:
                tasks.append(N.PlanTask(id=tid, as_set=True))
                continue
            account(home)
            need_ = _need_of(engine, str(t.get("folder") or ""), needs_by_folder, shared=shared)
            needs[tid] = need_
            gname, group = ("", ()) if picked else group_for(home)
            group_names[tid] = gname
            # D-46.2: only a task marked "any model", never one given a
            # model, an account, the team or the council.
            any_model = (t.get("any_model") is True and not picked and not t.get("provider")
                         and not t.get("model") and not t.get("team"))
            tasks.append(N.PlanTask(
                id=tid, tokens=float(need_.tokens) if need_ is not None else None, home=home, picked=picked,
                group=group, any_model=any_model, forced=_forced(kept_of(t), when),
            ))
        models = _local_places(platform) if any(pt.any_model for pt in tasks) else []
        placements = N.plan_night(tasks, list(accounts.values()), models)
        names = {aid: a.name for aid, a in accounts.items()}
        return NightPlan(
            placements={p.task_id: p for p in placements}, words=N.plan_words(placements, names, when),
            now=when, needs=needs, names=names, rows=rows, rooms=rooms_of, groups=group_names, peaks=peaks,
        )
    except Exception:  # noqa: BLE001 — no plan: each task is looked at alone (46-b)
        log.debug("tonight's plan could not be made", exc_info=True)
        return None


def planned_look(platform: Any, plan: NightPlan, task: "dict[str, Any]") -> "tuple[str, Any] | None":
    """``providers.forecast.assess``'s ``(status, Look)`` for one task, from
    tonight's plan: FITS on its own account; UNKNOWN when its numbers were
    not known; SHORT with a :class:`Look` that moves it (another account of
    its group), puts it on a local model, or holds it for its account's
    reset — its sentence saying what tonight's earlier tasks hold. None when
    the plan has no place for it. Never raises (None)."""
    try:
        from ..providers import forecast as F
        from . import night as N

        p = plan.placements.get(str(task.get("id") or ""))
        if p is None:
            return None
        if p.place == N.PLACE_AS_SET:
            return (F.UNKNOWN if _runs_on_an_account(platform, task) else F.FITS), None
        if p.place == N.PLACE_ACCOUNT and not p.moved:
            return (F.FITS if p.known else F.UNKNOWN), None
        need_ = plan.needs.get(p.task_id)
        room = next((r for r in plan.rooms.get(p.home, []) if r.kind == p.window), None)
        name = plan.names.get(p.home) or p.home
        if not p.line and (need_ is None or room is None or not p.known):
            return F.UNKNOWN, None
        if p.line and room is None:
            # H-36: at the 95% line by a window the plan has no room figure
            # for (its peak, measured): it says only that, never a made-up
            # need or read time. Only a wait (a move needs a known need).
            peak = plan.peaks.get(p.home)
            if p.place != N.PLACE_WAIT or peak is None:
                return F.UNKNOWN, None
            return F.SHORT, F.Look(
                account_id=p.home, account_name=name, move_to=None, need=None, need_points=0.0,
                left=max(0.0, 100.0 - float(peak)), window="", read_at=None, resets=None,
                sentence=f"{name} is {int(peak)}% used, and {F.LINE_WORDS}.",
            )
        said_need = need_ if p.known else None
        move_to: "dict[str, Any] | None" = None
        local_to: "dict[str, Any] | None" = None
        if p.place == N.PLACE_ACCOUNT:
            move_to = dict(plan.rows.get(p.account) or {"id": p.account, "name": p.account})
            sentence = F.planned_sentence(said_need, room, p.need_points, name, plan.now, before=p.before,
                                          move_to_name=str(move_to.get("name") or p.account), line=p.line)
        elif p.place == N.PLACE_LOCAL and p.model is not None:
            local_to = {"provider": p.model.provider, "model": p.model.model, "name": p.model.name}
            sentence = F.planned_sentence(said_need, room, p.need_points, name, plan.now, before=p.before,
                                          local_name=p.model.name, line=p.line)
        else:
            sentence = F.planned_sentence(said_need, room, p.need_points, name, plan.now, before=p.before,
                                          line=p.line)
        return F.SHORT, F.Look(
            account_id=p.home, account_name=name, move_to=move_to, need=said_need, need_points=p.need_points,
            left=room.left, window=F._window_adjective(room), read_at=room.read_at, resets=room.resets,
            sentence=sentence, group=plan.groups.get(p.task_id, "") if move_to is not None else "",
            local_to=local_to,
        )
    except Exception:  # noqa: BLE001 — not known is the safe answer
        log.debug("a planned look ahead failed", exc_info=True)
        return None


#: H-38 part C: a night start whose account could not be read waits, said
#: in one plain sentence ({who}: "Account A's", or "this account's" when even
#: its name could not be read).
UNREAD_WORDS = "Iron Jarvis could not read {who} use, so it waited."
#: What happens next: every pass checks again, and a Claude Code or Codex
#: account is read again (``usage_read.read_usage``) when its last read is
#: older than ``usage_read.IN_USE_EVERY_S`` (H-38 review).
UNREAD_AGAIN = "It reads again on a later pass."
#: H-38 review 2: the read answered, but the account manager's list could
#: not be read after it, so the new number was not seen.
LIST_AFTER_READ = "Its use was read, but the account list could not be read after it."
#: The mark on such a wait's kept record (``decide`` reads it again; kept
#: through ``forecast.KEPT_KEYS`` as the string "account").
UNREAD_MARK = "unread"


def _pressed(task: "dict[str, Any]") -> bool:
    """H-38 part C: a start the user pressed (the phone's Start, or Start
    anyway on its held row): never held for a reading. Pure."""
    from ..providers import forecast as F

    kept = task.get("forecast") if isinstance(task.get("forecast"), dict) else {}
    return bool(task.get("start_now")) or (kept.get("held") is True and kept.get("choice") == F.CHOICE_ANYWAY)


def _ever_read(state: Any) -> bool:
    """H-38 part C: the account's reading holds a number at all (a window
    whose reset has passed included: that window began again). Pure."""
    from collections.abc import Mapping

    if not isinstance(state, Mapping):
        return False
    for w in state.get("windows") or []:
        used = w.get("usedPercent") if isinstance(w, Mapping) else None
        if isinstance(used, (int, float)) and not isinstance(used, bool):
            return True
    return False


def _task_vendor(platform: Any, task: "dict[str, Any]") -> str:
    """The vendor whose CLI the task's model runs on (``claude`` / ``codex``
    / ``grok``), "" for none or unsure. Cached reads; never raises."""
    try:
        from ..daemon.routes.night import _night_pair
        from . import build_accounts as BA

        provider, _model = _night_pair(platform, task)
        return BA.vendor_of(platform, provider)
    except Exception:  # noqa: BLE001 — unsure: "" (it then waits like any other)
        return ""


def _use_is_reported(platform: Any, task: "dict[str, Any]", row: Any) -> bool:
    """H-38 review: can this account's use be read at all? Only Claude Code's
    and Codex's (``usage_read.SUPPORTED``: Iron-Proxy learns windows from
    Claude's headers and Codex's answer, and only their CLIs answer a usage
    question). A Grok account never has a reading, so there is nothing to
    wait for: it starts as before. The account's row names its vendor; with
    no row, the task's model does; unsure reads True (it waits). Never
    raises."""
    from ..iron_proxy import usage_read as UR

    vendor = str((row or {}).get("vendor") or "") or _task_vendor(platform, task)
    return not vendor or vendor in UR.SUPPORTED


def _read_now(svc: Any, account: str) -> "dict[str, Any]":
    """THE seam for one usage read (``usage_read.read_usage``: the account's
    own CLI asked through ``core.procs``, bounded by ``READ_TIMEOUT_S``, no
    model call). TESTS replace it: no test starts a real coding tool."""
    from ..iron_proxy import usage_read as UR

    return UR.read_usage(svc, account)


def _read_again(svc: Any, row: Any, account: str) -> "str | None":
    """H-38 review: an account with no usage figure is READ before a night
    task waits on it (Iron-Proxy drops a window once its reset has passed,
    and nothing else reads an idle account). None: a read answered (now, or
    within ``usage_read.IN_USE_EVERY_S``: never a second child sooner); else
    the sentence that says why there is no reading (the read's own words,
    or why none can be made: a sign-in that ended, the account turned off,
    an account manager that cannot keep the number). BLOCKING (at most one
    bounded read); never raises."""
    from ..iron_proxy import usage_read as UR
    from . import build_accounts as BA

    try:
        if not UR.can_refresh(row, svc):
            status = (row or {}).get("status") if isinstance(row, dict) else None
            if row is None:
                return UR.UNKNOWN_ACCOUNT
            if status == BA.NEEDS_SIGN_IN:
                return UR.SIGN_IN_WORDS
            if status == BA.OFF:
                return UR.OFF_WORDS
            return UR.PROXY_UPDATE
        last = UR.last_read(account)
        age = UR._age_s(account)
        if last is None or age is None or age >= UR.IN_USE_EVERY_S:
            try:
                last = _read_now(svc, account)
            except UR.Refused as exc:
                return exc.words
        if last.get("ok"):
            return None
        return str(last.get("words") or "") or "The usage could not be read."
    except Exception:  # noqa: BLE001 — unsure: no reading (it waits)
        log.debug("reading an account's usage before a night start failed", exc_info=True)
        return "The usage could not be read."


def _unread(decision: Decision, account: str, name: str, when: datetime, why: str = "") -> Decision:
    """H-38 part C: the wait for an account whose use could not be read.
    A MOVE the plan made is SKIPped for this pass (the next pass plans it
    again); else a HOLD whose kept record has no reset time, no ``choice``
    and :data:`UNREAD_MARK` (its row: "Waits for your Start anyway, or for a
    new read that shows room."). ``why``: the read's own sentence. Pure."""
    from ..providers import forecast as F

    who = f"{name}'s" if name else "this account's"
    words = " ".join(x for x in (UNREAD_WORDS.format(who=who), why, UNREAD_AGAIN) if x)
    line: dict[str, Any] = {"from": account, "fromName": name, "words": words, UNREAD_MARK: True}
    if decision.kind == MOVE:
        return Decision(kind=SKIP, line=line)
    keep = {"account": account, "account_name": name, "words": words, "held": True,
            "held_at": F._iso(when), UNREAD_MARK: "account"}
    return Decision(kind=HOLD, line=line, keep=keep)


def line_check(platform: Any, task: "dict[str, Any]", decision: Decision,
               now: "datetime | None" = None) -> "Decision | None":
    """H-36: right before the night pass starts ``task`` on an account (its
    own, or the one ``decision`` moves it to), the account is read AGAIN
    from the cached snapshot (never a network call: it catches a reading
    that arrived since the plan read it, and a start the plan did not place
    — Start anyway, a reset that passed, a window with no learned rate;
    tasks started earlier in the same pass have not changed the cache
    yet). None: it starts as decided —
    nothing to refuse (below the line, a local model, Local only, the
    council, no account, nothing read). Else a new :class:`Decision`: at or
    over the 95% line (``night.LINE_PERCENT``, measured) it does not start
    there; when the user did not pick the account it ``MOVE``s to another
    account of its group that is usable now (below the line, signed in, not
    the same Claude sign-in) and whose known room keeps it at 95% at most
    with the task; else it is ``HOLD``-ing for the reset — the user's Start
    anyway is spent (the press overrides the estimate, never the line) — or,
    when it was the plan's move that is refused, ``SKIP``-ped for this pass
    (the next pass plans it from this read). ``line["words"]`` says which
    and why. Measured only: the plan already counted
    the estimate.

    H-38 part C: it FAILS CLOSED for a night start: when the account
    manager is on but its cached list cannot be read, or a Claude Code or
    Codex account has no number in any window (a cached window whose reset
    has passed began again, so it starts), the account is READ now
    (:func:`_read_again`, one bounded read, never two within
    ``usage_read.IN_USE_EVERY_S``) and the task waits (:func:`_unread`) only
    when no read answers; a fault here waits too. Never for a start the
    user pressed (:func:`_pressed`), a Grok account (its use is never
    reported: :func:`_use_is_reported`), a local model, Local only, the
    council, or with the account manager off (Iron Jarvis then reads no
    account's use: the coding tool's own sign-in and its own limit decide).
    Exactly 95.0% used is AT the line. BLOCKING (cached reads, and at most
    one bounded usage read); never raises."""
    from ..providers import forecast as F

    if decision.kind not in (START, MOVE) or task.get("local_only") is True or task.get("try_on"):
        return None
    pressed = _pressed(task)
    when = now or F.now_local()
    account, name = "", ""
    try:
        from . import build_accounts as BA
        from . import night as N

        home, picked = planned_account(platform, task)
        account = str(decision.account or "") if decision.kind == MOVE else home
        svc = F._svc(platform)
        manager_on = bool(svc is not None and getattr(svc, "enabled", False))
        snap = BA.snapshot(svc)
        if not account:
            # On no account: a local model or an API key (nothing to read),
            # the manager off (nothing is read), or its list not read yet.
            if pressed or not manager_on or snap is not None or not _runs_on_an_account(platform, task):
                return None
            if not _use_is_reported(platform, task, None):
                return None  # Grok: no reading exists to wait for
            return _unread(decision, "", "", when)
        if snap is None:
            # The manager off: nothing is read (an account the user picked
            # included), so nothing waits for a reading.
            if pressed or not manager_on or not _use_is_reported(platform, task, None):
                return None
            return _unread(decision, account, "", when)
        row = BA.find(svc, account)
        name = str((row or {}).get("name") or "")
        state = snap[1].get(account)
        peak = BA.peak_percent(state, when)
        if peak is None:
            # A window in the cache whose reset has passed: its use started
            # again (the reset IS the room), so it starts. No number at all
            # (Iron-Proxy drops a window once its reset has passed, or never
            # heard one): Grok never has one, so it starts; a Claude Code or
            # Codex account is READ now, and waits only when no read answers.
            if pressed or _ever_read(state) or not _use_is_reported(platform, task, row):
                return None
            why = _read_again(svc, row, account)
            if why is not None:
                return _unread(decision, account, name, when, why)
            # H-38 review 2: the list AFTER the read. A read that answered
            # refreshes it (``usage_read.read_usage``); when that refresh
            # failed the list is empty, and the list from before the read
            # (no number) is never taken for "no window running": it waits.
            fresh = BA.snapshot(svc)
            if fresh is None:
                return _unread(decision, account, name, when, LIST_AFTER_READ)
            snap = fresh
            peak = BA.peak_percent(snap[1].get(account), when)
            if peak is None:
                return None  # it answered, and no window is running
        if peak < N.LINE_PERCENT:
            return None
        name = name or account
        rooms = F.rooms(snap[1].get(account), when)
        tight = min(rooms, key=lambda r: r.left) if rooms else None
        if tight is not None:
            said = f"{F._left_words(name, tight.left, tight.read_at, when)}, and {F.LINE_WORDS}"
        else:
            said = f"{name} is {int(peak)}% used, and {F.LINE_WORDS}"
        move_to: "dict[str, Any] | None" = None
        group = ""
        if not picked and not str(task.get("account") or ""):
            move_to, group = _line_move(platform, snap, svc, task, home, account, when)
        base = {"account": account, "account_name": name}
        if tight is not None and tight.read_at is not None:
            base["read_at"] = F._iso(tight.read_at)
        line: dict[str, Any] = {"from": account, "fromName": name}
        if move_to is not None:
            words = f"{said}. Starting on {move_to.get('name') or move_to.get('id')}."
            line.update({"words": words, "to": str(move_to.get("id") or ""),
                         "toName": str(move_to.get("name") or ""), "group": group})
            keep = {**base, "words": words, "moved": True, "to": str(move_to.get("id") or ""),
                    "to_name": str(move_to.get("name") or "")}
            return Decision(kind=MOVE, account=str(move_to.get("id") or ""), line=line, move_to=dict(move_to),
                            keep=keep)
        when_words = F.clock_words(tight.resets if tight is not None else None, when)
        words = f"{said}." + (f" It resets at {when_words}." if when_words else "")
        if decision.kind == MOVE:
            # The account the plan moved it to is at the line now and no
            # other can take it: it waits this pass (nothing kept: its own
            # account's hold is the next pass's plan, made from this read).
            return Decision(kind=SKIP, line={**line, "words": words})
        keep = {**base, "words": words, "held": True, "held_at": F._iso(when)}
        if tight is not None and tight.resets is not None:
            keep["resets_at"] = F._iso(tight.resets)
            line["resetsAt"] = keep["resets_at"]
        line["words"] = words
        return Decision(kind=HOLD, line=line, keep=keep)
    except Exception:  # noqa: BLE001 — unsure: a night start waits (H-38 part C)
        log.warning("the night's line check failed", exc_info=True)
        return None if pressed else _unread(decision, account, name, when)


def _line_move(platform: Any, snap: Any, svc: Any, task: "dict[str, Any]", home: str, refused: str,
               when: datetime) -> "tuple[dict[str, Any] | None, str]":
    """H-36: the account of ``home``'s group that a task refused at the line
    starts on instead: same vendor, usable now (``build_accounts.usable_now``:
    signed in, not parked, below the line), not the same Claude sign-in as
    ``home``, and whose KNOWN room keeps it at 95% used at most with the task
    (nothing known moves nothing); the most room first, then the vendor's
    order. ``(row, group name)`` or ``(None, "")``. BLOCKING."""
    from ..providers import forecast as F
    from . import build_accounts as BA

    groups = getattr(getattr(platform, "config", None), "account_groups", None)
    found = BA.group_of(groups, home)
    own = BA.find(svc, home)
    if found is None or own is None:
        return None, ""
    need_ = F.need(getattr(platform, "engine", None), F.KIND_NIGHT, str(task.get("folder") or ""))
    if need_ is None:
        return None, ""
    group_name, ids = found
    order = {r["id"]: i for i, r in enumerate(BA.vendor_rows(snap, own["vendor"], include_off=True))}
    best: "tuple[float, int, dict[str, Any]] | None" = None
    for pid in ids:
        if pid in (home, refused) or pid not in order:
            continue
        row = BA.find(svc, pid)
        if row is None or row.get("vendor") != own.get("vendor"):
            continue
        state = snap[1].get(pid)
        if not BA.usable_now(row, state, when) or BA.shares_login(snap, home, pid):
            continue
        theirs = F._fit(getattr(platform, "engine", None), pid, state, need_, when, line=True)
        if theirs is None or not theirs.fits:
            continue
        key = (-theirs.room.left, order[pid], row)
        if best is None or key[:2] < best[:2]:
            best = key
    return (best[2], group_name) if best is not None else (None, "")


def plan_view(platform: Any, plan: "NightPlan | None", queued: "list[dict[str, Any]]") -> "dict[str, Any] | None":
    """``GET /build/night``'s ``plan``: the one line, and for each queued
    task the plan moves, puts on a local model or holds for its reset (and
    whose row says nothing of its own yet) its place and sentence. None when
    nothing about tonight is known. Never raises (None)."""
    try:
        from ..providers import forecast as F
        from . import night as N

        if plan is None or not plan.words:
            return None
        tasks: dict[str, Any] = {}
        for t in queued:
            p = plan.placements.get(str(t.get("id") or ""))
            if p is None or p.place in (N.PLACE_AS_SET,) or (p.place == N.PLACE_ACCOUNT and not p.moved):
                continue
            kept = t.get("forecast") if isinstance(t.get("forecast"), dict) else {}
            if kept.get("words"):
                continue  # its row already says why (held, or a press)
            found = planned_look(platform, plan, t)
            if found is None or found[0] != F.SHORT or found[1] is None:
                continue
            look = found[1]
            where = (str((look.move_to or {}).get("name") or "") if look.move_to is not None
                     else str((look.local_to or {}).get("name") or "") if look.local_to is not None
                     else look.account_name)
            # 46-c review: a Tonight row says its read as the clock time it
            # was made ("measured at 12:57 PM"), as a held or moved row on the
            # same list does (forecast.shown), never as an age.
            words = F.shown({"words": look.sentence, "read_at": look.read_at.isoformat() if look.read_at else ""},
                            now=plan.now).get("words") or look.sentence
            tasks[p.task_id] = {"place": p.place, "where": where, "words": str(words)}
        return {"words": plan.words, "tasks": tasks}
    except Exception:  # noqa: BLE001 — the list stands without it
        log.debug("tonight's plan could not be shown", exc_info=True)
        return None


__all__ = ["Decision", "HOLD", "LOCAL", "MOVE", "NightPlan", "SKIP", "START", "decide", "line_check", "plan_tonight",
           "plan_view", "planned_account", "planned_look", "still_local"]
