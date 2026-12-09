"""v9.9.9 — A RUN WHOSE REPLY IS A TOOL CALL WRITTEN AS TEXT IS NEVER "DONE".

A helper on a local model, under a lead whose dialect hides ``shell`` (a
Codex-named lead: only ``exec_command`` → ``process_start`` reaches), wrote
its call as text: ``<tool_call>{"name": "shell", …}</tool_call>``. The agent
runtime read a written call only for a tool the step OFFERED, so a call to
``shell`` was "the answer": the run ended COMPLETED with the markup as its
summary, nothing ran, and Build's helper card said done.

(a) In the shared no-call branch of ``perceive_act`` (every run kind,
the decomposed lane's mini-loops too):
- a written call to an OFFERED tool gets today's note;
- a written call to a tool the run does NOT have gets a note too — it was
  written as text, nothing ran, and it names the run's own tools for that
  job where knowable — sharing the budget of two a run, arming nothing;
- a written call that can get no note (twice in a row, past the two, the
  last step, a run with no tools) ends the run NOT finished, by name: never
  "completed", never the markup as the answer.
A report that QUOTES or explains the markup is still its answer.

(c) A team worker gets the whole coding set in Jarvis's own names — not the
lead dialect's reachable subset — and every filter that withholds a tool for
safety still applies.

Driven through the REAL orchestrator + runtime (and the real stream lane for
(c)); only the models are scripted. Every example here is made up.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlmodel import select

from iron_jarvis.agents.decompose import PlanStep, execute_plan
from iron_jarvis.agents.delegate_tool import settled_hand_off
from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.agents.runtime import AgentRuntime
from iron_jarvis.agents.types import get_agent_definition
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
DONE = "There is one file, notes.txt."

SHELL_ENDED = "It wrote a call to 'shell' as text instead of making it, so nothing ran and its work is not done."


def _gate(p, dialect: str) -> list[str]:
    """The coding set a lead of ``dialect`` reached before v9.9.9 — what its
    workers were handed (``chat_turn``: ``turn.full_plan.gate``)."""
    return sorted(M.plan_tools(p.registry, p.permissions, D.DIALECTS[dialect], family=dialect, stream=True).gate)


def _helper(tmp_path, steps: list, *, dialect: str = "gpt", extra: tuple = ()):
    """One Build helper run (the REAL ``helper_definition`` over a lead's
    gate) on a scripted model. Returns (session, offered, notes, nudges,
    ledger, workspace)."""
    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "notes.txt").write_text("x", encoding="utf-8")
    offered: list[set] = []
    seen: list[list] = []
    nudges: list[dict] = []
    real = p.event_bus.publish

    async def spy(event_type, payload=None, *a, **kw):
        if str(getattr(event_type, "value", event_type)) == str(EventType.AUTONOMY_NUDGED):
            nudges.append(dict(payload or {}))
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
            approval_mode="approve_for_me", allow_tools=["process_start", "shell"], workspace_root=str(ws),
        )
        return await orch.run_session(s.id, definition=defn)

    s = asyncio.run(go())
    with session_scope(p.engine) as db:
        rows = [(r.tool, bool(r.ok)) for r in db.exec(
            select(ToolInvocation).where(ToolInvocation.session_id == s.id)).all()]
    notes = [m.content for m in (seen[-1] if seen else [])
             if m.role == "user" and str(m.content).startswith("Your last reply wrote")]
    return s, offered, notes, nudges, rows, ws


def _not_done(s, name: str) -> None:
    assert s.status.value == "failed" and s.outcome != "completed"
    assert "<tool_call>" not in (s.summary or "") and "arg_key" not in (s.summary or "")
    assert f"'{name}'" in s.summary and "nothing ran" in s.summary


# --------------------------------------------------------------------------- #
# (a) the runs the defect was seen on
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("written", [JSON_TAG, PROSE_THEN_CALL])
def test_A_a_call_to_shell_the_run_does_not_have_is_sent_back_then_ends_not_done(tmp_path, written):
    s, offered, notes, nudges, rows, ws = _helper(tmp_path, [written, written, "never reached"])
    assert "shell" not in offered[0] and "process_start" in offered[0]
    assert len(offered) == 2  # told once; the same again ends it
    assert notes == [
        "Your last reply wrote a call to 'shell' as text, so nothing ran. 'shell' is not one of your "
        "tools; for that job call process_start yourself."
    ]
    _not_done(s, "shell")
    assert s.summary == SHELL_ENDED
    assert rows == [] and not (ws / "made.txt").exists()
    assert [(n["kind"], n["tool"], n["offered"]) for n in nudges] == [("text_tool_call", "shell", False)]


def test_A_sent_back_then_the_real_tool_really_finishes(tmp_path):
    s, offered, notes, _, rows, _ = _helper(tmp_path, [JSON_TAG, PROC, DONE])
    assert s.status.value == "completed" and s.summary == DONE
    assert rows == [("process_start", True)] and len(notes) == 1


def test_B_glms_edit_names_no_tool_of_any_run_and_ends_by_name(tmp_path):
    s, offered, notes, _, rows, _ = _helper(tmp_path, [GLM_EDIT, GLM_EDIT, "never reached"])
    assert "edit" not in offered[0]
    assert len(notes) == 1 and notes[0].startswith("Your last reply wrote a call to 'edit' as text, so nothing ran.")
    # Its own tools for that job (the lead's gate kept apply_patch).
    assert "apply_patch" in notes[0]
    _not_done(s, "edit")
    assert rows == []


def test_D_an_offered_tool_written_twice_in_a_row_ends_not_done(tmp_path):
    s, offered, notes, _, rows, ws = _helper(tmp_path, [JSON_TAG, JSON_TAG, "never reached"], extra=("shell",))
    assert "shell" in offered[0]
    assert notes == [M.TEXT_TOOL_CALL_NUDGE]  # today's note for an offered tool
    _not_done(s, "shell")
    assert rows == [] and not (ws / "made.txt").exists()


def test_E_after_real_work_a_written_call_still_ends_not_done(tmp_path):
    s, _, notes, _, rows, _ = _helper(tmp_path, [LIST, JSON_TAG, JSON_TAG, "never reached"])
    _not_done(s, "shell")
    assert rows == [("list_files", True)] and len(notes) == 1


def test_the_two_a_run_are_shared_by_both_kinds_of_note(tmp_path):
    s, offered, notes, nudges, rows, _ = _helper(
        tmp_path, [JSON_TAG, LIST, '<tool_call>\n{"name": "list_files", "arguments": {}}\n</tool_call>',
                   LIST, JSON_TAG, "never reached"])
    assert len(offered) == 5 and len(nudges) == 2
    assert [n["offered"] for n in nudges] == [False, True]
    _not_done(s, "shell")
    assert rows == [("list_files", True), ("list_files", True)]


def test_the_note_arms_nothing_a_real_call_to_the_tool_is_refused_and_recorded(tmp_path):
    """The roster is the contract: after the note the model calls ``shell``
    for real, and it is refused exactly as before (recorded, nothing ran)."""
    s, offered, _, _, rows, ws = _helper(tmp_path, [JSON_TAG, REAL_SHELL, DONE])
    assert all("shell" not in o for o in offered)
    assert rows == [("shell", False)]
    assert not (ws / "made.txt").exists()


# --------------------------------------------------------------------------- #
# how the ending reads to the lead, the helper card and the decomposed lane
# --------------------------------------------------------------------------- #


def test_the_lead_is_told_the_helper_did_not_finish_and_the_card_says_failed(tmp_path):
    s, *_ = _helper(tmp_path, [JSON_TAG, JSON_TAG])
    ok, report, _outcome, error = settled_hand_off(s, SimpleNamespace(result=s.summary, state=None), "builder")
    assert ok is False and SHELL_ENDED in error and "<tool_call>" not in error + report
    frames: list = []
    card = HelperCall(call_id="c1", agent="builder", task="do the piece", emit=lambda _e, f: frames.append(f))
    card.finish(SimpleNamespace(ok=ok, output=report, error=error, data={"child_session_id": s.id}))
    assert card.state == "failed" and "nothing ran" in frames[-1]["result"]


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
    assert "<tool_call>" not in step.output and "'shell'" in step.output and "nothing ran" in step.output


# --------------------------------------------------------------------------- #
# (a) what is NOT a written call: a report that quotes or explains it
# --------------------------------------------------------------------------- #


OFFERED = {"process_start", "read_file", "list_files", "apply_patch"}


@pytest.mark.parametrize(
    "text",
    [
        # A fence in the middle of prose: a quotation.
        "The helper wrote:\n```\n" + JSON_TAG + "\n```\nso the parser now reads that shape. All done.",
        # ...even one that quotes a call cut off inside its tag.
        "It stopped here:\n```\n<tool_call>shell<arg_key>command</arg_key>\n```\nso I ran it myself. Done.",
        # Inline code.
        "It replied with `" + JSON_TAG.replace("\n", " ") + "` and nothing ran; fixed.",
        # Naming the tags in a sentence.
        "Local models write <tool_call> tags or <function=...> blocks; the reader handles both.",
        "The model wrote <tool_call> and stopped.",
        # A bare tag the report goes on after.
        JSON_TAG + "\nThat is the shape it wrote; the fix reads it now.",
        # A JSON blob naming a tool the run does not have (only an OFFERED
        # tool's JSON blob is read, as before).
        'The config holds {"name": "shell", "arguments": {}} as an example.',
        DONE,
        "",
    ],
)
def test_a_report_that_quotes_or_explains_the_markup_is_its_answer(text):
    assert M.written_call(text, OFFERED) is None


@pytest.mark.parametrize(
    "text, name",
    [
        (JSON_TAG, "shell"),
        (PROSE_THEN_CALL, "shell"),
        (GLM_EDIT, "edit"),
        ('<function_calls>\n<invoke name="bash">\n<parameter name="command">ls</parameter>\n</invoke>\n</function_calls>',
         "bash"),
        ("<function=shell>\n<parameter=command>ls</parameter>\n</function>", "shell"),
        # One fence that ENDS the reply: the model's own call.
        ("Checking:\n```xml\n" + JSON_TAG + "\n```", "shell"),
        # An unclosed call the reply stops inside.
        ('<tool_call>\n{"name": "shell", "arguments": {"command": "ls"', "shell"),
    ],
)
def test_a_call_the_model_meant_to_make_to_a_tool_it_does_not_have_is_read(text, name):
    call = M.written_call(text, OFFERED)
    assert call is not None and call.name == name and call.offered is False


def test_a_report_quoting_the_markup_ends_the_run_completed_as_its_answer(tmp_path):
    quoted = "The helper wrote:\n```\n" + JSON_TAG + "\n```\nso the parser now reads that shape. All done."
    s, offered, notes, nudges, rows, _ = _helper(tmp_path, [quoted, "never reached"])
    assert len(offered) == 1 and not notes and not nudges
    assert s.status.value == "completed" and s.summary == quoted


def test_the_note_names_the_runs_own_tools_for_the_job_or_says_it_is_not_one_of_them():
    assert M.same_job_tools("shell", {"process_start", "read_file"}) == ["process_start"]
    assert M.same_job_tools("Bash", {"process_start", "shell"}) == ["process_start", "shell"]
    assert M.same_job_tools("edit", {"edit_file", "apply_patch"}) == ["apply_patch", "edit_file"]
    assert M.same_job_tools("send_invoice", {"process_start"}) == []
    note = M.unoffered_call_note("send_invoice", {"process_start"})
    assert "'send_invoice' is not one of your tools" in note and "nothing ran" in note
    assert M.is_text_call_note(note) and M.is_text_call_note(M.TEXT_TOOL_CALL_NUDGE)


# --------------------------------------------------------------------------- #
# (c) a worker gets the real coding set for its own model
# --------------------------------------------------------------------------- #


def _codex_lead(p, **kw):
    return M.build(registry=p.registry, permissions=p.permissions, requested="gpt", provider="codex-cli",
                   model="gpt-demo", stream=True, lead=True, ask_user=True, **kw)


def _generic(p, **kw) -> set[str]:
    return set(M.plan_tools(p.registry, p.permissions, D.DIALECTS["generic"], family="gpt", stream=True,
                            ask_user=True, **kw).gate)


def test_c_a_codex_named_leads_workers_get_shell_and_the_single_file_editors(tmp_path):
    p = build_platform(str(tmp_path / "home"))
    t = _codex_lead(p)
    assert t.full_plan is not None and "shell" not in t.full_plan.gate  # the dialect's hiding
    assert {"shell", "edit_file", "write_file", "multi_edit", "process_start"} <= set(t.worker_gate)
    # Exactly the whole set in Jarvis's names: nothing the full plan did not consider.
    assert set(t.worker_gate) == _generic(p)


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
    withheld = _generic(p) - _generic(p, **flag)
    assert withheld, flag
    t = _codex_lead(p, **flag)
    if t.worker_gate is not None:
        assert not set(t.worker_gate) & withheld, sorted(set(t.worker_gate) & withheld)


def test_c_a_tool_the_permission_table_denies_is_not_handed_to_the_workers(tmp_path, monkeypatch):
    p = build_platform(str(tmp_path / "home"))
    monkeypatch.setitem(p.permissions._base, "shell", "deny")
    t = _codex_lead(p)
    assert "shell" not in set(t.worker_gate) and "edit_file" in set(t.worker_gate)


async def test_c_end_to_end_the_worker_under_a_codex_named_lead_holds_shell_and_the_reviewer_only_reads(tmp_path,
                                                                                                       monkeypatch):
    from tests import test_session_team_v1403 as TT

    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_bytes(b"X = 1\n")
    w = TT.wire(p, monkeypatch, ws)
    TT.members(p)
    w.main = [TT.piece("p1", "Set X to 2 in app.py and say what you changed."),
              "The worker set X to 2.", TT.answer_note(w)]
    w.worker = [TT.write_x(2), "Changed app.py: X = 2. No tests named."]
    await TT.stream(p, TT.body(ws), harness="gpt")
    lead = TT.lead_calls(w)[0]
    assert "shell" not in lead["tools"] and not set(lead["tools"]) & TT.CHANGERS
    (first, *_rest) = TT.worker_calls(w)
    assert {"shell", "edit_file", "write_file"} <= set(first["tools"])
    reviews = TT.reviewer_calls(w)
    assert reviews, "the reviewer never ran"
    assert not set(reviews[0]["tools"]) & TT.CHANGERS  # a read-only helper stays read-only
    assert TT.app_text(ws) == "X = 2\n"
