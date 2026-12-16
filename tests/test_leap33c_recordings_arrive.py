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


# 33-c review: a container that states no length (a browser's WebM). Before,
# the worker heard its first MAX_AUDIO_S as the message and the rest was lost
# without a word; now it decodes (never hears) just past the limit, and sound
# still there makes it a recording whose length is not known.
def test_a_long_recording_whose_container_states_no_length_is_spotted_and_not_heard(tmp_path, monkeypatch):
    clip = _wav(tmp_path / "memo.wav", 3.0)
    monkeypatch.setattr(audio_worker, "_duration", lambda path: 0.0)
    got = audio_worker.answer({"op": "transcribe", "path": str(clip), "model": str(tmp_path / "no-model"),
                               "max_audio_s": 1, "long_s": 1})
    assert got == {"long": True, "duration": None}


def test_a_recording_of_no_stated_length_within_the_limit_is_not_long(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_worker, "_duration", lambda path: 0.0)
    assert audio_worker._sound_after(str(_wav(tmp_path / "short.wav", 1.2)), 1.0) is False
    assert audio_worker._sound_after(str(_wav(tmp_path / "long.wav", 1.8)), 1.0) is True


def test_the_phone_is_told_a_voice_note_of_no_stated_length_is_a_recording(platform, tmp_path, monkeypatch):
    def worker(request: dict, timeout: float) -> dict:
        return {"long": True, "duration": None}

    fixed_time(monkeypatch)
    root, fake, poll, turn = _rig(platform, tmp_path, monkeypatch, worker)
    run(poll)
    kept = files_under(root)
    said = fake.texts[0]
    assert f"Your voice note {VOICE} is more than 10 min long, more than a message" in said
    assert "handed to the chat as a recording" in said and "I heard" not in said
    assert turn.calls[0].attachments == [str(kept[0])]
    assert _Speech.calls == [], "no speech service is asked about a recording"


# --------------------------------------------------------------------------- #
# a recording dropped in a watched folder (05-a): the rule's run hands it on
# --------------------------------------------------------------------------- #
# A file rule's run is the Supervisor's unless the rule names an agent
# (``reflex/router._run_session``), so the Supervisor can reach the recording
# job, and the tool answers a run as it answers the phone: no card is
# promised, the job is no chat's, and the notes wait for a yes given on the
# recording's card in a chat (D-33.1: nothing is sent to a cloud model by a
# task nobody is watching).
def test_a_rules_run_can_hand_a_recording_to_the_recording_job(platform):
    from iron_jarvis.agents.types import get_agent_definition
    from iron_jarvis.core.models import AgentType

    sup = get_agent_definition(AgentType.SUPERVISOR)
    advertised = {s.get("name") for s in platform.registry.specs(list(sup.tools))}
    assert "transcribe_recording" in advertised


def _run_rig(tmp_path, monkeypatch, choice):
    from iron_jarvis.daemon.app import create_app
    from iron_jarvis.documents import recording_jobs as J
    from tests._fakes.recordings import MEETING, Deps, use_fake_vosk, wav

    use_fake_vosk(monkeypatch, tmp_path, MEETING)
    app = create_app(str(tmp_path / "home"))
    p = app.state.platform
    monkeypatch.setattr(J, "_DEPS", Deps(p, model="C:/fake/vosk-model"))
    monkeypatch.setattr(J, "notes_choice", lambda r, c, local_only, chat=None: dict(choice))
    ws = tmp_path / "Calls"
    ws.mkdir()
    clip = wav(ws / "call.wav", 130.0)
    return p, ws, clip


def _run_ctx(p, ws, *, session_id: str):
    from iron_jarvis.tools.base import ToolContext

    # A run asked in a chat carries that chat (``chat_thread_of``); the job is
    # still no chat's: no card in that chat answers for it.
    return ToolContext(workspace=ws, session_id=session_id, agent_run_id="run_1", config=p.config,
                       event_bus=p.event_bus, engine=p.engine, thread_id="thr_rule_chat")


@pytest.mark.timeout(300)
def test_a_run_with_a_model_on_this_pc_gets_the_transcript_and_notes_and_no_card_promise(tmp_path, monkeypatch):
    import asyncio

    from iron_jarvis.documents import recording_jobs as J
    from tests._fakes.recordings import LOCAL_CHOICE, NotesModel

    p, ws, clip = _run_rig(tmp_path, monkeypatch, LOCAL_CHOICE)
    notes = NotesModel()
    p.router.complete = notes.complete
    out = asyncio.run(p.registry.invoke("transcribe_recording", {"path": str(clip)},
                                        _run_ctx(p, ws, session_id="sess_rule_run"), p.permissions, None,
                                        allowed_names={"transcribe_recording"}))
    assert out.ok, out.error
    assert sorted(x.name for x in ws.iterdir()) == ["call notes.md", "call transcript.md", "call.wav"]
    assert "card" not in out.output, "a run draws no card: none is promised"
    state = J.load_state(p.config.home, out.data["recording_id"])
    assert state["thread_id"] == "", "the job is no chat's: nothing is reported into a chat"


@pytest.mark.timeout(300)
def test_a_run_never_sends_the_transcript_to_a_cloud_model_and_says_how_to_have_the_notes(tmp_path, monkeypatch):
    import asyncio

    from iron_jarvis.documents import recording_jobs as J
    from tests._fakes.recordings import CLOUD_CHOICE

    p, ws, clip = _run_rig(tmp_path, monkeypatch, CLOUD_CHOICE)
    J.keep_consent(p.config.home, "thr_rule_chat", "anthropic")  # a yes given in that chat
    sent: list = []

    async def complete(**kw):
        sent.append(kw)
        raise AssertionError("nothing is sent")

    p.router.complete = complete
    out = asyncio.run(p.registry.invoke("transcribe_recording", {"path": str(clip)},
                                        _run_ctx(p, ws, session_id="sess_rule_run"), p.permissions, None,
                                        allowed_names={"transcribe_recording"}))
    assert out.ok, out.error
    assert sent == [], "a task nobody is watching never sends a recording's transcript to a cloud model"
    words = out.output
    assert "A task that runs by itself shows no card, and nothing was sent." in words
    assert "Say in the task's report: to have the notes written, hand call.wav to a chat" in words
    assert "card under your reply" not in words and "This conversation" not in words
    assert sorted(x.name for x in ws.iterdir()) == ["call transcript.md", "call.wav"]


def test_a_chat_turn_is_not_a_run():
    from iron_jarvis.documents.recording_tools import in_a_run

    assert in_a_run(SimpleNamespace(session_id="sess_abc"))
    assert not in_a_run(SimpleNamespace(session_id="chat"))
    assert not in_a_run(SimpleNamespace(session_id="build:sess_abc"))
    assert not in_a_run(SimpleNamespace(session_id=""))
