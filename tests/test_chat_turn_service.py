"""Characterization tests for the chat TURN (Pair T, v1.136.0 keystone).

Written against POST /chat BEFORE the turn was extracted into
``daemon/chat_turn.run_chat_turn`` — every test here captures CURRENT
behavior, so the whole file must pass unchanged on both sides of the move.
That is the point of characterization: the refactor is proven mechanical.

Idiom: ``platform.router.complete`` is monkeypatched to return a
``RouteResult`` per round (the same pattern tests/test_chat_armed_tools_perm.py
uses), so every test is hermetic and deterministic.

The tail of the file (post-move additions, clearly marked) covers the three
ADDITIVE route tweaks Pair T ships alongside the lift: owner/comm_channel/
comm_display on the thread GETs, and the PUT 409 guard for daemon-owned
threads.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from iron_jarvis.daemon.app import create_app
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from tests._fakes.sent import own_words, with_beside


def _client(tmp_path) -> TestClient:
    return TestClient(create_app(str(tmp_path)))


def _png(path) -> None:
    from PIL import Image

    Image.new("RGB", (2, 2), (255, 0, 0)).save(path, format="PNG")


def _text_route(text: str, usage: dict | None = None) -> RouteResult:
    resp = LLMResponse(text=text)
    if usage is not None:
        resp.usage = usage
    return RouteResult(resp, "mock", "mock")


# --- history passthrough ------------------------------------------------------


def test_history_passthrough_and_cap(tmp_path, monkeypatch):
    """The client owns the history; the turn forwards it VERBATIM to the model,
    roles preserved (unknown roles -> user), bounded by what the answering
    model can actually hold.

    CONTRACT CHANGE (v1.146.0): the bound used to be a flat ``messages[-30:]``
    — a count standing in for a size, which silently forgot turn 31 on a 200k
    model and still overflowed an 8k one. It is now
    ``context.budget.plan_history``: a token budget against the resolved
    window, with ``MAX_MESSAGES`` (60) as a pathological-replay guard. So 35
    short messages now arrive INTACT where they used to be cut to 30, and the
    small-window trimming this replaced it with is pinned in
    tests/test_context_budget_v1146.py.
    """
    client = _client(tmp_path)
    platform = client.app.state.platform
    seen = {}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        seen["messages"] = list(messages)
        seen["task_class"] = task_class
        return _text_route("ok")

    monkeypatch.setattr(platform.router, "complete", fake_complete)

    history = []
    for i in range(34):
        role = "user" if i % 2 == 0 else "assistant"
        history.append({"role": role, "content": f"msg-{i}"})
    history.append({"role": "user", "content": "the live question"})

    r = client.post("/chat", json={"messages": history})
    assert r.status_code == 200
    got = seen["messages"]
    assert len(got) == 35                      # short turns all fit the window
    assert got[0].content == "msg-0"           # ...so nothing was dropped
    assert own_words(got[-1].content) == "the live question"  # release 7: beside it rides the date
    assert got[-1].role == "user"
    assert got[0].role == "user"               # msg-0 (even index) was the user
    assert got[1].role == "assistant" and got[1].content == "msg-1"
    assert seen["task_class"] == "chat"
    # Nothing was cut, so the reply carries no context note.
    assert r.json()["reply"] == "ok"
    assert r.json()["context"]["dropped"] == 0


# --- skill invocation ---------------------------------------------------------


def test_unknown_skill_is_a_404(tmp_path, monkeypatch):
    client = _client(tmp_path)
    platform = client.app.state.platform

    async def fake_complete(**kw):  # must never be reached
        raise AssertionError("the model was called for an unknown skill")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "skill": "does-not-exist-xyz",
        },
    )
    assert r.status_code == 404
    assert "does-not-exist-xyz" in r.json()["detail"]


def test_skill_playbook_is_injected_into_the_system_prompt(tmp_path, monkeypatch):
    client = _client(tmp_path)
    platform = client.app.state.platform
    seen = {}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        seen["system"] = with_beside(system, messages)
        return _text_route("done")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "redact the attached"}],
            "skill": "pii-redaction",  # a shipped builtin skill
        },
    )
    assert r.status_code == 200
    assert "# Skill invoked by the user" in seen["system"]
    assert "FOLLOW this playbook" in seen["system"]
    assert r.json()["skill"] == "pii-redaction"


# --- armed tools: execution + round-2 feedback --------------------------------


def test_armed_tool_executes_and_result_feeds_round_2(tmp_path, monkeypatch):
    root = tmp_path / "work"
    root.mkdir()
    img = root / "pic.png"
    _png(img)

    client = _client(tmp_path)
    pid = client.post("/projects", json={"name": "Img", "root": str(root)}).json()["id"]
    platform = client.app.state.platform
    seen = {"round2": ""}
    n = {"i": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        n["i"] += 1
        if n["i"] == 1:
            return RouteResult(
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(id="t1", name="image_info",
                                 arguments={"path": str(img)})
                    ],
                ),
                "mock", "mock",
            )
        seen["round2"] = " ".join(
            (m.content or "") for m in messages if m.role == "tool"
        )
        return _text_route("Looked at it.")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "inspect pic.png"}],
            "project_id": pid,
            "tools": ["image_info"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    # The tool RAN, and its real output reached the model in round 2.
    assert "PNG" in seen["round2"] and "2x2" in seen["round2"]
    assert "image_info" in body["tools_used"]
    assert body["reply"] == "Looked at it."


# --- the escalate exit --------------------------------------------------------


def test_escalate_exit_stops_the_turn_with_reason(tmp_path, monkeypatch):
    client = _client(tmp_path)
    platform = client.app.state.platform
    n = {"i": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        n["i"] += 1
        return RouteResult(
            LLMResponse(
                text="Handing this off.",
                tool_calls=[
                    ToolCall(id="e1", name="escalate_to_agent",
                             arguments={"reason": "needs to edit several files"})
                ],
            ),
            "mock", "mock",
        )

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat", json={"messages": [{"role": "user", "content": "refactor the app"}]}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["escalate"] is True
    assert body["escalate_reason"] == "needs to edit several files"
    assert body["reply"] == "Handing this off."
    assert body["tools_used"] == []      # the exit never executes anything
    assert n["i"] == 1                   # the turn stopped on the exit


def test_round_budget_exhaustion_forces_escalate_with_stopped_note(
    tmp_path, monkeypatch
):
    """A model that keeps asking for tools runs out of road: the LAST round is
    completion-only, its unexecuted calls are skipped with an honest note, and
    the turn escalates."""
    from iron_jarvis.daemon.routes.chat import _MAX_TOOL_ROUNDS

    client = _client(tmp_path)
    platform = client.app.state.platform
    completions = {"n": 0}
    invoked = {"n": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        completions["n"] += 1
        return RouteResult(
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(id=str(completions["n"]), name="list_folder",
                             arguments={"path": "."})
                ],
                usage={"input_tokens": 10, "output_tokens": 5},
            ),
            "mock", "mock",
        )

    real_invoke = platform.registry.invoke

    async def spy_invoke(*a, **kw):
        invoked["n"] += 1
        return await real_invoke(*a, **kw)

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.registry, "invoke", spy_invoke)

    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "explore everything"}],
            "tools": ["list_folder"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["escalate"] is True
    assert body["escalate_reason"]       # forced escalation carries a reason
    assert completions["n"] == _MAX_TOOL_ROUNDS       # budget fully used…
    assert invoked["n"] == _MAX_TOOL_ROUNDS - 1       # …last round never runs tools
    assert f"I stopped after {_MAX_TOOL_ROUNDS - 1} model calls" in body["reply"]
    assert "not run" in body["reply"]


# --- the workflow-draft exit --------------------------------------------------


def test_workflow_draft_exit_returns_the_sanitized_draft(tmp_path, monkeypatch):
    client = _client(tmp_path)
    platform = client.app.state.platform

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        return RouteResult(
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        id="w1", name="workflow_draft",
                        arguments={
                            "name": "Weekly Report!!",
                            "description": "compile the weekly report",
                            "steps": [
                                {"name": "Gather", "agent": "researcher",
                                 "task": "collect the numbers"},
                                {"name": "Write", "agent": "nonsense-agent",
                                 "task": "write it up"},
                            ],
                        },
                    )
                ],
            ),
            "mock", "mock",
        )

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat",
        json={"messages": [{"role": "user", "content": "every friday compile…"}]},
    )
    assert r.status_code == 200
    body = r.json()
    draft = body["workflow_draft"]
    assert draft is not None
    assert draft["name"] == "Weekly-Report"          # slugged to a safe charset
    assert draft["description"] == "compile the weekly report"
    assert [s["name"] for s in draft["steps"]] == ["Gather", "Write"]
    assert draft["steps"][0]["agent"] == "researcher"
    assert draft["steps"][1]["agent"] == "builder"   # unknown agent coerced
    assert all(s["tool"] is None for s in draft["steps"])
    assert body["escalate"] is False
    # A draft exit is a SUCCESS: no "(no reply)" placeholder for the card.
    assert body["reply"] == ""


# --- denied tools are reported honestly ---------------------------------------


def test_denied_armed_tool_gets_a_note_and_stays_out_of_tools_used(
    tmp_path, monkeypatch
):
    from iron_jarvis.tools.base import ToolResult

    client = _client(tmp_path)
    platform = client.app.state.platform
    n = {"i": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        n["i"] += 1
        if n["i"] == 1:
            return RouteResult(
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(id="d1", name="image_info",
                                 arguments={"path": "x.png"})
                    ],
                ),
                "mock", "mock",
            )
        return _text_route("Could not inspect it.")

    async def deny_invoke(*a, **kw):
        return ToolResult(ok=False, error="permission denied: images")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    monkeypatch.setattr(platform.registry, "invoke", deny_invoke)

    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "inspect x.png"}],
            "tools": ["image_info"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["tools_used"] == []      # a denied call is not honestly "used"
    # v1.358.0 (G41, on purpose): the built-in reads in tool words, not its id.
    # v1.388.0 (12A, on purpose): every built-in's words come from ONE table
    # (agents/mission.card_words, generated into builtinToolWords.ts), where
    # image_info is "read a file".
    assert "Jarvis couldn't read a file (permission denied)" in body["reply"]


# --- response contract --------------------------------------------------------


def test_response_dict_keys_exactly(tmp_path, monkeypatch):
    client = _client(tmp_path)
    platform = client.app.state.platform

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        return _text_route("hello")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post("/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200
    body = r.json()
    # v1.139.0 (capability roster): the response dict grew EXACTLY ONE key —
    # "escalate_agent" (the validated roster target; None = caller default).
    # This is the one deliberate, pinned contract change of that arc.
    # v1.146.0 (context protection): one more — "context", what the turn cost
    # against the answering model's window. Additive; the composer's headroom
    # meter is its only consumer, and the SSE done frame carries the same shape.
    # v1.165.0 (route disclosure): one more — "route", the server-side truth of
    # WHO answered and WHY ({requested, provider, model, reason}); top-level
    # provider/model are untouched. Same object in the SSE done frame; the
    # semantics are pinned by tests/test_route_disclosure_v1165.py.
    # v1.199.0 (doors): one more — "doors", server-derived links into the
    # surface a SUCCESSFUL creating tool changed ([{href, label}], deduped,
    # capped at 4, always present). Same key in the SSE done frame; the
    # semantics are pinned by tests/test_doors_v1199.py.
    # v1.202.0 (envelope): one more — "adapted", the capability-envelope
    # adaptation disclosure ({model, changes} | null, always present — null
    # on every trusted/unmeasured route). Same key in the SSE done frame; the
    # semantics are pinned by tests/test_chat_envelope_v1202.py.
    # v1.282.0 (remembered): one more — "remembered", the preference sentences
    # a successful remember_preference call kept this turn ([str], always
    # present). Same key in the SSE done frame; the semantics are pinned by
    # tests/test_remembered_receipt_v1282.py.
    # v1.298.0 (trust): three more — "trust" ("full" | "low"), "trust_reason"
    # (one sentence or ""), "trust_note" ("low trust: <n> tools kept away" |
    # null) — the posture the turn ran under, always present. Same keys in
    # the SSE done frame; semantics pinned by tests/test_trust_posture_v1298.py.
    # v1.300.0 (subscription cost): one more — "usage" ({input_tokens,
    # output_tokens} always; cache counts / cost_usd / list_price_equivalent
    # only when known), built by the SAME `_usage_frame` the SSE done frame
    # uses. Semantics pinned by tests/test_subscription_cost_v1300.py.
    # v1.305.0 (preferences you approve): one more — "suggestion" ({id, text,
    # count, quotes, since} | null, always present) — a repeated correction
    # becomes ONE proposed preference. Same key in the SSE done frame;
    # semantics pinned by tests/test_preferences_v1305.py.
    assert set(body.keys()) == {
        "reply", "provider", "model", "attached", "images", "skill",
        "tools_used", "documents", "auto_armed", "escalate",
        "escalate_reason", "escalate_agent", "workflow_draft", "context",
        "route", "doors", "adapted", "remembered",
        "trust", "trust_reason", "trust_note", "usage", "suggestion",
        # Calm UI redesign S3/S4: one more — "config_cards" ([{kind:
        # "change"|"secret", ...}], always present): the settings a turn
        # changed (with their Undo handle) and the credential cards it asked
        # for. Same key in the SSE done frame; semantics pinned by
        # tests/test_settings_chat_tools_v1321.py.
        "config_cards",
        # v1.406.0: one more — "brain" (the Brain Profile receipt, null when
        # no profile applies; always present, LAST). Same key in the SSE done
        # frame; semantics pinned by tests/test_brain_profiles_v1406.py.
        "brain",
        # v1.323.0: two more — "thinking" (the model's display-only reasoning,
        # "" when none, capped at 20,000 chars) and "truncated" (bool, always
        # present: the final answer ran out of output tokens). Semantics
        # pinned by tests/test_chat_thinking_v1323.py and
        # tests/test_chat_truncated_v1323.py.
        "thinking", "truncated",
        # v1.324.0: one more — "resources" ([{pack, uri, ok, note}], always
        # present): what the user attached from their apps this turn. Same
        # key in the SSE done frame; tests/test_mcp_chat_lane_v1324.py.
        "resources",
        # v1.326.0: one more — "folder_rules" ([str], always present): the
        # project folder's instruction files (AGENTS.md / CLAUDE.md / *.local)
        # this turn injected. Same key in the SSE done frame;
        # tests/test_chat_folder_rules_v1326.py.
        "folder_rules",
        # v1.326.0: "thread_refs" ([{id, title, chars, ok, note}], always
        # present): the saved chats @-referenced this turn;
        # tests/test_chat_thread_refs_v1326.py.
        "thread_refs",
        # v1.355.0: two more — "refit" ({dropped} | null, always present:
        # older messages left out to retry a too-long refusal) and "approved"
        # ([{tool, decision, count?}], always present, always [] on this
        # lane — it never cards). Same keys in the SSE done frame;
        # tests/test_chat_receipts_v13550.py.
        "refit", "approved",
        # v1.433.0 (A15, moved on purpose): one more — "denied_tools" ([str],
        # always present): the calls the permission engine refused. The SSE
        # done frame has carried it since v1.165.0; the chat page's POST
        # fallback reads it. tests/test_wave1_chat_post_v14330.py.
        "denied_tools",
        # v1.499.0: one more — "client_question" ({id, name, folders, work} |
        # null, always present): "Is Hartleys a client?" under the reply. Same
        # key on the SSE done frame; pinned by tests/test_clients_lanes_v1499.py.
        "client_question",
        # Next leaps 15-a: one more — "used" ([{kind, id, label, when, href,
        # fix, shaped}], always present, [] when nothing): what the turn was
        # given from memory. Same key on the SSE done frame; pinned by
        # tests/test_next_leaps_15a_used_receipt.py. And "used_more" (int,
        # always present, 0 when none): how many more it was given than
        # "used" names (the cap of 24).
        "used",
        "used_more",
        # 17-b: one more — "review_line" ({night, made, href} | null, always
        # present): "3 suggestions from last night" under the first reply
        # after last night's review rang. Same key on the SSE done frame;
        # pinned by tests/test_next_leaps_17b_morning_line.py.
        "review_line",
        # 03-b: one more — "work_notice" ({id, title, facts, kind, how} |
        # null, always present): a waiting suggestion about exactly this
        # chat's folder under ONE reply. Same key on the SSE done frame;
        # pinned by tests/test_work_notice_line.py.
        "work_notice",
        # 19-c: one more — "repeat_line" ({id, times} | null, always
        # present): "This is the third time you've done this" under the
        # reply. Same key on the SSE done frame; pinned by
        # tests/test_next_leaps_19c_moment.py.
        "repeat_line",
    }
    assert body["used"] == [] and body["used_more"] == 0
    assert body["client_question"] is None
    assert body["review_line"] is None
    assert body["work_notice"] is None
    assert body["repeat_line"] is None
    assert body["refit"] is None and body["approved"] == []
    assert body["thread_refs"] == []
    assert body["folder_rules"] == []
    assert body["remembered"] == []
    assert body["suggestion"] is None
    assert body["trust"] == "full" and body["trust_reason"] == "" and body["trust_note"] is None
    assert body["reply"] == "hello"
    assert body["provider"] == "mock" and body["model"] == "mock"
    assert body["attached"] == 0 and body["images"] == 0
    assert body["skill"] is None
    assert body["tools_used"] == [] and body["documents"] == []
    assert body["doors"] == []
    assert body["auto_armed"] == []
    assert body["escalate"] is False and body["escalate_reason"] == ""
    assert body["escalate_agent"] is None
    assert body["workflow_draft"] is None
    assert body["context"]["dropped"] == 0 and body["context"]["window"] > 0


def test_empty_messages_is_a_400(tmp_path):
    client = _client(tmp_path)
    assert client.post("/chat", json={"messages": []}).status_code == 400


# --- usage ledger -------------------------------------------------------------


def test_usage_agentrun_row_written_for_the_whole_turn(tmp_path, monkeypatch):
    """A multi-round tool turn persists ONE AgentRun(session_id="chat") row
    carrying the summed token usage across every completed round."""
    root = tmp_path / "w"
    root.mkdir()
    img = root / "p.png"
    _png(img)

    client = _client(tmp_path)
    pid = client.post("/projects", json={"name": "U", "root": str(root)}).json()["id"]
    platform = client.app.state.platform
    n = {"i": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        n["i"] += 1
        if n["i"] == 1:
            return RouteResult(
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(id="u1", name="image_info",
                                 arguments={"path": str(img)})
                    ],
                    usage={"input_tokens": 10, "output_tokens": 5},
                ),
                "mock", "mock",
            )
        return _text_route("done", usage={"input_tokens": 10, "output_tokens": 5})

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "inspect p.png"}],
            "project_id": pid,
            "tools": ["image_info"],
        },
    )
    assert r.status_code == 200

    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import AgentRun

    with session_scope(platform.engine) as db:
        rows = [x for x in db.exec(select(AgentRun)) if x.session_id == "chat"]
    assert len(rows) == 1
    run = rows[0]
    assert run.state.value == "completed"
    assert run.steps == 2                      # two billed completions
    assert run.input_tokens == 20 and run.output_tokens == 10
    assert run.provider == "mock" and run.model == "mock"


# --- the 502 contract: usage persisted BEFORE the failure surfaces ------------


def test_router_failure_is_502_and_persists_the_partial_usage(tmp_path, monkeypatch):
    """A round-2 failure returns 502 with the raw error as detail, and the
    round that DID complete is still billed to the ledger (state=failed) —
    the persist-then-raise order from before the extraction."""
    root = tmp_path / "w2"
    root.mkdir()
    img = root / "q.png"
    _png(img)

    client = _client(tmp_path)
    pid = client.post("/projects", json={"name": "F", "root": str(root)}).json()["id"]
    platform = client.app.state.platform
    n = {"i": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        n["i"] += 1
        if n["i"] == 1:
            return RouteResult(
                LLMResponse(
                    text="",
                    tool_calls=[
                        ToolCall(id="f1", name="image_info",
                                 arguments={"path": str(img)})
                    ],
                    usage={"input_tokens": 11, "output_tokens": 7},
                ),
                "mock", "mock",
            )
        raise RuntimeError("provider melted mid-turn")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "inspect q.png"}],
            "project_id": pid,
            "tools": ["image_info"],
        },
    )
    assert r.status_code == 502
    assert "provider melted mid-turn" in r.json()["detail"]

    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import AgentRun

    with session_scope(platform.engine) as db:
        rows = [x for x in db.exec(select(AgentRun)) if x.session_id == "chat"]
    assert len(rows) == 1                    # round 1 was billed despite the 502
    run = rows[0]
    assert run.state.value == "failed"
    assert run.steps == 1
    assert run.input_tokens == 11 and run.output_tokens == 7


# --- the unarmed-loop break (the ctx/tool_ws reachability guarantee) ----------


def test_hallucinated_tool_call_with_nothing_armed_ends_the_turn_cleanly(
    tmp_path, monkeypatch
):
    """No tools armed: ``ctx``/``tool_ws`` are never defined, and the loop is
    guaranteed to break on ``not armed`` BEFORE any invoke — so a model that
    hallucinates a tool call anyway must yield a clean 200 (its text as the
    reply, nothing 'used'), never a NameError-turned-502. Pins the exact
    ordering gotcha called out in the extraction spec."""
    client = _client(tmp_path)
    platform = client.app.state.platform
    n = {"i": 0}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        n["i"] += 1
        return RouteResult(
            LLMResponse(
                text="I would list the files.",
                tool_calls=[
                    ToolCall(id="h1", name="list_folder", arguments={"path": "."})
                ],
            ),
            "mock", "mock",
        )

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat", json={"messages": [{"role": "user", "content": "list my files"}]}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["reply"] == "I would list the files."
    assert body["tools_used"] == []
    assert body["escalate"] is False
    assert n["i"] == 1                       # the break fired on round 1


# --- project spine ------------------------------------------------------------


def test_project_spine_block_injected_when_project_id_set(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    client = _client(tmp_path)
    pid = client.post(
        "/projects", json={"name": "Tax Season", "root": str(root)}
    ).json()["id"]
    pr = client.patch(
        f"/projects/{pid}", json={"instructions": "Always cite the tax code section."}
    )
    assert pr.status_code == 200
    platform = client.app.state.platform
    seen = {}

    async def fake_complete(*, provider=None, model=None, system, messages, tools,
                            task_class):
        seen["system"] = with_beside(system, messages)
        return _text_route("ok")

    monkeypatch.setattr(platform.router, "complete", fake_complete)
    r = client.post(
        "/chat",
        json={
            "messages": [{"role": "user", "content": "what about form 8829?"}],
            "project_id": pid,
        },
    )
    assert r.status_code == 200
    assert "# Project: Tax Season" in seen["system"]
    assert "Always cite the tax code section." in seen["system"]

    # And WITHOUT a project_id the block stays out (main chat is agnostic).
    r2 = client.post(
        "/chat", json={"messages": [{"role": "user", "content": "hello"}]}
    )
    assert r2.status_code == 200
    assert "# Project:" not in seen["system"]


# =============================================================================
# POST-MOVE ADDITIONS (not characterization): the three additive route tweaks
# Pair T ships in routes/chat.py for the comm-thread arc — owner/comm_channel/
# comm_display on the thread GETs, and the PUT 409 guard for daemon-owned
# threads. Assertions are getattr-tolerant of the additive columns.
# =============================================================================


def _mk_daemon_thread(platform) -> str:
    """Insert a daemon-owned thread directly (the comm layer's job); returns
    its id. Uses model kwargs when the additive columns exist."""
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ChatThreadRecord

    kwargs = {}
    if "owner" in ChatThreadRecord.model_fields:
        kwargs = {"owner": "daemon", "comm_channel": "telegram",
                  "comm_display": "Val"}
    rec = ChatThreadRecord(
        title="Telegram · Val",
        messages_json='[{"role": "user", "content": "hi from the phone"}]',
        **kwargs,
    )
    with session_scope(platform.engine) as db:
        db.add(rec)
        db.commit()
        db.refresh(rec)
        return rec.id


def test_thread_routes_carry_additive_comm_fields(tmp_path):
    client = _client(tmp_path)
    # A normal user-created thread defaults to owner "user", no comm binding.
    tid = client.put(
        "/chat/threads/new",
        json={"messages": [{"role": "user", "content": "hello"}]},
    ).json()["id"]

    rows = client.get("/chat/threads").json()["threads"]
    row = next(t for t in rows if t["id"] == tid)
    assert row["owner"] == "user"
    assert row["comm_channel"] == "" and row["comm_display"] == ""

    detail = client.get(f"/chat/threads/{tid}").json()
    assert detail["owner"] == "user"
    assert detail["comm_channel"] == "" and detail["comm_display"] == ""


def test_daemon_thread_surfaces_its_comm_binding(tmp_path):
    import pytest

    from iron_jarvis.core.models import ChatThreadRecord

    if "owner" not in ChatThreadRecord.model_fields:
        pytest.skip("owner column not landed yet (Pair M)")
    client = _client(tmp_path)
    tid = _mk_daemon_thread(client.app.state.platform)

    row = next(
        t for t in client.get("/chat/threads").json()["threads"] if t["id"] == tid
    )
    assert row["owner"] == "daemon"
    assert row["comm_channel"] == "telegram" and row["comm_display"] == "Val"
    detail = client.get(f"/chat/threads/{tid}").json()
    assert detail["owner"] == "daemon"


def test_put_messages_write_on_daemon_thread_is_409(tmp_path):
    import pytest

    from iron_jarvis.core.models import ChatThreadRecord

    if "owner" not in ChatThreadRecord.model_fields:
        pytest.skip("owner column not landed yet (Pair M)")
    client = _client(tmp_path)
    platform = client.app.state.platform
    tid = _mk_daemon_thread(platform)

    r = client.put(
        f"/chat/threads/{tid}",
        json={"messages": [{"role": "user", "content": "clobber attempt"}]},
    )
    assert r.status_code == 409
    assert r.json()["detail"] == (
        "This thread is managed by a messaging destination"
        " — reply from the thread instead."
    )
    # The daemon's copy was NOT clobbered.
    detail = client.get(f"/chat/threads/{tid}").json()
    assert detail["messages"] == [{"role": "user", "content": "hi from the phone"}]


def test_put_metadata_edits_on_daemon_thread_still_allowed(tmp_path):
    import pytest

    from iron_jarvis.core.models import ChatThreadRecord

    if "owner" not in ChatThreadRecord.model_fields:
        pytest.skip("owner column not landed yet (Pair M)")
    client = _client(tmp_path)
    tid = _mk_daemon_thread(client.app.state.platform)

    r = client.put(
        f"/chat/threads/{tid}",
        json={"title": "Val (phone)", "persona": "concise", "project_id": None},
    )
    assert r.status_code == 200
    detail = client.get(f"/chat/threads/{tid}").json()
    assert detail["title"] == "Val (phone)"
    assert detail["persona"] == "concise"
    # Messages untouched by a metadata-only edit.
    assert detail["messages"] == [{"role": "user", "content": "hi from the phone"}]


def test_put_user_thread_contract_unchanged(tmp_path):
    """User-owned threads keep the long-standing rules: messages required
    (400 without), full-array replace with it."""
    client = _client(tmp_path)
    tid = client.put(
        "/chat/threads/new",
        json={"messages": [{"role": "user", "content": "hello"}]},
    ).json()["id"]
    assert client.put(f"/chat/threads/{tid}", json={"title": "x"}).status_code == 400
    r = client.put(
        f"/chat/threads/{tid}",
        json={"messages": [{"role": "user", "content": "hello"},
                           {"role": "assistant", "content": "hi!"}]},
    )
    assert r.status_code == 200
    assert len(client.get(f"/chat/threads/{tid}").json()["messages"]) == 2


def test_delete_stays_allowed_for_daemon_threads(tmp_path):
    import pytest

    from iron_jarvis.core.models import ChatThreadRecord

    if "owner" not in ChatThreadRecord.model_fields:
        pytest.skip("owner column not landed yet (Pair M)")
    client = _client(tmp_path)
    tid = _mk_daemon_thread(client.app.state.platform)
    assert client.delete(f"/chat/threads/{tid}").status_code == 200
    assert client.get(f"/chat/threads/{tid}").status_code == 404
