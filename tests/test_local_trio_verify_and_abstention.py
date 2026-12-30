"""Offline tests for:
  1. Standalone finish-time cross-model diff critic (`config.finish_diff_review`)
     on solo Build coding turns without enabling `team_first`;
  2. Pre-completion post-edit verification freshness gate (`until_done` bounce +
     `OUTCOME_WITH_FAILURES` ledger derivation when code edits follow the last
     test/checker run without re-verification);
  3. Structural workspace-file grounding gate in `until_done` + ledger-derived
     `OUTCOME_NEEDS_YOU` abstention via `ask_user` (refusing lazy pre-grounding
     abstention and never inferring `needs_you` from closing prose).
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis.agents.orchestrator import Orchestrator
from iron_jarvis.agents.outcome import (
    OUTCOME_COMPLETED,
    OUTCOME_NEEDS_YOU,
    OUTCOME_WITH_FAILURES,
    session_result,
)
from iron_jarvis.core.models import AgentType, SessionStatus
from iron_jarvis.daemon import until_done as UD
from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.chat_turn import run_chat_turn
from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody
from iron_jarvis.harness import sessions as build_sessions
from iron_jarvis.harness.session_tools import GROUND_FIRST_REFUSAL, NOBODY_TO_ASK
from iron_jarvis.personas import BUILTIN_PERSONAS
from iron_jarvis.platform import build_platform
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse, ToolCall


class _ScriptedModel(LLMAdapter):
    def __init__(self, provider: str, model: str, moves: list[Any], calls_log: list[dict[str, Any]]):
        self.provider = provider
        self.model = model
        self.moves = list(moves)
        self.calls_log = calls_log

    def capabilities(self):
        return {"tool_use": True, "vision": True}

    async def complete(self, *, system, messages, tools, **kw):
        final = None
        async for frame in self.stream(system=system, messages=messages, tools=tools, **kw):
            if frame["type"] == "final":
                final = frame["response"]
        return final

    async def stream(self, *, system, messages, tools, **kw):
        self.calls_log.append({
            "provider": self.provider,
            "model": self.model,
            "system": system,
            "messages": list(messages or []),
            "tools": [t["name"] for t in (tools or [])],
        })
        move = self.moves.pop(0) if self.moves else "Done."
        if callable(move):
            move = move(self.calls_log[-1])
        usage = {"input_tokens": 12, "output_tokens": 6}
        if isinstance(move, LLMResponse):
            resp = move
        elif isinstance(move, str):
            resp = LLMResponse(text=move, usage=usage)
        else:
            resp = LLMResponse(text="", tool_calls=list(move), finish_reason="tool_use", usage=usage)
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {"type": "final", "response": resp}


@pytest.mark.asyncio
async def test_standalone_finish_diff_critic_runs_without_team_first_and_drives_fix(
    tmp_path: Path, monkeypatch
):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    # Configure local custom server with coder=deepseek-v4.1-flash and critic=glm-5.3-flash,
    # keeping team_first=False (solo coding mode).
    platform.config.team_first = False
    platform.config.finish_diff_review = True
    platform.config.custom_base_url = "http://127.0.0.1:8000/v1"
    platform.config.model_roles = {"review": "custom:glm-5.3-flash"}

    calls_log: list[dict[str, Any]] = []
    coder_moves: list[Any] = [
        # Round 1: coder makes an edit with an off-by-one bug.
        [ToolCall(id="e1", name="Edit", arguments={
            "file_path": "calc.py",
            "old_string": "return a - b",
            "new_string": "return a + b + 1",
        })],
        # Round 2: coder tries to finish -> triggers FinishCheck + 1-call glm-5.3-flash diff critic.
        "Updated add() in calc.py.",
        # Round 3: coder receives FinishCheck note containing R1 finding from glm-5.3-flash and fixes it!
        [ToolCall(id="e2", name="Edit", arguments={
            "file_path": "calc.py",
            "old_string": "return a + b + 1",
            "new_string": "return a + b",
        })],
        # Round 4: coder answers the finding cleanly.
        "1. met: fixed add(a, b)\nR1 fixed\nRemoved the stray + 1 after review.",
    ]
    critic_moves: list[Any] = [
        "R1. calc.py:2 — add() adds an extra + 1 — return a + b without + 1\nVERDICT: changes needed"
    ]

    def _factory(model=None):
        mid = str(model or "deepseek-v4.1-flash")
        if "glm-5.3-flash" in mid:
            return _ScriptedModel("custom", mid, critic_moves, calls_log)
        return _ScriptedModel("custom", mid, coder_moves, calls_log)

    platform.providers.register("custom", _factory)
    monkeypatch.setattr(platform.providers, "available", lambda name: name == "custom")

    sid = "build:solo-diff-critic"
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content="Fix add(a, b) in calc.py so it returns a + b")],
        provider="custom",
        model="deepseek-v4.1-flash",
        turn_id="turn_diff_critic_1",
        workspace_dir=str(ws),
        approval_mode="yolo",
    )
    res = await run_chat_turn(
        platform,
        BUILTIN_PERSONAS,
        body,
        harness=True,
        session_id=sid,
        round_budget=30,
        stay_in_chat=True,
    )

    # Critic ran exactly once, with NO tools (diff-only inspection), on glm-5.3-flash!
    critic_calls = [c for c in calls_log if c["model"] == "glm-5.3-flash"]
    assert len(critic_calls) == 1
    assert critic_calls[0]["tools"] == []
    assert "return a + b + 1" in critic_calls[0]["messages"][0].content
    # Coder saw R1 and repaired calc.py before completing!
    assert (ws / "calc.py").read_text(encoding="utf-8") == "def add(a, b):\n    return a + b\n"
    assert res["finish"]["review"]["state"] == "done"
    assert res["finish"]["review"]["verdict"] == "changes_needed"


@pytest.mark.asyncio
async def test_post_edit_verification_gate_bounces_stale_edit_and_marks_unverified_part_failed(
    tmp_path: Path, monkeypatch
):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    platform.config.require_post_edit_verify = True
    platform.config.capability_search = False
    platform.config.capability_route = False
    platform.config.capability_look_first = False

    # Case A: Agent edits code, tries to stop -> until_done bounces it -> agent re-reads/verifies -> COMPLETED!
    calls_a: list[dict[str, Any]] = []
    moves_a: list[Any] = [
        [ToolCall(id="w1", name="write_file", arguments={"path": "mod.py", "content": "X = 42\n"})],
        "Wrote mod.py.",  # premature completion before post-edit verification!
        [ToolCall(id="r1", name="read_file", arguments={"path": "mod.py"})],
        "Verified mod.py contains X = 42.",
    ]
    platform.config.custom_model = "deepseek-v4.1-flash"
    platform.providers.register(
        "custom", lambda model=None: _ScriptedModel("custom", "deepseek-v4.1-flash", moves_a, calls_a)
    )
    monkeypatch.setattr(platform.providers, "available", lambda name: name == "custom")
    orch = Orchestrator(platform)

    sess_ok = await orch.run("Create mod.py with X = 42", AgentType.BUILDER, provider="custom")
    assert sess_ok.status == SessionStatus.COMPLETED
    res_ok = session_result(platform.engine, sess_ok.id, config=platform.config)
    assert res_ok["outcome"] == OUTCOME_COMPLETED
    assert len(calls_a) == 4, "until_done must bounce premature unverified edit for post-edit verification"

    # Case B: Agent edits code and stubbornly refuses to verify until until_done gives up ->
    # ledger derives OUTCOME_WITH_FAILURES ("Part failed"), NEVER OUTCOME_COMPLETED!
    calls_b: list[dict[str, Any]] = []
    moves_b: list[Any] = [
        [ToolCall(id="w1", name="write_file", arguments={"path": "unverified.py", "content": "Y = 1\n"})],
        "Done without checking.",
        "Still claiming done without checking.",
        "Still claiming done without checking.",
    ]
    platform.providers.register(
        "custom", lambda model=None: _ScriptedModel("custom", "deepseek-v4.1-flash", moves_b, calls_b)
    )
    sess_bad = await orch.run("Create unverified.py", AgentType.BUILDER, provider="custom")
    res_bad = session_result(platform.engine, sess_bad.id, config=platform.config)
    assert res_bad.get("unverified_edits") == 1
    assert res_bad["outcome"] == OUTCOME_WITH_FAILURES


def test_until_done_bounces_ungrounded_workspace_file_claims(tmp_path: Path):
    from types import SimpleNamespace

    ws = tmp_path / "client_docs"
    ws.mkdir()
    (ws / "invoice_2026.txt").write_text("Total due: $4,812.50\n", encoding="utf-8")
    strict_cfg = SimpleNamespace(strict_abstention=True)

    # 0. Opt-in preservation: when strict_abstention is False, default turns stay untouched.
    facts_default = UD.Facts(
        reply="According to invoice_2026.txt, the total due is $5,000.00.",
        tools_used=[],
        armed={"read_file", "list_files"},
        request="What is the total due in invoice_2026.txt?",
        workspace=ws,
        config=SimpleNamespace(strict_abstention=False),
    )
    assert not any(p.key.startswith("ungrounded_file:") for p in UD.find_problems(facts_default))

    # 1. Under strict_abstention=True: zero reader calls while answering about existing invoice_2026.txt -> bounced!
    facts_ungrounded = UD.Facts(
        reply="According to invoice_2026.txt, the total due is $5,000.00.",
        tools_used=[],
        armed={"read_file", "list_files"},
        request="What is the total due in invoice_2026.txt?",
        workspace=ws,
        config=strict_cfg,
    )
    probs = UD.find_problems(facts_ungrounded)
    assert any(p.key == "ungrounded_file:invoice_2026.txt" for p in probs)

    # 2. Once read_file ran in tools_used -> grounded, zero ungrounded_file problem!
    facts_grounded = UD.Facts(
        reply="According to invoice_2026.txt, the total due is $4,812.50.",
        tools_used=["read_file"],
        armed={"read_file", "list_files"},
        request="What is the total due in invoice_2026.txt?",
        workspace=ws,
        config=strict_cfg,
    )
    assert not any(p.key.startswith("ungrounded_file:") for p in UD.find_problems(facts_grounded))

    # 3. Output deliverable written in the same turn is never mistaken for an unread source file.
    (ws / "RESULT.md").write_text("Summary\n", encoding="utf-8")
    facts_written = UD.Facts(
        reply="Saved RESULT.md.",
        tools_used=["write_file"],
        armed={"read_file", "write_file"},
        request="Write RESULT.md",
        written=[str(ws / "RESULT.md")],
        workspace=ws,
        config=strict_cfg,
    )
    assert not any(p.key.startswith("ungrounded_file:") for p in UD.find_problems(facts_written))


@pytest.mark.asyncio
async def test_strict_abstention_requires_grounding_call_first_and_derives_needs_you_from_ledger(
    tmp_path: Path, monkeypatch
):
    platform = build_platform(str(tmp_path / "home"), defer_mcp=True)
    platform.config.strict_abstention = True
    platform.config.capability_search = False
    platform.config.capability_route = False
    platform.config.capability_look_first = False

    calls: list[dict[str, Any]] = []
    seen_tool_outputs: list[str] = []

    def _step2_after_lazy_ask(call_rec: dict[str, Any]):
        tool_msgs = [m for m in call_rec["messages"] if m.role == "tool"]
        seen_tool_outputs.append(tool_msgs[-1].content)
        # Model obeys GROUND_FIRST_REFUSAL and runs list_files to check the workspace.
        return [ToolCall(id="g1", name="list_files", arguments={})]

    def _step3_grounded_abstain(call_rec: dict[str, Any]):
        # Workspace is empty — required client tax file is genuinely absent, so abstain via ask_user!
        return [ToolCall(id="a2", name="ask_user", arguments={
            "question": "Please provide client_w2_2026.pdf — it is not in the workspace."
        })]

    def _step4_finish(call_rec: dict[str, Any]):
        tool_msgs = [m for m in call_rec["messages"] if m.role == "tool"]
        seen_tool_outputs.append(tool_msgs[-1].content)
        return "Stopped because client_w2_2026.pdf is missing from the workspace."

    moves: list[Any] = [
        # Step 1: lazy abstention BEFORE any grounding call -> must be refused with GROUND_FIRST_REFUSAL!
        [ToolCall(id="a1", name="ask_user", arguments={"question": "What is on the W-2?"})],
        _step2_after_lazy_ask,
        _step3_grounded_abstain,
        _step4_finish,
    ]
    platform.config.custom_model = "qwen4-35b-a3b"
    platform.providers.register(
        "custom", lambda model=None: _ScriptedModel("custom", "qwen4-35b-a3b", moves, calls)
    )
    monkeypatch.setattr(platform.providers, "available", lambda name: name == "custom")
    orch = Orchestrator(platform)

    sess = await orch.run(
        "Extract Box 1 wages from the client's 2026 W-2",
        AgentType.BUILDER,
        provider="custom",
    )
    # 1st ask_user (before grounding) was refused with GROUND_FIRST_REFUSAL;
    # 2nd ask_user (after list_files grounding) recorded NOBODY_TO_ASK -> ledger outcome == OUTCOME_NEEDS_YOU!
    assert GROUND_FIRST_REFUSAL in seen_tool_outputs[0]
    assert NOBODY_TO_ASK[:24] in seen_tool_outputs[1]
    res = session_result(platform.engine, sess.id, config=platform.config)
    assert res.get("abstained_asks") == 1
    assert res["outcome"] == OUTCOME_NEEDS_YOU

    # Anti-prose check: closing prose saying "Needs you / Blocked:" WITHOUT a ledgered ask_user
    # call NEVER produces OUTCOME_NEEDS_YOU!
    prose_moves: list[Any] = [
        [ToolCall(id="g_only", name="list_files", arguments={})],
        "Blocked: Needs you to upload the file.",
    ]
    platform.providers.register(
        "custom", lambda model=None: _ScriptedModel("custom", "qwen4-35b-a3b", prose_moves, [])
    )
    sess_prose = await orch.run(
        "Check folder",
        AgentType.BUILDER,
        provider="custom",
    )
    res_prose = session_result(platform.engine, sess_prose.id, config=platform.config)
    assert res_prose["outcome"] == OUTCOME_COMPLETED
