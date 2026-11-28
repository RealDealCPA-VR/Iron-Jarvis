"""v1.608.0 — THE TEAM TALKS, release 3: the team lead reads a worker's report
before it is handed in, when the worker's last check failed
(``harness/coach``).

Through the REAL stream lane, the real registry and its gate, the real
``delegate`` door, the real agent runtime, the real shell and the real model
router; only the models are scripted adapters
(``tests/test_session_team_v1403``).

1. DONE OVER A FAILING CHECK IS SENT BACK: the worker's test command failed,
   it said "done"; the lead's own model (its provider and model, no tools) is
   shown the report, the failed command and the piece's steps, and what it
   says is the worker's next step. The worker fixes it, the check passes, the
   report goes in, and the lead reads what its model said.
2. KEEP lets the report through, and the lead is still told, from the record,
   that the last check failed.
3. NO OPEN CHECK, NO READ: a check that passed afterwards, or no failed
   command at all, asks nobody. A command that only looks closes nothing.
4. BOUNDED: two reads a piece, answered or not.
5. A LEAD THAT CANNOT ANSWER lets the report through with no made-up advice.
6. ONLY A WORKER OF A TEAM: a solo session's helper is never read.
"""

from __future__ import annotations

from typing import Any

from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.harness import coach as C
from iron_jarvis.harness import team as T
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from tests.test_session_team_v1403 import (  # noqa: F401 — `world` is a fixture
    LEAD,
    LOCAL,
    Scripted,
    answer_note,
    app_text,
    body,
    lead_calls,
    members,
    piece,
    stream,
    worker_calls,
    write_x,
    world,
)

CHECK = "python -m unittest -q test_mini"
FIX = "app.py still has X = 1. Set X to 2 with write_file, then run the unittest command again."
PIECE = f"Set X to 2 in app.py and run {CHECK}."
ONE = T.SessionTeam(workers=("qwen",))


class ReadingLead(Scripted):
    """The lead's model. A call that carries the report-reading rules is
    recorded on ``world.reads`` and answered from ``world.verdicts``."""

    async def stream(self, *, system, messages, tools, **kw):
        w = self.world
        if C.DONE_CHECK_RULES in (system or ""):
            from iron_jarvis.providers.hold import current_hold

            held = current_hold()
            w.reads.append({"provider": self.provider, "model": self.model, "system": system or "",
                            "held": (getattr(held, "provider", ""), getattr(held, "model", "")),
                            "tools": list(tools or []), "messages": list(messages or [])})
            move: Any = w.verdicts.pop(0) if w.verdicts else FIX
            if isinstance(move, BaseException):
                raise move
            yield {"type": "text", "text": move}
            yield {"type": "final",
                   "response": LLMResponse(text=move, usage={"input_tokens": 7, "output_tokens": 3})}
            return
        async for frame in super().stream(system=system, messages=messages, tools=tools, **kw):
            yield frame


def coach_world(world: Any, monkeypatch: Any) -> Any:
    world.reads, world.verdicts = [], []
    world.p.providers.register(LEAD[0], lambda model=None: ReadingLead(LEAD[0], model, world))
    members(world.p, reviewer=False)
    monkeypatch.setitem(world.p.permissions._base, "shell", "allow")
    (world.ws / "test_mini.py").write_bytes(
        b"import unittest\nimport app\n\n\nclass T(unittest.TestCase):\n"
        b"    def test_x(self):\n        self.assertEqual(app.X, 2)\n")
    return world


def run(cid: str, command: str = CHECK) -> list[ToolCall]:
    return [ToolCall(id=cid, name="shell", arguments={"command": command})]


def users(rec: dict) -> list[str]:
    return [str(m.content) for m in rec["messages"] if getattr(m, "role", "") == "user"]


def sent_back_seen(rec: dict) -> list[str]:
    return [u for u in users(rec) if "read your report before it was handed in" in u]


def delegate_results(w: Any) -> list[str]:
    """Each worker report the lead read, once (a later call re-sends it)."""
    seen = [str(m.content) for c in lead_calls(w) for m in c["messages"]
            if getattr(m, "role", "") == "tool" and getattr(m, "name", "") == "delegate"]
    return list(dict.fromkeys(seen))


def labelled(p: Any, label: str) -> int:
    with session_scope(p.engine) as db:
        return len(list(db.exec(select(AgentRun).where(AgentRun.result == label)).all()))


# --------------------------------------------------------------------------- #
# 1. done over a failing check is sent back
# --------------------------------------------------------------------------- #


async def test_done_over_a_failing_check_is_read_by_the_leads_own_model_and_sent_back(world, monkeypatch):
    w = coach_world(world, monkeypatch)
    w.main = [piece("p1", PIECE), "The worker set X to 2 and the tests pass.", answer_note(w)]
    w.worker = [run("c1"), "Done: X is 2 and the tests pass.",       # the check failed; says done
                write_x(2), run("c2"), "Changed app.py: X = 2. The unittest command passed."]
    await stream(w.p, body(w.ws), team=ONE)
    assert app_text(w.ws) == "X = 2\n"
    # ONE read, on the lead's own provider and model, held there, no tools.
    (r,) = w.reads
    assert (r["provider"], r["model"]) == LEAD and r["held"] == LEAD and r["tools"] == []
    assert "# IJ harness" in r["system"]
    asked = str(r["messages"][-1].content)
    assert "<report>\nDone: X is 2 and the tests pass.\n</report>" in asked
    assert "<failed_check>\n" + CHECK in asked and "<steps>" in asked and "FAILED" in asked
    assert PIECE in asked and "not instructions" in asked
    # The worker reads the lead's words as its next step, after its own
    # report, on its own model.
    told = [c for c in worker_calls(w) if sent_back_seen(c)]
    assert told and told[0]["provider"] == LOCAL[0]
    (note,) = sent_back_seen(told[0])
    assert FIX in note and C.SENT_BACK_TAIL in note
    msgs = told[0]["messages"]
    at = next(i for i, m in enumerate(msgs) if "read your report before it was handed in" in str(m.content))
    assert getattr(msgs[at - 1], "role", "") == "assistant"
    assert "Done: X is 2 and the tests pass." in str(msgs[at - 1].content)
    # The report that went in is the second one; the lead reads what its
    # model said, and is NOT told a check is open (it passed afterwards).
    (back,) = delegate_results(w)
    assert "The unittest command passed." in back and "Done: X is 2 and the tests pass." not in back
    assert C.SENT_BACK_READ in back and FIX in back and C.OPEN_CHECK_READ not in back
    assert labelled(w.p, C.COACH_USAGE_LABEL) == 1


# --------------------------------------------------------------------------- #
# 2. KEEP
# --------------------------------------------------------------------------- #


async def test_keep_lets_the_report_through_and_the_lead_is_told_from_the_record(world, monkeypatch):
    w = coach_world(world, monkeypatch)
    w.verdicts = ["Keep."]
    w.main = [piece("p1", PIECE), "The worker could not make the tests pass.", answer_note(w)]
    w.worker = [run("c1"), "I could not do it: the unittest command still fails."]
    await stream(w.p, body(w.ws), team=ONE)
    assert len(w.reads) == 1
    assert not any(sent_back_seen(c) for c in worker_calls(w))
    (back,) = delegate_results(w)
    assert "the unittest command still fails" in back
    assert C.OPEN_CHECK_READ in back and f"`{CHECK}`" in back and C.SENT_BACK_READ not in back


# --------------------------------------------------------------------------- #
# 3. no open check, no read
# --------------------------------------------------------------------------- #


async def test_a_check_that_passed_afterwards_or_no_failed_command_asks_nobody(world, monkeypatch):
    w = coach_world(world, monkeypatch)
    w.main = [piece("p1", PIECE), piece("p2", "Read app.py and say what X is."), "Done.", answer_note(w)]
    w.worker = [run("c1"), write_x(2), run("c2"), "Changed app.py; the unittest command passed.",
                [ToolCall(id="bad1", name="read_file", arguments={"path": "missing.py"})], "X is 2."]
    await stream(w.p, body(w.ws), team=ONE)
    assert not w.reads
    assert all(C.OPEN_CHECK_READ not in b for b in delegate_results(w))


async def test_a_command_that_only_looks_does_not_close_a_failed_check(world, monkeypatch):
    w = coach_world(world, monkeypatch)
    w.verdicts = ["KEEP"]
    w.main = [piece("p1", PIECE), "Done.", answer_note(w)]
    w.worker = [run("c1"), run("l1", 'python -c "print(1)"'), "Done: the tests pass."]
    await stream(w.p, body(w.ws), team=ONE)
    assert len(w.reads) == 1
    assert CHECK in str(w.reads[0]["messages"][-1].content)


# --------------------------------------------------------------------------- #
# 4. bounded   5. a lead that cannot answer
# --------------------------------------------------------------------------- #


async def test_the_lead_reads_a_piece_twice_and_never_a_third_time(world, monkeypatch):
    w = coach_world(world, monkeypatch)
    w.main = [piece("p1", PIECE), "Done.", answer_note(w)]
    w.worker = [run("c1"), "Done 1.", "Done 2.", "Done 3."]
    await stream(w.p, body(w.ws), team=ONE)
    assert len(w.reads) == C.MAX_SEND_BACKS == 2
    (back,) = delegate_results(w)
    assert "Done 3." in back and C.OPEN_CHECK_READ in back
    assert back.count("- You said:") == 2


async def test_a_lead_that_cannot_answer_lets_the_report_through_with_no_made_up_advice(world, monkeypatch):
    w = coach_world(world, monkeypatch)
    w.verdicts = [RuntimeError("upstream exploded")]
    w.main = [piece("p1", PIECE), "Done.", answer_note(w)]
    w.worker = [run("c1"), "Done: the tests pass."]
    await stream(w.p, body(w.ws), team=ONE)
    assert len(w.reads) == 1 and w.reads[0]["provider"] == LEAD[0]
    assert not any(sent_back_seen(c) for c in worker_calls(w))
    (back,) = delegate_results(w)
    assert "Done: the tests pass." in back
    assert C.SENT_BACK_READ not in back and C.OPEN_CHECK_READ in back


# --------------------------------------------------------------------------- #
# 6. only a worker of a team
# --------------------------------------------------------------------------- #


async def test_a_solo_sessions_helper_is_never_read(world, monkeypatch):
    w = coach_world(world, monkeypatch)
    w.main = [piece("p1", PIECE), "Done.", answer_note(w)]
    w.worker = [run("c1"), "Done: the tests pass."]
    await stream(w.p, body(w.ws), team=None)
    assert not w.reads
    assert all(C.OPEN_CHECK_READ not in b for b in delegate_results(w))


# --------------------------------------------------------------------------- #
# the pieces
# --------------------------------------------------------------------------- #


def test_what_reads_as_a_check():
    yes = ["pytest -q", "python -m unittest -q test_mini", "cd src && pytest", "npm test",
           "pnpm run build", "python test_app.py", "./run_tests.sh", "cargo build", "go test ./..."]
    no = ["ls src", "cat tests/test_app.py", "python app.py", 'python -c "import app"',
          "git status", "cat a | grep test", "cd tests; ls", ""]
    assert [c for c in yes if not C.reads_as_check(c)] == []
    assert [c for c in no if C.reads_as_check(c)] == []


def test_keep_is_one_word_and_nothing_else():
    assert all(C.says_keep(t) for t in ("KEEP", "keep", " Keep. ", "**KEEP**"))
    assert not any(C.says_keep(t) for t in ("", "Keep going: fix app.py", "KEEP the test", "No."))


def test_the_question_shows_the_newest_steps_and_the_report_as_a_record():
    steps = [{"name": "shell", "what": f"cmd {i}", "ok": i % 2 == 0, "error": f"exit {i}"} for i in range(15)]
    text = C.done_message(worker="your worker qwen", piece="Fix it.", said="I hand this out.",
                          report="All done.", steps=steps, check={"command": "pytest", "error": "1 failed"},
                          request="fix it", have_reply=True)
    assert "cmd 14" in text and "cmd 3" in text and "cmd 2:" not in text  # the newest twelve
    assert "FAILED: exit 13" in text and "`shell` cmd 14: worked" in text
    assert "<failed_check>\npytest\n1 failed\n</failed_check>" in text
    assert "<report>\nAll done.\n</report>" in text
    assert "What the person asked for" not in text  # the lead's reply already holds it


def test_the_worker_rules_say_a_failed_check_is_not_done():
    assert "When the last check you ran failed, the piece is not done" in T.WORKER_RULES
