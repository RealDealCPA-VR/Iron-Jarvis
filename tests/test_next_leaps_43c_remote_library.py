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
from iron_jarvis.fleet.models import FleetNode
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
    assert {t.id for t in L.targets(d)} == {"box", "lan", studio}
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
    rows = (await ca.get("/fleet/downloads")).json()["downloads"]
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
