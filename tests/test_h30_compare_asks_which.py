"""H-30, part B (the validator's findings in H-21, v1.734.1): an ask that
names no work is ASKED which work (the owner's decision of 2026-12-13, "Fix
first"), whatever opens the message and whatever the chat is called, and a
name that holds "with last time" or "to last year" finds its own work.

Every case runs through BOTH chat lanes (``/chat`` and ``/chat/stream``),
before the chat's first save and after it. The validator's inputs
(``_state/validate/V1/H21/probe_h21.py``) and three of our own. Made-up
names and folders only."""

from __future__ import annotations

import pytest

from iron_jarvis.workmap import compare as C
from tests.test_compare_with_last_time import (  # noqa: F401 — ``scene`` is a fixture
    CHOICES_HEAD,
    GARDEN,
    _block,
    _both_lanes,
    _chat,
    _choices_of,
    _part,
    _recap,
    scene,
)

_KINDS = ("COMPARE_ASK_WHICH", "COMPARE_WHICH", "COMPARE_WITHHELD", "COMPARE_NOT_LAST", "COMPARE_NOTHING",
          "COMPARE_REFUSED")


def kind(told: str) -> str:
    """What the turn was told of Compare: the first of :data:`_KINDS` it holds,
    else "LEAD" for a time told, else "NONE"."""
    for name in _KINDS:
        if getattr(C, name) in told:
            return name
    return "LEAD" if C.COMPARE_LEAD in told else "NONE"


def kinds(told_by_lane: dict) -> list[str]:
    return [kind(t) for t in told_by_lane.values()]


def body(msgs, **extra):
    return {"messages": msgs, "workspace_dir": GARDEN, "auto_tools": False, **extra}


def u(t):
    return {"role": "user", "content": t}


def a(t="Done."):
    return {"role": "assistant", "content": t}


def _work(s):
    """The owner's newsletter (its last time 40 days ago) and other work whose
    newest piece is NEWER than the newsletter's, so a guess would pick it."""
    _recap(s, _chat(s, GARDEN, "Write the March newsletter", days_ago=40), "Decided: NEWSLETTER MARCH")
    _chat(s, GARDEN, "Write the April newsletter", days_ago=5)
    _recap(s, _chat(s, GARDEN, "Survey results", days_ago=45), "Decided: SURVEY45")
    _chat(s, GARDEN, "Survey results", days_ago=2)


# --------------------------------------------------------------------------- #
# B2: a chat named by a greeting, or a word that names no work
# --------------------------------------------------------------------------- #

GREETINGS = ["Hi", "Hey!", "ok", "Good morning", "Hello there", "Quick question",
             # ours
             "Morning! Quick question", "Thanks so much"]


@pytest.mark.parametrize("name", GREETINGS)
def test_a_chat_named_by_a_greeting_is_asked_which_work_never_guessed_never_nothing(scene, name):
    _work(scene)
    own = _chat(scene, GARDEN, name, days_ago=0.01)
    scene.wm.refresh(force=True)
    msgs = [u(name), a("Hello! What shall we do?"), u("Write the May newsletter"), a(),
            u("Compare this with last time.")]
    saved = _both_lanes(scene, body(msgs, thread_id=own))
    # Saved: the chat's name names no work, so the turn asks which, with
    # the folder's work by name (never a greeting's).
    assert kinds(saved) == ["COMPARE_ASK_WHICH"] * 2, (name, saved)
    for told in saved.values():
        offered = _choices_of(told)[len(CHOICES_HEAD):]
        assert "Survey results" in offered and "newsletter" in offered, offered
    # Before its first save: never a guessed time, never "nothing on record".
    unsaved = _both_lanes(scene, body(msgs))
    assert all(k in ("COMPARE_ASK_WHICH", "COMPARE_WHICH") for k in kinds(unsaved)), (name, unsaved)


#: Review 1 of H-30: short names that name no work and are NOT on the word
#: list (the reviewer's four, then ours).
SHORT_NAMES_OFF_THE_LIST = ["What's up", "Testing", "Happy holidays", "Hola",
                            "Bonjour", "Testing 123", "Sup folks"]


@pytest.mark.parametrize("name", SHORT_NAMES_OFF_THE_LIST)
def test_a_short_name_off_the_word_list_that_finds_nothing_is_asked_which_never_nothing(scene, name):
    """Review 1 of H-30: such a name was read as a work's name, found
    nothing and said "no such time is on record" while the chat's work (the
    May newsletter) has one. A name of one or two words that finds nothing
    at all, under an ask that names no work, asks which work."""
    assert not C.names_no_work(name) and len(C.name_words(name)[0]) <= 2, name
    _work(scene)
    own = _chat(scene, GARDEN, name, days_ago=0.01)
    scene.wm.refresh(force=True)
    msgs = [u(name), a("Hello! What shall we do?"), u("Write the May newsletter"), a(),
            u("Compare this with last time.")]
    for extra in ({"thread_id": own}, {}):
        told = _both_lanes(scene, body(msgs, **extra))
        assert all(k in ("COMPARE_ASK_WHICH", "COMPARE_WHICH") for k in kinds(told)), (name, extra, told)


def test_a_short_name_is_asked_which_once_and_the_answer_naming_it_is_told_truly(scene):
    """Ours: a short name of real work with no earlier time asks which work
    once; the owner's answer naming that work is told nothing is on record
    (it never asks again), and a short name that finds its own earlier time
    is told it."""
    _work(scene)
    own = _chat(scene, GARDEN, "Pond pump", days_ago=0.01)
    scene.wm.refresh(force=True)
    msgs = [u("Pond pump"), a(), u("Compare this with last time.")]
    assert kinds(_both_lanes(scene, body(msgs, thread_id=own))) == ["COMPARE_WHICH"] * 2
    msgs += [a("Which work do you mean?"), u("compare the pond pump with last time")]
    assert kinds(_both_lanes(scene, body(msgs, thread_id=own))) == ["COMPARE_NOTHING"] * 2
    _recap(scene, _chat(scene, GARDEN, "Pond pump", days_ago=40), "Decided: PUMP40")
    scene.wm.refresh(force=True)
    told = _both_lanes(scene, body(msgs[:3], thread_id=own))
    assert kinds(told) == ["LEAD"] * 2, told
    assert all("Decided: PUMP40" in _part(t) for t in told.values()), told


def test_the_owners_answer_in_a_greetings_chat_is_told_the_work_it_names(scene):
    _work(scene)
    own = _chat(scene, GARDEN, "Good morning", days_ago=0.01)
    scene.wm.refresh(force=True)
    msgs = [u("Good morning"), a(), u("Compare this with last time."), a("Which work do you mean?"),
            u("compare Survey results with last time")]
    told = _both_lanes(scene, body(msgs, thread_id=own))
    assert kinds(told) == ["LEAD"] * 2, told
    for t in told.values():
        assert "Decided: SURVEY45" in _part(t), t


def test_a_name_that_names_no_work_is_never_offered_as_a_choice(scene):
    _work(scene)
    _chat(scene, GARDEN, "Good morning", days_ago=1)
    own = _chat(scene, GARDEN, "Compare this with last time.", days_ago=0.0001)
    scene.wm.refresh(force=True)
    told = _both_lanes(scene, body([u("Compare this with last time.")], thread_id=own))
    for t in told.values():
        offered = _choices_of(t)[len(CHOICES_HEAD):]
        assert offered and "Good morning" not in offered, offered


def test_before_the_first_save_the_first_message_is_the_name_never_the_newest_other_work(scene):
    """Before the first save, with earlier messages, a first message that is
    not an ask: 04-d told the folder's newest other piece then (here "Survey
    results", 45 days, SURVEY45). Now the first message is the chat's name,
    as once saved: one chat, one answer."""
    _work(scene)
    _recap(scene, _chat(scene, GARDEN, "Plan the bench painting", days_ago=40), "Decided: BENCH40")
    scene.wm.refresh(force=True)
    msgs = [u("Plan the bench painting"), a(), u("Compare this with last time.")]
    unsaved = _both_lanes(scene, body(msgs))
    own = _chat(scene, GARDEN, "Plan the bench painting", days_ago=0.0001)
    scene.wm.refresh(force=True)
    saved = _both_lanes(scene, body(msgs, thread_id=own))
    for told in (unsaved, saved):
        assert kinds(told) == ["LEAD"] * 2, told
        for t in told.values():
            assert "Decided: BENCH40" in _part(t) and "SURVEY45" not in _part(t), t


def test_a_name_of_no_words_is_asked_which_work_never_the_newest_other_work(scene, monkeypatch):
    """A first message of no words (an attachment alone) gives no name at
    all: the owner's words choose, or the turn is asked which work."""
    _work(scene)
    ask = "compare this with last time"
    text = _block(scene, GARDEN, monkeypatch, query=ask, compare=C.LAST_TIME, compare_words=ask,
                  compare_first="", compare_only=False)
    assert C.COMPARE_WHICH in text and C.COMPARE_LEAD not in text, text
    ask = "compare Survey results with last time"
    text = _block(scene, GARDEN, monkeypatch, query=ask, compare=C.LAST_TIME, compare_words=ask,
                  compare_first="", compare_only=False)
    assert C.COMPARE_LEAD in text and "Decided: SURVEY45" in _part(text), text


# --------------------------------------------------------------------------- #
# B1: a friendly opening pushes the ask past the 48-character cut
# --------------------------------------------------------------------------- #

LONG_GREETING_ASKS = [
    # the validator's
    "Hi there, hope you are well. When you have a minute, compare this with last time.",
    "Good morning Jarvis! Hope the weekend went well. Could you compare this with last time?",
    "Okay so I have been thinking about it and now I want to compare this with last time",
    "Could you kindly compare everything we finished with last time",
    "Right then, before anything else today, please compare it with last time",
    "Thanks for yesterday, that was really helpful. Now compare this with last time.",
    "Can you please compare all the stuff we did so far with last time",
    "I would like you to compare what we have now with last time",
    "compare to last time?",
    "Jarvis, compare it against last time!",
    # ours
    "Morning! Hope you had a good weekend, now compare this with last time please",
    "Sorry for the wait, been busy all week. Compare it with last time?",
    "Quick question before I forget: could you compare this against last time",
]


@pytest.mark.parametrize("first", LONG_GREETING_ASKS)
def test_a_first_message_that_is_only_an_ask_after_a_greeting_is_asked_which_work_in_every_state(scene, first):
    _work(scene)
    scene.wm.refresh(force=True)
    states = {"turn 1": _both_lanes(scene, body([u(first)])),
              "turn 2 before the save": _both_lanes(scene, body([u(first), a(), u("Compare this with last time.")]))}
    own = _chat(scene, GARDEN, C.title_to_be(first), days_ago=0.0001)
    scene.wm.refresh(force=True)
    states["turn 2 saved"] = _both_lanes(scene, body([u(first), a(), u("Compare this with last time.")],
                                                     thread_id=own))
    for state, told in states.items():
        assert all(k in ("COMPARE_ASK_WHICH", "COMPARE_WHICH") for k in kinds(told)), (first, state, told)


@pytest.mark.parametrize("first", [
    "Thanks for yesterday, that was really helpful. Now compare this with last time.",
    "Okay so I have been thinking about it and now I want to compare this with last time",
    "Morning! Hope you had a good weekend, now compare this with last time please",
])
def test_the_uncut_first_message_decides_that_it_names_no_work(scene, first):
    """The brief's two and one of ours: asked which work WITH the folder's
    work by name in every state (the cut alone reads as a name)."""
    assert len(first) > C.TITLE_TO_BE_CHARS
    assert C.only_the_ask(first) and C.names_no_work(first)
    _work(scene)
    scene.wm.refresh(force=True)
    turn1 = _both_lanes(scene, body([u(first)]))
    own = _chat(scene, GARDEN, C.title_to_be(first), days_ago=0.0001)
    scene.wm.refresh(force=True)
    saved = _both_lanes(scene, body([u(first), a(), u("Compare this with last time.")], thread_id=own))
    for told in (turn1, saved):
        assert kinds(told) == ["COMPARE_ASK_WHICH"] * 2, (first, told)


#: Review 1 of H-30: friendly openings whose words are NOT on the word list
#: (``NO_WORK_WORDS``), so only the uncut first message, read as a NAME, can
#: tell that the ask names no work the record holds.
OPENINGS_OFF_THE_LIST = [
    # the reviewer's
    "Hope you're doing fine today, my friend. Now compare this with last time.",
    "Appreciate all your effort on this, truly. Please compare this with last time.",
    # ours
    "Your patience with me this week has been remarkable. Compare this with last time.",
    "Lovely sunny walk with the dog this morning, anyway compare this with last time",
    "Phew, what a week it has been for everybody here! Compare it to last time please",
]


def _bait(s):
    """:func:`_work`, and the reviewer's work whose names share a word with
    an opening above ("effort", "coffee")."""
    _work(s)
    _recap(s, _chat(s, GARDEN, "Effort tracker for volunteers", days_ago=45), "Decided: EFFORT45")
    _recap(s, _chat(s, GARDEN, "Coffee rota", days_ago=38), "Decided: COFFEE38")


@pytest.mark.parametrize("first", OPENINGS_OFF_THE_LIST)
def test_a_friendly_opening_off_the_word_list_is_asked_which_work_in_every_state(scene, first):
    """Review 1 of H-30 (blocking): the cut of such a first message was read
    as a loose name and found nothing: "no such time is on record", in all
    three states. Read whole, its words before the ask are held to an exact
    name (review 2 of H-21), so nothing exact found asks which work."""
    assert len(first) > C.TITLE_TO_BE_CHARS and not C.names_no_work(first), first  # off the list
    _bait(scene)
    scene.wm.refresh(force=True)
    later = [u(first), a(), u("Compare this with last time.")]
    states = {"turn 1": _both_lanes(scene, body([u(first)])),
              "turn 2 before the save": _both_lanes(scene, body(later))}
    own = _chat(scene, GARDEN, C.title_to_be(first), days_ago=0.0001)
    scene.wm.refresh(force=True)
    states["turn 2 saved"] = _both_lanes(scene, body(later, thread_id=own))
    for state, told in states.items():
        assert all(k in ("COMPARE_ASK_WHICH", "COMPARE_WHICH") for k in kinds(told)), (first, state, told)


POND = "Draft the pond report for the committee and compare it with last time"


@pytest.mark.parametrize("earlier", [C.title_to_be(POND), "Draft the pond report for the committee"])
def test_a_long_first_message_naming_its_work_before_the_ask_is_told_its_own_last_time_in_every_state(
        scene, earlier):
    """Ours: read whole, the work before a long ask is held to an exact name.
    Its earlier time is still found when the record holds that time by the
    chat lane's cut of the same first message, whose last word the cut split
    ("… and comp…": the record holds only the words it kept whole)."""
    assert C.title_to_be(POND).endswith(" comp…"), C.title_to_be(POND)
    _work(scene)
    _recap(scene, _chat(scene, GARDEN, earlier, days_ago=40), "Decided: POND40")
    scene.wm.refresh(force=True)
    later = [u(POND), a(), u("Compare this with last time.")]
    states = {"turn 1": _both_lanes(scene, body([u(POND)])),
              "turn 2 before the save": _both_lanes(scene, body(later))}
    own = _chat(scene, GARDEN, C.title_to_be(POND), days_ago=0.0001)
    scene.wm.refresh(force=True)
    states["turn 2 saved"] = _both_lanes(scene, body(later, thread_id=own))
    for state, told in states.items():
        assert kinds(told) == ["LEAD"] * 2, (earlier, state, told)
        for t in told.values():
            assert "Decided: POND40" in _part(t), (earlier, state, t)


def test_words_before_an_ask_that_name_work_still_name_it():
    """A greeting before an ask is no name; real work before it still is."""
    assert C.named_before_ask("Hi there! Draft the pond report and compare it with last time")
    assert C.name_words("Hi there! Draft the pond report and compare it with last time") == (
        {"draft", "pond", "report"}, True)
    assert not C.names_no_work("Quick question about the pond pump")
    assert C.names_no_work("Quick question") and C.names_no_work("Good morning") and C.names_no_work("Hi")
    # A short work's whole name is still a name; a name's own words are unchanged.
    for name in ("Mind map", "Back up", "Reply to Sam", "Great lakes report", "Morning routine"):
        assert not C.names_no_work(name), name
    assert C.name_words("Great lakes report: compare it with last time") == ({"great", "lakes", "report"}, True)


# --------------------------------------------------------------------------- #
# B3: a name that holds "with last time" or "to last year"
# --------------------------------------------------------------------------- #


def test_a_name_holding_with_last_time_beside_work_named_by_its_start_is_told_its_own_time(scene):
    """The validator's H7: "Budget with last time's figures" and "Budget"."""
    mine = "Budget with last time's figures"
    _chat(scene, GARDEN, mine, days_ago=2)
    _recap(scene, _chat(scene, GARDEN, mine, days_ago=40), "Decided: OWN BUDGET FIGURES")
    _chat(scene, GARDEN, "Budget", days_ago=3)
    _recap(scene, _chat(scene, GARDEN, "Budget", days_ago=35), "Decided: OTHER WORK BUDGET")
    first = "Compare this with last time."
    own = _chat(scene, GARDEN, first, days_ago=0.0001)
    scene.wm.refresh(force=True)
    offered = _choices_of(next(iter(_both_lanes(scene, body([u(first)], thread_id=own)).values())))
    assert mine in offered, offered
    answer = f"compare {mine} with last time"
    assert C.asked(answer) == C.LAST_TIME and C.ask_words(answer) == mine and C.ask_held(answer)
    for extra in ({}, {"thread_id": own}):
        told = _both_lanes(scene, body([u(first), a("Which work?"), u(answer)], **extra))
        assert kinds(told) == ["LEAD"] * 2, (extra, told)
        for t in told.values():
            assert "Decided: OWN BUDGET FIGURES" in _part(t) and "OTHER WORK BUDGET" not in _part(t), t


def test_a_name_holding_to_last_year_copied_as_offered_is_told_its_own_time(scene):
    """The validator's H6: the name's own "to last year" never makes the
    ask one for a year ago."""
    title = "Plan the trip to last year's venue"
    _chat(scene, GARDEN, title, days_ago=2)
    _recap(scene, _chat(scene, GARDEN, title, days_ago=40), "Decided: TRIP40")
    first = "Compare this with last time."
    own = _chat(scene, GARDEN, first, days_ago=0.0001)
    scene.wm.refresh(force=True)
    answer = f"compare {title} with last time"
    assert C.asked(answer) == C.LAST_TIME
    told = _both_lanes(scene, body([u(first), a("Which work?"), u(answer)], thread_id=own))
    assert kinds(told) == ["LEAD"] * 2, told
    for t in told.values():
        assert "Decided: TRIP40" in _part(t), t


def test_a_name_holding_with_last_time_that_finds_nothing_asks_which_work_never_the_other(scene):
    """Ours: only the other work ("Catch up", named by the start) is on
    record: the held name finds nothing, so the reply asks which work, never
    that other work's time."""
    _chat(scene, GARDEN, "Catch up with last time's notes on the pond", days_ago=2)
    _recap(scene, _chat(scene, GARDEN, "Catch up", days_ago=40), "Decided: OTHER CATCH UP")
    first = "Compare this with last time."
    own = _chat(scene, GARDEN, first, days_ago=0.0001)
    scene.wm.refresh(force=True)
    answer = "compare Catch up with last time's notes on the pond with last time"
    told = _both_lanes(scene, body([u(first), a("Which work?"), u(answer)], thread_id=own))
    assert kinds(told) == ["COMPARE_WHICH"] * 2, told
    for t in told.values():
        assert C.COMPARE_LEAD not in t


def test_a_name_holding_with_last_time_finds_only_work_of_exactly_its_words(scene):
    """Ours: the held name ("budget", "times", "figures") is matched
    EXACTLY: a look-alike one word short ("Budget figures", which a loose
    match takes) is never told for it; nothing of exactly it asks which work."""
    _recap(scene, _chat(scene, GARDEN, "Budget figures", days_ago=40), "Decided: LOOK-ALIKE FIGURES")
    first = "Compare this with last time."
    own = _chat(scene, GARDEN, first, days_ago=0.0001)
    scene.wm.refresh(force=True)
    answer = "compare Budget with last time's figures with last time"
    assert C.ask_held(answer)
    told = _both_lanes(scene, body([u(first), a("Which work?"), u(answer)], thread_id=own))
    assert kinds(told) == ["COMPARE_WHICH"] * 2, told
    for t in told.values():
        assert C.COMPARE_LEAD not in t  # the look-alike's time is never told as this work's


def test_two_asks_in_one_message_are_never_read_as_one_name():
    assert C.ask_words("compare the garden photos with last time and with a year ago") == "the garden photos"
    assert C.asked("compare the garden photos with last time and with a year ago") == C.LAST_TIME
    assert not C.ask_held("compare the garden photos with last time, to last year too")
    assert C.ask_words("compare the garden photos to last year's") == "the garden photos"
    assert C.asked("compare the garden photos to last year's") == C.A_YEAR_AGO
