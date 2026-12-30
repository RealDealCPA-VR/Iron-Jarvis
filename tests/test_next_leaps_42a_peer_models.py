"""Next leaps 42-a (build-out plan R3.30): a paired computer's models in your model menu.

With "Use my models" on for the laptop at the desk, the laptop's model menu
lists the desk's models ("qwen3-coder · on desk"), and a chat that picks one
is answered by the desk's model server, through the desk.

Through the REAL code: two ``create_app`` factories in one process (the
harness of ``tests/test_next_leaps_41a_peer_switches.py``), their middleware
(Host guard, install bearer), the real pairing, the real peer door, the real
relay, the real router and both chat lanes. Stand-ins: the network between
the computers (a transport that STREAMS, so a wait and a cut are seen as they
happen) and the desk's model server (an OpenAI-compatible app on the desk's
network that wants the desk's own key).

  M1 "Use my models" off at the desk: the laptop lists none of its models,
     the list is refused, and a call is refused in words AND recorded.
  M2 on: the desk's local model is in the laptop's model menu, on your
     network, "qwen3-coder · on desk"; a model the desk's proxy passes on to
     a cloud service is never offered, nor relayed when asked by name.
  M3 THE DONE-WHEN: a laptop chat with Local only on is answered by the model
     served on the desk (both lanes), counted once on each side with where it
     ran.
  M4 a pairing at a public address reads cloud: Local only refuses it by name.
  M5 the desk's key never leaves the desk: a sentinel sweep over every laptop
     answer, log line, event, error and file.
  M6 D-42.1: the desk's own work goes first; the laptop's message waits for a
     free slot and says so on its live line, then is answered.
  M7 a stream cut on the desk is refused by name, never moved to another
     model; a desk that went to sleep is refused by name too.
  M8 the relay is bounded and narrow: the request is rebuilt from known
     fields, a picture by address is refused, the desk never relays a model
     another computer shares with it, and a switch turned off stops a running
     answer and empties the laptop's menu.
  M9 the laptop never edits, checks or downloads to the desk's servers, and
     never fails over to them.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlmodel import select

from iron_jarvis.core.db import session_scope
from iron_jarvis.core.models import AgentRun
from iron_jarvis.daemon.app import create_app
from iron_jarvis.daemon.auth import PEER_MODELS_PATH, _exempt_for, _is_exempt, is_peer_model_relay
from iron_jarvis.daemon.routes import peers as R
from iron_jarvis.daemon.routes.connections import invalidate_model_catalog, selectable_models
from iron_jarvis.eval import call_ledger
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.fleet.registry import is_peer_provider
from iron_jarvis.fleet.upstreams import RouteTable, Upstream, parse_model_info, upstream_place
from iron_jarvis.peers import allows as A
from iron_jarvis.peers import model_relay as MR
from iron_jarvis.peers import store as S
from iron_jarvis.providers import discovery, egress, own_work

INSTALL = "install-bearer-for-both-computers"
AUTH = {"Authorization": f"Bearer {INSTALL}"}
A_IP, B_IP, GPU_IP = "10.0.0.1", "10.0.0.2", "10.0.0.9"
A_HOST, B_HOST, GPU_HOST = f"{A_IP}:8787", f"{B_IP}:8787", f"{GPU_IP}:11434"
#: The desk's model server's key. Shaped like nothing real (no prefix a
#: scanner knows), long enough to be looked for.
SENTINEL = "sentinel-desk-server-key-42a-not-a-credential"
LOCAL_MODEL, CLOUD_MODEL, HIDDEN_MODEL = "qwen3-coder", "frontier", "hidden-local"
ANSWER = "Answered on the desk's graphics card."


# --------------------------------------------------------------------------- #
# the network: a transport that streams (httpx's own ASGI transport waits for
# the whole answer, which would hide a wait and a cut)
# --------------------------------------------------------------------------- #


class _Body(httpx.AsyncByteStream):
    def __init__(self, queue: asyncio.Queue, task: asyncio.Task, closed: asyncio.Event) -> None:
        self.queue, self.task, self.closed = queue, task, closed

    async def __aiter__(self):
        while True:
            item = await self.queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise httpx.ReadError("the connection broke")
            yield item

    async def aclose(self) -> None:
        self.closed.set()
        if not self.task.done():
            self.task.cancel()


class _LiveASGI(httpx.AsyncBaseTransport):
    def __init__(self, app: Any, client: tuple[str, int]) -> None:
        self.app, self.client = app, client

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
            "method": request.method,
            "headers": [(k.lower(), v) for (k, v) in request.headers.raw],
            "scheme": request.url.scheme, "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0], "query_string": request.url.query,
            "server": (request.url.host, request.url.port), "client": self.client, "root_path": "",
        }
        queue: asyncio.Queue = asyncio.Queue()
        started = asyncio.Event()
        closed = asyncio.Event()
        head: dict[str, Any] = {}
        sent = {"body": False}

        async def receive() -> dict[str, Any]:
            if not sent["body"]:
                sent["body"] = True
                return {"type": "http.request", "body": body, "more_body": False}
            await closed.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                head["status"] = message["status"]
                head["headers"] = message.get("headers", [])
                started.set()
            elif message["type"] == "http.response.body":
                if message.get("body"):
                    await queue.put(message["body"])
                if not message.get("more_body", False):
                    await queue.put(None)

        async def run() -> None:
            try:
                await self.app(scope, receive, send)
            except Exception as exc:  # noqa: BLE001 — a break mid-answer
                if not started.is_set():
                    head["error"] = exc
                    started.set()
                else:
                    await queue.put(exc)

        task = asyncio.create_task(run())
        await started.wait()
        if "error" in head:
            raise httpx.RemoteProtocolError("the server broke before it answered")
        return httpx.Response(head["status"], headers=head["headers"], stream=_Body(queue, task, closed))


class _Network(httpx.AsyncBaseTransport):
    def __init__(self, apps: dict[str, Any], senders: dict[str, str]) -> None:
        self.apps = {host: _LiveASGI(app, (senders[host], 50000)) for host, app in apps.items()}
        self.calls: list[dict[str, Any]] = []
        self.down: set[str] = set()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.netloc.decode()
        self.calls.append({"method": request.method, "url": str(request.url),
                           "auth": request.headers.get("authorization", "")})
        transport = self.apps.get(host)
        if transport is None or host in self.down:
            raise httpx.ConnectError(f"no route to {host}", request=request)
        return await transport.handle_async_request(request)


class _GPU:
    """The desk's model server: OpenAI-compatible, on the desk's network,
    wanting the desk's own key. Records what it was asked."""

    def __init__(self) -> None:
        self.mode = "ok"
        #: The key the server wants (the desk's own); echoed by the error modes.
        self.key = SENTINEL
        self.calls: list[dict[str, Any]] = []
        #: "pause" (a stream) and "slow" (not streamed): the server stops at
        #: ``gate`` (after the first piece of a stream), saying so on
        #: ``reached``, until the test opens it.
        self.gate = asyncio.Event()
        self.reached = asyncio.Event()
        self.app = FastAPI()
        app = self.app

        @app.get("/v1/models")
        async def models() -> dict[str, Any]:
            return {"object": "list", "data": [{"id": LOCAL_MODEL}, {"id": CLOUD_MODEL}]}

        @app.post("/v1/chat/completions")
        async def chat(request: Request) -> Any:
            body = json.loads(await request.body())
            auth = request.headers.get("authorization", "")
            self.calls.append({"auth": auth, "body": body})
            if auth != f"Bearer {self.key}":
                # A real proxy echoes the key it was given (LiteLLM does).
                return JSONResponse({"error": {"message": f"Invalid key: {auth}"}}, status_code=401)
            if self.mode == "error_with_key":
                return JSONResponse({"error": {"message": f"upstream refused key {self.key}"}},
                                    status_code=500)
            if self.mode == "plain_error_with_key":
                from fastapi.responses import PlainTextResponse

                return PlainTextResponse(f"bad gateway for key {self.key}", status_code=502)
            text = ANSWER + (f" (my key is {SENTINEL})" if self.mode == "leak" else "")
            if self.mode == "big":
                text = ANSWER + " " + "y" * 6000
            usage = {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}
            if not body.get("stream"):
                if self.mode == "slow":
                    self.reached.set()
                    await self.gate.wait()
                return {"id": "x", "object": "chat.completion", "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                    "usage": usage}

            async def frames():
                if self.mode == "stream_error_first_naming_desk":
                    # The server's own error as its first words, naming the computer.
                    yield f"data: {json.dumps({'error': {'message': 'desk ran out of memory'}})}\n\n"
                    return
                for i, piece in enumerate((text[:12], text[12:])):
                    if i == 1 and self.mode == "pause":
                        self.reached.set()
                        await self.gate.wait()
                    yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': piece}}]})}\n\n"
                    await asyncio.sleep(0)
                if self.mode == "cut":
                    raise RuntimeError("the desk went to sleep")
                if self.mode == "stream_error_with_key":
                    yield f"data: {json.dumps({'error': {'message': f'failed for {SENTINEL}'}})}\n\n"
                    return
                yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]})}\n\n"
                yield f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n"
                yield "data: [DONE]\n\n"

            return StreamingResponse(frames(), media_type="text/event-stream")


@pytest.fixture()
def lan(monkeypatch):
    monkeypatch.setenv("IRONJARVIS_HOST_ALLOWLIST", f"{A_IP},{B_IP}")
    monkeypatch.setenv("IRONJARVIS_TOKEN", INSTALL)
    holder: dict[str, Any] = {}
    real_init = httpx.AsyncClient.__init__

    def _init(self, *a, **kw):
        kw.pop("transport", None)
        kw["transport"] = holder["net"]
        real_init(self, *a, **kw)

    monkeypatch.setattr(httpx.AsyncClient, "__init__", _init)
    own_work.reset_for_tests()

    def make(apps: dict[str, Any]) -> _Network:
        senders = {A_HOST: B_IP, B_HOST: A_IP, GPU_HOST: B_IP}
        holder["net"] = _Network(apps, senders)
        return holder["net"]

    yield make
    own_work.reset_for_tests()


def _client(host: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url=f"http://{host}", headers=AUTH, timeout=60)


async def _pair(ca, cb) -> None:
    shown = (await cb.post("/peers/code", json={"this_name": "desk"})).json()
    r = await ca.post("/peers/join", json={"address": B_HOST, "code": shown["code"]["code"],
                                            "name": "", "this_name": "laptop"})
    assert r.status_code == 200, r.text


def _desk_server(b) -> None:
    """The desk's own model server "Desk GPU" on its network: qwen3-coder runs
    there; its proxy passes "frontier" on to a cloud service."""
    d = b.state.d
    b.state.platform.secrets.set("endpoint_gpu_key", SENTINEL, kind="token", description="the desk's server key")
    d.fleet.add(FleetNode(id="gpu", label="Desk GPU", base_url=f"http://{GPU_HOST}", kind="vllm",
                          routable=True, api_key_name="endpoint_gpu_key"))
    d.fleet.register_providers(b.state.platform.providers)
    d.fleet.set_reachable("gpu", True)
    discovery._store(f"fleet-gpu|http://{GPU_HOST}", [LOCAL_MODEL, CLOUD_MODEL], at=time.monotonic())
    d.fleet.set_routes("gpu", RouteTable(entries=(
        Upstream(alias=LOCAL_MODEL, model=f"hosted_vllm/{LOCAL_MODEL}", place="local"),
        Upstream(alias=CLOUD_MODEL, model="openrouter/frontier", place="cloud"),
        # Served on the desk's network, but not in the desk's model menu.
        Upstream(alias=HIDDEN_MODEL, model=f"hosted_vllm/{HIDDEN_MODEL}", place="local"),
    )))
    invalidate_model_catalog()


def _token(app) -> str:
    (p,) = S.store_for(app.state.platform).list()
    return app.state.platform.secrets.get(p.out_secret)


async def _setup(tmp_path, lan, *, on: bool = True):
    a, b = create_app(str(tmp_path / "laptop")), create_app(str(tmp_path / "desk"))
    gpu = _GPU()
    net = lan({A_HOST: a, B_HOST: b, GPU_HOST: gpu.app})
    _desk_server(b)
    ca, cb = _client(A_HOST), _client(B_HOST)
    await _pair(ca, cb)
    if on:
        r = await cb.patch("/peers/laptop/allows", json={"may_use_models": True})
        assert r.status_code == 200, r.text
        await R.drain_tells()
        await MR.drain_syncs()
    return a, b, gpu, net, ca, cb


def _peer_rows(app) -> list[dict[str, Any]]:
    invalidate_model_catalog()
    return [r for r in selectable_models(app.state.d) if r.get("source") == "peer"]


def _peer_provider(app) -> str:
    (node,) = app.state.d.fleet.peer_nodes()
    return f"fleet-{node.id}"


def _body(prov: str, *, local_only: bool = True, text: str = "Say hi") -> dict[str, Any]:
    return {"messages": [{"role": "user", "content": text}], "provider": prov, "model": LOCAL_MODEL,
            "local_only": local_only}


def _sse(raw: str) -> list[tuple[str, dict]]:
    out = []
    for block in raw.split("\n\n"):
        ev, data = "", ""
        for line in block.splitlines():
            if line.startswith("event: "):
                ev = line[7:]
            elif line.startswith("data: "):
                data += line[6:]
        if ev:
            out.append((ev, json.loads(data) if data else {}))
    return out


def _events(app, kind: str) -> list[dict[str, Any]]:
    return [e.payload for e in app.state.platform.event_bus.history if e.type == kind]


async def _settle() -> None:
    """The relay's usage rows and events are written by its own clean-up."""
    await MR.drain_background()


def _runs(app) -> list[AgentRun]:
    call_ledger.drain(10)
    with session_scope(app.state.platform.engine) as db:
        rows = list(db.exec(select(AgentRun)))
        for r in rows:
            db.expunge(r)
    return rows


async def _relay(token: str, body: dict[str, Any], server: str = "gpu") -> httpx.Response:
    async with httpx.AsyncClient(base_url=f"http://{B_HOST}", timeout=60) as raw:
        return await raw.post(f"{PEER_MODELS_PATH}/{server}/v1/chat/completions", json=body,
                              headers={"Authorization": f"Bearer {token}"})


async def _close(*clients) -> None:
    for c in clients:
        await c.aclose()


# --------------------------------------------------------------------------- #
# M1 — off: none listed, refused, recorded
# --------------------------------------------------------------------------- #


async def test_with_use_my_models_off_the_laptop_sees_none_and_a_call_is_refused_and_recorded(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan, on=False)
    try:
        # Asked whatever its last word said: the desk's own door refuses.
        assert (await MR.sync(a.state.d)) == {"desk": "refused"}
        assert a.state.d.fleet.peer_nodes() == [] and _peer_rows(a) == []
        token = _token(a)
        async with httpx.AsyncClient(base_url=f"http://{B_HOST}") as raw:
            listed = await raw.get(PEER_MODELS_PATH, headers={"Authorization": f"Bearer {token}"})
        assert listed.status_code == 403
        assert listed.json()["detail"] == A.switch_off_words(A.USE_MODELS, "desk", "laptop")
        r = await _relay(token, {"model": LOCAL_MODEL, "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 403 and "“Use my models” is off" in r.json()["detail"]
        # Review round 4: the OpenAI error shape beside FastAPI's, for any
        # client of the relay (not only this app's adapter, which reads both).
        assert r.json()["error"]["message"] == r.json()["detail"], r.json()
        assert listed.json()["error"]["message"] == listed.json()["detail"], listed.json()
        assert gpu.calls == [], "nothing reached the desk's model server"
        await _settle()
        (rec,) = _events(b, "peer.model_call")
        assert rec["name"] == "laptop" and rec["ok"] is False and rec["refused"] is True
        assert "Use my models" in rec["said"]
        # Neither the install bearer nor no token opens the list or the relay.
        async with httpx.AsyncClient(base_url=f"http://{B_HOST}") as raw:
            for headers in (AUTH, {}):
                assert (await raw.get(PEER_MODELS_PATH, headers=headers)).status_code == 401
                assert (await raw.post(f"{PEER_MODELS_PATH}/gpu/v1/chat/completions", json={},
                                       headers=headers)).status_code == 401
    finally:
        await _close(ca, cb)


def test_the_peer_door_opens_exactly_the_two_model_shapes():
    assert _is_exempt(PEER_MODELS_PATH)
    assert is_peer_model_relay("/peer/v1/models/gpu/v1/chat/completions")
    for guarded in ("/peer/v1/models/", "/peer/v1/models/gpu", "/peer/v1/models/gpu/v1/models",
                    "/peer/v1/models/GPU/v1/chat/completions", "/peer/v1/models/a/b/v1/chat/completions",
                    "/peer/v1/models//v1/chat/completions", "/x/peer/v1/models/gpu/v1/chat/completions",
                    "/peer/v1/models/gpu/v1/chat/completions/x"):
        assert not _is_exempt(guarded), guarded

    def req(method: str, path: str):
        return SimpleNamespace(url=SimpleNamespace(path=path), method=method)

    assert _exempt_for(req("GET", PEER_MODELS_PATH))
    assert not _exempt_for(req("POST", PEER_MODELS_PATH))
    assert _exempt_for(req("POST", "/peer/v1/models/gpu/v1/chat/completions"))
    assert not _exempt_for(req("GET", "/peer/v1/models/gpu/v1/chat/completions"))


def test_use_my_models_can_be_turned_on_now():
    assert A.BY_KEY[A.USE_MODELS].ready is True
    # Next leaps 43-c built "See and manage my models" (peers/library_door).
    assert A.BY_KEY[A.MANAGE_MODELS].ready is True


# --------------------------------------------------------------------------- #
# M2 — on: in the menu, on your network; a cloud-routed model never offered
# --------------------------------------------------------------------------- #


async def test_with_it_on_the_desks_local_model_is_in_the_laptops_menu_and_a_cloud_one_never_is(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        rows = _peer_rows(a)
        assert [r["model"] for r in rows] == [LOCAL_MODEL], "frontier goes to a cloud service on the desk"
        (row,) = rows
        assert row["on_this_network"] is True and row["kind"] == "local" and row["available"] is True
        assert row["label"] == f"{LOCAL_MODEL} · on desk" and row["peer"] == "desk" and row["name"] == "desk"
        assert is_peer_provider(row["provider"])
        assert egress.model_place(row["provider"], a.state.platform.providers, None, LOCAL_MODEL) == "network"
        # The list the desk shares says where each model runs ON THE DESK.
        listing = MR.offered(b.state.d)
        assert listing == [{"id": "gpu", "label": "Desk GPU", "models": [
            {"model": LOCAL_MODEL, "place": "network", "tool_use": None, "vision": None}]}]
        # Asked by name, the cloud-routed one is refused on the desk: nothing
        # is sent to the server, and the words say why.
        r = await _relay(_token(a), {"model": CLOUD_MODEL, "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 403 and "passes it on to a cloud service" in r.json()["detail"]
        # A model the server has that the desk does not list is not shared either.
        r = await _relay(_token(a), {"model": HIDDEN_MODEL, "messages": [{"role": "user", "content": "hi"}]})
        assert r.status_code == 404 and r.json()["detail"] == MR.not_shared_words("desk", HIDDEN_MODEL)
        assert gpu.calls == []
        # Review round 10: judged again at the call, a server the desk itself
        # reads as not answering is refused there, and nothing is sent.
        pm_b = b.state.platform.providers
        real_available = pm_b.available
        pm_b.available = lambda name, *x, **k: name != "fleet-gpu" and real_available(name, *x, **k)
        try:
            r = await _relay(_token(a), {"model": LOCAL_MODEL, "messages": [{"role": "user", "content": "hi"}]})
        finally:
            del pm_b.available
        assert r.status_code == 503 and r.json()["detail"] == MR.server_not_answering_words("desk", "Desk GPU"), r.text
        assert gpu.calls == []
        # The Model servers page shows "desk" as a paired computer's server,
        # answering, with its models, and refuses to change it here.
        (view,) = [n for n in (await ca.get("/fleet")).json()["nodes"] if n["node"]["source"] == "peer"]
        assert view["node"]["label"] == "desk" and view["status"] == "online"
        assert [m["id"] for m in view["models"]] == [LOCAL_MODEL]
        nid = view["node"]["id"]
        # /health names it as its computer (never by its id) for every surface
        # that names a connected model from that list.
        (hrow,) = [r for r in (await ca.get("/health")).json()["providers"] if r["provider"] == f"fleet-{nid}"]
        assert hrow["label"] == "desk" and hrow["available"] is True
        assert all("label" not in r for r in (await cb.get("/health")).json()["providers"]), "no other row changes"
        for call in (ca.patch(f"/fleet/nodes/{nid}", json={"label": "x"}), ca.delete(f"/fleet/nodes/{nid}"),
                     ca.post(f"/fleet/nodes/{nid}/verify", json={})):
            res = await call
            assert res.status_code == 409 and "shared by a paired computer" in res.json()["detail"], res.text
        # Review round 10: "verify all" here never asks the desk's server.
        # The laptop has no server of its own, so the sweep reaches nothing.
        assert [n.id for n in a.state.d.fleet.nodes() if n.source != "peer"] == []
        before = len(gpu.calls)
        swept = (await ca.post("/fleet/verify-all")).json()["results"]
        assert [x["id"] for x in swept] == [] and len(gpu.calls) == before, swept
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# M3 — the Done-when
# --------------------------------------------------------------------------- #


async def test_done_when_a_local_only_laptop_chat_is_answered_by_the_model_on_the_desk(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        r = await ca.post("/chat", json=_body(prov))
        assert r.status_code == 200, r.text
        out = r.json()
        assert ANSWER in out["reply"]
        assert out["route"]["provider"] == prov and out["route"]["local_only"] is True
        assert out["route"]["on_this_network"] is True and out["route"]["allowed_once"] is False
        (call,) = gpu.calls
        assert call["auth"] == f"Bearer {SENTINEL}", "the desk asked its server with ITS OWN key"
        assert call["body"]["model"] == LOCAL_MODEL
        # Even the lane that is not streamed goes through the relay's stream
        # (review): one path on the desk, whose wait keeps the line open.
        assert call["body"].get("stream") is True
        # The stream lane too.
        s = await ca.post("/chat/stream", json=_body(prov))
        done = [dd for ev, dd in _sse(s.text) if ev == "done"]
        assert done and ANSWER in done[0]["reply"], s.text
        # Counted ONCE on each side, with where it ran: the desk's rows say
        # whose call and where; the laptop's are its chat's, under the desk.
        await _settle()
        desk_rows = [x for x in _runs(b) if x.provider == "fleet-gpu"]
        assert len(desk_rows) == 2
        assert {x.result for x in desk_rows} == {"For laptop, a paired computer: ran on your network"}
        assert all(x.input_tokens == 11 and x.output_tokens == 5 and x.cost_usd == 0.0 for x in desk_rows)
        laptop_rows = [x for x in _runs(a) if x.provider == prov]
        assert len(laptop_rows) == 2 and all(x.session_id == "chat" for x in laptop_rows)
        assert not [x for x in _runs(a) if x.provider == "fleet-gpu"]
        calls = _events(b, "peer.model_call")
        assert [c["ok"] for c in calls] == [True, True] and {c["place"] for c in calls} == {"network"}
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# M4 — a public address reads cloud
# --------------------------------------------------------------------------- #


async def test_a_pairing_at_a_public_address_reads_cloud_and_local_only_refuses_it_by_name(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        (peer,) = S.store_for(a.state.platform).list()
        servers = MR._servers_of({"servers": MR.offered(b.state.d)})
        public = SimpleNamespace(id=peer.id, name=peer.name, address="http://203.0.113.7:8787",
                                 out_secret=peer.out_secret)
        nodes, models = MR.nodes_for(public, servers)
        a.state.d.fleet.set_peer_nodes(peer.id, nodes, models, answered=True)
        MR._apply(a.state.d, [])
        (row,) = _peer_rows(a)
        assert row["on_this_network"] is False
        r = await ca.post("/chat", json=_body(row["provider"]))
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "local_only"
        assert r.json()["detail"] == "This chat is local only, so nothing was sent to desk. Pick a local model, or allow desk for this one message."
        # Review round 6 (b): the door every run passes still refuses it by
        # name (the desk still shares, so it is judged by its address).
        r = await ca.post("/sessions", json={"task": "Say hi", "provider": row["provider"], "model": LOCAL_MODEL,
                                             "local_only": True, "wait": False})
        assert r.status_code == 409 and r.json()["code"] == "local_only", r.text
        assert not egress.peer_gone(row["provider"], a.state.platform.providers)
        assert gpu.calls == [] and not any("203.0.113.7" in c["url"] for c in net.calls)
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# M5 — the key never leaves the desk
# --------------------------------------------------------------------------- #


async def test_the_desks_key_never_reaches_the_laptop_sentinel_sweep(tmp_path, lan, caplog):
    caplog.set_level(logging.DEBUG)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    seen: list[str] = []
    try:
        prov = _peer_provider(a)
        for mode, lane in (("leak", "/chat"), ("leak", "/chat/stream"), ("error_with_key", "/chat"),
                           ("error_with_key", "/chat/stream"), ("stream_error_with_key", "/chat/stream"),
                           ("plain_error_with_key", "/chat"), ("plain_error_with_key", "/chat/stream")):
            gpu.mode = mode
            r = await ca.post(lane, json=_body(prov, local_only=False))
            seen.append(r.text)
        # The relay itself, asked directly with the laptop's token.
        for mode in ("error_with_key", "plain_error_with_key"):
            gpu.mode = mode
            direct = await _relay(_token(a), {"model": LOCAL_MODEL, "messages": [{"role": "user", "content": "x"}]})
            assert direct.status_code >= 400 and "Desk GPU" in direct.text, direct.text
            seen.append(direct.text)
        assert MR.HIDDEN in seen[0], "the leak mode's answer reached the laptop with the key taken out"
        # What the server was sent: the desk's key, never the laptop's token.
        assert gpu.calls and all(c["auth"] == f"Bearer {SENTINEL}" for c in gpu.calls)
        laptop_token = _token(a)
        assert all(laptop_token not in json.dumps(c["body"]) for c in gpu.calls)
        # THE SWEEP: every laptop answer, event, log line and file.
        await _settle()
        for text in seen:
            assert SENTINEL not in text
        for e in a.state.platform.event_bus.history:
            assert SENTINEL not in json.dumps(e.payload, default=str)
        for e in b.state.platform.event_bus.history:
            assert SENTINEL not in json.dumps(e.payload, default=str), e.type
        assert SENTINEL not in caplog.text
        home = tmp_path / "laptop"
        for path in home.rglob("*"):
            if path.is_file() and path.stat().st_size < 50_000_000:
                assert SENTINEL.encode() not in path.read_bytes(), path
        for run in _runs(a):
            assert SENTINEL not in (run.result or "")
    finally:
        await _close(ca, cb)


def test_the_mask_takes_a_key_out_across_chunk_ends():
    m = MR._Masker([SENTINEL])
    data = f"data: one {SENTINEL} two {SENTINEL}\n\n".encode()
    out = b"".join(m.feed(data[i:i + 7]) for i in range(0, len(data), 7)) + m.flush()
    assert SENTINEL.encode() not in out and out.count(MR.HIDDEN.encode()) == 2
    # Nothing that could not be a key is held back.
    m2 = MR._Masker([SENTINEL])
    assert m2.feed(b"data: hello\n\n") == b"data: hello\n\n"


async def test_a_short_server_key_is_taken_out_of_the_servers_error_words(tmp_path, lan, caplog):
    """Review round 3: a desk server whose key is short (copied from an
    example) and that echoes it in an error: the key never reaches the laptop,
    in the relay's answer, its words in the laptop's chat or the desk's
    event. (An ANSWER is searched for keys of 8 characters or more, so a
    short key never changes a model's words.)"""
    caplog.set_level(logging.DEBUG)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    short = "k3y-42a"
    assert MR.MIN_ERROR_SECRET <= len(short) < MR.MIN_SECRET
    gpu.key = short
    b.state.platform.secrets.set("endpoint_gpu_key", short, kind="token", description="the desk's server key")
    seen: list[str] = []
    try:
        for mode in ("error_with_key", "plain_error_with_key"):
            gpu.mode = mode
            for stream in (False, True):
                r = await _relay(_token(a), {**_HI, "stream": stream})
                assert r.status_code >= 400 or "error" in r.text, r.text
                seen.append(r.text)
            for lane in ("/chat", "/chat/stream"):
                seen.append((await ca.post(lane, json=_body(_peer_provider(a)))).text)
        assert len(gpu.calls) >= 8 and all(c["auth"] == f"Bearer {short}" for c in gpu.calls)
        await _settle()
        for text in seen:
            assert short not in text, text
        for e in b.state.platform.event_bus.history:
            if e.type == "peer.model_call":
                assert short not in json.dumps(e.payload, default=str), e.payload
        assert short not in caplog.text
        # An answer keeps its words: a short key is never looked for there.
        m = MR._Masker([short])
        assert m.feed(b"data: k3y-42a\n\n") + m.flush() == b"data: k3y-42a\n\n"
        assert m.words("refused k3y-42a") == f"refused {MR.HIDDEN}"
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# M6 — D-42.1: the desk's own work goes first, and the wait says so
# --------------------------------------------------------------------------- #


async def test_the_desks_own_work_goes_first_and_the_laptops_message_waits_and_says_so(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        frames: list[tuple[str, dict]] = []
        waiting = asyncio.Event()

        async def laptop_chat() -> None:
            async with ca.stream("POST", "/chat/stream", json=_body(prov)) as resp:
                buf = ""
                async for chunk in resp.aiter_text():
                    buf += chunk
                    while "\n\n" in buf:
                        block, buf = buf.split("\n\n", 1)
                        frames.extend(_sse(block + "\n\n"))
                        if any(ev == "provider_wait" for ev, _ in frames):
                            waiting.set()

        # A chat of the desk's own is running on its server.
        with own_work.own_call(f"http://{GPU_HOST}/v1/chat/completions"):
            task = asyncio.create_task(laptop_chat())
            await asyncio.wait_for(waiting.wait(), 30)
            assert gpu.calls == [], "the laptop's message waited for the desk's own work"
            (wait,) = [dd for ev, dd in frames if ev == "provider_wait"]
            assert wait["state"] == "waiting"
            assert wait["words"] == "desk is busy with its own work. This message waits for a free slot there."
        await asyncio.wait_for(task, 30)
        assert [dd["state"] for ev, dd in frames if ev == "provider_wait"] == ["waiting", "trying"]
        done = [dd for ev, dd in frames if ev == "done"]
        assert done and ANSWER in done[0]["reply"]
        assert len(gpu.calls) == 1
        await _settle()
        (call,) = [c for c in _events(b, "peer.model_call") if c.get("ok")]
        assert call["waited_s"] >= 0
    finally:
        await _close(ca, cb)


async def test_one_request_at_a_time_per_paired_computer(tmp_path, lan):
    url = f"http://{GPU_HOST}/v1/chat/completions"
    assert own_work.try_take(url, "peer_1") is True
    assert own_work.try_take(url, "peer_1") is False, "a second request from the same computer waits"
    assert own_work.try_take(url, "peer_2") is True, "another computer is not held up by the first"
    with own_work.own_call(url):
        own_work.give_back(url, "peer_1")
        assert own_work.try_take(url, "peer_1") is False, "the desk's own work goes first"
    assert own_work.try_take(url, "peer_1") is True
    own_work.reset_for_tests()


async def test_the_desks_own_model_calls_are_held_as_its_own_work():
    """Every call to one of the user's OWN servers (a budgeted adapter) holds
    the slot while it runs; a hosted provider holds nothing."""
    from iron_jarvis.fleet.adapter import FleetAdapter
    from iron_jarvis.providers.adapters.base import LLMMessage
    from iron_jarvis.providers.adapters.openai import OpenAIAdapter

    seen: list[int] = []
    url = f"http://{GPU_HOST}"

    class _Resp:
        status_code = 200

        def json(self):
            seen.append(own_work.own_calls(url))
            return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}}

    class _Http:
        async def post(self, *a, **kw):
            return _Resp()

    node = FleetNode(id="gpu", base_url=url, routable=True)
    own = FleetAdapter(node=node, model="m")
    own._http = _Http()
    await own.complete(system="", messages=[LLMMessage(role="user", content="x")], tools=[])
    hosted = OpenAIAdapter(model="gpt", api_key="not-a-key", base_url=f"{url}/v1/chat/completions")
    hosted._http = _Http()
    await hosted.complete(system="", messages=[LLMMessage(role="user", content="x")], tools=[])
    assert seen == [1, 0] and own_work.own_calls(url) == 0
    own_work.reset_for_tests()


# --------------------------------------------------------------------------- #
# M7 — a cut is refused by name, never moved
# --------------------------------------------------------------------------- #


async def test_a_stream_cut_on_the_desk_is_refused_by_name_and_never_moved_to_another_model(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        gpu.mode = "cut"
        s = await ca.post("/chat/stream", json=_body(prov))
        errors = [dd for ev, dd in _sse(s.text) if ev == "error"]
        assert errors, s.text
        words = json.dumps(errors[0])
        assert "desk" in words and "stopped in the middle of the answer" in words
        assert not [dd for ev, dd in _sse(s.text) if ev == "done" and ANSWER in (dd.get("reply") or "")]
        assert _events(a, "provider.failover") == []
        # The desk went to sleep: refused by name, nothing else asked.
        gpu.mode = "ok"
        net.down.add(B_HOST)
        r = await ca.post("/chat", json=_body(prov))
        assert r.status_code >= 400 and "desk" in r.text, r.text
        assert _events(a, "provider.failover") == []
        net.down.discard(B_HOST)
    finally:
        await _close(ca, cb)


def test_a_paired_computers_server_is_never_a_failover_candidate_and_always_refuses(tmp_path):
    from iron_jarvis.providers.router import ModelRouter

    app = create_app(str(tmp_path / "laptop"))
    fleet, pm = app.state.d.fleet, app.state.platform.providers
    peer = SimpleNamespace(id="peer_abc", name="desk", address="http://10.0.0.2:8787", out_secret="peer.x.out")
    nodes, models = MR.nodes_for(peer, MR._servers_of({"servers": [
        {"id": "gpu", "label": "Desk GPU", "models": [{"model": LOCAL_MODEL}]}]}))
    fleet.set_peer_nodes(peer.id, nodes, models, answered=True)
    fleet.register_providers(pm)
    prov = f"fleet-{nodes[0].id}"
    assert prov not in pm.runtime_provider_names()
    router: ModelRouter = app.state.platform.router
    router._local_policy = lambda: "failover"
    assert router._refuses_failover(prov, RuntimeError("boom")) == "answered_error"
    assert router._refuses_failover("fleet-gpu", RuntimeError("boom")) is None


def test_a_paired_computer_is_never_this_pc_even_at_this_pcs_own_address(tmp_path):
    """Two Iron Jarvis on one PC, paired by its loopback address (the scratch
    daemons of the Done-when): the desk is still another computer."""
    app = create_app(str(tmp_path / "laptop"))
    fleet, pm = app.state.d.fleet, app.state.platform.providers
    peer = SimpleNamespace(id="peer_abc", name="desk", address="http://127.0.0.1:18702", out_secret="peer.x.out")
    nodes, models = MR.nodes_for(peer, MR._servers_of({"servers": [
        {"id": "gpu", "label": "Desk GPU", "models": [{"model": LOCAL_MODEL}]}]}))
    fleet.set_peer_nodes(peer.id, nodes, models, answered=True)
    fleet.register_providers(pm)
    prov = f"fleet-{nodes[0].id}"
    assert egress.stays_on_this_network(prov, pm, None, LOCAL_MODEL) is True
    assert egress.model_place(prov, pm, None, LOCAL_MODEL) == "network"


async def test_a_desk_that_refuses_drops_its_models_even_when_its_last_word_said_on(tmp_path, lan):
    """The desk's switch went off while the laptop was away (the tell never
    arrived): the laptop's next ask is refused, and the desk's models leave
    its menu at once, whatever the laptop's card last heard."""
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        assert _peer_rows(a)
        net.down.add(A_HOST)
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        net.down.discard(A_HOST)
        (peer,) = S.store_for(a.state.platform).list()
        assert A.USE_MODELS in A.they_allow_of(peer.they_allow_json)["allows"], "the tell was missed"
        assert (await MR.sync(a.state.d)) == {"desk": "refused"}
        assert a.state.d.fleet.peer_nodes() == [] and _peer_rows(a) == []
        # The card's cached word follows the desk's answer.
        (peer,) = S.store_for(a.state.platform).list()
        assert A.USE_MODELS not in A.they_allow_of(peer.they_allow_json)["allows"]
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# M8 — bounded and narrow
# --------------------------------------------------------------------------- #


def test_the_request_is_rebuilt_from_known_fields_and_a_picture_by_address_is_refused():
    body = {"model": "m", "messages": [{"role": "user", "content": "x"}], "stream": True,
            "api_base": "https://elsewhere.example", "api_key": "x", "metadata": {"a": 1}}
    assert MR.clean_body(body) == {"model": "m", "messages": [{"role": "user", "content": "x"}], "stream": True}
    pic = {"model": "m", "messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "http://10.0.0.5/admin.png"}}]}]}
    with pytest.raises(MR.BodyRefused):
        MR.clean_body(pic)
    ok = {"model": "m", "messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]}]}
    assert MR.clean_body(ok)["messages"] == ok["messages"]


async def test_the_desk_never_relays_a_model_another_computer_shares_with_it(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        # The desk itself is shared a server by some third computer.
        third = SimpleNamespace(id="peer_third", name="studio", address="http://10.0.0.7:8787",
                                out_secret="peer.t.out")
        nodes, models = MR.nodes_for(third, MR._servers_of({"servers": [
            {"id": "big", "label": "Big", "models": [{"model": "llama-70b"}]}]}))
        b.state.d.fleet.set_peer_nodes(third.id, nodes, models, answered=True)
        MR._apply(b.state.d, [])
        assert [s["id"] for s in MR.offered(b.state.d)] == ["gpu"]
        r = await _relay(_token(a), {"model": "llama-70b", "messages": [{"role": "user", "content": "x"}]},
                         server=nodes[0].id)
        assert r.status_code == 404
    finally:
        await _close(ca, cb)


async def test_turning_it_off_stops_a_running_answer_and_empties_the_laptops_menu(tmp_path, lan, monkeypatch):
    # The waiting request hears the switch at once, never at its next tick.
    monkeypatch.setattr(MR, "WAIT_TICK_S", 600.0)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        assert _peer_rows(a)
        prov = _peer_provider(a)
        frames: list[tuple[str, dict]] = []
        waiting = asyncio.Event()

        async def laptop_chat() -> None:
            async with ca.stream("POST", "/chat/stream", json=_body(prov)) as resp:
                async for chunk in resp.aiter_text():
                    frames.extend(_sse(chunk))
                    if any(ev == "provider_wait" for ev, _ in frames):
                        waiting.set()

        with own_work.own_call(f"http://{GPU_HOST}/v1/chat/completions"):
            task = asyncio.create_task(laptop_chat())
            await asyncio.wait_for(waiting.wait(), 30)
            off = await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
            assert off.status_code == 200
            # Still inside the desk's own work: the laptop's message ends now.
            await asyncio.wait_for(task, 20)
        errors = [dd for ev, dd in frames if ev == "error"]
        assert errors and "“Use my models” was turned off" in json.dumps(errors[0], ensure_ascii=False)
        assert gpu.calls == [], "the waiting message never reached the model"
        await R.drain_tells()
        await MR.drain_syncs()
        assert a.state.d.fleet.peer_nodes() == [] and _peer_rows(a) == []
        assert MR._saved_path(a.state.d).exists()
        assert "peer_" not in MR._saved_path(a.state.d).read_text(encoding="utf-8")
    finally:
        await _close(ca, cb)


async def test_a_restart_lists_what_was_kept_before_the_desk_answers(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        kept = json.loads(MR._saved_path(a.state.d).read_text(encoding="utf-8"))
        assert SENTINEL not in json.dumps(kept) and _token(a) not in json.dumps(kept)
        again = create_app(str(tmp_path / "laptop"))
        assert MR.load_saved(again.state.d) == 1
        (node,) = again.state.d.fleet.peer_nodes()
        assert again.state.d.fleet.peer_state(node.id) == (None, "")
        assert again.state.d.fleet.peer_snapshot(node).status == "unknown"
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# M9 — the laptop never acts on the desk's servers by itself
# --------------------------------------------------------------------------- #


def test_a_paired_computers_server_is_never_saved_sampled_or_given_a_reserved_id(tmp_path):
    from iron_jarvis.fleet.sampler import FleetSampler

    app = create_app(str(tmp_path / "laptop"))
    fleet = app.state.d.fleet
    peer = SimpleNamespace(id="peer_abc", name="desk", address="http://10.0.0.2:8787", out_secret="peer.x.out")
    nodes, models = MR.nodes_for(peer, MR._servers_of({"servers": [
        {"id": "gpu", "label": "Desk GPU", "models": [{"model": LOCAL_MODEL}]}]}))
    fleet.set_peer_nodes(peer.id, nodes, models, answered=True)
    assert [n.source for n in fleet.nodes()].count("peer") == 1
    assert not any(str(r.get("id", "")).startswith("peer-") for r in (app.state.platform.config.fleet_nodes or []))
    with pytest.raises(ValueError):
        fleet.add(FleetNode(id=nodes[0].id, base_url="http://10.0.0.3:1"))

    asked: list[Any] = []
    sampler = FleetSampler(fleet, probe=lambda node, **kw: asked.append(node))
    snap, kids = sampler._probe_one(nodes[0])
    assert asked == [] and kids == [] and snap.status == "online"
    assert [m.id for m in snap.models] == [LOCAL_MODEL]
    # Review round 10 (M9): never a place the model library downloads to.
    # Next leaps 43-c lists it there (its computer's name, "not known"), with
    # no press: only "See and manage my models" on that computer gives any.
    from iron_jarvis.fleet import library

    (shown,) = [t for t in library.targets(app.state.d, paired=True) if t.id == nodes[0].id]
    assert shown.computer == "desk" and shown.manage is False and shown.downloads is False
    assert not any(library.actions_of(shown)[a] for a in library.ACTIONS)
    # 43-c review: only the library's own views list it; search by meaning,
    # the downloads' places and a press made here never see it.
    assert nodes[0].id not in [t.id for t in library.targets(app.state.d)]


async def test_removing_the_pairing_empties_the_laptops_menu_on_both_sides(tmp_path, lan):
    """Remove on either computer: the desk's models leave the laptop's menu,
    and the kept list forgets them."""
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        assert _peer_rows(a)
        r = await ca.delete("/peers/desk")
        assert r.status_code == 200 and r.json()["told"] is True
        assert a.state.d.fleet.peer_nodes() == [] and _peer_rows(a) == []
        assert json.loads(MR._saved_path(a.state.d).read_text(encoding="utf-8")) == {}
    finally:
        await _close(ca, cb)


async def test_the_desks_removal_cuts_a_running_answer_and_the_laptops_side_forgets(tmp_path, lan, monkeypatch):
    monkeypatch.setattr(MR, "WAIT_TICK_S", 600.0)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        frames: list[tuple[str, dict]] = []
        waiting = asyncio.Event()

        async def laptop_chat() -> None:
            async with ca.stream("POST", "/chat/stream", json=_body(prov)) as resp:
                async for chunk in resp.aiter_text():
                    frames.extend(_sse(chunk))
                    if any(ev == "provider_wait" for ev, _ in frames):
                        waiting.set()

        with own_work.own_call(f"http://{GPU_HOST}/v1/chat/completions"):
            task = asyncio.create_task(laptop_chat())
            await asyncio.wait_for(waiting.wait(), 30)
            gone = await cb.delete("/peers/laptop")
            assert gone.status_code == 200
            await asyncio.wait_for(task, 20)
        assert gpu.calls == [], "a removed computer's message never reaches the model"
        assert a.state.d.fleet.peer_nodes() == [], "the desk told the laptop, which forgot its models"
    finally:
        await _close(ca, cb)


async def test_a_lease_gives_its_slot_back_once_even_when_the_answer_never_starts(monkeypatch):
    """The other computer went away before the first byte: the body never
    ran, and the timer gives the slot back (once)."""
    own_work.reset_for_tests()
    url = f"http://{GPU_HOST}/v1/chat/completions"
    finished: list[int] = []

    async def finish() -> None:
        finished.append(1)

    monkeypatch.setattr(MR, "START_GRACE_S", 0.0)
    lease = MR._Lease(url, "peer_1", finish)
    assert lease.take() and not own_work.try_take(url, "peer_1")
    lease.guard_start()
    for _ in range(3):
        await asyncio.sleep(0)
    await MR.drain_background()
    assert lease.done and own_work.try_take(url, "peer_1"), "the slot came back"
    own_work.give_back(url, "peer_1")
    lease.end()
    await MR.drain_background()
    assert finished == [1], "ended once"
    started = MR._Lease(url, "peer_2", finish)
    started.take()
    started.started = True
    started.guard_start()
    for _ in range(3):
        await asyncio.sleep(0)
    assert not started.done, "an answer under way keeps its slot"
    started.end()
    own_work.reset_for_tests()


# --------------------------------------------------------------------------- #
# Review round 1: the request that is not streamed, the caps, the cloud
# models of a local Ollama, a desk that turned it on while the laptop slept
# --------------------------------------------------------------------------- #


def _spy_waits(monkeypatch) -> asyncio.Event:
    """Set when a relay starts waiting for a free slot (event-driven: the
    test waits for exactly the thing it asserts)."""
    waiting = asyncio.Event()
    real = own_work.wait_change

    async def spy(seconds: float) -> None:
        waiting.set()
        await real(seconds)

    monkeypatch.setattr(own_work, "wait_change", spy)
    return waiting


_HI = {"model": LOCAL_MODEL, "messages": [{"role": "user", "content": "hi"}]}


@pytest.mark.parametrize("how", ["switch", "remove"])
async def test_a_request_not_streamed_that_waits_hears_the_switch_and_remove(tmp_path, lan, monkeypatch, how):
    monkeypatch.setattr(MR, "WAIT_TICK_S", 600.0)
    waiting = _spy_waits(monkeypatch)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        token = _token(a)
        with own_work.own_call(f"http://{GPU_HOST}/v1/chat/completions"):
            task = asyncio.create_task(_relay(token, _HI))
            await asyncio.wait_for(waiting.wait(), 30)
            if how == "switch":
                assert (await cb.patch("/peers/laptop/allows", json={"may_use_models": False})).status_code == 200
            else:
                assert (await cb.delete("/peers/laptop")).status_code == 200
            # Still inside the desk's own work: it ends now, refused in words.
            r = await asyncio.wait_for(task, 20)
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == MR.switched_off_words("desk")
        assert gpu.calls == [], "the waiting request never reached the model"
        await _settle()
        assert [c["ok"] for c in _events(b, "peer.model_call")] == [False]
    finally:
        await _close(ca, cb)


async def test_an_answer_not_streamed_already_under_way_stops_when_the_switch_goes_off(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        gpu.mode = "slow"
        task = asyncio.create_task(_relay(_token(a), _HI))
        await asyncio.wait_for(gpu.reached.wait(), 30)  # the server is working on it
        assert (await cb.patch("/peers/laptop/allows", json={"may_use_models": False})).status_code == 200
        # At once: the server has still not answered.
        r = await asyncio.wait_for(task, 20)
        assert not gpu.gate.is_set()
        assert r.status_code == 403 and r.json()["detail"] == MR.switched_off_words("desk"), r.text
        assert ANSWER not in r.text
        await _settle()
        (rec,) = _events(b, "peer.model_call")
        assert rec["ok"] is False and rec["said"] == MR.switched_off_words("desk")
    finally:
        gpu.gate.set()
        await _close(ca, cb)


async def test_a_streamed_answer_under_way_stops_at_its_next_chunk_when_the_switch_goes_off(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        gpu.mode = "pause"
        seen = ""
        async with httpx.AsyncClient(base_url=f"http://{B_HOST}", timeout=60) as raw:
            async with raw.stream("POST", f"{PEER_MODELS_PATH}/gpu/v1/chat/completions",
                                  json={**_HI, "stream": True},
                                  headers={"Authorization": f"Bearer {_token(a)}"}) as resp:
                assert resp.status_code == 200
                chunks = resp.aiter_text()
                while ANSWER[:12] not in seen:
                    seen += await asyncio.wait_for(chunks.__anext__(), 20)
                await asyncio.wait_for(gpu.reached.wait(), 20)
                off = await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
                assert off.status_code == 200
                gpu.gate.set()  # the server sends the rest: the relay passes none of it on
                async for chunk in chunks:
                    seen += chunk
        assert ANSWER[12:] not in seen, seen
        errors = [json.loads(line[6:])["error"] for line in seen.splitlines()
                  if line.startswith("data: ") and '"error"' in line]
        assert errors == [{"message": MR.switched_off_words("desk"), "code": 403, MR.RELAY_KEY: True}], seen
    finally:
        gpu.gate.set()
        await _close(ca, cb)


async def test_a_wait_past_its_limit_is_refused_in_words_and_nothing_reaches_the_model(tmp_path, lan, monkeypatch):
    """Both limits (a streamed request and one that is not), read through the
    module, set to nothing: refused at once, no timer needed."""
    monkeypatch.setattr(MR, "STREAM_WAIT_MAX_S", 0.0)
    monkeypatch.setattr(MR, "PLAIN_WAIT_MAX_S", 0.0)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        token = _token(a)
        with own_work.own_call(f"http://{GPU_HOST}/v1/chat/completions"):
            plain = await asyncio.wait_for(_relay(token, _HI), 20)
            streamed = await asyncio.wait_for(_relay(token, {**_HI, "stream": True}), 20)
        assert plain.status_code == 503 and plain.json()["detail"] == MR.busy_words("desk", 0.0), plain.text
        error = [json.loads(line[6:]) for line in streamed.text.splitlines()
                 if line.startswith("data: ") and '"error"' in line]
        assert error == [{"error": {"message": MR.busy_words("desk", 0.0), "code": 503, MR.RELAY_KEY: True}}], streamed.text
        assert gpu.calls == []
        # Review round 2: nothing ran, so the desk's usage holds no model
        # call for them; each refusal is recorded by its event, in its words,
        # and never says where it "ran".
        await _settle()
        assert not [x for x in _runs(b) if x.provider == "fleet-gpu"], "a refusal is never counted as a call"
        calls = _events(b, "peer.model_call")
        assert len(calls) == 2 and all(c["ok"] is False and "place" not in c for c in calls), calls
        assert {c["said"] for c in calls} == {MR.busy_words("desk", 0.0)}
    finally:
        await _close(ca, cb)


def test_a_wait_is_said_as_long_as_it_really_was():
    assert MR.busy_words("desk", 40.0).startswith("desk was busy with its own work for 40 seconds,")
    assert "for 5 minutes," in MR.busy_words("desk", 300.0)
    assert "for 1 minute," in MR.busy_words("desk", 60.0)
    assert "for 1 second," in MR.busy_words("desk", 0.0)


async def test_a_request_over_the_size_limit_is_refused_before_anything_reaches_the_model(tmp_path, lan, monkeypatch):
    monkeypatch.setattr(MR, "MAX_BODY_BYTES", 200)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        big = {**_HI, "messages": [{"role": "user", "content": "x" * 400}]}
        # Sent in pieces, with no length up front: the cap is read as it comes.

        async def pieces():
            data = json.dumps(big).encode()
            for i in range(0, len(data), 64):
                yield data[i:i + 64]

        async with httpx.AsyncClient(base_url=f"http://{B_HOST}", timeout=60) as raw:
            r = await raw.post(f"{PEER_MODELS_PATH}/gpu/v1/chat/completions", content=pieces(),
                               headers={"Authorization": f"Bearer {_token(a)}",
                                        "Content-Type": "application/json"})
        assert r.status_code == 413 and r.json()["detail"] == "That request is too large to take.", r.text
        assert gpu.calls == []
    finally:
        await _close(ca, cb)


async def test_a_declared_size_over_the_limit_is_refused_before_the_body_is_read(monkeypatch):
    from fastapi import HTTPException

    monkeypatch.setattr(MR, "MAX_BODY_BYTES", 200)

    class _Request:
        headers = {"content-length": "201"}

        async def stream(self):
            raise AssertionError("the body was read")
            yield b""  # pragma: no cover

    with pytest.raises(HTTPException) as err:
        await MR._read_body(_Request())
    assert err.value.status_code == 413


def _desk_ollama(b) -> None:
    """A plain Ollama on the desk's network (no routing table: not a proxy):
    one local model and one of Ollama's CLOUD models, which runs on Ollama's
    servers under the desk's Ollama sign-in."""
    d = b.state.d
    d.fleet.add(FleetNode(id="box", label="Desk Ollama", base_url="http://10.0.0.8:11434", kind="ollama",
                          routable=True))
    d.fleet.register_providers(b.state.platform.providers)
    d.fleet.set_reachable("box", True)
    discovery._store("fleet-box|http://10.0.0.8:11434", ["llama3.2:3b", OLLAMA_CLOUD], at=time.monotonic())
    invalidate_model_catalog()


OLLAMA_CLOUD = "qwen3-coder:480b-cloud"


async def test_an_ollama_cloud_model_on_the_desks_own_ollama_is_never_shared(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        _desk_ollama(b)
        box = [s for s in MR.offered(b.state.d) if s["id"] == "box"]
        assert box and [m["model"] for m in box[0]["models"]] == ["llama3.2:3b"], box
        r = await _relay(_token(a), {**_HI, "model": OLLAMA_CLOUD}, server="box")
        assert r.status_code == 403, r.text
        assert r.json()["detail"] == MR.cloud_words("desk", OLLAMA_CLOUD)
        assert not any("10.0.0.8" in c["url"] for c in net.calls), "nothing was sent to the desk's Ollama"
        # The one predicate: the desk's own Local only reads it as cloud too.
        pm = b.state.platform.providers
        assert egress.stays_on_this_network("fleet-box", pm, None, OLLAMA_CLOUD) is False
        assert egress.model_place("fleet-box", pm, None, OLLAMA_CLOUD) == "cloud"
        assert egress.model_place("fleet-box", pm, None, "llama3.2:3b") == "network"
    finally:
        await _close(ca, cb)


async def test_the_laptop_asks_at_start_even_when_it_missed_the_desks_tell(tmp_path, lan):
    """The desk turned "Use my models" on while the laptop was away: its tell
    never arrived. The laptop's next start lists the desk's models, and its
    card's word follows."""
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan, on=False)
    try:
        net.down.add(A_HOST)
        assert (await cb.patch("/peers/laptop/allows", json={"may_use_models": True})).status_code == 200
        await R.drain_tells()
        net.down.discard(A_HOST)
        (peer,) = S.store_for(a.state.platform).list()
        assert A.USE_MODELS not in A.they_allow_of(peer.they_allow_json)["allows"], "the tell was missed"
        await MR.start(a.state.d)
        assert [r["model"] for r in _peer_rows(a)] == [LOCAL_MODEL]
        (peer,) = S.store_for(a.state.platform).list()
        assert A.USE_MODELS in A.they_allow_of(peer.they_allow_json)["allows"]
    finally:
        await _close(ca, cb)


async def test_a_persons_undo_on_the_desk_brings_the_models_back_to_the_laptops_menu(tmp_path, lan):
    from iron_jarvis.settings import records_peers as RP
    from iron_jarvis.tools.base import ToolContext

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    p = b.state.platform
    try:
        assert _peer_rows(a)
        ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                          event_bus=p.event_bus, engine=p.engine, thread_id="chat_t1")
        res = await p.registry.invoke(RP.WRITER, {"computer": "laptop", "switch": A.USE_MODELS}, ctx,
                                      p.permissions)
        assert res.ok, res.error
        await R.drain_tells()
        await MR.drain_syncs()
        assert _peer_rows(a) == [], "off in chat: gone from the laptop's menu"
        action = (await cb.get(f"/config/changes/{res.data['record_change']['change_id']}")).json()["action_id"]
        pressed = await cb.post(f"/undo/{action}")
        assert pressed.status_code == 200, pressed.text
        # The Undo told the laptop, which asked again: back in its menu.
        await R.drain_tells()
        await MR.drain_syncs()
        assert [r["model"] for r in _peer_rows(a)] == [LOCAL_MODEL]
    finally:
        await _close(ca, cb)


async def test_the_lane_that_is_not_streamed_waits_like_a_streamed_one(tmp_path, lan, monkeypatch):
    """The laptop's POST chat lane goes through the relay's stream: it waits
    for the desk's own work (never the 40-second silent path) and is then
    answered."""
    monkeypatch.setattr(MR, "PLAIN_WAIT_MAX_S", 0.0)
    waiting = _spy_waits(monkeypatch)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        with own_work.own_call(f"http://{GPU_HOST}/v1/chat/completions"):
            task = asyncio.create_task(ca.post("/chat", json=_body(prov)))
            await asyncio.wait_for(waiting.wait(), 30)
            assert gpu.calls == []
            # A call to ANOTHER computer is not this computer's own work.
            assert own_work.own_calls(f"http://{B_HOST}") == 0
        r = await asyncio.wait_for(task, 30)
        assert r.status_code == 200, r.text
        assert ANSWER in r.json()["reply"]
        assert len(gpu.calls) == 1
    finally:
        await _close(ca, cb)


async def test_the_laptops_check_before_a_call_asks_the_desks_door_never_a_path_it_turns_away(tmp_path, lan):
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        net.calls.clear()
        r = await ca.post("/chat", json=_body(_peer_provider(a)))
        assert r.status_code == 200, r.text
        gets = [c for c in net.calls if c["method"] == "GET" and c["url"].startswith(f"http://{B_HOST}")]
        assert gets and all(c["url"] == f"http://{B_HOST}{PEER_MODELS_PATH}" for c in gets), gets
        assert all(c["auth"] == f"Bearer {_token(a)}" for c in gets)
    finally:
        await _close(ca, cb)


async def test_a_switch_turned_off_as_the_request_arrives_is_seen(tmp_path, lan, monkeypatch):
    """The pairing read at the door said on; the switch went off before the
    relay's own read: refused, nothing sent."""
    from iron_jarvis.peers import door

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    real = door.peer_for

    async def late(platform, request, switch=None, **kw):
        peer = await real(platform, request, switch, **kw)
        S.store_for(platform).set_allows(peer.id, {A.USE_MODELS: False})
        return peer

    monkeypatch.setattr(door, "peer_for", late)
    try:
        r = await _relay(_token(a), _HI)
        assert r.status_code == 403 and "“Use my models” is off" in r.json()["detail"], r.text
        assert gpu.calls == []
    finally:
        await _close(ca, cb)


async def test_a_large_request_and_answer_are_read_and_written_off_the_event_loop(tmp_path, lan, monkeypatch):
    import threading

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    loop_thread = threading.get_ident()
    on_loop: list[str] = []

    def _watch(name, real):
        def call(arg, *a, **kw):
            size = len(arg) if isinstance(arg, (str, bytes, bytearray)) else len(json.dumps(arg))
            if size >= 5000 and threading.get_ident() == loop_thread:
                on_loop.append(name)
            return real(arg, *a, **kw)
        return call

    spy = SimpleNamespace(loads=_watch("loads", json.loads), dumps=_watch("dumps", json.dumps))
    monkeypatch.setattr(MR, "json", spy)
    try:
        gpu.mode = "big"
        big = {**_HI, "messages": [{"role": "user", "content": "x" * 6000}]}
        r = await _relay(_token(a), big)
        assert r.status_code == 200 and "y" * 6000 in r.text, r.text[:300]
        assert len(gpu.calls) == 1
        assert on_loop == [], f"read or written on the event loop: {on_loop}"
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# Review round 2
# --------------------------------------------------------------------------- #

#: A name the desk's proxy serves from one of Ollama's CLOUD models.
PROXY_CLOUD = "big-coder"
OLLAMA_CLOUD_UPSTREAM = "ollama_chat/qwen3-coder:480b-cloud"


def test_an_ollama_cloud_model_behind_a_proxy_reads_cloud_wherever_its_ollama_runs():
    for api_base in ("http://localhost:11434", "http://10.0.0.8:11434", ""):
        assert upstream_place(OLLAMA_CLOUD_UPSTREAM, api_base) == "cloud", api_base
        assert upstream_place("ollama/gpt-oss:120b-cloud", api_base) == "cloud", api_base
        assert upstream_place("ollama/llama3.2:3b", api_base) == "local", api_base
    # A table saved before this reading was kept says the same at once.
    saved = RouteTable.from_json({"entries": [
        {"alias": PROXY_CLOUD, "model": OLLAMA_CLOUD_UPSTREAM, "place": "local"},
        {"alias": LOCAL_MODEL, "model": f"hosted_vllm/{LOCAL_MODEL}", "place": "local"}]})
    assert saved.place(PROXY_CLOUD) == "cloud" and saved.place(LOCAL_MODEL) == "local"
    assert saved.place("fleet") == "cloud", "a hidden alias may reach the cloud one"


async def test_a_name_the_desks_proxy_sends_to_an_ollama_cloud_model_is_never_shared(tmp_path, lan):
    """Review round 2: the desk's LiteLLM proxy serves "big-coder" from an
    Ollama CLOUD model, through an Ollama on the proxy's own machine (an
    address on the desk's network, or none). It runs on Ollama's servers
    under the desk's Ollama sign-in: never offered, never relayed, and the
    desk's own Local only reads it as cloud (the one predicate)."""
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        d, pm = b.state.d, b.state.platform.providers
        for api_base in ("http://localhost:11434", ""):
            params = {"model": OLLAMA_CLOUD_UPSTREAM}
            if api_base:
                params["api_base"] = api_base
            table = parse_model_info({"data": [
                {"model_name": LOCAL_MODEL,
                 "litellm_params": {"model": f"hosted_vllm/{LOCAL_MODEL}", "api_base": "http://10.0.0.9:8000"}},
                {"model_name": PROXY_CLOUD, "litellm_params": params},
            ]})
            assert table is not None and table.place(PROXY_CLOUD) == "cloud", api_base
            d.fleet.set_routes("gpu", table)
            discovery._store(f"fleet-gpu|http://{GPU_HOST}", [LOCAL_MODEL, PROXY_CLOUD], at=time.monotonic())
            invalidate_model_catalog()
            assert egress.stays_on_this_network("fleet-gpu", pm, None, PROXY_CLOUD) is False
            assert egress.model_place("fleet-gpu", pm, None, PROXY_CLOUD) == "cloud"
            assert [m["model"] for s in MR.offered(d) for m in s["models"]] == [LOCAL_MODEL], api_base
            r = await _relay(_token(a), {**_HI, "model": PROXY_CLOUD})
            assert r.status_code == 403, r.text
            assert r.json()["detail"] == MR.cloud_words("desk", PROXY_CLOUD)
        assert gpu.calls == [], "nothing was sent to the desk's model server"
        # The laptop asks again: only the local model is in its menu.
        assert (await MR.sync(a.state.d)) == {"desk": "shared"}
        assert [r["model"] for r in _peer_rows(a)] == [LOCAL_MODEL]
    finally:
        await _close(ca, cb)


async def test_a_paired_computers_model_calls_never_run_out_of_the_guessing_budget(tmp_path, lan):
    """Review round 2: a model call and the laptop's check before it spend
    nothing of the per-address budget that stops token guessing (41-a's 60 a
    minute): a busy chat or agent run is answered past it. A token no
    pairing here made still spends it, and past it the address is refused
    before any read. One minute that never ends (an injected clock)."""
    from iron_jarvis.agents.task_door import ADDRESS_TRIES_MAX, door_for

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    door = door_for(b.state.platform)
    now = time.monotonic()
    door._clock = lambda: now
    try:
        token = _token(a)
        over = ADDRESS_TRIES_MAX + 5
        codes = [(await _relay(token, _HI)).status_code for _ in range(over)]
        assert codes == [200] * over, codes
        assert len(gpu.calls) == over
        async with httpx.AsyncClient(base_url=f"http://{B_HOST}", timeout=60) as raw:
            for _ in range(5):
                listed = await raw.get(PEER_MODELS_PATH, headers={"Authorization": f"Bearer {token}"})
                assert listed.status_code == 200, listed.text
        # Junk: refused 401 while the guessing budget lasts, then 429.
        junk: list[int] = []
        for _ in range(ADDRESS_TRIES_MAX + 1):
            junk.append((await _relay("not-a-pairing-token-42a", _HI)).status_code)
            if junk[-1] == 429:
                break
        assert junk[-1] == 429 and set(junk[:-1]) == {401} and len(junk) == ADDRESS_TRIES_MAX + 1, junk
        # Past it, the address is refused before the token is read.
        r = await _relay(token, _HI)
        assert r.status_code == 429, r.text
        assert len(gpu.calls) == over
    finally:
        await _close(ca, cb)


async def test_junk_tokens_sent_at_once_never_pass_the_guessing_budget(tmp_path, lan, monkeypatch):
    """Review round 3: requests sent AT ONCE each hold their guess before the
    token is read, so no more than 41-a's 60 a minute are ever checked
    against the pairings, however many arrive together. The token check is
    held open until every request is either in it or answered (the real
    check runs after), so the race is the widest it can be."""
    from iron_jarvis.agents.task_door import ADDRESS_TRIES_MAX, door_for
    from iron_jarvis.peers import door as D

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    door = door_for(b.state.platform)
    now = time.monotonic()
    door._clock = lambda: now
    real = D._verified
    total = ADDRESS_TRIES_MAX + 20
    seen = {"in": 0, "done": 0}
    release, settled = asyncio.Event(), asyncio.Event()

    def _tick() -> None:
        if seen["in"] + seen["done"] >= total:
            settled.set()

    async def held_check(platform, request):
        seen["in"] += 1
        _tick()
        await release.wait()
        return await real(platform, request)

    monkeypatch.setattr(D, "_verified", held_check)
    try:
        async def one(path: str) -> int:
            try:
                return (await _relay("not-a-pairing-token-42a", _HI) if path == "relay" else
                        await _list("not-a-pairing-token-42a")).status_code
            finally:
                seen["done"] += 1
                _tick()

        tasks = [asyncio.create_task(one("relay" if i % 2 else "list")) for i in range(total)]
        await asyncio.wait_for(settled.wait(), 60)
        release.set()
        codes = await asyncio.gather(*tasks)
        assert seen["in"] <= ADDRESS_TRIES_MAX, seen
        assert codes.count(401) == ADDRESS_TRIES_MAX and codes.count(429) == total - ADDRESS_TRIES_MAX, codes
        assert gpu.calls == []
        # A pairing's own token after it: refused before it is read.
        before = seen["in"]
        assert (await _relay(_token(a), _HI)).status_code == 429
        assert seen["in"] == before
    finally:
        await _close(ca, cb)


def _plain_words(payload: dict[str, Any], *, said: str) -> None:
    """A paired computer's refusal as the laptop's chat says it: the desk's
    own sentence first, "never moves", and no status code, no dict, no
    setting that would not change anything."""
    whole = json.dumps(payload, ensure_ascii=False)
    assert "{'detail'" not in whole and '{"detail"' not in payload.get("detail", ""), whole
    for key in ("detail", "title", "fix"):
        text = str(payload.get(key) or "")
        assert text, (key, whole)
        assert "HTTP" not in text and "allow that in Settings" not in text, (key, text)
    assert payload["detail"].startswith(said), payload["detail"]
    assert payload["title"] == said, payload["title"]
    assert "never moves this to another model" in payload["detail"]
    assert "never moves this to another model" in payload["fix"]


async def _off_unheard(cb, net) -> None:
    """The desk turns "Use my models" off while its tell to the laptop is lost
    (the laptop slept): the laptop still lists the desk's model."""
    net.down.add(A_HOST)
    await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
    await R.drain_tells()
    net.down.discard(A_HOST)


async def test_a_desks_refusal_is_its_own_sentence_in_both_chat_lanes_and_its_row_leaves(tmp_path, lan):
    """Review round 3: the desk's refusals are written for people; the
    laptop's chat says them as they are (never "answered HTTP 403: {'detail':
    ...}"), never offers a setting that would move the work (none does), and
    asks the desk again, so a model it took back leaves the menu."""
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        off = A.switch_off_words(A.USE_MODELS, "desk", "laptop")
        # A model the desk does not share: its sentence; what it shares stays.
        r = await ca.post("/chat", json={**_body(prov), "model": HIDDEN_MODEL})
        assert r.status_code == 502, r.text
        _plain_words(r.json(), said=MR.not_shared_words("desk", HIDDEN_MODEL))
        await MR.drain_syncs()
        assert [x["model"] for x in _peer_rows(a)] == [LOCAL_MODEL]
        # The stream lane: switched off at the desk, the laptop never heard.
        await _off_unheard(cb, net)
        assert _peer_rows(a), "the tell was lost: the row is still listed"
        s = await ca.post("/chat/stream", json=_body(prov))
        errors = [dd for ev, dd in _sse(s.text) if ev == "error"]
        assert errors, s.text
        _plain_words(errors[0], said=off)
        await MR.drain_syncs()
        assert _peer_rows(a) == [], "the desk was asked again: the stale row left the menu"
        # The POST lane, the same way.
        assert (await cb.patch("/peers/laptop/allows", json={"may_use_models": True})).status_code == 200
        await R.drain_tells()
        await MR.drain_syncs()
        assert _peer_rows(a)
        await _off_unheard(cb, net)
        r = await ca.post("/chat", json=_body(prov))
        assert r.status_code == 502, r.text
        _plain_words(r.json(), said=off)
        await MR.drain_syncs()
        assert _peer_rows(a) == []
        assert gpu.calls == [] and _events(a, "provider.failover") == []
    finally:
        await _close(ca, cb)


def test_a_refusal_in_fastapis_own_shape_reads_as_its_sentence():
    """A refusal that never passed through the two model routes (a desk
    middleware's ``{"detail": ...}``) is read as its words, never a dict."""
    from iron_jarvis.providers.adapters.openai import _error_detail

    said = "desk does not share that with this computer."
    assert _error_detail(SimpleNamespace(json=lambda: {"detail": said}, text="")) == said
    assert _error_detail(SimpleNamespace(json=lambda: {"error": {"message": said}}, text="")) == said
    # Any other shape is as it was.
    assert _error_detail(SimpleNamespace(json=lambda: {"detail": [{"loc": 1}]}, text="")) == "{'detail': [{'loc': 1}]}"


async def test_an_error_from_the_desks_model_server_is_never_the_headline_in_either_chat_lane(tmp_path, lan):
    """Review round 4: an error the desk passes on from its model server
    (Ollama's "model not found, try pulling it first", a proxy's
    "litellm.BadRequestError: ...") is the desk's plain sentence on the
    laptop's failure line, exactly as the laptop's own server would read
    ("<server> answered with an error"); the server's own words ride
    ``technical`` (the line's hover) and the detail only. Both chat lanes,
    a refusal at once and an error the server sends in the middle of an
    answer."""
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        headline = MR.server_error_words("desk", "Desk GPU")
        cases = (("error_with_key", "upstream refused key"), ("plain_error_with_key", "bad gateway for key"))
        payloads: list[tuple[str, dict[str, Any]]] = []
        directs: list[tuple[str, str]] = []
        breaker = a.state.platform.router.health
        for mode, server_text in cases:
            gpu.mode = mode
            breaker.record_success(prov)  # each case reaches the desk (no cooldown)
            r = await ca.post("/chat", json=_body(prov))
            assert r.status_code == 502, r.text
            payloads.append((server_text, r.json()))
            breaker.record_success(prov)
            s = await ca.post("/chat/stream", json=_body(prov))
            errors = [dd for ev, dd in _sse(s.text) if ev == "error"]
            assert errors, s.text
            payloads.append((server_text, errors[0]))
            direct = await _relay(_token(a), _HI)
            directs.append((server_text, direct.json()["error"]["message"]))
        for server_text, payload in payloads:
            title = str(payload.get("title") or "")
            assert title == headline, payload
            assert server_text not in title and MR.HIDDEN not in title, title
            assert "never moves this to another model" in payload["fix"], payload
            assert server_text not in payload["fix"] and "HTTP" not in payload["fix"], payload
            # The server's words are kept for whoever looks: on hover.
            assert server_text in payload["technical"] and MR.HIDDEN in payload["technical"], payload
            assert SENTINEL not in json.dumps(payload)
        # The relay itself, for any client: its sentence first, the server's
        # words after the lead.
        for server_text, message in directs:
            assert message.startswith(headline + MR.SAID_LEAD) and server_text in message, message
        # An error the server writes INTO its answer (the relay passes an
        # answer on as it comes): never the headline, even when the server's
        # words name the desk; as its first words, the relay's sentence.
        for mode, server_text in (("stream_error_with_key", "failed for"),
                                  ("stream_error_first_naming_desk", "desk ran out")):
            gpu.mode = mode
            breaker.record_success(prov)
            s = await ca.post("/chat/stream", json=_body(prov))
            errors = [dd for ev, dd in _sse(s.text) if ev == "error"]
            assert errors, s.text
            title = str(errors[0].get("title") or "")
            assert title and server_text not in title and MR.HIDDEN not in title, errors[0]
            assert server_text in errors[0]["technical"], errors[0]
            if mode == "stream_error_first_naming_desk":
                assert title == MR.server_error_words("desk"), errors[0]
                assert "never moves this to another model" in errors[0]["fix"], errors[0]
        assert _events(a, "provider.failover") == []
    finally:
        await _close(ca, cb)


def test_the_laptop_cuts_a_desks_error_where_its_servers_words_begin():
    """Review round 4, the two pieces on the laptop: the router's cut (the
    desk's sentence is the headline, the server's words apart) and the
    adapter's wording of an error the desk's server wrote into its answer."""
    from iron_jarvis.providers.router import _peer_said

    lead, head = MR.SAID_LEAD, MR.server_error_words("desk", "Desk GPU")
    pulled = "model not found, try pulling it first"
    assert _peer_said(head + lead + pulled, "desk") == (head, pulled)
    assert _peer_said("the server failed mid-answer: " + head + lead + pulled, "desk") == (head, pulled)
    # The desk's own sentence (its door, its relay) is the headline whole.
    off = MR.switched_off_words("desk")
    assert _peer_said(off, "desk") == (off, "")
    # Words that are not the desk's own are never the headline.
    assert _peer_said("Internal Server Error", "desk") == ("desk answered with an error.", "Internal Server Error")
    assert _peer_said("", "desk") == ("desk answered with an error.", "")
    sentence, server = _peer_said(head + lead + "y" * 1000, "desk")
    assert sentence == head and len(server) <= 241 and server.endswith("…")
    # The adapter: the relay's own error passes as it is; the server's own is
    # worded as the relay words one; an answer's line is never touched.
    own = MR._error_chunk(MR.cut_words("desk"), 502).decode().strip()
    assert MR._server_error_line(own, "desk") == own
    raw = 'data: {"error": {"message": "desk ran out of memory", "code": 507}}'
    err = json.loads(MR._server_error_line(raw, "desk")[len("data:"):])["error"]
    assert err == {"message": MR.server_error_words("desk") + lead + "desk ran out of memory", "code": 507,
                   MR.RELAY_KEY: True}
    answer = 'data: {"choices": [{"index": 0, "delta": {"content": "an error"}}]}'
    assert MR._server_error_line(answer, "desk") == answer


async def _list(token: str) -> httpx.Response:
    async with httpx.AsyncClient(base_url=f"http://{B_HOST}", timeout=60) as raw:
        return await raw.get(PEER_MODELS_PATH, headers={"Authorization": f"Bearer {token}"})


async def test_chat_makes_a_model_the_desk_shares_the_default_without_asking_the_desk(tmp_path, lan, monkeypatch):
    """Review round 2: "use qwen3-coder on desk by default" in chat. The
    desk's server lists what the desk said it shares (its last answer), never
    a request to a path the desk's door turns away."""
    from iron_jarvis.daemon.routes import connections as C
    from iron_jarvis.tools.base import ToolContext

    asked: list[str] = []

    async def no_fetch(d, url, *a, **kw):
        asked.append(str(url))
        raise AssertionError("a model list was fetched")

    monkeypatch.setattr(C, "fetch_endpoint_models", no_fetch)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    p = a.state.platform
    try:
        tool = p.registry.get("model_server_default")
        ctx = ToolContext(workspace=p.config.home, session_id="chat", agent_run_id="chat", config=p.config,
                          event_bus=p.event_bus, engine=p.engine, thread_id="chat_t1")
        net.calls.clear()
        listed = await tool.execute({"server": "desk"}, ctx)
        assert listed.ok and LOCAL_MODEL in listed.output and CLOUD_MODEL not in listed.output, listed
        res = await tool.execute({"server": "desk", "model": LOCAL_MODEL}, ctx)
        assert res.ok, res.error
        assert (p.config.default_provider, p.config.default_model) == (_peer_provider(a), LOCAL_MODEL)
        assert res.output == f"{LOCAL_MODEL} on desk is now the default model."
        missing = await tool.execute({"server": "desk", "model": CLOUD_MODEL}, ctx)
        assert not missing.ok and "is not in desk's list" in missing.error
        assert asked == [] and not [c for c in net.calls if c["url"].startswith(f"http://{B_HOST}")]
        # A pairing that shares nothing now says so in words.
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        gone = await tool.execute({"server": "desk", "model": LOCAL_MODEL}, ctx)
        assert not gone.ok, gone
    finally:
        await _close(ca, cb)


# --------------------------------------------------------------------------- #
# Review round 5 — nothing picks a desk model by itself; a model the desk
# stopped sharing is refused by the desk's name, never its id
# --------------------------------------------------------------------------- #


def _shared_offline(app) -> str:
    """The desk's server, shared with ``app`` and answering, without a network
    (the unit harness of the failover test above). Returns its provider."""
    fleet, pm = app.state.d.fleet, app.state.platform.providers
    peer = SimpleNamespace(id="peer_abc", name="desk", address="http://10.0.0.2:8787", out_secret="peer.x.out")
    nodes, models = MR.nodes_for(peer, MR._servers_of({"servers": [
        {"id": "gpu", "label": "Desk GPU", "models": [{"model": LOCAL_MODEL}]}]}))
    fleet.set_peer_nodes(peer.id, nodes, models, answered=True)
    fleet.register_providers(pm)
    invalidate_model_catalog()
    return f"fleet-{nodes[0].id}"


async def test_a_removed_default_is_handed_on_to_your_own_models_never_to_a_paired_computers(tmp_path, lan, monkeypatch):
    """Finding 1: the laptop's default is on its OWN model server, and the
    desk shares a model with it. Removing that server hands the default on
    (v1.449.0), and never to the desk's model: nobody named the desk for
    this. With nothing else of the laptop's own connected, the demo model
    and its warning, as before."""
    from iron_jarvis.daemon import default_replacement as DR

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        d, pm = a.state.d, a.state.platform.providers
        prov = _peer_provider(a)
        d.fleet.add(FleetNode(id="box", label="Laptop box", base_url="http://10.0.0.5:8000",
                              default_model="small-coder", routable=True))
        d.fleet.register_providers(pm)
        cfg = a.state.platform.config
        cfg.default_provider, cfg.default_model = "fleet-box", "small-coder"
        monkeypatch.setattr(pm, "available", lambda name: name in {prov, "fleet-box"})
        assert prov not in DR._candidates(d, {"fleet-box"})
        preview = DR.preview(d, {"fleet-box"})
        assert preview["replacement"]["provider"] == "mock", preview
        r = await ca.delete("/fleet/nodes/box")
        assert r.status_code == 200, r.text
        moved = r.json()["default_replaced"]
        assert moved["to"] == "mock" and moved["demo"] is True, moved
        assert "desk" not in moved["words"] and "fleet-peer" not in json.dumps(moved), moved
        assert cfg.default_provider == "mock" and not is_peer_provider(cfg.default_provider)
        assert gpu.calls == []
    finally:
        await _close(ca, cb)


def test_nothing_picks_a_model_a_paired_computer_shares_by_itself(tmp_path):
    """The class of finding 1: every list Iron Jarvis picks from with no
    person naming a model leaves the desk's model out, even when the desk's
    model is the default; the picks a person made by name keep it."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.daemon import default_replacement as DR
    from iron_jarvis.documents.recording_jobs import notes_choice
    from iron_jarvis.harness import attempts as AT
    from iron_jarvis.providers import routing as RT

    app = create_app(str(tmp_path / "laptop"))
    d, p = app.state.d, app.state.platform
    pm, router, cfg = p.providers, p.router, p.config
    prov = _shared_offline(app)
    cfg.default_provider, cfg.default_model = prov, LOCAL_MODEL
    assert pm.available(prov)
    # The router's own list, its stand-ins, the one-shot utilities' list.
    assert prov not in router._candidate_order() and prov not in pm.runtime_provider_names()
    assert router._first_available_real() != prov
    assert prov not in DR._candidates(d, {"fleet-box"})
    assert all(c.get("provider") != prov for c in RT.connected_real_models(pm, cfg))
    # A background job's local-first pick: the chat's OWN model only.
    on_default = notes_choice(router, cfg, local_only=True, chat=None)
    assert on_default is not None and on_default["provider"] == prov, "the default the chat is on"
    other = notes_choice(router, cfg, local_only=True, chat=("claude-cli", None))
    assert other is None or other["provider"] != prov, other
    # The starter team, "try it on two models" and "the local model".
    rows = [dict(r) for r in selectable_models(d)]
    assert any(r.get("provider") == prov for r in rows), "the desk's model is in the menu"
    preview = MT.starter_preview(p, rows)
    assert all(not str(r.get("key", "")).startswith(prov) for r in preview.get("rows", [])), preview
    menu = AT.Menu(rows=rows, members=[], session_provider="", session_model="")
    assert all(t.provider != prov for t in AT._auto_pick(p, menu, 3, False))
    local = AT._resolve_one(p, menu, "the local model")
    assert not isinstance(local, AT.Target) or local.provider != prov, local
    # A pick by name still reaches it: the session's own model.
    own = AT.Menu(rows=rows, members=[], session_provider=prov, session_model=LOCAL_MODEL)
    assert [t.provider for t in AT._auto_pick(p, own, 2, False)][:1] == [prov]


def test_every_list_of_providers_is_a_named_pick_or_asks_the_rule():
    """THE guard (review round 5): every function that reads a list of the
    providers (the manager's registered names, the model menu, the fleet's
    servers, the router's or Auto's pools) is listed here as one that ASKS
    ``fleet.registry.may_pick_by_itself`` (its body calls it), one that reads
    a list which already asks it, one that only resolves or checks a name a
    person gave (or offers a model on a card that names it), or one that only
    shows. A new reader fails until it is one of these: a list Iron Jarvis
    picks from by itself must ask the rule."""
    import ast
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"
    reads = re.compile(
        r"_factories\b|\b_candidate_order\(|\bruntime_provider_names\(|\bselectable_models\(|\bmenu_rows\("
        r"|\b(?:providers|pm|manager)\.health\(\)|\b(?:fleet|registry)\.nodes\(\)|\.peer_nodes\(\)"
        r"|\b_fleet_names\(|\blocal_ladder\(|\blocal_models\(|\bconnected_real_models\("
        # Review round 6 (note 3): the fleet's routable servers include a
        # paired computer's.
        r"|\broutable_nodes\("
    )
    # The owners of these lists (they build them; they pick nothing).
    owners = {"providers/manager.py", "fleet/registry.py", "fleet/sampler.py", "integrations/registry.py"}
    asks = {  # the function's own body calls may_pick_by_itself
        ("daemon/app.py", "create_app._failover_candidates"),
        ("daemon/default_replacement.py", "_candidates"),
        ("documents/recording_jobs.py", "notes_choice"),
        ("providers/router.py", "ModelRouter._candidate_order"),
        ("providers/router.py", "ModelRouter._first_capable"),
        ("providers/router.py", "ModelRouter.complete"),
        ("providers/router.py", "ModelRouter.stream"),
        ("providers/routing.py", "connected_real_models"),
        # They read the menu their caller passes in.
        ("agents/model_team.py", "starter_preview"),
        ("harness/attempts.py", "_auto_pick"),
        ("harness/attempts.py", "_resolve_one"),
        # Next leaps 46-c: tonight's plan puts a task marked "any model" on
        # one of the user's own local models (never a paired computer's).
        ("harness/night_forecast.py", "_local_places"),
    }
    through = {  # reads only a list that already asks the rule
        ("providers/router.py", "ModelRouter._fleet_names"),  # runtime_provider_names
        ("providers/router.py", "ModelRouter._snapshot"),  # availability, plus the request's own default
        ("providers/router.py", "ModelRouter._first_available_real"),
        ("providers/local.py", "local_models"), ("providers/local.py", "local_ladder"),
        ("providers/opencode.py", "local_models"), ("providers/opencode.py", "allowed_models"),
        ("platform.py", "build_platform._local_oracle"), ("platform.py", "build_platform._auto_route"),
        ("daemon/routes/chat.py", "_local_one_shot_pick"), ("skills/own_model.py", "pick"),
        ("settings/records_models.py", "_own_models"),
        ("daemon/routes/routing.py", "register._view"), ("daemon/routes/routing.py", "register.enable_routing"),
        ("daemon/routes/routing.py", "register.disable_routing"),
        ("daemon/routes/routing.py", "register.get_routing_quality"),
        ("daemon/routes/team.py", "register._preview"),  # starter_preview asks
        ("fleet/library.py", "targets"),  # skips a paired computer's server itself
    }
    named = {  # a name a person gave, checked or resolved; or a card that names it
        ("daemon/app.py", "create_app._maybe_autopromote_default"),  # the account just connected
        ("daemon/routes/night.py", "_menu_pairs"), ("settings/records_build.py", "_menu"),
        ("daemon/routes/team.py", "member_for_model"), ("daemon/routes/settings.py", "_use_model_refusal"),
        ("daemon/routes/projects.py", "_validate_project_model"),
        ("settings/records_projects.py", "_check_provider"), ("settings/writer.py", "ConfigWriter._provider_problem"),
        ("harness_bench/preflight.py", "_known_provider"), ("settings/records_connections.py", "_top_nodes"),
        ("documents/stack.py", "vision_choice"),  # "Read N more pages with desk?" on a card
        ("onboarding/readiness.py", "model_choice"),  # a fixed list the user presses
        # Round 6 (routable_nodes): the node a code-route setting a person set names.
        ("daemon/routes/fleet.py", "register._node_for_provider"),
    }
    shows = {  # status, labels, ids, the menu itself; never a pick
        ("browser/panel.py", "PanelTurns._catalog"), ("daemon/app.py", "create_app.lifespan._arm_fleet"),
        ("daemon/app.py", "create_app._visible_providers"), ("daemon/chat_turn.py", "_ladder_window_source"),
        ("daemon/routes/build_attempts.py", "menu_rows"), ("daemon/routes/connections.py", "selectable_models"),
        ("daemon/routes/connections.py", "register.list_models"), ("daemon/routes/fleet.py", "_derive_id"),
        ("daemon/routes/fleet.py", "register.fleet_verify_all"), ("daemon/routes/fleet.py", "register.fleet_usage"),
        ("daemon/routes/settings.py", "diagnostics_snapshot"), ("daemon/routes/workflows.py", "register._requirement_context"),
        ("guide/corpus.py", "live_sections"), ("guide/tools.py", "AppStatusTool.execute"),
        ("hosted/service.py", "HostedService.commands_for"), ("hosted/typed.py", "menu_rows"),
        ("onboarding/checklist.py", "_provider_connected"), ("onboarding/doctor.py", "_runtime_checks"),
        ("onboarding/doctor.py", "check_model_targets"), ("peers/model_relay.py", "offered"),
        ("peers/model_relay.py", "_lists"), ("peers/model_relay.py", "sync"),
        ("settings/records_connections.py", "_fresh_node_id"),
        ("tools/selfcare.py", "AppHealthTool._collect"), ("tools/selfcare.py", "ProviderRescanTool._availability"),
        # Round 6 (routable_nodes): the access page's list of model servers,
        # the builder of the model menu itself, and the custom card's
        # "Connected" (one of YOUR keyless servers answers: `source == "user"`).
        ("daemon/routes/access_summary.py", "_model_servers"),
        ("daemon/routes/connections.py", "build_selectable_models"),
        ("platform.py", "build_platform._endpoint_answers"),
        # Next leaps 43-c: the model library's server menu lists a paired
        # computer's servers (named, "not known" unless it lets this one
        # manage them); a person picks one, the library never picks.
        ("fleet/library.py", "_paired_targets"),
        # 43-c review: asks each saved server of the user's own what kind it
        # is, once after start (a paired computer's never); picks no model.
        ("fleet/probes.py", "recheck_candidates"),
        # v1.798.0: Pi Config UI lists the user's own configured local model
        # servers for inspection and explicit sync (already skips peer nodes
        # and non-private hosts); never picks a model automatically.
        ("hosted/pi_config.py", "_iter_local_candidates"),
        # v1.807.0: local server auto-detection and one-press connect inspect
        # existing local fleet nodes (source == "user") to avoid duplicates and
        # pick a free local node id; never picks a model automatically.
        ("daemon/routes/connections.py", "register.local_server_connect"),
        ("providers/local_servers_seen.py", "fleet_node_for"),
    }
    classified = asks | through | named | shows
    found: dict[tuple[str, str], str] = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in owners:
            continue
        # Line endings normalised at the reader (CI checks out with CRLF).
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        if not reads.search(text) and rel not in {k[0] for k in asks}:
            continue
        lines = text.split("\n")

        def walk(node: Any, prefix: str) -> None:
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, ast.ClassDef):
                    walk(ch, f"{prefix}.{ch.name}" if prefix else ch.name)
                elif isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    q = f"{prefix}.{ch.name}" if prefix else ch.name
                    inner: set[int] = set()
                    for c in ast.walk(ch):
                        if c is not ch and isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            inner.update(range(c.lineno, c.end_lineno + 1))
                    own = "\n".join(lines[i - 1] for i in range(ch.lineno, ch.end_lineno + 1) if i not in inner)
                    found[(rel, q)] = own
                    walk(ch, q)

        walk(ast.parse(text), "")
    readers = {k for k, body in found.items() if reads.search(body)}
    new = sorted(readers - classified)
    assert not new, (
        "These functions read a list of providers and are not classified in this test: "
        f"{new}. A list Iron Jarvis picks a model from with no person naming one must call "
        "fleet.registry.may_pick_by_itself (then add it to `asks`); otherwise add it to "
        "`through`, `named` or `shows` with why."
    )
    for key in sorted(asks):
        assert key in found, f"{key} is gone: update this test"
        assert "may_pick_by_itself(" in found[key], f"{key} no longer asks fleet.registry.may_pick_by_itself"


_GONE_WORDS = "desk no longer shares its models with this computer."


def _no_id_anywhere(where: str, text: str) -> None:
    assert "fleet-peer" not in text.lower(), (where, text)
    assert "bring it back up" not in text.lower(), (where, text)
    assert "isn't connected" not in text, (where, text)
    assert "peer-" not in text, (where, text)
    # Review round 6: never the Local only refusal or its way out, which
    # cannot work for a computer that stopped sharing.
    assert "this one message" not in text, (where, text)
    assert "local only, so nothing" not in text.lower(), (where, text)
    assert "not on this pc or your network" not in text.lower(), (where, text)


@pytest.mark.parametrize("local_only", [False, True], ids=["anywhere", "local-only"])
@pytest.mark.parametrize("how", ["switch", "remove", "restart"])
async def test_a_model_the_desk_stopped_sharing_is_refused_by_its_name_in_both_chat_lanes(tmp_path, lan, how, local_only):
    """Finding 2: a chat, or the default, still names the desk's model after
    the desk stopped sharing it (its switch turned off and heard, the pairing
    removed, the laptop restarted since). Every reply says what really
    happened, naming the desk, with the one way on; never the id, never
    "Bring it back up" (nothing the laptop can bring up).

    Review round 6: the same with Local only ON (the Done-when's own case,
    remembered for new chats), for a pick by name and for the default.
    Nothing can be sent to a model no longer shared, so it is not a Local
    only question: never code ``local_only``, never "allow desk for this one
    message", still refused, nothing sent, nothing moved."""
    from iron_jarvis.daemon.routes.settings import config_writer

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        config_writer(a.state.d).apply({"default_provider": prov, "default_model": LOCAL_MODEL}, actor="test")
        lo = {"local_only": True} if local_only else {}
        default = {"messages": [{"role": "user", "content": "hi"}], **lo}
        ok = await ca.post("/chat", json=default)
        assert ok.status_code == 200 and ok.json()["route"].get("local_only", False) is local_only, ok.text
        app = a
        if how == "remove":
            assert (await cb.delete("/peers/laptop")).status_code == 200
            await R.drain_tells()
            await MR.drain_syncs()
        else:
            assert (await cb.patch("/peers/laptop/allows", json={"may_use_models": False})).status_code == 200
            await R.drain_tells()
            await MR.drain_syncs()
        if how == "restart":
            app = create_app(str(tmp_path / "laptop"))
            net.apps[A_HOST] = _LiveASGI(app, (B_IP, 50000))
            await MR.start(app.state.d)
            assert app.state.platform.config.default_provider == prov, "the default was kept"
        assert app.state.d.fleet.peer_nodes() == [] and not app.state.platform.providers.is_registered(prov)
        history = len(list(app.state.platform.event_bus.history))
        fix = "Pick another model for this chat, and retry."
        for body in (default, _body(prov, local_only=local_only)):
            r = await ca.post("/chat", json=body)
            assert r.status_code == 502, r.text
            payload = r.json()
            assert payload.get("code") != "local_only", payload
            assert payload["title"] == _GONE_WORDS and payload["fix"] == fix, payload
            assert payload["detail"].startswith(_GONE_WORDS), payload
            _no_id_anywhere("POST", json.dumps({k: payload.get(k) for k in ("title", "fix", "detail", "technical")}))
            s = await ca.post("/chat/stream", json=body)
            errors = [dd for ev, dd in _sse(s.text) if ev == "error"]
            assert errors, s.text
            assert errors[0].get("code") != "local_only", errors[0]
            assert errors[0]["title"] == _GONE_WORDS and errors[0]["fix"] == fix, errors[0]
            for ev, dd in _sse(s.text):
                shown = {k: v for k, v in dd.items() if k in ("title", "fix", "detail", "technical", "message", "text")}
                _no_id_anywhere(f"stream {ev}", json.dumps(shown, ensure_ascii=False))
        # The banner and the phone read the computer's name too.
        from iron_jarvis.providers import failure_words as FW

        downgraded = 0
        for e in list(app.state.platform.event_bus.history)[history:]:
            if e.type in ("provider.downgraded", "provider.failed"):
                shown = {k: e.payload.get(k) for k in ("title", "fix", "label", "reason")}
                _no_id_anywhere(e.type, json.dumps(shown, ensure_ascii=False))
            if e.type == "provider.downgraded":
                # Review round 10: the reason a run's step and the banner show
                # is what really happened (router._publish_not_connected),
                # never "not connected".
                downgraded += 1
                assert e.payload["reason"] == FW.PEER_GONE_REASON, e.payload
        assert downgraded, "no provider.downgraded event was published"
        assert gpu.calls[1:] == [] and _events(app, "provider.failover") == []
    finally:
        await _close(ca, cb)


async def test_a_run_and_a_coding_session_on_a_model_the_desk_stopped_sharing_are_refused_by_its_name(tmp_path, lan):
    """The neighbours of finding 2: an agent run, a scheduled task (a run)
    and a coding session name the model too; each is refused in the same
    words, worded for where it is read, never an id."""
    from iron_jarvis.providers import failure_words as FW

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        router, pm = a.state.platform.router, a.state.platform.providers
        with FW.run_surface():
            err = router._unavailable_error(prov, False, kind=router._unavailable_kind(prov))
            run = FW.friendly_error(err, provider=prov, manager=pm)
            reason = FW.plain_reason(err, manager=pm)
        assert run["title"] == _GONE_WORDS and run["fix"] == "Choose another model in Settings, and run it again."
        assert str(err).startswith(_GONE_WORDS) and "run it again" in str(err)
        session = FW.friendly_error(err, provider=prov, manager=pm, surface=FW.SURFACE_BUILD)
        assert session["fix"] == "Pick another model for this session, and retry.", session
        for where, text in (("run", json.dumps(run)), ("reason", reason), ("session", json.dumps(session))):
            _no_id_anywhere(where, text)
        # A computer whose name was never known here is still no id.
        unknown = "fleet-peer-0123456789"
        assert FW.peer_gone_words(egress.friendly_name(unknown, pm)) == (
            "A paired computer no longer shares its models with this computer.")
        assert router._endpoint_label(prov) == "desk"
    finally:
        await _close(ca, cb)


async def test_with_local_only_on_every_other_place_that_names_the_desks_model_says_it_stopped_sharing(
        tmp_path, lan, monkeypatch):
    """Review round 6, the neighbours (c): with Local only ON, an agent run, a
    scheduled task (the same door), a coding session's reply, a helper on
    the model team, "try it on two models", coding work set to the desk, a
    task from the phone, a night task (started, or queued from a Local only
    chat) and an accepted schedule offer each say what really happened, by
    the computer's name: never "not on this PC or your network", never "for
    this one message", never an id. A chat's one-shot and a document batch
    are let through their Local only check here (never the Local only 409);
    the one-shot's own 400 words are asserted in
    ``test_every_other_reading_of_a_model_the_desk_stopped_sharing_says_what_really_happened``.
    Each stays a refusal; nothing reaches the desk's model server."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.daemon.routes import chat as CR
    from iron_jarvis.daemon.routes import documents as DR
    from iron_jarvis.daemon.routes.settings import config_writer
    from iron_jarvis.harness import attempts as AT
    from iron_jarvis.harness import phone_code as PC
    from iron_jarvis.providers import failure_words as FW
    from iron_jarvis.providers.adapters.base import LLMMessage
    from iron_jarvis.providers.hold import reset_hold, set_hold
    from iron_jarvis.providers.router import code_route_refusal_words

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        platform = a.state.platform
        config_writer(a.state.d).apply({"default_provider": prov, "default_model": LOCAL_MODEL}, actor="test")
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        assert not platform.providers.is_registered(prov) and egress.peer_gone(prov, platform.providers)
        # An agent run, as the page starts one: created (never the Local only
        # 409), then its first call refused by name.
        orch = platform.orchestrator
        started: list[asyncio.Task] = []
        real_spawn = orch.spawn_managed

        def _spawn(sid, coro):
            task = real_spawn(sid, coro)
            started.append(task)
            return task

        monkeypatch.setattr(orch, "spawn_managed", _spawn)
        r = await ca.post("/sessions", json={"task": "Say hi", "provider": prov, "model": LOCAL_MODEL,
                                             "local_only": True, "wait": False})
        assert r.status_code == 200, r.text
        await asyncio.gather(*[t for t in started if t is not None], return_exceptions=True)
        row = orch.get_session(r.json()["id"])
        assert row.status.value == "failed" and r.json()["options"].get("local_only") is True, row
        said_run = f"The run failed: {_GONE_WORDS} Choose another model in Settings, and run it again."
        assert row.summary == said_run, row.summary  # one full stop, never "computer.."
        _no_id_anywhere("run", row.summary or "")
        # A scheduled task fires through the same door, Local only in its options.
        from iron_jarvis.providers.adapters.base import ProviderError

        fired = await orch.create_session("Say hi", provider=prov, model=LOCAL_MODEL, origin="schedule:nightly",
                                          options={"local_only": True})
        with contextlib.suppress(ProviderError):
            await orch.run_session(fired.id)
        fired = orch.get_session(fired.id)
        assert fired.summary == said_run, fired.summary
        _no_id_anywhere("schedule", fired.summary or "")
        # A coding session's reply: the session's model held, Local only on.
        token = set_hold(prov, LOCAL_MODEL)
        try:
            with egress.local_only_scope(True):
                frames = platform.router.stream(system="", messages=[LLMMessage(role="user", content="hi")], tools=[])
                with pytest.raises(Exception) as got:
                    async for _ in frames:
                        pass
        finally:
            reset_hold(token)
        assert not isinstance(got.value, egress.LocalOnlyRefused), got.value
        session = FW.friendly_error(got.value, provider=prov, manager=platform.providers, surface=FW.SURFACE_BUILD)
        assert session["title"] == _GONE_WORDS and session["fix"] == "Pick another model for this session, and retry."
        # A helper on the model team whose own model is the desk's.
        helper = SimpleNamespace(name="Coder", provider=prov, model=LOCAL_MODEL)
        said = MT.local_only_refusal(platform, helper, "Coder")
        assert said == ("'Coder' runs on qwen3-coder on desk, and desk no longer shares its models with this "
                        "computer. Hand it to another team member, or do it yourself."), said
        # "Try it on two models": the gone desk is checked before every other rule.
        target = AT.Target(label=LOCAL_MODEL, provider=prov, model=LOCAL_MODEL)
        for lo in (True, False):
            with pytest.raises(AT.AttemptsRefused) as refused:
                AT.check_target(platform, target, local_only=lo, session_pair=("claude-cli", ""),
                                caller_pin=None, scope="t")
            assert str(refused.value) == f"{_GONE_WORDS} Name another model; nothing started."
        menu = AT.Menu(rows=[dict(x) for x in selectable_models(a.state.d)], members=[], session_provider="",
                       session_model="")
        with pytest.raises(AT.AttemptsRefused) as picked:
            AT.resolve(platform, AT.Request(picks=[(prov, LOCAL_MODEL)]), menu, local_only=True)
        assert str(picked.value) == f"{_GONE_WORDS} Pick again; nothing started."
        # Coding work set to the desk (Note 2): what happened, never "bring it back up".
        words = code_route_refusal_words("desk", LOCAL_MODEL, gone=True)
        assert words.startswith("Coding work is set to go to desk (qwen3-coder), and desk no longer shares its "
                                "models with this computer, so this run was not answered."), words
        _no_id_anywhere("code route", words)
        assert "bring that model server back up" not in words.lower()
        # ... and a coding run that names no model goes there, through the
        # run door (Local only) and the router's own refusal.
        from iron_jarvis.core.models import AgentType

        monkeypatch.setattr(platform.config, "fleet_code_route_enabled", True)
        monkeypatch.setattr(platform.config, "fleet_code_target", f"{prov}:{LOCAL_MODEL}")
        coding = await orch.create_session("Fix the tests", AgentType.BUILDER, options={"local_only": True})
        assert coding.provider == prov, coding.provider
        with contextlib.suppress(ProviderError):
            await orch.run_session(coding.id)
        coded = str(orch.get_session(coding.id).summary or "")
        assert ("Coding work is set to go to desk (qwen3-coder), and desk no longer shares its models with this "
                "computer, so this run was not answered.") in coded, coded
        _no_id_anywhere("code route run", coded)
        assert "back up" not in coded
        monkeypatch.setattr(platform.config, "fleet_code_route_enabled", False)
        # A task from the phone (or a night task) on the default; its folder
        # is taken as usable here.
        from iron_jarvis.daemon.routes import night as NR

        async def _folder_ok(folder):
            return None

        monkeypatch.setattr(NR, "_check_folder", _folder_ok)
        for lo in (True, False):
            phone = await PC.problem(platform, str(tmp_path), "fix the tests", local_only=lo)
            assert phone == f"{_GONE_WORDS} Pick another default model in Settings.", phone
        # A night task naming the desk's model, as it starts: never "billed per
        # use" (the gone model is not on this network), never its id.
        assert NR.pay_problem(platform, prov, LOCAL_MODEL) == (
            f"{_GONE_WORDS} Pick another model for this night task.")
        # ... and one queued from a Local only chat (its own model, the
        # default, or a model it is tried on): never "is not one", never the id.
        from iron_jarvis.settings import records_build as RB

        with egress.local_only_scope(True):
            for args in ({"provider": prov, "model": LOCAL_MODEL}, {},
                         {"try_on": [{"provider": prov, "model": LOCAL_MODEL}]}):
                night = RB._local_only_night_problem(platform, args)
                assert night == f"{_GONE_WORDS} Pick another model for this night task.", (args, night)
        # A schedule offer from Local only work, accepted: refused by name,
        # never "could never run".
        from iron_jarvis.scheduling import offers as OF

        with pytest.raises(OF.OfferRefused) as offered:
            OF.check(platform, None, "say-hi", {"local_only": True, "provider": prov, "model": LOCAL_MODEL})
        assert offered.value.words == f"{_GONE_WORDS} Nothing was made." and offered.value.status == 409
        # A chat's one-shot (share, remember) with nothing else on this
        # network, and a document batch on the default: let through their
        # Local only check, never the Local only 409.
        assert CR._local_pick_or_refuse(platform, prov, LOCAL_MODEL, "{}") == (prov, LOCAL_MODEL)
        with egress.local_only_scope(True):
            DR._batch_egress_check(platform)
        assert gpu.calls == []
    finally:
        await _close(ca, cb)


def test_a_desk_still_sharing_is_judged_by_its_address_and_only_a_gone_one_is_let_through():
    """Review round 6 (b): the gone check is ONLY for a paired computer's
    model this computer no longer has. A desk still sharing, at a public
    address, is refused BY NAME as leaving the network under Local only, also
    when it does not answer, at the router's gate and at the door every run
    passes; a model server of your own is never "gone"."""
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.providers.adapters.base import LLMAdapter
    from iron_jarvis.providers.router import ModelRouter

    desk = "fleet-peer-0123456789"

    class _A(LLMAdapter):
        def __init__(self, provider, endpoint=""):
            self.provider, self.model, self._endpoint = provider, "m", endpoint

        def capabilities(self):
            return {"tool_use": True, "vision": False}

        async def complete(self, **kw):  # pragma: no cover - never reached
            raise AssertionError("nothing is sent")

    class _Mgr:
        def __init__(self, adapters):
            self.adapters = adapters

        def available(self, p):
            return False  # registered or not, the desk does not answer

        def is_registered(self, p):
            return p in self.adapters

        def get(self, p, model=None):
            return self.adapters[p]

        def peer_name(self, p):
            return "desk"

    mock = _A("mock")
    public = _Mgr({"mock": mock, desk: _A(desk, "http://203.0.113.7:8787/peer/v1/models/gpu")})
    gone = _Mgr({"mock": mock})
    assert egress.peer_gone(desk, gone) is True and egress.peer_gone(desk, public) is False
    assert egress.peer_gone("fleet-gpu", gone) is False and egress.peer_gone("claude-cli", gone) is False
    assert egress.peer_gone(desk, None) is False, "unsure is judged as before"
    with egress.local_only_scope(True):
        with pytest.raises(egress.LocalOnlyRefused) as refused:
            ModelRouter(public, "mock", EventBus())._local_only_gate(mock, desk, True)
        assert str(refused.value) == (
            "This chat is local only, so nothing was sent to desk. Pick a local model, or allow desk for this "
            "one message.")
        assert ModelRouter(gone, "mock", EventBus())._local_only_gate(mock, desk, True) is False
        # A server of your own that is not connected keeps the Local only words.
        with pytest.raises(egress.LocalOnlyRefused):
            ModelRouter(gone, "mock", EventBus())._local_only_gate(mock, "fleet-gpu", True)


@pytest.mark.parametrize("lane", ["complete", "stream"])
async def test_a_default_on_the_desks_model_never_stands_in_for_another_pick(lane):
    """The router's fallback (A) hands a failed pick to the DEFAULT. A
    default set to the desk's model is the person's pick for a chat on the
    default, never a stand-in for a chat that picked another model: both
    lanes. (A chat on the default is still answered there.)"""
    from iron_jarvis.core.events import EventBus
    from iron_jarvis.providers.adapters.base import LLMAdapter, LLMMessage, LLMResponse, ProviderError
    from iron_jarvis.providers.router import ModelRouter

    desk = "fleet-peer-0123456789"

    class _A(LLMAdapter):
        def __init__(self, provider, *, fail=None, endpoint=""):
            self.provider, self.model, self.fail, self.calls, self._endpoint = provider, "m", fail, 0, endpoint

        def capabilities(self):
            return {"tool_use": True, "vision": True}

        async def complete(self, *, system, messages, tools, **kw):
            self.calls += 1
            if self.fail is not None:
                raise self.fail
            return LLMResponse(text=f"from {self.provider}", tool_calls=[], usage={})

    class _Mgr:
        def __init__(self, adapters):
            self.adapters = adapters

        def available(self, p):
            return p in self.adapters

        def get(self, p, model=None):
            return self.adapters[p]

        def inherited_from(self, p):
            return None

        def has_available_api_provider(self):
            return True

        def has_available_real_endpoint(self):
            return False

        def runtime_provider_names(self):
            return []

    async def run(router, **kw):
        msgs = [LLMMessage(role="user", content="hi")]
        if lane == "complete":
            return (await router.complete(system="", messages=msgs, tools=[], **kw)).provider
        final = None
        async for frame in router.stream(system="", messages=msgs, tools=[], **kw):
            if frame.get("type") == "final":
                final = frame
        return (final or {}).get("provider")

    for fail in (ProviderError("claude-cli: overloaded", status_code=529),
                 ProviderError("claude-cli: bad request", status_code=400)):
        busy = _A("claude-cli", fail=fail)
        peer = _A(desk, endpoint=f"http://{B_HOST}/peer/v1/models/gpu/v1/chat/completions")
        router = ModelRouter(_Mgr({"claude-cli": busy, desk: peer}), desk, EventBus())
        with pytest.raises(Exception):
            await run(router, provider="claude-cli")
        assert busy.calls >= 1 and peer.calls == 0, "the desk stood in for another pick"
        assert await run(router) == desk and peer.calls == 1, "a chat on the default is answered there"


# --------------------------------------------------------------------------- #
# Review round 7: THE KIND. A model the desk stopped sharing reads "pay per
# use" and "cloud" to the shared cost and place readers. Each place the guard
# at the end of this file lists as asking calls the one rule
# (``egress.peer_gone_name`` / ``peer_gone``); the guard checks only that
# call, and a behaviour test below sees what each place then says.
# --------------------------------------------------------------------------- #

_OLD_WORDS = ("bills per use", "pay per use", "pay-per-use", "works in the cloud", "is not one",
              "not on this pc or your network", "runs off this network", "could never run",
              "set it up from a chat that is not local only", "can't be used right now")


def _never_old_words(where: str, text: str) -> None:
    _no_id_anywhere(where, text)
    for old in _OLD_WORDS:
        assert old not in str(text).lower(), (where, old, text)


async def test_setting_up_work_or_judging_its_cost_on_a_model_the_desk_stopped_sharing_says_so(tmp_path, lan):
    """Review round 7, the four places: a goal set up from a Local only chat,
    a schedule set up from Local only work (the schedule tool's check and the
    POST/PATCH check), the night review's budget and the council's reviewer
    (its seat and the re-check), with Local only on and off where both exist.
    While the desk shares, none of them refuses; once it stops, each says what
    really happened, by the computer's name, with a way on that works: never
    "bills per use", "works in the cloud", "is not one" or "set it up from a
    chat that is not Local only". Each stays a refusal: nothing is made,
    nothing reaches the desk's model server."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.daemon.routes.settings import config_writer
    from iron_jarvis.goals import tools as GT
    from iron_jarvis.harness import council as CO
    from iron_jarvis.improve import budget as IB
    from iron_jarvis.scheduling import checks as SC

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        platform = a.state.platform
        config_writer(a.state.d).apply({"default_provider": prov, "default_model": LOCAL_MODEL}, actor="test")
        coder = SimpleNamespace(name="Coder", provider=prov, model=LOCAL_MODEL, account="")
        # A member whose OWN model is the desk's (a goal may name it).
        platform.agents_registry.register("Coder", "Writes code.", [], provider=prov, model=LOCAL_MODEL,
                                          roles=["code"])
        task = {"task": "Say hi", "local_only": True}
        add = {"name": "say-hi", "cron": "0 9 * * *", "kind": "task", "payload": task}
        # While the desk shares: no refusal anywhere (the gone check is ONLY
        # for a model that went).
        assert GT.local_only_refusal(platform, "") == ""
        assert GT.local_only_refusal(platform, "Coder") == ""
        assert SC.local_only_problem(platform, "task", dict(task)) == ""
        made = await ca.post("/schedules", json=add)
        assert made.status_code == 200, made.text
        seats = {}
        for lo in (False, True):
            seat, why = CO._reviewer_candidate(platform, coder, label="Coder", provider=prov, model=LOCAL_MODEL,
                                               member="Coder", local_only=lo, caller_pin=None)
            assert seat is not None and why == "", why
            seats[lo] = seat
        assert MT.cost_type(platform, prov, LOCAL_MODEL) == MT.COST_FREE
        assert IB.may_spend(platform, provider=prov, model=LOCAL_MODEL, local_only=True) in ("", IB.WHY_CAP.format(
            cap=IB.cap_of(platform.config)))
        # The desk stops sharing.
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        assert egress.peer_gone_name(prov, platform.providers) == "desk"
        assert MT.cost_type(platform, prov, LOCAL_MODEL) == MT.COST_PAY, "the shared reader is unchanged"
        # (1) A goal set up from a Local only chat (goal_start and POST /goals
        # both ask this one rule), on the default and on a member.
        goal = GT.local_only_refusal(platform, "")
        assert goal == f"{_GONE_WORDS} Nothing was made. Pick another default model in Settings.", goal
        _never_old_words("goal", goal)
        # ... and on a member whose own model is the desk's: its way on is
        # another agent (another default would not move it).
        goal = GT.local_only_refusal(platform, "Coder")
        assert goal == f"{_GONE_WORDS} Nothing was made. Name an agent that runs on another model.", goal
        _never_old_words("goal on a member", goal)
        # (2) A schedule set up from Local only work: the schedule tool's check,
        # a task and a workflow ...
        for kind, fix in (("task", "Name another model for it."),
                          ("workflow", "Its steps run on the default model: pick another default model in Settings.")):
            # (A workflow's own steps that ask a model.)
            payload = dict(task) if kind == "task" else {"local_only": True,
                                                          "steps": [{"agent": "builder", "task": "Say hi"}]}
            said = SC.local_only_problem(platform, kind, payload)
            assert said == f"{_GONE_WORDS} Nothing was made. {fix}", (kind, said)
            _never_old_words(f"schedule tool {kind}", said)
        # ... and the POST and PATCH check: a new schedule is not made, an edit
        # of its words is not changed, and a pause still works.
        r = await ca.post("/schedules", json={**add, "name": "say-hi-again"})
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == f"{_GONE_WORDS} Nothing was made. Name another model for it.", r.text
        r = await ca.patch("/schedules/say-hi", json={"payload_set": {"task": "Say hello"}})
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == f"{_GONE_WORDS} Nothing was changed. Name another model for it.", r.text
        for detail in (r.json()["detail"],):
            _never_old_words("schedule check", detail)
        assert (await ca.patch("/schedules/say-hi", json={"enabled": False})).status_code == 200, "a pause works"
        assert platform.scheduler.get("say-hi-again") is None
        assert platform.scheduler.get("say-hi").decoded_payload()["task"] == "Say hi"
        # (3) The night review, Local only off and on: never "bills per use",
        # never one only the owner can change (it passes when the desk shares
        # again).
        for lo in (False, True):
            why = IB.may_spend(platform, provider=prov, model=LOCAL_MODEL, local_only=lo)
            assert why == "desk no longer shares its models with this computer, so nothing was sent", (lo, why)
            assert IB.needs_you(why) is False
            _never_old_words("night review", why)
        # (4) The council's reviewer: its seat and the re-check when the
        # attempts end, Local only off and on.
        said = "No reviewer: Coder runs on desk, and desk no longer shares its models with this computer."
        for lo in (False, True):
            seat, why = CO._reviewer_candidate(platform, coder, label="Coder", provider=prov, model=LOCAL_MODEL,
                                               member="Coder", local_only=lo, caller_pin=None)
            assert seat is None and why == said, (lo, why)
            assert CO.review_refusal(platform, seats[lo], local_only=lo) == said
            _never_old_words("council", why)
        assert gpu.calls == []
    finally:
        await _close(ca, cb)


async def test_every_other_reading_of_a_model_the_desk_stopped_sharing_says_what_really_happened(tmp_path, lan):
    """Review round 7, the rest of the kind (each asks the one rule first): a
    member's facts on Settings › Model team (no place, no cost; GET /team says
    it is not available), a planner naming it (never "pay-per-use member"),
    role routing for a member on its own model and for one with none (on the
    default), a seat in a Local only room, a run's receipt (not known, never
    "cloud"), the night page's cost word, a double-check and a schedule draft
    (kept home: in doubt nothing is sent), and a chat's one-shot and a
    workflow drafted on it (note 3: never "can't be used right now")."""
    from iron_jarvis.agents import model_team as MT
    from iron_jarvis.agents.threads import LOCAL_ONLY_SAT_OUT_GONE, AgentThreads
    from iron_jarvis.checks import second as SEC
    from iron_jarvis.core.models import AgentType, ChatThreadRecord, Session, SessionStatus
    from iron_jarvis.daemon.routes import night as NR
    from iron_jarvis.daemon.routes.settings import config_writer
    from iron_jarvis.learning import repeats as RP

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        platform = a.state.platform
        config_writer(a.state.d).apply({"default_provider": prov, "default_model": LOCAL_MODEL}, actor="test")
        coder = SimpleNamespace(name="Coder", provider=prov, model=LOCAL_MODEL, account="", roles_json='["code"]')
        with session_scope(platform.engine) as db:
            for tid, setup in (("chat_plain", "{}"), ("chat_home", json.dumps({"local_only": True}))):
                db.add(ChatThreadRecord(id=tid, title="hi", setup_json=setup, messages_json=json.dumps(
                    [{"role": "user", "content": "Say hi"}, {"role": "assistant", "content": "Hi."}])))
            # A run the desk's model answered (one step), finished.
            db.add(Session(id="run_on_desk", task="Say hi", agent_type=AgentType.BUILDER, provider=prov,
                           model=LOCAL_MODEL, status=SessionStatus.COMPLETED))
            db.add(AgentRun(session_id="run_on_desk", provider=prov, model=LOCAL_MODEL, steps=1))
            db.commit()
        assert SEC.answered_here(platform, prov, LOCAL_MODEL) is True
        platform.agents_registry.register("Coder", "Writes code.", [], provider=prov, model=LOCAL_MODEL,
                                          roles=["code"])
        # A member with NO model of its own: it runs on the default, the desk's.
        platform.agents_registry.register("Helper", "Reads.", [], roles=["read"])
        # While the desk shares: the run went to your network, and Helper takes
        # a reading piece.
        r = await ca.get("/sessions/run_on_desk/result")
        assert r.status_code == 200 and r.json()["on_this_network"] is True, r.text
        assert MT.route_role(platform, "read", local_only=False).refusal == ""
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        assert egress.peer_gone_name(prov, platform.providers) == "desk"
        # Settings › Model team: neither "cloud" nor "billed per use".
        facts = MT.member_facts(platform, coder)
        assert facts is not None and facts["place"] == "" and facts["cost"] == "", facts
        # ... and the page's own read (GET /team): no place, no cost, and the
        # member reads not available (the page says "Not connected").
        r = await ca.get("/team")
        assert r.status_code == 200, r.text
        (row,) = [m for m in r.json()["members"] if m["name"] == "Coder"]
        assert (row["place"], row["cost"], row["available"]) == ("", "", False), row
        # A run's receipt: where it went is not known now (None), never "cloud"
        # (False).
        r = await ca.get("/sessions/run_on_desk/result")
        assert r.status_code == 200 and r.json()["reached_a_model"] is True, r.text
        assert r.json()["on_this_network"] is None, r.json()
        # A planner naming the member: what happened, never "pay-per-use member".
        pay = MT.pay_refusal(platform, coder)
        assert pay == ("'Coder' runs on qwen3-coder on desk, and desk no longer shares its models with this "
                       "computer. Hand this piece to another member, or do it yourself."), pay
        _never_old_words("pay refusal", pay)
        # Role routing: a member on the desk's model is skipped by name, Local
        # only on and off; never "no member on this network", never "pay per use".
        for lo in (False, True):
            routed = MT.route_role(platform, "code", local_only=lo)
            assert routed.refusal.startswith("No team member can take "), routed.refusal
            assert "skipped Coder (desk no longer shares its models with this computer)" in routed.refusal
            _never_old_words("route", routed.refusal)
        # ... and a member with no model of its own, on the default (the
        # desk's): skipped by the computer's name too, Local only off and on.
        lo_words = " (this work is Local only, so only members on this PC or your network were asked)"
        for lo in (False, True):
            routed = MT.route_role(platform, "read", local_only=lo)
            assert routed.refusal == (
                f"No team member can take reading now{lo_words if lo else ''}: skipped Helper (desk no longer "
                "shares its models with this computer). Do this piece yourself."), (lo, routed.refusal)
            _never_old_words("route on the default", routed.refusal)
        # A seat in a Local only room on the default.
        with egress.local_only_scope(True):
            sat = AgentThreads._local_only_sat_out({"name": "Coder"}, {"name": "Coder"}, a.state.d)
        assert sat == LOCAL_ONLY_SAT_OUT_GONE.format(agent="Coder", where="desk"), sat
        assert "local only" not in sat.lower()
        # The night page's cost word: none.
        assert NR._cost_kind(platform)(prov, LOCAL_MODEL) == ""
        # Work a paired computer's model did is kept home: in doubt, nothing is
        # sent for a double-check or into a schedule draft.
        assert SEC.answered_here(platform, prov, LOCAL_MODEL) is True
        unit = RP.Unit(source="chat", ref="chat_plain", start=0.0, provider=prov, model=LOCAL_MODEL)
        assert RP._home_if_here(platform, unit).local_only is True
        # Note 3: a chat's one-shot on the gone model (a shared digest), Local
        # only off and on: the 400 says what happened, never "right now".
        for tid in ("chat_plain", "chat_home"):
            r = await ca.post(f"/chat/threads/{tid}/share", json={"mode": "compact", "provider": prov,
                                                                   "model": LOCAL_MODEL})
            assert r.status_code == 400, r.text
            assert r.json()["detail"] == f"{_GONE_WORDS} Pick another model and try again.", r.text
            _never_old_words("one-shot", r.json()["detail"])
        # ... and a workflow drafted on it (``app._build_workflow``, the same
        # words): never "can't be used right now".
        r = await ca.post("/workflows/generate", json={"description": "Say hi every morning", "provider": prov,
                                                        "model": LOCAL_MODEL})
        assert r.status_code == 400, r.text
        assert r.json()["detail"] == f"{_GONE_WORDS} Pick another model and try again.", r.text
        _never_old_words("workflow draft", r.json()["detail"])
        assert gpu.calls == []
    finally:
        await _close(ca, cb)


async def test_team_notes_whose_reviewer_runs_on_a_model_the_desk_stopped_sharing_say_so_and_send_nothing(
        tmp_path, lan):
    """Review round 8 (the kind): team notes distilled with a reviewer whose
    own model is the desk's, after the desk stopped sharing, say so by the
    computer's name (``team_notes._distill``, asked before Local only), never
    "not on this PC or your network"; nothing is sent, nothing is minted."""
    from iron_jarvis.agents import team_notes as TN
    from tests.test_team_notes_v14230 import REVIEWER, WORKER, _seed

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        platform = a.state.platform
        platform.agents_registry.register(WORKER, "You write code.", [], roles=["code"])
        platform.agents_registry.register(REVIEWER, "You review.", [], provider=prov, model=LOCAL_MODEL,
                                          roles=["review"])
        # Four confirmed findings across two sessions, from Local only reviews.
        _seed(platform, tmp_path / "notes", provider=prov, model=LOCAL_MODEL, options={"local_only": True})
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        assert egress.peer_gone_name(prov, platform.providers) == "desk"
        out = await TN.distill(platform, WORKER)
        assert out.reason == TN.REASON_PEER_GONE.format(computer="desk") == (
            "its reviewer's model is on desk, and desk no longer shares its models with this computer, so "
            "nothing was sent"), out.reason
        _never_old_words("team notes", out.reason)
        assert out.minted == [] and gpu.calls == []
    finally:
        await _close(ca, cb)


_RECAP_TALK = [
    ("user", "Please draft the garden club newsletter for May."),
    ("assistant", "I drafted it with three parts: events, planting tips and new members."),
    ("user", "Add the plant swap on the 12th to the events."),
    ("assistant", "Done. The plant swap on the 12th is now the first of the events."),
]


async def test_a_work_recap_on_a_model_the_desk_stopped_sharing_waits_and_sends_nothing(tmp_path, lan, monkeypatch):
    """Review round 8 (the kind): a work recap of a chat (Local only or not)
    and of an agent run the desk's model answered WAITS once the desk stops
    sharing ("the model is not available right now": it may share again),
    never "bills per use" or "Local only" (a "never"): when it is looked for
    (``recap._next_chat_job``, ``_next_run_job``) and when a job picked while
    the desk shared is read again right before anything is sent
    (``_still_ready``, ``_run_still_ready``). Nothing is sent or written."""
    from datetime import timedelta

    from iron_jarvis.agents import transcript as T
    from iron_jarvis.core.ids import utcnow
    from iron_jarvis.core.models import AgentState, AgentType, ChatThreadRecord, RunTranscript, Session, SessionStatus
    from iron_jarvis.providers.adapters.base import LLMMessage, ToolCall
    from iron_jarvis.workmap import recap as RC
    from iron_jarvis.workmap.index import work_map
    from iron_jarvis.workmap.models import WorkRecap

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        platform = a.state.platform
        home = platform.config.home
        folder = tmp_path / "club"
        folder.mkdir()
        RC.reset_calls()
        # Work recaps on two days ago, the owner's Yes to agent runs an hour ago.
        (home / RC.MARKER).write_text(json.dumps({
            "since": (utcnow() - timedelta(days=2)).replace(tzinfo=None).isoformat(),
            "runs_since": (utcnow() - timedelta(hours=1)).replace(tzinfo=None).isoformat(),
        }))
        monkeypatch.setattr(platform.config, "work_recaps_runs", True)
        monkeypatch.setattr(platform.providers, "available", lambda name: True, raising=False)
        sent: list[dict[str, Any]] = []

        async def _complete(**kw):
            sent.append(kw)
            raise AssertionError("nothing is sent")

        monkeypatch.setattr(platform.router, "complete", _complete)
        wm = work_map(platform.engine, home)

        def _chat(minutes_ago: float, **setup: Any) -> str:
            messages = [{"role": r, "content": c, **({"route": {"provider": prov, "model": LOCAL_MODEL,
                                                                "reason": "default"}} if r == "assistant" else {})}
                        for r, c in _RECAP_TALK]
            with session_scope(platform.engine) as db:
                rec = ChatThreadRecord(title="Newsletter", messages_json=json.dumps(messages),
                                       setup_json=json.dumps({"workspace_dir": str(folder), **setup}),
                                       updated_at=utcnow() - timedelta(minutes=minutes_ago))
                db.add(rec)
                db.commit()
                return rec.id

        # An agent run the desk's model answered, finished five minutes ago.
        finished = (utcnow() - timedelta(minutes=5)).replace(tzinfo=None)
        with session_scope(platform.engine) as db:
            sess = Session(task=_RECAP_TALK[0][1], agent_type=AgentType.BUILDER, provider=prov, model=LOCAL_MODEL,
                           status=SessionStatus.COMPLETED, workspace_path=str(folder), origin="user_task",
                           outcome="completed", options_json="{}", trust="full", summary=_RECAP_TALK[-1][1],
                           created_at=finished - timedelta(minutes=3), finished_at=finished)
            db.add(sess)
            db.commit()
            sid = sess.id
            run = AgentRun(session_id=sid, provider=prov, model=LOCAL_MODEL, state=AgentState.COMPLETED, steps=2,
                           result=_RECAP_TALK[-1][1], created_at=finished - timedelta(minutes=3), finished_at=finished)
            db.add(run)
            db.commit()
            db.add(RunTranscript(run_id=run.id, session_id=sid, messages_json=json.dumps(T._encode([
                LLMMessage(role="user", content=_RECAP_TALK[0][1]),
                LLMMessage(role="assistant", content="I will read last month's newsletter first.",
                           tool_calls=[ToolCall(id="c1", name="read_file", arguments={"path": "april.md"})]),
                LLMMessage(role="tool", content="April: three parts, events first", tool_call_id="c1",
                           name="read_file"),
                LLMMessage(role="assistant", content=_RECAP_TALK[1][1]),
            ]))))
            db.commit()
        # While the desk shares, each is a job (picked, not yet sent).
        wm.refresh(force=True)
        run_job, _stats = RC.next_job(platform)
        with session_scope(platform.engine) as db:
            _why = [(r.id, r.reason) for r in db.exec(select(WorkRecap))]
        assert run_job is not None and run_job.kind == "run" and run_job.provider == prov, (_stats, _why)
        home_chat = _chat(30.0, local_only=True)
        plain_chat = _chat(20.0)
        wm.refresh(force=True)
        chat_job, _stats = RC.next_job(platform)
        assert chat_job is not None and chat_job.ref == plain_chat and chat_job.provider == prov, _stats
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        assert egress.peer_gone_name(prov, platform.providers) == "desk"
        # Read again right before anything is sent: wait (never "" = send).
        assert RC._still_ready(platform, chat_job) == RC.WAIT_PROVIDER
        assert RC._still_ready(platform, run_job) == RC.WAIT_PROVIDER
        # Looked for again: both chats and the run wait; none is written down
        # as never.
        RC.reset_calls()
        wm.refresh(force=True)
        stats = await RC.pass_once(platform)
        assert stats is not None and "wrote" not in stats, stats
        assert stats["waiting"] == [RC.WAIT_PROVIDER] * 3 and stats["none"] == 0, stats
        with session_scope(platform.engine) as db:
            kept = [(r.id, r.reason) for r in db.exec(select(WorkRecap))]
        assert kept == [], kept
        assert sent == [] and gpu.calls == [] and home_chat != plain_chat
    finally:
        await _close(ca, cb)


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
async def test_a_night_pick_on_a_model_the_desk_stopped_sharing_is_not_started_and_names_no_cost(
        tmp_path, lan, monkeypatch):
    """Review round 8 (the kind): a night task tried on two models, one of
    them the desk's, after the desk stopped sharing (the menu as read a moment
    before): that pick is not started, says so by the computer's name, and its
    card names NO cost (``build_attempts.maybe_start``; the shared reader says
    "pay" for it, which is untrue). The other pick runs. Nothing reaches the
    desk's model server."""
    from iron_jarvis.daemon.routes import build_attempts as BAR
    from iron_jarvis.daemon.routes import night as night_routes
    from iron_jarvis.harness import night as N
    from tests.test_build_accounts_v1368 import isolate
    from tests.test_build_attempts_v1397 import LOCAL, ScriptedModel, World, make_calc_repo
    from tests.test_build_git_v1375 import no_real_gh
    from tests.test_night_shift_review_v1398 import _ended
    from tests.test_third_plan_g21_night_attempts import _card, _item, _night_clock

    no_real_gh(monkeypatch)
    accounts_home = isolate(tmp_path, monkeypatch)
    next(accounts_home)
    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        platform = a.state.platform
        mgr = platform.providers
        _night_clock(monkeypatch)
        platform.config.default_provider, platform.config.default_model = LOCAL
        world = World({"ollama": ["Local finished."]})
        mgr.register("ollama", lambda model=None: ScriptedModel("ollama", model, world))
        real_available = mgr.available
        monkeypatch.setattr(mgr, "available", lambda name: True if name == "ollama" else real_available(name))
        invalidate_model_catalog()
        menu = [dict(r) for r in selectable_models(a.state.d)] + [
            {"provider": LOCAL[0], "model": LOCAL[1], "available": True, "on_this_network": True}]
        assert any(r.get("provider") == prov and r.get("model") == LOCAL_MODEL for r in menu), menu
        monkeypatch.setattr(BAR, "menu_rows", lambda d: [dict(r) for r in menu])
        repo = make_calc_repo(tmp_path / "proj")
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        assert egress.peer_gone_name(prov, mgr) == "desk"
        task = N.add_task(platform.engine, folder=str(repo), words="write the notes file",
                          try_on=[{"provider": prov, "model": LOCAL_MODEL}, {"provider": LOCAL[0], "model": LOCAL[1]}])
        out = await night_routes.night_pass(a.state.d)
        assert out["started"] == [task["id"]], out
        ended = await _ended(a, task["id"], 120)
        card = _card(a, ended)
        desk = _item(card, prov)
        assert desk["state"] == "failed" and _GONE_WORDS in desk["words"], desk
        assert "cost" not in desk, desk  # the card names no cost
        _never_old_words("night pick", desk["words"])
        assert _item(card, LOCAL[0])["state"] == "done", card["items"]
        assert gpu.calls == []
    finally:
        await _close(ca, cb)
        next(accounts_home, None)


async def test_a_try_on_a_model_the_desk_stopped_sharing_is_refused_by_its_name_and_nothing_is_asked(tmp_path, lan):
    """Next leaps 43-d (the kind, its one door): "Try it" and "try qwen on my
    last five questions" both start through ``try_model.TryManager.start``,
    which asks ``model_problem``. While the desk shares, its model is a model
    of your own on your network: no refusal (the gone check is ONLY for a
    model that went). Once it stops, a try on it, Local only off and on, says
    what really happened, by the computer's name, never "not on this PC or
    your network"; nothing is asked and no try starts."""
    from iron_jarvis.core.models import ChatThreadRecord
    from iron_jarvis.fleet import try_model as T

    a, b, gpu, net, ca, cb = await _setup(tmp_path, lan)
    try:
        prov = _peer_provider(a)
        platform = a.state.platform
        talk = [{"role": "user", "content": "Say hi"}, {"role": "assistant", "content": "Hi."}]
        with session_scope(platform.engine) as db:
            for tid, setup in (("chat_plain", {}), ("chat_home", {"local_only": True})):
                db.add(ChatThreadRecord(id=tid, title="hi", setup_json=json.dumps(setup),
                                        messages_json=json.dumps(talk)))
            db.commit()
        for lo in (False, True):
            assert T.model_problem(platform, prov, LOCAL_MODEL, local_only=lo) == "", lo
        await cb.patch("/peers/laptop/allows", json={"may_use_models": False})
        await R.drain_tells()
        await MR.drain_syncs()
        assert egress.peer_gone_name(prov, platform.providers) == "desk"
        for tid in ("chat_plain", "chat_home"):
            r = await ca.post(f"/chat/threads/{tid}/try-model", json={"provider": prov, "model": LOCAL_MODEL})
            assert r.status_code == 409, r.text
            assert r.json()["detail"] == f"{_GONE_WORDS} Nothing was asked. Pick another model to try.", r.text
            _never_old_words(f"model try in {tid}", r.json()["detail"])
        assert T.manager_for(a.state.d).running() is None
        assert gpu.calls == []
    finally:
        await _close(ca, cb)


def test_every_reading_of_cost_or_place_asks_the_gone_check_or_says_why_it_need_not():
    """THE guard (review round 7): every function in src that calls one of
    the shared cost and place readers (``billing_kind``, ``cost_type``,
    ``place_of``, ``stays_on_this_network``), or a wrapper that passes their
    answer on (``passes``: its own callers are listed too), is listed here as
    one that asks the gone check (``asks``), one that passes the reading on,
    or one whose reading is never a refusal or a sentence a person sees
    (``quiet``, with why). A new caller fails until it is one of these: a
    model a paired computer no longer shares reads "billed per use" and
    "cloud" to those readers, which is untrue.

    For a place in ``asks`` this test checks ONE thing (review round 10): its
    own body calls the rule, ``egress.peer_gone`` or ``egress.peer_gone_name``
    (calls are read by name, and only ``providers/egress.py`` may define those
    two names), or one of the place's own wrappers named in ``wrappers`` (each
    checked to call the rule itself). Calling only the words helper
    ``peer_gone_words`` does not count. It does not check the order of the
    calls or what the place then says; the behaviour tests above check what
    each place says."""
    import ast
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1] / "src" / "iron_jarvis"
    readers = {"billing_kind", "cost_type", "place_of", "stays_on_this_network"}
    asks = {
        ("agents/model_team.py", "member_facts"), ("agents/model_team.py", "local_only_refusal"),
        ("agents/model_team.py", "pay_refusal"), ("agents/model_team.py", "_route"),
        ("agents/orchestrator.py", "Orchestrator.create_session"), ("agents/outcome.py", "_fill_receipt"),
        ("agents/team_notes.py", "_distill"), ("agents/threads.py", "AgentThreads._local_only_sat_out"),
        ("checks/second.py", "answered_here"), ("daemon/routes/build_attempts.py", "maybe_start"),
        ("daemon/routes/chat.py", "_local_pick_or_refuse"), ("daemon/routes/documents.py", "_batch_egress_check"),
        ("daemon/routes/night.py", "pay_problem"), ("daemon/routes/night.py", "_cost_kind.kind"),
        ("goals/tools.py", "local_only_refusal"), ("harness/attempts.py", "check_target"),
        ("harness/council.py", "_reviewer_candidate"), ("harness/council.py", "review_refusal"),
        ("harness/phone_code.py", "problem"), ("improve/budget.py", "may_spend"),
        # Next leaps 28-c: the nightly test's switch, offered or why not (its
        # behaviour test: tests/test_scoreboard_replay_limits.py
        # ::test_a_model_a_paired_computer_stopped_sharing_is_named_not_called_pay_per_use).
        ("harness_bench/replay.py", "offer"),
        # Next leaps 12-b: a carry-on from the phone, refused before its card
        # (its behaviour test: tests/test_leap12b_carry_on.py
        # ::test_a_carry_on_whose_model_a_paired_computer_stopped_sharing_says_so_by_name).
        ("harness/phone_code.py", "_carry_facts"),
        ("learning/repeats.py", "_home_if_here"), ("providers/router.py", "ModelRouter._local_only_gate"),
        # Next leaps 41-c: a Local only chat handed over, refused at the door
        # before any file travels (its behaviour test:
        # tests/test_next_leaps_41c_hand_over.py
        # ::test_a_local_only_chat_whose_desk_model_is_no_longer_shared_is_not_refused_as_off_the_network).
        ("peers/hand_over_door.py", "register.hand_over_in"),
        # Next leaps 43-d: a model tried on a chat's last questions, refused
        # before anything is asked (its behaviour test:
        # ::test_a_try_on_a_model_the_desk_stopped_sharing_is_refused_by_its_name_and_nothing_is_asked).
        ("fleet/try_model.py", "model_problem"),
        ("scheduling/checks.py", "local_only_problem"), ("scheduling/checks.py", "check_payload"),
        ("scheduling/offers.py", "check"), ("settings/records_build.py", "_local_only_night_problem"),
        # v1.805.0 (Native Swarm): seat validation and worker steps check peer_gone_name before Local only.
        ("harness/swarm.py", "seats_from_team"),
        ("harness/swarm_runtime.py", "make_worker_step_runner.run_worker_step"),
        # v1.806.0 (Instant skill capture): egress check asks peer_gone_name before Local only.
        ("skills/capture.py", "_check_model_egress"),
        # Cycle 9 (rehearsal_runs): Local-only rehearsal checks ask peer_gone_name first
        # (behaviour test: tests/test_c9_wire_integration.py::test_c9_wire_rehearsal_peer_gone_names_computer_instead_of_cloud).
        ("tools/rehearsal_runs.py", "_subject_stays_local"),
        ("tools/rehearsal_runs.py", "_workflow_stays_local._walk"),
        # C12-A3: POST /skills/{name}/apply checks peer_gone_name before refusing cloud models for Local-only skills.
        ("daemon/routes/agents_panel.py", "register_tools_and_skills.apply_skill"),
        ("workmap/recap.py", "_next_chat_job"), ("workmap/recap.py", "_next_run_job"),
        ("workmap/recap.py", "_run_still_ready"), ("workmap/recap.py", "_still_ready"),
    }
    passes = {  # hands the reading back to its callers, who are listed too
        ("providers/billing.py", "billing_kind"): "the cost reader itself",
        ("providers/billing.py", "is_pay_per_use"): "billing_kind as a bool",
        ("providers/billing.py", "adapter_pays"): "is_pay_per_use for an adapter",
        ("providers/billing.py", "no_fixed_budget"): "is_pay_per_use as 'no fixed number of steps'",
        ("providers/egress.py", "model_place"): "the place reader",
        ("providers/egress.py", "egress_ok"): "the Local only predicate for a call",
        ("providers/egress.py", "check_egress"): "egress_ok that raises",
        ("agents/model_team.py", "cost_type"): "billing_kind for the model team",
        ("agents/model_team.py", "place_of"): "model_place for the model team",
        ("agents/model_team.py", "leaves_network"): "a member's place as a bool",
        ("scheduling/offers.py", "_model_stays_home"): "the place as a bool",
        ("harness/council.py", "_where_of"): "the place in the council's words",
        ("harness/attempts.py", "_stays"): "the place as a bool",
        ("providers/router.py", "ModelRouter._stays"): "the place as a bool",
        ("improve/budget.py", "_pays"): "the cost as a bool",
        ("improve/budget.py", "_local_only_refusal"): "its words go out through may_spend, which asks first",
        ("workmap/recap.py", "_bills_per_use"): "the cost as a bool",
        ("capability_search/task_step.py", "leaves_network"): "the step's model place as a bool",
    }
    quiet = {  # never a refusal or a sentence a person sees, because ...
        ("agents/agent_tools.py", "ListAgentsTool.execute"): "a list for the model, never words for a person",
        ("agents/model_team.py", "team_section"): "prompt words for the model",
        ("agents/model_team.py", "starter_preview"): "the menu's rows: registered servers, a paired computer's skipped",
        ("agents/model_team.py", "_member_spend"): "a dollar sum of recorded spend",
        ("agents/roster.py", "_dynamic_entries"): "leaves an entry out of a Local only roster; its facts ask",
        ("checks/second.py", "_pays"): "vendor CLI accounts only (BA.VENDORS)",
        ("checks/second.py", "candidate"): "vendor CLI accounts only (BA.VENDORS)",
        ("daemon/app.py", "create_app._failover_candidates"): "registered adapters; a gone pick never gets one",
        ("daemon/app.py", "create_app._one_shot_complete"): "an adapter in hand (registered)",
        ("daemon/app.py", "create_app._compaction_complete"): "an adapter in hand (registered)",
        ("daemon/chat_refs.py", "_turn_leaves_network"): "keeps Local only chats' text home (fail closed)",
        ("daemon/chat_turn.py", "model_where_line"): "the prompt's line for the model",
        ("daemon/chat_turn.py", "_build_harness"): "a prompt choice for the model",
        ("daemon/chat_turn.py", "_vision_verdict"): "registered adapters only",
        ("daemon/routes/chat.py", "_local_one_shot_pick._ok"): "a pick; a gone one is let through by "
                                                              "_local_pick_or_refuse, which asks",
        ("daemon/routes/connections.py", "build_selectable_models._on_this_network"): "the menu: registered only",
        ("daemon/routes/envelope.py", "trial_refusal"): "the idle trial's own registered servers",
        ("daemon/routes/followups.py", "register.chat_followups"): "no suggestions; the reason is never shown",
        ("daemon/routes/night.py", "pay_room"): "a number, read after pay_problem, which asks",
        ("documents/recording_jobs.py", "notes_choice"): "only candidates that answer now",
        ("fleet/pulls.py", "PullManager.start"): "fleet.library's own place_of: where a download lands",
        ("fleet/pulls.py", "_places_of._read"): "fleet.library's own place_of: where a download lands",
        ("harness/attempts.py", "_cost_order"): "a sort order",
        ("harness/attempts.py", "_auto_pick.add"): "the menu's rows; a paired computer's never picked by itself",
        ("harness/change_read.py", "ChangeRead._pick"): "a choice of reviewer (None: the helper's review stands)",
        ("harness/council.py", "tool_seat"): "coding tools' own providers (W.PROVIDERS)",
        # Next leaps 23-e: the night council's tool seat, the same providers.
        ("harness/council_night.py", "_night_cost"): "coding tools' own providers (W.PROVIDERS)",
        ("workmap/recap.py", "_next_tool_job"): "coding tools' own providers (recap.TOOL_PROVIDERS, "
                                                "checked below): never a paired computer's",
        ("harness/council.py", "model_seat"): "its caller ran attempts.check_target first, which asks",
        ("harness/followups.py", "suggest"): "no suggestions; the reason is never shown",
        ("harness/phone_code.py", "uses_words"): "built only after problem() passed (propose), which asks",
        ("harness/team.py", "member_state"): "provider_ready first: a gone model reads unavailable",
        ("harness_bench/runners.py", "call_cost"): "the benchmark's numbers for calls that ran",
        ("harness_bench/runners.py", "_on_network"): "the benchmark's numbers for calls that ran",
        ("ltm/tools.py", "LTMSearchTool.execute"): "ltm's own _local_only_refusal: a memory base's place",
        ("ltm/tools.py", "LTMAppendTool.execute"): "ltm's own _local_only_refusal: a memory base's place",
        ("memory/commit.py", "distill_or_excerpt"): "an adapter in hand (registered)",
        ("peers/model_relay.py", "offered"): "the desk's own servers, never a paired computer's",
        ("peers/model_relay.py", "judge"): "the desk's own servers, never a paired computer's",
        ("platform.py", "build_platform._auto_route"): "registered models that answer",
        ("platform.py", "build_platform._reply_facts"): "a reply budget",
        ("providers/egress.py", "route_flags"): "receipt keys for the model that ANSWERED",
        ("providers/router.py", "ModelRouter._resolve"): "the local oracle's pick, only when it answers",
        ("providers/router.py", "ModelRouter._resolve_auto"): "auto-route's pick, only when available (registered)",
        ("providers/router.py", "ModelRouter._egress_ok"): "a failover or swap candidate: registered",
        ("providers/router.py", "ModelRouter._pick_pays"): "an adapter in hand",
        ("providers/router.py", "ModelRouter._spend_ok"): "an adapter in hand",
        ("providers/router.py", "ModelRouter._picture_stays"): "registered candidates",
        ("providers/router.py", "ModelRouter._picture_stays._may_take"): "registered candidates",
        ("providers/router.py", "ModelRouter._enforce_capabilities_local"): "registered candidates",
        ("scheduling/offers.py", "offer_for"): "a debug log line only; its units' place asks (_home_if_here)",
        ("settings/records_connections.py", "ModelServerDefaultTool._stays"): "the server a person names: registered",
        ("skills/own_model.py", "pick"): "the local ladder: registered",
        ("skills/own_model.py", "stays_here"): "a pick; target asks available first",
        ("skills/own_model.py", "place_words"): "read only for a model that stays",
        ("skills/own_model.py", "preferred"): "a pick (None when it leaves); available is asked after",
        ("capability_search/task_step.py", "understand"): "a Local only run skips its understanding step "
                                                           "(recorded off; the word rules arm it), never words",
        # Intent-first release 6: which kept examples the step may see.
        ("capability_search/route.py", "kept_examples"): "picks which kept examples go to the step; never words",
        ("daemon/chat_turn.py", "learn_from_reply"): "marks a kept example as staying here; never words",
        # A reply's loop size (no fixed number on a local model or the plan).
        ("daemon/chat_turn.py", "no_round_limit"): "sizes a reply's loop; a gone model reads pay per use, "
                                                   "which KEEPS the limit; never a refusal or words",
        ("agents/runtime.py", "run_has_no_step_limit"): "sizes a run's loop the same way: a gone model "
                                                        "keeps the limit; never a refusal or words",
        # Next leaps 46-c: tonight's plan and its start on a local model.
        ("harness/night_forecast.py", "_local_places"): "the plan's own pick: may_pick_by_itself first, so a "
                                                        "paired computer's model (gone or not) is never on it",
        ("harness/night_forecast.py", "still_local"): "a yes or no before a planned start (may_pick_by_itself "
                                                      "first); no: it starts as it is set, never words",
        # v1.790.0 (F2): silent internal AutoJudge sidecar selection — never shown
        # to the user; fails closed to a normal approval card when gone or untrusted.
        ("core/auto_approve.py", "AutoJudge._resolve_local_sidecar"): "silent internal sidecar selection; "
                                                                      "fails closed to card, never words",
        # v1.803.0 (MD-P1-5): only picks serial vs bounded-concurrent OCR page
        # scheduling for an already-selected vision provider; never words or refusal.
        ("documents/ocr.py", "_is_local_vision_provider"): "picks serial vs concurrent OCR page scheduling "
                                                           "for an already-selected provider; never words",
        # C11-A3: internal fail-closed privacy gate for POST /lessons/compact;
        # treating a gone peer as cloud conservatively skips Local-only
        # reflections and never shows a cost/cloud refusal to the user.
        ("daemon/routes/learning.py", "register.compact_lessons"): (
            "internal fail-closed privacy gate for lesson distillation; skips "
            "Local-only reflections if not local, never words or refusal"
        ),
        # C12-A12: internal fail-closed privacy gate for ImprovementEngine.reflect;
        # conservatively excludes Local-only and client sessions when not local,
        # never produces user-visible words or a cloud refusal.
        ("improve/engine.py", "_reflect_stays_local"): (
            "internal fail-closed privacy gate for improvement reflection; skips "
            "Local-only and client sessions when not local, never words or refusal"
        ),
        # C16-C12: internal fail-closed privacy gate for sibling terminal context
        # injection in daemon/routes/terminals.py; conservatively skips Local-only
        # sibling scrollback if not local, never produces user-visible words or refusal.
        ("daemon/routes/terminals.py", "register._sibling_terminal_allowed._check"): (
            "internal fail-closed privacy gate for sibling terminal context; skips "
            "Local-only sibling scrollback if not local, never words or refusal"
        ),
        # v1.831.0 (W1-C H5): internal pre-flight auto role/budget resolution;
        # conservatively treats gone/cloud peers as non-local under Local-only
        # scope, never produces user-visible words or a cloud refusal.
        ("harness/local_tuning.py", "resolve_effective_provider_model"): (
            "internal pre-flight auto role/budget resolver; fails closed under "
            "Local-only scope, never words or refusal"
        ),
    }
    # 14-c: _next_tool_job's reason above holds only while every coding
    # tool's provider is the tool's own vendor, never a paired computer's.
    from iron_jarvis.workmap import recap as RC

    assert RC.TOOL_PROVIDERS and not [p for p in RC.TOOL_PROVIDERS.values() if is_peer_provider(p)]
    rule = {"peer_gone", "peer_gone_name"}  # providers/egress.py: the gone check itself
    wrappers = {  # a place reaches the rule only through this helper of its own file, which calls it
        ("agents/model_team.py", "peer_gone_refusal"): "calls egress.peer_gone_name and words a member's refusal",
        ("harness/attempts.py", "_peer_gone_words"): "calls egress.peer_gone and words its answer",
        ("harness/council.py", "_peer_gone_reviewer"): "calls peer_gone_name and words the reviewer's refusal",
        ("providers/router.py", "ModelRouter._peer_gone"): "calls egress.peer_gone for the router's own checks",
    }
    assert not (asks & set(passes)) and not (asks & set(quiet)) and not (set(passes) & set(quiet))
    assert not (set(wrappers) & (asks | set(passes) | set(quiet)))
    names = readers | {q.rsplit(".", 1)[-1] for _f, q in passes}
    found: dict[tuple[str, str], tuple[str, set[str]]] = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        # Line endings normalised at the reader (CI checks out with CRLF).
        text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        lines = text.split("\n")

        def walk(node: Any, prefix: str) -> None:
            for ch in ast.iter_child_nodes(node):
                if isinstance(ch, ast.ClassDef):
                    walk(ch, f"{prefix}.{ch.name}" if prefix else ch.name)
                elif isinstance(ch, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    q = f"{prefix}.{ch.name}" if prefix else ch.name
                    inner: set[int] = set()
                    for c in ast.walk(ch):
                        if c is not ch and isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            inner.update(id(x) for x in ast.walk(c))
                    called = set()
                    for c in ast.walk(ch):
                        if id(c) in inner or not isinstance(c, ast.Call):
                            continue
                        f = c.func
                        n = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
                        called.add(n)
                    own = "\n".join(lines[i - 1] for i in range(ch.lineno, ch.end_lineno + 1))
                    found[(rel, q)] = (own, called)
                    walk(ch, q)

        walk(ast.parse(text), "")
    callers = {k for k, (_own, called) in found.items() if called & names}
    new = sorted(callers - asks - set(passes) - set(quiet))
    assert not new, (
        "These functions read where a model runs or what it costs and are not classified in this test: "
        f"{new}. A model a paired computer no longer shares reads 'billed per use' and 'cloud' there. If the "
        "reading becomes a refusal or words a person sees, make it call egress.peer_gone_name, add it to "
        "`asks` and give it a behaviour test; otherwise add it to `passes` or `quiet` with why."
    )
    stale = sorted(k for k in (asks | set(passes) | set(quiet) | set(wrappers)) if k not in found)
    assert not stale, f"{stale} are gone: update this test"
    # The calls are read by name, so the rule's two names belong to egress alone.
    assert sorted(k for k in found if k[1].rsplit(".", 1)[-1] in rule) == [
        ("providers/egress.py", "peer_gone"), ("providers/egress.py", "peer_gone_name")]
    for key in sorted(wrappers):
        assert found[key][1] & rule, f"the wrapper {key} no longer calls egress.peer_gone or peer_gone_name"
    for key in sorted(asks):
        own, called = found[key]
        mine = rule | {q.rsplit(".", 1)[-1] for f, q in wrappers if f == key[0]}
        assert called & mine, (
            f"{key} no longer calls the gone check (egress.peer_gone or peer_gone_name, or a wrapper in "
            "`wrappers`); calling peer_gone_words alone does not count"
        )
