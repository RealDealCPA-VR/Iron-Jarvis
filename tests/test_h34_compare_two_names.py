"""H-34 part D (H-30's open item, the validator's H10): two works whose names
cut to the same words are told apart on the line of choices.

A chat named only by its ask ("Compare this with last time.") is asked which
work, with the folder's recent work by name (``compare._choices``, each name
cut to 48 characters). Two works whose long names cut to the same words were
offered as two IDENTICAL choices, and the answer naming either asked which
work again: the line offered no way through. Now each of those two carries
the day its work was last worked on ("… (11 Dec)"), the line says how to
answer with it, and that answer is told THAT work's earlier time, on both
chat lanes, before the chat's first save lands and after it. The answer
without a day still asks which work (nothing is guessed).

The whole daemon, no port; the router only records what each turn was told.
Made-up garden-club work.
"""

from __future__ import annotations

from datetime import timedelta

from iron_jarvis.core.ids import utcnow
from iron_jarvis.workmap import block as B
from iron_jarvis.workmap import compare as C
from tests.test_compare_with_last_time import (  # noqa: F401 — scene is a fixture
    CHOICES_HEAD,
    GARDEN,
    _asked_which,
    _both_lanes,
    _chat,
    _choices_of,
    _part,
    _recap,
    scene,
)

HEAD = "Plan the spring seed swap with the allotment society"
ONE, TWO = HEAD + " and the school garden volunteers", HEAD + " for the whole autumn season"
FIRST = "Compare this with last time."


def _names(told: str) -> list[str]:
    line = _choices_of(told)
    return line[len(CHOICES_HEAD):].split(". The owner can answer", 1)[0].split("; ")


def _day(days_ago: float) -> str:
    return C._day_of(utcnow() - timedelta(days=days_ago))


def test_two_works_cut_to_the_same_words_are_told_apart_and_each_answer_finds_its_own(scene):
    for title, tag, recent, earlier in ((ONE, "WORK ONE", 3, 40), (TWO, "WORK TWO", 4, 41)):
        _chat(scene, GARDEN, title, days_ago=recent)
        _recap(scene, _chat(scene, GARDEN, title, days_ago=earlier), f"Decided: {tag}")
    _chat(scene, GARDEN, "Paint the bench", days_ago=5)
    cut = B._clip(ONE, C.CHOICE_CHARS)
    assert cut == B._clip(TWO, C.CHOICE_CHARS) and cut.endswith("…")
    scene.wm.refresh(force=True)
    body = {"messages": [{"role": "user", "content": FIRST}], "workspace_dir": GARDEN, "auto_tools": False}
    for path, told in _both_lanes(scene, body).items():
        _asked_which(told, path)
        names = _names(told)
        # Two choices, no longer the same: each with its own day; the name
        # no other name repeats keeps no day.
        assert names[:3] == [f"{cut} ({_day(3)})", f"{cut} ({_day(4)})", "Paint the bench"], (path, names)
        assert len(set(names)) == len(names), (path, names)
        line = _choices_of(told)
        assert C.COMPARE_CHOICES_DATED.format(dated=names[0], when="last time") in line, (path, line)
        for name in names[:2]:
            assert C.asked(f"compare {name} with last time") == C.LAST_TIME, (path, name)
    own = _chat(scene, GARDEN, FIRST, days_ago=0.0001)
    scene.wm.refresh(force=True)
    answers = [
        (f"compare {cut} ({_day(3)}) with last time", "WORK ONE"),
        (f"compare {cut} ({_day(4)}) with last time", "WORK TWO"),
        (f"compare {cut} with last time, the one from {_day(4)}", "WORK TWO"),
    ]
    for answer, tag in answers:
        msgs = [{"role": "user", "content": FIRST}, {"role": "assistant", "content": "Which work do you mean?"},
                {"role": "user", "content": answer}]
        for state, extra in (("before the first save lands", {}), ("saved", {"thread_id": own})):
            body = {"messages": msgs, "workspace_dir": GARDEN, "auto_tools": False, **extra}
            for path, told in _both_lanes(scene, body).items():
                assert C.COMPARE_LEAD in told and C.COMPARE_WHICH not in told, (state, path, answer)
                part = _part(told)
                assert f"Decided: {tag}" in part and part.count("Decided: WORK") == 1, (state, path, answer, part)
    # Without a day the answer still cannot say which: asked again, nothing guessed.
    msgs = [{"role": "user", "content": FIRST}, {"role": "assistant", "content": "Which work do you mean?"},
            {"role": "user", "content": f"compare {cut} with last time"}]
    body = {"messages": msgs, "workspace_dir": GARDEN, "auto_tools": False, "thread_id": own}
    for path, told in _both_lanes(scene, body).items():
        assert C.COMPARE_WHICH in told and C.COMPARE_LEAD not in told, path


def test_the_day_the_line_showed_chooses_even_when_the_other_works_older_piece_shares_it(scene):
    """H-34 review 2: the answer is chosen by the day the line SHOWED for
    each work (its newest piece, as it is now), not by any day either work
    was worked on. ONE was worked on 3 and 40 days ago, TWO 40 and 45 days
    ago: the line shows ONE with the day 3 days ago and TWO with the day 40
    days ago, and the answer with TWO's day is TWO's, though ONE has a piece
    of that day too. The day of an older piece still chooses when the day
    the line showed does not."""
    one_recent = _chat(scene, GARDEN, ONE, days_ago=3)
    _recap(scene, _chat(scene, GARDEN, ONE, days_ago=40), "Decided: WORK ONE")
    _recap(scene, _chat(scene, GARDEN, TWO, days_ago=40), "Decided: WORK TWO")
    _chat(scene, GARDEN, TWO, days_ago=45)
    assert one_recent
    cut = B._clip(ONE, C.CHOICE_CHARS)
    scene.wm.refresh(force=True)
    body = {"messages": [{"role": "user", "content": FIRST}], "workspace_dir": GARDEN, "auto_tools": False}
    for path, told in _both_lanes(scene, body).items():
        assert _names(told)[:2] == [f"{cut} ({_day(3)})", f"{cut} ({_day(40)})"], (path, _names(told))
    own = _chat(scene, GARDEN, FIRST, days_ago=0.0001)
    scene.wm.refresh(force=True)
    for answer, tag in ((f"compare {cut} ({_day(40)}) with last time", "WORK TWO"),
                        (f"compare {cut} ({_day(3)}) with last time", "WORK ONE"),
                        (f"compare {cut} ({_day(45)}) with last time", "WORK TWO")):
        msgs = [{"role": "user", "content": FIRST}, {"role": "assistant", "content": "Which work do you mean?"},
                {"role": "user", "content": answer}]
        body = {"messages": msgs, "workspace_dir": GARDEN, "auto_tools": False, "thread_id": own}
        for path, told in _both_lanes(scene, body).items():
            assert C.COMPARE_LEAD in told and C.COMPARE_WHICH not in told, (path, answer)
            part = _part(told)
            assert f"Decided: {tag}" in part and part.count("Decided: WORK") == 1, (path, answer, part)


def test_a_line_with_no_two_names_alike_carries_no_day():
    picked = [("Paint the bench", {"updated": utcnow()}), ("Prune the roses", {"updated": utcnow()})]
    assert C._told_apart(picked) == ["Paint the bench", "Prune the roses"]
    lines, _used = C._ask_which(["Paint the bench", "Prune the roses"], C.LAST_TIME, room=C.COMPARE_CHARS)
    assert "the day each was last worked on" not in "\n".join(lines)
