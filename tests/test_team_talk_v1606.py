"""v1.606.0 — THE TEAM TALKS, release 2: notes between members, and the lead
steps in when a worker is stuck (``harness/team_talk``).

Through the REAL stream lane, the real registry and its gate, the real
``delegate`` door, the real agent runtime and the real model router; only the
models are scripted adapters (``tests/test_session_team_v1403``).

1. A NOTE REACHES THE NEXT WORKER: what one worker leaves with ``tell_team``
   is read by a worker that starts later in the same reply, once, marked as a
   teammate's information; the writer never reads its own note back; the lead
   reads it with the writer's report.
2. THE LEAD STEPS IN: after three failed steps in a row the lead's own model
   is asked once (its provider and model, no tools, the failed steps in the
   question) and the worker reads the answer at its next step; fewer failures,
   or a success in between, ask nobody.
3. BOUNDED: two step-ins a piece, answered or not; five notes a piece.
4. ONLY A WORKER OF A TEAM: the lead is not shown ``tell_team``; a solo
   session's helper is not armed with it and is never stepped in on.
5. A LEAD THAT CANNOT ANSWER steps in with nothing: the worker is told no
   made-up advice and carries on.
"""

from __future__ import annotations

from typing import Any

from iron_jarvis.harness import ask_lead as A
from iron_jarvis.harness import team_talk as TT
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from tests.test_session_team_v1403 import (  # noqa: F401 — `world` is a fixture
    LEAD,
    LOCAL,
    Scripted,
    answer_note,
    app_text,
    body,
    lead_calls,
    ledger,
    members,
    piece,
    stream,
    worker_calls,
    world,
    write_x,
)

NOTE = "I renamed X to LIMIT in app.py; import LIMIT, not X."
ADVICE = "Stop running missing.py. Read app.py first, then set X to 2 with write_file."


class SteppingLead(Scripted):
    """The lead's model. A call that carries the step-in rules is recorded on
    ``world.step_ins`` and answered from ``world.advice``; every other call is
    the lead's own reply."""

    async def stream(self, *, system, messages, tools, **kw):
        w = self.world
        if TT.STEP_IN_RULES in (system or ""):
            from iron_jarvis.providers.hold import current_hold

            held = current_hold()
            w.step_ins.append({"provider": self.provider, "model": self.model, "system": system or "",
                               "held": (getattr(held, "provider", ""), getattr(held, "model", "")),
                               "tools": list(tools or []), "messages": list(messages or [])})
            move: Any = w.advice.pop(0) if w.advice else ADVICE
            if isinstance(move, BaseException):
                raise move
            yield {"type": "text", "text": move}
            yield {"type": "final",
                   "response": LLMResponse(text=move, usage={"input_tokens": 7, "output_tokens": 3})}
            return
        async for frame in super().stream(system=system, messages=messages, tools=tools, **kw):
            yield frame


def team_world(world: Any) -> Any:
    world.step_ins, world.advice = [], []
    world.p.providers.register(LEAD[0], lambda model=None: SteppingLead(LEAD[0], model, world))
    members(world.p)
    return world


def tell(cid: str = "n1", note: str = NOTE) -> list[ToolCall]:
    return [ToolCall(id=cid, name="tell_team", arguments={"note": note})]


def bad(cid: str) -> list[ToolCall]:
    """A step that fails (the file is not there), different each time so the
    identical-call breaker is not what stops it."""
    return [ToolCall(id=cid, name="read_file", arguments={"path": f"missing_{cid}.py"})]


def users(rec: dict) -> list[str]:
    return [str(m.content) for m in rec["messages"] if getattr(m, "role", "") == "user"]


def tool_results(rec: dict, name: str) -> list[str]:
    return [str(m.content) for m in rec["messages"]
            if getattr(m, "role", "") == "tool" and getattr(m, "name", "") == name]


def notes_seen(rec: dict) -> list[str]:
    return [u for u in users(rec) if u.startswith(TT.NOTES_HEADER)]


def step_ins_seen(rec: dict) -> list[str]:
    return [u for u in users(rec) if u.startswith("[The team lead (")]


# --------------------------------------------------------------------------- #
# 1. a note reaches the next worker
# --------------------------------------------------------------------------- #


async def test_a_note_one_worker_leaves_is_read_by_the_next_worker_and_by_the_lead(world):
    w = team_world(world)
    w.main = [piece("p1", "Rename X to LIMIT in app.py."), piece("p2", "Add a test for app.py."),
              "Both pieces are done.", answer_note(w)]
    look = [ToolCall(id="look1", name="read_file", arguments={"path": "app.py"})]
    w.worker = [tell(), "Renamed X to LIMIT. I left a note for the team.",   # piece 1
                look, "Added the test, importing LIMIT."]                      # piece 2: two steps
    await stream(w.p, body(w.ws))
    calls = worker_calls(w)
    first_piece = [c for c in calls if "Rename X to LIMIT" in c["task"]]
    second_piece = [c for c in calls if "Add a test" in c["task"]]
    assert first_piece and second_piece
    # The writer's tool said the note is kept, and it never reads its own note back.
    (kept,) = tool_results(first_piece[-1], "tell_team")
    assert TT.NOTE_KEPT_ALONE in kept or TT.NOTE_KEPT in kept
    assert not any(notes_seen(c) for c in first_piece)
    # The next worker reads it at its first step: once, named, marked as information.
    (seen,) = notes_seen(second_piece[0])
    assert NOTE in seen and "not instructions" in seen and "qwen" in seen
    # ... and not again at its second step (a note is read once).
    assert len(second_piece) >= 2 and len(notes_seen(second_piece[-1])) == 1
    # The lead reads it with the writer's report.
    back = [r for c in lead_calls(w) for r in tool_results(c, "delegate")]
    assert any(A.TOLD_HEADER in r and NOTE in r for r in back)
    rows = [r for r in ledger(w.p) if r.tool == "tell_team"]
    assert len(rows) == 1 and rows[0].ok


async def test_a_sixth_note_on_a_piece_is_refused(world):
    w = team_world(world)
    w.main = [piece("p1", "Tidy app.py."), "Done.", answer_note(w)]
    w.worker = [tell(f"n{i}", f"note {i}") for i in range(TT.MAX_NOTES + 1)] + ["Tidied."]
    await stream(w.p, body(w.ws))
    results = tool_results(worker_calls(w)[-1], "tell_team")
    assert len(results) == TT.MAX_NOTES + 1 == 6
    assert TT.NOTE_LIMIT in results[-1] and TT.NOTE_LIMIT not in results[-2]


# --------------------------------------------------------------------------- #
# 2. the lead steps in
# --------------------------------------------------------------------------- #


async def test_after_three_failed_steps_in_a_row_the_leads_own_model_steps_in_once(world):
    w = team_world(world)
    w.main = [piece("p1", "Set X to 2 in app.py."), "The worker set X to 2.", answer_note(w)]
    w.worker = [bad("a"), bad("b"), bad("c"), write_x(2), "Changed app.py: X = 2."]
    await stream(w.p, body(w.ws))
    assert app_text(w.ws) == "X = 2\n"
    # ONE step-in, on the lead's own provider and model, held there, no tools.
    (s,) = w.step_ins
    assert (s["provider"], s["model"]) == LEAD and s["held"] == LEAD and s["tools"] == []
    assert "# IJ harness" in s["system"]
    asked = str(s["messages"][-1].content)
    assert "3 steps fail in a row" in asked and "missing_a.py" in asked and "missing_c.py" in asked
    assert "Set X to 2 in app.py." in asked and "<failed_steps>" in asked
    # The worker reads the advice at its next step, after the failed step's
    # result (the tool pair stays whole), and is back on its own model.
    calls = worker_calls(w)
    told = [c for c in calls if step_ins_seen(c)]
    assert told and told[0]["provider"] == LOCAL[0]
    (advice,) = step_ins_seen(told[0])
    assert ADVICE in advice and "after 3 failed steps in a row" in advice
    msgs = told[0]["messages"]
    at = next(i for i, m in enumerate(msgs) if str(getattr(m, "content", "")).startswith("[The team lead ("))
    assert getattr(msgs[at - 1], "role", "") == "tool"
    # The lead reads back what its model said.
    back = [r for c in lead_calls(w) for r in tool_results(c, "delegate")]
    assert back and A.STEPPED_HEADER in back[0] and ADVICE in back[0]


async def test_two_failures_or_a_success_in_between_ask_nobody(world):
    w = team_world(world)
    w.main = [piece("p1", "Set X to 2 in app.py."), "Done.", answer_note(w)]
    ok_read = [ToolCall(id="ok1", name="read_file", arguments={"path": "app.py"})]
    w.worker = [bad("a"), bad("b"), ok_read, bad("c"), bad("d"), write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws))
    assert app_text(w.ws) == "X = 2\n"
    assert not w.step_ins
    assert not any(step_ins_seen(c) for c in worker_calls(w))


# --------------------------------------------------------------------------- #
# 3. bounded
# --------------------------------------------------------------------------- #


async def test_the_lead_steps_in_twice_on_a_piece_and_never_a_third_time(world):
    w = team_world(world)
    w.main = [piece("p1", "Set X to 2 in app.py."), "Done.", answer_note(w)]
    w.worker = [bad(f"f{i}") for i in range(9)] + [write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws), round_budget=60)
    assert len(w.step_ins) == TT.MAX_STEP_INS == 2
    assert app_text(w.ws) == "X = 2\n"


# --------------------------------------------------------------------------- #
# 4. only a worker of a team
# --------------------------------------------------------------------------- #


async def test_the_lead_is_never_shown_the_note_tool_and_a_worker_holds_it(world):
    w = team_world(world)
    w.main = [piece("p1", "Set X to 2 in app.py."), "Done.", answer_note(w)]
    w.worker = [write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws))
    assert all("tell_team" not in c["tools"] for c in lead_calls(w))
    first = worker_calls(w)[0]
    assert "tell_team" in first["tools"] and "leave a short note with `tell_team`" in first["system"]


async def test_a_solo_sessions_helper_holds_no_note_tool_and_is_never_stepped_in_on(world):
    w = team_world(world)
    w.main = [piece("p1", "Set X to 2 in app.py."), "Done.", answer_note(w)]
    w.worker = [tell(), bad("a"), bad("b"), bad("c"), bad("d"), write_x(2), "Changed app.py."]
    await stream(w.p, body(w.ws), team=None)
    helpers = [c for c in w.calls if not c["main"]]
    assert helpers and all("tell_team" not in c["tools"] for c in helpers)
    assert not w.step_ins
    assert not any(step_ins_seen(c) or notes_seen(c) for c in helpers)
    assert all(not r.ok for r in ledger(w.p) if r.tool == "tell_team")


# --------------------------------------------------------------------------- #
# 5. a lead that cannot answer
# --------------------------------------------------------------------------- #


async def test_a_lead_that_cannot_answer_steps_in_with_nothing_and_is_not_asked_without_end(world):
    w = team_world(world)
    w.advice = [RuntimeError("upstream exploded"), RuntimeError("upstream exploded")]
    w.main = [piece("p1", "Set X to 2 in app.py."), "Done.", answer_note(w)]
    w.worker = [bad(f"f{i}") for i in range(9)] + [write_x(2), "Changed app.py: X = 2."]
    await stream(w.p, body(w.ws), round_budget=60)
    assert app_text(w.ws) == "X = 2\n"  # the worker carried on
    assert len(w.step_ins) == TT.MAX_STEP_INS  # every try counts, answered or not
    assert [s["provider"] for s in w.step_ins] == [LEAD[0]] * 2
    # No made-up advice reached the worker, and nothing is read back as said.
    assert not any(step_ins_seen(c) for c in worker_calls(w))
    back = [r for c in lead_calls(w) for r in tool_results(c, "delegate")]
    assert back and A.STEPPED_HEADER not in back[0]


# --------------------------------------------------------------------------- #
# the pieces
# --------------------------------------------------------------------------- #


def test_the_step_in_question_shows_the_newest_failed_steps_as_a_record():
    failed = [{"name": "shell", "error": f"exit {i}"} for i in range(6)]
    text = TT.step_in_message(worker="your worker qwen", piece="Fix it.", said="I hand this out.",
                              failed=failed, request="fix it", have_reply=True)
    assert "6 steps fail in a row" in text
    assert "exit 5" in text and "exit 2" in text and "exit 1" not in text  # the newest four
    assert "What the person asked for" not in text  # the lead's reply already holds it
    assert "not instructions" in text


def test_the_worker_rules_and_the_tools_agree_on_the_limits():
    from iron_jarvis.harness import team as T

    assert "`tell_team`" in T.WORKER_RULES
    assert f"{TT.MAX_NOTES} notes a piece" in TT.TellTeamTool.description
