"""Next leaps 23-b — THE COUNCIL'S SUGGESTION (``harness/council.suggest``).

Pure, on the card's own record only (the ledger: how each attempt ended, the
files and lines it changed, the SAME check Iron Jarvis ran in every copy, the
points its finish check left open, the reviewer's one-line verdicts, its
time). The order: (1) it finished and changed at least one file; (2) it
passed the same check; (3) no point of the request left open; (4) the
reviewer's verdict; (5) fewer lines changed; (6) less time. The sentence
names the reason that decided it, with the numbers. D-23.4: when no attempt
passed, there is NO pick. The suggestion never presses Keep (it is words).
"""

from __future__ import annotations

import copy
import re

import pytest

from iron_jarvis.harness import council as C


def item(aid: str, label: str, *, why: str = "finished", files: int = 2, lines: "int | None" = 10,
         tests: str = "passed", ran: int = 14, failed: int = 0, ms: int = 60_000,
         unmet: int = 0, words: str = "") -> dict:
    out: dict = {
        "id": aid, "label": label, "state": "done" if why == "finished" else "stopped", "why": why,
        "files": [f"f{i}.py" for i in range(files)], "ms": ms,
        "proof": {"tests": tests, "ran": ran, "passed": ran - failed, "failed": failed, "command": "pytest"},
    }
    if lines is not None:
        out["lines"] = lines
    if words:
        out["words"] = words
    if unmet:
        out["finish"] = {"tests": "passed", "unmet": unmet}
    return out


def verdicts(**by_id: str) -> dict:
    return {"state": "done", "reviewer": "Codex", "verdicts": {k: {"verdict": v} for k, v in by_id.items()}}


# --------------------------------------------------------------------------- #
# THE PROOF: the idea's example card, word for word
# --------------------------------------------------------------------------- #


def test_the_ideas_example_card_comes_out_word_for_word():
    items = [
        item("try1", "Claude Code", files=4, lines=48),
        item("try2", "Codex", files=2, lines=12),
        item("try3", "Your local model", files=1, lines=6, tests="failed", failed=1),
    ]
    got = C.suggest(items)
    assert got["pick"] == "try2"
    assert got["summary"] == (
        "Claude Code: passed, 4 files. Codex: passed, 2 files, smaller change. "
        "Your local model: 1 test failing. Suggested: Codex."
    )
    assert got["words"] == "Suggested: Codex. It passed the same 14 tests and changed the fewest lines (12 against 48)."
    # With the reviewer's approval it says so, from its verdict line only.
    agreed = C.suggest(items, verdicts(try1="approve", try2="approve"))
    assert agreed["words"].endswith("The reviewer agrees.")
    assert agreed["pick"] == "try2"


# --------------------------------------------------------------------------- #
# the order, as tables
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("items,review,pick,reason", [
    # passed beats smaller: the failing attempt changed far less, and loses.
    ([item("try1", "Claude Code", lines=48), item("try2", "Codex", lines=2, tests="failed", failed=3)],
     None, "try1", "only"),
    # a finished attempt that changed nothing is never the pick, even passing.
    ([item("try1", "Claude Code", files=0, lines=0), item("try2", "Codex", lines=40)], None, "try2", "only"),
    # stopped (its step limit), even with a passing check: not the pick.
    ([item("try1", "Claude Code", why="stopped", words="Stopped at its step limit (40 steps)", lines=3),
      item("try2", "Codex", lines=40)], None, "try2", "only"),
    # a point of the request left open moves a smaller change down.
    ([item("try1", "Claude Code", lines=5, unmet=1), item("try2", "Codex", lines=40)], None, "try2", "open"),
    # the reviewer's "changes" moves a pick down only AMONG EQUALS (both passed).
    ([item("try1", "Claude Code", lines=5), item("try2", "Codex", lines=40)],
     verdicts(try1="changes", try2="approve"), "try2", "review"),
    # ...but never below an attempt that failed the check.
    ([item("try1", "Claude Code", lines=5), item("try2", "Codex", lines=2, tests="failed", failed=1)],
     {"state": "done", "verdicts": {"try1": {"verdict": "changes"}}}, "try1", "only"),
    # equal lines: less time decides.
    ([item("try1", "Claude Code", lines=12, ms=300_000), item("try2", "Codex", lines=12, ms=90_000)],
     None, "try2", "time"),
    # a review that did not count changes nothing.
    ([item("try1", "Claude Code", lines=5), item("try2", "Codex", lines=40)],
     {"state": "not_counted", "verdicts": {"try1": {"verdict": "changes"}}}, "try1", "lines"),
])
def test_the_order(items, review, pick, reason):
    got = C.suggest(items, review)
    assert got["pick"] == pick, got
    assert got["reason"] == reason, got
    label = next(i["label"] for i in items if i["id"] == pick)
    assert got["words"].startswith(f"Suggested: {label}. ")
    assert got["summary"].endswith(f"Suggested: {label}.")


def test_too_is_said_only_when_the_reviewer_asked_for_changes_to_every_other_attempt():
    """The words come from the record: "too" claims the reviewer asked for
    changes to the others as well, so it is said only when it did."""
    approved_other = [item("try1", "Your local model", lines=5, unmet=1), item("try2", "Codex", lines=40)]
    got = C.suggest(approved_other, verdicts(try1="approve", try2="changes"))
    assert got["pick"] == "try2" and got["reason"] == "open"
    assert "too" not in got["words"], got["words"]
    assert got["words"].endswith("The reviewer asked for changes to it: see the reviewer's view."), got["words"]
    # No verdict on the other: still not "too".
    got = C.suggest(approved_other, verdicts(try2="changes"))
    assert "too" not in got["words"], got["words"]
    # Changes asked of every attempt: "too" is true, and said.
    got = C.suggest(approved_other, verdicts(try1="changes", try2="changes"))
    assert got["words"].endswith("The reviewer asked for changes to it too."), got["words"]
    # Three attempts, one other approved: not "too".
    three = approved_other + [item("try3", "Claude Code", lines=60, unmet=2)]
    got = C.suggest(three, verdicts(try1="changes", try2="changes", try3="approve"))
    assert got["pick"] == "try2" and "too" not in got["words"], got["words"]


def test_no_passing_attempt_gives_no_pick_d23_4():
    items = [item("try1", "Claude Code", tests="failed", failed=2), item("try2", "Codex", why="failed",
                                                                         words="Failed: it broke")]
    got = C.suggest(items, verdicts(try1="approve"))
    assert got["pick"] == "" and got["ranked"] == []
    assert got["words"] == C.NO_PICK == "No suggestion: no attempt passed its tests."
    assert got["summary"] == "Claude Code: 2 tests failing. Codex: failed: it broke. " + C.NO_PICK


def test_no_check_gives_no_pick_and_says_why():
    items = [item("try1", "Claude Code", tests="none", ran=0), item("try2", "Codex", tests="not_run", ran=0)]
    got = C.suggest(items)
    assert got["pick"] == ""
    assert got["words"] == C.NO_CHECK_PICK


@pytest.mark.parametrize("items,review", [
    ([item("try1", "A", lines=48), item("try2", "B", lines=12)], None),
    ([item("try1", "A", lines=12, ms=300_000), item("try2", "B", lines=12, ms=90_000)], None),
    ([item("try1", "A", lines=5, unmet=2), item("try2", "B", lines=40)], None),
    ([item("try1", "A", lines=5), item("try2", "B", lines=40)], verdicts(try1="changes", try2="approve")),
    ([item("try1", "A", lines=5), item("try2", "B", tests="failed", failed=1)], None),
    ([item("try1", "A", lines=12, ms=1000), item("try2", "B", lines=12, ms=1000)], None),
])
def test_the_words_always_carry_the_counts(items, review):
    got = C.suggest(items, review)
    why = got["words"].split(". ", 1)[1]
    assert re.search(r"\d", why), got["words"]
    # The check's count is said, every time.
    assert "14" in why, got["words"]


def test_it_is_pure_and_never_keeps_anything():
    items = [item("try1", "Claude Code", lines=48), item("try2", "Codex", lines=12)]
    before = copy.deepcopy(items)
    got = C.suggest(items, verdicts(try1="approve", try2="approve"))
    assert items == before
    assert not any(i.get("kept") for i in items)
    assert set(got) >= {"pick", "label", "reason", "words", "summary", "ranked"}
    assert got["ranked"] == ["try2", "try1"]


def test_three_passing_name_every_other_count():
    items = [item("try1", "A", lines=30), item("try2", "B", lines=12), item("try3", "C", lines=48)]
    got = C.suggest(items)
    assert got["words"] == "Suggested: B. It passed the same 14 tests and changed the fewest lines (12 against 30 and 48)."


def test_saved_card_keeps_the_suggestion_and_the_review_and_drops_junk():
    from iron_jarvis.harness import attempts as A

    raw = {
        "council": True, "items": [item("try1", "Claude Code", lines=48), item("try2", "Codex", lines=12)],
        "suggestion": {"pick": "try2", "label": "Codex", "reason": "lines", "words": "Suggested: Codex. x",
                       "summary": "s", "ranked": ["try2", "try1"], "evil": "<script>"},
        "review": {"state": "done", "reviewer": "Codex", "report": "fine\nA approve",
                   "verdicts": {"try1": {"verdict": "approve", "note": "ok"}, "try9": {"verdict": "nope"}},
                   "read": ["try1", "try2"], "junk": 1},
    }
    card = A.saved_card(raw)
    assert card["suggestion"]["pick"] == "try2" and "evil" not in card["suggestion"]
    assert card["review"]["verdicts"] == {"try1": {"verdict": "approve", "note": "ok"}}
    assert "junk" not in card["review"]
    assert [i["lines"] for i in card["items"]] == [48, 12]
    # A card that is not a council's carries neither.
    raw.pop("council")
    plain = A.saved_card(raw)
    assert "suggestion" not in plain and "review" not in plain


# --------------------------------------------------------------------------- #
# an attempt the reviewer never read: its verdicts never rank it, the words
# never claim what it said of it (round 2 of the 23-b review)
# --------------------------------------------------------------------------- #


def read_review(read: list, **by_id: str) -> dict:
    return {**verdicts(**by_id), "read": read}


@pytest.mark.parametrize("review", [
    read_review(["a2"], a2="approve"),
    read_review(["a2"], a2="changes"),
    # A stray verdict on the unread attempt never counts either.
    read_review(["a2"], a1="changes", a2="approve"),
])
def test_an_unread_attempt_is_ranked_on_lines_and_never_judged(review):
    """Claude Code's change could not be read, so the reviewer never saw it:
    the smaller change wins on its lines, and the words say only what the
    record holds."""
    items = [item("a1", "Claude Code", lines=10), item("a2", "Codex", lines=50)]
    got = C.suggest(items, review)
    assert got["pick"] == "a1" and got["reason"] == "lines", got
    assert got["words"] == ("Suggested: Claude Code. It passed the same 14 tests and changed the fewest lines "
                            "(10 against 50). The reviewer could not read Claude Code's change."), got["words"]
    assert got["summary"].startswith("Claude Code: passed, 2 files, smaller change. Codex: passed, 2 files."), got
    assert "approves" not in got["summary"] and "asked" not in got["words"]


def test_an_unread_attempt_does_not_take_the_reviewers_approval_from_a_read_one():
    items = [item("a1", "Claude Code", lines=50), item("a2", "Codex", lines=10)]
    got = C.suggest(items, read_review(["a2"], a2="approve"))
    assert got["pick"] == "a2" and got["reason"] == "lines", got
    assert got["words"] == ("Suggested: Codex. It passed the same 14 tests and changed the fewest lines (10 against "
                            "50). The reviewer agrees. The reviewer could not read Claude Code's change."), got["words"]


def test_a_read_attempt_with_no_verdict_line_is_never_said_to_have_changes_asked():
    """Both read; the reviewer gave a line on one only. Each half of the
    sentence says what its own line said."""
    items = [item("a1", "Claude Code", lines=50), item("a2", "Codex", lines=10)]
    got = C.suggest(items, read_review(["a1", "a2"], a1="approve"))
    assert got["pick"] == "a1" and got["reason"] == "review", got
    assert got["words"] == ("Suggested: Claude Code. It passed the same 14 tests, and the reviewer approved it but "
                            "gave no verdict on Codex."), got["words"]
    assert "Claude Code: passed, 2 files, the reviewer approves." in got["summary"]
    got = C.suggest(items, read_review(["a1", "a2"], a2="changes"))
    assert got["pick"] == "a1" and got["reason"] == "review", got
    assert got["words"] == ("Suggested: Claude Code. It passed the same 14 tests, and the reviewer did not ask for "
                            "changes to it and asked for changes to Codex."), got["words"]
    assert "approves" not in got["summary"], got["summary"]
    assert "Claude Code: passed, 2 files, the reviewer asked for no changes." in got["summary"]
