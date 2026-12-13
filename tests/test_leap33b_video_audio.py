"""Idea 33-b: an .mp4 call works the same, and plays beside the chat.

* A video is heard by the SAME child (``audio_worker``, op
  ``transcribe_timed``) through the real ``core/procs`` door: its first audio
  track only, the picture is never decoded. A sound track that starts after
  the picture is heard from the video's own start, so a time in the
  transcript is the time in the video. A video with no sound says so.
* A three-hour meeting is heard whole (the bound is four hours).
* The panel beside the chat plays a recording: ``GET /documents/preview``
  says ``kind: "media"`` (video or audio), ``GET /documents/file`` serves it
  inline with its own type (never guessed from the PC) and answers a Range
  request (a time pressed starts there), and ``GET
  /documents/recording/{id}/lines`` gives the transcript's lines with their
  times, only while the file policy lets the app read the recording.

CI installs no audio decoder: the decoder is a stand-in ``av`` package for
the real child (as Vosk is, ``tests/_fakes/recordings``). Where PyAV IS
installed, the last test reads a real .mp4 made with it.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from iron_jarvis.documents import recording as R
from iron_jarvis.documents import recording_jobs as J
from tests._fakes.recordings import MEETING, use_fake_vosk, wav

pytestmark = pytest.mark.timeout(240)

#: A stand-in ``av`` for the real child: a container of a video track and
#: (unless told otherwise) a sound track, ``IJ_FAKE_AV`` long; the sound
#: track starts ``audio_start`` seconds in. Every decode is written to
#: ``IJ_FAKE_AV_LOG``; decoding the PICTURE fails.
FAKE_AV = r'''
import builtins, json, os
from fractions import Fraction

_SPEC = json.loads(os.environ.get("IJ_FAKE_AV", "{}"))
_SECONDS = float(_SPEC.get("seconds", 10))
_START = float(_SPEC.get("audio_start", 0.0))
_RATE = 16000


class _Stream:
    def __init__(self, kind):
        self.type = kind
        self.duration = None
        self.time_base = None
        self.start_time = None


class _Frame:
    def __init__(self, n, pts):
        self.samples = n
        self.planes = [b"\x00\x00" * n]
        self.pts = pts
        self.time_base = Fraction(1, _RATE)


class _Container:
    def __init__(self, path):
        self.streams = [_Stream("video")] if _SPEC.get("video", True) else []
        if _SPEC.get("audio", True):
            self.streams.append(_Stream("audio"))
        self.duration = int(_SECONDS * 1_000_000)
        self.start_time = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def decode(self, stream):
        with builtins.open(os.environ["IJ_FAKE_AV_LOG"], "a", encoding="ascii") as fh:
            fh.write(stream.type + "\n")
        if stream.type != "audio":
            raise RuntimeError("the picture was decoded")
        at = _START
        while at < _SECONDS - 1e-6:
            n = int(min(1.0, _SECONDS - at) * _RATE)
            yield _Frame(n, int(at * _RATE))
            at += n / _RATE


def open(path):  # noqa: A001 - av.open
    return _Container(path)


class AudioResampler:
    def __init__(self, format=None, layout=None, rate=None):
        pass

    def resample(self, frame):
        return [] if frame is None else [frame]
'''


def _use_fake_av(monkeypatch, tmp_path: Path, spec: dict, words) -> Path:
    use_fake_vosk(monkeypatch, tmp_path, words)
    root = tmp_path / "fakeav"
    (root / "av").mkdir(parents=True)
    (root / "av" / "__init__.py").write_text(FAKE_AV, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join([str(root), os.environ["PYTHONPATH"]]))
    monkeypatch.setenv("IJ_FAKE_AV", json.dumps(spec))
    log = tmp_path / "decoded.log"
    monkeypatch.setenv("IJ_FAKE_AV_LOG", str(log))
    return log


def _video_job(tmp_path: Path, name: str = "call.mp4") -> J.Job:
    ws = tmp_path / "work"
    ws.mkdir(exist_ok=True)
    clip = ws / name
    clip.write_bytes(b"\x00\x00\x00\x18ftypmp42 a video")
    t, n = R.target_paths(ws, clip.name)
    tr = R.Transcriber(R.THIS_PC, "the offline speech model on this PC", model="C:/fake")
    state = J.new_state(source=clip, sha256="x", workspace=ws, thread_id="", turn_id="t1", local_only=False,
                        transcriber=tr, transcript=t, notes=n)
    env = J.Env(engine=None, event_bus=None, config=SimpleNamespace(home=tmp_path / "home"))
    return J.Job(state=state, env=env, transcriber=tr)


def test_a_video_is_heard_for_its_sound_by_the_same_child(tmp_path, monkeypatch):
    log = _use_fake_av(monkeypatch, tmp_path, {"seconds": 130}, MEETING)
    job = _video_job(tmp_path)
    asked: list[dict] = []
    real = J._run_worker

    def spy(job_, request, timeout):
        asked.append(request)
        return real(job_, request, timeout)

    monkeypatch.setattr(J, "_run_worker", spy)
    asyncio.run(J._run(job))
    st = job.state
    assert st["status"] == J.STATUS_DONE, st.get("error")
    assert [r["op"] for r in asked] == ["transcribe_timed"], "the same child, the same op as a sound file"
    text = Path(st["transcript"]).read_text(encoding="utf-8")
    assert "From call.mp4 (2 min 10 s)." in text
    assert "[01:10] we decided to move the launch to march" in text
    assert "[01:35] i will send the revised plan on friday" in text
    assert log.read_text(encoding="ascii").split() == ["audio"], "only the sound track was decoded"


def test_a_sound_track_that_starts_late_keeps_the_videos_own_times(tmp_path, monkeypatch):
    # The sound starts 30 s into the video; a word said at 1:40 of the VIDEO
    # is at 1:40 in the transcript (the player is pressed to 1:40).
    _use_fake_av(monkeypatch, tmp_path, {"seconds": 130, "audio_start": 30.0},
                 [(100.2, 100.6, "hello"), (100.7, 101.0, "there")])
    job = _video_job(tmp_path)
    asyncio.run(J._run(job))
    st = job.state
    assert st["status"] == J.STATUS_DONE, st.get("error")
    assert [(ln.start, ln.text) for ln in J.load_lines(job.env.home, job.id)] == [(100.2, "hello there")]
    assert abs(st["heard_s"] - 130.0) < 0.1


def test_a_video_with_no_sound_says_so_and_saves_nothing(tmp_path, monkeypatch):
    log = _use_fake_av(monkeypatch, tmp_path, {"seconds": 20, "audio": False}, MEETING)
    job = _video_job(tmp_path, "screen.mp4")
    asyncio.run(J._run(job))
    st = job.state
    assert st["status"] == J.STATUS_FAILED
    assert st["error"] == "screen.mp4 has no sound in it, so there was nothing to turn into text."
    assert not Path(st["transcript"]).exists()
    assert not log.exists(), "nothing was decoded"


def test_a_three_hour_meeting_is_heard_whole(tmp_path, monkeypatch):
    assert R.MAX_AUDIO_S == 4 * 3600
    job = _video_job(tmp_path, "board.mp4")
    asked: list[dict] = []
    three_h = 3 * 3600.0

    async def work(job_, request, timeout):
        asked.append({"request": request, "timeout": timeout})
        return {"lines": [{"start": 10.0, "text": "welcome"}, {"start": 10790.0, "text": "thank you all"}],
                "seconds": three_h, "duration": three_h, "cut": False}

    monkeypatch.setattr(J, "_work", work)
    asyncio.run(J._run(job))
    st = job.state
    assert st["status"] == J.STATUS_DONE, st.get("error")
    assert asked[0]["request"]["max_audio_s"] >= three_h
    assert asked[0]["timeout"] >= three_h * J.RTF_CAP, "the hard bound lets three hours finish"
    assert J.card_of(st)["cut_words"] == ""
    text = Path(st["transcript"]).read_text(encoding="utf-8")
    assert "[2:59:50] thank you all" in text and "Only the first" not in text


def test_the_worker_keeps_each_line_as_it_hears_it(tmp_path, monkeypatch):
    # In this process (the code the child runs): every line is in the file
    # the request names by the time the recognizer gives it, so a Stop keeps it.
    import sys
    import types

    from iron_jarvis import audio_worker as W
    from tests._fakes.recordings import FAKE_VOSK

    monkeypatch.setenv("IJ_FAKE_VOSK_WORDS", json.dumps([list(w) for w in MEETING]))
    mod = types.ModuleType("vosk")
    exec(compile(FAKE_VOSK, "fake_vosk", "exec"), mod.__dict__)  # noqa: S102 — the test's own stand-in
    monkeypatch.setitem(sys.modules, "vosk", mod)
    partial = tmp_path / "rec.partial.jsonl"
    partial.write_text('{"start": 1, "text": "an earlier try"}\n', encoding="ascii")
    seen: list[int] = []
    keep = W._keep_lines

    def spy(target, lines, *, start=False):
        keep(target, lines, start=start)
        seen.append(len(Path(target).read_text(encoding="ascii").splitlines()))

    monkeypatch.setattr(W, "_keep_lines", spy)
    clip = wav(tmp_path / "meeting.wav", 130.0, rate=16000)
    out = W._transcribe_timed({"path": str(clip), "model": "C:/fake", "max_audio_s": R.MAX_AUDIO_S,
                               "piece_s": 60, "progress": str(tmp_path / "p.json"), "partial": str(partial)})
    kept = [json.loads(x) for x in partial.read_text(encoding="ascii").splitlines()]
    assert kept == out["lines"] and len(kept) == 4, "every line, and nothing from an earlier try"
    assert seen[0] == 0 and seen[1:] == sorted(seen[1:]) and seen[-1] == 4


def test_the_lines_kept_are_read_back_skipping_a_line_cut_in_half(tmp_path):
    home = tmp_path / "home"
    rid = R.new_recording_id()
    J.jobs_dir(home).mkdir(parents=True)
    J.partial_path(home, rid).write_text(
        '{"start": 0.5, "end": 1.9, "text": "good morning"}\n'
        '{"start": 70.2, "end": 73.7, "text": "we decided"}\n'
        '{"start": 80.0, "text": "cut in', encoding="ascii")
    lines, end = J.read_partial(home, rid)
    assert [(ln.start, ln.text) for ln in lines] == [(0.5, "good morning"), (70.2, "we decided")]
    assert end == 73.7
    assert J.read_partial(home, "rec_00000000000000ff") == ([], 0.0)


# --------------------------------------------------------------------------- #
# the panel: preview, the file by range, the lines
# --------------------------------------------------------------------------- #
@pytest.fixture()
def desk(tmp_path):
    from fastapi.testclient import TestClient

    from iron_jarvis.daemon.app import create_app

    files = tmp_path / "files"
    files.mkdir()
    client = TestClient(create_app(str(tmp_path / "home")))
    yield client.app.state.platform, client, files
    client.close()


def test_the_preview_says_a_recording_plays_as_video_or_sound(desk):
    plat, client, tmp = desk
    video = tmp / "call.mp4"
    video.write_bytes(b"\x00" * 64)
    memo = wav(tmp / "memo.wav", 1.0)
    got = client.get("/documents/preview", params={"path": str(video)}).json()
    assert (got["kind"], got["media"], got["name"]) == ("media", "video", "call.mp4")
    got = client.get("/documents/preview", params={"path": str(memo)}).json()
    assert (got["kind"], got["media"]) == ("media", "audio")


def test_the_file_is_served_inline_with_its_own_type_and_by_range(desk):
    plat, client, tmp = desk
    video = tmp / "call.mp4"
    video.write_bytes(bytes(range(256)) * 4)
    r = client.get("/documents/file", params={"path": str(video)})
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert r.headers["content-disposition"].startswith("inline")
    assert r.headers["x-content-type-options"] == "nosniff"
    part = client.get("/documents/file", params={"path": str(video)}, headers={"Range": "bytes=100-109"})
    assert part.status_code == 206 and part.content == bytes(range(100, 110))
    memo = tmp / "memo.m4a"
    memo.write_bytes(b"\x00" * 16)
    r = client.get("/documents/file", params={"path": str(memo)})
    assert r.headers["content-type"] == "audio/mp4" and r.headers["content-disposition"].startswith("inline")
    # Download still downloads; anything else is still an attachment.
    assert client.get("/documents/file", params={"path": str(memo), "download": 1}).headers[
        "content-disposition"].startswith("attachment")
    other = tmp / "data.bin"
    other.write_bytes(b"\x00")
    assert client.get("/documents/file", params={"path": str(other)}).headers[
        "content-disposition"].startswith("attachment")


def test_the_lines_route_gives_the_lines_with_their_times_and_refuses_what_policy_refuses(desk, monkeypatch):
    plat, client, tmp = desk
    clip = wav(tmp / "call.wav", 1.0)
    home = Path(plat.config.home)
    tr = R.Transcriber(R.THIS_PC, "the offline speech model on this PC", model="C:/fake")
    t, n = R.target_paths(tmp, clip.name)
    state = J.new_state(source=clip, sha256="x", workspace=tmp, thread_id="", turn_id="", local_only=False,
                        transcriber=tr, transcript=t, notes=n)
    state.update({"status": J.STATUS_DONE, "duration": 120.0})
    J.save_state(home, state)
    J.save_lines(home, state["id"], [R.Line(0.5, "good morning"), R.Line(70.2, "we decided to move the launch")])
    got = client.get(f"/documents/recording/{state['id']}/lines").json()
    assert got["media"] == "audio" and got["truncated"] is False
    assert got["lines"] == [{"start": 0.5, "time": "00:00", "text": "good morning"},
                            {"start": 70.2, "time": "01:10", "text": "we decided to move the launch"}]
    assert client.get("/documents/recording/rec_00000000000000ff/lines").status_code == 404
    assert client.get("/documents/recording/nope/lines").status_code == 404
    from iron_jarvis.core import fs_policy

    monkeypatch.setattr(fs_policy, "fs_read_ok", lambda p: (False, "That folder is not one Iron Jarvis may read."))
    refused = client.get(f"/documents/recording/{state['id']}/lines")
    assert refused.status_code == 403


def test_the_lines_route_masks_what_was_said_that_looks_like_a_secret(desk):
    """H-29 (the validator's break s1 stayed green: 46 passed): a line in
    which something like a password was read aloud is shown masked, the same
    as the saved transcript (``J._masked``); the panel never shows it whole."""
    plat, client, tmp = desk
    clip = wav(tmp / "call.wav", 1.0)
    home = Path(plat.config.home)
    tr = R.Transcriber(R.THIS_PC, "the offline speech model on this PC", model="C:/fake")
    t, n = R.target_paths(tmp, clip.name)
    state = J.new_state(source=clip, sha256="x", workspace=tmp, thread_id="", turn_id="", local_only=False,
                        transcriber=tr, transcript=t, notes=n)
    state.update({"status": J.STATUS_DONE, "duration": 120.0})
    J.save_state(home, state)
    said = "and the password=placeholder-for-a-test is on the board"
    J.save_lines(home, state["id"], [R.Line(3.0, said), R.Line(9.0, "good morning")])
    got = client.get(f"/documents/recording/{state['id']}/lines").json()
    texts = [ln["text"] for ln in got["lines"]]
    assert texts == ["and the password=*** is on the board", "good morning"], texts
    assert "placeholder-for-a-test" not in str(got)


def test_a_real_mp4_is_read_for_its_sound(tmp_path):
    av = pytest.importorskip("av")
    from fractions import Fraction

    from iron_jarvis import audio_worker as W

    clip = tmp_path / "call.mp4"
    with av.open(str(clip), "w") as out:
        v = out.add_stream("mpeg4", rate=10)  # the picture first, as a phone's video has it
        v.width, v.height, v.pix_fmt = 64, 48, "yuv420p"
        a = out.add_stream("aac", rate=16000)
        a.layout = "mono"
        for i in range(30):
            frame = av.VideoFrame(64, 48, "yuv420p")
            frame.pts = i
            for packet in v.encode(frame):
                out.mux(packet)
        silence = av.AudioFrame(format="fltp", layout="mono", samples=1024)
        silence.sample_rate = 16000
        for plane in silence.planes:
            plane.update(b"\x00" * plane.buffer_size)
        for i in range(int(3 * 16000 / 1024)):
            silence.pts = i * 1024
            silence.time_base = Fraction(1, 16000)
            for packet in a.encode(silence):
                out.mux(packet)
        for packet in list(v.encode()) + list(a.encode()):
            out.mux(packet)
    pcm = b"".join(W._pcm_pyav(str(clip), 600))
    assert 2.5 < len(pcm) / 2 / W.RATE < 3.6, "about three seconds of sound, 16 kHz mono"
    assert R.media_kind(clip) == "video"
