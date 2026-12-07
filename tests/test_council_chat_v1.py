"""Next leaps 23-c — THE COUNCIL, ASKED IN CHAT
(``settings/records_build.CouncilStartTool``, ``council_start``).

"ask the council to add a rate limit in my shop folder" in any chat opens the
council's START CARD (23-a's card: every seat, where it runs and what it
costs, the reviewer, the usage, the one check) as the approval card. Only its
"Allow once" starts the council, in a NEW Chat › Code session in that folder,
through the same ``maybe_start`` the Code views start it with.

Driven through the REAL app factory, the REAL stream lane (``/chat/stream``:
the question card, the approval card, the registry's gate) and the REAL POST
lane. Only the chat's own model is scripted (it calls ``council_start``);
every other model call — the council's own seats — goes to the real router
and the scripted models of the v1.397.0 test. The coding tools are the 23-a
stand-ins: no test here starts a real Claude Code or Codex.

Pinned:
* chat arms the tool for an ask of the council, never for the word alone,
  and the POST lane (the phone, API callers) never arms it by itself;
* the approval card IS the start card the Chat › Code plan route gives for
  that folder and those seats, word for word, in EVERY level ("Don't ask"
  and Auto too), and Deny starts nothing;
* the POST lane, made to run it, refuses with the same card in words and
  starts nothing;
* from the sentence: the folder is asked on a question card, the start card
  follows, and "Allow once" ends in a new, listed Chat › Code session whose
  council ends with ONE card; the reply opens that session;
* a call with no card shown first starts nothing.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import time
from pathlib import Path
from typing import Any

import pytest

from iron_jarvis.daemon.chat_turn import run_chat_turn
from iron_jarvis.daemon.schemas import ChatBody
from iron_jarvis.harness import attempts as A
from iron_jarvis.harness import council_hosts as H
from iron_jarvis.harness import folder_defaults as FD
from iron_jarvis.harness import sessions as S
from iron_jarvis.providers.adapters.base import LLMResponse, ToolCall
from iron_jarvis.providers.router import RouteResult
from iron_jarvis.settings import records as REC
from iron_jarvis.settings import records_build as RB
from tests.test_build_attempts_v1397 import TEST_CMD, World, failing_script, wire_models
from tests.test_build_sessions_v1367 import asgi
from tests.test_chat_turn_stop_v1241 import _asgi_post, _drive_stream
from tests.test_council_tools_v1 import (  # noqa: F401 — the shared fixtures
    SCRIPTS,
    SEATS,
    _isolated,
    app,
    enable,
    fake,
    plan_card,
    repo,
    say_yes_to_the_check,
    tools,
)

GIT = shutil.which("git")
pytestmark = [pytest.mark.skipif(GIT is None, reason="git is not installed"), pytest.mark.timeout(600)]

ASK = "ask the council to add a rate limit in my shop folder"
TASK = "fix the add function in calc.py so the tests pass"
#: The seats as a person names them in chat (SEATS, the route's shape).
SEAT_NAMES = ["Claude Code", "Codex", "glm-local"]
TURN = "turn-council-chat"
#: A FAILURE bound for waits on the council, never a speed claim.
WAIT_S = 180.0


def _names(tools_: Any) -> list[str]:
    return [getattr(t, "name", None) or (t.get("name") if isinstance(t, dict) else "") for t in tools_ or []]


def chat_model(app, monkeypatch, calls: list[dict]) -> dict[str, Any]:
    """The CHAT's own model: while ``council_start`` is armed, round one
    calls it (one call per entry of ``calls``, one per round) and later
    rounds say "Done."; every other model call (the council's own seats)
    goes to the real router."""
    router = app.state.platform.router
    real = router.stream
    seen: dict[str, Any] = {"rounds": 0, "tools": []}

    async def stream(**kw):
        names = _names(kw.get("tools"))
        if "council_start" not in names:
            async for frame in real(**kw):
                yield frame
            return
        seen["tools"].append(names)
        i = seen["rounds"]
        seen["rounds"] += 1
        if i < len(calls):
            resp = LLMResponse(text="", tool_calls=[ToolCall(id=f"c{i}", name="council_start", arguments=dict(calls[i]))])
        else:
            resp = LLMResponse(text="Done.")
        yield {"type": "final", "response": resp, "provider": "mock", "model": "mock"}

    monkeypatch.setattr(router, "stream", stream)
    return seen


def _body(text: str, mode: str, **extra) -> dict:
    return {"messages": [{"role": "user", "content": text}], "auto_tools": True, "approval_mode": mode,
            "turn_id": f"{TURN}-{mode}", "mcp_cards": True, **extra}


async def run_stream(app, text: str, mode: str, *, decision: str, answer: dict | None = None):
    """One real stream turn: the question card answered with ``answer``,
    the approval card with ``decision``. ``(frames, cards in order)``."""
    order: list[tuple[str, dict]] = []

    async def on_frame(ev, data):
        if ev == "mcp_elicitation":
            order.append(("question", data))
            body = {"action": "accept", "content": answer} if answer is not None else {"action": "decline"}
            status, _ = await _asgi_post(app, f"/chat/mcp/elicitations/{data['id']}", body)
            assert status == 200
        elif ev == "approval":
            order.append(("approval", data))
            status, said = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": decision})
            assert status == 200, (mode, status, said, data)

    frames = await _drive_stream(app, _body(text, mode), on_frame)
    return frames, order


def chat_code_sessions(app) -> list[Any]:
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import BUILD_SURFACE, ChatThreadRecord

    with session_scope(app.state.platform.engine) as db:
        return list(db.exec(select(ChatThreadRecord).where(ChatThreadRecord.surface == BUILD_SURFACE)).all())


async def card_of_turn(app, sid: str, turn_id: str) -> dict:
    end = time.monotonic() + WAIT_S
    while time.monotonic() < end:
        row = await asyncio.to_thread(S.get_row, app.state.platform.engine, sid)
        line = next((m for m in reversed(S._messages(row))  # noqa: SLF001
                     if m.get("role") == "assistant" and m.get("turnId") == turn_id), None)
        card = A.saved_card(line.get(A.LINE_KEY)) if isinstance(line, dict) else None
        if card is not None:
            return card
        await asyncio.sleep(0.2)
    raise AssertionError("the council never ended with a card")


async def expected_words(app, repo: Path, **setup: str) -> tuple[str, dict]:
    """The start card the Chat › Code plan route gives for a new session in
    ``repo`` with the same seats, in the approval card's words: a session
    made as the chat's is (its folder only, no model of its own: a model the
    session is pinned to picks another vendor's reviewer)."""
    status, view = await asgi(app, "POST", "/build/sessions", {"folder": str(repo), **setup})
    assert status == 201, view
    status, card = await plan_card(app, view["id"], seats=SEATS, task=TASK)
    assert status == 200, card
    return RB.COUNCIL_TASK_LINE.format(task=TASK) + "\n" + H.card_words(card), card


# --------------------------------------------------------------------------- #
# arming
# --------------------------------------------------------------------------- #


def test_chat_arms_the_council_only_when_the_user_asks_for_it():
    for text in (ASK, "Have the council fix the failing test in D:\\code\\shop",
                 "put this coding task to the council", "let the council try the parser bug",
                 "start a council on the import error"):
        assert "council_start" in RB.build_tools_for(text), text
        assert "council_start" in REC.record_tools_for(text), text
    for text in ("what is the council?", "how does the council pick one", "the city council meets tonight",
                 "counsel me on this"):
        assert "council_start" not in REC.record_tools_for(text), text
    assert REC.RECORD_TOOL_TIERS["council_start"] == RB.TIERS["council_start"] == "ask"


# --------------------------------------------------------------------------- #
# the stream lane: the start card, in every level
# --------------------------------------------------------------------------- #


async def test_the_approval_card_is_the_start_card_in_every_level_and_deny_starts_nothing(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    words, card = await expected_words(app, repo)
    assert card["check"]["command"] == TEST_CMD and card["seats"][2]["label"] == "glm-local (Ollama)"
    before = {r.id for r in chat_code_sessions(app)}
    call = {"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}
    for mode in ("always_ask", "approve_for_me", "accept_edits", "auto", "yolo"):
        seen = chat_model(app, monkeypatch, [call])
        frames, order = await run_stream(app, ASK, mode, decision="deny")
        assert seen["tools"] and "council_start" in seen["tools"][0], mode
        assert [k for k, _ in order] == ["approval"], (mode, order)
        frame = order[0][1]
        assert frame["tool"] == "council_start" and frame["once_only"] is True, mode
        # The card IS the start card: word for word, and in full.
        assert frame["cost_note"] == words, (mode, frame["cost_note"])
        shown = frame["start_card"]
        assert [s["label"] for s in shown["seats"]] == [s["label"] for s in card["seats"]], mode
        assert shown["lead"] == card["lead"] and shown["usage_line"] == card["usage_line"], mode
        assert frame.get("can_always") is False, mode
        # Deny: nothing started, no session, no tool session, no copy.
        assert {r.id for r in chat_code_sessions(app)} == before, mode
        assert svc.created == [], mode
        done = next(d for ev, d in frames if ev == "done")
        assert not any("/chat?view=code&session=" in str(x.get("href")) for x in done.get("doors") or []), mode


async def test_a_call_with_no_card_shown_first_starts_nothing(app, fake, repo, monkeypatch):
    await enable(app)
    wire_models(app, monkeypatch, World({}))
    svc = tools(app, SCRIPTS)
    tool = app.state.platform.registry.get("council_start")
    from iron_jarvis.tools.base import ToolContext

    ctx = ToolContext(workspace=Path(app.state.platform.config.home), session_id="chat:t", agent_run_id="r-23c",
                      config=app.state.platform.config, event_bus=app.state.platform.event_bus,
                      engine=app.state.platform.engine, thread_id="chat_nocard")
    before = {r.id for r in chat_code_sessions(app)}
    res = await tool.execute({"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}, ctx)
    assert not res.ok and res.error == RB.COUNCIL_NO_CARD
    # A refusal is said, with no card to say yes to.
    check = await tool.spend_check({"folder": str(repo), "task": "  "}, ctx)
    assert check is not None and check.ask is False
    res = await tool.execute({"folder": str(repo), "task": "  "}, ctx)
    assert not res.ok and res.error == RB.COUNCIL_NO_TASK
    assert {r.id for r in chat_code_sessions(app)} == before and svc.created == []
    # The folder named by a word is asked on a question card, never guessed.
    assert list(tool.missing_details({"folder": "shop", "task": TASK}, ctx)) == ["folder"]
    assert tool.missing_details({"folder": str(repo), "task": TASK}, ctx) == {}
    # Inside a coding session its own Council… chip is the way: said in
    # words, no question card, no start card, nothing made.
    ctx.session_id = "build:chat_inside1"
    assert tool.missing_details({"folder": "shop", "task": TASK}, ctx) == {}
    check = await tool.spend_check({"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}, ctx)
    assert check is not None and check.ask is False
    res = await tool.execute({"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}, ctx)
    assert not res.ok and res.error == RB.COUNCIL_IN_SESSION
    assert {r.id for r in chat_code_sessions(app)} == before and svc.created == []


async def test_a_denied_card_never_starts_from_a_later_call_whose_check_refuses(app, fake, repo, monkeypatch):
    """Review 4 of 23-c: the start card was shown and DENIED (its plan kept,
    ``execute`` never called); the same call comes again and its check
    refuses, or cannot be read: the lane runs it with no card, and it starts
    nothing (never the card the user said no to)."""
    from iron_jarvis.harness import council as C
    from iron_jarvis.tools.base import ToolContext

    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    tool = app.state.platform.registry.get("council_start")
    ctx = ToolContext(workspace=Path(app.state.platform.config.home), session_id="chat:t", agent_run_id="r-23c",
                      config=app.state.platform.config, event_bus=app.state.platform.event_bus,
                      engine=app.state.platform.engine, thread_id="chat_denied")
    call = {"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}
    before = {r.id for r in chat_code_sessions(app)}
    real = C.prepare

    for fault in (C.CouncilRefused("Codex is not signed in right now.", 409), RuntimeError("could not read")):
        shown = await tool.spend_check(call, ctx)
        assert shown is not None and shown.ask is True and shown.card, fault  # shown, then denied
        once = {"left": 1}

        async def prepare(*a: Any, _fault: Exception = fault, **kw: Any) -> Any:
            if once["left"]:
                once["left"] -= 1
                raise _fault
            return await real(*a, **kw)

        monkeypatch.setattr(C, "prepare", prepare)
        check = await tool.spend_check(call, ctx)
        assert check is not None and check.ask is False, fault
        monkeypatch.setattr(C, "prepare", real)
        res = await tool.execute(call, ctx)
        assert not res.ok and res.error == RB.COUNCIL_NO_CARD, (fault, res)
        assert {r.id for r in chat_code_sessions(app)} == before and svc.created == [], fault


# --------------------------------------------------------------------------- #
# the POST lane: never arms it; made to, it says the same card and runs nothing
# --------------------------------------------------------------------------- #


class _PostModel:
    """The POST lane's chat model: round one calls ``council_start``."""

    default_provider = "mock"

    def __init__(self, call: dict) -> None:
        self.call = call
        self.rounds: list[dict] = []

    async def complete(self, **kw):
        self.rounds.append({"tools": _names(kw.get("tools")), "messages": list(kw.get("messages") or [])})
        if len(self.rounds) == 1 and "council_start" in self.rounds[0]["tools"]:
            return RouteResult(LLMResponse(text="", tool_calls=[ToolCall(id="p0", name="council_start",
                                                                         arguments=dict(self.call))], usage={}),
                               "mock", "mock")
        return RouteResult(LLMResponse(text="Done.", usage={}), "mock", "mock")


async def test_the_post_lane_never_arms_it_and_made_to_it_says_the_same_card_and_starts_nothing(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    words, _card = await expected_words(app, repo)
    before = {r.id for r in chat_code_sessions(app)}
    call = {"folder": str(repo), "task": TASK, "seats": SEAT_NAMES}
    platform = app.state.platform
    real_router = platform.router
    try:
        # The phone's and API callers' lane: the sentence alone never arms it.
        model = _PostModel(call)
        platform.router = model
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": ASK}],
                                                   auto_tools=True, thread_id="chat_post"))
        assert "council_start" not in model.rounds[0]["tools"]
        # Armed by name: the start card in words, and nothing runs.
        model = _PostModel(call)
        platform.router = model
        await run_chat_turn(platform, {}, ChatBody(messages=[{"role": "user", "content": ASK}],
                                                   tools=["council_start"], thread_id="chat_post"))
    finally:
        platform.router = real_router
    assert "council_start" in model.rounds[0]["tools"]
    told = [m for m in model.rounds[1]["messages"] if getattr(m, "role", "") == "tool"]
    assert len(told) == 1
    content = str(told[0].content)
    assert content.startswith("NOT RUN: ") and words in content, content
    assert {r.id for r in chat_code_sessions(app)} == before and svc.created == []


# --------------------------------------------------------------------------- #
# THE PROOF: from the sentence to one card
# --------------------------------------------------------------------------- #


async def test_from_a_chat_sentence_the_folder_then_the_start_card_then_one_card_at_the_end(
    app, fake, repo, monkeypatch,
):
    await enable(app)
    wire_models(app, monkeypatch, World({"ollama": failing_script()}))
    svc = tools(app, SCRIPTS)
    say_yes_to_the_check(app, repo)
    # The folder's own default level for new Chat › Code sessions: Auto (so
    # the Jarvis seat's own test run asks nobody, as the user set it).
    FD.save(app.state.platform.engine, str(repo), "code", {"approval_mode": "auto"})
    words, _card = await expected_words(app, repo, approval_mode="auto")
    before = {r.id for r in chat_code_sessions(app)}
    # The model names the folder as the user did ("my shop folder").
    chat_model(app, monkeypatch, [{"folder": "shop", "task": TASK, "seats": SEAT_NAMES}])
    frames, order = await run_stream(app, ASK, "approve_for_me", decision="once", answer={"folder": str(repo)})
    # The folder first, on a question card; then the start card.
    assert [k for k, _ in order] == ["question", "approval"], order
    assert order[1][1]["args"]["folder"] == str(repo)
    assert order[1][1]["cost_note"] == words
    finished = [d for ev, d in frames if ev == "tool_call" and d.get("status") == "finished"
                and d.get("name") == "council_start"]
    assert len(finished) == 1, finished
    # ONE new session, in the folder, LISTED (it is the user's, not a host).
    made = [r for r in chat_code_sessions(app) if r.id not in before]
    assert len(made) == 1
    sid = made[0].id
    assert S.folder_of(made[0]) == str(repo) and not H.is_hidden(made[0])
    # It starts as the folder says new sessions there start.
    assert S._setup(made[0]).get("approval_mode") == "auto"  # noqa: SLF001
    status, listed = await asgi(app, "GET", "/build/sessions")
    assert status == 200 and sid in json.dumps(listed)
    # The reply opens it.
    done = next(d for ev, d in frames if ev == "done")
    assert {"href": f"/chat?view=code&session={sid}", "label": "Open the council's session"} in done["doors"]
    # The council ends with ONE card on that session's line, every seat tried.
    row = S.get_row(app.state.platform.engine, sid)
    turns = [m.get("turnId") for m in S._messages(row) if m.get("role") == "user"]  # noqa: SLF001
    assert len(turns) == 1 and turns[0]
    card = await card_of_turn(app, sid, turns[0])
    assert card["council"] is True and card["check"] == TEST_CMD
    assert {i["id"] for i in card["items"]} == {"try1", "try2", "try3"}
    # The tools were given the task.
    assert TASK in svc.sent["codex"] and TASK in svc.sent["claude-code"]
