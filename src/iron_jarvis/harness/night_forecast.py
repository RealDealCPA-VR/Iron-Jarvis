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
from datetime import datetime
from typing import Any

from ..providers.forecast import HOLD, MOVE, SKIP, START, Decision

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


def decide(platform: Any, task: dict[str, Any], now: "datetime | None" = None) -> Decision:
    """The night pass's answer for one queued ``task`` (see the module
    docstring). Never raises (``start``)."""
    try:
        from ..providers import forecast as F

        when = now or F.now_local()
        if task.get("local_only") is True or task.get("try_on"):
            return Decision()
        kept = task.get("forecast") if isinstance(task.get("forecast"), dict) else {}

        def look() -> "tuple[str, Any]":
            account, picked = planned_account(platform, task)
            if not account:
                # Runs on no account (a local model, an API key): nothing to
                # run out. Its vendor known but no account read yet: not known.
                return (F.UNKNOWN if _runs_on_an_account(platform, task) else F.FITS), None
            need = F.need(getattr(platform, "engine", None), F.KIND_NIGHT, str(task.get("folder") or ""))
            return F.assess(platform, need, account, may_move=not picked, local_only=False, now=when)

        return F.decide_queued(kept, look, when)
    except Exception:  # noqa: BLE001 — a look ahead never stops the night
        log.debug("night look ahead failed", exc_info=True)
        return Decision()


__all__ = ["Decision", "HOLD", "MOVE", "SKIP", "START", "decide", "planned_account"]
