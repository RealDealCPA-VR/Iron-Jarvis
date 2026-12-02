"""THE MORNING LINE (17-b, build-out plan R3.22, idea 17): its words and its
shape, pure.

After a night whose review made suggestions and rang its ONE bell row, the
next chat reply on the dashboard carries one quiet line, "3 suggestions from
last night. Open Improvements": the reply's ``review_line`` ``{night, made,
href}`` (both chat lanes, the key always present, null when there is nothing
to say). Claiming it is ``night_review.claim_line``; this module only says
what the line holds and checks a line read back from a saved chat
(:func:`clean_line`), so the chat writer keeps nothing else under that key.

The phone's one message a night (D-17.3, only once the owner turned on
``night_review_phone``) is :func:`phone_words`: the count only, never a
suggestion's words, an agent's name or a reason.

No I/O, no imports from the rest of the app: the chat writer reads it.
"""

from __future__ import annotations

import re
from typing import Any

#: Where the line opens: the page every suggestion is answered on.
HREF = "/improvements"
#: A night key: the local date its window opened (``night_review.night_of``).
_NIGHT_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
#: A count past this is not a night's (the cap is 20 requests a night, and
#: the scan and the drafts add a few): a line read back with more is junk.
MADE_MAX = 200


def _plural(n: int) -> str:
    return "suggestion" if n == 1 else "suggestions"


def words(made: int) -> str:
    """"3 suggestions from last night" (the dashboard adds "Open
    Improvements" as the line's link)."""
    n = int(made)
    return f"{n} {_plural(n)} from last night"


def worse_words(n: int) -> str:
    """18-b: the night review's line for the results of accepted changes
    that may be making things worse: "1 change you accepted may be making
    things worse". The count only: never which change, agent or skill."""
    k = int(n)
    return f"{k} change{'' if k == 1 else 's'} you accepted may be making things worse"


def phone_words(made: int, worse: int = 0) -> str:
    """The phone's ONE message a night: "Iron Jarvis has 3 suggestions from
    last night." The count only (D-17.3). 18-b (D-18.2): one more line when
    changes the owner accepted may be making things worse, "… 1 change you
    accepted may be making things worse." (the count only); a night with
    only that says "Iron Jarvis: 1 change you accepted may be making things
    worse." """
    n, w = int(made), max(0, int(worse))
    if n <= 0:
        return f"Iron Jarvis: {worse_words(w)}."
    head = f"Iron Jarvis has {n} {_plural(n)} from last night."
    return f"{head} {_capital(worse_words(w))}." if w else head


def _capital(text: str) -> str:
    return text[:1].upper() + text[1:]


def line_of(night: str, made: int) -> dict[str, Any]:
    """The reply's ``review_line``."""
    return {"night": str(night), "made": int(made), "href": HREF}


def clean_line(raw: Any) -> "dict[str, Any] | None":
    """``raw`` as a ``review_line`` when it is exactly that shape (a night
    key, a count above 0, the Improvements link), else None. Pure; never
    raises."""
    if not isinstance(raw, dict):
        return None
    night, made, href = raw.get("night"), raw.get("made"), raw.get("href")
    if not isinstance(night, str) or not _NIGHT_RE.fullmatch(night):
        return None
    if isinstance(made, bool) or not isinstance(made, int) or not 0 < made <= MADE_MAX:
        return None
    if href != HREF:
        return None
    return line_of(night, made)


__all__ = ["HREF", "MADE_MAX", "clean_line", "line_of", "phone_words", "words", "worse_words"]
