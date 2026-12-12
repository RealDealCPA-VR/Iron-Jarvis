"""Idea 33-b: a speech server that returns segments keeps them.

33-a sent a recording to a speech server a minute at a time and kept each
minute as ONE line at the minute's start, so a decision said at 1:42 was
pressed to 1:00. Now each piece asks the server for its timed answer
(``response_format=verbose_json``, through the real ``transcribe_clip``); the
segments it gives become lines at the RECORDING's own time (the piece's
start plus the segment's), kept inside the piece. A server that refuses the
ask is asked again plainly at once and not asked again for that recording;
OpenAI is never asked (its current model refuses it, and each refusal would
be a wasted call). Dictation is unchanged.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.core import http as core_http
from iron_jarvis.daemon.routes import voice as voice_routes
from iron_jarvis.documents import recording as R
from iron_jarvis.documents import recording_jobs as J
from tests._fakes.recordings import Deps, wav

pytestmark = [pytest.mark.timeout(120), pytest.mark.usefixtures("no_network")]

LAN = ("stt", "http://192.168.1.20:9000/v1/audio/transcriptions", None)


class _Server:
    """The speech server's HTTP client: each post answers the next of
    ``answers`` (status, body) and records the form it was sent."""

    def __init__(self, answers: list) -> None:
        self.answers = list(answers)
        self.forms: list[dict] = []

    def __call__(self, **kw):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> bool:
        return False

    async def post(self, url, headers=None, data=None, files=None):  # noqa: ANN001
        self.forms.append(dict(data or {}))
        status, body = self.answers.pop(0)
        return SimpleNamespace(status_code=status, json=lambda: body, text=json.dumps(body))


def _deps() -> Deps:
    return Deps(SimpleNamespace(config=SimpleNamespace(voice_transcribe_model="whisper-large-v3")), model=None,
                backend=LAN)


def test_the_timed_answer_is_asked_for_and_its_segments_returned(monkeypatch):
    server = _Server([(200, {"text": "we decided. maria checks.", "segments": [
        {"id": 0, "start": 2.0, "end": 4.5, "text": " we decided ", "tokens": [1, 2]},
        {"id": 1, "start": 42.0, "end": 44.0, "text": "maria checks"},
        {"start": "soon", "text": "not a time"},
        {"start": 50.0, "text": "   "},
    ]})])
    monkeypatch.setattr(core_http, "async_client", server)
    got = asyncio.run(voice_routes.transcribe_clip(_deps(), data=b"RIFF", mime="audio/wav", timed=True))
    assert server.forms == [{"model": "whisper-large-v3", "response_format": "verbose_json"}]
    assert got["text"] == "we decided. maria checks."
    assert got["segments"] == [{"start": 2.0, "end": 4.5, "text": "we decided"},
                               {"start": 42.0, "end": 44.0, "text": "maria checks"}]
    assert "timed_refused" not in got


def test_a_server_that_refuses_the_timed_ask_is_asked_again_plainly(monkeypatch):
    server = _Server([(400, {"error": "response_format not supported"}), (200, {"text": "plain words"})])
    monkeypatch.setattr(core_http, "async_client", server)
    got = asyncio.run(voice_routes.transcribe_clip(_deps(), data=b"RIFF", mime="audio/wav", timed=True))
    assert server.forms == [{"model": "whisper-large-v3", "response_format": "verbose_json"},
                            {"model": "whisper-large-v3"}]
    assert got == {"text": "plain words", "backend": "stt", "model": "whisper-large-v3", "timed_refused": True}


def test_dictation_is_unchanged(monkeypatch):
    server = _Server([(200, {"text": "buy milk"})])
    monkeypatch.setattr(core_http, "async_client", server)
    got = asyncio.run(voice_routes.transcribe_clip(_deps(), data=b"RIFF", mime="audio/wav"))
    assert server.forms == [{"model": "whisper-large-v3"}]
    assert got == {"text": "buy milk", "backend": "stt", "model": "whisper-large-v3"}


def _service_job(tmp_path: Path, monkeypatch, backend=LAN) -> J.Job:
    monkeypatch.setattr(J, "_DEPS", Deps(None, model=None, backend=backend))
    clip = wav(tmp_path / "call.wav", 150.0, rate=16000)
    ws = tmp_path / "work"
    ws.mkdir(exist_ok=True)
    t, n = R.target_paths(ws, clip.name)
    tr = R.choose_transcriber("voice_service", backend, None, local_only=False)
    env = J.Env(engine=None, event_bus=None, config=SimpleNamespace(home=tmp_path / "home"))
    state = J.new_state(source=clip, sha256="x", workspace=ws, thread_id="", turn_id="t1", local_only=False,
                        transcriber=tr, transcript=t, notes=n)
    return J.Job(state=state, env=env, transcriber=tr)


def test_a_speech_servers_segments_become_lines_at_the_recordings_own_time(tmp_path, monkeypatch):
    job = _service_job(tmp_path, monkeypatch)
    asked: list[bool] = []
    answers = [
        {"text": "a b", "segments": [{"start": 2.0, "text": "good morning everyone"},
                                     {"start": 42.0, "text": "we decided to move the launch"}]},
        # The server refused the timed ask for this piece: no further piece asks it.
        {"text": "the second minute in one line", "timed_refused": True},
        {"text": "c", "segments": [{"start": 4.0, "text": "maria will check the numbers"},
                                   {"start": 75.0, "text": "said past the end of the piece"}]},
    ]

    async def fake_clip(d, *, data=None, timed=False, **kw):
        asked.append(timed)
        return answers[len(asked) - 1]

    monkeypatch.setattr(voice_routes, "transcribe_clip", fake_clip)
    asyncio.run(J._run(job))
    assert job.state["status"] == J.STATUS_DONE, job.state.get("error")
    assert asked == [True, True, False], "asked for times until the server refused"
    got = [(ln.start, ln.text) for ln in J.load_lines(job.env.home, job.id)]
    assert got == [
        (2.0, "good morning everyone"),
        (42.0, "we decided to move the launch"),
        (60.0, "the second minute in one line"),
        (124.0, "maria will check the numbers"),
        (150.0, "said past the end of the piece"),  # the last piece is 30 s long: kept inside it
    ]
    text = Path(job.state["transcript"]).read_text(encoding="utf-8")
    assert "[00:42] we decided to move the launch" in text and "[02:04] maria will check the numbers" in text


def test_openai_is_never_asked_for_times(tmp_path, monkeypatch):
    openai = ("openai", "https://api.openai.com/v1/audio/transcriptions", "test-key")
    job = _service_job(tmp_path, monkeypatch, backend=openai)
    asked: list[bool] = []

    async def fake_clip(d, *, data=None, timed=False, **kw):
        asked.append(timed)
        return {"text": f"minute {len(asked)}"}

    monkeypatch.setattr(voice_routes, "transcribe_clip", fake_clip)
    asyncio.run(J._run(job))
    assert job.state["status"] == J.STATUS_DONE, job.state.get("error")
    assert asked == [False, False, False]


def test_segments_are_kept_inside_their_piece_and_words_only():
    assert R.clean_segments([{"start": -1, "text": "before"}, {"start": float("nan"), "text": "nan"},
                             {"start": 3, "text": "  kept  words "}, "junk", {"start": 99, "text": "late"}],
                            start=600.0, seconds=60.0) == [
        {"start": 603.0, "text": "kept words"}, {"start": 660.0, "text": "late"}]
    assert R.clean_segments(None, start=0.0, seconds=60.0) == []
