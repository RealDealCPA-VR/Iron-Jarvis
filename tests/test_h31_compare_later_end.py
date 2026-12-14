"""H-31 part D (H-30's one open item, review 5 of H-30): a plain compare ask
that names its work and then says "last year's" something later in the same
sentence ("Compare the newsletter with last time before I send it to last
year's subscribers.") ran to that later end (``workmap/compare._ask``), held
its words exact and read them as "a year ago", so it was asked which work;
before H-30 the newsletter's last time was told.

The brief's rule (review 6 of H-31): an ask runs past one of its ends only
when that end is itself part of a name: followed straight away by an
apostrophe s ("Budget with last time's figures", "Plan the trip to last
year's venue", H-30's B3), or followed by the next end with nothing between
("with last time with last year"). Any other words after an end are the
owner's own sentence going on ("... before I send it to last year's
subscribers", "... to check it against last year"), so the ask ends there.
A name that holds an end with no apostrophe s ("Budget with last time
figures") is therefore read to its first end: the Handbook says so.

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
    ("compare Budget with last time’s figures with last time", C.LAST_TIME, "Budget with last time’s figures",
     True),
    ("compare Plan the trip to last year's venue with last time",
     C.LAST_TIME, "Plan the trip to last year's venue", True),
    ("compare Budget with last time's figures with last year's figures",
     C.A_YEAR_AGO, "Budget with last time's figures", True),
    # The brief's rule: an end with no apostrophe s after it is never run
    # past when words come between, even when those words end in a name.
    ("compare Budget with last time figures with last time", C.LAST_TIME, "Budget", False),
    ("compare Budget with last time figures with last year's", C.LAST_TIME, "Budget", False),
    # ... and the next end straight after, with nothing between, is run on to.
    ("compare Budget with last time with last year", C.A_YEAR_AGO, "Budget with last time", True),
    # Review 6 of H-31: a later end with no apostrophe s is the owner's own
    # sentence too.
    ("Compare the report with last time to check it against last year.", C.LAST_TIME, "the report", False),
    ("Compare the newsletter with last time before mailing it to last year.",
     C.LAST_TIME, "the newsletter", False),
    ("Compare the newsletter with last time to see the change against last year.",
     C.LAST_TIME, "the newsletter", False),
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


#: ``(the owner's words, the work they name, its own earlier piece's mark)``:
#: the validator's sentence and review 6's three.
SENTENCES = [
    (VALIDATOR, "Newsletter", "NEWSLETTER40"),
    ("Compare the report with last time to check it against last year.", "Report", "REPORT40"),
    ("Compare the newsletter with last time before mailing it to last year.", "Newsletter", "NEWSLETTER40"),
    ("Compare the newsletter with last time to see the change against last year.", "Newsletter", "NEWSLETTER40"),
]


@pytest.mark.parametrize(("words", "work", "mark"), SENTENCES, ids=[f"sentence{i + 1}" for i in range(4)])
def test_a_later_end_in_the_owners_sentence_is_told_the_works_own_last_time_on_both_lanes(scene, words, work,
                                                                                          mark):
    """Typed in the work's own chat, beside other work whose newest piece is
    newer: both lanes, saved and before the first save, tell the work's own
    last time, never ask which work, never another work's time."""
    _recap(scene, _chat(scene, GARDEN, "Newsletter", days_ago=40), "Decided: NEWSLETTER40")
    _recap(scene, _chat(scene, GARDEN, "Report", days_ago=40), "Decided: REPORT40")
    _recap(scene, _chat(scene, GARDEN, "Survey results", days_ago=45), "Decided: SURVEY45")
    _chat(scene, GARDEN, "Survey results", days_ago=2)
    own = _chat(scene, GARDEN, work, days_ago=0.01)
    scene.wm.refresh(force=True)
    msgs = [u(work), a("What goes in it?"), u(words)]
    for extra in ({"thread_id": own}, {}):
        told = _both_lanes(scene, body(msgs, **extra))
        assert kinds(told) == ["LEAD"] * 2, (extra, told)
        for t in told.values():
            part = _part(t)
            assert f"Decided: {mark}" in part and "SURVEY45" not in part, t
