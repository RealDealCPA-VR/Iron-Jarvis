"""H-31 part D (H-30's one open item, review 5 of H-30): a plain compare ask
that names its work and then says "last year's" something later in the same
sentence ("Compare the newsletter with last time before I send it to last
year's subscribers.") ran to that later end (``workmap/compare._ask``), held
its words exact and read them as "a year ago", so it was asked which work;
before H-30 the newsletter's last time was told.

"to last year's subscribers" names the subscribers: an end of an ask with an
apostrophe s and a word after it says whose something is, so after an end
that names nothing it is the owner's own sentence going on, never the ask's
end. H-30's B3 is kept: an end that DOES name something ("Budget with last
time's figures", "Plan the trip to last year's venue") is part of a name,
and the ask still runs on to the end after it.

The pure reading, then the validator's sentence through BOTH chat lanes.
Made-up names and folders only."""

from __future__ import annotations

import pytest

from iron_jarvis.workmap import compare as C
from tests.test_compare_with_last_time import (  # noqa: F401 — ``scene`` is a fixture
    GARDEN,
    _both_lanes,
    _chat,
    _part,
    _recap,
    scene,
)
from tests.test_h30_compare_asks_which import a, body, kinds, u

VALIDATOR = "Compare the newsletter with last time before I send it to last year's subscribers."

#: (the owner's words, what they compare with, the words inside the ask, held)
READ = [
    # The open item: a clean end, then an end that names something later on.
    (VALIDATOR, C.LAST_TIME, "the newsletter", False),
    ("Compare the newsletter with last time before mailing it to last year’s list.",
     C.LAST_TIME, "the newsletter", False),
    ("compare the newsletter to last year before I send it with last time's notes",
     C.A_YEAR_AGO, "the newsletter", False),
    ("compare the newsletter with a year ago so I can send it to the same time last year's readers",
     C.A_YEAR_AGO, "the newsletter", False),
    # Kept: H-30's B3, an end that names something is part of a name.
    ("compare Budget with last time's figures with last time", C.LAST_TIME, "Budget with last time's figures", True),
    ("compare Plan the trip to last year's venue with last time",
     C.LAST_TIME, "Plan the trip to last year's venue", True),
    ("compare Budget with last time's figures with last year's figures",
     C.A_YEAR_AGO, "Budget with last time's figures", True),
    ("compare Budget with last time figures with last time", C.LAST_TIME, "Budget with last time figures", True),
    # An end with an apostrophe s and NO word after it ("with last year's")
    # names nothing: it is the ask's own end, as H-30 read it.
    ("compare Budget with last time figures with last year's", C.A_YEAR_AGO, "Budget with last time figures", True),
    # Kept: an ask whose own end names something, with nothing after it.
    ("Compare the budget with last year's figures.", C.A_YEAR_AGO, "the budget", False),
    ("compare the garden photos to last year's", C.A_YEAR_AGO, "the garden photos", False),
    # Kept: a second ask is never read as one name.
    ("compare the garden photos with last time, to last year too", C.LAST_TIME, "the garden photos", False),
    ("compare the garden photos with last time and with a year ago", C.LAST_TIME, "the garden photos", False),
]


@pytest.mark.parametrize(("words", "when", "work", "held"), READ, ids=[f"read{i + 1}" for i in range(len(READ))])
def test_an_end_that_names_something_after_a_clean_end_is_never_the_asks_end(words, when, work, held):
    assert C.asked(words) == when, words
    assert C.ask_words(words) == work, words
    assert C.ask_held(words) is held, words


def test_the_validators_sentence_is_told_the_newsletters_last_time_on_both_lanes(scene):
    """Typed in the newsletter's own chat, beside other work whose newest
    piece is newer: both lanes tell the newsletter's last time, never ask
    which work, never another work's time."""
    _recap(scene, _chat(scene, GARDEN, "Newsletter", days_ago=40), "Decided: NEWSLETTER40")
    _recap(scene, _chat(scene, GARDEN, "Survey results", days_ago=45), "Decided: SURVEY45")
    _chat(scene, GARDEN, "Survey results", days_ago=2)
    own = _chat(scene, GARDEN, "Newsletter", days_ago=0.01)
    scene.wm.refresh(force=True)
    msgs = [u("Newsletter"), a("What goes in it?"), u(VALIDATOR)]
    for extra in ({"thread_id": own}, {}):
        told = _both_lanes(scene, body(msgs, **extra))
        assert kinds(told) == ["LEAD"] * 2, (extra, told)
        for t in told.values():
            part = _part(t)
            assert "Decided: NEWSLETTER40" in part and "SURVEY45" not in part, t
