"""The night review from chat (17-b, build-out plan R3.22, idea 17).

``night_review_run``: "run the night review now". The night's review
(``improve/night_review.review_pass`` with ``asked``) runs NOW, outside the
night window and whatever the setting says, through the same suggestion
makers and the same budget (``improve/budget.may_spend``: a plan, this PC or
the owner's network, never pay per use, never an account at 70% of a
window, the night's cap of requests). It waits while OTHER work runs (the
reply or run that asks is not counted) and under Emergency stop.

* A card EVERY time (:meth:`NightReviewRunTool.spend_check`: ask, once
  only, attended only, its cost in words), so the POST lane (no card) and an
  unattended door refuse it in words, and "Don't ask" does not skip it.
* Kept away from a low-trust run (``core/trust.LOW_TRUST_DENY``), and so
  from a task another computer sent (its run is low trust, and the tool is
  not on ``REMOTE_RUN_KEEP``).
* The answer says what it made and why, from the night's own record (a
  suggestion's reason can hold an agent's or a skill's name and a task's
  words: fenced as outside text). A night it finishes is marked told: the
  owner read the answer where they asked, so no bell row, no chat line and no
  phone message follow.

"What did you find last night?" is ``suggestion_list`` with
``from_last_night`` (``inbox/tools``).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ..tools.base import Reversibility, RiskClass, SpendCheck, Tool, ToolContext, ToolResult

RUN = "night_review_run"
#: Where every suggestion is answered.
HREF = "/improvements"

NO_WINDOW = "Iron Jarvis can only run the night review while its window is running."
ALREADY = "Last night's review already ran"
NOT_RUN = "The night review did not run now"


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


class NightReviewRunTool(Tool):
    name = RUN
    description = (
        "Run the night review NOW. It normally runs by itself at night: Iron Jarvis looks at what went "
        "wrong during the day (agents that ran out of steps, tools that kept failing, skill drafts waiting) "
        "and leaves suggestions on the Improvements page for the user to accept or decline. Run now, it "
        "reviews the day before the last night window, only while nothing else is working, under the night "
        "review's own limit of model requests on the user's plan, this PC or their network (never pay per "
        "use). The user approves on a card every time. When last night's review already ran it says so and "
        "runs nothing. To list what a review found, use suggestion_list with from_last_night true."
    )
    input_schema = {"type": "object", "properties": {}}
    reversibility = Reversibility.IRREVERSIBLE
    risk_class = RiskClass.PAGE_ACTION
    # A suggestion's reason can hold a task's own words (a skill draft's).
    returns_untrusted_content = True

    def __init__(self, platform: Any) -> None:
        self.platform = platform

    async def spend_check(self, args: dict[str, Any], ctx: ToolContext) -> "SpendCheck | None":
        """A card EVERY time (it spends plan usage): Allow once only, never
        lifted by "Don't ask", and refused in words where nobody can be
        asked (an unattended door, the POST lane)."""
        return SpendCheck(ask=True, once_only=True, attended_only=True, reason="night_review",
                          words=card_words(self.platform), cost_note="plan usage, up to the night's limit")

    async def execute(self, args: dict[str, Any], ctx: ToolContext) -> ToolResult:
        from . import night_review as NR

        d = _d(self.platform)
        if d is None:
            return ToolResult(ok=False, error=NO_WINDOW)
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
        night = str(out.get("night") or "")
        if out.get("skipped") == NR.SKIP_DONE:
            made = await asyncio.to_thread(_made_of, self.platform.engine, night) if night else []
            head = f"{ALREADY} ({night}): {_count(len(made))}." if night else f"{ALREADY}."
            lines = [head, *_whys(made)]
            if made:
                lines.append("Those still waiting are on the Improvements page.")
            return ToolResult(ok=True, output="\n".join(lines),
                              data={"night": night, "made": len(made), "ran": False, "door": HREF})
        if out.get("skipped"):
            return ToolResult(ok=False, error=f"{NOT_RUN}: {out['skipped']}.", data={"door": HREF})
        made = await asyncio.to_thread(_made_of, self.platform.engine, night) if night else []
        requests = int(out.get("requests") or 0)
        if out.get("stopped"):
            # Never "the rest runs later": a night whose window has closed is
            # ended by the next look with what it ran (17-a's cut-off rule).
            lines = [f"The night review ({night}) started and stopped before it finished: {out['stopped']}. "
                     f"So far: {_count(len(made))}, {requests} model request{'' if requests == 1 else 's'}. "
                     "Ask again when nothing else is running."]
        else:
            lines = [f"The night review ({night}) ran now: {_count(len(made))}, "
                     f"{requests} model request{'' if requests == 1 else 's'}."]
        lines += _whys(made)
        if made:
            lines.append("They wait on the Improvements page for you to accept or decline.")
        return ToolResult(ok=True, output="\n".join(lines),
                          data={"night": night, "made": len(made), "requests": requests, "ran": True,
                                "stopped": str(out.get("stopped") or ""), "door": HREF})


NR_UNREADABLE = "The night review's record could not be read just now, so it did not run."


def _count(n: int) -> str:
    return f"{n} suggestion{'' if n == 1 else 's'}" if n else "no suggestions"


def night_review_tools(platform: Any) -> list[Tool]:
    return [NightReviewRunTool(platform)]


__all__ = ["NightReviewRunTool", "RUN", "card_words", "night_review_tools"]
