"""The night review from chat (17-b, build-out plan R3.22, idea 17).

``night_review_run``: "run the night review now". The review of the night
that last opened (``improve/night_review.review_pass`` with ``asked``: by
day, last night's; during the night window, tonight's) runs NOW when it has
not run yet (the PC slept through the window, the review is off, or the PC
was busy all night), outside the night window and whatever the setting
says, through the same suggestion makers and the same budget
(``improve/budget.may_spend``: a plan, this PC or the owner's network, never
pay per use, never an account at 70% of a window, the night's cap of
requests). It waits while OTHER work runs (the reply or run that asks is not
counted) and under Emergency stop. It never reviews a day that has not
ended: today's work is tonight's review's.

* A card EVERY time it would run (:meth:`NightReviewRunTool.spend_check`:
  ask, once only, attended only, its cost in words), so the POST lane (no
  card) and an unattended door refuse it in words, and "Don't ask" does not
  skip it. When that night's review already ran (or was skipped) nothing
  would run or spend, so there is no card: the answer lists what it found.
  A call that was cleared without a card never runs a pass (a new night
  that began between the check and the call is refused in words).
* Kept away from a low-trust run (``core/trust.LOW_TRUST_DENY``), and so
  from a task another computer sent (its run is low trust, and the tool is
  not on ``REMOTE_RUN_KEEP``).
* The answer says what it made and why, from the night's own record (a
  suggestion's reason can hold an agent's or a skill's name and a task's
  words: fenced as outside text). A night it finishes is marked told: the
  owner read the answer where they asked, so no bell row, no chat line and no
  phone message follow. One it STOPPED carries on when it is asked again
  (outside the window the loop neither ends nor rings it; inside it the loop
  carries it on by itself).

"What did you find last night?" is ``suggestion_list`` with
``from_last_night`` (``inbox/tools``).
"""

from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
from typing import Any

from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

RUN = "night_review_run"
#: Where every suggestion is answered.
HREF = "/improvements"

NO_WINDOW = "Iron Jarvis can only run the night review while its window is running."
ALREADY = "Last night's review already ran"
SKIPPED_ALREADY = "Last night's review was skipped"
NOT_RUN = "The night review did not run now"
#: A call cleared without a card (that night had run) found a NEW night to
#: run when it came: it runs nothing without the card.
NEW_NIGHT = "A new night began while you asked, so the night review did not run. Ask again to run it."
#: How many cleared-without-a-card calls are remembered (one per message).
_FREE_KEEP = 32


def _d(platform: Any) -> Any:
    w = getattr(platform, "config_writer", None)
    return getattr(w, "d", None)


def card_words(platform: Any) -> str:
    """The card's sentence: what it does and what it may spend."""
    from .budget import cap_of

    cap = cap_of(getattr(platform, "config", None))
    return (
        f"Run the night review now: up to {cap} request{'' if cap == 1 else 's'} on your plan, this PC or "
        "your network (never pay per use). Its suggestions wait on Improvements."
    )


def _night_now(platform: Any) -> tuple[str, str, str]:
    """``(night, state, skipped_why)`` of the night an asked pass would run
    now (:func:`night_review.night_of`, the night that last opened). BLOCKING;
    raises when the record cannot be read."""
    from ..core.db import session_scope
    from . import night_review as NR
    from .models import NightReviewRecord

    night = NR.night_of(platform.config, NR.now_local())
    with session_scope(platform.engine) as db:
        row = db.get(NightReviewRecord, night)
        if row is None:
            return night, "", ""
        return night, str(row.state), str(row.skipped_why or "")


def _ran(state: str) -> bool:
    from .models import DONE, SKIPPED

    return state in (DONE, SKIPPED)


def _made_of(engine: Any, night: str) -> list[dict[str, Any]]:
    """The night's suggestions, with why each was made. BLOCKING."""
    from ..core.db import session_scope
    from .models import NightReviewRecord

    with session_scope(engine) as db:
        row = db.get(NightReviewRecord, night)
        text = row.made_json if row is not None else "[]"
    try:
        got = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return [g for g in got if isinstance(g, dict)] if isinstance(got, list) else []


def _whys(made: list[dict[str, Any]]) -> list[str]:
    return [f"- {str(m.get('why') or '').strip()}" for m in made if str(m.get("why") or "").strip()]


def _again_words(platform: Any) -> str:
    """What happens to a night an asked pass stopped, said truly: inside the
    window, with the review on, the loop carries it on by itself; otherwise
    asking again carries it on, until the next night begins (the loop then
    ends it with what it ran)."""
    from ..harness import night as N
    from . import night_review as NR

    config = platform.config
    start = N.window_of(config)[0]
    again = f"Ask again when nothing else is running, before the next night begins at {start}, and it carries on."
    try:
        if NR.enabled(config) and N.window_open(config, NR.now_local()):
            return f"It carries on by itself tonight once nothing else is running. {again}"
    except Exception:  # noqa: BLE001 — the plain words hold either way
        pass
    return again


class NightReviewRunTool(Tool):
    name = RUN
    description = (
        "Run the night review now, when last night's review has not run (the PC slept through the night, "
        "it was busy, or the review is off). The night review normally runs by itself at night while the "
        "PC is idle: Iron Jarvis looks at what went wrong during the day before (agents that ran out of "
        "steps, tools that kept failing, skill drafts waiting) and leaves suggestions on the Improvements "
        "page for the user to accept or decline. Run now, it reviews that same day, only while nothing "
        "else is working, under the night review's own limit of model requests on the user's plan, this "
        "PC or their network (never pay per use); the user approves on a card every time it runs. It "
        "never reviews today's work early: that is tonight's review. When last night's review already ran "
        "it runs nothing, asks nothing, and says what that review found. To list what a review found, use "
        "suggestion_list with from_last_night true."
    )
    input_schema = {"type": "object", "properties": {}}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    # A suggestion's reason can hold a task's own words (a skill draft's).
    returns_untrusted_content = True

    def __init__(self, platform: Any) -> None:
        self.platform = platform
        #: ``ToolContext.own_id`` (one per message) -> the night a call was
        #: cleared WITHOUT a card for (it had already run).
        self._free: "OrderedDict[str, str]" = OrderedDict()

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """A card EVERY time it would run (it spends plan usage): Allow once
        only, never lifted by "Don't ask", and refused in words where nobody
        can be asked (an unattended door, the POST lane). When the night it
        would run already ran (or was skipped), nothing would run or spend:
        no card, and the call only says what that review found. A record
        that cannot be read asks (the card)."""
        card = SpendCheck(ask=True, once_only=True, attended_only=True, reason="night_review",
                          words=card_words(self.platform), cost_note="plan usage, up to the night's limit")
        try:
            night, state, _why = await asyncio.to_thread(_night_now, self.platform)
        except Exception:  # noqa: BLE001 — cannot tell: ask
            return card
        if not _ran(state):
            return card
        own = str(getattr(ctx, "own_id", "") or "")
        if own:
            self._free[own] = night
            self._free.move_to_end(own)
            while len(self._free) > _FREE_KEEP:
                self._free.popitem(last=False)
        return SpendCheck(ask=False, words=f"{ALREADY}: list what it found", cost_note="nothing (it already ran)")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import night_review as NR

        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NO_WINDOW)
        own = str(getattr(ctx, "own_id", "") or "")
        cleared_free = self._free.pop(own, None) if own else None
        try:
            night, state, why = await asyncio.to_thread(_night_now, self.platform)
        except Exception:  # noqa: BLE001 — the record could not be read
            return ToolResult(ok=False, error=NR_UNREADABLE, data={"door": HREF})
        if _ran(state):
            return await self._already(night, state, why)
        if cleared_free is not None:
            # Cleared without a card for a night that had run; a NEW night
            # began since. Never a pass (and a spend) without its card.
            return ToolResult(ok=False, error=NEW_NIGHT, data={"door": HREF})
        sid = str(getattr(ctx, "session_id", "") or "")
        # A chat reply runs as "chat" (or a coding session's "build:<id>"),
        # never a Session row; an agent run asks from its own session.
        reply = sid in ("", "chat") or sid.startswith("build:")
        asked = NR.Asked(session_id="" if reply else sid, reply=reply)
        try:
            out = await NR.review_pass(d, asked=asked)
        except Exception:  # noqa: BLE001 — the record could not be read
            return ToolResult(ok=False, error=f"{NR_UNREADABLE}", data={"door": HREF})
        out = out or {}
        night = str(out.get("night") or night)
        if out.get("skipped") == NR.SKIP_DONE:
            # It ran in the meantime (the loop finished it).
            _n, state, why = await asyncio.to_thread(_night_now, self.platform)
            return await self._already(night, state, why)
        if out.get("skipped"):
            return ToolResult(ok=False, error=f"{NOT_RUN}: {out['skipped']}.", data={"door": HREF})
        made = await asyncio.to_thread(_made_of, self.platform.engine, night) if night else []
        requests = int(out.get("requests") or 0)
        if out.get("stopped"):
            lines = [f"The night review ({night}) started and stopped before it finished: {out['stopped']}. "
                     f"So far: {_count(len(made))}, {requests} model request{'' if requests == 1 else 's'}. "
                     f"{_again_words(self.platform)}"]
        else:
            lines = [f"The night review ({night}) ran now: {_count(len(made))}, "
                     f"{requests} model request{'' if requests == 1 else 's'}."]
        lines += _whys(made)
        if made:
            lines.append("They wait on the Improvements page for you to accept or decline.")
        return ToolResult(ok=True, output="\n".join(lines),
                          data={"night": night, "made": len(made), "requests": requests, "ran": True,
                                "stopped": str(out.get("stopped") or ""), "door": HREF})

    async def _already(self, night: str, state: str, why: str) -> ToolResult:
        """That night's review already ran (or was skipped): what it found,
        and nothing run."""
        from . import night_review as NR
        from .models import SKIPPED

        made = await asyncio.to_thread(_made_of, self.platform.engine, night) if night else []
        if state == SKIPPED and why:
            head = f"{SKIPPED_ALREADY} ({night}): {why}."
        else:
            head = f"{ALREADY} ({night}): {_count(len(made))}." if night else f"{ALREADY}."
        lines = [head, *_whys(made)]
        if made:
            lines.append("Those still waiting are on the Improvements page.")
        try:
            from ..harness import night as N

            config = self.platform.config
            if NR.enabled(config) and not N.window_open(config, NR.now_local()):
                lines.append("Today's work is reviewed tonight.")
        except Exception:  # noqa: BLE001 — a line that only adds
            pass
        return ToolResult(ok=True, output="\n".join(lines),
                          data={"night": night, "made": len(made), "ran": False, "door": HREF})


NR_UNREADABLE = "The night review's record could not be read just now, so it did not run."


def _count(n: int) -> str:
    return f"{n} suggestion{'' if n == 1 else 's'}" if n else "no suggestions"


def night_review_tools(platform: Any) -> list[Tool]:
    return [NightReviewRunTool(platform)]


__all__ = ["NightReviewRunTool", "RUN", "card_words", "night_review_tools"]
