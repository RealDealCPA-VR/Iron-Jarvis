"""v1.624.0: a coding reply that ends on a promise is sent back to keep it
(``harness/promise``).

A real-model trial lost three coding jobs to a reply that ended "All files
read. Now I'll write the answer." with no tool call after it. The reading is
pinned here sentence by sentence; the send-back is driven through BOTH real
chat lanes (the fixtures of ``test_team_review_finish_v1401``; only the
model is scripted).
"""

from __future__ import annotations

import pytest

from iron_jarvis.core import nudges
from iron_jarvis.harness import promise as P
from iron_jarvis.providers.adapters.base import ToolCall

from tests.test_team_review_finish_v1401 import body, post, stream, world  # noqa: F401 - `world` is a fixture

READ = [ToolCall(id="r1", name="read_file", arguments={"path": "app.py"})]
WRITE = [ToolCall(id="w1", name="write_file", arguments={"path": "app.py", "content": "X = 2\n"})]
PROMISE = "All files read. Now I'll write the answer."


# --------------------------------------------------------------------------- #
# the reading
# --------------------------------------------------------------------------- #

PROMISES = [
    PROMISE,
    "All files read. Now I’ll write the answer.",
    "I have what I need.\n\nNow writing `answer.json`:",
    "Good catches — rewriting with a lazy lexer, ASCII checks and parse-then-check for calls.",
    "The bug is in rules.py. I will now apply the fix.",
    "Let me run the tests.",
    "I'm going to update cli.py next.",
    "I'm now applying the change to parse.py.",
    "Plan:\n- edit rules.py\n- run the tests\n\nSay the word and I'll do these steps with tools now.",
    "Found the cause. Let's fix it.",
    "Next, I'll create the migration script and run it on the data.",
]
NOT_PROMISES = [
    "",
    "I set X to 2 in app.py and the tests pass.",
    "Done. Want me to also add tests?",                       # the closing offer's business
    "If you want, I'll add tests for the edge cases.",        # depends on the user
    "Once you confirm, I'll apply the migration.",
    "I'll look at the flaky test later.",                     # put off
    "That is out of scope; I'll add it in a follow-up.",
    "Let me know if anything looks off.",
    "I'll leave the tests as they are.",                      # not work a tool does
    "The fix was made by rewriting the parser.",              # past, not announced
    "Now I'll write the answer.\n\nBlocked: the folder is read-only, so answer.json cannot be saved.",
    "Here is what I will do: ```\nNow I'll write the answer.\n```\nAll of it is done.",
    "Should I write the answer now?",
    "Now I'll write the answer, OK?",                         # a question: it is asking, not stopping
    "Blocked: the folder is read-only.\nLet me fix the permissions.",  # it already said what stops it
]


@pytest.mark.parametrize("text", PROMISES)
def test_an_ending_that_says_the_work_is_about_to_happen_is_a_promise(text):
    assert P.ends_on_promise(text), text


@pytest.mark.parametrize("text", NOT_PROMISES)
def test_these_endings_are_not(text):
    assert not P.ends_on_promise(text), text


def test_when_it_may_fire():
    facts = dict(has_calls=False, round_index=2, rounds=30, armed=True)
    assert P.Promise().wants(PROMISE, **facts)
    for off in ({"has_calls": True}, {"armed": False}, {"truncated": True}, {"low_trust": True},
                {"plan_mode": True}, {"after_finish": True}, {"round_index": 28}, {"already": P.MAX_FIRES}):
        assert not P.Promise().wants(PROMISE, **{**facts, **off}), off
    # At most MAX_FIRES times a reply, and each reply it fired on is kept.
    p = P.Promise()
    for n in range(P.MAX_FIRES):
        assert p.wants(PROMISE, **facts) and p.take(f"head {n}. {PROMISE}") == P.PROMISE_NUDGE
    assert not p.wants(PROMISE, **facts)
    assert p.combine("I wrote it.") == f"head 0. {PROMISE}\n\nhead 1. {PROMISE}\n\nI wrote it."
    assert P.Promise().combine("unchanged") == "unchanged"
    assert nudges.PROMISED in nudges.NUDGE_KINDS


# --------------------------------------------------------------------------- #
# both lanes
# --------------------------------------------------------------------------- #


def _last_user(rec: dict) -> str:
    return next((str(m.content) for m in reversed(rec["messages"]) if getattr(m, "role", "") == "user"), "")


def _reply(lane, out: dict) -> dict:
    return out["done"] if lane is stream else out


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", [stream, post], ids=["stream", "post"])
async def test_a_reply_that_promises_and_stops_is_sent_back_and_does_the_work(world, lane):
    world.p.config.team_first = False
    world.main = [READ, PROMISE, WRITE, "I set X to 2 in app.py.", "1. met: X is 2."]
    out = _reply(lane, await lane(world.p, body(world.ws)))
    mains = [c for c in world.calls if c["main"]]
    # The call after the promise was answered with the nudge, and the model
    # then did the work.
    assert _last_user(mains[2]) == P.PROMISE_NUDGE
    assert [getattr(m, "role", "") for m in mains[2]["messages"]][-2:] == ["assistant", "user"]
    assert (world.ws / "app.py").read_text(encoding="utf-8") == "X = 2\n"
    assert "write_file" in out["tools_used"]
    # The words it ended on are kept, then what it did.
    assert out["reply"].startswith(PROMISE) and "I set X to 2 in app.py." in out["reply"]
    assert out["reply"].index(PROMISE) < out["reply"].index("I set X to 2 in app.py.")


@pytest.mark.asyncio
async def test_without_the_send_back_the_reply_would_have_ended_with_nothing_written(world, monkeypatch):
    """The fault this release is for, shown: with the reading switched off the
    same script ends on the promise and the file is never changed."""
    world.p.config.team_first = False
    monkeypatch.setattr(P, "ends_on_promise", lambda text: False)
    world.main = [READ, PROMISE, WRITE, "I set X to 2 in app.py."]
    out = (await stream(world.p, body(world.ws)))["done"]
    assert out["reply"].startswith(PROMISE)
    assert (world.ws / "app.py").read_text(encoding="utf-8") == "X = 1\n"


@pytest.mark.asyncio
async def test_a_model_that_keeps_promising_is_sent_back_twice_and_then_the_reply_ends(world):
    world.p.config.team_first = False
    world.main = [READ, PROMISE, PROMISE, PROMISE, WRITE]
    out = (await stream(world.p, body(world.ws)))["done"]
    mains = [c for c in world.calls if c["main"]]
    assert sum(1 for c in mains if _last_user(c) == P.PROMISE_NUDGE) == P.MAX_FIRES
    assert len(mains) == 4 and world.main == [WRITE]  # the third promise ended the reply
    assert (world.ws / "app.py").read_text(encoding="utf-8") == "X = 1\n"
    assert out["reply"].count("Now I'll write the answer.") >= 1


@pytest.mark.asyncio
async def test_a_low_trust_reply_is_not_sent_back(world):
    world.p.config.team_first = False
    world.main = [READ, PROMISE, WRITE]
    await stream(world.p, body(world.ws), trust="low", trust_reason="a test")
    mains = [c for c in world.calls if c["main"]]
    assert not any(_last_user(c) == P.PROMISE_NUDGE for c in mains)
    assert (world.ws / "app.py").read_text(encoding="utf-8") == "X = 1\n"
