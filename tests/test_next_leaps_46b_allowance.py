"""Next leaps 46-b (R3.31): an agent's card says when its allowance runs out.

"At this rate it uses its allowance about the 20th": the pace of this month so
far (``agents/allowance.runs_out_day``, an estimate), carried on the allowance
reading every card already gets (``allowance_state["runs_out_day"]``). With
too little to go on — fewer than 3 runs, less than a day of the month, an
allowance that is unlimited or already used up, or a pace that does not use
it up this month — nothing is said. Times through the injected ``now``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from iron_jarvis.agents import allowance as A

#: Noon on the 10th: nine and a half days of December gone.
TENTH = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)


def card(tokens: int = 1000, usd: float = 0.0) -> SimpleNamespace:
    return SimpleNamespace(allowance_tokens=tokens, allowance_usd=usd)


def test_half_used_by_the_tenth_runs_out_about_the_twentieth():
    assert A.runs_out_day(0.5, 5, TENTH) == 20
    state = A.allowance_state(card(), {"tokens": 500, "runs": 5}, TENTH)
    assert state["runs_out_day"] == 20 and state["status"] == "ok"


def test_the_tighter_bound_sets_the_pace():
    # Tokens are at 25%, dollars at 50%: the dollars run out first.
    state = A.allowance_state(card(1000, 10.0), {"tokens": 250, "usd": 5.0, "runs": 4}, TENTH)
    assert state["runs_out_day"] == 20


def test_too_little_to_go_on_says_nothing():
    # Two runs are not a pace.
    assert A.runs_out_day(0.5, 2, TENTH) is None
    # Less than a whole day of the month.
    assert A.runs_out_day(0.5, 9, datetime(2026, 12, 1, 20, 0, tzinfo=timezone.utc)) is None
    # Unlimited, nothing used, or used up already.
    assert A.allowance_state(card(0, 0.0), {"tokens": 10**6, "runs": 9}, TENTH)["runs_out_day"] is None
    assert A.runs_out_day(0.0, 9, TENTH) is None
    assert A.runs_out_day(1.0, 9, TENTH) is None


def test_a_pace_that_lasts_the_month_says_nothing():
    # 20% by the tenth: about the 17th of January, after this month's end.
    assert A.runs_out_day(0.2, 9, TENTH) is None
    assert A.allowance_state(card(), {"tokens": 200, "runs": 9}, TENTH)["runs_out_day"] is None


def test_the_last_day_of_a_short_month():
    # 27 days of February gone, 96.5% used: about the 28th, still February.
    late_feb = datetime(2027, 2, 28, 0, 0, tzinfo=timezone.utc)
    assert A.runs_out_day(0.965, 30, late_feb) == 28
