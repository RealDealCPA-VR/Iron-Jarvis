"""Next leaps 37-a (build-out plan R4.8, idea 37): the natural voice's routes.

* ``POST /voice/speak`` refuses a 401-character sentence (413) and reads a
  400-character one; it answers ``audio/wav``;
* ``POST /voice/speak/stop`` drops the sentences in hand;
* until the voice is downloaded, or with this computer's own voice chosen,
  ``GET /voice/speak/status`` says the page reads with that voice and
  ``POST /voice/speak`` answers 503 in words (nothing is started);
* the two settings rows go through the settings writer (a ledger row with
  Undo) and change what the status says at once;
* the download routes: a full drive is refused in words, Remove is refused
  while a download runs, and Remove ends the worker first;
* a Local only chat's sentence is read here too (nothing leaves this PC).

The worker is the stand-in of ``tests/test_leap37a_tts_worker.py``; the
voice's files are faked as present by size (no model is downloaded).
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from iron_jarvis import voice_model as M
from iron_jarvis import voice_speak as S
from iron_jarvis.daemon.app import create_app

FAKE = Path(__file__).parent / "fixtures" / "fake_tts_worker_leap37a.py"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("IRONJARVIS_TOKEN", raising=False)
    monkeypatch.setattr(M, "_DOWNLOADS", {})
    monkeypatch.setattr(S, "_SERVICES", {})
    c = TestClient(create_app(str(tmp_path)))
    yield c
    for svc in list(S._SERVICES.values()):
        svc.shutdown()


def _downloaded(client, monkeypatch):
    """The voice's files count as here; the worker is the stand-in."""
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


def test_until_it_is_downloaded_replies_are_read_by_this_computers_own_voice(client):
    st = client.get("/voice/speak/status").json()
    assert st["available"] is False and st["engine"] == "system" and st["why"] == "not_downloaded"
    assert "until the natural voice is downloaded (about 108 MB)" in st["words"]
    assert st["download"]["state"] == "none" and st["download"]["size"] == "about 108 MB"
    assert [v["id"] for v in st["voices"]][0] == "af_heart" and st["voice"] == "af_heart"
    r = client.post("/voice/speak", json={"text": "Hello."})
    assert r.status_code == 503 and "this computer's own voice" in r.json()["detail"]
    assert S.service_for(client.app.state.platform.config.home).started == 0


def test_a_401_character_sentence_is_refused_and_400_is_read(client, monkeypatch):
    svc = _downloaded(client, monkeypatch)
    st = client.get("/voice/speak/status").json()
    assert st["available"] is True and st["engine"] == "this_pc" and st["max_chars"] == 400
    long = client.post("/voice/speak", json={"text": "a" * 401})
    assert long.status_code == 413
    assert "at most 400 characters" in long.json()["detail"]
    assert svc.started == 0
    ok = client.post("/voice/speak", json={"text": "a" * 400, "voice": "bm_george"})
    assert ok.status_code == 200 and ok.headers["content-type"] == "audio/wav"
    assert ok.content[:4] == b"RIFF"


def test_stop_drops_the_sentences_in_hand(client, monkeypatch):
    svc = _downloaded(client, monkeypatch)
    # One sentence in flight (it hangs), stopped from the route: its answer is
    # never played.
    svc.sentence_s = 3.0
    svc.start_s = 30.0
    got: dict = {}

    def speak():
        got["r"] = client.post("/voice/speak", json={"text": "sleep please"})

    t = threading.Thread(target=speak)
    t.start()
    for _ in range(200):
        if svc._in_hand:
            break
        threading.Event().wait(0.02)
    out = client.post("/voice/speak/stop").json()
    assert out["stopped"] is True and out["dropped"] == 1
    t.join(60)
    assert got["r"].status_code in (409, 503)
    # The next sentence is read.
    assert client.post("/voice/speak", json={"text": "After stop."}).status_code == 200


def test_the_two_settings_rows_go_through_the_writer_with_undo(client, monkeypatch):
    _downloaded(client, monkeypatch)
    schema = {row["key"]: row for row in client.get("/settings/schema").json()["settings"]}
    backend = schema["voice_speak_backend"]
    # 37-d added OpenAI's voice, the third choice (tests/test_leap37d_cloud_voice.py).
    assert [o["value"] for o in backend["options"]] == ["this_pc", "system", "openai"]
    assert backend["section"] == "Voice" and backend["tier"] == "allow"
    assert [o["value"] for o in schema["voice_speak_voice"]["options"]] == list(M.VOICES)

    r = client.put("/settings/values", json={"values": {"voice_speak_backend": "system"}})
    assert r.status_code == 200
    action = r.json()["action_id"]
    st = client.get("/voice/speak/status").json()
    assert st["engine"] == "system" and st["why"] == "system_chosen"
    assert client.post("/voice/speak", json={"text": "Hello."}).status_code == 503
    assert client.post(f"/undo/{action}").status_code == 200
    assert client.get("/voice/speak/status").json()["engine"] == "this_pc"

    assert client.put("/settings/values", json={"values": {"voice_speak_voice": "bf_emma"}}).status_code == 200
    assert client.get("/voice/speak/status").json()["voice"] == "bf_emma"
    bad = client.put("/settings/values", json={"values": {"voice_speak_voice": "someone_else"}})
    assert bad.status_code == 400


def test_hear_a_sample_reads_once_the_files_are_here_whichever_voice_reads_replies(client, monkeypatch):
    # Not downloaded: a sample is refused like a reply (nothing is started).
    r = client.post("/voice/speak", json={"text": "Hello.", "sample": True})
    assert r.status_code == 503
    assert S.service_for(client.app.state.platform.config.home).started == 0
    svc = _downloaded(client, monkeypatch)
    assert client.put("/settings/values", json={"values": {"voice_speak_backend": "system"}}).status_code == 200
    # This computer's own voice reads replies: a reply's sentence is refused,
    # Settings' sample is read (the voice can be heard before it is chosen).
    assert client.post("/voice/speak", json={"text": "Hello."}).status_code == 503
    sample = client.post("/voice/speak", json={"text": "Hello.", "sample": True})
    assert sample.status_code == 200 and sample.content[:4] == b"RIFF"
    assert svc.started == 1


def test_a_voice_that_cannot_start_is_said_in_plain_words_on_the_route_and_the_status(client, monkeypatch):
    _downloaded(client, monkeypatch)
    r = client.post("/voice/speak", json={"text": "nomodule here"})
    assert r.status_code == 503
    detail = r.json()["detail"]
    assert detail == S.FELL_BACK.format(why="a part it needs is missing from this install")
    st = client.get("/voice/speak/status").json()
    assert st["last_problem"] == "a part it needs is missing from this install"
    for words in (detail, st["last_problem"]):
        assert "ModuleNotFoundError" not in words and "onnxruntime" not in words and "Error" not in words


def test_a_local_only_chats_sentence_is_read_here(client, monkeypatch):
    _downloaded(client, monkeypatch)
    r = client.post("/voice/speak", json={"text": "Stays here.", "local_only": True, "thread_id": "t1"})
    assert r.status_code == 200 and r.content[:4] == b"RIFF"


def test_the_download_refuses_a_full_drive_and_remove_waits_for_it(client, monkeypatch, tmp_path):
    home = client.app.state.platform.config.home
    full = M.Download(home, disk_usage=lambda _p: SimpleNamespace(total=1000, free=10),
                      opener=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no request may be made")))
    monkeypatch.setitem(M._DOWNLOADS, str(Path(home).resolve()), full)
    r = client.post("/voice/speak/download")
    assert r.status_code == 409 and "less than a tenth of the drive free" in r.json()["detail"]

    gate = threading.Event()

    class _Slow:
        def __enter__(self):
            gate.wait(10)
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            return b""

    slow = M.Download(home, opener=lambda url, timeout: _Slow(),
                      disk_usage=lambda _p: SimpleNamespace(total=10**12, free=10**12))
    monkeypatch.setitem(M._DOWNLOADS, str(Path(home).resolve()), slow)
    assert client.post("/voice/speak/download").json()["state"] == "downloading"
    removing = client.delete("/voice/speak/download")
    assert removing.status_code == 409 and "Cancel the download first" in removing.json()["detail"]
    assert client.post("/voice/speak/download/cancel").json()["state"] == "downloading"
    gate.set()
    slow.wait()
    assert client.get("/voice/speak/status").json()["download"]["state"] == "cancelled"
    assert client.delete("/voice/speak/download").json()["state"] == "none"


def test_remove_ends_the_worker_first(client, monkeypatch):
    svc = _downloaded(client, monkeypatch)
    assert client.post("/voice/speak", json={"text": "Warm."}).status_code == 200
    assert svc.running()
    home = client.app.state.platform.config.home
    M.folder(home).mkdir(parents=True, exist_ok=True)
    seen: dict = {}
    real_remove = M.Download.remove

    def remove(self):
        seen["running"] = svc.running()
        return real_remove(self)

    monkeypatch.setattr(M.Download, "remove", remove)
    assert client.delete("/voice/speak/download").status_code == 200
    assert seen == {"running": False}
    assert not M.folder(home).exists()


def test_the_doctor_check_starts_nothing_until_it_is_downloaded_and_names_a_voice_that_cannot_start(
    client, monkeypatch, tmp_path
):
    import importlib

    # The package's ``doctor`` name is the function; the module is wanted.
    D = importlib.import_module("iron_jarvis.onboarding.doctor")

    monkeypatch.setattr(D, "_NATURAL_VOICE", {})
    platform = client.app.state.platform
    home = platform.config.home
    svc = S.service_for(home)

    # Not downloaded: not a fault (this computer's own voice reads), nothing started.
    row = D.check_natural_voice(platform)
    assert row["ok"] is True and row["level"] == D.RECOMMENDED
    assert "not downloaded" in row["detail"] and svc.started == 0

    svc = _downloaded(client, monkeypatch)
    M.folder(home).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(M, "verify", lambda folder, source=None: True)
    # probe=False (the self-care readers) starts no process.
    assert D.check_natural_voice(platform, probe=False)["ok"] is True
    assert svc.started == 0
    # The real check speaks one word through the worker; a pass is kept.
    row = D.check_natural_voice(platform)
    assert row["ok"] is True and row["detail"] == "The natural voice is ready on this PC."
    assert svc.started == 1
    svc.shutdown()
    assert D.check_natural_voice(platform)["ok"] is True
    assert svc.started == 1

    # A worker that cannot start is named, with the fix, and this computer's
    # own voice reads replies.
    monkeypatch.setattr(D, "_NATURAL_VOICE", {})
    svc._argv = lambda: [sys.executable, str(tmp_path / "no_such_worker.py")]
    svc.start_s = 5.0
    row = D.check_natural_voice(platform)
    assert row["ok"] is False
    assert row["detail"].startswith("The natural voice could not start (")
    assert "this computer's own voice reads replies" in row["detail"]
    assert "download it again" in row["fix"]

    # Files that do not match what their publisher released are named, and
    # nothing is started for them.
    monkeypatch.setattr(D, "_NATURAL_VOICE", {})
    monkeypatch.setattr(M, "verify", lambda folder, source=None: False)
    before = svc.started
    row = D.check_natural_voice(platform)
    assert row["ok"] is False and "do not match" in row["detail"]
    assert svc.started == before
