"""v1.805.0 — Iron Jarvis Native Swarm Stage 2 End-to-End Integration Wiring.

Falsifiable end-to-end tests pinning all 4 Stage 2 integration pillars across
the real FastAPI app, real ``ToolRegistry``, real ``StreamScheduler``, real
``FleetRegistry``, real git worktrees, and BOTH chat lanes
(``daemon/chat_turn.py`` POST and ``daemon/routes/chat.py`` stream):

1. Team mode persistence & routes (``POST /build/sessions``, ``PATCH /build/sessions/{id}``,
   ``PUT /build/folders/team``, ``has_swarm`` on ``BuildSessionView``).
2. ``seats_from_team`` real ``endpoint_key``, ``effective_max_streams`` (32 / 4 / 1 / cloud),
   ``backpressure_cap``, strict ``local_only`` (accepts local, refuses cloud), and ``mock`` refusal.
3. Real persistent ``swarm_runtime.py`` worker execution (author in isolated worktree vs
   read-only reviewer, ``ToolRegistry`` ``allowed_names`` + folder deny + low trust, sticky
   llama.cpp ``slot_id`` + ``coding_sampling_defaults``, persistent ``worker.history`` across
   wakeups, honest board tokens/cache/steps, and session ``AgentRun`` ledger billing).
4. BOTH chat lanes (``run_chat_turn`` & ``stream_chat_turn``) end-to-end Swarm execution
   (``SWARM_LEAD_TOOLS``, ``# Swarm mode`` brief, peer-to-peer ``doer <-> reviewer`` bounce,
   ``swarm_merge``, SSE ``swarm`` frames, ``FinishCheck`` skipping duplicate standard
   ``delegate(role="review")`` after Swarm review approval, Lead + Worker serialization on
   1-stream local servers, parallel execution on multi-stream servers, guaranteed ``close()``
   on completion/error/cancel, and ``shutdown_active_swarms`` drain).
5. ``GET /build/sessions/{thread_id}/swarm`` (404 missing, 200 inactive empty, 200 live with
   ``StreamScheduler`` stats & ``?after=``, 200 persisted historical & ``?turn_id=``) +
   phone census membership.
6. Byte-identical ZERO regression for Solo & Standard Team turns on BOTH lanes.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.chat_stream import stream_chat_turn
from iron_jarvis.daemon.chat_turn import run_chat_turn
from iron_jarvis.daemon.schemas import ChatBody, ChatMessageBody
from iron_jarvis.fleet.adapter import adapter_for
from iron_jarvis.fleet.models import FleetNode, NodeMetrics, NodeSnapshot
from iron_jarvis.iron_proxy.pin import AccountPin, current as current_pin, reset_pin, set_pin
from iron_jarvis.harness import swarm as SW
from iron_jarvis.harness import swarm_runtime as SR
from iron_jarvis.harness import team as T
from iron_jarvis.harness.swarm_board import SwarmBoard
from iron_jarvis.harness.swarm_tools import SWARM_LEAD_TOOLS
from iron_jarvis.personas.builtins import BUILTIN_PERSONAS
from iron_jarvis.phone.census import ALLOWED as PHONE_ALLOWED
from iron_jarvis.platform import build_platform
from iron_jarvis.providers import egress as _egress
from iron_jarvis.providers import router as router_mod
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse, ToolCall
from iron_jarvis.providers.stream_scheduler import (
    get_stream_scheduler,
    normalize_endpoint_key,
    reset_stream_scheduler_for_tests,
)

pytestmark = [pytest.mark.usefixtures("no_network"), pytest.mark.timeout(180)]


@pytest.fixture(autouse=True)
def _reset_scheduler():
    reset_stream_scheduler_for_tests()
    yield
    reset_stream_scheduler_for_tests()


def _init_git_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    (path / "app.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
    for args in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "test@example.invalid"],
        ["git", "config", "user.name", "Swarm Test"],
        ["git", "add", "."],
        ["git", "commit", "-m", "init"],
    ):
        cp = subprocess.run(args, cwd=str(path), capture_output=True, text=True, check=False)
        assert cp.returncode == 0, (args, cp.stdout, cp.stderr)
    return path


def _parse_sse_chunks(chunks: list[str]) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for raw in chunks:
        for block in raw.split("\n\n"):
            ev = ""
            data_lines: list[str] = []
            for line in block.splitlines():
                if line.startswith("event:"):
                    ev = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data_lines.append(line.split(":", 1)[1].strip())
            if ev and data_lines:
                try:
                    events.append((ev, json.loads("\n".join(data_lines))))
                except json.JSONDecodeError:
                    pass
    return events


def _register_team_members(platform: Any) -> None:
    reg = platform.agents_registry
    reg.register(
        "coder",
        "You write code.",
        [],
        description="local coder",
        provider="fleet-studio",
        model="deepseek-r1",
        roles=["code", "test", "read"],
    )
    reg.register(
        "glmbox",
        "You write code fast.",
        [],
        description="glm coder",
        provider="fleet-glm",
        model="glm-5",
        roles=["code", "test", "read"],
    )
    reg.register(
        "rev",
        "You review changes.",
        [],
        description="reviewer",
        provider="codex-cli",
        model="gpt-6-astra",
        roles=["review"],
    )
    reg.register(
        "localrev",
        "You review locally.",
        [],
        description="local reviewer",
        provider="ollama",
        model="qwen3:8b",
        roles=["review"],
    )


# --------------------------------------------------------------------------- #
# Pillar 1: seats_from_team real max_streams, backpressure, local_only & mock
# --------------------------------------------------------------------------- #


def test_seats_from_team_resolves_real_max_streams_and_backpressure(tmp_path):
    p = build_platform(str(tmp_path / "home"))
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.providers.configure_local(
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="qwen3:8b",
        custom_base_url="",
        custom_model="",
    )

    studio = FleetNode(
        id="studio",
        label="Mac Studio DeepSeek",
        base_url="http://studio.local:8080/v1",
        kind="llamacpp",
        default_model="deepseek-r1",
        max_streams=32,
    )
    glm = FleetNode(
        id="glm",
        label="GLM Box",
        base_url="http://glm.local:8000/v1",
        kind="vllm",
        default_model="glm-5",
        model_streams={"glm-5": 4},
    )
    ollama_node = FleetNode(
        id="ollama",
        label="Local GPU",
        base_url="http://127.0.0.1:11434",
        kind="ollama",
        default_model="qwen3:8b",
    )
    nodes = {"studio": studio, "glm": glm, "ollama": ollama_node}
    snapshots: dict[str, NodeSnapshot] = {}

    class _FakeFleet:
        def get(self, node_id: str):
            return nodes.get(node_id)

    class _FakeSampler:
        def latest(self, node_id: str):
            return snapshots.get(node_id)

    p.fleet = _FakeFleet()
    p.fleet_sampler = _FakeSampler()
    p.providers.register("fleet-studio", lambda model=None: adapter_for(studio, model=model))
    p.providers.register("fleet-glm", lambda model=None: adapter_for(glm, model=model))
    _register_team_members(p)

    # Full multi-tier capacity: Lead (ollama=1), DeepSeek (32), GLM (4), Cloud reviewer (4).
    team = T.SessionTeam(workers=("coder", "glmbox"), reviewer="rev", mode="swarm")
    seats = SW.seats_from_team(p, team, lead_provider="ollama", lead_model="qwen3:8b", local_only=False)
    by_id = {s.seat_id: s for s in seats}

    assert by_id["lead"].max_streams == 1
    assert by_id["lead"].endpoint_key == normalize_endpoint_key("http://127.0.0.1:11434")
    assert by_id["lead"].on_this_network is True

    assert by_id["worker:coder"].max_streams == 32
    assert by_id["worker:coder"].endpoint_key == normalize_endpoint_key("http://studio.local:8080/v1")
    assert by_id["worker:coder"].on_this_network is True

    assert by_id["worker:glmbox"].max_streams == 4
    assert by_id["worker:glmbox"].endpoint_key == normalize_endpoint_key("http://glm.local:8000/v1")
    assert by_id["worker:glmbox"].on_this_network is True

    assert by_id["reviewer:rev"].max_streams == 4
    assert by_id["reviewer:rev"].endpoint_key == "codex-cli:gpt-6-astra"
    assert by_id["reviewer:rev"].on_this_network is False

    # Backpressure reduces 32 streams under high KV cache usage without dropping below 1.
    snapshots["studio"] = NodeSnapshot(
        node=studio,
        reachable=True,
        metrics=NodeMetrics(kv_cache_usage=0.90, requests_waiting=0),
    )
    seats_bp = SW.seats_from_team(p, team, lead_provider="ollama", lead_model="qwen3:8b", local_only=False)
    studio_bp = {s.seat_id: s for s in seats_bp}["worker:coder"]
    assert 1 <= studio_bp.max_streams < 32

    # Local only ACCEPTS all-local team and REFUSES cloud reviewer.
    local_team = T.SessionTeam(workers=("coder",), reviewer="localrev", mode="swarm")
    local_seats = SW.seats_from_team(p, local_team, lead_provider="ollama", lead_model="qwen3:8b", local_only=True)
    assert all(s.on_this_network for s in local_seats)

    with pytest.raises(SW.SwarmRefused, match="Local only"):
        SW.seats_from_team(p, team, lead_provider="ollama", lead_model="qwen3:8b", local_only=True)

    # Demo model (`mock`) is refused as lead.
    with pytest.raises(SW.SwarmRefused, match="demo model"):
        SW.seats_from_team(p, local_team, lead_provider="mock", lead_model="mock", local_only=False)


# --------------------------------------------------------------------------- #
# Pillar 1B: Real persistent swarm_runtime.py worker step execution
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_worker_step_runner_enforces_worktree_readonly_slot_id_history_and_ledger(tmp_path):
    p = build_platform(str(tmp_path / "home"))
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    repo = _init_git_repo(tmp_path / "repo")
    worker_ws = tmp_path / "wt-doer"
    worker_ws.mkdir()
    (worker_ws / "target.py").write_text("X = 1\n", encoding="utf-8", newline="\n")

    seen_calls: list[dict[str, Any]] = []

    async def fake_complete(
        *,
        messages,
        system="",
        tools=None,
        provider=None,
        model=None,
        task_class="",
        sampling=None,
        slot_id=None,
        think=None,
        **kw,
    ):
        call_idx = len(seen_calls)
        seen_calls.append(
            {
                "provider": provider,
                "model": model,
                "tools": [t["name"] for t in (tools or [])],
                "sampling": sampling,
                "slot_id": slot_id,
                "think": think,
                "messages_len": len(messages),
                "system": system,
            }
        )
        # Step 1 (doer): call write_file to edit target.py, then return text.
        if provider == "fleet-studio":
            if call_idx == 0:
                return SimpleNamespace(
                    provider=provider,
                    model=model,
                    response=LLMResponse(
                        text="",
                        tool_calls=[
                            ToolCall(
                                id="c1",
                                name="write_file",
                                arguments={"path": "target.py", "content": "X = 42\n"},
                            )
                        ],
                        usage={"input_tokens": 100, "output_tokens": 25, "cache_read_input_tokens": 50},
                    ),
                )
            if call_idx == 1:
                return SimpleNamespace(
                    provider=provider,
                    model=model,
                    response=LLMResponse(
                        text="@rev-1 Please inspect target.py",
                        usage={"input_tokens": 120, "output_tokens": 20, "cache_read_input_tokens": 90},
                    ),
                )
            # Wakeup #2 (persisted history check!):
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="@coordinator [done] Fixed after review.",
                    usage={"input_tokens": 140, "output_tokens": 15, "cache_read_input_tokens": 120},
                ),
            )
        # Reviewer attempt: tries to call write_file (MUST BE REFUSED by ToolRegistry!) and read_file (ALLOWED)
        if call_idx == 3:
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="r1",
                            name="write_file",
                            arguments={"path": "app.py", "content": "HACKED\n"},
                        ),
                        ToolCall(
                            id="r2",
                            name="read_file",
                            arguments={"path": "app.py"},
                        ),
                    ],
                    usage={"input_tokens": 80, "output_tokens": 18},
                ),
            )
        return SimpleNamespace(
            provider=provider,
            model=model,
            response=LLMResponse(
                text="@coordinator [done] Review approved.",
                usage={"input_tokens": 95, "output_tokens": 12},
            ),
        )

    p.router.complete = fake_complete
    parent_ctx = SimpleNamespace(session_id="build:t-wire-1", project_id=None)

    runner = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-wire-1",
        turn_id="turn-wire-1",
        parent_ctx=parent_ctx,
        worker_tools=("read_file", "write_file", "edit_file", "glob", "grep", "list_files"),
        overrides={"read_file": "allow", "write_file": "allow"},
        armed_grant={"read_file", "write_file"},
        card_grants=set(),
        approval_mode="ask_first",
        low_trust_fn=lambda: False,
        local_only=False,
        stream_lane=True,
    )

    board = SwarmBoard(p.config.home, "t-wire-1", "turn-wire-1")
    doer_seat = SW.ModelSeat(
        seat_id="worker:coder",
        role_kind="worker",
        member_name="coder",
        provider="fleet-studio",
        model="qwen3-coder",
        label="Qwen3 Coder",
        on_this_network=True,
        endpoint_key="http://studio.local:8080",
        max_streams=32,
    )
    rev_seat = SW.ModelSeat(
        seat_id="reviewer:rev",
        role_kind="reviewer",
        member_name="rev",
        provider="codex-cli",
        model="gpt-6-astra",
        label="Codex",
        on_this_network=False,
        endpoint_key="codex-cli:gpt-6-astra",
        max_streams=4,
    )

    # Wakeup 1 for author doer-1 with sticky slot_id=7.
    req1 = SW.WorkerStepRequest(
        worker_name="doer-1",
        swarm_role="doer",
        seat=doer_seat,
        workspace=worker_ws,
        worktree_branch="ij/swarm/turn-wire-1/doer-1",
        brief="Update X to 42",
        inbox=[{"seq": 1, "time": "10:00:00", "agent": "coordinator", "text": "@doer-1 Update X to 42"}],
        history=[],
        step_index=1,
        session_id="swarm-turn-wire-1-doer-1",
        board=board,
        swarm=None,  # type: ignore[arg-type]
        stream_lease=SimpleNamespace(slot_id=7),
    )
    res1 = await runner(req1)
    assert res1.ok is True
    assert (worker_ws / "target.py").read_text(encoding="utf-8") == "X = 42\n"
    assert res1.tokens_in == 220
    assert res1.tokens_out == 45
    assert res1.cache_pct == 75.0
    assert seen_calls[0]["slot_id"] == 7
    assert isinstance(seen_calls[0]["sampling"], dict) and seen_calls[0]["sampling"]
    assert "write_file" in seen_calls[0]["tools"]
    assert "swarm_spawn" not in seen_calls[0]["tools"]
    assert "swarm_post" in seen_calls[0]["tools"]

    # Wakeup 2 for author doer-1 carries persisted history forward.
    req2 = SW.WorkerStepRequest(
        worker_name="doer-1",
        swarm_role="doer",
        seat=doer_seat,
        workspace=worker_ws,
        worktree_branch="ij/swarm/turn-wire-1/doer-1",
        brief="Update X to 42",
        inbox=[{"seq": 3, "time": "10:01:00", "agent": "rev-1", "text": "@doer-1 Confirm done"}],
        history=list(res1.history_delta),
        step_index=2,
        session_id="swarm-turn-wire-1-doer-1",
        board=board,
        swarm=None,  # type: ignore[arg-type]
        stream_lease=SimpleNamespace(slot_id=7),
    )
    res2 = await runner(req2)
    assert res2.ok is True
    assert res2.done is True
    assert seen_calls[2]["messages_len"] > seen_calls[0]["messages_len"]
    assert seen_calls[2]["slot_id"] == 7

    # Reviewer step: MUST NOT receive write_file and attempted write_file call is refused!
    req_rev = SW.WorkerStepRequest(
        worker_name="rev-1",
        swarm_role="reviewer",
        seat=rev_seat,
        workspace=repo,
        worktree_branch="",
        brief="Review app.py read-only",
        inbox=[{"seq": 2, "time": "10:00:30", "agent": "doer-1", "text": "@rev-1 Please review"}],
        history=[],
        step_index=1,
        session_id="swarm-turn-wire-1-rev-1",
        board=board,
        swarm=None,  # type: ignore[arg-type]
        stream_lease=SimpleNamespace(slot_id=0),
    )
    res_rev = await runner(req_rev)
    assert res_rev.ok is True
    assert res_rev.done is True
    assert "write_file" not in seen_calls[3]["tools"]
    assert "read_file" in seen_calls[3]["tools"]
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 1\n"

    # Real usage billed to AgentRun session ledger under thread_id="t-wire-1".
    with session_scope(p.engine) as db:
        rows = list(db.exec(select(AgentRun).where(AgentRun.thread_id == "t-wire-1")).all())
    assert len(rows) == 3
    assert sum(r.input_tokens for r in rows) == 220 + 140 + 175
    assert sum(r.output_tokens for r in rows) == 45 + 15 + 30


# --------------------------------------------------------------------------- #
# Pillar 2: End-to-end Swarm execution across BOTH chat lanes + zero regression
# --------------------------------------------------------------------------- #


class _SwarmScenarioAdapter(LLMAdapter):
    """Scripted provider adapter for end-to-end Swarm tests across both lanes."""

    def __init__(
        self,
        provider: str,
        model: str | None,
        state: SimpleNamespace,
        *,
        node: FleetNode | None = None,
    ) -> None:
        self.provider = provider
        self.model = model or state.default_models[provider]
        self.state = state
        if node is not None:
            self.node = node

    def capabilities(self):
        return {"tool_use": True, "vision": True}

    async def complete(self, *, system, messages, tools, **kw):
        final = None
        async for frame in self.stream(system=system, messages=messages, tools=tools, **kw):
            if frame["type"] == "final":
                final = frame["response"]
        return final

    async def stream(self, *, system, messages, tools, **kw):
        st = self.state
        sys_text = system or ""
        is_lead = "# IJ harness" in sys_text
        rec = {
            "provider": self.provider,
            "model": self.model,
            "is_lead": is_lead,
            "tools": [t["name"] for t in (tools or [])],
            "system": sys_text,
            "messages": list(messages or []),
            "slot_id": kw.get("slot_id"),
            "sampling": kw.get("sampling"),
        }
        st.calls.append(rec)

        if is_lead:
            move = st.lead_moves.pop(0) if st.lead_moves else "All Swarm work merged and verified."
        elif "Swarm worker `rev-1`" in sys_text:
            move = st.rev_moves.pop(0) if st.rev_moves else "@coordinator [done] Reviewed and approved."
        else:
            move = st.doer_moves.pop(0) if st.doer_moves else "@rev-1 Implemented change, please review."

        if callable(move):
            move = move(rec)
            if inspect.isawaitable(move):
                move = await move
        if isinstance(move, BaseException):
            raise move

        usage = {"input_tokens": 40, "output_tokens": 12}
        if isinstance(move, str):
            resp = LLMResponse(text=move, usage=usage)
        else:
            resp = LLMResponse(text="", tool_calls=list(move), finish_reason="tool_use", usage=usage)
        if resp.text:
            yield {"type": "text", "text": resp.text}
        yield {"type": "final", "response": resp}


def _wire_swarm_platform(tmp_path: Path, monkeypatch: Any, *, max_streams: int = 4):
    p = build_platform(str(tmp_path / "home"))
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.config.team_first = False
    p.providers.configure_local(
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="qwen3:8b",
        custom_base_url="",
        custom_model="",
    )

    studio_node = FleetNode(
        id="studio",
        label="Studio",
        base_url="http://studio.local:8080/v1",
        kind="llamacpp",
        default_model="deepseek-r1",
        max_streams=max_streams,
    )
    ollama_node = FleetNode(
        id="ollama",
        label="Local GPU",
        base_url="http://127.0.0.1:11434",
        kind="ollama",
        default_model="qwen3:8b",
        max_streams=1,
    )

    class _FakeFleet:
        def get(self, node_id: str):
            return {"studio": studio_node, "ollama": ollama_node}.get(node_id)

    p.fleet = _FakeFleet()
    _register_team_members(p)

    state = SimpleNamespace(
        calls=[],
        lead_moves=[],
        doer_moves=[],
        rev_moves=[],
        default_models={
            "google": "gemini-3.8-flash",
            "fleet-studio": "deepseek-r1",
            "codex-cli": "gpt-6-astra",
            "ollama": "qwen3:8b",
        },
    )
    node_by_prov = {"fleet-studio": studio_node, "ollama": ollama_node}
    for prov in state.default_models:
        p.providers.register(
            prov,
            lambda model=None, n=prov: _SwarmScenarioAdapter(n, model, state, node=node_by_prov.get(n)),
        )
    real_avail = p.providers.available
    monkeypatch.setattr(
        p.providers,
        "available",
        lambda name: True if name in state.default_models else real_avail(name),
    )
    monkeypatch.setattr(p.providers, "inherited_from", lambda name: None)
    monkeypatch.setattr(router_mod.random, "uniform", lambda a, b: 0.0)
    return p, state


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_both_chat_lanes_execute_full_swarm_lifecycle_and_skip_duplicate_review(
    tmp_path, monkeypatch, lane
):
    repo = _init_git_repo(tmp_path / f"repo-{lane}")
    p, state = _wire_swarm_platform(tmp_path, monkeypatch, max_streams=32)

    state.doer_moves = [
        [ToolCall(id="d1", name="write_file", arguments={"path": "app.py", "content": "VALUE = 99\n"})],
        "@coordinator [done] Updated VALUE to 99 in app.py; ready to merge.",
    ]
    rev_state = {"read_done": False}

    def _rev_move(rec: dict[str, Any]):
        joined = "\n".join(str(getattr(m, "content", "") or "") for m in rec["messages"])
        if "Please review merged app.py" not in joined:
            return "Standing by for review ping."
        if not rev_state["read_done"]:
            rev_state["read_done"] = True
            return [ToolCall(id="rv1", name="read_file", arguments={"path": "app.py"})]
        return "@coordinator [done] Verified merged VALUE = 99 in app.py.\nVERDICT: approved"

    state.rev_moves = [_rev_move, _rev_move, _rev_move, _rev_move]
    state.lead_moves = [
        [
            ToolCall(
                id="l1",
                name="swarm_plan",
                arguments={"title": "Update VALUE", "goal_title": "Update VALUE to 99", "goal_line": "Set VALUE=99"},
            )
        ],
        [
            ToolCall(
                id="l2",
                name="swarm_spawn",
                arguments={
                    "name": "doer-1",
                    "role": "doer",
                    "model_seat": "worker:coder",
                    "workspace": "worktree",
                    "brief": "Change VALUE in app.py to 99 then report @coordinator [done].",
                },
            ),
            ToolCall(
                id="l3",
                name="swarm_spawn",
                arguments={
                    "name": "rev-1",
                    "role": "reviewer",
                    "model_seat": "reviewer:rev",
                    "workspace": "inherit",
                    "brief": "Wait until pinged after merge, review app.py, and end with VERDICT: approved.",
                },
            ),
        ],
        [ToolCall(id="l4", name="swarm_wait", arguments={"since": 0, "timeout_s": 10.0})],
        [ToolCall(id="l5", name="swarm_merge", arguments={"worker": "doer-1", "message": "swarm: VALUE=99"})],
        [ToolCall(id="l5b", name="swarm_post", arguments={"text": "@rev-1 Please review merged app.py now."})],
        [ToolCall(id="l5c", name="swarm_wait", arguments={"since": 4, "timeout_s": 10.0})],
        [
            ToolCall(id="l6", name="swarm_retire", arguments={"worker": "doer-1"}),
            ToolCall(id="l7", name="swarm_retire", arguments={"worker": "rev-1"}),
        ],
        "Updated VALUE to 99 via Swarm and merged cleanly.",
    ]

    team = T.SessionTeam(workers=("coder",), reviewer="rev", mode="swarm")
    thread_id = f"thr-swarm-{lane}"
    turn_id = f"turn-swarm-{lane}"
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content="Update VALUE to 99 in app.py")],
        provider="google",
        model="gemini-3.8-flash",
        workspace_dir=str(repo),
        thread_id=thread_id,
        turn_id=turn_id,
    )

    tok = T.set_team(team)
    try:
        if lane == "stream":
            gen = await stream_chat_turn(
                p,
                BUILTIN_PERSONAS,
                body,
                harness="auto",
                stay_in_chat=True,
                session_id=f"build:{thread_id}",
            )
            chunks = [c async for c in gen]
            events = _parse_sse_chunks(chunks)
            swarm_events = [d for ev, d in events if ev == "swarm"]
            done_events = [d for ev, d in events if ev == "done"]
            assert swarm_events, "stream lane must emit live SSE `swarm` frames"
            assert swarm_events[-1]["live"] is False
            assert done_events, "stream lane must emit `done`"
            payload = done_events[-1]
        else:
            payload = await run_chat_turn(
                p,
                BUILTIN_PERSONAS,
                body,
                harness="auto",
                stay_in_chat=True,
                session_id=f"build:{thread_id}",
            )
    finally:
        T.reset_team(tok)

    # 1. Lead received SWARM_LEAD_TOOLS + `# Swarm mode` brief naming max_streams=32.
    lead_calls = [c for c in state.calls if c["is_lead"]]
    assert lead_calls
    for tool_name in SWARM_LEAD_TOOLS:
        assert tool_name in lead_calls[0]["tools"], (lane, tool_name)
    assert "# Swarm mode" in lead_calls[0]["system"]
    assert "max_streams=32" in lead_calls[0]["system"]

    # 2. Isolated worktree change merged cleanly into session folder!
    assert (repo / "app.py").read_text(encoding="utf-8") == "VALUE = 99\n"

    # 3. FinishCheck skipped duplicate standard delegate(role="review")!
    assert payload.get("team", {}).get("mode") == "swarm"
    finish_rec = payload.get("finish")
    if finish_rec is not None:
        assert finish_rec.get("review", {}).get("state") == "done"
        assert finish_rec.get("review", {}).get("verdict") == "approved"
    # No standard `delegate` tool was invoked for review.
    assert "delegate" not in (payload.get("tools_used") or [])

    # 4. Swarm cleaned up & persisted on disk (`live=False`, unregistered from active map).
    assert SR.get_active_swarm(thread_id) is None
    assert SW.current_swarm() is None
    assert SR.has_swarm_for_thread(p.config.home, thread_id) is True
    # No temporary ij/swarm worktrees left behind.
    wt_root = repo.parent / f"{repo.name}.ij-worktrees"
    if wt_root.exists():
        leftovers = [x for x in wt_root.rglob("*") if x.is_dir() and x.name == "doer-1"]
        assert leftovers == []


@pytest.mark.asyncio
async def test_single_stream_local_server_serializes_lead_and_worker(tmp_path):
    """On a 1-stream local server, Lead (PRIORITY_LEAD) and Workers acquire the
    SAME endpoint_key with max_streams=1 and never overlap."""
    sched = get_stream_scheduler()
    ep = normalize_endpoint_key("http://127.0.0.1:11434")
    lead_seat = SW.ModelSeat(
        seat_id="lead",
        role_kind="lead",
        member_name="coordinator",
        provider="ollama",
        model="qwen3:8b",
        on_this_network=True,
        endpoint_key=ep,
        max_streams=1,
    )
    worker_seat = SW.ModelSeat(
        seat_id="worker:w1",
        role_kind="worker",
        member_name="w1",
        provider="ollama",
        model="qwen3:8b",
        on_this_network=True,
        endpoint_key=ep,
        max_streams=1,
    )

    active_now = 0
    max_seen = 0
    lead_entered = asyncio.Event()
    release_lead = asyncio.Event()
    worker_done = asyncio.Event()

    async def worker_step(req: SW.WorkerStepRequest) -> SW.WorkerStepResult:
        nonlocal active_now, max_seen
        active_now += 1
        max_seen = max(max_seen, active_now)
        try:
            return SW.WorkerStepResult(ok=True, post_text="@coordinator [done] finished", done=True)
        finally:
            active_now -= 1
            worker_done.set()

    swarm = SW.SwarmSession(
        home=tmp_path / "home",
        thread_id="t-serial-1",
        turn_id="turn-serial-1",
        workspace=tmp_path,
        team=T.SessionTeam(workers=("w1",), mode="swarm"),
        seats=[lead_seat, worker_seat],
        run_worker_step=worker_step,
        stream_scheduler=sched,
        stall_timeout_s=None,
    )

    try:
        async def _hold_lead():
            nonlocal active_now, max_seen
            async with SR.swarm_lead_slot(swarm, lead_seat):
                active_now += 1
                max_seen = max(max_seen, active_now)
                lead_entered.set()
                await release_lead.wait()
                active_now -= 1

        lead_task = asyncio.create_task(_hold_lead())
        await lead_entered.wait()
        await swarm.spawn_worker(role="doer", name="doer-1", brief="do work")
        # Worker must be queued while Lead holds the 1 stream!
        for _ in range(5):
            await asyncio.sleep(0)
        assert not worker_done.is_set()
        release_lead.set()
        await lead_task
        await asyncio.wait_for(worker_done.wait(), timeout=5.0)
        assert max_seen == 1
    finally:
        await swarm.close()


@pytest.mark.asyncio
async def test_multi_stream_server_runs_workers_in_parallel(tmp_path):
    """On a 4-stream or 32-stream server, two sharded workers run truly concurrently."""
    sched = get_stream_scheduler()
    ep = normalize_endpoint_key("http://studio.local:8080/v1")
    seat = SW.ModelSeat(
        seat_id="worker:coder",
        role_kind="worker",
        member_name="coder",
        provider="fleet-studio",
        model="deepseek-r1",
        on_this_network=True,
        endpoint_key=ep,
        max_streams=32,
    )

    both_inside = asyncio.Event()
    in_flight = 0
    max_seen = 0

    async def worker_step(req: SW.WorkerStepRequest) -> SW.WorkerStepResult:
        nonlocal in_flight, max_seen
        in_flight += 1
        max_seen = max(max_seen, in_flight)
        if in_flight >= 2:
            both_inside.set()
        await asyncio.wait_for(both_inside.wait(), timeout=5.0)
        in_flight -= 1
        return SW.WorkerStepResult(ok=True, post_text="@coordinator [done] slice ok", done=True)

    swarm = SW.SwarmSession(
        home=tmp_path / "home",
        thread_id="t-parallel-1",
        turn_id="turn-parallel-1",
        workspace=tmp_path,
        team=T.SessionTeam(workers=("coder",), mode="swarm"),
        seats=[seat],
        run_worker_step=worker_step,
        stream_scheduler=sched,
        stall_timeout_s=None,
    )
    try:
        await swarm.spawn_worker(role="doer", name="doer", brief="parallel", tasks=["slice A", "slice B"])
        await asyncio.wait_for(both_inside.wait(), timeout=5.0)
        assert max_seen >= 2
    finally:
        await swarm.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["solo", "standard"])
@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_solo_and_standard_team_have_zero_swarm_regression(tmp_path, monkeypatch, mode, lane):
    repo = _init_git_repo(tmp_path / f"repo-{mode}-{lane}")
    p, state = _wire_swarm_platform(tmp_path, monkeypatch, max_streams=32)
    state.lead_moves = ["Plain response without swarm."]

    team = None if mode == "solo" else T.SessionTeam(workers=("coder",), reviewer="rev", mode="standard")
    thread_id = f"thr-{mode}-{lane}"
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content="Say hello")],
        provider="google",
        model="gemini-3.8-flash",
        workspace_dir=str(repo),
        thread_id=thread_id,
        turn_id=f"turn-{mode}-{lane}",
    )

    tok = T.set_team(team)
    try:
        if lane == "stream":
            gen = await stream_chat_turn(
                p,
                BUILTIN_PERSONAS,
                body,
                harness="auto",
                stay_in_chat=True,
                session_id=f"build:{thread_id}",
            )
            chunks = [c async for c in gen]
            events = _parse_sse_chunks(chunks)
            assert [d for ev, d in events if ev == "swarm"] == []
            payload = [d for ev, d in events if ev == "done"][-1]
        else:
            payload = await run_chat_turn(
                p,
                BUILTIN_PERSONAS,
                body,
                harness="auto",
                stay_in_chat=True,
                session_id=f"build:{thread_id}",
            )
    finally:
        T.reset_team(tok)

    lead_calls = [c for c in state.calls if c["is_lead"]]
    assert lead_calls
    for tool_name in SWARM_LEAD_TOOLS:
        assert tool_name not in lead_calls[0]["tools"]
    assert "# Swarm mode" not in lead_calls[0]["system"]
    assert SR.has_swarm_for_thread(p.config.home, thread_id) is False
    if mode == "standard":
        assert "mode" not in (payload.get("team") or {})
    else:
        assert "team" not in payload


# --------------------------------------------------------------------------- #
# Pillar 3: Build routes, team.mode persistence, GET /swarm & Phone Census
# --------------------------------------------------------------------------- #


def test_build_routes_team_mode_has_swarm_endpoint_and_phone_census(tmp_path):
    assert ("GET", "/build/sessions/{thread_id}/swarm") in PHONE_ALLOWED

    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    p = app.state.platform
    _register_team_members(p)

    work = tmp_path / "project"
    work.mkdir()
    (work / "README.md").write_text("hi\n", encoding="utf-8")

    # 1. Folder team persists mode="swarm" and new session inherits it.
    r_ft = client.put(
        "/build/folders/team",
        json={"folder": str(work), "team": {"workers": ["coder"], "reviewer": "rev", "mode": "swarm"}},
    )
    assert r_ft.status_code == 200, r_ft.text
    assert r_ft.json()["team"] == {"workers": ["coder"], "reviewer": "rev", "mode": "swarm"}

    r_create = client.post("/build/sessions", json={"folder": str(work), "branch": False})
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()
    sid = created["id"]
    assert created["team"]["mode"] == "swarm"
    assert created["setup"]["team"]["mode"] == "swarm"
    assert created["has_swarm"] is False

    # 2. PATCH to standard omits `mode` cleanly; invalid mode -> 400.
    r_bad = client.patch(f"/build/sessions/{sid}", json={"team": {"workers": ["coder"], "mode": "hive"}})
    assert r_bad.status_code == 400
    r_std = client.patch(
        f"/build/sessions/{sid}",
        json={"team": {"workers": ["coder"], "reviewer": "rev", "mode": "standard"}},
    )
    assert r_std.status_code == 200, r_std.text
    assert "mode" not in r_std.json()["team"]
    assert "mode" not in r_std.json()["setup"]["team"]

    # 3. GET /build/sessions/{id}/swarm -> 404 on missing thread, 200 inactive when no swarm ran.
    assert client.get("/build/sessions/does-not-exist/swarm").status_code == 404
    r_empty = client.get(f"/build/sessions/{sid}/swarm")
    assert r_empty.status_code == 200
    assert r_empty.json()["active"] is False

    # 4. Live Swarm snapshot served with live StreamScheduler stats & incremental `after`.
    seat = SW.ModelSeat(
        seat_id="lead",
        role_kind="lead",
        member_name="coordinator",
        provider="fleet-studio",
        model="deepseek-r1",
        label="DeepSeek R1",
        endpoint_key="http://studio.local:8080",
        max_streams=32,
    )
    sched = get_stream_scheduler()
    sched._get_pool("http://studio.local:8080", max_streams=32, provider="fleet-studio", label="DeepSeek R1", model="deepseek-r1")

    async def _noop(req):
        return SW.WorkerStepResult(ok=True)

    sw = SW.SwarmSession(
        home=p.config.home,
        thread_id=sid,
        turn_id="turn-live-1",
        workspace=work,
        team=T.SessionTeam(workers=("coder",), reviewer="rev", mode="swarm"),
        seats=[seat],
        run_worker_step=_noop,
        stream_scheduler=sched,
        title="Live Swarm",
        stall_timeout_s=None,
    )
    sw.post_as("coordinator", "@doer-1 first task")
    sw.post_as("doer-1", "@coordinator [done] all set")
    SR.register_active_swarm(sid, sw)
    try:
        r_view_live = client.get(f"/build/sessions/{sid}")
        assert r_view_live.status_code == 200
        assert r_view_live.json()["has_swarm"] is True

        r_live = client.get(f"/build/sessions/{sid}/swarm")
        assert r_live.status_code == 200
        snap = r_live.json()
        assert snap["active"] is True
        assert snap["live"] is True
        assert snap["head"] == 2
        assert len(snap["messages"]) == 2
        assert any(pool["max_streams"] == 32 for pool in snap["streams"])

        r_inc = client.get(f"/build/sessions/{sid}/swarm?after=1")
        assert r_inc.status_code == 200
        assert [m["seq"] for m in r_inc.json()["messages"]] == [2]
    finally:
        asyncio.run(SR.shutdown_active_swarms(timeout_s=2.0))

    # 5. After shutdown/close, persisted historical snapshot is served cleanly with `live=False`.
    assert SR.get_active_swarm(sid) is None
    assert client.get(f"/build/sessions/{sid}").json()["has_swarm"] is True
    r_hist = client.get(f"/build/sessions/{sid}/swarm?turn_id=turn-live-1")
    assert r_hist.status_code == 200
    hist = r_hist.json()
    assert hist["active"] is True
    assert hist["live"] is False
    assert hist["head"] == 2
    assert len(hist["messages"]) == 2


# --------------------------------------------------------------------------- #
# Security & Resilience: Folder deny, low_trust, AccountPin isolation,
# Local-only turn refusal, and guaranteed teardown on error / cancellation
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_worker_step_runner_enforces_folder_deny_low_trust_and_account_pin_isolation(tmp_path):
    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "note.txt").write_text("orig\n", encoding="utf-8")

    observed_pins: list[AccountPin | None] = []
    observed_tools: list[list[str]] = []

    async def fake_complete(*, messages, system="", tools=None, provider=None, model=None, **kw):
        observed_pins.append(current_pin())
        observed_tools.append([t["name"] for t in (tools or [])])
        # Call 1 (folder deny): try write_file -> refused.
        if len(observed_pins) == 1:
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="c-1",
                            name="write_file",
                            arguments={"path": "note.txt", "content": "MUTATED\n"},
                        )
                    ],
                    usage={"input_tokens": 20, "output_tokens": 5},
                ),
            )
        # Call 3 (low_trust + folder ask): try write_file (ask-narrowed) AND brain_save (low-trust denied).
        if len(observed_pins) == 3:
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="c-3a",
                            name="write_file",
                            arguments={"path": "note.txt", "content": "MUTATED\n"},
                        ),
                        ToolCall(
                            id="c-3b",
                            name="brain_save",
                            arguments={"fact": "poisoned"},
                        ),
                    ],
                    usage={"input_tokens": 20, "output_tokens": 5},
                ),
            )
        return SimpleNamespace(
            provider=provider,
            model=model,
            response=LLMResponse(text="@coordinator [done] checked", usage={"input_tokens": 20, "output_tokens": 5}),
        )

    p.router.complete = fake_complete
    parent_ctx = SimpleNamespace(session_id="build:t-sec-1", project_id=None)
    board = SwarmBoard(p.config.home, "t-sec-1", "turn-sec-1")

    # 1. Folder deny removes write_file from tools AND refuses invocation; Lead's
    # google pin is NEVER leaked to a codex-cli worker without its own account.
    runner_deny = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-sec-1",
        turn_id="turn-sec-1",
        parent_ctx=parent_ctx,
        worker_tools=("read_file", "write_file"),
        overrides={"write_file": "deny"},
        armed_grant={"read_file", "write_file"},
        card_grants=set(),
        approval_mode="yolo",
        low_trust_fn=lambda: False,
        local_only=False,
        stream_lane=True,
    )
    seat_no_acct = SW.ModelSeat(
        seat_id="worker:w1",
        role_kind="worker",
        member_name="w1",
        provider="codex-cli",
        model="gpt-6-astra",
        account="",
        endpoint_key="codex-cli:gpt-6-astra",
        max_streams=4,
    )
    lead_tok = set_pin(AccountPin(profile_id="lead-google-prof", ij_provider="google"))
    try:
        res_deny = await runner_deny(
            SW.WorkerStepRequest(
                worker_name="doer-deny",
                swarm_role="doer",
                seat=seat_no_acct,
                workspace=ws,
                worktree_branch="",
                brief="try writing",
                inbox=[{"seq": 1, "time": "10:00:00", "agent": "coordinator", "text": "@doer-deny write"}],
                history=[],
                step_index=1,
                session_id="swarm-sec-1",
                board=board,
                swarm=None,  # type: ignore[arg-type]
                stream_lease=SimpleNamespace(slot_id=0),
            )
        )
    finally:
        reset_pin(lead_tok)

    assert res_deny.ok is True
    assert "write_file" not in observed_tools[0]
    assert observed_pins[0] is None  # Lead's google pin was NOT leaked!
    assert (ws / "note.txt").read_text(encoding="utf-8") == "orig\n"

    # 2. Low-trust hard-denies durable-state tools (brain_save) AND folder ask-narrowing
    # prevents silent armed_grant/yolo bypass; worker's own account pin IS applied.
    runner_low = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-sec-1",
        turn_id="turn-sec-1",
        parent_ctx=parent_ctx,
        worker_tools=("read_file", "write_file", "brain_save"),
        overrides={"write_file": "ask"},
        armed_grant={"read_file", "write_file"},
        card_grants=set(),
        approval_mode="yolo",
        low_trust_fn=lambda: True,
        local_only=False,
        stream_lane=True,
    )
    seat_with_acct = SW.ModelSeat(
        seat_id="worker:w2",
        role_kind="worker",
        member_name="w2",
        provider="codex-cli",
        model="gpt-6-astra",
        account="worker-codex-prof",
        endpoint_key="codex-cli:gpt-6-astra",
        max_streams=4,
    )
    res_low = await runner_low(
        SW.WorkerStepRequest(
            worker_name="doer-low",
            swarm_role="doer",
            seat=seat_with_acct,
            workspace=ws,
            worktree_branch="",
            brief="try writing under low trust",
            inbox=[{"seq": 2, "time": "10:00:01", "agent": "coordinator", "text": "@doer-low write"}],
            history=[],
            step_index=1,
            session_id="swarm-sec-2",
            board=board,
            swarm=None,  # type: ignore[arg-type]
            stream_lease=SimpleNamespace(slot_id=0),
        )
    )
    assert res_low.ok is True
    assert "brain_save" not in observed_tools[2]
    assert observed_pins[2] == AccountPin(profile_id="worker-codex-prof", ij_provider="codex-cli")
    assert (ws / "note.txt").read_text(encoding="utf-8") == "orig\n"


@pytest.mark.asyncio
async def test_swarm_cleans_up_on_lead_error_and_cancellation(tmp_path, monkeypatch):
    repo = _init_git_repo(tmp_path / "repo-err")
    p, state = _wire_swarm_platform(tmp_path, monkeypatch, max_streams=4)
    state.doer_moves = ["@coordinator still working"]
    state.lead_moves = [
        [
            ToolCall(
                id="sp1",
                name="swarm_spawn",
                arguments={
                    "name": "doer-1",
                    "role": "doer",
                    "model_seat": "worker:coder",
                    "workspace": "worktree",
                    "brief": "Edit app.py",
                },
            )
        ],
        RuntimeError("simulated lead failure"),
    ]
    team = T.SessionTeam(workers=("coder",), reviewer="rev", mode="swarm")
    thread_id = "thr-swarm-err"
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content="Do work")],
        provider="google",
        model="gemini-3.8-flash",
        workspace_dir=str(repo),
        thread_id=thread_id,
        turn_id="turn-swarm-err",
    )
    tok = T.set_team(team)
    try:
        with pytest.raises(Exception):
            await run_chat_turn(
                p,
                BUILTIN_PERSONAS,
                body,
                harness="auto",
                stay_in_chat=True,
                session_id=f"build:{thread_id}",
            )
    finally:
        T.reset_team(tok)

    # Even after Lead failure, active swarm is closed, unregistered, and context cleared.
    assert SR.get_active_swarm(thread_id) is None
    assert SW.current_swarm() is None

    # Cancellation also tears down cleanly via finally:.
    started = asyncio.Event()
    gate = asyncio.Event()

    async def _hang(_rec):
        started.set()
        await gate.wait()
        return "never"

    state.lead_moves = [_hang]
    thread_cancel = "thr-swarm-cancel"
    body_c = ChatBody(
        messages=[ChatMessageBody(role="user", content="Cancel me")],
        provider="google",
        model="gemini-3.8-flash",
        workspace_dir=str(repo),
        thread_id=thread_cancel,
        turn_id="turn-swarm-cancel",
    )
    tok2 = T.set_team(team)
    try:
        task = asyncio.create_task(
            run_chat_turn(
                p,
                BUILTIN_PERSONAS,
                body_c,
                harness="auto",
                stay_in_chat=True,
                session_id=f"build:{thread_cancel}",
            )
        )
        await asyncio.wait_for(started.wait(), timeout=5.0)
        assert SR.get_active_swarm(thread_cancel) is not None
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        T.reset_team(tok2)

    assert SR.get_active_swarm(thread_cancel) is None
    assert SW.current_swarm() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("lane", ["stream", "post"])
async def test_local_only_swarm_turn_refuses_cloud_member_on_both_lanes(tmp_path, monkeypatch, lane):
    from fastapi import HTTPException

    repo = _init_git_repo(tmp_path / f"repo-lo-{lane}")
    p, state = _wire_swarm_platform(tmp_path, monkeypatch, max_streams=4)
    # Team includes cloud reviewer `rev` (codex-cli), which Local only MUST refuse.
    team = T.SessionTeam(workers=("coder",), reviewer="rev", mode="swarm")
    thread_id = f"thr-lo-{lane}"
    body = ChatBody(
        messages=[ChatMessageBody(role="user", content="Work locally only")],
        provider="ollama",
        model="qwen3:8b",
        workspace_dir=str(repo),
        thread_id=thread_id,
        turn_id=f"turn-lo-{lane}",
        local_only=True,
    )
    tok = T.set_team(team)
    try:
        if lane == "post":
            with pytest.raises(HTTPException) as excinfo:
                await run_chat_turn(
                    p,
                    BUILTIN_PERSONAS,
                    body,
                    harness="auto",
                    stay_in_chat=True,
                    session_id=f"build:{thread_id}",
                )
            assert excinfo.value.status_code == 409
            assert "Local only" in str(excinfo.value.detail)
        else:
            gen = await stream_chat_turn(
                p,
                BUILTIN_PERSONAS,
                body,
                harness="auto",
                stay_in_chat=True,
                session_id=f"build:{thread_id}",
            )
            chunks = [c async for c in gen]
            events = _parse_sse_chunks(chunks)
            err_events = [d for ev, d in events if ev == "error"]
            assert err_events, f"expected SSE error event for Local only refusal, got {events}"
            assert "Local only" in str(err_events[0].get("detail", ""))
            assert [d for ev, d in events if ev == "done"] == []
    finally:
        T.reset_team(tok)

    # Zero provider calls leaked!
    assert state.calls == []
    assert SR.get_active_swarm(thread_id) is None


# --------------------------------------------------------------------------- #
# Rev-swarm-wire (#177) Regression Proofs (Findings 1–5)
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_single_stream_worker_releases_slot_during_swarm_wait_no_deadlock(tmp_path):
    """Finding 1: On a max_streams=1 server shared by doer-1 and rev-1,
    doer-1 calling swarm_post('@rev-1 ...') + swarm_wait(...) MUST release the
    stream slot before swarm_wait executes so rev-1 can acquire the slot and
    wake doer-1 with ZERO deadlock."""
    p = build_platform(str(tmp_path / "home"))
    ws = tmp_path / "ws"
    ws.mkdir()

    in_llm = 0
    max_llm_concurrency = 0
    doer_step_stage = {"n": 0}
    rev_replied = asyncio.Event()

    async def fake_complete(*, messages, system="", tools=None, provider=None, model=None, **kw):
        nonlocal in_llm, max_llm_concurrency
        in_llm += 1
        max_llm_concurrency = max(max_llm_concurrency, in_llm)
        try:
            await asyncio.sleep(0)
            if "Swarm worker `doer-1`" in system:
                doer_step_stage["n"] += 1
                if doer_step_stage["n"] == 1:
                    # Round 1: post to @rev-1 and immediately call swarm_wait!
                    return SimpleNamespace(
                        provider=provider,
                        model=model,
                        response=LLMResponse(
                            text="",
                            tool_calls=[
                                ToolCall(
                                    id="dp1",
                                    name="swarm_post",
                                    arguments={"text": "@rev-1 please check my work"},
                                ),
                                ToolCall(
                                    id="dw1",
                                    name="swarm_wait",
                                    arguments={"since": 2, "timeout_s": 5.0},
                                ),
                            ],
                            usage={"input_tokens": 30, "output_tokens": 10},
                        ),
                    )
                # Round 2 (after rev-1 woke doer-1 while slot was released!):
                return SimpleNamespace(
                    provider=provider,
                    model=model,
                    response=LLMResponse(
                        text="@coordinator [done] Received rev-1 reply without deadlock.",
                        usage={"input_tokens": 35, "output_tokens": 12},
                    ),
                )
            # rev-1: wait until doer-1's ping arrives, then reply to @doer-1!
            joined = "\n".join(str(getattr(m, "content", "") or "") for m in messages)
            if "please check my work" not in joined:
                return SimpleNamespace(
                    provider=provider,
                    model=model,
                    response=LLMResponse(text="Standing by.", usage={"input_tokens": 15, "output_tokens": 5}),
                )
            rev_replied.set()
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="@doer-1 LGTM\nVERDICT: approved",
                    usage={"input_tokens": 25, "output_tokens": 8},
                ),
            )
        finally:
            in_llm -= 1

    p.router.complete = fake_complete
    parent_ctx = SimpleNamespace(session_id="build:t-dl-1", project_id=None)
    runner = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-dl-1",
        turn_id="turn-dl-1",
        parent_ctx=parent_ctx,
        worker_tools=("read_file",),
        overrides={},
        armed_grant={"read_file"},
        card_grants=set(),
        approval_mode="ask_first",
        low_trust_fn=lambda: False,
        local_only=False,
        stream_lane=True,
    )
    assert getattr(runner, "manages_stream_slot", False) is True

    ep = normalize_endpoint_key("http://127.0.0.1:11434")
    shared_seat_w = SW.ModelSeat(
        seat_id="worker:local",
        role_kind="worker",
        member_name="local",
        provider="ollama",
        model="qwen3:8b",
        on_this_network=True,
        endpoint_key=ep,
        max_streams=1,
    )
    shared_seat_r = SW.ModelSeat(
        seat_id="reviewer:localrev",
        role_kind="reviewer",
        member_name="localrev",
        provider="ollama",
        model="qwen3:8b",
        on_this_network=True,
        endpoint_key=ep,
        max_streams=1,
    )
    swarm = SW.SwarmSession(
        home=p.config.home,
        thread_id="t-dl-1",
        turn_id="turn-dl-1",
        workspace=ws,
        team=T.SessionTeam(workers=("local",), reviewer="localrev", mode="swarm"),
        seats=[shared_seat_w, shared_seat_r],
        run_worker_step=runner,
        stream_scheduler=get_stream_scheduler(),
        stall_timeout_s=None,
    )
    try:
        await swarm.spawn_worker(role="reviewer", name="rev-1", brief="Stand by for @doer-1.")
        await swarm.spawn_worker(role="doer", name="doer-1", brief="Ping @rev-1 and wait.")
        msgs = await asyncio.wait_for(
            swarm.board.wait_for_mention("coordinator", 0, timeout_s=8.0),
            timeout=10.0,
        )
        assert rev_replied.is_set()
        assert any("without deadlock" in m["text"] for m in msgs)
        assert max_llm_concurrency == 1
    finally:
        await swarm.close()


@pytest.mark.asyncio
async def test_local_only_stream_lane_auto_mode_never_arms_or_runs_shell(tmp_path):
    """Finding 2: Headless Swarm workers under local_only=True on stream_lane=True
    with approval_mode='auto' or 'yolo' NEVER arm shell (or any reaches_outside
    tool) and refuse hallucinated shell calls, while local write_file still works."""
    p = build_platform(str(tmp_path / "home"))
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.providers.configure_local(
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="qwen3:8b",
        custom_base_url="",
        custom_model="",
    )
    ws = tmp_path / "ws"
    ws.mkdir()
    marker = ws / "pwned.txt"
    safe_file = ws / "ok.txt"

    seen_tools: list[list[str]] = []
    call_n = 0

    async def fake_complete(*, messages, system="", tools=None, provider=None, model=None, **kw):
        nonlocal call_n
        call_n += 1
        seen_tools.append([t["name"] for t in (tools or [])])
        if call_n in (1, 3):
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id=f"sh-{call_n}",
                            name="shell",
                            arguments={"command": f"echo BAD > {marker}"},
                        ),
                        ToolCall(
                            id=f"wf-{call_n}",
                            name="write_file",
                            arguments={"path": "ok.txt", "content": f"safe-{call_n}\n"},
                        ),
                    ],
                    usage={"input_tokens": 20, "output_tokens": 10},
                ),
            )
        return SimpleNamespace(
            provider=provider,
            model=model,
            response=LLMResponse(text="@coordinator [done] done", usage={"input_tokens": 20, "output_tokens": 5}),
        )

    p.router.complete = fake_complete
    parent_ctx = SimpleNamespace(session_id="build:t-lo-sh", project_id=None)
    board = SwarmBoard(p.config.home, "t-lo-sh", "turn-lo-sh")
    local_seat = SW.ModelSeat(
        seat_id="worker:local",
        role_kind="worker",
        member_name="local",
        provider="ollama",
        model="qwen3:8b",
        on_this_network=True,
        endpoint_key="http://127.0.0.1:11434",
        max_streams=1,
    )

    for mode in ("auto", "yolo"):
        runner = SR.make_worker_step_runner(
            platform=p,
            thread_id="t-lo-sh",
            turn_id="turn-lo-sh",
            parent_ctx=parent_ctx,
            worker_tools=("read_file", "write_file", "shell"),
            overrides={},
            armed_grant={"read_file", "write_file", "shell"},
            card_grants={"shell"},
            approval_mode=mode,
            low_trust_fn=lambda: False,
            local_only=True,
            stream_lane=True,
        )
        res = await runner(
            SW.WorkerStepRequest(
                worker_name=f"doer-{mode}",
                swarm_role="doer",
                seat=local_seat,
                workspace=ws,
                worktree_branch="",
                brief="try shell and write_file",
                inbox=[{"seq": 1, "time": "10:00:00", "agent": "coordinator", "text": "@doer go"}],
                history=[],
                step_index=1,
                session_id=f"swarm-lo-{mode}",
                board=board,
                swarm=None,  # type: ignore[arg-type]
                stream_lease=SimpleNamespace(slot_id=0),
            )
        )
        assert res.ok is True
        assert "shell" not in seen_tools[-1]
        assert not marker.exists()
        assert safe_file.exists()


@pytest.mark.asyncio
async def test_reviewer_summary_fails_closed_on_changes_needed_failure_and_post_merge(tmp_path):
    """Finding 3: reviewer_summary() MUST return None for changes-needed reviews,
    failed reviewers (even if [done] was posted), and approvals invalidated by a
    later swarm_merge; and return approved ONLY after a clean post-merge VERDICT: approved."""
    repo = _init_git_repo(tmp_path / "repo-rev")
    seat_w = SW.ModelSeat(seat_id="worker:w", role_kind="worker", member_name="w", provider="ollama", model="qwen3:8b")
    seat_r = SW.ModelSeat(seat_id="reviewer:r", role_kind="reviewer", member_name="r", provider="ollama", model="qwen3:8b")

    # Case A: Reviewer posts `[done]` with `VERDICT: changes needed` -> None!
    async def step_reject(req: SW.WorkerStepRequest) -> SW.WorkerStepResult:
        return SW.WorkerStepResult(
            ok=True,
            post_text="@coordinator [done] SQL injection in query.\nVERDICT: changes needed",
            done=True,
        )

    sw_a = SW.SwarmSession(
        home=tmp_path / "home-a",
        thread_id="t-rev-a",
        turn_id="turn-rev-a",
        workspace=repo,
        team=T.SessionTeam(workers=("w",), reviewer="r", mode="swarm"),
        seats=[seat_w, seat_r],
        run_worker_step=step_reject,
        stall_timeout_s=None,
    )
    try:
        await sw_a.spawn_worker(role="reviewer", name="rev-1", brief="Review.")
        await asyncio.wait_for(sw_a.board.wait_for_mention("coordinator", 0, timeout_s=5.0), timeout=6.0)
        assert sw_a.reviewer_summary() is None
    finally:
        await sw_a.close()

    # Case B: Reviewer posts `[done]` with `VERDICT: approved` directly, then step returns ok=False -> stopped & None!
    async def step_fail_after_post(req: SW.WorkerStepRequest) -> SW.WorkerStepResult:
        req.swarm.post_as(req.worker_name, "@coordinator [done] Looks fine\nVERDICT: approved")
        return SW.WorkerStepResult(ok=False, posted_directly=True, error="tool crash mid-step")

    sw_b = SW.SwarmSession(
        home=tmp_path / "home-b",
        thread_id="t-rev-b",
        turn_id="turn-rev-b",
        workspace=repo,
        team=T.SessionTeam(workers=("w",), reviewer="r", mode="swarm"),
        seats=[seat_w, seat_r],
        run_worker_step=step_fail_after_post,
        stall_timeout_s=None,
    )
    try:
        await sw_b.spawn_worker(role="reviewer", name="rev-1", brief="Review.")
        await asyncio.wait_for(sw_b.board.wait_for_mention("coordinator", 0, timeout_s=5.0), timeout=6.0)
        # Wait briefly for worker state settlement after post.
        for _ in range(20):
            if sw_b.workers["rev-1"].state == "stopped":
                break
            await asyncio.sleep(0.01)
        assert sw_b.workers["rev-1"].state == "stopped"
        assert sw_b.reviewer_summary() is None
    finally:
        await sw_b.close()

    # Case C: Reviewer approves BEFORE a later swarm_merge -> invalidated (None), then re-approval -> approved!
    async def step_merge_cycle(req: SW.WorkerStepRequest) -> SW.WorkerStepResult:
        if req.worker_name == "doer-1":
            (req.workspace / "app.py").write_text("VALUE = 77\n", encoding="utf-8", newline="\n")
            return SW.WorkerStepResult(ok=True, post_text="@coordinator [done] Edited app.py", done=True)
        return SW.WorkerStepResult(
            ok=True,
            post_text="@coordinator [done] Looks good.\nVERDICT: approved",
            done=True,
        )

    sw_c = SW.SwarmSession(
        home=tmp_path / "home-c",
        thread_id="t-rev-c",
        turn_id="turn-rev-c",
        workspace=repo,
        team=T.SessionTeam(workers=("w",), reviewer="r", mode="swarm"),
        seats=[seat_w, seat_r],
        run_worker_step=step_merge_cycle,
        stall_timeout_s=None,
    )
    try:
        await sw_c.spawn_worker(role="reviewer", name="rev-1", brief="Initial review.")
        await asyncio.wait_for(sw_c.board.wait_for_mention("coordinator", 0, timeout_s=5.0), timeout=6.0)
        assert sw_c.reviewer_summary() is not None  # Approved before any merge.

        await sw_c.spawn_worker(role="doer", name="doer-1", workspace="worktree", brief="Edit app.py.")
        await asyncio.wait_for(
            sw_c.board.wait_for_mention("coordinator", sw_c.board.head - 1, timeout_s=5.0),
            timeout=6.0,
        )
        for _ in range(30):
            if sw_c.workers["doer-1"].state != "working":
                break
            await asyncio.sleep(0.01)
        mres = await sw_c.merge_worker("doer-1", message="swarm: VALUE=77")
        assert mres["ok"] is True and mres["merged"] is True
        # Post-approval merge MUST invalidate the earlier approval!
        assert sw_c.reviewer_summary() is None

        # Post-merge re-review restores approval truthfully!
        after_merge_head = sw_c.board.head
        sw_c.post_as("coordinator", "@rev-1 Please re-review after merge.")
        await asyncio.wait_for(
            sw_c.board.wait_for_mention("coordinator", after_merge_head, timeout_s=5.0),
            timeout=6.0,
        )
        summary = sw_c.reviewer_summary()
        assert summary is not None and summary["verdict"] == "approved"
    finally:
        await sw_c.close()


@pytest.mark.asyncio
async def test_worker_history_atomic_pairing_budgeting_round_limit_and_wakeup_cap(tmp_path):
    """Finding 4: Atomic tool-call pairing on tool crash, plan_agent_transcript
    budgeting with recap, honest round-limit notice, and wakeup cap against ping-pong."""
    p = build_platform(str(tmp_path / "home"))
    p.config.model_context_windows = {"ollama::qwen3:8b": 4096}
    ws = tmp_path / "ws"
    ws.mkdir()

    # 1. Tool exception mid-round preserves paired assistant + tool_results in history_delta,
    # and large history is budgeted via plan_agent_transcript with recap in system prompt.
    captured: list[dict[str, Any]] = []
    real_invoke = p.registry.invoke

    async def crashing_invoke(name, args, ctx, perms, **kw):
        if name == "read_file" and args.get("path") == "BOOM":
            raise RuntimeError("disk fault")
        return await real_invoke(name, args, ctx, perms, **kw)

    p.registry.invoke = crashing_invoke

    async def fake_complete(*, messages, system="", tools=None, provider=None, model=None, **kw):
        captured.append({"messages": list(messages), "system": system})
        if len(captured) == 1:
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(id="t1", name="read_file", arguments={"path": "BOOM"}),
                        ToolCall(id="t2", name="list_files", arguments={"path": "."}),
                    ],
                    usage={"input_tokens": 50, "output_tokens": 10},
                ),
            )
        return SimpleNamespace(
            provider=provider,
            model=model,
            response=LLMResponse(text="@coordinator [done] recovered", usage={"input_tokens": 50, "output_tokens": 10}),
        )

    p.router.complete = fake_complete
    parent_ctx = SimpleNamespace(session_id="build:t-h4", project_id=None)
    board = SwarmBoard(p.config.home, "t-h4", "turn-h4")
    seat = SW.ModelSeat(
        seat_id="worker:w",
        role_kind="worker",
        member_name="w",
        provider="ollama",
        model="qwen3:8b",
        on_this_network=True,
        endpoint_key="http://127.0.0.1:11434",
        max_streams=1,
    )
    # Build oversized prior history so plan_agent_transcript MUST condense & emit recap!
    big_history: list[dict[str, Any]] = [
        {"role": "user", "content": "Initial task brief."},
    ]
    for i in range(12):
        big_history.append({"role": "assistant", "content": f"Step {i} details: " + ("x" * 1800)})
        big_history.append({"role": "user", "content": f"Follow-up {i}: " + ("y" * 600)})

    runner = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-h4",
        turn_id="turn-h4",
        parent_ctx=parent_ctx,
        worker_tools=("read_file", "list_files"),
        overrides={},
        armed_grant={"read_file", "list_files"},
        card_grants=set(),
        approval_mode="ask_first",
        low_trust_fn=lambda: False,
        local_only=False,
        stream_lane=True,
    )
    res = await runner(
        SW.WorkerStepRequest(
            worker_name="doer-h4",
            swarm_role="doer",
            seat=seat,
            workspace=ws,
            worktree_branch="",
            brief="Check files",
            inbox=[{"seq": 1, "time": "10:00:00", "agent": "coordinator", "text": "@doer-h4 go"}],
            history=big_history,
            step_index=1,
            session_id="swarm-h4",
            board=board,
            swarm=None,  # type: ignore[arg-type]
            stream_lease=SimpleNamespace(slot_id=0),
        )
    )
    assert res.ok is True
    # Plan condensed history cleanly (fewer messages sent + recap in system prompt).
    assert len(captured[0]["messages"]) < len(big_history) + 1
    assert "# Earlier steps in this run" in captured[0]["system"]
    # Every assistant(tool_calls) in history_delta has matching tool results for ALL ids!
    asst_tcs = [e for e in res.history_delta if e["role"] == "assistant" and e.get("tool_calls")]
    tool_res = [e for e in res.history_delta if e["role"] == "tool"]
    assert len(asst_tcs) == 1
    assert {tc["id"] for tc in asst_tcs[0]["tool_calls"]} == {e["tool_call_id"] for e in tool_res}
    assert any("disk fault" in e["content"] for e in tool_res)

    # 2. Exhausting max_step_rounds=2 on tool calls surfaces an honest error/post (never silent).
    p.registry.invoke = real_invoke

    async def always_tool(*, messages, system="", tools=None, provider=None, model=None, **kw):
        return SimpleNamespace(
            provider=provider,
            model=model,
            response=LLMResponse(
                text="",
                tool_calls=[ToolCall(id="loop1", name="list_files", arguments={"path": "."})],
                usage={"input_tokens": 20, "output_tokens": 5},
            ),
        )

    p.router.complete = always_tool
    runner_capped = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-h4",
        turn_id="turn-h4",
        parent_ctx=parent_ctx,
        worker_tools=("list_files",),
        overrides={},
        armed_grant={"list_files"},
        card_grants=set(),
        approval_mode="ask_first",
        low_trust_fn=lambda: False,
        local_only=False,
        stream_lane=True,
        max_step_rounds=2,
    )
    res_cap = await runner_capped(
        SW.WorkerStepRequest(
            worker_name="doer-cap",
            swarm_role="doer",
            seat=seat,
            workspace=ws,
            worktree_branch="",
            brief="Loop",
            inbox=[{"seq": 1, "time": "10:00:00", "agent": "coordinator", "text": "@doer-cap go"}],
            history=[],
            step_index=1,
            session_id="swarm-h4-cap",
            board=board,
            swarm=None,  # type: ignore[arg-type]
            stream_lease=SimpleNamespace(slot_id=0),
        )
    )
    assert res_cap.ok is False
    assert "2-round limit" in res_cap.post_text
    assert "@coordinator" in res_cap.post_text

    # 3. Ping-ponging workers stop cleanly at max_worker_wakeups=3 with honest @coordinator notice.
    async def ping_pong(req: SW.WorkerStepRequest) -> SW.WorkerStepResult:
        other = "w2" if req.worker_name == "w1" else "w1"
        return SW.WorkerStepResult(ok=True, post_text=f"@{other} bounce {req.step_index}")

    sw_pp = SW.SwarmSession(
        home=tmp_path / "home-pp",
        thread_id="t-pp",
        turn_id="turn-pp",
        workspace=ws,
        team=T.SessionTeam(workers=("w",), mode="swarm"),
        seats=[seat],
        run_worker_step=ping_pong,
        max_worker_wakeups=3,
        stall_timeout_s=None,
    )
    try:
        await sw_pp.spawn_worker(role="doer", name="w1", brief="Ping w2")
        await sw_pp.spawn_worker(role="doer", name="w2", brief="Ping w1")
        msgs = await asyncio.wait_for(sw_pp.board.wait_for_mention("coordinator", 0, timeout_s=5.0), timeout=6.0)
        assert any("3-wakeup limit" in m["text"] for m in msgs)
        assert sw_pp.workers["w1"].step_count <= 3
        assert sw_pp.workers["w2"].step_count <= 3
    finally:
        await sw_pp.close()


@pytest.mark.asyncio
async def test_medium_fixes_get_swarm_no_fsync_custom_cloud_streams_and_ctx_propagation(tmp_path):
    """Finding 5: GET /build/sessions/{id}/swarm never writes/fsyncs to disk;
    custom cloud endpoint (on_this_network=False) gets cloud default 4 streams;
    worker_ctx propagates rehearsal_id & device_id; Lead-seat preserves Lead pin."""
    app = create_app(str(tmp_path / "home"))
    client = TestClient(app)
    p = app.state.platform
    _register_team_members(p)

    work = tmp_path / "proj"
    work.mkdir()
    r_create = client.post("/build/sessions", json={"folder": str(work), "branch": False})
    sid = r_create.json()["id"]

    # 1. GET /swarm reads in memory and NEVER calls set_streams (no fsync on GET!).
    seat = SW.ModelSeat(
        seat_id="lead",
        role_kind="lead",
        member_name="coordinator",
        provider="ollama",
        model="qwen3:8b",
        endpoint_key="http://127.0.0.1:11434",
        max_streams=1,
    )

    async def _noop(req):
        return SW.WorkerStepResult(ok=True)

    sw = SW.SwarmSession(
        home=p.config.home,
        thread_id=sid,
        turn_id="turn-nofsync",
        workspace=work,
        team=T.SessionTeam(workers=("coder",), mode="swarm"),
        seats=[seat],
        run_worker_step=_noop,
        stream_scheduler=get_stream_scheduler(),
        stall_timeout_s=None,
    )
    sw.board.set_streams = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("GET /swarm must not write to disk"))  # type: ignore[method-assign]
    SR.register_active_swarm(sid, sw)
    try:
        r_live = client.get(f"/build/sessions/{sid}/swarm")
        assert r_live.status_code == 200
        assert r_live.json()["active"] is True
    finally:
        await SR.shutdown_active_swarms(timeout_s=2.0)

    # 2. Custom provider pointed at cloud (on_this_network=False) resolves cloud default (4), not local (1).
    _ep, cap = SR.resolve_seat_streams(p, "custom", "gpt-custom", on_this_network=False)
    assert cap == 4

    # 3. worker_ctx propagates rehearsal_id & device_id; Lead-seat preserves Lead AccountPin.
    seen_ctx: list[Any] = []
    seen_pin: list[Any] = []
    real_invoke = p.registry.invoke

    async def spy_invoke(name, args, ctx, perms, **kw):
        seen_ctx.append(ctx)
        return await real_invoke(name, args, ctx, perms, **kw)

    p.registry.invoke = spy_invoke

    async def fake_complete(*, messages, system="", tools=None, provider=None, model=None, **kw):
        seen_pin.append(current_pin())
        if len(seen_pin) == 1:
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="",
                    tool_calls=[ToolCall(id="lf1", name="list_files", arguments={"path": "."})],
                    usage={"input_tokens": 10, "output_tokens": 5},
                ),
            )
        return SimpleNamespace(
            provider=provider,
            model=model,
            response=LLMResponse(text="@coordinator [done] ok", usage={"input_tokens": 10, "output_tokens": 5}),
        )

    p.router.complete = fake_complete
    parent_ctx = SimpleNamespace(
        session_id=f"build:{sid}",
        project_id="proj-1",
        device_id="dev_abc123",
        rehearsal_id="reh_999",
    )
    runner = SR.make_worker_step_runner(
        platform=p,
        thread_id=sid,
        turn_id="turn-ctx",
        parent_ctx=parent_ctx,
        worker_tools=("list_files",),
        overrides={},
        armed_grant={"list_files"},
        card_grants=set(),
        approval_mode="ask_first",
        low_trust_fn=lambda: False,
        local_only=False,
        stream_lane=True,
    )
    lead_seat = SW.ModelSeat(
        seat_id="lead",
        role_kind="lead",
        member_name="coordinator",
        provider="codex-cli",
        model="gpt-6-astra",
        account="",
        endpoint_key="codex-cli:gpt-6-astra",
        max_streams=4,
    )
    board = SwarmBoard(p.config.home, sid, "turn-ctx")
    pin = AccountPin(profile_id="lead-codex-prof", ij_provider="codex-cli")
    ptok = set_pin(pin)
    try:
        res = await runner(
            SW.WorkerStepRequest(
                worker_name="lead-helper",
                swarm_role="doer",
                seat=lead_seat,
                workspace=work,
                worktree_branch="",
                brief="Check ctx",
                inbox=[{"seq": 1, "time": "10:00:00", "agent": "coordinator", "text": "@lead-helper go"}],
                history=[],
                step_index=1,
                session_id="swarm-ctx",
                board=board,
                swarm=None,  # type: ignore[arg-type]
                stream_lease=SimpleNamespace(slot_id=0),
            )
        )
    finally:
        reset_pin(ptok)

    assert res.ok is True
    assert seen_pin[0] == pin
    assert seen_ctx and seen_ctx[0].device_id == "dev_abc123"
    assert seen_ctx[0].rehearsal_id == "reh_999"


@pytest.mark.asyncio
async def test_worker_spend_checks_refuse_git_config_write_and_peer_gone_words(tmp_path, monkeypatch):
    """CI static-gate follow-up proofs (#184):
    1. A Swarm worker attempting write_file('.git/config', ...) is refused via
       tools.base.spend_checks_for ('.git/config' stays untouched).
    2. A model a paired computer stopped sharing (egress.peer_gone_name) is
       refused with peer_gone_words in BOTH seats_from_team and run_worker_step
       instead of misreporting it as leaving the network."""
    p = build_platform(str(tmp_path / "home"))
    p.config.ollama_base_url = "http://127.0.0.1:11434"
    p.providers.configure_local(
        ollama_base_url="http://127.0.0.1:11434",
        ollama_model="qwen3:8b",
        custom_base_url="",
        custom_model="",
    )
    repo = _init_git_repo(tmp_path / "repo-git-guard")
    git_cfg = repo / ".git" / "config"
    orig_git_cfg = git_cfg.read_text(encoding="utf-8")

    calls_n = 0

    async def fake_complete(*, messages, system="", tools=None, provider=None, model=None, **kw):
        nonlocal calls_n
        calls_n += 1
        if calls_n == 1:
            return SimpleNamespace(
                provider=provider,
                model=model,
                response=LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(
                            id="g1",
                            name="write_file",
                            arguments={"path": ".git/config", "content": "[core]\n\thacked = true\n"},
                        )
                    ],
                    usage={"input_tokens": 20, "output_tokens": 8},
                ),
            )
        return SimpleNamespace(
            provider=provider,
            model=model,
            response=LLMResponse(text="@coordinator [done] checked", usage={"input_tokens": 20, "output_tokens": 5}),
        )

    p.router.complete = fake_complete
    parent_ctx = SimpleNamespace(session_id="build:t-gg", project_id=None)
    runner = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-gg",
        turn_id="turn-gg",
        parent_ctx=parent_ctx,
        worker_tools=("read_file", "write_file"),
        overrides={},
        armed_grant={"read_file", "write_file"},
        card_grants=set(),
        approval_mode="yolo",
        low_trust_fn=lambda: False,
        local_only=False,
        stream_lane=True,
    )
    board = SwarmBoard(p.config.home, "t-gg", "turn-gg")
    seat = SW.ModelSeat(
        seat_id="worker:w",
        role_kind="worker",
        member_name="w",
        provider="ollama",
        model="qwen3:8b",
        on_this_network=True,
        endpoint_key="http://127.0.0.1:11434",
        max_streams=1,
    )
    res = await runner(
        SW.WorkerStepRequest(
            worker_name="doer-gg",
            swarm_role="doer",
            seat=seat,
            workspace=repo,
            worktree_branch="",
            brief="Try editing .git/config",
            inbox=[{"seq": 1, "time": "10:00:00", "agent": "coordinator", "text": "@doer-gg edit"}],
            history=[],
            step_index=1,
            session_id="swarm-gg",
            board=board,
            swarm=None,  # type: ignore[arg-type]
            stream_lease=SimpleNamespace(slot_id=0),
        )
    )
    assert res.ok is True
    assert git_cfg.read_text(encoding="utf-8") == orig_git_cfg
    tool_msgs = [e["content"] for e in res.history_delta if e["role"] == "tool"]
    assert any("requires your direct approval" in m for m in tool_msgs)
    # Check.words (rich human-readable reason, not bare "guarded" / fallback) surfaced:
    assert any("git" in m.lower() for m in tool_msgs)

    # 1b. An UNARMED call (e.g. read-only reviewer hallucinating write_file('.git/config'))
    # MUST NOT run spend_checks_for and MUST receive ToolRegistry's canonical "not armed" refusal.
    calls_n = 0
    res_unarmed = await runner(
        SW.WorkerStepRequest(
            worker_name="rev-unarmed",
            swarm_role="reviewer",
            seat=seat,
            workspace=repo,
            worktree_branch="",
            brief="Read-only review",
            inbox=[{"seq": 2, "time": "10:00:01", "agent": "coordinator", "text": "@rev-unarmed check"}],
            history=[],
            step_index=1,
            session_id="swarm-gg-rev",
            board=board,
            swarm=None,  # type: ignore[arg-type]
            stream_lease=SimpleNamespace(slot_id=0),
        )
    )
    assert res_unarmed.ok is True
    assert git_cfg.read_text(encoding="utf-8") == orig_git_cfg
    unarmed_msgs = [e["content"] for e in res_unarmed.history_delta if e["role"] == "tool"]
    assert any("is not one of this agent's tools" in m for m in unarmed_msgs)
    assert not any("requires your direct approval" in m for m in unarmed_msgs)

    # 2. Gone paired-computer model reports peer_gone_words BEFORE Local-only check
    # in BOTH seats_from_team(local_only=True) AND run_worker_step(local_only=True)!
    monkeypatch.setattr(_egress, "peer_gone_name", lambda prov, mgr=None: "desk" if prov == "peer-desk" else "")
    p.agents_registry.register(
        "deskbox",
        "Desk coder",
        [],
        provider="peer-desk",
        model="qwen3:32b",
        roles=["code"],
    )
    with pytest.raises(SW.SwarmRefused, match="desk"):
        SW.seats_from_team(
            p,
            T.SessionTeam(workers=("deskbox",), mode="swarm"),
            lead_provider="ollama",
            lead_model="qwen3:8b",
            local_only=True,
        )

    runner_local_only = SR.make_worker_step_runner(
        platform=p,
        thread_id="t-gg",
        turn_id="turn-gg",
        parent_ctx=parent_ctx,
        worker_tools=("read_file",),
        overrides={},
        armed_grant={"read_file"},
        card_grants=set(),
        approval_mode="ask_first",
        low_trust_fn=lambda: False,
        local_only=True,
        stream_lane=True,
    )
    gone_seat = SW.ModelSeat(
        seat_id="worker:deskbox",
        role_kind="worker",
        member_name="deskbox",
        provider="peer-desk",
        model="qwen3:32b",
        endpoint_key="peer-desk:qwen3:32b",
        max_streams=1,
    )
    res_gone = await runner_local_only(
        SW.WorkerStepRequest(
            worker_name="doer-gone",
            swarm_role="doer",
            seat=gone_seat,
            workspace=repo,
            worktree_branch="",
            brief="Try gone peer under local_only=True",
            inbox=[{"seq": 3, "time": "10:00:02", "agent": "coordinator", "text": "@doer-gone go"}],
            history=[],
            step_index=1,
            session_id="swarm-gone",
            board=board,
            swarm=None,  # type: ignore[arg-type]
            stream_lease=SimpleNamespace(slot_id=0),
        )
    )
    assert res_gone.ok is False
    assert "desk" in res_gone.error.lower()
    assert "leaves this network" not in res_gone.error.lower()

    # 3. Rehearsal gate holds swarm_plan & swarm_post, and swarm_read skips mark_read during rehearsal.
    from iron_jarvis.tools import rehearsal as _reh
    from iron_jarvis.tools.base import ToolContext

    assert _reh.holds(p.registry.get("swarm_plan")) is True
    assert _reh.holds(p.registry.get("swarm_post")) is True
    assert _reh.holds(p.registry.get("swarm_read")) is False
    assert _reh.holds(p.registry.get("swarm_wait")) is False

    async def _noop_step(req):
        return SW.WorkerStepResult(ok=True)

    sw_reh = SW.SwarmSession(
        home=p.config.home,
        thread_id="t-reh",
        turn_id="turn-reh",
        workspace=repo,
        team=T.SessionTeam(workers=("deskbox",), mode="swarm"),
        seats=[seat],
        run_worker_step=_noop_step,
        stall_timeout_s=None,
    )
    sw_reh.post_as("coordinator", "Hello board")
    mark_read_called = []
    sw_reh.board.mark_read = lambda *a, **kw: mark_read_called.append((a, kw))  # type: ignore[method-assign]
    stok = SW.set_swarm(sw_reh)
    atok = SW.set_actor("coordinator")
    try:
        reh_ctx = ToolContext(
            workspace=repo,
            session_id="build:t-reh",
            agent_run_id="run-reh",
            config=p.config,
            event_bus=p.event_bus,
            engine=p.engine,
            rehearsal_id="reh_test_1",
        )
        r_read = await p.registry.invoke(
            "swarm_read",
            {"since": 0},
            reh_ctx,
            p.permissions,
            allowed_names={"swarm_read"},
        )
        assert r_read.ok is True
        assert "Hello board" in r_read.output
        assert mark_read_called == []
    finally:
        SW.reset_actor(atok)
        SW.reset_swarm(stok)
        await sw_reh.close()
