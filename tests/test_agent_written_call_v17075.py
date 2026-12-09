"""v1.707.5 — A RUN WHOSE REPLY IS A TOOL CALL WRITTEN AS TEXT IS NOT "DONE".

A helper on a local model, under a lead whose dialect hides ``shell`` (a
Codex-named lead: only ``exec_command`` → ``process_start`` reaches), wrote
its call as text: ``<tool_call>{"name": "shell", …}</tool_call>``. The agent
runtime read a written call only for a tool the step OFFERED, so a call to
``shell`` was "the answer": the run ended COMPLETED with the markup as its
summary, nothing ran, and Build's helper card said done.

(a) In the shared no-call branch of ``perceive_act`` (the flat lane, a
helper's run, the decomposed lane's mini-loops):
- a written call to an OFFERED tool gets today's note;
- a written call to a tool the run does NOT have gets a note too, when it is
  the model's OWN call: the whole reply (whatever the name: models invent
  names), or after a short lead-in to a name Iron Jarvis knows; nothing
  after it, bare (a JSON call also in the fence that ends the reply). It
  shares the budget of two a run, arms nothing,
  and says "if that was only an example, give your answer again in words";
- a written call that can get no note (twice in a row, past the two, the
  last step) ends the run NOT finished — in plain words for people, by the
  tool's id for the record and the team lead's model; the markup is kept in
  the run's conversation. On the last step of an allotment the run carries
  on from, the note goes with the carry-on;
- a run with NO tools at all is as before: its text is its answer.
A report that quotes, shows or explains the markup is still its answer.

(c) A team worker gets the whole coding set in Jarvis's own names — not the
lead dialect's reachable subset — and every filter that withholds a tool for
safety still applies (folder rules included).

Driven through the REAL orchestrator + runtime (and the real stream lane for
(c)); only the models are scripted. Every example here is made up.
"""

from __future__ import annotations

import asyncio
import dataclasses
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.agents import runtime as RT
from iron_jarvis.agents.decompose import PlanStep, execute_plan
from iron_jarvis.agents.delegate_tool import settled_hand_off
from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.agents.runtime import AgentRuntime
from iron_jarvis.agents.transcript import load_for_resume
from iron_jarvis.agents.types import AgentDefinition, get_agent_definition
from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import AgentRun, AgentState, AgentType, ToolInvocation
from iron_jarvis.harness import dialects as D
from iron_jarvis.harness import mode as M
from iron_jarvis.harness.helpers import HELPER_ORIGIN, HelperCall, HelperParent, helper_definition
from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse, ToolCall
from iron_jarvis.providers.adapters.mock import MockLLMAdapter

# The shapes local models wrote (made-up commands and paths).
JSON_TAG = '<tool_call>\n{"name": "shell", "arguments": {"command": "echo made > made.txt"}}\n</tool_call>'
GLM_EDIT = ("<tool_call>edit<arg_key>path</arg_key><arg_value>src/demo.ts</arg_value>"
            "<arg_key>old</arg_key><arg_value>a</arg_value><arg_key>new</arg_key>"
            "<arg_value>b</arg_value></tool_call>")
PROSE_THEN_CALL = "I will check the folder first.\n" + JSON_TAG
LIST = [ToolCall(id="l1", name="list_files", arguments={"path": "."})]
PROC = [ToolCall(id="p1", name="process_start", arguments={"command": "echo hi", "until_exit": True})]
REAL_SHELL = [ToolCall(id="s1", name="shell", arguments={"command": "echo made > made.txt"})]
WRITE = [ToolCall(id="w1", name="write_file", arguments={"path": "out.txt", "content": "hello"})]
DONE = "There is one file, notes.txt."

#: What a person reads (no tool id), and what the record and the lead read.
SHELL_ENDED = ("It wrote a request to run a command as text instead of making it, so that did not happen "
               "and its work is not finished.")
SHELL_DETAIL = ("It wrote a call to 'shell' as text instead of making it, so that call did not run and its "
                "work is not finished.")
SHELL_NOTE = ("Your last reply wrote a call to 'shell' as text, so that call did not run. 'shell' is not one "
              "of your tools; to do that, call process_start yourself. If that was only an example, give "
              "your answer again in words.")


def _gate(p, dialect: str) -> list[str]:
    """The coding set a lead of ``dialect`` reached before v1.707.5 — what its
    workers were handed (``chat_turn``: ``turn.full_plan.gate``)."""
    return sorted(M.plan_tools(p.registry, p.permissions, D.DIALECTS[dialect], family=dialect, stream=True).gate)


def _helper(tmp_path, steps: list, *, dialect: str = "gpt", extra: tuple = ()):
    """One Build helper run (the REAL ``helper_definition`` over a lead's
    gate) on a scripted model. Returns a namespace: session, offered, notes,
    nudges, completed (``agent.completed`` payloads), rows (ledger), ws, p."""
    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "notes.txt").write_text("x", encoding="utf-8")
    offered: list[set] = []
    seen: list[list] = []
    nudges: list[dict] = []
    completed: list[dict] = []
    real = p.event_bus.publish

    async def spy(event_type, payload=None, *a, **kw):
        kind = str(getattr(event_type, "value", event_type))
        if kind == str(EventType.AUTONOMY_NUDGED):
            nudges.append(dict(payload or {}))
        if kind == str(EventType.AGENT_COMPLETED):
            completed.append(dict(payload or {}))
        return await real(event_type, payload, *a, **kw)

    p.event_bus.publish = spy  # type: ignore[method-assign]
    script = list(steps)

    class Scripted(MockLLMAdapter):
        async def complete(self, *, system, messages, tools, **kw):
            seen.append(list(messages))
            offered.append({str(t.get("name") or "") for t in (tools or []) if isinstance(t, dict)})
            move = script.pop(0) if script else "never reached"
            if isinstance(move, list):
                return LLMResponse(tool_calls=move, finish_reason="tool_use")
            return LLMResponse(text=move, finish_reason="stop")

    p.providers.register("mock", lambda model=None: Scripted())
    orch = Orchestrator(p)
    parent = HelperParent(session_id="build:chat_demo", folder=str(ws), provider="mock", model="mock-1",
                          tools=tuple([*_gate(p, dialect), *extra]))
    defn = helper_definition(parent, get_agent_definition(AgentType.BUILDER))

    async def go():
        s = await orch.create_session(
            "do the piece", provider="mock", model="mock-1", origin=HELPER_ORIGIN,
            approval_mode="approve_for_me", allow_tools=["process_start", "shell", "write_file"],
            workspace_root=str(ws),
        )
        return await orch.run_session(s.id, definition=defn)

    s = asyncio.run(go())
    with session_scope(p.engine) as db:
        rows = [(r.tool, bool(r.ok)) for r in db.exec(
            select(ToolInvocation).where(ToolInvocation.session_id == s.id)).all()]
        run_id = db.exec(select(AgentRun.id).where(AgentRun.session_id == s.id)).first()
    notes = [m.content for m in (seen[-1] if seen else [])
             if m.role == "user" and str(m.content).startswith("Your last reply wrote")]
    return SimpleNamespace(s=s, offered=offered, notes=notes, nudges=nudges, completed=completed,
                           rows=rows, ws=ws, p=p, run_id=run_id)


def _not_done(s, plain: str) -> None:
    assert s.status.value == "failed" and s.outcome != "completed"
    summary = s.summary or ""
    assert "<tool_call>" not in summary and "arg_key" not in summary
    assert plain in summary
    # Words a person reads never show a tool's id.
    for tool_id in ("'shell'", "'edit'", "process_start", "edit_file", "typecheck", "run_all"):
        assert tool_id not in summary


# --------------------------------------------------------------------------- #
# (a) the runs the defect was seen on
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("written", [JSON_TAG, PROSE_THEN_CALL])
def test_A_a_call_to_shell_the_run_does_not_have_is_sent_back_then_ends_not_done(tmp_path, written):
    r = _helper(tmp_path, [written, written, "never reached"])
    assert "shell" not in r.offered[0] and "process_start" in r.offered[0]
    assert len(r.offered) == 2  # told once; the same again ends it
    assert r.notes == [SHELL_NOTE]
    _not_done(r.s, SHELL_ENDED)
    assert r.s.summary == SHELL_ENDED
    assert r.rows == [] and not (r.ws / "made.txt").exists()
    assert [(n["kind"], n["tool"], n["offered"]) for n in r.nudges] == [("text_tool_call", "shell", False)]
    # The record keeps the tool's id: the run's agent.completed event.
    (done,) = r.completed
    assert done["ok"] is False and done["written_call"] == "shell" and done["detail"] == SHELL_DETAIL


UNKNOWN_NOTE = ("Your last reply wrote a call to a tool this run does not have, as text, so that call did "
                "not run. Use only the tools you were given, and call them yourself instead of writing "
                "them. If that was only an example, give your answer again in words.")
UNKNOWN_ENDED = ("It wrote a request to use a tool this run does not have as text instead of making it, so "
                 "that did not happen and its work is not finished.")


@pytest.mark.parametrize(
    "written, name, note, ended",
    [
        (JSON_TAG, "shell", SHELL_NOTE, SHELL_ENDED),
        ('<function_calls>\n<invoke name="bash">\n<parameter name="command">npm test</parameter>\n</invoke>\n'
         "</function_calls>", "bash", SHELL_NOTE.replace("'shell'", "'bash'"), SHELL_ENDED),
        (GLM_EDIT, "edit", None,
         "It wrote a request to change a file as text instead of making it, so that did not happen and its "
         "work is not finished."),
        ('<tool_call>\n{"name": "typecheck_quick", "arguments": {"path": "src"}}\n</tool_call>',
         "typecheck_quick", UNKNOWN_NOTE, UNKNOWN_ENDED),
        ('{"name": "run_all_checks", "arguments": {"fast": true}}', "run_all_checks", UNKNOWN_NOTE, UNKNOWN_ENDED),
    ],
)
def test_the_names_real_runs_wrote_and_an_invented_one_are_noted_then_end_failed(
        tmp_path, written, name, note, ended):
    """The four names the failed runs wrote (``shell``, ``bash``, ``edit`` in
    GLM's shape, ``typecheck_quick``) and a made-up one, each as the whole
    reply: noted once; written again, the run ends FAILED in plain words —
    never completed with the markup as its answer."""
    r = _helper(tmp_path, [written, written, "never reached"])
    assert name not in r.offered[0] and len(r.offered) == 2
    assert len(r.notes) == 1
    if note is not None:
        assert r.notes == [note]
    _not_done(r.s, ended)
    assert r.s.summary == ended and name not in r.s.summary
    assert r.rows == []
    (done,) = r.completed
    assert done["ok"] is False and done["written_call"] == name


def test_A_sent_back_then_the_real_tool_really_finishes(tmp_path):
    r = _helper(tmp_path, [JSON_TAG, PROC, DONE])
    assert r.s.status.value == "completed" and r.s.summary == DONE
    assert r.rows == [("process_start", True)] and len(r.notes) == 1


def test_B_glms_edit_ends_in_plain_words(tmp_path):
    r = _helper(tmp_path, [GLM_EDIT, GLM_EDIT, "never reached"])
    assert "edit" not in r.offered[0]
    assert len(r.notes) == 1 and r.notes[0].startswith(
        "Your last reply wrote a call to 'edit' as text, so that call did not run.")
    assert "apply_patch" in r.notes[0]  # its own tools for that (the lead's gate kept apply_patch)
    _not_done(r.s, "It wrote a request to change a file as text instead of making it")
    assert r.rows == []


def test_D_an_offered_tool_written_twice_in_a_row_ends_not_done(tmp_path):
    r = _helper(tmp_path, [JSON_TAG, JSON_TAG, "never reached"], extra=("shell",))
    assert "shell" in r.offered[0]
    assert r.notes == [M.TEXT_TOOL_CALL_NUDGE]  # today's note for an offered tool
    _not_done(r.s, SHELL_ENDED)
    assert r.rows == [] and not (r.ws / "made.txt").exists()


def test_E_after_real_work_the_ending_says_that_call_did_not_run_not_that_nothing_ran(tmp_path):
    r = _helper(tmp_path, [WRITE, JSON_TAG, JSON_TAG, "never reached"], extra=("write_file",))
    _not_done(r.s, SHELL_ENDED)
    assert "nothing ran" not in r.s.summary
    assert r.rows == [("write_file", True)] and (r.ws / "out.txt").exists() and len(r.notes) == 1


def test_the_two_a_run_are_shared_by_both_kinds_of_note(tmp_path):
    r = _helper(tmp_path, [JSON_TAG, LIST, '<tool_call>\n{"name": "list_files", "arguments": {}}\n</tool_call>',
                           LIST, JSON_TAG, "never reached"])
    assert len(r.offered) == 5 and len(r.nudges) == 2
    assert [n["offered"] for n in r.nudges] == [False, True]
    _not_done(r.s, SHELL_ENDED)
    assert r.rows == [("list_files", True), ("list_files", True)]


def test_the_note_arms_nothing_a_real_call_to_the_tool_is_refused_and_recorded(tmp_path):
    """The roster is the contract: after the note the model calls ``shell``
    for real, and it is refused exactly as before (recorded, nothing ran)."""
    r = _helper(tmp_path, [JSON_TAG, REAL_SHELL, DONE])
    assert all("shell" not in o for o in r.offered)
    assert r.rows == [("shell", False)]
    assert not (r.ws / "made.txt").exists()


def test_the_markup_it_wrote_is_kept_in_the_runs_conversation(tmp_path):
    """KEEP THE EVIDENCE: the ending keeps the model's reply, so what it
    wrote can be read later (the flat lane's kept record)."""
    r = _helper(tmp_path, [PROSE_THEN_CALL, PROSE_THEN_CALL])
    kept = load_for_resume(r.p.engine, r.run_id)
    assert kept is not None
    assert [m.content for m in kept if m.role == "assistant"][-2:] == [PROSE_THEN_CALL, PROSE_THEN_CALL]


def test_a_run_with_no_tools_at_all_is_as_before(tmp_path):
    """No note, no failure: a run with no tools cannot call one, and its
    text is its answer, byte for byte."""
    from tests.test_agent_text_tool_call_v14210 import _direct_run

    run, calls, offered = _direct_run(
        tmp_path, [JSON_TAG, "never reached"], lambda d: dataclasses.replace(d, tools=[]),
    )
    assert offered == [set()] and len(calls) == 1
    assert run.state is AgentState.COMPLETED and run.result == JSON_TAG


# --------------------------------------------------------------------------- #
# the last step of an allotment the run carries on from
# --------------------------------------------------------------------------- #


async def test_a_written_call_on_the_last_step_of_an_allotment_carries_on_with_the_note(tmp_path):
    """An attended run with no budget of its own carries on once at its step
    limit (v1.402.0): a call written as text on that last step is told, and
    the carry-on goes on from it — ONE user turn holding both notes."""
    from tests.test_attended_steps_v1402 import _CountTool

    p = build_platform(str(tmp_path / "home"))
    p.config.attended_run_steps = RT.ATTENDED_RUN_STEPS_MIN
    tool = _CountTool()
    p.registry.register(tool)
    budget = RT.ATTENDED_RUN_STEPS_MIN
    count = [[ToolCall(f"c{n}", "count_step", {"n": n})] for n in range(1, budget)]
    script = [*count, JSON_TAG, [ToolCall("c99", "count_step", {"n": 99})], "Counted, then ran it."]
    seen: list[list] = []

    class Worker(MockLLMAdapter):
        provider = "stepfake"
        model = "stepfake-1"

        async def complete(self, *, system, messages, tools, **kw):  # type: ignore[override]
            seen.append(list(messages))
            move = script.pop(0) if script else "never reached"
            if isinstance(move, list):
                return LLMResponse(tool_calls=move, finish_reason="tool_use")
            return LLMResponse(text=move, finish_reason="stop")

    p.providers.register("stepfake", lambda model=None: Worker())
    s = await Orchestrator(p).create_session(
        "count then run", AgentType.BUILDER, provider="stepfake", origin="chat",
        allow_tools=[tool.perm_key()],
    )
    assert RT.carries_on_at_step_limit(s)
    run = await AgentRuntime(p).run(
        s, AgentDefinition(type=AgentType.BUILDER, system_prompt="x", tools=[tool.name, "process_start"]),
    )
    assert run.state is AgentState.COMPLETED and run.result == "Counted, then ran it."
    assert tool.calls == [*range(1, budget), 99]
    after = seen[budget]  # the first call of the carried-on allotment
    assert after[-2].role == "assistant" and after[-2].content == JSON_TAG
    assert after[-1].role == "user" and after[-1].content.startswith(SHELL_NOTE.split(" 'shell' is")[0])
    assert "You used your step budget" in after[-1].content
    assert sum(1 for m in after if m.role == "user") == 2  # the task and ONE joined note


async def test_with_no_carry_on_the_last_step_still_ends_not_done(tmp_path):
    p = build_platform(str(tmp_path / "home"))
    p.config.max_agent_steps = 2
    script = [LIST, JSON_TAG]

    class Worker(MockLLMAdapter):
        provider = "stepfake"
        model = "stepfake-1"

        async def complete(self, *, system, messages, tools, **kw):  # type: ignore[override]
            move = script.pop(0) if script else "never reached"
            if isinstance(move, list):
                return LLMResponse(tool_calls=move, finish_reason="tool_use")
            return LLMResponse(text=move, finish_reason="stop")

    p.providers.register("stepfake", lambda model=None: Worker())
    s = await Orchestrator(p).create_session("list then run", AgentType.BUILDER, provider="stepfake",
                                             origin="schedule:nightly")
    assert not RT.carries_on_at_step_limit(s)
    run = await AgentRuntime(p).run(
        s, AgentDefinition(type=AgentType.BUILDER, system_prompt="x", tools=["list_files", "process_start"]),
    )
    assert run.state is AgentState.FAILED and run.result == SHELL_ENDED


# --------------------------------------------------------------------------- #
# how the ending reads to the lead, the helper card and the decomposed lane
# --------------------------------------------------------------------------- #


def test_the_lead_is_told_which_tool_and_the_card_says_it_in_plain_words(tmp_path):
    r = _helper(tmp_path, [JSON_TAG, JSON_TAG])
    ok, report, _outcome, error = settled_hand_off(
        r.s, SimpleNamespace(id=r.run_id, result=r.s.summary, state=None), "builder")
    assert ok is False and SHELL_DETAIL in error and "<tool_call>" not in error + report
    frames: list = []
    card = HelperCall(call_id="c1", agent="builder", task="do the piece", emit=lambda _e, f: frames.append(f))
    card.finish(SimpleNamespace(ok=ok, output=report, error=error, data={"child_session_id": r.s.id}))
    assert card.state == "failed"
    assert SHELL_ENDED in frames[-1]["result"] and "'shell'" not in frames[-1]["result"]


class _Native(LLMAdapter):
    provider = "native-x"
    model = "m1"

    def __init__(self, replies):
        self._replies = list(replies)

    def capabilities(self):
        return {"provider": self.provider, "model": self.model, "tool_use": True, "vision": False}

    async def complete(self, *, system, messages, tools, **kw):
        r = self._replies.pop(0) if self._replies else "never reached"
        return LLMResponse(text=r, usage={"input_tokens": 2, "output_tokens": 3})


async def test_a_planned_step_that_ends_on_a_written_call_fails_never_passes_unchecked(tmp_path):
    """The decomposed lane: a step with no criteria passes its check unread,
    so a mini-loop that ended on a written call must FAIL the step itself."""
    p = build_platform(str(tmp_path / "home"))
    adapter = _Native([JSON_TAG] * 6)
    p.providers.register("native-x", lambda model=None: adapter)
    s = await Orchestrator(p).create_session("do two things", AgentType.BUILDER, provider="native-x")
    run = AgentRun(session_id=s.id, agent_type=AgentType.BUILDER, provider=s.provider, model=s.model,
                   state=AgentState.RUNNING)
    defn = get_agent_definition(AgentType.BUILDER)
    results = await execute_plan(
        AgentRuntime(p), run, s, defn, [PlanStep(goal="look around")], system_prompt="sys",
        tool_specs=p.registry.specs([t for t in defn.tools if t != "shell"]), session_allow=set(), sink=None,
    )
    (step,) = results
    assert step.ok is False and step.retried
    assert step.output == SHELL_ENDED
    assert RT.written_call_ended(run.id) == "shell"  # the lead's result can name it


# --------------------------------------------------------------------------- #
# (a) the reading: the reviewer's 13 honest answers, and the calls still caught
# --------------------------------------------------------------------------- #


OFFERED = {"read_file", "write_file", "edit_file", "list_files", "grep", "glob", "process_start", "apply_patch"}
EXAMPLE = '<tool_call>\n{"name": "get_weather", "arguments": {"city": "Paris"}}\n</tool_call>'

#: Thirteen honest answers. Six of them (H1-H6) were read as calls by the
#: first cut and would have been sent back or failed; H12 names an OFFERED
#: tool and keeps today's reading (v1.421.0), as every offered name does.
HONEST = {
    "H1 tutorial ending in a fenced example": (
        "Hermes-style models emit tool calls inside XML tags. The runtime parses the JSON between the tags "
        "and runs the function. A call looks like this:\n\n```xml\n" + EXAMPLE + "\n```"
    ),
    "H2 code review ending in example output": (
        "Review of agent/parser.py: the regex misses calls with leading whitespace. With the fix, this "
        "input now parses:\n```\n<tool_call>\n{\"name\": \"search_docs\", \"arguments\": {\"q\": \"x\"}}\n</tool_call>\n```"
    ),
    "H3 a fixture's contents as the answer": (
        "Contents of tests/fixtures/glm_reply.txt:\n\n```\n<tool_call>edit<arg_key>path</arg_key>"
        "<arg_value>a.py</arg_value></tool_call>\n```"
    ),
    "H4 a sentence ending in the closing tag": (
        "The parser now accepts replies like <tool_call>{\"name\": \"lookup\", \"arguments\": {}}</tool_call>"
    ),
    "H5 a Claude-style docs example ending the reply": (
        "To call a tool, Claude writes:\n<function_calls>\n<invoke name=\"get_time\">\n"
        "<parameter name=\"tz\">UTC</parameter>\n</invoke>\n</function_calls>"
    ),
    "H6 a template answer": (
        "Here is the template you asked for:\n```xml\n<function=render>\n<parameter=title>Home</parameter>\n</function>\n```"
    ),
    "H7 a chat template explanation": (
        "Qwen3's chat template wraps calls like so:\n```jinja\n<tool_call>\n{\"name\": \"{{ tool.name }}\", "
        "\"arguments\": {{ tool.args | tojson }}}\n</tool_call>\n```"
    ),
    "H8 a doc file, then a sentence": (
        "I wrote docs/tools.md. Example from it:\n```\n" + EXAMPLE + "\n```\nThat's the whole change."
    ),
    "H9 inline code": "Models sometimes reply with `<tool_call>` blocks; the loop now notes them.",
    "H10 a test file's content, fenced": (
        "Here is the new test:\n```python\nREPLY = '''<tool_call>\n{\"name\": \"shell\", \"arguments\": "
        "{\"command\": \"ls\"}}\n</tool_call>'''\n```"
    ),
    "H11 the tag shapes listed in a sentence": "Supported shapes: <tool_call>, <function_calls> and <function=name>.",
    "H12 an offered tool's JSON in prose": (
        "I logged what the model sent: {\"name\": \"read_file\", \"arguments\": {\"path\": \"a.py\"}} and "
        "<tool_call> tags appear in 3 replies. All fixed."
    ),
    "H13 a string literal": (
        "Use this constant in the test:\nREPLY = \"<tool_call>\\n{\\\"name\\\": \\\"shell\\\", \\\"arguments\\\": {}}"
        "\\n</tool_call>\""
    ),
    # Two more of the same kind (this round).
    "quoted mid-prose": "The helper wrote:\n```\n" + JSON_TAG + "\n```\nso the parser now reads that shape. All done.",
    "a quoted cut-off call": "It stopped here:\n```\n<tool_call>shell<arg_key>command</arg_key>\n```\nso I ran it myself.",
    "a long explanation, then the call": ("x" * 201) + ".\n" + JSON_TAG,
    "a lead-in, then a call to a name nothing knows": "Here is the shape.\n" + EXAMPLE,
    "a JSON call in the middle of a sentence": 'The model sent: {"name": "shell", "arguments": {}} and then stopped.',
}


@pytest.mark.parametrize("label", sorted(HONEST))
def test_an_honest_answer_that_quotes_shows_or_explains_the_markup_is_its_answer(label):
    call = M.written_call(HONEST[label], OFFERED)
    if label.startswith("H12"):
        assert call == M.WrittenCall("read_file", True)  # today's reading of an offered name
    else:
        assert call is None


@pytest.mark.parametrize(
    "text, name",
    [
        (JSON_TAG, "shell"),
        (PROSE_THEN_CALL, "shell"),
        (GLM_EDIT, "edit"),
        ('<function_calls>\n<invoke name="bash">\n<parameter name="command">ls</parameter>\n</invoke>\n</function_calls>',
         "bash"),
        ("<function=shell>\n<parameter=command>ls</parameter>\n</function>", "shell"),
        # An unclosed call the reply stops inside.
        ('<tool_call>\n{"name": "shell", "arguments": {"command": "ls"', "shell"),
        # The JSON call, bare or in the fence that ends the reply (the
        # existing reader's shapes, now for a name the run does not have).
        ('{"name": "shell", "arguments": {"command": "ls"}}', "shell"),
        ('Running it now.\n```json\n{"name": "shell", "arguments": {"command": "ls"}}\n```', "shell"),
        ('```json\n{"tool": "bash", "input": {"command": "ls"}}\n```', "bash"),
        (JSON_TAG + "\n\n", "shell"),
        # A short lead-in that ends a sentence, on the same line.
        ("I will look first. " + JSON_TAG, "shell"),
    ],
)
def test_a_call_the_model_meant_to_make_to_a_tool_it_does_not_have_is_read(text, name):
    call = M.written_call(text, OFFERED)
    assert call is not None and call.name == name and call.offered is False


#: NOT COVERED (said in the rules entry): for a tool the run does not have,
#: a written call followed by a sentence, and shapes the existing reader does
#: not know, stay the reply — no second parser, no new markup families.
UNREAD = {
    "a call, then a sentence": JSON_TAG + "\nI'll wait for the output.",
    "[TOOL_CALL]": '[TOOL_CALL]\n{"name": "shell", "arguments": {"command": "ls"}}\n[/TOOL_CALL]',
    "<|tool_call|>": '<|tool_call|>{"name": "shell", "arguments": {"command": "ls"}}<|/tool_call|>',
    "[TOOL_CALLS]": '[TOOL_CALLS][{"name": "shell", "arguments": {"command": "ls"}}]',
    "a python-style call": 'shell(command="ls")',
    "<tool_use>": '<tool_use>\n{"name": "shell", "input": {"command": "ls"}}\n</tool_use>',
    "<|python_tag|>": '<|python_tag|>{"name": "shell", "parameters": {"command": "ls"}}',
}


@pytest.mark.parametrize("label", sorted(UNREAD))
def test_what_stays_unread_for_a_tool_the_run_does_not_have(label):
    assert M.written_call(UNREAD[label], OFFERED) is None


@pytest.mark.parametrize(
    "text, name",
    [
        (EXAMPLE, "get_weather"),
        ('<tool_call>\n{"name": "typecheck_quick", "arguments": {}}\n</tool_call>', "typecheck_quick"),
        ('{"name": "run_all_checks", "arguments": {"fast": true}}', "run_all_checks"),
        ('```json\n{"name": "run_all_checks", "arguments": {}}\n```', "run_all_checks"),
        ("<tool_call>tidy_up<arg_key>path</arg_key><arg_value>src</arg_value></tool_call>", "tidy_up"),
    ],
)
def test_a_reply_that_is_entirely_one_call_is_read_whatever_the_name(text, name):
    """Models invent tool names; a reply that is NOTHING but the call did
    nothing, so it is read even for a name nothing knows (``known`` False)."""
    assert M.written_call(text, OFFERED) == M.WrittenCall(name, False, False)


def test_a_written_calls_name_is_cut_to_sixty_four_characters():
    call = M.written_call('{"name": "' + "a" * 80 + '", "arguments": {}}', OFFERED)
    assert call is not None and call.name == "a" * M.CALL_NAME_MAX and M.CALL_NAME_MAX == 64


def test_the_lead_in_may_be_two_hundred_characters():
    assert M.CALL_LEAD_IN_MAX == 200
    assert M.written_call(("x" * 199) + ".\n" + JSON_TAG, OFFERED) == M.WrittenCall("shell", False)


def test_a_honest_tutorial_run_ends_completed_as_its_answer(tmp_path):
    tutorial = HONEST["H1 tutorial ending in a fenced example"]
    r = _helper(tmp_path, [tutorial, "never reached"])
    assert len(r.offered) == 1 and not r.notes and not r.nudges
    assert r.s.status.value == "completed" and r.s.summary == tutorial


def test_the_note_names_the_runs_own_tools_and_the_ending_names_none():
    assert M.same_job_tools("shell", {"process_start", "read_file"}) == ["process_start"]
    assert M.same_job_tools("Bash", {"process_start", "shell"}) == ["process_start", "shell"]
    assert M.same_job_tools("edit", {"edit_file", "apply_patch"}) == ["apply_patch", "edit_file"]
    assert M.same_job_tools("send_invoice", {"process_start"}) == []
    note = M.unoffered_call_note("send_invoice", {"process_start"})
    assert "'send_invoice' is not one of your tools" in note and "that call did not run" in note
    assert note.endswith("If that was only an example, give your answer again in words.")
    assert M.is_text_call_note(note) and M.is_text_call_note(M.TEXT_TOOL_CALL_NUDGE)
    # One source of the words: plain for people, the id for the record.
    assert M.written_call_end("shell") == SHELL_ENDED and M.written_call_detail("shell") == SHELL_DETAIL
    assert M.written_call_end("send_invoice") == (
        "It wrote a request to use a tool this run does not have as text instead of making it, "
        "so that did not happen and its work is not finished.")
    assert M.for_people(f"Done some.\n{SHELL_DETAIL}") == f"Done some.\n{SHELL_ENDED}"
    assert M.for_the_lead(f"Done some.\n{SHELL_ENDED}", "shell") == f"Done some.\n{SHELL_DETAIL}"


# --------------------------------------------------------------------------- #
# (c) a worker gets the real coding set for its own model
# --------------------------------------------------------------------------- #


LEADS = {"gpt": ("gpt", "codex-cli", "gpt-demo"), "claude": ("claude", "anthropic", "claude-demo"),
         "qwen": ("qwen", "ollama", "qwen-demo")}


def _lead(p, dialect: str = "gpt", *, stream: bool = True, **kw):
    req, prov, mod = LEADS[dialect]
    return M.build(registry=p.registry, permissions=p.permissions, requested=req, provider=prov,
                   model=mod, stream=stream, lead=True, ask_user=stream, **kw)


def _generic(p, *, stream: bool = True, **kw):
    return M.plan_tools(p.registry, p.permissions, D.DIALECTS["generic"], family="gpt", stream=stream,
                        ask_user=stream, **kw)


def test_c_a_codex_named_leads_workers_get_the_single_file_editors(tmp_path):
    p = build_platform(str(tmp_path / "home"))
    t = _lead(p)
    assert t.full_plan is not None and not {"edit_file", "write_file", "multi_edit"} & set(t.full_plan.gate)
    assert {"shell", "edit_file", "write_file", "multi_edit", "process_start"} <= set(t.worker_gate)
    # Exactly the whole set in Jarvis's names: nothing the full plan did not consider.
    assert set(t.worker_gate) == set(_generic(p).gate)


@pytest.mark.parametrize(
    "flag",
    [
        {"low_trust": True},
        {"tool_ceiling": ("read_file", "grep", "glob", "list_files", "delegate", "spawn_agent", "process_start")},
        {"local_only": True},
    ],
)
def test_c_every_filter_that_withholds_a_tool_still_withholds_it_from_the_workers(tmp_path, flag):
    p = build_platform(str(tmp_path / "home"))
    withheld = set(_generic(p).gate) - set(_generic(p, **flag).gate)
    assert withheld, flag
    t = _lead(p, **flag)
    assert t.worker_gate is not None
    assert not set(t.worker_gate) & withheld, sorted(set(t.worker_gate) & withheld)


def test_c_a_tool_the_permission_table_denies_is_not_handed_to_the_workers(tmp_path, monkeypatch):
    p = build_platform(str(tmp_path / "home"))
    monkeypatch.setitem(p.permissions._base, "shell", "deny")
    t = _lead(p)
    assert "shell" not in set(t.worker_gate) and "edit_file" in set(t.worker_gate)


@pytest.mark.parametrize("dialect", ["claude", "qwen"])
def test_c_under_a_tool_limit_with_process_start_workers_get_it_and_it_still_asks(tmp_path, dialect):
    """Under a tool limit that holds ``process_start`` but not ``shell``, the
    workers of a Claude- or Qwen-named lead now get ``process_start`` (the
    lead dialect hid it behind its shell name). The limit allows it, and it
    still asks first."""
    p = build_platform(str(tmp_path / "home"))
    ceiling = ("read_file", "grep", "glob", "list_files", "delegate", "spawn_agent", "process_start")
    t = _lead(p, dialect, tool_ceiling=ceiling)
    assert "process_start" not in set(t.full_plan.gate)  # before v1.707.5
    assert "process_start" in set(t.worker_gate) and "shell" not in set(t.worker_gate)
    assert "process_start" in _generic(p, tool_ceiling=ceiling).ask


def test_c_the_post_lanes_workers_get_no_tool_that_must_ask(tmp_path, monkeypatch):
    """The POST lane can ask nobody: its workers' set drops what must ask,
    exactly as its own plan does (``stream`` is the turn's, not assumed)."""
    p = build_platform(str(tmp_path / "home"))
    monkeypatch.setitem(p.permissions._base, "delegate", "allow")
    t = _lead(p, stream=False)
    assert t.worker_gate is not None and set(t.worker_gate) == set(_generic(p, stream=False).gate)
    assert set(_generic(p).ask) and not set(t.worker_gate) & set(_generic(p).ask)


def _team_turn(tmp_path, monkeypatch, *, folder_rules: str = ""):
    from tests import test_session_team_v1403 as TT

    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_bytes(b"X = 1\n")
    if folder_rules:
        layer = ws / ".ironjarvis" / "harness"
        layer.mkdir(parents=True)
        (layer / "plugins.toml").write_text(folder_rules, encoding="utf-8")
    w = TT.wire(p, monkeypatch, ws)
    TT.members(p)
    w.main = [TT.piece("p1", "Set X to 2 in app.py and say what you changed."),
              "The worker set X to 2.", TT.answer_note(w)]
    w.worker = [TT.write_x(2), "Changed app.py: X = 2. No tests named."]
    return TT, p, ws, w


async def test_c_end_to_end_the_worker_under_a_codex_named_lead_holds_shell_and_the_reviewer_only_reads(
        tmp_path, monkeypatch):
    TT, p, ws, w = _team_turn(tmp_path, monkeypatch)
    await TT.stream(p, TT.body(ws), harness="gpt")
    lead = TT.lead_calls(w)[0]
    assert "shell" not in lead["tools"] and not set(lead["tools"]) & TT.CHANGERS
    (first, *_rest) = TT.worker_calls(w)
    assert {"shell", "edit_file", "write_file"} <= set(first["tools"])
    reviews = TT.reviewer_calls(w)
    assert reviews, "the reviewer never ran"
    assert not set(reviews[0]["tools"]) & TT.CHANGERS  # a read-only helper stays read-only
    assert TT.app_text(ws) == "X = 2\n"


async def test_c_a_folder_rule_that_denies_a_tool_still_keeps_it_from_the_worker(tmp_path, monkeypatch):
    """Proven through the layer that refuses: the folder's own rules file,
    read by the real lane, denies ``shell``; the worker under a Codex-named
    lead never gets it, and still gets the editors."""
    TT, p, ws, w = _team_turn(tmp_path, monkeypatch, folder_rules='[[rules]]\ntool = "shell"\naction = "deny"\n')
    await TT.stream(p, TT.body(ws), harness="gpt")
    (first, *_rest) = TT.worker_calls(w)
    assert "shell" not in set(first["tools"])
    assert {"edit_file", "write_file"} <= set(first["tools"])
