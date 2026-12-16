"""Idea 33-c (build-out plan R5.27): recordings can arrive by themselves.

A VOICE NOTE FROM THE PHONE (idea 10) longer than a message
(``voice_note.MAX_AUDIO_S``) is a recording, not a message. Before this
phase its first ten minutes were heard as the message's words and the rest
was lost without a word. Now the audio worker reads its length first and
hears none of it; the phone is told it is handed to the chat as a recording,
and the recording rides the turn as an attached file, so the chat hands it
to ``transcribe_recording`` by its type (33-a's path: a transcript with
times and checked notes). No speech service is asked about it.

Pinned through the real poller, the real voice-note order and the real
audio worker; the phone and the chat turn are fakes.
"""

from __future__ import annotations

import wave
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from iron_jarvis import audio_worker
from iron_jarvis.comm import voice_note as VN
from iron_jarvis.core import http as core_http
from iron_jarvis.documents.recording import is_recording
from iron_jarvis.settings.writer import ConfigWriter
from tests._fakes.phone_files import (
    VOICE,
    FakeTelegram,
    chat_root,
    fake_turn,
    files_under,
    fixed_time,
    poller,
    run,
    telegram,
    voice,
)

pytestmark = pytest.mark.usefixtures("no_network")

OGG = b"OggS\x00voice"
OPENAI = ("openai", "https://api.openai.com/v1/audio/transcriptions", "test-key")


class _Deps:
    _VOICE_MAX_BYTES = 25 * 1024 * 1024

    def __init__(self, platform, *, model: "str | None", backend: Any = None) -> None:
        self.platform = platform
        self.model = model
        self.backend = backend

    def _vosk_model_path(self) -> "str | None":
        return self.model

    def _voice_backend(self):
        return self.backend


class _Speech:
    calls: list = []

    def __init__(self, **kw: Any) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def post(self, url, headers=None, data=None, files=None):  # noqa: ANN001
        _Speech.calls.append(url)
        return SimpleNamespace(status_code=200, json=lambda: {"text": "words"}, text="")


def _rig(platform, tmp_path, monkeypatch, worker):
    _Speech.calls = []
    monkeypatch.setattr(core_http, "async_client", _Speech)
    root = chat_root(platform, tmp_path)
    platform.config_writer = ConfigWriter(SimpleNamespace(platform=platform))
    monkeypatch.setattr(VN, "_ask_worker", worker)
    platform.config.phone_voice_service = "yes"  # even a yes given before sends nothing
    fake = FakeTelegram([voice(10)], files={"V1": OGG})
    turn = fake_turn("Started turning it into text.")
    poll = poller(platform, telegram(fake), turn=turn)
    poll.voice_deps = _Deps(platform, model=str(tmp_path / "vosk"), backend=OPENAI)
    return root, fake, poll, turn


def test_a_long_phone_voice_note_is_handed_to_the_chat_as_a_recording(platform, tmp_path, monkeypatch):
    asked: list[dict] = []

    def worker(request: dict, timeout: float) -> dict:
        asked.append(request)
        return {"long": True, "duration": 1500.0}

    fixed_time(monkeypatch)
    root, fake, poll, turn = _rig(platform, tmp_path, monkeypatch, worker)
    run(poll)
    kept = files_under(root)
    assert [p.name for p in kept] == [VOICE]
    assert len(asked) == 1 and asked[0]["op"] == "transcribe" and asked[0]["long_s"] == VN.MAX_AUDIO_S
    said = fake.texts[0]
    assert f"Your voice note {VOICE} is 25 min long, more than a message of 10 min" in said
    assert "handed to the chat as a recording" in said and "I heard" not in said
    # The recording itself rides the turn (by its type the chat arms
    # transcribe_recording for it); nothing of it is the message's words.
    body = turn.calls[0]
    assert body.attachments == [str(kept[0])] and is_recording(str(kept[0]))
    assert "1500" not in body.messages[-1].content
    assert _Speech.calls == [], "no speech service is asked about a recording"


def test_a_voice_note_of_a_message_s_length_is_still_heard_as_words(platform, tmp_path, monkeypatch):
    def worker(request: dict, timeout: float) -> dict:
        return {"text": "add milk to the list", "seconds": 4.0}

    fixed_time(monkeypatch)
    root, fake, poll, turn = _rig(platform, tmp_path, monkeypatch, worker)
    run(poll)
    kept = files_under(root)
    assert "I heard: add milk to the list" in fake.texts[0]
    assert turn.calls[0].messages[-1].content == "add milk to the list"
    assert turn.calls[0].attachments == [] and turn.calls[0].thread_files == [str(kept[0])]


def test_a_worker_answer_that_is_not_longer_than_a_message_is_not_a_recording(platform, tmp_path, monkeypatch):
    def worker(request: dict, timeout: float) -> dict:
        return {"long": True, "duration": float(VN.MAX_AUDIO_S)}

    fixed_time(monkeypatch)
    root, fake, poll, turn = _rig(platform, tmp_path, monkeypatch, worker)
    run(poll)
    assert "handed to the chat as a recording" not in fake.texts[0]


def _wav(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * seconds))
    return path


def test_the_worker_reads_only_the_length_of_a_recording_too_long_for_a_message(tmp_path, monkeypatch):
    clip = _wav(tmp_path / "memo.wav", 3.0)
    monkeypatch.setattr(audio_worker, "_pcm", lambda *a, **k: pytest.fail("nothing of it is heard"))
    got = audio_worker.answer({"op": "transcribe", "path": str(clip), "model": str(tmp_path / "no-model"),
                               "max_audio_s": 600, "long_s": 1})
    assert got == {"long": True, "duration": 3.0}
