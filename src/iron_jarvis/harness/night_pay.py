"""ONE PAY-PER-USE ROOM FOR THE TURNS IRON JARVIS RUNS BY ITSELF (26-d review;
the rule before it: v1.398.0's ``routes/night.pay_room``).

A turn Iron Jarvis starts by itself while nobody watches — a night task's, or
a review comment answered overnight (``night.BY_COMMENTS``) — on a model
billed per use may spend only what is left of the user's monthly pay-per-use
limit (``Config.team_paid_cap_usd``). Before this, each such turn's dollar cap
was the WHOLE of what was left and no turn's spend was counted toward the
month, so every one of twenty overnight answers could spend it again.

* ONE ROOM: :func:`begin` lists the turn BEFORE the month is read, then gives
  it what is left — the limit, less the month's recorded pay-per-use spend
  (``model_team.paid_spend_this_month``), less what the OTHER listed turns
  have spent so far (and what those that ended since it was listed spent).
* SHARED WHILE IT RUNS: its cap (:class:`SharedPayCap`) is met once its own
  spend plus the other listed turns' reaches what was left when it began, so
  turns going at once never together spend more than the room.
* KEPT WHEN IT ENDS: :func:`note` keeps each turn's metered spend as its
  billed calls come (``routes/build._pay_watched``: a subscription's
  list-price equivalent never counts); :func:`end` writes it where the
  month's figure reads it (``harness/attempt_spend``, one row a turn) BEFORE
  the turn leaves the list — the turn's task ends only after, so the next
  turn of a run is given what is left after it.

* A NIGHT TASK TRIED ON SEVERAL MODELS (26-d review round 3): its attempts
  billed per use are ONE entry, listed under the attempts turn's own id
  (``routes/build_attempts`` through ``pay_room(..., turn_id=)``); their
  metered spend together is noted as each call comes
  (``attempts.run_attempts``), their shared cap (``attempts.SharedCap``) is met
  by the same rule as a turn's (:func:`met_together`), and the entry ends
  after their spend is written (``attempts._keep_spend``), so answers, night
  turns and attempts going at once all see each other's spend live.

Every read and write of the list is under :data:`_LOCK` (in memory only: a
restart lists nothing; what an ended turn spent is in the database).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable

from .reply_cap import PAY_LEFT, ReplyCap

log = logging.getLogger(__name__)

#: Less than this left is no room (the night's own rule: ``pay_room`` < $0.01).
MIN_ROOM = 0.01

_LOCK = threading.Lock()
#: The list's count of ended turns (an ended turn's place in :data:`_ENDED`).
_COUNT = [0]
#: ``{turn id: metered dollars so far}`` of the listed turns going now.
_LIVE: dict[str, float] = {}
#: ``{turn id: the count when it was listed}``.
_SINCE: dict[str, int] = {}
#: ``{turn id: (limit, the month's spend read when it began, its room)}``.
_SHARE: dict[str, tuple[float, float, float]] = {}
#: ``[(count, dollars)]`` of turns that ended while a turn listed before
#: them still runs (that turn read the month before their spend was written).
_ENDED: list[tuple[int, float]] = []


def _others(turn_id: str) -> float:
    """What the OTHER listed turns spent so far, and the turns that ended
    since ``turn_id`` was listed. Under :data:`_LOCK`."""
    total = sum(v for k, v in _LIVE.items() if k != turn_id)
    since = _SINCE.get(turn_id)
    if since is not None:
        total += sum(v for c, v in _ENDED if c > since)
    return total


def _prune() -> None:
    """Under :data:`_LOCK`: an ended turn's dollars are kept only while a
    turn listed before it ended still runs."""
    if not _SINCE:
        _ENDED.clear()
        return
    oldest = min(_SINCE.values())
    _ENDED[:] = [(c, v) for c, v in _ENDED if c > oldest]


def going() -> float:
    """What the listed turns going now have spent so far (``pay_room``'s other
    readers subtract it). Never raises."""
    with _LOCK:
        return sum(_LIVE.values())


def begin(turn_id: str, limit: float, read_spent: Callable[[], float]) -> float:
    """List ``turn_id`` and give it its room: ``limit`` less the month's
    recorded spend (``read_spent``, read AFTER the turn is listed, so a turn
    that ends meanwhile is counted twice, never missed) less :func:`_others`.
    Under :data:`MIN_ROOM` the turn is not listed (it does not run). BLOCKING
    (``read_spent`` reads the database); never raises."""
    tid = str(turn_id or "")
    if not tid:
        return 0.0
    with _LOCK:
        _LIVE[tid] = 0.0
        _SINCE[tid] = _COUNT[0]
    try:
        cap = max(0.0, float(limit or 0.0))
        spent = max(0.0, float(read_spent() or 0.0))
    except Exception:  # noqa: BLE001 — unsure: no room
        log.debug("reading the month's pay-per-use spend failed", exc_info=True)
        forget(tid)
        return 0.0
    with _LOCK:
        room = max(0.0, cap - spent - _others(tid))
        if room >= MIN_ROOM:
            _SHARE[tid] = (cap, spent, room)
            return room
    forget(tid)
    return room


def listed(turn_id: str) -> bool:
    with _LOCK:
        return str(turn_id or "") in _SHARE


def note(turn_id: str, dollars: float) -> None:
    """The turn has spent ``dollars`` (metered) so far. Never raises."""
    try:
        value = max(0.0, float(dollars or 0.0))
    except (TypeError, ValueError):
        return
    with _LOCK:
        tid = str(turn_id or "")
        if tid in _LIVE:
            _LIVE[tid] = max(_LIVE[tid], value)


def met_together(turn_id: str, total: float) -> bool:
    """ONE rule for every listed entry's cap (:class:`SharedPayCap` and a
    night task's attempts, ``attempts.SharedCap``): the entry has spent
    ``total`` so far (noted), and is what was left when it began used up by it
    and the OTHER listed entries together? False when it is not listed. Never
    raises."""
    try:
        mine = max(0.0, float(total or 0.0))
    except (TypeError, ValueError):
        mine = 0.0
    with _LOCK:
        tid = str(turn_id or "")
        share = _SHARE.get(tid)
        if share is None:
            return False
        if tid in _LIVE:
            _LIVE[tid] = max(_LIVE[tid], mine)
        cap, spent, _room = share
        used = spent + _others(tid) + _LIVE.get(tid, mine)
    return used >= cap


def end(turn_id: str, keep: "Callable[[float], Any] | None" = None) -> float:
    """The turn ended: what it spent is written by ``keep`` (the month's
    record) BEFORE it leaves the list. Returns the dollars. BLOCKING; never
    raises."""
    tid = str(turn_id or "")
    with _LOCK:
        if tid not in _LIVE:
            return 0.0
        spent = _LIVE[tid]
    if spent > 0 and keep is not None:
        try:
            keep(spent)
        except Exception:  # noqa: BLE001 — the list still lets it go
            log.warning("keeping what an unattended turn spent failed", exc_info=True)
    with _LOCK:
        spent = max(spent, _LIVE.pop(tid, 0.0))
        _SINCE.pop(tid, None)
        _SHARE.pop(tid, None)
        _COUNT[0] += 1
        if spent > 0:
            _ENDED.append((_COUNT[0], spent))
        _prune()
    return spent


def forget(turn_id: str) -> None:
    """The turn never started (or was refused): off the list, nothing kept.
    Never raises."""
    with _LOCK:
        tid = str(turn_id or "")
        _LIVE.pop(tid, None)
        _SINCE.pop(tid, None)
        _SHARE.pop(tid, None)
        _prune()


def clear() -> None:
    """Tests only: an empty list."""
    with _LOCK:
        _LIVE.clear()
        _SINCE.clear()
        _SHARE.clear()
        _ENDED.clear()


@dataclass
class SharedPayCap(ReplyCap):
    """A listed turn's cap (``ReplyCap``'s own limits first): met once ITS
    spend (``spent_usd`` + the reply's cost so far) and the other listed
    turns' reach what was left of the limit when it began (``of:
    pay_left``, its room the limit said)."""

    turn_id: str = ""

    def met(self, cost_so_far: float) -> "dict[str, Any] | None":
        got = super().met(cost_so_far)
        if got is not None:
            return got
        try:
            mine = max(0.0, float(self.spent_usd or 0.0)) + max(0.0, float(cost_so_far or 0.0))
        except (TypeError, ValueError):
            mine = 0.0
        with _LOCK:
            share = _SHARE.get(self.turn_id)
        if share is None:
            return None
        if met_together(self.turn_id, mine):
            return {"kind": "cost", "limit": float(share[2]), "of": PAY_LEFT}
        return None


def shared(cap: "ReplyCap | None", turn_id: str) -> "ReplyCap | None":
    """``cap`` as a listed turn's :class:`SharedPayCap` (unchanged when the
    turn is not listed or has no cap). Pure apart from the list's read."""
    if cap is None or not listed(turn_id):
        return cap
    return SharedPayCap(minutes=cap.minutes, usd=cap.usd, started_at=cap.started_at, spent_usd=cap.spent_usd,
                        of=cap.of, turn_id=str(turn_id))


__all__ = ["MIN_ROOM", "SharedPayCap", "begin", "clear", "end", "forget", "going", "listed", "met_together", "note",
           "shared"]
