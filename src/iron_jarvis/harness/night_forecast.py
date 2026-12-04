"""A night task's look ahead: which account will run out (next leaps 46-b).

Before the night pass (``daemon/routes/night._night_pass``) starts a queued
task, :func:`decide` asks ``providers.forecast.look_ahead`` about the account
the task's session would start on (the account the user picked for it, else
its vendor's Default — ``routes/build._with_initial_account``'s rule):

* nothing known, or it fits: it starts as before (``start``);
* it would run that account out and another account of the same group and
  vendor has room — only when the user did NOT pick the account for this task
  (``task.account`` empty; D-46.1): it starts there, and the Tonight row and
  the session's first reply line say so (``move``);
* it would run out and nothing in the group has room (or the user picked the
  account): it is HELD, the Tonight row saying why, until the user presses
  Start anyway or Wait for the reset (``hold``). A held task is skipped by the
  pass; the tasks after it go on. A held task with no answer is looked at
  again on every pass: it starts once it fits (the window reset, or another
  account of the group has room), and its row's words are rewritten only
  when the account or the window changed. Start anyway starts it on the next
  pass; Wait for the reset starts it by itself once the reset time has passed.

Local only tasks and tasks tried on several models are never looked at (a
Local only session runs on no subscription account; the attempts each run on
their own model). Time through ``now``. BLOCKING (SQLite, the cached
snapshot): the night pass calls it off the loop. Never raises (``start``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from . import night as N

log = logging.getLogger(__name__)

START = "start"
MOVE = "move"
HOLD = "hold"
SKIP = "skip"


@dataclass
class Decision:
    """What the night pass does with one queued task."""

    kind: str = START
    #: The account it starts on when it is not the task's own ("" = as before).
    account: str = ""
    #: The forecast to keep on the task (``N.set_forecast``); None = leave it.
    keep: "dict[str, Any] | None" = None
    #: The session's first reply line (``providers.forecast.Look.line``).
    line: "dict[str, Any] | None" = None
    extras: dict[str, Any] = field(default_factory=dict)


def _parse(value: Any) -> "datetime | None":
    if not value:
        return None
    try:
        when = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo is not None else when.replace(tzinfo=timezone.utc)


def planned_account(platform: Any, task: dict[str, Any]) -> "tuple[str, bool]":
    """``(account id, the user picked it)`` the task's session would start on:
    its own account, else the Default of the vendor its model runs on ("" when
    it runs on no account: a local model, an API key, the account manager
    off). Cached reads only."""
    picked = str(task.get("account") or "").strip()
    if picked:
        return picked, True
    from ..daemon.routes.night import _night_pair
    from . import build_accounts as BA

    provider, _model = _night_pair(platform, task)
    vendor = BA.vendor_of(platform, provider)
    row = BA.default_for(getattr(platform, "iron_proxy", None), vendor) if vendor else None
    return (str(row.get("id") or ""), False) if row else ("", False)


def decide(platform: Any, task: dict[str, Any], now: "datetime | None" = None) -> Decision:
    """The night pass's answer for one queued ``task`` (see the module
    docstring). Never raises."""
    try:
        from ..providers import forecast as F

        when = now or datetime.now(timezone.utc)
        if task.get("local_only") is True or task.get("try_on"):
            return Decision()
        kept = task.get("forecast") if isinstance(task.get("forecast"), dict) else {}
        held = kept.get("held") is True
        resets = _parse(kept.get("resets_at")) if held else None
        reset_passed = resets is not None and resets <= when
        if held and kept.get("choice") == N.CHOICE_ANYWAY:
            # The user's press: it starts on its own account, as it is.
            return Decision(keep={})
        if held and kept.get("choice") == N.CHOICE_WAIT:
            # The user's press: it starts by itself once the reset has passed.
            return Decision(keep={}) if reset_passed or resets is None else Decision(kind=SKIP)
        account, picked = planned_account(platform, task)
        if not account:
            return Decision(keep={} if kept else None)
        need = F.need(getattr(platform, "engine", None), F.KIND_NIGHT, str(task.get("folder") or ""))
        look = F.look_ahead(platform, need, account, may_move=not picked, local_only=False, now=when)
        if look is None:
            # Fits now (or nothing is known): any old hold is over.
            return Decision(keep={} if kept else None)
        if held and not look.moved and not reset_passed and kept.get("account") == look.account_id:
            # Still short, and still waiting for the user's answer: the words
            # already on the row stand (written once, not every pass).
            return Decision(kind=SKIP)
        if look.moved:
            to = look.move_to or {}
            return Decision(
                kind=MOVE, account=str(to.get("id") or ""), line=look.line(),
                keep={"words": look.sentence, "moved": True, "account": look.account_id,
                      "account_name": look.account_name, "to": str(to.get("id") or ""),
                      "to_name": str(to.get("name") or "")},
            )
        line = look.line()
        return Decision(
            kind=HOLD, line=line,
            keep={"words": look.sentence, "held": True, "account": look.account_id,
                  "account_name": look.account_name, "resets_at": str(line.get("resetsAt") or "")},
        )
    except Exception:  # noqa: BLE001 — a look ahead never stops the night
        log.debug("night look ahead failed", exc_info=True)
        return Decision()


__all__ = ["Decision", "HOLD", "MOVE", "SKIP", "START", "decide", "planned_account"]
