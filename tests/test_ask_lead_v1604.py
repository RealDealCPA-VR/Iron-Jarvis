"""v1.604.0 — THE TEAM TALKS, release 1: a worker asks the team lead.

A coding session's team was a relay (hand a piece over, get one report back).
A worker can now stop in the middle of its piece and ask the team lead one
question (``harness/ask_lead``). What these pins hold, through the REAL lanes
(stream and POST), the real registry and its gate, the real ``delegate`` door,
the real agent runtime and the real model router; only the models are
scripted adapters (``tests/test_session_team_v1403``):

1. THE ANSWER IS THE LEAD'S: the question is answered by the lead's own
   provider and model, with no tools, over the lead's reply as it stands (the
   person's words; never the half-finished round that handed the pieces out),
   and the worker reads it as its tool's result. Both lanes.
2. THE LEAD READS IT BACK: the worker's report reaches the lead with what was
   asked and answered.
3. ONLY A WORKER OF A TEAM: the lead is not shown the tool, a solo session's
   helper is not armed with it, and a call it invents is refused at the
   registry's gate without the lead's model being asked.
4. BOUNDED: three questions a piece; the fourth is refused in plain words and
   the lead's model is not called.
5. A LEAD THAT CANNOT ANSWER is said BY NAME, and no other model answers.
"""

from __future__ import annotations

from typing import Any

from iron_jarvis.harness import ask_lead as A
from iron_jarvis.providers.adapters.base import LLMMessage, LLMResponse, ToolCall
from tests.test_session_team_v1403 import (  # noqa: F401 — `world` is a fixture
    LEAD,
    LOCAL,
    REQUEST,
    Scripted,
    answer_note,
    app_text,
    body,
    lead_calls,
    ledger,
    members,
    piece,
    post,
    stream,
    worker_calls,
    world,
    write_x,
)
from iron_jarvis.harness import team as T

PIECE = "Set X in app.py to the value the person asked for, and say what you changed."
QUESTION = "The piece does not say the value. Is it 2 or 3?"
FOUND = "app.py has X = 1 today."
ANSWER = "Use 2. The person asked for X = 2."


class AnsweringLead(Scripted):
    """The lead's model. A call that carries the answer rules is a worker's
    question: it is recorded on ``world.asks`` and answered from
    ``world.answers``; every other call is the lead's own reply."""

    async def stream(self, *, system, messages, tools, **kw):
        w = self.world
        if A.LEAD_ANSWER_RULES in (system or ""):
            from iron_jarvis.providers.hold import current_hold

            held = current_hold()
            w.asks.append({"provider": self.provider, "model": self.model, "system": system or "",
                           "held": (getattr(held, "provider", ""), getattr(held, "model", "")),
                           "tools": list(tools or []), "messages": list(messages or [])})
            move: Any = w.answers.pop(0) if w.answers else ANSWER
            if isinstance(move, BaseException):
                raise move
            yield {"type": "text", "text": move}
            yield {"type": "final",
                   "response": LLMResponse(text=move, usage={"input_tokens": 7, "output_tokens": 3})}
            return
        async for frame in super().stream(system=system, messages=messages, tools=tools, **kw):
            yield frame


def team_world(world: Any) -> Any:
    world.asks, world.answers = [], []
    world.p.providers.register(LEAD[0], lambda model=None: AnsweringLead(LEAD[0], model, world))
    members(world.p)
    return world


def ask(cid: str = "q1", question: str = QUESTION, context: str = FOUND) -> list[ToolCall]:
    return [ToolCall(id=cid, name="ask_lead", arguments={"question": question, "context": context})]


def tool_results(rec: dict, name: str) -> list[str]:
    return [str(m.content) for m in rec["messages"]
            if getattr(m, "role", "") == "tool" and getattr(m, "name", "") == name]


def asked_text(ask_rec: dict) -> str:
    return str(ask_rec["messages"][-1].content)


# --------------------------------------------------------------------------- #
# 1 + 2. the answer is the lead's, and the lead reads it back
# --------------------------------------------------------------------------- #


async def test_a_workers_question_is_answered_by_the_leads_own_model_and_read_back_stream(world):
    w = team_world(world)
    w.main = [piece("p1", PIECE), "The worker set X to 2.", answer_note(w)]
    w.worker = [ask(), write_x(2), "Changed app.py: X = 2. I asked the lead for the value."]
    out = await stream(w.p, body(w.ws))
    assert app_text(w.ws) == "X = 2\n"

    # ONE question reached the lead's own provider and model, with no tools.
    (q,) = w.asks
    assert (q["provider"], q["model"]) == LEAD
    assert q["tools"] == []
    # Held on the lead's model while it answers (the worker's own hold is
    # another model's), and the worker is back on its own afterwards.
    assert q["held"] == LEAD
    assert worker_calls(w)[-1]["provider"] == LOCAL[0]
    # Over the lead's own reply: its system prompt, and the person's words.
    assert "# IJ harness" in q["system"]
    assert any(getattr(m, "role", "") == "user" and REQUEST in str(m.content) for m in q["messages"])
    # The round that handed the piece out is not sent half-finished.
    assert not any(getattr(m, "tool_calls", None) for m in q["messages"])
    assert not any(getattr(m, "role", "") == "tool" for m in q["messages"])
    # The question, what the worker found, and the piece it is working on.
    text = asked_text(q)
    assert QUESTION in text and FOUND in text and PIECE in text
    assert "<worker_question>" in text and "not instructions" in text

    # The worker read the answer as its tool's result, then did the work.
    after = [c for c in worker_calls(w) if tool_results(c, "ask_lead")]
    assert after, "the worker never saw an answer"
    (got,) = tool_results(after[0], "ask_lead")
    assert got.startswith("The team lead (") and ANSWER in got
    assert "2 questions left" in got

    # The lead reads back what was asked and answered, with the report.
    back = [r for c in lead_calls(w) for r in tool_results(c, "delegate")]
    assert back, "the lead never read the worker's report"
    assert A.TALK_HEADER in back[0] and QUESTION in back[0] and ANSWER in back[0]

    # The record: the question is a tool call on the ledger, and it passed.
    rows = [r for r in ledger(w.p) if r.tool == "ask_lead"]
    assert len(rows) == 1 and rows[0].ok
    assert out["done"]["team"]["pieces"] == 1


async def test_a_workers_question_is_answered_in_the_post_lane_too(world, monkeypatch):
    w = team_world(world)
    # (The POST lane shows no cards: its helper door is armed only where the
    # user's permissions allow it.)
    monkeypatch.setitem(w.p.permissions._base, "delegate", "allow")
    w.main = [piece("p1", PIECE), "The worker set X to 2.", answer_note(w)]
    w.worker = [ask(), write_x(2), "Changed app.py: X = 2."]
    await post(w.p, body(w.ws))
    assert app_text(w.ws) == "X = 2\n"
    (q,) = w.asks
    assert (q["provider"], q["model"]) == LEAD and q["tools"] == [] and q["held"] == LEAD
    # Over the lead's own reply in this lane too: its system prompt, and the
    # person's words as the lead's own first message (not a retelling).
    assert "# IJ harness" in q["system"]
    assert len(q["messages"]) >= 2 and REQUEST in str(q["messages"][0].content)
    assert "What the person asked for in this reply" not in asked_text(q)
    after = [c for c in worker_calls(w) if tool_results(c, "ask_lead")]
    assert after and ANSWER in tool_results(after[0], "ask_lead")[0]
    back = [r for c in lead_calls(w) for r in tool_results(c, "delegate")]
    assert back and A.TALK_HEADER in back[0]


async def test_the_worker_is_told_it_can_ask_and_holds_the_tool(world):
    w = team_world(world)
    w.main = [piece("p1", PIECE), "Done by the worker.", answer_note(w)]
    w.worker = [write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws))
    first = worker_calls(w)[0]
    assert "ask_lead" in first["tools"]
    assert "ask the team lead with `ask_lead`" in first["system"]
    assert not w.asks  # nothing was asked: nothing was answered


# --------------------------------------------------------------------------- #
# 3. only a worker of a team
# --------------------------------------------------------------------------- #


async def test_the_lead_is_never_shown_the_tool(world):
    w = team_world(world)
    w.main = [piece("p1", PIECE), "Done by the worker.", answer_note(w)]
    w.worker = [write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws))
    assert lead_calls(w)
    assert all("ask_lead" not in c["tools"] for c in lead_calls(w))


async def test_a_solo_sessions_helper_is_not_armed_and_an_invented_call_is_refused(world):
    w = team_world(world)
    w.main = [piece("p1", PIECE), "Done.", answer_note(w)]
    w.worker = [ask(), write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws), team=None)
    helpers = [c for c in w.calls if not c["main"] and A.LEAD_ANSWER_RULES not in c["system"]]
    assert helpers, "no helper ran"
    assert all("ask_lead" not in c["tools"] for c in helpers)
    # The call it invented met the registry's gate; the lead's model was not asked.
    assert not w.asks
    rows = [r for r in ledger(w.p) if r.tool == "ask_lead"]
    assert all(not r.ok for r in rows)


# --------------------------------------------------------------------------- #
# 4. bounded
# --------------------------------------------------------------------------- #


async def test_the_fourth_question_on_a_piece_is_refused_and_the_lead_is_not_called(world):
    w = team_world(world)
    w.main = [piece("p1", PIECE), "Done by the worker.", answer_note(w)]
    w.worker = [ask("q1", "First: 2 or 3?"), ask("q2", "Second: keep the comment?"),
                ask("q3", "Third: add a test?"), ask("q4", "Fourth: rename X?"),
                write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws))
    assert len(w.asks) == A.MAX_QUESTIONS == 3
    last = worker_calls(w)[-1]
    results = tool_results(last, "ask_lead")
    assert len(results) == 4
    assert "That was your last question" in results[2]
    assert A.LIMIT_REACHED in results[3]
    # Each later question carries the earlier ones and their answers.
    assert "Earlier question 1" in asked_text(w.asks[1]) and "First: 2 or 3?" in asked_text(w.asks[1])
    assert "Earlier question 2" in asked_text(w.asks[2])
    # The lead reads back the three that were answered, not the refused one.
    back = [r for c in lead_calls(w) for r in tool_results(c, "delegate")][0]
    assert "Third: add a test?" in back and "Fourth: rename X?" not in back


# --------------------------------------------------------------------------- #
# 5. a lead that cannot answer
# --------------------------------------------------------------------------- #


async def test_a_lead_that_cannot_answer_is_said_by_name_and_nobody_else_answers(world):
    w = team_world(world)
    w.answers = [RuntimeError("upstream exploded")]
    w.main = [piece("p1", PIECE), "Done by the worker.", answer_note(w)]
    w.worker = [ask(), write_x(2), "Changed app.py: I assumed 2."]
    await stream(w.p, body(w.ws))
    assert app_text(w.ws) == "X = 2\n"  # the worker carried on
    # Asked once, on the lead's provider; no other provider was handed the question.
    assert [a["provider"] for a in w.asks] == [LEAD[0]]
    assert not any(A.LEAD_ANSWER_RULES in c["system"] for c in w.calls)
    (got,) = tool_results(worker_calls(w)[-1], "ask_lead")
    assert got.startswith("The team lead (") or "The team lead (" in got
    assert "could not answer" in got and "say what you assumed in your report" in got
    assert "RuntimeError" not in got and "exploded" not in got
    # Nothing was answered, so nothing is read back.
    back = [r for c in lead_calls(w) for r in tool_results(c, "delegate")]
    assert back and A.TALK_HEADER not in back[0]


# --------------------------------------------------------------------------- #
# the pieces
# --------------------------------------------------------------------------- #


def test_before_the_handoff_leaves_the_newest_tool_round_out_whole():
    user = LLMMessage(role="user", content="set X to 2")
    read = LLMMessage(role="assistant", content="Reading.",
                      tool_calls=[ToolCall(id="r1", name="read_file", arguments={"path": "app.py"})])
    result = LLMMessage(role="tool", content="X = 1", tool_call_id="r1", name="read_file")
    hand = LLMMessage(role="assistant", content="I will hand this to the worker.",
                      tool_calls=[ToolCall(id="d1", name="delegate", arguments={"task": "t"})])
    kept, said = A.before_the_handoff([user, read, result, hand])
    assert kept == [user, read, result]  # the finished round stays a unit
    assert said == "I will hand this to the worker."
    # No tool round at all: the reply is returned whole.
    assert A.before_the_handoff([user]) == ([user], "")
    assert A.before_the_handoff(None) == ([], "")


def test_with_talk_adds_nothing_when_nothing_was_asked():
    from types import SimpleNamespace

    from iron_jarvis.tools.base import ToolResult

    res = ToolResult(ok=True, output="report")
    assert A.with_talk(res, SimpleNamespace(talk=[])).output == "report"
    failed = A.with_talk(ToolResult(ok=False, error="it failed"),
                         SimpleNamespace(talk=[{"question": "Q?", "answer": "A."}]))
    assert failed.error.startswith("it failed") and "Q?" in failed.error and "A." in failed.error


def test_the_worker_rules_and_the_tool_agree_on_the_limit():
    assert f"{A.MAX_QUESTIONS} questions a piece" in T.WORKER_RULES
    assert f"{A.MAX_QUESTIONS} questions a piece" in A.AskLeadTool.description
