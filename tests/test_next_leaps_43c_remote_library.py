"""Next leaps 43-c (build-out plan R4.18): the same library for a model server on another computer.

Pick a server on the library's server menu. A paired computer whose "See and
manage my models" is on shows ITS free memory, free disk and graphics memory,
read by its own Iron Jarvis, and every press its server's kind can do. A plain
address shows the presses its kind allows, "Free space: not known" with the
reason, and "Pair it".

Through the REAL code: two ``create_app`` factories in one process (the
42-a harness: the real pairing, the real peer door, the real Host guard and
install bearer), the desk's real library, downloads and load. Stand-ins: the
network between the two computers, and model servers on 127.0.0.1 (Ollama,
LM Studio 0.4's own API, llama.cpp's router).

  C1 LM Studio and llama.cpp's router are told apart from a plain
     OpenAI-compatible server; their installed and loaded models are read;
     a room a server does not report stays "not known", never zero.
  C2 Load and Unload act on LM Studio and llama.cpp's router; neither offers
     Remove, and each says why.
  C3 no press is offered that the kind's abilities do not have, whatever
     another computer's answer claims.
  C4 a plain address: "Free space: not known", the reason, and "Pair it".
  C5 a paired computer with the switch off: the same, plus "switch it on
     there"; its door refuses in words.
  C6 THE DONE-WHEN: on the scratch pair, the laptop reads the desk's free
     space from the desk's own daemon and downloads a model into the desk's
     (stand-in) Ollama; the desk records it "asked by laptop".
  C7 Load and Remove on the desk from the laptop: Remove still needs its
     card; every action the desk does is recorded asked by the laptop; chat
     can do it and asks on its card.
  C8 switching it off on the desk stops the download the laptop asked for,
     with words, and the laptop's menu loses the desk's servers.
  C9 the doors are narrow: exact shapes, the right method only.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

import pytest
from sqlmodel import Session, select
from starlette.requests import Request as StarletteRequest

from iron_jarvis.daemon.auth import _exempt_for, _is_exempt
from iron_jarvis.daemon.routes import peers as R
from iron_jarvis.fleet import hardware as HW
from iron_jarvis.fleet import library as L
from iron_jarvis.fleet import probes
from iron_jarvis.fleet import pulls as P
from iron_jarvis.fleet.models import KIND_RULES, FleetNode
from iron_jarvis.fleet.pull_models import ModelDownload
from iron_jarvis.peers import model_relay as MR
from iron_jarvis.peers import store as S
from iron_jarvis.settings import records_library as LT
from tests.test_next_leaps_42a_peer_models import (  # the two-computer harness
    A_HOST,
    B_HOST,
    GPU_HOST,
    _GPU,
    _client,
    _desk_server,
    _pair,
    lan,  # noqa: F401 — a fixture
)
from tests.test_next_leaps_43b_load import _box, _wire

GB = 1_000_000_000
GIB = 1024**3
QWEN = "qwen3:8b"
QWEN_SIZE = 5_200_000_000
LMS_MODEL = "qwen/qwen3-8b"
LLAMA_MODEL = "ggml-org/gemma-3-4b-it-GGUF:Q4_K_M"

#: The desk's own numbers (read by ITS daemon) and the laptop's: different,
#: so a number on the laptop's screen says which daemon read it.
DESK_HW = HW.Hardware(total_ram=64 * GIB, free_ram=40 * GIB, gpus=None, model_dir="D:/models",
                      model_disk_free=900 * GIB, model_disk_total=2000 * GIB, this_pc=True)
LAPTOP_HW = HW.Hardware(total_ram=8 * GIB, free_ram=2 * GIB, gpus=None, model_dir="C:/models",
                        model_disk_free=20 * GIB, model_disk_total=256 * GIB, this_pc=True)


# --------------------------------------------------------------------------- #
# stand-in model servers on this PC
# --------------------------------------------------------------------------- #
class Box:
    """One model server: ``ollama``, ``lmstudio`` (0.4's own REST API),
    ``llamacpp`` (router mode) or ``llamacpp-single`` (one model, no router).
    Records every request."""

    def __init__(self, kind: str = "ollama") -> None:
        self.kind = kind
        self.requests: list[dict[str, Any]] = []
        self.installed: dict[str, int | None] = {
            "ollama": {"llama3.2:latest": 2_019_000_000},
            "lmstudio": {LMS_MODEL: 5_000_000_000},
            "llamacpp": {LLAMA_MODEL: None},
            "llamacpp-single": {LLAMA_MODEL: None},
        }[kind]
        self.loaded: dict[str, int] = {}
        #: "ok" | "hold" (a pull that waits until released or cut)
        self.mode = "ok"
        self.pull_started = threading.Event()
        self.release = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a: Any) -> None:
                pass

            def _json(self, code: int, obj: Any) -> None:
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _body(self) -> dict[str, Any]:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                body = json.loads(raw or b"{}")
                outer.requests.append({"method": self.command, "path": urlsplit(self.path).path, "body": body})
                return body

            def do_GET(self) -> None:  # noqa: N802
                path = urlsplit(self.path).path
                outer.requests.append({"method": "GET", "path": path, "body": None})
                kind = outer.kind
                if kind == "ollama":
                    if path == "/api/version":
                        return self._json(200, {"version": "0.12.0"})
                    if path == "/api/tags":
                        return self._json(200, {"models": [{"name": n, "size": s} for n, s in outer.installed.items()]})
                    if path == "/api/ps":
                        return self._json(200, {"models": [
                            {"name": n, "model": n, "size": (outer.installed[n] or 0) + 1_000_000_000,
                             "context_length": c} for n, c in outer.loaded.items()]})
                if kind == "lmstudio":
                    if path == "/api/v1/models":
                        rows = []
                        for n, s in outer.installed.items():
                            inst = [{"id": n, "config": {"context_length": outer.loaded[n]}}] if n in outer.loaded else []
                            rows.append({"type": "llm", "publisher": "qwen", "key": n, "display_name": "Qwen3 8B",
                                         "size_bytes": s, "params_string": "8B", "loaded_instances": inst,
                                         "max_context_length": 40960, "format": "gguf",
                                         "quantization": {"name": "Q4_K_M", "bits_per_weight": 4}})
                        return self._json(200, {"models": rows})
                    if path == "/v1/models":
                        return self._json(200, {"object": "list", "data": [{"id": n} for n in outer.installed]})
                if kind in ("llamacpp", "llamacpp-single"):
                    if path in ("/models", "/v1/models"):
                        rows = []
                        for n in outer.installed:
                            row: dict[str, Any] = {"id": n, "object": "model"}
                            if kind == "llamacpp" and path == "/models":
                                row["status"] = {"value": "loaded" if n in outer.loaded else "unloaded"}
                            rows.append(row)
                        return self._json(200, {"object": "list", "data": rows})
                return self._json(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                body = self._body()
                path = urlsplit(self.path).path
                kind = outer.kind
                if kind == "ollama" and path == "/api/pull":
                    name = body.get("model") or body.get("name")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.end_headers()
                    try:
                        self.wfile.write(b'{"status":"pulling manifest"}\n')
                        self.wfile.flush()
                        outer.pull_started.set()
                        if outer.mode == "hold":
                            outer.release.wait(10)
                            return None
                        line = {"status": "downloading", "digest": "sha256:aa", "total": QWEN_SIZE,
                                "completed": QWEN_SIZE}
                        self.wfile.write(json.dumps(line).encode() + b"\n")
                        self.wfile.write(b'{"status":"success"}\n')
                        self.wfile.flush()
                        outer.installed[name] = QWEN_SIZE
                    except OSError:
                        pass
                    return None
                if kind == "ollama" and path == "/api/generate":
                    name = body.get("model")
                    if name not in outer.installed:
                        return self._json(404, {"error": f"model '{name}' not found"})
                    if body.get("keep_alive") == 0:
                        outer.loaded.pop(name, None)
                    else:
                        outer.loaded[name] = 32768
                    return self._json(200, {"model": name, "done": True})
                if kind == "lmstudio" and path == "/api/v1/models/load":
                    name = body.get("model")
                    if name not in outer.installed:
                        return self._json(404, {"error": {"message": f"Model {name} not found"}})
                    outer.loaded[name] = 16384
                    out: dict[str, Any] = {"type": "llm", "instance_id": name, "status": "loaded",
                                           "load_time_seconds": 1.2}
                    if body.get("echo_load_config"):
                        out["load_config"] = {"context_length": 16384}
                    return self._json(200, out)
                if kind == "lmstudio" and path == "/api/v1/models/unload":
                    outer.loaded.pop(body.get("instance_id"), None)
                    return self._json(200, {"instance_id": body.get("instance_id")})
                if kind == "llamacpp" and path == "/models/load":
                    outer.loaded[body.get("model")] = 0
                    return self._json(200, {"success": True})
                if kind == "llamacpp" and path == "/models/unload":
                    outer.loaded.pop(body.get("model"), None)
                    return self._json(200, {"success": True})
                return self._json(404, {"error": "not found"})

            def do_DELETE(self) -> None:  # noqa: N802
                body = self._body()
                name = body.get("model") or body.get("name")
                if outer.kind != "ollama" or name not in outer.installed:
                    return self._json(404, {"error": "not found"})
                outer.installed.pop(name)
                return self._json(200, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def calls(self, method: str, path: str) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["method"] == method and r["path"] == path]

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def boxes():
    made: list[Box] = []

    def make(kind: str = "ollama") -> Box:
        b = Box(kind)
        made.append(b)
        return b

    yield make
    for b in made:
        b.close()


# --------------------------------------------------------------------------- #
# C1 LM Studio and llama.cpp's router told apart; what they have, read
# --------------------------------------------------------------------------- #
def test_lmstudio_and_the_llamacpp_router_are_told_apart_from_a_plain_server(boxes):
    assert probes.detect_kind(boxes("ollama").url) == ("ollama", "")
    assert probes.detect_kind(boxes("lmstudio").url) == ("lmstudio", "")
    assert probes.detect_kind(boxes("llamacpp").url) == ("llamacpp", "")
    # llama.cpp serving one model (no router): a plain OpenAI-compatible server.
    assert probes.detect_kind(boxes("llamacpp-single").url) == ("openai-compat", "")


def test_their_installed_and_loaded_models_are_read_and_a_room_not_reported_stays_not_known(boxes):
    lms, llama = boxes("lmstudio"), boxes("llamacpp")
    lms.loaded[LMS_MODEL] = 16384
    llama.loaded[LLAMA_MODEL] = 0
    snap, _ = probes.probe_node(FleetNode(id="lms", label="LM Studio", base_url=lms.url, kind="lmstudio"))
    (m,) = snap.models
    assert (m.id, m.loaded, m.context_length, m.size_bytes) == (LMS_MODEL, True, 16384, 5_000_000_000)
    snap, _ = probes.probe_node(FleetNode(id="llama", label="llama.cpp", base_url=llama.url, kind="llamacpp"))
    (m,) = snap.models
    assert (m.id, m.loaded) == (LLAMA_MODEL, True)
    assert m.context_length is None and m.size_bytes is None  # not reported: not known, never zero

    t = L.Target("lms", "LM Studio", "lmstudio", lms.url, True)
    assert L.installed_on(t) == ([{"id": LMS_MODEL, "size_bytes": 5_000_000_000}], "")
    loaded, why = L.loaded_on(t)
    assert why == "" and [(r["id"], r["context"], r["size_bytes"]) for r in loaded] == [(LMS_MODEL, 16384, None)]
    t = L.Target("llama", "llama.cpp", "llamacpp", llama.url, True)
    assert L.installed_on(t) == ([{"id": LLAMA_MODEL, "size_bytes": None}], "")
    loaded, why = L.loaded_on(t)
    assert why == "" and [(r["id"], r["context"]) for r in loaded] == [(LLAMA_MODEL, None)]
    rows = L.installed_rows(t, *L.installed_on(t)[:1], loaded)
    assert rows[0]["loaded"] is True and rows[0]["can_unload"] is True and rows[0]["can_remove"] is False


# --------------------------------------------------------------------------- #
# C2 Load and Unload on LM Studio and llama.cpp's router
# --------------------------------------------------------------------------- #
def test_load_and_unload_act_on_lmstudio_and_read_back_its_room(tmp_path, boxes, monkeypatch):
    lms = boxes("lmstudio")
    d, _, _ = _wire(tmp_path, [_box(lms.url, "lmstudio", "lms")], monkeypatch=monkeypatch)
    out = L.load(d, "lms", LMS_MODEL)
    assert out["loaded"] is True and out["context"] == 16384
    (sent,) = lms.calls("POST", "/api/v1/models/load")
    # No size of its own: LM Studio reports no memory per token, so none is
    # chosen (never a guess); the room it gave is read back.
    assert sent["body"] == {"model": LMS_MODEL, "echo_load_config": True}
    assert "Holds about" in out["words"]
    out = L.unload(d, "lms", LMS_MODEL)
    assert out["unloaded"] is True and lms.loaded == {}
    assert lms.calls("POST", "/api/v1/models/unload")[0]["body"] == {"instance_id": LMS_MODEL}


def test_load_and_unload_act_on_the_llamacpp_router(tmp_path, boxes, monkeypatch):
    llama = boxes("llamacpp")
    d, _, _ = _wire(tmp_path, [_box(llama.url, "llamacpp", "llama")], monkeypatch=monkeypatch)
    out = L.load(d, "llama", LLAMA_MODEL)
    assert out["loaded"] is True and out["context"] is None
    assert "did not say how much it holds" in out["words"]
    out = L.unload(d, "llama", LLAMA_MODEL)
    assert out["unloaded"] is True and llama.loaded == {}


@pytest.mark.parametrize("kind", ["lmstudio", "llamacpp"])
def test_neither_offers_remove_and_each_says_why(tmp_path, boxes, monkeypatch, kind):
    box = boxes(kind)
    d, _, _ = _wire(tmp_path, [_box(box.url, kind, "x")], monkeypatch=monkeypatch)
    acts = L.actions_of(L.target_for(d, "x"))
    assert acts[L.LOAD] and acts[L.UNLOAD] and not acts[L.REMOVE]
    assert acts["why"] == L.NO_REMOVE_WORDS[kind]
    with pytest.raises(L.LibraryProblem) as err:
        L.remove(d, "x", LMS_MODEL, confirmed=True)
    assert err.value.words == L.NO_REMOVE_WORDS[kind]
    assert [r for r in box.requests if r["method"] in ("POST", "DELETE")] == []


# --------------------------------------------------------------------------- #
# C3 no press the kind cannot do
# --------------------------------------------------------------------------- #
def _press_set(view: dict[str, Any]) -> set[str]:
    acts = view["actions"]
    return {a for a in L.ACTIONS if acts[a]} | ({"download"} if view["downloads"] else set())


def _can(kind: str) -> set[str]:
    ab = L.ABILITIES[kind]
    return {a for a in (*L.ACTIONS, "download") if ab.get(a) in (True, "router")}


def test_another_computers_numbers_it_did_not_send_stay_not_known_never_zero():
    from iron_jarvis.peers import library_door as LD

    hw = LD.hardware_of({"total_ram": 64 * GIB, "model_disk_free": "lots", "gpus": None}, "desk")
    assert hw["total_ram"] == 64 * GIB and hw["computer"] == "desk"
    assert hw["model_disk_free"] is None and hw["model_disk_total"] is None and hw["free_ram"] is None
    assert hw["gpus"] is None
    assert LD.hardware_of(None, "desk")["total_ram"] is None


@pytest.mark.parametrize("kind", sorted(L.ABILITIES))
def test_no_press_is_offered_that_the_kinds_abilities_do_not_have(kind):
    for this_pc in (True, False):
        view = L.target_view(L.Target("x", "X", kind, "http://10.0.0.50:1", this_pc))
        assert _press_set(view) <= _can(kind), (kind, this_pc, view)
    # Another computer's answer claiming every press is held to its kind's.
    claim = {"id": "box", "label": "desk · X", "kind": kind, "downloads": True,
             "actions": {"load": True, "unload": True, "remove": True, "why": ""}}
    t = L.remote_target("peer-0123456789", "desk", True, claim, node=None)
    view = L.target_view(t)
    assert _press_set(view) <= _can(kind), (kind, view)


# --------------------------------------------------------------------------- #
# C4 a plain address: not known, the reason, Pair it
# --------------------------------------------------------------------------- #
def test_a_plain_address_reads_not_known_with_the_reason_and_pair_it(tmp_path, monkeypatch):
    node = FleetNode(id="lan", label="Box on the network", base_url="http://10.0.0.50:8000", kind="vllm")
    d, _, _ = _wire(tmp_path, [node], monkeypatch=monkeypatch)
    view = L.library_view(d, "lan")
    assert view["summary"].startswith("Free space: not known.")
    assert "does not say how much memory or free space its computer has" in view["summary"]
    assert "Pair the Iron Jarvis on that computer" in view["summary"]
    hw = view["hardware"]
    # Not known is never zero.
    assert hw["total_ram"] is None and hw["model_disk_free"] is None and hw["gpus"] is None
    assert {r["fit"] for r in view["models"]} == {L.UNKNOWN}
    assert view["server"]["pair_it"] == L.PAIR_HREF and view["server"]["computer"] == ""
    # The presses its kind allows (vLLM: none), and why.
    assert _press_set(view["server"]) == set() and view["server"]["download_why"]
    # Ollama at a plain address keeps its presses (its kind can).
    view = L.target_view(L.Target("o", "Ollama box", "ollama", "http://10.0.0.50:11434", False))
    assert _press_set(view) == {"load", "unload", "remove", "download"} and view["pair_it"] == L.PAIR_HREF


# --------------------------------------------------------------------------- #
# the scratch pair
# --------------------------------------------------------------------------- #
def _desk_numbers(monkeypatch) -> None:
    """Each daemon's own numbers: the desk's while it answers a paired
    computer (``library.asking``), the laptop's otherwise."""

    def fake(folder: Any = "", *, force: bool = False, **_kw: Any) -> HW.Hardware:
        return DESK_HW if L.asking() is not None else LAPTOP_HW

    monkeypatch.setattr(HW, "this_pc", fake)


def _peer_id(app) -> str:
    (p,) = S.store_for(app.state.platform).list()
    return str(p.id)


async def _pair_up(tmp_path, lan, box: "Box | None", *, manage: bool, use: bool = False):  # noqa: F811
    from iron_jarvis.daemon.app import create_app

    a, b = create_app(str(tmp_path / "laptop")), create_app(str(tmp_path / "desk"))
    gpu = _GPU()
    a.state.test_net = lan({A_HOST: a, B_HOST: b, GPU_HOST: gpu.app})
    if use:
        _desk_server(b)
    if box is not None:
        b.state.d.fleet.add(FleetNode(id="box", label="Ollama", base_url=box.url, kind="ollama", routable=True))
    ca, cb = _client(A_HOST), _client(B_HOST)
    await _pair(ca, cb)
    changes = {}
    if use:
        changes["may_use_models"] = True
    if manage:
        changes["may_manage_models"] = True
    if changes:
        r = await cb.patch("/peers/laptop/allows", json=changes)
        assert r.status_code == 200, r.text
        await R.drain_tells()
        await MR.drain_syncs()
    return a, b, ca, cb


def _events(app, monkeypatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    bus = app.state.platform.event_bus
    real = bus.publish

    async def spy(etype, payload=None, *a, **kw):
        seen.append((str(etype), dict(payload or {})))
        return await real(etype, payload, *a, **kw)

    monkeypatch.setattr(bus, "publish", spy)
    return seen


# --------------------------------------------------------------------------- #
# C5 a paired computer with the switch off
# --------------------------------------------------------------------------- #
async def test_a_paired_computer_with_the_switch_off_reads_not_known_and_says_switch_it_on_there(
    tmp_path, lan, monkeypatch  # noqa: F811
):
    _desk_numbers(monkeypatch)
    a, b, ca, cb = await _pair_up(tmp_path, lan, None, manage=False, use=True)
    servers = (await ca.get("/fleet/library")).json()["servers"]
    (desk_gpu,) = [s for s in servers if s["computer"] == "desk"]
    view = (await ca.get("/fleet/library", params={"node": desk_gpu["id"]})).json()
    assert view["summary"].startswith("Free space: not known.")
    assert "switch it on there" in view["summary"] and "See and manage my models" in view["summary"]
    assert view["hardware"]["total_ram"] is None and view["hardware"]["model_disk_free"] is None
    assert view["server"]["pair_it"] == "" and view["server"]["manage"] is False
    assert _press_set(view["server"]) == set()
    assert {r["fit"] for r in view["models"]} == {L.UNKNOWN}
    # Its door says the same in words; a token no pairing made is refused.
    token = a.state.platform.secrets.get(S.store_for(a.state.platform).list()[0].out_secret)
    r = await ca.get(f"http://{B_HOST}/peer/v1/hardware", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 403 and "See and manage my models" in r.json()["detail"]
    r = await ca.get(f"http://{B_HOST}/peer/v1/hardware", headers={"Authorization": "Bearer not-a-pairing"})
    assert r.status_code == 401
    # A press is refused HERE, in words, before anything is sent to the desk.
    net = a.state.test_net
    before = len(net.calls)
    r = await ca.post(f"/fleet/nodes/{desk_gpu['id']}/models/load", json={"model": "qwen3-coder"})
    assert r.status_code == 403 and r.json()["detail"] == L.manage_off_words("desk")
    assert not [c for c in net.calls[before:] if "/peer/v1/library" in c["url"]]


# --------------------------------------------------------------------------- #
# C6 THE DONE-WHEN
# --------------------------------------------------------------------------- #
async def test_the_laptop_reads_the_desks_free_space_and_downloads_into_its_ollama(
    tmp_path, lan, boxes, monkeypatch  # noqa: F811
):
    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    servers = (await ca.get("/fleet/library")).json()["servers"]
    (row,) = [s for s in servers if s["id"] == nid]
    assert row["label"] == "desk · Ollama" and row["computer"] == "desk" and row["manage"] is True
    assert row["kind"] == "ollama" and row["downloads"] is True

    view = (await ca.get("/fleet/library", params={"node": nid})).json()
    # The desk's numbers, read by the desk's daemon (the laptop's are 8 GB / 20 GB).
    assert view["hardware"]["total_ram"] == 64 * GIB and view["hardware"]["model_disk_free"] == 900 * GIB
    assert view["hardware"]["computer"] == "desk"
    assert view["summary"].startswith("desk has 64 GB of memory and 900 GB free on the drive Ollama uses")
    assert [r["id"] for r in view["installed_models"]] == ["llama3.2:latest"]
    qwen = next(r for r in view["models"] if r["model"] == QWEN)
    assert qwen["fit"] == L.FITS and qwen["can_download"] is True

    size = (await ca.post(f"/fleet/nodes/{nid}/models/size", json={"model": QWEN})).json()
    assert size["can_start"] is True and "free after" in size["free_after_words"]
    r = await ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN})
    assert r.status_code == 200, r.text
    started = r.json()["download"]
    assert started["node_id"] == nid and started["remote"] is True and started["id"].startswith(nid + "~")
    desk_mgr = P.manager_for(b.state.d)
    await asyncio.to_thread(desk_mgr.wait, started["id"].split("~", 1)[1], 10.0)

    downloads = (await ca.get("/fleet/downloads")).json()["downloads"]
    (got,) = [x for x in downloads if x["id"] == started["id"]]
    assert got["state"] == "done" and got["percent"] == 100 and got["asked_by"] == "laptop"
    assert got["server"] == "desk · Ollama"
    assert [c["body"]["model"] for c in box.calls("POST", "/api/pull")] == [QWEN]
    with Session(b.state.platform.engine) as db:
        (kept,) = db.exec(select(ModelDownload)).all()
    assert (kept.node_id, kept.started_by, kept.asked_by) == ("box", "computer", "laptop")
    # The laptop's own records hold no download of it (it ran on the desk).
    with Session(a.state.platform.engine) as db:
        assert db.exec(select(ModelDownload)).all() == []

    view = (await ca.get("/fleet/library", params={"node": nid})).json()
    assert QWEN in [r["id"] for r in view["installed_models"]]


# --------------------------------------------------------------------------- #
# C7 Load, Remove, chat; every action recorded asked by the laptop
# --------------------------------------------------------------------------- #
async def test_load_and_remove_on_the_desk_from_the_laptop_are_recorded_asked_by_it(
    tmp_path, lan, boxes, monkeypatch  # noqa: F811
):
    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    desk_seen = _events(b, monkeypatch)
    nid = MR.peer_node_id(_peer_id(a), "box")
    r = await ca.post(f"/fleet/nodes/{nid}/models/load", json={"model": "llama3.2"})
    assert r.status_code == 200, r.text
    words = r.json()["words"]
    assert words.startswith("Loaded ") and " on desk · Ollama." in words
    # The room was written for desk's own chats, and the answer says whose.
    assert "chats on desk now plan for that." in words and "; chat now plans" not in words
    assert box.loaded == {"llama3.2:latest": 32768}
    # Remove still needs its card's own press, on the desk too.
    r = await ca.post(f"/fleet/nodes/{nid}/models/remove", json={"model": "llama3.2"})
    assert r.status_code == 409 and r.json()["detail"] == L.REMOVE_ASKS
    assert box.calls("DELETE", "/api/delete") == []
    r = await ca.post(f"/fleet/nodes/{nid}/models/remove", json={"model": "llama3.2", "confirm": True})
    assert r.status_code == 200 and r.json()["removed"] is True
    acts = [(t, p.get("by"), p.get("asked_by")) for t, p in desk_seen if t.startswith("model.")]
    assert acts == [("model.loaded", "computer", "laptop"), ("model.removed", "computer", "laptop")]

    # Chat on the laptop: the same door; Download and Remove ask on a card.
    platform = a.state.platform
    tool = LT.ModelDownloadTool(platform)
    check = await tool.spend_check({"model": QWEN, "model_server": "desk · Ollama"}, None)
    assert check.ask is True and check.once_only and "into desk · Ollama" in check.words
    check = await LT.ModelRemoveTool(platform).spend_check({"model": QWEN, "model_server": "desk"}, None)
    assert check.ask is True and check.irreversible is True
    res = await LT.ModelLibraryTool(platform).execute({"model_server": "desk"}, None)
    assert res.ok and "desk has 64 GB of memory" in res.output
    # The Handbook's two examples arm the tool they ask for.
    assert LT.WRITER in LT.library_tools_for("download qwen3 8b onto desk")
    assert LT.LOADER in LT.library_tools_for("load qwen3 8b on desk")


# --------------------------------------------------------------------------- #
# C8 switched off: the download it asked for stops, the menu loses the desk
# --------------------------------------------------------------------------- #
async def test_switching_it_off_stops_the_download_the_laptop_asked_for(tmp_path, lan, boxes, monkeypatch):  # noqa: F811
    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    box.mode = "hold"
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    r = await ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN})
    assert r.status_code == 200, r.text
    assert await asyncio.to_thread(box.pull_started.wait, 10)
    r = await cb.patch("/peers/laptop/allows", json={"may_manage_models": False})
    assert r.status_code == 200, r.text
    with Session(b.state.platform.engine) as db:
        (kept,) = db.exec(select(ModelDownload)).all()
    assert kept.state == "stopped" and "See and manage my models" in kept.error and "laptop" in kept.error
    await R.drain_tells()
    await MR.drain_syncs()
    servers = (await ca.get("/fleet/library")).json()["servers"]
    assert nid not in [s["id"] for s in servers]


# --------------------------------------------------------------------------- #
# C9 the doors
# --------------------------------------------------------------------------- #
def _req(method: str, path: str) -> StarletteRequest:
    return StarletteRequest({"type": "http", "method": method, "path": path, "headers": [], "query_string": b""})


@pytest.mark.parametrize(
    ("method", "path", "ok"),
    [
        ("GET", "/peer/v1/hardware", True),
        ("POST", "/peer/v1/hardware", False),
        ("GET", "/peer/v1/library/downloads", True),
        ("POST", "/peer/v1/library/downloads/dl_0123abcd/cancel", True),
        ("GET", "/peer/v1/library/downloads/dl_0123abcd/cancel", False),
        ("GET", "/peer/v1/library/box", True),
        ("POST", "/peer/v1/library/box", False),
        ("POST", "/peer/v1/library/box/download", True),
        ("POST", "/peer/v1/library/box/remove-card", True),
        ("GET", "/peer/v1/library/box/download", False),
        ("POST", "/peer/v1/library/box/delete", False),
        ("POST", "/peer/v1/library/Box/load", False),
        ("POST", "/peer/v1/library/box/load/again", False),
        ("GET", "/peer/v1/library", False),
        ("GET", "/peer/v1/library/", False),
    ],
)
def test_the_doors_are_exact_shapes_and_the_right_method(method, path, ok):
    assert _exempt_for(_req(method, path)) is ok
    if ok:
        assert _is_exempt(path)


# --------------------------------------------------------------------------- #
# C10 the desk offers only its own servers; its floor is its own drive's
# --------------------------------------------------------------------------- #
def test_answering_a_paired_computer_the_library_is_this_computers_own_servers_only(tmp_path, monkeypatch):
    here = FleetNode(id="box", label="Ollama", base_url="http://127.0.0.1:11434", kind="ollama")
    lan_box = FleetNode(id="lan", label="Box on the network", base_url="http://10.0.0.50:11434", kind="ollama")
    # 42-a: a server a third computer shares with this one, its pairing at an
    # address on this PC: still that computer's, never offered as this one's.
    shared = FleetNode(id="peer-0123456789", label="studio · Ollama", kind="openai-compat", source="peer",
                       peer_id="p9", base_url="http://127.0.0.1:8790/peer/v1/models/box")
    d, _, _ = _wire(tmp_path, [here, lan_box, shared], monkeypatch=monkeypatch)
    # 43-c: that third computer lets this one manage its servers.
    d.peer_libraries = {"p9": {"name": "studio", "manage": True,
                               "servers": [{"id": "box", "label": "studio · Ollama", "kind": "ollama"}]}}
    studio = MR.peer_node_id("p9", "box")
    # The library's own views list a paired computer's servers; nothing else does.
    assert {t.id for t in L.targets(d, paired=True)} == {"box", "lan", studio}
    assert {t.id for t in L.targets(d)} == {"box", "lan"}
    token = L.ASKING.set(L.Asking(here="desk", caller="laptop", peer_id="p1"))
    try:
        (only,) = L.targets(d)
        assert (only.id, only.label, only.this_pc) == ("box", "desk · Ollama", True)
        for other in ("lan", "peer-0123456789", studio):
            with pytest.raises(L.LibraryProblem):
                L.target_for(d, other)
        assert L.fit_words(L.FITS, DESK_HW) == "Fits desk (64 GB)"
    finally:
        L.ASKING.reset(token)
    assert L.fit_words(L.FITS, DESK_HW) == "Fits this PC (64 GB)"


async def test_the_desk_refuses_a_download_that_would_leave_less_than_a_tenth_of_its_drive(
    tmp_path, lan, boxes, monkeypatch  # noqa: F811
):
    small = HW.Hardware(total_ram=64 * GIB, free_ram=40 * GIB, gpus=None, model_dir="D:/models",
                        model_disk_free=6 * GIB, model_disk_total=40 * GIB, this_pc=True)
    monkeypatch.setattr(HW, "this_pc", lambda folder="", *, force=False, **kw: small if L.asking() else LAPTOP_HW)
    box = boxes("ollama")
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    r = await ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN})
    assert r.status_code == 409, r.text
    assert "a tenth of that drive" in r.json()["detail"] and "the drive Ollama uses" in r.json()["detail"]
    assert box.calls("POST", "/api/pull") == []


# --------------------------------------------------------------------------- #
# C11 a desk that does not answer is said by name; Cancel is the asker's only
# --------------------------------------------------------------------------- #
async def test_a_desk_that_does_not_answer_is_said_by_name_and_nothing_is_pressed(
    tmp_path, lan, boxes, monkeypatch  # noqa: F811
):
    from iron_jarvis.daemon.app import create_app

    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    a, b = create_app(str(tmp_path / "laptop")), create_app(str(tmp_path / "desk"))
    net = lan({A_HOST: a, B_HOST: b, GPU_HOST: _GPU().app})
    b.state.d.fleet.add(FleetNode(id="box", label="Ollama", base_url=box.url, kind="ollama", routable=True))
    ca, cb = _client(A_HOST), _client(B_HOST)
    await _pair(ca, cb)
    assert (await cb.patch("/peers/laptop/allows", json={"may_manage_models": True})).status_code == 200
    await R.drain_tells()
    await MR.drain_syncs()
    nid = MR.peer_node_id(_peer_id(a), "box")
    net.down.add(B_HOST)
    view = (await ca.get("/fleet/library", params={"node": nid})).json()
    assert view["summary"].startswith("Free space: not known. desk did not answer just now")
    assert view["hardware"]["model_disk_free"] is None
    assert not any(view["server"]["actions"][x] for x in L.ACTIONS) and view["server"]["downloads"] is False
    r = await ca.post(f"/fleet/nodes/{nid}/models/load", json={"model": "llama3.2"})
    assert r.status_code == 502 and "Nothing was changed on desk." in r.json()["detail"]
    assert box.loaded == {}


async def test_cancel_reaches_only_a_download_that_computer_asked_for(tmp_path, lan, boxes, monkeypatch):  # noqa: F811
    # The desk's own download is started on the desk's own page: its numbers either way.
    monkeypatch.setattr(HW, "this_pc", lambda folder="", *, force=False, **kw: DESK_HW)
    box = boxes("ollama")
    box.mode = "hold"
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    # The desk's own download (not asked by the laptop): listed, no Cancel there.
    own = await cb.post("/fleet/nodes/box/models/download", json={"model": QWEN})
    assert own.status_code == 200, own.text
    own_id = own.json()["download"]["id"]
    assert await asyncio.to_thread(box.pull_started.wait, 10)
    listed = (await ca.get("/fleet/downloads")).json()
    rows = listed["downloads"]
    # Third review: the page is told the desk answered with its downloads.
    assert listed["read"] == {nid: "answered"}
    (seen,) = [x for x in rows if x["id"] == f"{nid}~{own_id}"]
    assert seen["can_cancel"] is False and seen["asked_by"] == "" and seen["state"] == "downloading"
    r = await ca.post(f"/fleet/downloads/{nid}~{own_id}/cancel")
    assert r.status_code == 404
    assert P.manager_for(b.state.d).get(own_id)["state"] == "downloading"
    await cb.post(f"/fleet/downloads/{own_id}/cancel")


async def test_the_laptop_cancels_the_download_it_asked_for_on_the_desk(
    tmp_path, lan, boxes, monkeypatch  # noqa: F811
):
    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    box.mode = "hold"
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    r = await ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN})
    assert r.status_code == 200, r.text
    started = r.json()["download"]
    assert await asyncio.to_thread(box.pull_started.wait, 10)
    (row,) = [x for x in (await ca.get("/fleet/downloads")).json()["downloads"] if x["id"] == started["id"]]
    assert row["can_cancel"] is True and row["asked_by"] == "laptop"
    r = await ca.post(f"/fleet/downloads/{started['id']}/cancel")
    assert r.status_code == 200, r.text
    with Session(b.state.platform.engine) as db:
        (kept,) = db.exec(select(ModelDownload)).all()
    assert kept.state == "stopped" and kept.error == P.CANCELLED_WORDS


def test_this_computers_name_is_read_and_rewritten_under_one_lock(tmp_path, monkeypatch):
    """Every library call a paired computer makes reads this computer's name
    (``peers.json``) while the pairing screen may rewrite it. On Windows a
    file being read cannot be replaced (CI: "Access is denied" on
    ``peers.json.tmp``), so the read and the replace hold one lock."""
    from pathlib import Path

    store = S.PeerStore.__new__(S.PeerStore)
    store.home = tmp_path
    seen: list[tuple[str, bool]] = []
    real_read, real_replace = Path.read_text, Path.replace

    def read(self, *a, **kw):
        if self.name == S.STATE_FILE:
            seen.append(("read", S._STATE_LOCK.locked()))
        return real_read(self, *a, **kw)

    def replace(self, target):
        if Path(target).name == S.STATE_FILE:
            seen.append(("replace", S._STATE_LOCK.locked()))
        return real_replace(self, target)

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(Path, "replace", replace)
    assert store.set_this_name("desk") == "desk"
    assert store.this_name() == "desk"
    assert seen == [("replace", True), ("read", True)]


async def test_the_downloads_list_asks_every_paired_computer_at_once(tmp_path, monkeypatch):
    """A computer that sleeps (each read waits up to its limit) holds up none
    of the others: each is asked before any answers."""
    from iron_jarvis.peers import library_door as LD

    d, _, _ = _wire(tmp_path, [], monkeypatch=monkeypatch)
    d.peer_libraries = {
        p: {"name": name, "manage": True,
            "servers": [{"id": "box", "label": f"{name} · Ollama", "kind": "ollama", "downloads": True}]}
        for p, name in (("p1", "desk"), ("p2", "studio"))
    }
    asked: list[str] = []
    both = asyncio.Event()

    async def fake_ask(_d, t, method, path, **_kw):
        assert (method, path) == ("GET", LD.DOWNLOADS_PATH)
        asked.append(t.computer)
        if len(asked) == 2:
            both.set()
        # Asked one at a time, the first would wait here for a second that never comes.
        await asyncio.wait_for(both.wait(), 10)
        return {"downloads": [{"id": f"dl_{t.computer}", "node_id": "box", "model": QWEN, "state": "downloading"}]}

    monkeypatch.setattr(LD, "_ask", fake_ask)
    rows = await LD.downloads(d)
    assert sorted(asked) == ["desk", "studio"]
    assert sorted(r["server"] for r in rows) == ["desk · Ollama", "studio · Ollama"]


@pytest.mark.parametrize("remover", ["desk", "laptop"])
async def test_removing_the_pairing_stops_the_download_it_asked_for(
    tmp_path, lan, boxes, monkeypatch, remover  # noqa: F811
):
    """Removed on the desk (``remove_peer`` there) or on the laptop (which
    tells the desk: ``unpair_here`` there): the desk stops it either way."""
    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    box.mode = "hold"
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    assert (await ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN})).status_code == 200
    assert await asyncio.to_thread(box.pull_started.wait, 10)
    r = await (cb.delete("/peers/laptop") if remover == "desk" else ca.delete("/peers/desk"))
    assert r.status_code == 200, r.text
    if remover == "laptop":
        assert r.json()["told"] is True  # the desk heard it at its own door
    with Session(b.state.platform.engine) as db:
        (kept,) = db.exec(select(ModelDownload)).all()
    assert kept.state == "stopped" and "no longer paired" in kept.error
    assert nid not in [s["id"] for s in (await ca.get("/fleet/library")).json()["servers"]]


# --------------------------------------------------------------------------- #
# C12 (review) a switch-off or an unpairing that lands while the desk gets an
#     action ready: nothing starts after it
# --------------------------------------------------------------------------- #
async def _withdraw(how: str, ca, cb) -> None:
    if how == "switch-off":
        r = await cb.patch("/peers/laptop/allows", json={"may_manage_models": False})
    elif how == "desk-removes":
        r = await cb.delete("/peers/laptop")
    else:  # the laptop removes it and tells the desk (``unpair_here`` there)
        r = await ca.delete("/peers/desk")
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("how", ["switch-off", "desk-removes", "laptop-removes"])
@pytest.mark.parametrize("press", ["download", "load", "unload", "remove"])
async def test_an_action_the_desk_was_getting_ready_never_starts_after_the_switch_goes_off(
    tmp_path, lan, boxes, monkeypatch, how, press  # noqa: F811
):
    """The desk reads a model's size (or what its server has) BEFORE it starts
    the action; the switch goes off, or the pairing is removed, meanwhile. The
    action is refused in words and never reaches the desk's model server."""
    from iron_jarvis.peers import allows as A
    from iron_jarvis.peers import library_door as LD

    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    if press == "unload":
        box.loaded = {"llama3.2:latest": 32768}
    entered, go = threading.Event(), threading.Event()
    name = "preview" if press == "download" else "_installed_name"
    real = getattr(L, name)

    def slow(*args, **kw):
        if L.asking() is not None:  # the desk, answering the laptop
            entered.set()
            go.wait(10)
        return real(*args, **kw)

    monkeypatch.setattr(L, name, slow)
    body: dict[str, Any] = {"model": QWEN if press == "download" else "llama3.2"}
    if press == "remove":
        body["confirm"] = True  # the card's own press
    pressed = asyncio.ensure_future(ca.post(f"/fleet/nodes/{nid}/models/{press}", json=body))
    try:
        assert await asyncio.to_thread(entered.wait, 10)
        await _withdraw(how, ca, cb)
    finally:
        go.set()
    r = await pressed
    assert r.status_code == 403, r.text
    words = r.json()["detail"]
    if how == "switch-off":
        assert words == A.switch_off_words(A.MANAGE_MODELS, "desk", "laptop")
    else:
        assert words == LD.no_longer_paired_words("desk")
    # Nothing reached the desk's model server: no download, load, unload or removal.
    assert box.calls("POST", "/api/pull") == []
    assert box.calls("POST", "/api/generate") == [] and box.calls("DELETE", "/api/delete") == []
    assert "llama3.2:latest" in box.installed
    with Session(b.state.platform.engine) as db:
        assert db.exec(select(ModelDownload)).all() == []


async def test_a_download_being_started_when_the_switch_goes_off_is_listed_and_stopped(
    tmp_path, lan, boxes, monkeypatch  # noqa: F811
):
    """The other order: the desk has checked the switch and is writing the
    download's row when the switch goes off. The switch-off's list of
    downloads to stop waits for that row (one lock), so it is stopped too."""
    from iron_jarvis.peers import library_door as LD

    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    box.mode = "hold"
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    nid = MR.peer_node_id(_peer_id(a), "box")
    in_start, go, stop_waits = threading.Event(), threading.Event(), threading.Event()
    real_start, real_listed = P.PullManager.start, P.PullManager.asked_by_peer

    def start(self, *args, **kw):
        if L.asking() is not None:
            in_start.set()  # the switch was read as on, under the lock
            go.wait(10)
        return real_start(self, *args, **kw)

    def listed(self, *args, **kw):
        stop_waits.set()  # (with no lock, the stop lists here at once)
        return real_listed(self, *args, **kw)

    class SpyLock:
        def __init__(self) -> None:
            self.real, self.tries = threading.Lock(), 0

        def __enter__(self):
            self.tries += 1
            if self.tries >= 2:
                stop_waits.set()  # the stop is at the lock the start holds
            self.real.acquire()
            return self

        def __exit__(self, *exc):
            self.real.release()

    monkeypatch.setattr(P.PullManager, "start", start)
    monkeypatch.setattr(P.PullManager, "asked_by_peer", listed)
    monkeypatch.setattr(LD, "_STILL_LOCK", SpyLock())
    pressed = asyncio.ensure_future(ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN}))
    off = None
    try:
        assert await asyncio.to_thread(in_start.wait, 10)
        off = asyncio.ensure_future(cb.patch("/peers/laptop/allows", json={"may_manage_models": False}))
        assert await asyncio.to_thread(stop_waits.wait, 10)
    finally:
        go.set()
    r = await pressed
    assert r.status_code == 200, r.text
    assert (await off).status_code == 200
    with Session(b.state.platform.engine) as db:
        (kept,) = db.exec(select(ModelDownload)).all()
    assert kept.state == "stopped" and "See and manage my models" in kept.error


# --------------------------------------------------------------------------- #
# C13 (review) a paired computer's servers reach the library's own views only
# --------------------------------------------------------------------------- #
class _PairedRegistry:
    """The test registry, with one server a paired computer shares through
    "Use my models" (42-a)."""

    def __init__(self, shared: FleetNode, models: list[str]) -> None:
        self.shared, self.models = shared, models

    def nodes(self) -> list[FleetNode]:
        return []

    def get(self, node_id: str):
        return None

    def headers_for(self, node) -> dict[str, str]:
        return {}

    def peer_nodes(self) -> list[FleetNode]:
        return [self.shared]

    def peer_models(self, node_id: str) -> list[str]:
        return list(self.models) if node_id == self.shared.id else []

    def peer_name(self, node_id: str) -> str:
        return "desk"


def _shared_node(server: str = "box") -> FleetNode:
    return FleetNode(id="peer-0123456789", label=f"desk · {server}", kind="openai-compat", source="peer",
                     peer_id="p1", base_url=f"http://192.168.1.20:8787/peer/v1/models/{server}")


def test_a_paired_computers_server_is_never_a_search_by_meaning_choice(tmp_path, monkeypatch):
    from iron_jarvis.memory import meaning

    d, _, _ = _wire(tmp_path, [], monkeypatch=monkeypatch)
    d.fleet = _PairedRegistry(_shared_node(), ["nomic-embed-text:latest"])
    d.peer_libraries = {"p1": {"name": "desk", "manage": True,
                               "servers": [{"id": "gpu", "label": "desk · Ollama", "kind": "ollama"}]}}
    # The library's own views list both of desk's servers.
    assert {t.id for t in L.targets(d, paired=True)} == {"peer-0123456789", MR.peer_node_id("p1", "gpu")}
    # Search by meaning, the downloads' places and a press made here: none.
    assert L.targets(d) == []
    monkeypatch.setattr(meaning, "BUILTIN", lambda: None)
    found, _problems = meaning.discover(d)
    assert found == []
    assert meaning._target_for(d, "http://192.168.1.20:8787/peer/v1/models/box") is None
    for nid in ("peer-0123456789", MR.peer_node_id("p1", "gpu")):
        with pytest.raises(L.LibraryProblem):
            L.target_for(d, nid)


def test_a_server_shared_for_chat_only_says_so_while_see_and_manage_is_on(tmp_path, monkeypatch):
    """desk lets this computer see and manage its models AND shares, through
    "Use my models", a server that is not one of its own: that server never
    reads "switched off"."""
    d, _, _ = _wire(tmp_path, [], monkeypatch=monkeypatch)
    d.fleet = _PairedRegistry(_shared_node("gpu"), ["qwen3:8b"])
    d.peer_libraries = {"p1": {"name": "desk", "manage": True,
                               "servers": [{"id": "box", "label": "desk · Ollama", "kind": "ollama"}]}}
    view = L.library_view(d, "peer-0123456789")
    said = L.chat_only_words("desk")
    assert view["summary"] == "Free space: not known. " + said
    assert "is off" not in view["summary"] and "switch it on there" not in view["summary"]
    assert view["server"]["download_why"] == said and view["server"]["actions"]["why"] == said
    assert _press_set(view["server"]) == set() and view["server"]["manage"] is False
    # Its switch really off there (desk answered 403 when last asked): says so.
    d.peer_libraries, d.peer_library_marks = {}, {"p1": ("refused", 0.0, 403, L.MANAGE_OFF)}
    view = L.library_view(d, "peer-0123456789")
    assert view["summary"].startswith("Free space: not known. “See and manage my models” is off for this computer on desk")
    assert view["server"]["download_why"] == L.manage_off_words("desk")
    assert view["server"]["actions"]["why"] == L.manage_off_words("desk")
    # Nothing heard from desk since this computer started: not known, never "off".
    d.peer_library_marks = {}
    view = L.library_view(d, "peer-0123456789")
    assert view["summary"] == "Free space: not known. " + L.not_known_words("desk")
    assert view["server"]["download_why"] == L.not_known_words("desk") and _OFF not in view["summary"]
    # Every other mark this computer can hold for desk, in the words of each place.
    for mark, words in (
        (("refused", 0.0, 401, L.MANAGE_FORGOT), L.forgot_words("desk")),
        (("refused", 0.0, 401, L.MANAGE_OLDER), L.older_words("desk")),
        (("refused", 0.0, 404, L.MANAGE_OLDER), L.older_words("desk")),
        # Sixth review: a refusal is worded by the state read from it when
        # it came, never by its status alone.
        (("refused", 0.0, 401), L.not_known_words("desk")),
        (("refused", 0.0, 403), L.not_known_words("desk")),
        (("refused", 0.0, 403, L.MANAGE_ON), L.not_known_words("desk")),
        (("refused", 0.0), L.not_known_words("desk")),
        (("unpaired", 0.0, None), L.lost_token_words("desk")),
        (("unanswered", 0.0), L.not_known_words("desk")),
        (("unsent", 0.0), L.not_known_words("desk")),
        (("", 0.0), L.not_known_words("desk")),
    ):
        d.peer_library_marks = {"p1": mark}
        view = L.library_view(d, "peer-0123456789")
        assert view["summary"] == "Free space: not known. " + words, mark
        assert view["server"]["download_why"] == words == view["server"]["actions"]["why"], mark
        assert _OFF not in view["summary"] and "switch it on there" not in view["summary"], mark


# --------------------------------------------------------------------------- #
# C14 (review) a server saved before is asked once more what it is
# --------------------------------------------------------------------------- #
def _registry(tmp_path):
    from iron_jarvis.core.config import Config
    from iron_jarvis.fleet.registry import FleetRegistry

    return FleetRegistry(Config(home=tmp_path, project_root=tmp_path), persist=lambda *a, **k: None)


def _saved_by_an_older_version(fleet, node_id: str, url: str, kind: str = "openai-compat", at: float = 1.0) -> None:
    """A row exactly as a version before 43-c wrote it: no ``kind_rules``."""
    rows = [r for r in list(fleet.config.fleet_nodes or []) if r.get("id") != node_id]
    rows.append({"id": node_id, "label": node_id, "base_url": url, "kind": kind, "kind_detected_at": at,
                 "source": "user", "enabled": True})
    fleet.config.fleet_nodes = rows


def test_a_saved_lmstudio_or_llamacpp_router_becomes_its_own_kind_once(tmp_path, boxes):
    lms, router, plain = boxes("lmstudio"), boxes("llamacpp"), boxes("llamacpp-single")
    fleet = _registry(tmp_path)
    for nid, box in (("lms", lms), ("router", router), ("plain", plain)):
        _saved_by_an_older_version(fleet, nid, box.url)
    changed = probes.recheck_kinds(fleet, now=lambda: 1_900_000_000.0)
    assert sorted(changed) == ["lms", "router"]
    assert {n.id: n.kind for n in fleet.nodes()} == {"lms": "lmstudio", "router": "llamacpp", "plain": "openai-compat"}
    assert {n.id: n.kind_rules for n in fleet.nodes()} == dict.fromkeys(("lms", "router", "plain"), KIND_RULES)
    # Each is asked once: the plain one is marked read, and none is asked again.
    asked = [len(b.requests) for b in (lms, router, plain)]
    assert probes.recheck_candidates(fleet) == []
    assert probes.recheck_kinds(fleet) == []
    assert [len(b.requests) for b in (lms, router, plain)] == asked


def test_a_server_an_older_version_saved_at_any_time_is_asked_once(tmp_path, boxes):
    """Third review: keyed on WHICH rules last asked it, never on a date. An
    LM Studio an older version saved or re-detected today, tomorrow or next
    year, before this version was installed, is still asked once."""
    lms = boxes("lmstudio")
    fleet = _registry(tmp_path)
    for nid, at in (("before", 1.0), ("today", time.time()), ("next-year", time.time() + 365 * 86400)):
        _saved_by_an_older_version(fleet, nid, lms.url, at=at)
    _saved_by_an_older_version(fleet, "never-read", lms.url, kind="unknown", at=0.0)
    assert sorted(n.id for n in probes.recheck_candidates(fleet)) == ["before", "never-read", "next-year", "today"]
    assert sorted(probes.recheck_kinds(fleet)) == ["before", "never-read", "next-year", "today"]
    assert {n.kind for n in fleet.nodes()} == {"lmstudio"}
    assert probes.recheck_candidates(fleet) == []


def test_a_server_added_or_re_detected_by_this_version_is_not_asked_again(tmp_path, boxes):
    """The add and Re-detect doors write the rules they asked by (each cut
    makes this go red), and a row saved before keeps no rules number when it
    is saved again for another reason."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.routes import fleet as fleet_routes

    plain, lms = boxes("llamacpp-single"), boxes("lmstudio")
    fleet = _registry(tmp_path)
    d = types.SimpleNamespace(platform=types.SimpleNamespace(providers=None), fleet=fleet, fleet_sampler=None)
    app = FastAPI()
    fleet_routes.register(app, d)
    client = TestClient(app)
    out = client.post("/fleet/nodes", json={"id": "added", "base_url": plain.url})
    assert out.status_code == 200, out.text
    assert (out.json()["node"]["kind"], out.json()["node"]["kind_rules"]) == ("openai-compat", KIND_RULES)
    assert fleet.get("added").kind_rules == KIND_RULES
    assert probes.recheck_candidates(fleet) == []
    # A row an older version saved, edited here for another reason: still owed,
    # and its saved row carries no rules number (0 is never written).
    _saved_by_an_older_version(fleet, "old", lms.url)
    fleet.update("old", label="LM Studio")
    (raw,) = [r for r in fleet.config.fleet_nodes if r["id"] == "old"]
    assert "kind_rules" not in raw
    assert [n.id for n in probes.recheck_candidates(fleet)] == ["old"]
    # Re-detect asks it under this version's rules: not asked again after.
    out = client.post("/fleet/nodes/old/detect")
    assert out.status_code == 200, out.text
    assert (out.json()["node"]["kind"], out.json()["node"]["kind_rules"]) == ("lmstudio", KIND_RULES)
    assert probes.recheck_candidates(fleet) == []


def test_a_kind_found_in_the_background_is_written_only_where_it_was_read(tmp_path, boxes):
    lms = boxes("lmstudio")
    fleet = _registry(tmp_path)
    fleet.add(FleetNode(id="lms", label="lms", base_url=lms.url, kind="openai-compat"))

    def moved(url, **_kw):  # the address is changed while the server is asked
        fleet.update("lms", base_url="http://127.0.0.1:9")
        return "lmstudio", ""

    assert probes.recheck_kinds(fleet, detect=moved) == []
    (node,) = fleet.nodes()
    assert (node.kind, node.base_url, node.kind_rules) == ("openai-compat", "http://127.0.0.1:9", 0)

    # Re-detect (or an add) asks it under this version's rules while the
    # background check is asking: what the user's press read wins.
    fleet.update("lms", base_url=lms.url)

    def redetected(url, **_kw):
        fleet.update("lms", kind="openai-compat", kind_detected_at=5.0, kind_rules=KIND_RULES)
        return "lmstudio", ""

    assert probes.recheck_kinds(fleet, detect=redetected) == []
    (node,) = fleet.nodes()
    assert (node.kind, node.kind_detected_at) == ("openai-compat", 5.0)

    # A server that does not answer what it is (down, or it needs a key) is
    # left as it was, to be asked again at the next start.
    fleet.update("lms", kind_rules=0, kind_detected_at=0.0)
    for said in ("unknown", "not-a-kind"):
        assert probes.recheck_kinds(fleet, detect=lambda url, said=said, **kw: (said, "")) == []
        (node,) = fleet.nodes()
        assert (node.kind, node.kind_detected_at, node.kind_rules) == ("openai-compat", 0.0, 0)
        assert [n.id for n in probes.recheck_candidates(fleet)] == ["lms"]
    # One that answers as anything else keeps its kind and is asked once only.
    for said in ("ollama", "vllm", "litellm"):
        fleet.update("lms", kind_rules=0)
        assert probes.recheck_kinds(fleet, detect=lambda url, said=said, **kw: (said, "")) == []
        (node,) = fleet.nodes()
        assert (node.kind, node.kind_detected_at, node.kind_rules) == ("openai-compat", 0.0, KIND_RULES)
        assert probes.recheck_candidates(fleet) == []


@pytest.mark.parametrize("renamed", [False, True], ids=["as-set", "renamed"])
def test_the_custom_address_in_settings_is_left_to_settings(tmp_path, boxes, renamed):
    """Fourth review: the Settings custom address is not a server an older
    version saved. Asked in the background, an LM Studio there was written
    as LM Studio and saved into the list; pointed later at another server,
    it kept that kind and was never asked again. It is never asked, never
    written, never saved: its kind is the user's Re-detect's, as before."""
    from iron_jarvis.core.config import Config
    from iron_jarvis.fleet.registry import FleetRegistry

    lms = boxes("lmstudio")
    cfg = Config(home=tmp_path, project_root=tmp_path, custom_base_url=lms.url + "/v1")
    fleet = FleetRegistry(cfg, persist=lambda *a, **k: None)
    if renamed:  # a renamed slot is saved in the list, still as the slot's
        fleet.update("custom", label="Desk LM Studio")
    before = [(r.get("id"), r.get("kind"), r.get("source")) for r in list(cfg.fleet_nodes or [])]
    assert [n.id for n in fleet.nodes() if n.source == "config"] == ["custom"]
    assert probes.recheck_candidates(fleet) == []
    assert probes.recheck_kinds(fleet) == []
    assert lms.requests == []
    assert [(r.get("id"), r.get("kind"), r.get("source")) for r in list(cfg.fleet_nodes or [])] == before
    assert all(not r.get("kind_rules") for r in list(cfg.fleet_nodes or []))
    assert fleet.get("custom").kind == "unknown"


def test_the_daemon_asks_a_saved_server_again_when_it_starts(tmp_path, boxes, monkeypatch):
    """Nothing to press: the installed app, started after the update, asks."""
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.fleet.sampler import FleetSampler

    lms = boxes("lmstudio")
    app = create_app(str(tmp_path))
    fleet = app.state.platform.fleet
    # As an older version saved it, after any date this release could name.
    fleet.add(FleetNode(id="lms", label="LM Studio", base_url=lms.url, kind="openai-compat",
                        kind_detected_at=time.time()))

    async def _idle(self):
        return None

    monkeypatch.setattr(FleetSampler, "_sample_all_async", _idle)
    done = threading.Event()
    real = probes.recheck_kinds

    def spy(f, **kw):
        try:
            return real(f, **kw)
        finally:
            done.set()

    monkeypatch.setattr(probes, "recheck_kinds", spy)
    with TestClient(app):
        assert done.wait(30)
    assert fleet.get("lms").kind == "lmstudio"


# --------------------------------------------------------------------------- #
# C15 (review) one missed read keeps a running download listed, bounded
# --------------------------------------------------------------------------- #
async def test_a_computer_that_misses_a_read_keeps_its_rows_listed_for_a_few_reads(tmp_path, monkeypatch):
    from iron_jarvis.peers import library_door as LD

    d, _, _ = _wire(tmp_path, [], monkeypatch=monkeypatch)
    d.peer_libraries = {"p1": {"name": "desk", "manage": True,
                               "servers": [{"id": "box", "label": "desk · Ollama", "kind": "ollama", "downloads": True}]}}
    answers: list[Any] = [{"downloads": [{"id": "dl_1", "node_id": "box", "model": QWEN, "state": "downloading",
                                          "percent": 40, "unanswered": "from the desk"}]}]

    async def fake_ask(_d, t, method, path, **_kw):
        got = answers.pop(0) if answers else None
        if got is None:
            raise LD.PeerProblem("desk did not answer.", status=502, said=0)
        return got

    monkeypatch.setattr(LD, "_ask", fake_ask)
    (row,) = await LD.downloads(d)
    assert row["state"] == "downloading" and "unanswered" not in row  # only this computer says it
    for _ in range(LD.MISSES_KEPT):
        (row,) = await LD.downloads(d)
        assert row["percent"] == 40 and row["unanswered"] == LD.unanswered_words("desk")
    assert await LD.downloads(d) == []
    # Removing the pairing drops what was kept.
    answers.append({"downloads": [{"id": "dl_2", "node_id": "box", "model": QWEN, "state": "downloading"}]})
    assert len(await LD.downloads(d)) == 1
    LD.forget(d, "p1")
    assert getattr(d, "peer_download_rows", {}) == {}


# --------------------------------------------------------------------------- #
# C16 (second review) a computer that ANSWERED is never said not to have:
#     it said no (its rows go) or it did not send its list (its rows stay,
#     saying that). Through the REAL ``_ask``; the network is the stand-in.
# --------------------------------------------------------------------------- #
class _OnePeerStore:
    """The laptop's pairing with desk (its address and its token)."""

    peer = type("Peer", (), {"id": "p1", "name": "desk", "address": "http://192.168.1.20:8787"})()

    def list(self):
        return [self.peer]

    def out_token(self, peer) -> str:
        return "pairing-token-stand-in"


#: The desk's door's own 401 words (``peers/door.UNKNOWN_TOKEN``).
_UNKNOWN_TOKEN = "This computer does not know that token: it is not paired with the computer that sent it."


def _desk_answers(tmp_path, monkeypatch, answers: list[Any]):
    """A laptop whose desk lets it manage its models; each request to the desk
    takes the next of *answers*: ``(status, text)`` or ``"none"`` (nothing
    answered)."""
    from iron_jarvis.peers import library_door as LD
    from iron_jarvis.peers import link as LK
    from iron_jarvis.peers import store as PS

    d, _, _ = _wire(tmp_path, [], monkeypatch=monkeypatch)
    d.peer_libraries = {"p1": {"name": "desk", "manage": True,
                               "servers": [{"id": "box", "label": "desk · Ollama", "kind": "ollama", "downloads": True,
                                            "actions": {"load": True, "unload": True, "remove": True, "why": ""}}]}}
    monkeypatch.setattr(PS, "store_for", lambda platform: _OnePeerStore())
    monkeypatch.setattr(MR, "sync_later", lambda *a, **k: None)
    asked: list[str] = []

    async def fake_request(method, url, **_kw):
        asked.append(f"{method} {urlsplit(url).path}")
        got = answers.pop(0)
        if got == "none":
            raise LK.LinkFailed("The computer at http://192.168.1.20:8787 did not answer within 8 seconds.")
        return got

    monkeypatch.setattr(LK, "_request", fake_request)
    return d, LD, asked


_RUNNING = (200, json.dumps({"downloads": [{"id": "dl_1", "node_id": "box", "model": QWEN, "state": "downloading",
                                            "percent": 40}]}))


@pytest.mark.parametrize(
    ("answer", "kept"),
    [
        ("none", "unanswered"),
        ((403, json.dumps({"detail": "“See and manage my models” is off for laptop."})), "gone"),
        ((401, json.dumps({"detail": "That pairing is not known here."})), "gone"),
        ((404, "{}"), "gone"),
        ((500, "{}"), "unlisted"),
        ((429, json.dumps({"detail": "Too many requests; wait a moment."})), "unlisted"),
        ((200, "not an answer"), "unlisted"),
        ((403, json.dumps({"detail": "host not allowed"})), "unlisted"),
    ],
    ids=["no-answer", "403-switch-off", "401-pairing-gone", "404", "500", "429", "unreadable", "403-host-guard"],
)
async def test_a_computer_that_answered_is_never_said_not_to_have_answered(tmp_path, monkeypatch, answer, kept):
    d, LD, asked = _desk_answers(tmp_path, monkeypatch, [_RUNNING, answer, "none"])
    nid = MR.peer_node_id("p1", "box")
    reads: list[dict[str, str]] = [{}, {}, {}]
    (row,) = await LD.downloads(d, read=reads[0])
    assert row["state"] == "downloading" and row["percent"] == 40
    rows = await LD.downloads(d, read=reads[1])
    later = await LD.downloads(d, read=reads[2])  # and then nothing answers
    # Third review: the page is told what each read came to, by the server's id.
    came = {"unanswered": "unanswered", "gone": "refused", "unlisted": "unsent"}[kept]
    assert reads == [{nid: "answered"}, {nid: came}, {nid: "unanswered"}]
    if kept == "gone":
        # It said no: nothing is kept, and a later miss brings nothing back.
        assert rows == [] and later == []
    else:
        (row,) = rows
        words = LD.unanswered_words("desk") if kept == "unanswered" else LD.unlisted_words("desk")
        assert row["percent"] == 40 and row["unanswered"] == words
        if kept == "unlisted":
            assert "did not answer" not in row["unanswered"]
        (row,) = later
        assert row["unanswered"] == LD.unanswered_words("desk")
    assert asked == [f"GET {LD.DOWNLOADS_PATH}"] * 3


def test_what_a_downloads_read_came_to_is_told_by_what_the_computer_answered():
    """Fourth review: a request that never left this computer (the pairing
    is gone, or its token is lost here) tells the page so: its card says the
    computer is no longer paired, never that it cannot see it "just now"."""
    from iron_jarvis.peers import library_door as LD

    assert [LD._why_not_read(s) for s in (0, None, 401, 403, 404, 500, 429)] == [
        "unanswered", "unpaired", "refused", "refused", "refused", "unsent", "unsent"]


@pytest.mark.parametrize(
    ("answer", "unreached"),
    [("none", True), ((403, json.dumps({"detail": "Switched off here."})), False),
     ((401, "{}"), False), ((500, "{}"), False), ((200, "not an answer"), False)],
    ids=["no-answer", "403", "401", "500", "unreadable"],
)
async def test_the_library_says_did_not_answer_only_when_nothing_answered(tmp_path, monkeypatch, answer, unreached):
    d, LD, asked = _desk_answers(tmp_path, monkeypatch, [answer])
    nid = MR.peer_node_id("p1", "box")
    view = await LD.view(d, nid, "")
    assert asked == [f"GET {LD.LIBRARY_PATH}/box"]
    assert view["summary"].startswith("Free space: not known. ")
    assert ("did not answer just now" in view["summary"]) is unreached
    assert not any(view["server"]["actions"][a] for a in L.ACTIONS)


# --------------------------------------------------------------------------- #
# C17 (second review) chat never picks a paired computer's server by itself
# --------------------------------------------------------------------------- #
def _laptop_with_no_server(tmp_path, monkeypatch):
    """A laptop with no model server of its own (Ollama not seen here) and a
    desk that lets it manage its models. Every request to the desk is
    recorded and answered as the desk would."""
    from iron_jarvis.peers import library_door as LD

    d, _, _ = _wire(tmp_path, [], monkeypatch=monkeypatch)
    monkeypatch.setattr(L, "_ollama_seen_here", lambda: False)
    d.peer_libraries = {"p1": {"name": "desk", "manage": True,
                               "servers": [{"id": "box", "label": "desk · Ollama", "kind": "ollama", "downloads": True,
                                            "actions": {"load": True, "unload": True, "remove": True, "why": ""}}]}}
    sent: list[str] = []

    async def fake_ask(_d, t, method, path, **_kw):
        sent.append(f"{method} {path} → {t.computer}")
        return {"words": "done there", "loaded": True, "unloaded": True, "removed": True, "model": QWEN,
                "card_words": "Downloads qwen3:8b.", "download": {"id": "dl_1", "node_id": "box", "model": QWEN,
                                                                   "name": "Qwen3 8B", "state": "downloading"},
                "preview": {"name": "Qwen3 8B", "model": QWEN}}

    monkeypatch.setattr(LD, "_ask", fake_ask)
    return d, sent


async def test_with_no_server_named_chat_never_picks_a_paired_computers_server(tmp_path, monkeypatch):
    """Every chat tool that picks a server (the reader, Download's card and
    its start, Load, Unload, Remove's card and its removal, Try): with no
    server named and none on this PC, each refuses in words naming desk's,
    and nothing is sent to the desk. Named, each reaches it."""
    import types as _types

    d, sent = _laptop_with_no_server(tmp_path, monkeypatch)
    assert L.targets(d) == [] and [t.label for t in L.targets(d, paired=True)] == ["desk · Ollama"]
    monkeypatch.setattr(LT, "_d", lambda platform: d)
    monkeypatch.setattr(L, "announce", lambda *a, **k: asyncio.sleep(0))
    ctx = _types.SimpleNamespace(thread_id="t1")
    refused = LT.NONE_HERE_WORDS.format(names="“desk · Ollama”")

    async def every_door(server: str) -> list[tuple[str, str]]:
        args = {"model": QWEN, "model_server": server}
        out: list[tuple[str, str]] = []
        res = await LT.ModelLibraryTool(None).execute({"model_server": server}, ctx)
        out.append(("reader", res.error if not res.ok else "ok"))
        check = await LT.ModelDownloadTool(None).spend_check(args, ctx)
        out.append(("download card", check.words))
        res = await LT.ModelDownloadTool(None).execute(args, ctx)
        out.append(("download", res.error if not res.ok else "ok"))
        for tool in (LT.ModelLoadTool(None), LT.ModelUnloadTool(None)):
            res = await tool.execute(args, ctx)
            out.append((tool.name, res.error if not res.ok else "ok"))
        check = await LT.ModelRemoveTool(None).spend_check(args, ctx)
        out.append(("remove card", check.words))
        res = await LT.ModelRemoveTool(None).execute(args, ctx)
        out.append(("remove", res.error if not res.ok else "ok"))
        res = await LT.ModelTryTool(None).execute(args, ctx)
        out.append(("try", res.error if not res.ok else "ok"))
        return out

    for door, said in await every_door(""):
        assert refused in said, door
    assert sent == []
    # Named, the same doors reach the desk (Try only for a server the model
    # menu lists: desk's is not, so it says that instead).
    for door, said in await every_door("desk"):
        assert refused not in said, door
    assert {s.split(" → ")[1] for s in sent} == {"desk"}
    assert any(s.endswith("/load → desk") for s in sent) and any(s.endswith("/remove → desk") for s in sent)


# --------------------------------------------------------------------------- #
# C18 (fourth review) the downloads list names EVERY pairing with what is
#     known of it, so chat's card never says "asked again" of a computer
#     nothing asks: one that said no (named so, never asked again by a
#     read), a pairing that went (not named: the card says no longer
#     paired), one not heard from since this computer started (asked again
#     by the next read, at most every RETRY_S, and its downloads at once).
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("how", ["switch-off", "desk-removes", "laptop-removes"])
async def test_a_desk_that_said_no_is_named_so_and_never_asked_by_a_read(
    tmp_path, lan, boxes, monkeypatch, how  # noqa: F811
):
    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    box.mode = "hold"
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    pid = _peer_id(a)
    nid = MR.peer_node_id(pid, "box")
    r = await ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN})
    assert r.status_code == 200, r.text
    assert await asyncio.to_thread(box.pull_started.wait, 10)
    listed = (await ca.get("/fleet/downloads")).json()
    assert listed["paired"] == {pid: "answered"} and listed["read"] == {nid: "answered"}
    await _withdraw(how, ca, cb)
    await R.drain_tells()
    await MR.drain_syncs()
    net = a.state.test_net
    for _ in range(3):
        before = len(net.calls)
        listed = (await ca.get("/fleet/downloads")).json()
        # It said no: named so. The pairing went: not named (gone).
        assert listed["paired"] == ({pid: "refused"} if how == "switch-off" else {})
        assert listed["read"] == {} and listed["downloads"] == []
        assert [c["url"] for c in net.calls[before:] if B_HOST in c["url"]] == []


async def test_a_desk_not_heard_from_since_this_computer_started_is_asked_again_by_a_read(
    tmp_path, lan, boxes, monkeypatch  # noqa: F811
):
    from iron_jarvis.peers import library_door as LD

    _desk_numbers(monkeypatch)
    box = boxes("ollama")
    box.mode = "hold"
    a, b, ca, cb = await _pair_up(tmp_path, lan, box, manage=True)
    pid = _peer_id(a)
    nid = MR.peer_node_id(pid, "box")
    r = await ca.post(f"/fleet/nodes/{nid}/models/download", json={"model": QWEN})
    assert r.status_code == 200, r.text
    assert await asyncio.to_thread(box.pull_started.wait, 10)
    # As after a restart whose start-up ask missed the desk (Wi-Fi still
    # coming back): this computer holds nothing of its library (memory only).
    d = a.state.d
    d.peer_libraries, d.peer_download_rows, d.peer_library_marks = {}, {}, {}
    clock = [1000.0]
    monkeypatch.setattr(LD, "_now", lambda: clock[0])
    net = a.state.test_net
    net.down.add(B_HOST)

    def asked(since: int, path: str) -> int:
        return len([c for c in net.calls[since:] if urlsplit(c["url"]).path == path])

    before = len(net.calls)
    listed = (await ca.get("/fleet/downloads")).json()
    assert listed["paired"] == {pid: "unanswered"} and listed["downloads"] == []
    assert asked(before, LD.HARDWARE_PATH) == 1
    # Read again sooner (the Models tab and a card, say): asked once in that time.
    clock[0] += LD.RETRY_S - 1
    before = len(net.calls)
    assert (await ca.get("/fleet/downloads")).json()["paired"] == {pid: "unanswered"}
    assert asked(before, LD.HARDWARE_PATH) == 0
    # The desk answers again: the next read asks it, then its downloads, and
    # the download still running there is listed again. No Check pressed.
    net.down.discard(B_HOST)
    clock[0] += 1
    before = len(net.calls)
    listed = (await ca.get("/fleet/downloads")).json()
    assert asked(before, LD.HARDWARE_PATH) == 1 and asked(before, LD.DOWNLOADS_PATH) == 1
    assert listed["paired"] == {pid: "answered"} and listed["read"] == {nid: "answered"}
    (row,) = [x for x in listed["downloads"] if x["node_id"] == nid]
    assert row["state"] == "downloading" and row["asked_by"] == "laptop" and row["can_cancel"] is True
    assert (await ca.post(f"/fleet/downloads/{row['id']}/cancel")).status_code == 200


@pytest.mark.parametrize(
    ("answer", "came"),
    [
        ("none", "unanswered"),
        ((403, json.dumps({"detail": "“See and manage my models” is off for laptop."})), "refused"),
        ((401, json.dumps({"detail": _UNKNOWN_TOKEN})), "refused"),
        ((401, json.dumps({"detail": "missing or invalid token"})), "refused"),
        ((404, "{}"), "refused"),
        ((500, "{}"), "unsent"),
        ((403, json.dumps({"detail": "host not allowed"})), "unsent"),
        ("no-token", "unpaired"),
    ],
    ids=["no-answer", "403-switch-off", "401-pairing-gone-there", "401-older-desk", "404", "500", "403-host-guard",
         "token-lost-here"],
)
async def test_a_desk_whose_library_is_not_held_is_named_by_its_last_ask(tmp_path, monkeypatch, answer, came):
    """Through the real ``refresh`` and ``_ask``: a desk this computer holds
    no library of is named by what its last ask came to; one that said no, or
    that this computer cannot ask, is never asked again by a read."""
    d, LD, asked = _desk_answers(tmp_path, monkeypatch, [answer] * 3)
    if answer == "no-token":
        monkeypatch.setattr(_OnePeerStore, "out_token", lambda self, peer: "")
    d.peer_libraries = {}
    clock = [50.0]
    monkeypatch.setattr(LD, "_now", lambda: clock[0])
    for n in range(3):
        rows, read, paired = await LD.downloads_read(d)
        assert (rows, read, paired) == ([], {}, {"p1": came})
        clock[0] += LD.RETRY_S
    once = [f"GET {LD.HARDWARE_PATH}"] if answer != "no-token" else []
    assert asked == (once if came in ("refused", "unpaired") else once * 3)


async def test_a_pairing_whose_state_could_not_be_placed_is_still_named(tmp_path, monkeypatch):
    """`paired` names EVERY pairing by its id, one whose state is "" too: the
    card takes a pairing it does not name as gone. "" comes from a pairing
    store that could not be read, and from two reads at once just after a
    start (the second finds the first's ask under way)."""
    from iron_jarvis.peers import link as LK

    d, LD, asked = _desk_answers(tmp_path, monkeypatch, [])
    d.peer_libraries = {}

    def unreadable(self, peer):
        raise OSError("the pairing store could not be read")

    with monkeypatch.context() as m:
        m.setattr(_OnePeerStore, "out_token", unreadable)
        rows, read, paired = await LD.downloads_read(d)
    assert (rows, read, paired) == ([], {}, {"p1": ""}) and asked == []

    d.peer_libraries, d.peer_library_marks = {}, {}
    gate, reached = asyncio.Event(), asyncio.Event()
    desk_server = {"id": "box", "label": "desk · Ollama", "kind": "ollama", "downloads": True,
                   "actions": {"load": True, "unload": True, "remove": True, "why": ""}}

    async def slow(method, url, **_kw):
        path = urlsplit(url).path
        asked.append(f"{method} {path}")
        if path == LD.HARDWARE_PATH:
            reached.set()
            await gate.wait()
            return 200, json.dumps({"servers": [desk_server]})
        return 200, json.dumps({"downloads": []})

    monkeypatch.setattr(LK, "_request", slow)
    first = asyncio.create_task(LD.downloads_read(d))
    await asyncio.wait_for(reached.wait(), 10)
    rows, read, paired = await LD.downloads_read(d)
    assert (rows, read, paired) == ([], {}, {"p1": ""})
    gate.set()
    rows, read, paired = await asyncio.wait_for(first, 10)
    assert paired == {"p1": "answered"} and asked == [f"GET {LD.HARDWARE_PATH}", f"GET {LD.DOWNLOADS_PATH}"]


# --------------------------------------------------------------------------- #
# C19 (fifth review) a paired computer's "See and manage my models" is said to
#     be OFF only when that computer said so (a 403); every other state is
#     said as what it is, in the library's line, each server's why, and chat
# --------------------------------------------------------------------------- #
#: How "See and manage my models" is said to be off (``library.manage_off_words``).
_OFF = "is off for this computer"

def _pairing_token(app) -> str:
    """The token this computer sends its one pairing (as ``refresh`` does)."""
    return app.state.platform.secrets.get(S.store_for(app.state.platform).list()[0].out_secret)


def test_a_refusal_is_read_by_what_it_said_not_by_its_status_alone():
    """Sixth review: ONLY the door's own 401 says the desk forgot this
    pairing; every other 401 (an Iron Jarvis older than 43-c: its install
    token guard, with or without an install token, or no words) is older;
    a 403 from the desk's host guard says nothing of the switch."""
    from iron_jarvis.daemon import auth
    from iron_jarvis.peers import door
    from iron_jarvis.peers import library_door as LD

    assert door.UNKNOWN_TOKEN == _UNKNOWN_TOKEN
    cases = [
        (401, door.UNKNOWN_TOKEN, L.MANAGE_FORGOT),
        (401, "missing or invalid token", L.MANAGE_OLDER),
        (401, auth.NO_TOKEN_FROM_NETWORK, L.MANAGE_OLDER),
        (401, "", L.MANAGE_OLDER),
        (404, "Not Found", L.MANAGE_OLDER),
        (403, "“See and manage my models” is off for laptop.", L.MANAGE_OFF),
        (403, "", L.MANAGE_OFF),
        (403, "host not allowed", ""),
        (403, "address not allowed", ""),
        (500, "It failed.", ""),
    ]
    assert [LD.refused_state(s, w) for s, w, _ in cases] == [want for _, _, want in cases]
    # Read from the answer unmasked: the mask for showing turns the door's own
    # words into others ("that token: ***"), which would read as older.
    from iron_jarvis.peers import link as LK

    answer = json.dumps({"detail": door.UNKNOWN_TOKEN})
    assert LK._detail(answer) != door.UNKNOWN_TOKEN
    assert LD.refused_state(401, LD.said_words(answer)) == L.MANAGE_FORGOT
    # The two guard words are the desk's own (auth.HostOriginGuardMiddleware).
    from pathlib import Path

    src = (Path(auth.__file__)).read_text(encoding="utf-8")
    for words in LD.NOT_THE_SWITCH:
        assert f'"{words}")' in src, words
    assert LD._why_not_read(403, "host not allowed") == "unsent"
    assert LD._why_not_read(403, "address not allowed") == "unsent"
    assert LD._why_not_read(403, "“See and manage my models” is off for laptop.") == "refused"


def _desk_door(net, *, status: "int | None" = None, wrong_token: bool = False, detail: str = "") -> None:
    """The desk's library door as this computer meets it: no such door
    (404), one that fails (500), a 403 with *detail* (its host guard), or a
    request whose token the desk does not know (its REAL door then answers
    401)."""
    import httpx

    from iron_jarvis.peers import library_door as LD

    real = net.handle_async_request

    async def handle(request):
        if urlsplit(str(request.url)).path == LD.HARDWARE_PATH:
            if status is not None:
                net.calls.append({"method": request.method, "url": str(request.url), "auth": ""})
                return httpx.Response(status, json={"detail": detail or ("Not Found" if status == 404 else "It failed.")})
            if wrong_token:
                request.headers["authorization"] = "Bearer not-a-pairing-here"
        return await real(request)

    net.handle_async_request = handle


@pytest.mark.parametrize("case", ["not-asked", "no-answer", "500", "401", "404", "403", "older-401", "403-host"])
async def test_see_and_manage_is_said_off_only_when_that_computer_said_so(
    tmp_path, lan, boxes, monkeypatch, case  # noqa: F811
):
    """Through the real pair: desk lets the laptop use AND see and manage its
    models; then the laptop restarts (it holds nothing of desk's library) and
    its next ask comes to *case*. The library's line, the "Use my models"
    server's why, and chat's download, its card and the reader say what is
    known: "is off ... switch it on there" ONLY after desk answered 403.

    Sixth review: ``older-401`` is the desk running an Iron Jarvis from
    before 43-c, whose install token guard does not know this door (its
    exemption list without it, the install token set as the packaged app
    has): it answers 401 "missing or invalid token", which is never "no
    longer knows this pairing ... pair it again" (that same pairing still
    carries "Use my models"). ``403-host`` is the desk's host guard, never
    "is off"."""
    import types as _types

    from iron_jarvis.peers import library_door as LD

    _desk_numbers(monkeypatch)
    a, b, ca, cb = await _pair_up(tmp_path, lan, boxes("ollama"), manage=True, use=True)
    pid = _peer_id(a)
    servers = (await ca.get("/fleet/library")).json()["servers"]
    assert {(s["computer"], s["manage"]) for s in servers if s["computer"]} == {("desk", True), ("desk", False)}
    (shared,) = [s["id"] for s in servers if s["computer"] == "desk" and s["manage"] is False]
    d = a.state.d
    d.peer_libraries, d.peer_download_rows, d.peer_library_marks = {}, {}, {}
    net = a.state.test_net
    came = {"not-asked": None, "no-answer": "unanswered", "500": "unsent", "401": "refused", "404": "refused",
            "403": "refused", "older-401": "refused", "403-host": "unsent"}[case]
    if case == "no-answer":
        net.down.add(B_HOST)
    elif case in ("500", "404"):
        _desk_door(net, status=int(case))
    elif case == "401":
        _desk_door(net, wrong_token=True)
    elif case == "older-401":
        from iron_jarvis.daemon import auth as _auth

        monkeypatch.setattr(_auth, "peer_library_method", lambda path: "")
        r = await ca.get(f"http://{B_HOST}{LD.HARDWARE_PATH}",
                         headers={"Authorization": f"Bearer {_pairing_token(a)}"})
        assert (r.status_code, r.json()["detail"]) == (401, "missing or invalid token"), r.text
    elif case == "403-host":
        _desk_door(net, status=403, detail="host not allowed")
    elif case == "403":
        r = await cb.patch("/peers/laptop/allows", json={"may_manage_models": False})
        assert r.status_code == 200, r.text
        await R.drain_tells()
        await MR.drain_syncs()
    if came is not None:
        listed = (await ca.get("/fleet/downloads")).json()
        assert listed["paired"] == {pid: came}
    why = {"not-asked": L.not_known_words, "no-answer": L.not_known_words, "500": L.not_known_words,
           "401": L.forgot_words, "404": L.older_words, "403": L.manage_off_words, "older-401": L.older_words,
           "403-host": L.not_known_words}[case]("desk")
    servers = (await ca.get("/fleet/library")).json()["servers"]
    assert [s["id"] for s in servers if s["computer"]] == [shared]
    view = (await ca.get("/fleet/library", params={"node": shared})).json()
    assert view["server"]["download_why"] == why and view["server"]["actions"]["why"] == why
    if case == "403":
        assert view["summary"] == L.paired_off_words("desk", "laptop")
    else:
        assert view["summary"] == "Free space: not known. " + why
    # Chat: the download, its card, the reader (last: it reads the downloads).
    monkeypatch.setattr(LT, "_d", lambda platform: d)
    ctx = _types.SimpleNamespace(thread_id="t1")
    args = {"model": QWEN, "model_server": "desk"}
    before = len(net.calls)
    res = await LT.ModelDownloadTool(None).execute(args, ctx)
    assert not res.ok and res.error == why
    check = await LT.ModelDownloadTool(None).spend_check(args, ctx)
    assert why in check.words
    assert [c for c in net.calls[before:] if "/peer/v1/library" in c["url"]] == []
    res = await LT.ModelLibraryTool(None).execute({"model_server": "desk"}, ctx)
    assert res.ok and view["summary"] in res.output
    for words in (view["summary"], why, res.output, check.words):
        assert (_OFF in words) is (case == "403"), (case, words)
        # Sixth review: "no longer knows ... pair it again" ONLY of the
        # desk's own door turning away a token it does not know.
        assert ("no longer knows" in words) is (case == "401"), (case, words)
        assert ("pair it again" in words) is (case == "401"), (case, words)
    assert ("switch it on there" in view["summary"]) is (case == "403")
    assert "switch it on there" not in why and "switch it on there" not in check.words


async def test_every_held_library_is_asked_and_a_row_keeps_its_own_servers_id(tmp_path, monkeypatch):
    """A desk whose servers here do not download (LM Studio only), or whose
    library lists none, is still asked for its downloads (a card's download
    may be on a server it no longer lists); a row on a server this copy of
    its library does not list keeps that server's own id, never another's."""
    from iron_jarvis.peers import library_door as LD

    d, _, _ = _wire(tmp_path, [], monkeypatch=monkeypatch)
    d.peer_libraries = {"p1": {"name": "desk", "manage": True,
                               "servers": [{"id": "lms", "label": "desk · LM Studio", "kind": "lmstudio"}]}}
    asked: list[tuple[str, str]] = []

    async def fake_ask(_d, t, method, path, **_kw):
        asked.append((t.computer, path))
        return {"downloads": [{"id": "dl_9", "node_id": "box2", "model": QWEN, "state": "downloading"}]}

    monkeypatch.setattr(LD, "_ask", fake_ask)
    nid = MR.peer_node_id("p1", "box2")
    for servers, named in (([{"id": "lms", "label": "desk · LM Studio", "kind": "lmstudio"}],
                            {MR.peer_node_id("p1", "lms"): "answered"}), ([], {})):
        d.peer_libraries["p1"]["servers"] = servers
        asked.clear()
        read: dict[str, str] = {}
        (row,) = await LD.downloads(d, read=read)
        assert asked == [("desk", LD.DOWNLOADS_PATH)]
        assert (row["id"], row["node_id"], row["server"]) == (f"{nid}~dl_9", nid, "desk · box2")
        assert read == named


def test_a_paired_computer_is_asked_again_sooner_than_chats_card_reads():
    """The card's 'asked again every 30 seconds' is true only while a read
    every NOT_READ_POLL_MS finds the computer asked since the last one."""
    import re
    from pathlib import Path

    from iron_jarvis.peers import library_door as LD

    src = (Path(__file__).resolve().parents[1] / "dashboard" / "lib" / "modelLibrary.ts").read_text(encoding="utf-8")
    (ms,) = re.findall(r"export const NOT_READ_POLL_MS = ([\d_]+);", src.replace("\r\n", "\n"))
    assert 0 < LD.RETRY_S < int(ms.replace("_", "")) / 1000


async def test_chats_download_card_names_the_pairing_it_runs_through(tmp_path, monkeypatch):
    """Whatever happens later (the desk says no, the pairing goes, this
    computer restarts), the card knows which pairing to look up."""
    import types as _types

    from iron_jarvis.daemon.chat_turn import config_cards_from_result

    d, sent = _laptop_with_no_server(tmp_path, monkeypatch)
    monkeypatch.setattr(LT, "_d", lambda platform: d)
    res = await LT.ModelDownloadTool(None).execute({"model": QWEN, "model_server": "desk"},
                                                   _types.SimpleNamespace(thread_id="t1"))
    assert res.ok, res.error
    assert res.data["model_download"]["pairing"] == "p1"
    (card,) = config_cards_from_result("model_download", res)
    assert card["pairing"] == "p1" and card["id"] == f"{MR.peer_node_id('p1', 'box')}~dl_1"
