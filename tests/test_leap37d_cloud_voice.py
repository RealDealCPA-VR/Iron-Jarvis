"""Next leaps 37-d (build-out plan R5.31, idea 37 "A real voice"): OpenAI's
voice reads replies only if you pick it.

* never used unless picked: an OpenAI key saved for chat leaves replies with
  the natural voice or this computer's own voice, and nothing is sent;
* picked (``voice_speak_backend = "openai"``, through the settings writer with
  Undo; chat's change to it asks every time) with a key on Connections: each
  sentence goes to OpenAI's speech endpoint with that key and comes back as a
  WAV file; picked with no key: replies stay on this PC and the status says
  why;
* refused in Local only: a chat that says Local only, a saved Local only chat
  whose page left the flag out, a saved chat whose switch cannot be read and
  a Local only run are answered 409 with the words dictation uses
  (``SpeechKeptHere``), nothing sent and no key read;
* a failure names OpenAI and never moves to another provider: one call, to
  OpenAI only, the words say this PC's voice reads it, the key is in no word
  and no log line;
* the natural voice still reads a Local only chat's sentence when the page
  asks for it (``engine: "this_pc"``) with OpenAI's voice picked;
* Stop drops a sentence OpenAI is still making, as it does the natural
  voice's.

The network is ``httpx.MockTransport``: nothing leaves this PC. The test key
is not shaped like a real one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import struct
import sys
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from iron_jarvis import voice_model as M
from iron_jarvis import voice_speak as S
from iron_jarvis.daemon.app import create_app

FAKE = Path(__file__).parent / "fixtures" / "fake_tts_worker_leap37a.py"
KEY = "not-a-real-key-for-a-voice-test"
SPEECH_URL = "https://api.openai.com/v1/audio/speech"
#: The real client, taken once: a test that patches twice wraps this, never
#: its own earlier stand-in.
_REAL_CLIENT = httpx.AsyncClient


def _wav(n: int = 64, *, streamed: bool = False) -> bytes:
    """A tiny 24 kHz mono PCM16 WAV; ``streamed`` writes 0xFFFFFFFF for both
    sizes, as a WAV streamed before its length is known."""
    data = b"\x00\x01" * n
    riff = 0xFFFFFFFF if streamed else 36 + len(data)
    size = 0xFFFFFFFF if streamed else len(data)
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, 24000, 48000, 2, 16)
    return b"RIFF" + struct.pack("<I", riff) + b"WAVE" + fmt + b"data" + struct.pack("<I", size) + data


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("IRONJARVIS_TOKEN", raising=False)
    monkeypatch.setattr(M, "_DOWNLOADS", {})
    monkeypatch.setattr(S, "_SERVICES", {})
    c = TestClient(create_app(str(tmp_path)))
    yield c
    for svc in list(S._SERVICES.values()):
        svc.shutdown()


def _key(client) -> None:
    client.app.state.platform.secrets.set("openai_api_key", KEY, kind="api_key")


def _downloaded(client, monkeypatch):
    """The natural voice's files count as here; the worker is the stand-in."""
    real_present = M.present
    home = client.app.state.platform.config.home
    where = M.folder(home)

    def present(folder, source=None):
        if folder is not None and Path(folder) == where:
            return True
        return real_present(folder, source)

    monkeypatch.setattr(M, "present", present)
    svc = S.service_for(home)
    svc._argv = lambda: [sys.executable, str(FAKE)]
    return svc


def _net(monkeypatch, answer=None):
    """Every request any httpx client makes is recorded and answered here."""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if answer is not None:
            return answer(request)
        if str(request.url) == SPEECH_URL:
            return httpx.Response(200, content=_wav(), headers={"content-type": "audio/wav"})
        return httpx.Response(404)

    def factory(*args, **kwargs):
        return _REAL_CLIENT(transport=httpx.MockTransport(handler), timeout=5.0)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    return calls


def _pick(client) -> str:
    r = client.put("/settings/values", json={"values": {"voice_speak_backend": "openai"}})
    assert r.status_code == 200, r.text
    return r.json()["action_id"]


# -- never used unless picked ---------------------------------------------


def test_an_openai_key_for_chat_never_reads_replies_unless_openai_is_picked(client, monkeypatch):
    _key(client)
    calls = _net(monkeypatch)
    st = client.get("/voice/speak/status").json()
    assert st["engine"] == "system" and st["backend"] == "this_pc" and st["openai_key"] is True
    r = client.post("/voice/speak", json={"text": "Hello there."})
    assert r.status_code == 503 and calls == []
    # Downloaded: the natural voice reads, still nothing sent.
    svc = _downloaded(client, monkeypatch)
    r = client.post("/voice/speak", json={"text": "Hello there."})
    assert r.status_code == 200 and r.content[:4] == b"RIFF"
    assert svc.started == 1 and calls == []
    # This computer's own voice chosen: nothing sent either, even asked by name.
    assert client.put("/settings/values", json={"values": {"voice_speak_backend": "system"}}).status_code == 200
    r = client.post("/voice/speak", json={"text": "Hello there.", "engine": "openai"})
    assert r.status_code == 503 and calls == []


def test_picked_with_a_key_each_sentence_is_read_by_openai_and_undo_puts_it_back(client, monkeypatch):
    _key(client)
    calls = _net(monkeypatch, lambda req: httpx.Response(200, content=_wav(streamed=True)))
    action = _pick(client)
    st = client.get("/voice/speak/status").json()
    assert st["available"] is True and st["engine"] == "openai" and st["backend"] == "openai"
    assert "OpenAI" in st["words"] and "billed" in st["words"]
    r = client.post("/voice/speak", json={"text": "Read by OpenAI.", "thread_id": "", "local_only": False})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "audio/wav"
    assert len(calls) == 1 and str(calls[0].url) == SPEECH_URL
    assert calls[0].headers["authorization"] == f"Bearer {KEY}"
    sent = json.loads(calls[0].content)
    assert sent["input"] == "Read by OpenAI." and sent["response_format"] == "wav"
    assert sent["model"] == S.CLOUD_MODEL and sent["voice"] == S.CLOUD_VOICE
    # A WAV streamed before its length was known is given its real sizes,
    # so the page can play it.
    wav = r.content
    assert wav[:4] == b"RIFF" and struct.unpack("<I", wav[4:8])[0] == len(wav) - 8
    data_at = wav.index(b"data")
    assert struct.unpack("<I", wav[data_at + 4:data_at + 8])[0] == len(wav) - data_at - 8
    # The natural voice's worker was never started for it.
    assert S.service_for(client.app.state.platform.config.home).started == 0
    # Undo: back to this PC, and nothing more is sent.
    assert client.post(f"/undo/{action}").status_code == 200
    assert client.get("/voice/speak/status").json()["engine"] == "system"
    assert client.post("/voice/speak", json={"text": "After undo."}).status_code == 503
    assert len(calls) == 1


def test_picked_with_no_key_replies_stay_on_this_pc_and_the_status_says_why(client, monkeypatch):
    calls = _net(monkeypatch)
    _pick(client)
    st = client.get("/voice/speak/status").json()
    assert st["engine"] == "system" and st["why"] == "no_openai_key" and st["openai_key"] is False
    assert "OpenAI key" in st["words"] and "Connections" in st["words"]
    r = client.post("/voice/speak", json={"text": "No key here."})
    assert r.status_code == 503 and calls == []
    svc = _downloaded(client, monkeypatch)
    st = client.get("/voice/speak/status").json()
    assert st["engine"] == "this_pc" and st["available"] is True and st["why"] == "no_openai_key"
    assert client.post("/voice/speak", json={"text": "No key here."}).status_code == 200
    assert svc.started == 1 and calls == []


def test_the_row_offers_openai_and_chat_choosing_it_asks_every_time(client):
    schema = {row["key"]: row for row in client.get("/settings/schema").json()["settings"]}
    row = schema["voice_speak_backend"]
    assert [o["value"] for o in row["options"]] == ["this_pc", "system", "openai"]
    assert dict((o["value"], o["label"]) for o in row["options"])["openai"] == "OpenAI voice (billed per use)"
    assert row["tier"] == "allow" and row["floor_when"] == ["openai"]
    from iron_jarvis.settings.schema import BY_KEY

    d = BY_KEY["voice_speak_backend"]
    assert d.tier_for("openai") == "ask-floor" and d.tier_for("this_pc") == "allow"


# -- refused in Local only --------------------------------------------------


def _refused(r, calls, where: str = "chat") -> None:
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["code"] == "local_only"
    assert body["detail"].startswith(f"This {where} is local only, so nothing was sent to OpenAI")
    assert calls == []


def test_a_local_only_chat_is_refused_with_the_words_dictation_uses(client, monkeypatch):
    _key(client)
    calls = _net(monkeypatch)
    _pick(client)
    looked: list[str] = []
    real_get = client.app.state.platform.secrets.get

    def get(name, *a, **k):
        looked.append(name)
        return real_get(name, *a, **k)

    monkeypatch.setattr(client.app.state.platform.secrets, "get", get)
    r = client.post("/voice/speak", json={"text": "Keep me here.", "local_only": True})
    _refused(r, calls)
    assert "openai_api_key" not in looked  # refused before the key is read
    st = client.get("/voice/speak/status").json()
    assert r.json()["detail"] == st["kept_here"]


def test_a_saved_local_only_chat_is_refused_when_the_page_leaves_the_flag_out(client, monkeypatch):
    _key(client)
    _pick(client)
    made = client.put(
        "/chat/threads/new",
        json={"messages": [{"role": "user", "content": "hi"}], "setup": {"local_only": True}},
    )
    assert made.status_code == 200, made.text
    calls = _net(monkeypatch)
    _refused(client.post("/voice/speak", json={"text": "Keep me.", "thread_id": made.json()["id"]}), calls)


def test_a_saved_chat_whose_switch_cannot_be_read_is_refused(client, monkeypatch):
    _key(client)
    _pick(client)
    from iron_jarvis.providers import egress

    monkeypatch.setattr(egress, "thread_local_only_read", lambda engine, tid: None)
    calls = _net(monkeypatch)
    _refused(client.post("/voice/speak", json={"text": "Unsure.", "thread_id": "some-chat"}), calls)


def test_a_local_only_run_is_refused_and_an_unreadable_run_too(client, monkeypatch):
    _key(client)
    _pick(client)
    from iron_jarvis.core.db import session_scope
    from iron_jarvis.core.models import Session

    engine = client.app.state.platform.engine
    with session_scope(engine) as db:
        db.add(Session(id="run-local", task="g", options_json=json.dumps({"local_only": True})))
        db.add(Session(id="run-open", task="g", options_json=json.dumps({})))
        db.commit()
    calls = _net(monkeypatch)
    _refused(client.post("/voice/speak", json={"text": "A run.", "session_id": "run-local"}), calls, "run")
    # A run that is not Local only is read by OpenAI.
    assert client.post("/voice/speak", json={"text": "A run.", "session_id": "run-open"}).status_code == 200
    assert len(calls) == 1
    # A run seen working under Local only (the bus remembers it) is refused.
    bus = client.app.state.platform.event_bus
    bus._local_only_sessions["run-open"] = None
    calls.clear()
    _refused(client.post("/voice/speak", json={"text": "A run.", "session_id": "run-open"}), calls, "run")
    bus._local_only_sessions.pop("run-open", None)
    # A run whose row cannot be read is kept here (fail closed).
    monkeypatch.setattr(S, "_session_row_local_only", lambda engine, sid: None)
    _refused(client.post("/voice/speak", json={"text": "A run.", "session_id": "run-open"}), calls, "run")


def test_with_openai_picked_the_natural_voice_still_reads_a_local_only_chat(client, monkeypatch):
    _key(client)
    calls = _net(monkeypatch)
    _pick(client)
    svc = _downloaded(client, monkeypatch)
    st = client.get("/voice/speak/status").json()
    assert st["fallback"] == "this_pc" and "the natural voice on this PC" in st["kept_here"]
    r = client.post("/voice/speak", json={"text": "Read here.", "engine": "this_pc", "local_only": True})
    assert r.status_code == 200 and r.content[:4] == b"RIFF"
    assert svc.started == 1 and calls == []


def test_the_natural_voice_is_not_read_by_name_when_this_computers_own_voice_is_chosen(client, monkeypatch):
    _key(client)
    calls = _net(monkeypatch)
    svc = _downloaded(client, monkeypatch)
    assert client.put("/settings/values", json={"values": {"voice_speak_backend": "system"}}).status_code == 200
    assert client.post("/voice/speak", json={"text": "Hi.", "engine": "this_pc"}).status_code == 503
    assert svc.started == 0 and calls == []


# -- a failure names OpenAI ---------------------------------------------------


@pytest.mark.parametrize(
    "answer, why",
    [
        (lambda req: httpx.Response(500, text="oops"), "OpenAI answered with an error (500)"),
        (lambda req: httpx.Response(401, text=f"bad key {KEY}"), "OpenAI did not accept the saved key"),
        (lambda req: httpx.Response(429, text="slow down"), "OpenAI's limit for your key was reached"),
        (lambda req: httpx.Response(200, content=b"not a wav"), "OpenAI sent no sound back"),
    ],
)
def test_a_failure_names_openai_and_never_moves_to_another_provider(client, monkeypatch, caplog, answer, why):
    _key(client)
    # A custom model server is set too: it is never asked to read.
    object.__setattr__(client.app.state.platform.config, "custom_base_url", "http://127.0.0.1:9/v1")
    calls = _net(monkeypatch, answer)
    _pick(client)
    caplog.set_level(logging.DEBUG)
    r = client.post("/voice/speak", json={"text": "This will fail."})
    assert r.status_code == 503, r.text
    detail = r.json()["detail"]
    assert detail == S.CLOUD_FELL_BACK.format(why=why, local="this computer's own voice")
    assert detail.startswith(S.CLOUD_COULD_NOT)
    assert [str(c.url) for c in calls] == [SPEECH_URL]
    assert KEY not in detail and KEY not in caplog.text
    assert S.service_for(client.app.state.platform.config.home).started == 0


def test_openai_out_of_reach_and_too_slow_are_said_by_name(client, monkeypatch):
    _key(client)
    _pick(client)

    def unreachable(req):
        raise httpx.ConnectError("no route", request=req)

    calls = _net(monkeypatch, unreachable)
    r = client.post("/voice/speak", json={"text": "Out of reach."})
    assert r.status_code == 503
    assert r.json()["detail"] == S.CLOUD_FELL_BACK.format(
        why="OpenAI could not be reached", local="this computer's own voice")

    def slow(req):
        raise httpx.ReadTimeout("slow", request=req)

    calls = _net(monkeypatch, slow)
    r = client.post("/voice/speak", json={"text": "Too slow."})
    assert r.json()["detail"] == S.CLOUD_FELL_BACK.format(
        why=f"OpenAI did not answer within {int(S.CLOUD_S)} seconds", local="this computer's own voice")
    assert len(calls) == 1


def test_stop_drops_a_sentence_openai_is_still_making(client, monkeypatch):
    _key(client)
    _pick(client)
    hold = threading.Event()
    asked = threading.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        asked.set()
        await asyncio.to_thread(hold.wait, 10)
        return httpx.Response(200, content=_wav())

    def factory(*args, **kwargs):
        return _REAL_CLIENT(transport=httpx.MockTransport(handler), timeout=15.0)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    got: dict = {}

    def speak():
        got["r"] = client.post("/voice/speak", json={"text": "Stop me.", "reply": "reading-1"})

    t = threading.Thread(target=speak)
    t.start()
    assert asked.wait(10)
    out = client.post("/voice/speak/stop", json={"reply": "reading-1"}).json()
    assert out["dropped"] == 1
    hold.set()
    t.join(30)
    assert got["r"].status_code == 409



def test_a_sentence_waiting_in_the_queue_is_not_sent_once_the_chat_turned_local_only(client, monkeypatch):
    """Local only is read again when the sentence reaches the front of the
    queue, just before it would be sent: a chat switched to Local only after
    the sentence arrived (while it waited behind others) sends nothing. The
    saved switch reads "not Local only" for the first look (on arrival) and
    "Local only" for every later one."""
    _key(client)
    _pick(client)
    from iron_jarvis.providers import egress

    looks: list[str] = []

    def read(engine, tid):
        looks.append(tid)
        return len(looks) > 1

    monkeypatch.setattr(egress, "thread_local_only_read", read)
    calls = _net(monkeypatch)
    r = client.post("/voice/speak", json={"text": "Waited its turn.", "thread_id": "t-switch", "reply": "r1"})
    _refused(r, calls)
    assert looks == ["t-switch", "t-switch"]  # on arrival, and again at its turn


def _wait_until(test, seconds: float = 10.0) -> bool:
    """Poll a condition the route's threads set (no sleep is measured)."""
    done = threading.Event()
    for _ in range(int(seconds * 100)):
        if test():
            return True
        done.wait(0.01)
    return test()


@pytest.mark.parametrize("failure", ["error", "timeout"])
def test_a_failed_sentence_ends_its_reading_so_the_next_is_never_sent(client, monkeypatch, failure):
    """OpenAI fails sentence 1 of a reading while sentence 2 of it waits its
    turn: sentence 2 is refused (409) and never sent (ONE request), with no
    Stop posted by the page. The next reading still goes to OpenAI."""
    _key(client)
    _pick(client)
    hold = threading.Event()
    asked = threading.Event()
    calls: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        text = json.loads(request.content)["input"]
        calls.append(text)
        if text.startswith("First"):
            asked.set()
            await asyncio.to_thread(hold.wait, 10)
            if failure == "timeout":
                raise httpx.ReadTimeout("slow", request=request)
            return httpx.Response(500)
        return httpx.Response(200, content=_wav())

    def factory(*args, **kwargs):
        return _REAL_CLIENT(transport=httpx.MockTransport(handler), timeout=15.0)

    monkeypatch.setattr(httpx, "AsyncClient", factory)
    svc = S.service_for(client.app.state.platform.config.home)
    got: dict = {}

    def speak(name: str, text: str) -> None:
        got[name] = client.post("/voice/speak", json={"text": text, "reply": "reading-1"})

    # One event loop for every request, as in the daemon (a TestClient
    # outside ``with`` runs each request on a loop of its own, and the
    # sentences' turn is one per loop).
    with client:
        one = threading.Thread(target=speak, args=("one", "First sentence."))
        one.start()
        assert asked.wait(10)
        two = threading.Thread(target=speak, args=("two", "Second sentence."))
        two.start()
        assert _wait_until(lambda: svc._in_hand == 2)  # sentence 2 waits its turn
        hold.set()
        one.join(30)
        two.join(30)
        assert got["one"].status_code == 503
        assert got["one"].json()["detail"].startswith(S.CLOUD_COULD_NOT)
        assert got["two"].status_code == 409, got["two"].text
        assert calls == ["First sentence."]
        # Another reading is not touched.
        r = client.post("/voice/speak", json={"text": "A new reply.", "reply": "reading-2"})
    assert r.status_code == 200, r.text
    assert calls == ["First sentence.", "A new reply."]


def test_a_sentence_the_natural_voice_could_not_read_ends_its_reading_too(tmp_path):
    """The same kind on this PC's voice: a sentence the worker could not read
    ends its reading, so the one waiting behind it never reaches the worker.
    Another reading still does."""
    svc = S.SpeakService(tmp_path)
    asked: list[str] = []
    first_in = threading.Event()
    let_go = threading.Event()

    def blocking(text, voice, speed):
        asked.append(text)
        if text == "First.":
            first_in.set()
            let_go.wait(10)
            raise S.SpeakRefused(503, S.FELL_BACK.format(why="it stopped while reading"))
        return b"RIFF....WAVE"

    svc._speak_blocking = blocking

    async def run():
        one = asyncio.create_task(svc.speak("First.", reply="r1"))
        await asyncio.to_thread(first_in.wait, 10)
        two = asyncio.create_task(svc.speak("Second.", reply="r1"))
        while svc._in_hand < 2:
            await asyncio.sleep(0)
        let_go.set()
        out = await asyncio.gather(one, two, return_exceptions=True)
        other = await svc.speak("Other reading.", reply="r2")
        return out, other

    (one, two), other = asyncio.run(run())
    assert isinstance(one, S.SpeakRefused) and one.status == 503
    assert isinstance(two, S.SpeakRefused) and two.status == 409
    assert asked == ["First.", "Other reading."]
    assert other == b"RIFF....WAVE"
