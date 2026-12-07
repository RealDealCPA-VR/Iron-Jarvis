"""Next leaps 43-d (R4.16): try a model of your own on a chat's last five
questions.

Everything runs through the REAL daemon app (``create_app`` in a temp home),
its real routes, its real model router and the real chat tool; only the two
models are stand-ins registered with the provider manager: the model being
tried (``ollama`` / qwen3:8b, its address a stand-in server on this PC that
answers ``/api/tags`` and records every request) and the chat's OWN model
(``claude-cli``), a spy that must never be asked. No test reaches the
owner's Ollama, a registry or a paid account. Time is an injected clock;
waits are awaits on the try's own task, never a sleep.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import pytest
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.events import EventType
from iron_jarvis.core.models import ChatThreadRecord
from iron_jarvis.fleet import library as L
from iron_jarvis.fleet import try_model as T
from iron_jarvis.providers import egress
from iron_jarvis.providers.adapters.base import LLMAdapter, LLMResponse

QWEN = "qwen3:8b"
#: The chat's own model: a plan on someone else's servers. Never asked here.
OWN_PROVIDER, OWN_MODEL = "claude-cli", "claude-sonnet-4-6"
PERSONA = "You are Juniper, a calm helper who answers in short, plain sentences."
PROFILE_MARK = "Writes small tools for a cycling club and likes short answers."

#: The answers the chat got, with bytes a careless copy would change:
#: trailing spaces, a Windows line end, a fenced block, non-ASCII text.
OLD = {
    1: "Use sorted(names).",
    2: "A tuple cannot change; a list can.  ",
    3: "Open it with open(path, encoding='utf-8').\r\nThen read() it.",
    4: "```python\nprint(len(rows))\n```\n",
    5: "naïve café — 10 µs per call ✓",
    6: "Use a dict: counts[word] = counts.get(word, 0) + 1",
    7: "f-strings: f\"{x:.2f}\"",
}


def _q(i: int) -> str:
    return f"Question {i}: how would you do step {i} in Python?"


def _chat_messages() -> list[dict[str, Any]]:
    """Seven answered questions, with a panel line, a steer, an answer with
    no usage or timing, and the newest question not answered yet."""
    out: list[dict[str, Any]] = []
    for i in range(1, 8):
        out.append({"role": "user", "content": _q(i)})
        if i == 4:
            # A file attached to the question: the tried model gets the words.
            out[-1].update({"attachmentNames": ["rows.csv"], "attachmentPaths": ["uploads/rows.csv"]})
        if i == 6:
            # A line typed while the reply ran: part of question 6.
            out.append({"role": "user", "content": "and keep it short", "steer": True})
        ans: dict[str, Any] = {"role": "assistant", "content": OLD[i],
                               "route": {"provider": OWN_PROVIDER, "model": OWN_MODEL, "label": "Claude Sonnet"}}
        if i != 7:
            ans["usage"] = {"input_tokens": 1000 + i, "output_tokens": 40 + i}
            ans["timing"] = {"startedAt": 1_000_000 + i * 10_000, "endedAt": 1_000_000 + i * 10_000 + 3_500}
        out.append(ans)
        if i == 5:
            # Another computer's answer, stored in this chat: outside words.
            out.append({"role": "assistant", "content": "I am the laptop's agent.", "panelWho": "Laptop"})
    out.append({"role": "user", "content": "try qwen on my last five questions"})
    return out


class Server:
    """A stand-in Ollama on this PC (an ephemeral port): what it has
    installed, and every request it got."""

    def __init__(self) -> None:
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a: Any) -> None:
                pass

            def _send(self, code: int, obj: Any) -> None:
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                outer.requests.append(f"GET {path}")
                if path == "/api/tags":
                    return self._send(200, {"models": [{"name": QWEN, "size": 5_200_000_000},
                                                       {"name": "llama3.2:latest", "size": 2_019_000_000}]})
                return self._send(404, {})

            def do_POST(self) -> None:  # noqa: N802
                outer.requests.append(f"POST {urlsplit(self.path).path}")
                return self._send(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class Model(LLMAdapter):
    """A model stand-in: records what it was asked (and under which Local only
    scope); answers "new answer N", or fails, or waits for ``gate``."""

    def __init__(self, provider: str, model: str, endpoint: str) -> None:
        self.provider, self.model = provider, model
        self._endpoint = endpoint
        self.calls: list[dict[str, Any]] = []
        self.fail = False
        self.gate: "asyncio.Event | None" = None
        self.entered: "asyncio.Event | None" = None
        #: The calls up to this many answer at once; the later ones wait for
        #: ``gate`` (and set ``entered``).
        self.hold_after = 0

    def capabilities(self):
        return {"tool_use": True, "vision": False}

    async def complete(self, *, system, messages, tools, **kw):
        self.calls.append({
            "system": system,
            "messages": [(m.role, m.content) for m in messages],
            "tools": list(tools or []),
            "local_only": egress.current_scope().on,
        })
        held = len(self.calls) > self.hold_after
        if self.entered is not None and held:
            self.entered.set()
        if self.gate is not None and held:
            await self.gate.wait()
        if self.fail:
            raise ConnectionError("connection refused")
        n = len(self.calls)
        return LLMResponse(text=f"new answer {n}", tool_calls=[], usage={"input_tokens": 900 + n, "output_tokens": 10 * n})

    async def stream(self, *, system, messages, tools, **kw):
        resp = await self.complete(system=system, messages=messages, tools=tools)
        yield {"type": "final", "response": resp}


class Clock:
    """The try's clock: each read moves 2.5 seconds on."""

    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        self.now += 2.5
        return self.now


@pytest.fixture()
def server():
    s = Server()
    yield s
    s.close()


@pytest.fixture()
def wired(tmp_path, monkeypatch, server):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.skills import framework

    monkeypatch.setattr(framework, "external_skill_roots", lambda: [])
    monkeypatch.setattr(framework, "marketplace_catalog_dirs", lambda home=None: [])
    app = create_app(str(tmp_path))
    platform, d = app.state.platform, app.state.d
    tried = Model("ollama", QWEN, f"{server.url}/v1")
    own = Model(OWN_PROVIDER, OWN_MODEL, "")
    platform.providers.register("ollama", lambda model=None: tried)
    platform.providers.register(OWN_PROVIDER, lambda model=None: own)
    real = platform.providers.available
    monkeypatch.setattr(platform.providers, "available", lambda n: n in ("ollama", OWN_PROVIDER) or real(n))
    monkeypatch.setattr(platform.config, "ollama_base_url", f"{server.url}/v1")
    monkeypatch.setattr(platform.config, "model_context_windows", {f"ollama::{QWEN}": 32768})
    monkeypatch.setattr(T, "_clock", Clock())
    seen: list[tuple[str, dict[str, Any]]] = []
    bus_publish = platform.event_bus.publish

    async def spy(etype, payload=None, session_id=None, **kw):
        seen.append((str(etype), dict(payload or {})))
        return await bus_publish(etype, payload, session_id=session_id, **kw)

    platform.event_bus.publish = spy  # type: ignore[method-assign]
    routed: list[dict[str, Any]] = []
    route = platform.router.complete

    async def router_spy(**kw):
        routed.append({k: kw.get(k) for k in ("provider", "model", "pin", "tools")})
        return await route(**kw)

    platform.router.complete = router_spy  # type: ignore[method-assign]
    return app, platform, d, tried, own, seen, routed


def _save_chat(platform, messages=None, *, setup: "dict | None" = None, persona: str = PERSONA) -> str:
    row = ChatThreadRecord(
        title="Python questions",
        persona=persona,
        messages_json=json.dumps(_chat_messages() if messages is None else messages),
        setup_json=json.dumps({"provider": OWN_PROVIDER, "model": OWN_MODEL} if setup is None else setup),
    )
    with session_scope(platform.engine) as db:
        db.add(row)
        db.commit()
        return row.id


def _row(platform, tid: str) -> dict[str, Any]:
    with session_scope(platform.engine) as db:
        r = db.get(ChatThreadRecord, tid)
        return {"messages_json": r.messages_json, "setup_json": r.setup_json, "updated_at": r.updated_at,
                "persona": r.persona, "title": r.title}


def _settings(platform) -> tuple[Any, list[tuple[str, bytes]]]:
    """The running settings and every config.toml under this test's root."""
    from pathlib import Path

    files = sorted((str(p), p.read_bytes()) for p in Path(platform.config.home).rglob("config.toml"))
    return platform.config.model_dump(mode="json"), files


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


async def _finish(d, try_id: str) -> T.TryRun:
    run = T.manager_for(d).get(try_id)
    assert run is not None and run.job is not None
    await asyncio.wait_for(run.job, timeout=30)
    return run


# --------------------------------------------------------------------------- #
# 1. five questions, five new answers, the old ones exactly as the chat has them
# --------------------------------------------------------------------------- #
async def test_five_questions_get_five_new_answers_beside_the_answers_the_chat_got(wired):
    app, platform, d, tried, own, seen, routed = wired
    tid = _save_chat(platform)
    before = _row(platform, tid)
    settings_before = _settings(platform)
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        assert r.status_code == 200, r.text
        started = r.json()["try"]
        assert started["state"] == T.ASKING and started["total"] == 5 and started["choice"] == f"ollama::{QWEN}"
        await _finish(d, started["id"])
        view = (await c.get(f"/chat/try-model/{started['id']}")).json()["try"]

    assert view["state"] == T.DONE and view["done"] == 5, view["words"]
    # Review (43-d, should): the end words count, and only the card's own
    # line says nothing was changed (once picked, that line goes; words that
    # carried it too would still say so over the pick).
    assert view["words"] == "Asked 5 of your questions.", view["words"]
    assert view["nothing_changed_words"] == T.NOTHING_CHANGED_WORDS
    assert [it["asked"] for it in view["items"]] == [True] * 5
    # The newest five ANSWERED questions, oldest first: the one being
    # answered now ("try qwen …") has no answer, so it is not one of them.
    assert [it["question"] for it in view["items"]] == [_q(i) for i in range(3, 8)]
    # The answers the chat got: byte for byte, read from the chat.
    for it, i in zip(view["items"], range(3, 8)):
        assert it["old"]["text"] == OLD[i] and it["old"]["text"].encode() == OLD[i].encode()
        assert it["old"]["by"] == "Claude Sonnet"
    assert [it["old"]["tokens"] for it in view["items"]] == [43, 44, 45, 46, None]
    assert [it["old"]["seconds"] for it in view["items"]] == [3.5, 3.5, 3.5, 3.5, None]
    # The other computer's line is never an answer the chat got.
    assert all("laptop" not in it["old"]["text"] for it in view["items"])
    # The card says which question had files attached (they are not sent).
    assert [it["attached"] for it in view["items"]] == [False, True, False, False, False]
    # Five new answers, each with its time (the injected clock) and tokens.
    assert [it["new"]["text"] for it in view["items"]] == [f"new answer {n}" for n in range(1, 6)]
    assert [it["new"]["tokens"] for it in view["items"]] == [10, 20, 30, 40, 50]
    assert [it["new"]["seconds"] for it in view["items"]] == [2.5] * 5

    # Asked one at a time, each with the conversation up to it (the steer and
    # the panel line handled as chat handles them), held to the model, no tools.
    assert len(tried.calls) == 5 and own.calls == []
    assert [r["provider"] for r in routed] == ["ollama"] * 5
    assert all(r["pin"] is True and r["tools"] == [] and r["model"] == QWEN for r in routed)
    for call, i in zip(tried.calls, range(3, 8)):
        assert call["messages"][-1] == ("user", _q(i))
        asked = [m for role, m in call["messages"] if role == "user" and m.startswith("Question ")]
        assert asked == [_q(k) for k in range(1, i + 1)], "the conversation up to the question was not sent"
        assert all("laptop" not in m for _role, m in call["messages"])
        assert call["tools"] == [] and call["local_only"] is False
    q7 = tried.calls[-1]["messages"]
    assert ("user", "and keep it short") in q7 and ("assistant", OLD[6]) in q7
    assert ("assistant", OLD[7]) not in q7, "the answer the chat got for the question asked was sent"

    # Nothing was changed: the chat, its model, its title, and the settings
    # (the running ones and every config.toml under this root).
    assert _row(platform, tid) == before
    assert _settings(platform) == settings_before
    # Progress once per answer and one end, never a question or an answer.
    kinds = [k for k, _p in seen if k.startswith("model.try")]
    assert kinds == [EventType.MODEL_TRY_PROGRESS] * 5 + [EventType.MODEL_TRY_ENDED], kinds
    for _k, p in seen:
        assert not any(_q(i) in json.dumps(p) or OLD[i] in json.dumps(p) for i in range(1, 8))


async def test_the_question_being_answered_now_and_an_earlier_try_request_are_not_tried(wired):
    """The chat saved while a reply runs: the newest question has an empty
    answer so far. An earlier "try …" request, answered with a try card, is
    not a question to try a model on either."""
    app, platform, d, tried, own, seen, routed = wired
    msgs = _chat_messages()[:-1]
    msgs += [
        {"role": "user", "content": "try llama on my last questions"},
        {"role": "assistant", "content": "Started asking Llama 3.2 …", "configCards": [{"kind": "try", "id": "try_1"}]},
        {"role": "user", "content": "Question 8: and the last step?"},
        {"role": "assistant", "content": ""},
    ]
    tid = _save_chat(platform, msgs)
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        run = await _finish(d, r.json()["try"]["id"])
    assert [it["question"] for it in run.view()["items"]] == [_q(i) for i in range(3, 8)]


async def test_the_chats_own_model_is_never_asked_even_when_the_tried_one_fails(wired):
    app, platform, d, tried, own, seen, routed = wired
    tried.fail = True
    tid = _save_chat(platform)
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        run = await _finish(d, r.json()["try"]["id"])
    view = run.view()
    # The first question failed: the try ends there, the model named; no other
    # model answered in its place and the rest were not asked.
    assert view["state"] == T.FAILED and view["words"] == T.DID_NOT_ANSWER.format(name=view["name"])
    assert "Qwen3 8B" in view["words"]
    # One question asked through the router (it may retry the SAME model on a
    # refused connection), never another model.
    assert [x["provider"] for x in routed] == ["ollama"] and routed[0]["pin"] is True
    assert tried.calls and all(call["messages"][-1] == ("user", _q(3)) for call in tried.calls)
    assert own.calls == []
    assert view["items"][0]["new"]["text"] == "" and view["items"][0]["new"]["error"]
    assert [it["new"] for it in view["items"][1:]] == [None] * 4


# --------------------------------------------------------------------------- #
# 2. only a model of your own
# --------------------------------------------------------------------------- #
async def test_a_cloud_model_is_refused_before_anything_is_asked(wired, monkeypatch):
    app, platform, d, tried, own, seen, routed = wired
    away = Model("custom", "big-model", "https://models.example.com/v1")
    platform.providers.register("custom", lambda model=None: away)
    real = platform.providers.available
    monkeypatch.setattr(platform.providers, "available", lambda n: n == "custom" or real(n))
    tid = _save_chat(platform, setup={"provider": "ollama", "model": "llama3.2:latest"})
    local_tid = _save_chat(platform, setup={"provider": "ollama", "model": "llama3.2:latest", "local_only": True})
    async with _client(app) as c:
        cases = [
            # A plan on someone else's servers (the chat's own kind here).
            (tid, {"provider": OWN_PROVIDER, "model": OWN_MODEL}, "is not a model of your own"),
            # An Ollama cloud model: served through Ollama, run on its servers.
            (tid, {"provider": "ollama", "model": "gpt-oss:120b-cloud"}, "is an Ollama cloud model"),
            # A model server slot pointed at an address on the internet.
            (tid, {"provider": "custom", "model": "big-model"}, "is not on this PC or your network"),
            (local_tid, {"provider": "custom", "model": "big-model"}, "This chat is Local only"),
        ]
        for chat, body, words in cases:
            r = await c.post(f"/chat/threads/{chat}/try-model", json=body)
            assert r.status_code == 409 and words in r.json()["detail"], (body, r.text)
    assert tried.calls == [] and own.calls == [] and away.calls == [] and routed == []
    assert T.manager_for(d).running() is None and not [k for k, _ in seen if k.startswith("model.try")]


async def test_a_name_your_model_proxy_sends_to_the_cloud_is_refused_and_its_local_names_are_not(wired):
    """The PROXY_CLOUD branch: a model server on this PC that is a model proxy
    (its own routing table, read by the fleet sampler) sends one name on to a
    cloud service: that name is refused by the proxy's own reading, before
    anything is asked; a name it serves on your network is not refused."""
    from iron_jarvis.fleet.upstreams import parse_model_info

    app, platform, d, tried, own, seen, routed = wired
    platform.fleet.set_routes("ollama", parse_model_info({"data": [
        {"model_name": QWEN, "litellm_params": {"model": "ollama/qwen3:8b", "api_base": "http://192.168.1.20:11434"}},
        {"model_name": "frontier", "litellm_params": {"model": "openrouter/openrouter/auto-beta"}},
    ]}))
    assert egress.proxy_routes_to_cloud("ollama", "frontier", platform.providers) is True
    assert T.model_problem(platform, "ollama", QWEN, local_only=False) == ""
    tid = _save_chat(platform)
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": "frontier"})
    assert r.status_code == 409, r.text
    want = T.PROXY_CLOUD_WORDS.format(server=T.server_words(platform, "ollama"), model=T.model_words("frontier"))
    assert r.json()["detail"] == want and "on to a cloud service" in want, r.text
    assert tried.calls == [] and own.calls == [] and routed == []
    assert T.manager_for(d).running() is None


async def test_a_local_only_chat_tries_a_model_on_this_pc_under_the_local_only_scope(wired):
    app, platform, d, tried, own, seen, routed = wired
    tid = _save_chat(platform, setup={"provider": OWN_PROVIDER, "model": OWN_MODEL, "local_only": True})
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        assert r.status_code == 200, r.text
        run = await _finish(d, r.json()["try"]["id"])
    assert run.state == T.DONE and len(tried.calls) == 5
    assert all(call["local_only"] is True for call in tried.calls)


async def test_the_chats_own_model_a_second_try_and_a_chat_with_no_answers_are_refused(wired):
    app, platform, d, tried, own, seen, routed = wired
    same = _save_chat(platform, setup={"provider": "ollama", "model": "qwen3:8b"})
    empty = _save_chat(platform, [{"role": "user", "content": "hello?"}])
    tid = _save_chat(platform)
    tried.gate, tried.entered = asyncio.Event(), asyncio.Event()
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{same}/try-model", json={"provider": "ollama", "model": "qwen3:8b"})
        assert r.status_code == 409 and "already answers with Qwen3 8B" in r.json()["detail"]
        r = await c.post(f"/chat/threads/{empty}/try-model", json={"provider": "ollama", "model": QWEN})
        assert r.status_code == 409 and r.json()["detail"] == T.NO_QUESTIONS_WORDS
        r = await c.post("/chat/threads/chat_nothing/try-model", json={"provider": "ollama", "model": QWEN})
        assert r.status_code == 404
        first = (await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})).json()["try"]
        await asyncio.wait_for(tried.entered.wait(), timeout=10)
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"node": "ollama", "model": QWEN})
        assert r.status_code == 409 and "A try is running already" in r.json()["detail"]
        # Stop: the questions not asked yet are not asked.
        stopped = (await c.post(f"/chat/try-model/{first['id']}/stop")).json()["try"]
        assert stopped["id"] == first["id"]
        run = await _finish(d, first["id"])
        assert (await c.get("/chat/try-model/try_gone")).status_code == 404
        view = (await c.get(f"/chat/try-model/{first['id']}")).json()["try"]
    assert run.state == T.STOPPED and len(tried.calls) == 1 and own.calls == []
    # Review (43-d, should): the first question WAS sent (the one call the
    # model got) and Stop came before its answer. The words count answers,
    # and the card is told which question was asked and got none.
    assert run.words == "Stopped. 0 of 5 were answered.", run.words
    assert [(it["asked"], it["new"]) for it in view["items"]] == [(True, None)] + [(False, None)] * 4


async def test_a_stop_while_the_prompt_is_built_ends_the_try_and_the_next_one_starts(wired, monkeypatch):
    """Review (43-d, should): Stop pressed while the try still builds its
    prompt (``system_for``, read off the event loop) ends it as stopped, says
    so on its end event, and leaves room for the next try: never "asking"
    forever with every later try refused as busy."""
    app, platform, d, tried, own, seen, routed = wired
    building, release = threading.Event(), threading.Event()
    real = T.system_for

    def held(*a, **kw):
        building.set()
        release.wait(30)
        return real(*a, **kw)

    monkeypatch.setattr(T, "system_for", held)
    tid = _save_chat(platform)
    try:
        async with _client(app) as c:
            first = (await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})).json()
            assert await asyncio.to_thread(building.wait, 10), "the prompt was never built"
            r = await c.post(f"/chat/try-model/{first['try']['id']}/stop")
            assert r.status_code == 200, r.text
            run = await _finish(d, first["try"]["id"])
            assert run.state == T.STOPPED and run.words == "Stopped. 0 of 5 were answered.", (run.state, run.words)
            assert [it["asked"] for it in run.view()["items"]] == [False] * 5 and tried.calls == []
            assert T.manager_for(d).running() is None
            ended = [p for k, p in seen if k == EventType.MODEL_TRY_ENDED]
            assert [(p["id"], p["state"]) for p in ended] == [(run.id, T.STOPPED)], ended
            release.set()
            r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
            assert r.status_code == 200, r.text
            second = await _finish(d, r.json()["try"]["id"])
        assert second.state == T.DONE and len(tried.calls) == 5 and own.calls == []
    finally:
        release.set()


async def test_a_try_stopped_before_its_job_begins_is_ended_and_the_next_one_starts(wired):
    """The earliest Stop of all: asked before the try's background job has
    taken its first step (so ``_run`` and its ``finally`` never run). The try
    is still ended as stopped, and the next try starts."""
    app, platform, d, tried, own, seen, routed = wired
    tid = _save_chat(platform)
    mgr = T.manager_for(d)
    run = await mgr.start(d, tid, "ollama", QWEN, by="page")
    assert mgr.stop(run.id) is run  # no await between: the job has not begun
    await asyncio.wait([run.job], timeout=10)
    assert run.job.cancelled(), "the job began before the stop (the case is not reached)"
    assert run.state == T.STOPPED and run.words == "Stopped. 0 of 5 were answered.", (run.state, run.words)
    assert [it["asked"] for it in run.view()["items"]] == [False] * 5
    assert mgr.running() is None and tried.calls == []
    second = await mgr.start(d, tid, "ollama", QWEN, by="page")
    await asyncio.wait_for(second.job, timeout=30)
    assert second.state == T.DONE and len(tried.calls) == 5 and own.calls == []
    ended = [(p["id"], p["state"]) for k, p in seen if k == EventType.MODEL_TRY_ENDED]
    assert ended == [(run.id, T.STOPPED), (second.id, T.DONE)], ended


#: THE CONTRACT with the card's tests (``dashboard/__tests__/model-try.test.tsx``):
#: two tries as ``GET /chat/try-model/{id}`` returns them, written FROM THE
#: REAL DAEMON (ids made fixed). Regenerate after an intended change with
#: ``IJ_REGEN_MODEL_TRY_43D=1``.
GOLDEN = Path(__file__).parents[1] / "dashboard" / "__tests__" / "fixtures" / "model-try-43d.json"


async def test_the_cards_words_are_the_daemons_own(wired):
    """Review (43-d, should): the card's tests read the words the daemon
    really sends: a try that asked all five, and a Stop pressed while the
    third question was with the model (two answered, the third asked and
    never answered, two not asked)."""
    app, platform, d, tried, own, seen, routed = wired
    tid = _save_chat(platform)
    got: dict[str, Any] = {}
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        await _finish(d, r.json()["try"]["id"])
        got["done"] = (await c.get(f"/chat/try-model/{r.json()['try']['id']}")).json()["try"]
        tried.calls.clear()
        tried.hold_after, tried.gate, tried.entered = 2, asyncio.Event(), asyncio.Event()
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        await asyncio.wait_for(tried.entered.wait(), timeout=10)
        assert (await c.post(f"/chat/try-model/{r.json()['try']['id']}/stop")).status_code == 200
        await _finish(d, r.json()["try"]["id"])
        got["stopped_while_asking"] = (await c.get(f"/chat/try-model/{r.json()['try']['id']}")).json()["try"]
    assert len(tried.calls) == 3 and own.calls == []
    for view in got.values():
        view["id"], view["thread_id"] = "try1", "t1"
    stopped = got["stopped_while_asking"]
    assert stopped["words"] == "Stopped. 2 of 5 were answered.", stopped["words"]
    assert [(it["asked"], it["new"] is not None) for it in stopped["items"]] == [
        (True, True), (True, True), (True, False), (False, False), (False, False)]
    # No end words say nothing was changed: the card's own line does, and
    # that line goes once the chat picks the model.
    assert all("Nothing was changed" not in v["words"] and "changed nothing" not in v["words"] for v in got.values())
    # Review (43-d, round 4): the card's line says what the TRY did, in the
    # past, so it stays true on a card that mounts again after the chat
    # picked the model (or anything else changed). Never how things are now.
    for v in got.values():
        line = v["nothing_changed_words"]
        assert line == T.NOTHING_CHANGED_WORDS and line.startswith("Trying it changed nothing"), line
        assert not re.search(r"\b(are|is) as (they|it) (were|was)\b|\bnow\b", line), line
    text = json.dumps(got, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    if os.environ.get("IJ_REGEN_MODEL_TRY_43D"):
        GOLDEN.write_text(text, encoding="utf-8", newline="\n")
    # CI's Windows runners check out with CRLF: compare the parsed JSON.
    assert json.loads(GOLDEN.read_text(encoding="utf-8")) == json.loads(text), (
        "the card's fixture is not what the daemon sends: regenerate with IJ_REGEN_MODEL_TRY_43D=1")


# --- the words written down elsewhere ----------------------------------------
# Review (43-d, round 6). Every round of this release found one sentence
# written in two places that had drifted apart; the last was VOCABULARY.md's
# row naming the card's line "Nothing was changed" after the daemon's words
# had changed. The two tests below read the word table's row and the
# Handbook's section and compare every word they quote with what the daemon
# or the card really says, so neither can drift again unseen.

ROOT = Path(__file__).parents[1]


def _read(rel: str) -> str:
    # CI's Windows runners check out with CRLF: normalized at the reader.
    return (ROOT / rel).read_text(encoding="utf-8").replace("\r\n", "\n")


def _src(rel: str) -> str:
    """A dashboard file's code, its comments taken out (a comment quoting a
    word is not the app showing it): a line that is a ``//`` comment, then a
    ``/* … */`` that opens a line or a JSX ``{…}`` (never a ``/*`` inside a
    path or a ``//`` comment, such as "documents/*")."""
    code = re.sub(r"^[ \t]*//[^\n]*", "", _read(rel), flags=re.M)
    return re.sub(r"(?:^[ \t]*|\{)/\*.*?\*/", " ", code, flags=re.S | re.M)


def _shown(src: str, words: str) -> bool:
    """*words* is in a component's code (:func:`_src`) as a string, or as
    the text of an element (a press, a label; after a tag or a ``{…}`` beside
    it)."""
    w = re.escape(words)
    return re.search(rf'"{w}"|`{w}`|[>}}]\s*{w}\s*[<{{]', src) is not None


def _progress_words(name: str, done: int, total: int) -> str:
    """The card's progress line, made from ``lib/modelTry.tryProgressWords``'s
    own template."""
    lib = _src("dashboard/lib/modelTry.ts")
    m = re.search(r"`(Asking \$\{t\.name\}: \$\{t\.done\} of \$\{t\.total\} answered\.)`", lib)
    assert m, "tryProgressWords' template moved: read it here again"
    return m.group(1).replace("${t.name}", name).replace("${t.done}", str(done)).replace("${t.total}", str(total))


def test_the_vocabulary_row_quotes_the_words_the_card_shows():
    """VOCABULARY.md's 43-d row: its two lines are the daemon's own
    (``TOOLS_OFF_WORDS``, "…" standing for the model's name, and
    ``NOTHING_CHANGED_WORDS``), and every other word it quotes is shown by
    the card, the Models tab or a run's record. A quoted word nothing here
    maps is red too, so a new one is checked as soon as it is written."""
    rows = [ln for ln in _read("VOCABULARY.md").splitlines() if ln.startswith("|") and "next leaps 43-d" in ln]
    assert len(rows) == 1, rows
    row = rows[0]
    lines = re.search(r"its lines are \*\*(.+?)\*\* and \*\*(.+?)\*\*", row)
    assert lines, row
    tools_off, nothing_changed = lines.groups()
    pattern = "".join(".+?" if part == "…" else re.escape(part) for part in re.split(r"(…)", tools_off))
    card = _src("dashboard/components/fleet/ModelTryCard.tsx")
    lib = _src("dashboard/lib/modelTry.ts")
    models_tab = _src("dashboard/components/fleet/ModelLibrary.tsx")
    run_words = _src("dashboard/lib/runWords.ts")
    checks = {
        tools_off: re.match(pattern, T.TOOLS_OFF_WORDS.format(name="Qwen3 8B")) is not None,
        nothing_changed: nothing_changed == T.NOTHING_CHANGED_WORDS,
        "Try it": _shown(models_tab, "Try it"),
        "Chat": _shown(models_tab, "Chat"),
        "Not now": _shown(models_tab, "Not now"),
        "The answer you got": _shown(card, "The answer you got"),
        "time not known": _shown(lib, "time not known"),
        "tokens not known": _shown(lib, "tokens not known"),
        "Asking Qwen3 8B: 2 of 5 answered.": _progress_words("Qwen3 8B", 2, 5) == "Asking Qwen3 8B: 2 of 5 answered.",
        "Stop": _shown(card, "Stop"),
        "Use this model": _shown(card, "Use this model"),
        "Picked for this chat": _shown(card, "Picked for this chat"),
        "model try": 'noun: "model try"' in run_words,
    }
    quoted = re.findall(r"\*\*(.+?)\*\*", row)
    assert not set(quoted) - set(checks), f"quoted in the row, not checked here: {set(quoted) - set(checks)}"
    assert not set(checks) - set(quoted), f"checked here, no longer in the row: {set(checks) - set(quoted)}"
    wrong = [w for w, ok in checks.items() if not ok]
    assert not wrong, f"the row quotes words the app does not show: {wrong}"


def test_the_handbook_section_quotes_what_the_card_and_the_daemon_say():
    """The Handbook's 43-d section: every sentence it quotes and every press
    it names (in bold: a tab, a card, a press) is what the daemon or the
    card says, and its numbers are the daemon's and the card's."""
    from iron_jarvis.capability_search.phrasings import PHRASINGS
    from iron_jarvis.providers.failure_words import peer_gone_words

    hb = _read("docs/HANDBOOK.md")
    start = hb.index("## Try a new model on your last five questions (v")
    section = " ".join(hb[start:hb.index("\n---\n", start)].split())
    card = _src("dashboard/components/fleet/ModelTryCard.tsx")
    lib = _src("dashboard/lib/modelTry.ts")
    models_tab = _src("dashboard/components/fleet/ModelLibrary.tsx")
    real = json.loads(GOLDEN.read_text(encoding="utf-8"))
    said = {
        "try qwen on my last five questions": "try qwen on my last five questions" in PHRASINGS["model_try"],
        "try qwen": any(p.startswith("try qwen ") for p in PHRASINGS["model_try"]),
        "Connect Ollama on Connections to have it in the model menu.": (
            L.CONNECT_OLLAMA_STEP == "Connect Ollama on Connections to have it in the model menu."),
        "time not known": _shown(lib, "time not known"),
        "tokens not known": _shown(lib, "tokens not known"),
        "under 0.1 s": _shown(lib, "under 0.1 s"),
        "Asking Qwen3 8B: 2 of 5 answered.": _progress_words("Qwen3 8B", 2, 5) == "Asking Qwen3 8B: 2 of 5 answered.",
        "Stopped. 2 of 5 were answered.": real["stopped_while_asking"]["words"] == "Stopped. 2 of 5 were answered.",
        "Asked, then stopped before it answered.": _shown(card, "Asked, then stopped before it answered."),
        "Trying it changed nothing: not this chat, not its model, not your settings.": (
            T.NOTHING_CHANGED_WORDS == "Trying it changed nothing: not this chat, not its model, not your settings."),
        "desk no longer shares its models with this computer.": (
            peer_gone_words("desk") == "desk no longer shares its models with this computer."),
    }
    quoted = set(re.findall(r'"([^"]+)"', section))
    assert quoted == set(said), (quoted - set(said), set(said) - quoted)
    pressed = {
        "Models": _shown(_src("dashboard/app/fleet/page.tsx"), "Models"),
        "Installed": _shown(models_tab, "Installed"),
        "Try it": _shown(models_tab, "Try it"),
        "Not now": _shown(models_tab, "Not now"),
        "Open Connections": _shown(models_tab, "Open Connections"),
        "Stop": _shown(card, "Stop"),
        "Use this model": _shown(card, "Use this model"),
        "Picked for this chat": _shown(card, "Picked for this chat"),
    }
    # A bullet's own heading ends with a full stop ("**Answers only.**").
    bold = {b for b in re.findall(r"\*\*(.+?)\*\*", section) if not b.endswith(".")}
    assert bold == set(pressed), (bold - set(pressed), set(pressed) - bold)
    wrong = [w for w, ok in {**said, **pressed}.items() if not ok]
    assert not wrong, f"the Handbook quotes words the app does not say: {wrong}"
    # Its numbers.
    assert T.ASK_LAST == 5 and "five newest answered questions" in section
    assert "readRecentChats(limit = 8)" in lib and "your eight newest are listed" in section
    assert f"keeps the newest {T.KEEP_RUNS} tries" in section


def test_the_dashboards_own_copies_of_the_daemons_words_agree():
    """The same kind, between the daemon and the dashboard's code: the card's
    words for a try no longer kept when the 404 carries none are the
    daemon's sentence without its count; the Models tab's line for a server
    not in the model menu opens as the chat's refusal does; and the door to
    Connections is found in the daemon's own step words."""
    card = _src("dashboard/components/fleet/ModelTryCard.tsx")
    lib = _src("dashboard/lib/modelLibrary.ts")
    short = re.sub(r" \([^)]*\)", "", T.NOT_KEPT_WORDS)
    assert short == "That try is no longer kept. Try it again." and _shown(card, short), short
    opening = T.NOT_IN_MENU_WORDS.split(", so ")[0].replace("{server}", "${server.label}")
    assert f"`{opening}, so " in lib, opening
    step_rule = re.search(r"export const STEP_ON_CONNECTIONS = /(.+)/;", lib)
    assert step_rule and re.search(step_rule.group(1), L.CONNECT_OLLAMA_STEP), (step_rule, L.CONNECT_OLLAMA_STEP)


async def test_every_way_out_of_a_try_leaves_it_ended(wired, monkeypatch):
    """A break nobody planned for (here: the prompt cannot be built) ends the
    try as failed, in words, with its end event: never left "asking"."""
    app, platform, d, tried, own, seen, routed = wired

    def broken(*a, **kw):
        raise RuntimeError("the persona table could not be read")

    monkeypatch.setattr(T, "system_for", broken)
    tid = _save_chat(platform)
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        run = await _finish(d, r.json()["try"]["id"])
    assert run.state == T.FAILED and run.words.startswith("The try could not finish."), run.words
    assert T.manager_for(d).running() is None and tried.calls == [] and own.calls == []
    assert [p["state"] for k, p in seen if k == EventType.MODEL_TRY_ENDED] == [T.FAILED]


async def test_the_newest_twenty_tries_are_kept_and_an_older_one_says_it_is_no_longer_kept(wired):
    """Review (43-d, note): the Handbook's "Iron Jarvis keeps the newest 20
    tries". Twenty-one tries, each finished, through the real routes: the
    oldest is let go (its card reads 404 in ``NOT_KEPT_WORDS``, and Stop on
    it too) and the newest twenty still read back."""
    app, platform, d, tried, own, seen, routed = wired
    assert T.KEEP_RUNS == 20
    # One answered question, so each try asks once.
    tid = _save_chat(platform, [
        {"role": "user", "content": _q(1)},
        {"role": "assistant", "content": OLD[1], "route": {"provider": OWN_PROVIDER, "model": OWN_MODEL}},
    ])
    ids: list[str] = []
    async with _client(app) as c:
        for _ in range(21):
            r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
            assert r.status_code == 200, r.text
            ids.append(r.json()["try"]["id"])
            run = await _finish(d, ids[-1])
            assert run.state == T.DONE, run.words
        gone = await c.get(f"/chat/try-model/{ids[0]}")
        stop_gone = await c.post(f"/chat/try-model/{ids[0]}/stop")
        kept = [(await c.get(f"/chat/try-model/{i}")).status_code for i in ids[1:]]
    assert gone.status_code == 404 and gone.json()["detail"] == T.NOT_KEPT_WORDS.format(n=20)
    assert stop_gone.status_code == 404
    assert kept == [200] * 20
    assert len(tried.calls) == 21 and own.calls == []


# --------------------------------------------------------------------------- #
# 3. the prompt: the identity spine, as in any chat; the window planned
# --------------------------------------------------------------------------- #
async def test_the_prompt_carries_the_spine(wired):
    from iron_jarvis.daemon.chat_turn import TEXT_ONLY_LINES

    app, platform, d, tried, own, seen, routed = wired
    tid = _save_chat(platform)
    async with _client(app) as c:
        assert (await c.put("/profile", json={"values": {"about": PROFILE_MARK}})).status_code == 200
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        await _finish(d, r.json()["try"]["id"])
    for call in tried.calls:
        system = call["system"]
        assert system.startswith(PERSONA), "the chat's persona does not lead the prompt"
        assert "# Environment" in system and "The model answering (you)" in system
        assert TEXT_ONLY_LINES in system, "the model was not told it has no tools"
        assert PROFILE_MARK in system, "the profile did not reach the prompt"
        assert call["tools"] == []


async def test_the_default_persona_speaks_when_the_chat_has_none(wired, monkeypatch):
    from iron_jarvis.personas.builtins import BUILTIN_PERSONAS

    app, platform, d, tried, own, seen, routed = wired
    slug = "developer"
    monkeypatch.setattr(platform.config, "default_persona", slug)
    tid = _save_chat(platform, persona="")
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        await _finish(d, r.json()["try"]["id"])
    want = str(BUILTIN_PERSONAS[slug].get("prompt") or "").strip()
    assert want and all(call["system"].startswith(want[:60]) for call in tried.calls)


async def test_each_questions_history_is_planned_for_the_tried_models_window(wired, monkeypatch):
    import iron_jarvis.context as ctx_pkg

    app, platform, d, tried, own, seen, routed = wired
    monkeypatch.setattr(platform.config, "model_context_windows", {f"ollama::{QWEN}": 4096})
    windows: list[Any] = []
    real = ctx_pkg.plan_history

    def spy(items, **kw):
        windows.append(kw.get("window"))
        return real(items, **kw)

    monkeypatch.setattr(ctx_pkg, "plan_history", spy)
    long = "word " * 3000  # about 15,000 characters an answer: four do not fit 4k tokens
    msgs = []
    for i in range(1, 7):
        msgs += [{"role": "user", "content": _q(i)}, {"role": "assistant", "content": f"{i} {long}"}]
    tid = _save_chat(platform, msgs)
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        run = await _finish(d, r.json()["try"]["id"])
    assert run.state == T.DONE and windows == [4096] * 5
    last = tried.calls[-1]
    assert last["messages"][-1] == ("user", _q(6))
    sent = sum(len(m) for _r, m in last["messages"])
    assert sent < 4096 * 4, "the history was not planned for the tried model's window"
    assert len(last["messages"]) < 11, "nothing was left out"
    # What was left out is recapped in the system prompt, as chat does.
    assert "# Earlier in this conversation" in last["system"]


# --------------------------------------------------------------------------- #
# 4. from chat: the words arm model_try; it starts the try in THIS chat
# --------------------------------------------------------------------------- #
async def test_try_qwen_on_my_last_five_questions_from_chat(wired, server, monkeypatch):
    from iron_jarvis.core.config import default_permissions
    from iron_jarvis.daemon.chat_turn import config_cards_from_result
    from iron_jarvis.settings import records_library as LT
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.permissions import PermissionEngine

    app, platform, d, tried, own, seen, routed = wired
    assert LT.library_tools_for("try qwen on my last five questions") == ["model_library", "model_try"]
    assert LT.library_tools_for("can you test llama3.2 on these questions?") == ["model_library", "model_try"]
    assert "model_try" not in LT.library_tools_for("which models fit my PC?")
    # A try/test/compare word next to "messages" or "answers" arms nothing
    # unless a model is named (review note: these two arm no library tool).
    assert LT.library_tools_for("send a test message to my phone") == []
    assert LT.library_tools_for("compare these answers") == []
    assert default_permissions()["model_try"] == "allow"

    here = L.Target("ollama", "Ollama on this PC", "ollama", server.url, True, in_menu=True)
    monkeypatch.setattr(LT, "_acting_server", lambda dd, ref: here)
    tid = _save_chat(platform)
    perms = PermissionEngine(default_permissions())

    def ctx(thread_id: str) -> ToolContext:
        return ToolContext(workspace=platform.config.home, session_id="chat", agent_run_id="",
                           config=platform.config, event_bus=platform.event_bus, engine=platform.engine,
                           thread_id=thread_id)

    no_chat = await platform.registry.invoke("model_try", {"model": "qwen"}, ctx(""), perms)
    assert not no_chat.ok and no_chat.error == LT.TRY_NEEDS_A_CHAT
    res = await platform.registry.invoke("model_try", {"model": "qwen"}, ctx(tid), perms)
    assert res.ok, res.error
    card = res.data["model_try"]
    assert card["thread_id"] == tid and card["model"] == QWEN and card["total"] == 5
    assert "items" not in card, "the questions and answers were copied into the reply's record"
    assert "not finished" in res.output and T.NOTHING_CHANGED_WORDS in res.output
    (shown,) = [x for x in config_cards_from_result("model_try", res) if x.get("kind") == "try"]
    assert shown["id"] == card["id"] and shown["choice"] == f"ollama::{QWEN}"
    run = await _finish(d, card["id"])
    assert run.state == T.DONE and len(tried.calls) == 5 and own.calls == []
    assert "GET /api/tags" in server.requests and not [x for x in server.requests if x.startswith("POST")]

    # A server the model menu does not list yet: refused with the step.
    away = L.Target("ollama", "Ollama on this PC", "ollama", server.url, True, in_menu=False,
                    menu_step=L.CONNECT_OLLAMA_STEP)
    monkeypatch.setattr(LT, "_acting_server", lambda dd, ref: away)
    res = await platform.registry.invoke("model_try", {"model": "qwen"}, ctx(tid), perms)
    assert not res.ok and "is not in the model menu yet" in res.error and L.CONNECT_OLLAMA_STEP in res.error


async def test_a_try_is_counted_once_on_the_chats_usage_and_its_progress_stays_off_activity(wired):
    from iron_jarvis.core.models import AgentRun, EventRecord
    from iron_jarvis.eval import call_ledger
    from iron_jarvis.eval.observability import AuditTimeline

    app, platform, d, tried, own, seen, routed = wired
    tid = _save_chat(platform)
    async with _client(app) as c:
        r = await c.post(f"/chat/threads/{tid}/try-model", json={"provider": "ollama", "model": QWEN})
        await _finish(d, r.json()["try"]["id"])
    assert call_ledger.drain(10)
    # One usage row in THIS chat for all five answers, as the tried model's.
    with session_scope(platform.engine) as db:
        rows = [x for x in db.exec(select(AgentRun)) if x.result == call_ledger.TOOL_WORDS["model_try"]]
    assert len(rows) == 1, rows
    assert rows[0].session_id == "chat" and rows[0].thread_id == tid and rows[0].steps == 5
    assert rows[0].output_tokens == 150 and rows[0].input_tokens == sum(900 + n for n in range(1, 6))
    # Every event is stored; Activity shows the try once, as its end.
    with session_scope(platform.engine) as db:
        stored = [x.type for x in db.exec(select(EventRecord))]
    assert stored.count("model.try.progress") == 5 and stored.count("model.try.ended") == 1, stored
    timeline = AuditTimeline(platform.engine)
    assert timeline.query(type="model.try.progress")["entries"] == []
    shown = [e["type"] for e in timeline.query()["entries"] if e["type"].startswith("model.try")]
    assert shown == ["model.try.ended"], shown
