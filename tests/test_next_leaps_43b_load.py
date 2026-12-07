"""Next leaps 43-b (R3.29): Load, Unload and Remove in the model library, and
the room a loaded model has, written for you.

Every request goes to ONE stand-in Ollama on its own port (127.0.0.1, an
ephemeral port): ``/api/tags``, ``/api/ps``, ``/api/generate`` (a load or an
unload), ``/api/delete`` and a ``/api/pull`` that can be held open. It
behaves as Ollama does: a load with no size of its own gets the server's own
size (``auto_ctx``), and a loaded model's memory is its weights plus the
room. No test touches the owner's Ollama, a registry or Hugging Face (the
suite's conftest keeps them out of reach). A wait is a join or an Event,
never a sleep.
"""

from __future__ import annotations

import asyncio
import json
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from iron_jarvis.core.config import Config
from iron_jarvis.core.db import init_db, make_engine
from iron_jarvis.core.events import EventBus, EventType
from iron_jarvis.daemon.routes import fleet as fleet_routes
from iron_jarvis.fleet import hardware as HW
from iron_jarvis.fleet import library as L
from iron_jarvis.fleet import pulls as P
from iron_jarvis.fleet.models import FleetNode
from iron_jarvis.settings import records_library as LT

GB = 1_000_000_000
GIB = 1024**3
#: qwen3:8b's download size, as Ollama lists it.
QWEN = "qwen3:8b"
QWEN_SIZE = 5_200_000_000
#: The stand-in's memory for one token of room (bytes).
KV_PER_TOKEN = 144 * 1024


class Ollama:
    """A stand-in Ollama: what is installed, what is loaded (with the room it
    was given), and every request it received."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.installed: dict[str, int] = {f"{QWEN}": QWEN_SIZE, "llama3.2:latest": 2_019_000_000}
        self.loaded: dict[str, int] = {}
        #: The room Ollama gives a model loaded with no size of its own.
        self.auto_ctx = 32768
        #: "ok" | "sticky" (an unload it takes but does not do) | "slow" (an
        #: unload it does after it answers, as Ollama's scheduler does: the
        #: next /api/ps still lists the model, the one after does not) |
        #: "no_context" (an older Ollama that does not report context_length) |
        #: "unlisted" (a load it answers but does not list as loaded)
        self.mode = "ok"
        self.stopping: set[str] = set()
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
                if path == "/api/tags":
                    return self._json(200, {"models": [{"name": n, "size": s} for n, s in outer.installed.items()]})
                if path == "/api/ps":
                    rows = []
                    for n, ctx in outer.loaded.items():
                        row = {"name": n, "model": n, "size": outer.installed[n] + ctx * KV_PER_TOKEN, "size_vram": 0}
                        if outer.mode != "no_context":
                            row["context_length"] = ctx
                        rows.append(row)
                    for n in list(outer.stopping):  # "Stopping...": gone after this read
                        outer.loaded.pop(n, None)
                    outer.stopping.clear()
                    return self._json(200, {"models": rows})
                return self._json(404, {})

            def do_POST(self) -> None:  # noqa: N802
                body = self._body()
                path = urlsplit(self.path).path
                if path == "/api/generate":
                    name = body.get("model")
                    if name not in outer.installed:
                        return self._json(404, {"error": f"model '{name}' not found"})
                    if body.get("keep_alive") == 0:
                        if outer.mode == "slow":
                            outer.stopping.add(name)
                        elif outer.mode != "sticky":
                            outer.loaded.pop(name, None)
                        return self._json(200, {"model": name, "done": True, "done_reason": "unload"})
                    ctx = (body.get("options") or {}).get("num_ctx") or outer.auto_ctx
                    if outer.mode != "unlisted":
                        outer.loaded[name] = ctx
                    return self._json(200, {"model": name, "done": True, "done_reason": "load"})
                if path == "/api/pull":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.end_headers()
                    try:
                        self.wfile.write(b'{"status":"pulling manifest"}\n')
                        self.wfile.flush()
                        outer.pull_started.set()
                        outer.release.wait(10)
                    except OSError:
                        pass
                    return None
                return self._json(404, {})

            def do_DELETE(self) -> None:  # noqa: N802
                body = self._body()
                name = body.get("model") or body.get("name")
                if name not in outer.installed:
                    return self._json(404, {"error": f"model '{name}' not found"})
                outer.installed.pop(name)
                outer.loaded.pop(name, None)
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
def ollama():
    s = Ollama()
    yield s
    s.close()


class _Registry:
    def __init__(self, nodes: list[FleetNode]) -> None:
        self._nodes = {n.id: n for n in nodes}

    def nodes(self) -> list[FleetNode]:
        return list(self._nodes.values())

    def get(self, node_id: str):
        return self._nodes.get(node_id)

    def headers_for(self, node) -> dict[str, str]:
        return {}


#: A PC sold as 64 GB with 40 GB free.
HW64 = HW.Hardware(total_ram=int(64 * GIB * 0.995), free_ram=40 * GIB, gpus=None, model_dir="C:/models",
                   model_disk_free=412 * GIB, model_disk_total=1000 * GIB)


def _wire(tmp_path, nodes, *, hw: HW.Hardware = HW64, monkeypatch=None, persist=False):
    engine = make_engine(tmp_path / "ij.db")
    init_db(engine)  # the settings writer journals each change (Undo)
    bus = EventBus()
    if persist:
        from iron_jarvis.core.db import persist_event

        bus.add_handler(lambda ev: persist_event(engine, ev))
    seen: list[tuple[str, dict[str, Any]]] = []
    real = bus.publish

    async def spy(etype, payload=None, session_id=None, **kw):
        seen.append((str(etype), dict(payload or {})))
        return await real(etype, payload, session_id=session_id, **kw)

    bus.publish = spy  # type: ignore[method-assign]
    platform = types.SimpleNamespace(
        engine=engine, event_bus=bus, config=Config(home=tmp_path, project_root=tmp_path), providers=None,
    )
    d = types.SimpleNamespace(platform=platform, fleet=_Registry(list(nodes)), fleet_sampler=None,
                              _persist_config=lambda keys: None)
    platform._model_pulls = P.PullManager(engine, bus, places=P._places_of(d))
    if monkeypatch is not None:
        monkeypatch.setattr(L, "hardware_for", lambda target, force=False: hw if target.this_pc else HW.NOT_KNOWN)
    app = FastAPI()
    fleet_routes.register(app, d)
    return d, app, seen


def _box(url: str, kind: str = "ollama", node_id: str = "box") -> FleetNode:
    return FleetNode(id=node_id, label="Ollama box", base_url=url, kind=kind)


def _writes(d) -> list[Any]:
    """Every settings-writer apply, from here on (a spy on THE writer)."""
    from iron_jarvis.daemon.routes.settings import config_writer

    w = config_writer(d)
    calls: list[Any] = []
    real = w.apply

    def spy(values, **kw):
        out = real(values, **kw)
        calls.append((dict(values), kw, out))
        return out

    w.apply = spy  # type: ignore[method-assign]
    return calls


# --------------------------------------------------------------------------- #
# 1. the room: chosen from free memory, in steps of 8k, at most the model's own
# --------------------------------------------------------------------------- #
def test_the_room_is_chosen_from_free_memory_in_steps_of_8k():
    per = 128 * 1024  # 128 KiB a token
    # 10 GiB free, 5 GiB of weights: 5 GiB of room = 40,960 tokens = five 8k steps.
    assert L.choose_context(10 * GIB, 5 * GIB, per, 131072) == 40960
    # The model's own limit caps it.
    assert L.choose_context(100 * GIB, 5 * GIB, per, 32768) == 32768
    # A step only when a whole one fits: 7,000 tokens of room is none.
    assert L.choose_context(5 * GIB + 7000 * per, 5 * GIB, per, 131072) is None
    # Weights alone do not fit: none.
    assert L.choose_context(4 * GIB, 5 * GIB, per, 131072) is None
    # Anything not known is not guessed.
    for args in ((None, 5 * GIB, per, 8192), (10 * GIB, None, per, 8192), (10 * GIB, 1, 0, 8192),
                 (10 * GIB, 1, per, None)):
        assert L.choose_context(*args) is None
    assert L.pages_words(32768) == "Holds about 39 pages at once"
    assert L.pages_words(None) == "" and L.step_words(32768) == "32k"


# --------------------------------------------------------------------------- #
# 2. Load: as chats will use it, the room read back and written once
# --------------------------------------------------------------------------- #
def test_load_reads_back_the_room_and_writes_it_once(tmp_path, ollama, monkeypatch):
    from iron_jarvis.daemon.chat_turn import _ladder_window_source

    d, app, seen = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    writes = _writes(d)
    with TestClient(app) as c:
        r = c.post("/fleet/nodes/box/models/load", json={"model": "Qwen3 8B"})
        assert r.status_code == 200, r.text
        out = r.json()
        # Loaded exactly as a chat will use it: no size of its own (Ollama's
        # OpenAI address cannot send one, so a size chosen here would be
        # loaded again at Ollama's own size by the first chat), kept until
        # Unload.
        (gen,) = ollama.calls("POST", "/api/generate")
        assert gen["body"] == {"model": QWEN, "keep_alive": -1}
        assert out["loaded"] is True and out["context"] == 32768 and out["pinned"] is True
        assert "Loaded Qwen3 8B on Ollama box." in out["words"]
        assert "Holds about 39 pages at once (32k)" in out["words"] and out["advice"] == ""
        # Written once, through the settings writer, journaled (Undo).
        assert len(writes) == 1 and writes[0][1]["actor"] == "model_library" and writes[0][2].action_id
        wins = d.platform.config.model_context_windows
        assert wins == {"fleet-box::qwen3:8b": 32768}
        # Chat plans against it.
        assert _ladder_window_source(d, "fleet-box", QWEN) == (32768, "pin")
        # Load again: kept loaded, nothing written twice.
        again = c.post("/fleet/nodes/box/models/load", json={"model": QWEN}).json()
        assert again["pinned"] is False and again["already"] is True and len(writes) == 1
        assert "was already loaded" in again["words"]
    assert [e for e in seen if e[0] == EventType.MODEL_LOADED][0][1] == {
        "node_id": "box", "server": "Ollama box", "model": QWEN, "name": "Qwen3 8B", "context": 32768, "by": "page",
    }


def test_a_room_the_server_does_not_report_is_not_known_and_nothing_is_written(tmp_path, ollama, monkeypatch):
    ollama.mode = "no_context"
    d, *_ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    writes = _writes(d)
    out = L.load(d, "box", QWEN)
    assert out["loaded"] is True and out["context"] is None and out["pinned"] is False
    assert "did not say how much it holds" in out["words"] and writes == []


def test_a_model_that_needs_more_than_was_free_says_so_and_names_what_fits(tmp_path, ollama, monkeypatch):
    # 12 GiB free; the stand-in gives 32k of room at 144 KiB a token (4.5 GiB)
    # on 5.2 GB of weights: about 9.3 GiB... so make the room bigger than free.
    ollama.auto_ctx = 65536  # 9 GiB of room
    small = HW.Hardware(total_ram=16 * GIB, free_ram=10 * GIB, gpus=None, model_dir="C:/m",
                        model_disk_free=100 * GIB, model_disk_total=500 * GIB)
    d, *_ = _wire(tmp_path, [_box(ollama.url)], hw=small, monkeypatch=monkeypatch)
    out = L.load(d, "box", QWEN)
    used = QWEN_SIZE + 65536 * KV_PER_TOKEN
    fit = L.choose_context(10 * GIB, QWEN_SIZE, (used - QWEN_SIZE) / 65536, 65536)
    assert fit == 32768
    assert f"uses {L.fmt_room(used)} and this PC had 10 GB free" in out["advice"]
    assert "Holds about 39 pages at once (32k) would fit." in out["advice"]
    assert "Context length" in out["advice"] and out["advice"] in out["words"]
    assert "then press Load again" in out["advice"]
    # It still loaded, and the window written is the room it REALLY has.
    assert d.platform.config.model_context_windows["fleet-box::qwen3:8b"] == 65536


class _Sampler:
    """The sampler's last snapshot of each node: what the Model servers page's
    own probe read (``probes.probe_node`` against the stand-in)."""

    def __init__(self) -> None:
        self.snaps: dict[str, Any] = {}

    def read(self, node: FleetNode) -> None:
        from iron_jarvis.fleet import probes

        self.snaps[node.id], _ = probes.probe_node(node)

    def latest(self, node_id: str):
        return self.snaps.get(node_id)


def test_a_window_load_wrote_yields_when_the_server_reports_another_room(tmp_path, ollama, monkeypatch):
    # A 16 GB PC: Ollama gives 64k; the user then lowers Ollama's own Context
    # length and Ollama reloads the model at 32k. The window Load wrote must
    # not keep chat planning for 64k (Ollama would cut the start silently).
    from iron_jarvis.daemon.chat_turn import _ladder_window_source
    from iron_jarvis.daemon.routes.settings import config_writer

    ollama.auto_ctx = 65536
    node = _box(ollama.url)
    d, *_ = _wire(tmp_path, [node], monkeypatch=monkeypatch)
    sampler = _Sampler()
    d.platform.fleet, d.platform.fleet_sampler = d.fleet, sampler
    assert L.load(d, "box", QWEN)["pinned"] is True
    sampler.read(node)
    assert _ladder_window_source(d, "fleet-box", QWEN) == (65536, "pin")
    # The server's room shrinks (Ollama reloaded it at its new setting).
    ollama.loaded[QWEN] = 32768
    sampler.read(node)
    assert _ladder_window_source(d, "fleet-box", QWEN) == (32768, "endpoint")
    # Remembered across a restart (read again from the file beside the settings).
    L._set_by_load.clear()
    assert _ladder_window_source(d, "fleet-box", QWEN) == (32768, "endpoint")
    # Not loaded now: the server says nothing, the window Load wrote answers.
    ollama.loaded.clear()
    sampler.read(node)
    assert _ladder_window_source(d, "fleet-box", QWEN) == (65536, "pin")
    # A window the user typed is theirs: it wins over the live reading.
    ollama.loaded[QWEN] = 32768
    sampler.read(node)
    wins = dict(d.platform.config.model_context_windows)
    wins["fleet-box::qwen3:8b"] = 40960
    config_writer(d).apply({"model_context_windows": wins}, actor="settings")
    assert _ladder_window_source(d, "fleet-box", QWEN) == (40960, "pin")


def test_load_refuses_a_model_that_is_not_installed_before_any_load(tmp_path, ollama, monkeypatch):
    d, app, _ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    with TestClient(app) as c:
        r = c.post("/fleet/nodes/box/models/load", json={"model": "gemma3:27b"})
    assert r.status_code == 404 and "is not on Ollama box. Download it first" in r.json()["detail"]
    assert ollama.calls("POST", "/api/generate") == []


# --------------------------------------------------------------------------- #
# 3. Unload: "unloaded" only once the server no longer lists it
# --------------------------------------------------------------------------- #
def test_unload_frees_it_and_says_so_only_when_it_is_gone(tmp_path, ollama, monkeypatch):
    d, app, seen = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    L.load(d, "box", QWEN)
    with TestClient(app) as c:
        out = c.post("/fleet/nodes/box/models/unload", json={"model": QWEN}).json()
        assert out["unloaded"] is True and out["words"].startswith("Unloaded Qwen3 8B from Ollama box;")
        assert ollama.loaded == {} and ollama.calls("POST", "/api/generate")[-1]["body"] == {
            "model": QWEN, "keep_alive": 0}
        # Not loaded: nothing sent, nothing announced.
        n = len(ollama.calls("POST", "/api/generate"))
        none = c.post("/fleet/nodes/box/models/unload", json={"model": QWEN}).json()
        assert none["was_loaded"] is False and "nothing to unload" in none["words"]
        assert len(ollama.calls("POST", "/api/generate")) == n
    assert [e[0] for e in seen if e[0].startswith("model.") and "download" not in e[0]] == [
        EventType.MODEL_UNLOADED
    ]
    # A server that takes the request but keeps it loaded is said so, after
    # reading again a bounded number of times (an injected pause, no sleep).
    pauses: list[float] = []
    monkeypatch.setattr(L, "_pause", pauses.append)
    ollama.mode = "sticky"
    L.load(d, "box", QWEN)
    sticky = L.unload(d, "box", QWEN)
    assert sticky["unloaded"] is False and "still lists it as loaded" in sticky["words"]
    assert pauses == [L.UNLOAD_READ_GAP_S] * (L.UNLOAD_READS - 1)


async def test_an_unload_the_server_does_a_moment_later_is_confirmed_and_only_a_confirmed_one_is_announced(
    tmp_path, ollama, monkeypatch
):
    # Ollama stops a model in its scheduler AFTER it answers: the first read
    # still lists it. Unload reads again and says "Unloaded" once it is gone.
    d, _, seen = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    pauses: list[float] = []
    monkeypatch.setattr(L, "_pause", pauses.append)
    ollama.mode = "slow"
    L.load(d, "box", QWEN)
    out = L.unload(d, "box", QWEN)
    assert out["unloaded"] is True and out["words"].startswith("Unloaded Qwen3 8B"), out
    assert pauses == [L.UNLOAD_READ_GAP_S] and ollama.loaded == {}
    await L.announce(d, L.UNLOAD, out, by="page")
    assert [e[0] for e in seen if e[0] == EventType.MODEL_UNLOADED] == [EventType.MODEL_UNLOADED]
    # One the server took but still lists: words say so, and NO event (Activity
    # never claims an unload the server did not confirm).
    ollama.mode = "sticky"
    L.load(d, "box", QWEN)
    stuck = L.unload(d, "box", QWEN)
    assert stuck["was_loaded"] is True and stuck["unloaded"] is False
    await L.announce(d, L.UNLOAD, stuck, by="page")
    assert len([e for e in seen if e[0] == EventType.MODEL_UNLOADED]) == 1


# --------------------------------------------------------------------------- #
# 4. Remove: one model, its card, never without it
# --------------------------------------------------------------------------- #
def test_remove_is_refused_without_its_card_and_says_it_cannot_be_undone(tmp_path, ollama, monkeypatch):
    d, app, seen = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    with TestClient(app) as c:
        card = c.post("/fleet/nodes/box/models/remove/card", json={"model": QWEN}).json()
        assert card["words"] == (
            "Removes Qwen3 8B (qwen3:8b) from Ollama box. This cannot be undone. You can download it again (5.2 GB)."
        )
        for body in ({"model": QWEN}, {"model": QWEN, "confirm": False}, {"model": QWEN, "confirm": "yes"}):
            r = c.post("/fleet/nodes/box/models/remove", json=body)
            assert r.status_code in (409, 422), (body, r.status_code)
        assert ollama.calls("DELETE", "/api/delete") == [] and QWEN in ollama.installed
        L.load(d, "box", QWEN)
        r = c.post("/fleet/nodes/box/models/remove", json={"model": QWEN, "confirm": True})
        assert r.status_code == 200, r.text
        out = r.json()
    assert out["removed"] is True and "Removed Qwen3 8B from Ollama box; 5.2 GB of the drive is free again." == out["words"]
    # Unloaded first, then deleted: ONE model.
    assert ollama.calls("POST", "/api/generate")[-1]["body"] == {"model": QWEN, "keep_alive": 0}
    (gone,) = ollama.calls("DELETE", "/api/delete")
    assert gone["body"] == {"model": QWEN, "name": QWEN}
    assert QWEN not in ollama.installed and "llama3.2:latest" in ollama.installed
    assert (EventType.MODEL_REMOVED, {"node_id": "box", "server": "Ollama box", "model": QWEN,
                                      "name": "Qwen3 8B", "by": "page"}) in seen


def test_the_remove_card_names_what_iron_jarvis_uses_the_model_for(tmp_path, ollama, monkeypatch):
    d, *_ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    d.platform.config.default_provider = "fleet-box"
    d.platform.config.default_model = "qwen3:8b"
    card = L.remove_preview(d, "box", QWEN)
    assert card["uses"] == ["it is the default model for chat"]
    assert card["words"].endswith("Iron Jarvis uses it now: it is the default model for chat.")


def test_remove_is_refused_while_that_model_downloads_into_the_server(tmp_path, ollama, monkeypatch):
    ollama.installed.pop("llama3.2:latest")
    d, *_ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    mgr = d.platform._model_pulls
    target = L.target_for(d, "box")
    row = mgr.start(target, model="llama3.2:latest", name="Llama 3.2 3B", size=None, size_from="", headers={},
                    loop=None, started_by="test")
    assert ollama.pull_started.wait(10)
    ollama.installed["llama3.2:latest"] = 1  # what is downloaded so far is listed
    try:
        with pytest.raises(L.LibraryProblem) as no:
            L.remove(d, "box", "llama3.2", confirmed=True)
        assert "is downloading into Ollama box now" in no.value.words
        assert ollama.calls("DELETE", "/api/delete") == []
    finally:
        mgr.cancel(row["id"])
        ollama.release.set()
        mgr.wait(row["id"], 10)


# --------------------------------------------------------------------------- #
# 5. one action per server at a time, whatever the server was saved as
# --------------------------------------------------------------------------- #
def test_one_action_per_server_and_a_download_waits_its_turn(tmp_path, ollama, monkeypatch):
    port = ollama.url.rsplit(":", 1)[1]
    same = FleetNode(id="twin", label="Same Ollama", base_url=f"http://localhost:{port}/v1", kind="ollama")
    d, *_ = _wire(tmp_path, [_box(ollama.url), same], monkeypatch=monkeypatch)
    assert L.server_key(ollama.url) == L.server_key(same.base_url)
    with L.server_action(L.target_for(d, "twin")):
        with pytest.raises(L.LibraryProblem) as busy:
            L.load(d, "box", QWEN)
        assert "is busy loading, unloading or removing a model" in busy.value.words
        with pytest.raises(L.LibraryProblem):
            L.remove(d, "box", QWEN, confirmed=True)
        with pytest.raises(L.LibraryProblem):
            P.start_download(d, "box", "llama3.2")
    assert ollama.calls("POST", "/api/generate") == [] and ollama.calls("DELETE", "/api/delete") == []
    assert ollama.calls("POST", "/api/pull") == []
    assert L.load(d, "box", QWEN)["loaded"] is True  # the lock is let go


# --------------------------------------------------------------------------- #
# 6. a kind that cannot: no press, and why
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("kind", ["vllm", "litellm", "openai-compat", "unknown"])
def test_a_server_that_cannot_load_shows_no_press_and_says_why(tmp_path, ollama, monkeypatch, kind):
    node = _box(ollama.url, kind=kind)
    d, app, _ = _wire(tmp_path, [node], monkeypatch=monkeypatch)
    monkeypatch.setattr(L, "_listed_of", lambda sampler, node_id: ({"id": "served-model", "size_bytes": None},))
    view = L.library_view(d, "box")
    acts = view["server"]["actions"]
    assert acts["load"] is acts["unload"] is acts["remove"] is False
    assert acts["why"] == L.NO_ACTION_WORDS[kind]
    (row,) = view["installed_models"]
    assert row["can_load"] is row["can_unload"] is row["can_remove"] is False and row["loaded"] is None
    with TestClient(app) as c:
        for path in ("load", "unload", "remove/card"):
            r = c.post(f"/fleet/nodes/box/models/{path}", json={"model": "served-model"})
            assert r.status_code == 409 and r.json()["detail"] == L.NO_ACTION_WORDS[kind], path
        r = c.post("/fleet/nodes/box/models/remove", json={"model": "served-model", "confirm": True})
        assert r.status_code == 409 and r.json()["detail"] == L.NO_ACTION_WORDS[kind]
    assert ollama.calls("POST", "/api/generate") == [] and ollama.calls("DELETE", "/api/delete") == []
    if kind == "vllm":
        assert "set when vLLM starts" in acts["why"]


def test_the_library_lists_installed_models_loaded_or_not_with_their_presses(tmp_path, ollama, monkeypatch):
    d, *_ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    L.load(d, "box", QWEN)
    rows = {r["id"]: r for r in L.library_view(d, "box")["installed_models"]}
    q, ll = rows[QWEN], rows["llama3.2:latest"]
    assert q["loaded"] is True and q["room_words"] == "Holds about 39 pages at once" and q["memory_words"]
    assert (q["can_load"], q["can_unload"], q["can_remove"]) == (False, True, True)
    assert ll["loaded"] is False and (ll["can_load"], ll["can_unload"]) == (True, False)
    assert q["name"] == "Qwen3 8B" and q["size_words"] == "5.2 GB"


# --------------------------------------------------------------------------- #
# 7. the Model servers page's probe sees it (test_fleet_detect stays green)
# --------------------------------------------------------------------------- #
def test_after_a_load_the_probe_reads_it_loaded_with_its_room_and_after_unload_not(tmp_path, ollama, monkeypatch):
    from iron_jarvis.fleet import probes

    d, *_ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    node = _box(ollama.url)

    def loaded() -> dict[str, Any]:
        snap, _ = probes.probe_node(node)
        return {m.id: (m.loaded, m.context_length) for m in snap.models}

    assert loaded()[QWEN] == (False, None)
    L.load(d, "box", QWEN)
    assert loaded()[QWEN] == (True, 32768)
    L.unload(d, "box", QWEN)
    assert loaded()[QWEN] == (False, None)


# --------------------------------------------------------------------------- #
# 8. the window's keys: every provider that reaches the server
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("node_id", ["box", "ollama", "custom"])
def test_the_window_goes_under_every_provider_that_reaches_the_server(node_id):
    from iron_jarvis.fleet.registry import FleetRegistry

    providers = L.pin_providers(node_id)
    assert all(FleetRegistry._node_id_for(p) == node_id for p in providers)
    assert f"fleet-{node_id}" in providers and ((node_id in providers) == (node_id in ("ollama", "custom")))
    keys = L.pin_keys(node_id, "llama3.2:latest")
    assert {f"{p}::llama3.2:latest" for p in providers} | {f"{p}::llama3.2" for p in providers} == set(keys)


# --------------------------------------------------------------------------- #
# 9. chat: Load and Unload run, Remove asks every time and is kept from low trust
# --------------------------------------------------------------------------- #
async def test_model_load_and_unload_from_chat_say_what_happened(tmp_path, ollama, monkeypatch):
    d, _, seen = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    platform = types.SimpleNamespace(config_writer=types.SimpleNamespace(d=d))
    res = await LT.ModelLoadTool(platform).execute({"model": "qwen3:8b"}, None)
    assert res.ok and "Holds about 39 pages at once" in res.output and res.data["door"] == "/fleet?view=models"
    res = await LT.ModelUnloadTool(platform).execute({"model": "qwen3:8b", "model_server": "Ollama box"}, None)
    assert res.ok and res.output.startswith("Unloaded Qwen3 8B")
    assert [p["by"] for t, p in seen if t in (EventType.MODEL_LOADED, EventType.MODEL_UNLOADED)] == ["chat", "chat"]
    bad = await LT.ModelLoadTool(platform).execute({"model": "nope:1b"}, None)
    assert not bad.ok and "Download it first" in bad.error


async def test_from_chat_what_the_server_does_not_confirm_is_not_a_success(tmp_path, ollama, monkeypatch):
    """The step line and the run's record are worded from ``ok`` ("unloaded
    a model"): a load the server does not list, an unload it still lists and
    an unload of a model that was not loaded are failures, in its words."""
    from iron_jarvis.agents.mission import fallback_line

    d, _, seen = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    monkeypatch.setattr(L, "_pause", lambda _s: None)
    platform = types.SimpleNamespace(config_writer=types.SimpleNamespace(d=d))
    load, unload = LT.ModelLoadTool(platform), LT.ModelUnloadTool(platform)

    nothing = await unload.execute({"model": QWEN}, None)
    assert not nothing.ok and "nothing to unload" in nothing.error
    assert fallback_line("model_unload", nothing.ok) == "tried a model unload and it failed"

    ollama.mode = "unlisted"
    unlisted = await load.execute({"model": QWEN}, None)
    assert not unlisted.ok and "does not list it as loaded" in unlisted.error
    assert fallback_line("model_load", unlisted.ok) == "tried a model load and it failed"

    ollama.mode = "sticky"
    assert (await load.execute({"model": QWEN}, None)).ok
    sticky = await unload.execute({"model": QWEN}, None)
    assert not sticky.ok and "still lists it as loaded" in sticky.error
    assert [t for t, _p in seen if t in (EventType.MODEL_LOADED, EventType.MODEL_UNLOADED)] == [
        EventType.MODEL_LOADED], "only the confirmed load is in Activity"


async def test_model_remove_asks_every_time_with_its_card(tmp_path, ollama, monkeypatch):
    d, *_ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    platform = types.SimpleNamespace(config_writer=types.SimpleNamespace(d=d))
    tool = LT.ModelRemoveTool(platform)
    check = await tool.spend_check({"model": QWEN}, None)
    assert check.ask is True and check.once_only is True and check.dont_ask_skips is False
    assert check.attended_only is True and check.irreversible is True
    assert "This cannot be undone. You can download it again (5.2 GB)." in check.words
    # A card even when its words could not be read.
    monkeypatch.setattr(L, "remove_preview", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    again = await tool.spend_check({"model": "anything"}, None)
    assert again.ask is True and again.once_only is True and "cannot be undone" in again.words
    assert ollama.calls("DELETE", "/api/delete") == []


def test_remove_is_kept_from_a_low_run_at_the_real_engine():
    from iron_jarvis.core.config import default_permissions
    from iron_jarvis.core.models import PermissionMode
    from iron_jarvis.core.trust import LOW_TRUST_DENY, low_trust_overrides
    from iron_jarvis.tools.permissions import PermissionEngine

    assert "model_remove" in LOW_TRUST_DENY
    assert "model_load" not in LOW_TRUST_DENY and "model_unload" not in LOW_TRUST_DENY
    perms = default_permissions()
    assert (perms["model_load"], perms["model_unload"], perms["model_remove"]) == ("allow", "allow", "ask")
    engine = PermissionEngine({"model_remove": "allow"})
    low = low_trust_overrides({"model_remove": "allow"})
    decision = engine.authorize("model_remove", {"model": QWEN}, low, session_allow={"model_remove"})
    assert decision.allowed is False and decision.mode is PermissionMode.DENY


def test_the_real_registry_has_the_three_and_only_the_stream_lane_arms_them(tmp_path):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.daemon.chat_turn import post_record_tools, settings_ask_tools

    app = create_app(str(tmp_path))
    d = types.SimpleNamespace(platform=app.state.platform)
    reg = d.platform.registry
    for name in ("model_load", "model_unload", "model_remove"):
        assert reg.get(name) is not None, name
    for text, want in (("load qwen3:8b", "model_load"), ("unload qwen3:8b", "model_unload"),
                       ("remove the model qwen3:8b", "model_remove")):
        assert want in settings_ask_tools(d, text, [], []), text
        post = post_record_tools(d, text, [])
        assert want not in post and "model_library" in post, (text, post)


@pytest.mark.parametrize(
    "text, want",
    [
        ("load qwen3:8b", ["model_library", "model_load"]),
        ("can you unload llama3.2?", ["model_library", "model_unload"]),
        ("free up the memory qwen uses", ["model_library", "model_unload"]),
        ("delete llama3.2 from ollama", ["model_library", "model_remove"]),
        ("uninstall the old qwen model", ["model_library", "model_remove"]),
        ("which models are loaded?", ["model_library"]),
        ("how do I remove a model?", ["model_library"]),
        ("remove the model server called box", []),
        ("delete the PDF from that email", []),
        ("download the newest coding model that fits", ["model_library", "model_download"]),
    ],
)
def test_the_words_arm_the_tools(text, want):
    assert LT.library_tools_for(text) == want


# --------------------------------------------------------------------------- #
# 10. the layer that would have refused: the real stream lane, under Don't ask
# --------------------------------------------------------------------------- #
async def test_under_dont_ask_the_stream_lane_still_cards_a_remove_and_deny_removes_nothing(
    tmp_path, ollama, monkeypatch
):
    import iron_jarvis.daemon.routes.chat  # noqa: F401 — the lane under test
    from iron_jarvis.daemon.app import create_app
    from tests.test_chat_approvals_v1187 import _asgi_post, _drive_stream
    from tests.test_settings_chat_tools_v1321 import _calls_stream

    app = create_app(str(tmp_path))
    p = app.state.platform
    stream = _calls_stream([("model_remove", {"model": QWEN})])
    p.router.stream = stream
    p.config_writer.d.fleet.add(_box(ollama.url))
    monkeypatch.setattr(L, "hardware_for", lambda target, force=False: HW64 if target.this_pc else HW.NOT_KNOWN)
    seen: list[dict] = []

    async def decide(data):
        seen.append(dict(data))
        status, _ = await _asgi_post(app, f"/chat/approvals/{data['id']}", {"decision": "deny"})
        assert status == 200

    body = {"messages": [{"role": "user", "content": "remove the model qwen3:8b from ollama"}], "auto_tools": True,
            "approval_mode": "yolo"}
    await _drive_stream(app, body, decide)
    assert "model_remove" in stream.tools[0], "the words did not arm Remove"
    assert [c.get("tool") for c in seen] == ["model_remove"], "Don't ask skipped Remove's card"
    assert seen[0].get("once_only") is True, seen[0]
    assert "This cannot be undone" in str(seen[0].get("why") or ""), seen[0]
    assert ollama.calls("DELETE", "/api/delete") == [] and QWEN in ollama.installed


def test_activity_has_one_line_for_each_load_unload_and_removal(tmp_path, ollama, monkeypatch):
    from iron_jarvis.eval.observability import AuditTimeline

    d, app, _ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch, persist=True)
    with TestClient(app) as c:
        for path, body in (("load", {"model": QWEN}), ("load", {"model": QWEN}), ("unload", {"model": QWEN}),
                           ("unload", {"model": QWEN}), ("remove", {"model": QWEN, "confirm": True})):
            assert c.post(f"/fleet/nodes/box/models/{path}", json=body).status_code == 200, path
    shown = [e["type"] for e in AuditTimeline(d.platform.engine).query(kind=None)["entries"]
             if str(e.get("type", "")).startswith("model.")]
    # A load of a model already loaded is still a load (kept until Unload); an
    # unload of one that was not loaded changed nothing and is not a line.
    assert sorted(shown) == sorted(["model.loaded", "model.loaded", "model.unloaded", "model.removed"]), shown


# --------------------------------------------------------------------------- #
# 11. Undo, run for real (43-d's release, the gap the v1.671.0 validator found:
#     the tests above saw a journal row, never ran its Undo). Each runs the
#     real ``POST /undo/{id}`` against the real journal and settings writer,
#     then reads the stand-in server: an Undo puts back the room SETTING Load
#     wrote and never reaches the model server, so it neither unloads a
#     loaded model nor brings back an unloaded or removed one.
# --------------------------------------------------------------------------- #
def _with_undo(app, d) -> None:
    from iron_jarvis.daemon.routes import undo as undo_routes

    undo_routes.register(app, d)


def _undo_rows(d) -> list[Any]:
    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import UndoJournal

    with session_scope(d.platform.engine) as db:
        return list(db.exec(select(UndoJournal)).all())


def test_undo_of_a_load_puts_the_room_setting_back_and_leaves_the_model_loaded(tmp_path, ollama, monkeypatch):
    from iron_jarvis.daemon.chat_turn import _ladder_window_source

    d, app, _ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    _with_undo(app, d)
    writes = _writes(d)
    with TestClient(app) as c:
        assert c.post("/fleet/nodes/box/models/load", json={"model": QWEN}).json()["pinned"] is True
        action_id = writes[0][2].action_id
        assert d.platform.config.model_context_windows == {"fleet-box::qwen3:8b": 32768}
        asked = len(ollama.requests)
        r = c.post(f"/undo/{action_id}")
        assert r.status_code == 200, r.text
    # The setting is as it was before Load: no window for it, so chat plans
    # with no pin Load wrote.
    assert not d.platform.config.model_context_windows
    assert _ladder_window_source(d, "fleet-box", QWEN) != (32768, "pin")
    # Load's record of it is gone with it (the writer forgets it under its lock).
    assert "fleet-box::qwen3:8b" not in L.set_by_load(tmp_path)
    L._set_by_load.clear()
    assert "fleet-box::qwen3:8b" not in L.set_by_load(tmp_path), "forgotten on disk too"
    # The server: untouched by the Undo. The model is still loaded, with its room.
    assert ollama.loaded == {QWEN: 32768}
    assert len(ollama.requests) == asked, ollama.requests[asked:]
    # The very number Load wrote, typed back by the user, is theirs: it wins
    # over the server's own reading.
    from iron_jarvis.daemon.routes.settings import config_writer

    node = _box(ollama.url)
    sampler = _Sampler()
    d.platform.fleet, d.platform.fleet_sampler = d.fleet, sampler
    ollama.loaded[QWEN] = 16384
    sampler.read(node)
    config_writer(d).apply({"model_context_windows": {"fleet-box::qwen3:8b": 32768}}, actor="settings")
    assert _ladder_window_source(d, "fleet-box", QWEN) == (32768, "pin")


def test_undo_of_a_load_over_a_window_you_typed_puts_yours_back(tmp_path, ollama, monkeypatch):
    from iron_jarvis.daemon.chat_turn import _ladder_window_source
    from iron_jarvis.daemon.routes.settings import config_writer

    d, app, _ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    _with_undo(app, d)
    config_writer(d).apply({"model_context_windows": {"fleet-box::qwen3:8b": 40960}}, actor="settings")
    writes = _writes(d)
    with TestClient(app) as c:
        assert c.post("/fleet/nodes/box/models/load", json={"model": QWEN}).json()["pinned"] is True
        assert d.platform.config.model_context_windows["fleet-box::qwen3:8b"] == 32768
        r = c.post(f"/undo/{writes[0][2].action_id}")
        assert r.status_code == 200, r.text
    assert d.platform.config.model_context_windows["fleet-box::qwen3:8b"] == 40960
    assert _ladder_window_source(d, "fleet-box", QWEN) == (40960, "pin")
    assert ollama.loaded == {QWEN: 32768}


def test_a_window_you_change_and_change_back_to_loads_number_stays_yours(tmp_path, ollama, monkeypatch):
    from iron_jarvis.daemon.chat_turn import _ladder_window_source
    from iron_jarvis.daemon.routes.settings import config_writer

    node = _box(ollama.url)
    d, *_ = _wire(tmp_path, [node], monkeypatch=monkeypatch)
    sampler = _Sampler()
    d.platform.fleet, d.platform.fleet_sampler = d.fleet, sampler
    assert L.load(d, "box", QWEN)["pinned"] is True
    writer = config_writer(d)
    writer.apply({"model_context_windows": {"fleet-box::qwen3:8b": 40960}}, actor="settings")
    assert "fleet-box::qwen3:8b" not in L.set_by_load(tmp_path)
    writer.apply({"model_context_windows": {"fleet-box::qwen3:8b": 32768}}, actor="settings")
    ollama.loaded[QWEN] = 16384
    sampler.read(node)
    assert _ladder_window_source(d, "fleet-box", QWEN) == (32768, "pin")


async def test_unload_and_remove_have_no_undo_and_no_undo_brings_a_model_back(tmp_path, ollama, monkeypatch):
    """Unload and Remove journal nothing: from chat their ledger row is
    refused by ``POST /undo`` in words, and the one Undo in the story (Load's
    room setting, what chat's "undo that" finds) puts the setting back and
    leaves the server as Unload and Remove left it."""
    from iron_jarvis.core.config import default_permissions
    from iron_jarvis.settings.records import find_undo_target
    from iron_jarvis.tools.base import ToolContext
    from iron_jarvis.tools.permissions import PermissionEngine
    from iron_jarvis.tools.registry import ToolRegistry

    d, app, _ = _wire(tmp_path, [_box(ollama.url)], monkeypatch=monkeypatch)
    _with_undo(app, d)
    monkeypatch.setattr(L, "_pause", lambda _s: None)
    writes = _writes(d)
    platform = types.SimpleNamespace(config_writer=types.SimpleNamespace(d=d))
    reg = ToolRegistry()
    for tool in (LT.ModelLoadTool(platform), LT.ModelUnloadTool(platform)):
        reg.register(tool)
    ctx = ToolContext(workspace=tmp_path, session_id="chat", agent_run_id="", config=d.platform.config,
                      event_bus=d.platform.event_bus, engine=d.platform.engine)
    perms = PermissionEngine(default_permissions())
    assert (await reg.invoke("model_load", {"model": QWEN}, ctx, perms)).ok
    unloaded = await reg.invoke("model_unload", {"model": QWEN}, ctx, perms)
    assert unloaded.ok and "Press Load to load it again" in unloaded.output
    assert [r.kind for r in _undo_rows(d)] == ["setting_restore"], "only Load's room setting is journaled"

    from sqlmodel import select

    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import ToolInvocation

    with session_scope(d.platform.engine) as db:
        (unload_row,) = db.exec(select(ToolInvocation).where(ToolInvocation.tool == "model_unload")).all()
    with TestClient(app) as c:
        refused = c.post(f"/undo/{unload_row.id}")
        assert refused.status_code == 422 and "cannot be undone" in refused.json()["detail"]
        assert ollama.loaded == {}, "an Undo never loads a model back"
        removed = c.post("/fleet/nodes/box/models/remove", json={"model": QWEN, "confirm": True}).json()
        assert removed["removed"] is True
        assert [r.kind for r in _undo_rows(d)] == ["setting_restore"], "Remove journals nothing"
        # Chat's "undo that" finds the newest change that can be undone: Load's
        # room setting. Undoing it puts the setting back; the model stays gone.
        target = find_undo_target(d.platform.engine, "")
        assert target is not None and target["action_id"] == writes[0][2].action_id
        asked = len(ollama.requests)
        assert c.post(f"/undo/{target['action_id']}").status_code == 200
    assert not d.platform.config.model_context_windows
    assert QWEN not in ollama.installed and ollama.loaded == {}
    assert len(ollama.requests) == asked, "no Undo reaches the model server"


def test_the_feature_lookup_line_for_local_models_names_load_unload_and_remove():
    # Chat answers "can Iron Jarvis unload a model for me?" from the library's
    # page step (a question arms the reader only): it must name the presses.
    from iron_jarvis.daemon import page_doors

    (step,) = [s for s in page_doors.STEPS if s.id == "local_model"]
    line = page_doors.line_without_reply_press(step)
    for word in ("model_load", "model_unload", "model_remove", "cannot be undone", "Only Ollama"):
        assert word in line, word
    assert LT.library_tools_for("can Iron Jarvis unload a model for me?") == [LT.READER]
